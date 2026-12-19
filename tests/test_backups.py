import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck.backups import BackupError, BackupService
from shaderdeck.installer import InstallStore
from shaderdeck.models import Game, GameInstall, ManagedFile


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        game_root = self.root / "game"
        prefix = self.root / "prefix"
        self.exe = game_root / "Game.exe"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"MZ game")
        self.proxy = game_root / "dxgi.dll"
        self.proxy.write_bytes(b"reshade")
        self.engine = prefix / "drive_c/users/steamuser/Engine.ini"
        self.engine.parent.mkdir(parents=True)
        self.engine.write_text("[HDR]\nEnabled=1\n")
        self.game = Game(
            "steam:1", "Backup Game", "Steam", game_root, self.exe, prefix=prefix,
        )
        self.store = InstallStore(self.root / "state.json")
        self.store.save(GameInstall(
            self.game.id, self.game.name, str(self.exe),
            files=[
                ManagedFile(str(self.proxy), "reshade", _digest(self.proxy)),
                ManagedFile(str(self.engine), "renodx", _digest(self.engine)),
            ],
            reshade_version="6.9.0", renodx_name="UE Extended (generic)", peak_nits=1200,
        ))
        self.service = BackupService(self.store)

    def tearDown(self):
        self.temporary.cleanup()

    def test_export_inspect_and_restore_managed_game_and_prefix_files(self):
        archive = self.root / "backup.shaderdeck.zip"
        exported = self.service.export(self.game, archive)
        self.assertEqual(exported.game_name, "Backup Game")
        self.assertEqual(exported.files, 2)
        self.assertEqual(exported.components, ("renodx", "reshade"))
        self.assertEqual(self.service.inspect(archive), exported)

        self.proxy.write_bytes(b"user changed this")
        self.engine.unlink()
        restored = self.service.restore(self.game, archive)

        self.assertEqual(restored, exported)
        self.assertEqual(self.proxy.read_bytes(), b"reshade")
        self.assertEqual(self.engine.read_text(), "[HDR]\nEnabled=1\n")
        install = self.store.get(self.game.id)
        self.assertEqual(install.reshade_version, "6.9.0")
        self.assertEqual(install.renodx_name, "UE Extended (generic)")
        self.assertEqual(install.peak_nits, 1200)
        proxy_record = next(item for item in install.files if Path(item.path) == self.proxy)
        self.assertEqual(Path(proxy_record.backup).read_bytes(), b"user changed this")

    def test_export_rejects_managed_files_outside_allowed_roots(self):
        outside = self.root / "outside.dll"
        outside.write_bytes(b"outside")
        install = self.store.get(self.game.id)
        install.files.append(ManagedFile(str(outside), "luma", _digest(outside)))
        self.store.save(install)

        with self.assertRaisesRegex(BackupError, "outside the game directory"):
            self.service.export(self.game, self.root / "backup.zip")

    def test_restore_rejects_traversal_before_writing(self):
        archive = self.root / "unsafe.zip"
        payload = b"bad"
        manifest = {
            "schema": 1,
            "game_name": "Unsafe",
            "metadata": {"reshade_channel": "stable"},
            "files": [{
                "archive": "files/bad.dll", "root": "game", "path": "../escape.dll",
                "component": "reshade", "sha256": hashlib.sha256(payload).hexdigest(),
                "mode": 0o644,
            }],
        }
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("manifest.json", json.dumps(manifest))
            output.writestr("files/bad.dll", payload)

        with self.assertRaisesRegex(BackupError, "unsafe target path"):
            self.service.restore(self.game, archive)
        self.assertFalse((self.root / "escape.dll").exists())

    def test_restore_verifies_every_payload_before_replacing_files(self):
        archive = self.root / "backup.zip"
        self.service.export(self.game, archive)
        with zipfile.ZipFile(archive) as original:
            manifest = json.loads(original.read("manifest.json"))
            payloads = {name: original.read(name) for name in original.namelist() if name != "manifest.json"}
        manifest["files"][1]["sha256"] = "0" * 64
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("manifest.json", json.dumps(manifest))
            for name, payload in payloads.items():
                output.writestr(name, payload)
        self.proxy.write_bytes(b"leave me")

        with self.assertRaisesRegex(BackupError, "SHA-256"):
            self.service.restore(self.game, archive)
        self.assertEqual(self.proxy.read_bytes(), b"leave me")


if __name__ == "__main__":
    unittest.main()
