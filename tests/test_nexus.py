import io
import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

from shaderdeck import nexus
from shaderdeck.nexus import (
    DESKTOP_ID, KeyRejected, NexusClient, NexusFile, NexusService, PremiumRequired, default_handler, files_page,
    main_file, parse_mod_url, parse_nxm, safe_file_name, set_default_handler, unused_path,
)
from shaderdeck.status import renodx_view
from shaderdeck.models import Game, RenoDxMod


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, answers):
        self.answers = answers
        self.requests = []

    def __call__(self, request, timeout=0):
        self.requests.append(request)
        answer = self.answers[request.full_url.split("?")[0].removeprefix(nexus.API + "/")]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "error", {}, io.BytesIO())
        return Response(json.dumps(answer).encode())


FILES = {"files": [
    {"file_id": 10, "name": "Old", "version": "1", "category_name": "OLD_VERSION", "file_name": "old.zip",
     "uploaded_timestamp": 300},
    {"file_id": 11, "name": "Main A", "version": "1.1", "category_name": "MAIN", "file_name": "a.zip",
     "uploaded_timestamp": 100},
    {"file_id": 12, "name": "Main B", "version": "1.2", "category_name": "MAIN", "file_name": "RenoDX B.zip",
     "uploaded_timestamp": 200, "size_kb": 40},
    {"file_id": "bad"},
]}


class ParsingTests(unittest.TestCase):
    def test_mod_urls(self):
        self.assertEqual(parse_mod_url("https://www.nexusmods.com/cyberpunk2077/mods/123?tab=files"),
                         ("cyberpunk2077", 123))
        self.assertEqual(parse_mod_url("https://www.nexusmods.com/games/Stalker2HeartofChornobyl/mods/9"),
                         ("stalker2heartofchornobyl", 9))
        self.assertIsNone(parse_mod_url("https://github.com/clshortfuse/renodx"))
        self.assertIsNone(parse_mod_url(None))
        self.assertEqual(files_page("game", 5, 7, mod_manager=True),
                         "https://www.nexusmods.com/game/mods/5?tab=files&file_id=7&nmm=1")

    def test_nxm_links(self):
        link = parse_nxm("nxm://cyberpunk2077/mods/123/files/456?key=abc-DEF_1&expires=1900000000&user_id=7")
        self.assertEqual((link.domain, link.mod_id, link.file_id, link.key, link.expires, link.user_id),
                         ("cyberpunk2077", 123, 456, "abc-DEF_1", 1900000000, 7))
        self.assertFalse(link.expired)
        self.assertTrue(parse_nxm(f"nxm://g/mods/1/files/2?key=k&expires={int(time.time()) - 5}").expired)
        for bad in ("https://g/mods/1/files/2?key=k&expires=1", "nxm://g/mods/1/files/2?expires=1",
                    "nxm://g/mods/x/files/2?key=k&expires=1", "nxm://g/mods/1/files/2?key=k%26x&expires=1",
                    "nxm://../mods/1/files/2?key=k&expires=1"):
            self.assertIsNone(parse_nxm(bad), bad)

    def test_main_file_and_links(self):
        files = nexus.parse_files(FILES)
        self.assertEqual([item.file_id for item in files], [10, 11, 12])
        self.assertEqual(main_file(files).file_id, 12)
        self.assertIsNone(main_file([files[0]]))
        self.assertEqual(nexus.parse_links([{"URI": "https://cdn/x.zip"}, {"URI": "http://cdn/y"}, {}, "z"]),
                         ["https://cdn/x.zip"])
        self.assertEqual(safe_file_name("https://cdn/a/RenoDX%20Game%2F..%2Fx.zip?md5=1", "f"), "RenoDX Game_.._x.zip")
        self.assertEqual(safe_file_name("https://cdn/", "fallback.zip"), "fallback.zip")


class ClientTests(unittest.TestCase):
    def test_requests_and_errors(self):
        opener = FakeOpener({"users/validate.json": {"name": "Tester", "is_premium": True, "email": "x"},
                             "games/g/mods/1/files.json": FILES,
                             "games/g/mods/1/files/12/download_link.json": [{"URI": "https://cdn/b.zip"}]})
        client = NexusClient("secret", opener)
        user = client.validate()
        self.assertEqual((user.name, user.premium), ("Tester", True))
        self.assertEqual(opener.requests[0].get_header("Apikey"), "secret")
        self.assertEqual(opener.requests[0].get_header("Application-name"), "ShaderDeck")
        self.assertEqual(len(client.files("g", 1)), 3)
        self.assertEqual(client.download_links("g", 1, 12, "k", 99), ["https://cdn/b.zip"])
        self.assertIn("key=k&expires=99", opener.requests[-1].full_url)
        with self.assertRaises(KeyRejected):
            NexusClient("bad", FakeOpener({"users/validate.json": 401})).validate()
        with self.assertRaises(PremiumRequired):
            NexusClient("free", FakeOpener({"games/g/mods/1/files/2/download_link.json": 403})).download_links("g", 1, 2)

    def test_service_downloads(self):
        class Settings:
            nexus_api_key = "key"
            nexus_account = ("Tester", True)

        downloaded = []

        def download(url, target, label):
            downloaded.append(url)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"zip")
            return target

        opener = FakeOpener({"games/g/mods/1/files.json": FILES,
                             "games/g/mods/1/files/12/download_link.json": [{"URI": "https://cdn/RenoDX%20B.zip"}]})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            service = NexusService(Settings(), root / "cache", download)
            service.client = lambda: NexusClient("key", opener)
            self.assertTrue(service.premium)
            path, chosen = service.download_main("g", 1)
            self.assertEqual((path.name, chosen.file_id), ("RenoDX B.zip", 12))
            service.download_main("g", 1)  # cached: no second download
            self.assertEqual(len(downloaded), 1)
            folder = root / "Downloads"
            folder.mkdir()
            (folder / "RenoDX B.zip").write_bytes(b"older")
            link = parse_nxm("nxm://g/mods/1/files/12?key=k&expires=4000000000")
            saved = service.download_nxm(link, folder)
            self.assertEqual(saved.name, "RenoDX B (2).zip")
            self.assertEqual(unused_path(folder, "new.zip").name, "new.zip")


class HandlerTests(unittest.TestCase):
    def test_set_and_restore(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / ".config/mimeapps.list"
            path.parent.mkdir()
            path.write_text("[Default Applications]\ntext/html=firefox.desktop;\nx-scheme-handler/nxm=vortex.desktop;\n\n"
                            "[Added Associations]\nx-scheme-handler/nxm=vortex.desktop;\n")
            previous = default_handler(path)
            self.assertEqual(previous, "vortex.desktop")
            set_default_handler(path, DESKTOP_ID)
            self.assertEqual(default_handler(path), DESKTOP_ID)
            self.assertTrue(nexus.handler_enabled(Path(temporary)))
            self.assertIn(f"x-scheme-handler/nxm={DESKTOP_ID};vortex.desktop;", path.read_text())
            self.assertIn("text/html=firefox.desktop;", path.read_text())
            set_default_handler(path, previous)
            text = path.read_text()
            self.assertEqual(default_handler(path), "vortex.desktop")
            self.assertNotIn(DESKTOP_ID, text)
            self.assertIn("text/html=firefox.desktop;", text)

    def test_no_previous_handler(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "mimeapps.list"
            set_default_handler(path, DESKTOP_ID)
            self.assertEqual(default_handler(path), DESKTOP_ID)
            set_default_handler(path, None)
            self.assertIsNone(default_handler(path))
            self.assertNotIn("nxm", path.read_text())


class ViewTests(unittest.TestCase):
    def test_premium_installs_nexus_only_addons(self):
        from shaderdeck.status import ModMatch
        game = Game("steam:1", "Game", "Steam", Path("/g"), Path("/g/Game.exe"), executables=[Path("/g/Game.exe")])
        mod = RenoDxMod("Game", None, source_url="https://www.nexusmods.com/game/mods/1")
        match = ModMatch(mod, 1.0)
        self.assertEqual(renodx_view(game, None, None, match, None, True).action, "Get add-on…")
        view = renodx_view(game, None, None, match, None, True, direct_nexus=True)
        self.assertEqual((view.badge, view.action), ("Nexus Mods", "Install with ReShade"))


if __name__ == "__main__":
    unittest.main()
