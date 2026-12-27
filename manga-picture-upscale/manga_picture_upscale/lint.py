
"""Validate manga/manhwa still-image plans before building commands.

A plan is JSON data, not permission to run a command.  The linter checks
image-specific fields, rejects interpolation requests, and warns when a
named model has no integrity pin.  It cannot prove that an external FFmpeg
binary or learned upscaler exists or works.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import runbook
from .image_upscale import _template_command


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


def _positive_int(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value > 0


def lint(plan: dict) -> list[Finding]:
    """Check an image plan and return all findings."""
    if not isinstance(plan, dict):
        return [Finding("error", "plan-not-an-object",
                        f"the plan must be a JSON object, got {type(plan).__name__}")]
    findings: list[Finding] = []
    mode = str(plan.get("mode") or "image").lower()
    if mode != "image":
        findings.append(Finding(
            "error", "mode-unknown",
            f"mode {mode!r} is not 'image'; video processing belongs to video-enhancer"))

    content = str(plan.get("content_type") or "auto").lower()
    if content not in runbook.CONTENT_TYPES:
        findings.append(Finding(
            "error", "content-type-unknown",
            f"content_type {content!r} is not one of {runbook.CONTENT_TYPES}"))

    container = str(plan.get("output_container") or "png").lower().lstrip(".")
    if container not in runbook.IMAGE_OUTPUT_CONTAINERS:
        findings.append(Finding(
            "error", "image-output-container-unknown",
            f"output_container {container!r} is not a still-image container; "
            f"valid values are {runbook.IMAGE_OUTPUT_CONTAINERS}"))

    interpolate = str(plan.get("interpolate_model") or "").strip()
    if interpolate and interpolate.lower() != "none":
        findings.append(Finding(
            "error", "image-interpolate-model",
            "a still image has no frames to interpolate; use video-enhancer for video"))

    model = str(plan.get("upscale_model") or "").strip()
    if model and model.lower() != "none":
        filename = runbook.model_filename(model)
        if filename not in runbook.UPSCALE_MODELS:
            findings.append(Finding(
                "error", "upscale-model-unknown",
                f"upscale_model {filename!r} is not in the still-image catalog"))
        pins = plan.get("model_sha256")
        if not isinstance(pins, dict) or filename not in pins:
            findings.append(Finding(
                "warning", "model-unpinned",
                f"{filename!r} has no model_sha256 pin; the external backend "
                "must supply and verify its weights"))

    scale = plan.get("scale", plan.get("scale_factor"))
    if scale is not None:
        try:
            value = int(str(scale).lower().removesuffix("x"))
        except (TypeError, ValueError):
            value = 0
        if not 1 <= value <= 4:
            findings.append(Finding(
                "error", "scale-invalid", "scale must be an integer from 1 to 4"))

    strip = plan.get("strip_height")
    if strip is not None and not _positive_int(strip):
        findings.append(Finding(
            "error", "strip-height-invalid",
            f"strip_height must be a positive integer, got {strip!r}"))
    overlap = plan.get("overlap", 0)
    if isinstance(overlap, bool) or not isinstance(overlap, int) or overlap < 0:
        findings.append(Finding(
            "error", "overlap-invalid", "overlap must be a non-negative integer"))
    elif _positive_int(strip) and overlap >= strip:
        findings.append(Finding(
            "error", "overlap-invalid",
            "overlap must be smaller than strip_height"))
    for field in ("input_width", "input_height"):
        value = plan.get(field)
        if value is not None and not _positive_int(value):
            findings.append(Finding(
                "error", "input-size-invalid",
                f"{field} must be a positive integer, got {value!r}"))
    quality = plan.get("image_quality")
    if quality is not None and (not _positive_int(quality) or quality > 100):
        findings.append(Finding(
            "error", "image-quality-invalid",
            f"image_quality must be an integer from 1 to 100, got {quality!r}"))

    command = plan.get("upscale_command")
    if command is not None:
        if not isinstance(command, str):
            findings.append(Finding(
                "error", "upscale-command-invalid", "upscale_command must be a string"))
        else:
            try:
                _template_command(command, "in.png", "out.png",
                                  model=None if model.lower() == "none" else model)
            except ValueError as exc:
                findings.append(Finding(
                    "error", "upscale-command-invalid", str(exc)))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m manga_picture_upscale.lint")
    parser.add_argument("plan", help="still-image plan JSON")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        with open(args.plan, encoding="utf-8") as handle:
            plan = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR   plan-unreadable: {exc}", file=sys.stderr)
        return 1
    findings = lint(plan)
    if args.json:
        print(json.dumps([finding.as_dict() for finding in findings], indent=2))
    else:
        for finding in findings:
            print(finding)
        errors = sum(finding.level == "error" for finding in findings)
        warnings = sum(finding.level == "warning" for finding in findings)
        print(f"\n{errors} error(s), {warnings} warning(s)")
    return int(any(finding.level == "error" for finding in findings))


if __name__ == "__main__":
    raise SystemExit(main())
