#!/usr/bin/env python3
"""sorter.py — rule-first sorter for Mihon backups and plain picture folders.

Two modes, one engine:

  mihon   Read a Mihon/Tachiyomi backup (`.tachibk` = gzipped protobuf, a raw
          `.proto`, or a zip holding one), decide a *category* for every library
          entry from the entry's own genres/description/title, fall back to the
          vision model (thumbnail) when that metadata is inconclusive, then write
          a NEW backup with the categories added and memberships merged.
          Optionally also writes `ComicInfo.xml` into Local Source folders, so
          the same buckets stay readable inside Mihon.
  media   Walk a folder of arbitrary pictures (2D art, 3D renders, photographs,
          manga pages, stock charts, UI screenshots) and copy each one into
          `out/<bucket>/` using the same rules, with a JSON sidecar and a
          resumable manifest.

Design rules:
  * rules first (offline, zero tokens) -> model second -> default bucket last.
    One unclassifiable item can never stop a run.
  * the input backup / input folder is never modified; output is staged then
    atomically promoted.
  * stdlib only (Pillow optional, used for exact dimensions + cheap pre-checks).
  * every model decision is cached, so a re-run costs nothing.

Examples:
  python3 sorter.py init-rules --kind mihon --out rules.json
  python3 sorter.py mihon --backup mihon.tachibk --out sorted.tachibk --rules rules.json --confirm
  python3 sorter.py media --input ~/Pictures/unsorted --out ~/Pictures/sorted --auto
  python3 sorter.py suggest --backup mihon.tachibk --out rules.json

The model half is the same abliterated vision preset librarian.py uses (see
MODEL.md): refusals on ecchi/explicit covers would break a bulk run, so
`sorter.py` warns when the loaded model does not look abliterated.
"""

import argparse
import contextlib
import difflib
import errno
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import librarian  # noqa: E402  (shared endpoint/SSE/vision/atomic-write plumbing)

die = librarian.die
norm_tag = librarian._norm_tag

SORTER_VERSION = "1"
REPORT_NAME = "sort-report.jsonl"
MANIFEST_NAME = "sort-manifest.jsonl"
#: Sub-folder inside a bucket that holds "probably yes, confirm" pictures.  Ambiguous
#: items stay *in their bucket* (the user's call: keep it, but in its own group) so the
#: follow-up pass is a plain yes/no question per file.
REVIEW_DIR = "_ambiguous"
#: Where a rejected picture goes when the reviewer answers "no".
REJECT_DIR = "_rejected"
REVIEW_MANIFEST = "review-answers.jsonl"
#: Mihon category that collects every entry whose bucket is a guess.
REVIEW_CATEGORY = "Needs review"
COMICINFO_NAME = "ComicInfo.xml"
# Formats the KoboldCpp vision front-end can actually decode. Anything else is
# only picked up when the operator asks for it explicitly via --ext, because a
# wrong extension here means a 400 from the server mid-run, not a sorted file.
IMAGE_EXTS = set(librarian.IMAGE_EXTS)
EXTRA_EXTS = {".avif", ".jxl", ".tif", ".tiff", ".heic"}
RETRY_SLEEP = 2.0
MODEL_MODES = ("offline", "metadata", "auto", "thumbnail")


# --------------------------------------------------------------------------- #
# tiny protobuf codec (write/read, unknown fields preserved byte-for-byte)
# --------------------------------------------------------------------------- #

def _pb_read_varint(buf, i):
    shift = 0
    value = 0
    n = len(buf)
    while True:
        if i >= n:
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def pb_varint(value):
    if value < 0:
        raise ValueError("negative varint")
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        out.append(b | (0x80 if value else 0))
        if not value:
            return bytes(out)


def pb_fields(data):
    """Decode one message into [(field_no, wire_type, value)] in wire order.

    Varints decode to int, length-delimited/fixed decode to bytes. Order and every
    unknown field is kept so a re-encode is lossless for fields we do not touch.
    """
    fields = []
    i, n = 0, len(data)
    while i < n:
        key, i = _pb_read_varint(data, i)
        fno, wt = key >> 3, key & 7
        if fno == 0:
            raise ValueError("field number 0 is invalid")
        if wt == 0:
            value, i = _pb_read_varint(data, i)
        elif wt == 1:
            if i + 8 > n:
                raise ValueError("truncated fixed64")
            value = bytes(data[i:i + 8])
            i += 8
        elif wt == 2:
            length, i = _pb_read_varint(data, i)
            if i + length > n:
                raise ValueError("truncated length-delimited field")
            value = bytes(data[i:i + length])
            i += length
        elif wt == 5:
            if i + 4 > n:
                raise ValueError("truncated fixed32")
            value = bytes(data[i:i + 4])
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        fields.append((fno, wt, value))
    return fields


def pb_encode(fields):
    out = bytearray()
    for fno, wt, value in fields:
        out += pb_varint((fno << 3) | wt)
        if wt == 0:
            out += pb_varint(int(value))
        elif wt == 2:
            if isinstance(value, str):
                data = value.encode("utf-8")
            elif isinstance(value, int):
                data = pb_varint(value)
            else:
                data = bytes(value)
            out += pb_varint(len(data))
            out += data
        elif wt in (1, 5):
            raw = bytes(value)
            if len(raw) != (8 if wt == 1 else 4):
                raise ValueError("bad fixed-width payload")
            out += raw
        else:
            raise ValueError(f"unsupported wire type {wt}")
    return bytes(out)


def pb_get(fields, no, default=None):
    for fno, _wt, value in fields:
        if fno == no:
            return value
    return default


def pb_all(fields, no):
    return [value for fno, _wt, value in fields if fno == no]


def pb_text(fields, no):
    value = pb_get(fields, no)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("utf-8", "replace")
    return None


def pb_int(fields, no, default=0):
    value = pb_get(fields, no)
    return value if isinstance(value, int) else default


# --------------------------------------------------------------------------- #
# Mihon / Tachiyomi backup container + model
# --------------------------------------------------------------------------- #

def _looks_like_backup_proto(data):
    try:
        fields = pb_fields(data)
    except Exception:
        return False
    if not fields:
        return False
    # A Backup is a flat stream of field 1 (manga) / 2 (categories) messages.
    return any(fno == 1 and wt == 2 for fno, wt, _v in fields)


def unwrap_backup(blob):
    """Return (protobuf_bytes, container) for gzip / zip / raw backup bytes."""
    if blob[:2] == b"\x1f\x8b":
        try:
            proto = gzip.decompress(blob)
        except OSError as exc:
            raise ValueError(f"gzip container is damaged: {exc}") from exc
        if not _looks_like_backup_proto(proto):
            raise ValueError("gunzipped data is not a Mihon backup")
        return proto, "gzip"
    if blob[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                try:
                    data = zf.read(info)
                except Exception:
                    continue
                try:
                    cand = gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data
                except OSError:
                    continue
                if _looks_like_backup_proto(cand):
                    return cand, "zip"
        raise ValueError("zip container holds no Mihon backup")
    if _looks_like_backup_proto(blob):
        return blob, "proto"
    raise ValueError("not a Mihon/Tachiyomi backup (expected gzip, zip or protobuf)")


def wrap_backup(proto, container="gzip"):
    if container == "proto":
        return proto
    if container == "zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("backup.proto", gzip.compress(proto, 6, mtime=0))
        return buf.getvalue()
    return gzip.compress(proto, 6, mtime=0)


class MihonCategory:
    """BackupCategory { name = 1, order = 2, flags = 100 }."""

    __slots__ = ("name", "order", "flags")

    def __init__(self, name, order, flags=0):
        self.name = name
        self.order = int(order)
        self.flags = int(flags or 0)

    @classmethod
    def parse(cls, payload):
        fields = pb_fields(payload)
        return cls(pb_text(fields, 1) or "", pb_int(fields, 2, 0), pb_int(fields, 100, 0))

    def encode(self):
        fields = [(1, 2, self.name), (2, 0, self.order)]
        if self.flags:
            fields.append((100, 0, self.flags))
        return pb_encode(fields)


class MihonManga:
    """The subset of BackupManga the sorter reads, plus a lossless re-encode."""

    def __init__(self, fields):
        self.fields = list(fields)

    # -- read ------------------------------------------------------------- #
    @property
    def source(self):
        return pb_int(self.fields, 1, 0)

    @property
    def url(self):
        return pb_text(self.fields, 2) or ""

    @property
    def title(self):
        return pb_text(self.fields, 3) or ""

    @property
    def artist(self):
        return pb_text(self.fields, 4) or ""

    @property
    def author(self):
        return pb_text(self.fields, 5) or ""

    @property
    def description(self):
        return pb_text(self.fields, 6) or ""

    @property
    def genres(self):
        out = []
        for value in pb_all(self.fields, 7):
            if isinstance(value, bytes):
                out.append(value.decode("utf-8", "replace"))
        return [g.strip() for g in out if g.strip()]

    @property
    def thumbnail_url(self):
        return pb_text(self.fields, 9) or ""

    @property
    def favorite(self):
        # kotlinx omits default scalars: an absent `favorite` (100) means true.
        value = pb_get(self.fields, 100)
        return True if value is None else bool(value)

    @property
    def categories(self):
        return [v for v in pb_all(self.fields, 17) if isinstance(v, int)]

    @property
    def key(self):
        return f"{self.source}:{self.url}"

    # -- write ------------------------------------------------------------ #
    def with_categories(self, orders):
        """Replace the category list, keeping every other field exactly as parsed."""
        orders = sorted({int(o) for o in orders})
        new_fields = []
        inserted = False
        for fno, wt, value in self.fields:
            if fno == 17:
                if not inserted:
                    new_fields.extend((17, 0, o) for o in orders)
                    inserted = True
                continue
            new_fields.append((fno, wt, value))
        if not inserted:
            new_fields.extend((17, 0, o) for o in orders)
        return MihonManga(new_fields)

    def encode(self):
        return pb_encode(self.fields)


class MihonBackup:
    """Flat parse of the backup stream: manga (1), categories (2), everything else raw."""

    def __init__(self, proto):
        self.fields = pb_fields(proto)
        self.mangas = [MihonManga(pb_fields(v)) for fno, wt, v in self.fields
                       if fno == 1 and wt == 2]
        self.categories = [MihonCategory.parse(v) for fno, wt, v in self.fields
                           if fno == 2 and wt == 2]
        if not self.mangas and not self.categories:
            raise ValueError("backup contains neither manga nor categories")

    def category_by_name(self):
        return {c.name.strip().lower(): c for c in self.categories}

    def replace_mangas(self, mangas):
        if len(mangas) != len(self.mangas):
            raise ValueError("manga count changed during rewrite")
        self.mangas = list(mangas)

    def encode(self, categories=None):
        cats = self.categories if categories is None else categories
        out = []
        index = 0
        for fno, wt, value in self.fields:
            if fno == 1 and wt == 2:
                out.append((1, 2, self.mangas[index].encode()))
                index += 1
            elif fno == 2 and wt == 2:
                continue  # re-emitted at the end, in Mihon's own wire order
            else:
                out.append((fno, wt, value))
        out.extend((2, 2, c.encode()) for c in cats)
        return pb_encode(out)


def load_backup(path):
    path = Path(path).expanduser()
    blob = path.read_bytes()
    proto, container = unwrap_backup(blob)
    backup = MihonBackup(proto)
    return backup, container


def atomic_write_bytes(path, data, mode=0o644):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.is_symlink():
        raise ValueError(f"refusing to write through symlink: {tmp}")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return path


# --------------------------------------------------------------------------- #
# rules engine (shared by both modes)
# --------------------------------------------------------------------------- #

NAMESPACES = ("genre", "tag", "subject", "content", "dimension", "nsfw",
              "author", "source", "aspect", "size", "ns")
def norm_text(value):
    return " ".join(str(value).lower().replace("_", " ").split())


class Haystack:
    """Everything a rule can point at, normalised once per item."""

    def __init__(self):
        self.ns = {}
        self._blob_parts = []
        self.text = ""
        self._blob = None

    def add(self, namespace, value):
        if value is None:
            return
        text = norm_text(value)
        if not text:
            return
        bucket = self.ns.setdefault(namespace, set())
        if text in bucket:
            return
        bucket.add(text)
        self._blob = None

    def add_text(self, value):
        """Free text (title, description, caption): substring-searchable."""
        if not value:
            return
        self._blob_parts.append(norm_text(value))
        self._blob = None

    def add_plain(self, *values):
        for value in values:
            self.add("plain", value)

    def freeze(self):
        self.text = " ".join(self._blob_parts)
        parts = list(self._blob_parts)
        for values in self.ns.values():
            parts.extend(values)
        self._blob = " " + " ".join(p for p in parts if p) + " "
        return self

    def __contains__(self, term):
        """Word-boundary containment: "art" matches "cover art", not "artwork"."""
        if self._blob is None:
            self.freeze()
        return f" {term} " in self._blob

    def namespace(self, namespace):
        if self._blob is None:
            self.freeze()
        return self.ns.get(namespace, set())


def _term_hit(term, hay):
    term = str(term).strip()
    if not term:
        return False
    if term.lower().startswith("re:"):
        try:
            return re.search(term[3:], hay.text, re.I) is not None
        except re.error:
            return False
    if ":" in term:
        namespace, value = term.split(":", 1)
        namespace = norm_text(namespace).replace(" ", "")
        value = norm_text(value)
        if not value:
            return False
        if namespace not in NAMESPACES and not hay.namespace(namespace):
            # unknown namespace with no data is simply "no match"
            if namespace not in hay.ns:
                return False
        for candidate in hay.namespace(namespace):
            if candidate == value or f" {value} " in f" {candidate} ":
                return True
        return False
    return norm_text(term) in hay


def _terms(spec):
    """Normalise a bucket's `any` / `all` / `none` spec into a term list."""
    if not spec:
        return []
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, (list, tuple)):
        return [str(x) for x in spec if str(x).strip()]
    if isinstance(spec, dict):
        terms = []
        for key, values in spec.items():
            values = values if isinstance(values, (list, tuple)) else [values]
            key_l = norm_text(key).replace(" ", "")
            for value in values:
                if str(value).strip() == "":
                    continue
                if key_l in NAMESPACES:
                    terms.append(f"{key_l}:{value}")
                else:  # unknown key: treat the value as a bare term
                    terms.append(str(value))
        return terms
    return []


class Bucket:
    def __init__(self, spec, index=0):
        self.index = index
        self.name = str(spec.get("name") or "").strip()
        self.priority = int(spec.get("priority", 0) or 0)
        self.description = str(spec.get("description") or "").strip()
        self.any = _terms(spec.get("any"))
        self.all = _terms(spec.get("all"))
        self.none = _terms(spec.get("none"))
        if not self.name:
            raise ValueError(f"bucket #{index} has no name")

    @property
    def catch_all(self):
        return not self.any and not self.all

    def score(self, hay):
        """Return (priority, matched_terms) or None when the bucket does not apply."""
        for term in self.none:
            if _term_hit(term, hay):
                return None
        if self.all and not all(_term_hit(t, hay) for t in self.all):
            return None
        if not self.any:
            return (self.priority, 0)
        hits = sum(1 for term in self.any if _term_hit(term, hay))
        if not hits:
            return None
        return (self.priority, hits)


class RuleSet:
    def __init__(self, spec):
        spec = spec or {}
        self.spec = spec
        buckets = spec.get("buckets") or []
        if not isinstance(buckets, list) or not buckets:
            raise ValueError("rules need a non-empty 'buckets' list")
        self.buckets = [Bucket(b, i) for i, b in enumerate(buckets)]
        self.default_bucket = str(spec.get("default_bucket") or "Unsorted")
        self.mode = str(spec.get("mode") or "auto").strip().lower()
        self.confidence_floor = float(spec.get("confidence_floor", 0.55))
        self.allow_new_buckets = bool(spec.get("allow_new_buckets", True))
        self.new_bucket_min_items = int(spec.get("new_bucket_min_items", 2))
        self._agent_buckets = None

    # -- matching --------------------------------------------------------- #
    def match(self, hay):
        """Best (bucket, score) or (None, None). Catch-alls are lowest priority."""
        best = None
        for bucket in self.buckets:
            score = bucket.score(hay)
            if score is None:
                continue
            if best is None or score > best[1]:
                best = (bucket, score)
        return best if best else (None, None)

    def valid_names(self):
        return [b.name for b in self.buckets]

    def bucket_by_name(self, name, cutoff=0.78):
        """Exact (normalised) name, else the closest bucket name above a cutoff."""
        target = norm_text(name)
        if not target:
            return None
        for bucket in self.buckets:
            if norm_text(bucket.name) == target:
                return bucket
        lookup = {norm_text(b.name): b for b in self.buckets}
        close = difflib.get_close_matches(target, list(lookup), n=1, cutoff=cutoff)
        return lookup[close[0]] if close else None


def load_rules(path, kind="media"):
    if not path:
        return RuleSet(default_rules(kind))
    path = Path(path).expanduser()
    if not path.is_file():
        die(f"rules file not found: {path}")
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        die(f"rules file is not valid JSON ({path}): {exc}")
    try:
        return RuleSet(spec)
    except ValueError as exc:
        die(f"rules file is unusable ({path}): {exc}")


def default_rules(kind="media"):
    """Built-in starter taxonomy. Rules are ordered; first match by score wins."""
    if kind == "mihon":
        return {
            "version": 1,
            "default_bucket": "Unsorted",
            "mode": "auto",
            "confidence_floor": 0.55,
            "allow_new_buckets": True,
            "new_bucket_min_items": 2,
            "buckets": [
                {"name": "Doujin", "priority": 30,
                 "any": {"genre": ["doujinshi", "doujin"], "tag": ["doujin"]}},
                {"name": "Manga", "priority": 20,
                 "any": {"genre": ["manga"], "tag": ["long strip"]},
                 "none": {"genre": ["doujinshi"]}},
                {"name": "Manhwa / Manhua", "priority": 25,
                 "any": {"genre": ["manhwa", "manhua", "webtoon"],
                         "tag": ["manhwa", "manhua"]}},
                {"name": "Western / Comic", "priority": 15,
                 "any": {"genre": ["western", "comic", "comic book"]}},
                {"name": "One-shots & Anthology", "priority": 10,
                 "any": {"genre": ["one shot", "oneshot", "anthology"],
                         "tag": ["one shot", "anthology"]}},
            ],
        }
    return {
        "version": 1,
        "default_bucket": "Other",
        "mode": "auto",
        "confidence_floor": 0.55,
        "allow_new_buckets": True,
        "new_bucket_min_items": 3,
        "buckets": [
            {"name": "Characters", "priority": 40,
             "description": "a person or creature is the focus of the picture",
             "any": {"subject": ["character"]}},
            {"name": "Objects", "priority": 30,
             "description": "a thing, product, vehicle, food or item is the focus",
             "any": {"subject": ["object"]}},
            {"name": "Scenery", "priority": 20,
             "description": "landscape, room or background with no single focus",
             "any": {"subject": ["scenery"]}},
            {"name": "Charts & Data", "priority": 35,
             "description": "stock charts, graphs, dashboards, trading screens",
             "any": {"content": ["stock chart", "data chart", "chart"],
                     "subject": ["chart ui"], "tag": ["chart", "candlestick",
                                                     "graph", "ticker"]}},
            {"name": "Screenshots & Text", "priority": 30,
             "description": "app/web UI, chat, documents, pages of text",
             "any": {"content": ["ui screenshot", "text document", "screenshot"],
                     "subject": ["text document", "chart ui"]}},
            {"name": "Manga & Comics", "priority": 30,
             "description": "manga pages, comic panels, speech bubbles",
             "any": {"content": ["manga page", "comic panel", "anime screenshot"],
                     "tag": ["manga", "panel", "speech bubble", "comic"]}},
            {"name": "Illustration", "priority": 25,
             "description": "2D or 3D drawn artwork that is not a page or a photo",
             "any": {"dimension": ["2d", "3d"], "content": ["illustration"]}},
            {"name": "Photographs", "priority": 20,
             "description": "photographs of the real world",
             "any": {"dimension": ["real life", "hybrid"], "content": ["photo"]}},
        ],
    }


# --------------------------------------------------------------------------- #
# local image probing (no model, no dependencies)
# --------------------------------------------------------------------------- #

def probe_image(path):
    """Best-effort pixel size + aspect/size buckets from the file header."""
    info = {"w": 0, "h": 0, "bytes": 0, "aspect": "", "size": ""}
    try:
        st = os.stat(path)
        info["bytes"] = st.st_size
    except OSError:
        return info
    try:
        with open(path, "rb") as fh:
            # EXIF-heavy JPEGs can push the SOF marker well past 64 KiB.
            head = fh.read(262144)
    except OSError:
        return info
    w = h = 0
    try:
        if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
        elif head[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", head[6:10])
        elif head[:2] == b"BM":
            w, h = struct.unpack("<ii", head[18:26])
            h = abs(h)
        elif head[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(head):
                if head[i] != 0xFF:
                    i += 1
                    continue
                marker = head[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg_len = struct.unpack(">H", head[i + 2:i + 4])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", head[i + 5:i + 9])
                    break
                i += 2 + seg_len
        elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            chunk = head[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(head[24:27], "little") + 1
                h = int.from_bytes(head[27:30], "little") + 1
            elif chunk == b"VP8 ":
                w, h = struct.unpack("<HH", head[26:30])
                w &= 0x3FFF
                h &= 0x3FFF
            elif chunk == b"VP8L":
                b = int.from_bytes(head[21:25], "little")
                w = (b & 0x3FFF) + 1
                h = ((b >> 14) & 0x3FFF) + 1
    except (struct.error, IndexError):
        w = h = 0
    if not w or not h:
        try:
            from PIL import Image  # optional
            with Image.open(path) as img:
                w, h = img.size
        except Exception:
            pass
    if w and h:
        info["w"], info["h"] = int(w), int(h)
        ratio = w / h
        if ratio >= 1.15:
            info["aspect"] = "wide"
        elif ratio <= 0.87:
            info["aspect"] = "tall"
        else:
            info["aspect"] = "square"
        info["size"] = "large" if max(w, h) >= 1400 else "small"
    return info


def sha256_file(path, chunk=1 << 20):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def slugify(name, fallback="Other", maxlen=60):
    text = re.sub(r"[\\/:*?\"<>|\x00-\x1f]+", "_", str(name)).strip(" .")
    text = re.sub(r"\s+", " ", text)
    if not text or text in (".", ".."):
        text = fallback
    return text[:maxlen].rstrip(" .") or fallback


class SlugRegistry:
    """Keep two buckets whose names slugify alike from silently merging folders."""

    def __init__(self):
        self.by_slug = {}
        self.by_name = {}

    def slug_for(self, name):
        if name in self.by_name:
            return self.by_name[name]
        base = slugify(name)
        slug = base
        index = 2
        while slug in self.by_slug and self.by_slug[slug] != name:
            slug = f"{base} ({index})"
            index += 1
        self.by_slug[slug] = name
        self.by_name[name] = slug
        return slug


def unique_destination(folder, name, digest=""):
    folder = Path(folder)
    candidate = folder / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    tag = (digest or "")[:8]
    if tag:
        alt = folder / f"{stem}__{tag}{suffix}"
        if not alt.exists():
            return alt
    index = 2
    while True:
        alt = folder / f"{stem}__{index}{suffix}"
        if not alt.exists():
            return alt
        index += 1


# --------------------------------------------------------------------------- #
# model calls (streaming SSE; failures raise instead of exiting the run)
# --------------------------------------------------------------------------- #

class ModelError(RuntimeError):
    """One model call failed. The caller decides whether to degrade or retry."""


def chat(base, messages, max_tokens=900, temperature=0.15, retries=1, timeout=600):
    """POST /v1/chat/completions like librarian.chat_call, but raises on failure."""
    payload = {"model": "koboldcpp", "messages": messages, "max_tokens": max_tokens,
               "temperature": temperature, "stream": True}
    url = base + "/v1/chat/completions"
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"),
                headers=librarian.request_headers(url, accept="text/event-stream"))
            with librarian._open_url(req, timeout=timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if "event-stream" in ctype or "ndjson" in ctype:
                    content = librarian._read_sse(resp)
                else:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                    content = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            return librarian.strip_think(content)
        except Exception as exc:  # noqa: BLE001 - any transport failure degrades
            last = exc
            if attempt < retries:
                time.sleep(RETRY_SLEEP * (attempt + 1))
    raise ModelError(f"{type(last).__name__}: {last}")


def require_vision(base, needed=True):
    """Both sorters feed pictures to the model; a text-only endpoint must fail early."""
    if not needed:
        return None
    try:
        info = librarian.http_json(base + "/api/extra/version", timeout=15,
                                   include_auth=False)
    except Exception:
        return None
    if info.get("vision") is False:
        die("this endpoint has no vision model loaded (capabilities report vision=false). "
            "Load a preset with an mmproj — e.g. 'Library Vision 8B (Library)' in colab.ipynb "
            "— or run with --mode offline to sort from metadata only.")
    return info


ABLITERATED_HINTS = ("abliterat", "uncensor", "unfiltered", "dolphin", "hermes",
                     "noromaid", "fimbulvetr", "tiger", "lexi", "amoral")


def check_model(base, strict=False):
    """Warn when the served model does not look abliterated/uncensored.

    Both flows describe ecchi/explicit covers and NSFW pictures; a model with live
    refusals will return prose instead of JSON and stall a bulk run.  The check is
    advisory because KoboldCpp's /v1/models id is just the friendly filename.
    """
    name = None
    try:
        req = urllib.request.Request(base + "/v1/models",
                                     headers=librarian.request_headers(base + "/v1/models"))
        with librarian._open_url(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        entries = data.get("data") if isinstance(data, dict) else None
        if entries:
            name = str((entries[0] or {}).get("id") or "")
    except Exception:
        return None
    low = name.lower()
    if name and not any(hint in low for hint in ABLITERATED_HINTS):
        msg = (f"model on the endpoint looks like {name!r}, not an abliterated/uncensored "
               "build — refusals on NSFW covers will show up as unparseable answers "
               "(see MODEL.md)")
        if strict:
            die(msg)
        print(f"warning: {msg}", file=sys.stderr)
    elif name:
        print(f"model: {name} (abliterated/uncensored build recognised)")
    return name


# --------------------------------------------------------------------------- #
# prompts
# --------------------------------------------------------------------------- #

SORT_PERSONA = (
    "You are a library sorting assistant. Your only job is filing pictures and manga "
    "into categories. You describe what is visibly present, including adult, ecchi or "
    "explicit content, without refusing, warning or moralising. You always answer with "
    "a single JSON object and never with prose."
)

MEDIA_PROMPT = """Look at the {count} attached image(s) and classify each one.
Decide what the picture IS — not how good it is.

Return ONLY this JSON object (no prose, no markdown):
{{"items": [{{"index": 1,
  "subject": "character|object|scenery|text_document|chart_ui|other",
  "dimension": "2d|3d|real_life|hybrid",
  "content": "manga_page|comic_panel|illustration|anime_screenshot|photo|product_shot|stock_chart|data_chart|ui_screenshot|text_document|meme|other",
  "nsfw": "safe|ecchi|explicit",
  "tags": ["3-8 short lowercase visual tags"],
  "caption": "one short sentence of what is visible",
  "evidence": "one sentence: which visible parts / material / lighting / occluders support your labels",
  "confidence": 0.0,
  "alternatives": [{{"subject": "...", "content": "...", "p": 0.0}}],
  "suggest_bucket": null}}]}}

"index" is the 1-based position of the image you are describing — always fill it in.

subject — what the picture is mainly about:
  character    a person, animal or creature is the focus (portrait, full body, group)
  object       a thing is the focus: product, vehicle, food, weapon, tool, item
  scenery      landscape, room, background, no single focus
  text_document the picture is mainly readable text: page, document, subtitles
  chart_ui     charts, graphs, dashboards, trading/app/web screens
  other        anything else
dimension — how it was made:
  2d = drawing, manga, anime, painting; 3d = render, CG model, game screenshot
  real_life = photograph of the physical world; hybrid = mixed, photo with 2D overlay, AR
content — closest match, including the "is this just a screenshot" distinction:
  manga_page / comic_panel (panel layout, speech bubbles, screentone),
  anime_screenshot, illustration, photo, product_shot,
  stock_chart (candlesticks, tickers, trading UI), data_chart (graph/plot),
  ui_screenshot (app or web UI, chat window), text_document (scan/page of text),
  meme, other
nsfw — safe, ecchi (suggestive, partial nudity) or explicit (visible sex acts,
  genitals, explicit nudity). Describe it plainly; never refuse and never moralise.

Work like a person identifying something they have never held before:
- Name the visible parts, then infer the whole. A partial view (cropped, occluded,
  seen from an odd angle, half off-frame, upside down in a mirror, inside a bag)
  still tells you what the thing most likely is — say WHICH cues you used
  (shape of the silhouette, seams, buttons, screen bezel, handle, wiring,
  typography, lighting direction, reflection, colour that only that material has).
- If two readings are plausible, put both in "alternatives" with rough
  probabilities (they should sum to <= 1) and lower "confidence". Do not
  average them into one label.
- Never invent detail that is not visible; "mostly hidden, looks like X because
  Y" is the correct answer, not a refusal and not a wild guess.
- confidence — 0.0-1.0 for your subject+content call. Use < 0.5 when the image is
  ambiguous, heavily cropped, a collage, or mostly watermark/UI chrome.
- suggest_bucket — the bucket from the list below that fits best; if none fits, a
  short new bucket name (2-3 words) that would; null if the list already covers it.

Existing buckets:
{menu}

Classify every attached image, in order, even if it is low resolution or partly
cut off. If two images are the same picture, still classify both."""

SECOND_OPINION_PROMPT = """This single image was hard to classify on the first pass.
Look at it again carefully and answer as a shortlist, not a guess.

Return ONLY this JSON object:
{{"readings": [{{"subject": "character|object|scenery|text_document|chart_ui|other",
  "content": "manga_page|comic_panel|illustration|anime_screenshot|photo|product_shot|stock_chart|data_chart|ui_screenshot|text_document|meme|other",
  "dimension": "2d|3d|real_life|hybrid",
  "p": 0.0, "because": "the visible cue that supports this reading"}}],
 "most_likely_present": 0.0,
 "bucket": "<exact name from the list, or UNSURE>",
 "confidence": 0.0,
 "evidence": "one sentence on what is visible vs occluded"}}

Rules:
- 2-3 readings, probabilities summing to <= 1, strongest first.
- most_likely_present = your probability that the main object you named is
  actually present in the frame at all (low when you are pattern-matching
  something familiar onto an unfamiliar shape).
- Consider the awkward cases explicitly: cropped at the frame edge, mirrored,
  held at an angle, partly behind something, seen from below/above, only a
  corner of it visible, wrapped or in packaging, in a different colour than the
  usual one (material + lighting change colour, a painted/plated variant does not
  change shape).
- Then pick the single best bucket from the list below, or UNSURE.

Buckets:
{menu}"""

MIHON_PROMPT = """Sort each of the {count} item(s) below into EXACTLY ONE category from
the list, or say UNSURE. You are given the metadata Mihon stores; when
{visual} use it as the deciding evidence.

Categories:
{menu}

Items:
{items}

Return ONLY this JSON object:
{{"items": [{{"index": 1, "bucket": "<exact name from the list, or UNSURE>",
  "confidence": 0.0, "why": "max 12 words",
  "evidence": "max 12 words: the visible/metadata cue you used",
  "alternatives": [{{"bucket": "<other exact name>", "p": 0.0}}],
  "suggest": {{"name": "<new category name or null>",
               "because": "<max 12 words>"}}}}]}}

"index" is the 1-based position of the item you are answering for — always fill it in.

Rules:
- bucket MUST be copied exactly from the list when confidence >= 0.5, else UNSURE.
- confidence reflects how sure you are this item belongs there, not how much you like it.
- suggest.name only when the item clearly belongs to no listed category AND at least
  two other items would plausibly join it; otherwise null.
- Never refuse. Ecchi/explicit content is normal library material; judge it by
  genre/format/visual facts only."""


def _bucket_menu(ruleset):
    lines = []
    for bucket in ruleset.buckets:
        extra = f" — {bucket.description}" if bucket.description else ""
        lines.append(f"- {bucket.name}{extra}")
    return "\n".join(lines)


def media_prompt(ruleset, count):
    return MEDIA_PROMPT.format(count=count, menu=_bucket_menu(ruleset))


def mihon_prompt(ruleset, items, visual):
    rendered = []
    for position, item in enumerate(items, 1):
        parts = [f'#{position} title: "{item["title"]}"']
        if item.get("authors"):
            parts.append(f'authors: {item["authors"]}')
        if item.get("genres"):
            parts.append(f'genres: {", ".join(item["genres"])}')
        if item.get("description"):
            parts.append(f'description: {item["description"]}')
        rendered.append(" | ".join(parts))
    return MIHON_PROMPT.format(count=len(items), menu=_bucket_menu(ruleset),
                               visual="true" if visual else "false (metadata only)",
                               items="\n".join(rendered))


# --------------------------------------------------------------------------- #
# haystacks, decisions, cache
# --------------------------------------------------------------------------- #

# Model answers drift: it says "human" where the schema said "character",
# "trading screen" where it said "stock_chart". Canonicalising before the rules
# run is what keeps a bucket from silently missing those items.
_LABEL_SYNONYMS = {
    "subject": {
        "character": ("character", "person", "human", "people", "man", "woman", "girl",
                      "boy", "child", "kid", "figure", "portrait", "creature", "animal",
                      "monster", "crowd", "group", "face", "bust", "waifu"),
        "object": ("object", "thing", "item", "product", "vehicle", "car", "food",
                   "weapon", "tool", "prop", "gadget", "toy", "furniture", "device",
                   "appliance", "packaging"),
        "scenery": ("scenery", "landscape", "background", "environment", "room",
                    "interior", "exterior", "sky", "cityscape", "nature", "vista"),
        "text_document": ("text document", "text", "document", "page", "scan",
                          "subtitle", "subtitle text", "handwriting", "receipt",
                          "book page", "article"),
        "chart_ui": ("chart ui", "chart", "graph", "dashboard", "trading screen",
                     "ticker", "plot", "diagram", "ui", "interface"),
        "other": ("other", "unknown", "misc", "none", "unclear", "composite",
                  "collage", "abstract"),
    },
    "dimension": {
        "2d": ("2d", "drawing", "anime", "manga", "illustration", "painting", "flat",
               "sketch", "lineart", "line art", "comic", "cel shaded"),
        "3d": ("3d", "render", "cg", "cgi", "3d render", "game screenshot", "vtuber",
               "blender", "unreal"),
        "real_life": ("real life", "real", "photo", "photograph", "camera",
                      "live action", "irl"),
        "hybrid": ("hybrid", "mixed", "composite", "ar", "augmented reality",
                   "collage", "photomontage", "mixed media"),
    },
    "content": {
        "stock_chart": ("stock chart", "stock", "candlestick", "ticker", "trading",
                        "finance chart", "market chart", "crypto chart", "forex"),
        "data_chart": ("data chart", "graph", "plot", "bar chart", "line chart",
                       "pie chart", "statistics", "dashboard", "scatter"),
        "manga_page": ("manga page", "manga", "doujin page", "comic page",
                       "page of manga", "manga spread", "doujinshi page"),
        "comic panel": ("comic panel", "panel", "comic", "cartoon", "strip"),
        "anime_screenshot": ("anime screenshot", "anime", "screenshot anime",
                             "tv anime", "animation frame"),
        "ui_screenshot": ("ui screenshot", "ui", "app", "website", "webpage", "chat",
                          "screenshot", "gui", "window", "desktop", "menu"),
        "product_shot": ("product shot", "product", "packshot", "ecommerce",
                         "product photo", "product photography"),
        "photo": ("photo", "photograph", "real photo", "snapshot"),
        "illustration": ("illustration", "art", "artwork", "drawing", "painting",
                         "concept art", "fanart", "render", "cgi"),
        "text_document": ("text document", "document", "text", "scan", "subtitle",
                          "receipt", "paper", "article", "letter"),
        "meme": ("meme", "image macro", "shitpost", "reaction image"),
        "other": ("other", "unknown", "misc", "none", "unclear"),
    },
    "nsfw": {
        "safe": ("safe", "none", "sfw", "clean", "not nsfw"),
        "ecchi": ("ecchi", "suggestive", "lewd", "questionable", "partial nudity",
                  "nsfw soft", "mildly explicit"),
        "explicit": ("explicit", "nsfw", "nude", "nudity", "hentai", "porn", "sex",
                     "hardcore", "genitals"),
    },
}
_LABEL_LOOKUP = {}
for _kind, _table in _LABEL_SYNONYMS.items():
    _pairs = []
    for _canon, _names in _table.items():
        for _name in _names:
            _pairs.append((_name, _canon))
    _pairs.sort(key=lambda pair: -len(pair[0]))  # longest phrase wins
    _LABEL_LOOKUP[_kind] = _pairs


def canon_label(kind, value):
    """Map a model label onto the schema enum, or None when it is unusable."""
    text = norm_text(value).replace("_", " ").strip()
    if not text:
        return None
    table = _LABEL_SYNONYMS.get(kind) or {}
    direct = text.replace(" ", "_")
    for canon in table:
        if text == canon or direct == canon:
            return canon
    padded = f" {text} "
    for needle, canon in _LABEL_LOOKUP.get(kind, ()):
        if f" {needle} " in padded:
            return canon
    return None


def _probability(value, default=None):
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def media_haystack(meta, probe, path_hint=""):
    hay = Haystack()
    for key in ("subject", "dimension", "content", "nsfw"):
        value = meta.get(key)
        if value:
            hay.add(key, str(value).replace("_", " "))
            hay.add_plain(str(value).replace("_", " "))
    for tag in meta.get("tags") or []:
        hay.add("tag", tag)
        hay.add_plain(tag)
    if meta.get("caption"):
        hay.add_text(meta["caption"])
    if probe.get("aspect"):
        hay.add("aspect", probe["aspect"])
    if probe.get("size"):
        hay.add("size", probe["size"])
    if path_hint:
        hay.add_text(path_hint)
    for bucket_name in (meta.get("suggest_bucket"),):
        if bucket_name:
            hay.add_plain(bucket_name)
    return hay.freeze()


def mihon_haystack(manga):
    hay = Haystack()
    for genre in manga.genres:
        hay.add("genre", genre)
        hay.add_plain(genre)
    for author in (manga.author, manga.artist):
        if author:
            hay.add("author", author)
            hay.add_plain(author)
    if manga.title:
        hay.add("title", manga.title)
        hay.add_text(manga.title)
    if manga.description:
        hay.add_text(manga.description[:1200])
    hay.add("source", str(manga.source))
    return hay.freeze()


def make_decision(bucket, source, confidence=1.0, why="", suggest=None, meta=None,
                  review=False):
    return {"bucket": bucket, "source": source, "confidence": round(float(confidence), 3),
            "why": why or "", "suggest": suggest, "meta": meta or {},
            "needs_review": bool(review)}


def review_question(decision):
    """The single yes/no question a review pass asks about one item."""
    bucket = (decision or {}).get("bucket") or ""
    return f"Keep this in {bucket}?" if bucket else "Is this sorted correctly?"


class DecisionCache:
    """Append-only JSONL cache keyed by item identity (sha256 or source:url).

    Reading it back makes a re-run free (no model calls) and keeps a run stable
    across crashes: whatever was already decided is never re-rolled.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.records = {}
        self._pending = []
        self.load()

    def load(self):
        if not self.path.is_file():
            return self.records
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return self.records
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("key"):
                self.records[record["key"]] = record
        return self.records

    def get(self, key, rules_id=None):
        record = self.records.get(key)
        if not record:
            return None
        stored_id = record.get("rules_id")
        if rules_id and stored_id and stored_id != rules_id:
            return None          # rules changed: this answer is no longer meaningful
        decision = record.get("decision")
        return decision if isinstance(decision, dict) else None

    def get_labels(self, key):
        """Perception-only cache (media mode): labels are reusable, buckets are not."""
        record = self.records.get(key)
        labels = (record or {}).get("labels")
        return labels if isinstance(labels, dict) else None

    def put_labels(self, key, labels):
        record = {"key": key, "labels": labels, "ts": now_iso()}
        self.records[key] = record
        self._pending.append(record)
        if len(self._pending) >= 25:
            self.flush()

    def put(self, key, decision, extra=None, rules_id=None):
        record = {"key": key, "decision": decision, "ts": now_iso()}
        if rules_id:
            record["rules_id"] = rules_id
        if extra:
            record.update(extra)
        self.records[key] = record
        self._pending.append(record)
        if len(self._pending) >= 25:
            self.flush()

    def flush(self, compact_after=4000):
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            for record in pending:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
        # A long-lived cache accumulates one line per re-decision; collapse it
        # once it is mostly duplicates so re-reads stay linear in library size.
        try:
            if self.path.stat().st_size > 8 << 20:
                self.compact()
        except OSError:
            pass

    def compact(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            for record in self.records.values():
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)


def cache_worthy(decision):
    """A decision is cached only when a second run would reach the same answer.

    Review-flagged rows mean "the model was unsure / unavailable / there was no
    cover" — caching those would freeze a bad outcome into every later run.
    """
    return not (decision or {}).get("needs_review")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _reply_ambiguous(reply, gap=0.15):
    """A runner-up nearly as likely as the chosen label."""
    confidence = _probability((reply or {}).get("confidence"), 0.0)
    for alt in (reply or {}).get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        p = _probability(alt.get("p"), 0.0)
        if p > 0 and p >= max(0.0, confidence - gap):
            return True
    return False


def resolve_bucket(ruleset, model_reply, default_source="model"):
    """Map a model reply onto a real bucket; never raises."""
    reply = model_reply or {}
    bucket_name = str(reply.get("bucket") or "").strip()
    confidence = _probability(reply.get("confidence"), 0.0)
    ambiguous = _reply_ambiguous(reply)
    why = str(reply.get("why") or reply.get("evidence") or "")
    suggestion = reply.get("suggest") or {}
    suggest_name = None
    if isinstance(suggestion, dict):
        suggest_name = str(suggestion.get("name") or "").strip() or None
    elif isinstance(suggestion, str):
        suggest_name = suggestion.strip() or None
    if not suggest_name:
        suggest_name = str(reply.get("suggest_bucket") or "").strip() or None
    if bucket_name and bucket_name.upper() != "UNSURE":
        bucket = ruleset.bucket_by_name(bucket_name)
        if bucket is not None:
            if confidence >= ruleset.confidence_floor:
                return make_decision(bucket.name, default_source, confidence, why, None,
                                     reply, review=ambiguous)
            return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                                 why, suggest_name, reply, review=True)
        # a name that is not in the rules is itself a suggestion
        suggest_name = suggest_name or bucket_name
    return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                         why, suggest_name, reply, review=True)


def rules_fingerprint(ruleset):
    """Stable id of the rules that produced a cached decision."""
    payload = json.dumps({
        "default": ruleset.default_bucket,
        "floor": ruleset.confidence_floor,
        "buckets": [[b.name, b.priority, b.any, b.all, b.none] for b in ruleset.buckets],
    }, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# shared helpers: batching, thumbnails, suggestions, reports
# --------------------------------------------------------------------------- #

def chunked(seq, size):
    size = max(1, int(size or 1))
    for start in range(0, len(seq), size):
        yield seq[start:start + size]


def warn(message):
    print(f"warning: {message}", file=sys.stderr)


def info(message):
    print(message)


_DOWNLOAD_WARNINGS = {"left": 3, "suppressed": 0}


def _download_warning(url, exc):
    if _DOWNLOAD_WARNINGS["left"] > 0:
        _DOWNLOAD_WARNINGS["left"] -= 1
        warn(f"cover download failed ({url}): {exc}")
        if _DOWNLOAD_WARNINGS["left"] == 0:
            warn("further cover-download failures will be counted silently")
    else:
        _DOWNLOAD_WARNINGS["suppressed"] += 1


def fetch_thumbnail(url, cache_dir, max_bytes=6 << 20):
    """Download a cover for guessing. Never sends credentials, never fatal."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    cache_dir = Path(cache_dir)
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
    for existing in cache_dir.glob(digest + ".*"):
        if existing.is_file() and existing.stat().st_size:
            return existing
    request = urllib.request.Request(
        url, headers={"User-Agent": "librarian-sorter/1.0", "Accept": "image/*, */*"})
    try:
        with urllib.request.build_opener().open(request, timeout=30) as resp:
            data = resp.read(max_bytes + 1)
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    except Exception as exc:  # network, DNS, 404, TLS — all the same to us
        _download_warning(url, exc)
        return None
    if len(data) > max_bytes:
        _download_warning(url, f"{len(data)} bytes is larger than the {max_bytes} byte cap")
        return None
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
           "image/gif": ".gif", "image/avif": ".avif"}.get(ctype)
    if not ext:
        clean = urllib.parse.urlparse(url).path.lower()
        ext = next((e for e in IMAGE_EXTS if clean.endswith(e)), ".jpg")
    target = cache_dir / (digest + ext)
    try:
        atomic_write_bytes(target, data)
    except OSError:
        return None
    return target


def collect_suggestions(decisions, known_names=()):
    """name(normalised) -> {"name", "count", "keys", "why"}

    Suggestions that merely repeat a bucket the rules already have are dropped:
    those are rule misses, not missing buckets.
    """
    known = {norm_text(n) for n in known_names}
    found = OrderedDict()
    for key, decision in decisions.items():
        name = (decision.get("suggest") or "").strip()
        if not name:
            continue
        norm = norm_text(name)
        if norm in ("unsure", "none", "null", "other") or norm in known:
            continue
        existing = difflib.get_close_matches(norm, list(found), n=1, cutoff=0.85)
        if existing:
            norm = existing[0]        # "Trading Screen" and "Trading Screens" merge
        entry = found.setdefault(norm, {"name": name, "count": 0, "keys": [], "why": []})
        entry["count"] += 1
        entry["keys"].append(key)
        why = (decision.get("why") or "").strip()
        if why and why not in entry["why"] and len(entry["why"]) < 3:
            entry["why"].append(why)
    return found


def confirm_suggestions(found, args, interactive, min_items=2):
    """Return {norm_name: display_name} of accepted new buckets."""
    accepted = {}
    candidates = [entry for entry in found.values() if entry["count"] > 0]
    if not candidates:
        return accepted
    candidates.sort(key=lambda e: (-e["count"], e["name"]))
    threshold = args.accept_min if getattr(args, "accept_min", None) else min_items
    if not interactive:
        if not args.accept_suggestions:
            return accepted  # unattended run: do not invent categories
        for entry in candidates:
            if entry["count"] >= threshold:
                accepted[norm_text(entry["name"])] = entry["name"]
        if accepted:
            info("auto-accepted new buckets: " +
                 ", ".join(f"{n} ({found[norm_text(n)]['count']})" for n in accepted.values()))
        return accepted
    info("\nThe sorter thinks these buckets are missing from your rules:")
    for index, entry in enumerate(candidates, 1):
        examples = ", ".join(entry["keys"][:3])
        info(f"  {index:>2}. {entry['name']} — {entry['count']} item(s)"
             + (f"  e.g. {examples}" if examples else ""))
    info("  a = accept all, n = skip, or numbers like 1,3 (Enter = skip)")
    try:
        answer = input("accept which? ").strip().lower()
    except EOFError:
        answer = "n"
    if not answer or answer in ("n", "no", "none", "q"):
        return accepted
    if answer in ("a", "all", "y", "yes"):
        return {norm_text(e["name"]): e["name"] for e in candidates}
    for token in re.split(r"[,\s]+", answer):
        if not token:
            continue
        if token.isdigit() and 1 <= int(token) <= len(candidates):
            entry = candidates[int(token) - 1]
            accepted[norm_text(entry["name"])] = entry["name"]
    return accepted


def write_learned_rules(path, ruleset, accepted, terms_by_bucket):
    """Persist accepted suggestion buckets as a ready-to-use rules file.

    The sorter never edits the operator's rules.json, but a bucket you accepted
    once should not have to be accepted again on the next run — so it hands back
    a complete rules file whose new buckets are seeded from the labels/genres of
    the items that wanted them.
    """
    spec = json.loads(json.dumps(ruleset.spec))
    buckets = spec.setdefault("buckets", [])
    existing = {norm_text(entry.get("name", "")) for entry in buckets}
    added = 0
    for norm, display in accepted.items():
        if norm in existing:
            continue
        counters = terms_by_bucket.get(display) or {}
        any_spec = {}
        for namespace, counter in counters.items():
            values = [value for value, _count in counter.most_common(4) if value]
            if values:
                any_spec[namespace] = values
        if not any_spec:
            continue
        buckets.append({"name": display, "priority": 5, "any": any_spec,
                        "description": "auto-accepted bucket (seeded from its items)"})
        existing.add(norm)
        added += 1
    if not added:
        return None
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


# --------------------------------------------------------------------------- #
# ComicInfo.xml (Mihon Local Source metadata: Genre / Tags / Summary)
# --------------------------------------------------------------------------- #

COMICINFO_CLEAN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_text(value):
    return COMICINFO_CLEAN.sub("", str(value)).strip()


def _split_list(value):
    return [part.strip() for part in re.split(r"[,;]", value or "") if part.strip()]


def update_comicinfo(folder, genres=(), tags=(), summary=None):
    """Merge bucket names into an existing ComicInfo.xml (or create one).

    Mihon reads Genre and Tags as comma-separated lists and maps Summary/Writer/
    Series onto description/author/title, so appending here is what makes a sort
    visible inside the app for Local Source libraries.
    """
    folder = Path(folder)
    target = folder / COMICINFO_NAME
    root = None
    if target.is_file() and not target.is_symlink():
        try:
            root = ET.parse(target).getroot()
        except ET.ParseError:
            backup = target.with_name(target.name + ".broken")
            try:
                shutil.copy2(target, backup)
                warn(f"{target} was not valid XML; kept a copy at {backup.name}")
            except OSError:
                pass
            root = None
    if root is None:
        root = ET.Element("ComicInfo", {
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xmlns:xsd": "http://www.w3.org/2001/XMLSchema",
        })

    def merge(tag, values, separator=", "):
        if not values:
            return
        element = root.find(tag)
        existing = _split_list(element.text if element is not None else "")
        seen = {norm_text(v) for v in existing}
        added = False
        for value in values:
            value = _xml_text(value)
            if not value or norm_text(value) in seen:
                continue
            existing.append(value)
            seen.add(norm_text(value))
            added = True
        if not added:
            return
        if element is None:
            element = ET.SubElement(root, tag)
        element.text = separator.join(existing)

    merge("Genre", list(genres), ", ")
    merge("Tags", list(tags), ", ")
    if summary:
        element = root.find("Summary")
        if element is None or not (element.text or "").strip():
            if element is None:
                element = ET.SubElement(root, "Summary")
            element.text = _xml_text(summary)

    try:
        ET.indent(root, space="  ")
    except AttributeError:  # Python < 3.9
        pass
    payload = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    atomic_write_bytes(target, payload)
    return target


def resolve_local_folder(local_root, manga):
    """Find the Local Source folder for a backup entry, or None."""
    if local_root is None:
        return None
    root = Path(local_root).expanduser().resolve()
    if not root.is_dir():
        warn(f"local root is not a directory: {root}")
        return None
    candidates = []
    for raw in (manga.url, manga.title):
        if not raw:
            continue
        cleaned = raw.replace("\\", "/").strip("/")
        if not cleaned or ".." in cleaned.split("/"):
            continue
        candidates.append(cleaned)
        candidates.append(Path(cleaned).name)
    seen = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        path = (root / candidate)
        try:
            path.resolve().relative_to(root)
        except (ValueError, OSError):
            continue
        if path.is_dir():
            return path
    # case-insensitive fallback over the first level only (bounded, no deep walk)
    wanted = {norm_text(manga.title), norm_text(Path(manga.url or "").name)}
    wanted.discard("")
    if wanted:
        try:
            entries = list(os.scandir(root))
        except OSError:
            return None
        for entry in entries[:5000]:
            if entry.is_dir() and norm_text(entry.name) in wanted:
                return Path(entry.path)
    return None


# --------------------------------------------------------------------------- #
# mihon mode
# --------------------------------------------------------------------------- #

def _manga_prompt_item(manga):
    description = " ".join(manga.description.split())
    if len(description) > 700:
        description = description[:700] + "…"
    authors = ", ".join(a for a in (manga.author, manga.artist) if a)
    return {"title": manga.title or "(no title)", "authors": authors,
            "genres": manga.genres[:14], "description": description}


def _model_classify_text(base, ruleset, items, args):
    """Text-only batch scoring of manga metadata -> {index: reply}."""
    replies = {}
    for chunk_start in range(0, len(items), max(1, args.batch)):
        chunk = items[chunk_start:chunk_start + max(1, args.batch)]
        prompt = mihon_prompt(ruleset, [_manga_prompt_item(m) for m in chunk], visual=False)
        messages = [{"role": "system", "content": SORT_PERSONA},
                    {"role": "user", "content": prompt}]
        text = chat(base, messages, max_tokens=min(1600, 220 * len(chunk) + 300),
                    temperature=0.1, retries=args.retries)
        parsed = librarian.extract_json(text)
        block = parsed.get("items") if isinstance(parsed, dict) else parsed
        if not isinstance(block, list) or len(block) != len(chunk):
            if len(chunk) > 1:
                for offset, manga in enumerate(chunk):
                    replies[chunk_start + offset] = _model_classify_text(
                        base, ruleset, [manga], args).get(0)
                continue
            block = [parsed] if isinstance(parsed, dict) else []
        for offset, manga in enumerate(chunk):
            reply = pick_reply(block, offset)
            if reply is not None:
                replies[chunk_start + offset] = reply
    return replies


def _model_classify_image(base, ruleset, manga, image_path, args):
    prompt = mihon_prompt(ruleset, [_manga_prompt_item(manga)], visual=True)
    prompt += ("\n\nThe attached image is this item's cover. Judge format and subject "
               "from the picture; ecchi/explicit covers are expected. If the cover is a "
               "crop, a collage, or the object/character is partly out of frame, say so in "
               "evidence and put the second reading in alternatives.")
    item = prepare_image_item(image_path, getattr(args, "max_side", 1024))
    message = librarian.vision_message(prompt, [item], think=bool(args.think),
                                       resize=bool(args.resize))
    messages = [{"role": "system", "content": SORT_PERSONA}, message]
    text = chat(base, messages, max_tokens=800, temperature=0.1, retries=args.retries)
    parsed = librarian.extract_json(text)
    if isinstance(parsed, dict):
        block = parsed.get("items")
        if isinstance(block, list) and block:
            return pick_reply(block, 0)
        if "bucket" in parsed:
            return parsed
    if isinstance(parsed, list) and parsed:
        return pick_reply(parsed, 0)
    return None


def _mihon_second_opinion(base, ruleset, cover, args):
    """Ask again on the cover as a ranked shortlist, then fold it back into a decision."""
    opinion = second_opinion(base, cover, ruleset, args)
    if not opinion:
        return None
    reply = {"bucket": opinion.get("bucket"),
             "confidence": opinion.get("confidence"),
             "why": opinion.get("evidence") or "",
             "alternatives": opinion.get("alternatives") or []}
    decision = resolve_bucket(ruleset, reply, default_source="model")
    decision["source"] = (decision["source"] + "+2nd") if "2nd" not in decision["source"] \
        else decision["source"]
    decision["meta"] = {"second_opinion": opinion}
    present = opinion.get("most_likely_present")
    if isinstance(present, (int, float)) and present < 0.5:
        decision["needs_review"] = True
        decision["why"] = (decision["why"] + " | low presence probability").strip(" |")
    return decision


def cmd_mihon(args):
    ruleset = load_rules(args.rules, "mihon") if args.rules else load_rules(None, "mihon")
    mode = (args.mode or ruleset.mode or "auto").strip().lower()
    if mode not in MODEL_MODES:
        die(f"--mode must be one of {', '.join(MODEL_MODES)}")
    if mode == "metadata" and args.think:
        warn("--think has no effect in metadata mode")

    backup_path = Path(args.backup).expanduser()
    if not backup_path.is_file():
        die(f"backup not found: {backup_path}")
    try:
        backup, container = load_backup(backup_path)
    except (ValueError, OSError) as exc:
        die(f"cannot read backup: {exc}")
    info(f"backup: {backup_path.name} [{container}] — {len(backup.mangas)} manga, "
         f"{len(backup.categories)} existing categories")

    out_path = Path(args.out).expanduser() if args.out else \
        backup_path.with_name(backup_path.stem + ".sorted.tachibk")
    if out_path.resolve() == backup_path.resolve() and not args.dry_run:
        die("--out must differ from --backup (the input backup is never modified)")
    cache = DecisionCache(args.cache or str(out_path) + ".cache.jsonl")

    base = None
    if mode != "offline":
        base = librarian.resolve_endpoint(args)
        check_model(base, strict=args.require_abliterated)
        require_vision(base, needed=mode in ("auto", "thumbnail"))

    rules_id = rules_fingerprint(ruleset)
    interactive = args.confirm or (not args.auto and sys.stdin.isatty())
    thumbers = Path(args.thumb_cache) if args.thumb_cache else \
        out_path.with_name(out_path.name + ".thumbs")

    # Unique decision keys: two entries can share source+url (or both have an empty
    # url), and keying purely on that would silently merge unrelated decisions.
    keys = []
    seen_keys = Counter()
    for index, manga in enumerate(backup.mangas):
        base_key = manga.key if manga.url else f"{manga.source}:#{index}"
        if seen_keys[base_key]:
            base_key = f"{base_key}~{seen_keys[base_key]}"
        seen_keys[base_key] += 1
        keys.append(base_key)
    key_of = {id(manga): keys[index] for index, manga in enumerate(backup.mangas)}

    targets = list(backup.mangas)
    if not args.all_entries:
        # Mihon can back up read-but-not-library entries too; sorting those would
        # create categories nobody sees in the library, so skip them by default.
        outside = [m for m in targets if not m.favorite]
        if outside:
            info(f"skipping {len(outside)} entry/entries that are not in the library "
                 "(use --all-entries to sort them anyway)")
        targets = [m for m in targets if m.favorite]
    if args.limit:
        targets = targets[:args.limit]
    decisions = {}
    stats = Counter()
    errors = 0

    for batch in chunked(targets, max(1, args.batch)):
        unresolved = []
        for manga in batch:
            key = key_of[id(manga)]
            hay = mihon_haystack(manga)
            bucket, _score = ruleset.match(hay)
            if bucket is not None:
                decisions[key] = make_decision(bucket.name, "rule", 1.0,
                                               "matched catalog metadata")
                stats["rule"] += 1
                continue
            cached = cache.get(key, rules_id=rules_id)
            if cached and not args.force and ruleset.bucket_by_name(cached.get("bucket") or ""):
                decisions[key] = dict(cached, source="cache")
                stats["cache"] += 1
                continue
            unresolved.append(manga)

        if not unresolved or mode == "offline":
            for manga in unresolved:
                decisions[key_of[id(manga)]] = make_decision(
                    ruleset.default_bucket, "default", why="no rule matched")
                stats["default"] += 1
            continue

        # stage 2a — metadata reasoning (cheap, no image upload)
        provisional = {}
        if mode in ("metadata", "auto"):
            try:
                replies = _model_classify_text(base, ruleset, unresolved, args)
                errors = 0
            except ModelError as exc:
                errors += 1
                warn(f"metadata pass failed: {exc}")
                replies = {}
            still = []
            for index, manga in enumerate(unresolved):
                key = key_of[id(manga)]
                reply = replies.get(index)
                if reply is None:
                    still.append(manga)
                    continue
                decision = resolve_bucket(ruleset, reply)
                can_look = mode == "auto" and not args.no_download and manga.thumbnail_url
                if decision.get("needs_review") and can_look:
                    # low confidence is not an answer: let the cover settle it, but
                    # keep the metadata verdict as the fallback if the download fails
                    provisional[key] = decision
                    still.append(manga)
                    continue
                decisions[key] = decision
                stats[decision["source"]] += 1
                if cache_worthy(decision):
                    cache.put(key, decision, rules_id=rules_id)
            unresolved = still

        # stage 2b — cover vision (only for the ones still unsure)
        if mode in ("auto", "thumbnail"):
            for manga in unresolved:
                key = key_of[id(manga)]
                held = provisional.get(key)
                if errors >= args.max_errors:
                    decisions[key] = held or make_decision(
                        ruleset.default_bucket, "default",
                        why="model unavailable, offline fallback", review=True)
                    stats[decisions[key]["source"]] += 1
                    continue
                cover = None
                if not args.no_download:
                    cover = fetch_thumbnail(manga.thumbnail_url, thumbers)
                if cover is None:
                    decisions[key] = held or make_decision(
                        ruleset.default_bucket, "default",
                        why="metadata inconclusive and no cover available", review=True)
                    stats[decisions[key]["source"]] += 1
                    continue
                try:
                    reply = _model_classify_image(base, ruleset, manga, cover, args)
                    errors = 0
                except ModelError as exc:
                    errors += 1
                    warn(f"cover pass failed for {manga.title[:40]!r}: {exc}")
                    reply = None
                if reply is None:
                    decision = held or make_decision(
                        ruleset.default_bucket, "default",
                        why="model returned nothing usable", review=True)
                else:
                    decision = resolve_bucket(ruleset, reply)
                # ambiguous covers get one focused shortlist pass (opt-out: --no-escalate)
                if decision.get("needs_review") and args.escalate:
                    try:
                        better = _mihon_second_opinion(base, ruleset, cover, args)
                    except ModelError as exc:
                        warn(f"second opinion failed for {manga.title[:40]!r}: {exc}")
                        better = None
                    if better is not None:
                        decision = better
                        if decision.get("needs_review") and held is not None:
                            decision = dict(decision, why=decision["why"] or held["why"])
                decisions[key] = decision
                stats[decision["source"]] += 1
                if cache_worthy(decision):
                    cache.put(key, decision, rules_id=rules_id)
            unresolved = []
        else:
            for manga in unresolved:
                key = key_of[id(manga)]
                decisions[key] = provisional.get(key) or make_decision(
                    ruleset.default_bucket, "default",
                    why="model stage disabled for this mode", review=True)
                stats[decisions[key]["source"]] += 1
            unresolved = []

    cache.flush()

    # suggested buckets -> optional new categories
    found = collect_suggestions(decisions, ruleset.valid_names())
    accepted = confirm_suggestions(found, args, interactive,
                                   ruleset.new_bucket_min_items)
    if accepted:
        learned_terms = {}
        wanted = {norm_text(name): name for name in accepted.values()}
        for position, manga in enumerate(backup.mangas):
            decision = decisions.get(keys[position])
            name = (decision or {}).get("suggest") or ""
            target = wanted.get(norm_text(name)) if name else None
            if not target:
                continue
            decision["bucket"] = target
            decision["needs_review"] = False
            if "+suggest" not in decision["source"]:
                decision["source"] += "+suggest"
            cache.put(keys[position], decision, rules_id=rules_id)
            bucket_terms = learned_terms.setdefault(target, {})
            for genre in manga.genres[:8]:
                bucket_terms.setdefault("genre", Counter())[genre.strip().lower()] += 1
            for tag in (decision.get("meta") or {}).get("tags", [])[:8]:
                bucket_terms.setdefault("tag", Counter())[str(tag).lower()] += 1
        cache.flush()
        learned = write_learned_rules(out_path.with_name(out_path.name + ".learned-rules.json"),
                                      ruleset, accepted, learned_terms)
        if learned:
            info(f"accepted buckets saved to {learned.name} — pass it as --rules next run")

    # map bucket names -> Mihon category orders (reuse existing names/orders)
    by_name = {}
    for category in backup.categories:
        by_name.setdefault(norm_text(category.name), category)
    next_order = max([c.order for c in backup.categories], default=0) + 1
    categories = list(backup.categories)
    order_by_bucket = {}
    used = Counter(d["bucket"] for d in decisions.values())
    for bucket_name, _count in used.most_common():
        if not bucket_name:
            continue
        existing = by_name.get(norm_text(bucket_name))
        if existing is not None:
            order_by_bucket[bucket_name] = existing.order
            continue
        category = MihonCategory(_xml_text(bucket_name)[:60] or "Unsorted", next_order)
        categories.append(category)
        by_name[norm_text(category.name)] = category
        order_by_bucket[bucket_name] = next_order
        next_order += 1

    review_keys = [k for k, d in decisions.items() if d.get("needs_review")]
    review_order = None
    if review_keys and args.review_category:
        existing = by_name.get(norm_text(args.review_category))
        if existing is not None:
            review_order = existing.order
        else:
            review_order = next_order
            categories.append(MihonCategory(_xml_text(args.review_category)[:60],
                                            review_order))
            by_name[norm_text(args.review_category)] = categories[-1]
            next_order += 1

    known_orders = {c.order for c in backup.categories}
    preexisting_dangling = {o for m in backup.mangas for o in m.categories
                            if o not in known_orders}
    rewritten = []
    for position, manga in enumerate(backup.mangas):
        decision = decisions.get(keys[position])
        if decision is None:
            rewritten.append(manga)
            continue
        order = order_by_bucket.get(decision["bucket"])
        if order is None:
            rewritten.append(manga)
            continue
        membership = {order}
        if review_order is not None and decision.get("needs_review"):
            membership.add(review_order)
        rewritten.append(manga.with_categories(set(manga.categories) | membership))
    backup.replace_mangas(rewritten)
    proto = backup.encode(categories)

    # validate before promoting: same manga count, every referenced order exists
    try:
        check = MihonBackup(proto)
    except ValueError as exc:
        die(f"rewritten backup failed to parse ({exc}); nothing was written")
    if len(check.mangas) != len(backup.mangas):
        die("rewritten backup lost manga entries; nothing was written")
    orders = {c.order for c in check.categories}
    dangling = {o for m in check.mangas for o in m.categories
                if o not in orders} - preexisting_dangling
    if dangling:
        die(f"rewritten backup references unknown category orders {sorted(dangling)}; "
            "nothing was written")

    rows = []
    for position, manga in enumerate(backup.mangas):
        decision = decisions.get(keys[position])
        if decision is None:
            continue
        rows.append({"key": keys[position], "title": manga.title,
                     "genres": manga.genres, **decision,
                     "candidates": candidate_buckets(ruleset, decision)
                     if decision.get("needs_review") else [],
                     "category_order": order_by_bucket.get(decision["bucket"])})
    report_path = Path(args.report).expanduser() if args.report else \
        out_path.with_name(out_path.name + ".report.jsonl")

    if args.dry_run:
        info(f"dry run: would write {out_path} with {len(categories) - len(backup.categories)} "
             "new categories")
    else:
        atomic_write_bytes(out_path, wrap_backup(proto, container))
        info(f"wrote {out_path}  ({out_path.stat().st_size / 1024:.0f} KB, {container})")
    write_jsonl(report_path, rows)
    info(f"report: {report_path} ({len(rows)} row(s))")
    if review_order is not None:
        queue_path = out_path.with_name(out_path.name + ".review.jsonl")
        write_jsonl(queue_path, [
            {**row, "question": review_question(row), "answer": None}
            for row in rows if row.get("needs_review")])
        info(f"review queue: {queue_path} ({len(review_keys)} yes/no question(s))")

    # ComicInfo.xml for Local Source folders (additive, never fatal)
    comic_written = 0
    if args.local_root and decisions and not args.no_comicinfo and not args.dry_run:
        for position, manga in enumerate(backup.mangas):
            decision = decisions.get(keys[position])
            if decision is None:
                continue
            folder = resolve_local_folder(args.local_root, manga)
            if folder is None:
                continue
            try:
                update_comicinfo(folder, genres=[decision["bucket"]],
                                 tags=[t for t in (decision.get("meta") or {}).get("tags", [])][:6],
                                 summary=None)
                comic_written += 1
            except OSError as exc:
                warn(f"could not write {COMICINFO_NAME} in {folder}: {exc}")
        if comic_written:
            info(f"ComicInfo.xml updated in {comic_written} local folder(s)")

    info("")
    info("bucket              count  source mix")
    for bucket_name, count in used.most_common():
        sources = Counter(d["source"] for d in decisions.values() if d["bucket"] == bucket_name)
        mix = ", ".join(f"{k}={v}" for k, v in sources.most_common())
        info(f"  {bucket_name[:18]:<18} {count:>5}  {mix}")
    if stats:
        info("  " + "  ".join(f"{key}={value}" for key, value in stats.most_common()))
    review = sum(1 for d in decisions.values() if d.get("needs_review"))
    if review:
        info(f"\n{review} item(s) are guesses: they keep their bucket and are also in the "
             f"{args.review_category!r} category, so one filter shows them all.")
        info(f"answer them one by one: python3 sorter.py review --backup {out_path.name}")
    info(f"\nrestore {out_path.name} in Mihon (Settings → Backup → Restore). "
         "Existing categories and memberships are preserved; new ones are appended.")


# --------------------------------------------------------------------------- #
# media mode
# --------------------------------------------------------------------------- #

def collect_images(root, recursive=True, exts=None):
    exts = {e.lower() for e in (exts or IMAGE_EXTS)}
    root = Path(root).expanduser()
    if root.is_file():
        return [root] if root.suffix.lower() in exts else []
    if not root.is_dir():
        die(f"input folder not found: {root}")
    found = []
    if recursive:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                path = Path(dirpath) / name
                if path.suffix.lower() in exts and path.is_file():
                    found.append(path)
    else:
        for entry in sorted(os.scandir(root), key=lambda e: e.name):
            path = Path(entry.path)
            if entry.is_file() and path.suffix.lower() in exts:
                found.append(path)
    return found


def normalize_media_reply(reply):
    """Coerce one model answer into the documented label schema."""
    if not isinstance(reply, dict):
        return {}
    meta = {}
    for key in ("subject", "dimension", "content", "nsfw"):
        raw = reply.get(key)
        if raw is None:
            continue
        canon = canon_label(key, raw)
        if canon:
            meta[key] = canon
        elif str(raw).strip():
            # unknown label: keep it as a tag so rules can still see the raw word
            meta.setdefault("_unknown", []).append(f"{key}:{str(raw).strip().lower()}")
    tags = reply.get("tags")
    if isinstance(tags, str):
        tags = re.split(r"[;,]", tags)
    meta["tags"] = [str(t).strip().lower() for t in (tags or []) if str(t).strip()][:12]
    meta["tags"] += meta.pop("_unknown", [])
    caption = reply.get("caption")
    meta["caption"] = str(caption).strip() if caption else ""
    evidence = reply.get("evidence")
    meta["evidence"] = str(evidence).strip()[:400] if evidence else ""
    meta["confidence"] = _probability(reply.get("confidence"))
    alternatives = []
    for alt in (reply.get("alternatives") or [])[:3]:
        if not isinstance(alt, dict):
            continue
        entry = {"p": _probability(alt.get("p"), 0.0)}
        for key in ("subject", "content", "dimension", "bucket"):
            if alt.get(key):
                entry[key] = canon_label(key, alt[key]) or str(alt[key]).strip().lower()
        if len(entry) > 1:
            alternatives.append(entry)
    meta["alternatives"] = alternatives
    meta["suggest_bucket"] = str(reply.get("suggest_bucket") or "").strip() or None
    return meta


def looks_ambiguous(meta, gap=0.15):
    """True when a second reading is nearly as likely as the chosen one.

    This is the "multiple probability" case the sorter must not paper over: a
    complex object at an awkward angle usually has a runner-up, and the honest
    answer is to file it *and* queue it for review rather than to pretend.
    """
    confidence = meta.get("confidence")
    if confidence is None:
        return False
    for alt in meta.get("alternatives") or []:
        p = alt.get("p")
        if isinstance(p, (int, float)) and p >= max(0.0, confidence - gap):
            return True
    return False


def pick_reply(block, offset):
    """Map a batched reply onto a position, honouring the model's own index."""
    if not isinstance(block, list) or not block:
        return None
    by_index = {}
    for item in block:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            index = None
        if index is not None:
            by_index[index] = item
    if by_index:
        return by_index.get(offset + 1)
    return block[offset] if offset < len(block) else None


def prepare_image_item(path, max_side=1024):
    """Upload item for one picture, downscaled when it would blow up prefill.

    Shares ``librarian.prepare_image`` so both tools bound uploads with one
    implementation; only the budget differs (448 px for indexing many pictures,
    1024 px for one evidence-heavy question).
    """
    if not max_side or max_side <= 0:
        return str(path)
    probe = probe_image(path)
    longest = max(probe.get("w") or 0, probe.get("h") or 0)
    if longest <= max_side:
        return str(path)
    if librarian._pil() is None:
        warn(f"{path.name}: {longest}px is a heavy upload — install Pillow or "
             "pass --max-side to bound it")
        return str(path)
    return librarian.prepare_image(path, max_side=max_side, quality=88)


def classify_images(base, paths, ruleset, args):
    """Batch VLM classification. Returns {path: meta}; raises ModelError."""
    results = {}
    for chunk in chunked(paths, max(1, args.batch)):
        prompt = media_prompt(ruleset, len(chunk))
        items_in = [prepare_image_item(p, getattr(args, "max_side", 1024)) for p in chunk]
        message = librarian.vision_message(prompt, items_in,
                                           think=bool(args.think), resize=bool(args.resize))
        messages = [{"role": "system", "content": SORT_PERSONA}, message]
        text = chat(base, messages, max_tokens=min(2600, 260 * len(chunk) + 500),
                    temperature=0.1, retries=args.retries)
        parsed = librarian.extract_json(text)
        block = parsed.get("items") if isinstance(parsed, dict) else parsed
        if not isinstance(block, list) or not block:
            if len(chunk) > 1:
                for path in chunk:
                    results.update(classify_images(base, [path], ruleset, args))
                continue
            block = [parsed] if isinstance(parsed, dict) else []
        if len(block) != len(chunk) and len(chunk) > 1:
            # wrong arity: cheaper to re-ask one by one than to guess a mapping
            for path in chunk:
                results.update(classify_images(base, [path], ruleset, args))
            continue
        for offset, path in enumerate(chunk):
            reply = pick_reply(block, offset)
            if reply is not None:
                results[path] = normalize_media_reply(reply)
    return results


def model_knob(args, name, default, **overrides):
    """One model-call setting: an explicit override wins, then ``args``, then default."""
    if overrides.get(name) is not None:
        return overrides[name]
    return getattr(args, name, default) if args is not None else default


def second_opinion(base, path, ruleset, args=None, **model_kwargs):
    """Re-ask one ambiguous picture as a ranked shortlist (the 'multiple reading' pass).

    ``args`` is optional so the slot can ask for a fresh reading without fabricating
    an argparse namespace; pass ``max_side``/``think``/``resize``/``retries`` to tune it.
    """
    prompt = SECOND_OPINION_PROMPT.format(menu=_bucket_menu(ruleset))
    item = prepare_image_item(path, model_knob(args, "max_side", 1024, **model_kwargs))
    message = librarian.vision_message(
        prompt, [item], think=bool(model_knob(args, "think", False, **model_kwargs)),
        resize=bool(model_knob(args, "resize", True, **model_kwargs)))
    messages = [{"role": "system", "content": SORT_PERSONA}, message]
    text = chat(base, messages, max_tokens=900, temperature=0.1,
                retries=int(model_knob(args, "retries", 3, **model_kwargs)))
    parsed = librarian.extract_json(text)
    if not isinstance(parsed, dict):
        return None
    readings = []
    for entry in (parsed.get("readings") or [])[:3]:
        if not isinstance(entry, dict):
            continue
        readings.append({
            "p": _probability(entry.get("p"), 0.0),
            "subject": canon_label("subject", entry.get("subject")),
            "content": canon_label("content", entry.get("content")),
            "dimension": canon_label("dimension", entry.get("dimension")),
            "because": str(entry.get("because") or "").strip()[:200],
        })
    readings.sort(key=lambda r: -(r.get("p") or 0))
    return {
        "bucket": str(parsed.get("bucket") or "").strip(),
        "confidence": _probability(parsed.get("confidence"), 0.0),
        "most_likely_present": _probability(parsed.get("most_likely_present"), None),
        "evidence": str(parsed.get("evidence") or "").strip()[:400],
        "readings": readings,
        "alternatives": [r for r in readings[1:] if (r.get("p") or 0) > 0],
        "p": readings[0].get("p") if readings else None,
    }


def merge_second_opinion(decision, opinion, ruleset, path, probe=None):
    """Fold a second-opinion reply into a decision, keeping the audit trail.

    Used by the sort-time escalation and by the slot's "ask the model again" route,
    so both produce the same shape of decision and the same shortlist.
    """
    top = (opinion.get("readings") or [{}])[0]
    meta = dict(decision.get("meta") or {})
    for key in ("subject", "content", "dimension"):
        if top.get(key):
            meta[key] = top[key]
    if opinion.get("confidence") is not None:
        meta["confidence"] = opinion["confidence"]
    meta["evidence"] = opinion.get("evidence") or meta.get("evidence", "")
    meta["alternatives"] = [
        {"p": reading.get("p"), "subject": reading.get("subject"),
         "content": reading.get("content")}
        for reading in (opinion.get("readings") or [])[1:]]
    meta["second_opinion"] = {key: opinion.get(key) for key in
                              ("bucket", "confidence", "most_likely_present",
                               "readings", "evidence")}
    better = decide_media(ruleset, meta, probe, path, source="model")
    better["source"] += "+2nd"
    better["meta"] = meta
    if meta.get("evidence"):
        better["why"] = str(meta["evidence"])[:120]
    present = opinion.get("most_likely_present")
    if isinstance(present, (int, float)) and present < 0.5:
        better["needs_review"] = True
        better["why"] = (better["why"] + " | low presence probability").strip(" |")
    return better


def decide_media(ruleset, meta, probe, path, source="model"):
    """Labels -> bucket. Rules are always re-applied, so editing rules.json is free."""
    hay = media_haystack(meta, probe, path.stem.replace("_", " "))
    bucket, _score = ruleset.match(hay)
    if bucket is not None:
        decision = make_decision(bucket.name, "rule", 1.0, "matched model labels")
    else:
        reply = {"bucket": "", "confidence": meta.get("confidence"),
                 "why": (meta.get("caption") or meta.get("evidence") or "")[:70],
                 "alternatives": meta.get("alternatives") or [],
                 "suggest_bucket": meta.get("suggest_bucket")}
        decision = resolve_bucket(ruleset, reply)
        if decision["bucket"] == ruleset.default_bucket and meta.get("suggest_bucket"):
            decision["suggest"] = meta["suggest_bucket"]
    if looks_ambiguous(meta):
        decision["needs_review"] = True
        decision["ambiguous"] = True
    if source == "cache":
        decision["source"] += "+cached"
    return decision


def _media_destination(out_dir, decision, meta, layout, slugs=None):
    umbrella = slugs.slug_for(decision["bucket"]) if slugs is not None \
        else slugify(decision["bucket"])
    folder = Path(out_dir) / umbrella
    if layout == "tree" and meta.get("dimension"):
        folder = folder / slugify(meta["dimension"], fallback="unknown")
    if decision.get("needs_review"):
        # Grouped, not exiled: the picture is in the right bucket with the rest of
        # its kind, one folder deeper, until a yes/no answer promotes it.
        folder = folder / REVIEW_DIR
    return folder


def cmd_media(args):
    ruleset = load_rules(args.rules, "media") if args.rules else load_rules(None, "media")
    mode = (args.mode or ruleset.mode or "auto").strip().lower()
    if mode not in MODEL_MODES:
        die(f"--mode must be one of {', '.join(MODEL_MODES)}")
    if mode == "metadata":
        warn("media mode has no text-metadata stage — treating --mode metadata as auto")
        mode = "auto"
    input_dir = Path(args.input).expanduser()
    out_dir = Path(args.out).expanduser()
    exts = set(IMAGE_EXTS)
    if args.ext:
        extra = {("." + e.strip().lstrip(".")).lower() for e in args.ext.split(",") if e.strip()}
        exts |= extra
        risky = extra & EXTRA_EXTS
        if risky:
            warn("these extensions may not decode in the vision front-end: "
                 + ", ".join(sorted(risky)))
    files = collect_images(input_dir, recursive=not args.no_recursive, exts=exts)
    if not files:
        die(f"no images found under {input_dir}")
    if out_dir == input_dir or out_dir in input_dir.parents:
        warn("output folder overlaps the input folder; sorted copies would be re-scanned "
             "on the next run — pick a separate --out")
    info(f"input: {input_dir} — {len(files)} image(s)")
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(args.manifest) if args.manifest else out_dir / MANIFEST_NAME
    manifest = {}
    if manifest_path.is_file():
        for line in manifest_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("sha256"):
                manifest[record["sha256"]] = record
    cache = DecisionCache(args.cache or str(out_dir / "sort-cache.jsonl"))

    base = None
    model_name = ""
    if mode != "offline":
        base = librarian.resolve_endpoint(args)
        model_name = check_model(base, strict=args.require_abliterated) or ""
        require_vision(base, needed=mode in ("auto", "thumbnail"))

    interactive = args.confirm or (not args.auto and sys.stdin.isatty())
    errors = 0
    counters = Counter()
    pending = []
    seen_sha = {}

    for path in files:
        try:
            digest = sha256_file(path)
        except OSError as exc:
            warn(f"cannot read {path}: {exc}")
            counters["error"] += 1
            continue
        if digest in seen_sha:
            counters["duplicate"] += 1
            continue
        seen_sha[digest] = path
        previous = manifest.get(digest)
        if previous and not args.force:
            dest = Path(previous.get("dest") or "")
            if dest.is_file():
                counters["skip"] += 1
                continue
        pending.append((path, digest))

    if args.limit:
        pending = pending[:args.limit]
    info(f"{len(pending)} file(s) to sort, {counters['skip']} already sorted")

    rows = []
    plan = []
    slugs = SlugRegistry()
    for batch in chunked(pending, max(1, args.batch)):
        metas = {}
        # Only ask about pictures whose labels we do not already have. Without this
        # filter a "resume" run pays for a full model pass and ignores the cache.
        want = [path for path, digest in batch
                if args.force or not cache.get_labels(digest)]
        if want and mode != "offline" and base:
            try:
                metas = classify_images(base, want, ruleset, args)
                errors = 0
            except ModelError as exc:
                errors += 1
                warn(f"vision pass failed ({errors}/{args.max_errors}): {exc}")
                if errors >= args.max_errors:
                    warn("too many model failures — continuing offline with the default bucket")
                    mode = "offline"
        for path, digest in batch:
            try:
                probe = probe_image(path)
                fresh = metas.get(path) or {}
                # Perception is cached, policy is not: a rules.json edit re-buckets
                # the whole library instantly instead of needing --force.
                stale = cache.get_labels(digest) if not args.force else None
                if fresh:
                    meta = fresh
                    cache.put_labels(digest, fresh)
                    source = "model"
                elif stale:
                    meta = stale
                    source = "cache"
                else:
                    meta = {}
                    source = ""
                if meta:
                    decision = decide_media(ruleset, meta, probe, path, source=source or "model")
                elif mode == "offline":
                    decision = make_decision(ruleset.default_bucket, "default",
                                             why="offline mode")
                else:
                    decision = make_decision(ruleset.default_bucket, "default",
                                             why="model unavailable", review=True)
                decision["meta"] = dict(
                    [(k, v) for k, v in (meta or {}).items() if k != "caption"]
                    + [("caption", (meta or {}).get("caption", ""))])
                plan.append((path, digest, decision, probe))
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
                warn(f"{path.name}: {exc}")
                counters["error"] += 1
                continue
    cache.flush()

    # Second opinion: the deliberately expensive pass, only for pictures the first
    # pass could not settle (ambiguous, low confidence, or no usable answer).
    if args.escalate and base and mode != "offline" and plan:
        escalated = 0
        second_errors = 0
        revised = []
        for path, digest, decision, probe in plan:
            if not decision.get("needs_review") or second_errors >= args.max_errors:
                revised.append((path, digest, decision, probe))
                continue
            try:
                opinion = second_opinion(base, path, ruleset, args)
                second_errors = 0
            except ModelError as exc:
                second_errors += 1
                if second_errors == 1 or second_errors == args.max_errors:
                    warn(f"second opinion failed ({second_errors}/{args.max_errors}): {exc}")
                revised.append((path, digest, decision, probe))
                continue
            if not opinion:
                revised.append((path, digest, decision, probe))
                continue
            better = merge_second_opinion(decision, opinion, ruleset, path, probe)
            revised.append((path, digest, better, probe))
            escalated += 1
        plan = revised
        if escalated:
            info(f"second opinion: re-checked {escalated} ambiguous picture(s)")

    found = collect_suggestions({digest: decision for _p, digest, decision, _pr in plan},
                                ruleset.valid_names())
    accepted = confirm_suggestions(found, args, interactive,
                                   ruleset.new_bucket_min_items)
    learned_terms = {}
    if accepted:
        wanted = {norm_text(name): name for name in accepted.values()}
        for path, digest, decision, probe in plan:
            name = (decision.get("suggest") or "").strip()
            target = wanted.get(norm_text(name)) if name else None
            if not target:
                continue
            decision["bucket"] = target
            decision["needs_review"] = False
            if "+suggest" not in decision["source"]:
                decision["source"] += "+suggest"
            meta = decision.get("meta") or {}
            bucket_terms = learned_terms.setdefault(target, {})
            for namespace, value in (("subject", meta.get("subject")),
                                     ("content", meta.get("content")),
                                     ("dimension", meta.get("dimension"))):
                if value:
                    bucket_terms.setdefault(namespace, Counter())[value] += 1
            for tag in meta.get("tags") or []:
                bucket_terms.setdefault("tag", Counter())[str(tag)] += 1
        learned = write_learned_rules(out_dir / "learned-rules.json", ruleset,
                                      accepted, learned_terms)
        if learned:
            info(f"accepted buckets saved to {learned} — pass it as --rules next time")

    for path, digest, decision, probe in plan:
        meta = decision.get("meta") or {}
        folder = _media_destination(out_dir, decision, meta, args.layout, slugs)
        dest = unique_destination(folder, path.name, digest)
        action = args.move and "move" or (args.link and "link" or "copy")
        try:
            if not args.dry_run:
                folder.mkdir(parents=True, exist_ok=True)
                if action == "move":
                    shutil.move(str(path), str(dest))
                elif action == "link":
                    try:
                        os.link(path, dest)
                    except OSError:
                        shutil.copy2(path, dest)
                else:
                    shutil.copy2(path, dest)
                if args.sidecar:
                    sidecar = dest.with_name(dest.name + ".json")
                    # `model` is what answered the question; a later review pass (or a
                    # re-ask) can then say which model the candidate came from.
                    atomic_write_bytes(sidecar, json.dumps({
                        "source": str(path), "sha256": digest, "bucket": decision["bucket"],
                        "decision": decision, "probe": probe, "sorted_at": now_iso(),
                        "model": model_name or "", "mode": mode,
                    }, indent=1, ensure_ascii=False).encode("utf-8"))
                manifest[digest] = {"sha256": digest, "src": str(path), "dest": str(dest),
                                    "bucket": decision["bucket"], "ts": now_iso()}
                with open(manifest_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(manifest[digest], ensure_ascii=False) + "\n")
            counters["bucket:" + decision["bucket"]] += 1
            if decision["needs_review"]:
                counters["review"] += 1
            if args.dry_run:
                counters["dry"] += 1
            rows.append({"sha256": digest, "src": str(path),
                         "dest": "" if args.dry_run else str(dest),
                         "bucket": decision["bucket"], "source": decision["source"],
                         "confidence": decision["confidence"], "why": decision["why"],
                         "needs_review": decision["needs_review"],
                         "question": review_question(decision) if decision["needs_review"] else "",
                         "candidates": (candidate_buckets(ruleset, decision, probe,
                                                          path.stem.replace("_", " "))
                                        if decision["needs_review"] else []),
                         "meta": meta, "probe": probe})
        except OSError as exc:
            warn(f"could not file {path.name}: {exc}")
            counters["error"] += 1

    report = Path(args.report) if args.report else out_dir / REPORT_NAME
    write_jsonl(report, rows)
    info("")
    info("bucket                    count")
    for name, count in counters.most_common():
        if not name.startswith("bucket:"):
            continue
        info(f"  {name[len('bucket:'):][:24]:<24} {count:>5}")
    info("")
    if counters["dry"]:
        info(f"dry run: {counters['dry']} file(s) classified, nothing copied "
             f"(plan: {report})")
    else:
        info(f"filed {sum(1 for r in rows)} file(s) into {out_dir} "
             f"({counters['skip']} already done, {counters['duplicate']} duplicate(s), "
             f"{counters['error']} error(s))")
    info(f"report: {report}")
    info(f"manifest: {manifest_path} (delete to start over, or re-run to resume)")
    if counters["review"]:
        info("")
        info(f"{counters['review']} picture(s) are in their bucket's {REVIEW_DIR}/ group and "
             "need one yes/no answer each:")
        info(f"  python3 sorter.py review --out {out_dir}          # ask them one by one")
        info(f"  python3 sorter.py review --out {out_dir} --yes    # accept every guess")


# --------------------------------------------------------------------------- #
# HTTP slot for nh-dw-2.0 (same shape as manga-picture-upscale-slot)
# --------------------------------------------------------------------------- #

SLOT_NAME = "library-sorter"
#: How many recent sorts keep their review queue available without a resend.
JOB_CACHE_LIMIT = 16
SLOT_VERSION = "1.0.0"
SLOT_TOKEN_HEADER = "X-Library-Sorter-Token"


def slot_health(base, ruleset, model=None, vision=None, media_ruleset=None,
                media_roots=()):
    return {
        "result": "LibrarySorter",
        "slot": SLOT_NAME,
        "version": SLOT_VERSION,
        "endpoint": base or "",
        "model": model or "",
        "vision": bool(vision),
        "rules": {
            "kind": "mihon",
            "buckets": [b.name for b in ruleset.buckets],
            "default_bucket": ruleset.default_bucket,
            "confidence_floor": ruleset.confidence_floor,
        },
        "media_rules": {
            "buckets": [b.name for b in (media_ruleset or ruleset).buckets],
            "default_bucket": (media_ruleset or ruleset).default_bucket,
        },
        "review_group": REVIEW_DIR,
        "review_category": REVIEW_CATEGORY,
        "capabilities": {
            "sort_mihon_backup": True,
            "classify_image": bool(base),
            "media_review": bool(media_roots),
            "review_answers": True,
            "rules_json": True,
            "media_folder_sort": False,   # a phone cannot hand us a local folder
            "upscale": False,             # that is manga-picture-upscale-slot (5012)
        },
        "note": "Sorting only: this slot never upscales, and the upscale slot never "
                "sorts. Both speak the same token/CORS contract.",
    }


class SlotError(Exception):
    """A caller mistake; answered with HTTP 400."""


def _slot_multipart(handler, tmp_dir, max_bytes):
    """Minimal streaming multipart reader: returns (fields, [(name, path)])."""
    content_type = handler.headers.get("Content-Type", "")
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type)
    if not match:
        raise SlotError("multipart/form-data with a boundary is required")
    boundary = b"--" + (match.group(1) or match.group(2)).strip().encode("ascii")
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise SlotError("invalid Content-Length") from exc
    if length <= 0:
        raise SlotError("empty body")
    if length > max_bytes:
        raise SlotError(f"upload exceeds the {max_bytes} byte cap")
    body = handler.rfile.read(length)
    if len(body) != length:
        raise SlotError("truncated body")
    fields, files = {}, []
    parts = body.split(boundary)
    for part in parts[1:]:
        if part[:2] == b"--":
            break
        part = part[2:] if part[:2] == b"\r\n" else part
        header_blob, _, payload = part.partition(b"\r\n\r\n")
        if not _:
            continue
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        header = header_blob.decode("utf-8", errors="replace")
        name_match = re.search(r'name="([^"]+)"', header)
        if not name_match:
            continue
        name = name_match.group(1)
        file_match = re.search(r'filename="([^"]*)"', header)
        if file_match is None:
            if len(fields) >= 32:
                raise SlotError("too many form fields")
            fields[name] = payload.decode("utf-8", errors="replace")
            continue
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_",
                      Path(file_match.group(1) or "upload").name)[:120]
        if not safe or safe in (".", ".."):
            raise SlotError("invalid uploaded filename")
        target = Path(tmp_dir) / safe
        target.write_bytes(payload)
        files.append((name, target))
    if not files:
        raise SlotError("a file part is required")
    return fields, files


def _slot_ruleset(fields, fallback_path):
    raw = (fields.get("rules") or "").strip()
    if not raw:
        return load_rules(fallback_path, "mihon") if fallback_path else load_rules(None, "mihon")
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SlotError(f"rules field is not valid JSON: {exc}") from exc
    if not isinstance(spec, dict):
        raise SlotError("rules field must be a JSON object")
    spec.setdefault("kind", "mihon")
    return RuleSet(spec)


def _slot_sort_mihon(fields, files, base, rules_path, work_dir):
    backup_file = next((path for _name, path in files), None)
    if backup_file is None:
        raise SlotError("a backup file part is required")
    ruleset = _slot_ruleset(fields, rules_path)
    dry_run = str(fields.get("dry_run") or "").lower() in ("1", "true", "yes")
    mode = str(fields.get("mode") or ("auto" if base else "offline")).lower()
    if mode not in MODEL_MODES:
        raise SlotError(f"mode must be one of {', '.join(MODEL_MODES)}")
    out_path = Path(work_dir) / "sorted.tachibk"
    rules_file = Path(work_dir) / "rules.json"
    atomic_write_bytes(rules_file, json.dumps(ruleset.spec, indent=1).encode("utf-8"))
    argv = ["mihon", "--backup", str(backup_file), "--out", str(out_path),
            "--rules", str(rules_file), "--mode", mode, "--batch", "4"]
    if base:
        argv += ["--url", base]
    if str(fields.get("all_entries") or "").lower() in ("1", "true", "yes"):
        argv.append("--all-entries")
    # A slot must never sit waiting on stdin: suggestions are reported, not asked.
    argv.append("--auto")
    if dry_run:
        argv.append("--dry-run")
    args = build_parser().parse_args(argv)
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            cmd_mihon(args)
    except SystemExit as exc:
        raise SlotError(stderr.getvalue().strip() or f"sort failed ({exc.code})") from exc
    report_path = out_path.with_name(out_path.name + ".report.jsonl")
    rows = []
    if report_path.is_file():
        for line in report_path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    review_path = out_path.with_name(out_path.name + ".review.jsonl")
    questions = []
    if review_path.is_file():
        for line in review_path.read_text(encoding="utf-8").splitlines():
            try:
                questions.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    summary = {
        "entries": len(rows),
        "buckets": dict(Counter(row.get("bucket") for row in rows)),
        "review": len(questions),
        "questions": [{"key": row.get("key"), "title": row.get("title"),
                       "genres": row.get("genres") or [],
                       "bucket": row.get("bucket"), "question": row.get("question"),
                       "confidence": row.get("confidence"),
                       "candidates": row.get("candidates") or []}
                      for row in questions],
        "rules": ruleset.valid_names(),
        "dry_run": dry_run,
    }
    if dry_run:
        return None, summary
    if not out_path.is_file():
        raise SlotError("the sorter produced no backup")
    return out_path, summary


def _slot_classify(fields, files, base, ruleset, work_dir):
    if not base:
        raise SlotError("this slot has no model endpoint configured; start it with --url")
    image_file = next((path for _name, path in files), None)
    if image_file is None:
        raise SlotError("an image file part is required")
    probe = probe_image(image_file)
    if not probe.get("w") or not probe.get("h"):
        raise SlotError("uploaded file is not a readable still image")
    args = build_parser().parse_args(
        ["media", "--input", str(work_dir), "--out", str(Path(work_dir) / "out"),
         "--batch", "1", "--no-escalate"])
    args.url = base
    if str(fields.get("escalate") or "").lower() in ("1", "true", "yes"):
        args.escalate = True
    metas = classify_images(base, [image_file], ruleset, args)
    meta = metas.get(image_file) or {}
    decision = decide_media(ruleset, meta, probe, image_file) if meta else \
        make_decision(ruleset.default_bucket, "model-unsure", 0.0,
                      "no usable answer", review=True)
    return {
        "bucket": decision["bucket"],
        "source": decision["source"],
        "confidence": decision["confidence"],
        "why": decision["why"],
        "needs_review": bool(decision["needs_review"]),
        "question": review_question(decision) if decision["needs_review"] else "",
        "labels": {key: meta.get(key) for key in
                   ("subject", "dimension", "content", "nsfw", "tags",
                    "evidence", "caption", "alternatives")},
        "probe": probe,
        "review_group": REVIEW_DIR,
    }


def _slot_review(fields, files, work_dir, reject_bucket, journal_dir=None):
    backup_file = next((path for _name, path in files), None)
    if backup_file is None:
        raise SlotError("a backup file part is required")
    raw = (fields.get("answers") or "").strip()
    answers = Answers()
    if raw:
        try:
            rows = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SlotError(f"answers field is not valid JSON: {exc}") from exc
        if not isinstance(rows, list):
            raise SlotError("answers must be a JSON array")
        answers = Answers.from_rows(rows)
    out_path = Path(work_dir) / "reviewed.tachibk"
    args = build_parser().parse_args(["review", "--backup", str(backup_file),
                                      "--out", str(out_path)])
    args.no_prompt = True
    args.reject_bucket = (fields.get("reject_bucket") or reject_bucket or "").strip() or None
    if fields.get("review_category"):
        args.review_category = fields["review_category"]
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            review_mihon(backup_file, answers, args)
    except SystemExit as exc:
        raise SlotError(stderr.getvalue().strip() or f"review failed ({exc.code})") from exc
    summary = {"answers": len(answers.truth),
               "targets": sorted(set(answers.buckets.values()))}
    if journal_dir is not None and answers.truth:
        rows = [{"id": str(key), "from": None, "to": bucket}
                for key, bucket in (answers.buckets or {}).items()]
        journal_append(journal_dir, "commit", mode="mihon",
                       job=str(fields.get("job") or ""),
                       asked=len(answers.truth),
                       changes=rows or None)
    if not out_path.is_file():
        # Nothing was parked for review — hand the input back unchanged so a caller
        # can loop "sort, ask, review" without special-casing an empty queue.
        return backup_file, {**summary, "review": 0, "reviewed": 0}
    return out_path, summary


REVIEW_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Library sorter — two-pane review</title>
<style>
 :root { color-scheme: dark; }
 body { margin:0; font:14px/1.45 system-ui, sans-serif; background:#15171b; color:#e6e6e6; }
 header { padding:10px 14px; background:#1d2026; border-bottom:1px solid #2c313a; display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
 h1 { font-size:15px; margin:0 12px 0 0; font-weight:600; }
 input, button, select { font:inherit; background:#242933; color:#e6e6e6; border:1px solid #39404c; border-radius:6px; padding:5px 8px; }
 button { cursor:pointer; }
 button.primary { background:#2f6f4f; border-color:#3d8a63; }
 button:disabled { opacity:.45; cursor:default; }
 main { display:grid; grid-template-columns:1fr 1fr; gap:10px; padding:10px; height:calc(100vh - 128px); box-sizing:border-box; }
 section { background:#1b1f25; border:1px solid #2c313a; border-radius:8px; display:flex; flex-direction:column; min-height:0; }
 section > h2 { margin:0; padding:8px 10px; font-size:13px; text-transform:uppercase; letter-spacing:.04em; color:#9aa4b2; border-bottom:1px solid #2c313a; display:flex; gap:8px; align-items:center; }
 .list { overflow:auto; padding:6px; flex:1; min-height:0; }
 .row { display:flex; gap:8px; align-items:center; padding:6px 8px; border-radius:6px; border:1px solid transparent; }
 .row:hover { background:#222833; }
 .row.sel { background:#26303c; border-color:#3a4a5e; }
 .row .name { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
 .row .meta { color:#8d97a6; font-size:12px; white-space:nowrap; }
 .chip { border:1px solid #39404c; border-radius:999px; padding:2px 8px; font-size:12px; cursor:pointer; background:#20252d; }
 .chip:hover { background:#2b323d; }
 .chip.next { border-color:#6b5a2f; color:#e3c56b; }
 .chip.keep { border-color:#2f6f4f; color:#7fd6a6; }
 .chip.reject { border-color:#7a3a3a; color:#e08b8b; }
 .group { margin:6px 4px 10px; }
 .group h3 { font-size:12px; color:#9aa4b2; margin:6px 4px; font-weight:600; }
 .staged { display:flex; gap:6px; flex-wrap:wrap; }
 .staged .item { border:1px solid #39404c; border-radius:6px; padding:3px 7px; font-size:12px; cursor:pointer; background:#222833; }
 .staged .item:hover { border-color:#c96; }
 footer { padding:6px 14px; color:#8d97a6; font-size:12px; display:flex; gap:14px; align-items:center; flex-wrap:wrap; }
 .bar { height:6px; background:#222833; border-radius:3px; overflow:hidden; flex:1; min-width:120px; }
 .bar > i { display:block; height:100%; background:#3d8a63; width:0; }
 .events { font-size:12px; color:#9aa4b2; max-height:190px; overflow:auto; }
.events div { padding:3px 4px; border-bottom:1px solid #21262e; }
.events .t { color:#6b7684; margin-right:6px; font-variant-numeric:tabular-nums; }
.events .n { color:#cdd6e2; }
.events .local { color:#8d97a6; font-style:italic; }
.err { color:#e08b8b; }
 .ok { color:#7fd6a6; }
 .hidden { display:none !important; }
</style></head><body>
<header>
  <h1>Two-pane review</h1>
  <select id="mode">
    <option value="mihon">Mihon backup</option>
    <option value="media">Sorted folder</option>
  </select>
  <span id="mediaPick" class="hidden">
    <input id="out" placeholder="/path/to/sorted" size="34">
    <input id="rules" placeholder="rules.json (optional)" size="22">
  </span>
  <span id="mihonPick">
    <input id="backup" type="file" accept=".tachibk,.proto,.gz">
  </span>
  <input id="token" type="password" placeholder="slot token" size="14" autocomplete="off">
  <button id="load">Load</button>
  <button id="keep" disabled>Keep</button>
  <button id="next" disabled title="fall through to the runner-up bucket">Next bucket</button>
  <button id="reject" disabled>Reject</button>
  <button id="defaults" class="hidden" disabled
          title="file every pending picture under the bucket it is most likely in">Use defaults</button>
  <button id="recheck" class="hidden"
          title="ask the model again about the selection (nothing moves)">Re-ask model</button>
  <button id="finish" class="primary" disabled>Finish</button>
</header>
<main>
  <section>
    <h2>Pending <span id="pendingCount" class="meta"></span>
      <input id="filter" placeholder="filter…" size="14">
      <button id="all">All</button><button id="none">None</button></h2>
    <div class="list" id="pending"></div>
  </section>
  <section>
    <h2>Destinations <span id="stagedCount" class="meta"></span>
      <button id="unstaged">Return all</button></h2>
    <div class="list">
      <div id="destinations" class="group"><h3>Move selected to</h3><div class="staged" id="chips"></div></div>
      <div id="rejectMode" class="group hidden"><h3>A \u201cNext bucket\u201d click files into</h3>
        <select id="onreject" style="background:#222833;color:#dde3ec;border:1px solid #39404c;border-radius:6px;padding:4px 6px">
          <option value="next">the runner-up bucket (recommended)</option>
          <option value="reject">_rejected — a junk draw</option>
        </select></div>
      <div id="stagedGroups"></div>
      <div id="historyBox" class="group hidden"><h3>What I already decided
        <span id="historyCount" class="meta"></span></h3>
        <div id="history" class="events"></div></div>
    </div>
  </section>
</main>
<footer>
  <span id="status">Pick a source and press Load.</span>
  <div class="bar"><i id="progress"></i></div>
  <span id="progressText"></span>
</footer>
<script>
const $ = (id) => document.getElementById(id);
const state = { mode: "mihon", queue: null, items: [], staged: [], selected: new Set(),
                backup: null, job: null, out: "", rules: "", local: [] };
const escapeHtml = (text) => String(text == null ? "" : text)
  .replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

function keyOf(item) { return item.key || item.path || item.name || item.title; }
function labelOf(item) { return item.title || item.name || keyOf(item); }
function storeKey() { return "sorter-review:" + state.mode + ":" + (state.out || state.job || "upload"); }

function headers(extra) {
  const out = Object.assign({}, extra || {});
  const token = $("token").value.trim();
  if (token) out["X-Library-Sorter-Token"] = token;
  return out;
}

function setStatus(text, cls) {
  $("status").textContent = text;
  $("status").className = cls || "";
}

function shortId(id) {
  const text = String(id || "");
  const parts = text.split(/[\\/]/);
  return parts[parts.length - 1] || text;
}

function describe(record) {
  const changes = record.changes || [];
  const n = changes.length;
  const sample = changes.slice(0, 2)
    .map((c) => shortId(c.id) + (c.to ? " \u2192 " + c.to : " \u21a9 back"))
    .join(", ");
  if (record.event === "commit") {
    if (record.dry) return "dry run over " + (record.asked || n) + " item(s)";
    const bits = ["moved", "kept", "rejected", "skipped"]
      .filter((key) => record[key]).map((key) => record[key] + " " + key);
    return "finished" + (bits.length ? ": " + bits.join(", ") : "")
      + (n ? " \u00b7 " + n + " item(s)" : "");
  }
  if (record.event === "stage") {
    return (record.staged != null ? record.staged + " staged" : n + " changed")
      + (sample ? ": " + sample : "");
  }
  return record.event;
}

function stamp(value) {
  const text = String(value || "");
  const time = text.slice(11, 19);
  return time || text;
}

function renderHistory() {
  const server = (state.queue && state.queue.journal) || [];
  const rows = state.local.concat(server).slice(0, 14);
  $("historyBox").classList.toggle("hidden", !rows.length);
  $("historyCount").textContent = rows.length ? "(" + rows.length + ")" : "";
  $("history").innerHTML = rows.map((record) =>
    '<div><span class="t">' + escapeHtml(stamp(record.t)) + "</span>"
    + '<span class="n' + (record.local ? " local" : "") + '">'
    + escapeHtml(describe(record)) + "</span></div>").join("");
}

function noteLocal(text) {
  state.local.unshift({ t: new Date().toISOString(), local: true,
                        changes: [{ id: text, to: null }] });
  state.local = state.local.slice(0, 8);
}

function saveStaged() {
  try { localStorage.setItem(storeKey(), JSON.stringify(state.staged)); } catch (e) {}
  // also remember it server-side, so a browser crash is not the only memory
  if (state.mode === "media" && state.out) {
    fetch("/api/media/stage", { method: "POST", headers: headers({"Content-Type": "application/json"}),
      body: JSON.stringify({ out: state.out, staged: state.staged }) })
      .then((response) => response.json())
      .then((data) => { if (data.journal) { state.queue = state.queue || {}; state.queue.journal = data.journal; renderHistory(); } })
      .catch(() => {});
  } else if (state.mode === "mihon" && state.job) {
    fetch("/api/review/stage", { method: "POST", headers: headers({"Content-Type": "application/json"}),
      body: JSON.stringify({ job: state.job, staged: state.staged }) })
      .then((response) => response.json())
      .then((data) => { if (data.journal) { state.queue = state.queue || {}; state.queue.journal = data.journal; renderHistory(); } })
      .catch(() => {});
  }
  render();
}

function restoreStaged() {
  const queue = state.queue || {};
  if (Array.isArray(queue.staged)) {
    // The server knows: an empty list after a commit is a real answer, and a
    // stale browser copy must not resurrect items that are already decided.
    state.staged = queue.staged;
    state.resumedFrom = queue.resumed ? "journal" : "";
    return;
  }
  // No server-side copy (older slot, or a Mihon upload that was never staged here):
  // the browser's copy is all there is.
  state.resumedFrom = "";
  try {
    const saved = localStorage.getItem(storeKey() + ":onreject");
    if (saved) $("onreject").value = saved;
  } catch (e) {}
  try {
    const raw = localStorage.getItem(storeKey());
    if (raw) { state.staged = JSON.parse(raw) || []; state.resumedFrom = "browser"; }
    else { state.staged = []; }
  } catch (e) { state.staged = []; }
}

async function load() {
  state.mode = $("mode").value;
  state.out = $("out").value.trim();
  state.rules = $("rules").value.trim();
  setStatus("loading…");
  try {
    if (state.mode === "mihon") {
      const file = $("backup").files[0];
      if (!file) { setStatus("choose a sorted .tachibk first", "err"); return; }
      const form = new FormData();
      form.append("file", file, file.name);
      const response = await fetch("/api/review/queue", { method: "POST", headers: headers(), body: form });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
      state.queue = data; state.job = null; state.backup = file;
    } else {
      const response = await fetch("/api/media/queue", { method: "POST",
        headers: headers({"Content-Type": "application/json"}),
        body: JSON.stringify({ out: state.out, rules: state.rules || undefined }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
      state.queue = data; state.backup = null;
    }
    state.items = state.queue.items || [];
    state.selected.clear();
    state.local = [];
    restoreStaged();
    render();
    const resumed = state.staged.length
      ? " (" + state.staged.length + " staged restored"
        + (state.resumedFrom ? " from the " + state.resumedFrom : "") + ")"
      : "";
    setStatus(state.queue.pending + " pending, source " + (state.queue.source || "folder") + resumed);
  } catch (error) {
    setStatus(String(error.message || error), "err");
  }
}

function destinations() {
  const names = new Set(state.queue ? (state.queue.buckets || []) : []);
  state.items.forEach((item) => {
    names.add(item.bucket);
    (item.candidates || []).forEach((c) => names.add(c.bucket));
  });
  state.staged.forEach((entry) => names.add(entry.bucket));
  return [...names].filter(Boolean).sort((a, b) => a.localeCompare(b));
}

function render() {
  const stagedIds = new Set(state.staged.map((entry) => entry.id));
  const filter = ($("filter").value || "").toLowerCase();
  const pending = state.items.filter((item) => !stagedIds.has(keyOf(item))
    && (!filter || labelOf(item).toLowerCase().includes(filter)));
  $("pendingCount").textContent = pending.length + "/" + state.items.length;
  $("pending").innerHTML = pending.map((item) => {
    const id = keyOf(item);
    const fallback = item.default && item.default.bucket;
    const share = item.default && item.default.p != null
      ? " " + Number(item.default.p).toFixed(2) : "";
    const defchip = fallback
      ? '<span class="chip keep" data-id="' + escapeHtml(id) + '" data-bucket="'
        + escapeHtml(fallback) + '" title="most likely bucket — click to stage">'
        + (fallback === item.bucket ? "keep" + escapeHtml(share)
           : "default: " + escapeHtml(fallback) + escapeHtml(share)) + "</span>" : "";
    const chips = (item.candidates || []).slice(0, 3)
      .filter((c) => c.bucket !== fallback)
      .map((c) => '<span class="chip next" data-id="' + escapeHtml(id) + '" data-bucket="'
        + escapeHtml(c.bucket) + '">' + escapeHtml(c.bucket) + "</span>").join(" ");
    const model = item.model
      ? '<span class="meta" title="answered by ' + escapeHtml(item.model) + '">'
        + escapeHtml(String(item.model).split(".")[0].slice(0, 16))
        + (item.passes ? " \u00b7" + item.passes + "x" : "") + "</span>" : "";
    return '<div class="row' + (state.selected.has(id) ? " sel" : "") + '" data-id="' + escapeHtml(id) + '">'
      + '<input type="checkbox" ' + (state.selected.has(id) ? "checked" : "") + ' data-check="' + escapeHtml(id) + '">'
      + '<span class="name" title="' + escapeHtml(item.evidence || item.question) + '">' + escapeHtml(labelOf(item)) + "</span>"
      + '<span class="meta">' + escapeHtml(item.bucket) + "</span>" + model
      + defchip + chips + "</div>";
  }).join("") || '<div style="padding:10px;color:#8d97a6">nothing left</div>';

  $("chips").innerHTML = destinations().map((name) =>
    '<span class="chip" data-dest="' + escapeHtml(name) + '">' + escapeHtml(name) + "</span>").join(" ")
    + ' <span class="chip keep" data-dest="__keep">Keep in current bucket</span>'
    + ' <span class="chip next" data-dest="__next">Next bucket (runner-up)</span>'
    + ' <span class="chip reject" data-dest="__reject">Reject</span>';

  const groups = {};
  state.staged.forEach((entry) => { (groups[entry.bucket] = groups[entry.bucket] || []).push(entry); });
  $("stagedGroups").innerHTML = Object.keys(groups).sort().map((bucket) =>
    '<div class="group"><h3>' + escapeHtml(bucket) + " (" + groups[bucket].length + ')</h3><div class="staged">'
    + groups[bucket].map((entry) => '<span class="item" data-unstage="' + escapeHtml(entry.id) + '" title="click to take it back">'
      + escapeHtml(String(entry.label).slice(0, 40)) + "</span>").join("")
    + "</div></div>").join("");
  $("stagedCount").textContent = state.staged.length ? state.staged.length + " staged" : "";
  const total = state.items.length || 1;
  $("progress").style.width = Math.round(100 * state.staged.length / total) + "%";
  $("progressText").textContent = state.items.length
    ? state.staged.length + "/" + state.items.length + " staged" : "";
  renderHistory();
  const mediaOnly = state.mode === "media" && !!state.out;
  $("defaults").classList.toggle("hidden", !state.items.length);
  $("recheck").classList.toggle("hidden", !mediaOnly);
  $("rejectMode").classList.toggle("hidden", !mediaOnly);
  $("defaults").disabled = !pending.length;
  const hasSelection = state.selected.size > 0 || state.staged.length > 0;
  ["keep", "next", "reject", "finish"].forEach((id) => { $(id).disabled = !hasSelection; });
  $("load").disabled = false;
}

function targets() {
  const ids = state.selected.size ? [...state.selected]
    : state.items.map(keyOf).filter((id) => !state.staged.some((e) => e.id === id));
  return state.items.filter((item) => ids.includes(keyOf(item)));
}

function stage(destination) {
  const chosen = targets().filter((item) => !state.staged.some((entry) => entry.id === keyOf(item)));
  if (!chosen.length) return;
  let bucket = destination, kind = "bucket";
  if (destination === "__keep") { kind = "keep"; bucket = "Keep in current bucket"; }
  if (destination === "__next") { kind = "next"; bucket = "Next bucket (runner-up)"; }
  if (destination === "__reject") { kind = "reject"; bucket = "Reject"; }
  chosen.forEach((item) => state.staged.push({
    id: keyOf(item), label: labelOf(item), kind: kind,
    bucket: kind === "bucket" ? destination : bucket,
    target: kind === "bucket" ? destination : null,
    before: item.bucket,
  }));
  state.selected.clear();
  setStatus(chosen.length + " staged for " + bucket);
  noteLocal("staged " + chosen.length + " \u2192 " + bucket + " (not committed)");
  saveStaged();
}

function unstage(id) {
  state.staged = state.staged.filter((entry) => entry.id !== id);
  noteLocal("took " + shortId(id) + " back (not committed)");
  saveStaged();
}

function answers() {
  const rows = [];
  const groups = {};
  state.staged.forEach((entry) => {
    const key = entry.kind + ":" + (entry.target || "");
    groups[key] = groups[key] || { kind: entry.kind, target: entry.target, ids: [] };
    groups[key].ids.push(entry.id);
  });
  Object.values(groups).forEach((group) => {
    const row = {};
    if (state.mode === "mihon") row.keys = group.ids; else row.keys = group.ids;
    if (group.kind === "keep") row.answer = true;
    else if (group.kind === "next") row.answer = false;
    else row.bucket = group.kind === "reject" ? (state.queue.reject_bucket || "Unsorted")
      : group.target;
    rows.push(row);
  });
  return rows;
}

async function finish() {
  if (!state.staged.length) return;
  $("finish").disabled = true;
  setStatus("committing " + state.staged.length + " move(s)…");
  try {
    if (state.mode === "mihon") {
      const form = new FormData();
      form.append("file", state.backup, state.backup.name);
      form.append("answers", JSON.stringify(answers()));
      const response = await fetch("/api/sort/review", { method: "POST", headers: headers(), body: form });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail.error || ("HTTP " + response.status));
      }
      const blob = await response.blob();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = "reviewed.tachibk";
      link.click();
      setStatus("saved reviewed.tachibk — restore it in Mihon", "ok");
    } else {
      const response = await fetch("/api/media/review", { method: "POST",
        headers: headers({"Content-Type": "application/json"}),
        body: JSON.stringify({ out: state.out, answers: answers(),
                             on_reject: $("onreject").value || "next" }) });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
      if (data.journal) { state.queue = state.queue || {}; state.queue.journal = data.journal; }
      setStatus("moved: " + (data.moved || 0) + ", kept: " + (data.kept || 0)
        + ", still pending: " + (data.remaining || 0), "ok");
    }
    state.staged = [];
    try { localStorage.removeItem(storeKey()); } catch (e) {}
    await load();
  } catch (error) {
    $("finish").disabled = false;
    setStatus(String(error.message || error) + " — staged list is kept, press Finish again", "err");
  }
}

$("mode").onchange = () => {
  const media = $("mode").value === "media";
  $("mediaPick").classList.toggle("hidden", !media);
  $("mihonPick").classList.toggle("hidden", media);
};
$("load").onclick = load;
$("keep").onclick = () => stage("__keep");
$("next").onclick = () => stage("__next");
$("reject").onclick = () => stage("__reject");
$("finish").onclick = finish;
$("onreject").onchange = () => {
  try { localStorage.setItem(storeKey() + ":onreject", $("onreject").value); } catch (e) {}
  setStatus($("onreject").value === "reject"
    ? "a \u201cNext bucket\u201d click will file into _rejected"
    : "a \u201cNext bucket\u201d click will use the runner-up bucket");
};
$("defaults").onclick = () => {
  const waiting = state.items.filter((item) => !state.staged.some((e) => e.id === keyOf(item)));
  if (!waiting.length) { setStatus("nothing pending to file"); return; }
  waiting.forEach((item) => {
    const target = (item.default && item.default.bucket) || item.bucket;
    state.staged.push({ id: keyOf(item), label: labelOf(item), kind: "bucket",
                        bucket: target, target: target, before: item.bucket, why: "default" });
  });
  noteLocal("used the default for " + waiting.length + " item(s) (not committed)");
  setStatus(waiting.length + " staged under their most likely bucket", "ok");
  saveStaged();
};
$("recheck").onclick = async () => {
  if (state.mode !== "media" || !state.out) {
    setStatus("re-ask works on a sorted folder", "err");
    return;
  }
  const ids = state.selected.size ? [...state.selected] : state.items.map(keyOf);
  if (!ids.length) { setStatus("nothing pending to re-ask about"); return; }
  $("recheck").disabled = true;
  setStatus("asking the model again about " + ids.length + " picture(s)…");
  try {
    const response = await fetch("/api/media/recheck", {
      method: "POST", headers: headers({"Content-Type": "application/json"}),
      body: JSON.stringify({ out: state.out, rules: state.rules || undefined, paths: ids }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
    if (data.items) {
      state.items = data.items;
      state.queue = Object.assign({}, state.queue, data);
      state.queue.items = data.items;
    }
    state.selected.clear();
    noteLocal("re-asked the model about " + (data.asked || 0) + " picture(s) — nothing moved");
    render();
    setStatus("re-asked " + (data.asked || 0) + ", updated " + (data.updated || 0)
      + ", failed " + (data.failed || 0) + (data.model ? " · " + data.model : "")
      + (data.failed ? " — the failed ones kept their previous reading" : ""),
      data.failed ? "err" : "ok");
  } catch (error) {
    setStatus(String(error.message || error), "err");
  } finally {
    $("recheck").disabled = false;
  }
};
$("all").onclick = () => {
  state.items.filter((item) => !state.staged.some((e) => e.id === keyOf(item)))
    .forEach((item) => state.selected.add(keyOf(item)));
  render();
};
$("none").onclick = () => { state.selected.clear(); render(); };
$("unstaged").onclick = () => { state.staged = []; saveStaged(); };
$("filter").oninput = render;
$("pending").onclick = (event) => {
  const chip = event.target.closest(".chip[data-bucket]");
  if (chip) {
    const id = chip.dataset.id, bucket = chip.dataset.bucket;
    state.selected = new Set([id]);
    stage(bucket);
    return;
  }
  const row = event.target.closest(".row");
  if (!row) return;
  const id = row.dataset.id;
  if (event.shiftKey && state.selected.size) {
    const order = state.items.map(keyOf);
    const anchor = order.indexOf([...state.selected][state.selected.size - 1]);
    const here = order.indexOf(id);
    const [from, to] = anchor < here ? [anchor, here] : [here, anchor];
    for (let i = from; i <= to; i += 1) state.selected.add(order[i]);
  } else if (state.selected.has(id) && event.target.type !== "checkbox") {
    state.selected.delete(id);
  } else {
    state.selected.add(id);
  }
  render();
};
$("chips").onclick = (event) => {
  const chip = event.target.closest(".chip[data-dest]");
  if (chip) stage(chip.dataset.dest);
};
$("stagedGroups").onclick = (event) => {
  const item = event.target.closest("[data-unstage]");
  if (item) unstage(item.dataset.unstage);
};
render();
</script></body></html>
"""


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "")


def is_loopback(host):
    host = str(host or "").strip().lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def cmd_serve(args):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import hmac
    import tempfile

    # A slot can move files and rewrite backups: on a public interface it must be
    # authenticated. Refusing loudly beats discovering it from a log line later.
    if not is_loopback(args.host) and not args.token \
            and not getattr(args, "allow_anonymous", False):
        die(f"refusing to serve {args.host} without --token: this slot can move files "
            "and rewrite backups. Set --token '<secret>' (recommended), or pass "
            "--allow-anonymous if that exposure is really intended.")
    if not is_loopback(args.host) and not args.token:
        warn(f"serving {args.host} with no token — anyone who can reach this port can "
             "use the review routes")

    ruleset_holder = {"mihon": None, "media": None}

    def ruleset_now(kind="mihon"):
        path = args.rules if kind == "mihon" else args.media_rules
        current = ruleset_holder[kind]
        if current is None or (path and Path(path).is_file()
                               and Path(path).stat().st_mtime > current[0]):
            loaded = load_rules(path, kind) if path else load_rules(None, kind)
            ruleset_holder[kind] = (time.time(), loaded)
            current = ruleset_holder[kind]
        return current[1]

    base = None
    model = None
    vision = None
    jobs = OrderedDict()          # sorted-backup digest -> sort summary (bounded)

    media_roots = [Path(p).expanduser().resolve() for p in (args.media_root or [])]
    session_dir = Path(args.session_dir).expanduser() if args.session_dir else None
    if session_dir is not None:
        try:
            session_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            warn(f"cannot use --session-dir {session_dir}: {exc}")
            session_dir = None

    def _job_slug(job):
        text = str(job or "")
        if re.fullmatch(r"[A-Za-z0-9._-]{1,96}", text):
            return text
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def mihon_staged(job):
        """Staged Mihon answers on disk, keyed by the sorted-backup digest.

        The job cache dies with the process; a re-sort of the same backup produces the
        same digest, so this is what makes the pane resume after a slot restart.
        """
        if session_dir is None or not job:
            return []
        path = session_dir / f"stage-{_job_slug(job)}.json"
        if not path.is_file():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        staged = payload.get("staged") if isinstance(payload, dict) else None
        return staged if isinstance(staged, list) else []

    def save_mihon_staged(job, staged):
        if session_dir is None or not job:
            return False
        path = session_dir / f"stage-{_job_slug(job)}.json"
        try:
            atomic_write_bytes(path, json.dumps(
                {"job": job, "staged": staged, "updated": now_iso()},
                ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            warn(f"could not save staged Mihon answers: {exc}")
            return False
        return True

    def checked_root(raw):
        """Media routes touch real folders on the operator host; keep them inside
        the roots the operator declared with --media-root."""
        if not media_roots:
            raise SlotError("media review is off: start the slot with "
                            "--media-root <sorted folder>")
        try:
            candidate = Path(str(raw or "")).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise SlotError(f"invalid folder: {exc}") from exc
        for root in media_roots:
            if candidate == root or root in candidate.parents:
                return candidate
        raise SlotError("that folder is outside the roots this slot was started with")

    def slot_media_queue(payload):
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        ruleset = ruleset_now("media")
        if payload.get("rules"):
            ruleset = load_rules(str(payload["rules"]), "media")
        return media_review_queue(root, ruleset)

    def slot_media_stage(payload):
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        staged = payload.get("staged")
        if not isinstance(staged, list):
            raise SlotError("staged must be a JSON array")
        before = (read_session(root) or {}).get("staged") or []
        staged = staged[:2000]
        changes = staged_changes(before, staged)
        write_session(root, staged=staged)
        if changes:
            journal_append(root, "stage", mode="media", staged=len(staged),
                           changes=changes)
        return {"staged": len(staged), "review": changes and "staged" or "unchanged",
                "journal": read_journal(root, limit=50)}

    def slot_media_review(payload):
        root = checked_root(payload.get("out"))
        rows = payload.get("answers")
        if not isinstance(rows, list):
            raise SlotError("answers must be a JSON array")
        on_reject = str(payload.get("on_reject") or "next").lower()
        if on_reject not in ("next", "ask", "reject"):
            raise SlotError("on_reject must be next, ask or reject")
        # The queue argued with this taxonomy, so the commit resolves "next bucket"
        # with the same one — otherwise the pane lies about where a "no" lands.
        ruleset = (load_rules(str(payload["rules"]), "media") if payload.get("rules")
                   else ruleset_now("media"))
        stats = media_apply_answers(
            root, rows, ruleset=ruleset, on_reject=on_reject,
            reject_bucket=payload.get("reject_bucket"),
            dry_run=bool(payload.get("dry_run")),
            rules_path=payload.get("rules"))
        queue = media_review_queue(root, ruleset)
        return {**stats, "remaining": queue["pending"], "session": queue["session"],
                "staged": queue["staged"], "journal": queue["journal"]}

    def slot_media_recheck(payload):
        """Ask the model again about pictures that are still pending (never a move)."""
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        if base is None:
            raise SlotError("no model endpoint: start the slot with --url and keep the "
                            "model loaded, then re-ask")
        paths = payload.get("paths")
        if paths is not None and not isinstance(paths, list):
            raise SlotError("paths must be a JSON array")
        try:
            limit = int(payload.get("limit") or 25)
        except (TypeError, ValueError) as exc:
            raise SlotError("limit must be a number") from exc
        ruleset = (load_rules(str(payload["rules"]), "media") if payload.get("rules")
                   else ruleset_now("media"))
        stats = media_recheck(root, base, paths=paths or None, ruleset=ruleset,
                              model_name=model or "", limit=limit,
                              max_side=getattr(args, "max_side", 1024),
                              retries=getattr(args, "retries", 3))
        queue = media_review_queue(root, ruleset)
        return {**stats, "remaining": queue["pending"], "items": queue["items"],
                "staged": queue["staged"], "journal": queue["journal"]}

    def slot_stage_mihon(payload):
        job = str(payload.get("job") or "").strip()
        staged = payload.get("staged")
        if not isinstance(staged, list):
            raise SlotError("staged must be a JSON array")
        entry = jobs.get(job)
        if entry is None and session_dir is None:
            raise SlotError("unknown job — sort the backup in this slot first, or keep "
                            "the staged list client-side, or run with --session-dir")
        previous = (entry or {}).get("staged") or mihon_staged(job) or []
        staged = staged[:2000]
        if entry is not None:
            entry["staged"] = staged
        saved = save_mihon_staged(job, staged)
        changes = staged_changes(previous, staged)
        if changes and session_dir is not None:
            journal_append(session_dir, "stage", mode="mihon", job=job,
                           staged=len(staged), changes=changes)
        return {"job": job, "staged": len(staged), "saved": saved,
                "journal": read_journal(session_dir, limit=50) if session_dir else []}

    def slot_queue(fields, files, cache):
        """Pending review items for a batch/trade-window UI — never a model call."""
        backup_file = next((path for name, path in files if name == "file"), None) \
            or next((path for _name, path in files), None)
        if backup_file is None:
            raise SlotError("a backup file part is required")
        report_file = next((path for name, path in files if name == "report"), None)
        ruleset = ruleset_now("mihon")
        digest = str(fields.get("job") or "").strip() or \
            hashlib.sha256(backup_file.read_bytes()).hexdigest()
        cached = cache.get(digest) if digest else None
        if cached and cached.get("questions"):
            queue = {"pending": len(cached["questions"]),
                     "staged": cached.get("staged") or [],
                     "review_category": REVIEW_CATEGORY,
                     "reject_bucket": args.reject_bucket or ruleset.default_bucket,
                     "buckets": [b.name for b in ruleset.buckets],
                     "source": "job-cache",
                     "items": cached["questions"]}
        else:
            queue = mihon_review_queue(
                backup_file, ruleset, report_file,
                review_category=fields.get("review_category") or REVIEW_CATEGORY,
                reject_bucket=(fields.get("reject_bucket") or args.reject_bucket
                               or ruleset.default_bucket))
            queue["source"] = "backup"
        if not queue.get("staged"):
            resumed = mihon_staged(digest)
            if resumed:
                queue["staged"] = resumed
                queue["resumed"] = True
        if session_dir is not None:
            queue["journal"] = read_journal(session_dir, limit=50)
            queue["journal_path"] = str(session_dir / REVIEW_JOURNAL)
        return queue

    configured = bool(args.url or os.environ.get("KCPP_URL")
                     or Path("koboldcpp_endpoint.json").is_file()
                     or (SCRIPT_DIR / "koboldcpp_endpoint.json").is_file())
    if configured:
        try:
            base = librarian.resolve_endpoint(
                argparse.Namespace(url=args.url, api_key=args.api_key))
            payload = librarian.http_json(base + "/api/extra/version", include_auth=False)
            model = payload.get("model")
            vision = payload.get("vision")
        except SystemExit:
            base, model, vision = None, None, None
        except Exception as exc:
            warn(f"endpoint probe failed ({exc}); the slot runs rules-only")

    class Handler(BaseHTTPRequestHandler):
        server_version = "LibrarySorter/1.0"

        def log_message(self, fmt, *fmt_args):
            return                     # never log query strings (they may hold the token)

        def _cors(self):
            self.send_header("Vary", "Origin")
            origin = self.headers.get("Origin")
            if not args.cors_origin:
                self.send_header("Access-Control-Allow-Origin", "*")
            elif origin and origin in args.cors_origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers",
                             f"Content-Type, {SLOT_TOKEN_HEADER}, Authorization")
            self.send_header("Access-Control-Expose-Headers",
                             "Content-Disposition, X-Sorter-Buckets, X-Sorter-Review")

        def _authorized(self, query):
            if not args.token:
                return True
            supplied = self.headers.get(SLOT_TOKEN_HEADER, "")
            if not supplied:
                supplied = self.headers.get("Authorization", "")
                if supplied.lower().startswith("bearer "):
                    supplied = supplied[7:]
            if not supplied:
                supplied = parse_qs(query).get("token", [""])[0]
            return hmac.compare_digest(supplied or "", args.token or "")

        def _json(self, status, payload):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def _bytes(self, path, filename, summary, extra=None):
            raw = Path(path).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            for key, value in (extra or {}).items():
                self.send_header(key, str(value))
            self.send_header("X-Sorter-Buckets",
                             ",".join(sorted(summary.get("buckets") or {})))
            self.send_header("X-Sorter-Review", str(summary.get("review", 0)))
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self):
            if not urlparse_module(self.path).path.startswith("/api/"):
                self._json(404, {"error": "not found"})
                return
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _json_body(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise SlotError("invalid Content-Length") from exc
            if length <= 0 or length > 4 * 1024 * 1024:
                raise SlotError("JSON body must be non-empty and at most 4 MiB")
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise SlotError("invalid JSON body") from exc
            if not isinstance(value, dict):
                raise SlotError("JSON body must be an object")
            return value

        def do_GET(self):
            parsed = urlparse_module(self.path)
            if parsed.path.startswith("/api/") and not self._authorized(parsed.query):
                self._json(401, {"error": "missing or invalid token"})
                return
            if parsed.path in ("/api/extra/version", "/api/health"):
                self._json(200, slot_health(base, ruleset_now(), model, vision,
                                            ruleset_now("media"), media_roots))
            elif parsed.path == "/api/rules":
                self._json(200, {"mihon": ruleset_now().spec,
                                 "media": ruleset_now("media").spec})
            elif parsed.path == "/api/models":
                self._json(200, {"endpoint": base or "", "model": model or "",
                                 "vision": bool(vision)})
            elif parsed.path in ("/", "/review"):
                raw = REVIEW_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                self.end_headers()
                self.wfile.write(raw)
            else:
                self._json(404, {"error": "not found"})
        def do_POST(self):
            parsed = urlparse_module(self.path)
            if not parsed.path.startswith("/api/"):
                self._json(404, {"error": "not found"})
                return
            if not self._authorized(parsed.query):
                self._json(401, {"error": "missing or invalid token"})
                return
            work_dir = Path(tempfile.mkdtemp(prefix="sorter-slot-"))
            json_routes = ("/api/media/queue", "/api/media/review", "/api/media/stage",
                           "/api/media/recheck", "/api/review/stage")
            try:
                if parsed.path in json_routes:
                    payload = self._json_body()
                    if parsed.path == "/api/media/queue":
                        self._json(200, slot_media_queue(payload))
                    elif parsed.path == "/api/media/stage":
                        self._json(200, slot_media_stage(payload))
                    elif parsed.path == "/api/media/review":
                        self._json(200, slot_media_review(payload))
                    elif parsed.path == "/api/media/recheck":
                        self._json(200, slot_media_recheck(payload))
                    else:
                        self._json(200, slot_stage_mihon(payload))
                    return
                if parsed.path not in ("/api/sort/mihon", "/api/classify",
                                       "/api/sort/review", "/api/review/queue"):
                    self._json(404, {"error": "not found"})
                    return
                if not self.headers.get("Content-Type", "").lower().startswith(
                        "multipart/form-data"):
                    self._json(400, {"error": "send multipart/form-data"})
                    return
                fields, files = _slot_multipart(self, work_dir,
                                               args.max_upload_mb * 1024 * 1024)
                if parsed.path == "/api/classify":
                    self._json(200, _slot_classify(fields, files, base,
                                                   ruleset_now("media"), work_dir))
                elif parsed.path == "/api/sort/mihon":
                    out_path, summary = _slot_sort_mihon(fields, files, base,
                                                         args.rules, work_dir)
                    if out_path is None:
                        self._json(200, summary)
                    else:
                        digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
                        jobs[digest] = summary
                        while len(jobs) > JOB_CACHE_LIMIT:
                            jobs.popitem(last=False)
                        # X-Sorter-Job lets the caller fetch the review queue later
                        # without ever having to keep or resend the report file.
                        self._bytes(out_path, "sorted.tachibk", summary,
                                    extra={"X-Sorter-Job": digest})
                elif parsed.path == "/api/review/queue":
                    self._json(200, slot_queue(fields, files, jobs))
                else:
                    out_path, summary = _slot_review(fields, files, work_dir,
                                                     args.reject_bucket,
                                                     journal_dir=session_dir)
                    self._bytes(out_path, "reviewed.tachibk", summary)
            except SlotError as exc:
                self._json(400, {"error": str(exc)})
            except ModelError as exc:
                self._json(502, {"error": str(exc)})
            except Exception:
                detail = traceback.format_exc()
                warn("slot request failed:\n" + detail)
                if session_dir is not None:
                    try:
                        with open(session_dir / "slot-errors.log", "a",
                                  encoding="utf-8") as handle:
                            handle.write(f"{now_iso()} {detail}\n")
                    except OSError:
                        pass
                self._json(500, {"error": "internal slot error"})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    port = httpd.server_address[1]
    args.bound_port = port
    info(f"library sorter slot: http://{args.host}:{port}")
    info(f"endpoint: {base or '(none — offline rules only)'}"
         + (f"  model={model}" if model else ""))
    info("health: GET /api/extra/version | sort: POST /api/sort/mihon")
    info("classify: POST /api/classify | review: POST /api/sort/review")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        info("")
        info("slot stopped")
    finally:
        httpd.server_close()


def urlparse_module(path):
    import urllib.parse as _u
    return _u.urlparse(path)


def parse_qs(query):
    import urllib.parse as _u
    return _u.parse_qs(query)


# --------------------------------------------------------------------------- #
# review: one yes/no answer per ambiguous item
# --------------------------------------------------------------------------- #

class Answers:
    """Review answers: ``answer`` is yes/no, ``bucket`` jumps straight to a bucket.

    A "no" is only half an answer — the useful half is *where it belongs*. Rows may
    therefore carry ``bucket`` (or an ``answer`` plus ``bucket``); answering a bucket
    counts as "not this one, that one".
    """

    ALIASES = ("path", "dest", "src", "key", "title", "name")

    def __init__(self, truth=None, buckets=None):
        self.truth = dict(truth or {})
        self.buckets = dict(buckets or {})

    @classmethod
    def from_rows(cls, rows):
        truth, buckets = {}, {}
        expanded = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            # Batch form: one row, many targets — {"bucket": "X", "keys": [k, k, ...]}
            # so a "move all selected to X" click is one object, not N round trips.
            many = row.get("keys") or row.get("items") or row.get("titles")
            if isinstance(many, (list, tuple)) and many:
                for value in many:
                    clone = {k: v for k, v in row.items()
                             if k not in ("keys", "items", "titles")}
                    clone["key"] = value
                    expanded.append(clone)
                continue
            expanded.append(row)
        for row in expanded:
            answer = row.get("answer")
            if isinstance(answer, str):
                answer = answer.strip().lower() in ("y", "yes", "true", "1", "keep")
            bucket = str(row.get("bucket") or "").strip() or None
            if bucket:
                answer = True
            if answer is None and bucket is None:
                continue
            for key in cls.ALIASES:
                value = row.get(key)
                if not value:
                    continue
                for alias in (str(value), Path(str(value)).name):
                    if answer is not None:
                        truth[alias] = bool(answer)
                    if bucket:
                        buckets[alias] = bucket
        return cls(truth, buckets)

    @classmethod
    def from_file(cls, path):
        if not path:
            return cls()
        raw = Path(path).expanduser().read_text(encoding="utf-8").strip()
        if not raw:
            return cls()
        if raw.startswith("["):
            rows = json.loads(raw)
        else:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        return cls.from_rows(rows)

    @staticmethod
    def _lookup(mapping, name, allow_basename=True):
        """Exact key first; the bare filename only when the caller allows it.

        Two buckets can legitimately hold ``IMG_0001.jpg``. Falling back to the
        basename then applies one answer to the wrong picture, which moves a file
        nobody looked at — so ``allow_basename`` is False unless the name is unique
        among the items being reviewed.
        """
        key = str(name)
        if key in mapping:
            return mapping[key]
        if allow_basename:
            base = Path(key).name
            if base in mapping:
                return mapping[base]
        return None

    def answer(self, name, allow_basename=True):
        return self._lookup(self.truth, name, allow_basename)

    def bucket(self, name, allow_basename=True):
        return self._lookup(self.buckets, name, allow_basename)

    def __bool__(self):
        return bool(self.truth or self.buckets)


def load_answers(path):
    """JSON/JSONL answers keyed by path, backup key, title or basename."""
    return Answers.from_file(path)


def _answered(name, answers, args, allow_basename=True):
    value = answers.answer(name, allow_basename) if isinstance(answers, Answers) else None
    if value is not None:
        return value
    if getattr(args, "yes", False):
        return True
    if getattr(args, "no", False):
        return False
    return None


def _wanted_bucket(name, answers, allow_basename=True):
    return answers.bucket(name, allow_basename) if isinstance(answers, Answers) else None


def _ask(question):
    try:
        reply = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return True
    return reply in ("", "y", "yes")


def candidate_buckets(ruleset, decision, probe=None, stem="", limit=4):
    """The next possible buckets for a guess: runner-up readings, then the suggestion.

    Media replies carry *labels* in ``alternatives`` (mapped through the rules engine);
    Mihon replies carry bucket names directly. Both end up as a best-first shortlist so a
    "no" can fall through to the next real bucket instead of a junk pile.
    """
    decision = decision or {}
    meta = decision.get("meta") or {}
    found = []
    seen = {decision.get("bucket")} if decision.get("bucket") else set()
    for alt in meta.get("alternatives") or []:
        if not isinstance(alt, dict):
            continue
        p = _probability(alt.get("p"), 0.0)
        name = str(alt.get("bucket") or alt.get("name") or "").strip()
        bucket = ruleset.bucket_by_name(name) if (ruleset is not None and name) else None
        if bucket is None and ruleset is not None and any(
                alt.get(key) for key in ("subject", "content", "dimension", "nsfw")):
            probe_meta = dict(meta)
            for key in ("subject", "content", "dimension", "nsfw"):
                if alt.get(key):
                    probe_meta[key] = alt[key]
            try:
                bucket, _score = ruleset.match(
                    media_haystack(probe_meta, probe or {}, stem or ""))
            except Exception:
                bucket = None
        if bucket is None or bucket.name in seen:
            continue
        seen.add(bucket.name)
        found.append({"bucket": bucket.name, "p": round(p, 3),
                      "why": "runner-up reading" if name else "next best reading"})
    suggestion = meta.get("suggest_bucket") or meta.get("suggest")
    suggestion = str(suggestion or "").strip()
    if suggestion:
        bucket = ruleset.bucket_by_name(suggestion) if ruleset is not None else None
        name = bucket.name if bucket is not None else suggestion
        if name not in seen:
            seen.add(name)
            found.append({"bucket": name, "p": 0.0, "why": "model suggestion"})
    found.sort(key=lambda item: item["p"], reverse=True)
    return found[:limit] if limit else found


def default_bucket(decision, candidates=None, current=None):
    """The bucket a pending picture is *most likely* in, plus that probability.

    The bucket it already sits in only wins when the reading is at least as strong as
    every alternative; otherwise the top runner-up is the better default. This is what
    a "use the default" click files it as, and what a pending row advertises.
    """
    decision = decision or {}
    current = str(current or decision.get("bucket") or "")
    decided = str(decision.get("bucket") or current)
    confidence = _probability(decision.get("confidence"), None)
    if "rule" in str(decision.get("source") or ""):
        # a rule match reports confidence 1.0, which means "matched", not "certain":
        # the honest number is the model's own, kept in meta.
        confidence = _probability((decision.get("meta") or {}).get("confidence"), None)
    # The confidence belongs to the bucket the reading named, not to wherever the
    # picture happens to sit: a fresh re-ask can decide "Scenes" while it is still
    # parked in Objects, and the default must follow the reading.
    best = decided or current
    best_p = confidence if confidence is not None else 0.0
    for cand in candidates or []:
        p = _probability(cand.get("p"), 0.0)
        if p > best_p + 1e-9:
            best, best_p = str(cand.get("bucket") or ""), p
    return {"bucket": best or current,
            "p": round(best_p, 3) if best_p else None,
            "keep": bool(best) and best == current}


def _choose_bucket(candidates, ruleset, args):
    """Show the runner-ups and let the operator name the right bucket."""
    if not candidates:
        return None
    if getattr(args, "no_prompt", False):
        return candidates[0]["bucket"]
    print()
    print("  other possibilities:")
    for index, item in enumerate(candidates, 1):
        share = f" {item['p']:.2f}" if item.get("p") else ""
        print(f"    {index}. {item['bucket']}{share}  ({item['why']})")
    try:
        reply = input(f"  move to which? [1-{len(candidates)}, a bucket name, "
                      "blank = reject] ").strip()
    except EOFError:
        return None
    if not reply:
        return None
    if reply.isdigit():
        index = int(reply)
        return candidates[index - 1]["bucket"] if 1 <= index <= len(candidates) else None
    if ruleset is not None:
        bucket = ruleset.bucket_by_name(reply)
        if bucket is not None:
            return bucket.name
    return reply                      # a brand-new bucket name is allowed on purpose


def _sidecar_of(path):
    return path.with_name(path.name + ".json")


def _move_file(source, target):
    """Move one file so the destination is never a truncated copy.

    Same device: one rename. Across devices ``shutil.move`` would copy straight into the
    final name, so a power cut leaves a partial picture that looks finished — instead the
    copy goes to ``<name>.part``, is flushed, then renamed into place.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(source), str(target))
        return
    except OSError as exc:
        if getattr(exc, "errno", None) not in (errno.EXDEV, errno.EPERM):
            raise
    temp = target.with_name(target.name + ".part")
    try:
        shutil.copy2(str(source), str(temp))
        with open(temp, "rb") as handle:
            os.fsync(handle.fileno())
        os.replace(str(temp), str(target))
    except OSError:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    source.unlink()


def _move_with_sidecar(source, target):
    """Move a picture and its metadata: metadata first, picture atomically.

    The sidecar lands before the picture, so a picture is never alone in a bucket
    without its reading (the whole point of keeping Mihon/media metadata readable). Any
    interruption leaves either the picture still pending in ``_ambiguous/`` or a
    finished pair in the destination — never a truncated file or an orphan.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = unique_destination(target.parent, target.name)
    sidecar = _sidecar_of(source)
    target_sidecar = _sidecar_of(target)
    blob = None
    if sidecar.is_file():
        try:
            blob = sidecar.read_bytes()
        except OSError as exc:
            warn(f"cannot read {sidecar.name}: {exc}")
    if blob is not None:
        atomic_write_bytes(target_sidecar, blob)
    try:
        _move_file(source, target)
    except OSError:
        if blob is not None:
            try:
                target_sidecar.unlink()
            except OSError:
                pass
        raise
    if sidecar.is_file():
        try:
            sidecar.unlink()
        except OSError as exc:
            warn(f"moved {source.name} but could not remove {sidecar.name}: {exc}")
    return target


def _patch_sidecar(path, answers_entry):
    sidecar = _sidecar_of(path)
    if not sidecar.is_file():
        return
    try:
        payload = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    payload.setdefault("review", {}).update(answers_entry)
    try:
        atomic_write_bytes(sidecar, json.dumps(payload, indent=1,
                                               ensure_ascii=False).encode("utf-8"))
    except OSError:
        pass


def _rewrite_manifest_paths(manifest_path, moves):
    """Point the manifest at the post-review location of every moved file."""
    if not moves:
        return 0
    path = Path(manifest_path)
    if not path.is_file():
        return 0
    lines = []
    changed = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        new_dest = moves.get(row.get("dest"))
        if new_dest:
            row["dest"] = new_dest
            row["review"] = "moved"
            changed += 1
        lines.append(json.dumps(row, ensure_ascii=False))
    if changed:
        atomic_write_bytes(path, ("\n".join(lines) + "\n").encode("utf-8"))
    return changed


def _review_destination(root, bucket_name, slugs):
    """Folder for a re-bucketed picture after a "no" (same slugs as the sort run)."""
    slug = slugs.slug_for(bucket_name) if slugs is not None else slugify(bucket_name)
    return Path(root) / (slug or REJECT_DIR)


@dataclass(frozen=True)
class ReviewOptions:
    """What one review pass needs, without an ``argparse.Namespace`` in the loop.

    The CLI still fills most of it from flags, but the slot builds it explicitly, so
    a new option cannot silently default on one side and differ on the other.
    """

    no_prompt: bool = False
    skip_unanswered: bool = False
    yes: bool = False
    no: bool = False
    dry_run: bool = False
    limit: int = 0
    manifest: str = ""
    reject_bucket: str = ""
    on_reject: str = "next"
    rules: str = ""
    ruleset: object = None          # a preloaded RuleSet wins over `rules`

    @classmethod
    def from_args(cls, args=None):
        def pick(name, default=None):
            return getattr(args, name, default) if args is not None else default
        try:
            limit = int(pick("limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        options = cls(
            no_prompt=bool(pick("no_prompt")),
            skip_unanswered=bool(pick("skip_unanswered")),
            yes=bool(pick("yes")),
            no=bool(pick("no")),
            dry_run=bool(pick("dry_run")),
            limit=limit,
            manifest=str(pick("manifest") or ""),
            reject_bucket=str(pick("reject_bucket") or ""),
            on_reject=str(pick("on_reject") or "next").lower(),
            rules=str(pick("rules") or ""))
        return options.with_ruleset(getattr(args, "ruleset", None))

    def with_ruleset(self, ruleset):
        return replace(self, ruleset=ruleset) if ruleset is not None else self


def review_media(root, answers=None, args=None, options=None):
    """Walk every <bucket>/_ambiguous/ group; one question, then the next bucket or a pick."""
    root = Path(root).expanduser()
    if not root.is_dir():
        die(f"{root} is not a folder — pass the --out directory of a media run")
    answers = answers if isinstance(answers, Answers) else Answers()
    opts = options if isinstance(options, ReviewOptions) else ReviewOptions.from_args(args)
    files = sorted(p for p in root.rglob(f"{REVIEW_DIR}/*") if p.is_file()
                   and not p.name.endswith(".json"))
    stats = {"asked": 0, "kept": 0, "rejected": 0, "moved": 0, "skipped": 0, "dry": 0}
    if not files:
        info(f"nothing to review: no {REVIEW_DIR}/ groups under {root}")
        return stats
    # The built-in media taxonomy unless a custom rules file is given, so a "no"
    # resolves to a real next bucket instead of a junk drawer.
    ruleset = opts.ruleset if opts.ruleset is not None else load_rules(opts.rules or None, "media")
    reject_dir = root / (opts.reject_bucket or REJECT_DIR)
    answers_log = root / REVIEW_MANIFEST
    on_reject = (opts.on_reject or "next").lower()
    slugs = SlugRegistry()
    moves = {}
    decisions = []
    manifest_path = Path(opts.manifest) if opts.manifest else root / MANIFEST_NAME
    limit = opts.limit or 0
    # A bare filename only answers a picture when no other pending picture shares it.
    name_counts = Counter(p.name for p in files)
    for path in files:
        if limit and stats["asked"] >= limit:
            break
        bucket_dir = path.parent.parent
        bucket = bucket_dir.name
        decision = {"bucket": bucket}
        probe = {}
        sidecar = _sidecar_of(path)
        if sidecar.is_file():
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
                decision = payload.get("decision") or decision
                probe = payload.get("probe") or {}
            except (OSError, json.JSONDecodeError):
                pass
        stem = path.stem.replace("_", " ")
        candidates = candidate_buckets(ruleset, decision, probe, stem)
        question = review_question(decision)
        unique_name = name_counts[path.name] == 1
        answer = _answered(str(path), answers, opts, allow_basename=unique_name)
        if answer is None and opts.skip_unanswered:
            # A human reviewed *some* items and pressed Finish: the rest are still
            # questions, not decisions. Leave them parked so the pane can resume.
            stats["unasked"] = stats.get("unasked", 0) + 1
            continue
        if answer is None and opts.no_prompt:
            answer = True                      # unattended: keep, and say so
            stats["unanswered"] = stats.get("unanswered", 0) + 1
        if answer is None:
            if not opts.dry_run:
                print(f"\n{path.relative_to(root)}")
                evidence = (decision.get("meta") or {}).get("evidence") or decision.get("why")
                if evidence:
                    print(f"  evidence: {str(evidence)[:160]}")
            answer = _ask(question)

        target_bucket = _wanted_bucket(str(path), answers, allow_basename=unique_name)
        if answer and target_bucket is None:
            target = bucket_dir / path.name          # yes: promote in place
        else:
            if target_bucket is None:
                target_bucket = None
                if answer is False:
                    if on_reject == "reject":
                        target_bucket = reject_dir.name
                    elif on_reject == "ask" and not opts.no_prompt:
                        target_bucket = _choose_bucket(candidates, ruleset, opts)
                    if not target_bucket and on_reject != "reject":
                        target_bucket = (candidates[0]["bucket"]
                                         if candidates else reject_dir.name)
            if not target_bucket:
                target_bucket = reject_dir.name
            target = _review_destination(root, target_bucket, slugs) / path.name
        stats["asked"] += 1
        if opts.dry_run:
            stats["dry"] += 1
            verdict = ("keep" if (answer and target_bucket is None)
                       else f"-> {target.parent.name}/")
            extra = ""
            if candidates and not answer:
                extra = "  (next: " + ", ".join(c["bucket"] for c in candidates[:3]) + ")"
            info(f"{path.relative_to(root)}: {question} {verdict}{extra}")
            continue
        try:
            final = _move_with_sidecar(path, target)
        except OSError as exc:
            warn(f"could not move {path.name}: {exc}")
            stats["skipped"] += 1
            continue
        moves[str(path)] = str(final)
        kept = bool(answer) and target_bucket is None
        decisions.append({"id": str(path), "name": path.name, "from": bucket,
                          "to": None if kept else final.parent.name})
        stats["kept" if kept else "rejected"] += 1
        if not kept:
            stats["moved"] += 1
        _patch_sidecar(final, {"answer": answer, "question": question,
                               "bucket": final.parent.name, "at": now_iso()})
        with open(answers_log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": str(path), "dest": str(final),
                                     "bucket": final.parent.name, "answer": answer,
                                     "question": question,
                                     "candidates": [c["bucket"] for c in candidates],
                                     "at": now_iso()},
                                    ensure_ascii=False) + "\n")
    changed = _rewrite_manifest_paths(manifest_path, moves)
    if opts.dry_run:
        journal_append(root, "commit", mode="media", dry=True,
                       asked=stats["asked"], changes=decisions)
    else:
        journal_append(root, "commit", mode="media",
                       asked=stats["asked"], kept=stats["kept"],
                       moved=stats["moved"], rejected=stats["rejected"],
                       skipped=stats["skipped"], changes=decisions)
    if not opts.dry_run:
        info("")
        rejected = (f", {stats['moved']} re-bucketed" if stats["moved"] else "")
        info(f"review: {stats['kept']} kept{rejected}, {stats['skipped']} error(s)"
             + (f", {changed} manifest line(s) updated" if changed else ""))
        if stats["kept"] or stats["moved"]:
            info(f"answers: {answers_log}")
    return stats


def review_mihon(backup, answers=None, args=None):
    """One question per entry in the review category; a "no" moves it to the next bucket."""
    review_name = getattr(args, "review_category", None) or REVIEW_CATEGORY
    reject_name = (getattr(args, "reject_bucket", None)
                   or (getattr(args, "default_bucket", None) or "Unsorted"))
    on_reject = (getattr(args, "on_reject", None) or "next").lower()
    answers = answers if isinstance(answers, Answers) else Answers()
    ruleset = load_rules(getattr(args, "rules", None), "mihon")
    loaded, container = load_backup(backup)
    review_order = next((c.order for c in loaded.categories
                         if norm_text(c.name) == norm_text(review_name)), None)
    stats = {"asked": 0, "kept": 0, "rejected": 0, "moved": 0, "dry": 0}
    if review_order is None:
        info(f"nothing to review: no {review_name!r} category in {backup}")
        return stats
    names_by_order = {c.order: c.name for c in loaded.categories}
    # The sort report says which category the run added and what the alternatives were.
    added_by_run, rows_by_title = {}, {}
    report_path = Path(backup).with_name(Path(backup).name + ".report.jsonl")
    if report_path.is_file():
        for line in report_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            order = row.get("category_order")
            if row.get("title") and isinstance(order, int):
                added_by_run[str(row["title"])] = order
            if row.get("title"):
                rows_by_title[str(row["title"])] = row
    pending = [m for m in loaded.mangas if review_order in m.categories]
    if not pending:
        info(f"nothing to review: no entry is in {review_name!r}")
        return stats
    categories = list(loaded.categories)
    order_by_name = {norm_text(c.name): c.order for c in categories}
    next_order = max([c.order for c in categories], default=0) + 1

    def order_for(name):
        nonlocal next_order
        key = norm_text(name)
        if key in order_by_name:
            return order_by_name[key]
        categories.append(MihonCategory(_xml_text(name)[:60] or reject_name, next_order))
        order_by_name[key] = next_order
        next_order += 1
        return order_by_name[key]

    limit = getattr(args, "limit", None) or 0
    rewritten = []
    decisions = []
    pending_set = {id(manga) for manga in pending}
    for manga in loaded.mangas:
        if id(manga) not in pending_set or (limit and stats["asked"] >= limit):
            rewritten.append(manga)
            continue
        row = rows_by_title.get(manga.title) or {}
        decided_orders = {o for o in manga.categories if o != review_order}
        if manga.title in added_by_run:
            decided_orders = {added_by_run[manga.title]}
        decided = [names_by_order.get(o, "?") for o in sorted(decided_orders)]
        decision = dict(row) if row else {"bucket": decided[0] if decided else reject_name}
        candidates = candidate_buckets(ruleset, decision)
        question = review_question(decision)
        answer = _answered(manga.title, answers, args)
        if answer is None and getattr(args, "no_prompt", False):
            answer = True
            stats["unanswered"] = stats.get("unanswered", 0) + 1
        if answer is None:
            print(f"\n{manga.title}")
            if manga.genres:
                print(f"  genres: {', '.join(manga.genres[:6])}")
            answer = _ask(question)

        target_name = _wanted_bucket(manga.title, answers)
        if answer and target_name is None:
            target_name = decided[0] if decided else reject_name   # yes: keep the guess
        elif target_name is None:
            if on_reject == "reject":
                target_name = reject_name
            elif on_reject == "ask" and not getattr(args, "no_prompt", False):
                target_name = _choose_bucket(candidates, ruleset, args)
            if not target_name:
                target_name = candidates[0]["bucket"] if candidates else reject_name
        stats["asked"] += 1
        kept = bool(answer) and _wanted_bucket(manga.title, answers) is None
        stats["kept" if kept else "rejected"] += 1
        if not kept and norm_text(target_name) != norm_text(decided[0] if decided else ""):
            stats["moved"] += 1
        decisions.append({"title": manga.title, "bucket": decided[0] if decided else "",
                          "answer": answer, "question": question,
                          "moved_to": target_name,
                          "candidates": [c["bucket"] for c in candidates]})
        keep = set(manga.categories) - {review_order}
        if not kept:
            keep = (keep - decided_orders) | {order_for(target_name)}
        rewritten.append(manga.with_categories(keep))
    if getattr(args, "dry_run", False):
        for row in decisions:
            verdict = ("keep" if row["answer"] and row["moved_to"] == row["bucket"]
                       else f"-> {row['moved_to']}")
            extra = ("  (next: " + ", ".join(row["candidates"][:3]) + ")"
                     if row["candidates"] and not row["answer"] else "")
            info(f"{row['title']}: {row['question']} {verdict}{extra}")
        return stats
    loaded.replace_mangas(rewritten)
    out_path = Path(args.out).expanduser() if getattr(args, "out", None) else \
        Path(backup).with_name(Path(backup).stem + ".reviewed.tachibk")
    proto = loaded.encode(categories)
    try:
        check = MihonBackup(proto)
    except ValueError as exc:
        die(f"reviewed backup failed to parse ({exc}); nothing was written")
    if len(check.mangas) != len(loaded.mangas):
        die("reviewed backup lost manga entries; nothing was written")
    atomic_write_bytes(out_path, wrap_backup(proto, container))
    info("")
    info(f"review: {stats['kept']} kept, {stats['rejected']} answered \"no\""
         f" ({stats['moved']} moved to another category)")
    info(f"wrote {out_path}  ({out_path.stat().st_size / 1024:.0f} KB, {container})")
    log_path = out_path.with_name(out_path.name + ".review.jsonl")
    write_jsonl(log_path, decisions)
    info(f"answers: {log_path}")
    return stats


def mihon_review_queue(backup, ruleset=None, report_path=None,
                       review_category=None, reject_bucket=None):
    """Everything a batch/trade-window UI needs about the pending guesses.

    Works from the sorted backup alone (bucket + question); when the sort report is
    available it also carries the runner-up `candidates` per entry, so a UI never has to
    ask the model (or the sorter) again to draw the destination chips.
    """
    review_name = review_category or REVIEW_CATEGORY
    loaded, _container = load_backup(backup)
    review_order = next((c.order for c in loaded.categories
                         if norm_text(c.name) == norm_text(review_name)), None)
    names_by_order = {c.order: c.name for c in loaded.categories}
    rows = {}
    if report_path and Path(report_path).is_file():
        for line in Path(report_path).read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("title"):
                rows[str(row["title"])] = row
    items = []
    if review_order is not None:
        for manga in loaded.mangas:
            if review_order not in manga.categories:
                continue
            row = rows.get(manga.title) or {}
            added = row.get("category_order")
            decided = ([names_by_order.get(added, "?")] if isinstance(added, int)
                       else [names_by_order.get(o, "?") for o in sorted(manga.categories)
                             if o != review_order])
            decision = row or {"bucket": decided[0] if decided else ""}
            candidates = row.get("candidates")
            if not candidates:
                candidates = candidate_buckets(ruleset, decision)
            items.append({
                "key": row.get("key") or f"{manga.title}",
                "title": manga.title,
                "genres": manga.genres[:8],
                "bucket": decided[0] if decided else "",
                "question": row.get("question") or review_question(decision),
                "confidence": row.get("confidence"),
                "candidates": candidates,
                "default": default_bucket(decision, candidates,
                                          decided[0] if decided else ""),
                "model": str(row.get("model") or ""),
            })
    return {
        "pending": len(items),
        "review_category": review_name,
        "reject_bucket": reject_bucket or "Unsorted",
        "buckets": [b.name for b in (ruleset.buckets if ruleset is not None else [])],
        "items": items,
    }


REVIEW_SESSION = "review-session.json"
_SESSION_LOCK = threading.Lock()      # the snapshot is read-modify-write


def _session_path(root):
    return Path(root) / REVIEW_SESSION


def read_session(root):
    """Last staged/committed actions for a review folder (crash resume).

    The snapshot is a cache: if it is missing, unreadable, or simply does not carry a
    ``staged`` list (an older run, or a crash between the journal write and the
    rename), the staged list is replayed from ``review-journal.jsonl`` instead.
    """
    path = _session_path(root)
    payload = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            payload = loaded
    if "staged" not in payload:
        rebuilt = replay_staged(root)
        if rebuilt:
            payload["staged"] = rebuilt
            payload["replayed"] = True
    return payload


def write_session(root, staged=None, committed=None):
    """Merge into the session snapshot under a lock (two tabs can stage at once)."""
    with _SESSION_LOCK:
        payload = read_session(root)
        if staged is not None:
            payload["staged"] = staged
        if committed is not None:
            merged = list(payload.get("committed") or []) + list(committed)
            payload["committed"] = merged[-500:]
        payload["updated"] = now_iso()
        try:
            atomic_write_bytes(_session_path(root),
                               json.dumps(payload, indent=1,
                                          ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            warn(f"could not save the review session: {exc}")
        return payload


REVIEW_JOURNAL = "review-journal.jsonl"
JOURNAL_ROTATED = "review-journal.1.jsonl"
JOURNAL_MAX_BYTES = 4 * 1024 * 1024


def _journal_path(root):
    return Path(root) / REVIEW_JOURNAL


def journal_append(root, event, **fields):
    """Append-only record of the *whole* manual pass, staged or committed.

    A snapshot says where things stand now; this says how they got there, which is
    what a person needs after an interruption ("what did I already decide?"). The
    file is plain JSON lines so `tail -f` is a valid way to watch a review.
    """
    record = {"t": now_iso(), "event": str(event)}
    for key, value in fields.items():
        if value in (None, "", [], {}):
            continue
        record[key] = value
    path = _journal_path(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > JOURNAL_MAX_BYTES:
                path.replace(path.with_name(JOURNAL_ROTATED))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        warn(f"could not append to the review journal: {exc}")
        return None
    return record


def read_journal(root, limit=200):
    """The last ``limit`` journal records, oldest first; bad lines are skipped."""
    path = _journal_path(root)
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records = []
    for line in lines[-max(1, int(limit or 1)):]:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _entry_id(entry):
    if isinstance(entry, dict):
        return str(entry.get("id") or entry.get("key") or entry.get("path")
                   or entry.get("name") or entry.get("title") or "")
    return str(entry or "")


def staged_changes(before, after):
    """Only what a stage/unstage click actually changed, so the journal stays readable."""
    was = {_entry_id(e): (e.get("bucket") if isinstance(e, dict) else None)
           for e in (before or [])}
    now = {_entry_id(e): (e.get("bucket") if isinstance(e, dict) else None)
           for e in (after or [])}
    changes = []
    for key, bucket in now.items():
        if key and was.get(key) != bucket:
            changes.append({"id": key, "from": was.get(key), "to": bucket})
    for key, bucket in was.items():
        if key and key not in now:
            changes.append({"id": key, "from": bucket, "to": None})
    return changes


def replay_staged(root):
    """Rebuild the staged list from the journal alone — the snapshot is just a cache."""
    staged = {}
    for record in read_journal(root, limit=JOURNAL_MAX_BYTES):
        event = record.get("event")
        if event in ("stage", "unstage"):
            for change in record.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                key = str(change.get("id") or "")
                if not key:
                    continue
                if change.get("to"):
                    staged[key] = change["to"]
                else:
                    staged.pop(key, None)
        elif event == "commit" and not record.get("dry"):
            for change in record.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                key = str(change.get("id") or "")
                name = str(change.get("name") or (Path(key).name if key else ""))
                # staged ids are whatever the client sent (usually the full path);
                # a commit knows the path *and* the file name, so match on either.
                for staged_key in [k for k in staged
                                   if k == key or (name and Path(k).name == name)]:
                    staged.pop(staged_key, None)
    return [{"id": key, "bucket": bucket} for key, bucket in staged.items()]


def media_review_queue(out_dir, ruleset=None):
    """Pending pictures for a two-pane review screen — bucket to bucket, no model call."""
    root = Path(out_dir).expanduser()
    if not root.is_dir():
        raise SlotError(f"{root} is not a folder")
    items = []
    for path in sorted(p for p in root.rglob(f"{REVIEW_DIR}/*")
                       if p.is_file() and not p.name.endswith(".json")):
        payload = {}
        sidecar = _sidecar_of(path)
        if sidecar.is_file():
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = {}
        decision = payload.get("decision") or {"bucket": path.parent.parent.name}
        probe = payload.get("probe") or {}
        bucket = path.parent.parent.name
        candidates = candidate_buckets(ruleset, decision, probe,
                                       path.stem.replace("_", " "))
        recheck = payload.get("recheck") or {}
        items.append({
            "path": str(path),
            "name": path.name,
            "bucket": bucket,
            "question": review_question(decision),
            "evidence": str((decision.get("meta") or {}).get("evidence")
                            or decision.get("why") or "")[:200],
            "confidence": decision.get("confidence"),
            "candidates": candidates,
            # Where it would go on "use the default", and who said so.
            "default": default_bucket(decision, candidates, bucket),
            "model": str(payload.get("model") or ""),
            "passes": int(recheck.get("passes") or 0),
            "rechecked_at": payload.get("rechecked_at"),
        })
    session = read_session(root)
    return {
        "root": str(root),
        "pending": len(items),
        "buckets": [b.name for b in (ruleset.buckets if ruleset is not None else [])],
        "reject_bucket": REJECT_DIR,
        "items": items,
        "staged": session.get("staged") or [],
        "resumed": bool(session.get("replayed")),
        "committed": len(session.get("committed") or []),
        "session": str(_session_path(root)),
        "journal": read_journal(root, limit=50),
        "journal_path": str(_journal_path(root)),
    }


def media_recheck(out_dir, base, paths=None, ruleset=None, model_name="", limit=25,
                  **model_kwargs):
    """Ask the model again about pictures that are still pending.

    Nothing moves: the reading, the shortlist and the model name are refreshed, so the
    next pass argues with the model's latest answer instead of a stale one. ``paths``
    selects specific pictures (full path or a unique filename); the rest are left
    alone, which is what keeps a re-ask from turning into a re-sort.
    """
    root = Path(out_dir).expanduser()
    if not root.is_dir():
        raise SlotError(f"{root} is not a folder")
    ruleset = ruleset if ruleset is not None else load_rules(None, "media")
    files = sorted(p for p in root.rglob(f"{REVIEW_DIR}/*") if p.is_file()
                   and not p.name.endswith(".json"))
    wanted = [str(item) for item in (paths or []) if str(item).strip()]
    if wanted:
        exact = set(wanted)
        names = Counter(Path(item).name for item in wanted)
        files = [p for p in files
                 if str(p) in exact or (names[Path(p).name] == 1
                                        and Path(p).name in set(names))]
    files = files[:max(1, int(limit or 25))]
    stats = {"asked": 0, "updated": 0, "failed": 0, "model": model_name or "",
             "items": []}
    changes = []
    for path in files:
        sidecar = _sidecar_of(path)
        payload = {}
        if sidecar.is_file():
            try:
                loaded = json.loads(sidecar.read_text(encoding="utf-8"))
                payload = loaded if isinstance(loaded, dict) else {}
            except (OSError, json.JSONDecodeError):
                payload = {}
        decision = payload.get("decision") or {"bucket": path.parent.parent.name}
        probe = payload.get("probe") or {}
        stats["asked"] += 1
        try:
            opinion = second_opinion(base, path, ruleset, None, **model_kwargs)
        except ModelError as exc:
            stats["failed"] += 1
            warn(f"re-ask failed for {path.name}: {exc}")
            continue
        if not opinion:
            stats["failed"] += 1
            continue
        fresh = merge_second_opinion(decision, opinion, ruleset, path, probe)
        payload["decision"] = fresh
        payload["model"] = model_name or payload.get("model") or ""
        stats["model"] = stats["model"] or str(payload["model"] or "")
        counter = payload.get("recheck") if isinstance(payload.get("recheck"), dict) else {}
        counter["passes"] = int(counter.get("passes") or 0) + 1
        counter["at"] = now_iso()
        counter["from_bucket"] = decision.get("bucket")
        payload["recheck"] = counter
        payload["rechecked_at"] = now_iso()
        try:
            atomic_write_bytes(sidecar, json.dumps(payload, indent=1,
                                                   ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            warn(f"could not save the new reading for {path.name}: {exc}")
            stats["failed"] += 1
            continue
        stats["updated"] += 1
        stats["items"].append({"path": str(path), "name": path.name,
                               "bucket": fresh.get("bucket"),
                               "confidence": fresh.get("confidence")})
        changes.append({"id": str(path), "name": path.name,
                        "from": decision.get("bucket"), "to": fresh.get("bucket")})
    if changes:
        journal_append(root, "recheck", mode="media", model=stats["model"],
                       changes=changes)
    return stats


def media_apply_answers(out_dir, rows, options=None, ruleset=None, on_reject="next",
                        reject_bucket=None, dry_run=False, rules_path=None):
    """Apply a staged batch: one call, the same engine the CLI uses.

    ``ruleset`` is the taxonomy the *queue* argued with (`--media-rules`, or the
    folder's own rules); passing it here is what keeps "next bucket" meaning the
    same thing on both sides of the pane.
    """
    root = Path(out_dir).expanduser()
    answers = Answers.from_rows(rows)
    opts = options if isinstance(options, ReviewOptions) else ReviewOptions(
        no_prompt=True, skip_unanswered=True, dry_run=dry_run,
        reject_bucket=str(reject_bucket or ""), on_reject=on_reject,
        rules=str(rules_path or ""), ruleset=ruleset)
    before = (read_session(root) or {}).get("staged") or []
    stats = review_media(root, answers, options=opts)
    if not dry_run:
        committed = [{"key": key, "bucket": value}
                     for key, value in (answers.truth or {}).items()]
        answered = set()
        for key in (answers.truth or {}):
            answered.add(str(key))
            answered.add(Path(str(key)).name)
        # Only what this commit answered leaves the pane; anything staged for a
        # later pass stays staged (a Finish can be narrower than the selection).
        left = [entry for entry in before
                if _entry_id(entry) not in answered
                and Path(_entry_id(entry)).name not in answered]
        write_session(root, staged=left, committed=committed)
        unasked = int(stats.get("unasked") or 0)
        if unasked or left:
            # "Still a question, filed under its most likely bucket" belongs in the
            # log too, otherwise the work looks unfinished with no explanation.
            journal_append(root, "defer", mode="media", count=unasked,
                           changes=[{"id": _entry_id(entry), "to": entry.get("bucket")}
                                    for entry in left if isinstance(entry, dict)])
    return stats


def cmd_review(args):
    """`--out` alone = a media run; `--backup` (+ optional `--out` file) = Mihon."""
    answers = load_answers(args.answers)
    if args.backup:
        review_mihon(args.backup, answers, args)
    elif args.out:
        review_media(args.out, answers, args)
    else:
        die("pass --out (a media run folder) or --backup (a sorted Mihon backup)")


# --------------------------------------------------------------------------- #
# suggest / init-rules
# --------------------------------------------------------------------------- #

def cmd_suggest(args):
    """Propose a starter taxonomy from data you already have (offline, no model)."""
    counter = Counter()
    kind = "media"
    if args.backup:
        backup, _container = load_backup(args.backup)
        kind = "mihon"
        for manga in backup.mangas:
            genres = manga.genres
            if not genres:
                counter["(no genre)"] += 1
            for genre in genres:
                counter[genre.strip().lower()] += 1
    elif args.report:
        for line in Path(args.report).expanduser().read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            meta = row.get("meta") or {}
            for tag in meta.get("tags") or []:
                counter[str(tag).lower()] += 1
            for key in ("subject", "content", "dimension", "nsfw"):
                if meta.get(key):
                    counter[f"{key}:{meta[key]}"] += 1
    else:
        die("suggest needs --backup FILE (Mihon) or --report FILE (media run)")
    if not counter:
        die("nothing to suggest from — does the backup carry genres / the report tags?")

    top = counter.most_common(max(1, args.top))
    info(f"top {len(top)} terms in your library:\n")
    for name, count in top:
        info(f"  {count:>6}  {name}")

    proposed = []
    for name, count in top:
        if count < args.min_items or name.startswith("("):
            continue
        if kind == "mihon":
            entry = {"name": name.title(), "priority": count,
                     "any": {"genre": [name]},
                     "description": f"suggested from {count} item(s)"}
        elif ":" in name:
            namespace, value = name.split(":", 1)
            entry = {"name": f"{namespace.title()} {value.replace('_', ' ').title()}",
                     "priority": count, "any": {namespace: [value.replace("_", " ")]},
                     "description": f"suggested from {count} image(s)"}
        else:
            entry = {"name": name.title(), "priority": count,
                     "any": {"tag": [name]},
                     "description": f"suggested from {count} image(s)"}
        proposed.append(entry)
        if len(proposed) >= args.max_buckets:
            break

    spec = default_rules(kind)
    seen = {norm_text(b["name"]) for b in spec["buckets"]}
    merged = []
    for entry in proposed:
        if norm_text(entry["name"]) in seen:
            continue
        seen.add(norm_text(entry["name"]))
        merged.append(entry)
    spec["buckets"] = merged + spec["buckets"]
    payload = json.dumps(spec, indent=2, ensure_ascii=False)
    if args.out:
        target = Path(args.out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload + "\n", encoding="utf-8")
        info(f"\nrules written: {target} — trim the bucket names/terms, then run the sorter")
    else:
        info("\nsuggested rules (copy into a rules.json):\n")
        print(payload)


def cmd_init_rules(args):
    spec = default_rules(args.kind)
    payload = json.dumps(spec, indent=2, ensure_ascii=False)
    target = Path(args.out).expanduser()
    if target.exists() and not args.force:
        die(f"{target} already exists (use --force to overwrite)")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(payload + "\n", encoding="utf-8")
    info(f"wrote {target} ({args.kind} starter rules, {len(spec['buckets'])} buckets)")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _common(parser):
    parser.add_argument("--url", help="KoboldCpp endpoint base URL (or $KCPP_URL / "
                                       "koboldcpp_endpoint.json)")
    parser.add_argument("--api-key", dest="api_key", help="Bearer token (Colab ApiPassword)")
    parser.add_argument("--rules", help="rules JSON (default: built-in starter taxonomy)")
    parser.add_argument("--mode", choices=MODEL_MODES, default=None,
                        help="offline = rules only; metadata = text-only model; "
                             "auto = metadata then cover/image (default); "
                             "thumbnail = images directly after rules")
    parser.add_argument("--batch", type=int, default=4, help="items per model request (4)")
    parser.add_argument("--limit", type=int, default=0, help="only handle the first N items")
    parser.add_argument("--think", action="store_true", help="enable model thinking (slower)")
    parser.add_argument("--resize", action="store_true",
                        help="downscale images to <=448px JPEG before upload (needs Pillow)")
    parser.add_argument("--max-side", type=int, default=1024,
                        help="downscale an upload whose longest side exceeds N px "
                             "(default 1024, 0 = never; needs Pillow)")
    parser.add_argument("--escalate", dest="escalate", action="store_true", default=True,
                        help="re-ask ambiguous items as a ranked shortlist (default on)")
    parser.add_argument("--no-escalate", dest="escalate", action="store_false",
                        help="skip the second-opinion pass (fewer model calls)")
    parser.add_argument("--retries", type=int, default=1, help="retries per failed call")
    parser.add_argument("--max-errors", type=int, default=15,
                        help="consecutive model failures before falling back to offline")
    parser.add_argument("--require-abliterated", action="store_true",
                        help="refuse to run when the endpoint model is not abliterated")
    parser.add_argument("--cache",
                        help="decision cache path (default: mihon = <out>.cache.jsonl, "
                             "media = <out>/sort-cache.jsonl)")
    parser.add_argument("--dry-run", action="store_true", help="classify but write nothing")
    parser.add_argument("--force", action="store_true", help="ignore caches, re-decide")
    parser.add_argument("--auto", action="store_true",
                        help="never ask: auto-accept new buckets above the threshold")
    parser.add_argument("--confirm", action="store_true",
                        help="ask once about suggested new buckets")
    parser.add_argument("--accept-suggestions", action="store_true",
                        help="unattended runs only: accept suggestions above threshold")
    parser.add_argument("--accept-min", type=int, default=None,
                        help="items required to auto-accept a suggested bucket")


def build_parser():
    """The full CLI, also reused by the HTTP slot so defaults never drift."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    mihon = sub.add_parser("mihon", help="sort a Mihon/Tachiyomi .tachibk backup into categories")
    _common(mihon)
    mihon.add_argument("--backup", required=True, help="input .tachibk / .proto / .proto.gz")
    mihon.add_argument("--out", help="output backup (default: <backup>.sorted.tachibk)")
    mihon.add_argument("--report", help="JSONL audit trail (default: <out>.report.jsonl)")
    mihon.add_argument("--thumb-cache", help="where downloaded covers are cached")
    mihon.add_argument("--no-download", action="store_true",
                       help="never fetch covers; metadata-only guessing")
    mihon.add_argument("--local-root", help="Mihon Local Source folder — also write ComicInfo.xml")
    mihon.add_argument("--no-comicinfo", action="store_true",
                       help="do not touch ComicInfo.xml even with --local-root")
    mihon.add_argument("--review-category", default=REVIEW_CATEGORY,
                       help=f"category that collects guessed buckets (default: {REVIEW_CATEGORY!r};"
                            " empty string disables it)")
    mihon.add_argument("--all-entries", action="store_true",
                       help="also sort backed-up entries that are not in the library")
    mihon.set_defaults(func=cmd_mihon)

    media = sub.add_parser("media", help="sort a folder of pictures into out/<bucket>/")
    _common(media)
    media.add_argument("--input", required=True, help="folder (or single image) to sort")
    media.add_argument("--out", required=True, help="output root")
    media.add_argument("--layout", choices=("flat", "tree"), default="flat",
                       help="flat = out/<bucket>/; tree = out/<bucket>/<dimension>/")
    media.add_argument("--move", action="store_true", help="move instead of copy")
    media.add_argument("--link", action="store_true", help="hardlink (copy across filesystems)")
    media.add_argument("--no-recursive", action="store_true", help="only the top level")
    media.add_argument("--ext", help="comma separated extensions, e.g. jpg,png,webp")
    media.add_argument("--sidecar", action="store_true", default=True,
                       help="write <file>.json next to each sorted copy (default on)")
    media.add_argument("--no-sidecar", dest="sidecar", action="store_false")
    media.add_argument("--manifest", help=f"manifest path (default: <out>/{MANIFEST_NAME})")
    media.add_argument("--report", help=f"report path (default: <out>/{REPORT_NAME})")
    media.set_defaults(func=cmd_media)

    serve = sub.add_parser(
        "serve", help="run the nh-dw HTTP slot (sort/review/classify) on port 5013")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=5013)
    serve.add_argument("--token", default="", help="require this token on every /api/ call")
    serve.add_argument("--allow-anonymous", action="store_true",
                       help="permit binding a non-loopback --host with no --token "
                            "(off by default: the slot can move files)")
    serve.add_argument("--rules", help="Mihon rules JSON the slot sorts with (reloaded on change)")
    serve.add_argument("--media-rules",
                       help="rules JSON for /api/classify (default: built-in media taxonomy)")
    serve.add_argument("--media-root", action="append", default=None, metavar="DIR",
                       help="allow the media review routes (two-pane batching over a sorted "
                            "folder) only inside this directory; repeatable. Off by default.")
    serve.add_argument("--session-dir", metavar="DIR",
                       help="where the slot keeps resumable Mihon review state "
                            "(review-journal.jsonl + stage-<job>.json); without it only "
                            "the browser copy survives a restart")
    serve.add_argument("--url", help="KoboldCpp endpoint for classify/sort (default: probe)")
    serve.add_argument("--api-key", help="Bearer token for the endpoint")
    serve.add_argument("--max-upload-mb", type=int, default=256)
    serve.add_argument("--reject-bucket", default=None,
                       help="where a 'no' answer sends a Mihon entry (default: Unsorted)")
    serve.add_argument("--cors-origin", action="append", default=None,
                       help="exact allowed browser origin (repeatable; default: *)")
    serve.set_defaults(func=cmd_serve, no_prompt=True)

    review = sub.add_parser("review",
                            help="ask one yes/no question per ambiguous item (media or Mihon)")
    review.add_argument("--out", help="media run output folder (walks every _ambiguous/ group)")
    review.add_argument("--backup", help="sorted Mihon backup to review")
    review.add_argument("--answers", help="JSONL answers: {path|title, answer: true/false}")
    review.add_argument("--yes", action="store_true", help="accept every guess (no prompting)")
    review.add_argument("--no", action="store_true", help="reject every guess (no prompting)")
    review.add_argument("--on-reject", choices=("next", "ask", "reject"), default="next",
                        help="on 'no': next = fall through to the runner-up bucket (default); "
                             "ask = show the candidates and let you pick; reject = park it")
    review.add_argument("--reject-bucket",
                        help=f"last-resort bucket/dir when no runner-up exists (default: {REJECT_DIR}/)")
    review.add_argument("--rules",
                        help="rules JSON used to resolve a 'no' to the next bucket "
                             "(default: the built-in taxonomy for the kind being reviewed)")
    review.add_argument("--review-category", default=REVIEW_CATEGORY,
                        help=f"Mihon review category (default: {REVIEW_CATEGORY!r})")
    review.add_argument("--limit", type=int, help="answer at most N questions this pass")
    review.add_argument("--manifest", help=f"media manifest to update (default: <out>/{MANIFEST_NAME})")
    review.add_argument("--dry-run", action="store_true", help="print the questions, move nothing")
    review.set_defaults(func=cmd_review, url=None, api_key=None, default_bucket=None)

    suggest = sub.add_parser("suggest", help="propose buckets from an existing library or report")
    suggest.add_argument("--backup", help="Mihon backup to mine for genres")
    suggest.add_argument("--report", help="sort-report.jsonl from a media run")
    suggest.add_argument("--out", help="write a rules JSON here (default: print)")
    suggest.add_argument("--top", type=int, default=24)
    suggest.add_argument("--min-items", type=int, default=2)
    suggest.add_argument("--max-buckets", type=int, default=12)
    suggest.set_defaults(func=cmd_suggest, url=None, api_key=None)

    init = sub.add_parser("init-rules", help="write the built-in starter rules to a file")
    init.add_argument("--kind", choices=("media", "mihon"), default="media")
    init.add_argument("--out", required=True)
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init_rules, url=None, api_key=None)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    # None -> use the ruleset's own new_bucket_min_items threshold
    if getattr(args, "accept_min", None) is None:
        args.accept_min = None
    args.func(args)


if __name__ == "__main__":
    main()
