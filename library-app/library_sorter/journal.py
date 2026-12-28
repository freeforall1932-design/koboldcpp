"""The review session snapshot and the append-only journal.

The snapshot answers "where do things stand"; the journal answers "what did I already
decide". Both are plain JSON so `tail -f` and `jq` work on them.
"""
import json
import threading
from pathlib import Path

from .common import atomic_write_bytes, now_iso, warn

REVIEW_SESSION = "review-session.json"
_SESSION_LOCK = threading.Lock()      # the snapshot is read-modify-write


def _session_path(root):
    return Path(root) / REVIEW_SESSION


def read_session(root):
    """Last staged/committed actions for a review folder (crash resume).

    The snapshot is a cache: if it is missing, unreadable, or simply does not carry a
    ``staged`` list (an older run, or a crash between the journal write and the
    rename), the staged list is replayed from ``review-journal.jsonl`` instead.
    """
    path = _session_path(root)
    payload = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            payload = loaded
    if "staged" not in payload:
        rebuilt = replay_staged(root)
        if rebuilt:
            payload["staged"] = rebuilt
            payload["replayed"] = True
    return payload


def write_session(root, staged=None, committed=None):
    """Merge into the session snapshot under a lock (two tabs can stage at once)."""
    with _SESSION_LOCK:
        payload = read_session(root)
        if staged is not None:
            payload["staged"] = staged
        if committed is not None:
            merged = list(payload.get("committed") or []) + list(committed)
            payload["committed"] = merged[-500:]
        payload["updated"] = now_iso()
        try:
            atomic_write_bytes(_session_path(root),
                               json.dumps(payload, indent=1,
                                          ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            warn(f"could not save the review session: {exc}")
        return payload


# --------------------------------------------------------------------------- #
# the append-only journal (rotation + replay)
# --------------------------------------------------------------------------- #


REVIEW_JOURNAL = "review-journal.jsonl"
JOURNAL_ROTATED = "review-journal.1.jsonl"
JOURNAL_MAX_BYTES = 4 * 1024 * 1024


def _journal_path(root):
    return Path(root) / REVIEW_JOURNAL


def journal_append(root, event, **fields):
    """Append-only record of the *whole* manual pass, staged or committed.

    A snapshot says where things stand now; this says how they got there, which is
    what a person needs after an interruption ("what did I already decide?"). The
    file is plain JSON lines so `tail -f` is a valid way to watch a review.
    """
    record = {"t": now_iso(), "event": str(event)}
    for key, value in fields.items():
        if value in (None, "", [], {}):
            continue
        record[key] = value
    path = _journal_path(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > JOURNAL_MAX_BYTES:
                path.replace(path.with_name(JOURNAL_ROTATED))
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        warn(f"could not append to the review journal: {exc}")
        return None
    return record


def read_journal(root, limit=200):
    """The last ``limit`` journal records, oldest first; ``None`` means all of them.

    Bad lines (a torn write) are skipped rather than breaking the replay.
    """
    path = _journal_path(root)
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    records = []
    chosen = lines if limit is None else lines[-max(1, int(limit)):]
    for line in chosen:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _entry_id(entry):
    if isinstance(entry, dict):
        return str(entry.get("id") or entry.get("key") or entry.get("path")
                   or entry.get("name") or entry.get("title") or "")
    return str(entry or "")


def staged_changes(before, after):
    """Only what a stage/unstage click actually changed, so the journal stays readable."""
    was = {_entry_id(e): (e.get("bucket") if isinstance(e, dict) else None)
           for e in (before or [])}
    now = {_entry_id(e): (e.get("bucket") if isinstance(e, dict) else None)
           for e in (after or [])}
    changes = []
    for key, bucket in now.items():
        if key and was.get(key) != bucket:
            changes.append({"id": key, "from": was.get(key), "to": bucket})
    for key, bucket in was.items():
        if key and key not in now:
            changes.append({"id": key, "from": bucket, "to": None})
    return changes


def replay_staged(root):
    """Rebuild the staged list from the journal alone — the snapshot is just a cache."""
    staged = {}
    for record in read_journal(root, limit=None):        # the whole log, in order
        event = record.get("event")
        if event in ("stage", "unstage"):
            for change in record.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                key = str(change.get("id") or "")
                if not key:
                    continue
                if change.get("to"):
                    staged[key] = change["to"]
                else:
                    staged.pop(key, None)
        elif event == "commit" and not record.get("dry"):
            for change in record.get("changes") or []:
                if not isinstance(change, dict):
                    continue
                key = str(change.get("id") or "")
                name = str(change.get("name") or (Path(key).name if key else ""))
                # staged ids are whatever the client sent (usually the full path);
                # a commit knows the path *and* the file name, so match on either.
                for staged_key in [k for k in staged
                                   if k == key or (name and Path(k).name == name)]:
                    staged.pop(staged_key, None)
    return [{"id": key, "bucket": bucket} for key, bucket in staged.items()]
