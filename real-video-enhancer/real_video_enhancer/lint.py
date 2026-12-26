"""Check a render plan against the REAL-Video-Enhancer runbook's own facts.

A plan is a small JSON document describing one render: the backend, the
encoder presets, the models, the interpolation factor and the scene-detect
settings. This linter checks it against the verified enums in ``runbook.py``
so a wrong preset or an unknown model filename is caught *before* a Colab or
Kaggle session is spent on it.

It cannot check the things that only fail on a GPU — whether the container has
NVENC, whether the checkpoint downloads, whether the render completes. Those
stay in the runbook's section 5 troubleshooting table, which this linter
points at.

Usage::

    video-enhancer lint plans/plan.json
    python3 -m real_video_enhancer.lint plans/plan.json --json

Exit status is 0 when nothing is wrong and 1 when at least one error is found.

Migrated 2026-12-25 from ``freeforall1932-design/dionysus``
``workbench/projects/real-video-enhancer/tools/lint_runbook.py`` (rules
unchanged; package import + usage lines adapted). The ``video-enhancer``
CLI's ``lint`` subcommand is the primary entry point; this module's own
``main`` is kept for parity with the Dionysus tests.
"""

from __future__ import annotations

import argparse
import json

from . import runbook

#: FFmpeg encoder names that are *not* RVE preset strings. Passing one of
#: these is the confusion the runbook calls out in section 2.1.
FFMPEG_ENCODER_NAMES = (
    "h264_nvenc",
    "hevc_nvenc",
    "h264_vulkan",
    "h264_qsv",
    "h264_amf",
    "libx264_vulkan",
    "nvenc_h264",
    "nvenc_hevc",
)


class Finding:
    """One linter result."""

    def __init__(self, level: str, code: str, message: str) -> None:
        self.level = level
        self.code = code
        self.message = message

    def as_dict(self) -> dict:
        return {"level": self.level, "code": self.code, "message": self.message}

    def __str__(self) -> str:
        return f"{self.level.upper():7s} {self.code}: {self.message}"


def lint(plan: dict) -> list[Finding]:
    """Check *plan* and return every finding."""
    findings: list[Finding] = []
    if not isinstance(plan, dict):
        return [Finding("error", "plan-not-an-object",
                        f"the plan must be a JSON object, got {type(plan).__name__}")]

    findings += _check_mode(plan)
    findings += _check_content(plan)
    findings += _check_backend(plan)
    findings += _check_presets(plan)
    findings += _check_models(plan)
    findings += _check_factors(plan)
    findings += _check_scene_detect(plan)
    findings += _check_disk(plan)
    findings += _check_output(plan)
    return findings


#: Plan modes (template addition 2026-12-25; absent = "video", so every
#: pre-existing video plan lints exactly as before).
MODES = ("video", "image")

#: Still-image output containers for mode="image". Lives here, not in
#: runbook.py, because the transcribed runbook facts are video-only.
IMAGE_OUTPUT_CONTAINERS = ("png", "webp", "jpg", "jpeg", "cbz")


def _check_mode(plan: dict) -> list[Finding]:
    """Video/image mode rules (standalone template, 2026-12-25).

    A still image has no frames to interpolate, its container cannot be
    ``mkv``, and a manhwa strip needs its banding declared up front.
    Also warns (never errors) when a used model filename carries no
    ``model_sha256`` pin — downloads are fetched at run time, so an
    unpinned name is a silent-substitution risk.
    """
    findings: list[Finding] = []
    mode = str(plan.get("mode") or "video").lower()
    if mode not in MODES:
        findings.append(Finding(
            "error", "mode-unknown",
            f"mode {mode!r} is not one of {MODES}"))
        return findings

    # Banding / declared input size, whenever the plan carries them.
    strip = plan.get("strip_height")
    if strip is not None:
        if isinstance(strip, bool) or not isinstance(strip, int) or strip <= 0:
            findings.append(Finding(
                "error", "strip-height-invalid",
                f"strip_height must be a positive integer (rows per "
                f"band), got {strip!r}"))
    for field in ("input_width", "input_height"):
        value = plan.get(field)
        if value is not None and (isinstance(value, bool)
                                  or not isinstance(value, int)
                                  or value <= 0):
            findings.append(Finding(
                "error", "input-size-invalid",
                f"{field} must be a positive integer, got {value!r}"))

    pins = plan.get("model_sha256")
    pins = pins if isinstance(pins, dict) else {}
    for field in ("interpolate_model", "upscale_model"):
        name = str(plan.get(field) or "").strip()
        if name and name.lower() != "none":
            filename = runbook.model_filename(name)
            if filename not in pins:
                findings.append(Finding(
                    "warning", "model-unpinned",
                    f"{field} {filename!r} has no model_sha256 pin; the "
                    "file is fetched at run time from the releases URL "
                    "with no integrity check"))

    if mode != "image":
        return findings

    interpolate = str(plan.get("interpolate_model") or "").strip()
    if interpolate and interpolate.lower() != "none":
        findings.append(Finding(
            "error", "image-interpolate-model",
            "mode is 'image' but the plan names an interpolation model; "
            "a still image has no frames to interpolate — use "
            "mode 'video' for RIFE/GMFSS/GIMMVFI renders"))
    container = str(plan.get("output_container") or "").lower()
    if container and container not in IMAGE_OUTPUT_CONTAINERS:
        findings.append(Finding(
            "error", "image-output-container-unknown",
            f"output_container {container!r} is not a still-image "
            f"container; valid values are {IMAGE_OUTPUT_CONTAINERS} "
            "('.cbz' is packed by the images batch command, not ffmpeg)"))
    return findings


def _model_content_tags(filename: str) -> set[str]:
    """Content types whose recommendation list names *filename*."""
    tags = set()
    for content, rec in runbook.MODEL_RECOMMENDATIONS.items():
        if content == "auto":
            continue
        if filename in rec["interpolate_models"] \
                or filename in rec["upscale_models"]:
            tags.add(content)
    return tags


def _check_content(plan: dict) -> list[Finding]:
    """content_type / quality vocabulary + cross-content model warnings.

    ``content_type`` says what the picture is (anime cel footage vs
    live-action vs manga/manhwa stills) so the right model family is
    picked (runbook.MODEL_RECOMMENDATIONS). ``quality`` is the output
    tier (high|balanced|compact; auto CRF/CQ in the FFmpeg template,
    never a bitrate). Unknown values are errors; a model from the
    *other* content family is a warning, not an error — owners may
    deliberately cross over, but should never do so unknowingly.
    """
    findings: list[Finding] = []
    content = str(plan.get("content_type") or "auto").lower()
    if content not in runbook.CONTENT_TYPES:
        findings.append(Finding(
            "error", "content-type-unknown",
            f"content_type {content!r} is not one of "
            f"{runbook.CONTENT_TYPES}"))
        content = "auto"
    quality = str(plan.get("quality") or "balanced").lower()
    if quality not in runbook.QUALITY_TIERS:
        findings.append(Finding(
            "error", "quality-unknown",
            f"quality {quality!r} is not one of {runbook.QUALITY_TIERS} "
            "(the tier auto-selects CRF/CQ per encoder in the FFmpeg "
            "template; there is no bitrate field)"))

    mode = str(plan.get("mode") or "video").lower()
    if content in ("manga", "manhwa") and mode == "video":
        findings.append(Finding(
            "warning", "content-mode-mismatch",
            f"content_type {content!r} describes still images but mode "
            "is 'video'; use 'anime' for animated/video content or "
            "mode 'image' for manga/manhwa pages"))
    if content == "anime" and mode == "image":
        findings.append(Finding(
            "warning", "content-mode-mismatch",
            "content_type 'anime' with mode 'image' is fine for anime "
            "stills, but 'manga'/'manhwa' carry the stills guidance "
            "(sharpness vs colour strips)"))

    # Cross-family model warnings (anime <-> live-action). manga/manhwa
    # share the anime upscale family, so only live-action-only models
    # warn there; rife4.25 sits in both video families and never warns.
    watch = {"anime": {"live-action"}, "live-action": {"anime"},
             "manga": {"live-action"}, "manhwa": {"live-action"}}
    if content in watch:
        for field in ("interpolate_model", "upscale_model"):
            name = str(plan.get(field) or "").strip()
            if not name or name.lower() == "none":
                continue
            tags = _model_content_tags(runbook.model_filename(name))
            if tags and content not in tags and tags & watch[content]:
                findings.append(Finding(
                    "warning", "content-model-mismatch",
                    f"{field} {runbook.model_filename(name)!r} is a "
                    f"{'/'.join(sorted(tags))} model but content_type is "
                    f"{content!r}; see the recommended {content} models "
                    "in runbook.MODEL_RECOMMENDATIONS (warning only — "
                    "crossovers are allowed when deliberate)"))
    return findings


def _check_backend(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    backend = str(plan.get("backend", "pytorch")).lower()
    if backend not in runbook.BACKENDS:
        findings.append(Finding(
            "error", "backend-unknown",
            f"backend {backend!r} is not one of {runbook.BACKENDS}",
        ))
    elif backend == "tensorrt":
        free = plan.get("free_disk_gb")
        if isinstance(free, (int, float)) and free < runbook.MIN_FREE_GB_TENSORRT:
            findings.append(Finding(
                "error", "tensorrt-disk-short",
                f"the TensorRT backend needs about {runbook.MIN_FREE_GB_TENSORRT} GB "
                f"of free scratch space, but the plan reports {free} GB; the "
                "runbook recommends PyTorch on a T4",
            ))
        else:
            findings.append(Finding(
                "warning", "tensorrt-slow-first-compile",
                "the TensorRT backend compiles an engine once per unique "
                "resolution, so it only pays off for batch runs of the same "
                "resolution in one session",
            ))
    return findings


def _check_presets(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    checks = (
        ("video_encoder", runbook.VIDEO_ENCODER_PRESETS),
        ("audio_encoder", runbook.AUDIO_ENCODER_PRESETS),
        ("subtitle_encoder", runbook.SUBTITLE_ENCODER_PRESETS),
    )
    for field, allowed in checks:
        value = plan.get(field)
        if value is None:
            continue
        text = str(value)
        if text in FFMPEG_ENCODER_NAMES:
            findings.append(Finding(
                "error", "preset-is-ffmpeg-name",
                f"{field} is {text!r}, which is an FFmpeg encoder name, not an "
                f"RVE preset; the valid presets are {', '.join(allowed)}",
            ))
            continue
        if text not in allowed:
            findings.append(Finding(
                "error", "preset-unknown",
                f"{field} is {text!r}, which is not a valid preset; the valid "
                f"values are {', '.join(allowed)}",
            ))
    video = str(plan.get("video_encoder", "") or "")
    if video in runbook.NVENC_PRESETS and plan.get("nvenc_ok") is False:
        findings.append(Finding(
            "error", "nvenc-preset-without-nvenc",
            f"video_encoder is {video!r} but the plan records that the NVENC "
            "preflight failed; use libx264 or libx265 instead",
        ))
    elif video in runbook.NVENC_PRESETS and plan.get("nvenc_ok") is None:
        findings.append(Finding(
            "warning", "nvenc-preset-unverified",
            f"video_encoder is {video!r} but the plan does not record the "
            "NVENC preflight result; the runbook auto-falls back to libx264 "
            "when it fails",
        ))
    return findings


def _check_models(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    for field, allowed in (("interpolate_model", runbook.INTERPOLATE_MODELS),
                           ("upscale_model", runbook.UPSCALE_MODELS)):
        value = plan.get(field)
        if value is None:
            continue
        text = str(value)
        if text.lower() in ("none", ""):
            continue
        filename = runbook.model_filename(text)
        if filename not in allowed:
            findings.append(Finding(
                "error", "model-unknown",
                f"{field} names {filename!r}, which is not a verified model "
                f"filename; see section 2.2 of the runbook",
            ))
            continue
        if not text.startswith("http"):
            findings.append(Finding(
                "info", "model-download-url",
                f"{field} is given as a bare filename; the runbook downloads it "
                f"from {runbook.MODEL_RELEASES_URL}/{filename}",
            ))
    if plan.get("interpolate_model") and plan.get("upscale_model"):
        if str(plan.get("interpolate_model")).lower() == "none" and \
           str(plan.get("upscale_model")).lower() == "none":
            findings.append(Finding(
                "error", "nothing-to-do",
                "both interpolation and upscaling are disabled, so the render "
                "would only re-encode the input",
            ))
    return findings


def _check_factors(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    value = plan.get("interpolate_factor")
    if value is None:
        return findings
    try:
        factor = runbook.interpolate_factor(value)
    except ValueError as exc:
        findings.append(Finding("error", "interpolate-factor-invalid", str(exc)))
        return findings
    if factor not in (2, 3, 4):
        findings.append(Finding(
            "warning", "interpolate-factor-unusual",
            f"interpolate_factor is {factor}; the runbook uses 2",
        ))
    return findings


def _check_scene_detect(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    method = plan.get("scene_detect_method")
    if method is not None and str(method) not in runbook.SCENE_DETECT_METHODS:
        findings.append(Finding(
            "error", "scene-detect-method-unknown",
            f"scene_detect_method is {method!r}, which is not one of "
            f"{runbook.SCENE_DETECT_METHODS}",
        ))
    threshold = plan.get("scene_detect_threshold")
    if threshold is None:
        return findings
    try:
        value = runbook.scene_detect_threshold(threshold)
    except ValueError as exc:
        findings.append(Finding("error", "scene-detect-threshold-invalid", str(exc)))
        return findings
    if value < 0:
        findings.append(Finding(
            "error", "scene-detect-threshold-negative",
            f"scene_detect_threshold is {value}; it must not be negative",
        ))
    elif value < 2.5:
        findings.append(Finding(
            "warning", "scene-detect-threshold-sensitive",
            f"scene_detect_threshold is {value}, which is more sensitive than "
            "the runbook's default of 3.5; it may split on subtle motion",
        ))
    return findings


def _check_disk(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    free = plan.get("free_disk_gb")
    if not isinstance(free, (int, float)):
        return findings
    backend = str(plan.get("backend", "pytorch")).lower()
    needed = runbook.MIN_FREE_GB_TENSORRT if backend == "tensorrt" \
        else runbook.MIN_FREE_GB_PYTORCH
    if plan.get("is_4k"):
        needed = max(needed, runbook.MIN_FREE_GB_4K)
    if free < needed:
        findings.append(Finding(
            "error", "disk-short",
            f"the plan reports {free} GB free, below the {needed} GB this "
            "render needs; keep all work inside /tmp/rve_work",
        ))
    working = plan.get("output_size_gb")
    if isinstance(working, (int, float)) and working > runbook.KAGGLE_WORKING_CAP_GB:
        findings.append(Finding(
            "error", "kaggle-working-cap-exceeded",
            f"the output is {working} GB, above Kaggle's "
            f"{runbook.KAGGLE_WORKING_CAP_GB} GB /kaggle/working cap; push it "
            "with rclone instead of copying it",
        ))
    return findings


def _check_output(plan: dict) -> list[Finding]:
    findings: list[Finding] = []
    container = str(plan.get("output_container", "") or "").lower()
    audio = str(plan.get("audio_encoder", "") or "")
    subtitle = str(plan.get("subtitle_encoder", "") or "")
    if container == "mp4":
        if audio == "copy_audio":
            findings.append(Finding(
                "warning", "mp4-copy-audio-risk",
                "copying the audio codec into MP4 can drop it; the runbook's "
                "failure table says to keep .mkv output",
            ))
        if subtitle == "copy_subtitle":
            findings.append(Finding(
                "warning", "mp4-copy-subtitle-risk",
                "copying the subtitle codec into MP4 can drop it; the runbook's "
                "failure table says to keep .mkv output",
            ))
    if plan.get("two_gpu"):
        parts = plan.get("expected_parts")
        if parts not in (None, 2):
            findings.append(Finding(
                "warning", "two-gpu-part-count",
                f"two_gpu mode expects exactly 2 segments, the plan expects "
                f"{parts}",
            ))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("plan", help="path to the render plan JSON")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)

    try:
        with open(args.plan, "r", encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR   plan-unreadable: {exc}")
        return 1

    findings = lint(plan)
    if args.json:
        print(json.dumps([f.as_dict() for f in findings], indent=2))
    else:
        for finding in findings:
            print(finding)
        errors = sum(1 for f in findings if f.level == "error")
        warnings = sum(1 for f in findings if f.level == "warning")
        print(f"\n{errors} error(s), {warnings} warning(s)")
    return 1 if any(f.level == "error" for f in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
