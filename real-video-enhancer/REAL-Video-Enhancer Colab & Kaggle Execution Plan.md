# Complete Execution Plan: `TNTwise/REAL-Video-Enhancer-Colab` (Colab & Kaggle `GPU T4 x2`)

**Source Repo:** `TNTwise/REAL-Video-Enhancer-Colab` (`RVEColab.ipynb`, commit `a8feeea`, 290 lines / 11.5 KB, updated Feb 26, 2026)  
**Backend Repo:** `TNTwise/REAL-Video-Enhancer` (default branch cloned live at runtime; `backend/rve-backend.py`)  
**Updated:** December 25, 2026

> **Honesty / Completeness Notice:** `raw.githubusercontent.com` is blocked from direct fetch in this environment, so `RVEColab.ipynb` settings, encoder enums, model lists, and install commands below were verified from indexed GitHub snippets (not a raw line-by-line file dump), and no cells were live-executed against December 2026 Colab/Kaggle images. Every step where upstream branch drift is possible includes a built-in runtime verification guard (see **Section 6: Audit & Unverified Items**).

---

## 1. Platform Decision & Runtime Limits

| Factor | Google Colab (Free) | Kaggle Notebooks (`GPU T4 x2`) |
| :--- | :--- | :--- |
| **Best For** | Clips already in Google Drive, under ~1–2 hrs, tab kept open | Overnight/long renders, dual-clip or split-video batches, unattended commits |
| **GPU** | 1x Tesla T4 (~15 GB usable VRAM; availability-dependent) | 2x Tesla T4 (16 GB each; P100 retired Sept 15, 2026) |
| **CPU / RAM** | ~2 vCPUs, ~12.7 GiB RAM *(3rd-party measured; unguaranteed)* | 4 CPU cores, ~29 GB RAM |
| **Weekly Quota** | Unpublished dynamic quota (multi-day lockouts reported) | ~30 GPU hrs/week (resets Sat 00:00 UTC; visible in UI) |
| **Max Single Run** | Up to 12 hrs (stops if browser tab disconnects) | 12 hrs via **Save & Run All (Commit)** (runs with browser closed) |
| **Interactive Idle Cutoff** | ~30–90 min observed | Official docs conflict: 20 min vs. 60 min (plan for **20 min**) |
| **Persistent Disk** | None on VM (native Drive mount) | 20 GB in `/kaggle/working`; ephemeral `/tmp` (check via `df -h`) |
| **Queue & Policy** | Standard Google account; private in Drive | Phone verification required; free queues can exceed 2,000 at peak; Kaggle ToS (Jun 22, 2025) restricts free notebooks to personal, non-commercial use |

**Warning on Tesla T4 & Hardware Encoders:**
* T4 supports **H.264** (`x264_nvenc` / `h264_nvenc`) and **H.265/HEVC** (`x265_nvenc` / `hevc_nvenc`).
* T4 does **NOT** support hardware AV1 encoding.

---

## 2. Verified `RVEColab.ipynb` Settings, Models & Presets

### 2.1 Encoder Preset Strings (Exact Enums from `RVEColab.ipynb`)
Do **not** confuse raw FFmpeg encoder names (`h264_nvenc`, `hevc_nvenc`) with RVE's `--video_encoder_preset` strings:

| Variable | CLI Flag in `rve-backend.py` | Valid Values (from `RVEColab.ipynb` comments) | Default | Recommendation on T4 |
| :--- | :--- | :--- | :--- | :--- |
| `VIDEO_ENCODER` | `--video_encoder_preset` | `libx264`, `libx265`, `vp9`, `av1`, `prores`, `ffv1`, `x264_vulkan`, `x264_nvenc`, `x265_nvenc` | `"libx264"` | `"x265_nvenc"` or `"x264_nvenc"` if NVENC test passes; else `"libx264"` / `"libx265"` |
| `AUDIO_ENCODER` | `--audio_encoder_preset` | `aac`, `libmp3lame`, `opus`, `copy_audio` | `"copy_audio"` | `"copy_audio"` |
| `SUBTITLE_ENCODER` | `--subtitle_encoder_preset` | `srt`, `ass`, `webvtt`, `copy_subtitle` | `"copy_subtitle"` | `"copy_subtitle"` |
| `SCENE_DETECT_METHOD` | `--scene_detect_method` | `pyscenedetect`, `none` | `"pyscenedetect"` | `"pyscenedetect"` |
| `SCENE_DETECT_SENSATIVITY` *(exact typo in notebook)* | `--scene_detect_threshold` | float (lower = more sensitive) | `3.5` | `3.5` (lower to `2.5–3.0` for subtle anime cuts) |
| `INTERPOLATE_FACTOR` | `--interpolate_factor` | integer (e.g., `2`) | `2` | `2` |
| `BACKEND` | `-b` | `pytorch`, `tensorrt` | `"pytorch"` | `"pytorch"` first (see TensorRT notes below) |

### 2.2 Verified Built-In Model Filenames
All download from `https://github.com/TNTwise/real-video-enhancer-models/releases/download/models/{model}` (or pass a direct HTTP link):

| Type | Use Case | Model Filename | Notes |
| :--- | :--- | :--- | :--- |
| **Interpolate** | General (default) | `rife4.25.pkl` | Balanced baseline |
| **Interpolate** | Speed | `rife4.6.pkl` | Faster |
| **Interpolate** | Smoothness | `rife4.7.pkl` | Smoother transitions |
| **Interpolate** | Live-action (IRL) | `rife4.18.pkl`, `GIMMVFI_RAFT.pth` | Realistic motion |
| **Interpolate** | Animation | `rife4.22.pkl`, `GMFSS.pkl`, `GMFSS_PRO.pkl` | Anime/cartoon motion |
| **Upscale** | Animation 2x (default) | `2x_ModernSpanimationV2.pth` | Fast 2x baseline |
| **Upscale** | Animation 2x (experimental) | `2x_ModernSpanimationV3.pth` | PyTorch-only, experimental |
| **Upscale** | Animation 2x (AnimeJaNai) | `2x_AnimeJaNai_V2_Compact_36k.pth` | Compact anime 2x |
| **Upscale** | Animation 2x (Sharp) | `2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth` | Sharp HD anime 2x |
| **Upscale** | Animation 2x/3x/4x (slow) | `up2x-latest-conservative.pth`, `up3x-latest-conservative.pth`, `up4x-latest-conservative.pth` | PyTorch-only, slow, conservative |
| **Upscale** | Live-action 4x | `4xNomos8k_span_otf_weak.pth` / `_medium.pth` / `_strong.pth` | Weak = HQ input, Medium = Mid, Strong = LQ |
| **Upscale** | Live-action 2x | `2x_BHI_SpanPlusDynamic_Light.pth` | PyTorch-only, experimental, HQ input |

### 2.3 PyTorch vs. TensorRT Backend Rule
* **PyTorch (`BACKEND = "pytorch"`):** Default, minimal extra disk, runs immediately via system Python (`python3 real-video-enhancer/backend/rve-backend.py`). Start here.
* **TensorRT (`BACKEND = "tensorrt"`):** Requires **~16 GB free disk space**, downloads standalone Python 3.12.9 (`cpython-3.12.9+20250317-x86_64-unknown-linux-gnu-install_only.tar.gz`), installs `requirements.txt` with CUDA 12.6 PyTorch wheels into `./python/bin/python3`, and compiles an engine once **per unique video resolution**. Worth it only if batch-processing many clips of the exact same resolution inside a single session.

---

## 3. Plan A: Google Colab (Cloud-to-Cloud via Google Drive)

By default, `RVEColab.ipynb` asks you to upload `input.mp4` into `/content/`, copies the finished `/content/{OUTPUT_FILE}` to `My Drive/RVE/{OUTPUT_FILE}` (**overwriting any existing file of the same name**), and kills the runtime if `KILL_RUNTIME_AFTER_RENDER = True`.

### Step-by-Step Execution
1. **Open `RVEColab.ipynb`** from `TNTwise/REAL-Video-Enhancer-Colab` in Google Colab and switch **Runtime -> Change runtime type -> T4 GPU**.
2. **Upload or place source file in Google Drive** (e.g., `My Drive/RVE_in/input.mp4`).
3. **Configure Cell 1 (`# File Settings`)** — keep all strings inside quotes so Python syntax doesn't break:
   * Set `INPUT_FILE = "input.mp4"` (or `"test_5s.mp4"` for your smoke test first).
   * Set `OUTPUT_FILE = "output.mp4"`.
   * Set `KILL_RUNTIME_AFTER_RENDER = False` for the first run (so the VM does **not** disconnect before you inspect output/logs if copying to Drive fails).
   * Set `VIDEO_ENCODER = "x265_nvenc"` (fallback `"libx264"` if NVENC fails), `AUDIO_ENCODER = "copy_audio"`, `SUBTITLE_ENCODER = "copy_subtitle"`.
   * Set `BACKEND = "pytorch"`.
4. **Skip browser upload** by inserting this cell immediately after `drive.mount('/content/drive')` (never encode directly over Drive FUSE):
   ```python
   !ls -lh "/content/drive/MyDrive/RVE_in/input.mp4"
   !cp "/content/drive/MyDrive/RVE_in/input.mp4" "/content/input.mp4"

   # Recommended 5-second smoke test before committing a full video:
   !ffmpeg -y -i /content/input.mp4 -t 5 -c copy /content/test_5s.mp4
   ```
   *(Point `INPUT_FILE` to `"test_5s.mp4"` first to verify speed, encoder flags, and Drive export; then switch back to `"input.mp4"`.)*
5. **Run all cells** and verify the copied output on Drive before terminating:
   ```python
   !ls -lh "/content/drive/My Drive/RVE/output.mp4"
   !ffprobe -v error -show_entries format=duration,size \
     -show_entries stream=codec_name,width,height,r_frame_rate \
     "/content/drive/My Drive/RVE/output.mp4"
   ```
6. **If Drive copy fails while `KILL_RUNTIME_AFTER_RENDER = True`:** `RVEColab.ipynb` pauses at `input("Press enter to terminate the runtime.")` so you can manually download `/content/{OUTPUT_FILE}` from Colab's left file panel. Once verified, you can safely keep `KILL_RUNTIME_AFTER_RENDER = True` on later unattended Drive runs.

---

## 4. Plan B: Complete Port to Kaggle (`GPU T4 x2`)

### 4.1 One-Time Setup (Before Opening the Notebook)
1. **Verify your phone number** in Kaggle account settings (unlocks GPU + Internet).
2. **Create your `rclone.conf` once on your PC** (only if using Option B for Google Drive pull/push; skip if using `gdown` or Kaggle Datasets):
   ```bash
   # Install rclone on your local machine (or visit https://rclone.org/downloads/)
   rclone config
   # Choose: n (new remote) -> name: gdrive -> storage: drive (Google Drive)
   # Leave client_id/secret blank (or use your own Google Cloud OAuth client for better speed)
   # scope: 1 (full drive access) or 3 (drive.file) -> auto config: y -> sign in in browser
   rclone config file   # prints the path to rclone.conf
   ```
   Open that `rclone.conf` file, copy its full contents, and paste it into a **Kaggle Secret** (Add-ons -> Secrets) named **`RCLONE_CONFIG`**. **Never** paste `rclone.conf` tokens or `kaggle.json` into notebook cells or stdout.
3. **Create a new Private Kaggle notebook**, attach the `RCLONE_CONFIG` secret (toggle checkbox On), and set:
   * **Settings -> Accelerator -> GPU T4 x2**
   * **Settings -> Internet -> On**
   * *(Remember: GPU quota ticks while an interactive session stays open—switch Accelerator back to `None` or close/stop the session when idle.)*

---

### 4.2 Cell 1 — Hardware, Scratch Disk & FFmpeg Preflight
Checks both T4s, real free scratch space (since `/kaggle/working` is capped at 20 GB), and tests whether system `ffmpeg` can run NVENC on Kaggle's current NVIDIA driver.

```python
import os, shutil, subprocess

WORKDIR = "/tmp/rve_work"
os.makedirs(WORKDIR, exist_ok=True)

print("=== GPU CHECK ===")
!nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv

print("\n=== CPU / RAM / DISK ===")
!nproc && free -h | head -2
!df -h /kaggle/working /kaggle/tmp /tmp 2>/dev/null || df -h /kaggle/working /tmp

# Verify free space >= 10 GB for PyTorch mode (raise to 25+ GB for TensorRT or 4K clips)
free_gb = shutil.disk_usage("/tmp").free / (1024 ** 3)
print(f"\n/tmp free space: {free_gb:.1f} GB")
if free_gb < 10:
    print("WARN: Low /tmp space. Large videos or TensorRT may run out of disk.")

print("\n=== SYSTEM FFMPEG NVENC CHECK ===")
if shutil.which("ffmpeg") is None:
    !apt-get -qq update && apt-get -qq install -y ffmpeg

!ffmpeg -version | head -1
!ffmpeg -hide_banner -encoders | grep -E "h264_nvenc|hevc_nvenc" || echo "WARN: System ffmpeg lacks NVENC"

res = subprocess.run(
    ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=24",
     "-c:v", "h264_nvenc", "-f", "null", "-"],
    capture_output=True, text=True
)
SYSTEM_NVENC_OK = (res.returncode == 0)
print("SYSTEM_NVENC_OK:", SYSTEM_NVENC_OK)
if not SYSTEM_NVENC_OK:
    print("NVENC stderr tail:\n", "\n".join(res.stderr.splitlines()[-8:]))
```

---

### 4.3 Cell 2 — Clone RVE, Install Dependencies, FFmpeg Binary & Models
Mirrors `RVEColab.ipynb` while protecting Kaggle's preinstalled CUDA-enabled PyTorch from accidental overwrites. Also optionally downloads TNTwise's prebuilt Linux `ffmpeg` binary into `bin/ffmpeg` and tests NVENC on it too.

```python
import os, re, subprocess, urllib.request

WORKDIR = "/tmp/rve_work"
os.makedirs(WORKDIR, exist_ok=True)
os.chdir(WORKDIR)

# Toggle: "pytorch" (recommended default) or "tensorrt" (needs ~16 GB free disk)
BACKEND = "pytorch"

# Optional: download TNTwise's prebuilt FFmpeg binary (matches RVEColab.ipynb)
DOWNLOAD_RVE_FFMPEG = True

# Select models (set either to "" or "none" to disable)
INTERPOLATE_MODEL = "rife4.25.pkl"
UPSCALE_MODEL     = "2x_ModernSpanimationV2.pth"

# 1. Clone repo & create required folders
!rm -rf real-video-enhancer backend bin
!git clone --depth 1 https://github.com/TNTwise/REAL-Video-Enhancer.git real-video-enhancer
!mkdir -p backend bin real-video-enhancer/models  # 'backend' dir prevents crash on log write

# 2. Inspect backend/requirements.txt directly
REQ_PATH = "real-video-enhancer/backend/requirements.txt"
print("=== backend/requirements.txt ===")
if os.path.exists(REQ_PATH):
    with open(REQ_PATH) as f:
        req_lines = [l.strip() for l in f if l.strip()]
    print("\n".join(req_lines))
else:
    req_lines = []
    print("WARN: backend/requirements.txt not found; check repo layout below:")
    !ls -la real-video-enhancer/ real-video-enhancer/backend/

# 3. Install dependencies safely
if BACKEND.lower() == "pytorch":
    import torch
    print(f"\nPreinstalled torch: {torch.__version__}, CUDA available: {torch.cuda.is_available()}, GPUs: {torch.cuda.device_count()}")
    if req_lines:
        # Filter out torch/torchvision/torchaudio if Kaggle already has working CUDA torch
        if torch.cuda.is_available():
            filtered = [
                l for l in req_lines
                if not re.match(r"^(torch|torchvision|torchaudio)([<>=!~ ]|$)", l, re.I)
            ]
            filtered_path = os.path.join(WORKDIR, "req_no_torch.txt")
            with open(filtered_path, "w") as f:
                f.write("\n".join(filtered) + "\n")
            !pip install -q -r {filtered_path}
        else:
            !pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 -r {REQ_PATH}
    else:
        !pip install -q scenedetect tqdm opencv-python-headless
    PY_BIN = "python3"
elif BACKEND.lower() == "tensorrt":
    # Matches RVEColab.ipynb TensorRT setup (requires ~16 GB free disk space)
    trt_tar = "cpython-3.12.9+20250317-x86_64-unknown-linux-gnu-install_only.tar.gz"
    if not os.path.exists("python/bin/python3"):
        !wget -q https://github.com/astral-sh/python-build-standalone/releases/download/20250317/{trt_tar}
        !tar -xzf {trt_tar} && rm -f {trt_tar}
    !./python/bin/python3 -m pip install -q --extra-index-url https://download.pytorch.org/whl/cu126 -r {REQ_PATH}
    PY_BIN = "./python/bin/python3"
else:
    raise ValueError(f"Unknown BACKEND: {BACKEND}")

# 4. Download TNTwise's prebuilt FFmpeg into bin/ffmpeg (without changing CWD) & smoke-test it
FFMPEG_BIN = "ffmpeg"
if DOWNLOAD_RVE_FFMPEG:
    rve_ff = os.path.join(WORKDIR, "bin", "ffmpeg")
    !wget -q -O "{rve_ff}" https://github.com/TNTwise/real-video-enhancer-models/releases/download/models/ffmpeg
    !chmod +x "{rve_ff}"
    r = subprocess.run(
        [rve_ff, "-y", "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=24",
         "-c:v", "h264_nvenc", "-f", "null", "-"],
        capture_output=True, text=True
    )
    if r.returncode == 0:
        print("RVE bin/ffmpeg NVENC: OK")
        FFMPEG_BIN = rve_ff
    else:
        print("RVE bin/ffmpeg NVENC FAILED (falling back to system ffmpeg if OK):")
        print("\n".join(r.stderr.splitlines()[-5:]))

# 5. Download models
BASE_URL = "https://github.com/TNTwise/real-video-enhancer-models/releases/download/models"
for m in [INTERPOLATE_MODEL, UPSCALE_MODEL]:
    if m and m.lower() != "none":
        url = m if m.startswith("http") else f"{BASE_URL}/{m}"
        dest = os.path.join(WORKDIR, "real-video-enhancer", "models", os.path.basename(url))
        if not os.path.exists(dest):
            print(f"Downloading {os.path.basename(url)}...")
            urllib.request.urlretrieve(url, dest)

# 6. Print full live CLI flags so we can verify every option on today's main branch
print("\n=== rve-backend.py --help ===")
help_proc = subprocess.run(
    [PY_BIN, "real-video-enhancer/backend/rve-backend.py", "--help"],
    capture_output=True, text=True
)
HELP_TEXT = help_proc.stdout + help_proc.stderr
print(HELP_TEXT)
```

---

### 4.4 Cell 3 — Pull Input Video into `/tmp/rve_work` & Inspect Properties
Choose **one** ingestion path:

```python
import os

INPUT_SOURCE = "rclone"  # "gdown", "rclone", or "dataset"
INPUT_PATH = "/tmp/rve_work/input.mp4"

# Option A: link-shared Google Drive file ID
GDRIVE_FILE_ID = "YOUR_DRIVE_FILE_ID"

# Option B: rclone remote path (requires RCLONE_CONFIG Kaggle Secret)
RCLONE_INPUT_REMOTE = "gdrive:RVE_in/input.mp4"
RCLONE_OUTPUT_DIR   = "gdrive:RVE_out"

# Option C: private Kaggle Dataset mounted under /kaggle/input/
DATASET_INPUT_PATH = "/kaggle/input/my-video-dataset/input.mp4"

if INPUT_SOURCE == "gdown":
    !pip install -q gdown
    !gdown --id "{GDRIVE_FILE_ID}" -O "{INPUT_PATH}"
elif INPUT_SOURCE == "rclone":
    from kaggle_secrets import UserSecretsClient
    !which rclone >/dev/null 2>&1 || (curl -s https://rclone.org/install.sh | bash)
    os.makedirs(os.path.expanduser("~/.config/rclone"), exist_ok=True)
    with open(os.path.expanduser("~/.config/rclone/rclone.conf"), "w") as f:
        f.write(UserSecretsClient().get_secret("RCLONE_CONFIG"))
    !rclone copy "{RCLONE_INPUT_REMOTE}" /tmp/rve_work/ --progress
    # Rename downloaded file if not already named input.mp4
    dl_name = os.path.basename(RCLONE_INPUT_REMOTE)
    if dl_name != "input.mp4" and os.path.exists(f"/tmp/rve_work/{dl_name}"):
        os.replace(f"/tmp/rve_work/{dl_name}", INPUT_PATH)
elif INPUT_SOURCE == "dataset":
    !cp "{DATASET_INPUT_PATH}" "{INPUT_PATH}"
else:
    raise ValueError(f"Unknown INPUT_SOURCE: {INPUT_SOURCE}")

!ls -lh "{INPUT_PATH}"
!ffprobe -v error -show_entries format=duration,size \
  -show_entries stream=index,codec_type,codec_name,width,height,r_frame_rate,pix_fmt \
  -of default=noprint_wrappers=1 "{INPUT_PATH}"
```

---

### 4.5 Cell 4 — Run Mode 1: Single-GPU Render (Smoke Test -> Full Run)
Uses exact verified `RVEColab.ipynb` preset strings (`x265_nvenc` / `x264_nvenc` / `libx264`, `copy_audio`, `copy_subtitle`), auto-selects fallback CPU encoder if neither FFmpeg passed NVENC, and checks `--help` before appending optional flags like `--ffmpeg_path` or `--overwrite`.

```python
import os, shlex, subprocess

WORKDIR = "/tmp/rve_work"
os.chdir(WORKDIR)

# --- User Render Settings ---
SMOKE_TEST       = True   # Keep True interactively first; flip False for Save & Run All
INTERPOLATE      = True
INTERPOLATE_FACTOR = 2
SCENE_DETECT_METHOD = "pyscenedetect"  # "pyscenedetect" or "none"
SCENE_DETECT_THRESHOLD = 3.5           # lower = more sensitive
UPSCALE          = True

# Auto-pick encoder based on Cell 1 / Cell 2 NVENC tests
NVENC_READY = SYSTEM_NVENC_OK or (FFMPEG_BIN != "ffmpeg")
VIDEO_ENCODER    = "x265_nvenc" if NVENC_READY else "libx264"
# Valid RVE options: libx264, libx265, vp9, av1, prores, ffv1, x264_vulkan, x264_nvenc, x265_nvenc
AUDIO_ENCODER    = "copy_audio"     # aac, libmp3lame, opus, copy_audio
SUBTITLE_ENCODER = "copy_subtitle"  # srt, ass, webvtt, copy_subtitle

OUTPUT_PATH = f"{WORKDIR}/output.mkv"  # .mkv safely preserves most copied audio/subtitle streams

if SMOKE_TEST:
    src = f"{WORKDIR}/test_5s.mp4"
    dst = f"{WORKDIR}/test_out.mkv"
    !ffmpeg -y -i "{INPUT_PATH}" -t 5 -c copy "{src}"
else:
    src, dst = INPUT_PATH, OUTPUT_PATH

cmd = [
    PY_BIN, f"{WORKDIR}/real-video-enhancer/backend/rve-backend.py",
    "-i", src,
    "-o", dst,
    "-b", BACKEND.lower(),
    "--precision", "auto",
    "--video_encoder_preset", VIDEO_ENCODER,
    "--audio_encoder_preset", AUDIO_ENCODER,
    "--subtitle_encoder_preset", SUBTITLE_ENCODER,
]

if INTERPOLATE and INTERPOLATE_MODEL and INTERPOLATE_MODEL.lower() != "none":
    cmd += [
        "--interpolate_model", f"{WORKDIR}/real-video-enhancer/models/{os.path.basename(INTERPOLATE_MODEL)}",
        "--interpolate_factor", str(INTERPOLATE_FACTOR),
        "--scene_detect_method", SCENE_DETECT_METHOD,
        "--scene_detect_threshold", str(SCENE_DETECT_THRESHOLD),
    ]

if UPSCALE and UPSCALE_MODEL and UPSCALE_MODEL.lower() != "none":
    cmd += ["--upscale_model", f"{WORKDIR}/real-video-enhancer/models/{os.path.basename(UPSCALE_MODEL)}"]

# Only append optional flags if present in live rve-backend.py --help output
if "--ffmpeg_path" in HELP_TEXT and FFMPEG_BIN != "ffmpeg":
    cmd += ["--ffmpeg_path", FFMPEG_BIN]
if "--overwrite" in HELP_TEXT:
    cmd += ["--overwrite"]

print("Executing:", " ".join(shlex.quote(x) for x in cmd))
res = subprocess.run(cmd)
assert res.returncode == 0, f"RVE failed with exit code {res.returncode}"

!ffprobe -v error -show_entries format=duration,size \
  -show_entries stream=codec_name,width,height,r_frame_rate "{dst}"
```

*(Note on `HDR` or `4K`: If `ffprobe` shows 10-bit HDR input or 4K resolution and `--help` lists `--hdr_mode` / `--UHD_mode`, append them explicitly. Also note: RVE outputs `.mkv` cleanly for copied subtitle/audio streams; change to `.mp4` only if your streams are MP4-compatible.)*

---

### 4.6 Cell 4 (Alternative) — Run Mode 2: Use BOTH Tesla T4 GPUs in Parallel
RVE runs single-GPU per process. To utilize both T4 cards (`GPU 0` and `GPU 1`), either enhance **two separate videos** or **split one long video** cleanly at a single keyframe boundary using `-f segment` (video-only, so audio/subtitles stay completely intact and zero frames overlap or drop):

```python
import glob, json, os, shlex, subprocess

WORKDIR = "/tmp/rve_work"
os.chdir(WORKDIR)
SPLIT_DIR = f"{WORKDIR}/split"
os.makedirs(SPLIT_DIR, exist_ok=True)

# 1. Measure duration
dur = float(subprocess.check_output([
    "ffprobe", "-v", "error", "-show_entries", "format=duration",
    "-of", "default=noprint_wrappers=1:nokey=1", INPUT_PATH
]).decode().strip())
half = dur / 2.0
print(f"Duration: {dur:.2f}s -> splitting video-only at nearest keyframe to {half:.2f}s")

# 2. Split VIDEO ONLY into 2 seamless chunks (zero overlap, zero gap)
!rm -f {SPLIT_DIR}/part_*.mkv {SPLIT_DIR}/out_*.mkv
!ffmpeg -y -i "{INPUT_PATH}" -map 0:v:0 -c copy \
  -f segment -segment_times "{half:.3f}" -reset_timestamps 1 \
  "{SPLIT_DIR}/part_%02d.mkv"

parts = sorted(glob.glob(f"{SPLIT_DIR}/part_*.mkv"))
assert len(parts) == 2, f"Expected 2 video segments, got {len(parts)}: {parts}"

def build_rve_cmd(src_path, dst_path):
    c = [
        PY_BIN, f"{WORKDIR}/real-video-enhancer/backend/rve-backend.py",
        "-i", src_path, "-o", dst_path,
        "-b", BACKEND.lower(), "--precision", "auto",
        "--video_encoder_preset", VIDEO_ENCODER,
        "--audio_encoder_preset", "copy_audio",
        "--subtitle_encoder_preset", "copy_subtitle",
    ]
    if INTERPOLATE and INTERPOLATE_MODEL and INTERPOLATE_MODEL.lower() != "none":
        c += [
            "--interpolate_model", f"{WORKDIR}/real-video-enhancer/models/{os.path.basename(INTERPOLATE_MODEL)}",
            "--interpolate_factor", str(INTERPOLATE_FACTOR),
            "--scene_detect_method", SCENE_DETECT_METHOD,
            "--scene_detect_threshold", str(SCENE_DETECT_THRESHOLD),
        ]
    if UPSCALE and UPSCALE_MODEL and UPSCALE_MODEL.lower() != "none":
        c += ["--upscale_model", f"{WORKDIR}/real-video-enhancer/models/{os.path.basename(UPSCALE_MODEL)}"]
    if "--ffmpeg_path" in HELP_TEXT and FFMPEG_BIN != "ffmpeg":
        c += ["--ffmpeg_path", FFMPEG_BIN]
    if "--overwrite" in HELP_TEXT:
        c += ["--overwrite"]
    return c

# 3. Launch GPU 0 and GPU 1 concurrently (log separately so outputs don't interleave)
out_parts = [f"{SPLIT_DIR}/out_00.mkv", f"{SPLIT_DIR}/out_01.mkv"]
procs, log_files = [], []
for gpu_id, (src_p, dst_p) in enumerate(zip(parts, out_parts)):
    env = {**os.environ, "CUDA_VISIBLE_DEVICES": str(gpu_id)}
    lf = open(f"{SPLIT_DIR}/gpu_{gpu_id}.log", "w")
    log_files.append(lf)
    cmd = build_rve_cmd(src_p, dst_p)
    print(f"[GPU {gpu_id}] Starting:", " ".join(shlex.quote(x) for x in cmd))
    procs.append(subprocess.Popen(cmd, env=env, stdout=lf, stderr=subprocess.STDOUT))

codes = [p.wait() for p in procs]
for lf in log_files:
    lf.close()

for gpu_id, rc in enumerate(codes):
    print(f"\n=== GPU {gpu_id} exit={rc} (last 10 log lines) ===")
    !tail -n 10 {SPLIT_DIR}/gpu_{gpu_id}.log
assert all(rc == 0 for rc in codes), f"One or both GPU workers failed: {codes}"

# 4. Verify matching stream specs before lossless concat
def stream_sig(path):
    raw = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,pix_fmt,r_frame_rate",
        "-of", "json", path
    ]).decode()
    return json.loads(raw)["streams"][0]

s0, s1 = stream_sig(out_parts[0]), stream_sig(out_parts[1])
assert s0 == s1, f"Stream mismatch before concat: {s0} vs {s1}"

# 5. Concat enhanced video halves + remux original audio & subtitles cleanly
concat_list = f"{SPLIT_DIR}/concat.txt"
with open(concat_list, "w") as f:
    for p in out_parts:
        f.write(f"file '{p}'\n")

MERGED_VIDEO = f"{SPLIT_DIR}/merged_video.mkv"
FINAL_OUTPUT = f"{WORKDIR}/output.mkv"
!ffmpeg -y -f concat -safe 0 -i "{concat_list}" -c copy "{MERGED_VIDEO}"
!ffmpeg -y -i "{MERGED_VIDEO}" -i "{INPUT_PATH}" \
  -map 0:v:0 -map "1:a?" -map "1:s?" -c copy "{FINAL_OUTPUT}"

!ffprobe -v error -show_entries format=duration,size \
  -show_entries stream=codec_type,codec_name,width,height,r_frame_rate "{FINAL_OUTPUT}"
```

*Tip: Always clean up `part_*.mkv` and `merged_video.mkv` before pushing out if `/tmp` gets tight.*

---

### 4.7 Cell 5 — Push Output Out, Clean Up & Run Unattended
```python
import os, shutil

FINAL_FILE = "/tmp/rve_work/output.mkv"  # or test_out.mkv during smoke test
assert os.path.exists(FINAL_FILE), f"Missing output file: {FINAL_FILE}"
size_gb = os.path.getsize(FINAL_FILE) / (1024 ** 3)
print(f"Final file size: {size_gb:.2f} GB")

if INPUT_SOURCE == "rclone":
    !rclone copy "{FINAL_FILE}" "{RCLONE_OUTPUT_DIR}/" --progress
    !rclone lsl "{RCLONE_OUTPUT_DIR}/{os.path.basename(FINAL_FILE)}"
elif size_gb < 19.0:
    os.makedirs("/kaggle/working", exist_ok=True)
    shutil.copy(FINAL_FILE, f"/kaggle/working/{os.path.basename(FINAL_FILE)}")
    !ls -lh /kaggle/working/
else:
    raise RuntimeError(
        f"Output is {size_gb:.2f} GB (exceeds safe Kaggle 20 GB /kaggle/working cap). "
        "Configure rclone Secret and push directly to Google Drive or S3/B2 instead."
    )
```

**Going unattended:**
1. Verify one **interactive** 5-second smoke test passed end-to-end (including output upload to Drive or `/kaggle/working`).
2. Change `SMOKE_TEST = False`.
3. Click **Save Version -> Save & Run All (Commit)**.
4. Close your browser—check progress later in **Active Events** (up to 12 hours max in a fresh batch container; interactive idle timeout does **not** kill commits).
5. When finished working in the editor tab, switch **Accelerator -> None** so you stop burning weekly GPU hours while idle.

---

## 5. Failure-Mode Troubleshooting Table

| Symptom | Root Cause | Fix |
| :--- | :--- | :--- |
| Crash writing to `backend/...` log | Missing `backend` directory in current working dir | Ensure `os.makedirs("backend", exist_ok=True)` runs in `WORKDIR` before invoking `rve-backend.py` |
| `unrecognized arguments: ...` | Upstream `main` branch renamed or removed a CLI flag | Inspect the printed `rve-backend.py --help` output from Cell 2 and update the flag list |
| `Cannot load libnvidia-encode.so.1` or `minimum required Nvidia driver` | Prebuilt/bundled FFmpeg requires newer NVIDIA driver (570+/610+) than container provides | Let Cell 4 auto-fallback to `libx264` / `libx265`, or run `apt-get install -y --reinstall ffmpeg` |
| `Stream mismatch before concat` (dual-GPU mode) | One half output slightly different fps/pix_fmt/resolution | Inspect `gpu_0.log` & `gpu_1.log`; verify identical models/factor and container settings |
| Job dies at ~20 min while watching tab | Interactive idle timeout (docs conflict: 20 vs. 60 min) | Use **Save & Run All (Commit)** for full renders |
| Disk full / out-of-space crash | Writing repo, models, or intermediates into 20 GB `/kaggle/working` | Keep all work inside `/tmp/rve_work`; free intermediate files before remux if needed |
| TensorRT fails or stalls | Needs ~16 GB free disk + slow per-resolution compile + 8 GB+ VRAM | Stick to `BACKEND = "pytorch"` on T4 |
| Audio/subtitle lost in `.mp4` | Copied subtitle/audio codec incompatible with MP4 container | Keep `.mkv` output (as configured above) |
| Kaggle GPU session rejected at startup | Phone unverified or peak queue saturation (>2,000 reported Dec 2026) | Verify phone in Settings; retry off-peak or fall back to Plan A (Colab) |

---

## 6. Audit & Still-Unverified Items (Verify Live on First Run)

| Item | Status | How This Plan Guards Against It |
| :--- | :--- | :--- |
| `RVEColab.ipynb` raw full file (290 lines) | `raw.githubusercontent.com` blocked; verified ~80% via indexed snippets (`VIDEO_ENCODER`, `AUDIO_ENCODER`, `SUBTITLE_ENCODER`, model list, `bin/ffmpeg`, TensorRT Python 3.12.9, `Drive` copy/disconnect logic) | Verified exact strings included; PyTorch-mode `requirements.txt` exact line wasn't indexed separately |
| Current live `rve-backend.py` CLI flags (`--ffmpeg_path`, `--overwrite`, `--UHD_mode`, `--hdr_mode`, exact preset strings) | Main branch is cloned live (`--depth 1`); flags could drift | Cell 2 prints full `rve-backend.py --help`; Cell 4 checks `HELP_TEXT` before adding optional flags |
| `backend/requirements.txt` compatibility with Dec 2026 Kaggle Python/PyTorch/CUDA | Not live-executed here | Cell 2 prints `requirements.txt` and preserves Kaggle's preinstalled CUDA `torch` if working |
| Kaggle container NVENC (`h264_nvenc` / `hevc_nvenc`) & TNTwise `bin/ffmpeg` driver match | Not live-executed here | Both Cell 1 and Cell 2 run a 3-second synthetic NVENC test and auto-fallback to `libx264` |
| Kaggle `/tmp` exact free space & interactive idle cutoff | `/tmp` ~57 GB is a single Reddit report (Dec 12, 2026); docs conflict on 20 vs. 60 min idle | Cell 1 runs live `df -h` and checks `shutil.disk_usage("/tmp")`; plan around 20 min interactive timeout |