"""Shared launch-option types and a reusable engine for structured configs.

Heroic stores per-game settings as JSON and Lutris as YAML. Both can be edited
as nested dictionaries, so they share :class:`DocumentLaunchManager`, which
records the exact original value of every field it touches and restores those
values on removal. Steam's VDF text format has its own manager in ``steam.py``.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..models import Game


class LaunchOptionError(RuntimeError):
    pass


class LaunchOptionConflict(LaunchOptionError):
    pass


# States reported to the UI:
#   unsupported     – the store has no automatic launch-option support
#   unavailable     – the launcher's configuration could not be read
#   not-configured  – ShaderDeck has not changed this game
#   configured      – the launcher still holds exactly what ShaderDeck applied
#   reverted        – the launcher restored the original value (Steam does this
#                     when it was running during an edit); safe to re-apply
#   changed         – someone else edited the managed values; hands off
STATES = ("unsupported", "unavailable", "not-configured", "configured", "reverted", "changed")


@dataclass(frozen=True, slots=True)
class LaunchStatus:
    state: str
    current: str | None = None
    record: Any = None
    detail: str | None = None


MISSING = {"__shaderdeck_missing__": True}
HDR_ENV = {"PROTON_ENABLE_WAYLAND": "1", "PROTON_ENABLE_HDR": "1"}


def wanted_env(hdr: bool, env: dict[str, str] | None) -> dict[str, str]:
    """Every environment variable launch options set: HDR's (when on) and any extras."""
    return {**(HDR_ENV if hdr else {}), **(env or {})}


def env_conflict(launcher: str, name: str, current: object) -> LaunchOptionConflict:
    return LaunchOptionConflict(
        f"This game already sets {name}={current} in {launcher}. ShaderDeck left that setting untouched."
    )


def proxy_override(proxy: str) -> tuple[str, str]:
    """Return the Wine DLL override name and mode for a proxy DLL (the first, if several)."""
    return override_stems(proxy)[0], "n,b"


def override_stems(proxy: str) -> list[str]:
    """DLL stems from a proxy string, which may list several DLLs: "dxgi.dll,dinput8.dll".

    Every DLL a mod puts beside the game (ReShade's proxy, REFramework's dinput8…) needs
    Wine to prefer the native file, or Proton loads its builtin and ignores the mod.
    """
    stems: list[str] = []
    for name in proxy.split(","):
        stem = Path(name.strip()).stem
        if stem and stem.casefold() not in (item.casefold() for item in stems):
            stems.append(stem)
    return stems or ["dxgi"]


def wine_overrides(proxy: str) -> str:
    """The WINEDLLOVERRIDES value: "dxgi,dinput8=n,b"."""
    return ",".join(override_stems(proxy)) + "=n,b"


def atomic_write(path: Path, text: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass


@dataclass(frozen=True, slots=True)
class DocumentRecord:
    game_id: str
    config_path: str
    proxy: str
    arguments: tuple[str, ...]
    hdr: bool
    original: dict[str, Any]
    applied: dict[str, Any]
    version: int = 2
    # Extra environment variables asked for besides HDR's (PROTON_FSR4_UPGRADE…).
    env: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "DocumentRecord":
        value = dict(value)
        value["arguments"] = tuple(value.get("arguments", ()))
        return cls(**value)


def _has_content(value: Any) -> bool:
    """A container holding something other than empty containers ({"env": {}} is empty)."""
    if value == MISSING:
        return False
    if isinstance(value, dict):
        return any(_has_content(child) for child in value.values())
    return True


def _join(path: tuple[str, ...]) -> str:
    return json.dumps(list(path))


def _split(key: str) -> tuple[str, ...]:
    return tuple(json.loads(key))


class DocumentLaunchManager:
    """Apply and restore launch settings in a nested-dictionary config file."""

    store = ""
    display_name = ""
    process_names: tuple[str, ...] = ()

    def __init__(self, state_path: Path):
        self.state_path = state_path

    # -- Format hooks -----------------------------------------------------
    def config_path(self, game: Game) -> Path | None:
        return game.config_path

    def load(self, path: Path) -> dict[str, Any]:
        raise NotImplementedError

    def dump(self, document: dict[str, Any]) -> str:
        raise NotImplementedError

    def validate(self, document: dict[str, Any], game: Game) -> None:
        """Raise LaunchOptionError when the document cannot be managed safely."""

    def real_path(self, path: tuple[str, ...]) -> bool:
        """False for virtual paths whose parents are not real dictionaries."""
        return True

    def get(self, document: dict[str, Any], path: tuple[str, ...]) -> Any:
        current: Any = document
        for key in path:
            if not isinstance(current, dict) or key not in current:
                return MISSING
            current = current[key]
        return current

    def set(self, document: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
        current = document
        for key in path[:-1]:
            child = current.get(key)
            if not isinstance(child, dict):
                child = {}
                current[key] = child
            current = child
        if value == MISSING:
            current.pop(path[-1], None)
        else:
            current[path[-1]] = value

    def desired(
        self, document: dict[str, Any], game: Game, proxy: str,
        arguments: tuple[str, ...], hdr: bool, env: dict[str, str],
    ) -> dict[tuple[str, ...], Any]:
        """env: every variable to set (HDR's included when hdr is on), see wanted_env."""
        raise NotImplementedError

    def summary(self, document: dict[str, Any], game: Game) -> str | None:
        return None

    # -- Records ------------------------------------------------------------
    def _records(self) -> dict[str, DocumentRecord]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            return {key: DocumentRecord.from_dict(value) for key, value in raw.get("games", {}).items()}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self, records: dict[str, DocumentRecord]) -> None:
        payload = {"version": 1, "games": {key: asdict(value) for key, value in records.items()}}
        atomic_write(self.state_path, json.dumps(payload, indent=2))

    def record(self, game: Game) -> DocumentRecord | None:
        return self._records().get(game.id)

    # -- Public API -----------------------------------------------------------
    def supports(self, game: Game) -> bool:
        return game.store.casefold() == self.store

    def _document(self, game: Game, record: DocumentRecord | None) -> tuple[Path, dict[str, Any]]:
        path = Path(record.config_path) if record else self.config_path(game)
        if not path or not path.is_file():
            raise LaunchOptionError(
                f"{self.display_name} has no saved settings for this game yet. "
                f"Open the game's settings in {self.display_name} once, then refresh."
            )
        document = self.load(path)
        self.validate(document, game)
        return path, document

    @staticmethod
    def _is_container(key: str, paths: Iterable[tuple[str, ...]]) -> bool:
        prefix = _split(key)
        return any(len(path) > len(prefix) and path[: len(prefix)] == prefix for path in paths)

    def _leaf_originals(self, record: DocumentRecord) -> dict[str, Any]:
        leaves = [_split(key) for key in record.applied]
        return {key: value for key, value in record.original.items() if not self._is_container(key, leaves)}

    def _restore(self, document: dict[str, Any], record: DocumentRecord) -> None:
        """Put back original values, deepest first, dropping containers left empty."""
        for key in sorted(record.original, key=lambda item: len(_split(item)), reverse=True):
            path, value = _split(key), record.original[key]
            current = self.get(document, path)
            if value == MISSING and isinstance(current, dict) and _has_content(current):
                continue  # Something else now lives in a container we created.
            self.set(document, path, value)

    def _matches(self, document: dict[str, Any], values: dict[str, Any]) -> bool:
        return all(self.get(document, _split(key)) == value for key, value in values.items())

    def status(self, game: Game) -> LaunchStatus:
        if not self.supports(game):
            return LaunchStatus("unsupported")
        record = self.record(game)
        try:
            _path, document = self._document(game, record)
        except (OSError, ValueError, LaunchOptionError) as error:
            return LaunchStatus("unavailable", record=record, detail=str(error))
        current = self.summary(document, game)
        if not record:
            return LaunchStatus("not-configured", current)
        if self._matches(document, record.applied):
            return LaunchStatus("configured", current, record)
        if self._matches(document, self._leaf_originals(record)):
            return LaunchStatus("reverted", current, record)
        return LaunchStatus("changed", current, record)

    def apply(
        self, game: Game, proxy: str, arguments: Iterable[str] = (), hdr: bool = True,
        env: dict[str, str] | None = None,
    ) -> DocumentRecord:
        records = self._records()
        previous = records.get(game.id)
        path, document = self._document(game, previous)
        if previous and not (
            self._matches(document, previous.applied)
            or self._matches(document, self._leaf_originals(previous))
        ):
            raise LaunchOptionConflict(
                f"{self.display_name} settings changed outside ShaderDeck. They were left untouched; "
                "reconcile the change manually first."
            )
        # Restore the pristine document before computing new values so the
        # recorded originals never include ShaderDeck's own earlier edits.
        if previous:
            self._restore(document, previous)
        arguments = tuple(arguments)
        env = dict(env or {})
        wanted = self.desired(document, game, proxy, arguments, hdr, wanted_env(hdr, env))
        original: dict[str, Any] = dict(previous.original) if previous else {}
        for path_key in wanted:
            original.setdefault(_join(path_key), self.get(document, path_key))
            # Remember containers ShaderDeck creates so removal can tidy them.
            for depth in range(1, len(path_key) if self.real_path(path_key) else 1):
                if self.get(document, path_key[:depth]) == MISSING:
                    original.setdefault(_join(path_key[:depth]), MISSING)
                    break
        for path_key, value in wanted.items():
            self.set(document, path_key, value)
        applied = {_join(path_key): self.get(document, path_key) for path_key in wanted}
        # Fields managed previously but no longer wanted go back to their originals.
        for key in list(original):
            if _split(key) not in wanted and not self._is_container(key, wanted):
                self.set(document, _split(key), original.pop(key))
        backup = path.with_name(path.name + ".shaderdeck-backup")
        if not backup.exists():
            shutil.copy2(path, backup)
        atomic_write(path, self.dump(document))
        record = DocumentRecord(game.id, str(path), proxy, arguments, hdr, original, applied, env=env)
        records[game.id] = record
        self._save(records)
        return record

    def remove(self, game: Game) -> None:
        records = self._records()
        record = records.get(game.id)
        if not record:
            return
        path = Path(record.config_path)
        if path.is_file():
            document = self.load(path)
            if self._matches(document, record.applied):
                self._restore(document, record)
                atomic_write(path, self.dump(document))
            elif not self._matches(document, self._leaf_originals(record)):
                raise LaunchOptionConflict(
                    f"{self.display_name} settings changed outside ShaderDeck. "
                    "They were left untouched to protect your custom configuration."
                )
        del records[game.id]
        self._save(records)


def append_arguments(existing: str, arguments: Iterable[str]) -> str:
    words = existing.split()
    for argument in arguments:
        if argument.casefold() not in (word.casefold() for word in words):
            words.append(argument)
    return " ".join(words)

