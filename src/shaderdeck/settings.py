"""User preferences stored as a small JSON file in the data folder."""
from __future__ import annotations

import json
import os
from pathlib import Path


class Settings:
    def __init__(self, path: Path):
        self.path = path
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        self.data: dict = data if isinstance(data, dict) else {}

    @property
    def github_token(self) -> str | None:
        value = self.data.get("github_token")
        return value if isinstance(value, str) and value else None

    @github_token.setter
    def github_token(self, value: str | None) -> None:
        value = (value or "").strip()
        if value:
            self.data["github_token"] = value
        else:
            self.data.pop("github_token", None)
        self.save()

    @property
    def peak_nits(self) -> int | None:
        """Preferences › HDR: the peak brightness written into RenoDX and Luma; None leaves their default."""
        value = self.data.get("peak_nits")
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    @peak_nits.setter
    def peak_nits(self, value: int | None) -> None:
        if value:
            self.data["peak_nits"] = int(value)
        else:
            self.data.pop("peak_nits", None)
        self.save()

    @property
    def nexus_api_key(self) -> str | None:
        """Preferences › Nexus Mods: a personal API key (only sent to api.nexusmods.com)."""
        value = self.data.get("nexus_api_key")
        return value if isinstance(value, str) and value else None

    @nexus_api_key.setter
    def nexus_api_key(self, value: str | None) -> None:
        value = (value or "").strip()
        if value:
            self.data["nexus_api_key"] = value
        else:
            self.data.pop("nexus_api_key", None)
            self.data.pop("nexus_account", None)
        self.save()

    @property
    def nexus_account(self) -> tuple[str, bool] | None:
        """(user name, premium) from the last key check, so the UI knows without asking Nexus each time."""
        value = self.data.get("nexus_account")
        if isinstance(value, dict) and isinstance(value.get("name"), str):
            return value["name"], bool(value.get("premium"))
        return None

    @nexus_account.setter
    def nexus_account(self, value: tuple[str, bool] | None) -> None:
        if value:
            self.data["nexus_account"] = {"name": value[0], "premium": bool(value[1])}
        else:
            self.data.pop("nexus_account", None)
        self.save()

    @property
    def nexus_previous_handler(self) -> str | None:
        """The nxm:// handler before ShaderDeck took over ("" when there was none); restored when turned off."""
        value = self.data.get("nexus_previous_handler")
        return value if isinstance(value, str) else None

    @nexus_previous_handler.setter
    def nexus_previous_handler(self, value: str | None) -> None:
        if value is None:
            self.data.pop("nexus_previous_handler", None)
        else:
            self.data["nexus_previous_handler"] = value
        self.save()

    @property
    def auto_update(self) -> bool:
        """Install updates found by the startup check without asking (off by default)."""
        return self.data.get("auto_update") is True

    @auto_update.setter
    def auto_update(self, value: bool) -> None:
        if value:
            self.data["auto_update"] = True
        else:
            self.data.pop("auto_update", None)
        self.save()

    @property
    def check_app_updates(self) -> bool:
        """Look for a newer ShaderDeck once a day (on by default; Flathub installs never check)."""
        return self.data.get("check_app_updates") is not False

    @check_app_updates.setter
    def check_app_updates(self, value: bool) -> None:
        if value:
            self.data.pop("check_app_updates", None)
        else:
            self.data["check_app_updates"] = False
        self.save()

    @property
    def skipped_app_version(self) -> str | None:
        """A ShaderDeck version the user chose to skip: no banner for it (a later one shows again)."""
        value = self.data.get("skipped_app_version")
        return value if isinstance(value, str) else None

    @skipped_app_version.setter
    def skipped_app_version(self, value: str | None) -> None:
        if value:
            self.data["skipped_app_version"] = value
        else:
            self.data.pop("skipped_app_version", None)
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        # The token is read-only (no scopes), but keep it private to the user.
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as handle:
            json.dump(self.data, handle, indent=2)
        temporary.replace(self.path)
