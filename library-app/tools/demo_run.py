#!/usr/bin/env python3
"""Demo run: a whole sorting pass, from a synthetic library, with no model and no GPU.

Why this exists: everything about Phase 0 ("does the taxonomy hold up, is the review volume
tolerable, is the worksheet honest?") is normally learned by spending a Colab session. This
script builds the *artefacts* a real run leaves behind — pictures, sidecars, report, manifest,
taxonomy, a review journal — so the review pane, the worksheet and the nh-dw start page can be
exercised before a single token is generated, and so a bug in those tools is found here
instead of at 3 a.m. on a T4.

What it makes, inside `--out` (default `./demo-run`):

    rules.json                     a small media taxonomy, with per-bucket filter tags
    in/                            the "library": synthetic PNGs, one in a subfolder
    out/<Bucket>/file.png          the sorted tree a copy-only run would produce
    out/<Bucket>/file.png.json     the sidecar (bucket, tags, bucket_tags, decision, probe)
    out/_ambiguous/<Bucket>/…      the pictures a real run would have parked for review
    out/sort-report.jsonl          one row per picture (what the worksheet reads)
    out/sort-manifest.jsonl        the copied-file ledger
    out/taxonomy.json              the per-bucket chips a browser page filters on
    review-answers.jsonl           answers as if a human had worked the pane
    state/review-journal.jsonl     the pane's staged/commit trail (the Mihon-style fallback)
    DEMO.md                        the worksheet output for this run + the commands to poke it

Nothing here calls KoboldCpp, writes outside `--out`, or touches a real library.
"""
import argparse
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

import sorter  # noqa: E402  (path juggling above is the point)

MARKER = ".demo-run"
MODEL_NAME = "demo (no model)"
STAMP = "2026-01-01T00:00:00+00:00"

# name, bucket, tags the model would have returned, subject/content/dimension, needs review
PICTURES = [
    ("anime_girl_portrait.png", "Characters", ["portrait", "smile"], "character",
     "illustration", "2d", False),
    ("office_worker.png", "Characters", ["suit", "office"], "character", "photo", "real_life",
     False),
    ("desk_lamp.png", "Objects", ["lamp", "wood"], "object", "product_shot", "3d", False),
    ("coffee_cup.png", "Objects", ["cup", "latte art"], "object", "product_shot", "3d", False),
    ("mountain_range.png", "Scenery", ["mountain", "sunrise"], "scenery", "photo", "real_life",
     False),
    ("rainy_street.png", "Scenery", ["rain", "street"], "scenery", "photo", "real_life", True),
    ("btc_4h_chart.png", "Charts & Data", ["candlestick", "grid"], "chart_ui", "stock_chart",
     "2d", False),
    ("portfolio_dashboard.png", "Charts & Data", ["pie chart", "dashboard"], "chart_ui",
     "data_chart", "2d", True),
    ("chat_screenshot.png", "Screenshots & Text", ["chat", "dark mode"], "text_document",
     "ui_screenshot", "2d", False),
    ("manga_page_01.png", "Manga & Comics", ["speech bubble", "panel"], "other", "manga_page",
     "2d", False),
    ("manga_page_02.png", "Manga & Comics", ["speech bubble", "screentone"], "other",
     "manga_page", "2d", False),
    ("forest_hut.png", "Photographs", ["hut", "forest"], "scenery", "photo", "real_life",
     False),
]

# The pretend human worked the pane and kept both parked guesses, then audited ten other
# pictures by hand and found exactly one wrong: that is a run that *passes* the Phase 0 bars
# while still showing a miss in the worksheet, which is the shape of a real good run.
PARKED = {"rainy_street.png", "portfolio_dashboard.png"}
AUDIT_MISS = {"chat_screenshot.png": "Manga & Comics"}
RUNNER_UP = {"rainy_street.png": "Photographs", "portfolio_dashboard.png": "Screenshots & Text"}


# --------------------------------------------------------------------------- #
# synthetic pictures (no Pillow: the sorter reads dimensions itself)
# --------------------------------------------------------------------------- #


def png_bytes(width, height, seed=0):
    """A tiny valid 8-bit RGB PNG, deterministic for a given (size, seed)."""
    value = (seed * 37) % 256
    rows = []
    for y in range(height):
        row = bytearray([0])                      # filter byte
        for x in range(width):
            row.extend((value, (x * 7 + seed * 11) % 256, (y * 5 + seed * 3) % 256))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(kind, payload):
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def pick_size(index):
    return 48 + (index % 4) * 16, 32 + (index % 3) * 12


# --------------------------------------------------------------------------- #
# artefacts
# --------------------------------------------------------------------------- #


def rules_document(ruleset):
    return ruleset.spec


def sidecar_for(path, digest, bucket, tags, bucket_tags, meta, needs_review, confidence):
    decision = {
        "bucket": bucket, "source": "model" if confidence < 1.0 else "rule",
        "confidence": confidence, "why": f"demo: {meta['content'].replace('_', ' ')}",
        "alternatives": [], "needs_review": needs_review, "meta": meta,
        "question": (sorter.review_question({"bucket": bucket, "meta": meta,
                                             "candidates": []})
                     if needs_review else ""),
    }
    return {
        "source": str(path), "sha256": digest, "bucket": bucket,
        "tags": tags, "bucket_tags": bucket_tags, "decision": decision,
        "probe": {"width": 0, "height": 0, "mode": "demo", "bytes": 0},
        "sorted_at": STAMP, "model": MODEL_NAME, "mode": "auto", "demo": True,
    }


def build(out_dir, count=None, quiet=False):
    """Write every artefact of a finished run into `out_dir`; return a summary dict."""
    out_dir = Path(out_dir).expanduser()
    marker = out_dir / MARKER
    if out_dir.exists() and any(out_dir.iterdir()) and not marker.is_file():
        raise SystemExit(f"{out_dir} has files and is not a demo folder (no {MARKER}); "
                         "pick an empty --out or delete it yourself")
    scope = PICTURES[:count] if count else PICTURES

    ruleset = sorter.RuleSet(sorter.default_rules("media"))
    in_dir = out_dir / "in"
    tree = out_dir / "out"
    state_dir = out_dir / "state"
    for folder in (in_dir, tree, state_dir):
        folder.mkdir(parents=True, exist_ok=True)
    marker.write_text("generated by tools/demo_run.py — safe to delete\n", encoding="utf-8")
    (out_dir / "rules.json").write_text(json.dumps(rules_document(ruleset), indent=1,
                                                  ensure_ascii=False), encoding="utf-8")
    (tree / sorter.TAXONOMY_NAME).write_text(json.dumps(ruleset.taxonomy(), indent=1,
                                                        ensure_ascii=False), encoding="utf-8")

    report_rows, manifest_rows, answers, journal_changes = [], [], [], []
    for index, (name, bucket, tags, subject, content, dimension, review) in enumerate(scope):
        width, height = pick_size(index)
        blob = png_bytes(width, height, seed=index + 1)
        digest = hashlib.sha256(blob).hexdigest()
        source = in_dir / ("nested" if index == 4 else "") / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(blob)

        meta = {"subject": subject, "dimension": dimension, "content": content,
                "nsfw": "safe", "tags": list(tags), "caption": f"demo {name}",
                "confidence": 0.72}
        bucket_tags = ruleset.tags_for(bucket)
        chips = list(dict.fromkeys(bucket_tags + [tag.lower() for tag in tags]))
        folder = tree / sorter.slugify(bucket)
        if review:
            folder = folder / sorter.REVIEW_DIR
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / name
        dest.write_bytes(blob)
        payload = sidecar_for(source, digest, bucket, chips, bucket_tags, meta, review,
                              0.72)
        (dest.with_name(dest.name + ".json")).write_text(
            json.dumps(payload, indent=1, ensure_ascii=False), encoding="utf-8")

        report_rows.append({
            "sha256": digest, "src": str(source), "dest": str(dest), "bucket": bucket,
            "tags": chips,
            # one row re-read by the escalation pass, so that bar has a number too
            "source": "model+2nd" if index == 5 else ("model" if index % 5 else "rule"),
            "confidence": 0.72, "why": payload["decision"]["why"],
            "needs_review": review, "question": payload["decision"]["question"],
            "candidates": [RUNNER_UP[name]] if name in RUNNER_UP else [],
            "meta": meta,
            "probe": {"width": width, "height": height, "mode": "RGB",
                      "bytes": len(blob)},
        })
        manifest_rows.append({"sha256": digest, "src": str(source), "dest": str(dest),
                              "bucket": bucket, "ts": f"2026-01-01T00:00:{index:02d}+00:00"})

        if review:
            answers.append({"path": str(source), "bucket": bucket, "answer": True})
            journal_changes.append({"id": str(source), "name": name,
                                    "from": bucket, "to": ""})

    def write_lines(path, rows):
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                        encoding="utf-8")

    audit = [{"src": row["src"], "bucket": row["bucket"],
              "confidence": row["confidence"], "why": row["why"], "verdict": ""}
             for row in report_rows
             if not row["needs_review"]][:10]
    for entry in audit:
        name = Path(entry["src"]).name
        entry["verdict"] = AUDIT_MISS.get(name, "ok")

    write_lines(tree / sorter.REPORT_NAME, report_rows)
    write_lines(tree / sorter.MANIFEST_NAME, manifest_rows)
    write_lines(tree / sorter.REVIEW_MANIFEST, answers)
    write_lines(tree / "phase0-audit.jsonl", audit)
    write_lines(state_dir / sorter.REVIEW_JOURNAL, [
        {"event": "stage", "at": STAMP, "job": "demo-1",
         "staged": [row["name"] for row in journal_changes]},
        {"event": "commit", "at": STAMP, "job": "demo-1", "dry": False,
         "changes": journal_changes},
    ])
    summary = {"out": out_dir, "tree": tree, "state": state_dir,
               "pictures": len(scope), "review": sum(1 for row in report_rows
                                                     if row["needs_review"]),
               "answers": len(answers), "audited": len(audit)}
    (out_dir / "DEMO.md").write_text(render(summary, scope), encoding="utf-8")
    if not quiet:
        print(f"demo run written to {out_dir}/ — {summary['pictures']} pictures, "
              f"{summary['review']} parked for review, no model involved")
    return summary


def render(summary, scope):
    lines = ["# Demo run (no model)", "",
             f"{summary['pictures']} synthetic pictures were sorted into "
             f"{len({bucket for _n, bucket, *_ in scope})} buckets; "
             f"{summary['review']} of them were parked in "
             f"`out/_ambiguous/` the way a real run parks them, and "
             f"{summary['answers']} yes/no answers are waiting in `review-answers.jsonl`.",
             "",
             "Everything here was written by `tools/demo_run.py`; no endpoint was contacted "
             "and nothing outside this folder was touched.", "",
             "## Poke it", "",
             "```sh",
             "# 1. the worksheet, from these artefacts alone",
             f"python3 tools/phase0_report.py --out {summary['tree']}",
             "",
             "# 2. the same numbers as JSON, and as a gate",
             f"python3 tools/phase0_report.py --out {summary['tree']} --json",
             f"python3 tools/phase0_report.py --out {summary['tree']} --strict",
             "",
             "# 3. the review pane (needs no model; /start is the navigation page)",
             f"python3 tools/demo_run.py --out {summary['out']} --serve --port 5013",
             "# → http://127.0.0.1:5013/start   (doctor, pane, docs)",
             "# → http://127.0.0.1:5013/review  (the pane itself)",
             "",
             "# 4. the doctor, against a real endpoint (red rows here are the point)",
             "python3 sorter.py doctor --url http://127.0.0.1:5001 \\",
             f"  --input {summary['out'] / 'in'} --out {summary['tree']}",
             "```", "",
             "## What a good demo run looks like", "",
             "- `doctor` is **green** on endpoint/model/vision/rules once a Colab VM is up; "
             "against no VM it is red on the endpoint row and that is correct.",
             "- `phase0_report.py --out` prints the same bars a real run is judged by.",
             "- the pane shows one yes/no question per parked picture, in the same "
             "Persian RTL layout as the real thing.",
             "", "See `README.md` → *Navigating from nh-dw* for the whole map.", ""]
    return "\n".join(lines)


def serve_demo(summary, host, port, token):
    """Run the slot in-process against the demo artefacts (no model needed)."""
    namespace = argparse.Namespace(
        host=host, port=port, token=token, allow_anonymous=False,
        rules=str(summary["out"] / "rules.json"),
        media_rules=str(summary["out"] / "rules.json"),
        media_root=[str(summary["tree"])], session_dir=str(summary["state"]),
        url="", api_key="", second_url="", second_api_key="",
        max_upload_mb=256, reject_bucket=None, cors_origin=None, no_prompt=True)
    print(f"serving the demo on http://{host}:{port}/start "
          f"(review pane: /review) — Ctrl-C to stop")
    return sorter.cmd_serve(namespace)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Build a complete sorting-run demo with no model, then point at the "
                    "review pane and the Phase 0 worksheet.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    parser.add_argument("--out", default="demo-run", metavar="DIR",
                        help="where to write the demo (default: ./demo-run)")
    parser.add_argument("--count", type=int, default=None, metavar="N",
                        help=f"only the first N pictures (max {len(PICTURES)})")
    parser.add_argument("--serve", action="store_true",
                        help="start the nh-dw slot on the demo artefacts after building it")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5013)
    parser.add_argument("--token", default="", help="token for --serve (loopback default: none)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if args.count is not None and args.count < 1:
        parser.error("--count must be at least 1")

    summary = build(args.out, args.count, args.quiet)
    if not args.quiet:
        print(f"  worksheet : python3 tools/phase0_report.py --out {summary['tree']}")
        print(f"  review    : python3 tools/phase0_report.py --out {summary['tree']} --strict")
        print(f"  notes     : {summary['out'] / 'DEMO.md'}")
    if args.serve:
        return serve_demo(summary, args.host, args.port, args.token)
    print("  pane      : rerun with --serve, then open http://%s:%d/start"
          % (args.host, args.port))
    return 0


if __name__ == "__main__":
    sys.exit(main())
