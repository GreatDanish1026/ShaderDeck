import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck.installer import InstallError, InstallStore, Installer
from shaderdeck.models import Game
from shaderdeck.vulkan import (
    LAYER_KEYS, LayerRegistration, add_layer, layer_manifest, remove_layer, windows_path,
)
from test_installer import _archive, _pe

REGISTRY = '''WINE REGISTRY Version 2
;; All keys relative to \\\\Machine

#arch=win64

[Software\\\\Khronos\\\\Vulkan\\\\Drivers] 1797275375
#time=1dd8bfea88d2446
"C:\\\\windows\\\\system32\\\\winevulkan.json"=dword:00000000

[Software\\\\Other] 1
"A"="B"
'''


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = Path(self.temp.name) / "system.reg"
        self.registry.write_text(REGISTRY)

    def tearDown(self):
        self.temp.cleanup()

    def test_new_key_is_added_and_removed_cleanly(self):
        registration = add_layer(self.registry, LAYER_KEYS[64], "Z:\\games\\x\\ReShade64.json")
        text = self.registry.read_text()
        self.assertTrue(registration.created_key)
        self.assertIn("[Software\\\\Khronos\\\\Vulkan\\\\ImplicitLayers] ", text)
        self.assertIn('"Z:\\\\games\\\\x\\\\ReShade64.json"=dword:00000000', text)
        self.assertEqual(add_layer(self.registry, LAYER_KEYS[64], "Z:\\games\\x\\ReShade64.json").created_key, False)
        self.assertEqual(self.registry.read_text().count("ReShade64.json"), 1)
        remove_layer(registration)
        self.assertEqual(self.registry.read_text().strip(), REGISTRY.strip())
        self.assertTrue(self.registry.with_name("system.reg.shaderdeck-backup").exists())

    def test_existing_key_keeps_other_values(self):
        key = r"Software\Khronos\Vulkan\Drivers"
        registration = add_layer(self.registry, key, "Z:\\layer.json")
        lines = self.registry.read_text().splitlines()
        header = next(index for index, line in enumerate(lines) if line.startswith("[Software\\\\Khronos\\\\Vulkan\\\\Drivers]"))
        self.assertTrue(lines[header + 1].startswith("#time="))
        self.assertEqual(lines[header + 2], '"Z:\\\\layer.json"=dword:00000000')
        remove_layer(registration)
        self.assertEqual(self.registry.read_text(), REGISTRY)

    def test_manifest_points_at_the_matching_dll(self):
        manifest = json.loads(layer_manifest(32))
        self.assertEqual(manifest["layer"]["library_path"], ".\\ReShade32.dll")
        self.assertEqual(manifest["layer"]["name"], "VK_LAYER_reshade")

    def test_windows_path_uses_z_drive(self):
        self.assertTrue(windows_path(Path("/tmp")).startswith("Z:\\"))


class FakeLoader:
    def extract_loader(self, architecture, destination, archive=None):
        destination.write_bytes(f"loader{architecture}".encode())
        return destination


class VulkanInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.prefix = self.root / "pfx"
        self.prefix.mkdir()
        (self.prefix / "system.reg").write_text(REGISTRY)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("steam:1", "Game", "Steam", self.root / "game", self.exe,
                         executables=[self.exe], prefix=self.prefix)
        self.store = InstallStore(self.root / "installs.json")
        self.installer = Installer(self.root / "cache", self.store)
        self.installer.vulkan = FakeLoader()
        self.archive = _archive(self.root / "rs.zip")

    def tearDown(self):
        self.temp.cleanup()

    def test_vulkan_install_switch_and_removal(self):
        install = self.installer.install_reshade(self.game, "vulkan-1.dll", archive=self.archive, version="6.9.0")
        folder = self.root / "game"
        self.assertEqual((folder / "vulkan-1.dll").read_bytes(), b"loader64")
        self.assertEqual((folder / "ReShade64.dll").read_bytes(), b"new reshade")
        self.assertTrue((folder / "ReShade64.json").exists())
        self.assertIn("ReShade64.json", (self.prefix / "system.reg").read_text())
        self.assertIsNotNone(install.vulkan_layer)
        self.assertTrue(self.installer.verify(self.game.id).healthy)

        # Switching to a DirectX proxy removes the layer files and registration.
        install = self.installer.install_reshade(self.game, "dxgi.dll", archive=self.archive, version="6.9.0")
        self.assertIsNone(install.vulkan_layer)
        self.assertFalse((folder / "vulkan-1.dll").exists())
        self.assertNotIn("ReShade64.json", (self.prefix / "system.reg").read_text())

        self.installer.install_reshade(self.game, "vulkan-1.dll", archive=self.archive, version="6.9.0")
        self.installer.remove_component(self.game.id, "reshade")
        self.assertEqual((self.prefix / "system.reg").read_text(), REGISTRY)
        self.assertFalse((folder / "ReShade64.dll").exists())

    def test_requires_a_prefix(self):
        self.game.prefix = None
        with self.assertRaisesRegex(InstallError, "Wine prefix"):
            self.installer.install_reshade(self.game, "vulkan-1.dll", archive=self.archive, version="6.9.0")


class LoaderArchiveTests(unittest.TestCase):
    def test_extracts_the_requested_architecture(self):
        from shaderdeck.vulkan import VulkanLoaderService
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "rt.zip"
            with zipfile.ZipFile(archive, "w") as contents:
                contents.writestr("VulkanRT-X64-1.4-Components/x64/vulkan-1.dll", b"64")
                contents.writestr("VulkanRT-X64-1.4-Components/x86/vulkan-1.dll", b"32")
            service = VulkanLoaderService(root)
            self.assertEqual(service.extract_loader(32, root / "out.dll", archive).read_bytes(), b"32")


if __name__ == "__main__":
    unittest.main()
