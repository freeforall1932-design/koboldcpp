#!/usr/bin/env python3
"""Unit tests for the repo gate scripts (F8) plus the cloudflared pin (F11).

CI ran tools/check_colab_packages.py and tools/check_review_page.py as
pass/fail steps, but nothing tested the scripts themselves: a parser
regression (listed_files quietly returning None, a preset regex missing
a renamed branch) would turn a gate vacuous instead of red. These tests
pin the pure helpers on synthetic inputs, keep main() == 0 as a positive
control on the real repo, and run negative controls against tampered
inputs so a broken gate cannot pass silently.

The cloudflared assertions pin the notebook supply chain: every slot
cell must download the same pinned version and verify the same SHA256 —
a `releases/latest` URL or a drifted hash in any one cell fails here.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


colab = _load("check_colab_packages_gate", "check_colab_packages.py")
review = _load("check_review_page_gate", "check_review_page.py")


def _run_main(module) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = module.main()
    return code, out.getvalue()


class ColabPackagesHelpersTests(unittest.TestCase):
    def test_listed_files_extracts_the_literal_list(self):
        source = "PKG_FILES = ['cli.py', \"server.py\", 'ui.html']\n"
        self.assertEqual(colab.listed_files(source, ("PKG_FILES",)),
                         ["cli.py", "server.py", "ui.html"])

    def test_listed_files_fallback_names(self):
        source = "FALLBACK_FILES = ['sorter.py']\n"
        self.assertEqual(
            colab.listed_files(source, ("FALLBACK_FILES", "SORTER_FILES")),
            ["sorter.py"])

    def test_listed_files_absent_returns_none(self):
        self.assertIsNone(colab.listed_files("x = 1\n", ("PKG_FILES",)))

    def test_package_files_are_sorted_assets(self):
        for folder, module_dir in colab.PACKAGES:
            files = colab.package_files(folder, module_dir)
            self.assertTrue(files, folder)
            self.assertEqual(files, sorted(files))
            self.assertTrue(all(name.endswith(colab.ASSET_SUFFIXES)
                                for name in files))

    def test_package_files_unknown_folder_is_empty(self):
        self.assertEqual(colab.package_files("nope", "nope"), [])

    def test_preset_parsers_on_synthetic_source(self):
        source = ('Template = "Lib A (Library)" # @param '
                  '["Lib A (Library)", "Gen"]\n'
                  'if Template == "Lib A (Library)":\n    Model = "x"\n')
        self.assertEqual(colab.preset_names(source),
                         ["Lib A (Library)", "Gen"])
        self.assertEqual(colab.preset_default(source), "Lib A (Library)")
        branches = colab.preset_branches(source)
        self.assertIn("Lib A (Library)", branches)
        self.assertIn("Model =", branches["Lib A (Library)"])


class ColabPackagesGateTests(unittest.TestCase):
    def test_real_notebook_passes(self):
        code, out = _run_main(colab)
        self.assertEqual(code, 0, out)

    def test_real_presets_are_complete_and_documented(self):
        problems: list[str] = []
        count, default = colab.check_presets(colab.notebook_cells(), problems)
        self.assertEqual(problems, [])
        self.assertGreaterEqual(count, 2)
        self.assertTrue(default.endswith("(Library)"), default)

    def test_incomplete_preset_branch_is_flagged(self):
        source = ('Template = "Lib Z (Library)" # @param ["Lib Z (Library)"]\n'
                  'if Template == "Lib Z (Library)":\n    Model = "x"\n')
        cells = [{"cell_type": "code", "source": source.splitlines(keepends=True)}]
        problems: list[str] = []
        colab.check_presets(cells, problems)
        joined = "\n".join(problems)
        self.assertIn("mmproj", joined)
        self.assertIn("context size", joined)

    def test_tampered_download_list_fails_the_gate(self):
        tamper = ("PKG_FILES = ['./__init__.py', 'bogus.py']\n"
                  "# redraw-harness slot\n")
        notebook = {"cells": [{"cell_type": "code",
                               "source": tamper.splitlines(keepends=True)}]}
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "colab.ipynb"
            bad.write_text(json.dumps(notebook), encoding="utf-8")
            original = colab.NOTEBOOK
            colab.NOTEBOOK = bad
            try:
                code, out = _run_main(colab)
            finally:
                colab.NOTEBOOK = original
        self.assertEqual(code, 1)
        self.assertIn("bogus.py", out)


class ReviewPageGateTests(unittest.TestCase):
    def _page(self, directory: Path, body: str) -> Path:
        path = directory / "page.html"
        path.write_text(body, encoding="utf-8")
        return path

    def _valid_page(self) -> str:
        return ("<!doctype html>\n<html><head><title>t</title></head><body>"
                '<div id="a"></div>'
                '<script>const el = $("a");</script>'
                "</body></html>\n")

    def test_minimal_valid_page_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._page(Path(tmp), self._valid_page())
            self.assertEqual(review.check_page(path, ("a",), "t"), [])

    def test_missing_doctype_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = self._valid_page().replace("<!doctype html>\n", "")
            path = self._page(Path(tmp), body)
            problems = review.check_page(path, ("a",), "t")
        self.assertTrue(any("doctype" in p for p in problems), problems)

    def test_two_script_blocks_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = self._valid_page().replace(
                "</script>", '</script><script>const b = 1;</script>')
            path = self._page(Path(tmp), body)
            problems = review.check_page(path, ("a",), "t")
        self.assertTrue(any("exactly one <script>" in p for p in problems),
                        problems)

    def test_missing_required_id_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._page(Path(tmp), self._valid_page())
            problems = review.check_page(path, ("a", "missing"), "t")
        self.assertTrue(any('id="missing"' in p for p in problems), problems)

    def test_unknown_script_id_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = self._valid_page().replace('$("a")', '$("ghost")')
            path = self._page(Path(tmp), body)
            problems = review.check_page(path, ("a",), "t")
        self.assertTrue(any("ghost" in p for p in problems), problems)

    def test_baked_in_token_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = self._valid_page().replace(
                "</script>",
                "const h = {'X-Library-Sorter-Token': 's3cret'};</script>")
            path = self._page(Path(tmp), body)
            problems = review.check_page(path, ("a",), "t")
        self.assertTrue(any("token" in p for p in problems), problems)

    @unittest.skipUnless(shutil.which("node"), "node --check needs Node")
    def test_broken_script_syntax_flagged_by_node(self):
        with tempfile.TemporaryDirectory() as tmp:
            body = self._valid_page().replace('const el = $("a");', "const = ;")
            path = self._page(Path(tmp), body)
            problems = review.check_page(path, ("a",), "t")
        self.assertTrue(any("node --check" in p for p in problems), problems)

    def test_real_pages_pass_the_gate(self):
        code, out = _run_main(review)
        self.assertEqual(code, 0, out)


class NotebookCorsParamTests(unittest.TestCase):
    """K2: every cell that launches a server which accepts --cors-origin
    must expose the CorsOrigins param and actually wire it — a param that
    exists but is never passed (or passed to a server that rejects it)
    would silently do nothing for the extension."""

    # launch-needle -> label; the core cell launches the KoboldCpp binary
    NEEDLES = {
        'cmd = ["./koboldcpp_linux"]': "core KoboldCpp launch cell",
        '"/content/webui.py"': "translator/librarian cell",
        '"-m", "redraw_harness.server"': "redraw cell",
        '"-m", "video_enhancer.server"': "video cell",
        '"-m", "manga_picture_upscale.server"': "manga cell",
        '"sorter.py", "serve"': "sorter cell",
    }

    def test_every_launch_cell_exposes_and_wires_cors_origins(self):
        sources = ["".join(cell.get("source") or [])
                   for cell in colab.notebook_cells()
                   if cell.get("cell_type") == "code"]
        for needle, label in self.NEEDLES.items():
            with self.subTest(cell=label):
                matching = [s for s in sources if needle in s]
                self.assertTrue(matching, f"no code cell launches {label}")
                for source in matching:
                    self.assertRegex(
                        source, r'CorsOrigins\s*=\s*""\s*#\s*@param',
                        f"{label}: no CorsOrigins param")
                    self.assertIn("--cors-origin", source,
                                  f"{label}: CorsOrigins never wired")


class CloudflaredPinTests(unittest.TestCase):
    """F11: no slot cell may download cloudflared from releases/latest,
    and every pinned copy must agree on version + SHA256."""

    def _code_sources(self) -> list[str]:
        cells = colab.notebook_cells()
        return ["".join(cell.get("source") or [])
                for cell in cells if cell.get("cell_type") == "code"]

    def test_no_latest_cloudflared_download(self):
        for source in self._code_sources():
            self.assertNotIn("releases/latest/download/cloudflared", source)

    def test_pinned_version_and_sha_agree_everywhere(self):
        versions = set()
        shas = set()
        downloads = 0
        for source in self._code_sources():
            versions.update(re.findall(r'CF_VERSION\s*=\s*"([^"]+)"', source))
            shas.update(re.findall(r'CF_SHA256\s*=\s*"([0-9a-f]{64})"', source))
            downloads += source.count("releases/download/{CF_VERSION}")
            if "CF_SHA256" in source:
                self.assertIn("hashlib.sha256", source)
        self.assertEqual(downloads, 5)
        self.assertEqual(len(versions), 1, versions)
        self.assertEqual(len(shas), 1, shas)
        version = versions.pop()
        self.assertRegex(version, r"^\d{4}\.\d+\.\d+$")
        self.assertEqual(len(hashlib.sha256(b"").hexdigest()), 64)


if __name__ == "__main__":
    unittest.main()
