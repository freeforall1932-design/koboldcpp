"""Tests for the command builders in video_enhancer.encode.

These pin the two vocabularies the runbook keeps separate: RVE preset
strings for ``rve-backend.py`` versus FFmpeg encoder names for the
plain-template path, plus the NVENC-fallback rule and the exact
split/concat/remux shapes from runbook §4.6. No ffmpeg binary is
needed here — the live proof is test_live_encode.py.
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_enhancer import encode as enc  # noqa: E402
from video_enhancer import runbook  # noqa: E402


def _plan(**overrides):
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
        "free_disk_gb": 48,
    }
    plan.update(overrides)
    return plan


class TestPresetMapping(unittest.TestCase):
    def test_every_rve_preset_has_an_ffmpeg_encoder(self):
        self.assertEqual(set(enc.PRESET_TO_FFMPEG_ENCODER),
                         set(runbook.VIDEO_ENCODER_PRESETS))
        for preset, encoder in enc.PRESET_TO_FFMPEG_ENCODER.items():
            self.assertTrue(encoder, preset)
            # Preset strings and FFmpeg names differ exactly where the
            # runbook warns about it (x264_nvenc vs h264_nvenc, ...).
            if preset.endswith("_nvenc"):
                self.assertTrue(encoder.endswith("_nvenc"), preset)
                self.assertNotEqual(encoder, preset)

    def test_audio_subtitle_tables_cover_the_enums(self):
        self.assertEqual(set(enc.AUDIO_PRESET_TO_FFMPEG_ENCODER),
                         set(runbook.AUDIO_ENCODER_PRESETS))
        self.assertEqual(set(enc.SUBTITLE_PRESET_TO_FFMPEG_ENCODER),
                         set(runbook.SUBTITLE_ENCODER_PRESETS))
        self.assertEqual(enc.AUDIO_PRESET_TO_FFMPEG_ENCODER["copy_audio"], "copy")
        self.assertEqual(
            enc.SUBTITLE_PRESET_TO_FFMPEG_ENCODER["copy_subtitle"], "copy")


class TestResolveVideoPreset(unittest.TestCase):
    def test_failed_nvenc_preflight_falls_back(self):
        effective, warnings = enc.resolve_video_preset("x264_nvenc", False)
        self.assertEqual(effective, "libx264")
        self.assertTrue(any("falling back" in w for w in warnings))
        effective, _ = enc.resolve_video_preset("x265_nvenc", False)
        self.assertEqual(effective, "libx265")

    def test_unknown_nvenc_preflight_keeps_preset_with_warning(self):
        effective, warnings = enc.resolve_video_preset("x264_nvenc", None)
        self.assertEqual(effective, "x264_nvenc")
        self.assertTrue(any("not recorded" in w for w in warnings))

    def test_passed_nvenc_preflight_is_silent(self):
        effective, warnings = enc.resolve_video_preset("x264_nvenc", True)
        self.assertEqual((effective, warnings), ("x264_nvenc", []))

    def test_av1_warns_software_only_on_t4(self):
        _, warnings = enc.resolve_video_preset("av1", True)
        self.assertTrue(any("no hardware AV1" in w for w in warnings))

    def test_software_preset_passes_through(self):
        self.assertEqual(enc.resolve_video_preset("libx265", None),
                         ("libx265", []))
        self.assertEqual(enc.resolve_video_preset(None, None)[0], "libx264")


class TestScaleHelpers(unittest.TestCase):
    def test_factor_from_upscale_model_names(self):
        cases = {
            "2x_AnimeJaNai_V2_Compact_36k.pth": 2,
            "2x_ModernSpanimationV2.pth": 2,
            "up3x-latest-conservative.pth": 3,
            "4xNomos8k_span_otf_medium.pth": 4,
            "https://example.invalid/models/2x_BHI_SpanPlusDynamic_Light.pth": 2,
            "rife4.25.pkl": None,
            "none": None,
            "": None,
        }
        for name, expected in cases.items():
            self.assertEqual(enc.scale_factor_from_upscale_model(name),
                             expected, name)

    def test_scale_filter(self):
        self.assertEqual(enc.scale_filter(2), "scale=iw*2:ih*2:flags=lanczos")
        self.assertIsNone(enc.scale_filter(1))
        self.assertIsNone(enc.scale_filter(None))
        self.assertIsNone(enc.scale_filter("big"))


class TestBuildRveCommand(unittest.TestCase):
    def test_full_plan_mirrors_runbook_cell4(self):
        argv = enc.build_rve_command(_plan(), "in.mp4", "out.mkv")
        joined = " ".join(argv)
        self.assertIn("video-enhancer/backend/rve-backend.py", joined)
        for flag in ("-i in.mp4", "-o out.mkv", "-b pytorch",
                     "--precision auto",
                     "--video_encoder_preset libx264",
                     "--audio_encoder_preset copy_audio",
                     "--subtitle_encoder_preset copy_subtitle",
                     "--interpolate_model /tmp/rve_work/video-enhancer/"
                     "models/rife4.25.pkl",
                     "--interpolate_factor 2",
                     "--scene_detect_method pyscenedetect",
                     "--scene_detect_threshold 3.5",
                     "--upscale_model /tmp/rve_work/video-enhancer/"
                     "models/2x_AnimeJaNai_V2_Compact_36k.pth"):
            self.assertIn(flag, joined)
        # Optional flags stay out without a live --help listing them.
        self.assertNotIn("--ffmpeg_path", argv)
        self.assertNotIn("--overwrite", argv)

    def test_none_models_omit_their_blocks(self):
        argv = enc.build_rve_command(
            _plan(interpolate_model="none", upscale_model="none"),
            "in.mp4", "out.mkv")
        self.assertNotIn("--interpolate_model", argv)
        self.assertNotIn("--upscale_model", argv)
        self.assertNotIn("--scene_detect_method", argv)

    def test_optional_flags_follow_the_help_guard(self):
        argv = enc.build_rve_command(
            _plan(), "in.mp4", "out.mkv",
            help_text="usage: ... [--ffmpeg_path PATH] [--overwrite]",
            ffmpeg_path="/tmp/rve_work/bin/ffmpeg")
        self.assertEqual(argv[-3:], ["--ffmpeg_path", "/tmp/rve_work/bin/ffmpeg",
                                     "--overwrite"])
        # Explicit False wins over the guard.
        argv = enc.build_rve_command(
            _plan(), "in.mp4", "out.mkv",
            help_text="[--overwrite]", overwrite=False)
        self.assertNotIn("--overwrite", argv)
        # Plain "ffmpeg" never earns the flag even when listed.
        argv = enc.build_rve_command(
            _plan(), "in.mp4", "out.mkv",
            help_text="[--ffmpeg_path PATH]", ffmpeg_path="ffmpeg")
        self.assertNotIn("--ffmpeg_path", argv)

    def test_missing_interpolate_factor_is_not_invented(self):
        # A plan that names a model but no factor must not silently become
        # x2 interpolation; the backend default applies instead.
        argv = enc.build_rve_command(_plan(interpolate_factor=None),
                                     "in.mp4", "out.mkv")
        self.assertIn("--interpolate_model", argv)
        self.assertNotIn("--interpolate_factor", argv)

    def test_url_model_uses_basename(self):
        argv = enc.build_rve_command(
            _plan(interpolate_model=
                  "https://example.invalid/x/rife4.7.pkl"),
            "in.mp4", "out.mkv", workdir="/w", models_dir="/m")
        self.assertIn("/m/rife4.7.pkl", " ".join(argv))


class TestBuildFfmpegCommand(unittest.TestCase):
    def test_libx264_template_defaults(self):
        build = enc.build_ffmpeg_encode_command("in.mp4", "out.mkv")
        self.assertEqual(build.argv[:3], ["ffmpeg", "-y", "-i"])
        self.assertIn("libx264", build.argv)
        self.assertEqual(build.ffmpeg_encoder, "libx264")
        self.assertIn("-crf", build.argv)
        self.assertIn("copy", build.argv)  # audio + subtitle copy
        self.assertEqual(build.warnings, [])

    def test_nvenc_fallback_when_probe_failed(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="x265_nvenc", nvenc_ok=False)
        self.assertEqual(build.preset, "libx265")
        self.assertEqual(build.ffmpeg_encoder, "libx265")
        self.assertTrue(any("falling back" in w for w in build.warnings))

    def test_nvenc_kept_when_probe_passed(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="x264_nvenc", nvenc_ok=True)
        self.assertEqual(build.ffmpeg_encoder, "h264_nvenc")
        self.assertIn("-preset", build.argv)

    def test_scale_and_audio_reencode(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", audio_preset="aac", scale_factor=2)
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", build.argv)
        idx = build.argv.index("-c:a")
        self.assertEqual(build.argv[idx + 1], "aac")
        self.assertIn("192k", build.argv)

    def test_mp4_copy_warnings(self):
        build = enc.build_ffmpeg_encode_command("in.mp4", "out.mp4")
        joined = " ".join(build.warnings)
        self.assertIn("MP4", joined)
        self.assertIn("audio", joined)
        self.assertIn("subtitle", joined)

    def test_plan_scale_comes_from_upscale_model(self):
        build = enc.plan_to_ffmpeg_command(
            _plan(upscale_model="4xNomos8k_span_otf_medium.pth"),
            "in.mp4", "out.mkv")
        self.assertIn("scale=iw*4:ih*4:flags=lanczos", build.argv)

    def test_plan_interpolation_warns_not_filters(self):
        build = enc.plan_to_ffmpeg_command(_plan(), "in.mp4", "out.mkv")
        self.assertTrue(any("cannot interpolate" in w for w in build.warnings))
        self.assertFalse(any(a.startswith("fps=") for a in build.argv))
        build = enc.plan_to_ffmpeg_command(
            _plan(interpolate_model="none"), "in.mp4", "out.mkv")
        self.assertFalse(any("cannot interpolate" in w for w in build.warnings))


class TestSplitConcatRemux(unittest.TestCase):
    def test_split_command_uses_even_segment_times(self):
        argv = enc.split_command("in.mkv", "split/part_%02d.mkv", 100.0)
        self.assertEqual(argv[argv.index("-segment_times") + 1], "50.000")
        self.assertEqual(argv[argv.index("-map") + 1], "0:v:0")
        argv = enc.split_command("in.mkv", "p_%02d.mkv", 90.0, parts=3)
        self.assertEqual(argv[argv.index("-segment_times") + 1], "30.000,60.000")

    def test_concat_list_escapes_quotes(self):
        text = enc.concat_list_text(["a.mkv", "b'c.mkv"])
        self.assertEqual(text, "file 'a.mkv'\nfile 'b'\\''c.mkv'\n")

    def test_concat_and_remux_commands(self):
        concat = enc.concat_command("concat.txt", "merged.mkv")
        self.assertEqual(concat[1:6], ["-y", "-f", "concat", "-safe", "0"])
        remux = enc.remux_command("merged.mkv", "original.mkv", "output.mkv")
        self.assertEqual(remux[remux.index("-map") + 1], "0:v:0")
        self.assertIn("1:a?", remux)
        self.assertIn("1:s?", remux)
        self.assertEqual(remux[-1], "output.mkv")


class TestStreamParsing(unittest.TestCase):
    BANNER = (
        "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'smoke_out_2x.mkv':\n"
        "  Stream #0:0: Video: h264 (High), yuv420p(progressive), "
        "1280x720, 24 fps, 24 tbr, 1k tbn\n"
        "  Stream #0:1(und): Audio: aac (LC), 44100 Hz, mono\n"
    )

    def test_parse_banner(self):
        info = enc.parse_ffmpeg_stream_info(self.BANNER)
        self.assertEqual(info["codec_name"], "h264")
        self.assertEqual((info["width"], info["height"]), (1280, 720))
        self.assertEqual(info["pix_fmt"], "yuv420p")
        self.assertEqual(info["r_frame_rate"], "24/1")
        self.assertEqual(info["audio_codec"], "aac")

    def test_parsed_info_feeds_signature_match(self):
        info = enc.parse_ffmpeg_stream_info(self.BANNER)
        self.assertTrue(runbook.stream_signatures_match(info, dict(info)))
        other = dict(info, width=640)
        self.assertFalse(runbook.stream_signatures_match(info, other))

    def test_find_ffmpeg_explicit_passthrough(self):
        self.assertEqual(enc.find_ffmpeg("/opt/bin/ffmpeg"), "/opt/bin/ffmpeg")


class TestMinterpolateTemplate(unittest.TestCase):
    """Explicit FFmpeg-minterpolate interpolation (never silent RIFE)."""

    def test_parse_frame_rate_spellings(self):
        self.assertEqual(enc.parse_frame_rate("24/1"), 24.0)
        self.assertEqual(enc.parse_frame_rate("30000/1001"), 30000 / 1001)
        self.assertEqual(enc.parse_frame_rate("23.976"), 23.976)
        self.assertEqual(enc.parse_frame_rate(48), 48.0)
        self.assertIsNone(enc.parse_frame_rate(None))
        self.assertIsNone(enc.parse_frame_rate("0/0"))
        self.assertIsNone(enc.parse_frame_rate("fast"))
        self.assertIsNone(enc.parse_frame_rate(-24))

    def test_target_fps_resolution(self):
        self.assertEqual(enc.minterpolate_target_fps(
            interpolate_factor=2, input_fps=24), 48.0)
        self.assertEqual(enc.minterpolate_target_fps(
            interpolate_factor=3, input_fps="30000/1001"), 30000 / 1001 * 3)
        # An absolute output fps wins over the factor math.
        self.assertEqual(enc.minterpolate_target_fps(
            interpolate_factor=2, input_fps=24, output_fps=60), 60.0)
        self.assertIsNone(enc.minterpolate_target_fps(interpolate_factor=1,
                                                      input_fps=24))
        self.assertIsNone(enc.minterpolate_target_fps())
        with self.assertRaises(ValueError):
            enc.minterpolate_target_fps(interpolate_factor=2)
        with self.assertRaises(ValueError):
            enc.minterpolate_target_fps(output_fps="soon")

    def test_filter_text(self):
        text = enc.minterpolate_filter(48)
        self.assertTrue(text.startswith("minterpolate=fps=48:"))
        self.assertIn("mi_mode=mci", text)
        with self.assertRaises(ValueError):
            enc.minterpolate_filter(0)

    def test_builder_adds_minterpolate_before_scale(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", scale_factor=2,
            interpolate_factor=2, input_fps=24)
        vf = build.argv[build.argv.index("-vf") + 1]
        self.assertIn("minterpolate=fps=48", vf)
        self.assertIn("scale=iw*2:ih*2:flags=lanczos", vf)
        self.assertLess(vf.index("minterpolate="), vf.index("scale="))
        joined = " ".join(build.warnings)
        self.assertIn("minterpolate", joined)
        self.assertIn("NOT RIFE", joined)

    def test_builder_refuses_factor_without_fps(self):
        with self.assertRaises(ValueError):
            enc.build_ffmpeg_encode_command(
                "in.mp4", "out.mkv", interpolate_factor=2)

    def test_plan_explicit_ffmpeg_interp_keeps_rife_warning(self):
        build = enc.plan_to_ffmpeg_command(
            _plan(), "in.mp4", "out.mkv",
            ffmpeg_interpolate_factor=2, input_fps=24)
        self.assertTrue(any(a.startswith("minterpolate=")
                            or "minterpolate=" in a for a in build.argv))
        joined = " ".join(build.warnings)
        self.assertIn("cannot interpolate frames with RIFE", joined)
        self.assertIn("NOT applied", joined)

    def test_template_quality_constants_match_labels(self):
        self.assertEqual(enc.TEMPLATE_CRF, 18)
        self.assertEqual(enc.TEMPLATE_X26X_PRESET, "medium")
        self.assertEqual(enc.TEMPLATE_NVENC_PRESET, "p4")
        build = enc.build_ffmpeg_encode_command("in.mp4", "out.mkv")
        self.assertEqual(build.argv[build.argv.index("-crf") + 1], "18")


class TestQualityTiers(unittest.TestCase):
    """Quality tier auto-selects CRF/CQ — never a bitrate target."""

    def test_balanced_is_the_historical_default(self):
        build = enc.build_ffmpeg_encode_command("in.mp4", "out.mkv")
        self.assertEqual(build.quality, "balanced")
        self.assertEqual(build.argv[build.argv.index("-crf") + 1], "18")
        self.assertEqual(build.argv[build.argv.index("-preset") + 1],
                         "medium")
        tier, profile = enc.quality_profile(None)
        self.assertEqual(tier, "balanced")
        self.assertEqual(profile["audio_kbps"], 192)

    def test_high_tier_per_encoder_family(self):
        x264 = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", quality="high")
        self.assertEqual(x264.argv[x264.argv.index("-crf") + 1], "16")
        self.assertEqual(x264.argv[x264.argv.index("-preset") + 1], "slow")
        self.assertNotIn("-b:v", x264.argv)
        av1 = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="av1", quality="high")
        self.assertEqual(av1.argv[av1.argv.index("-crf") + 1], "18")
        vp9 = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="vp9", quality="high")
        self.assertEqual(vp9.argv[vp9.argv.index("-crf") + 1], "18")
        nvenc = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="x264_nvenc",
            nvenc_ok=True, quality="high")
        self.assertEqual(nvenc.argv[nvenc.argv.index("-preset") + 1], "p6")
        self.assertEqual(nvenc.argv[nvenc.argv.index("-cq") + 1], "16")
        self.assertNotIn("-b:v", nvenc.argv)

    def test_compact_tier_and_audio_sizing(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", audio_preset="aac", quality="compact")
        self.assertEqual(build.argv[build.argv.index("-crf") + 1], "23")
        self.assertEqual(build.argv[build.argv.index("-b:a") + 1], "128k")
        high = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", audio_preset="aac", quality="high")
        self.assertEqual(high.argv[high.argv.index("-b:a") + 1], "256k")

    def test_invalid_tier_raises(self):
        with self.assertRaises(ValueError):
            enc.quality_profile("ultra")
        with self.assertRaises(ValueError):
            enc.build_ffmpeg_encode_command("in.mp4", "out.mkv",
                                            quality="ultra")

    def test_plan_quality_is_honoured(self):
        build = enc.plan_to_ffmpeg_command(
            _plan(quality="high"), "in.mp4", "out.mkv")
        self.assertEqual(build.quality, "high")
        self.assertEqual(build.argv[build.argv.index("-crf") + 1], "16")

    def test_lossless_encoder_warns_on_explicit_tier(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", video_preset="ffv1", quality="high")
        self.assertTrue(any("no template CRF/CQ dial" in w
                            for w in build.warnings))


class TestStageOrder(unittest.TestCase):
    """Two-slot pipeline ordering (§22): minterpolate vs scale in the
    FFmpeg filter chain, either way round."""

    def _vf(self, build):
        return build.argv[build.argv.index("-vf") + 1]

    def test_default_interpolate_first(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", scale_factor=2,
            interpolate_factor=2, input_fps=24)
        vf = self._vf(build)
        self.assertLess(vf.index("minterpolate"), vf.index("scale="))

    def test_explicit_interpolate_first(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", scale_factor=2,
            interpolate_factor=2, input_fps=24,
            stage_order="interpolate_first")
        vf = self._vf(build)
        self.assertLess(vf.index("minterpolate"), vf.index("scale="))

    def test_upscale_first(self):
        build = enc.build_ffmpeg_encode_command(
            "in.mp4", "out.mkv", scale_factor=2,
            interpolate_factor=2, input_fps=24,
            stage_order="upscale_first")
        vf = self._vf(build)
        self.assertLess(vf.index("scale="), vf.index("minterpolate"))
        self.assertTrue(any("upscale_first" in w for w in build.warnings))

    def test_invalid_stage_order(self):
        with self.assertRaises(ValueError):
            enc.build_ffmpeg_encode_command(
                "in.mp4", "out.mkv", scale_factor=2,
                interpolate_factor=2, input_fps=24,
                stage_order="sideways")


if __name__ == "__main__":
    unittest.main()


class TestProbeEncoderSet(unittest.TestCase):
    def test_relevant_set_excludes_copy_and_covers_subtitles(self):
        # Precedence bug guard: ``A | B - {"copy"}`` only filtered B, so a
        # "copy" value from the video map would have been probed as a real
        # ffmpeg encoder. The union is now parenthesised and includes the
        # subtitle presets.
        report = enc.probe_ffmpeg("/nonexistent/ffmpeg")
        self.assertFalse(report["available"])
        names = set(report["encoders"])
        self.assertNotIn("copy", names)
        self.assertIn("libx264", names)
        self.assertIn("aac", names)
        self.assertIn("srt", names)


if __name__ == "__main__":
    unittest.main()
