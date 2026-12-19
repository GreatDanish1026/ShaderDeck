"""Frame limiters that run as ReShade add-ons: ReLimiter and Display Commander.

Both ship fixed asset names on GitHub releases, so downloads use plain release links
(not the rate-limited API). Only one limiter can be installed in a game, as in RHI.
"""
from __future__ import annotations

import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import net

NVIDIA_VENDOR = "0x10de"
# ReLimiter 4 targets NVIDIA (Reflex, PC Latency); RHI keeps other GPUs on the final v3 release.
RELIMITER_V3_TAG = "v3.3.5"


@dataclass(frozen=True, slots=True)
class Limiter:
    id: str            # stored in GameInstall.limiter_id
    name: str
    repo: str          # GitHub owner/name
    stem: str          # file name without .addon32/.addon64
    tag: str | None    # a fixed release tag, or None for the latest release
    rules_key: str     # RHI installWarnings key
    summary: str

    def filename(self, bits: int) -> str:
        return f"{self.stem}.addon{32 if bits == 32 else 64}"

    def url(self, bits: int) -> str:
        if self.tag:
            return f"https://github.com/{self.repo}/releases/download/{self.tag}/{self.filename(bits)}"
        return f"https://github.com/{self.repo}/releases/latest/download/{self.filename(bits)}"

    @property
    def page_url(self) -> str:
        return f"https://github.com/{self.repo}"


RELIMITER = Limiter(
    "relimiter", "ReLimiter", "RankFTW/ReLimiter", "relimiter", None, "relimiter",
    "Frame pacing and FPS limiting for VRR displays, with an on-screen display",
)
RELIMITER_V3 = Limiter(
    "relimiter", "ReLimiter", "RankFTW/ReLimiter", "relimiter", RELIMITER_V3_TAG, "relimiter",
    "FPS limiting with an on-screen display. Version 3, the last release for AMD and Intel GPUs",
)
DISPLAY_COMMANDER = Limiter(
    "display-commander", "Display Commander", "pmnoxx/display-commander", "zzz_display_commander",
    "latest", "dc",
    "FPS limiting plus window, display and audio controls in the ReShade overlay",
)
LIMITER_IDS = (RELIMITER.id, DISPLAY_COMMANDER.id)


def limiter_for(limiter_id: str, nvidia: bool) -> Limiter:
    if limiter_id == RELIMITER.id:
        return RELIMITER if nvidia else RELIMITER_V3
    if limiter_id == DISPLAY_COMMANDER.id:
        return DISPLAY_COMMANDER
    raise ValueError(f"Unknown frame limiter: {limiter_id}")


def limiter_choices(nvidia: bool) -> list[Limiter]:
    return [limiter_for(limiter_id, nvidia) for limiter_id in LIMITER_IDS]


def has_nvidia_gpu(drm: Path = Path("/sys/class/drm")) -> bool:
    """True when any DRM card is an NVIDIA GPU (PCI vendor 0x10de)."""
    try:
        cards = [path for path in drm.iterdir() if re.fullmatch(r"card\d+", path.name)]
    except OSError:
        return False
    for card in cards:
        try:
            if (card / "device" / "vendor").read_text().strip().casefold() == NVIDIA_VENDOR:
                return True
        except OSError:
            continue
    return False


def release_tag(limiter: Limiter, timeout: float = 15) -> str | None:
    """The release a download resolves to, from the /releases/latest redirect (no API call)."""
    if limiter.tag:
        return None if limiter.tag == "latest" else limiter.tag
    request = urllib.request.Request(
        f"https://github.com/{limiter.repo}/releases/latest", headers={"User-Agent": net.USER_AGENT},
        method="HEAD",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return tag_from_url(response.geturl())


def tag_from_url(url: str) -> str | None:
    match = re.search(r"/releases/tag/([^/?#]+)", urllib.parse.urlsplit(url).path)
    return urllib.parse.unquote(match.group(1)) if match else None


def is_pe_file(path: Path) -> bool:
    """Add-ons are DLLs: reject HTML error pages and truncated downloads."""
    try:
        with path.open("rb") as handle:
            return handle.read(2) == b"MZ"
    except OSError:
        return False
