"""Endpoint contract plus fake endpoints used to prove the harness offline.

A real endpoint (KoboldCpp, ComfyUI, …) arrives in CP-2 as an adapter that
implements :class:`InpaintEndpoint`. Until then the fakes exercise every path
the pipeline can take — including a deliberately hostile one.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from PIL import Image, ImageDraw

__all__ = [
    "FakeEndpoint",
    "InpaintEndpoint",
    "NoopEndpoint",
    "RogueEndpoint",
]


@runtime_checkable
class InpaintEndpoint(Protocol):
    """Anything that can redraw a masked crop.

    ``generate`` receives the context crop (image + its mask slice) and must
    return a same-size RGBA image. The harness only ever composites the
    returned pixels where the full-size approved mask is nonzero, so an
    endpoint that returns garbage outside the mask cannot violate the
    preservation contract — but it also gets no credit for edits there.
    """

    name: str

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        """Return a same-size RGBA redraw of ``image`` guided by ``mask``."""
        ...


class NoopEndpoint:
    """Returns the crop unchanged — the pipeline must still verify clean."""

    name = "fake-noop"

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        return image.copy()


class FakeEndpoint:
    """Deterministic offline stand-in: paints the masked region flat color.

    Proves mask plumbing, compositing, and verification without any model.
    """

    name = "fake-fill"

    def __init__(self, color: tuple[int, int, int, int] = (255, 0, 255, 255)):
        self.color = color

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        fill = Image.new("RGBA", image.size, self.color)
        # Paint only where the crop's own mask is nonzero; the rest of the
        # returned image is a copy of the input (endpoint sees context).
        return Image.composite(fill, image, mask)


class RogueEndpoint:
    """Hostile endpoint: scribbles over the *entire* crop, mask ignored.

    The pipeline must still deliver zero outside-mask differences — proof
    that preservation is enforced by the harness, not by endpoint goodwill.
    """

    name = "fake-rogue"

    def generate(self, image: Image.Image, mask: Image.Image) -> Image.Image:
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        out = image.copy()
        draw = ImageDraw.Draw(out)
        # One long diagonal + a filled corner: changes context pixels too.
        draw.line([(0, 0), (out.size[0] - 1, out.size[1] - 1)], fill=(0, 255, 0, 255), width=3)
        draw.rectangle(
            [0, 0, max(0, out.size[0] // 3), max(0, out.size[1] // 3)],
            fill=(255, 255, 0, 255),
        )
        return out
