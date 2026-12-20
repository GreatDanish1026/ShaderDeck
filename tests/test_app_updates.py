import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shaderdeck import app_updates
from shaderdeck.app_updates import AppUpdateService, is_newer, release_notes

METAINFO = """<?xml version="1.0"?>
<component type="desktop-application">
  <releases>
    <release version="0.4.0" date="2027-01-10">
      <description>
        <p>Neural rendering and   update checks.</p>
        <ul><li>One</li><li>Two</li></ul>
      </description>
    </release>
    <release version="0.3.0"><description><p>Old.</p></description></release>
  </releases>
</component>"""


class AppUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = AppUpdateService(Path(self.temp.name), current="0.3.0")

    def tearDown(self):
        self.temp.cleanup()

    def test_version_comparison(self):
        self.assertTrue(is_newer("v0.4.0", "0.3.0"))
        self.assertTrue(is_newer("v0.3.1", "0.3"))
        self.assertFalse(is_newer("v0.3.0", "0.3.0"))
        self.assertFalse(is_newer("nightly", "0.3.0"))

    def test_release_notes(self):
        self.assertEqual(release_notes(METAINFO, "0.4.0"), "Neural rendering and update checks.\n• One\n• Two")
        self.assertEqual(release_notes(METAINFO, "9.9"), "")
        self.assertEqual(release_notes("not xml", "0.4.0"), "")

    def test_newer_release_with_notes(self):
        with patch.object(app_updates.net, "github_latest_tag", return_value="v0.4.0"), \
                patch.object(app_updates.net, "fetch", return_value=METAINFO.encode()):
            release = self.service.check(now=1000)
        self.assertEqual((release.version, release.tag), ("0.4.0", "v0.4.0"))
        self.assertIn("• One", release.notes)
        self.assertTrue(release.page.endswith("/releases/tag/v0.4.0"))

    def test_checks_once_a_day(self):
        with patch.object(app_updates.net, "github_latest_tag", return_value="v0.3.0") as latest:
            self.assertIsNone(self.service.check(now=1000))
            self.assertIsNone(self.service.check(now=1000 + 3600))
            self.assertEqual(latest.call_count, 1)
            self.service.check(now=1000 + app_updates.CHECK_EVERY)
            self.assertEqual(latest.call_count, 2)
            self.service.check(now=1000 + app_updates.CHECK_EVERY + 1, force=True)
            self.assertEqual(latest.call_count, 3)

    def test_cached_answer_survives_being_offline(self):
        with patch.object(app_updates.net, "github_latest_tag", return_value="v0.4.0"), \
                patch.object(app_updates.net, "fetch", side_effect=OSError):
            self.service.check(now=1000)
        with patch.object(app_updates.net, "github_latest_tag", side_effect=OSError("offline")):
            self.assertEqual(self.service.check(now=1000 + app_updates.CHECK_EVERY).version, "0.4.0")
            with self.assertRaises(OSError):
                self.service.check(force=True)

    def test_no_releases_yet(self):
        with patch.object(app_updates.net, "github_latest_tag", return_value=None):
            self.assertIsNone(self.service.check(now=1000))

    def test_flathub_is_left_to_the_software_center(self):
        self.addCleanup(app_updates.install_kind.cache_clear)
        result = type("Result", (), {"stdout": "flathub\n"})()
        with patch.object(app_updates, "in_flatpak", return_value=True), \
                patch.object(app_updates, "run_host", return_value=result):
            app_updates.install_kind.cache_clear()
            self.assertEqual(app_updates.install_kind(), app_updates.FLATHUB)
        app_updates.install_kind.cache_clear()
        result.stdout = "shaderdeck\n"  # ShaderDeck's own repository, updated by the software center too
        with patch.object(app_updates, "in_flatpak", return_value=True), \
                patch.object(app_updates, "run_host", return_value=result):
            self.assertEqual(app_updates.install_kind(), app_updates.FLATHUB)
        app_updates.install_kind.cache_clear()
        result.stdout = "shaderdeck-origin\n"
        with patch.object(app_updates, "in_flatpak", return_value=True), \
                patch.object(app_updates, "run_host", return_value=result):
            self.assertEqual(app_updates.install_kind(), app_updates.FLATPAK)
        app_updates.install_kind.cache_clear()
        with patch.object(app_updates, "in_flatpak", return_value=True), \
                patch.object(app_updates, "run_host", side_effect=OSError("no portal")):
            # Can't ask the host: keep checking rather than going silent.
            self.assertEqual(app_updates.install_kind(), app_updates.FLATPAK)
        app_updates.install_kind.cache_clear()
        with patch.object(app_updates, "in_flatpak", return_value=False):
            self.assertEqual(app_updates.install_kind(), app_updates.SOURCE)


if __name__ == "__main__":
    unittest.main()
