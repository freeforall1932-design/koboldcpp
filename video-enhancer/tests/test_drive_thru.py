"""Drive-thru tests: upload → process → poll → download (slot host).

The flow under test is the literal drive-thru: a multipart POST with a
file + validated enum fields only, a queued job executed by the slot's
single worker, progress/state polling, and the processed file back
over GET. Live classes need a real ffmpeg (skipped only when none
exists anywhere, like the other live tests); validation/413/auth
behaviour is pinned without one.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_enhancer import drive as drive_mod  # noqa: E402
from video_enhancer import encode as enc  # noqa: E402
from video_enhancer.server import VideoEnhancerSlot  # noqa: E402

FFMPEG = enc.find_ffmpeg()
HAVE_FFMPEG = bool(FFMPEG and Path(FFMPEG).exists())
BOUNDARY = "----RveTestBoundary7f3a"


def multipart_body(fields: dict, filename: str | None, data: bytes) -> bytes:
    parts = []
    for key, value in fields.items():
        parts.append(
            f"--{BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{value}\r\n".encode())
    if filename is not None:
        parts.append(
            f"--{BOUNDARY}\r\n"
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode()
            + data + b"\r\n")
    parts.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(parts)


class TestParseMultipartChunking(unittest.TestCase):
    def test_write_failure_reports_the_real_error(self):
        # The mmap view is released in a finally block; otherwise the
        # outer data.close() would raise BufferError and hide this.
        payload = b"x" * 1024
        body = multipart_body({}, "clip.mp4", payload)
        missing_dir = Path(tempfile.mkdtemp()) / "nope" / "up.mp4"
        with self.assertRaises(FileNotFoundError):
            drive_mod.parse_multipart(
                io.BytesIO(body), len(body), BOUNDARY.encode(), missing_dir,
                10 ** 9)

    def test_large_file_part_is_copied_byte_exact(self):
        # The file part is copied out of an mmap slice in 64 KiB chunks;
        # a payload crossing that boundary must still land byte-for-byte.
        payload = bytes(range(256)) * 800  # ~200 KiB
        body = multipart_body({"scale": "2"}, "clip.mp4", payload)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "up.mp4"
            fields, name = drive_mod.parse_multipart(
                io.BytesIO(body), len(body), BOUNDARY.encode(), dest,
                10 ** 9)
            self.assertEqual(name, "clip.mp4")
            self.assertEqual(fields["scale"], "2")
            self.assertEqual(dest.read_bytes(), payload)


def http(base, method, path, body=None, headers=None, content_type=None):
    req = urllib.request.Request(base + path, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def post_job(base, fields, filename, data, headers=None):
    body = multipart_body(fields, filename, data)
    status, _h, raw = http(
        base, "POST", "/api/jobs", body=body, headers=headers,
        content_type=f"multipart/form-data; boundary={BOUNDARY}")
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = {"raw": raw[:200]}
    return status, payload


def wait_job(base, job_id, timeout=90):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        status, _h, raw = http(base, "GET", f"/api/jobs?id={job_id}")
        if status != 200:
            return {"state": "missing", "status": status}
        last = json.loads(raw)
        if last["state"] in ("done", "error"):
            return last
        time.sleep(0.25)
    return {**last, "state": "timeout"}


class TestMultipartParser(unittest.TestCase):
    def test_fields_and_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "file.bin"
            body = multipart_body({"scale": "2", "note": "hi"},
                                  "clip.mp4", b"\x00\x01binary\xff")
            fields, filename = drive_mod.parse_multipart(
                io.BytesIO(body), len(body), BOUNDARY.encode(), dest,
                max_bytes=10_000)
            self.assertEqual(fields, {"scale": "2", "note": "hi"})
            self.assertEqual(filename, "clip.mp4")
            self.assertEqual(dest.read_bytes(), b"\x00\x01binary\xff")

    def test_oversize_raises(self):
        body = multipart_body({}, "clip.mp4", b"x" * 5000)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(drive_mod.UploadTooLarge):
                drive_mod.parse_multipart(
                    io.BytesIO(body), len(body), BOUNDARY.encode(),
                    Path(tmp) / "f", max_bytes=1024)

    def test_truncated_raises(self):
        body = multipart_body({}, "clip.mp4", b"data")[:20]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(drive_mod.MultipartError):
                drive_mod.parse_multipart(
                    io.BytesIO(body), len(body), BOUNDARY.encode(),
                    Path(tmp) / "f", max_bytes=10_000)


class SlotFixture(unittest.TestCase):
    slot_kwargs: dict = {}

    @classmethod
    def setUpClass(cls):
        cls.jobs_dir = tempfile.mkdtemp(prefix="rve-drive-test-")
        cls.slot = VideoEnhancerSlot(host="127.0.0.1", port=0,
                                     jobs_dir=cls.jobs_dir,
                                     **cls.slot_kwargs).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()
        shutil.rmtree(cls.jobs_dir, ignore_errors=True)


class TestDriveValidation(SlotFixture):
    def test_info_reports_host_capabilities(self):
        status, _h, raw = http(self.base, "GET", "/api/drive/info")
        self.assertEqual(status, 200)
        info = json.loads(raw)
        self.assertTrue(info["drive_thru"])
        self.assertEqual(info["concurrent_jobs"], 1)
        self.assertFalse(info["rve_configured"])
        self.assertIn("ffmpeg_minterpolate_available", info)
        modes = {d["value"] for d in info["interpolate_modes"]}
        self.assertEqual(modes, {"none", "ffmpeg", "rve"})
        self.assertEqual(info["template_quality"]["crf"], 18)
        self.assertIn("quality_profiles", info)
        self.assertIn("stage_orders", info)
        self.assertIn("free_disk_gb", info)
        self.assertIn("anime", info["model_recommendations"])
        tiers = {d["value"] for d in info["quality_tiers"]}
        self.assertEqual(tiers, {"high", "balanced", "compact"})
        self.assertGreater(info["max_upload_bytes"], 0)

    def test_unsupported_extension_refused(self):
        status, payload = post_job(self.base, {}, "evil.exe", b"MZ")
        self.assertEqual(status, 400)
        self.assertIn("unsupported", payload["error"])

    def test_interpolation_without_backend_refused(self):
        status, payload = post_job(
            self.base, {"interpolate_model": "rife4.25.pkl"},
            "clip.mp4", b"not-a-video")
        self.assertEqual(status, 400)
        self.assertIn("backend", payload["error"])

    def test_ffmpeg_mode_and_rve_model_together_refused(self):
        status, payload = post_job(
            self.base,
            {"interpolate_mode": "ffmpeg",
             "interpolate_model": "rife4.25.pkl"},
            "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("different algorithms", payload["error"])

    def test_invalid_interpolate_mode_refused(self):
        status, payload = post_job(
            self.base, {"interpolate_mode": "magic"}, "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("interpolate_mode", payload["error"])

    def test_rve_mode_without_model_refused(self):
        status, payload = post_job(
            self.base, {"interpolate_mode": "rve"}, "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("needs an interpolate_model", payload["error"])

    def test_ffmpeg_factor_out_of_range_refused(self):
        status, payload = post_job(
            self.base,
            {"interpolate_mode": "ffmpeg", "interpolate_factor": "9"},
            "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("between 2 and 4", payload["error"])

    def test_ffmpeg_mode_accepted_without_backend(self):
        status, payload = post_job(
            self.base,
            {"interpolate_mode": "ffmpeg", "interpolate_factor": "2"},
            "clip.mp4", b"not-a-video")
        self.assertEqual(status, 201, payload)
        status, _h, _raw = http(
            self.base, "DELETE", f"/api/jobs?id={payload['id']}")
        self.assertEqual(status, 200)

    def test_named_upscale_model_without_backend_refused(self):
        status, payload = post_job(
            self.base,
            {"upscale_model": "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth"},
            "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("RVE backend", payload["error"])

    def test_ffmpeg_mode_with_upscale_model_refused(self):
        status, payload = post_job(
            self.base,
            {"interpolate_mode": "ffmpeg",
             "upscale_model": "2x_ModernSpanimationV2.pth"},
            "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("cannot run in one job", payload["error"])

    def test_invalid_quality_and_content_refused(self):
        status, payload = post_job(
            self.base, {"quality": "ultra"}, "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("quality", payload["error"])
        status, payload = post_job(
            self.base, {"content_type": "cartoon"}, "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("content_type", payload["error"])

    def test_public_eta_is_measured_from_elapsed(self):
        job = drive_mod.Job(id="x" * 4, kind="video", filename="c.mp4",
                            src_path="/tmp/c.mp4")
        job.state = "running"
        job.progress = 0.5
        job._started_at = time.monotonic() - 10
        pub = job.public()
        self.assertGreaterEqual(pub["elapsed_seconds"], 10)
        self.assertLessEqual(pub["eta_seconds"], pub["elapsed_seconds"] + 2)
        self.assertIsNone(pub["estimate"])

    def test_ffmpeg_encoder_name_refused_as_preset(self):
        status, payload = post_job(
            self.base, {"video_encoder": "h264_nvenc"}, "clip.mp4", b"x")
        self.assertEqual(status, 400)
        self.assertIn("video_encoder", payload["error"])

    def test_missing_file_part_refused(self):
        status, payload = post_job(self.base, {"scale": "2"}, None, b"")
        self.assertEqual(status, 400)
        self.assertIn("no file part", payload["error"])

    def test_unknown_job_404(self):
        status, _h, _raw = http(self.base, "GET", "/api/jobs?id=nope123")
        self.assertEqual(status, 404)

    def test_traversal_filename_sanitized_and_deletable(self):
        status, payload = post_job(
            self.base, {"video_encoder": "libx264"},
            "../../evil.mp4", b"not-a-video")
        self.assertEqual(status, 201, payload)
        self.assertEqual(payload["filename"], "evil.mp4")
        job = self.slot.drive.get(payload["id"])
        self.assertIsNotNone(job)
        self.assertTrue(job.src_path.startswith(self.jobs_dir))
        status, _h, raw = http(
            self.base, "DELETE", f"/api/jobs?id={payload['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["deleted"], payload["id"])
        status, _h, _raw = http(
            self.base, "GET", f"/api/jobs?id={payload['id']}")
        self.assertEqual(status, 404)

    def test_ui_page_mentions_drive_thru(self):
        status, _h, raw = http(self.base, "GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode()
        for marker in ("Drive-thru", "driveFile", "/api/jobs",
                       "Upload &amp; process", "driveInterpMode",
                       "minterpolate", "numberingGuide",
                       "48fps", "driveQuality", "driveUpscaleModel",
                       "driveEstimate", "driveContent"):
            self.assertIn(marker, html)


class TestDriveOversize(SlotFixture):
    slot_kwargs = {"max_upload_mb": 0.001}  # ~1 KB cap

    def test_oversize_upload_413(self):
        status, payload = post_job(
            self.base, {}, "clip.mp4", b"x" * 5000)
        self.assertEqual(status, 413, payload)


class TestDriveAuth(SlotFixture):
    slot_kwargs = {"token": "s3cret"}

    def test_upload_requires_token(self):
        status, _payload = post_job(self.base, {}, "clip.mp4", b"x")
        self.assertEqual(status, 401)
        status, payload = post_job(
            self.base, {"video_encoder": "libx264"}, "clip.mp4", b"x",
            headers={"X-Video-Enhancer-Token": "s3cret"})
        self.assertEqual(status, 201, payload)
        self.assertEqual(self.slot.drive.delete(payload["id"]), True)


def _make_png(ffmpeg, path, size):
    subprocess.run([ffmpeg, "-y", "-f", "lavfi",
                    "-i", f"testsrc=size={size}:rate=1:duration=1",
                    "-frames:v", "1", str(path)],
                   check=True, capture_output=True, timeout=60)


@unittest.skipUnless(HAVE_FFMPEG, f"no ffmpeg binary found ({FFMPEG!r})")
class TestDriveThruLive(SlotFixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.assets = tempfile.mkdtemp(prefix="rve-drive-assets-")
        cls.video = str(Path(cls.assets) / "clip.mp4")
        enc.make_test_clip(cls.video, ffmpeg=FFMPEG)  # 640x360, 3s
        cls.page = Path(cls.assets) / "page.png"
        _make_png(FFMPEG, cls.page, "320x200")

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.assets, ignore_errors=True)

    def _download(self, job_id, name):
        status, _h, raw = http(
            self.base, "GET", f"/api/jobs/file?id={job_id}&name={name}")
        return status, raw

    def test_video_drive_thru_roundtrip(self):
        data = Path(self.video).read_bytes()
        status, payload = post_job(
            self.base,
            {"video_encoder": "libx264", "scale": "2"},
            "clip.mp4", data)
        self.assertEqual(status, 201, payload)
        self.assertEqual(payload["kind"], "video")
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["output_name"], "clip_enhanced.mkv")
        self.assertGreater(final["output_size"], 0)
        self.assertEqual(final["probe"]["width"], 1280)
        # Pre-flight estimate + live ETA fields are carried on the job.
        self.assertIsNotNone(final["estimate"])
        self.assertEqual(final["estimate"]["output_width"], 1280)
        self.assertEqual(final["eta_seconds"], 0)
        self.assertIsNotNone(final["elapsed_seconds"])
        # Wrong name is not downloadable; right name round-trips.
        status, _raw = self._download(payload["id"], "clip.mp4")
        self.assertEqual(status, 404)
        status, raw = self._download(payload["id"], final["output_name"])
        self.assertEqual(status, 200)
        out = Path(self.assets) / "downloaded.mkv"
        out.write_bytes(raw)
        info = enc.probe_output(FFMPEG, out)
        self.assertEqual((info["width"], info["height"]), (1280, 720))
        self.assertEqual(info["codec_name"], "h264")

    def test_video_minterpolate_roundtrip(self):
        # 24 fps synthetic clip ×2 → 48 fps via FFmpeg minterpolate
        # (no RVE backend configured on this slot — that is the point).
        data = Path(self.video).read_bytes()
        status, payload = post_job(
            self.base,
            {"video_encoder": "libx264", "scale": "1",
             "interpolate_mode": "ffmpeg", "interpolate_factor": "2"},
            "clip.mp4", data)
        self.assertEqual(status, 201, payload)
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["fields"]["interpolate_mode"], "ffmpeg")
        self.assertEqual(final["fields"]["target_fps"], 48.0)
        self.assertTrue(any("minterpolate" in w
                            for w in final["warnings"]))
        self.assertEqual((final["probe"]["width"],
                          final["probe"]["height"]), (640, 360))
        self.assertEqual(final["probe"]["r_frame_rate"], "48/1")
        status, raw = self._download(payload["id"], final["output_name"])
        self.assertEqual(status, 200)
        out = Path(self.assets) / "clip_interpolated.mkv"
        out.write_bytes(raw)
        info = enc.probe_output(FFMPEG, out)
        self.assertEqual(info["r_frame_rate"], "48/1")

    def test_video_both_steps_upscale_first_roundtrip(self):
        # Step 1 upscale (640x360 -> 1280x720), Step 2 minterpolate
        # 24 -> 48 fps at output size — both steps in one job (§22).
        data = Path(self.video).read_bytes()
        status, payload = post_job(
            self.base,
            {"video_encoder": "libx264", "scale": "2",
             "stage_order": "upscale_first",
             "interpolate_mode": "ffmpeg", "interpolate_factor": "2"},
            "clip.mp4", data)
        self.assertEqual(status, 201, payload)
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["fields"]["stage_order"], "upscale_first")
        self.assertEqual(final["fields"]["target_fps"], 48.0)
        self.assertTrue(any("upscale_first" in w
                            for w in final["warnings"]))
        self.assertEqual((final["probe"]["width"], final["probe"]["height"]),
                         (1280, 720))
        self.assertEqual(final["probe"]["r_frame_rate"], "48/1")
        status, raw = self._download(payload["id"], final["output_name"])
        self.assertEqual(status, 200)
        out = Path(self.assets) / "clip_both_steps.mkv"
        out.write_bytes(raw)
        info = enc.probe_output(FFMPEG, out)
        self.assertEqual(info["r_frame_rate"], "48/1")

    def test_video_both_steps_interpolate_first_roundtrip(self):
        # Default order: minterpolate at source size, then scale.
        status, payload = post_job(
            self.base,
            {"video_encoder": "libx264", "scale": "2",
             "interpolate_mode": "ffmpeg", "interpolate_factor": "2"},
            "clip.mp4", Path(self.video).read_bytes())
        self.assertEqual(status, 201, payload)
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["fields"]["stage_order"],
                         "interpolate_first")
        self.assertEqual((final["probe"]["width"], final["probe"]["height"]),
                         (1280, 720))
        self.assertEqual(final["probe"]["r_frame_rate"], "48/1")

    def test_video_quality_tier_high_roundtrip(self):
        # Quality tier is honoured by the template (auto CRF) with no
        # bitrate anywhere in the job fields.
        status, payload = post_job(
            self.base,
            {"video_encoder": "libx264", "scale": "1",
             "quality": "high", "content_type": "anime"},
            "clip.mp4", Path(self.video).read_bytes())
        self.assertEqual(status, 201, payload)
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["fields"]["quality"], "high")
        self.assertEqual(final["fields"]["content_type"], "anime")
        self.assertNotIn("bitrate", final["fields"])
        self.assertEqual(final["probe"]["codec_name"], "h264")

    def test_image_drive_thru_roundtrip(self):
        status, payload = post_job(
            self.base, {"scale": "2", "format": "png"},
            "page.png", self.page.read_bytes())
        self.assertEqual(status, 201, payload)
        self.assertEqual(payload["kind"], "image")
        final = wait_job(self.base, payload["id"])
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["output_name"], "page_upscaled.png")
        status, raw = self._download(payload["id"], final["output_name"])
        self.assertEqual(status, 200)
        out = Path(self.assets) / "page_downloaded.png"
        out.write_bytes(raw)
        info = enc.probe_output(FFMPEG, out)
        self.assertEqual((info["width"], info["height"]), (640, 400))


class TestDrivePickingUX(SlotFixture):
    """KoboldCpp-style picking (§19/§20): tied sliders, one-click
    profiles, and learned-model gating on /api/presets."""

    def test_presets_gate_learned_models_when_unconfigured(self):
        status, _h, raw = http(self.base, "GET", "/api/presets")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertIs(payload["learned_models_runnable"], False)

    def test_page_has_video_controls_and_no_picture_ui(self):
        status, _h, raw = http(self.base, "GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode()
        # One discrete control per number (§23): no duplicate sliders.
        self.assertNotIn('id="driveScaleRange"', html)
        self.assertNotIn('id="driveInterpFactorRange"', html)
        self.assertNotIn("tieRange", html)
        for marker in ("driveStageOrder", "Step 1 — Frame interpolation",
                       "Step 2 — Upscaling",
                       '<optgroup label="Traditional">',
                       '<optgroup label="AI model">',
                       "Traditional — lanczos resampling",
                       "AI model — learned weights", "fillAI",
                       "tplHint", "data-descout", "wireFollowers",
                       "driveStageOrderDesc", "driveInterpModeDesc",
                       "auto-detected from this slot",
                       "free_disk_gb_auto", "driveFileHint",
                       "checkDriveFileType",
                       "Plan builder = video plans",
                       "driveModelHint", 'data-profile="anime"',
                       'data-profile="live-action"',
                       "learned_models_runnable",
                       "driveInterpFactorDesc", "Best for:",
                       "PROFILES", "Offline own-file path"):
            self.assertIn(marker, html)
        # Video-only after the split: no still-image controls survive.
        for gone in ("Picture template", "tplImageBtn", "tplImageOnly",
                     "tpl-image-only", "driveFormat", "driveImageQuality",
                     "driveStripHeight", "driveOverlap", "inputHeight"):
            self.assertNotIn(gone, html)

    def test_presets_include_model_detail_cards_with_downloads(self):
        status, _h, raw = http(self.base, "GET", "/api/presets")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        for key in ("upscale_models_described",
                    "interpolate_models_described"):
            entries = payload[key]
            self.assertTrue(entries)
            for entry in entries:
                self.assertTrue(entry["content"])
                self.assertTrue(entry["pros"])
                self.assertTrue(entry["cons"])
                self.assertTrue(
                    entry["download_url"].endswith(entry["value"]))

    def test_page_has_model_detail_panels(self):
        status, _h, raw = http(self.base, "GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode()
        for marker in ("driveModelDesc", "upscaleModelDesc",
                       "interpModelDesc", "__wireDesc",
                       "Direct download (online load source)"):
            self.assertIn(marker, html)


class TestDriveStageOrderValidation(SlotFixture):
    """Two-slot pipeline (§22): stage_order is validated for video
    jobs and reported in presets/info guidance."""

    class _StubRequest:
        pass

    def _submit(self, **fields):
        data = b"x" * 64
        return post_job(self.base, fields, "clip.mp4", data)

    def test_invalid_stage_order_rejected(self):
        status, payload = self._submit(stage_order="bogus",
                                       interpolate_mode="ffmpeg",
                                       interpolate_factor="2")
        self.assertEqual(status, 400)
        self.assertIn("stage_order", str(payload))

    def _get_job_fields(self, job_id):
        status, _h, raw = http(self.base, "GET", f"/api/jobs?id={job_id}")
        self.assertEqual(status, 200)
        return json.loads(raw)["fields"]

    def test_stage_order_recorded_on_job(self):
        status, payload = self._submit(stage_order="upscale_first",
                                       interpolate_mode="ffmpeg",
                                       interpolate_factor="2")
        self.assertEqual(status, 201, payload)
        fields = self._get_job_fields(payload["id"])
        self.assertEqual(fields["stage_order"], "upscale_first")

    def test_stage_order_defaults_to_interpolate_first(self):
        status, payload = self._submit(interpolate_mode="ffmpeg",
                                       interpolate_factor="2")
        self.assertEqual(status, 201, payload)
        fields = self._get_job_fields(payload["id"])
        self.assertEqual(fields["stage_order"], "interpolate_first")


class TestDrivePickingUXConfigured(SlotFixture):
    slot_kwargs = {"backend_py": "/opt/rve/rve-backend.py"}

    def test_presets_report_learned_models_runnable(self):
        status, _h, raw = http(self.base, "GET", "/api/presets")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertIs(payload["learned_models_runnable"], True)
        # Free scratch disk is measured by the slot, not hand-typed.
        self.assertIn("free_disk_gb_auto", payload)
        self.assertIsNotNone(payload["free_disk_gb_auto"])


if __name__ == "__main__":
    unittest.main()
