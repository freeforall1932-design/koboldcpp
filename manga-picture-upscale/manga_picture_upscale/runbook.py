
"""Still-image model catalog and manga/manhwa guidance.

This module deliberately contains no video encoder, interpolation, or
frame-generation catalog.  Those remain in ``video_enhancer``.  Model
names are metadata only: weights are not included in this package and a
learned upscaler must be supplied by the operator.
"""
from __future__ import annotations

MODEL_RELEASES_URL = (
    "https://github.com/TNTwise/video-enhancer-models/releases/download/models"
)

# Only still-image upscale weights are listed here.  In particular, RIFE,
# GMFSS, GIMMVFI and other interpolation weights stay in the video package.
UPSCALE_MODELS = (
    "2x_ModernSpanimationV2.pth",
    "2x_ModernSpanimationV3.pth",
    "2x_AnimeJaNai_V2_Compact_36k.pth",
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
    "up2x-latest-conservative.pth",
    "up3x-latest-conservative.pth",
    "up4x-latest-conservative.pth",
)

CONTENT_TYPES = ("auto", "manga", "manhwa")
IMAGE_OUTPUT_CONTAINERS = ("png", "webp", "jpg", "jpeg", "cbz")

_MODEL_DESCRIPTIONS = {
    "2x_ModernSpanimationV2.pth": "2x general/anime-style still-image upscale",
    "2x_ModernSpanimationV3.pth": "2x newer general/anime-style still-image upscale",
    "2x_AnimeJaNai_V2_Compact_36k.pth": "2x compact anime-style line-art upscale",
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth": "2x sharper anime-style line-art upscale",
    "up2x-latest-conservative.pth": "2x conservative upscale with less invented detail",
    "up3x-latest-conservative.pth": "3x conservative upscale with less invented detail",
    "up4x-latest-conservative.pth": "4x conservative upscale with less invented detail",
}

_MODEL_DETAILS = {
    "2x_ModernSpanimationV2.pth": (
        "General/anime-style still images", "Balanced line and colour detail",
        "Not a guarantee for every manga style; learned weights required"),
    "2x_ModernSpanimationV3.pth": (
        "General/anime-style still images", "Newer general/anime-style model",
        "Model behaviour and resource use are backend-dependent"),
    "2x_AnimeJaNai_V2_Compact_36k.pth": (
        "Manga/anime line art", "Smaller/compact 2x option",
        "May soften fine texture; verify output on representative pages"),
    "2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth": (
        "Manga/anime line art", "Sharper 2x line-art option",
        "Can invent or over-sharpen detail; conservative models are available"),
    "up2x-latest-conservative.pth": (
        "Conservative still-image upscaling", "Changes less detail than aggressive models",
        "Still a learned model; weights and compatible backend required"),
    "up3x-latest-conservative.pth": (
        "Conservative still-image upscaling", "3x with conservative detail changes",
        "Higher output size and backend resource use"),
    "up4x-latest-conservative.pth": (
        "Conservative still-image upscaling", "4x with conservative detail changes",
        "Highest output size/resource use in this catalog"),
}


def model_filename(name) -> str:
    """Return the bare filename from a model name or URL."""
    return str(name or "").rsplit("/", 1)[-1]


def describe_upscale_model(name) -> str:
    """Human-readable label for a model filename."""
    base = model_filename(name)
    return f"{name} — {_MODEL_DESCRIPTIONS.get(base, 'upscale model')}"


def model_detail(name) -> dict:
    """Return metadata and the operator download URL for one model.

    The URL identifies where weights may be obtained; this package does not
    download, execute, or verify them.
    """
    base = model_filename(name)
    content, pros, cons = _MODEL_DETAILS.get(
        base, ("Still-image upscaling", "", "Unknown model metadata"))
    return {
        "value": str(name), "kind": "upscale",
        "label": describe_upscale_model(name), "content": content,
        "pros": pros, "cons": cons,
        "download_url": (f"{MODEL_RELEASES_URL}/{base}"
                         if base in UPSCALE_MODELS else None),
    }


_CONTENT_DESCRIPTIONS = {
    "auto": "general still image — choose a model suitable for the artwork",
    "manga": "black-and-white manga pages — no frame interpolation",
    "manhwa": "colour manhwa/webtoon strips — slice very tall images before learned upscaling",
}

MODEL_RECOMMENDATIONS = {
    "auto": {
        "upscale_models": ("2x_ModernSpanimationV2.pth",
                            "up2x-latest-conservative.pth"),
        "note": "general still-image defaults; inspect the result",
    },
    "manga": {
        "upscale_models": ("2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth",
                            "2x_ModernSpanimationV2.pth",
                            "up2x-latest-conservative.pth"),
        "note": "still pages only; use conservative weights when preserving detail matters",
    },
    "manhwa": {
        "upscale_models": ("2x_ModernSpanimationV2.pth",
                            "2x_ModernSpanimationV3.pth",
                            "up2x-latest-conservative.pth"),
        "note": "still strips only; slice tall images with strip_height to reduce memory use",
    },
}


def describe_content_type(content_type) -> str:
    """Human-readable description of a content type."""
    value = str(content_type or "auto")
    if value not in _CONTENT_DESCRIPTIONS:
        raise ValueError(f"content type {value!r} is not one of {CONTENT_TYPES}")
    return _CONTENT_DESCRIPTIONS[value]


def recommended_models(content_type) -> dict:
    """Return model recommendations for *content_type*.

    Unknown types return an empty list rather than inventing a model name.
    """
    rec = MODEL_RECOMMENDATIONS.get(str(content_type or "auto"))
    if not rec:
        return {"upscale_models": [], "note": ""}
    return {"upscale_models": list(rec["upscale_models"]), "note": rec["note"]}


def labeled_values(values, describe) -> list[dict]:
    """Return ``{value, label}`` objects for API/UI selects."""
    return [{"value": value, "label": describe(value)} for value in values]


__all__ = [
    "MODEL_RELEASES_URL", "UPSCALE_MODELS", "CONTENT_TYPES",
    "IMAGE_OUTPUT_CONTAINERS", "MODEL_RECOMMENDATIONS", "model_filename",
    "describe_upscale_model", "model_detail", "describe_content_type",
    "recommended_models", "labeled_values",
]
