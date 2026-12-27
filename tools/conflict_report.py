#!/usr/bin/env python3
"""Summarise a conflicted-merge index dump into something actionable.

During an upstream sync, ``git ls-files -u`` (or the report a merge tool
exports) lists every conflicted path once per stage:

    <mode> <object> 1<TAB><path>     merge base
    <mode> <object> 2<TAB><path>     ours   (your branch)
    <mode> <object> 3<TAB><path>     theirs (the branch being merged in)

781 rows of that is hard to read, and the question that actually matters is
"which of these are mine to fix, and which are just upstream churn?"  This
tool answers that, and calls out the paths that belong to the video /
still-image split so a restructure conflict is never mistaken for core noise.

Usage
-----
    python3 tools/conflict_report.py conflict-report.txt
    python3 tools/conflict_report.py conflict-report.txt --mine
    python3 tools/conflict_report.py conflict-report.txt --area video-enhancer
    python3 tools/conflict_report.py conflict-report.txt --json

The parser accepts the raw listing and the unified-diff-wrapped variant
(each line prefixed with ``+``), which is how these reports usually arrive
when they are attached to a patch or pasted into an issue.

Exit status: 0 when the dump parsed and contained conflicts, 1 when it
contained no recognisable conflict rows (so a wrong file is obvious).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

#: ``<mode> <object> <stage>\t<path>``, optionally diff-prefixed with ``+``.
_ROW = re.compile(r"^\+?([0-7]{6}) ([0-9a-fA-F]{7,64}) ([123])\t(.+?)\s*$")

_STAGE_MEANING = {
    1: "merge base",
    2: "ours (this branch)",
    3: "theirs (merged-in branch)",
}

#: Areas of this repository, in display order. The first match wins, so the
#: feature packages are listed before the generic core fallback.
_AREAS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("video package (video-enhancer/)",
     ("video-enhancer/", "real-video-enhancer/")),
    ("picture/manga package",
     ("manga-picture-upscale/", "manga-upscale/", "manga-translator/")),
    ("twin contract",
     ("tools/twin_sync.py", "tests/test_twin_sync.py",
      ".github/workflows/twin-sync.yml", "video-enhancer/TWIN.md",
      "video-enhancer/twin_features.json", "manga-picture-upscale/TWIN.md",
      "manga-picture-upscale/twin_features.json")),
    ("notebook (colab.ipynb)", ("colab.ipynb",)),
    ("agent / library", ("kcpp_agent.py", "library-app/")),
    ("other CI", (".github/workflows/",)),
    ("split deliverable", ("split/",)),
)


def _area_for(path: str) -> str:
    for label, prefixes in _AREAS:
        if any(path == prefix or path.startswith(prefix) for prefix in prefixes):
            return label
    return "core upstream"


def parse(text: str) -> dict[str, set[int]]:
    """Map every conflicted path to the set of stages present."""
    conflicts: dict[str, set[int]] = {}
    for line in text.splitlines():
        match = _ROW.match(line)
        if not match:
            continue
        _mode, _object, stage, path = match.groups()
        conflicts.setdefault(path, set()).add(int(stage))
    return conflicts


def classify(stages: set[int]) -> str:
    """Human label for one path's conflict shape."""
    if {2, 3} <= stages:
        return "both modified"
    if 2 in stages and 3 not in stages:
        return "modified here, removed upstream"
    if 3 in stages and 2 not in stages:
        return "removed here, modified upstream"
    return "unusual stage set"


def summarise(conflicts: dict[str, set[int]]) -> dict:
    by_area: dict[str, list[str]] = {}
    by_shape: dict[str, int] = {}
    for path in sorted(conflicts):
        shape = classify(conflicts[path])
        by_shape[shape] = by_shape.get(shape, 0) + 1
        by_area.setdefault(_area_for(path), []).append(path)
    return {
        "paths": len(conflicts),
        "by_shape": dict(sorted(by_shape.items())),
        "by_area": {area: len(paths) for area, paths in
                    sorted(by_area.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
        "areas": {area: paths for area, paths in
                  sorted(by_area.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
    }


def _report(conflicts: dict[str, set[int]], *, mine: bool, area: str | None,
            source: str) -> int:
    summary = summarise(conflicts)
    print(f"conflict dump: {source}")
    print(f"paths in conflict: {summary['paths']}")
    for shape, count in summary["by_shape"].items():
        print(f"  {shape:<34} {count:>5}")
    print("\nby area")
    for label, count in summary["by_area"].items():
        print(f"  {label:<32} {count:>5}")

    selected: dict[str, set[int]] = {}
    for label, paths in summary["areas"].items():
        if mine and label == "core upstream":
            continue
        if area and area not in label and not any(area in p for p in paths):
            continue
        for path in paths:
            selected[path] = conflicts[path]
    if area and not selected:
        print(f"\nno conflicted path matches --area {area!r}")
    elif selected:
        print("\nneeds a decision (non-core areas)"
              if mine and not area else "\npaths to resolve")
        for path in sorted(selected):
            print(f"  {classify(selected[path]):<34} {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path,
                        help="git ls-files -u output (raw or diff-wrapped)")
    parser.add_argument("--mine", action="store_true",
                        help="only list paths outside core upstream")
    parser.add_argument("--area", default=None,
                        help="only paths whose area or path contains this")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable summary")
    args = parser.parse_args(argv)

    try:
        text = args.report.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    conflicts = parse(text)
    if not conflicts:
        print(f"error: no conflict rows found in {args.report} "
              "(expected '<mode> <object> <stage>\\t<path>')", file=sys.stderr)
        return 1

    if args.json:
        summary = summarise(conflicts)
        summary["shapes"] = {path: classify(stages)
                             for path, stages in sorted(conflicts.items())}
        print(json.dumps(summary, indent=2))
        return 0
    return _report(conflicts, mine=args.mine, area=args.area,
                   source=str(args.report))


if __name__ == "__main__":
    raise SystemExit(main())
