# Redraw Harness — localized 2D image repair

[![redraw-harness](https://github.com/freeforall1932-design/koboldcpp/actions/workflows/redraw-harness.yml/badge.svg)](https://github.com/freeforall1932-design/koboldcpp/actions/workflows/redraw-harness.yml)

**Status:** foundation + adapters + batch CLI + advisory vision + **browser
review/remask app** implemented, integration slot + benchmark
fixtures/runner **prepared**, standalone hardened — **config file,
`pip install` with console scripts, GitHub Actions CI, per-run suggestion
authorization (D-10), review app (D-11/D-12)** (`redraw_harness` package:
KoboldCpp/ComfyUI endpoint adapters, sequential scheduler, folder CLI with
skip-if-verified re-runs, suggestions-only vision layer with a review-queue
export and an explicit authorize flag, Translator-shaped HTTP slot,
synthetic-damage benchmark; 209 unit tests green against fake local HTTP
servers); no live model call, no slot wiring, no GPU measurement yet.
Plan: [PLAN.md](PLAN.md) · Worklist: [BACKLOG.md](BACKLOG.md).

**Date:** 2026-12-16 · **Migrated into this repo:** 2026-12-21

> **Migration note (2026-12-21):** this folder was vendored from
> `freeforall1932-design/dionysus` (`workbench/projects/redraw-harness/`,
> latest redraw commit `7e4d5ee56`, merged there at `d5cf63a`) into
> `redraw-harness/` here — the same pattern as `manga-translator/` and
> `library-app/` — so the Colab notebook can fetch and launch it. The
> dionysus copy remains the upstream original; keep the two in sync manually.

**Scope — boundary, do not mix up (koboldcpp migration):**

| Part | Where it lives | In this migration? |
|---|---|---|
| **Plugin slot for nh-dw** — `redraw_harness.server` (`redraw-slot`, port 5010, `POST /api/redraw`) + the Colab launcher cell in this repo's `colab.ipynb` | **here** (`redraw-harness/`) | ✅ migrated |
| **Standalone tool** — `redraw` folder CLI (`cli.py`), `redraw-review` app (`app.py`/`review.html`), benchmark/fixtures/vision | **here** (`redraw-harness/`) | ✅ migrated |
| **nh-dw part** — the extension itself: Redraw slot URL/token settings field, `fetch` call site, UI, `manifest.json` (task I-3) | **`freeforall1932-design/nh-dw-2.0` only** | ❌ **not here — do not add it to this repo** |

This repo only provides the slot process + standalone tool and documents the
HTTP contract for the extension side ([INTEGRATION.md](INTEGRATION.md),
"For the nh-dw session"). Per decision D-5 the slot stays a standalone
process — it is **not** folded into `koboldcpp.py` or any web UI in this
repo, and no extension code lives here.

## Goal

Repair **black bars, blur, and pixelated/mosaic regions** in 2D manga/anime art.
Exact recovery of hidden pixels is not required. The hard requirement is that
**untouched pixels stay untouched**: the model may inspect a wider context crop,
but it may write only inside the user's approved mask.

The project should support **two independent API URLs**, with different models
or jobs. Offline/local-first operation and a target of **under 15 GB VRAM** are
requirements to validate, not measurements made here.

**Automatic folder input/output tools do exist.** The closest packaged Windows
candidate is [Aletheia Lens](https://github.com/Cec1c/Aletheia-Lens/blob/v1.3.0/README.en.md):
choose a folder and output location, then select automatic bar or mosaic mode.
It includes a CPU package and models in its releases; the UI is Chinese. No
separate LLM or API is needed for this tool. It does not document a dedicated
Gaussian-blur mode, and we have not verified its automatic batch results against
the strict outside-mask pixel guarantee. See [the batch-tool comparison](RESEARCH.md#automatic-folder-inoutput-tools).

## Files

- [PLAN.md](PLAN.md) — checkpoint table (CP-0…CP-6), architecture, decision log.
- [BACKLOG.md](BACKLOG.md) — task IDs with status/depends-on columns.
- [RESEARCH.md](RESEARCH.md) — GitHub references, model roles, limitations, and
  evidence reviewed on 2026-12-16.
- [INTEGRATION.md](INTEGRATION.md) — **cross-repo contract**: labeled
  sections for the nh-dw-2.0 session (slot URL, endpoints, auth, errors) and
  the koboldcpp session (backend/vision contracts), plus decisions D-5…D-7.
  Start here when wiring either repo to redraw.
- `redraw_harness/` — the package: `mask` (approved masks, margin, feather),
  `composite` (context crop, apply, outside-mask pixel-diff verify),
  `endpoints` (`InpaintEndpoint` protocol + fake/rogue endpoints),
  `pipeline` (`repair_image`/`repair_file`, pre-write verification),
  `errors` (endpoint failure taxonomy: unavailable/timeout/rejected/protocol/cancelled),
  `adapters` (`KoboldCppInpaint` A1111 img2img, `ComfyUIInpaint` workflow client),
  `scheduler` (`SequentialScheduler`: timeout, cancel, retry-once, continue-on-error),
  `cli` (`python -m redraw_harness.cli <in_dir> -o <out_dir>`: sidecar masks →
  verified PNGs + `report.json`, skip-if-verified re-runs, `--mode` per run,
  optional `--vision-url` suggestions, `--config` defaults,
  `--suggest-masks` review export), `vision` (OpenAI-compatible
  suggester; suggestions are inert until explicitly approved — `to_mask` is
  the approval-gated step, and vision failures never block inpaint),
  `server` (Translator-shaped integration slot: health, CORS, token auth,
  `POST /api/redraw` → verified PNG — contract decided, D-5/D-6: standalone
  process on `127.0.0.1:5010`, `--config` reads the slot block),
  `config` (`--config file.json` for cli and server: flag > file > default,
  unknown keys exit 2), `masktools` (brush/eraser/lasso primitives +
  undo, pure Pillow), `review` (headless review session: page pairing,
  flags, mask precedence, single-page runs, run-all), `app` +
  `review.html` (the local review web app, D-11), `fixtures` +
  `benchmark` (mask-scoped bar/blur/mosaic
  damage with irregular blobs; inside-mask PSNR/MAE scoring vs pristine;
  VRAM hook that returns None without CUDA — prepared, live numbers need the
  owner's GPU).
- `tests/` — 209 unit tests: the hostile-endpoint proof that outside-mask
  pixels stay byte-identical, scripted fake-HTTP-server coverage of both
  adapters, the scheduler, the vision layer and the integration slot, plus
  fixture-folder end-to-end CLI runs (config precedence, suggestion review
  queue, D-10 authorization, edited-mask precedence), the review session
  and its HTTP surface, mask-drawing pixel tests, packaging metadata, and
  benchmark scoring
  (no network beyond 127.0.0.1, no model, no GPU).
- [config.example.json](config.example.json) — illustrative two-endpoint
  setup; loads through `--config` (flat CLI keys and these blocks both work).
- [pyproject.toml](pyproject.toml) — `pip install .` → `redraw`,
  `redraw-slot`, and `redraw-review` console scripts; Pillow-only,
  Python ≥3.11.
- `requirements.txt` — sole dependency: `Pillow>=10.0` (decision D-1).
- `.github/workflows/redraw-harness.yml` — CI (P-2): fresh-env pip install
  + the full suite + entry-point smoke test on Python 3.11/3.12/3.13.
- `.gitignore` — keeps `.venv`, model weights, private artwork, and outputs out
  of Git.

Run the tests (no network, no model):

```sh
cd redraw-harness
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -t . -v
```

Install as a tool (gives the `redraw`, `redraw-slot`, and `redraw-review`
commands):

```sh
cd redraw-harness
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install .
.venv/bin/redraw --help
```

## Config file

`--config file.json` supplies defaults for both entry points; precedence is
**explicit flag > config file > built-in default** (the file is applied via
`argparse.set_defaults`, so anything you type on the command line wins).
Unknown or mistyped keys are rejected with exit code 2 instead of silently
falling back.

```sh
redraw <in_dir> -o <out_dir> --config config.example.json
redraw-slot --config config.example.json          # slot block: 127.0.0.1:5010
```

Accepted shapes (both may appear in one file; flat keys win over blocks):

- **flat CLI keys** — `url`, `endpoint`, `mode`, `timeout`, `retries`,
  `context_px`, `margin_px`, `feather_px`, `vision_url`, … (exact flag names)
- **illustrative blocks** — `endpoints.inpaint.{url,adapter,workflow,…}`,
  `endpoints.vision.{url,model}`, `execution.{timeout_seconds,retries}`,
  `preservation.{context_px,margin_px,feather_px}`, and for the server the
  `slot.{host,port,token}` block (D-6)

## Review app

After a batch (or before one), open the local review app — compare each
result with its original **one page at a time**, flag what's wrong, and
**draw the fix directly on the mask**:

```sh
redraw-review <in_dir> -o <out_dir> \
  --url http://127.0.0.1:5001 [--vision-url http://127.0.0.1:5001/v1]
# then open http://127.0.0.1:5011/ (opened automatically; --no-browser to skip)
```

Tools in the browser (nothing leaves your machine — stdlib server, D-11):

- **compare**: ◀ ▶ or arrow keys, `o` peeks the original, "result" toggle,
  a page strip colored by status with ✓/✗ **flags** (saved to
  `review.json`)
- **draw the mask**: 🖍 brush with a **size slider** (drag to paint),
  eraser, **lasso +/−** (click points, double-click to close), `ctrl+z`
  undo, reset — exactly the area being masked is what you edit
- **✨ auto-mask**: vision suggests regions for the page (your click is the
  approval, D-10); adjust, then save
- **▶ run page**: repairs the current page with the mask on screen and an
  optional **prompt**; the mask is persisted to
  `out_dir/edited_masks/` and `report.json` updated (verified, same
  contract)
- **▶▶ run all**: the full batch CLI with the app's settings, progress in
  the status bar

Masks saved by the app win on later CLI runs (**edited > sidecar >
vision-authorized**, D-12), so `redraw …` re-runs reproduce what you saw.
The review app is standalone: the nh-dw slot API is unchanged.

## Preservation contract

1. Keep the original image immutable; export to a separate file.
2. The user approves an editable mask: rectangle, brush, polygon, or irregular
   selection. Automatic suggestions never auto-apply silently: either the
   user reviews them (`--suggest-masks` queue), or a batch policy
   explicitly authorizes them — decision D-10's off-by-default
   `--authorize-suggested-masks` flag, with sidecar precedence and per-output
   `mask_source` audit in `report.json`.
3. Send a crop with surrounding context to the model if useful. That context is
   **read-only**; it is not permission to edit a larger area.
4. Composite the generated result back at the original resolution, only where
   the approved mask allows it. Any feather/blend remains inside that mask; to
   widen it, the user must explicitly expand the mask.
5. Export lossless PNG for the preservation guarantee. Compare decoded pixels
   outside the mask to the original: the required result is **zero differences**.
   If the input is JPEG, keep it untouched and do not promise identical JPEG
   file bytes after export.
6. A large mask can cover more than 1% of an image; “99% untouched” is a
   consequence of the mask size, not a global guarantee. The guarantee is that
   all pixels outside the approved mask remain unchanged.

## Two endpoint roles

| Role | Suggested endpoint | Job |
|---|---|---|
| **Vision/planner — optional** | KoboldCpp or another OpenAI-compatible endpoint, e.g. Qwen3-VL 4B/8B Instruct | Suggest a region, describe linework/style, or review a result; returns structured suggestions, not edited pixels |
| **Inpaint — required** | ComfyUI or a verified KoboldCpp image backend; NoobAI-XL / Illustrious-XL are candidates | Redraw only the approved mask; return an image that the harness composites locally |

A second **image** endpoint is also possible: for example, LaMa for flat
backgrounds and an anime diffusion model for detailed art. That is a different
routing choice from using a VLM; it does not require adding a third endpoint.

The endpoints are independent URLs. They can run on separate machines or on
one GPU sequentially; concurrent models may exceed a 15 GB budget. Local URLs
are the default in the example. Remote/hosted endpoints are opt-in: if enabled,
the user must know that image data leaves the machine.

## Integration boundary

The harness owns the mask, crop coordinates, compositing, pixel-difference check,
and output file. Backend adapters own transport and model-specific parameters.
The larger project can call the harness through a future CLI or local API; it
need not depend on the harness UI or modify KoboldCpp itself.

The existing [KoboldCpp fork](https://github.com/freeforall1932-design/koboldcpp)
exposes image-edit endpoints and mask input. The Dionysus Colab notebook under
`projects/kobold-cli/` deliberately removed upstream image generation, so it is
not an inpaint backend as shipped. The exact NoobAI Inpainting ControlNet
integration and VRAM usage are not verified here.

## Next proof of concept

Foundation (CP-0), endpoint adapters + scheduler (CP-1), the batch folder CLI
(CP-2), and the advisory vision layer (CP-4) are **done**: the mask/crop/
composite core proves unmasked pixels have identical decoded values, both
adapters run their full request/poll/parse cycles against local fake HTTP
servers, the CLI processes fixture folders end-to-end with skip-if-verified
re-runs, and `--vision-url` only ever records suggestions — see PLAN
CP-0…CP-4 and `tests/`. Remaining, in order:

1. **CP-3/I-3** — integration HTTP slot: contract decided (D-5…D-7) and
   tested locally; remaining work is the nh-dw-2.0 call site in the other
   repo, per [INTEGRATION.md](INTEGRATION.md).
2. **CP-5/CP-6** — benchmark Aletheia Lens as an existing automatic-batch
   baseline, then compare the selected checkpoint on synthetic black bars,
   blur, and mosaic, including irregular masks, at realistic image sizes and
   on the target GPU (first live KoboldCpp/ComfyUI call happens here;
   fixtures and runner prepared, VRAM measurement needs the GPU).

Batch usage once an endpoint is up (config file optional; flags win):

```sh
redraw <in_dir> -o <out_dir> --config config.example.json --mode mosaic
```

Images without a sidecar mask are recorded `no_mask` and left alone. To
route vision's suggestions through a human review step instead of dropping
them, add `--suggest-masks`: each unmasked image gets
`<out_dir>/suggestions/<stem>.suggestion.{mask.png,png,json}` — a
**proposal** (never applied in that run). Approve one by copying it next to
the source as `<stem>.mask.png`, then re-run.

To authorize suggestions for a whole run instead (policy D-10, **off by
default**): `--authorize-suggested-masks` substitutes the vision suggestion
for a missing sidecar — sidecar masks always win, optional
`--min-suggestion-confidence 0.5` drops weak regions, the exact mask used
is kept at `<out_dir>/suggested_masks/<stem>.mask.png`, and every output
records `mask_source` plus the flag values in `report.json`.

Integration slot (contract decided: standalone, `127.0.0.1:5010` by
default; token optional):

```sh
redraw-slot --config config.example.json --token <optional-secret>
# or explicitly: redraw-slot --url http://127.0.0.1:5001 --port 5010
```

No project code or model weights were copied from external repositories.
