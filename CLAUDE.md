# ShaderDeck: notes for Claude

ShaderDeck is a Linux (GTK 4 / libadwaita, Python) equivalent of the Windows tool RHI: it installs ReShade
(full add-on build), RenoDX, Luma and shader packs into Windows games running under Proton/Wine, plus the
launcher options they need. Primary user setup: Bazzite, native Steam, Heroic Flatpak, Lutris.
**UX quality is the owner's top priority**: polish what exists before adding more.

## Working on it

- Run from source: `./run.sh`. Tests (stdlib unittest, PyYAML for Lutris tests):
  `PYTHONPATH=src python3 -m unittest discover -s tests`
- Flatpak (GNOME 50 runtime; SDK and org.flatpak.Builder installed in the user scope):
  `flatpak run org.flatpak.Builder --user --install --force-clean --disable-rofiles-fuse build-dir packaging/io.github.shaderdeck.ShaderDeck.json`
  then `flatpak run io.github.shaderdeck.ShaderDeck`.
- Work happens on branch `ux-overhaul` (not pushed). Commit or push only when the owner asks.
- Never write to the owner's real game folders, prefixes or launcher configs while testing: use a temporary
  `XDG_DATA_HOME`/`XDG_CACHE_HOME` and a synthetic game (fake PE `.exe` under a temp dir).
- Only use libadwaita widgets up to 1.8 (the Flatpak runtime); the host has 1.10.
- Row text that can contain `&` must not be parsed as markup: create rows with `use_markup=False`, then
  call `set_title`/`set_subtitle` (constructor properties are applied before `use_markup`).
- Unauthenticated GitHub API is limited to 60 requests an hour; heavy testing exhausts it and silently
  hides update badges. Prefer `raw.githubusercontent.com` / codeload, which are not rate-limited.

## Layout

- `discovery.py`: Steam/Heroic/Lutris providers, one `os.walk` per game (`scan_directory`), parallel.
  Paths go through `.resolve()` because `/home` is a symlink to `/var/home` and install records use the
  resolved form.
- `installer.py`: installs, checksums, replaced-file backups, removal, UE-Extended settings
  (`UE_RESHade_SETTINGS`, `UE_ENGINE_SETTINGS`), peak nits.
- `vulkan.py`: Windows Vulkan support: LunarG Khronos `vulkan-1.dll` beside the exe, `ReShade64.json`,
  and an HKLM ImplicitLayers value written into the prefix's `system.reg` as text (Wine is never run).
- `shaders.py`: 14 curated packs installed to `reshade-shaders/{Shaders,Textures}/<pack>/`.
- `launchers/`: Steam (`localconfig.vdf`), Heroic (`GamesConfig/<app>.json`, key is the misspelled
  `enviromentOptions`), Lutris (`games/<configpath>.yml`). All add the DLL override plus
  `PROTON_ENABLE_WAYLAND=1` and `PROTON_ENABLE_HDR=1` (owner requirement), and restore originals exactly.
- `status.py`: pure (GTK-free, unit-tested) logic for every row's badge, tone, subtitle and action.
- `ui/`: window, library sidebar, game page, `sections/` (one per group), mod browser.
- `host.py`: host processes/commands, via `flatpak-spawn --host` inside the sandbox.
- `config.py`: XDG dirs; inside Flatpak, copies `~/.local/share/shaderdeck` once (marker `.migrated`).

## Facts learned the hard way

- Steam rewrites `localconfig.vdf` from memory when it exits, reverting edits made while it runs. The UI
  shows "Reverted" with Re-apply and offers "Close Steam and Apply" (`steam -shutdown`).
- Heroic and Lutris only have per-game settings files after the user opens the game's settings once.
- Proton's builtin `vulkan-1` doesn't load Windows layers, hence the bundled Khronos loader.
- The Flatpak needs explicit `~/.var/app/...` filesystem access for Flatpak Steam/Heroic/Lutris
  (`--filesystem=home` excludes `~/.var/app`) and `org.freedesktop.Flatpak` for host process checks.

## Open items

- App ID `io.github.shaderdeck.ShaderDeck` doesn't match Flathub's rule for GitHub projects
  (`io.github.GreatDanish1026.ShaderDeck`); rename before publishing. Owner hasn't decided.
- Bottles discovery is missing. Backups don't restore the Vulkan registry layer.
- Vulkan, Heroic and Lutris launch options are untested on live games.
- Heroic's `heroic://launch?appName=&runner=` URI comes from community examples, not official docs.

---

## RHI review (2026-12-19)

Repo: https://github.com/RankFTW/RHI (C#/.NET, WinUI; GPL-3.0, same as ShaderDeck, so code and data can
be reused with credit). Its live data is fetched from raw GitHub URLs, so ShaderDeck can consume it
remotely instead of copying it, as RHI itself does:

- Manifest: `https://raw.githubusercontent.com/RankFTW/RHI/main/manifest-v2.json` (`manifest.json` is
  legacy). Field docs live in its `_comment_*` keys.
- RenoDX database (maintained by RHI, "made by Scrungus"), all under
  `https://raw.githubusercontent.com/RankFTW/rhi-repo/main/database/`:
  - `RenoDXdb.json`: 343 named mods: `name, status, author, snapshotUrl, snapshotUrl32, nexusUrl,
    discordUrl, discussionUrl, notes`.
  - `RenoDXdb-unreal.json`: 118 UE-Extended games: `Name, Status, Method, Upgrades, Comments`.
  - `RenoDXdb-unity.json`: 489 Unity games with `Upgrades`.
  - `RenoDXdb-source.json`: 13 Source games with `Bitness`.
- RHI's names are Windows store names (with ™/®); match through ShaderDeck's `normalize_name`, and the
  manifest's `wikiNameOverrides`/`lumaNameOverrides` alias maps.

ShaderDeck's own bundled manifest covers 4 games, so RHI's data is the biggest single win.

### Tier 1: high value, mostly data plumbing

1. **Per-game UE-Extended configuration** (correctness issue in ShaderDeck today). ShaderDeck always
   writes `Set_Path=0` and Engine.ini HDR keys for every generic Unreal game. RHI decides per game
   (`ViewModels/MainViewModel.Install.cs` ~line 1004; `Services/AuxInstallService.Ini.cs`):
   - DB `Method`: `ini` means `Set_Path=0` plus Engine.ini HDR keys; `native` means `Set_Path=0` with no
     Engine.ini HDR (the game has its own HDR); `upgrade` or null means `Set_Path=1` (SDR upgrade path),
     no Engine.ini HDR, and force-write the `Upgrades` key such as `Upgrade_B8G8R8A8_TYPELESS=1`.
   - With no DB entry, the manifest's `ueExtendedCompatibility` decides; otherwise UE4 gets the SDR path
     without Engine.ini HDR, and UE5 gets the HDR path with it. `r.LUT.UpdateEveryFrame=1` is always
     written unless `ueExtendedCompatibility.lut` is false.
   - `[renodx]` keys are only added when missing (user edits are kept), except the forced upgrade key.
     RHI also writes `ForceBorderless=1`, `PreventFullscreen=1`, `FxUpgradeRender=1`, `SettingsMode=2`
     and `DumpLUTShaders=0`.
   - Unity add-on: per-game `[renodx]` upgrades from `RenoDXdb-unity.json`. Manifest
     `renodxIniOverrides` adds per-game keys for any add-on.
   - `engineIniFiles`/`engineIniPathOverrides`: custom Engine.ini per game and config-folder overrides.
     RHI's search order: `LocalAppData/<Project>/Saved/Config/{WinGDK,Windows,WindowsNoEditor}`, then
     `Documents/My Games/<Name>/Saved/Config`, then `<Project>/Saved/Config` inside the game folder.
     In a Proton prefix that's `drive_c/users/steamuser/...`.
   - ShaderDeck reports the engine as "Unreal Engine 4/5", so it needs a UE4/UE5 distinction (RHI
     reads it from the exe; the manifest's `engineHintOverrides` gives exact versions).
2. **Install warnings and notes**: `installWarnings` (a blocking confirm per component), `gameNotes`
   (RenoDX), `reshadeGameInfo`, `lumaGameNotes`, `nativeHdrGames`. Two hit the owner's library today:
   - *The Sinking City 2*: "has native HDR that is finely tuned by the developer. RenoDX is not
     recommended." ShaderDeck currently has RenoDX installed there via the generic UE add-on.
   - *Cyberpunk 2077*: "The GitHub version of RenoDX for Cyberpunk is outdated for version 2.5 of the
     game"; get it from the RenoDX Discord. ShaderDeck's one-step setup card offers the GitHub build.
3. **`RenoDXdb.json` as a matching source**: gives Nexus/Discord links, authors, 32-bit URLs and notes
   for 343 games, which is more reliable than wiki scraping. Also use the manifest's `snapshotOverrides`
   (forced add-on URLs, e.g. UE-Extended for Hogwarts Legacy) and `forceExternalOnly` (send the user to
   Nexus instead of downloading).
4. **Per-game install rules from the manifest**:
   - `installPathOverrides` (64): where ReShade goes relative to the game root, e.g. Cyberpunk
     `bin\x64`, Space Marine 2 `client_pc\root\bin\pc`.
   - `graphicsApiOverrides` (53), `thirtyTwoBitGames`/`sixtyFourBitGames`, `dllNameOverrides`.
   - `launchExeOverrides`, and `splitGames` (one install with several games, e.g. Mass Effect LE
     ME1/2/3).
   - `blacklist`/`blacklistPrefixes`: non-games such as launchers; ShaderDeck lists Ubisoft Connect from
     Lutris as a game.
   - `legacyReShadeVersions` (Max Payne 3 → 6.4.1); `noAddonReShadeGames` (HELLDIVERS 2 needs the
     non-add-on ReShade build because of anti-cheat).
   - `reshadeIniOverrides`; `lumaRequiresDgVoodoo` (Borderlands 2/TPS need dgVoodoo2 with Luma;
     `dgVoodooVersions` gives URLs).
5. **GitHub rate limits** (we hit this): RHI's `GitHubETagCache` sends `If-None-Match` and persists ETags
   to disk (304 responses don't count against the limit), plus an optional user GitHub token with no
   scopes (`GitHubTokenHandler`). Implement both.
6. **ReShade.ini defaults** (`RenoDXCommander/ReShade.ini`): `[ADDON] DisabledAddons=Generic Depth,Effect
   Runtime Sync` and `[OVERLAY] TutorialProgress=4`, `VariableListUseTabs=1`. The Vulkan variant adds
   depth `PreprocessorDefinitions`. Settings applied to every game: overlay and screenshot hotkeys,
   screenshot folder, peak nits.

### Tier 2: features worth porting

7. **More shader packs** (RHI has about 50: about 40 in `Services/ShaderPackService.cs`, plus
   `shaderPacks` in the manifest). Notable ones ShaderDeck lacks:
   - Pumbo's AutoHDR (`Filoppi/PumboAutoHDR`, latest release): SDR→HDR for games without RenoDX.
   - Shaders by clshortfuse, smolbbsoop, Azen, OtisFX, Insane Shaders, RSRetroArch, METEOR, ZenteonFX,
     MLUT, RCAS, Glamarye, CRT-Standalone.
   - Lilium is taken from GitHub releases rather than the repo head.
   - Pack features: an include scan that auto-selects headers (`ShaderPackService.IncludeScan`),
     global or per-game selections and shareable shader profiles (`ShaderProfileService`,
     `ReShadeModes`), and a resolver from a preset's `.fx` files to the packs it needs
     (`ShaderResolver`).
8. **ReShade add-on manager**: the official list at
   `https://raw.githubusercontent.com/crosire/reshade-shaders/list/Addons.ini` plus RHI's `addonPacks`:
   renodx-devkit, ReShade HDR Metadata, Screenshot Discord Fix (strips cICP from HDR screenshots), REST
   (effect shader toggler) forks, renodx-upgrade.
9. **Nexus Mods**: a premium API key allows direct downloads (`NexusDownloadService`, validated against
   `users/validate.json`). An `nxm://` handler (`NxmProtocolHandler`) would register on Linux as
   `MimeType=x-scheme-handler/nxm`, but it may clash with other mod managers. A Downloads watcher exists
   in both apps.
10. **VAC detection**: RHI reads `appinfo.vdf` › `common/category/category_8` and asks before installing
    into VAC games. Better than ShaderDeck's generic anti-cheat note.
11. **Update UX**: hovering Update All lists what will update (`UpdateAllList`); `PulledReleases` offers
    a rollback when a release is pulled upstream; `GameChangeLog` records per-game changes; optional
    automatic updates.
12. **Source engine RenoDX**: RHI also places DXVK's d3d9 as `dxgi_dxvk.dll` loaded through ReShade
    `[PROXY]`, sets `[GENERAL] Disable=1`, and writes `dxvk.conf` with
    `dxgi/d3d9.deferSurfaceCreation=True` (`Services/SourceEngineSetup.cs`). Check what's needed under
    Proton, which already uses DXVK; `dxvk.conf` in the game folder is honoured there too.
13. Smaller items: game collections; search by component ("type ReLimiter" lists the games with it); a
    CLI (`RHI.Cli`); whole-setup backup for moving to a new PC; `emulatorGames` (Ryujinx-fork add-ons).

### Tier 3: possible on Linux, larger scope

- **OptiScaler** (popular on Linux, e.g. FSR4 on RDNA4): RHI manages builds, presets and an ini editor
  (`OptiScalerService*`, `OsIniEditor`, `optiscaler_presets.json`).
- **DLSS DLL swapping**: works under Proton, which also has `PROTON_DLSS_UPGRADE=1`. DLSS presets could
  be set through dxvk-nvapi env vars (`DXVK_NVAPI_DRS_SETTINGS`) as launch options instead of NVIDIA
  profiles.
- **Frame limiter add-ons**: ReLimiter and Display Commander are ReShade add-ons; untested under Proton.
  MangoHud and gamescope already cover this on Linux.
- Gyro4All, Ultimate ASI Loader, custom DLLs under any name.

### Not applicable on Linux

NVIDIA driver, profile and global settings, driver updates, Windows HDR/Auto HDR/RTX HDR, monitor and
display-mode switching (KDE's `kscreen-doctor` could be an analogue), the in-game overlay, achievements,
uninstalling games, and the Windows-only parts of DLSS 5/MFG/frame generation unlockers.

### Suggested order

1 → 2 → 5 → 3 → 4 → 6 deliver the most correctness for the least UI. Build them as a "remote rules"
service with a bundled snapshot, an ETag cache and schema validation, like `manifest.py` does today, and
credit RHI and Scrungus in the About dialog and README.
