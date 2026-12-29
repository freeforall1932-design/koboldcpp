"""Integration-slot tests (CP-3, prepared): health, CORS, auth, the redraw
job, and the error mapping — all against a local slot with an in-process
fake endpoint. The owner still names the real slot/port; nothing here wires
an extension.
"""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
import urllib.request

from PIL import Image

from redraw_harness.errors import EndpointUnavailable
from redraw_harness.server import RedrawSlot

GREEN = (0, 200, 0, 255)
BLUE = (0, 0, 255, 255)
SIZE = (64, 64)


class SolidEndpoint:
    """In-process fake: 'redraws' any crop to solid blue."""

    name = "solid-fake"

    def generate(self, image, mask):
        return Image.new("RGB", image.size, (0, 0, 255))


class RogueEndpoint:
    """Violates outside-mask preservation on purpose."""

    name = "rogue-fake"

    def generate(self, image, mask):
        return Image.new("RGB", image.size, (255, 0, 0))


class DeadEndpoint:
    name = "dead-fake"

    def generate(self, image, mask):
        raise EndpointUnavailable("backend is down")


def _original() -> Image.Image:
    return Image.new("RGBA", SIZE, GREEN)


def _mask_bytes(rect=(20, 20, 40, 40)) -> bytes:
    mask = Image.new("L", SIZE, 0)
    for x in range(rect[0], rect[2]):
        for y in range(rect[1], rect[3]):
            mask.putpixel((x, y), 255)
    buf = io.BytesIO()
    mask.save(buf, format="PNG")
    return buf.getvalue()


def _image_bytes() -> bytes:
    buf = io.BytesIO()
    _original().save(buf, format="PNG")
    return buf.getvalue()


def _multipart(fields: dict[str, bytes]) -> tuple[bytes, str]:
    boundary = "testboundary123"
    parts = []
    for name, value in fields.items():
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n'.encode()
            + value
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _request(url: str, *, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


class TestRedrawSlot(unittest.TestCase):
    def _slot(self, endpoint=None, **kwargs) -> RedrawSlot:
        slot = RedrawSlot(endpoint or SolidEndpoint(), **kwargs)
        slot.start()
        self.addCleanup(slot.stop)
        return slot

    # -- health / CORS ------------------------------------------------------

    def test_health_endpoint(self):
        slot = self._slot()
        status, body, headers = _request(f"{slot.base_url}/api/extra/version")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["result"], "RedrawHarness")
        self.assertEqual(payload["slot"], "redraw")
        self.assertEqual(payload["version"], "0.1.0")
        self.assertIn("Access-Control-Allow-Origin", headers)
        self.assertIn("X-Redraw-Token", headers["Access-Control-Allow-Headers"])

    def test_options_preflight_returns_204_with_cors(self):
        slot = self._slot()
        status, body, headers = _request(
            f"{slot.base_url}/api/redraw",
            data=b"", method="OPTIONS",
            headers={"Origin": "chrome-extension://abc"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(body, b"")
        # No allowlist configured: wildcard, never an echoed arbitrary origin.
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertIn("POST", headers["Access-Control-Allow-Methods"])

    def test_cors_allowlist_echoes_only_listed_origin(self):
        slot = self._slot(cors_origins=("chrome-extension://abc",))
        status, _, headers = _request(
            f"{slot.base_url}/api/redraw",
            data=b"", method="OPTIONS",
            headers={"Origin": "chrome-extension://abc"},
        )
        self.assertEqual(status, 204)
        self.assertEqual(headers["Access-Control-Allow-Origin"],
                         "chrome-extension://abc")
        # An unlisted origin gets no allow header: the browser blocks it.
        status, _, headers = _request(
            f"{slot.base_url}/api/redraw",
            data=b"", method="OPTIONS",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 204)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_unknown_route_is_404_json(self):
        slot = self._slot()
        status, body, _ = _request(f"{slot.base_url}/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("error", json.loads(body))

    # -- the redraw job -----------------------------------------------------

    def test_redraw_returns_verified_png(self):
        slot = self._slot()
        data, content_type = _multipart({
            "image": _image_bytes(),
            "mask": _mask_bytes(),
        })
        status, body, headers = _request(
            f"{slot.base_url}/api/redraw",
            data=data, headers={"Content-Type": content_type},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")

        result = Image.open(io.BytesIO(body)).convert("RGBA")
        self.assertEqual(result.size, SIZE)
        # outside the mask: original green; inside: the redrawn blue
        self.assertEqual(result.getpixel((2, 2)), GREEN)
        self.assertEqual(result.getpixel((62, 62)), GREEN)
        self.assertEqual(result.getpixel((30, 30)), BLUE)

    def test_missing_mask_field_is_400(self):
        slot = self._slot()
        data, content_type = _multipart({"image": _image_bytes()})
        status, body, _ = _request(
            f"{slot.base_url}/api/redraw",
            data=data, headers={"Content-Type": content_type},
        )
        self.assertEqual(status, 400)
        self.assertIn("mask", json.loads(body)["error"])

    def test_non_multipart_post_is_400(self):
        slot = self._slot()
        status, body, _ = _request(
            f"{slot.base_url}/api/redraw",
            data=b"{}", headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

    def test_hostile_endpoint_cannot_touch_outside_mask(self):
        """Even an endpoint that returns garbage everywhere is defused by
        local compositing: the slot answers 200 and outside-mask pixels are
        byte-identical to the input (the CP-0 contract, end to end)."""
        slot = self._slot(RogueEndpoint())
        data, content_type = _multipart({
            "image": _image_bytes(),
            "mask": _mask_bytes(),
        })
        status, body, _ = _request(
            f"{slot.base_url}/api/redraw",
            data=data, headers={"Content-Type": content_type},
        )
        self.assertEqual(status, 200)
        result = Image.open(io.BytesIO(body)).convert("RGBA")
        self.assertEqual(result.getpixel((2, 2)), GREEN)     # outside intact
        self.assertEqual(result.getpixel((62, 62)), GREEN)   # outside intact
        self.assertEqual(result.getpixel((30, 30)), (255, 0, 0, 255))  # inside

    def test_preservation_failure_maps_to_422(self):
        """Defense-in-depth branch: if verification ever failed, the slot
        answers 422 with JSON, never a partial image."""
        from unittest import mock

        from redraw_harness.composite import PreservationError

        slot = self._slot()
        data, content_type = _multipart({
            "image": _image_bytes(),
            "mask": _mask_bytes(),
        })
        with mock.patch(
            "redraw_harness.server.repair_image",
            side_effect=PreservationError("pixel diff outside approved mask"),
        ):
            status, body, _ = _request(
                f"{slot.base_url}/api/redraw",
                data=data, headers={"Content-Type": content_type},
            )
        self.assertEqual(status, 422)
        self.assertIn("outside approved mask", json.loads(body)["error"])

    def test_endpoint_failure_is_502(self):
        slot = self._slot(DeadEndpoint())
        data, content_type = _multipart({
            "image": _image_bytes(),
            "mask": _mask_bytes(),
        })
        status, body, _ = _request(
            f"{slot.base_url}/api/redraw",
            data=data, headers={"Content-Type": content_type},
        )
        self.assertEqual(status, 502)
        self.assertIn("EndpointUnavailable", json.loads(body)["error"])

    # -- auth ---------------------------------------------------------------

    def test_token_guards_every_api_route(self):
        slot = self._slot(token="s3cret")
        # health without token → 401 (contract: all /api/* when token set)
        status, _, _ = _request(f"{slot.base_url}/api/extra/version")
        self.assertEqual(status, 401)
        # wrong token → 401
        status, _, _ = _request(
            f"{slot.base_url}/api/extra/version",
            headers={"X-Redraw-Token": "nope"},
        )
        self.assertEqual(status, 401)
        # correct header → 200
        status, body, _ = _request(
            f"{slot.base_url}/api/extra/version",
            headers={"X-Redraw-Token": "s3cret"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["slot"], "redraw")
        # correct token via query string → 200
        status, _, _ = _request(f"{slot.base_url}/api/extra/version?token=s3cret")
        self.assertEqual(status, 200)
        # redraw without token → 401 before any body is read
        status, _, _ = _request(f"{slot.base_url}/api/redraw", data=b"",
                                headers={"Content-Type": "application/json"})
        self.assertEqual(status, 401)

    def test_no_token_allows_anonymous_access(self):
        slot = self._slot()
        status, _, _ = _request(f"{slot.base_url}/api/extra/version")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
