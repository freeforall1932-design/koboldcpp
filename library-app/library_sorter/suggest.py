"""Bucket suggestions: read a report or a backup, propose buckets, learn from the accepted.

`collect_suggestions` is offline (genres and cached labels), `confirm_suggestions` is the
interactive gate, and `write_learned_rules` turns the accepted ones into a rules file.
"""

import difflib
import json
import os
import re

from collections import OrderedDict
from pathlib import Path

from .common import (
    info,
    norm_text,
)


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
