"""ReShade shader packs installed per game and tracked like other components.

Each pack is a public GitHub repository with top-level ``Shaders`` and
``Textures`` folders. Files go to ``reshade-shaders/Shaders/<pack>`` and
``reshade-shaders/Textures/<pack>`` beside the ReShade DLL, so packs never
overwrite each other and can be removed independently. ReShade searches those
folders recursively.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .installer import InstallError, Installer, sha256
from .models import Game, GameInstall, ManagedFile
from .updates import installed_reshade_target

COMPONENT_PREFIX = "shaders:"
STANDARD_PACK = "standard"
# Every pack bundles its own copy of these shared headers. Older copies break
# newer shaders, so only the official repository may provide them.
SHARED_HEADERS = {"reshade.fxh", "reshadeui.fxh"}
MAX_PACK_BYTES = 256 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True, slots=True)
class ShaderPack:
    id: str
    name: str
    repo: str
    branch: str
    description: str
    hdr: bool = False

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}"

    @property
    def component(self) -> str:
        return f"{COMPONENT_PREFIX}{self.id}"


SHADER_PACKS: tuple[ShaderPack, ...] = (
    ShaderPack(STANDARD_PACK, "Standard effects", "crosire/reshade-shaders", "slim",
               "Official ReShade headers and essential effects. Installed with every other pack."),
    ShaderPack("lilium-hdr", "Lilium HDR shaders", "EndlesslyFlowering/ReShade_HDR_shaders", "master",
               "HDR analysis, inverse tone mapping and black floor fixes for HDR games.", hdr=True),
    ShaderPack("simple-hdr", "Simple HDR shaders", "MaxG2D/ReshadeSimpleHDRShaders", "main",
               "Lightweight HDR-aware sharpening and color tools.", hdr=True),
    ShaderPack("sweetfx", "SweetFX", "CeeJayDK/SweetFX", "master",
               "Classic color grading, sharpening and anti-aliasing suite."),
    ShaderPack("immerse", "iMMERSE", "martymcmodding/iMMERSE", "main",
               "Marty McFly's modern essentials, including MXAO and sharpening."),
    ShaderPack("quint", "qUINT", "martymcmodding/qUINT", "master",
               "Marty McFly's earlier effects: lighting, bloom and screen-space reflections."),
    ShaderPack("prod80", "prod80", "prod80/prod80-ReShade-Repository", "master",
               "Color correction and film-style grading tools."),
    ShaderPack("astrayfx", "AstrayFX", "BlueSkyDefender/AstrayFX", "master",
               "Clarity, anti-aliasing and depth-based effects."),
    ShaderPack("fubax", "Fubax shaders", "Fubaxiusz/fubax-shaders", "master",
               "Perspective correction, chromatic aberration and camera effects."),
    ShaderPack("dh", "DH shaders", "AlucardDH/dh-reshade-shaders", "master",
               "Ambient occlusion, global illumination and color tools."),
    ShaderPack("fxshaders", "FXShaders", "luluco250/FXShaders", "master",
               "Bloom, depth of field and artistic effects."),
    ShaderPack("daodan", "Daodan shaders", "Daodan317081/reshade-shaders", "master",
               "Color isolation, comic and retro effects."),
    ShaderPack("niceguy", "NiceGuy shaders", "mj-ehsan/NiceGuy-Shaders", "main",
               "Screen-space ray-traced lighting and reflections."),
    ShaderPack("cshade", "CShade", "papadanku/CShade", "main",
               "Large collection of image processing and convolution effects."),
)
PACKS_BY_ID = {pack.id: pack for pack in SHADER_PACKS}


def pack_for_component(component: str) -> ShaderPack | None:
    if not component.startswith(COMPONENT_PREFIX):
        return None
    return PACKS_BY_ID.get(component[len(COMPONENT_PREFIX):])


def is_shader_component(component: str) -> bool:
    return component.startswith(COMPONENT_PREFIX) and bool(
        re.fullmatch(r"[a-z0-9-]+", component[len(COMPONENT_PREFIX):])
    )


def installed_packs(install: GameInstall | None) -> dict[str, str]:
    return dict(install.shader_packs) if install else {}


def pack_files(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str, PurePosixPath]]:
    """Return (member, 'Shaders'|'Textures', relative path) for installable files."""
    result: list[tuple[zipfile.ZipInfo, str, PurePosixPath]] = []
    total = 0
    for item in archive.infolist():
        if item.is_dir():
            continue
        parts = PurePosixPath(item.filename.replace("\\", "/")).parts
        # GitHub archives wrap everything in "<repo>-<sha>/".
        if len(parts) < 3 or any(part in ("", ".", "..") for part in parts):
            continue
        kind = parts[1].casefold()
        if kind not in ("shaders", "textures"):
            continue
        relative = PurePosixPath(*parts[2:])
        total += item.file_size
        if total > MAX_PACK_BYTES:
            raise InstallError("The shader pack expands beyond the safe size limit")
        result.append((item, "Shaders" if kind == "shaders" else "Textures", relative))
    return result


def ensure_search_paths(ini: Path) -> None:
    """Make ReShade.ini search reshade-shaders recursively, keeping custom paths."""
    wanted = {
        "EffectSearchPaths": ".\\reshade-shaders\\Shaders\\**",
        "TextureSearchPaths": ".\\reshade-shaders\\Textures\\**",
    }
    text = ini.read_text(encoding="utf-8", errors="replace") if ini.exists() else ""
    lines = text.splitlines()
    section_start = next(
        (index for index, line in enumerate(lines) if line.strip().casefold() == "[general]"), None,
    )
    if section_start is None:
        lines = ["[GENERAL]"] + [f"{key}={value}" for key, value in wanted.items()] + ([""] + lines if lines else [])
        ini.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return
    section_end = next(
        (index for index in range(section_start + 1, len(lines)) if lines[index].lstrip().startswith("[")),
        len(lines),
    )
    changed = False
    for key, value in wanted.items():
        index = next(
            (position for position in range(section_start + 1, section_end)
             if lines[position].split("=", 1)[0].strip().casefold() == key.casefold()),
            None,
        )
        if index is None:
            lines.insert(section_start + 1, f"{key}={value}")
            section_end += 1
            changed = True
            continue
        current = lines[index].split("=", 1)[1] if "=" in lines[index] else ""
        entries = [entry for entry in current.split(",") if entry.strip()]
        normalized = {entry.strip().rstrip("\\*").rstrip("\\").casefold() for entry in entries}
        if value.rstrip("\\*").rstrip("\\").casefold() not in normalized:
            entries.append(value)
            lines[index] = f"{key}={','.join(entries)}"
            changed = True
    if changed:
        ini.write_text("\n".join(lines) + "\n", encoding="utf-8")


class ShaderPackService:
    def __init__(self, cache_dir: Path, installer: Installer):
        self.cache_dir = cache_dir / "shader-packs"
        self.installer = installer
        self._commits: dict[str, tuple[float, str]] = {}

    @staticmethod
    def _request(url: str, accept: str | None = None) -> urllib.request.Request:
        headers = {"User-Agent": "ShaderDeck"}
        if accept:
            headers["Accept"] = accept
        return urllib.request.Request(url, headers=headers)

    def latest_commit(self, pack: ShaderPack, max_age: float = 15 * 60) -> str:
        cached = self._commits.get(pack.id)
        if cached and time.monotonic() - cached[0] < max_age:
            return cached[1]
        url = f"https://api.github.com/repos/{pack.repo}/commits/{pack.branch}"
        with urllib.request.urlopen(self._request(url, "application/vnd.github.sha"), timeout=20) as response:
            commit = response.read(64).decode("ascii", "replace").strip()
        if not _SHA.fullmatch(commit):
            raise InstallError(f"GitHub returned an unexpected revision for {pack.name}")
        self._commits[pack.id] = (time.monotonic(), commit)
        return commit

    def download(self, pack: ShaderPack, commit: str) -> Path:
        if not _SHA.fullmatch(commit):
            raise InstallError("Invalid shader pack revision")
        archive = self.cache_dir / f"{pack.id}-{commit}.zip"
        if archive.exists() and zipfile.is_zipfile(archive):
            return archive
        archive.parent.mkdir(parents=True, exist_ok=True)
        for stale in self.cache_dir.glob(f"{pack.id}-*.zip"):
            stale.unlink(missing_ok=True)
        url = f"https://codeload.github.com/{pack.repo}/zip/{commit}"
        temporary = archive.with_suffix(".part")
        try:
            with urllib.request.urlopen(self._request(url), timeout=120) as response, temporary.open("wb") as output:
                shutil.copyfileobj(response, output)
            if not zipfile.is_zipfile(temporary):
                raise InstallError(f"The {pack.name} download is not a valid archive")
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
        return archive

    @staticmethod
    def target_dir(game: Game, install: GameInstall) -> Path:
        _proxy, target = installed_reshade_target(install)
        if target:
            return target
        if install.executable:
            return Path(install.executable).parent
        if game.executable:
            return game.executable.parent
        raise InstallError("Select a Windows game executable first")

    def install(
        self, game: Game, pack: ShaderPack, allow_backup: bool = False,
        commit: str | None = None, archive: Path | None = None,
    ) -> GameInstall:
        """Install or update one pack, adding the official headers when needed."""
        install = self.installer.store.get(game.id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade before adding shader packs")
        if pack.id != STANDARD_PACK and STANDARD_PACK not in install.shader_packs:
            self.install(game, PACKS_BY_ID[STANDARD_PACK], allow_backup)
            install = self.installer.store.get(game.id)
            assert install is not None
        commit = commit or self.latest_commit(pack)
        archive = archive or self.download(pack, commit)
        root = self.target_dir(game, install) / "reshade-shaders"
        destinations: set[Path] = set()
        with zipfile.ZipFile(archive) as contents, tempfile.TemporaryDirectory(prefix="shaderdeck-shaders-") as temporary:
            files = pack_files(contents)
            if not files:
                raise InstallError(f"{pack.name} does not contain any ReShade shaders")
            staged: list[tuple[Path, Path]] = []
            for item, kind, relative in files:
                if pack.id != STANDARD_PACK and relative.name.casefold() in SHARED_HEADERS:
                    continue
                destination = root / kind / pack.id / Path(*relative.parts)
                source = Path(temporary) / kind / Path(*relative.parts)
                source.parent.mkdir(parents=True, exist_ok=True)
                with contents.open(item) as reader, source.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
                staged.append((source, destination))
            for _source, destination in staged:
                self.installer._preflight_copy(destination, install, allow_backup)
            for source, destination in staged:
                self.installer._record_copy(source, destination, pack.component, install, allow_backup)
                destinations.add(destination)
        self.installer._remove_stale_component_files(install, pack.component, destinations)
        self._prune_empty(root / "Shaders" / pack.id)
        self._prune_empty(root / "Textures" / pack.id)
        ini = self.target_dir(game, install) / "ReShade.ini"
        ensure_search_paths(ini)
        self._refresh_ini_record(install, ini)
        install.shader_packs[pack.id] = commit
        self.installer.store.save(install)
        return install

    @staticmethod
    def _refresh_ini_record(install: GameInstall, ini: Path) -> None:
        install.files = [
            ManagedFile(item.path, item.component, sha256(ini), item.backup, item.previous_component)
            if Path(item.path) == ini else item
            for item in install.files
        ]

    @staticmethod
    def _prune_empty(folder: Path) -> None:
        if not folder.is_dir():
            return
        for path in sorted(folder.rglob("*"), key=lambda item: len(item.parts), reverse=True):
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass
        try:
            folder.rmdir()
        except OSError:
            pass

    def remove(self, game: Game, pack_id: str) -> GameInstall | None:
        install = self.installer.store.get(game.id)
        if not install or pack_id not in install.shader_packs:
            return install
        dependents = [other for other in install.shader_packs if other != STANDARD_PACK]
        if pack_id == STANDARD_PACK and dependents:
            raise InstallError("Remove the other shader packs before the standard effects they rely on")
        root = self.target_dir(game, install) / "reshade-shaders"
        self.installer.uninstall(game.id, f"{COMPONENT_PREFIX}{pack_id}")
        self._prune_empty(root / "Shaders" / pack_id)
        self._prune_empty(root / "Textures" / pack_id)
        return self.installer.store.get(game.id)

    def updates(self, install: GameInstall) -> dict[str, str]:
        """Return pack id -> newer commit for every installed pack that changed."""
        available: dict[str, str] = {}
        for pack_id, commit in install.shader_packs.items():
            pack = PACKS_BY_ID.get(pack_id)
            if not pack:
                continue
            latest = self.latest_commit(pack)
            if latest != commit:
                available[pack_id] = latest
        return available
