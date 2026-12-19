"""Heroic Games Launcher per-game settings (GamesConfig/<appName>.json)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..models import Game
from .base import (
    MISSING, DocumentLaunchManager, LaunchOptionConflict, LaunchOptionError,
    append_arguments, proxy_override,
)

# Heroic spells this key without the second "n"; it must match exactly.
ENV_KEY = "enviromentOptions"
_ENV = "__env__"


class HeroicLaunchManager(DocumentLaunchManager):
    store = "heroic"
    display_name = "Heroic"
    process_names = ("heroic",)

    def load(self, path: Path) -> dict[str, Any]:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise LaunchOptionError("Heroic's game settings file is not a JSON object")
        return value

    def dump(self, document: dict[str, Any]) -> str:
        return json.dumps(document, indent=2) + "\n"

    def validate(self, document: dict[str, Any], game: Game) -> None:
        settings = document.get(game.app_id or "")
        if not isinstance(settings, dict) or not settings:
            raise LaunchOptionError(
                "Heroic has no saved settings for this game yet. Open the game's settings in Heroic once, then refresh."
            )

    # Environment variables live in a list of {"key", "value"} objects. Map
    # (_ENV, NAME) paths onto that list so the generic engine can manage them.
    def _env_list(self, document: dict[str, Any], game: Game) -> list[dict[str, Any]]:
        settings = document[game.app_id or ""]
        values = settings.get(ENV_KEY)
        if not isinstance(values, list):
            values = []
            settings[ENV_KEY] = values
        return values

    def real_path(self, path: tuple[str, ...]) -> bool:
        return path[0] != _ENV

    def get(self, document: dict[str, Any], path: tuple[str, ...]) -> Any:
        if path[0] == _ENV:
            app, name = path[1], path[2]
            values = document.get(app, {}).get(ENV_KEY) or []
            for item in values:
                if isinstance(item, dict) and item.get("key") == name:
                    return item.get("value")
            return MISSING
        return super().get(document, path)

    def set(self, document: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
        if path[0] != _ENV:
            super().set(document, path, value)
            return
        app, name = path[1], path[2]
        settings = document.setdefault(app, {})
        values = settings.get(ENV_KEY)
        if not isinstance(values, list):
            values = []
            settings[ENV_KEY] = values
        values[:] = [item for item in values if not (isinstance(item, dict) and item.get("key") == name)]
        if value != MISSING:
            values.append({"key": name, "value": value})

    def desired(
        self, document: dict[str, Any], game: Game, proxy: str,
        arguments: tuple[str, ...], hdr: bool,
    ) -> dict[tuple[str, ...], Any]:
        app = game.app_id or ""
        stem, mode = proxy_override(proxy)
        existing = self.get(document, (_ENV, app, "WINEDLLOVERRIDES"))
        if existing != MISSING and existing:
            raise LaunchOptionConflict(
                "This game already sets WINEDLLOVERRIDES in Heroic. Manage it manually so ShaderDeck does not overwrite a custom DLL configuration."
            )
        wanted: dict[tuple[str, ...], Any] = {(_ENV, app, "WINEDLLOVERRIDES"): f"{stem}={mode}"}
        if hdr:
            # Set Proton's variables explicitly, as for Steam and Lutris, and
            # turn on Heroic's own switches, which also cover plain Wine runners.
            for name in ("PROTON_ENABLE_WAYLAND", "PROTON_ENABLE_HDR"):
                current = self.get(document, (_ENV, app, name))
                if current != MISSING and str(current) != "1":
                    raise LaunchOptionConflict(
                        f"This game already sets {name}={current} in Heroic. ShaderDeck left that custom HDR setting untouched."
                    )
                wanted[(_ENV, app, name)] = "1"
            wanted[(app, "enableWineWayland")] = True
            wanted[(app, "enableHDR")] = True
        if arguments:
            current = self.get(document, (app, "launcherArgs"))
            wanted[(app, "launcherArgs")] = append_arguments(
                current if isinstance(current, str) else "", arguments,
            )
        return wanted

    def summary(self, document: dict[str, Any], game: Game) -> str | None:
        app = game.app_id or ""
        parts = []
        for name in ("PROTON_ENABLE_WAYLAND", "PROTON_ENABLE_HDR", "WINEDLLOVERRIDES"):
            value = self.get(document, (_ENV, app, name))
            if value != MISSING:
                parts.append(f"{name}={value}")
        settings = document.get(app, {})
        if settings.get("enableWineWayland"):
            parts.append("Wayland")
        if settings.get("enableHDR"):
            parts.append("HDR")
        if settings.get("launcherArgs"):
            parts.append(str(settings["launcherArgs"]))
        return " · ".join(parts) or None


def heroic_config_roots(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    return [
        home / ".config/heroic",
        home / ".var/app/com.heroicgameslauncher.hgl/config/heroic",
    ]
