"""Shared plumbing for the sorter: logging, text handling, files and moves.

Everything here is leaf-level: it knows nothing about buckets, backups or the slot.
"""
import errno
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import librarian  # noqa: E402  (endpoint/SSE/atomic-write plumbing lives there)

die = librarian.die

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "")

REPORT_NAME = "sort-report.jsonl"
MANIFEST_NAME = "sort-manifest.jsonl"
TAXONOMY_NAME = "taxonomy.json"


REVIEW_DIR = "_ambiguous"


REJECT_DIR = "_rejected"
REVIEW_MANIFEST = "review-answers.jsonl"


REVIEW_CATEGORY = "Needs review"
COMICINFO_NAME = "ComicInfo.xml"


IMAGE_EXTS = set(librarian.IMAGE_EXTS)
EXTRA_EXTS = {".avif", ".jxl", ".tif", ".tiff", ".heic"}
RETRY_SLEEP = 2.0
MODEL_MODES = ("offline", "metadata", "auto", "thumbnail")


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


NAMESPACES = ("genre", "tag", "subject", "content", "dimension", "nsfw",
              "author", "source", "aspect", "size", "ns")
def norm_text(value):
    return " ".join(str(value).lower().replace("_", " ").split())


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


class ModelError(RuntimeError):
    """One model call failed. The caller decides whether to degrade or retry."""


def _probability(value, default=None):
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return default


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def chunked(seq, size):
    size = max(1, int(size or 1))
    for start in range(0, len(seq), size):
        yield seq[start:start + size]


def warn(message):
    print(f"warning: {message}", file=sys.stderr)


def info(message):
    print(message)


class SlotError(Exception):
    """A caller mistake; answered with HTTP 400."""


def is_loopback(host):
    host = str(host or "").strip().lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def urlparse_module(path):
    import urllib.parse as _u
    return _u.urlparse(path)


def parse_qs(query):
    import urllib.parse as _u
    return _u.parse_qs(query)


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
