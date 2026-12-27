> **Video-only since the split.** Still-image (manga/manhwa) upscaling — the
> old "Picture template", the `image`/`images`/`verify` CLI and `POST /api/image` —
> now lives in the separate **`manga-picture-upscale`** package. This package is
> video encoding / frame interpolation / upscaling only.

# SESSION HANDOFF — video-enhancer, read this first

Handoff document for the koboldcpp fork's `video-enhancer/` folder. If you
(or a fresh agent session) are picking this up, everything important is here.

**Status: captured, not executed.** No Colab session, no Kaggle session, no GPU,
no Google account, no render. Nothing here has been run.

---

## 1. What this project is

A complete **cloud video-enhancement runbook** for
`TNTwise/REAL-Video-Enhancer-Colab` — frame interpolation (RIFE / GMFSS /
GIMMVFI) plus upscaling (SPAN / AnimeJaNai / Real-ESRGAN / Nomos), with FFmpeg
or NVENC encode, run on Google Colab `GPU T4` or Kaggle `GPU T4 x2`.

It is a **bring-your-own-video** pipeline: the upstream tool and the model
weights are fetched at run time. Nothing is vendored into this repository.

**This repository's code is not changed by any of this.** No runtime dependency
is added, no existing file is touched, and
`otherarch/sdcpp/src/pipeline/video_upscale.cpp` is neither replaced nor
re-implemented.

---

## 2. Why it lives in this repository

This fork already owns the owner's Colab GPU work — `colab.ipynb` at the root,
plus the `library-app/`, `manga-translator/` and `redraw-harness/` companions,
which share the same Colab account rules, the same workflow and the same
house-style folder layout. A video-enhancement capability belongs with them
rather than in a scattered one-off.

The anime-specific weights (AnimeJaNai, ModernSpanimation, SPAN/Nomos, BHI)
serve this repository's own 2D art work — `manga-translator/` and
`redraw-harness/` — better than SD.cpp's generic ESRGAN does.

### The honest scope note

This folder does **not** fill a gap inside SD.cpp. SD.cpp's own video path is
**local**-GPU; the runbook is **cloud-only** by owner requirement. So this is a
*companion cloud capability*, not an extension of the local pipeline.

| | This repo's SD.cpp path | This folder's cloud path |
|---|---|---|
| Where it runs | **local**, on your own GPU | **cloud** (Colab / Kaggle) |
| Upscaling | 5 upscalers: `esrgan.hpp`, `flash_vsr.hpp`, `h3_latent_upscaler.hpp`, `ltx_latent_upscaler.hpp`, `mosr.hpp` | SPAN / AnimeJaNai / Real-ESRGAN / Nomos weights |
| Frame interpolation | **none** anywhere in the tree | RIFE 4.x / GMFSS / GIMMVFI |
| Weights | local checkpoints | fetched at run time from the releases URL |
| Cost | free, uses your GPU | cloud quota, and the Kaggle tier is personal-use only |

**When to use which** is checkpoint **CP-6** in [PLAN.md](PLAN.md). It is a
documentation checkpoint on purpose: adding frame interpolation to SD.cpp is a
different and much larger project, tracked as **I-2** in
[BACKLOG.md](BACKLOG.md), and this folder does not attempt it.

---

## 3. What is in this folder

| File | What it is |
|---|---|
| [PLAN.md](PLAN.md) | checkpoints CP-0…CP-6 with per-checkpoint gates, the hard constraints, and the failure modes |
| [BACKLOG.md](BACKLOG.md) | every item not shipped, in house format (IDs, status legend, depends-on column) |
| [RESEARCH.md](RESEARCH.md) | model inventory, encoder presets, backend rules, platform limits |
| [REAL-Video-Enhancer Colab & Kaggle Execution Plan.md](REAL-Video-Enhancer%20Colab%20%26%20Kaggle%20Execution%20Plan.md) | the full runbook, byte-identical to the owner's Drive original |

The runbook is the authoritative text. `PLAN.md` and `BACKLOG.md` are the
pickup and the work queue; `RESEARCH.md` is the reference tables.

---

## 4. The hard constraints — owner decisions, not suggestions

- **Video compute is cloud-only.** Routing encodes through the local RTX 3050 Ti
  Mobile is excluded by owner requirement, not by capability.
- **Two accounts, kept separate.** One personal, one business. The risk being
  managed is an account ban and the loss of prepaid balance or data, not
  throughput.
- **Colab is the commercial account; Kaggle is the personal one.** Kaggle's
  free tier is **non-commercial** per its Terms of Use (22 June 2025) — so
  commercial business video must not run on free Kaggle notebooks.
- **Do not pair Oracle Cloud CPU or GitHub Actions CPU with a cloud GPU.** Colab
  already bundles its own CPU/RAM; splitting raw video buffers across providers
  causes severe network bottlenecks, and free Colab prohibits SSH, tunnels and
  distributed workers.
- **GitHub Actions free hosted runners are not an encoding target.** No GPU
  (`*_nvenc` unavailable), ~2,000 min/month, 500 MB artifact cap.
- **No datacenter VPN or rotating-IP proxy** for multi-key evasion or personal
  logins.

---

## 5. Do this next

Work [PLAN.md](PLAN.md)'s checkpoints in order; each gate must pass before the
next starts.

**CP-0 — smoke test** (human; needs the owner's Google account). First run
**Cell 2** and capture the live `requirements.txt` and `rve-backend.py --help`
output — the CLI flags can drift on `main`. Then a 5-second clip, single GPU,
end to end: pull input → render → `ffprobe` the output → copy back to Drive.
**Do the smoke test before anything else.** It is cheap and it catches the
preset-string mistake that otherwise costs a full render.

**CP-1 / CP-5 — decide the models and presets** (agent). One interpolate model,
one upscale model, the encoder presets and the scene-detect threshold, each
written into `RESEARCH.md` with its reason.

**CP-2 — exercise the Kaggle port** (human). `GPU T4 x2`, personal
non-commercial use only.

**CP-3 — two-GPU chunk-parallel render** (human + agent). Split the video only
at a keyframe, render one half per GPU, compare the two stream signatures, then
concat losslessly and remux the original audio and subtitles.

**CP-4 — unattended run** (human). `Save Version -> Save & Run All (Commit)`.

**CP-6 — document when to use the local path vs the cloud path** (agent). No
code change.

---

## 6. The one mistake that will cost you the most

**`h264_nvenc` is an FFmpeg encoder name. RVE wants `x264_nvenc`.**

RVE's `--video_encoder_preset` values are: `libx264`, `libx265`, `vp9`, `av1`,
`prores`, `ffv1`, `x264_vulkan`, `x264_nvenc`, `x265_nvenc`. Nothing else.
Passing the FFmpeg name fails with `unrecognized arguments`, and the runbook's
Cell 4 only adds optional flags after checking the live `--help` output.

Audio: `aac`, `libmp3lame`, `opus`, `copy_audio`.
Subtitle: `srt`, `ass`, `webvtt`, `copy_subtitle`.
Scene detect: `pyscenedetect`, `none`. Backend: `pytorch`, `tensorrt`.

---

## 7. Verify before claiming anything

- The 5-second smoke test's `ffprobe` output: codec, width, height, frame rate,
  duration and size. That is the evidence for CP-0.
- For CP-3: both `gpu_0.log` and `gpu_1.log`, the two matching stream
  signatures, and the final `ffprobe` of the merged file.
- **Never mark a `human` checkpoint done on the owner's behalf.** The GPU
  checkpoints need the owner's account and their machine's time.

---

## 8. Not verified — do not claim otherwise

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
  dated** facts.
- **The Kaggle path is personal, non-commercial use only.**

---

## 9. Where the source material came from

The runbook was supplied by the owner as a Google Drive markdown, then audited
against this repository's source. The audit, the 62-repository survey that
placed this work here, and a reusable linter that checks a render plan against
the runbook's exact enums offline live in the sibling repository:

- `freeforall1932-design/dionysus` → `workbench/projects/video-enhancer/`
  — the plan facts as code (`tools/runbook.py`), the linter
  (`tools/lint_runbook.py`), two example plans, 28 tests, and the survey
  `workbench/research/repo-benefit-audit-2026-12-25.md`.

The linter checks the *plan* against the runbook's stated facts. It never
proves a render works.

---

## 10. Update 2026-12-25 — landed in koboldcpp as a runnable template

The prepared drop-in has now been applied in this repository
(`freeforall1932-design/koboldcpp`, branch `arena/7cd7fa4d-koboldcpp`) —
the push the Dionysus session could not make — and extended from
docs-only into a working side template following the `redraw-harness/`
precedent. **Start here instead of §1's "captured, not executed" framing
for the code half; §8 still stands for the GPU half.**

What landed beyond the six documents:

- `video_enhancer` package (stdlib-only): `runbook` (Dionysus
  `tools/runbook.py` verbatim), `lint` (Dionysus `tools/lint_runbook.py`,
  package-adapted), plus new `encode` (RVE + FFmpeg command builders,
  NVENC probe/fallback, split/concat/remux), `cli`
  (`lint|build|encode|probe|smoke|split|concat`), `server` (slot on
  **5011**, next after redraw 5010), `config` (strict), `plans/` (the
  two Dionysus example plans), `pyproject.toml` (`video-enhancer`,
  `video-enhancer-slot`), `config.example.json`.
- Tests: 95 green — the 28 Dionysus linter tests ported, plus encode
  builder, CLI, config, packaging, slot-API and **live FFmpeg encode**
  tests. Live proof (2026-12-25, bundled ffmpeg n9.0.2, no GPU):
  NVENC preflight fails → `x264_nvenc` falls back to `libx264`;
  synthetic 640×360 → verified 1280×720 H.264/AAC encode.
- `.github/workflows/video-enhancer.yml` (apt-installs ffmpeg so
  the live proof runs in CI instead of skipping) and a Colab launcher
  cell in `colab.ipynb` (slot cell updated in §19 — drive-thru does
  process uploads; plan builder remains dry-run).

**Owner-rule tension, resolved deliberately:** `PLAN.md` §3 excludes
local-GPU encoding of real videos. The live proof encodes only the
runbook's own synthetic probe clip (testsrc+sine, CPU encoder after
fallback) — it does not route any real encode to the local RTX 3050 Ti.
Real renders remain Colab (commercial) / Kaggle (personal) only; the
`encode --execute` flag exists for template checks on short clips.

Still not verified (§8 unchanged): any T4 boot, live upstream CLI
flags, Kaggle-image NVENC behaviour, model availability, quotas.
CP-0…CP-4 stay `todo`/`human` — do not mark them done.

---

## 11. Update 2026-12-25 (2) — plan reviewed, standalone-first + image mode

Owner asked for a review of the plan's optimality, a standalone
tool (it is video, after all), and — if feasible — image upscaling
for manga/manhwa. Full review: [PLAN.md](PLAN.md) §9. Verdict in one
line: **facts core optimal, operational plan was not** (cloud-only
human gates = nothing executable; no image mode; no tiling; manual
verification; no resume; unpinned models).

What changed in this folder:

- **Standalone-first.** Four profiles (local FFmpeg template / local
  RVE checkout via `$RVE_*` env + `build --execute` / Colab / Kaggle);
  §3's cloud-only rule superseded for template scope (cloud account
  rules unchanged). Own MIT `LICENSE` (the repo root is AGPL-3.0 —
  lift-out would otherwise inherit it; change the license choice
  freely before any separate publication). No imports outside stdlib
  + this package: `cp -r video-enhancer/` anywhere and it runs.
- **Image mode** (`image_upscale.py`): `mode: image` plans (linter
  rejects interpolation models / video containers for images),
  `image` + `images` CLI (lanczos or caller `{input}/{output}`
  upscaler template, tall-strip `strip_height`/`overlap` slicing,
  skip-if-verified batch + `report.json` + `.cbz`), slot
  `POST /api/image` + mode select in the UI. Proven live: synthetic
  320×2400 strip → sliced 2× → verified 640×4800.
- **`verify` subcommand** (scale/fps/duration contract) and
  `model-unpinned` linter warning (`model_sha256` pins).
- Tests: **125 green** (95 prior + 30 image; live image tests skip
  only when no ffmpeg exists anywhere).

Still not verified: learned-upscaler quality on real manga/manhwa
(no external binary run here), RVE-backend internal tiling (V-11),
video resume manifest (V-8), enforced model pinning (V-9), HDR
pix_fmt preservation (V-10), and everything in §8.

---

## 12. Update 2026-12-25 (3) — drive-thru frontend ↔ backend

Owner's question — *the plan talks about processing video; what about
the frontend talking to the backend, drive-thru style: upload →
process → download?* — turned out to be the plan's missing half
(PLAN §10). The slot was a command-string printer; it is now also an
actual drive-thru, modelled on `manga-translator/`'s Translator slot:

- `drive.py`: spooled multipart uploads (cap default 512 MB),
  single-worker job queue, enum-only upload fields (never commands —
  interpolation requires an operator-configured `--backend-py`, else
  a plain 400), ffmpeg-`time=` progress, cancel/delete, job registry.
- Server: `POST /api/jobs`, `GET /api/jobs?id=`, `GET /api/jobs/file`,
  `DELETE /api/jobs?id=`, `GET /api/drive/info`; UI gains a
  drive-thru section (file pick → presets → Upload & process →
  progress bar → download link).
- Operator flags/config: `--jobs-dir`, `--max-upload-mb`,
  `--upscale-command`, `--backend-py`, `--models-dir` (slot same-name
  keys). **Token recommended before any tunnel exposure** — the
  Colab cell tunnels this slot; uploads execute real encodes on the
  host.
- Tests: 140 green (125 + 15 drive-thru incl. live video/image
  round-trips). Protocol table: [RESEARCH.md](RESEARCH.md) §11.

Still not verified: resumable uploads (V-12), multi-worker (V-13),
GPU interpolation through the slot (needs a configured backend +
CP-0 evidence), and everything in §8/§11.

---

## 13. Update 2026-12-25 (4) — labelled numbers + interpolation for everyone

Owner follow-ups: *label which numbers mean speed/quality (encoders
and upscalers)* and *add frame interpolation — it was supposed to be
there*. Audit: values were test-pinned but UI showed them raw, and
interpolation was gated behind an operator RVE backend. Both fixed
(PLAN §11, RESEARCH §12):

- `runbook.NUMBERING_GUIDE` + `describe_*`/`labeled_values`: every
  encoder preset, model filename, backend and mode decodes its
  numbers (264/265 generation; CRF 18 lower=better; preset words /
  NVENC p1–p7 speed↔quality; upscale Nx = magnification, 36k/430k/8k
  = variant tags, Nomos strength = input-quality match; RIFE numbers
  = versions; interpolate_factor = fps multiplier; scene threshold
  lower = more sensitive). Surfaced in `/api/presets` `*_labeled` +
  `numbering_guide` + `template_quality`, the slot page (labelled
  selects, `driveInterpMode`/`driveInterpFactor`, guide box), and
  CLI `probe`.
- Interpolation is now three explicit modes: `none`, `rve` (named
  model + operator backend, 400 without one — unchanged), and NEW
  `ffmpeg` = FFmpeg `minterpolate` (drive-thru field or CLI
  `encode --interpolate-factor`, factor 2–4 on probed fps, runs
  before scale, always warned as NOT-RIFE; ffmpeg+rve together is a
  400). `encode.parse_frame_rate`/`minterpolate_filter`/
  `minterpolate_target_fps` are the builder pieces; `/api/drive/info`
  reports `ffmpeg_minterpolate_available` and the UI greys out
  unavailable modes.
- Live proof: synthetic 24 fps clip drive-thru ×2 minterpolate →
  48/1 fps download. Tests: 161 green (140 + 21 new).

Still not verified: minterpolate vs RIFE quality/speed on real
footage (V-14), GPU interpolation through the slot, and §8/§11 items.

---

## 14. Update 2026-12-25 (5) — content models, quality tiers, Colab odds, model landscape

Owner bundle: *specific model per content (anime…)*, *format/encoding
choice like AV1 + high quality with auto-calculated sizing (no
bitrate tinkering)*, *ETA + hardware/crash estimate for the Colab
wait*, *find every upscale/interpolation model incl. LLM-based for
sub-30 fps anime*, and *why FSR realtime but not offline video?*
Shipped (PLAN §12, RESEARCH §13): - `content_type` +
`runbook.MODEL_RECOMMENDATIONS` (verified models only; anime /
live-action / manga / manhwa families), lint crossover warnings,
drive-thru per-upload `upscale_model` honoured only where runnable
(RVE backend, or operator `{model}` template — new placeholder in
`image_upscale` + CLI `--upscale-model`), refused plainly otherwise.
- `quality=high|balanced|compact` everywhere (plan/CLI/drive):
  `encode.QUALITY_PROFILES` auto-selects CRF/CQ + preset per encoder
  (AV1/VP9 now get tier CRF instead of bare pass-through; NVENC gets
  explicit CQ). No bitrate field exists. RVE path warns the tier
  doesn't apply there.
- `estimate.py`: pre-flight heuristic per job (Colab-T4-class
  reference, verdict + reasons, runbook scratch minimums, VRAM risk
  by per-frame/band megapixels, sub-30 fps quality note; learned-
  model time honestly unestimated) + measured live
  `elapsed_seconds`/`eta_seconds` in the job payload and page
  (progress bar + ETA + estimate line while waiting).
- RESEARCH §13: full landscape (wired vs reachable vs research-only:
  FILM/IFRNet/FLAVR/DAIN-class, SVFI Tariff/DRBA/UMSS, AnimeSR,
  BasicVSR++/RealBasicVSR, waifu2x, Anime4K, VEnhancer/STAR/SUPIR
  diffusion — rejected for fidelity/VRAM with reasons) + FSR answer
  (engine motion-vectors/depth/jitter/HUD-less inputs don't exist in
  files; latency-vs-fidelity; base-rate assumptions). External
  integration candidates are backlog V-15; first real run feeding
  measured numbers back is V-16.
- Tests: 190 green at that point (161 + 29 new incl. estimator rules,
  quality profiles per encoder, content lint, `{model}` substitution,
  drive refusals, live high-quality round-trip); 210 after §15.

## 15. Bring-your-own model file probe (2026-12-25, owner request)

Owner: default open-source; add a proprietary/custom slot — choosing
it reveals upload/pick-a-file; check whether the given "model" file
is compatible like open models. Shipped check-only:

- `model_probe.py` — stdlib probe (safetensors header JSON, PyTorch
  ZIP entry listing without unpickling, ONNX/ncnn recognition,
  runbook-name recognition). Verdicts: `recognized_runbook_model`,
  `compatible`, `compatible_with_caution` (pickle/pairing),
  `proprietary_locked` (Topaz `.tz`, TensorRT engines),
  `unknown`. Never loads/executes anything.
- Slot: drive page **Model source** select (default `open_source`);
  `custom_file` reveals the upload slot; `POST /api/model-probe`
  spools under the drive cap, probes, and always discards.
  `/api/presets` advertises `model_probe` formats/default.
- CLI: `video-enhancer model-probe FILE [--pair NCNN_PAIR]`.
- Colab: `'model_probe.py'` added to the slot cell's `PKG_FILES`.
- Guardrail copy is in the UI + every report: only files you have
  the right to use; VideoProc/Topaz weights will report
  `proprietary_locked` by design (§15.1/§16.3/§17); running a checked
  file still uses RVE-by-name or the operator command.
- Tests: 210 green at that point (190 + 20 new in
  `tests/test_model_probe.py`: probe units per format, CLI, live
  HTTP endpoint/UI/presets); 213 after §16.

## 16. KoboldCpp-style picking UX (2026-12-25, owner request)

Owner wanted §19 tightened: load-by-picking like original
KoboldCpp, offline BYO, pre-configured settings tied to
multiple-choice + sliders.

- Drive-thru page: **profile buttons** (Anime polish / Live-action
  restore / Manga stills / Manhwa strips / Balanced default) set
  content + scale + quality + interpolation mode/factor in one
  click (content still fires the guarded model auto-suggest).
- **Sliders tied two-way** to the scale and interpolation-factor
  selects (ids unchanged; labels keep the number decoding).
- **Gating:** `/api/presets` carries `learned_models_runnable`
  (slot started with `backend_py`/`upscale_command`); when false
  the drive learned-upscale options are disabled with an explained
  hint instead of refusing at upload. Plan-builder picks stay
  ungated (dry-run command building). Server-side 400 refusals
  unchanged as backstop.
- BYO panel gained the offline-path note (checked file lives on
  host/Drive, backend/operator command runs it; probe uploads
  still discarded, §17).
- Tests: 213 green at that point (210 + 3 in
  `tests/test_drive_thru.py` `TestDrivePickingUX*`: gating flag
  both ways, page markers); 223 after §17.

## 17. Per-model detail cards + direct downloads (2026-12-25, owner request)

Owner: label what each model excels at (their example: "Anime4K is
for anime only") with pros/cons; since picks load online like
KoboldCpp, provide direct downloads.

- `runbook.model_detail(name)` → `{value, kind, label, content,
  pros, cons, download_url}` for all 11 upscale + 8 interpolation
  verified models (`MODEL_RELEASES_URL/<filename>`); existing
  `describe_*` one-liners unchanged.
- `/api/presets` gains `upscale_models_described` /
  `interpolate_models_described`; page detail panels under the
  drive + plan-builder model selects update on change (For/Pros/
  Cons + direct-download link).
- CLI `video-enhancer models [upscale|interpolate|all]` prints the
  cards as JSON.
- Anime4K note: playback shader, not a picker/backend weight here
  (anime-only picks = SPAN/AnimeJaNai + GMFSS/RIFE-4.22, labelled
  as such); shader drive mode would be V-15 territory.
- Tests: 223 green (213 + 10: detail completeness for every enum,
  download URLs, CLI, presets/page panels).

## 18. Separate interp/upscale slots + stage order (RESEARCH §22)

- Models were never merged (one RVE job always carried both); the
  form section now presents **Step 1 interpolation** and **Step 2
  upscaling** separately, each labelled traditional-vs-AI, plus a
  **stage-order** select (`interpolate_first` default /
  `upscale_first`).
- FFmpeg template honours the order in its filter chain; the RVE
  backend keeps its internal order and the job warns when
  `upscale_first` is requested on that path (recorded, not faked).
- Guidance: per-frame AI upscale → interpolate first (cheaper,
  motion from original pixels); temporal/video restorers →
  upscale first. Neither order benchmarked on real footage (V-19).
- Tests: 233 green (223 + 10: stage-order labels, filter order both
  ways, drive validation, live both-steps round-trips both orders).
- Follow-up: Traditional/AI `<optgroup>` tag headers inside the
  option slots themselves (drive interp mode + scale static;
  model selects via JS `fillAI`), values unchanged.
- Preview-pass cleanups: internal "(RESEARCH §N)" refs stripped
  from all user-facing picker/label/error text (test-pinned);
  picker options shortened to the bare value with full text in the
  hover title + a description follower under each select
  (`data-descout`/`wireFollowers`); free scratch disk auto-detected
  from the slot (`free_disk_gb_auto` presets / `free_disk_gb` info,
  plan-builder field prefilled, overridable); token field moved to
  the header with an explanation; Video/Picture template switcher
  (`tpl-video-only`/`tpl-image-only` CSS toggle, one slot/API).
- Tests: 234 green (+1 no-doc-refs-in-labels).
- Template-becomes-mode fix: `driveTemplate` state gates file type
  (picker accept filter, inline warning, upload refusal); plan
  builder Mode select removed (video-fixed; image plans via Picture
  drive-thru / CLI / `/api/image`); drive strip-height field wired
  for manhwa strips. Tests: 235 green.
- §23 VideoProc/Topaz UI study: duplicate slider+select pairs
  removed (one discrete select per number), "Best for:" clauses in
  every option follower, profiles reframed as the starting point,
  profile buttons + manga/manhwa content options template-gated.
  Tests: 235 green (page test asserts sliders absent).
- §24 VideoProc *image* settings study mapped to Picture template:
  Type≈content type, scale discrete (have), denoise dial ≈ model
  variants (partial), **Image Quality % added** (`image_quality`
  builder/drive/CLI/UI; JPEG qscale, WebP -quality, PNG warns),
  format Best-for follower; gaps documented (batch drive, 1× AI
  restore, HQ-engine toggle, preview). Tests: 236 green.

## 19. Consolidated handoff — read this first next session (2026-12-26; updated 2026-12-27 for the split)

Written after a full code↔UI sanity audit. Supersedes scattered
notes above where they conflict.

### Resume in 2 minutes
- Branch `concedo` — PR #6 merged 2026-12-25; the PR #8 split (this package
  as video-only `video-enhancer/`, stills in `manga-picture-upscale/`) merged
  2026-12-27, followed by a clean upstream sync (`a891071`). Work on
  `concedo` or a fresh arena branch off it; the old `arena/7cd7fa4d` branch
  is merged history.
  **210 tests green** (`python3 -m unittest discover -s tests -t .`
  from `video-enhancer/`; live tests run when ffmpeg is present and skip
  cleanly (10 skipped) when it is not — CI apt-installs ffmpeg:
  `pip install --target /tmp/ffmpeg_pkg imageio-ffmpeg` then
  `PYTHONPATH=/tmp/ffmpeg_pkg FFMPEG_BIN=/tmp/ffmpeg_pkg/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2`
  — `/tmp` may be wiped between sessions, reinstall if missing).
- Drift check before editing: `git status` clean + local HEAD ==
  `origin/concedo` (or your arena branch tip). If the tree looks stale,
  back up to `/tmp/rve-backup-*`, fetch, `reset --hard origin/concedo`.
- Preview the page: start the slot bound to 0.0.0.0 (default is
  127.0.0.1): `PYTHONPATH=. python3 -m video_enhancer.server
  --host 0.0.0.0 --port 5011` from `video-enhancer/`.

### Architecture map (file → role)
- `runbook.py` — verified enums + all user-facing labels
  (`describe_*`, `model_detail`, `NUMBERING_GUIDE`, recommendations).
  Single source of truth for picker values.
- `encode.py` — RVE argv builder + FFmpeg template builder
  (minterpolate/scale ordering via `stage_order`, quality tiers =
  constant-quality CRF/CQ only, never bitrate targets).
- `drive.py` — upload→process→download jobs; validation refuses
  cross-backend mixing (ffmpeg-interp + learned upscale_model).
- `estimate.py` — T4-class crash/ETA heuristic (learned runtime
  deliberately not estimated; live ETA instead).
- `model_probe.py` — header-only BYO-model compatibility probe
  (never unpickles/executes/stores uploads).
- `server.py` — slot 5011: plan builder (video-only) + drive-thru page,
  `/api/presets|lint|build|encode|model-probe`, drive APIs.
- `cli.py` — `video-enhancer` lint/build/encode/probe/model-probe/
  models/smoke/split/concat. `lint.py`/`config.py` strict plan checking.
  (Still-image CLI `image`/`images`/`verify` lives in
  `manga-picture-upscale` since the split.)
- Colab: root `colab.ipynb` video slot cell (port 5011); its PKG_FILES
  lists exactly the 11 package modules — keep in sync when adding files.

### UI ↔ logic contract (audit-verified 2026-12-26)
- **Templates**: `driveTemplate` state (`setTemplate`) IS the mode.
  Video-only rows carry `.tpl-video-only` (plan card, result card,
  stage order, Step 1 interpolation, quality, encoder-preset hint,
  anime/live-action profile buttons). There is no Picture template on
  this slot since the split — the `.tpl-image-only` rows (format,
  image quality, strip height, manga/manhwa profiles) were removed;
  stills belong to `manga-picture-upscale`. File picker `accept` +
  wrong-kind gate
  (`checkDriveFileType`, upload refusal) enforce the split;
  server-side kind still inferred from extension as backstop.
  `gateContentOptions()` disables manga/manhwa content in Video
  (drive + plan builder); server also warns on manga/manhwa video
  jobs (drive.py) — defence in depth, keep both.
- **Plan builder is video-only** (Mode select removed; plan()
  hardcodes mode:"video"). Picture plans: use the
  `manga-picture-upscale` package (slot 5012, CLI
  `image`/`images`/`verify`, `POST /api/image` there).
- **One control per number**: selects only; the tied sliders and
  `tieRange` were DELETED in §23 — do not re-add. `fill()`/`fillAI()`
  show short option text (= value) with full label as hover title.
- **Description followers**: `select[data-descout]` + option
  `data-desc` → follower div updated on change (profiles dispatch
  change via setSel/setVal, so followers stay in sync). Model
  detail cards under model selects follow the choice too
  (content/pros/cons/download_url, `runbook.model_detail`).
- **Drive submit fields** (all validated in drive.py): file, scale,
  video/audio/subtitle_encoder, format, content_type, quality,
  upscale_model, interpolate_mode/factor/model, stage_order.
  (format/strip_height/image_quality field handling for stills lives in
  `manga-picture-upscale` since the split.)
  Unknown/extra fields are ignored server-side.
- **Contracts runtime-checked**: every `j.*` key the presets JS
  reads exists in `/api/presets`; drive/info keys match its JS;
  single `id="token"` (header, optional `--token` gate → 401);
  free disk auto-measured (`free_disk_gb_auto` presets,
  `free_disk_gb` info) and prefilled once in the plan builder.
- **Harmless residue (leave)**: presets `modes` key now unused by
  UI (API compat); `interpolate_fps` drive field is API-only
  (UI sends factor); `/api/image` was removed from this slot in the
  split (it lives in `manga-picture-upscale`).

### Sanity audit results (this pass)
- PASS: presets/info key contracts, follower targets (8/8),
  no stale mode/slider/tieRange references, image_quality
  kind-guard, UI quality-tier claims vs `QUALITY_PROFILES` values,
  Colab PKG_FILES (12/12) + entry points, token single-id.
- FIXED: `colab.ipynb` cells 8/9 claimed the slot "never renders"
  (stale since drive-thru) → rewritten to describe both templates
  accurately. One stale HANDOFF parenthetical corrected.
- No code-logic bugs found; the wiring matched the UI claims.

### Research index (detail in RESEARCH.md; sources were live pages)
- §1/§2 runbook model tables (TNTwise REAL-Video-Enhancer-Colab +
  `MODEL_RELEASES_URL` releases) — verified filenames only.
- §3 encoder presets; §4 backends: PyTorch (portable, ~10GB
  scratch) vs TensorRT (per-GPU/resolution compile, ~16GB, faster
  for batches) — template passes `--backend` through only.
- §13 content model picks + quality tiers + estimator + why FSR
  can't do offline video (gpuopen FSR3 manual: needs engine
  MVs/depth/jitter).
- §14 DLSS≠ ours parity; Lossless Scaling closed/realtime-only,
  no integration (V-17 closed).
- §15/§15.1/§16 VideoProc (Gen Detail V3 etc.) + Topaz
  (Proteus/Iris/Gaia…, Apollo/Chronos/Aion FI) are proprietary,
  GUI-bound; a visible "Anime" preset ≠ open weights. Open route:
  Real-ESRGAN (BSD-3), Real-CUGAN/waifu2x/Anime4K (MIT), SPAN
  (CC BY 4.0), AnimeSR (Apache-2.0), RIFE (MIT), GMFSS.
  Sources: videoproc.com, docs.topazlabs.com, AppleInsider.
- §17 BYO probe matrix + extracted-weights verdicts: HF
  `Builderstar/videoproc-ai-model-zoo` = the apps' own stack
  unpacked (ONNX licence-blocked; ~1,508 TensorRT engines
  GPU-locked SM 8.6/8.9/12.0 + TRT-version stamps → no on T4,
  Turing SM 7.5 per NVIDIA datasheet; TensorRT docs on engine
  compat). Never download/run/wire those.
- §18 alternatives: Video2X (k4yt3x/video2x, AGPL-3.0, official
  Colab notebook — closest whole-app analogue), SVFI/OpenFlowFrames
  (Windows GUIs over RIFE), SeedVR2/FlashVSR (Apache-2.0, measured
  slow/heavy on 5090s — ai-upscaler benchmarks), hosted APIs;
  bare-metal/decrypt-into-Colab = no (licence + platform + locks).
- §19/§20 picking UX (KoboldCpp-style), §21 model detail cards,
  §22 stage order (interp-first: Apatero + Medium Bonthous guides;
  upscale-first: skillsdirectory SeedVR2→RIFE pipeline — order is
  model-class-dependent, NOT universal law), §23 VideoProc/Topaz
  video UI (videoproc.com guides; topazlabs.com/learn FI guide +
  docs.topazlabs.com presets), §24 VideoProc image settings
  (Type Anime/Reality, Anime-only denoise None/Low/High, 1×
  Enhance, Image Quality slider, batch, preview — mysolutions.tech
  + toolify.ai + digital-photography-school reviews).

### Standing rules (do not regress)
- NO internal doc refs ("RESEARCH §N") in any user-facing string —
  test-pinned (`test_no_internal_doc_refs_in_user_facing_labels`).
- Pinned label substrings in tests (3×, faster, smoother, anime,
  NOT RIFE) — renaming labels breaks tests; update tests with care.
- Sequential single edits per file (parallel edit_file calls on one
  file clobber). PR comments via `gh pr comment --body-file`
  (backticks get mangled in --body).
- Never fake: compatibility verdicts, stage-order control over the
  RVE backend (warn instead), quality claims, download URLs
  (runbook-verified filenames only).
- Numbers discipline: CRF lower=better; NVENC p1..p7 speed ladder;
  model-name leading numbers = scale, trailing = variant/version;
  quality tiers never become bitrate targets.

### Open items
BACKLOG: V-15 external backends (incl. Anime4K shader drive mode),
V-16 estimator accuracy + CP-0 Colab verification, V-18 diffusion
eval (SeedVR2/FlashVSR on T4), V-19 owner-clip bake-off
(VideoProc vs Topaz vs open, both orders §22). CP-0..CP-4 remain
human/todo (no T4/Colab run yet). §24 gaps: drive batch upload,
denoise dial, 1× AI restore model, HQ-engine equivalent, preview.
