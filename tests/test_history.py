import tempfile
import time
import unittest
from pathlib import Path

from shaderdeck import history
from shaderdeck.backups import BackupService
from shaderdeck.history import History, diff, readable_version, relative_time
from shaderdeck.installer import InstallStore, Installer
from shaderdeck.models import Game, GameInstall
from shaderdeck.rollback import RollbackService
from shaderdeck.shaders import PACKS_BY_ID
from shaderdeck.status import rollback_text, update_detail
from test_installer import _archive, _pe
from test_shaders import SHA_A, SHA_B, FakeService, _pack_zip


def _install(**values):
    install = GameInstall("g", "Game", "/g/Game.exe")
    for key, value in values.items():
        setattr(install, key, value)
    return install


class DiffTests(unittest.TestCase):
    def test_installed_updated_removed(self):
        old = _install(reshade_version="6.4.0", renodx_name="RenoDX Game", renodx_release="a" * 64,
                       shader_packs={"sweetfx": SHA_A})
        new = _install(reshade_version="6.5.1", renodx_name="RenoDX Game", renodx_release="b" * 64,
                       luma_name="Luma Game", shader_packs={"sweetfx": SHA_B})
        changes = diff(old, new)
        self.assertIn(("ReShade", "updated", "ReShade 6.4.0 → ReShade 6.5.1"), changes)
        self.assertIn(("RenoDX", "updated", "RenoDX Game, new release"), changes)
        self.assertIn(("Luma", "installed", "Luma Game"), changes)
        self.assertIn(("Shader pack: sweetfx", "updated", "revision aaaaaaa → revision bbbbbbb"), changes)
        self.assertEqual(diff(new, None)[0][1], "removed")

    def test_release_baseline_is_not_an_update(self):
        old = _install(renodx_name="RenoDX Game", renodx_release=None)
        new = _install(renodx_name="RenoDX Game", renodx_release="c" * 64)
        self.assertEqual(diff(old, new), [])

    def test_readable_versions(self):
        self.assertEqual(readable_version("v0.9.5"), "v0.9.5")
        self.assertIsNone(readable_version("f" * 64))
        self.assertIsNone(readable_version(None))


class HistoryTests(unittest.TestCase):
    def test_records_merges_and_labels(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = History(Path(temporary) / "history.json")
            base = _install(reshade_version="6.4.0")
            log.observe("g", None, base)
            # A second save of the same install moments later is the same change.
            log.observe("g", base, _install(reshade_version="6.4.1"))
            with history.cause("Update All"):
                log.observe("g", _install(reshade_version="6.4.1"),
                            _install(reshade_version="6.4.1", luma_name="Luma"))
            events = log.events("g")
            self.assertEqual([(event.component, event.action) for event in events],
                             [("Luma", "installed"), ("ReShade", "installed")])
            self.assertEqual(events[0].cause, "Update All")
            self.assertEqual(events[1].detail, "ReShade 6.4.1")
            # Installed and removed straight away leaves nothing.
            log.observe("g", _install(reshade_version="6.4.1"), None)
            self.assertNotIn("ReShade", [event.component for event in log.events("g")])

    def test_relative_time(self):
        now = time.time()
        self.assertEqual(relative_time(now - 10, now), "just now")
        self.assertEqual(relative_time(now - 7200, now), "2 hours ago")
        self.assertEqual(relative_time(now - 86400, now), "1 day ago")


class TextTests(unittest.TestCase):
    def test_update_details(self):
        install = _install(reshade_version="6.4.0", limiter_name="ReLimiter v4.1.16",
                           shader_packs={"sweetfx": SHA_A}, optiscaler_name="OptiScaler v0.9.5")
        self.assertEqual(update_detail("reshade", "6.5.1", install), "6.4.0 → 6.5.1")
        self.assertEqual(update_detail("limiter", "v4.1.17", install), "ReLimiter v4.1.16 → v4.1.17")
        self.assertEqual(update_detail("optiscaler", "f" * 64, install), "New release of OptiScaler v0.9.5")
        self.assertEqual(update_detail("shaders:sweetfx", SHA_B, install), "Newer revision (aaaaaaa → bbbbbbb)")
        self.assertEqual(update_detail("addon:autohdr", "e" * 64, install), "New release")
        self.assertIn("ReShade and RenoDX back as they were", rollback_text(["ReShade", "RenoDX"], time.time()))


class RollbackTests(unittest.TestCase):
    def test_undo_brings_back_the_previous_revision(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            exe = _pe(root / "game/Game.exe")
            game = Game("steam:1", "Game", "Steam", root / "game", exe, executables=[exe])
            store = InstallStore(root / "installs.json")
            installer = Installer(root / "cache", store)
            installer.install_reshade(game, "dxgi.dll", archive=_archive(root / "rs.zip"), version="6.9.0")
            archives = {
                ("standard", SHA_A): _pack_zip(root / "s.zip", {"Shaders/ReShade.fxh": b"h"}),
                ("sweetfx", SHA_A): _pack_zip(root / "a.zip", {"Shaders/Vibrance.fx": b"v1"}),
                ("sweetfx", SHA_B): _pack_zip(root / "b.zip", {"Shaders/Vibrance.fx": b"v2", "Shaders/New.fx": b"n"}),
            }
            shaders = FakeService(root / "cache", installer, archives, {"standard": SHA_A, "sweetfx": SHA_A})
            shaders.install(game, PACKS_BY_ID["sweetfx"])
            service = RollbackService(root / "rollback", installer, BackupService(store))
            folder = root / "game/reshade-shaders/Shaders/sweetfx"

            self.assertTrue(service.snapshot(game))
            self.assertIsNone(service.available(game.id))  # not sealed yet
            shaders.install(game, PACKS_BY_ID["sweetfx"], commit=SHA_B)
            ini = root / "game/ReShade.ini"
            ini.write_text(ini.read_text() + "\n[Changed]\nIn=game\n")  # edited in game after the update
            service.seal(game, ["shaders:sweetfx"], ["SweetFX"])
            self.assertEqual(service.available(game.id).labels, ("SweetFX",))

            service.undo(game)
            self.assertEqual((folder / "Vibrance.fx").read_bytes(), b"v1")
            self.assertFalse((folder / "New.fx").exists())
            self.assertEqual(store.get(game.id).shader_packs["sweetfx"], SHA_A)
            self.assertIn("In=game", ini.read_text())
            self.assertTrue(installer.verify(game.id).healthy)
            self.assertIsNone(service.available(game.id))

    def test_no_undo_after_another_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            exe = _pe(root / "game/Game.exe")
            game = Game("steam:1", "Game", "Steam", root / "game", exe, executables=[exe])
            store = InstallStore(root / "installs.json")
            installer = Installer(root / "cache", store)
            installer.install_reshade(game, "dxgi.dll", archive=_archive(root / "rs.zip"), version="6.9.0")
            service = RollbackService(root / "rollback", installer, BackupService(store))
            service.snapshot(game)
            service.seal(game, ["reshade"], ["ReShade"])
            self.assertIsNotNone(service.available(game.id))
            install = store.get(game.id)
            install.peak_nits = 800
            store.save(install)
            self.assertIsNone(service.available(game.id))
            service.snapshot(game)
            service.seal(game, [], [])
            self.assertFalse(any((root / "rollback").iterdir()))


if __name__ == "__main__":
    unittest.main()
