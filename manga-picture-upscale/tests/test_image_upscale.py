
"""Offline tests for the standalone still-image implementation."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from manga_picture_upscale import image_upscale as img  # noqa: E402
from manga_picture_upscale import lint  # noqa: E402
from manga_picture_upscale import runbook  # noqa: E402


class TestBuilders(unittest.TestCase):
    def test_lanczos_is_explicitly_not_a_learned_model(self):
        build = img.build_image_upscale("page.png", "page_2x.png", scale_factor=2,
                                        ffmpeg="ffmpeg-test")
        self.assertEqual(build.commands[0][:4],
                         ["ffmpeg-test", "-y", "-i", "page.png"])
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", build.commands[0])
        self.assertEqual(build.scale_factor, 2)
        for invalid in ("bad", 0, -1, 1.5, True):
            with self.subTest(scale_factor=invalid):
                with self.assertRaises(ValueError):
                    img.build_image_upscale("page.png", "page_2x.png",
                                            scale_factor=invalid)

    def test_quality_and_formats(self):
        jpg = img.build_image_upscale("in.png", "out.jpg", quality=90)
        webp = img.build_image_upscale("in.png", "out.webp", quality=90)
        self.assertIn("-q:v", jpg.commands[0])
        self.assertIn("libwebp", webp.commands[0])
        with self.assertRaises(ValueError):
            img.build_image_upscale("in.png", "out.jpg", quality=101)
        with self.assertRaises(ValueError):
            img.build_image_upscale("in.png", "out.mkv")

    def test_template_requires_input_and_output(self):
        with self.assertRaises(ValueError):
            img.build_image_upscale("in.png", "out.png",
                                    upscale_command="tool {input}")
        build = img.build_image_upscale(
            "in.png", "out.png", scale_factor=2,
            upscale_command="tool -i {input} -o {output} -m {model}",
            model="up2x-latest-conservative.pth")
        self.assertEqual(build.commands[0][-1], "up2x-latest-conservative.pth")
        with self.assertRaises(ValueError):
            img.build_image_upscale("in.png", "out.png",
                                    upscale_command="tool {input} {output} {model}")

    def test_placeholders_in_paths_are_not_replaced_twice(self):
        build = img.build_image_upscale(
            "in{output}.png", "out.png",
            upscale_command="tool -i {input} -o {output}")
        self.assertIn("in{output}.png", build.commands[0])

    def test_strip_ranges_cover_height_without_overlap(self):
        self.assertEqual(img.slice_ranges(2400, 800), [(0, 800), (800, 800), (1600, 800)])
        self.assertEqual(img.slice_ranges(1000, 800), [(0, 800), (800, 200)])
        with self.assertRaises(ValueError):
            img.slice_ranges(100, 80, 80)

    def test_strip_build_slices_and_stitches(self):
        build = img.build_image_upscale("strip.png", "out.png", scale_factor=2,
                                        strip_height=800,
                                        input_height=2400, ffmpeg="ffmpeg-test")
        self.assertGreater(len(build.commands), 3)
        self.assertTrue(any("vstack=inputs=3" in part
                            for command in build.commands for part in command))
        self.assertTrue(build.intermediates)
        with self.assertRaises(ValueError):
            img.build_image_upscale("strip.png", "out.png", strip_height=800)
        with self.assertRaises(ValueError):
            img.build_image_upscale("strip.png", "out.png", strip_height=0)

    def test_overlap_stitch_preserves_every_output_row(self):
        build = img.build_image_upscale(
            "strip.png", "out.png", scale_factor=2, strip_height=800,
            overlap=64, input_height=2400, ffmpeg="ffmpeg-test")
        stitch = build.commands[-1]
        filter_text = stitch[stitch.index("-filter_complex") + 1]
        # First band contributes 800 rows; later bands contribute 736, 736,
        # and the final 128 rows after top-context trimming: 800+736+736+128
        # = 2400 input rows, exactly 4800 rows at 2x.
        self.assertIn("[0:v]copy[v0]", filter_text)
        self.assertEqual(filter_text.count("crop=iw:1472:0:128"), 2)
        self.assertIn("[3:v]crop=iw:256:0:128[v3]", filter_text)
        self.assertIn("vstack=inputs=4", filter_text)

    def test_cbz_contains_sorted_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "002.png").write_bytes(b"two")
            (root / "001.png").write_bytes(b"one")
            archive = img.make_cbz([root / "002.png", root / "001.png"], root / "book.cbz")
            with zipfile.ZipFile(archive) as zf:
                self.assertEqual(zf.namelist(), ["001.png", "002.png"])

    def test_batch_walker_ignores_non_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.PNG").write_bytes(b"b")
            (root / "a.jpg").write_bytes(b"a")
            (root / "notes.txt").write_text("no")
            self.assertEqual([p.name for p in img.list_images(root)], ["a.jpg", "b.PNG"])


class TestLint(unittest.TestCase):
    def test_clean_plan_and_recommendations(self):
        plan = {"mode": "image", "content_type": "manga",
                "upscale_model": "up2x-latest-conservative.pth",
                "scale": 2, "output_container": "png", "strip_height": 2048,
                "overlap": 64}
        findings = lint.lint(plan)
        self.assertFalse([f for f in findings if f.level == "error"])
        self.assertIn("up2x-latest-conservative.pth",
                      runbook.recommended_models("manga")["upscale_models"])

    def test_video_and_interpolation_are_rejected(self):
        codes = {f.code for f in lint.lint({"mode": "video"})}
        self.assertIn("mode-unknown", codes)
        codes = {f.code for f in lint.lint({
            "mode": "image", "interpolate_model": "rife4.25.pkl"})}
        self.assertIn("image-interpolate-model", codes)

    def test_image_fields_are_validated(self):
        for plan, code in [
            ({"output_container": "mkv"}, "image-output-container-unknown"),
            ({"strip_height": 0}, "strip-height-invalid"),
            ({"strip_height": 100, "overlap": 100}, "overlap-invalid"),
            ({"upscale_model": "not-a-model.pth"}, "upscale-model-unknown"),
            ({"scale": 9}, "scale-invalid"),
            ({"upscale_command": "tool {input}"}, "upscale-command-invalid"),
        ]:
            with self.subTest(code=code):
                self.assertIn(code, {f.code for f in lint.lint(plan)})

    def test_model_pin_is_a_warning_not_a_fake_verification(self):
        findings = lint.lint({"upscale_model": "up2x-latest-conservative.pth"})
        self.assertIn("model-unpinned", {f.code for f in findings})


if __name__ == "__main__":
    unittest.main()
