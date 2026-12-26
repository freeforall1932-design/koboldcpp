"""Estimator tests: Colab-T4-class crash shapes + honest unknowns.

The estimator is a heuristic (documented as such in its output), so
these tests pin the *rules* — 4K learned upscale fails, tall strips
without slicing caution, sub-30 fps interpolation gets a quality
note, learned-path time stays unestimated — not exact runtimes.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from real_video_enhancer.estimate import estimate_render  # noqa: E402


class TestEstimateRender(unittest.TestCase):
    def test_small_anime_job_likely_ok(self):
        est = estimate_render(
            width=854, height=480, fps=24, duration_seconds=90,
            scale_factor=2, interpolate_factor=2,
            interpolation_mode="rve", learned=True,
            content_type="anime")
        self.assertEqual(est["verdict"], "likely_ok")
        self.assertEqual((est["output_width"], est["output_height"]),
                         (1708, 960))
        self.assertEqual(est["output_fps"], 48)
        self.assertEqual(est["frames_out"], 90 * 24 * 2)
        self.assertTrue(est["verdict_is_heuristic"])
        # Sub-30 fps: quality note, not a crash verdict.
        self.assertTrue(any("sub-30" in n for n in est["quality_notes"]))

    def test_4k_learned_upscale_likely_to_fail_on_t4(self):
        est = estimate_render(
            width=1920, height=1080, fps=24, duration_seconds=60,
            scale_factor=2, learned=True)
        self.assertEqual(est["verdict"], "likely_to_fail")
        self.assertEqual(est["vram_risk"], "high")
        self.assertEqual(est["min_free_gb"], 25)  # runbook 4K scratch rule
        self.assertTrue(any("OOM" in r for r in est["reasons"]))

    def test_cpu_template_has_no_vram_risk(self):
        est = estimate_render(width=640, height=360, fps=24,
                              duration_seconds=3, scale_factor=2,
                              encoder="libx264")
        self.assertEqual(est["vram_risk"], "not_applicable")
        rng = est["time_estimate"]["estimated_seconds_range"]
        self.assertIsNotNone(rng)
        self.assertLessEqual(rng[0], rng[1])

    def test_learned_time_is_not_invented(self):
        est = estimate_render(width=640, height=360, fps=24,
                              duration_seconds=60, learned=True)
        self.assertIsNone(
            est["time_estimate"]["estimated_seconds_range"])
        self.assertIn("NOT", est["time_estimate"]["basis"])

    def test_tall_strip_without_slicing_cautions(self):
        est = estimate_render(kind="image", width=800, height=12000,
                              scale_factor=2, learned=True)
        self.assertNotEqual(est["verdict"], "likely_ok")
        self.assertTrue(any("strip_height" in r for r in est["reasons"]))
        sliced = estimate_render(kind="image", width=800, height=12000,
                                 scale_factor=2, learned=True,
                                 strip_height=2048)
        # Slicing bounds what one invocation holds (a band, not the
        # whole strip): caution remains, likely_to_fail does not.
        self.assertEqual(sliced["verdict"], "caution")
        self.assertEqual(sliced["vram_risk"], "moderate")

    def test_unknown_probe_stays_unknown(self):
        est = estimate_render()
        self.assertIsNone(est["output_width"])
        self.assertIsNone(est["processed_megapixels"])
        self.assertEqual(est["verdict"], "likely_ok")

    def test_tensorrt_scratch_minimum(self):
        est = estimate_render(width=640, height=360, learned=True,
                              backend="tensorrt")
        self.assertEqual(est["min_free_gb"], 16)


if __name__ == "__main__":
    unittest.main()
