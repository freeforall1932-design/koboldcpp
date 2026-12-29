"""Config loader tests (BACKLOG B-4): precedence, strictness, example file.

Flag > config file > built-in default is asserted end-to-end through
``main()`` on a no-mask folder (no endpoint is ever contacted), plus
unit-level checks on both loader views. No network, no model.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from redraw_harness.cli import main
from redraw_harness.config import ConfigError, load_cli_defaults, load_slot_defaults

PROJECT = Path(__file__).resolve().parents[1]


def _write(folder: Path, name: str, payload) -> Path:
    path = folder / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class TestLoadCliDefaults(unittest.TestCase):
    def test_example_config_maps_illustrative_blocks(self):
        defaults = load_cli_defaults(PROJECT / "config.example.json")
        self.assertEqual(defaults["url"], "http://127.0.0.1:8188")
        self.assertEqual(defaults["endpoint"], "comfy")
        self.assertEqual(defaults["vision_url"], "http://127.0.0.1:5001/v1")
        self.assertEqual(defaults["timeout"], 120.0)

    def test_flat_keys_beat_blocks(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {
                "url": "http://flat:1",
                "endpoints": {"inpaint": {"url": "http://block:2"}},
            })
            defaults = load_cli_defaults(path)
        self.assertEqual(defaults["url"], "http://flat:1")

    def test_unknown_top_level_key_rejected(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {"urll": "http://typo"})
            with self.assertRaises(ConfigError) as ctx:
                load_cli_defaults(path)
        self.assertIn("urll", str(ctx.exception))

    def test_unknown_nested_key_rejected(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json",
                          {"endpoints": {"inpaint": {"urll": "x"}}})
            with self.assertRaises(ConfigError) as ctx:
                load_cli_defaults(path)
        self.assertIn("endpoints.inpaint", str(ctx.exception))

    def test_bad_mode_rejected(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {"mode": "spaghetti"})
            with self.assertRaises(ConfigError) as ctx:
                load_cli_defaults(path)
        self.assertIn("mode", str(ctx.exception))

    def test_execution_must_be_sequential(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json",
                          {"execution": {"mode": "parallel"}})
            with self.assertRaises(ConfigError) as ctx:
                load_cli_defaults(path)
        self.assertIn("sequential", str(ctx.exception))

    def test_missing_file_rejected(self):
        with self.assertRaises(ConfigError):
            load_cli_defaults("/nonexistent/redraw.json")

    def test_invalid_json_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ConfigError) as ctx:
                load_cli_defaults(path)
        self.assertIn("invalid JSON", str(ctx.exception))


class TestLoadSlotDefaults(unittest.TestCase):
    def test_example_slot_block(self):
        defaults = load_slot_defaults(PROJECT / "config.example.json")
        self.assertEqual(defaults["host"], "127.0.0.1")
        self.assertEqual(defaults["port"], 5010)  # D-6
        self.assertIsNone(defaults["token"])

    def test_flat_keys_override_slot_block(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {
                "slot": {"host": "127.0.0.1", "port": 5010},
                "port": 5099,
            })
            defaults = load_slot_defaults(path)
        self.assertEqual(defaults["port"], 5099)

    def test_port_out_of_range_rejected(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {"slot": {"port": 70000}})
            with self.assertRaises(ConfigError) as ctx:
                load_slot_defaults(path)
        self.assertIn("slot.port", str(ctx.exception))

    def test_slot_cors_origin_parsed(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {
                "slot": {"cors_origin": ["chrome-extension://abc"]},
            })
            defaults = load_slot_defaults(path)
        self.assertEqual(defaults["cors_origin"], ["chrome-extension://abc"])

    def test_slot_cors_origin_string_wrapped(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {
                "slot": {"cors_origin": "chrome-extension://abc"},
            })
            defaults = load_slot_defaults(path)
        self.assertEqual(defaults["cors_origin"], ["chrome-extension://abc"])

    def test_slot_cors_origin_invalid_rejected(self):
        with TemporaryDirectory() as tmp:
            path = _write(Path(tmp), "c.json", {"slot": {"cors_origin": []}})
            with self.assertRaises(ConfigError) as ctx:
                load_slot_defaults(path)
        self.assertIn("slot.cors_origin", str(ctx.exception))


class TestConfigThroughMain(unittest.TestCase):
    """End-to-end: config applies, explicit flags win, errors exit 2.

    The folder holds one image with NO sidecar mask, so the run records a
    single ``no_mask`` entry and never contacts any endpoint.
    """

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.in_dir = self.root / "in"
        self.out_dir = self.root / "out"
        self.in_dir.mkdir()
        Image.new("RGBA", (16, 16), (0, 200, 0, 255)).save(
            self.in_dir / "c.png", format="PNG")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *extra: str) -> tuple[int, dict | None]:
        code = main([str(self.in_dir), "-o", str(self.out_dir),
                     "--retries", "0", *extra])
        report_path = self.out_dir / "report.json"
        report = (json.loads(report_path.read_text())
                  if report_path.is_file() else None)
        return code, report

    def test_config_supplies_defaults_and_is_recorded(self):
        with TemporaryDirectory() as tmp:
            cfg = _write(Path(tmp), "c.json", {
                "mode": "mosaic",
                "url": "http://127.0.0.1:9",  # never dialed (no masks)
            })
            code, report = self._run("--config", str(cfg))
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"], "mosaic")
        self.assertEqual(report["config"], str(cfg))

    def test_explicit_flag_overrides_config(self):
        with TemporaryDirectory() as tmp:
            cfg = _write(Path(tmp), "c.json", {"mode": "mosaic"})
            code, report = self._run("--config", str(cfg), "--mode", "blur")
        self.assertEqual(code, 0)
        self.assertEqual(report["mode"], "blur")

    def test_missing_config_file_exits_2(self):
        code, report = self._run("--config", "/nonexistent/c.json")
        self.assertEqual(code, 2)
        self.assertIsNone(report)

    def test_unknown_config_key_exits_2(self):
        with TemporaryDirectory() as tmp:
            cfg = _write(Path(tmp), "c.json", {"modee": "mosaic"})
            code, report = self._run("--config", str(cfg))
        self.assertEqual(code, 2)
        self.assertIsNone(report)


if __name__ == "__main__":
    unittest.main()
