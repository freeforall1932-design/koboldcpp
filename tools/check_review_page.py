#!/usr/bin/env python3
"""Structural checks for the two-pane review page.

`library-app/web/review.html` is the slot's UI: ~750 lines of markup, CSS and hand-written
JavaScript with no build step and no framework. Nothing type-checks it, so this script is
the cheap substitute:

  * the document is complete (doctype, single ``<script>``, closing tag),
  * every id the script reaches for exists in the markup,
  * no token is baked into the page,
  * the script block parses — via ``node --check`` when Node is available, and skipped
    (with a note) when it is not, so the check still means something on a bare runner.

Run: python tools/check_review_page.py
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "library-app" / "web" / "review.html"

# ids the script looks up with $("..."): a missing one is a broken page, not a style nit
REQUIRED_IDS = (
    "mode", "out", "rules", "backup", "token", "load",
    "keep", "next", "reject", "defaults", "recheck", "finish",
    "pending", "pendingCount", "filter", "all", "none",
    "chips", "stagedGroups", "stagedCount", "unstaged",
    "history", "historyCount", "historyBox", "onreject", "rejectMode",
    "status", "progress", "progressText",
)


def main() -> int:
    if not PAGE.is_file():
        print(f"check_review_page: {PAGE} is missing")
        return 1
    html = PAGE.read_text(encoding="utf-8")
    problems: list[str] = []

    if not html.lstrip().lower().startswith("<!doctype html>"):
        problems.append("the page does not start with <!doctype html>")
    if not html.rstrip().endswith("</html>"):
        problems.append("the page does not end with </html>")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    if len(scripts) != 1:
        problems.append(f"expected exactly one <script> block, found {len(scripts)}")
    for element_id in REQUIRED_IDS:
        if f'id="{element_id}"' not in html:
            problems.append(f'missing element id="{element_id}"')
    # a token must never be baked into a page that is served without authentication
    if re.search(r"X-Library-Sorter-Token['\"]?\s*[:=]\s*['\"][^'\"]+['\"]", html):
        problems.append("a literal token value is baked into the page")
    used = set(re.findall(r'\$\("([a-zA-Z0-9_]+)"\)', html))
    unknown = sorted(name for name in used if f'id="{name}"' not in html)
    if unknown:
        problems.append("the script looks up ids the markup does not define: "
                        + ", ".join(unknown))

    node = shutil.which("node")
    if scripts and node:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as handle:
            handle.write(scripts[0])
            script_path = handle.name
        try:
            result = subprocess.run([node, "--check", script_path],
                                    capture_output=True, text=True)
            if result.returncode != 0:
                problems.append("node --check rejected the script: "
                                + (result.stderr.strip().splitlines() or ["?"])[0])
        finally:
            Path(script_path).unlink(missing_ok=True)
    elif scripts:
        print("check_review_page: node not installed — script syntax not checked")

    if problems:
        print("check_review_page: the review page has problems")
        for problem in problems:
            print("  - " + problem)
        return 1
    print(f"check_review_page: {PAGE.name} ok ({len(html)} bytes, "
          f"{len(REQUIRED_IDS)} ids, {len(scripts)} script block)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
