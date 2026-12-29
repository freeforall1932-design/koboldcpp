
"""Standalone manga/manhwa still-image upscaling CLI.

Commands are dry runs unless ``--execute`` is supplied.  FFmpeg is an
external binary; a learned upscaler is an operator-supplied command and
model files are never downloaded or bundled by this package.
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

from . import image_upscale as img
from . import lint as lint_mod
from . import runbook
from .ffmpeg import (find_ffmpeg, probe_output, scale_factor_from_upscale_model)

__all__ = ["main", "build_parser"]


def _load_plan(path) -> dict:
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        plan = json.load(handle)
    if not isinstance(plan, dict):
        raise ValueError(f"plan {path} must be a JSON object")
    return plan


def _print_findings(findings, stream=None) -> None:
    stream = stream or sys.stdout
    for finding in findings:
        print(finding, file=stream)
    errors = sum(finding.level == "error" for finding in findings)
    warnings = sum(finding.level == "warning" for finding in findings)
    print(f"\n{errors} error(s), {warnings} warning(s)", file=stream)


def _parse_scale(value):
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("", "none"):
        return 1
    if text.endswith("x"):
        text = text[:-1]
    try:
        result = int(text)
    except ValueError as exc:
        raise ValueError(f"scale must be like 2 or 2x, got {value!r}") from exc
    if not 1 <= result <= 4:
        raise ValueError(f"scale must be between 1 and 4, got {result}")
    return result


def _plan_and_scale(args) -> tuple[dict, int | None]:
    plan = _load_plan(getattr(args, "plan", None))
    if plan and not getattr(args, "force", False):
        errors = [f for f in lint_mod.lint(plan) if f.level == "error"]
        if errors:
            _print_findings(errors, stream=sys.stderr)
            raise ValueError("plan failed lint (use --force to override)")
    if getattr(args, "scale", None) is not None:
        scale = _parse_scale(args.scale)
    else:
        raw_scale = plan.get("scale", plan.get("scale_factor"))
        if raw_scale is not None:
            scale = _parse_scale(raw_scale)
        else:
            scale = scale_factor_from_upscale_model(plan.get("upscale_model")) or 2
    return plan, scale


def _model(args, plan) -> str | None:
    flagged = getattr(args, "upscale_model", None)
    if flagged:
        filename = runbook.model_filename(flagged)
        if filename not in runbook.UPSCALE_MODELS:
            raise ValueError(f"upscale model {filename!r} is not in the catalog")
        return filename
    named = runbook.model_filename(str(plan.get("upscale_model") or ""))
    return named if named in runbook.UPSCALE_MODELS else None


def _ffmpeg(args) -> str:
    return find_ffmpeg(getattr(args, "ffmpeg", None)) or "ffmpeg"


def _probe_height(ffmpeg, path, args, plan) -> int | None:
    explicit = getattr(args, "input_height", None) or plan.get("input_height")
    if explicit:
        return int(explicit)
    try:
        return probe_output(ffmpeg, path).get("height")
    except RuntimeError:
        return None


def _run_commands(commands) -> int:
    for argv in commands:
        proc = subprocess.run(argv)
        if proc.returncode:
            print(f"error: command exited {proc.returncode}: {shlex.join(argv)}",
                  file=sys.stderr)
            return proc.returncode
    return 0


def _prepare_output(output, intermediates=()) -> None:
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    for intermediate in intermediates:
        Path(intermediate).parent.mkdir(parents=True, exist_ok=True)


def _cmd_lint(args) -> int:
    try:
        plan = _load_plan(args.plan)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: plan unreadable: {exc}", file=sys.stderr)
        return 1
    findings = lint_mod.lint(plan)
    if args.json:
        print(json.dumps([f.as_dict() for f in findings], indent=2))
    else:
        _print_findings(findings)
    return int(any(f.level == "error" for f in findings))


def _cmd_models(args) -> int:
    print(json.dumps([runbook.model_detail(name) for name in runbook.UPSCALE_MODELS],
                     indent=2))
    return 0


def _build(args, src, dst, plan, scale):
    ffmpeg = _ffmpeg(args)
    strip_height = getattr(args, "strip_height", None) or plan.get("strip_height")
    input_height = None
    if strip_height:
        input_height = _probe_height(ffmpeg, src, args, plan)
        if not input_height:
            raise ValueError(
                "--strip-height needs the input height; probe it with FFmpeg "
                "or pass --input-height")
    return img.build_image_upscale(
        str(src), str(dst), scale_factor=scale, ffmpeg=ffmpeg,
        strip_height=int(strip_height) if strip_height else None,
        overlap=int(getattr(args, "overlap", None) or plan.get("overlap") or 0),
        upscale_command=(getattr(args, "upscale_command", None)
                         or plan.get("upscale_command")),
        input_height=input_height,
        tile_dir=getattr(args, "tile_dir", None), model=_model(args, plan),
        quality=getattr(args, "image_quality", None),
    )


def _cmd_image(args) -> int:
    try:
        plan, scale = _plan_and_scale(args)
        build = _build(args, args.input, args.output, plan, scale)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    executed = False
    if args.execute:
        _prepare_output(args.output, build.intermediates)
        rc = _run_commands(build.commands)
        executed = True
        if rc:
            return rc
        if not Path(args.output).is_file():
            print(f"error: upscaler did not create {args.output}", file=sys.stderr)
            return 1
    payload = {
        "commands": build.commands, "command_lines": build.command_lines,
        "output": build.output, "scale_factor": build.scale_factor,
        "warnings": build.warnings, "intermediates": build.intermediates,
        "executed": executed,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for line in build.command_lines:
            print(line)
        for warning in build.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _unique_output_name(src, fmt, taken) -> str:
    """Batch output filename that cannot collide with another input.

    ``page.jpg`` and ``page.png`` in one folder both wanted ``page.png``: the
    second overwrote the first (or was skipped as "already done" on a re-run).
    The original extension is kept as a disambiguator, which is stable across
    runs.
    """
    candidate = f"{src.stem}.{fmt}"
    if candidate in taken:
        candidate = f"{src.stem}{src.suffix.lower()}.{fmt}"
    counter = 2
    while candidate in taken:
        candidate = f"{src.stem}{src.suffix.lower()}-{counter}.{fmt}"
        counter += 1
    taken.add(candidate)
    return candidate


def _cmd_images(args) -> int:
    fmt = (args.format or "png").lower().lstrip(".")
    if fmt not in img.IMAGE_OUTPUT_FORMATS:
        print(f"error: --format must be one of {img.IMAGE_OUTPUT_FORMATS}",
              file=sys.stderr)
        return 2
    try:
        plan, scale = _plan_and_scale(args)
        sources = img.list_images(args.input_dir)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not sources:
        print(f"error: no images ({', '.join(img.IMAGE_EXTENSIONS)}) in {args.input_dir}",
              file=sys.stderr)
        return 1
    out_dir = Path(args.output_dir)
    entries: list[dict] = []
    taken: set[str] = set()
    for src in sources:
        dst = out_dir / _unique_output_name(src, fmt, taken)
        entry = {"input": str(src), "output": str(dst), "status": "planned",
                 "commands": []}
        if dst.exists() and not args.force:
            entry["status"] = "skipped"
            entries.append(entry)
            continue
        try:
            build = _build(args, src, dst, plan, scale)
        except (OSError, ValueError) as exc:
            entry.update(status="error", error=str(exc))
            entries.append(entry)
            continue
        entry["commands"] = build.command_lines
        entry["warnings"] = build.warnings
        if args.execute:
            _prepare_output(dst, build.intermediates)
            rc = _run_commands(build.commands)
            if rc or not dst.is_file():
                entry.update(status="error",
                             error=f"command exited {rc}" if rc else "output missing")
            else:
                entry["status"] = "done"
        entries.append(entry)
    archive = None
    if args.archive and args.execute:
        ready = [entry["output"] for entry in entries
                 if entry["status"] in ("done", "skipped")
                 and Path(entry["output"]).is_file()]
        archive = str(img.make_cbz(ready, args.archive))
    report = {"input_dir": str(args.input_dir), "output_dir": str(args.output_dir),
              "scale_factor": scale, "format": fmt, "executed": bool(args.execute),
              "archive": archive, "entries": entries}
    if args.execute:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "report.json").write_text(json.dumps(report, indent=2),
                                             encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for entry in entries:
            print(f"{entry['status']:8s} {entry['input']} -> {entry['output']}")
        counts = {state: sum(entry["status"] == state for entry in entries)
                  for state in ("done", "skipped", "planned", "error")}
        print(f"\n{counts['done']} done, {counts['skipped']} skipped, "
              f"{counts['planned']} planned, {counts['error']} error(s)"
              + (f"; archive: {archive}" if archive else ""))
    return int(any(entry["status"] == "error" for entry in entries))


def _cmd_verify(args) -> int:
    ffmpeg = find_ffmpeg(args.ffmpeg)
    if not ffmpeg:
        print("error: no FFmpeg found; install it or set FFMPEG_BIN", file=sys.stderr)
        return 2
    try:
        src = probe_output(ffmpeg, args.input)
        dst = probe_output(ffmpeg, args.output)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    checks = []
    if args.scale:
        for dimension in ("width", "height"):
            expected = src.get(dimension) * args.scale if src.get(dimension) else None
            actual = dst.get(dimension)
            checks.append({"check": f"{dimension}-scaled", "expected": expected,
                           "actual": actual,
                           "ok": expected is not None and expected == actual})
    ok = all(check["ok"] for check in checks) if checks else bool(dst.get("width"))
    payload = {"input": src, "output": dst, "checks": checks, "ok": ok}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for check in checks:
            print(f"[{'ok' if check['ok'] else 'FAIL'}] {check['check']}: "
                  f"expected {check['expected']}, got {check['actual']}")
        print("verify: " + ("PASS" if ok else "FAIL"))
    return int(not ok)


def _add_common_image_args(parser, batch=False) -> None:
    parser.add_argument("--plan", default=None, help="still-image plan JSON")
    parser.add_argument("--scale", default=None, help="integer factor like 2 or 2x")
    parser.add_argument("--strip-height", type=int, default=None,
                        help="slice tall images into bands of this many rows")
    parser.add_argument("--overlap", type=int, default=None,
                        help="shared rows between bands (trimmed when stitching)")
    parser.add_argument("--image-quality", type=int, default=None,
                        help="JPEG/WebP quality percent 1-100; PNG is lossless")
    parser.add_argument("--upscale-command", default=None,
                        help="operator template with {input}/{output} and optional {model}")
    parser.add_argument("--upscale-model", default=None,
                        choices=list(runbook.UPSCALE_MODELS),
                        help="model filename for a {model} placeholder")
    parser.add_argument("--ffmpeg", default=None, help="external FFmpeg binary")
    parser.add_argument("--force", action="store_true", help="override lint errors/reprocess outputs")
    parser.add_argument("--execute", action="store_true", help="run commands (default: dry run)")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    if not batch:
        parser.add_argument("--input-height", type=int, default=None,
                            help="input height when strip slicing is requested")
        parser.add_argument("--tile-dir", default=None, help="directory for slice intermediates")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manga-picture-upscale",
        description="Standalone manga/manhwa still-image upscaling (dry run by default)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", help="validate a still-image plan")
    p.add_argument("plan")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_lint)

    p = sub.add_parser("models", help="list still-image model metadata")
    p.set_defaults(func=_cmd_models)

    p = sub.add_parser("image", help="build or execute one image upscale")
    p.add_argument("-i", "--input", required=True)
    p.add_argument("-o", "--output", required=True)
    _add_common_image_args(p)
    p.set_defaults(func=_cmd_image)

    p = sub.add_parser("images", help="batch folder upscaling with report.json and optional CBZ")
    p.add_argument("input_dir")
    p.add_argument("-o", "--output-dir", required=True)
    p.add_argument("--format", default="png", choices=list(img.IMAGE_OUTPUT_FORMATS))
    p.add_argument("--archive", default=None, help="pack executed outputs into this .cbz")
    _add_common_image_args(p, batch=True)
    p.set_defaults(func=_cmd_images)

    p = sub.add_parser("verify", help="probe input/output and check image dimensions")
    p.add_argument("-i", "--input", required=True)
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--scale", type=int, default=None)
    p.add_argument("--ffmpeg", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
