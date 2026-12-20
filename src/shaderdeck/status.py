"""What each component row should show, computed without GTK.

The UI asks these functions for a :class:`ComponentView` and renders it, so the
state rules (install vs. update vs. repair, launcher states, and so on) live in
one place and are covered by unit tests.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .installer import is_newer_version
from .launchers.base import LaunchStatus, override_stems, wine_overrides
from .models import Game, GameInstall, InstallHealth, LumaMod, RenoDxMod
from .reshade_channels import NightlyBuild

# Badge tones map to CSS classes in the UI.
SUCCESS, ACCENT, WARNING, ERROR, NEUTRAL = "success", "accent", "warning", "error", "neutral"


@dataclass(frozen=True, slots=True)
class ComponentView:
    badge: str
    tone: str
    subtitle: str
    action: str | None = None
    action_enabled: bool = False
    suggested: bool = True
    removable: bool = False


def quality_label(status: str) -> str:
    return {"working": "Working", "in-progress": "In progress"}.get(status, "Unverified")


def _needs_repair(health: InstallHealth | None, component: str) -> bool:
    return bool(health and health.needs_repair(component))


def reshade_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    channel: str, latest_stable: str | None, latest_nightly: NightlyBuild | None,
    target_label: str, new_target: str | None = None,
) -> ComponentView:
    """new_target names a different graphics API target chosen for an installed ReShade."""
    ready = game.is_ready
    if not install or not install.reshade_version:
        action = "Install Nightly" if channel == "nightly" else "Install"
        return ComponentView(
            "Not installed", NEUTRAL, f"Full add-on build · {target_label}",
            action, ready,
        )
    installed_channel = "Nightly" if install.reshade_channel == "nightly" else "Stable"
    subtitle = f"{install.reshade_version} · {installed_channel} · {target_label}"
    if _needs_repair(health, "reshade"):
        return ComponentView("Repair needed", ERROR, subtitle, "Repair", ready, removable=True)
    if new_target:
        return ComponentView(
            f"Change to {new_target}", ACCENT, subtitle, "Reinstall", ready, removable=True,
        )
    if install.reshade_channel != channel:
        return ComponentView(
            f"Switch to {channel.title()}", ACCENT, subtitle, "Switch channel", ready, removable=True,
        )
    if channel == "nightly" and latest_nightly and install.reshade_release != latest_nightly.release:
        return ComponentView(
            f"{latest_nightly.label} available", ACCENT, subtitle, "Update", ready, removable=True,
        )
    if channel == "stable" and latest_stable and is_newer_version(latest_stable, install.reshade_version):
        return ComponentView(f"{latest_stable} available", ACCENT, subtitle, "Update", ready, removable=True)
    return ComponentView("Installed", SUCCESS, subtitle, None, False, removable=True)


@dataclass(frozen=True, slots=True)
class ModMatch:
    mod: RenoDxMod | LumaMod | None
    confidence: float = 0.0
    curated: bool = False
    generic: bool = False


def artifact_update_available(
    install: GameInstall, component: str, url: str | None, latest_release: str | None,
) -> bool:
    if not url:
        return False
    stored_url = getattr(install, f"{component}_url")
    stored_release = getattr(install, f"{component}_release")
    if stored_url and stored_url != url:
        return True
    return bool(stored_release and latest_release and stored_release != latest_release)


GENERIC_DESCRIPTIONS = {
    "Unreal Engine 4/5": "No game-specific mod. The generic UE Extended add-on works with most Unreal games; ShaderDeck configures its settings automatically.",
    "Unity": "No game-specific mod. The generic Unity HDR add-on matches this game's architecture.",
    "Source Engine 1": "No game-specific mod. The Source 1 fallback uses DirectX 9 and adds -insecure, which disables VAC. Set High Dynamic Range to Full in-game and stay off protected servers.",
}


def renodx_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    match: ModMatch, latest_release: str | None, catalog_loaded: bool, direct_nexus: bool = False,
) -> ComponentView:
    """direct_nexus: a Premium Nexus key lets a Nexus-only add-on download without the browser."""
    mod = match.mod
    has_install = bool(install and install.renodx_name)
    if not mod:
        if has_install:
            return ComponentView(
                "Installed", SUCCESS,
                f"{install.renodx_name} · no longer listed in the catalog",  # type: ignore[union-attr]
                None, False, removable=True,
            )
        if not catalog_loaded:
            return ComponentView("Loading", NEUTRAL, "Checking the RenoDX catalog…")
        return ComponentView("No match", NEUTRAL, "No RenoDX mod for this game yet.")
    manual = not mod.url and bool(mod.source_url)
    if match.generic:
        subtitle = GENERIC_DESCRIPTIONS.get(game.engine or "", "Generic engine add-on available.")
    else:
        marker = " · Curated" if match.curated else ""
        subtitle = f"{mod.name} · {quality_label(mod.status)} · {match.confidence:.0%} match{marker}"
    can_install = bool(game.is_ready and (mod.url or mod.source_url))
    if has_install:
        assert install is not None
        nits = f" · {install.peak_nits} nits" if install.peak_nits is not None else ""
        installed_subtitle = f"{install.renodx_name}{nits}"
        if _needs_repair(health, "renodx"):
            return ComponentView("Repair needed", ERROR, installed_subtitle, "Repair", can_install, removable=True)
        if artifact_update_available(install, "renodx", mod.url, latest_release):
            return ComponentView("New release", ACCENT, installed_subtitle, "Update", can_install, removable=True)
        return ComponentView("Installed", SUCCESS, installed_subtitle, None, False, removable=True)
    needs_reshade = not bool(install and install.reshade_version)
    if manual and direct_nexus:
        return ComponentView("Nexus Mods", ACCENT, subtitle,
                             "Install with ReShade" if needs_reshade else "Install", can_install)
    if manual:
        return ComponentView("Manual download", WARNING, subtitle, "Get add-on…", can_install)
    badge = "Engine add-on" if match.generic else "Available"
    action = "Install with ReShade" if needs_reshade else "Install"
    return ComponentView(badge, ACCENT, subtitle, action, can_install)


def luma_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    match: ModMatch, latest_release: str | None, catalog_loaded: bool,
) -> ComponentView:
    mod = match.mod
    has_install = bool(install and install.luma_name)
    if not mod:
        if has_install:
            return ComponentView("Installed", SUCCESS, f"{install.luma_name}", None, False, removable=True)  # type: ignore[union-attr]
        if not catalog_loaded:
            return ComponentView("Loading", NEUTRAL, "Checking the Luma catalog…")
        return ComponentView("No match", NEUTRAL, "No Luma mod for this game yet.")
    author = f" by {mod.author}" if getattr(mod, "author", "") else ""
    marker = " · Curated" if match.curated else ""
    subtitle = f"{mod.name}{author} · {quality_label(mod.status)}{marker}"
    can_install = bool(game.is_ready and mod.url)
    if has_install:
        assert install is not None
        if _needs_repair(health, "luma"):
            return ComponentView("Repair needed", ERROR, subtitle, "Repair", can_install, removable=True)
        if artifact_update_available(install, "luma", mod.url, latest_release):
            return ComponentView("New release", ACCENT, subtitle, "Update", can_install, removable=True)
        return ComponentView("Installed", SUCCESS, subtitle, None, False, removable=True)
    if not mod.url:
        return ComponentView("Source only", WARNING, subtitle + " · Download from its release page", None, False)
    return ComponentView("Available", ACCENT, subtitle, "Install", can_install)


HDR_VARIABLES = "PROTON_ENABLE_WAYLAND=1 PROTON_ENABLE_HDR=1"


def dll_list(proxy: str) -> str:
    """ "dxgi.dll", "dxgi.dll and dinput8.dll", "dxgi.dll, winmm.dll and dinput8.dll"."""
    names = [f"{stem}.dll" for stem in override_stems(proxy)]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def launch_view(
    game: Game, status: LaunchStatus, launcher: str,
    desired_proxy: str, desired_arguments: tuple[str, ...], hdr: bool,
    env: dict[str, str] | None = None,
) -> ComponentView:
    """env: extra variables the switches ask for (upscalers.env_for)."""
    from .upscalers import describe

    env = env or {}
    if game.native_linux and not game.executable:
        return ComponentView(
            "Native Linux", NEUTRAL, "This build runs without Proton, so there are no launch options to set.",
        )
    state = status.state
    dlls = dll_list(desired_proxy)
    if state == "unsupported":
        return ComponentView(
            "Manual", NEUTRAL,
            f"ShaderDeck can't change how this game starts. So it loads {dlls} from its folder, "
            f"set this environment variable wherever you launch it:\nWINEDLLOVERRIDES=\"{wine_overrides(desired_proxy)}\"",
        )
    if state == "unavailable":
        return ComponentView(
            "Unavailable", WARNING,
            status.detail or f"ShaderDeck could not find this game in {launcher}'s configuration. Start {launcher} once, then refresh.",
        )
    if state == "changed":
        return ComponentView(
            "Changed elsewhere", WARNING,
            f"The options were edited in {launcher} after ShaderDeck set them, so ShaderDeck leaves them alone. Undo that edit in {launcher} to manage them here again.",
            removable=False,
        )
    if state == "reverted":
        return ComponentView(
            "Reverted", WARNING,
            f"{launcher} restored its previous settings" + (
                ", which happens when Steam is open during a change." if launcher == "Steam" else "."
            ),
            "Re-apply", True, removable=True,
        )
    extra = " Also adds -insecure, which Source add-ons need. It turns off VAC, so stay off online servers." if desired_arguments else ""
    if game.store.casefold() == "bottles" and game.bottle:
        # Bottles keeps overrides and variables per bottle, not per program.
        extra += f" Bottles applies these to every program in the “{game.bottle}” bottle."
    hdr_text = "HDR output on" if hdr else "HDR output off"
    if env:
        hdr_text += f" · {describe(env)}"
    if state == "configured":
        record = status.record
        if record and record.proxy != desired_proxy:
            reason = f"Mods were added or removed. Update so the game loads {dlls}."
        elif record and getattr(record, "hdr", True) != hdr:
            reason = f"Update to turn HDR output {'on' if hdr else 'off'}."
        elif record and dict(getattr(record, "env", None) or {}) != env:
            before = dict(getattr(record, "env", None) or {})
            added = describe({key: value for key, value in env.items() if before.get(key) != value})
            removed = describe({key: value for key, value in before.items() if key not in env})
            reason = "Update to " + " and ".join(
                part for part in (f"turn on the {added}" if added else "", f"turn off the {removed}" if removed else "") if part
            ) + "."
        elif record and tuple(record.arguments) != desired_arguments:
            reason = "Update to " + ("add -insecure for the Source add-on." if desired_arguments else "remove -insecure.")
        elif record and getattr(record, "version", 2) < 2:
            reason = "Set by an older ShaderDeck. Update to the current format."
        else:
            reason = ""
        if reason:
            return ComponentView("Update needed", ACCENT, reason, "Update", True, removable=True)
        return ComponentView(
            "Configured", SUCCESS, f"The game loads {dlls} from its folder · {hdr_text}.{extra}",
            None, False, removable=True,
        )
    return ComponentView(
        "Not configured", ACCENT if game.is_ready else NEUTRAL,
        f"Makes the game load {dlls} from its folder instead of Proton's own copy"
        f"{', and turns on HDR output' if hdr else ''}{f' and the {describe(env)}' if env else ''}."
        f" Your other {launcher} options stay.{extra}",
        "Configure", game.is_ready,
    )


def health_view(health: InstallHealth | None, checking: bool = False) -> ComponentView:
    if checking or health is None:
        return ComponentView("Checking", NEUTRAL, "Verifying managed files…")
    if not health.managed_files:
        return ComponentView("Nothing installed", NEUTRAL, "ShaderDeck has not installed anything for this game.")
    if health.healthy:
        noun = "file" if health.managed_files == 1 else "files"
        return ComponentView("Healthy", SUCCESS, f"All {health.managed_files} managed {noun} match their checksums.")
    details = ", ".join(f"{issue.path.name} ({issue.reason})" for issue in health.issues[:3])
    if len(health.issues) > 3:
        details += f" and {len(health.issues) - 3} more"
    count = len(health.issues)
    return ComponentView(f"{count} issue{'s' if count != 1 else ''}", ERROR, details, "Repair", True)


def next_repair_component(health: InstallHealth) -> str | None:
    affected = {issue.component for issue in health.issues}
    for component in ("reshade", "renodx", "luma"):
        if component in affected:
            return component
    return next((component for component in sorted(affected) if component.startswith(("shaders:", "addon:"))), None)


def match_renodx(manifest, game: Game, mods: list[RenoDxMod], rules=None) -> ModMatch:
    """Curated manifest, then RHI rules, then catalog name matching, then engine add-ons."""
    from .updates import resolve_renodx_match

    mod, confidence, curated, generic = resolve_renodx_match(manifest, game, mods, rules)
    return ModMatch(mod, confidence, curated, generic) if mod else ModMatch(None)


def match_luma_mod(manifest, game: Game, mods: list[LumaMod]) -> ModMatch:
    from .catalog import match_luma
    from .manifest import match_manifest_luma

    mod, confidence, curated = match_manifest_luma(manifest, game, mods)
    if not mods and not mod:
        return ModMatch(None)
    if not curated:
        mod, confidence = match_luma(game.name, mods)
    return ModMatch(mod, confidence, curated)


def is_source_fallback(mod: RenoDxMod | None) -> bool:
    return bool(mod and "renodx-sourceengine.addon" in (mod.url or "").casefold())


# -- RHI rules: warnings and notes ---------------------------------------------------------------
_RULE_COMPONENTS = ("reshade", "renodx", "luma")


def clean_rule_text(text: str) -> str:
    """RHI prefixes some texts with warning emoji; the UI shows its own icons."""
    return text.lstrip("\u26a0\ufe0f\u200b \t").strip().replace("Github", "GitHub")


def install_blocked_reason(rules) -> str | None:
    """Why nothing ShaderDeck installs can work in this game (all of it rides on add-on ReShade)."""
    if rules and rules.reshade_no_addons:
        return clean_rule_text(rules.warnings.get("reshade", "")) or (
            "This game needs the ReShade build without add-on support, which ShaderDeck doesn't install."
        )
    return None


def install_warnings(rules, component: str, reshade_installed: bool) -> list[str]:
    """RHI's install warnings that apply to installing `component` now (ReShade comes along if missing)."""
    if not rules:
        return []
    components = [component]
    if component != "reshade" and not reshade_installed:
        components.insert(0, "reshade")
    return [clean_rule_text(rules.warnings[name]) for name in components if rules.warnings.get(name)]


def callout_text(warning: str | None, rules, has_renodx: bool, has_luma: bool) -> str | None:
    """The page's top callout: curated warning, then RHI's warnings for the mods on offer."""
    parts = [warning] if warning else []
    if rules:
        offered = {"reshade": True, "renodx": has_renodx, "luma": has_luma}
        parts += [clean_rule_text(rules.warnings[name]) for name in _RULE_COMPONENTS
                  if offered[name] and rules.warnings.get(name)]
    return "\n\n".join(part for part in parts if part) or None


def quick_setup_offers_renodx(rules, match: ModMatch) -> bool:
    """One-step setup skips RenoDX when RHI warns against it (native HDR, outdated build…)."""
    return bool(match.mod and match.mod.url and not (rules and rules.warnings.get("renodx")))


def rule_notes(rules, component: str) -> list[tuple[str, str | None, str | None]]:
    """(text, url, link label) for a component's Notes row."""
    if not rules:
        return []
    notes = []
    for note in rules.notes_for(component):
        text = clean_rule_text(note.text)
        if text or note.url:
            notes.append((text, note.url, note.label))
    return notes


# -- Frame limiters ---------------------------------------------------------------------------
LIMITER_INTRO = "Caps the frame rate with ReLimiter or Display Commander"
LIMITER_NOTE = ("Pick one: installing the other replaces it. Neither has been tested under Proton yet. "
                "MangoHud and gamescope can also cap the frame rate, without ReShade.")


def limiter_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    current_url: str | None, latest_release: str | None,
) -> ComponentView:
    """The Frame limiter row's header. current_url: where the installed limiter updates from now."""
    if install and install.limiter_id:
        name = install.limiter_name or install.limiter_id
        if _needs_repair(health, "limiter"):
            return ComponentView("Repair needed", ERROR, name, "Repair", game.is_ready, removable=True)
        if artifact_update_available(install, "limiter", current_url, latest_release):
            return ComponentView("New release", ACCENT, name, "Update", game.is_ready, removable=True)
        return ComponentView("Installed", SUCCESS, name, None, False, removable=True)
    return ComponentView("Optional", NEUTRAL, LIMITER_INTRO)


def limiter_choice_action(install: GameInstall | None, limiter_id: str, game_ready: bool) -> tuple[str, bool]:
    """(button label, enabled) for one limiter's row inside the section."""
    installed = install.limiter_id if install else None
    if installed == limiter_id:
        return "Installed", False
    needs_reshade = not bool(install and install.reshade_version)
    if installed:
        return "Switch", game_ready
    return ("Install with ReShade" if needs_reshade else "Install"), game_ready


# -- Neural rendering ---------------------------------------------------------------------------
NEURAL_INTRO = "Experimental DLSS 5 on top of the game's own DLSS. DirectX 12 games, RTX 40 and 50 series cards."


def neural_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    blockers: list[str], model_ready: bool, latest_release: str | None, new_model: bool = False,
) -> ComponentView:
    """The Neural rendering row's header. model_ready: a model file is chosen, or one is in the game.
    new_model: installed, and the user chose another model file to put in its place."""
    from .neural import RELEASE_URL, model_text

    if install and install.neural_name:
        model = {"tested": "tested model", "other": "untested model build", "game": "game's own model"}
        subtitle = f"{install.neural_name} · {model.get(install.neural_model or '', 'model')}"
        if _needs_repair(health, "neural"):
            return ComponentView("Repair needed", ERROR, subtitle, "Repair", game.is_ready, removable=True)
        if artifact_update_available(install, "neural", RELEASE_URL, latest_release):
            return ComponentView("New release", ACCENT, subtitle, "Update", game.is_ready, removable=True)
        if new_model:
            return ComponentView("Installed", SUCCESS, subtitle, "Use New Model", game.is_ready, removable=True)
        return ComponentView("Installed", SUCCESS, subtitle, None, False, removable=True)
    if blockers:
        return ComponentView("Not available", NEUTRAL, f"{NEURAL_INTRO}\n{blockers[0]}")
    if not model_ready:
        return ComponentView("Experimental", WARNING, f"{NEURAL_INTRO}\nChoose NVIDIA's model file below first.",
                             "Install", False)
    return ComponentView("Experimental", WARNING, NEURAL_INTRO, "Install", game.is_ready)


# -- REFramework ------------------------------------------------------------------------------
def reframework_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None, latest_release: str | None,
) -> ComponentView:
    """REFramework's row: offered on RE Engine games, and on any game where it is installed."""
    from .reframework import URL

    if install and install.reframework_name:
        name = install.reframework_name
        if _needs_repair(health, "reframework"):
            return ComponentView("Repair needed", ERROR, name, "Repair", game.is_ready, removable=True)
        if artifact_update_available(install, "reframework", URL, latest_release):
            return ComponentView("New build", ACCENT, name, "Update", game.is_ready, removable=True)
        return ComponentView("Installed", SUCCESS, f"{name} · dinput8.dll", None, False, removable=True)
    reshade_installed = bool(install and install.reshade_version)
    subtitle = ("RE Engine games need it before ReShade. Installing ReShade or a mod adds it automatically."
                if not reshade_installed else "RE Engine games need it alongside ReShade.")
    return ComponentView("Recommended", ACCENT, subtitle, "Install", game.is_ready)


def needs_reframework_first(game: Game, install: GameInstall | None, component: str) -> bool:
    """RHI installs REFramework before ReShade in RE Engine games; so does ShaderDeck."""
    if game.engine != "RE Engine" or (install and install.reframework_name):
        return False
    reshade_installed = bool(install and install.reshade_version)
    return component in ("reshade", "renodx", "luma") or component.startswith("limiter:") \
        if not reshade_installed else False


# -- Ultimate ASI Loader ----------------------------------------------------------------------
def asi_plugins_text(count: int) -> str:
    if count == 0:
        return "No plugins yet. Put .asi files in the game folder or its scripts folder."
    return f"{count} plugin{'s' if count != 1 else ''} in the game folder and its scripts, plugins and update folders"


def asi_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None,
    latest_release: str | None, plugins: int,
) -> ComponentView:
    from .asi_loader import SUMMARY

    if install and install.asi_dll:
        name = install.asi_name or "Ultimate ASI Loader"
        if _needs_repair(health, "asi"):
            return ComponentView("Repair needed", ERROR, name, "Repair", game.is_ready, removable=True)
        detail = f"{name} · {install.asi_dll} · {plugins} plugin{'s' if plugins != 1 else ''}"
        if artifact_update_available(install, "asi", install.asi_url, latest_release):
            return ComponentView("New release", ACCENT, detail, "Update", game.is_ready, removable=True)
        return ComponentView("Installed", SUCCESS, detail, None, False, removable=True)
    return ComponentView("Optional", NEUTRAL, SUMMARY, "Install", game.is_ready)


def asi_name_action(install: GameInstall | None, selected: str | None) -> str | None:
    """"Rename" when the loader is installed under another name than the one picked."""
    if not install or not install.asi_dll or not selected:
        return None
    return None if selected.casefold() == install.asi_dll.casefold() else "Rename"


# -- OptiScaler -------------------------------------------------------------------------------
def optiscaler_view(
    game: Game, install: GameInstall | None, health: InstallHealth | None, latest_release: str | None,
    nightly: bool = False,
) -> ComponentView:
    """nightly: the "Build" picker shows Nightly."""
    from .optiscaler import NIGHTLY_URL, SUMMARY

    if install and install.optiscaler_dll:
        name = install.optiscaler_name or "OptiScaler"
        if _needs_repair(health, "optiscaler"):
            return ComponentView("Repair needed", ERROR, name, "Repair", game.is_ready, removable=True)
        detail = f"{name} · {install.optiscaler_dll}"
        if install.optiscaler_reshade and install.reshade_version:
            detail += " · loads ReShade"
        if (install.optiscaler_url == NIGHTLY_URL) != nightly:
            return ComponentView(f"Switch to {'Nightly' if nightly else 'Stable'}", ACCENT, detail,
                                 "Switch build", game.is_ready, removable=True)
        if artifact_update_available(install, "optiscaler", install.optiscaler_url, latest_release):
            return ComponentView("New release", ACCENT, detail, "Update", game.is_ready, removable=True)
        return ComponentView("Installed", SUCCESS, detail, None, False, removable=True)
    return ComponentView("Optional", NEUTRAL, SUMMARY, "Install Nightly" if nightly else "Install", game.is_ready)


def optiscaler_name_note(note: str) -> str:
    """Subtitle for the "Install as" row, from optiscaler.name_choices' note."""
    return {
        "recommended": "Recommended for this game",
        "installed": "Installed under this name",
        "reshade": "ReShade uses this name: it moves to ReShade64.dll and loads through OptiScaler",
        "asi": "Loaded by the ASI Loader, so OptiScaler takes no DLL name",
    }.get(note, "If OptiScaler doesn't load, try another name")


def blocked_view(view: ComponentView, offers_install: bool = False) -> ComponentView:
    """A component in a game where RHI blocks installs (noAddonReShadeGames: anti-cheat).

    Not installed: a neutral "Blocked" badge and no button (the page's callout says why).
    Installed: unchanged except that installs, updates and repairs are switched off; removal stays.
    offers_install: the row's installs live in its sub-rows (frame limiter), not its header button."""
    if view.removable:
        return replace(view, action_enabled=False)
    if not view.action and not offers_install:
        return view  # "No match" and the like: nothing is being withheld
    return replace(view, badge="Blocked", tone=NEUTRAL, action=None, action_enabled=False)


# -- Install confirmations --------------------------------------------------------------------
ANTI_CHEAT = "Mods can trigger anti-cheat. Don't use them in protected online games."
VAC_RISK = ("Mods can get your Steam account banned from its VAC-secured servers, so while they're "
            "installed, play offline or on servers without VAC.")
VAC_WARNING = f"This game uses Valve Anti-Cheat. {VAC_RISK}"
VAC_NOTICE = "Uses Valve Anti-Cheat. With mods, play offline or on servers without VAC."


@dataclass(frozen=True, slots=True)
class Confirmation:
    heading: str
    body: str
    action: str
    destructive: bool = False


def install_confirmation(
    first_mod: bool, warnings: list[str], cautions: list[str], details: list[str], vac: bool = False,
) -> Confirmation | None:
    """Whether an install needs a dialog, and which one; None installs right away.

    warnings: RHI advises against it (always asked, destructive button).
    cautions: changes with real risk, such as -insecure disabling VAC or the experimental Vulkan setup.
    details: what will happen, shown only when a dialog appears for another reason.
    first_mod: nothing from ShaderDeck is in this game yet, so the anti-cheat reminder is due once.
    vac: Steam says the game uses Valve Anti-Cheat; every install asks, as RHI does."""
    if warnings:
        return Confirmation("Not recommended for this game",
                            "\n\n".join([*warnings, " ".join([VAC_WARNING if vac else ANTI_CHEAT, *cautions, *details])]),
                            "Install Anyway", destructive=True)
    if vac:
        return Confirmation("This game uses Valve Anti-Cheat", " ".join([VAC_RISK, *cautions, *details]),
                            "Install Anyway", destructive=True)
    if cautions or first_mod:
        heading = "Install mods for a single-player game?" if first_mod else "Before you install"
        return Confirmation(heading, " ".join([*([ANTI_CHEAT] if first_mod else []), *cautions, *details]), "Install")
    return None


# -- Cover placeholders -----------------------------------------------------------------------
COVER_COLORS = 9  # .cover-color-0 … 8 in the stylesheet (GNOME palette)
_SKIPPED_WORDS = {"the", "a", "an"}


def cover_initials(name: str) -> str:
    """Up to two letters for a game without artwork, like an avatar: "HELLDIVERS™ 2" → "H2"."""
    words = ["".join(ch for ch in word if ch.isalnum()) for word in name.replace("-", " ").replace(":", " ").split()]
    words = [word for word in words if word]
    meaningful = [word for word in words if word.casefold() not in _SKIPPED_WORDS] or words
    return "".join(word[0] for word in meaningful[:2]).upper() or "?"


def cover_color(name: str) -> int:
    """A stable colour slot per game (not Python's hash(), which changes between runs)."""
    import zlib

    return zlib.crc32(name.casefold().encode()) % COVER_COLORS


def hidden_names_note(hidden: list[tuple[str, str]]) -> str:
    """Why a DLL name picker leaves names out: "Not listed: dinput8.dll (used by REFramework)"."""
    groups: dict[str, list[str]] = {}
    for name, why in hidden:
        groups.setdefault(why, []).append(name)
    parts = []
    for why, names in groups.items():
        listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        parts.append(f"{listed} ({why})")
    return "Not listed: " + "; ".join(parts) if parts else ""


# -- Conflicts and removals ------------------------------------------------------------------
def _names(names: list[str], limit: int = 4) -> str:
    """ "a", "a and b", "a, b, c, d and 3 more" """
    if len(names) > limit:
        names = names[:limit] + [f"{len(names) - limit} more"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def conflict_text(conflicts: list[tuple[str, bool]], what: str = "the mod") -> tuple[str, str]:
    """(heading, body) for files an install would replace. conflicts: (file name, edited since installed)."""
    edited = [name for name, was_edited in conflicts if was_edited]
    foreign = [name for name, was_edited in conflicts if not was_edited]
    if len(conflicts) == 1:
        name = conflicts[0][0]
        heading = f"{name} was changed" if edited else f"{name} already exists"
    else:
        heading = f"{len(conflicts)} files would be replaced"
    parts = []
    if foreign:
        verb = "this file" if len(conflicts) == 1 else _names(foreign)
        parts.append(f"ShaderDeck didn't create {verb}.")
    if edited:
        subject = "It" if len(conflicts) == 1 else _names(edited)
        parts.append(f"{subject} changed after ShaderDeck installed {'it' if len(edited) == 1 else 'them'}.")
    backup = "a backup" if len(conflicts) == 1 else "a backup of each"
    parts.append(f"Continuing keeps {backup} and puts {'it' if len(conflicts) == 1 else 'them'} back "
                 f"when you remove {what}.")
    return heading, " ".join(parts)


def leftovers_text(names: list[str]) -> str:
    """For a removal dialog: managed files that changed since installing stay behind."""
    if not names:
        return ""
    if len(names) == 1:
        return f" {names[0]} changed after it was installed, so it stays in the game folder."
    return f" {_names(names)} changed after they were installed, so they stay in the game folder."


def update_detail(component: str, available: str, install: GameInstall | None) -> str:
    """What an update changes, for the Update All list: "6.4.0 → 6.5.1", "ReLimiter v4.1.16 → v4.1.17"…"""
    from .history import readable_version

    if not install:
        return "New release"
    if component == "reshade":
        if install.reshade_channel == "nightly":
            return "Newer Nightly build"
        return f"{install.reshade_version} → {available}" if install.reshade_version else available
    if component.startswith("shaders:"):
        current = install.shader_packs.get(component.removeprefix("shaders:"), "")
        return f"Newer revision ({current[:7]} → {available[:7]})" if current else "Newer revision"
    new = readable_version(available)
    if component.startswith("addon:"):
        return f"New release ({new})" if new else "New release"
    name = getattr(install, f"{component}_name", None)
    if new and name:
        return f"{name} → {new}"
    if name:
        return f"New release of {name}"
    return f"New release ({new})" if new else "New release"


def rollback_text(labels: tuple[str, ...] | list[str], when: float, now: float | None = None) -> str:
    """Subtitle of the Undo row: what comes back, and from when."""
    from .history import relative_time

    names = list(dict.fromkeys(labels))
    joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return (f"Puts {joined} back as {'it was' if len(names) == 1 else 'they were'} before the update "
            f"({relative_time(when, now)})")
