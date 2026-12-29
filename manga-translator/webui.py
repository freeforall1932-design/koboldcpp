#!/usr/bin/env python3
"""webui.py — Manga Translator web UI: the go-in/go-out workflow over translate.py.

Design language adapted from the GIFScythe browser prototype (dark zinc theme, lime
accent, 3-pane layout: queue | preview+results | settings). The app has TWO SLOTS:

  translator (default): pure go-in/go-out — drop images/PDFs in the browser, get the
                        translation files back per file (txt/json + rendered
                        _translated.png / _translated.pdf). Works anywhere: on Colab
                        (next to KoboldCpp, auto-detects localhost:5001) or on your own
                        PC (paste the trycloudflare endpoint). Two endpoint slots:
                        slot 1 = vision (KoboldCpp), slot 2 = the Translator, an
                        optional dedicated translation model URL (Sakura/GalTransl).
  --librarian         : search-only Library slot/tab backed by the startup library/index
                        configuration; translation jobs are refused in this slot.

Run:  python3 webui.py [--port 5002] [--url KCPP_ENDPOINT] [--librarian]
      [--staff-url KCPP_ENDPOINT] [--library-dir PATH] [--index-path PATH]
      [--token SECRET] [--cors-origin ORIGIN] [--allow-any-origin]
Requires: Python 3.9+, and translate.py in the same folder. Pillow optional (for
rendered image/PDF outputs; preinstalled on Colab).
"""

import argparse
import errno
import hmac
import json
import os
import re
import ssl
import stat
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import urllib.parse
from email.parser import BytesParser
from email.policy import default as EMAIL_POLICY
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import translate as T  # noqa: E402  (same folder)

MAX_PAGES_PER_ITEM = 400  # whole-series safety cap per item
MAX_REQUEST_BYTES = 64 * 1024 * 1024

JOBS = {}          # job_id -> dict(state, files[], log[], thread, outdir, ...)
JOBS_LOCK = threading.Lock()
CONFIG_FILE = SCRIPT_DIR / "webui_config.json"


def _token_matches(supplied, expected) -> bool:
    """Constant-time token check (both sides must be present strings)."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(str(supplied), str(expected))


def _loopback_bind(host) -> bool:
    """True when *host* names only this machine (no DNS resolution)."""
    h = str(host or "").strip().lower()
    return h in ("127.0.0.1", "::1", "localhost")


# --------------------------------------------------------------------------- #
# config + endpoints
# --------------------------------------------------------------------------- #

def load_config():
    if CONFIG_FILE.is_file():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_config(cfg):
    _atomic_write_text(CONFIG_FILE, json.dumps(cfg, indent=1))


def contained_path(root, relative):
    """Resolve *relative* below an already-pinned absolute *root*.

    Callers resolve trusted roots once at startup (or when creating a job
    directory).  Resolving *root* again here would let a replaced root symlink
    redefine the trust boundary in the middle of a request.
    """
    if not isinstance(relative, (str, os.PathLike)) or not str(relative) or "\x00" in str(relative):
        return None
    try:
        root = Path(os.path.abspath(Path(root).expanduser()))
        rel = Path(relative)
        if rel.is_absolute():
            return None
        candidate = (root / rel).resolve()
        candidate.relative_to(root)
        if candidate == root:
            return None
        return candidate
    except (OSError, RuntimeError, ValueError):
        return None


def _open_directory_chain(path):
    """Open an absolute directory without following any symlink component."""
    resolved = Path(os.path.abspath(Path(path).expanduser()))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(resolved.anchor, flags)
    try:
        for part in resolved.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except Exception:
        os.close(fd)
        raise


def _read_nofollow_bytes(path, root=None):
    """Read a regular file without following a replaced file or parent symlink.

    POSIX directory-fd traversal starts at the filesystem anchor and keeps the
    pinned root open across the check/use window.  The fallback still rejects a
    final symlink and uses O_NOFOLLOW when the platform provides it; platforms
    without either primitive cannot offer the same race guarantee.
    """
    path = Path(os.path.abspath(Path(path).expanduser()))
    root_path = (Path(os.path.abspath(Path(root).expanduser()))
                 if root is not None else None)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        relative = None
        if root_path is not None:
            if root_path.is_symlink():
                raise ValueError("refusing to read through a symlinked root")
            try:
                relative = path.relative_to(root_path)
            except ValueError as exc:
                raise ValueError("file escapes selected root") from exc
            if relative.is_absolute() or ".." in relative.parts or not relative.name:
                raise ValueError("unsafe output path")
        if (root_path is not None and os.open in os.supports_dir_fd
                and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")):
            current_fd = _open_directory_chain(root_path)
            try:
                for part in relative.parent.parts:
                    if part in ("", "."):
                        continue
                    next_fd = os.open(part, dir_flags, dir_fd=current_fd)
                    os.close(current_fd)
                    current_fd = next_fd
                fd = os.open(relative.name, file_flags, dir_fd=current_fd)
            finally:
                os.close(current_fd)
        else:
            if path.is_symlink():
                raise ValueError("refusing to read a symlink")
            if root_path is not None:
                try:
                    # The startup root is canonical.  A replaced ancestor must
                    # not make both root and file resolve to a new outside tree.
                    if root_path.resolve(strict=True) != root_path:
                        raise ValueError("root path contains a symlink")
                    path.resolve(strict=True).relative_to(root_path)
                except (OSError, RuntimeError, ValueError) as exc:
                    raise ValueError("file escapes selected root") from exc
            fd = os.open(str(path), file_flags)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("requested path is not a regular file")
            with os.fdopen(fd, "rb") as handle:
                return handle.read()
        except Exception:
            # fdopen owns fd after construction; this branch is only for fstat
            # or construction failures before ownership is transferred.
            try:
                os.close(fd)
            except OSError:
                pass
            raise
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError(f"unsafe file path: {path}") from exc
        raise


def configured_index_path(config):
    """Return an operator-selected index path without following its final symlink."""
    value = (config or {}).get("index_path")
    if not value:
        return None
    try:
        path = Path(os.path.abspath(Path(value).expanduser()))
        if path.is_symlink():
            return None
        return path
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def freeze_library_config(config):
    """Snapshot trusted roots before the server accepts any requests."""
    frozen = dict(config)
    library_dir = library_root(frozen)
    frozen["library_dir"] = str(library_dir) if library_dir is not None else ""
    index_path = configured_index_path(frozen)
    if index_path is None and "index_path" not in frozen and library_dir is not None:
        # Retain the established default only when no index was explicitly
        # selected.  An empty, unsafe, or symlinked explicit path must disable
        # library access rather than silently reading a different index.
        default_index = library_dir.parent / "index.json"
        index_path = None if default_index.is_symlink() else default_index.absolute()
    if index_path is not None:
        # Resolve parent symlinks once; subsequent requests use the fixed
        # destination rather than re-resolving a mutable parent path.
        try:
            frozen["index_path"] = str(index_path.resolve())
        except (OSError, RuntimeError):
            frozen["index_path"] = ""
    else:
        frozen["index_path"] = ""
    return frozen


def _atomic_write_text(path, content, root=None):
    """Write atomically without following a destination or temporary symlink."""
    if path is None or not str(path) or "\x00" in str(path):
        raise ValueError("invalid output path")
    destination = Path(os.path.abspath(Path(path).expanduser()))
    if root is not None:
        root = Path(root).expanduser().resolve()
        try:
            relative = destination.relative_to(root)
        except ValueError as exc:
            raise ValueError("output path escapes selected root") from exc
        resolved = (root / relative).resolve()
        resolved.relative_to(root)
        if resolved == root or destination.is_symlink():
            raise ValueError("unsafe output path")
        destination = resolved
    elif destination.is_symlink():
        raise ValueError("refusing to replace symlink output")
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(destination.name + ".tmp")
    absolute_tmp = Path(os.path.abspath(tmp))
    try:
        if tmp.is_symlink() or tmp.resolve() != absolute_tmp:
            raise ValueError("unsafe temporary output path")
    except (OSError, RuntimeError) as exc:
        raise ValueError("unsafe temporary output path") from exc
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, destination)
    return destination


def library_root(config, *, resolve=True):
    """Return a safe, non-filesystem-root library directory.

    Startup uses the default ``resolve=True`` to pin an operator-supplied path.
    Runtime callers use ``resolve=False`` because the configuration already
    contains that pinned path; resolving it again would trust a replacement
    symlink instead of the directory selected at startup.
    """
    value = (config or {}).get("library_dir")
    if not value:
        return None
    try:
        root = Path(value).expanduser()
        root = root.resolve() if resolve else Path(os.path.abspath(root))
        if not root.is_dir() or root == Path(root.anchor):
            return None
        return root
    except (OSError, RuntimeError, ValueError):
        return None


def normalized_endpoint(value):
    """Normalize an HTTP(S) endpoint without accepting credentials or other schemes."""
    try:
        value = str(value or "").strip().rstrip("/")
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            return None
        if (parsed.username is not None or parsed.password is not None
                or "\\" in parsed.netloc or parsed.netloc.endswith(":")):
            return None
        if (parsed.query or parsed.fragment
                or any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in value)):
            return None
        # Accessing .port validates malformed and out-of-range ports.
        parsed.port
        return T.strip_url_suffix(value)
    except (TypeError, ValueError):
        return None


def _origin_tuple(value):
    """Parse an HTTP(S) or explicitly listed extension origin."""
    if not isinstance(value, str) or not value:
        return None
    if (value != value.strip()
            or any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in value)):
        return None
    try:
        parsed = urllib.parse.urlsplit(value)
        scheme = parsed.scheme.lower()
        if (not scheme or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or "\\" in parsed.netloc
                or parsed.netloc.endswith(":") or "?" in value or "#" in value):
            return None
        port = parsed.port
        if port is None and scheme in ("http", "https"):
            port = 443 if scheme == "https" else 80
        return scheme, parsed.hostname.lower().rstrip("."), port
    except (TypeError, ValueError):
        return None


def cors_origin_allowed(origin, host, allowed_origins=(), request_scheme="http",
                        allow_any=False):
    """Allow same-origin calls, explicit origins, or an explicit insecure opt-in."""
    if not isinstance(origin, str) or not origin:
        return False
    if allow_any:
        return not any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in origin)
    origin_key = _origin_tuple(origin)
    if origin_key is None:
        return False
    if isinstance(allowed_origins, str):
        allowed_origins = [allowed_origins]
    allowed = {_origin_tuple(item) for item in (allowed_origins or ())}
    if origin_key in allowed:
        return True
    if origin_key[0] not in ("http", "https"):
        return False
    host = str(host or "")
    if (any(char in host for char in ("/", "\\", "?", "#", "@"))
            or any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in host)):
        return False
    try:
        host_parts = urllib.parse.urlsplit("//" + host)
        request_scheme = str(request_scheme or "http").lower()
        if (request_scheme not in ("http", "https") or not host_parts.hostname
                or host_parts.username is not None or host_parts.password is not None
                or host_parts.path or host_parts.query or host_parts.fragment
                or host_parts.netloc.endswith(":")):
            return False
        host_port = host_parts.port or (443 if request_scheme == "https" else 80)
        return origin_key == (
            request_scheme, host_parts.hostname.lower().rstrip("."), host_port)
    except (TypeError, ValueError):
        return False


def safe_language(value):
    value = str(value or "en")
    return value if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,15}", value) else "en"


def probe_endpoint(base):
    base = normalized_endpoint(base)
    if not base:
        return None
    try:
        T.http_json(base + "/api/extra/version", timeout=6)
        return base
    except Exception:
        return None


def resolve_endpoint(args_url):
    """Resolve only operator-controlled endpoint settings.

    Browser request fields are deliberately not candidates: they must never be
    able to make the server contact an arbitrary destination.
    """
    for cand in (args_url, os.environ.get("KCPP_URL")):
        if cand:
            fixed = probe_endpoint(cand)
            if fixed:
                return fixed
    for cand in (Path.cwd() / "koboldcpp_endpoint.json", SCRIPT_DIR / "koboldcpp_endpoint.json"):
        if cand.is_file():
            try:
                fixed = probe_endpoint(json.loads(cand.read_text(encoding="utf-8")).get("url", ""))
                if fixed:
                    return fixed
            except Exception:
                pass
    if os.environ.get("KCPP_AUTODETECT", "1") != "0":
        fixed = probe_endpoint("http://127.0.0.1:5001")
        if fixed:
            return fixed
    return None


# --------------------------------------------------------------------------- #
# job machinery
# --------------------------------------------------------------------------- #

def new_job(outdir):
    jid = uuid.uuid4().hex[:10]
    # Pin the job directory once as well; /api/file containment must not follow
    # a replaced temporary-directory symlink on later requests.
    outdir = Path(outdir).expanduser().resolve()
    job = {"id": jid, "state": "queued", "outdir": outdir,
           "files": [], "log": [], "created": time.time(),
           "endpoint": None, "staff": None, "to": "en", "think": False,
           "dpi": 150, "render": True}
    job["outdir"].mkdir(parents=True, exist_ok=True)
    with JOBS_LOCK:
        JOBS[jid] = job
    return job


def job_log(job, msg):
    stamp = time.strftime("%H:%M:%S")
    job["log"].append(f"[{stamp}] {msg}")
    print(f"job {job['id']}: {msg}", flush=True)


def run_translation_job(job, items, endpoint, staff, finalize=True):
    """items: list of {src: Path, label: str, out_stem?: str}. Translates each; renders outputs.

    Library jobs defer ``finalize`` until their sidecars and index have been
    written, so clients cannot observe ``done`` while post-processing is pending.
    """
    job["state"] = "running"
    ok = failed = 0
    for i, item in enumerate(items, 1):
        f = {"name": item["label"], "state": "running", "pages": 0, "segments": 0,
             "error": None, "outputs": []}
        job["files"].append(f)
        job_log(job, f"({i}/{len(items)}) translating {item['label']}")
        result = None
        try:
            jobdir = job["outdir"]
            src = item["src"]
            job_d = {"src": src, "type": None}
            if src.suffix.lower() == ".pdf":
                has_text, text = T.pdf_has_text_layer(src)
                if has_text and not item.get("force_scan"):
                    pages = [p.strip() for p in text.split("\f") if p.strip()]
                    job_d.update({"type": "pdf-text", "text_pages": pages})
                else:
                    job_d.update({"type": "pdf-scan"})
            else:
                job_d.update({"type": "image"})
            result = T.translate_job(endpoint, staff, job_d, job["to"], job["think"],
                                     item.get("force_scan", False), job["dpi"])
            stem = item.get("out_stem") or src.stem
            T.write_outputs(jobdir, stem, result)
            f["pages"] = len(result.get("pages") or [])
            f["segments"] = sum(len(p.get("segments") or []) for p in result.get("pages") or [])
            outputs = [f"{stem}.txt", f"{stem}.json"]
            if job["render"]:
                try:
                    rendered = T.render_translated(result, src, jobdir, job["dpi"])
                    outputs += [Path(r).name for r in rendered]
                except Exception as e:
                    job_log(job, f"render failed for {stem}: {e}")
            f["outputs"] = outputs
            f["state"] = "done"
            ok += 1
        except SystemExit:
            f["state"], f["error"] = "error", "endpoint failure"
            failed += 1
        except Exception as e:
            f["state"], f["error"] = "error", str(e)[:300]
            job_log(job, f"FAILED {item['label']}: {e}")
            failed += 1
        finally:
            if result:
                T.cleanup_result(result)
    if finalize:
        job["state"] = "done" if failed == 0 else ("done-errors" if ok else "error")
        job_log(job, f"finished: {ok} ok, {failed} failed")


def run_library_job(job, keys, endpoint, staff):
    """Librarian mode: translate library items and write sidecars + index updates.

    scope "cover" (default): cover thumbnail + registered samples per item.
    scope "full": walk EVERY image under the item's folder — the whole title/series.
    """
    cfg = job["config"] if "config" in job else (Handler.library_config or load_config())
    if not isinstance(cfg, dict):
        cfg = {}
    library_dir = library_root(cfg, resolve=False)
    index_value = cfg.get("index_path")
    if "index_path" not in cfg and library_dir is not None:
        # Direct callers that predate the frozen configuration retain the old
        # default.  A frozen empty value is intentional and must not fall back.
        index_value = library_dir.parent / "index.json"
    index_path = configured_index_path({"index_path": index_value})
    if library_dir is None or index_path is None or not index_path.is_file():
        job["state"], job["files"] = "error", []
        job_log(job, "library not configured — use --library-dir/--index-path or webui_config.json")
        return
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as e:
        job["state"], job["files"] = "error", []
        job_log(job, f"library index is not readable: {e}")
        return
    records = index.get("items", {}) if isinstance(index, dict) else {}
    if not isinstance(records, dict):
        records = {}
    scope = job.get("scope", "cover")
    items, item_names = [], {}  # out_stem -> library item name (for sidecar aggregation)
    for k in keys:
        if not isinstance(k, str):
            continue
        rec = records.get(k)
        if not isinstance(rec, dict):
            continue
        # "Wholesome Picnic Day/thumb.jpg" -> "Wholesome Picnic Day"; flat "x.jpg" -> "x"
        p = Path(k)
        if p.is_absolute() or ".." in p.parts:
            continue
        item_name = p.parent.name if p.name.lower().startswith("thumb") else p.stem
        if not item_name or item_name in (".", ".."):
            continue
        thumb_abs = contained_path(library_dir, rec.get("thumb", k))
        if thumb_abs is None or not thumb_abs.is_file():
            job_log(job, f"missing thumbnail for {k}")
            continue
        if scope == "full" and p.parent != Path("."):
            item_dir = contained_path(library_dir, p.parent)
            if item_dir is None:
                continue
            imgs = []
            for q in item_dir.rglob("*"):
                try:
                    resolved = q.resolve()
                    resolved.relative_to(item_dir)
                except (OSError, RuntimeError, ValueError):
                    continue
                if resolved.is_file() and resolved.suffix.lower() in T.IMAGE_EXTS \
                        and not resolved.name.startswith("."):
                    imgs.append(resolved)
            imgs = sorted(imgs)
            if len(imgs) > MAX_PAGES_PER_ITEM:
                job_log(job, f"{item_name}: {len(imgs)} pages found, capping at {MAX_PAGES_PER_ITEM}")
                imgs = imgs[:MAX_PAGES_PER_ITEM]
            job_log(job, f"{item_name}: whole series — {len(imgs)} page(s) queued")
            for q in imgs:
                rel = q.relative_to(item_dir).with_suffix("").as_posix().replace("/", "_")
                stem = f"{item_name}__{rel}"
                item_names[stem] = item_name
                items.append({"src": q, "label": f"{item_name}/{q.relative_to(item_dir).as_posix()}",
                              "out_stem": stem, "key": k})
        else:
            samples = rec.get("samples") or []
            if not isinstance(samples, list):
                samples = []
            for sample in samples:
                sp = contained_path(library_dir, sample)
                if sp is not None and sp.is_file():
                    stem = f"{item_name}__{sp.stem}"
                    item_names[stem] = item_name
                    items.append({"src": sp, "label": f"{item_name}/{sp.name}",
                                  "out_stem": stem, "key": k})
            stem = f"{item_name}__cover"
            item_names[stem] = item_name
            items.append({"src": thumb_abs, "label": f"{item_name}/cover",
                          "out_stem": stem, "key": k})
    if not items:
        job["state"], job["files"] = "error", []
        job_log(job, "no translatable images found for the selection")
        return
    run_translation_job(job, items, endpoint, staff, finalize=False)
    try:
        # Aggregate translations per library item and write sidecars next to
        # the item images.  The job remains running until this work is done.
        per_item = {}
        successful_keys = {}
        for f in job["files"]:
            if f["state"] != "done":
                continue
            item = next((it for it in items
                         if it["label"] == f["name"] and it.get("out_stem")), None)
            if item is None:
                continue
            stem = item["out_stem"]
            jp = job["outdir"] / f"{stem}.json"
            if not jp.is_file():
                continue
            src_json = json.loads(jp.read_text(encoding="utf-8"))
            lines = []
            for p in src_json.get("pages", []):
                for s in p.get("segments", []):
                    if s.get("original"):
                        lines.append(f"{s.get('original','')}\n  → {s.get('translation','')}")
            item_name = item_names.get(stem, stem)
            per_item.setdefault(item_name, []).extend(lines)
            # A key is translated only if one of its own pages produced a
            # sidecar.  Other requested keys must not inherit that state.
            successful_keys.setdefault(item_name, set()).add(item.get("key"))
        written = 0
        written_keys = set()
        for item_name, lines in per_item.items():
            dest = contained_path(library_dir, f"{item_name}.{safe_language(job['to'])}.txt")
            if dest is None:
                continue
            _atomic_write_text(dest, "\n\n".join(lines) + "\n")
            written += 1
            written_keys.update(k for k in successful_keys.get(item_name, set()) if k)
        # Record only translations whose sidecar was actually written.  In
        # particular, a wholly failed job must not annotate requested keys.
        for k in keys:
            if k not in written_keys:
                continue
            rec = records.get(k)
            if isinstance(rec, dict):
                translations = rec.get("translations")
                if not isinstance(translations, dict):
                    translations = {}
                    rec["translations"] = translations
                translations[safe_language(job["to"])] = True
        if written_keys:
            _atomic_write_text(index_path, json.dumps(index, indent=1, ensure_ascii=False))
    except Exception as e:
        job["state"] = "error"
        job_log(job, f"library update failed: {e}")
        return
    job_log(job, f"library updated: {written} sidecar(s) written, "
                 f"{len(written_keys)} index entrie(s) annotated")
    ok = sum(f.get("state") == "done" for f in job["files"])
    failed = len(job["files"]) - ok
    job["state"] = "done" if failed == 0 else ("done-errors" if ok else "error")
    job_log(job, f"finished: {ok} ok, {failed} failed")


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    server_version = "MangaTranslatorStudio/1.0"
    args = None  # set in main()
    # These are snapshots owned by the operator at startup, never request data.
    library_config = {}
    endpoint = None
    staff_endpoint = None
    allowed_endpoints = set()
    allowed_staff = set()
    allowed_origins = set()

    def log_message(self, fmt, *args):
        pass

    # ---- helpers ----
    def end_headers(self):
        origin = self.headers.get("Origin")
        self.send_header("Vary", "Origin")
        if origin:
            request_scheme = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
            allowed = cors_origin_allowed(
                origin, self.headers.get("Host", ""),
                getattr(self, "allowed_origins", set()), request_scheme,
                allow_any=getattr(self.args, "allow_any_origin", False))
            if allowed:
                self.send_header("access-control-allow-origin", origin)
                self.send_header("access-control-allow-credentials", "true")
                self.send_header("access-control-allow-private-network", "true")
        else:
            self.send_header("access-control-allow-origin", "*")
        self.send_header("access-control-allow-methods", "GET, POST, OPTIONS")
        self.send_header("access-control-allow-headers",
                         "Content-Type, X-Translator-Token, Authorization")
        self.send_header("access-control-max-age", "600")
        super().end_headers()

    def _auth_ok(self, qs):
        """Optional token auth (--token): /api/* requires X-Translator-Token header or ?token=."""
        tok = getattr(self.args, "token", None)
        if not tok:
            return True
        if _token_matches(self.headers.get("X-Translator-Token"), tok):
            return True
        return _token_matches(qs.get("token"), tok)

    def _query(self):
        values = urllib.parse.parse_qs(
            urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
        return {key: items[-1] for key, items in values.items()}

    def _url_allowed(self, value, allowed):
        normalized = normalized_endpoint(value)
        if normalized is None:
            return False
        return normalized in {normalized_endpoint(item) for item in allowed if item}

    def _operator_endpoint(self):
        # Fallback probing uses only CLI/environment/endpoint-file settings.
        return self.endpoint or resolve_endpoint(self.args.url)

    def _selected_endpoints(self, endpoint_value, staff_value):
        endpoint = self._operator_endpoint()
        if endpoint_value and not self._url_allowed(endpoint_value, self.allowed_endpoints):
            raise ValueError("endpoint override is not approved by the operator")
        if endpoint_value:
            endpoint = normalized_endpoint(endpoint_value)
        staff = self.staff_endpoint
        if staff_value:
            if not self._url_allowed(staff_value, self.allowed_staff):
                raise ValueError("staff endpoint override is not approved by the operator")
            staff = probe_endpoint(staff_value)
        return endpoint, staff

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _file_bytes(self, data, ctype, name=None, inline=False):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if name and not inline:
            self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"")
        self.end_headers()
        self.wfile.write(data)

    def _html_page(self):
        if self.args.librarian:
            tabs = '<button class="on" data-v="library">Library</button>'
        else:
            tabs = '<button class="on" data-v="translator">Translator</button><button data-v="library">Library</button>'
        return (PAGE_HTML.replace("/*MODE_TABS*/", tabs)
                .replace("/*LIBJS*/", LIB_JS)
                .replace("/*SLOT*/", "librarian" if self.args.librarian else "translator"))

    # ---- GET ----
    def do_GET(self):
        a = self.args
        path = self.path.split("?")[0]
        qs = self._query()
        if path.startswith("/api/") and not self._auth_ok(qs):
            self._json({"error": "unauthorized — send header X-Translator-Token (or ?token=)"}, 401)
            return
        if path == "/":
            b = self._html_page().encode("utf-8")
            self._file_bytes(b, "text/html; charset=utf-8", inline=True)
        elif path == "/api/extra/version":
            # fast, stable health route (no endpoint probing) — KoboldCpp-compatible shape
            self._json({"result": "MangaTranslator", "version": "1.0.0",
                        "slot": "librarian" if a.librarian else "translator"})
        elif path == "/api/info":
            ep = self._operator_endpoint()
            info = {"mode": "librarian" if a.librarian else "translator",
                    "endpoint": ep, "render": T.__dict__.get("render_translated") is not None,
                    "pillow": _pillow_available()}
            if a.librarian:
                cfg = self.library_config
                n = 0
                try:
                    index_path = configured_index_path(cfg)
                    if index_path is not None:
                        idx = json.loads(index_path.read_text(encoding="utf-8"))
                        records = idx.get("items", {}) if isinstance(idx, dict) else {}
                        n = len(records) if isinstance(records, dict) else 0
                except Exception:
                    pass
                info["library_items"] = n
                info["library_dir"] = cfg.get("library_dir", "")
            self._json(info)
        elif path == "/api/status":
            job = JOBS.get(qs.get("id", ""))
            if not job:
                self._json({"error": "unknown job"}, 404)
                return
            self._json({"id": job["id"], "state": job["state"],
                        "to": job["to"],
                        "files": [{k: f[k] for k in ("name", "state", "pages", "segments",
                                                    "error", "outputs")} for f in job["files"]],
                        "log": job["log"][-80:]})
        elif path == "/api/file":
            job = JOBS.get(qs.get("id", ""))
            raw_name = urllib.parse.unquote(qs.get("name", "")).replace("\\", "/")
            name = os.path.basename(raw_name)
            if not job or not name or name in (".", ".."):
                self._json({"error": "bad request"}, 400)
                return
            fp = contained_path(job["outdir"], name)
            if fp is None:
                self._json({"error": "not found"}, 404)
                return
            try:
                data = _read_nofollow_bytes(fp, root=job["outdir"])
            except (OSError, ValueError):
                self._json({"error": "not found"}, 404)
                return
            ctype = "image/png" if fp.suffix.lower() == ".png" else "application/pdf" if fp.suffix.lower() == ".pdf" \
                else "text/plain; charset=utf-8" if fp.suffix.lower() == ".txt" else \
                "application/json" if fp.suffix.lower() == ".json" else "application/octet-stream"
            self._file_bytes(data, ctype, inline=True)
        elif path == "/api/library/search":
            # read-only search for nh-dw-2.0: ?q=<substring in title/key/tags>&tag=<exact tag>
            from urllib.parse import unquote
            items = library_items(self.library_config).get("items", [])
            q = unquote(qs.get("q", "")).lower().strip()
            tag = unquote(qs.get("tag", "")).lower().strip()
            nsfw = qs.get("nsfw", "")
            if q:
                items = [it for it in items if q in it["title"].lower()
                         or q in it["key"].lower()
                         or any(q in t.lower() for t in it["tags"])]
            if tag:
                items = [it for it in items if tag in [t.lower() for t in it["tags"]]]
            if nsfw:
                items = [it for it in items if it.get("nsfw") == nsfw]
            self._json({"count": len(items), "items": items})
        elif path == "/api/library":
            if not a.librarian:
                self._json({"error": "not in librarian mode"}, 400)
                return
            self._json(library_items(self.library_config))
        elif path == "/api/library/thumb":
            cfg = self.library_config
            lib = library_root(cfg, resolve=False)
            key = urllib.parse.unquote(qs.get("key", ""))
            cand = None
            if lib is not None and key:
                try:
                    index_path = configured_index_path(cfg)
                    if index_path is None:
                        raise ValueError("index path is not configured safely")
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                    records = index.get("items", {}) if isinstance(index, dict) else {}
                    if not isinstance(records, dict):
                        records = {}
                    rec = records.get(key)
                    if rec is None:
                        rec = next((r for r in records.values()
                                    if isinstance(r, dict) and r.get("thumb") == key), None)
                    if isinstance(rec, dict) and rec.get("kind", "thumb") == "thumb":
                        cand = contained_path(lib, rec.get("thumb", key))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    cand = None
            # Only an indexed image below the immutable operator root is
            # downloadable; arbitrary files beneath even a broad root are not.
            if cand is not None and cand.suffix.lower() in {
                    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}:
                try:
                    data = _read_nofollow_bytes(cand, root=lib)
                except (OSError, ValueError):
                    data = None
                if data is not None:
                    ctype = {
                        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
                    }[cand.suffix.lower()]
                    self._file_bytes(data, ctype, inline=True)
                    return
            self._json({"error": "thumb not found"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    # ---- POST ----
    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_POST(self):
        a = self.args
        path = self.path.split("?")[0]
        qs = self._query()
        if path.startswith("/api/") and not self._auth_ok(qs):
            # The body has not been consumed; do not reuse this connection for
            # a subsequent request.
            self.close_connection = True
            self._json({"error": "unauthorized — send header X-Translator-Token (or ?token=)"}, 401)
            return
        def body_error(code, message):
            # An unread body must not be interpreted as the next request on a
            # persistent connection.
            self.close_connection = True
            self._json({"error": message}, code)

        content_lengths = self.headers.get_all("Content-Length", [])
        transfer_encodings = self.headers.get_all("Transfer-Encoding", [])
        if len(content_lengths) > 1 or len(transfer_encodings) > 1:
            body_error(400, "duplicate Content-Length or Transfer-Encoding header")
            return
        if content_lengths and transfer_encodings:
            body_error(400, "Content-Length and Transfer-Encoding cannot be combined")
            return
        if transfer_encodings:
            body_error(400, "Transfer-Encoding is not supported")
            return
        length_text = content_lengths[0].strip() if content_lengths else "0"
        if not re.fullmatch(r"[0-9]+", length_text):
            body_error(400, "invalid Content-Length")
            return
        try:
            content_length = int(length_text)
        except (TypeError, ValueError):
            body_error(400, "invalid Content-Length")
            return
        if content_length > MAX_REQUEST_BYTES:
            body_error(413, "request body too large")
            return
        try:
            raw = self.rfile.read(content_length)
            if len(raw) != content_length:
                body_error(400, "incomplete request body")
                return
            msg = BytesParser(policy=EMAIL_POLICY).parsebytes(
                b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + raw)
        except (TypeError, ValueError) as e:
            body_error(400, f"bad request body: {e}")
            return

        fields, files = {}, []
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            payload = part.get_payload(decode=True) or b""
            if part.get_filename():
                files.append({"name": part.get_filename(), "data": payload})
            elif name:
                fields[name] = payload.decode("utf-8", "replace")

        if path == "/api/start":
            if a.librarian:
                self._json({"error": "this is the LIBRARIAN slot (search-only). Translation "
                                     "jobs run on the TRANSLATOR slot — start webui.py without "
                                     "--librarian and use its URL."}, 400)
                return
            if not files:
                self._json({"error": "no files uploaded"}, 400)
                return
            try:
                dpi = T.validate_dpi(fields.get("dpi") or 150)
            except (TypeError, ValueError):
                self._json({"error": f"dpi must be an integer from {T.MIN_DPI} to {T.MAX_DPI}"}, 400)
                return
            try:
                endpoint, staff = self._selected_endpoints(
                    fields.get("endpoint"), (fields.get("staff") or "").strip())
            except ValueError as e:
                self._json({"error": str(e)}, 403)
                return
            if not endpoint:
                self._json({"error": "no working KoboldCpp endpoint — configure --url or the endpoint file"}, 400)
                return
            job = new_job(tempfile.mkdtemp(prefix="mtjob_"))
            job.update({"endpoint": endpoint, "staff": staff,
                        "config": self.library_config,
                        "to": safe_language(fields.get("to")),
                        "think": fields.get("think") == "true",
                        "dpi": dpi,
                        "render": fields.get("render", "true") == "true"})
            inbox = job["outdir"] / "in"
            inbox.mkdir(exist_ok=True)
            items = []
            for f in files:
                safe = os.path.basename(str(f["name"]).replace("\\", "/"))
                if not safe or safe in (".", ".."):
                    self._json({"error": "invalid upload filename"}, 400)
                    return
                p = inbox / safe
                p.write_bytes(f["data"])
                items.append({"src": p, "label": safe,
                              "force_scan": fields.get("force_scan") == "true"})
            job["state"] = "queued"
            threading.Thread(target=run_translation_job, args=(job, items, endpoint, staff),
                             daemon=True).start()
            job_log(job, f"queued {len(files)} file(s) -> {endpoint} (to={job['to']})")
            self._json({"id": job["id"]})

        elif path == "/api/library/translate":
            if a.librarian:
                self._json({"error": "this is the LIBRARIAN slot (search-only). Translation "
                                     "jobs run on the TRANSLATOR slot — start webui.py without "
                                     "--librarian and use its URL."}, 400)
                return
            # accept BOTH raw application/json and multipart field json= (extension-friendly)
            ctype = (self.headers.get("Content-Type") or "").lower()
            try:
                if ctype.startswith("application/json"):
                    body = json.loads(raw.decode("utf-8", "replace"))
                else:
                    body = json.loads(fields.get("json") or "{}")
            except Exception:
                self._json({"error": "bad json body"}, 400)
                return
            if not isinstance(body, dict):
                self._json({"error": "JSON body must be an object"}, 400)
                return
            staff_value = body.get("staff") or ""
            keys_value = body.get("keys") or []
            if not isinstance(staff_value, str) or not isinstance(keys_value, list):
                self._json({"error": "staff must be a string and keys must be a list"}, 400)
                return
            try:
                endpoint, staff = self._selected_endpoints(
                    body.get("endpoint"), staff_value.strip())
            except ValueError as e:
                self._json({"error": str(e)}, 403)
                return
            if not endpoint:
                self._json({"error": "no working KoboldCpp endpoint"}, 400)
                return
            keys = [str(k) for k in keys_value][:200]  # index keys, not raw paths
            scope = body.get("scope") if body.get("scope") in ("cover", "full") else "cover"
            job = new_job(tempfile.mkdtemp(prefix="mtlib_"))
            job.update({"endpoint": endpoint, "staff": staff,
                        "config": self.library_config,
                        "to": safe_language(body.get("to")), "render": body.get("render") is True,
                        "scope": scope})
            threading.Thread(target=run_library_job, args=(job, keys, endpoint, staff),
                             daemon=True).start()
            job_log(job, f"queued library translation for {len(keys)} item(s)")
            self._json({"id": job["id"]})

        elif path == "/api/config":
            # Library paths are security-sensitive and fixed at startup.  Use
            # --library-dir/--index-path or webui_config.json, never a remote
            # request, to change the trusted root.
            self._json({"error": "library configuration is fixed at startup; "
                                 "use --library-dir/--index-path or webui_config.json"}, 403)

        else:
            self._json({"error": "not found"}, 404)


def _pillow_available():
    try:
        import importlib.util
        return importlib.util.find_spec("PIL") is not None
    except (ImportError, ValueError):
        return False


def library_items(cfg=None):
    if cfg is None:
        cfg = Handler.library_config or load_config()
    out = {"items": [], "library_dir": cfg.get("library_dir", "")}
    try:
        index_path = configured_index_path(cfg)
        if index_path is None:
            raise ValueError("index path is not configured safely")
        idx = json.loads(index_path.read_text(encoding="utf-8"))
        records = idx.get("items", {}) if isinstance(idx, dict) else {}
        if not isinstance(records, dict):
            records = {}
        for k, rec in records.items():
            if not isinstance(rec, dict) or rec.get("kind", "thumb") != "thumb":
                continue
            out["items"].append({
                "key": k,
                "title": rec.get("title", k),
                "tags": (rec.get("sidecar_tags") or []) + (rec.get("auto_tags") or []),
                "thumb": rec.get("thumb", k),
                "nsfw": rec.get("nsfw_level", ""),
                "has_translation": bool((rec.get("translations") or {})),
            })
    except Exception as e:
        out["error"] = f"index not readable: {e}"
    out["items"].sort(key=lambda x: x["key"])
    return out


# --------------------------------------------------------------------------- #
# the page (gifscythe-styled: zinc-950 / lime-400, 3-pane studio)
# --------------------------------------------------------------------------- #

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Manga Translator Studio</title>
<style>
:root{--bg:#09090b;--panel:#18181bcc;--line:#27272a;--txt:#e4e4e7;--mut:#71717a;--acc:#a3e635}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px system-ui,-apple-system,'Segoe UI',sans-serif;-webkit-font-smoothing:antialiased}
header{display:flex;align-items:center;gap:14px;padding:12px 18px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#09090bee;backdrop-filter:blur(6px);z-index:5}
header h1{font-size:15px;margin:0;letter-spacing:.4px}header h1 b{color:var(--acc)}
.pill{font-size:11px;padding:3px 10px;border-radius:999px;border:1px solid var(--line);color:var(--mut)}
.pill.on{border-color:#65a30d;color:var(--acc)}
.tabs{display:flex;gap:2px;background:#0c0c0e;padding:3px;border-radius:10px;margin-left:8px}
.tabs button{border:0;background:transparent;color:var(--mut);padding:6px 14px;border-radius:8px;font-weight:600;font-size:12px;cursor:pointer}
.tabs button.on{background:var(--acc);color:#1a2e05}
main{display:grid;grid-template-columns:290px minmax(0,1fr) 320px;gap:14px;padding:14px;max-width:1500px;margin:0 auto}
@media(max-width:980px){main{grid-template-columns:1fr}}
.panel{border:1px solid var(--line);background:var(--panel);border-radius:12px;padding:12px}
.panel h3{margin:2px 0 10px;font-size:11px;text-transform:uppercase;letter-spacing:.12em;color:var(--mut)}
#drop{border:2px dashed #3f3f46;border-radius:12px;padding:22px 10px;text-align:center;cursor:pointer;transition:.15s}
#drop.over{border-color:var(--acc);background:#a3e63514}
#drop .big{font-size:26px}#drop p{margin:6px 0 0;font-size:12px;color:var(--mut)}
#queue{list-style:none;margin:10px 0 0;padding:0;font:11px ui-monospace,monospace;max-height:240px;overflow:auto}
#queue li{display:flex;justify-content:space-between;gap:8px;padding:5px 8px;border-radius:7px;color:#d4d4d8;margin-bottom:4px;background:#0c0c0e}
#queue li span{color:var(--mut)}
button.acc{background:var(--acc);color:#1a2e05;border:0;border-radius:9px;padding:8px 18px;font-weight:700;font-size:13px;cursor:pointer}
button.acc:disabled{opacity:.35;cursor:not-allowed}
button.ghost{background:transparent;color:var(--mut);border:1px solid var(--line);border-radius:9px;padding:7px 12px;font-size:12px;cursor:pointer}
#bar{height:6px;background:#0c0c0e;border-radius:99px;overflow:hidden;margin:10px 0}
#bar i{display:block;height:100%;background:var(--acc);width:0;transition:.3s}
#results{list-style:none;margin:0;padding:0}
#results li{display:flex;align-items:center;gap:10px;border:1px solid var(--line);border-radius:9px;padding:8px 10px;margin-bottom:6px}
#results .nm{font:12px ui-monospace,monospace;color:#f4f4f5;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#results .st{font-size:11px}#results .ok{color:var(--acc)}#results .err{color:#f87171}#results .run{color:#facc15}
#results .dl{color:var(--acc);cursor:pointer;text-decoration:none;font-size:11px}
#log{background:#0c0c0e;border-radius:9px;padding:9px;font:11px ui-monospace,monospace;color:#8f8f98;max-height:170px;overflow:auto;white-space:pre-wrap}
.set{margin-bottom:12px}.set label{display:block;font-size:11px;color:var(--mut);margin-bottom:4px}
.set input[type=text],.set input[type=number]{width:100%;background:#0c0c0e;border:1px solid var(--line);border-radius:8px;color:var(--txt);padding:7px 9px;font-size:12px}
.set .row{display:flex;gap:8px;align-items:center;font-size:12px;color:#d4d4d8}
.note{font-size:11px;color:var(--mut);margin-top:6px}
#lib{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.card{border:1px solid var(--line);border-radius:10px;overflow:hidden;background:#0c0c0e;cursor:pointer}
.card.sel{border-color:var(--acc);box-shadow:0 0 0 1px var(--acc)}
.card img{width:100%;height:150px;object-fit:cover;display:block;background:#1c1c1f}
.card .t{padding:7px 9px}.card .t p{margin:0;font-size:11px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card .tags{font-size:9px;color:var(--mut);margin-top:3px;max-height:26px;overflow:hidden}
footer{border-top:1px solid var(--line);padding:14px;text-align:center;font-size:11px;color:#52525b}
.errbox{border:1px solid #f8717155;background:#f8717112;color:#fca5a5;border-radius:9px;padding:9px;font-size:12px;margin-bottom:10px;display:none}
</style></head><body>
<header>
  <h1>MANGA<b>TRANSLATOR</b></h1>
  <div class="tabs" id="tabs">/*MODE_TABS*/</div>
  <span style="flex:1"></span>
  <span class="pill" id="ep">endpoint: checking…</span>
  <span class="pill" id="mode">translator</span>
</header>
<main>
  <aside>
    <div class="panel">
      <div id="drop"><div class="big">🈯</div><p><b>Drop manga pages / PDFs here</b><br>or click · paste works too</p></div>
      <input id="file" type="file" multiple accept="image/*,.pdf" hidden>
      <h3 style="margin-top:14px">Queue · <span id="qn">0</span></h3>
      <ul id="queue"></ul>
      <button class="ghost" id="clear" style="width:100%;margin-top:8px">clear queue</button>
    </div>
  </aside>
  <section>
    <div class="panel" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
      <label style="font-size:12px;color:var(--mut)">translate to</label>
      <input id="to" type="text" value="en" style="width:70px;background:#0c0c0e;border:1px solid var(--line);border-radius:8px;color:var(--txt);padding:6px 9px;font-size:13px">
      <button class="acc" id="run" disabled>▶ Translate</button>
      <span id="prog" style="font-size:12px;color:var(--mut)"></span>
      <div id="bar" style="flex:1"><i></i></div>
    </div>
    <div class="errbox" id="err"></div>
    <div class="panel" style="margin-top:12px">
      <h3>Results · <span id="rn">0</span></h3>
      <ul id="results"></ul>
    </div>
    <div class="panel" style="margin-top:12px"><h3>Run log</h3><div id="log">waiting…</div></div>
  </section>
  <aside>
    <div class="panel">
      <h3>Endpoints</h3>
      <div class="set"><label>Slot 1 — vision endpoint (set with --url or endpoint file)</label><input id="endpoint" type="text" placeholder="operator-configured endpoint" readonly></div>
      <div class="set"><label>Slot 2 — the Translator (set with --staff-url)</label><input id="staff" type="text" placeholder="operator-approved endpoint" readonly></div>
      <p class="note">Slot 1 reads pages (vision OCR). Slot 2, if set, does the translating — a text-only specialist like Sakura/GalTransl served anywhere.</p>
      <div class="set"><label>Raster DPI (scanned PDFs)</label><input id="dpi" type="number" value="150" min="72" max="300"></div>
      <div class="set row"><input id="think" type="checkbox" style="accent-color:var(--acc)"><label style="margin:0">thinking mode (slower, denser pages)</label></div>
      <div class="set row"><input id="render" type="checkbox" checked style="accent-color:var(--acc)"><label style="margin:0">render output images / PDF (Pillow)</label></div>
      <div class="set row"><input id="fscan" type="checkbox" style="accent-color:var(--acc)"><label style="margin:0">force OCR scan (ignore PDF text layers)</label></div>
      <p class="note" id="pillownote"></p>
    </div>
    <div class="panel" style="margin-top:12px">
      <h3>Outputs (files come back to you)</h3>
      <p class="note" style="margin:0">Every file returns <b>&lt;name&gt;.txt/.json</b> plus a rendered <b>_translated.png</b> (images) or <b>_translated.pdf</b> (PDFs) — original page with the translation panel attached. Download each file from the Results list.</p>
    </div>
    /*MODE_SETTINGS*/
  </aside>
</main>
<div id="librarywrap" style="display:none"><main style="grid-template-columns:1fr">
  <div class="panel">
    <h3>Library · <span id="licount">0</span> indexed items
      <span style="float:right">
        <label id="libfullwrap" style="font-size:11px;color:var(--mut);margin-right:12px;vertical-align:middle">
          <input id="libfull" type="checkbox" style="accent-color:var(--acc);vertical-align:middle"> whole series (all pages)
        </label>
        <button class="acc" id="libgo" disabled>Translate selected → sidecars</button>
      </span></h3>
    <input id="libsearch" type="text" placeholder="search title or tag… (e.g. sundress, white hair)" style="width:100%;background:#0c0c0e;border:1px solid var(--line);border-radius:8px;color:var(--txt);padding:8px 11px;font-size:13px;margin-bottom:8px">
    <p class="note" id="libnote">Pick items, then translate. <b>Default:</b> cover + sample pages.
      <b>Whole series:</b> every page in the item folder (capped at 400/item) — for reading a full
      title, not just identifying it. Translations are written next to each item as
      <b>&lt;item&gt;.&lt;lang&gt;.txt</b> and recorded in index.json.</p>
    <div id="lib"></div>
  </div>
</main></div>
<footer>go in · go out — files processed on this VM · nothing is stored after download · translator slot of the koboldcpp library project</footer>
<script>
const $=id=>document.getElementById(id);
const SLOT='/*SLOT*/';
let queue=[],jobId=null,timer=null;
// optional token auth: server started with --token → send header on every API call
const tok=()=>localStorage.getItem('mt_token')||'';
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
async function afetch(u,opt){
  const r=await fetch(u,{...opt,headers:{...(opt&&opt.headers||{}),...(tok()?{'X-Translator-Token':tok()}:{})}});
  if(r.status===401){const t=prompt('Translator API token:');if(t){localStorage.setItem('mt_token',t);return afetch(u,opt)}}
  return r;
}
const fmt=n=>n>1048576?(n/1048576).toFixed(1)+' MB':n>1024?(n/1024).toFixed(0)+' KB':n+' B';
afetch('/api/info').then(r=>r.json()).then(info=>{
  $('mode').textContent=info.mode;
  if(info.endpoint){$('ep').textContent='endpoint: '+info.endpoint.replace(/^https?:\/\//,'').slice(0,34);$('ep').classList.add('on');}
  else $('ep').textContent='endpoint: NOT SET — configure --url or the endpoint file';
  if(!info.pillow){$('pillownote').textContent='Pillow not installed — rendered image/PDF output disabled (txt/json still work). pip install pillow';}
});
/*LIBJS*/
// ---- queue & drop ----
const drop=$('drop');
drop.onclick=()=>$('file').click();
$('file').onchange=e=>{addFiles([...e.target.files]);e.target.value=''};
for(const ev of ['dragover','dragenter'])drop.addEventListener(ev,e=>{e.preventDefault();drop.classList.add('over')});
for(const ev of ['dragleave','drop'])drop.addEventListener(ev,e=>{e.preventDefault();drop.classList.remove('over')});
drop.addEventListener('drop',e=>addFiles([...e.dataTransfer.files]));
window.addEventListener('paste',e=>addFiles([...(e.clipboardData?.files||[])]));
function addFiles(fs){for(const f of fs){if(!/\.(jpe?g|png|webp|bmp|gif|pdf)$/i.test(f.name)&&f.type!=='application/pdf'){continue}queue.push(f)}renderQueue()}
function renderQueue(){$('qn').textContent=queue.length;$('run').disabled=!queue.length||!!jobId;
  $('queue').innerHTML=queue.map(f=>`<li>${esc(f.name)}<span>${fmt(f.size)}</span></li>`).join('')}
$('clear').onclick=()=>{queue=[];renderQueue()};
// ---- run ----
$('run').onclick=()=>{
  if(!queue.length)return;$('err').style.display='none';
  const fd=new FormData();
  queue.forEach(f=>fd.append('files',f,f.name));
  fd.append('to',$('to').value.trim()||'en');
  fd.append('endpoint',$('endpoint').value.trim());
  fd.append('staff',$('staff').value.trim());
  fd.append('dpi',$('dpi').value||'150');
  fd.append('think',$('think').checked);
  fd.append('render',$('render').checked);
  fd.append('force_scan',$('fscan').checked);
  $('run').disabled=true;$('run').textContent='Working…';
  afetch('/api/start',{method:'POST',body:fd}).then(r=>r.json()).then(j=>{
    if(j.error){showErr(j.error);reset();return}
    jobId=j.id;timer=setInterval(poll,1500);
  }).catch(e=>{showErr(e);reset()});
};
function showErr(m){const e=$('err');e.textContent=m;e.style.display='block'}
function reset(){$('run').disabled=false;$('run').textContent='▶ Translate'}
function poll(){
  afetch('/api/status?id='+jobId).then(r=>r.json()).then(s=>{
    $('log').textContent=s.log.join('\n')||'…';$('log').scrollTop=9e9;
    const done=s.files.filter(f=>f.state==='done'||f.state==='error').length;
    const tot=s.files.length||1;
    $('bar').firstElementChild.style.width=Math.round(done/tot*100)+'%';
    $('prog').textContent=s.state+' · '+done+'/'+tot;
    $('rn').textContent=s.files.length;
    $('results').innerHTML=s.files.map((f,i)=>`<li>
      <span class="st ${f.state==='done'?'ok':f.state==='error'?'err':'run'}">${f.state==='done'?'✓':f.state==='error'?'✗':'⟳'}</span>
      <div class="nm">${esc(f.name)}<br><span style="color:#71717a">${f.state==='done'?f.pages+'p · '+f.segments+' seg':''}${f.error?'<br>'+esc(f.error):''}</span></div>
      ${f.state==='done'?f.outputs.map(o=>`<a class="dl" href="/api/file?id=${jobId}&name=${encodeURIComponent(o)}">${esc(o.split('.').pop())}</a>`).join(' '):''}
    </li>`).join('');
    if(s.state==='done'||s.state==='done-errors'||s.state==='error'){
      clearInterval(timer);timer=null;reset();
      $('prog').textContent=s.state+' · done — files above are ready';
    }
  }).catch(()=>{});
}
/*LIBJS*/
</script></body></html>"""

LIB_SETTINGS = '''<div class="panel" style="margin-top:12px">
  <h3>Library config</h3>
  <div class="set"><label>library_dir (fixed at startup)</label><input id="libdir" type="text" placeholder="/path/to/library" readonly></div>
  <div class="set"><label>index.json path (fixed at startup)</label><input id="libidx" type="text" placeholder="index.json" readonly></div>
  <button class="ghost" id="libsave" style="width:100%" disabled>Configured at startup</button>
  <p class="note">Set library_dir/index_path with --library-dir/--index-path or webui_config.json. Used by the Library tab to browse indexed items and write translation sidecars.</p>
</div>'''

LIB_JS = r"""
let libItems=[], sel=new Set();
function applyView(lib){
  $('librarywrap').style.display=lib?'block':'none';
  document.querySelectorAll('main')[0].style.display=lib?'none':'grid';
  if(lib)loadLib();
}
document.querySelectorAll('#tabs button').forEach(b=>b.onclick=()=>{
  document.querySelectorAll('#tabs button').forEach(x=>x.classList.remove('on'));
  b.classList.add('on');
  applyView(b.dataset.v==='library');
});
if(SLOT==='librarian'){
  // search-only slot: no translation controls, Library view on load
  applyView(true);
  $('libgo').style.display='none';
  $('libfullwrap').style.display='none';
  $('libnote').innerHTML='<b>Search-only librarian slot.</b> This URL is what you paste into the '+
    'nh-dw-2.0 extension/app (find titles by thumbnail/tags). Translation jobs run on the '+
    '<b>Translator slot</b> — a separate webui.py instance started WITHOUT --librarian.';
}
$('libsearch') && ($('libsearch').oninput=()=>{
  const q=$('libsearch').value.toLowerCase().trim();
  renderLib(!q?libItems:libItems.filter(it=>q in (it.title.toLowerCase()+it.key.toLowerCase())||
    it.tags.some(t=>t.toLowerCase().includes(q))));
});
function renderLib(items){
  $('licount').textContent=items.length;
  $('lib').innerHTML=items.map(it=>`<div class="card" data-k="${esc(it.key)}">
    <img loading="lazy" src="/api/library/thumb?key=${encodeURIComponent(it.thumb)}" onerror="this.style.background='#3f3f46'">
    <div class="t"><p>${esc(it.title)}</p><div class="tags">${esc(it.tags.slice(0,6).join(' · '))}</div></div></div>`).join('');
  document.querySelectorAll('.card').forEach(c=>c.onclick=()=>{
    c.classList.toggle('sel');
    sel.has(c.dataset.k)?sel.delete(c.dataset.k):sel.add(c.dataset.k);
    $('libgo').disabled=!sel.size;
  });
}
function loadLib(){
  afetch('/api/library').then(r=>r.json()).then(d=>{
    if(d.error){$('lib').textContent=d.error;return}
    if(d.library_dir&&!$('libdir').value)$('libdir').value=d.library_dir;
    libItems=d.items;sel.clear();
    renderLib(libItems);
  });
}
$('libgo').onclick=()=>{
  const fd=new FormData();fd.append('json',JSON.stringify({
    keys:[...sel],to:$('to').value.trim()||'en',
    scope:$('libfull').checked?'full':'cover',
    endpoint:$('endpoint').value.trim(),staff:$('staff').value.trim()}));
  $('libgo').disabled=true;$('libgo').textContent='Working…';
  afetch('/api/library/translate',{method:'POST',body:fd}).then(r=>r.json()).then(j=>{
    if(j.error){showErr(j.error);$('libgo').textContent='Translate selected → sidecars';return}
    jobId=j.id;sel.clear();
    document.querySelectorAll('#tabs button')[0].click();
    timer=setInterval(()=>{
      afetch('/api/status?id='+jobId).then(r=>r.json()).then(s=>{
        $('log').textContent=s.log.join('\n');$('log').scrollTop=9e9;
        const done=s.files.filter(f=>f.state!=='running').length,tot=s.files.length||1;
        $('bar').firstElementChild.style.width=Math.round(done/tot*100)+'%';
        $('prog').textContent=s.state+' · '+done+'/'+tot;
        $('rn').textContent=s.files.length;
        $('results').innerHTML=s.files.map(f=>`<li>
          <span class="st ${f.state==='done'?'ok':f.state==='error'?'err':'run'}">${f.state==='done'?'✓':f.state==='error'?'✗':'⟳'}</span>
          <div class="nm">${esc(f.name)}<br><span style="color:#71717a">${esc(f.error||(f.state==='done'&&f.outputs?f.outputs.join(' '):''))}</span></div>
          ${f.state==='done'?(f.outputs||[]).map(o=>`<a class="dl" href="/api/file?id=${jobId}&name=${encodeURIComponent(o)}">${esc(o.split('.').pop())}</a>`).join(' '):''}</li>`).join('');
        if(s.state.startsWith('done')||s.state==='error'){
          clearInterval(timer);timer=null;
          $('libgo').disabled=false;$('libgo').textContent='Translate selected → sidecars';
        }
      }).catch(()=>{});
    },1500);
  });
};
"""


# rendered once at import (not in main()) so the module is importable/testable
# without booting the server
PAGE_HTML = PAGE.replace("/*MODE_SETTINGS*/", LIB_SETTINGS)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=5002)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--url", help="KoboldCpp endpoint (blank = auto-detect localhost:5001 / env / json)")
    ap.add_argument("--staff-url", help="operator-approved second translation endpoint")
    ap.add_argument("--library-dir", help="trusted library root (fixed for this server process)")
    ap.add_argument("--index-path", help="trusted library index path (fixed for this server process)")
    ap.add_argument("--token", help="require X-Translator-Token header (or ?token=) on /api/* "
                                    "requests — recommended for public tunnels")
    ap.add_argument("--cors-origin", action="append", default=[], metavar="ORIGIN",
                    help="allow credentialed cross-origin browser access from ORIGIN "
                         "(repeatable; same-origin is always allowed)")
    ap.add_argument("--allow-any-origin", action="store_true",
                    help="INSECURE: reflect any Origin header; use only for a trusted local setup")
    ap.add_argument("--librarian", action="store_true",
                    help="enable the Library tab using the startup library configuration")
    a = ap.parse_args()
    Handler.args = a
    cfg = load_config()
    if not isinstance(cfg, dict):
        cfg = {}
    for key, value in (("library_dir", a.library_dir), ("index_path", a.index_path)):
        if value is not None:
            cfg[key] = value
    Handler.library_config = freeze_library_config(cfg)
    cfg = Handler.library_config
    ep = resolve_endpoint(a.url)
    Handler.endpoint = ep
    Handler.staff_endpoint = probe_endpoint(a.staff_url) if a.staff_url else None
    Handler.allowed_endpoints = {normalized_endpoint(value) for value in (a.url, ep)
                                 if normalized_endpoint(value)}
    Handler.allowed_staff = {normalized_endpoint(a.staff_url)} if a.staff_url else set()
    Handler.allowed_origins = set(a.cors_origin)
    print(f"Manga Translator on http://{a.bind}:{a.port}  slot={a.librarian and 'librarian' or 'translator'}", flush=True)
    print(f"  koboldcpp endpoint: {ep or 'NOT FOUND — configure --url or the endpoint file'}", flush=True)
    if a.librarian:
        print(f"  library_dir: {cfg.get('library_dir', '(not configured — use --library-dir)')}", flush=True)
    if not a.token and not _loopback_bind(a.bind):
        print("  WARNING: no --token set while bound to a non-loopback address "
              f"({a.bind}) — every /api/* request is unauthenticated. Set "
              "--token before exposing this through a tunnel.", flush=True)
    ThreadingHTTPServer((a.bind, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
