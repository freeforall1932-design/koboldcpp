"""Synthetic damage fixtures for the CP-5 benchmark (prepared).

Generates the three damage kinds the harness must repair — **black bars**,
**Gaussian blur**, **pixelated mosaic** — over an explicit region mask, and
returns the *pristine* image plus a ground-truth mask so a benchmark can
score restoration fidelity later (live scoring and VRAM measurement still
need the owner's GPU + checkpoints: PLAN CP-5).

Damage is always applied **only** where the region mask is 255; every other
pixel is copied verbatim, so a fixture itself obeys the outside-mask
contract. Deterministic under ``seed`` (no global random state).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from PIL import Image, ImageDraw, ImageFilter

__all__ = [
    "Fixture",
    "apply_damage",
    "bar_mask",
    "blob_mask",
    "blur_damage",
    "mosaic_damage",
    "default_specs",
]

KINDS = ("bar", "blur", "mosaic")


@dataclass(frozen=True)
class Fixture:
    """One synthetic case: pristine input, its damaged variant, and the
    ground-truth mask of damaged pixels."""

    kind: str
    pristine: Image.Image
    damaged: Image.Image
    mask: Image.Image
    params: dict = field(default_factory=dict)


# --------------------------------------------------------------------------
# region masks
# --------------------------------------------------------------------------

def bar_mask(
    size: tuple[int, int],
    *,
    side: str = "top",
    thickness: int | None = None,
) -> Image.Image:
    """Rectangular black-bar region: one full-width/height strip.

    ``side`` is ``top``/``bottom``/``left``/``right``; ``thickness`` defaults
    to 12% of the relevant dimension (min 4 px).
    """
    width, height = size
    if thickness is None:
        if side in ("top", "bottom"):
            thickness = max(4, round(height * 0.12))
        else:
            thickness = max(4, round(width * 0.12))
    thickness = int(thickness)
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    if side == "top":
        draw.rectangle([0, 0, width - 1, thickness - 1], fill=255)
    elif side == "bottom":
        draw.rectangle([0, height - thickness, width - 1, height - 1], fill=255)
    elif side == "left":
        draw.rectangle([0, 0, thickness - 1, height - 1], fill=255)
    elif side == "right":
        draw.rectangle([width - thickness, 0, width - 1, height - 1], fill=255)
    else:
        raise ValueError(f"unknown bar side: {side!r}")
    return mask


def blob_mask(
    size: tuple[int, int],
    *,
    seed: int = 0,
    shape: str = "ellipse",
) -> Image.Image:
    """Irregular region (ellipse or random polygon) for non-rectilinear
    damage — the irregular-mask case the brief calls out."""
    rng = random.Random(seed)
    width, height = size
    mask = Image.new("L", size, 0)
    draw = ImageDraw.Draw(mask)
    if shape == "ellipse":
        # off-center ellipse with jittered radii — not axis-aligned to edges
        cx = rng.randint(width // 4, 3 * width // 4)
        cy = rng.randint(height // 4, 3 * height // 4)
        rx = rng.randint(max(8, width // 8), max(12, width // 3))
        ry = rng.randint(max(8, height // 8), max(12, height // 3))
        draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=255)
    elif shape == "polygon":
        cx = rng.randint(width // 4, 3 * width // 4)
        cy = rng.randint(height // 4, 3 * height // 4)
        radius = rng.randint(max(10, min(width, height) // 6),
                             max(16, min(width, height) // 3))
        points = []
        for i in range(7):
            angle = 2 * 3.141592653589793 * i / 7
            r = radius * rng.uniform(0.55, 1.0)
            points.append((
                cx + round(r * math.cos(angle)),
                cy + round(r * math.sin(angle)),
            ))
        draw.polygon(points, fill=255)
    else:
        raise ValueError(f"unknown shape: {shape!r}")
    return mask


# --------------------------------------------------------------------------
# damage application (mask-scoped: pixels outside 255 are never touched)
# --------------------------------------------------------------------------

def _composite_damage(
    pristine: Image.Image,
    damaged_region: Image.Image,
    region: Image.Image,
) -> Image.Image:
    """Keep pristine pixels where ``region`` is 0, damaged where 255."""
    return Image.composite(damaged_region, pristine, region)


def blur_damage(
    image: Image.Image, region: Image.Image, *, radius: float = 6.0
) -> tuple[Image.Image, Image.Image]:
    """Gaussian blur inside ``region`` only; everything else byte-identical."""
    base = image.convert("RGBA")
    blurred = base.filter(ImageFilter.GaussianBlur(radius=radius))
    return _composite_damage(base, blurred, region), region


def mosaic_damage(
    image: Image.Image, region: Image.Image, *, block: int = 12
) -> tuple[Image.Image, Image.Image]:
    """Pixelation inside ``region`` only: downscale/upscale by ``block``."""
    base = image.convert("RGBA")
    block = max(2, int(block))
    width, height = base.size
    small = base.resize(
        (max(1, width // block), max(1, height // block)), Image.BILINEAR
    )
    pixelated = small.resize((width, height), Image.NEAREST)
    return _composite_damage(base, pixelated, region), region


def bar_damage(
    image: Image.Image, *, side: str = "top", thickness: int | None = None
) -> tuple[Image.Image, Image.Image]:
    """Solid black bar over one side; returns (damaged, bar_mask)."""
    base = image.convert("RGBA")
    region = bar_mask(base.size, side=side, thickness=thickness)
    black = Image.new("RGBA", base.size, (0, 0, 0, 255))
    return Image.composite(black, base, region), region


def apply_damage(
    image: Image.Image,
    kind: str,
    *,
    region: Image.Image | None = None,
    seed: int = 0,
    **params,
) -> tuple[Image.Image, Image.Image]:
    """Dispatch one damage kind; returns ``(damaged, ground_truth_mask)``.

    * ``bar`` — generates its own strip mask (``side=``, ``thickness=``);
      ``region`` is ignored.
    * ``blur`` / ``mosaic`` — require ``region`` (use :func:`blob_mask` for
      irregular shapes; ``radius=`` / ``block=`` params).
    """
    if kind == "bar":
        return bar_damage(image, **params)
    if kind == "blur":
        if region is None:
            raise ValueError("blur damage requires a region mask")
        return blur_damage(image, region, **params)
    if kind == "mosaic":
        if region is None:
            raise ValueError("mosaic damage requires a region mask")
        return mosaic_damage(image, region, **params)
    raise ValueError(f"unknown damage kind: {kind!r} (expected one of {KINDS})")


def default_specs(seed: int = 0) -> list[dict]:
    """The standard fixture matrix: every kind, including irregular regions.

    Returns dicts of ``{"kind", "region", "params"}`` suitable for
    :func:`make_fixture`-style loops (region is ``None`` for bars).
    """
    return [
        {"kind": "bar", "region": None, "params": {"side": "top"}},
        {"kind": "bar", "region": None, "params": {"side": "bottom"}},
        {"kind": "blur", "region": ("blob", "ellipse"),
         "params": {"radius": 6.0}},
        {"kind": "blur", "region": ("blob", "polygon"),
         "params": {"radius": 10.0}},
        {"kind": "mosaic", "region": ("blob", "ellipse"),
         "params": {"block": 12}},
        {"kind": "mosaic", "region": ("blob", "polygon"),
         "params": {"block": 20}},
    ]


def make_fixture(
    image: Image.Image, spec: dict, *, seed: int = 0
) -> Fixture:
    """Build one :class:`Fixture` from a :func:`default_specs` entry."""
    kind = spec["kind"]
    region_spec = spec.get("region")
    region = None
    if isinstance(region_spec, tuple) and region_spec[0] == "blob":
        region = blob_mask(image.size, seed=seed, shape=region_spec[1])
    elif isinstance(region_spec, Image.Image):
        region = region_spec
    damaged, mask = apply_damage(
        image, kind, region=region, seed=seed, **spec.get("params", {})
    )
    return Fixture(
        kind=kind,
        pristine=image.convert("RGBA"),
        damaged=damaged,
        mask=mask,
        params=dict(spec.get("params", {})),
    )
