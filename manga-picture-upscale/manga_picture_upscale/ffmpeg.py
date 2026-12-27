
"""FFmpeg discovery, lanczos scaling, and still-image verification.

The FFmpeg executable is an external dependency.  A caller may supply its
path explicitly or through ``FFMPEG_BIN``/``FFMPEG``; an ``imageio-ffmpeg``
wheel can provide it when installed.  No model or upscaler is bundled here.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path


def model_filename(name) -> str:
    """Return the basename of a model filename or download URL."""
    return str(name or "").rsplit("/", 1)[-1]


def scale_factor_from_upscale_model(name) -> int | None:
    """Extract an integer scale from a conventional model filename."""
    match = re.match(r"(?:up)?([0-9]+)x", model_filename(name))
    return int(match.group(1)) if match else None


def scale_filter(factor) -> str | None:
    """Return a lanczos scale filter, or ``None`` for 1x/unknown factors."""
    try:
        value = int(factor)
    except (TypeError, ValueError):
        return None
    if value <= 1:
        return None
    return f"scale=iw*{value}:ih*{value}:flags=lanczos"


def find_ffmpeg(explicit=None) -> str | None:
    """Locate FFmpeg, without treating it or model weights as bundled."""
    for candidate in (explicit, os.environ.get("FFMPEG_BIN"),
                      os.environ.get("FFMPEG")):
        if candidate:
            return str(candidate)
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # type: ignore[import-not-found]
        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return None


def find_ffprobe(explicit=None) -> str | None:
    """Locate ffprobe explicitly or on PATH; None when unavailable."""
    for candidate in (explicit, os.environ.get("FFPROBE")):
        if candidate:
            return str(candidate)
    return shutil.which("ffprobe")


def _run(argv, timeout=120):
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout)


def _run_checked(argv, timeout=300):
    proc = _run(argv, timeout=timeout)
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-10:])
        raise RuntimeError(
            f"command failed ({proc.returncode}): {shlex.join(argv)}\n{tail}")
    return proc


def parse_image_stream_info(stderr_text) -> dict:
    """Parse FFmpeg's image stream banner into width/height/format fields."""
    info: dict = {}
    line = re.search(r"Video:.*", stderr_text or "")
    if line:
        text = line.group(0)
        codec = re.search(r"Video:\s*(\w+)", text)
        if codec:
            info["codec_name"] = codec.group(1)
        pix_fmt = re.search(r"Video:[^,]*,\s*([A-Za-z0-9_]+)\s*[,(]", text)
        if pix_fmt:
            info["pix_fmt"] = pix_fmt.group(1)
        dims = re.search(r"\b(\d{1,5})x(\d{1,5})\b", text)
        if dims:
            info["width"] = int(dims.group(1))
            info["height"] = int(dims.group(2))
    return info


def probe_output(ffmpeg, path) -> dict:
    """Probe a still image using ``ffmpeg -i``; no ffprobe is required."""
    try:
        proc = _run([str(ffmpeg), "-i", str(path)], timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"cannot probe {path}: {exc}") from exc
    text = (proc.stderr or "") + (proc.stdout or "")
    info = parse_image_stream_info(text)
    duration = re.search(r"Duration:\s*(\d+):(\d+):([0-9.]+)", text)
    if duration:
        hours, minutes, seconds = duration.groups()
        info["duration_seconds"] = (
            int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    info["path"] = str(path)
    try:
        info["size_bytes"] = Path(path).stat().st_size
    except OSError:
        info["size_bytes"] = None
    return info
