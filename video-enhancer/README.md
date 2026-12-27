> **Video-only since the split.** Still-image (manga/manhwa) upscaling — the
> old "Picture template", the `image`/`images`/`verify` CLI and `POST /api/image` —
> now lives in the separate **`manga-picture-upscale`** package. This package is
> video encoding / frame interpolation / upscaling only.

# REAL-Video-Enhancer — cloud video interpolation / upscaling

**Status:** runbook captured **and** landed as a runnable, standalone
side template: plan linter + RVE/FFmpeg command builders +
`video-enhancer` CLI + plan-builder slot on port **5011**, **plus image
upscaling for manga/manhwa** (still-image mode, tall-strip slicing,
batch + `.cbz`). 236 tests green including live synthetic encode proofs
(video testsrc → 2× with NVENC-probe fallback; image strip
320×2400 → verified 640×4800). **No GPU render has ever run**: no
Colab/Kaggle session, no model downloaded, no upstream
`rve-backend.py` invoked, no learned upscaler binary run — the cloud
checkpoints CP-0…CP-4 in [PLAN.md](PLAN.md) remain `todo`/`human`, and
the 2026-12-25 review ([PLAN.md](PLAN.md) §9) made the folder
**standalone-first**: local FFmpeg/image paths run anywhere, cloud is
one deployment profile among four.

**Date:** 2026-12-25 · **Origin:** owner-side execution plan for
`TNTwise/REAL-Video-Enhancer-Colab` (`RVEColab.ipynb`, commit `a8feeea`, 290 lines),
staged in `freeforall1932-design/dionysus` at
`workbench/projects/video-enhancer/` and brought here.

> **Migration note (2026-12-25):** this folder was vendored from
> `freeforall1932-design/dionysus` (`workbench/projects/video-enhancer/`,
> including its prepared koboldcpp drop-in) into `video-enhancer/`
> here — the same pattern as `manga-translator/`, `library-app/` and
> `redraw-harness/` — so the Colab notebook can fetch and launch it.
> Beyond the six prepared documents, the Dionysus linter code
> (`tools/runbook.py` + `tools/lint_runbook.py` + example plans + its
> 28 tests) was ported in as the `video_enhancer` package, and the
> encoding/upscaling command builders, slot, tests, CI workflow and
> Colab cell were added following the `redraw-harness/` precedent.
> The dionysus copy remains the upstream staging original; keep the
> two in sync manually.

| Document | What it is |
|---|---|
| [`HANDOFF.md`](HANDOFF.md) | **Start here.** The session-handoff brief for a fresh agent: what this is, the constraints, what to do next, and what is not verified |
| [`PLAN.md`](PLAN.md) | Checkpoints CP-0…CP-6 with per-checkpoint gates, the hard constraints, and the failure modes |
| [`BACKLOG.md`](BACKLOG.md) | Every item not shipped, in this repo's house format — IDs, status legend, depends-on column |
| [`RESEARCH.md`](RESEARCH.md) | The reusable part — model inventory, encoder presets, platform limits, account rules |
| `REAL-Video-Enhancer Colab & Kaggle Execution Plan.md` | The full runbook: Colab T4 setup, a complete port to Kaggle GPU T4 ×2, encoder presets, PyTorch vs TensorRT, single- and dual-GPU render, failure-mode table, and the audit of still-unverified items |

The folder follows this repository's existing companion-folder convention — the
same shape as `library-app/` (which has `HANDOFF.md`, `WORKLIST.md`, `WORKLOG.md`)
and `redraw-harness/` (which has `PLAN.md`, `BACKLOG.md`, `RESEARCH.md`).

## Run it (the template half)

Stdlib-only Python ≥3.11; FFmpeg is an external binary discovered at run
time (`--ffmpeg` > `$FFMPEG_BIN` > PATH > the `imageio-ffmpeg` wheel's
bundled binary). Nothing renders unless you explicitly `--execute` a
command — and per the owner rule in [PLAN.md](PLAN.md) §3, real renders
belong on Colab/Kaggle; locally only the synthetic probe path runs.

```sh
cd video-enhancer
python3 -m pip install .                      # video-enhancer{,-slot} scripts

video-enhancer lint plans/anime-2x-pytorch.json
video-enhancer build plans/anime-2x-pytorch.json -i in.mp4 -o out.mkv   # print rve-backend.py cmd
video-enhancer encode -i in.mp4 -o out.mkv --video-encoder x264_nvenc --no-nvenc --scale 2x
video-enhancer encode -i in.mp4 -o out.mkv --interpolate-factor 2 --input-fps 24   # FFmpeg minterpolate 24->48fps (NOT RIFE)
video-enhancer encode -i in.mp4 -o out.mkv --video-encoder av1 --quality high       # auto CRF 18 — no bitrate to set
video-enhancer probe                        # ffmpeg encoders + 3s NVENC preflight + labelled presets/numbering guide
video-enhancer smoke -o /tmp/rve_smoke      # LIVE proof: synthetic clip -> 2x encode -> verify
video-enhancer verify -i in.mp4 -o out.mkv --scale 2 --fps-factor 2   # assert the output contract
video-enhancer image -i page.png -o page_2x.png --scale 2x            # manga page upscale (lanczos template)
video-enhancer images ./chapter_pages -o ./upscaled --strip-height 2048 --archive chapter.cbz --execute
video-enhancer-slot                         # plan-builder UI/API on http://127.0.0.1:5011
python3 -m unittest discover -s tests -t .  # 236 tests (live encode skips only if no ffmpeg)
```

**Drive-thru (the frontend half):** start `video-enhancer-slot`, open
`http://127.0.0.1:5011`, and use the *Drive-thru* section — upload a
video or image, pick presets/scale, press **Upload & process**, watch
progress, download the result. That is the whole loop
(`POST /api/jobs` → poll `GET /api/jobs?id=` → `GET /api/jobs/file`),
the slot-host twin of manga-translator's Translator page. Processing
runs where the slot runs: FFmpeg template by default; frame
interpolation via FFmpeg `minterpolate` on any ffmpeg host
(`interpolate_mode=ffmpeg`, ×2–4 the probed fps — CPU, NOT RIFE), or
RIFE-style models only if the operator started the slot with
`--backend-py` (see `GET /api/drive/info`); when a job does **both**
steps, `stage_order` picks which runs first (Step 1 interpolate →
Step 2 upscale by default — see RESEARCH §22); image upscaling via the
operator's `--upscale-command` if set, else lanczos. Pick the
**content type** (anime / live-action / manga / manhwa) to get the
matching specific models suggested, a **quality tier**
(high/balanced/compact — auto CRF/CQ for AV1/VP9/NVENC/x264 alike,
*no bitrate to set*), and watch a live **ETA** plus a pre-flight
**hardware estimate** (Colab-T4-class crash check) while it runs.
Uploads carry presets only, never commands; set a token (`--token`)
before exposing the slot through any tunnel. Every preset/model
dropdown is labelled with what its numbers mean
(speed/quality/scale/version — CRF, NVENC p1–p7, upscale ×N, RIFE
versions…): see the page's numbering guide, [RESEARCH.md](RESEARCH.md)
§12. Full protocol: [RESEARCH.md](RESEARCH.md) §11 · model landscape
(FILM, AnimeSR, BasicVSR++, diffusion/LLM routes, why-not-FSR):
§13 · design rationale: [PLAN.md](PLAN.md) §§10–12.

| Piece | What it is |
|---|---|
| `video_enhancer/runbook.py` | The runbook's verified enums/thresholds as data (migrated verbatim from Dionysus) + human labels/`NUMBERING_GUIDE` decoding every preset/model number |
| `video_enhancer/lint.py` | Render-plan linter: presets must be RVE strings (not `h264_nvenc`), models/disk/backend rules |
| `video_enhancer/encode.py` | Command builders: RVE backend argv (runbook Cell 4 flag-for-flag, `--help`-gated optional flags), plain FFmpeg encode/scale argv with preset→encoder mapping + NVENC fallback, optional `minterpolate` frame interpolation, two-GPU split/concat/remux, ffmpeg/NVENC probes |
| `video_enhancer/cli.py` | `lint \| build \| encode \| probe \| smoke \| split \| concat` (dry-run by default) |
| `video_enhancer/image_upscale.py` | Still-image builders: ffmpeg-lanczos upscale or a caller-supplied `{input}/{output}` upscaler command (realesrgan/waifu2x/…), tall-strip slicing with overlap + `vstack` stitch, batch listing, `.cbz` packing |
| `video_enhancer/drive.py` | Drive-thru engine: spooled multipart uploads (disk, capped), single-worker job queue, enum-only job fields (content type, quality tier, specific models), ffmpeg-progress tracking with live ETA, cancel/delete; operator-configured RVE backend / upscaler only |
| `video_enhancer/model_probe.py` | Bring-your-own model-file compatibility check (headers only — safetensors/PyTorch/ONNX/ncnn verdicts, runbook-name recognition; Topaz `.tz`/TensorRT engines report proprietary-locked; uploads discarded, never executed/stored) |
| `video_enhancer/estimate.py` | Pre-flight workload/hazard heuristic (Colab-T4-class verdict, scratch/VRAM risk, sub-30 fps notes) attached to every drive job; learned-model time honestly unestimated |
| `video_enhancer/server.py` | Slot on **5011**: `GET /` plan-builder + drive-thru page, `GET /api/extra/version`, `GET /api/presets`, `GET /api/drive/info`, `POST /api/lint\|/api/build\|/api/encode\|/api/image`, `POST /api/model-probe` (BYO model-file check), `POST/GET/DELETE /api/jobs` (+ `/file` download); Translator-shaped CORS + optional `X-Video-Enhancer-Token` auth |
| `plans/` | Example plans: the two Dionysus video plans (anime 2× PyTorch; live-action 4K TensorRT two-GPU) + `manhwa-strip-2x.json` (image mode, strip-banded) |
| `config.example.json` · `pyproject.toml` · `requirements.txt` | Strict `--config` (flag > file > default, unknown keys → exit 2); console scripts; **zero runtime dependencies** |
| `.github/workflows/video-enhancer.yml` · last `colab.ipynb` cell | CI (incl. apt-ffmpeg so the live encode proof runs, not skips) · Colab launcher for the slot |

**Live proof captured 2026-12-25** (this sandbox, imageio-ffmpeg's
bundled `ffmpeg n9.0.2`, no GPU/driver): `probe` lists `h264_nvenc`
among the encoders yet the runbook's 3-second NVENC preflight
correctly fails (`nvenc_probe_ok: false` → recommends `libx264`);
`smoke --video-encoder x264_nvenc` therefore fell back to libx264 and
produced a verified encode — synthetic `640×360` input (49,095 B) →
`1280×720` H.264 `yuv420p` @ 24/1 + AAC (126,130 B). That is the
template's encoding/upscaling path proven end-to-end on a CPU encoder;
the NVENC-kept path is proven only on a machine where the probe passes
(CI/hosted runners exercise the same fallback). Image side, same
session: a synthetic 320×2400 strip (7,429 B) sliced into 800-row
bands → 2× → stitched to a verified 640×4800 PNG (29,694 B),
`verify --scale 2` PASS, plus batch + skip-if-verified + `.cbz`
round-trip in `tests/test_image_upscale.py`. The proven image path
is lanczos + slice/stitch mechanics; no learned upscaler binary was
run (point `--upscale-command`/`upscale_command` at yours).

**Standalone-first / lift-out (2026-12-25 review, [PLAN.md](PLAN.md) §9):**
this folder no longer needs KoboldCpp. It imports only the stdlib +
itself, carries its own MIT `LICENSE` (the repo root is AGPL-3.0 —
change that choice freely before any separate publication), and runs
in four profiles: **local FFmpeg template** (default; video
scale/encode + image lanczos, no GPU), **local RVE checkout**
(`build --execute` with `--backend-py`/`$RVE_BACKEND_PY`,
`$RVE_WORKDIR`, `$RVE_MODELS_DIR`), **Colab**, **Kaggle** (cloud
account rules unchanged for those two). To lift it out:
`cp -r video-enhancer ~/my-video-tool` (its
`.github/workflows/video-enhancer.yml` documents the CI shape to
bring along, with paths adjusted) — nothing references the parent
repo at runtime.

**Using this as a template for the next side project:** copy the folder
shape (`README` migration note + `HANDOFF`/`PLAN`/`BACKLOG`/`RESEARCH`
docs, stdlib-first package, `config.example.json`, `pyproject.toml`
console scripts, path-filtered CI workflow, tests pinning the external
facts, Colab cell fetching the package files by raw URL) and replace
`runbook.py`'s transcribed facts + `encode.py`'s builders with the new
domain. The slot port sequence is 5002 translator · 5010 redraw ·
5011 video-enhancer — take the next free port for the next slot.

---

## What this adds to this repo

This repo already **upscales** video locally. SD.cpp ships five upscalers under
`otherarch/sdcpp/src/model/upscaler/` — `esrgan.hpp` (Real-ESRGAN class),
`flash_vsr.hpp` (video upscaler), `h3_latent_upscaler.hpp`,
`ltx_latent_upscaler.hpp`, `mosr.hpp` — plus the video pipeline at
`otherarch/sdcpp/src/pipeline/video_upscale.cpp`.

It has **no frame interpolation**. A source-wide search for RIFE, GMFSS, GIMMVFI or
any frame-interpolation path finds nothing; every "interpolate" hit in this repo is
tensor/positional math (`ggml_interpolate`, context-length extrapolation, latent
upsampling), never optical-flow frame synthesis. So the repo can make a low-resolution
clip bigger, but it cannot make a 24 fps clip *smooth* — no slow-motion, no
frame-rate conversion, no judder removal.

REAL-Video-Enhancer fills exactly that gap, and it fills it in the cloud:

| Capability | In this repo today | Added by this plan |
|---|---|---|
| Image/video upscaling | ✅ SD.cpp: ESRGAN, FlashVSR, latent upscalers | (redundant) plus **anime-specific** 2×/4× models — AnimeJaNai, SPAN/Nomos, BHI |
| **Frame interpolation** | ❌ **absent** | ✅ RIFE 4.6/4.7/4.18/4.22/4.25, GMFSS, GMFSS_PRO, GIMMVFI_RAFT |
| Motion smoothness for animation | ❌ | ✅ anime-tuned: `rife4.22.pkl`, `GMFSS.pkl`, `GMFSS_PRO.pkl` |
| Live-action realism | ❌ | ✅ `rife4.18.pkl`, `GIMMVFI_RAFT.pth` |
| Hardware encode | ✅ NVENC/AMF/QSV in the recorder | ✅ T4 NVENC presets (`x264_nvenc`, `x265_nvenc`), with `libx264`/`libx265` fallback |

The anime upscalers matter here specifically because this repo's own art-side
projects are 2D manga/anime: `redraw-harness/` repairs black bars, blur and mosaic
regions in 2D art, and `manga-translator/` translates it. AnimeJaNai and the SPAN
family are trained for that material; SD.cpp's generic ESRGAN is not.

## Scope boundary — do not mix this up

| Part | Where it lives | In this folder? |
|---|---|---|
| The **runbook** (this folder) | `video-enhancer/` | ✅ here |
| The **models** | `https://github.com/TNTwise/video-enhancer-models/releases/download/models/` | downloaded at run time, **not vendored here** |
| The **upstream tool** | `https://github.com/TNTwise/REAL-Video-Enhancer-Colab` | cloned at run time, **not vendored here** |
| SD.cpp video upscaling | `otherarch/sdcpp/` (this repo) | ❌ **not here — do not move or re-implement it** |
| Local template profile (ffmpeg scale/encode; image lanczos or caller's upscaler) | — | ✅ `encode.py` / `image_upscale.py` in this folder, standalone (PLAN §9) |
| Still-image upscaling for manga/manhwa | ❌ nowhere in this repo (redraw explicitly avoids whole-image upscale) | ✅ this folder's image mode — separate step, never inside redraw's mask pipeline |

This is a **bring-your-own-video/image, standalone-first** pipeline
(cloud profiles included, PLAN §9). It does not replace
`otherarch/sdcpp/src/pipeline/video_upscale.cpp`, does not touch `redraw-harness/`,
`manga-translator/` or `library-app/`, and does not add a runtime dependency to this
repo. Nothing here runs inside KoboldCpp — the slot is a separate
process on port 5011, and the folder lifts out whole (see *Standalone-first* above).

## Accounts — keep the two separate

Two rules from the plan, and they are not optional:

- **Colab is the commercial/business account** (Google Workspace, paid). Paid GPU
  work belongs there.
- **Kaggle is the personal account.** Per Kaggle's Terms of Use (22 June 2025) the
  free tier is **personal, non-commercial** use only. Only personal work belongs there.

Do not run a business workload on the personal Kaggle account, and do not pool the
two accounts' credentials. The plan's two platforms are chosen on exactly this split:
Colab for commercial clips already in Drive, Kaggle for personal/overnight renders.

## Not verified here

The template code (linter, builders, slot, CLI) is tested — 190 tests
including a live synthetic-clip FFmpeg encode — but **no GPU render has
been executed**. Specifically unproven: that the stack
boots on a T4; that the pinned `RVEColab.ipynb` strings still match the upstream
`main` branch (the plan prints `rve-backend.py --help` and `requirements.txt` live
precisely because the CLI flags can drift); that the Kaggle container's NVENC works
against the bundled FFmpeg (the plan runs a 3-second synthetic NVENC test and falls
back to `libx264`/`libx265`); the exact `/tmp` free space; and the interactive idle
cutoff, where Kaggle's own docs conflict (20 min vs 60 min) — plan for 20. Section 6
of the plan is the full audit list and should be treated as a first-run checklist, not
as a footnote.

The two-GPU path additionally assumes identical output specs from both halves before
the lossless concat; a `Stream mismatch before concat` failure means the two halves
disagreed on fps/pix_fmt/resolution, not that the concat was wrong.
