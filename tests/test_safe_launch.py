from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from shaderdeck.installer import InstallStore
from shaderdeck.models import Game, GameInstall, ManagedFile
from shaderdeck.safe_launch import (
    SafeLaunchError, SafeModeManager, game_process_running, launch_uri,
)


def checksum(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


class SafeLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = InstallStore(self.root / "installs.json")
        self.manager = SafeModeManager(self.root / "safe-mode.json", self.store)
        self.exe = self.root / "Game.exe"
        self.exe.write_bytes(b"game")
        self.game = Game(
            "steam:123", "Test Game", "Steam", self.root,
            executable=self.exe, app_id="123", executables=[self.exe],
        )

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _save(self, files: list[ManagedFile]) -> None:
        self.store.save(GameInstall("steam:123", "Test Game", str(self.exe), files=files))

    def test_disables_binaries_but_leaves_configuration_and_restores(self) -> None:
        proxy = self.root / "dxgi.dll"
        addon = self.root / "HDR.addon64"
        config = self.root / "ReShade.ini"
        proxy.write_bytes(b"proxy")
        addon.write_bytes(b"addon")
        config.write_bytes(b"config")
        self._save([
            ManagedFile(str(proxy), "reshade", checksum(b"proxy")),
            ManagedFile(str(addon), "renodx", checksum(b"addon")),
            ManagedFile(str(config), "reshade", checksum(b"config")),
        ])

        session = self.manager.enter(self.game)

        self.assertEqual(len(session.files), 2)
        self.assertFalse(proxy.exists())
        self.assertFalse(addon.exists())
        self.assertTrue(config.exists())
        self.assertIsNotNone(self.manager.active())

        self.manager.restore()
        self.assertEqual(proxy.read_bytes(), b"proxy")
        self.assertEqual(addon.read_bytes(), b"addon")
        self.assertIsNone(self.manager.active())

    def test_original_game_file_is_active_in_safe_mode(self) -> None:
        proxy = self.root / "dxgi.dll"
        backup = self.root / "dxgi.dll.shaderdeck-backup"
        proxy.write_bytes(b"mod")
        backup.write_bytes(b"original")
        self._save([
            ManagedFile(str(proxy), "reshade", checksum(b"mod"), backup=str(backup)),
        ])

        self.manager.enter(self.game)
        self.assertEqual(proxy.read_bytes(), b"original")
        self.assertFalse(backup.exists())

        self.manager.restore()
        self.assertEqual(proxy.read_bytes(), b"mod")
        self.assertEqual(backup.read_bytes(), b"original")

    def test_layered_mod_backup_is_not_reenabled(self) -> None:
        proxy = self.root / "dxgi.dll"
        backup = self.root / "dxgi.dll.shaderdeck-backup"
        proxy.write_bytes(b"luma")
        backup.write_bytes(b"reshade")
        self._save([
            ManagedFile(
                str(proxy), "luma", checksum(b"luma"), backup=str(backup),
                previous_component="reshade",
            ),
        ])

        self.manager.enter(self.game)
        self.assertFalse(proxy.exists())
        self.assertEqual(backup.read_bytes(), b"reshade")
        self.manager.restore()
        self.assertEqual(proxy.read_bytes(), b"luma")

    def test_modified_binary_is_refused_without_changing_files(self) -> None:
        proxy = self.root / "dxgi.dll"
        proxy.write_bytes(b"changed")
        self._save([ManagedFile(str(proxy), "reshade", checksum(b"expected"))])

        with self.assertRaisesRegex(SafeLaunchError, "modified"):
            self.manager.enter(self.game)

        self.assertEqual(proxy.read_bytes(), b"changed")
        self.assertIsNone(self.manager.active())

    def test_persisted_session_can_be_restored_by_new_manager(self) -> None:
        proxy = self.root / "dxgi.dll"
        proxy.write_bytes(b"proxy")
        self._save([ManagedFile(str(proxy), "reshade", checksum(b"proxy"))])
        self.manager.enter(self.game)

        recovered = SafeModeManager(self.root / "safe-mode.json", self.store)
        self.assertEqual(recovered.active().game_id, self.game.id)  # type: ignore[union-attr]
        recovered.restore()
        self.assertEqual(proxy.read_bytes(), b"proxy")

    def test_launcher_uris_are_only_built_for_supported_stores(self) -> None:
        self.assertEqual(launch_uri(self.game), "steam://rungameid/123")
        lutris = Game("lutris:4", "Lutris", "Lutris", self.root, app_id="4")
        heroic = Game("heroic:x", "Heroic", "Heroic", self.root, app_id="x")
        self.assertEqual(launch_uri(lutris), "lutris:rungameid/4")
        self.assertIsNone(launch_uri(heroic))
        heroic.runner = "gog"
        self.assertEqual(launch_uri(heroic), "heroic://launch?appName=x&runner=gog")

    def test_process_detection_matches_windows_path_arguments(self) -> None:
        process = self.root / "proc" / "42"
        process.mkdir(parents=True)
        (process / "cmdline").write_bytes(b"wine\0Z:\\Games\\Game.exe\0")
        self.assertTrue(game_process_running(self.exe, self.root / "proc"))


if __name__ == "__main__":
    unittest.main()
