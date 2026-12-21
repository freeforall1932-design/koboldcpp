"""The repair pipeline: load → approve → crop → endpoint → composite → verify → PNG.

Ordering is the contract: verification runs on canonical decoded pixels
*before* anything is written, and :func:`repair_file` never touches the
source file — output always goes to a separate lossless PNG path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .composite import (
    PreservationError,
    Verification,
    apply,
    canonicalize,
    crop_with_context,
    verify,
)
from .endpoints import InpaintEndpoint
from .mask import expand, feather_inside, validate

__all__ = ["PipelineError", "RepairReport", "repair_file", "repair_image"]


class PipelineError(RuntimeError):
    """The pipeline refused to produce an unverified output."""


@dataclass(frozen=True)
class RepairReport:
    """Per-image result record; ``verification.ok`` is the acceptance bit."""

    source: str
    approved_bbox: tuple[int, int, int, int] | None
    context_box: tuple[int, int, int, int]
    endpoint: str
    margin_px: int
    feather_px: float
    verification: Verification
    output: str | None = None

    @property
    def ok(self) -> bool:
        return self.verification.ok


def repair_image(
    original: Image.Image,
    mask: Image.Image,
    endpoint: InpaintEndpoint,
    *,
    context_px: int = 64,
    margin_px: int = 0,
    feather_px: float = 0.0,
) -> tuple[Image.Image, RepairReport]:
    """Repair ``original`` under ``mask``; return (verified RGBA result, report).

    ``margin_px`` is the *explicitly allowed* margin around the approved mask
    (0 = exactly the mask). ``feather_px`` softens the edge and can only stay
    inside the approved region (see ``mask.feather_inside``). Raises
    :class:`~redraw_harness.mask.MaskError` on a bad mask, ``ValueError`` on
    an empty one, and :class:`PreservationError` if verification fails — a
    failed verification never returns a result.
    """
    base = canonicalize(original)
    validate(mask, base.size)

    approved = expand(mask, margin_px) if margin_px else mask.copy()
    bbox = approved.getbbox()
    if bbox is None:
        raise ValueError("mask is empty after margin expansion; nothing to repair")

    editable = feather_inside(approved, feather_px) if feather_px else approved

    crop = crop_with_context(base, approved, context_px)
    generated = endpoint.generate(crop.image, crop.mask)
    if generated.size != crop.image.size:
        raise PipelineError(
            f"endpoint {endpoint.name!r} returned {generated.size}, "
            f"expected crop size {crop.image.size}"
        )

    # Full-size canvas: paste the generated crop at its box, then composite
    # strictly inside the (feathered) approved mask. Context pixels the
    # endpoint wrote are discarded here by construction.
    canvas = base.copy()
    canvas.paste(canonicalize(generated), (crop.box[0], crop.box[1]))
    result = apply(base, canvas, editable)

    check = verify(base, result, approved)
    if not check.ok:
        raise PreservationError(
            f"endpoint {endpoint.name!r} violated outside-mask preservation: "
            f"{check.changed_outside} pixel(s) at bbox {check.outside_bbox}"
        )

    report = RepairReport(
        source="<image>",
        approved_bbox=bbox,
        context_box=crop.box,
        endpoint=endpoint.name,
        margin_px=int(margin_px),
        feather_px=float(feather_px),
        verification=check,
    )
    return result, report


def repair_file(
    source: str | Path,
    output: str | Path,
    mask: Image.Image | str | Path,
    endpoint: InpaintEndpoint,
    *,
    context_px: int = 64,
    margin_px: int = 0,
    feather_px: float = 0.0,
) -> RepairReport:
    """Repair one file to a separate lossless PNG; the source is never written.

    ``mask`` may be an ``L`` image or a path to a mask file. The output path
    must differ from the source path. Verification failure raises
    :class:`PreservationError` and no output file is created.
    """
    source = Path(source)
    output = Path(output)
    if source.resolve() == output.resolve():
        raise PipelineError(
            f"output path must differ from source (got {source}); "
            "the original stays immutable"
        )
    if not source.is_file():
        raise FileNotFoundError(f"source image not found: {source}")

    if not isinstance(mask, Image.Image):
        from .mask import load as load_mask

        mask = load_mask(mask)

    with Image.open(source) as im:
        im.load()
        original = canonicalize(im)

    result, report = repair_image(
        original,
        mask,
        endpoint,
        context_px=context_px,
        margin_px=margin_px,
        feather_px=feather_px,
    )

    # Re-verify from the pixels we are about to write (paranoia is cheap).
    final_check = verify(original, result, mask if not margin_px else expand(mask, margin_px))
    if not final_check.ok:
        raise PreservationError(
            f"pre-write re-verification failed: {final_check.changed_outside} "
            f"pixel(s) outside the approved mask"
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    result.save(output, format="PNG")
    return RepairReport(
        source=str(source),
        approved_bbox=report.approved_bbox,
        context_box=report.context_box,
        endpoint=report.endpoint,
        margin_px=report.margin_px,
        feather_px=report.feather_px,
        verification=final_check,
        output=str(output),
    )
