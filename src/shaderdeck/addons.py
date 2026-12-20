"""ReShade add-ons: ReShade's official list (Addons.ini) plus a few extras, installed per game.

The official list is the one ReShade's own setup offers
(https://github.com/crosire/reshade-shaders/blob/list/Addons.ini, fetched from raw GitHub and
ETag-cached, so it works offline after the first run). The extras are the add-ons RHI adds on top.

Add-on files (.addon64/.addon32/.addon) go beside ReShade's DLL; effect files that some add-ons ship
(.fx/.fxh, textures) go to reshade-shaders/{Shaders,Textures}/addon-<id>. Component "addon:<id>",
recorded in GameInstall.addons (id -> release fingerprint, see installer.remote_artifact_version).
"""
from __future__ import annotations

import configparser
import dataclasses
import re
import urllib.parse
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from . import net

if TYPE_CHECKING:
    from pathlib import Path

    from .installer import Installer
    from .models import Game, GameInstall

LIST_URL = "https://raw.githubusercontent.com/crosire/reshade-shaders/list/Addons.ini"
COMPONENT_PREFIX = "addon:"
MAX_ADDON_BYTES = 128 * 1024 * 1024
EFFECT_SUFFIXES = (".fx", ".fxh")
TEXTURE_SUFFIXES = (".png", ".dds", ".jpg", ".jpeg", ".bmp", ".tga")

CATEGORIES = ("HDR", "Effects and screenshots", "Tools")


@dataclass(frozen=True, slots=True)
class Addon:
    id: str
    name: str
    author: str
    description: str
    repository: str
    url64: str | None = None
    url32: str | None = None
    url: str | None = None         # one download for both (a zip, or a 64-bit .addon)
    category: str = "Tools"
    group: str | None = None       # only one add-on of a group per game (same file name)
    note: str | None = None        # shown under the description
    official: bool = True

    @property
    def component(self) -> str:
        return f"{COMPONENT_PREFIX}{self.id}"

    def download(self, bits: int) -> str | None:
        """The URL to fetch for a 32- or 64-bit game, or None when there's no build for it."""
        specific = self.url32 if bits == 32 else self.url64
        if specific:
            return specific
        if self.url and (self.url.casefold().endswith(".zip") or bits == 64):
            return self.url
        return None


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")[:48] or "addon"


def split_name(package: str) -> tuple[str, str]:
    """"Swap chain override by crosire" -> ("Swap chain override", "crosire")."""
    name, separator, author = package.partition(" by ")
    return (name.strip(), author.strip()) if separator and name.strip() else (package.strip(), "")


# Handled elsewhere in ShaderDeck, or Windows-only: never listed.
SKIPPED = {
    "renodx",                    # the RenoDX section installs the right add-on per game
    "display-commander",         # the Frame limiter section
    "obs-capture",               # replaces OBS's Windows capture driver
    "3dgamebridge",              # needs the Windows SR platform and an SR display
    "fix-window-transparency",   # Windows desktop composition
}
CATEGORY_OF = {
    "autohdr": "HDR",
    "swap-chain-override": "Tools",
    "screenshot": "Effects and screenshots",
    "screenshot-to-clipboard": "Effects and screenshots",
    "frame-capture": "Effects and screenshots",
    "shadertoggler": "Effects and screenshots",
    "reshadeeffectshadertoggler-rest": "Effects and screenshots",
    "igcs-connector": "Effects and screenshots",
    "adjust-depth": "Effects and screenshots",
}
# Friendlier names than the list's own.
NAME_OF = {"reshadeeffectshadertoggler-rest": "REST (Effect Shader Toggler)"}
GROUP_OF = {"reshadeeffectshadertoggler-rest": "rest"}
NOTES = {
    "freepie": "Needs FreePIE running inside the same Wine prefix.",
    "livesplit-overlay": "Needs LiveSplit's server running inside the same Wine prefix.",
}

EXTRAS: tuple[Addon, ...] = (
    Addon("reshade-hdr-metadata", "ReShade HDR Metadata", "EndlesslyFlowering",
          "Writes HDR metadata (MaxCLL, MaxFALL) into the swap chain, so displays that tone map by metadata "
          "get the brightness right.",
          "https://github.com/EndlesslyFlowering/ReShade-HDR-Metadata",
          url64="https://github.com/EndlesslyFlowering/ReShade-HDR-Metadata/releases/latest/download/reshade-hdr-metadata.addon64",
          url32="https://github.com/EndlesslyFlowering/ReShade-HDR-Metadata/releases/latest/download/reshade-hdr-metadata.addon32",
          category="HDR", official=False),
    Addon("renodx-upgrade", "RenoDX Upgrade", "OopyDoopy",
          "Upgrades a DX9+ game's render targets for HDR and adds inverse tone mapping, for games without a "
          "RenoDX or Luma mod. Pair it with an HDR shader pack.",
          "https://github.com/OopyDoopy/renodx",
          url64="https://github.com/OopyDoopy/renodx/releases/download/snapshot/renodx-upgrade.addon64",
          url32="https://github.com/OopyDoopy/renodx/releases/download/snapshot/renodx-upgrade.addon32",
          category="HDR", official=False),
    Addon("renodx-dlssfix", "RenoDX DLSS Fix", "ShortFuse",
          "Makes ReShade draw on the game's own frames instead of generated ones, and hides DLSS upscaling "
          "from ReShade.",
          "https://github.com/clshortfuse/renodx",
          url64="https://github.com/clshortfuse/renodx/releases/download/snapshot/renodx-dlssfix.addon64",
          category="HDR", official=False),
    Addon("screenshot-discord-fix", "Screenshot Discord Fix", "Jahbanny",
          "Strips the HDR colour tag from ReShade's PNG screenshots so Discord and browsers show them "
          "correctly.",
          "https://github.com/Jahbanny/reshade-screenshot-discord-fix",
          url64="https://github.com/Jahbanny/reshade-screenshot-discord-fix/releases/latest/download/screenshot-discord-fix.addon64",
          url32="https://github.com/Jahbanny/reshade-screenshot-discord-fix/releases/latest/download/screenshot-discord-fix.addon32",
          category="Effects and screenshots", official=False),
    Addon("rest-badassbaboon", "REST (BadassBaboon's fork)", "BadassBaboon",
          "Effect Shader Toggler fork: places ReShade effects at a chosen point in the game's frame, for "
          "example before the HUD.",
          "https://github.com/BadassBaboon/ReshadeEffectShaderToggler",
          url="https://github.com/BadassBaboon/ReshadeEffectShaderToggler/releases/latest/download/release.zip",
          category="Effects and screenshots", group="rest", official=False),
    Addon("rest-enhanced", "REST Enhanced", "Pav-Osmolski",
          "Effect Shader Toggler fork with automatic scene colour handling and per-game guides.",
          "https://github.com/Pav-Osmolski/ReshadeEffectShaderToggler",
          url="https://github.com/Pav-Osmolski/ReshadeEffectShaderToggler/releases/download/v1.7.8.680/REST-Enhanced-Modern-v1.7.8.680.zip",
          category="Effects and screenshots", group="rest", official=False),
    Addon("renodx-devkit", "RenoDX DevKit", "ShortFuse",
          "Shader dumping and debugging tools for people making RenoDX mods.",
          "https://github.com/clshortfuse/renodx",
          url64="https://github.com/clshortfuse/renodx/releases/download/snapshot/renodx-devkit.addon64",
          url32="https://github.com/clshortfuse/renodx/releases/download/snapshot/renodx-devkit.addon32",
          category="Tools", official=False),
)


def _https(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value.startswith("https://") else None


def parse_list(text: str) -> list[Addon]:
    """Parse ReShade's Addons.ini; entries without a download or for other parts of ShaderDeck are left out."""
    parser = configparser.ConfigParser(interpolation=None, strict=False, comment_prefixes=("#", ";"))
    parser.optionxform = str  # type: ignore[assignment]
    try:
        parser.read_string(text)
    except configparser.Error:
        return []
    result: list[Addon] = []
    seen: set[str] = set()
    for section in parser.sections():
        entry = parser[section]
        package = (entry.get("PackageName") or "").strip()
        if not package:
            continue
        name, author = split_name(package)
        addon_id = slug(name)
        url64, url32, url = (_https(entry.get(key)) for key in ("DownloadUrl64", "DownloadUrl32", "DownloadUrl"))
        if addon_id in SKIPPED or addon_id in seen or not (url64 or url32 or url):
            continue
        seen.add(addon_id)
        result.append(Addon(
            addon_id, NAME_OF.get(addon_id, name), author, " ".join((entry.get("PackageDescription") or "").split()),
            _https(entry.get("RepositoryUrl")) or "", url64, url32, url,
            category=CATEGORY_OF.get(addon_id, "Tools"), group=GROUP_OF.get(addon_id), note=NOTES.get(addon_id),
        ))
    return result


def catalog(text: str | None) -> list[Addon]:
    """The official list (when known) followed by the extras, ids unique."""
    addons = parse_list(text) if text else []
    taken = {addon.id for addon in addons}
    return addons + [extra for extra in EXTRAS if extra.id not in taken]


def load_catalog(refresh: bool = True) -> list[Addon]:
    """Fetch the official list (ETag-cached; stale copy when offline). Extras alone if never fetched."""
    text: bytes | None = None
    if refresh:
        try:
            text = net.fetch(LIST_URL, max_bytes=1024 * 1024)
        except OSError:
            text = None
    if text is None:
        text = net.cached(LIST_URL)
    return catalog(text.decode("utf-8", "replace") if text else None)


def addon_files(archive: zipfile.ZipFile, bits: int) -> list[tuple[zipfile.ZipInfo, str, PurePosixPath]]:
    """(member, kind, relative path) to install from a zipped add-on.

    kind "addon": the add-on itself (beside ReShade; .addon64 or .addon32 for the game's bitness, or a
    plain .addon); "Shaders"/"Textures": effect files the add-on uses."""
    wanted = ".addon32" if bits == 32 else ".addon64"
    result: list[tuple[zipfile.ZipInfo, str, PurePosixPath]] = []
    total = 0
    for item in archive.infolist():
        if item.is_dir():
            continue
        parts = PurePosixPath(item.filename.replace("\\", "/")).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            continue
        name = parts[-1].casefold()
        if name.endswith((wanted, ".addon")):
            kind, relative = "addon", PurePosixPath(parts[-1])
        elif name.endswith(EFFECT_SUFFIXES):
            kind, relative = "Shaders", PurePosixPath(parts[-1])
        elif name.endswith(TEXTURE_SUFFIXES) and any(part.casefold() == "textures" for part in parts[:-1]):
            kind, relative = "Textures", PurePosixPath(parts[-1])
        else:
            continue
        total += item.file_size
        if total > MAX_ADDON_BYTES:
            from .installer import InstallError
            raise InstallError("The add-on expands beyond the safe size limit")
        result.append((item, kind, relative))
    return _one_per_name(result, bits)


_BITNESS_FOLDERS = {64: {"x64", "64", "win64", "64bit", "64-bit", "amd64"},
                    32: {"x86", "32", "win32", "32bit", "32-bit", "i386"}}


def _one_per_name(files: list, bits: int) -> list:
    """Files land by name alone, so two members with one name would overwrite each other (the last one in the
    zip winning). Identical copies are fine. Add-on builds for both bitnesses under one name: take the one in the
    game's folder (x64/x86…). Anything else ambiguous is refused rather than guessed."""
    from .installer import InstallError

    groups: dict[tuple[str, str], list] = {}
    for entry in files:
        groups.setdefault((entry[1], entry[2].name.casefold()), []).append(entry)
    chosen = []
    for (kind, name), entries in groups.items():
        if len(entries) == 1 or len({(entry[0].CRC, entry[0].file_size) for entry in entries}) == 1:
            # One file, or identical copies (VREM ships the same build in bin/ and bin-mt/): nothing to choose.
            chosen.append(entries[0])
            continue
        if kind == "addon":
            matching = [entry for entry in entries if any(
                part.casefold() in _BITNESS_FOLDERS[bits]
                for part in PurePosixPath(entry[0].filename.replace("\\", "/")).parts[:-1])]
            if len(matching) == 1:
                chosen.append(matching[0])
                continue
        raise InstallError(f"The add-on's download has more than one file named {entries[0][2].name}, "
                           "so ShaderDeck can't tell which to install")
    order = {id(entry): index for index, entry in enumerate(files)}
    return sorted(chosen, key=lambda entry: order[id(entry)])


class AddonService:
    """Install, update and remove add-ons; the catalog is loaded once and refreshed on demand."""

    def __init__(self, installer: "Installer"):
        self.installer = installer
        self._catalog: list[Addon] | None = None

    def catalog(self, refresh: bool = False) -> list[Addon]:
        if self._catalog is None or refresh:
            self._catalog = load_catalog(refresh=True)
        return self._catalog

    def known(self) -> list[Addon]:
        """The catalog loaded so far, without touching the network (extras alone before the first load)."""
        return self._catalog if self._catalog is not None else catalog(_cached_text())

    def find(self, addon_id: str) -> Addon | None:
        return next((addon for addon in self.known() if addon.id == addon_id), None)

    @staticmethod
    def installed_bits(install: "GameInstall", addon_id: str) -> int:
        names = [PurePosixPath(item.path).name.casefold() for item in install.files
                 if item.component == f"{COMPONENT_PREFIX}{addon_id}"]
        return 32 if any(name.endswith(".addon32") for name in names) else 64

    def install(self, game: "Game", addon: Addon, allow_backup: bool = False,
                release: str | None = None, source: "Path | None" = None) -> "GameInstall":
        import shutil
        import tempfile
        from pathlib import Path

        from .installer import InstallError, pe_architecture, remote_artifact_version, sha256
        from .limiters import is_pe_file
        from .shaders import ShaderPackService, ensure_search_paths

        installer = self.installer
        if not game.executable:
            raise InstallError("Select a Windows game executable first")
        install = installer.store.get(game.id)
        if not install or not install.reshade_version:
            raise InstallError("Install ReShade with full add-on support first")
        bits = pe_architecture(game.executable)
        url = addon.download(bits)
        if not url:
            raise InstallError(f"{addon.name} has no {bits}-bit build")
        if source is None:
            release = release or remote_artifact_version(url)
            with tempfile.TemporaryDirectory(prefix="shaderdeck-addon-") as temporary:
                # The URL comes from a downloaded list: keep only a plain file name from it.
                name = re.sub(r"[^\w.+-]", "_", urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]))
                name = name.strip(".") or f"{addon.id}.addon"
                downloaded = installer._download(url, Path(temporary) / name, addon.name)
                return self.install(game, addon, allow_backup, release, downloaded)
        base = installer.limiter_target_dir(game, install)
        effects = base / "reshade-shaders"
        folder = f"addon-{addon.id}"
        staged: list[tuple[Path, Path]] = []
        with tempfile.TemporaryDirectory(prefix="shaderdeck-addon-") as temporary:
            if zipfile.is_zipfile(source):
                with zipfile.ZipFile(source) as archive:
                    files = addon_files(archive, bits)
                    if not any(kind == "addon" for _item, kind, _relative in files):
                        raise InstallError(f"{addon.name} has no {bits}-bit add-on file in its download")
                    for item, kind, relative in files:
                        target = (base / relative.name if kind == "addon"
                                  else effects / kind / folder / relative.name)
                        copy = Path(temporary) / kind / relative.name
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(item) as reader, copy.open("wb") as writer:
                            shutil.copyfileobj(reader, writer)
                        staged.append((copy, target))
            elif is_pe_file(source) and source.name.casefold().endswith((".addon", ".addon32", ".addon64")):
                # Only an add-on file name: a list entry must not drop a dxgi.dll or the like beside the game.
                staged.append((source, base / source.name))
            else:
                raise InstallError(f"The downloaded {addon.name} is not a ReShade add-on")
            # Only one add-on of a group (same file names, e.g. the REST forks) per game: switching
            # removes the other one first. Check the new one can go in before that, as if the other were
            # already gone, so a conflict (or a cancelled prompt) leaves the old one installed.
            outgoing = [key for key in install.addons if key != addon.id and addon.group
                        and (known := self.find(key)) and known.group == addon.group]
            if outgoing:
                leaving = {f"{COMPONENT_PREFIX}{key}" for key in outgoing}
                probe = dataclasses.replace(install, files=[item for item in install.files
                                                            if item.component not in leaving])
                vanishing = {Path(item.path) for item in install.files if item.component in leaving
                             and Path(item.path).is_file() and sha256(Path(item.path)) == item.sha256}
                for _copy, target in staged:
                    installer._claim_dll(probe, target, addon.component)
                installer._preflight_all([target for _copy, target in staged if target not in vanishing],
                                         probe, allow_backup)
            for other in outgoing:
                self.remove(game, other)
                install = installer.store.get(game.id) or install
            for _copy, target in staged:
                installer._claim_dll(install, target, addon.component)
            installer._preflight_all([target for _copy, target in staged], install, allow_backup)
            for copy, target in staged:
                installer._record_copy(copy, target, addon.component, install, allow_backup)
        installer._remove_stale_component_files(install, addon.component, {target for _copy, target in staged})
        for kind in ("Shaders", "Textures"):
            ShaderPackService._prune_empty(effects / kind / folder)
        if any(target.is_relative_to(effects) for _copy, target in staged):
            ini = base / "ReShade.ini"
            ensure_search_paths(ini)
            ShaderPackService._refresh_ini_record(install, ini)
        install.addons[addon.id] = release or ""
        installer.store.save(install)
        return install

    def remove(self, game: "Game", addon_id: str) -> "GameInstall | None":
        from .shaders import ShaderPackService

        installer = self.installer
        install = installer.store.get(game.id)
        if not install or addon_id not in install.addons:
            return install
        effects = installer.limiter_target_dir(game, install) / "reshade-shaders"
        installer.uninstall(game.id, f"{COMPONENT_PREFIX}{addon_id}")
        for kind in ("Shaders", "Textures"):
            ShaderPackService._prune_empty(effects / kind / f"addon-{addon_id}")
        return installer.store.get(game.id)

    def updates(self, install: "GameInstall") -> dict[str, str]:
        """Add-on id -> newer release fingerprint, for every installed add-on that changed."""
        from .installer import remote_artifact_version

        available: dict[str, str] = {}
        for addon_id, release in install.addons.items():
            addon = self.find(addon_id)
            url = addon.download(self.installed_bits(install, addon_id)) if addon else None
            if not url:
                continue
            latest = remote_artifact_version(url)
            if latest != release:
                available[addon_id] = latest
        return available


def _cached_text() -> str | None:
    cached = net.cached(LIST_URL)
    return cached.decode("utf-8", "replace") if cached else None


