from __future__ import annotations

from pathlib import Path

from . import asi_loader
from .catalog import generic_source, generic_ue_extended, generic_unity, match_luma, match_mod
from .installer import UE_EXTENDED_FILENAME, InstallError, pe_architecture
from .manifest import GameManifest, match_manifest_luma, match_manifest_renodx
from .models import Game, GameInstall, LumaMod, RenoDxMod
from .rules import EMPTY as EMPTY_RULES, GameRules


PROXY_FILENAMES = {"dxgi.dll", "d3d11.dll", "d3d10.dll", "d3d9.dll", "opengl32.dll", "vulkan-1.dll",
                   asi_loader.RESHADE_ASI}


def installed_proxy(install: GameInstall) -> str:
    return installed_reshade_target(install)[0]


def installed_reshade_target(install: GameInstall) -> tuple[str, Path | None]:
    for item in install.files:
        path = Path(item.path)
        if item.component == "reshade" and path.name.casefold() in PROXY_FILENAMES:
            return path.name.casefold(), path.parent
        if item.component == "reshade" and path.name.casefold() == "reshade64.dll":
            # Loaded by OptiScaler: the game still needs OptiScaler's name overridden, and a reinstall
            # under that name is redirected back to ReShade64.dll.
            return (install.optiscaler_reshade or install.optiscaler_dll or "dxgi.dll").casefold(), path.parent
    return "dxgi.dll", None


# Windows DLL names Wine also ships as builtins. A mod file with one of these names beside the
# game only loads if Wine prefers it ("n,b"), so each needs a WINEDLLOVERRIDES entry.

SYSTEM_DLL_NAMES = (PROXY_FILENAMES - {asi_loader.RESHADE_ASI}) | {
    "d3d12.dll", "dinput8.dll", "winmm.dll", "version.dll", "dbghelp.dll", "winhttp.dll",
    "dsound.dll", "xinput1_3.dll", "xinput1_4.dll", "bink2w64.dll",
} | asi_loader.ALL_NAMES


def launch_dlls(install: GameInstall | None, base_proxy: str) -> str:
    """Every DLL the launcher must override, ReShade's first: "dxgi.dll,dinput8.dll".

    ReShade loaded as an .asi plugin needs no override itself: the ASI Loader's DLL does."""
    names = [base_proxy.casefold()] if base_proxy.casefold() in SYSTEM_DLL_NAMES else []
    for item in install.files if install else ():
        name = Path(item.path).name.casefold()
        if name in SYSTEM_DLL_NAMES and name not in names:
            names.append(name)
    return ",".join(names)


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


def _architecture(game: Game) -> int:
    if not game.executable:
        return 64
    try:
        return pe_architecture(game.executable)
    except InstallError:
        return 64


def resolve_renodx_match(
    manifest: GameManifest, game: Game, mods: list[RenoDxMod], rules: GameRules | None = None,
) -> tuple[RenoDxMod | None, float, bool, bool]:
    """Pick the RenoDX add-on for a game: (mod, confidence, curated, generic).

    Order: ShaderDeck's curated manifest, then RHI's per-game rules (external-only
    mods, forced add-on URLs, UE-Extended games), then the catalog (the RenoDX
    wiki merged with RHI's database), then a generic engine add-on.
    """
    rules = rules or EMPTY_RULES
    mod, confidence, curated = match_manifest_renodx(manifest, game, mods)
    if curated and mod:
        return mod, confidence, True, False
    if not mods and not mod and not rules.renodx and not rules.addon_url and not rules.external:
        # Without the catalog a generic add-on could hide a game-specific mod.
        return None, 0.0, False, False
    architecture = _architecture(game)
    if rules.external:
        return RenoDxMod(
            name=game.name, url=None, status="working",
            maintainer=rules.renodx.author if rules.renodx else "", source_url=rules.external.url,
        ), 1.0, True, False
    if rules.addon_url:
        if rules.addon_url.casefold().endswith(UE_EXTENDED_FILENAME):
            return generic_ue_extended(), 1.0, True, True
        name = rules.renodx.name if rules.renodx else game.name
        return RenoDxMod(name=name, url=rules.addon_url, status="working",
                         maintainer=rules.renodx.author if rules.renodx else ""), 1.0, True, False
    if rules.ue_extended:
        return generic_ue_extended(), 1.0, True, True
    mod, confidence = match_mod(game.name, mods)
    if rules.renodx and (not mod or confidence < 1.0 or (architecture == 32 and rules.renodx.url32)):
        candidate = rules.renodx.mod(architecture)
        if candidate.url or candidate.source_url:
            return candidate, 1.0, False, False
    if mod:
        return mod, confidence, False, False
    if game.engine == "Unreal Engine 4/5" or rules.unreal:
        return generic_ue_extended(), 1.0, False, True
    if game.engine in {"Unity", "Source Engine 1"} and game.executable:
        factory = generic_unity if game.engine == "Unity" else generic_source
        return factory(architecture), 1.0, False, True
    return None, confidence, False, False


def resolve_renodx(
    manifest: GameManifest, game: Game, mods: list[RenoDxMod], rules: GameRules | None = None,
) -> RenoDxMod | None:
    return resolve_renodx_match(manifest, game, mods, rules)[0]


def resolve_luma(
    manifest: GameManifest, game: Game, mods: list[LumaMod],
) -> LumaMod | None:
    mod, _confidence, curated = match_manifest_luma(manifest, game, mods)
    if not curated:
        mod, _confidence = match_luma(game.name, mods)
    return mod
