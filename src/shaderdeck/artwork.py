from __future__ import annotations

import hashlib
import shutil
import re
import urllib.request
import urllib.parse
from pathlib import Path


_STEAM_ARTWORK = re.compile(
    r"^(https://cdn\.cloudflare\.steamstatic\.com/steam/apps/\d+)/[^/?]+(?:\?.*)?$"
)


def artwork_candidates(url: str) -> list[str]:
    """Return preferred and fallback URLs for remotely hosted artwork."""
    match = _STEAM_ARTWORK.match(url)
    if not match:
        return [url]
    base = match.group(1)
    return [
        url,
        f"{base}/library_600x900.jpg",
        f"{base}/header.jpg",
    ]


class ArtworkService:
    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir / "covers"

    def fetch(self, url: str) -> Path:
        if url.startswith("file://"):
            path = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path))
            if path.is_file():
                return path
            raise FileNotFoundError(path)
        suffix = Path(url.split("?", 1)[0]).suffix.casefold()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
            suffix = ".jpg"
        destination = self.cache_dir / f"{hashlib.sha256(url.encode()).hexdigest()}{suffix}"
        if destination.exists() and destination.stat().st_size > 0:
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(destination.suffix + ".part")
        last_error: Exception | None = None
        for candidate in artwork_candidates(url):
            request = urllib.request.Request(candidate, headers={"User-Agent": "ShaderDeck/0.2"})
            try:
                with urllib.request.urlopen(request, timeout=20) as response, temporary.open("wb") as output:
                    content_type = response.headers.get("Content-Type", "").casefold()
                    if content_type and not content_type.startswith("image/"):
                        raise ValueError("Artwork URL did not return an image")
                    length = response.headers.get("Content-Length")
                    if length and int(length) > 10 * 1024 * 1024:
                        raise ValueError("Artwork is unexpectedly large")
                    shutil.copyfileobj(response, output, 1024 * 1024)
                temporary.replace(destination)
                return destination
            except Exception as error:
                last_error = error
                temporary.unlink(missing_ok=True)
        assert last_error is not None
        raise last_error
