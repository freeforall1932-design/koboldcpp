
"""Standalone still-image upscaling — manga pages and manhwa strips.

This module belongs to the independent ``manga-picture-upscale`` package.  It builds
command lines; the caller decides whether to run them (the CLI's ``image`` and
``images`` subcommands are the executors).  Video encoding, video upscaling,
and frame interpolation remain in ``video-enhancer``.

Two upscaling paths, neither of which vendors a model:

* **FFmpeg lanczos** (default): ``scale=iw*N:ih*N:flags=lanczos``.
  Always available wherever ffmpeg is, exact and testable — but it is a
  resize, not a learned upscale. Honest labelling matters: a 2×
  lanczos page is bigger, not restored.
* **Caller-supplied upscaler command**: a plan/CLI
  ``upscale_command`` template with ``{input}``/``{output}``
  placeholders, e.g.
  ``realesrgan-ncnn-vulkan -i {input} -o {output} -n anime`` or a
  waifu2x/Real-ESRGAN python invocation. The template stays agnostic
  about which learned upscaler the owner runs; the model *name* in a
  plan (AnimeJaNai, SPAN/Nomos, …) documents intent, the command is
  what actually runs. Templates may also carry a ``{model}``
  placeholder, substituted from the caller's validated model choice
  (HTTP/CLI callers) — that is how a *specific* anime/manga/manhwa model
  reaches a fixed operator command per upload, without uploaders ever
  supplying command text.

For manhwa — very tall colour strips, often 10k+ px — whole-image
upscaling is the documented OOM path (the same reason the video
runbook splits on disk/VRAM limits). :func:`build_image_upscale` with
``strip_height`` slices the image into horizontal bands (optionally
with ``overlap`` for learned upscalers, whose tile edges are trimmed
back off at stitch time), upscales each band, and stitches with an
ffmpeg ``vstack``. One B&W manga page and one manhwa episode are the
same batch shape: ``images`` walks a folder, skips outputs that
already exist (use ``--force`` to reprocess), writes a ``report.json``,
and can pack the results into a ``.cbz`` archive
(stdlib ``zipfile``).

Boundary with ``redraw-harness/``: upscaling is a whole-image
operation. It must never be wired *inside* redraw's mask pipeline,
whose contract is byte-identical pixels outside the approved mask.
Run upscale as its own before/after step on the file, not inside a
mask repair.
"""

from __future__ import annotations

import re
import shlex
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .ffmpeg import scale_filter

__all__ = [
    "IMAGE_EXTENSIONS",
    "IMAGE_OUTPUT_FORMATS",
    "ImageBuild",
    "slice_ranges",
    "build_image_upscale",
    "list_images",
    "make_cbz",
]

#: Still-image inputs the batch walker recognises.
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")

#: Output formats the builders can emit (``.cbz`` via :func:`make_cbz`).
IMAGE_OUTPUT_FORMATS = ("png", "webp", "jpg", "jpeg")

_SUFFIX_FORMAT = {".png": "png", ".webp": "webp", ".jpg": "jpg",
                  ".jpeg": "jpg"}


@dataclass
class ImageBuild:
    """The command sequence that turns one input image into the output."""

    commands: list[list[str]]
    output: str
    scale_factor: int | None
    warnings: list[str] = field(default_factory=list)
    intermediates: list[str] = field(default_factory=list)

    @property
    def command_lines(self) -> list[str]:
        return [shlex.join(argv) for argv in self.commands]


def _format_args(output_path: str, quality=None) -> list[str]:
    fmt = _SUFFIX_FORMAT.get(Path(output_path).suffix.lower(), "png")
    if fmt == "webp":
        if quality is None:
            return ["-c:v", "libwebp", "-lossless", "1"]
        return ["-c:v", "libwebp", "-quality", str(quality)]
    if fmt == "jpg":
        if quality is None:
            return ["-q:v", "3"]
        # Percent -> ffmpeg mjpeg qscale (1 best .. 31 worst).
        q = max(1, min(31, round(1 + (100 - quality) * 0.30)))
        return ["-q:v", str(q)]
    return ["-c:v", "png"]


def _ffmpeg_scale_command(ffmpeg, src, dst, scale_factor,
                          quality=None) -> list[str]:
    argv = [str(ffmpeg), "-y", "-i", str(src)]
    vf = scale_filter(scale_factor)
    if vf:
        argv += ["-vf", vf]
    argv += _format_args(str(dst), quality)
    argv += [str(dst)]
    return argv


def _template_command(template: str, src, dst, model=None) -> list[str]:
    if "{input}" not in template or "{output}" not in template:
        raise ValueError(
            "upscale_command template must contain {input} and {output} "
            f"placeholders, got: {template!r}")
    if "{model}" in template and not model:
        raise ValueError(
            "upscale_command template contains {model} but no model was "
            "supplied (pass model= / --upscale-model, or a drive-thru "
            "upscale_model field)")
    values = {"input": str(src), "output": str(dst), "model": str(model or "")}
    argv = []
    for token in shlex.split(template):
        # Replace in one pass so braces in a legitimate path are not interpreted
        # as another placeholder during a second replacement.
        argv.append(re.sub(r"\{(input|output|model)\}",
                           lambda match: values[match.group(1)], token))
    return argv


def _upscale_one(ffmpeg, src, dst, scale_factor, upscale_command,
                 model=None, quality=None):
    if upscale_command:
        return _template_command(upscale_command, src, dst, model=model)
    return _ffmpeg_scale_command(ffmpeg, src, dst, scale_factor,
                                 quality=quality)


def slice_ranges(height: int, strip_height: int,
                 overlap: int = 0) -> list[tuple[int, int]]:
    """Horizontal ``(y, slice_height)`` bands covering *height* pixels.

    Bands step by ``strip_height - overlap`` so neighbours share
    *overlap* rows (context for learned upscalers; trimmed again at
    stitch time). The last band may be shorter.
    """
    height, strip_height, overlap = int(height), int(strip_height), int(overlap)
    if height <= 0:
        raise ValueError(f"height must be positive, got {height}")
    if strip_height <= 0:
        raise ValueError(f"strip_height must be positive, got {strip_height}")
    if overlap < 0 or overlap >= strip_height:
        raise ValueError(
            f"overlap must be in [0, strip_height), got {overlap} "
            f"for strip_height {strip_height}")
    ranges: list[tuple[int, int]] = []
    step = strip_height - overlap
    y = 0
    while y < height:
        h = min(strip_height, height - y)
        ranges.append((y, h))
        if y + h >= height:
            break
        y += step
    return ranges


def build_image_upscale(
    input_path: str,
    output_path: str,
    *,
    scale_factor=2,
    ffmpeg: str = "ffmpeg",
    strip_height: int | None = None,
    overlap: int = 0,
    upscale_command: str | None = None,
    input_height: int | None = None,
    tile_dir: str | None = None,
    model: str | None = None,
    quality: int | None = None,
) -> ImageBuild:
    """Build the command sequence for one image upscale.

    Without ``strip_height`` this is a single command (ffmpeg lanczos
    or the caller's ``upscale_command`` template). With it, the image
    is sliced into bands of at most ``strip_height`` rows, each band
    is upscaled, and the results are stitched with ``vstack`` —
    ``input_height`` is required then (probe the file first; the CLI
    does). ``overlap`` rows provide context to the upscaler and are trimmed
    from later bands at stitch time so output rows occur exactly once.
    ``tile_dir`` defaults to
    ``<output stem>.tiles/`` beside the output. ``model`` fills a
    ``{model}`` placeholder in ``upscale_command`` (required when the
    template has one; ignored by the lanczos path). ``quality`` is an
    optional JPEG/WebP quality percent 1-100 (the VideoProc-style
    Image Quality slider); PNG ignores it (lossless).
    """
    output_suffix = Path(output_path).suffix.lower()
    if output_suffix not in _SUFFIX_FORMAT:
        raise ValueError(
            f"output must use a still-image extension "
            f"({', '.join(IMAGE_OUTPUT_FORMATS)}), got {output_path!r}")

    warnings: list[str] = []
    if upscale_command and scale_factor is None:
        warnings.append(
            "upscale_command given without a scale factor; overlap "
            "trimming at stitch time assumes 2x — pass scale_factor "
            "to make the trim exact")
        scale_factor = 2
    if scale_factor is not None:
        if isinstance(scale_factor, bool):
            raise ValueError(
                f"scale_factor must be a positive integer, got {scale_factor!r}")
        try:
            factor = int(scale_factor)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                f"scale_factor must be a positive integer, got {scale_factor!r}")
        # Keep integer-like inputs such as ``"2"`` and ``2.0`` compatible,
        # but do not silently truncate a fractional scale.
        if not isinstance(scale_factor, str) and factor != scale_factor:
            raise ValueError(
                f"scale_factor must be a positive integer, got {scale_factor!r}")
        if factor < 1:
            raise ValueError(
                f"scale_factor must be a positive integer, got {scale_factor!r}")
    else:
        factor = None
    if strip_height is not None:
        if isinstance(strip_height, bool):
            raise ValueError(
                f"strip_height must be a positive integer, got {strip_height!r}")
        try:
            strip_height = int(strip_height)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(
                f"strip_height must be a positive integer, got {strip_height!r}")
        if strip_height <= 0:
            raise ValueError(
                f"strip_height must be a positive integer, got {strip_height!r}")
    if strip_height is not None and factor is None:
        raise ValueError("strip_height requires a known positive scale_factor")
    if quality is not None:
        try:
            quality = int(quality)
        except (TypeError, ValueError):
            raise ValueError(
                f"quality must be an integer percent 1-100, got {quality!r}")
        if not 1 <= quality <= 100:
            raise ValueError(
                f"quality must be between 1 and 100, got {quality}")
        out_fmt = _SUFFIX_FORMAT.get(
            Path(output_path).suffix.lower(), "png")
        if out_fmt == "png":
            warnings.append(
                "image quality % applies to JPEG/WebP only; PNG "
                "output is lossless — quality ignored")
        elif upscale_command:
            warnings.append(
                "image quality % applies to the template FFmpeg "
                "path only; the operator upscale command controls "
                "its own output encoding — quality ignored")

    if strip_height is None:
        return ImageBuild(
            commands=[_upscale_one(ffmpeg, input_path, output_path,
                                   factor, upscale_command, model=model,
                                   quality=quality)],
            output=str(output_path), scale_factor=factor,
            warnings=warnings)

    if input_height is None:
        raise ValueError(
            "strip_height needs input_height (probe the image first "
            "so the bands can be planned)")
    ranges = slice_ranges(int(input_height), int(strip_height), int(overlap))
    if len(ranges) == 1:
        return ImageBuild(
            commands=[_upscale_one(ffmpeg, input_path, output_path,
                                   factor, upscale_command, model=model,
                                   quality=quality)],
            output=str(output_path), scale_factor=factor,
            warnings=warnings)

    stem = Path(output_path).stem
    out_suffix = output_suffix
    tiles = Path(tile_dir) if tile_dir else \
        Path(output_path).parent / f"{stem}.tiles"
    commands: list[list[str]] = []
    intermediates: list[str] = []
    upscaled: list[str] = []
    for index, (y, h) in enumerate(ranges):
        tile_in = tiles / f"{stem}.tile{index}.src.png"
        tile_out = tiles / f"{stem}.tile{index}.up{out_suffix}"
        intermediates += [str(tile_in), str(tile_out)]
        upscaled.append(str(tile_out))
        commands.append([str(ffmpeg), "-y", "-i", str(input_path),
                         "-vf", f"crop=iw:{h}:0:{y}",
                         "-c:v", "png", str(tile_in)])
        commands.append(_upscale_one(ffmpeg, tile_in, tile_out,
                                     factor, upscale_command, model=model,
                                     quality=quality))

    # Stitch without dropping or duplicating rows.  Each later band starts
    # ``overlap`` rows before the preceding band's end; that shared context is
    # used by the upscaler but trimmed from its output.  The first band keeps
    # its full contribution and the last band keeps the remaining rows.
    filter_parts: list[str] = []
    labels: list[str] = []
    input_height = int(input_height)
    overlap = int(overlap)
    for index, ((y, h), _path) in enumerate(zip(ranges, upscaled)):
        output_start = 0 if index == 0 else y + overlap
        if index == len(ranges) - 1:
            output_end = input_height
        else:
            output_end = ranges[index + 1][0] + overlap
        crop_y = output_start - y
        keep = output_end - output_start
        if crop_y < 0 or keep <= 0 or crop_y + keep > h:
            raise ValueError(
                f"cannot stitch tile {index}: invalid overlap crop "
                f"(y={y}, h={h}, crop_y={crop_y}, keep={keep})")
        label = f"v{index}"
        if crop_y or keep != h:
            filter_parts.append(
                f"[{index}:v]crop=iw:{keep * factor}:0:{crop_y * factor}[{label}]")
        else:
            filter_parts.append(f"[{index}:v]copy[{label}]")
        labels.append(f"[{label}]")
    filter_parts.append(
        "".join(labels) + f"vstack=inputs={len(upscaled)}[vout]")

    stitch = [str(ffmpeg), "-y"]
    for path in upscaled:
        stitch += ["-i", path]
    stitch += ["-filter_complex", ";".join(filter_parts),
               "-map", "[vout]"]
    stitch += _format_args(str(output_path), quality)
    stitch += [str(output_path)]
    commands.append(stitch)
    return ImageBuild(commands=commands, output=str(output_path),
                      scale_factor=factor, warnings=warnings,
                      intermediates=intermediates)


def list_images(input_dir) -> list[Path]:
    """Sorted still-image files directly inside *input_dir*."""
    directory = Path(input_dir)
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS)


def make_cbz(pages, output_path) -> Path:
    """Pack page files into a ``.cbz`` (zip) archive, names sorted."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted((Path(p) for p in pages), key=lambda p: p.name)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for page in ordered:
            zf.write(page, arcname=page.name)
    return out
