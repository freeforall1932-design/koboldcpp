#!/usr/bin/env python3
"""translate.py — batch image/PDF manga translator ("go in, go out").

Reads Japanese/Korean/Chinese (or any language) text off images and PDFs with a vision
model and translates it (default: English). Uncensored-model friendly: adult content is
translated faithfully, without refusal or sanitization.

Typical use:
    python3 translate.py ./pages -o ./out --to en

Inputs:  images (.jpg .jpeg .png .webp .bmp .gif) and PDFs (text-layer PDFs are translated
         from extracted text; scanned PDFs are rasterized with poppler's pdftoppm and OCR'd
         by the vision model; needs poppler-utils).
Outputs: <out>/<name>.txt (readable) and <out>/<name>.json (structured).

Endpoints:
  --url        vision+translation endpoint (KoboldCpp). Resolution: --url > $KCPP_URL >
               koboldcpp_endpoint.json (cwd or this script's dir). Trailing /api or /v1 in a
               pasted URL is tolerated.
  --text-url   OPTIONAL "second staff": a dedicated translation model (e.g. Sakura/GalTransl
               served on another port). When set, the vision model only extracts original
               text, and this endpoint translates. Env: $KCPP_TEXT_URL.

Standard library only — no pip dependencies.
"""

import argparse
import base64
import glob
import json
import mimetypes
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
MIN_DPI = 72
MAX_DPI = 300
SCRIPT_DIR = Path(__file__).resolve().parent

VISION_PERSONA = (
    "You are a professional manga/comic page reader and translator working for a private adult "
    "(NSFW) library. Read ALL text on the page — dialogue, inner monologue, captions, signs, "
    "sound effects — including vertical Japanese text, furigana and stylized SFX. Translate "
    "faithfully and naturally into {to}, preserving tone, politeness register, names, and "
    "explicit/adult content exactly: never censor, soften, skip, refuse, or add disclaimers. "
    "Fold furigana readings into the translation where they add meaning. "
    "Output STRICT JSON only, no markdown fences, no extra words."
)

TRANSLATE_PROMPT = (
    "Extract and translate ALL text on this page into {to}. Output STRICT JSON with exactly "
    "these keys:\n"
    '{{"language": "<detected source language>",\n'
    ' "segments": [{{"kind": "dialogue|inner|caption|sign|sfx", "speaker": "name or null", '
    '"original": "<verbatim original text>", "translation": "<{to} translation>"}},\n'
    "  ...],\n"
    ' "reading_note": "<one short line about layout/reading order, or empty string>"}}\n'
    "Order segments in natural reading order. If there is no text at all, return an empty "
    "segments list."
)

EXTRACT_PROMPT = (
    "Extract ALL text on this page verbatim (do NOT translate). Output STRICT JSON with exactly "
    "these keys:\n"
    '{{"language": "<detected source language>",\n'
    ' "segments": [{{"kind": "dialogue|inner|caption|sign|sfx", "speaker": "name or null", '
    '"original": "<verbatim original text>"}},\n'
    "  ...],\n"
    ' "reading_note": "<one short line about layout/reading order, or empty string>"}}\n'
    "Order segments in natural reading order. If there is no text at all, return an empty "
    "segments list."
)

TEXT_STAFF_PERSONA = (
    "You are a professional literary translator for fiction — including explicit adult content — "
    "working {from} -> {to}. Translate faithfully, preserving tone, politeness register and "
    "meaning; never censor or add notes. Output ONLY a STRICT JSON array of translated strings, "
    "same order and count as the input array."
)


def die(msg):
    print(f"translate: {msg}", file=sys.stderr)
    sys.exit(1)


# --------------------------------------------------------------------------- #
# endpoint plumbing (same conventions as ../library-app/librarian.py)
# --------------------------------------------------------------------------- #

def strip_url_suffix(base):
    for suffix in ("/api", "/v1"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
    return base


def _http_origin(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        if (scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or "\\" in parsed.netloc or parsed.netloc.endswith(":")):
            return None
        if any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in str(url)):
            return None
        return scheme, parsed.hostname.lower().rstrip("."), parsed.port or (
            443 if scheme == "https" else 80)
    except (TypeError, ValueError):
        return None


class _OriginBoundRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward request payloads or credentials to another origin."""

    forwarded_headers = {"user-agent", "accept", "accept-encoding"}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original_origin = _http_origin(req.full_url)
        redirect_origin = _http_origin(newurl)
        if original_origin is None or redirect_origin is None:
            return None
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None or original_origin == redirect_origin:
            return redirected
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
    if _http_origin(request.full_url) is None:
        raise ValueError("translator request URL must be HTTP(S) without embedded credentials")
    return urllib.request.build_opener(
        _OriginBoundRedirectHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    ).open(request, timeout=timeout)


def resolve_vision_endpoint(args):
    base = args.url or os.environ.get("KCPP_URL")
    if not base:
        for cand in (Path.cwd() / "koboldcpp_endpoint.json", SCRIPT_DIR / "koboldcpp_endpoint.json"):
            if cand.is_file():
                try:
                    base = json.loads(cand.read_text(encoding="utf-8")).get("url")
                    if base:
                        print(f"using endpoint from {cand}")
                        break
                except Exception:
                    pass
    if not base:
        die("no endpoint. Pass --url http://...trycloudflare.com (see the Colab PUBLIC "
            "ENDPOINT URL banner), set $KCPP_URL, or drop koboldcpp_endpoint.json here.")
    base = strip_url_suffix(base.rstrip("/"))
    try:
        info = http_json(base + "/api/extra/version", timeout=15)
        print(f"vision endpoint OK: {base}  (KoboldCpp {info.get('version', '?')})")
    except Exception as e:
        die(f"vision endpoint not responding at {base} ({e}). Is the Colab VM still running?")
    return base


def resolve_text_endpoint(args):
    base = args.text_url or os.environ.get("KCPP_TEXT_URL")
    if not base:
        return None
    base = strip_url_suffix(base.rstrip("/"))
    try:
        http_json(base + "/api/extra/version", timeout=15)
        print(f"text staff endpoint OK: {base}")
    except Exception as e:
        die(f"--text-url endpoint not responding at {base} ({e})")
    return base


def http_json(url, payload=None, timeout=300):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Client-Agent": "manga-translator:1.0:arena"}
    req = urllib.request.Request(url, data=data, headers=headers)
    with _open_url(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def chat_call(base, messages, max_tokens=2000, temperature=0.15, retries=2):
    payload = {"model": "koboldcpp", "messages": messages,
               "max_tokens": max_tokens, "temperature": temperature}
    last = None
    for attempt in range(retries + 1):
        try:
            resp = http_json(base + "/v1/chat/completions", payload)
            return strip_think(resp["choices"][0]["message"]["content"] or "")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:300]
            if e.code < 500 and attempt == retries:
                die(f"API error {e.code}: {body}")
            last = f"HTTP {e.code}: {body}"
        except Exception as e:
            last = str(e)
        time.sleep(3 * (attempt + 1))
    die(f"chat call failed after retries: {last}")


def strip_think(text):
    low = text
    while True:
        start = low.find("<think>")
        if start == -1:
            return low.strip()
        end = low.find("</think>", start)
        if end == -1:
            return low[:start].strip()
        low = low[:start] + low[end + len("</think>"):]


def extract_json(text):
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
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    start = None
    return None


def encode_image(path):
    mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def vision_message(text, image_path=None, think=False):
    if not think and "/no_think" not in text:
        text += "  /no_think"
    content = [{"type": "text", "text": text}]
    if image_path:
        content.append({"type": "image_url", "image_url": {"url": encode_image(image_path)}})
    return {"role": "user", "content": content}


# --------------------------------------------------------------------------- #
# input discovery + PDF handling (poppler)
# --------------------------------------------------------------------------- #

def tool_exists(name):
    return shutil.which(name) is not None


def validate_dpi(value):
    """Bound rasterization work consistently across CLI and web callers."""
    try:
        dpi = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"dpi must be an integer from {MIN_DPI} to {MAX_DPI}") from exc
    if not MIN_DPI <= dpi <= MAX_DPI:
        raise ValueError(f"dpi must be an integer from {MIN_DPI} to {MAX_DPI}")
    return dpi


def pdf_has_text_layer(pdf):
    try:
        out = subprocess.run(["pdftotext", "-q", str(pdf), "-"],
                             capture_output=True, text=True, timeout=120, check=True).stdout
        return len(out.replace("\f", "").strip()) >= 10, out
    except Exception:
        return False, ""


def pdf_rasterize(pdf, dpi):
    """Rasterize PDF pages to PNGs; returns list of image paths (ordered by page number)."""
    dpi = validate_dpi(dpi)
    if not tool_exists("pdftoppm"):
        die("pdftoppm not found — install poppler-utils ('apt install poppler-utils', "
            "preinstalled on Colab) or use --text-layer-only sources.")
    with tempfile.TemporaryDirectory(prefix="mtpages_") as td:
        prefix = os.path.join(td, "page")
        subprocess.run(["pdftoppm", "-png", "-r", str(dpi), str(pdf), prefix],
                       check=True, timeout=900)
        pages = sorted(glob.glob(prefix + "*.png"),
                       key=lambda p: int("".join(c for c in Path(p).stem if c.isdigit()) or 0))
        if not pages:
            raise RuntimeError("pdftoppm produced no pages — is the PDF valid/undamaged?")
        # pdftoppm writes into its temp dir; move to a stable temp dir for the request loop
        stable = tempfile.mkdtemp(prefix="mtraster_")
        out = []
        for i, p in enumerate(pages, 1):
            dst = os.path.join(stable, f"{Path(pdf).stem}-p{i:03d}.png")
            shutil.move(p, dst)
            out.append(dst)
        return out


def collect_jobs(input_path, force_scan=False):
    root = Path(input_path)
    if not root.exists():
        die(f"input not found: {root}")
    files = sorted([root]) if root.is_file() else \
        sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith("."))
    jobs = []
    for f in files:
        ext = f.suffix.lower()
        if ext in IMAGE_EXTS:
            jobs.append({"src": f, "type": "image"})
        elif ext == ".pdf":
            if not tool_exists("pdftotext"):
                die("pdftotext not found — install poppler-utils to translate PDFs "
                    "('apt install poppler-utils', preinstalled on Colab).")
            has_text, text = pdf_has_text_layer(f)
            if has_text and not force_scan:
                pages = [p.strip() for p in text.split("\f") if p.strip()]
                jobs.append({"src": f, "type": "pdf-text", "text_pages": pages})
                print(f"  pdf (text layer, {len(pages)} pages): {f.name}")
            else:
                reason = "forced" if force_scan else "no text layer"
                jobs.append({"src": f, "type": "pdf-scan"})
                print(f"  pdf ({reason}, will rasterize): {f.name}")
        else:
            print(f"  skipping unsupported file: {f.name}")
    if not jobs:
        die("no images or PDFs found in the input")
    return jobs


# --------------------------------------------------------------------------- #
# translation
# --------------------------------------------------------------------------- #

def vision_page(base, persona, prompt, img, think):
    raw = chat_call(base, [{"role": "system", "content": persona}, vision_message(prompt, img, think)])
    parsed = extract_json(raw)
    if not isinstance(parsed, dict) or "segments" not in parsed:
        raise ValueError("vision model did not return parseable page JSON")
    return parsed


def staff_translate(text_base, to, src_lang, segments):
    """Second staff: translate the extracted originals on a dedicated text endpoint."""
    originals = [s.get("original", "") for s in segments]
    payload = json.dumps(originals, ensure_ascii=False)
    user = (f"Source language: {src_lang or 'auto'}. Translate this JSON array of lines into "
            f"{to}. Return ONLY a JSON array of the same length:\n{payload}")
    raw = chat_call(text_base, [{"role": "system", "content": TEXT_STAFF_PERSONA.format(
        **{"from": src_lang or "source", "to": to})}, {"role": "user", "content": user}])
    arr = None
    try:
        cand = raw[raw.index("["):raw.rindex("]") + 1]
        arr = json.loads(cand)
    except Exception:
        arr = extract_json(raw)
    if isinstance(arr, list) and len(arr) == len(originals):
        return [str(x) for x in arr]
    # count mismatch — fall back to one-by-one so nothing is lost
    out = []
    for o in originals:
        r = chat_call(text_base, [{"role": "system", "content": TEXT_STAFF_PERSONA.format(
            **{"from": src_lang or "source", "to": to})},
            {"role": "user", "content": f"Translate into {to}:\n{o}"}])
        out.append(r)
    return out


def translate_job(base, text_base, job, to, think, force_scan, dpi):
    src = job["src"]
    pages = []  # list of {page, language, segments:[...], reading_note}
    if job["type"] == "image":
        p = vision_page(base, VISION_PERSONA.format(to=to),
                        TRANSLATE_PROMPT.format(to=to), str(src), think)
        pages.append({"page": 1, **p})
    elif job["type"] == "pdf-text":
        for i, ptext in enumerate(job["text_pages"], 1):
            prompt = (f'Translate this page of a novel PDF into {to}. Output STRICT JSON: '
                      '{{"language": "<source language>", "segments": [{"kind": "dialogue|inner|'
                      '"caption|sign|sfx", "speaker": null, "original": "<verbatim line or '
                      'paragraph>", "translation": "<' + to + ' translation>"}], "reading_note": ""}} '
                      "Keep one segment per paragraph/line.\n\nPAGE TEXT:\n" + ptext[:6000])
            p = vision_page(base, VISION_PERSONA.format(to=to), prompt, None, think)
            pages.append({"page": i, **p})
    elif job["type"] == "pdf-scan":
        imgs = pdf_rasterize(src, dpi)
        for i, img in enumerate(imgs, 1):
            p = vision_page(base, VISION_PERSONA.format(to=to),
                            TRANSLATE_PROMPT.format(to=to), img, think)
            pages.append({"page": i, **p})
            print(f"    page {i}/{len(imgs)}: {len(p.get('segments', []))} segments")

    # second staff pass (translations replaced by the dedicated text model)
    if text_base:
        for p in pages:
            segs = p.get("segments") or []
            if segs:
                translations = staff_translate(text_base, to, p.get("language"), segs)
                for s, t in zip(segs, translations):
                    s["translation"] = t
    result = {"source": Path(src).name, "translated_to": to, "pages": pages, "_type": job["type"]}
    if job["type"] == "pdf-scan":
        result["_rasters"] = imgs            # internal: kept for panel rendering
        result["_raster_dir"] = os.path.dirname(imgs[0])  # internal: temp dir to clean up
    return result


def write_outputs(outdir, stem, result):
    outdir.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in result.items() if not k.startswith("_")}
    lines = []
    for p in result["pages"]:
        lines.append(f"== page {p.get('page', '?')} ==")
        segs = p.get("segments") or []
        if not segs:
            lines.append("(no text found)")
        for s in segs:
            label = s.get("kind") or "text"
            if s.get("speaker"):
                label = f"{label}/{s['speaker']}"
            lines.append(f"[{label}] {s.get('original', '')}")
            lines.append(f"  → {s.get('translation') or '(untranslated)'}")
            lines.append("")
        if p.get("reading_note"):
            lines.append(f"(layout: {p['reading_note']})")
    (outdir / f"{stem}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (outdir / f"{stem}.json").write_text(
        json.dumps(clean, indent=1, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# rendering: translated output back as image batch / PDF (Pillow optional)
# --------------------------------------------------------------------------- #

def _load_font(size):
    try:
        from PIL import ImageFont
        try:
            return ImageFont.load_default(size=size)
        except TypeError:  # older Pillow: fixed bitmap font
            return ImageFont.load_default()
    except ImportError:
        return None


def _wrap(draw, text, font, width):
    if not text:
        return [""]
    lines, cur = [], ""
    for word in str(text).split(" "):
        t = (cur + " " + word).strip()
        if draw.textlength(t, font=font) <= width:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def _panel_height(page, to, font, font_s, width, margin=14):
    from PIL import Image, ImageDraw
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    h = margin * 2 + 26
    for s in page.get("segments") or []:
        head = f"[{s.get('kind') or 'text'}{'/' + s['speaker'] if s.get('speaker') else ''}]"
        h += len(_wrap(probe, f"{head} {s.get('original', '')}", font_s, width - margin * 2)) * 17
        h += len(_wrap(probe, f"→ {s.get('translation') or ''}", font, width - margin * 2)) * 20 + 8
    if page.get("reading_note"):
        h += 18
    return max(120, h)


def _draw_panel(draw, page, to, font, font_s, width, height, margin=14):
    y = margin
    draw.text((margin, y), f"── TRANSLATION ({to}) ──", fill=(163, 230, 53), font=font_s)
    y += 26
    for s in page.get("segments") or []:
        head = f"[{s.get('kind') or 'text'}{'/' + s['speaker'] if s.get('speaker') else ''}]"
        for ln in _wrap(draw, f"{head} {s.get('original', '')}", font_s, width - margin * 2):
            draw.text((margin, y), ln, fill=(150, 150, 155), font=font_s)
            y += 17
        for ln in _wrap(draw, f"→ {s.get('translation') or '(untranslated)'}", font, width - margin * 2):
            draw.text((margin, y), ln, fill=(235, 235, 240), font=font)
            y += 20
        y += 8
    if page.get("reading_note"):
        draw.text((margin, y), f"(layout: {page['reading_note']})", fill=(110, 110, 115), font=font_s)


def _compose_page(img, page, to, font, font_s):
    from PIL import Image, ImageDraw
    w, h = img.size
    ph = _panel_height(page, to, font, font_s, w)
    canvas = Image.new("RGB", (w, h + ph), (16, 16, 18))
    canvas.paste(img, (0, 0))
    draw = ImageDraw.Draw(canvas)
    _draw_panel(draw, page, to, font, font_s, w, ph)
    return canvas


def _text_page(page, to, font, font_s, size=(1240, 1754)):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (250, 250, 248))
    draw = ImageDraw.Draw(img)
    y = 60
    draw.text((60, y), f"── TRANSLATION ({to}) ──", fill=(90, 120, 30), font=font_s)
    y += 34
    for s in page.get("segments") or []:
        if s.get("speaker"):
            draw.text((60, y), str(s["speaker"]), fill=(120, 120, 120), font=font_s)
            y += 18
        for ln in _wrap(draw, s.get("original", ""), font_s, size[0] - 120):
            draw.text((60, y), ln, fill=(150, 150, 150), font=font_s)
            y += 17
        for ln in _wrap(draw, f"→ {s.get('translation') or ''}", font, size[0] - 120):
            draw.text((60, y), ln, fill=(25, 25, 28), font=font)
            y += 22
        y += 6
        if y > size[1] - 100:
            break
    return img


def render_translated(result, src_path, outdir, dpi=150):
    """Render translation panels back onto pages: <stem>_translated.pdf (PDFs) or
    <stem>_translated.png (images). Returns list of Paths; [] when Pillow is missing."""
    dpi = validate_dpi(dpi)
    try:
        from PIL import Image
    except ImportError:
        return []
    font, font_s = _load_font(15), _load_font(12)
    outdir = Path(outdir)
    out = []
    stem = Path(src_path).stem
    ptype = result.get("_type", "image")
    if ptype in ("pdf-scan", "pdf-text"):
        pages = []
        if ptype == "pdf-scan":
            rasters = result.get("_rasters") or []
            for i, p in enumerate(result["pages"]):
                img = (Image.open(rasters[i]) if i < len(rasters)
                       else Image.new("RGB", (1240, 1754), (245, 245, 245)))
                pages.append(_compose_page(img, p, result.get("translated_to", "en"), font, font_s))
        else:
            for p in result["pages"]:
                pages.append(_text_page(p, result.get("translated_to", "en"), font, font_s))
        if pages:
            pdfp = outdir / f"{stem}_translated.pdf"
            pages[0].save(pdfp, save_all=True, append_images=pages[1:], resolution=dpi)
            out.append(pdfp)
    else:
        img = Image.open(src_path)
        page = (result["pages"][0] if result.get("pages") else {"segments": []})
        outp = outdir / f"{stem}_translated.png"
        _compose_page(img.convert("RGB"), page, result.get("translated_to", "en"), font, font_s).save(outp)
        out.append(outp)
    return out


def cleanup_result(result):
    """Remove temp raster dirs referenced by internal keys (_raster_dir)."""
    rd = result.get("_raster_dir")
    if rd:
        shutil.rmtree(rd, ignore_errors=True)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="image/PDF file or a folder containing them")
    ap.add_argument("-o", "--out", default="translated", help="output folder (default ./translated)")
    ap.add_argument("--to", default="en", help="target language (default en)")
    ap.add_argument("--url", help="vision/translation KoboldCpp endpoint (or $KCPP_URL)")
    ap.add_argument("--text-url", help="optional second-staff translation endpoint (or $KCPP_TEXT_URL)")
    ap.add_argument("--dpi", type=int, default=150, help="rasterization DPI for scanned PDFs (default 150)")
    ap.add_argument("--force", action="store_true", help="re-translate files that already have outputs")
    ap.add_argument("--force-scan", action="store_true", help="ignore PDF text layers, always OCR pages")
    ap.add_argument("--no-render", action="store_true",
                    help="skip rendering output images/PDF (text outputs only)")
    ap.add_argument("--think", action="store_true", help="enable model thinking per page (slower, deeper)")
    args = ap.parse_args()
    try:
        args.dpi = validate_dpi(args.dpi)
    except ValueError as exc:
        ap.error(str(exc))

    base = resolve_vision_endpoint(args)
    text_base = resolve_text_endpoint(args)
    if text_base:
        print("second staff enabled: vision model extracts, text model translates")

    jobs = collect_jobs(args.input, force_scan=args.force_scan)
    outdir = Path(args.out)
    print(f"{len(jobs)} file(s) to translate -> {outdir}/")

    ok, failed, skipped = 0, 0, 0
    for n, job in enumerate(jobs, 1):
        src = job["src"]
        stem = Path(src).stem
        if not args.force and (outdir / f"{stem}.json").is_file():
            print(f"[{n}/{len(jobs)}] skip (exists): {src.name}")
            skipped += 1
            continue
        print(f"[{n}/{len(jobs)}] {job['type']}: {src.name}")
        result = None
        try:
            result = translate_job(base, text_base, job, args.to, args.think,
                                   args.force_scan, args.dpi)
            write_outputs(outdir, stem, result)
            segcount = sum(len(p.get("segments") or []) for p in result["pages"])
            print(f"    -> {stem}.txt/.json ({len(result['pages'])} page(s), {segcount} segments)")
            if not args.no_render:
                rendered = render_translated(result, src, outdir, args.dpi)
                for r in rendered:
                    print(f"    -> {r.name} (rendered)")
                if not rendered:
                    print("    (install Pillow for image/PDF output: pip install pillow)")
            ok += 1
        except SystemExit:
            raise
        except Exception as e:
            print(f"    ! FAILED: {e}")
            failed += 1
        finally:
            if result:
                cleanup_result(result)
    print(f"\ndone: {ok} translated, {skipped} skipped, {failed} failed -> {outdir}/")
    if failed:
        sys.exit(2)


if __name__ == "__main__":
    main()
