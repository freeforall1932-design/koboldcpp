#!/usr/bin/env python3
"""Focused, offline regressions for the core security fixes."""

import ast
import gzip
import http.server
import importlib.util
import io
import json
import os
import random
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zlib
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kcpp_agent  # noqa: E402


def core_namespace():
    """Load the small, side-effect-free core helpers without starting KoboldCpp."""
    tree = ast.parse((ROOT / "koboldcpp.py").read_text(encoding="utf-8"))
    names = {
        "RequestBodyEncodingError", "RequestBodyTooLargeError",
        "read_chunked_body", "read_request_body", "decode_request_body", "header_password_matches", "cors_origin_allowed",
        "_http_origin", "OriginBoundRequestRedirect", "open_url_request", "_request_ssl_context",
        "resolve_huggingface_xet_url", "_websearch_url", "_websearch_fetch",
    }
    nodes = [node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names]
    namespace = {
        "os": os, "re": re, "random": random, "socket": socket, "ssl": ssl,
        "urllib": urllib, "zlib": zlib, "nocertify": False,
        "args": SimpleNamespace(nocertify=False), "utfprint": lambda *args: None,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "koboldcpp.py", "exec"), namespace)
    return namespace


class CoreHelperTests(unittest.TestCase):
    def setUp(self):
        self.core = core_namespace()

    def test_password_matrix_fails_closed_for_configured_credentials(self):
        matches = self.core["header_password_matches"]
        self.assertTrue(matches({}, "", None))
        # An admin-only password does not change public generation/API mode.
        self.assertTrue(matches({}, "", "admin"))
        self.assertTrue(matches({"Authorization": "Bearer wrong"}, "", "admin"))
        self.assertTrue(matches({"Authorization": "Bearer admin"}, "", "admin"))
        self.assertFalse(matches({}, "", None, require_auth=True))
        self.assertFalse(matches({}, "", "admin", require_auth=True))
        self.assertTrue(matches({"Authorization": "Bearer api"}, "", "api", require_auth=True))

    def test_chunked_body_is_bounded_and_validates_framing(self):
        read = self.core["read_chunked_body"]
        too_large = self.core["RequestBodyTooLargeError"]
        invalid = self.core["RequestBodyEncodingError"]
        self.assertEqual(read(io.BytesIO(b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"), 100), b"Wikipedia")
        with self.assertRaises(too_large):
            read(io.BytesIO(b"4\r\nWiki\r\n0\r\n\r\n"), 3)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"-1\r\n"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"a" * 9000 + b"\r\n"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"5\r\nabc"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"4\nWiki\r\n0\r\n\r\n"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"+4\r\nWiki\r\n0\r\n\r\n"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"4 \r\nWiki\r\n0\r\n\r\n"), 100)
        with self.assertRaises(invalid):
            read(io.BytesIO(b"0\r\n \r\n"), 100)

    def test_content_length_and_chunked_limits_are_independent(self):
        read_request = self.core["read_request_body"]
        too_large = self.core["RequestBodyTooLargeError"]
        headers = Message()
        headers["Content-Length"] = "5"
        self.assertEqual(
            read_request(io.BytesIO(b"12345"), headers, max_size=10,
                         chunked_max_size=3), b"12345")
        headers = Message()
        headers["Transfer-Encoding"] = "chunked"
        with self.assertRaises(too_large):
            read_request(io.BytesIO(b"5\r\n12345\r\n0\r\n\r\n"), headers,
                         max_size=10, chunked_max_size=3)

    def test_origin_bound_redirect_drops_auth_and_preserves_tls_opt_out(self):
        received = []

        class Sink(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                received.append({key.lower(): value for key, value in self.headers.items()})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

        sink = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        sink_thread = threading.Thread(target=sink.serve_forever, daemon=True)
        sink_thread.start()
        self.addCleanup(sink.server_close)
        self.addCleanup(sink.shutdown)
        sink_base = f"http://127.0.0.1:{sink.server_address[1]}"

        class Initial(Sink):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", sink_base + "/next")
                self.end_headers()

        initial = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Initial)
        initial_thread = threading.Thread(target=initial.serve_forever, daemon=True)
        initial_thread.start()
        self.addCleanup(initial.server_close)
        self.addCleanup(initial.shutdown)
        initial_base = f"http://127.0.0.1:{initial.server_address[1]}"
        request = urllib.request.Request(
            initial_base + "/start",
            headers={"Authorization": "Bearer secret", "apikey": "secret", "genkey": "secret"})
        with self.core["open_url_request"](request, timeout=5) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(len(received), 1)
        self.assertNotIn("Authorization", received[0])
        self.assertNotIn("apikey", received[0])
        self.assertNotIn("genkey", received[0])

        # Explicit insecure mode selects only the unverified TLS context; the
        # opener still uses the origin-bound redirect policy.
        insecure = ssl._create_unverified_context()
        opener = urllib.request.build_opener(
            self.core["OriginBoundRequestRedirect"](),
            urllib.request.HTTPSHandler(context=insecure))
        https = next(handler for handler in opener.handlers
                     if isinstance(handler, urllib.request.HTTPSHandler))
        self.assertEqual(https._context.verify_mode, ssl.CERT_NONE)

    def test_websearch_redirects_use_absolute_urls_and_verified_tls(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers.get_content_type.return_value = "text/plain"
        response.headers.get_content_charset.return_value = "utf-8"
        response.read.return_value = b"ok"
        opener = mock.Mock()
        opener.open.return_value = response
        validate_url = mock.Mock(side_effect=lambda value: value)
        with mock.patch.dict(self.core, {"_websearch_url": validate_url}), \
                mock.patch.object(urllib.request, "build_opener", return_value=opener) as build:
            text, content_type = self.core["_websearch_fetch"](
                "https://example.com/a/start")
        self.assertEqual((text, content_type), ("ok", "text/plain"))
        handlers = build.call_args.args
        redirect_handler = next(h for h in handlers
                                if isinstance(h, urllib.request.HTTPRedirectHandler))
        with mock.patch.dict(self.core, {"_websearch_url": validate_url}):
            redirected = redirect_handler.redirect_request(
                urllib.request.Request("https://example.com/a/start"), None, 302, "Found", {},
                "../next")
        self.assertEqual(redirected.full_url, "https://example.com/next")
        validate_url.assert_any_call("https://example.com/next")
        https_handler = next(h for h in handlers
                             if isinstance(h, urllib.request.HTTPSHandler))
        self.assertEqual(https_handler._context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(https_handler._context.check_hostname)

    def test_cors_requires_same_origin_or_explicit_allowlist(self):
        allowed = self.core["cors_origin_allowed"]
        self.assertTrue(allowed("http://localhost:5001", "localhost:5001"))
        self.assertFalse(allowed("https://attacker.example", "localhost:5001"))
        self.assertTrue(allowed("https://extension.example", "localhost:5001",
                                ["https://extension.example"], request_scheme="http"))
        self.assertFalse(allowed("http://localhost:5001\r\nX-Evil: yes", "localhost:5001"))
        self.assertFalse(allowed("http://localhost:443", "localhost:443", request_scheme="https"))
        self.assertFalse(allowed("http://localhost:5001", "localhost", request_scheme="http"))
        self.assertTrue(allowed("http://localhost", "localhost", request_scheme="http"))
        self.assertTrue(allowed("https://localhost:443", "localhost:443", request_scheme="https"))
        self.assertFalse(allowed("https://evil.example", "allowed.example@evil.example"))
        self.assertFalse(allowed("https://localhost\t", "localhost", request_scheme="https"))
        self.assertFalse(allowed("https://localhost?", "localhost", request_scheme="https"))
        self.assertFalse(allowed("https://localhost:", "localhost", request_scheme="https"))
        self.assertTrue(allowed("https://extension.example", "localhost:5001",
                                "https://extension.example", request_scheme="http"))

    def test_empty_body_with_content_encoding_is_handled(self):
        decode = self.core["decode_request_body"]
        self.assertEqual(decode(None, "", 100), b"")
        with self.assertRaises(self.core["RequestBodyEncodingError"]):
            decode(None, "gzip", 100)

    def test_url_opener_rejects_non_http_and_embedded_credentials(self):
        open_url = self.core["open_url_request"]
        for url in ("file:///etc/passwd", "ftp://example.com/data",
                    "http://user:secret@example.com/api", "http://example.com:bad",
                    "http://example.com:", "http://example.com\\@evil.example"):
            with self.assertRaises(ValueError):
                open_url(urllib.request.Request(url), timeout=1)
        handler = self.core["OriginBoundRequestRedirect"]()
        self.assertIsNone(handler.redirect_request(
            urllib.request.Request("http://example.com/start"), None, 302, "Found", {},
            "ftp://example.com/data"))
        redirected = handler.redirect_request(
            urllib.request.Request("http://example.com/start", headers={
                "Authorization": "Bearer secret", "Cookie": "session=secret",
                "Content-Length": "100", "X-Custom": "secret", "User-Agent": "test"}),
            None, 302, "Found", {}, "http://other.example/final")
        self.assertIsNotNone(redirected)
        self.assertEqual(redirected.headers, {"User-agent": "test"})
        self.assertEqual(redirected.unredirected_hdrs, {})

        self.core["args"] = SimpleNamespace(nocertify=False)
        self.core["nocertify"] = False
        verified = self.core["_request_ssl_context"]()
        self.assertEqual(verified.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(verified.check_hostname)
        self.core["args"] = SimpleNamespace(nocertify=True)
        insecure = self.core["_request_ssl_context"]()
        self.assertEqual(insecure.verify_mode, ssl.CERT_NONE)

    def test_huggingface_failure_never_downgrades_tls(self):
        url = "https://huggingface.co/example/resolve/main/model.gguf"
        opened = mock.Mock(side_effect=ssl.SSLError("bad certificate"))
        with mock.patch.dict(self.core, {"open_url_request": opened}):
            result = self.core["resolve_huggingface_xet_url"](url)
        self.assertEqual(result, url)
        self.assertGreater(opened.call_count, 0)
        for call in opened.call_args_list:
            context = call.kwargs.get("ssl_context")
            self.assertIsNotNone(context)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)

    def test_huggingface_insecure_mode_is_explicit(self):
        url = "https://huggingface.co/example/resolve/main/model.gguf"
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = "https://xet-bridge.example/model.gguf"
        self.core["nocertify"] = True
        self.core["args"] = SimpleNamespace(nocertify=True)
        opened = mock.Mock(return_value=response)
        with mock.patch.dict(self.core, {"open_url_request": opened}):
            result = self.core["resolve_huggingface_xet_url"](url)
        self.assertIn("xet-bridge", result)
        context = opened.call_args.kwargs["ssl_context"]
        self.assertEqual(context.verify_mode, ssl.CERT_NONE)


class WorkerCleanupTests(unittest.TestCase):
    def test_on_ready_error_closes_workers(self):
        tree = ast.parse((ROOT / "koboldcpp.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body
                    if isinstance(n, ast.FunctionDef) and n.name == "RunServerMultiThreaded")
        namespace = {
            "socket": socket, "ssl": ssl, "http": http, "threading": threading,
            "time": time, "sys": sys,
            "args": SimpleNamespace(ssl=None, routermode=False),
            "sslvalid": False, "exitcounter": 0, "num_server_threads": 2,
            "is_port_in_use": lambda port: False,
            "is_ipv6_supported": lambda: False,
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        namespace["server_handler"] = lambda addr, port: Handler
        exec(compile(ast.Module(body=[node], type_ignores=[]),
                     "koboldcpp.py", "exec"), namespace)
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()

        def broken_ready():
            raise RuntimeError("injected readiness failure")

        with self.assertRaisesRegex(RuntimeError, "injected readiness failure"):
            namespace["RunServerMultiThreaded"](
                "127.0.0.1", port, namespace["server_handler"], broken_ready)
        stopped = False
        for _ in range(20):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                    pass
            except OSError:
                stopped = True
                break
            time.sleep(0.05)
        self.assertTrue(stopped, "worker listener survived an on_ready exception")


class CoreHTTPTests(unittest.TestCase):
    """Loopback tests for the real core handler with mocked runtime state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kcpp_http_test_")
        self.addCleanup(self.tmp.cleanup)
        spec = importlib.util.spec_from_file_location(
            "koboldcpp_http_regression", ROOT / "koboldcpp.py")
        self.core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.core)
        self.saved = {name: getattr(self.core, name)
                      for name in ("args", "password", "global_memory", "showdebug")}
        self.addCleanup(self._restore_core)
        Path(self.tmp.name, "model.kcpps").write_text("{}", encoding="utf-8")
        self.core.args = SimpleNamespace(
            admin=True, admindir=self.tmp.name, adminpassword="admin",
            password="", cors_origin=[], maxrequestsize=1)
        self.core.password = ""
        # The admin route is short-circuited when no manager state exists; the
        # list-options and secure-endpoint routes still exercise real auth code.
        self.core.global_memory = None
        self.core.showdebug = False
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), self.core.KcppServerRequestHandler)
        self.server.RequestHandlerClass = self.core.KcppServerRequestHandler(
            "127.0.0.1", self.server.server_address[1])
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _restore_core(self):
        for name, value in self.saved.items():
            setattr(self.core, name, value)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, path, headers=None):
        request = urllib.request.Request(self.base + path, headers=headers or {})
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def post(self, path, headers=None, body=b"{}"):
        request = urllib.request.Request(
            self.base + path, data=body, method="POST", headers=headers or {})
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def raw(self, payload):
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)

    def test_http_admin_auth_and_cors(self):
        status, _headers, body = self.request("/api/admin/list_options")
        self.assertEqual((status, json.loads(body)), (200, []))
        status, _headers, body = self.request(
            "/api/admin/list_options", {"Authorization": "Bearer wrong"})
        self.assertEqual((status, json.loads(body)), (200, []))
        status, _headers, body = self.request(
            "/api/admin/list_options", {"Authorization": "Bearer admin"})
        self.assertEqual(status, 200)
        self.assertIn("model.kcpps", json.loads(body))

        origin = self.base
        status, headers, _body = self.request(
            "/api/admin/list_options", {"Origin": origin})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), origin)
        self.assertEqual(headers.get("access-control-allow-credentials"), "true")
        _status, headers, _body = self.request(
            "/api/admin/list_options", {"Origin": "https://attacker.example"})
        self.assertIsNone(headers.get("access-control-allow-origin"))

        self.core.args.cors_origin = ["https://extension.example"]
        _status, headers, _body = self.request(
            "/api/admin/list_options", {"Origin": "https://extension.example"})
        self.assertEqual(headers.get("access-control-allow-origin"),
                         "https://extension.example")

    def test_http_secure_endpoint_auth_matrix(self):
        def headers(authorization):
            return {} if authorization is None else {"Authorization": authorization}

        def secure_status(authorization):
            status, _headers, _body = self.request(
                "/sdcpp/v1/jobs/nope", headers(authorization))
            return status

        def model_result(authorization):
            status, _headers, body = self.request("/api/v1/model", headers(authorization))
            self.assertEqual(status, 200)
            return json.loads(body)["result"]

        credentials = (None, "Bearer wrong", "Bearer api-secret", "Bearer admin")

        # With both credentials configured, either one authenticates ordinary
        # API calls; missing and incorrect credentials fail closed.
        self.core.password = "api-secret"
        self.core.args.adminpassword = "admin"
        self.assertEqual([secure_status(value) for value in credentials],
                         [401, 401, 404, 404])
        self.assertEqual([model_result(value) == "koboldcpp/protected-model"
                          for value in credentials], [True, True, False, False])

        # Admin password is for admin functions.  It does not silently turn a
        # server with no API password into a password-protected generation API.
        self.core.password = ""
        self.core.args.adminpassword = "admin"
        self.assertEqual([secure_status(value) for value in credentials],
                         [404, 404, 404, 404])
        self.assertTrue(all(model_result(value) != "koboldcpp/protected-model"
                            for value in credentials))

        # With neither credential configured, the existing public mode remains.
        self.core.args.adminpassword = None
        self.assertEqual([secure_status(value) for value in credentials],
                         [404, 404, 404, 404])
        self.assertTrue(all(model_result(value) != "koboldcpp/protected-model"
                            for value in credentials))

    def test_http_privileged_sdcpp_routes_fail_closed(self):
        paths = (
            "/sdcpp/v1/models/load", "/sdcpp/v1/models/unload",
            "/sdcpp/v1/models/refresh", "/sdcpp/v1/jobs/job-1/cancel",
        )
        # An empty API password must not make state-changing routes public,
        # even when an admin password is configured.
        self.core.password = ""
        self.core.args.adminpassword = "admin"
        for path in paths:
            status, _headers, _body = self.post(path)
            self.assertEqual(status, 401, path)
            status, _headers, _body = self.post(
                path, {"Authorization": "Bearer wrong"})
            self.assertEqual(status, 401, path)

        self.core.sdcpp_model_status = lambda: {"state": "ready"}
        self.core.sdcpp_cancel_job = lambda job_id: {"id": job_id, "state": "cancelled"}
        for path in paths:
            headers = {"Authorization": "Bearer admin"}
            status, _headers, _body = self.post(path, headers)
            self.assertEqual(status, 200, path)

    def test_http_body_framing_and_limits(self):
        valid = (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
                 b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                 b"2\r\n{}\r\n0\r\n\r\n")
        self.assertTrue(self.raw(valid).startswith(b"HTTP/1.0 200"))
        invalid = [
            (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
             b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n2\n{}\r\n0\r\n\r\n", b" 400 "),
            (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 2\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: +2\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /api/admin/reload_config HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 1048577\r\nConnection: close\r\n\r\n", b" 413 "),
        ]
        for payload, expected in invalid:
            response = self.raw(payload)
            self.assertIn(expected, response.split(b"\r\n", 1)[0], response[:300])


class ProxyHTTPTests(unittest.TestCase):
    """The router proxy must use the same strict framing as the worker."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "koboldcpp_proxy_regression", ROOT / "koboldcpp.py")
        self.core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.core)
        self.saved = {name: getattr(self.core, name)
                      for name in ("args", "global_memory", "showdebug")}
        self.addCleanup(self._restore_core)
        self.core.args = SimpleNamespace(
            admin=False, admindir=None, adminpassword="admin", password="",
            cors_origin=[], maxrequestsize=1, reqtimeout=2, debugmode=False)
        self.core.global_memory = {"autoswapmode": None}
        self.core.showdebug = False
        self.received = []
        received = self.received

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                received.append({
                    "body": body,
                    "length": self.headers.get("Content-Length"),
                    "transfer_encoding": self.headers.get("Transfer-Encoding"),
                })
                response = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        self.upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        self.proxy = self.core.KcppProxyHttpServer(
            ("127.0.0.1", 0), self.core.KcppProxyHandler,
            self.upstream.server_address[1])
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        self.port = self.proxy.server_address[1]

    def _restore_core(self):
        for name, value in self.saved.items():
            setattr(self.core, name, value)

    def raw(self, payload):
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.settimeout(5)
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks)

    def test_proxy_framing_is_strict_and_chunked_body_is_forwarded(self):
        valid = (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                 b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                 b"2\r\n{}\r\n0\r\n\r\n")
        response = self.raw(valid)
        self.assertTrue(response.startswith(b"HTTP/1.1 200"), response[:300])
        self.assertEqual(len(self.received), 1)
        self.assertEqual(self.received[0]["body"], b"{}")
        self.assertEqual(self.received[0]["length"], "2")
        self.assertIsNone(self.received[0]["transfer_encoding"])

        invalid = [
            (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 2\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: +2\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n{}", b" 400 "),
            (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
             b"Transfer-Encoding: gzip\r\nConnection: close\r\n\r\n", b" 400 "),
            (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
             b"Content-Length: 1048577\r\nConnection: close\r\n\r\n", b" 413 "),
        ]
        for payload, expected in invalid:
            response = self.raw(payload)
            self.assertIn(expected, response.split(b"\r\n", 1)[0], response[:300])
        self.assertEqual(len(self.received), 1)

        compressed = gzip.compress(b"x" * (1024 * 1024 + 1))
        oversized = (b"POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                     + f"Content-Length: {len(compressed)}\r\n".encode()
                     + b"Content-Encoding: gzip\r\nConnection: close\r\n\r\n"
                     + compressed)
        response = self.raw(oversized)
        self.assertIn(b" 413 ", response.split(b"\r\n", 1)[0], response[:300])
        self.assertEqual(len(self.received), 1)


class AgentRedirectTests(unittest.TestCase):
    def test_cross_origin_redirect_drops_api_credentials(self):
        received = []
        initial_headers = []

        class Sink(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                received.append({key.lower(): value for key, value in self.headers.items()})
                body = b'{"data":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class Redirect(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                initial_headers.append(self.headers.get("Authorization"))
                self.send_response(302)
                self.send_header("Location", sink_base + "/final")
                self.end_headers()

        sink = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        sink_base = f"http://127.0.0.1:{sink.server_address[1]}"
        initial = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        initial_base = f"http://127.0.0.1:{initial.server_address[1]}"
        servers = (sink, initial)
        for server in servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        reachable, _detail, _models = kcpp_agent.probe_endpoint(
            initial_base, "redirect-secret", 2)
        self.assertTrue(reachable)
        self.assertEqual(initial_headers, ["Bearer redirect-secret"])
        self.assertEqual(len(received), 1)
        self.assertNotIn("authorization", received[0])

    def test_same_origin_redirect_keeps_api_credentials(self):
        received = []

        class Endpoint(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/v1/models":
                    self.send_response(302)
                    self.send_header("Location", "/final")
                    self.end_headers()
                    return
                received.append({key.lower(): value for key, value in self.headers.items()})
                body = b'{"data":[]}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        reachable, _detail, _models = kcpp_agent.probe_endpoint(base, "same-origin", 2)
        self.assertTrue(reachable)
        self.assertEqual(received[0].get("authorization"), "Bearer same-origin")


class AgentURLTests(unittest.TestCase):
    def test_endpoint_urls_reject_ambiguous_authorities(self):
        invalid = (
            "file:///etc/passwd", "http://user:secret@example.com/v1",
            "http://example.com:", "http://example.com:bad",
            "http://example.com\\@evil.example", "http://example.com/\tbad",
        )
        for value in invalid:
            with self.assertRaises(ValueError, msg=value):
                kcpp_agent.normalize_base_url(value)
            with self.assertRaises(ValueError, msg=value):
                kcpp_agent.normalize_mcp_url(value)
            with self.assertRaises(ValueError, msg=value):
                kcpp_agent.validate_web_url(value)
        self.assertEqual(kcpp_agent.normalize_base_url("http://localhost:5001/v1"),
                         "http://localhost:5001/v1")
        self.assertEqual(kcpp_agent.normalize_mcp_url(
            "http://localhost:5001/mcp?channel=test"),
            "http://localhost:5001/mcp?channel=test")

    def test_api_redirect_rejects_non_http_target(self):
        handler = kcpp_agent._OriginBoundAPIRedirectHandler()
        request = urllib.request.Request(
            "http://example.com/start", headers={"Authorization": "Bearer secret"})
        self.assertIsNone(handler.redirect_request(
            request, None, 302, "Found", {}, "ftp://example.com/data"))
        redirected = handler.redirect_request(
            urllib.request.Request("http://example.com/start", headers={
                "Authorization": "Bearer secret", "Cookie": "session=secret",
                "Content-Length": "100", "X-Custom": "secret", "User-Agent": "test"}),
            None, 302, "Found", {}, "http://other.example/final")
        self.assertIsNotNone(redirected)
        self.assertEqual(redirected.headers, {"User-agent": "test"})
        self.assertEqual(redirected.unredirected_hdrs, {})
        with self.assertRaises(ValueError):
            kcpp_agent._open_api_request(
                urllib.request.Request("file:///etc/passwd"), timeout=1)


class AgentTLSTests(unittest.TestCase):
    def setUp(self):
        self.api_context = kcpp_agent.API_SSL_CONTEXT
        self.web_context = kcpp_agent.WEB_SSL_CONTEXT

    def tearDown(self):
        kcpp_agent.API_SSL_CONTEXT = self.api_context
        kcpp_agent.WEB_SSL_CONTEXT = self.web_context

    def test_api_context_verifies_by_default(self):
        self.assertEqual(kcpp_agent.API_SSL_CONTEXT.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(kcpp_agent.API_SSL_CONTEXT.check_hostname)

    def test_nocertify_is_an_explicit_opt_in_for_api_and_web(self):
        with mock.patch.object(sys, "argv", ["kcpp_agent.py", "--nocertify"]), \
                mock.patch.object(kcpp_agent, "run_agent") as run_agent:
            kcpp_agent.main()
        self.assertEqual(kcpp_agent.API_SSL_CONTEXT.verify_mode, ssl.CERT_NONE)
        self.assertEqual(kcpp_agent.WEB_SSL_CONTEXT.verify_mode, ssl.CERT_NONE)
        run_agent.assert_called_once()


def _extract_handler(relative: str, class_name: str, helper_name: str):
    """AST-load one fork redirect handler + its origin helper (F9 pin).

    The four copies use different class/helper names but must keep the
    same security semantics; extracting them the same way core_namespace()
    does lets one battery pin all four without importing heavy modules.
    """
    tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    names = {class_name, helper_name}
    nodes = [node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.ClassDef))
             and node.name in names]
    found = {node.name for node in nodes}
    if found != names:
        raise AssertionError(f"{relative}: expected {sorted(names)}, "
                             f"found {sorted(found)}")
    namespace = {"urllib": urllib}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), relative, "exec"),
         namespace)
    return namespace[class_name]


class ForkRedirectHandlerPinTests(unittest.TestCase):
    """F9: the origin-bound redirect handler exists in four copies
    (koboldcpp.py, kcpp_agent.py, librarian.py, translate.py) plus the
    sorter's subclass. Individual suites spot-check their own copy; this
    battery pins the shared contract so weakening one copy fails here."""

    def _handlers(self) -> dict[str, type]:
        return {
            "koboldcpp.py": core_namespace()["OriginBoundRequestRedirect"],
            "kcpp_agent.py": kcpp_agent._OriginBoundAPIRedirectHandler,
            "librarian.py": _extract_handler(
                "library-app/librarian.py",
                "_OriginBoundRedirectHandler", "_url_origin"),
            "translate.py": _extract_handler(
                "manga-translator/translate.py",
                "_OriginBoundRedirectHandler", "_http_origin"),
        }

    def _request(self, url="http://api.example/start", **kwargs):
        headers = kwargs.pop("headers", {
            "Authorization": "Bearer secret", "Cookie": "session=secret",
            "X-Api-Key": "secret", "User-Agent": "pin-test",
            "Accept": "application/json"})
        return urllib.request.Request(url, headers=headers, **kwargs)

    def test_non_http_and_credentialed_origins_are_refused(self):
        for name, cls in self._handlers().items():
            handler = cls()
            with self.subTest(handler=name):
                for target in ("ftp://api.example/data",
                               "file:///etc/passwd",
                               "http://user:secret@api.example/final"):
                    self.assertIsNone(handler.redirect_request(
                        self._request(), None, 302, "Found", {}, target))

    def test_same_origin_redirect_keeps_credentials(self):
        for name, cls in self._handlers().items():
            handler = cls()
            with self.subTest(handler=name):
                redirected = handler.redirect_request(
                    self._request(), None, 302, "Found", {},
                    "http://api.example/final")
                self.assertIsNotNone(redirected)
                lowered = {key.lower() for key in redirected.headers}
                self.assertIn("authorization", lowered)
                self.assertIn("cookie", lowered)

    def test_cross_origin_redirect_strips_to_public_headers(self):
        for name, cls in self._handlers().items():
            handler = cls()
            with self.subTest(handler=name):
                redirected = handler.redirect_request(
                    self._request(), None, 302, "Found", {},
                    "http://other.example/final")
                self.assertIsNotNone(redirected)
                for attr in ("headers", "unredirected_hdrs"):
                    kept = {key.lower()
                            for key in getattr(redirected, attr)}
                    self.assertTrue(
                        kept <= {"user-agent", "accept", "accept-encoding"},
                        f"{attr} leaked {kept}")
                self.assertIn("user-agent",
                              {key.lower() for key in redirected.headers})

    def test_cross_origin_body_bearing_redirect_is_refused(self):
        # 307/308 preserve the body in urllib; forwarding prompts or
        # payloads to another origin must be refused, not stripped.
        # Refusal may be by returning None (handler check) or by HTTPError
        # (older Pythons raise from super().redirect_request for 307
        # before the handler's own body check runs) — either way, never
        # a forwardable body-carrying Request to another origin.
        for name, cls in self._handlers().items():
            handler = cls()
            with self.subTest(handler=name):
                request = self._request(data=b'{"prompt": "secret"}')
                try:
                    redirected = handler.redirect_request(
                        request, None, 307, "Temporary Redirect", {},
                        "http://other.example/final")
                except urllib.error.HTTPError:
                    redirected = None
                self.assertIsNone(redirected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
