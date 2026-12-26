"""The verified facts of the REAL-Video-Enhancer runbook, as code.

Every value here is transcribed from
``REAL-Video-Enhancer Colab & Kaggle Execution Plan.md`` — section 2 for the
presets and models, section 4.2 for the scratch-disk rule, section 4.6 for the
two-GPU split, section 5 for the failure modes.

The point of transcribing them is that the plan's most fragile claims are
exact strings. The runbook warns that a raw FFmpeg encoder name
(``h264_nvenc``) is not an RVE preset (``x264_nvenc``), that a preset which
does not exist on the current ``main`` branch fails with ``unrecognized
arguments``, and that the two-GPU halves must match on fps, pixel format and
resolution before a lossless concat. Those are all checkable without a GPU.

This module is data and pure functions only. It never shells out and never
touches a GPU, a Colab session, a Kaggle session or a network.

Migrated verbatim (values unchanged) 2026-12-25 from
``freeforall1932-design/dionysus`` ``workbench/projects/real-video-enhancer/
tools/runbook.py`` into this repo's ``real-video-enhancer/`` side template —
the landing the Dionysus ``MIGRATION.md`` / drop-in ``APPLY.md`` prepared.
``tests/test_runbook.py`` re-checks every value against the runbook Markdown
vendored alongside this package, so drift fails loudly.
"""

from __future__ import annotations

__all__ = [
    "VIDEO_ENCODER_PRESETS",
    "AUDIO_ENCODER_PRESETS",
    "SUBTITLE_ENCODER_PRESETS",
    "SCENE_DETECT_METHODS",
    "BACKENDS",
    "INTERPOLATE_MODELS",
    "UPSCALE_MODELS",
    "MODEL_RELEASES_URL",
    "NVENC_PRESETS",
    "FALLBACK_VIDEO_PRESETS",
    "MIN_FREE_GB_PYTORCH",
    "MIN_FREE_GB_TENSORRT",
    "MIN_FREE_GB_4K",
    "KAGGLE_WORKING_CAP_GB",
    "TENSORRT_PYTHON_VERSION",
    "TENSORRT_PYTHON_ARCHIVE",
    "scene_detect_threshold",
    "interpolate_factor",
    "split_times",
    "stream_signatures_match",
    "model_kind",
    "model_filename",
    "INTERPOLATE_MODES",
    "STAGE_ORDERS",
    "CONTENT_TYPES",
    "MODEL_RECOMMENDATIONS",
    "QUALITY_TIERS",
    "NUMBERING_GUIDE",
    "describe_video_encoder",
    "describe_audio_encoder",
    "describe_subtitle_encoder",
    "describe_backend",
    "describe_scene_detect_method",
    "describe_interpolate_model",
    "describe_upscale_model",
    "describe_interpolate_mode",
    "describe_stage_order",
    "describe_content_type",
    "describe_quality",
    "recommended_models",
    "labeled_values",
    "model_detail",
]

# --- section 2.1: exact preset enums -------------------------------------
# These are RVE's own preset strings, not FFmpeg encoder names. The two
# vocabularies overlap confusingly: FFmpeg's "h264_nvenc" is not valid here,
# and RVE's "x264_nvenc" is not an FFmpeg encoder name.
VIDEO_ENCODER_PRESETS = (
    "libx264",
    "libx265",
    "vp9",
    "av1",
    "prores",
    "ffv1",
    "x264_vulkan",
    "x264_nvenc",
    "x265_nvenc",
)
AUDIO_ENCODER_PRESETS = ("aac", "libmp3lame", "opus", "copy_audio")
SUBTITLE_ENCODER_PRESETS = ("srt", "ass", "webvtt", "copy_subtitle")
SCENE_DETECT_METHODS = ("pyscenedetect", "none")
BACKENDS = ("pytorch", "tensorrt")

#: Presets that need the NVENC encoder to work in the container. If the
#: preflight NVENC test failed, the runbook falls back to these.
NVENC_PRESETS = ("x264_nvenc", "x265_nvenc")

#: The software presets the runbook falls back to when NVENC is unavailable.
FALLBACK_VIDEO_PRESETS = ("libx264", "libx265")

# --- section 2.2: verified built-in model filenames ------------------------
INTERPOLATE_MODELS = (
    "rife4.25.pkl",
    "rife4.6.pkl",
    "rife4.7.pkl",
    "rife4.18.pkl",
    "GIMMVFI_RAFT.pth",
    "rife4.22.pkl",
    "GMFSS.pkl",
    "GMFSS_PRO.pkl",
)
UPSCALE_MODELS = (
    "2x_ModernSpanimationV2.pth",
    "2x_ModernSpanimationV3.pth",
    "2x_AnimeJaNai_V2_Compact_36k.pth",
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
    "up2x-latest-conservative.pth",
    "up3x-latest-conservative.pth",
    "up4x-latest-conservative.pth",
    "4xNomos8k_span_otf_weak.pth",
    "4xNomos8k_span_otf_medium.pth",
    "4xNomos8k_span_otf_strong.pth",
    "2x_BHI_SpanPlusDynamic_Light.pth",
)

#: Where every model file is downloaded from.
MODEL_RELEASES_URL = (
    "https://github.com/TNTwise/real-video-enhancer-models/releases/download/models"
)

# --- section 4.2 and 2.3: the scratch-disk rule ---------------------------
#: Free space needed for PyTorch mode.
MIN_FREE_GB_PYTORCH = 10
#: Free space needed for TensorRT mode.
MIN_FREE_GB_TENSORRT = 16
#: Free space needed for 4K clips.
MIN_FREE_GB_4K = 25
#: Kaggle's hard cap on /kaggle/working.
KAGGLE_WORKING_CAP_GB = 20

# --- section 2.3: the TensorRT standalone Python -------------------------
TENSORRT_PYTHON_VERSION = "3.12.9"
TENSORRT_PYTHON_ARCHIVE = (
    "cpython-3.12.9+20250317-x86_64-unknown-linux-gnu-install_only.tar.gz"
)


# --------------------------------------------------------------------------
# pure helpers
# --------------------------------------------------------------------------

def scene_detect_threshold(value) -> float:
    """Return *value* as a float, or raise ``ValueError``.

    Lower means more sensitive. The runbook's default is 3.5 and suggests
    2.5-3.0 for subtle anime cuts.
    """
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"scene detect threshold must be a number, got {value!r}")


def interpolate_factor(value) -> int:
    """Return *value* as an integer factor, or raise ``ValueError``."""
    try:
        factor = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"interpolate factor must be an integer, got {value!r}")
    if factor < 1:
        raise ValueError(f"interpolate factor must be at least 1, got {factor}")
    return factor


def split_times(duration: float, parts: int = 2) -> list[float]:
    """Return the ``-segment_times`` boundaries that split *duration* evenly.

    The runbook splits the *video only* at the midpoint so that audio and
    subtitles stay untouched in the original and the halves meet with no
    overlap and no gap. Boundaries are returned as the segment start times
    of every part after the first.
    """
    if duration <= 0:
        raise ValueError(f"duration must be positive, got {duration!r}")
    if parts < 2:
        raise ValueError(f"parts must be at least 2 to split, got {parts}")
    return [round(duration * index / parts, 3) for index in range(1, parts)]


def stream_signatures_match(first: dict, second: dict) -> bool:
    """True when two rendered halves may be concatenated losslessly.

    The runbook compares the video stream signature of both halves before
    concat and refuses to continue on a mismatch, because a differing frame
    rate, pixel format or resolution silently produces a broken file.
    """
    fields = ("codec_name", "width", "height", "pix_fmt", "r_frame_rate")
    return all(str(first.get(field)) == str(second.get(field)) for field in fields)


def model_kind(name: str) -> str:
    """Return ``"interpolate"``, ``"upscale"`` or ``""`` for *name*."""
    if name in INTERPOLATE_MODELS:
        return "interpolate"
    if name in UPSCALE_MODELS:
        return "upscale"
    return ""


def model_filename(name: str) -> str:
    """Return the bare filename of a model reference.

    A model may be given as a bare filename or as a direct HTTP link; the
    runbook passes ``os.path.basename`` of whatever it was given to the
    backend.
    """
    return name.rsplit("/", 1)[-1]


# ---------------------------------------------------------------------------
# Human labels: what the numbers/words in a preset or model name mean.
#
# The enum strings above are machine-exact (transcribed, test-pinned) but
# unreadable: ``x264_nvenc``, ``2x_AnimeJaNai_…_430k.pth`` and
# ``rife4.25.pkl`` each hide a scale, a codec generation, a speed/quality
# choice and a version number behind one token. The describe_* helpers
# decode them for UIs/APIs (``/api/presets`` *_labeled lists, the slot
# page) WITHOUT changing the wire values: ``value`` stays the exact
# string, ``label`` explains it. Speed/quality claims below are limited
# to what the runbook/RESEARCH tables state plus the well-known ffmpeg
# dial directions spelled out in NUMBERING_GUIDE.
# ---------------------------------------------------------------------------

#: Drive-thru interpolation mode field (slot extension, not a runbook
#: enum): none = leave frame rate alone; ffmpeg = FFmpeg minterpolate
#: (CPU motion-compensated, no model/GPU needed, NOT RIFE); rve = a
#: named RIFE/GMFSS/GIMMVFI model through the operator's RVE backend.
INTERPOLATE_MODES = ("none", "ffmpeg", "rve")

#: Which pipeline step runs first when a job does BOTH frame
#: interpolation and upscaling (slot/drive-thru field, video only).
#: ``interpolate_first`` is the default and the current template
#: behaviour: minterpolate runs at source size ahead of the scale
#: filter; the RVE backend path keeps its own internal order (the
#: choice applies to the plain-FFmpeg template path — see drive.py).
#: ``upscale_first`` scales first, then interpolates at output size.
#: Evidence and trade-offs: RESEARCH §22.
STAGE_ORDERS = ("interpolate_first", "upscale_first")

_VIDEO_ENCODER_DESCRIPTIONS = {
    "libx264": "H.264 software encode (CPU) · template: -crf 18 -preset medium · most compatible, medium speed",
    "libx265": "H.265/HEVC software encode (CPU) · slower than x264, smaller files at the same quality · template: -crf 18 -preset medium",
    "vp9": "VP9 software encode (CPU, ffmpeg libvpx-vp9) · slow, web-oriented · template passes it through bare (no CRF/preset added)",
    "av1": "AV1 software encode (CPU, ffmpeg libsvtav1) · slowest here, best compression · NO hardware AV1 on the runbook's T4",
    "prores": "ProRes (ffmpeg prores_ks) · very large near-lossless editing/mastering files · template passes it through bare",
    "ffv1": "FFV1 lossless (CPU) · huge archival/intermediate files, zero quality loss · template passes it through bare",
    "x264_vulkan": "H.264 Vulkan GPU encode (RVE preset → ffmpeg h264_vulkan) · fast if the host's Vulkan encode works · template passes it through bare",
    "x264_nvenc": "H.264 NVENC GPU encode (RVE preset → ffmpeg h264_nvenc) · fast hardware encode · template: -preset p4 · needs a passing NVENC probe, else falls back to libx264",
    "x265_nvenc": "H.265/HEVC NVENC GPU encode (RVE preset → ffmpeg hevc_nvenc) · fast hardware encode, smaller files than H.264 · template: -preset p4 · needs a passing NVENC probe, else falls back to libx265",
}
_AUDIO_ENCODER_DESCRIPTIONS = {
    "aac": "AAC audio re-encode (template: 192k bitrate) · compatible with MP4",
    "libmp3lame": "MP3 audio re-encode (template: 192k bitrate)",
    "opus": "Opus audio re-encode (RVE preset → ffmpeg libopus; template: 192k bitrate) · efficient for web/containers that accept it",
    "copy_audio": "copy the original audio stream untouched (ffmpeg copy) · fastest, zero audio quality loss · can fail in .mp4 (use .mkv)",
}
_SUBTITLE_ENCODER_DESCRIPTIONS = {
    "srt": "convert subtitles to .srt (text)",
    "ass": "convert subtitles to .ass (styled text)",
    "webvtt": "convert subtitles to WebVTT",
    "copy_subtitle": "copy the original subtitle stream untouched (ffmpeg copy) · fastest, zero loss · can fail in .mp4 (use .mkv)",
}
_BACKEND_DESCRIPTIONS = {
    "pytorch": "PyTorch backend · portable default, runs immediately · runbook minimum ~10 GB free disk",
    "tensorrt": "TensorRT backend · compiled NVIDIA engine, usually faster after a per-resolution compile · needs ~16 GB free disk (runbook) — worth it only for batches at one resolution",
}
_SCENE_DETECT_DESCRIPTIONS = {
    "pyscenedetect": "detect scene cuts and avoid interpolating across them (recommended)",
    "none": "no scene detection · interpolation may smear motion across cuts",
}
_INTERPOLATE_MODEL_DESCRIPTIONS = {
    "rife4.25.pkl": "RIFE 4.25 · balanced general-purpose baseline, the default (RESEARCH §1) · “4.25” is the model version, not the frame-rate factor",
    "rife4.6.pkl": "RIFE 4.6 · speed pick — faster than 4.25 (RESEARCH §1) · version number, not a factor",
    "rife4.7.pkl": "RIFE 4.7 · smoothness pick — smoother transitions (RESEARCH §1) · version number, not a factor",
    "rife4.18.pkl": "RIFE 4.18 · live-action / realistic motion (RESEARCH §1)",
    "GIMMVFI_RAFT.pth": "GIMMVFI RAFT · live-action realistic motion, alternative to RIFE 4.18 (RESEARCH §1)",
    "rife4.22.pkl": "RIFE 4.22 · animation/anime motion (RESEARCH §1)",
    "GMFSS.pkl": "GMFSS · animation/anime motion (RESEARCH §1)",
    "GMFSS_PRO.pkl": "GMFSS Pro · animation/anime motion, Pro variant (RESEARCH §1)",
}
_UPSCALE_MODEL_DESCRIPTIONS = {
    "2x_ModernSpanimationV2.pth": "animation 2× · fast 2× baseline (RESEARCH §2)",
    "2x_ModernSpanimationV3.pth": "animation 2× · experimental, PyTorch-only (RESEARCH §2)",
    "2x_AnimeJaNai_V2_Compact_36k.pth": "animation 2× · compact anime model (RESEARCH §2) · “36k” is part of the upstream variant name, not the scale",
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth": "animation 2× HD · sharp anime variant (RESEARCH §2) · “430k” is part of the upstream variant name, not the scale",
    "up2x-latest-conservative.pth": "animation 2× · slow, conservative — invents less new detail (RESEARCH §2)",
    "up3x-latest-conservative.pth": "animation 3× · slow, conservative — invents less new detail (RESEARCH §2)",
    "up4x-latest-conservative.pth": "animation 4× · slow, conservative — invents less new detail (RESEARCH §2)",
    "4xNomos8k_span_otf_weak.pth": "live-action 4× · weak restoration, for already-clean/HQ input (RESEARCH §2)",
    "4xNomos8k_span_otf_medium.pth": "live-action 4× · medium restoration, for mid-quality input (RESEARCH §2)",
    "4xNomos8k_span_otf_strong.pth": "live-action 4× · strong restoration, for rough/low-quality input (RESEARCH §2)",
    "2x_BHI_SpanPlusDynamic_Light.pth": "live-action 2× · “Light” variant, experimental, for HQ input (RESEARCH §2)",
}
_INTERPOLATE_MODE_DESCRIPTIONS = {
    "none": "no frame interpolation — keep the input frame rate",
    "ffmpeg": "FFmpeg minterpolate · CPU motion-compensated interpolation ×factor (e.g. 24→48 fps) · no GPU/model needed, slower than a plain encode and NOT RIFE-quality",
    "rve": "RVE model interpolation (RIFE/GMFSS/GIMMVFI) · needs an operator-configured RVE backend on this slot (--backend-py) and a GPU-class host",
}
_STAGE_ORDER_DESCRIPTIONS = {
    "interpolate_first": "Step 1 interpolation at source size → Step 2 upscale (default: cheaper — smaller frames; motion estimated from the original pixels, not invented detail)",
    "upscale_first": "Step 1 upscale → Step 2 interpolation at output size (motion estimated on sharper, partly invented pixels; costlier; template FFmpeg path — the RVE backend keeps its own internal order)",
}

#: How to read every number that appears in a preset/model/control name.
#: Surfaced verbatim by ``GET /api/presets`` and the slot page so users
#: never have to guess which numbers are speeds, qualities, scales or
#: just upstream version tags. The ffmpeg CRF/NVENC-preset lines describe
#: the *template* flags in ``encode.build_ffmpeg_encode_command`` — an
#: RVE preset string itself carries no CRF.
NUMBERING_GUIDE = {
    "encoder_codec_numbers": "264/265 in libx264/libx265/x264_nvenc/x265_nvenc name the codec generation (H.264 vs H.265/HEVC) — NOT a speed or quality score.",
    "encoder_quality_template_crf": "Template (plain-FFmpeg path only) software x264/x265 use -crf 18: CRF is a quality dial, 0 (lossless) .. 51 (worst); LOWER number = higher quality, bigger file, slower encode. 18 ≈ visually lossless. The RVE preset string carries no CRF — this only applies to the FFmpeg template.",
    "encoder_quality_template_preset_words": "Template software -preset medium: the x264/x265 preset words run ultrafast → superfast → veryfast → faster → fast → medium → slow → slower → veryslow. Rightward = slower encode, better compression at the same quality; leftward = faster, larger file.",
    "encoder_quality_template_nvenc_p": "Template NVENC -preset p4: NVENC p-numbers ARE a speed↔quality dial — p1 fastest/lowest quality … p7 slowest/highest quality. p4 is the template's middle setting.",
    "encoder_speed_class": "Speed class is set by the preset family: NVENC/Vulkan presets are hardware encodes (fast where supported); libx264 < libx265 < vp9 ≪ av1 as CPU effort grows (av1 slowest here). ProRes/FFV1 trade huge files for quality/zero loss. A failed NVENC probe falls back to libx264/libx265.",
    "upscale_scale_numbers": "The leading 2x/3x/4x (or up2x/up3x/up4x) in an upscale model name is the MAGNIFICATION: 2× doubles width and height (= 4× the pixels). It is NOT a quality ranking — a strong 2x model can beat a weak 4x, and 4× costs far more compute.",
    "upscale_variant_tags": "Other numbers/words in model filenames are upstream variant tags, not dials: V2/V3 = model generation · 36k/430k = AnimeJaNai variant-name tags · 8k in Nomos8k = part of that model's name · Sharp1/Light = variant descriptors.",
    "upscale_strength_words": "Nomos8k weak/medium/strong = restoration strength matched to input quality (weak = clean HQ input, strong = rough LQ input). “Conservative” upscalers invent less detail and are listed slow in the runbook.",
    "interpolate_model_numbers": "rife4.25/4.6/4.7/4.18/4.22 numbers are RIFE VERSION numbers (different generations trading speed vs smoothness, RESEARCH §1) — a bigger number is NOT universally better, and none of them is the frame-rate factor.",
    "interpolate_factor": "interpolate_factor is the frame-count multiplier: factor 2 turns 24 fps into 48 fps, 3 → 72 fps, 4 → 96 fps. The drive-thru FFmpeg-minterpolate path computes the same way (probed input fps × factor).",
    "scene_detect_threshold": "SCENE_DETECT threshold (default 3.5): LOWER = more sensitive cut detection (2.5–3.0 for subtle anime cuts). A sensitivity dial, not quality.",
    "backend_choice": "pytorch = portable default (~10 GB free per runbook); tensorrt = compiled engine, usually faster per frame after a one-off compile per resolution, but needs ~16 GB free (runbook).",
    "quality_tiers": "high|balanced|compact pick the template CRF/CQ + preset automatically per encoder (balanced = CRF 18/medium/NVENC p4-CQ19, the historical default; high = lower CRF/CQ + slower preset; compact = higher CRF/CQ + faster preset). There is deliberately NO bitrate knob: CRF/CQ is quality-based sizing, so the encoder spends bits where the picture needs them. The tier applies to the plain-FFmpeg template only — an RVE preset string carries no CRF and the backend has no verified CRF flag.",
}


def _describe(table: dict, value, fallback: str) -> str:
    text = str(value or "")
    desc = table.get(text) or table.get(model_filename(text)) or fallback
    return f"{text} — {desc}"


def describe_video_encoder(preset) -> str:
    """Human label for an RVE video encoder preset (wire value unchanged)."""
    return _describe(_VIDEO_ENCODER_DESCRIPTIONS, preset,
                     "video encoder preset (see RESEARCH §3/§9)")


def describe_audio_encoder(preset) -> str:
    """Human label for an RVE audio encoder preset."""
    return _describe(_AUDIO_ENCODER_DESCRIPTIONS, preset,
                     "audio encoder preset (see RESEARCH §3)")


def describe_subtitle_encoder(preset) -> str:
    """Human label for an RVE subtitle encoder preset."""
    return _describe(_SUBTITLE_ENCODER_DESCRIPTIONS, preset,
                     "subtitle encoder preset (see RESEARCH §3)")


def describe_backend(backend) -> str:
    """Human label for an RVE backend name."""
    return _describe(_BACKEND_DESCRIPTIONS, backend,
                     "RVE backend (see RESEARCH §4)")


def describe_scene_detect_method(method) -> str:
    """Human label for a scene-detect method."""
    return _describe(_SCENE_DETECT_DESCRIPTIONS, method,
                     "scene-detect method (see RESEARCH §3)")


def describe_interpolate_model(name) -> str:
    """Human label for an interpolation model filename."""
    return _describe(_INTERPOLATE_MODEL_DESCRIPTIONS, name,
                     "interpolation model (see RESEARCH §1)")


def describe_upscale_model(name) -> str:
    """Human label for an upscale model filename (scale decoded first)."""
    text = str(name or "")
    desc = (_UPSCALE_MODEL_DESCRIPTIONS.get(text)
            or _UPSCALE_MODEL_DESCRIPTIONS.get(model_filename(text)))
    if desc:
        return f"{text} — {desc}"
    return f"{text} — upscale model (see RESEARCH §2)"


def describe_interpolate_mode(mode) -> str:
    """Human label for a drive-thru interpolation mode."""
    return _describe(_INTERPOLATE_MODE_DESCRIPTIONS, mode,
                     "interpolation mode (none|ffmpeg|rve)")


def describe_stage_order(order) -> str:
    """Human label for a pipeline stage-order choice."""
    return _describe(_STAGE_ORDER_DESCRIPTIONS, order,
                     "stage order (interpolate_first|upscale_first)")


def labeled_values(values, describe) -> list[dict]:
    """``[{value, label}]`` pairs for API/UI selects; values stay exact."""
    return [{"value": v, "label": describe(v)} for v in values]


# ---------------------------------------------------------------------------
# Per-model detail cards (2026-12-25, owner request): what each verified
# model is FOR plus honest pros/cons, and its direct download URL (the
# slot loads weights online by name at job start; the URL lets the owner
# fetch the same file directly, e.g. into a Colab Drive BYO folder).
# Content classes follow RESEARCH §1/§2; no rankings are invented beyond
# the runbook's own notes. Per-frame flicker on video is a class limit of
# every still-image SR model here (§13.2), stated where it applies.
# ---------------------------------------------------------------------------

_UPSCALE_MODEL_DETAILS = {
    "2x_ModernSpanimationV2.pth": (
        "Anime/cartoons — stills and per-frame video",
        "Dedicated anime training: keeps flat colours and clean cel lines; compact and fast for a 2x model",
        "Still-image model run per frame: can flicker on video motion; 2x only; mild on heavily compressed sources"),
    "2x_ModernSpanimationV3.pth": (
        "Anime/cartoons — stills and per-frame video",
        "Newer generation with better detail retention than V2",
        "Experimental, PyTorch-only per runbook; per-frame flicker limits remain"),
    "2x_AnimeJaNai_V2_Compact_36k.pth": (
        "Anime — manga pages and quick batches",
        "Very compact/fast with strong line fidelity; safe default for B&W manga pages",
        "Softer than the HD variants on fine detail; per-frame"),
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth": (
        "Anime/manga — HD line reconstruction",
        "Sharpest line rebuilding in the runbook set for HD anime and manga",
        "Largest/slowest of the compact anime picks; can halo on noisy or aliased sources; per-frame"),
    "up2x-latest-conservative.pth": (
        "General/animation — cautious restoration",
        "Invents the least new detail: safest when fidelity matters more than drama",
        "Slow per runbook; gentle cleanup only, weak on heavy damage; per-frame"),
    "up3x-latest-conservative.pth": (
        "General/animation — cautious restoration at native 3x",
        "Invents the least new detail at 3x magnification",
        "Slow per runbook; gentle cleanup only; per-frame"),
    "up4x-latest-conservative.pth": (
        "General/animation — cautious restoration at native 4x",
        "Invents the least new detail at 4x magnification",
        "Slow per runbook and 4x costs far more compute than 2x; gentle cleanup only; per-frame"),
    "4xNomos8k_span_otf_weak.pth": (
        "Live-action/photos — gentle cleanup of clean input",
        "Least invented texture; good for already-decent HQ footage",
        "Won't fix rough sources; not anime-tuned (flat colours can suffer); per-frame"),
    "4xNomos8k_span_otf_medium.pth": (
        "Live-action/photos — balanced restoration",
        "Balanced cleanup for mid-quality live-action and JPEG-damaged input",
        "Not anime-tuned; can soften fine grain; per-frame flicker possible"),
    "4xNomos8k_span_otf_strong.pth": (
        "Live-action/photos — aggressive restoration of rough input",
        "Strongest cleanup in the set for low-quality live-action sources",
        "Highest invention risk (plastic/waxy textures possible); avoid anime line art; per-frame"),
    "2x_BHI_SpanPlusDynamic_Light.pth": (
        "Live-action/general — lightweight HQ-input variant",
        "Light and fast dynamic SPAN variant for clean input",
        "Experimental; generalist, not anime-specialised; per-frame"),
}

_INTERPOLATE_MODEL_DETAILS = {
    "rife4.25.pkl": (
        "General motion (live-action + animation) — default",
        "Balanced quality/speed compromise; the runbook baseline",
        "Can flicker or blur on extreme fast motion (RIFE-class limit)"),
    "rife4.6.pkl": (
        "General motion — speed pick",
        "Fastest of the RIFE picks listed here",
        "Older generation: weaker motion edges than 4.25"),
    "rife4.7.pkl": (
        "General motion — smoothness pick",
        "Smoother transitions than 4.25",
        "Heavier compute; can look jelly-like on chaotic motion"),
    "rife4.18.pkl": (
        "Live-action / realistic motion",
        "Tuned for natural camera motion",
        "Not anime-tuned; cel lines can wobble"),
    "GIMMVFI_RAFT.pth": (
        "Live-action — large motion",
        "RAFT optical flow handles big displacements; alternative to RIFE 4.18",
        "Heavier compute; flat anime areas less favoured"),
    "rife4.22.pkl": (
        "Animation / anime motion",
        "Tuned for cel motion and held-frame timing",
        "General footage less optimised than 4.18/4.25"),
    "GMFSS.pkl": (
        "Animation / anime motion",
        "Flow-scale interpolation, strong on anime movement",
        "Slower and more VRAM-hungry than the RIFE picks"),
    "GMFSS_PRO.pkl": (
        "Animation / anime motion — Pro variant",
        "Best animation interpolation in the runbook set (fewest artifacts in RESEARCH §13 research)",
        "Slowest/heaviest here; 4K VRAM-hungry — budget time and memory"),
}


def model_detail(name) -> dict:
    """Detail card for one verified model filename.

    Returns ``{value, kind, label, content, pros, cons, download_url}``:
    what the model is for, its honest strengths/limits, and the direct
    release URL the backend fetches it from (``MODEL_RELEASES_URL`` +
    filename) so the owner can download the same file directly.
    Unknown names return empty fields with ``download_url=None`` — the
    picker only ever offers verified enums, so this is defensive.
    """
    base = model_filename(name)
    if base in UPSCALE_MODELS:
        content, pros, cons = _UPSCALE_MODEL_DETAILS.get(base, ("", "", ""))
        return {
            "value": str(name), "kind": "upscale",
            "label": describe_upscale_model(name),
            "content": content, "pros": pros, "cons": cons,
            "download_url": f"{MODEL_RELEASES_URL}/{base}",
        }
    if base in INTERPOLATE_MODELS:
        content, pros, cons = _INTERPOLATE_MODEL_DETAILS.get(
            base, ("", "", ""))
        return {
            "value": str(name), "kind": "interpolate",
            "label": describe_interpolate_model(name),
            "content": content, "pros": pros, "cons": cons,
            "download_url": f"{MODEL_RELEASES_URL}/{base}",
        }
    return {
        "value": str(name), "kind": "unknown",
        "label": str(name), "content": "", "pros": "", "cons": "",
        "download_url": None,
    }


# ---------------------------------------------------------------------------
# Content-specific model guidance + output quality tiers (2026-12-25).
#
# The owner needs the *right* model for the *kind* of picture — anime
# cel motion is not live-action motion, and a B&W manga page is not a
# colour manhwa strip. MODEL_RECOMMENDATIONS groups the verified
# runbook filenames by content (RESEARCH §1/§2 use cases); it invents
# no new models. The linter only *warns* on a clear crossover (a
# live-action model on anime content or vice versa) — an owner may
# legitimately override, but never unknowingly.
# ---------------------------------------------------------------------------

#: What the picture is made of. ``auto`` = general-purpose defaults.
CONTENT_TYPES = ("auto", "anime", "live-action", "manga", "manhwa")

#: Output quality tiers for the FFmpeg template. The tier picks the
#: CRF/CQ + encoder preset automatically per encoder family (see
#: ``encode.QUALITY_PROFILES``) — the user never sets a bitrate.
#: ``balanced`` is the historical template default (CRF 18 etc.).
QUALITY_TIERS = ("high", "balanced", "compact")

MODEL_RECOMMENDATIONS = {
    "auto": {
        "interpolate_models": ("rife4.25.pkl",),
        "upscale_models": ("2x_ModernSpanimationV2.pth",
                            "2x_AnimeJaNai_V2_Compact_36k.pth"),
        "note": "general-purpose defaults when the content is unknown",
    },
    "anime": {
        "interpolate_models": ("rife4.22.pkl", "GMFSS_PRO.pkl",
                                "GMFSS.pkl", "rife4.7.pkl"),
        "upscale_models": ("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                            "2x_ModernSpanimationV3.pth",
                            "2x_ModernSpanimationV2.pth"),
        "note": "cel animation: GMFSS/RIFE-4.22 are the animation picks "
                "and AnimeJaNai/ModernSpanimation the anime upscalers "
                "(RESEARCH §1/§2). Sub-30 fps sources have larger "
                "per-frame motion — interpolate in ×2 steps and keep "
                "scene detection on; duplicate (held) frames cap how "
                "much real motion exists to recover",
    },
    "live-action": {
        "interpolate_models": ("rife4.18.pkl", "GIMMVFI_RAFT.pth",
                                "rife4.25.pkl"),
        "upscale_models": ("4xNomos8k_span_otf_medium.pth",
                            "2x_BHI_SpanPlusDynamic_Light.pth",
                            "up2x-latest-conservative.pth"),
        "note": "real footage: RIFE 4.18/GIMMVFI for realistic motion; "
                "Nomos strength should match input quality "
                "(weak=HQ, medium=mid, strong=LQ input, RESEARCH §2)",
    },
    "manga": {
        "interpolate_models": (),
        "upscale_models": ("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                            "2x_ModernSpanimationV2.pth",
                            "up2x-latest-conservative.pth"),
        "note": "still images only (no interpolation): sharp anime "
                "weights for line art; the conservative model changes "
                "least invented detail when preservation matters — "
                "upscale as its own step, never inside redraw-harness's "
                "mask pipeline (image_upscale module docstring)",
    },
    "manhwa": {
        "interpolate_models": (),
        "upscale_models": ("2x_ModernSpanimationV2.pth",
                            "2x_ModernSpanimationV3.pth",
                            "up2x-latest-conservative.pth"),
        "note": "still images only (no interpolation): colour webtoon "
                "strips are very tall — slice with strip_height so a "
                "10k-px episode does not OOM the upscaler",
    },
}

_CONTENT_DESCRIPTIONS = {
    "auto": "unknown/general content — balanced default models",
    "anime": "cel animation video — animation interpolation + anime upscale models; sub-30 fps: ×2 steps, scene detection on",
    "live-action": "real footage — realistic-motion interpolation + Nomos/BHI upscale (strength matched to input quality)",
    "manga": "B&W manga pages (stills) — sharp line-art upscale models, no interpolation",
    "manhwa": "colour manhwa/webtoon strips (stills) — colour anime upscale models with strip slicing, no interpolation",
}
_QUALITY_DESCRIPTIONS = {
    "high": "high quality — auto lowest CRF/CQ + slowest preset per encoder (e.g. x264 CRF 16 slow, NVENC p6/CQ 16, AV1 CRF 18); biggest files, slowest encode; NO bitrate to set",
    "balanced": "balanced — the template defaults (x264/x265 CRF 18 -preset medium, NVENC p4/CQ 19); good quality/size tradeoff; NO bitrate to set",
    "compact": "compact — auto higher CRF/CQ + faster preset per encoder (e.g. CRF 23); smaller files, faster encode; NO bitrate to set",
}


def describe_content_type(content_type) -> str:
    """Human label for a content type (model guidance group)."""
    return _describe(_CONTENT_DESCRIPTIONS, content_type,
                     "content type (auto|anime|live-action|manga|manhwa)")


def describe_quality(quality) -> str:
    """Human label for an output quality tier (auto CRF/CQ, no bitrate)."""
    return _describe(_QUALITY_DESCRIPTIONS, quality,
                     "quality tier (high|balanced|compact)")


def recommended_models(content_type) -> dict:
    """Verified model picks for *content_type* ({} for unknown types).

    Returns ``{"interpolate_models": [...], "upscale_models": [...],
    "note": str}`` — every filename is drawn from the verified runbook
    tuples above, so recommendations can never name a phantom model.
    """
    rec = MODEL_RECOMMENDATIONS.get(str(content_type or "auto"))
    if not rec:
        return {"interpolate_models": [], "upscale_models": [], "note": ""}
    return {
        "interpolate_models": list(rec["interpolate_models"]),
        "upscale_models": list(rec["upscale_models"]),
        "note": rec["note"],
    }
