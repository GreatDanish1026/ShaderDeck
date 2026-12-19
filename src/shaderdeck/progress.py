"""Progress of the install running on this thread, for the UI's busy toast.

The UI wraps an install in reporting(callback); the installer calls report() and download() without
knowing who listens. Nothing listens outside reporting(), so tests and Update All runs stay quiet.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import BinaryIO

_local = threading.local()
CHUNK = 256 * 1024
INTERVAL = 0.25  # seconds between download updates


@contextmanager
def reporting(callback: Callable[[str], None]) -> Iterator[None]:
    previous = getattr(_local, "callback", None)
    _local.callback = callback
    try:
        yield
    finally:
        _local.callback = previous


def report(text: str) -> None:
    callback = getattr(_local, "callback", None)
    if callback:
        callback(text)


def megabytes(size: int) -> str:
    value = size / 1_000_000
    return f"{value:.1f}" if value < 10 else f"{value:.0f}"


def download_text(label: str, received: int, total: int) -> str:
    """"Downloading OptiScaler… 34 of 70 MB" (just "34 MB" when the server doesn't say the size)."""
    if total > 0:
        return f"Downloading {label}… {megabytes(min(received, total))} of {megabytes(total)} MB"
    return f"Downloading {label}… {megabytes(received)} MB"


def download(response, output: BinaryIO, label: str) -> None:
    """Copy an HTTP response to a file, reporting how much has arrived."""
    total = int(response.headers.get("Content-Length") or 0)
    received = 0
    last = 0.0
    report(f"Downloading {label}…")
    while chunk := response.read(CHUNK):
        output.write(chunk)
        received += len(chunk)
        now = time.monotonic()
        if now - last >= INTERVAL:
            last = now
            report(download_text(label, received, total))
    report(download_text(label, received, total))
