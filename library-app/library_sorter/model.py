"""The model half: one chat call, the abliterated guard, the label cache.

Every flow reaches KoboldCpp through here, so the retry/sleep policy, the refusal guard and
the per-file label cache are in one place instead of three.
"""

import json
import librarian
import os
import sys
import time
import urllib.request

from pathlib import Path

from .common import (
    ModelError,
    RETRY_SLEEP,
    die,
    now_iso,
    warn,
)


def chat(base, messages, max_tokens=900, temperature=0.15, retries=1, timeout=600,
         api_key=None):
    """POST /v1/chat/completions like librarian.chat_call, but raises on failure.

    ``api_key`` is only for an endpoint that is *not* the selected one — the escalation
    endpoint sends its own bearer, and `librarian.request_headers` still refuses to leak
    the primary key across origins.
    """
    payload = {"model": "koboldcpp", "messages": messages, "max_tokens": max_tokens,
               "temperature": temperature, "stream": True}
    url = base + "/v1/chat/completions"
    last = None
    for attempt in range(retries + 1):
        try:
            headers = librarian.request_headers(url, accept="text/event-stream",
                                                include_auth=not api_key)
            if api_key:
                headers["Authorization"] = "Bearer " + api_key
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"), headers=headers)
            with librarian._open_url(req, timeout=timeout) as resp:
                ctype = resp.headers.get("Content-Type", "")
                if "event-stream" in ctype or "ndjson" in ctype:
                    content = librarian._read_sse(resp)
                else:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                    content = (body.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            return librarian.strip_think(content)
        except Exception as exc:  # noqa: BLE001 - any transport failure degrades
            last = exc
            if attempt < retries:
                time.sleep(RETRY_SLEEP * (attempt + 1))
    raise ModelError(f"{type(last).__name__}: {last}")



def require_vision(base, needed=True):
    """Both sorters feed pictures to the model; a text-only endpoint must fail early."""
    if not needed:
        return None
    try:
        info = librarian.http_json(base + "/api/extra/version", timeout=15,
                                   include_auth=False)
    except Exception:
        return None
    if info.get("vision") is False:
        die("this endpoint has no vision model loaded (capabilities report vision=false). "
            "Load a preset with an mmproj — 'Library Sort 8B (Library)' or "
            "'Library Find 8B (Library)' in colab.ipynb "
            "— or run with --mode offline to sort from metadata only.")
    return info



ABLITERATED_HINTS = ("abliterat", "uncensor", "unfiltered", "dolphin", "hermes",
                     "noromaid", "fimbulvetr", "tiger", "lexi", "amoral")



def second_endpoint(args):
    """Where the escalation pass goes: ``(base, api_key)``, or ``(None, None)``.

    The bulk pass always uses ``--url``. ``--second-url`` is only for the expensive
    re-read of the items that first pass could not settle, which is what lets a local or
    heavily quantised model file the library and a bigger one argue about the leftovers.
    """
    if args is None:
        return None, None
    base = str(getattr(args, "second_url", None) or "").strip().rstrip("/")
    if not base:
        return None, None
    return base, (getattr(args, "second_api_key", None) or None)


def check_second(base, api_key=None, primary=None):
    """Warn about an escalation endpoint that cannot answer; never stop the run.

    A misconfigured second opinion must cost *review items*, not the sort: the escalation
    loop already degrades one item at a time, so this only front-loads the diagnosis.
    """
    if not base:
        return None
    if primary and base == primary.rstrip("/"):
        warn(f"--second-url is the same endpoint as --url ({base}); the escalation pass "
             "will simply re-ask the same model")
        return True
    try:
        info = librarian.http_json(base + "/api/extra/version", timeout=15,
                                   include_auth=False)
    except Exception as exc:  # noqa: BLE001 - an unreachable second is a warning
        warn(f"escalation endpoint {base} is not reachable ({type(exc).__name__}: {exc}); "
             "ambiguous items will keep their first reading")
        return None
    if info.get("vision") is False:
        warn(f"escalation endpoint {base} reports vision=false — re-asking with a "
             "text-only model will fail item by item")
    if not api_key and primary and base != primary.rstrip("/"):
        warn(f"escalation endpoint {base} is a different origin, so --api-key is not "
             "sent to it; pass --second-api-key if it needs a token")
    check_model(base)
    return info


def check_model(base, strict=False):
    """Warn when the served model does not look abliterated/uncensored.

    Both flows describe ecchi/explicit covers and NSFW pictures; a model with live
    refusals will return prose instead of JSON and stall a bulk run.  The check is
    advisory because KoboldCpp's /v1/models id is just the friendly filename.
    """
    name = None
    try:
        req = urllib.request.Request(base + "/v1/models",
                                     headers=librarian.request_headers(base + "/v1/models"))
        with librarian._open_url(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        entries = data.get("data") if isinstance(data, dict) else None
        if entries:
            name = str((entries[0] or {}).get("id") or "")
    except Exception:
        return None
    low = name.lower()
    if name and not any(hint in low for hint in ABLITERATED_HINTS):
        msg = (f"model on the endpoint looks like {name!r}, not an abliterated/uncensored "
               "build — refusals on NSFW covers will show up as unparseable answers "
               "(see MODEL.md)")
        if strict:
            die(msg)
        print(f"warning: {msg}", file=sys.stderr)
    elif name:
        print(f"model: {name} (abliterated/uncensored build recognised)")
    return name



class DecisionCache:
    """Append-only JSONL cache keyed by item identity (sha256 or source:url).

    Reading it back makes a re-run free (no model calls) and keeps a run stable
    across crashes: whatever was already decided is never re-rolled.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.records = {}
        self._pending = []
        self.load()

    def load(self):
        if not self.path.is_file():
            return self.records
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return self.records
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict) and record.get("key"):
                self.records[record["key"]] = record
        return self.records

    def get(self, key, rules_id=None):
        record = self.records.get(key)
        if not record:
            return None
        stored_id = record.get("rules_id")
        if rules_id and stored_id and stored_id != rules_id:
            return None          # rules changed: this answer is no longer meaningful
        decision = record.get("decision")
        return decision if isinstance(decision, dict) else None

    def get_labels(self, key):
        """Perception-only cache (media mode): labels are reusable, buckets are not."""
        record = self.records.get(key)
        labels = (record or {}).get("labels")
        return labels if isinstance(labels, dict) else None

    def put_labels(self, key, labels):
        record = {"key": key, "labels": labels, "ts": now_iso()}
        self.records[key] = record
        self._pending.append(record)
        if len(self._pending) >= 25:
            self.flush()

    def put(self, key, decision, extra=None, rules_id=None):
        record = {"key": key, "decision": decision, "ts": now_iso()}
        if rules_id:
            record["rules_id"] = rules_id
        if extra:
            record.update(extra)
        self.records[key] = record
        self._pending.append(record)
        if len(self._pending) >= 25:
            self.flush()

    def flush(self, compact_after=4000):
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            for record in pending:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
        # A long-lived cache accumulates one line per re-decision; collapse it
        # once it is mostly duplicates so re-reads stay linear in library size.
        try:
            if self.path.stat().st_size > 8 << 20:
                self.compact()
        except OSError:
            pass

    def compact(self):
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            for record in self.records.values():
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)



def cache_worthy(decision):
    """A decision is cached only when a second run would reach the same answer.

    Review-flagged rows mean "the model was unsure / unavailable / there was no
    cover" — caching those would freeze a bad outcome into every later run.
    """
    return not (decision or {}).get("needs_review")
