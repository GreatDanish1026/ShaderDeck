import tempfile
import unittest
from pathlib import Path

from shaderdeck.ini_templates import IniTemplateError, TemplateLibrary, parse_ini_template


class IniTemplateTests(unittest.TestCase):
    def test_parser_accepts_comments_and_sections(self):
        values = parse_ini_template(
            "; display preset\n[GENERAL]\nEffectSearchPaths = .\\reshade-shaders\n\n"
            "# capture settings\n[SCREENSHOT]\nSavePath=/tmp/captures\n"
        )
        self.assertEqual(values["GENERAL"]["EffectSearchPaths"], ".\\reshade-shaders")
        self.assertEqual(values["SCREENSHOT"]["SavePath"], "/tmp/captures")

    def test_parser_rejects_malformed_or_empty_files(self):
        for content in ("", "Key=Value\n", "[GENERAL]\nnot-a-setting\n"):
            with self.subTest(content=content), self.assertRaises(IniTemplateError):
                parse_ini_template(content)

    def test_library_imports_valid_templates_without_overwriting(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = TemplateLibrary(root / "library")
            first = root / "Cinema?.ini"
            first.write_text("[GENERAL]\nPresetPath=First.ini\n")
            second = root / "other" / "Cinema?.ini"
            second.parent.mkdir()
            second.write_text("[GENERAL]\nPresetPath=Second.ini\n")

            imported = library.import_template(first)
            duplicate = library.import_template(first)
            collision = library.import_template(second)

            self.assertEqual(imported, duplicate)
            self.assertEqual(imported.name, "Cinema_.ini")
            self.assertEqual(collision.name, "Cinema_ (2).ini")
            self.assertEqual([path.name for path in library.templates()], ["Cinema_ (2).ini", "Cinema_.ini"])


if __name__ == "__main__":
    unittest.main()
