#!/usr/bin/env python3
"""Structural checks for the slot's pages.

`library-app/web/review.html` is the slot's UI: ~750 lines of markup, CSS and hand-written
JavaScript with no build step and no framework. `library-app/web/start.html` is the same kind of
file — the navigation page (`/start`) that links the doctor, the pane, the worksheet and the docs.
Nothing type-checks either one, so this script is the cheap substitute:

  * each document is complete (doctype, single ``<script>``, closing tag),
  * every id the script reaches for exists in the markup,
  * no token is baked into the page,
  * the script block parses — via ``node --check`` when Node is available, and skipped
    (with a note) when it is not, so the check still means something on a bare runner,
  * the start page actually links the tools it exists to link.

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
START = ROOT / "library-app" / "web" / "start.html"

# ids start.html's script reaches for
START_IDS = ("doctor-refresh", "doctor-stamp", "doctor-rows", "review-link")

# ids the script looks up with $("..."): a missing one is a broken page, not a style nit
REQUIRED_IDS = (
    "mode", "out", "rules", "backup", "token", "load",
    "keep", "next", "reject", "defaults", "recheck", "finish",
    "pending", "pendingCount", "filter", "all", "none",
    "chips", "stagedGroups", "stagedCount", "unstaged",
    "history", "historyCount", "historyBox", "onreject", "rejectMode",
    "status", "progress", "progressText",
)


def check_page(path: Path, required_ids, label: str) -> list[str]:
    """The rules that apply to every hand-written page in web/."""
    html = path.read_text(encoding="utf-8")
    problems: list[str] = []

    if not html.lstrip().lower().startswith("<!doctype html>"):
        problems.append("the page does not start with <!doctype html>")
    if not html.rstrip().endswith("</html>"):
        problems.append("the page does not end with </html>")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    if len(scripts) != 1:
        problems.append(f"expected exactly one <script> block, found {len(scripts)}")
    for element_id in required_ids:
        if f'id="{element_id}"' not in html:
            problems.append(f'missing element id="{element_id}"')
    # a token must never be baked into a page that is served without authentication
    if re.search(r"X-Library-Sorter-Token['\"]?\s*[:=]\s*['\"][^'\"]+['\"]", html):
        problems.append("a literal token value is baked into the page")
    used = set(re.findall(r'\$\("([a-zA-Z0-9_]+)"\)', html))
    used |= set(re.findall(r'getElementById\("([a-zA-Z0-9_]+)"\)', html))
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
        print(f"check_review_page: node not installed — {label} script syntax not checked")
    return problems


# the start page is the map: these links are the contract with nh-dw
START_LINKS = ("/api/doctor", "/review", "/docs/README.md", "phase0_report.py", "demo_run.py")


def main() -> int:
    for path in (PAGE, START):
        if not path.is_file():
            print(f"check_review_page: {path} is missing")
            return 1

    problems = ["review.html: " + item for item in check_page(PAGE, REQUIRED_IDS, "review")]
    start_problems = check_page(START, START_IDS, "start")
    start_html = START.read_text(encoding="utf-8")
    for needle in START_LINKS:
        if needle not in start_html:
            start_problems.append(f"the start page does not link {needle}")
    problems += ["start.html: " + item for item in start_problems]

    if problems:
        print("check_review_page: the pages have problems")
        for problem in problems:
            print("  - " + problem)
        return 1
    print(f"check_review_page: {PAGE.name} ok ({PAGE.stat().st_size} bytes, "
          f"{len(REQUIRED_IDS)} ids); {START.name} ok ({START.stat().st_size} bytes, "
          f"{len(START_IDS)} ids)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
