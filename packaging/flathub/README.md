# Flathub

ShaderDeck isn't on Flathub yet. Flathub's [Generative AI policy](https://docs.flathub.org/docs/for-app-authors/requirements#generative-ai-policy)
decides how a submission has to be made:

- The Flathub manifest must not contain AI-generated or AI-assisted content, even if that is disclosed. Write it
  by hand. `packaging/io.github.GreatDanish1026.ShaderDeck.json` (the local build) must not be copied into a
  submission, and the Flathub version must build from a tagged commit (`"type": "git"` with `tag` and `commit`),
  not the local folder.
- AI tools must not open or automate the submission pull request, or write its description, comments or
  replies.
- Other AI-generated material in the app (code, documentation) must be disclosed in the pull request, naming the
  affected parts and roughly how much.
- Flathub generally doesn't accept apps with a very short development history; build one up with commits and
  releases first.

What's ready in this repository: store screenshots and captions, brand colors and the store description in
`data/io.github.GreatDanish1026.ShaderDeck.metainfo.xml`, and full (non-pre-release) GitHub releases.

## What the permissions are used for

Background for writing your own explanation; don't paste this text into the submission.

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
