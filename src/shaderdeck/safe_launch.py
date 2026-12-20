from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event

from urllib.parse import quote

from .host import host_command, process_running
from .launchers.bottles import bottles_cli
from .installer import InstallStore
from .models import Game


class SafeLaunchError(RuntimeError):
    pass


LOAD_THROUGH_SUFFIXES = (".dll", ".asi", ".addon", ".addon32", ".addon64")


@dataclass(slots=True)
class SafeFile:
    path: str
    disabled: str
    original_backup: str | None = None


@dataclass(slots=True)
class SafeSession:
    game_id: str
    game_name: str
    executable: str
    files: list[SafeFile]

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "SafeSession":
        return cls(
            game_id=str(value["game_id"]),
            game_name=str(value["game_name"]),
            executable=str(value["executable"]),
            files=[SafeFile(**item) for item in value.get("files", [])],  # type: ignore[arg-type]
        )


def launch_uri(game: Game) -> str | None:
    """Return a launcher URI only where ShaderDeck has an unambiguous identity."""
    if not game.app_id:
        return None
    store = game.store.casefold()
    if store == "steam":
        return f"steam://rungameid/{game.app_id}"
    if store == "lutris":
        return f"lutris:rungameid/{game.app_id}"
    if store == "heroic" and game.runner:
        return f"heroic://launch?appName={quote(game.app_id)}&runner={quote(game.runner)}"
    return None


def launch_command(game: Game) -> list[str] | None:
    """A host command that starts the game, for launchers without a URI scheme (Bottles)."""
    command = bottles_cli(game)
    return host_command(command) if command else None


def can_launch(game: Game) -> bool:
    return bool(launch_uri(game) or launch_command(game))


def game_process_running(executable: Path, proc_root: Path = Path("/proc")) -> bool:
    """Find a Wine/Proton process by the selected Windows executable name."""
    return process_running((executable.name,), proc_root, any_argument=True)


class SafeModeManager:
    def __init__(self, state_path: Path, store: InstallStore):
        self.state_path = state_path
        self.store = store

    def active(self) -> SafeSession | None:
        try:
            return SafeSession.from_dict(json.loads(self.state_path.read_text()))
        except (OSError, ValueError, TypeError, KeyError):
            return None

    @staticmethod
    def _checksum(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def enter(self, game: Game) -> SafeSession:
        if self.active():
            raise SafeLaunchError("Another game is already in safe mode. Restore its mods first.")
        if not game.executable:
            raise SafeLaunchError("Choose a game executable before using safe launch.")
        install = self.store.get(game.id)
        if not install:
            raise SafeLaunchError("This game has no ShaderDeck-managed mods to disable.")

        records: list[SafeFile] = []
        for item in install.files:
            path = Path(item.path)
            if not path.name.casefold().endswith(LOAD_THROUGH_SUFFIXES):
                continue
            disabled = path.with_name(path.name + ".shaderdeck-safemode")
            if not path.is_file():
                raise SafeLaunchError(f"{path.name} is missing. Repair the installation before safe launch.")
            if self._checksum(path) != item.sha256:
                raise SafeLaunchError(f"{path.name} was modified. Verify or repair it before safe launch.")
            if disabled.exists():
                raise SafeLaunchError(f"A safe-mode copy of {path.name} already exists.")
            # Only revive an original game file. A layered backup belonging to a
            # previous ShaderDeck component is another mod and must remain disabled.
            backup = Path(item.backup) if item.backup and not item.previous_component else None
            if backup is not None and not backup.is_file():
                raise SafeLaunchError(f"The original backup for {path.name} is missing.")
            records.append(SafeFile(str(path), str(disabled), str(backup) if backup else None))

        if not records:
            raise SafeLaunchError("No managed ReShade, RenoDX, or Luma binaries were found to disable.")

        session = SafeSession(game.id, game.name, str(game.executable), records)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(session), indent=2))
        temporary.replace(self.state_path)
        try:
            for record in records:
                path = Path(record.path)
                os.replace(path, record.disabled)
                if record.original_backup:
                    os.replace(record.original_backup, path)
        except Exception as error:
            try:
                self.restore()
            except Exception:
                pass
            raise SafeLaunchError(f"Could not prepare safe mode: {error}") from error
        return session

    def restore(self) -> SafeSession | None:
        session = self.active()
        if not session:
            return None
        errors: list[str] = []
        for record in reversed(session.files):
            path = Path(record.path)
            disabled = Path(record.disabled)
            try:
                if disabled.exists():
                    if record.original_backup and path.exists():
                        os.replace(path, record.original_backup)
                    os.replace(disabled, path)
            except OSError as error:
                errors.append(f"{path.name}: {error}")
        if errors:
            raise SafeLaunchError("Could not restore all mods: " + "; ".join(errors))
        self.state_path.unlink(missing_ok=True)
        return session

    def wait_for_game(
        self, executable: Path, stop: Event, start_timeout: float = 300, poll_interval: float = 2,
    ) -> bool:
        deadline = time.monotonic() + start_timeout
        while not stop.is_set() and time.monotonic() < deadline:
            if game_process_running(executable):
                break
            stop.wait(poll_interval)
        else:
            return False
        while not stop.is_set() and game_process_running(executable):
            stop.wait(poll_interval)
        return not stop.is_set()
