#!/usr/bin/env python3
"""Tests for ``tools/sync_preflight.py``.

The tool exists because a sync attempted in a clone without a usable merge
base conflicts on *every* file (781 paths, no stage-1 blobs). These tests build
real throwaway git repositories so each verdict is exercised for real: a clean
divergence, an overlapping edit, an unrelated history, and a shallow clone.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import sync_preflight  # noqa: E402


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo),
         "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True)
    return proc.stdout.strip()


class RepoCase(unittest.TestCase):
    """Base for tests that need a scratch repository."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def make_repo(self, name: str = "repo") -> Path:
        repo = self.tmp / name
        repo.mkdir()
        git(repo, "init", "-b", "main")
        (repo / "shared.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", "base")
        return repo

    def commit(self, repo: Path, path: str, text: str, message: str) -> None:
        (repo / path).write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", message)


def run(*args) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sync_preflight.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class AnalyseTests(RepoCase):
    def test_clean_divergence(self):
        repo = self.make_repo()
        git(repo, "checkout", "-b", "ours")
        self.commit(repo, "ours.txt", "mine\n", "ours")
        git(repo, "checkout", "-b", "upstream", "main")
        self.commit(repo, "theirs.txt", "theirs\n", "upstream")
        git(repo, "checkout", "ours")

        report = sync_preflight.analyse(repo, "upstream")
        self.assertFalse(report["shallow"])
        self.assertIsNotNone(report["merge_base"])
        self.assertEqual(report["both_changed"], [])
        self.assertEqual(report["verdict"], "clean")
        self.assertEqual(report["ahead"], 1)
        self.assertEqual(report["behind"], 1)

    def test_overlapping_edit_is_reported(self):
        repo = self.make_repo()
        git(repo, "checkout", "-b", "ours")
        self.commit(repo, "shared.txt", "ours\n", "ours edit")
        git(repo, "checkout", "-b", "upstream", "main")
        self.commit(repo, "shared.txt", "theirs\n", "upstream edit")
        git(repo, "checkout", "ours")

        report = sync_preflight.analyse(repo, "upstream")
        self.assertEqual(report["both_changed"], ["shared.txt"])
        self.assertEqual(report["verdict"], "conflicts")

    def test_unrelated_history_is_blocked(self):
        repo = self.make_repo()
        git(repo, "checkout", "--orphan", "upstream")
        git(repo, "rm", "-rf", "--cached", ".")
        self.commit(repo, "other.txt", "unrelated\n", "orphan root")
        git(repo, "checkout", "main")

        self.assertIsNone(sync_preflight.merge_base(repo, "upstream"))
        report = sync_preflight.analyse(repo, "upstream")
        self.assertEqual(report["verdict"], "blocked")
        self.assertTrue(any("NO COMMON ANCESTOR" in line
                            for line in report["advice"]))

    def test_unknown_ref_is_blocked(self):
        repo = self.make_repo()
        report = sync_preflight.analyse(repo, "no-such-branch")
        self.assertFalse(report["ref_found"])
        self.assertEqual(report["verdict"], "blocked")

    def test_shallow_clone_is_blocked(self):
        origin = self.make_repo("origin")
        clone = self.tmp / "shallow"
        subprocess.run(["git", "clone", "--depth", "1",
                        f"file://{origin}", str(clone)],
                       capture_output=True, text=True, check=True)
        self.assertTrue(sync_preflight.is_shallow(clone))
        report = sync_preflight.analyse(clone, "origin/main")
        self.assertEqual(report["verdict"], "blocked")
        self.assertTrue(any("unshallow" in line for line in report["advice"]))


class CliTests(RepoCase):
    def test_exit_codes_and_output(self):
        repo = self.make_repo()
        git(repo, "checkout", "-b", "ours")
        self.commit(repo, "shared.txt", "ours\n", "ours edit")
        git(repo, "checkout", "-b", "upstream", "main")
        self.commit(repo, "shared.txt", "theirs\n", "upstream edit")
        git(repo, "checkout", "ours")

        code, out, _ = run("--repo", repo, "--ref", "upstream")
        self.assertEqual(code, 1)
        self.assertIn("verdict: CONFLICTS", out)
        self.assertIn("shared.txt", out)
        self.assertIn("conflict_report.py", out)   # points at the next tool

    def test_clean_exit_code(self):
        repo = self.make_repo()
        git(repo, "checkout", "-b", "upstream")
        self.commit(repo, "theirs.txt", "theirs\n", "upstream")
        git(repo, "checkout", "main")
        code, out, _ = run("--repo", repo, "--ref", "upstream")
        self.assertEqual(code, 0)
        self.assertIn("verdict: CLEAN", out)

    def test_json_report(self):
        repo = self.make_repo()
        git(repo, "checkout", "-b", "upstream")
        self.commit(repo, "theirs.txt", "theirs\n", "upstream")
        git(repo, "checkout", "main")
        code, out, _ = run("--repo", repo, "--ref", "upstream", "--json")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["verdict"], "clean")
        self.assertIn("both_changed", payload)

    def test_not_a_repository(self):
        code, _, err = run("--repo", self.tmp)
        self.assertEqual(code, 2)
        self.assertIn("not a git repository", err)


if __name__ == "__main__":
    unittest.main()
