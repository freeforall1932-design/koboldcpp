
"""Standalone HTTP slot for nh-dw-2.0 manga/manhwa upscaling.

The nh-dw extension supplies an image and validated options.  It never
supplies a command.  FFmpeg and any learned upscaler are external runtime
dependencies; weights are neither downloaded nor bundled here.

Contract:
  GET  /api/extra/version  -> {"result": "MangaPictureUpscale", "slot": "manga-picture-upscale", ...}
  GET  /api/models         -> still-image model metadata
  GET  /api/presets        -> still-image UI options and shared capabilities
  GET  /                   -> same-origin still-image web UI
  POST /api/build          -> JSON command plan only; never executes
  POST /api/upscale        -> multipart image/file + options; returns image bytes
  OPTIONS /api/*           -> CORS preflight

When a token is configured, send ``X-Manga-Upscale-Token`` (or ``?token=``)
on every API request.  The server uses one execution lock so heavy image
jobs do not run concurrently on the same host.
"""
from __future__ import annotations

import argparse
import hmac
import json
import mmap
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from . import image_upscale as img
from . import lint as lint_mod
from . import runbook
from .ffmpeg import find_ffmpeg, probe_output, scale_factor_from_upscale_model
from .ui import INDEX_HTML

SLOT_NAME = "manga-picture-upscale"
VERSION = __version__
DEFAULT_MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PIXELS = 100_000_000
MAX_OUTPUT_PIXELS = 100_000_000
_IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".bmp": "image/bmp",
}


def presets_payload(learned_models_runnable: bool = False) -> dict:
    """Machine-readable still-image options shared with the web UI/twin check.

    The keys in ``capabilities`` are the common video/manga contract checked
    by ``tools/twin_sync.py``.  Video-only keys are intentionally absent: a
    static-image slot must not acquire RVE's interpolation or encoder options.
    """
    return {
        "slot": SLOT_NAME,
        "content_types": list(runbook.CONTENT_TYPES),
        "content_types_labeled": runbook.labeled_values(
            runbook.CONTENT_TYPES, runbook.describe_content_type),
        "image_output_formats": list(img.IMAGE_OUTPUT_FORMATS),
        "scale_values": [1, 2, 3, 4],
        "image_quality_range": {"min": 1, "max": 100},
        "upscale_models": list(runbook.UPSCALE_MODELS),
        "upscale_models_labeled": runbook.labeled_values(
            runbook.UPSCALE_MODELS, runbook.describe_upscale_model),
        "upscale_models_described": [
            runbook.model_detail(name) for name in runbook.UPSCALE_MODELS],
        "model_recommendations": {
            content: runbook.recommended_models(content)
            for content in runbook.CONTENT_TYPES},
        "learned_models_runnable": bool(learned_models_runnable),
        "capabilities": {
            "still_image_upscale": True,
            "strip_slicing": True,
            "strip_overlap": True,
            "upload_download": True,
            "dry_run_build": True,
            "operator_upscale_command": True,
            "token_auth": True,
            "cors": True,
            "batch_cbz": True,
            "video_encoding": False,
            "video_interpolation": False,
        },
    }


class UploadTooLarge(Exception):
    """The multipart request exceeded the configured byte cap."""


class MultipartError(ValueError):
    """Malformed multipart input."""


def _safe_filename(raw_name) -> str:
    """Return a basename safe for both filesystem paths and HTTP headers."""
    # Treat both separator styles as separators, including on POSIX hosts.
    name = str(raw_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:128]
    if not name or name in (".", ".."):
        raise MultipartError("invalid uploaded filename")
    return name


def parse_multipart(rfile, length: int, boundary: bytes, dest_path,
                    max_bytes: int = DEFAULT_MAX_UPLOAD_BYTES):
    """Stream one multipart body to disk and return ``(fields, filename)``.

    The uploaded file is reduced to a basename and written by the caller's
    contained destination path.  No part is held in memory as a whole image.
    """
    if length <= 0:
        raise MultipartError("empty request body")
    if length > max_bytes:
        raise UploadTooLarge(f"upload exceeds the {max_bytes} byte cap")
    spool = tempfile.TemporaryFile(prefix="manga-picture-upscale-upload-")
    try:
        remaining = length
        while remaining:
            chunk = rfile.read(min(64 * 1024, remaining))
            if not chunk:
                raise MultipartError("request body truncated")
            spool.write(chunk)
            remaining -= len(chunk)
        spool.flush()
        data = mmap.mmap(spool.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            delimiter = b"--" + boundary
            marks = [match.start() for match in re.finditer(re.escape(delimiter), data)]
            if len(marks) < 2:
                raise MultipartError("no multipart boundary found")
            fields: dict[str, str] = {}
            filename = None
            for index, start in enumerate(marks[:-1]):
                pos = start + len(delimiter)
                if data[pos:pos + 2] == b"--":
                    break
                if data[pos:pos + 2] == b"\r\n":
                    pos += 2
                header_end = data.find(b"\r\n\r\n", pos)
                if header_end < 0:
                    raise MultipartError("unterminated multipart headers")
                header = data[pos:header_end].decode("utf-8", errors="replace")
                body_start = header_end + 4
                next_mark = marks[index + 1]
                body_end = (next_mark - 2
                            if data[next_mark - 2:next_mark] == b"\r\n"
                            else next_mark)
                name_match = re.search(r'name="([^"]+)"', header)
                if not name_match:
                    continue
                name = name_match.group(1)
                file_match = re.search(r'filename="([^"]*)"', header)
                if file_match:
                    raw_name = file_match.group(1)
                    filename = _safe_filename(raw_name)
                    if filename:
                        spool.seek(body_start)
                        left = body_end - body_start
                        with open(dest_path, "wb") as output:
                            while left:
                                chunk = spool.read(min(64 * 1024, left))
                                if not chunk:
                                    raise MultipartError("truncated file part")
                                output.write(chunk)
                                left -= len(chunk)
                else:
                    if len(fields) >= 32:
                        raise MultipartError("too many multipart fields")
                    fields[name] = data[body_start:body_end].decode(
                        "utf-8", errors="replace")
            if not filename:
                raise MultipartError("missing file/image part")
            return fields, filename
        finally:
            data.close()
    finally:
        spool.close()


def _positive_int(value, name: str, default=None):
    if value in (None, ""):
        return default
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc
    if result <= 0:
        raise ValueError(f"{name} must be positive, got {result}")
    return result


def _nonnegative_int(value, name: str, default=0):
    if value in (None, ""):
        return default
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc
    if result < 0:
        raise ValueError(f"{name} must be non-negative, got {result}")
    return result


def _scale(value, model=None) -> int:
    if value in (None, ""):
        return scale_factor_from_upscale_model(model) or 2
    text = str(value).strip().lower()
    if text.endswith("x"):
        text = text[:-1]
    try:
        result = int(text)
    except ValueError as exc:
        raise ValueError(f"scale must be an integer like 2, got {value!r}") from exc
    if not 1 <= result <= 4:
        raise ValueError("scale must be between 1 and 4")
    return result


def _validate_fields(fields: dict, configured_command: str | None) -> dict:
    """Validate the complete client-controlled field allowlist."""
    allowed = {"file", "image", "content_type", "scale", "format",
               "strip_height", "overlap", "image_quality", "upscale_model"}
    forbidden = set(fields) - allowed
    if forbidden:
        names = ", ".join(sorted(forbidden))
        raise ValueError(
            f"fields are not accepted from callers: {names}; operator-configured "
            "commands and model locations must be set on the server instead")
    content = str(fields.get("content_type") or "auto").lower()
    if content not in runbook.CONTENT_TYPES:
        raise ValueError(f"content_type must be one of {runbook.CONTENT_TYPES}")
    fmt = str(fields.get("format") or "png").lower().lstrip(".")
    if fmt not in img.IMAGE_OUTPUT_FORMATS:
        raise ValueError(f"format must be one of {img.IMAGE_OUTPUT_FORMATS}")
    model = str(fields.get("upscale_model") or "none").strip()
    if model.lower() in ("", "none"):
        model = "none"
    else:
        model = runbook.model_filename(model)
        if model not in runbook.UPSCALE_MODELS:
            raise ValueError(f"upscale_model {model!r} is not in the still-image catalog")
        if not configured_command:
            raise ValueError(
                f"learned model {model!r} needs an operator-configured "
                "upscale_command; the built-in path only does lanczos scaling")
    strip = _positive_int(fields.get("strip_height"), "strip_height")
    overlap = _nonnegative_int(fields.get("overlap"), "overlap", 0)
    if strip is not None and overlap >= strip:
        raise ValueError("overlap must be smaller than strip_height")
    quality = _positive_int(fields.get("image_quality"), "image_quality")
    if quality is not None and quality > 100:
        raise ValueError("image_quality must be between 1 and 100")
    return {
        "content_type": content, "scale": _scale(fields.get("scale"), model),
        "format": fmt, "strip_height": strip, "overlap": overlap,
        "image_quality": quality, "upscale_model": model,
    }


def _run_checked(argv: list[str], env: dict, timeout: int = 1800) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"external upscaler could not run: {exc}") from exc
    if proc.returncode:
        tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-12:])
        raise RuntimeError(f"external upscaler exited {proc.returncode}: {tail}")
    return (proc.stderr or proc.stdout or "")[-4000:]


def cors_origin_value(origin, allowed=()):
    """Access-Control-Allow-Origin value for one request.

    With no allowlist the value is ``"*"``: the API is token-gated and no
    response ever sets Access-Control-Allow-Credentials, so a wildcard
    grants nothing a same-origin page could not already read. When the
    operator passes ``--cors-origin`` only those exact origins are echoed;
    every other origin gets no allow header, so the browser blocks the read.
    Never reflect an arbitrary Origin back — that turns every website into
    an allowed caller.
    """
    if not allowed:
        return "*"
    if origin and origin in allowed:
        return origin
    return ""


def _loopback_bind(host) -> bool:
    """True when *host* names only this machine (no DNS resolution)."""
    return str(host or "").strip().lower() in ("127.0.0.1", "::1", "localhost")


class MangaPictureUpscaleSlot:
    """A stoppable HTTP slot with operator-only execution configuration."""

    def __init__(self, host="127.0.0.1", port=5012, token="", *,
                 ffmpeg=None, upscale_command=None, models_dir=None,
                 jobs_dir=None, max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
                 cors_origins=()):
        self.host = host
        self.port = int(port)
        self.token = str(token or "")
        self.cors_origins = tuple(cors_origins or ())
        self.ffmpeg = ffmpeg
        self.upscale_command = upscale_command
        self.models_dir = models_dir
        self.jobs_dir = Path(jobs_dir) if jobs_dir else Path(tempfile.gettempdir()) / "manga-picture-upscale-jobs"
        self.max_upload_bytes = int(max_upload_bytes)
        if self.max_upload_bytes <= 0:
            raise ValueError("max_upload_bytes must be positive")
        self._execution_lock = threading.Lock()
        self._httpd = None
        self._thread = None

    @property
    def base_url(self) -> str:
        if not self._httpd:
            raise RuntimeError("slot is not started")
        host, port = self._httpd.server_address[:2]
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        return f"http://{host}:{port}"

    def health(self) -> dict:
        return {
            "result": "MangaPictureUpscale", "slot": SLOT_NAME, "version": VERSION,
            "ffmpeg_available": bool(find_ffmpeg(self.ffmpeg)),
            "learned_backend_configured": bool(self.upscale_command),
            "models_bundled": False,
            "content_types": list(runbook.CONTENT_TYPES),
            "image_formats": list(img.IMAGE_OUTPUT_FORMATS),
            "max_upload_bytes": self.max_upload_bytes,
            "note": "FFmpeg, external upscaler commands, model weights, and GPU support are runtime requirements, not bundled features.",
        }

    def build(self, payload: dict) -> dict:
        """Build a command from JSON without reading or executing a file."""
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        plan = payload.get("plan") or {}
        if not isinstance(plan, dict):
            raise ValueError("plan must be a JSON object")
        forbidden_config = {"upscale_command", "ffmpeg", "models_dir",
                            "backend_py", "jobs_dir"}
        if forbidden_config.intersection(payload) or forbidden_config.intersection(plan):
            raise ValueError(
                "command/backend paths are operator configuration and cannot be supplied by an API caller")
        merged = dict(plan)
        for key, value in payload.items():
            if key not in ("plan", "input", "output", "input_path", "output_path"):
                merged[key] = value
        findings = lint_mod.lint(merged)
        errors = [finding for finding in findings if finding.level == "error"]
        if errors:
            raise ValueError("plan failed lint: " + "; ".join(f.message for f in errors))
        source = payload.get("input") or payload.get("input_path")
        output = payload.get("output") or payload.get("output_path")
        if not source or not output:
            raise ValueError("input and output paths are required")
        scale = _scale(merged.get("scale"), merged.get("upscale_model"))
        raw_model = str(merged.get("upscale_model") or "").strip()
        model = None if raw_model.lower() in ("", "none") else runbook.model_filename(raw_model)
        if model and model not in runbook.UPSCALE_MODELS:
            raise ValueError("unknown upscale model")
        if model and not self.upscale_command:
            raise ValueError("learned model requires an operator-configured upscale_command")
        strip = merged.get("strip_height")
        input_height = merged.get("input_height")
        if strip and not input_height:
            raise ValueError("strip_height requires input_height in a build-only request")
        build = img.build_image_upscale(
            str(source), str(output), scale_factor=scale,
            ffmpeg=find_ffmpeg(self.ffmpeg) or "ffmpeg",
            strip_height=int(strip) if strip else None,
            overlap=int(merged.get("overlap") or 0), input_height=input_height,
            upscale_command=self.upscale_command,
            model=model, quality=merged.get("image_quality"),
        )
        return {"commands": build.commands, "command_lines": build.command_lines,
                "output": build.output, "scale_factor": build.scale_factor,
                "warnings": build.warnings + [f.message for f in findings if f.level == "warning"],
                "executed": False,
                "findings": [f.as_dict() for f in findings]}

    def upscale_upload(self, fields: dict, filename: str, source: Path,
                       work_dir: Path) -> tuple[Path, dict]:
        """Validate and execute one uploaded image inside *work_dir*."""
        filename = _safe_filename(filename)
        options = _validate_fields(fields, self.upscale_command)
        suffix = Path(filename).suffix.lower()
        if suffix not in img.IMAGE_EXTENSIONS:
            raise ValueError(f"unsupported image extension {suffix!r}")
        ffmpeg = find_ffmpeg(self.ffmpeg)
        if not ffmpeg and not self.upscale_command:
            raise RuntimeError("no FFmpeg found; install FFmpeg or configure an external upscaler")
        input_info = None
        if ffmpeg:
            try:
                input_info = probe_output(ffmpeg, source)
            except RuntimeError as exc:
                raise ValueError(f"input is not a readable image: {exc}") from exc
            if not input_info.get("width") or not input_info.get("height"):
                raise ValueError("input is not a readable still image")
            if input_info["width"] * input_info["height"] > MAX_IMAGE_PIXELS:
                raise ValueError("image dimensions exceed the safety limit")
            output_pixels = (input_info["width"] * options["scale"]
                             * input_info["height"] * options["scale"])
            if output_pixels > MAX_OUTPUT_PIXELS:
                raise ValueError("requested output dimensions exceed the safety limit")
        output = work_dir / "output" / f"{Path(filename).stem}_{options['scale']}x.{options['format']}"
        output.parent.mkdir(parents=True, exist_ok=True)
        strip = options["strip_height"]
        input_height = input_info.get("height") if input_info else None
        if strip and not input_height:
            raise ValueError("strip_height requires a readable input image")
        build = img.build_image_upscale(
            str(source), str(output), scale_factor=options["scale"],
            ffmpeg=ffmpeg or "ffmpeg", strip_height=strip,
            overlap=options["overlap"], input_height=input_height,
            upscale_command=self.upscale_command,
            model=None if options["upscale_model"] == "none" else options["upscale_model"],
            quality=options["image_quality"],
        )
        env = os.environ.copy()
        if self.models_dir:
            env["MANGA_UPSCALE_MODELS_DIR"] = str(Path(self.models_dir).expanduser().resolve())
        with self._execution_lock:
            if not build.commands:
                raise RuntimeError("no upscaling command was built")
            for argv in build.commands:
                _run_checked(argv, env)
        if not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError("external upscaler did not create a non-empty output")
        output_info = None
        if ffmpeg:
            try:
                output_info = probe_output(ffmpeg, output)
            except RuntimeError as exc:
                raise RuntimeError(f"could not verify output image: {exc}") from exc
            if not output_info.get("width") or not output_info.get("height"):
                raise RuntimeError("output is not a readable still image")
            if input_info:
                for dimension in ("width", "height"):
                    expected = input_info[dimension] * options["scale"]
                    if output_info.get(dimension) != expected:
                        raise RuntimeError(
                            f"output {dimension} is {output_info.get(dimension)}, expected {expected}")
        metadata = {"scale": options["scale"], "model": options["upscale_model"],
                    "content_type": options["content_type"],
                    "warnings": build.warnings, "input": input_info,
                    "output": output_info}
        return output, metadata

    def start(self):
        if self._httpd:
            return self
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        slot = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "MangaPictureUpscale/0.1"

            def log_message(self, fmt, *args):
                # Do not log query strings, which may contain a token.
                return

            def _cors(self):
                self.send_header("Vary", "Origin")
                acao = cors_origin_value(self.headers.get("Origin"),
                                         slot.cors_origins)
                if acao:
                    self.send_header("Access-Control-Allow-Origin", acao)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, DELETE")
                self.send_header("Access-Control-Allow-Headers",
                                 "Content-Type, X-Manga-Upscale-Token, Authorization")
                self.send_header("Access-Control-Expose-Headers",
                                 "Content-Disposition, X-Manga-Upscale-Scale, X-Manga-Upscale-Model")

            def _json(self, status, payload, extra_headers=None):
                if getattr(self, "_responded", False):
                    return                     # headers already went out; nothing to say
                self._responded = True
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(int(status))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(raw)

            def _authorized(self, query) -> bool:
                if not slot.token:
                    return True
                supplied = self.headers.get("X-Manga-Upscale-Token", "")
                if not supplied:
                    supplied = self.headers.get("Authorization", "")
                    if supplied.lower().startswith("bearer "):
                        supplied = supplied[7:]
                if not supplied:
                    supplied = parse_qs(query).get("token", [""])[0]
                return hmac.compare_digest(supplied, slot.token)

            def _read_json(self) -> dict:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if length <= 0 or length > 1024 * 1024:
                    raise ValueError("JSON body must be non-empty and at most 1 MiB")
                try:
                    value = json.loads(self.rfile.read(length))
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ValueError("invalid JSON body") from exc
                if not isinstance(value, dict):
                    raise ValueError("JSON body must be an object")
                return value

            def _multipart(self):
                content_type = self.headers.get("Content-Type", "")
                match = re.search(r"boundary=(?:\"([^\"]+)\"|([^;]+))", content_type)
                if not match:
                    raise MultipartError("multipart boundary is required")
                boundary = (match.group(1) or match.group(2)).encode("ascii")
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                work = Path(tempfile.mkdtemp(prefix="job-", dir=slot.jobs_dir))
                try:
                    source = work / "input" / "upload"
                    source.parent.mkdir(parents=True, exist_ok=True)
                    fields, filename = parse_multipart(
                        self.rfile, length, boundary, source, slot.max_upload_bytes)
                    # Keep the original safe basename for extension/output naming.
                    safe_source = work / "input" / Path(filename).name
                    if safe_source != source:
                        source.replace(safe_source)
                        source = safe_source
                    output, metadata = slot.upscale_upload(fields, filename, source, work)
                    mime = _IMAGE_MIME.get(output.suffix.lower(), "application/octet-stream")
                    self._responded = True
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(output.stat().st_size))
                    self.send_header("Content-Disposition",
                                     f'attachment; filename="{output.name}"')
                    self.send_header("X-Manga-Upscale-Scale", str(metadata["scale"]))
                    self.send_header("X-Manga-Upscale-Model", metadata["model"])
                    self._cors()
                    self.end_headers()
                    with output.open("rb") as handle:
                        try:
                            shutil.copyfileobj(handle, self.wfile)
                        except (BrokenPipeError, ConnectionResetError):
                            # the caller hung up mid-download; the job itself succeeded
                            pass
                finally:
                    shutil.rmtree(work, ignore_errors=True)

            def do_OPTIONS(self):
                if not urlparse(self.path).path.startswith("/api/"):
                    self._json(404, {"error": "not found"})
                    return
                self.send_response(204)
                self._cors()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if path.startswith("/api/") and not self._authorized(parsed.query):
                    self._json(401, {"error": "missing or invalid token"})
                    return
                if path in ("/api/extra/version", "/api/health"):
                    self._json(200, slot.health())
                elif path == "/api/models":
                    self._json(200, {
                        "models": [runbook.model_detail(name) for name in runbook.UPSCALE_MODELS],
                        "recommendations": {content: runbook.recommended_models(content)
                                            for content in runbook.CONTENT_TYPES},
                    })
                elif path == "/api/presets":
                    self._json(200, presets_payload(
                        learned_models_runnable=bool(slot.upscale_command)))
                elif path == "/api/drive/info":
                    self._json(200, {
                        **slot.health(), **presets_payload(
                            learned_models_runnable=bool(slot.upscale_command)),
                        "drive_thru": True,
                    })
                elif path == "/":
                    raw = _INDEX_HTML.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self._cors()
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self._json(404, {"error": "not found"})

            def do_POST(self):
                parsed = urlparse(self.path)
                path = parsed.path
                if path.startswith("/api/") and not self._authorized(parsed.query):
                    self._json(401, {"error": "missing or invalid token"})
                    return
                try:
                    if path == "/api/build":
                        self._json(200, slot.build(self._read_json()))
                    elif path in ("/api/upscale", "/api/image"):
                        if self.headers.get("Content-Type", "").lower().startswith("multipart/form-data"):
                            self._multipart()
                        else:
                            # A JSON body here cannot be an image. Answering 200 with a
                            # build plan (executed:false) made a naive client believe the
                            # page had been upscaled; point it at /api/build instead.
                            self._json(400, {"error": "send multipart/form-data with a file "
                                                      "part; JSON only builds a plan at "
                                                      "POST /api/build"})
                    else:
                        self._json(404, {"error": "not found"})
                except UploadTooLarge as exc:
                    self._json(413, {"error": str(exc)})
                except (MultipartError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self._json(502, {"error": str(exc)})
                except Exception:
                    self._json(500, {"error": "internal slot error"})

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        name="manga-picture-upscale-slot", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None


# Kept as a private alias for callers that used the original placeholder.
_INDEX_HTML = INDEX_HTML


def _slot_config(path) -> dict:
    if not path:
        return {}
    with open(path, encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError("config must be a JSON object")
    slot_value = value.get("slot", {})
    if not isinstance(slot_value, dict):
        raise ValueError("config slot must be an object")
    # "note" is free text for the operator, exactly as in the video
    # package's config, so the shipped example loads as-is.
    allowed = {"host", "port", "token", "max_upload_mb", "upscale_command",
               "models_dir", "jobs_dir", "ffmpeg", "cors_origin", "note"}
    unknown = set(slot_value) - allowed
    if unknown:
        raise ValueError(f"unknown slot config keys: {', '.join(sorted(unknown))}")
    return slot_value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="manga-picture-upscale-slot")
    parser.add_argument("--config", default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--token", default=None)
    parser.add_argument("--ffmpeg", default=None)
    parser.add_argument("--upscale-command", default=None,
                        help="operator template with {input}/{output} and optional {model}")
    parser.add_argument("--models-dir", default=None)
    parser.add_argument("--jobs-dir", default=None)
    parser.add_argument("--max-upload-mb", type=int, default=None)
    parser.add_argument("--cors-origin", action="append", default=None,
                        metavar="ORIGIN",
                        help="allow this exact browser origin (repeatable); "
                             "default: '*' (token-gated, no credentials)")
    args = parser.parse_args(argv)
    try:
        config = _slot_config(args.config)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(str(exc))
    host = args.host if args.host is not None else config.get("host", "127.0.0.1")
    try:
        port = args.port if args.port is not None else int(config.get("port", 5012))
        max_mb = (args.max_upload_mb if args.max_upload_mb is not None
                  else int(config.get("max_upload_mb", 64)))
    except (TypeError, ValueError) as exc:
        parser.error(f"invalid numeric slot config: {exc}")
    token = args.token if args.token is not None else config.get("token", "")
    command = args.upscale_command if args.upscale_command is not None else config.get("upscale_command")
    if not 1 <= port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if max_mb <= 0:
        parser.error("--max-upload-mb must be positive")
    slot = MangaPictureUpscaleSlot(
        host=host, port=port, token=token, ffmpeg=args.ffmpeg or config.get("ffmpeg"),
        upscale_command=command, models_dir=args.models_dir or config.get("models_dir"),
        jobs_dir=args.jobs_dir or config.get("jobs_dir"),
        max_upload_bytes=int(max_mb) * 1024 * 1024,
        cors_origins=args.cors_origin or config.get("cors_origin") or ())
    try:
        slot.start()
    except OSError as exc:
        parser.error(str(exc))
    print(f"manga-picture-upscale slot: {slot.base_url}")
    if not token and not _loopback_bind(host):
        print("  WARNING: no --token set while bound to a non-loopback "
              f"address ({host}) — every /api/* request is "
              "unauthenticated. Set --token before exposing this "
              "through a tunnel.", file=sys.stderr)
    print("health: GET /api/extra/version; upscale: POST /api/upscale")
    try:
        slot._thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        slot.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
