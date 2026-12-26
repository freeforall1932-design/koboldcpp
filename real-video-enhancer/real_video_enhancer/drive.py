"""Drive-thru job engine: upload a video/image, process it, download it.

This is the frontend↔backend half the plan was missing. The flow is
deliberately manga-translator-shaped (drop a file in the browser, get
the output back):

    POST /api/jobs (multipart: file + enum fields)
      → 201 {id, state: "queued"}
    GET  /api/jobs?id=…        → {state, progress, log tail, output_name}
    GET  /api/jobs/file?id=…&name=…  → the processed file
    DELETE /api/jobs?id=…      → cancel (if running) + delete files

What actually processes a job, in order of honesty about capability:

* **Video, no interpolation model** — the plain FFmpeg template
  (``encode.plan_to_ffmpeg_command``): preset→encoder mapping, lanczos
  scale, NVENC kept only when the slot-host preflight passes.
* **Video, ``interpolate_mode=ffmpeg``** — FFmpeg's own
  ``minterpolate`` filter (CPU motion-compensated interpolation to
  ``input_fps × interpolate_factor``, or an explicit
  ``interpolate_fps``). Works on any host whose ffmpeg has the filter;
  always labelled NOT-RIFE (slower, artifact-prone) in job warnings.
* **Video, ``interpolate_mode=rve`` / a named interpolation model** —
  only when the *operator* configured an RVE backend at slot startup
  (``--backend-py`` / ``$RVE_BACKEND_PY``). Without one, job creation
  is refused with a 400 explaining why — the slot never pretends
  FFmpeg can RIFE, and never silently swaps minterpolate in for a
  named RIFE model (asking for both is a 400 too).
* **Images (manga/manhwa)** — lanczos template, or the operator's
  configured ``upscale_command`` template if one was supplied at
  startup (``image_upscale.build_image_upscale``).

Uploads may also carry ``content_type``
(auto|anime|live-action|manga|manhwa — drives the model
recommendations in ``runbook.MODEL_RECOMMENDATIONS``), a named
``upscale_model`` (honoured only where it can actually run: RVE
backend for video, or an operator ``{model}`` template for images —
refused plainly otherwise), and a ``quality`` tier
(high|balanced|compact) that auto-selects CRF/CQ per encoder in the
FFmpeg template. There is deliberately no bitrate field. Each job
carries a pre-flight ``estimate`` (Colab-T4-class crash-risk check)
and a live measured ETA while running.

Security model (this process may be tunnelled): uploaders choose only
*validated enum fields* (presets from the runbook tables, scale 1–4,
container/format from fixed lists). They can never supply a command
string — the upscaler template and backend paths are operator config,
read at startup. Filenames are reduced to basenames and stored under
a per-job directory; downloads are served only by the exact recorded
output name. Uploads are capped (default 512 MB, ``--max-upload-mb``)
and spooled to disk, never held whole in memory. One job runs at a
time (single worker queue): encodes are heavy, and pretending
otherwise buys corrupt outputs, not throughput.

Progress: ffmpeg writes ``time=`` markers to stderr; the worker turns
them (against the probed input duration) into a 0..1 fraction, falling
back to per-command fractions for multi-command image jobs.
"""

from __future__ import annotations

import mmap
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue

from . import encode as enc
from . import estimate as est_mod
from . import image_upscale as img
from . import runbook

__all__ = [
    "DriveThru",
    "Job",
    "UploadTooLarge",
    "MultipartError",
    "parse_multipart",
    "VIDEO_EXTENSIONS",
    "DEFAULT_MAX_UPLOAD_BYTES",
]

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v")
DEFAULT_MAX_UPLOAD_BYTES = 512 * 1024 * 1024


def _free_gb(path) -> float | None:
    """Free space (GB) at *path*, or None when it cannot be measured."""
    try:
        return round(shutil.disk_usage(path).free / 1e9, 1)
    except OSError:
        return None

_TIME_RE = re.compile(r"time=(\d+):(\d+):([0-9.]+)")


class UploadTooLarge(Exception):
    """The multipart body exceeded the configured upload cap."""


class MultipartError(ValueError):
    """Malformed multipart upload."""


class _Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# streaming multipart parser (spools to disk; never holds the file in RAM)
# --------------------------------------------------------------------------

def parse_multipart(rfile, length: int, boundary: bytes, dest_path,
                    max_bytes: int):
    """Parse one multipart/form-data body from *rfile*.

    Streams *length* bytes to a temporary spool (raising
    :class:`UploadTooLarge` past *max_bytes*), then walks the spool by
    boundary offsets: small text fields are decoded, the file part is
    copied in chunks to *dest_path*. Returns ``(fields, filename)``
    with *filename* the sanitized basename from the upload (or None).
    """
    if length <= 0:
        raise MultipartError("empty request body")
    if length > max_bytes:
        raise UploadTooLarge(
            f"upload is {length} bytes, above the {max_bytes} byte cap")
    spool = tempfile.TemporaryFile(prefix="rve-upload-")
    remaining = length
    try:
        while remaining > 0:
            chunk = rfile.read(min(64 * 1024, remaining))
            if not chunk:
                raise MultipartError("request body truncated")
            spool.write(chunk)
            remaining -= len(chunk)
        spool.flush()
        delim = b"--" + boundary
        data = mmap.mmap(spool.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            marks = [m.start() for m in re.finditer(re.escape(delim), data)]
            if len(marks) < 2:
                raise MultipartError("no multipart boundary found")
            fields: dict[str, str] = {}
            filename: str | None = None
            for idx, start in enumerate(marks[:-1]):
                pos = start + len(delim)
                if data[pos:pos + 2] == b"--":  # closing delimiter
                    break
                if data[pos:pos + 2] == b"\r\n":
                    pos += 2
                header_end = data.find(b"\r\n\r\n", pos)
                if header_end < 0:
                    raise MultipartError("unterminated part headers")
                header = data[pos:header_end].decode(
                    "utf-8", errors="replace")
                body_start = header_end + 4
                next_mark = marks[idx + 1]
                body_end = next_mark - 2 \
                    if data[next_mark - 2:next_mark] == b"\r\n" \
                    else next_mark
                name_m = re.search(r'name="([^"]+)"', header)
                if not name_m:
                    continue
                name = name_m.group(1)
                file_m = re.search(r'filename="([^"]*)"', header)
                if file_m:
                    raw_name = file_m.group(1)
                    filename = Path(raw_name).name or None
                    if filename:
                        spool.seek(body_start)
                        left = body_end - body_start
                        with open(dest_path, "wb") as out:
                            while left > 0:
                                chunk = spool.read(min(64 * 1024, left))
                                if not chunk:
                                    break
                                out.write(chunk)
                                left -= len(chunk)
                else:
                    fields[name] = data[body_start:body_end].decode(
                        "utf-8", errors="replace")
            return fields, filename
        finally:
            data.close()
    finally:
        spool.close()


# --------------------------------------------------------------------------
# job record + engine
# --------------------------------------------------------------------------

@dataclass
class Job:
    id: str
    kind: str  # "video" | "image"
    filename: str
    src_path: str
    fields: dict = field(default_factory=dict)
    state: str = "queued"  # queued|running|done|error
    progress: float = 0.0
    log: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    output_name: str | None = None
    output_path: str | None = None
    probe: dict | None = None
    error: str | None = None
    estimate: dict | None = None
    cancel_requested: bool = False
    _proc: object = field(default=None, repr=False)
    _started_at: float | None = field(default=None, repr=False)

    def public(self) -> dict:
        # Live ETA is measured (elapsed vs progress so far), unlike the
        # pre-flight estimate heuristic — the website-waiting case.
        elapsed = eta = None
        if self._started_at is not None:
            elapsed = int(time.monotonic() - self._started_at)
            if self.state == "running" and 0.01 < self.progress < 1.0:
                eta = int(elapsed * (1.0 - self.progress) / self.progress)
            elif self.state == "done":
                eta = 0
        return {
            "id": self.id, "state": self.state, "kind": self.kind,
            "filename": self.filename, "progress": round(self.progress, 4),
            "elapsed_seconds": elapsed, "eta_seconds": eta,
            "estimate": self.estimate,
            "warnings": self.warnings, "fields": dict(self.fields),
            "output_name": self.output_name,
            "output_size": (Path(self.output_path).stat().st_size
                            if self.output_path
                            and Path(self.output_path).is_file() else None),
            "probe": self.probe, "error": self.error,
            "log_tail": self.log[-10:],
        }

    def add_log(self, line: str) -> None:
        self.log.append(line)
        if len(self.log) > 100:
            del self.log[:len(self.log) - 100]


class DriveThru:
    """Single-worker job queue + upload registry for the slot."""

    def __init__(self, *, jobs_dir=None,
                 max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
                 upscale_command=None, backend_py=None, models_dir=None,
                 ffmpeg=None):
        self.root = Path(jobs_dir) if jobs_dir else \
            Path(tempfile.mkdtemp(prefix="rve-jobs-"))
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_upload_bytes = int(max_upload_bytes)
        self.upscale_command = upscale_command
        self.backend_py = backend_py
        self.models_dir = models_dir
        self._ffmpeg_arg = ffmpeg
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._queue: Queue = Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._nvenc_ok: bool | None = None
        self._nvenc_lock = threading.Lock()
        self._minterpolate_ok: bool | None = None

    # -- lifecycle -----------------------------------------------------
    def start(self):
        self._worker = threading.Thread(
            target=self._worker_loop, name="rve-drive-worker",
            daemon=True)
        self._worker.start()
        return self

    def stop(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=5)
            self._worker = None

    # -- registry --------------------------------------------------------
    def new_upload(self, job_id: str) -> Path:
        """Temp inbox path for an incoming upload part."""
        inbox = self.root / ".inbox"
        inbox.mkdir(exist_ok=True)
        return inbox / f"{job_id}.upload"

    def register(self, job_id: str, fields: dict, filename: str,
                 incoming: Path) -> Job:
        """Validate fields, adopt the uploaded file, enqueue the job."""
        clean_name = Path(filename).name
        if not clean_name:
            raise ValueError("uploaded file has no filename")
        suffix = Path(clean_name).suffix.lower()
        if suffix in img.IMAGE_EXTENSIONS:
            kind = "image"
        elif suffix in VIDEO_EXTENSIONS:
            kind = "video"
        else:
            raise ValueError(
                f"unsupported file type {suffix!r}; give a video "
                f"({', '.join(VIDEO_EXTENSIONS)}) or image "
                f"({', '.join(img.IMAGE_EXTENSIONS)})")
        job = Job(id=job_id, kind=kind, filename=clean_name,
                  src_path="", fields=dict(fields))
        self._validate_fields(job)  # raises ValueError with upload-safe copy
        job_dir = self.root / job_id
        (job_dir / "input").mkdir(parents=True, exist_ok=True)
        dest = job_dir / "input" / clean_name
        shutil.move(str(incoming), str(dest))
        job.src_path = str(dest)
        with self._lock:
            self._jobs[job_id] = job
        self._queue.put(job)
        return job

    def discard_upload(self, incoming) -> None:
        try:
            Path(incoming).unlink(missing_ok=True)
        except OSError:
            pass

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def delete(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if job is None:
            return False
        job.cancel_requested = True
        proc = job._proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        shutil.rmtree(self.root / job_id, ignore_errors=True)
        return True

    def info(self) -> dict:
        ffmpeg = self._ffmpeg()
        return {
            "drive_thru": True,
            "ffmpeg": ffmpeg,
            "ffmpeg_available": bool(ffmpeg),
            "nvenc_ok": self._probe_nvenc(ffmpeg),
            "ffmpeg_minterpolate_available": self._probe_minterpolate(ffmpeg),
            "free_disk_gb": _free_gb(self.root),
            "interpolate_modes": runbook.labeled_values(
                runbook.INTERPOLATE_MODES, runbook.describe_interpolate_mode),
            "stage_orders": runbook.labeled_values(
                runbook.STAGE_ORDERS, runbook.describe_stage_order),
            "content_types": runbook.labeled_values(
                runbook.CONTENT_TYPES, runbook.describe_content_type),
            "model_recommendations": {
                ct: runbook.recommended_models(ct)
                for ct in runbook.CONTENT_TYPES},
            "quality_tiers": runbook.labeled_values(
                runbook.QUALITY_TIERS, runbook.describe_quality),
            "quality_profiles": enc.QUALITY_PROFILES,
            "upscale_models_labeled": runbook.labeled_values(
                runbook.UPSCALE_MODELS, runbook.describe_upscale_model),
            "template_quality": {
                "crf": enc.TEMPLATE_CRF,
                "x26x_preset": enc.TEMPLATE_X26X_PRESET,
                "nvenc_preset": enc.TEMPLATE_NVENC_PRESET,
                "note": "plain-FFmpeg template dials only; the RVE "
                        "preset string carries no CRF (see NUMBERING_GUIDE)",
            },
            "rve_backend": self.backend_py,
            "rve_configured": bool(self.backend_py),
            "upscale_command_configured": bool(self.upscale_command),
            "max_upload_bytes": self.max_upload_bytes,
            "concurrent_jobs": 1,
            "jobs_dir": str(self.root),
        }

    # -- validation ------------------------------------------------------
    def _ffmpeg(self) -> str | None:
        return enc.find_ffmpeg(self._ffmpeg_arg)

    def _probe_nvenc(self, ffmpeg) -> bool:
        if not ffmpeg:
            return False
        with self._nvenc_lock:
            if self._nvenc_ok is None:
                self._nvenc_ok = enc.probe_nvenc(ffmpeg)
            return self._nvenc_ok

    def _probe_minterpolate(self, ffmpeg) -> bool:
        """Whether this ffmpeg actually has the minterpolate filter.

        Listing a binary is not having a feature (the NVENC lesson), so
        ask the binary directly and cache the answer like the NVENC probe.
        """
        if not ffmpeg:
            return False
        with self._nvenc_lock:
            if self._minterpolate_ok is None:
                try:
                    proc = subprocess.run(
                        [str(ffmpeg), "-hide_banner", "-h",
                         "filter=minterpolate"],
                        capture_output=True, text=True, timeout=15)
                    text = (proc.stdout or "") + (proc.stderr or "")
                    self._minterpolate_ok = "minterpolate" in text
                except (OSError, subprocess.TimeoutExpired):
                    self._minterpolate_ok = False
            return self._minterpolate_ok

    @staticmethod
    def _enum(fields, name, allowed, default):
        value = str(fields.get(name) or default)
        if value not in allowed:
            raise ValueError(
                f"{name} {value!r} is not valid; choose one of "
                f"{', '.join(allowed)}")
        return value

    @staticmethod
    def _scale(fields, default=2) -> int:
        raw = str(fields.get("scale") or default).strip().lower()
        if raw.endswith("x"):
            raw = raw[:-1]
        try:
            value = int(raw)
        except ValueError:
            raise ValueError(f"scale must be an integer like 2, got {raw!r}")
        if not (1 <= value <= 4):
            raise ValueError(f"scale must be between 1 and 4, got {value}")
        return value

    @staticmethod
    def _int_field(fields, name, default=None):
        raw = fields.get(name)
        if raw in (None, ""):
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer, got {raw!r}")
        if value <= 0:
            raise ValueError(f"{name} must be positive, got {value}")
        return value

    def _validate_interpolation(self, job: Job) -> None:
        """Normalise the three interpolation modes into ``job.fields``.

        Modes (``runbook.INTERPOLATE_MODES``): ``none`` (default),
        ``ffmpeg`` (FFmpeg minterpolate ×factor), ``rve`` (named model
        via the operator backend). A named model with no explicit mode
        implies ``rve`` (back-compat with the pre-mode upload form).
        Asking for ``ffmpeg`` *and* a named RIFE-style model is refused
        rather than silently choosing one — they are different
        algorithms with different quality, and the uploader must say
        which they mean.
        """
        f = job.fields
        mode = str(f.get("interpolate_mode") or "").strip().lower()
        if mode and mode not in runbook.INTERPOLATE_MODES:
            raise ValueError(
                f"interpolate_mode {mode!r} is not valid; choose one of "
                f"{', '.join(runbook.INTERPOLATE_MODES)}")
        model = str(f.get("interpolate_model") or "").strip()
        has_model = model.lower() not in ("", "none")
        if has_model:
            filename = runbook.model_filename(model)
            if filename not in runbook.INTERPOLATE_MODELS:
                raise ValueError(
                    f"interpolate_model {filename!r} is not a verified "
                    "model filename")
            if mode == "ffmpeg":
                raise ValueError(
                    "interpolate_mode=ffmpeg (FFmpeg minterpolate) and "
                    f"interpolate_model {filename!r} (an RVE model) are "
                    "different algorithms — choose one: drop the model "
                    "for minterpolate, or use interpolate_mode=rve")
            if mode == "none":
                raise ValueError(
                    f"interpolate_model {filename!r} was sent with "
                    "interpolate_mode=none — drop the model, or set "
                    "interpolate_mode=rve")
            if not self.backend_py:
                raise ValueError(
                    f"interpolation model {filename!r} needs an RVE "
                    "backend configured on this slot (--backend-py / "
                    "$RVE_BACKEND_PY); the FFmpeg template cannot do "
                    "RIFE. Upload with interpolate_mode=ffmpeg for "
                    "FFmpeg minterpolate, upload without interpolation, "
                    "or ask the operator.")
            f["interpolate_mode"] = "rve"
            f["interpolate_model"] = filename
            f["interpolate_factor"] = self._int_field(
                f, "interpolate_factor", default=2)
            return
        f["interpolate_model"] = "none"
        if mode == "rve":
            raise ValueError(
                "interpolate_mode=rve needs an interpolate_model "
                "(verified runbook filename)")
        if mode == "ffmpeg":
            factor = self._int_field(f, "interpolate_factor", default=2)
            if not (2 <= factor <= 4):
                raise ValueError(
                    "interpolate_factor for FFmpeg minterpolate must be "
                    f"between 2 and 4 (e.g. 2 turns 24 fps into 48 fps), "
                    f"got {factor}")
            f["interpolate_mode"] = "ffmpeg"
            f["interpolate_factor"] = factor
            raw_fps = f.get("interpolate_fps")
            if raw_fps not in (None, ""):
                target = enc.parse_frame_rate(raw_fps)
                if target is None:
                    raise ValueError(
                        f"interpolate_fps must be a positive frame rate "
                        f"like 48, got {raw_fps!r}")
                f["interpolate_fps"] = target
            else:
                f.pop("interpolate_fps", None)
            return
        f["interpolate_mode"] = "none"
        f.pop("interpolate_factor", None)
        f.pop("interpolate_fps", None)

    def _validate_fields(self, job: Job) -> None:
        f = job.fields
        job.fields["content_type"] = self._enum(
            f, "content_type", runbook.CONTENT_TYPES, "auto")
        if job.kind == "video":
            job.fields["video_encoder"] = self._enum(
                f, "video_encoder", runbook.VIDEO_ENCODER_PRESETS, "libx264")
            job.fields["audio_encoder"] = self._enum(
                f, "audio_encoder", runbook.AUDIO_ENCODER_PRESETS,
                "copy_audio")
            job.fields["subtitle_encoder"] = self._enum(
                f, "subtitle_encoder", runbook.SUBTITLE_ENCODER_PRESETS,
                "copy_subtitle")
            job.fields["output_container"] = self._enum(
                f, "output_container", ("mkv", "mp4"), "mkv")
            # Output quality tier: auto CRF/CQ per encoder — deliberately
            # no bitrate field exists to validate or honour.
            job.fields["quality"] = self._enum(
                f, "quality", runbook.QUALITY_TIERS, "balanced")
            job.fields["scale"] = self._scale(f)
            # Stage order (§22): which step runs first when a job does
            # both interpolation and upscaling. Applies to the FFmpeg
            # template path; the RVE backend keeps its own order.
            job.fields["stage_order"] = self._enum(
                f, "stage_order", runbook.STAGE_ORDERS,
                "interpolate_first")
            self._validate_interpolation(job)
            # Ambiguity before backend: ffmpeg-minterpolate + a learned
            # upscale model can never run in one job, backend or not.
            raw_upscale = str(f.get("upscale_model") or "").strip()
            if raw_upscale.lower() not in ("", "none") \
                    and f.get("interpolate_mode") == "ffmpeg":
                raise ValueError(
                    "interpolate_mode=ffmpeg (FFmpeg minterpolate, CPU) "
                    "and a named upscale_model (RVE learned upscale) "
                    "cannot run in one job — choose interpolate_mode="
                    "rve for the combined RVE path, or drop the "
                    "upscale_model for the FFmpeg template (lanczos scale)")
            self._validate_video_upscale_model(job)
            f = job.fields
            if job.fields["content_type"] in ("manga", "manhwa"):
                job.warnings.append(
                    f"content_type {job.fields['content_type']!r} "
                    "describes still images; for video use 'anime' — "
                    "continuing with the video fields as given")
        else:
            job.fields["scale"] = self._scale(f)
            job.fields["format"] = self._enum(
                f, "format", img.IMAGE_OUTPUT_FORMATS, "png")
            self._validate_image_upscale_model(job)
            strip = self._int_field(f, "strip_height", default=None)
            if strip:
                job.fields["strip_height"] = strip
            img_q = self._int_field(f, "image_quality", default=None)
            if img_q is not None:
                if img_q > 100:
                    raise ValueError(
                        "image_quality must be between 1 and 100 "
                        "(JPEG/WebP quality percent)")
                job.fields["image_quality"] = img_q

    def _upscale_model_field(self, job: Job) -> str:
        """Validated upscale_model filename or ``"none"``."""
        raw = str(job.fields.get("upscale_model") or "").strip()
        if raw.lower() in ("", "none"):
            return "none"
        filename = runbook.model_filename(raw)
        if filename not in runbook.UPSCALE_MODELS:
            raise ValueError(
                f"upscale_model {filename!r} is not a verified model "
                "filename (see RESEARCH.md §2; recommendations per "
                "content type are in /api/drive/info)")
        return filename

    def _validate_video_upscale_model(self, job: Job) -> None:
        filename = self._upscale_model_field(job)
        job.fields["upscale_model"] = filename
        if filename == "none":
            return
        if not self.backend_py:
            raise ValueError(
                f"upscale_model {filename!r} is a learned RVE model and "
                "needs an RVE backend configured on this slot "
                "(--backend-py / $RVE_BACKEND_PY); the FFmpeg template "
                "can only lanczos-scale. Upload without an "
                "upscale_model (scale still applies), or ask the "
                "operator to configure the backend.")

    def _validate_image_upscale_model(self, job: Job) -> None:
        filename = self._upscale_model_field(job)
        job.fields["upscale_model"] = filename
        if filename == "none":
            return
        if not self.upscale_command:
            raise ValueError(
                f"upscale_model {filename!r} needs an operator "
                "upscale_command on this slot (started with "
                "--upscale-command containing a {model} placeholder); "
                "without one this slot only has the lanczos template, "
                "which is a resize, not that model. Upload without an "
                "upscale_model for lanczos, or ask the operator.")
        if "{model}" not in self.upscale_command:
            raise ValueError(
                "this slot's operator upscale_command has no {model} "
                "placeholder, so a per-upload model choice cannot be "
                "honoured — upload without upscale_model, or ask the "
                "operator to add {model} to the command.")

    # -- execution ---------------------------------------------------------
    def _worker_loop(self):
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=0.5)
            except Empty:
                continue
            try:
                self._run(job)
            finally:
                self._queue.task_done()

    def _run(self, job: Job) -> None:
        job.state = "running"
        job._started_at = time.monotonic()
        job.add_log(f"started {job.kind} job for {job.filename}")
        try:
            probe = None
            ffmpeg = self._ffmpeg()
            if ffmpeg:
                try:
                    probe = enc.probe_output(ffmpeg, job.src_path)
                except RuntimeError:
                    probe = None
            self._estimate(job, probe)
            if job.kind == "image":
                commands, dst = self._image_commands(job)
            else:
                commands, dst = self._video_commands(job)
            job.output_path = str(dst)
            job.output_name = Path(dst).name
            duration = probe.get("duration_seconds") if probe else None
            self._execute(job, commands, duration)
            if job.cancel_requested:
                raise _Cancelled
            ffmpeg = self._ffmpeg()
            if ffmpeg:
                try:
                    job.probe = enc.probe_output(ffmpeg, dst)
                except RuntimeError:
                    job.probe = None
            job.state = "done"
            job.progress = 1.0
            job.add_log(f"done -> {job.output_name}")
        except _Cancelled:
            job.state = "error"
            job.error = "cancelled by user"
        except Exception as exc:  # a failed job must not kill the worker
            job.state = "error"
            job.error = str(exc)

    def _estimate(self, job: Job, probe) -> None:
        """Attach the pre-flight heuristic estimate (never fatal)."""
        if not probe:
            return
        f = job.fields
        mode = f.get("interpolate_mode") or "none"
        learned = bool(self.backend_py) and (
            mode == "rve" or f.get("upscale_model") not in (None, "none"))
        if job.kind == "image":
            learned = bool(self.upscale_command)
        scale = enc.scale_factor_from_upscale_model(
            f.get("upscale_model")) or f.get("scale") or 1
        try:
            job.estimate = est_mod.estimate_render(
                kind=job.kind,
                width=probe.get("width"), height=probe.get("height"),
                fps=enc.parse_frame_rate(probe.get("r_frame_rate")),
                duration_seconds=probe.get("duration_seconds"),
                scale_factor=scale,
                interpolate_factor=f.get("interpolate_factor", 1),
                interpolation_mode=mode if job.kind == "video" else "none",
                learned=learned,
                encoder=str(f.get("video_encoder") or "libx264"),
                content_type=str(f.get("content_type") or "auto"),
                strip_height=f.get("strip_height"))
        except Exception:  # an estimate must never block the job
            job.estimate = None
            return
        if job.estimate["verdict"] != "likely_ok":
            for reason in job.estimate["reasons"]:
                job.warnings.append(f"estimate ({job.estimate['verdict']}): {reason}")
        for note in job.estimate["quality_notes"]:
            job.warnings.append(f"estimate note: {note}")
        job.add_log(
            f"estimate: {job.estimate['verdict']} on "
            f"{est_mod.TARGET_T4_LABEL} "
            f"(min ~{job.estimate['min_free_gb']} GB free scratch)")

    def _video_commands(self, job: Job):
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            raise RuntimeError(
                "no ffmpeg found on the slot host (install ffmpeg or "
                "set $FFMPEG_BIN); the job cannot be processed here")
        f = job.fields
        stem = Path(job.filename).stem
        dst = self.root / job.id / "output" / \
            f"{stem}_enhanced.{f['output_container']}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        mode = f.get("interpolate_mode") or (
            "rve" if f.get("interpolate_model") not in (None, "none")
            else "none")
        # A named learned upscale model also selects the RVE path (its
        # scale comes from the model name, 2x_/up3x_/4x_…, not the
        # generic scale field) — validation already refused it when no
        # backend is configured, so this never degrades silently.
        use_rve = mode == "rve" \
            or f.get("upscale_model") not in (None, "none")
        if use_rve:
            plan = {
                "backend": "pytorch",
                "video_encoder": f["video_encoder"],
                "audio_encoder": f["audio_encoder"],
                "subtitle_encoder": f["subtitle_encoder"],
                "interpolate_model": f.get("interpolate_model", "none"),
                "interpolate_factor": f.get("interpolate_factor", 2),
                "upscale_model": f.get("upscale_model", "none"),
            }
            if f.get("quality") not in (None, "balanced"):
                job.warnings.append(
                    f"quality tier {f['quality']!r} applies to the "
                    "plain-FFmpeg template only; the RVE backend has no "
                    "verified CRF flag, so its internal encoder "
                    "defaults are used for this job")
            if f.get("stage_order") == "upscale_first":
                job.warnings.append(
                    "stage_order=upscale_first applies to the plain-"
                    "FFmpeg template path only; the RVE backend runs "
                    "its own internal pipeline order for this job")
            argv = enc.build_rve_command(
                plan, job.src_path, str(dst),
                workdir=str(self.root / job.id / "rve_work"),
                backend_py=self.backend_py, models_dir=self.models_dir)
            return [argv], dst
        if mode == "ffmpeg":
            if not self._probe_minterpolate(ffmpeg):
                raise RuntimeError(
                    "frame interpolation was requested (interpolate_mode="
                    "ffmpeg) but this host's ffmpeg has no minterpolate "
                    "filter; the job cannot be interpolated here")
            try:
                probe = enc.probe_output(ffmpeg, job.src_path)
            except RuntimeError as exc:
                raise RuntimeError(
                    f"cannot probe the uploaded video to compute the "
                    f"interpolated frame rate: {exc}")
            input_fps = enc.parse_frame_rate(probe.get("r_frame_rate"))
            factor = f.get("interpolate_factor", 2)
            explicit_fps = f.get("interpolate_fps")
            try:
                target_fps = enc.minterpolate_target_fps(
                    interpolate_factor=factor, input_fps=input_fps,
                    output_fps=explicit_fps)
            except ValueError as exc:
                raise RuntimeError(str(exc))
            f["target_fps"] = target_fps
            job.add_log(
                f"interpolating with FFmpeg minterpolate (not RIFE): "
                f"{input_fps:g} fps" + (f" ×{factor}" if not explicit_fps
                                        else "") +
                f" -> {target_fps:g} fps (stage order: "
                f"{f.get('stage_order', 'interpolate_first')})")
            build = enc.plan_to_ffmpeg_command(
                {"video_encoder": f["video_encoder"],
                 "audio_encoder": f["audio_encoder"],
                 "subtitle_encoder": f["subtitle_encoder"]},
                job.src_path, str(dst),
                nvenc_ok=self._probe_nvenc(ffmpeg), ffmpeg=ffmpeg,
                scale_factor=f["scale"],
                ffmpeg_interpolate_factor=factor,
                input_fps=input_fps, output_fps=explicit_fps,
                quality=f.get("quality"),
                stage_order=f.get("stage_order", "interpolate_first"))
            job.warnings += build.warnings
            return [build.argv], dst
        build = enc.plan_to_ffmpeg_command(
            {"video_encoder": f["video_encoder"],
             "audio_encoder": f["audio_encoder"],
             "subtitle_encoder": f["subtitle_encoder"]},
            job.src_path, str(dst),
            nvenc_ok=self._probe_nvenc(ffmpeg), ffmpeg=ffmpeg,
            scale_factor=f["scale"], quality=f.get("quality"))
        job.warnings += build.warnings
        return [build.argv], dst

    def _image_commands(self, job: Job):
        ffmpeg = self._ffmpeg()
        if not ffmpeg and not self.upscale_command:
            raise RuntimeError(
                "no ffmpeg (and no operator upscale_command) on the "
                "slot host; the job cannot be processed here")
        f = job.fields
        stem = Path(job.filename).stem
        dst = self.root / job.id / "output" / \
            f"{stem}_upscaled.{f['format']}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        input_height = None
        if f.get("strip_height"):
            input_height = enc.probe_output(
                ffmpeg, job.src_path).get("height")
            if not input_height:
                raise RuntimeError(
                    "could not probe image height for strip slicing")
        build = img.build_image_upscale(
            job.src_path, str(dst), scale_factor=f["scale"],
            ffmpeg=ffmpeg or "ffmpeg",
            strip_height=f.get("strip_height"),
            upscale_command=self.upscale_command,
            input_height=input_height,
            model=None if f.get("upscale_model") in (None, "none")
            else f["upscale_model"],
            quality=f.get("image_quality"))
        job.warnings += build.warnings
        if build.intermediates:
            Path(build.intermediates[0]).parent.mkdir(
                parents=True, exist_ok=True)
        return build.commands, dst

    def _execute(self, job: Job, commands, duration) -> None:
        total = len(commands)
        for index, argv in enumerate(commands):
            if job.cancel_requested:
                raise _Cancelled
            job.add_log("$ " + " ".join(argv[:2]) + " …")
            proc = subprocess.Popen(
                argv, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True, bufsize=1)
            job._proc = proc
            assert proc.stderr is not None
            for line in proc.stderr:
                cleaned = line.strip()
                if cleaned:
                    job.add_log(cleaned)
                if duration:
                    match = _TIME_RE.search(line)
                    if match:
                        secs = int(match.group(1)) * 3600 \
                            + int(match.group(2)) * 60 \
                            + float(match.group(3))
                        frac = min(1.0, secs / duration) if duration else 0
                        job.progress = min(
                            0.999, (index + frac) / total)
            rc = proc.wait()
            if proc.stderr is not None:
                proc.stderr.close()
            job._proc = None
            if job.cancel_requested:
                raise _Cancelled
            if rc != 0:
                tail = "\n".join(job.log[-5:])
                raise RuntimeError(
                    f"command failed ({rc}): {argv[0]} …\n{tail}")
            job.progress = (index + 1) / total


def new_job_id() -> str:
    return uuid.uuid4().hex[:16]
