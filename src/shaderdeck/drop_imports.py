from __future__ import annotations

from pathlib import Path


RESHADE_TEMPLATE = "reshade-template"
RENODX_PACKAGE = "renodx-package"
GAME_EXECUTABLE = "game-executable"
SHADERDECK_BACKUP = "shaderdeck-backup"


def classify_dropped_file(path: Path) -> str | None:
    if path.name.casefold().endswith(".shaderdeck.zip"):
        return SHADERDECK_BACKUP
    suffix = path.suffix.casefold()
    if suffix == ".ini":
        return RESHADE_TEMPLATE
    if suffix in {".addon", ".addon32", ".addon64", ".zip"}:
        return RENODX_PACKAGE
    if suffix == ".exe":
        return GAME_EXECUTABLE
    return None
