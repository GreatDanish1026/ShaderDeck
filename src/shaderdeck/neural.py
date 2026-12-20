"""DLSS 5 neural rendering under Proton, through NapXDD's addon-dlssnr-linux (GPL-3.0).

RHI's methods (GITC Uplift, DLSS5 Tool, Feeder…) rely on the driver's NGX dispatch for the neural
rendering feature, which fails under Proton: the feature arrives through NVIDIA's over-the-air updater,
which doesn't run under Wine (black screen, FAIL_OutOfDate). addon-dlssnr-linux drives the model DLL
directly through a forwarder whose name contains "nvngx.dll". It needs:

- an RTX 40 or 50 GPU and a recent driver; Proton with NVAPI (PROTON_ENABLE_NVAPI on Valve's Proton,
  PROTON_FORCE_NVAPI on GE-Proton and proton-cachyos: both are set, each build ignores the other);
- a D3D12 game with DLSS Super Resolution switched on in game (the pass runs on DLSS's output), and
  ReShade as dxgi.dll;
- NVIDIA's model, nvngx_dlssnr.dll, beside the game. It isn't released for redistribution (the Linux
  projects call it a leaked runtime), so ShaderDeck never downloads or ships it: a copy in the user's
  Downloads folder is picked up, or the user picks one elsewhere, or a DLSS 5 game's own copy is used.

https://github.com/NapXDD/addon-dlssnr-linux
"""
from __future__ import annotations

import hashlib
from pathlib import Path

REPO = "NapXDD/addon-dlssnr-linux"
PAGE = f"https://github.com/{REPO}"
TESTED_GAMES = f"{PAGE}/wiki/Tested-Games"
ADDON = "dlssnr-linux.addon64"
FORWARDER = "nvngx.dll_nrfwd.dll"
MODEL = "nvngx_dlssnr.dll"
FILES = (ADDON, FORWARDER)
# The one model build the add-on's author found stable; others can crash the game minutes in.
TESTED_SHA256 = "e16bcf15e16e13f527491cdf7845b2fe6521a738d8f7c9c721866a8496e1fc8e"
TESTED_SIZE = 165_840_496
ENV = {"PROTON_ENABLE_NVAPI": "1", "PROTON_FORCE_NVAPI": "1"}
NVIDIA = "0x10de"

# GameInstall.neural_model
MODEL_TESTED = "tested"     # ShaderDeck placed the tested build
MODEL_OTHER = "other"       # ShaderDeck placed a different build (the user chose it anyway)
MODEL_GAME = "game"         # the game's own copy, left alone


def url(name: str) -> str:
    return f"https://github.com/{REPO}/releases/latest/download/{name}"


RELEASE_URL = url(ADDON)  # GameInstall.neural_url: versioned through its redirect


def model_kind(path: Path) -> str:
    """MODEL_TESTED or MODEL_OTHER for a model file (the size first: hashing 165 MB takes a moment)."""
    try:
        if path.stat().st_size != TESTED_SIZE:
            return MODEL_OTHER
    except OSError:
        return MODEL_OTHER
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return MODEL_TESTED if digest.hexdigest() == TESTED_SHA256 else MODEL_OTHER


def looks_like_model(path: Path) -> bool:
    """A Windows DLL of a plausible size (the model is far larger than any proxy DLL)."""
    try:
        with path.open("rb") as source:
            if source.read(2) != b"MZ":
                return False
        return path.stat().st_size > 20 * 1024 * 1024
    except OSError:
        return False


def downloaded_model(folder: Path) -> Path | None:
    """The model in the Downloads folder (top level, name in any case), if it looks like the real file."""
    try:
        candidates = sorted(entry for entry in folder.iterdir() if entry.name.casefold() == MODEL)
    except OSError:
        return None
    return next((path for path in candidates if path.is_file() and looks_like_model(path)), None)


def blockers(nvidia: bool, bits: int | None, has_reshade: bool, reshade_proxy: str | None) -> list[str]:
    """Why it can't be installed in this game; empty when it can."""
    reasons = []
    if not nvidia:
        reasons.append("Needs an NVIDIA RTX 40 or 50 series graphics card.")
    if bits == 32:
        reasons.append("Works only in 64-bit games.")
    if not has_reshade:
        reasons.append("Install ReShade first.")
    elif (reshade_proxy or "").casefold() != "dxgi.dll":
        reasons.append("Needs ReShade installed as dxgi.dll (DirectX 12 games).")
    return reasons


def model_text(kind: str | None) -> str:
    return {
        MODEL_TESTED: "The build the add-on was tested with",
        MODEL_OTHER: "A different build from the one the add-on was tested with: it may crash the game after a while",
        MODEL_GAME: "The game's own copy, left as it is",
    }.get(kind or "", "Not chosen")
