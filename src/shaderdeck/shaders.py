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
from typing import Iterable

from . import net, progress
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
    category: str = "General"
    # Packs whose headers this one includes (installed first, kept while this one is installed).
    requires: tuple[str, ...] = ()
    # "folders": Shaders/ and Textures/ at the top of the repository (most packs). "root": .fx/.fxh
    # files at the top (single-effect repositories such as RCAS).
    layout: str = "folders"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo}"

    @property
    def component(self) -> str:
        return f"{COMPONENT_PREFIX}{self.id}"


CATEGORIES = ("HDR", "General", "Lighting and depth", "Retro and stylized")

SHADER_PACKS: tuple[ShaderPack, ...] = (
    # HDR
    ShaderPack("lilium-hdr", "Lilium HDR shaders", "EndlesslyFlowering/ReShade_HDR_shaders", "master",
               "HDR analysis, inverse tone mapping and black floor fixes for HDR games.", hdr=True, category="HDR"),
    ShaderPack("pumbo-autohdr", "Pumbo AutoHDR", "Filoppi/PumboAutoHDR", "master",
               "Turns SDR games into HDR where there's no RenoDX or Luma. Needs the game to output scRGB "
               "(Lilium's DXVK fork, Special K or a game mod).", hdr=True, category="HDR"),
    ShaderPack("simple-hdr", "Simple HDR shaders", "MaxG2D/ReshadeSimpleHDRShaders", "main",
               "Lightweight HDR-aware bloom, sharpening and color tools.", hdr=True, category="HDR"),
    ShaderPack("clshortfuse", "clshortfuse shaders", "clshortfuse/reshade-shaders", "main",
               "HDR and color correction tools from RenoDX's author.", hdr=True, category="HDR"),
    ShaderPack("smolbbsoop", "smolbbsoop shaders", "smolbbsoop/smolbbsoopshaders", "main",
               "SDR-to-HDR converter and radial blur.", hdr=True, category="HDR"),
    # General
    ShaderPack(STANDARD_PACK, "Standard effects", "crosire/reshade-shaders", "slim",
               "Official ReShade headers and essential effects. Installed with every other pack."),
    ShaderPack("sweetfx", "SweetFX", "CeeJayDK/SweetFX", "master",
               "Classic color grading, sharpening and anti-aliasing suite."),
    ShaderPack("prod80", "prod80", "prod80/prod80-ReShade-Repository", "master",
               "Color correction and film-style grading tools."),
    ShaderPack("rcas", "RCAS", "RdenBlaauwen/RCAS-for-ReShade", "main",
               "AMD's robust contrast-adaptive sharpening, as used by FSR.", layout="root"),
    ShaderPack("glamarye", "Glamarye Fast Effects", "rj200/Glamarye_Fast_Effects_for_ReShade", "main",
               "One fast all-in-one effect: anti-aliasing, sharpening, ambient occlusion and bloom."),
    ShaderPack("astrayfx", "AstrayFX", "BlueSkyDefender/AstrayFX", "master",
               "Clarity, anti-aliasing and depth-based effects."),
    ShaderPack("insane", "Insane Shaders", "LordOfLunacy/Insane-Shaders", "master",
               "Fast anti-aliasing, contrast and depth effects by Lord of Lunacy."),
    ShaderPack("otisfx", "OtisFX", "FransBouma/OtisFX", "master",
               "Photo-mode tools: depth of field, framing, lens effects and color filters."),
    ShaderPack("fubax", "Fubax shaders", "Fubaxiusz/fubax-shaders", "master",
               "Perspective correction, chromatic aberration and camera effects."),
    ShaderPack("cshade", "CShade", "papadanku/CShade", "main",
               "Large collection of image processing and convolution effects."),
    # Lighting and depth
    ShaderPack("immerse", "iMMERSE", "martymcmodding/iMMERSE", "main",
               "Marty McFly's modern essentials, including MXAO and sharpening.", category="Lighting and depth"),
    ShaderPack("meteor", "METEOR", "martymcmodding/METEOR", "main",
               "Marty McFly's creative effects: local contrast, halftone, long exposure and more. Adds iMMERSE.",
               category="Lighting and depth", requires=("immerse",)),
    ShaderPack("quint", "qUINT", "martymcmodding/qUINT", "master",
               "Marty McFly's earlier effects: lighting, bloom and screen-space reflections.",
               category="Lighting and depth"),
    ShaderPack("quarkfx", "QuarkFX", "Zenteon/QuarkFX", "main",
               "Zenteon's lighting and color effects.", category="Lighting and depth"),
    ShaderPack("zenteonfx", "ZenteonFX", "Zenteon/ZenteonFX", "main",
               "Global illumination, ambient occlusion, bloom and local contrast by Zenteon. Adds QuarkFX.",
               category="Lighting and depth", requires=("quarkfx",)),
    ShaderPack("dh", "DH shaders", "AlucardDH/dh-reshade-shaders", "master",
               "Ambient occlusion, global illumination and color tools.", category="Lighting and depth"),
    ShaderPack("niceguy", "NiceGuy shaders", "mj-ehsan/NiceGuy-Shaders", "main",
               "Screen-space ray-traced lighting and reflections.", category="Lighting and depth"),
    ShaderPack("fxshaders", "FXShaders", "luluco250/FXShaders", "master",
               "Bloom, depth of field and artistic effects.", category="Lighting and depth"),
    # Retro and stylized
    ShaderPack("azen", "Azen", "Zenteon/Azen", "main",
               "Zenteon's stylized effects: digital bloom, pixelation and a nostalgic look.",
               category="Retro and stylized"),
    ShaderPack("daodan", "Daodan shaders", "Daodan317081/reshade-shaders", "master",
               "Color isolation, comic and retro effects.", category="Retro and stylized"),
    ShaderPack("rsretroarch", "RSRetroArch", "Matsilagi/RSRetroArch", "main",
               "RetroArch's CRT, handheld and NTSC filters ported to ReShade.", category="Retro and stylized"),
    ShaderPack("crt-standalone", "CRT-Standalone", "artzox/CRT-Standalone", "main",
               "A single configurable CRT effect: scanlines, mask, curvature and glow.",
               category="Retro and stylized", layout="root"),
)
PACKS_BY_ID = {pack.id: pack for pack in SHADER_PACKS}


def dependents_of(pack_id: str, installed: dict[str, str] | Iterable[str]) -> list[str]:
    """Installed packs that need pack_id (every pack needs the standard effects' headers)."""
    return [other for other in installed if other != pack_id and other in PACKS_BY_ID and (
        pack_id == STANDARD_PACK or pack_id in PACKS_BY_ID[other].requires)]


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


def pack_files(
    archive: zipfile.ZipFile, layout: str = "folders",
) -> list[tuple[zipfile.ZipInfo, str, PurePosixPath]]:
    """Return (member, 'Shaders'|'Textures', relative path) for installable files.

    layout "root": the effect files sit at the top of the repository (no Shaders folder)."""
    result: list[tuple[zipfile.ZipInfo, str, PurePosixPath]] = []
    total = 0
    for item in archive.infolist():
        if item.is_dir():
            continue
        parts = PurePosixPath(item.filename.replace("\\", "/")).parts
        if any(part in ("", ".", "..") for part in parts):
            continue
        if layout == "root" and len(parts) == 2 and parts[1].casefold().endswith((".fx", ".fxh")):
            total += item.file_size
            result.append((item, "Shaders", PurePosixPath(parts[1])))
            continue
        # GitHub archives wrap everything in "<repo>-<sha>/".
        if len(parts) < 3:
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
        return net.request(url, accept)

    def latest_commit(self, pack: ShaderPack, max_age: float = 15 * 60) -> str:
        cached = self._commits.get(pack.id)
        if cached and time.monotonic() - cached[0] < max_age:
            return cached[1]
        try:
            commit = net.github_branch_head(pack.repo, pack.branch) or ""
        except OSError:
            commit = ""
        if not commit:  # fall back to the REST API (rate-limited, but ETag-cached)
            url = f"https://api.github.com/repos/{pack.repo}/commits/{pack.branch}"
            commit = net.fetch(url, accept="application/vnd.github.sha", max_bytes=64).decode("ascii", "replace").strip()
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
                progress.download(response, output, pack.name)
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
        for needed in ((STANDARD_PACK,) if pack.id != STANDARD_PACK else ()) + pack.requires:
            if needed not in install.shader_packs:
                self.install(game, PACKS_BY_ID[needed], allow_backup)
                install = self.installer.store.get(game.id)
                assert install is not None
        commit = commit or self.latest_commit(pack)
        archive = archive or self.download(pack, commit)
        root = self.target_dir(game, install) / "reshade-shaders"
        destinations: set[Path] = set()
        with zipfile.ZipFile(archive) as contents, tempfile.TemporaryDirectory(prefix="shaderdeck-shaders-") as temporary:
            files = pack_files(contents, pack.layout)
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
            self.installer._preflight_all([destination for _source, destination in staged], install, allow_backup)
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
        """Record ReShade.ini as it is now (search paths just added, maybe edits made in game).

        If it is layered over another component's copy (RenoDX over ReShade) and has changed, its snapshot
        from before the layer goes, as `Installer._record_copy` does: restoring it on removal would undo those
        changes (the user's presets and hotkeys, these search paths). Removal then hands the file back as it is."""
        if not ini.is_file():
            return
        current = sha256(ini)
        files = []
        for item in install.files:
            if Path(item.path) != ini:
                files.append(item)
                continue
            backup = item.backup
            if item.previous_component and current != item.sha256 and backup:
                Path(backup).unlink(missing_ok=True)
                backup = None
            files.append(ManagedFile(item.path, item.component, current, backup, item.previous_component))
        install.files = files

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
        dependents = dependents_of(pack_id, install.shader_packs)
        if dependents:
            names = " and ".join(PACKS_BY_ID[other].name for other in dependents if other in PACKS_BY_ID)
            if pack_id == STANDARD_PACK:
                raise InstallError("Remove the other shader packs before the standard effects they rely on")
            raise InstallError(f"{names} use{'s' if len(dependents) == 1 else ''} this pack's files. Remove "
                               f"{'it' if len(dependents) == 1 else 'them'} first.")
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
