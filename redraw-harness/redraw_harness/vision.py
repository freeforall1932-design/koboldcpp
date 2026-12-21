"""Vision/planner layer (CP-4): **suggestions only, never applied**.

A :class:`VisionSuggester` talks to any OpenAI-compatible chat endpoint that
accepts image inputs (KoboldCpp + a VLM such as Qwen3-VL, llama.cpp, Ollama,
vLLM — the standard ``/v1/chat/completions`` shape with ``image_url`` content
parts carrying a base64 PNG data URI).

Hard contract (PLAN CP-4 / BACKLOG E-5 / README preservation contract §2):

* The suggester **reads** an image and returns a :class:`VisionSuggestion`
  (regions + optional prompt/notes). It never writes files, never touches the
  pipeline, and nothing in :mod:`redraw_harness.pipeline` imports this module.
* Suggestions become a mask **only** through an explicit post-approval call:
  :meth:`VisionSuggestion.to_mask` — the caller must have shown the
  suggestions to the user and received approval first. One recorded
  exception, decided by the owner (D-10): the batch CLI's explicit
  ``--authorize-suggested-masks`` flag *is* that approval for the run, and
  the resulting ``report.json`` records ``mask_source`` plus the flag
  values per output. Nothing else may call ``to_mask``.
* Vision failures use the shared endpoint taxonomy (unavailable / timeout /
  rejected / protocol) so callers can record them and continue; because the
  inpaint path has no dependency on this module, an unreachable vision URL
  cannot block a repair (proven in ``tests/test_cli.py``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from PIL import Image, ImageDraw

from .adapters import _b64_png, _check_cancel, _http_json, _reject_from_payload
from .errors import EndpointProtocolError, EndpointRejected

__all__ = ["Region", "VisionSuggester", "VisionSuggestion"]

#: The default inspection request. The model must answer with bare JSON.
DEFAULT_ASK = (
    "Inspect this 2D anime/manga image for damage: black bars, Gaussian blur, "
    "or pixelated mosaic regions. Reply with ONLY a JSON object and no other "
    'text: {"regions":[{"x":0,"y":0,"w":0,"h":0,'
    '"kind":"bar|blur|mosaic|unknown","confidence":0.0}],"prompt":'
    '"short redraw prompt or null","notes":"optional short note"}. '
    "Coordinates are pixels with the origin at the top-left. Use an empty "
    "regions list if the image looks undamaged."
)


@dataclass(frozen=True)
class Region:
    """One suggested damage region: pixel rectangle + coarse kind."""

    x: int
    y: int
    w: int
    h: int
    kind: str = "unknown"
    confidence: float | None = None

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        """``(x0, y0, x1, y1)`` — PIL-style, exclusive of the far edge."""
        return (self.x, self.y, self.x + self.w, self.y + self.h)


@dataclass(frozen=True)
class VisionSuggestion:
    """What the vision model proposed — inert data until a human approves it."""

    regions: tuple[Region, ...]
    prompt: str | None = None
    notes: str | None = None
    raw: str = ""

    @property
    def empty(self) -> bool:
        return not self.regions

    def to_mask(self, size: tuple[int, int]) -> Image.Image:
        """Materialise the regions as an ``L`` mask (255 = suggested edit).

        **Call this only after the user has explicitly approved these
        regions.** The harness never applies a suggestion on its own; this
        helper exists so the approved path is a one-liner, not so the
        unapproved path is easy. Regions are clipped to ``size``.
        """
        mask = Image.new("L", size, 0)
        draw = ImageDraw.Draw(mask)
        width, height = size
        for region in self.regions:
            x0 = max(0, min(region.x, width))
            y0 = max(0, min(region.y, height))
            x1 = max(0, min(region.x + region.w, width))
            y1 = max(0, min(region.y + region.h, height))
            if x1 > x0 and y1 > y0:
                # rectangle() takes inclusive corners; h/w are extents
                draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
        return mask


# --------------------------------------------------------------------------
# reply parsing
# --------------------------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (bare, fenced, or
    embedded in prose). Raises :class:`EndpointProtocolError` if none."""
    stripped = text.strip()
    fenced = _FENCE.search(stripped)
    candidates = [stripped]
    if fenced:
        candidates.insert(0, fenced.group(1).strip())
    start, end = stripped.find("{"), stripped.rfind("}")
    if 0 <= start < end:
        candidates.append(stripped[start:end + 1])
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise EndpointProtocolError(
        f"vision reply contains no JSON object: {text[:160]!r}"
    )


def _coerce_region(item) -> Region | None:
    """Accept ``{"x","y","w","h",...}`` dicts or ``[x, y, w, h]`` lists;
    ignore degenerate rectangles; reject anything else."""
    try:
        if isinstance(item, dict):
            if "bbox" in item and isinstance(item["bbox"], (list, tuple)):
                x, y, w, h = item["bbox"][:4]
            else:
                x, y, w, h = item["x"], item["y"], item["w"], item["h"]
            kind = str(item.get("kind", "unknown"))
            confidence_raw = item.get("confidence")
            confidence = (
                None if confidence_raw is None else float(confidence_raw)
            )
        elif isinstance(item, (list, tuple)) and len(item) >= 4:
            x, y, w, h = item[:4]
            kind, confidence = "unknown", None
        else:
            raise TypeError(f"unsupported region shape: {item!r}")
        region = Region(int(x), int(y), int(w), int(h), kind, confidence)
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise EndpointProtocolError(f"bad region in vision reply: {exc}") from exc
    if region.w <= 0 or region.h <= 0:
        return None  # degenerate rectangle — nothing to suggest
    return region


def _parse_suggestion(obj: dict, raw: str) -> VisionSuggestion:
    raw_regions = obj.get("regions", obj.get("boxes", []))
    if raw_regions is None:
        raw_regions = []
    if not isinstance(raw_regions, list):
        raise EndpointProtocolError(
            f"'regions' must be a list, got {type(raw_regions).__name__}"
        )
    regions = tuple(
        r for r in (_coerce_region(item) for item in raw_regions) if r is not None
    )
    prompt = obj.get("prompt")
    notes = obj.get("notes")
    return VisionSuggestion(
        regions=regions,
        prompt=prompt if isinstance(prompt, str) and prompt.strip() else None,
        notes=notes if isinstance(notes, str) and notes.strip() else None,
        raw=raw,
    )


# --------------------------------------------------------------------------
# suggester
# --------------------------------------------------------------------------

class VisionSuggester:
    """Read-only inspector over ``POST {base}/v1/chat/completions``."""

    name = "openai-vision"

    def __init__(
        self,
        base_url: str,
        *,
        model: str = "vision",
        ask: str = DEFAULT_ASK,
        timeout_s: float = 30.0,
        headers: dict[str, str] | None = None,
        cancel_event=None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.ask = ask
        self.timeout_s = float(timeout_s)
        self.headers = dict(headers or {})
        self.cancel_event = cancel_event

    def suggest(self, image: Image.Image) -> VisionSuggestion:
        """Inspect ``image`` and return the parsed suggestion.

        Raises only shared taxonomy errors (``EndpointUnavailable``,
        ``EndpointTimeout``, ``EndpointRejected``, ``EndpointProtocolError``,
        ``EndpointCancelled``) — never silently returns a fake suggestion.
        """
        _check_cancel(self.cancel_event)
        rgb = image.convert("RGB")
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": self.ask},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{_b64_png(rgb)}"
                        },
                    },
                ],
            }],
        }
        url = f"{self.base_url}/v1/chat/completions"
        status, data = _http_json(url, payload, timeout_s=self.timeout_s)
        _check_cancel(self.cancel_event)
        if status != 200:
            raise _reject_from_payload(url, status, data)
        if isinstance(data, dict) and data.get("error") and "choices" not in data:
            raise _reject_from_payload(url, status, data)
        if not isinstance(data, dict) or not data.get("choices"):
            raise EndpointProtocolError(
                f"{url}: response has no choices ({str(data)[:120]!r})"
            )
        first = data["choices"][0] if isinstance(data["choices"][0], dict) else {}
        message = first.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):  # some servers return content parts
            content = "".join(
                part.get("text", "")
                for part in content
                if isinstance(part, dict)
            )
        if not isinstance(content, str) or not content.strip():
            raise EndpointProtocolError(f"{url}: vision reply has no text content")
        return _parse_suggestion(_extract_json(content), content)
