"""Bring-your-own model probe tests: check-only compatibility verdicts.

Covers the probe itself (headers only, never loads a model), the
``model-probe`` CLI subcommand, and the slot's ``POST /api/model-probe``
endpoint + drive-thru UI slot (default open-source; the custom-file
section appears on selection). Uploads must be discarded after
probing — the endpoint enqueues nothing.
"""

from __future__ import annotations

import io
import json
import os
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from real_video_enhancer import model_probe, runbook  # noqa: E402
from real_video_enhancer.cli import main as cli_main  # noqa: E402
from real_video_enhancer.server import VideoEnhancerSlot  # noqa: E402


def _safetensors_bytes(tensors=2) -> bytes:
    header = {"__metadata__": {"format": "pt"}}
    offset = 0
    for i in range(tensors):
        header[f"t{i}.weight"] = {
            "dtype": "F32", "shape": [2, 2],
            "data_offsets": [offset, offset + 16]}
        offset += 16
    raw = json.dumps(header).encode()
    return struct.pack("<Q", len(raw)) + raw + b"\x00" * offset


def _pth_zip_bytes(pickle=True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if pickle:
            zf.writestr("model/data.pkl", b"not a real pickle")
        zf.writestr("model/data/0", b"tensor-bytes")
        zf.writestr("model/data/1", b"tensor-bytes")
    return buf.getvalue()


class TestProbeBytes(unittest.TestCase):
    def test_safetensors_compatible(self):
        report = model_probe.probe_model_bytes(
            "2x_anime_custom.safetensors", _safetensors_bytes(3))
        self.assertEqual(report["verdict"], "compatible")
        self.assertEqual(report["format"], "safetensors")
        self.assertEqual(report["tensor_count"], 3)
        self.assertEqual(report["scale_guess"], 2)
        self.assertTrue(report["anime_hint"])
        self.assertFalse(report["pickle_container"])

    def test_safetensors_malformed_header(self):
        report = model_probe.probe_model_bytes(
            "broken.safetensors", struct.pack("<Q", 10**9) + b"{}")
        self.assertNotEqual(report["verdict"], "compatible")
        self.assertTrue(report["reasons"])

    def test_topaz_tz_is_proprietary_locked(self):
        report = model_probe.probe_model_bytes(
            "gaia_model.tz", b"FAKE" * 64)
        self.assertEqual(report["verdict"], "proprietary_locked")
        self.assertIn("Topaz", report["format"])

    def test_tensorrt_engine_is_proprietary_locked(self):
        report = model_probe.probe_model_bytes(
            "sr.engine", b"\x00" * 64)
        self.assertEqual(report["verdict"], "proprietary_locked")

    def test_pth_zip_with_pickle_is_caution(self):
        report = model_probe.probe_model_bytes(
            "custom.pth", _pth_zip_bytes(pickle=True))
        self.assertEqual(report["verdict"], "compatible_with_caution")
        self.assertTrue(report["pickle_container"])
        self.assertEqual(report["tensor_count"], 3)

    def test_pth_zip_without_pickle_is_compatible(self):
        report = model_probe.probe_model_bytes(
            "custom.pth", _pth_zip_bytes(pickle=False))
        self.assertEqual(report["verdict"], "compatible")
        self.assertFalse(report["pickle_container"])

    def test_recognized_runbook_model_name(self):
        name = runbook.UPSCALE_MODELS[0]
        report = model_probe.probe_model_bytes(
            name, _pth_zip_bytes(pickle=True))
        self.assertEqual(report["verdict"], "recognized_runbook_model")
        self.assertTrue(report["recognized_runbook_model"])

    def test_onnx_compatible(self):
        report = model_probe.probe_model_bytes(
            "model.onnx", b"\x08\x01\x12\x00")
        self.assertEqual(report["verdict"], "compatible")
        self.assertEqual(report["format"], "ONNX")

    def test_ncnn_param_needs_pair(self):
        report = model_probe.probe_model_bytes(
            "sr.param", b"7767517\n21 26\n")
        self.assertEqual(report["verdict"], "compatible_with_caution")
        self.assertTrue(any("pair" in need for need in report["needs"]))

    def test_unknown_extension(self):
        report = model_probe.probe_model_bytes("mystery.xyz", b"1234")
        self.assertEqual(report["verdict"], "unknown")


class TestProbeFile(unittest.TestCase):
    def test_safetensors_file_header_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "4x_custom.safetensors"
            path.write_bytes(_safetensors_bytes(2))
            report = model_probe.probe_model_file(path)
        self.assertEqual(report["verdict"], "compatible")
        self.assertEqual(report["tensor_count"], 2)
        self.assertEqual(report["scale_guess"], 4)

    def test_ncnn_pair_present_is_compatible(self):
        with tempfile.TemporaryDirectory() as tmp:
            param = Path(tmp) / "sr.param"
            param.write_bytes(b"7767517\n21 26\n")
            report = model_probe.probe_model_file(param)
            self.assertEqual(report["verdict"], "compatible_with_caution")
            (Path(tmp) / "sr.bin").write_bytes(b"\x00" * 32)
            report = model_probe.probe_model_file(param)
        self.assertEqual(report["verdict"], "compatible")

    def test_filename_override_for_spool_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            spool = Path(tmp) / "abc123.upload"
            spool.write_bytes(b"FAKE" * 16)
            report = model_probe.probe_model_file(
                spool, filename="upstream_model.tz")
        self.assertEqual(report["verdict"], "proprietary_locked")
        self.assertEqual(report["filename"], "upstream_model.tz")


class TestCliModelProbe(unittest.TestCase):
    def test_cli_reports_verdict_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.tz"
            path.write_bytes(b"FAKE" * 16)
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli_main(["model-probe", str(path)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["verdict"],
                             "proprietary_locked")

    def test_cli_missing_file_is_usage_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli_main(["model-probe", "/nonexistent/model.pth"])
        self.assertEqual(code, 2)


def _multipart(filename, payload: bytes) -> tuple[bytes, bytes]:
    boundary = b"----rvetestboundary42"
    lines = [
        b"--" + boundary,
        b'Content-Disposition: form-data; name="model"; '
        b'filename="' + filename.encode() + b'"',
        b"Content-Type: application/octet-stream",
        b"",
    ]
    body = b"\r\n".join(lines) + b"\r\n" + payload + \
        b"\r\n--" + boundary + b"--\r\n"
    return body, b"multipart/form-data; boundary=" + boundary


class TestModelProbeEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slot = VideoEnhancerSlot(host="127.0.0.1", port=0).start()
        cls.base = cls.slot.base_url

    @classmethod
    def tearDownClass(cls):
        cls.slot.stop()

    def _post_probe(self, filename, payload):
        body, ctype = _multipart(filename, payload)
        req = urllib.request.Request(
            self.base + "/api/model-probe", data=body, method="POST")
        req.add_header("Content-Type", ctype.decode())
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_probe_proprietary_upload(self):
        status, payload = self._post_probe("gaia.tz", b"FAKE" * 16)
        self.assertEqual(status, 200)
        self.assertEqual(payload["verdict"], "proprietary_locked")

    def test_probe_safetensors_upload(self):
        status, payload = self._post_probe(
            "2x_custom.safetensors", _safetensors_bytes(2))
        self.assertEqual(status, 200)
        self.assertEqual(payload["verdict"], "compatible")
        self.assertEqual(payload["tensor_count"], 2)

    def test_probe_no_file_part_refused(self):
        boundary = b"----rvetestboundary42"
        body = (b"--" + boundary + b"\r\n"
                b'Content-Disposition: form-data; name="note"\r\n\r\n'
                b"hello\r\n--" + boundary + b"--\r\n")
        req = urllib.request.Request(
            self.base + "/api/model-probe", data=body, method="POST")
        req.add_header(
            "Content-Type", "multipart/form-data; boundary=" +
            boundary.decode())
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
        except urllib.error.HTTPError as exc:
            status = exc.code
        self.assertEqual(status, 400)

    def test_presets_advertise_open_default(self):
        with urllib.request.urlopen(
                self.base + "/api/presets", timeout=10) as resp:
            payload = json.loads(resp.read())
        probe = payload["model_probe"]
        self.assertEqual(probe["default_source"], "open_source")
        self.assertIn("custom_file", probe["sources"])
        self.assertTrue(any("safetensors" in fmt
                            for fmt in probe["compatible_formats"]))
        self.assertTrue(any(".tz" in fmt
                            for fmt in probe["blocked_formats"]))

    def test_page_has_default_open_and_custom_slot(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:
            page = resp.read().decode("utf-8")
        self.assertIn('id="driveModelSource"', page)
        self.assertIn('value="open_source" selected', page)
        self.assertIn('value="custom_file"', page)
        self.assertIn('id="byoModel"', page)
        self.assertIn('id="modelFile"', page)
        self.assertIn("/api/model-probe", page)


if __name__ == "__main__":
    unittest.main()
