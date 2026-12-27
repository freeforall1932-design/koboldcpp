#!/usr/bin/env python3
"""Self-tests for ``tools/twin_sync.py`` — the twin-contract gate.

The gate is only worth having if it actually fails when the contract breaks.
These tests run it against the live repository once, then against a throwaway
copy of both packages that each test mutates in one specific way:

* TWIN.md drifting between the two copies,
* a still-image control reappearing in the video UI,
* the shared CORS helper disappearing from one server,
* the shared manifest sections disagreeing,

plus the ``sync`` safety property: dry run by default, and ``--apply`` rewrites
only TWIN.md and the shared manifest sections — never application source.

Offline and dependency-free: the packages are stdlib-only, so the payload
imports the checker runs are plain subprocesses.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import twin_sync  # noqa: E402


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class LiveContractTests(unittest.TestCase):
    """The checked-in tree must satisfy its own contract."""

    def test_repository_passes_the_gate(self):
        self.assertEqual(twin_sync.check(), [])

    def test_review_prints_the_manual_checklist(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(twin_sync.review(), 0)
        text = out.getvalue()
        self.assertIn("Twin review checklist", text)
        for step in ("Mirror only shared features",
                     "Drop video-only features",
                     "Update both manifests",
                     "python3 tools/twin_sync.py check"):
            self.assertIn(step, text)

    def test_manifests_and_policy_are_byte_identical(self):
        for name in ("TWIN.md", "twin_features.json"):
            self.assertEqual(
                (twin_sync.FOLDERS["video"] / name).read_bytes(),
                (twin_sync.FOLDERS["manga"] / name).read_bytes(),
                f"{name} must be byte-identical in both packages")


class CopiedPackages(unittest.TestCase):
    """Fixture: a throwaway copy of both packages the checker points at."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

        folders = {}
        for name, folder in twin_sync.FOLDERS.items():
            target = self.tmp / folder.name
            shutil.copytree(folder, target,
                            ignore=shutil.ignore_patterns("__pycache__",
                                                          "*.pyc"))
            folders[name] = target
        self.folders = folders

        patches = [
            mock.patch.object(twin_sync, "ROOT", self.tmp),
            mock.patch.object(twin_sync, "FOLDERS", folders),
            mock.patch.object(twin_sync, "UI_FILES", {
                "video": folders["video"] / "video_enhancer" / "server.py",
                "manga": folders["manga"] / "manga_picture_upscale" / "ui.py",
            }),
            mock.patch.object(twin_sync, "SOURCE_FILES", {
                "video": folders["video"] / "video_enhancer" / "server.py",
                "manga": folders["manga"] / "manga_picture_upscale" / "server.py",
            }),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def errors(self) -> list[str]:
        return twin_sync.check()

    def diverge_manifest(self) -> Path:
        path = self.folders["manga"] / twin_sync.MANIFEST
        data = json.loads(path.read_text(encoding="utf-8"))
        data["shared_features"] = data["shared_features"][:-1]
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path


class ContractMutationTests(CopiedPackages):
    """Each test breaks the copy in one way and expects a specific failure."""

    def test_the_copy_is_green_before_mutating(self):
        # Guards every other test here: a red baseline would make them pass
        # for the wrong reason.
        self.assertEqual(self.errors(), [])

    def test_policy_drift_is_caught(self):
        policy = self.folders["manga"] / twin_sync.POLICY
        policy.write_text(policy.read_text(encoding="utf-8") + "\nedge case\n",
                          encoding="utf-8")
        self.assertTrue(any("TWIN.md differs" in e for e in self.errors()))

    def test_shared_manifest_drift_is_caught(self):
        path = self.folders["manga"] / twin_sync.MANIFEST
        data = json.loads(path.read_text(encoding="utf-8"))
        data["shared_features"] = data["shared_features"][:-1]
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        self.assertTrue(any("shared_features differs" in e
                            for e in self.errors()))

    def test_still_image_control_in_the_video_ui_is_caught(self):
        server = self.folders["video"] / "video_enhancer" / "server.py"
        text = server.read_text(encoding="utf-8")
        server.write_text(
            text.replace('<input id="driveFile"',
                         '<input id="driveStripHeight" id="driveFile"', 1),
            encoding="utf-8")
        errors = self.errors()
        self.assertTrue(any("forbidden still-image control" in e
                            and "driveStripHeight" in e for e in errors), errors)

    def test_missing_shared_helper_is_caught(self):
        # The CORS allowlist is a shared feature declared by source_symbol.
        server = self.folders["manga"] / "manga_picture_upscale" / "server.py"
        text = server.read_text(encoding="utf-8")
        server.write_text(
            text.replace("def cors_origin_value(",
                         "def cors_origin_value_renamed(", 1),
            encoding="utf-8")
        errors = self.errors()
        self.assertTrue(any("cors" in e and "cors_origin_value" in e
                            for e in errors), errors)

    def test_video_only_control_in_the_manga_ui_is_caught(self):
        ui = self.folders["manga"] / "manga_picture_upscale" / "ui.py"
        text = ui.read_text(encoding="utf-8")
        ui.write_text(text.replace('<input id="token"',
                                   '<input id="driveStageOrder" id="token"', 1),
                      encoding="utf-8")
        errors = self.errors()
        self.assertTrue(any("forbidden video control" in e
                            and "driveStageOrder" in e for e in errors), errors)


class SyncSafetyTests(CopiedPackages):
    """``sync`` may only ever touch TWIN.md and the shared manifest sections."""

    def test_dry_run_reports_a_diff_and_writes_nothing(self):
        path = self.diverge_manifest()
        before = path.read_bytes()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(twin_sync.sync("video", apply=False), 0)
        self.assertEqual(path.read_bytes(), before)
        text = out.getvalue()
        self.assertIn("Dry run only", text)
        # A real unified diff of the manifest, not just an "ok" message.
        self.assertIn("twin_features.json", text)
        self.assertIn("+++", text)

    def test_apply_restores_agreement_without_touching_source(self):
        path = self.diverge_manifest()
        video_server = self.folders["video"] / "video_enhancer" / "server.py"
        manga_server = self.folders["manga"] / "manga_picture_upscale" / "server.py"
        digests = {p: _digest(p) for p in (video_server, manga_server)}

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(twin_sync.sync("video", apply=True), 0)

        video_features = json.loads(
            (self.folders["video"] / twin_sync.MANIFEST)
            .read_text(encoding="utf-8"))["shared_features"]
        manga = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(manga["shared_features"], video_features)
        # Application source is never rewritten by the tool.
        for source, digest in digests.items():
            self.assertEqual(_digest(source), digest, f"sync rewrote {source}")
        self.assertEqual(self.errors(), [])

    def test_unknown_source_is_rejected_by_the_cli(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                twin_sync.main(["sync", "--source", "manga-ish"])


if __name__ == "__main__":
    unittest.main()
