"""``video-enhancer`` CLI — the side template's command surface.

Subcommands (all dry-run unless ``--execute`` is given):

* ``lint PLAN`` — check a render plan against the runbook facts
  (``real_video_enhancer.lint``); exit 1 on any error.
* ``build PLAN -i IN -o OUT`` — print the upstream ``rve-backend.py``
  command for a plan (refuses plans that fail lint, unless ``--force``).
* ``encode -i IN -o OUT`` — print the plain-FFmpeg encode/scale command
  from flags and/or a plan; ``--execute`` actually runs it. This is the
  template's local encoding half; note the owner rule (PLAN.md §3)
  that real renders belong on Colab/Kaggle — ``--execute`` is for the
  synthetic probe and short template checks.
* ``probe`` — report the discovered ffmpeg, which template encoders it
  has, the runbook's 3-second NVENC preflight result, and the preset
  that result recommends.
* ``model-probe FILE`` — check-only compatibility verdict for a
  bring-your-own model file (headers only; never executed).
* ``models [upscale|interpolate|all]`` — per-model detail cards: what
  each verified model is for, pros/cons, and its direct download URL.
* ``smoke -o DIR`` — end-to-end live proof on a synthetic clip:
  testsrc+sine → scaled re-encode (NVENC probed, falling back to
  libx264 exactly like the runbook) → ffprobe-style verification.
* ``split -i IN --duration S -o DIR`` / ``concat`` — the two-GPU
  chunk-parallel helpers: video-only ``-f segment`` split command, and
  the lossless concat (+ original-media remux) commands.
* ``image -i IN -o OUT`` / ``images DIR -o OUTDIR`` — still-image
  upscaling for manga/manhwa (lanczos template or a caller's
  ``{input}/{output}`` upscaler command, tall-strip slicing, batch
  skip-if-verified + ``report.json`` + optional ``.cbz``).
* ``verify -i IN -o OUT [--scale N] [--fps-factor N]`` — probe both
  files and assert the dimension/fps/duration contract.

Every ``main(argv)`` path returns an int exit code (0 ok, 1 lint/encode
failure, 2 usage/config error), matching the ``redraw-harness`` CLI
convention so the console scripts behave under ``sys.exit`` wrapping.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from . import encode as enc
from . import image_upscale as img
from . import lint as lint_mod
from . import model_probe
from . import runbook
from .config import ConfigError, load_plan_defaults

__all__ = ["main", "build_parser"]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _load_plan_file(path) -> dict:
    with open(path, encoding="utf-8") as fh:
        plan = json.load(fh)
    if not isinstance(plan, dict):
        raise ValueError(f"plan {path} must be a JSON object")
    return plan


def _print_findings(findings, stream=None) -> None:
    if stream is None:
        stream = sys.stdout
    errors = sum(1 for f in findings if f.level == "error")
    warnings = sum(1 for f in findings if f.level == "warning")
    for finding in findings:
        print(finding, file=stream)
    print(f"\n{errors} error(s), {warnings} warning(s)", file=stream)


def _run_argv(argv) -> int:
    proc = subprocess.run(argv)
    return int(proc.returncode)


def _parse_scale(text):
    """``2`` / ``2x`` / ``none`` → int factor or None."""
    if text is None:
        return None
    cleaned = str(text).strip().lower()
    if cleaned in ("", "none", "1", "1x"):
        return None if cleaned in ("none", "") else 1
    if cleaned.endswith("x"):
        cleaned = cleaned[:-1]
    return int(cleaned)  # ValueError → caller maps to exit 2


# --------------------------------------------------------------------------
# subcommands
# --------------------------------------------------------------------------

def _cmd_lint(args) -> int:
    try:
        plan = _load_plan_file(args.plan)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR   plan-unreadable: {exc}")
        return 1
    findings = lint_mod.lint(plan)
    if args.json:
        print(json.dumps([f.as_dict() for f in findings], indent=2))
    else:
        _print_findings(findings)
    return 1 if any(f.level == "error" for f in findings) else 0


def _cmd_build(args) -> int:
    try:
        plan = _load_plan_file(args.plan)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR   plan-unreadable: {exc}", file=sys.stderr)
        return 1
    findings = lint_mod.lint(plan)
    errors = [f for f in findings if f.level == "error"]
    if errors and not args.force:
        _print_findings(findings, stream=sys.stderr)
        print("refusing to build a command for a plan that fails lint "
              "(re-run with --force to override)", file=sys.stderr)
        return 1
    help_text = ""
    if args.help_text_file:
        try:
            help_text = Path(args.help_text_file).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot read --help-text-file: {exc}", file=sys.stderr)
            return 2
    # Standalone local profile: explicit flag > env > cloud default.
    workdir = args.workdir or os.environ.get("RVE_WORKDIR") or "/tmp/rve_work"
    argv = enc.build_rve_command(
        plan, args.input, args.output,
        workdir=workdir,
        python=args.python or os.environ.get("RVE_PYTHON") or "python3",
        backend_py=args.backend_py or os.environ.get("RVE_BACKEND_PY"),
        models_dir=args.models_dir or os.environ.get("RVE_MODELS_DIR"),
        help_text=help_text, ffmpeg_path=args.ffmpeg_path,
        overwrite=args.overwrite,
    )
    warnings = [f.message for f in findings if f.level in ("warning", "info")]
    executed = False
    if getattr(args, "execute", False):
        print(shlex.join(argv), file=sys.stderr)
        rc = _run_argv(argv)
        executed = True
        if rc != 0:
            print(f"error: rve-backend exited {rc} (is the backend "
                  "checked out? --backend-py / $RVE_BACKEND_PY)",
                  file=sys.stderr)
            return rc
    if args.json:
        print(json.dumps({"argv": argv, "command": shlex.join(argv),
                          "warnings": warnings, "executed": executed,
                          "findings": [f.as_dict() for f in findings]},
                         indent=2))
    else:
        print(shlex.join(argv))
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _cmd_encode(args) -> int:
    plan: dict = {}
    if args.plan:
        try:
            plan = _load_plan_file(args.plan)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print(f"ERROR   plan-unreadable: {exc}", file=sys.stderr)
            return 1
    elif args.config:
        try:
            plan = load_plan_defaults(args.config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    try:
        scale = _parse_scale(args.scale) if args.scale is not None else None
    except ValueError:
        print(f"error: --scale must be like 2 or 2x, got {args.scale!r}",
              file=sys.stderr)
        return 2
    ffmpeg = enc.find_ffmpeg(args.ffmpeg) or "ffmpeg"
    # --interpolate-factor needs an absolute fps for minterpolate:
    # explicit flags win, else probe the input when it is a real file.
    input_fps = args.input_fps
    if (args.interpolate_factor is not None and input_fps is None
            and args.output_fps is None and Path(args.input).is_file()):
        try:
            probed = enc.probe_output(ffmpeg, args.input)
            input_fps = enc.parse_frame_rate(probed.get("r_frame_rate"))
        except RuntimeError:
            input_fps = None
    plan_interp = dict(ffmpeg_interpolate_factor=args.interpolate_factor,
                       input_fps=input_fps, output_fps=args.output_fps)
    direct_interp = dict(interpolate_factor=args.interpolate_factor,
                         input_fps=input_fps, output_fps=args.output_fps)
    try:
        build = enc.plan_to_ffmpeg_command(
            plan, args.input, args.output,
            nvenc_ok=args.nvenc_ok, ffmpeg=ffmpeg, scale_factor=scale,
            quality=args.quality, **plan_interp,
        ) if (args.plan or args.config or args.video_encoder is None
              ) else enc.build_ffmpeg_encode_command(
            args.input, args.output,
            video_preset=args.video_encoder or "libx264",
            audio_preset=args.audio_encoder or "copy_audio",
            subtitle_preset=args.subtitle_encoder or "copy_subtitle",
            scale_factor=scale, nvenc_ok=args.nvenc_ok, ffmpeg=ffmpeg,
            quality=args.quality, **direct_interp,
        )
        # Explicit flags win over the plan (flag > plan > default).
        # Rebuild once if any encoder flag was typed alongside a plan, so
        # the printed command never silently ignores what the user asked for.
        if (args.plan or args.config) and (args.video_encoder
                                           or args.audio_encoder
                                           or args.subtitle_encoder):
            merged = dict(plan)
            if args.video_encoder:
                merged["video_encoder"] = args.video_encoder
            if args.audio_encoder:
                merged["audio_encoder"] = args.audio_encoder
            if args.subtitle_encoder:
                merged["subtitle_encoder"] = args.subtitle_encoder
            build = enc.plan_to_ffmpeg_command(
                merged, args.input, args.output,
                nvenc_ok=args.nvenc_ok, ffmpeg=ffmpeg, scale_factor=scale,
                quality=args.quality, **plan_interp,
            )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    executed = False
    rc = 0
    if args.execute:
        print(build.command, file=sys.stderr)
        rc = _run_argv(build.argv)
        executed = True
        if rc != 0:
            print(f"error: encode command exited {rc}", file=sys.stderr)
            return rc if rc else 1
    if args.json:
        print(json.dumps({"argv": build.argv, "command": build.command,
                          "preset": build.preset,
                          "ffmpeg_encoder": build.ffmpeg_encoder,
                          "quality": build.quality,
                          "warnings": build.warnings,
                          "executed": executed}, indent=2))
    else:
        print(build.command)
        for warning in build.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return rc


def _cmd_probe(args) -> int:
    binary = enc.find_ffmpeg(args.ffmpeg)
    if not binary:
        print(json.dumps({"ffmpeg": None, "available": False,
                          "error": "no ffmpeg found (install ffmpeg, set "
                                   "$FFMPEG_BIN, or pip install "
                                   "imageio-ffmpeg)"}, indent=2))
        return 2
    report = enc.probe_ffmpeg(binary)
    # NVENC preflight only means something when the encoder is listed;
    # probe_nvenc records the real encode attempt either way.
    nvenc_ok = enc.probe_nvenc(binary)
    report["nvenc_probe_ok"] = nvenc_ok
    report["recommended_video_preset"] = "x264_nvenc" if nvenc_ok else "libx264"
    report["note"] = ("T4 has no hardware AV1 encode; av1 preset is "
                      "software-only (runbook §2.1)")
    report["video_encoders_labeled"] = runbook.labeled_values(
        runbook.VIDEO_ENCODER_PRESETS, runbook.describe_video_encoder)
    report["upscale_models_labeled"] = runbook.labeled_values(
        runbook.UPSCALE_MODELS, runbook.describe_upscale_model)
    report["interpolate_models_labeled"] = runbook.labeled_values(
        runbook.INTERPOLATE_MODELS, runbook.describe_interpolate_model)
    report["interpolate_modes_labeled"] = runbook.labeled_values(
        runbook.INTERPOLATE_MODES, runbook.describe_interpolate_mode)
    report["template_quality"] = {
        "crf": enc.TEMPLATE_CRF,
        "x26x_preset": enc.TEMPLATE_X26X_PRESET,
        "nvenc_preset": enc.TEMPLATE_NVENC_PRESET,
        "note": "plain-FFmpeg template dials: CRF lower = higher "
                "quality/bigger/slower; NVENC p1 fastest..p7 slowest",
    }
    report["numbering_guide"] = dict(runbook.NUMBERING_GUIDE)
    print(json.dumps(report, indent=2))
    return 0 if report["available"] else 2


def _cmd_model_probe(args) -> int:
    path = Path(args.file)
    if not path.is_file():
        print(f"error: no such file: {path}", file=sys.stderr)
        return 2
    report = model_probe.probe_model_file(path, pair_path=args.pair)
    print(json.dumps(report, indent=2))
    # 0 = a verdict was reached (compatible or locked); the verdict
    # itself is in the JSON. 2 stays reserved for usage errors.
    return 0


def _cmd_models(args) -> int:
    names = []
    if args.kind in ("upscale", "all"):
        names += list(runbook.UPSCALE_MODELS)
    if args.kind in ("interpolate", "all"):
        names += list(runbook.INTERPOLATE_MODELS)
    print(json.dumps([runbook.model_detail(n) for n in names], indent=2))
    return 0


def _cmd_smoke(args) -> int:
    try:
        scale = _parse_scale(args.scale)
    except ValueError:
        print(f"error: --scale must be like 2 or 2x, got {args.scale!r}",
              file=sys.stderr)
        return 2
    try:
        report = enc.smoke_encode(
            args.output_dir, ffmpeg=args.ffmpeg,
            video_preset=args.video_encoder,
            scale_factor=scale if scale is not None else 2,
        )
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        print(f"error: smoke encode failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


def _image_plan(args) -> dict:
    """Load --plan ({} when absent); raises ValueError on bad files."""
    if not getattr(args, "plan", None):
        return {}
    return _load_plan_file(args.plan)


def _resolve_image_scale(args, plan) -> int | None:
    if getattr(args, "scale", None) is not None:
        return _parse_scale(args.scale)
    from_model = enc.scale_factor_from_upscale_model(plan.get("upscale_model"))
    return from_model if from_model is not None else 2


def _resolve_image_model(args, plan):
    """Flag > plan upscale_model (verified filename only) > None."""
    flagged = getattr(args, "upscale_model", None)
    if flagged:
        return flagged
    named = runbook.model_filename(str(plan.get("upscale_model") or ""))
    return named if named in runbook.UPSCALE_MODELS else None


def _probe_height(ffmpeg, path, args, plan) -> int | None:
    height = getattr(args, "input_height", None) or plan.get("input_height")
    if height:
        return int(height)
    try:
        info = enc.probe_output(ffmpeg, path)
    except RuntimeError:
        return None
    return info.get("height")


def _run_commands(commands) -> int:
    for argv in commands:
        rc = _run_argv(argv)
        if rc != 0:
            print(f"error: command exited {rc}: {shlex.join(argv)}",
                  file=sys.stderr)
            return rc
    return 0


def _cmd_image(args) -> int:
    try:
        plan = _image_plan(args)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR   plan-unreadable: {exc}", file=sys.stderr)
        return 1
    if plan and not args.force:
        errors = [f for f in lint_mod.lint(plan) if f.level == "error"]
        if errors:
            for finding in errors:
                print(finding, file=sys.stderr)
            print("refusing: plan failed lint (re-run with --force)",
                  file=sys.stderr)
            return 1
    try:
        scale = _resolve_image_scale(args, plan)
    except ValueError:
        print(f"error: --scale must be like 2 or 2x, got {args.scale!r}",
              file=sys.stderr)
        return 2
    ffmpeg = enc.find_ffmpeg(args.ffmpeg) or "ffmpeg"
    strip_height = args.strip_height or plan.get("strip_height")
    input_height = None
    if strip_height:
        input_height = _probe_height(ffmpeg, args.input, args, plan)
        if not input_height:
            print("error: --strip-height needs the input height; could "
                  "not probe it (ffmpeg missing?) — pass --input-height",
                  file=sys.stderr)
            return 2
    try:
        build = img.build_image_upscale(
            args.input, args.output,
            scale_factor=scale, ffmpeg=ffmpeg,
            strip_height=int(strip_height) if strip_height else None,
            overlap=int(args.overlap or plan.get("overlap") or 0),
            upscale_command=args.upscale_command
            or plan.get("upscale_command"),
            input_height=input_height, tile_dir=args.tile_dir,
            model=_resolve_image_model(args, plan),
            quality=args.image_quality,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    executed = False
    if args.execute:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        if build.intermediates:
            Path(build.intermediates[0]).parent.mkdir(
                parents=True, exist_ok=True)
        rc = _run_commands(build.commands)
        executed = True
        if rc != 0:
            return rc
    if args.json:
        print(json.dumps({"commands": build.commands,
                          "command_lines": build.command_lines,
                          "output": build.output,
                          "scale_factor": build.scale_factor,
                          "warnings": build.warnings,
                          "intermediates": build.intermediates,
                          "executed": executed}, indent=2))
    else:
        for line in build.command_lines:
            print(line)
        for warning in build.warnings:
            print(f"warning: {warning}", file=sys.stderr)
    return 0


def _cmd_images(args) -> int:
    fmt = (args.format or "png").lower().lstrip(".")
    if fmt not in img.IMAGE_OUTPUT_FORMATS:
        print(f"error: --format must be one of {img.IMAGE_OUTPUT_FORMATS}, "
              f"got {args.format!r}", file=sys.stderr)
        return 2
    try:
        plan = _image_plan(args)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ERROR   plan-unreadable: {exc}", file=sys.stderr)
        return 1
    try:
        scale = _resolve_image_scale(args, plan)
    except ValueError:
        print(f"error: --scale must be like 2 or 2x, got {args.scale!r}",
              file=sys.stderr)
        return 2
    ffmpeg = enc.find_ffmpeg(args.ffmpeg) or "ffmpeg"
    strip_height = args.strip_height or plan.get("strip_height")
    upscale_command = args.upscale_command or plan.get("upscale_command")
    overlap = int(args.overlap or plan.get("overlap") or 0)
    try:
        sources = img.list_images(args.input_dir)
    except OSError as exc:
        print(f"error: cannot read input dir: {exc}", file=sys.stderr)
        return 2
    if not sources:
        print(f"error: no images ({', '.join(img.IMAGE_EXTENSIONS)}) "
              f"in {args.input_dir}", file=sys.stderr)
        return 1
    out_dir = Path(args.output_dir)
    entries: list[dict] = []
    for src in sources:
        dst = out_dir / f"{src.stem}.{fmt}"
        entry: dict = {"input": str(src), "output": str(dst),
                       "status": "planned", "commands": []}
        if dst.exists() and not args.force:
            entry["status"] = "skipped"
            entries.append(entry)
            continue
        input_height = None
        if strip_height:
            input_height = _probe_height(ffmpeg, src, args, plan)
            if not input_height:
                entry["status"] = "error"
                entry["error"] = ("could not probe height for strip "
                                  "slicing (ffmpeg missing?)")
                entries.append(entry)
                continue
        try:
            build = img.build_image_upscale(
                str(src), str(dst), scale_factor=scale, ffmpeg=ffmpeg,
                strip_height=int(strip_height) if strip_height else None,
                overlap=overlap, upscale_command=upscale_command,
                input_height=input_height,
                model=_resolve_image_model(args, plan),
                quality=args.image_quality)
        except ValueError as exc:
            entry["status"] = "error"
            entry["error"] = str(exc)
            entries.append(entry)
            continue
        entry["commands"] = build.command_lines
        entry["warnings"] = build.warnings
        if args.execute:
            out_dir.mkdir(parents=True, exist_ok=True)
            if build.intermediates:
                Path(build.intermediates[0]).parent.mkdir(
                    parents=True, exist_ok=True)
            rc = _run_commands(build.commands)
            if rc != 0:
                entry["status"] = "error"
                entry["error"] = f"command exited {rc}"
            else:
                entry["status"] = "done"
        entries.append(entry)

    archive = None
    if args.archive and args.execute:
        ready = [e["output"] for e in entries
                 if e["status"] in ("done", "skipped")
                 and Path(e["output"]).is_file()]
        archive = str(img.make_cbz(ready, args.archive))
    report = {"input_dir": str(args.input_dir),
              "output_dir": str(args.output_dir),
              "scale_factor": scale, "format": fmt,
              "executed": bool(args.execute), "archive": archive,
              "entries": entries}
    if args.execute:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "report.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for entry in entries:
            print(f"{entry['status']:8s} {entry['input']} -> {entry['output']}")
        counts = {s: sum(1 for e in entries if e["status"] == s)
                  for s in ("done", "skipped", "planned", "error")}
        print(f"\n{counts['done']} done, {counts['skipped']} skipped, "
              f"{counts['planned']} planned, {counts['error']} error(s)"
              + (f"; archive: {archive}" if archive else ""))
    return 1 if any(e["status"] == "error" for e in entries) else 0


def _rate(value) -> float | None:
    if not value:
        return None
    text = str(value)
    if "/" in text:
        num, den = text.split("/", 1)
        try:
            return float(num) / float(den) if float(den) else None
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _cmd_verify(args) -> int:
    ffmpeg = enc.find_ffmpeg(args.ffmpeg)
    if not ffmpeg:
        print("error: no ffmpeg found (install ffmpeg, set $FFMPEG_BIN, "
              "or pip install imageio-ffmpeg)", file=sys.stderr)
        return 2
    try:
        src = enc.probe_output(ffmpeg, args.input)
        dst = enc.probe_output(ffmpeg, args.output)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    checks: list[dict] = []

    def add(name, expected, actual, ok):
        checks.append({"check": name, "expected": expected,
                       "actual": actual, "ok": bool(ok)})

    if args.scale:
        for dim in ("width", "height"):
            expected = src.get(dim) * args.scale if src.get(dim) else None
            add(f"{dim}-scaled", expected, dst.get(dim),
                expected is not None and dst.get(dim) == expected)
    if args.fps_factor:
        src_fps, dst_fps = _rate(src.get("r_frame_rate")), \
            _rate(dst.get("r_frame_rate"))
        expected = src_fps * args.fps_factor if src_fps else None
        add("fps-interpolated", expected, dst_fps,
            expected is not None and dst_fps is not None
            and abs(dst_fps - expected) < 0.05)
    if src.get("duration_seconds") and dst.get("duration_seconds"):
        tolerance = max(0.5, 0.02 * src["duration_seconds"])
        add("duration-preserved", src["duration_seconds"],
            dst["duration_seconds"],
            abs(dst["duration_seconds"] - src["duration_seconds"])
            <= tolerance)
    ok = all(c["ok"] for c in checks) if checks else bool(dst.get("width"))
    payload = {"input": src, "output": dst, "checks": checks, "ok": ok}
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for check in checks:
            mark = "ok " if check["ok"] else "FAIL"
            print(f"[{mark}] {check['check']}: expected "
                  f"{check['expected']}, got {check['actual']}")
        print("verify: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def _cmd_split(args) -> int:
    pattern = str(Path(args.output_dir) / args.pattern)
    try:
        argv = enc.split_command(args.input, pattern, args.duration,
                                 parts=args.parts,
                                 ffmpeg=enc.find_ffmpeg(args.ffmpeg) or "ffmpeg")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    parts = [pattern % i if "%0" in pattern else f"{pattern}.{i}"
             for i in range(args.parts)]
    executed = False
    if args.execute:
        Path(args.output_dir).mkdir(parents=True, exist_ok=True)
        print(args_command(argv), file=sys.stderr)
        rc = _run_argv(argv)
        executed = True
        if rc != 0:
            return rc
    if args.json:
        print(json.dumps({"argv": argv, "command": shlex.join(argv),
                          "parts": parts, "executed": executed}, indent=2))
    else:
        print(shlex.join(argv))
        print(f"# expected parts: {', '.join(parts)}", file=sys.stderr)
    return 0


def _cmd_concat(args) -> int:
    ffmpeg = enc.find_ffmpeg(args.ffmpeg) or "ffmpeg"
    if len(args.part) != 2:
        print("error: concat needs exactly 2 --part segments "
              "(runbook §4.6 two-GPU split)", file=sys.stderr)
        return 2
    out_dir = Path(args.output)
    list_path = Path(args.list_file) if args.list_file else \
        out_dir.parent / "concat.txt"
    list_text = enc.concat_list_text(args.part)
    concat_argv = enc.concat_command(str(list_path), args.output, ffmpeg=ffmpeg)
    remux_argv = enc.remux_command(args.output, args.original, args.final,
                                   ffmpeg=ffmpeg) if args.original else None
    executed = False
    if args.execute:
        list_path.parent.mkdir(parents=True, exist_ok=True)
        list_path.write_text(list_text, encoding="utf-8")
        print(shlex.join(concat_argv), file=sys.stderr)
        rc = _run_argv(concat_argv)
        if rc != 0:
            return rc
        if remux_argv:
            print(shlex.join(remux_argv), file=sys.stderr)
            rc = _run_argv(remux_argv)
            if rc != 0:
                return rc
        executed = True
    payload = {"list_file": str(list_path), "list_text": list_text,
               "concat": {"argv": concat_argv, "command": shlex.join(concat_argv)},
               "executed": executed}
    if remux_argv:
        payload["remux"] = {"argv": remux_argv, "command": shlex.join(remux_argv)}
    if args.json or remux_argv:
        print(json.dumps(payload, indent=2))
    else:
        print(payload["concat"]["command"])
        print(f"# list file {list_path} would contain:\n{list_text}",
              file=sys.stderr)
    return 0


# --------------------------------------------------------------------------
# parser / main
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="video-enhancer",
        description="REAL-Video-Enhancer side template: lint render "
                    "plans and build encoding/upscaling commands "
                    "(runbook-faithful, dry-run by default).")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", help="check a render plan against the runbook")
    p.add_argument("plan", help="path to the render plan JSON")
    p.add_argument("--json", action="store_true", help="emit findings as JSON")
    p.set_defaults(func=_cmd_lint)

    p = sub.add_parser("build", help="print the rve-backend.py command for a plan")
    p.add_argument("plan", help="path to the render plan JSON")
    p.add_argument("-i", "--input", required=True, help="input video path")
    p.add_argument("-o", "--output", required=True, help="output video path")
    p.add_argument("--workdir", default=None,
                   help="workdir (default: $RVE_WORKDIR or /tmp/rve_work)")
    p.add_argument("--python", default=None,
                   help="backend python binary (default: $RVE_PYTHON "
                        "or python3)")
    p.add_argument("--backend-py", default=None,
                   help="override path to rve-backend.py")
    p.add_argument("--models-dir", default=None,
                   help="override models directory")
    p.add_argument("--ffmpeg-path", default=None,
                   help="value for --ffmpeg_path (only emitted when the "
                        "live --help lists the flag)")
    p.add_argument("--help-text-file", default=None,
                   help="file holding captured rve-backend.py --help text")
    p.add_argument("--overwrite", dest="overwrite", action="store_true",
                   default=None, help="force --overwrite emission")
    p.add_argument("--no-overwrite", dest="overwrite", action="store_false",
                   help="never emit --overwrite")
    p.add_argument("--force", action="store_true",
                   help="build even when the plan fails lint")
    p.add_argument("--execute", action="store_true",
                   help="actually run rve-backend.py (needs a local "
                        "upstream checkout: --backend-py / $RVE_BACKEND_PY)")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_build)

    p = sub.add_parser("encode", help="print (or --execute) a plain FFmpeg "
                                      "encode/scale command from presets")
    p.add_argument("-i", "--input", required=True, help="input video path")
    p.add_argument("-o", "--output", required=True, help="output video path")
    p.add_argument("--plan", default=None, help="render plan JSON for presets")
    p.add_argument("--config", default=None,
                   help="config file whose plan block supplies presets")
    p.add_argument("--video-encoder", default=None,
                   choices=list(runbook.VIDEO_ENCODER_PRESETS),
                   help="RVE video preset = codec + speed class "
                        "(264/265 name the codec generation, not quality; "
                        "template quality dials are -crf 18 / -preset "
                        "medium or NVENC p4 — see 'probe' labels) "
                        "(overrides plan)")
    p.add_argument("--audio-encoder", default=None,
                   choices=list(runbook.AUDIO_ENCODER_PRESETS),
                   help="RVE audio preset (overrides plan)")
    p.add_argument("--subtitle-encoder", default=None,
                   choices=list(runbook.SUBTITLE_ENCODER_PRESETS),
                   help="RVE subtitle preset (overrides plan)")
    p.add_argument("--scale", default=None,
                   help="integer upscale factor like 2 or 2x — the "
                        "leading Nx in upscale model names is this "
                        "magnification, not a quality score (default: "
                        "from the plan's upscale model, else none)")
    p.add_argument("--interpolate-factor", type=int, default=None,
                   help="FFmpeg minterpolate frame-rate multiplier "
                        "(2 turns 24fps into 48fps): CPU "
                        "motion-compensated interpolation, NOT RIFE. "
                        "Needs --input-fps or --output-fps, unless the "
                        "-i file exists and can be probed")
    p.add_argument("--input-fps", type=float, default=None,
                   help="input frame rate for --interpolate-factor")
    p.add_argument("--output-fps", type=float, default=None,
                   help="absolute minterpolate target fps (overrides "
                        "the factor × input-fps math)")
    p.add_argument("--quality", default=None,
                   choices=list(runbook.QUALITY_TIERS),
                   help="output quality tier: auto CRF/CQ + preset per "
                        "encoder (high = lowest CRF/CQ slowest, "
                        "balanced = CRF 18 defaults, compact = "
                        "higher CRF/CQ faster) — no bitrate to set; "
                        "overrides plan quality")
    p.add_argument("--nvenc-ok", dest="nvenc_ok", action="store_true",
                   default=None, help="record a passed NVENC preflight")
    p.add_argument("--no-nvenc", dest="nvenc_ok", action="store_false",
                   help="record a FAILED NVENC preflight (forces the "
                        "libx264/libx265 fallback)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--execute", action="store_true",
                   help="actually run the command (default: dry-run)")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_encode)

    p = sub.add_parser("probe", help="report ffmpeg + NVENC preflight")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.set_defaults(func=_cmd_probe)

    p = sub.add_parser("model-probe", help="check-only compatibility "
                                           "probe of a bring-your-own "
                                           "model file (headers only; "
                                           "never executed)")
    p.add_argument("file", help="model file to probe "
                                "(.pth/.pt/.onnx/.safetensors/ncnn)")
    p.add_argument("--pair", default=None,
                   help="sibling ncnn pair file (.bin for a .param, "
                        "or .param for a .bin)")
    p.set_defaults(func=_cmd_model_probe)

    p = sub.add_parser("models", help="list verified models with what "
                                      "each excels at, pros/cons, and "
                                      "direct download URLs")
    p.add_argument("kind", nargs="?", default="all",
                   choices=("upscale", "interpolate", "all"),
                   help="which model family to list (default: all)")
    p.set_defaults(func=_cmd_models)

    p = sub.add_parser("smoke", help="live synthetic encode proof "
                                     "(testsrc clip, scaled re-encode)")
    p.add_argument("-o", "--output-dir", required=True,
                   help="directory for smoke_in/smoke_out files")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--video-encoder", default="libx264",
                   choices=list(runbook.VIDEO_ENCODER_PRESETS),
                   help="RVE video preset to prove (default: %(default)s)")
    p.add_argument("--scale", default="2x",
                   help="upscale factor like 2x (default: %(default)s)")
    p.set_defaults(func=_cmd_smoke)

    p = sub.add_parser("split", help="print the video-only segment split "
                                     "command for the two-GPU path")
    p.add_argument("-i", "--input", required=True, help="input video path")
    p.add_argument("--duration", required=True, type=float,
                   help="input duration in seconds (ffprobe it first)")
    p.add_argument("-o", "--output-dir", required=True,
                   help="directory the parts are written to")
    p.add_argument("--pattern", default="part_%02d.mkv",
                   help="segment output pattern (default: %(default)s)")
    p.add_argument("--parts", type=int, default=2,
                   help="number of segments (default: %(default)s)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--execute", action="store_true",
                   help="actually run the split")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_split)

    p = sub.add_parser("concat", help="print lossless concat (+ remux) "
                                      "commands for two rendered halves")
    p.add_argument("--part", action="append", required=True, metavar="PATH",
                   help="rendered half (repeat exactly twice)")
    p.add_argument("-o", "--output", required=True,
                   help="merged video-only output")
    p.add_argument("--original", default=None,
                   help="original input to remux audio/subtitles from")
    p.add_argument("--final", default=None,
                   help="remuxed final output (with --original; "
                        "default: <output-dir>/output.mkv)")
    p.add_argument("--list-file", default=None,
                   help="concat list path (default: beside the output)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--execute", action="store_true",
                   help="write the list file and run concat/remux")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_concat)

    p = sub.add_parser("image", help="build (or --execute) one still-image "
                                     "upscale: manga page or manhwa strip")
    p.add_argument("-i", "--input", required=True, help="input image path")
    p.add_argument("-o", "--output", required=True, help="output image path")
    p.add_argument("--plan", default=None,
                   help="mode=image render plan (scale/strip defaults)")
    p.add_argument("--scale", default=None,
                   help="integer factor like 2 or 2x (default: plan's "
                        "upscale model, else 2)")
    p.add_argument("--strip-height", type=int, default=None,
                   help="slice tall images into bands of this many rows")
    p.add_argument("--image-quality", type=int, default=None,
                   help="JPEG/WebP quality percent 1-100 (VideoProc-"
                        "style Image Quality slider; PNG ignores it)")
    p.add_argument("--overlap", type=int, default=None,
                   help="shared rows between bands (trimmed at stitch)")
    p.add_argument("--input-height", type=int, default=None,
                   help="input height in px (else probed with ffmpeg)")
    p.add_argument("--tile-dir", default=None,
                   help="directory for slice intermediates")
    p.add_argument("--upscale-command", default=None,
                   help="external upscaler template with {input}/{output} "
                        "(e.g. 'realesrgan-ncnn-vulkan -i {input} "
                        "-o {output} -n anime') and optional {model}")
    p.add_argument("--upscale-model", default=None,
                   choices=list(runbook.UPSCALE_MODELS),
                   help="verified model filename filling a {model} "
                        "placeholder in --upscale-command (specific "
                        "anime/manga/manhwa/live-action model per "
                        "content; default: plan's upscale_model)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--force", action="store_true",
                   help="build even when the plan fails lint")
    p.add_argument("--execute", action="store_true",
                   help="actually run the commands (default: dry-run)")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_image)

    p = sub.add_parser("images", help="batch image upscaling over a folder "
                                      "(skip-if-verified, report.json, "
                                      "optional .cbz archive)")
    p.add_argument("input_dir", help="directory of page/strip images")
    p.add_argument("-o", "--output-dir", required=True,
                   help="directory for upscaled outputs + report.json")
    p.add_argument("--plan", default=None, help="mode=image render plan")
    p.add_argument("--scale", default=None,
                   help="integer factor like 2 or 2x (default: plan, else 2)")
    p.add_argument("--format", default="png",
                   choices=list(img.IMAGE_OUTPUT_FORMATS),
                   help="output image format (default: %(default)s)")
    p.add_argument("--strip-height", type=int, default=None,
                   help="slice tall images into bands of this many rows")
    p.add_argument("--image-quality", type=int, default=None,
                   help="JPEG/WebP quality percent 1-100 (VideoProc-"
                        "style Image Quality slider; PNG ignores it)")
    p.add_argument("--overlap", type=int, default=None,
                   help="shared rows between bands (trimmed at stitch)")
    p.add_argument("--upscale-command", default=None,
                   help="external upscaler template with {input}/{output} "
                        "and optional {model}")
    p.add_argument("--upscale-model", default=None,
                   choices=list(runbook.UPSCALE_MODELS),
                   help="verified model filename filling {model} in "
                        "--upscale-command (default: plan's upscale_model)")
    p.add_argument("--archive", default=None,
                   help="with --execute, also pack outputs into this .cbz")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--force", action="store_true",
                   help="re-upscale outputs that already exist")
    p.add_argument("--execute", action="store_true",
                   help="actually run the commands (default: dry-run)")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_images)

    p = sub.add_parser("verify", help="probe input+output and check the "
                                      "scale/fps/duration contract")
    p.add_argument("-i", "--input", required=True, help="input media path")
    p.add_argument("-o", "--output", required=True, help="output media path")
    p.add_argument("--scale", type=int, default=None,
                   help="expected output/input dimension ratio")
    p.add_argument("--fps-factor", type=int, default=None,
                   help="expected output/input frame-rate ratio "
                        "(interpolation factor)")
    p.add_argument("--ffmpeg", default=None, help="ffmpeg binary path")
    p.add_argument("--json", action="store_true", help="emit JSON")
    p.set_defaults(func=_cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "command", None) == "concat" and args.original \
            and not args.final:
        args.final = str(Path(args.output).parent / "output.mkv")
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
