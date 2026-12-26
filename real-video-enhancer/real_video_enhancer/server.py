"""Integration slot: a Translator-shaped HTTP plan builder (port 5011).

Standalone process on ``127.0.0.1:5011`` by default — the next port in
this repo's slot sequence after the Translator (5002) and the redraw
slot (5010). ``--config`` reads the ``slot`` block from
``config.example.json`` (flag > file > default). The contract mirrors
``redraw_harness.server`` / ``manga-translator``:

* ``GET /api/extra/version`` → instant health, no backend probing:
  ``{"result":"RealVideoEnhancer","version":"…","slot":"video-enhancer"}``
* ``GET /api/presets`` → every enum the UI (and callers) offer: RVE
  presets, model filenames, the preset→FFmpeg-encoder mapping, plus
  ``*_labeled`` twins (exact value + human label decoding the
  speed/quality/scale/version numbers) and ``numbering_guide``.
* ``POST /api/lint`` — JSON render plan → ``{findings, errors, warnings}``
  (the same linter as the CLI; HTTP 200 with findings, 400 only for a
  malformed body).
* ``POST /api/build`` — ``{plan, input, output, workdir?, help_text?,
  ffmpeg_path?, overwrite?}`` → ``{argv, command, warnings}`` for the
  upstream ``rve-backend.py``. A plan that fails lint → 400 with the
  findings attached.
* ``POST /api/encode`` — ``{plan?, input, output, video_encoder?,
  audio_encoder?, subtitle_encoder?, scale?, nvenc_ok?}`` →
  ``{argv, command, preset, ffmpeg_encoder, warnings}`` for the plain
  FFmpeg template.
* ``POST /api/image`` — ``{input, output, scale?, strip_height?,
  overlap?, input_height?, upscale_command?}`` → the still-image
  (manga/manhwa) upscale command sequence (lanczos or caller template,
  tall-strip slicing included). These four ``POST``s above execute
  nothing: they are plan/command builders for a browser or extension
  caller.
* **Drive-thru** (``drive.py``): ``POST /api/jobs`` (multipart upload:
  file + validated enum fields only — never a command string) →
  queued job; ``GET /api/jobs?id=`` → progress/state;
  ``GET /api/jobs/file?id=&name=`` → processed file;
  ``DELETE /api/jobs?id=`` → cancel + cleanup;
  ``GET /api/drive/info`` → what the host can actually run (ffmpeg,
  NVENC probe, minterpolate availability, operator RVE backend /
  upscaler). Video jobs accept ``interpolate_mode``
  (none|ffmpeg-minterpolate|rve-model). One concurrent job.
* ``GET /`` → the plan-builder + drive-thru page, no external assets.
* **CORS on every response** (origin echoed, methods ``GET, POST,
  OPTIONS``, headers ``Content-Type, X-Video-Enhancer-Token,
  Authorization``); ``OPTIONS`` → 204 so ``chrome-extension://``
  origins can call directly.
* **Optional auth**: with ``token`` set, every ``/api/*`` request
  requires ``X-Video-Enhancer-Token: <secret>`` (or ``?token=``) → 401.
* Errors are JSON: ``{"error": "…"}`` — 400 bad request, 401 auth,
  404 route, 405 method, 413 oversize, 500 internal.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import encode as enc
from . import image_upscale as img
from . import lint as lint_mod
from . import model_probe
from . import runbook
from .drive import (
    DriveThru,
    MultipartError,
    UploadTooLarge,
    new_job_id,
    parse_multipart,
)
from .config import ConfigError, load_slot_defaults

__all__ = ["VideoEnhancerSlot", "main", "VERSION", "SLOT_NAME", "UI_HTML"]

VERSION = "0.1.0"
SLOT_NAME = "video-enhancer"
MAX_BODY_BYTES = 1 * 1024 * 1024  # 1 MB JSON cap → 413

_CORS_HEADERS = {
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers":
        "Content-Type, X-Video-Enhancer-Token, Authorization",
    "Access-Control-Max-Age": "600",
}

_PLAN_FIELDS = (
    "mode", "content_type", "quality",
    "backend", "video_encoder", "audio_encoder", "subtitle_encoder",
    "interpolate_model", "interpolate_factor", "upscale_model",
    "scene_detect_method", "scene_detect_threshold",
    "output_container", "free_disk_gb", "output_size_gb", "is_4k",
    "two_gpu", "expected_parts", "nvenc_ok",
    "strip_height", "overlap", "upscale_command", "model_sha256",
    "input_width", "input_height",
)

UI_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>REAL-Video-Enhancer — plan builder (port 5011)</title>
<style>
 body{font-family:system-ui,sans-serif;background:#18181b;color:#e4e4e7;margin:0}
 header{padding:14px 18px;border-bottom:1px solid #3f3f46}
 h1{font-size:17px;margin:0;color:#a3e635}
 main{display:grid;grid-template-columns:340px 1fr;gap:16px;padding:16px}
 @media(max-width:800px){main{grid-template-columns:1fr}}
 .card{background:#27272a;border:1px solid #3f3f46;border-radius:10px;padding:14px}
 label{display:block;font-size:12px;color:#a1a1aa;margin:10px 0 4px}
 select,input,textarea{width:100%;box-sizing:border-box;background:#18181b;color:#e4e4e7;
   border:1px solid #52525b;border-radius:6px;padding:7px}
 button{background:#a3e635;color:#18181b;border:0;border-radius:6px;padding:8px 12px;
   margin:12px 8px 0 0;font-weight:600;cursor:pointer}
 button.secondary{background:#3f3f46;color:#e4e4e7}
 pre{white-space:pre-wrap;word-break:break-word;background:#09090b;border:1px solid #3f3f46;
   border-radius:8px;padding:10px;min-height:120px;font-size:12px}
 .err{color:#f87171}.ok{color:#a3e635}
 .hint{font-size:11px;color:#71717a;margin-top:2px}
 details{margin-top:14px;font-size:12px;color:#a1a1aa}
 summary{cursor:pointer;color:#e4e4e7;font-size:12px}
 #numberingGuide div{margin-top:6px;line-height:1.45}
</style></head><body>
<header><h1>REAL-Video-Enhancer — plan builder</h1>
<div style="font-size:12px;color:#a1a1aa">Lint a render plan, then build the
rve-backend.py command or the plain FFmpeg encode command (the plan
builder itself renders nothing). The drive-thru section below does
process uploads on this slot's host (see PLAN.md §10).</div>
<div style="margin-top:8px;max-width:340px">
 <label>Slot token (optional — only needed if the slot operator started this slot with --token; leave blank otherwise)</label>
 <input id="token" type="password" placeholder="optional">
</div>
<div style="margin-top:10px">
 <button id="tplVideoBtn" type="button">Video template</button>
 <button id="tplImageBtn" class="secondary" type="button">Picture template</button>
 <span id="tplHint" style="font-size:12px;color:#a1a1aa">Video template: plan builder + drive-thru with interpolation, upscaling and encoding.</span>
</div></header>
<main>
 <section class="card tpl-video-only">
  <div class="hint">Plan builder = video plans (the template IS the mode now — no mode picker). Pictures: use the Picture template drive-thru below, or the CLI <span style="font-family:monospace">image</span> command.</div>
  <label>Content type (chooses the model family: anime ≠ live-action ≠ manga/manhwa stills)</label>
  <select id="content_type"></select>
  <label>Output quality (auto CRF/CQ per encoder — there is no bitrate to set)</label>
  <select id="quality"></select>
  <label>Backend</label><select id="backend"></select>
  <label>Video encoder preset (RVE string, not an FFmpeg name; 264/265 = codec generation, not quality)</label>
  <select id="video_encoder"></select>
  <div class="hint">Preset = codec + speed class (NVENC/Vulkan = GPU-fast; av1 = slowest CPU). Quality dials live in the FFmpeg template (-crf 18, -preset medium/p4) — see numbering guide below.</div>
  <label>Audio encoder preset</label><select id="audio_encoder"></select>
  <label>Subtitle encoder preset</label><select id="subtitle_encoder"></select>
  <label>Interpolate model (RVE path; numbers are model versions, not the factor)</label><select id="interpolate_model"></select>
  <div id="interpModelDesc" class="hint">Pick a model to see what it excels at, its limits, and its direct download link.</div>
  <label>Interpolate factor (frame-rate multiplier: 2 → 24fps becomes 48fps, 3 → 72, 4 → 96)</label><input id="interpolate_factor" type="number" value="2" min="1">
  <label>Upscale model (leading 2x/3x/4x = magnification/size, not a quality score)</label><select id="upscale_model"></select>
  <div id="upscaleModelDesc" class="hint">Pick a model to see what it excels at, its limits, and its direct download link.</div>
  <label>Scene detect method</label><select id="scene_detect_method"></select>
  <label>Scene detect threshold (lower = more sensitive cut detection; default 3.5)</label><input id="scene_detect_threshold" type="number" step="0.1" value="3.5">
  <label>Output container</label><select id="output_container">
    <option>mkv</option><option>mp4</option></select>
  <label>Free disk GB for scratch (auto-detected from this slot — override only if your render disk differs)</label><input id="free_disk_gb" type="number" step="1" min="0" placeholder="auto">
  <label>Input path (as the notebook sees it)</label>
  <input id="input" value="/tmp/rve_work/input.mp4">
  <label>Output path</label><input id="output" value="/tmp/rve_work/output.mkv">
  <div>
    <button id="lintBtn">Lint plan</button>
    <button id="buildBtn" class="secondary">Build RVE command</button>
    <button id="encodeBtn" class="secondary">Build FFmpeg command</button>
  </div>
  <details><summary>How to read the numbers (speed / quality / scale / versions)</summary>
  <div id="numberingGuide">loading numbering guide from /api/presets…</div></details>
 </section>
 <section class="card tpl-video-only"><label>Result</label><pre id="out">Pick options and press Lint plan.</pre></section>
</main>
<section class="card" style="margin:0 16px 16px">
 <h2 style="font-size:15px;margin:0 0 4px;color:#a3e635">Drive-thru: upload → process → download</h2>
 <div id="driveInfo" style="font-size:12px;color:#a1a1aa">checking backend…</div>
 <div style="margin-top:6px">
  <span style="font-size:12px;color:#a1a1aa">Not sure which options fit your video? Start with a profile — one click sets content + model + quality together (tweak anything after):</span>
  <span class="tpl-video-only"><button class="secondary" data-profile="anime" type="button">Anime polish</button>
  <button class="secondary" data-profile="live-action" type="button">Live-action restore</button></span>
  <span class="tpl-image-only" style="display:none"><button class="secondary" data-profile="manga" type="button">Manga stills</button>
  <button class="secondary" data-profile="manhwa" type="button">Manhwa strips</button></span>
  <button class="secondary" data-profile="balanced" type="button">Balanced default</button>
 </div>
 <div class="tpl-video-only">
 <label>Stage order (which step runs first when both steps are on)</label><select id="driveStageOrder" data-descout="driveStageOrderDesc">
   <option value="interpolate_first" selected data-desc="Step 1 interpolate → Step 2 upscale (default: cheaper, motion from original pixels). Best for: per-frame AI upscalers (SPAN/AnimeJaNai class).">interpolate first (default)</option>
   <option value="upscale_first" data-desc="Step 1 upscale → Step 2 interpolate (sharper frames feed motion estimation; costlier; FFmpeg template path). Best for: temporal/video restorers that should clean real frames first.">upscale first</option></select>
 <div id="driveStageOrderDesc" class="hint">Step 1 interpolate → Step 2 upscale (default: cheaper, motion from original pixels). Best for: per-frame AI upscalers (SPAN/AnimeJaNai class).</div>
 </div>
 <label>File (video: mp4/mkv/mov/webm/avi/m4v · image: png/jpg/webp/bmp)</label>
 <input id="driveFile" type="file">
 <div id="driveFileHint" style="font-size:12px;color:#f87171"></div>
 <div class="tpl-video-only">
 <h3 style="font-size:14px;margin:14px 0 4px;color:#a3e635">Step 1 — Frame interpolation (new frames in between)</h3>
 <div class="hint">Traditional = FFmpeg minterpolate: motion-compensated blending on CPU, no learned model (NOT RIFE). AI = RIFE/GMFSS learned-flow model via the RVE backend (picked in the plan-builder select above).</div>
 <label>Frame interpolation (video only)</label><select id="driveInterpMode" data-descout="driveInterpModeDesc">
   <option value="none" data-desc="none — keep the input frame rate. Best for: anime on twos/threes, or when you want the original cadence untouched.">none</option>
   <optgroup label="Traditional">
   <option value="ffmpeg" data-desc="ffmpeg minterpolate — CPU motion-compensated ×factor, no learned model (works on any ffmpeg host; NOT RIFE). Best for: a quick ×2 without a GPU backend.">ffmpeg minterpolate</option>
   </optgroup>
   <optgroup label="AI model">
   <option value="rve" data-desc="RVE model (RIFE/GMFSS/GIMMVFI from the plan-builder select) — needs an RVE backend on this slot, see backend line. Best for: best motion quality on anime/fast motion when a backend exists.">RVE model (RIFE/GMFSS)</option>
   </optgroup></select>
 <div id="driveInterpModeDesc" class="hint">none — keep the input frame rate. Best for: anime on twos/threes, or when you want the original cadence untouched.</div>
 <label>Interpolation factor (frame-rate multiplier: 2× turns 24fps into 48fps, 3× → 72, 4× → 96)</label><select id="driveInterpFactor" data-descout="driveInterpFactorDesc">
   <option value="2" selected data-desc="2× — e.g. 24→48fps or 30→60fps. Best for: most videos; fewest invented frames, lowest artifact risk.">2×</option>
   <option value="3" data-desc="3× — e.g. 24→72fps. Best for: noticeably smoother playback when 2× still stutters; more invented frames — check fast motion.">3×</option>
   <option value="4" data-desc="4× — e.g. 24→96fps. Best for: sports/gaming-grade smoothness or slow-motion prep; slowest, highest artifact risk.">4×</option></select>
 <div id="driveInterpFactorDesc" class="hint">2× — e.g. 24→48fps or 30→60fps. Best for: most videos; fewest invented frames, lowest artifact risk.</div>
 </div>
 <h3 style="font-size:14px;margin:14px 0 4px;color:#a3e635">Step 2 — Upscaling (bigger / sharper pixels)</h3>
 <div class="hint">Traditional = lanczos resampling: bigger pixels, no new detail invented. AI = learned SR model below: plausible detail synthesized by a trained model (needs a configured backend).</div>
 <label>Scale (upscale magnification: 2× = double width/height; bigger = slower + larger file, not automatically better)</label><select id="driveScale" data-descout="driveScaleDesc">
   <optgroup label="Traditional — lanczos resampling (bigger pixels, no new detail invented)">
   <option value="1" data-desc="1× — no size change. Best for: interpolation-only jobs (video). For pictures this copies as-is — pick 2×+ for the traditional path, or a learned model (its own magnification applies).">1×</option><option value="2" selected data-desc="2× — double width/height (e.g. 720p→1080p). Best for: most upscales — best quality/realism balance.">2×</option><option value="3" data-desc="3× — triple width/height (e.g. 480p→1440p). Best for: small/old sources; expect softer results and bigger files than 2×.">3×</option><option value="4" data-desc="4× — quadruple width/height (e.g. 480p→1080p+). Best for: tiny sources to large screens; slowest, largest files, most invented detail.">4×</option>
   </optgroup></select>
 <div id="driveScaleDesc" class="hint">2× — double width/height (e.g. 720p→1080p). Best for: most upscales — best quality/realism balance.</div>
 <label>Content type (anime/live-action/manga/manhwa — auto-suggests the model family below)</label><select id="driveContent" data-descout="driveContentDesc">
   <option value="auto" data-desc="auto — general defaults">auto</option>
   <option value="anime" data-desc="anime — cel animation (GMFSS/RIFE-4.22 + AnimeJaNai/ModernSpanimation)">anime</option>
   <option value="live-action" data-desc="live-action — real footage (RIFE-4.18/GIMMVFI + Nomos/BHI)">live-action</option>
   <option value="manga" data-desc="manga — B&W pages, stills (sharp line-art models)">manga</option>
   <option value="manhwa" data-desc="manhwa — colour webtoon strips, stills (slice with strip_height)">manhwa</option></select>
 <div id="driveContentDesc" class="hint">auto — general defaults</div>
 <label>Learned upscale model (specific model for this content; needs a configured backend/upscaler on this slot — see backend line)</label>
 <select id="driveUpscaleModel"></select>
 <div id="driveModelHint" style="font-size:12px;color:#a1a1aa">KoboldCpp-style pick-and-load: when a backend is configured on this slot, picking a model loads it by name at job start (the backend fetches the weights then — no upload needed). Without a backend, learned picks are greyed out below; the FFmpeg paths still run.</div>
 <div id="driveModelDesc" style="font-size:12px;color:#a1a1aa;margin-top:4px">Pick a model to see what it excels at, its limits, and its direct download link.</div>
 <label>Model source (default: open-source runbook models above)</label><select id="driveModelSource" data-descout="driveModelSourceDesc">
   <option value="open_source" selected data-desc="Open-source / runbook model (default) — licence-clean weights this workflow can run">open-source / runbook model (default)</option>
   <option value="custom_file" data-desc="My own model file — check compatibility first (upload a file below)">my own model file (check first)</option></select>
 <div id="driveModelSourceDesc" class="hint">Open-source / runbook model (default) — licence-clean weights this workflow can run</div>
 <div id="byoModel" style="display:none;border:1px dashed #52525b;border-radius:6px;padding:10px;margin-top:6px">
  <label>Pick a model file to check (.pth/.pt/.onnx/.safetensors/ncnn .param+.bin; proprietary app files like Topaz .tz or TensorRT .engine will be reported incompatible)</label>
  <input id="modelFile" type="file">
  <div><button id="modelProbeBtn" class="secondary">Check model file</button></div>
  <pre id="modelProbeOut" style="font-size:12px;white-space:pre-wrap">No file checked yet. The check reads headers only — the file is never executed, never stored, and is discarded after probing. Only upload files you have the legal right to use.</pre>
  <div style="font-size:12px;color:#a1a1aa;margin-top:4px">Offline own-file path: if the check says compatible, keep that file on this host (e.g. your Colab Drive folder) and point your configured backend / operator upscaler command at it — that is how your own model runs, fully offline from the slot's side.</div>
 </div>
 <div class="tpl-video-only">
 <label>Output quality (auto CRF/CQ per encoder, e.g. AV1 high = CRF 18 — no bitrate to set)</label><select id="driveQuality" data-descout="driveQualityDesc">
   <option value="high" data-desc="high — lowest CRF/CQ + slowest preset (biggest, slowest). Best for: final/archive copies.">high</option>
   <option value="balanced" selected data-desc="balanced — template defaults (CRF 18 · NVENC p4/CQ 19). Best for: everyday use.">balanced</option>
   <option value="compact" data-desc="compact — higher CRF/CQ + faster preset (smaller, faster). Best for: previews and sharing small files.">compact</option></select>
 <div id="driveQualityDesc" class="hint">balanced — template defaults (CRF 18 · NVENC p4/CQ 19). Best for: everyday use.</div>
 <label>Video/audio/subtitle presets (same labelled selects as the plan builder above)</label>
 <div class="hint">Your picks above are reused for drive-thru video jobs.</div>
 </div>
 <div class="tpl-image-only" style="display:none">
 <label>Image output format (image uploads)</label><select id="driveFormat" data-descout="driveFormatDesc">
   <option data-desc="PNG — lossless, biggest files, keeps transparency. Best for: manga pages and art masters.">png</option>
   <option data-desc="WebP — modern format, small files at good quality (lossless unless Image quality below 100 is set). Best for: webtoons and web delivery.">webp</option>
   <option data-desc="JPEG — smallest, most compatible, no transparency, artifacts at low quality. Best for: photos and sharing.">jpg</option></select>
 <div id="driveFormatDesc" class="hint">PNG — lossless, biggest files, keeps transparency. Best for: manga pages and art masters.</div>
 <label>Image quality % (JPEG/WebP only, 1-100 like VideoProc's Image Quality slider; blank = template default, PNG is lossless)</label><input id="driveImageQuality" type="number" min="1" max="100" placeholder="default">
 <label>Strip height px (tall manhwa strips: slice into bands and stitch back; blank = whole image at once)</label><input id="driveStripHeight" type="number" min="0" placeholder="auto (no slicing)">
 </div>
 <div><button id="driveBtn">Upload &amp; process</button></div>
 <label>Progress</label>
 <progress id="driveProg" value="0" max="100" style="width:100%"></progress>
 <div id="driveStatus" style="font-size:13px;margin-top:6px">Nothing uploaded yet.</div>
 <div id="driveEstimate" style="font-size:12px;color:#a1a1aa;margin-top:4px"></div>
 <a id="driveDl" href="#" style="display:none;margin-top:8px;color:#a3e635;font-weight:600"></a>
 <div style="font-size:12px;color:#a1a1aa;margin-top:8px">Processing runs on the
 machine hosting this slot (ffmpeg template, or its configured RVE backend /
 upscaler). Uploads choose presets only — never commands. One job at a time.</div>
</section>
<script>
const $=id=>document.getElementById(id);
function fill(id, values, current){
  const el=$(id); el.innerHTML="";
  for(const v of values){
    const isObj=v&&typeof v==="object";
    const val=isObj?v.value:v;
    const o=document.createElement("option");
    o.value=(val==="null"||val===null)?"none":val;
    o.textContent=String(val);
    if(isObj&&v.label)o.title=v.label;
    if(val===current)o.selected=true;
    el.append(o);}
}
// Learned-model selects: "none" on top, then every model under an
// "AI model" tag header so the Traditional/AI split (§22) is visible
// inside the dropdown itself, not just in the hint text above it.
function fillAI(id, noneLabel, models, current){
  const el=$(id); el.innerHTML="";
  const o0=document.createElement("option");
  o0.value="none"; o0.textContent=noneLabel;
  if(current==="none")o0.selected=true;
  el.append(o0);
  const g=document.createElement("optgroup");
  g.label="AI model — learned weights (needs a configured backend)";
  for(const v of (models||[])){
    const isObj=v&&typeof v==="object";
    const val=isObj?v.value:v;
    const o=document.createElement("option");
    o.value=(val==="null"||val===null)?"none":val;
    o.textContent=String(val);
    if(isObj&&v.label)o.title=v.label;
    if(val===current)o.selected=true;
    g.append(o);}
  el.append(g);
}
// Short option text, description follows the choice: a select with
// data-descout shows the selected option's data-desc in the div
// below it (updates on change, including profile-button picks,
// which dispatch change via setSel/setVal).
function wireFollowers(){
  document.querySelectorAll("select[data-descout]").forEach(sel=>{
    const out=document.getElementById(sel.dataset.descout);
    if(!out)return;
    const upd=()=>{const o=sel.options[sel.selectedIndex];
      out.textContent=o?(o.getAttribute("data-desc")||o.textContent):"";};
    sel.addEventListener("change",upd); upd();
  });
}
// Two distinct templates on one slot: Video (plan builder +
// interpolation/encoding drive rows) vs Picture (still-image
// drive rows). The template IS the mode: it filters the file
// picker, gates uploads by file type, and the plan builder is
// video-only. Hidden rows stay in the DOM, so drive submits and
// profile picks keep working in either template.
let driveTemplate="video";
function setTemplate(t){
  const video=t==="video";
  driveTemplate=video?"video":"image";
  document.querySelectorAll(".tpl-video-only").forEach(el=>{el.style.display=video?"":"none";});
  document.querySelectorAll(".tpl-image-only").forEach(el=>{el.style.display=video?"none":"";});
  const vb=document.getElementById("tplVideoBtn"),
        ib=document.getElementById("tplImageBtn"),
        hint=document.getElementById("tplHint"),
        fi=document.getElementById("driveFile");
  if(vb)vb.className=video?"":"secondary";
  if(ib)ib.className=video?"secondary":"";
  if(hint)hint.textContent=video?
    "Video template: plan builder + drive-thru with interpolation, upscaling and encoding.":
    "Picture template: still-image upscaling (manga/manhwa) — upload a picture, get it back bigger/sharper.";
  if(fi)fi.accept=video?".mp4,.mkv,.mov,.webm,.avi,.m4v,video/*":".png,.jpg,.jpeg,.webp,.bmp,image/*";
  checkDriveFileType();
  gateContentOptions();
}
// Wrong-kind file for the active template → inline warning (and the
// upload handler refuses). The server still infers kind from the
// extension as a backstop; the template gate catches it earlier.
function checkDriveFileType(){
  const fI=document.getElementById("driveFile"), hint=document.getElementById("driveFileHint");
  if(!fI||!hint)return;
  const file=fI.files&&fI.files[0];
  if(!file){hint.textContent="";return;}
  const isImg=/\.(png|jpe?g|webp|bmp)$/i.test(file.name);
  const isVid=/\.(mp4|mkv|mov|webm|avi|m4v)$/i.test(file.name);
  if(driveTemplate==="image"&&isVid)
    hint.textContent="Video file in the Picture template — switch to the Video template (top) for videos, or pick a picture file.";
  else if(driveTemplate==="video"&&isImg)
    hint.textContent="Picture file in the Video template — switch to the Picture template (top) for pictures.";
  else hint.textContent="";
}
// Manga/manhwa are still-image content types: disabled in the
// Video template (both the drive and plan-builder content picks);
// anime/live-action stay available in both (anime art / photos
// are legitimate picture work).
function gateContentOptions(){
  ["driveContent","content_type"].forEach(id=>{
    const sel=document.getElementById(id); if(!sel)return;
    [...sel.options].forEach(o=>{
      if(o.value==="manga"||o.value==="manhwa")o.disabled=(driveTemplate==="video");
    });
    if(sel.value==="manga"||sel.value==="manhwa"){
      sel.value="auto"; sel.dispatchEvent(new Event("change"));
    }
  });
}
async function api(path, body){
  const h={"Content-Type":"application/json"};
  const t=$("token").value.trim(); if(t) h["X-Video-Enhancer-Token"]=t;
  const r=await fetch(path,{method:body?"POST":"GET",headers:h,
    body:body?JSON.stringify(body):undefined});
  const text=await r.text();
  try{return{r,j:JSON.parse(text)};}catch(e){return{r,j:{error:text}};}
}
function plan(){
  const num=(id)=>{const v=parseFloat($(id).value);return isNaN(v)?null:v;};
  return {mode:"video", content_type:$("content_type").value, quality:$("quality").value, backend:$("backend").value, video_encoder:$("video_encoder").value,
    audio_encoder:$("audio_encoder").value, subtitle_encoder:$("subtitle_encoder").value,
    interpolate_model:$("interpolate_model").value,
    interpolate_factor:parseInt($("interpolate_factor").value||"2",10),
    upscale_model:$("upscale_model").value,
    scene_detect_method:$("scene_detect_method").value,
    scene_detect_threshold:num("scene_detect_threshold"),
    output_container:$("output_container").value, free_disk_gb:num("free_disk_gb")};
}
function show(title, j, ok){
  $("out").textContent=title+"\\n\\n"+JSON.stringify(j,null,2);
  $("out").className=ok?"ok":"err";
}
$("lintBtn").onclick=async()=>{const{r,j}=await api("/api/lint",{plan:plan()});
  show(r.ok?"lint: no errors":"lint findings", j, r.ok && j.errors===0);};
$("buildBtn").onclick=async()=>{
  const{r,j}=await api("/api/build",
  {plan:plan(),input:$("input").value,output:$("output").value});
  show(j.command?"rve-backend.py command (run this in the notebook)":"build refused", j, !!j.command);};
$("encodeBtn").onclick=async()=>{
  const{r,j}=await api("/api/encode",
  {plan:plan(),input:$("input").value,output:$("output").value});
  show(j.command?"ffmpeg command (template; not executed here)":"encode build failed", j, !!j.command);};
(async()=>{
  const{r,j}=await api("/api/presets",null);
  if(!r.ok){show("could not load /api/presets",j,false);return;}
  fill("content_type",j.content_types_labeled||["auto"],"auto");
  fill("quality",j.quality_tiers_labeled||["balanced"],"balanced");
  fillAI("driveUpscaleModel","none — no learned upscale model (lanczos/scale only depends on path)",j.upscale_models_labeled||j.upscale_models,"none");
  // KoboldCpp-style honesty: learned picks are only offered when this
  // slot can actually load them (backend/operator configured at start);
  // otherwise grey them out instead of refusing at upload time.
  if(j.learned_models_runnable===false){
    const up=$("driveUpscaleModel");
    if(up){
      [...up.options].forEach(o=>{ if(o.value!=="none") o.disabled=true; });
      up.value="none";
    }
    const hint=$("driveModelHint");
    if(hint) hint.textContent="No backend/upscaler is configured on this slot, so learned models are greyed out (selecting one would be refused). Start the slot with an RVE backend or operator upscaler configured and they become pick-and-load by name; FFmpeg scale/minterpolate paths run as-is.";
  }
  fill("backend",j.backends_labeled||j.backends,"pytorch");
  fill("video_encoder",j.video_encoders_labeled||j.video_encoder_presets,"libx264");
  fill("audio_encoder",j.audio_encoders_labeled||j.audio_encoder_presets,"copy_audio");
  fill("subtitle_encoder",j.subtitle_encoders_labeled||j.subtitle_encoder_presets,"copy_subtitle");
  fillAI("interpolate_model","none — no interpolation model",j.interpolate_models_labeled||j.interpolate_models,"rife4.25.pkl");
  fillAI("upscale_model","none — no upscale model (no scale filter)",j.upscale_models_labeled||j.upscale_models,"2x_AnimeJaNai_V2_Compact_36k.pth");
  fill("scene_detect_method",j.scene_detect_methods_labeled||j.scene_detect_methods,"pyscenedetect");
  // Free scratch disk is auto-detected from this slot (presets
  // free_disk_gb_auto); prefilled once, still editable.
  const fdEl=$("free_disk_gb");
  if(fdEl&&j.free_disk_gb_auto!=null&&!fdEl.value)fdEl.value=Math.round(j.free_disk_gb_auto);
  gateContentOptions();
  // Per-model detail cards (§21): what each model excels at, its
  // limits, and the direct download URL it loads from online.
  const __upDetail={}, __inDetail={};
  (j.upscale_models_described||[]).forEach(d=>__upDetail[d.value]=d);
  (j.interpolate_models_described||[]).forEach(d=>__inDetail[d.value]=d);
  function __showDetail(elId,detail){
    const el=$(elId); if(!el) return;
    el.textContent="";
    if(!detail){
      el.textContent="Pick a model to see what it excels at, its limits, and its direct download link.";
      return;
    }
    ["For: "+detail.content,"Pros: "+detail.pros,"Cons: "+detail.cons]
      .forEach((t,i)=>{
        if(i) el.append(document.createElement("br"));
        el.append(document.createTextNode(t));
      });
    if(detail.download_url){
      el.append(document.createElement("br"));
      const a=document.createElement("a");
      a.href=detail.download_url; a.target="_blank"; a.rel="noopener";
      a.textContent="Direct download (online load source): "+detail.value;
      el.append(a);
    }
  }
  function __wireDesc(selId,elId,map){
    const s=$(selId); if(!s) return;
    const upd=()=>__showDetail(elId,map[s.value]);
    s.addEventListener("change",upd); upd();
  }
  __wireDesc("upscale_model","upscaleModelDesc",__upDetail);
  __wireDesc("driveUpscaleModel","driveModelDesc",__upDetail);
  __wireDesc("interpolate_model","interpModelDesc",__inDetail);
  const guide=$("numberingGuide");
  if(guide&&j.numbering_guide){
    guide.innerHTML="";
    for(const[k,v]of Object.entries(j.numbering_guide)){
      const d=document.createElement("div");
      const b=document.createElement("b"); b.textContent=k; d.append(b);
      d.append(document.createTextNode(": "+v)); guide.append(d);
    }
  }
})();
</script>
<script>
(function(){
const $d=id=>document.getElementById(id);
$d("driveBtn").onclick=async()=>{
  const file=$d("driveFile").files[0];
  if(!file){$d("driveStatus").textContent="pick a "+(driveTemplate==="image"?"picture":"video")+" first";return;}
  const fd=new FormData();
  fd.append("file",file);
  fd.append("scale",$d("driveScale").value);
  fd.append("video_encoder",$d("video_encoder").value);
  fd.append("audio_encoder",$d("audio_encoder").value);
  fd.append("subtitle_encoder",$d("subtitle_encoder").value);
  fd.append("format",$d("driveFormat").value);
  fd.append("content_type",$d("driveContent").value);
  fd.append("quality",$d("driveQuality").value);
  fd.append("upscale_model",$d("driveUpscaleModel").value);
  const isImg=/\.(png|jpe?g|webp|bmp)$/i.test(file.name);
  // The template is the mode: refuse the wrong kind of file here
  // (the server also infers kind from the extension, as a backstop).
  if(driveTemplate==="image"&&!isImg){$d("driveStatus").textContent="Picture template only processes pictures — pick a png/jpg/webp/bmp file (or switch to the Video template).";return;}
  if(driveTemplate==="video"&&isImg){$d("driveStatus").textContent="Video template only processes videos — pick a video file (or switch to the Picture template for pictures).";return;}
  if(!isImg){
    const mode=$d("driveInterpMode").value;
    fd.append("interpolate_mode",mode);
    fd.append("interpolate_factor",$d("driveInterpFactor").value);
    fd.append("stage_order",$d("driveStageOrder").value);
    if(mode==="rve") fd.append("interpolate_model",$d("interpolate_model").value);
  }else{
    const sh=$d("driveStripHeight").value.trim();
    if(sh)fd.append("strip_height",sh);
    const iq=$d("driveImageQuality").value.trim();
    if(iq)fd.append("image_quality",iq);
  }
  const h={}; const t=$d("token").value.trim();
  if(t) h["X-Video-Enhancer-Token"]=t;
  $d("driveStatus").textContent="uploading "+file.name+" …";
  $d("driveDl").style.display="none";
  let r,j;
  try{ r=await fetch("/api/jobs",{method:"POST",headers:h,body:fd});
       j=await r.json(); }
  catch(e){ $d("driveStatus").textContent="upload failed: "+e; return; }
  if(!r.ok){ $d("driveStatus").textContent="upload refused: "+(j.error||r.status); return; }
  const id=j.id;
  const timer=setInterval(async()=>{
    try{
      const rr=await fetch("/api/jobs?id="+id,{headers:h});
      const jj=await rr.json();
      $d("driveProg").value=Math.round((jj.progress||0)*100);
      const last=(jj.log_tail||[]).slice(-1)[0]||"";
      const fmt=s=>{s=Math.max(0,Math.round(s));const hh=Math.floor(s/3600),
        mm=String(Math.floor(s%3600/60)).padStart(2,"0"),
        ss=String(s%60).padStart(2,"0");return hh?hh+":"+mm+":"+ss:mm+":"+ss;};
      let line=jj.state+" "+$d("driveProg").value+"%";
      if(jj.eta_seconds!=null) line+=" · ETA ~"+fmt(jj.eta_seconds);
      if(jj.elapsed_seconds!=null) line+=" · elapsed "+fmt(jj.elapsed_seconds);
      $d("driveStatus").textContent=line+(last?" — "+last:"");
      if(jj.estimate){
        const e=jj.estimate;
        const spec=(e.output_width?e.output_width+"×"+e.output_height:"")+
          (e.output_fps?" @ "+e.output_fps+"fps":"");
        const why=(e.reasons&&e.reasons[0])||(e.quality_notes&&e.quality_notes[0])||"no risk flags";
        $d("driveEstimate").textContent="Estimate (Colab T4-class check, heuristic): "
          +e.verdict+(spec?" · output "+spec:"")
          +" · min ~"+e.min_free_gb+" GB free · "+why;
      }
      if(jj.state==="done"){
        clearInterval(timer);
        let href="/api/jobs/file?id="+id+"&name="+encodeURIComponent(jj.output_name);
        if(t) href+="&token="+encodeURIComponent(t);
        const a=$d("driveDl"); a.href=href;
        a.textContent="Download "+jj.output_name; a.style.display="inline-block";
        $d("driveStatus").textContent="done — "+jj.output_name;
      } else if(jj.state==="error"){
        clearInterval(timer);
        $d("driveStatus").textContent="failed: "+jj.error;
      }
    }catch(e){ /* keep polling */ }
  },1000);
};
(async()=>{
  try{
    const h={}; const t=$d("token").value.trim();
    if(t) h["X-Video-Enhancer-Token"]=t;
    const r=await fetch("/api/drive/info",{headers:h});
    const j=await r.json();
    if(!r.ok) throw new Error(j.error||r.status);
    // Content type auto-suggests the model family — but only sets a
    // learned model when this slot can actually run one (backend for
    // video, operator {model} command for images); otherwise the
    // server would rightly refuse the upload.
    $d("driveContent").onchange=ev=>{
      const rec=(j.model_recommendations||{})[ev.target.value];
      if(!rec) return;
      const set=(id,val)=>{const el=$d(id); if(el&&val&&
        [...el.options].some(o=>o.value===val)) el.value=val;};
      if((j.rve_configured||j.upscale_command_configured)
          &&rec.upscale_models) set("driveUpscaleModel",rec.upscale_models[0]);
      if(j.rve_configured&&rec.interpolate_models)
        set("interpolate_model",rec.interpolate_models[0]);
    };
    const modeSel=$d("driveInterpMode");
    if(modeSel){
      const rveOpt=modeSel.querySelector('option[value="rve"]');
      if(rveOpt&&!j.rve_configured) rveOpt.disabled=true;
      const ffOpt=modeSel.querySelector('option[value="ffmpeg"]');
      if(ffOpt&&!j.ffmpeg_minterpolate_available) ffOpt.disabled=true;
    }
    $d("driveInfo").textContent="backend: ffmpeg="
      +(j.ffmpeg_available?j.ffmpeg:"NOT FOUND")
      +" · NVENC="+(j.nvenc_ok?"ok":"no (software fallback)")
      +" · RVE backend="+(j.rve_configured?j.rve_backend:"not configured")
      +" · ffmpeg interpolation="+(j.ffmpeg_minterpolate_available?"minterpolate available":"unavailable")
      +" · image upscaler="+(j.upscale_command_configured?"operator command":"lanczos template")
      +" · upload cap "+Math.round(j.max_upload_bytes/1048576)+" MB · 1 job at a time";
  }catch(e){ $d("driveInfo").textContent="backend info unavailable (token?)"; }
})();
})();
// --- bring-your-own model file: compatibility check only ---------
// The file is probed (headers only) and discarded; it is never
// executed or stored, and proprietary app weights report as
// incompatible. Running a checked file still goes through the
// open-source paths above (RVE model name / operator command).
$d("driveModelSource").onchange=ev=>{
  $d("byoModel").style.display=ev.target.value==="custom_file"?"block":"none";
};
$d("modelProbeBtn").onclick=async()=>{
  const f=$d("modelFile").files[0];
  const out=$d("modelProbeOut");
  if(!f){ out.textContent="Pick a model file first."; return; }
  const fd=new FormData(); fd.append("model",f);
  const h={}; const t=$d("token").value.trim();
  if(t) h["X-Video-Enhancer-Token"]=t;
  out.textContent="checking "+f.name+" …";
  try{
    const r=await fetch("/api/model-probe",{method:"POST",headers:h,body:fd});
    const j=await r.json();
    if(!r.ok){ out.textContent="check refused: "+(j.error||r.status); return; }
    out.textContent=JSON.stringify(j,null,2);
  }catch(e){ out.textContent="check failed: "+e; }
};
// --- description followers + template switch (§22/§23) -------------
wireFollowers();
setTemplate("video");
{const vb=document.getElementById("tplVideoBtn"), ib=document.getElementById("tplImageBtn");
 if(vb)vb.addEventListener("click",()=>setTemplate("video"));
 if(ib)ib.addEventListener("click",()=>setTemplate("image"));
 const fI=document.getElementById("driveFile");
 if(fI)fI.addEventListener("change",checkDriveFileType);}
// --- pre-configured profiles: set content + model + quality --------
// (content change also fires the model auto-suggest, honouring the
// backend gating above; manual tweaks afterwards stay manual.)
function setSel(id,val){
  const el=$d(id);
  if(el&&val&&[...el.options].some(o=>o.value===val&&!o.disabled)){
    el.value=val; el.dispatchEvent(new Event("change"));
  }
}
function setVal(id,val){
  const el=$d(id);
  if(el&&[...el.options].some(o=>o.value===String(val)&&!o.disabled)){
    el.value=String(val); el.dispatchEvent(new Event("change"));
  }
}
const PROFILES={
  anime:        {content:"anime",       scale:2, quality:"high",     interpMode:"ffmpeg", interpFactor:2},
  "live-action":{content:"live-action", scale:2, quality:"high",     interpMode:"ffmpeg", interpFactor:2},
  manga:        {content:"manga",       scale:2, quality:"high",     interpMode:"none",   interpFactor:2},
  manhwa:       {content:"manhwa",      scale:2, quality:"high",     interpMode:"none",   interpFactor:2},
  balanced:     {content:"auto",        scale:2, quality:"balanced", interpMode:"none",   interpFactor:2},
};
document.querySelectorAll("[data-profile]").forEach(btn=>{
  btn.addEventListener("click",()=>{
    const p=PROFILES[btn.dataset.profile]; if(!p) return;
    setSel("driveContent",p.content);
    setVal("driveScale",p.scale);
    setSel("driveQuality",p.quality);
    setSel("driveInterpMode",p.interpMode);
    setVal("driveInterpFactor",p.interpFactor);
  });
});
</script></body></html>
"""


def _presets_payload() -> dict:
    return {
        "video_encoder_presets": list(runbook.VIDEO_ENCODER_PRESETS),
        "audio_encoder_presets": list(runbook.AUDIO_ENCODER_PRESETS),
        "subtitle_encoder_presets": list(runbook.SUBTITLE_ENCODER_PRESETS),
        "scene_detect_methods": list(runbook.SCENE_DETECT_METHODS),
        "backends": list(runbook.BACKENDS),
        "interpolate_models": list(runbook.INTERPOLATE_MODELS),
        "upscale_models": list(runbook.UPSCALE_MODELS),
        "preset_to_ffmpeg_encoder": dict(enc.PRESET_TO_FFMPEG_ENCODER),
        "model_releases_url": runbook.MODEL_RELEASES_URL,
        "modes": list(lint_mod.MODES),
        "image_output_formats": list(img.IMAGE_OUTPUT_FORMATS),
        # Bring-your-own model file check (default stays open-source):
        # formats this workflow can consume vs proprietary-locked ones.
        "model_probe": {
            "default_source": "open_source",
            "sources": ["open_source", "custom_file"],
            "compatible_formats": list(model_probe.MODEL_PROBE_FORMATS),
            "blocked_formats": list(model_probe.PROPRIETARY_FORMATS),
            "license_note": model_probe.LICENSE_NOTE,
        },
        # Labelled twins of the lists above: `value` stays the exact
        # runbook string, `label` decodes the speed/quality/scale/
        # version numbers hiding inside it (runbook.describe_*).
        "video_encoders_labeled": runbook.labeled_values(
            runbook.VIDEO_ENCODER_PRESETS, runbook.describe_video_encoder),
        "audio_encoders_labeled": runbook.labeled_values(
            runbook.AUDIO_ENCODER_PRESETS, runbook.describe_audio_encoder),
        "subtitle_encoders_labeled": runbook.labeled_values(
            runbook.SUBTITLE_ENCODER_PRESETS,
            runbook.describe_subtitle_encoder),
        "backends_labeled": runbook.labeled_values(
            runbook.BACKENDS, runbook.describe_backend),
        "scene_detect_methods_labeled": runbook.labeled_values(
            runbook.SCENE_DETECT_METHODS,
            runbook.describe_scene_detect_method),
        "interpolate_models_labeled": runbook.labeled_values(
            runbook.INTERPOLATE_MODELS, runbook.describe_interpolate_model),
        "upscale_models_labeled": runbook.labeled_values(
            runbook.UPSCALE_MODELS, runbook.describe_upscale_model),
        # Per-model detail cards: what each model is for, pros/cons,
        # and the direct download URL (online load-by-name path).
        "upscale_models_described": [
            runbook.model_detail(m) for m in runbook.UPSCALE_MODELS],
        "interpolate_models_described": [
            runbook.model_detail(m) for m in runbook.INTERPOLATE_MODELS],
        "interpolate_modes_labeled": runbook.labeled_values(
            runbook.INTERPOLATE_MODES, runbook.describe_interpolate_mode),
        "stage_orders_labeled": runbook.labeled_values(
            runbook.STAGE_ORDERS, runbook.describe_stage_order),
        "content_types_labeled": runbook.labeled_values(
            runbook.CONTENT_TYPES, runbook.describe_content_type),
        "model_recommendations": {
            ct: runbook.recommended_models(ct)
            for ct in runbook.CONTENT_TYPES},
        "quality_tiers_labeled": runbook.labeled_values(
            runbook.QUALITY_TIERS, runbook.describe_quality),
        "quality_profiles": dict(enc.QUALITY_PROFILES),
        "numbering_guide": dict(runbook.NUMBERING_GUIDE),
        "template_quality": {
            "crf": enc.TEMPLATE_CRF,
            "x26x_preset": enc.TEMPLATE_X26X_PRESET,
            "nvenc_preset": enc.TEMPLATE_NVENC_PRESET,
            "note": "plain-FFmpeg template dials (software -crf/-preset "
                    "word; NVENC p1 fastest..p7 slowest) — an RVE preset "
                    "string itself carries no CRF",
        },
        "version": VERSION,
    }


def _plan_from(body: dict) -> dict:
    plan = body.get("plan")
    if plan is None:
        plan = {k: body[k] for k in _PLAN_FIELDS if k in body}
    if not isinstance(plan, dict):
        raise ValueError("plan must be a JSON object")
    return plan


def _lint_payload(plan: dict) -> dict:
    findings = lint_mod.lint(plan)
    return {
        "findings": [f.as_dict() for f in findings],
        "errors": sum(1 for f in findings if f.level == "error"),
        "warnings": sum(1 for f in findings if f.level == "warning"),
    }


def _build_payload(body: dict) -> dict:
    plan = _plan_from(body)
    for key in ("input", "output"):
        if not body.get(key):
            raise ValueError(f"{key} is required")
    linted = _lint_payload(plan)
    if linted["errors"]:
        return {"error": "plan failed lint; refusing to build the command",
                "findings": linted["findings"]}
    argv = enc.build_rve_command(
        plan, body["input"], body["output"],
        workdir=str(body.get("workdir") or "/tmp/rve_work"),
        python=str(body.get("python") or "python3"),
        backend_py=body.get("backend_py"),
        models_dir=body.get("models_dir"),
        help_text=str(body.get("help_text") or ""),
        ffmpeg_path=body.get("ffmpeg_path"),
        overwrite=body.get("overwrite") if isinstance(
            body.get("overwrite"), bool) else None,
    )
    return {"argv": argv, "command": shlex.join(argv),
            "warnings": [f["message"] for f in linted["findings"]
                         if f["level"] in ("warning", "info")],
            "findings": linted["findings"]}


def _encode_payload(body: dict) -> dict:
    plan = _plan_from(body)
    for key in ("input", "output"):
        if not body.get(key):
            raise ValueError(f"{key} is required")
    merged = dict(plan)
    for field in ("video_encoder", "audio_encoder", "subtitle_encoder"):
        if body.get(field):
            merged[field] = body[field]
    scale = body.get("scale")
    build = enc.plan_to_ffmpeg_command(
        merged, body["input"], body["output"],
        nvenc_ok=body.get("nvenc_ok") if isinstance(
            body.get("nvenc_ok"), bool) else None,
        ffmpeg=str(body.get("ffmpeg") or "ffmpeg"),
        scale_factor=int(scale) if isinstance(scale, (int, float)) else None,
        quality=str(body["quality"]) if body.get("quality") else None,
    )
    return {"argv": build.argv, "command": build.command,
            "preset": build.preset, "ffmpeg_encoder": build.ffmpeg_encoder,
            "quality": build.quality, "warnings": build.warnings}


def _image_payload(body: dict) -> dict:
    """One still-image upscale command sequence (manga/manhwa)."""
    for key in ("input", "output"):
        if not body.get(key):
            raise ValueError(f"{key} is required")

    def _int(key):
        value = body.get(key)
        return int(value) if isinstance(value, (int, float)) \
            and not isinstance(value, bool) else None

    build = img.build_image_upscale(
        body["input"], body["output"],
        scale_factor=_int("scale"),
        ffmpeg=str(body.get("ffmpeg") or "ffmpeg"),
        strip_height=_int("strip_height"),
        overlap=_int("overlap") or 0,
        upscale_command=body.get("upscale_command"),
        input_height=_int("input_height"),
        tile_dir=body.get("tile_dir"),
    )
    return {"commands": build.commands,
            "command_lines": build.command_lines,
            "output": build.output,
            "scale_factor": build.scale_factor,
            "warnings": build.warnings,
            "intermediates": build.intermediates}


class _Handler(BaseHTTPRequestHandler):
    server_version = f"RealVideoEnhancer/{VERSION}"
    protocol_version = "HTTP/1.1"

    # -- plumbing ------------------------------------------------------
    @property
    def _slot(self) -> "VideoEnhancerSlot":
        return self.server.slot  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):  # keep test/console output quiet
        pass

    def _send(self, code: int, body: bytes = b"", *,
              content_type: str = "application/json") -> None:
        self.send_response(code)
        origin = self.headers.get("Origin")
        self.send_header("Access-Control-Allow-Origin",
                         origin or "*")
        self.send_header("Vary", "Origin")
        for key, value in _CORS_HEADERS.items():
            self.send_header(key, value)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload).encode("utf-8"))

    def _error(self, code: int, message: str, **extra) -> None:
        self._json(code, {"error": message, **extra})

    def _authorized(self, query: dict) -> bool:
        token = self._slot.token
        if not token:
            return True
        supplied = self.headers.get("X-Video-Enhancer-Token") \
            or (query.get("token") or [None])[0]
        return supplied == token

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._error(413, "request body too large")
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            self._error(400, "body must be valid JSON")
            return None
        if not isinstance(data, dict):
            self._error(400, "body must be a JSON object")
            return None
        return data

    def _drive_get(self, path: str, query: dict) -> None:
        job_id = (query.get("id") or [None])[0]
        if not job_id:
            self._error(400, "id query parameter required")
            return
        job = self._slot.drive.get(job_id)
        if job is None:
            self._error(404, f"unknown job {job_id!r}")
            return
        if path.endswith("/file"):
            name = (query.get("name") or [None])[0]
            if not name or name != job.output_name \
                    or not job.output_path \
                    or not Path(job.output_path).is_file():
                self._error(404, "job has no such finished output")
                return
            self._send_file(job.output_path, job.output_name)
            return
        self._json(200, job.public())

    def _send_file(self, path, download_name: str) -> None:
        size = Path(path).stat().st_size
        self.send_response(200)
        origin = self.headers.get("Origin")
        self.send_header("Access-Control-Allow-Origin", origin or "*")
        self.send_header("Vary", "Origin")
        for key, value in _CORS_HEADERS.items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition",
                         f'attachment; filename="{download_name}"')
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, length=64 * 1024)

    def _handle_job_upload(self) -> None:
        """POST /api/jobs — drive-thru upload (multipart, spooled)."""
        slot = self._slot
        ctype = self.headers.get("Content-Type", "")
        match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype)
        if not match or "multipart/form-data" not in ctype:
            self._error(400, "expected multipart/form-data with a "
                             "boundary (file field + enum fields)")
            return
        boundary = (match.group(1) or match.group(2)).encode()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self._error(400, "Content-Length required (chunked uploads "
                             "are not supported)")
            return
        if length > slot.drive.max_upload_bytes:
            self.close_connection = True
            self._error(413, f"upload exceeds the {slot.drive.max_upload_bytes} "
                             "byte cap (see /api/drive/info)")
            return
        job_id = new_job_id()
        incoming = slot.drive.new_upload(job_id)
        try:
            fields, filename = parse_multipart(
                self.rfile, length, boundary, incoming,
                slot.drive.max_upload_bytes)
            if not filename:
                slot.drive.discard_upload(incoming)
                self._error(400, "no file part in the upload "
                                 "(field name for the file is free, the "
                                 "part must carry a filename)")
                return
            job = slot.drive.register(job_id, fields, filename, incoming)
        except UploadTooLarge as exc:
            slot.drive.discard_upload(incoming)
            self._error(413, str(exc))
            return
        except (MultipartError, ValueError) as exc:
            slot.drive.discard_upload(incoming)
            self._error(400, str(exc))
            return
        self._json(201, {"id": job.id, "state": job.state,
                         "kind": job.kind, "filename": job.filename})

    def _handle_model_probe(self) -> None:
        """POST /api/model-probe — check-only BYO model file probe.

        Spools the upload like a job upload, probes headers only,
        then always discards the file. Nothing is executed, stored,
        or enqueued (see model_probe module docstring).
        """
        slot = self._slot
        ctype = self.headers.get("Content-Type", "")
        match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', ctype)
        if not match or "multipart/form-data" not in ctype:
            self._error(400, "expected multipart/form-data with a "
                             "boundary (model file part)")
            return
        boundary = (match.group(1) or match.group(2)).encode()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self._error(400, "Content-Length required (chunked uploads "
                             "are not supported)")
            return
        if length > slot.drive.max_upload_bytes:
            self.close_connection = True
            self._error(413, f"upload exceeds the "
                             f"{slot.drive.max_upload_bytes} byte cap "
                             "(see /api/drive/info)")
            return
        incoming = slot.drive.new_upload(f"probe-{new_job_id()}")
        try:
            _fields, filename = parse_multipart(
                self.rfile, length, boundary, incoming,
                slot.drive.max_upload_bytes)
            if not filename:
                self._error(400, "no file part in the upload "
                                 "(the part must carry a filename)")
                return
            report = model_probe.probe_model_file(
                incoming, filename=filename)
        except UploadTooLarge as exc:
            self._error(413, str(exc))
            return
        except (MultipartError, ValueError, OSError) as exc:
            self._error(400, str(exc))
            return
        finally:
            slot.drive.discard_upload(incoming)
        self._json(200, report)

    # -- routes ----------------------------------------------------------
    def do_OPTIONS(self):
        self._send(204)

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path.rstrip("/") or "/"
        if path == "/":
            self._send(200, UI_HTML.encode("utf-8"),
                       content_type="text/html; charset=utf-8")
            return
        if path.startswith("/api/") and not self._authorized(query):
            self._error(401, "missing or wrong X-Video-Enhancer-Token")
            return
        if path in ("/api/extra/version", "/api/health"):
            self._json(200, {"result": "RealVideoEnhancer",
                             "version": VERSION, "slot": SLOT_NAME})
        elif path == "/api/presets":
            payload = _presets_payload()
            # KoboldCpp-style pick-and-load gating (§19): the UI greys
            # out learned-model picks unless this slot was started
            # with a backend/operator upscaler that can load them.
            payload["learned_models_runnable"] = bool(
                getattr(self._slot.drive, "backend_py", None)
                or getattr(self._slot.drive, "upscale_command", None))
            # Auto free scratch disk (measured on this slot's jobs
            # dir) so the plan builder never needs a hand-typed guess.
            try:
                payload["free_disk_gb_auto"] = round(
                    shutil.disk_usage(self._slot.drive.root).free / 1e9, 1)
            except OSError:
                payload["free_disk_gb_auto"] = None
            self._json(200, payload)
        elif path == "/api/drive/info":
            self._json(200, self._slot.drive.info())
        elif path in ("/api/jobs", "/api/jobs/file"):
            self._drive_get(path, query)
        elif path.startswith("/api/"):
            self._error(404, f"no such route: {path}")
        else:
            self._error(404, f"no such route: {path}")

    def do_DELETE(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path.rstrip("/") or "/"
        if path != "/api/jobs":
            self._error(404, f"no such route: {path}")
            return
        if not self._authorized(query):
            self._error(401, "missing or wrong X-Video-Enhancer-Token")
            return
        job_id = (query.get("id") or [None])[0]
        if not job_id:
            self._error(400, "id query parameter required")
            return
        if self._slot.drive.delete(job_id):
            self._json(200, {"deleted": job_id})
        else:
            self._error(404, f"unknown job {job_id!r}")

    def do_POST(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path.rstrip("/") or "/"
        if not path.startswith("/api/"):
            self._error(404, f"no such route: {path}")
            return
        if not self._authorized(query):
            self._error(401, "missing or wrong X-Video-Enhancer-Token")
            return
        if path == "/api/jobs":
            self._handle_job_upload()
            return
        if path == "/api/model-probe":
            self._handle_model_probe()
            return
        body = self._read_json()
        if body is None:
            return
        try:
            if path == "/api/lint":
                self._json(200, _lint_payload(_plan_from(body)))
            elif path == "/api/build":
                payload = _build_payload(body)
                self._json(400 if "error" in payload else 200, payload)
            elif path == "/api/encode":
                self._json(200, _encode_payload(body))
            elif path == "/api/image":
                self._json(200, _image_payload(body))
            else:
                self._error(404, f"no such route: {path}")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception as exc:  # keep the slot alive on handler bugs
            self._error(500, f"internal error: {exc}")


class VideoEnhancerSlot:
    """The plan-builder slot as a start/stop object (tests, embedding)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 5011,
                 token: str | None = None, *,
                 jobs_dir: str | None = None,
                 max_upload_mb: float = 512,
                 upscale_command: str | None = None,
                 backend_py: str | None = None,
                 models_dir: str | None = None):
        self.host = host
        self.port = port
        self.token = token or None
        self.drive = DriveThru(
            jobs_dir=jobs_dir,
            max_upload_bytes=int(float(max_upload_mb) * 1024 * 1024),
            upscale_command=upscale_command,
            backend_py=backend_py, models_dir=models_dir)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        port = self._httpd.server_address[1] if self._httpd else self.port
        return f"http://{self.host}:{port}"

    def start(self) -> "VideoEnhancerSlot":
        self.drive.start()
        httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        httpd.slot = self  # type: ignore[attr-defined]
        httpd.daemon_threads = True
        self._httpd = httpd
        self.port = httpd.server_address[1]
        self._thread = threading.Thread(target=httpd.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.drive.stop()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> "VideoEnhancerSlot":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="python -m real_video_enhancer.server",
        description="Run the video-enhancer slot (Translator-shaped plan "
                    "builder API). Defaults bind localhost on port 5011; "
                    "--config reads the slot block from a config file "
                    "(flag > file > default). The slot builds commands "
                    "and, drive-thru style, processes uploaded "
                    "videos/images itself (FFmpeg template, or the "
                    "operator-configured RVE backend / upscaler).")
    parser.add_argument("--config", type=Path, default=None,
                        help="JSON config file; reads the slot block "
                             "(host/port/token)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5011,
                        help="slot port (default: %(default)s; "
                             "0 = ephemeral for dry runs)")
    parser.add_argument("--token", default=None,
                        help="optional shared secret "
                             "(X-Video-Enhancer-Token)")
    parser.add_argument("--jobs-dir", default=None,
                        help="drive-thru job storage directory "
                             "(default: fresh temp dir)")
    parser.add_argument("--max-upload-mb", type=float, default=512,
                        help="drive-thru upload cap in MB "
                             "(default: %(default)s)")
    parser.add_argument("--upscale-command", default=None,
                        help="operator upscaler template for image jobs "
                             "({input}/{output} placeholders); never "
                             "accepted from uploaders")
    parser.add_argument("--backend-py", default=None,
                        help="operator path to rve-backend.py; enables "
                             "interpolation jobs (default: $RVE_BACKEND_PY)")
    parser.add_argument("--models-dir", default=None,
                        help="operator RVE models directory")
    if not any(a in ("-h", "--help") for a in argv):
        pre = argparse.ArgumentParser(add_help=False)
        pre.add_argument("--config", type=Path, default=None)
        try:
            pre_args, _ = pre.parse_known_args(argv)
        except SystemExit as exc:  # --config without a value
            return int(exc.code or 2)
        if pre_args.config is not None:
            try:
                parser.set_defaults(**load_slot_defaults(pre_args.config))
            except ConfigError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
    args = parser.parse_args(argv)

    slot = VideoEnhancerSlot(
        host=args.host, port=args.port, token=args.token,
        jobs_dir=args.jobs_dir, max_upload_mb=args.max_upload_mb,
        upscale_command=args.upscale_command,
        backend_py=args.backend_py or os.environ.get("RVE_BACKEND_PY"),
        models_dir=args.models_dir or os.environ.get("RVE_MODELS_DIR"))
    slot.start()
    print(f"RealVideoEnhancer slot listening on {slot.base_url} "
          f"(slot={SLOT_NAME}, version={VERSION}, "
          f"token={'set' if args.token else 'none'})")
    print("health: GET /api/extra/version   lint: POST /api/lint   "
          "build: POST /api/build   encode: POST /api/encode   "
          "image: POST /api/image   drive-thru: POST /api/jobs "
          "(upload -> process -> GET /api/jobs/file)")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nstopping")
    finally:
        slot.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
