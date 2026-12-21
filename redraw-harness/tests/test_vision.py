"""Vision layer tests (CP-4 / BACKLOG E-5): suggestion parsing, request
shape, the full error taxonomy, and the approval-gated mask helper.

Everything runs against scripted local HTTP servers; no model, no network
beyond 127.0.0.1.
"""

from __future__ import annotations

import json
import time
import unittest

from PIL import Image

from redraw_harness.errors import (
    EndpointProtocolError,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
)
from redraw_harness.vision import Region, VisionSuggester, VisionSuggestion
from tests.fake_server import FakeServer, closed_port

FENCED = (
    '```json\n'
    '{"regions":[{"x":0,"y":0,"w":64,"h":8,"kind":"bar","confidence":0.93},'
    '{"x":10,"y":20,"w":0,"h":5,"kind":"blur"}],'
    '"prompt":"redraw the top bar","notes":"letterbox"}\n'
    "```"
)


def _completion(content: str) -> bytes:
    return json.dumps({
        "choices": [{"message": {"role": "assistant", "content": content}}],
    }).encode()


def _image() -> Image.Image:
    return Image.new("RGB", (64, 64), (10, 200, 10))


class TestSuggestionParsing(unittest.TestCase):
    def _suggest(self, content: str) -> VisionSuggestion:
        with FakeServer(lambda *a: (200, "application/json",
                                    _completion(content))) as srv:
            return VisionSuggester(srv.base_url).suggest(_image())

    def test_fenced_json_with_degenerate_region_ignored(self):
        suggestion = self._suggest(FENCED)
        self.assertEqual(len(suggestion.regions), 1)  # w=0 region dropped
        region = suggestion.regions[0]
        self.assertEqual((region.x, region.y, region.w, region.h), (0, 0, 64, 8))
        self.assertEqual(region.kind, "bar")
        self.assertAlmostEqual(region.confidence, 0.93)
        self.assertEqual(suggestion.prompt, "redraw the top bar")
        self.assertEqual(suggestion.notes, "letterbox")

    def test_bare_json_and_embedded_json_both_parse(self):
        bare = self._suggest(
            '{"regions":[[1,2,3,4]],"prompt":null,"notes":null}'
        )
        self.assertEqual(bare.regions[0].bbox, (1, 2, 4, 6))
        self.assertIsNone(bare.prompt)

        embedded = self._suggest(
            'Sure! Damage found: {"regions":[{"x":5,"y":6,"w":7,"h":8}]} '
            "hope that helps."
        )
        self.assertEqual(embedded.regions[0].bbox, (5, 6, 12, 14))

    def test_content_parts_list_supported(self):
        payload = json.dumps({
            "choices": [{"message": {"content": [
                {"type": "text", "text": '{"regions":[]}'},
            ]}}],
        }).encode()
        with FakeServer(lambda *a: (200, "application/json", payload)) as srv:
            suggestion = VisionSuggester(srv.base_url).suggest(_image())
        self.assertTrue(suggestion.empty)

    def test_non_json_reply_is_protocol_error(self):
        with self.assertRaises(EndpointProtocolError):
            self._suggest("the image looks fine to me, no damage at all")

    def test_missing_choices_is_protocol_error(self):
        with FakeServer(lambda *a: (200, "application/json",
                                    b'{"id":"x","object":"chat"}')) as srv:
            with self.assertRaises(EndpointProtocolError):
                VisionSuggester(srv.base_url).suggest(_image())

    def test_bad_region_shape_is_protocol_error(self):
        with self.assertRaises(EndpointProtocolError):
            self._suggest('{"regions":["everything"],"prompt":null}')

    def test_regions_must_be_a_list(self):
        with self.assertRaises(EndpointProtocolError):
            self._suggest('{"regions":{"x":1},"prompt":null}')


class TestRequestShape(unittest.TestCase):
    def test_openai_vision_payload(self):
        seen: dict = {}

        def handler(method, path, body, headers):
            seen["path"] = path
            seen["payload"] = json.loads(body)
            return 200, "application/json", _completion('{"regions":[]}')

        with FakeServer(handler) as srv:
            VisionSuggester(srv.base_url, model="qwen3-vl").suggest(_image())

        self.assertEqual(seen["path"], "/v1/chat/completions")
        payload = seen["payload"]
        self.assertEqual(payload["model"], "qwen3-vl")
        self.assertEqual(payload["temperature"], 0)
        content = payload["messages"][0]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(
            content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        )


class TestErrorTaxonomy(unittest.TestCase):
    def test_refused_connection_is_unavailable(self):
        suggester = VisionSuggester(f"http://127.0.0.1:{closed_port()}")
        with self.assertRaises(EndpointUnavailable):
            suggester.suggest(_image())

    def test_slow_server_is_timeout(self):
        def handler(method, path, body, headers):
            time.sleep(1.5)
            return 200, "application/json", b"{}"

        with FakeServer(handler) as srv:
            suggester = VisionSuggester(srv.base_url, timeout_s=0.3)
            with self.assertRaises(EndpointTimeout):
                suggester.suggest(_image())

    def test_http_500_is_rejected(self):
        with FakeServer(lambda *a: (500, "application/json",
                                    b'{"error":{"message":"boom"}}')) as srv:
            with self.assertRaises(EndpointRejected) as ctx:
                VisionSuggester(srv.base_url).suggest(_image())
        self.assertEqual(ctx.exception.status, 500)

    def test_openai_error_object_is_rejected(self):
        with FakeServer(lambda *a: (
            400, "application/json",
            b'{"error":{"message":"model does not support images"}}',
        )) as srv:
            with self.assertRaises(EndpointRejected) as ctx:
                VisionSuggester(srv.base_url).suggest(_image())
        self.assertIn("does not support images", str(ctx.exception))


class TestApprovalGatedMask(unittest.TestCase):
    def test_to_mask_fills_regions_and_clips_to_size(self):
        suggestion = VisionSuggestion(regions=(
            Region(0, 0, 10, 10, "bar"),
            Region(60, 60, 20, 20, "mosaic"),   # partially outside 64×64
            Region(-5, -5, 8, 8, "blur"),       # partially outside
            Region(50, 1, 0, 5, "degenerate"),  # zero-area: paints nothing
        ))
        mask = suggestion.to_mask((64, 64))
        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.size, (64, 64))
        self.assertEqual(mask.getpixel((5, 5)), 255)
        self.assertEqual(mask.getpixel((63, 63)), 255)   # clipped region filled
        self.assertEqual(mask.getpixel((30, 30)), 0)
        self.assertEqual(mask.getpixel((2, 2)), 255)     # negative-origin clip
        # degenerate rectangle paints nothing (zero-area, even mid-canvas)
        self.assertEqual(mask.getpixel((50, 3)), 0)

    def test_empty_suggestion_yields_empty_mask(self):
        mask = VisionSuggestion(regions=()).to_mask((16, 16))
        self.assertEqual(mask.getbbox(), None)


if __name__ == "__main__":
    unittest.main()
