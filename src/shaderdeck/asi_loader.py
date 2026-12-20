"""Ultimate ASI Loader (ThirteenAG/Ultimate-ASI-Loader): loads .asi plugins (fixes and mods).

It is one DLL that works under many system DLL names. If the game already has a file with the
chosen name, the original is kept as <name>Hooked.dll, which the loader loads too (its README).
Under Proton the chosen name needs a WINEDLLOVERRIDES entry like any proxy DLL.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

REPO = "ThirteenAG/Ultimate-ASI-Loader"
PAGE_URL = f"https://github.com/{REPO}"
INNER_DLL = "dinput8.dll"
SUMMARY = "Loads .asi plugins: game fixes, widescreen patches and other mods."

# Names the loader works under (from RHI and the loader's README), per bitness.
WIN64_NAMES = (
    "version.dll", "winmm.dll", "winhttp.dll", "dinput8.dll", "d3d9.dll", "d3d10.dll", "d3d11.dll",
    "d3d12.dll", "dxgi.dll", "dsound.dll", "wininet.dll", "binkw64.dll", "bink2w64.dll",
    "xinput1_1.dll", "xinput1_2.dll", "xinput1_3.dll", "xinput1_4.dll", "xinput9_1_0.dll", "xinputuap.dll",
)
WIN32_NAMES = (
    "version.dll", "winmm.dll", "winhttp.dll", "dinput8.dll", "d3d8.dll", "d3d9.dll", "d3d10.dll",
    "d3d11.dll", "d3d12.dll", "dxgi.dll", "ddraw.dll", "dinput.dll", "dsound.dll", "msacm32.dll",
    "msvfw32.dll", "wininet.dll", "xlive.dll", "binkw32.dll", "bink2w32.dll", "vorbisFile.dll",
    "xinput1_1.dll", "xinput1_2.dll", "xinput1_3.dll", "xinput1_4.dll", "xinput9_1_0.dll", "xinputuap.dll",
)
ALL_NAMES = frozenset(name.casefold() for name in (*WIN64_NAMES, *WIN32_NAMES))
# RHI marks these as recommended for most games: graphics DLL names are usually ReShade's.
RECOMMENDED = ("version.dll", "winmm.dll", "winhttp.dll")
# Names another mod needs and ShaderDeck may not see (Mod Organizer 2 keeps them virtual). From RHI.
RESERVED = {
    "Cyberpunk 2077": {"version.dll": "Cyber Engine Tweaks", "winmm.dll": "RED4ext"},
}
PLUGIN_FOLDERS = ("", "scripts", "plugins", "update")
# ReShade loaded as a plugin instead of as a system DLL: it then hooks every graphics API itself, and
# leaves dxgi.dll and the other names free for other mods. Lower case, like ShaderDeck's proxy names.
RESHADE_ASI = "reshade.asi"
COMPONENT_NAMES = {"reshade": "ReShade", "renodx": "RenoDX", "luma": "Luma", "limiter": "the frame limiter",
                   "reframework": "REFramework", "optiscaler": "OptiScaler", "asi": "the ASI Loader",
                   "neural": "neural rendering"}


def url(bits: int) -> str:
    asset = "Ultimate-ASI-Loader_x64.zip" if bits == 64 else "Ultimate-ASI-Loader.zip"
    return f"https://github.com/{REPO}/releases/latest/download/{asset}"


def names_for(bits: int) -> tuple[str, ...]:
    return WIN64_NAMES if bits == 64 else WIN32_NAMES


def hooked_name(dll_name: str) -> str:
    """"version.dll" → "versionHooked.dll", the name the loader looks for to chain the original."""
    path = Path(dll_name)
    return f"{path.stem}Hooked{path.suffix}"


@dataclass(frozen=True, slots=True)
class NameChoice:
    name: str
    available: bool
    note: str  # why it's recommended or unavailable; empty otherwise


def name_choices(bits: int, game_name: str, owners: dict[str, str], current: str | None) -> list[NameChoice]:
    """Every name the loader can use here, recommended first. owners: lower-case DLL name → component."""
    reserved = {name.casefold(): mod for name, mod in RESERVED.get(game_name, {}).items()}
    names = list(names_for(bits))
    names.sort(key=lambda name: (name not in RECOMMENDED, RECOMMENDED.index(name) if name in RECOMMENDED else 0))
    choices = []
    for name in names:
        key = name.casefold()
        owner = owners.get(key)
        if current and key == current.casefold():
            choices.append(NameChoice(name, True, "installed"))
        elif owner and owner != "asi":
            choices.append(NameChoice(name, False, f"used by {COMPONENT_NAMES.get(owner, owner)}"))
        elif key in reserved:
            choices.append(NameChoice(name, False, f"kept free for {reserved[key]}"))
        else:
            choices.append(NameChoice(name, True, "recommended" if name in RECOMMENDED else ""))
    return choices


def default_name(choices: list[NameChoice]) -> str | None:
    installed = next((choice.name for choice in choices if choice.note == "installed"), None)
    return installed or next((choice.name for choice in choices if choice.available), None)


def is_asi_loader(path: Path) -> bool:
    """True for a copy of the Ultimate ASI Loader (a mod may ship its own)."""
    try:
        data = path.read_bytes()
    except OSError:
        return False
    markers = (b"Ultimate-ASI-Loader", b"Ultimate ASI Loader")
    return any(marker in data or marker.decode().encode("utf-16-le") in data for marker in markers)


def count_plugins(game_dir: Path) -> int:
    """.asi files where the loader looks: the game folder and its scripts, plugins and update folders."""
    total = 0
    for folder in PLUGIN_FOLDERS:
        directory = game_dir / folder if folder else game_dir
        try:
            total += sum(1 for path in directory.iterdir() if path.suffix.casefold() == ".asi" and path.is_file())
        except OSError:
            continue
    return total
