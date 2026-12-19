"""REFramework for RE Engine games (praydog/REFramework-nightly).

RHI installs it before ReShade in every RE Engine game. It is one dinput8.dll from the nightly
REFramework.zip; under Proton it needs WINEDLLOVERRIDES dinput8=n,b like any proxy DLL.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

REPO = "praydog/REFramework-nightly"
URL = f"https://github.com/{REPO}/releases/latest/download/REFramework.zip"
PAGE_URL = "https://github.com/praydog/REFramework"
DLL_NAME = "dinput8.dll"
ENGINE = "RE Engine"
SUMMARY = "Script and mod loader for RE Engine games. RHI installs it before ReShade in these games."


def extract_dll(archive: Path, destination: Path) -> Path:
    """Copy dinput8.dll out of REFramework.zip (it sits at the root, or in one folder)."""
    with zipfile.ZipFile(archive) as contents:
        names = [name for name in contents.namelist()
                 if Path(name.replace("\\", "/")).name.casefold() == DLL_NAME and ".." not in name]
        if len(names) != 1:
            raise ValueError("REFramework.zip should contain exactly one dinput8.dll")
        with contents.open(names[0]) as source, destination.open("wb") as output:
            while chunk := source.read(1024 * 1024):
                output.write(chunk)
    return destination


def short_tag(tag: str | None) -> str | None:
    """"nightly-01476-726412df…" → "nightly 1476"."""
    if not tag:
        return None
    parts = tag.split("-")
    if len(parts) >= 2 and parts[0] == "nightly" and parts[1].isdigit():
        return f"nightly {int(parts[1])}"
    return tag
