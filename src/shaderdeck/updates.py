from __future__ import annotations

from pathlib import Path

from .catalog import generic_source, generic_ue_extended, generic_unity, match_luma, match_mod
from .installer import InstallError, pe_architecture
from .manifest import GameManifest, match_manifest_luma, match_manifest_renodx
from .models import Game, GameInstall, LumaMod, RenoDxMod


PROXY_FILENAMES = {"dxgi.dll", "d3d11.dll", "d3d10.dll", "d3d9.dll", "opengl32.dll", "vulkan-1.dll"}


def installed_proxy(install: GameInstall) -> str:
    return installed_reshade_target(install)[0]


def installed_reshade_target(install: GameInstall) -> tuple[str, Path | None]:
    for item in install.files:
        path = Path(item.path)
        if item.component == "reshade" and path.name.casefold() in PROXY_FILENAMES:
            return path.name.casefold(), path.parent
    return "dxgi.dll", None


def artifact_update_state(
    stored_url: str | None, stored_release: str | None,
    current_url: str, current_release: str,
) -> str:
    """Return baseline, update, or current without guessing for legacy records."""
    if stored_url is None or stored_release is None:
        return "baseline"
    if stored_url != current_url or stored_release != current_release:
        return "update"
    return "current"


def resolve_renodx(
    manifest: GameManifest, game: Game, mods: list[RenoDxMod],
) -> RenoDxMod | None:
    mod, _confidence, curated = match_manifest_renodx(manifest, game, mods)
    if not curated:
        mod, _confidence = match_mod(game.name, mods)
    if mod:
        return mod
    if game.engine == "Unreal Engine 4/5":
        return generic_ue_extended()
    if game.engine in {"Unity", "Source Engine 1"} and game.executable:
        try:
            architecture = pe_architecture(game.executable)
        except InstallError:
            architecture = 64
        return (generic_unity if game.engine == "Unity" else generic_source)(architecture)
    return None


def resolve_luma(
    manifest: GameManifest, game: Game, mods: list[LumaMod],
) -> LumaMod | None:
    mod, _confidence, curated = match_manifest_luma(manifest, game, mods)
    if not curated:
        mod, _confidence = match_luma(game.name, mods)
    return mod
