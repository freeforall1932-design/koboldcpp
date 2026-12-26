# BACKLOG — real-video-enhancer

Every item not shipped. House format: **IDs**, a **status legend**, and a
**depends-on** column, so "queued" never quietly means "forgotten".

**Status legend**

| Status | Means |
|---|---|
| `done` | Shipped on this branch and tested |
| `partial` | Exists, incomplete or unproven |
| `scaffold` | Structure/interface only, no real behaviour |
| `none` | Not started |
| `blocked` | Waiting on the owner or on evidence |
| `review` | Written, awaiting owner sign-off |

**Section A is `review`, except R-5 which is `done`** (migrated 2026-12-25,
section F). The runbook is captured; no GPU render has been executed. See
[PLAN.md](PLAN.md) for the checkpoints and their gates.

---

## A. Capture (done in this repository, nothing run)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **R-1** | Runbook captured verbatim from the owner's Drive file | **review** | — | `REAL-Video-Enhancer Colab & Kaggle Execution Plan.md`; sha256 matches the Drive original |
| **R-2** | Model inventory, encoder presets, backend rules, platform limits, failure modes | **review** | R-1 | `RESEARCH.md` |
| **R-3** | Checkpoint plan with per-checkpoint gates, in this repo's house format | **review** | R-1 | `PLAN.md` — CP-0…CP-6 |
| **R-4** | This backlog | **review** | R-3 | — |
| **R-5** | Reusable linter + runbook facts, kept in `freeforall1932-design/dionysus` | **done** | R-1 | Dionysus `workbench/projects/real-video-enhancer/tools/` — 28 tests; checks presets, models, disk and the two-GPU split arithmetic offline. **Migrated 2026-12-25** into this folder as `real_video_enhancer/runbook.py` + `lint.py` (see section F) |

## B. First run (CP-0)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **V-0** | Verify the runbook's Cell 2 against the live upstream | **none** | R-1 | Run Cell 2 in Colab PAYG (commercial) or Kaggle (personal). Capture `backend/requirements.txt` and the full `rve-backend.py --help` output. The CLI flags can drift on `main`, and the runbook only adds optional flags after checking `HELP_TEXT` |
| **V-1** | 5-second interactive smoke test in Colab on a T4 | **none** | V-0 | Human; needs the owner's Google account. Pull input → render → `ffprobe` the output → copy back to Drive |
| **V-2** | Confirm the NVENC preset string is RVE's, not FFmpeg's | **none** | V-1 | `x264_nvenc` (RVE) ≠ `h264_nvenc` (FFmpeg). The single most likely mistake; the runbook's Cell 4 auto-falls back to `libx264` if NVENC fails |
| **V-3** | Record the measured `/tmp` free space and the NVENC preflight result | **none** | V-1 | Feeds the disk decision in V-6 |

## C. Decisions (CP-1, CP-5)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **D-1** | Choose one interpolate model | **none** | V-1 | Exact filename from the runbook's §2.2. `rife4.25.pkl` is the balanced default; `GMFSS.pkl` / `GMFSS_PRO.pkl` for anime motion; `rife4.18.pkl` or `GIMMVFI_RAFT.pth` for live action |
| **D-2** | Choose one upscale model | **none** | V-1 | `2x_ModernSpanimationV2.pth` is the fast 2x baseline; `2x_AnimeJaNai_V2_Compact_36k.pth` the compact anime 2x; `4xNomos8k_span_otf_*` for live-action 4x |
| **D-3** | Choose the encoder presets | **none** | V-2 | Video from `libx264` / `libx265` / `x264_nvenc` / `x265_nvenc`; audio `copy_audio`; subtitle `copy_subtitle` |
| **D-4** | Choose the scene-detect threshold | **none** | V-1 | Default `3.5`; `2.5`–`3.0` for subtle anime cuts. Lower = more sensitive |
| **D-5** | Decide NVENC vs software encode | **none** | V-2, V-3 | T4 has **no hardware AV1**. Fall back to `libx264` / `libx265` when the driver lacks `libnvidia-encode.so.1` |
| **D-6** | Write every decision into `RESEARCH.md` with its reason | **none** | D-1…D-5 | So the next session does not re-derive them |

## D. Scale (CP-2, CP-3, CP-4)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **S-1** | Exercise the Kaggle `GPU T4 x2` port | **none** | D-6 | Human. Personal **non-commercial** use only per Kaggle's ToS. Phone verification required; queues can exceed 2,000 at peak |
| **S-2** | Two-GPU chunk-parallel render | **none** | S-1 | Split the **video only** at a keyframe with `-f segment` so audio and subtitles stay untouched in the original, zero overlap and zero gap. One GPU per process, separate logs |
| **S-3** | Compare the two halves' stream signatures before concat | **none** | S-2 | codec, width, height, pix_fmt, frame rate must match exactly, or the concat silently produces a broken file |
| **S-4** | Concat the halves and remux the original audio + subtitles | **none** | S-3 | Lossless video concat, then `-map 0:v:0 -map "1:a?" -map "1:s?" -c copy` against the original |
| **S-5** | Confirm the output fits the 20 GB `/kaggle/working` cap, or push it with `rclone` | **none** | S-4 | Above ~19 GB the runbook refuses to copy and requires the rclone Secret |
| **S-6** | Unattended run via `Save & Run All (Commit)` | **none** | S-5 | Browser closed, up to 12 h in a fresh batch container. The interactive idle cutoff does **not** kill a commit |

## E. Integration with this repository (CP-6)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **I-1** | Document when to use the local SD.cpp path vs the cloud RVE path | **none** | D-6 | Local: no cloud cost, no interpolation. Cloud: interpolation needed, or anime-specific weights. **No code change** |
| **I-2** | Decide whether SD.cpp should ever gain frame interpolation | **none** | I-1 | Out of scope here. A separate and much larger project; this folder does not attempt it |

## G. Standalone-first review landing (2026-12-25, PLAN §9)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **T-8** | Standalone-first profiles + lift-out (LICENSE, env-driven local RVE, `build --execute`) | **done** | T-5 | PLAN §9/F1/F8. Cloud-only (§3) superseded for template scope; cloud account rules unchanged for cloud profiles |
| **T-9** | Image mode for manga/manhwa (`mode: image`, strip slicing, batch + CBZ, slot endpoint) | **done** | T-3 | PLAN §9/F2/F3. Lanczos template or caller-supplied `{input}/{output}` upscaler command; learned models never vendored |
| **T-10** | `verify` subcommand (dims/fps/duration contract) | **partial** | T-3 | PLAN §9/F4. Scale + fps-factor + duration asserted; exact frame count needs ffprobe |
| **V-8** | Video resume/chunk manifest (skip-if-verified per chunk, like `images`) | **none** | T-10 | PLAN §9/F5. Hours-long renders still restart from zero |
| **V-9** | Enforced model pinning (download + sha256 verify helper) | **partial** | T-9 | PLAN §9/F6. Linter warns `model-unpinned`; nothing downloads or verifies yet |
| **V-10** | HDR/pix_fmt preservation in the FFmpeg template (probe-aware build) | **none** | T-10 | PLAN §9/F7. 10-bit input can still come out 8-bit |
| **V-11** | Confirm RVE-backend internal tiling/VRAM behaviour on tall/4K frames | **none** | V-1 | PLAN §9/F3 (upstream half). Template-side strip slicing landed; backend-side unknown until CP-0 |

## H. Drive-thru frontend ↔ backend (2026-12-25, PLAN §10)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **T-11** | Drive-thru slot: upload → queued job → progress poll → download (+ cancel/delete, `/api/drive/info`) | **done** | T-5 | `drive.py` + server glue + UI section. Enum-fields-only uploads; operator-configured backend/upscaler; spooled uploads with cap; 1 worker |
| **V-12** | Resumable/chunked uploads for multi-GB sources on slow links | **none** | T-11 | Current parser needs one complete multipart body under the cap |
| **V-13** | Multi-worker job execution (configurable concurrency) | **none** | T-11 | Single worker by design (PLAN §10 decision 3); revisit with measured contention |
| **T-12** | Label every preset/model number (speed/quality/scale/version) + FFmpeg `minterpolate` interpolation mode | **done** | T-11 | `runbook.NUMBERING_GUIDE`/`describe_*` → `/api/presets` `*_labeled`, slot UI, CLI probe; drive-thru `interpolate_mode=ffmpeg|rve|none` + CLI `encode --interpolate-factor`; live 24→48 fps proof (RESEARCH §12, PLAN §11) |
| **V-14** | Minterpolate quality/speed tuning vs RIFE on real footage | **none** | T-12 | Template defaults (`mci`/`aobmc`/`bilat`, `mb_size` default); measure artifacts + wall time before exposing knobs |
| **T-13** | Content-specific models + auto quality tiers (no bitrate knob) | **done** | T-12 | `content_type` recommendations (`runbook.MODEL_RECOMMENDATIONS`), per-upload `upscale_model` honoured only where executable (RVE backend / operator `{model}`), lint crossover warnings, `quality=high\|balanced\|compact` → per-encoder CRF/CQ profiles (AV1/VP9/NVENC included) |
| **T-14** | Pre-flight hardware estimate + live ETA for the Colab wait | **done** | T-11 | `estimate.py` heuristic vs Colab-T4-class reference (verdict/reasons/min-free/VRAM risk; learned-model time honestly unestimated) on every drive job; measured `elapsed_seconds`/`eta_seconds` while running, shown in the page |
| **V-15** | Integrate an external temporal anime SR / newer VFI backend | **none** | T-13 | Candidates researched in RESEARCH §13: AnimeSR / BasicVSR++ (temporal SR), FILM / GMFSS-Fortuna (VFI). Needs a verified backend + license check per model; diffusion/LLM-guided routes (VEnhancer/STAR/SUPIR) rejected for fidelity + VRAM reasons recorded there. Front door landed: `model_probe.py` + `POST /api/model-probe` give any BYO file a check-only compatibility verdict (RESEARCH §17); backend *execution* still gated on a verified loader + per-model license |
| **V-16** | Replace estimator heuristics with measured throughput/VRAM | **none** | T-14, CP-0 | First real RVE run should record wall time, peak VRAM and whether the backend tiles internally (see also V-11); feed back into `estimate.py` ranges |
| **V-17** | DLSS / Lossless Scaling comparison + playback-tip only | **evaluated — no integration** | — | RESEARCH §14: both are engine-fed (DLSS) or display-capture (LSFG, proprietary, Windows/windowed-only, no SDK/filter) — nothing embeddable in a headless batch slot. Optional user-side tip only: view files through Lossless Scaling on a Windows desktop. Revisit only with a local bake-off (V-16) or if THS ships an API |
| **V-18** | Evaluate diffusion VSR (SeedVR2/FlashVSR-class) for anime + T4 feasibility | **none** | V-15, V-16 | RESEARCH §15: one-step diffusion VSR is Apache-2.0/open but generative (texture invention, cel-line risk unmeasured); authors' speed/VRAM figures are A100-class (FlashVSR-Tiny 11.1 GB peak is the only near-T4 datapoint). Needs a short-clip T4/Kaggle run + anime line-art check before any backend or estimator wiring. VideoProc-class tools (incl. V9 MCP local-app control) evaluated — no integration |
| **V-19** | Owner-clip bake-off: VideoProc vs Topaz vs Colab open stack | **none** | V-16 | RESEARCH §16 comparison is from vendor docs + third-party tests (no VideoProc-FI bake-off found; owner has both apps but no GPU — locals need GTX 960-class / 6 GB VRAM+, neither app runs on Linux/Colab). Protocol: one short reference clip (anime + live-action) through (a) VideoProc, (b) Topaz, (c) this slot's Colab presets; record wall time, peak VRAM, flicker/scene-cut behaviour, blind preference. Needs owner's GPU access or paid cloud credits for (a)/(b) |

---

## Not on this list

- **Adding interpolation to SD.cpp.** Deliberately excluded — see I-2.
- **Vendoring model weights.** The runbook fetches them at run time; the
  repository stays free of large binaries.
- **Commercial work on free Kaggle.** Barred by Kaggle's ToS.
- **Local-GPU encoding.** Excluded by owner requirement, not by capability.
