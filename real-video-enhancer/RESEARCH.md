# RESEARCH — REAL-Video-Enhancer model & preset inventory

The reusable facts from the execution plan, extracted so they can be looked up without
re-reading the runbook. Everything here is **documented, not measured**: no model was
downloaded and no encode was produced.

**Date:** 2026-12-25 · **Upstream:** `TNTwise/REAL-Video-Enhancer-Colab`
(`RVEColab.ipynb`, commit `a8feeea`, 290 lines / 11.5 KB, updated 26 Feb 2026) ·
**Models:** `TNTwise/real-video-enhancer-models` releases.

**Handoff:** [HANDOFF.md](HANDOFF.md) · **Plan:** [PLAN.md](PLAN.md) ·
**Worklist:** [BACKLOG.md](BACKLOG.md)

---

## 1. Interpolation models

All under `https://github.com/TNTwise/real-video-enhancer-models/releases/download/models/`.

| Model file | Use case | Notes |
|---|---|---|
| `rife4.25.pkl` | general | balanced baseline, the default |
| `rife4.6.pkl` | speed | faster |
| `rife4.7.pkl` | smoothness | smoother transitions |
| `rife4.18.pkl` | live-action | realistic motion |
| `GIMMVFI_RAFT.pth` | live-action | realistic motion, alternative to `rife4.18` |
| `rife4.22.pkl` | animation | anime/cartoon motion |
| `GMFSS.pkl` | animation | anime/cartoon motion |
| `GMFSS_PRO.pkl` | animation | anime/cartoon motion |

The animation set (`rife4.22`, `GMFSS`, `GMFSS_PRO`) is the one that matters for this
repo's 2D manga/anime art work; the live-action set is for IRL footage.

## 2. Upscaling models

| Model file | Use case | Notes |
|---|---|---|
| `2x_ModernSpanimationV2.pth` | animation 2× | fast 2× baseline |
| `2x_ModernSpanimationV3.pth` | animation 2× | PyTorch-only, experimental |
| `2x_AnimeJaNai_V2_Compact_36k.pth` | animation 2× | compact anime 2× |
| `2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth` | animation 2× | sharp HD anime 2× |
| `up2x-latest-conservative.pth` | animation 2× | slow, conservative |
| `up3x-latest-conservative.pth` | animation 3× | slow, conservative |
| `up4x-latest-conservative.pth` | animation 4× | slow, conservative |
| `4xNomos8k_span_otf_{weak,medium,strong}.pth` | live-action 4× | weak = HQ input, medium = mid, strong = LQ |
| `2x_BHI_SpanPlusDynamic_Light.pth` | live-action 2× | PyTorch-only, experimental, HQ input |

**Overlap with this repo:** SD.cpp's `otherarch/sdcpp/src/model/upscaler/esrgan.hpp` is
the same Real-ESRGAN family, and `flash_vsr.hpp` is a video-oriented upscaler. The
anime-specific weights here (`AnimeJaNai`, `ModernSpanimation`, SPAN/Nomos) are *not*
in SD.cpp and are trained for 2D anime material — that is the part that is genuinely
additive rather than duplicative.

## 3. Encoder presets

Do not confuse raw FFmpeg encoder names (`h264_nvenc`) with REAL-Video-Enhancer's
`--video_encoder_preset` strings.

| Variable | CLI flag | Valid values | Default | Recommendation on T4 |
|---|---|---|---|---|
| `VIDEO_ENCODER` | `--video_encoder_preset` | `libx264`, `libx265`, `vp9`, `av1`, `prores`, `ffv1`, `x264_vulkan`, `x264_nvenc`, `x265_nvenc` | `libx264` | `x265_nvenc` / `x264_nvenc` if the NVENC probe passes, else `libx265` / `libx264` |
| `AUDIO_ENCODER` | `--audio_encoder_preset` | `aac`, `libmp3lame`, `opus`, `copy_audio` | `copy_audio` | `copy_audio` |
| `SUBTITLE_ENCODER` | `--subtitle_encoder_preset` | `srt`, `ass`, `webvtt`, `copy_subtitle` | `copy_subtitle` | `copy_subtitle` |
| `SCENE_DETECT_METHOD` | `--scene_detect_method` | `pyscenedetect`, `none` | `pyscenedetect` | `pyscenedetect` |
| `SCENE_DETECT_SENSATIVITY` | `--scene_detect_threshold` | float, lower = more sensitive | `3.5` | `3.5`; `2.5–3.0` for subtle anime cuts |
| `INTERPOLATE_FACTOR` | `--interpolate_factor` | integer, e.g. `2` | `2` | `2` |
| `BACKEND` | `-b` | `pytorch`, `tensorrt` | `pytorch` | `pytorch` first |

**T4 hardware encoder support:** the T4 supports **H.264** (`x264_nvenc` /
`h264_nvenc`) and **H.265/HEVC** (`x265_nvenc` / `hevc_nvenc`). It does **not**
support hardware **AV1** encoding — `av1` in the preset list is a software path only.

**Scene-detection field name:** `SCENE_DETECT_SENSATIVITY` is the notebook's spelling
(exact typo), while the CLI flag is the correctly-spelled `--scene_detect_threshold`.
Do not "fix" the variable name in the plan.

## 4. Backend choice

| Backend | Disk | When |
|---|---|---|
| `pytorch` | minimal extra | **default.** Runs immediately via system Python: `python3 real-video-enhancer/backend/rve-backend.py` |
| `tensorrt` | **~16 GB** free | Downloads standalone Python 3.12.9, installs CUDA 12.6 PyTorch wheels, and compiles an engine **once per unique video resolution**. Worth it only when batch-processing many clips of the *same* resolution in one session |

On a Kaggle T4 the `/kaggle/working` volume is 20 GB and the TensorRT path wants
~16 GB of it, so `pytorch` is the realistic choice there.

## 5. Platform limits

| Factor | Google Colab | Kaggle Notebooks (`GPU T4 ×2`) |
|---|---|---|
| GPU | 1× Tesla T4 (~15 GB usable) | 2× Tesla T4 (16 GB each) |
| CPU / RAM | ~2 vCPU, ~12.7 GiB | 4 cores, ~29 GB |
| Weekly quota | unpublished dynamic quota | ~30 GPU h/week (resets Sat 00:00 UTC) |
| Max single run | up to 12 h, stops if the tab disconnects | 12 h via **Save & Run All (Commit)**, browser may be closed |
| Interactive idle cutoff | ~30–90 min observed | docs conflict 20 vs 60 min — **plan for 20** |
| Persistent disk | none on the VM (native Drive mount) | 20 GB in `/kaggle/working`; ephemeral `/tmp` |
| Policy | standard Google account | phone verification; free queue can exceed 2,000 at peak; **free notebooks are personal, non-commercial only** (ToS, 22 Jun 2025) |

Do all work under `/tmp/rve_work` on Kaggle — writing the repo, models or
intermediates into the 20 GB `/kaggle/working` is the documented disk-full failure.

## 6. Account separation

| Platform | Account | Use for |
|---|---|---|
| Google Colab | **commercial / business** (Google Workspace, paid) | commercial clips already in Drive, short jobs |
| Kaggle | **personal** | personal, non-commercial work; overnight/unattended renders |

Kaggle's free tier being non-commercial is a **Terms of Use** constraint, not a
preference. A business workload on the personal Kaggle account breaks it.

## 7. Failure modes worth knowing before the first run

| Symptom | Root cause | Fix |
|---|---|---|
| Crash writing to `backend/...` log | missing `backend` directory in the working dir | `os.makedirs("backend", exist_ok=True)` in `WORKDIR` before invoking `rve-backend.py` |
| `unrecognized arguments: ...` | upstream renamed/removed a CLI flag | read the printed `rve-backend.py --help` and update the flag list |
| `Cannot load libnvidia-encode.so.1` | bundled FFmpeg needs a newer NVIDIA driver (570+/610+) than the container | let Cell 4 auto-fall back to `libx264`/`libx265`, or reinstall FFmpeg via apt |
| `Stream mismatch before concat` | the two GPU halves disagreed on fps/pix_fmt/resolution | compare `gpu_0.log` and `gpu_1.log`; identical models/factor and container settings |
| Job dies at ~20 min | interactive idle timeout | use **Save & Run All (Commit)** for full renders |
| Disk full | repo/models/intermediates in `/kaggle/working` | keep everything in `/tmp/rve_work`, free intermediates before the remux |
| TensorRT stalls | needs ~16 GB free disk + slow per-resolution compile + 8 GB+ VRAM | stay on `BACKEND = "pytorch"` on a T4 |
| Audio/subtitle lost | copied codec incompatible with the MP4 container | keep `.mkv` output |
| Kaggle GPU session rejected | phone unverified, or peak queue saturation | verify the phone in Settings, retry off-peak, or fall back to Colab |

## 8. Sources

- `TNTwise/REAL-Video-Enhancer-Colab` — `RVEColab.ipynb` @ `a8feeea`
- `TNTwise/real-video-enhancer-models` — model releases
- Kaggle Terms of Use, 22 June 2025 — <https://www.kaggle.com/terms>
- Google Colab T4 end-of-support notice — <https://docs.cloud.google.com/compute/docs/eol/t4-eos>

## 9. Preset → FFmpeg encoder mapping + live probe (template landing, 2026-12-25)

`real_video_enhancer.encode` translates RVE presets into the FFmpeg
encoder names a plain `ffmpeg` binary accepts. This table is the code's
`PRESET_TO_FFMPEG_ENCODER` (asserted complete against §3's enums in
`tests/test_encode.py`):

| RVE preset (`--video_encoder_preset`) | FFmpeg `-c:v` | Note |
|---|---|---|
| `libx264` | `libx264` | template default; `-crf 18 -preset medium` |
| `libx265` | `libx265` | `-crf 18 -preset medium` |
| `vp9` | `libvpx-vp9` | bare pass-through |
| `av1` | `libsvtav1` | **software-only on T4** (no HW AV1) |
| `prores` | `prores_ks` | bare |
| `ffv1` | `ffv1` | bare (lossless intermediate) |
| `x264_vulkan` | `h264_vulkan` | bare |
| `x264_nvenc` | `h264_nvenc` | `-preset p4`; kept only when the 3 s NVENC probe passes |
| `x265_nvenc` | `hevc_nvenc` | `-preset p4`; same probe gate |

Audio: `aac→aac`, `libmp3lame→libmp3lame`, `opus→libopus`,
`copy_audio→copy` (re-encodes get `-b:a 192k`). Subtitles:
`srt/ass/webvtt` pass through, `copy_subtitle→copy`. Scale (the plain
template's upscaling half) is `scale=iw*N:ih*N:flags=lanczos` with `N`
from the plan's upscale model name — a lanczos resize, **not** a learned
upscaler; RIFE-style interpolation has no FFmpeg equivalent and the
builder warns instead of substituting anything for a named RIFE model.
(Explicit opt-in FFmpeg `minterpolate` — a different, CPU
motion-compensated algorithm — was added later; see §12.)

**Measured, 2026-12-25** (sandbox, imageio-ffmpeg bundled
`ffmpeg n9.0.2`, no NVIDIA GPU/driver): all twelve mapped encoders are
*listed* by the binary, yet the runbook's synthetic NVENC preflight
(`testsrc 640×360@24` → `h264_nvenc` → null) fails — listing ≠ working,
which is why the probe, not the listing, gates NVENC presets. The
requested `x264_nvenc` smoke therefore fell back to `libx264` and
produced a verified 640×360 → 1280×720 (H.264 `yuv420p`, 24/1, AAC)
encode. The NVENC-kept branch is code-tested but **not yet measured on
NVENC-capable hardware** (that's CP-0/CP-5 evidence, still owed).

## 10. Image mode: manga pages & manhwa strips (template landing, 2026-12-25)

Still-image upscaling is the same model inventory applied once per
image instead of once per frame — with content-specific choices the
video tables don't make:

| Material | Shape | First-choice models (plan `upscale_model`) | Output | Notes |
|---|---|---|---|---|
| Manga page (B&W) | single page, ~1600–2400 px tall | `2x_AnimeJaNai_V2_Compact_36k.pth`, `2x_ModernSpanimationV2.pth` | PNG pages → `.cbz` | Line-art fidelity is the whole job; compact 2× models preserve screentone/lines better than photo models. Whole page usually fits one band (`strip_height` unset) |
| Manhwa episode (colour webtoon) | very tall strip, often 10k+ px | `2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth` (flat colour + lineart); `4xNomos8k_span_otf_weak.pth` only for near-photo art | PNG/WebP → `.cbz` | **Strip slicing is mandatory** (`strip_height` banding + overlap for learned upscalers): whole-strip upscaling is the OOM path (PLAN §9/F3). Colour fidelity: prefer anime-tuned weights over live-action SPAN/Nomos, whose photo priors can shift flat colours |
| Live-action stills / photo scans | any | `2x_BHI_SpanPlusDynamic_Light.pth` (HQ input), Nomos weak→strong by input quality (§2) | PNG | The §2 table's live-action column, unchanged |

Mechanics landed in `image_upscale.py` (all measured in
`tests/test_image_upscale.py`, this sandbox, bundled ffmpeg n9.0.2):

- **Lanczos template path** — `scale=iw*N:ih*N:flags=lanczos`, zero
  setup, exact. Labelled honestly: a resize, not a restoration.
- **Caller upscaler command** — plan/CLI `upscale_command` with
  `{input}`/`{output}` placeholders (realesrgan-ncnn-vulkan, waifu2x,
  a python Real-ESRGAN invocation — owner's binary, owner's models).
  The plan's `upscale_model` name then documents intent; the command
  is what runs. No model is vendored by this folder.
- **Strip slicing** — `crop` bands of `strip_height` rows, optional
  `overlap` shared rows trimmed (×scale) at `vstack` stitch. Proven
  round-trip: synthetic 320×2400 strip → 2× in 800-row bands →
  verified 640×4800 output (`verify --scale 2` PASS).
- **Batch** — `images` walks a folder, skips existing outputs
  (skip-if-verified, `--force` overrides), continues past per-file
  errors, writes `report.json`, packs `.cbz` via stdlib zipfile.

**Boundary with `redraw-harness/` (do not cross):** redraw's contract
is byte-identical pixels outside the approved mask; whole-image
upscaling cannot honour that (its own RESEARCH already flags an
upscale mode "avoid it for preservation"). Image upscaling here is a
separate, whole-file step — before/after redraw, never inside it.

**Not measured:** any learned-upscaler binary's actual output quality
on manga/manhwa (no external command was run here — the template
path proven is lanczos + slice/stitch mechanics), optimal
`strip_height` vs VRAM per GPU (2048-row bands in the example plan
are a starting point, not a measurement), and colour-shift deltas
between anime vs live-action weights on flat-colour art.

## 11. Drive-thru protocol (frontend ↔ backend, 2026-12-25)

The slot page's drive-thru section is the whole UX: pick a file,
pick presets (the same selects the plan builder uses), press
*Upload & process*, watch progress, download. Underneath
(`drive.py`, protocol recorded here so other frontends — e.g. an
nh-dw-side button — can speak it):

| Call | Body / params | Returns |
|---|---|---|
| `POST /api/jobs` | multipart: `file` part (video mp4/mkv/mov/webm/avi/m4v or image png/jpg/webp/bmp) + optional enum fields `video_encoder`, `audio_encoder`, `subtitle_encoder`, `output_container` (mkv/mp4), `scale` (1–4), `interpolate_mode` (`none`\|`ffmpeg`\|`rve`) + `interpolate_factor` (ffmpeg: 2–4; optional absolute `interpolate_fps`), `interpolate_model` (rve mode / legacy shorthand), image: `format`, `strip_height` | `201 {id, state, kind, filename}`; 400 validation (incl. RVE interpolation without a configured backend, or ffmpeg+rve together), 401 token, 413 over cap |
| `GET /api/jobs?id=` | — | `{state: queued\|running\|done\|error, progress 0..1, warnings, fields, output_name, output_size, probe, error, log_tail}` (`fields.target_fps` for minterpolate jobs) |
| `GET /api/jobs/file?id=&name=` | name must equal the recorded `output_name` | the processed file (`application/octet-stream`, attachment) |
| `DELETE /api/jobs?id=` | — | cancels the running command if any, deletes the job dir |
| `GET /api/drive/info` | — | host capabilities: ffmpeg path/availability, cached NVENC probe, `ffmpeg_minterpolate_available`, labelled `interpolate_modes`, template quality dials, RVE backend path or null, operator-upscaler configured?, upload cap, concurrency=1 |

Facts worth knowing before building a frontend on this:

- **Kind is detected from the filename extension**, and the two kinds
  validate different fields (image jobs reject attention to
  video-only fields by simply not using them; video jobs reject
  unknown presets by name with the valid list).
- **Progress is real but coarse**: ffmpeg `time=` stderr markers
  against the probed input duration for video; per-command fractions
  for multi-command image jobs. Treat it as a heartbeat, not a metronome.
- **The host decides capability.** `/api/drive/info` is the contract a
  frontend should render from (grey out the `rve` interpolation mode
  when `rve_configured` is false, and `ffmpeg` when minterpolate is
  unavailable, instead of letting users discover the 400). The slot
  page does exactly this.
- **Jobs are ephemeral by default** (temp jobs dir; `--jobs-dir` to
  persist). A done job's output lives until DELETE or restart — fine
  for a personal slot, not a public service (no auth beyond the shared
  token, no per-user isolation; see V-12/V-13).
- **Uploads spool to disk** under `--max-upload-mb` (default 512);
  the parser rejects chunked bodies (fetch/FormData always send
  `Content-Length`, so browsers are unaffected).

## 12. Reading the numbers + FFmpeg interpolation (2026-12-25, owner follow-up)

The owner asked whether the numbering was properly labelled — which
numbers mean speed, which quality, for encoders and upscalers — and
whether frame interpolation (supposed to be there) could be added.
Honest audit: the machine values were exact but the UI showed them
raw, the speed/quality meaning lived scattered across §1–§4/§9, and
drive-thru interpolation required an operator RVE backend, so a plain
ffmpeg host could not interpolate at all. Both are fixed;
`runbook.NUMBERING_GUIDE` + the `describe_*` label helpers are now the
single source, surfaced via `/api/presets` `*_labeled` lists (exact
`value` + decoding `label`), the slot page dropdowns + numbering
guide box, and the CLI `probe` report.

**The numbers, decoded:**

| Number(s) | Means | NOT |
|---|---|---|
| `264`/`265` in `libx264`/`x265_nvenc`… | codec generation (H.264 vs H.265/HEVC) | a speed/quality score |
| template `-crf 18` (sw x264/x265 only) | quality dial 0..51: **lower = higher quality**, bigger, slower; 18 ≈ visually lossless | part of the RVE preset string (it carries no CRF) |
| template `-preset medium` (words) | `ultrafast→…→veryslow`: rightward = slower, better compression at same quality | a numeric score |
| template NVENC `-preset p4` | `p1` fastest/lowest quality … `p7` slowest/highest; p4 = middle | — |
| preset family (`*_nvenc`, `av1`, `prores`…) | speed class: GPU-NVENC fast; CPU x264 < x265 < vp9 ≪ av1; ProRes/FFV1 huge-file quality/lossless | — |
| leading `2x`/`3x`/`4x` in upscale names | **magnification** (2× = 2× width & height = 4× pixels) | a quality ranking |
| `V2/V3`, `36k`/`430k`, `8k`, `Sharp1`/`Light` | upstream variant/generation tags in the filename | dials we set (36k/430k are not the scale) |
| Nomos `weak/medium/strong` | restoration strength ∝ input roughness (weak=HQ input, strong=LQ) | a pure speed dial |
| `rife4.25/4.6/4.7/4.18/4.22` | RIFE **version** numbers (§1: 4.6 = speed pick, 4.7 = smoothness…) | the frame-rate factor; bigger ≠ universally better |
| `interpolate_factor` | fps multiplier (2: 24→48 fps, 3: →72, 4: →96) | — |
| scene threshold `3.5` | sensitivity: lower = detects more cuts (2.5–3.0 subtle anime) | quality |

**Frame interpolation paths (three, honestly distinct):**

1. **RVE models** (plan `interpolate_model` + factor, drive-thru
   `interpolate_mode=rve`) — RIFE/GMFSS/GIMMVFI via the operator's
   `rve-backend.py`. GPU-class host; refused (400) without a
   configured backend. Unchanged.
2. **FFmpeg minterpolate** (new: drive-thru `interpolate_mode=ffmpeg`,
   CLI `encode --interpolate-factor N`) — FFmpeg's motion-compensated
   (`mci`/`aobmc`/`bilat`) CPU interpolator to `input_fps × factor`
   (factor 2–4) or an absolute `--output-fps`/`interpolate_fps`. Runs
   before any scale filter. **Not RIFE**: slower than a plain encode,
   artifact-prone on cuts/fast motion — every job/command built with
   it carries that warning. Asking for minterpolate *and* a named RIFE
   model together is a 400 (different algorithms; pick one), and the
   plan template still warns that a named RIFE model is not applied by
   the FFmpeg path even when minterpolate runs.
3. **None** — keep the input frame rate (the old default).

**Measured, 2026-12-25:** live drive-thru round-trip on the synthetic
24 fps clip (`tests/test_drive_thru.py`): upload → minterpolate ×2 →
download probed 640×360 at **48/1 fps**, `fields.target_fps=48.0`.
Not measured: minterpolate quality/speed vs RIFE on real footage
(backlog V-14), and the filter's tuning knobs (`mb_size`, `me`) remain
template defaults.
