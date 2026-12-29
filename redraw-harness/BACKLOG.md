# BACKLOG — redraw-harness

Every item not shipped. House format: **IDs**, a **status legend**, and a
**depends-on** column, so "queued" never quietly means "forgotten".

**Status legend**

| Status | Means |
|---|---|
| `done` | Shipped on this branch and tested |
| `partial` | Exists, incomplete or unproven |
| `scaffold` | Structure/interface only, no real behaviour |
| `none` | Not started |
| `blocked` | Waiting on the owner or on evidence |
| `review` | Written, awaiting owner sign-off |

---

## A. Foundation (CP-0)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **F-1** | `redraw_harness.mask` — rect/alpha/file masks, `expand(margin)`, `feather_inside` | **done** | — | 13 tests incl. feather `<= mask` property |
| **F-2** | `redraw_harness.composite` — context crop, `apply`, `verify`/`require_preserved` pixel-diff | **done** | F-1 | Byte-exact outside-mask assertions |
| **F-3** | `redraw_harness.endpoints` — `InpaintEndpoint` protocol + `FakeEndpoint`/`NoopEndpoint`/`RogueEndpoint` | **done** | — | Rogue endpoint is the hostile-input proof |
| **F-4** | `redraw_harness.pipeline` — `repair_image`/`repair_file`, pre-write verification, source immutability | **done** | F-1–F-3 | 45/45 tests green |
| **F-5** | PLAN/BACKLOG/README registration + repo gates | **done** | F-1–F-4 | This commit |

## B. Endpoints + scheduling (CP-1)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **E-1** | KoboldCpp adapter (mask-edit API, base64 PNG in/out) | **done** | CP-0 | `KoboldCppInpaint` → `POST /sdapi/v1/img2img`, contract pinned from fork source @ `47d41564`; live call still unverified |
| **E-2** | ComfyUI adapter (queue/poll workflow, image + mask inputs) | **done** | CP-0 | `ComfyUIInpaint`: single RGBA upload (alpha = 255 − mask, LoadImage `1 − alpha`), `/prompt` → history poll → `/view`; accepts any API-format workflow via `image_node_id` |
| **E-3** | Sequential scheduler: one job at a time, timeout, cancel, retry-once | **done** | E-1 or E-2 | `SequentialScheduler` + `Job`/`JobResult`; wall-clock timeout per attempt, terminal `cancel()`, retry transient (`Unavailable`/`Timeout`) only, continue-on-error |
| **E-4** | Fake-HTTP-server tests: down endpoint, timeout, malformed JSON, oversize image | **done** | E-3 | `tests/fake_server.py` (stdlib `ThreadingHTTPServer`) + `test_adapters`/`test_scheduler`; full error taxonomy incl. 413/500/`detail`/`node_errors`/poll deadline/cancel; no network, no model |
| **E-5** | Optional vision adapter (OpenAI-compatible suggestions-only) | **done** | E-1/E-2 | `VisionSuggester` + `VisionSuggestion.to_mask` (approval-gated); CLI `--vision-url` records only; taxonomy errors; dead vision proven non-blocking |

## C. Batch UX (CP-2)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **B-1** | Folder CLI: images + sidecar masks → output folder + `report.json` | **done** | E-3 | `redraw_harness.cli` (`python -m redraw_harness` alias too); per-file entries with hashes/verification; exit 0/1/2/130 |
| **B-2** | Skip-if-verified re-run (hash of inputs + report) | **done** | B-1 | sha256 of source+mask+output must match the previous ok+verified entry; tampered/stale outputs are redone; `--force` bypasses |
| **B-3** | Mixed-damage policy: one mode per run, explicit `--mode bar|mosaic|blur` | **done** | B-1 | Single `--mode` flag (default `manual`) recorded in `report.json`; one mode per run is structural, no auto-routing |
| **B-4** | Config file: `--config file.json` supplies CLI/slot defaults | **done** | B-1 | `redraw_harness/config.py`; precedence **flag > file > default** (applied via `set_defaults`); flat keys + illustrative blocks both load; unknown/invalid keys → exit 2; `config.example.json` loads clean (tested) |
| **B-5** | Installable package: `pyproject.toml`, console scripts `redraw` / `redraw-slot` | **done** | B-1 | Pillow-only deps mirror `requirements.txt`; requires-python ≥3.11 (tomllib); version triple (pyproject / `__version__` / `server.VERSION`) asserted by `tests/test_packaging.py`; `pip install .` + `--help` smoke-tested locally and in CI |
| **B-6** | Suggestion review queue: `--suggest-masks` exports proposals for unmasked images | **done** | B-1, E-vision | For `no_mask` images with a vision suggestion: `<out_dir>/suggestions/<stem>.suggestion.{mask.png,png,json}` (proposal drawn without the approval-gated `to_mask`); never read back in the same run — approval = human copies the mask to a sidecar and re-runs |
| **B-7** | Batch mask-authorization policy (owner decision, option B) | **done** | owner, E-vision | Owner approved (D-10): explicit per-run `--authorize-suggested-masks` (off by default) lets a vision suggestion become the working mask for an unmasked image; sidecar always wins; `--min-suggestion-confidence` filters regions; mask persisted at `<out>/suggested_masks/<stem>.mask.png` via the blessed `to_mask`; report records `mask_source` per output + flag values in `knobs` |
| **B-8** | Review/remask app: compare pages one-by-one, flag, draw the mask, auto-mask, re-run | **done** | B-1, B-6, D-10 | `redraw-review <in_dir> -o <out_dir>` (D-11: local web app, stdlib only, port 5014 — renumbered 2026-12-29, 5011 is the video slot): `app.py` HTTP shell + `review.html` (brush/eraser with size slider, lasso ±, undo/reset/save, ✨ auto-mask, ✓/✗ flags, result peek, Run page with prompt, Run all) over `review.py` session + `masktools.py`; 209 tests incl. HTTP-level app tests; browser smoke pending owner |
| **B-9** | Edited-mask loop closes into the CLI | **done** | B-8, B-1 | Masks saved by the app live at `out_dir/edited_masks/`; `_find_mask` precedence **edited > sidecar > vision-authorized** so CLI re-runs reproduce app results (skip-if-verified works across both); `--prompt` now reaches the Kobold payload too; `report.json` records `url` |

## D. Integration (CP-3) — owner breakpoint first

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **I-1** | Owner decides: separate slot/port vs reuse Translator port for redraw API | **done** | owner | Decided here per owner delegation (D-5/D-6): **separate standalone slot**, default `127.0.0.1:5010`, token optional; `--port` overrides |
| **I-2** | HTTP API: `POST /api/redraw`, `GET /api/extra/version` health, optional token, CORS | **done** | I-1, B-1 | `redraw_harness/server.py` (`RedrawSlot` + `python -m redraw_harness.server`), 12 local tests: health/CORS/auth/job/error-mapping; wiring stays pending I-1 |
| **I-3** | nh-dw-2.0 call site (extension invokes local redraw like it invokes translation) | **done (external)** | I-2 | Implemented in the *other* repo (`freeforall1932-design/nh-dw-2.0` PR #64 @ `9747646`, reported 2026-12-21 and spot-verified from this repo): Redraw URL+token settings field (single token bound to current URL, placeholder `http://127.0.0.1:5010`), health-gated run button (URL+token change invalidates), explicit user-chosen image+mask uploads only, `.redrawn.png` downloads source untouched, status-specific error fallbacks (400/401/413/422/502/500) behind server `error` JSON, user-supplied masks only (no auto-masking; server defaults `context_px=64`/`margin_px=0`/`feather_px=0.0`), direct fetch/no new host permissions; TS/webpack + 49 focused tests reported green there. Live E2E still pending CP-5 (owner GPU + SD model) |

## E. Evidence (CP-5 / CP-6)

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **V-1** | Synthetic damage fixtures: bars, blur, mosaic (incl. irregular masks) | **done** | — | `fixtures.py`: mask-scoped damage (outside byte-identical), deterministic seeds, ellipse/polygon blobs; `default_specs()` matrix |
| **V-2** | GPU benchmark: quality + peak VRAM vs <15 GB target | **blocked** | CP-1, owner GPU | Runner + scoring prepared (`benchmark.py`: inside-mask PSNR/MAE vs pristine, `changed_outside` must be 0, JSON report); `peak_vram_mb()` returns None without torch+CUDA — live numbers need the owner's GPU. Sandbox probe 2026-12-16: ports 5001/8188/5010 closed, no `nvidia-smi` → cannot run here |
| **V-3** | Aletheia Lens baseline run on the same fixtures | **blocked** | V-1, Windows | CP-6 — Windows-only releases with bundled models; not runnable in this Linux sandbox (and D-1 forbids model downloads here) |

## F. Process

| ID | Item | Status | Depends on | Notes |
|---|---|---|---|---|
| **P-1** | `.venv` + `requirements.txt` documented in README | **done** | — | `Pillow>=10.0`, venv git-ignored |
| **P-2** | CI job running the project's own tests | **done** | — | `.github/workflows/redraw-harness.yml` (paths-filtered): pip install the package on Python 3.11/3.12/3.13, full offline suite, `redraw`/`redraw-slot --help`, config-load check; complements the repo-wide skills-gate |
