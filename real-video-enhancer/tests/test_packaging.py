"""Packaging metadata consistency: pyproject, requirements, versions
and console entry points must agree — a drift here breaks
``pip install .`` or ships a mismatched version."""

from __future__ import annotations

import inspect
import os
import sys
import tomllib
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import real_video_enhancer  # noqa: E402
from real_video_enhancer import cli, server  # noqa: E402

PROJECT = Path(__file__).resolve().parents[1]


class TestPackaging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = tomllib.loads(
            (PROJECT / "pyproject.toml").read_text(encoding="utf-8"))
        cls.project = cls.meta["project"]

    def test_versions_agree_everywhere(self):
        self.assertEqual(self.project["version"], real_video_enhancer.__version__)
        self.assertEqual(server.VERSION, real_video_enhancer.__version__)

    def test_stdlib_only_runtime(self):
        # Decision: no runtime dependencies. FFmpeg is an external
        # binary; requirements.txt carries comments only.
        self.assertEqual(self.project["dependencies"], [])
        required = [
            line.strip()
            for line in (PROJECT / "requirements.txt").read_text(
                encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(required, [])

    def test_entry_points_resolve_to_main_functions(self):
        scripts = self.project.get("scripts", {})
        self.assertEqual(scripts, {
            "video-enhancer": "real_video_enhancer.cli:main",
            "video-enhancer-slot": "real_video_enhancer.server:main",
        })
        modules = {"real_video_enhancer.cli": cli,
                   "real_video_enhancer.server": server}
        for target in scripts.values():
            module_name, attr = target.split(":")
            func = getattr(modules[module_name], attr)
            self.assertTrue(callable(func))
            params = inspect.signature(func).parameters
            self.assertIn("argv", params)  # main(argv) -> int exit code

    def test_slot_port_is_the_next_in_sequence(self):
        # manga-translator 5002, redraw 5010 → this slot takes 5011.
        import json

        example = json.loads((PROJECT / "config.example.json").read_text(
            encoding="utf-8"))
        self.assertEqual(example["slot"]["port"], 5011)

    def test_requires_python_covers_tomllib(self):
        self.assertEqual(self.project["requires-python"], ">=3.11")


if __name__ == "__main__":
    unittest.main()
