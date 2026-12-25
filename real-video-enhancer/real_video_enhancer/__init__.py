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
* ``cli`` — ``video-enhancer lint|build|encode|probe|smoke|split|concat``,
* ``server`` — Translator-shaped plan-builder slot on port 5011,
* ``config`` — strict ``--config`` handling (flag > file > default).

Stdlib-only at runtime. FFmpeg is an external binary (discovered by
:func:`real_video_enhancer.encode.find_ffmpeg`); model weights and the
upstream tool are fetched at render time on Colab/Kaggle, never
vendored here. Real renders are cloud-only by owner rule (PLAN.md §3) —
the only thing this package ever executes locally is a 3-second
synthetic probe clip.
"""

from . import lint, runbook
from .encode import (
    PRESET_TO_FFMPEG_ENCODER,
    CommandBuild,
    build_ffmpeg_encode_command,
    build_rve_command,
    find_ffmpeg,
    plan_to_ffmpeg_command,
    probe_nvenc,
    resolve_video_preset,
    scale_factor_from_upscale_model,
    smoke_encode,
)
from .server import SLOT_NAME, VideoEnhancerSlot

__version__ = "0.1.0"

__all__ = [
    "PRESET_TO_FFMPEG_ENCODER",
    "SLOT_NAME",
    "CommandBuild",
    "VideoEnhancerSlot",
    "build_ffmpeg_encode_command",
    "build_rve_command",
    "find_ffmpeg",
    "lint",
    "plan_to_ffmpeg_command",
    "probe_nvenc",
    "resolve_video_preset",
    "runbook",
    "scale_factor_from_upscale_model",
    "smoke_encode",
]
