"""Review/remask session (CP-7): the headless core behind the review app.

One :class:`ReviewSession` owns everything the UI can do — page pairing,
compare-one-by-one navigation, ok/wrong flags, the working mask per page
(edited > sidecar > suggested > blank), vision auto-mask, single-page
re-runs, and "Run all" through the existing batch CLI. The HTTP layer in
:mod:`redraw_harness.app` is a thin shell over this module, so all of it
is unit-testable without a display (house pattern: magnet-excavator).

Preservation contract applies unchanged: sources are never written, every
run verifies outside-mask pixels before the output file exists, and the
mask actually used is persisted (``edited_masks/``) so later CLI runs
reproduce the same result.
"""

from __future__ import annotations

import contextlib
import io
import json
import threading
import time
from copy import copy
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from . import cli, mask
from .errors import EndpointError
from .masktools import MaskHistory, blank, mask_bbox, polygon, stroke
from .pipeline import PreservationError, PipelineError, repair_file
from .vision import VisionSuggester

__all__ = ["ReviewSession", "SessionError", "SessionBusy"]

REVIEW_NAME = "review.json"


class SessionError(Exception):
    """User-facing session error; the HTTP layer maps it to 4xx/422."""

    def __init__(self, message: str, http: int = 400) -> None:
        super().__init__(message)
        self.http = http


class SessionBusy(SessionError):
    """A batch run is already in progress."""

    def __init__(self) -> None:
        super().__init__("a run is already in progress", http=409)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _b64_png(image: Image.Image) -> str:
    import base64

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class ReviewSession:
    """State for one in_dir/out_dir pair; thread-safe for the app server."""

    def __init__(self, args, parser) -> None:
        self.args = args
        self.parser = parser
        self.in_dir = Path(args.in_dir)
        self.out_dir = Path(args.out_dir)
        self.images = cli._discover_images(self.in_dir)
        self.current = 0
        self.report: dict = self._load_report()
        self.flags: dict = self._load_flags()
        # per-page working mask: name -> {"image", "source", "path"}
        self._masks: dict[str, dict] = {}
        self._history: dict[str, MaskHistory] = {}
        self._dirty: set[str] = set()
        self._suggester = (
            VisionSuggester(args.vision_url, model=args.vision_model,
                            timeout_s=args.vision_timeout)
            if getattr(args, "vision_url", None) else None
        )
        self._lock = threading.Lock()          # guards run state
        self._run_thread: threading.Thread | None = None
        self._run_status: dict = {
            "running": False, "exit_code": None, "tail": [],
            "started": None, "finished": None,
        }

    # ---------------------------------------------------------------- pages

    def _entry(self, source_name: str) -> dict | None:
        for e in self.report.get("results", []):
            if e.get("source") == source_name:
                return e
        return None

    def _image(self, i: int) -> Path:
        if not 0 <= i < len(self.images):
            raise SessionError(f"page index {i} out of range", http=404)
        return self.images[i]

    def _mask_files(self, image: Path) -> tuple[Path | None, str | None]:
        """Cheap on-disk mask source (no image loading): edited → sidecar
        → suggested. Returns (path, source)."""
        edited = self.out_dir / "edited_masks" / f"{image.stem}.mask.png"
        if edited.is_file():
            return edited, "edited"
        sidecar = cli._find_mask(image)  # out_dir=None → sidecar only
        if sidecar is not None:
            return sidecar, "sidecar"
        suggested = self.out_dir / "suggested_masks" / f"{image.stem}.mask.png"
        if suggested.is_file():
            return suggested, "suggested"
        return None, None

    def page_state(self, i: int) -> dict:
        image = self._image(i)
        entry = self._entry(image.name)
        mask_path, mask_source = self._mask_files(image)
        result = self.out_dir / f"{image.stem}.png"
        flag = self.flags.get(image.name, {}).get("flag")
        return {
            "i": i,
            "source": image.name,
            "output": result.name,
            "status": entry.get("status") if entry else "pending",
            "verified": bool(entry.get("verified")) if entry else False,
            "flag": flag,
            "has_result": result.is_file(),
            "mask_source": mask_source,
            "has_mask": mask_path is not None,
            "dirty": image.name in self._dirty,
        }

    def state(self) -> dict:
        pages = [self.page_state(i) for i in range(len(self.images))]
        counts: dict[str, int] = {}
        for p in pages:
            counts[p["status"]] = counts.get(p["status"], 0) + 1
        flags = {"ok": 0, "wrong": 0}
        for p in pages:
            if p["flag"] in flags:
                flags[p["flag"]] += 1
        return {
            "result": "RedrawReview",
            "in_dir": str(self.in_dir),
            "out_dir": str(self.out_dir),
            "current": self.current,
            "pages": pages,
            "counts": counts,
            "flags": flags,
            "vision": self._suggester is not None,
            "endpoint": self.args.endpoint,
            "url": self.args.url,
            "prompt": self.args.prompt or "",
            "run": dict(self._run_status),
        }

    def select(self, i: int) -> dict:
        self._image(i)  # range check
        self.current = i
        return self.page_state(i)

    def page_detail(self, i: int) -> dict:
        image = self._image(i)
        entry = self._entry(image.name)
        with Image.open(image) as im:
            size = list(im.size)
        return {
            "i": i,
            "source": image.name,
            "size": size,
            "status": entry.get("status") if entry else "pending",
            "mask_source": (self._masks.get(image.name, {}).get("source")
                            or self._mask_files(image)[1]),
            "dirty": image.name in self._dirty,
            "suggestion": (entry or {}).get("suggestion"),
        }

    # ---------------------------------------------------------------- images

    def source_bytes(self, i: int) -> tuple[bytes, str]:
        image = self._image(i)
        types = {".png": "image/png", ".jpg": "image/jpeg",
                 ".jpeg": "image/jpeg", ".webp": "image/webp",
                 ".bmp": "image/bmp"}
        return image.read_bytes(), types.get(image.suffix.lower(),
                                             "application/octet-stream")

    def result_bytes(self, i: int) -> bytes:
        image = self._image(i)
        result = self.out_dir / f"{image.stem}.png"
        if not result.is_file():
            raise SessionError(f"no result yet for {image.name}", http=404)
        return result.read_bytes()

    # ---------------------------------------------------------------- masks

    def _working_mask(self, i: int) -> dict:
        """Load (once) the page's working mask; blank when none exists."""
        image = self._image(i)
        cached = self._masks.get(image.name)
        if cached is not None:
            return cached
        path, source = self._mask_files(image)
        if path is None:
            with Image.open(image) as im:
                size = im.size
            record = {"image": blank(size), "source": None, "path": None}
        else:
            record = {"image": mask.load(path), "source": source, "path": path}
        self._masks[image.name] = record
        self._history.setdefault(image.name, MaskHistory())
        return record

    def mask_png(self, i: int) -> bytes:
        record = self._working_mask(i)
        buf = io.BytesIO()
        record["image"].save(buf, format="PNG")
        return buf.getvalue()

    def _op_result(self, record: dict) -> dict:
        return {
            "mask": _b64_png(record["image"]),
            "bbox": mask_bbox(record["image"]),
            "dirty": True,
        }

    def mask_op(self, i: int, tool: str, points, radius: float) -> dict:
        record = self._working_mask(i)
        try:
            pts = [(float(x), float(y)) for x, y in points]
        except (TypeError, ValueError):
            raise SessionError("points must be [[x, y], …]") from None
        if not pts:
            raise SessionError("no points in stroke")
        if not 1 <= float(radius) <= 500:
            raise SessionError("radius must be between 1 and 500")
        history = self._history[self.images[i].name]
        history.remember(record["image"])
        try:
            if tool == "brush":
                stroke(record["image"], pts, radius, 255)
            elif tool == "eraser":
                stroke(record["image"], pts, radius, 0)
            elif tool == "lasso":
                polygon(record["image"], pts, 255)
            elif tool == "lasso_eraser":
                polygon(record["image"], pts, 0)
            else:
                raise SessionError(f"unknown tool {tool!r}")
        except ValueError as exc:  # lasso with <3 points
            raise SessionError(str(exc)) from None
        self._dirty.add(self.images[i].name)
        return self._op_result(record)

    def mask_undo(self, i: int) -> dict:
        image = self._image(i)
        record = self._working_mask(i)
        previous = self._history[image.name].undo()
        if previous is None:
            return {"mask": _b64_png(record["image"]),
                    "bbox": mask_bbox(record["image"]),
                    "dirty": image.name in self._dirty, "undone": False}
        record["image"] = previous
        return {"mask": _b64_png(previous), "bbox": mask_bbox(previous),
                "dirty": True, "undone": True}

    def mask_reset(self, i: int) -> dict:
        image = self._image(i)
        self._masks.pop(image.name, None)
        self._history.pop(image.name, None)
        self._dirty.discard(image.name)
        record = self._working_mask(i)
        return {"mask": _b64_png(record["image"]),
                "bbox": mask_bbox(record["image"]),
                "dirty": False, "source": record["source"]}

    def save_mask(self, i: int) -> dict:
        image = self._image(i)
        record = self._working_mask(i)
        dest = self.out_dir / "edited_masks" / f"{image.stem}.mask.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        record["image"].save(dest, format="PNG")
        record["source"] = "edited"
        record["path"] = dest
        self._dirty.discard(image.name)
        return {"path": dest.relative_to(self.out_dir).as_posix(),
                "mask_source": "edited",
                "bbox": mask_bbox(record["image"])}

    def automask(self, i: int) -> dict:
        """Vision suggestion → working mask. The user pressed the button
        and sees the result immediately — that click is the approval
        (D-10 applies per page, exactly like the CLI flag)."""
        image = self._image(i)
        if self._suggester is None:
            raise SessionError("no vision endpoint configured "
                               "(start with --vision-url)", http=422)
        with Image.open(image) as im:
            im.load()
            suggestion = self._suggester.suggest(im)
            new_mask = suggestion.to_mask(im.size)
        record = self._working_mask(i)
        history = self._history[image.name]
        history.remember(record["image"])
        record["image"] = new_mask
        record["source"] = None      # unsaved until save/run
        record["path"] = None
        self._dirty.add(image.name)
        result = self._op_result(record)
        result["suggestion"] = {
            "regions": [{"x": r.x, "y": r.y, "w": r.w, "h": r.h,
                         "kind": r.kind, "confidence": r.confidence}
                        for r in suggestion.regions],
            "prompt": suggestion.prompt,
            "notes": suggestion.notes,
        }
        return result

    # ---------------------------------------------------------------- flags

    def set_flag(self, i: int, flag: str | None) -> dict:
        image = self._image(i)
        if flag not in (None, "ok", "wrong"):
            raise SessionError("flag must be ok, wrong, or null")
        if flag is None:
            self.flags.pop(image.name, None)
        else:
            self.flags[image.name] = {"flag": flag, "updated": _now()}
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / REVIEW_NAME).write_text(
            json.dumps(self.flags, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return self.page_state(i)

    # ---------------------------------------------------------------- runs

    def _endpoint(self, prompt: str | None):
        ns = copy(self.args)
        if prompt is not None:
            ns.prompt = prompt
        try:
            return cli._build_endpoint(ns, self.parser)
        except SystemExit as exc:  # parser.error from comfy validation
            raise SessionError(f"endpoint setup failed (exit {exc.code})",
                               http=422) from None

    def run_page(self, i: int, prompt: str | None = None) -> dict:
        """Repair one page with the current working mask, persist the mask
        if edited, verify, and upsert the report entry."""
        if not self._lock.acquire(blocking=False):
            raise SessionBusy()
        try:
            image = self._image(i)
            record = self._working_mask(i)
            if mask_bbox(record["image"]) is None:
                raise SessionError(
                    "mask is empty — draw one (brush/lasso) or auto-mask "
                    "first", http=422)
            if image.name in self._dirty or record["path"] is None:
                saved = self.save_mask(i)   # the mask used must be on disk
                mask_path = self.out_dir / saved["path"]
                mask_source = "edited"
            else:
                mask_path = record["path"]
                mask_source = record["source"]
            output = self.out_dir / f"{image.stem}.png"
            self.out_dir.mkdir(parents=True, exist_ok=True)
            endpoint = self._endpoint(prompt)
            started = time.monotonic()
            try:
                rep = repair_file(
                    image, output, record["image"], endpoint,
                    context_px=self.args.context_px,
                    margin_px=self.args.margin_px,
                    feather_px=self.args.feather_px,
                )
            except (EndpointError, PreservationError, PipelineError,
                    mask.MaskError, OSError) as exc:
                entry = self._entry_base(image, output, mask_path,
                                         mask_source)
                entry.update({
                    "status": "failed", "ok": False, "verified": False,
                    "attempts": 1,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                    "cancelled": False,
                })
                self._upsert(entry)
                return entry
            entry = self._entry_base(image, output, mask_path, mask_source)
            entry.update({
                "status": "ok", "ok": True,
                "verified": bool(rep.verification.ok),
                "attempts": 1,
                "elapsed_s": round(time.monotonic() - started, 3),
                "output_hash": cli._sha256(output),
                "changed_outside": rep.verification.changed_outside,
                "changed_inside": rep.verification.changed_inside,
            })
            self._upsert(entry)
            return entry
        finally:
            self._lock.release()

    def _entry_base(self, image: Path, output: Path, mask_path: Path,
                    mask_source: str) -> dict:
        return {
            "source": image.name,
            "mask": cli._mask_path_str(mask_path, self.in_dir, self.out_dir),
            "mask_source": mask_source,
            "output": output.name,
            "attempts": 0, "elapsed_s": 0.0,
            "input_hash": cli._sha256(image),
            "mask_hash": cli._sha256(mask_path),
            "output_hash": None,
            "changed_outside": None, "changed_inside": None,
            "error": None, "error_type": None, "cancelled": False,
            "suggestion": None, "vision_error": None,
            "suggestion_export": None,
        }

    def start_run_all(self) -> dict:
        """Run the full batch CLI in a background thread with the app's
        parsed settings (argv reconstructed via cli.argv_from_args)."""
        if not self._lock.acquire(blocking=False):
            raise SessionBusy()
        argv = cli.argv_from_args(self.args, self.parser)
        self._run_status = {
            "running": True, "exit_code": None, "tail": [],
            "started": _now(), "finished": None, "argv": argv,
        }

        def worker() -> None:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), \
                        contextlib.redirect_stderr(buf):
                    code = cli.main(list(argv))
            except SystemExit as exc:  # argparse inside cli
                code = int(exc.code or 2)
            except Exception as exc:  # never lose the thread silently
                print(f"run-all crashed: {type(exc).__name__}: {exc}",
                      file=io.StringIO())
                code = 1
            finally:
                self._lock.release()
            tail = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
            self._run_status.update({
                "running": False, "exit_code": code,
                "tail": tail[-40:], "finished": _now(),
            })
            # refresh the report view (run-all rewrote report.json)
            self.report = self._load_report()

        self._run_thread = threading.Thread(target=worker, daemon=True)
        self._run_thread.start()
        return dict(self._run_status)

    def run_status(self) -> dict:
        return dict(self._run_status)

    # ---------------------------------------------------------------- report

    def _load_report(self) -> dict:
        path = self.out_dir / cli.REPORT_NAME
        if not path.is_file():
            return {"version": cli.REPORT_VERSION, "results": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": cli.REPORT_VERSION, "results": []}
        if not isinstance(data, dict) or not isinstance(data.get("results"),
                                                         list):
            return {"version": cli.REPORT_VERSION, "results": []}
        return data

    def _load_flags(self) -> dict:
        path = self.out_dir / REVIEW_NAME
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _upsert(self, entry: dict) -> None:
        """Replace/append one report entry and rewrite report.json with
        recomputed counts (same schema the batch CLI writes)."""
        report = self._load_report()
        results = report.get("results", [])
        for idx, e in enumerate(results):
            if e.get("source") == entry["source"]:
                results[idx] = entry
                break
        else:
            results.append(entry)
        report["results"] = results
        # same fixed count keys the batch CLI always writes
        counts = {"ok": 0, "skipped": 0, "failed": 0, "no_mask": 0}
        for e in results:
            status = e.get("status", "failed")
            counts[status] = counts.get(status, 0) + 1
        report["counts"] = counts
        # fill skeleton fields when the app created the report itself
        report.setdefault("version", cli.REPORT_VERSION)
        report.setdefault("mode", self.args.mode)
        report.setdefault("endpoint", self.args.endpoint)
        report.setdefault("url", self.args.url)
        report.setdefault("config",
                          None if self.args.config is None
                          else str(self.args.config))
        report.setdefault("in_dir", str(self.in_dir))
        report.setdefault("out_dir", str(self.out_dir))
        report.setdefault("started", _now())
        report["finished"] = _now()
        report.setdefault("knobs", {
            "context_px": self.args.context_px,
            "margin_px": self.args.margin_px,
            "feather_px": self.args.feather_px,
            "timeout_s": self.args.timeout,
            "retries": self.args.retries,
            "force": bool(self.args.force),
            "authorize_suggested_masks":
                bool(self.args.authorize_suggested_masks),
            "min_suggestion_confidence":
                self.args.min_suggestion_confidence,
        })
        self.out_dir.mkdir(parents=True, exist_ok=True)
        (self.out_dir / cli.REPORT_NAME).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self.report = report
