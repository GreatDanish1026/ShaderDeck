import tempfile
import unittest
from pathlib import Path

from shaderdeck import hdr


def edid_with_peak(code: int | None) -> bytes:
    base = bytearray(128)
    cta = bytearray(128)
    cta[0], cta[1] = 0x02, 0x03
    if code is None:
        block = bytes([0xE3, 0x06, 0x0D, 0x01])  # HDR block without luminance (length 3)
    else:
        block = bytes([0xE5, 0x06, 0x0D, 0x01, code, 0])
    cta[4:4 + len(block)] = block
    cta[2] = 4 + len(block)
    return bytes(base + cta)


class PresetTests(unittest.TestCase):
    def test_updates_every_spelling_and_creates_missing_presets(self):
        text = "[GENERAL]\nA=1\n\n[renodx-preset1]\nToneMapPeakNits = 800\nToneMapUINits=203\n"
        result = hdr.set_preset_nits(text, 1500)
        self.assertIn("ToneMapPeakNits = 1500", result)
        self.assertIn("ToneMapUINits=203", result)
        self.assertIn("[renodx-preset2]\ntoneMapPeakNits=1500\nToneMapPeakNits=1500", result)
        self.assertIn("[renodx-preset3]", result)
        self.assertTrue(result.startswith("[GENERAL]\nA=1\n"))

    def test_known_spelling_drops_the_other(self):
        text = "[renodx-preset1]\ntoneMapPeakNits=700\nToneMapPeakNits=800\n[renodx-preset2]\nX=1\n"
        result = hdr.set_preset_nits(text, 1200, ("toneMapPeakNits",))
        self.assertNotIn("ToneMapPeakNits", result)
        self.assertEqual(result.count("toneMapPeakNits=1200"), 3)
        self.assertIn("[renodx-preset2]\nX=1\ntoneMapPeakNits=1200", result)
        self.assertEqual(hdr.preset_nits(result), 1200)

    def test_crlf_and_other_presets_are_kept(self):
        result = hdr.set_preset_nits("[renodx-preset4]\r\nToneMapPeakNits=1\r\n", 900, ("ToneMapPeakNits",))
        self.assertIn("[renodx-preset4]\r\nToneMapPeakNits=1\r\n", result)
        self.assertIn("[renodx-preset1]\r\nToneMapPeakNits=900\r\n", result)

    def test_addon_spellings(self):
        with tempfile.TemporaryDirectory() as folder:
            unity = Path(folder) / "renodx-unityengine.addon64"
            unity.write_bytes(b"\0toneMapPeakNits\0")
            unreal = Path(folder) / "renodx-ue-extended.addon64"
            unreal.write_bytes(b"\0ToneMapPeakNits\0")
            self.assertEqual(hdr.addon_spellings([unity]), ("toneMapPeakNits",))
            self.assertEqual(hdr.addon_spellings([unreal]), ("ToneMapPeakNits",))
            self.assertEqual(hdr.addon_spellings([unity, unreal]), hdr.SPELLINGS)
            self.assertEqual(hdr.addon_spellings([]), hdr.SPELLINGS)


class SectionValueTests(unittest.TestCase):
    def test_ini_section(self):
        self.assertEqual(hdr.set_section_value("[GENERAL]\nA=1\n", "Luma", "ScenePeakWhite", "1000"),
                         "[GENERAL]\nA=1\n\n[Luma]\nScenePeakWhite=1000\n")
        self.assertEqual(hdr.set_section_value("[LUMA]\nscenepeakwhite=5\n[X]\n", "Luma", "ScenePeakWhite", "900"),
                         "[LUMA]\nscenepeakwhite=900\n[X]\n")
        self.assertEqual(hdr.set_section_value("[Luma]\nB=1\n\n[X]\n", "Luma", "ScenePeakWhite", "900"),
                         "[Luma]\nB=1\nScenePeakWhite=900\n\n[X]\n")

    def test_toml(self):
        self.assertEqual(hdr.set_section_value("", "Luma", "ScenePeakWhite", "1000", " = "),
                         "[Luma]\nScenePeakWhite = 1000\n")
        text = '[Luma]\nDisplayMode = 1\nScenePeakWhite = 400\n\n[Other]\nScenePeakWhite = 3\n'
        self.assertEqual(hdr.set_section_value(text, "Luma", "ScenePeakWhite", "1000", " = "),
                         '[Luma]\nDisplayMode = 1\nScenePeakWhite = 1000\n\n[Other]\nScenePeakWhite = 3\n')


class DisplayTests(unittest.TestCase):
    def test_edid(self):
        self.assertIsNone(hdr.edid_peak_nits(edid_with_peak(None)))
        self.assertIsNone(hdr.edid_peak_nits(bytes(128)))
        self.assertEqual(hdr.edid_peak_nits(edid_with_peak(128)), 800)  # 50 * 2^(128/32)

    def test_display_prefers_kde_override(self):
        with tempfile.TemporaryDirectory() as folder:
            drm = Path(folder) / "drm"
            for name, status, code in (("card1-DP-1", "connected", 128), ("card1-HDMI-A-2", "connected", None),
                                       ("card1-DP-2", "disconnected", 160)):
                (drm / name).mkdir(parents=True)
                (drm / name / "status").write_text(status + "\n")
                (drm / name / "edid").write_bytes(edid_with_peak(code))
            config = Path(folder) / "kwinoutputconfig.json"
            self.assertEqual(hdr.display_peak_nits(drm, config), (800, "the display"))
            config.write_text('[{"name": "outputs", "data": [{"connectorName": "HDMI-A-2", '
                              '"maxPeakBrightnessOverride": 2000}, {"connectorName": "DP-2", '
                              '"maxPeakBrightnessOverride": 4000}]}]')
            self.assertEqual(hdr.display_peak_nits(drm, config), (2000, "KDE's display settings"))
            self.assertIsNone(hdr.display_peak_nits(Path(folder) / "none", config))


if __name__ == "__main__":
    unittest.main()
