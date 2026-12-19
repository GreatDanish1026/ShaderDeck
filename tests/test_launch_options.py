import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from shaderdeck.launchers.steam import (
    LaunchOptionConflict, SteamLaunchOptionManager, build_launch_options,
    read_launch_options,
)
from shaderdeck.models import Game


VDF = '''"UserLocalConfigStore"
{
    "Software"
    {
        "Valve"
        {
            "Steam"
            {
                "apps"
                {
                    "123"
                    {
                        "LastPlayed" "1"
                        "LaunchOptions" "gamemoderun %command% -foo"
                    }
                }
            }
        }
    }
}
'''


class LaunchOptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = self.root / "localconfig.vdf"
        self.config.write_text(VDF)
        self.game = Game("steam:123", "Test", "Steam", self.root, app_id="123")
        self.manager = SteamLaunchOptionManager(self.root / "state.json", [self.config])

    def tearDown(self):
        self.temp.cleanup()

    def test_reads_and_preserves_existing_arguments(self):
        os.chmod(self.config, 0o640)
        self.assertEqual(read_launch_options(self.config, "123"), (True, "gamemoderun %command% -foo"))
        record = self.manager.apply(self.game, "dxgi.dll")
        expected = 'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="dxgi=n,b" gamemoderun %command% -foo'
        self.assertEqual(record.applied, expected)
        self.assertEqual(read_launch_options(self.config, "123")[1], expected)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o640)
        self.assertTrue(self.config.with_name("localconfig.vdf.shaderdeck-backup").exists())

    def test_remove_restores_exact_original(self):
        self.manager.apply(self.game, "dxgi.dll")
        self.manager.remove(self.game)
        self.assertEqual(read_launch_options(self.config, "123")[1], "gamemoderun %command% -foo")
        self.assertNotIn(self.game.id, json.loads((self.root / "state.json").read_text())["games"])

    def test_missing_key_is_inserted_then_removed(self):
        self.config.write_text(VDF.replace('                        "LaunchOptions" "gamemoderun %command% -foo"\n', ""))
        self.manager.apply(self.game, "d3d11.dll")
        self.assertEqual(
            read_launch_options(self.config, "123")[1],
            'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="d3d11=n,b" %command%',
        )
        self.manager.remove(self.game)
        self.assertEqual(read_launch_options(self.config, "123"), (True, None))

    def test_missing_app_block_is_inserted(self):
        self.config.write_text(VDF.replace('''                    "123"
                    {
                        "LastPlayed" "1"
                        "LaunchOptions" "gamemoderun %command% -foo"
                    }
''', ""))
        self.manager.apply(self.game, "dxgi.dll")
        self.assertEqual(
            read_launch_options(self.config, "123")[1],
            'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="dxgi=n,b" %command%',
        )

    def test_external_edit_refuses_update_and_remove(self):
        self.manager.apply(self.game, "dxgi.dll")
        text = self.config.read_text()
        self.config.write_text(text.replace("gamemoderun %command% -foo", "changed %command%"))
        changed = self.config.read_text()
        with self.assertRaises(LaunchOptionConflict):
            self.manager.apply(self.game, "d3d11.dll")
        with self.assertRaises(LaunchOptionConflict):
            self.manager.remove(self.game)
        self.assertEqual(self.config.read_text(), changed)
        self.assertEqual(self.manager.status(self.game).state, "changed")

    def test_existing_override_is_not_clobbered(self):
        with self.assertRaises(LaunchOptionConflict):
            build_launch_options('WINEDLLOVERRIDES="foo=n" %command%', "dxgi.dll")

    def test_several_dlls(self):
        self.assertEqual(
            build_launch_options("", "dxgi.dll, dinput8.dll,DXGI.dll"),
            'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="dxgi,dinput8=n,b" %command%',
        )

    def test_arguments_without_command_are_kept(self):
        self.assertEqual(
            build_launch_options("-novid", "d3d9.dll"),
            'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="d3d9=n,b" %command% -novid',
        )

    def test_existing_hdr_flags_are_not_duplicated(self):
        self.assertEqual(
            build_launch_options(
                "PROTON_ENABLE_HDR=1 PROTON_ENABLE_WAYLAND=1 %command%", "dxgi.dll",
            ),
            'WINEDLLOVERRIDES="dxgi=n,b" PROTON_ENABLE_HDR=1 PROTON_ENABLE_WAYLAND=1 %command%',
        )

    def test_conflicting_hdr_flag_is_not_overwritten(self):
        with self.assertRaisesRegex(LaunchOptionConflict, "PROTON_ENABLE_HDR=0"):
            build_launch_options("PROTON_ENABLE_HDR=0 %command%", "dxgi.dll")

    def test_source_argument_is_added_once_and_recorded(self):
        expected = 'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="d3d9=n,b" gamemoderun %command% -foo -insecure'
        self.assertEqual(
            build_launch_options("gamemoderun %command% -foo", "d3d9.dll", ("-insecure",)),
            expected,
        )
        self.assertEqual(
            build_launch_options("gamemoderun %command% -insecure", "d3d9.dll", ("-insecure",)),
            'PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1 WINEDLLOVERRIDES="d3d9=n,b" gamemoderun %command% -insecure',
        )
        record = self.manager.apply(self.game, "d3d9.dll", ("-insecure",))
        self.assertEqual(record.arguments, ("-insecure",))
        self.assertEqual(self.manager.status(self.game).record.arguments, ("-insecure",))
        updated = self.manager.apply(self.game, "d3d9.dll")
        self.assertEqual(updated.arguments, ())
        self.assertNotIn("-insecure", read_launch_options(self.config, "123")[1])

    def test_quotes_and_backslashes_round_trip(self):
        value = r'path="C:\\Games\\A B" %command%'
        text = self.config.read_text()
        from shaderdeck.launchers.steam import _set_launch_options
        self.config.write_text(_set_launch_options(text, "123", value))
        self.assertEqual(read_launch_options(self.config, "123")[1], value)

    def test_newest_config_containing_app_is_selected(self):
        second = self.root / "other.vdf"
        second.write_text(VDF.replace('"123"', '"999"', 1))
        now = time.time()
        second.touch()
        self.config.touch()
        manager = SteamLaunchOptionManager(self.root / "other-state.json", [second, self.config])
        self.assertEqual(manager.apply(self.game, "dxgi.dll").config_path, str(self.config))

    def test_non_steam_game_is_unsupported(self):
        game = Game("custom:x", "Custom", "Custom", self.root)
        self.assertEqual(self.manager.status(game).state, "unsupported")


if __name__ == "__main__":
    unittest.main()


class SteamRevertTests(unittest.TestCase):
    """Steam rewrites localconfig.vdf on exit, undoing edits made while it ran."""

    setUp = LaunchOptionTests.setUp
    tearDown = LaunchOptionTests.tearDown

    def _revert(self):
        text = self.config.read_text()
        record = self.manager.status(self.game).record
        self.config.write_text(text.replace(record.applied.replace('"', '\\"'), "gamemoderun %command% -foo"))

    def test_reverted_options_are_reported_and_can_be_reapplied(self):
        self.manager.apply(self.game, "dxgi.dll")
        self._revert()
        self.assertEqual(self.manager.status(self.game).state, "reverted")
        record = self.manager.apply(self.game, "dxgi.dll")
        self.assertEqual(read_launch_options(self.config, "123")[1], record.applied)
        self.assertEqual(self.manager.status(self.game).state, "configured")

    def test_removing_reverted_options_only_forgets_the_record(self):
        self.manager.apply(self.game, "dxgi.dll")
        self._revert()
        self.manager.remove(self.game)
        self.assertEqual(self.manager.status(self.game).state, "not-configured")
        self.assertEqual(read_launch_options(self.config, "123")[1], "gamemoderun %command% -foo")

    def test_hdr_can_be_left_out(self):
        self.assertEqual(
            build_launch_options("%command%", "dxgi.dll", hdr=False),
            'WINEDLLOVERRIDES="dxgi=n,b" %command%',
        )
