"""End-to-end batch CLI tests on a fixture folder (CP-2 / BACKLOG B-1..B-6).

Everything runs against a scripted fake KoboldCpp on 127.0.0.1: folder in →
folder out + report.json, source immutability, skip-if-verified re-runs,
tamper → reprocess, one explicit mode, failure isolation, and the
refuse-to-write-into-source guard. No network, no model.
"""

from __future__ import annotations

import hashlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from redraw_harness.cli import main
from tests.fake_server import FakeServer

GREEN = (0, 200, 0, 255)
BLUE = (0, 0, 255, 255)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        import json as json_mod

        payload = json_mod.loads(body)
        counter["requests"] = counter.get("requests", 0) + 1
        size = (payload["width"], payload["height"])
        buf = io.BytesIO()
        Image.new("RGB", size, (0, 0, 255)).save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return 200, "application/json", json_mod.dumps({"images": [b64]}).encode()

    return handler


def _run_cli(in_dir: Path, out_dir: Path, *extra: str) -> int:
    return main([str(in_dir), "-o", str(out_dir), "--timeout", "20",
                 "--retries", "0", *extra])


class TestBatchCli(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        # a.png: sidecar mask next to it
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png")
        # b.png: mask in masks/ subfolder
        _save_png(self.in_dir / "b.png", GREEN)
        _save_mask(self.in_dir / "masks" / "b.png")
        # c.png: no mask at all
        _save_png(self.in_dir / "c.png", GREEN)
        # stray sidecar without an image: must not be treated as an input
        _save_mask(self.in_dir / "orphan.mask.png")
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def _read_report(self) -> dict:
        return json.loads((self.out_dir / "report.json").read_text())

    def _status_map(self, report: dict) -> dict:
        return {e["source"]: e["status"] for e in report["results"]}

    def test_processes_folder_writes_report_and_never_touches_sources(self):
        before = {p.name: _sha256(p) for p in self.in_dir.rglob("*") if p.is_file()}
        with FakeServer(_kobold_handler(self.counter)) as srv:
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url,
                            "--mode", "mosaic")
        self.assertEqual(code, 0)
        self.assertEqual(self.counter["requests"], 2)  # a + b, c has no mask

        report = self._read_report()
        self.assertEqual(report["mode"], "mosaic")
        self.assertEqual(report["counts"],
                         {"ok": 2, "skipped": 0, "failed": 0, "no_mask": 1})
        statuses = self._status_map(report)
        self.assertEqual(statuses, {"a.png": "ok", "b.png": "ok", "c.png": "no_mask"})
        self.assertNotIn("orphan.mask.png", statuses)

        # outputs verified: blue inside the mask rect, original green outside
        for name in ("a.png", "b.png"):
            out = Image.open(self.out_dir / name).convert("RGBA")
            self.assertEqual(out.getpixel((30, 30)), BLUE)
            self.assertEqual(out.getpixel((2, 2)), GREEN)
            self.assertEqual(out.getpixel((62, 62)), GREEN)
        self.assertFalse((self.out_dir / "c.png").exists())

        # sources byte-identical, including the orphan mask and masks/ tree
        after = {p.name: _sha256(p) for p in self.in_dir.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

        # per-file entries carry verification + hashes
        entry = next(e for e in report["results"] if e["source"] == "a.png")
        self.assertEqual(entry["status"], "ok")
        self.assertTrue(entry["verified"])
        self.assertEqual(entry["changed_outside"], 0)
        self.assertTrue(entry["input_hash"].startswith("sha256:"))
        self.assertTrue(entry["output_hash"].startswith("sha256:"))

    def test_rerun_skips_verified_outputs(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
            first = self.counter["requests"]
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)

        self.assertEqual(code, 0)
        self.assertEqual(self.counter["requests"], first)  # no new generation
        report = self._read_report()
        statuses = self._status_map(report)
        self.assertEqual(statuses["a.png"], "skipped")
        self.assertEqual(statuses["b.png"], "skipped")
        self.assertEqual(report["counts"]["skipped"], 2)

    def test_tampered_output_is_reprocessed(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
            first = self.counter["requests"]
            # tamper with one output: different pixels → different hash
            _save_png(self.out_dir / "a.png", (255, 0, 0, 255))
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)

        self.assertEqual(code, 0)
        self.assertEqual(self.counter["requests"], first + 1)  # only a.png redone
        statuses = self._status_map(self._read_report())
        self.assertEqual(statuses["a.png"], "ok")
        self.assertEqual(statuses["b.png"], "skipped")

    def test_force_reprocesses_everything(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
            first = self.counter["requests"]
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url,
                            "--force")
        self.assertEqual(code, 0)
        self.assertEqual(self.counter["requests"], first + 2)

    def test_refuses_to_write_into_source_folder(self):
        code = _run_cli(self.in_dir, self.in_dir)
        self.assertEqual(code, 2)
        # nothing was generated or written into the source folder
        self.assertFalse((self.in_dir / "report.json").exists())

    def test_missing_mask_is_reported_not_guessed(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
        entry = next(e for e in self._read_report()["results"]
                     if e["source"] == "c.png")
        self.assertEqual(entry["status"], "no_mask")
        self.assertEqual(entry["error_type"], "no_mask")

    def test_one_bad_file_fails_without_aborting_the_batch(self):
        # empty mask for a.png → deterministic pipeline failure
        Image.new("L", (64, 64), 0).save(self.in_dir / "a.mask.png")
        with FakeServer(_kobold_handler(self.counter)) as srv:
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)

        self.assertEqual(code, 1)
        statuses = self._status_map(self._read_report())
        self.assertEqual(statuses["a.png"], "failed")
        self.assertEqual(statuses["b.png"], "ok")  # batch continued
        entry = next(e for e in self._read_report()["results"]
                     if e["source"] == "a.png")
        self.assertEqual(entry["attempts"], 1)  # deterministic: no retry
        self.assertIn("ValueError", entry["error_type"])

    def test_unavailable_endpoint_exhausts_retries_and_reports_failure(self):
        from tests.fake_server import closed_port

        code = _run_cli(self.in_dir, self.out_dir,
                        "--url", f"http://127.0.0.1:{closed_port()}",
                        "--retries", "1")
        self.assertEqual(code, 1)
        report = self._read_report()
        self.assertEqual(report["counts"]["failed"], 2)  # a and b both tried
        self.assertTrue(all(e["error_type"] == "EndpointUnavailable"
                            for e in report["results"]
                            if e["status"] == "failed"))

    def test_comfy_requires_workflow_arguments(self):
        code = main([str(self.in_dir), "-o", str(self.out_dir),
                     "--endpoint", "comfy"])
        self.assertEqual(code, 2)


def _completion(content: str) -> bytes:
    return json.dumps({
        "choices": [{"message": {"role": "assistant", "content": content}}],
    }).encode()


class TestCliVisionIsAdvisory(unittest.TestCase):
    """CP-4: a vision URL only adds recorded suggestions; it never changes
    masks, outputs, or the exit code — and being down never blocks inpaint."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png", rect=(20, 20, 40, 40))
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def _read_report(self) -> dict:
        return json.loads((self.out_dir / "report.json").read_text())

    def test_dead_vision_url_does_not_block_inpaint(self):
        from tests.fake_server import closed_port

        with FakeServer(_kobold_handler(self.counter)) as srv:
            code = _run_cli(
                self.in_dir, self.out_dir, "--url", srv.base_url,
                "--vision-url", f"http://127.0.0.1:{closed_port()}",
            )
        self.assertEqual(code, 0)  # exit code unaffected by vision
        self.assertEqual(self.counter["requests"], 1)  # inpaint still ran

        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "ok")
        self.assertTrue(entry["verified"])
        self.assertIsNone(entry["suggestion"])
        self.assertIn("EndpointUnavailable", entry["vision_error"])
        self.assertIn("vision", report)
        # output still comes from the sidecar mask, untouched by vision
        out = Image.open(self.out_dir / "a.png").convert("RGBA")
        self.assertEqual(out.getpixel((30, 30)), BLUE)   # inside mask
        self.assertEqual(out.getpixel((2, 2)), GREEN)    # outside mask

    def test_live_vision_records_suggestion_but_never_applies_it(self):
        def vision_handler(method, path, body, headers):
            self.assertEqual(path, "/v1/chat/completions")
            payload = json.loads(body)
            self.assertEqual(payload["model"], "vision")
            content = (
                '{"regions":[{"x":0,"y":0,"w":10,"h":10,'
                '"kind":"bar","confidence":0.8}],"prompt":"top bar",'
                '"notes":"suggested only"}'
            )
            return 200, "application/json", _completion(content)

        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(vision_handler) as vision:
            code = _run_cli(
                self.in_dir, self.out_dir, "--url", inpaint.base_url,
                "--vision-url", vision.base_url,
            )
        self.assertEqual(code, 0)

        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "ok")
        self.assertIsNone(entry["vision_error"])
        self.assertEqual(report["vision"]["url"], vision.base_url)
        # suggestion recorded…
        regions = entry["suggestion"]["regions"]
        self.assertEqual(regions[0]["kind"], "bar")
        self.assertEqual(entry["suggestion"]["prompt"], "top bar")
        # …but NOT applied: suggested region (0,0)-(10,10) lies outside the
        # approved sidecar mask (20,20)-(40,40), so it must stay original.
        out = Image.open(self.out_dir / "a.png").convert("RGBA")
        self.assertEqual(out.getpixel((5, 5)), GREEN)    # suggestion area
        self.assertEqual(out.getpixel((30, 30)), BLUE)   # approved mask area

    def test_vision_not_configured_leaves_null_fields(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
        report = self._read_report()
        self.assertIsNone(report["vision"])
        entry = report["results"][0]
        self.assertIsNone(entry["suggestion"])
        self.assertIsNone(entry["vision_error"])


class TestSuggestMasksReviewQueue(unittest.TestCase):
    """B-6: ``--suggest-masks`` exports review artifacts for images with
    no sidecar mask — a proposal for a human, never read back in the same
    run, and masked images are unaffected."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png", rect=(20, 20, 40, 40))
        _save_png(self.in_dir / "c.png", GREEN)  # no mask → review queue
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def _read_report(self) -> dict:
        return json.loads((self.out_dir / "report.json").read_text())

    @staticmethod
    def _vision_handler(method, path, body, headers):
        content = (
            '{"regions":[{"x":5,"y":5,"w":20,"h":15,"kind":"mosaic",'
            '"confidence":0.9}],"prompt":"box","notes":"review me"}'
        )
        return 200, "application/json", _completion(content)

    @staticmethod
    def _empty_vision_handler(method, path, body, headers):
        content = (
            '{"regions":[],"prompt":null,"notes":"looks fine"}'
        )
        return 200, "application/json", _completion(content)

    def test_export_for_unmasked_only_and_never_applied(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._vision_handler) as vision:
            code = _run_cli(
                self.in_dir, self.out_dir,
                "--url", inpaint.base_url,
                "--vision-url", vision.base_url,
                "--suggest-masks",
            )
        self.assertEqual(code, 0)

        report = self._read_report()
        by = {e["source"]: e for e in report["results"]}

        # masked image: normal repair, no export
        self.assertEqual(by["a.png"]["status"], "ok")
        self.assertIsNone(by["a.png"]["suggestion_export"])

        # unmasked image: no_mask status, three review files listed
        self.assertEqual(by["c.png"]["status"], "no_mask")
        self.assertEqual(by["c.png"]["suggestion_export"], [
            "suggestions/c.suggestion.mask.png",
            "suggestions/c.suggestion.png",
            "suggestions/c.suggestion.json",
        ])
        # …and NOT applied: no output image for c.png
        self.assertFalse((self.out_dir / "c.png").exists())

        # proposal mask: L-mode, image-sized, region white / rest black
        mask = Image.open(self.out_dir / "suggestions" / "c.suggestion.mask.png")
        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.size, (64, 64))
        self.assertEqual(mask.getpixel((10, 10)), 255)  # inside region
        self.assertEqual(mask.getpixel((50, 50)), 0)    # outside region
        overlay = Image.open(self.out_dir / "suggestions" / "c.suggestion.png")
        self.assertEqual(overlay.size, (64, 64))
        payload = json.loads(
            (self.out_dir / "suggestions" / "c.suggestion.json").read_text())
        self.assertFalse(payload["applied"])
        self.assertEqual(payload["source"], "c.png")
        self.assertEqual(len(payload["regions"]), 1)

        # sources untouched
        self.assertTrue((self.in_dir / "c.png").is_file())
        self.assertFalse((self.in_dir / "c.suggestion.mask.png").exists())

    def test_without_flag_no_suggestion_dir(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._vision_handler) as vision:
            _run_cli(self.in_dir, self.out_dir,
                     "--url", inpaint.base_url,
                     "--vision-url", vision.base_url)
        report = self._read_report()
        by = {e["source"]: e for e in report["results"]}
        self.assertIsNone(by["c.png"]["suggestion_export"])
        self.assertFalse((self.out_dir / "suggestions").exists())
        # the advisory record itself is unchanged
        self.assertEqual(len(by["c.png"]["suggestion"]["regions"]), 1)

    def test_flag_without_vision_url_writes_nothing(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint:
            code = _run_cli(self.in_dir, self.out_dir,
                            "--url", inpaint.base_url, "--suggest-masks")
        self.assertEqual(code, 0)
        self.assertFalse((self.out_dir / "suggestions").exists())

    def test_empty_regions_export_nothing(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._empty_vision_handler) as vision:
            _run_cli(self.in_dir, self.out_dir,
                     "--url", inpaint.base_url,
                     "--vision-url", vision.base_url,
                     "--suggest-masks")
        report = self._read_report()
        by = {e["source"]: e for e in report["results"]}
        self.assertEqual(by["c.png"]["suggestion"]["regions"], [])
        self.assertIsNone(by["c.png"]["suggestion_export"])
        self.assertFalse((self.out_dir / "suggestions").exists())


class TestAuthorizeSuggestedMasks(unittest.TestCase):
    """Policy B / D-10: ``--authorize-suggested-masks`` is an explicit
    per-run authorization — sidecar masks always win, the authorized mask
    goes through the blessed ``to_mask`` path, and every output records
    ``mask_source`` + the flag values in report.json."""

    REGION_OK = {"x": 20, "y": 20, "w": 20, "h": 20,
                 "kind": "bar", "confidence": 0.9}
    REGION_FAR = {"x": 0, "y": 0, "w": 10, "h": 10,
                  "kind": "bar", "confidence": 0.9}
    REGION_LOW = {"x": 35, "y": 35, "w": 15, "h": 15,
                  "kind": "mosaic", "confidence": 0.1}

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "c.png", GREEN)  # no mask → candidate
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def _read_report(self) -> dict:
        return json.loads((self.out_dir / "report.json").read_text())

    @staticmethod
    def _vision(regions):
        def handler(method, path, body, headers):
            content = (
                '{"regions":[' + ",".join(json.dumps(r) for r in regions)
                + '],"prompt":"box","notes":"d10"}'
            )
            return 200, "application/json", _completion(content)
        return handler

    def _run(self, vision_regions, *extra: str):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._vision(vision_regions)) as vision:
            code = _run_cli(
                self.in_dir, self.out_dir,
                "--url", inpaint.base_url,
                "--vision-url", vision.base_url,
                "--authorize-suggested-masks", *extra,
            )
        return code

    def test_authorized_suggestion_becomes_working_mask(self):
        code = self._run([self.REGION_OK])
        self.assertEqual(code, 0)

        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "ok")
        self.assertTrue(entry["verified"])
        self.assertEqual(entry["mask_source"], "vision-suggestion")
        self.assertEqual(entry["mask"], "suggested_masks/c.mask.png")
        self.assertTrue(entry["mask_hash"].startswith("sha256:"))
        self.assertEqual(report["knobs"]["authorize_suggested_masks"], True)
        self.assertEqual(report["knobs"]["min_suggestion_confidence"], 0.0)

        # repaired inside the authorized mask, untouched outside it
        out = Image.open(self.out_dir / "c.png").convert("RGBA")
        self.assertEqual(out.getpixel((30, 30)), BLUE)
        self.assertEqual(out.getpixel((2, 2)), GREEN)
        self.assertEqual(entry["changed_outside"], 0)
        # the authorized mask itself is persisted for audit
        mask = Image.open(self.out_dir / "suggested_masks" / "c.mask.png")
        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.getpixel((30, 30)), 255)
        # sources untouched
        self.assertFalse((self.in_dir / "suggested_masks").exists())

    def test_sidecar_always_wins_over_authorization(self):
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png", rect=(20, 20, 40, 40))
        code = self._run([self.REGION_FAR])
        self.assertEqual(code, 0)

        report = self._read_report()
        by = {e["source"]: e for e in report["results"]}
        # a.png: sidecar mask used; vision's far-away region NOT applied
        self.assertEqual(by["a.png"]["mask_source"], "sidecar")
        out = Image.open(self.out_dir / "a.png").convert("RGBA")
        self.assertEqual(out.getpixel((5, 5)), GREEN)   # vision region
        self.assertEqual(out.getpixel((30, 30)), BLUE)  # sidecar region
        # c.png: no sidecar → authorized path used
        self.assertEqual(by["c.png"]["mask_source"], "vision-suggestion")
        out = Image.open(self.out_dir / "c.png").convert("RGBA")
        self.assertEqual(out.getpixel((5, 5)), BLUE)    # its mask region

    def test_without_flag_images_stay_no_mask(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._vision([self.REGION_OK])) as vision:
            code = _run_cli(self.in_dir, self.out_dir,
                            "--url", inpaint.base_url,
                            "--vision-url", vision.base_url)
        self.assertEqual(code, 0)
        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "no_mask")
        self.assertIsNone(entry["mask_source"])
        self.assertEqual(report["knobs"]["authorize_suggested_masks"], False)
        self.assertFalse((self.out_dir / "suggested_masks").exists())
        self.assertFalse((self.out_dir / "c.png").exists())

    def test_dead_vision_url_falls_back_to_no_mask(self):
        from tests.fake_server import closed_port

        with FakeServer(_kobold_handler(self.counter)) as inpaint:
            code = _run_cli(
                self.in_dir, self.out_dir,
                "--url", inpaint.base_url,
                "--vision-url", f"http://127.0.0.1:{closed_port()}",
                "--authorize-suggested-masks",
            )
        self.assertEqual(code, 0)
        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "no_mask")
        self.assertIn("EndpointUnavailable", entry["vision_error"])
        self.assertFalse((self.out_dir / "suggested_masks").exists())

    def test_confidence_floor_filters_regions(self):
        code = self._run([self.REGION_OK, self.REGION_LOW],
                         "--min-suggestion-confidence", "0.5")
        self.assertEqual(code, 0)
        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "ok")
        self.assertEqual(entry["mask_source"], "vision-suggestion")
        self.assertEqual(report["knobs"]["min_suggestion_confidence"], 0.5)
        out = Image.open(self.out_dir / "c.png").convert("RGBA")
        self.assertEqual(out.getpixel((30, 30)), BLUE)  # kept region
        self.assertEqual(out.getpixel((40, 40)), GREEN)  # below floor

    def test_floor_dropping_everything_is_no_mask(self):
        code = self._run([self.REGION_LOW],
                         "--min-suggestion-confidence", "0.5")
        self.assertEqual(code, 0)
        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "no_mask")
        self.assertIsNone(entry["mask_source"])
        self.assertIn("below --min-suggestion-confidence", entry["error"])
        # the full suggestion is still on record for review
        self.assertEqual(len(entry["suggestion"]["regions"]), 1)
        self.assertFalse((self.out_dir / "suggested_masks").exists())

    def test_flag_without_vision_url_stays_no_mask(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint:
            code = _run_cli(self.in_dir, self.out_dir,
                            "--url", inpaint.base_url,
                            "--authorize-suggested-masks")
        self.assertEqual(code, 0)
        report = self._read_report()
        self.assertEqual(report["results"][0]["status"], "no_mask")
        self.assertFalse((self.out_dir / "suggested_masks").exists())

    def test_authorized_rerun_skips_when_unchanged(self):
        with FakeServer(_kobold_handler(self.counter)) as inpaint, \
                FakeServer(self._vision([self.REGION_OK])) as vision:
            first = _run_cli(
                self.in_dir, self.out_dir,
                "--url", inpaint.base_url,
                "--vision-url", vision.base_url,
                "--authorize-suggested-masks",
            )
            second = _run_cli(
                self.in_dir, self.out_dir,
                "--url", inpaint.base_url,
                "--vision-url", vision.base_url,
                "--authorize-suggested-masks",
            )
        self.assertEqual(first, 0)
        self.assertEqual(second, 0)
        self.assertEqual(self.counter["requests"], 1)  # second run skipped

        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["status"], "skipped")
        self.assertTrue(entry["verified"])
        self.assertEqual(entry["mask_source"], "vision-suggestion")


class TestEditedMasksAndPrompt(unittest.TestCase):
    """CP-7: masks saved by the review app (out_dir/edited_masks/) win
    over sidecars, --prompt reaches the Kobold payload, and report.json
    records the endpoint URL."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        _save_png(self.in_dir / "a.png", GREEN)
        _save_mask(self.in_dir / "a.mask.png", rect=(20, 20, 40, 40))
        self.counter: dict = {}

    def tearDown(self):
        self._tmp.cleanup()

    def _read_report(self) -> dict:
        return json.loads((self.out_dir / "report.json").read_text())

    def test_edited_mask_wins_over_sidecar_and_is_recorded(self):
        # first pass: sidecar repairs the (20,20)-(40,40) region
        with FakeServer(_kobold_handler(self.counter)) as srv:
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
        self.assertEqual(code, 0)
        report = self._read_report()
        self.assertEqual(report["results"][0]["mask_source"], "sidecar")

        # the review app saves an edited mask over a DIFFERENT region
        edited = self.out_dir / "edited_masks" / "a.mask.png"
        _save_mask(edited, rect=(2, 2, 18, 18))
        with FakeServer(_kobold_handler(self.counter)) as srv:
            code = _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url,
                            "--force")
        self.assertEqual(code, 0)
        report = self._read_report()
        entry = report["results"][0]
        self.assertEqual(entry["mask_source"], "edited")
        self.assertEqual(entry["mask"], "edited_masks/a.mask.png")

        # pixels follow the EDITED region: blue at (8,8), green at (30,30)
        out = Image.open(self.out_dir / "a.png").convert("RGBA")
        self.assertEqual(out.getpixel((8, 8)), BLUE)
        self.assertEqual(out.getpixel((30, 30)), GREEN)

    def test_edited_mask_enables_skip_on_verified_rerun(self):
        edited = self.out_dir / "edited_masks" / "a.mask.png"
        _save_mask(edited, rect=(2, 2, 18, 18))
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
        # second run skipped the verified output: exactly one request
        self.assertEqual(self.counter["requests"], 1)
        self.assertEqual(self._read_report()["results"][0]["status"],
                         "skipped")

    def test_prompt_reaches_kobold_payload(self):
        seen: list = []

        def handler(method, path, body, headers):
            import base64
            payload = json.loads(body)
            seen.append(payload)
            buf = io.BytesIO()
            Image.new("RGB", (payload["width"], payload["height"]),
                      (0, 0, 255)).save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return 200, "application/json", \
                json.dumps({"images": [b64]}).encode()

        from redraw_harness.adapters import KoboldCppInpaint
        with FakeServer(handler) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url,
                     "--prompt", "repair the bar, clean linework")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["prompt"], "repair the bar, clean linework")

        # without --prompt the adapter default is sent untouched
        # (--force: the first run's verified output would be skipped)
        seen.clear()
        with FakeServer(handler) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url,
                     "--force")
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["prompt"],
                         KoboldCppInpaint("http://x").prompt)

    def test_report_records_url(self):
        with FakeServer(_kobold_handler(self.counter)) as srv:
            _run_cli(self.in_dir, self.out_dir, "--url", srv.base_url)
        report = self._read_report()
        self.assertEqual(report["url"], srv.base_url)
        self.assertIn("config", report)


if __name__ == "__main__":
    unittest.main()
