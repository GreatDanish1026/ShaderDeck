"""Bottles per-bottle configuration (<bottle>/bottle.yml).

Bottles keeps DLL overrides and environment variables per bottle, not per program, so a setting
applied for one game also reaches every other program in the same bottle. Program arguments are
per program (``External_Programs.<id>.arguments``). Bottles applies ``DLL_Overrides`` itself as
WINEDLLOVERRIDES when it starts a program, so ShaderDeck never sets that variable directly.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from ..models import Game
from .base import (
    MISSING, DocumentLaunchManager, LaunchOptionConflict, LaunchOptionError,
    _split, append_arguments, env_conflict, override_stems,
)

try:  # PyYAML ships with Bottles itself and on most gaming distributions.
    import yaml
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None  # type: ignore[assignment]

NATIVE_FIRST = ("n,b", "native,builtin")


class BottlesLaunchManager(DocumentLaunchManager):
    store = "bottles"
    display_name = "Bottles"
    process_names = ("bottles",)

    def load(self, path: Path) -> dict[str, Any]:
        if yaml is None:
            raise LaunchOptionError("PyYAML is required to edit Bottles settings")
        value = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(value, dict):
            raise LaunchOptionError("The bottle's configuration is not a YAML mapping")
        return value

    def dump(self, document: dict[str, Any]) -> str:
        # Bottles writes its configuration in insertion order; keep it that way.
        return yaml.safe_dump(  # type: ignore[union-attr]
            document, default_flow_style=False, allow_unicode=True, sort_keys=False,
        )

    def validate(self, document: dict[str, Any], game: Game) -> None:
        programs = document.get("External_Programs")
        if not isinstance(programs, dict) or not isinstance(programs.get(game.app_id or ""), dict):
            raise LaunchOptionError(
                "This program is no longer in its bottle. Refresh the library to pick up changes made in Bottles."
            )

    def desired(
        self, document: dict[str, Any], game: Game, proxy: str,
        arguments: tuple[str, ...], hdr: bool, env: dict[str, str],
    ) -> dict[tuple[str, ...], Any]:
        existing_env = self.get(document, ("Environment_Variables",))
        if isinstance(existing_env, dict) and existing_env.get("WINEDLLOVERRIDES"):
            raise LaunchOptionConflict(
                "This bottle already sets WINEDLLOVERRIDES. Manage it manually so ShaderDeck does not overwrite a custom DLL configuration."
            )
        wanted: dict[tuple[str, ...], Any] = {}
        for stem in override_stems(proxy):
            existing = self.get(document, ("DLL_Overrides", stem))
            if existing != MISSING and existing not in NATIVE_FIRST:
                raise LaunchOptionConflict(
                    f"This bottle already overrides {stem} as '{existing}'. ShaderDeck left that DLL override untouched."
                )
            # Keep an equivalent spelling another program's setup already wrote.
            wanted[("DLL_Overrides", stem)] = existing if existing != MISSING else "n,b"
        for name, value in env.items():
            current = self.get(document, ("Environment_Variables", name))
            if current != MISSING and str(current) != value:
                raise env_conflict("this bottle", name, current)
            wanted[("Environment_Variables", name)] = value
        if arguments:
            path = ("External_Programs", game.app_id or "", "arguments")
            current = self.get(document, path)
            wanted[path] = append_arguments(current if isinstance(current, str) else "", arguments)
        return wanted

    def summary(self, document: dict[str, Any], game: Game) -> str | None:
        parts = []
        overrides = self.get(document, ("DLL_Overrides",))
        if isinstance(overrides, dict) and overrides:
            parts.append("Overrides " + ", ".join(f"{key}={value}" for key, value in overrides.items()))
        env = self.get(document, ("Environment_Variables",))
        if isinstance(env, dict) and env:
            parts.append(" ".join(f"{key}={value}" for key, value in env.items()))
        arguments = self.get(document, ("External_Programs", game.app_id or "", "arguments"))
        if isinstance(arguments, str) and arguments.strip():
            parts.append(arguments.strip())
        return " · ".join(parts) or None

    def remove(self, game: Game) -> None:
        """Leave bottle-wide values that another program's setup still needs.

        Two games in one bottle both want ``dxgi=n,b``. Removing the first must not take the
        override away from the second: the shared values stay, and the first game's originals
        pass to the games still using them, so the last one removed restores the bottle.
        """
        records = self._records()
        record = records.get(game.id)
        others = [
            key for key, other in records.items()
            if record and key != game.id and other.config_path == record.config_path
        ]
        shared = {key for other in others for key in records[other].applied if record and key in record.applied}
        if record and shared:
            def under(container: str, key: str) -> bool:
                outer, inner = _split(container), _split(key)
                return len(outer) < len(inner) and inner[: len(outer)] == outer

            containers = {key for key in record.original if any(under(key, item) for item in shared)}
            for other in others:
                current = records[other]
                original = dict(current.original)
                for key in shared & current.applied.keys():
                    # A game set up after this one recorded this one's value as its original:
                    # give it the bottle's value from before either game.
                    if original.get(key) == record.applied[key]:
                        original[key] = record.original[key]
                for key in containers:
                    if any(under(key, item) for item in current.applied):
                        original.setdefault(key, record.original[key])
                records[other] = replace(current, original=original)
            records[game.id] = replace(
                record,
                original={k: v for k, v in record.original.items() if k not in shared | containers},
                applied={k: v for k, v in record.applied.items() if k not in shared},
            )
            self._save(records)
        super().remove(game)


def bottles_data_roots(home: Path | None = None) -> list[Path]:
    """Where native and Flatpak Bottles keep their data (bottles/, library.yml)."""
    home = home or Path.home()
    return [
        home / ".local/share/bottles",
        home / ".var/app/com.usebottles.bottles/data/bottles",
    ]


def is_flatpak_bottle(config_path: Path | None) -> bool:
    return bool(config_path) and "/.var/app/com.usebottles.bottles/" in str(config_path)


def bottles_cli(game: Game) -> list[str] | None:
    """The command that starts a Bottles program: bottles-cli run -b <bottle> -p <program>."""
    if game.store.casefold() != "bottles" or not game.bottle or not game.program:
        return None
    if is_flatpak_bottle(game.config_path):
        base = ["flatpak", "run", "--command=bottles-cli", "com.usebottles.bottles"]
    else:
        base = ["bottles-cli"]
    return [*base, "run", "-b", game.bottle, "-p", game.program]


__all__ = ["BottlesLaunchManager", "bottles_cli", "bottles_data_roots", "is_flatpak_bottle"]
