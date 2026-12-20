from __future__ import annotations

import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from ..models import Game
from .base import LaunchOptionConflict, LaunchOptionError, LaunchStatus, wanted_env, wine_overrides

# Kept for callers that predate the shared launcher types.
LaunchOptionStatus = LaunchStatus


@dataclass(frozen=True, slots=True)
class LaunchOptionRecord:
    game_id: str
    app_id: str
    config_path: str
    original: str | None
    applied: str
    proxy: str
    arguments: tuple[str, ...] = ()
    version: int = 2
    hdr: bool = True
    env: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class _Token:
    kind: str
    value: str
    start: int
    end: int


@dataclass(slots=True)
class _Pair:
    key: str
    value: str
    key_token: _Token
    value_token: _Token


@dataclass(slots=True)
class _Section:
    key: str
    key_token: _Token
    open_token: _Token
    close_token: _Token
    sections: list["_Section"]
    pairs: list[_Pair]

    def section(self, key: str) -> "_Section | None":
        wanted = key.casefold()
        return next((item for item in self.sections if item.key.casefold() == wanted), None)

    def pair(self, key: str) -> _Pair | None:
        wanted = key.casefold()
        return next((item for item in self.pairs if item.key.casefold() == wanted), None)


def _unescape(value: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] == "\\" and index + 1 < len(value) and value[index + 1] in ('\\', '"'):
            result.append(value[index + 1])
            index += 2
        else:
            result.append(value[index])
            index += 1
    return "".join(result)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _tokens(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        if text.startswith("//", index):
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline + 1
            continue
        if text[index] in "{}":
            tokens.append(_Token(text[index], text[index], index, index + 1))
            index += 1
            continue
        if text[index] != '"':
            raise LaunchOptionError(f"Unsupported Steam configuration syntax near character {index}")
        start = index
        index += 1
        raw: list[str] = []
        while index < len(text):
            if text[index] == '"':
                index += 1
                tokens.append(_Token("string", _unescape("".join(raw)), start, index))
                break
            if text[index] == "\\" and index + 1 < len(text):
                raw.extend((text[index], text[index + 1]))
                index += 2
            else:
                raw.append(text[index])
                index += 1
        else:
            raise LaunchOptionError("Steam configuration contains an unterminated string")
    return tokens


def _parse(text: str) -> list[_Section]:
    tokens = _tokens(text)

    def section_at(index: int) -> tuple[_Section, int]:
        if index + 1 >= len(tokens) or tokens[index].kind != "string" or tokens[index + 1].kind != "{":
            raise LaunchOptionError("Steam configuration contains an invalid section")
        key, opening = tokens[index], tokens[index + 1]
        index += 2
        sections: list[_Section] = []
        pairs: list[_Pair] = []
        while index < len(tokens) and tokens[index].kind != "}":
            if tokens[index].kind != "string" or index + 1 >= len(tokens):
                raise LaunchOptionError("Steam configuration contains an invalid entry")
            if tokens[index + 1].kind == "{":
                child, index = section_at(index)
                sections.append(child)
            elif tokens[index + 1].kind == "string":
                pairs.append(_Pair(tokens[index].value, tokens[index + 1].value, tokens[index], tokens[index + 1]))
                index += 2
            else:
                raise LaunchOptionError("Steam configuration contains an invalid value")
        if index >= len(tokens):
            raise LaunchOptionError("Steam configuration contains an unterminated section")
        result = _Section(key.value, key, opening, tokens[index], sections, pairs)
        return result, index + 1

    roots: list[_Section] = []
    index = 0
    while index < len(tokens):
        root, index = section_at(index)
        roots.append(root)
    return roots


def _apps_section(text: str) -> _Section:
    roots = _parse(text)
    current = next((root for root in roots if root.key.casefold() == "userlocalconfigstore"), None)
    for key in ("Software", "Valve", "Steam", "apps"):
        current = current.section(key) if current else None
    if not current:
        raise LaunchOptionError("Steam's per-game apps section was not found in localconfig.vdf")
    return current


def _line_start(text: str, offset: int) -> int:
    return text.rfind("\n", 0, offset) + 1


def _indent(text: str, offset: int) -> str:
    start = _line_start(text, offset)
    return re.match(r"[ \t]*", text[start:offset]).group(0)  # type: ignore[union-attr]


def _replace_value(text: str, token: _Token, value: str) -> str:
    return text[:token.start] + f'"{_escape(value)}"' + text[token.end:]


def _set_launch_options(text: str, app_id: str, value: str) -> str:
    apps = _apps_section(text)
    app = apps.section(app_id)
    if app:
        pair = app.pair("LaunchOptions")
        if pair:
            return _replace_value(text, pair.value_token, value)
        insertion = _line_start(text, app.close_token.start)
        child_indent = _indent(text, app.close_token.start) + "\t"
        return text[:insertion] + f'{child_indent}"LaunchOptions"\t\t"{_escape(value)}"\n' + text[insertion:]
    insertion = _line_start(text, apps.close_token.start)
    app_indent = _indent(text, apps.close_token.start) + "\t"
    child_indent = app_indent + "\t"
    block = (
        f'{app_indent}"{_escape(app_id)}"\n'
        f"{app_indent}{{\n"
        f'{child_indent}"LaunchOptions"\t\t"{_escape(value)}"\n'
        f"{app_indent}}}\n"
    )
    return text[:insertion] + block + text[insertion:]


def _remove_launch_options(text: str, app_id: str) -> str:
    app = _apps_section(text).section(app_id)
    pair = app.pair("LaunchOptions") if app else None
    if not pair:
        return text
    start = _line_start(text, pair.key_token.start)
    end = text.find("\n", pair.value_token.end)
    end = len(text) if end < 0 else end + 1
    return text[:start] + text[end:]


def read_launch_options(path: Path, app_id: str) -> tuple[bool, str | None]:
    text = path.read_text(encoding="utf-8")
    app = _apps_section(text).section(app_id)
    if not app:
        return False, None
    pair = app.pair("LaunchOptions")
    return True, pair.value if pair else None


def steam_config_paths(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    roots = (
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".var/app/com.valvesoftware.Steam/data/Steam",
    )
    found: dict[Path, Path] = {}
    for root in roots:
        for path in (root / "userdata").glob("*/config/localconfig.vdf"):
            try:
                key = path.resolve()
            except OSError:
                key = path.absolute()
            found.setdefault(key, path)
    return list(found.values())


def build_launch_options(
    original: str | None, proxy: str, arguments: Iterable[str] = (), hdr: bool = True,
    env: dict[str, str] | None = None,
) -> str:
    if original and re.search(r"(?:^|\s)WINEDLLOVERRIDES\s*=", original, re.IGNORECASE):
        raise LaunchOptionConflict(
            "This game already has a WINEDLLOVERRIDES launch option. Manage it manually so ShaderDeck does not overwrite a custom DLL configuration."
        )
    override = f'WINEDLLOVERRIDES="{wine_overrides(proxy)}"'
    existing = (original or "").strip()
    required_environment: list[str] = []
    for name, value in wanted_env(hdr, env).items():
        match = re.search(rf"(?:^|\s){name}\s*=\s*([^\s]+)", existing, re.IGNORECASE)
        if match and match.group(1) != value:
            raise LaunchOptionConflict(
                f"This game already sets {name}={match.group(1)}. ShaderDeck left that setting untouched."
            )
        if not match:
            required_environment.append(f"{name}={value}")
    extras = [
        argument for argument in arguments
        if not re.search(rf"(?:^|\s){re.escape(argument)}(?:\s|$)", existing, re.IGNORECASE)
    ]
    if not existing:
        return " ".join((*required_environment, override, "%command%", *extras))
    if "%command%" in existing.casefold():
        return " ".join((*required_environment, override, existing, *extras))
    return " ".join((*required_environment, override, "%command%", existing, *extras))


class SteamLaunchOptionManager:
    store = "steam"
    display_name = "Steam"
    process_names = ("steam",)

    def supports(self, game: Game) -> bool:
        return game.store.casefold() == "steam" and bool(game.app_id)

    def record(self, game: Game) -> LaunchOptionRecord | None:
        return self._records().get(game.id)

    def __init__(self, state_path: Path, config_paths: Iterable[Path] | None = None):
        self.state_path = state_path
        self._config_paths = list(config_paths) if config_paths is not None else None

    def _records(self) -> dict[str, LaunchOptionRecord]:
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            values = raw.get("games", raw)
            records = {}
            for key, value in values.items():
                value = dict(value)
                value["arguments"] = tuple(value.get("arguments", ()))
                records[key] = LaunchOptionRecord(**value)
            return records
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self, records: dict[str, LaunchOptionRecord]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "games": {key: asdict(value) for key, value in records.items()}}, indent=2)
        fd, name = tempfile.mkstemp(prefix=self.state_path.name + ".", dir=self.state_path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.state_path)
        finally:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass

    def _paths(self) -> list[Path]:
        return list(self._config_paths) if self._config_paths is not None else steam_config_paths()

    def _find_config(self, app_id: str) -> Path:
        matches: list[Path] = []
        fallbacks: list[Path] = []
        for path in self._paths():
            if not path.is_file():
                continue
            fallbacks.append(path)
            try:
                exists, _value = read_launch_options(path, app_id)
                if exists:
                    matches.append(path)
            except (OSError, UnicodeError, LaunchOptionError):
                continue
        choices = matches or fallbacks
        if not choices:
            raise LaunchOptionError("No Steam user configuration was found. Start Steam once, then try again.")
        return max(choices, key=lambda item: item.stat().st_mtime)

    @staticmethod
    def _validate(game: Game) -> str:
        if game.store.casefold() != "steam" or not game.app_id:
            raise LaunchOptionError("Automatic Proton launch-option management currently supports Steam games only.")
        return game.app_id

    def status(self, game: Game) -> LaunchOptionStatus:
        if game.store.casefold() != "steam" or not game.app_id:
            return LaunchOptionStatus("unsupported")
        record = self._records().get(game.id)
        try:
            path = Path(record.config_path) if record else self._find_config(game.app_id)
            _exists, current = read_launch_options(path, game.app_id)
        except (OSError, UnicodeError, LaunchOptionError):
            return LaunchOptionStatus("unavailable", record=record)
        if not record:
            return LaunchOptionStatus("not-configured", current)
        if current == record.applied:
            return LaunchOptionStatus("configured", current, record)
        if current == record.original:
            # Steam rewrites localconfig.vdf from memory when it exits, which
            # silently undoes edits made while it was running.
            return LaunchOptionStatus("reverted", current, record)
        return LaunchOptionStatus("changed", current, record)

    @staticmethod
    def _write(path: Path, text: str) -> None:
        mode = stat.S_IMODE(path.stat().st_mode)
        fd, name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass

    def apply(
        self, game: Game, proxy: str, arguments: Iterable[str] = (), hdr: bool = True,
        env: dict[str, str] | None = None,
    ) -> LaunchOptionRecord:
        app_id = self._validate(game)
        records = self._records()
        previous = records.get(game.id)
        path = Path(previous.config_path) if previous else self._find_config(app_id)
        text = path.read_text(encoding="utf-8")
        _exists, current = read_launch_options(path, app_id)
        if previous and current not in (previous.applied, previous.original):
            raise LaunchOptionConflict(
                "Steam launch options changed outside ShaderDeck. They were left untouched; remove or reconcile the external change manually first."
            )
        original = previous.original if previous else current
        arguments = tuple(arguments)
        env = dict(env or {})
        applied = build_launch_options(original, proxy, arguments, hdr, env)
        backup = path.with_name(path.name + ".shaderdeck-backup")
        if not backup.exists():
            shutil.copy2(path, backup)
        self._write(path, _set_launch_options(text, app_id, applied))
        record = LaunchOptionRecord(
            game.id, app_id, str(path), original, applied, proxy, arguments, hdr=hdr, env=env,
        )
        records[game.id] = record
        self._save(records)
        return record

    def remove(self, game: Game) -> None:
        self._validate(game)
        records = self._records()
        record = records.get(game.id)
        if not record:
            return
        path = Path(record.config_path)
        text = path.read_text(encoding="utf-8")
        _exists, current = read_launch_options(path, record.app_id)
        if current == record.original:
            del records[game.id]
            self._save(records)
            return
        if current != record.applied:
            raise LaunchOptionConflict(
                "Steam launch options changed outside ShaderDeck. They were left untouched to protect your custom arguments."
            )
        updated = (
            _remove_launch_options(text, record.app_id)
            if record.original is None
            else _set_launch_options(text, record.app_id, record.original)
        )
        self._write(path, updated)
        del records[game.id]
        self._save(records)
