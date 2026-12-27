
"""Same-origin still-image web UI for the manga-picture-upscale slot.

Only options that make sense for static images are exposed here.  Video
encoding, interpolation, frame generation, and video job controls deliberately
remain in video-enhancer.  The UI uses relative URLs and never sends
operator command text or model weights from the browser.
"""

INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Manga Upscale — still images</title>
<style>
 body{font-family:system-ui,sans-serif;background:#18181b;color:#e4e4e7;margin:0}
 header{padding:16px 18px;border-bottom:1px solid #3f3f46}
 h1{font-size:19px;margin:0 0 6px;color:#a3e635}
 h2{font-size:15px;margin:0 0 8px;color:#a3e635}
 main{display:grid;grid-template-columns:minmax(280px,360px) 1fr;gap:16px;padding:16px}
 @media(max-width:850px){main{grid-template-columns:1fr}}
 .card{background:#27272a;border:1px solid #3f3f46;border-radius:10px;padding:14px}
 label{display:block;font-size:12px;color:#a1a1aa;margin:11px 0 4px}
 select,input{width:100%;box-sizing:border-box;background:#18181b;color:#e4e4e7;
   border:1px solid #52525b;border-radius:6px;padding:8px}
 button{background:#a3e635;color:#18181b;border:0;border-radius:6px;padding:9px 13px;
   margin:12px 8px 0 0;font-weight:600;cursor:pointer}
 button.secondary{background:#3f3f46;color:#e4e4e7}
 button:disabled{opacity:.5;cursor:not-allowed}
 pre{white-space:pre-wrap;word-break:break-word;background:#09090b;border:1px solid #3f3f46;
   border-radius:8px;padding:10px;min-height:100px;font-size:12px}
 .hint{font-size:11px;color:#71717a;margin-top:4px;line-height:1.45}
 .err{color:#f87171}.ok{color:#a3e635}
 #driveInfo{font-size:12px;color:#a1a1aa;line-height:1.5}
 #driveDl{display:none;margin-top:10px;color:#a3e635;font-weight:600}
 progress{width:100%;margin-top:10px}
 .profiles{margin:8px 0}
</style>
</head>
<body>
<header>
 <h1>Manga Upscale — manga/manhwa still images</h1>
 <div class="hint">Static-image upscaling only. FFmpeg and learned backends/weights are external
 operator requirements; no video encoding or frame interpolation is provided here.</div>
 <label for="token">Slot token (only if the operator configured one)</label>
 <input id="token" type="password" autocomplete="off" placeholder="optional">
 <button id="reloadBtn" class="secondary" type="button">Reload options</button>
</header>
<main>
 <section class="card">
  <h2>Still-image options</h2>
  <div id="driveInfo">Loading slot capabilities…</div>
  <div class="profiles">
   <button class="secondary" data-profile="manga" type="button">Manga stills</button>
   <button class="secondary" data-profile="manhwa" type="button">Manhwa strips</button>
   <button class="secondary" data-profile="auto" type="button">Balanced default</button>
  </div>
  <label for="driveFile">Image file (PNG, JPEG, WebP, or BMP)</label>
  <input id="driveFile" type="file" accept=".png,.jpg,.jpeg,.webp,.bmp,image/*">
  <div id="driveFileHint" class="hint"></div>
  <label for="driveContent">Content type</label>
  <select id="driveContent" data-descout="driveContentDesc">
   <option value="auto" data-desc="General still-image guidance; no model is downloaded automatically.">auto</option>
   <option value="manga" data-desc="Black-and-white manga pages; choose line-art-friendly models.">manga</option>
   <option value="manhwa" data-desc="Colour webtoon strips; use strip slicing for very tall images.">manhwa</option>
  </select>
  <div id="driveContentDesc" class="hint">General still-image guidance.</div>
  <label for="driveScale">Scale (magnification, not a quality score)</label>
  <select id="driveScale" data-descout="driveScaleDesc">
   <option value="1" data-desc="1× — no size change; useful for format conversion.">1×</option>
   <option value="2" selected data-desc="2× — double width and height; the usual starting point.">2×</option>
   <option value="3" data-desc="3× — triple width and height; larger output and more resource use.">3×</option>
   <option value="4" data-desc="4× — quadruple width and height; highest output size and resource use.">4×</option>
  </select>
  <div id="driveScaleDesc" class="hint">2× — double width and height.</div>
  <label for="driveUpscaleModel">Learned still-image model (optional)</label>
  <select id="driveUpscaleModel">
   <option value="none">none — FFmpeg lanczos resize</option>
  </select>
  <div id="driveModelHint" class="hint">Learned choices are enabled only when the operator configured an upscaler command.</div>
  <div id="driveModelDesc" class="hint">Pick a model to see its metadata; weights are never uploaded by this page.</div>
  <label for="driveFormat">Output format</label>
  <select id="driveFormat" data-descout="driveFormatDesc">
   <option value="png" data-desc="PNG — lossless and suitable for art masters.">png</option>
   <option value="webp" data-desc="WebP — compact modern image format.">webp</option>
   <option value="jpg" data-desc="JPEG — widely compatible; no transparency.">jpg</option>
   <option value="jpeg" data-desc="JPEG — explicit .jpeg output extension.">jpeg</option>
  </select>
  <div id="driveFormatDesc" class="hint">PNG — lossless.</div>
  <label for="driveImageQuality">Image quality % (JPEG/WebP only; blank = default)</label>
  <input id="driveImageQuality" type="number" min="1" max="100" placeholder="default">
  <div class="hint">PNG is lossless. An operator-supplied learned command controls its own encoding.</div>
  <label for="driveStripHeight">Strip height px (blank = whole image)</label>
  <input id="driveStripHeight" type="number" min="1" placeholder="no slicing">
  <label for="driveOverlap">Overlap rows (shared context, trimmed at stitch)</label>
  <input id="driveOverlap" type="number" min="0" value="0">
  <label for="inputHeight">Input height px (required only for dry-run strip preview)</label>
  <input id="inputHeight" type="number" min="1" placeholder="probed during upload">
  <div class="hint">Actual uploads probe the input height automatically when FFmpeg is available.</div>
 </section>
 <section class="card">
  <h2>Dry-run command preview</h2>
  <div class="hint">Builds a command without reading or executing the input. Paths are preview values;
   the upload below performs the real job. Strip previews need an input height.</div>
  <button id="buildBtn" type="button">Build command</button>
  <pre id="buildOut">Choose options and press Build command.</pre>
 </section>
 <section class="card">
  <h2>Upload &amp; process</h2>
  <div class="hint">The browser sends only the image and validated still-image options, never a command.</div>
  <button id="driveBtn" type="button">Upload &amp; process</button>
  <progress id="driveProg" value="0" max="100"></progress>
  <div id="driveStatus" class="hint">Nothing uploaded yet.</div>
  <a id="driveDl" href="#">Download result</a>
 </section>
</main>
<script>
const $ = id => document.getElementById(id);
const state = {presets: null, health: null, downloadUrl: null};

function authHeaders(extra) {
  const headers = Object.assign({}, extra || {});
  const token = $("token").value.trim();
  if (token) headers["X-Manga-Upscale-Token"] = token;
  return headers;
}

async function jsonRequest(path, options) {
  const opts = Object.assign({}, options || {});
  opts.headers = authHeaders(opts.headers);
  const response = await fetch(path, opts);
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch (_) { data = {error: text || response.statusText}; }
  return {response, data};
}

function fillSelect(id, values, current) {
  const select = $(id);
  select.innerHTML = "";
  for (const value of values || []) {
    const item = value && typeof value === "object" ? value : {value: value};
    const option = document.createElement("option");
    option.value = item.value == null ? "none" : String(item.value);
    option.textContent = option.value;
    const description = item.label || item.note || item.content || "";
    if (description) {
      option.title = description;
      option.dataset.desc = description;
    }
    if (option.value === String(current)) option.selected = true;
    select.append(option);
  }
}

function wireFollowers() {
  document.querySelectorAll("select[data-descout]").forEach(select => {
    const output = $(select.dataset.descout);
    if (!output) return;
    const update = () => {
      const option = select.options[select.selectedIndex];
      output.textContent = option ? (option.dataset.desc || option.textContent) : "";
    };
    select.addEventListener("change", update);
    update();
  });
}

function modelDetails(model) {
  if (!model) return "Pick a model to see its metadata.";
  return [model.content, model.pros, model.cons].filter(Boolean).join(" · ");
}

function showModels() {
  const select = $("driveUpscaleModel");
  const selected = state.presets && (state.presets.upscale_models_described || [])
    .find(model => model.value === select.value);
  $("driveModelDesc").textContent = selected ? modelDetails(selected)
    : "none — FFmpeg lanczos resize; no learned weights are used.";
}

function gateLearnedModels() {
  const configured = !!(state.health && state.health.learned_backend_configured);
  const select = $("driveUpscaleModel");
  [...select.options].forEach(option => {
    if (option.value !== "none") option.disabled = !configured;
  });
  if (!configured && select.value !== "none") select.value = "none";
  $("driveModelHint").textContent = configured
    ? "Learned choices use the operator's configured command and weights. The page cannot supply command text."
    : "No learned backend is configured. Choose none for FFmpeg lanczos, or configure the operator backend and reload.";
  showModels();
}

async function loadOptions() {
  $("driveInfo").textContent = "Loading slot capabilities…";
  try {
    const presetResult = await jsonRequest("/api/presets");
    const healthResult = await jsonRequest("/api/health");
    if (!presetResult.response.ok) throw new Error(presetResult.data.error || "could not load presets");
    if (!healthResult.response.ok) throw new Error(healthResult.data.error || "could not load health");
    state.presets = presetResult.data;
    state.health = healthResult.data;
    fillSelect("driveContent", state.presets.content_types_labeled || state.presets.content_types, "auto");
    const models = state.presets.upscale_models_described || state.presets.upscale_models || [];
    const select = $("driveUpscaleModel");
    select.innerHTML = "";
    const none = document.createElement("option");
    none.value = "none";
    none.textContent = "none — FFmpeg lanczos resize";
    select.append(none);
    for (const model of models) {
      const item = model && typeof model === "object" ? model : {value: model};
      const option = document.createElement("option");
      option.value = item.value;
      option.textContent = item.value;
      option.title = modelDetails(item);
      select.append(option);
    }
    const health = state.health;
    $("driveInfo").textContent = "FFmpeg: " + (health.ffmpeg_available ? "available" : "not found")
      + " · learned backend: " + (health.learned_backend_configured ? "configured" : "not configured")
      + " · models bundled: no · upload cap: " + Math.round(health.max_upload_bytes / 1048576) + " MB";
    gateLearnedModels();
    wireFollowers();
    $("driveInfo").className = "ok";
  } catch (error) {
    $("driveInfo").textContent = "Options unavailable: " + error.message
      + " Enter the slot token and reload if authentication is required.";
    $("driveInfo").className = "err";
    gateLearnedModels();
  }
}

function selectedFile() {
  const file = $("driveFile").files[0];
  if (!file) return null;
  if (!/\.(png|jpe?g|webp|bmp)$/i.test(file.name)) {
    $("driveFileHint").textContent = "Choose a PNG, JPEG, WebP, or BMP still image.";
    return null;
  }
  $("driveFileHint").textContent = "";
  return file;
}

function outputName(file, format, scale) {
  const source = file ? file.name : "page.png";
  const stem = source.replace(/\.[^.]+$/, "") || "page";
  return stem + "_" + scale + "x." + format;
}

function commonFields() {
  return {
    content_type: $("driveContent").value,
    scale: Number($("driveScale").value),
    format: $("driveFormat").value
  };
}

function addOptionalFields(fields) {
  const model = $("driveUpscaleModel").value;
  if (model && model !== "none") fields.upscale_model = model;
  const quality = $("driveImageQuality").value.trim();
  if (quality) fields.image_quality = Number(quality);
  const strip = $("driveStripHeight").value.trim();
  if (strip) {
    fields.strip_height = Number(strip);
    fields.overlap = Number($("driveOverlap").value || "0");
  }
  return fields;
}

$("buildBtn").onclick = async () => {
  const file = selectedFile();
  const fields = commonFields();
  const scale = fields.scale;
  const format = fields.format;
  const payload = {
    input: file ? file.name : "page.png",
    output: outputName(file, format, scale),
    scale: scale,
    content_type: fields.content_type,
    output_container: format
  };
  addOptionalFields(payload);
  delete payload.format;
  const height = $("inputHeight").value.trim();
  if (payload.strip_height && height) payload.input_height = Number(height);
  $("buildOut").className = "";
  $("buildOut").textContent = "Building dry-run command…";
  try {
    const result = await jsonRequest("/api/build", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    $("buildOut").textContent = JSON.stringify(result.data, null, 2);
    $("buildOut").className = result.response.ok ? "ok" : "err";
  } catch (error) {
    $("buildOut").textContent = "Build failed: " + error.message;
    $("buildOut").className = "err";
  }
};

$("driveBtn").onclick = async () => {
  const file = selectedFile();
  if (!file) {
    $("driveStatus").textContent = "Choose a still image first.";
    $("driveStatus").className = "err";
    return;
  }
  const fields = addOptionalFields(commonFields());
  const form = new FormData();
  form.append("file", file);
  Object.entries(fields).forEach(([key, value]) => form.append(key, String(value)));
  $("driveStatus").textContent = "Uploading " + file.name + " …";
  $("driveStatus").className = "";
  $("driveDl").style.display = "none";
  $("driveProg").value = 0;
  try {
    const response = await fetch("/api/upscale", {
      method: "POST", headers: authHeaders(), body: form
    });
    if (!response.ok) {
      const detail = await response.json().catch(() => ({}));
      throw new Error(detail.error || ("HTTP " + response.status));
    }
    const blob = await response.blob();
    if (state.downloadUrl) URL.revokeObjectURL(state.downloadUrl);
    state.downloadUrl = URL.createObjectURL(blob);
    const disposition = response.headers.get("Content-Disposition") || "";
    const match = /filename="([^"]+)"/.exec(disposition);
    const name = match ? match[1] : outputName(file, fields.format, fields.scale);
    const link = $("driveDl");
    link.href = state.downloadUrl;
    link.download = name;
    link.textContent = "Download " + name;
    link.style.display = "inline-block";
    $("driveProg").value = 100;
    $("driveStatus").textContent = "Done — " + name;
    $("driveStatus").className = "ok";
  } catch (error) {
    $("driveStatus").textContent = "Upload failed: " + error.message;
    $("driveStatus").className = "err";
  }
};

$("driveFile").addEventListener("change", selectedFile);
$("driveUpscaleModel").addEventListener("change", showModels);
$("reloadBtn").onclick = loadOptions;
$("driveContent").addEventListener("change", event => {
  const recommendations = state.presets && state.presets.model_recommendations;
  const recommended = recommendations && recommendations[event.target.value];
  const models = recommended && recommended.upscale_models;
  const select = $("driveUpscaleModel");
  if (models && models.length && state.health && state.health.learned_backend_configured) {
    if ([...select.options].some(option => option.value === models[0] && !option.disabled)) {
      select.value = models[0];
      showModels();
    }
  }
});
document.querySelectorAll("[data-profile]").forEach(button => {
  button.addEventListener("click", () => {
    $("driveContent").value = button.dataset.profile;
    $("driveContent").dispatchEvent(new Event("change"));
    $("driveScale").value = "2";
    $("driveScale").dispatchEvent(new Event("change"));
    $("driveFormat").value = "png";
    $("driveFormat").dispatchEvent(new Event("change"));
  });
});
wireFollowers();
loadOptions();
</script>
</body>
</html>
"""
