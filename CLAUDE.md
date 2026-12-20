# ShaderDeck: notes for Claude

ShaderDeck is a Linux (GTK 4 / libadwaita, Python) equivalent of the Windows tool RHI: it installs ReShade
(full add-on build), RenoDX, Luma and shader packs into Windows games running under Proton/Wine, plus the
launcher options they need. Primary user setup: Bazzite, native Steam, Heroic Flatpak, Lutris.
**UX quality is the owner's top priority**: polish what exists before adding more.

## Working on it

- Run from source: `./run.sh`. Tests (stdlib unittest, PyYAML for Lutris tests):
  `PYTHONPATH=src python3 -m unittest discover -s tests`
- Flatpak (GNOME 50 runtime; SDK and org.flatpak.Builder installed in the user scope):
  `flatpak run org.flatpak.Builder --user --install --force-clean --disable-rofiles-fuse build-dir packaging/io.github.GreatDanish1026.ShaderDeck.json`
  then `flatpak run io.github.GreatDanish1026.ShaderDeck`.
- `ux-overhaul` was merged into `main` through PR #1 (2026-12-19). Start new work on a branch off `main` and
  merge it through a pull request (the owner's choice: safest). Commit or push only when the owner asks.
- Flathub (see `packaging/flathub/README.md`): its Generative AI policy forbids AI-generated or AI-assisted
  Flathub manifests and AI-opened or AI-written submission pull requests, descriptions and replies. Don't write
  either; an earlier generated manifest was removed on 2026-12-20. Help only with research and debugging.
- Never write to the owner's real game folders, prefixes or launcher configs while testing: use a temporary
  `XDG_DATA_HOME`/`XDG_CACHE_HOME` and a synthetic game (fake PE `.exe` under a temp dir).
- `tools/sandbox.py [--flatpak] [--reset] [--checklist]`: the owner's manual test bed. Runs the app with
  `HOME` set to `~/.cache/shaderdeck-sandbox/home` (a fake Lutris library of 8 games and a two-program bottle, incl. Cyberpunk and
  HELLDIVERS 2 for RHI rules), `SHADERDECK_SANDBOX=1` (separate instance, "Sandbox" in the header; refuses to
  start if data/cache would leave the sandbox) and `SHADERDECK_DATA_DIR`/`SHADERDECK_CACHE_DIR` (Flatpak
  ignores XDG_* overrides). Its CHECKLIST also lists the checks that need a real game.
- Only use libadwaita widgets up to 1.8 (the Flatpak runtime); the host has 1.10.
- Row text that can contain `&` must not be parsed as markup: create rows with `use_markup=False`, then
  call `set_title`/`set_subtitle` (constructor properties are applied before `use_markup`).
- Unauthenticated GitHub API is limited to 60 requests an hour; heavy testing exhausts it and silently
  hides update badges. Prefer `raw.githubusercontent.com` / codeload, which are not rate-limited.

## Layout

- `discovery.py`: Steam/Heroic/Lutris/Bottles providers, one `os.walk` per game (`scan_directory`), parallel.
  Paths go through `.resolve()` because `/home` is a symlink to `/var/home` and install records use the
  resolved form.
- Conflicts: installs check every file first and raise one `FileConflict(conflicts)` (`Conflict(path, edited)`);
  `status.conflict_text` words the prompt. `.ini` files (`is_config_file`) never ask: they're backed up
  silently, and a managed ini keeps its first backup instead of getting a new one on each reinstall.
  A layered ini (RenoDX over ReShade's ReShade.ini, `previous_component`) is restored from its snapshot
  only if untouched; once edited (or rewritten with edits merged in) the snapshot is dropped and
  removal hands the file back to the component underneath as it is.
  Removal dialogs list edited files left behind (`Installer.edited_files`, `status.leftovers_text`).
- `installer.py`: installs, checksums, replaced-file backups, removal, UE-Extended settings
  (`UE_RESHade_SETTINGS`, `UE_ENGINE_SETTINGS`), peak nits.
- `vulkan.py`: Windows Vulkan support: LunarG Khronos `vulkan-1.dll` beside the exe, `ReShade64.json`,
  and an HKLM ImplicitLayers value written into the prefix's `system.reg` as text (Wine is never run).
- `limiters.py`: ReLimiter / Display Commander definitions (release-link URLs, no API; ReLimiter v4 on
  NVIDIA via `/sys/class/drm` vendor 0x10de, else pinned v3.3.5), `Installer.install_limiter` (component
  `"limiter"`, one per game: installing the other replaces it), `ui/sections/limiter.py`. Page component
  ids are `"limiter:<id>"`; RHI warning keys `relimiter`/`dc`.
- `reframework.py` + `Installer.install_reframework`: REFramework nightly `dinput8.dll` for "RE Engine"
  games (discovery: `re_chunk_000.pak` at the root). Installed automatically before ReShade/RenoDX/Luma/
  a limiter when ReShade isn't installed yet (`status.needs_reframework_first`); survives ReShade removal
  (`uninstall(keep=...)`); `ui/sections/reframework.py` (shown for RE Engine or when installed).
- `asi_loader.py` + `Installer.install_asi_loader(game, dll_name)`: Ultimate ASI Loader (component `"asi"`,
  record `asi_dll/asi_name/asi_url/asi_release`), `ui/sections/asi_loader.py` (last Mods row: "Install as"
  name picker, plugin count, Open Folder). An unmanaged game file with the chosen name is chained: copied
  to `<name>Hooked.dll` (managed, component "asi") and backed up; a mod's own loader copy is just backed up.
  Removal restores both; renaming moves it. RHI's `RESERVED` names (Cyberpunk version/winmm) are refused.
  ReShade's proxy copy refuses DLLs owned by REFramework or the ASI Loader (`_claim_dll(only=...)`).
- `optiscaler.py` + `Installer.install_optiscaler(game, dll_name, dlss_inputs, nightly=)`: OptiScaler release `.7z`
  (asset found on GitHub's `expanded_assets/<tag>` page, no API) unpacked once into
  `cache/optiscaler/<tag>` with `bsdtar` (Flatpak runtime) or `7z` (host); every file goes beside the exe,
  `OptiScaler.dll` renamed (dxgi, or winmm for Vulkan). Record `optiscaler_*`; URL is
  `…/releases/latest` (stable), which `remote_artifact_version` versions by tag. ReShade coexistence: ReShade's DLL
  moves to `ReShade64.dll` + `[Plugins] LoadReshade=true`; ReShade installs onto an OptiScaler-owned name
  are redirected there; `installed_reshade_target` maps `ReShade64.dll` back to the original name
  (`optiscaler_reshade`); removing OptiScaler moves ReShade back (with any backup of the game's own
  DLL). The user's `OptiScaler.ini` is kept on update. "DLSS inputs" = `[Spoofing] Dxgi=auto|false`
  (the official `setup_linux.sh` choice). Added 2026-12-20:
  - "Build" picker: nightlies live in a separate repo, `optiscaler/OptiScaler-nightly`, one dated
    pre-release a day (`nightly-YYYYMMDD`, so `/releases/latest` doesn't work): `optiscaler.NIGHTLY_URL`
    (the record's URL) is versioned by `newest_nightly()` on its releases page. Nightly is OptiScaler 10:
    helper DLLs moved into an `OptiScaler/` subfolder (`payload` copies subfolders; `FOLDERS` cleans them).
  - `OptiScaler.asi` (`optiscaler.ASI_NAME`, an official setup-script name) is offered when the ASI Loader is
    installed; ReShade then keeps its own DLL name. The ASI Loader can't be removed while it loads OptiScaler.
  - OptiPatcher (`optiscaler/OptiPatcher`, rolling `OptiPatcher.asi`): `Installer.set_optipatcher`, record
    `optiscaler_optipatcher`, managed as component "optiscaler" in `plugins_folder(release)` (`plugins/` for
    0.9.x, `OptiScaler/plugins/` for 10, per its README) with `[Plugins] LoadAsiPlugins=true`; re-downloaded on
    every OptiScaler install/update (moves with the layout).
  - Checked with the real 0.9.5 and nightly archives and a real OptiPatcher download in a synthetic game.
  Not done: FSR4 via files (Linux uses `PROTON_FSR4_UPGRADE`, see `upscalers.py`). Untested in a live game.
- `upscalers.py` (2026-12-20): GE-Proton upscaler upgrades as launch-option env vars, the Linux answer to RHI's DLSS
  DLL swapping and to OptiScaler's FSR4-on-Linux setup (its wiki: `PROTON_FSR4_UPGRADE=1`, Mesa 25.2+):
  `PROTON_FSR4_UPGRADE` (AMD, vendor 0x1002) and `PROTON_DLSS_UPGRADE` (NVIDIA), from GE-Proton's README; Valve's
  Proton doesn't document them. Switches in the Launch group for the GPUs found (`gpu_vendors`, `state.gpu_vendors`). An AMD card with under 3 GB
  VRAM (`mem_info_vram_total`) beside another vendor's card is the CPU's iGPU and is left out (the owner's Ryzen
  iGPU used to offer FSR 4 and OptiScaler's AMD options).
  Every launcher's `apply(..., env=)` takes extra variables (`base.wanted_env` merges HDR's); records keep `env`, and
  `launch_view` asks for an update when the switches differ from the record.
- ReShade as an `.asi` plugin (2026-12-20): Graphics API choice "Any, through the ASI Loader" = proxy
  `asi_loader.RESHADE_ASI` (`reshade.asi`, lower case like the other proxies); needs the ASI Loader, needs no
  launch override (`launch_dlls` skips non-system names). Untested in a live game.
- Extra DLLs: the launchers' `proxy` string may list several DLLs ("dxgi.dll,dinput8.dll" →
  `WINEDLLOVERRIDES="dxgi,dinput8=n,b"`, Lutris one key each). `updates.launch_dlls(install, proxy)` adds
  every managed file named in `SYSTEM_DLL_NAMES`; `GamePage.sync_launch_options()` re-applies managed
  launch options when a DLL is added or removed. `Installer._claim_dll` refuses a DLL another component
  owns.
- `hdr.py`: peak brightness. RenoDX reads `[renodx-preset1..3]` in ReShade.ini, spelled `toneMapPeakNits`
  (Unity/generic) or `ToneMapPeakNits` (UE-Extended…), case-sensitive: `addon_spellings` scans the add-on's
  bytes. Luma reads `ScenePeakWhite` in ReShade.ini `[Luma]` (add-on builds) or `Luma.toml` (standalone;
  created and managed if missing). `display_peak_nits()` suggests a value: KDE's
  `~/.config/kwinoutputconfig.json` `maxPeakBrightnessOverride`, else the EDID HDR block (TVs often omit it).
  Preferences › HDR stores `settings.peak_nits` → `installer.default_peak_nits`, written on every RenoDX/Luma
  install unless the game has its own `install.peak_nits`; "Apply to installed games" sets them all.
- `anticheat.py` (`services.vac`): VAC per Steam game. RHI's reader for `appcache/appinfo.vdf` (v39-41,
  `appinfo/common/category/category_8`); current Steam clients replaced it with an undocumented sharded
  `appcache/appinfo/` folder (magic 0x0756442A, not parsed), so the store API (`appdetails?filters=categories`,
  category 8) is the fallback; answers cached 30 days in `cache/vac.json`. VAC games get a warning header
  line and every install asks (`install_confirmation(vac=True)`). None of the owner's games use VAC.
- Backups cover every component (`backups.METADATA_FIELDS`; older backups leave newer fields alone) and
  re-register the Vulkan layer on restore. RenoDX's "Game settings" row has Reset
  (`Installer.reset_renodx_settings`: overwrites the plan's keys, for pre-rules installs).
- Update UX (Tier 2 item 11, 2026-12-20):
  - `history.py`: per-game log (`data/history.json`, 100 events a game) built by diffing the install record
    on every `InstallStore.save/remove` (`store.observer` = `History.observe`), so every code path is covered.
    Saves within 15 s for one component merge (installed+updated = installed; installed+removed = nothing).
    A release id going from None to a value (update-check baseline) isn't an update. `history.cause(label)`
    (thread-local) tags events ("Update All", "Automatic update", "Undo update"). Files › History opens
    `HistoryDialog` (maintenance.py).
  - `rollback.py`: before Update All touches a game, `RollbackService.snapshot` exports it with the backup
    format to `data/rollback/<game>.zip`; `seal` records the changed components and a fingerprint of the
    record. Files › "Undo last update" only while the record still matches (later changes hide it). Undo
    removes the updated components' files not in the snapshot, then `backups.restore(keep_settings=True)`
    (existing .ini/.toml stay as they are now). This is the general form of RHI's pulled-release rollback.
    Updates from a component's own Update button on the game page are NOT snapshotted (only Update All).
  - `ui/updates_dialog.py`: Update All lists updates per game with `status.update_detail` ("6.4.0 → 6.5.1")
    and a checkbox each; unticked ones stay pending. "Install updates automatically" (`settings.auto_update`,
    off by default; also in the dialog): after the startup check, `window._update_automatically` runs
    everything except games whose exe is running (`game_process_running`).
- `app_updates.py` (2026-12-20): ShaderDeck's own update check. Newest tag from `releases/latest` (redirect, no
  API), notes from `data/<id>.metainfo.xml` at that tag (raw GitHub), at most once a day (`cache/app-update.json`).
  Flathub installs and installs from our own repository (`flatpak info --show-origin` on the host = flathub or
  `shaderdeck`, `STORE_REMOTES`) never check: the software center does. A `.flatpak` bundle's origin is
  `shaderdeck-origin` and does check.
  Others get `window.app_banner` (content pane) → Details dialog: Open Release Page / Later / Skip This Version
  (`settings.skipped_app_version`). Never downloads or installs itself. Preferences › Updates has the switch
  (`settings.check_app_updates`, on) and Check Now (reports "Couldn't reach GitHub" rather than "up to date").
  **Needs the repository public and real releases**: while private, every check fails quietly.
  Release steps: bump `__version__`, add `<release version=… date=…>` with a `<description>` to the metainfo
  (that's the What's New text), commit, tag `vX.Y.Z`, push the tag, create the GitHub release and attach
  the `.flatpak` bundle (`flatpak build-bundle ~/.local/share/flatpak/repo ShaderDeck.flatpak
  io.github.GreatDanish1026.ShaderDeck`). Publishing a full release also deploys the signed Flatpak repository
  on GitHub Pages (`.github/workflows/flatpak-repo.yml`, `packaging/repo/`; see its README for the signing key).
- `nexus.py` (Tier 2 item 9, 2026-12-20): Nexus Mods with a personal API key (`settings.nexus_api_key`,
  `nexus_account` = (name, premium) from `users/validate.json`; Preferences › Nexus Mods). No SSO: it needs an
  app registered with Nexus (RHI's slug is RHI's own). `NexusClient` sends `apikey` + `Application-Name`;
  `main_file` = newest MAIN file (as RHI). RenoDX rows whose mod is Nexus-only (`parse_mod_url(source_url)`,
  no direct URL): Premium → `renodx_view(direct_nexus=True)` "Install" downloads via `download_link.json`
  into `cache/nexus/<game>-<mod>-<file>/`; with any key, "Open on Nexus Mods" opens the Files tab with the
  main file selected (`files_page`, `&nmm=1` when the handler is on). nxm:// (free accounts): the app has
  `HANDLES_OPEN`, `run(sys.argv)` and `Exec=shaderdeck %U`; `window.handle_nxm` downloads to Downloads and
  hands it to the RenoDX row when it is waiting for that mod (`watching_for`/`found_download`), else
  toasts. The desktop file does NOT claim `x-scheme-handler/nxm` (no clash with other mod managers);
  the opt-in switch edits `~/.config/mimeapps.list` directly (works in the Flatpak via home access) and
  restores the previous default (`settings.nexus_previous_handler`). Switch disabled when no installed
  desktop file (source runs). Checked: unit tests with a fake API, sandbox dialogs, the Flatpak taking an
  nxm arg. NOT checked against the real API (no key here) or a real click on Nexus.
- `addons.py` + `ui/sections/reshade_addons.py` (Tier 2 item 8, 2026-12-20; NOT `ui/sections/addons.py`,
  which holds the RenoDX/Luma rows): ReShade add-on manager, "ReShade add-ons" expander under Mods. Catalog =
  crosire's `Addons.ini` (list branch, raw GitHub, `net.fetch` ETag cache, offline from `net.cached`) +
  `EXTRAS` (RHI's: HDR Metadata, RenoDX Upgrade/DLSS Fix/DevKit, Screenshot Discord Fix, two REST forks).
  `SKIPPED`: RenoDX and Display Commander (own sections), OBS Capture, 3DGameBridge, window transparency
  (Windows-only); entries without downloads drop out. Ids are name slugs (`slug(split_name(...))`).
  `AddonService.install`: `.addon64`/`.addon32`/`.addon` beside ReShade (`limiter_target_dir`), zips' `.fx/.fxh`
  to `reshade-shaders/Shaders/addon-<id>/` (+ search paths); component `addon:<id>`, record
  `GameInstall.addons` (id → `remote_artifact_version` fingerprint), in backups, Update All, repair.
  `group="rest"`: one REST variant per game (same file name), installing another switches. 32-bit games
  show "64-bit only" where there's no build. All 25 downloaded and installed for real into synthetic
  64/32-bit games; none tried in a live game.
- `neural.py` + `Installer.install_neural` + `ui/sections/neural.py` (2026-12-20, the last feature for now): DLSS 5
  neural rendering. RHI's methods (GITC Uplift, DLSS5 Tool/Feeder, NR OptiScaler forks) go through the driver's NGX
  dispatch, which fails under Proton (OTA updater missing: black screen, FAIL_OutOfDate). ShaderDeck uses NapXDD's
  `addon-dlssnr-linux` (GPL-3.0, `releases/latest/download/{dlssnr-linux.addon64,nvngx.dll_nrfwd.dll}`), which calls
  the model directly through a forwarder; it runs on the game's DLSS-SR output (D3D12, ReShade as dxgi.dll, 64-bit,
  RTX 40/50). `nvngx_dlssnr.dll` is NVIDIA's and not redistributable (RHI hosts builds on rhi-repo releases; we don't
  use them, and the owner's request to bundle one was declined on 2026-12-20 for that reason): a copy in the Downloads folder
  (`neural.downloaded_model(downloads_dir())`, any case) is picked up automatically before the first install in a
  game, else the user picks a file (`neural.looks_like_model`: MZ, >20 MB), or a game's own copy is used and never
  replaced. `model_kind` compares with the one build the add-on author found stable (`TESTED_SHA256`); others
  crashed games. Record `neural_name/url/release/model`, component `"neural"`, removed with ReShade. Launch options
  add `PROTON_ENABLE_NVAPI=1` (Valve) and `PROTON_FORCE_NVAPI=1` (GE/cachyos) via `LaunchGroup.extra_env`;
  `sync_launch_options` now also re-applies when env differs. Shown on NVIDIA computers (the owner: RTX 5080, driver
  620.x; the AMD GPU is the CPU's iGPU). Real add-on download checked in a synthetic game; NOT tried in a live game.
- `shaders.py`: 27 curated packs installed to `reshade-shaders/{Shaders,Textures}/<pack>/`, grouped by
  `category` (`CATEGORIES`: HDR, General, Lighting and depth, Retro and stylized) under headings in the
  expander. Tier 2 item 7 (2026-12-20) added Pumbo AutoHDR, clshortfuse, smolbbsoop, RCAS, Glamarye, Insane,
  OtisFX, METEOR, QuarkFX, ZenteonFX, Azen, RSRetroArch, CRT-Standalone. `layout="root"` takes top-level
  `.fx/.fxh` (RCAS, CRT-Standalone). `requires` installs header packs first and blocks their removal
  (`dependents_of`): METEOR → iMMERSE (`MartysMods/mmx_*.fxh`), ZenteonFX → QuarkFX (`QuarkCommon.fxh`); RHI's
  "Azen requires smolbbsoop" is wrong (Azen only includes ReShade.fxh). Update checks use git's smart-HTTP ref
  list (`net.github_branch_head`, not rate-limited), with the REST API as fallback. All 27 were installed for
  real into a synthetic game; only `technicolor.fx`/`template.fx` names repeat across packs (separate folders).
  Not done: Lilium/Pumbo from releases (branch heads are fine), include scan, profiles, preset resolver.
- Bottles (2026-12-20, `discover_bottles`, `launchers/bottles.py`): one game per `External_Programs` entry
  of `<data>/bottles/<name>/bottle.yml` (native `~/.local/share/bottles`, Flatpak
  `~/.var/app/com.usebottles.bottles/data/bottles`, plus absolute bottle paths in `library.yml`). Id
  `bottles:<bottle>:<program id>`, `Game.bottle`/`Game.program`, prefix = the bottle folder, install dir from
  `bottles_install_root` (folder below Program Files/steamapps/common/…). Overrides and env vars are
  per bottle (`DLL_Overrides`, `Environment_Variables`), arguments per program; two games in one bottle share
  values and removal hands originals on (`BottlesLaunchManager.remove`). Play runs `bottles-cli run -b -p`
  (`safe_launch.launch_command`, `window.start_game`). Sandbox has a fake two-program bottle. Untested with a
  real Bottles install (not on the owner's machine).
- `launchers/`: Steam (`localconfig.vdf`), Heroic (`GamesConfig/<app>.json`, key is the misspelled
  `enviromentOptions`), Lutris (`games/<configpath>.yml`), Bottles (`bottle.yml`). All add the DLL override plus
  `PROTON_ENABLE_WAYLAND=1` and `PROTON_ENABLE_HDR=1` (owner requirement), and restore originals exactly.
- `status.py`: pure (GTK-free, unit-tested) logic for every row's badge, tone, subtitle and action, plus
  RHI warning/notes helpers (`callout_text`, `install_warnings`, `install_blocked_reason`, `rule_notes`).
- `rules.py`: RHI compatibility data (`RulesService` → `RuleSet.lookup(name) -> GameRules`), bundled in
  `resources/rhi-manifest.json` (databases are download-only), refreshed from raw GitHub. `net.py`: ETag-cached HTTP, GitHub token.
  `settings.py`: `settings.json` (0600). `ui/preferences.py`: the token dialog.
- `ui/`: window, library sidebar, game page, `sections/` (one per group), mod browser. The game page has
  "Mods" (ReShade, RenoDX, Luma, frame limiter, shader packs) and "Other Tools" (REFramework, OptiScaler,
  ASI Loader). Every section header view goes through `GamePage.gate()` → `status.blocked_view()`, which
  shows "Blocked" without install buttons where RHI blocks installs. `widgets.CoverArt` shows a tinted
  initials tile (`status.cover_initials`/`cover_color`, `.cover-color-N` CSS) until artwork loads.
- Install confirmations: `status.install_confirmation(first_mod, warnings, cautions, details)`. Only RHI
  warnings, real risks (Source `-insecure`, first Vulkan setup) and the first mod in a game ask; later
  installs just run. Progress: `progress.reporting(window.progress_reporter())` around the worker; the
  installer calls `progress.report()` / `progress.download()` (thread-local) and the busy toast shows it.
- App ID `io.github.GreatDanish1026.ShaderDeck` (renamed 2026-12-20 from `io.github.shaderdeck.ShaderDeck`,
  Flathub's rule for GitHub projects). The desktop file has `X-Flatpak-RenamedFrom` and the metainfo
  `<provides>` the old ID; Flatpak only moves `~/.var/app` data on an EOL-rebase install, not a local one,
  but the old Flatpak's data was identical to `~/.local/share/shaderdeck`, which `config.py` copies.
- `host.py`: host processes/commands, via `flatpak-spawn --host` inside the sandbox.
- `config.py`: XDG dirs; inside Flatpak, copies `~/.local/share/shaderdeck` once (marker `.migrated`).

## Security rules (audit 2026-12-20)

- `net.py` installs a global urllib opener at import: only HTTPS is opened (plain HTTP only to loopback, for
  tests), and `Authorization`/`apikey` are dropped when a redirect changes host (urllib copies every header
  by default). Any new download code gets this automatically: don't build a separate opener.
- `widgets.open_uri` opens only http(s): links often come from downloaded data (mod pages, RHI notes,
  Addons.ini), which must not be able to fire `steam://`, `file://` or other handlers.
- File names from downloaded lists are sanitised; a direct (non-zip) add-on download must be named
  `.addon/.addon32/.addon64`. Archive members with `..`/absolute paths are skipped or refused; backup restore
  resolves symlinks and checks the target stays in the game/prefix root.
- New components must be added to `backups._manifest`'s `allowed_components`, or their backups won't restore.

## Rules from the full code review (2026-12-20)

- `InstallStore` is shared across threads: it holds a lock and writes through `mkstemp`. A worker that read a record
  earlier must not `save()` it back: use `store.update(game_id, change)`, which re-reads under the lock.
- Process checks: `host.running_names(names)` looks once at the process list (one `ps` in the Flatpak, a host command
  that can take seconds). Call it off the main thread; it matches names with spaces against whole `ps` lines.
- Undo restores first (restore validates everything before writing) and only then removes files the update added.
  A failed snapshot discards the previous one, and Update All seals only games whose snapshot succeeded.
- Changing a layered ReShade.ini outside `_record_copy` (packs, add-ons: `ShaderPackService._refresh_ini_record`)
  drops its pre-layer snapshot when the content changed.
- Group switches (REST variants) check the new add-on can install before removing the old one. Add-on zips: one
  file per name (identical copies are fine, x64/x86 folders pick by bitness, anything else is refused).
- Known and accepted: the Flatpak's `--talk-name=org.freedesktop.Flatpak` (host commands for Steam shutdown,
  bottles-cli, process checks) plus `--filesystem=home` means the sandbox doesn't confine the app; Flathub
  review will ask about it. Downloads have no signatures beyond TLS (none of the upstreams publish any).

## Facts learned the hard way

- Steam rewrites `localconfig.vdf` from memory when it exits, reverting edits made while it runs. The UI
  shows "Reverted" with Re-apply and offers "Close Steam and Apply" (`steam -shutdown`).
- Heroic and Lutris only have per-game settings files after the user opens the game's settings once.
- Proton's builtin `vulkan-1` doesn't load Windows layers, hence the bundled Khronos loader.
- The Flatpak needs explicit `~/.var/app/...` filesystem access for Flatpak Steam/Heroic/Lutris
  (`--filesystem=home` excludes `~/.var/app`) and `org.freedesktop.Flatpak` for host process checks.

## Remote rules service (RHI Tier 1, finished and committed 2026-12-19 on `ux-overhaul`)

RHI "Tier 1" (see the RHI review below), built as one rules service. Since then (all on `ux-overhaul`):
ReLimiter + Display Commander, REFramework and multi-DLL overrides, the ASI Loader, OptiScaler core, the
sandbox, and the full UX audit (grouping, confirmations/progress, covers, launch text, peak nits, pickers,
executable row, sidebar names, conflict prompts, silent ini backups).

Done (backend):
- `net.py`: `fetch`/`fetch_json`/`request` with a persistent ETag cache (`$XDG_CACHE_HOME/shaderdeck/http/`),
  stale fallback when offline or rate-limited, optional GitHub token (`set_token`, or env
  `SHADERDECK_GITHUB_TOKEN`). Every metadata request now uses it (installer, reshade_channels, shaders,
  catalog, vulkan, manifest); downloads use `net.request` for headers.
- `settings.py`: `Settings(data/settings.json)` with `github_token` (file mode 0600).
- `rules.py`: `RuleSet` parses RHI's manifest + RenoDX DBs defensively; `lookup(name) -> GameRules`
  (warnings, notes, native HDR, install_dir, launch_exe, proxy, renodx DB entry, addon_url, external,
  ue_extended, unreal method, ue_hdr/lut, custom_engine_ini, unity_upgrades, renodx_ini, reshade_ini,
  legacy/no-addon ReShade), `is_blacklisted`, `merge_renodx(mods)`; `RulesService` (bundled manifest + cached
  downloads, `fetch()` refreshes); `unreal_major()` (Build.version or PE version resource).
  Uses `rule_key` (keeps "Remastered" etc.), not catalog `normalize_name`.
- `services.py`: creates `settings`, configures `net`, `rules = RulesService()`, passes it to `Installer`.
- `installer.py`: `renodx_ini_plan()` + `_configure_renodx_ini()` replace the old one-size UE setup
  (native/ini/upgrade methods, UE4→SDR path, UE5→HDR + Engine.ini, compat hdr/lut, custom Engine.ini
  games skip HDR keys; Unity upgrades; `renodxIniOverrides` for any add-on). New ReShade.ini gets
  `RESHADE_INI_DEFAULTS` (Effect Runtime Sync off, tutorial skipped) + `reshadeIniOverrides`.
  Decision: Generic Depth is deliberately left ON (depth shaders in our packs need it); tell the owner.
- `updates.resolve_renodx_match(manifest, game, mods, rules)` is now the single resolver (curated →
  external-only → forced addon URL → ueExtendedGames → catalog/DB → generic engine); `status.match_renodx`
  wraps it. Both take an optional `rules: GameRules`.
- Tests: `tests/test_rules.py` (parsing, lookups, merge, UE methods, UE4/5 fallback, ETag cache).

UI wiring, done in this order:
1. DONE: `window._rules_loaded` at startup emits `"rules"` (page re-runs recommendation + match);
   `state.raw_mods` holds the wiki list and `_merge_mods()` sets `state.mods` (also on catalog failure,
   so DB mods work offline). The update-check worker fetches rules and merges itself, then emits
   `"catalogs"` (re-match only, so a user-picked proxy isn't reset). `RulesService.fetch` is locked and
   reuses a fetch younger than 60 s (startup load and startup update check run together).
2. DONE: game_page `_match` sets `self.rules = services.rules.current.lookup(game.name)` (use it in
   steps 4-5) and passes it to `match_renodx`; the Update All worker passes `rules.lookup(game.name)`.
   Verified: Hogwarts Legacy now gets the forced UE-Extended URL. The Sinking City 2 still matches the
   generic UE add-on, with `warnings["renodx"]` set (shown in step 5), as RHI does.
3. DONE: `Library.refresh_rows` sets `row.hidden` (blacklisted, no install record, not Custom); the
   filter hides those unless the search matches them; the count excludes them; a `"rules"` change
   refreshes the library. In the owner's library only Ubisoft Connect (Lutris) is hidden.
4. DONE: `_apply_recommendation` sets `self.rules`; with no manifest proxy and nothing installed it
   uses `rules.proxy` ("From RHI compatibility data · DirectX 11") and `detect_api` skips heuristics.
   `rules.rules_executable()` (tested) picks the exe for `install_dir`/`launch_exe`: current exe if it
   fits, else discovery order. New `exe_user_changed` and the existing `api_user_changed` stop a
   rules/manifest re-run from undoing the user's picks. Checked on synthetic Cyberpunk/Metro pages.
5. DONE: pure helpers in `status.py` (tested): `callout_text`, `install_warnings`,
   `install_blocked_reason` (noAddonReShadeGames: install refused, buttons disabled, setup card hidden),
   `quick_setup_offers_renodx` (one-step setup skips RenoDX when RHI warns: TSC2, Cyberpunk),
   `rule_notes`, `clean_rule_text` (strips RHI's emoji). Warned installs get "Not recommended for this
   game" + destructive "Install Anyway". `widgets.NotesRow` ("Notes from RHI", link buttons) is the first
   row of the ReShade/RenoDX/Luma expanders; RenoDX has a "Game settings" row from `renodx_ini_plan`
   (computed in the background in `GamePage._plan_renodx_settings`; it reads the exe). Pinned-ReShade
   games drop RHI's own reshadeGameInfo note (it claims RHI changed the channel itself). About a dozen
   RHI notes still mention RHI's UI; the row title gives that context.
6. DONE: `ui/preferences.py` (`win.preferences`, Ctrl+, in the menu and shortcuts window). Token entered in
   an `Adw.PasswordEntryRow` is checked with `net.github_rate_limit` (GET /rate_limit, which doesn't count)
   before saving; a 401 (`net.TokenRejected`) is never saved; unreachable GitHub saves anyway. Status row
   shows remaining requests; Remove Token; link to GitHub's fine-grained token page.
7. DONE: README (feature bullets, layout, "Data sources and credits") and About dialog (Credits,
   Acknowledgements, Legal section for the GPL-3.0 RHI manifest) credit RankFTW and Scrungus.
8. DONE: synthetic TSC2/Cyberpunk pages checked from an empty cache, tests, Flatpak rebuilt and checked.
   Screenshot harness: run the app with temp `XDG_*` dirs, call `window.page.set_game(Game(...))` with fake
   PE exes (`tests/test_installer._pe`), and render the window via `Gtk.WidgetPaintable` to PNG.

Known existing-install caveat: `[renodx]` defaults are only added when missing, so games installed
before this change keep the old `Set_Path=0` / `Upgrade_*=0` values: RenoDX's "Game settings" › Reset fixes them.

## Open items

- RHI's RenoDX databases (`RankFTW/rhi-repo`, by Scrungus) have no license (checked 2026-12-19), so
  they are NOT bundled: only the GPL-3.0 `rhi-manifest.json` is. `rules.starting_documents()` seeds from
  the last download in the net cache (`net.cached`), so they work offline after the first online run.
  Don't re-add `resources/rhi-renodx*.json` unless RankFTW/Scrungus grant permission.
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

## Gap survey: components ShaderDeck lacks (2026-12-19, from RHI's source and DETAILED_GUIDE.md)

RHI now has about 80 shader packs and many "Extras". What each takes, and whether it fits Linux:

**Prerequisites before any of these** (multi-DLL overrides and DLL ownership: DONE 2026-12-19 with
REFramework; the generic per-component record is still open, components still get their own fields)
- Launch options carry one DLL override (`proxy`). Every extra DLL (dinput8, winmm, version, d3d12…)
  needs its own `name=n,b` entry in `WINEDLLOVERRIDES` (Steam/Heroic/Lutris), so `launchers.apply`
  must take a list.
- `GameInstall` has one field per component (`renodx_name`, `luma_name`…); a generic per-component
  record (name, version, url, release, files) would avoid a new field for every tool.
- A DLL-name registry per game: which component owns `dxgi.dll` etc. RHI renames ReShade to
  `ReShade64.dll` when OptiScaler takes `dxgi.dll` (OptiScaler loads it), and keeps Cyberpunk's
  `version.dll`/`winmm.dll` free for CET/RED4ext.

**A. ReShade add-on files (same mechanism as RenoDX; cheapest)**. ReLimiter and Display Commander: DONE
(2026-12-19), checked end to end with real downloads into a synthetic game; not yet tried in a live game.
- ReLimiter (RankFTW/ReLimiter, latest release): `relimiter.addon64/.addon32` + `relimiter.ini`.
  v4 is NVIDIA-only (Reflex/PCL; under Proton needs dxvk-nvapi, `PROTON_ENABLE_NVAPI=1`); non-NVIDIA
  uses the last v3. Untested under Proton.
- Display Commander (pmnoxx/display-commander, tag `latest`): `zzz_display_commander.addon64/.addon32` +
  `DisplayCommander.ini`. Only one of ReLimiter / Display Commander per game.
- Add-on manager: official list `crosire/reshade-shaders` branch `list` `Addons.ini`, plus RHI extras
  (RenoDX DevKit, ReShade HDR Metadata, Screenshot Discord Fix, REST, renodx-upgrade, Depth3D cursor).
- DOF Fix: UE 5.0–5.6 depth-of-field fix, needs ReShade.
- Pumbo AutoHDR (Filoppi/PumboAutoHDR): SDR→HDR for games without RenoDX/Luma.

**B. Extra DLLs (need the prerequisites)**
- REFramework (praydog/REFramework-nightly, `REFramework.zip` → `dinput8.dll`): RHI installs it BEFORE
  ReShade in every RE Engine game (RE2/3/4/7/8, MH Rise/Wilds, DMC5, SF6…). ShaderDeck has no RE Engine
  detection; this is a correctness gap, not just a feature.
- OptiScaler (core DONE 2026-12-19; nightly, OptiPatcher, .asi DONE 2026-12-20; see Layout) (optiscaler/OptiScaler; nightly, forks): `dxgi.dll` (Vulkan games: `winmm.dll`) +
  `OptiScaler.ini` + DLSS/nvngx files. Popular on Linux (FSR4 on RDNA4, DLSS→FSR/XeSS). Large:
  RHI's OptiScaler code is ~6,000 lines (staging, ini editor, presets in `optiscaler_presets.json`).
- Ultimate ASI Loader (DONE 2026-12-19; ReShade/OptiScaler as `.asi` DONE 2026-12-20; not yet tried in a live game) (ThirteenAG; `Ultimate-ASI-Loader_x64.zip`): installs under a chosen system DLL
  name; an existing file becomes `<name>Hooked.dll` and is still loaded. Lets ReShade/OptiScaler load
  as `.asi`.
- Custom DLLs (Special K and others) under any name, with backup.
- dgVoodoo2 (dege-diosg/dgVoodoo2): manifest `lumaRequiresDgVoodoo` (Borderlands 2/TPS Luma).
- DXVK HDR fork (EndlesslyFlowering/dxvk): Proton already uses DXVK; this would replace it per game.

**C. Linux-native equivalents (launch options, no files)**
- Frame limiting: `DXVK_FRAME_RATE=N` (D3D8–11) and `VKD3D_FRAME_RATE=N` (D3D12), MangoHud
  `fps_limit`, gamescope `-r`.
- DLSS upgrade: `PROTON_DLSS_UPGRADE=1`. FSR4 upgrade env vars depend on the Proton build (verify).
- DLSS presets via dxvk-nvapi `DXVK_NVAPI_DRS_SETTINGS` instead of NVIDIA profiles.

**Not applicable**: NVIDIA driver/profile settings, MFG/FG unlockers, HSF, RTX Encore, BFI Presenter, RTX HDR/Auto HDR, display modes, overlay, achievements.
