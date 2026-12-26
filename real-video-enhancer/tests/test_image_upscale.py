"""Image-mode tests: manga/manhwa still upscaling (standalone half).

Unit tests pin the builders (slice math, lanczos/template paths,
stitch trims), the linter's mode rules, CBZ packing and the batch
CLI's dry-run/skip behaviour. Live tests (skipped only when no
ffmpeg exists, like test_live_encode.py) generate synthetic images
with lavfi and prove a tall strip survives slice→2x→stitch at
exactly 2× height, and that the batch command produces verified
outputs + report + archive.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from real_video_enhancer import cli  # noqa: E402
from real_video_enhancer import encode as enc  # noqa: E402
from real_video_enhancer import image_upscale as img  # noqa: E402
from real_video_enhancer import lint as lint_mod  # noqa: E402
from real_video_enhancer.server import VideoEnhancerSlot  # noqa: E402

FFMPEG = enc.find_ffmpeg()
HAVE_FFMPEG = bool(FFMPEG and Path(FFMPEG).exists())


def codes(findings):
    return {f.code for f in findings}


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class TestSliceRanges(unittest.TestCase):
    def test_even_split_no_overlap(self):
        self.assertEqual(img.slice_ranges(2400, 800),
                         [(0, 800), (800, 800), (1600, 800)])

    def test_short_last_band(self):
        self.assertEqual(img.slice_ranges(1000, 800),
                         [(0, 800), (800, 200)])
        self.assertEqual(img.slice_ranges(300, 800), [(0, 300)])

    def test_overlap_steps_by_difference(self):
        ranges = img.slice_ranges(2400, 800, overlap=64)
        self.assertEqual(ranges[0], (0, 800))
        self.assertEqual(ranges[1], (736, 800))
        # Bands cover the full height with no gaps.
        self.assertEqual(ranges[-1][0] + ranges[-1][1], 2400)
        for (y0, h0), (y1, _h1) in zip(ranges, ranges[1:]):
            self.assertEqual(y1, y0 + h0 - 64)

    def test_invalid_arguments_raise(self):
        with self.assertRaises(ValueError):
            img.slice_ranges(0, 800)
        with self.assertRaises(ValueError):
            img.slice_ranges(100, 0)
        with self.assertRaises(ValueError):
            img.slice_ranges(100, 100, overlap=100)
        with self.assertRaises(ValueError):
            img.slice_ranges(100, 100, overlap=-1)


class TestBuildImageUpscale(unittest.TestCase):
    def test_single_lanczos_png(self):
        build = img.build_image_upscale("page.png", "page_2x.png",
                                        scale_factor=2)
        self.assertEqual(len(build.commands), 1)
        joined = " ".join(build.commands[0])
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", joined)
        self.assertIn("-c:v png", joined)
        self.assertEqual(build.intermediates, [])

    def test_single_webp_is_lossless(self):
        build = img.build_image_upscale("page.png", "page_2x.webp",
                                        scale_factor=2)
        self.assertIn("libwebp", build.commands[0])
        self.assertIn("-lossless", build.commands[0])

    def test_image_quality_percent(self):
        # VideoProc-style Image Quality %: JPEG qscale mapping,
        # WebP -quality, PNG warns it is lossless-only.
        jpg = img.build_image_upscale("page.png", "page_2x.jpg",
                                      scale_factor=2, quality=100)
        self.assertEqual(jpg.commands[0][-3:-1], ["-q:v", "1"])
        jpg90 = img.build_image_upscale("page.png", "page_2x.jpg",
                                        scale_factor=2, quality=90)
        self.assertEqual(jpg90.commands[0][-3:-1], ["-q:v", "4"])
        jpg_default = img.build_image_upscale("page.png", "page_2x.jpg",
                                              scale_factor=2)
        self.assertEqual(jpg_default.commands[0][-3:-1], ["-q:v", "3"])
        webp = img.build_image_upscale("page.png", "page_2x.webp",
                                       scale_factor=2, quality=80)
        self.assertIn("-quality", webp.commands[0])
        self.assertNotIn("-lossless", webp.commands[0])
        png = img.build_image_upscale("page.png", "page_2x.png",
                                      scale_factor=2, quality=90)
        self.assertTrue(any("lossless" in w for w in png.warnings))
        with self.assertRaises(ValueError):
            img.build_image_upscale("page.png", "page_2x.jpg",
                                    scale_factor=2, quality=0)
        with self.assertRaises(ValueError):
            img.build_image_upscale("page.png", "page_2x.jpg",
                                    scale_factor=2, quality=101)

    def test_external_template_path(self):
        build = img.build_image_upscale(
            "page.png", "out.png", scale_factor=2,
            upscale_command="realesrgan-ncnn-vulkan -i {input} "
                            "-o {output} -n anime")
        self.assertEqual(build.commands[0],
                         ["realesrgan-ncnn-vulkan", "-i", "page.png",
                          "-o", "out.png", "-n", "anime"])

    def test_template_model_placeholder(self):
        build = img.build_image_upscale(
            "page.png", "out.png", scale_factor=2,
            upscale_command="my-upscaler -i {input} -o {output} "
                            "-m {model}",
            model="2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth")
        self.assertIn("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                      build.commands[0])
        self.assertNotIn("{model}", " ".join(build.commands[0]))

    def test_template_model_placeholder_requires_model(self):
        with self.assertRaises(ValueError):
            img.build_image_upscale(
                "page.png", "out.png", scale_factor=2,
                upscale_command="my-upscaler -i {input} -o {output} "
                                "-m {model}")

    def test_template_requires_placeholders(self):
        with self.assertRaises(ValueError):
            img.build_image_upscale("a.png", "b.png",
                                    upscale_command="upscale {input}")

    def test_strip_builds_slice_upscale_stitch(self):
        build = img.build_image_upscale(
            "strip.webp", "strip_2x.png", scale_factor=2,
            strip_height=800, input_height=2400)
        # 3 slices/intermediates pairs + 1 stitch.
        self.assertEqual(len(build.commands), 7)
        self.assertEqual(len(build.intermediates), 6)
        crops = [" ".join(c) for c in build.commands
                 if "crop=" in " ".join(c)]
        self.assertEqual(len(crops), 3)
        self.assertIn("crop=iw:800:0:1600", crops[2])
        stitch = build.commands[-1]
        self.assertIn("vstack=inputs=3", " ".join(stitch))
        self.assertEqual(stitch[-1], "strip_2x.png")

    def test_strip_requires_input_height(self):
        with self.assertRaises(ValueError):
            img.build_image_upscale("s.png", "o.png", strip_height=800)

    def test_overlap_trims_at_stitch(self):
        build = img.build_image_upscale(
            "strip.png", "out.png", scale_factor=2, strip_height=800,
            overlap=64, input_height=2400,
            upscale_command="up -i {input} -o {output}")
        # 2400px @800/64 → bands at y=0,736,1472,2208 (4 slices).
        self.assertEqual(len(build.commands), 9)
        stitch = " ".join(build.commands[-1])
        # 64 shared rows x2 = 128 trimmed from each interior edge:
        # tile0 keeps 1600-128, middle tiles keep 1600-256, last 384-128.
        self.assertIn("crop=iw:1472:0:0", stitch)
        self.assertIn("crop=iw:1344:0:128", stitch)
        self.assertIn("crop=iw:256:0:128", stitch)
        for warning in build.warnings:
            self.assertNotIn("too short", warning)

    def test_single_band_shortcircuits_strip(self):
        build = img.build_image_upscale("s.png", "o.png", scale_factor=2,
                                        strip_height=800, input_height=300)
        self.assertEqual(len(build.commands), 1)
        self.assertEqual(build.intermediates, [])


class TestImageLinterRules(unittest.TestCase):
    def lint(self, **overrides):
        plan = {"mode": "image", "output_container": "png",
                "upscale_model": "2x_AnimeJaNai_V2_Compact_36k.pth",
                "free_disk_gb": 50}
        plan.update(overrides)
        return lint_mod.lint(plan)

    def test_clean_image_plan_has_no_errors(self):
        errors = [f for f in self.lint() if f.level == "error"]
        self.assertEqual(errors, [])

    def test_unknown_mode_rejected(self):
        self.assertIn("mode-unknown", codes(self.lint(mode="gif")))

    def test_interpolate_model_rejected_for_images(self):
        self.assertIn("image-interpolate-model",
                      codes(self.lint(interpolate_model="rife4.25.pkl")))

    def test_video_container_rejected_for_images(self):
        self.assertIn("image-output-container-unknown",
                      codes(self.lint(output_container="mkv")))

    def test_bad_strip_height_rejected(self):
        self.assertIn("strip-height-invalid",
                      codes(self.lint(strip_height=0)))
        self.assertIn("strip-height-invalid",
                      codes(self.lint(strip_height="800")))

    def test_unpinned_model_warns_pin_silences(self):
        self.assertIn("model-unpinned", codes(self.lint()))
        pinned = self.lint(model_sha256={
            "2x_AnimeJaNai_V2_Compact_36k.pth": "0" * 64})
        self.assertNotIn("model-unpinned", codes(pinned))

    def test_video_plans_unchanged_but_still_warn_unpinned(self):
        findings = lint_mod.lint({"video_encoder": "libx264",
                                  "interpolate_model": "rife4.25.pkl",
                                  "free_disk_gb": 50})
        self.assertNotIn("mode-unknown", codes(findings))
        self.assertIn("model-unpinned", codes(findings))


class TestCbz(unittest.TestCase):
    def test_make_cbz_sorted_names_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = []
            for name, data in (("002.png", b"two"), ("001.png", b"one")):
                path = root / name
                path.write_bytes(data)
                pages.append(path)
            out = img.make_cbz(pages, root / "chapter.cbz")
            with zipfile.ZipFile(out) as zf:
                self.assertEqual(zf.namelist(), ["001.png", "002.png"])
                self.assertEqual(zf.read("001.png"), b"one")


class TestImageCliDryRun(unittest.TestCase):
    def test_image_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "out.png"
            rc, out, _ = run_cli(["image", "-i", "page.png",
                                  "-o", str(out_path), "--scale", "2x"])
            self.assertEqual(rc, 0, out)
            self.assertFalse(out_path.exists())
            self.assertIn("scale=iw*2:ih*2:flags=lanczos", out)

    def test_image_upscale_model_fills_placeholder(self):
        rc, out, err = run_cli([
            "image", "-i", "page.png", "-o", "out.png",
            "--upscale-command",
            "my-upscaler -i {input} -o {output} -m {model}",
            "--upscale-model",
            "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth"])
        self.assertEqual(rc, 0, err)
        self.assertIn("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth", out)
        self.assertNotIn("{model}", out)

    def test_images_dry_run_lists_and_skips_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.png").write_bytes(b"x")
            (root / "b.webp").write_bytes(b"x")
            (root / "notes.txt").write_text("not an image")
            out_dir = root / "out"
            out_dir.mkdir()
            (out_dir / "a.png").write_bytes(b"already done")
            rc, out, _ = run_cli(["images", str(root), "-o", str(out_dir),
                                  "--json"])
            self.assertEqual(rc, 0, out)
            payload = json.loads(out)
            by_name = {Path(e["input"]).name: e["status"]
                       for e in payload["entries"]}
            self.assertEqual(by_name, {"a.png": "skipped",
                                       "b.webp": "planned"})
            # Dry-run writes no report.
            self.assertFalse((out_dir / "report.json").exists())

    def test_verify_help_and_dry_paths(self):
        for sub in ("image", "images", "verify"):
            with self.subTest(sub=sub):
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        cli.main([sub, "--help"])
                self.assertEqual(ctx.exception.code, 0)


class TestImageSlotEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slot = VideoEnhancerSlot(host="127.0.0.1", port=0).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def _post(self, path, body):
        req = urllib.request.Request(
            self.base + path, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_image_endpoint_builds_commands(self):
        status, payload = self._post("/api/image", {
            "input": "page.png", "output": "page_2x.png", "scale": 2})
        self.assertEqual(status, 200)
        self.assertEqual(payload["scale_factor"], 2)
        self.assertIn("scale=iw*2:ih*2:flags=lanczos",
                      payload["command_lines"][0])

    def test_image_endpoint_requires_paths(self):
        status, payload = self._post("/api/image", {"input": "page.png"})
        self.assertEqual(status, 400)
        self.assertIn("output", payload["error"])

    def test_presets_include_modes(self):
        with urllib.request.urlopen(self.base + "/api/presets",
                                    timeout=10) as resp:
            payload = json.loads(resp.read())
        self.assertEqual(payload["modes"], ["video", "image"])
        self.assertIn("png", payload["image_output_formats"])


def _make_image(ffmpeg, path, size):
    subprocess.run([ffmpeg, "-y", "-f", "lavfi",
                    "-i", f"testsrc=size={size}:rate=1:duration=1",
                    "-frames:v", "1", str(path)],
                   check=True, capture_output=True, timeout=60)


@unittest.skipUnless(HAVE_FFMPEG,
                     f"no ffmpeg binary found (find_ffmpeg() -> {FFMPEG!r})")
class TestLiveImageEncode(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_single_page_2x(self):
        src = self.dir / "page.png"
        _make_image(FFMPEG, src, "640x360")
        dst = self.dir / "page_2x.png"
        rc, _out, err = run_cli(["image", "-i", str(src), "-o", str(dst),
                                 "--scale", "2x", "--ffmpeg", FFMPEG,
                                 "--execute"])
        self.assertEqual(rc, 0, err)
        info = enc.probe_output(FFMPEG, dst)
        self.assertEqual((info["width"], info["height"]), (1280, 720))

    def test_tall_strip_sliced_and_stitched(self):
        src = self.dir / "strip.png"
        _make_image(FFMPEG, src, "320x2400")
        dst = self.dir / "strip_2x.png"
        rc, _out, err = run_cli(["image", "-i", str(src), "-o", str(dst),
                                 "--scale", "2x", "--strip-height", "800",
                                 "--ffmpeg", FFMPEG, "--execute"])
        self.assertEqual(rc, 0, err)
        info = enc.probe_output(FFMPEG, dst)
        # Slice->2x->vstack round-trips height exactly (no seams lost).
        self.assertEqual((info["width"], info["height"]), (640, 4800))

    def test_batch_execute_report_skip_and_cbz(self):
        in_dir = self.dir / "pages"
        in_dir.mkdir()
        _make_image(FFMPEG, in_dir / "001.png", "320x200")
        _make_image(FFMPEG, in_dir / "002.png", "320x200")
        out_dir = self.dir / "out"
        archive = self.dir / "chapter.cbz"
        argv = ["images", str(in_dir), "-o", str(out_dir), "--scale", "2x",
                "--ffmpeg", FFMPEG, "--execute", "--archive", str(archive)]
        rc, out, err = run_cli(argv)
        self.assertEqual(rc, 0, err)
        report = json.loads((out_dir / "report.json").read_text())
        self.assertEqual({e["status"] for e in report["entries"]}, {"done"})
        for name in ("001.png", "002.png"):
            info = enc.probe_output(FFMPEG, out_dir / name)
            self.assertEqual((info["width"], info["height"]), (640, 400))
        with zipfile.ZipFile(archive) as zf:
            self.assertEqual(zf.namelist(), ["001.png", "002.png"])
        # Second run: skip-if-verified, no re-encode.
        rc, out, err = run_cli(argv)
        self.assertEqual(rc, 0, err)
        report = json.loads((out_dir / "report.json").read_text())
        self.assertEqual({e["status"] for e in report["entries"]},
                         {"skipped"})

    def test_verify_scale_contract(self):
        src = self.dir / "page.png"
        _make_image(FFMPEG, src, "320x200")
        dst = self.dir / "page_2x.png"
        self.assertEqual(run_cli(["image", "-i", str(src), "-o", str(dst),
                                  "--scale", "2x", "--ffmpeg", FFMPEG,
                                  "--execute"])[0], 0)
        rc, out, _ = run_cli(["verify", "-i", str(src), "-o", str(dst),
                              "--scale", "2", "--ffmpeg", FFMPEG, "--json"])
        self.assertEqual(rc, 0, out)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        # Wrong expectation must fail, not pass vacuously.
        rc, _out, _err = run_cli(["verify", "-i", str(src), "-o", str(dst),
                                  "--scale", "4", "--ffmpeg", FFMPEG])
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
