"""Undo the last Update All for a game.

Before Update All changes a game, its managed files and record are exported with the backup format
(backups.py) to `<data>/rollback/<game>.zip`. Once the updates finish, `seal` notes which components
changed and a fingerprint of the record. Undo is offered only while the record still matches that
fingerprint, so it never throws away changes made after the update. Undo removes the files the
update added to those components, then restores the snapshot.

This also covers RHI's "pulled release" rollback: when an update turns out bad (or its release is
withdrawn upstream), the previous files come back from the snapshot, not from the internet.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from .backups import BackupService
from .installer import Installer
from .models import Game, GameInstall


@dataclass(frozen=True, slots=True)
class Rollback:
    when: float
    components: tuple[str, ...]   # component ids, e.g. ("reshade", "shaders:sweetfx")
    labels: tuple[str, ...]       # what changed, for the UI ("ReShade", "RenoDX")


def fingerprint(install: GameInstall | None) -> str:
    data = json.dumps(install.to_dict() if install else None, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


class RollbackService:
    def __init__(self, folder: Path, installer: Installer, backups: BackupService):
        self.folder = folder
        self.installer = installer
        self.backups = backups

    def _paths(self, game_id: str) -> tuple[Path, Path]:
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", game_id)[:120] + "-" + hashlib.sha1(game_id.encode()).hexdigest()[:8]
        return self.folder / f"{stem}.zip", self.folder / f"{stem}.json"

    def snapshot(self, game: Game) -> bool:
        """Keep the game's current mod files; False when there's nothing to keep (or it can't be exported)."""
        archive, meta = self._paths(game.id)
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".partial")
        try:
            self.backups.export(game, partial)
        except Exception:  # noqa: BLE001 - an update without an undo point is still an update
            partial.unlink(missing_ok=True)
            # The previous update's snapshot must not be sealed as this one's: undo would then also roll back
            # that earlier update.
            self.discard(game.id)
            return False
        partial.replace(archive)
        meta.unlink(missing_ok=True)  # not sealed yet: no undo until the update finishes
        return True

    def seal(self, game: Game, components: list[str], labels: list[str]) -> None:
        """Record what the update changed; with nothing changed, the snapshot is dropped."""
        archive, meta = self._paths(game.id)
        if not components:
            self.discard(game.id)
            return
        if not archive.is_file():
            return
        meta.write_text(json.dumps({
            "when": time.time(), "components": components, "labels": labels,
            "fingerprint": fingerprint(self.installer.store.get(game.id)),
        }))

    def discard(self, game_id: str) -> None:
        for path in self._paths(game_id):
            path.unlink(missing_ok=True)

    def available(self, game_id: str) -> Rollback | None:
        archive, meta = self._paths(game_id)
        try:
            data = json.loads(meta.read_text())
        except (OSError, ValueError):
            return None
        if not archive.is_file() or not isinstance(data, dict):
            return None
        if data.get("fingerprint") != fingerprint(self.installer.store.get(game_id)):
            return None  # changed since the update: undoing would lose that change
        try:
            return Rollback(float(data["when"]), tuple(map(str, data["components"])), tuple(map(str, data["labels"])))
        except (KeyError, TypeError, ValueError):
            return None

    def undo(self, game: Game) -> None:
        rollback = self.available(game.id)
        if not rollback:
            raise RuntimeError("There's no update to undo for this game")
        archive, _meta = self._paths(game.id)
        snapshot_paths = self._snapshot_paths(game, archive)
        # Restore first: it checks every file (manifest, checksums, roots) before writing any, so a damaged
        # snapshot or a moved prefix fails here with the game untouched.
        self.backups.restore(game, archive, keep_settings=True)
        install = self.installer.store.get(game.id)
        if install:
            # Files the update added (a newer pack revision with new effects, a renamed add-on file) aren't in
            # the snapshot; restore alone leaves them. Edited files are kept, as everywhere else.
            for component in rollback.components:
                self.installer._remove_stale_component_files(install, component, snapshot_paths)
            self.installer.store.save(install)
        self.discard(game.id)

    def _snapshot_paths(self, game: Game, archive: Path) -> set[Path]:
        import zipfile

        roots = {"game": game.install_dir.resolve()}
        if game.prefix:
            roots["prefix"] = game.prefix.resolve()
        with zipfile.ZipFile(archive) as contents:
            manifest = self.backups._manifest(contents)
        return {(roots[item["root"]] / item["path"]).resolve() for item in manifest["files"]
                if item.get("root") in roots}
