# redraw — cross-repo integration contract

**Read this first.** This file is the handoff between three repos:

| Repo / session | Role about redraw | Section |
|---|---|---|
| **this folder** (`workbench/projects/redraw-harness`) | owns redraw: pipeline, adapters, CLI, slot, tests | whole document |
| **nh-dw-2.0** (MV3 extension) | *consumer* — calls the redraw slot like it calls the Translator slot | [For the nh-dw session](#for-the-nh-dw-20-session) |
| **koboldcpp** (fork) | *backend* — serves inpaint (`/sdapi/v1/img2img`) and optional vision (`/v1/chat/completions`) to redraw | [For the koboldcpp session](#for-the-koboldcpp-session) |

Naming (decided 2026-12-16, D-7): the component is **redraw** — slot id
`redraw`, API path `/api/redraw`, auth header `X-Redraw-Token`, health
`result: "RedrawHarness"`; the folder stays `redraw-harness` and the Python
package `redraw_harness` (already registered across the workbench).

**Migration note (2026-12-21):** the koboldcpp-side migration named in
[For the koboldcpp session](#for-the-koboldcpp-session) below is **done**:
this folder now lives in `freeforall1932-design/koboldcpp` at
`redraw-harness/` (vendored from dionysus `7e4d5ee56`, merged there at
`d5cf63a`), the root `colab.ipynb` gained an optional **Redraw slot** cell
(port 5010, beside the Translator cell), and CI runs from
`.github/workflows/redraw-harness.yml` in that repo. No `koboldcpp.py`
changes were needed — the pinned inpaint contract still matches
`sd_build_gen_payload` at line 3310. The nh-dw-2.0 call site (I-3, "For the
nh-dw session" below) also landed on 2026-12-21 in that repo
(`freeforall1932-design/nh-dw-2.0` PR #64 @ `9747646`: health-gated,
explicit-upload-only client with status-specific error fallbacks and
user-supplied masks; spot-verified from here, live E2E still pending
owner GPU). It still lives only in the nh-dw repo — nothing extension-side
was migrated into this repo.

**Snapshot:** branch `arena/40185e02-dionysus`, latest checkpoint `9029de9`
(CP-0…CP-4 done; CP-3 slot + CP-5 benchmark prepared; 127/127 unit tests,
all repo gates green). Everything below is tested against local fake
servers — **no live model call has been made yet**.

## The whole picture (three URLs, two consumer repos)

```
nh-dw-2.0 ──(slot URL, e.g. http://127.0.0.1:5010)──▶ redraw_harness.server
                                                              │
              (standalone process, Pillow-only, owns masks,   │ --url
               crop/composite/verify, outside-mask contract)  ▼
                                              KoboldCpp (inpaint backend)
                                              and/or ComfyUI
                                              + optional VLM for suggestions
```

* **redraw owns:** masks, crop coordinates, compositing, the pixel-diff
  proof, output files, reports. It never lets a backend write outside the
  approved mask — verified locally before any byte is written.
* **nh-dw owns:** UI, picking/uploading images, pasting the slot URL.
* **koboldcpp owns:** generation. It needs **no changes** for redraw to
  work (see its section).

## Decisions made here (do not re-decide downstream)

| ID | Decision |
|---|---|
| D-5 | The redraw slot is a **standalone process** (`redraw_harness.server`), *not* folded into the KoboldCpp fork's `webui.py`. Both repos consume it; neither owns it; ComfyUI works as a backend too. |
| D-6 | Slot defaults to **`127.0.0.1:5010`**, token **optional** (`--token`; required header `X-Redraw-Token` or `?token=` when set). nh-dw gets a **third slot** ("Redraw") next to Translator/Librarian. Port is overridable (`--port`); any free port works — 5010 is the convention, not a requirement. |
| D-7 | Component name **redraw** (see naming table above). |
| D-1…D-4 | See [PLAN.md](PLAN.md) decision log (Pillow-only, local-first, PNG-only output, duck-typed endpoint protocol). |

---

## For the nh-dw session

redraw is a **local HTTP slot** shaped exactly like the Translator slot you
already call (same CORS, same health route, same token pattern — source of
the contract: `koboldcpp/concedo/manga-translator/README.md`).

### Slot URL to paste

```
http://127.0.0.1:5010        (default; owner may override with --port)
```

Start it with (port already defaults to 5010 per D-6):

```sh
python -m redraw_harness.server --url http://127.0.0.1:5001 \
  [--port 5010] [--token <secret>]
# equivalently, after `pip install .` in this folder:
redraw-slot --config config.example.json [--token <secret>]
```

Config precedence everywhere: explicit flag > `--config` file > built-in
default; unknown config keys exit 2 (B-4/D-8).

### Endpoints

| Endpoint | Request | Response |
|---|---|---|
| `GET /api/extra/version` | — (or `X-Redraw-Token` / `?token=` when a token is set) | `200 {"result":"RedrawHarness","version":"0.1.0","slot":"redraw"}` — instant health, no backend probing. Use `result`/`slot` to identify this slot type. |
| `POST /api/redraw` | `multipart/form-data`: **`image`** (file), **`mask`** (file, grayscale or RGBA-with-alpha = editable), optional `context_px` (default 64), `margin_px` (0), `feather_px` (0.0) | `200` **`image/png` bytes** — the verified repaired image (same dimensions as the input image) |
| `OPTIONS` any `/api/*` | CORS preflight | `204` |

The slot **always requires an explicit `mask` part** — batch suggestion
authorization (D-10, `--authorize-suggested-masks`) and the local review
app (D-11, `redraw-review` on port 5011) are standalone CLI features and
do not change this API; callers here own their masks.

**Auth** (only when started with `--token`): every `/api/*` request needs
`X-Redraw-Token: <secret>` (or `?token=<secret>`) → else `401 {"error":…}`.

**CORS:** every response carries `Access-Control-Allow-Origin` (echoes your
`Origin`, e.g. `chrome-extension://…`), methods `GET, POST, OPTIONS`,
headers `Content-Type, X-Redraw-Token, Authorization` — no proxy needed.

**Errors** are always JSON `{"error": "…"}`:

| Status | Meaning |
|---|---|
| 400 | missing/invalid multipart, bad mask mode, empty mask |
| 401 | token required/missing/wrong |
| 404 | unknown route |
| 413 | upload over 64 MB |
| 422 | preservation check failed (redraw refuses to ship a bad result) |
| 502 | inpaint backend unreachable/failed (`EndpointUnavailable` etc.) |
| 500 | unexpected internal error |

### Minimal call

```sh
curl -s -X POST http://127.0.0.1:5010/api/redraw \
  -F image=@page.png -F mask=@page.mask.png -o page.redrawn.png
curl -s http://127.0.0.1:5010/api/extra/version
```

### Contract for the extension side (task I-3, lives in nh-dw repo)

1. Add a **Redraw** slot field (URL + optional token), alongside Translator
   and Librarian.
2. On user action only (nh-dw stays *explicit-uploads only*): send the
   chosen image + its mask as multipart; write the returned PNG to a
   download/output — never overwrite the source.
3. Health-check with `GET /api/extra/version` and require
   `result == "RedrawHarness"` before offering the slot.
4. Treat any non-200 as failure and surface `error` from the JSON body.

Everything above is implemented and tested in this repo
(`redraw_harness/server.py`, `tests/test_server.py`) — the nh-dw session
only needs to implement the extension side against this contract.

---

## For the koboldcpp session

redraw treats your fork as a **backend it already speaks to**. Nothing in
the fork must change for redraw to work.

### Inpaint contract (required)

`POST {base}/sdapi/v1/img2img` — A1111-compatible, pinned at fork commit
`47d41564a5a7558eb459c3eaa776b188e107322c`:

* request: `prompt`, `negative_prompt`, `width`, `height` (multiples of 8,
  ≥64 — redraw pads crops itself), `steps`, `cfg_scale`,
  `denoising_strength`, `seed`, `sampler_name`, `scheduler`,
  `inpainting_mask_invert: 0` (**white = repaint**), `init_images: [b64 PNG]`,
  `mask: b64 PNG` (255 = editable)
* response: `{"images": [b64 PNG], …}`; errors as HTTP status or
  `{"detail": …}`
* redraw calls this through `redraw_harness.adapters.KoboldCppInpaint`
  (`--url` points at the fork, default `http://127.0.0.1:5001`).

### Vision contract (optional, suggestions only)

`POST {base}/v1/chat/completions` with an OpenAI-style user message
(`text` + `image_url` data-URI PNG), `temperature: 0`; reply content must
contain a JSON object
`{"regions":[{"x","y","w","h","kind","confidence"}],"prompt","notes"}`
(fenced or embedded JSON is tolerated). Used only when the redraw CLI runs
with `--vision-url`; **suggestions never become masks without explicit
user approval**, and a dead vision URL never blocks inpaint.

### What redraw does *not* need from you

* No new endpoints, no `webui.py` integration (D-5), no library changes.
* No ControlNet/LoRA assumptions — model choice is entirely the fork's.

### Optional niceties (only if a future fork session wants them)

* ~~A Colab cell that launches `python -m redraw_harness.server` beside the
  existing Translator cell (port 5010).~~ **Done (2026-12-21):** the last
  cell of this repo's `colab.ipynb` does exactly this — it fetches
  `redraw_harness/` from this repo (`GitRef`, same pattern as the Translator
  cell), starts the slot on port 5010 against `http://127.0.0.1:5001`,
  tunnels it, health-checks `result == "RedrawHarness"`, and prints the
  public link to paste into nh-dw-2.0's Redraw slot.
* Nothing else — redraw's tests never touch a live model.

---

## Where things live (this folder)

| Path | What |
|---|---|
| [PLAN.md](PLAN.md) | checkpoint table CP-0…CP-7, gates, decision log D-1…D-12 |
| [BACKLOG.md](BACKLOG.md) | task IDs B-1…B-9, I-1…I-3, V-1…V-3, P-1…P-2 with statuses |
| `redraw_harness/server.py` | the nh-dw-facing slot (this contract, implemented) |
| `redraw_harness/adapters.py` | KoboldCpp + ComfyUI backends (the koboldcpp-facing contract, implemented) |
| `redraw_harness/vision.py` | optional suggestion layer |
| `redraw_harness/cli.py` | batch folder tool (standalone use) |
| `redraw_harness/config.py` | `--config` loader for cli + slot (B-4) |
| `redraw_harness/masktools.py`, `review.py`, `app.py`, `review.html` | local review app (D-11/D-12): compare, flag, draw mask, auto-mask, re-run |
| `redraw_harness/fixtures.py`, `benchmark.py` | CP-5 benchmark (prepared; needs owner GPU) |
| `pyproject.toml` | `pip install .` → `redraw` / `redraw-slot` / `redraw-review` (B-5) |
| `.github/workflows/redraw-harness.yml` (repo root) | CI: pip install + 209 tests on Py 3.11–3.13 (P-2) |
| `tests/` | 209 tests, all against fake local servers |

Verify any time:

```sh
cd redraw-harness
.venv/bin/python -m unittest discover -s tests -t .
```

**Live calls are still unverified** (CP-5/CP-6 on owner hardware; I-3 in the
nh-dw repo). Do not claim a model, slot wiring, or VRAM number from this
document — it records contracts, not measurements.
