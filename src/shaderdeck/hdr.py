"""Peak brightness for HDR mods: RenoDX presets, Luma, and what the display reports.

RenoDX keeps per-preset settings in ReShade.ini's [renodx-preset1..3] sections. The key is spelled
"toneMapPeakNits" by Unity and generic mods and "ToneMapPeakNits" by others (UE-Extended, Lies of P),
and ReShade's ini is case-sensitive, so the add-on's own spelling has to be written. Luma reads
ScenePeakWhite from ReShade.ini's [Luma] section (add-on builds) or from Luma.toml (standalone).
Same rules as RHI (RenoDxPresetIni, LumaToml).
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path

SPELLINGS = ("toneMapPeakNits", "ToneMapPeakNits")
PRESETS = (1, 2, 3)
LUMA_SECTION = "Luma"
LUMA_KEY = "ScenePeakWhite"
MIN_NITS, MAX_NITS = 48, 10000
DEFAULT_NITS = 1000
_PRESET = "[renodx-preset"


def addon_spellings(addons: Iterable[Path]) -> tuple[str, ...]:
    """The key spelling(s) the installed RenoDX add-on reads: it holds its key name as plain text."""
    lower = upper = False
    for path in addons:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        lower |= SPELLINGS[0].encode() in data
        upper |= SPELLINGS[1].encode() in data
    if lower == upper:
        return SPELLINGS
    return (SPELLINGS[0],) if lower else (SPELLINGS[1],)


def _lines(text: str) -> tuple[list[str], str]:
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines, newline


def _key(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith((";", "#")) or "=" not in stripped:
        return None
    return stripped.split("=", 1)[0].strip().strip('"')


def _with_value(line: str, value: object) -> str:
    """Replaces a line's value and keeps its own spacing around "="."""
    before, after = line.split("=", 1)
    return f"{before}={after[:len(after) - len(after.lstrip())]}{value}"


def set_preset_nits(text: str, value: int, spellings: tuple[str, ...] = SPELLINGS) -> str:
    """Writes the peak into [renodx-preset1..3], creating missing sections; nothing else changes.

    Every spelling already in a section is updated. When the add-on's spelling is known, the other
    one is dropped (it was written by an older version and is ignored); a section with neither gets
    the add-on's spelling (or both when unknown).
    """
    lines, newline = _lines(text)
    found_presets: set[int] = set()
    index = 0
    while index < len(lines):
        header = lines[index].strip()
        if not header.casefold().startswith(_PRESET) or not header.endswith("]"):
            index += 1
            continue
        number = header[len(_PRESET):-1]
        end = index + 1
        while end < len(lines) and not lines[end].strip().startswith("["):
            end += 1
        if not number.isdigit() or int(number) not in PRESETS:
            index = end
            continue
        found_presets.add(int(number))
        found = False
        last_key = index
        position = index + 1
        while position < end:
            key = _key(lines[position])
            if key is not None and key.casefold() == SPELLINGS[0].casefold():
                if len(spellings) == 1 and key != spellings[0]:
                    del lines[position]
                    end -= 1
                    continue
                lines[position] = _with_value(lines[position], value)
                found = True
            if lines[position].strip():
                last_key = position
            position += 1
        if not found:
            lines[last_key + 1:last_key + 1] = [f"{spelling}={value}" for spelling in spellings]
            end += len(spellings)
        index = end
    for number in PRESETS:
        if number in found_presets:
            continue
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(f"[renodx-preset{number}]")
        lines.extend(f"{spelling}={value}" for spelling in spellings)
    return newline.join(lines) + newline


def preset_nits(text: str) -> int | None:
    """The peak in [renodx-preset1], if one is set."""
    section = None
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("["):
            section = stripped.casefold()
            continue
        key = _key(line)
        if section == "[renodx-preset1]" and key and key.casefold() == SPELLINGS[0].casefold():
            try:
                return round(float(stripped.split("=", 1)[1]))
            except ValueError:
                return None
    return None


def set_section_value(text: str, section: str, key: str, value: str, separator: str = "=") -> str:
    """Sets one key in one [section] of an ini or TOML file, adding the key or section when missing.

    Section names match case-insensitively for ini and exactly for TOML (separator " = ").
    """
    lines, newline = _lines(text)
    toml = separator.strip() != separator

    def matches(header: str) -> bool:
        name = header.strip()[1:].split("]", 1)[0].strip().strip('"')
        return name == section if toml else name.casefold() == section.casefold()

    current = False
    insert_at = -1
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and not stripped.startswith("[["):
            if current:
                break
            current = matches(stripped)
            if current:
                insert_at = index + 1
            continue
        if not current:
            continue
        found = _key(line)
        if found is not None and (found == key if toml else found.casefold() == key.casefold()):
            lines[index] = _with_value(line, value)
            return newline.join(lines) + newline
        if stripped:
            insert_at = index + 1
    if insert_at >= 0:
        lines.insert(insert_at, f"{key}{separator}{value}")
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([f"[{section}]", f"{key}{separator}{value}"])
    return newline.join(lines) + newline


# -- What the display reports ----------------------------------------------------------------------
def edid_peak_nits(edid: bytes) -> int | None:
    """Desired content max luminance from the CTA-861 HDR static metadata block, if the display has one."""
    best = None
    for offset in range(128, len(edid) - 127, 128):
        block = edid[offset:offset + 128]
        if block[0] != 0x02:
            continue
        end = min(block[2], 127)
        index = 4
        while 4 <= index < end:
            tag, length = block[index] >> 5, block[index] & 0x1F
            if tag == 7 and length >= 4 and block[index + 1] == 0x06:
                code = block[index + 4]
                if code:
                    nits = round(50 * 2 ** (code / 32))
                    best = max(best or 0, nits)
            index += 1 + length
    return best


def connected_outputs(drm: Path = Path("/sys/class/drm")) -> dict[str, Path]:
    """Connector name ("HDMI-A-2") → its sysfs folder, for connected outputs."""
    outputs = {}
    try:
        entries = sorted(drm.iterdir())
    except OSError:
        return outputs
    for entry in entries:
        name = entry.name
        if not name.startswith("card") or "-" not in name:
            continue
        try:
            if (entry / "status").read_text().strip() != "connected":
                continue
        except OSError:
            continue
        outputs[name.split("-", 1)[1]] = entry
    return outputs


def kwin_peak_overrides(config: Path) -> dict[str, int]:
    """KDE's per-output "Maximum HDR brightness" setting, by connector name."""
    try:
        data = json.loads(config.read_text())
    except (OSError, ValueError):
        return {}
    overrides = {}
    for entry in data if isinstance(data, list) else []:
        if not isinstance(entry, dict) or entry.get("name") != "outputs":
            continue
        for output in entry.get("data") or []:
            if not isinstance(output, dict):
                continue
            value = output.get("maxPeakBrightnessOverride")
            connector = output.get("connectorName")
            if isinstance(value, (int, float)) and value > 0 and isinstance(connector, str):
                overrides[connector] = round(value)
    return overrides


def display_peak_nits(
    drm: Path = Path("/sys/class/drm"), kwin_config: Path | None = None,
) -> tuple[int, str] | None:
    """(nits, where it came from) for the brightest connected display, or None when nothing reports it."""
    if kwin_config is None:
        kwin_config = Path(os.environ.get("HOME", str(Path.home()))) / ".config" / "kwinoutputconfig.json"
    outputs = connected_outputs(drm)
    overrides = kwin_peak_overrides(kwin_config)
    found: list[tuple[int, str]] = []
    for connector, folder in outputs.items():
        if connector in overrides:
            found.append((overrides[connector], "KDE's display settings"))
            continue
        try:
            nits = edid_peak_nits((folder / "edid").read_bytes())
        except OSError:
            nits = None
        if nits:
            found.append((nits, "the display"))
    return max(found) if found else None


def clamp(value: int) -> int:
    return max(MIN_NITS, min(MAX_NITS, int(value)))
