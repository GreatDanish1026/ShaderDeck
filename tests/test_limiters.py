import tempfile
import unittest
from pathlib import Path

from shaderdeck.limiters import (
    DISPLAY_COMMANDER, RELIMITER, RELIMITER_V3, has_nvidia_gpu, is_pe_file, limiter_for, tag_from_url,
)
from shaderdeck.installer import InstallError, Installer, InstallStore
from shaderdeck.models import Game

from test_installer import _pe


class LimiterDefinitionTests(unittest.TestCase):
    def test_urls_use_release_links_not_the_api(self):
        self.assertEqual(RELIMITER.url(64), "https://github.com/RankFTW/ReLimiter/releases/latest/download/relimiter.addon64")
        self.assertEqual(RELIMITER_V3.url(32), "https://github.com/RankFTW/ReLimiter/releases/download/v3.3.5/relimiter.addon32")
        self.assertEqual(DISPLAY_COMMANDER.url(64),
                         "https://github.com/pmnoxx/display-commander/releases/download/latest/zzz_display_commander.addon64")

    def test_relimiter_version_follows_the_gpu(self):
        self.assertIs(limiter_for("relimiter", nvidia=True), RELIMITER)
        self.assertIs(limiter_for("relimiter", nvidia=False), RELIMITER_V3)
        self.assertIs(limiter_for("display-commander", nvidia=False), DISPLAY_COMMANDER)
        with self.assertRaises(ValueError):
            limiter_for("other", True)

    def test_tag_from_redirect(self):
        self.assertEqual(tag_from_url("https://github.com/RankFTW/ReLimiter/releases/tag/v4.1.16"), "v4.1.16")
        self.assertIsNone(tag_from_url("https://github.com/RankFTW/ReLimiter/releases"))

    def test_nvidia_detection(self):
        with tempfile.TemporaryDirectory() as temporary:
            drm = Path(temporary)
            for card, vendor in (("card0", "0x1002"), ("card0-DP-1", "0x10de"), ("card1", "0x10de\n")):
                (drm / card / "device").mkdir(parents=True)
                (drm / card / "device" / "vendor").write_text(vendor)
            self.assertTrue(has_nvidia_gpu(drm))
            (drm / "card1" / "device" / "vendor").write_text("0x8086")
            self.assertFalse(has_nvidia_gpu(drm))  # card0-DP-1 is a connector, not a card
            self.assertFalse(has_nvidia_gpu(drm / "missing"))


class LimiterInstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.game_dir = root / "game"
        self.game_dir.mkdir()
        exe = _pe(self.game_dir / "game.exe")
        self.game = Game(id="g", name="Game", store="Steam", install_dir=self.game_dir,
                         executable=exe, executables=[exe])
        self.store = InstallStore(root / "installs.json")
        self.installer = Installer(root / "cache", self.store)
        reshade = root / "ReShade64.dll"
        reshade.write_bytes(b"MZ reshade")
        self.installer.install_reshade_dll(self.game, reshade, "dxgi.dll", "6.6.2", "stable", "6.6.2")
        self.addon = _pe(root / "relimiter.addon64")

    def tearDown(self):
        self.temporary.cleanup()

    def test_requires_reshade(self):
        self.installer.uninstall("g")
        with self.assertRaises(InstallError):
            self.installer.install_limiter(self.game, RELIMITER, source=self.addon)

    def test_rejects_non_dll(self):
        page = self.game_dir.parent / "error.html"
        page.write_text("<html>rate limited</html>")
        with self.assertRaises(InstallError):
            self.installer.install_limiter(self.game, RELIMITER, source=page)

    def test_install_switch_and_remove(self):
        install = self.installer.install_limiter(self.game, RELIMITER, source=self.addon, release="r1", version="v4.1.16")
        relimiter = self.game_dir / "relimiter.addon64"
        self.assertTrue(relimiter.is_file())
        self.assertEqual((install.limiter_id, install.limiter_name, install.limiter_release),
                         ("relimiter", "ReLimiter v4.1.16", "r1"))
        self.assertEqual(install.limiter_url, RELIMITER.url(64))

        install = self.installer.install_limiter(self.game, DISPLAY_COMMANDER, source=self.addon)
        self.assertFalse(relimiter.exists())  # switching removes the other limiter
        self.assertTrue((self.game_dir / "zzz_display_commander.addon64").is_file())
        self.assertEqual(install.limiter_id, "display-commander")
        self.assertEqual(sum(item.component == "limiter" for item in install.files), 1)

        self.installer.remove_component("g", "limiter")
        install = self.store.get("g")
        self.assertIsNone(install.limiter_id)
        self.assertFalse((self.game_dir / "zzz_display_commander.addon64").exists())
        self.assertTrue((self.game_dir / "dxgi.dll").is_file())  # ReShade stays

    def test_existing_file_needs_consent(self):
        (self.game_dir / "relimiter.addon64").write_bytes(b"MZ user copy")
        from shaderdeck.installer import FileConflict
        with self.assertRaises(FileConflict):
            self.installer.install_limiter(self.game, RELIMITER, source=self.addon)
        self.installer.install_limiter(self.game, RELIMITER, source=self.addon, allow_backup=True)
        self.installer.remove_component("g", "limiter")
        self.assertEqual((self.game_dir / "relimiter.addon64").read_bytes(), b"MZ user copy")

    def test_reshade_removal_takes_the_limiter(self):
        self.installer.install_limiter(self.game, RELIMITER, source=self.addon)
        self.installer.remove_component("g", "reshade")
        self.assertFalse((self.game_dir / "relimiter.addon64").exists())
        self.assertIsNone(self.store.get("g"))

    def test_is_pe_file(self):
        self.assertTrue(is_pe_file(self.addon))
        self.assertFalse(is_pe_file(self.game_dir / "missing"))
