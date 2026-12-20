from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
import threading
import time
import urllib.request
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from collections.abc import Iterable
from pathlib import Path
from . import net

from .ini_templates import parse_ini_template
from .limiters import Limiter, is_pe_file
from . import asi_loader, hdr, neural, optiscaler, progress, reframework
from .rules import EMPTY as EMPTY_RULES, UE_RENODX_DEFAULTS, GameRules, RulesService, unreal_major
from .vulkan import (
    LAYER_KEYS, VULKAN_PROXY, LayerRegistration, VulkanLoaderService, add_layer,
    layer_manifest, prefix_for, remove_layer, windows_path,
)
from .models import (
    Game, GameInstall, InstallHealth, LumaMod, ManagedFile,
    ManagedFileIssue, RenoDxMod,
)


RESHade_TAGS_API = "https://api.github.com/repos/crosire/reshade/tags?per_page=20"
RESHade_DOWNLOAD = "https://reshade.me/downloads/ReShade_Setup_{version}_Addon.exe"
PROXY_NAMES = {"dxgi.dll", "d3d11.dll", "d3d10.dll", "d3d9.dll", "opengl32.dll", VULKAN_PROXY,
               asi_loader.RESHADE_ASI}
UE_EXTENDED_FILENAME = "renodx-ue-extended.addon64"
UE_ENGINE_HDR = {
    "r.AllowHDR": "1",
    "r.HDR.EnableHDROutput": "1",
    "r.HDR.Display.OutputDevice": "3",
    "r.HDR.Display.ColorGamut": "2",
    "r.HDR.UI.CompositeMode": "1",
}
UE_ENGINE_LUT = {"r.LUT.UpdateEveryFrame": "1"}
UNITY_ADDON_MARKER = "renodx-unityengine.addon"
# Written to a new ReShade.ini. Effect Runtime Sync only matters for multiple
# runtimes in one game; Generic Depth stays on because depth-based shaders
# (ambient occlusion, depth of field) need it.
RESHADE_INI_DEFAULTS = {
    "ADDON": {"DisabledAddons": "Effect Runtime Sync"},
    "GENERAL": {
        "EffectSearchPaths": ".\\reshade-shaders\\Shaders\\**",
        "TextureSearchPaths": ".\\reshade-shaders\\Textures\\**",
    },
    "OVERLAY": {"TutorialProgress": "4", "VariableListUseTabs": "1"},
}


@dataclass(frozen=True, slots=True)
class RenoDxIniPlan:
    """What a RenoDX install writes besides the add-on file itself."""
    defaults: dict[str, str] = field(default_factory=dict)   # [renodx], only when missing
    forced: dict[str, str] = field(default_factory=dict)     # [renodx], always set
    engine: dict[str, dict[str, str]] = field(default_factory=dict)  # Engine.ini, only when missing
    summary: str = ""

    @property
    def empty(self) -> bool:
        return not (self.defaults or self.forced or self.engine)


class InstallError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Conflict:
    path: Path
    edited: bool  # True: ShaderDeck installed it and it changed since; False: ShaderDeck didn't create it


class FileConflict(InstallError):
    """Files an install would replace without consent: every one the install found, not just the first."""

    def __init__(self, conflicts: "list[Conflict] | Path"):
        if isinstance(conflicts, Path):
            conflicts = [Conflict(conflicts, False)]
        self.conflicts = list(conflicts)
        self.path = self.conflicts[0].path
        names = ", ".join(conflict.path.name for conflict in self.conflicts)
        super().__init__(f"{names} would be replaced; back up first")


def is_config_file(path: Path) -> bool:
    """Settings files (ReShade.ini, Engine.ini, OptiScaler.ini…) are backed up without asking:
    games and mods rewrite them constantly, so a prompt for them would appear on almost every install."""
    return path.suffix.casefold() == ".ini"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def version_key(version: str) -> tuple[int, ...]:
    """Convert a dotted release number into a value suitable for comparison."""
    match = re.search(r"\d+(?:\.\d+)+", version)
    return tuple(int(part) for part in match.group(0).split(".")) if match else ()


def is_newer_version(available: str, installed: str) -> bool:
    available_key, installed_key = version_key(available), version_key(installed)
    if not available_key or not installed_key:
        return False
    width = max(len(available_key), len(installed_key))
    return available_key + (0,) * (width - len(available_key)) > installed_key + (0,) * (width - len(installed_key))


def remote_artifact_version(url: str) -> str:
    """Return a stable fingerprint without downloading the artifact body."""
    latest = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/releases/latest", url)
    if latest:  # a release whose asset names change (OptiScaler): its tag is the version
        tag = net.github_latest_tag(latest.group(1))
        if not tag:
            raise OSError(f"No release found for {latest.group(1)}")
        return tag
    if url == optiscaler.NIGHTLY_URL:
        tag = optiscaler.newest_nightly(net.fetch(url, stale_ok=False).decode("utf-8", "replace"))
        if not tag:
            raise OSError("No OptiScaler nightly build found")
        return tag
    request = net.request(url, method="HEAD")
    with urllib.request.urlopen(request, timeout=20) as response:
        resolved = urllib.parse.urlsplit(response.geturl())
        stable_url = urllib.parse.urlunsplit((resolved.scheme, resolved.netloc, resolved.path, "", ""))
        values = [
            stable_url,
            response.headers.get("ETag", ""),
            response.headers.get("Last-Modified", ""),
            response.headers.get("Content-Length", ""),
        ]
    return hashlib.sha256("\n".join(values).encode()).hexdigest()


def pe_architecture(path: Path) -> int:
    """Return 32 or 64 after reading the PE COFF machine field."""
    with path.open("rb") as source:
        header = source.read(64)
        if len(header) < 64 or header[:2] != b"MZ":
            raise InstallError(f"{path.name} is not a Windows executable")
        offset = struct.unpack_from("<I", header, 60)[0]
        source.seek(offset)
        if source.read(4) != b"PE\0\0":
            raise InstallError(f"{path.name} has an invalid PE header")
        machine = struct.unpack("<H", source.read(2))[0]
    if machine == 0x8664:
        return 64
    if machine == 0x14C:
        return 32
    raise InstallError(f"Unsupported executable architecture 0x{machine:04x}")


class InstallStore:
    """installs.json. Installs, update checks and the UI save from different threads: every read-modify-write
    holds one lock, and each write goes to its own temporary file, so a save can't lose another game's record
    or move a half-written file into place."""

    def __init__(self, path: Path):
        self.path = path
        # Called as observer(game_id, before, after) after every change (history.History.observe).
        self.observer = None
        self._lock = threading.RLock()

    def all(self) -> dict[str, GameInstall]:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text())
                return {key: GameInstall.from_dict(value) for key, value in raw.items()}
            except (OSError, ValueError, TypeError):
                return {}

    def get(self, game_id: str) -> GameInstall | None:
        return self.all().get(game_id)

    def save(self, install: GameInstall) -> None:
        with self._lock:
            values = self.all()
            before = values.get(install.game_id)
            values[install.game_id] = install
            self._write(values)
        self._notify(install.game_id, before, install)

    def update(self, game_id: str, change) -> GameInstall | None:
        """Re-read one record, apply change(install) and save it, all under the lock: for writers that hold a
        copy read earlier (the update check), so they never write back files an install added meanwhile."""
        with self._lock:
            install = self.get(game_id)
            if install is None:
                return None
            change(install)
            self.save(install)
            return install

    def remove(self, game_id: str) -> None:
        with self._lock:
            values = self.all()
            before = values.pop(game_id, None)
            self._write(values)
        self._notify(game_id, before, None)

    def _write(self, values: dict[str, GameInstall]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w") as handle:
                json.dump({key: value.to_dict() for key, value in values.items()}, handle, indent=2)
            os.replace(name, self.path)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def _notify(self, game_id: str, before: GameInstall | None, after: GameInstall | None) -> None:
        if self.observer:
            try:
                self.observer(game_id, before, after)
            except Exception:  # noqa: BLE001 - history must never break an install
                pass


class Installer:
    def __init__(self, cache_dir: Path, store: InstallStore, rules: RulesService | None = None):
        self.cache_dir = cache_dir
        self.store = store
        self.vulkan = VulkanLoaderService(cache_dir)
        self.rules = rules
        # Preferences › HDR: written into RenoDX and Luma when a game has no peak brightness of its own.
        self.default_peak_nits: int | None = None

    def game_rules(self, game: Game) -> GameRules:
        return self.rules.current.lookup(game.name) if self.rules else EMPTY_RULES

    @staticmethod
    def _request(url: str) -> urllib.request.Request:
        return net.request(url)

    def latest_reshade_version(self) -> str:
        tags = net.fetch_json(RESHade_TAGS_API)
        versions = []
        for item in tags:
            match = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})", str(item.get("name", "")))
            if match:
                versions.append((tuple(int(part) for part in match.group(1).split(".")), match.group(1)))
        if not versions:
            raise InstallError("Could not determine the latest ReShade release")
        return max(versions)[1]

    def _download(self, url: str, destination: Path, label: str = "files") -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        try:
            with urllib.request.urlopen(self._request(url), timeout=60) as response, temporary.open("wb") as output:
                progress.download(response, output, label)
            temporary.replace(destination)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        return destination

    def download_reshade(self, version: str) -> Path:
        archive = self.cache_dir / f"ReShade_Setup_{version}_Addon.exe"
        if not archive.exists():
            self._download(RESHade_DOWNLOAD.format(version=version), archive, "ReShade")
        if not zipfile.is_zipfile(archive):
            archive.unlink(missing_ok=True)
            raise InstallError("The downloaded ReShade installer is not a valid archive")
        return archive

    def verify(self, game_id: str) -> InstallHealth:
        """Compare every managed file with the checksum recorded at installation."""
        install = self.store.get(game_id)
        if not install:
            return InstallHealth(0)
        issues: list[ManagedFileIssue] = []
        for item in install.files:
            path = Path(item.path)
            if not path.is_file():
                issues.append(ManagedFileIssue(path, item.component, "missing"))
                continue
            try:
                current = sha256(path)
            except OSError:
                issues.append(ManagedFileIssue(path, item.component, "unreadable"))
                continue
            # INI files are live configuration rather than immutable payloads.
            # ShaderDeck, ReShade, and games may all update them legitimately;
            # their presence/readability is what matters for installation health.
            if current != item.sha256 and path.suffix.casefold() not in {".ini", ".toml"}:
                issues.append(ManagedFileIssue(path, item.component, "modified"))
        return InstallHealth(len(install.files), tuple(issues))

    def _record_copy(
        self, source: Path, destination: Path, component: str, install: GameInstall,
        allow_backup: bool, force_layer_backup: bool = False,
    ) -> None:
        existing = next((item for item in install.files if Path(item.path) == destination), None)
        backup: Path | None = Path(existing.backup) if existing and existing.backup else None
        previous_component = existing.previous_component if existing else None
        modified = bool(existing and destination.exists() and sha256(destination) != existing.sha256)
        config = is_config_file(destination)
        if destination.exists() and (not existing or force_layer_backup or modified):
            if not allow_backup and not config:
                raise FileConflict([Conflict(destination, modified)])
        if config and existing and modified and not force_layer_backup and existing.previous_component:
            # A settings file layered over another component's (RenoDX's keys in ReShade.ini), edited since:
            # the snapshot from before the layer would undo those edits on removal, so it goes, and removal
            # keeps the file as it is then.
            if backup:
                backup.unlink(missing_ok=True)
            backup = None
        elif config and existing and modified and not force_layer_backup and backup and backup.exists():
            # Settings files change all the time (ReShade rewrites its own ini); one backup is enough.
            pass
        elif destination.exists() and (not existing or force_layer_backup or modified):
            backup = destination.with_name(f"{destination.name}.shaderdeck-backup-{int(time.time())}")
            shutil.copy2(destination, backup)
            if force_layer_backup and existing and existing.component != component:
                previous_component = existing.component
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.shaderdeck-tmp")
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
        install.files = [item for item in install.files if Path(item.path) != destination]
        install.files.append(ManagedFile(
            path=str(destination), component=component, sha256=sha256(destination),
            backup=str(backup) if backup else None,
            previous_component=previous_component,
        ))

    @staticmethod
    def _preflight_copy(destination: Path, install: GameInstall, allow_backup: bool,
                        found: list[Conflict] | None = None) -> None:
        """Raise before an install changes anything that needs consent. With `found`, collect instead.

        Settings files never ask: they are backed up without asking (see _record_copy)."""
        if allow_backup or not destination.exists() or is_config_file(destination):
            return
        existing = next((item for item in install.files if Path(item.path) == destination), None)
        modified = bool(existing and sha256(destination) != existing.sha256)
        if not existing or modified:
            if found is None:
                raise FileConflict([Conflict(destination, modified)])
            if all(conflict.path != destination for conflict in found):
                found.append(Conflict(destination, modified))

    @classmethod
    def _preflight_all(cls, destinations: Iterable[Path], install: GameInstall, allow_backup: bool) -> None:
        """One FileConflict naming every file that needs consent."""
        found: list[Conflict] = []
        for destination in destinations:
            cls._preflight_copy(destination, install, allow_backup, found)
        if found:
            raise FileConflict(found)

    def edited_files(self, game_id: str, component: str | None) -> list[Path]:
        """Files a removal leaves behind because they changed after ShaderDeck installed them."""
        install = self.store.get(game_id)
        if not install:
            return []
        if component == "reshade":
            removed = lambda item: item.component not in {"reframework", "asi", "optiscaler"}  # noqa: E731
        else:
            removed = lambda item: component is None or item.component == component  # noqa: E731
        edited = []
        for item in install.files:
            path = Path(item.path)
            try:
                if removed(item) and path.is_file() and sha256(path) != item.sha256:
                    edited.append(path)
            except OSError:
                continue
        return edited

    @staticmethod
    def _ini_with_missing_values(
        content: str, additions: dict[str, dict[str, str]],
    ) -> str:
        """Add missing INI values without rewriting user formatting or overrides."""
        newline = "\r\n" if "\r\n" in content else "\n"
        lines = content.splitlines()
        sections: dict[str, tuple[int, int]] = {}
        headers: list[tuple[str, int]] = []
        for index, line in enumerate(lines):
            match = re.match(r"^\s*\[([^]]+)]\s*$", line)
            if match:
                headers.append((match.group(1).casefold(), index))
        for position, (name, start) in enumerate(headers):
            end = headers[position + 1][1] if position + 1 < len(headers) else len(lines)
            sections[name] = (start, end)

        pending_sections: list[tuple[str, dict[str, str]]] = []
        insertions: list[tuple[int, list[str]]] = []
        for section, values in additions.items():
            bounds = sections.get(section.casefold())
            if not bounds:
                pending_sections.append((section, values))
                continue
            _start, end = bounds
            existing_keys = {
                match.group(1).strip().casefold()
                for line in lines[_start + 1:end]
                if (match := re.match(r"^\s*([^;#][^=]*)=", line))
            }
            missing = [f"{key}={value}" for key, value in values.items() if key.casefold() not in existing_keys]
            if missing:
                insertions.append((end, missing))
        for index, values in sorted(insertions, reverse=True):
            lines[index:index] = values
        for section, values in pending_sections:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(f"[{section}]")
            lines.extend(f"{key}={value}" for key, value in values.items())
        return newline.join(lines) + (newline if lines else "")

    @staticmethod
    def _ini_with_values(content: str, additions: dict[str, dict[str, str]]) -> str:
        """Set selected INI values while retaining unrelated lines and formatting."""
        newline = "\r\n" if "\r\n" in content else "\n"
        lines = content.splitlines()
        wanted = {section.casefold(): values for section, values in additions.items()}
        wanted_keys = {
            section: {key.casefold(): key for key in values}
            for section, values in wanted.items()
        }
        found: dict[str, set[str]] = {section: set() for section in wanted}
        seen_sections: set[str] = set()
        current: str | None = None
        result: list[str] = []

        def append_missing(section: str | None) -> None:
            if section not in wanted:
                return
            result.extend(
                f"{key}={value}" for key, value in wanted[section].items()
                if key.casefold() not in found[section]
            )

        for line in lines:
            header = re.match(r"^\s*\[([^]]+)]\s*$", line)
            if header:
                append_missing(current)
                current = header.group(1).casefold()
                seen_sections.add(current)
                result.append(line)
                continue
            match = re.match(r"^(\s*)([^;#][^=]*?)(\s*)=(.*)$", line)
            key = match.group(2).strip().casefold() if match else None
            if current in wanted and key in wanted_keys[current]:
                canonical = wanted_keys[current][key]
                if key not in found[current]:
                    result.append(
                        f"{match.group(1)}{canonical}{match.group(3)}={wanted[current][canonical]}"
                    )
                    found[current].add(key)
                continue
            result.append(line)
        append_missing(current)
        for section, values in additions.items():
            if section.casefold() in seen_sections:
                continue
            if result and result[-1].strip():
                result.append("")
            result.append(f"[{section}]")
            result.extend(f"{key}={value}" for key, value in values.items())
        return newline.join(result) + (newline if result else "")

    @staticmethod
    def _restored_managed_file(item: ManagedFile, path: Path) -> ManagedFile | None:
        backup = Path(item.backup) if item.backup else None
        if not backup or not backup.exists():
            return None
        backup.replace(path)
        if not item.previous_component:
            return None
        return ManagedFile(str(path), item.previous_component, sha256(path))

    @staticmethod
    def _ue_project_name(game: Game) -> str:
        if game.executable:
            parts = game.executable.parts
            for index, part in enumerate(parts):
                if part.casefold() == "binaries" and index:
                    return parts[index - 1]
            stem = re.sub(r"(?i)-(?:win(?:32|64)|windows)-shipping$", "", game.executable.stem)
            if stem and stem.casefold() not in {"game", "launcher", "start"}:
                return stem
        cleaned = re.sub(r"[^A-Za-z0-9]+", "", game.name)
        return cleaned or "ShaderDeckGame"

    @classmethod
    def _ue_engine_ini(cls, game: Game) -> Path | None:
        """Resolve Unreal's per-user Engine.ini inside a Proton/Wine prefix."""
        if not game.prefix or not game.prefix.is_dir():
            return None
        users = game.prefix / "drive_c" / "users"
        if not users.is_dir():
            return None
        project = cls._ue_project_name(game)
        wanted = {
            re.sub(r"[^a-z0-9]", "", value.casefold())
            for value in (project, game.name)
        }
        config_dirs: list[Path] = []
        for user in users.iterdir():
            local = user / "AppData" / "Local"
            if not local.is_dir():
                continue
            for platform in ("Windows", "WindowsNoEditor", "WinGDK"):
                config_dirs.extend(local.glob(f"*/Saved/Config/{platform}"))
        if config_dirs:
            scored = []
            for directory in config_dirs:
                project_dir = directory.parents[2].name
                normalized = re.sub(r"[^a-z0-9]", "", project_dir.casefold())
                score = 2 if normalized in wanted else 0
                score += 1 if (directory / "Engine.ini").exists() else 0
                scored.append((score, directory))
            scored.sort(key=lambda item: item[0], reverse=True)
            if len(scored) == 1 or scored[0][0] > scored[1][0]:
                return scored[0][1] / "Engine.ini"

        user_dirs = [path for path in users.iterdir() if path.is_dir()]
        if not user_dirs:
            return None
        user = next((path for path in user_dirs if path.name.casefold() == "steamuser"), user_dirs[0])
        return user / "AppData" / "Local" / project / "Saved" / "Config" / "Windows" / "Engine.ini"

    @staticmethod
    def _is_ue_extended(mod: RenoDxMod, source: Path) -> bool:
        url_name = Path((mod.url or "").split("?", 1)[0]).name.casefold()
        return source.name.casefold() == UE_EXTENDED_FILENAME or url_name == UE_EXTENDED_FILENAME

    @staticmethod
    def _is_unity_generic(mod: RenoDxMod, source: Path) -> bool:
        return UNITY_ADDON_MARKER in f"{mod.url or ''} {source.name}".casefold()

    def renodx_ini_plan(self, game: Game, mod: RenoDxMod, source: Path) -> RenoDxIniPlan:
        """Decide the [renodx] and Engine.ini settings for this game and add-on.

        UE-Extended follows RHI's per-game database: "native" games keep their
        own HDR (HDR path, no Engine.ini HDR), "ini" games also get Unreal's HDR
        output switched on in Engine.ini, and "upgrade" games use the SDR
        upgrade path with a specific texture upgrade. Without an entry, Unreal 4
        games get the SDR path and Unreal 5 games the HDR path with Engine.ini.
        """
        rules = self.game_rules(game)
        forced = dict(rules.renodx_ini)
        if self._is_ue_extended(mod, source):
            if rules.unreal:
                sdr, engine_hdr = rules.unreal.sdr_path, rules.unreal.engine_hdr
                forced = {**rules.unreal.upgrades, **forced}
                why = {"native": "uses the game's own HDR", "ini": "turns on Unreal's HDR output",
                       "upgrade": "upgrades the SDR image", None: "upgrades the SDR image"}[rules.unreal.method]
                summary = f"UE-Extended {why} (from RHI's database)"
            else:
                major = unreal_major(rules, game.install_dir, game.executable)
                sdr = major == 4
                engine_hdr = rules.ue_hdr if rules.ue_hdr is not None else major != 4
                summary = ("UE-Extended upgrades the SDR image (Unreal Engine 4)" if sdr
                           else "UE-Extended turns on Unreal's HDR output"
                           + (" (Unreal Engine 5)" if major == 5 else ""))
            if rules.custom_engine_ini:
                engine_hdr = False
            engine: dict[str, dict[str, str]] = {}
            if engine_hdr:
                engine["SystemSettings"] = dict(UE_ENGINE_HDR)
            if rules.ue_lut is not False:
                engine["/Script/Engine.RendererSettings"] = dict(UE_ENGINE_LUT)
            return RenoDxIniPlan(
                {**UE_RENODX_DEFAULTS, "Set_Path": "1" if sdr else "0"}, forced, engine, summary,
            )
        if self._is_unity_generic(mod, source) and rules.unity_upgrades:
            forced = {**rules.unity_upgrades, **forced}
            return RenoDxIniPlan({}, forced, {}, "Unity add-on with this game's upgrade settings")
        return RenoDxIniPlan({}, forced, {}, "Game-specific RenoDX settings" if forced else "")

    def _configure_renodx_ini(
        self, game: Game, install: GameInstall, plan: RenoDxIniPlan, target_dir: Path, allow_backup: bool,
        reset: bool = False,
    ) -> set[Path]:
        """Writes the plan; defaults only fill in missing keys unless `reset` (Reset RenoDX settings)."""
        targets: set[Path] = set()
        if plan.empty:
            return targets
        reshade_ini = target_dir / "ReShade.ini"
        with tempfile.TemporaryDirectory(prefix="shaderdeck-renodx-config-") as temporary:
            if plan.defaults or plan.forced:
                content = reshade_ini.read_text(errors="replace") if reshade_ini.exists() else ""
                if plan.defaults:
                    write = self._ini_with_values if reset else self._ini_with_missing_values
                    content = write(content, {"renodx": plan.defaults})
                if plan.forced:
                    content = self._ini_with_values(content, {"renodx": plan.forced})
                reshade_source = Path(temporary) / "ReShade.ini"
                reshade_source.write_text(content)
                existing = next(
                    (item for item in install.files if Path(item.path) == reshade_ini), None,
                )
                self._record_copy(
                    reshade_source, reshade_ini, "renodx", install,
                    allow_backup or existing is not None,
                    force_layer_backup=bool(existing and existing.component != "renodx"),
                )
                targets.add(reshade_ini)
            engine_ini = self._ue_engine_ini(game) if plan.engine else None
            if engine_ini:
                if engine_ini.exists():
                    engine_ini.chmod(engine_ini.stat().st_mode | 0o200)
                engine_content = engine_ini.read_text(errors="replace") if engine_ini.exists() else ""
                engine_source = Path(temporary) / "Engine.ini"
                write = self._ini_with_values if reset else self._ini_with_missing_values
                engine_source.write_text(write(engine_content, plan.engine))
                self._record_copy(engine_source, engine_ini, "renodx", install, allow_backup)
                # Unreal rewrites Engine.ini on exit and would drop the keys.
                engine_ini.chmod(engine_ini.stat().st_mode & ~0o222)
                targets.add(engine_ini)
        return targets

    def reset_renodx_settings(self, game: Game, mod: RenoDxMod) -> RenoDxIniPlan:
        """Sets RenoDX's game settings back to what this game needs now, replacing older or edited values.

        Installs from before the per-game rules kept values such as Set_Path=0 and Upgrade_*=0, because
        installs only add missing keys."""
        install = self.store.get(game.id)
        if not install or not install.renodx_name:
            raise InstallError("Install RenoDX first")
        addon = next((Path(item.path) for item in install.files if item.component == "renodx"
                      and Path(item.path).suffix.casefold() in {".addon64", ".addon32"}), None)
        if not addon:
            raise InstallError("The RenoDX add-on file is missing; reinstall RenoDX")
        plan = self.renodx_ini_plan(game, mod, addon)
        if plan.empty:
            raise InstallError("This RenoDX add-on has no game settings to reset")
        self._configure_renodx_ini(game, install, plan, addon.parent, True, reset=True)
        self.store.save(install)
        return plan

    def peak_nits_for(self, install: GameInstall) -> int | None:
        return install.peak_nits if install.peak_nits is not None else self.default_peak_nits

    def _configure_peak_nits(self, install: GameInstall, peak_nits: int) -> Path:
        """RenoDX: the peak in ReShade.ini's [renodx-preset1..3], in the spelling the add-on reads."""
        if not hdr.MIN_NITS <= peak_nits <= hdr.MAX_NITS:
            raise InstallError(f"Peak brightness must be between {hdr.MIN_NITS} and {hdr.MAX_NITS} nits")
        record = self._reshade_ini_record(install)
        destination = Path(record.path)
        if not destination.is_file():
            raise InstallError("ReShade.ini is missing; repair ReShade first")
        addons = [
            Path(item.path) for item in install.files
            if item.component == "renodx" and Path(item.path).suffix.casefold() in {".addon64", ".addon32"}
        ]
        content = hdr.set_preset_nits(
            destination.read_text(errors="replace"), peak_nits, hdr.addon_spellings(addons),
        )
        with tempfile.TemporaryDirectory(prefix="shaderdeck-peak-") as temporary:
            source = Path(temporary) / "ReShade.ini"
            source.write_text(content)
            self._record_copy(
                source, destination, "renodx", install, True,
                force_layer_backup=record.component != "renodx",
            )
        return destination

    def _configure_luma_peak(self, install: GameInstall, peak_nits: int) -> None:
        """Luma: ScenePeakWhite in ReShade.ini's [Luma] (add-on builds) or in Luma.toml (standalone)."""
        files = [item for item in install.files if item.component == "luma"]
        if not files:
            return
        if any(Path(item.path).suffix.casefold() in {".addon", ".addon64", ".addon32"} for item in files):
            record = self._reshade_ini_record(install)
            path = Path(record.path)
            if not path.is_file():
                raise InstallError("ReShade.ini is missing; repair ReShade first")
            path.write_text(hdr.set_section_value(
                path.read_text(errors="replace"), hdr.LUMA_SECTION, hdr.LUMA_KEY, str(peak_nits),
            ))
            record.sha256 = sha256(path)
            return
        folder = min((Path(item.path).parent for item in files), key=lambda folder: len(folder.parts))
        path = folder / "Luma" / "Luma.toml"
        if not path.is_file():
            path = folder / "Luma.toml"
        created = not path.exists()
        path.write_text(hdr.set_section_value(
            "" if created else path.read_text(errors="replace"),
            hdr.LUMA_SECTION, hdr.LUMA_KEY, str(peak_nits), " = ",
        ))
        managed = next((item for item in install.files if Path(item.path) == path), None)
        if managed:
            managed.sha256 = sha256(path)
        elif created:
            # Removing Luma takes it away again; Luma itself adds the rest of its settings later.
            install.files.append(ManagedFile(str(path), "luma", sha256(path), None))

    def set_peak_nits(self, game_id: str, peak_nits: int) -> GameInstall:
        install = self.store.get(game_id)
        if not install or not (install.renodx_name or install.luma_name):
            raise InstallError("Install RenoDX or Luma before setting peak brightness")
        self._write_peak_nits(install, peak_nits)
        install.peak_nits = peak_nits
        self.store.save(install)
        return install

    def _write_peak_nits(self, install: GameInstall, peak_nits: int) -> None:
        if install.renodx_name:
            self._configure_peak_nits(install, peak_nits)
        if install.luma_name:
            self._configure_luma_peak(install, peak_nits)

    def peak_nits_games(self) -> list[GameInstall]:
        return [install for install in self.store.all().values() if install.renodx_name or install.luma_name]

    def apply_peak_nits_everywhere(self, peak_nits: int) -> tuple[int, list[str]]:
        """Preferences › Apply to Installed Games: every game with RenoDX or Luma. (count, failures)."""
        count, failures = 0, []
        for install in self.peak_nits_games():
            try:
                self._write_peak_nits(install, peak_nits)
                install.peak_nits = peak_nits
                self.store.save(install)
                count += 1
            except (InstallError, OSError) as error:
                failures.append(f"{install.game_name or install.game_id}: {error}")
        return count, failures

    @staticmethod
    def _remove_stale_component_files(
        install: GameInstall, component: str, current_paths: set[Path],
    ) -> None:
        kept: list[ManagedFile] = []
        for item in install.files:
            path = Path(item.path)
            if item.component != component or path in current_paths:
                kept.append(item)
                continue
            if not path.exists():
                if item.backup and Path(item.backup).exists():
                    restored = Installer._restored_managed_file(item, path)
                    if restored:
                        kept.append(restored)
            elif sha256(path) == item.sha256:
                path.unlink()
                if item.backup and Path(item.backup).exists():
                    restored = Installer._restored_managed_file(item, path)
                    if restored:
                        kept.append(restored)
            else:
                # Preserve modified files and their ownership record; uninstall
                # must continue to avoid deleting user changes.
                kept.append(item)
        install.files = kept

    def install_reshade(
        self, game: Game, proxy_name: str = "dxgi.dll", allow_backup: bool = False,
        archive: Path | None = None, version: str | None = None,
        target_dir: Path | None = None,
    ) -> GameInstall:
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if proxy_name not in PROXY_NAMES:
            raise InstallError("Unsupported graphics API proxy")
        architecture = pe_architecture(game.executable)
        target_dir = target_dir or game.executable.parent
        version = version or self.latest_reshade_version()
        archive = archive or self.download_reshade(version)
        dll_name = f"ReShade{architecture}.dll"
        with zipfile.ZipFile(archive) as contents, tempfile.TemporaryDirectory(prefix="shaderdeck-") as temporary:
            if dll_name not in contents.namelist():
                raise InstallError(f"{dll_name} was not found in the ReShade package")
            contents.extract(dll_name, temporary)
            return self.install_reshade_dll(
                game, Path(temporary) / dll_name, proxy_name, version,
                "stable", version, allow_backup, target_dir,
            )

    def install_reshade_dll(
        self, game: Game, source: Path, proxy_name: str, version: str,
        channel: str, release: str, allow_backup: bool = False,
        target_dir: Path | None = None,
    ) -> GameInstall:
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if proxy_name not in PROXY_NAMES:
            raise InstallError("Unsupported graphics API proxy")
        if channel not in {"stable", "nightly"}:
            raise InstallError("Unsupported ReShade channel")
        target_dir = target_dir or game.executable.parent
        install = self.store.get(game.id) or GameInstall(
            game_id=game.id, game_name=game.name, executable=str(game.executable)
        )
        if proxy_name == asi_loader.RESHADE_ASI and not install.asi_dll:
            raise InstallError("Loading ReShade as an .asi plugin needs the ASI Loader: install it first (Other Tools)")
        if proxy_name == VULKAN_PROXY:
            current_paths = self._install_vulkan_layer(game, source, install, allow_backup, target_dir)
        else:
            proxy_path = target_dir / proxy_name
            if self._owner(install, proxy_path) == "optiscaler":
                # OptiScaler holds this name and loads ReShade itself (LoadReshade=true).
                proxy_path = target_dir / optiscaler.RESHADE_NAME
                install.optiscaler_reshade = proxy_name
                self._set_optiscaler_ini(install, target_dir, "Plugins", "LoadReshade", "true")
            self._claim_dll(install, proxy_path, "reshade", only={"reframework", "asi"})
            self._record_copy(source, proxy_path, "reshade", install, allow_backup)
            current_paths = {proxy_path}
            self._remove_vulkan_layer(install)
        ini = target_dir / "ReShade.ini"
        if not ini.exists():
            overrides = self.game_rules(game).reshade_ini
            ini.write_text(self._ini_with_values("", {**RESHADE_INI_DEFAULTS, **overrides}))
            install.files.append(ManagedFile(str(ini), "reshade", sha256(ini)))
        (target_dir / "reshade-shaders" / "Shaders").mkdir(parents=True, exist_ok=True)
        (target_dir / "reshade-shaders" / "Textures").mkdir(parents=True, exist_ok=True)
        current_paths.update(
            Path(item.path) for item in install.files
            if item.component == "reshade" and Path(item.path).name.casefold() == "reshade.ini"
        )
        self._remove_stale_component_files(install, "reshade", current_paths)
        install.reshade_version = version
        install.reshade_channel = channel
        install.reshade_release = release
        self.store.save(install)
        return install

    def _install_vulkan_layer(
        self, game: Game, source: Path, install: GameInstall, allow_backup: bool, target_dir: Path,
    ) -> set[Path]:
        """Install ReShade as a Vulkan layer loaded by the native Khronos loader."""
        prefix = prefix_for(game)
        if not prefix:
            raise InstallError(
                "ReShade for Vulkan needs the game's Wine prefix. Launch the game once so its prefix exists, then try again."
            )
        architecture = pe_architecture(game.executable)  # type: ignore[arg-type]
        layer_dll = target_dir / f"ReShade{architecture}.dll"
        manifest = target_dir / f"ReShade{architecture}.json"
        loader = target_dir / VULKAN_PROXY
        self._preflight_all((layer_dll, manifest, loader), install, allow_backup)
        with tempfile.TemporaryDirectory(prefix="shaderdeck-vulkan-") as temporary:
            staged_loader = self.vulkan.extract_loader(architecture, Path(temporary) / VULKAN_PROXY)
            staged_manifest = Path(temporary) / manifest.name
            staged_manifest.write_text(layer_manifest(architecture), encoding="utf-8")
            self._record_copy(staged_loader, loader, "reshade", install, allow_backup)
            self._record_copy(staged_manifest, manifest, "reshade", install, allow_backup)
        self._record_copy(source, layer_dll, "reshade", install, allow_backup)
        registration = add_layer(prefix / "system.reg", LAYER_KEYS[architecture], windows_path(manifest))
        previous = LayerRegistration.from_dict(install.vulkan_layer) if install.vulkan_layer else None
        same = bool(previous and (previous.registry, previous.key, previous.value)
                    == (registration.registry, registration.key, registration.value))
        if previous and not same:
            remove_layer(previous)
        if not same:
            # Keep the original record when re-installing so created_key survives.
            install.vulkan_layer = registration.to_dict()
        return {layer_dll, manifest, loader}

    @staticmethod
    def _remove_vulkan_layer(install: GameInstall) -> None:
        if install.vulkan_layer:
            remove_layer(LayerRegistration.from_dict(install.vulkan_layer))
            install.vulkan_layer = None

    def install_renodx(
        self, game: Game, mod: RenoDxMod, allow_backup: bool = False,
        release: str | None = None,
    ) -> GameInstall:
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if not mod.url:
            raise InstallError("This RenoDX entry must be downloaded from its source page")
        filename = Path(mod.url.split("?", 1)[0]).name
        with tempfile.TemporaryDirectory(prefix="shaderdeck-") as temporary:
            source = self._download(mod.url, Path(temporary) / filename, "RenoDX")
            return self.install_renodx_file(game, mod, source, allow_backup, release)

    def install_renodx_setup(
        self, game: Game, mod: RenoDxMod, proxy_name: str = "dxgi.dll",
        allow_backup: bool = False, release: str | None = None,
        source: Path | None = None, reshade_archive: Path | None = None,
        reshade_version: str | None = None,
    ) -> GameInstall:
        """Install ReShade first when RenoDX's required dependency is absent."""
        if source is None:
            if not mod.url:
                raise InstallError("This RenoDX entry must be downloaded from its source page")
            filename = Path(mod.url.split("?", 1)[0]).name
            with tempfile.TemporaryDirectory(prefix="shaderdeck-setup-") as temporary:
                downloaded = self._download(mod.url, Path(temporary) / filename, "RenoDX")
                return self.install_renodx_setup(
                    game, mod, proxy_name, allow_backup, release, downloaded,
                    reshade_archive, reshade_version,
                )
        self._validate_renodx_source(mod, source)
        target_dir = self._renodx_target_dir(game, mod)
        install = self.store.get(game.id)
        source_fallback = self._is_source_fallback(mod)
        if source_fallback:
            proxy_name = "d3d9.dll"
        expected_proxy = target_dir / proxy_name
        reshade_ready = bool(
            install and install.reshade_version and expected_proxy.is_file()
            and any(
                item.component == "reshade" and Path(item.path) == expected_proxy
                for item in install.files
            )
        )
        if not reshade_ready:
            self.install_reshade(
                game, proxy_name, allow_backup,
                archive=reshade_archive, version=reshade_version,
                target_dir=target_dir,
            )
        return self.install_renodx_file(
            game, mod, source, allow_backup, release, target_dir=target_dir,
        )

    @staticmethod
    def _is_source_fallback(mod: RenoDxMod) -> bool:
        return "renodx-sourceengine.addon" in (mod.url or "").casefold()

    @classmethod
    def _renodx_target_dir(cls, game: Game, mod: RenoDxMod) -> Path:
        if not game.executable or not cls._is_source_fallback(mod):
            return game.executable.parent  # type: ignore[union-attr]
        if pe_architecture(game.executable) == 32:
            source_bin = game.install_dir / "bin"
            if source_bin.is_dir():
                return source_bin
        return game.executable.parent

    def _validate_renodx_source(self, mod: RenoDxMod, source: Path) -> None:
        if not source.is_file():
            raise InstallError("The selected RenoDX add-on file no longer exists")
        if mod.sha256 and sha256(source) != mod.sha256:
            raise InstallError("The RenoDX package failed SHA-256 verification")
        if zipfile.is_zipfile(source):
            with zipfile.ZipFile(source) as archive:
                addons = [
                    relative for _item, relative in self._safe_archive_files(archive)
                    if relative.suffix.casefold() in {".addon", ".addon32", ".addon64"}
                ]
            if len(addons) != 1:
                raise InstallError("The selected archive must contain exactly one RenoDX add-on")
        elif source.suffix.casefold() not in {".addon", ".addon32", ".addon64"}:
            raise InstallError("Choose a RenoDX .addon, .addon32, .addon64, or ZIP file")

    def install_renodx_file(
        self, game: Game, mod: RenoDxMod, source: Path, allow_backup: bool = False,
        release: str | None = None, verify_checksum: bool = True,
        target_dir: Path | None = None,
    ) -> GameInstall:
        """Install a locally downloaded add-on from an authenticated source."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if verify_checksum:
            self._validate_renodx_source(mod, source)
        if zipfile.is_zipfile(source):
            archive_release = release or sha256(source)
            with zipfile.ZipFile(source) as archive:
                addons = [
                    (item, relative) for item, relative in self._safe_archive_files(archive)
                    if relative.suffix.casefold() in {".addon", ".addon32", ".addon64"}
                ]
                if len(addons) != 1:
                    raise InstallError("The selected archive must contain exactly one RenoDX add-on")
                item, relative = addons[0]
                with tempfile.TemporaryDirectory(prefix="shaderdeck-renodx-") as temporary:
                    extracted = Path(temporary) / relative.name
                    with archive.open(item) as archive_source, extracted.open("wb") as output:
                        shutil.copyfileobj(archive_source, output)
                    return self.install_renodx_file(
                        game, mod, extracted, allow_backup, archive_release, False,
                        target_dir,
                    )
        if source.suffix.casefold() not in {".addon", ".addon32", ".addon64"}:
            raise InstallError("Choose a RenoDX .addon, .addon32, .addon64, or ZIP file")
        install = self.store.get(game.id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade with full add-on support first")
        target_dir = target_dir or self._renodx_target_dir(game, mod)
        filename = source.name
        destination = target_dir / filename
        plan = self.renodx_ini_plan(game, mod, source)
        found: list[Conflict] = []
        self._preflight_copy(destination, install, allow_backup, found)
        if plan.defaults or plan.forced:
            self._preflight_copy(target_dir / "ReShade.ini", install, allow_backup, found)
        if plan.engine:
            engine_ini = self._ue_engine_ini(game)
            if engine_ini:
                self._preflight_copy(engine_ini, install, allow_backup, found)
        if found:
            raise FileConflict(found)
        self._record_copy(source, destination, "renodx", install, allow_backup)
        current_paths = {destination}
        current_paths.update(self._configure_renodx_ini(game, install, plan, target_dir, allow_backup))
        if (peak := self.peak_nits_for(install)) is not None:
            current_paths.add(self._configure_peak_nits(install, peak))
        self._remove_stale_component_files(install, "renodx", current_paths)
        install.renodx_name = mod.name
        install.renodx_url = mod.url or mod.source_url
        install.renodx_release = release if mod.url else (release or sha256(source))
        self.store.save(install)
        return install

    @staticmethod
    def _safe_archive_files(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, Path]]:
        files = [item for item in archive.infolist() if not item.is_dir()]
        parts = [Path(item.filename.replace("\\", "/")).parts for item in files]
        common_root = parts[0][0] if parts and all(len(value) > 1 and value[0] == parts[0][0] for value in parts) else None
        result: list[tuple[zipfile.ZipInfo, Path]] = []
        for item, value in zip(files, parts):
            if not value or ".." in value:
                raise InstallError("The Luma archive contains an unsafe file path")
            relative = Path(*value[1:]) if common_root else Path(*value)
            if relative.is_absolute() or ".." in relative.parts:
                raise InstallError("The Luma archive contains an unsafe file path")
            result.append((item, relative))
        return result

    def install_luma(
        self, game: Game, mod: LumaMod, allow_backup: bool = False,
        release: str | None = None,
    ) -> GameInstall:
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if not mod.url:
            raise InstallError("This Luma entry must be downloaded from its source page")
        install = self.store.get(game.id) or GameInstall(
            game_id=game.id, game_name=game.name, executable=str(game.executable)
        )
        with tempfile.TemporaryDirectory(prefix="shaderdeck-luma-") as temporary:
            archive_path = self._download(mod.url, Path(temporary) / "luma.zip", "Luma")
            if mod.sha256 and sha256(archive_path) != mod.sha256:
                raise InstallError("The Luma package failed SHA-256 verification")
            if not zipfile.is_zipfile(archive_path):
                raise InstallError("The downloaded Luma package is not a valid ZIP archive")
            with zipfile.ZipFile(archive_path) as archive:
                files = self._safe_archive_files(archive)
                addon_format = any(relative.suffix.casefold() in {".addon", ".addon64", ".addon32"} for _, relative in files)
                planned: list[tuple[Path, Path]] = []
                found: list[Conflict] = []
                for item, relative in files:
                    destination = game.executable.parent / relative
                    # Add-on Luma bundles often include ReShade as dxgi.dll. Preserve a newer
                    # ShaderDeck-managed ReShade proxy and install only Luma's add-on payload.
                    managed = next((entry for entry in install.files if Path(entry.path) == destination), None)
                    if addon_format and relative.as_posix().casefold() == "dxgi.dll" and managed and managed.component == "reshade":
                        continue
                    modified = bool(
                        managed and destination.exists() and sha256(destination) != managed.sha256
                    )
                    if destination.exists() and (
                        not managed or managed.component != "luma" or modified
                    ) and not allow_backup and not is_config_file(destination):
                        found.append(Conflict(destination, modified and managed.component == "luma"))
                        continue
                    extracted = Path(temporary) / "extracted" / relative
                    extracted.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(item) as source, extracted.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    planned.append((extracted, destination))
                if found:
                    raise FileConflict(found)
                for source, destination in planned:
                    managed = next((entry for entry in install.files if Path(entry.path) == destination), None)
                    self._record_copy(
                        source, destination, "luma", install, allow_backup,
                        force_layer_backup=bool(managed and managed.component != "luma"),
                    )
        self._remove_stale_component_files(install, "luma", {destination for _, destination in planned} | {
            Path(item.path) for item in install.files
            if item.component == "luma" and Path(item.path).name.casefold() == "luma.toml"
        })
        install.luma_name = mod.name
        if (peak := self.peak_nits_for(install)) is not None:
            self._configure_luma_peak(install, peak)
        install.luma_url = mod.url
        install.luma_release = release
        self.store.save(install)
        return install

    @staticmethod
    def _reshade_ini_record(install: GameInstall) -> ManagedFile:
        record = next(
            (item for item in install.files if Path(item.path).name.casefold() == "reshade.ini"),
            None,
        )
        if not record:
            raise InstallError("ReShade.ini is not managed for this game")
        return record

    def apply_reshade_template(self, game_id: str, template: Path) -> GameInstall:
        install = self.store.get(game_id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade before applying an INI template")
        try:
            values = parse_ini_template(template.read_text(errors="replace"))
        except OSError as error:
            raise InstallError(f"Could not read {template.name}: {error}") from error
        record = self._reshade_ini_record(install)
        destination = Path(record.path)
        if not destination.is_file():
            raise InstallError("ReShade.ini is missing; repair ReShade before applying a template")

        if install.reshade_template_backup:
            backup = Path(install.reshade_template_backup)
            if not backup.is_file():
                raise InstallError("The pre-template ReShade.ini backup is missing")
        else:
            backup = destination.with_name(f"{destination.name}.shaderdeck-template-backup")
            if backup.exists():
                backup = destination.with_name(
                    f"{destination.name}.shaderdeck-template-backup-{int(time.time())}"
                )
            shutil.copy2(destination, backup)

        merged = self._ini_with_values(destination.read_text(errors="replace"), values)
        temporary = destination.with_name(f".{destination.name}.shaderdeck-template-tmp")
        try:
            temporary.write_text(merged)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        record.sha256 = sha256(destination)
        install.reshade_template = template.name
        install.reshade_template_backup = str(backup)
        self.store.save(install)
        return install

    def restore_reshade_template(self, game_id: str) -> GameInstall:
        install = self.store.get(game_id)
        if not install or not install.reshade_template_backup:
            raise InstallError("No pre-template ReShade.ini backup is available")
        record = self._reshade_ini_record(install)
        destination = Path(record.path)
        backup = Path(install.reshade_template_backup)
        if not backup.is_file():
            raise InstallError("The pre-template ReShade.ini backup is missing")
        temporary = destination.with_name(f".{destination.name}.shaderdeck-template-tmp")
        try:
            shutil.copy2(backup, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        backup.unlink()
        record.sha256 = sha256(destination)
        install.reshade_template = None
        install.reshade_template_backup = None
        self.store.save(install)
        return install

    def limiter_target_dir(self, game: Game, install: GameInstall | None) -> Path:
        """Add-ons load from beside ReShade."""
        from .updates import installed_reshade_target

        _proxy, target = installed_reshade_target(install) if install else ("", None)
        if target:
            return target
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        return game.executable.parent

    def install_neural(
        self, game: Game, model: Path | None = None, allow_backup: bool = False,
        release: str | None = None, sources: dict[str, Path] | None = None, version: str | None = None,
    ) -> GameInstall:
        """addon-dlssnr-linux beside ReShade, plus the model: `model` (a file the user chose), the copy
        ShaderDeck placed before, or the game's own. Updating passes no model and keeps the current one."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        install = self.store.get(game.id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade with full add-on support first")
        if pe_architecture(game.executable) != 64:
            raise InstallError("Neural rendering works only in 64-bit games")
        directory = self.limiter_target_dir(game, install)
        model_path = directory / neural.MODEL
        owned_model = self._owner(install, model_path) == "neural"
        if model is None and not model_path.is_file():
            raise InstallError(f"Choose NVIDIA's {neural.MODEL} " + ("again: the copy in the game folder is gone"
                                                                   if owned_model else "first"))
        if model is not None and not neural.looks_like_model(model):
            raise InstallError(f"{model.name} isn't NVIDIA's neural rendering model ({neural.MODEL})")
        if sources is None:
            if version is None:
                try:
                    version = net.github_latest_tag(neural.REPO)
                except OSError:
                    version = None
            with tempfile.TemporaryDirectory(prefix="shaderdeck-neural-") as temporary:
                fetched = {name: self._download(neural.url(name), Path(temporary) / name, name)
                           for name in neural.FILES}
                return self.install_neural(game, model, allow_backup, release, fetched, version)
        for name, source in sources.items():
            if not is_pe_file(source):
                raise InstallError(f"The downloaded {name} is not a valid DLL")
        targets = [directory / name for name in neural.FILES]
        if model is not None:
            targets.append(model_path)
        for target in targets:
            self._claim_dll(install, target, "neural")
        if model is not None and model_path.is_file() and not owned_model:
            # A DLSS 5 game's own model: never replaced.
            raise InstallError(f"This game already has its own {neural.MODEL}. ShaderDeck uses it as it is: "
                               "install without choosing a file.")
        self._preflight_all(targets, install, allow_backup)
        for name in neural.FILES:
            self._record_copy(sources[name], directory / name, "neural", install, allow_backup)
        if model is not None:
            progress.report("Copying the neural rendering model…")
            self._record_copy(model, model_path, "neural", install, allow_backup)
            install.neural_model = neural.model_kind(model_path)
        elif not owned_model:
            install.neural_model = neural.MODEL_GAME
        install.neural_name = f"DLSSNR Linux {version}" if version else "DLSSNR Linux"
        install.neural_url = neural.RELEASE_URL
        install.neural_release = release  # None: the next update check records a baseline
        self.store.save(install)
        return install

    def install_limiter(
        self, game: Game, limiter: Limiter, allow_backup: bool = False,
        release: str | None = None, source: Path | None = None, version: str | None = None,
    ) -> GameInstall:
        """Install ReLimiter or Display Commander; replaces the other one if present."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        install = self.store.get(game.id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade with full add-on support first")
        bits = pe_architecture(game.executable)
        url = limiter.url(bits)
        if source is None:
            with tempfile.TemporaryDirectory(prefix="shaderdeck-limiter-") as temporary:
                downloaded = self._download(url, Path(temporary) / limiter.filename(bits), limiter.name)
                return self.install_limiter(game, limiter, allow_backup, release, downloaded, version)
        if not is_pe_file(source):
            raise InstallError(f"The downloaded {limiter.name} add-on is not a valid DLL")
        destination = self.limiter_target_dir(game, install) / limiter.filename(bits)
        self._preflight_copy(destination, install, allow_backup)
        self._record_copy(source, destination, "limiter", install, allow_backup)
        # Switching limiters: the other one's file is removed (or kept if the user modified it).
        self._remove_stale_component_files(install, "limiter", {destination})
        install.limiter_id = limiter.id
        install.limiter_name = f"{limiter.name} {version}" if version else limiter.name
        install.limiter_url = url
        install.limiter_release = release  # None: the next update check records a baseline
        self.store.save(install)
        return install

    @staticmethod
    def _claim_dll(install: GameInstall, destination: Path, component: str,
                   only: set[str] | None = None) -> None:
        """Refuse to take a DLL name another ShaderDeck component already owns in this game.

        only: refuse just these owners (ReShade's proxy may be layered over by Luma on purpose)."""
        owner = next((item.component for item in install.files
                      if Path(item.path) == destination and item.component != component
                      and (only is None or item.component in only)), None)
        if owner:
            names = asi_loader.COMPONENT_NAMES
            label = ("another ReShade add-on" if owner.startswith("addon:")
                     else "a shader pack" if owner.startswith("shaders:") else names.get(owner, owner))
            raise InstallError(f"{destination.name} is already used by {label} in this game")

    @staticmethod
    def dll_owners(install: GameInstall | None, directory: Path) -> dict[str, str]:
        """Managed files directly in `directory`: lower-case file name → component."""
        if not install:
            return {}
        return {Path(item.path).name.casefold(): item.component for item in install.files
                if Path(item.path).parent == directory}

    @staticmethod
    def _owner(install: GameInstall, path: Path) -> str | None:
        return next((item.component for item in install.files if Path(item.path) == path), None)

    def _set_optiscaler_ini(self, install: GameInstall, directory: Path, section: str, key: str, value: str) -> None:
        """Change one OptiScaler.ini value; its record follows, so removal still recognises the file."""
        path = directory / optiscaler.INI_NAME
        item = next((entry for entry in install.files if Path(entry.path) == path), None)
        if not item or not path.is_file():
            return
        tracked = sha256(path) == item.sha256
        path.write_text(optiscaler.ini_set(path.read_text(encoding="utf-8-sig", errors="replace"), section, key, value),
                        encoding="utf-8")
        if tracked:
            item.sha256 = sha256(path)

    def stage_optiscaler(self, tag: str | None = None, nightly: bool = False) -> tuple[Path, str]:
        """Download and unpack a release once (cache/optiscaler/<tag>); returns (folder, tag).

        nightly: the newest nightly build when no tag is given."""
        if not tag:
            tag = remote_artifact_version(optiscaler.NIGHTLY_URL) if nightly else net.github_latest_tag(optiscaler.REPO)
        if not tag or not re.fullmatch(r"[\w.+-]+", tag):
            raise InstallError("Couldn't find the latest OptiScaler release")
        staged = self.cache_dir / "optiscaler" / tag
        if (staged / ".complete").is_file():
            return staged, tag
        html = net.fetch(optiscaler.assets_page(tag), stale_ok=False).decode("utf-8", "replace")
        url = optiscaler.release_asset(html, tag)
        if not url:
            raise InstallError(f"OptiScaler {tag} has no .7z download")
        shutil.rmtree(staged, ignore_errors=True)
        partial = staged.with_name(f"{tag}.partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        try:
            archive = self._download(url, partial / "OptiScaler.7z", "OptiScaler")
            progress.report("Unpacking OptiScaler…")
            optiscaler.extract(archive, partial / "files")
            archive.unlink()
        except ValueError as error:
            shutil.rmtree(partial, ignore_errors=True)
            raise InstallError(str(error)) from error
        (partial / "files" / ".complete").touch()
        (partial / "files").rename(staged)
        shutil.rmtree(partial, ignore_errors=True)
        # Older releases are not needed any more (each is about 300 MB unpacked).
        for old in staged.parent.iterdir():
            if old != staged:
                shutil.rmtree(old, ignore_errors=True)
        return staged, tag

    def install_optiscaler(
        self, game: Game, dll_name: str, dlss_inputs: bool = True, allow_backup: bool = False,
        release: str | None = None, source: Path | None = None, version: str | None = None,
        nightly: bool = False,
    ) -> GameInstall:
        """Install OptiScaler beside the exe as dll_name. source: an unpacked release folder.

        nightly: the newest nightly build (OptiScaler-nightly) instead of the latest release."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if pe_architecture(game.executable) != 64:
            raise InstallError("OptiScaler supports 64-bit games only")
        names = {name.casefold(): name for name in (*optiscaler.NAMES, optiscaler.ASI_NAME)}
        if dll_name.casefold() not in names:
            raise InstallError(f"OptiScaler can't be installed as {dll_name}")
        dll_name = names[dll_name.casefold()]
        existing = self.store.get(game.id)
        if dll_name == optiscaler.ASI_NAME and not (existing and existing.asi_dll):
            raise InstallError("OptiScaler.asi needs the ASI Loader: install it first (Other Tools)")
        if release and optiscaler.is_nightly(release) != nightly:
            release = None  # a known version of the other channel
        if source is None:
            source, tag = self.stage_optiscaler(release, nightly)
            release, version = tag, version or optiscaler.display_version(tag)
        main = source / optiscaler.MAIN_DLL
        if not main.is_file() or not is_pe_file(main) or b"OptiScaler" not in main.read_bytes():
            raise InstallError("The OptiScaler download doesn't contain OptiScaler.dll")
        install = self.store.get(game.id) or GameInstall(game.id, game.name, str(game.executable))
        directory = game.executable.parent
        destination = directory / dll_name
        self._claim_dll(install, destination, "optiscaler", only={"reframework", "asi", "luma", "renodx", "limiter"})
        reshade_here = self._owner(install, destination) == "reshade"
        reshade_moved = directory / optiscaler.RESHADE_NAME
        if reshade_here and reshade_moved.exists() and self._owner(install, reshade_moved) != "reshade":
            raise InstallError(f"{optiscaler.RESHADE_NAME} already exists in the game folder")
        planned: list[tuple[Path, Path]] = []
        for relative in optiscaler.payload(source):
            target = destination if relative == Path(optiscaler.MAIN_DLL) else directory / relative
            if relative == Path(optiscaler.INI_NAME) and self._owner(install, target) == "optiscaler":
                continue  # keep the user's settings on update; new keys default to auto anyway
            planned.append((source / relative, target))
        found: list[Conflict] = []
        for _source, target in planned:
            if target == destination and reshade_here:
                continue
            self._claim_dll(install, target, "optiscaler", only={"reshade", "reframework", "asi", "luma", "renodx"}
                            if target != destination else set())
            self._preflight_copy(target, install, allow_backup, found)
        if found:
            raise FileConflict(found)
        if reshade_here:
            # ReShade moves aside and OptiScaler loads it; a backup of the game's own file stays with the name.
            item = next(entry for entry in install.files if Path(entry.path) == destination)
            destination.replace(reshade_moved)
            item.path = str(reshade_moved)
            moved_backup, item.backup = item.backup, None
            install.optiscaler_reshade = dll_name
        else:
            moved_backup = None
        progress.report("Copying OptiScaler into the game folder…")
        for file_source, target in planned:
            self._record_copy(file_source, target, "optiscaler", install, allow_backup)
            if target == destination and moved_backup:
                next(entry for entry in install.files if Path(entry.path) == destination).backup = moved_backup
        patcher = directory / optiscaler.plugins_folder(release) / optiscaler.OPTIPATCHER_NAME
        self._remove_stale_component_files(install, "optiscaler", {target for _source, target in planned}
                                           | {directory / optiscaler.INI_NAME}
                                           | ({patcher} if install.optiscaler_optipatcher else set()))
        if self._owner(install, reshade_moved) == "reshade":
            self._set_optiscaler_ini(install, directory, "Plugins", "LoadReshade", "true")
        self._remove_empty_folders(directory, optiscaler.FOLDERS[:4])  # a plugins folder left by an older layout
        if install.optiscaler_optipatcher:
            # OptiPatcher's rolling build follows OptiScaler: refresh it with every update.
            try:
                self._place_optipatcher(install, patcher, allow_backup=True)
            except (OSError, InstallError):
                if not patcher.is_file():
                    install.optiscaler_optipatcher = False
        self._set_optiscaler_ini(install, directory, "Spoofing", "Dxgi", "auto" if dlss_inputs else "false")
        install.optiscaler_dll = dll_name
        install.optiscaler_name = f"OptiScaler {version}" if version else "OptiScaler"
        install.optiscaler_url = optiscaler.NIGHTLY_URL if nightly else optiscaler.LATEST_URL
        install.optiscaler_release = release
        install.optiscaler_dlss_inputs = dlss_inputs
        self.store.save(install)
        return install

    @staticmethod
    def _remove_empty_folders(directory: Path, folders: Iterable[str]) -> None:
        """Remove these folders (relative, deepest first) where empty: a user's own files stay."""
        for folder in folders:
            try:
                (directory / folder).rmdir()
            except OSError:
                pass

    def _place_optipatcher(self, install: GameInstall, target: Path, allow_backup: bool = False) -> None:
        with tempfile.TemporaryDirectory(prefix="shaderdeck-optipatcher-") as temporary:
            source = self._download(optiscaler.OPTIPATCHER_URL, Path(temporary) / optiscaler.OPTIPATCHER_NAME,
                                    "OptiPatcher")
            if not is_pe_file(source):
                raise InstallError("The OptiPatcher download is not a valid plugin")
            self._preflight_copy(target, install, allow_backup)
            self._record_copy(source, target, "optiscaler", install, allow_backup)
        self._set_optiscaler_ini(install, Path(install.executable).parent, "Plugins", "LoadAsiPlugins", "true")

    def set_optipatcher(self, game_id: str, enabled: bool, allow_backup: bool = False) -> None:
        """Add or remove OptiPatcher in OptiScaler's plugins folder (and turn ASI plugin loading on or off)."""
        install = self.store.get(game_id)
        if not install or not install.optiscaler_dll:
            raise InstallError("OptiScaler isn't installed")
        directory = Path(install.executable).parent
        target = directory / optiscaler.plugins_folder(install.optiscaler_release) / optiscaler.OPTIPATCHER_NAME
        if enabled:
            self._place_optipatcher(install, target, allow_backup)
        else:
            keep = {Path(item.path) for item in install.files
                    if item.component == "optiscaler" and Path(item.path).name != optiscaler.OPTIPATCHER_NAME}
            self._remove_stale_component_files(install, "optiscaler", keep)
            self._set_optiscaler_ini(install, directory, "Plugins", "LoadAsiPlugins", "auto")
            self._remove_empty_folders(directory, optiscaler.FOLDERS[:4])
        install.optiscaler_optipatcher = enabled
        self.store.save(install)

    def set_optiscaler_dlss_inputs(self, game_id: str, enabled: bool) -> None:
        """Turn OptiScaler's NVIDIA spoofing (DLSS inputs on AMD and Intel) on or off."""
        install = self.store.get(game_id)
        if not install or not install.optiscaler_dll:
            raise InstallError("OptiScaler isn't installed")
        self._set_optiscaler_ini(install, Path(install.executable).parent, "Spoofing", "Dxgi",
                                 "auto" if enabled else "false")
        install.optiscaler_dlss_inputs = enabled
        self.store.save(install)

    def _release_optiscaler(self, install: GameInstall) -> Path | None:
        """Before OptiScaler's files go: the DLL ReShade gets back takes over any backup kept for it."""
        original = install.optiscaler_reshade
        if not original or not install.executable:
            return None
        directory = Path(install.executable).parent
        reshade = next((entry for entry in install.files if entry.component == "reshade"
                        and Path(entry.path) == directory / optiscaler.RESHADE_NAME), None)
        if not reshade:
            return None
        holder = next((entry for entry in install.files if entry.component == "optiscaler"
                       and Path(entry.path) == directory / original), None)
        if holder and holder.backup:
            reshade.backup, holder.backup = holder.backup, None
        return directory / original

    def install_asi_loader(
        self, game: Game, dll_name: str, allow_backup: bool = False, release: str | None = None,
        source: Path | None = None, version: str | None = None,
    ) -> GameInstall:
        """Install the Ultimate ASI Loader beside the exe as `dll_name`.

        A game file already using that name is kept as <name>Hooked.dll, which the loader still loads;
        a mod's own copy of the loader is simply replaced. Both come back when the loader is removed."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        bits = pe_architecture(game.executable)
        allowed = {name.casefold(): name for name in asi_loader.names_for(bits)}
        if dll_name.casefold() not in allowed:
            raise InstallError(f"The ASI Loader can't be installed as {dll_name} in a {bits}-bit game")
        dll_name = allowed[dll_name.casefold()]
        reserved = {name.casefold(): mod for name, mod in asi_loader.RESERVED.get(game.name, {}).items()}
        if dll_name.casefold() in reserved:
            raise InstallError(f"{dll_name} is kept free for {reserved[dll_name.casefold()]} in {game.name}")
        if source is None:
            with tempfile.TemporaryDirectory(prefix="shaderdeck-asi-") as temporary:
                archive = self._download(asi_loader.url(bits), Path(temporary) / "Ultimate-ASI-Loader.zip", "ASI Loader")
                return self.install_asi_loader(game, dll_name, allow_backup, release, archive, version)
        with tempfile.TemporaryDirectory(prefix="shaderdeck-asi-") as temporary:
            try:
                dll = reframework.extract_dll(source, Path(temporary) / asi_loader.INNER_DLL)
            except (zipfile.BadZipFile, ValueError) as error:
                raise InstallError(f"The ASI Loader download is not usable: {error}") from error
            if not is_pe_file(dll) or not asi_loader.is_asi_loader(dll):
                raise InstallError("The downloaded file is not the Ultimate ASI Loader")
            install = self.store.get(game.id) or GameInstall(game.id, game.name, str(game.executable))
            directory = game.executable.parent
            destination = directory / dll_name
            hooked = directory / asi_loader.hooked_name(dll_name)
            self._claim_dll(install, destination, "asi")
            self._claim_dll(install, hooked, "asi")
            managed = {Path(item.path) for item in install.files}
            # A file of the game (or another tool) under this name: keep it loading as <name>Hooked.dll.
            chain = (destination.exists() and destination not in managed
                     and not asi_loader.is_asi_loader(destination))
            if chain and hooked.exists() and hooked not in managed:
                raise InstallError(f"{dll_name} and {hooked.name} both exist already; remove one of them first")
            self._preflight_copy(destination, install, allow_backup)
            if chain:
                self._record_copy(destination, hooked, "asi", install, allow_backup)
            self._record_copy(dll, destination, "asi", install, allow_backup)
            current = {destination, hooked} if chain or hooked in managed else {destination}
            # Moving to another name: the old copy goes and its original comes back.
            self._remove_stale_component_files(install, "asi", current)
        install.asi_dll = dll_name
        install.asi_name = f"Ultimate ASI Loader {version}" if version else "Ultimate ASI Loader"
        install.asi_url = asi_loader.url(bits)
        install.asi_release = release  # None: the next update check records a baseline
        self.store.save(install)
        return install

    def install_reframework(
        self, game: Game, allow_backup: bool = False, release: str | None = None,
        source: Path | None = None, version: str | None = None,
    ) -> GameInstall:
        """Install REFramework's dinput8.dll beside the game's executable (no ReShade needed)."""
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        if pe_architecture(game.executable) != 64:
            raise InstallError("REFramework supports 64-bit RE Engine games only")
        if source is None:
            with tempfile.TemporaryDirectory(prefix="shaderdeck-reframework-") as temporary:
                archive = self._download(reframework.URL, Path(temporary) / "REFramework.zip", "REFramework")
                return self.install_reframework(game, allow_backup, release, archive, version)
        with tempfile.TemporaryDirectory(prefix="shaderdeck-reframework-") as temporary:
            try:
                dll = reframework.extract_dll(source, Path(temporary) / reframework.DLL_NAME)
            except (zipfile.BadZipFile, ValueError) as error:
                raise InstallError(f"The REFramework download is not usable: {error}") from error
            if not is_pe_file(dll):
                raise InstallError("REFramework's dinput8.dll is not a valid DLL")
            install = self.store.get(game.id) or GameInstall(game.id, game.name, str(game.executable))
            destination = game.executable.parent / reframework.DLL_NAME
            self._claim_dll(install, destination, "reframework")
            self._preflight_copy(destination, install, allow_backup)
            self._record_copy(dll, destination, "reframework", install, allow_backup)
        install.reframework_name = f"REFramework {version}" if version else "REFramework"
        install.reframework_url = reframework.URL
        install.reframework_release = release  # None: the next update check records a baseline
        self.store.save(install)
        return install

    def uninstall(self, game_id: str, component: str | None = None,
                  keep: frozenset[str] = frozenset()) -> None:
        """Remove one component, or everything except the components in `keep`."""
        install = self.store.get(game_id)
        if not install:
            return
        if component in (None, "reshade", "renodx") and install.reshade_template_backup:
            Path(install.reshade_template_backup).unlink(missing_ok=True)
            install.reshade_template = None
            install.reshade_template_backup = None
        reshade_return = self._release_optiscaler(install) if component == "optiscaler" else None
        kept: list[ManagedFile] = []
        for item in install.files:
            if (component and item.component != component) or item.component in keep:
                kept.append(item)
                continue
            path = Path(item.path)
            previous_stays = bool(item.previous_component) and (
                (component is not None and item.previous_component != component) or item.previous_component in keep)
            if path.exists() and item.previous_component and (
                    sha256(path) != item.sha256 or not (item.backup and Path(item.backup).exists())):
                # Layered over another component's file (RenoDX's keys in ReShade.ini) and edited since, or
                # its snapshot was dropped because edits were merged in: the current content stays (the
                # snapshot would undo the user's settings), it goes back to that component, and the
                # snapshot, ShaderDeck's own copy, goes.
                if item.backup:
                    Path(item.backup).unlink(missing_ok=True)
                if previous_stays:
                    kept.append(ManagedFile(str(path), item.previous_component, sha256(path)))
            elif path.exists() and sha256(path) == item.sha256:
                path.unlink()
                if item.backup and Path(item.backup).exists():
                    if component is None and item.previous_component:
                        Path(item.backup).unlink()
                    else:
                        restored = self._restored_managed_file(item, path)
                        if restored:
                            kept.append(restored)
        install.files = kept
        if component in (None, "optiscaler") and "optiscaler" not in keep and install.optiscaler_dll:
            directory = Path(install.executable).parent
            for log in optiscaler.LOGS:
                (directory / log).unlink(missing_ok=True)
            self._remove_empty_folders(directory, optiscaler.FOLDERS)
            moved = next((entry for entry in install.files if entry.component == "reshade"
                          and Path(entry.path) == directory / optiscaler.RESHADE_NAME), None)
            if moved and reshade_return and not reshade_return.exists():
                Path(moved.path).replace(reshade_return)
                moved.path = str(reshade_return)
            install.optiscaler_dll = install.optiscaler_name = install.optiscaler_url = None
            install.optiscaler_release = install.optiscaler_reshade = None
            install.optiscaler_dlss_inputs = True
            install.optiscaler_optipatcher = False
        if component in (None, "reshade"):
            install.reshade_version = None
            self._remove_vulkan_layer(install)
        if component in (None, "renodx"):
            install.renodx_name = None
            install.renodx_url = None
            install.renodx_release = None
        if component in (None, "asi") and "asi" not in keep:
            install.asi_dll = install.asi_name = install.asi_url = install.asi_release = None
        if component in (None, "reframework") and "reframework" not in keep:
            install.reframework_name = install.reframework_url = install.reframework_release = None
        if component in (None, "neural"):
            install.neural_name = install.neural_url = install.neural_release = install.neural_model = None
        if component in (None, "limiter"):
            install.limiter_id = install.limiter_name = None
            install.limiter_url = install.limiter_release = None
        if component in (None, "luma"):
            install.luma_name = None
            install.luma_url = None
            install.luma_release = None
        if not install.renodx_name and not install.luma_name:
            install.peak_nits = None
        if component is None:
            install.shader_packs = {}
            install.addons = {}
        elif component.startswith("shaders:"):
            install.shader_packs.pop(component.removeprefix("shaders:"), None)
        elif component.startswith("addon:"):
            install.addons.pop(component.removeprefix("addon:"), None)
        if install.files:
            self.store.save(install)
        else:
            self.store.remove(game_id)

    def remove_component(self, game_id: str, component: str) -> None:
        """Remove one component, cascading ReShade removal through its add-ons."""
        if component not in {"reshade", "renodx", "luma", "limiter", "reframework", "asi", "optiscaler", "neural"} and not re.fullmatch(r"(shaders|addon):[a-z0-9-]+", component):
            raise InstallError("Unknown managed component")
        if component == "asi":
            install = self.store.get(game_id)
            if install and (install.optiscaler_dll or "").casefold() == optiscaler.ASI_NAME.casefold():
                raise InstallError("OptiScaler is loaded by the ASI Loader. Rename OptiScaler to a DLL name, "
                                   "or remove it, before removing the ASI Loader.")
            if install and any(item.component == "reshade" and Path(item.path).name.casefold() == asi_loader.RESHADE_ASI
                               for item in install.files):
                raise InstallError("ReShade is loaded by the ASI Loader. Switch ReShade's graphics API to a DLL, "
                                   "or remove ReShade, before removing the ASI Loader.")
        # RenoDX requires ReShade, and ShaderDeck may have omitted Luma's bundled
        # proxy in favor of its managed ReShade proxy. Removing that shared loader
        # therefore removes the dependent add-ons as well.
        # REFramework, the ASI Loader and OptiScaler don't need ReShade, so they stay.
        if component == "reshade":
            self.uninstall(game_id, None, keep=frozenset({"reframework", "asi", "optiscaler"}))
        else:
            self.uninstall(game_id, component)
