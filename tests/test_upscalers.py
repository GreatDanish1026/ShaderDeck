import tempfile
import unittest
from pathlib import Path

from shaderdeck import upscalers
from shaderdeck.launchers.bottles import BottlesLaunchManager
from shaderdeck.launchers.heroic import HeroicLaunchManager
from shaderdeck.launchers.lutris import LutrisLaunchManager
from shaderdeck.launchers.steam import build_launch_options
from shaderdeck.launchers.base import LaunchOptionConflict
from shaderdeck.models import Game

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

FSR4 = {"PROTON_FSR4_UPGRADE": "1"}


class UpgradeTests(unittest.TestCase):
    def test_gpu_vendors_and_offers(self):
        with tempfile.TemporaryDirectory() as temporary:
            drm = Path(temporary)
            for card, vendor in (("card0", "0x1002\n"), ("card1", "0x10de\n")):
                (drm / card / "device").mkdir(parents=True)
                (drm / card / "device" / "vendor").write_text(vendor)
            (drm / "card0-DP-1").mkdir()  # a connector, not a card
            vendors = upscalers.gpu_vendors(drm)
        self.assertEqual(vendors, {"0x1002", "0x10de"})
        self.assertEqual([upgrade.id for upgrade in upscalers.available(frozenset({"0x1002"}))], ["fsr4"])
        # Already set on a computer without that GPU: still offered, so it can be turned off.
        self.assertEqual([upgrade.id for upgrade in upscalers.available(frozenset(), FSR4)], ["fsr4"])
        self.assertEqual(upscalers.env_for({"dlss", "fsr4"}),
                         {"PROTON_FSR4_UPGRADE": "1", "PROTON_DLSS_UPGRADE": "1"})
        self.assertEqual(upscalers.describe(FSR4), "FSR 4 upgrade")
        self.assertEqual(upscalers.describe(upscalers.env_for({"dlss", "fsr4"})), "FSR 4 and DLSS upgrades")
        self.assertEqual(upscalers.gpu_vendors(Path("/nonexistent")), frozenset())

    def test_steam(self):
        self.assertEqual(build_launch_options("", "dxgi.dll", (), True, FSR4),
                         'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 PROTON_FSR4_UPGRADE=1 '
                         'WINEDLLOVERRIDES="dxgi=n,b" %command%')
        self.assertEqual(build_launch_options("PROTON_FSR4_UPGRADE=1 %command%", "dxgi.dll", (), False, FSR4),
                         'WINEDLLOVERRIDES="dxgi=n,b" PROTON_FSR4_UPGRADE=1 %command%')
        with self.assertRaises(LaunchOptionConflict):
            build_launch_options("PROTON_FSR4_UPGRADE=4.0.2 %command%", "dxgi.dll", (), True, FSR4)

    def test_heroic(self):
        import json
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "abc.json"
            config.write_text(json.dumps({"abc": {"enviromentOptions": []}}))
            game = Game("heroic:abc", "A", "Heroic", root, app_id="abc", config_path=config)
            manager = HeroicLaunchManager(root / "state.json")
            manager.apply(game, "dxgi.dll", (), False, FSR4)
            values = {item["key"]: item["value"] for item in json.loads(config.read_text())["abc"]["enviromentOptions"]}
            self.assertEqual(values, {"WINEDLLOVERRIDES": "dxgi=n,b", "PROTON_FSR4_UPGRADE": "1"})
            self.assertEqual(manager.record(game).env, FSR4)
            self.assertIn("PROTON_FSR4_UPGRADE=1", manager.status(game).current)
            manager.apply(game, "dxgi.dll", (), False, {})  # switched off again
            values = [item["key"] for item in json.loads(config.read_text())["abc"]["enviromentOptions"]]
            self.assertEqual(values, ["WINEDLLOVERRIDES"])
            manager.remove(game)
            self.assertEqual(json.loads(config.read_text()), {"abc": {"enviromentOptions": []}})

    @unittest.skipIf(yaml is None, "PyYAML is not installed")
    def test_lutris_and_bottles(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "game.yml"
            config.write_text(yaml.safe_dump({"game": {"exe": "x.exe"}}))
            game = Game("lutris:1", "L", "Lutris", root, app_id="1", config_path=config)
            manager = LutrisLaunchManager(root / "lutris.json")
            manager.apply(game, "dxgi.dll", (), True, FSR4)
            self.assertEqual(yaml.safe_load(config.read_text())["system"]["env"]["PROTON_FSR4_UPGRADE"], "1")
            manager.remove(game)
            self.assertEqual(yaml.safe_load(config.read_text()), {"game": {"exe": "x.exe"}})

            bottle = root / "bottle.yml"
            bottle.write_text(yaml.safe_dump({"Name": "B", "External_Programs": {"p": {"name": "P"}}}))
            game = Game("bottles:B:p", "P", "Bottles", root, app_id="p", config_path=bottle, bottle="B", program="P")
            manager = BottlesLaunchManager(root / "bottles.json")
            manager.apply(game, "dxgi.dll", (), False, {"PROTON_DLSS_UPGRADE": "1"})
            self.assertEqual(yaml.safe_load(bottle.read_text())["Environment_Variables"], {"PROTON_DLSS_UPGRADE": "1"})
            manager.remove(game)
            self.assertNotIn("Environment_Variables", yaml.safe_load(bottle.read_text()))


if __name__ == "__main__":
    unittest.main()
