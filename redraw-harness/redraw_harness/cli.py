"""Batch folder CLI: feed a folder of images + sidecar masks → verified PNGs
+ ``report.json`` (CP-2 / BACKLOG B-1..B-3).

Usage::

    python -m redraw_harness.cli <in_dir> -o <out_dir> [options]

Contract:

* **Sources are never written.** Output always goes to a separate folder;
  pointing ``-o`` at ``in_dir`` is refused.
* **Sidecar masks**: ``<name>.mask.<ext>``, ``<stem>_mask.<ext>``, or
  ``masks/<name>`` (first match wins). Images without a mask are reported
  ``no_mask`` and left alone — nothing is auto-invented.
* **Skip-if-verified (B-2)**: a re-run skips an output when the previous
  ``report.json`` entry is ok+verified and the sha256 of source, mask, and
  output file all still match. Tampered/stale outputs are redone. ``--force``
  redoes everything.
* **One mode per run (B-3)**: ``--mode bar|mosaic|blur`` (or ``manual`` for
  sidecar-driven runs) is recorded in the report; mixed damage is never
  silently routed within a run.
* **Config file (B-4)**: ``--config file.json`` supplies defaults;
  precedence is explicit flag > config file > built-in default. Unknown
  keys fail fast with exit code 2.
* **Suggestion review queue (B-6)**: with ``--vision-url`` +
  ``--suggest-masks``, images *without* a sidecar mask get their vision
  suggestions exported under ``<out_dir>/suggestions/`` (mask proposal +
  overlay + JSON) for a human to approve. Nothing in this run reads those
  files back — approval stays a manual re-run.
* **Per-run mask authorization (B-7 / D-10)**: with
  ``--authorize-suggested-masks``, images without a sidecar may use the
  vision suggestion as *this run's* working mask. Sidecar masks always
  win; ``--min-suggestion-confidence`` filters regions; every output
  records ``mask_source: "vision-suggestion"`` plus the knob values in
  ``report.json``. Off by default.
* Failures are isolated per file (continue-on-error); exit code 1 if any
  file failed, 2 for usage/setup errors, 130 on interrupt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from .adapters import ComfyUIInpaint, KoboldCppInpaint
from .config import ConfigError, load_cli_defaults
from .scheduler import Job, SequentialScheduler
from .vision import VisionSuggestion, VisionSuggester

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
REPORT_NAME = "report.json"
REPORT_VERSION = 1

__all__ = ["main"]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _is_sidecar_mask(path: Path) -> bool:
    name = path.name.lower()
    return ".mask." in name or path.stem.lower().endswith("_mask")


def _discover_images(in_dir: Path) -> list[Path]:
    return sorted(
        p for p in in_dir.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
        and not _is_sidecar_mask(p)
    )


def _find_mask(image: Path, out_dir: Path | None = None) -> Path | None:
    """Mask lookup, in order (CP-7): **edited** (review app, under
    ``out_dir/edited_masks/``) → sidecar ``<stem>.mask.<ext>`` →
    ``<stem>_mask.<ext>`` → ``masks/<name>`` → ``masks/<stem>.png``.

    Edited masks win because they carry the latest human intent from the
    review app; a later sidecar edit still wins by being copied over the
    edited file (or deleting it).
    """
    if out_dir is not None:
        edited = out_dir / "edited_masks" / f"{image.stem}.mask.png"
        if edited.is_file():
            return edited
    parent, stem = image.parent, image.stem
    candidates: list[Path] = []
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        candidates.append(parent / f"{stem}.mask{ext}")
        candidates.append(parent / f"{stem}_mask{ext}")
    candidates.append(parent / "masks" / image.name)
    candidates.append(parent / "masks" / f"{stem}.png")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _mask_source_of(mask_file: Path, out_dir: Path) -> str:
    """``edited`` when the mask lives under the output folder's
    ``edited_masks/``, else ``sidecar``."""
    return "edited" if mask_file.is_relative_to(out_dir) else "sidecar"


def _mask_path_str(mask_file: Path, in_dir: Path, out_dir: Path) -> str:
    """Report string for a mask path: sidecars are relative to ``in_dir``,
    D-10 authorized suggestions (written under ``out_dir``) relative to
    ``out_dir`` — the entry's ``mask_source`` says which base applies."""
    for base in (in_dir, out_dir):
        try:
            return mask_file.relative_to(base).as_posix()
        except ValueError:
            continue
    return mask_file.name


def _suggestion_dict(suggestion) -> dict:
    """Serialize a VisionSuggestion for report.json / suggestion JSON."""
    return {
        "regions": [
            {"x": r.x, "y": r.y, "w": r.w, "h": r.h,
             "kind": r.kind, "confidence": r.confidence}
            for r in suggestion.regions
        ],
        "prompt": suggestion.prompt,
        "notes": suggestion.notes,
    }


def _proposal_mask(size: tuple[int, int], regions) -> Image.Image:
    """Draw suggested regions as an ``L`` mask — a *proposal* for review.

    Deliberately not ``VisionSuggestion.to_mask``: that helper is reserved
    for the post-approval path (vision.py contract). These artifacts are
    shown to a human *before* approval, so they must not go through the
    approval API. Regions are clipped to ``size``.
    """
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    width, height = size
    for region in regions:
        x0 = max(0, min(region.x, width))
        y0 = max(0, min(region.y, height))
        x1 = max(0, min(region.x + region.w, width))
        y1 = max(0, min(region.y + region.h, height))
        if x1 > x0 and y1 > y0:
            draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
    return mask


def _export_suggestions(image: Path, out_dir: Path, suggestion) -> list[str]:
    """Write review artifacts for an unmasked image (B-6).

    The exported mask PNG is a *proposal*: a human reviews it (overlay +
    JSON alongside) and approves it by placing it next to the source as a
    sidecar, then re-runs. Nothing in this run reads these files back.
    Returns paths relative to ``out_dir``.
    """
    dest = out_dir / "suggestions"
    dest.mkdir(parents=True, exist_ok=True)
    with Image.open(image) as im:
        im.load()
        size = im.size
        overlay = im.convert("RGB")
    mask = _proposal_mask(size, suggestion.regions)
    mask_path = dest / f"{image.stem}.suggestion.mask.png"
    mask.save(mask_path, format="PNG")
    draw = ImageDraw.Draw(overlay)
    width = max(2, size[0] // 400)
    for region in suggestion.regions:
        x0, y0, x1, y1 = region.bbox
        draw.rectangle([x0, y0, x1 - 1, y1 - 1],
                       outline=(255, 0, 0), width=width)
    overlay_path = dest / f"{image.stem}.suggestion.png"
    overlay.save(overlay_path, format="PNG")
    json_path = dest / f"{image.stem}.suggestion.json"
    json_path.write_text(
        json.dumps(
            {"source": image.name, "applied": False,
             "note": "proposal only — approve by copying the mask next to "
                     "the source as a sidecar, then re-run",
             **_suggestion_dict(suggestion)},
            indent=2, ensure_ascii=False,
        ) + "\n",
        encoding="utf-8",
    )
    return [
        p.relative_to(out_dir).as_posix()
        for p in (mask_path, overlay_path, json_path)
    ]


def _load_previous(report_path: Path) -> dict[str, dict]:
    if not report_path.is_file():
        return {}
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = data.get("results") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return {}
    return {
        e["source"]: e for e in entries
        if isinstance(e, dict) and isinstance(e.get("source"), str)
    }


def _can_skip(
    previous: dict | None,
    source: Path,
    mask_file: Path,
    output: Path,
    *,
    force: bool,
) -> bool:
    if force or previous is None:
        return False
    if not previous.get("ok") or not previous.get("verified"):
        return False
    if not output.is_file():
        return False
    try:
        if previous.get("input_hash") != _sha256(source):
            return False
        if previous.get("mask_hash") != _sha256(mask_file):
            return False
        if previous.get("output_hash") != _sha256(output):
            return False
    except OSError:
        return False
    return True


# --------------------------------------------------------------------------
# argument parsing / setup
# --------------------------------------------------------------------------

def build_parser(*, add_help: bool = True) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m redraw_harness.cli",
        description=(
            "Repair images in a folder from sidecar masks; write verified "
            "PNGs plus report.json to a separate output folder. Sources are "
            "never modified."
        ),
        add_help=add_help,
    )
    parser.add_argument("in_dir", type=Path, help="folder of source images")
    parser.add_argument(
        "-o", "--out-dir", type=Path, required=True,
        help="output folder (must differ from in_dir)",
    )
    parser.add_argument(
        "--endpoint", choices=("kobold", "comfy"), default="kobold",
        help="inpaint backend (default: kobold = A1111-compatible img2img)",
    )
    parser.add_argument(
        "--url", default="http://127.0.0.1:5001",
        help="endpoint base URL (default: %(default)s)",
    )
    parser.add_argument("--workflow", type=Path,
                        help="ComfyUI API-format workflow JSON (comfy)")
    parser.add_argument("--image-node", help="LoadImage node id (comfy)")
    parser.add_argument("--output-node", help="SaveImage node id (comfy)")
    parser.add_argument("--prompt-node", help="text prompt node id (comfy)")
    parser.add_argument("--prompt",
                        help="prompt text (comfy: injected into prompt-node; "
                             "kobold: top-level img2img prompt, adapter "
                             "default when omitted)")
    parser.add_argument(
        "--mode", choices=("bar", "mosaic", "blur", "manual"),
        default="manual",
        help="one damage mode for the whole run; recorded in report.json "
             "(default: %(default)s = sidecar-driven, no auto-routing)",
    )
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="per-attempt seconds (default: %(default)s)")
    parser.add_argument("--retries", type=int, default=1,
                        help="retries for transient failures (default: %(default)s)")
    parser.add_argument("--context-px", type=int, default=64,
                        help="read-only context around the mask (default: %(default)s)")
    parser.add_argument("--margin-px", type=int, default=0,
                        help="explicitly allowed margin around the mask (default: %(default)s)")
    parser.add_argument("--feather-px", type=float, default=0.0,
                        help="edge feather, inside the approved mask only (default: %(default)s)")
    parser.add_argument("--force", action="store_true",
                        help="reprocess even when a verified output would be skipped")
    vision = parser.add_argument_group(
        "vision (optional, suggestions only — never applied automatically)")
    vision.add_argument("--vision-url",
                        help="OpenAI-compatible vision endpoint base URL; when "
                             "set, each processed image gets a recorded "
                             "suggestion (never used as a mask)")
    vision.add_argument("--vision-model", default="vision",
                        help="vision model name (default: %(default)s)")
    vision.add_argument("--vision-timeout", type=float, default=30.0,
                        help="vision request seconds (default: %(default)s)")
    vision.add_argument("--suggest-masks", action="store_true",
                        help="images WITHOUT a sidecar mask: export vision "
                             "suggestions to <out_dir>/suggestions/ as "
                             "review artifacts (mask proposal + overlay + "
                             "JSON); never applied in this run")
    vision.add_argument("--authorize-suggested-masks", action="store_true",
                        help="EXPLICIT per-run authorization (D-10): images "
                             "without a sidecar use the vision suggestion as "
                             "the working mask; sidecar always wins; recorded "
                             "per output in report.json; off by default")
    vision.add_argument("--min-suggestion-confidence", type=float, default=0.0,
                        help="when authorizing, drop suggested regions below "
                             "this confidence (default: %(default)s = keep "
                             "all)")
    parser.add_argument(
        "--config", type=Path, default=None,
        help="JSON config file (see config.example.json); explicit flags "
             "override it, unknown keys exit 2",
    )
    return parser


def _build_endpoint(args, parser: argparse.ArgumentParser):
    if args.endpoint == "comfy":
        if args.workflow is None or args.image_node is None:
            parser.error("--endpoint comfy requires --workflow and --image-node")
        try:
            workflow = json.loads(Path(args.workflow).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            parser.error(f"cannot read workflow {args.workflow}: {exc}")
        return ComfyUIInpaint(
            args.url,
            workflow,
            image_node_id=args.image_node,
            output_node_id=args.output_node,
            prompt_node_id=args.prompt_node,
            prompt=args.prompt,
            timeout_s=args.timeout,
        )
    if args.prompt:  # A1111 img2img accepts a top-level prompt field
        return KoboldCppInpaint(args.url, timeout_s=args.timeout,
                                prompt=args.prompt)
    return KoboldCppInpaint(args.url, timeout_s=args.timeout)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def configured_parser(
    argv: list[str],
    parser: argparse.ArgumentParser | None = None,
) -> tuple[argparse.ArgumentParser, int | None]:
    """Apply the ``--config`` layer (B-4/D-8) to ``parser`` (default:
    :func:`build_parser`) and return it plus an exit code when config
    loading failed (the caller should return that code).

    The config file is applied as argparse defaults BEFORE parsing, so
    any flag the user actually typed still wins (flag > file > default).
    """
    parser = parser if parser is not None else build_parser()
    if any(a in ("-h", "--help") for a in argv):
        return parser, None
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", type=Path, default=None)
    try:
        pre_args, _ = pre.parse_known_args(argv)
    except SystemExit as exc:  # --config without a value
        return parser, int(exc.code or 2)
    if pre_args.config is not None:
        try:
            parser.set_defaults(**load_cli_defaults(pre_args.config))
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return parser, 2
    return parser, None


def argv_from_args(args: argparse.Namespace,
                   parser: argparse.ArgumentParser) -> list[str]:
    """Reconstruct a CLI argv from a parsed namespace (config-applied).

    Used by the review app's "Run all" so the batch runs with exactly the
    settings the app parsed — flags whose value differs from the parser
    default are emitted explicitly (values that came from a config file
    are therefore forwarded too).
    """
    flags_str = ("endpoint", "url", "workflow", "image_node", "output_node",
                 "prompt_node", "prompt", "mode", "vision_url",
                 "vision_model")
    flags_num = ("timeout", "retries", "context_px", "margin_px",
                 "feather_px", "vision_timeout", "min_suggestion_confidence")
    flags_bool = ("force", "suggest_masks", "authorize_suggested_masks")
    argv = [str(args.in_dir), "-o", str(args.out_dir)]
    for name in flags_str:
        value = getattr(args, name, None)
        if value is not None and value != parser.get_default(name):
            argv += [f"--{name.replace('_', '-')}", str(value)]
    for name in flags_num:
        value = getattr(args, name, None)
        if value is not None and value != parser.get_default(name):
            argv += [f"--{name.replace('_', '-')}", str(value)]
    for name in flags_bool:
        if getattr(args, name, False) and not parser.get_default(name):
            argv.append(f"--{name.replace('_', '-')}")
    if getattr(args, "config", None) is not None:
        argv += ["--config", str(args.config)]
    return argv


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser, config_error = configured_parser(argv)
    if config_error is not None:
        return config_error
    args = parser.parse_args(argv)
    try:
        return _run(args, parser)
    except KeyboardInterrupt:
        # scheduler.run converts job-level interrupts into cancelled results,
        # so a report has usually been written by now; this catches the rest.
        print("interrupted", file=sys.stderr)
        return 130


def _run(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    in_dir: Path = args.in_dir
    out_dir: Path = args.out_dir
    if not in_dir.is_dir():
        print(f"error: input folder not found: {in_dir}", file=sys.stderr)
        return 2
    if in_dir.resolve() == out_dir.resolve():
        print(
            "error: refusing to write into the source folder "
            f"(-o must differ from in_dir: {in_dir})",
            file=sys.stderr,
        )
        return 2

    try:
        endpoint = _build_endpoint(args, parser)
    except SystemExit as exc:  # parser.error inside setup
        return int(exc.code or 2)

    out_dir.mkdir(parents=True, exist_ok=True)
    images = _discover_images(in_dir)

    # plan: output names must not collide (page.jpg + page.png → page.png)
    planned: dict[str, Path] = {}
    for image in images:
        out_name = f"{image.stem}.png"
        if out_name in planned:
            print(
                f"error: output name collision: {planned[out_name].name} and "
                f"{image.name} both map to {out_name}",
                file=sys.stderr,
            )
            return 2
        planned[out_name] = image

    previous = _load_previous(out_dir / REPORT_NAME)
    endpoint_name = endpoint.name
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Optional vision layer: advisory only. It is deliberately NOT imported
    # by the pipeline, and every failure is recorded and swallowed here, so
    # an unreachable vision URL cannot block inpaint (CP-4 contract).
    suggester = (
        VisionSuggester(
            args.vision_url,
            model=args.vision_model,
            timeout_s=args.vision_timeout,
        )
        if args.vision_url else None
    )
    vision_info = (
        None if suggester is None
        else {"url": args.vision_url, "model": args.vision_model}
    )

    def _inspect(image_path: Path) -> tuple[dict | None, str | None, object | None]:
        """Record a suggestion (or its failure) — never a mask.

        Returns ``(serialized, error, suggestion_object)``; the object is
        used for the review-queue export and — only with the explicit
        ``--authorize-suggested-masks`` flag (D-10) — as this run's mask.
        """
        if suggester is None:
            return None, None, None
        try:
            with Image.open(image_path) as im:
                im.load()
                suggestion = suggester.suggest(im)
            return _suggestion_dict(suggestion), None, suggestion
        except Exception as exc:  # advisory layer: record, never crash/blocked
            return None, f"{type(exc).__name__}: {exc}", None

    # build jobs + immediate skips/no-mask entries
    results: list[dict] = []
    jobs: list[Job] = []
    pending: dict[str, tuple[dict | None, str | None, object | None]] = {}
    mask_sources: dict[str, str | None] = {}
    for image in images:
        out_name = f"{image.stem}.png"
        mask_file = _find_mask(image, out_dir)
        mask_source = (None if mask_file is None
                       else _mask_source_of(mask_file, out_dir))
        suggestion = vision_error = suggestion_obj = None
        exported = None
        dropped_by_floor = False
        if mask_file is None:
            # Vision runs for unmasked images: advisory record, optional
            # review export, and — only with the explicit flag — D-10
            # authorization to use the suggestion as this run's mask.
            suggestion, vision_error, suggestion_obj = _inspect(image)
            if (args.suggest_masks and suggestion_obj is not None
                    and suggestion_obj.regions):
                exported = _export_suggestions(image, out_dir, suggestion_obj)
            if args.authorize_suggested_masks and suggestion_obj is not None:
                kept = [
                    r for r in suggestion_obj.regions
                    if args.min_suggestion_confidence <= 0
                    or (r.confidence is not None
                        and r.confidence >= args.min_suggestion_confidence)
                ]
                dropped_by_floor = bool(suggestion_obj.regions) and not kept
                if kept:
                    with Image.open(image) as im:
                        im.load()
                        size = im.size
                    approved = VisionSuggestion(  # the blessed post-approval path
                        regions=tuple(kept),
                        prompt=suggestion_obj.prompt,
                        notes=suggestion_obj.notes,
                        raw=suggestion_obj.raw,
                    )
                    mask_file = (out_dir / "suggested_masks"
                                 / f"{image.stem}.mask.png")
                    mask_file.parent.mkdir(parents=True, exist_ok=True)
                    approved.to_mask(size).save(mask_file, format="PNG")
                    mask_source = "vision-suggestion"
        mask_sources[image.name] = mask_source
        base_entry = {
            "source": image.name,
            "mask": None if mask_file is None
            else _mask_path_str(mask_file, in_dir, out_dir),
            "output": out_name,
            "mask_source": mask_source,
        }
        if mask_file is None:
            error = "no sidecar mask found"
            if dropped_by_floor:
                error = ("no sidecar mask found (all suggestions below "
                         "--min-suggestion-confidence)")
            results.append({
                **base_entry, "status": "no_mask", "ok": False,
                "verified": False, "attempts": 0, "elapsed_s": 0.0,
                "input_hash": _sha256(image), "mask_hash": None,
                "output_hash": None, "changed_outside": None,
                "changed_inside": None, "error": error,
                "error_type": "no_mask", "cancelled": False,
                "suggestion": suggestion, "vision_error": vision_error,
                "suggestion_export": exported,
            })
            continue
        output = out_dir / out_name
        if _can_skip(previous.get(image.name), image, mask_file, output,
                     force=args.force):  # skips also skip the vision call
            results.append({
                **base_entry, "status": "skipped", "ok": True,
                "verified": True, "attempts": 0, "elapsed_s": 0.0,
                "input_hash": _sha256(image), "mask_hash": _sha256(mask_file),
                "output_hash": _sha256(output),
                "changed_outside": 0,
                "changed_inside": previous[image.name].get("changed_inside"),
                "error": None, "error_type": None, "cancelled": False,
                "suggestion": suggestion, "vision_error": vision_error,
                "suggestion_export": exported,
            })
            continue
        if mask_source == "vision-suggestion":
            pending[image.name] = (suggestion, vision_error, suggestion_obj)
        else:
            pending[image.name] = _inspect(image)  # advisory; never a mask
        jobs.append(Job(
            label=image.name,
            context_px=args.context_px,
            margin_px=args.margin_px,
            feather_px=args.feather_px,
            source=image,
            output=output,
            mask_file=mask_file,
        ))

    # run the batch (timeout/retry/cancel live in the scheduler)
    scheduler = SequentialScheduler(
        endpoint, timeout_s=args.timeout, retries=args.retries,
    )
    try:
        job_results = scheduler.run(jobs)
    except KeyboardInterrupt:
        scheduler.cancel()
        job_results = []

    by_label = {r.label: r for r in job_results}
    for job in jobs:
        result = by_label.get(job.label)
        mask_rel = _mask_path_str(job.mask_file, in_dir, out_dir)
        suggestion, vision_error, _ = pending.get(
            job.source.name, (None, None, None))
        entry = {
            "source": job.source.name,
            "mask": mask_rel,
            "mask_source": mask_sources.get(job.source.name),
            "output": job.output.name,
            "attempts": 0, "elapsed_s": 0.0,
            "input_hash": _sha256(job.source),
            "mask_hash": _sha256(job.mask_file),
            "output_hash": None,
            "changed_outside": None, "changed_inside": None,
            "error": None, "error_type": None, "cancelled": False,
            "suggestion": suggestion, "vision_error": vision_error,
            "suggestion_export": None,
        }
        if result is None or not result.ok:
            status = "failed"
            entry.update({
                "status": status, "ok": False, "verified": False,
                "attempts": result.attempts if result else 0,
                "elapsed_s": round(result.elapsed_s, 3) if result else 0.0,
                "error": (result.error if result else "not run"),
                "error_type": (result.error_type if result else "interrupted"),
                "cancelled": bool(result.cancelled) if result else True,
            })
            results.append(entry)
            continue
        verification = result.report.verification
        entry.update({
            "status": "ok", "ok": True, "verified": bool(verification.ok),
            "attempts": result.attempts,
            "elapsed_s": round(result.elapsed_s, 3),
            "output_hash": _sha256(job.output),
            "changed_outside": verification.changed_outside,
            "changed_inside": verification.changed_inside,
        })
        results.append(entry)

    counts = {"ok": 0, "skipped": 0, "failed": 0, "no_mask": 0}
    for entry in results:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1

    report = {
        "version": REPORT_VERSION,
        "mode": args.mode,
        "endpoint": endpoint_name,
        "url": args.url,
        "config": None if args.config is None else str(args.config),
        "vision": vision_info,
        "in_dir": str(in_dir),
        "out_dir": str(out_dir),
        "started": started_at,
        "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "knobs": {
            "context_px": args.context_px,
            "margin_px": args.margin_px,
            "feather_px": args.feather_px,
            "timeout_s": args.timeout,
            "retries": args.retries,
            "force": bool(args.force),
            "authorize_suggested_masks": bool(args.authorize_suggested_masks),
            "min_suggestion_confidence": args.min_suggestion_confidence,
        },
        "counts": counts,
        "results": results,
    }
    report_path = out_dir / REPORT_NAME
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # per-file summary
    for entry in results:
        line = f"{entry['status']:8} {entry['source']}"
        if entry["status"] == "ok":
            line += f" -> {entry['output']} ({entry['elapsed_s']}s, attempts {entry['attempts']})"
            if entry.get("mask_source") == "vision-suggestion":
                line += " [mask: vision-suggestion, D-10 authorized]"
        elif entry["status"] == "failed":
            line += f": {entry['error_type']}: {entry['error']}"
            if entry.get("mask_source") == "vision-suggestion":
                line += " [mask: vision-suggestion, D-10 authorized]"
        elif entry["status"] == "no_mask":
            line += f": {entry['error']}"
            if entry.get("suggestion_export"):
                line += (f" ({len(entry['suggestion_export'])} suggestion "
                         f"file(s) in suggestions/)")
        elif entry["status"] == "skipped":
            line += ": verified output unchanged"
        print(line)
    print(
        f"summary: {counts['ok']} ok, {counts['skipped']} skipped, "
        f"{counts['failed']} failed, {counts['no_mask']} no-mask "
        f"(report: {report_path})"
    )
    return 1 if counts["failed"] else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
