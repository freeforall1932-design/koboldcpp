#!/usr/bin/env python3
"""Offline unit tests for librarian.py.

No network, no model: a local ThreadingHTTPServer mocks KoboldCpp's
  GET  /api/extra/version     -> capability JSON
  POST /v1/chat/completions   -> SSE (or plain JSON) with canned content
Sidecar stage-then-promote, .tmp crash resume, pack parsing and the RGB
color-layout helper are exercised against on-disk fixtures in temp dirs.

Run:  python3 library-app/tests/test_librarian.py
"""
import contextlib
import hashlib
import io
import json
import math
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import librarian  # noqa: E402

librarian.RETRY_BASE_SLEEP = 0  # no backoff waits in tests

try:
    from PIL import Image
    HAVE_PIL = True
except Exception:  # pragma: no cover
    HAVE_PIL = False


# --------------------------------------------------------------------------- #
# mock KoboldCpp
# --------------------------------------------------------------------------- #

EMBED_DIM = 64


def fake_embed(text):
    """Deterministic bag-of-words vectors: shared words -> higher cosine."""
    v = [0.0] * EMBED_DIM
    for w in str(text).lower().split():
        h = int(hashlib.md5(w.encode("utf-8")).hexdigest(), 16)
        v[h % EMBED_DIM] += 1.0
        v[(h // EMBED_DIM) % EMBED_DIM] += 0.5
    return v


class MockKobold(BaseHTTPRequestHandler):
    version_payload = {"version": "test-1", "llm": True, "vision": True,
                       "embeddings": False, "jinja": True, "protected": False}
    chat_content = "{}"
    stream_sse = True
    requests = []        # [{"payload", "headers"}] for every chat POST
    embed_requests = []  # [{"payload", "headers"}] for every /v1/embeddings POST
    version_requests = []  # headers observed on public capability probes
    log = []             # [{"kind": "chat"|"embed", "payload"}] in arrival order

    def log_message(self, *args):  # keep test output clean
        pass

    def do_GET(self):
        if self.path == "/api/extra/version":
            type(self).version_requests.append({"headers": dict(self.headers)})
            body = json.dumps(type(self).version_payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(n))
        if self.path == "/v1/embeddings":
            type(self).embed_requests.append({"payload": payload, "headers": dict(self.headers)})
            type(self).log.append({"kind": "embed", "payload": payload})
            inputs = payload.get("input")
            if isinstance(inputs, str):
                inputs = [inputs]
            data = [{"object": "embedding", "index": i, "embedding": fake_embed(t)}
                    for i, t in enumerate(inputs)]
            body = json.dumps({"object": "list", "data": data,
                               "model": "koboldcpp"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        type(self).requests.append({"payload": payload, "headers": dict(self.headers)})
        type(self).log.append({"kind": "chat", "payload": payload})
        content = type(self).chat_content
        if isinstance(content, list):  # scripted responses, consumed in order
            content = content.pop(0) if len(content) > 1 else content[0]
        if type(self).stream_sse:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            third = max(1, len(content) // 3)
            for chunk in (content[:third], content[third:2 * third], content[2 * third:]):
                obj = {"choices": [{"delta": {"content": chunk}}]}
                self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


# --------------------------------------------------------------------------- #
# fixture builders
# --------------------------------------------------------------------------- #

def jpeg_bytes(color):
    """Tiny JPEG of a solid color via Pillow (or a placeholder blob without it)."""
    if not HAVE_PIL:
        return b"\xff\xd8\xff" + bytes(color) * 64 + b"\xff\xd9"
    import io as _io
    buf = _io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def make_pack(path, page_blobs, header_shape="arrays"):
    """Write a sample .pack: exactly 128-byte JSON header + concatenated blobs.

    Compact separators and no ext fields (the reader defaults to jpg) keep the
    header inside the 128-byte budget even for 5-page packs.
    """
    entries, off = [], 128
    for b in page_blobs:
        entries.append({"off": off, "len": len(b)})
        off += len(b)
    if header_shape == "pages":
        hdr = json.dumps({"pages": entries}, separators=(",", ":")).encode()
    else:  # parallel-array shape
        hdr = json.dumps({
            "offsets": [e["off"] for e in entries],
            "sizes": [e["len"] for e in entries],
        }, separators=(",", ":")).encode()
    assert len(hdr) <= 127, f"header must fit in 128 bytes ({len(hdr)})"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(hdr + b" " * (128 - len(hdr)) + b"".join(page_blobs))


def make_nhdw_root(base, items):
    """items: [(gid, media_id, title, tag_ids)] -> (root, {gid: thumb_path})."""
    root = Path(base) / "data"
    (root / "library").mkdir(parents=True, exist_ok=True)
    (root / "thumbs").mkdir(parents=True, exist_ok=True)
    tags = {1: {"_t": 1, "id": 1, "n": "full color", "c": 3, "ns": "tag"},
            2: {"_t": 1, "id": 2, "n": "school uniform", "c": 5, "ns": "tag"}}
    lines = [json.dumps({"_meta": {"schema": 1, "site": "nhentai",
                                   "count": len(items), "tagCount": len(tags)}})]
    for tid, t in tags.items():
        lines.append(json.dumps(t))
    thumbs = {}
    for gid, media_id, title, tag_ids in items:
        lines.append(json.dumps([gid, media_id, title, 24, 1700000000,
                                 tag_ids, "jpg"]))
        url = f"https://t.nhentai.net/galleries/{media_id}/thumb.jpg"
        key = hashlib.sha256(url.encode()).hexdigest()
        p = root / "thumbs" / key
        p.write_bytes(jpeg_bytes((200, 30, 30)))
        thumbs[gid] = p
    (root / "library" / "nhentai.jsonl").write_text("\n".join(lines) + "\n",
                                                    encoding="utf-8")
    return root, thumbs


def full_entry(gid, title, authors=None, genres=None, tags=None,
               status="unknown", description="", media_id=None, **extra):
    """One <site>.full.jsonl entry (fullCatalogExport.ts contract)."""
    e = {"key": f"nhentai:{gid}", "id": str(gid),
         "media_id": str(media_id or (900000 + int(gid))), "title": title,
         "authors": authors or [], "genres": genres or [],
         "tags": tags or [], "description": description, "status": status,
         "pages": 24, "uploaded": 1700000000, "thumb_ext": "jpg",
         "source_url": f"https://nhentai.net/g/{gid}/"}
    e.update(extra)
    return e


def make_nhdw_full_root(base, entries, keep_base=True):
    """entries: full-catalog dicts -> (root, {gid: thumb_path}).

    Writes <site>.full.jsonl (rich, preferred by detect_nhdw) plus the
    positional <site>.jsonl rows when keep_base — the contract says the row
    catalog always stays alongside the companion.
    """
    root = Path(base) / "data"
    (root / "library").mkdir(parents=True, exist_ok=True)
    (root / "thumbs").mkdir(parents=True, exist_ok=True)
    thumbs, lines = {}, [json.dumps({"_meta": {"schema": 1, "kind": "full",
                                               "site": "nhentai",
                                               "count": len(entries)}})]
    for ent in entries:
        gid = str(ent["id"])
        digest = hashlib.sha256(f"full-{gid}".encode()).hexdigest()
        p = root / "thumbs" / digest
        p.write_bytes(jpeg_bytes((210, 120, 40)))
        ent = dict(ent)
        if "thumb_path" not in ent:
            ent["thumb_path"] = f"thumbs/{digest}"
        lines.append(json.dumps(ent))
        thumbs[gid] = p
    (root / "library" / "nhentai.full.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")
    if keep_base:
        tags = {1: {"_t": 1, "id": 1, "n": "full color", "c": 3, "ns": "tag"},
                2: {"_t": 1, "id": 2, "n": "school uniform", "c": 5, "ns": "tag"},
                3: {"_t": 1, "id": 3, "n": "some artist", "c": 7, "ns": "artist"}}
        blines = [json.dumps({"_meta": {"schema": 1, "site": "nhentai",
                                        "count": len(entries), "tagCount": len(tags)}})]
        blines += [json.dumps(t) for t in tags.values()]
        for ent in entries:
            blines.append(json.dumps([int(ent["id"]), int(ent.get("media_id") or 999),
                                      ent["title"], 24, 1700000000, [1, 3], "jpg"]))
        (root / "library" / "nhentai.jsonl").write_text(
            "\n".join(blines) + "\n", encoding="utf-8")
    return root, thumbs


INDEX_MODEL_JSON = json.dumps({
    "description": "a girl with white hair in a sundress",
    "color_layout": "full_color",
    "attributes": {"hair_color": "white", "hair_style": "long",
                   "clothing": "sundress", "body_age_impression": "teen",
                   "pose": "standing", "setting": "outdoors",
                   "art_style": "manga", "color_palette": "warm",
                   "notable_features": []},
    "tags": ["white hair", "sundress", "outdoors"],
    "nsfw_level": "ecchi",
})


# --------------------------------------------------------------------------- #
# base test case
# --------------------------------------------------------------------------- #

class LibrarianTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockKobold)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        MockKobold.chat_content = "{}"
        MockKobold.stream_sse = True
        MockKobold.requests = []
        MockKobold.embed_requests = []
        MockKobold.version_requests = []
        MockKobold.log = []
        librarian.API_KEY = None
        librarian.API_ORIGIN = None
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, self.old_cwd)

    def run_main(self, argv):
        with mock.patch.object(sys, "argv", ["librarian.py"] + argv):
            librarian.main()


# --------------------------------------------------------------------------- #
# endpoint plumbing
# --------------------------------------------------------------------------- #

class TestEndpoint(LibrarianTest):
    def test_version_probe_and_capabilities(self):
        args = Namespace(url=self.base, url_top=None, api_key=None, api_key_top=None)
        self.assertEqual(librarian.resolve_endpoint(args), self.base)
        self.assertIsNone(librarian.API_KEY)

    def test_endpoint_file_supplies_url_and_api_key(self):
        Path("koboldcpp_endpoint.json").write_text(json.dumps(
            {"url": self.base, "api_key": "file-secret"}))
        args = Namespace(url=None, url_top=None, api_key=None, api_key_top=None)
        librarian.resolve_endpoint(args)
        self.assertEqual(librarian.API_KEY, "file-secret")

    def test_api_key_precedence_cli_over_file(self):
        Path("koboldcpp_endpoint.json").write_text(json.dumps(
            {"url": self.base, "api_key": "file-secret"}))
        args = Namespace(url=None, url_top=None, api_key="cli-secret", api_key_top=None)
        librarian.resolve_endpoint(args)
        self.assertEqual(librarian.API_KEY, "cli-secret")

    def test_version_probe_is_unauthenticated_but_api_calls_use_key(self):
        Path("koboldcpp_endpoint.json").write_text(json.dumps(
            {"url": self.base, "api_key": "file-secret"}))
        args = Namespace(url=None, url_top=None, api_key=None, api_key_top=None)
        librarian.resolve_endpoint(args)
        self.assertEqual(librarian.API_KEY, "file-secret")
        self.assertNotIn("Authorization",
                         MockKobold.version_requests[-1]["headers"])

        librarian.http_json(self.base + "/api/extra/version")
        self.assertEqual(MockKobold.version_requests[-1]["headers"].get("Authorization"),
                         "Bearer file-secret")

        # A failed resolution must not leave the old or new key active for a
        # caller that catches the fatal probe error.
        librarian.API_KEY = "stale-secret"
        librarian.API_ORIGIN = "http://stale.example"
        with mock.patch.object(librarian, "http_json", side_effect=OSError("down")), \
                self.assertRaises(SystemExit):
            librarian.resolve_endpoint(args)
        self.assertIsNone(librarian.API_KEY)
        self.assertIsNone(librarian.API_ORIGIN)

    def test_no_endpoint_dies(self):
        args = Namespace(url=None, url_top=None, api_key=None, api_key_top=None)
        with mock.patch.dict(os.environ, {}, clear=True), \
                self.assertRaises(SystemExit):
            librarian.resolve_endpoint(args)

    def test_request_headers_auth_and_localtunnel(self):
        librarian.API_KEY = "tok"
        librarian.API_ORIGIN = "http://x.example"
        h = librarian.request_headers("http://x.example/v1")
        self.assertEqual(h["Authorization"], "Bearer tok")
        self.assertNotIn("Authorization", librarian.request_headers("http://other.example/v1"))
        h2 = librarian.request_headers("https://abc.loca.lt/api")
        self.assertEqual(h2["bypass-tunnel-reminder"], "true")
        self.assertNotIn("Authorization", h2)
        self.assertNotIn("bypass-tunnel-reminder", h)
        librarian.API_KEY = None

    def test_endpoint_file_key_is_not_used_for_a_different_selected_host(self):
        Path("koboldcpp_endpoint.json").write_text(json.dumps(
            {"url": self.base, "api_key": "file-secret"}))
        args = Namespace(url="http://selected.example", url_top=None,
                         api_key=None, api_key_top=None)
        with mock.patch.object(librarian, "http_json", return_value={}):
            librarian.resolve_endpoint(args)
        self.assertIsNone(librarian.API_KEY)

    def test_cross_origin_redirect_drops_authorization(self):
        received = []
        initial_headers = []

        class Sink(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                received.append(dict(self.headers))
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        sink_base = f"http://127.0.0.1:{sink.server_address[1]}"

        class Redirect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                initial_headers.append(self.headers.get("Authorization"))
                self.send_response(302)
                self.send_header("Location", sink_base + "/final")
                self.end_headers()

        initial = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
        initial_base = f"http://127.0.0.1:{initial.server_address[1]}"
        for server in (sink, initial):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        librarian.API_KEY = "redirect-secret"
        librarian.API_ORIGIN = initial_base
        self.assertEqual(librarian.http_json(initial_base + "/start"), {})
        self.assertEqual(initial_headers, ["Bearer redirect-secret"])
        self.assertEqual(len(received), 1)
        self.assertNotIn("Authorization", received[0])
        with self.assertRaises(ValueError):
            librarian._open_url(urllib.request.Request("file:///etc/passwd"), timeout=1)
        handler = librarian._OriginBoundRedirectHandler()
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

    def test_url_suffix_tolerance(self):
        args = Namespace(url=self.base + "/api", url_top=None,
                         api_key=None, api_key_top=None)
        self.assertEqual(librarian.resolve_endpoint(args), self.base)


# --------------------------------------------------------------------------- #
# SSE chat_call
# --------------------------------------------------------------------------- #

class TestChatCall(LibrarianTest):
    def test_stream_true_sse_accumulation(self):
        MockKobold.chat_content = '{"color_layout": "monochrome", "tags": ["gray"]}'
        out = librarian.chat_call(self.base, [{"role": "user", "content": "hi"}])
        self.assertEqual(out, MockKobold.chat_content)
        req = MockKobold.requests[-1]
        self.assertIs(req["payload"]["stream"], True)
        self.assertEqual(len(req["payload"]["messages"]), 1)

    def test_plain_json_fallback_when_stream_ignored(self):
        MockKobold.stream_sse = False
        MockKobold.chat_content = '{"ok": true}'
        out = librarian.chat_call(self.base, [{"role": "user", "content": "hi"}])
        self.assertEqual(out, '{"ok": true}')

    def test_strip_think_and_extract_json(self):
        self.assertEqual(
            librarian.strip_think(" answer <think>secret reasoning </think> done"),
            "answer  done")
        self.assertEqual(
            librarian.extract_json('noise {"a": [1, 2]} trailing'),
            {"a": [1, 2]})
        self.assertEqual(
            librarian.extract_json('here: [{"key": "x"}]'),
            [{"key": "x"}])
        self.assertIsNone(librarian.extract_json("no json at all"))


# --------------------------------------------------------------------------- #
# catalog / pack / cover fixtures
# --------------------------------------------------------------------------- #

class TestCatalog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_is_catalog_and_parse(self):
        p = self.dir / "nhentai.jsonl"
        p.write_text(
            json.dumps({"_meta": {"schema": 1, "site": "nhentai"}}) + "\n"
            + json.dumps({"_t": 1, "id": 1, "n": "full color", "c": 2, "ns": "tag"}) + "\n"
            + "{bad json}\n"
            + json.dumps([7, 42, "T", 12, 1700000000, [1], "png"]) + "\n",
            encoding="utf-8")
        self.assertTrue(librarian.is_catalog_file(p))
        meta, tags, rows = librarian.parse_catalog(p)
        self.assertEqual(meta["schema"], 1)
        self.assertEqual(tags[1]["n"], "full color")
        self.assertEqual(rows[0][librarian.ROW_ID], 7)
        self.assertEqual(rows[0][librarian.ROW_MEDIA_ID], 42)

    def test_wrong_schema_dies(self):
        p = self.dir / "old.jsonl"
        p.write_text(json.dumps({"_meta": {"schema": 99}}) + "\n", encoding="utf-8")
        self.assertFalse(librarian.is_catalog_file(p))
        with self.assertRaises(SystemExit):
            librarian.parse_catalog(p)

    def test_pack_slice_both_header_shapes(self):
        # pure byte-slicing: synthetic blobs keep the 128-byte header roomy
        pages = [b"IMG" + bytes([i]) * 57 for i in range(5)]  # 60-byte blobs
        for shape in ("pages", "arrays"):
            p = self.dir / f"pack_{shape}.pack"
            make_pack(p, pages, header_shape=shape)
            got = librarian.pack_slice(p, "1-5", {1})
            self.assertEqual(len(got), 1, shape)
            self.assertEqual(got[0][1], pages[0])  # page 1 == first blob
            got2345 = librarian.pack_slice(p, "1-5", {2, 3, 4, 5})
            self.assertEqual(len(got2345), 4, shape)
            self.assertEqual(got2345[0][1], pages[1])  # page 2 == second blob
            # same entries read under a 6-10 range name: entry 0 is abs page 6
            got67 = librarian.pack_slice(p, "6-10", {6, 7})
            self.assertEqual(len(got67), 2, shape)
            self.assertEqual(got67[0][1], pages[0])

    def test_pack_slice_rejects_symlink_swap_after_validation(self):
        root = self.dir / "data"
        pack_dir = root / "samples" / "nhentai"
        pack_dir.mkdir(parents=True)
        outside = self.dir / "outside.pack"
        make_pack(pack_dir / "1__1-5.pack", [b"inside"] * 5)
        make_pack(outside, [b"outside"] * 5)
        pack, rng = librarian.find_pack(root, "nhentai", "1", want_ranges=["1-5"])
        self.assertIsNotNone(pack)
        pack.unlink()
        pack.symlink_to(outside)
        with self.assertRaises(ValueError):
            librarian.pack_slice(pack, rng, {1}, root=root)

    def test_resolve_cover_thumb_and_pack_page1(self):
        root, thumbs = make_nhdw_root(self.dir, [(1001, 999, "T", [1])])
        cov = librarian.resolve_cover(root, "nhentai", 999, "jpg", "1001")
        self.assertEqual(cov[0], "path")
        self.assertEqual(cov[1], str(thumbs[1001]))
        # no thumb -> fall back to pack page 1
        thumbs[1001].unlink()
        make_pack(root / "samples" / "nhentai" / "1001__1-5.pack",
                  [jpeg_bytes((10, 20, 30))] * 5)
        cov2 = librarian.resolve_cover(root, "nhentai", 999, "jpg", "1001")
        self.assertEqual(cov2[0], "bytes")
        interiors = librarian.interior_pages_2_5(root, "nhentai", "1001")
        self.assertEqual(len(interiors), 4)
        self.assertTrue(all(i[0] == "bytes" for i in interiors))


# --------------------------------------------------------------------------- #
# legacy catalog path containment
# --------------------------------------------------------------------------- #

class TestLegacyPathContainment(unittest.TestCase):
    def test_absolute_traversal_and_symlink_entries_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            root.mkdir()
            (root / "ok.jpg").write_bytes(b"ok")
            outside = Path(d) / "outside.jpg"
            outside.write_bytes(b"outside")
            (root / "linked.jpg").symlink_to(outside)
            index = {"items": {
                "ok": {"key": "ok.jpg"},
                "traversal": {"key": "../outside.jpg"},
                "absolute": {"key": str(outside)},
                "symlink": {"key": "linked.jpg"},
            }}
            cands = librarian.candidates_from_legacy(index, root)
            self.assertEqual([c["key"] for c in cands], ["ok.jpg"])
            self.assertEqual(cands[0]["image"], str((root / "ok.jpg").resolve()))

    def test_symlinked_pack_and_thumbnail_cannot_escape_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            outside = Path(d) / "outside"
            root.mkdir()
            outside.mkdir()
            make_pack(outside / "1001__1-5.pack", [b"outside"])
            pack_dir = root / "samples" / "nhentai"
            pack_dir.mkdir(parents=True)
            (pack_dir / "1001__1-5.pack").symlink_to(outside / "1001__1-5.pack")
            self.assertEqual(librarian.find_pack(root, "nhentai", "1001"), (None, None))

            media_id = "999"
            url = f"https://t.nhentai.net/galleries/{media_id}/thumb.jpg"
            key = hashlib.sha256(url.encode()).hexdigest()
            thumbs = root / "thumbs"
            thumbs.mkdir()
            (thumbs / key).symlink_to(outside / "secret.jpg")
            (outside / "secret.jpg").write_bytes(b"outside")
            self.assertIsNone(librarian.resolve_cover(root, "nhentai", media_id, "jpg", "1001"))

    def test_root_symlink_swap_cannot_relocate_pack_lookup(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = base / "data"
            outside = base / "outside"
            (root / "samples" / "nhentai").mkdir(parents=True)
            (outside / "samples" / "nhentai").mkdir(parents=True)
            (root / "samples" / "nhentai" / "1__1-5.pack").write_bytes(b"inside")
            (outside / "samples" / "nhentai" / "1__1-5.pack").write_bytes(b"outside")
            root.rename(base / "original")
            root.symlink_to(outside, target_is_directory=True)
            self.assertEqual(librarian.find_pack(root, "nhentai", "1"), (None, None))

    def test_image_read_rejects_symlink_swap_after_validation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            root.mkdir()
            image = root / "ok.jpg"
            image.write_bytes(b"inside")
            outside = Path(d) / "outside.jpg"
            outside.write_bytes(b"outside")
            validated = librarian._contained_path(root, Path("ok.jpg"))
            self.assertEqual(validated, image)
            image.unlink()
            image.symlink_to(outside)
            with self.assertRaises(ValueError):
                librarian.vision_message("inspect", [str(validated)], root=root)

    def test_symlinked_catalog_is_not_read(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "data"
            library = root / "library"
            library.mkdir(parents=True)
            outside = Path(d) / "outside.jsonl"
            outside.write_text(json.dumps({"_meta": {"schema": 1, "site": "nhentai"}}) + "\n")
            (library / "nhentai.jsonl").symlink_to(outside)
            self.assertEqual(librarian.detect_nhdw(root), (None, []))

    def test_legacy_index_cannot_relocate_library_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "library"
            outside = Path(d) / "outside"
            root.mkdir()
            outside.mkdir()
            (root / "secret.jpg").write_bytes(b"inside")
            (outside / "secret.jpg").write_bytes(b"outside")
            index_path = root / "index.json"
            index_path.write_text(json.dumps({
                "library_dir": str(outside),
                "items": {"secret": {"key": "secret.jpg"}},
            }))
            args = Namespace(library_dir=str(root), mode="legacy", index=str(index_path), site=None)
            with mock.patch.object(librarian, "load_config", return_value={}):
                _mode, selected_root, candidates, _vecs = librarian._load_candidates(args, {})
            self.assertEqual(Path(selected_root), root.resolve())
            self.assertEqual([Path(c["image"]) for c in candidates], [(root / "secret.jpg").resolve()])


# --------------------------------------------------------------------------- #
# sidecar stage-then-promote + crash resume
# --------------------------------------------------------------------------- #

class TestOutputContainment(unittest.TestCase):
    def test_symlinked_sidecar_tmp_is_rejected_without_touching_target(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "visual-tags" / "nhentai.jsonl"
            path.parent.mkdir()
            outside = Path(d) / "outside.jsonl"
            outside.write_text("outside secret\n", encoding="utf-8")
            Path(str(path) + ".tmp").symlink_to(outside)
            with self.assertRaises(ValueError):
                librarian.load_sidecar(path)
            with self.assertRaises(ValueError):
                librarian.save_sidecar(path, {})
            self.assertEqual(outside.read_text(encoding="utf-8"), "outside secret\n")

    def test_vector_cache_cannot_escape_selected_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "data"
            root.mkdir()
            outside = Path(d) / "outside.vecs.jsonl"
            outside.write_text("outside secret\n", encoding="utf-8")
            cache = root / "nhentai.vecs.jsonl"
            cache.symlink_to(outside)
            with self.assertRaises(ValueError):
                librarian.load_vecs(cache, root=root)
            with self.assertRaises(ValueError):
                librarian.save_vecs(cache, {}, {}, root=root)
            self.assertEqual(outside.read_text(encoding="utf-8"), "outside secret\n")

    @unittest.skipUnless(os.name == "posix" and librarian._nofollow_supported(),
                         "directory-fd no-follow support required")
    def test_root_swap_after_validation_cannot_redirect_read(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = base / "data"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            cache = root / "nhentai.vecs.jsonl"
            cache.write_text('{"key":"inside","vec":[1]}\n', encoding="utf-8")
            (outside / cache.name).write_text(
                '{"key":"outside","vec":[2]}\n', encoding="utf-8")
            original = librarian._output_destination

            def validate_then_swap(path, root=None):
                result = original(path, root=root)
                # Simulate an attacker winning the check/use window after the
                # containment check but before the actual file open.
                root.rename(base / "data-original")
                root.symlink_to(outside, target_is_directory=True)
                return result

            with mock.patch.object(librarian, "_output_destination",
                                   side_effect=validate_then_swap):
                with self.assertRaises(ValueError):
                    librarian.load_vecs(cache, root=root)

    @unittest.skipUnless(os.name == "posix" and librarian._nofollow_supported(),
                         "directory-fd no-follow support required")
    def test_root_swap_during_write_cannot_create_outside_cache(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = base / "data"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            cache = root / "nhentai.vecs.jsonl"
            original = librarian._open_contained_directory

            def swap_then_open(root_path, relative, create=False):
                root.rename(base / "data-original")
                root.symlink_to(outside, target_is_directory=True)
                return original(root_path, relative, create=create)

            with mock.patch.object(librarian, "_open_contained_directory",
                                   side_effect=swap_then_open):
                with self.assertRaises(ValueError):
                    librarian.save_vecs(cache, {}, {"key": [1]}, root=root)
            self.assertFalse((outside / cache.name).exists())

    def test_index_temp_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            index = Path(d) / "index.json"
            outside = Path(d) / "outside.json"
            outside.write_text("outside secret", encoding="utf-8")
            Path(str(index) + ".tmp").symlink_to(outside)
            with self.assertRaises(ValueError):
                librarian.save_index(index, {"items": {}})
            self.assertEqual(outside.read_text(encoding="utf-8"), "outside secret")


class TestSidecar(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "visual-tags" / "nhentai.jsonl"

    def test_stage_then_promote_leaves_no_tmp(self):
        recs = {"nhentai:1": librarian.build_visual_record(
            "nhentai", "1", "t", {"tags": ["a"], "color_layout": "full_color",
                                  "attributes": {}, "description": "d"}, None)}
        librarian.save_sidecar(self.path, recs)
        self.assertTrue(self.path.is_file())
        self.assertFalse(Path(str(self.path) + ".tmp").exists())
        loaded = librarian.load_sidecar(self.path)
        self.assertEqual(set(loaded), {"nhentai:1"})
        self.assertEqual(loaded["nhentai:1"]["vtags"], ["a", "full color"])

    def test_crash_resume_merges_leftover_tmp(self):
        promoted = {"nhentai:1": {"key": "nhentai:1", "vtags": ["old"]}}
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps(promoted["nhentai:1"]) + "\n")
        # torn/partial tmp from an interrupted run (one good record + garbage)
        Path(str(self.path) + ".tmp").write_text(
            json.dumps({"key": "nhentai:2", "vtags": ["new"]}) + "\n{torn\n")
        merged = librarian.load_sidecar(self.path)
        self.assertEqual(set(merged), {"nhentai:1", "nhentai:2"})
        librarian.save_sidecar(self.path, merged)  # resume promote
        self.assertFalse(Path(str(self.path) + ".tmp").exists())
        final = librarian.load_sidecar(self.path)
        self.assertEqual(set(final), {"nhentai:1", "nhentai:2"})

    def test_sidecar_rejects_unsafe_site_and_destination(self):
        root = Path(self.tmp.name) / "library"
        with self.assertRaises(ValueError):
            librarian.sidecar_path(root, "../outside")
        with self.assertRaises(ValueError):
            librarian.sidecar_path(root, "safe/../../outside")
        outside = Path(self.tmp.name) / "outside.jsonl"
        with self.assertRaises(ValueError):
            librarian.save_sidecar(outside, {})
        self.assertFalse(outside.exists())

    def test_symlinked_sidecar_directory_is_rejected(self):
        root = Path(self.tmp.name) / "library"
        outside = Path(self.tmp.name) / "outside"
        root.mkdir()
        outside.mkdir()
        (root / "visual-tags").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            librarian.sidecar_path(root, "nhentai")
        with self.assertRaises(ValueError):
            librarian.save_sidecar(root / "visual-tags" / "nhentai.jsonl", {}, root=root)
        self.assertFalse((outside / "nhentai.jsonl").exists())

    def test_rgb_wins_over_model_layout(self):
        rec = librarian.build_visual_record(
            "nhentai", "5", "t",
            {"tags": ["x"], "color_layout": "full_color",
             "attributes": {}, "description": ""}, "colored_cover_mono_interior")
        self.assertEqual(rec["color_layout"], "colored_cover_mono_interior")
        self.assertIn("color-cover-mono-pages", rec["vtags"])


# --------------------------------------------------------------------------- #
# RGB color-layout helper (Pillow optional)
# --------------------------------------------------------------------------- #

class TestRgb(unittest.TestCase):
    def setUp(self):
        if not HAVE_PIL:
            self.skipTest("Pillow not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)

        def put(name, color):
            p = d / name
            Image.new("RGB", (64, 64), color).save(p, format="JPEG")
            return ("path", str(p))

        self.color_cover = put("cover_color.jpg", (200, 30, 30))    # sat ~0.85
        self.mono_cover = put("cover_mono.jpg", (128, 128, 128))    # sat 0
        self.mono_page = put("page_mono.jpg", (127, 127, 127))
        self.color_page = put("page_color.jpg", (10, 10, 200))      # sat ~0.95

    def test_colored_cover_mono_interior(self):
        self.assertEqual(
            librarian.rgb_color_layout(self.color_cover,
                                       [self.mono_page] * 4),
            "colored_cover_mono_interior")

    def test_full_color(self):
        self.assertEqual(
            librarian.rgb_color_layout(self.color_cover,
                                       [self.color_page] * 4),
            "full_color")

    def test_monochrome(self):
        self.assertEqual(
            librarian.rgb_color_layout(self.mono_cover,
                                       [self.mono_page] * 4),
            "monochrome")

    def test_cover_only(self):
        self.assertEqual(librarian.rgb_color_layout(self.mono_cover, []),
                         "monochrome")
        self.assertIsNone(librarian.rgb_color_layout(self.color_cover, []))

    def test_bytes_cover_accepted(self):
        data = jpeg_bytes((200, 30, 30))
        self.assertEqual(
            librarian.rgb_color_layout(("bytes", data, "image/jpeg"),
                                       [self.mono_page] * 4),
            "colored_cover_mono_interior")


# --------------------------------------------------------------------------- #
# layout detection
# --------------------------------------------------------------------------- #

class TestLayout(unittest.TestCase):
    def test_detect_when_library_dir_points_at_library_subdir(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1, 1, "t", [1])])
            args = Namespace(library_dir=str(root / "library"), mode=None)
            mode, data_root, extra = librarian.resolve_layout(args, {}, require=True)
            self.assertEqual(mode, "nhdw")
            self.assertEqual(Path(data_root), root)  # thumbs/samples parent
            libdir, catalogs = extra
            self.assertEqual(Path(libdir), root / "library")
            self.assertEqual(len(catalogs), 1)

    def test_legacy_fallback_when_no_catalog(self):
        with tempfile.TemporaryDirectory() as d:
            plain = Path(d) / "flat"
            plain.mkdir()
            (plain / "a.jpg").write_bytes(b"\xff\xd8\xff\xd9")
            args = Namespace(library_dir=str(plain), mode=None)
            mode, root, extra = librarian.resolve_layout(args, {}, require=True)
            self.assertEqual(mode, "legacy")
            self.assertIsNone(extra)


# --------------------------------------------------------------------------- #
# end-to-end: index / find against the mock server
# --------------------------------------------------------------------------- #

class TestIndexEndToEnd(LibrarianTest):
    @unittest.skipUnless(HAVE_PIL, "Pillow required for the RGB pre-check")
    def test_index_writes_sidecar_with_measured_color_layout(self):
        MockKobold.chat_content = INDEX_MODEL_JSON
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1001, 999, "Title One", [1, 2])])
            # sample pack: colored cover + mono interiors 2-5 -> measured layout wins
            make_pack(root / "samples" / "nhentai" / "1001__1-5.pack",
                      [jpeg_bytes((200, 30, 30))]
                      + [jpeg_bytes((127, 127, 127))] * 4)
            self.run_main(["index", "--library-dir", str(root), "--url", self.base])

            spath = root / "library" / "visual-tags" / "nhentai.jsonl"
            self.assertTrue(spath.is_file())
            self.assertFalse(Path(str(spath) + ".tmp").exists())
            recs = librarian.load_sidecar(spath)
            self.assertEqual(set(recs), {"nhentai:1001"})
            rec = recs["nhentai:1001"]
            # local chroma measurement beats the model's "full_color"
            self.assertEqual(rec["color_layout"], "colored_cover_mono_interior")
            self.assertIn("color-cover-mono-pages", rec["vtags"])
            self.assertIn("white hair", rec["vtags"])
            self.assertEqual(rec["attributes"]["hair_color"], "white")
            self.assertEqual(rec["nsfw_level"], "ecchi")
            # request facts: stream:true + multi-image message (cover + 4 interiors)
            req = MockKobold.requests[-1]
            self.assertIs(req["payload"]["stream"], True)
            content = req["payload"]["messages"][-1]["content"]
            self.assertEqual(sum(1 for c in content if c["type"] == "image_url"), 5)

    def test_index_skips_rows_without_local_cover(self):
        MockKobold.chat_content = INDEX_MODEL_JSON
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "data"
            (root / "library").mkdir(parents=True)
            (root / "library" / "nhentai.jsonl").write_text(
                json.dumps({"_meta": {"schema": 1, "site": "nhentai"}}) + "\n"
                + json.dumps([1001, 999, "NoThumb", 24, 1700000000, [], "jpg"]) + "\n",
                encoding="utf-8")
            self.run_main(["index", "--library-dir", str(root), "--url", self.base])
            self.assertFalse(
                (root / "library" / "visual-tags" / "nhentai.jsonl").exists())
            self.assertEqual(MockKobold.requests, [])  # never called the model

    @unittest.skipUnless(HAVE_PIL, "Pillow required to build and inspect large pack pages")
    def test_index_resizes_pack_pages_to_448(self):
        # oversize pack pages (1000x1400) must arrive at the model <=448px on every
        # side — the context-budget guarantee that keeps image tokens bounded.
        import base64 as _b64
        import io as _io
        MockKobold.chat_content = INDEX_MODEL_JSON
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1001, 999, "Big Pages", [1])])
            big = _io.BytesIO()
            Image.new("RGB", (1000, 1400), (127, 127, 127)).save(big, format="JPEG", quality=90)
            make_pack(root / "samples" / "nhentai" / "1001__1-5.pack",
                      [big.getvalue()] * 5)
            self.run_main(["index", "--library-dir", str(root), "--url", self.base])
            recs = librarian.load_sidecar(root / "library" / "visual-tags" / "nhentai.jsonl")
            self.assertIn("nhentai:1001", recs)  # indexed despite huge source pages
            content = MockKobold.requests[-1]["payload"]["messages"][-1]["content"]
            urls = [p["image_url"]["url"] for p in content if p["type"] == "image_url"]
            self.assertEqual(len(urls), 5)  # cover + interiors 2-5
            for u in urls:
                raw = _b64.b64decode(u.split(",", 1)[1])
                im = Image.open(_io.BytesIO(raw))
                self.assertLessEqual(max(im.size), 448, f"unbounded image: {im.size}")

    def test_index_survives_bad_model_json(self):
        # first model reply is garbage: the run must continue, index the rest,
        # and leave the failed item record-free so the next run retries it.
        MockKobold.chat_content = ["this is not JSON at all", INDEX_MODEL_JSON]
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1001, 999, "Bad One", [1]),
                                         (1002, 998, "Good Two", [2])])
            self.run_main(["index", "--library-dir", str(root), "--url", self.base])
            spath = root / "library" / "visual-tags" / "nhentai.jsonl"
            recs = librarian.load_sidecar(spath)
            self.assertEqual(set(recs), {"nhentai:1002"})
            self.assertEqual(recs["nhentai:1002"]["color_layout"], "full_color")
            self.assertEqual(len(MockKobold.requests), 2)  # both items attempted
            self.assertFalse(Path(str(spath) + ".tmp").exists())


class TestFindEndToEnd(LibrarianTest):
    def _root_with_sidecars(self, d):
        root, thumbs = make_nhdw_root(d, [
            (1001, 999, "Colored One", [1]),
            (1002, 998, "Mono Two", []),
        ])
        spath = root / "library" / "visual-tags" / "nhentai.jsonl"
        librarian.save_sidecar(spath, {
            "nhentai:1001": librarian.build_visual_record(
                "nhentai", "1001", "Colored One",
                {"tags": ["full color"], "color_layout": "full_color",
                 "attributes": {"hair_color": "blonde"}, "description": "blonde girl"}, None),
            "nhentai:1002": librarian.build_visual_record(
                "nhentai", "1002", "Mono Two",
                {"tags": ["monochrome"], "color_layout": "monochrome",
                 "attributes": {}, "description": "gray school girl"}, None),
        })
        return root

    def test_batch_scans_multiple_thumbnails_in_one_call(self):
        MockKobold.chat_content = json.dumps([
            {"key": "nhentai:1001", "match_score": 9,
             "matched_attributes": ["blonde"], "missing": [], "verdict": "yes"},
            {"key": "nhentai:1002", "match_score": 3,
             "matched_attributes": [], "missing": ["blonde"], "verdict": "no"},
        ])
        with tempfile.TemporaryDirectory() as d:
            root = self._root_with_sidecars(d)
            self.run_main(["find", "--memory", "blonde girl outdoors",
                           "--library-dir", str(root), "--url", self.base,
                           "--batch", "2"])
            self.assertEqual(len(MockKobold.requests), 1)
            content = MockKobold.requests[0]["payload"]["messages"][-1]["content"]
            self.assertEqual(
                sum(1 for c in content if c["type"] == "image_url"), 2)
            self.assertIn("blonde girl outdoors",
                          next(c["text"] for c in content if c["type"] == "text"))
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual(out["results"][0]["key"], "nhentai:1001")
            self.assertEqual(out["results"][0]["match_score"], 9)

    def test_exclude_tags_drops_before_vision(self):
        MockKobold.chat_content = json.dumps(
            {"match_score": 7, "matched_attributes": [], "missing": [],
             "verdict": "only mono left"})
        with tempfile.TemporaryDirectory() as d:
            root = self._root_with_sidecars(d)
            self.run_main(["find", "--memory", "girl",
                           "--library-dir", str(root), "--url", self.base,
                           "--exclude-tags", "full color", "--batch", "2"])
            # 1001 dropped by stage-1 tag exclusion -> single-candidate path
            self.assertEqual(len(MockKobold.requests), 1)
            content = MockKobold.requests[0]["payload"]["messages"][-1]["content"]
            self.assertEqual(
                sum(1 for c in content if c["type"] == "image_url"), 1)
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual([r["key"] for r in out["results"]],
                             ["nhentai:1002"])
            self.assertEqual(out["exclude_tags"], ["full color"])

    def test_text_only_makes_no_model_calls(self):
        # deliberately NO --url: text-only ranking must not resolve an endpoint at all
        with tempfile.TemporaryDirectory() as d:
            root = self._root_with_sidecars(d)
            self.run_main(["find", "--memory", "gray school girl",
                           "--library-dir", str(root),
                           "--text-only"])
            self.assertEqual(MockKobold.requests, [])
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual(len(out["results"]), 2)

    def test_rerank_selects_before_vision(self):
        # stage 1.5: first call is a TEXT-only title+tag rerank; vision only
        # ever sees the single candidate the rerank picked.
        MockKobold.chat_content = [
            json.dumps([{"key": "nhentai:1002", "match_score": 9,
                         "verdict": "the mono one"}]),
            json.dumps({"match_score": 8, "matched_attributes": [], "missing": [],
                        "verdict": "vision agrees"}),
        ]
        with tempfile.TemporaryDirectory() as d:
            root = self._root_with_sidecars(d)
            self.run_main(["find", "--memory", "gray school girl",
                           "--library-dir", str(root), "--url", self.base,
                           "--scan", "1", "--rerank", "10"])
            self.assertEqual(len(MockKobold.requests), 2)
            first = MockKobold.requests[0]["payload"]["messages"][-1]["content"]
            self.assertIsInstance(first, str)          # text-only: no image parts
            self.assertIn("Colored One", first)        # titles+tags were fed to the model
            self.assertIn("gray school girl", first)
            second = MockKobold.requests[1]["payload"]["messages"][-1]["content"]
            self.assertEqual(sum(1 for p in second if p["type"] == "image_url"), 1)
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual([r["key"] for r in out["results"]], ["nhentai:1002"])
            self.assertEqual(out["results"][0]["match_score"], 8)  # vision rescoring

    def test_rerank_chunks_windows(self):
        # RERANK_CHUNK=1 forces one text-only call per candidate: library size
        # scales the NUMBER of bounded windows, never the per-request context.
        MockKobold.chat_content = [
            json.dumps([{"key": "nhentai:1001", "match_score": 5, "verdict": "a"}]),
            json.dumps([{"key": "nhentai:1002", "match_score": 9, "verdict": "b"}]),
            json.dumps([{"key": "nhentai:1003", "match_score": 7, "verdict": "c"}]),
            json.dumps([{"key": "nhentai:1002", "match_score": 9,
                         "matched_attributes": [], "missing": [], "verdict": "best"},
                        {"key": "nhentai:1003", "match_score": 6,
                         "matched_attributes": [], "missing": [], "verdict": "second"}]),
        ]
        old = librarian.RERANK_CHUNK
        librarian.RERANK_CHUNK = 1
        self.addCleanup(setattr, librarian, "RERANK_CHUNK", old)
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1001, 999, "One", [1]),
                                         (1002, 998, "Two", [2]),
                                         (1003, 997, "Three", [])])
            spath = root / "library" / "visual-tags" / "nhentai.jsonl"
            librarian.save_sidecar(spath, {
                f"nhentai:{g}": librarian.build_visual_record(
                    "nhentai", g, t, {"tags": [], "color_layout": "monochrome",
                                      "attributes": {}, "description": ""}, None)
                for g, t in ((1001, "One"), (1002, "Two"), (1003, "Three"))})
            self.run_main(["find", "--memory", "best one",
                           "--library-dir", str(root), "--url", self.base,
                           "--rerank", "3", "--scan", "2"])
            # 3 bounded text windows + 1 vision batch over the top-2 survivors
            self.assertEqual(len(MockKobold.requests), 4)
            for req in MockKobold.requests[:3]:
                c = req["payload"]["messages"][-1]["content"]
                self.assertIsInstance(c, str)          # every window is text-only
            last = MockKobold.requests[-1]["payload"]["messages"][-1]["content"]
            self.assertEqual(sum(1 for p in last if p["type"] == "image_url"), 2)
            out = json.loads(Path("find_results.json").read_text())
            # vision rescoring of the rerank survivors, ranked 9 > 6
            self.assertEqual([r["key"] for r in out["results"]],
                             ["nhentai:1002", "nhentai:1003"])

    def test_find_requires_index_in_legacy_mode(self):
        with tempfile.TemporaryDirectory() as d:
            plain = Path(d) / "flat"
            plain.mkdir()
            with self.assertRaises(SystemExit):
                self.run_main(["find", "--memory", "x",
                               "--library-dir", str(plain), "--url", self.base,
                               "--mode", "legacy"])


class TestFullCatalog(unittest.TestCase):
    """<site>.full.jsonl companion parsing + rich candidate fields (nh-dw PR #60)."""

    def test_full_catalog_preferred_over_base(self):
        with tempfile.TemporaryDirectory() as d:
            root, thumbs = make_nhdw_full_root(d, [
                full_entry(1001, "Alpha", authors=["Foo Bar"], genres=["romance"],
                           tags=["tag:romance", "artist:foo bar", "glasses"],
                           status="ongoing"),
                full_entry(1002, "Beta", authors=["Baz Qui"], genres=["horror"],
                           tags=["dark"], status="completed"),
            ])
            libdir, cats = librarian.detect_nhdw(root)
            self.assertEqual([p.name for p in cats], ["nhentai.full.jsonl"])
            cands = librarian.candidates_from_nhdw(root, libdir, cats)
            self.assertEqual(len(cands), 2)
            a = next(c for c in cands if c["key"] == "nhentai:1001")
            self.assertEqual(a["authors"], ["Foo Bar"])   # explicit authors win
            self.assertEqual(a["genres"], ["romance"])
            self.assertEqual(a["status"], "ongoing")
            self.assertIn("romance", a["tags"])           # ns prefix stripped
            self.assertIn("glasses", a["tags"])
            self.assertNotIn("artist:foo bar", a["tags"])
            self.assertEqual(a["image"], str(thumbs["1001"]))  # thumb_path wins

    def test_authors_derived_from_namespaced_tags(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_full_root(d, [
                full_entry(1003, "Gamma", authors=[],
                           tags=["artist:shy circle", "tag:vanilla"]),
            ])
            libdir, cats = librarian.detect_nhdw(root)
            cands = librarian.candidates_from_nhdw(root, libdir, cats)
            self.assertEqual(cands[0]["authors"], ["shy circle"])
            self.assertIn("shy circle", cands[0]["tags"])
            self.assertIn("vanilla", cands[0]["tags"])

    def test_thumb_path_falls_back_to_url_hash(self):
        with tempfile.TemporaryDirectory() as d:
            # entry without thumb_path: cover comes from thumbs/<sha256(url)> like base rows
            root, _ = make_nhdw_full_root(d, [
                full_entry(1004, "Delta", thumb_path=None),
            ])
            ent = full_entry(1004, "Delta", thumb_path=None)
            url = f"https://t.nhentai.net/galleries/{ent['media_id']}/thumb.jpg"
            digest = hashlib.sha256(url.encode()).hexdigest()
            p = root / "thumbs" / digest
            p.write_bytes(jpeg_bytes((10, 120, 200)))
            libdir, cats = librarian.detect_nhdw(root)
            cands = librarian.candidates_from_nhdw(root, libdir, cats)
            self.assertEqual(cands[0]["image"], str(p))

    def test_parse_full_catalog_rejects_bad_header(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "data" / "library"
            root.mkdir(parents=True)
            bad = root / "nhentai.full.jsonl"
            bad.write_text(json.dumps({"_meta": {"schema": 1, "kind": "rows",
                                                 "site": "nhentai"}}) + "\n"
                           + json.dumps(full_entry(1, "x")) + "\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                librarian.parse_full_catalog(bad)

    def test_base_rows_derive_authors_genres_from_ns(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "data"
            lib = root / "library"
            lib.mkdir(parents=True)
            tags = {1: {"_t": 1, "id": 1, "n": "full color", "c": 3, "ns": "tag"},
                    2: {"_t": 1, "id": 2, "n": "some artist", "c": 7, "ns": "artist"}}
            lines = [json.dumps({"_meta": {"schema": 1, "site": "nhentai",
                                           "count": 1, "tagCount": 2}})]
            lines += [json.dumps(t) for t in tags.values()]
            lines.append(json.dumps([1001, 999, "One", 24, 1700000000,
                                     [1, 2], "jpg"]))
            (lib / "nhentai.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            libdir, cats = librarian.detect_nhdw(root)
            self.assertEqual([p.name for p in cats], ["nhentai.jsonl"])
            cands = librarian.candidates_from_nhdw(root, libdir, cats)
            self.assertEqual(cands[0]["authors"], ["some artist"])
            self.assertEqual(cands[0]["genres"], ["full color"])
            self.assertEqual(cands[0]["status"], "")
            self.assertIn("some artist", cands[0]["tags"])


class TestRichFilters(LibrarianTest):
    """--author/--genre/--status: offline filters over the rich catalog."""

    def _full_root(self, d):
        root, _ = make_nhdw_full_root(d, [
            full_entry(1001, "Sunset Romance", authors=["Foo Bar"], genres=["romance"],
                       tags=["tag:romance"], status="ongoing"),
            full_entry(1002, "Iron Horror", authors=["Baz Qui"], genres=["horror"],
                       tags=["tag:horror"], status="completed"),
        ])
        return root

    def test_author_genre_status_filters(self):
        with tempfile.TemporaryDirectory() as d:
            root = self._full_root(d)
            self.run_main(["find", "--memory", "x", "--library-dir", str(root),
                           "--text-only", "--author", "foo", "--genre", "romance",
                           "--status", "ongoing"])
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual([r["key"] for r in out["results"]], ["nhentai:1001"])
            self.assertEqual(out["filters"],
                             {"author": "foo", "genre": "romance", "status": "ongoing"})
            self.assertEqual(out["recall"], 0)

    def test_status_filter_ignored_without_data(self):
        # positional-only catalog: no status anywhere -> filter must not nuke results
        with tempfile.TemporaryDirectory() as d:
            root, _ = make_nhdw_root(d, [(1001, 999, "One", [1]),
                                         (1002, 998, "Two", [])])
            self.run_main(["find", "--memory", "x", "--library-dir", str(root),
                           "--text-only", "--status", "ongoing"])
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual(len(out["results"]), 2)


class TestEmbedRecall(LibrarianTest):
    """embed -> .vecs.jsonl -> find --recall / --image funnel."""

    def _root(self, d):
        root, thumbs = make_nhdw_full_root(d, [
            full_entry(1001, "Mono Two", authors=["gray"], genres=["drama"],
                       tags=["school uniform"], status="unknown"),
            full_entry(1002, "Blonde Sundress", authors=["sunny"], genres=["romance"],
                       tags=["full color"], status="ongoing",
                       description="a blonde girl in a sundress outdoors"),
        ])
        return root, thumbs

    def _embed(self, root):
        self.run_main(["embed", "--library-dir", str(root), "--url", self.base])
        vp = root / "library" / "nhentai.vecs.jsonl"
        self.assertTrue(vp.is_file())
        MockKobold.log = []          # cache build traffic is setup, not the assertion
        MockKobold.embed_requests = []
        return vp

    def test_embed_writes_cache_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            vp = self._embed(root)
            # first run embedded both entries in ONE batched call
            # (embed_requests was reset by _embed — rebuild expectation below)
            lines = [json.loads(l) for l in vp.read_text().splitlines() if l.strip()]
            self.assertEqual(lines[0]["_meta"]["kind"], "vecs")
            self.assertEqual(lines[0]["_meta"]["dim"], EMBED_DIM)
            entries = {l["key"]: l["vec"] for l in lines[1:]}
            self.assertEqual(set(entries), {"nhentai:1001", "nhentai:1002"})
            norm = math.sqrt(sum(x * x for x in entries["nhentai:1001"]))
            self.assertAlmostEqual(norm, 1.0, places=3)
            # resume: both cached -> zero new embed calls
            self.run_main(["embed", "--library-dir", str(root), "--url", self.base])
            self.assertEqual(MockKobold.embed_requests, [])
            # drop one line -> exactly that entry re-embedded, others kept
            keep = [json.dumps(lines[0])] + [l for l in vp.read_text().splitlines()
                                             if l.strip() and "1001" not in l]
            vp.write_text("\n".join(keep) + "\n", encoding="utf-8")
            self.run_main(["embed", "--library-dir", str(root), "--url", self.base])
            self.assertEqual(len(MockKobold.embed_requests), 1)
            inputs = MockKobold.embed_requests[0]["payload"]["input"]
            self.assertEqual(len(inputs), 1)
            self.assertIn("Mono Two", inputs[0])
            lines = [json.loads(l) for l in vp.read_text().splitlines() if l.strip()]
            self.assertEqual(len(lines), 3)  # meta + both entries restored

    def test_embed_batches_inputs(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            self.run_main(["embed", "--library-dir", str(root), "--url", self.base,
                           "--batch", "1"])
            self.assertEqual(len(MockKobold.embed_requests), 2)  # 2 texts / batch 1
            self.assertEqual(len(MockKobold.embed_requests[0]["payload"]["input"]), 1)

    def test_recall_orders_candidates_before_vision(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            vp = self._embed(root)
            self.assertTrue(vp.is_file())
            MockKobold.chat_content = json.dumps(
                {"match_score": 8, "matched_attributes": [], "missing": [],
                 "verdict": "blonde confirmed"})
            # catalog order has Mono Two first; recall must promote Blonde Sundress
            self.run_main(["find", "--memory", "blonde sundress",
                           "--library-dir", str(root), "--url", self.base,
                           "--recall", "2", "--scan", "1"])
            kinds = [e["kind"] for e in MockKobold.log]
            self.assertEqual(kinds, ["embed", "chat"])  # query embed BEFORE vision
            self.assertIn("blonde sundress",
                          MockKobold.log[0]["payload"]["input"][0])
            vision = MockKobold.log[1]["payload"]["messages"][-1]["content"]
            self.assertEqual(sum(1 for p in vision if p["type"] == "image_url"), 1)
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual(out["recall"], 2)
            self.assertEqual([r["key"] for r in out["results"]], ["nhentai:1002"])

    def test_recall_without_cache_dies(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            buf = io.StringIO()
            with contextlib.redirect_stderr(buf):
                with self.assertRaises(SystemExit):
                    self.run_main(["find", "--memory", "blonde",
                                   "--library-dir", str(root), "--url", self.base,
                                   "--recall", "5"])
            self.assertIn("embed", buf.getvalue())

    def test_text_only_with_recall_dies(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            with self.assertRaises(SystemExit):
                self.run_main(["find", "--memory", "blonde",
                               "--library-dir", str(root), "--text-only",
                               "--recall", "5"])

    def test_image_query_describes_embeds_then_scans(self):
        with tempfile.TemporaryDirectory() as d:
            root, _ = self._root(d)
            self._embed(root)
            MockKobold.chat_content = [
                "a blonde girl in a sundress standing outdoors",
                json.dumps({"match_score": 9, "matched_attributes": [], "missing": [],
                            "verdict": "yes"}),
            ]
            qimg = Path(d) / "query.jpg"
            qimg.write_bytes(jpeg_bytes((250, 200, 120)))
            self.run_main(["find", "--memory", "", "--image", str(qimg),
                           "--library-dir", str(root), "--url", self.base,
                           "--scan", "1"])
            kinds = [e["kind"] for e in MockKobold.log]
            self.assertEqual(kinds, ["chat", "embed", "chat"])
            describe = MockKobold.log[0]["payload"]["messages"][-1]["content"]
            self.assertTrue(any(p.get("type") == "image_url" for p in describe))
            self.assertIn("search query",
                          next(p["text"] for p in describe if p["type"] == "text"))
            caption = MockKobold.log[1]["payload"]["input"][0]
            self.assertIn("blonde", caption)
            vision = MockKobold.log[2]["payload"]["messages"][-1]["content"]
            self.assertEqual(sum(1 for p in vision if p["type"] == "image_url"), 1)
            out = json.loads(Path("find_results.json").read_text())
            self.assertEqual(out["recall"], 60)  # --image implies DEFAULT_RECALL
            self.assertTrue(out["memory"].startswith("a blonde girl"))
            self.assertEqual([r["key"] for r in out["results"]], ["nhentai:1002"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
