#!/usr/bin/env python3
"""Offline tests for manga-translator's webui.py + translate.py.

No network, no model: two local ThreadingHTTPServers mock the endpoints
  GET  /api/extra/version    -> capability JSON (probe target)
  POST /v1/chat/completions  -> canned page JSON (vision slot) or a JSON array
                                of translations (staff slot)
Exercised against temp-dir fixtures (library + index.json, uploaded images/PDFs,
fake pdftotext / pdftoppm shims standing in for poppler):

  * slot separation — librarian is SEARCH ONLY (refuses /api/start and
    /api/library/translate with 400 + hint), translator owns the jobs
  * same-origin/allowlisted CORS + OPTIONS preflight -> 204
  * --token auth matrix (X-Translator-Token header / ?token= / 401s / page open)
  * GET /api/extra/version — instant KoboldCpp-compatible health route
  * raw application/json AND multipart json= bodies on /api/library/translate
    (nh-dw-2.0 issue #62 contract) incl. whole-series scope + sidecars
  * upload -> job -> status -> file-download flow (image, text-layer PDF,
    scanned PDF), staff second pass, think flag, Pillow-missing fallbacks

Run:  python3 manga-translator/tests/test_webui.py
Pillow enables the rendered-output assertions; without it those tests skip
cleanly (the txt/json paths still run).
"""
import argparse
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webui   # noqa: E402
import translate as T  # noqa: E402

try:
    from PIL import Image
    HAVE_PIL = True
except Exception:  # pragma: no cover
    HAVE_PIL = False


# --------------------------------------------------------------------------- #
# mock endpoints (vision slot 1 + optional staff slot 2)
# --------------------------------------------------------------------------- #

VISION_PAGE = {
    "language": "ja",
    "segments": [
        {"kind": "dialogue", "speaker": "Yuki", "original": "こんにちは", "translation": "Hello"},
        {"kind": "sfx", "speaker": None, "original": "ドキドキ", "translation": "ba-dump"},
    ],
    "reading_note": "right-to-left",
}
VISION_REPLY = "<think>Looking at the page…</think>\n" + json.dumps(VISION_PAGE, ensure_ascii=False)
BAD_REPLY = "I looked at the page but here is no JSON for you, sorry."
PDF_TEXT = "Page one has plenty of printable text here.\fPage two also carries words."


class MockEndpoint(BaseHTTPRequestHandler):
    """Canned KoboldCpp. log entries: {kind, text, payload} per chat request."""
    mode = "ok"          # ok | badjson | linewise | http500
    log = []
    hits = []

    def log_message(self, fmt, *args):
        pass

    @classmethod
    def reset(cls):
        cls.mode, cls.log, cls.hits = "ok", [], []

    @classmethod
    def start(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), cls)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def stop(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _send(self, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        type(self).hits.append(("GET", self.path))
        if self.path == "/api/extra/version":
            self._send({"result": "KoboldCpp", "version": "mock-1",
                        "llm": True, "vision": True, "embeddings": False})
        else:
            self.send_error(404)

    def do_POST(self):
        type(self).hits.append(("POST", self.path))
        n = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        content = payload["messages"][-1]["content"]
        if isinstance(content, list):                      # vision call (image parts)
            text = next(p["text"] for p in content if p["type"] == "text")
            self.log.append({"kind": "vision", "text": text, "payload": payload})
            reply = BAD_REPLY if self.mode == "badjson" else VISION_REPLY
        else:                                              # staff text call
            text = content
            self.log.append({"kind": "staff", "text": text, "payload": payload})
            if self.mode == "linewise":
                reply = "staff line translation"
            else:
                try:                                       # same-length array reply
                    originals = json.loads(text[text.index("["):text.rindex("]") + 1])
                    reply = json.dumps([f"[staff] {o}" for o in originals],
                                       ensure_ascii=False)
                except Exception:
                    reply = BAD_REPLY
        if self.mode == "http500":
            self.send_error(500)
            return
        self._send({"choices": [{"message": {"content": reply}}]})


class MockVision(MockEndpoint):
    log = []
    mode = "ok"


class MockStaff(MockEndpoint):
    log = []
    mode = "ok"


# --------------------------------------------------------------------------- #
# webui harness: in-process server on an ephemeral port, isolated config
# --------------------------------------------------------------------------- #

class WebUI:
    def __init__(self, librarian=False, token=None, url="DEFER"):
        self.tmp = tempfile.TemporaryDirectory(prefix="mttest_cfg_")
        webui.CONFIG_FILE = Path(self.tmp.name) / "webui_config.json"  # test isolation
        if url == "DEFER":
            url = MockVision.base
        # Give each test server its own startup-owned runtime state.
        handler = type("WebUITestHandler", (webui.Handler,), {})
        handler.args = argparse.Namespace(port=0, bind="127.0.0.1",
                                          url=url, token=token, librarian=librarian,
                                          allow_any_origin=False)
        handler.library_config = {}
        handler.endpoint = url
        handler.staff_endpoint = None
        handler.allowed_endpoints = {url} if url else set()
        handler.allowed_staff = set()
        handler.allowed_origins = set()
        self.handler = handler
        webui.JOBS.clear()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.port}"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def req(self, method, path, data=None, headers=None):
        r = urllib.request.Request(self.base + path, data=data,
                                   headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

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

    def get_json(self, path):
        s, _, b = self.req("GET", path)
        return s, json.loads(b)

    def post_json(self, path, obj, headers=None):
        return self.req("POST", path, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        {"Content-Type": "application/json", **(headers or {})})

    def post_form(self, path, fields=None, files=()):
        boundary = "----mttestboundary7f3a"
        chunks = []
        for k, v in (fields or {}).items():
            chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"'
                           f"\r\n\r\n{v}\r\n").encode("utf-8"))
        for name, fn, blob in files:
            chunks.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
                           f'; filename="{fn}"\r\n\r\n').encode("utf-8") + blob + b"\r\n")
        body = b"".join(chunks) + f"--{boundary}--\r\n".encode()
        return self.req("POST", path, body,
                        {"Content-Type": f"multipart/form-data; boundary={boundary}"})

    def post_json_dict(self, path, obj, headers=None):
        s, _h, b = self.post_json(path, obj, headers)
        return s, json.loads(b)

    def post_form_dict(self, path, fields=None, files=()):
        s, _h, b = self.post_form(path, fields, files)
        return s, json.loads(b)

    def wait_job(self, jid, timeout=20):
        dl = time.time() + timeout
        while time.time() < dl:
            _, st = self.get_json(f"/api/status?id={jid}")
            if st.get("state") in ("done", "done-errors", "error"):
                return st
            time.sleep(0.05)
        raise AssertionError("job did not finish in time")


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #

LIBRARY_INDEX = {
    "items": {
        "Series X/thumb.jpg": {"kind": "thumb", "title": "Series X",
                               "thumb": "Series X/thumb.jpg",
                               "sidecar_tags": ["wholesome", "vanilla"],
                               "auto_tags": ["white hair"],
                               "nsfw_level": "safe",
                               "samples": ["Series X/samples/p01.jpg"]},
        "Moonlit Garden/thumb.jpg": {"kind": "thumb", "title": "Moonlit Garden",
                                     "thumb": "Moonlit Garden/thumb.jpg",
                                     "sidecar_tags": ["wholesome"], "auto_tags": [],
                                     "nsfw_level": "suggestive", "samples": []},
        "Flat item.jpg": {"kind": "thumb", "title": "Flat item",
                          "thumb": "Flat item.jpg",
                          "sidecar_tags": ["vanilla"], "auto_tags": [],
                          "nsfw_level": "nsfw", "samples": []},
    }
}


def jpeg_bytes(rgb=(250, 200, 120), size=(320, 240)):
    img = Image.new("RGB", size, rgb)
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    return buf.getvalue()


def make_library(root, pil=False):
    """library_dir + index.json fixture; image bytes real (PIL) or dummies."""
    lib = root / "library"
    (lib / "Series X" / "samples").mkdir(parents=True)
    (lib / "Moonlit Garden").mkdir(parents=True)
    img = jpeg_bytes() if pil else b"\xff\xd8 fake-jpeg-bytes"
    (lib / "Series X" / "thumb.jpg").write_bytes(img)
    (lib / "Series X" / "samples" / "p01.jpg").write_bytes(img)
    (lib / "Series X" / "samples" / "p02.jpg").write_bytes(img)
    (lib / "Moonlit Garden" / "thumb.jpg").write_bytes(img)
    (lib / "Flat item.jpg").write_bytes(img)
    (root / "index.json").write_text(json.dumps(LIBRARY_INDEX, ensure_ascii=False),
                                     encoding="utf-8")
    return lib, root / "index.json"


MINIMAL_PDF = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
               b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
               b"3 0 obj<</Type/Page/Parent 2 0 R>>endobj\n"
               b"trailer<</Root 1 0 R>>\n%%EOF\n")


def fake_poppler_shims(bin_dir):
    """Executable pdftotext/pdftoppm shims standing in for poppler-utils."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    pt = bin_dir / "pdftotext"
    # Shebang the interpreter running this suite, not PATH's python3: under a
    # venv/uv/conda python the shims must import the same Pillow the harness
    # gated on (HAVE_PIL), or the fake poppler exits 1 and jobs spuriously fail.
    pt.write_text("#!" + sys.executable + "\nimport sys\nsys.stdout.write(%r)\n" % PDF_TEXT)
    pp = bin_dir / "pdftoppm"
    pp.write_text(
        "#!" + sys.executable + "\n"
        "import sys\n"
        "prefix = sys.argv[-1]\n"
        "from PIL import Image\n"
        "for i in (1, 2):\n"
        "    Image.new('RGB', (600, 800), (240, 240, 250)).save(f'{prefix}-{i}.png')\n")
    for p in (pt, pp):
        p.chmod(0o755)
    return bin_dir


class WebuiBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        MockVision.start()

    @classmethod
    def tearDownClass(cls):
        MockVision.stop()

    def setUp(self):
        MockVision.reset()
        self.ui = WebUI(**getattr(self, "ui_kwargs", {}))
        self.addCleanup(self.ui.close)

    def configure_library(self, ui=None, pil=False):
        """Install a temp library as startup-owned configuration for a test slot."""
        ui = ui or self.ui
        tmp = tempfile.TemporaryDirectory(prefix="mttest_lib_")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.lib_dir, self.index_path = make_library(root, pil=pil)
        ui.handler.library_config = {
            "library_dir": str(self.lib_dir), "index_path": str(self.index_path)}

    def approve_staff(self, endpoint):
        self.ui.handler.staff_endpoint = endpoint
        self.ui.handler.allowed_staff = {endpoint}

    def start_staff(self):
        MockStaff.reset()
        MockStaff.start()
        self.addCleanup(MockStaff.stop)
        self.approve_staff(MockStaff.base)
        return MockStaff

    def patch_path_with_shims(self):
        """Prepend a fake-poppler bin dir to PATH; returns the old value."""
        if not hasattr(self.__class__, "_shim_dir"):
            self.__class__._shim_dir = fake_poppler_shims(
                Path(tempfile.mkdtemp(prefix="mttest_poppler_")))
            self.addClassCleanup(shutil.rmtree, self.__class__._shim_dir, True)
        old = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{self.__class__._shim_dir}{os.pathsep}{old}"
        return old

    def isolated_env(self, **overrides):
        """Snapshot os.environ, apply overrides, restore on cleanup."""
        snap = dict(os.environ)
        self.addCleanup(os.environ.update, snap)
        self.addCleanup(lambda: [os.environ.pop(k) for k in list(os.environ)
                                 if k not in snap])
        os.environ.update(overrides)
        for k in set(snap) - set(overrides):
            os.environ.pop(k, None)


# --------------------------------------------------------------------------- #
# 1. slots, health route, page HTML, misc GETs
# --------------------------------------------------------------------------- #

class TestSlotsAndBasics(WebuiBase):
    def test_version_translator(self):
        s, v = self.ui.get_json("/api/extra/version")
        self.assertEqual(s, 200)
        self.assertEqual(v, {"result": "MangaTranslator", "version": "1.0.0",
                             "slot": "translator"})

    def test_version_librarian_slot_field(self):
        with WebUI(librarian=True) as ui:
            s, v = ui.get_json("/api/extra/version")
        self.assertEqual((s, v["slot"]), (200, "librarian"))

    def test_version_instant_without_endpoint(self):
        """Health route must answer even with no reachable KoboldCpp (no probing)."""
        self.isolated_env(KCPP_AUTODETECT="0")
        os.environ.pop("KCPP_URL", None)
        with WebUI(url=None) as ui:
            s, v = ui.get_json("/api/extra/version")
        self.assertEqual(s, 200)
        self.assertEqual(v["slot"], "translator")

    def test_page_html_translator(self):
        s, _, b = self.ui.req("GET", "/")
        self.assertEqual(s, 200)
        html = b.decode("utf-8")
        self.assertIn("MANGA<b>TRANSLATOR</b>", html)
        self.assertIn("const SLOT='translator'", html)
        self.assertIn('data-v="translator"', html)

    def test_page_html_librarian_search_only(self):
        with WebUI(librarian=True) as ui:
            s, _, b = ui.req("GET", "/")
        html = b.decode("utf-8")
        self.assertEqual(s, 200)
        self.assertIn("const SLOT='librarian'", html)
        self.assertIn("Search-only librarian slot", html)
        self.assertIn("nh-dw-2.0", html)

    def test_unknown_route_404(self):
        s, err = self.ui.get_json("/api/nope")
        self.assertEqual(s, 404)
        self.assertIn("error", err)

    def test_library_route_refused_on_translator_slot(self):
        s, err = self.ui.get_json("/api/library")
        self.assertEqual(s, 400)
        self.assertIn("not in librarian mode", err["error"])

    def test_status_unknown_job_404(self):
        s, err = self.ui.get_json("/api/status?id=zzz")
        self.assertEqual((s, err["error"]), (404, "unknown job"))

    def test_info_reports_mode_endpoint_pillow(self):
        s, info = self.ui.get_json("/api/info")
        self.assertEqual(s, 200)
        self.assertEqual(info["mode"], "translator")
        self.assertEqual(info["endpoint"], MockVision.base)
        self.assertEqual(info["pillow"], HAVE_PIL)

    def test_info_librarian_counts_items(self):
        with WebUI(librarian=True) as ui:
            self.configure_library(ui)
            s, info = ui.get_json("/api/info")
        self.assertEqual(s, 200)
        self.assertEqual(info["library_items"], 3)


# --------------------------------------------------------------------------- #
# 2. CORS + token auth
# --------------------------------------------------------------------------- #

class TestCors(WebuiBase):
    EXT = "chrome-extension://abcdefg"

    def test_preflight_204_with_headers(self):
        self.ui.handler.allowed_origins = {self.EXT}
        s, h, _ = self.ui.req("OPTIONS", "/api/library/translate",
                              headers={"Origin": self.EXT,
                                       "Access-Control-Request-Method": "POST"})
        self.assertEqual(s, 204)
        self.assertEqual(h.get("access-control-allow-origin"), self.EXT)
        self.assertIn("X-Translator-Token", h.get("access-control-allow-headers", ""))
        self.assertIn("POST", h.get("access-control-allow-methods", ""))
        self.assertEqual(h.get("access-control-max-age"), "600")

    def test_origin_echoed_on_json_and_error_responses(self):
        self.ui.handler.allowed_origins = {self.EXT}
        for path in ("/api/extra/version", "/api/nope"):
            s, h, _ = self.ui.req("GET", path, headers={"Origin": self.EXT})
            self.assertEqual(h.get("access-control-allow-origin"), self.EXT, path)

    def test_unlisted_origin_is_not_allowed(self):
        _s, h, _ = self.ui.req("GET", "/api/extra/version", headers={"Origin": self.EXT})
        self.assertIsNone(h.get("access-control-allow-origin"))

    def test_same_origin_is_allowed(self):
        _s, h, _ = self.ui.req("GET", "/api/extra/version", headers={"Origin": self.ui.base})
        self.assertEqual(h.get("access-control-allow-origin"), self.ui.base)

    def test_any_origin_requires_explicit_opt_in(self):
        self.ui.handler.args.allow_any_origin = True
        origin = "https://attacker.example"
        _s, h, _ = self.ui.req("GET", "/api/extra/version", headers={"Origin": origin})
        self.assertEqual(h.get("access-control-allow-origin"), origin)

    def test_no_origin_defaults_to_star(self):
        _, h, _ = self.ui.req("GET", "/api/extra/version")
        self.assertEqual(h.get("access-control-allow-origin"), "*")

    def test_malformed_origins_are_not_reflected(self):
        for origin in ("https://good.example\nX-Evil: yes", "https://good.example?",
                       "https://good.example:", " https://good.example "):
            self.assertFalse(webui.cors_origin_allowed(origin, "localhost:5002"))
        self.assertFalse(webui.cors_origin_allowed(
            "https://good.example\nX-Evil: yes", "localhost:5002", allow_any=True))


class TestTokenAuth(WebuiBase):
    ui_kwargs = {"token": "sekrit"}

    def test_api_requires_token(self):
        s, err = self.ui.get_json("/api/extra/version")
        self.assertEqual(s, 401)
        self.assertIn("X-Translator-Token", err["error"])

    def test_wrong_header_401(self):
        s, _, _ = self.ui.req("GET", "/api/extra/version",
                              headers={"X-Translator-Token": "wrong"})
        self.assertEqual(s, 401)

    def test_header_ok(self):
        s, _, _ = self.ui.req("GET", "/api/extra/version",
                              headers={"X-Translator-Token": "sekrit"})
        self.assertEqual(s, 200)

    def test_query_param_ok(self):
        s, _, _ = self.ui.req("GET", "/api/extra/version?token=sekrit")
        self.assertEqual(s, 200)

    def test_page_itself_reachable_without_token(self):
        s, _, b = self.ui.req("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn(b"MANGA<b>TRANSLATOR</b>", b)


# --------------------------------------------------------------------------- #
# 3. librarian slot refuses all translation endpoints (search-only contract)
# --------------------------------------------------------------------------- #

class TestLibrarianRefusals(WebuiBase):
    ui_kwargs = {"librarian": True}

    REFUSAL = "LIBRARIAN slot (search-only)"

    def test_start_refused_raw_json(self):
        s, err = self.ui.post_json_dict("/api/start", {"to": "en"})
        self.assertEqual(s, 400)
        self.assertIn(self.REFUSAL, err["error"])
        self.assertIn("TRANSLATOR slot", err["error"])

    def test_translate_refused_raw_json(self):
        s, err = self.ui.post_json_dict("/api/library/translate", {"keys": ["k"]})
        self.assertEqual(s, 400)
        self.assertIn(self.REFUSAL, err["error"])

    def test_translate_refused_multipart(self):
        s, err = self.ui.post_form_dict("/api/library/translate",
                                   {"json": json.dumps({"keys": ["k"]})})
        self.assertEqual(s, 400)
        self.assertIn(self.REFUSAL, err["error"])

    def test_start_refused_multipart_upload(self):
        s, err = self.ui.post_form_dict("/api/start", {"to": "en"},
                                   files=[("files", "p.jpg", b"fakeimage")])
        self.assertEqual(s, 400)
        self.assertIn(self.REFUSAL, err["error"])


# --------------------------------------------------------------------------- #
# 4. library read endpoints (search contract for nh-dw-2.0)
# --------------------------------------------------------------------------- #

class TestLibraryRead(WebuiBase):
    ui_kwargs = {"librarian": True}

    def setUp(self):
        super().setUp()
        self.configure_library()

    def test_library_lists_all_items(self):
        s, lib = self.ui.get_json("/api/library")
        self.assertEqual(s, 200)
        self.assertEqual([it["key"] for it in lib["items"]],
                         ["Flat item.jpg", "Moonlit Garden/thumb.jpg", "Series X/thumb.jpg"])
        rec = lib["items"][2]
        self.assertEqual(rec["title"], "Series X")
        self.assertIn("wholesome", rec["tags"])
        self.assertEqual(rec["nsfw"], "safe")
        self.assertFalse(rec["has_translation"])
        self.assertEqual(lib["library_dir"], str(self.lib_dir))

    def test_search_by_title_substring(self):
        _, res = self.ui.get_json("/api/library/search?q=moonlit")
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["items"][0]["title"], "Moonlit Garden")

    def test_search_by_tag_substring(self):
        _, res = self.ui.get_json("/api/library/search?q=wholesome")
        self.assertEqual(res["count"], 2)

    def test_search_tag_exact(self):
        _, res = self.ui.get_json("/api/library/search?tag=vanilla")
        self.assertEqual({it["title"] for it in res["items"]}, {"Series X", "Flat item"})

    def test_search_nsfw_filter(self):
        _, res = self.ui.get_json("/api/library/search?nsfw=nsfw")
        self.assertEqual([it["title"] for it in res["items"]], ["Flat item"])

    def test_search_combined_no_match(self):
        _, res = self.ui.get_json("/api/library/search?q=moonlit&tag=vanilla")
        self.assertEqual(res["count"], 0)

    def test_thumb_returns_exact_bytes(self):
        key = urllib.parse.quote("Series X/thumb.jpg")
        s, h, b = self.ui.req("GET", f"/api/library/thumb?key={key}")
        self.assertEqual(s, 200)
        self.assertEqual(h.get("Content-Type"), "image/jpeg")
        self.assertEqual(b, (self.lib_dir / "Series X" / "thumb.jpg").read_bytes())

    def test_thumb_traversal_safe(self):
        s, _h, _b = self.ui.req("GET", "/api/library/thumb?key=..%2F..%2Findex.json")
        self.assertEqual(s, 404)


# --------------------------------------------------------------------------- #
# 5. upload -> job -> status -> file flow (translator slot)
# --------------------------------------------------------------------------- #

class TestUploadJobs(WebuiBase):
    def upload(self, files, fields=None):
        """POST /api/start; returns (status, parsed_json)."""
        s, _h, b = self.ui.post_form("/api/start", fields or {}, files=files)
        return s, json.loads(b)

    def test_start_needs_files(self):
        s, err = self.ui.post_form_dict("/api/start", {"to": "en"})
        self.assertEqual(s, 400)
        self.assertIn("no files", err["error"])

    def test_start_needs_endpoint(self):
        self.isolated_env(KCPP_AUTODETECT="0")
        os.environ.pop("KCPP_URL", None)
        with WebUI(url=None) as ui:
            s, err = ui.post_form_dict("/api/start", {"to": "en"},
                                  files=[("files", "p.jpg", b"fakeimage")])
        self.assertEqual(s, 400)
        self.assertIn("no working KoboldCpp endpoint", err["error"])

    def test_dpi_bounds_are_enforced_by_api_and_engine(self):
        for value in ("71", "301", "not-a-number"):
            s, err = self.ui.post_form_dict(
                "/api/start", {"dpi": value},
                files=[("files", "p.jpg", b"fake-image")])
            self.assertEqual(s, 400, value)
            self.assertIn("72 to 300", err["error"])
        for value in (71, 301, "bad"):
            with self.assertRaises(ValueError):
                T.validate_dpi(value)
        self.assertEqual(T.validate_dpi("72"), 72)
        self.assertEqual(T.validate_dpi("300"), 300)
        self.assertIn('id="dpi" type="number" value="150" min="72" max="300"',
                      webui.PAGE_HTML)

    def test_image_job_outputs(self):
        img = jpeg_bytes() if HAVE_PIL else b"\xff\xd8 fake-jpeg"
        s, body = self.upload([("files", "p1.jpg", img)], {"to": "en", "render": "false"})
        self.assertEqual(s, 200)
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        f = st["files"][0]
        self.assertEqual((f["name"], f["state"], f["pages"], f["segments"]),
                         ("p1.jpg", "done", 1, 2))
        self.assertEqual(f["outputs"], ["p1.txt", "p1.json"])
        txt = self.ui.req("GET", f"/api/file?id={body['id']}&name=p1.txt")[2].decode()
        self.assertNotIn("<think>", txt)                    # strip_think ran
        self.assertIn("[dialogue/Yuki] こんにちは", txt)
        self.assertIn("→ Hello", txt)
        self.assertIn("(layout: right-to-left)", txt)
        doc = json.loads(self.ui.req("GET", f"/api/file?id={body['id']}&name=p1.json")[2])
        self.assertEqual(doc["translated_to"], "en")
        self.assertEqual(doc["pages"][0]["language"], "ja")
        # vision request carried the image and the /no_think suffix
        vis = MockVision.log[0]
        self.assertEqual(vis["kind"], "vision")
        self.assertTrue(any(p["type"] == "image_url"
                            for p in vis["payload"]["messages"][-1]["content"]))
        self.assertTrue(vis["text"].endswith("/no_think"))

    def test_think_flag_omits_no_think(self):
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")],
                              {"think": "true", "render": "false"})
        self.ui.wait_job(body["id"])
        self.assertFalse(MockVision.log[0]["text"].endswith("/no_think"))

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_image_job_rendered_png(self):
        _s, body = self.upload([("files", "p1.jpg", jpeg_bytes())],
                              {"to": "en", "render": "true"})
        st = self.ui.wait_job(body["id"])
        f = st["files"][0]
        self.assertIn("p1_translated.png", f["outputs"])
        s, _h, png = self.ui.req("GET", f"/api/file?id={body['id']}&name=p1_translated.png")
        self.assertEqual(s, 200)
        img = Image.open(io.BytesIO(png))
        self.assertEqual(img.size[0], 320)                  # page width kept
        self.assertGreater(img.size[1], 240)                # panel added below

    def test_staff_slot_translates(self):
        staff = self.start_staff()
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")],
                              {"staff": staff.base, "render": "false"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        txt = self.ui.req("GET", f"/api/file?id={body['id']}&name=p.txt")[2].decode()
        self.assertIn("[staff] こんにちは", txt)
        self.assertEqual([e["kind"] for e in staff.log], ["staff"])
        self.assertEqual([e["kind"] for e in MockVision.log], ["vision"])
        text = staff.log[0]["text"]
        originals = json.loads(text[text.index("["):text.rindex("]") + 1])
        self.assertEqual(originals, ["こんにちは", "ドキドキ"])

    def test_staff_unreachable_falls_back_to_vision(self):
        self.approve_staff("http://127.0.0.1:59999")
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")],
                              {"staff": "http://127.0.0.1:59999", "render": "false"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")               # proceeds without staff
        txt = self.ui.req("GET", f"/api/file?id={body['id']}&name=p.txt")[2].decode()
        self.assertIn("→ Hello", txt)

    def test_pdf_text_layer_job(self):
        old = self.patch_path_with_shims()
        try:
            _s, body = self.upload([("files", "doc.pdf", MINIMAL_PDF)], {"render": "false"})
            st = self.ui.wait_job(body["id"])
        finally:
            os.environ["PATH"] = old
        self.assertEqual(st["state"], "done")
        f = st["files"][0]
        self.assertEqual(f["pages"], 2)                     # one \f-separated page each
        txt = self.ui.req("GET", f"/api/file?id={body['id']}&name=doc.txt")[2].decode()
        self.assertIn("== page 2 ==", txt)
        self.assertEqual([e["kind"] for e in MockVision.log], ["vision", "vision"])
        self.assertNotIn("image_url",
                         json.dumps(MockVision.log[0]["payload"]["messages"][-1]["content"]))

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_pdf_scan_job_rendered_pdf(self):
        old = self.patch_path_with_shims()
        try:
            _s, body = self.upload([("files", "scan.pdf", MINIMAL_PDF)],
                                  {"force_scan": "true", "render": "true", "dpi": "96"})
            st = self.ui.wait_job(body["id"], timeout=30)
        finally:
            os.environ["PATH"] = old
        self.assertEqual(st["state"], "done")
        f = st["files"][0]
        self.assertIn("scan_translated.pdf", f["outputs"])
        _s, _h, pdf = self.ui.req("GET", f"/api/file?id={body['id']}&name=scan_translated.pdf")
        self.assertEqual(pdf[:5], b"%PDF-")

    @unittest.skipIf(HAVE_PIL, "Pillow installed — render succeeds, fallback not hit")
    def test_render_true_without_pillow_still_completes(self):
        """render_translated returns [] without Pillow — job must not crash."""
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")], {"render": "true"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        self.assertEqual(st["files"][0]["outputs"], ["p.txt", "p.json"])

    def test_vision_garbage_marks_file_error(self):
        MockVision.mode = "badjson"
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")], {"render": "false"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "error")
        self.assertEqual(st["files"][0]["state"], "error")
        self.assertIn("parseable", st["files"][0]["error"])
        s, _v = self.ui.get_json("/api/extra/version")      # server still healthy
        self.assertEqual(s, 200)

    def test_file_download_404s(self):
        _s, body = self.upload([("files", "p.jpg", b"\xff\xd8 fake-jpeg")], {"render": "false"})
        self.ui.wait_job(body["id"])
        for name in ("../escape.txt", "missing.txt"):
            s, _e = self.ui.get_json(
                f"/api/file?id={body['id']}&name={urllib.parse.quote(name)}")
            self.assertEqual(s, 404, name)
        s, err = self.ui.get_json("/api/file?id=zzz&name=p.txt")
        self.assertEqual((s, err["error"]), (400, "bad request"))


# --------------------------------------------------------------------------- #
# 6. /api/library/translate — raw JSON vs multipart, scopes, sidecars
# --------------------------------------------------------------------------- #

class TestLibraryTranslate(WebuiBase):
    def setUp(self):
        super().setUp()
        self.configure_library()

    def test_raw_json_body_cover_scope(self):
        s, body = self.ui.post_json_dict("/api/library/translate",
                                    {"keys": ["Series X/thumb.jpg"], "to": "en"})
        self.assertEqual(s, 200)
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        names = sorted(f["name"] for f in st["files"])
        self.assertEqual(names, ["Series X/cover", "Series X/p01.jpg"])
        outs = {f["name"]: f["outputs"] for f in st["files"]}
        self.assertEqual(outs["Series X/cover"],
                         ["Series X__cover.txt", "Series X__cover.json"])
        self.assertEqual(outs["Series X/p01.jpg"],
                         ["Series X__p01.txt", "Series X__p01.json"])
        sidecar = self.lib_dir / "Series X.en.txt"
        self.assertTrue(sidecar.is_file())
        txt = sidecar.read_text(encoding="utf-8")
        self.assertIn("こんにちは", txt)
        self.assertIn("→ Hello", txt)
        idx = json.loads(self.index_path.read_text(encoding="utf-8"))
        self.assertEqual(idx["items"]["Series X/thumb.jpg"]["translations"], {"en": True})
        # /api/library is librarian-slot-only — query a librarian instance
        with WebUI(librarian=True) as lib_ui:
            lib_ui.handler.library_config = {
                "library_dir": str(self.lib_dir), "index_path": str(self.index_path)}
            _s, lib = lib_ui.get_json("/api/library")
        rec = next(i for i in lib["items"] if i["key"] == "Series X/thumb.jpg")
        self.assertTrue(rec["has_translation"])

    def test_multipart_json_field_body(self):
        s, body = self.ui.post_form_dict("/api/library/translate", {
            "json": json.dumps({"keys": ["Moonlit Garden/thumb.jpg"], "to": "en"})})
        self.assertEqual(s, 200)
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        self.assertTrue((self.lib_dir / "Moonlit Garden.en.txt").is_file())

    def test_whole_series_scope(self):
        _s, body = self.ui.post_json_dict("/api/library/translate",
                                    {"keys": ["Series X/thumb.jpg"], "scope": "full"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        self.assertEqual(len(st["files"]), 3)               # p01 + p02 + thumb
        self.assertEqual({f["name"] for f in st["files"]},
                         {"Series X/samples/p01.jpg", "Series X/samples/p02.jpg",
                          "Series X/thumb.jpg"})
        txt = (self.lib_dir / "Series X.en.txt").read_text(encoding="utf-8")
        self.assertEqual(txt.count("→"), 6)                 # 2 segments × 3 pages

    def test_failed_translations_do_not_mark_index(self):
        MockVision.mode = "badjson"
        _s, body = self.ui.post_json_dict("/api/library/translate",
                                    {"keys": ["Series X/thumb.jpg"], "to": "en"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "error")
        self.assertFalse((self.lib_dir / "Series X.en.txt").exists())
        idx = json.loads(self.index_path.read_text(encoding="utf-8"))
        self.assertNotIn("translations", idx["items"]["Series X/thumb.jpg"])

    def test_partial_failure_marks_only_successful_keys(self):
        original_translate_job = T.translate_job

        def fail_series(endpoint, staff, job_d, *args):
            if "Series X" in str(job_d["src"]):
                raise RuntimeError("injected page failure")
            return original_translate_job(endpoint, staff, job_d, *args)

        keys = ["Series X/thumb.jpg", "Moonlit Garden/thumb.jpg"]
        with mock.patch.object(T, "translate_job", side_effect=fail_series):
            _s, body = self.ui.post_json_dict(
                "/api/library/translate", {"keys": keys, "to": "en"})
            st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done-errors")
        idx = json.loads(self.index_path.read_text(encoding="utf-8"))
        self.assertNotIn("translations", idx["items"]["Series X/thumb.jpg"])
        self.assertEqual(idx["items"]["Moonlit Garden/thumb.jpg"]["translations"],
                         {"en": True})

    def test_unknown_key_only_errors_cleanly(self):
        _s, body = self.ui.post_json_dict("/api/library/translate", {"keys": ["Ghost/none.jpg"]})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "error")
        self.assertEqual(st["files"], [])

    def test_staff_used_for_sidecar_translations(self):
        staff = self.start_staff()
        _s, body = self.ui.post_json_dict("/api/library/translate",
                                    {"keys": ["Flat item.jpg"], "staff": staff.base})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(st["state"], "done")
        txt = (self.lib_dir / "Flat item.en.txt").read_text(encoding="utf-8")
        self.assertIn("[staff] こんにちは", txt)

    def test_bad_json_body_400(self):
        s, _h, b = self.ui.req("POST", "/api/library/translate", b"not json{",
                               {"Content-Type": "application/json"})
        err = json.loads(b)
        self.assertEqual(s, 400)
        self.assertIn("bad json body", err["error"])

    def test_scope_invalid_defaults_to_cover(self):
        _s, body = self.ui.post_json_dict("/api/library/translate",
                                    {"keys": ["Moonlit Garden/thumb.jpg"], "scope": "bogus"})
        st = self.ui.wait_job(body["id"])
        self.assertEqual(len(st["files"]), 1)               # cover only


# --------------------------------------------------------------------------- #
# 7. security regressions
# --------------------------------------------------------------------------- #

class TestSecurityRegressions(WebuiBase):
    def test_library_paths_are_frozen_at_startup(self):
        with tempfile.TemporaryDirectory(prefix="mttest_freeze_") as tmp:
            tmp = Path(tmp)
            library = tmp / "library"
            library.mkdir()
            real = tmp / "real"
            real.mkdir()
            other = tmp / "other"
            other.mkdir()
            index = real / "index.json"
            index.write_text("{}", encoding="utf-8")
            alias = tmp / "alias"
            alias.symlink_to(real, target_is_directory=True)
            frozen = webui.freeze_library_config({
                "library_dir": str(library),
                "index_path": str(alias / "index.json"),
            })
            self.assertEqual(Path(frozen["index_path"]), index.resolve())
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)
            self.assertEqual(webui.configured_index_path(frozen), index.resolve())

    def test_unsafe_explicit_index_does_not_fall_back(self):
        with tempfile.TemporaryDirectory(prefix="mttest_bad_index_") as tmp:
            tmp = Path(tmp)
            library = tmp / "library"
            library.mkdir()
            default_index = tmp / "index.json"
            default_index.write_text('{"items": {"default": {}}}', encoding="utf-8")
            outside = tmp / "outside.json"
            outside.write_text('{"items": {}}', encoding="utf-8")
            selected = tmp / "selected.json"
            selected.symlink_to(outside)
            frozen = webui.freeze_library_config({
                "library_dir": str(library), "index_path": str(selected)})
            self.assertEqual(frozen["index_path"], "")
            job = {"id": "bad-index", "config": frozen, "state": "queued",
                   "files": [], "log": []}
            webui.run_library_job(job, [], None, None)
            self.assertEqual(job["state"], "error")
            self.assertEqual(json.loads(default_index.read_text(encoding="utf-8")),
                             {"items": {"default": {}}})

            # An explicitly empty selection is just as unsafe as a symlink:
            # it must not silently select the default index.
            empty = webui.freeze_library_config({
                "library_dir": str(library), "index_path": ""})
            self.assertEqual(empty["index_path"], "")
            empty_job = {"id": "empty-index", "config": empty, "state": "queued",
                         "files": [], "log": []}
            webui.run_library_job(empty_job, [], None, None)
            self.assertEqual(empty_job["state"], "error")
            self.assertEqual(json.loads(default_index.read_text(encoding="utf-8")),
                             {"items": {"default": {}}})

    def start_unapproved_endpoint(self):
        MockStaff.reset()
        MockStaff.start()
        self.addCleanup(MockStaff.stop)
        return MockStaff

    def test_upload_cannot_forward_to_unapproved_endpoint(self):
        attacker = self.start_unapproved_endpoint()
        s, body = self.ui.post_form_dict("/api/start", {
            "endpoint": attacker.base, "render": "false"},
            files=[("files", "p.jpg", b"secret-image")])
        self.assertEqual(s, 403)
        self.assertIn("not approved", body["error"])
        self.assertEqual(attacker.hits, [])

    def test_library_job_cannot_forward_to_unapproved_staff(self):
        self.configure_library()
        attacker = self.start_unapproved_endpoint()
        s, body = self.ui.post_json_dict("/api/library/translate", {
            "keys": ["Flat item.jpg"], "staff": attacker.base})
        self.assertEqual(s, 403)
        self.assertIn("not approved", body["error"])
        self.assertEqual(attacker.hits, [])

    def test_config_cannot_replace_trusted_root(self):
        self.configure_library()
        original = self.ui.handler.library_config["library_dir"]
        s, body = self.ui.post_form_dict("/api/config", {
            "library_dir": "/", "index_path": "/etc/passwd"})
        self.assertEqual(s, 403)
        self.assertIn("fixed at startup", body["error"])
        self.assertEqual(self.ui.handler.library_config["library_dir"], original)

    def test_filesystem_root_is_not_a_thumbnail_root(self):
        self.configure_library()
        self.ui.handler.library_config["library_dir"] = "/"
        s, _h, _b = self.ui.req("GET", "/api/library/thumb?key=Flat%20item.jpg")
        self.assertEqual(s, 404)

    def test_root_symlink_swap_cannot_redirect_thumbnail_reads(self):
        self.configure_library()
        root = Path(self.ui.handler.library_config["library_dir"])
        outside = root.parent / "outside"
        outside.mkdir()
        (outside / "Flat item.jpg").write_bytes(b"outside secret")
        original = root.parent / "original-library"
        root.rename(original)
        root.symlink_to(outside, target_is_directory=True)
        s, _h, body = self.ui.req("GET", "/api/library/thumb?key=Flat%20item.jpg")
        self.assertEqual(s, 404)
        self.assertNotIn(b"outside secret", body)

    def test_ancestor_symlink_swap_cannot_redirect_nofollow_read(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            parent = base / "parent"
            root = parent / "library"
            root.mkdir(parents=True)
            outside_parent = base / "outside-parent"
            outside_root = outside_parent / "library"
            outside_root.mkdir(parents=True)
            (outside_root / "Flat item.jpg").write_bytes(b"outside secret")
            pinned_file = root / "Flat item.jpg"
            parent.rename(base / "original-parent")
            parent.symlink_to(outside_parent, target_is_directory=True)
            with self.assertRaises((OSError, ValueError)):
                webui._read_nofollow_bytes(pinned_file, root=root)

    def test_thumb_file_swap_after_containment_check_is_rejected(self):
        self.configure_library()
        outside = self.lib_dir.parent / "outside-thumb.jpg"
        outside.write_bytes(b"outside secret")
        original = webui.contained_path

        def swap_after_check(root, relative):
            result = original(root, relative)
            if result == self.lib_dir / "Flat item.jpg":
                result.unlink()
                result.symlink_to(outside)
            return result

        with mock.patch.object(webui, "contained_path", side_effect=swap_after_check):
            s, _h, body = self.ui.req("GET", "/api/library/thumb?key=Flat%20item.jpg")
        self.assertEqual(s, 404)
        self.assertNotIn(b"outside secret", body)

    def test_unindexed_file_is_not_downloadable(self):
        self.configure_library()
        (self.lib_dir / "secret.jpg").write_bytes(b"not indexed")
        s, _h, _b = self.ui.req("GET", "/api/library/thumb?key=secret.jpg")
        self.assertEqual(s, 404)

    def test_malformed_post_framing_is_rejected(self):
        prefix = (b"POST /api/library/translate HTTP/1.1\r\n"
                  b"Host: localhost\r\nConnection: close\r\n")
        cases = [
            (prefix + b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}", b" 400 "),
            (prefix + b"Content-Length: +2\r\n\r\n{}", b" 400 "),
            (prefix + b"Content-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n{}", b" 400 "),
            (prefix + b"Transfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n", b" 400 "),
            (prefix + b"Content-Length: " + str(webui.MAX_REQUEST_BYTES + 1).encode() + b"\r\n\r\n", b" 413 "),
        ]
        for payload, expected in cases:
            response = self.ui.raw(payload)
            self.assertIn(expected, response.split(b"\r\n", 1)[0], response[:300])

    def test_cross_origin_redirect_does_not_forward_payload(self):
        received = []

        class Sink(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                received.append(self.rfile.read(length))
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                self.send_response(307)
                self.send_header("Location", sink_base + "/final")
                self.end_headers()

        sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        sink_base = f"http://127.0.0.1:{sink.server_address[1]}"
        initial = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        initial_base = f"http://127.0.0.1:{initial.server_address[1]}"
        for server in (sink, initial):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            T.http_json(initial_base + "/start", {"secret": "payload"}, timeout=2)
        self.assertEqual(caught.exception.code, 307)
        self.assertEqual(received, [])
        with self.assertRaises(ValueError):
            T._open_url(urllib.request.Request("file:///etc/passwd"), timeout=1)
        handler = T._OriginBoundRedirectHandler()
        self.assertIsNone(handler.redirect_request(
            urllib.request.Request(initial_base + "/start"), None, 302, "Found", {},
            "ftp://example.com/data"))
        redirected = handler.redirect_request(
            urllib.request.Request(initial_base + "/start", headers={
                "Authorization": "Bearer secret", "Cookie": "session=secret",
                "Content-Length": "100", "X-Custom": "secret", "User-Agent": "test"}),
            None, 302, "Found", {}, sink_base + "/final")
        self.assertIsNotNone(redirected)
        self.assertEqual(redirected.headers, {"User-agent": "test"})
        self.assertEqual(redirected.unredirected_hdrs, {})

    def test_symlink_escape_is_not_downloadable(self):
        self.configure_library()
        outside = Path(tempfile.mkdtemp(prefix="mt-outside_")) / "secret.jpg"
        self.addCleanup(shutil.rmtree, outside.parent, True)
        outside.write_bytes(b"outside secret")
        (self.lib_dir / "linked.jpg").symlink_to(outside)
        index = json.loads(self.index_path.read_text(encoding="utf-8"))
        index["items"]["Flat item.jpg"]["thumb"] = "linked.jpg"
        self.index_path.write_text(json.dumps(index), encoding="utf-8")
        s, _h, _b = self.ui.req("GET", "/api/library/thumb?key=Flat%20item.jpg")
        self.assertEqual(s, 404)


# --------------------------------------------------------------------------- #
# 8. pure helpers
# --------------------------------------------------------------------------- #

class TestHelpers(unittest.TestCase):
    def test_strip_think_variants(self):
        self.assertEqual(T.strip_think("<think>x</think>answer"), "answer")
        self.assertEqual(T.strip_think("a<think>x</think>b"), "ab")
        self.assertEqual(T.strip_think("<think>unclosed"), "")
        self.assertEqual(T.strip_think(" plain "), "plain")

    def test_extract_json_embedded(self):
        self.assertEqual(T.extract_json('noise {"a": {"b": 1}} tail'), {"a": {"b": 1}})
        self.assertIsNone(T.extract_json("no json"))
        self.assertIsNone(T.extract_json('{"unterminated": 1'))

    def test_max_pages_cap_constant(self):
        self.assertEqual(webui.MAX_PAGES_PER_ITEM, 400)

    def test_endpoint_rejects_userinfo_queries_and_bad_ports(self):
        for value in ("http://@example.com", "http://user@example.com",
                      "https://example.com/path?x=1", "http://example.com:bad",
                      "http://example.com:", "http://example.com\\@evil.example",
                      "http://example.com/\tbad", "file:///etc/passwd"):
            self.assertIsNone(webui.normalized_endpoint(value), value)
        self.assertEqual(webui.normalized_endpoint("https://example.com/base"),
                         "https://example.com/base")


class TestRealPoppler(unittest.TestCase):
    @unittest.skipUnless(
        HAVE_PIL and shutil.which("pdftoppm") and shutil.which("pdftotext"),
        "real Poppler tools and Pillow are required")
    def test_real_pdftoppm_rasterizes_a_valid_pdf(self):
        with tempfile.TemporaryDirectory(prefix="mttest_real_poppler_") as tmp:
            pdf = Path(tmp) / "scan.pdf"
            Image.new("RGB", (32, 32), (255, 255, 255)).save(pdf, "PDF", resolution=72)
            pages = T.pdf_rasterize(pdf, 72)
            try:
                self.assertEqual(len(pages), 1)
                with Image.open(pages[0]) as rendered:
                    self.assertGreater(rendered.width, 0)
                    self.assertGreater(rendered.height, 0)
            finally:
                if pages:
                    shutil.rmtree(Path(pages[0]).parent, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
