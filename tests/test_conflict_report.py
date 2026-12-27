#!/usr/bin/env python3
"""Tests for ``tools/conflict_report.py``.

The tool exists so an upstream-sync conflict dump (hundreds of core files)
collapses to "these two paths are yours". These tests pin the parsing of both
report flavours, the stage→shape classification, the area mapping that keeps
the video/manga split visible, and the exit codes.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import conflict_report  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
BASE = "c" * 40

RAW = "\n".join([
    f"100644 {BASE} 1\tcolab.ipynb",
    f"100644 {SHA} 2\tcolab.ipynb",
    f"100644 {OTHER} 3\tcolab.ipynb",
    f"100644 {SHA} 2\tsrc/llama.cpp",
    f"100644 {OTHER} 3\tsrc/llama.cpp",
    f"100644 {SHA} 2\tvideo-enhancer/video_enhancer/server.py",
    f"100644 {OTHER} 3\tvideo-enhancer/video_enhancer/server.py",
    f"100644 {SHA} 2\tmanga-picture-upscale/README.md",          # ours only
    f"100644 {OTHER} 3\ttools/some-upstream-tool.py",            # theirs only
    "",
])


def run(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = conflict_report.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class ParseTests(unittest.TestCase):
    def test_parses_stage_sets(self):
        conflicts = conflict_report.parse(RAW)
        self.assertEqual(set(conflicts), {
            "colab.ipynb", "src/llama.cpp",
            "video-enhancer/video_enhancer/server.py",
            "manga-picture-upscale/README.md", "tools/some-upstream-tool.py"})
        self.assertEqual(conflicts["colab.ipynb"], {1, 2, 3})
        self.assertEqual(conflicts["manga-picture-upscale/README.md"], {2})
        self.assertEqual(conflicts["tools/some-upstream-tool.py"], {3})

    def test_accepts_the_diff_wrapped_variant(self):
        wrapped = "\n".join("+" + line if line else line
                            for line in RAW.splitlines())
        self.assertEqual(conflict_report.parse(wrapped),
                         conflict_report.parse(RAW))

    def test_ignores_non_conflict_lines(self):
        noise = "diff --git a/x b/x\n+++ b/x\n@@ -1 +1 @@\n+not a row\n"
        self.assertEqual(conflict_report.parse(noise), {})

    def test_classification(self):
        classify = conflict_report.classify
        self.assertEqual(classify({1, 2, 3}), "both modified")
        self.assertEqual(classify({2}), "modified here, removed upstream")
        self.assertEqual(classify({3}), "removed here, modified upstream")


class AreaTests(unittest.TestCase):
    def test_split_packages_stay_visible(self):
        self.assertEqual(conflict_report._area_for("video-enhancer/x.py"),
                         "video package (video-enhancer/)")
        self.assertEqual(conflict_report._area_for("real-video-enhancer/x.py"),
                         "video package (video-enhancer/)")
        self.assertEqual(conflict_report._area_for("manga-picture-upscale/x"),
                         "picture/manga package")
        self.assertEqual(conflict_report._area_for("manga-translator/x"),
                         "picture/manga package")
        self.assertEqual(conflict_report._area_for("colab.ipynb"),
                         "notebook (colab.ipynb)")
        self.assertEqual(conflict_report._area_for("tools/twin_sync.py"),
                         "twin contract")
        self.assertEqual(conflict_report._area_for("ggml/src/ggml.c"),
                         "core upstream")

    def test_summary_counts_areas(self):
        summary = conflict_report.summarise(conflict_report.parse(RAW))
        self.assertEqual(summary["paths"], 5)
        self.assertEqual(summary["by_area"]["core upstream"], 2)


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "report.txt"
        self.path.write_text(RAW, encoding="utf-8")

    def test_mine_hides_core_upstream(self):
        code, out, _ = run(self.path, "--mine")
        self.assertEqual(code, 0)
        self.assertIn("colab.ipynb", out)
        self.assertIn("video-enhancer/video_enhancer/server.py", out)
        self.assertNotIn("src/llama.cpp", out)

    def test_area_filter(self):
        code, out, _ = run(self.path, "--area", "video-enhancer")
        self.assertEqual(code, 0)
        # The by-area table always mentions every area, so assert on the
        # resolution list only.
        resolution = out.split("paths to resolve", 1)[1]
        self.assertIn("server.py", resolution)
        self.assertNotIn("colab.ipynb", resolution)

    def test_area_with_no_match_is_reported(self):
        code, out, _ = run(self.path, "--area", "does-not-exist")
        self.assertEqual(code, 0)
        self.assertIn("no conflicted path matches", out)

    def test_json_output(self):
        code, out, _ = run(self.path, "--json")
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["paths"], 5)
        self.assertEqual(payload["shapes"]["src/llama.cpp"], "both modified")
        self.assertEqual(payload["shapes"]["manga-picture-upscale/README.md"],
                         "modified here, removed upstream")

    def test_file_without_conflicts_is_an_error(self):
        empty = Path(self._tmp.name) / "empty.txt"
        empty.write_text("no conflicts here\n", encoding="utf-8")
        code, _, err = run(empty)
        self.assertEqual(code, 1)
        self.assertIn("no conflict rows found", err)

    def test_missing_file_is_an_error(self):
        code, _, err = run(Path(self._tmp.name) / "nope.txt")
        self.assertEqual(code, 2)
        self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
