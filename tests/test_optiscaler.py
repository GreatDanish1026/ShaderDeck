import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shaderdeck import installer as installer_module, optiscaler
from shaderdeck.installer import FileConflict, InstallError, Installer, InstallStore
from shaderdeck.models import Game
from shaderdeck.updates import installed_reshade_target, launch_dlls

from test_installer import _pe

INI = "[Spoofing]\n; comment\nDxgi=auto\n\n[Plugins]\nLoadReshade=auto\n"


def fake_release(root: Path) -> Path:
    root.mkdir()
    main = _pe(root / "OptiScaler.dll")
    main.write_bytes(main.read_bytes() + b"optiscaler/OptiScaler")
    (root / "OptiScaler.ini").write_text(INI)
    _pe(root / "fakenvapi.dll")
    _pe(root / "libxess.dll")
    (root / "D3D12_Optiscaler").mkdir()
    _pe(root / "D3D12_Optiscaler" / "D3D12Core.dll")
    (root / "setup_linux.sh").write_text("#!/bin/sh")
    (root / ".complete").touch()
    (root / "!! README_EXTRACT ALL FILES TO GAME FOLDER !!.txt").write_text("x")
    return root


class HelperTests(unittest.TestCase):
    def test_ini_set_keeps_the_file(self):
        self.assertEqual(optiscaler.ini_set(INI, "Plugins", "LoadReshade", "true"),
                         INI.replace("LoadReshade=auto", "LoadReshade=true"))
        added = optiscaler.ini_set("[Plugins]\r\nPath=auto\r\n[Log]\r\n", "Plugins", "LoadReshade", "true")
        self.assertEqual(added, "[Plugins]\r\nPath=auto\r\nLoadReshade=true\r\n[Log]\r\n")
        self.assertIn("[Spoofing]\nDxgi=false", optiscaler.ini_set("[Log]\n", "Spoofing", "Dxgi", "false"))

    def test_release_asset(self):
        html = '<a href="/optiscaler/OptiScaler/releases/download/v0.9.5/Optiscaler_0.9.5-final.20261116.7z">'
        self.assertEqual(optiscaler.release_asset(html, "v0.9.5"),
                         "https://github.com/optiscaler/OptiScaler/releases/download/v0.9.5/Optiscaler_0.9.5-final.20261116.7z")
        self.assertIsNone(optiscaler.release_asset(html, "v0.9.6"))

    def test_payload_skips_setup_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            names = {str(path) for path in optiscaler.payload(fake_release(Path(temporary) / "r"))}
        self.assertEqual(names, {"OptiScaler.dll", "OptiScaler.ini", "fakenvapi.dll", "libxess.dll",
                                 "D3D12_Optiscaler/D3D12Core.dll"})

    def test_latest_release_url_is_versioned_by_tag(self):
        with mock.patch.object(installer_module.net, "github_latest_tag", return_value="v0.9.5"):
            self.assertEqual(installer_module.remote_artifact_version(optiscaler.LATEST_URL), "v0.9.5")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.dir = self.root / "game"
        self.dir.mkdir()
        exe = _pe(self.dir / "game.exe")
        self.game = Game(id="g", name="Game", store="Steam", install_dir=self.dir, executable=exe, executables=[exe])
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        self.release = fake_release(self.root / "release")
        self.reshade = self.root / "ReShade64.dll"
        self.reshade.write_bytes(b"MZ reshade")

    def tearDown(self):
        self.temporary.cleanup()

    def install(self, name="dxgi.dll", **kwargs):
        return self.installer.install_optiscaler(self.game, name, source=self.release, release="v0.9.5",
                                                 version="v0.9.5", **kwargs)

    def install_reshade(self):
        return self.installer.install_reshade_dll(self.game, self.reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1")

    def ini(self) -> str:
        return (self.dir / "OptiScaler.ini").read_text()

    def test_install_alone_and_remove(self):
        install = self.install()
        self.assertTrue((self.dir / "dxgi.dll").read_bytes().endswith(b"optiscaler/OptiScaler"))
        self.assertTrue((self.dir / "D3D12_Optiscaler" / "D3D12Core.dll").is_file())
        self.assertFalse((self.dir / "setup_linux.sh").exists())
        self.assertFalse((self.dir / "OptiScaler.dll").exists())
        self.assertEqual(install.optiscaler_name, "OptiScaler v0.9.5")
        self.assertEqual(launch_dlls(install, "dxgi.dll"), "dxgi.dll")
        (self.dir / "OptiScaler.log").write_text("log")
        self.installer.remove_component("g", "optiscaler")
        self.assertEqual(sorted(path.name for path in self.dir.iterdir()), ["game.exe"])
        self.assertIsNone(self.store.get("g"))

    def test_reshade_first_moves_aside_and_comes_back(self):
        self.install_reshade()
        install = self.install()
        self.assertEqual((self.dir / "ReShade64.dll").read_bytes(), b"MZ reshade")
        self.assertIn("LoadReshade=true", self.ini())
        self.assertEqual(installed_reshade_target(install), ("dxgi.dll", self.dir))
        self.install_reshade()  # a ReShade update goes to ReShade64.dll, OptiScaler keeps dxgi.dll
        self.assertTrue((self.dir / "dxgi.dll").read_bytes().endswith(b"optiscaler/OptiScaler"))
        self.installer.remove_component("g", "optiscaler")
        self.assertEqual((self.dir / "dxgi.dll").read_bytes(), b"MZ reshade")
        self.assertFalse((self.dir / "ReShade64.dll").exists())
        self.assertFalse((self.dir / "OptiScaler.ini").exists())
        self.assertEqual(installed_reshade_target(self.store.get("g")), ("dxgi.dll", self.dir))

    def test_reshade_after_optiscaler_and_removing_reshade_keeps_optiscaler(self):
        self.install()
        self.install_reshade()
        self.assertEqual((self.dir / "ReShade64.dll").read_bytes(), b"MZ reshade")
        self.assertIn("LoadReshade=true", self.ini())
        self.installer.remove_component("g", "reshade")
        self.assertFalse((self.dir / "ReShade64.dll").exists())
        self.assertTrue((self.dir / "dxgi.dll").exists())
        self.assertEqual(self.store.get("g").optiscaler_dll, "dxgi.dll")

    def test_the_games_dxgi_comes_back_after_both_are_removed(self):
        (self.dir / "dxgi.dll").write_bytes(b"MZ game dxgi")
        self.installer.install_reshade_dll(self.game, self.reshade, "dxgi.dll", "6.9.1", "stable", "6.9.1",
                                           allow_backup=True)
        self.install()
        self.installer.remove_component("g", "optiscaler")
        self.assertEqual((self.dir / "dxgi.dll").read_bytes(), b"MZ reshade")
        self.installer.remove_component("g", "reshade")
        self.assertEqual((self.dir / "dxgi.dll").read_bytes(), b"MZ game dxgi")

    def test_dlss_inputs_and_user_settings_survive_updates(self):
        self.install(dlss_inputs=False)
        self.assertIn("Dxgi=false", self.ini())
        ini = self.dir / "OptiScaler.ini"
        ini.write_text(self.ini() + "\n[Menu]\nShortcutKey=0x24\n")
        install = self.install(dlss_inputs=True)
        self.assertIn("ShortcutKey=0x24", self.ini())
        self.assertIn("Dxgi=auto", self.ini())
        self.assertTrue(install.optiscaler_dlss_inputs)

    def test_game_files_are_backed_up_and_restored(self):
        (self.dir / "libxess.dll").write_bytes(b"MZ game xess")
        with self.assertRaises(FileConflict):
            self.install()
        self.assertFalse((self.dir / "dxgi.dll").exists())  # nothing was changed
        self.install(allow_backup=True)
        self.installer.remove_component("g", "optiscaler")
        self.assertEqual((self.dir / "libxess.dll").read_bytes(), b"MZ game xess")

    def test_rename_and_refusals(self):
        self.install()
        self.install("winmm.dll")
        self.assertFalse((self.dir / "dxgi.dll").exists())
        self.assertTrue((self.dir / "winmm.dll").exists())
        with self.assertRaises(InstallError):
            self.install("dinput8.dll")
        exe32 = _pe(self.dir / "old.exe", 32)
        old = Game(id="o", name="Old", store="Steam", install_dir=self.dir, executable=exe32, executables=[exe32])
        with self.assertRaises(InstallError):
            self.installer.install_optiscaler(old, "dxgi.dll", source=self.release)
        asi = self.root / "loader.zip"
        import zipfile
        dll = _pe(self.root / "l.dll")
        with zipfile.ZipFile(asi, "w") as archive:
            archive.writestr("dinput8.dll", dll.read_bytes() + b"Ultimate-ASI-Loader")
        self.installer.install_asi_loader(self.game, "version.dll", source=asi)
        with self.assertRaises(InstallError):
            self.install("version.dll")  # the ASI Loader owns it


class ChoiceTests(unittest.TestCase):
    def test_choices(self):
        from shaderdeck.status import optiscaler_name_note
        choices = optiscaler.name_choices({"dxgi.dll": "reshade", "version.dll": "asi"}, None, False)
        names = [name for name, _note in choices]
        self.assertNotIn("version.dll", names)
        self.assertEqual(choices[0], ("dxgi.dll", "reshade"))
        self.assertEqual(optiscaler.pick_default(choices, False), "dxgi.dll")
        self.assertTrue(optiscaler_name_note("reshade").startswith("ReShade uses"))
        vulkan = optiscaler.name_choices({}, None, True)
        self.assertEqual(optiscaler.pick_default(vulkan, True), "winmm.dll")
        self.assertEqual(optiscaler.pick_default(optiscaler.name_choices({}, "d3d12.dll", False), False), "d3d12.dll")

    def test_dlss_inputs_switch(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "game").mkdir()
            exe = _pe(root / "game" / "game.exe")
            game = Game(id="g", name="G", store="Steam", install_dir=root / "game", executable=exe, executables=[exe])
            store = InstallStore(root / "installs.json")
            installer = Installer(root / "cache", store)
            installer.install_optiscaler(game, "dxgi.dll", source=fake_release(root / "r"), release="v1")
            installer.set_optiscaler_dlss_inputs("g", False)
            self.assertIn("Dxgi=false", (root / "game" / "OptiScaler.ini").read_text())
            self.assertFalse(store.get("g").optiscaler_dlss_inputs)
            installer.remove_component("g", "optiscaler")
            self.assertFalse((root / "game" / "OptiScaler.ini").exists())  # ShaderDeck's own edits don't block removal
