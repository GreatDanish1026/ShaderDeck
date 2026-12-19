"""Per-game compatibility rules from RHI's community data.

RHI (https://github.com/RankFTW/RHI, GPL-3.0) publishes a manifest of per-game
install rules and a RenoDX database (maintained by Scrungus and the RHI team).
ShaderDeck reads the parts that apply on Linux: install warnings and notes,
where ReShade goes, graphics API and DLL overrides, UE-Extended/Unity add-on
settings, extra RenoDX download links, and names that aren't games.

The data is external and its format can change, so every field is validated
and anything malformed is skipped rather than trusted. A snapshot ships with
ShaderDeck; the live copy is revalidated with ETags (see ``net.py``).
"""
from __future__ import annotations

import html
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field, replace
from importlib.resources import files
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from . import net
from .models import RenoDxMod

RHI_RAW = "https://raw.githubusercontent.com/RankFTW/RHI/main/"
RHI_DB_RAW = "https://raw.githubusercontent.com/RankFTW/rhi-repo/main/database/"
# kind → (URL, bundled snapshot). Only the GPL-3.0 manifest is bundled: rhi-repo (the RenoDX
# databases by Scrungus) has no license, so those are downloaded at runtime only, as RHI does.
SOURCES = {
    "manifest": (RHI_RAW + "manifest-v2.json", "rhi-manifest.json"),
    "renodx": (RHI_DB_RAW + "RenoDXdb.json", None),
    "unreal": (RHI_DB_RAW + "RenoDXdb-unreal.json", None),
    "unity": (RHI_DB_RAW + "RenoDXdb-unity.json", None),
    "source": (RHI_DB_RAW + "RenoDXdb-source.json", None),
}
MAX_TEXT = 2000
UE_EXTENDED_URL = "https://marat569.github.io/renodx/renodx-ue-extended.addon64"

# RHI graphics API names → ReShade proxy DLL.
API_PROXIES = {
    "DX9": "d3d9.dll", "DX10": "dxgi.dll", "DX11": "dxgi.dll", "DX12": "dxgi.dll",
    "DX11, DX12": "dxgi.dll", "VLK": "vulkan-1.dll", "OGL": "opengl32.dll",
}
# Proxies ShaderDeck can install (RHI also uses d3d12.dll and dinput8.dll).
SUPPORTED_PROXIES = {"dxgi.dll", "d3d11.dll", "d3d10.dll", "d3d9.dll", "opengl32.dll", "vulkan-1.dll"}

# [renodx] keys RHI seeds for UE-Extended. Empty values leave the choice to the add-on.
UE_RENODX_DEFAULTS = {
    "DumpLUTShaders": "0", "ForceBorderless": "1", "FxUpgradeRender": "1",
    "PreventFullscreen": "1", "SettingsMode": "2",
    **{f"Upgrade_{name}": "" for name in (
        "B10G10R10A2_UNORM", "B8G8R8A8_TYPELESS", "B8G8R8A8_UNORM", "B8G8R8A8_UNORM_SRGB",
        "CopyDestinations", "R10G10B10A2_TYPELESS", "R10G10B10A2_UNORM", "R11G11B10_FLOAT",
        "R16G16B16A16_TYPELESS", "R8G8B8A8_SNORM", "R8G8B8A8_TYPELESS", "R8G8B8A8_UNORM",
        "R8G8B8A8_UNORM_SRGB", "SwapChainCompatibility", "UseSCRGB",
    )},
}
_SIZE_VALUES = {"output size": "1", "output ratio": "2", "any size": "3"}
_DIRECT_KEYS = {
    "proxy_revert_state", "forceborderless", "preventfullscreen", "settingsmode",
    "set_path", "fxupgraderender",
}
_INI_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_.]{0,80}$")
_INI_VALUE = re.compile(r"^[A-Za-z0-9_.,\- ]{0,120}$")


def rule_key(name: str) -> str:
    """Normalize a game name without dropping words like "Remastered".

    Catalog matching strips edition words, but rules are game-specific: a
    warning for "The Sinking City Remastered" must not apply to the original.
    """
    value = re.sub(r"[™®©]", "", html.unescape(name))
    value = unicodedata.normalize("NFKD", value).casefold()
    return re.sub(r"[^a-z0-9]+", "", value)


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:MAX_TEXT] if value else None


def _url(value: object) -> str | None:
    text = _text(value)
    if not text:
        return None
    parsed = urlparse(text)
    return text if parsed.scheme == "https" and parsed.netloc else None


def _backticks(value: str | None) -> list[str]:
    return [token.strip() for token in re.findall(r"`([^`]*)`", value or "") if token.strip()]


def parse_unreal_upgrades(value: str | None) -> dict[str, str]:
    """RHI's "`FORMAT` `Output Size`" pairs → [renodx] keys and values."""
    tokens = _backticks(value)
    result: dict[str, str] = {}
    index = 0
    while index + 1 < len(tokens):
        raw_key, raw_value = tokens[index], tokens[index + 1].casefold()
        mapped = _SIZE_VALUES.get(raw_value) or (raw_value if raw_value.isdigit() else None)
        if mapped is None:
            index += 1
            continue
        key = raw_key.replace(" ", "_")
        if not (key.casefold().startswith("upgrade_") or key.casefold() in _DIRECT_KEYS):
            key = f"Upgrade_{key}"
        if _INI_KEY.match(key):
            result[key] = mapped
        index += 2
    return result


def parse_unity_upgrades(value: str | None) -> dict[str, str]:
    """Unity entries: keys optionally followed by a size word or 0-2."""
    tokens = _backticks(value)
    result: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        key = tokens[index].replace(" ", "_")
        index += 1
        mapped = ""
        if index < len(tokens):
            token = tokens[index].casefold()
            if token in _SIZE_VALUES or token in {"0", "1", "2"}:
                mapped = _SIZE_VALUES.get(token, token)
                index += 1
        if _INI_KEY.match(key):
            result[key] = mapped
    return result


@dataclass(frozen=True, slots=True)
class Note:
    text: str
    url: str | None = None
    label: str | None = None


@dataclass(frozen=True, slots=True)
class RenoDxEntry:
    name: str
    status: str
    author: str
    url: str | None
    url32: str | None
    nexus_url: str | None
    discord_url: str | None
    discussion_url: str | None
    notes: str | None

    @property
    def page_url(self) -> str | None:
        return self.nexus_url or self.discord_url or self.discussion_url

    def mod(self, architecture: int = 64) -> RenoDxMod:
        url = self.url32 if architecture == 32 and self.url32 else self.url
        return RenoDxMod(
            name=self.name, url=url, status="working" if self.status == "done" else "in-progress",
            maintainer=self.author, source_url=self.page_url or url,
        )


@dataclass(frozen=True, slots=True)
class UnrealSetup:
    """How UE-Extended should be configured for one game.

    method: "native" (game has HDR: HDR path, no Engine.ini), "ini" (HDR path
    plus Engine.ini HDR keys), "upgrade" or None (SDR upgrade path).
    """
    method: str | None
    upgrades: dict[str, str]
    comments: str | None = None

    @property
    def sdr_path(self) -> bool:
        return self.method in (None, "upgrade")

    @property
    def engine_hdr(self) -> bool:
        return self.method == "ini"


@dataclass(frozen=True, slots=True)
class GameRules:
    """Everything the rules say about one game. Empty when nothing matches."""
    warnings: dict[str, str] = field(default_factory=dict)          # component → text
    notes: dict[str, tuple[Note, ...]] = field(default_factory=dict)  # component → notes
    native_hdr: bool = False
    install_dir: PurePosixPath | None = None
    launch_exe: str | None = None
    graphics_api: str | None = None
    proxy: str | None = None
    renodx: RenoDxEntry | None = None
    addon_url: str | None = None
    external: Note | None = None
    ue_extended: bool = False
    unreal: UnrealSetup | None = None
    ue_hdr: bool | None = None
    ue_lut: bool | None = None
    custom_engine_ini: bool = False
    engine_version: str | None = None
    unity_upgrades: dict[str, str] = field(default_factory=dict)
    renodx_ini: dict[str, str] = field(default_factory=dict)
    reshade_ini: dict[str, dict[str, str]] = field(default_factory=dict)
    reshade_version: str | None = None
    reshade_no_addons: bool = False

    def notes_for(self, component: str) -> tuple[Note, ...]:
        return self.notes.get(component, ())


EMPTY = GameRules()


def _ini_values(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): str(item) for key, item in value.items()
        if isinstance(key, str) and _INI_KEY.match(key) and isinstance(item, (str, int))
        and _INI_VALUE.match(str(item))
    }


def _note(value: object) -> Note | None:
    if isinstance(value, str):
        text = _text(value)
        return Note(text) if text else None
    if isinstance(value, dict):
        text = _text(value.get("notes"))
        if text:
            return Note(text, _url(value.get("notesUrl")), _text(value.get("notesUrlLabel")))
    return None


class RuleSet:
    def __init__(self, documents: dict[str, object], source: str = "bundled"):
        self.source = source
        manifest = documents.get("manifest")
        self.manifest = manifest if isinstance(manifest, dict) else {}
        self._rules: dict[str, GameRules] = {}
        self._lock = threading.Lock()
        self._mappings: dict[str, dict[str, object]] = {}
        self._sets: dict[str, set[str]] = {}
        self._blacklist = {rule_key(name) for name in self._strings("blacklist")}
        self._prefixes = tuple(
            prefix.casefold() for prefix in self._strings("blacklistPrefixes") if len(prefix) >= 3
        )
        self.renodx = self._renodx(documents.get("renodx"))
        self.unreal = self._keyed(documents.get("unreal"), self._unreal)
        self.unity = self._keyed(
            documents.get("unity"), lambda item: parse_unity_upgrades(_text(item.get("Upgrades"))) or None,
        )
        self.source_games = self._keyed(documents.get("source"), lambda item: True)

    # -- parsing -----------------------------------------------------------------
    def _strings(self, key: str) -> list[str]:
        value = self.manifest.get(key)
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    def _mapping(self, key: str) -> dict[str, object]:
        cached = self._mappings.get(key)
        if cached is None:
            value = self.manifest.get(key)
            cached = {
                rule_key(name): item for name, item in value.items() if isinstance(name, str)
            } if isinstance(value, dict) else {}
            self._mappings[key] = cached
        return cached

    def _set(self, key: str) -> set[str]:
        cached = self._sets.get(key)
        if cached is None:
            cached = self._sets[key] = {rule_key(name) for name in self._strings(key)}
        return cached

    @staticmethod
    def _keyed(value: object, parse) -> dict[str, object]:
        result: dict[str, object] = {}
        for item in value if isinstance(value, list) else []:
            if isinstance(item, dict) and isinstance(item.get("Name"), str):
                parsed = parse(item)
                if parsed is not None:
                    result[rule_key(item["Name"])] = parsed
        return result

    @staticmethod
    def _unreal(item: dict) -> UnrealSetup:
        method = _text(item.get("Method"))
        method = method.casefold() if method else None
        if method not in (None, "native", "ini", "upgrade"):
            method = None
        return UnrealSetup(method, parse_unreal_upgrades(_text(item.get("Upgrades"))), _text(item.get("Comments")))

    @staticmethod
    def _renodx(value: object) -> dict[str, RenoDxEntry]:
        result: dict[str, RenoDxEntry] = {}
        for item in value if isinstance(value, list) else []:
            if not isinstance(item, dict) or not _text(item.get("name")):
                continue
            entry = RenoDxEntry(
                name=_text(item["name"]) or "", status=(_text(item.get("status")) or "").casefold(),
                author=_text(item.get("author")) or "", url=_url(item.get("snapshotUrl")),
                url32=_url(item.get("snapshotUrl32")), nexus_url=_url(item.get("nexusUrl")),
                discord_url=_url(item.get("discordUrl")), discussion_url=_url(item.get("discussionUrl")),
                notes=_text(item.get("notes")),
            )
            if entry.url and not entry.url.casefold().split("?")[0].endswith((".addon64", ".addon32", ".addon", ".zip")):
                entry = replace(entry, url=None)
            result[rule_key(entry.name)] = entry
        return result

    # -- queries -----------------------------------------------------------------
    def is_blacklisted(self, name: str) -> bool:
        return rule_key(name) in self._blacklist or name.casefold().startswith(self._prefixes)

    def lookup(self, name: str) -> GameRules:
        key = rule_key(name)
        with self._lock:
            cached = self._rules.get(key)
        if cached is None:
            cached = self._build(key)
            with self._lock:
                self._rules[key] = cached
        return cached

    def _build(self, key: str) -> GameRules:
        if not key:
            return EMPTY
        get = lambda field_name: self._mapping(field_name).get(key)  # noqa: E731
        warnings: dict[str, str] = {}
        install_warnings = get("installWarnings")
        if isinstance(install_warnings, dict):
            for component in ("reshade", "renodx", "luma", "relimiter", "dc", "reframework"):
                text = _text(install_warnings.get(component))
                if text:
                    warnings[component] = text
        notes: dict[str, list[Note]] = {"reshade": [], "renodx": [], "luma": []}
        for field_name, component in (("gameNotes", "renodx"), ("reshadeGameInfo", "reshade"),
                                      ("lumaGameNotes", "luma"), ("lumaGameInfo", "luma")):
            note = _note(get(field_name))
            if note:
                notes[component].append(note)
        renodx = self.renodx.get(key)
        if renodx and renodx.notes:
            notes["renodx"].append(Note(renodx.notes))
        unreal = self.unreal.get(key)
        if isinstance(unreal, UnrealSetup) and unreal.comments:
            notes["renodx"].append(Note(f"UE-Extended: {unreal.comments}"))
        if _text(get("engineIniFiles")):
            notes["renodx"].append(Note(
                "This game needs a custom Engine.ini for UE-Extended, which ShaderDeck doesn't write yet. "
                "See RHI's notes for this game."
            ))
        native = key in self._set("nativeHdrGames")
        if native:
            notes["renodx"].insert(0, Note(
                "This game has its own HDR. Try it first: RenoDX is optional and may not improve on it."
            ))

        install_dir = None
        path = _text(get("installPathOverrides"))
        if path:
            candidate = PurePosixPath(path.replace("\\", "/"))
            if not candidate.is_absolute() and ".." not in candidate.parts:
                install_dir = candidate
        launch_exe = _text(get("launchExeOverrides"))
        if launch_exe and ("/" in launch_exe or "\\" in launch_exe or not launch_exe.casefold().endswith(".exe")):
            launch_exe = None
        api = _text(get("graphicsApiOverrides"))
        proxy = API_PROXIES.get(api or "")
        dll = get("dllNameOverrides")
        if isinstance(dll, dict):
            name = (_text(dll.get("reshade")) or "").casefold()
            if name in SUPPORTED_PROXIES:
                proxy = name
        external = None
        forced = get("forceExternalOnly")
        if isinstance(forced, dict) and _url(forced.get("url")):
            external = Note(_text(forced.get("label")) or "Get the mod", _url(forced.get("url")))
        compat = get("ueExtendedCompatibility")
        compat = compat if isinstance(compat, dict) else {}
        reshade_ini = get("reshadeIniOverrides")
        reshade_ini = {
            section: _ini_values(values) for section, values in reshade_ini.items()
            if isinstance(section, str) and _INI_KEY.match(section)
        } if isinstance(reshade_ini, dict) else {}
        legacy = _text(get("legacyReShadeVersions"))
        no_addons = key in self._set("noAddonReShadeGames")
        if no_addons:
            warnings.setdefault("reshade", "This game needs the ReShade build without add-on support, which "
                                           "ShaderDeck doesn't install. Its anti-cheat blocks add-ons.")
        if legacy and re.fullmatch(r"\d+(\.\d+){1,3}", legacy):
            # RHI's own note says it switched the channel itself, which ShaderDeck doesn't do.
            reshade_info = _note(get("reshadeGameInfo"))
            notes["reshade"] = [note for note in notes["reshade"] if note != reshade_info]
            notes["reshade"].append(Note(f"RHI's testers use ReShade {legacy} for this game; newer versions may not work."))
        else:
            legacy = None
        return GameRules(
            warnings=warnings,
            notes={component: tuple(items) for component, items in notes.items() if items},
            native_hdr=native, install_dir=install_dir, launch_exe=launch_exe,
            graphics_api=api if api in API_PROXIES else None, proxy=proxy,
            renodx=renodx, addon_url=_url(get("snapshotOverrides")), external=external,
            ue_extended=key in self._set("ueExtendedGames"),
            unreal=unreal if isinstance(unreal, UnrealSetup) else None,
            ue_hdr=compat.get("hdr") if isinstance(compat.get("hdr"), bool) else None,
            ue_lut=compat.get("lut") if isinstance(compat.get("lut"), bool) else None,
            custom_engine_ini=bool(_text(get("engineIniFiles"))),
            engine_version=_text(get("engineHintOverrides")),
            unity_upgrades=self.unity.get(key) or {},  # type: ignore[arg-type]
            renodx_ini=_ini_values(get("renodxIniOverrides")),
            reshade_ini=reshade_ini, reshade_version=legacy, reshade_no_addons=no_addons,
        )

    def merge_renodx(self, mods: list[RenoDxMod]) -> list[RenoDxMod]:
        """Add database mods the wiki catalog lacks, and fill in missing links."""
        from .catalog import normalize_name

        merged = list(mods)
        known = {normalize_name(mod.name): index for index, mod in enumerate(merged)}
        for entry in self.renodx.values():
            key = normalize_name(entry.name)
            index = known.get(key)
            if index is None:
                if entry.url or entry.page_url:
                    known[key] = len(merged)
                    merged.append(entry.mod())
                continue
            mod = merged[index]
            if not mod.url and entry.url:
                merged[index] = replace(
                    mod, url=entry.url, maintainer=mod.maintainer or entry.author,
                    source_url=mod.source_url or entry.page_url,
                )
            elif not mod.source_url and entry.page_url:
                merged[index] = replace(mod, source_url=entry.page_url)
        return merged


def bundled_documents() -> dict[str, object]:
    documents: dict[str, object] = {}
    for kind, (_url_value, filename) in SOURCES.items():
        documents[kind] = None
        if filename:
            try:
                documents[kind] = json.loads(files("shaderdeck.resources").joinpath(filename).read_bytes())
            except (OSError, ValueError):
                pass
    return documents


def starting_documents() -> dict[str, object]:
    """What's on disk: the last downloaded copies (works offline), else the bundled snapshot."""
    documents = bundled_documents()
    for kind, (url, _filename) in SOURCES.items():
        body = net.cached(url)
        if body:
            try:
                documents[kind] = json.loads(body)
            except ValueError:
                pass
    return documents


class RulesService:
    """Holds the current rules; starts from the bundled snapshot, then refreshes."""

    FRESH_SECONDS = 60.0

    def __init__(self, remote: bool = True):
        self.remote = remote
        self.current = RuleSet(starting_documents() if remote else bundled_documents(), "bundled")
        self._fetch_lock = threading.Lock()
        self._fetched_at = 0.0

    def fetch(self) -> RuleSet:
        """Refresh from GitHub; concurrent or back-to-back calls share one fetch."""
        if not self.remote:
            return self.current
        with self._fetch_lock:
            if self._fetched_at and time.monotonic() - self._fetched_at < self.FRESH_SECONDS:
                return self.current
            self.current = self._fetch()
            self._fetched_at = time.monotonic()
            return self.current

    def _fetch(self) -> RuleSet:
        documents = starting_documents()
        fetched = 0
        for kind, (url, _filename) in SOURCES.items():
            try:
                documents[kind] = json.loads(net.fetch(url, max_bytes=8 * 1024 * 1024))
                fetched += 1
            except (OSError, ValueError):
                continue
        return RuleSet(documents, "remote" if fetched else "bundled")


def rules_executable(rules: GameRules, install_dir: Path, executables: list[Path],
                     current: Path | None) -> tuple[Path | None, bool]:
    """The executable RHI's rules point at: (choice, whether the rules named one).

    `install_dir` rules name a folder (several exes may live there); `launch_exe` names a file.
    The current executable wins when it satisfies the rule, then discovery's ranking order.
    """
    if not rules.install_dir and not rules.launch_exe:
        return None, False

    def folder(candidate: Path) -> str | None:
        try:
            return candidate.parent.relative_to(install_dir).as_posix().casefold()
        except ValueError:
            return None

    candidates = list(executables)
    if current in candidates:
        candidates.remove(current)
        candidates.insert(0, current)
    if rules.install_dir:
        wanted = rules.install_dir.as_posix().casefold()
        candidates = [candidate for candidate in candidates if folder(candidate) == wanted]
    if rules.launch_exe:
        named = [candidate for candidate in candidates if candidate.name.casefold() == rules.launch_exe.casefold()]
        candidates = named or ([] if not rules.install_dir else candidates)
    return (candidates[0] if candidates else None), True


def detect_unreal_major(install_dir: Path, executable: Path | None) -> int | None:
    """Unreal's major version from Build.version or the exe's version resource."""
    for candidate in (install_dir / "Engine" / "Build" / "Build.version",):
        try:
            data = json.loads(candidate.read_text())
            major = int(data.get("MajorVersion"))
            if 4 <= major <= 6:
                return major
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    for exe in (executable, install_dir / "Engine" / "Binaries" / "Win64" / "CrashReportClient.exe"):
        if exe and exe.is_file():
            major = _pe_file_version_major(exe)
            if major and 4 <= major <= 6:
                return major
    return None


def _pe_file_version_major(path: Path) -> int | None:
    """Read VS_FIXEDFILEINFO.dwFileVersionMS from the resource section."""
    import mmap
    import struct

    try:
        with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            position = data.rfind(b"\xbd\x04\xef\xfe")
            while position != -1:
                if position + 16 <= len(data):
                    struct_version, file_ms = struct.unpack_from("<II", data, position + 4)
                    if struct_version in (0x00010000, 0):
                        return file_ms >> 16
                position = data.rfind(b"\xbd\x04\xef\xfe", 0, position)
    except (OSError, ValueError):
        return None
    return None


def unreal_major(rules: GameRules, install_dir: Path, executable: Path | None) -> int | None:
    if rules.engine_version:
        match = re.search(r"Unreal Engine (\d)", rules.engine_version)
        if match:
            return int(match.group(1))
    return detect_unreal_major(install_dir, executable)
