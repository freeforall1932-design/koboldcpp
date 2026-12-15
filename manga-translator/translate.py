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
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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


def pdf_has_text_layer(pdf):
    try:
        out = subprocess.run(["pdftotext", "-q", str(pdf), "-"],
                             capture_output=True, text=True, timeout=120, check=True).stdout
        return len(out.replace("\f", "").strip()) >= 10, out
    except Exception:
        return False, ""


def pdf_rasterize(pdf, dpi):
    """Rasterize PDF pages to PNGs; returns list of image paths (ordered by page number)."""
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
        shutil.rmtree(os.path.dirname(imgs[0]), ignore_errors=True)

    # second staff pass (translations replaced by the dedicated text model)
    if text_base:
        for p in pages:
            segs = p.get("segments") or []
            if segs:
                translations = staff_translate(text_base, to, p.get("language"), segs)
                for s, t in zip(segs, translations):
                    s["translation"] = t
    return {"source": Path(src).name, "translated_to": to, "pages": pages}


def write_outputs(outdir, stem, result):
    outdir.mkdir(parents=True, exist_ok=True)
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
        json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")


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
    ap.add_argument("--think", action="store_true", help="enable model thinking per page (slower, deeper)")
    args = ap.parse_args()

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
        try:
            result = translate_job(base, text_base, job, args.to, args.think,
                                   args.force_scan, args.dpi)
            write_outputs(outdir, stem, result)
            segcount = sum(len(p.get("segments") or []) for p in result["pages"])
            print(f"    -> {stem}.txt/.json ({len(result['pages'])} page(s), {segcount} segments)")
            ok += 1
        except SystemExit:
            raise
        except Exception as e:
            print(f"    ! FAILED: {e}")
            failed += 1
    print(f"\ndone: {ok} translated, {skipped} skipped, {failed} failed -> {outdir}/")
    if failed:
        sys.exit(2)


if __name__ == "__main__":
    main()
