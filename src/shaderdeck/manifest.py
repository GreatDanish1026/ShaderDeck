from __future__ import annotations

import json
import os
import re
import urllib.request
from dataclasses import dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .catalog import match_luma, match_mod, normalize_name
from .models import Game, LumaMod, RenoDxMod


SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
DEFAULT_MANIFEST_URL = os.environ.get("SHADERDECK_MANIFEST_URL")
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_STATUSES = {"working", "in-progress", "unknown"}
_APIS = {"dx9", "dx10", "dx11", "dx12", "opengl"}
_PROXIES = {"dxgi.dll", "d3d11.dll", "d3d10.dll", "d3d9.dll", "opengl32.dll"}
_DEFAULT_PROXIES = {
    "dx9": "d3d9.dll",
    "dx10": "d3d10.dll",
    "dx11": "dxgi.dll",
    "dx12": "dxgi.dll",
    "opengl": "opengl32.dll",
}
_API_PROXIES = {
    "dx9": {"d3d9.dll"},
    "dx10": {"dxgi.dll", "d3d10.dll"},
    "dx11": {"dxgi.dll", "d3d11.dll"},
    "dx12": {"dxgi.dll"},
    "opengl": {"opengl32.dll"},
}


class ManifestError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ComponentRule:
    catalog_name: str | None = None
    name: str | None = None
    url: str | None = None
    source_url: str | None = None
    sha256: str | None = None
    status: str = "unknown"
    author: str = ""
    notes: str = ""


@dataclass(frozen=True, slots=True)
class GameRule:
    id: str
    names: tuple[str, ...]
    stores: dict[str, tuple[str, ...]]
    engine: str | None = None
    graphics_api: str | None = None
    executable: str | None = None
    reshade_proxy: str | None = None
    warning: str | None = None
    renodx: ComponentRule | None = None
    luma: ComponentRule | None = None


@dataclass(frozen=True, slots=True)
class GameManifest:
    revision: int
    generated_at: str
    games: tuple[GameRule, ...]
    source: str = "bundled"

    def match(self, game: Game) -> GameRule | None:
        store = game.store.casefold()
        if game.app_id:
            app_id = str(game.app_id)
            exact = next((rule for rule in self.games if app_id in rule.stores.get(store, ())), None)
            if exact:
                return exact
        needle = normalize_name(game.name)
        return next(
            (rule for rule in self.games if needle and any(normalize_name(name) == needle for name in rule.names)),
            None,
        )


@dataclass(frozen=True, slots=True)
class GameRecommendation:
    rule: GameRule
    executable: Path | None
    proxy: str | None

    @property
    def executable_missing(self) -> bool:
        return bool(self.rule.executable and self.executable is None)


def _object(value: object, location: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ManifestError(f"{location} must be an object")
    return value


def _keys(value: dict[str, Any], allowed: set[str], location: str) -> None:
    unknown = set(value) - allowed
    if unknown:
        raise ManifestError(f"{location} has unknown fields: {', '.join(sorted(unknown))}")


def _text(value: object, location: str, *, optional: bool = False, maximum: int = 500) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ManifestError(f"{location} must be a non-empty string no longer than {maximum} characters")
    return value.strip()


def _url(value: object, location: str) -> str | None:
    text = _text(value, location, optional=True, maximum=2048)
    if text is None:
        return None
    parsed = urlparse(text)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ManifestError(f"{location} must use HTTPS")
    return text


def _component(value: object, location: str) -> ComponentRule | None:
    if value is None:
        return None
    entry = _object(value, location)
    _keys(entry, {"catalog_name", "name", "url", "source_url", "sha256", "status", "author", "notes"}, location)
    catalog_name = _text(entry.get("catalog_name"), f"{location}.catalog_name", optional=True)
    name = _text(entry.get("name"), f"{location}.name", optional=True)
    url = _url(entry.get("url"), f"{location}.url")
    source_url = _url(entry.get("source_url"), f"{location}.source_url")
    checksum = _text(entry.get("sha256"), f"{location}.sha256", optional=True, maximum=64)
    if checksum and not _SHA256.fullmatch(checksum.casefold()):
        raise ManifestError(f"{location}.sha256 must be 64 lowercase hexadecimal characters")
    status = str(entry.get("status", "unknown"))
    if status not in _STATUSES:
        raise ManifestError(f"{location}.status is not supported")
    if not catalog_name and not name:
        raise ManifestError(f"{location} needs catalog_name or name")
    if catalog_name and (name or url or source_url or checksum):
        raise ManifestError(f"{location} must use either catalog_name or direct package fields")
    if url and not name:
        raise ManifestError(f"{location}.name is required with a direct URL")
    if name and not (url or source_url):
        raise ManifestError(f"{location} direct package needs url or source_url")
    author = _text(entry.get("author"), f"{location}.author", optional=True, maximum=200)
    notes = _text(entry.get("notes"), f"{location}.notes", optional=True, maximum=2000)
    return ComponentRule(
        catalog_name=catalog_name, name=name, url=url, source_url=source_url,
        sha256=checksum.casefold() if checksum else None, status=status,
        author=author or "", notes=notes or "",
    )


def parse_manifest(content: bytes | str, source: str = "unknown") -> GameManifest:
    raw = content.encode() if isinstance(content, str) else content
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("Manifest exceeds the 2 MiB size limit")
    try:
        root = _object(json.loads(raw), "manifest")
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ManifestError("Manifest is not valid UTF-8 JSON") from error
    _keys(root, {"schema_version", "revision", "generated_at", "games"}, "manifest")
    if root.get("schema_version") != SCHEMA_VERSION:
        raise ManifestError(f"Unsupported manifest schema {root.get('schema_version')!r}")
    revision = root.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        raise ManifestError("manifest.revision must be a positive integer")
    generated_at = _text(root.get("generated_at"), "manifest.generated_at", maximum=64)
    values = root.get("games")
    if not isinstance(values, list) or len(values) > 10_000:
        raise ManifestError("manifest.games must be a list with at most 10,000 entries")

    games: list[GameRule] = []
    ids: set[str] = set()
    aliases: set[str] = set()
    store_ids: set[tuple[str, str]] = set()
    for index, raw_game in enumerate(values):
        location = f"manifest.games[{index}]"
        game = _object(raw_game, location)
        _keys(game, {
            "id", "names", "stores", "engine", "graphics_api", "executable",
            "reshade_proxy", "warning", "renodx", "luma",
        }, location)
        game_id = _text(game.get("id"), f"{location}.id", maximum=80)
        if not _ID.fullmatch(game_id or "") or game_id in ids:
            raise ManifestError(f"{location}.id is invalid or duplicated")
        ids.add(game_id)
        names_value = game.get("names")
        if not isinstance(names_value, list) or not names_value or len(names_value) > 50:
            raise ManifestError(f"{location}.names must contain 1 to 50 names")
        names = tuple(_text(name, f"{location}.names", maximum=200) or "" for name in names_value)
        normalized_names = {normalize_name(name) for name in names}
        if "" in normalized_names or normalized_names & aliases:
            raise ManifestError(f"{location}.names contains an empty or duplicated alias")
        aliases.update(normalized_names)
        stores_value = game.get("stores", {})
        stores_object = _object(stores_value, f"{location}.stores")
        stores: dict[str, tuple[str, ...]] = {}
        for store, identifiers in stores_object.items():
            if not isinstance(store, str) or not isinstance(identifiers, list) or len(identifiers) > 50:
                raise ManifestError(f"{location}.stores is invalid")
            normalized_store = store.casefold().strip()
            if not normalized_store:
                raise ManifestError(f"{location}.stores contains an empty store name")
            store_values = tuple(
                _text(identifier, f"{location}.stores.{store}", maximum=200) or ""
                for identifier in identifiers
            )
            pairs = {(normalized_store, identifier) for identifier in store_values}
            if len(pairs) != len(store_values) or pairs & store_ids:
                raise ManifestError(f"{location}.stores contains a duplicated store identifier")
            store_ids.update(pairs)
            stores[normalized_store] = store_values
        graphics_api = _text(game.get("graphics_api"), f"{location}.graphics_api", optional=True, maximum=20)
        if graphics_api and graphics_api not in _APIS:
            raise ManifestError(f"{location}.graphics_api is not supported")
        proxy = _text(game.get("reshade_proxy"), f"{location}.reshade_proxy", optional=True, maximum=80)
        if proxy and proxy.casefold() not in _PROXIES:
            raise ManifestError(f"{location}.reshade_proxy is not a supported ReShade proxy")
        if graphics_api and proxy and proxy.casefold() not in _API_PROXIES[graphics_api]:
            raise ManifestError(f"{location}.reshade_proxy is incompatible with graphics_api")
        executable = _text(game.get("executable"), f"{location}.executable", optional=True, maximum=500)
        if executable:
            executable = executable.replace("\\", "/")
            executable_path = Path(executable)
            if (
                executable_path.is_absolute() or re.match(r"^[a-zA-Z]:", executable)
                or ".." in executable_path.parts or executable_path.suffix.casefold() != ".exe"
            ):
                raise ManifestError(f"{location}.executable must be a safe relative EXE path")
        games.append(GameRule(
            id=game_id, names=names, stores=stores,
            engine=_text(game.get("engine"), f"{location}.engine", optional=True, maximum=100),
            graphics_api=graphics_api, executable=executable, reshade_proxy=proxy,
            warning=_text(game.get("warning"), f"{location}.warning", optional=True, maximum=2000),
            renodx=_component(game.get("renodx"), f"{location}.renodx"),
            luma=_component(game.get("luma"), f"{location}.luma"),
        ))
    return GameManifest(revision, generated_at or "", tuple(games), source)


def bundled_manifest() -> GameManifest:
    content = files("shaderdeck.resources").joinpath("game-manifest.json").read_bytes()
    return parse_manifest(content, "bundled")


def recommendation_for(manifest: GameManifest, game: Game) -> GameRecommendation | None:
    """Return curated target and proxy choices without guessing for unlisted games."""
    rule = manifest.match(game)
    if not rule:
        return None
    executable: Path | None = None
    if rule.executable:
        wanted = rule.executable.casefold()
        for candidate in game.executables:
            try:
                relative = candidate.relative_to(game.install_dir).as_posix().casefold()
            except ValueError:
                continue
            if relative == wanted:
                executable = candidate
                break
    proxy = rule.reshade_proxy or _DEFAULT_PROXIES.get(rule.graphics_api or "")
    return GameRecommendation(rule, executable, proxy)


def match_manifest_renodx(
    manifest: GameManifest, game: Game, mods: list[RenoDxMod],
) -> tuple[RenoDxMod | None, float, bool]:
    """Resolve a curated RenoDX rule without broadening normal name matching."""
    rule = manifest.match(game)
    component = rule.renodx if rule else None
    if not component:
        return None, 0.0, False
    if component.name:
        return RenoDxMod(
            name=component.name, url=component.url, status=component.status,
            maintainer=component.author, source_url=component.source_url,
            sha256=component.sha256,
        ), 1.0, True
    mod, confidence = match_mod(component.catalog_name or "", mods)
    return mod, 1.0 if mod else confidence, True


def match_manifest_luma(
    manifest: GameManifest, game: Game, mods: list[LumaMod],
) -> tuple[LumaMod | None, float, bool]:
    """Resolve a curated Luma rule without applying aliases to other games."""
    rule = manifest.match(game)
    component = rule.luma if rule else None
    if not component:
        return None, 0.0, False
    if component.name:
        return LumaMod(
            name=component.name, url=component.url, status=component.status,
            author=component.author, source_url=component.source_url,
            notes=component.notes, sha256=component.sha256,
        ), 1.0, True
    mod, confidence = match_luma(component.catalog_name or "", mods)
    return mod, 1.0 if mod else confidence, True


class ManifestService:
    def __init__(self, cache_dir: Path, url: str | None = DEFAULT_MANIFEST_URL):
        if url:
            parsed = urlparse(url)
            if parsed.scheme != "https" or not parsed.netloc:
                raise ManifestError("The remote manifest URL must use HTTPS")
        self.cache_file = cache_dir / "game-manifest.json"
        self.url = url

    def _cached(self) -> GameManifest | None:
        try:
            return parse_manifest(self.cache_file.read_bytes(), "cache")
        except (OSError, ManifestError):
            return None

    def fetch(self) -> GameManifest:
        baseline = bundled_manifest()
        cached = self._cached()
        if cached and cached.revision >= baseline.revision:
            baseline = cached
        if not self.url:
            return baseline
        request = urllib.request.Request(self.url, headers={"User-Agent": "ShaderDeck/0.3"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                content = response.read(MAX_MANIFEST_BYTES + 1)
            remote = parse_manifest(content, "remote")
        except (OSError, ManifestError):
            return baseline
        if remote.revision < baseline.revision:
            return baseline
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.cache_file.with_suffix(".tmp")
        temporary.write_bytes(content)
        temporary.replace(self.cache_file)
        return replace(remote, source="remote")
