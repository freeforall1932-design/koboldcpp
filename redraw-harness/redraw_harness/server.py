"""Integration slot (CP-3): a local HTTP API shaped like the Translator slot
that nh-dw-2.0 already talks to.

**Status: contract decided (D-5/D-6), wiring pending the nh-dw session.**
Standalone process on ``127.0.0.1:5010`` by default; ``--config`` reads the
``slot`` block from ``config.example.json`` (flag > file > default). The
contract mirrors ``koboldcpp/concedo/manga-translator``:

* ``GET /api/extra/version`` → instant health, no backend probing:
  ``{"result":"RedrawHarness","version":"…","slot":"redraw"}``
* ``POST /api/redraw`` → multipart ``image`` + ``mask`` (+ optional
  ``context_px``/``margin_px``/``feather_px``) → ``image/png`` bytes
  (verified result; sources never involved)
* **CORS on every response** — ``Access-Control-Allow-Origin`` is ``*``
  by default (the API is token-gated and never sends credentials), or
  the exact request origin when the operator passes ``--cors-origin``
  (repeatable); methods ``GET, POST, OPTIONS``, headers
  ``Content-Type, X-Redraw-Token, Authorization``; ``OPTIONS`` → 204
  so ``chrome-extension://`` origins can call directly
* **Optional auth**: with ``token`` set, every ``/api/*`` request requires
  ``X-Redraw-Token: <secret>`` (or ``?token=<secret>``) → else 401
* Errors are JSON: ``{"error": "…"}`` — 400 bad request, 401 auth, 404 route,
  413 oversize, 422 preservation failure, 502 endpoint failure, 500 internal

The slot accepts any :class:`~redraw_harness.endpoints.InpaintEndpoint`
(KoboldCpp, ComfyUI, or a fake) — the backend URL stays a constructor/CLI
argument, so pointing it at the wrong model is never baked in.
"""

from __future__ import annotations

import argparse
import hmac
import io
import json
import sys
import threading
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image

from .adapters import KoboldCppInpaint
from .composite import PreservationError, canonicalize
from .config import ConfigError, load_slot_defaults
from .endpoints import InpaintEndpoint
from .errors import EndpointError
from .mask import MaskError
from .pipeline import PipelineError, repair_image

__all__ = ["RedrawSlot", "main"]

VERSION = "0.1.0"
SLOT_NAME = "redraw"
MAX_UPLOAD_BYTES = 64 * 1024 * 1024  # 64 MB multipart cap → 413

_CORS_HEADERS = {
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Redraw-Token, Authorization",
    "Access-Control-Max-Age": "600",
}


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


def _parse_multipart(body: bytes, content_type: str) -> dict[str, bytes]:
    """Extract form fields from a multipart body using the stdlib email
    parser (no third-party dependency)."""
    header = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
    ).encode("utf-8")
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    fields: dict[str, bytes] = {}
    if not message.is_multipart():
        return fields
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True)
        if payload is not None:
            fields[str(name)] = payload
    return fields


def _mask_from_bytes(raw: bytes, label: str) -> Image.Image:
    """Same rules as :func:`redraw_harness.mask.load`, from memory."""
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        if im.mode in ("L", "1"):
            return im.convert("L")
        if im.mode in ("LA", "RGBA"):
            return im.getchannel("A")
        raise MaskError(
            f"unsupported mask mode {im.mode!r} in {label}; save the mask as "
            "grayscale or RGBA (alpha = editable)"
        )


class RedrawSlot:
    """The HTTP slot. Use as a context manager, or :meth:`start`/:meth:`stop`."""

    def __init__(
        self,
        endpoint: InpaintEndpoint,
        *,
        host: str = "127.0.0.1",
        port: int = 0,  # 0 = ephemeral (tests); owner names the real slot port
        token: str | None = None,
        cors_origins=(),
        version: str = VERSION,
        context_px: int = 64,
        margin_px: int = 0,
        feather_px: float = 0.0,
    ):
        self.endpoint = endpoint
        self.host = host
        self.port = port
        self.token = token
        self.cors_origins = tuple(cors_origins or ())
        self.version = version
        self.context_px = int(context_px)
        self.margin_px = int(margin_px)
        self.feather_px = float(feather_px)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle ----------------------------------------------------------

    @property
    def base_url(self) -> str:
        if self._httpd is None:
            raise RuntimeError("slot is not started")
        return f"http://{self.host}:{self._httpd.server_address[1]}"

    def start(self) -> "RedrawSlot":
        if self._httpd is not None:
            return self
        slot = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence stderr
                pass

            def _send(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                acao = cors_origin_value(
                    self.headers.get("Origin"), slot.cors_origins)
                if acao:
                    self.send_header("Access-Control-Allow-Origin", acao)
                self.send_header("Vary", "Origin")
                for key, value in _CORS_HEADERS.items():
                    self.send_header(key, value)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _json(self, status: int, obj) -> None:
                self._send(
                    status,
                    (json.dumps(obj) + "\n").encode("utf-8"),
                    "application/json",
                )

            def _authorized(self, parsed) -> bool:
                if slot.token is None:
                    return True
                supplied = self.headers.get("X-Redraw-Token")
                if not supplied:
                    supplied = (parse_qs(parsed.query).get("token") or [None])[0]
                return bool(supplied) and hmac.compare_digest(
                    str(supplied), str(slot.token))

            # -- verbs ------------------------------------------------------

            def do_OPTIONS(self):  # noqa: N802 — CORS preflight
                self._send(204, b"", "text/plain")

            def do_GET(self):  # noqa: N802
                parsed = urlparse(self.path)
                if not parsed.path.startswith("/api/"):
                    self._json(404, {"error": f"no such route: {parsed.path}"})
                    return
                if not self._authorized(parsed):
                    self._json(401, {"error": "unauthorized"})
                    return
                if parsed.path == "/api/extra/version":
                    self._json(200, {
                        "result": "RedrawHarness",
                        "version": slot.version,
                        "slot": SLOT_NAME,
                    })
                    return
                self._json(404, {"error": f"no such route: {parsed.path}"})

            def do_POST(self):  # noqa: N802
                parsed = urlparse(self.path)
                if not parsed.path.startswith("/api/"):
                    self._json(404, {"error": f"no such route: {parsed.path}"})
                    return
                if not self._authorized(parsed):
                    self._json(401, {"error": "unauthorized"})
                    return
                if parsed.path != "/api/redraw":
                    self._json(404, {"error": f"no such route: {parsed.path}"})
                    return
                self._redraw()

            # -- the job ----------------------------------------------------

            def _redraw(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    self._json(400, {"error": "missing multipart body"})
                    return
                if length > MAX_UPLOAD_BYTES:
                    self._json(413, {"error": "upload too large"})
                    return
                body = self.rfile.read(length)
                content_type = self.headers.get("Content-Type", "")
                if "multipart/form-data" not in content_type:
                    self._json(400, {
                        "error": "Content-Type must be multipart/form-data "
                                 "with 'image' and 'mask' fields"
                    })
                    return
                fields = _parse_multipart(body, content_type)
                if "image" not in fields or "mask" not in fields:
                    self._json(400, {
                        "error": "multipart body must contain 'image' and 'mask'"
                    })
                    return
                try:
                    with Image.open(io.BytesIO(fields["image"])) as im:
                        im.load()
                        original = canonicalize(im)
                    mask = _mask_from_bytes(fields["mask"], "mask field")
                    context_px = int(
                        fields.get("context_px", b"").decode() or slot.context_px
                    )
                    margin_px = int(
                        fields.get("margin_px", b"").decode() or slot.margin_px
                    )
                    feather_px = float(
                        fields.get("feather_px", b"").decode() or slot.feather_px
                    )
                except (MaskError, ValueError, OSError) as exc:
                    self._json(400, {"error": f"bad image/mask: {exc}"})
                    return

                try:
                    result, _report = repair_image(
                        original,
                        mask,
                        slot.endpoint,
                        context_px=context_px,
                        margin_px=margin_px,
                        feather_px=feather_px,
                    )
                except PreservationError as exc:
                    self._json(422, {"error": str(exc)})
                    return
                except (PipelineError, MaskError, ValueError) as exc:
                    self._json(400, {"error": str(exc)})
                    return
                except EndpointError as exc:
                    self._json(502, {
                        "error": f"{type(exc).__name__}: {exc}"
                    })
                    return
                except Exception as exc:  # noqa: BLE001 — last-resort guard
                    self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
                    return

                buffer = io.BytesIO()
                result.save(buffer, format="PNG")
                self._send(200, buffer.getvalue(), "image/png")

        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="redraw-slot",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._httpd = None
        self._thread = None

    def __enter__(self) -> "RedrawSlot":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


# --------------------------------------------------------------------------
# convenience entry point (owner names host/port/token/backend)
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="python -m redraw_harness.server",
        description="Run the redraw integration slot (Translator-shaped HTTP "
                    "API). Defaults bind localhost on port 5010 (D-6); "
                    "--config reads the slot block from a config file "
                    "(flag > file > default).",
    )
    parser.add_argument("--config", type=Path, default=None,
                        help="JSON config file; reads the slot block "
                             "(host/port/token, D-6)")
    parser.add_argument("--url", default="http://127.0.0.1:5001",
                        help="inpaint backend base URL (default: %(default)s)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5010,
                        help="slot port (D-6 default: %(default)s; "
                             "0 = ephemeral for dry runs)")
    parser.add_argument("--token", default=None,
                        help="optional shared secret (X-Redraw-Token)")
    parser.add_argument("--cors-origin", action="append", default=None,
                        metavar="ORIGIN",
                        help="allow this exact browser origin (repeatable); "
                             "default: '*' (token-gated, no credentials)")
    parser.add_argument("--context-px", type=int, default=64)
    parser.add_argument("--margin-px", type=int, default=0)
    parser.add_argument("--feather-px", type=float, default=0.0)
    if not any(a in ("-h", "--help") for a in argv):
        pre = argparse.ArgumentParser(add_help=False)
        pre.add_argument("--config", type=Path, default=None)
        try:
            pre_args, _ = pre.parse_known_args(argv)
        except SystemExit as exc:  # --config without a value
            return int(exc.code or 2)
        if pre_args.config is not None:
            try:
                parser.set_defaults(**load_slot_defaults(pre_args.config))
            except ConfigError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    args = parser.parse_args(argv)

    slot = RedrawSlot(
        KoboldCppInpaint(args.url, timeout_s=120.0),
        host=args.host,
        port=args.port,
        token=args.token,
        cors_origins=args.cors_origin or (),
        context_px=args.context_px,
        margin_px=args.margin_px,
        feather_px=args.feather_px,
    )
    slot.start()
    print(f"RedrawHarness slot listening on {slot.base_url} "
          f"(slot={SLOT_NAME}, version={VERSION}, "
          f"token={'set' if args.token else 'none'})")
    if not args.token and not _loopback_bind(args.host):
        print("  WARNING: no --token set while bound to a non-loopback "
              f"address ({args.host}) — every /api/* request is "
              "unauthenticated. Set --token before exposing this "
              "through a tunnel.", file=sys.stderr)
    print("health: GET /api/extra/version   redraw: POST /api/redraw")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        slot.stop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
