"""OptiScaler (optiscaler/OptiScaler): swaps a game's upscaler (DLSS/FSR/XeSS) and adds frame generation.

The release is one .7z meant to be extracted into the game folder, with OptiScaler.dll renamed to a
system DLL name (official setup_linux.sh). Under Proton that name needs a WINEDLLOVERRIDES entry.
ReShade loads through OptiScaler as ReShade64.dll with [Plugins] LoadReshade=true (OptiScaler wiki,
and what RHI does).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path

REPO = "optiscaler/OptiScaler"
PAGE_URL = f"https://github.com/{REPO}"
WIKI_URL = f"{PAGE_URL}/wiki"
# Recorded as the install's URL; installer.remote_artifact_version reads the release tag from it.
LATEST_URL = f"https://github.com/{REPO}/releases/latest"
# Nightly builds (OptiScaler 10 pre-releases) are published to a separate repository, one dated
# pre-release a day (nightly-YYYYMMDD), so /releases/latest doesn't point at them.
NIGHTLY_REPO = "optiscaler/OptiScaler-nightly"
NIGHTLY_URL = f"https://github.com/{NIGHTLY_REPO}/releases"
MAIN_DLL = "OptiScaler.dll"
INI_NAME = "OptiScaler.ini"
RESHADE_NAME = "ReShade64.dll"
SUMMARY = "Replaces the game's upscaler with FSR, XeSS or DLSS, and adds frame generation."
NAMES = ("dxgi.dll", "winmm.dll", "version.dll", "dbghelp.dll", "d3d12.dll", "wininet.dll", "winhttp.dll")
# The official setup scripts also offer OptiScaler.asi, for an ASI loader to load (no DLL name taken).
ASI_NAME = "OptiScaler.asi"
# Files in the archive that are not part of an installation.
SKIPPED = ("setup_linux.sh", "setup_windows.bat", ".complete")  # .complete: ShaderDeck's staging marker
# Logs OptiScaler and its helpers write beside the game (the official uninstaller removes them).
LOGS = ("OptiScaler.log", "fakenvapi.log", "dlssg_to_fsr3.log")
# Deepest first, so a folder emptied by the one before it goes too. OptiScaler 10 (nightly) keeps its
# helper DLLs in an OptiScaler/ subfolder.
FOLDERS = ("OptiScaler/plugins", "OptiScaler/D3D12_OptiScaler", "OptiScaler", "plugins",
           "D3D12_Optiscaler", "Licenses", "DlssOverrides")

# OptiPatcher (optiscaler/OptiPatcher): an ASI plugin OptiScaler loads ([Plugins] LoadAsiPlugins=true) that
# patches supported games to offer DLSS inputs on AMD and Intel without spoofing an NVIDIA GPU.
OPTIPATCHER_NAME = "OptiPatcher.asi"
OPTIPATCHER_URL = "https://github.com/optiscaler/OptiPatcher/releases/download/rolling/OptiPatcher.asi"
OPTIPATCHER_GAMES_URL = "https://github.com/optiscaler/OptiPatcher/blob/main/GameSupport.md"


def plugins_folder(release: str | None) -> Path:
    """Where OptiScaler looks for .asi plugins: OptiScaler/plugins from version 10, plugins before
    (OptiPatcher's README)."""
    return Path("plugins") if release and re.match(r"v?0\.", release) else Path("OptiScaler/plugins")
EXTRACTORS = (("bsdtar", "-xf", "{archive}", "-C", "{dest}"), ("7z", "x", "-y", "-o{dest}", "{archive}"),
              ("7za", "x", "-y", "-o{dest}", "{archive}"), ("7zz", "x", "-y", "-o{dest}", "{archive}"))


def default_name(vulkan: bool) -> str:
    """dxgi.dll doesn't load OptiScaler in Vulkan games; RHI uses winmm.dll there."""
    return "winmm.dll" if vulkan else "dxgi.dll"


def is_nightly(value: str | None) -> bool:
    """A nightly tag (nightly-20261220) or the nightly install URL."""
    return bool(value) and (value == NIGHTLY_URL or bool(re.fullmatch(r"nightly-\d{8}", value or "")))


def repo_for(tag: str) -> str:
    return NIGHTLY_REPO if is_nightly(tag) else REPO


def newest_nightly(html: str) -> str | None:
    """The newest nightly-YYYYMMDD tag on the nightly repository's releases page."""
    tags = re.findall(rf"/{re.escape(NIGHTLY_REPO)}/releases/tag/(nightly-\d{{8}})", html)
    return max(tags) if tags else None


def release_asset(html: str, tag: str) -> str | None:
    """The .7z download URL from GitHub's expanded_assets page for a release."""
    quoted = re.escape(urllib.parse.quote(tag))
    match = re.search(rf'href="(/{re.escape(repo_for(tag))}/releases/download/{quoted}/[^"]+\.7z)"', html, re.I)
    return f"https://github.com{match.group(1)}" if match else None


def assets_page(tag: str) -> str:
    return f"https://github.com/{repo_for(tag)}/releases/expanded_assets/{urllib.parse.quote(tag)}"


def display_version(tag: str) -> str:
    """ "v0.9.5" stays; "nightly-20261220" → "nightly 2026-12-20"."""
    match = re.fullmatch(r"nightly-(\d{4})(\d{2})(\d{2})", tag)
    return f"nightly {match.group(1)}-{match.group(2)}-{match.group(3)}" if match else tag


def extract(archive: Path, destination: Path) -> None:
    """Unpack the .7z with bsdtar (in the Flatpak runtime) or 7-Zip (commonly on the host)."""
    destination.mkdir(parents=True, exist_ok=True)
    for command in EXTRACTORS:
        if not shutil.which(command[0]):
            continue
        arguments = [part.format(archive=archive, dest=destination) for part in command]
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=600)
        if result.returncode == 0:
            return
        raise ValueError(f"{command[0]} couldn't unpack the archive: {result.stderr.strip()[:200]}")
    raise ValueError("Unpacking OptiScaler needs bsdtar or 7-Zip (7z), and neither is installed")


def payload(root: Path) -> list[Path]:
    """Files to install, relative to the archive root (the README and setup scripts are left out)."""
    files = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or path.is_symlink() or ".." in relative.parts:
            continue
        if relative.name in SKIPPED or (len(relative.parts) == 1 and relative.name.startswith("!!")):
            continue
        files.append(relative)
    return files


def ini_set(content: str, section: str, key: str, value: str) -> str:
    """Set key=value in [section], keeping the rest of the file (comments, order, line endings)."""
    newline = "\r\n" if "\r\n" in content else "\n"
    lines = content.splitlines()
    current = None
    insert_at = None
    for index, line in enumerate(lines):
        header = re.match(r"^\s*\[([^]]+)]\s*$", line)
        if header:
            if current == section.casefold() and insert_at is None:
                insert_at = index
            current = header.group(1).strip().casefold()
            continue
        if current == section.casefold() and re.match(rf"^\s*{re.escape(key)}\s*=", line, re.I):
            lines[index] = f"{key}={value}"
            return newline.join(lines) + newline
    if current == section.casefold() and insert_at is None:
        insert_at = len(lines)
    if insert_at is None:
        lines += ["", f"[{section}]", f"{key}={value}"]
    else:
        lines.insert(insert_at, f"{key}={value}")
    return newline.join(lines) + newline


def name_choices(owners: dict[str, str], current: str | None, vulkan: bool) -> list[tuple[str, str]]:
    """(name, note) for every name OptiScaler can use here; a name ReShade holds is shared with it.

    owners: lower-case DLL name → component, from Installer.dll_owners."""
    choices = []
    for name in NAMES:
        owner = owners.get(name.casefold())
        if current and name.casefold() == current.casefold():
            choices.append((name, "installed"))
        elif owner == "reshade":
            choices.append((name, "reshade"))
        elif owner and owner != "optiscaler":
            continue
        else:
            choices.append((name, "recommended" if name == default_name(vulkan) else ""))
    if current and current.casefold() == ASI_NAME.casefold():
        choices.append((ASI_NAME, "installed"))
    elif "asi" in owners.values():
        choices.append((ASI_NAME, "asi"))
    return choices


def hidden_names(owners: dict[str, str], current: str | None) -> list[tuple[str, str]]:
    """(name, why) for the names name_choices leaves out: another mod's DLL."""
    from .asi_loader import COMPONENT_NAMES

    hidden = []
    for name in NAMES:
        owner = owners.get(name.casefold())
        if owner and owner not in ("reshade", "optiscaler") and not (current and name.casefold() == current.casefold()):
            hidden.append((name, f"used by {COMPONENT_NAMES.get(owner, owner)}"))
    if "asi" not in owners.values() and not (current and current.casefold() == ASI_NAME.casefold()):
        hidden.append((ASI_NAME, "needs the ASI Loader, under Other Tools"))
    return hidden


def pick_default(choices: list[tuple[str, str]], vulkan: bool) -> str | None:
    names = [name for name, _note in choices]
    for wanted in (next((name for name, note in choices if note == "installed"), None), default_name(vulkan)):
        if wanted in names:
            return wanted
    return names[0] if names else None
