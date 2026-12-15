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
  --librarian         : adds the Library slot/tab backed by ../library-app/index.json —
                        browse indexed items (thumbnail+tags), translate covers/pages,
                        writes <item>.<lang>.txt sidecars + updates the index.

Run:  python3 webui.py [--port 5002] [--url KCPP_ENDPOINT] [--librarian]
Requires: Python 3.9+, and translate.py in the same folder. Pillow optional (for
rendered image/PDF outputs; preinstalled on Colab).
"""

import argparse
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from email.parser import BytesParser
from email.policy import default as EMAIL_POLICY
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import translate as T  # noqa: E402  (same folder)

MAX_PAGES_PER_ITEM = 400  # whole-series safety cap per item

JOBS = {}          # job_id -> dict(state, files[], log[], thread, outdir, ...)
JOBS_LOCK = threading.Lock()
CONFIG_FILE = SCRIPT_DIR / "webui_config.json"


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
    CONFIG_FILE.write_text(json.dumps(cfg, indent=1), encoding="utf-8")


def probe_endpoint(base):
    base = T.strip_url_suffix((base or "").rstrip("/"))
    if not base:
        return None
    try:
        T.http_json(base + "/api/extra/version", timeout=6)
        return base
    except Exception:
        return None


def resolve_endpoint(args_url, ui_url=None):
    """--url > UI-supplied > $KCPP_URL > koboldcpp_endpoint.json > localhost:5001 probe."""
    for cand in (args_url, ui_url, os.environ.get("KCPP_URL")):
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
    job = {"id": jid, "state": "queued", "outdir": Path(outdir),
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


def run_translation_job(job, items, endpoint, staff):
    """items: list of {src: Path, label: str, out_stem?: str}. Translates each; renders outputs."""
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
    job["state"] = "done" if failed == 0 else ("done-errors" if ok else "error")
    job_log(job, f"finished: {ok} ok, {failed} failed")


def run_library_job(job, keys, endpoint, staff):
    """Librarian mode: translate library items and write sidecars + index updates.

    scope "cover" (default): cover thumbnail + registered samples per item.
    scope "full": walk EVERY image under the item's folder — the whole title/series.
    """
    cfg = load_config()
    library_dir = Path(cfg.get("library_dir") or "")
    index_path = Path(cfg.get("index_path") or (library_dir.parent / "index.json") if library_dir else "")
    if not library_dir.is_dir() or not index_path.is_file():
        job["state"], job["files"] = "error", []
        job_log(job, "library not configured — set library_dir/index_path in Settings")
        return
    index = json.loads(index_path.read_text(encoding="utf-8"))
    scope = job.get("scope", "cover")
    items, item_names = [], {}  # out_stem -> library item name (for sidecar aggregation)
    for k in keys:
        rec = index["items"].get(k)
        if not rec:
            continue
        # "Wholesome Picnic Day/thumb.jpg" -> "Wholesome Picnic Day"; flat "x.jpg" -> "x"
        p = Path(k)
        item_name = p.parent.name if p.name.lower().startswith("thumb") else p.stem
        thumb_abs = library_dir / rec.get("thumb", k)
        if not thumb_abs.is_file():
            job_log(job, f"missing thumbnail for {k}")
            continue
        if scope == "full" and p.parent != Path("."):
            item_dir = library_dir / p.parent
            imgs = sorted(q for q in item_dir.rglob("*")
                          if q.is_file() and q.suffix.lower() in T.IMAGE_EXTS
                          and not q.name.startswith("."))
            if len(imgs) > MAX_PAGES_PER_ITEM:
                job_log(job, f"{item_name}: {len(imgs)} pages found, capping at {MAX_PAGES_PER_ITEM}")
                imgs = imgs[:MAX_PAGES_PER_ITEM]
            job_log(job, f"{item_name}: whole series — {len(imgs)} page(s) queued")
            for q in imgs:
                rel = q.relative_to(item_dir).with_suffix("").as_posix().replace("/", "_")
                stem = f"{item_name}__{rel}"
                item_names[stem] = item_name
                items.append({"src": q, "label": f"{item_name}/{q.relative_to(item_dir).as_posix()}",
                              "out_stem": stem})
        else:
            for sample in (rec.get("samples") or []):
                sp = library_dir / sample
                if sp.is_file():
                    stem = f"{item_name}__{Path(sample).stem}"
                    item_names[stem] = item_name
                    items.append({"src": sp, "label": f"{item_name}/{Path(sample).name}",
                                  "out_stem": stem})
            stem = f"{item_name}__cover"
            item_names[stem] = item_name
            items.append({"src": thumb_abs, "label": f"{item_name}/cover", "out_stem": stem})
    if not items:
        job["state"], job["files"] = "error", []
        job_log(job, "no translatable images found for the selection")
        return
    run_translation_job(job, items, endpoint, staff)
    # aggregate translations per library item and write sidecars next to the item images
    per_item = {}
    for f in job["files"]:
        if f["state"] != "done":
            continue
        stem = next((it["out_stem"] for it in items
                     if it["label"] == f["name"] and it.get("out_stem")), None)
        jp = job["outdir"] / f"{stem}.json"
        if not stem or not jp.is_file():
            continue
        src_json = json.loads(jp.read_text(encoding="utf-8"))
        lines = []
        for p in src_json.get("pages", []):
            for s in p.get("segments", []):
                if s.get("original"):
                    lines.append(f"{s.get('original','')}\n  → {s.get('translation','')}")
        per_item.setdefault(item_names.get(stem, stem), []).extend(lines)
    written = 0
    for item_name, lines in per_item.items():
        dest = library_dir / f"{item_name}.{job['to']}.txt"
        dest.write_text("\n\n".join(lines) + "\n", encoding="utf-8")
        written += 1
    # record translations in the index
    for k in keys:
        rec = index["items"].get(k)
        if rec is not None:
            rec.setdefault("translations", {})[job["to"]] = True
    index_path.write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")
    job_log(job, f"library updated: {written} sidecar(s) written, index annotated")


# --------------------------------------------------------------------------- #
# HTTP layer
# --------------------------------------------------------------------------- #

class Handler(BaseHTTPRequestHandler):
    server_version = "MangaTranslatorStudio/1.0"
    args = None  # set in main()

    def log_message(self, fmt, *args):
        pass

    # ---- helpers ----
    def end_headers(self):
        # CORS: echo the caller's origin (works for chrome-extension:// origins and pages)
        self.send_header("access-control-allow-origin", self.headers.get("Origin") or "*")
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
        if self.headers.get("X-Translator-Token") == tok:
            return True
        return qs.get("token") == tok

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
        qs = {}
        if "?" in self.path:
            for kv in self.path.split("?")[1].split("&"):
                k, _, v = kv.partition("=")
                qs[k] = v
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
            ep = resolve_endpoint(a.url)
            info = {"mode": "librarian" if a.librarian else "translator",
                    "endpoint": ep, "render": T.__dict__.get("render_translated") is not None,
                    "pillow": _pillow_available()}
            if a.librarian:
                cfg = load_config()
                n = 0
                try:
                    idx = json.loads(Path(cfg.get("index_path")).read_text(encoding="utf-8"))
                    n = len(idx.get("items", {}))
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
            name = os.path.basename(qs.get("name", ""))
            if not job or not name:
                self._json({"error": "bad request"}, 400)
                return
            fp = job["outdir"] / name
            if not fp.is_file():
                self._json({"error": "not found"}, 404)
                return
            ctype = "image/png" if fp.suffix == ".png" else "application/pdf" if fp.suffix == ".pdf" \
                else "text/plain; charset=utf-8" if fp.suffix == ".txt" else \
                "application/json" if fp.suffix == ".json" else "application/octet-stream"
            self._file_bytes(fp.read_bytes(), ctype, inline=True)
        elif path == "/api/library/search":
            # read-only search for nh-dw-2.0: ?q=<substring in title/key/tags>&tag=<exact tag>
            from urllib.parse import unquote
            items = library_items().get("items", [])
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
            self._json(library_items())
        elif path == "/api/library/thumb":
            from urllib.parse import unquote
            cfg = load_config()
            lib = Path(cfg.get("library_dir") or "")
            key = unquote(qs.get("key", ""))
            cand = (lib / key).resolve() if key else None
            # containment check (not basename) so nested keys like
            # "Series X/thumb.jpg" resolve while ../ traversal stays blocked
            if cand is not None and cand.is_file() and lib.resolve() in cand.parents:
                ctype = "image/jpeg" if cand.suffix.lower() in (".jpg", ".jpeg") else "image/png"
                self._file_bytes(cand.read_bytes(), ctype, inline=True)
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
        qs = {}
        if "?" in self.path:
            for kv in self.path.split("?")[1].split("&"):
                k, _, v = kv.partition("=")
                qs[k] = v
        if path.startswith("/api/") and not self._auth_ok(qs):
            self._json({"error": "unauthorized — send header X-Translator-Token (or ?token=)"}, 401)
            return
        try:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            msg = BytesParser(policy=EMAIL_POLICY).parsebytes(
                b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + raw)
        except Exception as e:
            self._json({"error": f"bad request body: {e}"}, 400)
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
            endpoint = resolve_endpoint(a.url, fields.get("endpoint"))
            if not endpoint:
                self._json({"error": "no working KoboldCpp endpoint — set it in Settings "
                                     "(the 🔗 URL from the Colab banner)"}, 400)
                return
            staff_raw = (fields.get("staff") or "").strip()
            staff = probe_endpoint(staff_raw) if staff_raw else None
            if staff_raw and not staff:
                job_log_pre = None  # staff unreachable — proceed without it (logged below)
            job = new_job(tempfile.mkdtemp(prefix="mtjob_"))
            job.update({"endpoint": endpoint, "staff": staff,
                        "to": fields.get("to") or "en",
                        "think": fields.get("think") == "true",
                        "dpi": int(fields.get("dpi") or 150),
                        "render": fields.get("render", "true") == "true"})
            inbox = job["outdir"] / "in"
            inbox.mkdir(exist_ok=True)
            items = []
            for f in files:
                safe = os.path.basename(f["name"])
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
            endpoint = resolve_endpoint(a.url, body.get("endpoint"))
            if not endpoint:
                self._json({"error": "no working KoboldCpp endpoint"}, 400)
                return
            staff_raw = (body.get("staff") or "").strip()
            staff = probe_endpoint(staff_raw) if staff_raw else None
            keys = [str(k) for k in (body.get("keys") or [])][:200]  # index keys, not raw paths
            scope = body.get("scope") if body.get("scope") in ("cover", "full") else "cover"
            job = new_job(tempfile.mkdtemp(prefix="mtlib_"))
            job.update({"endpoint": endpoint, "staff": staff,
                        "to": body.get("to") or "en", "render": body.get("render") is True,
                        "scope": scope})
            threading.Thread(target=run_library_job, args=(job, keys, endpoint, staff),
                             daemon=True).start()
            job_log(job, f"queued library translation for {len(keys)} item(s)")
            self._json({"id": job["id"]})

        elif path == "/api/config":
            cfg = load_config()
            for k in ("library_dir", "index_path"):
                if fields.get(k):
                    cfg[k] = fields[k]
            save_config(cfg)
            self._json({"ok": True, "config": cfg})

        else:
            self._json({"error": "not found"}, 404)


def _pillow_available():
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def library_items():
    cfg = load_config()
    out = {"items": [], "library_dir": cfg.get("library_dir", "")}
    try:
        idx = json.loads(Path(cfg.get("index_path")).read_text(encoding="utf-8"))
        for k, rec in idx.get("items", {}).items():
            if rec.get("kind", "thumb") != "thumb":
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
      <div class="set"><label>Slot 1 — vision endpoint (KoboldCpp, blank = auto-detect)</label><input id="endpoint" type="text" placeholder="https://….trycloudflare.com"></div>
      <div class="set"><label>Slot 2 — the Translator (optional dedicated translation model URL)</label><input id="staff" type="text" placeholder="http://localhost:5002 (Sakura / GalTransl)"></div>
      <p class="note">Slot 1 reads pages (vision OCR). Slot 2, if set, does the translating — a text-only specialist like Sakura/GalTransl served anywhere.</p>
      <div class="set"><label>Raster DPI (scanned PDFs)</label><input id="dpi" type="number" value="150" min="72" max="400"></div>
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
async function afetch(u,opt){
  const r=await fetch(u,{...opt,headers:{...(opt&&opt.headers||{}),...(tok()?{'X-Translator-Token':tok()}:{})}});
  if(r.status===401){const t=prompt('Translator API token:');if(t){localStorage.setItem('mt_token',t);return afetch(u,opt)}}
  return r;
}
const fmt=n=>n>1048576?(n/1048576).toFixed(1)+' MB':n>1024?(n/1024).toFixed(0)+' KB':n+' B';
afetch('/api/info').then(r=>r.json()).then(info=>{
  $('mode').textContent=info.mode;
  if(info.endpoint){$('ep').textContent='endpoint: '+info.endpoint.replace(/^https?:\/\//,'').slice(0,34);$('ep').classList.add('on');}
  else $('ep').textContent='endpoint: NOT SET — paste URL in settings';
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
  $('queue').innerHTML=queue.map(f=>`<li>${f.name}<span>${fmt(f.size)}</span></li>`).join('')}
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
      <div class="nm">${f.name}<br><span style="color:#71717a">${f.state==='done'?f.pages+'p · '+f.segments+' seg':''}${f.error?'<br>'+f.error:''}</span></div>
      ${f.state==='done'?f.outputs.map(o=>`<a class="dl" href="/api/file?id=${jobId}&name=${encodeURIComponent(o)}">${o.split('.').pop()}</a>`).join(' '):''}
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
  <div class="set"><label>library_dir (folder with your manga)</label><input id="libdir" type="text" placeholder="/path/to/library"></div>
  <div class="set"><label>index.json path</label><input id="libidx" type="text" placeholder="index.json"></div>
  <button class="ghost" id="libsave" style="width:100%">Save & reload library</button>
  <p class="note">Used by the Library tab — browse your indexed items and translate covers/pages into sidecar files.</p>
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
$('libsave').onclick=()=>{
  const fd=new FormData();
  fd.append('library_dir',$('libdir').value.trim());
  fd.append('index_path',$('libidx').value.trim());
  afetch('/api/config',{method:'POST',body:fd}).then(()=>loadLib());
};
function renderLib(items){
  $('licount').textContent=items.length;
  $('lib').innerHTML=items.map(it=>`<div class="card" data-k="${it.key}">
    <img loading="lazy" src="/api/library/thumb?key=${encodeURIComponent(it.thumb)}" onerror="this.style.background='#3f3f46'">
    <div class="t"><p>${it.title}</p><div class="tags">${it.tags.slice(0,6).join(' · ')}</div></div></div>`).join('');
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
          <div class="nm">${f.name}<br><span style="color:#71717a">${f.error||(f.state==='done'&&f.outputs?f.outputs.join(' '):'')}</span></div>
          ${f.state==='done'?(f.outputs||[]).map(o=>`<a class="dl" href="/api/file?id=${jobId}&name=${encodeURIComponent(o)}">${o.split('.').pop()}</a>`).join(' '):''}</li>`).join('');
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
    ap.add_argument("--token", help="require X-Translator-Token header (or ?token=) on /api/* "
                                    "requests — recommended for public tunnels")
    ap.add_argument("--librarian", action="store_true",
                    help="enable the Library tab (needs library_dir + index.json via Settings)")
    a = ap.parse_args()
    Handler.args = a
    ep = resolve_endpoint(a.url)
    print(f"Manga Translator on http://{a.bind}:{a.port}  slot={a.librarian and 'librarian' or 'translator'}", flush=True)
    print(f"  koboldcpp endpoint: {ep or 'NOT FOUND — paste it in the UI settings'}", flush=True)
    if a.librarian:
        cfg = load_config()
        print(f"  library_dir: {cfg.get('library_dir', '(not configured — set in UI)')}", flush=True)
    ThreadingHTTPServer((a.bind, a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
