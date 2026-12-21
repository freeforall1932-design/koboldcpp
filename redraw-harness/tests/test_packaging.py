"""Packaging metadata consistency (BACKLOG B-5): pyproject, requirements,
version triple, and console entry points must agree — a drift here breaks
``pip install .`` or ships a mismatched version, so it is asserted."""

from __future__ import annotations

import inspect
import tomllib
import unittest
from pathlib import Path

import redraw_harness
from redraw_harness import cli, server

PROJECT = Path(__file__).resolve().parents[1]


class TestPackaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = tomllib.loads(
            (PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
        cls.project = cls.meta["project"]

    def test_versions_agree_everywhere(self):
        self.assertEqual(self.project["version"], redraw_harness.__version__)
        self.assertEqual(server.VERSION, redraw_harness.__version__)

    def test_dependencies_match_requirements_txt(self):
        required = [
            line.strip()
            for line in (PROJECT / "requirements.txt").read_text(
                encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(self.project["dependencies"], required)

    def test_pillow_only_runtime(self):
        # Decision D-1: no numpy, no inference stacks — just Pillow.
        deps = [d.split("==")[0].split(">=")[0].split("<=")[0].lower()
                for d in self.project["dependencies"]]
        self.assertEqual(deps, ["pillow"])

    def test_entry_points_resolve_to_main_functions(self):
        scripts = self.project.get("scripts", {})
        self.assertEqual(scripts, {
            "redraw": "redraw_harness.cli:main",
            "redraw-slot": "redraw_harness.server:main",
            "redraw-review": "redraw_harness.app:main",
        })
        import redraw_harness.app as app
        modules = {"redraw_harness.cli": cli,
                   "redraw_harness.server": server,
                   "redraw_harness.app": app}
        for target in scripts.values():
            module_name, attr = target.split(":")
            func = getattr(modules[module_name], attr)
            self.assertTrue(callable(func))
            params = inspect.signature(func).parameters
            self.assertIn("argv", params)  # main(argv) → int exit code

    def test_review_html_is_packaged(self):
        # The app serves review.html from the installed package — if the
        # package-data declaration drifts, `pip install .` ships a broken
        # app, so assert the declaration and the file both exist.
        package_data = self.meta.get("tool", {}).get("setuptools", {}) \
            .get("package-data", {})
        self.assertIn("redraw_harness", package_data)
        self.assertIn("review.html", package_data["redraw_harness"])
        html = (PROJECT / "redraw_harness" / "review.html")
        self.assertTrue(html.is_file())
        body = html.read_text(encoding="utf-8")
        for marker in ("redraw review", "/api/state", "/api/mask/op",
                       "auto-mask", "run all"):
            self.assertIn(marker, body)

    def test_requires_python_covers_tomllib(self):
        # tests/test_packaging.py imports tomllib → floor is 3.11.
        self.assertEqual(self.project["requires-python"], ">=3.11")


if __name__ == "__main__":
    unittest.main()
