"""REAL-Video-Enhancer side template — video encoding and upscaling.

KoboldCpp companion folder for the cloud video-enhancement runbook
(time-machine the Dionysus staging: RIFE/GMFSS/GIMMVFI interpolation +
SPAN/AnimeJaNai/Real-ESRGAN upscaling on Colab/Kaggle T4). This package
is the runnable half of that template:

* ``runbook`` — the runbook's verified enums/thresholds as data,
* ``lint`` — check a render-plan JSON against those facts before
  spending a cloud session,
* ``encode`` — build the upstream ``rve-backend.py`` command and the
  plain-FFmpeg encode/scale template command from a plan, with the
  NVENC-probe fallback the runbook mandates,
* ``cli`` — ``video-enhancer lint|build|encode|probe|smoke|split|concat``
  plus the still-image half ``image|images|verify`` (manga/manhwa),
* ``image_upscale`` — image command builders: ffmpeg lanczos scale or a
  caller-supplied upscaler template, tall-strip slicing/stitching,
  batch report + ``.cbz`` packing,
* ``drive`` — drive-thru job engine (upload → process → download;
  FFmpeg template incl. minterpolate, or operator-configured RVE),
* ``model_probe`` — check-only compatibility probe for bring-your-own
  model files (open-source default; proprietary app weights report
  incompatible and are never executed/stored),
* ``server`` — Translator-shaped plan-builder + drive-thru slot on 5011,
* ``config`` — strict ``--config`` handling (flag > file > default).

Stdlib-only at runtime. FFmpeg is an external binary (discovered by
:func:`real_video_enhancer.encode.find_ffmpeg`); model weights and the
upstream tool are fetched at render time, never vendored here.
Standalone-first since the 2026-12-25 review (PLAN.md §9): the
ffmpeg/lanczos and caller-supplied-upscaler image paths run anywhere
ffmpeg does; cloud (Colab/Kaggle) is one deployment profile among
several, with its account rules unchanged when used.
"""

from . import drive, estimate, image_upscale, lint, model_probe, runbook
from .encode import (
    PRESET_TO_FFMPEG_ENCODER,
    CommandBuild,
    build_ffmpeg_encode_command,
    build_rve_command,
    find_ffmpeg,
    minterpolate_filter,
    parse_frame_rate,
    plan_to_ffmpeg_command,
    probe_nvenc,
    quality_profile,
    resolve_video_preset,
    scale_factor_from_upscale_model,
    smoke_encode,
)
from .image_upscale import build_image_upscale, make_cbz
from .model_probe import probe_model_bytes, probe_model_file
from .server import SLOT_NAME, VideoEnhancerSlot

__version__ = "0.1.0"

__all__ = [
    "PRESET_TO_FFMPEG_ENCODER",
    "SLOT_NAME",
    "CommandBuild",
    "VideoEnhancerSlot",
    "build_ffmpeg_encode_command",
    "build_image_upscale",
    "build_rve_command",
    "drive",
    "estimate",
    "find_ffmpeg",
    "image_upscale",
    "lint",
    "make_cbz",
    "minterpolate_filter",
    "model_probe",
    "probe_model_bytes",
    "probe_model_file",
    "parse_frame_rate",
    "plan_to_ffmpeg_command",
    "quality_profile",
    "probe_nvenc",
    "resolve_video_preset",
    "runbook",
    "scale_factor_from_upscale_model",
    "smoke_encode",
]
