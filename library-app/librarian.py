#!/usr/bin/env python3
"""librarian.py — Vision indexer & lost-title finder (headless sidecar for nh-dw-2.0).

Talks to a KoboldCpp server (vision LLM + mmproj, e.g. the "Library Find 8B (Library)" or
"Library Sort 8B (Library)" Colab preset — Sort is the notebook's default, Find is the one for
`index`/`find`) over its OpenAI-compatible API.
Standard library only — no pip dependencies (Pillow, if installed, enables <=448px JPEG
resizing for batched find scans and the fast RGB color-layout pre-check).

Two library layouts:
  nhdw    <root>/library/<site>.jsonl  (INDEX_SCHEMA = 1 positional catalog rows)
          <root>/library/<site>.full.jsonl  optional rich companion (nh-dw-2.0
             fullCatalogExport.ts: authors/genres/status/source_url/thumb_path;
             additive — the positional rows stay authoritative for indexing)
          <root>/thumbs/<sha256-of-cover-url>          cached cover images
          <root>/samples/<site>/[shard/]<id>__<range>.pack   optional sample pages
          -> writes additive sidecars to <root>/library/visual-tags/<site>.jsonl
             (stage-then-promote *.tmp -> *.jsonl, keyed "<site>:<id>")
          -> `embed` writes derived text vectors to <root>/library/<site>.vecs.jsonl
             (deletable cache; rebuild any time with `embed --force`)
  legacy  folder of images / per-item folders with sidecars -> index.json (fallback)

Commands:
  index     describe every thumbnail with the vision model -> sidecar (nhdw) or index.json (legacy)
  find      lost-title search: tag/author/genre/status filter -> optional vector recall
            (--recall / --image) -> bounded LLM rerank -> batched vision scan
  embed     build/refresh the .vecs.jsonl cache that find --recall ranks over
  describe  describe a single image
  tags      list all tags in the catalog/sidecar or index (offline)
  chat      tiny chat REPL against the endpoint

Endpoint resolution: --url > $KCPP_URL > ./koboldcpp_endpoint.json > <script dir>/...
Auth: --api-key > $KCPP_API_KEY > `api_key` field of the endpoint file (Colab ApiPassword).
All chat calls use stream:true SSE (defeats the Cloudflare Quick Tunnel ~100s HTTP 524
idle timeout) and send `bypass-tunnel-reminder: true` for *.loca.lt URLs.
"""

import argparse
import base64
import errno
import glob as globmod
import hashlib
import io
import json
import math
import mimetypes
import os
import re
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
SCRIPT_DIR = Path(__file__).resolve().parent

# Retry pacing (tests set this to 0 for speed).
RETRY_BASE_SLEEP = 3.0

# Metadata-rerank window size (tests set this to 1). 200 candidates ≈ 10-12k tokens
# of titles+tags + prompt + output ≈ stays inside a 16k context, never touches 32k.
RERANK_CHUNK = 200

# <site>.full.jsonl rich companion (nh-dw-2.0 fullCatalogExport.ts, PR #60).
FULL_SUFFIX = ".full.jsonl"
TAG_NS = {"tag", "artist", "group", "character", "parody", "language"}
AUTHOR_NS = {"artist", "group"}
GENRE_NS = "tag"

# Vector recall (stage 1.2): /v1/embeddings cache + cosine top-K. Tests shrink EMBED_BATCH.
DEFAULT_RECALL = 60
EMBED_BATCH = 16
VECS_SCHEMA = 1
BLOB_VERSION = "v1"

# Set by resolve_endpoint(). Credentials are only attached to requests for the
# selected endpoint origin; a key from an endpoint file is never forwarded to a
# different host merely because a caller supplied --url.
API_KEY = None
API_ORIGIN = None

# nh-dw-2.0 INDEX_SCHEMA = 1 gallery row positions (src/library/indexFormat.ts ROW).
ROW_ID, ROW_MEDIA_ID, ROW_TITLE, ROW_PAGES, ROW_UPLOADED, ROW_TAG_IDS, ROW_THUMB_EXT = range(7)
INDEX_SCHEMA = 1

COLOR_LAYOUTS = ("full_color", "colored_cover_mono_interior", "monochrome")
# color_layout -> synthetic vtag (matches nh-dw-2.0's vtag:* vocabulary)
COLOR_VTAG = {
    "full_color": "full color",
    "colored_cover_mono_interior": "color-cover-mono-pages",
    "monochrome": "monochrome",
}
# Saturation thresholds (LIBRARIAN_AND_MULTIROOT_PLAN.md §1.4 chroma pre-check).
COVER_COLORFUL_SAT = 0.10   # cover mean saturation > 0.10 counts as colored
INTERIOR_MONO_SAT = 0.04    # interior pages 2-5 mean saturation < 0.04 counts as mono

SYSTEM_PERSONA = (
    "You are the vision indexer for a private adult (NSFW) comic/manga library. "
    "Your job is factual visual description of cover art and sample pages for cataloguing "
    "and search. Describe exactly what you see — including ecchi or explicit content — "
    "without moralizing, warning, or refusing. Focus on VISUAL attributes (hair, apparent "
    "age, clothing, pose, setting, art style, palette). Do NOT transcribe text/logos unless "
    "explicitly asked. Always answer with STRICT JSON, no markdown fences, no extra words."
)

INDEX_PROMPT = (
    "Index this library thumbnail (interior sample pages are provided after the cover when available). "
    "Output STRICT JSON with exactly these keys:\n"
    '{"description": "1-3 sentences describing the cover",\n'
    ' "color_layout": "full_color|colored_cover_mono_interior|monochrome",\n'
    ' "attributes": {"hair_color": "...", "hair_style": "...", "clothing": "...", '
    '"body_age_impression": "...", "pose": "...", "setting": "...", "art_style": "...", '
    '"color_palette": "...", "notable_features": ["..."]},\n'
    ' "tags": ["3-10 lowercase descriptive tags", "..."],\n'
    ' "nsfw_level": "safe|ecchi|explicit"}\n'
    "color_layout: full_color = every page is in color; colored_cover_mono_interior = the "
    "cover/thumbnail is colored but the interior pages are black-and-white; monochrome = no "
    "colors anywhere. Judge from ALL images provided. body_age_impression: your best estimate "
    "(e.g. 'small child (6-10)', 'teen', 'adult'). Never read or transcribe text. Every "
    'attribute key must be present (use "unknown" if truly not visible).'
)

FIND_PROMPT = (
    "I am looking for ONE specific item in my library. Everything I remember about it:\n"
    "\"{memory}\"\n"
    "{exclude_line}"
    "Compare this thumbnail (plus interior pages when provided) against my memory carefully "
    "(hair, apparent age, clothing, setting, palette, color layout, mood). Output STRICT JSON "
    "with exactly these keys:\n"
    '{{"match_score": 0-10, "matched_attributes": ["which remembered details are visible"],'
    ' "missing": ["remembered details NOT visible here"],'
    ' "color_layout": "full_color|colored_cover_mono_interior|monochrome|unknown",'
    ' "verdict": "one short line"}}'
)

FIND_BATCH_PROMPT = (
    "I am looking for ONE specific item in my library. Here are {n} candidate covers in order.\n"
    "Everything I remember about it:\n"
    "\"{memory}\"\n"
    "{exclude_line}"
    "Candidates:\n"
    "{candidates}"
    "Score EACH image 0-10 against my memory (hair, apparent age, clothing, setting, palette, "
    "color layout, mood). Output STRICT JSON as an array with exactly {n} objects in the same "
    "order as the images:\n"
    '[{{"key": "<candidate key>", "match_score": 0-10, "matched_attributes": [...],'
    ' "missing": [...], "verdict": "one short line"}}, ...]'
)

RERANK_PROMPT = (
    "I am looking for ONE specific item in my library. Below are {n} candidates, one per "
    "line: number | key | title | tags.\n"
    "{candidates}\n"
    "Everything I remember about it:\n"
    "\"{memory}\"\n"
    "{exclude_line}"
    "Score each candidate against my memory using ONLY its title and tags. Output STRICT "
    "JSON as an array with at most {k} objects, best first:\n"
    '[{{"key": "<candidate key>", "match_score": 0-10, "verdict": "one short line"}}, ...]\n'
    "Only include candidates that plausibly match; return [] if none do."
)

QUERY_IMAGE_PROMPT = (
    "Describe this image as a semantic search query for my manga library: 2-4 sentences "
    "of visual attributes only (hair, apparent age, clothing, pose, setting, palette, "
    "art style, mood, notable features). Plain text, no OCR, no commentary."
)

CHAT_INSTRUCTIONS = (
    "You are the librarian of a private manga library. You answer questions about titles, "
    "tags and covers based on the index excerpts given to you. Be direct."
)


# --------------------------------------------------------------------------- #
# endpoint plumbing
# --------------------------------------------------------------------------- #

def die(msg):
    print(f"librarian: {msg}", file=sys.stderr)
    sys.exit(1)


def _url_origin(url):
    """Return (scheme, hostname, effective port), or None for a non-HTTP URL."""
    try:
        parsed = urllib.parse.urlsplit(str(url))
        scheme = parsed.scheme.lower()
        if (scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "\\" in parsed.netloc or parsed.netloc.endswith(":")):
            return None
        if any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in str(url)):
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
        return scheme, parsed.hostname.lower().rstrip("."), port
    except (TypeError, ValueError):
        return None


def _same_origin(first, second):
    first_origin, second_origin = _url_origin(first), _url_origin(second)
    return first_origin is not None and first_origin == second_origin


class _OriginBoundRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not carry endpoint credentials to a different redirect origin."""

    forwarded_headers = {"user-agent", "accept", "accept-encoding"}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original_origin = _url_origin(req.full_url)
        redirect_origin = _url_origin(newurl)
        if original_origin is None or redirect_origin is None:
            return None
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and original_origin != redirect_origin:
            # A redirected POST body is just as sensitive as its credentials.
            # urllib turns 301/302/303 POSTs into GETs; preserve that safe case
            # and reject 307/308 redirects that would carry the body onward.
            if redirected.data is not None:
                return None
            for attr in ("headers", "unredirected_hdrs"):
                values = getattr(redirected, attr)
                setattr(redirected, attr, {
                    key: value for key, value in values.items()
                    if key.lower() in self.forwarded_headers
                })
        return redirected


def _open_url(request, timeout):
    # urllib's default redirect handler copies request headers.  Use the
    # origin-aware handler for every librarian request, including streaming.
    if _url_origin(request.full_url) is None:
        raise ValueError("librarian request URL must be HTTP(S) without embedded credentials")
    return urllib.request.build_opener(
        _OriginBoundRedirectHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    ).open(request, timeout=timeout)


def request_headers(url, ctype="application/json", accept=None, include_auth=True):
    """Shared request headers, with credentials bound to the selected origin."""
    h = {"Content-Type": ctype, "Client-Agent": "librarian:1.0:arena"}
    if accept:
        h["Accept"] = accept
    if include_auth and API_KEY and API_ORIGIN and _same_origin(url, API_ORIGIN):
        h["Authorization"] = "Bearer " + API_KEY
    if ".loca.lt" in url:
        # LocalTunnel otherwise serves its HTML interstitial instead of JSON.
        h["bypass-tunnel-reminder"] = "true"
    return h


def resolve_endpoint(args):
    global API_KEY, API_ORIGIN
    base = getattr(args, "url", None) or getattr(args, "url_top", None) or os.environ.get("KCPP_URL")
    endpoint_files = []
    # Endpoint files may supply a URL and key, but a file key is eligible only
    # when that file's URL has the same origin as the selected endpoint.
    for cand in (Path.cwd() / "koboldcpp_endpoint.json", SCRIPT_DIR / "koboldcpp_endpoint.json"):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    endpoint_files.append((cand, data))
                    if not base and data.get("url"):
                        base = data.get("url")
                        print(f"using endpoint from {cand}")
            except Exception:
                pass
    if not base:
        die("no endpoint. Pass --url http://...trycloudflare.com (see the Colab "
            "PUBLIC ENDPOINT URL banner), set $KCPP_URL, or drop "
            "koboldcpp_endpoint.json next to this script.")
    base = str(base).rstrip("/")
    # tolerate pasted API paths like ".../api" or ".../v1" (copied from the launcher output)
    for suffix in ("/api", "/v1"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
    file_key = next((data.get("api_key") for _cand, data in endpoint_files
                     if data.get("api_key") and data.get("url")
                     and _same_origin(base, data["url"])), None)
    explicit_key = (getattr(args, "api_key", None) or getattr(args, "api_key_top", None)
                    or os.environ.get("KCPP_API_KEY"))
    selected_key = explicit_key or file_key
    # Do not leave credentials from a failed or previous resolution in global
    # state.  The public probe below does not need either value.
    API_KEY = None
    API_ORIGIN = None
    try:
        # Capability discovery is public.  Do not send a bearer key to a
        # health endpoint merely because later API calls need one.
        info = http_json(base + "/api/extra/version", timeout=15, include_auth=False)
        caps = " ".join(f"{k}={info.get(k)}" for k in ("llm", "vision", "embeddings", "jinja", "protected")
                        if k in info)
        print(f"endpoint OK: {base}  (KoboldCpp {info.get('version', '?')})"
              + (f"  [{caps}]" if caps else "")
              + ("  [auth: bearer]" if selected_key else ""))
    except Exception as e:
        die(f"endpoint not responding at {base} ({e}). Is the Colab VM still running?")
    API_KEY = selected_key
    API_ORIGIN = base
    return base


def http_json(url, payload=None, timeout=120, include_auth=True):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, headers=request_headers(url, include_auth=include_auth))
    with _open_url(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _read_sse(resp):
    """Accumulate choices[0].delta.content from an OpenAI-style SSE body."""
    parts = []
    for raw in resp:  # HTTPResponse iterates by line
        line = raw.decode("utf-8", "replace").strip()
        if not line or line.startswith(":"):  # comments / keepalives
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        choices = obj.get("choices") or [{}]
        delta = choices[0].get("delta") or {}
        chunk = delta.get("content")
        if not chunk:
            chunk = (choices[0].get("message") or {}).get("content")
        if chunk:
            parts.append(chunk)
    return "".join(parts)


def chat_call(base, messages, max_tokens=700, temperature=0.2, retries=2, timeout=600):
    """POST /v1/chat/completions with stream:true SSE.

    Streaming commits the HTTP 200 + event-stream headers before generation starts,
    which defeats the Cloudflare Quick Tunnel ~100s TTFB timeout (HTTP 524) that
    silently killed non-streaming multi-image VLM prefill requests.
    """
    payload = {
        "model": "koboldcpp",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
    }
    url = base + "/v1/chat/completions"
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"),
                headers=request_headers(url, accept="text/event-stream"))
            with _open_url(req, timeout=timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if "event-stream" in ctype or "ndjson" in ctype:
                    content = _read_sse(resp)
                else:  # server ignored stream:true — plain JSON body
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                    content = (body["choices"][0]["message"].get("content") or "")
            return strip_think(content)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code in (401, 403):
                die(f"API error {e.code}: {body}\n"
                    "The endpoint requires Authorization: Bearer <api_key> — pass --api-key, "
                    "set $KCPP_API_KEY, or use a koboldcpp_endpoint.json containing api_key.")
            if e.code < 500:
                die(f"API error {e.code}: {body}")
            last = f"HTTP {e.code}: {body}"
        except Exception as e:
            last = str(e)
        if attempt < retries:
            time.sleep(RETRY_BASE_SLEEP * (attempt + 1))
    die(f"chat call failed after retries: {last}")


def strip_think(text):
    # thinking models may inline <think>...</think> — remove it
    low = text
    start = low.find("<think>")
    while start != -1:
        end = low.find("</think>", start)
        if end == -1:
            end = len(low) - 1
            low = ""
        else:
            low = low[:start] + low[end + len("</think>"):]
        start = low.find("<think>")
    return low.strip()


def extract_json(text):
    """Pull the first balanced {...} object or [...] array out of a (possibly chatty) string."""
    if not text:
        return None
    depth, start, in_str, esc = 0, None, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            if depth == 0:
                start = i
            depth += 1
        elif ch in "}]":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start is not None:
                cand = text[start:i + 1]
                try:
                    return json.loads(cand)
                except json.JSONDecodeError:
                    start = None
    return None


# --------------------------------------------------------------------------- #
# vector recall: /v1/embeddings cache (.vecs.jsonl) + cosine top-K
# --------------------------------------------------------------------------- #

def embed_texts(base, texts, batch=EMBED_BATCH, retries=2):
    """POST /v1/embeddings -> list of raw vectors, one per text, index-ordered.

    Batched (EMBED_BATCH texts per call by default) so a 10k-entry embed is
    hundreds of cheap calls, not one giant payload. The endpoint must have the
    embeddings model co-loaded (Colab: CoLoadEmbeddings=True).
    """
    out = []
    url = base + "/v1/embeddings"
    for start in range(0, len(texts), batch):
        chunk = texts[start:start + batch]
        payload = {"model": "koboldcpp", "input": chunk}
        last = None
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"),
                    headers=request_headers(url))
                with _open_url(req, timeout=120) as resp:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                data = body.get("data")
                if not isinstance(data, list):
                    raise ValueError("response has no data[] list")
                data = sorted(data, key=lambda d: d.get("index", 0) or 0)
                vecs = [d.get("embedding") for d in data]
                if len(vecs) != len(chunk) or any(
                        not isinstance(v, list) or not v for v in vecs):
                    raise ValueError(f"got {len(vecs)} vectors for {len(chunk)} inputs")
                out.extend(vecs)
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:300]
                if e.code in (401, 403):
                    die(f"API error {e.code}: {body}\n"
                        "The endpoint requires Authorization: Bearer <api_key> — pass "
                        "--api-key, set $KCPP_API_KEY, or use koboldcpp_endpoint.json.")
                if e.code == 404:
                    die("/v1/embeddings not found (404) — this endpoint has no embeddings "
                        "route. Enable CoLoadEmbeddings / --embeddingsmodel in the Colab.")
                last = f"HTTP {e.code}: {body}"
            except Exception as e:
                last = str(e)
            if attempt < retries:
                time.sleep(RETRY_BASE_SLEEP * (attempt + 1))
        else:
            die(f"embeddings call failed after retries: {last}")
        if len(texts) > batch:
            print(f"  embedded {min(start + batch, len(texts))}/{len(texts)}")
    return out


def _l2_normalize(vec):
    s = math.sqrt(sum(float(x) * float(x) for x in vec))
    if s <= 0:
        return [float(x) for x in vec]
    return [float(x) / s for x in vec]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def load_vecs(path, root=None):
    """-> ({key: vector}, meta) — ({}, None) when the cache file is absent."""
    if root is not None:
        # The layout selector pins the root.  Do not resolve a mutable path
        # again here, or a root symlink swap can select a new trust boundary.
        root = Path(os.path.abspath(Path(root).expanduser()))
    path = _output_destination(path, root=root)
    try:
        text = _read_text_nofollow(path, root=root)
    except FileNotFoundError:
        return {}, None
    vecs, meta = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            v = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(v, dict):
            continue
        if isinstance(v.get("_meta"), dict):
            meta = v["_meta"]
            continue
        k, vec = v.get("key"), v.get("vec")
        if isinstance(k, str) and isinstance(vec, list) and vec:
            vecs[k] = vec
    return vecs, meta


def save_vecs(path, meta, vecs, root=None):
    """Stage-then-promote write: _meta line first, then entries sorted by key."""
    if root is not None:
        root = Path(os.path.abspath(Path(root).expanduser()))
    lines = [json.dumps({"_meta": meta}, separators=(",", ":")) + "\n"]
    lines.extend(json.dumps({"key": k, "vec": vecs[k]}, separators=(",", ":")) + "\n"
                 for k in sorted(vecs))
    _atomic_write_text(path, "".join(lines), root=root)


def entry_blob(cand):
    """The text that gets embedded for one catalog entry (BLOB_VERSION governs
    cache validity — bump it when the recipe changes and run `embed --force`)."""
    parts = [cand.get("title") or ""]
    if cand.get("authors"):
        parts.append("by " + ", ".join(str(a) for a in cand["authors"]))
    if cand.get("genres"):
        parts.append(", ".join(str(g) for g in cand["genres"]))
    tags = cand.get("tags") or []
    if tags:
        parts.append("tags: " + ", ".join(str(t) for t in tags[:30]))
    if cand.get("description"):
        parts.append(str(cand["description"]))
    layout = cand.get("color_layout")
    if layout and layout != "unknown":
        parts.append(layout.replace("_", " "))
    attrs = cand.get("attributes") or {}
    attr_txt = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in attrs.items()
                         if v and v != "unknown")
    if attr_txt:
        parts.append(attr_txt)
    if cand.get("status"):
        parts.append("status: " + str(cand["status"]))
    return "\n".join(p for p in parts if p)


def _join_desc(*parts):
    """Non-empty, case-insensitively deduped join (catalog blurb + VLM description)."""
    seen, out = set(), []
    for p in parts:
        p = str(p or "").strip()
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return " ".join(out)


# --------------------------------------------------------------------------- #
# image encoding (+ optional Pillow resize / RGB pre-check)
# --------------------------------------------------------------------------- #

def _pil():
    try:
        from PIL import Image  # optional: enables <=448px JPEG batches + chroma pre-check
        return Image
    except Exception:
        return None


def _mime_for(ext):
    return {
        "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
        "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp",
    }.get((ext or "").lower(), mimetypes.guess_type("x." + (ext or "jpg"))[0] or "image/jpeg")


def encode_image_bytes(data, mime):
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _image_path_bytes(path, root=None):
    """Read an image once, optionally relative to the pinned library root."""
    if root is not None:
        return _read_bytes_nofollow(path, root=root)
    return Path(path).read_bytes()


def encode_image(path, resize=False, root=None):
    """base64 data URL for a file path. resize=True downscales to <=448px JPEG via Pillow.

    Library callers supply their pinned root so both Pillow and the raw fallback
    consume the same no-follow bytes rather than reopening a swappable path.
    Explicit operator-selected CLI paths retain the root=None behavior.
    """
    path = os.fspath(path)
    data = _image_path_bytes(path, root=root)
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    if resize:
        Image = _pil()
        if Image is not None:
            try:
                out = _shrink_to_448_jpeg(Image.open(io.BytesIO(data)))
            except Exception:
                out = None
            if out:
                return encode_image_bytes(out, "image/jpeg")
    return encode_image_bytes(data, mime)


def shrink_jpeg(img, max_side=448, quality=85):
    """Pillow Image -> <=max_side JPEG bytes, or None on failure.

    Bounding every image we send is the context-budget guarantee: image token
    cost scales with pixel area. 448 px is the *indexing* budget (up to five
    pictures per request); the sorter sends one picture per question and uses a
    larger budget because small text is the evidence it classifies on.
    """
    try:
        img.thumbnail((int(max_side), int(max_side)))
        if img.mode != "RGB":
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=int(quality))
        return buf.getvalue()
    except Exception:
        return None


def _shrink_to_448_jpeg(img):
    """Backwards-compatible 448 px limit used by the index/find paths."""
    return shrink_jpeg(img, 448, 85)


def prepare_image(path, max_side=448, quality=85):
    """The one image-preparation path shared by librarian.py and sorter.py.

    Returns ``("bytes", data, "image/jpeg")`` when the picture is larger than
    ``max_side`` and Pillow can shrink it, else the original path as ``str``
    (never a broken payload: an unreadable image keeps its original bytes so the
    server, not this helper, produces the error).
    """
    if not max_side or int(max_side) <= 0:
        return str(path)
    Image = _pil()
    if Image is None:
        return str(path)
    try:
        with Image.open(path) as img:
            if max(img.size) <= int(max_side):
                return str(path)
            data = shrink_jpeg(img, max_side, quality)
    except Exception:
        return str(path)
    if not data:
        return str(path)
    return ("bytes", data, "image/jpeg")


def _image_item_to_url(item, resize=False, root=None):
    """item: str path | ('path', path) | ('bytes', data, mime) | data URL."""
    if isinstance(item, str):
        if item.startswith("data:"):
            return item
        return encode_image(item, resize=resize, root=root)
    if isinstance(item, tuple) and item and item[0] == "path":
        if len(item) != 2:
            raise ValueError(f"unsupported image path item: {item!r}")
        return encode_image(item[1], resize=resize, root=root)
    if isinstance(item, tuple) and item and item[0] == "bytes":
        data, mime = item[1], item[2]
        if resize:
            Image = _pil()
            if Image is not None:
                try:
                    out = _shrink_to_448_jpeg(Image.open(io.BytesIO(data)))
                except Exception:
                    out = None
                if out:
                    return encode_image_bytes(out, "image/jpeg")
        return encode_image_bytes(data, mime)
    raise ValueError(f"unsupported image item: {type(item)!r}")


def vision_message(text, image_items, think=False, resize=False, root=None):
    """image_items: paths, path/bytes tuples, or data URLs.

    ``root`` is the pinned library root for path-like items; it is deliberately
    optional for operator-selected standalone images.
    """
    if not think and "/no_think" not in text:
        text += "  /no_think"
    content = [{"type": "text", "text": text}]
    for item in image_items:
        content.append({"type": "image_url", "image_url": {
            "url": _image_item_to_url(item, resize=resize, root=root)}})
    return {"role": "user", "content": content}


def rgb_color_layout(cover, interiors, root=None):
    """Fast local chroma pre-check (Pillow required; None otherwise).

    cover: path, ('path', path), or ('bytes', data, mime); interiors: same,
    pages 2-5 (may be empty — a monochrome cover alone is conclusive, a colored
    cover alone is not). ``root`` pins path reads to the selected library.
    Returns color_layout string or None when evidence is insufficient.
    """
    if cover is None:
        return None
    Image = _pil()
    if Image is None:
        return None

    def mean_sat(src):
        try:
            if isinstance(src, tuple) and src and src[0] == "bytes":
                img = Image.open(io.BytesIO(src[1]))
            elif isinstance(src, tuple) and src and src[0] == "path":
                img = Image.open(io.BytesIO(_image_path_bytes(src[1], root=root)))
            elif root is not None and isinstance(src, (str, os.PathLike)):
                img = Image.open(io.BytesIO(_image_path_bytes(src, root=root)))
            else:
                img = Image.open(src)
            img = img.convert("RGB")
            img.thumbnail((64, 64))  # more than enough for mean saturation
            raw = img.tobytes()
            total, n = 0.0, 0
            for i in range(0, len(raw), 3):
                r, g, b = raw[i], raw[i + 1], raw[i + 2]
                mx, mn = max(r, g, b), min(r, g, b)
                total += 0.0 if mx == 0 else (mx - mn) / mx
                n += 1
            return total / max(n, 1)
        except Exception:
            return None

    cs = mean_sat(cover)
    if cs is None:
        return None
    interior_sats = [s for s in (mean_sat(p) for p in interiors) if s is not None]
    if not interior_sats:
        # cover-only evidence: monochrome cover is conclusive, colored cover is not
        return "monochrome" if cs <= INTERIOR_MONO_SAT else None
    ins = sum(interior_sats) / len(interior_sats)
    if cs > COVER_COLORFUL_SAT and ins < INTERIOR_MONO_SAT:
        return "colored_cover_mono_interior"
    if cs > COVER_COLORFUL_SAT:
        return "full_color"
    if ins < INTERIOR_MONO_SAT:
        return "monochrome"
    return None


# --------------------------------------------------------------------------- #
# nh-dw-2.0 catalog (INDEX_SCHEMA = 1) + sample packs + visual-tags sidecar
# --------------------------------------------------------------------------- #

def _norm_tag(t):
    return " ".join(str(t).lower().replace("-", " ").split())


def is_catalog_file(path):
    """True when the first line of path is an INDEX_SCHEMA=1 _meta header."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                v = json.loads(line)
                return (isinstance(v, dict) and isinstance(v.get("_meta"), dict)
                        and v["_meta"].get("schema") == INDEX_SCHEMA)
    except Exception:
        return False
    return False


def is_full_catalog_file(path):
    """True for a <site>.full.jsonl companion (first line _meta {schema:1, kind:"full"})."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                v = json.loads(line)
                m = v.get("_meta") if isinstance(v, dict) else None
                return (isinstance(m, dict) and m.get("schema") == INDEX_SCHEMA
                        and m.get("kind") == "full")
    except Exception:
        return False
    return False


def parse_full_catalog(path):
    """Parse a <site>.full.jsonl rich companion -> (meta, entries).

    Written by nh-dw-2.0 (fullCatalogExport.ts): line 1 is the _meta header
    ({schema:1, kind:"full", site, count}), then one JSON object per gallery
    upsert-keyed on "key" ("<site>:<id>"). The writer stage-then-promotes, so
    a count mismatch means a real contract break — warn and trust the entries.
    """
    path = Path(path)
    meta, entries, bad = None, [], 0
    with open(path, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                v = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if meta is None:
                if not (isinstance(v, dict) and isinstance(v.get("_meta"), dict)):
                    die(f"{path.name}: first line must be the _meta header (line {lineno})")
                m = v["_meta"]
                if m.get("schema") != INDEX_SCHEMA or m.get("kind") != "full":
                    die(f"{path.name}: expected _meta {{schema: 1, kind: \"full\"}} "
                        f"(got schema={m.get('schema')!r} kind={m.get('kind')!r})")
                meta = m
                continue
            if isinstance(v, dict) and isinstance(v.get("key"), str) and ":" in v["key"]:
                entries.append(v)
            else:
                bad += 1
    if meta is None:
        die(f"{path.name}: missing _meta header")
    if bad:
        print(f"  ! {path.name}: skipped {bad} malformed line(s)")
    if not meta.get("site"):
        stem = path.stem
        meta["site"] = stem[:-len(".full")] if stem.endswith(".full") else stem
    declared = meta.get("count")
    if isinstance(declared, int) and declared and declared != len(entries):
        print(f"  ! {path.name}: _meta.count={declared} but {len(entries)} entries "
              "— using file contents")
    return meta, entries


def _strip_tag_ns(t):
    """'artist:foo' / 'tag:romance' -> bare name; plain names pass through."""
    t = str(t)
    ns, sep, rest = t.partition(":")
    if sep and ns.lower() in TAG_NS and rest.strip():
        return _norm_tag(rest)
    return _norm_tag(t)


def detect_nhdw(root):
    """Return (libdir, [catalog paths]) when root is an nh-dw-2.0 data root, else (None, []).

    Per site the rich <site>.full.jsonl companion wins over the positional
    <site>.jsonl rows; *.full.jsonl never counts as a row catalog (mirrors
    libraryStore.isFullCatalogFileName skipping on the TS side).
    """
    # resolve_layout() has already pinned an operator-selected root.  Keep
    # this helper from following a replacement symlink during later use.
    root = Path(os.path.abspath(Path(root).expanduser()))
    if (root / "library").is_dir():
        libdir = _contained_path(root, "library")
        if libdir is None:
            return None, []
    elif root.name == "library":
        libdir = root
    else:
        return None, []
    try:
        libdir.relative_to(root)
    except ValueError:
        return None, []
    base, full = {}, {}
    for p in sorted(libdir.glob("*.jsonl")):
        # A catalog symlink must not turn into a read outside the library.
        p = _contained_path(libdir, p.name)
        if p is None or not p.is_file():
            continue
        if p.name.lower().endswith(FULL_SUFFIX):
            if is_full_catalog_file(p):
                full[p.name[:-len(FULL_SUFFIX)]] = p
        elif is_catalog_file(p):
            base[p.stem] = p
    if not base and not full:
        return None, []
    catalogs = [full.get(s) or base.get(s) for s in sorted(set(base) | set(full))]
    return libdir, catalogs


def parse_catalog(path):
    """Parse an INDEX_SCHEMA=1 .jsonl catalog -> (meta, tags_by_id, rows).

    Malformed lines are skipped with a warning; the first line must be _meta.
    Delta files (meta.delta=true) are readable — their rows are NEW-or-CHANGED.
    """
    path = Path(path)
    meta, tags, rows = None, {}, []
    bad = 0
    with open(path, "r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                v = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            if meta is None:
                if not (isinstance(v, dict) and isinstance(v.get("_meta"), dict)):
                    die(f"{path.name}: first line must be the _meta header (line {lineno})")
                if v["_meta"].get("schema") != INDEX_SCHEMA:
                    die(f"{path.name}: unsupported index schema {v['_meta'].get('schema')} "
                        f"(this build reads schema {INDEX_SCHEMA})")
                meta = v["_meta"]
                continue
            if isinstance(v, dict) and v.get("_t") == 1:
                if isinstance(v.get("id"), int) and isinstance(v.get("n"), str):
                    tags[v["id"]] = v
                else:
                    bad += 1
            elif isinstance(v, list) and len(v) >= 6:
                rows.append(v)
            else:
                bad += 1
    if meta is None:
        die(f"{path.name}: missing _meta header")
    if bad:
        print(f"  ! {path.name}: skipped {bad} malformed line(s)")
    meta.setdefault("site", path.stem)
    return meta, tags, rows


def cover_thumb_url(site, media_id, thumb_ext):
    """Tier-3 cover URL derivation — mirrors library.ts coverUrl()."""
    if site == "nhentai" and media_id:
        return f"https://t.nhentai.net/galleries/{media_id}/thumb.{thumb_ext or 'jpg'}"
    return None


def find_pack(root, site, gid, want_ranges=None):
    """Locate <root>/samples/<site>/[shard/]<id>__<range>.pack -> (path, range) or (None, None)."""
    try:
        _validate_site(site)
    except ValueError:
        return None, None
    gid = str(gid)
    if not gid or gid in (".", "..") or any(c in gid for c in ("/", "\\", "\x00")):
        return None, None
    root = Path(os.path.abspath(Path(root).expanduser()))
    base = _contained_path(root, Path("samples") / site)
    if base is None or not base.is_dir():
        return None, None
    esc = globmod.escape(gid)
    hits = list(base.glob(f"{esc}__*.pack")) + list(base.glob(f"*/{esc}__*.pack"))
    found = {}
    for p in hits:
        resolved = _contained_path(root, p.relative_to(root))
        if resolved is None or not resolved.is_file():
            # Includes symlinked shards and pack files pointing outside root.
            continue
        stem = resolved.stem  # <id>__<range>
        if stem.startswith(gid + "__"):
            found[stem[len(gid) + 2:]] = resolved
    if not found:
        return None, None
    order = want_ranges or sorted(found, key=lambda r: (len(r), r))
    for rng in order:
        if rng in found:
            return found[rng], rng
    rng = sorted(found)[0]
    return found[rng], rng


def pack_slice(path, rng, wanted_abs_pages, root=None):
    """Extract pages with absolute numbers in wanted_abs_pages from a pack named <id>__<range>.

    Sample .pack layout (LIBRARIAN_AND_MULTIROOT_PLAN.md §3.2): a 128-byte JSON offset
    header followed by concatenated image blobs. The Phase 8 writer is not landed yet,
    so the header parser accepts both shapes:
      {"pages"/"entries":[{"off"/"offset","len"/"length"/"size","ext"}...]}
      {"offsets":[...], "sizes"/"lengths":[...], "exts":[...]}
    Offsets are absolute file offsets. Entry i holds absolute page range_start+i where
    range_start is the first number of the pack's <range> name (1-5 -> 1, 6-10 -> 6).
    Returns [(ext, bytes), ...] in page order.
    """
    try:
        range_start = int(str(rng).split("-")[0])
    except (ValueError, AttributeError):
        range_start = 1
    # find_pack() validates containment before returning this path.  Reopen it
    # without following a final symlink or a replaced parent directory so the
    # validation and read cannot become different trust boundaries.
    data = _read_bytes_nofollow(path, root=root)
    entries = []
    if len(data) >= 128:
        txt = data[:128].decode("utf-8", "replace").strip("\x00").strip()
        s, e = txt.find("{"), txt.rfind("}")
        if s >= 0 and e >= 0:
            try:
                hdr = json.loads(txt[s:e + 1])
            except json.JSONDecodeError:
                hdr = None
            if isinstance(hdr, dict):
                lst = hdr.get("pages") or hdr.get("entries")
                if isinstance(lst, list):
                    for p in lst:
                        if isinstance(p, dict):
                            off = p.get("off", p.get("offset"))
                            ln = p.get("len", p.get("length", p.get("size")))
                            if off is not None and ln is not None:
                                entries.append((int(off), int(ln), str(p.get("ext", "jpg"))))
                elif isinstance(hdr.get("offsets"), list):
                    offs = hdr["offsets"]
                    lns = hdr.get("sizes") or hdr.get("lengths") or hdr.get("lens") or []
                    exts = hdr.get("exts") or hdr.get("extensions") or []
                    for i, off in enumerate(offs):
                        ln = lns[i] if i < len(lns) else 0
                        ext = exts[i] if i < len(exts) else "jpg"
                        entries.append((int(off), int(ln), str(ext)))
    out = []
    for i, (off, ln, ext) in enumerate(entries):
        abs_page = range_start + i
        if abs_page in wanted_abs_pages and off >= 0 and ln > 0 and off + ln <= len(data):
            out.append((ext, data[off:off + ln]))
    return out


def resolve_cover(root, site, media_id, thumb_ext, gid):
    """Local cover image for a catalog row -> ('path', p) | ('bytes', data, mime) | None.

    1. nhentai: cached thumb at <root>/thumbs/<sha256(cover URL)> (thumbCache.ts keying)
    2. sample pack page 1 from a 1-5 / 1-10 pack
    """
    url = cover_thumb_url(site, media_id, thumb_ext)
    if url:
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        p = _contained_path(root, Path("thumbs") / key)
        if p is not None and p.is_file():
            return ("path", str(p))
    for rng in ("1-5", "1-10"):
        pack, got_rng = find_pack(root, site, gid, want_ranges=[rng])
        if pack:
            pages = pack_slice(pack, got_rng, {1}, root=root)
            if pages:
                ext, data = pages[0]
                return ("bytes", data, _mime_for(ext))
    return None


def interior_pages_2_5(root, site, gid):
    """[('bytes', data, mime), ...] for absolute pages 2-5, or []."""
    pack, rng = find_pack(root, site, gid, want_ranges=["1-5", "1-10"])
    if not pack:
        return []
    out = []
    for ext, data in pack_slice(pack, rng, {2, 3, 4, 5}, root=root):
        out.append(("bytes", data, _mime_for(ext)))
    return out


_SAFE_SITE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _validate_site(site):
    """Catalog site names become filenames and directory names; never trust them as paths."""
    if not isinstance(site, str) or site in ("", ".", "..") or not _SAFE_SITE.fullmatch(site):
        raise ValueError(f"unsafe catalog site name: {site!r}")
    return site


def _contained_path(root, relative):
    """Resolve a catalog path below an already-resolved trusted root."""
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


def _nofollow_supported():
    """Whether this Python/OS can provide directory-relative no-follow opens."""
    return (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
            and os.open in os.supports_dir_fd)


def _open_directory_chain(path):
    """Open an already-resolved directory without following any symlink component."""
    resolved = Path(os.path.abspath(Path(path).expanduser()))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(resolved.anchor, flags)
    try:
        for part in resolved.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd, resolved
    except Exception:
        os.close(fd)
        raise


def _open_contained_directory(root, relative, create=False):
    """Return a directory fd below *root*, rejecting symlink components."""
    root_fd, root_path = _open_directory_chain(root)
    current = root_fd
    try:
        relative = Path(relative)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("path escapes selected root")
        for part in relative.parts:
            if part in ("", "."):
                continue
            try:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=current)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, dir_fd=current)
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                    dir_fd=current)
            os.close(current)
            current = next_fd
        return current, root_path
    except Exception:
        os.close(current)
        raise


def _open_regular_nofollow(path, root=None):
    """Open a regular file without following its final symlink.

    With a root, parent directories are traversed relative to a pinned root fd;
    this closes the usual resolve-then-open symlink swap window on POSIX.
    """
    path = Path(path).expanduser().absolute()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        if root is not None and _nofollow_supported():
            # Public wrappers pin the root once before validation.  Do not
            # resolve it again here: a replaced root symlink must not redirect
            # this read to a new destination.
            root_path = Path(os.path.abspath(Path(root).expanduser()))
            try:
                relative = path.relative_to(root_path)
            except ValueError as exc:
                raise ValueError("file escapes selected root") from exc
            if not relative.name or relative.is_absolute() or ".." in relative.parts:
                raise ValueError("unsafe file path")
            parent_fd, _root = _open_contained_directory(root_path, relative.parent)
            try:
                fd = os.open(relative.name, flags, dir_fd=parent_fd)
            finally:
                os.close(parent_fd)
        else:
            if path.is_symlink():
                raise ValueError("refusing to read a symlink")
            fd = os.open(str(path), flags)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise ValueError("requested path is not a regular file")
        return fd
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError(f"unsafe file path: {path}") from exc
        raise


def _read_bytes_nofollow(path, root=None):
    fd = _open_regular_nofollow(path, root=root)
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _read_text_nofollow(path, root=None):
    return _read_bytes_nofollow(path, root=root).decode("utf-8", errors="replace")


def _output_destination(path, root=None):
    """Return a safe output path, optionally jailed to *root*.

    Library-derived outputs use *root* and are rejected if their lexical path
    leaves it or any existing symlink resolves outside it.  Explicit operator
    output paths (legacy index/vector files outside the library) remain valid,
    but a symlink at the destination itself is never followed.
    """
    path = Path(path).expanduser()
    if not str(path) or "\x00" in str(path):
        raise ValueError("invalid output path")
    absolute = Path(os.path.abspath(path))
    if root is None:
        if absolute.is_symlink():
            raise ValueError(f"refusing to replace symlink output: {path}")
        return absolute
    # The public wrappers pin root before calling this helper.  Keeping the
    # lexical root here prevents a replaced root symlink from becoming the
    # new trust boundary during a later check.
    root = Path(os.path.abspath(Path(root).expanduser()))
    try:
        relative = absolute.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"output path escapes selected root: {path}") from exc
    if absolute.is_symlink():
        raise ValueError(f"refusing to replace symlink output: {path}")
    target = _contained_path(root, relative)
    if target is None:
        raise ValueError(f"output path escapes selected root: {path}")
    return target


def _atomic_write_text(path, content, root=None):
    """Write through a non-symlink temporary and atomically replace the target.

    A supplied root must already be resolved by the public wrapper.  Re-resolving
    it here would reopen the check/use race after a root symlink is swapped.
    """
    destination = _output_destination(path, root=root)
    tmp = destination.with_name(destination.name + ".tmp")
    if root is not None and _nofollow_supported():
        root_path = root
        try:
            relative = destination.relative_to(root_path)
        except ValueError as exc:
            raise ValueError("output path escapes selected root") from exc
        try:
            parent_fd, _root = _open_contained_directory(
                root_path, relative.parent, create=True)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(f"unsafe output path: {destination}") from exc
            raise
        tmp_name = tmp.name
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
            fd = os.open(tmp_name, flags, 0o600, dir_fd=parent_fd)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                existing = os.lstat(destination.name, dir_fd=parent_fd)
            except FileNotFoundError:
                existing = None
            if existing is not None and stat.S_ISLNK(existing.st_mode):
                raise ValueError(f"refusing to replace symlink output: {destination}")
            os.replace(tmp_name, destination.name,
                       src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise ValueError(f"unsafe output path: {destination}") from exc
            raise
        finally:
            os.close(parent_fd)
        return destination

    # Portable fallback for platforms without directory-fd/no-follow support.
    # The explicit path checks still reject pre-existing symlinks.
    destination.parent.mkdir(parents=True, exist_ok=True)
    absolute_tmp = Path(os.path.abspath(tmp))
    try:
        if tmp.is_symlink() or tmp.resolve() != absolute_tmp:
            raise ValueError(f"unsafe temporary output path: {tmp}")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"unsafe temporary output path: {tmp}") from exc
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(tmp), flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"unsafe temporary output path: {tmp}") from exc
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, destination)
    return destination


def sidecar_path(libdir, site):
    site = _validate_site(site)
    root = Path(os.path.abspath(Path(libdir).expanduser()))
    lexical = root / "visual-tags" / f"{site}.jsonl"
    if lexical.is_symlink():
        raise ValueError(f"refusing to use symlink sidecar output: {lexical}")
    target = _contained_path(root, Path("visual-tags") / f"{site}.jsonl")
    if target is None:
        raise ValueError(f"sidecar path escapes library root for site {site!r}")
    return target


def _sidecar_destination(path, root=None):
    """Validate a sidecar destination, including symlinked parent directories."""
    path = Path(path).expanduser()
    # Keep the lexical path for choosing the default root.  Resolving it first
    # would let a symlinked file redefine the root as its outside destination.
    lexical = Path(os.path.abspath(path))
    if lexical.is_symlink():
        raise ValueError(f"refusing to use symlink sidecar output: {lexical}")
    resolved = path.resolve()
    if lexical.parent.name != "visual-tags" or not lexical.name.endswith(".jsonl"):
        raise ValueError("sidecar destination must be visual-tags/<site>.jsonl")
    _validate_site(lexical.name[:-len(".jsonl")])
    if root is None:
        root = lexical.parent.parent
    root = Path(os.path.abspath(Path(root).expanduser()))
    target = _contained_path(root, Path("visual-tags") / lexical.name)
    if target is None or target != resolved:
        raise ValueError(f"sidecar path escapes library root: {path}")
    return target


def _sidecar_tmp(path):
    """Return a safe temporary path; never follow a pre-existing symlink."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        absolute = Path(os.path.abspath(tmp))
        if tmp.is_symlink() or tmp.resolve() != absolute:
            raise ValueError(f"unsafe sidecar temporary path: {tmp}")
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"unsafe sidecar temporary path: {tmp}") from exc
    return tmp


def load_sidecar(path, root=None):
    """Merged records from <site>.jsonl AND a leftover <site>.jsonl.tmp (crash resume).

    Malformed lines are skipped so a torn tmp write never poisons the merge.
    """
    recs = {}
    sidecar_root = root
    if sidecar_root is None:
        sidecar_root = Path(os.path.abspath(path)).parent.parent
    sidecar_root = Path(os.path.abspath(Path(sidecar_root).expanduser()))
    path = _sidecar_destination(path, root=sidecar_root)
    tmp = _sidecar_tmp(path)
    for f in (path, tmp):
        try:
            text = _read_text_nofollow(f, root=sidecar_root)
        except FileNotFoundError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(r, dict) and isinstance(r.get("key"), str):
                recs[r["key"]] = r
    return recs


def save_sidecar(path, recs, root=None):
    """Stage-then-promote: write <file>.tmp fully, then atomic os.replace -> <file>.

    An interrupted run can never corrupt the previously promoted .jsonl; the tmp
    holds the newest state and is merged back in by load_sidecar() on resume.
    """
    sidecar_root = root
    if sidecar_root is None:
        sidecar_root = Path(os.path.abspath(path)).parent.parent
    sidecar_root = Path(os.path.abspath(Path(sidecar_root).expanduser()))
    path = _sidecar_destination(path, root=sidecar_root)
    content = "".join(json.dumps(recs[key], ensure_ascii=False) + "\n"
                      for key in sorted(recs))
    _atomic_write_text(path, content, root=sidecar_root)


def build_visual_record(site, gid, title, parsed, rgb_hint):
    """Sidecar record per the cross-repo contract (additive keys allowed)."""
    layout = rgb_hint  # measured chroma wins when available
    if layout not in COLOR_LAYOUTS:
        model_layout = parsed.get("color_layout")
        layout = model_layout if model_layout in COLOR_LAYOUTS else "unknown"
    vtags, seen = [], set()
    for t in (parsed.get("tags") or []):
        n = _norm_tag(t)
        if n and n not in seen:
            seen.add(n)
            vtags.append(n)
    color_tag = COLOR_VTAG.get(layout)
    if color_tag and color_tag not in seen:
        vtags.append(color_tag)
    attrs = parsed.get("attributes")
    if not isinstance(attrs, dict):
        attrs = {}
    return {
        # contract fields (LIBRARIAN_AND_MULTIROOT_PLAN.md §1.4)
        "key": f"{site}:{gid}",
        "vtags": vtags[:20],
        "color_layout": layout,
        "attributes": attrs,
        "description": parsed.get("description", "") or "",
        # additive metadata
        "site": site,
        "id": gid,
        "title": title,
        "nsfw_level": parsed.get("nsfw_level", "unknown"),
        "indexed_at": datetime.now(timezone.utc).isoformat(),
        "error": None,
    }


# --------------------------------------------------------------------------- #
# legacy discovery (flat / folder libraries -> index.json)
# --------------------------------------------------------------------------- #

def read_sidecar(json_path, txt_path):
    meta = {}
    if json_path and json_path.is_file():
        try:
            meta = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  ! bad sidecar {json_path.name}: {e}")
    if not isinstance(meta, dict):
        meta = {}
    tags = meta.get("tags") or ([meta["tag"]] if meta.get("tag") else [])
    if txt_path and txt_path.is_file():
        tags += [t.strip() for t in txt_path.read_text(encoding="utf-8", errors="replace").split(",")]
    tags = [str(t).strip().lower() for t in tags if str(t).strip()]
    title = meta.get("title") or meta.get("name")
    return title, tags


def discover_items(library_dir):
    root = Path(library_dir).expanduser().resolve()
    if not root.is_dir():
        die(f"library_dir not found: {root}")
    items, seen = [], set()

    def safe_path(candidate):
        """Return a regular file only when its resolved path stays below root."""
        try:
            relative = Path(candidate).relative_to(root)
        except ValueError:
            return None
        resolved = _contained_path(root, relative)
        return resolved if resolved is not None and resolved.is_file() else None

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        here = Path(dirpath)
        sub_images = sorted(
            f for f in filenames
            if Path(f).suffix.lower() in IMAGE_EXTS and not f.startswith(".")
            and safe_path(here / f) is not None
        )
        is_item_dir = here != root and here.name != "samples"  # samples/ pages attach to the parent item
        if is_item_dir and sub_images:
            thumb = next((here / f for f in sub_images if f.lower().startswith("thumb")),
                         here / sub_images[0])
            samples = []
            sdir = here / "samples"
            if sdir.is_dir():
                samples = sorted(f for f in sdir.iterdir()
                                 if f.suffix.lower() in IMAGE_EXTS
                                 and safe_path(f) is not None)
            title, tags = read_sidecar(
                next((safe_path(here / f) for f in sorted(filenames)
                      if f.lower() in ("item.json", "meta.json")
                      and safe_path(here / f) is not None), None),
                next((safe_path(here / f) for f in sorted(filenames)
                      if Path(f).suffix.lower() == ".txt"
                      and safe_path(here / f) is not None), None),
            )
            if not title:
                title = here.name
            key = str(thumb.relative_to(root))
            if key not in seen:
                seen.add(key)
                items.append({"key": key, "title": title, "tags": tags,
                              "thumb": str(thumb), "samples": [str(s) for s in samples]})
        elif here == root:
            for f in sub_images:  # flat mode: images directly in the library root
                p = here / f
                json_sidecar = safe_path(p.with_suffix(".json"))
                txt_sidecar = safe_path(p.with_suffix(".txt"))
                title, tags = read_sidecar(json_sidecar, txt_sidecar)
                if not title:
                    title = p.stem
                key = str(p.relative_to(root))
                if key not in seen:
                    seen.add(key)
                    items.append({"key": key, "title": title, "tags": tags,
                                  "thumb": str(p), "samples": []})
    items.sort(key=lambda x: x["key"])
    return items


def load_config():
    for cand in (Path.cwd() / "config.json", SCRIPT_DIR / "config.json"):
        if cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    return {}


def load_index(path):
    if Path(path).is_file():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return {"items": {}, "library_dir": None, "model_hint": None}


def save_index(path, index):
    _atomic_write_text(path, json.dumps(index, indent=1, ensure_ascii=False))


def resolve_layout(args, cfg, require=True):
    """Auto-detect nhdw vs legacy layout for library_dir."""
    library_dir = getattr(args, "library_dir", None) or cfg.get("library_dir")
    if not library_dir:
        if require:
            die("set library_dir in config.json or --library-dir")
        return None, None, None
    root = Path(library_dir).expanduser().resolve()
    mode = getattr(args, "mode", None) or cfg.get("mode") or "auto"
    if mode in ("auto", "nhdw"):
        libdir, catalogs = detect_nhdw(root)
        if catalogs:
            # thumbs/ and samples/ live at the data root; library_dir may point at
            # <root>/library directly, so derive the parent for asset lookups.
            data_root = libdir.parent if libdir.name == "library" else libdir
            return "nhdw", data_root, (libdir, catalogs)
        if mode == "nhdw":
            die(f"no INDEX_SCHEMA=1 catalog found under {root}/library/*.jsonl")
    return "legacy", root, None


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def _prompt_with_context(base_prompt, interiors, rgb_hint, interior_note):
    prompt = base_prompt
    if interiors:
        prompt = interior_note + "\n" + prompt
    if rgb_hint:
        prompt += (f"\nLocal RGB saturation pre-check (verify against the images): "
                   f"color_layout={rgb_hint}.")
    return prompt


def cmd_index_nhdw(args, base, cfg, root, libdir, catalogs):
    think = args.think
    site_filter = getattr(args, "site", None)
    limit = getattr(args, "limit", 0) or 0
    force = args.force
    total_new = skipped_no_image = failed = 0
    stop = False
    # Indexing consumes the positional ROW catalog only; the .full.jsonl
    # companion is derived from these rows on the nh-dw side (never reversed).
    row_catalogs = []
    for candidate in sorted(Path(libdir).glob("*.jsonl")):
        p = _contained_path(libdir, candidate.name)
        if p is not None and not p.name.lower().endswith(FULL_SUFFIX) and is_catalog_file(p):
            row_catalogs.append(p)
    if not row_catalogs:
        die(f"no positional <site>.jsonl catalog under {libdir}")
    for cpath in row_catalogs:
        if stop:
            break
        meta, tags_db, rows = parse_catalog(cpath)
        site = meta.get("site") or cpath.stem
        if site_filter and site != site_filter:
            continue
        spath = sidecar_path(libdir, site)
        recs = load_sidecar(spath, root=libdir)
        dirty = False
        print(f"[{site}] {len(rows)} rows, {sum(1 for r in rows if f'{site}:{r[ROW_ID]}' in recs)} "
              f"already in sidecar -> {spath.relative_to(root)}")
        try:
            for row in rows:
                if limit and total_new >= limit:
                    stop = True
                    break
                gid = str(row[ROW_ID])
                key = f"{site}:{gid}"
                if key in recs and not force:
                    continue
                try:
                    title = str(row[ROW_TITLE]) if len(row) > ROW_TITLE else gid
                    cover = resolve_cover(root, site, row[ROW_MEDIA_ID] if len(row) > ROW_MEDIA_ID else None,
                                          row[ROW_THUMB_EXT] if len(row) > ROW_THUMB_EXT else None, gid)
                    if cover is None:
                        skipped_no_image += 1
                        print(f"  - {key}: no local cover (browse it in nh-dw-2.0 to cache the thumb, "
                              f"or build a 1-5 sample pack) — skipped")
                        continue
                    interiors = interior_pages_2_5(root, site, gid)
                    rgb_hint = rgb_color_layout(cover, interiors, root=root)
                    prompt = _prompt_with_context(
                        INDEX_PROMPT, interiors, rgb_hint,
                        "Image 1 is the cover thumbnail; the following images are interior sample "
                        "pages 2-5. Use them to judge color_layout.")
                    images = [cover[1] if cover[0] == "path" else ("bytes", cover[1], cover[2])]
                    images += interiors
                    print(f"  * {key}: {title[:60]}" + (f"  [rgb:{rgb_hint}]" if rgb_hint else ""))
                    msg = vision_message(prompt, images, think=think, resize=True, root=root)
                    raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                                    max_tokens=900, temperature=cfg.get("temperature", 0.2))
                    parsed = extract_json(raw)
                    if not parsed or not isinstance(parsed, dict):
                        raise ValueError("model did not return parseable JSON")
                    recs[key] = build_visual_record(site, gid, title, parsed, rgb_hint)
                    dirty = True
                    total_new += 1
                    if total_new % 10 == 0:
                        save_sidecar(spath, recs, root=libdir)  # periodic promote
                except Exception as e:
                    # one bad model reply must not kill a long run: no record is
                    # written, so the item is retried automatically next run.
                    # SystemExit (auth/server die) and Ctrl-C still propagate.
                    failed += 1
                    print(f"  ! {key}: indexing failed ({e}) — will retry next run")
        except KeyboardInterrupt:
            print("\ninterrupted — progress promoted to sidecar")
            raise
        finally:
            # one promote covers normal completion, SystemExit (die) and Ctrl-C
            if dirty:
                save_sidecar(spath, recs, root=libdir)
    print(f"\nindexed {total_new} new records -> {root}/library/visual-tags/"
          + (f" (skipped {skipped_no_image} without local covers)" if skipped_no_image else "")
          + (f" (failed {failed}: re-run index to retry)" if failed else ""))


def cmd_index_legacy(args, base, cfg, root):
    index_path = args.index or cfg.get("index_path", "index.json")
    think = args.think
    items = discover_items(root)
    index = load_index(index_path)
    index["library_dir"] = str(root)
    index["model_hint"] = "vision-llm (see MODEL.md)"
    done = 0
    todo = [it for it in items if args.force or it["key"] not in index["items"]
            or "description" not in index["items"][it["key"]]]
    print(f"library: {len(items)} items ({len(todo)} to index, {len(items)-len(todo)} cached)")
    targets = [(it, it["thumb"], "thumb") for it in items]
    if args.samples:
        for it in items:
            for s in it["samples"]:
                targets.append((it, s, f"sample:{Path(s).name}"))

        def _needs_work(t):
            it, _img, kind = t
            rk = it["key"] if kind == "thumb" else f"{it['key']}::{kind}"
            return args.force or rk not in index["items"] or "description" not in index["items"][rk]

        targets = [t for t in targets if _needs_work(t)]
    else:
        targets = [(it, it["thumb"], "thumb") for it in todo]
    for n, (it, img, kind) in enumerate(targets, 1):
        print(f"[{n}/{len(targets)}] {kind}: {it['key']}" + ("" if kind == "thumb" else f" ({Path(img).name})"))
        rec_key = it["key"] if kind == "thumb" else f"{it['key']}::{kind}"
        rec = index["items"].get(rec_key, {"title": it["title"], "sidecar_tags": it["tags"]})
        rec.update({"key": rec_key, "title": it["title"], "sidecar_tags": it["tags"],
                    "thumb": it["key"], "image": str(Path(img).name),
                    "kind": kind, "indexed_at": datetime.now(timezone.utc).isoformat()})
        try:
            msg = vision_message(INDEX_PROMPT, [img], think=think, resize=True, root=root)
            raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                            max_tokens=900, temperature=cfg.get("temperature", 0.2))
            parsed = extract_json(raw)
            if not parsed or not isinstance(parsed, dict):
                raise ValueError("model did not return parseable JSON")
            rec["description"] = parsed.get("description", "")
            rec["attributes"] = parsed.get("attributes", {})
            rec["auto_tags"] = [t.lower() for t in parsed.get("tags", []) if str(t).strip()]
            rec["nsfw_level"] = parsed.get("nsfw_level", "unknown")
            rec["color_layout"] = parsed.get("color_layout", "unknown")
            rec["error"] = None
        except SystemExit:
            raise
        except Exception as e:
            rec["description"] = rec.get("description", "")
            rec["error"] = str(e)
            print(f"  ! failed: {e}")
        index["items"][rec_key] = rec
        save_index(index_path, index)  # incremental save, safe to Ctrl-C
        done += 1
    print(f"\nindexed {done} items -> {index_path}")
    if index["items"]:
        errs = sum(1 for r in index["items"].values() if r.get("error"))
        if errs:
            print(f"warning: {errs} item(s) have errors; re-run index to retry them")


def cmd_index(args, base):
    cfg = load_config()
    mode, root, extra = resolve_layout(args, cfg)
    if mode == "nhdw":
        libdir, catalogs = extra
        cmd_index_nhdw(args, base, cfg, root, libdir, catalogs)
    else:
        cmd_index_legacy(args, base, cfg, root)


# --------------------------------------------------------------------------- #
# find
# --------------------------------------------------------------------------- #

def _parse_tag_list(s):
    return [_norm_tag(t) for t in str(s).split(",") if t.strip()] if s else []


def candidates_from_nhdw(root, libdir, catalogs, site_filter=None):
    """Build search candidates; per site a .full.jsonl companion (rich fields:
    authors/genres/status/thumb_path) wins over the positional rows.

    Both shapes end up with the same candidate dict — full entries add the
    three rich keys, base rows derive authors/genres from the tag dictionary's
    namespaces, and plain-tag lists stay compatible with --tags/--exclude-tags.
    """
    cands = []
    for cpath in catalogs:
        if cpath.name.lower().endswith(FULL_SUFFIX):
            meta, entries = parse_full_catalog(cpath)
            site = meta.get("site") or cpath.name[:-len(FULL_SUFFIX)]
            if site_filter and site != site_filter:
                continue
            recs = load_sidecar(sidecar_path(libdir, site), root=libdir)
            for ent in entries:
                key = str(ent.get("key"))
                gid = str(ent.get("id") or key.split(":", 1)[1])
                tags, authors, genres = [], [], []
                for t in ent.get("tags") or []:
                    n = _strip_tag_ns(t)
                    if n and n not in tags:
                        tags.append(n)
                # explicit authors[] win; namespaced tags are the fallback
                # (older exports wrote "artist:..." only inside tags)
                for who in ent.get("authors") or []:
                    who = str(who).strip()
                    if who and who not in authors:
                        authors.append(who)
                if not authors:
                    for t in ent.get("tags") or []:
                        ns, sep, rest = str(t).partition(":")
                        if sep and ns.lower() in AUTHOR_NS and rest.strip():
                            if rest.strip() not in authors:
                                authors.append(rest.strip())
                for g in ent.get("genres") or []:
                    g = str(g).strip()
                    if g and g not in genres:
                        genres.append(g)
                sidecar = recs.get(key) or {}
                for t in sidecar.get("vtags") or []:
                    n = _norm_tag(t)
                    if n and n not in tags:
                        tags.append(n)
                # nh-dw computes thumb_path (thumbs/<sha256>) itself — prefer it,
                # then fall back to the classic URL-hash / pack derivation.
                image = None
                tp = ent.get("thumb_path")
                if tp:
                    p = _contained_path(root, tp)
                    if p is not None and p.is_file():
                        image = str(p)
                if image is None:
                    cover = resolve_cover(root, site, ent.get("media_id"),
                                          ent.get("thumb_ext"), gid)
                    if cover:
                        image = cover[1] if cover[0] == "path" else ("bytes", cover[1], cover[2])
                cands.append({
                    "key": key,
                    "title": str(ent.get("title") or gid),
                    "authors": authors,
                    "genres": genres,
                    "status": str(ent.get("status") or ""),
                    "tags": tags,
                    "image": image,
                    "site": site,
                    "gid": gid,
                    "description": _join_desc(ent.get("description"),
                                              sidecar.get("description")),
                    "attributes": sidecar.get("attributes", {}),
                    "color_layout": sidecar.get("color_layout", "unknown"),
                    "_root": root,
                })
            continue
        meta, tags_db, rows = parse_catalog(cpath)
        site = meta.get("site") or cpath.stem
        if site_filter and site != site_filter:
            continue
        recs = load_sidecar(sidecar_path(libdir, site), root=libdir)
        for row in rows:
            gid = str(row[ROW_ID])
            key = f"{site}:{gid}"
            tag_ids = row[ROW_TAG_IDS] if len(row) > ROW_TAG_IDS else []
            tags, authors, genres = [], [], []
            for i in tag_ids:
                t = tags_db.get(i) if isinstance(i, int) else None
                if not t or not t.get("n"):
                    continue
                n = _norm_tag(t["n"])
                ns = str(t.get("ns") or GENRE_NS).lower()
                if n and n not in tags:
                    tags.append(n)
                if ns in AUTHOR_NS:
                    if n and n not in authors:
                        authors.append(n)
                elif ns == GENRE_NS and n and n not in genres:
                    genres.append(n)
            sidecar = recs.get(key) or {}
            for t in sidecar.get("vtags") or []:
                n = _norm_tag(t)
                if n and n not in tags:
                    tags.append(n)
            cover = resolve_cover(root, site,
                                  row[ROW_MEDIA_ID] if len(row) > ROW_MEDIA_ID else None,
                                  row[ROW_THUMB_EXT] if len(row) > ROW_THUMB_EXT else None, gid)
            image = None
            if cover:
                image = cover[1] if cover[0] == "path" else ("bytes", cover[1], cover[2])
            cands.append({
                "key": key,
                "title": str(row[ROW_TITLE]) if len(row) > ROW_TITLE else gid,
                "authors": authors,
                "genres": genres,
                "status": "",
                "tags": tags,
                "image": image,
                "site": site,
                "gid": gid,
                "description": sidecar.get("description", ""),
                "attributes": sidecar.get("attributes", {}),
                "color_layout": sidecar.get("color_layout", "unknown"),
                "_root": root,
            })
    return cands


def candidates_from_legacy(index, root):
    cands = []
    items = index.get("items", {}) if isinstance(index, dict) else {}
    if not isinstance(items, dict):
        return cands
    for r in items.values():
        if not isinstance(r, dict) or r.get("kind", "thumb") != "thumb":
            continue
        rel = r.get("key") or r.get("thumb")
        image_path = _contained_path(root, rel)
        if image_path is None:
            # Legacy indexes are data files too; never follow an absolute path,
            # '..' component, or symlink outside the selected library root.
            continue
        tags = [_norm_tag(t) for t in list(r.get("sidecar_tags", [])) + list(r.get("auto_tags", []))]
        cands.append({
            "key": rel,
            "title": r.get("title"),
            "authors": [],
            "genres": [],
            "status": "",
            "tags": tags,
            "image": str(image_path),
            "site": None,
            "gid": None,
            "description": r.get("description", ""),
            "attributes": r.get("attributes", {}),
            "color_layout": r.get("color_layout", "unknown"),
            "_root": root,
        })
    return cands


def _rgb_exclusion_pass(cands, excluded):
    """Offline drop: candidates whose pack pages 2-5 prove an excluded color_layout."""
    color_map = {"full color": "full_color", "monochrome": "monochrome",
                 "color cover mono pages": "colored_cover_mono_interior"}
    color_ex = {color_map[e] for e in excluded if e in color_map}
    if not color_ex or _pil() is None:
        return cands
    kept = []
    for c in cands:
        drop = False
        if c.get("site") and c.get("gid"):
            interiors = interior_pages_2_5(c["_root"], c["site"], c["gid"])
            if interiors:
                cover = None
                if isinstance(c.get("image"), str):
                    cover = c["image"]
                elif isinstance(c.get("image"), tuple):
                    cover = c["image"]
                layout = rgb_color_layout(cover, interiors, root=c.get("_root"))
                if layout in color_ex:
                    drop = True
        if not drop:
            kept.append(c)
    return kept


def _load_candidates(args, cfg):
    """Shared catalog load for find/embed -> (mode, root, cands, vecs_paths).

    vecs_paths maps a candidate's site (None for legacy) to its .vecs.jsonl cache.
    """
    mode, root, extra = resolve_layout(args, cfg, require=False)
    index_path = getattr(args, "index", None) or cfg.get("index_path", "index.json")
    site_filter = getattr(args, "site", None)
    if mode == "nhdw":
        libdir, catalogs = extra
        cands = candidates_from_nhdw(root, libdir, catalogs, site_filter=site_filter)
        sites = sorted({c.get("site") for c in cands if c.get("site")})
        return mode, root, cands, {s: Path(libdir) / f"{s}.vecs.jsonl" for s in sites}
    index = load_index(index_path)
    if not isinstance(index, dict) or not isinstance(index.get("items"), dict) or not index["items"]:
        die(f"no indexed items in {index_path} — run `index` first")
    # The index is data, not an operator configuration source.  Never let its
    # library_dir field move candidate lookup outside the selected root.
    # With no explicit library_dir, the index file's directory is the only
    # safe root available to this legacy lookup.
    legacy_root = (Path(os.path.abspath(Path(root).expanduser())) if root
                   else Path(index_path).expanduser().resolve().parent)
    cands = candidates_from_legacy(index, legacy_root)
    return mode, root, cands, {None: Path(index_path).with_suffix(".vecs.jsonl")}


def cmd_find(args, base):
    cfg = load_config()
    mode, root, cands, vecs_paths = _load_candidates(args, cfg)
    # Legacy indexes may live outside the library; their candidate root is the
    # only safe boundary when no explicit library_dir was supplied.
    image_root = root or next((c.get("_root") for c in cands if c.get("_root")), None)

    wanted = _parse_tag_list(args.tags)
    excluded = _parse_tag_list(getattr(args, "exclude_tags", None))
    if wanted:
        if args.any:
            cands = [c for c in cands if set(wanted) & set(c["tags"])]
        else:
            cands = [c for c in cands if all(t in c["tags"] for t in wanted)]
    print(f"stage 1: tag filter {wanted} -> {len(cands)} candidates"
          + (f" (excluding {excluded})" if excluded else ""))
    if excluded:
        before = len(cands)
        cands = [c for c in cands if not (set(excluded) & set(c["tags"]))]
        cands = _rgb_exclusion_pass(cands, excluded)
        print(f"  negative exclusions dropped {before - len(cands)} -> {len(cands)} candidates")
    if args.query and not args.no_prefilter:
        hits = [c for c in cands if args.query.lower() in json.dumps(
            [c.get("description", ""), c.get("attributes", {})], ensure_ascii=False).lower()]
        if hits:
            cands = hits
            print(f"  text prefilter on cached descriptions -> {len(cands)} candidates")

    # Rich-field filters — offline, zero tokens. authors/genres come from
    # <site>.full.jsonl; both fall back to the plain tag list on older catalogs.
    author = getattr(args, "author", None)
    genre = getattr(args, "genre", None)
    status = getattr(args, "status", None)
    if author:
        needle = _norm_tag(author)
        before = len(cands)
        cands = [c for c in cands if any(needle in _norm_tag(v) for v in
                 (list(c.get("authors") or []) or list(c.get("tags") or [])))]
        print(f"  author filter {author!r} -> {len(cands)} candidates "
              f"(dropped {before - len(cands)})")
    if genre:
        needle = _norm_tag(genre)
        before = len(cands)
        cands = [c for c in cands if any(needle in _norm_tag(v) for v in
                 (list(c.get("genres") or []) or list(c.get("tags") or [])))]
        print(f"  genre filter {genre!r} -> {len(cands)} candidates "
              f"(dropped {before - len(cands)})")
    if status:
        if any(str(c.get("status") or "").strip() for c in cands):
            before = len(cands)
            needle = status.strip().lower()
            cands = [c for c in cands if needle in str(c.get("status") or "").lower()]
            print(f"  status filter {status!r} -> {len(cands)} candidates "
                  f"(dropped {before - len(cands)})")
        else:
            print("  status filter ignored: catalog carries no status data "
                  "(needs <site>.full.jsonl)")

    # Stage 1.1/1.2 — optional image query (VLM describe) + embedding recall.
    recall_n = getattr(args, "recall", 0) or 0
    image_q = getattr(args, "image", None)
    if image_q:
        if args.text_only:
            die("--image query needs the endpoint (describe + embed); --text-only is offline")
        if not Path(image_q).is_file():
            die(f"query image not found: {image_q}")
        print(f"stage 1.1: describing query image {image_q}")
        caption = " ".join(describe_image(base, image_q, QUERY_IMAGE_PROMPT,
                                          think=args.think).split())
        print(f"  caption: {caption[:200]}")
        memory_extra = (args.memory or "").strip()
        args.memory = caption + (f" | {memory_extra}" if memory_extra else "")
        if not recall_n:
            recall_n = DEFAULT_RECALL
    recalled = False
    if recall_n:
        if args.text_only:
            die("--recall needs the endpoint (one /v1/embeddings call); --text-only is offline")
        if not (args.memory or "").strip():
            die("--recall needs a non-empty --memory (or --image)")
        if not cands:
            print("stage 1.2: vector recall skipped (no candidates after filters)")
        else:
            vecs, dim, no_file = {}, None, []
            cache_root = root if mode == "nhdw" else None
            for site in sorted({c.get("site") for c in cands}):
                sp = vecs_paths.get(site)
                v, m = load_vecs(sp, root=cache_root) if sp else ({}, None)
                if not v:
                    no_file.append(str(sp) if sp else "?")
                    continue
                if dim is None:
                    dim = int((m or {}).get("dim") or len(next(iter(v.values()))))
                vecs.update(v)
            if not vecs:
                die("no vector cache — run `librarian.py embed` first"
                    + (f" (missing: {', '.join(sorted(set(no_file)))})" if no_file else ""))
            by_key = {c["key"]: c for c in cands}
            qvec = _l2_normalize(embed_texts(base, [args.memory])[0])
            if len(qvec) != dim:
                die(f"query vector dim {len(qvec)} != cached dim {dim} — embedding "
                    "model changed? re-run `embed --force`")
            ranked = sorted(((_dot(qvec, vecs[k]), k) for k in vecs if k in by_key),
                            key=lambda t: -t[0])
            if not ranked:
                print("  ! vector cache shares no keys with the current candidates "
                      "— run `embed`")
            uncovered = len(by_key) - len(ranked)
            cands = [by_key[k] for _, k in ranked[:recall_n]]
            recalled = True
            print(f"stage 1.2: vector recall top {len(cands)} of {len(ranked)} embedded "
                  f"(dim {dim}, cosine"
                  + (f", {uncovered} candidate(s) without vectors skipped"
                     if uncovered else "") + ")")

    if args.text_only:
        cands.sort(key=lambda c: -len(set(wanted) & set(c["tags"])) if wanted else 0)
        cands = cands[:args.scan]
        print(f"stage 2: text-only ranking over {len(cands)} cached descriptions")
        results = []
        for c in cands:
            blob = json.dumps([c.get("description", ""), c.get("attributes", ""), c.get("tags", [])],
                              ensure_ascii=False)
            score = sum(3 for kw in _keywords(args.memory) if kw in blob.lower())
            results.append({"key": c["key"], "title": c["title"],
                            "match_score": score, "verdict": "text-only prefilter score",
                            "matched_attributes": [], "missing": []})
    else:
        if not recalled:
            # vector recall already produced the ranking — don't clobber it
            cands.sort(key=lambda c: -len(set(wanted) & set(c["tags"])) if wanted else 0)
        exclude_line = ""
        if excluded:
            exclude_line = ("Traits I do NOT want (hard exclusion — if an image shows any of these, "
                            "its match_score must be 0-2): " + ", ".join(f'"{e}"' for e in excluded) + "\n")
        rerank_n = getattr(args, "rerank", 0) or 0
        if rerank_n and len(cands) > args.scan:
            print(f"stage 1.5: LLM metadata rerank of top {min(rerank_n, len(cands))} "
                  f"title+tag candidates (text-only windows of {RERANK_CHUNK}) -> top {args.scan}")
            cands = _llm_rerank(base, cands, rerank_n, args.memory, exclude_line,
                                args.scan, cfg, think=args.think)
        elif rerank_n:
            print(f"stage 1.5: skipped ({len(cands)} candidates already fit --scan {args.scan})")
        cands = cands[:args.scan]
        batch = max(1, getattr(args, "batch", 4))
        with_image = [c for c in cands if c.get("image")]
        no_image = len(cands) - len(with_image)
        print(f"stage 2: vision scan of {len(with_image)} thumbnails in batches of {batch}"
              + (f" ({no_image} skipped: no local cover)" if no_image else "")
              + (" (thinking on)" if args.think else ""))
        results = []
        batches = [with_image[i:i + batch] for i in range(0, len(with_image), batch)]
        n_done = 0
        for b in batches:
            n_done += len(b)
            if len(b) == 1:
                c = b[0]
                interiors = []
                if c.get("site") and c.get("gid"):
                    interiors = interior_pages_2_5(c["_root"], c["site"], c["gid"])
                rgb_hint = (rgb_color_layout(c["image"], interiors, root=c.get("_root") or image_root)
                            if interiors else None)
                prompt = _prompt_with_context(
                    FIND_PROMPT.format(memory=args.memory, exclude_line=exclude_line),
                    interiors, rgb_hint,
                    "Image 1 is the cover thumbnail; following images are interior sample pages 2-5.")
                images = [c["image"]] + interiors
                msg = vision_message(prompt, images, think=args.think, resize=True, root=image_root)
                raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                                max_tokens=400, temperature=cfg.get("temperature", 0.2))
                parsed = extract_json(raw) or {}
                results.append(_find_result(c, parsed))
                print(f"[{n_done}/{len(with_image)}] score {results[-1]['match_score']:>2} | "
                      f"{c['title']} | {results[-1]['verdict']}")
            else:
                labels = "\n".join(f"{i+1}) {c['title']}  (key: {c['key']})" for i, c in enumerate(b))
                prompt = FIND_BATCH_PROMPT.format(memory=args.memory, n=len(b),
                                                  exclude_line=exclude_line, candidates=labels)
                # resize covers to <=448px JPEG when Pillow is installed (payload + prefill speed)
                images = [c["image"] for c in b]
                msg = vision_message(prompt, images, think=args.think, resize=True, root=image_root)
                raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                                max_tokens=min(2400, 350 * len(b) + 200),
                                temperature=cfg.get("temperature", 0.2))
                parsed = extract_json(raw)
                items = parsed if isinstance(parsed, list) else ((parsed or {}).get("results")
                                                                 if isinstance(parsed, dict) else None)
                if not isinstance(items, list):
                    items = []
                by_key = {}
                for it in items:
                    if isinstance(it, dict) and isinstance(it.get("key"), str):
                        by_key[it["key"]] = it
                for i, c in enumerate(b):
                    it = by_key.get(c["key"])
                    if not isinstance(it, dict):
                        it = items[i] if i < len(items) and isinstance(items[i], dict) else {}
                    results.append(_find_result(c, it))
                    print(f"[{n_done - len(b) + i + 1}/{len(with_image)}] score "
                          f"{results[-1]['match_score']:>2} | {c['title']} | {results[-1]['verdict']}")

    results.sort(key=lambda x: -x["match_score"])
    good = [r for r in results if r["match_score"] >= args.min_score]
    Path("find_results.json").write_text(json.dumps(
        {"memory": args.memory, "tags": wanted, "exclude_tags": excluded,
         "filters": {"author": getattr(args, "author", None),
                     "genre": getattr(args, "genre", None),
                     "status": getattr(args, "status", None)},
         "recall": recall_n if recalled else 0,
         "results": results}, indent=1, ensure_ascii=False))
    print(f"\ntop matches (score >= {args.min_score}), full list in find_results.json:")
    for r in good[:args.top]:
        print(f"  {r['match_score']:>2}/10  {r['title']}  ({r['key']})")
        if r.get("matched_attributes"):
            print(f"       matched: {', '.join(map(str, r['matched_attributes']))}")
        if r.get("verdict"):
            print(f"       {r['verdict']}")
    if not good:
        print("  nothing above threshold — try: more --scan, looser tags (--any), "
              "a more visual --memory (colors/hair/clothing), --exclude-tags to cut noise, or --think")


def _find_result(cand, parsed):
    try:
        score = int(str(parsed.get("match_score", 0)).split("/")[0].strip())
    except (ValueError, TypeError):
        score = 0
    return {"key": cand["key"], "title": cand.get("title"),
            "match_score": score,
            "matched_attributes": parsed.get("matched_attributes", []),
            "missing": parsed.get("missing", []),
            "color_layout": parsed.get("color_layout", cand.get("color_layout", "unknown")),
            "verdict": parsed.get("verdict", "")}


def _keywords(memory):
    stop = {"the", "a", "an", "and", "or", "with", "in", "on", "of", "it", "was", "is",
            "title", "english", "tags", "thumbnail", "cover", "manga"}
    return [w for w in memory.lower().replace(",", " ").split() if w not in stop and len(w) > 2]


def _llm_rerank(base, cands, rerank_n, memory, exclude_line, k, cfg, think=False):
    """Stage 1.5 — bounded metadata rerank: score the top-rerank_n title+tag candidates
    in text-only windows of RERANK_CHUNK (never more than ~12-14k tokens per request),
    keep the global top-k by model score.

    This is how large libraries scale: offline stages shrink 10k+ items to rerank_n
    for zero tokens, each rerank call stays inside the context budget no matter how
    big the library is, and the vision scan only ever sees k survivors. Library size
    changes the NUMBER of cheap text calls, never the per-request context.
    """
    pool = list(cands[:rerank_n])
    if not pool:
        return pool
    scores = {}
    for wstart in range(0, len(pool), RERANK_CHUNK):
        window = pool[wstart:wstart + RERANK_CHUNK]
        labels = "\n".join(
            f"{i + 1}) {c['key']} | {c.get('title') or ''} | "
            + ", ".join(str(t) for t in c["tags"][:12])
            for i, c in enumerate(window))
        prompt = RERANK_PROMPT.format(
            n=len(window), candidates=labels, memory=memory,
            exclude_line=exclude_line, k=min(k, len(window)))
        if not think:
            prompt += "  /no_think"
        raw = chat_call(
            base, [{"role": "system", "content": SYSTEM_PERSONA},
                   {"role": "user", "content": prompt}],
            max_tokens=(4000 if think else
                        max(400, min(2400, 100 + 30 * min(k, len(window))))),
            temperature=cfg.get("temperature", 0.2))
        parsed = extract_json(raw)
        items = parsed if isinstance(parsed, list) else (
            (parsed or {}).get("results") if isinstance(parsed, dict) else None)
        if not isinstance(items, list):
            items = []
        for it in items:
            if isinstance(it, dict) and isinstance(it.get("key"), str):
                try:
                    sc = int(str(it.get("match_score", 0)).split("/")[0].strip())
                except (ValueError, TypeError):
                    sc = 0
                scores[it["key"]] = sc
    ranked = sorted((c for c in pool if c["key"] in scores),
                    key=lambda c: -scores[c["key"]])
    if not ranked:
        print("  ! rerank produced no usable scores — falling back to offline order")
        return pool[:k]
    return ranked[:k]


def cmd_embed(args, base):
    """Build/refresh <site>.vecs.jsonl — L2-normalized entry_blob() vectors."""
    cfg = load_config()
    mode, root, cands, vecs_paths = _load_candidates(args, cfg)
    force = getattr(args, "force", False)
    batch = max(1, getattr(args, "batch", EMBED_BATCH))
    if not cands:
        print("no candidates to embed")
        return
    groups = {}
    for c in cands:
        sp = vecs_paths.get(c.get("site"))
        if sp:
            groups.setdefault(sp, []).append(c)
    embedded = 0
    cache_root = root if mode == "nhdw" else None
    for sp in sorted(groups, key=str):
        group = groups[sp]
        old, old_meta = load_vecs(sp, root=cache_root)
        keep = {} if force else dict(old)
        if (old_meta and not force and keep
                and old_meta.get("blob") not in (None, BLOB_VERSION)):
            print(f"  ! {sp.name}: cache is blob v{old_meta.get('blob')} "
                  f"(current {BLOB_VERSION}) — run embed --force to refresh")
        missing = [c for c in group if c["key"] not in keep]
        if not missing:
            print(f"{sp.name}: {len(keep)} vectors up to date ({len(group)} entries)")
            continue
        print(f"{sp.name}: embedding {len(missing)}/{len(group)} entries "
              f"({len(keep)} cached), batches of {batch}")
        raw = embed_texts(base, [entry_blob(c) for c in missing], batch=batch)
        dim = len(next(iter(keep.values()))) if keep else len(raw[0])
        for c, vec in zip(missing, raw):
            if len(vec) != dim:
                die(f"vector dim {len(vec)} != {dim} for {c['key']} — mixed embedding "
                    "models in one cache? re-run with --force")
            keep[c["key"]] = [round(x, 5) for x in _l2_normalize(vec)]
        meta = {"schema": VECS_SCHEMA, "kind": "vecs", "dim": dim,
                "blob": BLOB_VERSION, "site": group[0].get("site") or "",
                "count": len(keep), "updated": datetime.now(timezone.utc).isoformat()}
        save_vecs(sp, meta, keep, root=cache_root)
        embedded += len(missing)
        print(f"  wrote {len(keep)} vectors -> {sp}")
    print(f"\nembedded {embedded} new vector(s). Use `find --recall N` "
          "(re-run embed after re-index; --force refreshes every entry)")


def cmd_tags(args, base=None):
    cfg = load_config()
    mode, root, extra = resolve_layout(args, cfg, require=False)
    counter = Counter()
    if mode == "nhdw":
        libdir, catalogs = extra
        n_rows = 0
        for cpath in catalogs:
            if cpath.name.lower().endswith(FULL_SUFFIX):
                meta, entries = parse_full_catalog(cpath)
                site = meta.get("site") or cpath.stem
                n_rows += len(entries)
                for ent in entries:
                    names = set()
                    for t in (list(ent.get("tags") or []) + list(ent.get("authors") or [])
                              + list(ent.get("genres") or [])):
                        n = _strip_tag_ns(t)
                        if n:
                            names.add(n)
                    for n in names:
                        counter[n] += 1
                for rec in load_sidecar(sidecar_path(libdir, site), root=libdir).values():
                    for v in rec.get("vtags") or []:
                        counter[_norm_tag(v)] += 1
                continue
            meta, tags_db, rows = parse_catalog(cpath)
            site = meta.get("site") or cpath.stem
            n_rows += len(rows)
            for t in tags_db.values():
                if t.get("n"):
                    counter[_norm_tag(t["n"])] += int(t.get("c") or 0)
            for rec in load_sidecar(sidecar_path(libdir, site), root=libdir).values():
                for v in rec.get("vtags") or []:
                    counter[_norm_tag(v)] += 1
        print(f"{n_rows} catalog rows across {len(catalogs)} site(s), "
              f"{len(counter)} distinct tags (catalog dictionary + visual sidecar):")
    else:
        index = load_index(args.index or cfg.get("index_path", "index.json"))
        for r in index["items"].values():
            for t in list(r.get("sidecar_tags", [])) + list(r.get("auto_tags", [])):
                counter[t.lower()] += 1
        print(f"{len(index['items'])} items, {len(counter)} distinct tags:")
    for t, c in counter.most_common():
        print(f"  {c:>4}  {t}")


def describe_image(base, image, question, think=False):
    """One-off VLM caption for an image (also the find --image query path)."""
    msg = vision_message(question, [image], think=think, resize=True)
    return chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg], max_tokens=800)


def cmd_describe(args, base):
    print(describe_image(base, args.image,
                         args.question or "Describe this image in detail (visual attributes, no OCR).",
                         think=args.think))


def cmd_chat(args, base):
    print("chat REPL — type 'exit' to quit (images not supported here; use describe)")
    msgs = [{"role": "system", "content": CHAT_INSTRUCTIONS}]
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line or line.lower() in ("exit", "quit"):
            break
        msgs.append({"role": "user", "content": line})
        print(f"librarian> {chat_call(base, msgs, max_tokens=600)}")
        msgs = [msgs[0]] + msgs[-10:]  # keep system message + recent turns


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", dest="url_top", metavar="URL", help="KoboldCpp endpoint base URL (overrides env/file)")
    ap.add_argument("--api-key", dest="api_key_top", metavar="TOKEN",
                    help="Bearer token for ApiPassword-protected endpoints (overrides env/file)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--url", dest="url", help="endpoint base URL")
        p.add_argument("--api-key", dest="api_key", help="Bearer token (Colab ApiPassword)")
        p.add_argument("--think", action="store_true", help="enable model thinking (slower, deeper)")
        p.add_argument("--mode", choices=("auto", "nhdw", "legacy"), default=None,
                       help="library layout (default: auto-detect)")
        p.set_defaults(url=None, api_key=None)

    p = sub.add_parser("index", help="describe every thumbnail -> visual-tags sidecar (nhdw) or index.json (legacy)")
    common(p)
    p.add_argument("--library-dir", help="nh-dw data root (library/thumbs/samples) or legacy library folder")
    p.add_argument("--index", help="legacy index file path (default index.json)")
    p.add_argument("--site", help="only index this site slug (nhdw mode)")
    p.add_argument("--limit", type=int, default=0, help="stop after N new records (0 = no limit)")
    p.add_argument("--force", action="store_true", help="re-index even if cached")
    p.add_argument("--samples", action="store_true", help="(legacy) also describe samples/ pages")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("find", help="find a lost title from a fuzzy memory")
    common(p)
    p.add_argument("--memory", required=True, help="what you remember (visual + tags)")
    p.add_argument("--library-dir", help="nh-dw data root or legacy library folder")
    p.add_argument("--site", help="only search this site slug (nhdw mode)")
    p.add_argument("--tags", help="comma-separated tags to filter on first")
    p.add_argument("--exclude-tags", help='comma-separated negative tags, e.g. "full color"')
    p.add_argument("--any", action="store_true", help="match ANY tag instead of ALL")
    p.add_argument("--query", help="optional text prefilter over cached descriptions")
    p.add_argument("--no-prefilter", action="store_true")
    p.add_argument("--author", metavar="TEXT",
                   help="case-insensitive author filter (.full.jsonl authors; falls back to tags)")
    p.add_argument("--genre", metavar="TEXT",
                   help="case-insensitive genre filter (.full.jsonl genres; falls back to tags)")
    p.add_argument("--status", metavar="TEXT",
                   help="work status filter: ongoing|completed|unknown (needs .full.jsonl)")
    p.add_argument("--recall", type=int, default=0, metavar="N",
                   help="stage 1.2: keep the top-N candidates by /v1/embeddings cosine "
                        "similarity over the filtered catalog (run `embed` first; 0 = off, "
                        "image queries default to 60)")
    p.add_argument("--image", metavar="PATH",
                   help="query by example image: VLM-describe it, embed the caption, then "
                        "the same recall funnel (implies --recall 60)")
    p.add_argument("--scan", type=int, default=60, help="max candidates to vision-scan (default 60)")
    p.add_argument("--batch", type=int, default=4,
                   help="thumbnails per VLM scoring request (default 4, <=448px when Pillow installed)")
    p.add_argument("--rerank", type=int, default=0, metavar="N",
                   help="stage 1.5: LLM-rerank the top N title+tag candidates in bounded "
                        "text-only windows before the vision scan (recommended 200-500 "
                        "for libraries beyond a few thousand items; 0 = off)")
    p.add_argument("--text-only", action="store_true",
                   help="rank cached descriptions without images (offline: no endpoint needed)")
    p.add_argument("--min-score", type=int, default=4)
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--index", help="legacy index file path (default index.json)")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("embed", help="build/refresh the .vecs.jsonl vector cache for find --recall")
    common(p)
    p.add_argument("--library-dir", help="nh-dw data root or legacy library folder")
    p.add_argument("--index", help="legacy index file path (default index.json)")
    p.add_argument("--site", help="only embed this site slug (nhdw mode)")
    p.add_argument("--force", action="store_true",
                   help="re-embed every entry (also after re-index or blob recipe changes)")
    p.add_argument("--batch", type=int, default=EMBED_BATCH,
                   help=f"texts per /v1/embeddings call (default {EMBED_BATCH})")
    p.set_defaults(func=cmd_embed)

    p = sub.add_parser("tags", help="list tags in the catalog/sidecar or index (offline, no endpoint needed)")
    p.add_argument("--library-dir", help="nh-dw data root or legacy library folder")
    p.add_argument("--mode", choices=("auto", "nhdw", "legacy"), default=None)
    p.add_argument("--index")
    p.set_defaults(func=cmd_tags, url=None, api_key=None)

    p = sub.add_parser("describe", help="describe one image")
    common(p)
    p.add_argument("image")
    p.add_argument("--question", help="custom question about the image")
    p.set_defaults(func=cmd_describe)

    p = sub.add_parser("chat", help="mini REPL")
    common(p)
    p.set_defaults(func=cmd_chat)

    args = ap.parse_args()
    base = None
    # tags and find --text-only are fully offline; everything else needs a live endpoint
    needs_endpoint = args.cmd in ("index", "describe", "chat", "embed") or (
        args.cmd == "find" and not getattr(args, "text_only", False))
    if needs_endpoint:
        base = resolve_endpoint(args)
    args.func(args, base)


if __name__ == "__main__":
    main()
