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
| `POST /api/jobs` | multipart: `file` part (video mp4/mkv/mov/webm/avi/m4v or image png/jpg/webp/bmp) + optional enum fields `video_encoder`, `audio_encoder`, `subtitle_encoder`, `output_container` (mkv/mp4), `scale` (1–4), `quality` (`high`\|`balanced`\|`compact` — auto CRF/CQ, never a bitrate), `content_type` (`auto`\|`anime`\|`live-action`\|`manga`\|`manhwa`), `upscale_model` (learned model — honoured only via the slot's RVE backend or an operator `{model}` upscaler; refused plainly otherwise), `interpolate_mode` (`none`\|`ffmpeg`\|`rve`) + `interpolate_factor` (ffmpeg: 2–4; optional absolute `interpolate_fps`), `interpolate_model` (rve mode / legacy shorthand), image: `format`, `strip_height` | `201 {id, state, kind, filename}`; 400 validation (incl. RVE interpolation/upscale without a configured backend, ffmpeg+learned-upscale together), 401 token, 413 over cap |
| `GET /api/jobs?id=` | — | `{state: queued\|running\|done\|error, progress 0..1, elapsed_seconds, eta_seconds (live-measured), estimate (pre-flight heuristic), warnings, fields, output_name, output_size, probe, error, log_tail}` (`fields.target_fps` for minterpolate jobs) |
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

## 13. Model landscape beyond the runbook + the FSR question (2026-12-25)

Owner follow-ups: *specific model for specific content (anime &c.)*,
*find every model for upscaling/interpolation — something that
actually compensates sub-30 fps anime, LLM-based or other*, and *why
does AMD FSR work for realtime upscale/frame interpolation but not
video processing?* The first is now wired (content_type +
recommendations + per-upload model choice where the slot can run it;
quality tiers auto-size the encode with no bitrate knob). This
section records the wider landscape honestly: what is **wired**
(runbook-verified filenames the RVE backend/upscaler template can
run), what is **reachable** (an operator command could run it today),
and what is **research only** (would need a new backend — backlog
V-15, not silently implied to work).

### 13.1 Frame interpolation

| Family | Examples | Status here | Sub-30 fps anime note |
|---|---|---|---|
| RIFE 4.x | runbook `rife4.18/4.22/4.25/4.6/4.7` | **wired** (RVE backend) | Fast generalist; 4.22 is the animation pick. ComfyUI-ecosystem packs circulate newer ckpt names (4.26/4.9-class) — different naming/distribution, **not** in TNTwise's verified list, so not added to the enums |
| GMFSS | runbook `GMFSS`, `GMFSS_PRO`; external GMFSS-Fortuna builds | **wired** (runbook two) | The anime-specialist line: built to avoid RIFE's line-wobble and flat-colour boil on cel art, at much higher compute cost ([GMFSS-Interp](https://github.com/Houssemamor/GMFSS-Interp)). Fortuna variants live in other apps' ecosystems, not TNTwise filenames |
| GIMMVFI (RAFT-based) | runbook `GIMMVFI_RAFT.pth` | **wired** | Live-action pick, realistic motion |
| FILM (Google) | FILM VFI in ComfyUI packs | external | Strong on *large* motion gaps — relevant exactly at sub-30 fps — but slow; needs its own backend ([ComfyUI VFI guide](https://freakyjolly.com/comfyui-frame-interpolation/)) |
| Lightweight/research VFI | IFRNet, AMT, FLAVR, STMFNet (multi-frame, ≥4 inputs), DAIN, CAIN, AdaCoF, XVFI, EMA-VFI, UPR-Net | external | Academic models, various licenses/weights; FLAVR/STMFNet-class need >2-frame context, a different pipeline shape than RIFE's pairs |
| App ecosystems | SVFI (Tariff, DRBA, UMSS, GMFSS pg-class models) | external, app-bound | SVFI's own docs rate GMFSS pg104-class models the anime picks and note VRAM hunger at 4K+ ([SVFI model docs](https://doc.svfi.group/en/pages/vfi-models/)); their filenames are that app's, not TNTwise's |
| Commercial | Topaz Video AI (Chronos/Adione-class), SVP | external, paid | Not integrable here; license/cost |
| FFmpeg minterpolate | §12 | **wired** (template) | CPU fallback; weakest quality, no model needed |
| Diffusion space-time | VEnhancer (§13.2) | external | Synthesizes motion rather than interpolating measured motion — hallucination risk on line art |

**Sub-30 fps anime, honestly:** no model recovers motion that was
never drawn. Anime is commonly produced on twos/threes (12 or 8 unique
drawings per 24 fps container), so (a) duplicate-frame awareness and
scene-cut handling matter as much as the network — interpolating a
held frame produces nothing, interpolating across a cut ghosts;
(b) the per-step motion gap is 2–3× a 60 fps source, so step ×2
(GMFSS_PRO or rife4.22, scene detection on) beats one ×4 leap;
(c) cadence-aware tools (SVFI's anime models, GMFSS-Fortuna builds)
explicitly keep linear background motion linear while leaving
character timing alone — again external-only today.

### 13.2 Upscaling / video super-resolution

| Family | Examples | Status here | Note |
|---|---|---|---|
| Runbook SPAN/ESRGAN set | AnimeJaNai, ModernSpanimation, Nomos, BHI, conservative (RESEARCH §2) | **wired** (RVE backend per-frame; operator command for stills) | Per-frame still models: no temporal awareness → some flicker on video is inherent |
| Real-ESRGAN family | x4plus, x4plus-anime-6B, x2plus, general-x4v3 (compact) | reachable via operator `--upscale-command` | General restoration default; per-frame use flickers vs video-native models ([Real-ESRGAN vs BasicVSR++](https://www.forasoft.com/learn/ai-for-video-engineering/articles-ai/real-esrgan-basicvsr-ott-archive-upscaling)) |
| Temporal video SR | BasicVSR++ (clean-input specialist), RealBasicVSR (degraded input), EDVR, RealViformer | external (V-15) | Propagate features across frames → stable detail; the right *shape* for video archives, but a new backend to integrate |
| Anime video SR | **AnimeSR** (1.5M params, recurrent, trained on H.264-compressed anime clips; cleaner lines, far smaller/faster than Real-ESRGAN-class) ([AnimeSR review](https://liner.com/review/animesr-learning-realworld-superresolution-models-for-animation-videos)) | external (V-15) | Best-fit *external* candidate for anime archives specifically |
| Stills anime | waifu2x (CNN/UNet variants) | reachable via operator command | Stills only; good for manga pages/manhwa frames |
| Realtime shader/playback | Anime4K (hand-tuned shaders, no learned detail), mpv-AnimeJaNai ONNX/SPAN playback | external (playback, not encode) | Anime4K-class is FSR-like in spirit: fast edge work for display, not restoration for files |
| Diffusion / LLM-adjacent | VEnhancer (space-time diffusion: ↑resolution and ↑fps together by *synthesizing* detail/motion ([arXiv](https://arxiv.org/abs/2407.07667))), STAR (text-to-video-diffusion VSR; its own README recommends ≥24 GB VRAM — a 72-frame 4× example wants ~39 GB ([STAR](https://github.com/NJU-PCALab/STAR))), SUPIR-class stills diffusion guided by a vision-language model | external, heavy | Generative ≠ restorative: invents plausible detail, can drift lines/faces, and STAR-class VRAM exceeds a Colab T4 — our estimator would (correctly) call it likely-to-fail there |

**On "LLM models":** no language model does dense pixel restoration.
Vision-language models appear in SUPIR-style stills pipelines only to
*describe* the image so a diffusion model invents better detail —
exactly wrong for flat-colour line art where fidelity means inventing
as little as possible. The credible upgrades for anime are
temporal-consistency video SR (AnimeSR/BasicVSR++ class) and
anime-trained VFI (GMFSS class), both integration work (V-15), not a
model download this template can honestly promise today. Per-model
licenses vary (several community anime weights are non-commercial);
check before any commercial use — the runbook account rules in PLAN
§3 still govern the cloud profiles.

### 13.3 Why FSR works in games but is the wrong tool for video files

AMD's FidelityFX Super Resolution is not one algorithm: FSR 1 is a
spatial sharpening upscale; FSR 2/3 upscaling is *temporal* — it
accumulates jittered sub-pixel samples reprojected by **engine
motion vectors**, with depth, exposure and jitter inputs the game
hands it every frame; FSR 3 frame generation additionally consumes
those vectors plus depth and its own optical flow, builds
disocclusion masks, inpaints, and hands frames to a pacing swapchain
— with the HUD rendered separately so text doesn't warp
([GPUOpen FSR3 docs](https://gpuopen.com/manuals/fidelityfx_sdk/techniques/super-resolution-interpolation/)).
Driver-level AFMF is the same idea minus engine data: pure optical
flow on finished frames, display-only.

Video files invert every one of those assumptions:

- **No engine metadata exists.** A decoded .mkv has no motion-vector
  or depth buffers, no jitter sequence, no exposure, no HUD-less
  plate — subtitles and UI are burned into the pixels. All of it must
  be re-estimated from compressed LDR pixels (blocking, chroma
  subsampling, grain, cadence) — which is precisely the hard problem
  RIFE/GMFSS/minterpolate already attack.
- **The input is finished, not renderable.** Games upscale a pristine
  internal render (rich in aliasing detail to accumulate); video
  upscaling starts from a *distribution* encode whose detail was
  already thrown away — restoration, not reconstruction.
- **Errors have different lifetimes.** A generated/displayed frame in
  a game is replaced milliseconds later and only needs to look right
  at 1/120 s; a wrong frame baked into a file persists, gets
  re-encoded, and is judged frame-by-frame. Frame generation also
  explicitly recommends a healthy base rate (~60 fps): at sub-30 fps
  the motion gap it must bridge is exactly where it breaks — the
  opposite of the owner's sub-30 anime case.
- **Objective and interface differ.** FSR optimizes latency + apparent
  fps inside a swapchain on a gaming GPU (shader passes, vendor SDK);
  offline processing optimizes fidelity with lookahead — future
  frames, multi-frame context, scene cuts, slicing/tiling, batch
  disk workflow — none of which a display-pacing API offers.
- **FSR 1's spatial pass is not learned SR.** It's a good realtime
  edge-adaptive reshape/sharpen; it invents no detail. For anime
  *playback* the shader class (FSR/Anime4K) is legitimately useful;
  for making a better *file*, learned per-frame/video models plus a
  quality encode (CRF/CQ tiers, §12) are the right tool — and
  where FSR-style optical flow is wanted offline, minterpolate is
  already that shape without the swapchain.

So: FSR in a game player — yes; FSR as this template's video
processor — no. The gap is not effort, it is missing inputs.

## 14. DLSS / Lossless Scaling vs this template (2026-12-25, owner question)

Owner asked: *does our upscale + interpolation at least match DLSS
quality? There's also Lossless Scaling — would integrating it or its
components work, and would we be better than that app?* Short answer:
**different arenas; no honest blanket "matches DLSS" claim, and
Lossless Scaling cannot be integrated as a component.** Nothing here
is measured locally (no DLSS game render, no LSFG capture, no RVE GPU
run to compare) — this is an architecture/inputs comparison, with
sources, not a benchmark (a real bake-off is backlog V-16/V-17).

**DLSS (4/4.5-class)** is engine-fed: the game renders low-res frames
plus motion vectors, depth, exposure and jitter; a transformer model
accumulates history for super-resolution and generates frames from
that same data, which is why it holds fine detail and moving text
more stably than its CNN predecessor in motion
([NVIDIA DLSS 4](https://research.nvidia.com/labs/adlr/DLSS4/)). Its
frame generation is explicitly poor at low base rates — reviewers
recommend ~50–60 fps before enabling it — and generated frames carry
no new simulation/input
([DLSS FG explained](https://nvidiareview.com/dlss-4-frame-generation-explained/)).
That is a *game rendering* quality bar, bought with inputs a video
file does not contain (§13.3).

**Lossless Scaling** (THS, Steam) is the display-side cousin: it
captures a window's finished pixels (DXGI/WGC), applies spatial
scalers (proprietary LS1 ML sharpening-upscale, FSR 1, NIS, Anime4K…
), and LSFG generates frames by guessing motion from consecutive
*captured* frames — no engine data, like AMD's driver-level AFMF,
with the latency/afterimage cost that implies versus DLSS/FSR FG
([LSFG overview](https://en.namu.wiki/w/Lossless%20Scaling); its own
store page calls LSFG a proprietary ML model). Minimums are telling:
≥30 fps at 1080p to generate at all, 60 fps ideal — sub-30 anime is
below its comfort zone too. Review consensus puts LS1 a notch below
DLSS 3/3.5 in games, closer to FSR-class
([Lossless Scaling review](https://searchforloot.com/lossless-scaling/)).

| Question | Verdict |
|---|---|
| Does our *default template* (lanczos + minterpolate) match DLSS? | **No.** Lanczos invents nothing and minterpolate's block motion-comp smears cel lines; DLSS-in-a-game wins on both stability and detail. Anyone selling parity here is comparing screenshots, not systems |
| Does the *RVE anime path* (AnimeJaNai/ModernSpanimation + GMFSS/RIFE) match DLSS *on anime files*? | **Comparable in its own arena, unmeasured.** Offline advantages DLSS can't use: future frames, scene-cut/dedup handling, anime-specialised training, unlimited per-frame compute, ×3/×4 factors. DLSS advantages we can't buy: engine motion/history → better temporal stability at equal input, no per-frame flicker. On a paused still, specialised anime SR can plausibly beat generic DLSS sharpening; in motion, DLSS's stability is the thing to beat (V-16) |
| Better than Lossless Scaling? | **Depends on the job — see table below** |

**Where each wins:**

| Job | Winner | Why |
|---|---|---|
| Produce an enhanced *file* (archive/share/transcode anime or manhwa) | **This template** | LS is display-only: turning its output into a file means screen-capturing its presentation in realtime (OBS/WGC, finicky, pacing/duplication baked in) — guides for permanent file enhancement route you to offline tools instead ([Aiarty LS guide](https://www.aiarty.com/ai-video-enhancer/lossless-scaling.htm)) |
| Watch/play something *right now* on a Windows PC (old game, emulator, 24 fps video in a player) | **Lossless Scaling** | GPU-realtime, any window, zero render wait; our minterpolate/RIFE path is minutes-to-hours offline and can't touch a live game |
| Manga/manhwa still upscale | **This template** (operator/RVE anime model) | LS1 is a realtime spatial sharpener; a specialised still model + slicing/stitch is a restoration step, not a display filter |
| A game with native DLSS | **DLSS** | Engine data + lowest latency; LSFG itself is the fallback for games *without* it |

**Integration verdict for LSFG/LS1 components: no.** (1) Closed
source: proprietary model, commercial Steam app, Windows-only
capture pipeline — there is no SDK, library, ffmpeg filter, or
licensable component to embed; extracting the model isn't an option.
(2) Wrong shape for the slot: LSFG needs a live window, a compositor
and a display refresh to pace against; the slot runs headless
(Linux/Colab) and must emit a deterministic file — capture-recording
its output would bake realtime pacing errors into the encode.
(3) The *ideas* are already either present or generic: adaptive
target-fps (≈ our absolute `interpolate_fps`/factor), fixed ×2/×3/×4
multipliers (ours), flow-scale motion estimation at reduced
resolution (a possible minterpolate speed knob, V-14), performance
mode (≈ compact quality tier). The legitimate remaining use is
**complementary, outside the template**: play a finished (or original)
video on a Windows desktop through Lossless Scaling for viewing —
documented as a tip, not code (backlog V-17). DLSS integration is the
same answer a fortiori: an engine-render-loop SDK, not a batch video
filter.

## 15. VideoProc-class commercial tools + the open models behind the same jobs (2026-12-25, owner question)

Owner asked about the AI models used for frame generation /
interpolation and upscaling "like VideoProc" uses. §14 covered
realtime display tools (DLSS, Lossless Scaling); this section covers
the *file-processing* commercial tools — the same arena as this
template — and which open models do the same jobs reusably.

### 15.1 What VideoProc (and Topaz) actually ship

**VideoProc Converter AI** (Digiarty; Windows/macOS; all processing
local, no credits/cloud) ships four proprietary super-resolution
models — **Gen Detail** (detail/sharpness), **Real Smooth**
(denoise/restore), **Anime**, and **Zyxt** (lightweight, older GPUs) —
with the current V3 generation claiming 40–80% faster inference than
its predecessors; frame interpolation by deep-learning motion
estimation at ×2–×5 multipliers (marketing figures run to 480 fps
output) with scene-change skip and slow-motion modes; GPU execution
via CUDA/Vulkan/OpenCL. Digiarty's own benchmark figure is ~20.5 fps
for 480p→2× Gen Detail on an RTX 3060 Ti. Architecture and training
are unpublished, and Digiarty does not offer the weights as reusable
open components; "30+ AI models" across the suite are product names
([VideoProc AI feature page](https://www.videoproc.com/video-converting-software/feature-ai-enhancer-for-editor.htm);
[SLR Lounge V9 coverage, Dec 2026](https://www.slrlounge.com/improve-low-quality-and-old-photos-and-videos-with-videoproc-v9-new-get-xmas-deal-for-less-than-40/)).

**Topaz Video AI** follows the identical pattern: proprietary named
models — Proteus (upscale; Proteus Natural is a deliberately
parameter-free fixed 2×), Artemis, Gaia, Nyx (denoise), the Starlight
line (diffusion), and for interpolation **Apollo** (motion-compensated,
 tuned for exact 2×/4×/8×; Apollo Fast cheaper) and **Chronos**
(general frame-rate conversion / moderate slow motion)
([Topaz models compared, 2026](https://invideo.io/blog/topaz-video-enhancement-models/)).
Closed, license-bound, app-internal — in both cases there is no
public CLI/SDK for batch automation that we could find, and nothing
to embed.

**A visible preset is not open source.** VideoProc's **Anime** entry
and Topaz's animation-oriented **Gaia/Gaia CG** choice are product
features inside licensed apps. Topaz's app-managed `.tz` model files
may be downloaded into the local Topaz folder, and commercial apps
generally cache proprietary weights on disk; that is access to use
the model *through the licensed app*, not publication of source code,
architecture, training recipe, or weights under MIT/BSD/Apache-style
terms for reuse elsewhere. Third-party pages claiming to have
extracted local files likewise do not create a license from Digiarty
or Topaz and are not a basis for integration. The genuinely open
anime route looks different: public repositories/releases with named
licenses — e.g. Real-ESRGAN's `realesr-animevideov3`
([upstream model docs/code](https://github.com/xinntao/Real-ESRGAN/blob/master/docs/anime_video_model.md)),
Real-CUGAN / waifu2x / Anime4K (MIT), AnimeSR (Apache-2.0), often
wrapped by Video2X (AGPL-3.0)
([Video2X](https://github.com/k4yt3x/video2x)). Each model's own
license still has to be checked before reuse; "downloadable" alone
never proves "open source."

One documented external-control path exists: VideoProc V9's built-in
**MCP server** (per Digiarty's official FAQ) lets MCP clients (Claude
Code, Codex, Cursor…) drive a *locally installed, licensed* VideoProc
on the user's own Windows/Mac. That is remote-controlling the user's
desktop app while it runs — not a component this headless Linux/
Colab template can ship, license-check, or execute, and it is
unverified locally. Verdict: **evaluated — no integration** (same
class as V-17, different reason: §14's tools were realtime-display;
these are closed file-tools).

### 15.2 The open models that do the same jobs (what is reusable)

Interpolation (offline VFI — gaming "frame generation" is §13.3/§14):

- Already wired via the RVE backend: RIFE 4.18/4.22/4.25/4.6/4.7,
  GMFSS/GMFSS_PRO.
- Open but outside the runbook's verified enums (§13.1): FILM,
  IFRNet, AMT, STMFNet/FLAVR, GIMM-VFI, Tariff, DRBA — reachable only
  as operator-supplied external backends (V-15), never silently
  substituted.
- Diffusion-based VFI remains research-grade; unnecessary for file
  interpolation at current quality/speed.

Upscaling / video super-resolution:

- Per-frame GAN (the wired class): Real-ESRGAN lineage; the runbook's
  AnimeJaNai/ModernSpanimation are SPAN-class descendants.
- Video-native GAN: BasicVSR++/RealBasicVSR, AnimeSR (§13.2) —
  temporally stable, outside the runbook; V-15.
- Transformer still-image SR: SwinIR/HAT — strong stills, heavy;
  hostable via the image-mode operator command, not video-first.
- **One-step diffusion VSR (the 2025–26 wave):** SeedVR2 (ByteDance;
  Apache-2.0 code *and* weights; 3B/7B; ComfyUI-native since mid-2026;
  community GGUF/FP8 + BlockSwap builds squeeze it onto ≤8 GB VRAM at
  a large speed cost, while the paper's full-precision peak at
  768×1408 is 52.9 GB) and FlashVSR (Wan2.1-1.3B distilled student;
  Tiny variant 11.1 GB peak and ~17 fps at 768×1408 — on an **A100**,
  per its authors) ([FlashVSR paper](https://arxiv.org/abs/2510.12747);
  [SeedVR2 ComfyUI model card](https://huggingface.co/numz/SeedVR2_comfyUI)).
  Strengths: damaged, heavily compressed, very-low-resolution
  live-action footage. Risks: generative texture invention
  (oversharpening lightly degraded input is reported), no
  anime-specialised variant — cel line boil/wobble unmeasured — and
  a Colab-T4-class (16 GB, far slower than an A100) feasibility
  question nobody has answered yet. Research tier: backlog V-18 must
  produce a short-clip T4/Kaggle measurement + anime line-art check
  before any backend wiring, and `estimate.py` has no diffusion VRAM
  profile to offer today.

### 15.3 Where we stand vs VideoProc-class tools

| | This template | VideoProc / Topaz |
|---|---|---|
| Output | enhanced **file** | enhanced **file** (same arena) |
| Runs where | browser drive-thru / Colab slot, no install, free | licensed desktop app, user's own GPU |
| Speed | T4 unmeasured (V-16); cannot beat a local 3060 Ti-class app | fast (vendor figures, §15.1) |
| Anime/manga | anime-specialised open models + strip slicing | VideoProc has an "Anime" model; Topaz is generic |
| Models | open weights, labeled, operator-extensible | closed, vendor-tuned, named |
| Automation | CLI/API/drive-thru, scriptable | GUI (+ V9 MCP on the user's own machine) |

Honest line: on a decent local GPU those apps are easier and faster;
ours is the free, no-install, anime-aware, scriptable route — not a
quality-superiority claim. Any measured comparison is V-16/V-18 work.

## 16. VideoProc vs Topaz vs open-source models (2026-12-25, owner owns both apps, no GPU)

Owner follow-up: owns VideoProc and Topaz but has no hardware to run
them, likes VideoProc's interpolation + upscaling, wants something
professional like Topaz, and offers to bridge files to Colab if using
outside-source (proprietary) weights is no-bueno. It is — §15.1 —
and §16.3 shows the bridge that *does* work. Sources below are vendor
docs plus independent tests/comparisons; none is a bake-off on the
owner's clips (V-19).

### 16.1 Upscaling

| | VideoProc Converter AI | Topaz Video (ex-Video AI) | Open-source models |
|---|---|---|---|
| Models | Gen Detail V3, Real Smooth V3, Anime, Zyxt (proprietary) | 20+ proprietary: Proteus, Iris, Rhea/XL, Artemis, Gaia, Theia, Nyx; Starlight diffusion line | Real-ESRGAN / AnimeJaNai / ModernSpanimation (per-frame GAN); BasicVSR++ / RealBasicVSR / AnimeSR (video-native); SeedVR2 / FlashVSR (diffusion, §15.2) |
| Scale / ceiling | 2×/3×/4× to 4K | encoder-dependent, listed to 16K | 2×–4× native model scale |
| Temporal behaviour | motion/scene-aware per vendor; tests show clean skies, preserved film grain/texture | multi-frame; most natural preservation in tests, but can flatten texture (plastic gradients, procedural waves in one head-to-head) | per-frame models flicker (inherent); video-native/diffusion models are temporally stable |
| Anime fit | dedicated **Anime** model | no dedicated anime model — **Gaia CG** (animation/CGI) is the recommendation | anime-specialised open models (AnimeJaNai, AnimeSR, Real-CUGAN…) |
| Hardware floor | GTX 960-class GPU or newer (Vulkan/CUDA); 3.0–5.5 GB VRAM in tests | 6 GB VRAM min (8 GB for Aion/Hyperion/Rhea), RTX 30-series+ recommended; Starlight 10–16 GB | compact SPAN/ncnn models run on modest GPUs incl. T4-class; diffusion needs datacenter-class speed (§15.2) |
| Runs in Colab (Linux)? | **No** — Windows/macOS GUI app, no Linux build/SDK | **No** — Linux unsupported, VMs unsupported (official requirements) | **Yes** — that is this template's RVE path |

Speed spotlights (different testers/hardware — indicative, not a lab
ranking): same 211-frame clip, VideoProc Gen Detail 84 s @2.51 fps /
5.3 GB VRAM vs Topaz Proteus 258 s @0.82 fps / 6.7 GB; Topaz Proteus
0.26–1.12 fps vs Gaia ~16.8 fps on one tester's hardware; Starlight
models 0.04–0.41 fps on an RTX 4080; a 2026 panel put a 10-minute
1080p→4K job on an RTX 5080 at ~45 min (VideoProc), ~70 min (Topaz),
~60 min (tuned open stack)
([Unifab comparison](https://unifab.ai/resource/videoproc-vs-topaz);
[WinXDVD/VideoProc test](https://www.winxdvd.com/resource/videoproc-converter-ai-review.htm);
[ProVideo Coalition Topaz review](https://www.provideocoalition.com/topaz-video-in-depth-review/);
[Topaz system requirements](https://docs.topazlabs.com/video-ai/quick-start-guide/system-requirements)).

### 16.2 Frame interpolation

| | VideoProc FI | Topaz Apollo / Chronos / Aion | Open RIFE / GMFSS / FILM |
|---|---|---|---|
| Multipliers | ×2–×5 (marketing to 480 fps), scene-change skip, slow-mo modes | Apollo: exact 2×/4×/8× (builds 8 intermediates/pass); Chronos: general ratios, ~≤4× slow-mo guideline; Aion: large-motion/high-res | arbitrary factors; ×2 steps recommended for anime cadence (§13.1) |
| Hard fast motion | no independent bake-off found — owner's hands-on favourite, unmeasured here (V-19) | Apollo repeatedly rated least blurry/flickery; multi-frame temporal deblur is its edge | RIFE 4.26 ≈ Chronos in community tests; residual flicker on extreme motion; GMFSS Fortuna strongest on anime, slowest |
| Scene changes | skip option offered | Apollo/Chronos can blend cuts | RIFE duplicate-on-cut is clean but freezes ~120–160 ms per cut |
| Speed | GPU-accelerated (vendor figures) | slowest of the field in tests | fastest — one user timed RIFE (TensorRT) 14 s vs Apollo 70 s / Chronos 136 s on the same clip |

Community head-to-heads consistently put open RIFE/GMFSS in the same
class as VideoProc-style motion-estimation interpolation, with
Topaz Apollo keeping an edge on extreme-motion clarity
([Apollo vs RIFE thread](https://community.topazlabs.com/t/a-little-apollo-8-versus-rife-4-13/60172);
[SVP+RIFE thread](https://community.topazlabs.com/t/svp-rife-frame-interpolation-updated-to-support-tensor-cores-for-50-series/87375)).
The anime warning from §13.1 applies to all three: on-twos material
interpolated in one big jump smears held frames — step ×2, use
scene/dedup handling.

### 16.3 The hardware / Colab reality

- **Locally, without a GPU, both apps are impractical.** VideoProc
  needs a GTX 960-class-or-newer GPU (Vulkan/OpenCL); Topaz needs a
  dedicated GPU with 6 GB VRAM minimum and warns that on integrated
  graphics "very few processes will run at a usable speed." CPU-only
  AI upscale/interpolate turns into hours-to-days per clip.
- **Bridging the proprietary apps into Colab is impossible**, not
  merely inadvisable: Topaz officially does not support Linux or
  virtual machines; VideoProc is a Windows/macOS GUI app with no
  Linux build or embeddable SDK; and lifting their weights has no
  license (§15.1). The owner's "no bueno" instinct is confirmed.
- **The bridge that works is the file bridge:** upload the video to
  the Colab slot's drive-thru, process it there with open models on
  Colab's GPU, download the result. The apps stay for the day a real
  GPU exists; Colab supplies the hardware today.
- For completeness, the paid no-hardware route to Topaz-class output
  is vendor cloud rendering (credits) or hosted APIs — real, but
  per-minute cost; the open Colab route is free within Colab quotas.

### 16.4 Recommendation — closest runnable equivalent per goal

| Owner goal | Runnable on Colab today (existing presets) | Commercial analogue | Honest remaining gap |
|---|---|---|---|
| VideoProc-like anime polish + smoothing | GMFSS_PRO / RIFE 4.22 ×2 steps → AnimeJaNai HD V3 / ModernSpanimation, quality tier high | VideoProc Anime + FI | per-frame flicker; no temporal SR pass yet (AnimeSR = V-15) |
| Topaz-like live-action restoration | RIFE 4.18 ×2 → Nomos/BHI (wired); BasicVSR++/RealBasicVSR via operator backend (V-15) | Topaz Proteus/Iris | temporal polish + ease gap until V-15/V-18 mature |
| Interpolation smoothness | RIFE 4.25 / GMFSS (TensorRT/ncnn where backend allows) | Apollo (clarity edge), VideoProc FI | extreme-motion flicker/blur edge stays Topaz's |

So: "at least like VideoProc" is reachable on Colab with today's
drive-thru presets for anime + typical ×2 interpolation;
"professional like Topaz" is reachable only partially (temporal and
diffusion SR are V-15/V-18) or via paid cloud — never by bridging
the installed proprietary apps.

## 17. Bring-your-own model file slot + compatibility probe (2026-12-25, owner request)

Owner asked: default to open source, but also open a slot for
proprietary/custom files — when that option is chosen, show an
upload/pick slot, accept the file in the template, and *check
whether the file is compatible with this workflow* the way open
models are.

Implemented as a **check-only front door** (`model_probe.py`;
`POST /api/model-probe`; CLI `video-enhancer model-probe FILE`; the
drive-thru page's new **Model source** select defaults to
*Open-source / runbook model*, and choosing *My own model file*
reveals the upload slot):

| File handed to the slot | Verdict | Meaning / next step |
|---|---|---|
| Exact runbook model name (e.g. `2x_AnimeJaNai_...pth`) | `recognized_runbook_model` | Select that name in the model dropdown — the RVE backend fetches/loads it; uploading a copy is unnecessary |
| Open PyTorch `.pth/.pt` (ZIP container) | `compatible` / `compatible_with_caution` | Runnable via PyTorch backend or operator command; pickle-entry containers carry a caution (trusted-process loading only) |
| `.safetensors` | `compatible` | JSON header parses (tensor count reported); needs a safetensors loader or conversion to `.pth/.onnx` |
| `.onnx` | `compatible` | Needs onnxruntime or ncnn conversion; the probe creates no session |
| ncnn `.param` + `.bin` | `compatible` (pair verified) / `_with_caution` | Needs the matching pair + an ncnn binary as the operator command |
| Topaz `.tz`, TensorRT `.engine/.trt/.plan` | `proprietary_locked` | Licensed-app-only formats (§15.1/§16.3): incompatible by design and by license — the check working as intended, not an error |
| anything else | `unknown` | Unrecognised container for this workflow |

Guardrails (by design, not negotiable in the UI copy): the probe
reads headers / ZIP entry *names* only — it never unpickles, loads,
or executes a model; uploads spool to disk under the normal cap,
are probed, and are **always discarded** (no job is enqueued, nothing
is stored); every report carries the license note (only files you
have the right to use). Running a *checked* file still goes through
the existing open paths — RVE backend by model name, or the operator
upscaler command (`{input}/{output}/{model}`) — so the probe is the
compatibility front door for V-15-style external backends, not a
loader in itself. Filename scale/anime hints are labelled guesses.

Expectation-setting, honestly: handing this slot a VideoProc or
Topaz weight file will return `proprietary_locked`. The runnable
equivalent is the open model doing the same job (AnimeJaNai /
Real-ESRGAN-anime today; AnimeSR/BasicVSR++ via V-15; diffusion via
V-18).

**Addendum — extracted-weight claims assessed (2026-12-25).** Owner
asked whether the third-party "extracted VideoProc weights" claim
found during §15 research describes files compatible with this
workflow, or just the same app weights. Per that archive's own
description (read for this addendum; nothing downloaded or run):
it is the app's local model stack unpacked by an unrelated uploader
— 31 portable ONNX files plus ~1,508 serialized TensorRT engines
(~53 GiB), and a small bundled NCNN set (anime SR, flownet frame
interpolation, DeepFilterNet). Assessment per subset:

- **TensorRT engines (the bulk): incompatible, technically.** They
  are serialized per GPU series + runtime (RTX 30/40-class with
  TensorRT 8.6.1; RTX 50-class with 10.9) and load only on matching
  hardware — no T4-class engines are listed, so Colab is excluded
  on hardware grounds alone, before licensing. Our probe already
  reports `.engine/.trt/.plan` as `proprietary_locked`.
- **ONNX subset: format-loadable in principle, still no-go.**
  Portable ONNX (fixed ×1/×2/×4 SR, flownet interpolation) can be
  opened by onnxruntime per the uploader's example, and our probe
  would pass the *format* check for `.onnx` — but format-compatible
  is not licence-cleared: the card shows no Digiarty license to use
  the weights outside the app, provenance is extraction rather than
  release, and the app's surrounding pipeline (tiling, pre/post
  processing, temporal handling) is not part of the archive. The
  template neither integrates nor runs such files; the report's
  license note governs.
- **Bundled NCNN (anime SR / flownet): same answer.** ncnn
  containers are format-identical to open ncnn models, but these
  are the vendor's weights without a vendor license.
- **Topaz side:** community "download the models yourself" posts
  describe fetching the app's own `.tz` files into Topaz's folder —
  the same locked containers the probe blocks, not an alternative
  release.

So: the claimed files are substantially the weights the apps
already give the owner — unpacked. The majority is hardware-locked
anyway; the portable remainder fails on license/provenance, which
is why the open-model route (§16.4) remains the workflow's answer.

**Addendum 2 — why no T4 engines, and why engines are hardware-locked
(2026-12-25).** The Tesla T4 in Colab is a 2018 datacenter inference
card (Turing, **compute capability 7.5**, 16 GB GDDR6, no FP8). A
serialized TensorRT engine is not the model — it is a *compiled*
artifact: at build time TensorRT fuses layers and selects machine-code
kernels (SASS/cubin) for one GPU architecture, precision, and input
shape profile, and records the build machine's compute capability
(major.minor) and TensorRT version in the plan header. On load,
TensorRT checks that tag against the present GPU and **refuses to
deserialize on mismatch** — wrong-architecture machine code cannot
run, so the loader will not try (NVIDIA TensorRT engine-compatibility
docs). Engines are likewise locked to the TensorRT version that built
them. The portable form is the ONNX graph+weights (the "recipe");
the engine is the binary compiled from it for one specific machine.
Apps ship prebuilt per-GPU engines because that is the fastest path
on the detected GPU, at the cost of portability — hence ~1,508 files
(models × resolutions × precisions × GPU series) in the harvested
archive, all from consumer RTX-class machines (SM 8.6 / 8.9 / 12.0),
which is also why no T4 (SM 7.5) build exists there: nobody harvested
from a datacenter card, and VideoProc's consumer support matrix does
not target one. The contrast that matters for this template: RVE's
TensorRT backend **builds its engine at runtime on the GPU Colab
actually provides** (T4 included), and the PyTorch/ONNX/ncnn open
models likewise kernel-select/JIT for the detected GPU — TensorRT
the toolchain works on a T4; someone else's prebuilt consumer plans
do not transfer. (Rebuilding an engine from ONNX on a T4 is
mechanically possible with TensorRT's builder — and remains
licence-blocked for extracted vendor weights per the addendum above;
hardware-compatibility engine modes exist but are opt-in build-time
settings the vendor's prebuilt plans do not use.)

**So does it work?** Three different answers — keep them separate:
(1) The harvested TensorRT *plans* on a T4 — **no**: wrong
architecture, the loader refuses them. (2) The extracted ONNX
*weights* on a T4 via onnxruntime — format-loadable in principle,
but untested here and licence-blocked (addendum above), so not a
supported path. (3) The open models this template actually runs —
**yes, by design**: PyTorch/ONNX/ncnn select kernels for the
detected GPU and RVE's TensorRT backend compiles its engine on the
T4 at runtime — precisely the step prebuilt plans skip. Honest
status for (3): designed-to-work on T4-class hardware, live
verification on a real Colab run still pending (CP-0/V-16), not yet
proven.

## 18. Alternatives to VideoProc/Topaz (repos, Hugging Face, websites) + the "bare-metal app in Colab" question (2026-12-25, owner request)

Owner asked for other repos / Hugging Face / websites that can
replace the two proprietary apps, and whether the apps themselves
could be brought "bare metal" into Colab — running just the model,
decrypting it, using the app inside Colab. Short answers: a real
open ecosystem exists (§18.1–18.3); the bare-metal/decrypt route is
**no** — legally barred and technically impossible in Colab on
three independent grounds (§18.4).

### 18.1 Whole-app alternatives (open-source, file-in → file-out)

| Project | What it is | Licence / platform | Colab? |
|---|---|---|---|
| **Video2X** (k4yt3x/video2x) | Closest one-app analogue to VideoProc: GUI + CLI + Docker; upscaling **and** RIFE interpolation; engines Anime4K v4, Real-ESRGAN, Real-CUGAN, RIFE via ncnn/Vulkan; custom mpv GLSL shaders; ~600 MB of bundled open weights | AGPL-3.0 (network-served modifications carry source duties); Windows/Linux, AVX2 CPU + any Vulkan GPU (GTX 600-class+) | **Yes — official Colab notebook linked in its README** (free T4/L4/A100 sessions) |
| **SVFI** (Squirrel Video Frame Interpolation) | Interpolation-first GUI (Windows): RIFE, GMFSS/UMSS, DRBA bg-only mode, EMA-VFI, IFRNet; anime duplicate-frame ("on-twos") removal, scene-transition handling; also waifu2x/Real-ESRGAN upscale options | GPL-3.0 app over MIT/Apache model code (Steam paid edition exists under its own EULA); Windows, NVIDIA recommended | No (Windows GUI) — its *models* are the open ones our RVE presets already use |
| **OpenFlowFrames / FlowFrames** | RIFE interpolation GUI/CLI (Windows; Python or portable exe); bundled RIFE 4.9–4.26, ncnn-Vulkan on any GPU vendor | Free fork, no tiers; model code MIT (RIFE) | No (desktop) — same RIFE family as the runbook |
| **This template** (RVE slot 5011) | Browser drive-thru: upload → RVE/FFmpeg processing on the host GPU → download; anime/live-action/manga presets, quality tiers, estimator/ETA | MIT-style template code; models fetched per-runbook | **Yes — built for it** |

### 18.2 Engines / model zoos (the reusable parts, incl. Hugging Face)

- **Hugging Face:** official open weights live there — ByteDance-Seed
  **SeedVR2-3B/7B** (Apache-2.0, with hosted Spaces for zero-install
  trials), FlashVSR (Apache-2.0), plus countless Real-ESRGAN/BasicVSR
  mirrors. Reality check from independent 5090 measurements: diffusion
  VSR is *slow* — SeedVR2-3B FP8 ≈0.11 fps @1080p (~31 GB), ~0.13 fps
  @4K tiled (~9 GB); FlashVSR-Tiny ≈0.80 fps @2× (~31 GB) — the
  A100 marketing figures do not transfer to consumer/cloud cards.
  Spaces are good for *trying* a clip, poor for batch work (queues,
  size/length caps).
- **OpenModelDB** — community model zoo (SPAN/ESRGAN-lineage anime
  and photo models, per-model license shown on every page — check it;
  some are NC). This is where runbook-adjacent models (\*Nomos\*,
  AnimeJaNai lineage) circulate as `.pth` files our probe (§17)
  recognises.
- **Upstream repos:** Real-ESRGAN (BSD-3), Real-CUGAN / waifu2x /
  Anime4K (MIT), BasicVSR++/RealBasicVSR (Apache-2.0), AnimeSR
  (Apache-2.0), RIFE (MIT) — the same inventory as §13/§15.2, now
  with several one-app front doors (§18.1) in front of them.

### 18.3 Websites / hosted APIs (no hardware, pay-per-use)

Topaz's own cloud rendering (credits, §16.3); SeedVR2/Topaz endpoints
on fal.ai and Replicate, WaveSpeed's SeedVR2 (benchmarked ≈$3/min
class in 2026 round-ups). Legitimate way to buy Topaz-class output
without a GPU — per-minute cost, upload privacy to consider. Free
tiers of HF Spaces (§18.2) are the no-cost trial version of the same
idea.

### 18.4 "Bring the bare-metal app into Colab and decrypt the model" — no

Three independent blockers, any one of which is sufficient:

1. **Licence.** Both apps' weights are proprietary and licensed for
   use *inside the vendor's app only* (§15.1, §17 addendum 1).
   Extracting, decrypting, and running them in another program is
   exactly what the licence forbids, and defeating their
   container/activation protections is circumvention — this project
   will not do it or describe how. The extracted-weight archives
   floating around change nothing (§17 addendum 1).
2. **Colab cannot host it.** Colab is Google-hosted Linux containers
   on Google's kernels — no nested virtualization/KVM, no booting a
   custom OS ("bare metal") image, ephemeral sessions. Topaz
   officially supports neither Linux nor VMs (§16.3); VideoProc is a
   Windows/macOS GUI stack (Qt, D3D/Vulkan Windows paths, online
   activation + model manager) with no Linux build. Wine-style
   emulation would be unsupported, fragile, and still licence-hostile.
3. **The weights don't survive the trip anyway.** Topaz `.tz`
   containers have no independent loader; VideoProc's prebuilt
   TensorRT plans are GPU-locked to RTX cards (§17 addendum 2); the
   portable ONNX/NCNN subsets still lack the app's pipeline and any
   right to use them. Decryption (even if it were permissible) would
   land on problems 1–2 unchanged.

The legitimate version of the owner's idea already exists: **bridge
the file, not the app** — Video2X's own Colab notebook, or this
slot's drive-thru (§16.3), run the open equivalents on Colab's GPU
today. Owner-clip bake-off vs the real apps remains V-19.

## 19. Picking a model here vs KoboldCpp's picker (2026-12-25, owner question)

Owner asked whether picking a model here works as easily as in the
original KoboldCpp template. Picking itself: yes — same
one-dropdown pattern, arguably one step further (content type
auto-suggests the model). The honest differences are in what the
dropdown lists and what happens right after the pick:

| | KoboldCpp (original) | This slot (5011) |
|---|---|---|
| Picker contents | GGUF **files found** in the models folder | Runbook-**verified model names** (enums, with human labels) — the list is curated, not a disk scan |
| Defaults / autopick | Remembers last loaded model | Plan builder preselects RIFE 4.25 + AnimeJaNai V2; drive-thru content type auto-suggests the family (only sets a learned model when this slot can actually run one) |
| After the pick | Loads that file | Runs **if** this slot was started with an RVE backend / operator upscaler configured; otherwise the job is refused plainly (400) — never a silent lanczos fallback dressed up as the picked model |
| No-pick paths | — | FFmpeg scale, minterpolate, and quality-tier encodes (incl. AV1) run with no learned model selected at all |
| Your own file | Point the models folder at it | Compatibility check first (§17), then run via backend-by-name or operator command — check-only by design |

So in the intended deployment — Colab slot started with the backend
configured through slot defaults — the experience is pick-and-run
like KoboldCpp. In a bare template start, learned picks refuse
cleanly until configured: the picker never lies about what ran.

## 20. KoboldCpp-style picking: tied sliders, preset profiles, gated learned picks (2026-12-25, owner request)

Owner asked for the §19 experience tightened toward the original
KoboldCpp: load-by-picking (online fetch), everything offline for
bring-your-own models, and pre-configured settings tied to
multiple-choice controls and sliders. Implemented in the drive-thru
page (no behaviour change to job validation — the server still
refuses learned picks on an unconfigured slot as the backstop):

- **Pre-configured profiles** — one-click buttons (*Anime polish*,
  *Live-action restore*, *Manga stills*, *Manhwa strips*, *Balanced
  default*) set content type, upscale scale, quality tier,
  interpolation mode + factor together; the content pick also fires
  the existing model auto-suggest. Manual tweaks afterwards stay
  manual (the profile is a starting point, not a lock).
- **Sliders tied to the multiple-choice selects** — scale (1×–4×)
  and interpolation factor (2×–4×) each gained a range slider bound
  two-way to its select (moving either moves the other; the select
  labels keep decoding what the numbers mean).
- **Pick-and-load gating** — `/api/presets` now reports
  `learned_models_runnable` from the slot's start configuration.
  When false, learned upscale options are greyed out in the
  drive-thru dropdown with an explanatory hint instead of being
  pickable-then-refused; when the slot was started with an RVE
  backend / operator upscaler, picks load by name at job start
  (backend fetches weights then — the online-load path, exactly as
  the runbook's Colab flow already works). The plan-builder
  dropdowns stay ungated: building/linting a command is dry-run
  and must remain possible for elsewhere-Colab use.
- **Offline BYO path clarified in-panel** — a checked-compatible
  file stays on the host (e.g. Colab Drive) and is run by the
  configured backend/operator command pointing at it; uploads to
  the probe are still checked-then-discarded, never executed
  (§17 guardrails unchanged).

Tests: 213 green (210 + 3 picking-UX tests: gating flag both ways,
page controls/profiles/sliders present).

## 21. Per-model labels, pros/cons, and direct download links (2026-12-25, owner request)

Owner asked that each model be labelled with what it excels at —
their example: "Anime4K is for anime only" — with pros/cons, and,
since picks load models online like KoboldCpp, a **direct download**
for each model. Implemented as detail cards over the verified enums
(existing one-line `describe_*` labels unchanged):

- `runbook.model_detail(name)` returns `{value, kind, label,
  content, pros, cons, download_url}` for every upscale and
  interpolation model: what it's for (anime-only vs live-action vs
  general), honest strengths, honest limits (per-frame flicker,
  VRAM/time cost, invention risk on Nomos-strong, etc.), and
  `MODEL_RELEASES_URL/<filename>` — the exact URL the backend
  fetches at job start, so the owner can download the identical
  file directly (e.g. into a Colab Drive BYO folder for the §17/§20
  offline path).
- Surfaced three ways: `/api/presets`
  (`upscale_models_described`, `interpolate_models_described`),
  CLI `video-enhancer models [upscale|interpolate|all]`, and live
  detail panels under the page's model dropdowns (drive-thru +
  plan builder) that update on selection and render the direct
  download as a link.

Note on the example: Anime4K itself is *not* a picker entry — it is
a realtime playback shader family (anime-only by design, §18),
not a loadable backend weight; in this slot the anime-only picks
are the SPAN/AnimeJaNai upscale models and GMFSS/RIFE-4.22
interpolators, now labelled as such. Adding shader playback as a
drive mode would be a new operator-command shape (V-15 territory),
not a label fix.

Tests: 223 green (+10: detail completeness/download URLs for every
enum model, anime/live-action labelling, CLI `models`, presets +
page panels).

## 22. Separate interpolation/upscale slots + which runs first

Question: were interpolation and upscaling merged? Can both be
picked in one job (interpolate, then upscale)? Which is best first?
And what is the traditional-vs-AI distinction for each step?

**Answer to "merged?": never merged into one model.** The two steps
were always separate fields — an RVE job already carried both
(`interpolate_model`/`interpolate_factor` + `upscale_model` in one
plan), and the drive-thru RVE path passed both together. The merge
was presentation-only: one form section held every control, and on
the plain-FFmpeg template path the two could not be combined with a
learned model at all (FFmpeg `minterpolate` + a named
`upscale_model` in one job was refused — two different algorithms,
two different backends; that refusal stands). What ships now:

- **Two distinct UI steps** — "Step 1 — Frame interpolation" and
  "Step 2 — Upscaling" — each with its own traditional-vs-AI hint,
  plus an explicit **stage-order select** above the file picker.
- **Both steps in one job, either backend.** The FFmpeg template
  path now accepts `stage_order` and orders its filter chain either
  way (`minterpolate` before `scale`, or scale before
  `minterpolate`). The RVE backend path already carried both
  models; it now *warns* that its internal pipeline order is its
  own — the choice is recorded, never silently claimed to control
  the backend.
- **`runbook.STAGE_ORDERS`** = `interpolate_first` (default) /
  `upscale_first`, with `describe_stage_order()` labels and
  `stage_orders`/`stage_orders_labeled` in `drive.info()` /
  `/api/presets`. Invalid values are a clean 400.

### Traditional vs AI, per step

| | Interpolation (new frames) | Upscaling (bigger/sharper) |
|---|---|---|
| **Traditional** | FFmpeg `minterpolate`: block-matching motion estimation + compensated blending on CPU. No weights, works anywhere FFmpeg runs. Weak: smear/ghosting on scene cuts, fast or complex motion. NOT RIFE. | Lanczos/bicubic resampling: stretches existing pixels smoothly. Zero new detail invented, fast, honest. Soft on tired sources. |
| **AI (learned)** | RIFE/GMFSS/GIMMVFI: a trained optical-flow network synthesizes the in-between frame edge-aware. Much better on anime/complex motion; needs the RVE backend + weights + a GPU-class host. | Learned super-resolution (SPAN/AnimeJaNai/Nomos/Real-ESRGAN class): a trained model synthesizes *plausible* detail. Sharper, can hallucinate texture; per-frame stills models can flicker on video; needs backend + weights + VRAM. |

Rule of thumb: traditional = the algorithm only rearranges/blends
what is already there (deterministic, free, weak). AI = a trained
model *invents* the in-between frames / fine detail (stronger,
costs time/VRAM, can invent wrongly).

### Which first? It depends on the model class (not a universal law)

Sources disagree, and both schools are right for their model class:

- **Interpolate first** (Apatero RIFE guide; the "Upscale,
  Interpolate, or Leave It Alone?" decision guide): interpolation
  runs on smaller frames so it is much cheaper; motion is estimated
  from the *original* pixels, not from detail an upscaler invented;
  some interpolation artifacts are softened by the later upscale.
  Trade-off: the upscaler also enlarges those artifacts. This suits
  **per-frame** AI upscalers (SPAN/AnimeJaNai class) — our verified
  set — and is the template's long-standing behaviour, so it stays
  the **default**.
- **Upscale first** (the "Video Upscale (Grade A)" pipeline skill:
  SeedVR2 temporal restore → RIFE → encode): **temporal/video**
  restorers (SeedVR2/BasicVSR++ class, §13/§15) should clean the
  *real* frames first; interpolating first doubles their workload
  (every invented frame gets restored too) and locks interpolation
  smear in as if it were detail. Costlier: interpolation then runs
  at output size.

Working rule shipped with the labels: per-frame AI upscale →
interpolate first is cheaper and safer; temporal/video upscale
models → upscale first; either way, run both orders on the hardest
shot before committing to a long render. No order has been
benchmarked on real footage here (that is an owner-clip bake-off,
V-19); the synthetic live proofs only verify the plumbing.

Tests: 233 green (+10: `STAGE_ORDERS` labels, filter-chain order
both ways + invalid order, drive validation/default/recording,
live both-steps round-trips `640×360@24 → 1280×720@48` in *both*
orders, page markers for the two steps + order select).

Addendum (same day): the Traditional/AI split is also tagged
*inside* the dropdowns via `<optgroup>` headers — "Traditional"
over the FFmpeg/lanczos entries, a line break, then "AI model"
over the learned entries (drive interpolation mode, drive scale,
and the JS-filled model selects via a `fillAI` helper). Values
unchanged; the labels were hint text before, now they are part of
the option slot itself.

Addendum 2 (owner preview pass): three cleanups from live use.
(1) Internal "(RESEARCH §N)" cross-references were leaking into
every model picker label — stripped from all user-facing strings
(runbook labels/numbering guide, drive errors, estimate notes,
probe verdicts) and pinned by a test; they remain only in code
comments/docstrings. (2) Picker option text was too long: options
now show the short value (filename/preset name) with the full
description in the hover title and in a follower line under the
select that updates with the chosen option (`data-desc` +
`wireFollowers`); model detail cards already followed the choice.
(3) Free scratch disk is now auto-detected: the slot measures its
jobs dir (`free_disk_gb_auto` in presets, `free_disk_gb` in drive
info) and prefills the plan-builder field (still overridable).
Also: the slot-token field moved to the header with a plain
explanation, and the page gained a **Video / Picture template**
switcher — two distinct faces on one slot (video: plan builder +
interpolation/encode rows; picture: still-image rows), toggled by
CSS hiding only, so all JS wiring keeps working in both.

Tests: 234 green (+1: no RESEARCH refs in any user-facing label).

Addendum 3 (owner called the switcher cosmetic — fair): the
template toggle only hid rows while the drive-thru still sniffed
the file extension and the plan builder still asked for a Mode.
Now the template IS the mode: Video/Picture buttons set a
`driveTemplate` state that filters the file picker (`accept`),
warns inline + refuses upload of the wrong file kind, and the
plan builder's Mode select is gone (video plans fixed; picture
work goes through the Picture drive-thru or the CLI `image`
command — `/api/image` still exists, its button path retired).
The Picture template also gained the strip-height field for tall
manhwa strips (server already accepted it; the UI never sent it).

Tests: 235 green (+1: picture strip_height recorded on the job).

## 23. VideoProc/Topaz UI study → one control per number, "Best for" guidance

Owner question: why did interpolation have BOTH a slider and a
2×/3×/4× select? Answer: they were tied two-way (follow-up 15's
"multiple choice and/or slider"), which is two controls for one
number — confusing. Studied the two polished apps before deciding:

- **VideoProc Converter AI**: separate top-level tools — "Super
  Resolution" and "Frame Interpolation" are different buttons
  (validates our Video/Picture template split). Upscale = pick AI
  model (Gen Detail/Real Smooth, chosen after an Anime-vs-Reality
  type pick), then ONE discrete scale choice: 1× enhance-only,
  2×/3×/4×, or a target-resolution preset. Their own guidance:
  "2× delivers the best balance between quality and realism; 3×/4×
  estimate more missing pixels → artifacts/over-sharpening risk."
  Interpolation = ONE discrete FPS choice (2×/3×/4×/5× buttons)
  plus toggles (Skip Scene Changes with sensitivity — our scene
  detect is the same idea; Slow Motion is a separate playback
  feature we do not offer). Export = codec/format/quality level,
  no raw bitrate.
- **Topaz Video**: right-hand module toggles — Enhancement
  (model dropdown + output scale), Frame Interpolation (model
  dropdown Apollo/Chronos/Aion + Fast variants, Slow-Mo multiplier
  dropdown 2×/4×/8×/16×), Stabilization. A Presets dropdown up top
  (e.g. "Proteus to 4K", "Proteus + Chronos Fast to 4K60") applies
  a bundle you then tweak — our profiles. Their model docs carry a
  "Best For" table per model (Apollo: slow-mo/general; Chronos:
  linear/general conversion; Aion: high-res/large motion; Fast:
  speed over precision) and the flow is preview-a-segment before
  committing (we have estimate/ETA + model cards instead of a
  rendered preview — honest difference).

Adopted: (1) **one discrete select per parameter** — sliders and
the tie logic removed (scale 1×–4×, interp factor 2×–4×). (2)
**"Best for:" guidance** in every follower description, in their
style: scale 2× = sweet spot / 3×–4× = softer+bigger; interp 2× =
safest, 4× = sports-grade smoothness + artifact risk; interp
mode none/ffmpeg/RVE by cadence/backend; quality tiers by
archive/everyday/preview; stage order by model class (§22).
(3) Profiles intro reframed ("Not sure which options fit your
video? Start with a profile…"). (4) Leftover cross-template
options gated: profiles are template-specific (anime/live-action
vs manga/manhwa), and manga/manhwa content choices are disabled
in the Video template (`gateContentOptions`).

Not copied: proprietary models/credits/cloud (established §15–§18),
slow-motion playback-rate change (different feature from fps
multiplication), rendered previews (no GPU render in this slot).

Tests: 235 green (page test now asserts the sliders are ABSENT and
the Best-for followers/template gates are present).

## 24. VideoProc image-upscaling settings study → Picture template mapping

Owner asked whether VideoProc's *image* settings were researched
(the §23 pass was video-led; image details had only been picked up
incidentally). Dedicated pass now. VideoProc uses the same Super
Resolution tool for photos as video:

1. Add Media (multiple images/files/folders at once — batch).
2. Right-panel Model Settings: GPU picker; **Type: Anime or
   Reality** (algorithm family — Anime for cartoons/comics/games,
   Reality for landscapes/people/photos); **Denoise Level**
   (Anime type only: None/Low/High — Low is the standard for
   anime since noise is often intentional art; High for older
   grainy sources; None when clean); **Scale: 1× Enhance**
   (restore/denoise/sharpen at same size) / 2× / 3× / 4×.
3. Preview single/dual compare.
4. Output: Image Format (JPEG = small, possible artifacts; PNG =
   lossless + transparency), **Image Quality slider** (their
   guides say set 100%), Output Folder; images-only
   "Use High-Quality Engine" toggle (slower).
5. RUN.

Mapping to our Picture template:

| VideoProc image setting | Ours | Status |
|---|---|---|
| Type Anime/Reality | Content type auto/anime/live-action/manga/manhwa (+ profiles) | have (superset) |
| Scale 1×/2×/3×/4× discrete | Scale select 1×–4× with Best-for descs | have; 1× desc now honest: traditional 1× = plain copy (see gap) |
| Denoise Level (Anime) | Model variant choice (conservative vs sharp — detail cards) | partial: no continuous denoise dial; no runbook-verified denoise flag to wire |
| Image Quality slider % | **`image_quality` 1–100** (JPEG qscale mapping, WebP `-quality`; PNG warns lossless-only) | **added this pass** (builder + drive field + CLI `--image-quality` + UI) |
| Format JPEG/PNG guidance | Format select with Best-for follower (PNG/JPG/WebP) | added this pass |
| Batch multi-image | CLI `images` batch (operator path); drive-thru is one file/job | partial (documented gap) |
| 1× Enhance (AI restore, same size) | no verified same-size restore model in the runbook set | gap (honest label, no fake) |
| High-Quality Engine toggle | no verified equivalent flag | gap |
| Preview compare | none (no render in slot) | gap (known, §23) |

Tests: 236 green (+1: quality % mapping JPEG/WebP/PNG-warn/range).

Consolidated index (architecture map, UI↔logic contract, audit
results, resume instructions): `HANDOFF.md` §19.
