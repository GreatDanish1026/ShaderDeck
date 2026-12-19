from __future__ import annotations

import hashlib
import json
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path


NIGHTLY_RUNS_API = (
    "https://api.github.com/repos/crosire/reshade/actions/workflows/build.yml/runs"
    "?branch=main&event=push&status=success&per_page=1"
)
NIGHTLY_ARTIFACTS_API = "https://api.github.com/repos/crosire/reshade/actions/runs/{run_id}/artifacts"
NIGHTLY_DOWNLOAD = (
    "https://nightly.link/crosire/reshade/workflows/build/main/"
    "ReShade%20%28{architecture}-bit%29.zip"
)


class ReShadeChannelError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class NightlyBuild:
    release: str
    label: str
    run_id: int
    digests: dict[int, str]


def parse_nightly_build(runs: object, artifacts: object) -> NightlyBuild:
    if not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs"), list):
        raise ReShadeChannelError("The ReShade nightly response was invalid")
    successful = runs["workflow_runs"]
    if not successful or not isinstance(successful[0], dict):
        raise ReShadeChannelError("No successful ReShade nightly build was found")
    run = successful[0]
    try:
        run_id = int(run["id"])
        commit = str(run["head_sha"])
    except (KeyError, TypeError, ValueError) as error:
        raise ReShadeChannelError("The ReShade nightly build identity was incomplete") from error
    if len(commit) < 7:
        raise ReShadeChannelError("The ReShade nightly commit was invalid")
    digests: dict[int, str] = {}
    values = artifacts.get("artifacts", []) if isinstance(artifacts, dict) else []
    for item in values:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", ""))
        architecture = 64 if "64-bit" in name else 32 if "32-bit" in name else None
        digest = str(item.get("digest", ""))
        if architecture and digest.startswith("sha256:") and len(digest) == 71:
            digests[architecture] = digest.removeprefix("sha256:")
    return NightlyBuild(commit, f"Nightly · {commit[:7]}", run_id, digests)


class ReShadeChannelService:
    @staticmethod
    def _request(url: str) -> urllib.request.Request:
        return urllib.request.Request(url, headers={"User-Agent": "ShaderDeck/0.2"})

    def latest_nightly(self) -> NightlyBuild:
        with urllib.request.urlopen(self._request(NIGHTLY_RUNS_API), timeout=20) as response:
            runs = json.loads(response.read())
        values = runs.get("workflow_runs", []) if isinstance(runs, dict) else []
        if not values or not isinstance(values[0], dict) or "id" not in values[0]:
            return parse_nightly_build(runs, {})
        url = NIGHTLY_ARTIFACTS_API.format(run_id=values[0]["id"])
        with urllib.request.urlopen(self._request(url), timeout=20) as response:
            artifacts = json.loads(response.read())
        return parse_nightly_build(runs, artifacts)

    def download_nightly(self, build: NightlyBuild, architecture: int, cache_dir: Path) -> Path:
        if architecture not in {32, 64}:
            raise ReShadeChannelError("Unsupported ReShade architecture")
        archive = cache_dir / f"ReShade-nightly-{build.release[:12]}-{architecture}.zip"
        if not archive.exists():
            archive.parent.mkdir(parents=True, exist_ok=True)
            temporary = archive.with_suffix(".part")
            try:
                url = NIGHTLY_DOWNLOAD.format(architecture=architecture)
                with urllib.request.urlopen(self._request(url), timeout=60) as response, temporary.open("wb") as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
                expected = build.digests.get(architecture)
                if expected and hashlib.sha256(temporary.read_bytes()).hexdigest() != expected:
                    raise ReShadeChannelError("The ReShade nightly archive failed SHA-256 verification")
                temporary.replace(archive)
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        if not zipfile.is_zipfile(archive):
            archive.unlink(missing_ok=True)
            raise ReShadeChannelError("The ReShade nightly download was not a valid ZIP archive")
        return archive

    def extract_dll(self, archive: Path, architecture: int, destination: Path) -> Path:
        wanted = f"ReShade{architecture}.dll"
        with zipfile.ZipFile(archive) as contents:
            member = next(
                (name for name in contents.namelist() if Path(name).name.casefold() == wanted.casefold()),
                None,
            )
            if not member:
                raise ReShadeChannelError(f"{wanted} was not found in the nightly build")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with contents.open(member) as source, destination.open("wb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
        return destination
