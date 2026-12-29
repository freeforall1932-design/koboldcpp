#!/usr/bin/env python3
"""Keep the Colab launcher honest about what it downloads.

Colab cells fetch packages from `raw.githubusercontent.com` one file at a time, from a
hardcoded list. Add a module to a package and the notebook breaks at import time, far
from the change that caused it — and nothing in the test suite notices, because the
packages themselves are fine.

This checks every such list against the package on disk:

    PKG_FILES = ['cli.py', ...]   must equal   the package's .py/.html/.css/.js files

The sorter cell asks the GitHub contents API for every module instead of keeping a list,
with a small fallback list for when the API is rate-limited; that fallback is checked too.

The launch cell's preset dropdown is checked the same way: every `(Library)` preset must have a
branch that actually sets a model, an mmproj and a context size, every branch must be selectable,
every preset must be documented in `library-app/MODEL.md`, and the **first** entry — the default a
fresh session loads — must be one of them. A renamed preset that survives in one of those four
places is how "pick Library Sort" turns into a server with no image input.

Run: python tools/check_colab_packages.py
Exit code 1 lists every mismatch.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "colab.ipynb"

# notebook folder name -> (package directory, module directory, how the cell lists it)
PACKAGES = (
    ("manga-picture-upscale", "manga_picture_upscale"),
    ("redraw-harness", "redraw_harness"),
    ("video-enhancer", "video_enhancer"),
)
ASSET_SUFFIXES = (".py", ".html", ".css", ".js")


def notebook_cells():
    with open(NOTEBOOK, encoding="utf-8") as handle:
        return json.load(handle).get("cells") or []


def listed_files(source: str, names: tuple[str, ...]) -> list[str] | None:
    pattern = r"(?:%s)\s*=\s*(\[[^\]]*\])" % "|".join(names)
    found = re.search(pattern, source, re.S)
    if not found:
        return None
    return re.findall(r"['\"]([^'\"]+)['\"]", found.group(1))


def package_files(directory: str, module: str) -> list[str]:
    base = ROOT / directory / module
    if not base.is_dir():
        return []
    return sorted(path.name for path in base.iterdir()
                  if path.is_file() and path.suffix in ASSET_SUFFIXES)


def preset_names(source: str) -> list[str]:
    """The dropdown's options, from `Template = "..." # @param ["a", "b", ...]`."""
    found = re.search(r"Template\s*=\s*\"[^\"]*\"\s*#\s*@param\s*\[([^\]]*)\]", source)
    if not found:
        return []
    return re.findall(r'"([^"]+)"', found.group(1))


def preset_default(source: str) -> str:
    """The preset the cell loads if nobody touches the dropdown: `Template = "X" # @param [...]`."""
    found = re.search(r"Template\s*=\s*\"([^\"]+)\"\s*#\s*@param", source)
    return found.group(1) if found else ""


def preset_branches(source: str) -> dict[str, str]:
    """`if Template == "X":` -> the body of that branch (up to the next branch)."""
    starts = [match for match in re.finditer(r'if Template == "([^"]+)":', source)]
    bodies = {}
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(source)
        bodies[match.group(1)] = source[match.start():end]
    return bodies


def check_presets(cells: list[dict], problems: list[str]) -> tuple[int, str]:
    """Every `(Library)` preset: selectable, complete, documented. Returns (how many, default)."""
    launch = [c for c in cells
              if c.get("cell_type") == "code"
              and "Template == " in "".join(c.get("source") or [])
              and "@param" in "".join(c.get("source") or [])]
    if not launch:
        problems.append("the launch cell with the Template dropdown is gone — preset check skipped")
        return 0, ""
    source = "".join(launch[0].get("source") or [])
    options = preset_names(source)
    branches = preset_branches(source)
    model_doc = ROOT / "library-app" / "MODEL.md"
    documented = model_doc.read_text(encoding="utf-8") if model_doc.is_file() else ""
    library_presets = [name for name in options if "(Library)" in name]
    if not library_presets:
        problems.append("the dropdown has no (Library) preset any more — the library apps have"
                        " nothing to load")
        return 0, ""
    # The assigned value is what a fresh session loads without touching anything, and this fork
    # exists for the library jobs: a general-chat model there means every first run is a wrong run.
    default = preset_default(source)
    if default not in library_presets:
        problems.append(f"the default preset {default!r} is not a (Library) preset — a fresh Colab"
                        " session press-plays whatever `Template` is set to")
    for name in library_presets:
        body = branches.get(name)
        if body is None:
            problems.append(f"preset {name!r} is in the dropdown but has no `if Template ==` branch"
                            " — selecting it loads nothing")
            continue
        for field, why in (("Model =", "no model URL"),
                           ("CustomMmproj =", "no mmproj, so there is no image input"),
                           ("CustomCtxSize =", "no context size, so the preset silently takes"
                                               " the notebook default")):
            if field not in body:
                problems.append(f"preset {name!r} sets {why}")
        if name not in documented:
            problems.append(f"preset {name!r} is not mentioned in library-app/MODEL.md — the docs"
                            " and the notebook disagree about what to pick")
    for name in branches:
        if name not in options:
            problems.append(f"there is a branch for {name!r} that the dropdown never offers"
                            " — dead preset, or a renamed option")
    return len(library_presets), default


def main() -> int:
    cells = notebook_cells()
    problems: list[str] = []
    checked = 0
    for index, cell in enumerate(cells):
        if cell.get("cell_type") != "code":
            continue
        source = "".join(cell.get("source") or [])
        if "PKG_FILES" not in source:
            continue
        for folder, module in PACKAGES:
            if folder not in source:
                continue
            listed = listed_files(source, ("PKG_FILES",))
            if listed is None:
                continue
            actual = package_files(folder, module)
            checked += 1
            missing = sorted(set(actual) - set(listed))
            stale = sorted(set(listed) - set(actual))
            if missing:
                problems.append(
                    f"cell {index} ({folder}): the notebook never downloads {', '.join(missing)}"
                    " — add them to PKG_FILES or the slot will fail at import")
            if stale:
                problems.append(
                    f"cell {index} ({folder}): PKG_FILES lists {', '.join(stale)}, which no longer"
                    " exist — the download will 404")
    # The sorter cell uses the contents API but keeps a fallback list for rate limits.
    sorter_cells = [c for c in cells
                    if c.get("cell_type") == "code"
                    and "sorter.py serve" in "".join(c.get("source") or [])]
    for cell in sorter_cells:
        source = "".join(cell.get("source") or [])
        fallback = listed_files(source, ("FALLBACK_FILES", "SORTER_FILES")) or []
        checked += 1
        base = ROOT / "library-app"
        # paths in the list are relative to library-app/ (the page lives in web/)
        missing = sorted(name for name in fallback if not (base / name).is_file())
        if missing:
            problems.append(
                "the sorter Colab cell downloads files that do not exist under library-app/: "
                + ", ".join(missing))
        # the slot cannot start without these, whatever the contents API returns
        required = [name for name in ("sorter.py", "librarian.py", "web/review.html")
                    if (base / name).is_file()]
        # ...including the leaf modules behind the facade: they travel as paths
        required += sorted(f"library_sorter/{path.name}"
                           for path in (base / "library_sorter").glob("*.py"))
        absent = [name for name in required if name not in fallback]
        if absent:
            problems.append(
                "the sorter Colab cell's fallback list is missing "
                + ", ".join(absent) + " — a rate-limited run would serve a broken slot")
    presets, default_preset = check_presets(cells, problems)
    if not checked:
        print("check_colab_packages: no download lists found — did the notebook change shape?")
        return 1
    if problems:
        print("check_colab_packages: the notebook and the packages disagree")
        for problem in problems:
            print("  - " + problem)
        return 1
    print(f"check_colab_packages: {checked} download list(s) match the packages, "
          f"{presets} library preset(s) complete and documented "
          f"(default: {default_preset})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
