"""Approved-mask handling: the only region any endpoint may ever write.

A mask is a Pillow image in mode ``L`` at the same size as the artwork:
``0`` = protected, ``255`` = editable. Intermediate values are allowed only
inside the already-approved region (feather), never as a way to widen it.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

__all__ = [
    "MaskError",
    "binary",
    "expand",
    "feather_inside",
    "from_alpha",
    "from_rectangle",
    "load",
    "validate",
]


class MaskError(ValueError):
    """A mask is missing, wrong-sized, or in an unsupported mode."""


def validate(mask: Image.Image, size: tuple[int, int]) -> Image.Image:
    """Return ``mask`` as mode ``L`` or raise :class:`MaskError`."""
    if not isinstance(mask, Image.Image):
        raise MaskError(f"mask must be a PIL image, got {type(mask)!r}")
    if mask.mode != "L":
        raise MaskError(f"mask must be mode 'L', got {mask.mode!r}")
    if mask.size != tuple(size):
        raise MaskError(f"mask size {mask.size} does not match image size {tuple(size)}")
    return mask


def to_binary(mask: Image.Image) -> Image.Image:
    """Collapse any nonzero mask to strict ``0``/``255`` (approved = nonzero)."""
    return mask.point(lambda v: 255 if v > 0 else 0, mode="L")


def binary(mask: Image.Image) -> Image.Image:
    """Public alias of :func:`to_binary`."""
    return to_binary(mask)


def from_rectangle(
    size: tuple[int, int], box: tuple[int, int, int, int]
) -> Image.Image:
    """Build an ``L`` mask of ``size`` with rectangle ``box``=(left, top, right, bottom).

    The box is clipped to the image bounds; a fully outside box yields an
    empty mask rather than raising.
    """
    left, top, right, bottom = (int(v) for v in box)
    left, top = max(0, left), max(0, top)
    right, bottom = min(size[0], right), min(size[1], bottom)
    mask = Image.new("L", tuple(size), 0)
    if right > left and bottom > top:
        # Pillow rectangles are inclusive; the box contract is half-open.
        ImageDraw.Draw(mask).rectangle(
            [left, top, right - 1, bottom - 1], fill=255
        )
    return mask


def from_alpha(image: Image.Image, threshold: int = 8) -> Image.Image:
    """Derive an irregular mask from an RGBA image's alpha channel.

    Pixels whose alpha exceeds ``threshold`` become editable (255). This is how
    a user-supplied selection or a pre-drawn damage region becomes a mask.
    """
    if image.mode != "RGBA":
        raise MaskError(f"from_alpha needs mode 'RGBA', got {image.mode!r}")
    if not 0 <= threshold <= 255:
        raise MaskError(f"threshold must be 0..255, got {threshold}")
    return image.getchannel("A").point(
        lambda v: 255 if v > threshold else 0, mode="L"
    )


def load(path: str | Path) -> Image.Image:
    """Load a mask file. Accepts ``L``/``1``/``LA``/``RGBA`` (alpha is used)."""
    with Image.open(path) as im:
        im.load()
        if im.mode in ("L", "1"):
            return im.convert("L")
        if im.mode == "LA":
            return im.getchannel("A")
        if im.mode == "RGBA":
            return im.getchannel("A")
        raise MaskError(
            f"unsupported mask mode {im.mode!r} in {path}; save the mask as "
            "grayscale or RGBA (alpha = editable)"
        )


def expand(mask: Image.Image, margin_px: int) -> Image.Image:
    """Grow the approved region by ``margin_px`` pixels (square dilation).

    This is the *explicitly allowed margin*: it must be passed deliberately by
    the caller, never applied silently. ``margin_px <= 0`` returns a copy.
    """
    margin_px = int(margin_px)
    if margin_px < 0:
        raise MaskError(f"margin_px must be >= 0, got {margin_px}")
    if margin_px == 0:
        return mask.copy()
    size = 2 * margin_px + 1
    return mask.filter(ImageFilter.MaxFilter(size))


def feather_inside(mask: Image.Image, radius_px: float) -> Image.Image:
    """Soften mask edges without ever growing outside ``mask``.

    Blurs, then clamps with a per-pixel minimum against the original mask, so
    the result is elementwise ``<= mask``: feathering can only reduce the
    editable region, never widen it.
    """
    radius_px = float(radius_px)
    if radius_px < 0:
        raise MaskError(f"radius_px must be >= 0, got {radius_px}")
    if radius_px == 0:
        return mask.copy()
    blurred = mask.filter(ImageFilter.GaussianBlur(radius_px))
    return ImageChops.darker(blurred, mask)
