import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck import asi_loader
from shaderdeck.installer import FileConflict, InstallError, Installer, InstallStore
from shaderdeck.models import Game
from shaderdeck.updates import launch_dlls

from test_installer import _pe

LOADER = b"Ultimate-ASI-Loader x64"


class NameTests(unittest.TestCase):
    def test_choices_put_recommended_first_and_explain_unavailable_names(self):
        choices = asi_loader.name_choices(64, "Cyberpunk 2077", {"dxgi.dll": "reshade"}, None)
        self.assertEqual([choice.name for choice in choices[:3]], ["version.dll", "winmm.dll", "winhttp.dll"])
        by_name = {choice.name: choice for choice in choices}
        self.assertEqual(by_name["version.dll"].note, "kept free for Cyber Engine Tweaks")
        self.assertFalse(by_name["dxgi.dll"].available)
        self.assertEqual(by_name["dxgi.dll"].note, "used by ReShade")
        self.assertEqual(asi_loader.default_name(choices), "winhttp.dll")
        self.assertNotIn("d3d8.dll", by_name)  # 32-bit only

    def test_installed_name_is_the_default(self):
        choices = asi_loader.name_choices(64, "Game", {"dinput8.dll": "asi"}, "dinput8.dll")
        self.assertEqual(asi_loader.default_name(choices), "dinput8.dll")

    def test_hooked_name_and_plugins(self):
        self.assertEqual(asi_loader.hooked_name("d3d12.dll"), "d3d12Hooked.dll")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            (root / "a.asi").write_bytes(b"")
            (root / "scripts" / "b.ASI").write_bytes(b"")
            (root / "scripts" / "b.ini").write_bytes(b"")
            self.assertEqual(asi_loader.count_plugins(root), 2)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.game_dir = self.root / "game"
        self.game_dir.mkdir()
        exe = _pe(self.game_dir / "game.exe")
        self.game = Game(id="g", name="Game", store="Steam", install_dir=self.game_dir, executable=exe, executables=[exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        dll = _pe(self.root / "loader.dll")
        dll.write_bytes(dll.read_bytes() + LOADER)
        self.archive = self.root / "Ultimate-ASI-Loader_x64.zip"
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("dinput8.dll", dll.read_bytes())

    def tearDown(self):
        self.temporary.cleanup()

    def install(self, name="version.dll", **kwargs):
        return self.installer.install_asi_loader(self.game, name, source=self.archive, **kwargs)

    def test_install_rename_and_remove(self):
        install = self.install(version="v10.1.4")
        self.assertEqual((install.asi_dll, install.asi_name), ("version.dll", "Ultimate ASI Loader v10.1.4"))
        self.assertEqual(launch_dlls(install, "dxgi.dll"), "dxgi.dll,version.dll")
        self.install("winmm.dll")
        self.assertFalse((self.game_dir / "version.dll").exists())
        self.assertTrue((self.game_dir / "winmm.dll").exists())
        self.installer.remove_component("g", "asi")
        self.assertFalse((self.game_dir / "winmm.dll").exists())
        self.assertIsNone(self.store.get("g"))

    def test_game_dll_is_chained_as_hooked_and_restored(self):
        original = self.game_dir / "version.dll"
        original.write_bytes(b"MZ game version.dll")
        with self.assertRaises(FileConflict):
            self.install()
        self.install(allow_backup=True)
        self.assertEqual((self.game_dir / "versionHooked.dll").read_bytes(), b"MZ game version.dll")
        self.assertIn(LOADER, original.read_bytes())
        self.install(allow_backup=True)  # update in place keeps the chain
        self.assertTrue((self.game_dir / "versionHooked.dll").exists())
        self.installer.remove_component("g", "asi")
        self.assertEqual(original.read_bytes(), b"MZ game version.dll")
        self.assertFalse((self.game_dir / "versionHooked.dll").exists())

    def test_a_mods_own_loader_is_replaced_not_chained(self):
        (self.game_dir / "dinput8.dll").write_bytes(b"MZ old " + LOADER)
        self.install("dinput8.dll", allow_backup=True)
        self.assertFalse((self.game_dir / "dinput8Hooked.dll").exists())
        self.installer.remove_component("g", "asi")
        self.assertEqual((self.game_dir / "dinput8.dll").read_bytes(), b"MZ old " + LOADER)

    def test_refusals(self):
        (self.game_dir / "winmm.dll").write_bytes(b"MZ game")
        (self.game_dir / "winmmHooked.dll").write_bytes(b"MZ other")
        with self.assertRaises(InstallError):
            self.install("winmm.dll", allow_backup=True)
        with self.assertRaises(InstallError):
            self.install("d3d8.dll")  # 32-bit name in a 64-bit game
        cyberpunk = Game(id="c", name="Cyberpunk 2077", store="Steam", install_dir=self.game_dir,
                         executable=self.game.executable, executables=[self.game.executable])
        with self.assertRaises(InstallError):
            self.installer.install_asi_loader(cyberpunk, "version.dll", source=self.archive)
        not_loader = self.root / "other.zip"
        with zipfile.ZipFile(not_loader, "w") as archive:
            archive.writestr("dinput8.dll", _pe(self.root / "x.dll").read_bytes())
        with self.assertRaises(InstallError):
            self.installer.install_asi_loader(self.game, "version.dll", source=not_loader)

    def test_reshade_cannot_take_the_loaders_dll_and_removing_it_keeps_the_loader(self):
        self.install("dxgi.dll")
        reshade = self.root / "ReShade64.dll"
        reshade.write_bytes(b"MZ reshade")
        with self.assertRaises(InstallError):
            self.installer.install_reshade_dll(self.game, reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1")
        self.install("version.dll")
        self.installer.install_reshade_dll(self.game, reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1")
        self.installer.remove_component("g", "reshade")
        self.assertTrue((self.game_dir / "version.dll").exists())
        self.assertEqual(self.store.get("g").asi_dll, "version.dll")

    def test_reshade_as_an_asi_plugin(self):
        from shaderdeck.updates import installed_reshade_target, launch_dlls
        reshade = self.root / "ReShade64.dll"
        reshade.write_bytes(b"MZ reshade")
        with self.assertRaises(InstallError):  # needs the loader first
            self.installer.install_reshade_dll(self.game, reshade, "reshade.asi", "6.9.1", "stable", "6.9.1")
        self.install("version.dll")
        install = self.installer.install_reshade_dll(self.game, reshade, "reshade.asi", "6.9.1", "stable", "6.9.1")
        self.assertEqual((self.game_dir / "reshade.asi").read_bytes(), b"MZ reshade")
        self.assertTrue((self.game_dir / "ReShade.ini").is_file())
        self.assertEqual(installed_reshade_target(install)[0], "reshade.asi")
        self.assertEqual(launch_dlls(install, "reshade.asi"), "version.dll")  # only the loader's DLL
        with self.assertRaises(InstallError):
            self.installer.remove_component("g", "asi")  # it loads ReShade
        # Switching to a DLL name moves ReShade out of the plugin.
        self.installer.install_reshade_dll(self.game, reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1")
        self.assertFalse((self.game_dir / "reshade.asi").exists())
        self.installer.remove_component("g", "asi")
        self.installer.remove_component("g", "reshade")
        self.assertEqual(sorted(path.name for path in self.game_dir.iterdir()), ["game.exe", "reshade-shaders"])
