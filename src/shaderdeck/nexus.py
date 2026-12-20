"""Nexus Mods: the v1 API with a personal API key, and nxm:// "Mod Manager Download" links.

- Premium accounts can ask for a file's download link directly, so a Nexus-only RenoDX add-on installs
  without the browser (as in RHI's NexusDownloadService).
- Free accounts get a download link only with the one-time key Nexus puts in an nxm:// link, which the
  site's "Mod Manager Download" button opens. ShaderDeck can be that link's handler (opt-in, see
  `set_default_handler`): it saves the file to the Downloads folder, where the RenoDX row's watcher
  picks it up.

Nexus's browser sign-in (SSO) needs an application registered with Nexus, so ShaderDeck takes a personal
API key from https://www.nexusmods.com/settings/api-keys instead. The key is stored like the GitHub token
(settings.json, mode 0600) and only ever sent to api.nexusmods.com.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import __version__

API = "https://api.nexusmods.com/v1"
API_KEYS_PAGE = "https://www.nexusmods.com/settings/api-keys"
PREMIUM_PAGE = "https://www.nexusmods.com/premium"
NXM_TYPE = "x-scheme-handler/nxm"
DESKTOP_ID = "io.github.GreatDanish1026.ShaderDeck.desktop"

_MOD_URL = re.compile(
    r"https?://(?:www\.|next\.)?nexusmods\.com/(?:games/)?([A-Za-z0-9_-]+)/mods/(\d+)", re.IGNORECASE)
_DOMAIN = re.compile(r"[A-Za-z0-9_-]{1,64}")


class NexusError(OSError):
    pass


class KeyRejected(NexusError):
    """Nexus refused the API key (HTTP 401)."""


class PremiumRequired(NexusError):
    """Direct downloads need Premium, or the key from an nxm:// link (HTTP 403)."""


@dataclass(frozen=True, slots=True)
class NexusUser:
    name: str
    premium: bool


@dataclass(frozen=True, slots=True)
class NexusFile:
    file_id: int
    name: str
    version: str
    category: str
    file_name: str
    uploaded: int
    size_kb: int = 0


@dataclass(frozen=True, slots=True)
class NxmLink:
    domain: str
    mod_id: int
    file_id: int
    key: str
    expires: int
    user_id: int | None = None

    @property
    def expired(self) -> bool:
        return self.expires <= time.time()


def parse_mod_url(url: str | None) -> tuple[str, int] | None:
    """A Nexus mod page URL -> (game domain, mod id)."""
    match = _MOD_URL.match((url or "").strip())
    return (match.group(1).casefold(), int(match.group(2))) if match else None


def files_page(domain: str, mod_id: int, file_id: int | None = None, mod_manager: bool = False) -> str:
    """The mod's Files tab, with one file selected. mod_manager: its button opens an nxm:// link."""
    url = f"https://www.nexusmods.com/{domain}/mods/{mod_id}?tab=files"
    if file_id:
        url += f"&file_id={file_id}"
        if mod_manager:
            url += "&nmm=1"
    return url


def parse_nxm(url: str) -> NxmLink | None:
    """nxm://<game>/mods/<mod>/files/<file>?key=…&expires=…&user_id=… -> NxmLink, or None if malformed."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.casefold() != "nxm" or not _DOMAIN.fullmatch(parts.netloc or ""):
        return None
    path = re.fullmatch(r"/mods/(\d+)/files/(\d+)/?", parts.path)
    query = urllib.parse.parse_qs(parts.query)
    key = (query.get("key") or [""])[0]
    expires = (query.get("expires") or [""])[0]
    user = (query.get("user_id") or [""])[0]
    if not path or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", key) or not expires.isdigit():
        return None
    return NxmLink(parts.netloc.casefold(), int(path.group(1)), int(path.group(2)), key, int(expires),
                   int(user) if user.isdigit() else None)


def main_file(files: list[NexusFile]) -> NexusFile | None:
    """The newest file in the MAIN category (what Nexus shows first), as RHI picks it."""
    main = [item for item in files if item.category.casefold() == "main"]
    return max(main, key=lambda item: item.uploaded) if main else None


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def parse_files(data: object) -> list[NexusFile]:
    items = data.get("files") if isinstance(data, dict) else None
    result: list[NexusFile] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not _as_int(item.get("file_id")):
            continue
        result.append(NexusFile(
            _as_int(item.get("file_id")), str(item.get("name") or ""), str(item.get("version") or ""),
            str(item.get("category_name") or ""), str(item.get("file_name") or ""),
            _as_int(item.get("uploaded_timestamp")), _as_int(item.get("size_kb")),
        ))
    return result


def parse_links(data: object) -> list[str]:
    """download_link.json: a list of mirrors, each with a "URI"; only https links to Nexus's CDN."""
    links = []
    for item in data if isinstance(data, list) else []:
        uri = item.get("URI") if isinstance(item, dict) else None
        if isinstance(uri, str) and urllib.parse.urlsplit(uri).scheme == "https":
            links.append(uri)
    return links


def safe_file_name(url: str, fallback: str) -> str:
    """The file name a download link points at, safe to create in the Downloads folder."""
    name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[^\w .()+-]", "_", name).strip(" .")
    return name[:180] or fallback


class NexusClient:
    def __init__(self, api_key: str, opener=urllib.request.urlopen):
        self.api_key = api_key
        self._open = opener

    def _get(self, path: str, query: dict[str, str] | None = None) -> object:
        url = f"{API}/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, headers={
            "apikey": self.api_key,
            "Accept": "application/json",
            "Application-Name": "ShaderDeck",
            "Application-Version": __version__,
            "User-Agent": f"ShaderDeck/{__version__}",
        })
        try:
            with self._open(request, timeout=20) as response:
                return json.loads(response.read(4 * 1024 * 1024))
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 401:
                raise KeyRejected("Nexus Mods rejected the API key. Check it in Preferences.") from None
            if error.code == 403:
                raise PremiumRequired("Nexus Mods only allows direct downloads with Premium") from None
            if error.code == 404:
                raise NexusError("Nexus Mods doesn't have that mod or file any more") from None
            if error.code == 429:
                raise NexusError("Nexus Mods' request limit is used up for now. Try again later.") from None
            raise NexusError(f"Nexus Mods answered with HTTP {error.code}") from None
        except (OSError, ValueError) as error:
            raise NexusError(f"Couldn't reach Nexus Mods: {error}") from None

    def validate(self) -> NexusUser:
        data = self._get("users/validate.json")
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            raise NexusError("Nexus Mods sent an unexpected answer")
        return NexusUser(data["name"], bool(data.get("is_premium")))

    def files(self, domain: str, mod_id: int) -> list[NexusFile]:
        return parse_files(self._get(f"games/{domain}/mods/{mod_id}/files.json"))

    def download_links(self, domain: str, mod_id: int, file_id: int,
                       key: str | None = None, expires: int | None = None) -> list[str]:
        query = {"key": key, "expires": str(expires)} if key and expires else None
        links = parse_links(self._get(f"games/{domain}/mods/{mod_id}/files/{file_id}/download_link.json", query))
        if not links:
            raise NexusError("Nexus Mods returned no download link")
        return links


# -- nxm:// handler -------------------------------------------------------------
# The handler is set in ~/.config/mimeapps.list (the freedesktop default-applications file), which works the
# same for the native app and the Flatpak (--filesystem=home). The desktop file doesn't claim the type, so
# ShaderDeck never takes nxm links from another mod manager unless the user turns this on.

def mimeapps_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".config" / "mimeapps.list"


def _read_sections(path: Path) -> list[tuple[str, list[str]]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in text.splitlines():
        if line.startswith("[") and line.rstrip().endswith("]"):
            sections.append((line.strip()[1:-1], []))
        else:
            sections[-1][1].append(line)
    return sections


def default_handler(path: Path) -> str | None:
    """The desktop file set as the nxm:// default in mimeapps.list, or None."""
    for name, lines in _read_sections(path):
        if name != "Default Applications":
            continue
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip() == NXM_TYPE:
                return next((entry for entry in value.strip().split(";") if entry), None)
    return None


def set_default_handler(path: Path, desktop_id: str | None) -> None:
    """Make desktop_id the nxm:// default (None removes the entry), keeping everything else in the file.

    ShaderDeck's own association is dropped whenever another app (or none) becomes the default."""
    sections = _read_sections(path) or [("", [])]
    for section in ("Default Applications", "Added Associations"):
        index = next((i for i, (name, _lines) in enumerate(sections) if name == section), None)
        if index is None:
            if not desktop_id:
                continue
            sections.append((section, []))
            index = len(sections) - 1
        lines = sections[index][1]
        existing = next((i for i, line in enumerate(lines) if line.partition("=")[0].strip() == NXM_TYPE), None)
        if section == "Added Associations":
            # Associations list every app that can open the type; only ours is added or dropped.
            values = [] if existing is None else [
                entry for entry in lines[existing].partition("=")[2].strip().split(";") if entry]
            values = [entry for entry in values if entry not in (DESKTOP_ID, desktop_id)]
            if desktop_id:
                values.insert(0, desktop_id)
            value = f"{NXM_TYPE}={';'.join(values)};" if values else None
        else:
            value = f"{NXM_TYPE}={desktop_id};" if desktop_id else None
        if existing is not None:
            if value:
                lines[existing] = value
            else:
                del lines[existing]
        elif value:
            # Before the blank lines that separate sections.
            position = len(lines)
            while position and not lines[position - 1].strip():
                position -= 1
            lines.insert(position, value)
    text = []
    for name, lines in sections:
        if name:
            text.append(f"[{name}]")
        text.extend(lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.shaderdeck-tmp")
    temporary.write_text("\n".join(text).rstrip("\n") + "\n", encoding="utf-8")
    temporary.replace(path)


def installed_desktop_file(desktop_id: str, home: Path | None = None) -> Path | None:
    """Where the host has ShaderDeck's desktop file; None when running from source (no handler possible)."""
    home = home or Path.home()
    for folder in (home / ".local/share/flatpak/exports/share/applications",
                   Path("/var/lib/flatpak/exports/share/applications"),
                   home / ".local/share/applications", Path("/usr/local/share/applications"),
                   Path("/usr/share/applications")):
        candidate = folder / desktop_id
        if candidate.is_file():
            return candidate
    return None


def unused_path(folder: Path, name: str) -> Path:
    """folder/name, or "name (2).ext"… when a file of that name exists already."""
    candidate = folder / name
    stem, suffix = Path(name).stem, Path(name).suffix
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({number}){suffix}"
        number += 1
    return candidate


class NexusService:
    """The API key from settings plus downloads; `download` is Installer._download (progress, .part files)."""

    def __init__(self, settings, cache_dir: Path, download):
        self.settings = settings
        self.cache_dir = cache_dir / "nexus"
        self._download = download

    def client(self) -> NexusClient | None:
        key = self.settings.nexus_api_key
        return NexusClient(key) if key else None

    @property
    def premium(self) -> bool:
        account = self.settings.nexus_account
        return bool(self.settings.nexus_api_key and account and account[1])

    def check(self, key: str | None = None) -> NexusUser:
        """Validate a key (the saved one by default) and remember the account it belongs to."""
        key = key or self.settings.nexus_api_key
        if not key:
            raise KeyRejected("No Nexus Mods API key")
        return NexusClient(key).validate()

    def main_file(self, domain: str, mod_id: int) -> NexusFile | None:
        client = self.client()
        return main_file(client.files(domain, mod_id)) if client else None

    def download_main(self, domain: str, mod_id: int) -> tuple[Path, NexusFile]:
        """Premium: fetch the mod's main file into the cache (kept, so a repair needs no new download)."""
        client = self.client()
        if not client:
            raise NexusError("Add your Nexus Mods API key in Preferences first")
        chosen = main_file(client.files(domain, mod_id))
        if not chosen:
            raise NexusError("This Nexus mod has no main file to download")
        folder = self.cache_dir / f"{domain}-{mod_id}-{chosen.file_id}"
        name = re.sub(r"[^\w .()+-]", "_", chosen.file_name).strip(" .")[:180] or f"{chosen.file_id}.zip"
        target = folder / name
        if not target.is_file():
            link = client.download_links(domain, mod_id, chosen.file_id)[0]
            self._download(link, target, chosen.name or "Nexus Mods file")
        return target, chosen

    def download_nxm(self, link: NxmLink, folder: Path) -> Path:
        """Free accounts: the file an nxm:// link names, saved under its own name in `folder`."""
        client = self.client()
        if not client:
            raise NexusError("Add your Nexus Mods API key in Preferences first")
        if link.expired:
            raise NexusError("This download link has expired. Click Mod Manager Download on Nexus Mods again.")
        url = client.download_links(link.domain, link.mod_id, link.file_id, link.key, link.expires)[0]
        target = unused_path(folder, safe_file_name(url, f"nexus-{link.mod_id}-{link.file_id}.zip"))
        return self._download(url, target, target.name)


def handler_enabled(home: Path | None = None) -> bool:
    return default_handler(mimeapps_path(home)) == DESKTOP_ID
