
# nh-dw-2.0 integration contract — manga-picture-upscale

This document is the handoff from this repository's standalone
`manga-picture-upscale/` slot to the **nh-dw-2.0** extension/app.  The extension itself
lives in the nh-dw-2.0 repository; no duplicate extension or UI is added here.

## Roles and boundaries

- **nh-dw-2.0:** user selection, explicit upload action, slot URL/token settings,
  HTTP client, download/save UI.
- **manga-picture-upscale:** still-image command construction, optional external
  FFmpeg/upscaler execution, output verification, and HTTP transport.
- **video-enhancer:** video encoding/upscaling/interpolation/frame
  generation.  Do not route video jobs to this slot.
- **redraw-harness:** masked repair.  Do not put whole-image upscaling inside
  its approved-mask pipeline; run upscale as a separate before/after step.

The source image is never overwritten.  nh-dw must save the returned bytes to a
new output file and surface failures instead of silently substituting lanczos
for a requested learned model.

## Start the slot

After `cd manga-picture-upscale && python3 -m pip install .`:

```sh
manga-picture-upscale-slot --host 127.0.0.1 --port 5012 --token '<secret>'
```

For an operator-configured learned backend, add its template at startup, for
example (quote the template so the shell does not expand placeholders):

```sh
manga-picture-upscale-slot --port 5012 --token '<secret>' \
  --models-dir '/path/to/weights' \
  --upscale-command 'realesrgan-ncnn-vulkan -i {input} -o {output} -n anime'
```

The default port is **5012**, distinct from Translator (5002), redraw (5010),
and video-enhancer (5011).  A tunnel/preview deployment must use its assigned
public URL and should bind `0.0.0.0` only when that is the intended exposure.
Set a token before any non-local exposure.

## Health and identity

`GET /api/extra/version` (also `GET /api/health`) returns HTTP 200 with at least:

```json
{
  "result": "MangaPictureUpscale",
  "slot": "manga-picture-upscale",
  "version": "0.1.0",
  "ffmpeg_available": false,
  "learned_backend_configured": false,
  "models_bundled": false,
  "content_types": ["auto", "manga", "manhwa"],
  "image_formats": ["png", "webp", "jpg", "jpeg"],
  "max_upload_bytes": 67108864
}
```

The values for `ffmpeg_available` and `learned_backend_configured` describe the
running operator configuration; they are not a model/GPU benchmark.  nh-dw should
require `result == "MangaPictureUpscale"` and `slot == "manga-picture-upscale"` before offering
this integration.

`GET /api/models` returns `models` (metadata and optional operator download
URLs) and `recommendations` for `auto`, `manga`, and `manhwa`.  A download URL is
information for the operator, not an automatic download or integrity check.

## Authentication and CORS

When `--token` is set, every `/api/*` request requires either:

```text
X-Manga-Upscale-Token: <secret>
```

or `Authorization: Bearer <secret>`, or the `?token=<secret>` query parameter.
Missing/wrong credentials return **401** with `{"error": "..."}`.  The token is
not logged by the slot's request logger.

All responses, including errors, include CORS headers.  Preflight is
`OPTIONS /api/*` → **204**, allowing `Content-Type`,
`X-Manga-Upscale-Token`, and `Authorization`.  The origin is echoed (or `*` when
no origin is supplied); no credentials are embedded in CORS responses.

## Upscale request

### `POST /api/upscale`

Send `multipart/form-data` with one file part named **`file`** (the alias
**`image`** is also accepted by the parser contract) and optional text fields:

| Field | Type / values | Default and meaning |
|---|---|---|
| `content_type` | `auto`, `manga`, `manhwa` | `auto`; guidance only, not a model download |
| `scale` | integer `1`–`4`, optionally `2x` | inferred from a named model, otherwise `2` |
| `format` | `png`, `webp`, `jpg`, `jpeg` | `png`; output container |
| `strip_height` | positive integer rows | absent = whole image; use for tall strips |
| `overlap` | non-negative integer, less than `strip_height` | `0`; shared rows trimmed at stitch |
| `image_quality` | integer `1`–`100` | absent; JPEG/WebP only, PNG ignores it |
| `upscale_model` | a filename from `GET /api/models`, or `none` | `none`; requires an operator command |

The file extension must be one of `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`.
Uploads are spooled to disk and capped by `--max-upload-mb` (default 64 MiB).
The server probes readable images when FFmpeg is available, limits dimensions
to 100 megapixels, sanitizes filenames to basenames, and stores work in a
per-request temporary directory.

**Rejected fields:** callers cannot send `upscale_command`, `command`, `ffmpeg`,
`models_dir`, backend paths, output paths, or other command/configuration
fields.  Those are operator-only startup settings.  A named learned model
without an operator-configured `upscale_command` is rejected; the slot does not
pretend that lanczos is that model.

### Successful response

HTTP **200** with the processed image bytes, not base64 and not a JSON wrapper:

```text
Content-Type: image/png        (or the requested image format)
Content-Disposition: attachment; filename="page_2x.png"
X-Manga-Upscale-Scale: 2
X-Manga-Upscale-Model: none
```

For an unstriped request with readable input/output probes, dimensions must be
exactly `input_width × scale` by `input_height × scale`; a mismatch is an error.
Striped requests are stitched to the corresponding full-height result.  The
server checks that the output exists, is non-empty, and is probe-readable when
FFmpeg is available.

### Minimal client shape

The client should use its configured slot URL, not a hard-coded browser service:

```js
const health = await fetch(`${slotUrl}/api/extra/version`, {
  headers: token ? { "X-Manga-Upscale-Token": token } : {},
});
const identity = await health.json();
if (!health.ok || identity.result !== "MangaPictureUpscale") {
  throw new Error(identity.error || "manga-picture-upscale slot unavailable");
}

const form = new FormData();
form.append("file", selectedFile, selectedFile.name);
form.append("content_type", "manga");
form.append("scale", "2");
form.append("format", "png");
const response = await fetch(`${slotUrl}/api/upscale`, {
  method: "POST",
  headers: token ? { "X-Manga-Upscale-Token": token } : {},
  body: form, // do not set Content-Type; the browser supplies the boundary
});
if (!response.ok) {
  const detail = await response.json().catch(() => ({}));
  throw new Error(detail.error || `upscale failed: HTTP ${response.status}`);
}
const blob = await response.blob();
// Save blob through the extension's explicit user-action/download flow.
```

## Dry-run/build API

`POST /api/build` accepts JSON with `input`, `output`, and optional plan fields
(or a nested `plan` object).  It returns `commands`, `command_lines`, `warnings`,
`findings`, and `executed: false`.  It does not read or execute the input.  A
strip build requires `input_height` in this API.  Client-supplied
`upscale_command` is rejected even in build mode; use the CLI for an operator
local plan if needed.

## Errors

Errors are JSON `{"error": "..."}`:

| Status | Meaning |
|---|---|
| 400 | invalid multipart, field, model, scale, strip, or command configuration |
| 401 | missing/wrong token |
| 404 | unknown route |
| 413 | upload over the configured cap |
| 502 | external FFmpeg/upscaler failed or output verification failed |
| 500 | unexpected internal error |

A missing FFmpeg/upscaler is a runtime configuration problem, not a reason to
claim that learned upscaling is self-contained.

## Two-slot sessions (sorter + upscaler)

`library-app/sorter.py` exposes a sibling slot on port **5013** (`library-sorter`) that sorts
Mihon backups and classifies pictures. Both slots use the same identity/health, token, CORS and
error shape, so wire them in one pass: see
[`../library-app/NHDW_WIRING.md`](../library-app/NHDW_WIRING.md). That document also records the
one behaviour change here: a **JSON body on `POST /api/upscale` is now 400** (a caller that
posted JSON used to receive `executed: false` with status 200 and could report a successful
upscale that never happened). Dry-run plans belong to `POST /api/build`.

## nh-dw implementation checklist

1. Add a Manga Upscale slot setting (URL + optional token) without changing the
   video-enhancer or redraw settings.
2. Health-gate the slot using the identity fields above.
3. On an explicit user action only, upload the selected image with validated
   options; never send command text or overwrite the source.
4. Save the returned blob as a new file and handle every non-200 JSON error.
5. Offer strip slicing for tall manhwa images and warn that learned models need
   an operator backend/weights.
6. Test the real extension against a real slot, including CORS from the
   extension origin and token auth.  That live extension/slot E2E is **not
   verified by this repository's offline tests**.

## Verification boundary

The repository tests cover multipart parsing, validation, auth/CORS, dry-run
builds, and a fake-operator HTTP round trip.  Optional live tests also prove
real FFmpeg lanczos scaling and overlapped-strip stitching when an external
FFmpeg binary is available (verified here with test-only n9.0.2).  They do
**not** prove an RVE/external learned backend, model compatibility, GPU/VRAM
behavior, or nh-dw browser behavior.  Those remain operator verification steps.
