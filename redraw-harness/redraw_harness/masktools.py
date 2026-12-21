"""Mask editing primitives (CP-7 / D-11): the drawing tools themselves.

Pure Pillow operations on ``L`` masks — no browser, no Tk, no network —
so every stroke the user draws in the review app runs through code the
unit tests exercise directly (house pattern: keep the logic out of the
GUI shell, same as magnet-excavator).

Coordinates are image pixels. All mutators edit ``mask`` in place and
return it for chaining. Rasterization is deterministic, which is what
makes undo-by-snapshot and HTTP-level tests possible.
"""

from __future__ import annotations

from PIL import Image, ImageDraw

__all__ = [
    "MaskHistory",
    "blank",
    "mask_bbox",
    "polygon",
    "stroke",
]


def blank(size: tuple[int, int]) -> Image.Image:
    """A fresh empty ``L`` mask at ``size`` (all pixels excluded)."""
    return Image.new("L", size, 0)


def mask_bbox(mask: Image.Image) -> tuple[int, int, int, int] | None:
    """Bounding box of all non-zero (approved) pixels, or None if empty."""
    return mask.getbbox()


def stroke(
    mask: Image.Image,
    points: list[tuple[float, float]],
    radius: float,
    value: int = 255,
) -> Image.Image:
    """Stamp a circular brush along a polyline (the highlighter/eraser).

    ``points`` is the captured drag path; consecutive points are
    interpolated at ~radius/2 spacing so a fast drag leaves no gaps.
    A single point stamps one dot (click without drag).
    """
    if not points:
        return mask
    radius = max(1.0, float(radius))
    draw = ImageDraw.Draw(mask)
    r = radius

    def stamp(x: float, y: float) -> None:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=value)

    stamp(*points[0])
    spacing = max(1.0, r / 2.0)
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        dist = (dx * dx + dy * dy) ** 0.5
        steps = int(dist // spacing)
        for s in range(1, steps + 1):
            t = (s * spacing) / dist if dist else 0.0
            stamp(x0 + dx * t, y0 + dy * t)
        stamp(x1, y1)
    return mask


def polygon(
    mask: Image.Image,
    points: list[tuple[float, float]],
    value: int = 255,
) -> Image.Image:
    """Fill a lasso selection (≥3 points) into the mask."""
    if len(points) < 3:
        raise ValueError("lasso needs at least 3 points")
    draw = ImageDraw.Draw(mask)
    draw.polygon([(float(x), float(y)) for x, y in points], fill=value)
    return mask


class MaskHistory:
    """Bounded snapshot undo for one page's working mask.

    Call :meth:`remember` *before* each mutation; :meth:`undo` returns
    the previous snapshot (a copy) or None when nothing is recorded.
    """

    def __init__(self, depth: int = 16) -> None:
        self.depth = depth
        self._stack: list[Image.Image] = []

    def remember(self, mask: Image.Image) -> None:
        self._stack.append(mask.copy())
        if len(self._stack) > self.depth:
            del self._stack[0]

    def undo(self) -> Image.Image | None:
        if not self._stack:
            return None
        return self._stack.pop()

    def clear(self) -> None:
        self._stack.clear()

    def __len__(self) -> int:
        return len(self._stack)
