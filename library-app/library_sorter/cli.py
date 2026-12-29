"""sorter.py — rule-first sorter for Mihon backups and plain picture folders.

Two modes, one engine:

  mihon   Read a Mihon/Tachiyomi backup (`.tachibk` = gzipped protobuf, a raw
          `.proto`, or a zip holding one), decide a *category* for every library
          entry from the entry's own genres/description/title, fall back to the
          vision model (thumbnail) when that metadata is inconclusive, then write
          a NEW backup with the categories added and memberships merged.
          Optionally also writes `ComicInfo.xml` into Local Source folders, so
          the same buckets stay readable inside Mihon.
  media   Walk a folder of arbitrary pictures (2D art, 3D renders, photographs,
          manga pages, stock charts, UI screenshots) and copy each one into
          `out/<bucket>/` using the same rules, with a JSON sidecar and a
          resumable manifest.
  doctor  Check everything a real run needs *before* it reads a single item:
          the endpoint and where its URL came from, vision/model/context from
          the endpoint itself, the escalation endpoint, Pillow, the rules file,
          the input's item count, free space at the destination and the session
          folder. One line per check, a fix in every red one, exit 1 on a hard
          failure; `--json` for a notebook or the slot's /api/doctor.

Design rules:
  * rules first (offline, zero tokens) -> model second -> default bucket last.
    One unclassifiable item can never stop a run.
  * the input backup / input folder is never modified; output is staged then
    atomically promoted.
  * stdlib only (Pillow optional, used for exact dimensions + cheap pre-checks).
  * every model decision is cached, so a re-run costs nothing.

Examples:
  python3 sorter.py init-rules --kind mihon --out rules.json
  python3 sorter.py mihon --backup mihon.tachibk --out sorted.tachibk --rules rules.json --confirm
  python3 sorter.py media --input ~/Pictures/unsorted --out ~/Pictures/sorted --auto
  python3 sorter.py suggest --backup mihon.tachibk --out rules.json
  python3 sorter.py doctor --url http://127.0.0.1:5001 --input ~/Pictures/unsorted --out ~/Pictures/sorted

The model half is the same abliterated vision preset librarian.py uses (see
MODEL.md): refusals on ecchi/explicit covers would break a bulk run, so
`sorter.py` warns when the loaded model does not look abliterated.
"""

# `_parser()` in slot.py imports `build_parser` from here inside the function: `cli` imports
# the `cmd_*` functions above, so a module-level import the other way would be a cycle.



import argparse
import json

from collections import Counter
from pathlib import Path

from .doctor import (
    cmd_doctor,
)

from .common import (
    MANIFEST_NAME,
    MODEL_MODES,
    REJECT_DIR,
    REPORT_NAME,
    REVIEW_CATEGORY,
    die,
    info,
    norm_text,
)

from .media import (
    cmd_media,
    review_media,
)

from .mihon import (
    cmd_mihon,
    review_mihon,
)

from .protobuf import (
    load_backup,
)

from .review import (
    load_answers,
)

from .rules import (
    default_rules,
)

from .slot import (
    cmd_serve,
)


SORTER_VERSION = "1"



def cmd_review(args):
    """`--out` alone = a media run; `--backup` (+ optional `--out` file) = Mihon."""
    answers = load_answers(args.answers)
    if args.backup:
        review_mihon(args.backup, answers, args)
    elif args.out:
        review_media(args.out, answers, args)
    else:
        die("pass --out (a media run folder) or --backup (a sorted Mihon backup)")



def cmd_suggest(args):
    """Propose a starter taxonomy from data you already have (offline, no model)."""
    counter = Counter()
    kind = "media"
    if args.backup:
        backup, _container = load_backup(args.backup)
        kind = "mihon"
        for manga in backup.mangas:
            genres = manga.genres
            if not genres:
                counter["(no genre)"] += 1
            for genre in genres:
                counter[genre.strip().lower()] += 1
    elif args.report:
        for line in Path(args.report).expanduser().read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            meta = row.get("meta") or {}
            for tag in meta.get("tags") or []:
                counter[str(tag).lower()] += 1
            for key in ("subject", "content", "dimension", "nsfw"):
                if meta.get(key):
                    counter[f"{key}:{meta[key]}"] += 1
    else:
        die("suggest needs --backup FILE (Mihon) or --report FILE (media run)")
    if not counter:
        die("nothing to suggest from — does the backup carry genres / the report tags?")

    top = counter.most_common(max(1, args.top))
    info(f"top {len(top)} terms in your library:\n")
    for name, count in top:
        info(f"  {count:>6}  {name}")

    proposed = []
    for name, count in top:
        if count < args.min_items or name.startswith("("):
            continue
        if kind == "mihon":
            entry = {"name": name.title(), "priority": count,
                     "any": {"genre": [name]},
                     "description": f"suggested from {count} item(s)"}
        elif ":" in name:
            namespace, value = name.split(":", 1)
            entry = {"name": f"{namespace.title()} {value.replace('_', ' ').title()}",
                     "priority": count, "any": {namespace: [value.replace("_", " ")]},
                     "description": f"suggested from {count} image(s)"}
        else:
            entry = {"name": name.title(), "priority": count,
                     "any": {"tag": [name]},
                     "description": f"suggested from {count} image(s)"}
        proposed.append(entry)
        if len(proposed) >= args.max_buckets:
            break

    spec = default_rules(kind)
    seen = {norm_text(b["name"]) for b in spec["buckets"]}
    merged = []
    for entry in proposed:
        if norm_text(entry["name"]) in seen:
            continue
        seen.add(norm_text(entry["name"]))
        merged.append(entry)
    spec["buckets"] = merged + spec["buckets"]
    payload = json.dumps(spec, indent=2, ensure_ascii=False)
    if args.out:
        target = Path(args.out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload + "\n", encoding="utf-8")
        info(f"\nrules written: {target} — trim the bucket names/terms, then run the sorter")
    else:
        info("\nsuggested rules (copy into a rules.json):\n")
        print(payload)



def cmd_init_rules(args):
    spec = default_rules(args.kind)
    payload = json.dumps(spec, indent=2, ensure_ascii=False)
    target = Path(args.out).expanduser()
    if target.exists() and not args.force:
        die(f"{target} already exists (use --force to overwrite)")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(payload + "\n", encoding="utf-8")
    info(f"wrote {target} ({args.kind} starter rules, {len(spec['buckets'])} buckets)")



def _second(parser):
    """``--second-url``: the escalation pass may run somewhere else than the bulk pass.

    Kept out of `_common` because `review`/`suggest`/`init-rules` never call a model.
    """
    parser.add_argument("--second-url", metavar="URL",
                        help="endpoint for the escalation pass only (second opinion / "
                             "re-ask). The bulk pass always uses --url. Point this at a "
                             "bigger model, a different quant, or a patched sidecar")
    parser.add_argument("--second-api-key", metavar="KEY",
                        help="bearer for --second-url. --api-key is never sent to another "
                             "origin, so a protected escalation endpoint needs its own")


def _common(parser):
    parser.add_argument("--url", help="KoboldCpp endpoint base URL (or $KCPP_URL / "
                                       "koboldcpp_endpoint.json)")
    parser.add_argument("--api-key", dest="api_key", help="Bearer token (Colab ApiPassword)")
    parser.add_argument("--rules", help="rules JSON (default: built-in starter taxonomy)")
    parser.add_argument("--mode", choices=MODEL_MODES, default=None,
                        help="offline = rules only; metadata = text-only model; "
                             "auto = metadata then cover/image (default); "
                             "thumbnail = images directly after rules")
    parser.add_argument("--batch", type=int, default=4, help="items per model request (4)")
    parser.add_argument("--limit", type=int, default=0, help="only handle the first N items")
    parser.add_argument("--think", action="store_true", help="enable model thinking (slower)")
    parser.add_argument("--resize", action="store_true",
                        help="downscale images to <=448px JPEG before upload (needs Pillow)")
    parser.add_argument("--max-side", type=int, default=1024,
                        help="downscale an upload whose longest side exceeds N px "
                             "(default 1024, 0 = never; needs Pillow)")
    parser.add_argument("--escalate", dest="escalate", action="store_true", default=True,
                        help="re-ask ambiguous items as a ranked shortlist (default on)")
    parser.add_argument("--no-escalate", dest="escalate", action="store_false",
                        help="skip the second-opinion pass (fewer model calls)")
    parser.add_argument("--retries", type=int, default=1, help="retries per failed call")
    parser.add_argument("--max-errors", type=int, default=15,
                        help="consecutive model failures before falling back to offline")
    parser.add_argument("--require-abliterated", action="store_true",
                        help="refuse to run when the endpoint model is not abliterated")
    parser.add_argument("--cache",
                        help="decision cache path (default: mihon = <out>.cache.jsonl, "
                             "media = <out>/sort-cache.jsonl)")
    parser.add_argument("--dry-run", action="store_true", help="classify but write nothing")
    parser.add_argument("--force", action="store_true", help="ignore caches, re-decide")
    parser.add_argument("--auto", action="store_true",
                        help="never ask: auto-accept new buckets above the threshold")
    parser.add_argument("--confirm", action="store_true",
                        help="ask once about suggested new buckets")
    parser.add_argument("--accept-suggestions", action="store_true",
                        help="unattended runs only: accept suggestions above threshold")
    parser.add_argument("--accept-min", type=int, default=None,
                        help="items required to auto-accept a suggested bucket")



def build_parser():
    """The full CLI, also reused by the HTTP slot so defaults never drift."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    mihon = sub.add_parser("mihon", help="sort a Mihon/Tachiyomi .tachibk backup into categories")
    _common(mihon)
    _second(mihon)
    mihon.add_argument("--backup", required=True, help="input .tachibk / .proto / .proto.gz")
    mihon.add_argument("--out", help="output backup (default: <backup>.sorted.tachibk)")
    mihon.add_argument("--report", help="JSONL audit trail (default: <out>.report.jsonl)")
    mihon.add_argument("--thumb-cache", help="where downloaded covers are cached")
    mihon.add_argument("--no-download", action="store_true",
                       help="never fetch covers; metadata-only guessing")
    mihon.add_argument("--local-root", help="Mihon Local Source folder — also write ComicInfo.xml")
    mihon.add_argument("--no-comicinfo", action="store_true",
                       help="do not touch ComicInfo.xml even with --local-root")
    mihon.add_argument("--review-category", default=REVIEW_CATEGORY,
                       help=f"category that collects guessed buckets (default: {REVIEW_CATEGORY!r};"
                            " empty string disables it)")
    mihon.add_argument("--all-entries", action="store_true",
                       help="also sort backed-up entries that are not in the library")
    mihon.set_defaults(func=cmd_mihon)

    media = sub.add_parser("media", help="sort a folder of pictures into out/<bucket>/")
    _common(media)
    _second(media)
    media.add_argument("--input", required=True, help="folder (or single image) to sort")
    media.add_argument("--out", required=True, help="output root")
    media.add_argument("--layout", choices=("flat", "tree"), default="flat",
                       help="flat = out/<bucket>/; tree = out/<bucket>/<dimension>/")
    media.add_argument("--move", action="store_true", help="move instead of copy")
    media.add_argument("--link", action="store_true", help="hardlink (copy across filesystems)")
    media.add_argument("--no-recursive", action="store_true", help="only the top level")
    media.add_argument("--ext", help="comma separated extensions, e.g. jpg,png,webp")
    media.add_argument("--sidecar", action="store_true", default=True,
                       help="write <file>.json next to each sorted copy (default on)")
    media.add_argument("--no-sidecar", dest="sidecar", action="store_false")
    media.add_argument("--manifest", help=f"manifest path (default: <out>/{MANIFEST_NAME})")
    media.add_argument("--report", help=f"report path (default: <out>/{REPORT_NAME})")
    media.set_defaults(func=cmd_media)

    doctor = sub.add_parser(
        "doctor",
        help="preflight a real run: endpoint, model, vision, context, rules, folders",
        description="Check everything a run needs before it reads a single picture: the "
                    "endpoint and its capabilities, the model's abliterated guard, the real "
                    "context window, the escalation endpoint, Pillow, the rules file, the "
                    "input's item count, free space at the destination, and the session "
                    "folder. Prints one line per check and exits 1 on a hard failure; "
                    "`--json` gives the same data to a notebook or a UI.")
    doctor.add_argument("--url", help="KoboldCpp endpoint base URL (or $KCPP_URL / "
                                      "koboldcpp_endpoint.json)")
    doctor.add_argument("--api-key", dest="api_key", help="Bearer token (Colab ApiPassword)")
    doctor.add_argument("--rules", help="rules JSON the run will use (default: built-in)")
    doctor.add_argument("--kind", choices=("media", "mihon"),
                        help="which taxonomy to check (default: mihon with --backup, else media)")
    doctor.add_argument("--input", help="picture folder the run would sort")
    doctor.add_argument("--out", help="destination the run would write")
    doctor.add_argument("--backup", help="Mihon backup the run would sort")
    doctor.add_argument("--session-dir", metavar="DIR",
                        help="resumable review state folder (Mihon staging survives a restart)")
    doctor.add_argument("--json", action="store_true", help="machine-readable report")
    _second(doctor)
    doctor.set_defaults(func=cmd_doctor, mode=None, no_recursive=False)

    serve = sub.add_parser(
        "serve", help="run the nh-dw HTTP slot (sort/review/classify) on port 5013")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=5013)
    serve.add_argument("--token", default="", help="require this token on every /api/ call")
    serve.add_argument("--allow-anonymous", action="store_true",
                       help="permit binding a non-loopback --host with no --token "
                            "(off by default: the slot can move files)")
    serve.add_argument("--rules", help="Mihon rules JSON the slot sorts with (reloaded on change)")
    serve.add_argument("--media-rules",
                       help="rules JSON for /api/classify (default: built-in media taxonomy)")
    serve.add_argument("--media-root", action="append", default=None, metavar="DIR",
                       help="allow the media review routes (two-pane batching over a sorted "
                            "folder) only inside this directory; repeatable. Off by default.")
    serve.add_argument("--session-dir", metavar="DIR",
                       help="where the slot keeps resumable Mihon review state "
                            "(review-journal.jsonl + stage-<job>.json); without it only "
                            "the browser copy survives a restart")
    serve.add_argument("--url", help="KoboldCpp endpoint for classify/sort (default: probe)")
    serve.add_argument("--api-key", help="Bearer token for the endpoint")
    _second(serve)
    serve.add_argument("--max-upload-mb", type=int, default=256)
    serve.add_argument("--reject-bucket", default=None,
                       help="where a 'no' answer sends a Mihon entry (default: Unsorted)")
    serve.add_argument("--cors-origin", action="append", default=None,
                       help="exact allowed browser origin (repeatable; default: *)")
    serve.set_defaults(func=cmd_serve, no_prompt=True)

    review = sub.add_parser("review",
                            help="ask one yes/no question per ambiguous item (media or Mihon)")
    review.add_argument("--out", help="media run output folder (walks every _ambiguous/ group)")
    review.add_argument("--backup", help="sorted Mihon backup to review")
    review.add_argument("--answers", help="JSONL answers: {path|title, answer: true/false}")
    review.add_argument("--yes", action="store_true", help="accept every guess (no prompting)")
    review.add_argument("--no", action="store_true", help="reject every guess (no prompting)")
    review.add_argument("--on-reject", choices=("next", "ask", "reject"), default="next",
                        help="on 'no': next = fall through to the runner-up bucket (default); "
                             "ask = show the candidates and let you pick; reject = park it")
    review.add_argument("--reject-bucket",
                        help=f"last-resort bucket/dir when no runner-up exists (default: {REJECT_DIR}/)")
    review.add_argument("--rules",
                        help="rules JSON used to resolve a 'no' to the next bucket "
                             "(default: the built-in taxonomy for the kind being reviewed)")
    review.add_argument("--review-category", default=REVIEW_CATEGORY,
                        help=f"Mihon review category (default: {REVIEW_CATEGORY!r})")
    review.add_argument("--limit", type=int, help="answer at most N questions this pass")
    review.add_argument("--manifest", help=f"media manifest to update (default: <out>/{MANIFEST_NAME})")
    review.add_argument("--dry-run", action="store_true", help="print the questions, move nothing")
    review.set_defaults(func=cmd_review, url=None, api_key=None, default_bucket=None)

    suggest = sub.add_parser("suggest", help="propose buckets from an existing library or report")
    suggest.add_argument("--backup", help="Mihon backup to mine for genres")
    suggest.add_argument("--report", help="sort-report.jsonl from a media run")
    suggest.add_argument("--out", help="write a rules JSON here (default: print)")
    suggest.add_argument("--top", type=int, default=24)
    suggest.add_argument("--min-items", type=int, default=2)
    suggest.add_argument("--max-buckets", type=int, default=12)
    suggest.set_defaults(func=cmd_suggest, url=None, api_key=None)

    init = sub.add_parser("init-rules", help="write the built-in starter rules to a file")
    init.add_argument("--kind", choices=("media", "mihon"), default="media")
    init.add_argument("--out", required=True)
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init_rules, url=None, api_key=None)

    return parser



def main(argv=None):
    args = build_parser().parse_args(argv)
    # None -> use the ruleset's own new_bucket_min_items threshold
    if getattr(args, "accept_min", None) is None:
        args.accept_min = None
    args.func(args)
