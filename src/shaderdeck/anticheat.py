"""Valve Anti-Cheat: which Steam games use it, so ShaderDeck can warn before installing mods.

Steam marks VAC games with store category 8. RHI reads it from Steam's binary app cache
(appcache/appinfo.vdf, versions 39-41: appinfo › common › category › category_8); recent Steam
clients replaced that file with an undocumented appcache/appinfo/ folder, so the public store API
(appdetails, categories only) is the fallback. Answers are kept for 30 days in cache/vac.json.
"""
from __future__ import annotations

import json
import struct
import threading
import time
from collections.abc import Iterable
from pathlib import Path

from . import net

STORE_URL = "https://store.steampowered.com/api/appdetails?appids={}&filters=categories"
VAC_CATEGORY = 8
MAX_AGE = 30 * 24 * 3600
_V39, _V40, _V41 = 0x07564427, 0x07564428, 0x07564429
_MAX_DEPTH = 32


# -- appinfo.vdf -------------------------------------------------------------------------------
def read_appinfo(path: Path, app_ids: Iterable[int]) -> dict[int, bool]:
    """app id → VAC, for the wanted apps in a Steam appinfo.vdf; unknown versions and damage give {}."""
    wanted = set(app_ids)
    result: dict[int, bool] = {}
    try:
        data = path.read_bytes()
    except OSError:
        return result
    if len(data) < 8 or not wanted:
        return result
    magic = struct.unpack_from("<I", data, 0)[0]
    if magic not in (_V39, _V40, _V41):
        return result
    position = 8
    keys: list[str] | None = None
    if magic == _V41:
        if len(data) < 16:
            return result
        table = struct.unpack_from("<q", data, 8)[0]
        position = 16
        if not position < table < len(data):
            return result
        keys = _string_table(data, table)
    after_size = 40 if magic == _V39 else 60
    while position + 8 <= len(data) and wanted:
        app_id, size = struct.unpack_from("<II", data, position)
        if app_id == 0:
            break
        position += 8
        following = position + size
        if following > len(data) or size < after_size:
            break
        if app_id in wanted:
            wanted.discard(app_id)
            try:
                result[app_id] = _has_vac(data[position + after_size:following], keys)
            except (ValueError, IndexError, struct.error):
                pass
        position = following
    return result


def _string_table(data: bytes, offset: int) -> list[str]:
    count = struct.unpack_from("<I", data, offset)[0]
    strings, position = [], offset + 4
    for _ in range(min(count, 1_000_000)):
        end = data.find(b"\0", position)
        if end < 0:
            break
        strings.append(data[position:end].decode("utf-8", "replace"))
        position = end + 1
    return strings


def _has_vac(kv: bytes, keys: list[str] | None) -> bool:
    found = False

    def read_key(position: int) -> tuple[str, int]:
        if keys is None:
            end = kv.index(b"\0", position)
            return kv[position:end].decode("utf-8", "replace"), end + 1
        index = struct.unpack_from("<i", kv, position)[0]
        if not 0 <= index < len(keys):
            raise ValueError("key outside the string table")
        return keys[index], position + 4

    def walk(position: int, path: str, depth: int) -> int:
        nonlocal found
        if depth > _MAX_DEPTH:
            raise ValueError("KeyValues nested too deeply")
        while position < len(kv):
            kind = kv[position]
            position += 1
            if kind in (8, 11):
                return position
            key, position = read_key(position)
            here = f"{path}/{key}".lower() if path else key.lower()
            if kind == 0:
                position = walk(position, here, depth + 1)
            elif kind == 1:
                end = kv.index(b"\0", position)
                if here == "appinfo/common/category/category_8" and kv[position:end] == b"1":
                    found = True
                position = end + 1
            elif kind == 2:
                if here == "appinfo/common/category/category_8" and struct.unpack_from("<i", kv, position)[0]:
                    found = True
                position += 4
            elif kind in (3, 4, 6):
                position += 4
            elif kind in (7, 10):
                position += 8
            else:
                raise ValueError(f"unknown KeyValues type {kind}")
        return position

    walk(0, "", 0)
    return found


def store_vac(document: object, app_id: str) -> bool | None:
    """VAC from a store appdetails response; None when the store doesn't know the app."""
    entry = document.get(str(app_id)) if isinstance(document, dict) else None
    if not isinstance(entry, dict) or not entry.get("success"):
        return None
    categories = (entry.get("data") or {}).get("categories") or []
    return any(isinstance(item, dict) and item.get("id") == VAC_CATEGORY for item in categories)


# -- Service ---------------------------------------------------------------------------------
class VacService:
    def __init__(self, cache_dir: Path, steam_roots: Iterable[Path] | None = None):
        self.path = cache_dir / "vac.json"
        self._roots = list(steam_roots) if steam_roots is not None else None
        self._lock = threading.Lock()
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        self._cache: dict[str, list] = data if isinstance(data, dict) else {}

    def _appinfo_paths(self) -> list[Path]:
        from .discovery import steam_roots

        return [root / "appcache" / "appinfo.vdf" for root in (self._roots or steam_roots())]

    def lookup(self, game) -> bool | None:
        """True when a Steam game uses VAC; None when not a Steam game or nothing could be found out.
        Blocking (file read or one request): call from a worker thread."""
        app_id = str(getattr(game, "app_id", "") or "")
        if getattr(game, "store", "") != "Steam" or not app_id.isdigit():
            return None
        with self._lock:
            cached = self._cache.get(app_id)
        if isinstance(cached, list) and len(cached) == 2 and time.time() - cached[1] < MAX_AGE:
            return bool(cached[0])
        vac = None
        for path in self._appinfo_paths():
            found = read_appinfo(path, [int(app_id)])
            if int(app_id) in found:
                vac = found[int(app_id)]
                break
        if vac is None:
            try:
                vac = store_vac(net.fetch_json(STORE_URL.format(app_id), timeout=10), app_id)
            except Exception:  # noqa: BLE001 - offline: fall back to an older answer
                vac = None
        if vac is None:
            return bool(cached[0]) if isinstance(cached, list) and cached else None
        with self._lock:
            self._cache[app_id] = [vac, time.time()]
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_suffix(".tmp")
                temporary.write_text(json.dumps(self._cache))
                temporary.replace(self.path)
            except OSError:
                pass
        return vac
