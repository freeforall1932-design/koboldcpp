#!/usr/bin/env python3
"""Phase 0 worksheet — turn a real sorting run into the numbers the plan needs.

`WORKLIST.md` "The plan now" puts one gate in front of everything else: a real-device pass
whose output is *measurements*, not an impression. This reads a folder that
`sorter.py media` produced (plus its review artefacts) and prints them.

    python3 library-app/tools/phase0_report.py --out ~/Pictures/sorted
    python3 library-app/tools/phase0_report.py --out ... --json     # for a notebook
    python3 library-app/tools/phase0_report.py --out ... --strict   # exit 1 if a bar fails
    python3 library-app/tools/phase0_report.py --out ... --audit 40 # sample the unreviewed

What it can measure, and what it cannot:

| Number | Source | Honest caveat |
|---|---|---|
| items, per-bucket counts | `sort-report.jsonl` | — |
| decider (rule / model / default) | `source` in the report | `+2nd` counted separately, it is not a fourth decider |
| review volume | `needs_review` | — |
| escalation share | `source` ending in `+2nd` | — |
| default-hit rate, miss rate per bucket | `review-answers.jsonl`, else the journal, else the session | only exists for items a human actually reviewed |
| throughput | `sort-manifest.jsonl` `ts` | includes model latency and your coffee breaks |
| VRAM headroom, phone restore, tokens/100 | **you** | printed as blanks, deliberately |

The unreviewed majority has no ground truth unless someone looks at it, so `--audit N` writes a
skeleton (`phase0-audit.jsonl`) with `verdict` empty for N random unreviewed items: fill it with
`ok`, or with the bucket it should have been, then pass it back with `--labels`. That folds hand
labels in as if they had been reviewed, which is the only way to get a miss rate over the whole
run instead of over the reviewed slice.

Exit codes: 0 = report printed, 1 = `--strict` and a bar failed, 2 = nothing to read.
"""
import argparse
import json
import random
import sys
from collections import Counter, OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from library_sorter.journal import (  # noqa: E402
    REVIEW_JOURNAL,
    REVIEW_SESSION,
)
from library_sorter.common import MANIFEST_NAME, REPORT_NAME  # noqa: E402

# The answers log is written by `review_media`, one row per answered item.
ANSWERS_NAME = "review-answers.jsonl"
AUDIT_NAME = "phase0-audit.jsonl"

BARS = OrderedDict([
    ("review_volume", ("≤20%", "share of items flagged for review")),
    ("default_hit", (">=80%", "when a flagged item was reviewed, was its bucket right?")),
    ("escalation_share", ("≤20%", "share of items that needed the second opinion")),
])


def read_jsonl(path):
    """Rows of a JSON-lines file, skipping the torn last line a crash can leave."""
    if path is None:
        return []
    path = Path(path)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def find_file(root, name, wanted=None):
    """`name` in the root, then one level down (`--layout tree` puts it deeper)."""
    root = Path(root)
    direct = root / name
    if direct.is_file():
        return direct
    for child in sorted(root.rglob(name)):
        if wanted is None or child.parent.name == wanted:
            return child
    if wanted is None:
        for child in sorted(root.rglob(name)):
            return child
    return None


def key_of(row):
    for name in ("src", "path", "source", "id", "key"):
        value = row.get(name)
        if value:
            return str(value)
    return ""


def index_by_path(rows, key_names=("id", "path", "key", "src")):
    """Map input path -> row, plus a basename index for the rows whose basename is unique."""
    by_path, by_name = {}, Counter()
    for row in rows:
        key = key_of(row)
        if not key:
            continue
        by_path[key] = row
        by_name[Path(key).name] += 1
    unique = {Path(key).name: row for key, row in by_path.items()
              if by_name[Path(key).name] == 1}
    return by_path, unique


def lookup(by_path, unique, key):
    row = by_path.get(key)
    if row is not None:
        return row
    return unique.get(Path(key).name)


def reviewed_truth(root):
    """Where each reviewed item ended up, and why we believe it.

    Preference order matters: the answers log is per item and written by the move itself;
    the journal is the same information with timestamps but rotates; the session is the
    snapshot the pane resumes from. Each source is annotated so the report says where the
    numbers came from instead of pretending they are all equally solid.
    """
    truth, source = {}, ""

    for row in read_jsonl(find_file(root, ANSWERS_NAME)):
        key = key_of(row)
        if not key:
            continue
        answer = row.get("answer")
        bucket = row.get("bucket") or ""
        kept = bool(answer) and not row.get("asked_to_move")
        truth[key] = {"to": None if kept else bucket, "bucket": bucket, "from": "answers"}
    if truth:
        source = ANSWERS_NAME

    if not truth:
        for record in read_jsonl(find_file(root, REVIEW_JOURNAL)):
            if record.get("event") != "commit" or record.get("dry"):
                continue
            for change in record.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                key = str(change.get("id") or "")
                if not key:
                    continue
                truth.setdefault(key, {"to": change.get("to"),
                                       "bucket": change.get("to") or change.get("from") or "",
                                       "from": "journal"})
        if truth:
            source = REVIEW_JOURNAL

    if not truth:
        session = find_file(root, REVIEW_SESSION)
        if session is not None:
            try:
                data = json.loads(session.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
            for entry in (data.get("committed") or []):
                if not isinstance(entry, dict):
                    continue
                key, bucket = str(entry.get("key") or ""), str(entry.get("bucket") or "")
                if not key:
                    continue
                kept = bucket in ("", "kept")
                truth.setdefault(key, {"to": None if kept else bucket, "bucket": bucket,
                                       "from": "session"})
            if truth:
                source = REVIEW_SESSION

    return truth, source


def hand_labels(root, path):
    """`--labels`: audit rows a human filled in (`verdict: "ok"` or a bucket name)."""
    labels = {}
    for row in read_jsonl(path):
        key = key_of(row)
        verdict = str(row.get("verdict") or "").strip()
        if not key or not verdict:
            continue
        kept = verdict.lower() in ("ok", "yes", "keep", "y")
        # "ok" means "the bucket it landed in was right", so the bucket stays unknown here
        # and build_report falls back to the predicted one; anything else names the miss.
        labels[key] = {"to": None if kept else verdict, "bucket": "" if kept else verdict,
                       "from": "labels"}
    return labels


def percent(part, whole):
    return f"{100.0 * part / whole:.1f}%" if whole else "—"


def build_report(root, labels_path=None):
    root = Path(root).expanduser()
    report_path = find_file(root, REPORT_NAME) or find_file(root, "sort-report.jsonl")
    rows = read_jsonl(report_path) if report_path else []
    if not rows:
        raise SystemExit(f"no rows to read: expected a {REPORT_NAME} under {root}")

    items = len(rows)
    buckets = Counter(str(row.get("bucket") or "?") for row in rows)
    # Two different questions, so two counters: *what* decided (shares sum to 100%) and
    # *how many needed a re-read* (the escalation, reported as its own bar).
    sources = Counter()
    escalated = 0
    for row in rows:
        text = str(row.get("source") or "")
        if "2nd" in text:
            escalated += 1
        base = text.replace("+2nd", "").strip() or text
        if "rule" in base:
            sources["rule"] += 1
        elif "default" in base:
            sources["default"] += 1
        elif "model" in base:
            sources["model"] += 1
        else:
            sources[base or "?"] += 1
    reviewed_flag = [row for row in rows if row.get("needs_review")]

    truth, truth_source = reviewed_truth(root)
    hand = hand_labels(root, labels_path) if labels_path else {}
    if hand:
        truth.update(hand)
        truth_source = (truth_source + " + " + Path(labels_path).name) if truth_source \
            else Path(labels_path).name

    by_path, unique = index_by_path(rows)
    judged = []          # (predicted, final, kept)
    judged_buckets = Counter()
    for key, answer in truth.items():
        row = lookup(by_path, unique, key)
        if row is None:
            continue
        predicted = str(row.get("bucket") or "?")
        final = answer.get("bucket") or predicted
        kept = answer.get("to") is None and (final == predicted or final in ("", "kept"))
        judged.append({"key": key, "predicted": predicted, "final": final,
                       "kept": kept, "from": answer.get("from")})
        judged_buckets[predicted] += 1

    kept_count = sum(1 for item in judged if item["kept"])
    moved = [item for item in judged if not item["kept"]]
    missed_by = Counter()
    for item in moved:
        missed_by[f"{item['predicted']} -> {item['final']}"] += 1

    per_bucket = []
    for name, count in buckets.most_common():
        in_bucket = [item for item in judged if item["predicted"] == name]
        bad = sum(1 for item in in_bucket if not item["kept"])
        per_bucket.append({
            "bucket": name, "items": count, "share": percent(count, items),
            "reviewed": len(in_bucket),
            "miss_rate": percent(bad, len(in_bucket)) if in_bucket else "—",
        })

    stamped = []
    for row in read_jsonl(find_file(root, MANIFEST_NAME)):
        text = str(row.get("ts") or "")
        if len(text) >= 19:
            stamped.append(text)
    throughput = None
    if len(stamped) > 1:
        try:
            from datetime import datetime
            first = datetime.fromisoformat(min(stamped))
            last = datetime.fromisoformat(max(stamped))
            minutes = (last - first).total_seconds() / 60.0
            if minutes > 0:
                throughput = {"minutes": round(minutes, 1),
                              "per_minute": round(items / minutes, 1)}
        except ValueError:
            throughput = None

    review_share = len(reviewed_flag) / items
    escalation = escalated / items
    default_hit = (kept_count / len(judged)) if judged else None
    checks = {
        "review_volume": {"value": percent(len(reviewed_flag), items),
                          "raw": review_share, "bar": BARS["review_volume"][0],
                          "ok": review_share <= 0.20},
        "default_hit": {"value": percent(kept_count, len(judged)) if judged else "—",
                        "raw": default_hit, "bar": BARS["default_hit"][0],
                        "ok": None if default_hit is None else default_hit >= 0.80},
        "escalation_share": {"value": percent(escalated, items),
                             "raw": escalation, "bar": BARS["escalation_share"][0],
                             "ok": escalation <= 0.20},
    }
    return {
        "root": str(root),
        "report": str(report_path),
        "items": items,
        "buckets": [{"bucket": name, "items": count, "share": percent(count, items)}
                    for name, count in buckets.most_common()],
        "sources": {name: {"items": count, "share": percent(count, items)}
                    for name, count in sources.most_common()},
        "review_flagged": len(reviewed_flag),
        "escalated": escalated,
        "truth_source": truth_source or "",
        "judged": len(judged),
        "kept": kept_count,
        "moved": len(moved),
        "per_bucket": per_bucket,
        "confusions": [{"move": name, "items": count}
                       for name, count in missed_by.most_common(5)],
        "throughput": throughput,
        "checks": checks,
        "manual": {"vram_headroom_gb": None, "phone_restore": None,
                   "tokens_per_100_items": None},
    }


def write_audit(root, count, seed=None):
    """Skeleton labels for the unreviewed items: the only way to measure the whole run."""
    root = Path(root).expanduser()
    rows = read_jsonl(find_file(root, REPORT_NAME))
    truth, _source = reviewed_truth(root)
    answered = set(truth) | {Path(key).name for key in truth}
    pending = [row for row in rows
               if key_of(row) not in answered and Path(key_of(row)).name not in answered]
    rng = random.Random(seed)
    sample = rng.sample(pending, min(count, len(pending))) if count else pending
    out = root / AUDIT_NAME
    with open(out, "w", encoding="utf-8") as handle:
        for row in sample:
            handle.write(json.dumps({
                "src": key_of(row), "bucket": row.get("bucket"),
                "confidence": row.get("confidence"), "why": row.get("why"),
                "verdict": "",
            }, ensure_ascii=False) + "\n")
    return out, len(sample), len(pending)


def render(data):
    """Markdown, because the output belongs in a WORKLOG entry."""
    lines = [f"## Phase 0 — `{data['root']}`", ""]
    lines.append(f"**{data['items']} items** from `{Path(data['report']).name}`.")
    lines.append("")
    lines += ["| Bucket | Items | Share | Reviewed | Miss rate |", "|---|---|---|---|---|"]
    for row in data["per_bucket"]:
        lines.append(f"| {row['bucket']} | {row['items']} | {row['share']} | "
                     f"{row['reviewed']} | {row['miss_rate']} |")
    lines.append("")
    reliance = " · ".join(f"{name} {entry['share']} ({entry['items']})"
                          for name, entry in data["sources"].items())
    lines.append(f"**Who decided:** {reliance}")
    lines.append(f"**Re-read by the escalation pass:** {data['escalated']} "
                 f"({percent(data['escalated'], data['items'])})")
    lines.append("")
    checks = data["checks"]
    for name, label in (("review_volume", "Review volume"),
                        ("default_hit", "Default was right"),
                        ("escalation_share", "Escalation share")):
        entry = checks[name]
        verdict = "PASS" if entry["ok"] else ("n/a" if entry["ok"] is None else "FAIL")
        lines.append(f"- **{label}**: {entry['value']} (bar {entry['bar']}) — {verdict}")
    if data["truth_source"]:
        lines.append(f"- measured on **{data['judged']}** reviewed item(s) "
                     f"({data['kept']} kept, {data['moved']} moved), truth from "
                     f"`{data['truth_source']}`")
    else:
        lines.append("- no review answers yet: the miss rate and the default-hit rate are "
                     "unmeasured (run the pane, or `--audit N` then `--labels`)")
    if data["confusions"]:
        lines.append("")
        lines.append("**Where the misses went:** " + " · ".join(
            f"{entry['move']} ({entry['items']})" for entry in data["confusions"]))
    if data["throughput"]:
        lines.append("")
        lines.append(f"**Throughput:** {data['items']} items in "
                     f"{data['throughput']['minutes']} min → "
                     f"{data['throughput']['per_minute']}/min (manifest timestamps; includes "
                     "model latency and pauses)")
    lines.append("")
    lines.append("**Fill in by hand** (this tool cannot see them): VRAM headroom after the "
                 "model loads · one phone restore of the rewritten backup · tokens per 100 "
                 "items from the preset's log.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Phase 0 worksheet: the measurements a real sorting run has to produce.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--out", required=True, metavar="DIR",
                        help="the folder `sorter.py media --out` wrote")
    parser.add_argument("--labels", metavar="FILE",
                        help=f"hand-labelled rows from `--audit` (default: {AUDIT_NAME} if it "
                             "has verdicts)")
    parser.add_argument("--audit", type=int, metavar="N",
                        help=f"write {AUDIT_NAME} with N unreviewed items to label by hand")
    parser.add_argument("--seed", type=int, default=None, help="make --audit sampling repeatable")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--strict", action="store_true",
                        help="exit 1 when a bar fails (for a CI/done gate)")
    args = parser.parse_args(argv)

    if args.audit:
        path, sampled, pending = write_audit(args.out, args.audit, args.seed)
        print(f"wrote {path}: {sampled} of {pending} unreviewed item(s) to label "
              f"(fill `verdict` with `ok` or the bucket it should have been, then rerun with "
              f"--labels {path})")

    labels = args.labels
    if labels is None:
        # the audit file is the obvious default, but only once someone filled it in
        candidate = Path(args.out).expanduser() / AUDIT_NAME
        if candidate.is_file() and any(row.get("verdict")
                                       for row in read_jsonl(candidate)):
            labels = candidate
    data = build_report(args.out, labels)
    if args.json:
        print(json.dumps(data, indent=1, ensure_ascii=False))
    else:
        print(render(data))
    failed = [name for name, entry in data["checks"].items() if entry["ok"] is False]
    if args.strict and failed:
        print(f"\nstrict: bar(s) failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
