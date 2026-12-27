
"""CLI dry-run, execution, batch, and packaging-boundary tests."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from manga_picture_upscale import cli  # noqa: E402


class TestCli(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_image_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.png"
            rc, out, _ = self.run_cli(["image", "-i", "page.png", "-o", str(output),
                                       "--scale", "2x", "--json"])
            self.assertEqual(rc, 0)
            self.assertFalse(output.exists())
            payload = json.loads(out)
            self.assertFalse(payload["executed"])
            self.assertIn("scale=iw*2:ih*2", payload["command_lines"][0])

    def test_operator_command_executes_and_model_placeholder_is_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "page.png"
            source.write_bytes(b"image")
            output = root / "out.png"
            script = root / "copy.py"
            script.write_text("import shutil,sys\nshutil.copyfile(sys.argv[1],sys.argv[2])\n")
            rc, out, err = self.run_cli([
                "image", "-i", str(source), "-o", str(output), "--scale", "2",
                "--upscale-command", f"{sys.executable} {script} {{input}} {{output}}",
                "--execute", "--json"])
            self.assertEqual(rc, 0, err)
            self.assertEqual(output.read_bytes(), b"image")
            self.assertTrue(json.loads(out)["executed"])

    def test_batch_dry_run_and_report_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "in"
            source.mkdir()
            (source / "002.png").write_bytes(b"2")
            (source / "001.png").write_bytes(b"1")
            (source / "notes.txt").write_text("ignored")
            output = root / "out"
            rc, out, _ = self.run_cli(["images", str(source), "-o", str(output), "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(out)
            self.assertEqual(len(payload["entries"]), 2)
            self.assertFalse(output.exists())
            self.assertEqual(payload["entries"][0]["status"], "planned")

    def test_batch_keeps_same_stem_inputs_apart(self):
        """page.jpg and page.png in one folder used to map to the same output."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "in"
            source.mkdir()
            (source / "page.png").write_bytes(b"png")
            (source / "page.jpg").write_bytes(b"jpg")
            output = root / "out"
            rc, out, _ = self.run_cli(["images", str(source), "-o", str(output),
                                       "--format", "png", "--json"])
            self.assertEqual(rc, 0)
            outs = [entry["output"] for entry in json.loads(out)["entries"]]
            self.assertEqual(len(outs), 2)
            self.assertEqual(len(set(outs)), 2, outs)

    def test_verify_uses_standalone_probe(self):
        with mock.patch("manga_picture_upscale.cli.find_ffmpeg", return_value="ffmpeg"), \
             mock.patch("manga_picture_upscale.cli.probe_output", side_effect=[
                 {"width": 10, "height": 20}, {"width": 20, "height": 40}]):
            rc, out, _ = self.run_cli(["verify", "-i", "in.png", "-o", "out.png",
                                       "--scale", "2", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["ok"])

    def test_no_video_subcommands_leak_into_standalone_cli(self):
        parser = cli.build_parser()
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                parser.parse_args(["encode"])


if __name__ == "__main__":
    unittest.main()
