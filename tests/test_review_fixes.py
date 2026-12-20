"""Regressions for the full code review (2026-12-20)."""
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from shaderdeck import host
from shaderdeck.addons import Addon, AddonService, addon_files
from shaderdeck.backups import BackupService
from shaderdeck.installer import FileConflict, InstallError, InstallStore, Installer
from shaderdeck.models import Game, GameInstall, RenoDxMod
from shaderdeck.rollback import RollbackService
from shaderdeck.shaders import ShaderPackService
from test_installer import _archive, _pe


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("steam:1", "Game", "Steam", self.root / "game", self.exe, executables=[self.exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)

    def tearDown(self):
        self.temp.cleanup()

    def _reshade(self):
        self.installer.install_reshade(self.game, "dxgi.dll", archive=_archive(self.root / "rs.zip"), version="6.9.0")


class StoreTests(Base):
    def test_concurrent_saves_keep_every_record(self):
        def save(index):
            for round_ in range(20):
                self.store.save(GameInstall(f"game{index}", f"Game {index}", f"/g{index}.exe", peak_nits=round_ + 100))

        threads = [threading.Thread(target=save, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(set(self.store.all()), {f"game{index}" for index in range(8)})
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_update_sets_fields_on_the_current_record(self):
        self._reshade()
        stale = self.store.get(self.game.id)
        current = self.store.get(self.game.id)
        current.peak_nits = 900
        self.store.save(current)
        self.store.update(self.game.id, lambda install: setattr(install, "reshade_release", "base"))
        saved = self.store.get(self.game.id)
        self.assertEqual((saved.peak_nits, saved.reshade_release), (900, "base"))
        self.assertEqual(len(saved.files), len(stale.files))
        self.assertIsNone(self.store.update("missing", lambda install: None))


class LayeredIniTests(Base):
    def test_edits_survive_removing_renodx_after_a_pack_install(self):
        self._reshade()
        addon = self.root / "renodx-game.addon64"
        addon.write_bytes(b"renodx")
        self.installer.install_renodx_file(self.game, RenoDxMod("Game", None), addon)
        self.installer.set_peak_nits(self.game.id, 1000)  # RenoDX writes its keys: the ini is layered now
        ini = self.exe.parent / "ReShade.ini"
        record = next(item for item in self.store.get(self.game.id).files if Path(item.path) == ini)
        self.assertEqual(record.previous_component, "reshade")
        ini.write_text(ini.read_text() + "\n[INPUT]\nKeyOverlay=36,0,0,0\n")  # edited in game
        install = self.store.get(self.game.id)
        ShaderPackService._refresh_ini_record(install, ini)  # what a pack or add-on install does
        self.store.save(install)
        self.installer.remove_component(self.game.id, "renodx")
        self.assertIn("KeyOverlay=36", ini.read_text())


class RollbackTests(Base):
    def _service(self):
        return RollbackService(self.root / "rollback", self.installer, BackupService(self.store))

    def test_failed_snapshot_leaves_no_older_undo_point(self):
        self._reshade()
        service = self._service()
        self.assertTrue(service.snapshot(self.game))
        with patch.object(service.backups, "export", side_effect=OSError("disk full")):
            self.assertFalse(service.snapshot(self.game))
        service.seal(self.game, ["reshade"], ["ReShade"])
        self.assertIsNone(service.available(self.game.id))

    def test_failed_undo_changes_nothing(self):
        self._reshade()
        service = self._service()
        service.snapshot(self.game)
        # The update added a file the snapshot doesn't have: undo would delete it.
        added = self.exe.parent / "ReShadeNew.dll"
        added.write_bytes(b"new in this release")
        install = self.store.get(self.game.id)
        from shaderdeck.installer import sha256
        from shaderdeck.models import ManagedFile
        install.files.append(ManagedFile(str(added), "reshade", sha256(added)))
        self.store.save(install)
        service.seal(self.game, ["reshade"], ["ReShade"])
        before = self.store.get(self.game.id)
        with patch.object(service.backups, "restore", side_effect=RuntimeError("SHA-256 mismatch")):
            with self.assertRaises(RuntimeError):
                service.undo(self.game)
        self.assertEqual(self.store.get(self.game.id).files, before.files)
        self.assertTrue((self.exe.parent / "dxgi.dll").is_file())
        self.assertTrue(added.is_file())


class AddonTests(Base):
    def setUp(self):
        super().setUp()
        self.service = AddonService(self.installer)

    def _zip(self, name, files):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for member, data in files.items():
                archive.writestr(member, data)
        return path

    def test_a_failed_switch_keeps_the_old_variant(self):
        self._reshade()
        first = Addon("rest-a", "REST A", "", "", "", url="https://example.org/a.zip", group="rest")
        second = Addon("rest-b", "REST B", "", "", "", url="https://example.org/b.zip", group="rest")
        self.service._catalog = [first, second]
        dll = _pe(self.root / "x.addon64").read_bytes()
        self.service.install(self.game, first, release="1", source=self._zip("a.zip", {"REST.addon64": dll}))
        (self.exe.parent / "Other.addon64").write_bytes(b"the user's own file")
        with self.assertRaises(FileConflict):
            self.service.install(self.game, second, release="1",
                                 source=self._zip("b.zip", {"REST.addon64": dll + b"b", "Other.addon64": dll}))
        self.assertEqual(self.store.get(self.game.id).addons, {"rest-a": "1"})
        self.assertEqual((self.exe.parent / "REST.addon64").read_bytes(), dll)

    def test_both_bitnesses_under_one_name(self):
        path = self._zip("both.zip", {"Tool/x64/Tool.addon": b"64", "Tool/x86/Tool.addon": b"32"})
        with zipfile.ZipFile(path) as archive:
            self.assertEqual([item.filename for item, _kind, _rel in addon_files(archive, 64)], ["Tool/x64/Tool.addon"])
            self.assertEqual([item.filename for item, _kind, _rel in addon_files(archive, 32)], ["Tool/x86/Tool.addon"])
        path = self._zip("copies.zip", {"bin/Tool.addon64": b"same", "bin-mt/Tool.addon64": b"same"})
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(len(addon_files(archive, 64)), 1)  # identical copies: nothing to choose
        path = self._zip("dupes.zip", {"a/Tool.addon64": b"1", "b/Tool.addon64": b"2"})
        with zipfile.ZipFile(path) as archive, self.assertRaises(InstallError):
            addon_files(archive, 64)


class ProcessTests(unittest.TestCase):
    LINES = ["/usr/bin/bash", r"Z:\games\Hollow Knight\Hollow Knight.exe -popupwindow",
             "/home/u/.steam/steam/ubuntu12_32/steam -silent"]

    def _running(self, names, any_argument=False):
        with patch.object(host, "in_flatpak", return_value=True), \
                patch.object(host, "_host_ps_lines", return_value=self.LINES):
            return host.running_names(names, any_argument=any_argument)

    def test_names_with_spaces_in_the_flatpak(self):
        running = self._running(["Hollow Knight.exe", "Celeste.exe"], any_argument=True)
        self.assertEqual(running, {"Hollow Knight.exe"})
        # `ps` joins arguments with spaces, so "Knight.exe" also matches here: a false "running" only skips one
        # automatic update, while missing a running game would update it under the player.
        self.assertEqual(self._running(["steam", "bash"]), {"steam", "bash"})
        self.assertEqual(self._running(["silent"]), set())


if __name__ == "__main__":
    unittest.main()
