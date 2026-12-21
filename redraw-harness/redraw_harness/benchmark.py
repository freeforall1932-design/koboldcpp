"""Benchmark scoring + runner for CP-5 (**prepared** — live runs need the
owner's GPU + checkpoints; nothing here has been measured).

What it provides now:

* **Fixture scoring** — with synthetic damage the pristine image *is* the
  ground truth, so each repaired fixture gets ``changed_outside`` (must be
  0 — the hard contract), ``psnr_inside`` and ``mae_inside`` against the
  pristine pixels inside the damaged region. PSNR is a fidelity *proxy*;
  "plausible redraw" judgement stays CP-6 (human + Aletheia comparison).
* **Runner** — :func:`run_benchmark` takes fixtures + any endpoint, uses the
  same :func:`~redraw_harness.pipeline.repair_image` path as production, and
  returns a JSON-serializable report (failures are recorded, not raised).
* **VRAM hook** — :func:`peak_vram_mb` returns ``None`` unless torch+CUDA
  are importable and initialized (measured on the owner's GPU in CP-5).
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence

from PIL import Image

from .composite import canonicalize, verify
from .endpoints import InpaintEndpoint
from .errors import EndpointError
from .fixtures import Fixture, default_specs, make_fixture
from .pipeline import repair_image

__all__ = [
    "BenchmarkReport",
    "FixtureResult",
    "default_fixtures",
    "mae_inside",
    "peak_vram_mb",
    "psnr_inside",
    "run_benchmark",
    "save_report",
    "score",
]

PSNR_CAP_DB = 100.0  # perfect reconstruction reports the cap, not infinity


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------

def _region_pixels(a: Image.Image, b: Image.Image, region: Image.Image):
    """Yield per-channel diffs of pixels where region == 255."""
    a_rgba = a.convert("RGBA")
    b_rgba = b.convert("RGBA")
    if a_rgba.size != b_rgba.size or region.size != a_rgba.size:
        raise ValueError(
            f"size mismatch: {a_rgba.size} vs {b_rgba.size} vs region "
            f"{region.size}"
        )
    a_px, b_px, r_px = a_rgba.load(), b_rgba.load(), region.load()
    width, height = a_rgba.size
    for y in range(height):
        for x in range(width):
            if r_px[x, y]:
                pa, pb = a_px[x, y], b_px[x, y]
                for i in range(3):  # RGB only — alpha is not image quality
                    yield pa[i] - pb[i]


def psnr_inside(
    pristine: Image.Image, result: Image.Image, region: Image.Image
) -> float:
    """PSNR over region pixels (RGBA). Perfect match → ``PSNR_CAP_DB``."""
    diffs = list(_region_pixels(pristine, result, region))
    if not diffs:
        raise ValueError("region mask is empty; nothing to score")
    mse = sum(d * d for d in diffs) / len(diffs)
    if mse <= 0:
        return PSNR_CAP_DB
    return min(PSNR_CAP_DB, 10.0 * math.log10((255.0 * 255.0) / mse))


def mae_inside(
    pristine: Image.Image, result: Image.Image, region: Image.Image
) -> float:
    """Mean absolute per-channel error (0-255) over region pixels."""
    diffs = list(_region_pixels(pristine, result, region))
    if not diffs:
        raise ValueError("region mask is empty; nothing to score")
    return sum(abs(d) for d in diffs) / len(diffs)


def score(
    pristine: Image.Image, result: Image.Image, region: Image.Image
) -> dict[str, Any]:
    """Full score dict for one repaired fixture."""
    check = verify(
        canonicalize(pristine), canonicalize(result), region
    )
    return {
        "changed_outside": check.changed_outside,
        "changed_inside": check.changed_inside,
        "verified_outside": bool(check.ok),
        "psnr_inside": round(psnr_inside(pristine, result, region), 2),
        "mae_inside": round(mae_inside(pristine, result, region), 3),
    }


# --------------------------------------------------------------------------
# runner
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class FixtureResult:
    kind: str
    params: dict
    ok: bool
    elapsed_s: float
    scores: dict | None = None
    error: str | None = None
    error_type: str | None = None


@dataclass(frozen=True)
class BenchmarkReport:
    endpoint: str
    results: list[FixtureResult]
    peak_vram_mb: float | None = None
    started: str = ""
    finished: str = ""

    @property
    def ok_count(self) -> int:
        return sum(1 for r in self.results if r.ok)

    def to_dict(self) -> dict:
        return {
            "endpoint": self.endpoint,
            "peak_vram_mb": self.peak_vram_mb,
            "started": self.started,
            "finished": self.finished,
            "ok": self.ok_count,
            "total": len(self.results),
            "results": [asdict(r) for r in self.results],
        }


def peak_vram_mb() -> float | None:
    """Peak CUDA memory in MB, or ``None`` when torch/CUDA is unavailable.

    This is the CP-5 hook: it returns a real number only on a machine with
    torch + a CUDA device (the owner's GPU). Nothing is estimated or faked.
    """
    try:
        import torch

        if torch.cuda.is_available():
            return round(
                torch.cuda.max_memory_allocated() / (1024 * 1024), 1
            )
    except Exception:  # noqa: BLE001 — absence of torch is the normal case
        return None
    return None


def default_fixtures(image: Image.Image, *, seed: int = 0) -> list[Fixture]:
    """Fixture matrix (:func:`fixtures.default_specs`) applied to one image."""
    return [make_fixture(image, spec, seed=seed + i)
            for i, spec in enumerate(default_specs(seed))]


def run_benchmark(
    fixtures: Sequence[Fixture],
    endpoint: InpaintEndpoint,
    *,
    context_px: int = 64,
    margin_px: int = 0,
    feather_px: float = 0.0,
) -> BenchmarkReport:
    """Repair every fixture through the production pipeline and score it.

    Never raises for fixture-level failures: a broken endpoint or an
    unrepairable fixture becomes a failed :class:`FixtureResult`.
    """
    from datetime import datetime, timezone

    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[FixtureResult] = []
    for fixture in fixtures:
        begin = time.monotonic()
        try:
            repaired, _report = repair_image(
                fixture.damaged,
                fixture.mask,
                endpoint,
                context_px=context_px,
                margin_px=margin_px,
                feather_px=feather_px,
            )
            scores = score(fixture.pristine, repaired, fixture.mask)
            results.append(FixtureResult(
                kind=fixture.kind,
                params=dict(fixture.params),
                ok=True,
                elapsed_s=round(time.monotonic() - begin, 3),
                scores=scores,
            ))
        except (EndpointError, ValueError, OSError, RuntimeError) as exc:
            # endpoint failures, empty masks, pipeline refusals — recorded,
            # never raised; the benchmark loop always finishes
            results.append(FixtureResult(
                kind=fixture.kind,
                params=dict(fixture.params),
                ok=False,
                elapsed_s=round(time.monotonic() - begin, 3),
                error=str(exc),
                error_type=type(exc).__name__,
            ))
    return BenchmarkReport(
        endpoint=endpoint.name,
        results=results,
        peak_vram_mb=peak_vram_mb(),
        started=started,
        finished=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def save_report(report: BenchmarkReport, path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
