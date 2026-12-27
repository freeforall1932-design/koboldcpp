"""Slot tests: the 5011 plan-builder API over real local HTTP.

Mirrors how redraw-harness/tests/test_server.py drives its slot: a
real ThreadingHTTPServer on an ephemeral localhost port, JSON in/out,
no external network. The slot never executes encodes, so every
response here is a *built command* or a lint verdict.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_enhancer import server  # noqa: E402
from video_enhancer.server import VideoEnhancerSlot  # noqa: E402

GOOD_PLAN = {
    "backend": "pytorch",
    "video_encoder": "libx264",
    "audio_encoder": "copy_audio",
    "subtitle_encoder": "copy_subtitle",
    "interpolate_model": "rife4.25.pkl",
    "interpolate_factor": 2,
    "upscale_model": "2x_AnimeJaNai_V2_Compact_36k.pth",
    "scene_detect_method": "pyscenedetect",
    "scene_detect_threshold": 3.5,
    "output_container": "mkv",
    "free_disk_gb": 48,
}


def _request(base, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


class TestSlot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slot = VideoEnhancerSlot(host="127.0.0.1", port=0).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def test_version_health(self):
        status, headers, raw = _request(self.base, "GET", "/api/extra/version")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["result"], "RealVideoEnhancer")
        self.assertEqual(payload["slot"], "video-enhancer")
        self.assertEqual(payload["version"], server.VERSION)
        self.assertIn("Access-Control-Allow-Origin", headers)

    def test_cors_never_echoes_an_unknown_origin(self):
        # Default (no allowlist) is the wildcard; a caller's Origin is
        # never reflected back, so no website becomes an allowed reader.
        status, headers, _ = _request(
            self.base, "GET", "/api/extra/version",
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")

    def test_presets_payload(self):
        status, _, raw = _request(self.base, "GET", "/api/presets")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertIn("x264_nvenc", payload["video_encoder_presets"])
        self.assertEqual(payload["preset_to_ffmpeg_encoder"]["x264_nvenc"],
                         "h264_nvenc")
        self.assertIn("rife4.25.pkl", payload["interpolate_models"])
        # Labelled twins: exact values, human-decoded numbers.
        labeled = payload["video_encoders_labeled"]
        self.assertEqual([d["value"] for d in labeled],
                         payload["video_encoder_presets"])
        av1 = next(d for d in labeled if d["value"] == "av1")
        self.assertIn("slowest", av1["label"])
        upscale = payload["upscale_models_labeled"]
        self.assertEqual([d["value"] for d in upscale],
                         payload["upscale_models"])
        nomos = next(d for d in upscale
                     if d["value"] == "4xNomos8k_span_otf_strong.pth")
        self.assertIn("4×", nomos["label"])
        modes = {d["value"]: d["label"]
                 for d in payload["interpolate_modes_labeled"]}
        self.assertEqual(set(modes), {"none", "ffmpeg", "rve"})
        self.assertIn("NOT RIFE", modes["ffmpeg"])
        guide = payload["numbering_guide"]
        self.assertIn("encoder_quality_template_crf", guide)
        self.assertIn("p1 fastest", guide["encoder_quality_template_nvenc_p"])
        self.assertEqual(payload["template_quality"]["crf"], 18)
        self.assertEqual(payload["template_quality"]["nvenc_preset"], "p4")
        # Content/quality vocabularies + recommendations.
        contents = {d["value"] for d in payload["content_types_labeled"]}
        self.assertEqual(contents, {"auto", "anime", "live-action"})
        anime_rec = payload["model_recommendations"]["anime"]
        self.assertIn("GMFSS_PRO.pkl", anime_rec["interpolate_models"])
        tiers = {d["value"]: d["label"]
                 for d in payload["quality_tiers_labeled"]}
        self.assertIn("NO bitrate", tiers["high"])
        self.assertEqual(payload["quality_profiles"]["high"]["crf"], 16)
        self.assertEqual(payload["quality_profiles"]["balanced"]["crf"], 18)

    def test_lint_good_and_bad_plans(self):
        status, _, raw = _request(self.base, "POST", "/api/lint",
                                  {"plan": GOOD_PLAN})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["errors"], 0)

        bad = dict(GOOD_PLAN, video_encoder="h264_nvenc")
        status, _, raw = _request(self.base, "POST", "/api/lint",
                                  {"plan": bad})
        self.assertEqual(status, 200)  # findings are data, not HTTP errors
        payload = json.loads(raw)
        self.assertGreaterEqual(payload["errors"], 1)
        self.assertIn("preset-is-ffmpeg-name",
                      {f["code"] for f in payload["findings"]})

    def test_build_rve_command(self):
        status, _, raw = _request(self.base, "POST", "/api/build", {
            "plan": GOOD_PLAN, "input": "in.mp4", "output": "out.mkv"})
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertIn("rve-backend.py", payload["command"])
        self.assertIn("--upscale_model", payload["command"])
        self.assertIn("--interpolate_factor 2", payload["command"])

    def test_build_refuses_bad_plan_with_400(self):
        bad = dict(GOOD_PLAN, video_encoder="h264_nvenc")
        status, _, raw = _request(self.base, "POST", "/api/build", {
            "plan": bad, "input": "in.mp4", "output": "out.mkv"})
        self.assertEqual(status, 400)
        payload = json.loads(raw)
        self.assertIn("error", payload)
        self.assertIn("findings", payload)

    def test_encode_command_from_plan(self):
        status, _, raw = _request(self.base, "POST", "/api/encode", {
            "plan": GOOD_PLAN, "input": "in.mp4", "output": "out.mkv"})
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["ffmpeg_encoder"], "libx264")
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", payload["command"])
        self.assertTrue(any("cannot interpolate" in w
                            for w in payload["warnings"]))

    def test_encode_nvenc_fallback_flag(self):
        body = {"plan": dict(GOOD_PLAN, video_encoder="x265_nvenc",
                             upscale_model="none", interpolate_model="none"),
                "input": "in.mp4", "output": "out.mkv", "nvenc_ok": False}
        status, _, raw = _request(self.base, "POST", "/api/encode", body)
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["preset"], "libx265")
        self.assertEqual(payload["ffmpeg_encoder"], "libx265")

    def test_unknown_route_404_and_options_204(self):
        status, _, raw = _request(self.base, "GET", "/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(raw))
        status, headers, _ = _request(self.base, "OPTIONS", "/api/lint")
        self.assertEqual(status, 204)
        self.assertIn("X-Video-Enhancer-Token",
                      headers.get("Access-Control-Allow-Headers", ""))

    def test_ui_page(self):
        status, _, raw = _request(self.base, "GET", "/")
        self.assertEqual(status, 200)
        html = raw.decode()
        for marker in ("plan builder", "/api/lint", "/api/build",
                       "/api/encode", "/api/presets"):
            self.assertIn(marker, html)


class TestSlotAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slot = VideoEnhancerSlot(host="127.0.0.1", port=0,
                                     token="s3cret").start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def test_token_required_on_api(self):
        status, _, _ = _request(self.base, "GET", "/api/extra/version")
        self.assertEqual(status, 401)
        status, _, raw = _request(
            self.base, "GET", "/api/extra/version",
            headers={"X-Video-Enhancer-Token": "s3cret"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["result"], "RealVideoEnhancer")
        # The UI page itself stays open (it prompts for the token).
        status, _, _ = _request(self.base, "GET", "/")
        self.assertEqual(status, 200)


class TestCorsAllowlist(unittest.TestCase):
    """--cors-origin turns the wildcard into a strict allowlist."""

    @classmethod
    def setUpClass(cls):
        cls.slot = VideoEnhancerSlot(
            host="127.0.0.1", port=0,
            cors_origins=("https://ok.example",)).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def test_allowed_origin_is_echoed(self):
        status, headers, _ = _request(
            self.base, "GET", "/api/extra/version",
            headers={"Origin": "https://ok.example"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Access-Control-Allow-Origin"],
                         "https://ok.example")

    def test_other_origin_gets_no_allow_header(self):
        status, headers, _ = _request(
            self.base, "GET", "/api/extra/version",
            headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_preflight_also_respects_the_allowlist(self):
        _, headers, _ = _request(
            self.base, "OPTIONS", "/api/lint",
            headers={"Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", headers)


if __name__ == "__main__":
    unittest.main()
