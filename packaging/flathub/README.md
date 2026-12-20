# Submitting ShaderDeck to Flathub

`io.github.GreatDanish1026.ShaderDeck.json` here is the manifest for Flathub. It is the same as
`packaging/io.github.GreatDanish1026.ShaderDeck.json` except that ShaderDeck is built from a tagged commit
of this repository instead of the local folder. After Flathub accepts the app, this file lives in
`github.com/flathub/io.github.GreatDanish1026.ShaderDeck`, and each release only updates `tag` and `commit`
there.

## Before submitting

1. Release the version to submit: bump `__version__` and `pyproject.toml`, add its `<release>` to the
   metainfo, merge, tag, push the tag (see "Release steps" in `CLAUDE.md`). It must be a full release, not a
   pre-release, and its metainfo must contain the screenshots (anything after v0.3.0 does).
2. Set `tag` and `commit` in the manifest to that tag and its full commit hash
   (`git rev-parse v1.0.0^{commit}`).
3. Build and lint as Flathub does:

   ```bash
   mkdir -p ~/.cache/shaderdeck-flathub && cp io.github.GreatDanish1026.ShaderDeck.json ~/.cache/shaderdeck-flathub/
   cd ~/.cache/shaderdeck-flathub
   flatpak run --command=flatpak-builder-lint org.flatpak.Builder manifest io.github.GreatDanish1026.ShaderDeck.json
   flatpak run org.flatpak.Builder --user --force-clean --repo=repo \
       --mirror-screenshots-url=https://dl.flathub.org/media/ builddir io.github.GreatDanish1026.ShaderDeck.json
   ostree commit --repo=repo --canonical-permissions --branch=screenshots/x86_64 builddir/files/share/app-info/media
   flatpak run --command=flatpak-builder-lint org.flatpak.Builder repo repo
   ```

   The only remaining warnings should be `finish-args-flatpak-spawn-access` (see below) and, if the
   manifest is still on GNOME 50, `runtime-update-available`.

## Submitting

1. Fork `github.com/flathub/flathub` with "Copy the master branch only" unticked.
2. `git clone --branch=new-pr git@github.com:<you>/flathub.git`, then `git checkout -b add-shaderdeck`.
3. Copy in `io.github.GreatDanish1026.ShaderDeck.json`, commit, push.
4. Open a pull request against **`new-pr`** (not `master`) titled
   `Add io.github.GreatDanish1026.ShaderDeck`, and fill in the template. Paste the permission explanation
   below into it.
5. The bot builds it (`bot, build` in a comment re-runs it). Fix problems by pushing to the same branch;
   don't close and reopen the pull request.

## Permission explanation (for the pull request)

ShaderDeck installs ReShade and other mods into the folders of Windows games run through Steam, Heroic,
Lutris and Bottles, and edits those launchers' per-game launch options.

- `--filesystem=home`, `/run/media`, `/mnt`: game libraries can be anywhere, often on other drives. Files
  are written into game folders and Wine prefixes, and launcher configs (`localconfig.vdf`,
  `GamesConfig/*.json`, `lutris/games/*.yml`, `bottle.yml`) are edited.
- `--filesystem=~/.var/app/<launcher>` (Steam, Heroic, Lutris, Bottles): the same for the Flatpak versions
  of those launchers, which `home` doesn't include.
- `--talk-name=org.freedesktop.Flatpak`, used through `flatpak-spawn --host` for:
  1. checking which games and launchers are running (`ps`): files of a running game are never replaced,
     and Steam reverts its settings file if it's edited while Steam runs. The sandbox's PID namespace
     hides host processes, and no portal reports them;
  2. closing Steam (`steam -shutdown`) when the user chooses "Close Steam and Apply";
  3. starting a Bottles program (`bottles-cli run`), which has no URI scheme (Steam, Heroic and Lutris
     games start through their `steam://`, `heroic://` and `lutris:` links instead);
  4. `flatpak info --show-origin` for its own app ID, so a Flathub install leaves update notices to the
     software center.

  Every command is fixed in the code (`src/shaderdeck/host.py`, `safe_launch.py`, `launchers/__init__.py`,
  `app_updates.py`) and run as an argument list, never through a shell. Only game identifiers read from
  the launchers' own files are passed as arguments.
- `--share=network`: downloads mods from GitHub, Nexus Mods and the projects' own sites.
- `--device=dri`: GTK 4 rendering.
