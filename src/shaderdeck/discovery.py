from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Iterable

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


def find_windows_executables(directory: Path, limit: int = 250) -> list[Path]:
    if not directory.is_dir():
        return []
    found: list[Path] = []
    try:
        for path in directory.rglob("*"):
            if len(found) >= limit:
                break
            relative = str(path.relative_to(directory)).casefold().replace("\\", "/")
            wine_system = (
                relative.startswith("drive_c/windows/")
                or relative.startswith("drive_c/program files/windows")
                or relative.startswith("drive_c/program files (x86)/windows")
            )
            if (
                path.is_file() and not path.is_symlink() and not wine_system
                and path.suffix.lower() == ".exe"
            ):
                found.append(path)
    except (OSError, PermissionError):
        pass
    return sorted(found, key=lambda path: executable_score(path, directory), reverse=True)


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


def _game(game_id: str, name: str, store: str, install_dir: Path, **kwargs: object) -> Game:
    executables = find_windows_executables(install_dir)
    executable = executables[0] if executables else None
    engine = detect_engine(install_dir, executables)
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
    if (directory / "Engine/Binaries").is_dir():
        return "Unreal Engine 4/5"
    try:
        if next(directory.glob("**/Content/Paks/*.pak"), None) is not None:
            return "Unreal Engine 4/5"
    except OSError:
        pass
    try:
        if next(directory.glob("**/UnityPlayer.dll"), None) is not None:
            return "Unity"
        if next(directory.glob("**/*_Data/globalgamemanagers"), None) is not None:
            return "Unity"
    except OSError:
        pass
    try:
        # Source 2 uses engine2.dll/gameinfo.gi and needs a different mod. Keep
        # this fallback deliberately limited to recognizable Source 1 layouts.
        engine_dll = next(directory.glob("**/bin/engine.dll"), None)
        gameinfo = next(directory.glob("**/gameinfo.txt"), None)
        if engine_dll and gameinfo:
            return "Source Engine 1"
    except OSError:
        pass
    return None


def discover_steam(roots: Iterable[Path] | None = None) -> list[Game]:
    home = Path.home()
    roots = list(roots or [
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
    ])
    games: dict[str, Game] = {}
    for root in roots:
        for library in steam_library_paths(root):
            steamapps = library / "steamapps"
            if not steamapps.is_dir():
                continue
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
                cached_cover = find_steam_cover(root, app_id)
                games[f"steam:{app_id}"] = _game(
                    f"steam:{app_id}", name, "Steam", install_dir,
                    app_id=app_id, prefix=prefix if prefix.exists() else None,
                    cover_url=(cached_cover.as_uri() if cached_cover else
                               f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_600x900_2x.jpg"),
                )
    return list(games.values())


def _read_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def discover_heroic(candidates: Iterable[Path] | None = None) -> list[Game]:
    home = Path.home()
    candidates = list(candidates or [
        home / ".config/heroic/legendaryConfig/legendary/installed.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/legendaryConfig/legendary/installed.json",
        home / ".config/legendary/installed.json",
        home / ".config/heroic/gog_store/installed.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/gog_store/installed.json",
        home / ".config/heroic/nileConfig/nile/installed.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/nileConfig/nile/installed.json",
    ])
    games: dict[str, Game] = {}
    artwork: dict[str, str] = {}
    artwork_files = [
        home / ".config/heroic/store_cache/legendary_library.json",
        home / ".config/heroic/store_cache/gog_library.json",
        home / ".config/heroic/store_cache/nile_library.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/store_cache/legendary_library.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/store_cache/gog_library.json",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic/store_cache/nile_library.json",
    ]

    def collect_art(value: object) -> None:
        if isinstance(value, dict):
            app_name, cover = value.get("app_name"), value.get("art_cover")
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

    for candidate in candidates:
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
                or entry.get("product_id") or fallback_id or install_dir.name
            )
            name = str(entry.get("title") or entry.get("name") or app_id)
            games[f"heroic:{app_id}"] = _game(
                f"heroic:{app_id}", name, "Heroic", install_dir, app_id=str(app_id),
                cover_url=artwork.get(app_id),
            )
    return list(games.values())


def discover_lutris(database: Path | None = None) -> list[Game]:
    database = database or Path.home() / ".local/share/lutris/pga.db"
    if not database.exists():
        return []
    games: list[Game] = []
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(games)")}
        wanted = [column for column in ("id", "name", "directory", "exe", "executable", "slug", "service") if column in columns]
        if not {"id", "name", "directory"}.issubset(wanted):
            return []
        for row in connection.execute(f"SELECT {', '.join(wanted)} FROM games"):
            entry = dict(zip(wanted, row))
            install_dir = Path(os.path.expandvars(str(entry["directory"] or ""))).expanduser()
            if not install_dir.is_dir():
                continue
            game = _game(
                f"lutris:{entry['id']}", str(entry["name"]), "Lutris", install_dir,
                app_id=str(entry["id"]),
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


def discover_games() -> list[Game]:
    games = discover_steam() + discover_heroic() + discover_lutris()
    unique = {game.id: game for game in games}
    return sorted(unique.values(), key=lambda game: game.name.casefold())
