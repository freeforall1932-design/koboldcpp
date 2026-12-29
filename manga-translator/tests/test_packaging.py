"""Packaging checks (F12): pyproject metadata matches the directory.

Mirrors library-app's TestPackaging: the py-modules list is explicit, so
this fails if a module is added at the top level without being declared
(or declared and deleted). Also proves the console-script target resolves
to a real callable, which is what `pip install -e .` + the CI entry-point
smoke test rely on.
"""
from __future__ import annotations

import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _project() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)


class TestPackaging(unittest.TestCase):
    def test_metadata(self):
        project = _project()["project"]
        self.assertEqual(project["name"], "manga-translator")
        self.assertEqual(project["version"], "0.1.0")
        self.assertEqual(project["dependencies"], [])
        self.assertEqual(project["optional-dependencies"]["images"],
                         ["Pillow>=10"])
        self.assertEqual(project["scripts"]["manga-translator"], "webui:main")

    def test_py_modules_match_directory(self):
        declared = set(_project()["tool"]["setuptools"]["py-modules"])
        on_disk = {path.stem for path in ROOT.glob("*.py")}
        self.assertEqual(declared, on_disk)

    def test_script_target_resolves(self):
        import webui
        self.assertTrue(callable(webui.main))


if __name__ == "__main__":
    unittest.main()
