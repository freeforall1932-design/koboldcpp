"""The standalone picture sorter: probe, classify, decide, sort, review.

Copy-only by design — the originals are never touched — and ambiguous pictures stay inside
their bucket in `_ambiguous/` until a human answers yes/no.
"""

import hashlib
import ipaddress
import json
import librarian
import os
import re
import shutil
import ssl
import struct
import sys
import urllib.request

from collections import Counter
from pathlib import Path

from .common import (
    EXTRA_EXTS,
    IMAGE_EXTS,
    MANIFEST_NAME,
    MODEL_MODES,
    ModelError,
    REJECT_DIR,
    REPORT_NAME,
    REVIEW_DIR,
    REVIEW_MANIFEST,
    SlotError,
    SlugRegistry,
    TAXONOMY_NAME,
    _move_with_sidecar,
    _patch_sidecar,
    _probability,
    _sidecar_of,
    atomic_write_bytes,
    chunked,
    die,
    info,
    norm_text,
    now_iso,
    sha256_file,
    slugify,
    unique_destination,
    warn,
)

from .journal import (
    _entry_id,
    _journal_path,
    _session_path,
    journal_append,
    read_journal,
    read_session,
    write_session,
)

from .model import (
    DecisionCache,
    chat,
    check_model,
    check_second,
    require_vision,
    second_endpoint,
)

from .review import (
    Answers,
    ReviewOptions,
    _answered,
    _ask,
    _choose_bucket,
    _review_destination,
    _rewrite_manifest_paths,
    _wanted_bucket,
)

from .rules import (
    SECOND_OPINION_PROMPT,
    SORT_PERSONA,
    _bucket_menu,
    candidate_buckets,
    canon_label,
    default_bucket,
    load_rules,
    looks_ambiguous,
    make_decision,
    media_haystack,
    media_prompt,
    resolve_bucket,
    review_question,
)

from .suggest import (
    collect_suggestions,
    confirm_suggestions,
    write_jsonl,
    write_learned_rules,
)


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



_DOWNLOAD_WARNINGS = {"left": 3, "suppressed": 0}



def _download_warning(url, exc):
    if _DOWNLOAD_WARNINGS["left"] > 0:
        _DOWNLOAD_WARNINGS["left"] -= 1
        warn(f"cover download failed ({url}): {exc}")
        if _DOWNLOAD_WARNINGS["left"] == 0:
            warn("further cover-download failures will be counted silently")
    else:
        _DOWNLOAD_WARNINGS["suppressed"] += 1



def _blocked_cover_url(url):
    """True for URLs a downloaded-from-a-backup cover must never fetch.

    Cover URLs come from untrusted Mihon backup metadata, so this is the
    sorter-side SSRF guard: anything `librarian._url_origin` rejects
    (non-HTTP, embedded credentials, malformed) plus literal-IP hosts in
    link-local (cloud metadata), multicast, reserved, or unspecified space.
    Literal loopback stays allowed — cover servers on the operator's own
    LAN/localhost are a legitimate shape. A public *hostname* resolving to a
    private address (DNS rebinding) is deliberately not claimed here: the
    response only ever lands in the local cover cache, never back to the
    URL's author.
    """
    origin = librarian._url_origin(url)
    if origin is None:
        return True
    try:
        ip = ipaddress.ip_address(origin[1])
    except ValueError:
        return False
    return ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified


class _CoverRedirectHandler(librarian._OriginBoundRedirectHandler):
    """Origin-bound redirects that also refuse to land on blocked hosts."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _blocked_cover_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_thumbnail(url, cache_dir, max_bytes=6 << 20):
    """Download a cover for guessing. Never sends credentials, never fatal."""
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    if _blocked_cover_url(url):
        _download_warning(url, "blocked non-public cover host")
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
        opener = urllib.request.build_opener(
            _CoverRedirectHandler(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        with opener.open(request, timeout=30) as resp:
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



def second_opinion(base, path, ruleset, args=None, api_key=None, **model_kwargs):
    """Re-ask one ambiguous picture as a ranked shortlist (the 'multiple reading' pass).

    ``args`` is optional so the slot can ask for a fresh reading without fabricating
    an argparse namespace; pass ``max_side``/``think``/``resize``/``retries`` to tune it,
    and ``api_key`` when ``base`` is the escalation endpoint rather than the primary one.
    """
    prompt = SECOND_OPINION_PROMPT.format(menu=_bucket_menu(ruleset))
    item = prepare_image_item(path, model_knob(args, "max_side", 1024, **model_kwargs))
    message = librarian.vision_message(
        prompt, [item], think=bool(model_knob(args, "think", False, **model_kwargs)),
        resize=bool(model_knob(args, "resize", True, **model_kwargs)))
    messages = [{"role": "system", "content": SORT_PERSONA}, message]
    text = chat(base, messages, max_tokens=900, temperature=0.1,
                retries=int(model_knob(args, "retries", 3, **model_kwargs)),
                api_key=api_key)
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
    second_base, second_key = second_endpoint(args)
    if mode != "offline":
        base = librarian.resolve_endpoint(args)
        model_name = check_model(base, strict=args.require_abliterated) or ""
        require_vision(base, needed=mode in ("auto", "thumbnail"))
        if second_base:
            info(f"escalation endpoint: {second_base} (bulk pass stays on {base})")
            check_second(second_base, second_key, primary=base)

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
    escalate_base = second_base or base
    if args.escalate and escalate_base and mode != "offline" and plan:
        escalated = 0
        second_errors = 0
        revised = []
        for path, digest, decision, probe in plan:
            if not decision.get("needs_review") or second_errors >= args.max_errors:
                revised.append((path, digest, decision, probe))
                continue
            try:
                opinion = second_opinion(escalate_base, path, ruleset, args,
                                        api_key=second_key)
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
        # Filter chips for a browser page: the bucket's published taxonomy first (stable,
        # from rules.json), then whatever visual tags the model added for this picture.
        bucket_tags = ruleset.tags_for(decision["bucket"])
        visual_tags = [norm_text(tag) for tag in (meta.get("tags") or []) if norm_text(tag)]
        tags = list(dict.fromkeys(bucket_tags + visual_tags))[:24]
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
                        # `tags` is what nh-dw-2.0's library.html filters on; `bucket_tags`
                        # is the stable half, so a chip can stay scoped to its bucket.
                        "tags": tags, "bucket_tags": bucket_tags,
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
                         "bucket": decision["bucket"], "tags": tags,
                         "source": decision["source"],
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
    # One file a browser page can read to build its filter chips without opening a single
    # sidecar — and the same list every sidecar's `bucket_tags` was cut from.
    atomic_write_bytes(out_dir / TAXONOMY_NAME,
                       json.dumps(ruleset.taxonomy(), indent=1,
                                  ensure_ascii=False).encode("utf-8"))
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
