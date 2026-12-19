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
MAIN_DLL = "OptiScaler.dll"
INI_NAME = "OptiScaler.ini"
RESHADE_NAME = "ReShade64.dll"
SUMMARY = "Replaces the game's upscaler with FSR, XeSS or DLSS, and adds frame generation."
NAMES = ("dxgi.dll", "winmm.dll", "version.dll", "dbghelp.dll", "d3d12.dll", "wininet.dll", "winhttp.dll")
# Files in the archive that are not part of an installation.
SKIPPED = ("setup_linux.sh", "setup_windows.bat", ".complete")  # .complete: ShaderDeck's staging marker
# Logs OptiScaler and its helpers write beside the game (the official uninstaller removes them).
LOGS = ("OptiScaler.log", "fakenvapi.log", "dlssg_to_fsr3.log")
FOLDERS = ("D3D12_Optiscaler", "Licenses", "DlssOverrides")
EXTRACTORS = (("bsdtar", "-xf", "{archive}", "-C", "{dest}"), ("7z", "x", "-y", "-o{dest}", "{archive}"),
              ("7za", "x", "-y", "-o{dest}", "{archive}"), ("7zz", "x", "-y", "-o{dest}", "{archive}"))


def default_name(vulkan: bool) -> str:
    """dxgi.dll doesn't load OptiScaler in Vulkan games; RHI uses winmm.dll there."""
    return "winmm.dll" if vulkan else "dxgi.dll"


def release_asset(html: str, tag: str) -> str | None:
    """The .7z download URL from GitHub's expanded_assets page for a release."""
    quoted = re.escape(urllib.parse.quote(tag))
    match = re.search(rf'href="(/{re.escape(REPO)}/releases/download/{quoted}/[^"]+\.7z)"', html, re.I)
    return f"https://github.com{match.group(1)}" if match else None


def assets_page(tag: str) -> str:
    return f"https://github.com/{REPO}/releases/expanded_assets/{urllib.parse.quote(tag)}"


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
    return choices


def hidden_names(owners: dict[str, str], current: str | None) -> list[tuple[str, str]]:
    """(name, why) for the names name_choices leaves out: another mod's DLL."""
    from .asi_loader import COMPONENT_NAMES

    hidden = []
    for name in NAMES:
        owner = owners.get(name.casefold())
        if owner and owner not in ("reshade", "optiscaler") and not (current and name.casefold() == current.casefold()):
            hidden.append((name, f"used by {COMPONENT_NAMES.get(owner, owner)}"))
    return hidden


def pick_default(choices: list[tuple[str, str]], vulkan: bool) -> str | None:
    names = [name for name, _note in choices]
    for wanted in (next((name for name, note in choices if note == "installed"), None), default_name(vulkan)):
        if wanted in names:
            return wanted
    return names[0] if names else None
