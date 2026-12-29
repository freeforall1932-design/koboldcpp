#!/usr/bin/env python3
"""Offline unit tests for sorter.py.

No network, no real model: a local ThreadingHTTPServer mocks KoboldCpp's
  GET  /api/extra/version    -> capability JSON
  POST /v1/chat/completions  -> SSE with scripted content
Mihon backup rewriting, the rules engine, ComicInfo.xml merging, the media
folder flow and resume behaviour are exercised against fixtures in temp dirs.

Run:  python3 library-app/tests/test_sorter.py
"""
import ast
import contextlib
import errno
import gzip
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import importlib.util
import tempfile
import threading
import tomllib
import time
import urllib.error
import urllib.request
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import librarian  # noqa: E402
import sorter  # noqa: E402
import library_sorter.journal as journal_mod  # noqa: E402

HAVE_PIL = importlib.util.find_spec("PIL") is not None

librarian.RETRY_BASE_SLEEP = 0

def owning_module(name):
    """The `library_sorter` module that actually reads `name`.

    `sorter` is a facade: a test that patches `sorter.SOMETHING` replaces the facade's
    binding while the code keeps reading its own module's global, so the patch would
    silently do nothing. Everything that patches a module-level name goes through here.
    """
    target = getattr(sorter, name)
    for module_name in sorter.__all_modules__:
        module = importlib.import_module("library_sorter." + module_name)
        if vars(module).get(name) is target:
            return module
    raise AssertionError(f"{name} is not read from any library_sorter module")


def patch_owner(name, **kwargs):
    module = owning_module(name)
    return unittest.mock.patch.object(module, name, **kwargs)


# the retry knob belongs to the model call it throttles, not to the facade that re-exports it
owning_module("RETRY_SLEEP").RETRY_SLEEP = 0



# --------------------------------------------------------------------------- #
# mock KoboldCpp
# --------------------------------------------------------------------------- #

class MockKobold(BaseHTTPRequestHandler):
    version_payload = {"version": "test-1", "llm": True, "vision": True,
                       "embeddings": False, "jinja": True, "protected": False}
    chat_content = "{}"
    model_list = {"data": [{"id": "Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K"}]}
    context_length = {"value": 16384}
    requests = []
    auth_headers = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/api/extra/version":
            body = json.dumps(type(self).version_payload).encode()
        elif self.path == "/api/extra/true_max_context_length":
            body = json.dumps(type(self).context_length).encode()
        elif self.path == "/v1/models":
            body = json.dumps(type(self).model_list).encode()
        elif self.path.startswith("/thumb/"):
            body = png_bytes(8, 8)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        type(self).requests.append(payload)
        type(self).auth_headers.append(self.headers.get("Authorization"))
        content = type(self).chat_content
        if isinstance(content, list):
            content = content.pop(0) if len(content) > 1 else content[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        third = max(1, len(content) // 3)
        for chunk in (content[:third], content[third:2 * third], content[2 * third:]):
            self.wfile.write(
                f"data: {json.dumps({'choices': [{'delta': {'content': chunk}}]})}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


class MockSecondKobold(MockKobold):
    """The escalation endpoint: same protocol, its own replies and request log."""

    chat_content = "{}"
    requests = []
    auth_headers = []


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #

def png_bytes(width, height, color=(30, 60, 90)):
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def manga_bytes(source=1, url="m/1", title="Title", genres=(), description="",
                author="", artist="", thumb="", categories=(), favorite=None,
                notes="", extra=()):
    fields = [(1, 0, source), (2, 2, url), (3, 2, title)]
    if artist:
        fields.append((4, 2, artist))
    if author:
        fields.append((5, 2, author))
    if description:
        fields.append((6, 2, description))
    for genre in genres:
        fields.append((7, 2, genre))
    fields.append((8, 0, 2))
    if thumb:
        fields.append((9, 2, thumb))
    fields.append((13, 0, 1600000000000))
    fields.append((16, 2, sorter.pb_encode([(1, 2, "ch/1"), (2, 2, "Chapter 1")])))
    for order in categories:
        fields.append((17, 0, order))
    if favorite is not None:
        fields.append((100, 0, 1 if favorite else 0))
    if notes:
        fields.append((110, 2, notes))
    fields.extend(extra)
    return sorter.pb_encode(fields)


def category_bytes(name, order, flags=0):
    fields = [(1, 2, name), (2, 0, order)]
    if flags:
        fields.append((100, 0, flags))
    return sorter.pb_encode(fields)


def backup_bytes(mangas, categories=(), sources=(), prefs=(), container="gzip"):
    fields = [(1, 2, m) for m in mangas]
    fields += [(2, 2, category_bytes(name, order)) for name, order in categories]
    fields += [(101, 2, sorter.pb_encode([(1, 2, name), (2, 0, sid)]))
               for name, sid in sources]
    fields += [(104, 2, payload) for payload in prefs]
    proto = sorter.pb_encode(fields)
    return sorter.wrap_backup(proto, container), proto


def write_rules(path, buckets, **extra):
    spec = {"version": 1, "default_bucket": "Unsorted", "mode": "offline",
            "buckets": buckets}
    spec.update(extra)
    Path(path).write_text(json.dumps(spec), encoding="utf-8")
    return path


def fields_by_number(proto):
    return sorter.pb_fields(proto)


def manga_list(proto):
    return sorter.MihonBackup(proto).mangas


# --------------------------------------------------------------------------- #
# base
# --------------------------------------------------------------------------- #

class SorterTest(unittest.TestCase):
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
        MockKobold.model_list = {"data": [{"id": "Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K"}]}
        MockKobold.context_length = {"value": 16384}
        MockKobold.version_payload = {"version": "test-1", "llm": True, "vision": True,
                                      "embeddings": False, "jinja": True, "protected": False}
        MockKobold.requests = []
        MockKobold.auth_headers = []
        librarian.API_KEY = None
        librarian.API_ORIGIN = None
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self._cwd = os.getcwd()
        os.chdir(self.dir)
        self.addCleanup(os.chdir, self._cwd)

    def run_sorter(self, argv):
        sorter.main(argv)

    def quiet(self):
        return contextlib.redirect_stdout(io.StringIO())


# --------------------------------------------------------------------------- #
# protobuf + container
# --------------------------------------------------------------------------- #

class TestProtobuf(unittest.TestCase):
    def test_varint_roundtrip_and_limits(self):
        for value in (0, 1, 127, 128, 300, 2 ** 32, 2 ** 63 - 1):
            encoded = sorter.pb_varint(value)
            self.assertEqual(sorter._pb_read_varint(encoded, 0)[0], value)
        with self.assertRaises(ValueError):
            sorter.pb_varint(-1)
        with self.assertRaises(ValueError):
            sorter._pb_read_varint(b"\x80", 0)

    def test_fields_preserve_wire_order_and_unknown_numbers(self):
        fields = [(1, 2, "title"), (17, 0, 3), (110, 2, "note"), (105, 0, 2),
                  (123, 5, b"\x01\x02\x03\x04")]
        encoded = sorter.pb_encode(fields)
        # length-delimited payloads decode back as bytes; numbers stay numbers
        self.assertEqual(sorter.pb_fields(encoded),
                         [(1, 2, b"title"), (17, 0, 3), (110, 2, b"note"), (105, 0, 2),
                          (123, 5, b"\x01\x02\x03\x04")])

    def test_truncated_message_raises(self):
        encoded = sorter.pb_encode([(1, 2, "abcdef")])
        with self.assertRaises(ValueError):
            sorter.pb_fields(encoded[:-2])


class TestContainer(unittest.TestCase):
    def test_gzip_raw_and_zip(self):
        blob, proto = backup_bytes([manga_bytes()], categories=[("Read", 1)])
        self.assertEqual(sorter.unwrap_backup(blob), (proto, "gzip"))
        self.assertEqual(sorter.unwrap_backup(proto), (proto, "proto"))
        zipped = sorter.wrap_backup(proto, "zip")
        self.assertEqual(sorter.unwrap_backup(zipped), (proto, "zip"))

    def test_wrap_is_deterministic(self):
        _blob, proto = backup_bytes([manga_bytes()])
        self.assertEqual(sorter.wrap_backup(proto), sorter.wrap_backup(proto))

    def test_rejects_foreign_files(self):
        with self.assertRaises(ValueError):
            sorter.unwrap_backup(b"hello world, not a backup")


# --------------------------------------------------------------------------- #
# mihon backup rewriting
# --------------------------------------------------------------------------- #

class TestMihonOffline(SorterTest):
    def build(self):
        mangas = [
            manga_bytes(url="m/1", title="Fluffy Romance", genres=["Romance"],
                        categories=[3], notes="keep me"),
            manga_bytes(url="m/2", title="Something Odd", genres=["Horror"]),
        ]
        blob, proto = backup_bytes(mangas, categories=[("Read", 3)],
                                   sources=[("MangaDex", 2499283573021220255)])
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Romance", "priority": 10, "any": {"genre": ["romance"]}},
            {"name": "Horror", "priority": 10, "any": {"genre": ["horror"]}},
        ])
        return path, rules, proto

    def test_sort_creates_categories_and_keeps_everything_else(self):
        backup_path, rules, _proto = self.build()
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        self.assertTrue(out.is_file())
        proto, container = sorter.unwrap_backup(out.read_bytes())
        self.assertEqual(container, "gzip")
        backup = sorter.MihonBackup(proto)
        self.assertEqual(len(backup.mangas), 2)

        by_name = {c.name: c.order for c in backup.categories}
        self.assertIn("Read", by_name)                      # existing category survives
        self.assertIn("Romance", by_name)
        self.assertIn("Horror", by_name)
        self.assertNotEqual(by_name["Read"], by_name["Romance"])

        first, second = backup.mangas
        self.assertEqual(first.title, "Fluffy Romance")
        self.assertIn(by_name["Read"], first.categories)     # old membership kept
        self.assertIn(by_name["Romance"], first.categories)  # new one appended
        self.assertIn(by_name["Horror"], second.categories)
        # untouched fields: notes (110), chapters (16), status (8), dateAdded (13)
        self.assertEqual(sorter.pb_text(first.fields, 110), "keep me")
        self.assertEqual(len(sorter.pb_all(first.fields, 16)), 1)
        self.assertEqual(sorter.pb_int(first.fields, 8), 2)

        # sources (101) still present
        self.assertTrue(any(fno == 101 for fno, _wt, _v in backup.fields))

    def test_report_and_cache_are_written(self):
        backup_path, rules, _proto = self.build()
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        report = Path(str(out) + ".report.jsonl")
        self.assertTrue(report.is_file())
        rows = [json.loads(line) for line in report.read_text().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["bucket"] for row in rows}, {"Romance", "Horror"})

    def test_dry_run_writes_no_backup(self):
        backup_path, rules, _proto = self.build()
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline", "--dry-run"])
        self.assertFalse(out.exists())

    def test_refuses_to_overwrite_the_input_backup(self):
        backup_path, rules, _proto = self.build()
        with self.quiet(), self.assertRaises(SystemExit):
            self.run_sorter(["mihon", "--backup", str(backup_path),
                             "--out", str(backup_path), "--rules", str(rules),
                             "--mode", "offline"])

    def test_non_library_entries_are_skipped_by_default(self):
        mangas = [
            manga_bytes(url="m/1", title="In Library", genres=["Romance"]),
            manga_bytes(url="m/2", title="Read Only", genres=["Romance"], favorite=False),
        ]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Romance", "any": {"genre": ["romance"]}}])
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        order = {c.name: c.order for c in backup.categories}["Romance"]
        self.assertIn(order, backup.mangas[0].categories)
        self.assertEqual(backup.mangas[1].categories, [])   # untouched

        # ...and included when asked for
        out2 = self.dir / "out-all.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out2),
                             "--rules", str(rules), "--mode", "offline", "--all-entries"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out2.read_bytes())[0])
        self.assertIn(order, backup.mangas[1].categories)

    def test_unknown_category_order_still_dangles_without_aborting(self):
        # a backup that already references an order it never defines must not fail
        mangas = [manga_bytes(url="m/1", title="A", genres=["Romance"], categories=[99])]
        blob, _proto = backup_bytes(mangas, categories=[("Read", 3)])
        path = self.dir / "partial.tachibk"
        path.write_bytes(blob)
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Romance", "any": {"genre": ["romance"]}}])
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        self.assertEqual(backup.mangas[0].categories.count(99), 1)  # left alone


class TestMihonRestoreSemantics(SorterTest):
    """Replay Mihon's own restore resolution: order -> category name -> DB id."""

    @staticmethod
    def simulate_restore(proto, db_categories):
        """CategoriesRestorer inserts missing names first, then MangaRestorer maps."""
        backup = sorter.MihonBackup(proto)
        name_by_order = {c.order: c.name for c in backup.categories}
        db_by_name = dict(db_categories)  # {"Read": 5}
        next_id = max(db_by_name.values(), default=0) + 1
        for category in sorted(backup.categories, key=lambda c: c.order):
            if category.name not in db_by_name:
                db_by_name[category.name] = next_id
                next_id += 1
        resolved = {}
        for manga in backup.mangas:
            resolved[manga.key] = [db_by_name[name_by_order[order]]
                                   for order in manga.categories
                                   if order in name_by_order and name_by_order[order] in db_by_name]
        return backup, resolved, name_by_order

    def test_memberships_and_pre_existing_categories_resolve(self):
        mangas = [
            manga_bytes(url="m/1", title="Series", genres=["Drama", "Romance"],
                        categories=[1], notes="x"),
            manga_bytes(url="m/2", title="Doujin", genres=["Doujinshi"]),
        ]
        # root-level unknown fork fields (106 extension store) must survive untouched
        blob, _proto = backup_bytes(mangas, categories=[("Read", 1)],
                                    prefs=[sorter.pb_encode([(3, 2, "dark theme")])])
        proto = gzip.decompress(blob)
        proto = sorter.pb_encode(sorter.pb_fields(proto)
                                 + [(106, 2, sorter.pb_encode([(1, 2, "keiyoushi")]))])
        path = self.dir / "in.tachibk"
        path.write_bytes(gzip.compress(proto, mtime=0))
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Romance", "priority": 10, "any": {"genre": ["romance"]}},
            {"name": "Doujin", "priority": 10, "any": {"genre": ["doujinshi"]}},
        ])
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])

        restored_proto = sorter.unwrap_backup(out.read_bytes())[0]
        backup, resolved, name_by_order = self.simulate_restore(
            restored_proto, {"Read": 5})  # "Read" already exists in the app

        self.assertIn(106, [fno for fno, _wt, _v in backup.fields])
        # the pre-existing category is reused, not duplicated
        self.assertEqual([c.name for c in backup.categories].count("Read"), 1)
        self.assertEqual(len(resolved["1:m/1"]), 2)          # Read + Romance resolve
        self.assertEqual(len(resolved["1:m/2"]), 1)          # Doujin
        self.assertNotIn(6, resolved["1:m/2"])
        self.assertEqual(sorter.pb_text(backup.mangas[0].fields, 110), "x")
        self.assertTrue(all(len(ids) == len(set(ids)) for ids in resolved.values()))

    def test_categories_written_before_manga_are_still_understood(self):
        # a hand-made or older-tool backup may put category rows first
        mangas = [manga_bytes(url="m/1", title="A", genres=["Romance"], categories=[1])]
        fields = [(2, 2, category_bytes("Read", 1)),
                  (1, 2, mangas[0]),
                  (101, 2, sorter.pb_encode([(1, 2, "MangaDex"), (2, 0, 1)]))]
        path = self.dir / "in.tachibk"
        path.write_bytes(gzip.compress(sorter.pb_encode(fields), mtime=0))
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Romance", "any": {"genre": ["romance"]}}])
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        proto = sorter.unwrap_backup(out.read_bytes())[0]
        backup, resolved, _names = self.simulate_restore(proto, {"Read": 5, "Romance": 6})
        self.assertEqual(len(resolved["1:m/1"]), 2)


# --------------------------------------------------------------------------- #
# rules engine
# --------------------------------------------------------------------------- #

class TestRules(unittest.TestCase):
    def rules(self, buckets, **extra):
        spec = {"default_bucket": "Unsorted", "buckets": buckets}
        spec.update(extra)
        return sorter.RuleSet(spec)

    def hay(self, genres=(), title="", text="", **kwargs):
        hay = sorter.Haystack()
        for genre in genres:
            hay.add("genre", genre)
        if title:
            hay.add_text(title)
        if text:
            hay.add_text(text)
        for key, values in kwargs.items():
            for value in values:
                hay.add(key, value)
        return hay.freeze()

    def test_priority_and_specificity(self):
        rules = self.rules([
            {"name": "Broad", "priority": 1, "any": {"genre": ["romance"]}},
            {"name": "Narrow", "priority": 5, "any": {"genre": ["romance", "comedy"]}},
        ])
        # priority dominates, matched-term count only breaks ties
        self.assertEqual(rules.match(self.hay(genres=["romance", "comedy"]))[0].name,
                         "Narrow")
        # "romance" alone still scores Narrow (priority 5) over Broad (priority 1)
        self.assertEqual(rules.match(self.hay(genres=["romance"]))[0].name, "Narrow")

    def test_matched_term_count_breaks_priority_ties(self):
        rules = self.rules([
            {"name": "One", "priority": 5, "any": {"genre": ["romance"]}},
            {"name": "Two", "priority": 5, "any": {"genre": ["romance", "comedy"]}},
        ])
        self.assertEqual(rules.match(self.hay(genres=["romance", "comedy"]))[0].name, "Two")
        self.assertEqual(rules.match(self.hay(genres=["romance"]))[0].name, "One")

    def test_none_blocks_a_match(self):
        rules = self.rules([
            {"name": "Vanilla", "priority": 10, "any": {"genre": ["romance"]},
             "none": {"tag": ["guro"]}},
        ])
        self.assertEqual(rules.match(self.hay(genres=["romance"]))[0].name, "Vanilla")
        self.assertIsNone(rules.match(self.hay(genres=["romance"], tag=["guro"]))[0])

    def test_all_terms_required(self):
        rules = self.rules([
            {"name": "Both", "all": {"genre": ["romance"], "tag": ["vanilla"]}},
        ])
        self.assertIsNone(rules.match(self.hay(genres=["romance"]))[0])
        self.assertEqual(rules.match(self.hay(genres=["romance"], tag=["vanilla"]))[0].name,
                         "Both")

    def test_regex_terms_and_bare_terms(self):
        rules = self.rules([
            {"name": "Vol", "any": ["re:vol\\.\\s*\\d+"]},
            {"name": "Bare", "any": ["wholesome"]},
        ])
        self.assertEqual(rules.match(self.hay(title="Series Vol. 12"))[0].name, "Vol")
        self.assertEqual(rules.match(self.hay(text="a wholesome little story"))[0].name,
                         "Bare")

    def test_word_boundaries(self):
        rules = self.rules([{"name": "Art", "any": ["art"]}])
        self.assertIsNone(rules.match(self.hay(text="artwork everywhere"))[0])
        self.assertEqual(rules.match(self.hay(text="cover art"))[0].name, "Art")

    def test_catch_all_bucket_matches_last(self):
        rules = self.rules([
            {"name": "Catch", "priority": 0},
            {"name": "Genre", "priority": 1, "any": {"genre": ["horror"]}},
        ])
        self.assertEqual(rules.match(self.hay(genres=["horror"]))[0].name, "Genre")
        self.assertEqual(rules.match(self.hay())[0].name, "Catch")

    def test_default_media_rules_cover_typical_labels(self):
        rules = sorter.RuleSet(sorter.default_rules("media"))

        def bucket(subject=None, content=None, dimension=None, tags=()):
            hay = sorter.Haystack()
            for key, value in (("subject", subject), ("content", content),
                               ("dimension", dimension)):
                if value:
                    hay.add(key, value)
            for tag in tags:
                hay.add("tag", tag)
            return rules.match(hay.freeze())[0]

        self.assertEqual(bucket(subject="character", dimension="2d").name, "Characters")
        self.assertEqual(bucket(content="stock_chart").name, "Charts & Data")
        self.assertEqual(bucket(content="manga_page").name, "Manga & Comics")
        self.assertEqual(bucket(subject="text_document").name, "Screenshots & Text")
        self.assertEqual(bucket(dimension="real_life", content="photo").name, "Photographs")
        self.assertIsNone(bucket())


# --------------------------------------------------------------------------- #
# ComicInfo.xml
# --------------------------------------------------------------------------- #

class TestComicInfo(SorterTest):
    def test_creates_and_merges(self):
        folder = self.dir / "Local Title"
        folder.mkdir()
        target = folder / sorter.COMICINFO_NAME
        target.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<ComicInfo xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
            "<Series>Local Title</Series><Writer>Someone</Writer>"
            "<Genre>Action, Romance</Genre></ComicInfo>\n", encoding="utf-8")
        sorter.update_comicinfo(folder, genres=["Doujin"], tags=["ecchi", "vanilla"])
        root = ET.parse(target).getroot()
        self.assertEqual(root.findtext("Genre"), "Action, Romance, Doujin")
        self.assertEqual(root.findtext("Tags"), "ecchi, vanilla")
        self.assertEqual(root.findtext("Series"), "Local Title")   # untouched
        self.assertEqual(root.findtext("Writer"), "Someone")

        # second pass is idempotent: no duplicated genres
        sorter.update_comicinfo(folder, genres=["Doujin"], tags=["vanilla"])
        root = ET.parse(target).getroot()
        self.assertEqual(root.findtext("Genre"), "Action, Romance, Doujin")
        self.assertEqual(root.findtext("Tags"), "ecchi, vanilla")

    def test_broken_xml_is_kept_and_replaced(self):
        folder = self.dir / "Broken"
        folder.mkdir()
        target = folder / sorter.COMICINFO_NAME
        target.write_text("<ComicInfo><Genre>unclosed", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            sorter.update_comicinfo(folder, genres=["Manga"])
        self.assertTrue((folder / (sorter.COMICINFO_NAME + ".broken")).exists())
        self.assertEqual(ET.parse(target).getroot().findtext("Genre"), "Manga")


# --------------------------------------------------------------------------- #
# image probing
# --------------------------------------------------------------------------- #

class TestProbe(unittest.TestCase):
    def test_png_dimensions_and_buckets(self):
        with tempfile.TemporaryDirectory() as tmp:
            wide = Path(tmp) / "wide.png"
            wide.write_bytes(png_bytes(64, 32))
            info = sorter.probe_image(wide)
            self.assertEqual((info["w"], info["h"]), (64, 32))
            self.assertEqual(info["aspect"], "wide")
            self.assertEqual(info["size"], "small")

            tall = Path(tmp) / "tall.png"
            tall.write_bytes(png_bytes(10, 40))
            self.assertEqual(sorter.probe_image(tall)["aspect"], "tall")

            square = Path(tmp) / "sq.png"
            square.write_bytes(png_bytes(16, 16))
            self.assertEqual(sorter.probe_image(square)["aspect"], "square")


class TestSuggestionPrompt(unittest.TestCase):
    """The interactive half of "recommend a new tag", without a terminal."""

    def found(self):
        return {
            "trading screens": {"name": "Trading Screens", "count": 4,
                                "keys": ["a", "b", "c", "d"], "why": []},
            "historical": {"name": "Historical", "count": 1,
                           "keys": ["e"], "why": []},
        }

    def args(self, **kwargs):
        from argparse import Namespace
        base = {"accept_min": 3, "accept_suggestions": False}
        base.update(kwargs)
        return Namespace(**base)

    def test_all_and_skip_by_flag(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(sorter.confirm_suggestions(
                self.found(), self.args(accept_suggestions=True), interactive=False,
                min_items=3), {"trading screens": "Trading Screens"})
            self.assertEqual(sorter.confirm_suggestions(
                self.found(), self.args(accept_suggestions=False), interactive=False,
                min_items=3), {})

    def test_interactive_accept_all(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch("builtins.input", return_value="a"):
            accepted = sorter.confirm_suggestions(self.found(), self.args(),
                                                  interactive=True)
        self.assertEqual(set(accepted.values()), {"Trading Screens", "Historical"})

    def test_interactive_pick_one_and_eof(self):
        with contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch("builtins.input", return_value="2"):
            accepted = sorter.confirm_suggestions(self.found(), self.args(),
                                                  interactive=True)
        # candidates are ordered by count desc: 1 = Trading Screens, 2 = Historical
        self.assertEqual(accepted, {"historical": "Historical"})
        with contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(sorter.confirm_suggestions(self.found(), self.args(),
                                                        interactive=True), {})

    def test_suggestions_matching_existing_buckets_are_ignored(self):
        decisions = {"a": sorter.make_decision("Unsorted", "model-unsure",
                                               suggest="Comics", review=True),
                     "b": sorter.make_decision("Unsorted", "model-unsure",
                                               suggest="Maps", review=True)}
        found = sorter.collect_suggestions(decisions, known_names=["Comics"])
        self.assertEqual(list(found), ["maps"])


# --------------------------------------------------------------------------- #
# mihon + model
# --------------------------------------------------------------------------- #

META_REPLY = json.dumps({"items": [
    {"index": 1, "bucket": "Manga", "confidence": 0.92, "why": "long form series",
     "suggest": {"name": None}},
]})

SUGGEST_REPLY = json.dumps({"items": [
    {"index": 1, "bucket": "UNSURE", "confidence": 0.2, "why": "historical niche",
     "suggest": {"name": "Historical", "because": "period setting"}},
]})


class TestMihonModel(SorterTest):
    def fixture(self):
        mangas = [manga_bytes(url="m/1", title="Some Series", genres=["Drama"]),
                  manga_bytes(url="m/2", title="Another Series", genres=["Drama"])]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Manga", "any": {"genre": ["manga"]}},
                             {"name": "Doujin", "any": {"genre": ["doujinshi"]}}])
        return path, rules

    def test_metadata_pass_assigns_bucket(self):
        backup_path, rules = self.fixture()
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 1, "bucket": "Manga", "confidence": 0.9, "why": "series"},
            {"index": 2, "bucket": "Manga", "confidence": 0.8, "why": "series"},
        ]})
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "2"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn("Manga", orders)
        for manga in backup.mangas:
            self.assertIn(orders["Manga"], manga.categories)
        # the metadata request carried the title and genres, not an image
        payload = MockKobold.requests[0]
        content = payload["messages"][-1]["content"]
        text = content if isinstance(content, str) else json.dumps(content)
        self.assertIn("Some Series", text)
        self.assertNotIn("image_url", text)

    def test_unusable_answer_never_stops_the_run(self):
        backup_path, rules = self.fixture()
        MockKobold.chat_content = "I'm sorry, I can't help with that."
        out = self.dir / "out.tachibk"
        with self.quiet(), contextlib.redirect_stderr(io.StringIO()):
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "2", "--no-download"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn("Unsorted", orders)          # default bucket was created
        for manga in backup.mangas:
            self.assertIn(orders["Unsorted"], manga.categories)

    def test_auto_accepted_suggestions_become_categories(self):
        backup_path, rules = self.fixture()
        MockKobold.chat_content = SUGGEST_REPLY
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "1",
                             "--auto", "--accept-suggestions", "--accept-min", "1"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn("Historical", orders)
        for manga in backup.mangas:
            self.assertIn(orders["Historical"], manga.categories)

    def test_unavailable_model_is_not_cached_as_a_decision(self):
        backup_path, rules = self.fixture()
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 1, "bucket": "UNSURE", "confidence": 0.1, "why": "no idea",
             "suggest": {"name": None}},
            {"index": 2, "bucket": "UNSURE", "confidence": 0.1, "why": "no idea",
             "suggest": {"name": None}},
        ]})
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "2"])
        cache_path = Path(str(out) + ".cache.jsonl")
        cached = (cache_path.read_text().splitlines()
                  if cache_path.exists() else [])
        self.assertEqual(cached, [])   # nothing review-flagged was frozen in

    def test_suggestions_rejected_without_the_flag(self):
        backup_path, rules = self.fixture()
        MockKobold.chat_content = SUGGEST_REPLY
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(backup_path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "1", "--auto"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        names = {c.name for c in backup.categories}
        self.assertNotIn("Historical", names)
        self.assertIn("Unsorted", names)


# --------------------------------------------------------------------------- #
# media mode
# --------------------------------------------------------------------------- #

MEDIA_REPLY_MANGA = json.dumps({"items": [{
    "index": 1, "subject": "text_document", "dimension": "2d",
    "content": "manga_page", "nsfw": "safe", "tags": ["panel", "speech bubble"],
    "caption": "a manga page with panels", "confidence": 0.9,
    "suggest_bucket": None}]})

MEDIA_REPLY_AMBIGUOUS = json.dumps({"items": [{
    "index": 1, "subject": "object", "dimension": "real_life", "content": "product_shot",
    "nsfw": "safe", "tags": ["bezel", "seam", "shadow"],
    "caption": "a boxy object, partly out of frame", "confidence": 0.55,
    "evidence": "bezel and a seam are visible; the rest is cut off",
    "alternatives": [{"subject": "scenery", "content": "photo", "p": 0.5}],
    "suggest_bucket": None}]})

def second_opinion_reply(bucket):
    """A shortlist reply: what `second_opinion` parses, as opposed to a batch envelope."""
    return json.dumps({
        "readings": [{"subject": "character", "content": "illustration",
                      "dimension": "2d", "p": 0.8, "because": "character art cover"},
                     {"subject": "text_document", "content": "cover", "dimension": "2d",
                      "p": 0.1, "because": "title lettering"}],
        "most_likely_present": 0.9, "bucket": bucket, "confidence": 0.85,
        "evidence": "one character, illustrated cover"})

SECOND_OPINION_REPLY = json.dumps({
    "readings": [
        {"subject": "object", "content": "product_shot", "dimension": "real_life",
         "p": 0.8, "because": "bezel, seam and a shadow consistent with a box"},
        {"subject": "scenery", "content": "photo", "dimension": "real_life",
         "p": 0.15, "because": "background blur"}],
    "most_likely_present": 0.9, "bucket": "Objects", "confidence": 0.85,
    "evidence": "three faces visible, the fourth is out of frame"})

MEDIA_REPLY_CHART = json.dumps({"items": [{
    "index": 1, "subject": "chart_ui", "dimension": "2d",
    "content": "stock_chart", "nsfw": "safe", "tags": ["candlestick", "grid"],
    "caption": "a trading chart", "confidence": 0.95, "suggest_bucket": None}]})


class TestTaxonomy(unittest.TestCase):
    """Per-bucket `tags`: the chips a browser page filters on, and where they come from."""

    def test_explicit_tags_win_and_are_normalised(self):
        ruleset = sorter.RuleSet({"buckets": [
            {"name": "Charts", "any": {"content": ["stock chart"]},
             "tags": ["Chart", "candlestick", "chart", " "]}]})
        self.assertEqual(ruleset.tags_for("Charts"), ["chart", "candlestick"])

    def test_derived_tags_come_from_the_bucket_terms(self):
        ruleset = sorter.RuleSet({"buckets": [
            {"name": "Street", "any": {"content": ["bus stop"], "subject": ["vehicle"]}}]})
        self.assertEqual(ruleset.tags_for("Street"), ["bus stop", "vehicle", "street"])

    def test_tags_for_falls_back_to_the_fuzzy_bucket_match(self):
        ruleset = sorter.RuleSet({"buckets": [
            {"name": "Charts & Data", "any": {"content": ["chart"]},
             "tags": ["chart", "graph"]}]})
        self.assertEqual(ruleset.tags_for("charts and data"), ["chart", "graph"])
        self.assertEqual(ruleset.tags_for(""), [])

    def test_the_taxonomy_document_lists_every_bucket(self):
        ruleset = sorter.RuleSet(sorter.default_rules("media"))
        doc = ruleset.taxonomy()
        self.assertEqual(doc["version"], 1)
        self.assertEqual([row["bucket"] for row in doc["buckets"]],
                         [bucket.name for bucket in ruleset.buckets])
        charts = next(row for row in doc["buckets"] if row["bucket"] == "Charts & Data")
        self.assertIn("candlestick", charts["tags"])
        self.assertFalse(charts["catch_all"])
        self.assertTrue(all(tag == tag.lower() for row in doc["buckets"] for tag in row["tags"]))

    def test_the_built_in_chips_are_short_and_unique(self):
        for kind in ("media", "mihon"):
            doc = sorter.RuleSet(sorter.default_rules(kind)).taxonomy()
            for row in doc["buckets"]:
                self.assertTrue(row["tags"], f"{kind}/{row['bucket']} publishes no tags")
                self.assertEqual(len(row["tags"]), len(set(row["tags"])))
                self.assertTrue(all(len(tag) <= 24 for tag in row["tags"]))


class TestMedia(SorterTest):
    def make_input(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "a_chart.png").write_bytes(png_bytes(80, 40))
        (folder / "b_page.png").write_bytes(png_bytes(40, 60))
        sub = folder / "nested"
        sub.mkdir()
        (sub / "art.png").write_bytes(png_bytes(32, 32))
        return folder

    def rules(self):
        return write_rules(self.dir / "rules.json", [
            {"name": "Charts", "priority": 20, "any": {"content": ["stock chart"]}},
            {"name": "Comics", "priority": 20, "any": {"content": ["manga page"]}},
            {"name": "Art", "priority": 5, "any": {"dimension": ["2d"]}},
        ])

    def test_copies_into_buckets_with_sidecars_and_manifest(self):
        folder = self.make_input()
        rules = self.rules()
        out = self.dir / "out"
        # files are walked in name order: a_chart, b_page, then nested/art
        MockKobold.chat_content = [MEDIA_REPLY_CHART, MEDIA_REPLY_MANGA, MEDIA_REPLY_MANGA]
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        self.assertTrue((out / "Comics" / "b_page.png").is_file())
        self.assertTrue((out / "Charts" / "a_chart.png").is_file())
        sidecar = out / "Comics" / "b_page.png.json"
        self.assertTrue(sidecar.is_file())
        payload = json.loads(sidecar.read_text())
        self.assertEqual(payload["bucket"], "Comics")
        self.assertEqual(payload["decision"]["meta"]["content"], "manga_page")
        manifest = [json.loads(line) for line in
                    (out / sorter.MANIFEST_NAME).read_text().splitlines()]
        self.assertEqual(len(manifest), 3)
        self.assertTrue((out / sorter.REPORT_NAME).is_file())
        # originals untouched (copy, not move)
        self.assertTrue((folder / "b_page.png").is_file())

    def test_sidecar_publishes_filter_tags_and_the_run_publishes_the_taxonomy(self):
        folder = self.make_input()
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Charts", "priority": 20, "any": {"content": ["stock chart"]},
             "tags": ["chart", "candlestick"]},
            {"name": "Comics", "priority": 20, "any": {"content": ["manga page"]},
             "tags": ["manga"]},
        ])
        out = self.dir / "out"
        MockKobold.chat_content = [MEDIA_REPLY_CHART, MEDIA_REPLY_MANGA, MEDIA_REPLY_MANGA]
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--sidecar"])
        sidecar = json.loads((out / "Charts" / "a_chart.png.json").read_text())
        self.assertEqual(sidecar["bucket_tags"], ["chart", "candlestick"])
        self.assertEqual(sidecar["tags"][:2], ["chart", "candlestick"],
                         "the bucket's chips come first, in rules order")
        self.assertIn("grid", sidecar["tags"], "the model's own visual tag is kept too")
        self.assertEqual(len(sidecar["tags"]), len(set(sidecar["tags"])))

        taxonomy = json.loads((out / sorter.TAXONOMY_NAME).read_text())
        self.assertEqual([row["bucket"] for row in taxonomy["buckets"]], ["Charts", "Comics"])
        self.assertEqual(taxonomy["buckets"][1]["tags"], ["manga"])

        rows = [json.loads(line) for line in
                (out / sorter.REPORT_NAME).read_text().splitlines()]
        self.assertTrue(all(row["tags"] for row in rows), "report rows are filterable too")
        chart = next(row for row in rows if row["src"].endswith("a_chart.png"))
        self.assertIn("candlestick", chart["tags"])

    def test_rerun_is_free_and_does_not_duplicate(self):
        folder = self.make_input()
        rules = self.rules()
        out = self.dir / "out"
        MockKobold.chat_content = MEDIA_REPLY_MANGA
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        first_calls = len(MockKobold.requests)
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        self.assertEqual(len(MockKobold.requests), first_calls)  # nothing re-asked
        self.assertEqual(len(list(out.rglob("*.png"))), 3)  # no duplicates on re-run

    def test_garbage_model_output_falls_back_and_continues(self):
        folder = self.make_input()
        rules = self.rules()
        out = self.dir / "out"
        MockKobold.chat_content = "Sorry, no."
        with self.quiet(), contextlib.redirect_stderr(io.StringIO()):
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        manifest = [json.loads(line) for line in
                    (out / sorter.MANIFEST_NAME).read_text().splitlines()]
        self.assertEqual(len(manifest), 3)                    # every file still filed
        self.assertEqual({row["bucket"] for row in manifest}, {"Unsorted"})

    def test_offline_mode_needs_no_endpoint(self):
        folder = self.make_input()
        rules = self.rules()
        out = self.dir / "out"
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline", "--limit", "1"])
        self.assertEqual(len(list(out.rglob("*.png"))), 1)

    def test_dry_run_writes_no_files(self):
        folder = self.make_input()
        rules = self.rules()
        out = self.dir / "out"
        MockKobold.chat_content = MEDIA_REPLY_CHART
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--dry-run"])
        self.assertEqual(list(out.rglob("*.png")), [])
        self.assertTrue((out / sorter.REPORT_NAME).is_file())

    def test_tree_layout_splits_by_dimension(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "art.png").write_bytes(png_bytes(30, 30))
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Art", "priority": 5, "any": {"dimension": ["2d", "3d"]}},
        ])
        out = self.dir / "out"
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "subject": "character", "dimension": "3d", "content": "illustration",
            "nsfw": "safe", "tags": ["render"], "caption": "a 3d character",
            "confidence": 0.9, "suggest_bucket": None}]})
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--layout", "tree"])
        self.assertTrue((out / "Art" / "3d" / "art.png").is_file())


# --------------------------------------------------------------------------- #
# robustness: labels, batching by index, ambiguity, escalation, caching
# --------------------------------------------------------------------------- #

class TestLabelCanon(unittest.TestCase):
    def test_synonyms_map_onto_the_schema(self):
        cases = {
            ("subject", "human"): "character",
            ("subject", "a single person"): "character",
            ("subject", "thing"): "object",
            ("subject", "background"): "scenery",
            ("subject", "subtitle text"): "text_document",
            ("subject", "trading screen"): "chart_ui",
            ("dimension", "real_life"): "real_life",
            ("dimension", "photograph"): "real_life",
            ("dimension", "3d render"): "3d",
            ("dimension", "cel shaded"): "2d",
            ("content", "candlestick chart"): "stock_chart",
            ("content", "comic page"): "manga_page",
            ("content", "app screenshot"): "ui_screenshot",
            ("content", "anime screenshot"): "anime_screenshot",
            ("nsfw", "nudity"): "explicit",
            ("nsfw", "suggestive"): "ecchi",
            ("nsfw", "not nsfw"): "safe",
        }
        for (kind, raw), expected in cases.items():
            self.assertEqual(sorter.canon_label(kind, raw), expected, f"{kind}:{raw}")

    def test_unknown_labels_are_kept_as_tags_not_guessed(self):
        meta = sorter.normalize_media_reply({"subject": "haunted toaster",
                                             "tags": ["metal"],
                                             "confidence": "0.7"})
        self.assertNotIn("subject", meta)
        self.assertIn("subject:haunted toaster", meta["tags"])
        self.assertEqual(meta["confidence"], 0.7)

    def test_probabilities_are_clamped(self):
        meta = sorter.normalize_media_reply({"confidence": 7,
                                             "alternatives": [{"p": -1, "subject": "object"}]})
        self.assertEqual(meta["confidence"], 1.0)

    def test_pick_reply_uses_the_models_own_index(self):
        block = [{"index": 2, "bucket": "B"}, {"index": 1, "bucket": "A"}]
        self.assertEqual(sorter.pick_reply(block, 0)["bucket"], "A")
        self.assertEqual(sorter.pick_reply(block, 1)["bucket"], "B")
        self.assertIsNone(sorter.pick_reply(block, 2))
        # no index at all: fall back to positional order
        self.assertEqual(sorter.pick_reply([{"bucket": "X"}], 0)["bucket"], "X")

    def test_ambiguity_needs_a_close_runner_up(self):
        close = {"confidence": 0.6, "alternatives": [{"p": 0.5}, {"p": 0.1}]}
        far = {"confidence": 0.9, "alternatives": [{"p": 0.2}]}
        self.assertTrue(sorter.looks_ambiguous(close))
        self.assertFalse(sorter.looks_ambiguous(far))
        self.assertFalse(sorter.looks_ambiguous({"confidence": None}))

    def test_fuzzy_bucket_names_still_resolve(self):
        rules = sorter.RuleSet({"buckets": [{"name": "Doujinshi", "any": ["x"]},
                                            {"name": "Manga", "any": ["y"]}]})
        self.assertEqual(rules.bucket_by_name("doujinshi").name, "Doujinshi")
        self.assertEqual(rules.bucket_by_name("Doujin").name, "Doujinshi")
        self.assertIsNone(rules.bucket_by_name("completely different"))

    def test_suggestion_near_duplicates_merge(self):
        decisions = {
            "a": sorter.make_decision("Other", "model-unsure", suggest="Trading Screens"),
            "b": sorter.make_decision("Other", "model-unsure", suggest="Trading Screen"),
        }
        found = sorter.collect_suggestions(decisions)
        self.assertEqual(len(found), 1)
        self.assertEqual(list(found.values())[0]["count"], 2)

    def test_slug_registry_keeps_colliding_bucket_names_apart(self):
        registry = sorter.SlugRegistry()
        self.assertEqual(registry.slug_for("A/B"), "A_B")
        self.assertEqual(registry.slug_for("A:B"), "A_B (2)")
        self.assertEqual(registry.slug_for("A/B"), "A_B")


class TestMediaRobustness(SorterTest):
    def one_image(self, name="pic.png"):
        folder = self.dir / "in"
        folder.mkdir(exist_ok=True)
        (folder / name).write_bytes(png_bytes(40, 40))
        return folder

    def test_rules_edit_rebuckets_without_another_model_call(self):
        folder = self.one_image()
        out = self.dir / "out"
        first = write_rules(self.dir / "rules.json", [
            {"name": "Comics", "priority": 20, "any": {"content": ["manga page"]}},
        ])
        MockKobold.chat_content = MEDIA_REPLY_MANGA
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(first), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate"])
        self.assertTrue((out / "Comics" / "pic.png").is_file())
        calls = len(MockKobold.requests)

        # same image, new policy: labels come from the cache, no model call
        second = write_rules(self.dir / "rules2.json", [
            {"name": "Bubbles", "priority": 20, "any": {"tag": ["speech bubble"]}},
        ])
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out / "v2"),
                             "--rules", str(second), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate", "--cache",
                             str(out / "sort-cache.jsonl")])
        self.assertEqual(len(MockKobold.requests), calls)
        self.assertTrue((out / "v2" / "Bubbles" / "pic.png").is_file())

    def test_ambiguous_picture_gets_a_second_opinion(self):
        folder = self.one_image()
        out = self.dir / "out"
        rules = self.dir / "rules.json"
        write_rules(rules, [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}},
            {"name": "Scenes", "priority": 10, "any": {"subject": ["scenery"]}},
        ])
        MockKobold.chat_content = [MEDIA_REPLY_AMBIGUOUS, SECOND_OPINION_REPLY]
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        self.assertEqual(len(MockKobold.requests), 2)      # first pass + escalation
        self.assertTrue((out / "Objects" / "pic.png").is_file())
        row = json.loads((out / sorter.REPORT_NAME).read_text().splitlines()[0])
        self.assertTrue(row["source"].endswith("+2nd"), row["source"])
        self.assertFalse(row["needs_review"])

    def test_no_escalate_makes_one_call_and_flags_review(self):
        folder = self.one_image()
        out = self.dir / "out"
        rules = self.dir / "rules.json"
        write_rules(rules, [{"name": "Objects", "priority": 20,
                             "any": {"subject": ["object"]}}])
        MockKobold.chat_content = MEDIA_REPLY_AMBIGUOUS
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate"])
        self.assertEqual(len(MockKobold.requests), 1)
        row = json.loads((out / sorter.REPORT_NAME).read_text().splitlines()[0])
        self.assertTrue(row["needs_review"])               # filed, but queued for review

    def test_batch_replies_are_matched_by_index_not_position(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "a.png").write_bytes(png_bytes(30, 30))
        (folder / "b.png").write_bytes(png_bytes(31, 31))
        out = self.dir / "out"
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Comics", "priority": 20, "any": {"content": ["manga page"]}},
            {"name": "Charts", "priority": 20, "any": {"content": ["stock chart"]}},
        ])
        # model answers out of order: index 2 first
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 2, "subject": "text_document", "dimension": "2d",
             "content": "manga_page", "nsfw": "safe", "tags": [], "confidence": 0.9},
            {"index": 1, "subject": "chart_ui", "dimension": "2d",
             "content": "stock_chart", "nsfw": "safe", "tags": [], "confidence": 0.9}]})
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "2", "--no-escalate"])
        self.assertTrue((out / "Comics" / "b.png").is_file())
        self.assertTrue((out / "Charts" / "a.png").is_file())

    def test_accepted_bucket_is_written_back_as_rules(self):
        folder = self.one_image()
        out = self.dir / "out"
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Comics", "priority": 20, "any": {"content": ["manga page"]}}])
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "subject": "object", "dimension": "3d", "content": "product_shot",
            "nsfw": "safe", "tags": ["bezel", "gloss"], "confidence": 0.9,
            "suggest_bucket": "Gadgets"}]})
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate", "--auto",
                             "--accept-suggestions", "--accept-min", "1"])
        self.assertTrue((out / "Gadgets" / "pic.png").is_file())
        learned = out / "learned-rules.json"
        self.assertTrue(learned.is_file())
        spec = json.loads(learned.read_text())
        gadget = [b for b in spec["buckets"] if b["name"] == "Gadgets"]
        self.assertTrue(gadget)
        self.assertEqual(gadget[0]["any"]["content"], ["product_shot"])
        self.assertIn("gloss", gadget[0]["any"]["tag"])

    def test_visionless_endpoint_is_refused_when_images_are_needed(self):
        folder = self.one_image()
        MockKobold.version_payload = {"version": "t", "llm": True, "vision": False}
        self.addCleanup(setattr, MockKobold, "version_payload",
                        {"version": "test-1", "llm": True, "vision": True,
                         "embeddings": False, "jinja": True, "protected": False})
        with self.quiet(), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            self.run_sorter(["media", "--input", str(folder),
                             "--out", str(self.dir / "out"), "--mode", "auto",
                             "--url", self.base])

    @unittest.skipUnless(HAVE_PIL, "Pillow needed to resize uploads")
    def test_large_uploads_are_downscaled(self):
        from PIL import Image
        big = self.dir / "big.png"
        Image.new("RGB", (1600, 900), (10, 20, 30)).save(big)
        item = sorter.prepare_image_item(big, max_side=256)
        self.assertIsInstance(item, tuple)
        self.assertEqual(item[0], "bytes")
        with Image.open(io.BytesIO(item[1])) as shrunk:
            self.assertLessEqual(max(shrunk.size), 256)
        self.assertEqual(sorter.prepare_image_item(big, 0), str(big))


class TestMihonRobustness(SorterTest):
    def test_metadata_unsure_escalates_to_the_cover(self):
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Manga", "priority": 5, "any": {"genre": ["manga"]}}])
        # the cover URL has to point at the live mock port
        mangas = [manga_bytes(url="m/1", title="Some Series", genres=["Drama"],
                              thumb=f"{self.base}/thumb/1.png")]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        MockKobold.chat_content = [
            json.dumps({"items": [{"index": 1, "bucket": "UNSURE", "confidence": 0.2,
                                   "why": "drama could be anything"}]}),
            json.dumps({"items": [{"index": 1, "bucket": "Manga", "confidence": 0.9,
                                   "why": "serialised cover layout"}]}),
        ]
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1"])
        self.assertGreaterEqual(len(MockKobold.requests), 2)
        payloads = json.dumps(MockKobold.requests)
        self.assertIn("image_url", payloads)
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn("Manga", orders)
        self.assertIn(orders["Manga"], backup.mangas[0].categories)

    def test_entries_without_urls_do_not_collide(self):
        mangas = [manga_bytes(url="", title="Alpha", genres=["Romance"]),
                  manga_bytes(url="", title="Beta", genres=["Horror"])]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Romance", "priority": 5, "any": {"genre": ["romance"]}}])
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "offline"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Romance"], backup.mangas[0].categories)
        self.assertNotIn(orders["Romance"], backup.mangas[1].categories)
        self.assertIn(orders["Unsorted"], backup.mangas[1].categories)

    def test_cached_decision_is_dropped_when_rules_change(self):
        mangas = [manga_bytes(url="m/1", title="Series", genres=["Drama"])]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        out = self.dir / "out.tachibk"
        first = write_rules(self.dir / "r1.json",
                            [{"name": "Manga", "priority": 5, "any": {"genre": ["manga"]}}])
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 1, "bucket": "Manga", "confidence": 0.9, "why": "series"}]})
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(first), "--mode", "metadata",
                             "--url", self.base, "--batch", "1"])
        calls = len(MockKobold.requests)
        # rename the bucket: the cached "Manga" answer must not be reused blindly
        second = write_rules(self.dir / "r2.json",
                             [{"name": "Series", "priority": 5, "any": {"genre": ["manga"]}}])
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 1, "bucket": "Series", "confidence": 0.9, "why": "series"}]})
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(second), "--mode", "metadata",
                             "--url", self.base, "--batch", "1"])
        self.assertGreater(len(MockKobold.requests), calls)
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        self.assertIn("Series", {c.name for c in backup.categories})


# --------------------------------------------------------------------------- #
# review: ambiguous items keep their bucket, grouped, and ask one yes/no question
# --------------------------------------------------------------------------- #

AMBIGUOUS_META = json.dumps({"items": [{
    "index": 1, "subject": "object", "dimension": "real_life", "content": "product_shot",
    "nsfw": "safe", "tags": ["bezel"], "caption": "boxy thing", "confidence": 0.5,
    "evidence": "only one corner is visible",
    "alternatives": [{"subject": "scenery", "p": 0.45}]}]})


class TestMediaReview(SorterTest):
    def sort_ambiguous(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "blurry.png").write_bytes(png_bytes(40, 40))
        out = self.dir / "out"
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}},
            {"name": "Scenes", "priority": 10, "any": {"subject": ["scenery"]}},
        ])
        MockKobold.chat_content = AMBIGUOUS_META
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate"])
        return out

    def test_ambiguous_picture_keeps_its_bucket_in_its_own_group(self):
        out = self.sort_ambiguous()
        self.assertTrue((out / "Objects" / "_ambiguous" / "blurry.png").is_file())
        self.assertFalse((out / "Objects" / "blurry.png").exists())
        row = json.loads((out / sorter.REPORT_NAME).read_text().splitlines()[0])
        self.assertTrue(row["needs_review"])
        self.assertEqual(row["question"], "Keep this in Objects?")

    def test_review_yes_promotes_the_picture_into_its_bucket(self):
        out = self.sort_ambiguous()
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--yes"])
        self.assertTrue((out / "Objects" / "blurry.png").is_file())
        self.assertFalse((out / "Objects" / "_ambiguous" / "blurry.png").exists())
        manifest = [json.loads(line) for line
                    in (out / sorter.MANIFEST_NAME).read_text().splitlines() if line.strip()]
        self.assertEqual(Path(manifest[-1]["dest"]), out / "Objects" / "blurry.png")
        answer = json.loads((out / sorter.REVIEW_MANIFEST).read_text().splitlines()[0])
        self.assertTrue(answer["answer"])

    def test_review_no_falls_through_to_the_runner_up_bucket(self):
        """A "no" is not a dead end: the second reading becomes the new bucket."""
        out = self.sort_ambiguous()
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--no"])
        self.assertTrue((out / "Scenery" / "blurry.png").is_file())
        self.assertFalse((out / "Objects" / "_ambiguous" / "blurry.png").exists())
        self.assertFalse((out / "_rejected").exists())
        answer = json.loads((out / sorter.REVIEW_MANIFEST).read_text().splitlines()[0])
        self.assertEqual(answer["bucket"], "Scenery")
        self.assertEqual(answer["candidates"], ["Scenery"])

    def test_reject_mode_still_parks_the_picture(self):
        out = self.sort_ambiguous()
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--no", "--on-reject", "reject"])
        self.assertTrue((out / "_rejected" / "blurry.png").is_file())

    def test_ask_mode_lets_you_pick_the_right_bucket(self):
        out = self.sort_ambiguous()
        with self.quiet(), unittest.mock.patch("builtins.input", side_effect=["n", "1"]):
            self.run_sorter(["review", "--out", str(out), "--on-reject", "ask"])
        self.assertTrue((out / "Scenery" / "blurry.png").is_file())

    def test_ask_mode_accepts_a_typed_bucket_name(self):
        out = self.sort_ambiguous()
        with self.quiet(), unittest.mock.patch("builtins.input", side_effect=["n", "Sketches"]):
            self.run_sorter(["review", "--out", str(out), "--on-reject", "ask"])
        self.assertTrue((out / "Sketches" / "blurry.png").is_file())

    def test_answers_file_can_jump_straight_to_a_bucket(self):
        out = self.sort_ambiguous()
        answers = self.dir / "answers.jsonl"
        answers.write_text(json.dumps({"name": "blurry.png", "bucket": "Charts & Data"}) + "\n",
                           encoding="utf-8")
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--answers", str(answers)])
        self.assertTrue((out / "Charts & Data" / "blurry.png").is_file())
        self.assertFalse((out / "Objects" / "_ambiguous" / "blurry.png").exists())

    def test_review_answers_file_is_per_file(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "a.png").write_bytes(png_bytes(40, 40))
        (folder / "b.png").write_bytes(png_bytes(41, 41))
        out = self.dir / "out"
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}}])
        MockKobold.chat_content = AMBIGUOUS_META
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate"])
        self.assertEqual(len(list((out / "Objects" / "_ambiguous").glob("*.png"))), 2)
        answers = self.dir / "answers.jsonl"
        answers.write_text(
            json.dumps({"name": "a.png", "answer": True}) + "\n"
            + json.dumps({"name": "b.png", "answer": False}) + "\n", encoding="utf-8")
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--answers", str(answers),
                             "--bogus-flag" if False else "--limit", "5"])
        self.assertTrue((out / "Objects" / "a.png").is_file())
        self.assertTrue((out / "Scenery" / "b.png").is_file())

    def test_dry_run_answers_nothing(self):
        out = self.sort_ambiguous()
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--yes", "--dry-run"])
        self.assertTrue((out / "Objects" / "_ambiguous" / "blurry.png").is_file())
        self.assertFalse((out / sorter.REVIEW_MANIFEST).exists())

    def test_review_with_nothing_to_do_is_not_an_error(self):
        out = self.dir / "out"
        out.mkdir()
        with self.quiet():
            self.run_sorter(["review", "--out", str(out), "--yes"])


class TestMihonReview(SorterTest):
    def sorted_ambiguous(self):
        mangas = [manga_bytes(url="m/1", title="Guessed Series", genres=["Drama"])]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        out = self.dir / "out.tachibk"
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Manga", "priority": 5, "any": {"genre": ["manga"]}}])
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "serialised",
            "alternatives": [{"bucket": "Doujinshi", "p": 0.58}]}]})
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "metadata",
                             "--url", self.base, "--batch", "1"])
        return out

    def test_guessed_entry_lands_in_its_bucket_and_the_review_category(self):
        out = self.sorted_ambiguous()
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn("Needs review", orders)
        self.assertIn(orders["Manga"], backup.mangas[0].categories)
        self.assertIn(orders["Needs review"], backup.mangas[0].categories)
        queue = json.loads((out.with_name(out.name + ".review.jsonl")).read_text()
                           .splitlines()[0])
        self.assertEqual(queue["question"], "Keep this in Manga?")

    def test_review_yes_drops_the_review_membership(self):
        out = self.sorted_ambiguous()
        reviewed = self.dir / "reviewed.tachibk"
        with self.quiet():
            self.run_sorter(["review", "--backup", str(out), "--out", str(reviewed), "--yes"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Manga"], backup.mangas[0].categories)
        self.assertNotIn(orders["Needs review"], backup.mangas[0].categories)

    def test_review_no_falls_through_to_the_runner_up_category(self):
        out = self.sorted_ambiguous()
        reviewed = self.dir / "reviewed.tachibk"
        with self.quiet():
            self.run_sorter(["review", "--backup", str(out), "--out", str(reviewed), "--no"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Doujin"], backup.mangas[0].categories)   # runner-up (0.58)
        self.assertNotIn(orders["Manga"], backup.mangas[0].categories)
        self.assertNotIn(orders["Needs review"], backup.mangas[0].categories)

    def test_reject_mode_parks_the_entry(self):
        out = self.sorted_ambiguous()
        reviewed = self.dir / "reviewed.tachibk"
        with self.quiet():
            self.run_sorter(["review", "--backup", str(out), "--out", str(reviewed),
                             "--no", "--on-reject", "reject", "--reject-bucket", "Unsorted"])
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Unsorted"], backup.mangas[0].categories)
        self.assertNotIn(orders["Manga"], backup.mangas[0].categories)

    def test_answers_file_can_name_the_correct_category(self):
        out = self.sorted_ambiguous()
        reviewed = self.dir / "reviewed.tachibk"
        answers = self.dir / "answers.jsonl"
        answers.write_text(json.dumps({"title": "Guessed Series", "bucket": "Manhwa / Manhua"}) + "\n",
                           encoding="utf-8")
        with self.quiet():
            self.run_sorter(["review", "--backup", str(out), "--out", str(reviewed),
                             "--answers", str(answers)])
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Manhwa / Manhua"], backup.mangas[0].categories)
        self.assertNotIn(orders["Manga"], backup.mangas[0].categories)


# --------------------------------------------------------------------------- #
# HTTP slot (what nh-dw-2.0 actually talks to)
# --------------------------------------------------------------------------- #

class SlotHTTPMixin:
    """Start the real slot in-process on an ephemeral port and speak HTTP to it.

    Shared by every slot test class. A mixin, not `TestMediaSlot(TestSlot)`: subclassing
    a TestCase re-runs its tests, which is the trap the old hand-written delegation
    (`TestMediaSlot.call = TestSlot.call`, four of them) was working around.
    """

    def start_slot(self, token="s3cret", rules=None, media_rules=None, media_root=None,
                   session_dir=None, max_upload_mb=None, extra=()):
        argv = ["serve", "--host", "127.0.0.1", "--port", "0", "--token", token,
                "--url", self.base]
        if rules:
            argv += ["--rules", str(rules)]
        if media_rules:
            argv += ["--media-rules", str(media_rules)]
        if media_root:
            argv += ["--media-root", str(media_root)]
        if session_dir:
            argv += ["--session-dir", str(session_dir)]
        if max_upload_mb is not None:
            argv += ["--max-upload-mb", str(max_upload_mb)]
        argv += [str(item) for item in extra]
        args = sorter.build_parser().parse_args(argv)

        def run():
            # the slot prints its banner once; keep it out of the test output
            with contextlib.redirect_stdout(io.StringIO()):
                sorter.cmd_serve(args)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        for _ in range(200):
            port = getattr(args, "bound_port", None)
            if port:
                return port
            time.sleep(0.02)
        self.fail("slot did not start")

    def call_json(self, port, path, payload, token="s3cret"):
        return self.call(port, path, json.dumps(payload).encode(), token=token,
                         ctype="application/json")

    def call(self, port, path, data=None, token="s3cret", ctype=None):
        headers = {}
        if token is not None:
            headers["X-Library-Sorter-Token"] = token
        if ctype:
            headers["Content-Type"] = ctype
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", data=data,
            method="POST" if data is not None else "GET", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    @staticmethod
    def multipart(fields=None, files=None, boundary="----test"):
        chunks = []
        for key, value in (fields or {}).items():
            chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; "
                          f'name="{key}"\r\n\r\n{value}\r\n'.encode())
        for name, filename, data in files or []:
            chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; "
                          f'name="{name}"; filename="{filename}"\r\n'
                          "Content-Type: application/octet-stream\r\n\r\n".encode())
            chunks.append(data + b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class TestSlot(SlotHTTPMixin, SorterTest):
    """Start the real slot in-process on an ephemeral port and speak HTTP to it."""

    def test_health_identifies_the_slot_and_its_capabilities(self):
        port = self.start_slot()
        status, _headers, body = self.call(port, "/api/extra/version")
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertEqual(health["result"], "LibrarySorter")
        self.assertEqual(health["slot"], "library-sorter")
        self.assertTrue(health["capabilities"]["sort_mihon_backup"])
        self.assertFalse(health["capabilities"]["upscale"])
        self.assertTrue(health["vision"])
        self.assertIn("Manga", health["rules"]["buckets"])
        self.assertEqual(health["rules"]["default_bucket"], "Unsorted")
        self.assertIn("Manga & Comics", health["media_rules"]["buckets"])

    def test_wrong_or_missing_token_is_401(self):
        port = self.start_slot()
        self.assertEqual(self.call(port, "/api/health", token="nope")[0], 401)
        self.assertEqual(self.call(port, "/api/health", token=None)[0], 401)

    def test_sort_endpoint_returns_a_restorable_backup(self):
        port = self.start_slot()
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Alpha",
                                                 genres=["Romance"])])
        body, ctype = self.multipart(files=[("file", "in.tachibk", blob)])
        status, headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertEqual(status, 200)
        self.assertIn("X-Sorter-Buckets", headers)
        backup = sorter.MihonBackup(sorter.unwrap_backup(payload)[0])
        self.assertEqual(len(backup.mangas), 1)
        self.assertTrue(backup.categories)

    def test_dry_run_returns_json_instead_of_a_backup(self):
        port = self.start_slot()
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Alpha")])
        body, ctype = self.multipart(fields={"dry_run": "true"},
                                    files=[("file", "in.tachibk", blob)])
        status, _headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertEqual(status, 200)
        summary = json.loads(payload)
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["entries"], 1)

    def test_classify_uses_the_media_taxonomy(self):
        port = self.start_slot()
        MockKobold.chat_content = MEDIA_REPLY_MANGA
        body, ctype = self.multipart(files=[("file", "page.png", png_bytes(64, 64))])
        status, _headers, payload = self.call(port, "/api/classify", body, ctype=ctype)
        self.assertEqual(status, 200)
        decision = json.loads(payload)
        self.assertEqual(decision["bucket"], "Manga & Comics")
        self.assertEqual(decision["labels"]["content"], "manga_page")
        self.assertIn("question", decision)

    def test_non_multipart_post_is_refused_not_silently_planned(self):
        port = self.start_slot()
        status, _headers, payload = self.call(port, "/api/sort/mihon", b'{"a":1}',
                                              ctype="application/json")
        self.assertEqual(status, 400)
        self.assertIn("multipart", json.loads(payload)["error"])

    def test_review_endpoint_applies_answers(self):
        port = self.start_slot()
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "looks serialised",
            "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Mystery", genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                    files=[("file", "in.tachibk", blob)])
        status, headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(int(headers["X-Sorter-Review"]), 1)
        answers = json.dumps([{"title": "Mystery", "answer": False},
                              {"title": "mystery", "answer": False}])
        body, ctype = self.multipart(fields={"answers": answers,
                                            "reject_bucket": "Unsorted"},
                                    files=[("file", "sorted.tachibk", payload)])
        status, _headers, reviewed = self.call(port, "/api/sort/review", body, ctype=ctype)
        self.assertEqual(status, 200)
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed)[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Unsorted"], backup.mangas[0].categories)
        self.assertNotIn(orders["Manga"], backup.mangas[0].categories)
        self.assertNotIn(orders["Needs review"], backup.mangas[0].categories)

    def test_review_endpoint_accepts_a_named_bucket(self):
        port = self.start_slot()
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "serialised",
            "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Mystery", genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                    files=[("file", "in.tachibk", blob)])
        _status, _headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        answers = json.dumps([{"title": "Mystery", "bucket": "Manhwa / Manhua"}])
        body, ctype = self.multipart(fields={"answers": answers},
                                    files=[("file", "sorted.tachibk", payload)])
        status, _headers, reviewed = self.call(port, "/api/sort/review", body, ctype=ctype)
        self.assertEqual(status, 200)
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed)[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Manhwa / Manhua"], backup.mangas[0].categories)
        self.assertNotIn(orders["Manga"], backup.mangas[0].categories)

    def test_queue_endpoint_lists_pending_items_with_candidates(self):
        """The trade-window UI reads this instead of re-asking the model."""
        port = self.start_slot()
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "serialised",
            "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Mystery", genres=["Drama"]),
                                     manga_bytes(url="m/2", title="Other", genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                     files=[("file", "in.tachibk", blob)])
        _status, headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertIn("X-Sorter-Job", headers)
        # queue straight from the returned backup: candidates come from the job cache
        body, ctype = self.multipart(files=[("file", "sorted.tachibk", payload)])
        status, _headers, raw = self.call(port, "/api/review/queue", body, ctype=ctype)
        self.assertEqual(status, 200)
        queue = json.loads(raw)
        self.assertEqual(queue["source"], "job-cache")
        self.assertGreaterEqual(queue["pending"], 1)
        item = next(entry for entry in queue["items"] if entry["title"] == "Mystery")
        self.assertEqual(item["question"], "Keep this in Manga?")
        self.assertIn("Doujin", [c["bucket"] for c in item["candidates"]])
        self.assertIn("Manga", queue["buckets"])

    def test_queue_endpoint_works_without_a_cached_job(self):
        port = self.start_slot()
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Plain")])
        body, ctype = self.multipart(files=[("file", "in.tachibk", blob)])
        status, _headers, raw = self.call(port, "/api/review/queue", body, ctype=ctype)
        self.assertEqual(status, 200)
        queue = json.loads(raw)
        self.assertEqual(queue["source"], "backup")
        self.assertEqual(queue["pending"], 0)

    def test_batch_answer_row_moves_many_entries_at_once(self):
        """One "move all selected to X" object, not one request per entry."""
        port = self.start_slot()
        MockKobold.chat_content = json.dumps({"items": [
            {"index": 1, "bucket": "Manga", "confidence": 0.62, "why": "a",
             "alternatives": [{"bucket": "Doujin", "p": 0.58}]},
            {"index": 2, "bucket": "Manga", "confidence": 0.62, "why": "b",
             "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="One", genres=["Drama"]),
                                     manga_bytes(url="m/2", title="Two", genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                     files=[("file", "in.tachibk", blob)])
        _status, _headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        answers = json.dumps([{"keys": ["One", "Two"], "bucket": "Manhwa / Manhua"}])
        body, ctype = self.multipart(fields={"answers": answers},
                                     files=[("file", "sorted.tachibk", payload)])
        status, _headers, reviewed = self.call(port, "/api/sort/review", body, ctype=ctype)
        self.assertEqual(status, 200)
        backup = sorter.MihonBackup(sorter.unwrap_backup(reviewed)[0])
        orders = {c.name: c.order for c in backup.categories}
        for manga in backup.mangas:
            self.assertIn(orders["Manhwa / Manhua"], manga.categories)
            self.assertNotIn(orders["Manga"], manga.categories)
            self.assertNotIn(orders["Needs review"], manga.categories)

    def test_review_with_nothing_parked_is_an_idempotent_no_op(self):
        port = self.start_slot()
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Plain")])
        body, ctype = self.multipart(fields={"mode": "offline"},
                                    files=[("file", "in.tachibk", blob)])
        status, _headers, payload = self.call(port, "/api/sort/review", body, ctype=ctype)
        self.assertEqual(status, 200)
        backup = sorter.MihonBackup(sorter.unwrap_backup(payload)[0])
        self.assertEqual(len(backup.mangas), 1)


class TestSecondEndpoint(SorterTest):
    """`--second-url`: the escalation pass may run somewhere other than the bulk pass.

    This is the seam that lets one model (or quant) file the library and another argue
    about the leftovers, so the assertions are about *where the request went*: the bulk
    pass must never touch the escalation endpoint, and a broken escalation endpoint must
    cost review items, never the run.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.second = ThreadingHTTPServer(("127.0.0.1", 0), MockSecondKobold)
        cls.second_thread = threading.Thread(target=cls.second.serve_forever, daemon=True)
        cls.second_thread.start()
        cls.second_base = f"http://127.0.0.1:{cls.second.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.second.shutdown()
        cls.second.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        MockSecondKobold.requests = []
        MockSecondKobold.auth_headers = []
        MockSecondKobold.chat_content = SECOND_OPINION_REPLY
        MockSecondKobold.version_payload = dict(MockKobold.version_payload)

    def one_ambiguous(self):
        folder = self.dir / "in"
        folder.mkdir(exist_ok=True)
        (folder / "pic.png").write_bytes(png_bytes(40, 40))
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}},
            {"name": "Scenes", "priority": 10, "any": {"subject": ["scenery"]}},
        ])
        return folder, rules

    def sort_media(self, folder, rules, out, extra=()):
        argv = ["media", "--input", str(folder), "--out", str(out), "--rules", str(rules),
                "--mode", "auto", "--url", self.base, "--batch", "1"] + list(extra)
        with self.quiet():
            self.run_sorter(argv)

    def test_the_escalation_goes_to_the_second_endpoint(self):
        folder, rules = self.one_ambiguous()
        out = self.dir / "out"
        MockKobold.chat_content = MEDIA_REPLY_AMBIGUOUS
        self.sort_media(folder, rules, out, ["--second-url", self.second_base])
        self.assertEqual(len(MockKobold.requests), 1, "the bulk pass made more than one call")
        self.assertEqual(len(MockSecondKobold.requests), 1, "the escalation never reached it")
        self.assertTrue((out / "Objects" / "pic.png").is_file())
        row = json.loads((out / sorter.REPORT_NAME).read_text().splitlines()[0])
        self.assertTrue(row["source"].endswith("+2nd"), row["source"])
        self.assertFalse(row["needs_review"])

    def test_without_the_flag_the_primary_does_both_passes(self):
        folder, rules = self.one_ambiguous()
        out = self.dir / "out"
        MockKobold.chat_content = [MEDIA_REPLY_AMBIGUOUS, SECOND_OPINION_REPLY]
        self.sort_media(folder, rules, out)
        self.assertEqual(len(MockKobold.requests), 2)
        self.assertEqual(MockSecondKobold.requests, [])

    def test_each_endpoint_gets_its_own_bearer(self):
        folder, rules = self.one_ambiguous()
        MockKobold.chat_content = MEDIA_REPLY_AMBIGUOUS
        self.sort_media(folder, rules, self.dir / "out",
                        ["--api-key", "primary-key",
                         "--second-url", self.second_base,
                         "--second-api-key", "second-key"])
        self.assertEqual(MockKobold.auth_headers, ["Bearer primary-key"])
        # the primary key is bound to the primary origin, so it is never sent here
        self.assertEqual(MockSecondKobold.auth_headers, ["Bearer second-key"])

    def test_a_dead_second_endpoint_keeps_the_first_reading(self):
        folder, rules = self.one_ambiguous()
        out = self.dir / "out"
        MockKobold.chat_content = MEDIA_REPLY_AMBIGUOUS
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.sort_media(folder, rules, out, ["--second-url", "http://127.0.0.1:1"])
        self.assertEqual(len(MockKobold.requests), 1)
        self.assertIn("not reachable", err.getvalue())
        row = json.loads((out / sorter.REPORT_NAME).read_text().splitlines()[0])
        self.assertTrue(row["needs_review"], "a failed escalation must leave the item pending")
        self.assertFalse(row["source"].endswith("+2nd"), row["source"])
        self.assertEqual(row["bucket"], "Objects", "the first reading must survive")

    def test_mihon_escalation_uses_the_second_endpoint(self):
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Manga", "priority": 5, "any": {"genre": ["manga"]}}])
        mangas = [manga_bytes(url="m/1", title="Some Series", genres=["Drama"],
                              thumb=f"{self.base}/thumb/1.png")]
        blob, _proto = backup_bytes(mangas)
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        MockKobold.chat_content = json.dumps(
            {"items": [{"index": 1, "bucket": "UNSURE", "confidence": 0.2,
                        "why": "drama could be anything"}]})
        MockSecondKobold.chat_content = second_opinion_reply("Manga")
        out = self.dir / "out.tachibk"
        with self.quiet():
            self.run_sorter(["mihon", "--backup", str(path), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--second-url", self.second_base])
        # metadata pass + cover pass on the primary, the escalation on the second
        self.assertGreaterEqual(len(MockKobold.requests), 2)
        self.assertEqual(len(MockSecondKobold.requests), 1)
        self.assertIn("readings", json.dumps(MockSecondKobold.requests[0]))
        backup = sorter.MihonBackup(sorter.unwrap_backup(out.read_bytes())[0])
        orders = {c.name: c.order for c in backup.categories}
        self.assertIn(orders["Manga"], backup.mangas[0].categories)

    def test_the_flags_are_offered_where_a_model_is_called(self):
        parser = sorter.build_parser()
        for cmd in ("media", "mihon", "serve"):
            argv = {"media": ["media", "--input", "i", "--out", "o"],
                    "mihon": ["mihon", "--backup", "b"],
                    "serve": ["serve"]}[cmd]
            args = parser.parse_args(argv)
            self.assertIsNone(args.second_url, cmd)
            args = parser.parse_args(argv + ["--second-url", "http://h:9"])
            self.assertEqual(args.second_url, "http://h:9", cmd)
        # the commands that never call a model do not pretend to take one
        for cmd in ("review", "suggest", "init-rules"):
            argv = {"review": ["review", "--out", "o"], "suggest": ["suggest"],
                    "init-rules": ["init-rules", "--out", "r"]}[cmd]
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parser.parse_args(argv + ["--second-url", "http://h:9"])

    def test_second_endpoint_resolution(self):
        self.assertEqual(sorter.second_endpoint(None), (None, None))
        args = sorter.build_parser().parse_args(["media", "--input", "i", "--out", "o"])
        self.assertEqual(sorter.second_endpoint(args), (None, None))
        args = sorter.build_parser().parse_args(
            ["media", "--input", "i", "--out", "o",
             "--second-url", "http://h:9/", "--second-api-key", "k"])
        self.assertEqual(sorter.second_endpoint(args), ("http://h:9", "k"))

    def test_a_second_endpoint_that_is_the_primary_is_called_out(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            sorter.check_second(self.base, None, primary=self.base)
        self.assertIn("same endpoint", err.getvalue())


class TestSecondEndpointSlot(SlotHTTPMixin, SorterTest):
    """The slot's half: it must advertise the split and re-ask on the right server."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.second = ThreadingHTTPServer(("127.0.0.1", 0), MockSecondKobold)
        cls.second_thread = threading.Thread(target=cls.second.serve_forever, daemon=True)
        cls.second_thread.start()
        cls.second_base = f"http://127.0.0.1:{cls.second.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.second.shutdown()
        cls.second.server_close()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        MockSecondKobold.requests = []
        MockSecondKobold.chat_content = SECOND_OPINION_REPLY
        MockSecondKobold.version_payload = dict(MockKobold.version_payload)
        root = self.dir / "out"
        group = root / "Objects" / sorter.REVIEW_DIR
        group.mkdir(parents=True)
        (group / "odd.png").write_bytes(png_bytes(8, 8))
        self.root = root

    def test_health_advertises_the_escalation_endpoint(self):
        for extra, expected in (([], ""), (["--second-url", self.second_base], self.second_base)):
            port = self.start_slot(media_root=self.root, extra=extra)
            status, _headers, body = self.call(port, "/api/health")      # a GET route
            self.assertEqual(status, 200)
            health = json.loads(body)
            self.assertEqual(health["second_endpoint"], expected)
            self.assertEqual(health["capabilities"]["second_opinion"], bool(expected))

    def test_the_re_ask_uses_the_second_endpoint(self):
        port = self.start_slot(media_root=self.root, extra=["--second-url", self.second_base])
        status, _headers, body = self.call_json(port, "/api/media/recheck",
                                                {"out": str(self.root), "limit": 5})
        self.assertEqual(status, 200, body[:200])
        data = json.loads(body)
        self.assertEqual(data["asked"], 1)
        self.assertEqual(len(MockSecondKobold.requests), 1)
        self.assertEqual(MockKobold.requests, [])

    def test_a_second_only_slot_can_re_ask(self):
        """No primary model is a valid setup: the bulk pass is offline, the re-ask is not."""
        port = self.start_slot(media_root=self.root, extra=["--second-url", self.second_base])
        status, _headers, body = self.call_json(port, "/api/media/recheck",
                                                {"out": str(self.root), "limit": 5})
        self.assertEqual(status, 200, body[:200])
        self.assertEqual(json.loads(body)["asked"], 1)
        self.assertEqual(len(MockSecondKobold.requests), 1)

    def test_the_sort_route_forwards_the_flags(self):
        """`_slot_sort_mihon` shells out to the CLI, so the flags have to travel as argv."""
        rules = write_rules(self.dir / "rules.json",
                            [{"name": "Manga", "priority": 5, "any": {"genre": ["manga"]}}])
        mangas = [manga_bytes(url="m/1", title="Some Series", genres=["Drama"],
                              thumb=f"{self.base}/thumb/1.png")]
        blob, _proto = backup_bytes(mangas)
        backup = self.dir / "in.tachibk"
        backup.write_bytes(blob)
        MockKobold.chat_content = json.dumps(
            {"items": [{"index": 1, "bucket": "UNSURE", "confidence": 0.2,
                        "why": "drama could be anything"}]})
        MockSecondKobold.chat_content = second_opinion_reply("Manga")
        port = self.start_slot(rules=rules, extra=["--second-url", self.second_base])
        body, ctype = self.multipart({"mode": "auto", "all_entries": "1"},
                                     [("file", "in.tachibk", backup.read_bytes())])
        status, _headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertEqual(status, 200, payload[:200])
        self.assertEqual(len(MockSecondKobold.requests), 1,
                         "the escalation never reached the second endpoint")
        backup_out = sorter.MihonBackup(sorter.unwrap_backup(payload)[0])
        orders = {c.name: c.order for c in backup_out.categories}
        self.assertIn(orders["Manga"], backup_out.mangas[0].categories)


class TestMediaSlot(SlotHTTPMixin, SorterTest):
    """Standalone review over HTTP: bucket-to-bucket staging with crash resume."""

    def sorted_with_guesses(self):
        folder = self.dir / "in"
        folder.mkdir()
        (folder / "odd.png").write_bytes(png_bytes(40, 40))
        out = self.dir / "out"
        rules = write_rules(self.dir / "rules.json", [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}},
            {"name": "Scenes", "priority": 10, "any": {"subject": ["scenery"]}},
        ])
        MockKobold.chat_content = AMBIGUOUS_META
        with self.quiet():
            self.run_sorter(["media", "--input", str(folder), "--out", str(out),
                             "--rules", str(rules), "--mode", "auto", "--url", self.base,
                             "--batch", "1", "--no-escalate"])
        return out

    def start(self, media_root):
        return self.start_slot(media_root=media_root)

    def test_queue_stage_finish_round_trip(self):
        out = self.sorted_with_guesses()
        rules = self.dir / "rules.json"
        port = self.start(out)
        # the folder's own rules decide what "the next bucket" means
        status, _headers, body = self.call_json(port, "/api/media/queue",
                                                {"out": str(out), "rules": str(rules)})
        self.assertEqual(status, 200)
        queue = json.loads(body)
        self.assertEqual(queue["pending"], 1)
        self.assertEqual(queue["items"][0]["bucket"], "Objects")
        self.assertEqual(queue["items"][0]["candidates"][0]["bucket"], "Scenes")

        # staging is remembered server-side, so a browser crash resumes here
        staged = [{"id": "odd.png", "label": "odd.png", "kind": "bucket",
                   "bucket": "Scenes", "target": "Scenes"}]
        status, _headers, body = self.call_json(port, "/api/media/stage",
                                                {"out": str(out), "staged": staged})
        self.assertEqual(status, 200)
        status, _headers, body = self.call_json(port, "/api/media/queue",
                                                {"out": str(out)})
        self.assertEqual(json.loads(body)["staged"], staged)

        status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "answers": [{"keys": ["odd.png"], "bucket": "Scenes"}]})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["remaining"], 0)
        self.assertTrue((out / "Scenes" / "odd.png").is_file())
        self.assertFalse((out / "Objects" / "_ambiguous" / "odd.png").exists())
        journal = json.loads((out / sorter.REVIEW_SESSION).read_text())
        self.assertEqual(journal["staged"], [])
        self.assertTrue(journal["committed"])
        # the resume record says *where* it went — it used to store the yes/no instead
        self.assertIn({"key": "odd.png", "bucket": "Scenes"}, journal["committed"])

    def test_committed_records_the_bucket_a_no_landed_in(self):
        """A "no" is answered by the runner-up bucket; the session must say which."""
        out = self.sorted_with_guesses()
        rules = self.dir / "rules.json"
        port = self.start(out)
        self.call_json(port, "/api/media/review",
                       {"out": str(out), "rules": str(rules),
                        "answers": [{"keys": ["odd.png"], "answer": "no"}]})
        session = json.loads((out / sorter.REVIEW_SESSION).read_text())
        landed = {row["key"]: row["bucket"] for row in session["committed"]}
        self.assertEqual(landed.get("odd.png"), "Scenes")   # the queue's runner-up
        self.assertTrue((out / "Scenes" / "odd.png").is_file())

    def test_a_row_with_a_bucket_but_no_key_is_refused_not_ignored(self):
        """Finish must never look like it did nothing because a row had no id."""
        out = self.sorted_with_guesses()
        port = self.start(out)
        status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "answers": [{"id": "odd.png", "bucket": "Scenes"}]})
        self.assertEqual(status, 400)
        self.assertIn("no key",  json.loads(body)["error"])
        self.assertTrue((out / "Objects" / "_ambiguous" / "odd.png").is_file())

    def test_media_routes_need_an_explicit_root(self):
        out = self.sorted_with_guesses()
        port = self.start_slot()
        status, _headers, body = self.call_json(port, "/api/media/queue",
                                                {"out": str(out)})
        self.assertEqual(status, 400)
        self.assertIn("media-root", json.loads(body)["error"])

    def test_media_routes_refuse_folders_outside_the_root(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        status, _headers, body = self.call_json(port, "/api/media/queue",
                                                {"out": str(self.dir / "somewhere-else")})
        self.assertEqual(status, 400)
        self.assertIn("outside", json.loads(body)["error"])

    def test_the_page_is_a_file_the_slot_reads(self):
        page = sorter.REVIEW_PAGE
        self.assertTrue(page.is_file(), page)
        self.assertEqual(page.parent.name, "web")
        port = self.start(self.dir)
        status, _headers, body = self.call(port, "/")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode(), sorter.review_page_html())
        # editing the file is picked up without a restart (the slot re-reads on mtime)
        marker = "<!-- edited by the test -->"
        copy = self.dir / "web" / "review.html"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text(page.read_text())
        with patch_owner("REVIEW_PAGE", new=copy):
            _status, _headers, body = self.call(port, "/review")
            self.assertNotIn(marker, body.decode())
            copy.write_text(copy.read_text().replace("</body>", marker + "</body>"))
            os.utime(copy, (time.time() + 5, time.time() + 5))
            _status, _headers, body = self.call(port, "/review")
            self.assertIn(marker, body.decode())

    def test_packed_category_field_is_read_not_dropped(self):
        # Mihon writes repeated varints today; a packed field 17 must not look like "none"
        packed = sorter.pb_varint(3) + sorter.pb_varint(7)
        manga = (sorter.pb_encode([(2, 2, b"m/1"), (3, 2, b"Packed"), (17, 2, packed)]))
        parsed = sorter.MihonManga(sorter.pb_fields(manga))
        self.assertEqual(parsed.categories, [3, 7])
        rewritten = sorter.MihonManga(
            sorter.pb_fields(parsed.with_categories(parsed.categories).encode()))
        self.assertEqual(rewritten.categories, [3, 7])
        self.assertFalse(any(fno == 17 and wt == 2 for fno, wt, _v in rewritten.fields))

    def test_a_missing_page_is_a_clear_error(self):
        port = self.start(self.dir)
        missing = self.dir / "web" / "nope.html"
        with patch_owner("REVIEW_PAGE", new=missing):
            status, _headers, body = self.call(port, "/")
        self.assertEqual(status, 500)
        self.assertIn("review page missing", json.loads(body)["error"])

    def test_review_page_is_served(self):
        port = self.start(self.dir)
        status, headers, body = self.call(port, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["Content-Type"])
        html = body.decode()
        self.assertIn("Two-pane review", html)
        self.assertIn("Finish", html)
        self.assertIn("/api/media/queue", html)
        self.assertNotIn("s3cret", html)      # never bake the token into the page

    def test_staging_is_journaled_before_finish(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        staged = [{"id": "odd.png", "label": "odd.png", "kind": "bucket",
                   "bucket": "Scenes", "target": "Scenes"}]
        status, _headers, body = self.call_json(port, "/api/media/stage",
                                                {"out": str(out), "staged": staged})
        self.assertEqual(status, 200)
        # every stage click is on disk immediately — Finish is not required to log it
        journal_path = out / sorter.REVIEW_JOURNAL
        self.assertTrue(journal_path.is_file())
        events = [json.loads(line) for line in journal_path.read_text().splitlines()]
        stages = [e for e in events if e["event"] == "stage"]
        self.assertEqual(len(stages), 1)
        self.assertEqual(stages[0]["changes"][0]["id"], "odd.png")
        self.assertEqual(stages[0]["changes"][0]["to"], "Scenes")
        self.assertEqual(stages[0]["staged"], 1)
        # and the page gets the history back with the queue
        _status, _headers, body = self.call_json(port, "/api/media/queue",
                                                 {"out": str(out)})
        queue = json.loads(body)
        self.assertEqual([e["event"] for e in queue["journal"]], ["stage"])
        self.assertEqual(queue["journal_path"], str(journal_path))
        # taking an item back is journaled as well, with an explicit "to": null
        _status, _headers, body = self.call_json(port, "/api/media/stage",
                                                 {"out": str(out), "staged": []})
        events = [json.loads(line) for line in journal_path.read_text().splitlines()]
        self.assertEqual(events[-1]["changes"][0]["to"], None)
        self.assertEqual(events[-1]["staged"], 0)

    def test_journal_is_the_quiet_source_of_truth(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        staged = [{"id": "odd.png", "label": "odd.png", "kind": "bucket",
                   "bucket": "Scenes", "target": "Scenes"}]
        self.call_json(port, "/api/media/stage", {"out": str(out), "staged": staged})
        # the snapshot is a cache: lose it and the staged list comes back from the log
        (out / sorter.REVIEW_SESSION).unlink()
        _status, _headers, body = self.call_json(port, "/api/media/queue",
                                                 {"out": str(out)})
        queue = json.loads(body)
        self.assertEqual(queue["staged"], [{"id": "odd.png", "bucket": "Scenes"}])
        self.assertTrue(queue["resumed"])

    def test_finish_is_journaled(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        self.call_json(port, "/api/media/stage", {"out": str(out), "staged": [
            {"id": "odd.png", "label": "odd.png", "kind": "bucket",
             "bucket": "Scenes", "target": "Scenes"}]})
        status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "answers": [{"keys": ["odd.png"], "bucket": "Scenes"}]})
        self.assertEqual(status, 200)
        events = [json.loads(line) for line in
                  (out / sorter.REVIEW_JOURNAL).read_text().splitlines()]
        commit = [e for e in events if e["event"] == "commit"]
        self.assertEqual(len(commit), 1)
        self.assertEqual(commit[0]["moved"], 1)
        self.assertEqual(commit[0]["changes"][0]["to"], "Scenes")
        # a committed decision is not staged any more, even for a journal replay
        self.assertEqual(sorter.replay_staged(out), [])

    def test_finish_only_commits_what_was_staged(self):
        out = self.sorted_with_guesses()
        second = out / "Objects" / "_ambiguous" / "odd_b.png"
        second.write_bytes(png_bytes(30, 30))
        (out / "Objects" / "_ambiguous" / "odd_b.png.json").write_text(
            (out / "Objects" / "_ambiguous" / "odd.png.json").read_text())
        port = self.start(out)
        _status, _headers, body = self.call_json(port, "/api/media/queue",
                                                 {"out": str(out)})
        self.assertEqual(json.loads(body)["pending"], 2)
        staged = [{"id": str(out / "Objects" / "_ambiguous" / "odd.png"),
                   "kind": "bucket", "bucket": "Scenes", "target": "Scenes"},
                  {"id": str(out / "Objects" / "_ambiguous" / "odd_b.png"),
                   "kind": "bucket", "bucket": "Scenes", "target": "Scenes"}]
        self.call_json(port, "/api/media/stage", {"out": str(out), "staged": staged})
        # answer exactly one of the two
        status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "answers": [{"keys": ["odd.png"], "bucket": "Scenes"}]})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["moved"], 1)
        self.assertEqual(result["unasked"], 1)
        self.assertEqual(result["remaining"], 1)      # not "keep" for the other one
        self.assertTrue((out / "Scenes" / "odd.png").is_file())
        self.assertTrue(second.is_file())             # never silently promoted
        # the staged item this commit did not answer is still staged, not forgotten
        self.assertEqual([entry["id"] for entry in result["staged"]],
                         [staged[1]["id"]])
        self.assertEqual([e["event"] for e in result["journal"]],
                         ["stage", "commit", "defer"])
        # the deferral says which item is still a question and where it would land
        deferred = result["journal"][-1]
        self.assertEqual(deferred["count"], 1)
        self.assertEqual([entry["id"] for entry in deferred["changes"]],
                         [staged[1]["id"]])

    def test_same_filename_in_two_buckets_is_not_answered_by_name(self):
        out = self.dir / "out"
        for bucket in ("Objects", "Scenery"):
            folder = out / bucket / "_ambiguous"
            folder.mkdir(parents=True)
            (folder / "IMG_0001.png").write_bytes(png_bytes(20, 20))
            (folder / "IMG_0001.png.json").write_text(json.dumps({
                "decision": {"bucket": bucket, "confidence": 0.55},
                "probe": {"subject": "object"}}), encoding="utf-8")
        port = self.start(out)
        _status, _headers, body = self.call_json(port, "/api/media/queue",
                                                 {"out": str(out)})
        self.assertEqual(json.loads(body)["pending"], 2)
        # answering the bare filename must not decide both pictures
        _status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "answers": [{"keys": ["IMG_0001.png"], "bucket": "Objects"}]})
        result = json.loads(body)
        self.assertEqual(result["asked"], 0)
        self.assertEqual(result["unasked"], 2)
        self.assertEqual(result["remaining"], 2)
        for bucket in ("Objects", "Scenery"):
            self.assertTrue((out / bucket / "_ambiguous" / "IMG_0001.png").is_file())
        # the full path is unambiguous
        _status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out),
             "answers": [{"keys": [str(out / "Scenery" / "_ambiguous" / "IMG_0001.png")],
                          "bucket": "Scenery"}]})
        result = json.loads(body)
        self.assertEqual(result["moved"], 1)
        self.assertEqual(result["remaining"], 1)
        self.assertTrue((out / "Scenery" / "IMG_0001.png").is_file())
        self.assertTrue((out / "Objects" / "_ambiguous" / "IMG_0001.png").is_file())

    def test_commit_uses_the_same_taxonomy_as_the_queue(self):
        out = self.dir / "out"
        folder = out / "Objects" / "_ambiguous"
        folder.mkdir(parents=True)
        (folder / "sketch.png").write_bytes(png_bytes(20, 20))
        (folder / "sketch.png.json").write_text(json.dumps({
            "decision": {"bucket": "Objects", "confidence": 0.4,
                         "meta": {"alternatives": [{"bucket": "Sketches", "p": 0.6}]}},
            "probe": {"subject": "object"}}), encoding="utf-8")
        custom = write_rules(self.dir / "custom.json", [
            {"name": "Objects", "priority": 20, "any": {"subject": ["object"]}},
            {"name": "Sketches", "priority": 10, "any": {"subject": ["pencilled"]}},
        ])
        ruleset = sorter.load_rules(str(custom), "media")
        # a "no" falls through to the runner-up — in *this* taxonomy
        stats = sorter.media_apply_answers(
            out, [{"answer": False, "keys": [str(folder / "sketch.png")]}],
            ruleset=ruleset)
        self.assertEqual(stats["moved"], 1)
        self.assertTrue((out / "Sketches" / "sketch.png").is_file())
        self.assertFalse((out / sorter.REJECT_DIR).exists())

    def test_default_bucket_prefers_the_likelier_reading(self):
        candidates = [{"bucket": "Scenes", "p": 0.6, "why": "runner-up reading"}]
        unsure = sorter.default_bucket({"bucket": "Objects", "confidence": 0.4},
                                       candidates, "Objects")
        self.assertEqual(unsure["bucket"], "Scenes")
        self.assertFalse(unsure["keep"])
        sure = sorter.default_bucket({"bucket": "Objects", "confidence": 0.7},
                                     candidates, "Objects")
        self.assertEqual(sure["bucket"], "Objects")
        self.assertTrue(sure["keep"])
        self.assertEqual(sure["p"], 0.7)

    def test_recheck_asks_the_model_again_and_moves_nothing(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        _status, _headers, body = self.call_json(port, "/api/media/queue",
                                                 {"out": str(out)})
        item = json.loads(body)["items"][0]
        MockKobold.chat_content = json.dumps({
            "bucket": "Scenery", "confidence": 0.71, "most_likely_present": 0.8,
            "evidence": "a horizon and a flat sky",
            "readings": [{"p": 0.71, "subject": "scenery", "content": "landscape"},
                         {"p": 0.29, "subject": "object", "content": "product_shot"}]})
        status, _headers, body = self.call_json(
            port, "/api/media/recheck", {"out": str(out), "paths": [item["path"]]})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["asked"], 1)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["failed"], 0)
        # the picture did not move; only its reading changed
        self.assertTrue(Path(item["path"]).is_file())
        self.assertEqual(result["remaining"], 1)
        self.assertEqual(result["journal"][-1]["event"], "recheck")
        reread = [row for row in result["items"] if row["name"] == item["name"]][0]
        self.assertEqual(reread["passes"], 1)
        # the sort recorded which model answered, and the re-ask kept that attribution
        self.assertIn("Qwen3-VL", reread["model"])
        self.assertEqual(reread["default"]["bucket"], "Scenery")
        sidecar = json.loads(Path(item["path"] + ".json").read_text())
        self.assertEqual(sidecar["recheck"]["passes"], 1)
        self.assertIn("second_opinion", sidecar["decision"]["meta"])

    def test_a_no_can_be_sent_straight_to_the_reject_bucket(self):
        out = self.sorted_with_guesses()
        port = self.start(out)
        # the page offers this as "a Next bucket click files into _rejected"
        status, _headers, body = self.call_json(
            port, "/api/media/review",
            {"out": str(out), "on_reject": "reject",
             "answers": [{"keys": [str(out / "Objects" / "_ambiguous" / "odd.png")],
                          "answer": False}]})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["moved"], 1)
        self.assertTrue((out / sorter.REJECT_DIR / "odd.png").is_file())
        self.assertFalse((out / "Scenes" / "odd.png").exists())
        self.assertEqual(result["journal"][0]["changes"][0]["to"], sorter.REJECT_DIR)

    def test_recheck_without_a_model_endpoint_explains_itself(self):
        out = self.sorted_with_guesses()
        args = sorter.build_parser().parse_args(
            ["serve", "--host", "127.0.0.1", "--port", "0", "--token", "s3cret",
             "--media-root", str(out)])
        # no --url: the slot is rules-only, so a re-ask cannot be honoured
        def run():
            with contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                sorter.cmd_serve(args)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        for _ in range(200):
            if getattr(args, "bound_port", None):
                break
            time.sleep(0.02)
        port = getattr(args, "bound_port")
        self.assertTrue(port)
        status, _headers, body = self.call_json(port, "/api/media/recheck",
                                                {"out": str(out)})
        self.assertEqual(status, 400)
        self.assertIn("no model endpoint", json.loads(body)["error"])

    def test_review_options_are_the_engines_real_interface(self):
        out = self.sorted_with_guesses()
        options = sorter.ReviewOptions(dry_run=True)
        before = sorted(p.name for p in out.rglob("*.png"))
        stats = sorter.review_media(out, sorter.Answers(), options=options)
        self.assertEqual(stats["dry"], 1)
        self.assertEqual(sorted(p.name for p in out.rglob("*.png")), before)
        # from_args still maps the CLI flags onto the same object
        args = sorter.build_parser().parse_args(["review", "--out", str(out), "--yes"])
        self.assertTrue(sorter.ReviewOptions.from_args(args).yes)

    def test_mihon_staging_survives_a_slot_restart(self):
        state = self.dir / "slot-state"
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "a",
            "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Mystery",
                                                 genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                     files=[("file", "in.tachibk", blob)])
        port = self.start_slot(session_dir=state)
        _status, headers, sorted_blob = self.call(port, "/api/sort/mihon", body,
                                                  ctype=ctype)
        job = headers["X-Sorter-Job"]
        staged = [{"id": "Mystery", "label": "Mystery", "kind": "bucket",
                   "bucket": "Doujin", "target": "Doujin"}]
        status, _headers, body = self.call_json(port, "/api/review/stage",
                                                {"job": job, "staged": staged})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["saved"])
        self.assertTrue((state / sorter.REVIEW_JOURNAL).is_file())

        # a brand-new slot (empty job cache, nothing in memory) still resumes
        restarted = self.start_slot(session_dir=state)
        body, ctype = self.multipart(files=[("file", "sorted.tachibk", sorted_blob)])
        status, _headers, raw = self.call(restarted, "/api/review/queue", body,
                                         ctype=ctype)
        self.assertEqual(status, 200)
        queue = json.loads(raw)
        self.assertEqual(queue["staged"], staged)
        self.assertTrue(queue["resumed"])
        self.assertEqual([e["event"] for e in queue["journal"]], ["stage"])

        # committing the review leaves its own journal record
        body, ctype = self.multipart(
            fields={"answers": json.dumps([{"keys": ["Mystery"], "bucket": "Doujin"}]),
                    "job": job},
            files=[("file", "sorted.tachibk", sorted_blob)])
        status, _headers, _raw = self.call(restarted, "/api/sort/review", body,
                                          ctype=ctype)
        self.assertEqual(status, 200)
        events = [json.loads(line) for line in
                  (state / sorter.REVIEW_JOURNAL).read_text().splitlines()]
        commits = [e for e in events if e["event"] == "commit"]
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["mode"], "mihon")
        self.assertEqual(commits[0]["job"], job)

    def test_mihon_staging_is_remembered_by_job(self):
        port = self.start_slot()
        MockKobold.chat_content = json.dumps({"items": [{
            "index": 1, "bucket": "Manga", "confidence": 0.62, "why": "a",
            "alternatives": [{"bucket": "Doujin", "p": 0.58}]}]})
        blob, _proto = backup_bytes([manga_bytes(url="m/1", title="Mystery",
                                                 genres=["Drama"])])
        body, ctype = self.multipart(fields={"mode": "auto"},
                                         files=[("file", "in.tachibk", blob)])
        _status, headers, _payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        job = headers["X-Sorter-Job"]
        staged = [{"id": "Mystery", "label": "Mystery", "kind": "bucket",
                   "bucket": "Doujin", "target": "Doujin"}]
        status, _headers, body = self.call_json(port, "/api/review/stage",
                                                {"job": job, "staged": staged})
        self.assertEqual(status, 200)
        body, ctype = self.multipart(files=[("file", "sorted.tachibk", _payload)])
        _status, _headers, raw = self.call(port, "/api/review/queue", body, ctype=ctype)
        self.assertEqual(json.loads(raw)["staged"], staged)


# --------------------------------------------------------------------------- #
# moving a reviewed picture: atomic, metadata first
# --------------------------------------------------------------------------- #

class TestReviewMove(SorterTest):
    def make_pair(self):
        folder = self.dir / "Objects" / "_ambiguous"
        folder.mkdir(parents=True)
        photo = folder / "p.png"
        photo.write_bytes(png_bytes(24, 24))
        sidecar = folder / "p.png.json"
        sidecar.write_text(json.dumps({"decision": {"bucket": "Objects"}}))
        return photo, sidecar

    def test_move_keeps_the_sidecar_and_leaves_no_temp_files(self):
        photo, sidecar = self.make_pair()
        target = self.dir / "Scenes" / "p.png"
        dest = sorter._move_with_sidecar(photo, target)
        self.assertEqual(dest, target)
        self.assertTrue(dest.is_file())
        self.assertFalse(photo.exists())
        self.assertFalse(sidecar.exists())
        moved = json.loads((self.dir / "Scenes" / "p.png.json").read_text())
        self.assertEqual(moved["decision"]["bucket"], "Objects")
        self.assertEqual(list(self.dir.rglob("*.part")), [])

    def test_existing_target_gets_a_unique_name(self):
        photo, _sidecar = self.make_pair()
        first = self.dir / "Scenes" / "p.png"
        first.parent.mkdir(parents=True)
        first.write_bytes(b"someone else")
        dest = sorter._move_with_sidecar(photo, first)
        self.assertNotEqual(dest, first)
        self.assertEqual(first.read_bytes(), b"someone else")
        self.assertTrue(dest.is_file())

    def test_cross_device_move_copies_through_a_temp_name(self):
        photo, _sidecar = self.make_pair()
        expected = photo.read_bytes()
        real_replace = os.replace
        seen = {"cross": 0}

        def flaky(src, dst):
            if str(src).endswith(".png"):        # the picture, not a sidecar write
                seen["cross"] += 1
                raise OSError(errno.EXDEV, "cross-device link")
            return real_replace(src, dst)

        with unittest.mock.patch.object(os, "replace", side_effect=flaky):
            dest = sorter._move_with_sidecar(photo, self.dir / "Scenes" / "p.png")
        self.assertEqual(seen["cross"], 1)
        self.assertEqual(dest.read_bytes(), expected)
        self.assertFalse(photo.exists())
        self.assertEqual(list(self.dir.rglob("*.part")), [])

    def test_a_failed_move_leaves_the_picture_pending_and_no_metadata(self):
        photo, sidecar = self.make_pair()
        target = self.dir / "Scenes" / "p.png"
        real_replace = os.replace

        def flaky(src, dst):
            if str(src).endswith(".png"):
                raise OSError(errno.EXDEV, "cross-device link")
            return real_replace(src, dst)

        with unittest.mock.patch.object(os, "replace", side_effect=flaky), \
                unittest.mock.patch.object(shutil, "copy2",
                                           side_effect=OSError(errno.ENOSPC, "no space")):
            with self.assertRaises(OSError):
                sorter._move_with_sidecar(photo, target)
        self.assertTrue(photo.is_file())          # still a pending question
        self.assertTrue(sidecar.is_file())
        self.assertFalse((target.parent / "p.png.json").exists())   # no orphan metadata


# --------------------------------------------------------------------------- #
# binding a slot: a public interface needs a token
# --------------------------------------------------------------------------- #

class TestSlotExposure(SorterTest):
    def test_public_bind_without_a_token_is_refused(self):
        args = sorter.build_parser().parse_args(
            ["serve", "--host", "0.0.0.0", "--port", "0"])
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit):
            sorter.cmd_serve(args)
        message = stderr.getvalue()
        self.assertIn("--token", message)
        self.assertIn("--allow-anonymous", message)

    def test_allow_anonymous_starts_but_says_what_it_means(self):
        args = sorter.build_parser().parse_args(
            ["serve", "--host", "0.0.0.0", "--port", "0", "--allow-anonymous"])
        stderr = io.StringIO()

        def run():
            sorter.cmd_serve(args)

        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            for _ in range(200):
                if getattr(args, "bound_port", None):
                    break
                time.sleep(0.02)
        self.assertTrue(getattr(args, "bound_port", None))
        self.assertIn("no token", stderr.getvalue())

    def test_loopback_and_a_token_need_no_flag(self):
        for host in ("127.0.0.1", "localhost", "::1", "127.0.0.5"):
            self.assertTrue(sorter.is_loopback(host), host)
        for host in ("0.0.0.0", "::", "192.168.1.5", "example.com"):
            self.assertFalse(sorter.is_loopback(host), host)
        args = sorter.build_parser().parse_args(
            ["serve", "--host", "0.0.0.0", "--port", "0", "--token", "s3cret"])
        self.assertEqual(args.token, "s3cret")
        self.assertFalse(args.allow_anonymous)


# --------------------------------------------------------------------------- #
# suggest / init-rules / model guard
# --------------------------------------------------------------------------- #

class TestCliExtras(SorterTest):
    def test_suggest_from_backup(self):
        blob, _proto = backup_bytes([
            manga_bytes(url="m/1", genres=["Romance"]),
            manga_bytes(url="m/2", genres=["Romance"]),
            manga_bytes(url="m/3", genres=["Horror"]),
        ])
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        target = self.dir / "suggested.json"
        with self.quiet():
            self.run_sorter(["suggest", "--backup", str(path), "--out", str(target),
                             "--min-items", "2"])
        spec = json.loads(target.read_text())
        names = [bucket["name"] for bucket in spec["buckets"]]
        self.assertIn("Romance", names)
        self.assertNotIn("Horror", names)  # below --min-items
        self.assertTrue(any(bucket["name"] == "Manga" for bucket in spec["buckets"]))

    def test_init_rules_both_kinds(self):
        for kind in ("media", "mihon"):
            target = self.dir / f"{kind}.json"
            with self.quiet():
                self.run_sorter(["init-rules", "--kind", kind, "--out", str(target)])
            spec = json.loads(target.read_text())
            self.assertTrue(spec["buckets"])
            self.assertIn("default_bucket", spec)

    def test_model_guard_warns_for_filtered_models(self):
        MockKobold.model_list = {"data": [{"id": "gemma-2-9b-it.Q6_K"}]}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            name = sorter.check_model(self.base)
        self.assertEqual(name, "gemma-2-9b-it.Q6_K")
        self.assertIn("not an abliterated", stderr.getvalue())

        MockKobold.model_list = {"data": [{"id": "Qwen3-VL-8B-Instruct-abliterated-v2"}]}
        clean = io.StringIO()
        with contextlib.redirect_stderr(clean), contextlib.redirect_stdout(io.StringIO()):
            sorter.check_model(self.base)
        self.assertEqual(clean.getvalue(), "")

    def test_require_abliterated_aborts(self):
        MockKobold.model_list = {"data": [{"id": "gemma-2-9b-it.Q6_K"}]}
        blob, _proto = backup_bytes([manga_bytes()])
        path = self.dir / "in.tachibk"
        path.write_bytes(blob)
        with self.quiet(), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            self.run_sorter(["mihon", "--backup", str(path), "--out",
                             str(self.dir / "o.tachibk"), "--mode", "metadata",
                             "--url", self.base, "--require-abliterated"])



class TestAmbiguousWalk(SorterTest):
    """One definition of "what is still pending", shared by pane, commit and re-ask (#12).

    The walk itself stays a full `rglob`: a bounded two-level walk is faster on a deep
    tree but misses a hand-nested group whenever a shallow one exists, and an unreviewed
    picture is worse than 14 ms (see REVIEW.md #12 for the measurements).
    """

    def tree(self):
        root = self.dir / "out"
        for bucket, name in (("Objects", "box.png"), ("Scenery", "hill.png")):
            group = root / bucket / "_ambiguous"
            group.mkdir(parents=True)
            (group / name).write_bytes(png_bytes(8, 8))
            (group / f"{name}.json").write_text("{}")     # sidecars are not pending
        return root

    def test_a_hand_nested_group_is_found_not_skipped(self):
        """The shape nobody writes by accident must still be reviewed."""
        root = self.tree()
        deep = root / "Objects" / "a" / "b" / "_ambiguous"
        deep.mkdir(parents=True)
        (deep / "deep.png").write_bytes(png_bytes(8, 8))
        queue = sorter.media_review_queue(root)
        self.assertEqual(sorted(item["name"] for item in queue["items"]),
                         ["box.png", "deep.png", "hill.png"])

    def test_a_bucket_shaped_root_is_still_reviewed(self):
        """`--media-root` can point straight at the folder that holds the group."""
        root = self.dir / "out"
        group = root / sorter.REVIEW_DIR
        group.mkdir(parents=True)
        (group / "solo.png").write_bytes(png_bytes(8, 8))
        queue = sorter.media_review_queue(root)
        self.assertEqual([item["name"] for item in queue["items"]], ["solo.png"])

    def test_sidecars_and_non_files_are_not_pending(self):
        root = self.tree()
        (root / "Objects" / "_ambiguous" / "notes.txt").write_text("x")
        walked = [str(path) for path in sorter._ambiguous_groups(root)]
        self.assertEqual(sorted(Path(p).name for p in walked), ["box.png", "hill.png"])

    def test_a_tree_layout_group_is_named_after_its_bucket(self):
        """`--layout tree` parks a picture a folder deeper; the bucket is still the bucket."""
        root = self.dir / "out"
        group = root / "Charts & Data" / "real_life" / "_ambiguous"
        group.mkdir(parents=True)
        (group / "chart.png").write_bytes(png_bytes(8, 8))
        item = sorter.media_review_queue(root)["items"][0]
        self.assertEqual(item["bucket"], "Charts & Data")
        self.assertEqual(item["question"], "Keep this in Charts & Data?")
        # a "yes" still promotes in place, inside the dimension folder
        with self.quiet():
            sorter.review_media(root, sorter.Answers([(str(group / "chart.png"), True)]),
                                options=sorter.ReviewOptions(no_prompt=True))
        self.assertTrue((root / "Charts & Data" / "real_life" / "chart.png").is_file())
        record = json.loads((root / sorter.REVIEW_JOURNAL).read_text().splitlines()[-1])
        self.assertEqual(record["changes"][0]["from"], "Charts & Data")

    def test_the_pane_and_the_commit_see_the_same_list(self):
        root = self.tree()
        queue = sorter.media_review_queue(root)
        walked = [str(path) for path in sorter._ambiguous_groups(root)]
        self.assertEqual(sorted(item["path"] for item in queue["items"]), walked)
        with self.quiet():
            stats = sorter.review_media(
                root, sorter.Answers(),
                options=sorter.ReviewOptions(dry_run=True, no_prompt=True))
        self.assertEqual(stats["asked"], len(walked))
        self.assertEqual(stats["dry"], len(walked))

    def test_recheck_reads_the_same_list(self):
        """A re-ask must argue about the same pictures the pane is showing."""
        root = self.tree()
        with patch_owner("_ambiguous_groups",
                                        side_effect=AssertionError("recheck made its own list")):
            with self.assertRaises(AssertionError):
                sorter.media_recheck(root, self.base, ruleset=None)


class TestSlotLimits(SlotHTTPMixin, SorterTest):
    """Limits that stop the slot being a free-for-all on the host it runs on (#21)."""

    def media_tree(self):
        root = self.dir / "out"
        group = root / "Objects" / "_ambiguous"
        group.mkdir(parents=True)
        (group / "odd.png").write_bytes(png_bytes(8, 8))
        return root

    def test_an_upload_over_the_cap_is_refused_with_a_message_not_a_reset(self):
        """Three megabytes against a one-megabyte cap: the caller must read why.

        The body is deliberately larger than a socket buffer. Refusing without draining
        means the client is still writing when the server closes, so it sees a broken
        pipe instead of the 400 that says what happened.
        """
        port = self.start_slot(max_upload_mb=1)
        blob = b"x" * (3 * 1024 * 1024)             # one megabyte is the cap here
        body, ctype = self.multipart(files=[("file", "in.tachibk", blob)])
        status, _headers, payload = self.call(port, "/api/sort/mihon", body, ctype=ctype)
        self.assertEqual(status, 400)
        self.assertIn("byte cap", json.loads(payload)["error"])

    def test_a_json_body_is_capped_at_exactly_4_mib(self):
        out = self.media_tree()
        port = self.start_slot(media_root=out)
        limit = 4 * 1024 * 1024
        payload = {"out": str(out), "pad": ""}
        payload["pad"] = "x" * (limit - len(json.dumps(payload).encode()))
        raw = json.dumps(payload).encode()
        self.assertEqual(len(raw), limit)             # the boundary itself is accepted
        status, _headers, body = self.call(port, "/api/media/queue", raw,
                                           ctype="application/json")
        self.assertEqual(status, 200, body[:200])
        self.assertEqual(json.loads(body)["pending"], 1)
        payload["pad"] += "x"                         # one byte over is refused
        status, _headers, body = self.call(port, "/api/media/queue",
                                           json.dumps(payload).encode(),
                                           ctype="application/json")
        self.assertEqual(status, 400)
        self.assertIn("4 MiB", json.loads(body)["error"])

    def test_an_unusable_session_dir_warns_and_the_slot_still_serves(self):
        """One bad flag must not take the slot down; the review does not need it."""
        out = self.media_tree()
        blocker = self.dir / "not-a-directory"
        blocker.write_text("in the way")
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            port = self.start_slot(media_root=out, session_dir=blocker / "state")
        self.assertIn("cannot use --session-dir", stderr.getvalue())
        status, _headers, body = self.call(port, "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"], "LibrarySorter")
        status, _headers, body = self.call_json(port, "/api/media/queue", {"out": str(out)})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["pending"], 1)


class TestJournalResilience(SlotHTTPMixin, SorterTest):
    """The log is the thing that survives a crash, so it has to survive itself (#21)."""

    def test_the_journal_rotates_without_losing_records(self):
        root = self.dir / "root"
        root.mkdir()
        with unittest.mock.patch.object(journal_mod, "JOURNAL_MAX_BYTES", 400):
            for n in range(12):
                sorter.journal_append(root, "stage", mode="media", staged=n,
                                      changes=[{"id": f"p{n}.png", "to": "Scenes"}])
        live = root / sorter.REVIEW_JOURNAL
        rotated = root / sorter.JOURNAL_ROTATED
        self.assertTrue(live.is_file())
        self.assertTrue(rotated.is_file(), "the journal never rotated")
        # One generation is kept, so the oldest records are dropped on purpose; what
        # must survive is a contiguous recent tail, with no half-written record left
        # behind by the rotation and no record counted twice.
        written = []
        for path in (rotated, live):
            for line in path.read_text().splitlines():
                written.append(json.loads(line)["staged"])
        self.assertEqual(len(written), len(set(written)), "a record was written twice")
        self.assertEqual(written[-1], 11, "the newest record must survive")
        self.assertEqual(written, list(range(written[0], 12)),
                         "the tail must be contiguous across the rotation")
        # the live file stays bounded: rotation happens before the append, so one
        # record is the most it can overshoot by
        self.assertLess(live.stat().st_size, 400 + 400)

    def test_a_torn_last_line_is_skipped_not_fatal(self):
        root = self.dir / "root"
        root.mkdir()
        path = root / sorter.REVIEW_JOURNAL
        first = {"t": "2026-01-01T00:00:00+00:00", "event": "stage", "mode": "media",
                 "changes": [{"id": "a.png", "to": "Scenes"}]}
        second = {"t": "2026-01-01T00:00:01+00:00", "event": "stage", "mode": "media",
                  "changes": [{"id": "b.png", "to": "Objects"}]}
        path.write_text(json.dumps(first) + "\n" + json.dumps(second) + "\n"
                        + '{"t": "2026-01-01T00:00:02+00:00", "event": "sta')
        records = sorter.read_journal(root, limit=None)
        self.assertEqual([record["changes"][0]["id"] for record in records],
                         ["a.png", "b.png"])
        # the snapshot can be rebuilt from what survived
        self.assertEqual({entry["id"]: entry["bucket"]
                          for entry in sorter.replay_staged(root)},
                         {"a.png": "Scenes", "b.png": "Objects"})

    def test_concurrent_snapshot_writes_do_not_lose_entries(self):
        """Two tabs staging at once is the case `_SESSION_LOCK` exists for (#7)."""
        root = self.dir / "root"
        root.mkdir()

        def worker(n):
            for i in range(3):
                sorter.write_session(root, committed=[{"key": f"t{n}-{i}", "bucket": "Scenes"}])

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        session = json.loads((root / sorter.REVIEW_SESSION).read_text())
        keys = [row["key"] for row in session["committed"]]
        self.assertEqual(len(keys), 24, "a read-modify-write lost an entry")
        self.assertEqual(len(set(keys)), 24)

    def test_two_clicks_at_once_are_both_in_the_log(self):
        """Every click is journaled, even when two land in the same instant."""
        root = self.dir / "out"
        group = root / "Objects" / "_ambiguous"
        group.mkdir(parents=True)
        for n in range(6):
            (group / f"p{n}.png").write_bytes(png_bytes(8, 8))
        port = self.start_slot(media_root=root)
        statuses = []

        def click(n):
            staged = [{"id": f"p{n}.png", "label": f"p{n}.png", "kind": "bucket",
                       "bucket": "Scenes"}]
            statuses.append(self.call_json(port, "/api/media/stage",
                                           {"out": str(root), "staged": staged})[0])

        threads = [threading.Thread(target=click, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(statuses, [200] * 6)
        events = [json.loads(line) for line
                  in (root / sorter.REVIEW_JOURNAL).read_text().splitlines()]
        stages = [event for event in events if event["event"] == "stage"]
        self.assertEqual(len(stages), 6, "a click was dropped from the log")
        logged = {change["id"] for event in stages for change in event["changes"]}
        self.assertEqual(logged, {f"p{n}.png" for n in range(6)})


def load_phase0():
    """The Phase 0 worksheet is a tool, not a module: load it from its path, once."""
    cached = globals().get("_PHASE0")
    if cached is None:
        path = Path(__file__).resolve().parents[1] / "tools" / "phase0_report.py"
        spec = importlib.util.spec_from_file_location("phase0_report", path)
        cached = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cached)
        globals()["_PHASE0"] = cached
    return cached


class TestPhase0Report(unittest.TestCase):
    """`tools/phase0_report.py` — the numbers the plan gates on, from a real run's files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tool = load_phase0()

    def report(self, rows, name=None):
        path = self.root / (name or sorter.REPORT_NAME)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    def answers(self, rows, name=None):
        path = self.root / (name or "review-answers.jsonl")
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    def row(self, name, bucket, source="model", review=False):
        return {"src": str(self.root / name), "dest": "", "bucket": bucket,
                "source": source, "confidence": 0.8, "why": "", "needs_review": review,
                "question": "", "candidates": [], "meta": {}, "probe": {}}

    def test_the_names_it_reads_are_the_names_the_sorter_writes(self):
        self.assertEqual(self.tool.REPORT_NAME, sorter.REPORT_NAME)
        self.assertEqual(self.tool.MANIFEST_NAME, sorter.MANIFEST_NAME)
        self.assertEqual(self.tool.REVIEW_JOURNAL, sorter.REVIEW_JOURNAL)
        self.assertEqual(self.tool.REVIEW_SESSION, sorter.REVIEW_SESSION)

    def test_counts_shares_and_bars_come_from_the_report(self):
        rows = [self.row(f"a{i}.png", "Objects" if i < 6 else "Scenes",
                         source="rule" if i < 3 else ("model+2nd" if i < 5 else "model"),
                         review=i >= 7)
                for i in range(10)]
        self.report(rows)
        data = self.tool.build_report(self.root)
        self.assertEqual(data["items"], 10)
        self.assertEqual(data["review_flagged"], 3)
        self.assertEqual(data["escalated"], 2)
        self.assertEqual(data["sources"]["rule"]["items"], 3)
        self.assertEqual(data["sources"]["model"]["items"], 7,
                         "the +2nd rows are model decisions that were re-read, not a 5th kind")
        self.assertEqual(data["checks"]["review_volume"]["value"], "30.0%")
        self.assertFalse(data["checks"]["review_volume"]["ok"], "30% is above the 20% bar")
        self.assertEqual(data["checks"]["escalation_share"]["value"], "20.0%")
        self.assertTrue(data["checks"]["escalation_share"]["ok"])
        self.assertIsNone(data["checks"]["default_hit"]["ok"], "nothing was reviewed yet")
        self.assertEqual(data["truth_source"], "")

    def test_review_answers_give_the_default_hit_rate_and_the_misses(self):
        rows = [self.row("kept1.png", "Objects", review=True),
                self.row("kept2.png", "Objects", review=True),
                self.row("kept3.png", "Scenes", review=True),
                self.row("moved.png", "Objects", review=True),
                self.row("quiet.png", "Objects", review=False)]
        self.report(rows)
        self.answers([{"path": str(self.root / "kept1.png"), "bucket": "Objects",
                       "answer": True},
                      {"path": str(self.root / "kept2.png"), "bucket": "Objects",
                       "answer": True},
                      {"path": str(self.root / "kept3.png"), "bucket": "Scenes",
                       "answer": True},
                      {"path": str(self.root / "moved.png"), "bucket": "Scenes",
                       "answer": False}])
        data = self.tool.build_report(self.root)
        self.assertEqual(data["truth_source"], "review-answers.jsonl")
        self.assertEqual(data["judged"], 4)
        self.assertEqual(data["kept"], 3)
        self.assertEqual(data["moved"], 1)
        self.assertEqual(data["checks"]["default_hit"]["value"], "75.0%")
        self.assertFalse(data["checks"]["default_hit"]["ok"], "75% is below the 80% bar")
        objects = next(row for row in data["per_bucket"] if row["bucket"] == "Objects")
        self.assertEqual(objects["reviewed"], 3)
        self.assertEqual(objects["miss_rate"], "33.3%")
        self.assertEqual(data["confusions"][0]["move"], "Objects -> Scenes")

    def test_the_journal_is_the_fallback_when_the_answers_log_is_gone(self):
        self.report([self.row("a.png", "Objects", review=True),
                     self.row("b.png", "Objects", review=True)])
        (self.root / sorter.REVIEW_JOURNAL).write_text(json.dumps({
            "t": "2026-12-28T00:00:00+00:00", "event": "commit", "mode": "media",
            "asked": 2, "kept": 1, "moved": 1,
            "changes": [{"id": str(self.root / "a.png"), "name": "a.png", "from": "Objects",
                         "to": None},
                        {"id": str(self.root / "b.png"), "name": "b.png", "from": "Objects",
                         "to": "Scenes"}],
        }) + "\n", encoding="utf-8")
        data = self.tool.build_report(self.root)
        self.assertEqual(data["truth_source"], sorter.REVIEW_JOURNAL)
        self.assertEqual((data["kept"], data["moved"]), (1, 1))

    def test_the_session_is_the_last_fallback(self):
        self.report([self.row("a.png", "Objects", review=True)])
        (self.root / sorter.REVIEW_SESSION).write_text(json.dumps({
            "staged": [], "committed": [{"key": str(self.root / "a.png"), "bucket": "kept"}]}),
            encoding="utf-8")
        data = self.tool.build_report(self.root)
        self.assertEqual(data["truth_source"], sorter.REVIEW_SESSION)
        self.assertEqual(data["kept"], 1)

    def test_audit_samples_only_the_unreviewed_and_labels_fold_back_in(self):
        rows = [self.row(f"r{i}.png", "Objects", review=True) for i in range(2)]
        rows += [self.row(f"u{i}.png", "Scenes") for i in range(6)]
        self.report(rows)
        self.answers([{"path": str(self.root / "r0.png"), "bucket": "Objects", "answer": True},
                      {"path": str(self.root / "r1.png"), "bucket": "Objects", "answer": True}])
        path, sampled, pending = self.tool.write_audit(self.root, 3, seed=7)
        self.assertEqual((sampled, pending), (3, 6))
        audit = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertNotIn(str(self.root / "r0.png"), {row["src"] for row in audit})
        self.assertEqual([row["verdict"] for row in audit], ["", "", ""])

        for index, row in enumerate(audit):
            row["verdict"] = "ok" if index == 0 else "Objects"   # one right, two misses
        path.write_text("".join(json.dumps(row) + "\n" for row in audit), encoding="utf-8")
        data = self.tool.build_report(self.root, labels_path=path)
        self.assertIn("phase0-audit.jsonl", data["truth_source"])
        self.assertEqual(data["judged"], 5)
        self.assertEqual(data["moved"], 2, "two of the three hand labels are misses")

        # and the filled-in audit file is picked up without --labels
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.tool.main(["--out", str(self.root)]), 0)
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.tool.main(["--out", str(self.root), "--json"])
        self.assertIn("phase0-audit.jsonl", json.loads(buffer.getvalue())["truth_source"])

    def test_strict_exits_nonzero_when_a_bar_fails(self):
        rows = [self.row(f"a{i}.png", "Objects", review=i < 6) for i in range(10)]
        self.report(rows)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.tool.main(["--out", str(self.root)]), 0)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.tool.main(["--out", str(self.root), "--strict"]), 1)

    def test_no_rows_is_a_clear_error(self):
        with self.assertRaises(SystemExit) as caught:
            self.tool.build_report(self.root)
        self.assertIn(sorter.REPORT_NAME, str(caught.exception))

    # ------------------------------------------------------------------ #
    # the Mihon half of the gate
    # ------------------------------------------------------------------ #

    def mihon_rows(self):
        return [
            {"key": "1:m/1", "title": "Alpha", "genres": ["Action"], "bucket": "Characters",
             "confidence": 0.9, "source": "rule", "needs_review": False},
            {"key": "1:m/2", "title": "Beta", "genres": ["Action"], "bucket": "Characters",
             "confidence": 0.5, "source": "model", "needs_review": True,
             "candidates": ["Scenery"]},
            {"key": "1:m/3", "title": "Gamma", "genres": [], "bucket": "Scenery",
             "confidence": 0.55, "source": "model+2nd", "needs_review": True,
             "candidates": ["Charts & Data"]},
            {"key": "1:m/4", "title": "Delta", "genres": ["Romance"], "bucket": "Unsorted",
             "confidence": 0.3, "source": "default", "needs_review": True,
             "candidates": ["Characters"]},
            {"key": "1:m/5", "title": "Epsilon", "genres": ["Comedy"], "bucket": "Characters",
             "confidence": 0.95, "source": "rule", "needs_review": False},
        ]

    def mihon_backup(self):
        backup = self.root / "lib.sorted.tachibk"
        backup.write_bytes(b"placeholder")      # the tool only ever reads the report
        self.report(self.mihon_rows(), name="lib.sorted.tachibk.report.jsonl")
        return backup

    def session(self, changes):
        state = self.root / "state"
        state.mkdir(exist_ok=True)
        (state / sorter.REVIEW_JOURNAL).write_text(
            json.dumps({"event": "commit", "job": "j1", "changes": changes}) + "\n",
            encoding="utf-8")
        return state

    def test_mihon_counts_deciders_and_review_volume(self):
        backup = self.mihon_backup()
        data = self.tool.build_mihon_report(backup)
        self.assertEqual(data["kind"], "mihon")
        self.assertEqual(data["items"], 5)
        self.assertEqual(data["review_flagged"], 3)
        self.assertEqual(data["escalated"], 1)
        self.assertEqual(data["sources"]["rule"]["items"], 2)
        self.assertEqual(data["checks"]["review_volume"]["value"], "60.0%")
        self.assertFalse(data["checks"]["review_volume"]["ok"])
        self.assertEqual(data["truth_source"], "", "no journal and no labels yet")
        rendered = self.tool.render(data)
        self.assertIn("Mihon run", rendered)
        self.assertIn("| Category |", rendered)

    def test_the_session_journal_is_the_mihon_ground_truth(self):
        backup = self.mihon_backup()
        state = self.session([{"id": "Beta", "name": "Beta", "from": "Characters", "to": ""},
                             {"id": "Gamma", "name": "Gamma", "from": "Scenery",
                              "to": "Charts & Data"}])
        data = self.tool.build_mihon_report(backup, session_dir=state)
        self.assertEqual(data["judged"], 2)
        self.assertEqual(data["kept"], 1)
        self.assertEqual(data["moved"], 1)
        self.assertIn("review-journal.jsonl", data["truth_source"])
        self.assertEqual(data["checks"]["default_hit"]["value"], "50.0%")
        self.assertEqual(data["confusions"][0]["move"], "Scenery -> Charts & Data")
        scenery = next(row for row in data["per_bucket"] if row["bucket"] == "Scenery")
        self.assertEqual(scenery["miss_rate"], "100.0%")

    def test_a_hand_label_naming_the_same_category_is_not_a_miss(self):
        backup = self.mihon_backup()
        labels = self.root / "labels.jsonl"
        labels.write_text(json.dumps({"title": "Alpha", "verdict": "Characters"}) + "\n"
                          + json.dumps({"title": "Delta", "verdict": "ok"}) + "\n",
                          encoding="utf-8")
        data = self.tool.build_mihon_report(backup, labels_path=labels)
        self.assertEqual(data["judged"], 2)
        self.assertEqual(data["kept"], 2, "a label naming the landing category is a pass")
        self.assertEqual(data["confusions"], [])

    def test_mihon_audit_names_titles_and_skips_what_the_journal_answered(self):
        backup = self.mihon_backup()
        state = self.session([{"id": "Beta", "name": "Beta", "from": "Characters", "to": ""}])
        path, sampled, pending = self.tool.write_mihon_audit(backup, 4, seed=1, session_dir=state)
        self.assertEqual(pending, 4, "one of five was already committed in the pane")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["verdict"] == "" for row in rows))
        self.assertTrue(all(row["title"] for row in rows))
        self.assertNotIn("Beta", [row["title"] for row in rows])

    def test_a_filled_audit_is_picked_up_without_labels(self):
        backup = self.mihon_backup()
        path, _sampled, _pending = self.tool.write_mihon_audit(backup, 2, seed=3)
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        rows[0]["verdict"] = "ok"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        data = self.tool.build_mihon_report(backup, labels_path=path)
        self.assertIn("phase0-audit.jsonl", data["truth_source"])
        self.assertGreaterEqual(data["judged"], 1)

    def test_a_missing_report_says_how_to_make_one(self):
        backup = self.root / "nothing.tachibk"
        backup.write_bytes(b"x")
        with self.assertRaises(SystemExit) as caught:
            self.tool.build_mihon_report(backup)
        self.assertIn("sorter.py mihon", str(caught.exception.code))

    def test_out_and_mihon_are_mutually_exclusive(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                self.tool.main(["--out", str(self.root), "--mihon", str(self.root / "b.tachibk")])

    def test_json_output_matches_the_table(self):
        self.report([self.row("a.png", "Objects")])
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.tool.main(["--out", str(self.root), "--json"]), 0)
        data = json.loads(buffer.getvalue())
        self.assertEqual(data["items"], 1)
        self.assertEqual(data["buckets"][0]["bucket"], "Objects")


class TestDoctor(SorterTest):
    """`sorter.py doctor` — the preflight, and the fact that it never dies mid-check."""

    def doctor(self, *extra, expect_exit=None):
        argv = ["doctor", "--url", self.base, *extra]
        if expect_exit is None:
            return sorter.main(argv)
        with self.assertRaises(SystemExit) as caught:
            sorter.main(argv)
        self.assertEqual(caught.exception.code, expect_exit)
        return None

    def doctor_json(self, *extra, expect_exit=None):
        argv = ["doctor", "--url", self.base, "--json", *extra]
        buffer = io.StringIO()
        if expect_exit is None:
            with contextlib.redirect_stdout(buffer):
                sorter.main(argv)
        else:
            with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit) as caught:
                sorter.main(argv)
            self.assertEqual(caught.exception.code, expect_exit)
        return json.loads(buffer.getvalue())

    def pictures(self, count=3, folder="pics"):
        root = self.dir / folder
        root.mkdir(exist_ok=True)
        for index in range(count):
            (root / f"p{index}.png").write_bytes(png_bytes(8, 8))
        return root

    def mihon_backup(self, path=None):
        path = path or self.dir / "lib.tachibk"
        data, _proto = backup_bytes(
            [manga_bytes(source=i, url=f"m/{i}", title=f"Title {i}", genres=("Action",))
             for i in range(1, 4)],
            categories=[("Unsorted", 1)])
        path.write_bytes(data)
        return path

    def test_a_good_setup_passes_and_suggests_the_next_command(self):
        pics = self.pictures()
        out = self.dir / "sorted"
        report = self.doctor_json("--input", str(pics), "--out", str(out))
        self.assertTrue(report["ok"])
        self.assertEqual(report["failures"], 0)
        names = [check["name"] for check in report["checks"]]
        self.assertEqual(names, list(sorter.CHECKS))
        statuses = {check["name"]: check["status"] for check in report["checks"]}
        self.assertEqual(statuses["endpoint"], "ok")
        self.assertEqual(statuses["model"], "ok")
        self.assertEqual(statuses["context"], "ok")
        self.assertEqual(statuses["rules"], "ok")
        self.assertEqual(statuses["input"], "ok")
        self.assertIn("--limit 5 --dry-run", report["next"])
        self.assertIn("3 picture(s)", report["checks"][names.index("input")]["detail"])

    def test_no_endpoint_is_a_failure_not_a_crash(self):
        with unittest.mock.patch.dict(os.environ, {"KCPP_URL": ""}, clear=False):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer), self.assertRaises(SystemExit) as caught:
                sorter.main(["doctor"])
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("no endpoint configured", buffer.getvalue())
        self.assertIn("koboldcpp_endpoint.json", buffer.getvalue())

    def test_an_endpoint_file_supplies_the_url(self):
        (self.dir / "koboldcpp_endpoint.json").write_text(
            json.dumps({"url": self.base, "api_key": "secret"}), encoding="utf-8")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sorter.main(["doctor", "--json"])
        report = json.loads(buffer.getvalue())
        endpoint = next(c for c in report["checks"] if c["name"] == "endpoint")
        self.assertEqual(endpoint["status"], "ok")
        self.assertIn("koboldcpp_endpoint.json", endpoint["detail"])
        key, source = sorter.resolve_key(sorter.build_parser().parse_args(["doctor"]))
        self.assertEqual(key, "secret")
        self.assertIn("koboldcpp_endpoint.json", source)

    def test_a_text_only_model_fails_and_says_which_preset(self):
        MockKobold.version_payload = {"version": "test-1", "llm": True, "vision": False}
        report = self.doctor_json(expect_exit=1)
        caps = next(c for c in report["checks"] if c["name"] == "capabilities")
        self.assertEqual(caps["status"], "fail")
        self.assertIn("Library Sort 8B (Library)", caps["hint"])
        self.assertFalse(report["ok"])

    def test_a_model_that_is_not_abliterated_warns_but_does_not_block(self):
        MockKobold.model_list = {"data": [{"id": "Qwen3-VL-8B-Instruct.Q6_K"}]}
        report = self.doctor_json()
        model = next(c for c in report["checks"] if c["name"] == "model")
        self.assertEqual(model["status"], "warn")
        self.assertIn("abliterated", model["hint"])
        self.assertTrue(report["ok"], "a warning must not stop a run")

    def test_a_small_context_window_fails(self):
        MockKobold.context_length = {"value": 1024}
        report = self.doctor_json(expect_exit=1)
        context = next(c for c in report["checks"] if c["name"] == "context")
        self.assertEqual(context["status"], "fail")
        self.assertIn("CustomCtxSize", context["hint"])

    def test_the_context_route_missing_is_a_skip_not_a_failure(self):
        MockKobold.context_length = None          # the mock answers 404 for it
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            sorter.main(["doctor", "--url", self.base, "--json"])
        report = json.loads(buffer.getvalue())
        context = next(c for c in report["checks"] if c["name"] == "context")
        self.assertEqual(context["status"], "skip")
        self.assertTrue(report["ok"])

    def test_a_broken_rules_file_fails_with_the_fix(self):
        bad = self.dir / "rules.json"
        bad.write_text("{not json", encoding="utf-8")
        report = self.doctor_json("--rules", str(bad), expect_exit=1)
        rules = next(c for c in report["checks"] if c["name"] == "rules")
        self.assertEqual(rules["status"], "fail")
        self.assertIn("not valid JSON", rules["detail"])

    def test_a_missing_rules_file_points_at_init_rules(self):
        report = self.doctor_json("--rules", str(self.dir / "nope.json"), expect_exit=1)
        rules = next(c for c in report["checks"] if c["name"] == "rules")
        self.assertIn("init-rules", rules["hint"])

    def test_a_real_rules_file_reports_the_buckets_it_will_use(self):
        path = self.dir / "rules.json"
        write_rules(path, [{"name": "Cats", "when": {"any": ["cat"]}},
                           {"name": "Dogs", "when": {"any": ["dog"]}}])
        report = self.doctor_json("--rules", str(path), "--kind", "media")
        rules = next(c for c in report["checks"] if c["name"] == "rules")
        self.assertEqual(rules["status"], "ok")
        self.assertIn("2 bucket(s)", rules["detail"])
        self.assertIn("default 'Unsorted'", rules["detail"])

    def test_an_empty_picture_folder_fails(self):
        empty = self.dir / "empty"
        empty.mkdir()
        report = self.doctor_json("--input", str(empty), expect_exit=1)
        source = next(c for c in report["checks"] if c["name"] == "input")
        self.assertEqual(source["status"], "fail")

    def test_output_inside_the_input_is_a_warning(self):
        pics = self.pictures()
        report = self.doctor_json("--input", str(pics), "--out", str(pics / "sorted"))
        overlap = next(c for c in report["checks"] if c["name"] == "overlap")
        self.assertEqual(overlap["status"], "warn")
        self.assertIn("re-scanned", overlap["hint"])

    def test_an_unwritable_destination_fails(self):
        blocker = self.dir / "blocked"
        blocker.write_text("not a folder", encoding="utf-8")
        report = self.doctor_json("--out", str(blocker / "sorted"), expect_exit=1)
        output = next(c for c in report["checks"] if c["name"] == "output")
        self.assertEqual(output["status"], "fail")

    def test_a_second_endpoint_that_is_the_primary_one_warns(self):
        report = self.doctor_json("--second-url", self.base + "/")
        escalation = next(c for c in report["checks"] if c["name"] == "escalation")
        self.assertEqual(escalation["status"], "warn")
        self.assertIn("same model", escalation["hint"])

    def test_mihon_kind_counts_the_backup_and_finds_the_review_category(self):
        path = self.mihon_backup()
        data, _proto = backup_bytes(
            [manga_bytes(source=i, url=f"m/{i}", title=f"Title {i}")
             for i in range(1, 3)],
            categories=[("Unsorted", 1), (sorter.REVIEW_CATEGORY, 2)])
        path.write_bytes(data)
        report = self.doctor_json("--backup", str(path))
        self.assertEqual(report["kind"], "mihon")
        source = next(c for c in report["checks"] if c["name"] == "input")
        self.assertEqual(source["status"], "ok")
        self.assertIn("2 entries", source["detail"])
        self.assertIn(sorter.REVIEW_CATEGORY, source["detail"])

    def test_a_corrupt_backup_fails_without_a_traceback(self):
        bad = self.dir / "broken.tachibk"
        bad.write_bytes(b"not a backup")
        report = self.doctor_json("--backup", str(bad), expect_exit=1)
        source = next(c for c in report["checks"] if c["name"] == "input")
        self.assertEqual(source["status"], "fail")
        self.assertIn("will not open", source["detail"])

    def test_the_session_folder_is_created_and_probed(self):
        target = self.dir / "state"
        report = self.doctor_json("--session-dir", str(target))
        session = next(c for c in report["checks"] if c["name"] == "session")
        self.assertEqual(session["status"], "ok")
        self.assertTrue(target.is_dir())

    def test_the_report_is_json_safe_and_renders(self):
        report = sorter.doctor_report(self.doctor_args())
        rendered = sorter.render_doctor(report)
        self.assertIn("sorter.py doctor", rendered)
        self.assertIn("ready to run", rendered)
        json.dumps(report)          # every value must survive a notebook round-trip

    def doctor_args(self):
        parser = sorter.build_parser()
        return parser.parse_args(["doctor", "--url", self.base])

class TestPackaging(unittest.TestCase):
    """`pyproject.toml` is a claim about this directory; these check it is still true.

    A manifest that nobody reads rots: a renamed module, a script pointing at a function that moved,
    an extra nobody installs. Everything here is offline and reads the same file `pip` would.
    """

    APP = Path(__file__).resolve().parents[1]

    def manifest(self):
        return tomllib.loads((self.APP / "pyproject.toml").read_text())

    def test_the_one_optional_dependency_is_declared(self):
        project = self.manifest()["project"]
        self.assertEqual(project["dependencies"], [], "the tools are stdlib only")
        images = project["optional-dependencies"]["images"]
        self.assertTrue(any(extra.lower().startswith("pillow") for extra in images),
                        f"Pillow must be an extra, not a silent import: {images}")

    def test_every_console_script_resolves(self):
        for name, target in self.manifest()["project"]["scripts"].items():
            module_name, _, attribute = target.partition(":")
            self.assertTrue(module_name and attribute, f"{name} = {target!r} is not module:attr")
            module = importlib.import_module(module_name)
            entry = getattr(module, attribute, None)
            self.assertTrue(callable(entry), f"{name} -> {target} is not callable")

    def test_the_declared_modules_are_the_modules_on_disk(self):
        tool = self.manifest()["tool"]["setuptools"]
        declared = set(tool["py-modules"]) | set(tool["packages"])
        on_disk = {path.stem for path in self.APP.glob("*.py")}
        on_disk |= {path.name for path in self.APP.iterdir()
                    if path.is_dir() and (path / "__init__.py").is_file()}
        # `tests` is a package so `python -m unittest discover` works, but it is not shipped
        on_disk -= {"tests"}
        self.assertEqual(sorted(declared), sorted(on_disk),
                         "pyproject.toml and the directory disagree about what gets installed")
        for name in tool["packages"]:
            self.assertTrue((self.APP / name / "__init__.py").is_file(), name)

    def test_the_readme_documents_the_install(self):
        readme = (self.APP / "README.md").read_text()
        self.assertIn("pip install", readme, "the extra is only useful if it is written down")
        self.assertIn("[images]", readme)
        self.assertIn("python -m unittest discover", readme)

    def test_the_review_page_stays_where_the_slot_reads_it(self):
        """A wheel would not carry `web/`, so editable installs are what the README promises."""
        self.assertTrue((self.APP / "web" / "review.html").is_file())
        self.assertEqual(sorter.REVIEW_PAGE, self.APP / "web" / "review.html")
        page = self.manifest()["project"]
        self.assertNotIn("web", json.dumps(page), "the page is not package data and must not be claimed as one")


class TestStartSurface(SlotHTTPMixin, SorterTest):
    """`/start`, `/docs`, `/api/doctor`: the navigation surface nh-dw links to."""

    def test_the_start_page_links_every_phase_zero_tool(self):
        port = self.start_slot()
        status, headers, body = self.call(port, "/start", token=None)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")
        for needle in ("/review", "/api/doctor", "phase0_report.py", "demo_run.py",
                       "/docs/README.md"):
            self.assertIn(needle, page)
        self.assertIn('dir="rtl"', page)
        # the token in the URL has to survive the hop to the pane
        self.assertIn("URLSearchParams", page)

    def test_the_docs_index_and_the_allow_list(self):
        port = self.start_slot()
        status, _headers, body = self.call(port, "/docs", token=None)
        self.assertEqual(status, 200)
        self.assertIn(b"/docs/README.md", body)

        status, headers, body = self.call(port, "/docs/README.md", token=None)
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers.get("Content-Type", ""))
        self.assertIn(b"Sorter", body)

        for bad in ("/docs/../sorter.py", "/docs/nope.md", "/docs/"):
            status, _headers, _body = self.call(port, bad, token=None)
            self.assertIn(status, (404, 200), bad)
            if bad != "/docs/":
                self.assertEqual(status, 404, bad)

    def test_the_doctor_route_is_behind_the_token_and_lists_every_check(self):
        port = self.start_slot()
        status, _headers, _body = self.call(port, "/api/doctor", token=None)
        self.assertEqual(status, 401, "an /api/ route without the token stays closed")

        status, _headers, body = self.call(port, "/api/doctor")
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertEqual(report["source"], "slot")
        self.assertEqual([check["name"] for check in report["checks"]],
                         list(sorter.CHECKS))
        self.assertIn("checked_at", report)
        # the slot knows the endpoint but not a run folder: those rows are honest skips
        by_name = {check["name"]: check for check in report["checks"]}
        self.assertEqual(by_name["output"]["status"], "skip")
        self.assertEqual(by_name["input"]["status"], "skip")

    def test_the_doctor_answer_is_cached_between_polls(self):
        port = self.start_slot()
        _status, _headers, first = self.call(port, "/api/doctor")
        _status, _headers, second = self.call(port, "/api/doctor")
        self.assertEqual(json.loads(first)["checked_at"], json.loads(second)["checked_at"],
                         "a reloading tab must not re-probe the VM every time")
        sorter._DOCTOR_CACHE["at"] = 0.0     # do not leak the cache into other tests
        sorter._DOCTOR_CACHE["payload"] = None

    def test_a_missing_page_is_a_clear_error_not_a_traceback(self):
        from library_sorter import slot
        with self.assertRaises(slot.SlotError) as caught:
            slot.start_page_html(self.dir / "missing.html")
        self.assertIn("start page missing", str(caught.exception))
        with self.assertRaises(slot.SlotError) as caught:
            slot.doc_text("../../etc/passwd")
        self.assertIn("unknown document", str(caught.exception))


class TestDemoRun(SorterTest):
    """`tools/demo_run.py`: a full run with no model, and the worksheet that reads it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        path = Path(__file__).resolve().parents[1] / "tools" / "demo_run.py"
        spec = importlib.util.spec_from_file_location("demo_run", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.demo = module

    def test_the_demo_writes_a_complete_run(self):
        out = self.dir / "demo"
        summary = self.demo.build(out, quiet=True)
        self.assertEqual(summary["pictures"], 12)
        self.assertEqual(summary["review"], 2)
        tree = summary["tree"]
        for name in (sorter.REPORT_NAME, sorter.MANIFEST_NAME, sorter.TAXONOMY_NAME,
                     sorter.REVIEW_MANIFEST, "phase0-audit.jsonl"):
            self.assertTrue((tree / name).is_file(), name)
        self.assertTrue((out / self.demo.MARKER).is_file())
        self.assertTrue((out / "DEMO.md").is_file())
        parked = list(tree.glob(f"*/{sorter.REVIEW_DIR}/*.png"))
        self.assertEqual(len(parked), 2, "parked pictures stay inside their bucket")
        self.assertTrue(all(row["tags"] for row in
                            (json.loads(line) for line in
                             (tree / sorter.REPORT_NAME).read_text().splitlines())))

    def test_the_demo_passes_the_phase_zero_bars(self):
        out = self.dir / "demo"
        summary = self.demo.build(out, quiet=True)
        tool = load_phase0()
        data = tool.build_report(summary["tree"])
        self.assertTrue(data["checks"]["review_volume"]["ok"])
        self.assertTrue(data["checks"]["default_hit"]["ok"])
        self.assertTrue(data["checks"]["escalation_share"]["ok"])
        self.assertGreater(data["judged"], 0, "the demo has to be measurable, not just present")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(tool.main(["--out", str(summary["tree"]), "--strict"]), 0)

    def test_the_demo_notes_repeat_the_commands_with_its_own_paths(self):
        out = self.dir / "demo"
        summary = self.demo.build(out, quiet=True)
        notes = (out / "DEMO.md").read_text(encoding="utf-8")
        self.assertIn("tools/phase0_report.py", notes)
        self.assertIn(str(summary["tree"]), notes)
        self.assertIn("/start", notes)
        self.assertIn("--serve", notes)

    def test_the_demo_refuses_to_wreck_a_folder_it_did_not_make(self):
        out = self.dir / "not-a-demo"
        out.mkdir()
        (out / "important.txt").write_text("do not delete", encoding="utf-8")
        with self.assertRaises(SystemExit) as caught:
            self.demo.build(out, quiet=True)
        self.assertIn("not a demo folder", str(caught.exception))
        self.assertTrue((out / "important.txt").is_file())

    def test_the_demo_pictures_are_real_pngs_the_probe_can_read(self):
        from library_sorter import media
        blob = self.demo.png_bytes(24, 16, seed=3)
        self.assertTrue(blob.startswith(b"\x89PNG\r\n\x1a\n"))
        out = self.dir / "demo"
        summary = self.demo.build(out, count=3, quiet=True)
        pictures = sorted((summary["out"] / "in").rglob("*.png"))
        self.assertEqual(len(pictures), 3)
        for picture in pictures:
            info = media.probe_image(picture)
            self.assertGreater(info["w"], 0, "the header must be readable without Pillow")
            self.assertGreater(info["h"], 0)
            self.assertGreater(info["bytes"], 0)


class TestLayering(unittest.TestCase):
    """`sorter.py` is a facade: the leaf modules own the code, the CLI stays put.

    The split is only worth anything if it keeps working as a split, so these pin the
    contract a caller relies on (`import sorter; sorter.pb_fields(...)`) and the one the
    modules rely on (they never import the facade back).
    """

    def test_the_facade_reexports_every_name_it_moved(self):
        self.assertEqual(len(sorter.__all__), len(set(sorter.__all__)), "duplicate in __all__")
        missing = [name for name in sorter.__all__ if not hasattr(sorter, name)]
        self.assertEqual(missing, [], "listed in __all__ but not importable")

    def test_the_shared_objects_are_the_same_objects(self):
        import library_sorter.cli as cli
        import library_sorter.common as common
        import library_sorter.journal as journal
        import library_sorter.media as media
        import library_sorter.mihon as mihon
        import library_sorter.model as model
        import library_sorter.protobuf as protobuf
        import library_sorter.review as review
        import library_sorter.rules as rules
        import library_sorter.slot as slot
        import library_sorter.suggest as suggest
        self.assertIs(sorter.pb_fields, protobuf.pb_fields)
        self.assertIs(sorter.MihonManga, protobuf.MihonManga)
        self.assertIs(sorter.RuleSet, rules.RuleSet)
        self.assertIs(sorter.Haystack, rules.Haystack)
        self.assertIs(sorter.atomic_write_bytes, common.atomic_write_bytes)
        self.assertIs(sorter.SlugRegistry, common.SlugRegistry)
        self.assertEqual(sorter.REVIEW_JOURNAL, journal.REVIEW_JOURNAL)
        self.assertIs(sorter.read_journal, journal.read_journal)
        # every flow moved, name for name: the facade must not grow its own copies back
        self.assertIs(sorter.check_model, model.check_model)
        self.assertIs(sorter.write_learned_rules, suggest.write_learned_rules)
        self.assertIs(sorter.ReviewOptions, review.ReviewOptions)
        self.assertIs(sorter.Answers, review.Answers)
        self.assertIs(sorter.cmd_media, media.cmd_media)
        self.assertIs(sorter.media_recheck, media.media_recheck)
        self.assertIs(sorter.cmd_mihon, mihon.cmd_mihon)
        self.assertIs(sorter.mihon_review_queue, mihon.mihon_review_queue)
        self.assertIs(sorter.cmd_serve, slot.cmd_serve)
        self.assertIs(sorter.review_page_html, slot.review_page_html)
        self.assertIs(sorter.build_parser, cli.build_parser)
        self.assertIs(sorter.main, cli.main)
        # each definition runs in its own module's globals, which is what patching reads
        self.assertIs(sorter.chat.__globals__, vars(model))
        self.assertIs(sorter.cmd_serve.__globals__, vars(slot))
        self.assertIs(sorter.build_parser.__globals__, vars(cli))
        # the retry knob stayed with the model call it throttles, not with the leaves
        self.assertNotIn("RETRY_SLEEP", vars(rules))
        # the facade still offers the knob (it re-exports it), but the call reads it here
        self.assertIs(owning_module("RETRY_SLEEP"), model)

    def test_the_moved_definitions_are_no_longer_duplicated_in_the_facade(self):
        """A copy left behind would shadow the module and drift silently."""
        tree = ast.parse((Path(__file__).resolve().parents[1] / "sorter.py").read_text())
        defined = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                defined.add(node.name)
            elif isinstance(node, ast.Assign):
                defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
        still_there = sorted(defined & set(sorter.__all__))
        self.assertEqual(still_there, [], "these live in library_sorter/ now")

    def test_a_module_used_alone_is_fully_initialised(self):
        """Import order must not decide behaviour: `_LABEL_LOOKUP` is filled by a loop.

        Stage 2 found that loop left behind in the facade, where it happened to work because the
        facade imported the same dict object. A fresh interpreter importing only the module is the
        only way to see the difference.
        """
        script = (
            "import library_sorter.rules as rules\n"
            "assert rules._LABEL_LOOKUP, 'the label lookup is empty without sorter.py'\n"
            "assert rules.canon_label('subject', 'human') == 'character'\n"
            "assert rules.canon_label('content', 'candlestick') == 'stock_chart'\n"
            "print('ok')\n"
        )
        app_dir = Path(__file__).resolve().parents[1]
        done = subprocess.run([sys.executable, "-c", script], cwd=app_dir,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("ok", done.stdout)

    def test_the_leaf_modules_import_without_the_cli(self):
        """`library_sorter` must not drag `sorter.py` (the entry point) back in.

        `slot` borrows `build_parser` from `cli`, and `cli` imports the commands, so the
        two are only safe because that one import happens inside the function.
        """
        modules = ", ".join(f"library_sorter.{name}" for name in sorter.__all_modules__)
        script = (
            "import sys\n"
            f"import {modules}\n"
            "assert 'sorter' not in sys.modules, 'a leaf module imported the CLI facade'\n"
            "print('ok')\n"
        )
        app_dir = Path(__file__).resolve().parents[1]
        done = subprocess.run([sys.executable, "-c", script], cwd=app_dir,
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("ok", done.stdout)


class TestFetchThumbnailHosts(unittest.TestCase):
    """Cover downloads come from untrusted backup metadata: SSRF guard."""

    def test_blocks_link_local_and_credential_urls_without_fetching(self):
        with tempfile.TemporaryDirectory() as td:
            for url in ("http://169.254.169.254/latest/meta-data/",
                        "http://user:pass@127.0.0.1:9/cover.jpg",
                        "ftp://127.0.0.1/cover.jpg"):
                self.assertIsNone(sorter.fetch_thumbnail(url, td), url)
            self.assertEqual(list(Path(td).glob("*")), [])

    def test_redirect_to_link_local_literal_is_not_followed(self):
        payload = b"\xff\xd8fake-jpeg-cover-bytes"

        class CoverHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/jump":
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/cover.jpg")
                    self.end_headers()
                elif self.path == "/cover.jpg":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    self.send_error(404)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), CoverHandler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{httpd.server_address[1]}"
            with tempfile.TemporaryDirectory() as td:
                self.assertIsNone(sorter.fetch_thumbnail(base + "/jump", td))
                got = sorter.fetch_thumbnail(base + "/cover.jpg", td)
                self.assertIsNotNone(got)
                self.assertEqual(Path(got).read_bytes(), payload)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
