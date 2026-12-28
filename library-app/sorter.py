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
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import time
import traceback
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter, OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import librarian  # noqa: E402  (shared endpoint/SSE/vision/atomic-write plumbing)

# The sorter is layered now: these leaf modules used to live in this file. They are
# imported back by name so `sorter.pb_fields`, `sorter.RuleSet`, … keep working for
# callers and tests, and so the flows below read exactly as before.

from library_sorter.common import (  # noqa: E402
    REPORT_NAME as REPORT_NAME,
    MANIFEST_NAME as MANIFEST_NAME,
    REVIEW_DIR as REVIEW_DIR,
    REJECT_DIR as REJECT_DIR,
    REVIEW_MANIFEST as REVIEW_MANIFEST,
    REVIEW_CATEGORY as REVIEW_CATEGORY,
    COMICINFO_NAME as COMICINFO_NAME,
    IMAGE_EXTS as IMAGE_EXTS,
    EXTRA_EXTS as EXTRA_EXTS,
    RETRY_SLEEP as RETRY_SLEEP,
    MODEL_MODES as MODEL_MODES,
    NAMESPACES as NAMESPACES,
    ModelError as ModelError,
    SlotError as SlotError,
    warn as warn,
    info as info,
    now_iso as now_iso,
    chunked as chunked,
    atomic_write_bytes as atomic_write_bytes,
    sha256_file as sha256_file,
    norm_text as norm_text,
    slugify as slugify,
    _probability as _probability,
    SlugRegistry as SlugRegistry,
    unique_destination as unique_destination,
    is_loopback as is_loopback,
    _sidecar_of as _sidecar_of,
    _move_file as _move_file,
    _move_with_sidecar as _move_with_sidecar,
    _patch_sidecar as _patch_sidecar,
    urlparse_module as urlparse_module,
    parse_qs as parse_qs,
)
from library_sorter.protobuf import (  # noqa: E402
    _pb_read_varint as _pb_read_varint,
    pb_varint as pb_varint,
    pb_fields as pb_fields,
    pb_encode as pb_encode,
    pb_get as pb_get,
    pb_all as pb_all,
    pb_text as pb_text,
    pb_int as pb_int,
    _looks_like_backup_proto as _looks_like_backup_proto,
    unwrap_backup as unwrap_backup,
    wrap_backup as wrap_backup,
    MihonCategory as MihonCategory,
    MihonManga as MihonManga,
    MihonBackup as MihonBackup,
    load_backup as load_backup,
)
from library_sorter.rules import (  # noqa: E402
    _LABEL_SYNONYMS as _LABEL_SYNONYMS,
    _LABEL_LOOKUP as _LABEL_LOOKUP,
    SORT_PERSONA as SORT_PERSONA,
    MEDIA_PROMPT as MEDIA_PROMPT,
    SECOND_OPINION_PROMPT as SECOND_OPINION_PROMPT,
    MIHON_PROMPT as MIHON_PROMPT,
    Haystack as Haystack,
    _term_hit as _term_hit,
    _terms as _terms,
    Bucket as Bucket,
    RuleSet as RuleSet,
    load_rules as load_rules,
    default_rules as default_rules,
    _bucket_menu as _bucket_menu,
    media_prompt as media_prompt,
    mihon_prompt as mihon_prompt,
    canon_label as canon_label,
    media_haystack as media_haystack,
    mihon_haystack as mihon_haystack,
    make_decision as make_decision,
    review_question as review_question,
    _reply_ambiguous as _reply_ambiguous,
    resolve_bucket as resolve_bucket,
    rules_fingerprint as rules_fingerprint,
    looks_ambiguous as looks_ambiguous,
    candidate_buckets as candidate_buckets,
    default_bucket as default_bucket,
)
from library_sorter.journal import (  # noqa: E402
    REVIEW_SESSION as REVIEW_SESSION,
    REVIEW_JOURNAL as REVIEW_JOURNAL,
    JOURNAL_ROTATED as JOURNAL_ROTATED,
    JOURNAL_MAX_BYTES as JOURNAL_MAX_BYTES,
    _session_path as _session_path,
    read_session as read_session,
    write_session as write_session,
    _journal_path as _journal_path,
    journal_append as journal_append,
    read_journal as read_journal,
    _entry_id as _entry_id,
    staged_changes as staged_changes,
    replay_staged as replay_staged,
    _SESSION_LOCK as _SESSION_LOCK,
)

# Everything the leaf modules own is part of this module's public surface; `__all__`
# keeps that explicit for linters and for `from sorter import *`.
__all__ = [
    # library_sorter.common
    "REPORT_NAME",
    "MANIFEST_NAME",
    "REVIEW_DIR",
    "REJECT_DIR",
    "REVIEW_MANIFEST",
    "REVIEW_CATEGORY",
    "COMICINFO_NAME",
    "IMAGE_EXTS",
    "EXTRA_EXTS",
    "RETRY_SLEEP",
    "MODEL_MODES",
    "NAMESPACES",
    "ModelError",
    "SlotError",
    "warn",
    "info",
    "now_iso",
    "chunked",
    "atomic_write_bytes",
    "sha256_file",
    "norm_text",
    "slugify",
    "_probability",
    "SlugRegistry",
    "unique_destination",
    "is_loopback",
    "_sidecar_of",
    "_move_file",
    "_move_with_sidecar",
    "_patch_sidecar",
    "urlparse_module",
    "parse_qs",
    # library_sorter.protobuf
    "_pb_read_varint",
    "pb_varint",
    "pb_fields",
    "pb_encode",
    "pb_get",
    "pb_all",
    "pb_text",
    "pb_int",
    "_looks_like_backup_proto",
    "unwrap_backup",
    "wrap_backup",
    "MihonCategory",
    "MihonManga",
    "MihonBackup",
    "load_backup",
    # library_sorter.rules
    "_LABEL_SYNONYMS",
    "_LABEL_LOOKUP",
    "SORT_PERSONA",
    "MEDIA_PROMPT",
    "SECOND_OPINION_PROMPT",
    "MIHON_PROMPT",
    "Haystack",
    "_term_hit",
    "_terms",
    "Bucket",
    "RuleSet",
    "load_rules",
    "default_rules",
    "_bucket_menu",
    "media_prompt",
    "mihon_prompt",
    "canon_label",
    "media_haystack",
    "mihon_haystack",
    "make_decision",
    "review_question",
    "_reply_ambiguous",
    "resolve_bucket",
    "rules_fingerprint",
    "looks_ambiguous",
    "candidate_buckets",
    "default_bucket",
    # library_sorter.journal
    "REVIEW_SESSION",
    "REVIEW_JOURNAL",
    "JOURNAL_ROTATED",
    "JOURNAL_MAX_BYTES",
    "_session_path",
    "read_session",
    "write_session",
    "_journal_path",
    "journal_append",
    "read_journal",
    "_entry_id",
    "staged_changes",
    "replay_staged",
    "_SESSION_LOCK",
]

die = librarian.die
norm_tag = librarian._norm_tag

SORTER_VERSION = "1"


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


# --------------------------------------------------------------------------- #
# model calls (streaming SSE; failures raise instead of exiting the run)
# --------------------------------------------------------------------------- #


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
# haystacks, decisions, cache
# --------------------------------------------------------------------------- #

for _kind, _table in _LABEL_SYNONYMS.items():
    _pairs = []
    for _canon, _names in _table.items():
        for _name in _names:
            _pairs.append((_name, _canon))
    _pairs.sort(key=lambda pair: -len(pair[0]))  # longest phrase wins
    _LABEL_LOOKUP[_kind] = _pairs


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


# --------------------------------------------------------------------------- #
# shared helpers: batching, thumbnails, suggestions, reports
# --------------------------------------------------------------------------- #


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


# How much of a *refused* request body we read and throw away before answering. The
# client is still writing when the decision is made, so closing immediately shows it a
# connection reset instead of "too big" — a browser fetch reports that as a network
# error, not as the 413/400 it deserves. Bounded, because the cap exists to stop work.
DRAIN_CEILING = 64 * 1024 * 1024


def _drain_body(handler, length):
    """Read and discard up to ``DRAIN_CEILING`` bytes of a body we have refused."""
    if length <= 0:
        return
    with contextlib.suppress(OSError):
        handler.rfile.read(min(length, DRAIN_CEILING))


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
        _drain_body(handler, length)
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


REVIEW_PAGE = SCRIPT_DIR / "web" / "review.html"
_REVIEW_PAGE_CACHE = {"mtime": None, "html": ""}


def review_page_html(path=None):
    """Serve the two-pane page from `web/review.html` instead of a Python string.

    A 24 KB page inside a module cannot be linted, syntax-checked or reviewed like
    code. Re-read when the file changes, so editing it never needs a slot restart.
    """
    page = Path(path) if path is not None else REVIEW_PAGE
    try:
        mtime = page.stat().st_mtime
    except OSError as exc:
        raise SlotError(f"review page missing: {page} ({exc})") from exc
    if _REVIEW_PAGE_CACHE["mtime"] != mtime or not _REVIEW_PAGE_CACHE["html"]:
        try:
            _REVIEW_PAGE_CACHE["html"] = page.read_text(encoding="utf-8")
        except OSError as exc:
            raise SlotError(f"cannot read the review page {page}: {exc}") from exc
        _REVIEW_PAGE_CACHE["mtime"] = mtime
    return _REVIEW_PAGE_CACHE["html"]


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "")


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
    if not REVIEW_PAGE.is_file():
        warn(f"the review page is missing at {REVIEW_PAGE} — GET / will answer with an "
             "error (in Colab, re-run the sorter cell)")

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
        # A row with a destination and no key is dropped by the answer parser, so a
        # Finish answered 200 and moved nothing — indistinguishable from "nothing to do".
        keyless = [row for row in rows
                   if isinstance(row, dict) and not Answers.has_key(row)]
        if keyless:
            raise SlotError(f"{len(keyless)} answer row(s) name no key — put 'keys', "
                            "'path', 'name', 'key' or 'title' next to the bucket")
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
                _drain_body(self, length)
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
                try:
                    raw = review_page_html().encode("utf-8")
                except SlotError as exc:
                    self._json(500, {"error": str(exc)})
                    return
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
    def has_key(cls, row):
        """True when a row names at least one target (a batch `keys` list counts)."""
        if any(row.get(alias) for alias in cls.ALIASES):
            return True
        many = row.get("keys") or row.get("items") or row.get("titles")
        return bool(many)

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


def _ambiguous_groups(root):
    """Every pending picture under ``root`` — one definition, three call sites.

    The pane (:func:`media_review_queue`), the commit (:func:`review_media`) and a re-ask
    (:func:`media_recheck`) all ask "what is still pending?". Answering that in three
    places is how a pane and a commit drift apart, so it is answered here once; sidecars
    (``*.json``) are metadata, not pending pictures.

    ``rglob`` is deliberate, and measured (REVIEW.md #12): 4.5 ms on a flat 20k-file
    library, 16.4 ms on a 10k-file library with 1,242 directories. A bounded two-level
    walk is 7.6x faster on that second tree, but it *silently ignores* a group someone
    nested by hand whenever a shallower group exists — a picture that never gets reviewed
    is worse than 14 ms. If a real library ever shows a slow Load, make this function
    faster (or page the queue, which is 80 ms at 2,000 pending), do not make it narrower.

    Only pictures count: sidecars (``*.json``) are metadata, and the sort run only ever
    copies the extensions it accepts, so a stray ``notes.txt`` in a group is left alone
    instead of being reviewed (and moved) as if it were a picture.
    """
    root = Path(root)
    exts = IMAGE_EXTS | EXTRA_EXTS
    return sorted(path for path in root.rglob(f"{REVIEW_DIR}/*")
                  if path.is_file() and path.suffix.lower() in exts)


def _bucket_of(path, root):
    """The bucket a pending picture belongs to: its first folder under ``root``.

    ``<root>/<bucket>/_ambiguous/x.png`` and ``<root>/<bucket>/<dim>/_ambiguous/x.png``
    (``--layout tree``) both belong to ``<bucket>`` — reading ``path.parent.parent.name``
    instead names the *dimension* folder on the second shape, so the pane asked "Keep
    this in real_life?" and the shortlist was computed from the wrong bucket.
    """
    try:
        parts = Path(path).relative_to(root).parts
    except ValueError:
        parts = ()
    if len(parts) > 1:
        return parts[0]
    return Path(path).parent.parent.name


def review_media(root, answers=None, args=None, options=None):
    """Walk every <bucket>/_ambiguous/ group; one question, then the next bucket or a pick."""
    root = Path(root).expanduser()
    if not root.is_dir():
        die(f"{root} is not a folder — pass the --out directory of a media run")
    answers = answers if isinstance(answers, Answers) else Answers()
    opts = options if isinstance(options, ReviewOptions) else ReviewOptions.from_args(args)
    files = _ambiguous_groups(root)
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
        bucket = _bucket_of(path, root)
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
    # Where each picture actually landed, resolved (a "no" became the next bucket).
    # The slot's Finish records this in the session, so the resume log says where an
    # item went instead of only that someone said yes.
    stats["changes"] = decisions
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


def media_review_queue(out_dir, ruleset=None):
    """Pending pictures for a two-pane review screen — bucket to bucket, no model call."""
    root = Path(out_dir).expanduser()
    if not root.is_dir():
        raise SlotError(f"{root} is not a folder")
    items = []
    for path in _ambiguous_groups(root):
        payload = {}
        sidecar = _sidecar_of(path)
        if sidecar.is_file():
            try:
                payload = json.loads(sidecar.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                payload = {}
        bucket = _bucket_of(path, root)
        decision = payload.get("decision") or {"bucket": bucket}
        probe = payload.get("probe") or {}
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
    files = _ambiguous_groups(root)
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
        # `answers.truth` is a boolean ("move it"), which used to be written where the
        # destination belongs (`"bucket": true`). Resolve the real one: the answer's own
        # bucket, then where review_media put it, then the staged target.
        landed = {str(row.get("id")): row.get("to")
                  for row in (stats.get("changes") or []) if row.get("to")}
        by_name = {}
        for source, target in landed.items():
            by_name.setdefault(Path(source).name, set()).add(target)
        staged_targets = {_entry_id(entry): entry.get("bucket")
                          for entry in before if isinstance(entry, dict)}
        committed = []
        for key, value in (answers.truth or {}).items():
            target = (answers.buckets.get(key) or landed.get(str(key))
                      or staged_targets.get(str(key))
                      or staged_targets.get(Path(str(key)).name))
            if target is None:
                names = by_name.get(Path(str(key)).name) or set()
                target = next(iter(names)) if len(names) == 1 else None
            committed.append({"key": key, "bucket": target or ("kept" if value else "")})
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
