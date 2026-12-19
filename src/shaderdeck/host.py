"""Helpers for talking to the host system, including from inside a Flatpak.

A Flatpak sandbox has its own PID namespace, so /proc only lists sandboxed
processes. Launcher detection and game monitoring must ask the host instead.
"""
from __future__ import annotations

import os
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


def host_command_lines(proc_root: Path = Path("/proc")) -> list[list[str]]:
    """Return the argument vectors of every process visible on the host."""
    if not in_flatpak() or proc_root != Path("/proc"):
        return list(_local_command_lines(proc_root))
    try:
        result = run_host(["ps", "-eo", "args="], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    # ps joins arguments with spaces; splitting on whitespace is enough to
    # recover executable basenames, which is all callers compare.
    return [line.split() for line in result.stdout.splitlines() if line.strip()]


def basename(argument: str) -> str:
    return argument.replace("\\", "/").rsplit("/", 1)[-1]


def process_running(
    names: Iterable[str], proc_root: Path = Path("/proc"), any_argument: bool = False,
) -> bool:
    """True when a process's executable (or, optionally, any argument) matches a name."""
    wanted = {name.casefold() for name in names}
    for arguments in host_command_lines(proc_root):
        candidates = arguments if any_argument else arguments[:1]
        if any(basename(argument).casefold() in wanted for argument in candidates):
            return True
    return False


def which_host(program: str) -> bool:
    if not in_flatpak():
        return shutil.which(program) is not None
    try:
        return run_host(["which", program], timeout=5).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
