"""Local review app (CP-7): browser UI over :class:`ReviewSession`.

House pattern (magnet-excavator): a stdlib ``http.server`` bound to
``127.0.0.1`` serving one HTML page — no new dependencies (D-1), no
display needed, and the drawing tools are server-side
:mod:`redraw_harness.masktools` calls so tests cover the real logic.

    redraw-review <in_dir> -o <out_dir> [--vision-url …] [--url …]
    python -m redraw_harness.app <in_dir> -o <out_dir> [--no-browser]

Pages open one by one: original ↔ result, flag ok/wrong, draw/erase the
mask (brush with size control, lasso), auto-mask from vision, "Run page"
with a prompt, "Run all" through the batch CLI.
"""

from __future__ import annotations

import argparse
import json
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import cli
from .review import ReviewSession, SessionBusy, SessionError

__all__ = ["ReviewHandler", "create_server", "main"]

MAX_BODY = 1_000_000  # 1 MB — strokes are tiny; anything bigger is wrong


def _html() -> bytes:
    return (Path(__file__).parent / "review.html").read_bytes()


def _json_bytes(payload) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class ReviewHandler(BaseHTTPRequestHandler):
    """Routes → session calls. The session is injected via the server."""

    server_version = "RedrawReview/0.1.0"
    protocol_version = "HTTP/1.1"

    @property
    def session(self) -> ReviewSession:
        return self.server.session  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep the console for the app UX
        pass

    # ------------------------------------------------------------ helpers

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, payload) -> None:
        self._send(code, _json_bytes(payload), "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise SessionError("request body too large", http=413)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SessionError(f"invalid JSON body: {exc}") from None
        if not isinstance(data, dict):
            raise SessionError("JSON body must be an object")
        return data

    @staticmethod
    def _int(query: dict, key: str, default: int | None = None) -> int:
        value = query.get(key, [None])[0]
        if value is None:
            if default is None:
                raise SessionError(f"missing {key!r} parameter")
            return default
        try:
            return int(value)
        except ValueError:
            raise SessionError(f"{key!r} must be an integer") from None

    def _guard(self, fn, *args, **kwargs):
        """Run a session call; map errors to HTTP responses."""
        try:
            return fn(*args, **kwargs)
        except SessionBusy as exc:
            self._send_json(409, {"error": str(exc)})
        except SessionError as exc:
            self._send_json(exc.http, {"error": str(exc)})
        except Exception as exc:  # pragma: no cover — defensive
            self._send_json(500, {"error": f"{type(exc).__name__}: {exc}"})
        return None

    # ------------------------------------------------------------ verbs

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._send(200, _html(), "text/html; charset=utf-8")
            elif parsed.path == "/health":
                self._send_json(200, {"result": "RedrawReview",
                                      "version": "0.1.0"})
            elif parsed.path == "/api/state":
                self._send_json(200, self.session.state())
            elif parsed.path == "/api/page":
                i = self._int(query, "i")
                payload = self._guard(self.session.page_detail, i)
                if payload is not None:
                    self._send_json(200, payload)
            elif parsed.path == "/api/run/status":
                self._send_json(200, self.session.run_status())
            elif parsed.path == "/img/source":
                i = self._int(query, "i")
                result = self._guard(self.session.source_bytes, i)
                if result is not None:
                    data, ctype = result
                    self._send(200, data, ctype)
            elif parsed.path == "/img/result":
                i = self._int(query, "i")
                data = self._guard(self.session.result_bytes, i)
                if data is not None:
                    self._send(200, data, "image/png")
            elif parsed.path == "/img/mask":
                i = self._int(query, "i")
                data = self._guard(self.session.mask_png, i)
                if data is not None:
                    self._send(200, data, "image/png")
            else:
                self._send_json(404, {"error": "not found"})
        except SessionError as exc:
            self._send_json(exc.http, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            body = self._body()
            if parsed.path == "/api/select":
                payload = self._guard(self.session.select,
                                      int(body.get("i", -1)))
            elif parsed.path == "/api/flag":
                payload = self._guard(
                    self.session.set_flag, int(body.get("i", -1)),
                    body.get("flag"))
            elif parsed.path == "/api/mask/op":
                payload = self._guard(
                    self.session.mask_op, int(body.get("i", -1)),
                    body.get("tool"), body.get("points") or [],
                    float(body.get("radius", 12)))
            elif parsed.path == "/api/mask/undo":
                payload = self._guard(self.session.mask_undo,
                                      int(body.get("i", -1)))
            elif parsed.path == "/api/mask/reset":
                payload = self._guard(self.session.mask_reset,
                                      int(body.get("i", -1)))
            elif parsed.path == "/api/mask/save":
                payload = self._guard(self.session.save_mask,
                                      int(body.get("i", -1)))
            elif parsed.path == "/api/automask":
                payload = self._guard(self.session.automask,
                                      int(body.get("i", -1)))
            elif parsed.path == "/api/run/page":
                payload = self._guard(
                    self.session.run_page, int(body.get("i", -1)),
                    body.get("prompt"))
            elif parsed.path == "/api/run/all":
                payload = self._guard(self.session.start_run_all)
            else:
                self._send_json(404, {"error": "not found"})
                return
            if payload is not None:
                self._send_json(200, payload)
        except (TypeError, ValueError):
            self._send_json(400, {"error": "bad request body"})
        except SessionError as exc:
            self._send_json(exc.http, {"error": str(exc)})


def create_server(session: ReviewSession, host: str = "127.0.0.1",
                  port: int = 0) -> ThreadingHTTPServer:
    """Bind the review app (port 0 = ephemeral, used by tests)."""
    server = ThreadingHTTPServer((host, port), ReviewHandler)
    server.session = session  # type: ignore[attr-defined]
    return server


def build_app_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="redraw-review",
        description="Review auto-repaired pages side by side with the "
                    "originals; flag, redraw the mask (brush/lasso), "
                    "auto-mask, and re-run — locally in your browser.",
        parents=[cli.build_parser(add_help=False)],
    )
    parser.add_argument("--host", default="127.0.0.1",
                        help="bind address (default: %(default)s, local only)")
    parser.add_argument("--port", type=int, default=5011,
                        help="app port (default: %(default)s; 0 = ephemeral)")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open the browser automatically")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser, config_error = cli.configured_parser(argv, build_app_parser())
    if config_error is not None:
        return config_error
    args = parser.parse_args(argv)
    if not args.in_dir.is_dir():
        print(f"error: input folder not found: {args.in_dir}",
              file=sys.stderr)
        return 2
    if not cli._discover_images(args.in_dir):
        print(f"error: no images in {args.in_dir}", file=sys.stderr)
        return 2

    session = ReviewSession(args, parser)
    server = create_server(session, host=args.host, port=args.port)
    host, port = server.server_address[:2]
    url = f"http://{host}:{port}/"
    print(f"RedrawReview on {url}")
    print(f"pages: {len(session.images)} from {args.in_dir}  "
          f"(out: {args.out_dir})")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:  # pragma: no cover — headless environments
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
