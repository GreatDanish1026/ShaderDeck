#!/usr/bin/env python3
"""Try ShaderDeck on fake games without touching your real games, prefixes or launcher settings.

    ./tools/sandbox.py             run from source (like ./run.sh)
    ./tools/sandbox.py --flatpak   run the installed Flatpak instead
    ./tools/sandbox.py --reset     start over with fresh fake games
    ./tools/sandbox.py --checklist print what to try, and the checks only a real game can do

Everything lives in one folder (default ~/.cache/shaderdeck-sandbox). ShaderDeck runs with HOME pointed
at it, so it sees a fake Lutris library and bottle instead of your Steam, Heroic and Lutris games, and every
install, backup and launch option lands inside that folder. Downloads (ReShade, RenoDX, OptiScaler…)
are real. Don't press Play: the fake games are not in your real Lutris or Bottles.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
APP_ID = "io.github.GreatDanish1026.ShaderDeck"
DEFAULT_ROOT = Path.home() / ".cache" / "shaderdeck-sandbox"

# (name, folder, executable inside the folder, bits, extra files: path → content)
GAMES = [
    ("Sandbox DX11 Game", "DX11 Game", "Game.exe", 64, {}),
    ("Sandbox Unreal Game", "Unreal Game", "Project/Binaries/Win64/Project-Win64-Shipping.exe", 64,
     {"Engine/Binaries/ThirdParty/readme.txt": b"", "Project/Content/Paks/Project.pak": b""}),
    ("Sandbox Unity Game", "Unity Game", "UnityGame.exe", 64, {"UnityPlayer.dll": None, "UnityGame_Data/app.info": b""}),
    ("Sandbox RE Engine Game", "RE Engine Game", "re_game.exe", 64, {"re_chunk_000.pak": b""}),
    ("Sandbox Game With Its Own version.dll", "Own DLL Game", "Game.exe", 64,
     {"version.dll": b"MZ this stands for a DLL the game ships with"}),
    ("Sandbox 32-bit Game", "Old Game", "OldGame.exe", 32, {}),
    # Real names, so RHI's compatibility data applies (warnings, reserved DLL names, blocked installs).
    ("Cyberpunk 2077", "Cyberpunk 2077", "bin/x64/Cyberpunk2077.exe", 64, {}),
    ("HELLDIVERS™ 2", "Helldivers 2", "bin/helldivers2.exe", 64, {}),
]

CHECKLIST = """\
WHAT TO TRY IN THE SANDBOX (nothing here touches your real games)

Every game
  [ ] The page opens without errors; badges, buttons and subtitles make sense.
  [ ] Lutris launch options: Apply, then Restore. Watch the override list change
      as you install and remove DLL mods (REFramework, ASI Loader, OptiScaler).

Sandbox DX11 Game
  [ ] One-step setup installs ReShade and the launch options.
  [ ] Shader packs install and remove.
  [ ] Frame limiter: install ReLimiter, switch to Display Commander, remove.
  [ ] OptiScaler on top of ReShade: the ReShade row should say "ReShade64.dll,
      loaded by OptiScaler"; removing OptiScaler puts ReShade back on dxgi.dll.
  [ ] OptiScaler "DLSS inputs" switch, and Rename to winmm.dll.
  [ ] OptiScaler Build: switch to Nightly ("Switch build"), then back to Stable.
  [ ] OptiPatcher switch on and off (plugins/OptiPatcher.asi, or OptiScaler/plugins/ on Nightly).
  [ ] ASI Loader as version.dll, then OptiScaler "Install as" OptiScaler.asi: ReShade stays on dxgi.dll.
  [ ] ReShade Graphics API "Any, through the ASI Loader" (needs the ASI Loader): reshade.asi.
  [ ] Launch: FSR 4 upgrade / DLSS upgrade switches (one per GPU you have) ask for an Update.
  [ ] "Remove all mods" leaves only Game.exe.

Sandbox Unreal Game / Sandbox Unity Game
  [ ] RenoDX offers the generic engine add-on, and "Game settings" explains what it writes.

Sandbox RE Engine Game
  [ ] REFramework is offered first; installing ReShade installs REFramework too.
  [ ] Removing ReShade keeps REFramework.

Sandbox Game With Its Own version.dll
  [ ] ASI Loader as version.dll asks first, then keeps the game's file as versionHooked.dll.
  [ ] Rename to winmm.dll gives the game its version.dll back.

Sandbox 32-bit Game
  [ ] OptiScaler is hidden; ReShade/limiters use 32-bit files.

Cyberpunk 2077 / HELLDIVERS 2 (RHI compatibility data)
  [ ] Cyberpunk: RenoDX shows RHI's warning and asks before "Install Anyway";
      ASI Loader hides version.dll and winmm.dll (kept for CET and RED4ext).
  [ ] HELLDIVERS 2: installs are blocked with RHI's explanation.

Sandbox Bottles Game / Sandbox Bottles Tool (one bottle, "Sandbox Bottle")
  [ ] Both appear with a "Bottles" store; the game page finds Game.exe and the install folder.
  [ ] Bottles launch options: Configure says they apply to every program in the bottle.
      Configure both, Restore one: the other stays "Configured"; Restore it too and
      home/.local/share/bottles/bottles/Sandbox Bottle/bottle.yml is back as it was.

Sandbox DX11 Game, after ReShade
  [ ] Shader packs: four groups; installing METEOR also installs iMMERSE, whose trash button
      is then disabled ("METEOR uses these files") until METEOR is removed.
  [ ] ReShade add-ons: installing REST, then a REST fork, shows "Switch" and replaces it.
      Sandbox 32-bit Game: 64-bit-only add-ons show a disabled "64-bit only" button.

  [ ] Neural rendering (NVIDIA computers): "Not available" until ReShade is installed as
      dxgi.dll; Choose File… refuses a small DLL; with a model chosen, Install asks once
      (experimental) and the launch options then ask for an update to turn on NVAPI.

Updates (Sandbox DX11 Game)
  [ ] Files › History lists what ShaderDeck installed, with "Update All" where that applies.
  [ ] Files › Undo last update (shown after an update): Undo Update puts the previous files back
      and the row disappears; changing anything else in the game first also hides it.
  [ ] Update All (when updates are listed): each game has its own group with installed → new
      versions; unticking one leaves it in the banner afterwards.

Elsewhere
  [ ] Preferences (Ctrl+,): adding and removing a GitHub token.
  [ ] Preferences › Nexus Mods: a wrong key is refused; a real one shows your account and
      whether it is Premium. (The link switch is off here: it needs the installed app.)
  [ ] Update All with nothing to update; Browse Mods; keyboard shortcuts (Ctrl+?).
  [ ] Resize the window narrow and wide.

CHECKS THAT NEED A REAL GAME (run ShaderDeck normally; these change the game folder)
  [ ] Resident Evil 3: REFramework + ReShade. In game, REFramework's menu (Insert) and
      ReShade's banner both appear.
  [ ] A DX11/DX12 game: ReLimiter (NVIDIA) or Display Commander caps the frame rate.
  [ ] A game with an .asi plugin: the ASI Loader loads it (most plugins write a log).
  [ ] A DLSS/FSR game: OptiScaler's menu opens with Insert, and its upscaler takes effect.
      Note which GPU the game ran on (you have AMD and NVIDIA); with ReShade installed too,
      both overlays appear.
  [ ] FSR 4 upgrade with GE-Proton in a game with FSR 3.1: the game (or OptiScaler) shows FSR 4.
  [ ] ReShade as reshade.asi through the ASI Loader: ReShade's banner appears.
  [ ] A ReShade add-on (AutoHDR, HDR Metadata): it shows in ReShade's Add-ons tab.
  [ ] Nexus: a game whose RenoDX add-on is only on Nexus Mods. Premium: Install downloads and
      installs it. Free: turn on "Open Mod Manager Download links", click Open on Nexus Mods,
      then Mod Manager Download: ShaderDeck downloads it and asks to install. Turn the switch
      off again and check the link opens your previous mod manager (or nothing) once more.
  [ ] Neural rendering in a DX12 game with DLSS (ProtonDB Gold or better), with the tested
      model: turn on DLSS in game, open ReShade › Add-ons › DLSSNR Linux; F10 toggles it.
      ReShade.log has "nr-fwd:" lines. Try Valve's Proton and GE-Proton.
  [ ] Removing each of these restores the game folder (compare with Steam's "Verify
      integrity of game files", which should find nothing to fix).
"""


def pe_file(path: Path, bits: int) -> None:
    """A minimal Windows executable header, enough for ShaderDeck's checks."""
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, 0x8664 if bits == 64 else 0x14C)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(data))


def create(root: Path) -> None:
    home = root / "home"
    games_dir = root / "games"
    lutris = home / ".local/share/lutris"
    (lutris / "games").mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(lutris / "pga.db")
    database.execute("CREATE TABLE IF NOT EXISTS games (id INTEGER PRIMARY KEY, name TEXT, slug TEXT, "
                     "directory TEXT, exe TEXT, runner TEXT, configpath TEXT, installed INTEGER)")
    for number, (name, folder, exe, bits, extras) in enumerate(GAMES, start=1):
        directory = games_dir / folder
        pe_file(directory / exe, bits)
        for relative, content in extras.items():
            target = directory / relative
            if content is None:
                pe_file(target, bits)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        slug = folder.lower().replace(" ", "-")
        config = f"{slug}-{number}"
        (lutris / "games" / f"{config}.yml").write_text(
            f"game:\n  exe: {directory / exe}\n  prefix: {root / 'prefixes' / slug}\n"
            f"wine:\n  version: ge-proton\n"
        )
        database.execute("INSERT OR REPLACE INTO games VALUES (?, ?, ?, ?, ?, 'wine', ?, 1)",
                         (number, name, slug, str(directory), str(directory / exe), config))
    database.commit()
    database.close()
    create_bottle(root)
    (root / "CHECKLIST.txt").write_text(CHECKLIST)


BOTTLE_GAMES = [  # (program id, name, path inside the bottle)
    ("sandbox-1", "Sandbox Bottles Game", "drive_c/Program Files/Bottles Game/bin/Game.exe"),
    ("sandbox-2", "Sandbox Bottles Tool", "drive_c/Program Files/Bottles Tool/Tool.exe"),
]


def create_bottle(root: Path) -> None:
    """A fake Bottles bottle with two programs, to try per-bottle launch options."""
    bottle = root / "home/.local/share/bottles/bottles/Sandbox Bottle"
    lines = ["Name: Sandbox Bottle", "Arch: win64", "Runner: soda-sandbox", "DLL_Overrides: {}",
             "Environment_Variables:", "  DXVK_HUD: fps", "External_Programs:"]
    for program_id, name, relative in BOTTLE_GAMES:
        pe_file(bottle / relative, 64)
        lines += [f"  {program_id}:", f"    id: {program_id}", f"    name: {name}",
                  f"    executable: {Path(relative).name}", f"    folder: {(bottle / relative).parent}",
                  f"    path: {bottle / relative}", "    arguments: ''"]
    (bottle / "bottle.yml").write_text("\n".join(lines) + "\n")


def environment(root: Path) -> dict[str, str]:
    home = root / "home"
    return {
        "SHADERDECK_SANDBOX": "1",
        # Flatpak replaces the XDG_* variables below with its own folders, so ShaderDeck's data and
        # cache are also named explicitly.
        "SHADERDECK_DATA_DIR": str(home / ".local/share/shaderdeck"),
        "SHADERDECK_CACHE_DIR": str(home / ".cache/shaderdeck"),
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local/state"),
        # No real GitHub token in the sandbox: export one here to test with it.
        "SHADERDECK_GITHUB_TOKEN": os.environ.get("SHADERDECK_SANDBOX_TOKEN", ""),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--flatpak", action="store_true", help=f"run the installed Flatpak ({APP_ID})")
    parser.add_argument("--reset", action="store_true", help="delete the sandbox and create fresh fake games")
    parser.add_argument("--checklist", action="store_true", help="print the test checklist and exit")
    parser.add_argument("--dir", type=Path, default=DEFAULT_ROOT, help=f"sandbox folder (default {DEFAULT_ROOT})")
    args = parser.parse_args()

    if args.checklist:
        print(CHECKLIST)
        return 0
    root = args.dir.expanduser().resolve()
    if root == Path.home().resolve() or root in Path.home().resolve().parents:
        parser.error("the sandbox folder must be a new folder of its own")
    if args.reset and root.exists():
        if not (root / "CHECKLIST.txt").exists():
            parser.error(f"{root} doesn't look like a ShaderDeck sandbox; not deleting it")
        shutil.rmtree(root)
    if not (root / "home/.local/share/lutris/pga.db").exists():
        create(root)
        print(f"Created {len(GAMES) + len(BOTTLE_GAMES)} fake games in {root / 'games'} and a fake bottle", flush=True)
    elif not (root / "home/.local/share/bottles").exists():
        create_bottle(root)  # sandboxes made before Bottles support
        (root / "CHECKLIST.txt").write_text(CHECKLIST)
    print(f"Sandbox: {root}\nChecklist: {root / 'CHECKLIST.txt'} (or --checklist)\n"
          "Don't press Play: the fake games aren't in your real Lutris or Bottles.", flush=True)

    env = environment(root)
    if args.flatpak:
        command = ["flatpak", "run", f"--filesystem={root}"]
        command += [f"--env={key}={value}" for key, value in env.items()]
        command.append(APP_ID)
        return subprocess.call(command)
    child = {**os.environ, **env, "PYTHONPATH": str(PROJECT / "src")}
    return subprocess.call([sys.executable, "-m", "shaderdeck"], env=child, cwd=PROJECT)


if __name__ == "__main__":
    sys.exit(main())
