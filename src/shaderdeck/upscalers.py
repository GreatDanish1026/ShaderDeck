"""Upscaler upgrades through GE-Proton launch options (no files in the game folder).

GE-Proton downloads newer upscaler DLLs into the prefix when these variables are set (its README,
"Enabling FSR 4" and the variables table):
- PROTON_FSR4_UPGRADE=1: amdxcffx64.dll, so games with FSR 3.1 use FSR 4 on AMD RDNA3/RDNA4.
  OptiScaler's wiki (FSR4 Compatibility List › Linux Setup) uses the same variable, with Mesa 25.2+.
- PROTON_DLSS_UPGRADE=1: the newest nvngx_dlss/dlssg DLLs and the latest preset, on NVIDIA.
Valve's own Proton doesn't document either, so the UI says they need GE-Proton (or a fork such as
Proton-EM or proton-cachyos).

This is ShaderDeck's answer to RHI's DLSS DLL swapping: no files to stage or restore.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

AMD_VENDOR = "0x1002"
NVIDIA_VENDOR = "0x10de"


@dataclass(frozen=True, slots=True)
class Upgrade:
    id: str
    variable: str
    title: str
    subtitle: str
    vendor: str


UPGRADES = (
    Upgrade(
        "fsr4", "PROTON_FSR4_UPGRADE", "FSR 4 upgrade",
        "Games with FSR 3.1, or OptiScaler, use FSR 4 on AMD RDNA 3 and RDNA 4 GPUs. "
        "Needs GE-Proton 10-4 or newer and Mesa 25.2 or newer.",
        AMD_VENDOR,
    ),
    Upgrade(
        "dlss", "PROTON_DLSS_UPGRADE", "DLSS upgrade",
        "Games with DLSS use the newest DLSS version and preset on NVIDIA GPUs. Needs GE-Proton.",
        NVIDIA_VENDOR,
    ),
)
BY_VARIABLE = {upgrade.variable: upgrade for upgrade in UPGRADES}


# An AMD card with less video memory than this is a CPU's integrated graphics (its carve-out of system
# memory); no RDNA 3 or 4 graphics card has so little.
INTEGRATED_VRAM = 3 * 1024 ** 3


def gpu_vendors(drm: Path = Path("/sys/class/drm")) -> frozenset[str]:
    """PCI vendor ids of the DRM cards games run on ("0x1002" AMD, "0x10de" NVIDIA, "0x8086" Intel).

    A CPU's AMD graphics beside another vendor's graphics card is left out: games run on the card, and
    the integrated chip can't use FSR 4 (a Ryzen 7000 desktop with an NVIDIA card would offer it)."""
    found: list[tuple[str, bool]] = []
    try:
        cards = [path for path in drm.iterdir() if re.fullmatch(r"card\d+", path.name)]
    except OSError:
        return frozenset()
    for card in cards:
        try:
            vendor = (card / "device" / "vendor").read_text().strip().casefold()
        except OSError:
            continue
        integrated = False
        if vendor == AMD_VENDOR:
            try:
                integrated = int((card / "device" / "mem_info_vram_total").read_text().strip()) < INTEGRATED_VRAM
            except (OSError, ValueError):
                integrated = False
        found.append((vendor, integrated))
    vendors = {vendor for vendor, _integrated in found}
    if any(vendor != AMD_VENDOR for vendor in vendors):
        vendors = {vendor for vendor, integrated in found if not integrated}
    return frozenset(vendors)


def available(vendors: frozenset[str], env: dict[str, str] | None = None) -> list[Upgrade]:
    """Upgrades for the GPUs in this computer, plus any already set (so they can be turned off)."""
    env = env or {}
    return [upgrade for upgrade in UPGRADES if upgrade.vendor in vendors or upgrade.variable in env]


def env_for(enabled: set[str]) -> dict[str, str]:
    """{"PROTON_FSR4_UPGRADE": "1"} for the upgrade ids that are switched on, in a fixed order."""
    return {upgrade.variable: "1" for upgrade in UPGRADES if upgrade.id in enabled}


# Neural rendering (neural.py) needs Proton's NVAPI; Valve's Proton and GE-Proton name the switch differently.
NVAPI_VARIABLES = ("PROTON_ENABLE_NVAPI", "PROTON_FORCE_NVAPI")


def describe(env: dict[str, str]) -> str:
    """ "FSR 4 upgrade", or "FSR 4 and DLSS upgrades", for the upgrades in env (plus NVAPI); empty when none."""
    names = [upgrade.title for upgrade in UPGRADES if upgrade.variable in env]
    text = (" and ".join(name.removesuffix(" upgrade") for name in names) + " upgrades" if len(names) > 1
            else names[0] if names else "")
    if any(variable in env for variable in NVAPI_VARIABLES):
        text = f"{text} and NVAPI switch for neural rendering" if text else "NVAPI switch for neural rendering"
    return text
