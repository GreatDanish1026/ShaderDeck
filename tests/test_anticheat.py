import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shaderdeck import anticheat
from shaderdeck.models import Game


def _kv(vac: bool, keys: list[str] | None) -> bytes:
    """appinfo { common { name "X" category { category_8 "1" } } } in binary KeyValues."""
    def key(name: str) -> bytes:
        if keys is None:
            return name.encode() + b"\0"
        if name not in keys:
            keys.append(name)
        return struct.pack("<i", keys.index(name))
    body = b"\0" + key("appinfo") + b"\0" + key("common") + b"\1" + key("name") + b"Game\0"
    body += b"\0" + key("category")
    if vac:
        body += b"\1" + key("category_8") + b"1\0"
    body += b"\1" + key("category_2") + b"1\0" + b"\x08" + b"\x08" + b"\x08" + b"\x08"
    return body


def _appinfo(version: int, apps: dict[int, bool]) -> bytes:
    keys: list[str] | None = [] if version == 0x07564429 else None
    after = 40 if version == 0x07564427 else 60
    entries = b""
    for app_id, vac in apps.items():
        kv = _kv(vac, keys)
        entries += struct.pack("<II", app_id, after + len(kv)) + bytes(after) + kv
    entries += struct.pack("<I", 0)
    if keys is None:
        return struct.pack("<II", version, 1) + entries
    table_offset = 16 + len(entries)
    table = struct.pack("<I", len(keys)) + b"".join(k.encode() + b"\0" for k in keys)
    return struct.pack("<IIq", version, 1, table_offset) + entries + table


class AppInfoTests(unittest.TestCase):
    def test_versions(self):
        with tempfile.TemporaryDirectory() as folder:
            for version in (0x07564427, 0x07564428, 0x07564429):
                path = Path(folder) / f"{version:x}.vdf"
                path.write_bytes(_appinfo(version, {730: True, 1091500: False, 5: True}))
                self.assertEqual(anticheat.read_appinfo(path, [730, 1091500, 99]), {730: True, 1091500: False})
            other = Path(folder) / "new.vdf"
            other.write_bytes(struct.pack("<II", 0x0756442A, 1) + bytes(64))
            self.assertEqual(anticheat.read_appinfo(other, [730]), {})
            self.assertEqual(anticheat.read_appinfo(Path(folder) / "missing.vdf", [730]), {})
            broken = Path(folder) / "broken.vdf"
            broken.write_bytes(_appinfo(0x07564428, {730: True})[:-30])
            self.assertEqual(anticheat.read_appinfo(broken, [730]), {})

    def test_store_response(self):
        document = {"730": {"success": True, "data": {"categories": [{"id": 1}, {"id": 8}]}},
                    "1": {"success": False}}
        self.assertTrue(anticheat.store_vac(document, "730"))
        self.assertIsNone(anticheat.store_vac(document, "1"))
        self.assertFalse(anticheat.store_vac({"2": {"success": True, "data": {}}}, "2"))


class VacServiceTests(unittest.TestCase):
    def test_lookup_order_and_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "Steam"
            (root / "appcache").mkdir(parents=True)
            (root / "appcache/appinfo.vdf").write_bytes(_appinfo(0x07564428, {730: True}))
            service = anticheat.VacService(Path(folder) / "cache", [root])
            steam = lambda app_id: Game(f"steam:{app_id}", "G", "Steam", Path(folder), None, app_id=app_id)  # noqa: E731
            with mock.patch.object(anticheat.net, "fetch_json",
                                   return_value={"440": {"success": True, "data": {"categories": [{"id": 8}]}}}) as fetch:
                self.assertTrue(service.lookup(steam("730")))
                fetch.assert_not_called()
                self.assertTrue(service.lookup(steam("440")))
                self.assertEqual(fetch.call_count, 1)
                self.assertTrue(service.lookup(steam("440")))
                self.assertEqual(fetch.call_count, 1)
            self.assertIsNone(service.lookup(Game("lutris:1", "G", "Lutris", Path(folder), None)))
            # A new session reads the saved answers; offline with no answer gives None.
            again = anticheat.VacService(Path(folder) / "cache", [root])
            with mock.patch.object(anticheat.net, "fetch_json", side_effect=OSError("offline")):
                self.assertTrue(again.lookup(steam("440")))
                self.assertIsNone(again.lookup(steam("999")))


if __name__ == "__main__":
    unittest.main()
