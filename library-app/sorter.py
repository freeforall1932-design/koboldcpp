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
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import librarian  # noqa: E402  (shared endpoint/SSE/vision/atomic-write plumbing)

die = librarian.die
norm_tag = librarian._norm_tag

SORTER_VERSION = "1"
MANIFEST_NAME = "sort-manifest.jsonl"
REPORT_NAME = "sort-report.jsonl"
COMICINFO_NAME = "ComicInfo.xml"
IMAGE_EXTS = set(librarian.IMAGE_EXTS) | {".avif", ".jxl", ".tif", ".tiff"}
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

    def bucket_by_name(self, name):
        target = norm_text(name)
        for bucket in self.buckets:
            if norm_text(bucket.name) == target:
                return bucket
        return None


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
            head = fh.read(65536)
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

MEDIA_PROMPT = """Look at the {count} attached image(s) IN ORDER and classify each one.
Decide what the picture IS — not how good it is.

Return ONLY this JSON object (no prose, no markdown):
{{"items": [{{"index": 1,
  "subject": "character|object|scenery|text_document|chart_ui|other",
  "dimension": "2d|3d|real_life|hybrid",
  "content": "manga_page|comic_panel|illustration|anime_screenshot|photo|product_shot|stock_chart|data_chart|ui_screenshot|text_document|meme|other",
  "nsfw": "safe|ecchi|explicit",
  "tags": ["3-8 short lowercase visual tags"],
  "caption": "one short sentence of what is visible",
  "confidence": 0.0,
  "suggest_bucket": null}}]}}

Field guide:
subject — what the picture is mainly about:
  character    a person or creature is the focus (portrait, full body, group)
  object       a thing is the focus: product, vehicle, food, weapon, item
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
confidence — 0.0-1.0 for your subject+content call. Use < 0.5 when the image is
  ambiguous, heavily cropped, a collage, or mostly watermark/UI chrome.
suggest_bucket — the bucket from the list below that fits best; if none fits, a
  short new bucket name (2-3 words) that would; null if the list already covers it.

Existing buckets:
{menu}

Classify every attached image, in order, even if it is low resolution or partly
cut off. If two images are the same picture, still classify both."""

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
  "suggest": {{"name": "<new category name or null>",
               "because": "<max 12 words>"}}}}]}}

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

    def get(self, key):
        record = self.records.get(key)
        return record.get("decision") if record else None

    def put(self, key, decision, extra=None):
        record = {"key": key, "decision": decision, "ts": now_iso()}
        if extra:
            record.update(extra)
        self.records[key] = record
        self._pending.append(record)
        if len(self._pending) >= 25:
            self.flush()

    def flush(self):
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            for record in pending:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()


def cache_worthy(decision):
    """A decision is cached only when a second run would reach the same answer.

    Review-flagged rows mean "the model was unsure / unavailable / there was no
    cover" — caching those would freeze a bad outcome into every later run.
    """
    return not (decision or {}).get("needs_review")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def resolve_bucket(ruleset, model_reply, default_source="model"):
    """Map a model reply onto a real bucket; never raises."""
    reply = model_reply or {}
    bucket_name = str(reply.get("bucket") or "").strip()
    confidence = reply.get("confidence")
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.0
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
                return make_decision(bucket.name, default_source, confidence,
                                     str(reply.get("why") or ""), None, reply)
            return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                                 str(reply.get("why") or ""), suggest_name, reply,
                                 review=True)
        # a name that is not in the rules is itself a suggestion
        suggest_name = suggest_name or bucket_name
    return make_decision(ruleset.default_bucket, "model-unsure", confidence,
                         str(reply.get("why") or ""), suggest_name, reply, review=True)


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
            if offset < len(block) and isinstance(block[offset], dict):
                replies[chunk_start + offset] = block[offset]
    return replies


def _model_classify_image(base, ruleset, manga, image_path, args):
    prompt = mihon_prompt(ruleset, [_manga_prompt_item(manga)], visual=True)
    prompt += ("\n\nThe attached image is this item's cover. Judge format and subject "
               "from the picture; ecchi/explicit covers are expected.")
    message = librarian.vision_message(prompt, [str(image_path)], think=bool(args.think),
                                       resize=bool(args.resize))
    messages = [{"role": "system", "content": SORT_PERSONA}, message]
    text = chat(base, messages, max_tokens=700, temperature=0.1, retries=args.retries)
    parsed = librarian.extract_json(text)
    if isinstance(parsed, dict):
        block = parsed.get("items")
        if isinstance(block, list) and block:
            return block[0] if isinstance(block[0], dict) else None
        if "bucket" in parsed:
            return parsed
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        return parsed[0]
    return None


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

    interactive = args.confirm or (not args.auto and sys.stdin.isatty())
    thumbers = Path(args.thumb_cache) if args.thumb_cache else \
        out_path.with_name(out_path.name + ".thumbs")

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
            hay = mihon_haystack(manga)
            bucket, _score = ruleset.match(hay)
            if bucket is not None:
                decisions[manga.key] = make_decision(bucket.name, "rule", 1.0,
                                                     "matched catalog metadata")
                stats["rule"] += 1
                continue
            cached = cache.get(manga.key)
            if cached and not args.force:
                decisions[manga.key] = dict(cached, source="cache")
                stats["cache"] += 1
                continue
            unresolved.append(manga)

        if not unresolved or mode == "offline":
            for manga in unresolved:
                decisions[manga.key] = make_decision(ruleset.default_bucket, "default",
                                                     why="no rule matched")
                stats["default"] += 1
            continue

        # stage 2a — metadata reasoning (cheap, no image upload)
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
                reply = replies.get(index)
                if reply is None:
                    still.append(manga)
                    continue
                decision = resolve_bucket(ruleset, reply)
                decisions[manga.key] = decision
                stats[decision["source"]] += 1
                if cache_worthy(decision):
                    cache.put(manga.key, decision)
            unresolved = still

        # stage 2b — cover vision (only for the ones still unsure)
        if mode in ("auto", "thumbnail"):
            for manga in unresolved:
                if errors >= args.max_errors:
                    decisions[manga.key] = make_decision(ruleset.default_bucket, "default",
                                                         why="model unavailable, offline fallback",
                                                         review=True)
                    stats["default"] += 1
                    continue
                cover = None
                if not args.no_download:
                    cover = fetch_thumbnail(manga.thumbnail_url, thumbers)
                if cover is None:
                    decision = make_decision(
                        ruleset.default_bucket, "default",
                        why="metadata inconclusive and no cover available", review=True)
                    decisions[manga.key] = decision
                    stats["default"] += 1
                    continue
                try:
                    reply = _model_classify_image(base, ruleset, manga, cover, args)
                    errors = 0
                except ModelError as exc:
                    errors += 1
                    warn(f"cover pass failed for {manga.title[:40]!r}: {exc}")
                    reply = None
                if reply is None:
                    decision = make_decision(ruleset.default_bucket, "default",
                                             why="model returned nothing usable", review=True)
                else:
                    decision = resolve_bucket(ruleset, reply)
                decisions[manga.key] = decision
                stats[decision["source"]] += 1
                if cache_worthy(decision):
                    cache.put(manga.key, decision)
            unresolved = []
        else:
            for manga in unresolved:
                decisions[manga.key] = make_decision(
                    ruleset.default_bucket, "default",
                    why="model stage disabled for this mode", review=True)
                stats["default"] += 1
            unresolved = []

    cache.flush()

    # suggested buckets -> optional new categories
    found = collect_suggestions(decisions, ruleset.valid_names())
    accepted = confirm_suggestions(found, args, interactive,
                                   ruleset.new_bucket_min_items)
    if accepted:
        for key, decision in decisions.items():
            name = (decision.get("suggest") or "").strip()
            if name and norm_text(name) in accepted:
                decision["bucket"] = accepted[norm_text(name)]
                decision["needs_review"] = False
                if "+suggest" not in decision["source"]:
                    decision["source"] += "+suggest"
                cache.put(key, decision)   # settled answer: replay it next run
        cache.flush()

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

    known_orders = {c.order for c in backup.categories}
    preexisting_dangling = {o for m in backup.mangas for o in m.categories
                            if o not in known_orders}
    rewritten = []
    for manga in backup.mangas:
        decision = decisions.get(manga.key)
        if decision is None:
            rewritten.append(manga)
            continue
        order = order_by_bucket.get(decision["bucket"])
        if order is None:
            rewritten.append(manga)
            continue
        rewritten.append(manga.with_categories(set(manga.categories) | {order}))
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
    for manga in backup.mangas:
        decision = decisions.get(manga.key)
        if decision is None:
            continue
        rows.append({"key": manga.key, "title": manga.title,
                     "genres": manga.genres, **decision,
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

    # ComicInfo.xml for Local Source folders (additive, never fatal)
    comic_written = 0
    if args.local_root and decisions and not args.no_comicinfo and not args.dry_run:
        for manga in backup.mangas:
            decision = decisions.get(manga.key)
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
        info(f"\n{review} item(s) needed review (kept in "
             f"{ruleset.default_bucket!r}, see the report). Re-run with --mode auto "
             "--confirm to sort them by hand or add rules.")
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
    if not isinstance(reply, dict):
        return {}
    meta = {}
    for key in ("subject", "dimension", "content", "nsfw"):
        value = reply.get(key)
        if value:
            meta[key] = "_".join(str(value).replace("-", " ").lower().split())
    tags = reply.get("tags")
    if isinstance(tags, str):
        tags = re.split(r"[;,]", tags)
    meta["tags"] = [str(t).strip().lower() for t in (tags or []) if str(t).strip()][:12]
    caption = reply.get("caption")
    meta["caption"] = str(caption).strip() if caption else ""
    try:
        meta["confidence"] = float(reply.get("confidence"))
    except (TypeError, ValueError):
        meta["confidence"] = None
    meta["suggest_bucket"] = str(reply.get("suggest_bucket") or "").strip() or None
    return meta


def classify_images(base, paths, ruleset, args):
    """Batch VLM classification. Returns {path: meta}; raises ModelError."""
    results = {}
    for chunk in chunked(paths, max(1, args.batch)):
        prompt = media_prompt(ruleset, len(chunk))
        message = librarian.vision_message(prompt, [str(p) for p in chunk],
                                           think=bool(args.think), resize=bool(args.resize))
        messages = [{"role": "system", "content": SORT_PERSONA}, message]
        text = chat(base, messages, max_tokens=min(2600, 260 * len(chunk) + 500),
                    temperature=0.1, retries=args.retries)
        parsed = librarian.extract_json(text)
        items = parsed.get("items") if isinstance(parsed, dict) else parsed
        if not isinstance(items, list) or len(items) != len(chunk):
            if len(chunk) > 1:
                for path in chunk:
                    results.update(classify_images(base, [path], ruleset, args))
                continue
            items = [parsed] if isinstance(parsed, dict) else []
        for offset, path in enumerate(chunk):
            if offset < len(items):
                results[path] = normalize_media_reply(items[offset])
    return results


def _media_destination(out_dir, decision, meta, layout):
    bucket = slugify(decision["bucket"])
    folder = Path(out_dir) / bucket
    if layout == "tree" and meta.get("dimension"):
        folder = folder / slugify(meta["dimension"], fallback="unknown")
    return folder


def cmd_media(args):
    ruleset = load_rules(args.rules, "media") if args.rules else load_rules(None, "media")
    mode = (args.mode or ruleset.mode or "auto").strip().lower()
    if mode not in MODEL_MODES:
        die(f"--mode must be one of {', '.join(MODEL_MODES)}")
    input_dir = Path(args.input).expanduser()
    out_dir = Path(args.out).expanduser()
    exts = None
    if args.ext:
        exts = {("." + e.strip().lstrip(".")).lower() for e in args.ext.split(",") if e.strip()}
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
    if mode != "offline":
        base = librarian.resolve_endpoint(args)
        check_model(base, strict=args.require_abliterated)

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
    for batch in chunked(pending, max(1, args.batch)):
        metas = {}
        if mode != "offline" and base:
            try:
                metas = classify_images(base, [p for p, _d in batch], ruleset, args)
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
                cached = cache.get(digest)
                meta = metas.get(path) or {}
                if cached and not args.force:
                    decision = dict(cached)
                    decision["source"] = "cache"
                    meta = meta or (decision.get("meta") or {})
                elif mode == "offline":
                    decision = make_decision(ruleset.default_bucket, "default",
                                             why="offline mode")
                elif not meta:
                    decision = make_decision(ruleset.default_bucket, "default",
                                             why="model unavailable", review=True)
                else:
                    hay = media_haystack(meta, probe, path.stem.replace("_", " "))
                    bucket, _score = ruleset.match(hay)
                    if bucket is not None:
                        decision = make_decision(bucket.name, "rule", 1.0,
                                                 "matched model labels")
                    else:
                        reply = {"bucket": "", "confidence": meta.get("confidence"),
                                 "suggest": {"name": meta.get("suggest_bucket")},
                                 "why": (meta.get("caption") or "")[:60],
                                 "subject": meta.get("subject"),
                                 "content": meta.get("content"),
                                 "dimension": meta.get("dimension"),
                                 "tags": meta.get("tags")}
                        decision = resolve_bucket(ruleset, reply)
                        fallback = meta.get("suggest_bucket")
                        if decision["bucket"] == ruleset.default_bucket and fallback:
                            decision["suggest"] = fallback
                decision["meta"] = dict(
                    [(k, v) for k, v in meta.items() if k != "caption"]
                    + [("caption", meta.get("caption", ""))])
                if cache_worthy(decision) and (not cached or args.force):
                    cache.put(digest, decision)
                plan.append((path, digest, decision, probe))
            except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
                warn(f"{path.name}: {exc}")
                counters["error"] += 1
                continue
    cache.flush()

    found = collect_suggestions({digest: decision for _p, digest, decision, _pr in plan},
                                ruleset.valid_names())
    accepted = confirm_suggestions(found, args, interactive,
                                   ruleset.new_bucket_min_items)
    if accepted:
        for _path, digest, decision, _probe in plan:
            name = (decision.get("suggest") or "").strip()
            if name and norm_text(name) in accepted:
                decision["bucket"] = accepted[norm_text(name)]
                decision["needs_review"] = False
                if "+suggest" not in decision["source"]:
                    decision["source"] += "+suggest"
                cache.put(digest, decision)
        cache.flush()

    for path, digest, decision, probe in plan:
        meta = decision.get("meta") or {}
        folder = _media_destination(out_dir, decision, meta, args.layout)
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
                    atomic_write_bytes(sidecar, json.dumps({
                        "source": str(path), "sha256": digest, "bucket": decision["bucket"],
                        "decision": decision, "probe": probe, "sorted_at": now_iso(),
                    }, indent=1, ensure_ascii=False).encode("utf-8"))
                manifest[digest] = {"sha256": digest, "src": str(path), "dest": str(dest),
                                    "bucket": decision["bucket"], "ts": now_iso()}
                with open(manifest_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(manifest[digest], ensure_ascii=False) + "\n")
            counters["bucket:" + decision["bucket"]] += 1
            if args.dry_run:
                counters["dry"] += 1
            rows.append({"sha256": digest, "src": str(path),
                         "dest": "" if args.dry_run else str(dest),
                         "bucket": decision["bucket"], "source": decision["source"],
                         "confidence": decision["confidence"], "why": decision["why"],
                         "needs_review": decision["needs_review"], "meta": meta,
                         "probe": probe})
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
    parser.add_argument("--retries", type=int, default=1, help="retries per failed call")
    parser.add_argument("--max-errors", type=int, default=15,
                        help="consecutive model failures before falling back to offline")
    parser.add_argument("--require-abliterated", action="store_true",
                        help="refuse to run when the endpoint model is not abliterated")
    parser.add_argument("--cache", help="decision cache path (default: <out>.cache.jsonl)")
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


def main(argv=None):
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

    args = parser.parse_args(argv)
    # None -> use the ruleset's own new_bucket_min_items threshold
    if getattr(args, "accept_min", None) is None:
        args.accept_min = None
    args.func(args)


if __name__ == "__main__":
    main()
