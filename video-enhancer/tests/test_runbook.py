"""Tests for the runbook facts and the render-plan linter.

The linter's value depends on two things being true: the transcribed enums
match the runbook exactly, and the linter fires when a plan breaks one of
them. Both are proved here.

The enums are checked against the source Markdown as well as against literals,
so a future edit to the runbook that changes a preset or a model filename
cannot silently drift away from this code.
"""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Migrated 2026-12-25 from Dionysus tools/ + tests/test_runbook.py: the
# package moved tools.runbook/tools.lint_runbook → video_enhancer
# runbook/lint (lint kept under its old alias here so the Dionysus
# assertions below stay byte-for-byte the same checks).
from video_enhancer import lint as lint_runbook  # noqa: E402
from video_enhancer import runbook  # noqa: E402

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNBOOK_MD = os.path.join(
    PROJECT_DIR, "REAL-Video-Enhancer Colab & Kaggle Execution Plan.md"
)
PLANS_DIR = os.path.join(PROJECT_DIR, "plans")


def codes(findings):
    return {f.code for f in findings}


class TestEnumsMatchTheRunbook(unittest.TestCase):
    """The transcribed enums must still be the ones the runbook lists."""

    @classmethod
    def setUpClass(cls):
        with open(RUNBOOK_MD, encoding="utf-8") as fh:
            cls.text = fh.read()

    def test_video_encoder_presets_are_all_documented(self):
        for preset in runbook.VIDEO_ENCODER_PRESETS:
            self.assertIn(f"`{preset}`", self.text,
                          f"{preset} is not in the runbook's preset table")

    def test_audio_and_subtitle_presets_are_documented(self):
        for preset in runbook.AUDIO_ENCODER_PRESETS + runbook.SUBTITLE_ENCODER_PRESETS:
            self.assertIn(f"`{preset}`", self.text,
                          f"{preset} is not in the runbook's preset table")

    def test_model_filenames_are_all_documented(self):
        for model in runbook.INTERPOLATE_MODELS + runbook.UPSCALE_MODELS:
            if model in self.text:
                continue
            # The runbook writes the Nomos family in shorthand, as
            # `4xNomos8k_span_otf_weak.pth` / `_medium.pth` / `_strong.pth`.
            base, _, suffix = model[:-len(".pth")].rpartition("_")
            if suffix in ("weak", "medium", "strong") and f"{base}_weak.pth" in self.text:
                continue
            self.fail(f"{model} is not in the runbook's model table")

    def test_no_preset_is_invented(self):
        """Every preset the code knows must appear in the runbook, and the
        runbook's own inline list must not contain an unknown preset."""
        block = self._table_cell(2, "Valid Values")
        documented = set(re.findall(r"`([a-z0-9_]+)`", block))
        self.assertEqual(documented, set(runbook.VIDEO_ENCODER_PRESETS))

    def _table_cell(self, section: int, header: str) -> str:
        """Return the cell of a markdown table in the given section."""
        lines = self.text.splitlines()
        start = 0
        for index, line in enumerate(lines):
            if line.startswith("## ") and f"2." in line[:6]:
                start = index
                break
        for index in range(start, len(lines)):
            if lines[index].startswith("| Variable |"):
                header_line = index
                break
        else:
            self.fail("preset table header not found")
        for index in range(header_line, len(lines)):
            if lines[index].startswith("| :--- |"):
                continue
            if not lines[index].startswith("|"):
                break
            cells = [c.strip() for c in lines[index].strip().strip("|").split("|")]
            if cells and cells[0] == "`VIDEO_ENCODER`":
                return cells[2]
        self.fail("VIDEO_ENCODER row not found")


class TestPureHelpers(unittest.TestCase):
    def test_split_times_are_even_and_ordered(self):
        times = runbook.split_times(100.0, 2)
        self.assertEqual(times, [50.0])
        self.assertEqual(runbook.split_times(90.0, 3), [30.0, 60.0])

    def test_split_times_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            runbook.split_times(0)
        with self.assertRaises(ValueError):
            runbook.split_times(10, 1)

    def test_stream_signature_comparison(self):
        good = {"codec_name": "h264", "width": 1920, "height": 1080,
                "pix_fmt": "yuv420p", "r_frame_rate": "24/1"}
        self.assertTrue(runbook.stream_signatures_match(good, dict(good)))
        for field, value in (("width", 1280), ("pix_fmt", "yuv444p"),
                             ("r_frame_rate", "30/1")):
            other = dict(good)
            other[field] = value
            self.assertFalse(runbook.stream_signatures_match(good, other), field)

    def test_model_kind_and_filename(self):
        self.assertEqual(runbook.model_kind("rife4.25.pkl"), "interpolate")
        self.assertEqual(runbook.model_kind("2x_AnimeJaNai_V2_Compact_36k.pth"), "upscale")
        self.assertEqual(runbook.model_kind("nope.pth"), "")
        self.assertEqual(
            runbook.model_filename(
                runbook.MODEL_RELEASES_URL + "/rife4.25.pkl"),
            "rife4.25.pkl")

    def test_threshold_and_factor_validation(self):
        self.assertEqual(runbook.scene_detect_threshold("3.5"), 3.5)
        self.assertEqual(runbook.interpolate_factor("2"), 2)
        with self.assertRaises(ValueError):
            runbook.scene_detect_threshold("abc")
        with self.assertRaises(ValueError):
            runbook.interpolate_factor(0)


class TestShippedPlansPass(unittest.TestCase):
    """Every plan shipped in plans/ must satisfy the linter."""

    def test_plans_directory_exists(self):
        self.assertTrue(os.path.isdir(PLANS_DIR))

    def test_all_plans_lint_clean(self):
        names = sorted(n for n in os.listdir(PLANS_DIR) if n.endswith(".json"))
        self.assertTrue(names, "no example plans shipped")
        for name in names:
            with self.subTest(plan=name):
                with open(os.path.join(PLANS_DIR, name), encoding="utf-8") as fh:
                    plan = json.load(fh)
                errors = [f for f in lint_runbook.lint(plan) if f.level == "error"]
                self.assertEqual(errors, [], f"{name}: {errors}")

    def test_both_reference_modes_are_covered(self):
        names = sorted(n for n in os.listdir(PLANS_DIR) if n.endswith(".json"))
        plans = []
        for name in names:
            with open(os.path.join(PLANS_DIR, name), encoding="utf-8") as fh:
                plans.append(json.load(fh))
        self.assertTrue(any(p.get("backend") == "pytorch" for p in plans))
        self.assertTrue(any(p.get("backend") == "tensorrt" for p in plans))


class TestLinterFires(unittest.TestCase):
    """Each rule must fire on a plan that breaks it."""

    def lint(self, **overrides):
        plan = {
            "backend": "pytorch",
            "video_encoder": "libx264",
            "audio_encoder": "copy_audio",
            "subtitle_encoder": "copy_subtitle",
            "interpolate_model": "rife4.25.pkl",
            "interpolate_factor": 2,
            "upscale_model": "2x_AnimeJaNai_V2_Compact_36k.pth",
            "scene_detect_method": "pyscenedetect",
            "scene_detect_threshold": 3.5,
            "output_container": "mkv",
            "free_disk_gb": 50,
        }
        plan.update(overrides)
        return lint_runbook.lint(plan)

    def test_ffmpeg_encoder_name_is_rejected(self):
        self.assertIn("preset-is-ffmpeg-name", codes(self.lint(video_encoder="h264_nvenc")))

    def test_unknown_preset_is_rejected(self):
        self.assertIn("preset-unknown", codes(self.lint(video_encoder="libx266")))

    def test_unknown_backend_is_rejected(self):
        self.assertIn("backend-unknown", codes(self.lint(backend="onnx")))

    def test_unknown_model_is_rejected(self):
        self.assertIn("model-unknown", codes(self.lint(interpolate_model="rife9.9.pkl")))

    def test_nvenc_preset_without_nvenc_is_rejected(self):
        self.assertIn("nvenc-preset-without-nvenc",
                      codes(self.lint(video_encoder="x264_nvenc", nvenc_ok=False)))

    def test_tensorrt_with_too_little_disk_is_rejected(self):
        self.assertIn("tensorrt-disk-short",
                      codes(self.lint(backend="tensorrt", free_disk_gb=12)))

    def test_low_disk_is_rejected(self):
        self.assertIn("disk-short", codes(self.lint(free_disk_gb=4)))

    def test_kaggle_working_cap_is_enforced(self):
        self.assertIn("kaggle-working-cap-exceeded",
                      codes(self.lint(output_size_gb=25)))

    def test_mp4_copy_audio_is_flagged(self):
        self.assertIn("mp4-copy-audio-risk",
                      codes(self.lint(output_container="mp4")))

    def test_disabled_models_are_an_error(self):
        self.assertIn("nothing-to-do",
                      codes(self.lint(interpolate_model="none", upscale_model="none")))

    def test_bad_threshold_is_rejected(self):
        self.assertIn("scene-detect-threshold-invalid",
                      codes(self.lint(scene_detect_threshold="abc")))

    def test_bad_factor_is_rejected(self):
        self.assertIn("interpolate-factor-invalid",
                      codes(self.lint(interpolate_factor="two")))

    def test_unknown_scene_detect_method_is_rejected(self):
        self.assertIn("scene-detect-method-unknown",
                      codes(self.lint(scene_detect_method="pyscenedetect2")))

    def test_plan_must_be_an_object(self):
        self.assertIn("plan-not-an-object", codes(lint_runbook.lint([])))


class TestEntryPoint(unittest.TestCase):
    def test_json_output_is_parseable(self):
        import contextlib
        import io
        buffer = io.StringIO()
        path = os.path.join(PLANS_DIR, "anime-2x-pytorch.json")
        with contextlib.redirect_stdout(buffer):
            lint_runbook.main([path, "--json"])
        payload = json.loads(buffer.getvalue())
        self.assertIsInstance(payload, list)

    def test_unreadable_plan_exits_nonzero(self):
        import contextlib
        import io
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            status = lint_runbook.main(["/nonexistent/plan.json"])
        self.assertEqual(status, 1)


class TestHumanLabels(unittest.TestCase):
    """Every preset/model number must be decoded for humans, exactly."""

    def test_every_value_has_an_exact_label(self):
        groups = [
            (runbook.VIDEO_ENCODER_PRESETS, runbook.describe_video_encoder),
            (runbook.AUDIO_ENCODER_PRESETS, runbook.describe_audio_encoder),
            (runbook.SUBTITLE_ENCODER_PRESETS,
             runbook.describe_subtitle_encoder),
            (runbook.BACKENDS, runbook.describe_backend),
            (runbook.SCENE_DETECT_METHODS,
             runbook.describe_scene_detect_method),
            (runbook.INTERPOLATE_MODELS, runbook.describe_interpolate_model),
            (runbook.UPSCALE_MODELS, runbook.describe_upscale_model),
            (runbook.INTERPOLATE_MODES, runbook.describe_interpolate_mode),
            (runbook.STAGE_ORDERS, runbook.describe_stage_order),
        ]
        for values, describe in groups:
            labeled = runbook.labeled_values(values, describe)
            self.assertEqual([d["value"] for d in labeled], list(values))
            for entry in labeled:
                self.assertTrue(entry["label"].startswith(entry["value"] + " — "),
                                entry)
                self.assertGreater(len(entry["label"]), len(entry["value"]) + 10)

    def test_encoder_labels_decode_codec_and_dials(self):
        av1 = runbook.describe_video_encoder("av1")
        self.assertIn("slowest", av1)
        self.assertIn("NO hardware AV1", av1)
        nvenc = runbook.describe_video_encoder("x264_nvenc")
        self.assertIn("h264_nvenc", nvenc)
        self.assertIn("p4", nvenc)
        self.assertIn("falls back to libx264", nvenc)
        self.assertIn("-crf 18", runbook.describe_video_encoder("libx264"))
        self.assertIn("copy the original audio",
                      runbook.describe_audio_encoder("copy_audio"))

    def test_upscale_labels_decode_scale_not_quality(self):
        strong = runbook.describe_upscale_model(
            "4xNomos8k_span_otf_strong.pth")
        self.assertIn("4×", strong)
        self.assertIn("strong restoration", strong)
        self.assertIn("3×", runbook.describe_upscale_model(
            "up3x-latest-conservative.pth"))
        kompakt = runbook.describe_upscale_model(
            "2x_AnimeJaNai_V2_Compact_36k.pth")
        self.assertIn("not the scale", kompakt)

    def test_interpolate_labels_decode_versions(self):
        self.assertIn("faster", runbook.describe_interpolate_model("rife4.6.pkl"))
        self.assertIn("smoother", runbook.describe_interpolate_model("rife4.7.pkl"))
        self.assertIn("anime", runbook.describe_interpolate_model("rife4.22.pkl"))
        ffmpeg_mode = runbook.describe_interpolate_mode("ffmpeg")
        self.assertIn("minterpolate", ffmpeg_mode)
        self.assertIn("NOT RIFE", ffmpeg_mode)

    def test_no_internal_doc_refs_in_user_facing_labels(self):
        # Picker/option text is user-facing: internal RESEARCH.md
        # section references must never leak into it (§22 cleanup).
        texts = []
        for values, describe in (
            (runbook.VIDEO_ENCODER_PRESETS, runbook.describe_video_encoder),
            (runbook.AUDIO_ENCODER_PRESETS, runbook.describe_audio_encoder),
            (runbook.SUBTITLE_ENCODER_PRESETS,
             runbook.describe_subtitle_encoder),
            (runbook.BACKENDS, runbook.describe_backend),
            (runbook.SCENE_DETECT_METHODS,
             runbook.describe_scene_detect_method),
            (runbook.INTERPOLATE_MODELS, runbook.describe_interpolate_model),
            (runbook.UPSCALE_MODELS, runbook.describe_upscale_model),
            (runbook.INTERPOLATE_MODES, runbook.describe_interpolate_mode),
            (runbook.STAGE_ORDERS, runbook.describe_stage_order),
            (runbook.CONTENT_TYPES, runbook.describe_content_type),
        ):
            texts += [d["label"] for d in runbook.labeled_values(values, describe)]
        texts += list(runbook.NUMBERING_GUIDE.values())
        for name in (*runbook.UPSCALE_MODELS, *runbook.INTERPOLATE_MODELS):
            detail = runbook.model_detail(name)
            texts += [detail["content"], detail["pros"], detail["cons"]]
        for ct in runbook.CONTENT_TYPES:
            texts.append(runbook.recommended_models(ct)["note"])
        for text in texts:
            self.assertNotIn("RESEARCH", text)

    def test_stage_order_labels(self):
        # §22: the order choice says which step runs first, with the
        # cost/trade-off spelled out per option.
        self.assertEqual(runbook.STAGE_ORDERS,
                         ("interpolate_first", "upscale_first"))
        self.assertIn("cheaper",
                      runbook.describe_stage_order("interpolate_first"))
        self.assertIn("costlier",
                      runbook.describe_stage_order("upscale_first"))

    def test_content_and_quality_vocabularies(self):
        for ct in ("auto", "anime", "live-action"):
            self.assertIn(ct, runbook.CONTENT_TYPES)
            self.assertTrue(runbook.describe_content_type(ct)
                            .startswith(ct + " — "))
        for tier in ("high", "balanced", "compact"):
            self.assertIn(tier, runbook.QUALITY_TIERS)
            label = runbook.describe_quality(tier)
            self.assertIn("NO bitrate", label)
            self.assertIn("CRF", label)

    def test_recommendations_only_name_verified_models(self):
        for ct in runbook.CONTENT_TYPES:
            rec = runbook.recommended_models(ct)
            for name in rec["interpolate_models"]:
                self.assertIn(name, runbook.INTERPOLATE_MODELS)
            for name in rec["upscale_models"]:
                self.assertIn(name, runbook.UPSCALE_MODELS)
        anime = runbook.recommended_models("anime")
        self.assertIn("GMFSS_PRO.pkl", anime["interpolate_models"])
        self.assertIn("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                      anime["upscale_models"])
        live = runbook.recommended_models("live-action")
        self.assertIn("GIMMVFI_RAFT.pth", live["interpolate_models"])
        self.assertTrue(any(n.startswith("4xNomos8k")
                            for n in live["upscale_models"]))
        # Still-image content types moved to manga-picture-upscale, so the
        # video package answers with the empty "unknown type" recommendation.
        empty = {"interpolate_models": [], "upscale_models": [], "note": ""}
        self.assertEqual(runbook.recommended_models("manga"), empty)
        self.assertEqual(runbook.recommended_models("manhwa"), empty)
        self.assertNotIn("manga", runbook.CONTENT_TYPES)
        self.assertNotIn("manhwa", runbook.CONTENT_TYPES)
        self.assertEqual(runbook.recommended_models("bogus")
                         ["upscale_models"], [])

    def test_numbering_guide_covers_every_dial(self):
        guide = runbook.NUMBERING_GUIDE
        for key in ("encoder_codec_numbers",
                    "encoder_quality_template_crf",
                    "encoder_quality_template_nvenc_p",
                    "upscale_scale_numbers",
                    "upscale_variant_tags",
                    "interpolate_model_numbers",
                    "interpolate_factor",
                    "scene_detect_threshold"):
            self.assertIn(key, guide)
            self.assertGreater(len(guide[key]), 40)
        self.assertIn("LOWER number = higher quality",
                      guide["encoder_quality_template_crf"])
        self.assertIn("p1 fastest", guide["encoder_quality_template_nvenc_p"])
        self.assertIn("24 fps into 48 fps", guide["interpolate_factor"])


class TestContentQualityLint(unittest.TestCase):
    def lint(self, plan):
        return lint_runbook.lint(plan)

    def test_unknown_content_and_quality_are_errors(self):
        found = self.lint({"content_type": "cartoon", "quality": "ultra"})
        self.assertIn("content-type-unknown", codes(found))
        self.assertIn("quality-unknown", codes(found))

    def test_anime_with_live_action_model_warns(self):
        flags = {f.code: f.level for f in self.lint({
            "content_type": "anime",
            "upscale_model": "4xNomos8k_span_otf_medium.pth",
            "interpolate_model": "GIMMVFI_RAFT.pth"})}
        self.assertEqual(flags.get("content-model-mismatch"), "warning")

    def test_anime_with_anime_models_is_quiet(self):
        found = self.lint({
            "content_type": "anime", "quality": "high",
            "upscale_model": "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
            "interpolate_model": "GMFSS_PRO.pkl"})
        self.assertNotIn("content-model-mismatch", codes(found))

    def test_still_image_content_type_is_rejected(self):
        # manga/manhwa are no longer video content types at all.
        found = self.lint({"mode": "video", "content_type": "manga"})
        self.assertIn("content-type-unknown", codes(found))


class TestModelDetails(unittest.TestCase):
    """Per-model detail cards (§21): content/pros/cons + download URL
    for every verified enum model; Anime4K-style labelling."""

    def test_every_upscale_model_has_detail_and_download(self):
        for name in runbook.UPSCALE_MODELS:
            with self.subTest(model=name):
                detail = runbook.model_detail(name)
                self.assertEqual(detail["kind"], "upscale")
                self.assertTrue(detail["content"])
                self.assertTrue(detail["pros"])
                self.assertTrue(detail["cons"])
                self.assertEqual(
                    detail["download_url"],
                    f"{runbook.MODEL_RELEASES_URL}/{name}")

    def test_every_interpolate_model_has_detail_and_download(self):
        for name in runbook.INTERPOLATE_MODELS:
            with self.subTest(model=name):
                detail = runbook.model_detail(name)
                self.assertEqual(detail["kind"], "interpolate")
                self.assertTrue(detail["content"])
                self.assertTrue(detail["pros"])
                self.assertTrue(detail["cons"])
                self.assertEqual(
                    detail["download_url"],
                    f"{runbook.MODEL_RELEASES_URL}/{name}")

    def test_anime_models_are_labelled_anime(self):
        for name in ("2x_ModernSpanimationV2.pth",
                     "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                     "rife4.22.pkl", "GMFSS_PRO.pkl"):
            self.assertIn("anime", runbook.model_detail(name)["content"].lower())

    def test_live_action_models_are_labelled_live_action(self):
        for name in ("4xNomos8k_span_otf_medium.pth", "rife4.18.pkl"):
            self.assertIn("live-action",
                          runbook.model_detail(name)["content"].lower())

    def test_unknown_model_has_no_download(self):
        detail = runbook.model_detail("nope.pth")
        self.assertEqual(detail["kind"], "unknown")
        self.assertIsNone(detail["download_url"])


if __name__ == "__main__":
    unittest.main()
