"""CP-5 preparation tests: synthetic damage fixtures and benchmark scoring.

Proves the fixture generator damages *only* inside its region (bars, blur,
mosaic incl. irregular blobs), that scoring math is right, and that the
runner records endpoint failures instead of raising. No GPU, no model —
live VRAM/quality numbers remain CP-5-on-owner-hardware.
"""

from __future__ import annotations

import json
import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps

from redraw_harness.benchmark import (
    PSNR_CAP_DB,
    default_fixtures,
    mae_inside,
    peak_vram_mb,
    psnr_inside,
    run_benchmark,
    save_report,
    score,
)
from redraw_harness.errors import EndpointUnavailable
from redraw_harness.fixtures import (
    apply_damage,
    bar_mask,
    blob_mask,
    blur_damage,
    default_specs,
    make_fixture,
    mosaic_damage,
)

SIZE = (64, 64)


def _striped(size=SIZE) -> Image.Image:
    """Patterned image — blur/mosaic are invisible on solid colors."""
    image = Image.new("RGBA", size, (0, 0, 0, 255))
    px = image.load()
    for y in range(size[1]):
        for x in range(size[0]):
            if (x // 4 + y // 4) % 2 == 0:
                px[x, y] = (240, 240, 240, 255)
            else:
                px[x, y] = (20, 20, 200, 255)
    return image


def _assert_outside_identical(case, pristine, damaged, region):
    """Every pixel where region == 0 must be byte-identical."""
    p_px, d_px, r_px = pristine.load(), damaged.load(), region.load()
    for y in range(pristine.size[1]):
        for x in range(pristine.size[0]):
            if not r_px[x, y]:
                case.assertEqual(
                    p_px[x, y], d_px[x, y],
                    f"pixel ({x},{y}) outside region changed",
                )


class TestDamageFixtures(unittest.TestCase):
    def test_bar_damage_is_black_and_mask_scoped(self):
        pristine = _striped()
        damaged, mask = apply_damage(pristine, "bar", side="top",
                                     thickness=10)
        _assert_outside_identical(self, pristine, damaged, mask)
        for x in range(64):
            self.assertEqual(damaged.getpixel((x, 4)), (0, 0, 0, 255))
        self.assertEqual(mask.getpixel((0, 4)), 255)
        self.assertEqual(mask.getpixel((0, 20)), 0)
        self.assertEqual(mask.size, SIZE)

    def test_blur_damage_only_inside_region(self):
        pristine = _striped()
        region = blob_mask(SIZE, seed=3, shape="ellipse")
        damaged, mask = blur_damage(pristine, region, radius=8.0)
        _assert_outside_identical(self, pristine, damaged, mask)
        # somewhere inside the blob the stripes must actually be blurred
        changed = any(
            pristine.getpixel((x, y)) != damaged.getpixel((x, y))
            for y in range(SIZE[1]) for x in range(SIZE[0])
            if mask.getpixel((x, y))
        )
        self.assertTrue(changed, "blur changed nothing inside the region")

    def test_mosaic_damage_only_inside_region(self):
        pristine = _striped()
        region = blob_mask(SIZE, seed=5, shape="polygon")
        damaged, mask = mosaic_damage(pristine, region, block=8)
        _assert_outside_identical(self, pristine, damaged, mask)
        changed = any(
            pristine.getpixel((x, y)) != damaged.getpixel((x, y))
            for y in range(SIZE[1]) for x in range(SIZE[0])
            if mask.getpixel((x, y))
        )
        self.assertTrue(changed, "mosaic changed nothing inside the region")

    def test_blob_mask_is_irregular(self):
        mask = blob_mask(SIZE, seed=1, shape="ellipse")
        self.assertIsNotNone(mask.getbbox())
        self.assertEqual(mask.getpixel((0, 0)), 0)      # bbox corner empty
        self.assertEqual(mask.getpixel((63, 63)), 0)    # …not a full rectangle
        # polygon variant also yields a nonempty, non-full region
        poly = blob_mask(SIZE, seed=2, shape="polygon")
        self.assertIsNotNone(poly.getbbox())
        self.assertLess(sum(1 for p in poly.getdata() if p), 64 * 64)

    def test_same_seed_reproduces_same_mask(self):
        a = blob_mask(SIZE, seed=42, shape="polygon")
        b = blob_mask(SIZE, seed=42, shape="polygon")
        self.assertEqual(a.tobytes(), b.tobytes())

    def test_damage_kind_validation(self):
        with self.assertRaises(ValueError):
            apply_damage(_striped(), "meltdown")
        with self.assertRaises(ValueError):
            apply_damage(_striped(), "blur")  # region required
        with self.assertRaises(ValueError):
            apply_damage(_striped(), "mosaic")
        with self.assertRaises(ValueError):
            bar_mask(SIZE, side="diagonal")

    def test_default_specs_covers_all_kinds(self):
        kinds = {spec["kind"] for spec in default_specs()}
        self.assertEqual(kinds, {"bar", "blur", "mosaic"})
        # matrix includes irregular (blob) regions for blur and mosaic
        blobby = [s for s in default_specs() if isinstance(s["region"], tuple)]
        self.assertGreaterEqual(len(blobby), 4)


class TestScoring(unittest.TestCase):
    def test_perfect_match_hits_psnr_cap_and_zero_mae(self):
        image = _striped()
        region = blob_mask(SIZE, seed=1)
        self.assertEqual(psnr_inside(image, image, region), PSNR_CAP_DB)
        self.assertEqual(mae_inside(image, image, region), 0.0)

    def test_known_error_gives_expected_mae_and_psnr(self):
        pristine = Image.new("RGBA", SIZE, (100, 100, 100, 255))
        result = Image.new("RGBA", SIZE, (110, 110, 110, 255))
        region = bar_mask(SIZE, side="top", thickness=16)
        self.assertAlmostEqual(mae_inside(pristine, result, region), 10.0)
        # mse = 10² per channel → psnr = 10*log10(255²/100)
        expected = 10 * math.log10(255 * 255 / 100)
        self.assertAlmostEqual(
            psnr_inside(pristine, result, region), expected, places=2
        )

    def test_score_reports_zero_outside_for_mask_scoped_damage(self):
        pristine = _striped()
        region = blob_mask(SIZE, seed=7, shape="ellipse")
        damaged, mask = blur_damage(pristine, region, radius=6.0)
        result = score(pristine, damaged, mask)
        self.assertEqual(result["changed_outside"], 0)
        self.assertTrue(result["verified_outside"])
        self.assertGreater(result["changed_inside"], 0)
        self.assertLess(result["psnr_inside"], PSNR_CAP_DB)

    def test_empty_region_rejected(self):
        empty = Image.new("L", SIZE, 0)
        with self.assertRaises(ValueError):
            psnr_inside(_striped(), _striped(), empty)


class SolidEndpoint:
    name = "solid-fake"

    def generate(self, image, mask):
        return Image.new("RGB", image.size, (0, 0, 255))


class DeadEndpoint:
    name = "dead-fake"

    def generate(self, image, mask):
        raise EndpointUnavailable("no backend on this box")


class TestRunner(unittest.TestCase):
    def test_run_benchmark_scores_all_fixtures(self):
        fixtures = default_fixtures(_striped(), seed=0)
        self.assertEqual(len(fixtures), len(default_specs()))
        report = run_benchmark(fixtures, SolidEndpoint())
        self.assertEqual(report.ok_count, len(fixtures))
        for result in report.results:
            self.assertTrue(result.ok, result.error)
            self.assertEqual(result.scores["changed_outside"], 0)
            self.assertTrue(result.scores["verified_outside"])
            self.assertGreaterEqual(result.scores["psnr_inside"], 0)
        # VRAM hook: None without torch/CUDA, a number on a GPU box
        self.assertTrue(report.peak_vram_mb is None
                        or report.peak_vram_mb >= 0)

    def test_run_benchmark_records_endpoint_failure_without_raising(self):
        fixtures = default_fixtures(_striped(), seed=0)
        report = run_benchmark(fixtures, DeadEndpoint())
        self.assertEqual(report.ok_count, 0)
        self.assertTrue(all(
            r.error_type == "EndpointUnavailable" for r in report.results
        ))

    def test_save_report_is_json(self):
        fixtures = default_fixtures(_striped(), seed=0)[:2]
        report = run_benchmark(fixtures, SolidEndpoint())
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "bench.json"
            save_report(report, path)
            data = json.loads(path.read_text())
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["ok"], 2)
        self.assertEqual(len(data["results"]), 2)

    def test_peak_vram_hook_never_fakes_a_number(self):
        value = peak_vram_mb()
        self.assertTrue(value is None or value >= 0)


if __name__ == "__main__":
    unittest.main()
