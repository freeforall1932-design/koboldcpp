
"""Packaging and folder-independence checks."""
from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class TestPackaging(unittest.TestCase):
    def test_console_scripts_and_stdlib_runtime_metadata(self):
        import tomllib
        with (ROOT / "pyproject.toml").open("rb") as handle:
            project = tomllib.load(handle)
        self.assertEqual(project["project"]["dependencies"], [])
        self.assertEqual(project["project"]["scripts"]["manga-picture-upscale"],
                         "manga_picture_upscale.cli:main")
        self.assertEqual(project["project"]["scripts"]["manga-picture-upscale-slot"],
                         "manga_picture_upscale.server:main")

    def test_no_runtime_import_of_video_package(self):
        for path in (ROOT / "manga_picture_upscale").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    self.assertFalse(name == "video_enhancer"
                                     or name.startswith("video_enhancer."),
                                     f"{path}: unexpected video import {name}")

    def test_no_weights_are_bundled(self):
        suffixes = {".pth", ".pkl", ".pt", ".onnx", ".safetensors"}
        self.assertFalse([path for path in (ROOT / "manga_picture_upscale").rglob("*")
                          if path.is_file() and path.suffix in suffixes])


if __name__ == "__main__":
    unittest.main()
