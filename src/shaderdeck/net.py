"""Small HTTP helper for metadata requests, with a persistent ETag cache.

GitHub allows 60 unauthenticated API requests an hour. A conditional request
(``If-None-Match``) answered with 304 Not Modified doesn't count against that
limit, so remembering ETags across launches keeps routine update checks free.
An optional personal access token (no scopes needed) raises the limit to 5,000.

Use :func:`fetch` for small documents (JSON, Markdown). Large downloads stream
straight to disk elsewhere and are not cached here.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import __version__

USER_AGENT = f"ShaderDeck/{__version__}"
MAX_BYTES = 16 * 1024 * 1024
UNUSED_DAYS = 30
_GITHUB_API = "api.github.com"

_lock = threading.Lock()
_cache_dir: Path | None = None
_token: str | None = None
_index: dict[str, dict] | None = None


class FetchError(OSError):
    """A request failed and no cached copy was available."""


# -- Transport policy -----------------------------------------------------------------------------
# Every urllib request in the app goes through this opener (installed below): mods are code that
# runs in games, so they only come over HTTPS, and credentials never follow a redirect to another host.
SECRET_HEADERS = ("authorization", "apikey")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class InsecureURL(urllib.error.URLError):
    """A URL that isn't HTTPS (plain HTTP, file://, ftp://…)."""


def allowed_url(url: str) -> bool:
    """HTTPS, or plain HTTP to this computer (tests)."""
    parts = urlparse(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK)


class _HttpsOnly(urllib.request.BaseHandler):
    handler_order = 100  # before the default handlers

    def default_open(self, request: urllib.request.Request):
        if not allowed_url(request.full_url):
            raise InsecureURL(f"Refusing a download that isn't HTTPS: {request.full_url[:120]}")
        return None  # let the normal handlers open it


class _Redirects(urllib.request.HTTPRedirectHandler):
    """urllib copies every header onto a redirect, credentials included, whatever the new host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlparse(newurl).hostname != urlparse(req.full_url).hostname:
            for name in list(new.headers):
                if name.casefold() in SECRET_HEADERS:
                    del new.headers[name]
        return new


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_HttpsOnly, _Redirects)


urllib.request.install_opener(_opener())


def configure(cache_dir: Path | None, token: str | None = None) -> None:
    """Set where responses are cached and the optional GitHub token."""
    global _cache_dir, _index
    with _lock:
        _cache_dir = cache_dir / "http" if cache_dir else None
        _index = None
    set_token(token)


def set_token(token: str | None) -> None:
    global _token
    _token = (token or "").strip() or os.environ.get("SHADERDECK_GITHUB_TOKEN") or None


def has_token() -> bool:
    return bool(_token)


def _key(url: str, accept: str | None) -> str:
    return hashlib.sha256(f"{accept or ''} {url}".encode()).hexdigest()[:32]


def _load_index() -> dict[str, dict]:
    global _index
    if _index is not None:
        return _index
    _index = {}
    if _cache_dir:
        try:
            data = json.loads((_cache_dir / "index.json").read_text())
        except (OSError, ValueError):
            data = {}
        cutoff = time.time() - UNUSED_DAYS * 86400
        if isinstance(data, dict):
            _index = {
                key: value for key, value in data.items()
                if isinstance(value, dict) and value.get("used", 0) >= cutoff
            }
    return _index


def _save_index() -> None:
    if not _cache_dir or _index is None:
        return
    _cache_dir.mkdir(parents=True, exist_ok=True)
    temporary = _cache_dir / "index.json.tmp"
    temporary.write_text(json.dumps(_index))
    temporary.replace(_cache_dir / "index.json")


def _cached_body(key: str) -> bytes | None:
    if not _cache_dir:
        return None
    try:
        return (_cache_dir / f"{key}.body").read_bytes()
    except OSError:
        return None


def cached(url: str, accept: str | None = None) -> bytes | None:
    """The last downloaded copy of a URL, without touching the network."""
    return _cached_body(_key(url, accept))


def request(url: str, accept: str | None = None, method: str = "GET") -> urllib.request.Request:
    """A request with ShaderDeck's User-Agent, plus the token for GitHub's API."""
    headers = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    if _token and urlparse(url).hostname == _GITHUB_API:
        headers["Authorization"] = f"Bearer {_token}"
    return urllib.request.Request(url, headers=headers, method=method)


def fetch(url: str, *, accept: str | None = None, timeout: float = 20,
          max_bytes: int = MAX_BYTES, stale_ok: bool = True) -> bytes:
    """Fetch a small document, revalidating a cached copy with its ETag.

    When the request fails (offline, rate limited) and ``stale_ok`` is true,
    the last good copy is returned instead of raising.
    """
    key = _key(url, accept)
    with _lock:
        entry = dict(_load_index().get(key) or {})
    cached = _cached_body(key) if entry else None
    req = request(url, accept)
    if cached is not None:
        if entry.get("etag"):
            req.add_header("If-None-Match", entry["etag"])
        if entry.get("modified"):
            req.add_header("If-Modified-Since", entry["modified"])
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
            headers = getattr(response, "headers", None) or {}
            etag = headers.get("ETag")
            modified = headers.get("Last-Modified")
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 304 and cached is not None:
            _touch(key, entry)
            return cached
        if stale_ok and cached is not None:
            return cached
        raise
    except OSError as error:
        if stale_ok and cached is not None:
            return cached
        raise FetchError(str(error)) from error
    if len(body) > max_bytes:
        raise FetchError(f"{url} is larger than {max_bytes} bytes")
    if _cache_dir and (etag or modified):
        try:
            _cache_dir.mkdir(parents=True, exist_ok=True)
            temporary = _cache_dir / f"{key}.tmp"
            temporary.write_bytes(body)
            temporary.replace(_cache_dir / f"{key}.body")
            _touch(key, {"url": url, "etag": etag, "modified": modified})
        except OSError:
            pass
    return body


def _touch(key: str, entry: dict) -> None:
    with _lock:
        index = _load_index()
        index[key] = {**entry, "used": time.time()}
        try:
            _save_index()
        except OSError:
            pass


def fetch_json(url: str, **kwargs) -> object:
    return json.loads(fetch(url, **kwargs))


def github_latest_tag(repo: str, timeout: float = 15) -> str | None:
    """A repository's latest release tag, from the /releases/latest redirect (no API call)."""
    import re
    import urllib.parse

    request = urllib.request.Request(
        f"https://github.com/{repo}/releases/latest", headers={"User-Agent": USER_AGENT}, method="HEAD",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        match = re.search(r"/releases/tag/([^/?#]+)", urllib.parse.urlsplit(response.geturl()).path)
    return urllib.parse.unquote(match.group(1)) if match else None


def github_branch_head(repo: str, branch: str, timeout: float = 20) -> str | None:
    """The commit a branch points at, from git's smart-HTTP ref list.

    Unlike the REST API (60 requests an hour without a token) this isn't rate-limited. The list isn't
    cached: it changes with every push, and a stale answer would hide updates."""
    import re

    req = urllib.request.Request(
        f"https://github.com/{repo}.git/info/refs?service=git-upload-pack",
        headers={"User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        body = response.read(MAX_BYTES)
    match = re.search(rb"([0-9a-f]{40}) refs/heads/" + re.escape(branch.encode()) + rb"(?:\n|\x00)", body)
    return match.group(1).decode() if match else None


class TokenRejected(OSError):
    """GitHub answered 401: the token is wrong, expired or revoked."""


def parse_rate_limit(data: object) -> tuple[int, int]:
    """(remaining, limit) for GitHub's core API from a /rate_limit response."""
    core = data.get("resources", {}).get("core", {}) if isinstance(data, dict) else {}
    remaining, limit = core.get("remaining"), core.get("limit")
    if not isinstance(remaining, int) or not isinstance(limit, int):
        raise ValueError("Unexpected rate limit response")
    return remaining, limit


def github_rate_limit(token: str | None, timeout: float = 15) -> tuple[int, int]:
    """Check a token (or anonymous access); /rate_limit itself doesn't count against the limit."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token.strip()}"
    request = urllib.request.Request(f"https://{_GITHUB_API}/rate_limit", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return parse_rate_limit(json.loads(response.read(64 * 1024)))
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise TokenRejected("GitHub rejected this token") from error
        raise
