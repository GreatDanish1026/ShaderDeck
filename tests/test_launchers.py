import json
import tempfile
import unittest
from pathlib import Path

from shaderdeck.launchers import LaunchManager, LaunchOptionConflict
from shaderdeck.launchers.heroic import HeroicLaunchManager
from shaderdeck.launchers.lutris import LutrisLaunchManager
from shaderdeck.models import Game

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


class HeroicLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "GamesConfig/abc.json"
        self.config.parent.mkdir()
        self.original = {
            "abc": {
                "enableWineWayland": False, "enableHDR": False,
                "enviromentOptions": [{"key": "DXVK_HUD", "value": "fps"}],
                "launcherArgs": "-skipintro",
                "winePrefix": "/prefix",
            },
            "version": "v0", "explicit": True,
        }
        self.config.write_text(json.dumps(self.original))
        self.game = Game("heroic:abc", "Example", "Heroic", self.root, app_id="abc", config_path=self.config)
        self.manager = HeroicLaunchManager(self.root / "state.json")

    def tearDown(self):
        self.temp.cleanup()

    def settings(self):
        return json.loads(self.config.read_text())["abc"]

    def test_apply_sets_override_hdr_and_keeps_other_settings(self):
        self.manager.apply(self.game, "dxgi.dll", ("-insecure",))
        settings = self.settings()
        self.assertIn({"key": "WINEDLLOVERRIDES", "value": "dxgi=n,b"}, settings["enviromentOptions"])
        self.assertIn({"key": "DXVK_HUD", "value": "fps"}, settings["enviromentOptions"])
        self.assertIn({"key": "PROTON_ENABLE_WAYLAND", "value": "1"}, settings["enviromentOptions"])
        self.assertIn({"key": "PROTON_ENABLE_HDR", "value": "1"}, settings["enviromentOptions"])
        self.assertTrue(settings["enableHDR"])
        self.assertTrue(settings["enableWineWayland"])
        self.assertEqual(settings["launcherArgs"], "-skipintro -insecure")
        self.assertEqual(settings["winePrefix"], "/prefix")
        self.assertEqual(self.manager.status(self.game).state, "configured")

    def test_remove_restores_exact_original(self):
        self.manager.apply(self.game, "dxgi.dll", ("-insecure",))
        self.manager.remove(self.game)
        self.assertEqual(json.loads(self.config.read_text()), self.original)
        self.assertEqual(self.manager.status(self.game).state, "not-configured")

    def test_switching_proxy_updates_in_place(self):
        self.manager.apply(self.game, "dxgi.dll")
        self.manager.apply(self.game, "d3d9.dll", hdr=False)
        settings = self.settings()
        overrides = [item for item in settings["enviromentOptions"] if item["key"] == "WINEDLLOVERRIDES"]
        self.assertEqual(overrides, [{"key": "WINEDLLOVERRIDES", "value": "d3d9=n,b"}])
        self.assertFalse(settings["enableHDR"])
        keys = {item["key"] for item in settings["enviromentOptions"]}
        self.assertNotIn("PROTON_ENABLE_HDR", keys)
        self.manager.remove(self.game)
        self.assertEqual(json.loads(self.config.read_text()), self.original)

    def test_external_edit_is_not_overwritten(self):
        self.manager.apply(self.game, "dxgi.dll")
        document = json.loads(self.config.read_text())
        document["abc"]["enableHDR"] = "custom"
        self.config.write_text(json.dumps(document))
        self.assertEqual(self.manager.status(self.game).state, "changed")
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(self.game, "dxgi.dll")
        with self.assertRaises(LaunchOptionConflict):
            self.manager.remove(self.game)

    def test_existing_dll_override_is_a_conflict(self):
        document = json.loads(self.config.read_text())
        document["abc"]["enviromentOptions"].append({"key": "WINEDLLOVERRIDES", "value": "foo=n"})
        self.config.write_text(json.dumps(document))
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(self.game, "dxgi.dll")

    def test_several_dlls_share_one_override(self):
        self.manager.apply(self.game, "dxgi.dll,dinput8.dll")
        overrides = [item for item in self.settings()["enviromentOptions"] if item["key"] == "WINEDLLOVERRIDES"]
        self.assertEqual(overrides, [{"key": "WINEDLLOVERRIDES", "value": "dxgi,dinput8=n,b"}])
        self.manager.remove(self.game)
        self.assertEqual(json.loads(self.config.read_text()), self.original)

    def test_missing_or_empty_settings_are_unavailable(self):
        self.config.write_text("{}")
        status = self.manager.status(self.game)
        self.assertEqual(status.state, "unavailable")
        self.assertIn("Open the game's settings in Heroic", status.detail)


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class LutrisLaunchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "game.yml"
        self.original = {
            "game": {"exe": "drive_c/game.exe", "prefix": "/prefix", "args": "-windowed"},
            "system": {"env": {"DXVK_HUD": "fps"}},
            "wine": {"version": "ge-proton"},
        }
        self.config.write_text(yaml.safe_dump(self.original))
        self.game = Game("lutris:3", "Example", "Lutris", self.root, app_id="3", config_path=self.config)
        self.manager = LutrisLaunchManager(self.root / "state.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_apply_and_remove_round_trip(self):
        self.manager.apply(self.game, "dxgi.dll", ("-insecure",))
        document = yaml.safe_load(self.config.read_text())
        self.assertEqual(document["wine"]["overrides"], {"dxgi": "n,b"})
        self.assertEqual(document["system"]["env"]["PROTON_ENABLE_HDR"], "1")
        self.assertEqual(document["system"]["env"]["PROTON_ENABLE_WAYLAND"], "1")
        self.assertEqual(document["system"]["env"]["DXVK_HUD"], "fps")
        self.assertEqual(document["game"]["args"], "-windowed -insecure")
        self.assertEqual(self.manager.status(self.game).state, "configured")
        self.manager.remove(self.game)
        self.assertEqual(yaml.safe_load(self.config.read_text()), self.original)

    def test_several_dlls_and_adding_one_later(self):
        self.manager.apply(self.game, "dxgi.dll")
        self.manager.apply(self.game, "dxgi.dll,dinput8.dll")
        document = yaml.safe_load(self.config.read_text())
        self.assertEqual(document["wine"]["overrides"], {"dxgi": "n,b", "dinput8": "n,b"})
        self.manager.remove(self.game)
        self.assertEqual(yaml.safe_load(self.config.read_text()), self.original)

    def test_summary_of_a_game_without_options(self):
        self.config.write_text(yaml.safe_dump({"game": {"exe": "game.exe"}}))
        self.assertIsNone(self.manager.status(self.game).current)
        self.manager.apply(self.game, "dxgi.dll")
        self.assertIn("Overrides dxgi=n,b", self.manager.status(self.game).current)

    def test_conflict_on_the_second_dll(self):
        self.original["wine"]["overrides"] = {"dinput8": "b"}
        self.config.write_text(yaml.safe_dump(self.original))
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(self.game, "dxgi.dll,dinput8.dll")

    def test_conflicting_override_is_left_alone(self):
        self.original["wine"]["overrides"] = {"dxgi": "b"}
        self.config.write_text(yaml.safe_dump(self.original))
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(self.game, "dxgi.dll")


class LaunchManagerTests(unittest.TestCase):
    def test_dispatches_by_store_and_reports_unsupported(self):
        with tempfile.TemporaryDirectory() as temporary:
            manager = LaunchManager(Path(temporary))
            custom = Game("custom:x", "X", "Custom", Path(temporary))
            self.assertEqual(manager.status(custom).state, "unsupported")
            heroic = Game("heroic:a", "A", "Heroic", Path(temporary), app_id="a")
            self.assertEqual(manager.display_name(heroic), "Heroic")
            self.assertEqual(manager.status(heroic).state, "unavailable")


if __name__ == "__main__":
    unittest.main()
