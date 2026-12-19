"""Recognize mod files the user downloads from Nexus Mods or Discord.

Those services need a signed-in browser, so ShaderDeck opens the page and then
watches the Downloads folder for a new add-on or archive instead of asking the
user to locate the file afterwards.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

ADDON_SUFFIXES = (".addon", ".addon32", ".addon64")
ARCHIVE_SUFFIXES = (".zip",)
# Browsers write to these while a download is still in progress.
PARTIAL_SUFFIXES = (".part", ".crdownload", ".download", ".tmp", ".partial")


def downloads_dir(home: Path | None = None) -> Path:
    """Resolve XDG_DOWNLOAD_DIR without needing GLib."""
    home = home or Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        for line in config.read_text(encoding="utf-8").splitlines():
            if line.startswith("XDG_DOWNLOAD_DIR="):
                value = shlex.split(line.split("=", 1)[1])[0]
                path = Path(value.replace("$HOME", str(home)))
                if path.is_dir():
                    return path
    except (OSError, ValueError, IndexError):
        pass
    return home / "Downloads"


def source_label(url: str | None) -> str:
    lowered = (url or "").casefold()
    if "nexusmods.com" in lowered:
        return "Nexus Mods"
    if "discord" in lowered:
        return "Discord"
    return "the source page"


def _tokens(value: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", value.casefold())
    return {word for word in words if len(word) > 2 and word not in {"the", "and", "mod", "hdr", "edition"}}


@dataclass(frozen=True, slots=True)
class DownloadMatch:
    path: Path
    score: int


def score_download(path: Path, mod_name: str) -> int:
    """Higher scores mean the file is more likely the expected RenoDX package."""
    name = path.name.casefold()
    if name.endswith(PARTIAL_SUFFIXES) or not name.endswith(ADDON_SUFFIXES + ARCHIVE_SUFFIXES):
        return 0
    score = 3 if name.endswith(ADDON_SUFFIXES) else 1
    if "renodx" in name:
        score += 3
    score += 2 * len(_tokens(path.stem) & _tokens(mod_name))
    return score


def find_new_download(
    folder: Path, since: float, mod_name: str, ignore: set[Path] | None = None,
) -> DownloadMatch | None:
    """Return the best finished download created after ``since``.

    Archives need a name hint (RenoDX or the game name) because an unrelated
    ZIP downloaded at the same time must not be offered for installation.
    """
    best: DownloadMatch | None = None
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return None
    for entry in entries:
        path = Path(entry.path)
        if ignore and path in ignore:
            continue
        try:
            if not entry.is_file() or entry.stat().st_mtime < since or entry.stat().st_size == 0:
                continue
        except OSError:
            continue
        score = score_download(path, mod_name)
        if score < 3:
            continue
        if not best or score > best.score or (
            score == best.score and entry.stat().st_mtime > best.path.stat().st_mtime
        ):
            best = DownloadMatch(path, score)
    return best
