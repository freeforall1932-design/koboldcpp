"""Live FFmpeg proof for the template (owner-selected scope).

Finds a real ffmpeg (PATH → $FFMPEG_BIN → imageio-ffmpeg's bundled
binary) and actually runs the template's encode path on a synthetic
3-second clip: scale 2× with libx264, and the runbook's NVENC
preflight (``x264_nvenc`` requested → probed → libx264 fallback when
the probe fails, as it will on any machine without an NVIDIA
driver/GPU). Skipped — loudly, by name — only when no ffmpeg binary
exists at all; CI installs one (see the workflow) so this proof runs
in CI rather than silently skipping.

Nothing here downloads models, clones the upstream tool, or encodes a
user's video: the input is generated ``testsrc`` + sine, the same
probe shape the runbook itself uses (its §4.3 Cell 2 NVENC test).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from real_video_enhancer import cli  # noqa: E402
from real_video_enhancer import encode as enc  # noqa: E402

FFMPEG = enc.find_ffmpeg()
HAVE_FFMPEG = bool(FFMPEG and Path(FFMPEG).exists())


@unittest.skipUnless(HAVE_FFMPEG, f"no ffmpeg binary found (find_ffmpeg() -> {FFMPEG!r})")
class TestLiveEncode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_probe_reports_libx264(self):
        report = enc.probe_ffmpeg(FFMPEG)
        self.assertTrue(report["available"], report)
        self.assertTrue(report["encoders"]["libx264"], report["encoders"])

    def test_smoke_libx264_scales_640x360_to_1280x720(self):
        report = enc.smoke_encode(self.dir, ffmpeg=FFMPEG,
                                  video_preset="libx264", scale_factor=2)
        out = report["output"]
        self.assertEqual(report["effective_preset"], "libx264")
        self.assertEqual(report["ffmpeg_encoder"], "libx264")
        self.assertFalse(report["fell_back"])
        self.assertEqual((out["width"], out["height"]), (1280, 720))
        self.assertEqual(out["codec_name"], "h264")
        self.assertEqual(out.get("audio_codec"), "aac")
        self.assertGreater(out["size_bytes"], 0)
        self.assertGreater(report["input"]["size_bytes"], 0)
        self.assertTrue(Path(report["input"]["path"]).is_file())
        self.assertTrue(Path(out["path"]).is_file())

    def test_nvenc_request_probes_and_falls_back_without_gpu(self):
        report = enc.smoke_encode(self.dir, ffmpeg=FFMPEG,
                                  video_preset="x264_nvenc", scale_factor=2)
        out = report["output"]
        # Whatever this machine is, the report must be self-consistent:
        # NVENC kept iff the real probe passed; otherwise the runbook
        # fallback (libx264) must be what actually encoded the file.
        if report["nvenc_probe_ok"]:
            self.assertEqual(report["effective_preset"], "x264_nvenc")
            self.assertEqual(report["ffmpeg_encoder"], "h264_nvenc")
            self.assertFalse(report["fell_back"])
        else:
            self.assertEqual(report["effective_preset"], "libx264")
            self.assertEqual(report["ffmpeg_encoder"], "libx264")
            self.assertTrue(report["fell_back"])
            self.assertTrue(any("falling back" in w
                                for w in report["warnings"]))
        self.assertEqual((out["width"], out["height"]), (1280, 720))
        self.assertEqual(out["codec_name"], "h264")
        self.assertGreater(out["size_bytes"], 0)

    def test_smoke_via_cli(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            rc = cli.main(["smoke", "-o", str(self.dir),
                           "--ffmpeg", FFMPEG])
        self.assertEqual(rc, 0)
        report = json.loads(buffer.getvalue())
        self.assertEqual((report["output"]["width"],
                          report["output"]["height"]), (1280, 720))
        self.assertEqual(report["output"]["codec_name"], "h264")


if __name__ == "__main__":
    unittest.main()
