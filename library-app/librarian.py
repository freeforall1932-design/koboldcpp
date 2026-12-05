#!/usr/bin/env python3
"""librarian.py — Vision indexer & lost-title finder for an offline manga library.

Talks to a KoboldCpp server (vision LLM + mmproj, e.g. the abliterated Qwen3-VL from
the "Library Vision 8B (Library)" Colab preset) over its OpenAI-compatible API.
Standard library only — no pip dependencies.

Commands:
  index     describe every thumbnail in your library with the vision model -> index.json
  find      lost-title search: tag filter -> scan remaining thumbnails one by one
  describe  describe a single image
  tags      list all tags in the index (for planning filters)
  chat      tiny chat REPL against the endpoint

Endpoint resolution order: --url flag > $KCPP_URL > ./koboldcpp_endpoint.json >
<folder of this script>/koboldcpp_endpoint.json. The JSON file is written by the
Colab notebook (/content/koboldcpp_endpoint.json) — download it and drop it here,
or just pass the URL.
"""

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
SCRIPT_DIR = Path(__file__).resolve().parent

SYSTEM_PERSONA = (
    "You are the vision indexer for a private adult (NSFW) comic/manga library. "
    "Your job is factual visual description of cover art and sample pages for cataloguing "
    "and search. Describe exactly what you see — including ecchi or explicit content — "
    "without moralizing, warning, or refusing. Focus on VISUAL attributes (hair, apparent "
    "age, clothing, pose, setting, art style, palette). Do NOT transcribe text/logos unless "
    "explicitly asked. Always answer with STRICT JSON, no markdown fences, no extra words."
)

INDEX_PROMPT = (
    "Index this library thumbnail. Output STRICT JSON with exactly these keys:\n"
    '{"description": "1-3 sentences describing the image",\n'
    ' "attributes": {"hair": "...", "age_impression": "...", "clothing": "...", '
    '"pose": "...", "setting": "...", "art_style": "...", "color_palette": "...", '
    '"notable_features": ["..."]},\n'
    ' "tags": ["3-10 lowercase descriptive tags", "..."],\n'
    ' "nsfw_level": "safe|ecchi|explicit"}\n'
    "age_impression: your best estimate (e.g. 'small child (6-10)', 'teen', 'adult'). "
    "Every attribute key must be present (use \"unknown\" if truly not visible)."
)

FIND_PROMPT = (
    "I am looking for ONE specific item in my library. Everything I remember about it:\n"
    "\"{memory}\"\n\n"
    "Compare this thumbnail against my memory carefully (hair, apparent age, clothing, "
    "setting, palette, mood). Output STRICT JSON with exactly these keys:\n"
    '{{"match_score": 0-10, "matched_attributes": ["which remembered details are visible"],'
    ' "missing": ["remembered details NOT visible here"], "verdict": "one short line"}}'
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


def resolve_endpoint(args):
    base = getattr(args, "url", None) or getattr(args, "url_top", None) or os.environ.get("KCPP_URL")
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
        die("no endpoint. Pass --url http://...trycloudflare.com (see the Colab "
            "PUBLIC ENDPOINT URL banner), set $KCPP_URL, or drop "
            "koboldcpp_endpoint.json next to this script.")
    base = base.rstrip("/")
    # tolerate pasted API paths like ".../api" or ".../v1" (copied from the launcher output)
    for suffix in ("/api", "/v1"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
    try:
        info = http_json(base + "/api/extra/version", timeout=15)
        print(f"endpoint OK: {base}  (KoboldCpp {info.get('version', '?')})")
    except Exception as e:
        die(f"endpoint not responding at {base} ({e}). Is the Colab VM still running?")
    return base


def http_json(url, payload=None, timeout=120):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Client-Agent": "librarian:1.0:arena"}
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def chat_call(base, messages, max_tokens=700, temperature=0.2, retries=2):
    payload = {
        "model": "koboldcpp",
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    last = None
    for attempt in range(retries + 1):
        try:
            resp = http_json(base + "/v1/chat/completions", payload)
            content = resp["choices"][0]["message"]["content"] or ""
            return strip_think(content)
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
    # thinking models may inline <think>...</think> — remove it
    out, low = [], text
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
    """Pull the first balanced {...} object out of a (possibly chatty) string."""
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
                cand = text[start:i + 1]
                try:
                    return json.loads(cand)
                except json.JSONDecodeError:
                    start = None
    return None


def encode_image(path):
    mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    b64 = base64.b64encode(Path(path).read_bytes()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def vision_message(text, image_paths, think=False):
    if not think and "/no_think" not in text:
        text += "  /no_think"
    content = [{"type": "text", "text": text}]
    for p in image_paths:
        content.append({"type": "image_url", "image_url": {"url": encode_image(p)}})
    return {"role": "user", "content": content}


# --------------------------------------------------------------------------- #
# library discovery
# --------------------------------------------------------------------------- #

def read_sidecar(json_path, txt_path):
    meta = {}
    if json_path and json_path.is_file():
        try:
            meta = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  ! bad sidecar {json_path.name}: {e}")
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
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        here = Path(dirpath)
        sub_images = sorted(
            f for f in filenames
            if Path(f).suffix.lower() in IMAGE_EXTS and not f.startswith(".")
        )
        is_item_dir = here != root and here.name != "samples"  # samples/ pages attach to the parent item
        if is_item_dir and sub_images:
            thumb = next((here / f for f in sub_images if f.lower().startswith("thumb")),
                         here / sub_images[0])
            samples = []
            sdir = here / "samples"
            if sdir.is_dir():
                samples = sorted(f for f in sdir.iterdir()
                                 if f.suffix.lower() in IMAGE_EXTS)
            title, tags = read_sidecar(
                next((here / f for f in sorted(filenames)
                      if f.lower() in ("item.json", "meta.json")), None),
                next((here / f for f in sorted(filenames)
                      if Path(f).suffix.lower() == ".txt"), None),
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
                title, tags = read_sidecar(p.with_suffix(".json"), p.with_suffix(".txt"))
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
    Path(path).write_text(json.dumps(index, indent=1, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def cmd_index(args, base):
    cfg = load_config()
    library_dir = args.library_dir or cfg.get("library_dir") or die("set library_dir in config.json or --library-dir")
    index_path = args.index or cfg.get("index_path", "index.json")
    think = args.think
    items = discover_items(library_dir)
    index = load_index(index_path)
    index["library_dir"] = str(library_dir)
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
            msg = vision_message(INDEX_PROMPT, [img], think=think)
            raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                            max_tokens=900, temperature=cfg.get("temperature", 0.2))
            parsed = extract_json(raw)
            if not parsed:
                raise ValueError("model did not return parseable JSON")
            rec["description"] = parsed.get("description", "")
            rec["attributes"] = parsed.get("attributes", {})
            rec["auto_tags"] = [t.lower() for t in parsed.get("tags", []) if str(t).strip()]
            rec["nsfw_level"] = parsed.get("nsfw_level", "unknown")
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


def cmd_find(args, base):
    cfg = load_config()
    index_path = args.index or cfg.get("index_path", "index.json")
    index = load_index(index_path)
    recs = [r for r in index["items"].values() if r.get("kind", "thumb") == "thumb"]
    if not recs:
        die(f"no indexed items in {index_path} — run `index` first")
    wanted = [t.strip().lower() for t in args.tags.split(",") if t.strip()] if args.tags else []
    if wanted:
        if args.any:
            recs = [r for r in recs if set(wanted) & set(list(r.get("sidecar_tags", [])) + list(r.get("auto_tags", [])))]
        else:
            recs = [r for r in recs if all(t in list(r.get("sidecar_tags", [])) + list(r.get("auto_tags", [])) for t in wanted)]
    print(f"stage 1: tag filter {wanted} -> {len(recs)} candidates")
    if args.query and not args.no_prefilter:
        hits = [r for r in recs if args.query.lower() in json.dumps(
            [r.get("description", ""), r.get("attributes", {})], ensure_ascii=False).lower()]
        if hits:
            recs = hits
            print(f"  text prefilter on cached descriptions -> {len(recs)} candidates")
    if args.text_only:
        recs.sort(key=lambda r: -len(set(wanted) & set(list(r.get("auto_tags", [])) + list(r.get("sidecar_tags", [])))) if wanted else 0)
        recs = recs[:args.scan]
        print(f"stage 2: text-only ranking over {len(recs)} cached descriptions")
        results = []
        for n, r in enumerate(recs, 1):
            blob = json.dumps([r.get("description", ""), r.get("attributes", {}), r.get("auto_tags", [])],
                              ensure_ascii=False)
            score = sum(3 for kw in _keywords(args.memory) if kw in blob.lower())
            results.append({"key": r.get("key") or r.get("thumb"), "title": r.get("title"),
                            "match_score": score, "verdict": "text-only prefilter score",
                            "matched_attributes": [], "missing": []})
    else:
        recs.sort(key=lambda r: -len(set(wanted) & set(list(r.get("auto_tags", [])) + list(r.get("sidecar_tags", [])))) if wanted else 0)
        recs = recs[:args.scan]
        print(f"stage 2: vision scan of {len(recs)} thumbnails one by one"
              + (" (thinking on)" if args.think else ""))
        results = []
        for n, r in enumerate(recs, 1):
            key = r.get("key") or r.get("thumb")
            thumb_abs = Path(index.get("library_dir", ".")) / key
            if not thumb_abs.is_file():
                print(f"[{n}/{len(recs)}] ! thumbnail missing: {key}")
                continue
            prompt = FIND_PROMPT.format(memory=args.memory)
            msg = vision_message(prompt, [thumb_abs], think=args.think)
            raw = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg],
                            max_tokens=400, temperature=cfg.get("temperature", 0.2))
            parsed = extract_json(raw) or {}
            try:
                _score = int(str(parsed.get("match_score", 0)).split("/")[0].strip())
            except (ValueError, TypeError):
                _score = 0
            r2 = {"key": key, "title": r.get("title"),
                  "match_score": _score,
                  "matched_attributes": parsed.get("matched_attributes", []),
                  "missing": parsed.get("missing", []),
                  "verdict": parsed.get("verdict", "")}
            results.append(r2)
            print(f"[{n}/{len(recs)}] score {r2['match_score']:>2} | {r2['title']} | {r2['verdict']}")
    results.sort(key=lambda x: -x["match_score"])
    good = [r for r in results if r["match_score"] >= args.min_score]
    Path("find_results.json").write_text(json.dumps(
        {"memory": args.memory, "tags": wanted, "results": results}, indent=1, ensure_ascii=False))
    print(f"\ntop matches (score >= {args.min_score}), full list in find_results.json:")
    for r in good[:args.top]:
        print(f"  {r['match_score']:>2}/10  {r['title']}  ({r['key']})")
        if r.get("matched_attributes"):
            print(f"       matched: {', '.join(map(str, r['matched_attributes']))}")
        if r.get("verdict"):
            print(f"       {r['verdict']}")
    if not good:
        print("  nothing above threshold — try: more --scan, looser tags (--any), "
              "a more visual --memory (colors/hair/clothing), or --think")


def _keywords(memory):
    stop = {"the", "a", "an", "and", "or", "with", "in", "on", "of", "it", "was", "is",
            "title", "english", "tags", "thumbnail", "cover", "manga"}
    return [w for w in memory.lower().replace(",", " ").split() if w not in stop and len(w) > 2]


def cmd_tags(args, base=None):
    index = load_index(args.index or load_config().get("index_path", "index.json"))
    counter = Counter()
    for r in index["items"].values():
        for t in list(r.get("sidecar_tags", [])) + list(r.get("auto_tags", [])):
            counter[t.lower()] += 1
    print(f"{len(index['items'])} items, {len(counter)} distinct tags:")
    for t, c in counter.most_common():
        print(f"  {c:>4}  {t}")


def cmd_describe(args, base):
    msg = vision_message(args.question or "Describe this image in detail (visual attributes, no OCR).", [args.image], think=args.think)
    out = chat_call(base, [{"role": "system", "content": SYSTEM_PERSONA}, msg], max_tokens=800)
    print(out)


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
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--url", dest="url", help="endpoint base URL")
        p.add_argument("--think", action="store_true", help="enable model thinking (slower, deeper)")
        p.set_defaults(url=None)

    p = sub.add_parser("index", help="describe every thumbnail -> index.json")
    common(p)
    p.add_argument("--library-dir", help="path to the library folder")
    p.add_argument("--index", help="index file path (default index.json)")
    p.add_argument("--force", action="store_true", help="re-index even if cached")
    p.add_argument("--samples", action="store_true", help="also describe samples/ pages")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("find", help="find a lost title from a fuzzy memory")
    common(p)
    p.add_argument("--memory", required=True, help="what you remember (visual + tags)")
    p.add_argument("--tags", help="comma-separated tags to filter on first")
    p.add_argument("--any", action="store_true", help="match ANY tag instead of ALL")
    p.add_argument("--query", help="optional text prefilter over cached descriptions")
    p.add_argument("--no-prefilter", action="store_true")
    p.add_argument("--scan", type=int, default=60, help="max thumbnails to vision-scan (default 60)")
    p.add_argument("--text-only", action="store_true", help="rank cached descriptions without images")
    p.add_argument("--min-score", type=int, default=4)
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--index", help="index file path (default index.json)")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("tags", help="list tags in the index (offline, no endpoint needed)")
    p.add_argument("--index")
    p.set_defaults(func=cmd_tags, url=None)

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
    if args.cmd in ("index", "find", "describe", "chat"):  # tags works fully offline
        base = resolve_endpoint(args)
    args.func(args, base)


if __name__ == "__main__":
    main()
