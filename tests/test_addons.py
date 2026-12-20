import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck.addons import EXTRAS, Addon, AddonService, addon_files, catalog, parse_list, split_name
from shaderdeck.installer import InstallError, InstallStore, Installer
from shaderdeck.models import Game
from test_installer import _archive, _pe

LIST = """
[00]
PackageName=Swap chain override by crosire
PackageDescription=Forces windowed or
  fullscreen mode.
DownloadUrl32=https://example.org/swapchain_override.addon32
DownloadUrl64=https://example.org/swapchain_override.addon64
RepositoryUrl=https://github.com/crosire/reshade

# [01]
# PackageName=Commented out by crosire
# DownloadUrl64=https://example.org/x.addon64

[02]
PackageName=RenoDX by ShortFuse
PackageDescription=Handled by the RenoDX section.
RepositoryUrl=https://github.com/clshortfuse/renodx

[03]
PackageName=AutoHDR by EndlesslyFlowering (original by MajorPainTheCactus)
PackageDescription=HDR output.
DownloadUrl64=https://example.org/AutoHDR.addon64
RepositoryUrl=https://github.com/EndlesslyFlowering/AutoHDR-ReShade

[04]
PackageName=No download
RepositoryUrl=https://example.org

[05]
PackageName=Zipped by someone
DownloadUrl=https://example.org/release.zip
RepositoryUrl=http://insecure.example.org
"""


class CatalogTests(unittest.TestCase):
    def test_parses_the_official_list(self):
        addons = {addon.id: addon for addon in parse_list(LIST)}
        self.assertEqual(sorted(addons), ["autohdr", "swap-chain-override", "zipped"])
        swap = addons["swap-chain-override"]
        self.assertEqual((swap.name, swap.author), ("Swap chain override", "crosire"))
        self.assertEqual(swap.description, "Forces windowed or fullscreen mode.")
        self.assertEqual(addons["autohdr"].category, "HDR")
        self.assertEqual(addons["zipped"].repository, "")
        self.assertEqual(split_name("AutoHDR by A (original by B)"), ("AutoHDR", "A (original by B)"))

    def test_download_for_bitness(self):
        addons = {addon.id: addon for addon in parse_list(LIST)}
        self.assertTrue(addons["swap-chain-override"].download(32).endswith(".addon32"))
        self.assertIsNone(addons["autohdr"].download(32))
        self.assertEqual(addons["zipped"].download(32), "https://example.org/release.zip")
        generic = Addon("x", "X", "", "", "", url="https://example.org/x.addon")
        self.assertEqual(generic.download(64), "https://example.org/x.addon")
        self.assertIsNone(generic.download(32))

    def test_extras_follow_and_work_offline(self):
        self.assertEqual([addon.id for addon in catalog(None)], [addon.id for addon in EXTRAS])
        ids = [addon.id for addon in catalog(LIST)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[:3], ["swap-chain-override", "autohdr", "zipped"])
        self.assertTrue(all(addon.download(64) for addon in EXTRAS))

    def test_zip_contents_by_bitness(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "a.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name in ("Rel/Tool.addon64", "Rel/Tool.addon32", "Shaders/Tool.fx", "Tool.fxh", "README.md",
                             "DO_NOT_ENABLE.addonfx", "Textures/mask.png", "docs/shot.png", "../evil.addon64"):
                    archive.writestr(name, b"x")
            with zipfile.ZipFile(path) as archive:
                files64 = sorted((kind, str(relative)) for _item, kind, relative in addon_files(archive, 64))
                files32 = sorted((kind, str(relative)) for _item, kind, relative in addon_files(archive, 32))
        self.assertEqual(files64, [("Shaders", "Tool.fx"), ("Shaders", "Tool.fxh"), ("Textures", "mask.png"),
                                   ("addon", "Tool.addon64")])
        self.assertIn(("addon", "Tool.addon32"), files32)
        self.assertNotIn(("addon", "Tool.addon64"), files32)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("steam:1", "Game", "Steam", self.root / "game", self.exe, executables=[self.exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        self.service = AddonService(self.installer)
        self.service._catalog = catalog(LIST)
        self.addons = {addon.id: addon for addon in self.service._catalog}

    def tearDown(self):
        self.temp.cleanup()

    def _reshade(self):
        self.installer.install_reshade(self.game, "dxgi.dll", archive=_archive(self.root / "rs.zip"), version="6.9.0")

    def _zip(self, name, files):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for member, data in files.items():
                archive.writestr(member, data)
        return path

    def test_needs_reshade(self):
        with self.assertRaises(InstallError):
            self.service.install(self.game, self.addons["autohdr"], source=_pe(self.root / "AutoHDR.addon64"))

    def test_install_update_and_remove(self):
        self._reshade()
        game_dir = self.root / "game"
        install = self.service.install(self.game, self.addons["autohdr"], release="r1",
                                       source=_pe(self.root / "dl/AutoHDR.addon64"))
        self.assertEqual(install.addons, {"autohdr": "r1"})
        self.assertTrue((game_dir / "AutoHDR.addon64").is_file())
        source = self._zip("release.zip", {"Tool.addon64": _pe(self.root / "t.addon64").read_bytes(),
                                           "Shaders/Tool.fx": b"fx"})
        self.service.install(self.game, self.addons["zipped"], release="z1", source=source)
        self.assertTrue((game_dir / "reshade-shaders/Shaders/addon-zipped/Tool.fx").is_file())
        self.assertIn("reshade-shaders\\Shaders\\**", (game_dir / "ReShade.ini").read_text())
        self.assertTrue(self.installer.verify(self.game.id).healthy)
        self.service.remove(self.game, "zipped")
        self.assertFalse((game_dir / "reshade-shaders/Shaders/addon-zipped").exists())
        self.assertFalse((game_dir / "Tool.addon64").exists())
        self.assertEqual(self.store.get(self.game.id).addons, {"autohdr": "r1"})
        # Removing ReShade takes its add-ons with it.
        self.installer.remove_component(self.game.id, "reshade")
        self.assertFalse((game_dir / "AutoHDR.addon64").exists())

    def test_one_addon_per_group(self):
        self._reshade()
        first = Addon("rest-a", "REST A", "", "", "", url="https://example.org/a.zip", group="rest")
        second = Addon("rest-b", "REST B", "", "", "", url="https://example.org/b.zip", group="rest")
        self.service._catalog = [first, second]
        dll = _pe(self.root / "x.addon64").read_bytes()
        self.service.install(self.game, first, release="1",
                             source=self._zip("a.zip", {"REST.addon64": dll, "REST_A.fx": b"a"}))
        install = self.service.install(self.game, second, release="1",
                                       source=self._zip("b.zip", {"REST.addon64": dll + b"b"}))
        self.assertEqual(install.addons, {"rest-b": "1"})
        self.assertEqual({item.component for item in install.files if item.path.endswith("REST.addon64")},
                         {"addon:rest-b"})
        self.assertFalse((self.root / "game/reshade-shaders/Shaders/addon-rest-a").exists())

    def test_zip_without_a_build_for_the_game(self):
        self._reshade()
        source = self._zip("release.zip", {"Tool.addon32": b"x", "README.md": b"r"})
        with self.assertRaises(InstallError):
            self.service.install(self.game, self.addons["zipped"], release="z", source=source)


if __name__ == "__main__":
    unittest.main()
