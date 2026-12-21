"""Review session tests (CP-7): navigation, flags, mask precedence,
drawing ops, vision auto-mask, single-page runs, and run-all.

Everything runs headless against fake local HTTP servers — the same
guarantees as the CLI suite, driven through the session API the review
app exposes. No network beyond 127.0.0.1, no model, no display.
"""

from __future__ import annotations

import base64
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from PIL import Image

from redraw_harness import cli
from redraw_harness.review import (
    REVIEW_NAME,
    ReviewSession,
    SessionBusy,
    SessionError,
)
from redraw_harness.vision import VisionSuggester
from tests.fake_server import FakeServer

GREEN = (0, 200, 0, 255)
BLUE = (0, 0, 255, 255)


def _save_png(path: Path, color, size=(64, 64)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGBA", size, color).save(path, format="PNG")


def _save_mask(path: Path, rect=(20, 20, 40, 40), size=(64, 64)) -> None:
    mask = Image.new("L", size, 0)
    for x in range(rect[0], rect[2]):
        for y in range(rect[1], rect[3]):
            mask.putpixel((x, y), 255)
    path.parent.mkdir(parents=True, exist_ok=True)
    mask.save(path, format="PNG")


def _kobold_handler(counter: dict, seen: list | None = None):
    def handler(method, path, body, headers):
        import base64
        payload = json.loads(body)
        counter["requests"] = counter.get("requests", 0) + 1
        if seen is not None:
            seen.append(payload)
        buf = io.BytesIO()
        Image.new("RGB", (payload["width"], payload["height"]),
                  (0, 0, 255)).save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return 200, "application/json", json.dumps({"images": [b64]}).encode()
    return handler


def _vision_handler(method, path, body, headers):
    content = (
        '{"regions":[{"x":5,"y":5,"w":20,"h":20,"kind":"bar",'
        '"confidence":0.9}],"prompt":"fix","notes":"auto"}'
    )
    payload = json.dumps({
        "choices": [{"message": {"role": "assistant", "content": content}}]
    }).encode()
    return 200, "application/json", payload


class ReviewFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png", rect=(20, 20, 40, 40))
        _save_png(self.in_dir / "c.png", GREEN)   # no mask
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def make_session(self, *extra: str, url="http://127.0.0.1:9"):
        parser = cli.build_parser()
        args = parser.parse_args(
            [str(self.in_dir), "-o", str(self.out_dir),
             "--timeout", "20", "--retries", "0", "--url", url, *extra])
        return ReviewSession(args, parser)

    def run_with_server(self, session: ReviewSession, fn, *extra: str):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            session.args.url = srv.base_url
            return fn(*extra)


class TestSessionState(ReviewFixture):
    def test_pages_pair_sources_with_report_and_masks(self):
        s = self.make_session()
        state = s.state()
        self.assertEqual(state["result"], "RedrawReview")
        self.assertEqual([p["source"] for p in state["pages"]],
                         ["a.png", "c.png"])
        by = {p["source"]: p for p in state["pages"]}
        self.assertEqual(by["a.png"]["mask_source"], "sidecar")
        self.assertIsNone(by["c.png"]["mask_source"])
        self.assertEqual(by["a.png"]["status"], "pending")  # no report yet
        self.assertFalse(by["a.png"]["has_result"])

    def test_select_out_of_range_is_404(self):
        s = self.make_session()
        with self.assertRaises(SessionError) as ctx:
            s.select(9)
        self.assertEqual(ctx.exception.http, 404)

    def test_flags_persist_to_review_json(self):
        s = self.make_session()
        s.set_flag(0, "wrong")
        s.set_flag(1, "ok")
        data = json.loads((self.out_dir / REVIEW_NAME).read_text())
        self.assertEqual(data["a.png"]["flag"], "wrong")
        self.assertEqual(data["c.png"]["flag"], "ok")
        # fresh session picks the flags up
        s2 = self.make_session()
        self.assertEqual(s2.state()["flags"], {"ok": 1, "wrong": 1})
        # unflag
        s.set_flag(0, None)
        self.assertIsNone(s.page_state(0)["flag"])

    def test_bad_flag_rejected(self):
        s = self.make_session()
        with self.assertRaises(SessionError):
            s.set_flag(0, "maybe")


class TestMaskEditing(ReviewFixture):
    def test_brush_and_eraser_through_session(self):
        s = self.make_session()
        r = s.mask_op(1, "brush", [[10, 10], [30, 10]], radius=5)
        self.assertTrue(r["dirty"])
        mask = Image.open(io.BytesIO(base64.b64decode(r["mask"])))
        self.assertEqual(mask.getpixel((20, 10)), 255)
        self.assertEqual(mask.getpixel((5, 5)), 0)
        # erase the same area back off
        r = s.mask_op(1, "eraser", [[10, 10], [30, 10]], radius=8)
        self.assertIsNone(r["bbox"])
        self.assertTrue(s.page_state(1)["dirty"])

    def test_lasso_and_validation(self):
        s = self.make_session()
        r = s.mask_op(1, "lasso",
                      [[5, 5], [40, 5], [40, 40], [5, 40]], radius=1)
        self.assertEqual(r["bbox"], (5, 5, 41, 41))
        with self.assertRaises(SessionError):
            s.mask_op(1, "lasso", [[1, 1], [2, 2]], radius=1)
        with self.assertRaises(SessionError):
            s.mask_op(1, "brush", [], radius=1)
        with self.assertRaises(SessionError):
            s.mask_op(1, "spray", [[1, 1]], radius=5)
        with self.assertRaises(SessionError):
            s.mask_op(1, "brush", [[1, 1]], radius=0)

    def test_undo_and_reset(self):
        s = self.make_session()
        s.mask_op(1, "brush", [[20, 20]], radius=6)
        r = s.mask_undo(1)
        self.assertTrue(r["undone"])
        self.assertIsNone(r["bbox"])
        # reset drops unsaved edits and reloads from disk (no mask → blank)
        s.mask_op(1, "brush", [[20, 20]], radius=6)
        r = s.mask_reset(1)
        self.assertFalse(r["dirty"])
        self.assertIsNone(r["bbox"])

    def test_save_mask_writes_edited_masks_and_wins_lookup(self):
        s = self.make_session()
        s.mask_op(0, "brush", [[2, 2]], radius=4)   # sidecar page, edited
        saved = s.save_mask(0)
        self.assertEqual(saved["path"], "edited_masks/a.mask.png")
        path = self.out_dir / saved["path"]
        self.assertTrue(path.is_file())
        self.assertEqual(Image.open(path).mode, "L")
        self.assertFalse(s.page_state(0)["dirty"])
        self.assertEqual(s.page_state(0)["mask_source"], "edited")
        # a brand-new session now prefers the edited mask over the sidecar
        s2 = self.make_session()
        self.assertEqual(s2.page_state(0)["mask_source"], "edited")
        with Image.open(path) as m:
            self.assertEqual(m.getpixel((2, 2)), 255)

    def test_automask_needs_vision_then_works(self):
        s = self.make_session()
        with self.assertRaises(SessionError) as ctx:
            s.automask(1)
        self.assertEqual(ctx.exception.http, 422)

        s2 = self.make_session("--vision-url", "http://127.0.0.1:9")
        with FakeServer(_vision_handler) as vision:
            # rebuild the suggester against the fake server
            s2._suggester = VisionSuggester(vision.base_url,
                                            model="vision", timeout_s=10)
            r = s2.automask(1)
        self.assertEqual(len(r["suggestion"]["regions"]), 1)
        self.assertTrue(r["dirty"])
        mask = Image.open(io.BytesIO(base64.b64decode(r["mask"])))
        self.assertEqual(mask.getpixel((10, 10)), 255)  # inside suggestion
        self.assertEqual(mask.getpixel((50, 50)), 0)


class TestRuns(ReviewFixture):
    def test_run_page_empty_mask_rejected(self):
        s = self.make_session()
        with self.assertRaises(SessionError) as ctx:
            s.run_page(1)
        self.assertEqual(ctx.exception.http, 422)

    def test_run_page_repairs_and_upserts_report(self):
        s = self.make_session()
        s.mask_op(1, "lasso", [[20, 20], [40, 20], [40, 40], [20, 40]],
                  radius=1)
        entry = self.run_with_server(s, s.run_page, 1)
        self.assertEqual(entry["status"], "ok")
        self.assertTrue(entry["verified"])
        self.assertEqual(entry["mask_source"], "edited")
        self.assertEqual(entry["mask"], "edited_masks/c.mask.png")
        self.assertTrue((self.out_dir / "c.png").is_file())
        # outside the drawn mask the source pixels survive
        out = Image.open(self.out_dir / "c.png").convert("RGBA")
        self.assertEqual(out.getpixel((30, 30)), BLUE)
        self.assertEqual(out.getpixel((2, 2)), GREEN)
        # report.json written with counts + mask_source
        report = json.loads((self.out_dir / cli.REPORT_NAME).read_text())
        self.assertEqual(report["counts"],
                         {"ok": 1, "skipped": 0, "failed": 0, "no_mask": 0})
        self.assertEqual(report["results"][0]["mask_source"], "edited")

    def test_run_page_sidecar_used_when_not_edited(self):
        s = self.make_session()
        entry = self.run_with_server(s, s.run_page, 0)
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["mask_source"], "sidecar")
        self.assertEqual(entry["mask"], "a.mask.png")

    def test_run_page_dead_endpoint_records_failure(self):
        s = self.make_session()  # url points at a closed port
        s.mask_op(1, "brush", [[20, 20]], radius=6)
        entry = s.run_page(1)
        self.assertEqual(entry["status"], "failed")
        self.assertIn("EndpointUnavailable", entry["error_type"])
        report = json.loads((self.out_dir / cli.REPORT_NAME).read_text())
        self.assertEqual(report["counts"],
                         {"ok": 0, "skipped": 0, "failed": 1, "no_mask": 0})

    def test_run_page_refuses_while_busy(self):
        s = self.make_session()
        s._lock.acquire()
        try:
            with self.assertRaises(SessionBusy):
                s.run_page(0)
        finally:
            s._lock.release()

    def test_run_all_background_thread(self):
        s = self.make_session()
        with FakeServer(_kobold_handler(self.counter)) as srv:
            s.args.url = srv.base_url
            status = s.start_run_all()
            self.assertTrue(status["running"])
            deadline = monotonic() + 30
            while s.run_status()["running"] and monotonic() < deadline:
                sleep(0.05)
        final = s.run_status()
        self.assertFalse(final["running"])
        self.assertEqual(final["exit_code"], 0)
        # only a.png has a mask → one inpaint request; c.png is no_mask
        self.assertEqual(self.counter["requests"], 1)
        report = json.loads((self.out_dir / cli.REPORT_NAME).read_text())
        self.assertEqual(report["counts"],
                         {"ok": 1, "skipped": 0, "failed": 0, "no_mask": 1})
        # session report view refreshed after the run
        self.assertEqual(s.page_state(0)["status"], "ok")
        self.assertEqual(s.page_state(1)["status"], "no_mask")

    def test_run_all_refuses_while_busy(self):
        s = self.make_session()
        s._lock.acquire()
        try:
            with self.assertRaises(SessionBusy):
                s.start_run_all()
        finally:
            s._lock.release()


class TestArgvReconstruction(ReviewFixture):
    def test_argv_from_args_forwards_non_defaults(self):
        parser = cli.build_parser()
        args = parser.parse_args([
            str(self.in_dir), "-o", str(self.out_dir),
            "--url", "http://127.0.0.1:6000", "--mode", "mosaic",
            "--prompt", "repair", "--retries", "0",
            "--authorize-suggested-masks",
        ])
        argv = cli.argv_from_args(args, parser)
        self.assertEqual(argv[:3],
                         [str(self.in_dir), "-o", str(self.out_dir)])
        self.assertIn("--url", argv)
        self.assertIn("http://127.0.0.1:6000", argv)
        self.assertIn("--mode", argv)
        self.assertIn("mosaic", argv)
        self.assertIn("--prompt", argv)
        self.assertIn("--authorize-suggested-masks", argv)
        self.assertNotIn("--context-px", argv)   # untouched default

    def test_argv_roundtrip_reproduces_settings(self):
        parser = cli.build_parser()
        argv = [str(self.in_dir), "-o", str(self.out_dir),
                "--url", "http://127.0.0.1:6000", "--retries", "0"]
        args = parser.parse_args(argv)
        rebuilt = cli.argv_from_args(args, parser)
        args2 = cli.build_parser().parse_args(rebuilt)
        self.assertEqual(args2.url, args.url)
        self.assertEqual(args2.retries, args.retries)
        self.assertEqual(args2.in_dir, args.in_dir)
        self.assertEqual(args2.out_dir, args.out_dir)


if __name__ == "__main__":
    unittest.main()
