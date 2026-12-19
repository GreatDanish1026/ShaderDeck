from __future__ import annotations

import os
import shutil
from pathlib import Path


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback)


def data_dir() -> Path:
    # Explicit folders win: Flatpak overrides XDG_DATA_HOME, and tools/sandbox.py must never
    # reach the real install records.
    if os.environ.get("SHADERDECK_DATA_DIR"):
        return Path(os.environ["SHADERDECK_DATA_DIR"])
    path = _xdg("XDG_DATA_HOME", ".local/share") / "shaderdeck"
    _migrate_host_data(path)
    return path


def cache_dir() -> Path:
    if os.environ.get("SHADERDECK_CACHE_DIR"):
        return Path(os.environ["SHADERDECK_CACHE_DIR"])
    return _xdg("XDG_CACHE_HOME", ".cache") / "shaderdeck"


def _migrate_host_data(path: Path) -> None:
    """Carry install records into the Flatpak's private data folder once.

    A Flatpak sees XDG_DATA_HOME as ~/.var/app/<id>/data, so records written by
    a source or pip install in ~/.local/share/shaderdeck would otherwise be
    invisible, and ShaderDeck would forget which files it manages.
    """
    if not os.environ.get("FLATPAK_ID"):
        return
    host = Path.home() / ".local/share/shaderdeck"
    marker = path / ".migrated"
    if marker.exists() or path.resolve() == host.resolve() or not host.is_dir():
        return
    path.mkdir(parents=True, exist_ok=True)
    for item in host.iterdir():
        target = path / item.name
        if target.exists():
            continue
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
    marker.write_text(str(host))
