"""CLI tests (dry-run paths): lint/build/encode/probe/split/concat.

Everything here asserts on printed command lines and exit codes; the
only executed encode is the synthetic-clip live proof in
test_live_encode.py.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_enhancer import cli, runbook  # noqa: E402

PROJECT = Path(__file__).resolve().parents[1]
ANIME_PLAN = PROJECT / "plans" / "anime-2x-pytorch.json"


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


class TestHelp(unittest.TestCase):
    def test_top_level_help_exits_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_every_subcommand_help_exits_zero(self):
        for sub in ("lint", "build", "encode", "probe", "smoke",
                    "split", "concat"):
            with self.subTest(sub=sub):
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        cli.main([sub, "--help"])
                self.assertEqual(ctx.exception.code, 0)


class TestLintCommand(unittest.TestCase):
    def test_shipped_plan_passes(self):
        rc, out, _ = run_cli(["lint", str(ANIME_PLAN)])
        self.assertEqual(rc, 0, out)

    def test_bad_plan_fails_with_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text(json.dumps({"video_encoder": "h264_nvenc"}),
                           encoding="utf-8")
            rc, out, _ = run_cli(["lint", str(bad)])
        self.assertEqual(rc, 1)
        self.assertIn("preset-is-ffmpeg-name", out)

    def test_missing_plan_fails(self):
        rc, out, _ = run_cli(["lint", "/nonexistent/plan.json"])
        self.assertEqual(rc, 1)
        self.assertIn("plan-unreadable", out)


class TestBuildCommand(unittest.TestCase):
    def test_build_prints_rve_command(self):
        rc, out, err = run_cli(["build", str(ANIME_PLAN),
                                "-i", "in.mp4", "-o", "out.mkv"])
        self.assertEqual(rc, 0, err)
        self.assertIn("rve-backend.py", out)
        self.assertIn("--interpolate_model", out)
        self.assertIn("rife4.25.pkl", out)
        self.assertIn("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth", out)
        self.assertNotIn("--overwrite", out)

    def test_build_refuses_ffmpeg_named_preset(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            plan = json.loads(ANIME_PLAN.read_text(encoding="utf-8"))
            plan["video_encoder"] = "h264_nvenc"
            bad.write_text(json.dumps(plan), encoding="utf-8")
            rc, out, err = run_cli(["build", str(bad),
                                    "-i", "in.mp4", "-o", "out.mkv"])
            self.assertEqual(rc, 1)
            self.assertIn("preset-is-ffmpeg-name", err)
            rc, out, _ = run_cli(["build", str(bad), "-i", "in.mp4",
                                  "-o", "out.mkv", "--force"])
            self.assertEqual(rc, 0, out)
            self.assertIn("h264_nvenc", out)  # forced: passes through verbatim

    def test_build_json_shape(self):
        rc, out, _ = run_cli(["build", str(ANIME_PLAN), "-i", "in.mp4",
                              "-o", "out.mkv", "--json"])
        self.assertEqual(rc, 0, out)
        payload = json.loads(out)
        self.assertTrue(payload["argv"][0])
        self.assertIn("rve-backend.py", payload["command"])


class TestEncodeCommand(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "never_created.mkv"
            rc, out, _ = run_cli(["encode", "-i", "in.mp4", "-o", str(out_path),
                                  "--video-encoder", "libx265",
                                  "--scale", "2x"])
            self.assertEqual(rc, 0, out)
            self.assertFalse(out_path.exists())
            self.assertIn("-c:v libx265", out)
            self.assertIn("scale=iw*2:ih*2:flags=lanczos", out)

    def test_plan_flags_and_nvenc_fallback(self):
        rc, out, err = run_cli([
            "encode", "--plan", str(ANIME_PLAN), "-i", "in.mp4",
            "-o", "out.mkv", "--video-encoder", "x265_nvenc", "--no-nvenc"])
        self.assertEqual(rc, 0, err)
        self.assertIn("-c:v libx265", out)
        self.assertIn("falling back", err)
        # Scale came from the plan's 2x upscale model.
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", out)

    def test_encode_interpolate_factor_with_explicit_fps(self):
        rc, out, err = run_cli([
            "encode", "-i", "in.mp4", "-o", "out.mkv",
            "--interpolate-factor", "2", "--input-fps", "24"])
        self.assertEqual(rc, 0, err)
        self.assertIn("minterpolate=fps=48", out)
        self.assertIn("NOT RIFE", err)

    def test_encode_interpolate_factor_without_fps_fails(self):
        rc, out, err = run_cli([
            "encode", "-i", "/nonexistent/in.mp4", "-o", "out.mkv",
            "--interpolate-factor", "2"])
        self.assertEqual(rc, 2)
        self.assertIn("absolute frame rate", err)

    def test_encode_output_fps_overrides_factor(self):
        rc, out, err = run_cli([
            "encode", "-i", "in.mp4", "-o", "out.mkv",
            "--interpolate-factor", "2", "--output-fps", "60"])
        self.assertEqual(rc, 0, err)
        self.assertIn("minterpolate=fps=60", out)

    def test_encode_quality_tier_high(self):
        rc, out, err = run_cli([
            "encode", "-i", "in.mp4", "-o", "out.mkv",
            "--video-encoder", "av1", "--quality", "high"])
        self.assertEqual(rc, 0, err)
        self.assertIn("-crf 18", out)
        rc, out, err = run_cli([
            "encode", "-i", "in.mp4", "-o", "out.mkv", "--json",
            "--quality", "compact"])
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["quality"], "compact")
        self.assertEqual(payload["argv"][
            payload["argv"].index("-crf") + 1], "23")

    def test_encode_json(self):
        rc, out, _ = run_cli(["encode", "-i", "in.mp4", "-o", "out.mkv",
                              "--json"])
        self.assertEqual(rc, 0, out)
        payload = json.loads(out)
        self.assertEqual(payload["preset"], "libx264")
        self.assertEqual(payload["ffmpeg_encoder"], "libx264")
        self.assertFalse(payload["executed"])


class TestSplitConcatCommands(unittest.TestCase):
    def test_split_dry_run(self):
        rc, out, err = run_cli(["split", "-i", "in.mkv", "--duration", "100",
                                "-o", "split"])
        self.assertEqual(rc, 0, err)
        self.assertIn("-segment_times 50.000", out)
        self.assertIn("part_%02d.mkv", out)

    def test_concat_dry_run_json_includes_remux(self):
        rc, out, _ = run_cli(["concat", "--part", "a.mkv", "--part", "b.mkv",
                              "-o", "split/merged.mkv",
                              "--original", "in.mkv", "--json"])
        self.assertEqual(rc, 0, out)
        payload = json.loads(out)
        self.assertIn("file 'a.mkv'", payload["list_text"])
        self.assertFalse(payload["executed"])
        self.assertIn("1:a?", payload["remux"]["command"])
        self.assertTrue(payload["remux"]["command"].endswith("split/output.mkv"))

    def test_split_execute_prints_and_runs_command(self):
        # Regression: the --execute branch printed via a nonexistent
        # `args_command` name and crashed before running anything.
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "split"
            with mock.patch.object(cli, "_run_argv", return_value=0) as run:
                rc, out, err = run_cli(["split", "-i", "in.mkv", "--duration", "100",
                                        "-o", str(out_dir), "--execute"])
            self.assertEqual(rc, 0, err)
            run.assert_called_once()
            argv = run.call_args.args[0]
            self.assertIn("-segment_times", argv)
            self.assertIn("-segment_times 50.000", err)
            self.assertTrue(out_dir.is_dir())

    def test_split_execute_propagates_failure(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(cli, "_run_argv", return_value=3):
                rc, _out, _err = run_cli(["split", "-i", "in.mkv", "--duration", "100",
                                          "-o", str(Path(td) / "split"), "--execute"])
            self.assertEqual(rc, 3)

    def test_concat_execute_runs_command(self):
        with tempfile.TemporaryDirectory() as td:
            merged = Path(td) / "merged.mkv"
            with mock.patch.object(cli, "_run_argv", return_value=0) as run:
                rc, out, err = run_cli(["concat", "--part", "a.mkv", "--part", "b.mkv",
                                        "-o", str(merged), "--execute", "--json"])
            self.assertEqual(rc, 0, err)
            run.assert_called_once()
            self.assertTrue(json.loads(out)["executed"])

    def test_concat_requires_exactly_two_parts(self):
        rc, _, err = run_cli(["concat", "--part", "a.mkv", "-o", "m.mkv"])
        self.assertEqual(rc, 2)
        self.assertIn("exactly 2", err)


class TestModelsCommand(unittest.TestCase):
    """`models` lists per-model detail cards + direct download URLs."""

    def test_models_all_lists_every_verified_model(self):
        rc, out, _err = run_cli(["models"])
        self.assertEqual(rc, 0)
        entries = json.loads(out)
        values = {e["value"] for e in entries}
        self.assertTrue(set(runbook.UPSCALE_MODELS) <= values)
        self.assertTrue(set(runbook.INTERPOLATE_MODELS) <= values)
        for entry in entries:
            self.assertTrue(entry["download_url"].endswith(entry["value"]))
            self.assertTrue(entry["pros"])
            self.assertTrue(entry["cons"])

    def test_models_upscale_filter(self):
        rc, out, _err = run_cli(["models", "upscale"])
        self.assertEqual(rc, 0)
        entries = json.loads(out)
        self.assertEqual({e["kind"] for e in entries}, {"upscale"})

    def test_models_subcommand_help_exits_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                cli.main(["models", "--help"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
