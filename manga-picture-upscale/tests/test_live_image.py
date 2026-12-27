
"""Optional real-FFmpeg proofs; skipped when no external binary is available."""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from manga_picture_upscale import cli  # noqa: E402
from manga_picture_upscale.ffmpeg import find_ffmpeg, probe_output  # noqa: E402

FFMPEG = find_ffmpeg()
AVAILABLE = bool(FFMPEG and Path(FFMPEG).exists())


@unittest.skipUnless(AVAILABLE, "external FFmpeg is not installed")
class TestLiveImage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="manga-picture-upscale-live-test-")
        self.root = Path(self.tmp.name)
        self.input_dir = self.root / "input"
        self.input_dir.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def make_image(self, name, size, color="blue"):
        path = self.input_dir / name
        subprocess.run([
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}", "-frames:v", "1",
            str(path),
        ], check=True, capture_output=True)
        return path

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        self.assertEqual(rc, 0, err.getvalue())
        return out.getvalue()

    def test_single_verify_and_batch_cbz(self):
        first = self.make_image("001.png", "320x200")
        second = self.make_image("002.png", "320x200", "red")
        output = self.root / "single.png"
        self.run_cli(["image", "-i", str(first), "-o", str(output),
                      "--scale", "2", "--ffmpeg", FFMPEG, "--execute"])
        info = probe_output(FFMPEG, output)
        self.assertEqual((info["width"], info["height"]), (640, 400))
        self.run_cli(["verify", "-i", str(first), "-o", str(output),
                      "--scale", "2", "--ffmpeg", FFMPEG])
        batch = self.root / "batch"
        archive = self.root / "book.cbz"
        self.run_cli(["images", str(self.input_dir), "-o", str(batch), "--scale", "2",
                      "--ffmpeg", FFMPEG, "--archive", str(archive), "--execute"])
        self.assertTrue(archive.is_file())
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(zf.namelist(), ["001.png", "002.png"])
        self.assertTrue((batch / "report.json").is_file())

    def test_overlap_strip_has_exact_dimensions(self):
        source = self.make_image("strip.png", "320x2400", "green")
        output = self.root / "strip-out.png"
        self.run_cli(["image", "-i", str(source), "-o", str(output),
                      "--scale", "2", "--strip-height", "800", "--overlap", "64",
                      "--ffmpeg", FFMPEG, "--execute"])
        info = probe_output(FFMPEG, output)
        self.assertEqual((info["width"], info["height"]), (640, 4800))
        self.run_cli(["verify", "-i", str(source), "-o", str(output),
                      "--scale", "2", "--ffmpeg", FFMPEG])


if __name__ == "__main__":
    unittest.main()
