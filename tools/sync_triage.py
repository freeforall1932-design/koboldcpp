#!/usr/bin/env python3
"""Work out what an upstream sync did to this branch, after the fact.

``sync_preflight.py`` answers "what will the merge do?" *before* you run it.
This tool answers the opposite question, which is the one you actually have
when you come back to a fork the next day: **the sync already ran — did it eat
my work, and how much of it?**

The anchor is a tag or branch pinned to the last known-good commit
(``pre-sync-YYYY-MM-DD``). Everything is measured against it:

* is the anchor still an ancestor of the branch?  (``git merge-base --is-ancestor``)
  If yes the commits survived, whatever else happened.
* diff the two trees: every path present in the anchor and missing from the
  branch is a *lost* path — that is the damage list, and it is exactly what the
  re-land patch has to put back.

Verdicts
--------
``intact``     anchor is an ancestor and no path was lost: nothing to repair.
``partial``    anchor is an ancestor but paths from it are gone — a conflict was
               resolved the wrong way, or files were deleted afterwards.
``reset``      anchor is *not* an ancestor: the branch was force-reset (GitHub's
               "Discard commits" does exactly this). Re-land from the patch.
``stale``      the branch is older than the anchor — fetch before believing this.
``unanchored`` the anchor ref is missing or unreadable: no way to prove anything,
               fall back to the patch's own file list.

Usage
-----
    python3 tools/sync_triage.py --good pre-sync-2026-12-27 --head origin/concedo
    python3 tools/sync_triage.py --good pre-sync-2026-12-27 --head HEAD \\
        --upstream upstream/concedo --json

Exit status: 0 intact, 1 partial, 2 reset, 3 stale/unanchored.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

EXIT = {"intact": 0, "partial": 1, "reset": 2, "stale": 3, "unanchored": 3}


def _git(repo: Path, *args: str) -> tuple[int, str]:
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)
    return proc.returncode, (proc.stdout or "").strip()


def resolve(repo: Path, ref: str) -> str | None:
    """Full sha for *ref*, or None when it does not exist."""
    code, out = _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return out if code == 0 and out else None


def is_ancestor(repo: Path, maybe_old: str, maybe_new: str) -> bool:
    code, _ = _git(repo, "merge-base", "--is-ancestor", maybe_old, maybe_new)
    return code == 0


def tree_diff(repo: Path, old: str, new: str) -> dict:
    """Paths added / modified / deleted / renamed going old -> new."""
    code, out = _git(repo, "diff", "--name-status", "--no-renames",
                     f"{old}..{new}")
    changes = {"added": [], "modified": [], "deleted": [], "renamed": []}
    if code != 0:
        return changes
    key = {"A": "added", "M": "modified", "D": "deleted", "T": "modified"}
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status, paths = parts[0][:1], parts[1:]
        if status == "R" and len(paths) == 2:
            changes["renamed"].append({"from": paths[0], "to": paths[1]})
        elif status in key and paths:
            changes[key[status]].append(paths[0])
    return changes


def analyse(repo: Path, good: str, head: str, upstream: str | None = None) -> dict:
    report: dict = {
        "repo": str(repo), "good_ref": good, "head_ref": head,
        "upstream_ref": upstream, "good": None, "head": None,
        "good_is_ancestor": None, "head_equals_upstream": None,
        "ahead": None, "behind": None, "added": [], "modified": [],
        "deleted": [], "renamed": [], "lost": [], "verdict": "", "advice": [],
    }
    report["good"] = resolve(repo, good)
    report["head"] = resolve(repo, head)

    if report["good"] is None:
        report["verdict"] = "unanchored"
        report["advice"].append(
            f"anchor {good!r} does not resolve: the only way to prove what was "
            "lost is a ref pinned before the sync — fetch the tag, or compare "
            "against the anchor tag's tree (`git ls-tree -r <anchor>`) — see "
            "UPSTREAM-SYNC-RULES.md")
        return report
    if report["head"] is None:
        report["verdict"] = "unanchored"
        report["advice"].append(
            f"head {head!r} does not resolve; `git fetch origin` and retry "
            "(try --head origin/concedo)")
        return report

    report["good_is_ancestor"] = is_ancestor(repo, report["good"], report["head"])
    _, ahead = _git(repo, "rev-list", "--count", f"{good}..{head}")
    _, behind = _git(repo, "rev-list", "--count", f"{head}..{good}")
    report["ahead"], report["behind"] = int(ahead or 0), int(behind or 0)

    if upstream and resolve(repo, upstream):
        report["head_equals_upstream"] = resolve(repo, upstream) == report["head"]

    changes = tree_diff(repo, report["good"], report["head"])
    report.update(changes)
    report["lost"] = sorted(changes["deleted"])

    if not report["good_is_ancestor"]:
        report["verdict"] = "reset"
        report["advice"].append(
            f"the anchor is not an ancestor of {head}: the branch was "
            "force-reset, so the commits are only in the tag / backup branch")
        report["advice"].append(
            f"{len(report['lost'])} path(s) from the anchor are gone from {head}; "
            "restore them from the anchor tag — but only after confirming upstream "
            "did not delete them itself (see UPSTREAM-SYNC-RULES.md)")
        return report

    if not report["lost"]:
        report["verdict"] = "intact"
        report["advice"].append(
            "anchor is an ancestor and no path was lost: the sync merged "
            "cleanly, nothing to repair")
        if report["modified"]:
            report["advice"].append(
                f"{len(report['modified'])} modified path(s) differ from the "
                "anchor — read those before trusting the merge")
        return report

    report["verdict"] = "partial"
    report["advice"].append(
        f"the commits survived but {len(report['lost'])} path(s) from the anchor "
        "are missing from the branch — most likely a conflict resolved with "
        "'--theirs', or files deleted while cleaning up")
    report["advice"].append(
        "restore just those paths: `git checkout %s -- <path>` for each one, "
        "then re-run the gates" % good)
    return report


def _print(report: dict, limit: int) -> int:
    print(f"repo: {report['repo']}")
    print(f"anchor: {report['good_ref']} "
          f"({(report['good'] or 'missing')[:12]})")
    print(f"head:   {report['head_ref']} "
          f"({(report['head'] or 'missing')[:12]})")
    if report["good_is_ancestor"] is not None:
        print(f"anchor is ancestor of head: "
              f"{'yes' if report['good_is_ancestor'] else 'NO'}")
        print(f"divergence: head {report['ahead']} ahead / "
              f"{report['behind']} behind the anchor")
        print(f"anchor -> head: {len(report['added'])} added, "
              f"{len(report['modified'])} modified, "
              f"{len(report['deleted'])} deleted")
    if report["head_equals_upstream"] is not None:
        print(f"head equals upstream ref: "
              f"{'YES — reset to upstream' if report['head_equals_upstream'] else 'no'}")
    print(f"verdict: {report['verdict'].upper()}")
    for line in report["advice"]:
        print(f"  - {line}")
    lost = report["lost"]
    if lost:
        print(f"  lost paths ({len(lost)}):")
        for path in lost[:limit]:
            print(f"    {path}")
        if len(lost) > limit:
            print(f"    … and {len(lost) - limit} more (raise --max to see them)")
    return EXIT[report["verdict"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path("."),
                        help="git repository to inspect (default: .)")
    parser.add_argument("--good", required=True,
                        help="ref pinned before the sync, e.g. pre-sync-2026-12-27")
    parser.add_argument("--head", default="HEAD",
                        help="ref that the sync may have damaged (default: %(default)s)")
    parser.add_argument("--upstream", default=None,
                        help="optional upstream ref, to test whether head was "
                             "reset to exactly upstream")
    parser.add_argument("--max", type=int, default=20,
                        help="how many lost paths to list (default: 20)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable report")
    args = parser.parse_args(argv)

    repo = args.repo.expanduser().resolve()
    if not (repo / ".git").exists():
        code, _ = _git(repo, "rev-parse", "--git-dir")
        if code != 0:
            print(f"error: {repo} is not a git repository", file=sys.stderr)
            return 3

    report = analyse(repo, args.good, args.head, args.upstream)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print(report, args.max)
    return EXIT[report["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
