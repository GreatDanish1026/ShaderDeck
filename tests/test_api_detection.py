import tempfile
import unittest
from pathlib import Path

from shaderdeck.api_detection import detect_graphics_api


class ApiDetectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _file(self, name: str, content: bytes) -> Path:
        path = self.root / name
        path.write_bytes(content)
        return path

    def test_detects_directx_9(self):
        result = detect_graphics_api(self._file("game.exe", b"MZ...D3D9.dll...Direct3DCreate9"))
        self.assertIsNotNone(result)
        self.assertEqual(result.api, "DirectX 9")
        self.assertEqual(result.proxy, "d3d9.dll")

    def test_detects_modern_directx_with_dxgi_proxy(self):
        result = detect_graphics_api(self._file("game.exe", b"MZ...d3d12.dll...D3D12CreateDevice"))
        self.assertIsNotNone(result)
        self.assertEqual(result.api, "DirectX 12")
        self.assertEqual(result.proxy, "dxgi.dll")

    def test_scans_past_the_old_32_mib_boundary(self):
        executable = self.root / "large.exe"
        with executable.open("wb") as output:
            output.seek(34 * 1024 * 1024)
            output.write(b"d3d11.dll D3D11CreateDevice")
        result = detect_graphics_api(executable)
        self.assertIsNotNone(result)
        self.assertEqual(result.api, "DirectX 11")

    def test_dxgi_without_a_version_is_not_presented_as_detection(self):
        self.assertIsNone(detect_graphics_api(self._file("game.exe", b"dxgi.dll CreateDXGIFactory")))

    def test_d3d12_runtime_resolves_multi_renderer_engine(self):
        executable = self._file(
            "game.exe",
            b"d3d11.dll D3D11CreateDevice d3d12.dll D3D12CreateDevice",
        )
        runtime = self.root / "D3D12/x64/D3D12Core.dll"
        runtime.parent.mkdir(parents=True)
        runtime.write_bytes(b"runtime")
        result = detect_graphics_api(executable, self.root)
        self.assertIsNotNone(result)
        self.assertEqual(result.api, "DirectX 12")
        self.assertIn("D3D12Core.dll", result.evidence)

    def test_detects_opengl_in_engine_companion(self):
        executable = self._file("game.exe", b"MZ")
        self._file("UnityPlayer.dll", b"opengl32.dll and wglCreateContext")
        result = detect_graphics_api(executable)
        self.assertIsNotNone(result)
        self.assertEqual(result.proxy, "opengl32.dll")
        self.assertIn("UnityPlayer.dll", result.evidence)

    def test_reports_vulkan_with_the_layer_loader_target(self):
        result = detect_graphics_api(self._file("game.exe", b"vulkan-1.dll vkCreateInstance"))
        self.assertIsNotNone(result)
        self.assertEqual(result.api, "Vulkan")
        self.assertEqual(result.proxy, "vulkan-1.dll")

    def test_ambiguous_multi_renderer_binary_is_not_guessed(self):
        executable = self._file(
            "game.exe",
            b"d3d9.dll Direct3DCreate9 opengl32.dll wglCreateContext",
        )
        self.assertIsNone(detect_graphics_api(executable))

    def test_installed_reshade_proxy_is_not_detection_evidence(self):
        executable = self._file("game.exe", b"MZ no renderer imports")
        self._file("dxgi.dll", b"d3d11.dll D3D11CreateDevice")
        self.assertIsNone(detect_graphics_api(executable))

    def test_missing_or_signal_free_file_has_no_result(self):
        self.assertIsNone(detect_graphics_api(self.root / "missing.exe"))
        self.assertIsNone(detect_graphics_api(self._file("game.exe", b"MZ no renderer imports")))


if __name__ == "__main__":
    unittest.main()
