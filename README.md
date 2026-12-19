# ShaderDeck

ShaderDeck is a native Linux game-mod manager focused on one simple flow: choose an installed Windows game, install the latest full-add-on build of ReShade, and install a matching RenoDX add-on when one exists.

The application is designed for Bazzite and other gaming-focused Linux distributions. Its GTK 4/libadwaita interface follows the desktop theme and does not need an embedded browser runtime.

## What works in this MVP

- Finds installed Steam games in native and Flatpak Steam layouts, including additional Steam library folders.
- Excludes Proton builds, Steam Linux Runtime entries, anti-cheat runtimes, and Steam redistributables from the game list.
- Finds Epic, GOG, and Amazon games installed through Heroic, plus Windows games registered in Lutris.
- Distinguishes native Linux Steam builds and launcher-only Lutris shortcuts from installable Windows game targets, excluding Wine system utilities from executable selection.
- Lets you add any Windows game executable manually.
- Shows portrait cover artwork from Steam, Heroic, and Lutris in the library and game header, preferring Steam's local cache and custom grid art.
- Ranks likely game executables and favors Unreal Engine `Win64-Shipping` targets over launchers and crash reporters.
- Detects common Unreal Engine 4/5 layouts and offers the generic UE Extended RenoDX add-on when no named RenoDX match exists.
- Downloads the latest official ReShade full-add-on package and selects its 32-bit or 64-bit DLL from the game's PE header.
- Supports per-game Stable and Nightly ReShade channels; Nightly follows successful upstream builds and verifies published artifact digests when available.
- Imports reusable ReShade INI templates, merges only their declared settings, preserves unrelated game configuration, and can restore the exact pre-template file.
- Accepts drag-and-drop INI templates, contextual RenoDX add-on/ZIP packages, and Windows game executables with a clear highlighted drop target.
- Supports DX9, DX10, DX11, DX12, and OpenGL proxy DLL names.
- Reads the current RenoDX mod wiki, caches it for offline use, and matches it to installed game names.
- Loads a strict, schema-versioned game manifest for curated store IDs, title aliases, component mappings, and optional SHA-256 checksums. A validated remote revision is cached while the bundled manifest remains the offline fallback.
- Applies curated executable, graphics API, and ReShade proxy recommendations while keeping every choice overridable for unusual installations.
- Detects DirectX 9/10/11/12, OpenGL, and Vulkan evidence in the selected executable and nearby engine DLLs. It selects a ReShade proxy only when the result is confident, while curated rules remain authoritative and manual overrides remain available.
- Configures Steam Proton `WINEDLLOVERRIDES`, `PROTON_ENABLE_WAYLAND=1`, and `PROTON_ENABLE_HDR=1` launch options on demand, preserves existing arguments, and updates managed settings when requirements change.
- Backs up Steam's `localconfig.vdf`, records the exact previous value for restoration, and refuses to overwrite launch options changed outside ShaderDeck.
- Installs direct `.addon32` and `.addon64` downloads. Nexus- or Discord-only entries open the correct source and accept the authenticated file through a tracked local-install flow.
- Installs ReShade automatically when a selected RenoDX add-on requires it, including the authenticated local-file flow.
- Reads and matches the Luma Framework catalog in a separate section, merges it with the latest release assets, and safely installs supported ZIP packages.
- Provides a searchable combined RenoDX and Luma browser with catalog status, authors, notes, source links, and guarded installation for the currently matched game.
- Exports portable per-game `.shaderdeck.zip` backups containing managed files and component metadata, validates every archived payload on restore, and preserves modified destination files in timestamped backups.
- Disables installed component actions and checks ReShade versions, refreshed catalogs, and remote RenoDX/Luma artifact fingerprints for available updates when a game is selected.
- Detects stale Luma wiki links and sends the user to the release/source page instead of offering a broken install.
- Tracks checksums for every managed file. Existing DLLs require confirmation and are backed up before replacement.
- Verifies managed files on game selection, identifies missing or modified files, and enables repair only for affected components.
- Applies RenoDX peak-brightness settings while treating live INI configuration as mutable and retaining strict verification for binaries.
- Provides a recoverable safe-launch mode that temporarily disables managed mod binaries for Steam and Lutris games, then restores them after exit.
- Checks every managed game for ReShade, RenoDX, and Luma updates from one guarded Update All workflow.
- Scans managed games in the background and marks library entries with a green dot when a confirmed component update is available, with game and component counts visible before running Update All.
- Removes only unchanged files that ShaderDeck installed, then restores its backups.
- Removes RenoDX or Luma independently; removing the shared ReShade loader safely cascades through dependent managed add-ons.

## Run from the source tree

ShaderDeck currently requires Python 3.11+, GTK 4, libadwaita, and PyGObject. These are included on the Bazzite host image.

```bash
./run.sh
```

Run the tests with only the Python standard library:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

For development, an HTTPS-hosted manifest can be tested without changing the bundled fallback:

```bash
SHADERDECK_MANIFEST_URL=https://example.invalid/game-manifest.json ./run.sh
```

Invalid, oversized, incompatible, or older remote manifests are ignored. ShaderDeck continues with the newest valid cached or bundled revision.

## Install for development

```bash
python3 -m pip install --user -e .
shaderdeck
```

The Flatpak manifest in `packaging/io.github.shaderdeck.ShaderDeck.json` is the next packaging target. It grants access to the home directory and common removable-drive mount points because a mod manager must write into game folders.

## Safety model

ReShade with full add-on support and RenoDX should be treated as single-player mods. They can trigger anti-cheat systems. ShaderDeck warns before every install and does not attempt to bypass anti-cheat.

Install state is stored in `$XDG_DATA_HOME/shaderdeck/installs.json`, launch-option state in `launch-options.json`, and downloads are cached under `$XDG_CACHE_HOME/shaderdeck`. If a managed file was modified after installation, removal leaves it in place rather than deleting user data. Steam launch-option management is similarly conservative: external changes must be reconciled manually before ShaderDeck will update or restore the value.

Portable backups contain only ShaderDeck-managed files beneath the selected game directory or its Proton/Wine prefix, plus component version metadata. Steam launch options and unrelated game files are intentionally excluded.

## Current limitations

- Unlisted games with insufficient or ambiguous renderer evidence still require the user to verify the graphics API. DX10/11/12 via `dxgi.dll` remains the fallback; Windows Vulkan is detected but its separate ReShade layer setup is not automated yet.
- Native Linux Vulkan games are listed only when a Windows executable is present; global Vulkan-layer installation is intentionally not implemented in this first release.
- Bottles discovery still needs a dedicated provider. Its games can already be added manually.
- Automatic launch-option management currently supports native and Flatpak Steam. Heroic and Lutris use different configuration formats and remain manual for now.
- RenoDX catalog entries hosted only on Nexus Mods or Discord open their source page because those services require an authenticated/manual download flow.
- Shader-pack management is planned after the install pipeline has received more real-world testing.

## Project layout

- `src/shaderdeck/discovery.py` — game libraries and executable selection
- `src/shaderdeck/catalog.py` — RenoDX catalog parsing and matching
- `src/shaderdeck/manifest.py` — validated curated game rules and remote cache
- `src/shaderdeck/api_detection.py` — conservative executable and engine-module renderer detection
- `src/shaderdeck/installer.py` — downloads, backups, installs, and removal
- `src/shaderdeck/launch_options.py` — safe Steam Proton launch-option editing and restoration
- `src/shaderdeck/reshade_channels.py` — Stable/Nightly channel discovery and verified Nightly artifacts
- `src/shaderdeck/ini_templates.py` — validated reusable ReShade INI template library
- `src/shaderdeck/drop_imports.py` — safe drag-and-drop file classification
- `src/shaderdeck/mod_browser.py` — combined catalog entries and searching
- `src/shaderdeck/backups.py` — validated portable game export and restoration
- `src/shaderdeck/safe_launch.py` — transactional mod disabling, launcher targets, and recovery
- `src/shaderdeck/updates.py` — shared update matching and installed-target preservation
- `src/shaderdeck/app.py` — GTK/libadwaita interface
- `tests/` — catalog, discovery, PE detection, and file-safety tests

## Data sources

ShaderDeck uses the official ReShade downloads and the public RenoDX and Luma Framework catalogs. It is not affiliated with ReShade, RenoDX, Luma Framework, RHI, LeShade, Valve, or Bazzite.
