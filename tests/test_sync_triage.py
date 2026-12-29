#!/usr/bin/env python3
"""Tests for ``tools/sync_triage.py``.

The tool is the post-mortem for an upstream sync: pin a tag first, then come
back and prove whether the branch still contains the work. These tests build
real throwaway repositories and reproduce each outcome for real — a clean
merge, a deleted file, a force-reset to upstream, a missing anchor, and a stale
branch that is older than the anchor.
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

import sync_triage  # noqa: E402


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

    def commit(self, repo: Path, files: dict[str, str], message: str) -> None:
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", message)

    def fork_with_work(self) -> Path:
        """A fork that added work on top of a tag, then got reset upstream."""
        repo = self.make_repo()
        self.commit(repo, {"a.txt": "a\n", "b.txt": "b\n"}, "fork work")
        git(repo, "tag", "-a", "pre-sync", "-m", "anchor")
        return repo


class IntactTests(RepoCase):
    def test_clean_merge_after_anchor_is_intact(self):
        repo = self.fork_with_work()
        git(repo, "checkout", "-b", "upstream", "main~1")
        self.commit(repo, {"shared.txt": "upstream\n"}, "upstream work")
        git(repo, "checkout", "main")
        git(repo, "merge", "--no-edit", "upstream")

        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "intact")
        self.assertTrue(report["good_is_ancestor"])
        self.assertEqual(report["lost"], [])
        self.assertEqual(report["modified"], ["shared.txt"])

    def test_empty_diff_is_intact(self):
        repo = self.fork_with_work()
        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "intact")
        self.assertEqual(report["ahead"], 0)
        self.assertEqual(report["modified"], [])


class UpstreamDeletionTests(RepoCase):
    """Paths upstream itself deleted must not count as fork losses when the
    upstream ref is supplied (the 2026-12-27 sync false positive: 47 such
    paths). Fork-added paths are never discounted."""

    def _fork_plus_upstream_deleting_shared(self) -> Path:
        repo = self.make_repo()  # base tree: shared.txt only
        self.commit(repo, {"a.txt": "a\n"}, "fork work")
        git(repo, "tag", "-a", "pre-sync", "-m", "anchor")
        git(repo, "checkout", "-b", "upstream", "main~1")
        git(repo, "rm", "-q", "shared.txt")
        git(repo, "commit", "-m", "upstream drops shared.txt")
        git(repo, "checkout", "main")
        git(repo, "merge", "--no-edit", "upstream")
        return repo

    def test_upstream_deletion_is_not_a_loss_with_upstream_ref(self):
        repo = self._fork_plus_upstream_deleting_shared()
        report = sync_triage.analyse(repo, "pre-sync", "main",
                                     upstream="upstream")
        self.assertEqual(report["verdict"], "intact")
        self.assertEqual(report["lost"], [])
        self.assertEqual(report["upstream_deleted"], ["shared.txt"])
        self.assertEqual(report["deleted"], ["shared.txt"])

    def test_upstream_deletion_counts_without_upstream_ref(self):
        repo = self._fork_plus_upstream_deleting_shared()
        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["lost"], ["shared.txt"])
        self.assertEqual(report["upstream_deleted"], [])

    def test_fork_added_deletion_still_counts_with_upstream_ref(self):
        repo = self.fork_with_work()
        git(repo, "checkout", "-b", "upstream", "main~1")
        self.commit(repo, {"shared.txt": "upstream\n"}, "upstream work")
        git(repo, "checkout", "main")
        git(repo, "rm", "-q", "a.txt")
        git(repo, "commit", "-m", "drop a.txt")
        git(repo, "merge", "--no-edit", "upstream")
        report = sync_triage.analyse(repo, "pre-sync", "main",
                                     upstream="upstream")
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["lost"], ["a.txt"])
        self.assertEqual(report["upstream_deleted"], [])

    def test_reset_discounts_only_upstream_deletions(self):
        repo = self.fork_with_work()
        git(repo, "checkout", "-b", "upstream", "main~1")
        git(repo, "rm", "-q", "shared.txt")
        git(repo, "commit", "-m", "upstream drops shared.txt")
        git(repo, "checkout", "main")
        git(repo, "reset", "--hard", "upstream")
        report = sync_triage.analyse(repo, "pre-sync", "main",
                                     upstream="upstream")
        self.assertEqual(report["verdict"], "reset")
        self.assertEqual(report["lost"], ["a.txt", "b.txt"])
        self.assertEqual(report["upstream_deleted"], ["shared.txt"])


class PartialTests(RepoCase):
    def test_file_deleted_after_anchor_is_partial(self):
        repo = self.fork_with_work()
        git(repo, "rm", "-q", "a.txt")
        git(repo, "commit", "-m", "drop a.txt")

        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["lost"], ["a.txt"])
        self.assertIn("-- <path>", " ".join(report["advice"]))

    def test_partial_lists_every_lost_path(self):
        repo = self.fork_with_work()
        self.commit(repo, {"c.txt": "c\n", "d.txt": "d\n"}, "more work")
        git(repo, "tag", "-f", "pre-sync", "-m", "anchor")
        git(repo, "rm", "-q", "a.txt", "c.txt")
        git(repo, "commit", "-m", "drop two")

        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["lost"], ["a.txt", "c.txt"])


class ResetTests(RepoCase):
    def test_hard_reset_to_upstream_is_reset(self):
        repo = self.fork_with_work()
        git(repo, "checkout", "-b", "upstream", "main~1")
        self.commit(repo, {"shared.txt": "upstream\n"}, "upstream work")
        git(repo, "checkout", "main")
        git(repo, "reset", "--hard", "upstream")   # GitHub's "Discard commits"

        report = sync_triage.analyse(repo, "pre-sync", "main",
                                     upstream="upstream")
        self.assertEqual(report["verdict"], "reset")
        self.assertFalse(report["good_is_ancestor"])
        self.assertTrue(report["head_equals_upstream"])
        self.assertEqual(report["lost"], ["a.txt", "b.txt"])
        self.assertTrue(any("UPSTREAM-SYNC-RULES.md" in line
                            for line in report["advice"]))

    def test_reset_without_upstream_ref_still_detected(self):
        repo = self.fork_with_work()
        git(repo, "reset", "--hard", "main~1")
        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "reset")
        self.assertIsNone(report["head_equals_upstream"])
        self.assertEqual(report["lost"], ["a.txt", "b.txt"])


class UnanchoredTests(RepoCase):
    def test_missing_anchor(self):
        repo = self.make_repo()
        report = sync_triage.analyse(repo, "pre-sync", "main")
        self.assertEqual(report["verdict"], "unanchored")
        self.assertIn("does not resolve", " ".join(report["advice"]))

    def test_missing_head(self):
        repo = self.fork_with_work()
        report = sync_triage.analyse(repo, "pre-sync", "origin/concedo")
        self.assertEqual(report["verdict"], "unanchored")
        self.assertIn("git fetch", " ".join(report["advice"]))

    def test_stale_head_reports_behind(self):
        repo = self.fork_with_work()
        git(repo, "checkout", "--detach", "main~1")
        report = sync_triage.analyse(repo, "pre-sync", "HEAD")
        self.assertEqual(report["verdict"], "reset")
        self.assertEqual(report["behind"], 1)


class CliTests(RepoCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sync_triage.main(list(args))
        return code, out.getvalue()

    def test_exit_codes(self):
        repo = self.fork_with_work()
        code, _ = self.run_cli("--repo", str(repo), "--good", "pre-sync",
                               "--head", "main")
        self.assertEqual(code, 0)

        git(repo, "rm", "-q", "a.txt")
        git(repo, "commit", "-m", "drop")
        code, _ = self.run_cli("--repo", str(repo), "--good", "pre-sync",
                               "--head", "main")
        self.assertEqual(code, 1)

        git(repo, "reset", "--hard", "main~2")
        code, _ = self.run_cli("--repo", str(repo), "--good", "pre-sync",
                               "--head", "main")
        self.assertEqual(code, 2)

    def test_exit_code_for_missing_anchor(self):
        repo = self.make_repo()
        code, _ = self.run_cli("--repo", str(repo), "--good", "nope")
        self.assertEqual(code, 3)

    def test_json_output(self):
        repo = self.fork_with_work()
        code, out = self.run_cli("--repo", str(repo), "--good", "pre-sync",
                                 "--head", "main", "--json")
        payload = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(payload["verdict"], "intact")
        self.assertEqual(payload["good_ref"], "pre-sync")
        self.assertIsInstance(payload["lost"], list)

    def test_not_a_repository(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        code, _ = self.run_cli("--repo", str(plain), "--good", "pre-sync")
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
