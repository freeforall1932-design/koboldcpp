"""The shared review machinery: answer rows, per-pass options, destinations.

Both flows ask one yes/no question per item and both need the same answers file, the same
"where does a no go" resolution and the same manifest rewrite, so it lives here once.
"""

import json

from dataclasses import dataclass
from dataclasses import replace
from pathlib import Path

from .common import (
    REJECT_DIR,
    atomic_write_bytes,
    slugify,
)


class Answers:
    """Review answers: ``answer`` is yes/no, ``bucket`` jumps straight to a bucket.

    A "no" is only half an answer — the useful half is *where it belongs*. Rows may
    therefore carry ``bucket`` (or an ``answer`` plus ``bucket``); answering a bucket
    counts as "not this one, that one".
    """

    ALIASES = ("path", "dest", "src", "key", "title", "name")

    def __init__(self, truth=None, buckets=None):
        self.truth = dict(truth or {})
        self.buckets = dict(buckets or {})

    @classmethod
    def from_rows(cls, rows):
        truth, buckets = {}, {}
        expanded = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            # Batch form: one row, many targets — {"bucket": "X", "keys": [k, k, ...]}
            # so a "move all selected to X" click is one object, not N round trips.
            many = row.get("keys") or row.get("items") or row.get("titles")
            if isinstance(many, (list, tuple)) and many:
                for value in many:
                    clone = {k: v for k, v in row.items()
                             if k not in ("keys", "items", "titles")}
                    clone["key"] = value
                    expanded.append(clone)
                continue
            expanded.append(row)
        for row in expanded:
            answer = row.get("answer")
            if isinstance(answer, str):
                answer = answer.strip().lower() in ("y", "yes", "true", "1", "keep")
            bucket = str(row.get("bucket") or "").strip() or None
            if bucket:
                answer = True
            if answer is None and bucket is None:
                continue
            for key in cls.ALIASES:
                value = row.get(key)
                if not value:
                    continue
                for alias in (str(value), Path(str(value)).name):
                    if answer is not None:
                        truth[alias] = bool(answer)
                    if bucket:
                        buckets[alias] = bucket
        return cls(truth, buckets)

    @classmethod
    def has_key(cls, row):
        """True when a row names at least one target (a batch `keys` list counts)."""
        if any(row.get(alias) for alias in cls.ALIASES):
            return True
        many = row.get("keys") or row.get("items") or row.get("titles")
        return bool(many)

    @classmethod
    def from_file(cls, path):
        if not path:
            return cls()
        raw = Path(path).expanduser().read_text(encoding="utf-8").strip()
        if not raw:
            return cls()
        if raw.startswith("["):
            rows = json.loads(raw)
        else:
            rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
        return cls.from_rows(rows)

    @staticmethod
    def _lookup(mapping, name, allow_basename=True):
        """Exact key first; the bare filename only when the caller allows it.

        Two buckets can legitimately hold ``IMG_0001.jpg``. Falling back to the
        basename then applies one answer to the wrong picture, which moves a file
        nobody looked at — so ``allow_basename`` is False unless the name is unique
        among the items being reviewed.
        """
        key = str(name)
        if key in mapping:
            return mapping[key]
        if allow_basename:
            base = Path(key).name
            if base in mapping:
                return mapping[base]
        return None

    def answer(self, name, allow_basename=True):
        return self._lookup(self.truth, name, allow_basename)

    def bucket(self, name, allow_basename=True):
        return self._lookup(self.buckets, name, allow_basename)

    def __bool__(self):
        return bool(self.truth or self.buckets)



def load_answers(path):
    """JSON/JSONL answers keyed by path, backup key, title or basename."""
    return Answers.from_file(path)



def _answered(name, answers, args, allow_basename=True):
    value = answers.answer(name, allow_basename) if isinstance(answers, Answers) else None
    if value is not None:
        return value
    if getattr(args, "yes", False):
        return True
    if getattr(args, "no", False):
        return False
    return None



def _wanted_bucket(name, answers, allow_basename=True):
    return answers.bucket(name, allow_basename) if isinstance(answers, Answers) else None



def _ask(question):
    try:
        reply = input(f"{question} [Y/n] ").strip().lower()
    except EOFError:
        return True
    return reply in ("", "y", "yes")



def _choose_bucket(candidates, ruleset, args):
    """Show the runner-ups and let the operator name the right bucket."""
    if not candidates:
        return None
    if getattr(args, "no_prompt", False):
        return candidates[0]["bucket"]
    print()
    print("  other possibilities:")
    for index, item in enumerate(candidates, 1):
        share = f" {item['p']:.2f}" if item.get("p") else ""
        print(f"    {index}. {item['bucket']}{share}  ({item['why']})")
    try:
        reply = input(f"  move to which? [1-{len(candidates)}, a bucket name, "
                      "blank = reject] ").strip()
    except EOFError:
        return None
    if not reply:
        return None
    if reply.isdigit():
        index = int(reply)
        return candidates[index - 1]["bucket"] if 1 <= index <= len(candidates) else None
    if ruleset is not None:
        bucket = ruleset.bucket_by_name(reply)
        if bucket is not None:
            return bucket.name
    return reply                      # a brand-new bucket name is allowed on purpose



def _rewrite_manifest_paths(manifest_path, moves):
    """Point the manifest at the post-review location of every moved file."""
    if not moves:
        return 0
    path = Path(manifest_path)
    if not path.is_file():
        return 0
    lines = []
    changed = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        new_dest = moves.get(row.get("dest"))
        if new_dest:
            row["dest"] = new_dest
            row["review"] = "moved"
            changed += 1
        lines.append(json.dumps(row, ensure_ascii=False))
    if changed:
        atomic_write_bytes(path, ("\n".join(lines) + "\n").encode("utf-8"))
    return changed



def _review_destination(root, bucket_name, slugs):
    """Folder for a re-bucketed picture after a "no" (same slugs as the sort run)."""
    slug = slugs.slug_for(bucket_name) if slugs is not None else slugify(bucket_name)
    return Path(root) / (slug or REJECT_DIR)



@dataclass(frozen=True)
class ReviewOptions:
    """What one review pass needs, without an ``argparse.Namespace`` in the loop.

    The CLI still fills most of it from flags, but the slot builds it explicitly, so
    a new option cannot silently default on one side and differ on the other.
    """

    no_prompt: bool = False
    skip_unanswered: bool = False
    yes: bool = False
    no: bool = False
    dry_run: bool = False
    limit: int = 0
    manifest: str = ""
    reject_bucket: str = ""
    on_reject: str = "next"
    rules: str = ""
    ruleset: object = None          # a preloaded RuleSet wins over `rules`

    @classmethod
    def from_args(cls, args=None):
        def pick(name, default=None):
            return getattr(args, name, default) if args is not None else default
        try:
            limit = int(pick("limit") or 0)
        except (TypeError, ValueError):
            limit = 0
        options = cls(
            no_prompt=bool(pick("no_prompt")),
            skip_unanswered=bool(pick("skip_unanswered")),
            yes=bool(pick("yes")),
            no=bool(pick("no")),
            dry_run=bool(pick("dry_run")),
            limit=limit,
            manifest=str(pick("manifest") or ""),
            reject_bucket=str(pick("reject_bucket") or ""),
            on_reject=str(pick("on_reject") or "next").lower(),
            rules=str(pick("rules") or ""))
        return options.with_ruleset(getattr(args, "ruleset", None))

    def with_ruleset(self, ruleset):
        return replace(self, ruleset=ruleset) if ruleset is not None else self
