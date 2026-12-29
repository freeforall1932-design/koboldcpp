
"""Offline HTTP contract tests for the nh-dw-facing slot."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from manga_picture_upscale import server  # noqa: E402

BOUNDARY = "----MangaPictureUpscaleTestBoundary"


def multipart(fields, filename="page.png", data=b"fake image"):
    parts = []
    for key, value in fields.items():
        parts.append(f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
    parts.append(f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{BOUNDARY}--\r\n".encode())
    return b"".join(parts)


def request(base, method, path, body=None, headers=None, content_type=None):
    req = urllib.request.Request(base + path, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


class TestMultipart(unittest.TestCase):
    def test_file_and_fields_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "upload"
            fields, filename = server.parse_multipart(
                io.BytesIO(multipart({"scale": "2"})), len(multipart({"scale": "2"})),
                BOUNDARY.encode(), dest, max_bytes=10000)
            self.assertEqual(fields, {"scale": "2"})
            self.assertEqual(filename, "page.png")
            self.assertEqual(dest.read_bytes(), b"fake image")

    def test_oversize_and_traversal_filename(self):
        body = multipart({}, data=b"x" * 100)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(server.UploadTooLarge):
                server.parse_multipart(io.BytesIO(body), len(body), BOUNDARY.encode(),
                                       Path(tmp) / "upload", max_bytes=10)
            fields, filename = server.parse_multipart(
                io.BytesIO(multipart({}, filename="../../page.png")),
                len(multipart({}, filename="../../page.png")), BOUNDARY.encode(),
                Path(tmp) / "upload", max_bytes=10000)
            self.assertEqual(filename, "page.png")

    def test_safe_filename_rejects_dot_and_header_characters(self):
        self.assertEqual(server._safe_filename("..\\..\\evil.png"), "evil.png")
        safe = server._safe_filename('bad"\r\nname.png')
        self.assertNotIn('"', safe)
        self.assertNotIn("\r", safe)
        self.assertNotIn("\n", safe)
        with self.assertRaises(server.MultipartError):
            server._safe_filename("..")


class TestSlot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.script = root / "copy.py"
        self.script.write_text("import shutil,sys\nshutil.copyfile(sys.argv[1],sys.argv[2])\n")
        self.command = f"{sys.executable} {self.script} {{input}} {{output}}"
        self.slot = server.MangaPictureUpscaleSlot(
            host="127.0.0.1", port=0, token="secret", jobs_dir=root / "jobs",
            upscale_command=self.command).start()
        self.base = self.slot.base_url
        self.auth = {"X-Manga-Upscale-Token": "secret"}
        self.probe_patch = mock.patch("manga_picture_upscale.server.find_ffmpeg", return_value="ffmpeg")
        self.probe_patch.start()

        def fake_probe(_ffmpeg, path):
            path = str(path)
            if "output" in path:
                return {"width": 4, "height": 6, "path": path}
            return {"width": 2, "height": 3, "path": path}

        self.probe = mock.patch("manga_picture_upscale.server.probe_output", side_effect=fake_probe)
        self.probe_mock = self.probe.start()

    def tearDown(self):
        self.probe.stop()
        self.probe_patch.stop()
        self.slot.stop()
        self.tmp.cleanup()

    def test_health_models_and_cors(self):
        status, headers, raw = request(self.base, "GET", "/api/extra/version", headers=self.auth)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["result"], "MangaPictureUpscale")
        self.assertEqual(payload["slot"], "manga-picture-upscale")
        self.assertFalse(payload["models_bundled"])
        self.assertIn("Access-Control-Allow-Origin", headers)
        # A caller's Origin is never reflected (wildcard by default).
        _, plain, _ = request(self.base, "GET", "/api/extra/version",
                              headers={"Origin": "https://evil.example"})
        self.assertEqual(plain["Access-Control-Allow-Origin"], "*")
        status, _, raw = request(self.base, "GET", "/api/models", headers=self.auth)
        self.assertEqual(status, 200)
        self.assertIn("up2x-latest-conservative.pth",
                      {m["value"] for m in json.loads(raw)["models"]})
        status, headers, _ = request(self.base, "OPTIONS", "/api/upscale")
        self.assertEqual(status, 204)
        self.assertIn("X-Manga-Upscale-Token", headers["Access-Control-Allow-Headers"])
        status, _, raw = request(self.base, "GET", "/api/presets", headers=self.auth)
        self.assertEqual(status, 200)
        presets = json.loads(raw)
        self.assertEqual(presets["scale_values"], [1, 2, 3, 4])
        self.assertEqual(presets["content_types"], ["auto", "manga", "manhwa"])
        self.assertTrue(presets["capabilities"]["strip_overlap"])
        self.assertFalse(presets["capabilities"]["video_interpolation"])
        self.assertNotIn("interpolate_models", presets)
        status, _, raw = request(self.base, "GET", "/", headers=self.auth)
        self.assertEqual(status, 200)
        html = raw.decode()
        for marker in ("driveFile", "driveScale", "driveContent",
                       "driveUpscaleModel", "driveFormat", "driveImageQuality",
                       "driveStripHeight", "driveOverlap", "driveBtn",
                       "driveDl", "buildBtn", "X-Manga-Upscale-Token"):
            self.assertIn(marker, html)
        for forbidden in ("id=\"driveInterpMode\"", "id=\"driveInterpFactor\"",
                          "id=\"driveStageOrder\"", "id=\"video_encoder\"",
                          "id=\"interpolate_model\""):
            self.assertNotIn(forbidden, html)

    def test_token_is_required(self):
        status, _, raw = request(self.base, "GET", "/api/extra/version")
        self.assertEqual(status, 401)
        self.assertIn("error", json.loads(raw))

    def test_build_is_dry_and_rejects_client_commands(self):
        status, _, raw = request(self.base, "POST", "/api/build", headers=self.auth,
                                 content_type="application/json",
                                 body=json.dumps({"input": "in.png", "output": "out.png"}).encode())
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(raw)["executed"])
        status, _, raw = request(self.base, "POST", "/api/build", headers=self.auth,
                                 content_type="application/json",
                                 body=json.dumps({"input": "in.png", "output": "out.png",
                                                  "upscale_command": "rm -rf /"}).encode())
        self.assertEqual(status, 400)
        self.assertIn("operator", json.loads(raw)["error"])

    def test_multipart_upscale_returns_image_bytes(self):
        body = multipart({"scale": "2", "content_type": "manga", "overlap": "0"})
        status, headers, raw = request(
            self.base, "POST", "/api/upscale", body=body, headers=self.auth,
            content_type=f"multipart/form-data; boundary={BOUNDARY}")
        self.assertEqual(status, 200, raw[:500])
        self.assertEqual(raw, b"fake image")
        self.assertEqual(headers["X-Manga-Upscale-Scale"], "2")
        self.assertEqual(headers["Content-Type"], "image/png")

    def test_json_body_is_not_a_silent_no_op_upscale(self):
        """A JSON POST to /api/upscale must not answer 200 with an unexecuted plan."""
        status, _, raw = request(
            self.base, "POST", "/api/upscale", headers=self.auth,
            content_type="application/json",
            body=json.dumps({"input": "in.png", "output": "out.png"}).encode())
        self.assertEqual(status, 400)
        self.assertIn("multipart", json.loads(raw)["error"])

    def test_client_cannot_supply_command_or_unknown_model(self):
        body = multipart({"upscale_command": "rm -rf /"})
        status, _, raw = request(self.base, "POST", "/api/upscale", body=body,
                                 headers=self.auth,
                                 content_type=f"multipart/form-data; boundary={BOUNDARY}")
        self.assertEqual(status, 400)
        self.assertIn("operator", json.loads(raw)["error"])
        body = multipart({"upscale_model": "up2x-latest-conservative.pth"})
        # This slot has a command, so the model is accepted; an unknown one is not.
        body = multipart({"upscale_model": "not-a-model.pth"})
        status, _, raw = request(self.base, "POST", "/api/upscale", body=body,
                                 headers=self.auth,
                                 content_type=f"multipart/form-data; boundary={BOUNDARY}")
        self.assertEqual(status, 400)

    def test_build_rejects_flat_interpolation_and_config_fields(self):
        for extra in ({"interpolate_model": "rife4.25.pkl"},
                      {"models_dir": "/tmp/weights"}):
            body = json.dumps({"input": "in.png", "output": "out.png", **extra}).encode()
            status, _, raw = request(self.base, "POST", "/api/build", body=body,
                                     headers=self.auth, content_type="application/json")
            self.assertEqual(status, 400)
            self.assertIn("error", json.loads(raw))

    def test_output_pixel_cap_is_enforced_before_execution(self):
        self.probe_mock.side_effect = lambda _ffmpeg, path: (
            {"width": 10000, "height": 10000, "path": str(path)}
            if "output" not in str(path) else
            {"width": 40000, "height": 40000, "path": str(path)})
        body = multipart({"scale": "4"})
        status, _, raw = request(self.base, "POST", "/api/upscale", body=body,
                                 headers=self.auth,
                                 content_type=f"multipart/form-data; boundary={BOUNDARY}")
        self.assertEqual(status, 400)
        self.assertIn("safety limit", json.loads(raw)["error"])

    def test_strip_output_dimension_mismatch_is_an_error(self):
        def wrong_output(_ffmpeg, path):
            if "output" in str(path):
                return {"width": 4, "height": 5, "path": str(path)}
            return {"width": 2, "height": 3, "path": str(path)}
        self.probe_mock.side_effect = wrong_output
        body = multipart({"scale": "2", "strip_height": "800"})
        status, _, raw = request(self.base, "POST", "/api/upscale", body=body,
                                 headers=self.auth,
                                 content_type=f"multipart/form-data; boundary={BOUNDARY}")
        self.assertEqual(status, 502)
        self.assertIn("expected 6", json.loads(raw)["error"])

    def test_still_image_ui_is_scoped_and_uses_relative_apis(self):
        status, _, raw = request(self.base, "GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode("utf-8")
        for marker in (
            "driveFile", "driveScale", "driveImageQuality", "driveFormat",
            "driveStripHeight", "driveOverlap", "driveUpscaleModel", "token",
            "/api/presets", "/api/upscale", "/api/build", "X-Manga-Upscale-Token",
        ):
            self.assertIn(marker, html)
        for element_id in (
            "driveInterpMode", "driveInterpFactor", "driveStageOrder",
            "video_encoder", "audio_encoder", "subtitle_encoder",
            "interpolate_model", "interpolate_factor", "driveQuality",
            "modelProbeBtn", "driveModelSource",
        ):
            self.assertNotIn(f'id="{element_id}"', html)
        self.assertNotIn("localhost", html)
        self.assertNotIn("127.0.0.1", html)

        status, _, raw = request(self.base, "GET", "/api/presets", headers=self.auth)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["scale_values"], [1, 2, 3, 4])
        self.assertNotIn("video_encoder_presets", payload)
        self.assertNotIn("interpolate_models", payload)
        self.assertFalse(payload["capabilities"]["video_encoding"])
        self.assertFalse(payload["capabilities"]["video_interpolation"])


class TestShippedConfig(unittest.TestCase):
    def test_example_config_is_accepted(self):
        # Regression: "unknown slot config keys: note" made the shipped
        # example unusable.
        from pathlib import Path
        from manga_picture_upscale.server import _slot_config
        example = Path(__file__).resolve().parents[1] / "config.example.json"
        slot = _slot_config(example)
        self.assertEqual(slot["port"], 5012)
        self.assertIn("note", slot)


class TestCorsAllowlist(unittest.TestCase):
    """cors_origins turns the wildcard into a strict allowlist."""

    @classmethod
    def setUpClass(cls):
        from manga_picture_upscale.server import MangaPictureUpscaleSlot
        cls.slot = MangaPictureUpscaleSlot(
            host="127.0.0.1", port=0,
            cors_origins=("https://ok.example",)).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def test_allowed_origin_is_echoed(self):
        status, headers, _ = request(
            self.base, "GET", "/api/extra/version",
            headers={"Origin": "https://ok.example"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"],
                         "https://ok.example")

    def test_other_origin_gets_no_allow_header(self):
        status, headers, _ = request(
            self.base, "GET", "/api/extra/version",
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)


if __name__ == "__main__":
    unittest.main()
