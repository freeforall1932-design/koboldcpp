"""Scriptable local HTTP server for adapter/scheduler tests.

A ``FakeServer`` wraps ``http.server.ThreadingHTTPServer`` on an ephemeral
localhost port. The caller supplies a handler ``(method, path, body, headers)
-> (status, content_type, body_bytes)`` (or a callable returning that) and can
read back every request the adapters made — no network, no model, no GPU.

Usage::

    def handler(method, path, body, headers):
        return 200, "application/json", b'{"images": []}'

    with FakeServer(handler) as srv:
        adapter = KoboldCppInpaint(srv.base_url)
        ...

To simulate an unavailable endpoint, use ``closed_port()`` instead of a
server; to simulate a slow one, ``time.sleep()`` inside the handler.
"""

from __future__ import annotations

import socket
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

__all__ = ["FakeRequest", "FakeServer", "closed_port"]

Handler = Callable[[str, str, bytes, dict[str, str]], tuple[int, str, bytes]]


@dataclass
class FakeRequest:
    method: str
    path: str
    body: bytes
    headers: dict[str, str] = field(default_factory=dict)

    def json(self):
        import json

        return json.loads(self.body)


def closed_port() -> int:
    """A localhost port that nothing listens on (for connection-refused)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeServer:
    """Context-managed threaded HTTP server driven by ``handler``."""

    def __init__(self, handler: Handler):
        self.handler = handler
        self.requests: list[FakeRequest] = []
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence stderr
                pass

            def _dispatch(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                request = FakeRequest(
                    method=self.command,
                    path=self.path,
                    body=body,
                    headers={k: v for k, v in self.headers.items()},
                )
                with outer._lock:
                    outer.requests.append(request)
                status, content_type, payload = outer.handler(
                    request.method, request.path, request.body, request.headers
                )
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802
                self._dispatch()

            def do_POST(self):  # noqa: N802
                self._dispatch()

            def do_PUT(self):  # noqa: N802
                self._dispatch()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="fake-server", daemon=True
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def paths(self) -> list[str]:
        with self._lock:
            return [r.path for r in self.requests]

    def __enter__(self) -> "FakeServer":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
