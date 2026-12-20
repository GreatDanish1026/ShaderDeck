# ShaderDeck

ShaderDeck is a native Linux mod manager for HDR and post-processing in Windows games: pick a game and it installs ReShade, the matching RenoDX or Luma mod, shader packs and the launch options they need.

The application is designed for Bazzite and other gaming-focused Linux distributions. Its GTK 4/libadwaita interface follows the desktop theme and does not need an embedded browser runtime.

## Features

- **One-step HDR setup.** For an unmodded game, one button installs the latest full-add-on ReShade, the matching RenoDX add-on (or a generic Unreal, Unity or Source engine add-on) and the launcher's launch options.
- **Game discovery** for Steam (native and Flatpak, every library folder), Heroic (Epic, GOG, Amazon), Lutris and Bottles (native and Flatpak), plus any Windows `.exe` you add. A full scan takes well under a second.
- **ReShade** Stable or Nightly, 32- or 64-bit from the executable's PE header, as `dxgi`, `d3d11`, `d3d10`, `d3d9` or `opengl32`. The graphics API is detected from the executable and engine DLLs, and curated rules can override it.
- **Vulkan (experimental).** Windows Vulkan games get ReShade as a Vulkan layer: the official Khronos loader beside the game, the layer manifest, and an implicit-layer entry in the Wine prefix registry. The registry is edited as text, so Wine is never run against a Proton prefix.
- **RenoDX and Luma** matched from their live catalogs, RHI's RenoDX database and a curated, schema-validated game manifest. Add-ons hosted on Nexus Mods or Discord open in your browser, and ShaderDeck spots the finished download in your Downloads folder and offers to install it.
- **Per-game compatibility data from [RHI](https://github.com/RankFTW/RHI).** Warnings before installs RHI's testers advise against (for example RenoDX in games with well-tuned native HDR), notes and links for each mod, the right install folder and graphics API for games that need one, per-game UE-Extended and Unity settings for RenoDX, and launchers and tools hidden from the library. RHI's manifest ships with ShaderDeck; everything refreshes from GitHub and is cached for offline use.
- **Shader packs.** 27 curated collections in four groups (HDR, general, lighting and depth, retro), including Lilium's HDR shaders and Pumbo's AutoHDR. Each installs into its own folder beside ReShade and updates from its repository. Packs that use another pack's headers bring it along. Only the official repository provides the shared `ReShade.fxh` headers.
- **Updates you can review and undo.** Update All lists each game's updates with the installed and new versions, and you pick which to install (or let ShaderDeck install them when it starts). Before updating a game it keeps a snapshot, so the game's Files section can undo the last update, and a per-game history records everything ShaderDeck installed, updated or removed. ShaderDeck also tells you when a newer version of itself is out (once a day, from its GitHub releases; Flathub installs leave this to your software center), and never updates itself behind your back.
- **Nexus Mods.** Add your personal API key in Preferences. With Premium, RenoDX add-ons that are only on Nexus install directly; with a free account, ShaderDeck can open the site's "Mod Manager Download" links (opt-in, and it hands them back to your previous mod manager when turned off).
- **ReShade add-ons** from ReShade's official add-on list, plus extras that RHI offers: AutoHDR, HDR metadata, RenoDX Upgrade, Effect Shader Toggler (REST) and its forks, screenshot tools and more. Builds match the game's bitness, effect files go in their own folder, and add-ons update with everything else.
- **Neural rendering (experimental).** DLSS 5 neural rendering under Proton on RTX 40 and 50 series cards, through NapXDD's [DLSSNR Linux](https://github.com/NapXDD/addon-dlssnr-linux) ReShade add-on, which works where RHI's Windows methods fail under Proton. It runs on the game's own DLSS in DirectX 12 games. NVIDIA's model (`nvngx_dlssnr.dll`) isn't published for redistribution, so you choose a copy you have (a game's own copy is used as it is). ShaderDeck also turns on Proton's NVAPI in the launch options.
- **Frame limiters.** ReLimiter (v4 on NVIDIA, v3 otherwise) or Display Commander as ReShade add-ons, one per game.
- **Other tools.** REFramework for RE Engine games (installed before ReShade, as those games need), OptiScaler (stable or nightly builds, DLSS inputs on AMD and Intel, and OptiPatcher for games it supports), and the Ultimate ASI Loader under a DLL name you pick. ReShade and OptiScaler can also load as `.asi` plugins through the ASI Loader, which leaves `dxgi.dll` free for other mods.
- **Upscaler upgrades** through GE-Proton launch options: FSR 4 on AMD RDNA 3/4 (`PROTON_FSR4_UPGRADE=1`) and the newest DLSS on NVIDIA (`PROTON_DLSS_UPGRADE=1`), offered for the GPUs in your computer.
- **Launch options** for Steam, Heroic, Lutris and Bottles: the DLL override plus `PROTON_ENABLE_WAYLAND=1` and `PROTON_ENABLE_HDR=1`, keeping your existing options. Steam rewrites its config when it exits, so ShaderDeck offers to close Steam first and lets you re-apply options Steam reverted.
- **Safety.** Every managed file is checksummed, replaced files are backed up and restored, and modified files are never deleted. Launcher settings changed outside ShaderDeck are left untouched.
- **Maintenance.** Verify and repair, portable `.shaderdeck.zip` backups, reusable ReShade INI templates, RenoDX peak brightness, launching a game without mods, and a guarded Update All across every managed game.
- **Drag and drop** for INI templates, RenoDX add-ons, backups and game executables.
- **Gentle on GitHub.** Responses are cached and revalidated with ETags, the last good copy is used offline, and an optional GitHub token in Preferences raises the API limit from 60 to 5,000 requests an hour.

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

## Build the Flatpak

```bash
flatpak install --user flathub org.gnome.Sdk//50 org.flatpak.Builder
flatpak run org.flatpak.Builder --user --install --force-clean build-dir packaging/io.github.GreatDanish1026.ShaderDeck.json
flatpak run io.github.GreatDanish1026.ShaderDeck
```

The sandbox can write to your home folder and removable drives, because a mod manager has to write into game folders. It also gets the Flatpak Steam, Heroic, Lutris and Bottles data folders, which `--filesystem=home` does not include, and `org.freedesktop.Flatpak` so it can see running games and close Steam on the host. On first run it copies existing records from `~/.local/share/shaderdeck`.

## Safety model

ReShade with full add-on support and RenoDX should be treated as single-player mods. They can trigger anti-cheat systems. ShaderDeck warns before every install and does not attempt to bypass anti-cheat.

Install state is stored in `$XDG_DATA_HOME/shaderdeck/installs.json`, launch-option state in `launch-options.json`, and downloads are cached under `$XDG_CACHE_HOME/shaderdeck`. If a managed file was modified after installation, removal leaves it in place rather than deleting user data. Steam launch-option management is similarly conservative: external changes must be reconciled manually before ShaderDeck will update or restore the value.

Portable backups contain only ShaderDeck-managed files beneath the selected game directory or its Proton/Wine prefix, plus component version metadata. Steam launch options and unrelated game files are intentionally excluded.

## Current limitations

- Vulkan support is experimental and needs the game's Wine prefix to exist (launch the game once first).
- Games with ambiguous renderer evidence still need the graphics API checked by hand.
- Native Linux games can't use Windows ReShade.
- Bottles keeps DLL overrides and environment variables per bottle, so launch options set for one game also apply to the other programs in its bottle.
- Heroic and Lutris must have saved settings for a game (open its settings once) before launch options can be managed.
- The upscaler upgrades need GE-Proton (or a fork such as Proton-EM or proton-cachyos); Valve's Proton ignores them.

## Project layout

- `src/shaderdeck/discovery.py`: game libraries, single-pass directory scans and executable ranking
- `src/shaderdeck/installer.py`: downloads, installs, verification, backups of replaced files and removal
- `src/shaderdeck/vulkan.py`: Khronos loader download and prefix registry layer entries
- `src/shaderdeck/shaders.py`: curated shader packs and per-pack installs
- `src/shaderdeck/history.py`, `rollback.py`: per-game change history and undoing the last update
- `src/shaderdeck/nexus.py`: Nexus Mods API (personal key) and nxm:// links
- `src/shaderdeck/addons.py`: ReShade add-on catalog (official list plus extras) and installs
- `src/shaderdeck/app_updates.py`: checks for a newer ShaderDeck
- `src/shaderdeck/neural.py`: DLSS 5 neural rendering (DLSSNR Linux add-on, model checks)
- `src/shaderdeck/launchers/`: Steam (VDF), Heroic (JSON) and Lutris (YAML) launch options
- `src/shaderdeck/status.py`: what each component shows, computed without GTK
- `src/shaderdeck/downloads.py`: recognizing add-ons downloaded from Nexus Mods or Discord
- `src/shaderdeck/catalog.py`, `manifest.py`, `api_detection.py`, `updates.py`: matching, curated rules, renderer detection and updates
- `src/shaderdeck/rules.py`: RHI's compatibility data (RHI manifest bundled in `resources/rhi-manifest.json`; the RenoDX databases are downloaded and cached)
- `src/shaderdeck/net.py`, `settings.py`: cached HTTP with ETags and the optional GitHub token
- `src/shaderdeck/backups.py`, `safe_launch.py`, `ini_templates.py`, `drop_imports.py`: maintenance features
- `src/shaderdeck/host.py`: host processes and commands, also from inside Flatpak
- `src/shaderdeck/ui/`: GTK 4 / libadwaita interface (window, library, game page, one module per section)
- `tests/`: unit tests that need only the standard library (PyYAML for Lutris tests)

## Data sources and credits

ShaderDeck uses the official ReShade downloads and the public RenoDX and Luma Framework catalogs.

Per-game compatibility data comes from [RHI](https://github.com/RankFTW/RHI) by RankFTW, the Windows tool that ShaderDeck brings to Linux: its game manifest (GPL-3.0, like ShaderDeck), and the RenoDX databases (named mods, UE-Extended, Unity and Source games) made by Scrungus and published in [rhi-repo](https://github.com/RankFTW/rhi-repo). ShaderDeck reads them as published, so corrections belong upstream. Thank you to RankFTW, Scrungus and RHI's testers.

Neural rendering uses [DLSSNR Linux](https://github.com/NapXDD/addon-dlssnr-linux) by NapXDD (GPL-3.0), downloaded from its releases. ShaderDeck doesn't download or ship NVIDIA's model.

ShaderDeck is not affiliated with NVIDIA, ReShade, RenoDX, Luma Framework, RHI, LeShade, Valve, or Bazzite.
