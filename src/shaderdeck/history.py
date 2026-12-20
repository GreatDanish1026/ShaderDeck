"""Per-game history of what ShaderDeck installed, updated and removed.

Events come from comparing a game's install record before and after every save (InstallStore.observer),
so every path (the game page, Update All, backups, removal) is covered without each one logging itself.
A thread-local `cause` labels the events of one operation ("Update All", "Automatic update"…).
"""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterator

from .models import GameInstall

MAX_EVENTS = 100
# Saves within this many seconds for the same component are one change (an install saves several times).
MERGE_SECONDS = 15
_HEX = re.compile(r"[0-9a-f]{32,64}")
_local = threading.local()


@dataclass(frozen=True, slots=True)
class Event:
    time: float
    component: str    # display name: "ReShade", "RenoDX", "Shader pack: SweetFX"…
    action: str       # "installed", "updated", "removed"
    detail: str = ""
    cause: str | None = None


@contextlib.contextmanager
def cause(label: str) -> Iterator[None]:
    """Label the changes made inside this block (on this thread)."""
    previous = getattr(_local, "cause", None)
    _local.cause = label
    try:
        yield
    finally:
        _local.cause = previous


def readable_version(value: str | None) -> str | None:
    """A release id as people read it: tags and versions yes, content fingerprints no."""
    if not value or _HEX.fullmatch(value):
        return None
    if re.fullmatch(r"[0-9a-f]{40}", value):
        return value[:7]
    return value if len(value) <= 40 else None


def _components(install: GameInstall | None, names: Callable[[str], str]) -> dict[str, tuple[str, tuple]]:
    """component label -> (what it is, as shown; a key that changes on every update)."""
    if not install:
        return {}
    result: dict[str, tuple[str, tuple]] = {}
    if install.reshade_version:
        channel = " Nightly" if install.reshade_channel == "nightly" else ""
        result["ReShade"] = (f"ReShade {install.reshade_version}{channel}",
                             (install.reshade_version, install.reshade_channel, install.reshade_release))
    for label, prefix in (("RenoDX", "renodx"), ("Luma", "luma"), ("Frame limiter", "limiter"),
                          ("REFramework", "reframework"), ("ASI Loader", "asi"), ("OptiScaler", "optiscaler"),
                          ("Neural rendering", "neural")):
        name = getattr(install, f"{prefix}_name")
        if not name:
            continue
        release = getattr(install, f"{prefix}_release")
        where = getattr(install, f"{prefix}_dll", None)
        shown = f"{name} as {where}" if where else name
        result[label] = (shown, (name, where, release))
    for pack_id, commit in install.shader_packs.items():
        result[f"Shader pack: {names('shaders:' + pack_id)}"] = (f"revision {commit[:7]}", (commit,))
    for addon_id, release in install.addons.items():
        version = readable_version(release)
        result[f"ReShade add-on: {names('addon:' + addon_id)}"] = (version or "", (release,))
    return result


def diff(old: GameInstall | None, new: GameInstall | None,
         names: Callable[[str], str] = lambda key: key.split(":", 1)[-1]) -> list[tuple[str, str, str]]:
    """(component, action, detail) for every component that appeared, disappeared or changed."""
    before, after = _components(old, names), _components(new, names)
    changes: list[tuple[str, str, str]] = []
    for label, (shown, key) in after.items():
        if label not in before:
            changes.append((label, "installed", shown))
            continue
        old_shown, old_key = before[label]
        if old_key == key:
            continue
        # Update checks record a first release id for older installs: a baseline, not a change.
        if old_key[:-1] == key[:-1] and old_key[-1] is None:
            continue
        if old_shown != shown:
            detail = f"{old_shown} → {shown}"
        else:
            detail = f"{shown}, new release" if shown else "new release"
        changes.append((label, "updated", detail))
    for label, (shown, _key) in before.items():
        if label not in after:
            changes.append((label, "removed", shown))
    return changes


class History:
    def __init__(self, path: Path, names: Callable[[str], str] | None = None):
        self.path = path
        self.names = names or (lambda key: key.split(":", 1)[-1])
        self._lock = threading.Lock()

    def _load(self) -> dict[str, list[dict]]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def events(self, game_id: str) -> list[Event]:
        """Newest first."""
        result = []
        for item in reversed(self._load().get(game_id) or []):
            try:
                result.append(Event(float(item["time"]), str(item["component"]), str(item["action"]),
                                    str(item.get("detail") or ""), item.get("cause")))
            except (KeyError, TypeError, ValueError):
                continue
        return result

    def observe(self, game_id: str, old: GameInstall | None, new: GameInstall | None) -> None:
        """InstallStore.observer: record what changed between two saves."""
        changes = diff(old, new, self.names)
        if changes:
            self.record(game_id, [Event(time.time(), component, action, detail, getattr(_local, "cause", None))
                                  for component, action, detail in changes])

    def record(self, game_id: str, events: list[Event]) -> None:
        with self._lock:
            data = self._load()
            entries = [item for item in data.get(game_id) or [] if isinstance(item, dict)]
            for event in events:
                entries = _merge(entries, event)
            data[game_id] = entries[-MAX_EVENTS:]
            if not data[game_id]:
                data.pop(game_id)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=1))
            temporary.replace(self.path)


def _merge(entries: list[dict], event: Event) -> list[dict]:
    """Fold a change into a recent one for the same component (one install can save several times)."""
    index = next((position for position in range(len(entries) - 1, -1, -1)
                  if entries[position].get("component") == event.component), None)
    if index is not None and event.time - float(entries[index].get("time") or 0) <= MERGE_SECONDS:
        previous = entries[index]
        combined = {
            ("installed", "updated"): "installed",
            ("installed", "removed"): None,          # tried and taken off again: nothing to show
            ("removed", "installed"): "updated",     # switched or reinstalled
            ("updated", "updated"): "updated",
            ("updated", "removed"): "removed",
        }.get((previous.get("action"), event.action), event.action)
        entries = entries[:index] + entries[index + 1:]
        if combined is None:
            return entries
        detail = event.detail
        if combined == "installed":
            detail = event.detail.split(" → ", 1)[-1].removesuffix(", new release")
        elif combined == "updated" and previous.get("action") == "updated" and "→" in str(previous.get("detail")):
            start = str(previous["detail"]).split(" → ", 1)[0]
            end = event.detail.split(" → ", 1)[-1]
            detail = f"{start} → {end}" if start != end else end
        event = Event(event.time, event.component, combined, detail, event.cause or previous.get("cause"))
    return entries + [asdict(event)]


def relative_time(when: float, now: float | None = None) -> str:
    seconds = max(0, (now or time.time()) - when)
    if seconds < 60:
        return "just now"
    for size, unit in ((86400 * 7, "week"), (86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            if unit == "week" and count > 4:
                return time.strftime("%-d %b %Y", time.localtime(when))
            return f"{count} {unit}{'s' if count != 1 else ''} ago"
    return "just now"
