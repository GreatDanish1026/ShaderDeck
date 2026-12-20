import tempfile
import unittest
from pathlib import Path

from shaderdeck import neural
from shaderdeck.installer import InstallError, InstallStore, Installer
from shaderdeck.models import Game, GameInstall
from shaderdeck.status import neural_view
from shaderdeck.upscalers import describe
from test_installer import _archive, _pe


def _model(path: Path, size: int = 21 * 1024 * 1024) -> Path:
    """A sparse stand-in for NVIDIA's model: MZ header, plausible size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        file.write(b"MZ")
        file.truncate(size)
    return path


class NeuralTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.exe = _pe(self.root / "game/Game.exe")
        self.game = Game("game", "Game", "Custom", self.exe.parent, self.exe, executables=[self.exe])
        self.installer = Installer(self.root / "cache", InstallStore(self.root / "state.json"))
        self.sources = {name: _pe(self.root / "release" / name) for name in neural.FILES}

    def tearDown(self):
        self.temp.cleanup()

    def _reshade(self):
        self.installer.install_reshade(self.game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")

    def test_needs_reshade(self):
        with self.assertRaises(InstallError):
            self.installer.install_neural(self.game, _model(self.root / "dl" / neural.MODEL), sources=self.sources)

    def test_needs_a_model(self):
        self._reshade()
        with self.assertRaisesRegex(InstallError, "Choose"):
            self.installer.install_neural(self.game, None, sources=self.sources)

    def test_rejects_a_file_that_is_not_the_model(self):
        self._reshade()
        with self.assertRaisesRegex(InstallError, "isn't"):
            self.installer.install_neural(self.game, _pe(self.root / "dl/small.dll"), sources=self.sources)

    def test_install_update_and_remove(self):
        self._reshade()
        install = self.installer.install_neural(self.game, _model(self.root / "dl" / neural.MODEL),
                                                sources=self.sources, version="v0.2.2", release="r1")
        folder = self.exe.parent
        for name in (*neural.FILES, neural.MODEL):
            self.assertTrue((folder / name).is_file(), name)
        self.assertEqual(install.neural_model, neural.MODEL_OTHER)
        self.assertEqual(install.neural_name, "DLSSNR Linux v0.2.2")
        # An update keeps the model ShaderDeck placed.
        install = self.installer.install_neural(self.game, None, sources=self.sources, release="r2")
        self.assertEqual(install.neural_model, neural.MODEL_OTHER)
        self.assertEqual(install.neural_release, "r2")
        self.installer.remove_component(self.game.id, "neural")
        for name in (*neural.FILES, neural.MODEL):
            self.assertFalse((folder / name).exists(), name)
        install = self.installer.store.get(self.game.id)
        self.assertIsNone(install.neural_name)
        self.assertTrue((folder / "dxgi.dll").exists())

    def test_game_model_is_used_and_never_replaced(self):
        self._reshade()
        own = _model(self.exe.parent / neural.MODEL)
        with self.assertRaisesRegex(InstallError, "its own"):
            self.installer.install_neural(self.game, _model(self.root / "dl" / neural.MODEL), sources=self.sources)
        install = self.installer.install_neural(self.game, None, sources=self.sources)
        self.assertEqual(install.neural_model, neural.MODEL_GAME)
        self.installer.remove_component(self.game.id, "neural")
        self.assertTrue(own.exists())

    def test_removing_reshade_removes_it(self):
        self._reshade()
        self.installer.install_neural(self.game, _model(self.root / "dl" / neural.MODEL), sources=self.sources)
        self.installer.remove_component(self.game.id, "reshade")
        self.assertFalse((self.exe.parent / neural.FORWARDER).exists())
        install = self.installer.store.get(self.game.id)
        self.assertTrue(install is None or install.neural_name is None)

    def test_32_bit_games_are_refused(self):
        exe = _pe(self.root / "old/Old.exe", 32)
        game = Game("old", "Old", "Custom", exe.parent, exe, executables=[exe])
        self.installer.install_reshade(game, archive=_archive(self.root / "reshade.exe"), version="6.9.0")
        with self.assertRaisesRegex(InstallError, "64-bit"):
            self.installer.install_neural(game, _model(self.root / "dl" / neural.MODEL), sources=self.sources)


class GpuVendorTests(unittest.TestCase):
    def _cards(self, root: Path, cards):
        for index, (vendor, vram) in enumerate(cards):
            device = root / f"card{index}" / "device"
            device.mkdir(parents=True)
            (device / "vendor").write_text(vendor + "\n")
            if vram is not None:
                (device / "mem_info_vram_total").write_text(f"{vram}\n")

    def test_integrated_amd_beside_nvidia_is_left_out(self):
        from shaderdeck.upscalers import gpu_vendors

        with tempfile.TemporaryDirectory() as folder:
            self._cards(Path(folder), [("0x1002", 512 * 1024 ** 2), ("0x10de", None)])
            self.assertEqual(gpu_vendors(Path(folder)), frozenset({"0x10de"}))
        with tempfile.TemporaryDirectory() as folder:
            self._cards(Path(folder), [("0x1002", 16 * 1024 ** 3), ("0x10de", None)])
            self.assertEqual(gpu_vendors(Path(folder)), frozenset({"0x1002", "0x10de"}))
        with tempfile.TemporaryDirectory() as folder:  # an APU alone keeps its switch
            self._cards(Path(folder), [("0x1002", 512 * 1024 ** 2)])
            self.assertEqual(gpu_vendors(Path(folder)), frozenset({"0x1002"}))


class NeuralTextTests(unittest.TestCase):
    def test_blockers(self):
        self.assertEqual(neural.blockers(True, 64, True, "dxgi.dll"), [])
        self.assertIn("NVIDIA", neural.blockers(False, 64, True, "dxgi.dll")[0])
        self.assertIn("ReShade first", neural.blockers(True, 64, False, None)[0])
        self.assertIn("dxgi.dll", neural.blockers(True, 64, True, "d3d9.dll")[0])
        self.assertIn("64-bit", neural.blockers(True, 32, True, "dxgi.dll")[0])

    def test_downloaded_model(self):
        with tempfile.TemporaryDirectory() as folder:
            downloads = Path(folder)
            self.assertIsNone(neural.downloaded_model(downloads))
            self.assertIsNone(neural.downloaded_model(downloads / "missing"))
            _pe(downloads / neural.MODEL)  # too small to be the model
            self.assertIsNone(neural.downloaded_model(downloads))
            found = _model(downloads / "NVNGX_DLSSNR.DLL")
            self.assertEqual(neural.downloaded_model(downloads), found)

    def test_model_kind_checks_size_before_hashing(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(neural.model_kind(_model(Path(folder) / neural.MODEL)), neural.MODEL_OTHER)

    def test_view(self):
        game = Game("g", "G", "Custom", Path("/g"), Path("/g/G.exe"))
        self.assertEqual(neural_view(game, None, None, ["Install ReShade first."], False, None).badge, "Not available")
        view = neural_view(game, None, None, [], False, None)
        self.assertEqual(view.badge, "Experimental")
        self.assertFalse(view.action_enabled)
        installed = GameInstall("g", "G", "/g/G.exe", neural_name="DLSSNR Linux v0.2.2", neural_model=neural.MODEL_TESTED,
                                neural_url=neural.RELEASE_URL, neural_release="a")
        self.assertEqual(neural_view(game, installed, None, [], True, "a").badge, "Installed")
        self.assertEqual(neural_view(game, installed, None, [], True, "b").badge, "New release")
        self.assertEqual(neural_view(game, installed, None, [], True, "a", new_model=True).action, "Use New Model")

    def test_launch_text_names_nvapi(self):
        self.assertEqual(describe(neural.ENV), "NVAPI switch for neural rendering")
        self.assertEqual(describe({"PROTON_DLSS_UPGRADE": "1", **neural.ENV}),
                         "DLSS upgrade and NVAPI switch for neural rendering")


if __name__ == "__main__":
    unittest.main()
