"""Crop, composite, and the outside-mask pixel-difference guarantee.

Everything here works on canonical RGBA images of identical size. The
compositor may read a wider context crop, but it can only ever *write* where
the approved (possibly feathered) mask is nonzero; :func:`verify` then proves
zero decoded-pixel differences outside the approved region.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageChops

from .mask import to_binary, validate

__all__ = [
    "Crop",
    "PreservationError",
    "Verification",
    "apply",
    "canonicalize",
    "crop_with_context",
    "require_preserved",
    "verify",
]


class PreservationError(RuntimeError):
    """Verification found decoded-pixel changes outside the approved mask."""


def canonicalize(image: Image.Image) -> Image.Image:
    """Return an RGBA view with EXIF orientation applied.

    Every comparison and export in the harness uses this canonical form, so
    "unchanged" always means "unchanged as the viewer sees it".
    """
    from PIL import ImageOps

    return ImageOps.exif_transpose(image).convert("RGBA")


@dataclass(frozen=True)
class Crop:
    """A read-only context window around the mask plus its mask slice."""

    box: tuple[int, int, int, int]  # (left, top, right, bottom), half-open
    image: Image.Image
    mask: Image.Image

    @property
    def size(self) -> tuple[int, int]:
        return (self.box[2] - self.box[0], self.box[3] - self.box[1])


def crop_with_context(
    image: Image.Image, mask: Image.Image, context_px: int = 0
) -> Crop:
    """Cut ``image`` around the mask's bbox grown by ``context_px``.

    The context pixels are returned for the endpoint to *look at*; they are
    not permission to edit them (see :func:`apply`). Raises
    :class:`~redraw_harness.mask.MaskError` for a wrong-sized mask and
    ``ValueError`` for an empty mask.
    """
    validate(mask, image.size)
    context_px = int(context_px)
    if context_px < 0:
        raise ValueError(f"context_px must be >= 0, got {context_px}")
    bbox = mask.getbbox()
    if bbox is None:
        raise ValueError("mask is empty; nothing to crop")
    left = max(0, bbox[0] - context_px)
    top = max(0, bbox[1] - context_px)
    right = min(image.size[0], bbox[2] + context_px)
    bottom = min(image.size[1], bbox[3] + context_px)
    box = (left, top, right, bottom)
    return Crop(
        box=box,
        image=image.crop(box),
        mask=mask.crop(box),
    )


def apply(
    original: Image.Image,
    generated: Image.Image,
    approved_mask: Image.Image,
) -> Image.Image:
    """Composite ``generated`` over ``original`` strictly inside the mask.

    ``generated`` must be the same size as ``original``. Pixels where
    ``approved_mask`` is 0 come from ``original`` byte-for-byte; feathered
    (intermediate) mask values blend, but only inside the already-approved
    region. Returns a new image; inputs are not modified.
    """
    validate(approved_mask, original.size)
    if generated.size != original.size:
        raise ValueError(
            f"generated size {generated.size} != original {original.size}"
        )
    if original.mode != "RGBA" or generated.mode != "RGBA":
        raise ValueError("apply() requires canonical RGBA images")
    return Image.composite(generated, original, approved_mask)


def _changed_map(before: Image.Image, after: Image.Image) -> Image.Image:
    """0/255 map of pixels whose decoded RGBA differs between the two."""
    diff = ImageChops.difference(before, after)
    changed: Image.Image | None = None
    for band in diff.split():
        hit = band.point(lambda v: 255 if v else 0, mode="L")
        changed = hit if changed is None else ImageChops.lighter(changed, hit)
    assert changed is not None  # RGBA always splits to four bands
    return changed


@dataclass(frozen=True)
class Verification:
    """Pixel-difference result of a repair against its approved mask."""

    changed_outside: int
    changed_inside: int
    outside_bbox: tuple[int, int, int, int] | None

    @property
    def ok(self) -> bool:
        return self.changed_outside == 0


def verify(
    original: Image.Image,
    result: Image.Image,
    approved_mask: Image.Image,
) -> Verification:
    """Count decoded-pixel differences inside and outside the approved mask.

    Both images are canonicalized first. ``ok`` is true only when **zero**
    pixels outside the approved (nonzero) mask changed — the harness's hard
    contract. This is a proof about decoded pixels, not file bytes.
    """
    before = canonicalize(original)
    after = canonicalize(result)
    if before.size != after.size:
        raise ValueError(
            f"size mismatch: original {before.size} vs result {after.size}"
        )
    validate(approved_mask, before.size)
    approved = to_binary(approved_mask)
    changed = _changed_map(before, after)
    zero = Image.new("L", before.size, 0)
    outside = Image.composite(zero, changed, approved)  # 0 where approved
    inside = Image.composite(changed, zero, approved)  # changed where approved
    hist_out = outside.histogram()
    hist_in = inside.histogram()
    return Verification(
        changed_outside=sum(hist_out[1:]),
        changed_inside=sum(hist_in[1:]),
        outside_bbox=outside.getbbox(),
    )


def require_preserved(
    original: Image.Image,
    result: Image.Image,
    approved_mask: Image.Image,
) -> Verification:
    """Like :func:`verify` but raise :class:`PreservationError` on any violation."""
    check = verify(original, result, approved_mask)
    if not check.ok:
        raise PreservationError(
            f"{check.changed_outside} pixel(s) changed outside the approved "
            f"mask; first violation at bbox {check.outside_bbox}"
        )
    return check
