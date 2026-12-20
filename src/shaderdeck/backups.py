from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .installer import InstallStore, is_config_file, sha256
from . import hdr
from .limiters import LIMITER_IDS
from .models import Game, GameInstall, ManagedFile
from .vulkan import (
    LAYER_KEYS, VULKAN_PROXY, LayerRegistration, VulkanSetupError, add_layer, prefix_for, remove_layer,
    windows_path,
)


SCHEMA_VERSION = 1
MAX_FILES = 256
MAX_UNCOMPRESSED_SIZE = 1024 * 1024 * 1024
METADATA_FIELDS = (
    "reshade_version", "reshade_channel", "reshade_release",
    "renodx_name", "renodx_url", "renodx_release", "peak_nits",
    "luma_name", "luma_url", "luma_release",
    "reframework_name", "reframework_url", "reframework_release",
    "optiscaler_dll", "optiscaler_name", "optiscaler_url", "optiscaler_release",
    "optiscaler_dlss_inputs", "optiscaler_reshade", "optiscaler_optipatcher",
    "asi_dll", "asi_name", "asi_url", "asi_release",
    "limiter_id", "limiter_name", "limiter_url", "limiter_release",
    "neural_name", "neural_url", "neural_release", "neural_model",
)


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class BackupSummary:
    game_name: str
    files: int
    components: tuple[str, ...]


def _relative_target(game: Game, target: Path) -> tuple[str, str]:
    resolved = target.resolve()
    roots = [("game", game.install_dir.resolve())]
    if game.prefix:
        roots.append(("prefix", game.prefix.resolve()))
    for name, root in roots:
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        if relative.parts:
            return name, relative.as_posix()
    raise BackupError(f"{target.name} is outside the game directory and Proton/Wine prefix")


def _safe_relative(value: object) -> Path:
    if not isinstance(value, str):
        raise BackupError("Backup manifest contains an invalid target path")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise BackupError("Backup manifest contains an unsafe target path")
    return Path(*path.parts)


class BackupService:
    def __init__(self, store: InstallStore):
        self.store = store

    def export(self, game: Game, destination: Path) -> BackupSummary:
        install = self.store.get(game.id)
        if not install or not install.files:
            raise BackupError("This game does not have any ShaderDeck-managed files to export")
        files = []
        total = 0
        for index, record in enumerate(install.files):
            source = Path(record.path)
            if not source.is_file():
                raise BackupError(f"{source.name} is missing; verify or repair the installation first")
            size = source.stat().st_size
            total += size
            if len(files) >= MAX_FILES or total > MAX_UNCOMPRESSED_SIZE:
                raise BackupError("The managed installation is too large to export safely")
            root, relative = _relative_target(game, source)
            files.append({
                "archive": f"files/{index:04d}-{source.name}",
                "root": root,
                "path": relative,
                "component": record.component,
                "sha256": sha256(source),
                "mode": source.stat().st_mode & 0o777,
            })
        metadata = {field: getattr(install, field) for field in METADATA_FIELDS}
        metadata["shader_packs"] = dict(install.shader_packs)
        metadata["addons"] = dict(install.addons)
        manifest = {
            "schema": SCHEMA_VERSION,
            "game_name": game.name,
            "metadata": metadata,
            "files": files,
        }
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.shaderdeck-tmp")
        try:
            with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", json.dumps(manifest, indent=2))
                for record, item in zip(install.files, files, strict=True):
                    archive.write(record.path, item["archive"])
            with zipfile.ZipFile(temporary) as archive:
                for item in files:
                    digest = hashlib.sha256()
                    with archive.open(item["archive"]) as payload:
                        for chunk in iter(lambda: payload.read(1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest() != item["sha256"]:
                        raise BackupError(
                            "A managed file changed during export; close the game and try again"
                        )
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return self._summary(manifest)

    def inspect(self, source: Path) -> BackupSummary:
        with zipfile.ZipFile(source) as archive:
            manifest = self._manifest(archive)
        return self._summary(manifest)

    def restore(self, game: Game, source: Path, keep_settings: bool = False) -> BackupSummary:
        """keep_settings: leave settings files (.ini, .toml) that exist as they are now (undoing an update
        must not throw away settings changed in game since)."""
        roots = {"game": game.install_dir.resolve()}
        if game.prefix:
            roots["prefix"] = game.prefix.resolve()
        with zipfile.ZipFile(source) as archive, tempfile.TemporaryDirectory(
            prefix="shaderdeck-restore-"
        ) as temporary:
            manifest = self._manifest(archive)
            staged: list[tuple[dict[str, object], Path, Path]] = []
            for index, item in enumerate(manifest["files"]):
                root_name = item["root"]
                if root_name not in roots:
                    raise BackupError(f"This backup requires an unavailable {root_name} root")
                relative = _safe_relative(item["path"])
                destination = (roots[root_name] / relative).resolve()
                try:
                    destination.relative_to(roots[root_name])
                except ValueError as error:
                    raise BackupError("Backup target escapes its allowed root") from error
                staged_file = Path(temporary) / f"{index:04d}"
                with archive.open(item["archive"]) as input_file, staged_file.open("wb") as output:
                    shutil.copyfileobj(input_file, output)
                if sha256(staged_file) != item["sha256"]:
                    raise BackupError(f"{Path(str(item['path'])).name} failed SHA-256 verification")
                staged.append((item, staged_file, destination))

            existing_install = self.store.get(game.id)
            existing = {
                Path(record.path).resolve(): record
                for record in (existing_install.files if existing_install else [])
            }
            restored_paths = {destination for _item, _stage, destination in staged}
            records = [
                record for path, record in existing.items() if path not in restored_paths
            ]
            timestamp = int(time.time())
            for item, staged_file, destination in staged:
                current = existing.get(destination)
                if keep_settings and destination.exists() and (
                        is_config_file(destination) or destination.suffix.casefold() == ".toml"):
                    records.append(ManagedFile(
                        str(destination), str(item["component"]), sha256(destination),
                        current.backup if current else None, current.previous_component if current else None,
                    ))
                    continue
                backup = Path(current.backup) if current and current.backup else None
                previous_component = current.previous_component if current else None
                if destination.exists() and (not current or sha256(destination) != current.sha256):
                    backup = destination.with_name(
                        f"{destination.name}.shaderdeck-backup-{timestamp}"
                    )
                    suffix = 2
                    while backup.exists():
                        backup = destination.with_name(
                            f"{destination.name}.shaderdeck-backup-{timestamp}-{suffix}"
                        )
                        suffix += 1
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, backup)
                destination.parent.mkdir(parents=True, exist_ok=True)
                pending = destination.with_name(f".{destination.name}.shaderdeck-restore-tmp")
                try:
                    shutil.copy2(staged_file, pending)
                    os.replace(pending, destination)
                finally:
                    pending.unlink(missing_ok=True)
                destination.chmod(int(item["mode"]))
                records.append(ManagedFile(
                    str(destination), str(item["component"]), str(item["sha256"]),
                    str(backup) if backup else None, previous_component,
                ))

        install = existing_install or GameInstall(game.id, game.name, str(game.executable or ""))
        install.game_name = game.name
        install.executable = str(game.executable or "")
        install.files = records
        for field in METADATA_FIELDS:
            # Backups from before a component existed don't name it: keep what the game has now.
            if field in manifest["metadata"]:
                value = manifest["metadata"][field]
                if field == "optiscaler_dlss_inputs" and value is None:
                    value = True
                if field == "optiscaler_optipatcher" and value is None:
                    value = False
                setattr(install, field, value)
        install.shader_packs = dict(manifest["metadata"].get("shader_packs") or {})
        if "addons" in manifest["metadata"]:  # older backups predate add-ons: keep the game's
            install.addons = dict(manifest["metadata"]["addons"] or {})
        install.reshade_template = None
        install.reshade_template_backup = None
        try:
            self._register_vulkan_layer(game, install)
        finally:
            self.store.save(install)
        return self._summary(manifest)

    @staticmethod
    def _register_vulkan_layer(game: Game, install: GameInstall) -> None:
        """A restored Vulkan setup needs its implicit-layer entry in the prefix's registry again."""
        managed = {Path(record.path) for record in install.files}
        manifest = next((path for path in managed if path.name in ("ReShade64.json", "ReShade32.json")
                         and path.with_name(VULKAN_PROXY) in managed), None)
        if not manifest:
            return
        prefix = prefix_for(game)
        if not prefix:
            raise BackupError("Files restored, but ReShade's Vulkan layer needs the game's Wine prefix. "
                              "Launch the game once, then reinstall ReShade.")
        architecture = 64 if manifest.name == "ReShade64.json" else 32
        try:
            registration = add_layer(prefix / "system.reg", LAYER_KEYS[architecture], windows_path(manifest))
        except VulkanSetupError as error:
            raise BackupError(f"Files restored, but ReShade's Vulkan layer couldn't be registered: {error}") from error
        previous = LayerRegistration.from_dict(install.vulkan_layer) if install.vulkan_layer else None
        if previous and (previous.registry, previous.key, previous.value) == (
                registration.registry, registration.key, registration.value):
            return
        if previous:
            remove_layer(previous)
        install.vulkan_layer = registration.to_dict()

    @staticmethod
    def _manifest(archive: zipfile.ZipFile) -> dict[str, object]:
        try:
            info = archive.getinfo("manifest.json")
            if info.file_size > 1024 * 1024:
                raise BackupError("Backup manifest is too large")
            manifest = json.loads(archive.read(info))
        except (KeyError, json.JSONDecodeError, UnicodeDecodeError, zipfile.BadZipFile) as error:
            raise BackupError("This is not a valid ShaderDeck backup") from error
        if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA_VERSION:
            raise BackupError("This backup uses an unsupported schema")
        files = manifest.get("files")
        metadata = manifest.get("metadata")
        if not isinstance(files, list) or not files or len(files) > MAX_FILES or not isinstance(metadata, dict):
            raise BackupError("Backup manifest has invalid file or metadata records")
        total = 0
        names = set(archive.namelist())
        targets: set[tuple[object, object]] = set()
        payloads: set[str] = set()
        allowed_components = {"reshade", "renodx", "luma", "limiter", "reframework", "asi", "optiscaler", "neural"}
        for item in files:
            if not isinstance(item, dict):
                raise BackupError("Backup manifest has an invalid file record")
            archive_name = item.get("archive")
            digest = item.get("sha256")
            mode = item.get("mode")
            if (
                not isinstance(archive_name, str) or archive_name not in names
                or not archive_name.startswith("files/")
                or item.get("root") not in {"game", "prefix"}
                or not (
                    item.get("component") in allowed_components
                    or bool(re.fullmatch(r"(shaders|addon):[a-z0-9-]+", str(item.get("component"))))
                )
                or not isinstance(digest, str) or len(digest) != 64
                or not all(character in "0123456789abcdef" for character in digest)
                or not isinstance(mode, int) or not 0 <= mode <= 0o777
            ):
                raise BackupError("Backup manifest has an invalid file record")
            _safe_relative(item.get("path"))
            target = (item.get("root"), item.get("path"))
            if target in targets or archive_name in payloads:
                raise BackupError("Backup manifest contains duplicate file records")
            targets.add(target)
            payloads.add(archive_name)
            total += archive.getinfo(archive_name).file_size
            if total > MAX_UNCOMPRESSED_SIZE:
                raise BackupError("Backup expands beyond the safe size limit")
        if not isinstance(manifest.get("game_name"), str):
            raise BackupError("Backup manifest does not identify its game")
        for field in METADATA_FIELDS:
            value = metadata.get(field)
            if field == "peak_nits":
                valid = value is None or (
                    isinstance(value, int) and not isinstance(value, bool) and hdr.MIN_NITS <= value <= hdr.MAX_NITS)
            elif field in ("optiscaler_dlss_inputs", "optiscaler_optipatcher"):
                valid = value is None or isinstance(value, bool)
            elif field in ("asi_dll", "optiscaler_dll", "optiscaler_reshade"):
                # Become file names in the game folder: plain DLL names only (and OptiScaler.asi).
                valid = value is None or (isinstance(value, str) and bool(
                    re.fullmatch(r"[A-Za-z0-9_.-]+\.dll", value) or value == "OptiScaler.asi"))
            elif field == "limiter_id":
                valid = value is None or value in LIMITER_IDS
            else:
                valid = value is None or isinstance(value, str)
            if not valid:
                raise BackupError("Backup manifest has invalid component metadata")
        packs = metadata.get("shader_packs", {})
        if not isinstance(packs, dict) or not all(
            isinstance(key, str) and re.fullmatch(r"[a-z0-9-]+", key)
            and isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value)
            for key, value in packs.items()
        ):
            raise BackupError("Backup manifest has invalid shader pack metadata")
        addons = metadata.get("addons", {})
        if not isinstance(addons, dict) or not all(
            isinstance(key, str) and re.fullmatch(r"[a-z0-9-]+", key) and isinstance(value, str)
            for key, value in addons.items()
        ):
            raise BackupError("Backup manifest has invalid add-on metadata")
        if metadata.get("reshade_channel") not in {"stable", "nightly"}:
            raise BackupError("Backup manifest has an invalid ReShade channel")
        return manifest

    @staticmethod
    def _summary(manifest: dict[str, object]) -> BackupSummary:
        files = manifest["files"]
        components = tuple(sorted({str(item["component"]) for item in files}))
        return BackupSummary(str(manifest["game_name"]), len(files), components)
