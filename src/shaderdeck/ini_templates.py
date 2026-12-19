from __future__ import annotations

import re
import shutil
from pathlib import Path


class IniTemplateError(RuntimeError):
    pass


def parse_ini_template(content: str) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for number, raw in enumerate(content.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith((";", "#")):
            continue
        section = re.fullmatch(r"\[([^]]+)]", line)
        if section:
            name = section.group(1).strip()
            if not name:
                raise IniTemplateError(f"Template line {number} has an empty section name")
            current = sections.setdefault(name, {})
            continue
        if "=" not in raw or current is None:
            raise IniTemplateError(f"Template line {number} is not a section or key/value setting")
        key, value = raw.split("=", 1)
        key = key.strip()
        if not key:
            raise IniTemplateError(f"Template line {number} has an empty setting name")
        current[key] = value.strip()
    if not sections or not any(values for values in sections.values()):
        raise IniTemplateError("The selected file does not contain any INI settings")
    return sections


class TemplateLibrary:
    def __init__(self, directory: Path):
        self.directory = directory

    def templates(self) -> list[Path]:
        if not self.directory.is_dir():
            return []
        return sorted(
            (path for path in self.directory.iterdir() if path.is_file() and path.suffix.casefold() == ".ini"),
            key=lambda path: path.name.casefold(),
        )

    def import_template(self, source: Path) -> Path:
        if not source.is_file():
            raise IniTemplateError("The selected INI template no longer exists")
        parse_ini_template(source.read_text(errors="replace"))
        self.directory.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", source.stem).strip(" .") or "ReShade template"
        destination = self.directory / f"{stem}.ini"
        index = 2
        while destination.exists() and destination.read_bytes() != source.read_bytes():
            destination = self.directory / f"{stem} ({index}).ini"
            index += 1
        if not destination.exists():
            shutil.copy2(source, destination)
        return destination
