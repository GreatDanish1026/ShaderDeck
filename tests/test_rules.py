import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from shaderdeck import net
from shaderdeck.installer import Installer, InstallStore
from shaderdeck.models import Game, RenoDxMod
from shaderdeck.rules import (
    RuleSet, RulesService, detect_unreal_major, parse_unity_upgrades, parse_unreal_upgrades, rule_key,
)
from test_installer import _archive, _pe

MANIFEST = {
    "blacklist": ["Wallpaper Engine"],
    "blacklistPrefixes": ["Ubisoft"],
    "installWarnings": {"The Sinking City 2": {"renodx": "RenoDX is not recommended."}},
    "gameNotes": {"Days Gone": {"notes": "Use native resolution.", "notesUrl": "https://example.com/n"}},
    "nativeHdrGames": ["Native Game"],
    "installPathOverrides": {"Cyberpunk 2077": "bin\\x64", "Escape": "..\\outside"},
    "graphicsApiOverrides": {"Old Game": "DX9", "Weird": "DX13"},
    "dllNameOverrides": {"Morrowind": {"reshade": "opengl32.dll"}, "Hooked": {"reshade": "dinput8.dll"}},
    "ueExtendedCompatibility": {"Native Compat": {"hdr": False, "lut": False}},
    "renodxIniOverrides": {"Stellar Blade™": {"Set_Path": "1"}, "Bad": {"Key": "x;rm"}},
    "forceExternalOnly": {"Max Payne 3": {"url": "https://www.nexusmods.com/x", "label": "Get on Nexus"}},
    "noAddonReShadeGames": ["HELLDIVERS™ 2"],
    "engineHintOverrides": {"Hinted": "Unreal Engine 4.27"},
}
RENODX = [
    {"name": "Cyberpunk 2077", "status": "Done", "author": "a", "snapshotUrl": "https://x/renodx-cp.addon64",
     "nexusUrl": "https://www.nexusmods.com/cp", "notes": "Read the pins."},
    {"name": "Nexus Only", "status": "WIP", "author": "b", "snapshotUrl": None, "nexusUrl": "https://www.nexusmods.com/n"},
    {"name": "Bad Url", "status": "Done", "snapshotUrl": "https://x/page.html"},
]
UNREAL = [
    {"Name": "Native Game", "Method": "native", "Upgrades": None},
    {"Name": "Ini Game", "Method": "ini", "Upgrades": None},
    {"Name": "Upgrade Game", "Method": "upgrade", "Upgrades": "`B8G8R8A8_TYPELESS` `Output Size`"},
]
UNITY = [{"Name": "Unity Game", "Upgrades": "`Use_Swapchain_Proxy` `1` `Swapchain_Encoding` `0`"}]


def rules(**extra):
    return RuleSet({"manifest": {**MANIFEST, **extra}, "renodx": RENODX, "unreal": UNREAL, "unity": UNITY,
                    "source": []}, "test")


class ParsingTests(unittest.TestCase):
    def test_rule_key_keeps_edition_words(self):
        self.assertNotEqual(rule_key("The Sinking City Remastered"), rule_key("The Sinking City"))
        self.assertEqual(rule_key("Stellar Blade™"), rule_key("Stellar Blade"))

    def test_upgrade_strings(self):
        self.assertEqual(parse_unreal_upgrades("`B8G8R8A8_TYPELESS` `Output Ratio`"), {"Upgrade_B8G8R8A8_TYPELESS": "2"})
        self.assertEqual(parse_unreal_upgrades("`Proxy_Revert_State` `0` `Upgrade_UseSCRGB` `1`"),
                         {"Proxy_Revert_State": "0", "Upgrade_UseSCRGB": "1"})
        self.assertEqual(parse_unreal_upgrades("SDR to HDR, no backticks"), {})
        self.assertEqual(parse_unity_upgrades("`Upgrade_R11G11B10_FLOAT` `Any Size` `Use_Resource_Cloning`"),
                         {"Upgrade_R11G11B10_FLOAT": "3", "Use_Resource_Cloning": ""})

    def test_lookup(self):
        ruleset = rules()
        self.assertEqual(ruleset.lookup("The Sinking City 2").warnings, {"renodx": "RenoDX is not recommended."})
        self.assertEqual(ruleset.lookup("The Sinking City").warnings, {})
        cyberpunk = ruleset.lookup("Cyberpunk 2077")
        self.assertEqual(cyberpunk.install_dir, PurePosixPath("bin/x64"))
        self.assertEqual(cyberpunk.renodx.page_url, "https://www.nexusmods.com/cp")
        self.assertIn("Read the pins.", [note.text for note in cyberpunk.notes_for("renodx")])
        self.assertIsNone(ruleset.lookup("Escape").install_dir)
        self.assertEqual(ruleset.lookup("Old Game").proxy, "d3d9.dll")
        self.assertIsNone(ruleset.lookup("Weird").proxy)
        self.assertEqual(ruleset.lookup("Morrowind").proxy, "opengl32.dll")
        self.assertIsNone(ruleset.lookup("Hooked").proxy)
        self.assertEqual(ruleset.lookup("Stellar Blade").renodx_ini, {"Set_Path": "1"})
        self.assertEqual(ruleset.lookup("Bad").renodx_ini, {})
        self.assertEqual(ruleset.lookup("Max Payne 3").external.url, "https://www.nexusmods.com/x")
        self.assertIn("reshade", ruleset.lookup("HELLDIVERS 2").warnings)
        self.assertTrue(ruleset.lookup("Native Game").native_hdr)
        self.assertEqual(ruleset.lookup("Days Gone").notes_for("renodx")[0].url, "https://example.com/n")
        self.assertEqual(ruleset.lookup("Unity Game").unity_upgrades, {"Use_Swapchain_Proxy": "1", "Swapchain_Encoding": "0"})

    def test_blacklist(self):
        ruleset = rules()
        self.assertTrue(ruleset.is_blacklisted("Ubisoft Connect"))
        self.assertTrue(ruleset.is_blacklisted("Wallpaper Engine"))
        self.assertFalse(ruleset.is_blacklisted("Cyberpunk 2077"))

    def test_malformed_documents_are_ignored(self):
        ruleset = RuleSet({"manifest": ["not", "a", "dict"], "renodx": {"x": 1}, "unreal": "x", "unity": None})
        self.assertEqual(ruleset.lookup("Anything").warnings, {})
        self.assertFalse(ruleset.is_blacklisted("Anything"))

    def test_merge_adds_database_mods_and_fills_links(self):
        merged = rules().merge_renodx([RenoDxMod("Cyberpunk 2077", None, "working", "wiki")])
        by_name = {mod.name: mod for mod in merged}
        self.assertEqual(by_name["Cyberpunk 2077"].url, "https://x/renodx-cp.addon64")
        self.assertEqual(by_name["Cyberpunk 2077"].maintainer, "wiki")
        self.assertEqual(by_name["Nexus Only"].source_url, "https://www.nexusmods.com/n")
        self.assertIsNone(by_name["Nexus Only"].url)
        self.assertNotIn("Bad Url", by_name)

    def test_bundled_snapshot_is_the_manifest_only(self):
        current = RulesService(remote=False).current
        self.assertTrue(current.is_blacklisted("Ubisoft Connect"))
        self.assertEqual(len(current.renodx), 0)  # rhi-repo has no license: never bundled


class UnrealTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def install(self, name, build_version=None):
        prefix = self.root / name / "prefix"
        (prefix / "drive_c/users/steamuser").mkdir(parents=True)
        game_dir = self.root / name / "game"
        exe = _pe(game_dir / "Proj/Binaries/Win64/Proj-Win64-Shipping.exe")
        if build_version:
            (game_dir / "Engine/Build").mkdir(parents=True)
            (game_dir / "Engine/Build/Build.version").write_text(json.dumps({"MajorVersion": build_version}))
        game = Game(f"steam:{name}", name, "Steam", game_dir, exe, prefix=prefix, executables=[exe])
        installer = Installer(self.root / "cache", InstallStore(self.root / name / "state.json"),
                              SimpleNamespace(current=rules()))
        installer.install_reshade(game, archive=_archive(self.root / f"{name}.exe"), version="6.9.0")
        addon = self.root / name / "renodx-ue-extended.addon64"
        addon.write_bytes(b"ue")
        installer.install_renodx_file(game, RenoDxMod("UE Extended (generic)", None), addon)
        engine = prefix / "drive_c/users/steamuser/AppData/Local/Proj/Saved/Config/Windows/Engine.ini"
        return (exe.parent / "ReShade.ini").read_text(), engine.read_text() if engine.exists() else ""

    def test_methods(self):
        reshade, engine = self.install("Native Game")
        self.assertIn("Set_Path=0", reshade)
        self.assertNotIn("r.HDR.EnableHDROutput", engine)
        self.assertIn("r.LUT.UpdateEveryFrame=1", engine)
        reshade, engine = self.install("Ini Game")
        self.assertIn("Set_Path=0", reshade)
        self.assertIn("r.HDR.EnableHDROutput=1", engine)
        reshade, engine = self.install("Upgrade Game")
        self.assertIn("Set_Path=1", reshade)
        self.assertIn("Upgrade_B8G8R8A8_TYPELESS=1", reshade)
        self.assertEqual(reshade.count("Upgrade_B8G8R8A8_TYPELESS="), 1)
        self.assertNotIn("r.HDR.EnableHDROutput", engine)

    def test_engine_version_fallback(self):
        reshade, engine = self.install("Some UE4 Game", build_version=4)
        self.assertIn("Set_Path=1", reshade)
        self.assertNotIn("r.HDR.EnableHDROutput", engine)
        reshade, engine = self.install("Some UE5 Game", build_version=5)
        self.assertIn("Set_Path=0", reshade)
        self.assertIn("r.HDR.EnableHDROutput=1", engine)
        reshade, engine = self.install("Native Compat", build_version=5)
        self.assertEqual(engine, "")

    def test_detect_major_from_version_resource(self):
        exe = self.root / "game.exe"
        exe.write_bytes(b"MZ" + b"\0" * 100 + b"\xbd\x04\xef\xfe" + (0x00010000).to_bytes(4, "little")
                        + ((5 << 16) | 3).to_bytes(4, "little") + b"\0" * 40)
        self.assertEqual(detect_unreal_major(self.root, exe), 5)
        self.assertIsNone(detect_unreal_major(self.root / "missing", None))


class EtagServer(http.server.BaseHTTPRequestHandler):
    hits = 0
    conditional = 0

    def do_GET(self):  # noqa: N802
        type(self).hits += 1
        if self.headers.get("If-None-Match") == '"v1"':
            type(self).conditional += 1
            self.send_response(304)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("ETag", '"v1"')
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args):
        pass


class NetTests(unittest.TestCase):
    def test_etag_cache_survives_restart_and_serves_stale(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), EtagServer)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/doc"
        with tempfile.TemporaryDirectory() as temporary:
            try:
                net.configure(Path(temporary))
                self.assertEqual(net.fetch_json(url), {"ok": True})
                net.configure(Path(temporary))  # a new launch reloads the index from disk
                self.assertEqual(net.fetch_json(url), {"ok": True})
                self.assertEqual(EtagServer.conditional, 1)
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(net.fetch_json(url), {"ok": True})  # offline: last good copy
            net.configure(None)


if __name__ == "__main__":
    unittest.main()


class RulesExecutableTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        self.root = Path("/games/Cyberpunk 2077")
        self.exes = [self.root / "REDprelauncher.exe", self.root / "bin/x64/Cyberpunk2077.exe",
                     self.root / "bin/x64/REDEngineErrorReporter.exe", self.root / "bin/x64/CrashReporter/CrashReporter.exe"]

    def pick(self, current=None, **values):
        from pathlib import PurePosixPath
        from shaderdeck.rules import GameRules, rules_executable
        if "install_dir" in values:
            values["install_dir"] = PurePosixPath(values["install_dir"])
        return rules_executable(GameRules(**values), self.root, self.exes, current)

    def test_no_rule(self):
        self.assertEqual(self.pick(), (None, False))

    def test_folder_follows_discovery_order_case_insensitively(self):
        self.assertEqual(self.pick(install_dir="BIN/x64"), (self.exes[1], True))

    def test_folder_keeps_current_executable_inside_it(self):
        self.assertEqual(self.pick(self.exes[2], install_dir="bin/x64"), (self.exes[2], True))

    def test_folder_replaces_current_executable_outside_it(self):
        self.assertEqual(self.pick(self.exes[0], install_dir="bin/x64"), (self.exes[1], True))

    def test_launch_exe_by_name(self):
        self.assertEqual(self.pick(launch_exe="cyberpunk2077.EXE"), (self.exes[1], True))

    def test_folder_and_name_together(self):
        self.assertEqual(self.pick(install_dir="bin/x64", launch_exe="REDEngineErrorReporter.exe"), (self.exes[2], True))

    def test_missing_target(self):
        self.assertEqual(self.pick(install_dir="bin/x86"), (None, True))
        self.assertEqual(self.pick(launch_exe="Other.exe"), (None, True))


class LegacyNoteTests(unittest.TestCase):
    def test_pinned_reshade_replaces_rhis_own_note(self):
        ruleset = rules(
            legacyReShadeVersions={"Max Payne 3": "6.4.1"},
            reshadeGameInfo={"Max Payne 3": {"notes": "Set automatically in Overrides."},
                             "Other Game": {"notes": "Keep me."}},
        )
        texts = [note.text for note in ruleset.lookup("Max Payne 3").notes_for("reshade")]
        self.assertEqual(len(texts), 1)
        self.assertIn("6.4.1", texts[0])
        self.assertEqual([n.text for n in ruleset.lookup("Other Game").notes_for("reshade")], ["Keep me."])


class RateLimitTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(net.parse_rate_limit({"resources": {"core": {"remaining": 4990, "limit": 5000}}}), (4990, 5000))
        for bad in ({}, [], {"resources": {"core": {"remaining": "x", "limit": 60}}}):
            with self.assertRaises(ValueError):
                net.parse_rate_limit(bad)


class ConfigFolderTests(unittest.TestCase):
    def test_explicit_folders_win(self):
        from unittest import mock
        from shaderdeck import config
        with mock.patch.dict("os.environ", {"SHADERDECK_DATA_DIR": "/sandbox/data", "SHADERDECK_CACHE_DIR": "/sandbox/cache",
                                            "XDG_DATA_HOME": "/elsewhere", "FLATPAK_ID": "x"}):
            self.assertEqual(config.data_dir(), Path("/sandbox/data"))
            self.assertEqual(config.cache_dir(), Path("/sandbox/cache"))
