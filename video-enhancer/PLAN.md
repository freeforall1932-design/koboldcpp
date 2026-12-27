> **Video-only since the split.** Still-image (manga/manhwa) upscaling — the
> old "Picture template", the `image`/`images`/`verify` CLI and `POST /api/image` —
> now lives in the separate **`manga-picture-upscale`** package. This package is
> video encoding / frame interpolation / upscaling only.

# PLAN — video-enhancer

**Status:** the runbook is **captured, not executed**. No Colab session, no
Kaggle session, no GPU, no Google account. Nothing in this folder has been run.

**Date checked:** 2026-12-25 · **Owner of execution:** Arena agent session ·
**This repo role:** cloud-side companion for the video-enhancement work

**Handoff:** [HANDOFF.md](HANDOFF.md) · **Worklist:** [BACKLOG.md](BACKLOG.md) ·
**Research:** [RESEARCH.md](RESEARCH.md) ·
**Runbook:** [REAL-Video-Enhancer Colab & Kaggle Execution Plan.md](REAL-Video-Enhancer%20Colab%20%26%20Kaggle%20Execution%20Plan.md)

Checkpoint states are `todo`, `doing`, `done`, `blocked` or `human` (human = needs
the owner's sign-off before the box can be ticked). A checkpoint's gate must pass
before the next one may start.

---

## 1. What this is

A capture of a complete, self-contained **cloud video-enhancement runbook** for
`TNTwise/REAL-Video-Enhancer-Colab` (Colab `GPU T4`, Kaggle `GPU T4 x2`):
RIFE / GMFSS / GIMMVFI frame interpolation plus SPAN / AnimeJaNai / Real-ESRGAN
upscaling, with FFmpeg or NVENC encode.

It is a **bring-your-own-video** pipeline. The upstream tool and the model
weights are fetched at run time; nothing is vendored into this repository.

---

## 2. Scope boundary — read this before assuming

**This repository is not changed by any of this.** No runtime dependency is
added, no existing file is touched, and
`otherarch/sdcpp/src/pipeline/video_upscale.cpp` is neither replaced nor
re-implemented. The plan describes a *separate*, cloud-side pipeline.

The relationship to this repository's own video path:

| | This repo (SD.cpp) | The plan (RVE) |
|---|---|---|
| Where it runs | **local**, on your own GPU | **cloud** (Colab / Kaggle) |
| Upscaling | 5 upscalers: `esrgan.hpp`, `flash_vsr.hpp`, `h3_latent_upscaler.hpp`, `ltx_latent_upscaler.hpp`, `mosr.hpp` | SPAN / AnimeJaNai / Real-ESRGAN / Nomos weights |
| Frame interpolation | **none** — a source-wide search for RIFE, GMFSS, GIMMVFI or any optical-flow frame synthesis returns nothing | RIFE 4.x / GMFSS / GIMMVFI |
| Model weights | local checkpoints | fetched from the releases URL at run time |

So: **this repo can make a low-resolution clip bigger, but cannot make a 24 fps
clip smooth.** The plan covers the missing half, on rented cloud GPUs.

Why this repository and not another: it already upscales video, it already has
the owner's own 2D art work (`redraw-harness/`, `manga-translator/`) whose
anime footage is exactly what these weights suit, and the owner authors it.

---

## 3. The owner's hard constraints — do not re-propose these

Decisions, not suggestions. From the owner's consolidated architecture report.

- **Video compute is cloud-only.** Routing encodes through the local RTX 3050 Ti
  Mobile is excluded by owner requirement, not by capability. Every path in the
  runbook is Colab or Kaggle.
- **Two accounts, kept separate.** One personal, one business. The commercial
  account is Colab; Kaggle is the personal, non-commercial one.
- **Kaggle's free tier is non-commercial** per its Terms of Use (22 June 2025).
  Commercial business video must not run on free Kaggle notebooks.
- **Do not pair Oracle Cloud CPU or GitHub Actions CPU with a cloud GPU.** Colab
  already bundles its own CPU/RAM; splitting raw video buffers across providers
  causes severe network bottlenecks, and free Colab prohibits SSH, tunnels and
  distributed workers.
- **GitHub Actions free hosted runners are not a video-encoding target.** No
  GPU (`*_nvenc` unavailable), ~2,000 min/month, 500 MB artifact cap.
- **Do not use a datacenter VPN or rotating-IP proxy for multi-key evasion or
  personal logins.** Datacenter ASN endpoints resemble bot/evasion traffic, and
  anti-circumvention tracks projects, billing and usage patterns — not IP alone.

---

## 4. Checkpoints

| CP | Checkpoint | Owner | Depends on | State | Gate (pass = next CP may start) |
|---|---|---|---|---|---|
| CP-0 | **Smoke test the pipeline** — Cell 2, then a 5-second clip, single GPU | Human | — | todo | First run **Cell 2** and capture the live `backend/requirements.txt` and the full `rve-backend.py --help` output — the CLI flags can drift on `main`. Then an interactive 5-second smoke test passes end to end in Colab on a T4: input pulled, render completes, output verified with `ffprobe`, output copied back to Drive (or `/kaggle/working`) — **evidence:** the captured `requirements.txt` and `--help` text, the `ffprobe` output showing codec, width, height, frame rate, duration and size, plus the Drive copy listing. Verify the **preset string** works: `x264_nvenc` (RVE) is not `h264_nvenc` (FFmpeg) |
| CP-1 | **Model and preset decisions recorded** | Agent | CP-0 | todo | One chosen interpolate model and one chosen upscale model, each with the exact filename from §2.2 of the runbook, plus the chosen video/audio/subtitle presets, are written into `RESEARCH.md` with the reason. Every string is an RVE preset, not a raw FFmpeg encoder name |
| CP-2 | **Kaggle port exercised** (`GPU T4 x2`) | Human | CP-1 | todo | The Kaggle path runs in an interactive session: NVENC preflight reported, `/tmp` free space measured, a render completes, and the output fits the 20 GB `/kaggle/working` cap or is pushed with `rclone` — **evidence:** the measured `/tmp` free space, the NVENC result, and the final file size. Do not mark `human` tasks done on the owner's behalf |
| CP-3 | **Two-GPU chunk-parallel render verified** | Human + Agent | CP-2 | todo | One long video is split at a keyframe into exactly 2 segments, both rendered concurrently (one per GPU, separate logs), the two outputs' stream signatures compared and **identical** (codec, width, height, pix_fmt, frame rate), then concatenated losslessly with the original audio and subtitles remuxed in — **evidence:** both `gpu_0.log` and `gpu_1.log`, the matching stream signature, and the final `ffprobe` of the merged file |
| CP-4 | **Unattended run** | Human | CP-3 | todo | A `Save Version -> Save & Run All (Commit)` run completes with the browser closed, and the output is retrieved — **evidence:** the run's completion state in Active Events and the retrieved file's size |
| CP-5 | **Encoder path decided** | Agent | CP-0 | todo | The NVENC-or-software question is answered for this repo's use: `x264_nvenc` / `x265_nvenc` if the container's driver supports it, else `libx264` / `libx265`. T4 has **no hardware AV1**. The decision and its evidence are in `RESEARCH.md` |
| CP-6 | **Integration with this repo's video path** | Agent | CP-1 | todo | The relationship to `otherarch/sdcpp/src/pipeline/video_upscale.cpp` is written down: when to use the local SD.cpp path (no cloud cost, no interpolation) and when to use the cloud RVE path (interpolation needed, or anime-specific weights). No code change; a documented decision |

**CP-6 is a documentation checkpoint on purpose.** Adding frame interpolation to
SD.cpp is a different and much larger project. This folder does not attempt it.

---

## 5. The failure modes you will hit

From the runbook's §5. These are the ones that cost real time.

| Symptom | Root cause | Fix |
|---|---|---|
| `unrecognized arguments: ...` | Upstream `main` renamed or removed a CLI flag | Read the printed `rve-backend.py --help` from Cell 2 and update the flag list; the runbook only adds optional flags after checking `HELP_TEXT` |
| `Cannot load libnvidia-encode.so.1` | The bundled FFmpeg needs a newer NVIDIA driver (570+/610+) than the container provides | Let Cell 4 auto-fallback to `libx264` / `libx265`, or `apt-get install -y --reinstall ffmpeg` |
| `Stream mismatch before concat` | One half rendered with a different fps, pix_fmt or resolution | Inspect `gpu_0.log` and `gpu_1.log`; identical models, factor and container settings on both halves |
| Job dies at ~20 min while watching the tab | Interactive idle timeout (docs conflict: 20 vs 60 min) | Use **Save & Run All (Commit)** for full renders |
| Disk full / out-of-space | Repo, models or intermediates written into the 20 GB `/kaggle/working` | Keep all work inside `/tmp/rve_work`; free intermediates before remux |
| TensorRT fails or stalls | Needs ~16 GB free disk, a slow per-resolution compile, and 8 GB+ VRAM | Stay on `BACKEND = "pytorch"` on a T4 |
| Audio or subtitles lost in `.mp4` | Copied codec is incompatible with the MP4 container | Keep `.mkv` output |
| Kaggle session rejected at startup | Phone unverified, or peak queue saturation | Verify the phone in Settings; retry off-peak; fall back to Colab |

---

## 6. The facts that must stay exact

Transcribed from the runbook and checked by the linter that lives with this
material. Getting one of these wrong fails late and expensively.

**Encoder presets** (RVE preset strings, *not* FFmpeg encoder names):
`libx264`, `libx265`, `vp9`, `av1`, `prores`, `ffv1`, `x264_vulkan`,
`x264_nvenc`, `x265_nvenc` · audio: `aac`, `libmp3lame`, `opus`, `copy_audio` ·
subtitle: `srt`, `ass`, `webvtt`, `copy_subtitle` · scene detect:
`pyscenedetect`, `none` · backend: `pytorch`, `tensorrt`.

> `h264_nvenc` and `hevc_nvenc` are **FFmpeg** encoder names. RVE wants
> `x264_nvenc` and `x265_nvenc`. Passing the FFmpeg name is the single most
> likely mistake here.

**Models** — interpolate: `rife4.25.pkl`, `rife4.6.pkl`, `rife4.7.pkl`,
`rife4.18.pkl`, `GIMMVFI_RAFT.pth`, `rife4.22.pkl`, `GMFSS.pkl`, `GMFSS_PRO.pkl` ·
upscale: `2x_ModernSpanimationV2.pth`, `2x_ModernSpanimationV3.pth`,
`2x_AnimeJaNai_V2_Compact_36k.pth`,
`2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth`, `up2x-latest-conservative.pth`,
`up3x-latest-conservative.pth`, `up4x-latest-conservative.pth`,
`4xNomos8k_span_otf_weak.pth`, `4xNomos8k_span_otf_medium.pth`,
`4xNomos8k_span_otf_strong.pth`, `2x_BHI_SpanPlusDynamic_Light.pth`.

All download from
`https://github.com/TNTwise/video-enhancer-models/releases/download/models/{model}`.

**Disk**: ≥10 GB free for PyTorch, ≥16 GB for TensorRT, ≥25 GB for 4K.
Kaggle's `/kaggle/working` is capped at 20 GB.

---

## 7. Not verified here

- **Nothing was executed.** No Colab session, no Kaggle session, no GPU, no
  Google account, no model downloaded, no `rve-backend.py` invoked, no output
  file produced.
- **The upstream CLI flags were not verified.** `main` can rename them; the
  runbook guards optional flags (`--ffmpeg_path`, `--overwrite`) by inspecting
  `--help` at run time. That guard still needs a live `--help`.
- **The NVENC behaviour of the December 2026 Kaggle image is unknown.** Both
  cells run a 3-second synthetic NVENC test and auto-fallback to `libx264`.
- **Model availability is unverified.** The filenames are as captured; whether
  each release asset still exists was not checked.
- **Colab and Kaggle quotas, queue lengths and phone-verification rules are
  dated.** The runbook's §6 lists them as still-unverified.
- **The Kaggle path is personal, non-commercial use only.**

---

## 8. Template implementation landed (2026-12-25) — checkpoints unchanged

The Dionysus-prepared drop-in was applied here and built out into a
runnable side template (see [HANDOFF.md](HANDOFF.md) §10). This does
**not** advance CP-0…CP-4: those gates need a real Colab/Kaggle session
and stay `todo`/`human`. What the landing adds, mapped to the plan:

| Plan piece | Landed here | Evidence |
|---|---|---|
| §6 "facts that must stay exact" | `video_enhancer/runbook.py` + `lint.py` (ported from Dionysus `tools/`) | `tests/test_runbook.py` re-reads the vendored runbook Markdown and asserts every preset/model string still appears |
| CP-5 encoder decision (prepared) | `encode.resolve_video_preset` + `probe_nvenc`: NVENC preset kept only on a passed 3 s preflight, else `libx264`/`libx265` fallback; AV1 flagged software-only | Live probe 2026-12-25: encoder listed but preflight failed → fallback taken (README *Run it*) |
| CP-3 split/concat arithmetic (prepared) | `encode.split_command` / `concat_command` / `remux_command` from `runbook.split_times` + `stream_signatures_match` | `tests/test_encode.py` pins segment times, maps and list escaping |
| CP-6 local-vs-cloud decision | Documented in [README.md](README.md) scope table + [RESEARCH.md](RESEARCH.md) §9; SD.cpp untouched | — |
| Side-template convention | Package + CLI + slot (5011) + config + CI + Colab cell, mirroring `redraw-harness/` | 95 tests green incl. live synthetic encode (`tests/test_live_encode.py`) |

Local-execution boundary for the template (owner rule, §3): the only
executed encode is the synthetic probe clip (`video-enhancer smoke` /
`test_live_encode.py`) — the same 3-second testsrc shape the runbook's
own NVENC preflight uses. No real video is routed to the local GPU by
this folder; renders stay cloud-only.

---

## 9. Owner-requested review (2026-12-25): is this plan already optimal?

**Verdict: the factual core was already near-optimal; the operational
plan was not.** What follows is the review that produced the
standalone-first/image landing. §8's local-execution boundary above is
superseded by the decision update in this section.

### Already optimal — kept unchanged

- **Exact-string fidelity.** Transcribing the runbook's enums/filenames
  as data and pinning them with tests that re-read the vendored
  Markdown is the right defence against the expensive failure mode
  (a renamed preset aborting a 12-hour session). Nothing in the review
  weakened this.
- **Vocabulary separation + probe semantics.** RVE preset strings vs
  FFmpeg encoder names kept apart, NVENC kept only on a *passed*
  preflight (a listed encoder that cannot load its library correctly
  probes false — measured), software fallback identical to the runbook.
- **Two-GPU split correctness.** Video-only `-f segment` split,
  stream-signature equality before lossless concat, original
  audio/subtitles remuxed — the plan's strongest section.
- **Account separation for cloud profiles** (Colab commercial /
  Kaggle personal non-commercial) — retained verbatim for anyone who
  uses those profiles.

### Findings (severity = cost of leaving it unfixed)

| # | Finding | Sev | Disposition in this landing |
|---|---|---|---|
| F1 | **Cloud-only + `human` CP-0…CP-4 made the folder unexecutable**: the only sanctioned paths needed the owner's Google accounts and GPU sessions, so the template could plan everything and run nothing. A tool plan whose every gate is someone else's cloud is a document, not a tool. | Critical | **Fixed — standalone-first.** Four profiles now: local FFmpeg template (works today, no GPU), local RVE checkout (user-supplied backend, `build --execute`, `$RVE_*` env), Colab, Kaggle. Cloud rules bind only the cloud profiles |
| F2 | **No image mode**, although the upscale models *are* still-image models (video is them, per frame) and this repo's art side is manga-first. The most testable, most useful half was missing. | High | **Fixed.** `mode: image` plans, `image`/`images` CLI (lanczos template or caller-supplied upscaler command), strip slicing, batch report + `.cbz`, slot `/api/image` |
| F3 | **No tiling anywhere.** Whole-frame/whole-image upscaling is the classic VRAM OOM — fatal for manhwa strips (10k+ px tall) and 4K frames alike. The plan worried about *disk* (§4.2) but never about *image-size vs VRAM*. | High | **Fixed template-side**: `strip_height`/`overlap` banding with trimmed `vstack` stitch (proven 320×2400→640×4800 exact). RVE-backend-internal tiling stays upstream's problem (backlog V-11) |
| F4 | **Verification was manual eyeballing** (`ffprobe` output pasted as "evidence"). No asserted contract for output dims / fps / duration. | Medium | **Partially fixed**: `verify` subcommand asserts scale ratio, interpolation fps factor and duration preservation. Exact frame-count needs ffprobe — backlog |
| F5 | **No resume/skip for hours-long jobs.** redraw-harness already had skip-if-verified + report.json; encodes got nothing — a crash at hour 9 restarts from zero. | Medium | **Partially fixed**: `images` batch has skip-if-verified + `report.json` + continue-on-error. Video chunk-manifest resume is backlog V-8 |
| F6 | **Model downloads unpinned.** Filenames fetched from a releases URL with no integrity check; a swapped/corrupt asset fails hours in, or worse, silently. | Medium | **Partially fixed**: linter warns `model-unpinned` unless the plan pins `model_sha256`. Enforced download/verify helper is backlog V-9 |
| F7 | **HDR/pix_fmt not preserved** by the FFmpeg template (builder is probe-free, so 10-bit input can come out 8-bit unnoticed). | Medium | Backlog V-10; `verify` now at least reports pix_fmt changes via probe payloads |
| F8 | **No local RVE profile**: Colab paths (`/tmp/rve_work`) baked in, `build` could only print. | Medium | **Fixed**: `--backend-py`/`--models-dir`/`--workdir`/`--python` (flags > `$RVE_*` env > defaults) and `build --execute` |

### Decision update (supersedes §3 bullet 1 for this folder)

Owner direction 2026-12-25: **standalone-first.** The "video compute is
cloud-only / local GPU excluded" rule no longer binds this template —
running it on the owner's own hardware is the owner's choice, and the
folder is now liftable as a standalone project (own `LICENSE`, no
parent-repo imports). Everything else in §3 stands unchanged for the
cloud profiles: account separation, Kaggle non-commercial, no
Oracle/Actions pairing, no VPN evasion. CP-0…CP-4 gates are *not*
retroactively passed — they still describe real T4 evidence, now
simply as the Colab/Kaggle profile's checklist rather than the only
path in the plan.

---

## 10. Drive-thru frontend ↔ backend (owner question, 2026-12-25)

The owner asked: the plan talks about processing video — what about
the frontend talking to the backend? Can it be drive-thru simple:
*I hand over (upload) a video, it processes it, and spits it back for
me to download?*

**Yes — and that asymmetry was the plan's real gap.** §§1–9 described
the kitchen (runbook, presets, cloud GPUs) in detail and the counter
(dropping a file in, getting the result out) not at all: the slot
built command strings for a human to paste into a notebook. This
section adds the counter. It mirrors the proven Translator-slot shape
in `manga-translator/` (drop files in the browser → download outputs)
adapted for payloads three orders of magnitude larger.

```
browser ──POST /api/jobs (multipart: file + enum fields)──▶ slot
browser ◀──201 {id, state: queued}────────────────────────── slot
browser ──GET  /api/jobs?id=… (poll)───────────────────────▶ slot worker
        queued → running (progress 0..1 from ffmpeg time= markers)
              → done {output_name, probe} | error {message, log tail}
browser ◀──GET /api/jobs/file?id=…&name=… (the result)───── slot
browser ──DELETE /api/jobs?id=… (cancel + cleanup)────────▶ slot
```

Three design decisions worth recording, because the naive version of
"just upload and process" gets each of them wrong:

1. **What runs is decided by the operator, not the uploader.**
   Uploads carry only validated enum fields (runbook presets, scale
   1–4, fixed containers). A command-supplying field would be remote
   code execution the moment this slot is tunnelled. The interpolation
   case makes this concrete: asking for RIFE on a slot with no
   `--backend-py` configured is refused (400, plainly worded), not
   silently degraded to a lanczos resize.
2. **Uploads are spooled to disk, never RAM.** Videos are GB-scale;
   the multipart parser streams to a temp file under a configurable
   cap (default 512 MB → 413 past it) and walks boundary offsets.
3. **One job at a time, honestly.** A single worker queue; the UI and
   `/api/drive/info` say so. Parallel encodes on one host mostly buy
   contention, and a second worker is a config decision (backlog
   V-13), not a default.

Proven end-to-end in `tests/test_drive_thru.py` (15 tests): video
round-trip (upload 640×360 mp4 → 1280×720 mkv download, probed),
image round-trip, traversal filename sanitized, oversize 413,
token auth, interpolation-without-backend 400, wrong-name download
404. **Not** claimed: resumable/chunked uploads (V-12), multi-worker
execution (V-13), or any GPU interpolation through the slot (needs an
operator-configured backend on the host — the T4 evidence is still
CP-0's to produce).

---

## 11. Label the numbers + interpolation for everyone (owner follow-up, 2026-12-25)

Two owner questions landed together: *did you properly label the
numbering — which numbers mean speed or quality, for encoders and
upscalers?* and *can frame interpolation be added — it was supposed
to be there too?*

**Audit answer to the first: no, not in the UI.** The exact strings
were pinned by tests and the meanings sat in RESEARCH tables, but
every dropdown showed raw tokens (`x264_nvenc`,
`2x_AnimeJaNai_…_430k.pth`, `rife4.25.pkl`, bare `1 2 3 4` scales),
and the template's actual quality dials (`-crf 18`, `-preset medium`,
NVENC `-preset p4`) were hardcoded constants nobody saw explained.
Fixed with one decode table in code — `runbook.NUMBERING_GUIDE` +
`describe_*` helpers — surfaced identically in `/api/presets`
(`*_labeled`, wire values unchanged), the slot page (labelled
dropdowns, scale/interpolation-factor wording, a "How to read the
numbers" box rendered from the API), and CLI `probe`. The short
version: 264/265 = codec generation; CRF lower-number = higher
quality; NVENC p1→p7 = fastest→slowest/best; x264 preset words the
same direction; upscale leading Nx = magnification, other filename
numbers = upstream variant tags; RIFE numbers = versions;
`interpolate_factor` = fps multiplier. Full table: RESEARCH §12.

**Answer to the second: yes — it was there, but gated.** RIFE-style
interpolation existed in the plan/linter/RVE-command builder and in
drive-thru *only* behind an operator-configured `--backend-py`
(otherwise a plain 400). A slot host with just ffmpeg — the common
case — could not interpolate at all. Added as a third, explicitly
distinct mode rather than a silent substitution: FFmpeg's
`minterpolate` (drive-thru `interpolate_mode=ffmpeg`, factor 2–4 on
the probed input fps; CLI `encode --interpolate-factor`). It is CPU,
slower than a plain encode, and artifact-prone next to RIFE — so it
is labelled NOT-RIFE in every warning, refused when combined with a
named RIFE model (400: pick one algorithm), and unavailable modes are
greyed out in the UI from `/api/drive/info`. Live-proven:
24 fps synthetic → 48 fps download.

What did *not* change: naming a RIFE model in a plan still warns
that the plain FFmpeg template does not apply it (minterpolate even
when also requested does not count as applying it), and the GPU/RVE
evidence gates (CP-0…) are untouched.

---

## 12. Right model per content, quality without bitrates, Colab odds (owner follow-up, 2026-12-25)

Four owner asks landed together: *specific model for specific
content (anime &c.)*; *choose format/encoding like AV1 at high
quality without tinkering with bitrate — auto-calculate from
quality*; *while waiting on the website in Colab, show estimated
time-to-finish and estimate the hardware required / whether it will
crash at predetermined Colab limits*; and *find every
upscale/interpolation model, incl. LLM-based ones, that can actually
compensate sub-30 fps anime — and why FSR works realtime but not
here*. (The landscape/FSR research half is RESEARCH §13; this section
records the shipping decisions.)

1. **Content picks the model family — and only runnable choices are
   offered as runnable.** `content_type`
   (`auto|anime|live-action|manga|manhwa`) groups the verified
   runbook models into recommendations (anime: GMFSS_PRO/rife4.22 +
   AnimeJaNai/ModernSpanimation; live-action: RIFE 4.18/GIMMVFI +
   Nomos/BHI; manga/manhwa stills: sharp/conservative anime weights,
   no interpolation). Plans lint-warn on a clear family crossover.
   Drive-thru accepts a per-upload `upscale_model` but *honours it
   only where it can run*: RVE backend for video, an operator
   `{model}` upscaler template for images. Naming a learned model on
   a slot that cannot run it is a plain 400 (the interpolation rule
   from §10, generalised) — never a silent lanczos substitution. The
   page auto-suggests the family when content_type changes, but only
   sets a learned model when the backend line says one is configured.
2. **Quality is a tier, bitrate does not exist.** `quality`
   (`high|balanced|compact`, plan + CLI + drive-thru) maps to
   per-encoder CRF/CQ + preset profiles in
   `encode.QUALITY_PROFILES`: high = CRF 16/slow, NVENC p6/CQ 16,
   VP9/AV1 CRF 18; balanced = today's CRF 18/medium, NVENC p4/CQ 19;
   compact = CRF 23/fast, NVENC p3/CQ 23 (audio 256/192/128k follows
   the tier). This is constant-quality sizing: the encoder spends
   bits where the picture needs them. AV1/VP9 previously passed
   through bare (encoder-default quality); they now get the tier's
   CRF. Lossless encoders warn that the tier has no dial for them;
   the RVE backend path warns the tier doesn't apply (no verified
   CRF flag upstream).
3. **Two time numbers, never conflated.** The *pre-flight estimate*
   (`estimate.py`, every job + probed CLI encodes) is a labelled
   heuristic against a Colab-T4-class reference (~15 GB usable VRAM):
   verdict (`likely_ok|caution|likely_to_fail`) with reasons —
   4K-class learned frames, unsticed tall strips, runbook scratch
   minimums (10/16/25 GB), hour-plus sessions, slow software
   encoders at scale — plus rough output-size and (template-only)
   encode-time ranges. Learned-model *inference time is explicitly
   not estimated*: no measured throughput exists until CP-0/V-16.
   The *live ETA* is measured from the running job's own elapsed
   time vs progress and shown next to the progress bar while the
   owner waits with the page open; the estimate line sits under it.
4. **Model landscape:** RESEARCH §13 inventories the wider field
   (FILM, IFRNet/AMT/FLAVR, DAIN-class, SVFI's Tariff/DRBA/UMSS,
   AnimeSR, BasicVSR++/RealBasicVSR, waifu2x, Anime4K, VEnhancer,
   STAR, SUPIR) with wired/reachable/research-only status. Headline
   conclusions: sub-30 fps anime is bounded by cadence (held frames,
   cut handling) more than by network choice — ×2 steps with
   GMFSS-class animation models is the honest recipe; diffusion/LLM-
   guided routes hallucinate detail and STAR-class VRAM (≥24 GB)
   already exceeds a T4; and FSR is a realtime *display* system fed
   by engine motion-vectors/depth/jitter/HUD plates that video files
   simply do not contain, optimising latency over per-frame fidelity
   at base rates it assumes are already healthy. Integration of the
   credible external candidates (AnimeSR/BasicVSR++, FILM/Fortuna)
   is backlog V-15, gated on a verified backend and per-model
   license checks — not promised as downloads.

13. **Bring-your-own model files are checked, never trusted
    (2026-12-25).** The drive-thru page defaults to open-source
    runbook models; a "my own model file" option reveals an upload
    slot whose only job is a compatibility verdict (`model_probe.py`:
    header/entry-list inspection only — no unpickling, no graph
    execution, uploads discarded after probing). Open formats
    (safetensors, PyTorch, ONNX, ncnn pairs) report what backend or
    operator command they would need; proprietary app containers
    (Topaz `.tz`, TensorRT engines) report `proprietary_locked`.
    Execution, when wanted, stays on the existing open paths (RVE
    backend by name, operator upscaler command) — the probe is the
    front door for evaluating external candidates (V-15), not a
    loader, and the endpoint enqueues nothing.
