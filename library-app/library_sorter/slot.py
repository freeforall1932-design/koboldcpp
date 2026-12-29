"""The HTTP slot nh-dw talks to: routes, token, containment, the review page.

`serve` has no model of its own for the review routes; it wraps the flows above behind a
token, a `--media-root` allow-list and an error log, and serves `web/review.html` from disk.

Three navigation surfaces live here on purpose, so nh-dw never has to shell out to find out
what is going on: `GET /start` is the page that links every Phase 0 tool, `GET /docs/<name>`
serves the allow-listed markdown beside this package as plain text, and `GET /api/doctor` is
`sorter.py doctor` as JSON (the same checks, so the page and the CLI cannot disagree).
"""

import argparse
import contextlib
import hashlib
import io
import json
import librarian
import os
import re
import shutil
import time
import traceback

from collections import Counter
from collections import OrderedDict
from pathlib import Path

from .common import (
    MODEL_MODES,
    SCRIPT_DIR,
    ModelError,
    REVIEW_CATEGORY,
    REVIEW_DIR,
    SlotError,
    atomic_write_bytes,
    die,
    info,
    is_loopback,
    now_iso,
    parse_qs,
    urlparse_module,
    warn,
)

from .journal import (
    REVIEW_JOURNAL,
    journal_append,
    read_journal,
    read_session,
    staged_changes,
    write_session,
)

from .media import (
    classify_images,
    decide_media,
    media_apply_answers,
    media_recheck,
    media_review_queue,
    probe_image,
)

from .mihon import (
    cmd_mihon,
    mihon_review_queue,
    review_mihon,
)

from .model import (
    second_endpoint,
)

from .review import (
    Answers,
)

from .rules import (
    RuleSet,
    load_rules,
    make_decision,
    review_question,
)


SLOT_NAME = "library-sorter"



#: How many recent sorts keep their review queue available without a resend.
JOB_CACHE_LIMIT = 16



SLOT_VERSION = "1.0.0"



SLOT_TOKEN_HEADER = "X-Library-Sorter-Token"



def _parser():
    """The CLI parser, borrowed instead of duplicated.

    `_slot_sort_mihon` reuses the Mihon flags rather than second-guessing their
    defaults, and the import is done here because `cli` imports this module for the
    `serve` command — a module-level import would be a cycle.
    """
    from .cli import build_parser
    return build_parser()


def slot_health(base, ruleset, model=None, vision=None, media_ruleset=None,
                media_roots=(), second=""):
    return {
        "result": "LibrarySorter",
        "slot": SLOT_NAME,
        "version": SLOT_VERSION,
        "endpoint": base or "",
        "second_endpoint": second or "",
        "model": model or "",
        "vision": bool(vision),
        "rules": {
            "kind": "mihon",
            "buckets": [b.name for b in ruleset.buckets],
            "default_bucket": ruleset.default_bucket,
            "confidence_floor": ruleset.confidence_floor,
        },
        "media_rules": {
            "buckets": [b.name for b in (media_ruleset or ruleset).buckets],
            "default_bucket": (media_ruleset or ruleset).default_bucket,
        },
        "review_group": REVIEW_DIR,
        "review_category": REVIEW_CATEGORY,
        "capabilities": {
            "sort_mihon_backup": True,
            "classify_image": bool(base),
            "second_opinion": bool(second),
            "media_review": bool(media_roots),
            "review_answers": True,
            "rules_json": True,
            "media_folder_sort": False,   # a phone cannot hand us a local folder
            "upscale": False,             # that is manga-picture-upscale-slot (5012)
        },
        "note": "Sorting only: this slot never upscales, and the upscale slot never "
                "sorts. Both speak the same token/CORS contract.",
    }



# How much of a *refused* request body we read and throw away before answering. The
# client is still writing when the decision is made, so closing immediately shows it a
# connection reset instead of "too big" — a browser fetch reports that as a network
# error, not as the 413/400 it deserves. Bounded, because the cap exists to stop work.
DRAIN_CEILING = 64 * 1024 * 1024



def _drain_body(handler, length):
    """Read and discard up to ``DRAIN_CEILING`` bytes of a body we have refused."""
    if length <= 0:
        return
    with contextlib.suppress(OSError):
        handler.rfile.read(min(length, DRAIN_CEILING))



def _slot_multipart(handler, tmp_dir, max_bytes):
    """Minimal streaming multipart reader: returns (fields, [(name, path)])."""
    content_type = handler.headers.get("Content-Type", "")
    match = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', content_type)
    if not match:
        raise SlotError("multipart/form-data with a boundary is required")
    boundary = b"--" + (match.group(1) or match.group(2)).strip().encode("ascii")
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError as exc:
        raise SlotError("invalid Content-Length") from exc
    if length <= 0:
        raise SlotError("empty body")
    if length > max_bytes:
        _drain_body(handler, length)
        raise SlotError(f"upload exceeds the {max_bytes} byte cap")
    body = handler.rfile.read(length)
    if len(body) != length:
        raise SlotError("truncated body")
    fields, files = {}, []
    parts = body.split(boundary)
    for part in parts[1:]:
        if part[:2] == b"--":
            break
        part = part[2:] if part[:2] == b"\r\n" else part
        header_blob, _, payload = part.partition(b"\r\n\r\n")
        if not _:
            continue
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        header = header_blob.decode("utf-8", errors="replace")
        name_match = re.search(r'name="([^"]+)"', header)
        if not name_match:
            continue
        name = name_match.group(1)
        file_match = re.search(r'filename="([^"]*)"', header)
        if file_match is None:
            if len(fields) >= 32:
                raise SlotError("too many form fields")
            fields[name] = payload.decode("utf-8", errors="replace")
            continue
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_",
                      Path(file_match.group(1) or "upload").name)[:120]
        if not safe or safe in (".", ".."):
            raise SlotError("invalid uploaded filename")
        target = Path(tmp_dir) / safe
        target.write_bytes(payload)
        files.append((name, target))
    if not files:
        raise SlotError("a file part is required")
    return fields, files



def _slot_ruleset(fields, fallback_path):
    raw = (fields.get("rules") or "").strip()
    if not raw:
        return load_rules(fallback_path, "mihon") if fallback_path else load_rules(None, "mihon")
    try:
        spec = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SlotError(f"rules field is not valid JSON: {exc}") from exc
    if not isinstance(spec, dict):
        raise SlotError("rules field must be a JSON object")
    spec.setdefault("kind", "mihon")
    return RuleSet(spec)



def _slot_sort_mihon(fields, files, base, rules_path, work_dir, second=None):
    backup_file = next((path for _name, path in files), None)
    if backup_file is None:
        raise SlotError("a backup file part is required")
    ruleset = _slot_ruleset(fields, rules_path)
    dry_run = str(fields.get("dry_run") or "").lower() in ("1", "true", "yes")
    mode = str(fields.get("mode") or ("auto" if base else "offline")).lower()
    if mode not in MODEL_MODES:
        raise SlotError(f"mode must be one of {', '.join(MODEL_MODES)}")
    out_path = Path(work_dir) / "sorted.tachibk"
    rules_file = Path(work_dir) / "rules.json"
    atomic_write_bytes(rules_file, json.dumps(ruleset.spec, indent=1).encode("utf-8"))
    argv = ["mihon", "--backup", str(backup_file), "--out", str(out_path),
            "--rules", str(rules_file), "--mode", mode, "--batch", "4"]
    if base:
        argv += ["--url", base]
    if second and second[0]:
        argv += ["--second-url", second[0]]
        if second[1]:
            argv += ["--second-api-key", second[1]]
    if str(fields.get("all_entries") or "").lower() in ("1", "true", "yes"):
        argv.append("--all-entries")
    # A slot must never sit waiting on stdin: suggestions are reported, not asked.
    argv.append("--auto")
    if dry_run:
        argv.append("--dry-run")
    args = _parser().parse_args(argv)
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            cmd_mihon(args)
    except SystemExit as exc:
        raise SlotError(stderr.getvalue().strip() or f"sort failed ({exc.code})") from exc
    report_path = out_path.with_name(out_path.name + ".report.jsonl")
    rows = []
    if report_path.is_file():
        for line in report_path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    review_path = out_path.with_name(out_path.name + ".review.jsonl")
    questions = []
    if review_path.is_file():
        for line in review_path.read_text(encoding="utf-8").splitlines():
            try:
                questions.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    summary = {
        "entries": len(rows),
        "buckets": dict(Counter(row.get("bucket") for row in rows)),
        "review": len(questions),
        "questions": [{"key": row.get("key"), "title": row.get("title"),
                       "genres": row.get("genres") or [],
                       "bucket": row.get("bucket"), "question": row.get("question"),
                       "confidence": row.get("confidence"),
                       "candidates": row.get("candidates") or []}
                      for row in questions],
        "rules": ruleset.valid_names(),
        "dry_run": dry_run,
    }
    if dry_run:
        return None, summary
    if not out_path.is_file():
        raise SlotError("the sorter produced no backup")
    return out_path, summary



def _slot_classify(fields, files, base, ruleset, work_dir):
    if not base:
        raise SlotError("this slot has no model endpoint configured; start it with --url")
    image_file = next((path for _name, path in files), None)
    if image_file is None:
        raise SlotError("an image file part is required")
    probe = probe_image(image_file)
    if not probe.get("w") or not probe.get("h"):
        raise SlotError("uploaded file is not a readable still image")
    args = _parser().parse_args(
        ["media", "--input", str(work_dir), "--out", str(Path(work_dir) / "out"),
         "--batch", "1", "--no-escalate"])
    args.url = base
    if str(fields.get("escalate") or "").lower() in ("1", "true", "yes"):
        args.escalate = True
    metas = classify_images(base, [image_file], ruleset, args)
    meta = metas.get(image_file) or {}
    decision = decide_media(ruleset, meta, probe, image_file) if meta else \
        make_decision(ruleset.default_bucket, "model-unsure", 0.0,
                      "no usable answer", review=True)
    return {
        "bucket": decision["bucket"],
        "source": decision["source"],
        "confidence": decision["confidence"],
        "why": decision["why"],
        "needs_review": bool(decision["needs_review"]),
        "question": review_question(decision) if decision["needs_review"] else "",
        "labels": {key: meta.get(key) for key in
                   ("subject", "dimension", "content", "nsfw", "tags",
                    "evidence", "caption", "alternatives")},
        "probe": probe,
        "review_group": REVIEW_DIR,
    }



def _slot_review(fields, files, work_dir, reject_bucket, journal_dir=None):
    backup_file = next((path for _name, path in files), None)
    if backup_file is None:
        raise SlotError("a backup file part is required")
    raw = (fields.get("answers") or "").strip()
    answers = Answers()
    if raw:
        try:
            rows = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SlotError(f"answers field is not valid JSON: {exc}") from exc
        if not isinstance(rows, list):
            raise SlotError("answers must be a JSON array")
        answers = Answers.from_rows(rows)
    out_path = Path(work_dir) / "reviewed.tachibk"
    args = _parser().parse_args(["review", "--backup", str(backup_file),
                                      "--out", str(out_path)])
    args.no_prompt = True
    args.reject_bucket = (fields.get("reject_bucket") or reject_bucket or "").strip() or None
    if fields.get("review_category"):
        args.review_category = fields["review_category"]
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            review_mihon(backup_file, answers, args)
    except SystemExit as exc:
        raise SlotError(stderr.getvalue().strip() or f"review failed ({exc.code})") from exc
    summary = {"answers": len(answers.truth),
               "targets": sorted(set(answers.buckets.values()))}
    if journal_dir is not None and answers.truth:
        rows = [{"id": str(key), "from": None, "to": bucket}
                for key, bucket in (answers.buckets or {}).items()]
        journal_append(journal_dir, "commit", mode="mihon",
                       job=str(fields.get("job") or ""),
                       asked=len(answers.truth),
                       changes=rows or None)
    if not out_path.is_file():
        # Nothing was parked for review — hand the input back unchanged so a caller
        # can loop "sort, ask, review" without special-casing an empty queue.
        return backup_file, {**summary, "review": 0, "reviewed": 0}
    return out_path, summary



# `library-app/`, one level up from this package: the pages live in library-app/web/
REVIEW_PAGE = SCRIPT_DIR / "web" / "review.html"
START_PAGE = SCRIPT_DIR / "web" / "start.html"


# Only these documents are readable over HTTP: a name allow-list, never a path.
DOCS = ("README.md", "MODEL.md", "WORKLIST.md", "REVIEW.md", "CHANGELOG.md",
        "NHDW_HANDOFF.md", "NHDW_WIRING.md", "WORKLOG.md")

_PAGE_CACHE = {}


def _page_html(page, label):
    """Serve an HTML page from `web/` and re-read it when the file changes.

    A 24 KB page inside a module cannot be linted, syntax-checked or reviewed like
    code. Re-read when the file changes, so editing it never needs a slot restart.
    """
    page = Path(page)
    key = str(page)
    cached = _PAGE_CACHE.setdefault(key, {"mtime": None, "html": ""})
    try:
        mtime = page.stat().st_mtime
    except OSError as exc:
        raise SlotError(f"{label} page missing: {page} ({exc})") from exc
    if cached["mtime"] != mtime or not cached["html"]:
        try:
            cached["html"] = page.read_text(encoding="utf-8")
        except OSError as exc:
            raise SlotError(f"cannot read the {label} page {page}: {exc}") from exc
        cached["mtime"] = mtime
    return cached["html"]


def review_page_html(path=None):
    return _page_html(path if path is not None else REVIEW_PAGE, "review")


def start_page_html(path=None):
    """`GET /start`: the map nh-dw links to (doctor, pane, worksheet, demo, docs)."""
    return _page_html(path if path is not None else START_PAGE, "start")


def doc_text(name):
    """`GET /docs/<name>`: allow-listed markdown from `library-app/`, as plain text."""
    name = str(name or "").strip()
    if name not in DOCS:
        raise SlotError(f"unknown document {name!r}; try {', '.join(DOCS)}")
    page = SCRIPT_DIR / name
    try:
        return page.read_text(encoding="utf-8")
    except OSError as exc:
        raise SlotError(f"cannot read {page}: {exc}") from exc


# The doctor hits the endpoint several times; a page reloaded in a loop must not turn into
# a stream of probes against a Colab VM that is already paying for tokens.
DOCTOR_TTL = 30.0
_DOCTOR_CACHE = {"at": 0.0, "payload": None}


def doctor_args(base="", api_key="", rules=None, media_rules=None, session_dir=None,
                second_url="", second_api_key="", kind=None):
    """The namespace `doctor.doctor_report` expects, built from slot settings.

    Only what the slot genuinely knows: no `--input`/`--out` (the slot has no run folder of
    its own), so those rows come back `skip` — which is the honest answer, not a guess.
    """
    # Imported here: `doctor` reads rules and backups at call time, and this keeps the slot's
    # import graph free of a cycle if doctor ever grows a slot dependency.
    return argparse.Namespace(
        url=base or "", api_key=api_key or "", kind=kind or "",
        rules=rules or None, media_rules=media_rules or None,
        session_dir=session_dir or None, second_url=second_url or "",
        second_api_key=second_api_key or "", backup=None, input=None, out=None,
        json=True, no_recursive=True)


def doctor_payload(base="", api_key="", rules=None, media_rules=None, session_dir=None,
                   second_url="", second_api_key="", cache=True):
    """`GET /api/doctor`: the CLI's report, cached for a few seconds."""
    now = time.time()
    if cache and _DOCTOR_CACHE["payload"] is not None \
            and now - _DOCTOR_CACHE["at"] < DOCTOR_TTL:
        return _DOCTOR_CACHE["payload"]
    from .doctor import doctor_report
    namespace = doctor_args(base, api_key, rules, media_rules, session_dir, second_url,
                            second_api_key)
    payload = doctor_report(namespace)
    payload["checked_at"] = now_iso()
    payload["source"] = "slot"
    if cache:
        _DOCTOR_CACHE.update({"at": now, "payload": payload})
    return payload



def cmd_serve(args):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import hmac
    import tempfile

    # A slot can move files and rewrite backups: on a public interface it must be
    # authenticated. Refusing loudly beats discovering it from a log line later.
    if not is_loopback(args.host) and not args.token \
            and not getattr(args, "allow_anonymous", False):
        die(f"refusing to serve {args.host} without --token: this slot can move files "
            "and rewrite backups. Set --token '<secret>' (recommended), or pass "
            "--allow-anonymous if that exposure is really intended.")
    if not is_loopback(args.host) and not args.token:
        warn(f"serving {args.host} with no token — anyone who can reach this port can "
             "use the review routes")
    if not REVIEW_PAGE.is_file():
        warn(f"the review page is missing at {REVIEW_PAGE} — GET / will answer with an "
             "error (in Colab, re-run the sorter cell)")

    ruleset_holder = {"mihon": None, "media": None}

    def ruleset_now(kind="mihon"):
        path = args.rules if kind == "mihon" else args.media_rules
        current = ruleset_holder[kind]
        if current is None or (path and Path(path).is_file()
                               and Path(path).stat().st_mtime > current[0]):
            loaded = load_rules(path, kind) if path else load_rules(None, kind)
            ruleset_holder[kind] = (time.time(), loaded)
            current = ruleset_holder[kind]
        return current[1]

    base = None
    model = None
    vision = None
    second = second_endpoint(args)      # (url, key) or (None, None): escalation only
    jobs = OrderedDict()          # sorted-backup digest -> sort summary (bounded)

    media_roots = [Path(p).expanduser().resolve() for p in (args.media_root or [])]
    session_dir = Path(args.session_dir).expanduser() if args.session_dir else None
    if session_dir is not None:
        try:
            session_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            warn(f"cannot use --session-dir {session_dir}: {exc}")
            session_dir = None

    def _job_slug(job):
        text = str(job or "")
        if re.fullmatch(r"[A-Za-z0-9._-]{1,96}", text):
            return text
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def mihon_staged(job):
        """Staged Mihon answers on disk, keyed by the sorted-backup digest.

        The job cache dies with the process; a re-sort of the same backup produces the
        same digest, so this is what makes the pane resume after a slot restart.
        """
        if session_dir is None or not job:
            return []
        path = session_dir / f"stage-{_job_slug(job)}.json"
        if not path.is_file():
            return []
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        staged = payload.get("staged") if isinstance(payload, dict) else None
        return staged if isinstance(staged, list) else []

    def save_mihon_staged(job, staged):
        if session_dir is None or not job:
            return False
        path = session_dir / f"stage-{_job_slug(job)}.json"
        try:
            atomic_write_bytes(path, json.dumps(
                {"job": job, "staged": staged, "updated": now_iso()},
                ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            warn(f"could not save staged Mihon answers: {exc}")
            return False
        return True

    def checked_root(raw):
        """Media routes touch real folders on the operator host; keep them inside
        the roots the operator declared with --media-root."""
        if not media_roots:
            raise SlotError("media review is off: start the slot with "
                            "--media-root <sorted folder>")
        try:
            candidate = Path(str(raw or "")).expanduser().resolve()
        except (OSError, ValueError) as exc:
            raise SlotError(f"invalid folder: {exc}") from exc
        for root in media_roots:
            if candidate == root or root in candidate.parents:
                return candidate
        raise SlotError("that folder is outside the roots this slot was started with")

    def slot_media_queue(payload):
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        ruleset = ruleset_now("media")
        if payload.get("rules"):
            ruleset = load_rules(str(payload["rules"]), "media")
        return media_review_queue(root, ruleset)

    def slot_media_stage(payload):
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        staged = payload.get("staged")
        if not isinstance(staged, list):
            raise SlotError("staged must be a JSON array")
        before = (read_session(root) or {}).get("staged") or []
        staged = staged[:2000]
        changes = staged_changes(before, staged)
        write_session(root, staged=staged)
        if changes:
            journal_append(root, "stage", mode="media", staged=len(staged),
                           changes=changes)
        return {"staged": len(staged), "review": changes and "staged" or "unchanged",
                "journal": read_journal(root, limit=50)}

    def slot_media_review(payload):
        root = checked_root(payload.get("out"))
        rows = payload.get("answers")
        if not isinstance(rows, list):
            raise SlotError("answers must be a JSON array")
        # A row with a destination and no key is dropped by the answer parser, so a
        # Finish answered 200 and moved nothing — indistinguishable from "nothing to do".
        keyless = [row for row in rows
                   if isinstance(row, dict) and not Answers.has_key(row)]
        if keyless:
            raise SlotError(f"{len(keyless)} answer row(s) name no key — put 'keys', "
                            "'path', 'name', 'key' or 'title' next to the bucket")
        on_reject = str(payload.get("on_reject") or "next").lower()
        if on_reject not in ("next", "ask", "reject"):
            raise SlotError("on_reject must be next, ask or reject")
        # The queue argued with this taxonomy, so the commit resolves "next bucket"
        # with the same one — otherwise the pane lies about where a "no" lands.
        ruleset = (load_rules(str(payload["rules"]), "media") if payload.get("rules")
                   else ruleset_now("media"))
        stats = media_apply_answers(
            root, rows, ruleset=ruleset, on_reject=on_reject,
            reject_bucket=payload.get("reject_bucket"),
            dry_run=bool(payload.get("dry_run")),
            rules_path=payload.get("rules"))
        queue = media_review_queue(root, ruleset)
        return {**stats, "remaining": queue["pending"], "session": queue["session"],
                "staged": queue["staged"], "journal": queue["journal"]}

    def slot_media_recheck(payload):
        """Ask the model again about pictures that are still pending (never a move)."""
        root = checked_root(payload.get("out"))
        if not root.is_dir():
            raise SlotError(f"{root} is not a folder")
        if base is None and not second[0]:
            raise SlotError("no model endpoint: start the slot with --url (or --second-url) "
                            "and keep the model loaded, then re-ask")
        paths = payload.get("paths")
        if paths is not None and not isinstance(paths, list):
            raise SlotError("paths must be a JSON array")
        try:
            limit = int(payload.get("limit") or 25)
        except (TypeError, ValueError) as exc:
            raise SlotError("limit must be a number") from exc
        ruleset = (load_rules(str(payload["rules"]), "media") if payload.get("rules")
                   else ruleset_now("media"))
        stats = media_recheck(root, second[0] or base, paths=paths or None, ruleset=ruleset,
                              model_name=model or "", limit=limit,
                              max_side=getattr(args, "max_side", 1024),
                              retries=getattr(args, "retries", 3),
                              api_key=second[1])
        queue = media_review_queue(root, ruleset)
        return {**stats, "remaining": queue["pending"], "items": queue["items"],
                "staged": queue["staged"], "journal": queue["journal"]}

    def slot_stage_mihon(payload):
        job = str(payload.get("job") or "").strip()
        staged = payload.get("staged")
        if not isinstance(staged, list):
            raise SlotError("staged must be a JSON array")
        entry = jobs.get(job)
        if entry is None and session_dir is None:
            raise SlotError("unknown job — sort the backup in this slot first, or keep "
                            "the staged list client-side, or run with --session-dir")
        previous = (entry or {}).get("staged") or mihon_staged(job) or []
        staged = staged[:2000]
        if entry is not None:
            entry["staged"] = staged
        saved = save_mihon_staged(job, staged)
        changes = staged_changes(previous, staged)
        if changes and session_dir is not None:
            journal_append(session_dir, "stage", mode="mihon", job=job,
                           staged=len(staged), changes=changes)
        return {"job": job, "staged": len(staged), "saved": saved,
                "journal": read_journal(session_dir, limit=50) if session_dir else []}

    def slot_queue(fields, files, cache):
        """Pending review items for a batch/trade-window UI — never a model call."""
        backup_file = next((path for name, path in files if name == "file"), None) \
            or next((path for _name, path in files), None)
        if backup_file is None:
            raise SlotError("a backup file part is required")
        report_file = next((path for name, path in files if name == "report"), None)
        ruleset = ruleset_now("mihon")
        digest = str(fields.get("job") or "").strip() or \
            hashlib.sha256(backup_file.read_bytes()).hexdigest()
        cached = cache.get(digest) if digest else None
        if cached and cached.get("questions"):
            queue = {"pending": len(cached["questions"]),
                     "staged": cached.get("staged") or [],
                     "review_category": REVIEW_CATEGORY,
                     "reject_bucket": args.reject_bucket or ruleset.default_bucket,
                     "buckets": [b.name for b in ruleset.buckets],
                     "source": "job-cache",
                     "items": cached["questions"]}
        else:
            queue = mihon_review_queue(
                backup_file, ruleset, report_file,
                review_category=fields.get("review_category") or REVIEW_CATEGORY,
                reject_bucket=(fields.get("reject_bucket") or args.reject_bucket
                               or ruleset.default_bucket))
            queue["source"] = "backup"
        if not queue.get("staged"):
            resumed = mihon_staged(digest)
            if resumed:
                queue["staged"] = resumed
                queue["resumed"] = True
        if session_dir is not None:
            queue["journal"] = read_journal(session_dir, limit=50)
            queue["journal_path"] = str(session_dir / REVIEW_JOURNAL)
        return queue

    configured = bool(args.url or os.environ.get("KCPP_URL")
                     or Path("koboldcpp_endpoint.json").is_file()
                     or (SCRIPT_DIR / "koboldcpp_endpoint.json").is_file())
    if configured:
        try:
            base = librarian.resolve_endpoint(
                argparse.Namespace(url=args.url, api_key=args.api_key))
            payload = librarian.http_json(base + "/api/extra/version", include_auth=False)
            model = payload.get("model")
            vision = payload.get("vision")
        except SystemExit:
            base, model, vision = None, None, None
        except Exception as exc:
            warn(f"endpoint probe failed ({exc}); the slot runs rules-only")

    class Handler(BaseHTTPRequestHandler):
        server_version = "LibrarySorter/1.0"

        def log_message(self, fmt, *fmt_args):
            return                     # never log query strings (they may hold the token)

        def _cors(self):
            self.send_header("Vary", "Origin")
            origin = self.headers.get("Origin")
            if not args.cors_origin:
                self.send_header("Access-Control-Allow-Origin", "*")
            elif origin and origin in args.cors_origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers",
                             f"Content-Type, {SLOT_TOKEN_HEADER}, Authorization")
            self.send_header("Access-Control-Expose-Headers",
                             "Content-Disposition, X-Sorter-Buckets, X-Sorter-Review")

        def _authorized(self, query):
            if not args.token:
                return True
            supplied = self.headers.get(SLOT_TOKEN_HEADER, "")
            if not supplied:
                supplied = self.headers.get("Authorization", "")
                if supplied.lower().startswith("bearer "):
                    supplied = supplied[7:]
            if not supplied:
                supplied = parse_qs(query).get("token", [""])[0]
            return hmac.compare_digest(supplied or "", args.token or "")

        def _json(self, status, payload):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, loader, label):
            """Serve an HTML page; a missing/broken page is a 500 with the reason."""
            try:
                raw = loader().encode("utf-8")
            except SlotError as exc:
                self._json(500, {"error": str(exc)})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def _bytes(self, path, filename, summary, extra=None):
            raw = Path(path).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            for key, value in (extra or {}).items():
                self.send_header(key, str(value))
            self.send_header("X-Sorter-Buckets",
                             ",".join(sorted(summary.get("buckets") or {})))
            self.send_header("X-Sorter-Review", str(summary.get("review", 0)))
            self._cors()
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self):
            if not urlparse_module(self.path).path.startswith("/api/"):
                self._json(404, {"error": "not found"})
                return
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _json_body(self):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError as exc:
                raise SlotError("invalid Content-Length") from exc
            if length <= 0 or length > 4 * 1024 * 1024:
                _drain_body(self, length)
                raise SlotError("JSON body must be non-empty and at most 4 MiB")
            try:
                value = json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise SlotError("invalid JSON body") from exc
            if not isinstance(value, dict):
                raise SlotError("JSON body must be an object")
            return value

        def do_GET(self):
            parsed = urlparse_module(self.path)
            if parsed.path.startswith("/api/") and not self._authorized(parsed.query):
                self._json(401, {"error": "missing or invalid token"})
                return
            if parsed.path in ("/api/extra/version", "/api/health"):
                self._json(200, slot_health(base, ruleset_now(), model, vision,
                                            ruleset_now("media"), media_roots,
                                            second[0] or ""))
            elif parsed.path == "/api/rules":
                self._json(200, {"mihon": ruleset_now().spec,
                                 "media": ruleset_now("media").spec})
            elif parsed.path == "/api/models":
                self._json(200, {"endpoint": base or "", "model": model or "",
                                 "vision": bool(vision)})
            elif parsed.path == "/api/doctor":
                try:
                    payload = doctor_payload(base or "", args.api_key or "",
                                             args.rules, args.media_rules,
                                             args.session_dir, second[0] or "",
                                             second[1] or "")
                except Exception as exc:  # a probe must never take the slot down
                    self._json(500, {"error": f"doctor failed: {exc}"})
                    return
                self._json(200, payload)
            elif parsed.path in ("/start", "/start.html"):
                self._send_html(start_page_html, "start page")
            elif parsed.path == "/docs":
                docs = "".join(f'<li><a href="/docs/{name}">{name}</a></li>' for name in DOCS)
                self._send_html(lambda: "<!doctype html><meta charset=utf-8>"
                                        "<title>library-app docs</title>"
                                        f"<h1>library-app</h1><ul>{docs}</ul>"
                                        '<p><a href="/start">start page</a></p>', "docs")
            elif parsed.path.startswith("/docs/"):
                try:
                    raw = doc_text(parsed.path[len("/docs/"):]).encode("utf-8")
                except SlotError as exc:
                    self._json(404, {"error": str(exc)})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self._cors()
                self.end_headers()
                self.wfile.write(raw)
            elif parsed.path in ("/", "/review"):
                self._send_html(review_page_html, "review page")
            else:
                self._json(404, {"error": "not found"})
        def do_POST(self):
            parsed = urlparse_module(self.path)
            if not parsed.path.startswith("/api/"):
                self._json(404, {"error": "not found"})
                return
            if not self._authorized(parsed.query):
                self._json(401, {"error": "missing or invalid token"})
                return
            work_dir = Path(tempfile.mkdtemp(prefix="sorter-slot-"))
            json_routes = ("/api/media/queue", "/api/media/review", "/api/media/stage",
                           "/api/media/recheck", "/api/review/stage")
            try:
                if parsed.path in json_routes:
                    payload = self._json_body()
                    if parsed.path == "/api/media/queue":
                        self._json(200, slot_media_queue(payload))
                    elif parsed.path == "/api/media/stage":
                        self._json(200, slot_media_stage(payload))
                    elif parsed.path == "/api/media/review":
                        self._json(200, slot_media_review(payload))
                    elif parsed.path == "/api/media/recheck":
                        self._json(200, slot_media_recheck(payload))
                    else:
                        self._json(200, slot_stage_mihon(payload))
                    return
                if parsed.path not in ("/api/sort/mihon", "/api/classify",
                                       "/api/sort/review", "/api/review/queue"):
                    self._json(404, {"error": "not found"})
                    return
                if not self.headers.get("Content-Type", "").lower().startswith(
                        "multipart/form-data"):
                    self._json(400, {"error": "send multipart/form-data"})
                    return
                fields, files = _slot_multipart(self, work_dir,
                                               args.max_upload_mb * 1024 * 1024)
                if parsed.path == "/api/classify":
                    self._json(200, _slot_classify(fields, files, base,
                                                   ruleset_now("media"), work_dir))
                elif parsed.path == "/api/sort/mihon":
                    out_path, summary = _slot_sort_mihon(fields, files, base,
                                                         args.rules, work_dir,
                                                         second=second)
                    if out_path is None:
                        self._json(200, summary)
                    else:
                        digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
                        jobs[digest] = summary
                        while len(jobs) > JOB_CACHE_LIMIT:
                            jobs.popitem(last=False)
                        # X-Sorter-Job lets the caller fetch the review queue later
                        # without ever having to keep or resend the report file.
                        self._bytes(out_path, "sorted.tachibk", summary,
                                    extra={"X-Sorter-Job": digest})
                elif parsed.path == "/api/review/queue":
                    self._json(200, slot_queue(fields, files, jobs))
                else:
                    out_path, summary = _slot_review(fields, files, work_dir,
                                                     args.reject_bucket,
                                                     journal_dir=session_dir)
                    self._bytes(out_path, "reviewed.tachibk", summary)
            except SlotError as exc:
                self._json(400, {"error": str(exc)})
            except ModelError as exc:
                self._json(502, {"error": str(exc)})
            except Exception:
                detail = traceback.format_exc()
                warn("slot request failed:\n" + detail)
                if session_dir is not None:
                    try:
                        with open(session_dir / "slot-errors.log", "a",
                                  encoding="utf-8") as handle:
                            handle.write(f"{now_iso()} {detail}\n")
                    except OSError:
                        pass
                self._json(500, {"error": "internal slot error"})
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    port = httpd.server_address[1]
    args.bound_port = port
    info(f"library sorter slot: http://{args.host}:{port}")
    info(f"endpoint: {base or '(none — offline rules only)'}"
         + (f"  model={model}" if model else ""))
    info("health: GET /api/extra/version | sort: POST /api/sort/mihon")
    info("classify: POST /api/classify | review: POST /api/sort/review")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        info("")
        info("slot stopped")
    finally:
        httpd.server_close()
