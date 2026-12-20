"""Is there a newer ShaderDeck? (Not ReShade or mods: those are updates.py.)

Each version is a GitHub release tagged vX.Y.Z. The newest tag comes from github.com's /releases/latest
redirect and the notes from the metainfo file at that tag on raw.githubusercontent.com: neither uses the
REST API, so this costs nothing against its rate limit. At most one check a day.

Installs from Flathub are left to the software center (GNOME Software, Discover, Bazzite's automatic
updates), as Flathub asks. Other installs get a banner that links to the release page: ShaderDeck never
downloads or installs itself.
"""
from __future__ import annotations

import functools
import json
import re
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

from . import __version__, net
from .host import in_flatpak, run_host

REPO = "GreatDanish1026/ShaderDeck"
APP_ID = "io.github.GreatDanish1026.ShaderDeck"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
METAINFO_URL = f"https://raw.githubusercontent.com/{REPO}/{{tag}}/data/{APP_ID}.metainfo.xml"
CHECK_EVERY = 24 * 60 * 60

FLATHUB = "flathub"  # installed from a remote a software center updates: Flathub or ShaderDeck's own repository
FLATPAK = "flatpak"
SOURCE = "source"
# ShaderDeck's own Flatpak repository on GitHub Pages: the remote name its .flatpakref and .flatpakrepo suggest
# (a .flatpak bundle's origin is "shaderdeck-origin", which isn't a remote anything updates from).
REPO_REMOTE = "shaderdeck"
STORE_REMOTES = ("flathub", "flathub-beta", REPO_REMOTE)


@dataclass(frozen=True, slots=True)
class AppRelease:
    version: str        # "0.4.0"
    tag: str            # "v0.4.0"
    notes: str          # plain text, may be empty

    @property
    def page(self) -> str:
        return f"{RELEASES_PAGE}/tag/{self.tag}"


def version_key(version: str) -> tuple[int, ...]:
    match = re.search(r"\d+(?:\.\d+)*", version)
    return tuple(int(part) for part in match.group(0).split(".")) if match else ()


def is_newer(available: str, current: str) -> bool:
    new, old = version_key(available), version_key(current)
    if not new or not old:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


@functools.cache
def install_kind() -> str:
    """FLATHUB (Flathub or ShaderDeck's own repository: the software center updates it), FLATPAK (a bundle or
    local build) or SOURCE.

    Asked once per run (it runs a host command). Only those remotes count: when the host can't be asked,
    checking anyway is better than going silent."""
    if not in_flatpak():
        return SOURCE
    try:
        origin = run_host(["flatpak", "info", "--show-origin", APP_ID], timeout=5).stdout.strip()
    except Exception:  # noqa: BLE001
        return FLATPAK
    return FLATHUB if origin.casefold() in STORE_REMOTES else FLATPAK


def release_notes(metainfo: str, version: str) -> str:
    """The <release version=…> description from a metainfo file, as plain text (paragraphs and bullets)."""
    try:
        root = ElementTree.fromstring(metainfo)
    except ElementTree.ParseError:
        return ""
    for release in root.iter("release"):
        if release.get("version") != version:
            continue
        description = release.find("description")
        if description is None:
            return ""
        lines = []
        for element in description:
            text = " ".join("".join(element.itertext()).split())
            if element.tag == "p" and text:
                lines.append(text)
            elif element.tag in ("ul", "ol"):
                lines.extend(f"• {' '.join(''.join(item.itertext()).split())}" for item in element.findall("li"))
        return "\n".join(lines)
    return ""


class AppUpdateService:
    """Remembers the last check (cache/app-update.json) so a day's launches ask GitHub once."""

    def __init__(self, cache_dir: Path, current: str = __version__):
        self.path = cache_dir / "app-update.json"
        self.current = current

    def _state(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def check(self, force: bool = False, now: float | None = None) -> AppRelease | None:
        """A release newer than this one, or None (up to date, offline, or no releases yet)."""
        now = time.time() if now is None else now
        state = self._state()
        checked = state.get("checked")
        tag = state.get("tag")
        if force or not isinstance(checked, (int, float)) or now - checked >= CHECK_EVERY or now < checked:
            try:
                tag = net.github_latest_tag(REPO)
            except Exception:  # noqa: BLE001 - offline, private repository, GitHub down: try again later
                if force:
                    raise  # someone pressed Check Now: say it failed rather than "up to date"
                return self._cached(state)
            state = {"checked": now, "tag": tag}
            if tag and is_newer(tag, self.current):
                state["notes"] = self._notes(tag)
            self._save(state)
        return self._cached(state)

    def _cached(self, state: dict) -> AppRelease | None:
        tag = state.get("tag")
        if not isinstance(tag, str) or not is_newer(tag, self.current):
            return None
        notes = state.get("notes")
        return AppRelease(".".join(map(str, version_key(tag))), tag, notes if isinstance(notes, str) else "")

    @staticmethod
    def _notes(tag: str) -> str:
        try:
            text = net.fetch(METAINFO_URL.format(tag=tag), timeout=15, max_bytes=512 * 1024)
        except Exception:  # noqa: BLE001 - the notes are a nicety
            return ""
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        return release_notes(text, ".".join(map(str, version_key(tag))))


def how_to_update(kind: str) -> str:
    if kind == SOURCE:
        return "You run ShaderDeck from its source code: pull the latest changes (git pull) to update."
    return ("Download the .flatpak file from the release page, then open it, or run "
            "flatpak install --user on it. Your mods and settings stay as they are.")
