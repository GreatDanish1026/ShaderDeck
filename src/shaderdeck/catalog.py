from __future__ import annotations

import html
import json
import re
import unicodedata
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path

from .models import LumaMod, RenoDxMod


RENODX_WIKI_RAW = "https://raw.githubusercontent.com/wiki/clshortfuse/renodx/Mods.md"
LUMA_WIKI_RAW = "https://raw.githubusercontent.com/wiki/Filoppi/Luma-Framework/Home.md"
LUMA_LATEST_API = "https://api.github.com/repos/Filoppi/Luma-Framework/releases/latest"
LUMA_RELEASES_PAGE = "https://github.com/Filoppi/Luma-Framework/releases/latest"
UE_EXTENDED_URL = "https://marat569.github.io/renodx/renodx-ue-extended.addon64"
UNITY_URL = "https://github.com/NotVoosh/renodx-unity/releases/download/snapshot/renodx-unityengine.addon{architecture}"
SOURCE_URL = "https://github.com/CommandGenius/renodx/releases/download/snapshot/renodx-sourceengine.addon{architecture}"
_DIRECT_ADDON = re.compile(r"https?://[^\s)]+?\.addon(?:32|64)(?:\?[^\s)]*)?", re.I)
_MARKDOWN_LINK = re.compile(r"\[[^]]*]\((https?://[^)]+)\)")

def normalize_name(value: str) -> str:
    value = re.sub(r"[™®©]", "", html.unescape(value))
    value = unicodedata.normalize("NFKD", value).casefold()
    value = re.sub(
        r"\b(game of the year edition|game of the year|ultimate edition|definitive edition|goty|remastered|edition)\b",
        "", value,
    )
    return re.sub(r"[^a-z0-9]+", "", value)


def parse_catalog(markdown: str) -> list[RenoDxMod]:
    mods: list[RenoDxMod] = []
    for line in markdown.splitlines():
        if not line.startswith("|") or line.startswith("| :") or "Maintainer" in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 4:
            continue
        name = re.sub(r"\[([^]]+)]\([^)]+\)", r"\1", cells[0]).strip()
        if not name or name.lower() == "name":
            continue
        direct = _DIRECT_ADDON.search(cells[2])
        # Catalog buttons use nested image links. Collect every URL so the
        # outer Nexus/GitHub destination wins over its shields.io badge image.
        links = re.findall(r"https?://[^)\s]+", cells[2])
        url = direct.group(0) if direct else None
        source_url = url or next(
            (link for link in links if "nexusmods.com" in link.casefold()),
            next((link for link in links if "github.com" in link.casefold()), links[0] if links else None),
        )
        status = "working" if ("white_check_mark" in cells[3] or "✅" in cells[3]) else (
            "in-progress" if ("construction" in cells[3] or "🚧" in cells[3]) else "unknown"
        )
        mods.append(RenoDxMod(name=name, url=url, status=status, maintainer=cells[1], source_url=source_url))
    return mods


def match_mod(game_name: str, mods: list[RenoDxMod]) -> tuple[RenoDxMod | None, float]:
    needle = normalize_name(game_name)
    if not needle:
        return None, 0.0
    exact = next((mod for mod in mods if normalize_name(mod.name) == needle), None)
    if exact:
        return exact, 1.0
    ranked = sorted(
        ((SequenceMatcher(None, needle, normalize_name(mod.name)).ratio(), mod) for mod in mods),
        key=lambda item: item[0], reverse=True,
    )
    if ranked and ranked[0][0] >= 0.86:
        return ranked[0][1], ranked[0][0]
    return None, ranked[0][0] if ranked else 0.0


def generic_ue_extended() -> RenoDxMod:
    return RenoDxMod(
        name="UE Extended (generic)", url=UE_EXTENDED_URL, status="working",
        maintainer="Marat", source_url="https://github.com/marat569/renodx",
    )


def generic_unity(architecture: int) -> RenoDxMod:
    return RenoDxMod(
        name=f"Unity Engine (generic, {architecture}-bit)",
        url=UNITY_URL.format(architecture=architecture), status="working",
        maintainer="NotVoosh", source_url="https://github.com/NotVoosh/renodx-unity",
    )


def generic_source(architecture: int) -> RenoDxMod:
    return RenoDxMod(
        name=f"Source Engine (generic, {architecture}-bit)",
        url=SOURCE_URL.format(architecture=architecture), status="working",
        maintainer="CommandGenius", source_url="https://github.com/CommandGenius/renodx",
    )


def parse_luma_catalog(markdown: str) -> list[LumaMod]:
    mods: list[LumaMod] = []
    in_completed = False
    for line in markdown.splitlines():
        if line.strip() == "# Completed Mods":
            in_completed = True
            continue
        if in_completed and line.startswith("# "):
            break
        if not in_completed or not line.startswith("|") or line.startswith("|-") or "Download Link" in line:
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not cells[0]:
            continue
        links = _MARKDOWN_LINK.findall(cells[2].replace("[![", "["))
        # Nested image links do not fit the simple Markdown regex; URLs themselves are unambiguous.
        urls = re.findall(r"https?://[^)\s]+", cells[2])
        direct = next((url for url in urls if url.casefold().endswith(".zip")), None)
        source = direct or next((url for url in urls if "nexusmods.com" in url or "discord" in url), None)
        status = "in-progress" if "🚧" in cells[3] else "working" if "✅" in cells[3] else "unknown"
        notes = re.sub(r"<br\s*/?>", "\n", cells[4], flags=re.I)
        mods.append(LumaMod(
            name=cells[0], url=direct, status=status, author=cells[1],
            source_url=source or (links[0] if links else None), notes=notes,
        ))
    return mods


def match_luma(game_name: str, mods: list[LumaMod]) -> tuple[LumaMod | None, float]:
    needle = normalize_name(game_name)
    exact = next((mod for mod in mods if normalize_name(mod.name) == needle), None)
    if exact:
        return exact, 1.0
    ranked = sorted(
        ((SequenceMatcher(None, needle, normalize_name(mod.name)).ratio(), mod) for mod in mods),
        key=lambda item: item[0], reverse=True,
    )
    if ranked and ranked[0][0] >= 0.86:
        return ranked[0][1], ranked[0][0]
    return None, ranked[0][0] if ranked else 0.0


def merge_luma_release_assets(mods: list[LumaMod], release: dict[str, object]) -> list[LumaMod]:
    assets: dict[str, str] = {}
    release_mods: list[LumaMod] = []
    excluded = {"generic mod", "unreal engine", "unity engine", "graphics analyzer"}
    for value in release.get("assets", []):  # type: ignore[union-attr]
        if not isinstance(value, dict):
            continue
        filename, url = str(value.get("name", "")), str(value.get("browser_download_url", ""))
        lower = filename.casefold()
        if not filename.startswith("Luma-") or not lower.endswith(".zip") or "-test" in lower or "-dev" in lower or not url:
            continue
        assets[filename.casefold()] = url
        stem = filename[5:-4]
        stem = re.sub(r"-x(?:32|64)$", "", stem, flags=re.I)
        name = stem.replace("_", " ").replace(".s ", "'s ").strip()
        if name.casefold() not in excluded:
            release_mods.append(LumaMod(name=name, url=url, status="working", source_url=LUMA_RELEASES_PAGE))

    merged: list[LumaMod] = []
    known: set[str] = set()
    for mod in mods:
        known.add(normalize_name(mod.name))
        if mod.url and "github.com/Filoppi/Luma-Framework/releases/" in mod.url:
            filename = Path(mod.url.split("?", 1)[0]).name.casefold()
            current = assets.get(filename)
            if current:
                mod.url = current
            else:
                mod.url = None
                mod.source_url = LUMA_RELEASES_PAGE
                mod.notes = (mod.notes + "\nCurrent release asset unavailable; check the releases page.").strip()
        merged.append(mod)
    for mod in release_mods:
        normalized = normalize_name(mod.name)
        if normalized not in known:
            known.add(normalized)
            merged.append(mod)
    return merged


class CatalogService:
    def __init__(self, cache_dir: Path):
        self.cache_file = cache_dir / "renodx-mods.md"

    def fetch(self) -> list[RenoDxMod]:
        request = urllib.request.Request(RENODX_WIKI_RAW, headers={"User-Agent": "ShaderDeck/0.1"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                content = response.read().decode("utf-8")
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(content)
        except (OSError, UnicodeError):
            if not self.cache_file.exists():
                raise
            content = self.cache_file.read_text()
        return parse_catalog(content)

    def fetch_luma(self) -> list[LumaMod]:
        cache_file = self.cache_file.with_name("luma-mods.md")
        release_cache = self.cache_file.with_name("luma-release.json")
        request = urllib.request.Request(LUMA_WIKI_RAW, headers={"User-Agent": "ShaderDeck/0.2"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                content = response.read().decode("utf-8")
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(content)
        except (OSError, UnicodeError):
            if not cache_file.exists():
                raise
            content = cache_file.read_text()
        release_request = urllib.request.Request(LUMA_LATEST_API, headers={"User-Agent": "ShaderDeck/0.2"})
        try:
            with urllib.request.urlopen(release_request, timeout=20) as response:
                release = json.loads(response.read())
            release_cache.write_text(json.dumps(release))
        except (OSError, ValueError):
            try:
                release = json.loads(release_cache.read_text())
            except (OSError, ValueError):
                release = {}
        return merge_luma_release_assets(parse_luma_catalog(content), release)
