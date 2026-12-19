"""ReShade for Windows Vulkan games under Proton or Wine (experimental).

Wine's built-in ``vulkan-1.dll`` forwards straight to the host driver and never
loads Windows layers, so ReShade's Vulkan layer is ignored. Proton prefixes do
register ``winevulkan.json`` as a Vulkan driver for the official Khronos
loader, though. The setup therefore:

1. places the official Windows ``vulkan-1.dll`` loader beside the game and
   overrides ``vulkan-1`` to native,
2. installs ``ReShade64.dll`` with a layer manifest beside it, and
3. registers that manifest as an implicit layer in the prefix registry.

The registry is edited as text so ShaderDeck never runs Wine against a Proton
prefix (doing so can replace Proton's built-in DLLs).
"""
from __future__ import annotations

import json
import re
import shutil
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePath

VULKAN_PROXY = "vulkan-1.dll"
LOADER_ARCHIVE_URL = "https://sdk.lunarg.com/sdk/download/latest/windows/vulkan-runtime-components.zip"
LOADER_VERSION_URL = "https://vulkan.lunarg.com/sdk/latest/windows.json"
LAYER_KEYS = {
    64: r"Software\Khronos\Vulkan\ImplicitLayers",
    32: r"Software\Wow6432Node\Khronos\Vulkan\ImplicitLayers",
}


class VulkanSetupError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class LayerRegistration:
    """One registry value ShaderDeck added, so removal touches nothing else."""

    registry: str
    key: str
    value: str
    created_key: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "registry": self.registry, "key": self.key, "value": self.value,
            "created_key": self.created_key,
        }

    @classmethod
    def from_dict(cls, value: dict[str, object]) -> "LayerRegistration":
        return cls(
            str(value["registry"]), str(value["key"]), str(value["value"]),
            bool(value.get("created_key")),
        )


def layer_manifest(architecture: int) -> str:
    """The layer manifest ReShade's own installer writes beside its DLL."""
    return json.dumps({
        "file_format_version": "1.0.0",
        "layer": {
            "name": "VK_LAYER_reshade",
            "type": "GLOBAL",
            "library_path": f".\\ReShade{architecture}.dll",
            "api_version": "1.3.268",
            "implementation_version": "1",
            "description": f"crosire's ReShade post-processing injector for {architecture}-bit",
            "device_extensions": [{
                "name": "VK_EXT_tooling_info",
                "spec_version": "1",
                "entrypoints": ["vkGetPhysicalDeviceToolPropertiesEXT"],
            }],
            "disable_environment": {"DISABLE_VK_LAYER_reshade_1": "1"},
        },
    }, indent="\t") + "\n"


def windows_path(path: Path) -> str:
    """Translate a host path to Wine's default Z: drive mapping."""
    return "Z:" + str(path.resolve()).replace("/", "\\")


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _section_header(key: str) -> re.Pattern[str]:
    return re.compile(r"^\[" + re.escape(_escape(key)) + r"\](?:\s+\d+)?\s*$", re.IGNORECASE | re.MULTILINE)


def _section_bounds(text: str, key: str) -> tuple[int, int] | None:
    match = _section_header(key).search(text)
    if not match:
        return None
    following = re.compile(r"^\[", re.MULTILINE).search(text, match.end())
    return match.start(), following.start() if following else len(text)


def add_layer(registry: Path, key: str, value: str) -> LayerRegistration:
    """Register a DWORD 0 implicit-layer value, the format the Vulkan loader expects."""
    if not registry.is_file():
        raise VulkanSetupError("The game's Wine prefix has no system.reg; launch the game once first")
    text = registry.read_text(encoding="utf-8", errors="surrogateescape")
    line = f'"{_escape(value)}"=dword:00000000\n'
    bounds = _section_bounds(text, key)
    if bounds:
        start, end = bounds
        section = text[start:end]
        if line.strip() in (existing.strip() for existing in section.splitlines()):
            return LayerRegistration(str(registry), key, value, False)
        header_end = text.index("\n", start) + 1
        # Keep Wine's optional "#time=" metadata line directly below the header.
        while text.startswith("#", header_end):
            header_end = text.index("\n", header_end) + 1
        updated = text[:header_end] + line + text[header_end:]
        created = False
    else:
        separator = "" if text.endswith("\n\n") else ("\n" if text.endswith("\n") else "\n\n")
        updated = f"{text}{separator}[{_escape(key)}] {int(time.time())}\n{line}"
        created = True
    _write(registry, updated)
    return LayerRegistration(str(registry), key, value, created)


def remove_layer(registration: LayerRegistration) -> None:
    registry = Path(registration.registry)
    if not registry.is_file():
        return
    text = registry.read_text(encoding="utf-8", errors="surrogateescape")
    bounds = _section_bounds(text, registration.key)
    if not bounds:
        return
    start, end = bounds
    line = f'"{_escape(registration.value)}"=dword:00000000'
    section_lines = text[start:end].splitlines(keepends=True)
    kept = [item for item in section_lines if item.strip() != line]
    if len(kept) == len(section_lines):
        return
    values = [item for item in kept[1:] if item.strip() and not item.startswith("#")]
    before = text[:start]
    if registration.created_key and not values:
        kept = []
        # Drop the blank separator line add_layer inserted before the section.
        if before.endswith("\n\n"):
            before = before[:-1]
    _write(registry, before + "".join(kept) + text[end:])


def _write(path: Path, text: str) -> None:
    backup = path.with_name(path.name + ".shaderdeck-backup")
    if not backup.exists():
        shutil.copy2(path, backup)
    temporary = path.with_name(f".{path.name}.shaderdeck-tmp")
    temporary.write_text(text, encoding="utf-8", errors="surrogateescape")
    temporary.replace(path)


def prefix_for(game) -> Path | None:
    prefix = getattr(game, "prefix", None)
    if prefix and (Path(prefix) / "system.reg").is_file():
        return Path(prefix)
    return None


class VulkanLoaderService:
    """Downloads and caches the official Khronos Windows loader from LunarG."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir / "vulkan"

    @staticmethod
    def _request(url: str) -> urllib.request.Request:
        return urllib.request.Request(url, headers={"User-Agent": "ShaderDeck"})

    def latest_version(self) -> str:
        with urllib.request.urlopen(self._request(LOADER_VERSION_URL), timeout=20) as response:
            version = str(json.loads(response.read()).get("windows", ""))
        if not re.fullmatch(r"\d+(?:\.\d+){2,3}", version):
            raise VulkanSetupError("Could not determine the latest Vulkan runtime version")
        return version

    def archive(self) -> Path:
        cached = sorted(self.cache_dir.glob("vulkan-runtime-*.zip"))
        try:
            version = self.latest_version()
        except Exception:
            if cached:
                return cached[-1]
            raise
        archive = self.cache_dir / f"vulkan-runtime-{version}.zip"
        if archive.exists() and zipfile.is_zipfile(archive):
            return archive
        archive.parent.mkdir(parents=True, exist_ok=True)
        temporary = archive.with_suffix(".part")
        try:
            with urllib.request.urlopen(self._request(LOADER_ARCHIVE_URL), timeout=120) as response, temporary.open("wb") as output:
                shutil.copyfileobj(response, output)
            if not zipfile.is_zipfile(temporary):
                raise VulkanSetupError("The Vulkan runtime download is not a valid archive")
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
        for stale in cached:
            if stale != archive:
                stale.unlink(missing_ok=True)
        return archive

    def extract_loader(self, architecture: int, destination: Path, archive: Path | None = None) -> Path:
        folder = "x64" if architecture == 64 else "x86"
        with zipfile.ZipFile(archive or self.archive()) as contents:
            member = next(
                (name for name in contents.namelist()
                 if PurePath(name).parts[-2:] == (folder, "vulkan-1.dll")),
                None,
            )
            if not member:
                raise VulkanSetupError(f"The Vulkan runtime has no {folder} loader")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with contents.open(member) as source, destination.open("wb") as output:
                shutil.copyfileobj(source, output)
        return destination
