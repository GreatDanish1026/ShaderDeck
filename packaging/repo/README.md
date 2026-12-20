# ShaderDeck's Flatpak repository

https://greatdanish1026.github.io/ShaderDeck/ hosts a signed Flatpak repository with the latest stable release
(branch `stable`). Users who install from it get updates through Bazaar, GNOME Software, KDE Discover or
`flatpak update`, and ShaderDeck's own update banner stays off for them (remote `shaderdeck`,
`app_updates.REPO_REMOTE`).

## How it is published

`.github/workflows/flatpak-repo.yml` runs when a GitHub release is published (pre-releases are skipped), or by
hand (Actions › Flatpak repository › Run workflow, optionally with a tag). It builds
`packaging/io.github.GreatDanish1026.ShaderDeck.json` at the release tag in the `gnome-50` Flatpak container,
signs the repository, and deploys it to GitHub Pages together with:

- `index.html` (this folder): the landing page, with `icon.svg` and `screenshots/` from `data/`;
- `shaderdeck.flatpakref` (install the app and add the repository) and `shaderdeck.flatpakrepo` (add the
  repository only), with `@GPGKEY@` replaced by `shaderdeck.gpg` in base64.

Each run builds a fresh repository holding only that release. When the runtime moves to a new GNOME version,
change the container image (`gnome-50`) along with the manifest.

## Setup (done 2026-12-20)

- Settings › Pages › Source: GitHub Actions.
- The `github-pages` environment allows deployments from `main` and from tags matching `v*` (releases run
  from their tag).
- Secret `FLATPAK_GPG_PRIVATE_KEY`: the ASCII-armored private key, no passphrase.

## The signing key

`shaderdeck.gpg` is the public key, RSA 4096, fingerprint `C0AE F84F 2155 37D6 F8A5 7EA5 AF48 AA4B F031 3615`,
"ShaderDeck Flatpak repository". Its private half is in the GitHub secret and in the owner's GPG keyring on the
development machine (`gpg --list-secret-keys C0AEF84F215537D6F8A57EA5AF48AA4BF0313615`). Keep a copy somewhere
safe too, such as a password manager: `gpg --armor --export-secret-keys C0AEF84F…3615`.

Every installed copy trusts this key. Replacing it means every user has to re-add the repository, so only do
that if the key leaks. Then: generate a new key, update `shaderdeck.gpg` and the secret, publish, and tell users
to run `flatpak remote-delete shaderdeck` and install from the landing page again.

## Checking a build locally

Build into a repository signed with a throwaway key, serve it on `127.0.0.1`, and add it with
`FLATPAK_USER_DIR` set to a temporary folder, so the real Flatpak installation isn't touched. Flatpak Builder
runs sandboxed and can't see `/tmp`: put the folders under `~/.cache`, and create the repository's parent folder
first.
