
"""Standalone manga/manhwa still-image upscaling.

The package has no video encoding, interpolation, or frame-generation
API.  FFmpeg and learned upscaler backends are external runtime
requirements; model weights are not bundled.
"""
from . import image_upscale, lint, runbook
from .ffmpeg import find_ffmpeg, probe_output, scale_filter
from .image_upscale import ImageBuild, build_image_upscale, make_cbz

__version__ = "0.1.0"

__all__ = [
    "ImageBuild", "build_image_upscale", "find_ffmpeg", "image_upscale",
    "lint", "make_cbz", "probe_output", "runbook", "scale_filter",
]
