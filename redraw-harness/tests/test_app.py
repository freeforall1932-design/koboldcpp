"""Review app HTTP tests (CP-7): the browser-facing surface.

Boots ``create_server`` on an ephemeral port and drives it with urllib —
same pattern as magnet-excavator's GUI tests. Covers page serving, state,
drawing ops through HTTP (server-side masktools), flags, and a full
single-page run against a fake endpoint. No display, no network beyond
127.0.0.1.
"""

from __future__ import annotations

import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from redraw_harness import app, cli
from redraw_harness.review import ReviewSession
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


def _kobold_handler(counter: dict):
    def handler(method, path, body, headers):
        import base64
        payload = json.loads(body)
        counter["requests"] = counter.get("requests", 0) + 1
        buf = io.BytesIO()
        Image.new("RGB", (payload["width"], payload["height"]),
                  (0, 0, 255)).save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return 200, "application/json", json.dumps({"images": [b64]}).encode()
    return handler


class AppFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png")
        _save_png(self.in_dir / "c.png", GREEN)
        self.counter: dict = {}

        parser = cli.build_parser()
        self.args = parser.parse_args(
            [str(self.in_dir), "-o", str(self.out_dir),
             "--timeout", "20", "--retries", "0"])
        self.parser = parser
        self.session = ReviewSession(self.args, parser)
        self.server = app.create_server(self.session, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def get(self, path: str):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def post(self, path: str, payload: dict | None = None):
        data = json.dumps(payload if payload is not None else {}).encode()
        req = urllib.request.Request(
            self.base + path, data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode())
            except Exception:
                body = {}
            return e.code, body


class TestAppSurface(AppFixture):
    def test_home_page_and_health(self):
        status, body, headers = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        html = body.decode()
        self.assertIn("redraw review", html)
        self.assertIn("/api/mask/op", html)

        status, body, _ = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"], "RedrawReview")

    def test_state_lists_pages(self):
        status, body, _ = self.get("/api/state")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual([p["source"] for p in state["pages"]],
                         ["a.png", "c.png"])
        self.assertEqual(state["pages"][0]["mask_source"], "sidecar")
        self.assertFalse(state["run"]["running"])

    def test_page_detail_and_images(self):
        status, body, _ = self.get("/api/page?i=0")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(detail["size"], [64, 64])

        status, body, headers = self.get("/img/source?i=0")
        self.assertEqual(status, 200)
        self.assertIn("image/png", headers["Content-Type"])

        # no result yet → 404 with a friendly error
        status, body, _ = self.get("/img/result?i=0")
        self.assertEqual(status, 404)
        self.assertIn("no result yet", json.loads(body)["error"])

        status, body, headers = self.get("/img/mask?i=1")
        self.assertEqual(status, 200)
        self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")

        status, _, _ = self.get("/api/page?i=99")
        self.assertEqual(status, 404)

    def test_unknown_routes(self):
        status, _, _ = self.get("/nope")
        self.assertEqual(status, 404)
        status, data = self.post("/nope", {})
        self.assertEqual(status, 404)


class TestDrawingOverHttp(AppFixture):
    def test_brush_op_updates_server_mask(self):
        status, data = self.post("/api/mask/op", {
            "i": 1, "tool": "brush", "points": [[10, 10], [40, 10]],
            "radius": 6})
        self.assertEqual(status, 200)
        self.assertTrue(data["dirty"])
        # the server-side mask really changed
        status, body, _ = self.get("/img/mask?i=1")
        mask = Image.open(io.BytesIO(body))
        self.assertEqual(mask.getpixel((25, 10)), 255)
        self.assertEqual(mask.getpixel((25, 50)), 0)
        # undo reverts it
        status, data = self.post("/api/mask/undo", {"i": 1})
        self.assertEqual(status, 200)
        self.assertTrue(data["undone"])
        status, body, _ = self.get("/img/mask?i=1")
        mask = Image.open(io.BytesIO(body))
        self.assertIsNone(mask.getbbox())

    def test_lasso_op_and_validation_errors(self):
        status, data = self.post("/api/mask/op", {
            "i": 1, "tool": "lasso",
            "points": [[5, 5], [40, 5], [40, 40], [5, 40]], "radius": 1})
        self.assertEqual(status, 200)
        self.assertEqual(data["bbox"], [5, 5, 41, 41])
        # JSON body errors → 400
        status, data = self.post("/api/mask/op", {
            "i": 1, "tool": "brush", "points": [], "radius": 5})
        self.assertEqual(status, 400)
        # bad index → 404
        status, data = self.post("/api/mask/op", {
            "i": 42, "tool": "brush", "points": [[1, 1]], "radius": 5})
        self.assertEqual(status, 404)

    def test_flag_persisted_to_disk(self):
        status, data = self.post("/api/flag", {"i": 0, "flag": "wrong"})
        self.assertEqual(status, 200)
        self.assertEqual(data["flag"], "wrong")
        flags = json.loads((self.out_dir / "review.json").read_text())
        self.assertEqual(flags["a.png"]["flag"], "wrong")

    def test_save_mask_endpoint(self):
        self.post("/api/mask/op", {
            "i": 1, "tool": "brush", "points": [[8, 8]], "radius": 4})
        status, data = self.post("/api/mask/save", {"i": 1})
        self.assertEqual(status, 200)
        self.assertEqual(data["path"], "edited_masks/c.mask.png")
        self.assertTrue((self.out_dir / data["path"]).is_file())


class TestRunsOverHttp(AppFixture):
    def test_run_page_end_to_end(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            self.args.url = srv.base_url
            status, data = self.post("/api/run/page",
                                     {"i": 0, "prompt": None})
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")
        self.assertTrue(data["verified"])
        self.assertEqual(self.counter["requests"], 1)
        self.assertTrue((self.out_dir / "a.png").is_file())
        # result now served
        status, body, _ = self.get("/img/result?i=0")
        self.assertEqual(status, 200)
        report = json.loads((self.out_dir / "report.json").read_text())
        self.assertEqual(report["counts"],
                         {"ok": 1, "skipped": 0, "failed": 0, "no_mask": 0})

    def test_run_page_empty_mask_is_422(self):
        status, data = self.post("/api/run/page", {"i": 1})
        self.assertEqual(status, 422)
        self.assertIn("empty", data["error"])

    def test_run_all_reports_busy_then_completes(self):
        self.session._lock.acquire()   # simulate a running batch
        try:
            status, data = self.post("/api/run/all", {})
            self.assertEqual(status, 409)
        finally:
            self.session._lock.release()
        # idle status endpoint always answers
        status, body, _ = self.get("/api/run/status")
        self.assertEqual(status, 200)
        self.assertIn("running", json.loads(body))


class TestMain(AppFixture):
    def test_help_exits_zero(self):
        with self.assertRaises(SystemExit) as ctx:
            app.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_missing_in_dir_exits_two(self):
        code = app.main([str(self.root / "ghost"), "-o", str(self.out_dir),
                         "--no-browser"])
        self.assertEqual(code, 2)

    def test_empty_in_dir_exits_two(self):
        empty = self.root / "empty"
        empty.mkdir()
        code = app.main([str(empty), "-o", str(self.out_dir),
                         "--no-browser"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
