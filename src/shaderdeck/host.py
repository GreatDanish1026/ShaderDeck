"""Helpers for talking to the host system, including from inside a Flatpak.

A Flatpak sandbox has its own PID namespace, so /proc only lists sandboxed
processes. Launcher detection and game monitoring must ask the host instead.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, Sequence


def in_flatpak() -> bool:
    return bool(os.environ.get("FLATPAK_ID")) or Path("/.flatpak-info").exists()


def host_command(argv: Sequence[str]) -> list[str]:
    """Return argv wrapped so it runs on the host when sandboxed."""
    if in_flatpak():
        return ["flatpak-spawn", "--host", *argv]
    return list(argv)


def run_host(argv: Sequence[str], timeout: float = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        host_command(argv), capture_output=True, text=True, timeout=timeout, check=False,
    )


def _local_command_lines(proc_root: Path) -> Iterable[list[str]]:
    try:
        processes = list(proc_root.iterdir())
    except OSError:
        return
    for process in processes:
        if not process.name.isdigit():
            continue
        try:
            raw = (process / "cmdline").read_bytes()
        except OSError:
            continue
        if raw:
            yield [part.decode(errors="ignore") for part in raw.split(b"\0") if part]


def _host_ps_lines() -> list[str]:
    """Every host process's command line, one string each (`ps` joins arguments with spaces)."""
    try:
        result = run_host(["ps", "-eo", "args="], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _matches(name: str, arguments: list[str] | str, any_argument: bool) -> bool:
    if isinstance(arguments, str):
        # A `ps` line: arguments are joined with spaces, and names can contain spaces ("Hollow Knight.exe"),
        # so the name is looked for in the whole line, after a path separator or space, before a space or end.
        flags = re.IGNORECASE
        if any_argument:
            return re.search(r"(?:^|[\s/\\])" + re.escape(name) + r"(?=\s|$)", arguments, flags) is not None
        return re.match(r"(?:\S*[/\\])?" + re.escape(name) + r"(?=\s|$)", arguments, flags) is not None
    candidates = arguments if any_argument else arguments[:1]
    return any(basename(argument).casefold() == name.casefold() for argument in candidates)


def running_names(
    names: Iterable[str], proc_root: Path = Path("/proc"), any_argument: bool = False,
) -> set[str]:
    """The names (as given) of the processes that are running: one look at the process list for all of them."""
    wanted = list(dict.fromkeys(names))
    if in_flatpak() and proc_root == Path("/proc"):
        lines: Iterable[list[str] | str] = _host_ps_lines()
    else:
        lines = list(_local_command_lines(proc_root))
    found: set[str] = set()
    for arguments in lines:
        for name in wanted:
            if name not in found and _matches(name, arguments, any_argument):
                found.add(name)
    return found


def basename(argument: str) -> str:
    return argument.replace("\\", "/").rsplit("/", 1)[-1]


def process_running(
    names: Iterable[str], proc_root: Path = Path("/proc"), any_argument: bool = False,
) -> bool:
    """True when a process's executable (or, optionally, any argument) matches a name."""
    return bool(running_names(names, proc_root, any_argument))


def which_host(program: str) -> bool:
    if not in_flatpak():
        return shutil.which(program) is not None
    try:
        return run_host(["which", program], timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
