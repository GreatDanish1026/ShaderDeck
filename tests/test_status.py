import unittest
from pathlib import Path

from shaderdeck.launchers.base import LaunchStatus
from shaderdeck.launchers.steam import LaunchOptionRecord
from shaderdeck.models import Game, GameInstall, InstallHealth, ManagedFileIssue, RenoDxMod
from shaderdeck.reshade_channels import NightlyBuild
from shaderdeck.status import (
    ModMatch, health_view, launch_view, next_repair_component, renodx_view, reshade_view,
)


class FakeExe(type(Path())):
    def exists(self):
        return True


def game(**kwargs):
    values = dict(id="steam:1", name="Game", store="Steam", install_dir=Path("/g"),
                  executable=FakeExe("/g/game.exe"), app_id="1")
    values.update(kwargs)
    return Game(**values)


def installed(**kwargs):
    values = dict(game_id="steam:1", game_name="Game", executable="/g/game.exe",
                  reshade_version="6.9.0", reshade_release="6.9.0")
    values.update(kwargs)
    return GameInstall(**values)


class ReShadeViewTests(unittest.TestCase):
    def test_not_installed_offers_install_for_selected_channel(self):
        view = reshade_view(game(), None, None, "nightly", "6.9.1", None, "dxgi.dll")
        self.assertEqual((view.badge, view.action, view.action_enabled), ("Not installed", "Install Nightly", True))

    def test_priority_repair_then_target_then_channel_then_update(self):
        broken = InstallHealth(1, (ManagedFileIssue(Path("/g/dxgi.dll"), "reshade", "missing"),))
        self.assertEqual(reshade_view(game(), installed(), broken, "stable", "6.9.1", None, "dxgi.dll", "d3d11.dll").action, "Repair")
        self.assertEqual(reshade_view(game(), installed(), None, "nightly", "6.9.1", None, "dxgi.dll", "d3d11.dll").action, "Reinstall")
        self.assertEqual(reshade_view(game(), installed(), None, "nightly", "6.9.1", None, "dxgi.dll").action, "Switch channel")
        update = reshade_view(game(), installed(), None, "stable", "6.9.1", None, "dxgi.dll")
        self.assertEqual((update.badge, update.action), ("6.9.1 available", "Update"))
        current = reshade_view(game(), installed(), None, "stable", "6.9.0", None, "dxgi.dll")
        self.assertEqual((current.badge, current.action, current.removable), ("Installed", None, True))

    def test_nightly_update_uses_release_identity(self):
        build = NightlyBuild("abc", "Nightly abc", 1, {})
        view = reshade_view(game(), installed(reshade_channel="nightly", reshade_release="old"),
                            None, "nightly", None, build, "dxgi.dll")
        self.assertEqual(view.action, "Update")


class RenoDXViewTests(unittest.TestCase):
    def test_manual_download_and_install_with_reshade(self):
        manual = RenoDxMod("Game", None, "working", source_url="https://www.nexusmods.com/x")
        view = renodx_view(game(), None, None, ModMatch(manual, 0.9), None, True)
        self.assertEqual((view.badge, view.action), ("Manual download", "Get add-on…"))
        direct = RenoDxMod("Game", "https://x/renodx.addon64", "working")
        view = renodx_view(game(), None, None, ModMatch(direct, 1.0), None, True)
        self.assertEqual(view.action, "Install with ReShade")
        view = renodx_view(game(), installed(), None, ModMatch(direct, 1.0), None, True)
        self.assertEqual(view.action, "Install")

    def test_update_detected_from_release_fingerprint(self):
        direct = RenoDxMod("Game", "https://x/renodx.addon64", "working")
        install = installed(renodx_name="Game", renodx_url=direct.url, renodx_release="a")
        self.assertEqual(renodx_view(game(), install, None, ModMatch(direct), "b", True).action, "Update")
        self.assertIsNone(renodx_view(game(), install, None, ModMatch(direct), "a", True).action)

    def test_loading_and_no_match(self):
        self.assertEqual(renodx_view(game(), None, None, ModMatch(None), None, False).badge, "Loading")
        self.assertEqual(renodx_view(game(), None, None, ModMatch(None), None, True).badge, "No match")


class LaunchViewTests(unittest.TestCase):
    def record(self, **kwargs):
        values = dict(game_id="steam:1", app_id="1", config_path="/c", original=None,
                      applied="x", proxy="dxgi.dll")
        values.update(kwargs)
        return LaunchOptionRecord(**values)

    def test_states(self):
        g = game()
        self.assertEqual(launch_view(g, LaunchStatus("not-configured"), "Steam", "dxgi.dll", (), True).action, "Configure")
        reverted = launch_view(g, LaunchStatus("reverted", record=self.record()), "Steam", "dxgi.dll", (), True)
        self.assertEqual((reverted.badge, reverted.action), ("Reverted", "Re-apply"))
        self.assertIn("Steam is open", reverted.subtitle)
        configured = launch_view(g, LaunchStatus("configured", record=self.record()), "Steam", "dxgi.dll", (), True)
        self.assertEqual(configured.badge, "Configured")
        changed_hdr = launch_view(g, LaunchStatus("configured", record=self.record()), "Steam", "dxgi.dll", (), False)
        self.assertEqual(changed_hdr.action, "Update")
        self.assertIsNone(launch_view(g, LaunchStatus("changed"), "Steam", "dxgi.dll", (), True).action)
        manual = launch_view(game(store="Custom"), LaunchStatus("unsupported"), "Custom", "d3d9.dll", (), True)
        self.assertIn('WINEDLLOVERRIDES="d3d9=n,b"', manual.subtitle)
        self.assertNotIn("PROTON_", configured.subtitle)
        self.assertIn("dxgi.dll", configured.subtitle)
        self.assertIn("HDR output", changed_hdr.subtitle)
        moved = launch_view(g, LaunchStatus("configured", record=self.record()), "Steam", "dxgi.dll,dinput8.dll", (), True)
        self.assertEqual(moved.action, "Update")
        self.assertIn("dxgi.dll and dinput8.dll", moved.subtitle)

    def test_dll_list(self):
        from shaderdeck.status import dll_list
        self.assertEqual(dll_list("dxgi.dll"), "dxgi.dll")
        self.assertEqual(dll_list("dxgi.dll,winmm.dll,dinput8.dll"), "dxgi.dll, winmm.dll and dinput8.dll")


class HealthTests(unittest.TestCase):
    def test_health_and_repair_order(self):
        issues = (
            ManagedFileIssue(Path("/a.fx"), "shaders:sweetfx", "modified"),
            ManagedFileIssue(Path("/b.addon64"), "renodx", "missing"),
        )
        health = InstallHealth(5, issues)
        self.assertEqual(health_view(health).action, "Repair")
        self.assertEqual(next_repair_component(health), "renodx")
        self.assertEqual(next_repair_component(InstallHealth(5, issues[:1])), "shaders:sweetfx")
        self.assertEqual(health_view(InstallHealth(2)).badge, "Healthy")


if __name__ == "__main__":
    unittest.main()


class RuleWarningTests(unittest.TestCase):
    def rules(self, **values):
        from shaderdeck.rules import GameRules
        return GameRules(**values)

    def test_clean_strips_warning_emoji(self):
        from shaderdeck.status import clean_rule_text
        self.assertEqual(clean_rule_text("\u26a0\ufe0f  Native HDR"), "Native HDR")
        self.assertEqual(clean_rule_text("\u26a0 Native HDR"), "Native HDR")

    def test_install_warnings_include_reshade_when_it_comes_along(self):
        from shaderdeck.status import install_warnings
        rules = self.rules(warnings={"reshade": "R", "renodx": "X"})
        self.assertEqual(install_warnings(rules, "renodx", reshade_installed=False), ["R", "X"])
        self.assertEqual(install_warnings(rules, "renodx", reshade_installed=True), ["X"])
        self.assertEqual(install_warnings(rules, "reshade", reshade_installed=False), ["R"])
        self.assertEqual(install_warnings(None, "renodx", False), [])

    def test_blocked_only_for_no_addon_games(self):
        from shaderdeck.status import install_blocked_reason
        self.assertIsNone(install_blocked_reason(self.rules(warnings={"reshade": "R"})))
        self.assertEqual(install_blocked_reason(self.rules(reshade_no_addons=True, warnings={"reshade": "\u26a0 R"})), "R")

    def test_callout_lists_warnings_for_offered_mods(self):
        from shaderdeck.status import callout_text
        rules = self.rules(warnings={"renodx": "X", "luma": "L"})
        self.assertEqual(callout_text("Curated", rules, has_renodx=True, has_luma=False), "Curated\n\nX")
        self.assertIsNone(callout_text(None, rules, has_renodx=False, has_luma=False))

    def test_quick_setup_skips_renodx_with_a_warning(self):
        from shaderdeck.models import RenoDxMod
        from shaderdeck.status import ModMatch, quick_setup_offers_renodx
        match = ModMatch(RenoDxMod(name="X", url="https://example.invalid/x.addon64"))
        self.assertTrue(quick_setup_offers_renodx(self.rules(), match))
        self.assertFalse(quick_setup_offers_renodx(self.rules(warnings={"renodx": "no"}), match))
        self.assertFalse(quick_setup_offers_renodx(None, ModMatch(None)))

    def test_rule_notes(self):
        from shaderdeck.rules import Note
        from shaderdeck.status import rule_notes
        rules = self.rules(notes={"renodx": (Note("\u26a0 Needs a mod", "https://nexus.invalid/1"), Note("Plain"))})
        self.assertEqual(rule_notes(rules, "renodx"), [("Needs a mod", "https://nexus.invalid/1", None), ("Plain", None, None)])
        self.assertEqual(rule_notes(rules, "luma"), [])


class LimiterViewTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(id="g", name="Game", store="Steam", install_dir=Path("/g"),
                         executable=Path("/g/game.exe"), executables=[Path("/g/game.exe")])

    def install(self, **values):
        return GameInstall(game_id="g", game_name="Game", executable="/g/game.exe",
                           reshade_version="6.6.2", **values)

    def test_not_installed_is_optional(self):
        from shaderdeck.status import limiter_view
        view = limiter_view(self.game, None, None, None, None)
        self.assertEqual((view.badge, view.action), ("Optional", None))

    def test_installed_current_and_update(self):
        from shaderdeck.status import limiter_view
        install = self.install(limiter_id="relimiter", limiter_name="ReLimiter v4.1.16",
                               limiter_url="https://x/relimiter.addon64", limiter_release="a")
        self.assertEqual(limiter_view(self.game, install, None, "https://x/relimiter.addon64", "a").badge, "Installed")
        update = limiter_view(self.game, install, None, "https://x/relimiter.addon64", "b")
        self.assertEqual((update.badge, update.action, update.subtitle), ("New release", "Update", "ReLimiter v4.1.16"))
        # A GPU change moves ReLimiter between v3 and v4: a different URL is an update too.
        self.assertEqual(limiter_view(self.game, install, None, "https://y/relimiter.addon64", None).action, "Update")

    def test_repair(self):
        from shaderdeck.status import limiter_view
        install = self.install(limiter_id="display-commander", limiter_url="u", limiter_release="r")
        health = InstallHealth(2, (ManagedFileIssue(Path("/g/zzz.addon64"), "limiter", "missing"),))
        self.assertEqual(limiter_view(self.game, install, health, "u", "r").action, "Repair")

    def test_choice_actions(self):
        from shaderdeck.status import limiter_choice_action
        self.assertEqual(limiter_choice_action(None, "relimiter", True), ("Install with ReShade", True))
        installed = self.install(limiter_id="relimiter")
        self.assertEqual(limiter_choice_action(installed, "relimiter", True), ("Installed", False))
        self.assertEqual(limiter_choice_action(installed, "display-commander", True), ("Switch", True))
        self.assertEqual(limiter_choice_action(self.install(), "relimiter", False), ("Install", False))


class ReFrameworkViewTests(unittest.TestCase):
    def setUp(self):
        self.game = Game(id="g", name="RE", store="Steam", install_dir=Path("/g"), engine="RE Engine",
                         executable=Path("/g/re.exe"), executables=[Path("/g/re.exe")])

    def test_recommended_then_installed_then_update(self):
        from shaderdeck.reframework import URL
        from shaderdeck.status import reframework_view
        self.assertEqual(reframework_view(self.game, None, None, None).badge, "Recommended")
        install = GameInstall(game_id="g", game_name="RE", executable="/g/re.exe",
                              reframework_name="REFramework nightly 1476", reframework_url=URL, reframework_release="a")
        self.assertEqual(reframework_view(self.game, install, None, "a").badge, "Installed")
        self.assertEqual(reframework_view(self.game, install, None, "b").action, "Update")

    def test_needs_reframework_first(self):
        from shaderdeck.status import needs_reframework_first
        self.assertTrue(needs_reframework_first(self.game, None, "reshade"))
        self.assertTrue(needs_reframework_first(self.game, None, "limiter:relimiter"))
        self.assertFalse(needs_reframework_first(self.game, None, "shaders:lilium"))
        with_reshade = GameInstall(game_id="g", game_name="RE", executable="/g/re.exe", reshade_version="6.9.1")
        self.assertFalse(needs_reframework_first(self.game, with_reshade, "renodx"))  # don't add it behind the user's back
        with_ref = GameInstall(game_id="g", game_name="RE", executable="/g/re.exe", reframework_name="REFramework")
        self.assertFalse(needs_reframework_first(self.game, with_ref, "reshade"))
        other = Game(id="o", name="Other", store="Steam", install_dir=Path("/o"))
        self.assertFalse(needs_reframework_first(other, None, "reshade"))


class AsiViewTests(unittest.TestCase):
    def test_states(self):
        from shaderdeck.status import asi_name_action, asi_plugins_text, asi_view
        game = Game(id="g", name="G", store="Steam", install_dir=Path("/g"),
                    executable=Path("/g/g.exe"), executables=[Path("/g/g.exe")])
        view = asi_view(game, None, None, None, 0)
        self.assertEqual((view.badge, view.action), ("Optional", "Install"))
        install = GameInstall(game_id="g", game_name="G", executable="/g/g.exe", asi_dll="version.dll",
                              asi_name="Ultimate ASI Loader v10.1.4", asi_url="u", asi_release="v10.1.4")
        view = asi_view(game, install, None, "v10.1.4", 1)
        self.assertEqual(view.subtitle, "Ultimate ASI Loader v10.1.4 · version.dll · 1 plugin")
        self.assertEqual(asi_view(game, install, None, "v10.2", 3).action, "Update")
        self.assertEqual(asi_name_action(install, "winmm.dll"), "Rename")
        self.assertIsNone(asi_name_action(install, "VERSION.dll"))
        self.assertIsNone(asi_name_action(None, "winmm.dll"))
        self.assertTrue(asi_plugins_text(0).startswith("No plugins yet"))
        self.assertTrue(asi_plugins_text(2).startswith("2 plugins"))


class BlockedViewTests(unittest.TestCase):
    def test_blocked(self):
        from shaderdeck.status import ComponentView, blocked_view
        offered = blocked_view(ComponentView("Available", "accent", "Mod · Working", "Install with ReShade", True))
        self.assertEqual((offered.badge, offered.tone, offered.action, offered.subtitle),
                         ("Blocked", "neutral", None, "Mod · Working"))
        installed = blocked_view(ComponentView("New release", "accent", "x", "Update", True, removable=True))
        self.assertEqual((installed.badge, installed.action, installed.action_enabled), ("New release", "Update", False))
        no_match = ComponentView("No match", "neutral", "No RenoDX mod for this game yet.")
        self.assertIs(blocked_view(no_match), no_match)
        limiter = blocked_view(ComponentView("Optional", "neutral", "ReLimiter or Display Commander…"), offers_install=True)
        self.assertEqual(limiter.badge, "Blocked")


class InstallConfirmationTests(unittest.TestCase):
    def test_rules(self):
        from shaderdeck.status import ANTI_CHEAT, install_confirmation
        self.assertIsNone(install_confirmation(False, [], [], ["OptiScaler is installed as dxgi.dll."]))
        first = install_confirmation(True, [], [], ["REFramework is installed first."])
        self.assertEqual(first.heading, "Install mods for a single-player game?")
        self.assertEqual(first.body, f"{ANTI_CHEAT} REFramework is installed first.")
        caution = install_confirmation(False, [], ["-insecure disables VAC."], [])
        self.assertEqual((caution.heading, caution.body), ("Before you install", "-insecure disables VAC."))
        warned = install_confirmation(False, ["RHI: not recommended."], [], [])
        self.assertEqual((warned.action, warned.destructive), ("Install Anyway", True))
        self.assertTrue(warned.body.startswith("RHI: not recommended.\n\n"))


class CoverPlaceholderTests(unittest.TestCase):
    def test_initials_and_color(self):
        from shaderdeck.status import COVER_COLORS, cover_color, cover_initials
        self.assertEqual(cover_initials("HELLDIVERS™ 2"), "H2")
        self.assertEqual(cover_initials("The Sinking City 2"), "SC")
        self.assertEqual(cover_initials("Hogwarts Legacy"), "HL")
        self.assertEqual(cover_initials("Portal"), "P")
        self.assertEqual(cover_initials("S.T.A.L.K.E.R. 2: Heart of Chornobyl"), "S2")
        self.assertEqual(cover_initials("™"), "?")
        self.assertEqual(cover_color("Portal 2"), cover_color("portal 2"))
        self.assertTrue(0 <= cover_color("Cyberpunk 2077") < COVER_COLORS)


class HiddenNamesTests(unittest.TestCase):
    def test_note(self):
        from shaderdeck.status import hidden_names_note
        self.assertEqual(hidden_names_note([]), "")
        self.assertEqual(
            hidden_names_note([("version.dll", "kept free for Cyber Engine Tweaks"),
                               ("dinput8.dll", "used by REFramework"), ("winmm.dll", "used by REFramework")]),
            "Not listed: version.dll (kept free for Cyber Engine Tweaks); dinput8.dll and winmm.dll (used by REFramework)")

    def test_optiscaler_hidden_names(self):
        from shaderdeck import optiscaler
        owners = {"dxgi.dll": "reshade", "dinput8.dll": "reframework", "winmm.dll": "asi", "version.dll": "optiscaler"}
        self.assertEqual(optiscaler.hidden_names(owners, "version.dll"), [("winmm.dll", "used by the ASI Loader")])


class ConflictTextTests(unittest.TestCase):
    def test_single_and_many(self):
        from shaderdeck.status import conflict_text, leftovers_text
        heading, body = conflict_text([("dxgi.dll", False)])
        self.assertEqual(heading, "dxgi.dll already exists")
        self.assertEqual(body, "ShaderDeck didn't create this file. Continuing keeps a backup and puts it back "
                               "when you remove the mod.")
        heading, body = conflict_text([("ReShade.ini", True)], "RenoDX")
        self.assertEqual(heading, "ReShade.ini was changed")
        self.assertIn("It changed after ShaderDeck installed it.", body)
        self.assertIn("remove RenoDX", body)
        heading, body = conflict_text([("a.fx", False), ("b.fx", False), ("ReShade.ini", True)])
        self.assertEqual(heading, "3 files would be replaced")
        self.assertIn("ShaderDeck didn't create a.fx and b.fx. ReShade.ini changed after ShaderDeck installed it.", body)
        self.assertIn("a backup of each", body)
        self.assertEqual(leftovers_text([]), "")
        self.assertIn("ReShade.ini changed after it was installed", leftovers_text(["ReShade.ini"]))
        self.assertIn("a, b, c, d and 2 more changed", leftovers_text(list("abcdef")))


class VacConfirmationTests(unittest.TestCase):
    def test_vac_always_asks(self):
        from shaderdeck.status import VAC_RISK, VAC_WARNING, install_confirmation
        ask = install_confirmation(False, [], [], ["detail."], vac=True)
        self.assertEqual((ask.heading, ask.action, ask.destructive), ("This game uses Valve Anti-Cheat", "Install Anyway", True))
        self.assertTrue(ask.body.startswith(VAC_RISK))
        self.assertIn(VAC_WARNING, install_confirmation(False, ["RHI says no."], [], [], vac=True).body)
        self.assertIsNone(install_confirmation(False, [], [], [], vac=False))
