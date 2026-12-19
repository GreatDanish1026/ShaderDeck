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
