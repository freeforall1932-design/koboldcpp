"""Bring-your-own model-file compatibility probe (check-only).

Owner workflow (2026-12-25): the slot defaults to open-source runbook
models, but also offers a "my own model file" slot where the user can
upload/pick a model file and *check whether this workflow can use
it* before committing. This module answers that check without ever
loading, unpickling, or executing the file:

* safetensors — parses the JSON header (tensor names/shapes only);
* PyTorch ``.pth``/``.pt`` — lists the ZIP container entries by name
  (never unpickles; a pickle container is reported as a caution);
* ONNX — recognised by container/extension (no session is created);
* ncnn — ``.param`` text magic + ``.bin`` pairing check;
* proprietary app containers (Topaz ``.tz``, serialized TensorRT
  engines ``.engine``/``.trt``/``.plan``) — reported
  ``proprietary_locked``: licensed-app-only formats this headless
  template cannot and must not run (RESEARCH §15.1/§16.3).

A file whose basename exactly matches a runbook model is reported
``recognized_runbook_model`` — the supported path is selecting that
name in the model dropdown (the RVE backend fetches/loads it), not
uploading a copy. Uploads are probed ephemerally by the server and
discarded; nothing here persists or executes user files.

Stdlib-only. See RESEARCH §17 for the compatibility matrix.
"""

from __future__ import annotations

import io
import json
import re
import struct
import zipfile
from pathlib import Path

from . import runbook

__all__ = [
    "LICENSE_NOTE",
    "MODEL_PROBE_FORMATS",
    "RECOGNIZED_MODELS",
    "probe_model_bytes",
    "probe_model_file",
]

LICENSE_NOTE = (
    "Only use model files you have the legal right to use. "
    "VideoProc/Topaz app weights are proprietary and app-locked; "
    "this probe reports them incompatible, and uploads are checked "
    "then discarded — never executed or stored."
)

#: Formats this workflow can consume (via the RVE backend by model
#: name, or via an operator-supplied upscaler command).
MODEL_PROBE_FORMATS = (
    "safetensors",
    "PyTorch .pth/.pt (zip container)",
    "ONNX",
    "ncnn .param + .bin pair",
)

#: Container extensions that belong to licensed desktop apps and
#: cannot run in this headless OSS workflow.
_PROPRIETARY_EXTS = {
    ".tz": "Topaz app-managed model container (licensed app only)",
    ".engine": "serialized TensorRT engine (GPU/runtime-locked)",
    ".trt": "serialized TensorRT engine (GPU/runtime-locked)",
    ".plan": "serialized TensorRT plan (GPU/runtime-locked)",
}

#: Human-readable blocked (proprietary-locked) format labels.
PROPRIETARY_FORMATS = (
    ".tz — Topaz app-managed model container",
    ".engine/.trt/.plan — serialized TensorRT engine (GPU-locked)",
)

#: Runbook model filenames recognised by exact basename.
RECOGNIZED_MODELS = frozenset(runbook.UPSCALE_MODELS) | frozenset(
    runbook.INTERPOLATE_MODELS)

_SCALE_RE = re.compile(r"(?<![0-9])([1-4])x(?![0-9])")
_ANIME_TOKENS = ("anime", "spanimation", "waifu", "cugan", "animajai")

_MAX_HEADER_BYTES = 32 * 1024 * 1024  # sanity cap for safetensors JSON

_WORKFLOW_NOTE = (
    "SR files probed here are per-frame image upscalers; applied to "
    "video they run frame-by-frame via the backend/operator command, "
    "so temporal flicker is possible — that is inherent to per-frame "
    "models (RESEARCH §13.2), not a probe failure."
)


def _scale_guess(filename: str):
    match = _SCALE_RE.search(filename.lower())
    return int(match.group(1)) if match else None


def _base_report(filename: str, size_bytes) -> dict:
    return {
        "filename": filename,
        "size_bytes": size_bytes,
        "format": None,
        "verdict": "unknown",
        "reasons": [],
        "needs": [],
        "scale_guess": _scale_guess(filename),
        "anime_hint": any(tok in filename.lower()
                          for tok in _ANIME_TOKENS),
        "recognized_runbook_model": filename in RECOGNIZED_MODELS,
        "tensor_count": None,
        "pickle_container": False,
        "workflow_note": _WORKFLOW_NOTE,
        "license_note": LICENSE_NOTE,
    }


def _finish(report: dict) -> dict:
    """Runbook-name recognition overrides the format verdict."""
    if report["recognized_runbook_model"]:
        report["verdict"] = "recognized_runbook_model"
        report["reasons"].append(
            "exact runbook model name — select it in the "
            "upscale/interpolate model dropdown; the RVE backend "
            "downloads/loads it, so uploading a copy is unnecessary")
        report["needs"] = [
            "an RVE backend configured on this slot (see drive info)"]
    return report


def _proprietary(report: dict, why: str) -> dict:
    report["verdict"] = "proprietary_locked"
    report["format"] = why
    report["reasons"].append(
        f"{why}: licensed-app-only format; this open-source workflow "
        "cannot run it (RESEARCH §15.1/§16.3)")
    report["needs"] = [
        "the vendor's own licensed app on suitable hardware, or an "
        "open-format equivalent model"]
    return _finish(report)


def _safetensors_count(header: bytes):
    """Tensor count from a safetensors JSON header, or None."""
    try:
        meta = json.loads(header.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    return sum(1 for key in meta if key != "__metadata__")


def _zip_info(names) -> tuple[bool, int]:
    """(has_pickle_container, entry_count) from ZIP entry names."""
    pickle = any(n.endswith(".pkl") for n in names)
    return pickle, len(names)


def probe_model_bytes(filename: str, data: bytes) -> dict:
    """Probe an in-memory model file (small files / tests)."""
    name = Path(filename).name
    report = _base_report(name, len(data))
    ext = Path(name).suffix.lower()

    if ext in _PROPRIETARY_EXTS:
        return _proprietary(report, _PROPRIETARY_EXTS[ext])

    if ext == ".safetensors":
        report["format"] = "safetensors"
        if len(data) < 8:
            report["reasons"].append("truncated safetensors header")
            return _finish(report)
        (header_len,) = struct.unpack("<Q", data[:8])
        if header_len < 2 or header_len > _MAX_HEADER_BYTES \
                or 8 + header_len > len(data):
            report["reasons"].append(
                "safetensors header length is implausible/truncated")
            return _finish(report)
        count = _safetensors_count(data[8:8 + header_len])
        if count is None:
            report["reasons"].append("safetensors header is not JSON")
            return _finish(report)
        report["tensor_count"] = count
        report["verdict"] = "compatible"
        report["reasons"].append(
            f"safetensors header parses ({count} tensors); header-only "
            "inspection, no tensor data was loaded")
        report["needs"] = [
            "a safetensors-capable backend/loader, or conversion to "
            ".pth/.onnx for the operator upscaler command"]
        return _finish(report)

    if ext in (".pth", ".pt"):
        report["format"] = "PyTorch .pth/.pt"
        if data[:4] == b"PK\x03\x04":
            try:
                names = zipfile.ZipFile(io.BytesIO(data)).namelist()
            except zipfile.BadZipFile:
                report["reasons"].append("ZIP container is corrupt")
                return _finish(report)
            pickle, entries = _zip_info(names)
            report["pickle_container"] = pickle
            report["tensor_count"] = entries
            if pickle:
                report["verdict"] = "compatible_with_caution"
                report["reasons"].append(
                    "PyTorch ZIP container with pickle entries "
                    f"({entries} entries listed by name only) — the "
                    "probe does not unpickle; only load inside your "
                    "own trusted backend process")
            else:
                report["verdict"] = "compatible"
                report["reasons"].append(
                    f"PyTorch ZIP container without pickle entries "
                    f"({entries} entries listed by name only)")
            report["needs"] = [
                "PyTorch backend: the RVE backend by model name if "
                "recognised, otherwise an operator upscaler command"]
        else:
            report["pickle_container"] = True
            report["verdict"] = "compatible_with_caution"
            report["reasons"].append(
                "legacy (non-ZIP) PyTorch pickle container — the probe "
                "does not unpickle; only load inside your own trusted "
                "backend process")
            report["needs"] = [
                "PyTorch backend: the RVE backend by model name if "
                "recognised, otherwise an operator upscaler command"]
        return _finish(report)

    if ext == ".onnx":
        report["format"] = "ONNX"
        report["verdict"] = "compatible"
        report["reasons"].append(
            "ONNX container recognised by extension (probe creates "
            "no session and runs no graph)")
        report["needs"] = [
            "onnxruntime, or conversion to ncnn via an operator command"]
        return _finish(report)

    if ext in (".param", ".bin"):
        report["format"] = "ncnn (.param/.bin)"
        ncnn_ok = data[:7] == b"7767517" if ext == ".param" else True
        report["verdict"] = "compatible_with_caution"
        report["reasons"].append(
            "ncnn weights need their matching .param/.bin pair"
            + ("" if ncnn_ok else " (param magic not seen in-file)")
            + "; pairing cannot be verified from one uploaded file")
        report["needs"] = [
            "the matching ncnn pair file",
            "an ncnn runtime binary (e.g. *-ncnn-vulkan) wired as the "
            "operator upscaler command"]
        return _finish(report)

    report["reasons"].append(
        "unrecognised extension/container; this workflow loads "
        "safetensors, PyTorch .pth/.pt, ONNX, or ncnn pairs")
    return _finish(report)


def probe_model_file(path, pair_path=None, filename=None) -> dict:
    """Probe a model file on disk, reading headers only.

    ``pair_path`` optionally names the sibling ncnn file to verify a
    ``.param``/``.bin`` pair; without it, a sibling with the other
    extension next to ``path`` counts as the pair. ``filename``
    overrides the reported basename/extension (upload spools).
    """
    path = Path(path)
    name = Path(filename).name if filename else path.name
    size = path.stat().st_size
    report = _base_report(name, size)
    ext = Path(name).suffix.lower()

    if ext in _PROPRIETARY_EXTS:
        return _proprietary(report, _PROPRIETARY_EXTS[ext])

    if ext == ".safetensors":
        report["format"] = "safetensors"
        with open(path, "rb") as fh:
            head = fh.read(8)
            if len(head) < 8:
                report["reasons"].append("truncated safetensors header")
                return _finish(report)
            (header_len,) = struct.unpack("<Q", head)
            if header_len < 2 or header_len > _MAX_HEADER_BYTES \
                    or 8 + header_len > size:
                report["reasons"].append(
                    "safetensors header length is implausible/truncated")
                return _finish(report)
            count = _safetensors_count(fh.read(header_len))
        if count is None:
            report["reasons"].append("safetensors header is not JSON")
            return _finish(report)
        report["tensor_count"] = count
        report["verdict"] = "compatible"
        report["reasons"].append(
            f"safetensors header parses ({count} tensors); header-only "
            "inspection, no tensor data was loaded")
        report["needs"] = [
            "a safetensors-capable backend/loader, or conversion to "
            ".pth/.onnx for the operator upscaler command"]
        return _finish(report)

    if ext in (".pth", ".pt"):
        report["format"] = "PyTorch .pth/.pt"
        with open(path, "rb") as fh:
            magic = fh.read(4)
        if magic == b"PK\x03\x04":
            try:
                names = zipfile.ZipFile(path).namelist()
            except zipfile.BadZipFile:
                report["reasons"].append("ZIP container is corrupt")
                return _finish(report)
            pickle, entries = _zip_info(names)
            report["pickle_container"] = pickle
            report["tensor_count"] = entries
            if pickle:
                report["verdict"] = "compatible_with_caution"
                report["reasons"].append(
                    "PyTorch ZIP container with pickle entries "
                    f"({entries} entries listed by name only) — the "
                    "probe does not unpickle; only load inside your "
                    "own trusted backend process")
            else:
                report["verdict"] = "compatible"
                report["reasons"].append(
                    f"PyTorch ZIP container without pickle entries "
                    f"({entries} entries listed by name only)")
        else:
            report["pickle_container"] = True
            report["verdict"] = "compatible_with_caution"
            report["reasons"].append(
                "legacy (non-ZIP) PyTorch pickle container — the probe "
                "does not unpickle; only load inside your own trusted "
                "backend process")
        report["needs"] = [
            "PyTorch backend: the RVE backend by model name if "
            "recognised, otherwise an operator upscaler command"]
        return _finish(report)

    if ext == ".onnx":
        report["format"] = "ONNX"
        report["verdict"] = "compatible"
        report["reasons"].append(
            "ONNX container recognised by extension (probe creates "
            "no session and runs no graph)")
        report["needs"] = [
            "onnxruntime, or conversion to ncnn via an operator command"]
        return _finish(report)

    if ext in (".param", ".bin"):
        report["format"] = "ncnn (.param/.bin)"
        with open(path, "rb") as fh:
            head = fh.read(64)
        ncnn_ok = head[:7] == b"7767517" if ext == ".param" else True
        other = ".bin" if ext == ".param" else ".param"
        sibling = Path(pair_path) if pair_path else \
            path.with_suffix(other)
        pair_found = sibling.is_file()
        if pair_found and ncnn_ok:
            report["verdict"] = "compatible"
            report["reasons"].append(
                f"ncnn pair verified ({name} + {sibling.name})")
        else:
            report["verdict"] = "compatible_with_caution"
            report["reasons"].append(
                "ncnn weights need their matching .param/.bin pair"
                + ("" if ncnn_ok else " (param magic not seen)")
                + ("; sibling pair file not found next to the upload"
                   if not pair_found else ""))
        report["needs"] = [
            "the matching ncnn pair file",
            "an ncnn runtime binary (e.g. *-ncnn-vulkan) wired as the "
            "operator upscaler command"]
        return _finish(report)

    report["reasons"].append(
        "unrecognised extension/container; this workflow loads "
        "safetensors, PyTorch .pth/.pt, ONNX, or ncnn pairs")
    return _finish(report)
