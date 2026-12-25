"""Pre-flight workload/hazard estimate for one render or drive-thru job.

Answers the owner's Colab question *before* spending a session:
"the website is just open waiting — how long will this take, what
hardware does it need, and will it crash on Colab's limits?" — as far
as anything honest can without having run the job.

Two different things live here, kept clearly separate:

* **Live ETA** is *measured*, not estimated: the drive-thru worker
  timestamps the job and turns ffmpeg's progress into
  ``elapsed``/``eta`` (see ``drive.Job.public``). Once a job runs,
  that is the number to watch.
* **This module's pre-flight estimate** is a *heuristic* over the
  probed input (dimensions, fps, duration) × the requested work
  (scale, interpolation, learned models, encoder). It flags the
  known crash shapes — 4K learned upscaling on a ~15 GB-VRAM T4,
  tall unsticed strips, runbook scratch-disk minimums unmet, very
  long sessions — and sizes the scratch/output roughly. It never
  invents a precise runtime for learned-model inference: this
  template has no measured RVE throughput (CP-0's evidence is still
  outstanding), so for model paths the time field says so and defers
  to the live ETA.

Reference hardware: the runbook's Colab profile (RESEARCH §5 —
Tesla T4, ~15 GB usable VRAM, single GPU), because that is the
predetermined-resource case the owner asked about. Pass
``target_vram_gb`` to re-check against a different card.
"""

from __future__ import annotations

from . import runbook

__all__ = ["estimate_render", "TARGET_T4_LABEL", "TARGET_T4_VRAM_GB"]

#: Colab free-T4 usable VRAM (RESEARCH §5: ~15 GB usable of 16 GB).
TARGET_T4_VRAM_GB = 15
TARGET_T4_LABEL = "Colab T4-class (~15 GB usable VRAM, single GPU)"

#: Rough FFmpeg-template encode throughput ranges, in output
#: megapixels/second. These are *planning heuristics* (order of
#: magnitude, deliberately wide), not measurements: actual rates vary
#: with content, CPU count and ffmpeg build. Learned-model inference
#: time is not covered by them.
_ENCODE_MP_PER_SEC = {
    "h264_nvenc": (80, 300), "hevc_nvenc": (50, 200),
    "h264_vulkan": (40, 150),
    "libx264": (15, 60), "libx265": (6, 25),
    "libvpx-vp9": (5, 20), "libsvtav1": (2, 10),
    "prores_ks": (30, 120), "ffv1": (30, 120),
}

_MP_1080P = 1920 * 1080 / 1e6
_MP_4K = 3840 * 2160 / 1e6


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def estimate_render(*, kind: str = "video", width=None, height=None,
                    fps=None, duration_seconds=None,
                    scale_factor=1, interpolate_factor=1,
                    interpolation_mode: str = "none",
                    learned: bool = False,
                    backend: str = "pytorch",
                    encoder: str = "libx264",
                    content_type: str = "auto",
                    strip_height=None,
                    target_vram_gb: float = TARGET_T4_VRAM_GB,
                    target_label: str = TARGET_T4_LABEL) -> dict:
    """Estimate workload + crash risk for one job (heuristic; see module).

    Unknown probe fields stay ``None`` in the result instead of being
    guessed. ``learned=True`` means a GPU model path (RVE backend or an
    operator upscaler command) — the VRAM/disk rules then follow the
    runbook; the plain FFmpeg template paths are CPU work.
    """
    mode = str(interpolation_mode or "none").lower()
    interp_factor = int(interpolate_factor or 1) if mode != "none" else 1
    scale = int(scale_factor or 1)
    w, h = _num(width), _num(height)
    fps_f, dur_f = _num(fps), _num(duration_seconds)

    in_mp = (w * h / 1e6) if (w and h) else None
    out_w = int(w * scale) if w else None
    out_h = int(h * scale) if h else None
    out_mp = (out_w * out_h / 1e6) if (out_w and out_h) else None
    # What one model invocation actually holds: a whole video frame, or
    # one sliced band for a tall still (strip_height × scale rows).
    model_mp = out_mp
    if kind == "image" and strip_height and w:
        model_mp = (w * scale) * (int(strip_height) * scale) / 1e6
    out_fps = (fps_f * interp_factor) if (fps_f and mode != "none") else fps_f

    frames_in = int(round(fps_f * dur_f)) if (fps_f and dur_f) else None
    if kind == "image":
        frames_in = 1
    frames_out = (frames_in * interp_factor) if frames_in else None
    total_mpix = (frames_out * out_mp) if (frames_out and out_mp) else None

    reasons: list[str] = []
    quality_notes: list[str] = []
    verdict = "likely_ok"

    def escalate(level: str, reason: str) -> None:
        nonlocal verdict
        reasons.append(reason)
        rank = {"likely_ok": 0, "caution": 1, "likely_to_fail": 2}
        if rank[level] > rank[verdict]:
            verdict = level

    # -- crash shapes -----------------------------------------------------
    if learned and model_mp is not None:
        if model_mp >= _MP_4K:
            escalate("likely_to_fail",
                     f"learned upscale sees ~{model_mp:.1f} MP per frame/band "
                     f"(4K-class); on a {target_vram_gb:g} GB card this is "
                     "the classic OOM shape unless the backend tiles "
                     "internally (unverified here — runbook V-11)")
        elif model_mp >= 3.7:
            escalate("caution",
                     f"learned upscale sees ~{model_mp:.1f} MP per frame/band; "
                     f"tight but plausible on {target_vram_gb:g} GB VRAM — "
                     "watch the first frames")
        if mode == "rve" and scale > 1 and (out_mp or 0) >= _MP_1080P:
            escalate("caution",
                     "interpolation + upscale in one pass at ≥1080p output: "
                     "heaviest combined load; consider splitting into two "
                     "jobs if it OOMs")
    if kind == "image" and h and h >= 4000 and not strip_height:
        escalate("caution",
                 f"input is {int(h)}px tall and no strip_height slicing is "
                 "set — whole-strip upscaling is the documented manhwa "
                 "OOM path; slice into bands")
    if total_mpix is not None and total_mpix > 250_000:
        escalate("likely_to_fail",
                 f"~{total_mpix:,.0f} output megapixels total — at "
                 "interactive-session scale this is a disk/time failure "
                 "risk before it is a quality question")
    elif total_mpix is not None and total_mpix > 60_000:
        escalate("caution",
                 f"~{total_mpix:,.0f} output megapixels total: scratch "
                 "disk and session time become the constraint, not speed "
                 "of any single frame")
    if dur_f and dur_f >= 3600:
        escalate("caution",
                 "input is an hour or longer; Colab interactive sessions "
                 "idle-cutoff long before the runbook's 12 h maximum — "
                 "keep the tab alive and expect to resume/split")
    if encoder in ("libsvtav1", "libvpx-vp9") and total_mpix \
            and total_mpix > 10_000:
        escalate("caution",
                 f"{encoder} is a slow software encoder at this workload "
                 "(~12k+ output MP); the encode, not the models, may "
                 "dominate wall time")

    # -- runbook scratch-disk minimums ------------------------------------
    backend_text = str(backend or "pytorch").lower()
    if learned:
        min_free = runbook.MIN_FREE_GB_TENSORRT \
            if backend_text == "tensorrt" else runbook.MIN_FREE_GB_PYTORCH
        if (in_mp or 0) >= _MP_4K or (out_mp or 0) >= _MP_4K:
            min_free = max(min_free, runbook.MIN_FREE_GB_4K)
        reasons.append(
            f"runbook scratch minimum ~{min_free} GB free "
            f"({backend_text} backend"
            + (", 4K rule" if min_free >= runbook.MIN_FREE_GB_4K else "")
            + "); intermediates on top of that are unmeasured")
    else:
        min_free = 2

    # -- quality (not crash) notes -----------------------------------------
    if mode != "none" and fps_f and fps_f < 30:
        quality_notes.append(
            f"input is {fps_f:g} fps (sub-30): each synthesized frame "
            "bridges a larger motion gap, so artifacts are more likely — "
            "prefer ×2 steps and, for anime, the animation models "
            "(GMFSS_PRO/rife4.22; RESEARCH §12)")
    if content_type == "anime" and fps_f and fps_f < 30:
        quality_notes.append(
            "anime cadence: held/duplicated frames (drawn on twos/threes) "
            "contain no new motion to interpolate — scene-cut detection "
            "matters as much as the model choice")

    # -- rough output size (quality-based encodes: bits/pixel heuristic) --
    est_output_gb = None
    if frames_out and out_w and out_h:
        # ~0.05–0.25 bits per pixel per frame spans compact→high quality
        # for typical content; a planning range, not a promise.
        lo = frames_out * out_w * out_h * 0.05 / 8 / 1e9
        hi = frames_out * out_w * out_h * 0.25 / 8 / 1e9
        est_output_gb = [round(lo, 3), round(hi, 3)]
    elif kind == "image" and out_w and out_h:
        # Lossless-ish stills: roughly 1–4 bytes per output pixel.
        est_output_gb = [round(out_w * out_h * 1 / 1e6, 3),
                         round(out_w * out_h * 4 / 1e6, 3)]

    # -- time (template portion only; learned inference excluded) ----------
    time_estimate: dict = {
        "basis": "rough planning heuristic for the FFmpeg template "
                 "portion only; learned-model inference time is NOT "
                 "estimated (no measured throughput in this repo) — "
                 "use the live ETA once the job is running",
        "estimated_seconds_range": None,
    }
    if not learned and total_mpix:
        lo_rate, hi_rate = _ENCODE_MP_PER_SEC.get(encoder, (10, 50))
        if mode == "ffmpeg":
            # Minterpolate at input resolution costs real CPU per frame.
            lo_rate, hi_rate = lo_rate / 3, hi_rate / 3
        time_estimate["estimated_seconds_range"] = [
            int(total_mpix / hi_rate), int(total_mpix / lo_rate)]
        time_estimate["encoder_mpix_per_second_range"] = [lo_rate, hi_rate]

    # -- VRAM risk label -----------------------------------------------------
    if not learned:
        vram_risk = "not_applicable"
    elif model_mp is None:
        vram_risk = "unknown"
    elif model_mp >= _MP_4K:
        vram_risk = "high"
    elif model_mp >= 3.7:
        vram_risk = "moderate"
    elif model_mp >= _MP_1080P:
        vram_risk = "low_to_moderate"
    else:
        vram_risk = "low"

    return {
        "kind": kind,
        "target": target_label,
        "target_vram_gb": target_vram_gb,
        "verdict": verdict,
        "verdict_is_heuristic": True,
        "input_width": int(w) if w else None,
        "input_height": int(h) if h else None,
        "input_fps": fps_f,
        "output_width": out_w,
        "output_height": out_h,
        "output_fps": out_fps,
        "frames_in": frames_in,
        "frames_out": frames_out,
        "processed_megapixels": (round(total_mpix, 1)
                                 if total_mpix is not None else None),
        "est_output_gb_range": est_output_gb,
        "min_free_gb": min_free,
        "vram_risk": vram_risk,
        "reasons": reasons,
        "quality_notes": quality_notes,
        "time_estimate": time_estimate,
    }
