"""Adapter tests against scripted local HTTP servers (CP-1 / BACKLOG E-4).

Covers both adapters' happy paths, the full error taxonomy (unavailable,
timeout, bad payload, rejection, protocol, cancellation), padding rules, and
an end-to-end ``repair_image`` run through a fake KoboldCpp. No live model,
no network beyond 127.0.0.1.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import time
import unittest

from PIL import Image

from redraw_harness.adapters import ComfyUIInpaint, KoboldCppInpaint, _replicate_pad
from redraw_harness.errors import (
    EndpointCancelled,
    EndpointProtocolError,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
)
from redraw_harness.pipeline import repair_image
from tests.fake_server import FakeServer, closed_port

CROP = (30, 20)          # Kobold pads to 64×64 (min 64, ceil-8); ComfyUI to 32×24 (ceil-8)
PADDED = (64, 64)
COMFY_PADDED = (32, 24)


def _png_bytes(size: tuple[int, int], color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _b64_png(size: tuple[int, int], color=(200, 30, 30)) -> str:
    return base64.b64encode(_png_bytes(size, color)).decode("ascii")


def _solid(size: tuple[int, int], color=(10, 200, 10)) -> Image.Image:
    return Image.new("RGBA", size, color)


class TestReplicatePad(unittest.TestCase):
    def test_edge_pixels_replicated_not_resampled(self):
        im = Image.new("L", (3, 2), 0)
        im.putpixel((2, 1), 255)  # bottom-right corner
        out = _replicate_pad(im, (5, 4))
        self.assertEqual(out.size, (5, 4))
        # right strip repeats the last column; bottom strip the last row
        self.assertEqual(out.getpixel((3, 0)), 0)
        self.assertEqual(out.getpixel((4, 1)), 255)
        self.assertEqual(out.getpixel((0, 3)), 0)
        self.assertEqual(out.getpixel((4, 3)), 255)
        # original pixels untouched
        self.assertEqual(out.getpixel((2, 1)), 255)

    def test_noop_when_already_sized(self):
        im = Image.new("RGB", (8, 8), (1, 2, 3))
        out = _replicate_pad(im, (8, 8))
        self.assertEqual(out.tobytes(), im.tobytes())


class TestKoboldCppAdapter(unittest.TestCase):
    def test_happy_path_returns_crop_size_and_sends_contract(self):
        seen: dict = {}

        def handler(method, path, body, headers):
            seen["path"] = path
            seen["payload"] = json.loads(body)
            return (
                200,
                "application/json",
                json.dumps({"images": [_b64_png(PADDED)], "parameters": {}}).encode(),
            )

        with FakeServer(handler) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            result = adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

        self.assertEqual(result.size, CROP)
        self.assertEqual(seen["path"], "/sdapi/v1/img2img")
        payload = seen["payload"]
        for key in ("prompt", "negative_prompt", "init_images", "mask",
                    "width", "height", "steps", "cfg_scale", "denoising_strength",
                    "seed", "sampler_name", "scheduler", "inpainting_mask_invert"):
            self.assertIn(key, payload)
        self.assertEqual((payload["width"], payload["height"]), PADDED)
        self.assertEqual(payload["inpainting_mask_invert"], 0)
        # init image and mask decode at the padded size
        init = Image.open(io.BytesIO(base64.b64decode(payload["init_images"][0])))
        self.assertEqual(init.size, PADDED)
        mask = Image.open(io.BytesIO(base64.b64decode(payload["mask"])))
        self.assertEqual(mask.size, PADDED)
        self.assertEqual(mask.mode, "L")

    def test_connection_refused_is_unavailable(self):
        adapter = KoboldCppInpaint(f"http://127.0.0.1:{closed_port()}")
        with self.assertRaises(EndpointUnavailable):
            adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_slow_server_is_timeout(self):
        def handler(method, path, body, headers):
            time.sleep(1.5)
            return 200, "application/json", b"{}"

        with FakeServer(handler) as srv:
            adapter = KoboldCppInpaint(srv.base_url, timeout_s=0.3)
            with self.assertRaises(EndpointTimeout):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_malformed_json_is_protocol_error(self):
        with FakeServer(lambda *a: (200, "text/html", b"<html>nope</html>")) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            with self.assertRaises(EndpointProtocolError):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_garbage_image_bytes_is_protocol_error(self):
        garbage = base64.b64encode(b"not an image").decode("ascii")
        payload = json.dumps({"images": [garbage]}).encode()
        with FakeServer(lambda *a: (200, "application/json", payload)) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            with self.assertRaises(EndpointProtocolError):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_wrong_size_image_is_protocol_error(self):
        payload = json.dumps({"images": [_b64_png((32, 32))]}).encode()
        with FakeServer(lambda *a: (200, "application/json", payload)) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            with self.assertRaises(EndpointProtocolError):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_http_500_is_rejected(self):
        payload = json.dumps({"detail": "CUDA out of memory"}).encode()
        with FakeServer(lambda *a: (500, "application/json", payload)) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            with self.assertRaises(EndpointRejected) as ctx:
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("CUDA out of memory", str(ctx.exception))

    def test_http_413_oversize_is_rejected(self):
        with FakeServer(lambda *a: (413, "text/plain", b"too large")) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            with self.assertRaises(EndpointRejected) as ctx:
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
        self.assertEqual(ctx.exception.status, 413)

    def test_preset_cancel_event_short_circuits_without_request(self):
        def handler(method, path, body, headers):
            raise AssertionError("must not be called after cancel")

        with FakeServer(handler) as srv:
            adapter = KoboldCppInpaint(srv.base_url)
            adapter.cancel_event = threading.Event()
            adapter.cancel_event.set()
            with self.assertRaises(EndpointCancelled):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
            self.assertEqual(srv.requests, [])

    def test_repair_image_end_to_end_against_fake_kobold(self):
        def handler(method, path, body, headers):
            payload = json.loads(body)
            size = (payload["width"], payload["height"])
            return (
                200,
                "application/json",
                json.dumps({"images": [_b64_png(size, color=(0, 0, 255))]}).encode(),
            )

        original = _solid((64, 64), (0, 255, 0))
        mask = Image.new("L", (64, 64), 0)
        for x in range(20, 40):
            for y in range(20, 40):
                mask.putpixel((x, y), 255)

        with FakeServer(handler) as srv:
            endpoint = KoboldCppInpaint(srv.base_url)
            result, report = repair_image(original, mask, endpoint)

        self.assertTrue(report.ok)
        self.assertEqual(result.size, (64, 64))
        # inside the mask: generated blue; outside: original green
        self.assertEqual(result.getpixel((30, 30)), (0, 0, 255, 255))
        self.assertEqual(result.getpixel((5, 5)), (0, 255, 0, 255))


class TestComfyUIAdapter(unittest.TestCase):
    def _workflow(self) -> dict:
        return {
            "1": {"class_type": "LoadImage", "inputs": {"image": "stale.png"}},
            "2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}},
        }

    def test_happy_path_upload_queue_poll_view(self):
        history_calls = {"n": 0}

        def handler(method, path, body, headers):
            if path == "/upload/image":
                self.assertIn("multipart/form-data", headers.get("Content-Type", ""))
                return 200, "application/json", json.dumps(
                    {"name": "crop.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                wf = json.loads(body)["prompt"]
                self.assertEqual(wf["1"]["inputs"]["image"], "crop.png")
                return 200, "application/json", json.dumps(
                    {"prompt_id": "p42", "number": 0, "node_errors": {}}
                ).encode()
            if path == "/history/p42":
                history_calls["n"] += 1
                if history_calls["n"] < 2:
                    return 200, "application/json", b"{}"  # still pending
                return 200, "application/json", json.dumps({
                    "p42": {
                        "outputs": {"2": {"images": [
                            {"filename": "out.png", "subfolder": "", "type": "output"}
                        ]}},
                        "status": {"status_str": "success", "completed": True},
                    }
                }).encode()
            if path.startswith("/view"):
                self.assertIn("filename=out.png", path)
                return 200, "image/png", _png_bytes(COMFY_PADDED)
            raise AssertionError(f"unexpected request: {path}")

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1",
                output_node_id="2", poll_interval_s=0.02,
            )
            result = adapter.generate(_solid(CROP), Image.new("L", CROP, 128))

        self.assertEqual(result.size, CROP)
        self.assertGreaterEqual(history_calls["n"], 2)

    def test_upload_alpha_carries_inverted_mask(self):
        captured: dict = {}

        def handler(method, path, body, headers):
            if path == "/upload/image":
                boundary = headers["Content-Type"].split("boundary=")[1]
                captured["raw"] = body
                captured["boundary"] = boundary
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 200, "application/json", json.dumps(
                    {"prompt_id": "p", "number": 0, "node_errors": {}}
                ).encode()
            if path == "/history/p":
                return 200, "application/json", json.dumps({
                    "p": {"outputs": {"2": {"images": [
                        {"filename": "o.png", "subfolder": "", "type": "output"}
                    ]}}, "status": {"status_str": "success", "completed": True}}
                }).encode()
            if path.startswith("/view"):
                return 200, "image/png", _png_bytes(COMFY_PADDED)
            raise AssertionError(path)

        mask = Image.new("L", CROP, 0)
        for x in range(5, 15):
            for y in range(5, 15):
                mask.putpixel((x, y), 255)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1",
                output_node_id="2", poll_interval_s=0.02,
            )
            adapter.generate(_solid(CROP), mask)

        # pull the PNG out of the multipart body and check its alpha channel:
        # editable (mask 255) → transparent (alpha 0), per LoadImage 1 - alpha
        raw = captured["raw"]
        marker = b"Content-Type: image/png\r\n\r\n"
        self.assertIn(marker, raw)
        png = raw.split(marker, 1)[1].split(b"\r\n--", 1)[0]
        uploaded = Image.open(io.BytesIO(png))
        self.assertEqual(uploaded.mode, "RGBA")
        self.assertEqual(uploaded.size, COMFY_PADDED)
        alpha = uploaded.getchannel("A")
        self.assertEqual(alpha.getpixel((10, 10)), 0)     # inside mask → transparent
        self.assertEqual(alpha.getpixel((1, 1)), 255)     # outside → opaque

    def test_prompt_400_node_errors_is_rejected(self):
        def handler(method, path, body, headers):
            if path == "/upload/image":
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 400, "application/json", json.dumps(
                    {"error": {"message": "invalid prompt"},
                     "node_errors": {"1": {"errors": [{"message": "bad node"}]}}}
                ).encode()
            raise AssertionError(path)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1"
            )
            with self.assertRaises(EndpointRejected) as ctx:
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("bad node", str(ctx.exception))

    def test_malformed_prompt_response_is_protocol_error(self):
        def handler(method, path, body, headers):
            if path == "/upload/image":
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 200, "application/json", b"not json at all"
            raise AssertionError(path)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1"
            )
            with self.assertRaises(EndpointProtocolError):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_history_error_status_is_rejected(self):
        def handler(method, path, body, headers):
            if path == "/upload/image":
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 200, "application/json", json.dumps(
                    {"prompt_id": "p", "number": 0, "node_errors": {}}
                ).encode()
            if path == "/history/p":
                return 200, "application/json", json.dumps({
                    "p": {"outputs": {}, "status": {
                        "status_str": "error",
                        "messages": [["execution_error", {"exception_message": "VAE died"}]],
                    }}
                }).encode()
            raise AssertionError(path)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1",
                poll_interval_s=0.02,
            )
            with self.assertRaises(EndpointRejected) as ctx:
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
        self.assertIn("VAE died", str(ctx.exception))

    def test_poll_deadline_is_timeout(self):
        def handler(method, path, body, headers):
            if path == "/upload/image":
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 200, "application/json", json.dumps(
                    {"prompt_id": "p", "number": 0, "node_errors": {}}
                ).encode()
            if path == "/history/p":
                return 200, "application/json", b"{}"  # never finishes
            raise AssertionError(path)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1",
                timeout_s=0.3, poll_interval_s=0.02,
            )
            with self.assertRaises(EndpointTimeout):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))

    def test_cancel_during_poll_stops_quickly(self):
        def handler(method, path, body, headers):
            if path == "/upload/image":
                return 200, "application/json", json.dumps(
                    {"name": "c.png", "subfolder": "", "type": "input"}
                ).encode()
            if path == "/prompt":
                return 200, "application/json", json.dumps(
                    {"prompt_id": "p", "number": 0, "node_errors": {}}
                ).encode()
            if path == "/history/p":
                return 200, "application/json", b"{}"  # never finishes
            raise AssertionError(path)

        with FakeServer(handler) as srv:
            adapter = ComfyUIInpaint(
                srv.base_url, self._workflow(), image_node_id="1",
                timeout_s=30, poll_interval_s=0.02,
            )
            adapter.cancel_event = threading.Event()
            timer = threading.Timer(0.15, adapter.cancel_event.set)
            timer.start()
            started = time.monotonic()
            with self.assertRaises(EndpointCancelled):
                adapter.generate(_solid(CROP), Image.new("L", CROP, 255))
            timer.cancel()
        self.assertLess(time.monotonic() - started, 5)

    def test_unknown_image_node_id_fails_fast(self):
        with self.assertRaises(ValueError):
            ComfyUIInpaint("http://127.0.0.1:1", self._workflow(),
                           image_node_id="99")

    def test_connection_refused_is_unavailable(self):
        adapter = ComfyUIInpaint(
            f"http://127.0.0.1:{closed_port()}", self._workflow(),
            image_node_id="1",
        )
        with self.assertRaises(EndpointUnavailable):
            adapter.generate(_solid(CROP), Image.new("L", CROP, 255))


if __name__ == "__main__":
    unittest.main()
