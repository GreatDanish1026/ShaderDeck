"""Launch-option management for Steam, Heroic, Lutris and Bottles."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Iterable

from ..host import process_running, run_host, which_host
from ..models import Game
from .bottles import BottlesLaunchManager
from .base import LaunchOptionConflict, LaunchOptionError, LaunchStatus
from .heroic import HeroicLaunchManager
from .lutris import LutrisLaunchManager
from .steam import SteamLaunchOptionManager

__all__ = [
    "LaunchManager", "LaunchOptionConflict", "LaunchOptionError", "LaunchStatus",
]

# What each launcher does with edits made while it is open.
RUNNING_NOTES = {
    "steam": "Steam overwrites launch options with its own copy when it exits, so changes made while it runs are lost.",
    "heroic": "Heroic keeps game settings in memory; restart it so the game picks up the new settings.",
    "lutris": "Restart Lutris if it is open so the game picks up the new settings.",
    "bottles": "Restart Bottles if it is open so the game picks up the new settings.",
}


class LaunchManager:
    def __init__(self, data_dir: Path):
        self.backends = {
            "steam": SteamLaunchOptionManager(data_dir / "launch-options.json"),
            "heroic": HeroicLaunchManager(data_dir / "heroic-launch-options.json"),
            "lutris": LutrisLaunchManager(data_dir / "lutris-launch-options.json"),
            "bottles": BottlesLaunchManager(data_dir / "bottles-launch-options.json"),
        }

    def backend(self, game: Game):
        backend = self.backends.get(game.store.casefold())
        return backend if backend and backend.supports(game) else None

    def display_name(self, game: Game) -> str:
        backend = self.backend(game)
        return backend.display_name if backend else game.store

    def status(self, game: Game) -> LaunchStatus:
        backend = self.backend(game)
        return backend.status(game) if backend else LaunchStatus("unsupported")

    def apply(self, game: Game, proxy: str, arguments: Iterable[str] = (), hdr: bool = True,
              env: dict[str, str] | None = None):
        """env: extra environment variables, such as PROTON_FSR4_UPGRADE=1 (upscalers.py)."""
        backend = self.backend(game)
        if not backend:
            raise LaunchOptionError(f"{game.store} launch options cannot be managed automatically.")
        return backend.apply(game, proxy, tuple(arguments), hdr, dict(env or {}))

    def remove(self, game: Game) -> None:
        backend = self.backend(game)
        if backend:
            backend.remove(game)

    def launcher_running(self, game: Game) -> bool:
        backend = self.backend(game)
        return bool(backend and process_running(backend.process_names))

    def running_note(self, game: Game) -> str:
        return RUNNING_NOTES.get(game.store.casefold(), "")

    @staticmethod
    def can_close(game: Game) -> bool:
        return game.store.casefold() == "steam"

    def close_launcher(self, game: Game, timeout: float = 30) -> bool:
        """Ask Steam to exit cleanly so it saves (and then stops rewriting) its config."""
        if game.store.casefold() != "steam":
            return False
        commands = []
        if which_host("steam"):
            commands.append(["steam", "-shutdown"])
        commands.append(["flatpak", "run", "com.valvesoftware.Steam", "-shutdown"])
        for command in commands:
            try:
                run_host(command, timeout=15)
            except (OSError, subprocess.SubprocessError):
                continue
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if not process_running(("steam",)):
                    # Give Steam a moment to finish flushing localconfig.vdf.
                    time.sleep(1.5)
                    return True
                time.sleep(0.5)
        return not process_running(("steam",))
