import tempfile
import unittest
from pathlib import Path

from shaderdeck.discovery import bottles_install_root, discover_bottles
from shaderdeck.launchers import LaunchManager, LaunchOptionConflict
from shaderdeck.launchers.bottles import BottlesLaunchManager, bottles_cli
from shaderdeck.models import Game
from shaderdeck.status import launch_view

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ" + b"x" * 62)
    return path


class InstallRootTests(unittest.TestCase):
    def test_climbs_to_the_folder_below_a_container(self):
        cases = {
            "/b/drive_c/Program Files/Foo/bin/x64/foo.exe": "/b/drive_c/Program Files/Foo",
            "/b/drive_c/Program Files (x86)/Steam/steamapps/common/Bar/Bar.exe":
                "/b/drive_c/Program Files (x86)/Steam/steamapps/common/Bar",
            "/b/drive_c/Program Files/Epic Games/Baz/Baz.exe": "/b/drive_c/Program Files/Epic Games/Baz",
            "/mnt/x/Proj/Binaries/Win64/Proj-Win64-Shipping.exe": "/mnt/x",
            "/mnt/x/game.exe": "/mnt/x",
        }
        for exe, root in cases.items():
            self.assertEqual(bottles_install_root(Path(exe)), Path(root), exe)


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class BottlesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "bottles"
        self.bottle = self.root / "bottles/Gaming"
        self.exe = _exe(self.bottle / "drive_c/Program Files/Some Game/bin/game.exe")
        self.other = _exe(self.bottle / "drive_c/Program Files/Other/other.exe")
        self.config = self.bottle / "bottle.yml"
        self.original = {
            "Name": "Gaming",
            "Arch": "win64",
            "DLL_Overrides": {"d3d9": "b"},
            "Environment_Variables": {"DXVK_HUD": "fps"},
            "External_Programs": {
                "id-1": {"name": "Some Game", "path": str(self.exe), "arguments": "-windowed", "id": "id-1"},
                "id-2": {"name": "Other", "path": str(self.other), "arguments": "", "id": "id-2"},
                "id-3": {"name": "Gone", "path": str(self.bottle / "missing.exe"), "id": "id-3"},
                "id-4": {"name": "Removed", "path": str(self.other), "removed": True, "id": "id-4"},
            },
        }
        self.config.write_text(yaml.safe_dump(self.original, sort_keys=False))
        self.manager = BottlesLaunchManager(Path(self.temp.name) / "state.json")

    def tearDown(self):
        self.temp.cleanup()

    def games(self):
        return {game.app_id: game for game in discover_bottles([self.root])}

    def document(self):
        return yaml.safe_load(self.config.read_text())

    def test_discovers_programs_with_their_bottle(self):
        games = self.games()
        self.assertEqual(set(games), {"id-1", "id-2"})
        game = games["id-1"]
        self.assertEqual(game.store, "Bottles")
        self.assertEqual(game.name, "Some Game")
        self.assertEqual(game.id, "bottles:Gaming:id-1")
        self.assertEqual(game.executable, self.exe.resolve())
        self.assertEqual(game.install_dir, (self.bottle / "drive_c/Program Files/Some Game").resolve())
        self.assertEqual(game.prefix, self.bottle.resolve())
        self.assertEqual((game.bottle, game.program), ("Gaming", "Some Game"))
        self.assertEqual(game.config_path, self.config.resolve())

    def test_custom_location_bottle_from_the_library(self):
        elsewhere = Path(self.temp.name) / "elsewhere/Custom"
        exe = _exe(elsewhere / "drive_c/Games/Thing/thing.exe")
        (elsewhere / "bottle.yml").write_text(yaml.safe_dump({
            "Name": "Custom", "External_Programs": {"x": {"name": "Thing", "path": str(exe)}},
        }))
        (self.root / "library.yml").write_text(yaml.safe_dump({
            "lib": {"id": "x", "name": "Thing", "bottle": {"name": "Custom", "path": str(elsewhere)}},
        }))
        self.assertIn("x", self.games())

    def test_launch_command(self):
        game = self.games()["id-1"]
        self.assertEqual(bottles_cli(game), ["bottles-cli", "run", "-b", "Gaming", "-p", "Some Game"])
        game.config_path = Path.home() / ".var/app/com.usebottles.bottles/data/bottles/bottles/Gaming/bottle.yml"
        self.assertEqual(bottles_cli(game)[:4], ["flatpak", "run", "--command=bottles-cli", "com.usebottles.bottles"])
        self.assertIsNone(bottles_cli(Game("steam:1", "X", "Steam", self.root)))

    def test_apply_and_remove_round_trip(self):
        game = self.games()["id-1"]
        self.manager.apply(game, "dxgi.dll,dinput8.dll", ("-insecure",))
        document = self.document()
        self.assertEqual(document["DLL_Overrides"], {"d3d9": "b", "dxgi": "n,b", "dinput8": "n,b"})
        self.assertEqual(document["Environment_Variables"]["PROTON_ENABLE_HDR"], "1")
        self.assertEqual(document["External_Programs"]["id-1"]["arguments"], "-windowed -insecure")
        self.assertEqual(document["External_Programs"]["id-2"]["arguments"], "")
        self.assertEqual(self.manager.status(game).state, "configured")
        self.assertIn("dxgi=n,b", self.manager.status(game).current)
        self.manager.remove(game)
        self.assertEqual(self.document(), self.original)

    def test_bottle_without_overrides_gets_them_removed_again(self):
        del self.original["DLL_Overrides"], self.original["Environment_Variables"]
        self.config.write_text(yaml.safe_dump(self.original, sort_keys=False))
        game = self.games()["id-1"]
        self.manager.apply(game, "dxgi.dll")
        self.manager.remove(game)
        self.assertEqual(self.document(), self.original)

    def test_two_games_in_one_bottle_share_the_overrides(self):
        games = self.games()
        first, second = games["id-1"], games["id-2"]
        self.manager.apply(first, "dxgi.dll")
        self.manager.apply(second, "dxgi.dll,dinput8.dll")
        self.manager.remove(first)
        document = self.document()
        self.assertEqual(document["DLL_Overrides"]["dxgi"], "n,b")
        self.assertEqual(document["Environment_Variables"]["PROTON_ENABLE_HDR"], "1")
        self.assertEqual(self.manager.status(second).state, "configured")
        self.manager.remove(second)
        self.assertEqual(self.document(), self.original)

    def test_two_games_removed_in_the_other_order(self):
        games = self.games()
        self.manager.apply(games["id-1"], "dxgi.dll")
        self.manager.apply(games["id-2"], "dxgi.dll")
        self.manager.remove(games["id-2"])
        self.assertEqual(self.manager.status(games["id-1"]).state, "configured")
        self.manager.remove(games["id-1"])
        self.assertEqual(self.document(), self.original)

    def test_conflicts_are_left_alone(self):
        game = self.games()["id-1"]
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(game, "d3d9.dll")
        self.original["Environment_Variables"]["WINEDLLOVERRIDES"] = "dxgi=b"
        self.config.write_text(yaml.safe_dump(self.original, sort_keys=False))
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(game, "dxgi.dll")
        self.assertEqual(self.document(), self.original)

    def test_program_removed_from_bottle_is_unavailable(self):
        game = self.games()["id-1"]
        del self.original["External_Programs"]["id-1"]
        self.config.write_text(yaml.safe_dump(self.original, sort_keys=False))
        self.assertEqual(self.manager.status(game).state, "unavailable")

    def test_launch_manager_and_bottle_wide_note(self):
        game = self.games()["id-1"]
        manager = LaunchManager(Path(self.temp.name))
        self.assertEqual(manager.display_name(game), "Bottles")
        status = manager.status(game)
        self.assertEqual(status.state, "not-configured")
        view = launch_view(game, status, "Bottles", "dxgi.dll", (), True)
        self.assertIn("every program in the “Gaming” bottle", view.subtitle)


if __name__ == "__main__":
    unittest.main()
