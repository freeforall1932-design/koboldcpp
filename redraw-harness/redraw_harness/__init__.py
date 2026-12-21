"""Redraw Harness — localized 2D image repair with strict outside-mask preservation.

Foundation (CP-0): approved-mask handling, crop/composite/verify, and an
endpoint-agnostic pipeline with fake endpoints. CP-1 adds real KoboldCpp and
ComfyUI endpoint adapters plus a sequential batch scheduler (tested against
local fake HTTP servers only — no model is run here).
"""

from .adapters import ComfyUIInpaint, KoboldCppInpaint
from .composite import (
    Crop,
    PreservationError,
    Verification,
    apply,
    crop_with_context,
    require_preserved,
    verify,
)
from .endpoints import FakeEndpoint, InpaintEndpoint, NoopEndpoint, RogueEndpoint
from .errors import (
    EndpointCancelled,
    EndpointError,
    EndpointProtocolError,
    EndpointRejected,
    EndpointTimeout,
    EndpointUnavailable,
)
from .mask import (
    MaskError,
    binary,
    expand,
    feather_inside,
    from_alpha,
    from_rectangle,
    load,
    validate,
)
from .benchmark import BenchmarkReport, run_benchmark
from .fixtures import Fixture, apply_damage, default_specs
from .pipeline import PipelineError, RepairReport, repair_file, repair_image
from .scheduler import Job, JobResult, SequentialScheduler
from .server import RedrawSlot
from .vision import Region, VisionSuggestion, VisionSuggester

__version__ = "0.1.0"

__all__ = [
    "BenchmarkReport",
    "ComfyUIInpaint",
    "Crop",
    "Fixture",
    "EndpointCancelled",
    "EndpointError",
    "EndpointProtocolError",
    "EndpointRejected",
    "EndpointTimeout",
    "EndpointUnavailable",
    "FakeEndpoint",
    "InpaintEndpoint",
    "Job",
    "JobResult",
    "KoboldCppInpaint",
    "MaskError",
    "NoopEndpoint",
    "PipelineError",
    "PreservationError",
    "Region",
    "RepairReport",
    "RedrawSlot",
    "RogueEndpoint",
    "SequentialScheduler",
    "Verification",
    "VisionSuggester",
    "VisionSuggestion",
    "apply",
    "apply_damage",
    "binary",
    "crop_with_context",
    "default_specs",
    "run_benchmark",
    "expand",
    "feather_inside",
    "from_alpha",
    "from_rectangle",
    "load",
    "repair_file",
    "repair_image",
    "require_preserved",
    "validate",
    "verify",
]
