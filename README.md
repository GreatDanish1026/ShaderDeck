# ShaderDeck

ShaderDeck sets up HDR and post-processing mods for Windows games running on Linux through Proton or Wine.
Choose a game and it installs ReShade, the RenoDX or Luma mod made for that game, shader packs and other
tools, and sets the launch options they need in Steam, Heroic, Lutris or Bottles.

It is the Linux counterpart of [RHI](https://github.com/RankFTW/RHI) for Windows and uses RHI's per-game
compatibility data. ShaderDeck is a native GTK 4 / libadwaita app made for Bazzite and other gaming-focused
distributions, and it follows your desktop's theme.

> ReShade with add-on support, RenoDX and the other tools here are for **single-player** games. They can
> trigger anti-cheat. ShaderDeck warns you about games that use VAC and never tries to get around anti-cheat.

## Install

Get it from ShaderDeck's Flatpak repository, and Bazaar, GNOME Software or KDE Discover keep it up to date:

```bash
flatpak install --user https://greatdanish1026.github.io/ShaderDeck/shaderdeck.flatpakref
```

Or open [the repository's page](https://greatdanish1026.github.io/ShaderDeck/) and click **Install
ShaderDeck**. The GNOME runtime it needs comes from Flathub. Each
[GitHub release](https://github.com/GreatDanish1026/ShaderDeck/releases) also has a `ShaderDeck.flatpak`
file, but installs from that file don't update by themselves.

## Getting started

1. Open ShaderDeck. Your Steam, Heroic, Lutris and Bottles games show up on the left. Use **+** to add any
   other Windows `.exe`.
2. Pick a game. For a game with no mods yet, the setup card installs ReShade, the matching RenoDX add-on and
   the launch options in one step.
3. Start the game from your launcher as usual and press **Home** to open ReShade.

Heroic and Lutris only keep per-game settings after you've opened that game's settings once, so do that
before ShaderDeck sets launch options. Steam rewrites its settings when it exits: ShaderDeck can close
Steam for you and apply the options, and shows **Reverted** if Steam undoes them.

## What it installs

**Core mods**

- **ReShade**: Stable or Nightly, with full add-on support, 32- or 64-bit to match the game. ShaderDeck finds
  the game's graphics API from its files and RHI's data, and installs ReShade as `dxgi`, `d3d11`, `d3d10`,
  `d3d9` or `opengl32`. Windows Vulkan games get ReShade as a Vulkan layer (experimental).
- **RenoDX and Luma**: matched from their live catalogs, RHI's RenoDX database and a curated game list. If
  there's no game-specific mod, the generic Unreal, Unity or Source engine add-on is used, with per-game
  settings from RHI. Peak brightness is set for you, suggested from your display (KDE's setting or its
  EDID) and adjustable in Preferences › HDR.
- **Shader packs**: 27 curated collections in four groups (HDR, general, lighting and depth, retro and
  stylized), including Lilium's HDR shaders and Pumbo's AutoHDR. Packs that need another pack's headers
  install it as well.
- **ReShade add-ons**: the official ReShade add-on list plus RHI's extras (HDR metadata, RenoDX Upgrade,
  Effect Shader Toggler and its forks, screenshot tools and more), in the build that matches the game.
- **Frame limiters**: ReLimiter (v4 on NVIDIA, v3 otherwise) or Display Commander, one per game.

**Other tools**

- **REFramework** for RE Engine games (Resident Evil, Monster Hunter, Devil May Cry, Street Fighter 6…),
  installed before ReShade because those games need it.
- **OptiScaler**: stable or nightly builds, a "DLSS inputs" switch for AMD and Intel cards, and OptiPatcher
  for the games it supports. If ReShade is installed too, ShaderDeck sets it up to load through OptiScaler.
- **Ultimate ASI Loader** under a DLL name you choose. ReShade and OptiScaler can then load as `.asi`
  plugins, which leaves `dxgi.dll` free for other mods.
- **Neural rendering (experimental)**: DLSS 5 under Proton on RTX 40 and 50 series cards, through NapXDD's
  [DLSSNR Linux](https://github.com/NapXDD/addon-dlssnr-linux) add-on, for DirectX 12 games with DLSS.
  NVIDIA doesn't allow its model (`nvngx_dlssnr.dll`) to be redistributed, so ShaderDeck neither ships nor
  downloads it. Put your copy in your Downloads folder and it's picked up automatically, or choose the file.
  A game's own copy is used as it is.

**Launch options**

- The DLL overrides each mod needs, plus `PROTON_ENABLE_WAYLAND=1` and `PROTON_ENABLE_HDR=1`. Your existing
  options are kept, and removing mods puts the originals back exactly.
- Upscaler upgrades through GE-Proton for the cards in your computer: FSR 4 on AMD (`PROTON_FSR4_UPGRADE=1`)
  and the newest DLSS on NVIDIA (`PROTON_DLSS_UPGRADE=1`).

## Keeping things up to date

- **Update All** lists each game's updates (for example "6.4.0 → 6.5.1"), and you choose which to install.
  You can also have ShaderDeck install updates when it starts. Games that are running are skipped.
- **Undo last update**: before Update All changes a game, ShaderDeck saves a snapshot of it, so you can
  roll the update back from the game's Files section.
- **History**: a per-game log of everything installed, updated or removed.
- **ShaderDeck itself**: once a day ShaderDeck checks GitHub for a new release and shows a banner with
  the release notes. It never downloads or installs anything itself. Installs from ShaderDeck's Flatpak
  repository (or Flathub) leave this to your software center.

## Safety

- Every file ShaderDeck installs is checksummed. Files it replaces are backed up and restored on removal,
  and files you've edited are never deleted: the removal dialog lists any it leaves behind.
- Before overwriting files it doesn't manage, ShaderDeck asks. `.ini` settings files are backed up
  silently instead.
- Only the first mod in a game, RHI's warnings and real risks (such as a first Vulkan setup or a VAC game)
  ask for confirmation. Installs where RHI blocks a mod (for example the add-on ReShade in HELLDIVERS 2)
  are refused.
- **Verify and repair**, portable `.shaderdeck.zip` backups per game, reusable ReShade INI templates, and
  launching a game without its mods.
- Downloads use HTTPS only, and links from downloaded data open only web pages.

## Accounts (optional)

- **GitHub token** (Preferences): raises GitHub's limit from 60 to 5,000 requests an hour. Without one,
  ShaderDeck caches responses and uses sources that don't count against the limit, so most people won't
  need it.
- **Nexus Mods API key** (Preferences): with Premium, RenoDX add-ons hosted only on Nexus install directly.
  With a free account, ShaderDeck can handle Nexus's "Mod Manager Download" links (opt-in; turning it off
  gives the links back to your previous mod manager). Add-ons downloaded from Nexus or Discord in your
  browser are spotted in your Downloads folder and offered for install.

## Limitations

- Native Linux games can't use Windows ReShade.
- Vulkan support needs the game's prefix to exist: launch the game once first.
- Bottles keeps DLL overrides and environment variables per bottle, so options set for one game apply to
  the other programs in that bottle too.
- The upscaler upgrades need GE-Proton or a fork (Proton-EM, proton-cachyos); Valve's Proton ignores them.
- Some games can't be identified reliably; check their graphics API by hand if ReShade doesn't load.
- Vulkan, OptiScaler, the ASI Loader, neural rendering and Bottles support are newer and less tested than
  the core mods.

## Building and development

ShaderDeck needs Python 3.11+, GTK 4, libadwaita 1.8+ and PyGObject (all included in Bazzite).

```bash
./run.sh                                                    # run from the source tree
PYTHONPATH=src python3 -m unittest discover -s tests        # tests (PyYAML for the Lutris tests)
python3 tools/sandbox.py                                    # a test bed with fake games (see below)
```

`tools/sandbox.py` runs ShaderDeck with a fake home folder containing a small Lutris library and a Bottles
bottle, so you can try installs without touching real games. `--flatpak` runs the installed Flatpak
instead, `--reset` starts over, and `--checklist` prints a manual test checklist.

Build and install the Flatpak (GNOME 50 runtime):

```bash
flatpak install --user flathub org.gnome.Sdk//50 org.flatpak.Builder
flatpak run org.flatpak.Builder --user --install --force-clean build-dir \
    packaging/io.github.GreatDanish1026.ShaderDeck.json
flatpak run io.github.GreatDanish1026.ShaderDeck
```

The Flatpak can write to your home folder, `/run/media` and `/mnt`, because a mod manager has to write into
game folders. It also gets the Flatpak Steam, Heroic, Lutris and Bottles data folders, which
`--filesystem=home` doesn't include, and `org.freedesktop.Flatpak`, so it can see running games, close
Steam and start Bottles programs on the host.

### Where things are stored

- `~/.local/share/shaderdeck/` (Flatpak: `~/.var/app/io.github.GreatDanish1026.ShaderDeck/data/shaderdeck/`):
  install records (`installs.json`), launch-option records, settings, history and update snapshots.
- `~/.cache/shaderdeck/`: downloads and cached catalog responses.

### Project layout

- `src/shaderdeck/discovery.py`: game libraries (Steam, Heroic, Lutris, Bottles) and executable ranking
- `src/shaderdeck/installer.py`: installs, checksums, backups of replaced files and removal
- `src/shaderdeck/rules.py`, `manifest.py`, `catalog.py`, `updates.py`: RHI data, curated rules, mod
  matching and update checks
- `src/shaderdeck/shaders.py`, `addons.py`, `limiters.py`: shader packs, ReShade add-ons, frame limiters
- `src/shaderdeck/reframework.py`, `optiscaler.py`, `asi_loader.py`, `neural.py`: other tools
- `src/shaderdeck/vulkan.py`, `hdr.py`, `upscalers.py`, `anticheat.py`: Vulkan layer, peak brightness,
  Proton upscaler options, VAC detection
- `src/shaderdeck/launchers/`: Steam, Heroic, Lutris and Bottles launch options
- `src/shaderdeck/history.py`, `rollback.py`, `backups.py`: history, undoing updates, backups
- `src/shaderdeck/net.py`, `nexus.py`, `app_updates.py`: cached HTTPS, Nexus Mods, ShaderDeck's own updates
- `src/shaderdeck/status.py`: what every row shows, without GTK (unit-tested)
- `src/shaderdeck/ui/`: the interface (window, library, game page, one module per section)
- `tests/`, `tools/sandbox.py`, `packaging/`, `data/`

## Credits

ShaderDeck installs [ReShade](https://reshade.me) by crosire, [RenoDX](https://github.com/clshortfuse/renodx),
[Luma](https://github.com/Filoppi/Luma-Framework) and the community shader packs and add-ons, each
downloaded from its own source.

Per-game compatibility data comes from [RHI](https://github.com/RankFTW/RHI) by RankFTW: its game manifest
(GPL-3.0, bundled) and the RenoDX databases made by Scrungus in
[rhi-repo](https://github.com/RankFTW/rhi-repo) (downloaded, not bundled). ShaderDeck reads them as
published, so corrections belong upstream. Thanks to RankFTW, Scrungus and RHI's testers.

Neural rendering uses [DLSSNR Linux](https://github.com/NapXDD/addon-dlssnr-linux) by NapXDD (GPL-3.0).

ShaderDeck is licensed under the GPL-3.0-or-later. It isn't affiliated with NVIDIA, ReShade, RenoDX, Luma,
RHI, Valve, Nexus Mods or Bazzite.
