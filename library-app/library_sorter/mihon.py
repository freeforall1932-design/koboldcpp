"""The Mihon/Tachiyomi backup sorter: categories, ComicInfo.xml, the review category.

Writes a new `.tachibk` (the protobuf codec preserves everything it does not understand) and
never touches Mihon's database, so restoring is the only path back.
"""

import json
import librarian
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET

from collections import Counter
from pathlib import Path

from .common import (
    COMICINFO_NAME,
    MODEL_MODES,
    ModelError,
    REVIEW_CATEGORY,
    atomic_write_bytes,
    chunked,
    die,
    info,
    norm_text,
    warn,
)

from .media import (
    fetch_thumbnail,
    pick_reply,
    prepare_image_item,
    second_opinion,
)

from .model import (
    DecisionCache,
    cache_worthy,
    chat,
    check_model,
    check_second,
    require_vision,
    second_endpoint,
)

from .protobuf import (
    MihonBackup,
    MihonCategory,
    load_backup,
    wrap_backup,
)

from .review import (
    Answers,
    _answered,
    _ask,
    _choose_bucket,
    _wanted_bucket,
)

from .rules import (
    SORT_PERSONA,
    candidate_buckets,
    default_bucket,
    load_rules,
    make_decision,
    mihon_haystack,
    mihon_prompt,
    resolve_bucket,
    review_question,
    rules_fingerprint,
)

from .suggest import (
    collect_suggestions,
    confirm_suggestions,
    write_jsonl,
    write_learned_rules,
)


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



def _mihon_second_opinion(base, ruleset, cover, args, api_key=None):
    """Ask again on the cover as a ranked shortlist, then fold it back into a decision."""
    opinion = second_opinion(base, cover, ruleset, args, api_key=api_key)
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
    second_base, second_key = second_endpoint(args)
    if mode != "offline":
        base = librarian.resolve_endpoint(args)
        check_model(base, strict=args.require_abliterated)
        require_vision(base, needed=mode in ("auto", "thumbnail"))
        if second_base:
            info(f"escalation endpoint: {second_base} (bulk pass stays on {base})")
            check_second(second_base, second_key, primary=base)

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
                        better = _mihon_second_opinion(second_base or base, ruleset, cover,
                                                       args, api_key=second_key)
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
