"""Lutris per-game YAML configuration (games/<configpath>.yml)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..models import Game
from .base import (
    MISSING, DocumentLaunchManager, LaunchOptionConflict, LaunchOptionError,
    append_arguments, override_stems, wine_overrides,
)

try:  # PyYAML ships with Lutris itself and on most gaming distributions.
    import yaml
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None  # type: ignore[assignment]


class LutrisLaunchManager(DocumentLaunchManager):
    store = "lutris"
    display_name = "Lutris"
    process_names = ("lutris",)

    def load(self, path: Path) -> dict[str, Any]:
        if yaml is None:
            raise LaunchOptionError("PyYAML is required to edit Lutris game settings")
        value = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(value, dict):
            raise LaunchOptionError("The Lutris game configuration is not a YAML mapping")
        return value

    def dump(self, document: dict[str, Any]) -> str:
        # Lutris writes its own files with safe_dump and default flow style.
        return yaml.safe_dump(document, default_flow_style=False, allow_unicode=True)  # type: ignore[union-attr]

    def desired(
        self, document: dict[str, Any], game: Game, proxy: str,
        arguments: tuple[str, ...], hdr: bool,
    ) -> dict[tuple[str, ...], Any]:
        stems, mode = override_stems(proxy), "n,b"
        for stem in stems:
            existing = self.get(document, ("wine", "overrides", stem))
            if existing != MISSING and existing not in (mode, "native,builtin"):
                raise LaunchOptionConflict(
                    f"Lutris already overrides {stem} as '{existing}'. ShaderDeck left that DLL override untouched."
                )
        env = self.get(document, ("system", "env"))
        if isinstance(env, dict) and env.get("WINEDLLOVERRIDES"):
            raise LaunchOptionConflict(
                "This game already sets WINEDLLOVERRIDES in Lutris. Manage it manually so ShaderDeck does not overwrite a custom DLL configuration."
            )
        wanted: dict[tuple[str, ...], Any] = {("wine", "overrides", stem): mode for stem in stems}
        if hdr:
            for name in ("PROTON_ENABLE_WAYLAND", "PROTON_ENABLE_HDR"):
                current = self.get(document, ("system", "env", name))
                if current != MISSING and str(current) != "1":
                    raise LaunchOptionConflict(
                        f"This game already sets {name}={current} in Lutris. ShaderDeck left that custom HDR setting untouched."
                    )
                wanted[("system", "env", name)] = "1"
        if arguments:
            current = self.get(document, ("game", "args"))
            wanted[("game", "args")] = append_arguments(
                current if isinstance(current, str) else "", arguments,
            )
        return wanted

    def summary(self, document: dict[str, Any], game: Game) -> str | None:
        parts = []
        overrides = self.get(document, ("wine", "overrides"))
        if overrides != MISSING and isinstance(overrides, dict) and overrides:
            parts.append("Overrides " + ", ".join(f"{key}={value}" for key, value in overrides.items()))
        env = self.get(document, ("system", "env"))
        if env != MISSING and isinstance(env, dict) and env:
            parts.append(" ".join(f"{key}={value}" for key, value in env.items()))
        return " · ".join(parts) or None


def lutris_data_roots(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    return [
        home / ".local/share/lutris",
        home / ".var/app/net.lutris.Lutris/data/lutris",
    ]


def lutris_config_path(data_root: Path, configpath: str | None) -> Path | None:
    if not configpath:
        return None
    for folder in (data_root / "games", Path.home() / ".config/lutris/games"):
        candidate = folder / f"{configpath}.yml"
        if candidate.is_file():
            return candidate
    return data_root / "games" / f"{configpath}.yml"
