"""Config loader tests: slot block, plan block, strictness."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from video_enhancer.config import (  # noqa: E402
    ConfigError,
    load_plan_defaults,
    load_slot_defaults,
)

PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "config.example.json"


def _write(tmp, data) -> Path:
    path = Path(tmp) / "cfg.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TestExampleConfig(unittest.TestCase):
    def test_example_loads(self):
        slot = load_slot_defaults(EXAMPLE)
        self.assertEqual(slot["port"], 5011)
        self.assertEqual(slot["host"], "127.0.0.1")
        self.assertIsNone(slot["token"])  # "" → None (auth off)

    def test_example_plan_block_is_a_valid_plan(self):
        from video_enhancer import lint

        plan = load_plan_defaults(EXAMPLE)
        self.assertEqual(plan["name"], "anime-2x-pytorch")
        errors = [f for f in lint.lint(plan) if f.level == "error"]
        self.assertEqual(errors, [])


class TestStrictness(unittest.TestCase):
    def test_unknown_top_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_slot_defaults(_write(tmp, {"bogus": 1}))

    def test_unknown_slot_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_slot_defaults(_write(tmp, {"slot": {"prot": 5011}}))

    def test_unknown_plan_key_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_plan_defaults(_write(tmp, {"plan": {"encodr": "x"}}))

    def test_bad_port_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_slot_defaults(_write(tmp, {"slot": {"port": 99999}}))

    def test_missing_file_rejected(self):
        with self.assertRaises(ConfigError):
            load_slot_defaults("/nonexistent/config.json")

    def test_token_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            slot = load_slot_defaults(_write(tmp, {"slot": {"token": "abc"}}))
        self.assertEqual(slot["token"], "abc")


class TestShippedExample(unittest.TestCase):
    """The example config is the first thing a user copies — it must load."""

    def test_example_slot_block_parses(self):
        from pathlib import Path
        example = Path(__file__).resolve().parents[1] / "config.example.json"
        defaults = load_slot_defaults(example)
        self.assertEqual(defaults["port"], 5011)
        self.assertIn("host", defaults)

    def test_example_does_not_advertise_removed_keys(self):
        # upscale_command/strip_height/overlap belong to manga-picture-upscale.
        from pathlib import Path
        example = Path(__file__).resolve().parents[1] / "config.example.json"
        text = example.read_text(encoding="utf-8")
        for gone in ("upscale_command", "strip_height", "overlap"):
            self.assertNotIn(gone, text)


if __name__ == "__main__":
    unittest.main()
