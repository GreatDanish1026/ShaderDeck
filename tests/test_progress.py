import io
import threading
import unittest

from shaderdeck import progress


class _Response(io.BytesIO):
    def __init__(self, data: bytes, length: str | None):
        super().__init__(data)
        self.headers = {"Content-Length": length} if length else {}


class ProgressTests(unittest.TestCase):
    def test_text(self):
        self.assertEqual(progress.download_text("OptiScaler", 34_400_000, 70_418_897), "Downloading OptiScaler… 34 of 70 MB")
        self.assertEqual(progress.download_text("ReShade", 400_000, 5_700_000), "Downloading ReShade… 0.4 of 5.7 MB")
        self.assertEqual(progress.download_text("REFramework", 2_000_000, 0), "Downloading REFramework… 2.0 MB")

    def test_download_reports_only_to_its_own_thread(self):
        seen, other = [], []
        output = io.BytesIO()
        with progress.reporting(seen.append):
            worker = threading.Thread(target=lambda: progress.report("elsewhere"))
            worker.start(); worker.join()
            progress.download(_Response(b"x" * 600_000, "600000"), output, "ASI Loader")
        progress.report("after")
        self.assertEqual(output.getvalue(), b"x" * 600_000)
        self.assertEqual(seen[0], "Downloading ASI Loader…")
        self.assertEqual(seen[-1], "Downloading ASI Loader… 0.6 of 0.6 MB")
        self.assertNotIn("elsewhere", seen)
        self.assertNotIn("after", seen)
