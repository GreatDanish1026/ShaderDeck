from __future__ import annotations

import json
import os
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .launchers.bottles import bottles_data_roots
from .launchers.lutris import lutris_config_path
from .models import Game


_BAD_EXE_PARTS = {
    "unins", "uninstall", "crash", "report", "redist", "vc_redist", "setup",
    "benchmark", "launcher", "bootstrap", "helper", "unitycrashhandler",
}

_STEAM_NON_GAME = re.compile(
    r"^(proton(?:\s|$)|steam linux runtime|steam runtime|steamworks common redistributables|"
    r"proton easyanticheat runtime|proton battleye runtime|pressure vessel)", re.I,
)


def is_steam_non_game(name: str, app_id: str = "") -> bool:
    return bool(_STEAM_NON_GAME.search(name.strip())) or app_id == "228980"


def _vdf_pairs(text: str) -> list[tuple[str, str]]:
    return re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"\s+"([^"\\]*(?:\\.[^"\\]*)*)"', text)


def parse_appmanifest(path: Path) -> dict[str, str]:
    try:
        return {key.lower(): value for key, value in _vdf_pairs(path.read_text(errors="replace"))}
    except OSError:
        return {}


def steam_library_paths(root: Path) -> list[Path]:
    libraries = [root]
    vdf = root / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        for key, value in _vdf_pairs(vdf.read_text(errors="replace")):
            if key.lower() == "path":
                libraries.append(Path(value.replace("\\\\", "\\")))
    result: list[Path] = []
    seen: set[str] = set()
    for path in libraries:
        resolved = str(path.expanduser())
        if resolved not in seen:
            seen.add(resolved)
            result.append(path.expanduser())
    return result


def find_steam_cover(root: Path, app_id: str) -> Path | None:
    """Return the best portrait artwork already cached by the Steam client."""
    extensions = ("jpg", "jpeg", "png", "webp")

    # User-supplied Steam grid art should take precedence over Valve's cache.
    for extension in extensions:
        custom = sorted((root / "userdata").glob(f"*/config/grid/{app_id}p.{extension}"))
        if custom:
            return custom[0]

    library_cache = root / "appcache/librarycache"
    for extension in extensions:
        modern = sorted((library_cache / app_id).glob(f"*/library_capsule.{extension}"))
        if modern:
            return modern[0]
        direct = library_cache / app_id / f"library_600x900.{extension}"
        if direct.is_file():
            return direct
        legacy = library_cache / f"{app_id}_library_600x900.{extension}"
        if legacy.is_file():
            return legacy
    return None


_WINE_SYSTEM_DIRS = (
    "drive_c/windows", "drive_c/program files/windows", "drive_c/program files (x86)/windows",
)


@dataclass(slots=True)
class DirectoryScan:
    """Everything discovery needs from one walk of a game directory."""

    executables: list[Path] = field(default_factory=list)
    unreal: bool = False
    unity: bool = False
    source_engine_dll: bool = False
    source_gameinfo: bool = False
    re_engine: bool = False  # re_chunk_000.pak: every RE Engine game has it (as RHI checks)


def scan_directory(directory: Path, limit: int = 250) -> DirectoryScan:
    """Walk a game directory once, collecting executables and engine markers.

    Older versions walked the tree several times with pathlib globs, which took
    seconds per large game. ``os.walk`` uses ``scandir`` and lets us prune Wine
    system folders before descending into them.
    """
    result = DirectoryScan()
    if not directory.is_dir():
        return result
    root = str(directory)
    prefix_length = len(root.rstrip(os.sep)) + 1
    try:
        for current, folders, files in os.walk(root, onerror=lambda _error: None):
            relative = current[prefix_length:].replace("\\", "/").casefold()
            if relative:
                if relative.startswith(_WINE_SYSTEM_DIRS):
                    folders.clear()
                    continue
            else:
                result.unreal = result.unreal or any(
                    name.casefold() == "engine" and os.path.isdir(os.path.join(current, name, "Binaries"))
                    for name in folders
                )
            lower_relative = "/" + relative
            in_paks = lower_relative.endswith("/content/paks")
            in_unity_data = lower_relative.rsplit("/", 1)[-1].endswith("_data")
            in_bin = lower_relative.endswith("/bin")
            for name in files:
                lower = name.casefold()
                if lower.endswith(".exe"):
                    if len(result.executables) < limit:
                        path = os.path.join(current, name)
                        if not os.path.islink(path):
                            result.executables.append(Path(path))
                elif in_paks and lower.endswith(".pak"):
                    result.unreal = True
                elif lower == "unityplayer.dll" or (in_unity_data and lower == "globalgamemanagers"):
                    result.unity = True
                elif in_bin and lower == "engine.dll":
                    result.source_engine_dll = True
                elif lower == "gameinfo.txt":
                    result.source_gameinfo = True
                elif lower == "re_chunk_000.pak" and relative.count("/") < 1:
                    result.re_engine = True
    except OSError:
        pass
    result.executables.sort(key=lambda path: executable_score(path, directory), reverse=True)
    return result


def engine_from_scan(scan: DirectoryScan) -> str | None:
    if scan.unreal or any("win64-shipping" in path.name.casefold() for path in scan.executables):
        return "Unreal Engine 4/5"
    if scan.re_engine:
        return "RE Engine"
    if scan.unity:
        return "Unity"
    # Source 2 uses engine2.dll/gameinfo.gi and needs a different mod. Keep
    # this fallback deliberately limited to recognizable Source 1 layouts.
    if scan.source_engine_dll and scan.source_gameinfo:
        return "Source Engine 1"
    return None


def find_windows_executables(directory: Path, limit: int = 250) -> list[Path]:
    return scan_directory(directory, limit).executables


def executable_score(path: Path, root: Path) -> tuple[int, int, int]:
    relative = str(path.relative_to(root)).lower() if path.is_relative_to(root) else str(path).lower()
    stem = path.stem.lower()
    score = 0
    if "win64-shipping" in stem:
        score += 100
    if "shipping" in stem:
        score += 35
    if any(part in relative for part in _BAD_EXE_PARTS):
        score -= 100
    if "binaries/win64" in relative.replace("\\", "/"):
        score += 30
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    score += min(size // (5 * 1024 * 1024), 20)
    depth = len(path.relative_to(root).parts) if path.is_relative_to(root) else 99
    return score, -depth, size


def executable_labels(executables: Iterable[Path]) -> list[str]:
    """Return compact dropdown labels without hiding executable filenames."""
    paths = list(executables)
    counts: dict[str, int] = {}
    for path in paths:
        key = path.name.casefold()
        counts[key] = counts.get(key, 0) + 1
    return [
        path.name if counts[path.name.casefold()] == 1
        else f"{path.name} — {path.parent.name}"
        for path in paths
    ]


def _game(
    game_id: str, name: str, store: str, install_dir: Path,
    preferred: Path | None = None, **kwargs: object,
) -> Game:
    scan = scan_directory(install_dir)
    executables = scan.executables
    if preferred is not None:
        # The launcher names the exe it starts (Bottles): put it first, even outside the scan.
        executables = [preferred] + [path for path in executables if path != preferred]
    executable = executables[0] if executables else None
    engine = engine_from_scan(scan)
    return Game(
        id=game_id,
        name=name,
        store=store,
        install_dir=install_dir,
        executable=executable,
        executables=executables,
        engine=engine,
        native_linux=not executables and has_native_linux_executable(install_dir),
        **kwargs,
    )


def has_native_linux_executable(directory: Path) -> bool:
    """Recognize a native game entry point without treating arbitrary assets as executables."""
    try:
        candidates = list(directory.iterdir())
    except OSError:
        return False
    for path in candidates:
        try:
            if path.is_file() and not path.is_symlink() and os.access(path, os.X_OK):
                with path.open("rb") as source:
                    if source.read(4) == b"\x7fELF":
                        return True
        except OSError:
            continue
    return False


def detect_engine(directory: Path, executables: Iterable[Path] = ()) -> str | None:
    if any("win64-shipping" in path.name.casefold() for path in executables):
        return "Unreal Engine 4/5"
    return engine_from_scan(scan_directory(directory, limit=0))


def _identity(path: Path) -> tuple[int, int] | str:
    """Identify a directory by inode so symlinked or double-mounted paths match."""
    try:
        info = path.stat()
        return info.st_dev, info.st_ino
    except OSError:
        return str(path)


def steam_roots() -> list[Path]:
    """Where native and Flatpak Steam keep their data."""
    home = Path.home()
    return [
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
    ]


def discover_steam(roots: Iterable[Path] | None = None) -> list[Game]:
    roots = list(roots or steam_roots())
    games: dict[str, Game] = {}
    pending: list[tuple[str, str, Path, dict[str, object]]] = []
    seen_roots: set[object] = set()
    seen_libraries: set[object] = set()
    for root in roots:
        if not root.is_dir() or _identity(root) in seen_roots:
            continue
        seen_roots.add(_identity(root))
        for library in steam_library_paths(root):
            # Canonical paths keep install records stable on systems such as
            # Bazzite, where /home is a symlink to /var/home.
            steamapps = (library / "steamapps").resolve()
            if not steamapps.is_dir() or _identity(steamapps) in seen_libraries:
                continue
            seen_libraries.add(_identity(steamapps))
            for manifest in steamapps.glob("appmanifest_*.acf"):
                data = parse_appmanifest(manifest)
                app_id = data.get("appid") or manifest.stem.removeprefix("appmanifest_")
                name, installdir = data.get("name"), data.get("installdir")
                if not name or not installdir:
                    continue
                if is_steam_non_game(name, app_id):
                    continue
                install_dir = steamapps / "common" / installdir
                if not install_dir.is_dir():
                    continue
                prefix = steamapps / "compatdata" / app_id / "pfx"
                if f"steam:{app_id}" in games or any(item[0] == f"steam:{app_id}" for item in pending):
                    continue
                cached_cover = find_steam_cover(root, app_id)
                pending.append((f"steam:{app_id}", name, install_dir, dict(
                    app_id=app_id, prefix=prefix if prefix.exists() else None,
                    cover_url=(cached_cover.as_uri() if cached_cover else
                               f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_600x900_2x.jpg"),
                )))
    for game in _build_games(pending, "Steam"):
        games[game.id] = game
    return list(games.values())


def _build_games(
    pending: list[tuple[str, str, Path, dict[str, object]]], store: str,
) -> list[Game]:
    """Scan install directories concurrently; the work is dominated by disk I/O."""
    if not pending:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
        return list(pool.map(
            lambda item: _game(item[0], item[1], store, item[2], **item[3]), pending,
        ))


def _read_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


_HEROIC_STORES = (
    ("legendaryConfig/legendary/installed.json", "legendary"),
    ("gog_store/installed.json", "gog"),
    ("nileConfig/nile/installed.json", "nile"),
)


def _heroic_sources(home: Path) -> list[tuple[Path, Path | None, str]]:
    """Return (installed.json, Heroic config root, runner) for every layout."""
    sources: list[tuple[Path, Path | None, str]] = []
    for root in (home / ".config/heroic", home / ".var/app/com.heroicgameslauncher.hgl/config/heroic"):
        for relative, runner in _HEROIC_STORES:
            sources.append((root / relative, root, runner))
    # Standalone legendary installs share Epic's format but not Heroic settings.
    sources.append((home / ".config/legendary/installed.json", None, "legendary"))
    return sources


def discover_heroic(candidates: Iterable[Path] | None = None) -> list[Game]:
    home = Path.home()
    if candidates is None:
        sources = _heroic_sources(home)
    else:
        sources = []
        for candidate in candidates:
            runner = next((name for relative, name in _HEROIC_STORES if str(candidate).endswith(relative)), "legendary")
            root = next(
                (Path(str(candidate)[: -len(relative)]) for relative, _name in _HEROIC_STORES
                 if str(candidate).endswith(relative)),
                None,
            )
            sources.append((candidate, root, runner))
    pending: dict[str, tuple[str, str, Path, dict[str, object]]] = {}
    artwork: dict[str, str] = {}
    artwork_files = [
        root / "store_cache" / name
        for root in (home / ".config/heroic", home / ".var/app/com.heroicgameslauncher.hgl/config/heroic")
        for name in ("legendary_library.json", "gog_library.json", "nile_library.json")
    ]

    def collect_art(value: object) -> None:
        if isinstance(value, dict):
            # art_square is Heroic's portrait art; art_cover is landscape.
            app_name, cover = value.get("app_name"), value.get("art_square") or value.get("art_cover")
            if app_name and cover:
                artwork[str(app_name)] = str(cover)
            for child in value.values():
                collect_art(child)
        elif isinstance(value, list):
            for child in value:
                collect_art(child)

    for artwork_file in artwork_files:
        data = _read_json(artwork_file)
        if data is not None:
            collect_art(data)

    def installed_entries(value: object, key: str = "") -> Iterable[tuple[str, dict[str, object]]]:
        if isinstance(value, dict):
            if value.get("install_path") or value.get("installPath") or value.get("install_dir"):
                yield key, value
                return
            for child_key, child in value.items():
                yield from installed_entries(child, str(child_key))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                yield from installed_entries(child, str(index))

    for candidate, config_root, runner in sources:
        data = _read_json(candidate)
        if data is None:
            continue
        for fallback_id, entry in installed_entries(data):
            raw_path = entry.get("install_path") or entry.get("installPath") or entry.get("install_dir")
            install_dir = Path(str(raw_path)).expanduser()
            if not install_dir.is_dir():
                continue
            app_id = str(
                entry.get("app_name") or entry.get("appName") or entry.get("id")
                or entry.get("product_id") or entry.get("appName") or fallback_id or install_dir.name
            )
            name = str(entry.get("title") or entry.get("name") or app_id)
            config_path = config_root / "GamesConfig" / f"{app_id}.json" if config_root else None
            prefix = None
            settings = _read_json(config_path) if config_path else None
            if isinstance(settings, dict) and isinstance(settings.get(app_id), dict):
                raw_prefix = settings[app_id].get("winePrefix")
                if raw_prefix and Path(str(raw_prefix)).expanduser().is_dir():
                    prefix = Path(str(raw_prefix)).expanduser()
            pending[f"heroic:{app_id}"] = (
                f"heroic:{app_id}", name, install_dir,
                {
                    "app_id": str(app_id), "cover_url": artwork.get(app_id),
                    "config_path": config_path, "runner": runner, "prefix": prefix,
                },
            )
    return _build_games(list(pending.values()), "Heroic")


def _lutris_prefix(config_path: Path) -> Path | None:
    try:
        import yaml

        document = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    raw = (document.get("game") or {}).get("prefix") if isinstance(document, dict) else None
    prefix = Path(os.path.expandvars(str(raw))).expanduser() if raw else None
    return prefix if prefix and prefix.is_dir() else None


def discover_lutris(database: Path | None = None) -> list[Game]:
    if database is None:
        games: dict[str, Game] = {}
        for root in (Path.home() / ".local/share/lutris", Path.home() / ".var/app/net.lutris.Lutris/data/lutris"):
            if (root / "pga.db").exists():
                for game in discover_lutris(root / "pga.db"):
                    games.setdefault(game.id, game)
        return list(games.values())
    if not database.exists():
        return []
    games: list[Game] = []
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(games)")}
        wanted = [column for column in ("id", "name", "directory", "exe", "executable", "slug", "service", "configpath", "installed") if column in columns]
        if not {"id", "name", "directory"}.issubset(wanted):
            return []
        for row in connection.execute(f"SELECT {', '.join(wanted)} FROM games"):
            entry = dict(zip(wanted, row))
            if "installed" in entry and not entry["installed"]:
                continue
            install_dir = Path(os.path.expandvars(str(entry["directory"] or ""))).expanduser()
            if not install_dir.is_dir():
                continue
            game = _game(
                f"lutris:{entry['id']}", str(entry["name"]), "Lutris", install_dir,
                app_id=str(entry["id"]),
                config_path=lutris_config_path(database.parent, entry.get("configpath")),
            )
            raw_exe = entry.get("exe")
            raw_exe = raw_exe or entry.get("executable")
            if raw_exe:
                exe = Path(os.path.expandvars(str(raw_exe))).expanduser()
                if not exe.is_absolute():
                    exe = install_dir / exe
                if exe.exists() and exe.suffix.lower() == ".exe":
                    game.executable = exe
                    game.executables = [exe] + [item for item in game.executables if item != exe]
            elif entry.get("service"):
                # Service shortcuts often share a launcher prefix. Do not present
                # Ubisoft Connect, Wine utilities, or another launcher's files as
                # the selected game executable.
                launcher_parts = ("ubisoft game launcher", "epic games/launcher", "gog galaxy")
                candidates = [
                    item for item in game.executables
                    if not any(marker in str(item).casefold().replace("\\", "/") for marker in launcher_parts)
                ]
                game.executables = candidates
                game.executable = candidates[0] if candidates else None
            if game.config_path and game.config_path.is_file():
                game.prefix = _lutris_prefix(game.config_path)
            slug = str(entry.get("slug") or "")
            service = str(entry.get("service") or "")
            cover_candidates = [
                Path.home() / ".local/share/lutris/coverart" / f"{slug}{suffix}"
                for suffix in (".jpg", ".png", ".webp")
            ] + [
                Path.home() / ".cache/lutris" / service / "covers" / f"{slug}{suffix}"
                for suffix in (".jpg", ".png", ".webp")
            ]
            cover = next((path for path in cover_candidates if slug and path.is_file()), None)
            if cover:
                game.cover_url = cover.as_uri()
            games.append(game)
    except (sqlite3.Error, OSError):
        return []
    finally:
        try:
            connection.close()
        except UnboundLocalError:
            pass
    return games


# Folders that hold one folder per game, deepest first: a game's root is the folder right below.
_GAME_CONTAINERS = (
    ("steamapps", "common"), ("gog galaxy", "games"), ("ubisoft game launcher", "games"),
    ("ea games",), ("epic games",), ("gog games",), ("games",),
    ("program files",), ("program files (x86)",),
)


def bottles_install_root(executable: Path) -> Path:
    """Guess a game's root folder from the executable a Bottles program points at.

    Bottles only records the executable. Engine detection and RHI's install paths need the
    game's root (Unreal's Engine/ folder sits there, the exe is deep in Binaries/Win64), so
    climb to the folder right below a known container such as "Program Files" or
    "steamapps/common"; failing that, out of an Unreal Binaries folder; else the exe's folder.
    A container that is the exe's own folder doesn't count (a game straight in Program Files).
    """
    parts = executable.parent.parts
    folded = [part.casefold() for part in parts]
    for container in _GAME_CONTAINERS:
        size = len(container)
        for index in range(len(folded) - size - 1, -1, -1):
            if tuple(folded[index:index + size]) == container:
                return Path(*parts[: index + size + 1])
    if "binaries" in folded:
        # Unreal: <root>/<Project>/Binaries/Win64/<exe>, with Engine/ beside <Project>.
        index = len(folded) - 1 - folded[::-1].index("binaries")
        if index >= 2:
            return Path(*parts[: index - 1])
    return executable.parent
    return executable.parent


def _bottle_dirs(root: Path) -> list[Path]:
    """Bottles in a Bottles data folder, plus custom-location bottles its library lists."""
    found = [path.parent for path in sorted((root / "bottles").glob("*/bottle.yml"))]
    try:
        import yaml

        library = yaml.safe_load((root / "library.yml").read_text(encoding="utf-8")) or {}
    except Exception:
        library = {}
    if isinstance(library, dict):
        for entry in library.values():
            bottle = entry.get("bottle") if isinstance(entry, dict) else None
            raw = bottle.get("path") if isinstance(bottle, dict) else None
            if raw and Path(str(raw)).is_absolute() and (Path(str(raw)) / "bottle.yml").is_file():
                found.append(Path(str(raw)))
    unique: dict[object, Path] = {}
    for path in found:
        unique.setdefault(_identity(path), path)
    return list(unique.values())


def _bottles_covers(root: Path) -> dict[tuple[str, str], Path]:
    """Library artwork Bottles downloaded (SteamGridDB): (bottle, program id) → image."""
    try:
        import yaml

        library = yaml.safe_load((root / "library.yml").read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    covers: dict[tuple[str, str], Path] = {}
    if not isinstance(library, dict):
        return covers
    for entry in library.values():
        if not isinstance(entry, dict):
            continue
        thumbnail = str(entry.get("thumbnail") or "")
        bottle = entry.get("bottle") if isinstance(entry.get("bottle"), dict) else {}
        if thumbnail.startswith("grid:"):
            image = root / "grids" / thumbnail.removeprefix("grid:")
            if image.is_file():
                covers[(str(bottle.get("name") or ""), str(entry.get("id") or ""))] = image
    return covers


def discover_bottles(roots: Iterable[Path] | None = None) -> list[Game]:
    """Programs added to Bottles (native or Flatpak), one game per program."""
    try:
        import yaml
    except ImportError:
        return []
    pending: list[tuple[str, str, Path, dict[str, object]]] = []
    seen: set[str] = set()
    for root in roots or bottles_data_roots():
        if not root.is_dir():
            continue
        covers = _bottles_covers(root)
        for bottle_dir in _bottle_dirs(root):
            bottle_dir = bottle_dir.resolve()
            config = bottle_dir / "bottle.yml"
            try:
                document = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            if not isinstance(document, dict):
                continue
            bottle_name = str(document.get("Name") or bottle_dir.name)
            programs = document.get("External_Programs")
            if not isinstance(programs, dict):
                continue
            for program_id, program in programs.items():
                if not isinstance(program, dict) or program.get("removed"):
                    continue
                raw = program.get("path")
                if not raw:
                    continue
                executable = Path(os.path.expandvars(str(raw))).expanduser()
                if not executable.is_absolute():
                    executable = bottle_dir / executable
                if executable.suffix.casefold() != ".exe" or not executable.is_file():
                    continue
                executable = executable.resolve()
                game_id = f"bottles:{bottle_name}:{program_id}"
                if game_id in seen:
                    continue
                seen.add(game_id)
                name = str(program.get("name") or executable.stem)
                cover = covers.get((bottle_name, str(program_id)))
                pending.append((game_id, name, bottles_install_root(executable), dict(
                    app_id=str(program_id), config_path=config, prefix=bottle_dir,
                    bottle=bottle_name, program=name, preferred=executable,
                    cover_url=cover.as_uri() if cover else None,
                )))
    return _build_games(pending, "Bottles")


def discover_games() -> list[Game]:
    with ThreadPoolExecutor(max_workers=4) as pool:
        providers = [
            pool.submit(provider)
            for provider in (discover_steam, discover_heroic, discover_lutris, discover_bottles)
        ]
        games = [game for future in providers for game in future.result()]
    unique = {game.id: game for game in games}
    return sorted(unique.values(), key=lambda game: game.name.casefold())
