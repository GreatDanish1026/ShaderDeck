from pathlib import Path
import unittest

from shaderdeck.models import GameInstall, ManagedFile
from shaderdeck.updates import artifact_update_state, installed_proxy, installed_reshade_target


class UpdateTests(unittest.TestCase):
    def test_installed_proxy_preserves_the_games_existing_api_choice(self):
        install = GameInstall(
            "game", "Game", "/game/Game.exe",
            files=[
                ManagedFile("/game/ReShade.ini", "reshade", "a"),
                ManagedFile("/game/d3d11.dll", "reshade", "b"),
            ],
        )
        self.assertEqual(installed_proxy(install), "d3d11.dll")
        self.assertEqual(installed_reshade_target(install), ("d3d11.dll", Path("/game")))

    def test_missing_proxy_falls_back_to_dxgi(self):
        install = GameInstall("game", "Game", "/game/Game.exe")
        self.assertEqual(installed_proxy(install), "dxgi.dll")

    def test_artifacts_need_a_baseline_before_update_comparison(self):
        self.assertEqual(
            artifact_update_state(None, None, "https://example/addon", "v1"),
            "baseline",
        )
        self.assertEqual(
            artifact_update_state("https://example/addon", "v1", "https://example/addon", "v1"),
            "current",
        )
        self.assertEqual(
            artifact_update_state("https://example/addon", "v1", "https://example/addon", "v2"),
            "update",
        )
        self.assertEqual(
            artifact_update_state("https://old/addon", "v1", "https://new/addon", "v1"),
            "update",
        )


if __name__ == "__main__":
    unittest.main()
