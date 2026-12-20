"""Every long-lived backend object, built once and shared by the UI."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .anticheat import VacService
from .app_updates import AppUpdateService
from .artwork import ArtworkService
from .backups import BackupService
from .catalog import CatalogService
from .config import cache_dir, data_dir
from .ini_templates import TemplateLibrary
from .installer import InstallStore, Installer
from .launchers import LaunchManager
from .manifest import ManifestService
from .reshade_channels import ReShadeChannelService
from .rules import RulesService
from .settings import Settings
from . import net
from .safe_launch import SafeModeManager
from .shaders import ShaderPackService
from .addons import AddonService
from .nexus import NexusService
from .history import History
from .rollback import RollbackService


@dataclass
class Services:
    data: Path = field(default_factory=data_dir)
    cache: Path = field(default_factory=cache_dir)

    def __post_init__(self) -> None:
        self.settings = Settings(self.data / "settings.json")
        net.configure(self.cache, self.settings.github_token)
        self.rules = RulesService()
        self.store = InstallStore(self.data / "installs.json")
        self.installer = Installer(self.cache, self.store, self.rules)
        self.installer.default_peak_nits = self.settings.peak_nits
        self.backups = BackupService(self.store)
        self.catalog = CatalogService(self.cache)
        self.manifests = ManifestService(self.cache)
        self.artwork = ArtworkService(self.cache)
        self.vac = VacService(self.cache)
        self.launchers = LaunchManager(self.data)
        self.reshade_channels = ReShadeChannelService()
        self.templates = TemplateLibrary(self.data / "reshade-templates")
        self.safe_mode = SafeModeManager(self.data / "safe-mode.json", self.store)
        self.shaders = ShaderPackService(self.cache, self.installer)
        self.addons = AddonService(self.installer)
        self.nexus = NexusService(self.settings, self.cache, self.installer._download)
        self.history = History(self.data / "history.json", self._component_name)
        self.store.observer = self.history.observe
        self.rollback = RollbackService(self.data / "rollback", self.installer, self.backups)
        self.app_updates = AppUpdateService(self.cache)

    def _component_name(self, key: str) -> str:
        """"shaders:sweetfx" -> "SweetFX", "addon:autohdr" -> "AutoHDR" (for the history)."""
        from .shaders import PACKS_BY_ID

        kind, _, ident = key.partition(":")
        if kind == "shaders" and ident in PACKS_BY_ID:
            return PACKS_BY_ID[ident].name
        if kind == "addon" and (addon := self.addons.find(ident)):
            return addon.name
        return ident
