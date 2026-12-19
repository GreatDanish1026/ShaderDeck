import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from shaderdeck.discovery import (
    detect_engine, discover_heroic, discover_lutris, discover_steam, executable_labels,
    executable_score, find_steam_cover, find_windows_executables,
    has_native_linux_executable, is_steam_non_game, parse_appmanifest, steam_library_paths,
)


def _exe(path: Path, size: int = 64) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_parse_manifest_and_discover_custom_library(self):
        root = self.root / "Steam"
        other = self.root / "Games"
        (root / "steamapps").mkdir(parents=True)
        (root / "steamapps/libraryfolders.vdf").write_text(
            f'"libraryfolders" {{ "0" {{ "path" "{root}" }} "1" {{ "path" "{other}" }} }}'
        )
        steamapps = other / "steamapps"
        steamapps.mkdir(parents=True)
        (steamapps / "appmanifest_123.acf").write_text(
            '"AppState" { "appid" "123" "name" "Test Game" "installdir" "TestGame" }'
        )
        shipping = _exe(steamapps / "common/TestGame/Game/Binaries/Win64/TestGame-Win64-Shipping.exe")
        _exe(steamapps / "common/TestGame/CrashReporter.exe", 10_000)
        self.assertIn(other, steam_library_paths(root))
        games = discover_steam([root])
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].name, "Test Game")
        self.assertEqual(games[0].executable, shipping)
        self.assertEqual(games[0].app_id, "123")

    def test_symlinked_steam_roots_are_scanned_once(self):
        root = self.root / "Steam"
        steamapps = root / "steamapps"
        steamapps.mkdir(parents=True)
        (steamapps / "appmanifest_7.acf").write_text(
            '"AppState" { "appid" "7" "name" "Linked" "installdir" "Linked" }'
        )
        executable = _exe(steamapps / "common/Linked/Linked.exe")
        alias = self.root / "alias"
        alias.symlink_to(root)
        games = discover_steam([alias, root])
        self.assertEqual([game.id for game in games], ["steam:7"])
        self.assertEqual(games[0].executable, executable.resolve())

    def test_wine_system_folders_are_pruned(self):
        prefix = self.root / "pfx"
        _exe(prefix / "drive_c/windows/system32/notepad.exe")
        game = _exe(prefix / "drive_c/Games/Example/Example.exe")
        self.assertEqual(find_windows_executables(prefix), [game])

    def test_shipping_executable_outranks_helper(self):
        root = self.root / "game"
        shipping = _exe(root / "Binaries/Win64/Example-Win64-Shipping.exe", 64)
        helper = _exe(root / "launcher-helper.exe", 10_000_000)
        self.assertGreater(executable_score(shipping, root), executable_score(helper, root))

    def test_executable_labels_keep_the_filename_visible(self):
        paths = [
            self.root / "Build/Final/BioshockHD.exe",
            self.root / "Tools/Launcher.exe",
        ]
        self.assertEqual(executable_labels(paths), ["BioshockHD.exe", "Launcher.exe"])

    def test_duplicate_executable_labels_include_parent_folder(self):
        paths = [self.root / "Win32/Game.exe", self.root / "Win64/Game.exe"]
        self.assertEqual(executable_labels(paths), ["Game.exe — Win32", "Game.exe — Win64"])

    def test_steam_uses_modern_cached_library_capsule(self):
        root = self.root / "Steam"
        steamapps = root / "steamapps"
        install_dir = steamapps / "common/TestGame"
        install_dir.mkdir(parents=True)
        (steamapps / "appmanifest_123.acf").write_text(
            '"AppState" { "appid" "123" "name" "Test Game" "installdir" "TestGame" }'
        )
        cover = root / "appcache/librarycache/123/hash/library_capsule.jpg"
        cover.parent.mkdir(parents=True)
        cover.write_bytes(b"cover")

        self.assertEqual(find_steam_cover(root, "123"), cover)
        self.assertEqual(discover_steam([root])[0].cover_url, cover.as_uri())

    def test_custom_steam_grid_cover_takes_precedence(self):
        root = self.root / "Steam"
        custom = root / "userdata/1/config/grid/123p.png"
        cached = root / "appcache/librarycache/123/hash/library_capsule.jpg"
        custom.parent.mkdir(parents=True)
        cached.parent.mkdir(parents=True)
        custom.write_bytes(b"custom")
        cached.write_bytes(b"cached")
        self.assertEqual(find_steam_cover(root, "123"), custom)

    def test_heroic_nested_installed_schema(self):
        install_dir = self.root / "HeroicGame"
        executable = _exe(install_dir / "HeroicGame.exe")
        installed = self.root / "installed.json"
        installed.write_text(json.dumps({
            "installed": [{"appName": "heroic-id", "title": "Heroic Game", "install_path": str(install_dir)}]
        }))
        games = discover_heroic([installed])
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].name, "Heroic Game")
        self.assertEqual(games[0].executable, executable)

    def test_manifest_missing_is_empty(self):
        self.assertEqual(parse_appmanifest(self.root / "missing.acf"), {})

    def test_steam_runtimes_are_excluded(self):
        self.assertTrue(is_steam_non_game("Proton Experimental"))
        self.assertTrue(is_steam_non_game("Proton 9.0 (Beta)"))
        self.assertTrue(is_steam_non_game("Steam Linux Runtime 3.0 (sniper)"))
        self.assertTrue(is_steam_non_game("Steamworks Common Redistributables", "228980"))
        self.assertFalse(is_steam_non_game("Portal 2"))

    def test_unreal_engine_detection(self):
        root = self.root / "UnrealGame"
        executable = _exe(root / "Game/Binaries/Win64/Game-Win64-Shipping.exe")
        self.assertEqual(detect_engine(root, [executable]), "Unreal Engine 4/5")

    def test_unity_engine_detection(self):
        root = self.root / "UnityGame"
        _exe(root / "UnityPlayer.dll")
        executable = _exe(root / "UnityGame.exe")
        self.assertEqual(detect_engine(root, [executable]), "Unity")

    def test_source_one_detection_excludes_source_two(self):
        source_one = self.root / "SourceOne"
        _exe(source_one / "bin/engine.dll")
        _exe(source_one / "game/gameinfo.txt")
        self.assertEqual(detect_engine(source_one), "Source Engine 1")

        source_two = self.root / "SourceTwo"
        _exe(source_two / "game/bin/win64/engine2.dll")
        _exe(source_two / "game/gameinfo.gi")
        self.assertIsNone(detect_engine(source_two))

    def test_native_linux_entry_point_is_recognized(self):
        entry = self.root / "StageTour"
        entry.write_bytes(b"\x7fELF" + b"x" * 20)
        os.chmod(entry, 0o755)
        self.assertTrue(has_native_linux_executable(self.root))

    def test_wine_runtime_symlinks_are_not_game_executables(self):
        runtime = _exe(self.root / "runtime/regedit.exe")
        prefix = self.root / "prefix"
        target = prefix / "drive_c/windows/regedit.exe"
        target.parent.mkdir(parents=True)
        target.symlink_to(runtime)
        _exe(prefix / "drive_c/windows/winhelp.exe")
        self.assertEqual(find_windows_executables(prefix), [])

    def test_lutris_service_shortcut_does_not_select_shared_launcher(self):
        prefix = self.root / "prefix"
        _exe(prefix / "drive_c/Program Files (x86)/Ubisoft/Ubisoft Game Launcher/upc.exe")
        database = self.root / "pga.db"
        connection = sqlite3.connect(database)
        connection.execute(
            "CREATE TABLE games (id INTEGER, name TEXT, directory TEXT, service TEXT, slug TEXT)"
        )
        connection.execute(
            "INSERT INTO games VALUES (1, 'Motorfest', ?, 'ubisoft', 'motorfest')",
            (str(prefix),),
        )
        connection.commit()
        connection.close()
        game = discover_lutris(database)[0]
        self.assertIsNone(game.executable)
        self.assertEqual(game.executables, [])
        self.assertEqual(game.app_id, "1")
