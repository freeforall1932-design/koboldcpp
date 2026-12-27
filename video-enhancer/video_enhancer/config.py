"""JSON config loader for the video-enhancer side template.

One file format (``config.example.json``), two views, following the
``redraw-harness`` config pattern:

* :func:`load_slot_defaults` — the ``slot`` block (host/port/token)
  onto ``video_enhancer.server`` defaults.
* :func:`load_plan_defaults` — the ``plan`` block: a shipped render
  plan the CLI ``lint``/``build``/``encode`` subcommands can fall back
  to when no plan file is named.

Precedence in the mains: **explicit flag > config file > built-in
default** (applied via ``argparse.set_defaults`` before parsing, so a
flag the user actually typed always wins). Unknown keys are rejected
(:class:`ConfigError` → exit code 2) so a typo fails fast instead of
silently falling back to defaults. The illustrative
``config.example.json`` must load cleanly — asserted in tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["ConfigError", "load_slot_defaults", "load_plan_defaults"]

#: Render-plan fields (mirrors the Dionysus linter's plan vocabulary
#: plus the optional bookkeeping fields the shipped plans carry).
PLAN_KEYS = {
    "name", "description", "mode", "content_type", "quality",
    "backend", "video_encoder", "audio_encoder", "subtitle_encoder",
    "interpolate_model", "interpolate_factor", "upscale_model",
    "scene_detect_method", "scene_detect_threshold",
    "output_container", "free_disk_gb", "output_size_gb", "is_4k",
    "two_gpu", "expected_parts", "nvenc_ok",
    "input_width", "input_height", "model_sha256",
}
_KNOWN_TOP = {"schema_version", "slot", "plan"}
_KNOWN_NESTED = {
    "slot": {"host", "port", "token", "note",
             "jobs_dir", "max_upload_mb",
             "backend_py", "models_dir", "cors_origin"},
    "plan": PLAN_KEYS,
}


class ConfigError(Exception):
    """Invalid config file; mains map this to exit code 2."""


def _read(path: Path | str) -> dict:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a JSON object")
    return data


def _reject_unknown(data: dict, where: str) -> None:
    known = _KNOWN_TOP if where == "<top>" else _KNOWN_NESTED[where]
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(unknown)}")


def _obj(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{key} must be a JSON object")
    return value


def load_slot_defaults(path: Path | str) -> dict[str, Any]:
    """``slot`` block → argparse defaults for ``server.main``."""
    data = _read(path)
    _reject_unknown(data, "<top>")
    slot = _obj(data, "slot")
    _reject_unknown(slot, "slot")
    defaults: dict[str, Any] = {}
    if "host" in slot:
        if not isinstance(slot["host"], str) or not slot["host"]:
            raise ConfigError("slot.host must be a non-empty string")
        defaults["host"] = slot["host"]
    if "port" in slot:
        port = slot["port"]
        if isinstance(port, bool) or not isinstance(port, int) \
                or not (0 <= port <= 65535):
            raise ConfigError("slot.port must be an integer in 0..65535")
        defaults["port"] = port
    if "token" in slot:
        if not isinstance(slot["token"], str):
            raise ConfigError("slot.token must be a string")
        defaults["token"] = slot["token"] or None
    for key in ("jobs_dir", "backend_py", "models_dir"):
        if key in slot:
            if not isinstance(slot[key], str) or not slot[key]:
                raise ConfigError(f"slot.{key} must be a non-empty string")
            defaults[key] = slot[key]
    if "max_upload_mb" in slot:
        cap = slot["max_upload_mb"]
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) \
                or cap <= 0:
            raise ConfigError("slot.max_upload_mb must be a positive number")
        defaults["max_upload_mb"] = float(cap)
    if "cors_origin" in slot:
        origins = slot["cors_origin"]
        if isinstance(origins, str):
            origins = [origins]
        if not isinstance(origins, list) or not origins \
                or not all(isinstance(o, str) and o for o in origins):
            raise ConfigError("slot.cors_origin must be a non-empty list "
                              "of origin strings")
        defaults["cors_origin"] = list(origins)
    return defaults


def load_plan_defaults(path: Path | str) -> dict:
    """``plan`` block → a render-plan dict ({} when the file has none)."""
    data = _read(path)
    _reject_unknown(data, "<top>")
    plan = _obj(data, "plan")
    _reject_unknown(plan, "plan")
    return dict(plan)
