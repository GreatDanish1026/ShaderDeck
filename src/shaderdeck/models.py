from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class Game:
    id: str
    name: str
    store: str
    install_dir: Path
    executable: Path | None = None
    prefix: Path | None = None
    app_id: str | None = None
    executables: list[Path] = field(default_factory=list)
    cover_url: str | None = None
    engine: str | None = None
    native_linux: bool = False
    # The launcher's own per-game settings file (Heroic JSON or Lutris YAML).
    config_path: Path | None = None
    # Heroic's store backend (legendary, gog or nile), used for launch URIs.
    runner: str | None = None
    # Bottles: the bottle's name and the program's name, for bottles-cli run -b … -p ….
    bottle: str | None = None
    program: str | None = None

    @property
    def is_ready(self) -> bool:
        return self.executable is not None and self.executable.exists()


@dataclass(slots=True)
class RenoDxMod:
    name: str
    url: str | None
    status: str = "unknown"
    maintainer: str = ""
    source_url: str | None = None
    sha256: str | None = None


@dataclass(slots=True)
class LumaMod:
    name: str
    url: str | None
    status: str = "unknown"
    author: str = ""
    source_url: str | None = None
    notes: str = ""
    sha256: str | None = None


@dataclass(slots=True)
class ManagedFile:
    path: str
    component: str
    sha256: str
    backup: str | None = None
    previous_component: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ManagedFile":
        return cls(**value)


@dataclass(frozen=True, slots=True)
class ManagedFileIssue:
    path: Path
    component: str
    reason: str


@dataclass(frozen=True, slots=True)
class InstallHealth:
    managed_files: int
    issues: tuple[ManagedFileIssue, ...] = ()

    @property
    def healthy(self) -> bool:
        return self.managed_files > 0 and not self.issues

    def needs_repair(self, component: str) -> bool:
        return any(issue.component == component for issue in self.issues)


@dataclass(slots=True)
class GameInstall:
    game_id: str
    game_name: str
    executable: str
    files: list[ManagedFile] = field(default_factory=list)
    reshade_version: str | None = None
    reshade_channel: str = "stable"
    reshade_release: str | None = None
    reshade_template: str | None = None
    reshade_template_backup: str | None = None
    renodx_name: str | None = None
    renodx_url: str | None = None
    renodx_release: str | None = None
    peak_nits: int | None = None
    luma_name: str | None = None
    luma_url: str | None = None
    luma_release: str | None = None
    # REFramework (dinput8.dll) for RE Engine games.
    reframework_name: str | None = None
    reframework_url: str | None = None
    reframework_release: str | None = None
    # OptiScaler, installed as optiscaler_dll. optiscaler_reshade: ReShade's DLL name before OptiScaler
    # took it (ReShade then loads through OptiScaler as ReShade64.dll).
    optiscaler_dll: str | None = None
    optiscaler_name: str | None = None
    optiscaler_url: str | None = None
    optiscaler_release: str | None = None
    optiscaler_dlss_inputs: bool = True
    optiscaler_reshade: str | None = None
    optiscaler_optipatcher: bool = False
    # Ultimate ASI Loader, installed under asi_dll (e.g. "version.dll").
    asi_dll: str | None = None
    asi_name: str | None = None
    asi_url: str | None = None
    asi_release: str | None = None
    # Frame limiter add-on (limiters.py): one of ReLimiter / Display Commander per game.
    limiter_id: str | None = None
    limiter_name: str | None = None     # display name with version, e.g. "ReLimiter v4.1.16"
    limiter_url: str | None = None
    limiter_release: str | None = None
    # DLSS 5 neural rendering (neural.py): addon-dlssnr-linux; neural_model says where the model came from.
    neural_name: str | None = None
    neural_url: str | None = None
    neural_release: str | None = None
    neural_model: str | None = None
    # Shader pack id -> installed repository commit.
    shader_packs: dict[str, str] = field(default_factory=dict)
    # ReShade add-on id (addons.py) -> installed release fingerprint.
    addons: dict[str, str] = field(default_factory=dict)
    # Implicit-layer registry value added for Vulkan games (see vulkan.py).
    vulkan_layer: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "GameInstall":
        value = dict(value)
        value["files"] = [ManagedFile.from_dict(item) for item in value.get("files", [])]
        return cls(**value)
