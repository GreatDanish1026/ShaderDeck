import tempfile
import unittest
import zipfile
from pathlib import Path

from shaderdeck.reshade_channels import (
    ReShadeChannelError, ReShadeChannelService, parse_nightly_build,
)


class ReShadeChannelTests(unittest.TestCase):
    def test_parses_latest_commit_and_architecture_digests(self):
        digest = "a" * 64
        build = parse_nightly_build(
            {"workflow_runs": [{"id": 42, "head_sha": "1234567890abcdef"}]},
            {"artifacts": [
                {"name": "ReShade (64-bit)", "digest": f"sha256:{digest}"},
                {"name": "ReShade (32-bit)", "digest": f"sha256:{'b' * 64}"},
            ]},
        )
        self.assertEqual(build.release, "1234567890abcdef")
        self.assertEqual(build.label, "Nightly · 1234567")
        self.assertEqual(build.run_id, 42)
        self.assertEqual(build.digests[64], digest)

    def test_rejects_missing_successful_run(self):
        with self.assertRaises(ReShadeChannelError):
            parse_nightly_build({"workflow_runs": []}, {})

    def test_extracts_architecture_dll_from_nested_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "nightly.zip"
            with zipfile.ZipFile(archive, "w") as contents:
                contents.writestr("build/ReShade64.dll", b"nightly")
            destination = root / "ReShade64.dll"
            ReShadeChannelService().extract_dll(archive, 64, destination)
            self.assertEqual(destination.read_bytes(), b"nightly")


if __name__ == "__main__":
    unittest.main()
