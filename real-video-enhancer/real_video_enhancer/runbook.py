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
