#!/usr/bin/env python3
"""Pre-flight an upstream sync *before* running the merge.

The failure this prevents is expensive and looks mysterious: in a shallow or
history-rewritten clone git finds **no merge base**, so it treats the two sides
as unrelated and every single file lands in the index at stage 2/3 with nothing
at stage 1. That is how one sync attempt produced 781 "conflicts" spread over
781 core files when the real overlap was a handful of files.

Checks, in order:

1. **Is the clone shallow?**  ``git rev-parse --is-shallow-repository``
2. **Is there a merge base?** ``git merge-base HEAD <ref>`` — the one check that
   would have caught the 781-file wall before it happened.
3. **How far apart?** commits ahead / behind.
4. **What can actually conflict?** files changed on *both* sides since the merge
   base. A 3-way conflict is a subset of that intersection, so this is the
   upper bound and the only list worth reading.

Usage
-----
    python3 tools/sync_preflight.py                      # upstream/concedo
    python3 tools/sync_preflight.py --ref origin/concedo
    python3 tools/sync_preflight.py --repo ~/koboldcpp --ref upstream/concedo
    python3 tools/sync_preflight.py --json

Exit status: 0 = clean merge expected, 1 = conflicts expected (the list is
printed), 2 = blocked (shallow clone, no merge base, unknown ref) — do not merge.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def _git(repo: Path, *args: str) -> tuple[int, str]:
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)
    return proc.returncode, (proc.stdout or "").strip()


def _lines(text: str) -> set[str]:
    return {line for line in text.splitlines() if line}


def is_shallow(repo: Path) -> bool:
    code, out = _git(repo, "rev-parse", "--is-shallow-repository")
    return code == 0 and out.strip() == "true"


def resolve(repo: Path, ref: str) -> bool:
    code, _ = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return code == 0


def merge_base(repo: Path, ref: str) -> str | None:
    code, out = _git(repo, "merge-base", "HEAD", ref)
    return out if code == 0 and out else None


def analyse(repo: Path, ref: str) -> dict:
    """Return the pre-flight report as a plain dict."""
    report: dict = {"repo": str(repo), "ref": ref, "shallow": is_shallow(repo),
                    "ref_found": resolve(repo, ref), "merge_base": None,
                    "ahead": None, "behind": None, "ours_changed": 0,
                    "theirs_changed": 0, "both_changed": [], "verdict": "",
                    "advice": []}
    if report["shallow"]:
        # Nothing downstream is trustworthy: a truncated history can hide the
        # merge base entirely, which is the 781-file-wall failure mode.
        report["verdict"] = "blocked"
        report["advice"].append(
            "shallow clone: history is truncated, so git can miss the merge "
            "base and conflict on every file — run `git fetch --unshallow` first")
        return report
    if not report["ref_found"]:
        report["verdict"] = report["verdict"] or "blocked"
        report["advice"].append(f"ref {ref!r} is not present; `git fetch` it first")
        return report

    base = merge_base(repo, ref)
    report["merge_base"] = base
    if base is None:
        report["verdict"] = "blocked"
        report["advice"].append(
            "NO COMMON ANCESTOR with " + ref + ": any merge here conflicts on "
            "every file with no stage-1 blobs. Do not merge — re-land these "
            "commits on top of upstream instead (`git rebase --onto`)")
        return report

    _, ahead = _git(repo, "rev-list", "--count", f"{ref}..HEAD")
    _, behind = _git(repo, "rev-list", "--count", f"HEAD..{ref}")
    report["ahead"] = int(ahead or 0)
    report["behind"] = int(behind or 0)

    ours = _lines(_git(repo, "diff", "--name-only", f"{base}..HEAD")[1])
    theirs = _lines(_git(repo, "diff", "--name-only", f"{base}..{ref}")[1])
    both = sorted(ours & theirs)
    report["ours_changed"] = len(ours)
    report["theirs_changed"] = len(theirs)
    report["both_changed"] = both

    if both:
        report["verdict"] = "conflicts"
        report["advice"].append(
            f"{len(both)} file(s) changed on both sides since the merge base — "
            "a 3-way merge can conflict in these (at most):")
    else:
        report["verdict"] = "clean"
        report["advice"].append(
            "no file changed on both sides: the merge should apply without "
            "content conflicts")
    return report


def _print(report: dict, limit: int) -> int:
    print(f"repo: {report['repo']}")
    print(f"upstream ref: {report['ref']}")
    print(f"shallow clone: {'YES' if report['shallow'] else 'no'}")
    if report["merge_base"]:
        print(f"merge base: {report['merge_base'][:12]}")
        print(f"divergence: {report['ahead']} ahead / {report['behind']} behind")
        print(f"changed since base: ours {report['ours_changed']}, "
              f"theirs {report['theirs_changed']}, "
              f"both {len(report['both_changed'])}")
    print(f"verdict: {report['verdict'].upper()}")
    for line in report["advice"]:
        print(f"  - {line}")
    both = report["both_changed"]
    for path in both[:limit]:
        print(f"    {path}")
    if len(both) > limit:
        print(f"    … and {len(both) - limit} more (raise --max to see them)")
    if report["verdict"] == "clean":
        print(f"\nnext: git merge {report['ref']}")
    elif report["verdict"] == "conflicts":
        print(f"\nnext: git merge {report['ref']}  "
              "(then `git ls-files -u > /tmp/c.txt` and "
              "`python3 tools/conflict_report.py /tmp/c.txt --mine`)")
    return {"clean": 0, "conflicts": 1, "blocked": 2}[report["verdict"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."),
                        help="git repository to inspect (default: .)")
    parser.add_argument("--ref", default="upstream/concedo",
                        help="upstream ref to pre-flight (default: %(default)s)")
    parser.add_argument("--max", type=int, default=20,
                        help="how many colliding paths to list (default: 20)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable report")
    args = parser.parse_args(argv)

    repo = args.repo.expanduser().resolve()
    if not (repo / ".git").exists():
        # A worktree's .git is a file, so fall back to the git command itself.
        code, _ = _git(repo, "rev-parse", "--git-dir")
        if code != 0:
            print(f"error: {repo} is not a git repository", file=sys.stderr)
            return 2

    report = analyse(repo, args.ref)
    if args.json:
        print(json.dumps(report, indent=2))
        return {"clean": 0, "conflicts": 1, "blocked": 2}[report["verdict"]]
    return _print(report, args.max)


if __name__ == "__main__":
    raise SystemExit(main())
