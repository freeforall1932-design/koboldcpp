"""JSON config loader for the standalone harness (BACKLOG B-4).

One file format, two views:

* :func:`load_cli_defaults` — maps ``config.example.json``-shaped files
  (``endpoints`` / ``execution`` / ``preservation`` blocks) **and** flat
  CLI-flag keys onto batch-CLI defaults.
* :func:`load_slot_defaults` — maps the ``slot`` block (D-6) onto
  ``redraw_harness.server`` defaults: host/port/token.

Precedence in both mains: **explicit flag > config file > built-in
default**. The file is applied with ``argparse.set_defaults`` before
parsing, so any flag the user actually typed always wins.

Strictness: unknown top-level keys and unknown keys inside the blocks we
parse are rejected (:class:`ConfigError` → exit code 2) so a typo fails
fast instead of silently falling back to defaults. The illustrative
``config.example.json`` must load cleanly — that is asserted in tests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["ConfigError", "load_cli_defaults", "load_slot_defaults"]


class ConfigError(Exception):
    """Invalid config file; mains map this to exit code 2."""


# Flat (CLI-flag-shaped) keys and their expected types.
_FLAT_STR = {
    "url", "workflow", "image_node", "output_node", "prompt_node", "prompt",
    "vision_url", "vision_model",
}
_FLAT_INT = {"retries", "context_px", "margin_px"}
_FLAT_FLOAT = {"timeout", "feather_px", "vision_timeout",
               "min_suggestion_confidence"}
_FLAT_BOOL = {"force", "authorize_suggested_masks"}
_MODES = {"bar", "mosaic", "blur", "manual"}
_ENDPOINTS = {"kobold", "comfy"}
_ADAPTERS = {
    "kobold": "kobold", "koboldcpp": "kobold", "a1111": "kobold",
    "comfy": "comfy", "comfyui": "comfy",
}

_KNOWN_TOP = (
    {"schema_version", "offline_only", "slot", "endpoints", "execution",
     "preservation", "mode", "endpoint", "host", "port", "token"}
    | _FLAT_STR | _FLAT_INT | _FLAT_FLOAT | _FLAT_BOOL
)
_KNOWN_NESTED = {
    "slot": {"host", "port", "token", "cors_origin", "note"},
    "endpoints": {"vision", "inpaint"},
    "endpoints.inpaint": {"url", "adapter", "optional", "workflow",
                          "image_node", "output_node", "prompt_node", "prompt"},
    "endpoints.vision": {"url", "adapter", "optional", "model"},
    "execution": {"mode", "max_concurrent_jobs", "timeout_seconds", "retries"},
    "preservation": {"mask_policy", "context_is_read_only", "feather",
                     "verify_unmasked_pixels", "output_format",
                     "context_px", "margin_px", "feather_px"},
}


# -------------------------------------------------------------------------- primitives
# --------------------------------------------------------------------------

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


def _obj(data: dict, key: str, where: str) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}.{key} must be a JSON object")
    return value


def _str(data: dict, key: str, where: str) -> str | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}.{key} must be a non-empty string")
    return value


def _num(data: dict, key: str, where: str, *, integer: bool = False):
    if key not in data:
        return None
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where}.{key} must be a number")
    if integer:
        if isinstance(value, float) and not value.is_integer():
            raise ConfigError(f"{where}.{key} must be an integer")
        return int(value)
    return float(value)


def _bool(data: dict, key: str, where: str) -> bool | None:
    if key not in data:
        return None
    value = data[key]
    if not isinstance(value, bool):
        raise ConfigError(f"{where}.{key} must be true or false")
    return value


def _choice(data: dict, key: str, where: str, allowed: set[str]) -> str | None:
    value = _str(data, key, where)
    if value is None:
        return None
    if value not in allowed:
        raise ConfigError(
            f"{where}.{key}: {value!r} not one of {sorted(allowed)}"
        )
    return value


# -------------------------------------------------------------------------- CLI view
# --------------------------------------------------------------------------

def load_cli_defaults(path: Path | str) -> dict[str, Any]:
    """Return ``{argparse-default: value}`` for the batch CLI.

    Flat keys (direct flag names) win over the illustrative blocks, so a
    config can either mirror ``config.example.json`` or list plain flags.
    """
    data = _read(path)
    _reject_unknown(data, "<top>")
    out: dict[str, Any] = {}

    # -- illustrative blocks (lower-precedence fallback layer) --
    endpoints = _obj(data, "endpoints", "<top>")
    _reject_unknown(endpoints, "endpoints")
    inpaint = _obj(endpoints, "inpaint", "endpoints")
    _reject_unknown(inpaint, "endpoints.inpaint")
    if "url" in inpaint:
        out["url"] = _str(inpaint, "url", "endpoints.inpaint")
    if "adapter" in inpaint:
        adapter = _choice(inpaint, "adapter", "endpoints.inpaint",
                          set(_ADAPTERS))
        out["endpoint"] = _ADAPTERS[adapter]
    for key in ("workflow", "image_node", "output_node", "prompt_node", "prompt"):
        if key in inpaint:
            out[key] = _str(inpaint, key, "endpoints.inpaint")
    vision = _obj(endpoints, "vision", "endpoints")
    _reject_unknown(vision, "endpoints.vision")
    if "url" in vision:
        out["vision_url"] = _str(vision, "url", "endpoints.vision")
    if "model" in vision:
        out["vision_model"] = _str(vision, "model", "endpoints.vision")

    execution = _obj(data, "execution", "<top>")
    _reject_unknown(execution, "execution")
    # execution.mode is the *scheduler* mode (not the damage --mode); the
    # only implemented value is "sequential", so anything else is an error.
    _choice(execution, "mode", "execution", {"sequential"})
    jobs = _num(execution, "max_concurrent_jobs", "execution", integer=True)
    if jobs is not None and jobs != 1:
        raise ConfigError("execution.max_concurrent_jobs: only 1 (sequential) "
                          "is implemented")
    timeout = _num(execution, "timeout_seconds", "execution")
    if timeout is not None:
        out["timeout"] = timeout
    retries = _num(execution, "retries", "execution", integer=True)
    if retries is not None:
        out["retries"] = retries

    preservation = _obj(data, "preservation", "<top>")
    _reject_unknown(preservation, "preservation")
    for key in ("context_px", "margin_px"):
        value = _num(preservation, key, "preservation", integer=True)
        if value is not None:
            out[key] = value
    feather = _num(preservation, "feather_px", "preservation")
    if feather is not None:
        out["feather_px"] = feather

    # -- flat keys (direct flag names) win over every block --
    if "mode" in data:
        out["mode"] = _choice(data, "mode", "<top>", _MODES)
    if "endpoint" in data:
        out["endpoint"] = _choice(data, "endpoint", "<top>", _ENDPOINTS)
    for key in sorted(_FLAT_STR):
        if key in data:
            out[key] = _str(data, key, "<top>")
    for key in sorted(_FLAT_INT):
        if key in data:
            out[key] = _num(data, key, "<top>", integer=True)
    for key in sorted(_FLAT_FLOAT):
        if key in data:
            out[key] = _num(data, key, "<top>")
    for key in sorted(_FLAT_BOOL):
        if key in data:
            out[key] = _bool(data, key, "<top>")

    return {k: v for k, v in out.items() if v is not None}


# -------------------------------------------------------------------------- slot view
# --------------------------------------------------------------------------

def load_slot_defaults(path: Path | str) -> dict[str, Any]:
    """Return ``{argparse-default: value}`` for ``redraw_harness.server``.

    Reads the ``slot`` block (host/port/token/cors_origin, decision
    D-6); flat ``host``/``port``/``token``/``url`` keys override it.
    """
    data = _read(path)
    _reject_unknown(data, "<top>")
    out: dict[str, Any] = {}

    slot = _obj(data, "slot", "<top>")
    _reject_unknown(slot, "slot")
    host = _str(slot, "host", "slot")
    if host is not None:
        out["host"] = host
    port = _num(slot, "port", "slot", integer=True)
    if port is not None:
        if not 0 <= port <= 65535:
            raise ConfigError(f"slot.port: {port} out of range 0-65535")
        out["port"] = port
    if "token" in slot:
        token = slot["token"]
        if token is not None and (not isinstance(token, str) or not token):
            raise ConfigError("slot.token must be a non-empty string or null")
        out["token"] = token
    if "cors_origin" in slot:
        origins = slot["cors_origin"]
        if isinstance(origins, str):
            origins = [origins]
        if not isinstance(origins, list) or not origins \
                or not all(isinstance(o, str) and o for o in origins):
            raise ConfigError("slot.cors_origin must be a non-empty list "
                              "of origin strings")
        out["cors_origin"] = list(origins)

    if "host" in data:
        out["host"] = _str(data, "host", "<top>")
    if "port" in data:
        port = _num(data, "port", "<top>", integer=True)
        if not 0 <= port <= 65535:
            raise ConfigError(f"port: {port} out of range 0-65535")
        out["port"] = port
    if "token" in data:
        token = data["token"]
        if token is not None and (not isinstance(token, str) or not token):
            raise ConfigError("token must be a non-empty string or null")
        out["token"] = token
    if "url" in data:
        out["url"] = _str(data, "url", "<top>")
    return {k: v for k, v in out.items() if v is not None or k == "token"}
