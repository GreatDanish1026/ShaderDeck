"""Shared, window-wide data the library and game pages both read."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from ..limiters import has_nvidia_gpu
from ..upscalers import gpu_vendors
from ..manifest import GameManifest, bundled_manifest
from ..models import Game, LumaMod, RenoDxMod
from ..reshade_channels import NightlyBuild

CACHE_SECONDS = 15 * 60


@dataclass(slots=True)
class PendingUpdate:
    game: Game
    component: str
    available: str
    mod: RenoDxMod | LumaMod | None = None

    @property
    def label(self) -> str:
        if self.component.startswith("shaders:"):
            return "Shader pack"
        if self.component.startswith("addon:"):
            return "ReShade add-on"
        return {"reshade": "ReShade", "renodx": "RenoDX", "luma": "Luma",
                "limiter": "Frame limiter", "reframework": "REFramework", "asi": "ASI Loader", "optiscaler": "OptiScaler",
                "neural": "Neural rendering"}.get(self.component, self.component)


@dataclass
class AppState:
    games: list[Game] = field(default_factory=list)
    scanning: bool = True
    # RenoDX mods as the wiki lists them, and merged with the RHI database (what views use).
    raw_mods: list[RenoDxMod] = field(default_factory=list)
    mods: list[RenoDxMod] = field(default_factory=list)
    luma_mods: list[LumaMod] = field(default_factory=list)
    renodx_loaded: bool = False
    luma_loaded: bool = False
    manifest: GameManifest = field(default_factory=bundled_manifest)
    latest_reshade: str | None = None
    latest_nightly: NightlyBuild | None = None
    # Remote artifact URL -> release fingerprint (ETag/Last-Modified based).
    artifact_versions: dict[str, str | None] = field(default_factory=dict)
    artifact_checked: dict[str, float] = field(default_factory=dict)
    pending_updates: list[PendingUpdate] = field(default_factory=list)
    # ReLimiter 4 is for NVIDIA GPUs; others get the final v3 release (limiters.py).
    nvidia_gpu: bool = field(default_factory=has_nvidia_gpu)
    gpu_vendors: frozenset[str] = field(default_factory=gpu_vendors)
    update_check_running: bool = False
    _listeners: list[Callable[[str], None]] = field(default_factory=list)

    @property
    def games_with_updates(self) -> set[str]:
        return {update.game.id for update in self.pending_updates}

    def listen(self, callback: Callable[[str], None]) -> None:
        self._listeners.append(callback)

    def changed(self, what: str) -> None:
        """Tell every view that part of the shared state changed."""
        for callback in list(self._listeners):
            callback(what)

    def artifact_fresh(self, url: str) -> bool:
        checked = self.artifact_checked.get(url)
        return bool(checked and time.monotonic() - checked < CACHE_SECONDS)
