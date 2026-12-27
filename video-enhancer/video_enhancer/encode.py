"""Video encoding / upscaling command builders for the side template.

This module turns a *render plan* (the JSON the linter checks in
:mod:`video_enhancer.lint`) into concrete command lines, in the two
distinct vocabularies the runbook warns not to confuse
(``REAL-Video-Enhancer Colab & Kaggle Execution Plan.md`` §2.1, §4.5, §4.6):

* **RVE preset strings** — ``x264_nvenc``, ``libx264``, ``copy_audio`` …
  passed to the upstream ``rve-backend.py``.  See :func:`build_rve_command`;
  it mirrors runbook Cell 4 flag-for-flag, including the rule that the
  optional ``--ffmpeg_path`` / ``--overwrite`` flags are only appended when
  the live ``--help`` output lists them.
* **FFmpeg encoder names** — ``h264_nvenc``, ``libx264``, ``copy`` …
  Only an FFmpeg binary understands these.  See
  :func:`build_ffmpeg_encode_command` and :func:`plan_to_ffmpeg_command`,
  the plain-encode/scale template used when the RVE backend (and its GPU
  models) are not involved.

Two honesty rules are built in rather than left to the caller:

* A plan naming ``x264_nvenc`` / ``x265_nvenc`` with a *failed* NVENC
  preflight (``nvenc_ok=False``) falls back to ``libx264`` / ``libx265``,
  exactly like the runbook's auto-fallback.  With the preflight simply
  *unknown* (``nvenc_ok=None``) the preset is kept and a warning is
  returned recording that it is unverified.
* The FFmpeg builder does **not** do RIFE.  If a plan names an RIFE-style
  interpolation model, a warning says the template cannot do that and
  points at :func:`build_rve_command`.  Separately — and only when a
  caller explicitly asks via ``interpolate_factor``/``output_fps`` — the
  template can apply FFmpeg's own ``minterpolate`` filter (CPU
  motion-compensated frame interpolation).  That is a different,
  lower-quality algorithm than RIFE and is always labelled as such in
  the returned warnings; it is never silently substituted for a named
  RIFE model.  A ``scale`` filter is a lanczos upscale, not a learned
  upscaler — the anime/live-action models still belong to the RVE path.

Quality flags are template-only: a *quality tier*
(``high|balanced|compact``) auto-selects CRF/CQ + preset per encoder
family (balanced = ``-crf 18 -preset medium`` software, NVENC
``-preset p4 -cq 19``) — never a bitrate.  Neither the runbook nor an
RVE preset string carries a CRF concept to translate.  The numbers mean:
CRF lower = higher quality/bigger/slower (0..51); the x264 preset
words run ultrafast→veryslow (right = slower, better compression);
NVENC ``p1``..``p7`` runs fastest/lowest quality → slowest/highest.
See ``runbook.NUMBERING_GUIDE``.

Nothing here downloads models or clones the upstream tool, and nothing
runs a command unless a caller executes the returned argv (the CLI's
``smoke`` / ``encode --execute`` paths are the deliberate exceptions, and
the smoke path only ever encodes a 3-second synthetic ``testsrc`` clip —
the same probe shape the runbook itself uses — never a user's video on
the local GPU; real renders stay on Colab/Kaggle per the owner rule in
``PLAN.md`` §3).
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import runbook

__all__ = [
    "PRESET_TO_FFMPEG_ENCODER",
    "AUDIO_PRESET_TO_FFMPEG_ENCODER",
    "SUBTITLE_PRESET_TO_FFMPEG_ENCODER",
    "NVENC_FALLBACK_PRESETS",
    "TEMPLATE_CRF",
    "TEMPLATE_X26X_PRESET",
    "TEMPLATE_NVENC_PRESET",
    "QUALITY_PROFILES",
    "quality_profile",
    "CommandBuild",
    "resolve_video_preset",
    "scale_factor_from_upscale_model",
    "scale_filter",
    "parse_frame_rate",
    "minterpolate_filter",
    "minterpolate_target_fps",
    "build_rve_command",
    "build_ffmpeg_encode_command",
    "plan_to_ffmpeg_command",
    "split_command",
    "concat_list_text",
    "concat_command",
    "remux_command",
    "find_ffmpeg",
    "find_ffprobe",
    "probe_ffmpeg",
    "probe_nvenc",
    "build_test_clip_command",
    "make_test_clip",
    "parse_ffmpeg_stream_info",
    "probe_output",
    "smoke_encode",
]

# --- RVE preset string -> FFmpeg encoder name -----------------------------
# The two vocabularies the runbook's §2.1 table exists to separate. Values
# are FFmpeg encoder names (what `-c:v` accepts); keys are RVE presets
# (what `--video_encoder_preset` accepts). `av1` maps to libsvtav1, the
# usual software AV1 encoder; whichever name is chosen, AV1 is
# software-only on a T4 (no hardware AV1 encode), hence the warning in
# resolve_video_preset().
PRESET_TO_FFMPEG_ENCODER = {
    "libx264": "libx264",
    "libx265": "libx265",
    "vp9": "libvpx-vp9",
    "av1": "libsvtav1",
    "prores": "prores_ks",
    "ffv1": "ffv1",
    "x264_vulkan": "h264_vulkan",
    "x264_nvenc": "h264_nvenc",
    "x265_nvenc": "hevc_nvenc",
}
AUDIO_PRESET_TO_FFMPEG_ENCODER = {
    "aac": "aac",
    "libmp3lame": "libmp3lame",
    "opus": "libopus",
    "copy_audio": "copy",
}
SUBTITLE_PRESET_TO_FFMPEG_ENCODER = {
    "srt": "srt",
    "ass": "ass",
    "webvtt": "webvtt",
    "copy_subtitle": "copy",
}

#: What the runbook falls back to when the NVENC preflight fails.
NVENC_FALLBACK_PRESETS = {"x264_nvenc": "libx264", "x265_nvenc": "libx265"}

#: Plain-FFmpeg template quality dials (single source: the labels in
#: ``runbook.NUMBERING_GUIDE`` describe exactly these values). Software
#: x264/x265 get CRF + preset word; NVENC gets the p-number preset.
#: CRF: lower = higher quality/bigger/slower, 0..51 (18 ≈ visually
#: lossless). Preset words: ultrafast→…→veryslow (right = slower,
#: better compression). NVENC p1 = fastest/lowest quality …
#: p7 = slowest/highest quality; the template sits mid-dial at p4.
TEMPLATE_CRF = 18
TEMPLATE_X26X_PRESET = "medium"
TEMPLATE_NVENC_PRESET = "p4"

#: Output quality tiers (owner requirement: pick a quality, never a
#: bitrate). Each tier auto-selects CRF/CQ + preset per encoder family
#: — quality-based (constant-Q) sizing, so the encoder spends bits
#: where the picture needs them instead of hitting a bitrate target.
#: ``balanced`` is exactly the historical template above (CRF 18 /
#: medium / NVENC p4, now with an explicit NVENC CQ 19 so the hardware
#: path is quality-based too). ``high`` trades encode time and file
#: size for quality; ``compact`` trades quality for speed/size.
#: Lossless/mastering encoders (ffv1, prores) and Vulkan have no
#: template CRF dial here — the builder warns when a non-balanced
#: tier is requested for them. The RVE backend path has no verified
#: CRF flag, so tiers are a plain-FFmpeg-template concept only.
QUALITY_PROFILES = {
    "high": {"crf": 16, "x26x_preset": "slow",
             "nvenc_preset": "p6", "nvenc_cq": 16,
             "vp9_crf": 18, "av1_crf": 18, "audio_kbps": 256},
    "balanced": {"crf": TEMPLATE_CRF, "x26x_preset": TEMPLATE_X26X_PRESET,
                 "nvenc_preset": TEMPLATE_NVENC_PRESET, "nvenc_cq": 19,
                 "vp9_crf": 24, "av1_crf": 28, "audio_kbps": 192},
    "compact": {"crf": 23, "x26x_preset": "fast",
                "nvenc_preset": "p3", "nvenc_cq": 23,
                "vp9_crf": 32, "av1_crf": 38, "audio_kbps": 128},
}


def quality_profile(quality=None) -> tuple[str, dict]:
    """``(tier, profile)`` for *quality*; None → balanced (historical).

    Raises ``ValueError`` for anything outside ``runbook.QUALITY_TIERS``
    so a typo'd tier fails loudly instead of silently encoding at an
    unexpected quality.
    """
    tier = str(quality or "balanced").strip().lower()
    if tier not in QUALITY_PROFILES:
        raise ValueError(
            f"quality {quality!r} is not valid; choose one of "
            f"{', '.join(runbook.QUALITY_TIERS)}")
    return tier, QUALITY_PROFILES[tier]


@dataclass
class CommandBuild:
    """A built command line plus the preset resolution that produced it."""

    argv: list[str]
    preset: str  # effective RVE preset actually used
    ffmpeg_encoder: str  # FFmpeg encoder name for video
    quality: str = "balanced"  # effective quality tier (auto CRF/CQ)
    warnings: list[str] = field(default_factory=list)

    @property
    def command(self) -> str:
        return shlex.join(self.argv)


def _model_or_none(value) -> str:
    """Normalise a plan model field: '' / None / 'none' all mean disabled."""
    text = str(value or "").strip()
    return "" if text.lower() in ("", "none") else text


def resolve_video_preset(preset, nvenc_ok=None):
    """Resolve an RVE video preset against a (possibly unknown) NVENC probe.

    Returns ``(effective_preset, warnings)``. ``nvenc_ok=False`` is a failed
    preflight and forces the runbook's software fallback; ``None`` means
    "not probed yet", so an NVENC preset is kept with an unverified warning.
    """
    warnings: list[str] = []
    effective = str(preset or "libx264")
    if effective in runbook.NVENC_PRESETS:
        if nvenc_ok is False:
            fallback = NVENC_FALLBACK_PRESETS[effective]
            warnings.append(
                f"video_encoder is {effective!r} but the NVENC preflight "
                f"failed; falling back to {fallback!r} (runbook §4.2/§5)"
            )
            effective = fallback
        elif nvenc_ok is None:
            warnings.append(
                f"video_encoder is {effective!r} but the NVENC preflight "
                "result is not recorded; probe before spending a session"
            )
    if effective == "av1":
        warnings.append(
            "av1 is a software-only encode on a T4 (no hardware AV1 encoder)"
        )
    return effective, warnings


def scale_factor_from_upscale_model(name) -> int | None:
    """``2x_AnimeJaNai….pth`` → 2, ``up3x-…`` → 3, ``4xNomos8k…`` → 4."""
    filename = runbook.model_filename(str(name or ""))
    match = re.match(r"(?:up)?([0-9]+)x", filename)
    return int(match.group(1)) if match else None


def scale_filter(factor) -> str | None:
    """Lanczos upscale filter for an integer factor; None for 1x/unknown."""
    try:
        value = int(factor)
    except (TypeError, ValueError):
        return None
    if value <= 1:
        return None
    return f"scale=iw*{value}:ih*{value}:flags=lanczos"


def parse_frame_rate(value) -> float | None:
    """``"24/1"`` / ``"30000/1001"`` / ``"23.976"`` / ``24`` → fps float.

    Banner lines and probe dicts spell frame rates all of these ways;
    returns None for anything missing, unparseable or non-positive so
    callers can demand an explicit fps instead of guessing one.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    text = str(value).strip()
    if not text:
        return None
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            denominator = float(den)
            numerator = float(num)
        except ValueError:
            return None
        if denominator <= 0:
            return None
        fps = numerator / denominator
        return fps if fps > 0 else None
    try:
        fps = float(text)
    except ValueError:
        return None
    return fps if fps > 0 else None


def _fps_text(fps: float) -> str:
    """Compact fps spelling for filter args (``48``, not ``48.0``)."""
    if abs(fps - round(fps)) < 1e-9:
        return str(int(round(fps)))
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def minterpolate_target_fps(interpolate_factor=None, input_fps=None,
                            output_fps=None) -> float | None:
    """Resolve the absolute target fps for the minterpolate option.

    ``output_fps`` wins when given; otherwise the target is
    ``input_fps × interpolate_factor`` (factor 1/<1 means "no
    interpolation" → None). Raises ``ValueError`` when interpolation
    was requested but neither an explicit output fps nor a usable
    input fps is known — the filter needs an absolute rate, and
    inventing one (say, always 60) would silently retime the video.
    """
    if output_fps is not None:
        target = parse_frame_rate(output_fps)
        if target is None:
            raise ValueError(
                f"output_fps must be a positive frame rate, got {output_fps!r}")
        return target
    if interpolate_factor is None:
        return None
    try:
        factor = int(interpolate_factor)
    except (TypeError, ValueError):
        raise ValueError(
            f"interpolate_factor must be an integer, got {interpolate_factor!r}")
    if factor < 1:
        raise ValueError(
            f"interpolate_factor must be at least 1, got {factor}")
    if factor == 1:
        return None
    source = parse_frame_rate(input_fps)
    if source is None:
        raise ValueError(
            "FFmpeg minterpolate needs an absolute frame rate: pass "
            "output_fps, or input_fps (probe the input; factor "
            f"{factor}× a known input fps gives the target)")
    return source * factor


def minterpolate_filter(output_fps) -> str:
    """FFmpeg ``minterpolate`` filter for an absolute target fps.

    Motion-compensated interpolation (mci + adaptive overlapped block
    compensation + bilateral motion estimation, scene-change detection
    on) — FFmpeg's built-in frame interpolator. This is NOT RIFE: it
    is CPU-only, slower than a plain encode, and can artifact on scene
    cuts / fast or occluded motion. Callers must say so (the builders
    below add that warning automatically).
    """
    target = parse_frame_rate(output_fps)
    if target is None:
        raise ValueError(
            f"minterpolate output fps must be positive, got {output_fps!r}")
    return (
        f"minterpolate=fps={_fps_text(target)}:mi_mode=mci"
        ":mc_mode=aobmc:me_mode=bilat:scd=fdiff:scd_threshold=10"
    )


# --------------------------------------------------------------------------
# RVE backend command (runbook Cell 4 / Cell 4-alt, flag-for-flag)
# --------------------------------------------------------------------------

def build_rve_command(
    plan: dict,
    input_path: str,
    output_path: str,
    *,
    workdir: str = "/tmp/rve_work",
    python: str = "python3",
    backend_py: str | None = None,
    models_dir: str | None = None,
    help_text: str = "",
    ffmpeg_path: str | None = None,
    overwrite: bool | None = None,
) -> list[str]:
    """Build the upstream ``rve-backend.py`` argv for one render.

    Mirrors the runbook's Cell 4 exactly: ``-b``/``--precision auto`` and
    the three encoder presets always; the interpolation block (model,
    factor, scene-detect method + threshold) only when an interpolation
    model is set; the upscale model only when one is set. Optional flags
    follow the runbook's live-``--help`` guard: ``--ffmpeg_path`` only if
    it appears in *help_text* and is not plain ``ffmpeg``, ``--overwrite``
    only if it appears in *help_text* (``overwrite`` overrides the guard
    explicitly when not None).
    """
    workdir = str(workdir).rstrip("/")
    backend_py = backend_py or f"{workdir}/video-enhancer/backend/rve-backend.py"
    models_dir = models_dir or f"{workdir}/video-enhancer/models"

    cmd = [
        python, backend_py,
        "-i", str(input_path),
        "-o", str(output_path),
        "-b", str(plan.get("backend") or "pytorch").lower(),
        "--precision", "auto",
        "--video_encoder_preset", str(plan.get("video_encoder") or "libx264"),
        "--audio_encoder_preset", str(plan.get("audio_encoder") or "copy_audio"),
        "--subtitle_encoder_preset", str(plan.get("subtitle_encoder") or "copy_subtitle"),
    ]

    interpolate = _model_or_none(plan.get("interpolate_model"))
    if interpolate:
        cmd += [
            "--interpolate_model",
            f"{models_dir}/{runbook.model_filename(interpolate)}",
        ]
        # Only pass a factor the plan actually names: silently defaulting to
        # ×2 would double the frames of a plan that never asked to
        # interpolate. The backend's own default applies when omitted.
        factor = plan.get("interpolate_factor")
        if factor is not None:
            cmd += ["--interpolate_factor", str(factor)]
        cmd += [
            "--scene_detect_method",
            str(plan.get("scene_detect_method") or "pyscenedetect"),
            "--scene_detect_threshold",
            str(plan.get("scene_detect_threshold", 3.5)),
        ]

    upscale = _model_or_none(plan.get("upscale_model"))
    if upscale:
        cmd += ["--upscale_model",
                f"{models_dir}/{runbook.model_filename(upscale)}"]

    if help_text and "--ffmpeg_path" in help_text \
            and ffmpeg_path and ffmpeg_path != "ffmpeg":
        cmd += ["--ffmpeg_path", str(ffmpeg_path)]
    want_overwrite = ("--overwrite" in help_text) if overwrite is None else overwrite
    if want_overwrite:
        cmd += ["--overwrite"]
    return cmd


# --------------------------------------------------------------------------
# Plain FFmpeg encode / scale template (no RVE, no GPU models)
# --------------------------------------------------------------------------

def build_ffmpeg_encode_command(
    input_path: str,
    output_path: str,
    *,
    video_preset: str = "libx264",
    audio_preset: str = "copy_audio",
    subtitle_preset: str = "copy_subtitle",
    scale_factor=None,
    nvenc_ok=None,
    ffmpeg: str = "ffmpeg",
    duration=None,
    interpolate_factor=None,
    input_fps=None,
    output_fps=None,
    quality=None,
    stage_order=None,
) -> CommandBuild:
    """Build a plain FFmpeg re-encode argv from RVE preset strings.

    Translates each preset through the mapping tables above, applies the
    NVENC fallback rule, and adds an optional lanczos ``scale`` filter
    (the template's *upscaling* half when no learned upscaler is used).

    *quality* is a tier (``high|balanced|compact``, default balanced)
    that auto-selects CRF/CQ + preset for the encoder family — never a
    bitrate (see :data:`QUALITY_PROFILES`). Encoders with no template
    CRF dial (ffv1/prores/vulkan) warn when a non-balanced tier is
    explicitly requested.

    Frame interpolation (explicit opt-in only): pass
    ``interpolate_factor`` with a known ``input_fps``, or an absolute
    ``output_fps``, to add FFmpeg ``minterpolate`` (motion-compensated,
    CPU, NOT RIFE). By default interpolation runs BEFORE the scale
    (``stage_order="interpolate_first"``: new frames are synthesized
    at input resolution, then scaled — cheaper). Pass
    ``stage_order="upscale_first"`` to run the lanczos scale first
    and interpolate at output size instead (RESEARCH §22 trade-offs).
    ``ValueError`` when interpolation is requested without a usable
    frame rate (see :func:`minterpolate_target_fps`), or on an
    unknown ``stage_order``.
    """
    effective, warnings = resolve_video_preset(video_preset, nvenc_ok)
    encoder = PRESET_TO_FFMPEG_ENCODER.get(effective, effective)
    tier, profile = quality_profile(quality)

    argv = [str(ffmpeg), "-y", "-i", str(input_path)]
    if duration is not None:
        argv += ["-t", str(duration)]
    if stage_order is not None and stage_order not in runbook.STAGE_ORDERS:
        raise ValueError(
            f"stage_order {stage_order!r} is not valid; choose one of "
            f"{', '.join(runbook.STAGE_ORDERS)}")
    filters = []
    target_fps = minterpolate_target_fps(
        interpolate_factor=interpolate_factor,
        input_fps=input_fps, output_fps=output_fps)
    vf = scale_filter(scale_factor)
    if target_fps is not None:
        warnings.append(
            "using FFmpeg minterpolate (CPU motion-compensated frame "
            f"interpolation to {_fps_text(target_fps)} fps) — this is "
            "NOT RIFE; expect slower processing and possible artifacts "
            "on scene cuts/fast motion (the RVE backend path does RIFE)")
        if stage_order == "upscale_first":
            warnings.append(
                "stage_order=upscale_first: lanczos scale runs BEFORE "
                "minterpolate, so interpolation happens at output size "
                "(default interpolate_first synthesizes at source size "
                "first, then scales — cheaper)")
            if vf:
                filters.append(vf)
            filters.append(minterpolate_filter(target_fps))
        else:
            filters.append(minterpolate_filter(target_fps))
            if vf:
                filters.append(vf)
    elif vf:
        filters.append(vf)
    if filters:
        argv += ["-vf", ",".join(filters)]
    argv += ["-c:v", encoder]
    if encoder in ("libx264", "libx265"):
        argv += ["-crf", str(profile["crf"]),
                 "-preset", profile["x26x_preset"]]
    elif encoder in ("h264_nvenc", "hevc_nvenc"):
        # -cq is NVENC's constant-quality mode: quality-sized output
        # with no bitrate target to aim at.
        argv += ["-preset", profile["nvenc_preset"],
                 "-cq", str(profile["nvenc_cq"])]
    elif encoder == "libvpx-vp9":
        argv += ["-crf", str(profile["vp9_crf"]), "-b:v", "0"]
    elif encoder == "libsvtav1":
        argv += ["-crf", str(profile["av1_crf"])]
    elif quality is not None and tier != "balanced":
        warnings.append(
            f"quality tier {tier!r} has no template CRF/CQ dial for "
            f"encoder {encoder!r}; its own defaults are used (the "
            "tier only auto-sizes x264/x265/NVENC/VP9/AV1 encodes)")

    audio = AUDIO_PRESET_TO_FFMPEG_ENCODER.get(str(audio_preset), str(audio_preset))
    argv += ["-c:a", audio]
    if audio not in ("copy",):
        argv += ["-b:a", f"{profile['audio_kbps']}k"]

    subtitle = SUBTITLE_PRESET_TO_FFMPEG_ENCODER.get(
        str(subtitle_preset), str(subtitle_preset))
    argv += ["-c:s", subtitle]
    argv += [str(output_path)]

    suffix = Path(str(output_path)).suffix.lower()
    if suffix == ".mp4":
        if audio == "copy":
            warnings.append(
                "copying the audio codec into MP4 can drop it; "
                "the runbook's failure table says to keep .mkv output")
        if subtitle == "copy":
            warnings.append(
                "copying the subtitle codec into MP4 can drop it; "
                "the runbook's failure table says to keep .mkv output")
    return CommandBuild(argv=argv, preset=effective,
                        ffmpeg_encoder=encoder, quality=tier,
                        warnings=warnings)


def plan_to_ffmpeg_command(
    plan: dict,
    input_path: str,
    output_path: str,
    *,
    nvenc_ok=None,
    ffmpeg: str = "ffmpeg",
    scale_factor=None,
    ffmpeg_interpolate_factor=None,
    input_fps=None,
    output_fps=None,
    quality=None,
    stage_order=None,
) -> CommandBuild:
    """FFmpeg template command for a render *plan*.

    Presets come from the plan; the scale factor defaults to the one in
    the plan's upscale model name (``2x_…`` → 2× lanczos). An interpolation
    model in the plan produces a warning: the FFmpeg template cannot do
    RIFE-style interpolation — that path is :func:`build_rve_command`.

    *Separately*, a caller may explicitly request the template's own
    interpolation via ``ffmpeg_interpolate_factor`` (+ ``input_fps`` or
    ``output_fps``): that adds FFmpeg ``minterpolate`` and is labelled
    as such. It never replaces the named RIFE model — if both are
    present the warning says the RIFE model is still not applied.
    """
    if scale_factor is None:
        scale_factor = scale_factor_from_upscale_model(plan.get("upscale_model"))
    build = build_ffmpeg_encode_command(
        input_path, output_path,
        video_preset=str(plan.get("video_encoder") or "libx264"),
        audio_preset=str(plan.get("audio_encoder") or "copy_audio"),
        subtitle_preset=str(plan.get("subtitle_encoder") or "copy_subtitle"),
        scale_factor=scale_factor,
        nvenc_ok=nvenc_ok,
        ffmpeg=ffmpeg,
        interpolate_factor=ffmpeg_interpolate_factor,
        input_fps=input_fps,
        output_fps=output_fps,
        quality=quality if quality is not None else plan.get("quality"),
        stage_order=stage_order,
    )
    model = _model_or_none(plan.get("interpolate_model"))
    if model:
        note = (
            "the plan names an interpolation model, but the plain FFmpeg "
            "template cannot interpolate frames with RIFE (no RIFE in "
            "FFmpeg); use build_rve_command for the RVE backend path"
        )
        if ffmpeg_interpolate_factor is not None or output_fps is not None:
            note += ("; the explicitly requested FFmpeg minterpolate "
                     "is applied instead — the named RIFE model itself "
                     "is NOT applied by this template")
        build.warnings.append(note)
    return build


# --------------------------------------------------------------------------
# Two-GPU split / concat / remux (runbook §4.6)
# --------------------------------------------------------------------------

def split_command(input_path, output_pattern, duration, *, parts=2,
                  ffmpeg="ffmpeg") -> list[str]:
    """Video-only ``-f segment`` split at the runbook's even boundaries."""
    times = runbook.split_times(float(duration), int(parts))
    segment_times = ",".join(f"{t:.3f}" for t in times)
    return [
        str(ffmpeg), "-y", "-i", str(input_path),
        "-map", "0:v:0", "-c", "copy",
        "-f", "segment", "-segment_times", segment_times,
        "-reset_timestamps", "1", str(output_pattern),
    ]


def concat_list_text(parts) -> str:
    """Body of the concat demuxer list file (single-quotes escaped)."""
    lines = []
    for part in parts:
        escaped = str(part).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    return "\n".join(lines) + ("\n" if lines else "")


def concat_command(list_file, output_path, *, ffmpeg="ffmpeg") -> list[str]:
    """Lossless concat of the rendered halves (runbook §4.6 step 5)."""
    return [str(ffmpeg), "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file), "-c", "copy", str(output_path)]


def remux_command(video_only_path, original_path, output_path, *,
                  ffmpeg="ffmpeg") -> list[str]:
    """Remux the original audio/subtitles onto the enhanced video (§4.6)."""
    return [str(ffmpeg), "-y", "-i", str(video_only_path),
            "-i", str(original_path),
            "-map", "0:v:0", "-map", "1:a?", "-map", "1:s?",
            "-c", "copy", str(output_path)]


# --------------------------------------------------------------------------
# FFmpeg discovery + probes (the runbook's preflight, as reusable code)
# --------------------------------------------------------------------------

def find_ffmpeg(explicit=None) -> str | None:
    """Locate an ffmpeg binary: explicit > $FFMPEG_BIN/$FFMPEG > PATH >
    the ``imageio-ffmpeg`` wheel's bundled binary (test/CI convenience)."""
    candidates = [explicit, os.environ.get("FFMPEG_BIN"),
                  os.environ.get("FFMPEG")]
    for candidate in candidates:
        if candidate:
            return str(candidate)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None


def find_ffprobe(explicit=None) -> str | None:
    """Locate ffprobe: explicit > $FFPROBE > PATH (no bundled fallback —
    imageio-ffmpeg ships ffmpeg only, which is why probe_output parses
    ``ffmpeg -i`` instead)."""
    for candidate in (explicit, os.environ.get("FFPROBE")):
        if candidate:
            return str(candidate)
    return shutil.which("ffprobe")


def _run(argv, timeout=120):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def probe_ffmpeg(ffmpeg) -> dict:
    """Report which of the template's encoders *ffmpeg* actually has."""
    relevant = sorted(
        (set(PRESET_TO_FFMPEG_ENCODER.values())
         | set(AUDIO_PRESET_TO_FFMPEG_ENCODER.values())
         | set(SUBTITLE_PRESET_TO_FFMPEG_ENCODER.values()))
        - {"copy"})
    report = {"ffmpeg": str(ffmpeg), "available": False,
              "encoders": {name: False for name in relevant}}
    try:
        proc = _run([str(ffmpeg), "-hide_banner", "-encoders"], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return report
    text = proc.stdout or ""
    for name in relevant:
        # Encoder listing lines are like " V.....D libx264 ...".
        report["encoders"][name] = re.search(
            rf"^\s*\S{{6}}\s+{re.escape(name)}\s", text, re.M) is not None
    report["available"] = proc.returncode == 0 and bool(text.strip())
    return report


def probe_nvenc(ffmpeg, timeout=60) -> bool:
    """The runbook's 3-second synthetic NVENC preflight (§4.3 Cell 2).

    True only when a testsrc clip actually encodes with ``h264_nvenc``.
    An ffmpeg that merely *lists* the encoder but has no driver/GPU
    (``Cannot load libnvidia-encode.so.1``) correctly probes False.
    """
    argv = [str(ffmpeg), "-y", "-f", "lavfi",
            "-i", "testsrc=duration=3:size=640x360:rate=24",
            "-c:v", "h264_nvenc", "-f", "null", "-"]
    try:
        return _run(argv, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def build_test_clip_command(output_path, *, ffmpeg="ffmpeg", duration=3,
                            size="640x360", rate=24, audio=True) -> list[str]:
    """Lavfi synthetic clip: testsrc video (+ a sine tone if *audio*)."""
    argv = [str(ffmpeg), "-y", "-f", "lavfi",
            "-i", f"testsrc=duration={duration}:size={size}:rate={rate}"]
    if audio:
        argv += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
        argv += ["-c:a", "aac", "-shortest"]
    argv += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(output_path)]
    return argv


def _run_checked(argv, timeout=300):
    proc = _run(argv, timeout=timeout)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-10:])
        raise RuntimeError(
            f"command failed ({proc.returncode}): {shlex.join(argv)}\n{tail}")
    return proc


def make_test_clip(output_path, *, ffmpeg="ffmpeg", duration=3,
                   size="640x360", rate=24, audio=True) -> Path:
    """Create the synthetic clip at *output_path* (parents made)."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    _run_checked(build_test_clip_command(
        str(out), ffmpeg=ffmpeg, duration=duration, size=size,
        rate=rate, audio=audio))
    return out


def parse_ffmpeg_stream_info(stderr_text) -> dict:
    """Parse ``ffmpeg -i`` banner text into a stream-signature-like dict.

    Fields mirror ``runbook.stream_signatures_match`` (codec_name, width,
    height, pix_fmt, r_frame_rate) so probe results can feed it directly.
    Missing fields are simply absent.
    """
    info: dict = {}
    # Parse field-by-field rather than with one long regex: banners vary
    # ("yuv420p(progressive)" vs ffmpeg 9's "yuv420p(tv, progressive)" —
    # note the comma *inside* the descriptor) and one brittle pattern
    # would silently lose the whole stream.
    line = re.search(r"Video:.*", stderr_text or "")
    if line:
        text = line.group(0)
        codec = re.search(r"Video:\s*(\w+)", text)
        if codec:
            info["codec_name"] = codec.group(1)
        pix_fmt = re.search(r"Video:[^,]*,\s*([A-Za-z0-9_]+)\s*[,(]", text)
        if pix_fmt:
            info["pix_fmt"] = pix_fmt.group(1)
        dims = re.search(r"\b(\d{2,5})x(\d{2,5})\b", text)
        if dims:
            info["width"] = int(dims.group(1))
            info["height"] = int(dims.group(2))
        fps = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*fps", text)
        if fps:
            value = float(fps.group(1))
            info["r_frame_rate"] = f"{int(value)}/1" if value == int(value) \
                else str(value)
    audio = re.search(r"Audio:\s*(\w+)", stderr_text or "")
    if audio:
        info["audio_codec"] = audio.group(1)
    return info


def probe_output(ffmpeg, path) -> dict:
    """Stream info for *path* via ``ffmpeg -i`` (works without ffprobe).

    Adds ``duration_seconds`` (from the ``Duration:`` banner line; absent
    for still images) so callers can verify rate/duration contracts —
    see the CLI ``verify`` subcommand.
    """
    try:
        proc = _run([str(ffmpeg), "-i", str(path)], timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"cannot probe {path}: {exc}") from exc
    text = (proc.stderr or "") + (proc.stdout or "")
    info = parse_ffmpeg_stream_info(text)
    duration = re.search(
        r"Duration:\s*(\d+):(\d+):([0-9.]+)", text)
    if duration:
        hours, minutes, seconds = duration.groups()
        info["duration_seconds"] = (
            int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    info["path"] = str(path)
    try:
        info["size_bytes"] = Path(path).stat().st_size
    except OSError:
        info["size_bytes"] = None
    return info


def smoke_encode(output_dir, *, ffmpeg=None, video_preset="libx264",
                 scale_factor=2, audio_preset="aac") -> dict:
    """Live template proof: synthetic clip → scaled re-encode → verify.

    Encodes a 3 s testsrc+sine clip at *scale_factor* with the preset
    resolution rules above (NVENC is really probed when the preset needs
    it and no explicit verdict was supplied — ``nvenc_ok`` is not a
    parameter here by design, the probe *is* the path). Returns a report
    dict; raises RuntimeError when no ffmpeg exists or an encode fails.
    """
    binary = find_ffmpeg(ffmpeg)
    if not binary:
        raise RuntimeError(
            "no ffmpeg found (install ffmpeg, set $FFMPEG_BIN, or "
            "pip install imageio-ffmpeg for the bundled binary)")
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    nvenc_ok = None
    if str(video_preset) in runbook.NVENC_PRESETS:
        nvenc_ok = probe_nvenc(binary)

    src = make_test_clip(out_dir / "smoke_in.mkv", ffmpeg=binary)
    dst = out_dir / f"smoke_out_{int(scale_factor or 1)}x.mkv"
    build = build_ffmpeg_encode_command(
        str(src), str(dst),
        video_preset=str(video_preset),
        audio_preset=audio_preset,
        subtitle_preset="copy_subtitle",
        scale_factor=scale_factor,
        nvenc_ok=nvenc_ok,
        ffmpeg=binary,
    )
    _run_checked(build.argv)
    probed = probe_output(binary, dst)
    return {
        "ffmpeg": binary,
        "nvenc_probe_ok": nvenc_ok,
        "requested_preset": str(video_preset),
        "effective_preset": build.preset,
        "ffmpeg_encoder": build.ffmpeg_encoder,
        "fell_back": build.preset != str(video_preset),
        "scale_factor": scale_factor,
        "warnings": build.warnings,
        "command": build.command,
        "input": {"path": str(src), "size_bytes": src.stat().st_size},
        "output": probed,
    }
