# PLAN — redraw-harness

**Status:** CP-0…CP-4 + **CP-7 review app** done; **CP-3 API + CP-5 fixtures/runner prepared**; standalone hardened — config file (B-4), pip install with console scripts (B-5), suggestion review queue (B-6), per-run mask authorization (B-7/D-10), browser review/remask app (B-8/B-9, D-11/D-12), GitHub Actions CI (P-2) — 209 tests on fake endpoints; slot/port decided (D-5…D-7); remaining: nh-dw wiring (I-3), GPU benchmark (CP-5), Aletheia baseline (CP-6), owner browser smoke of the review app · **Worklist:** [BACKLOG.md](BACKLOG.md) · **Research:** [RESEARCH.md](RESEARCH.md)

**Date checked:** 2026-12-16 · **Owner of execution:** Arena agent session · **This repo role:** in-repo companion under `workbench/projects/redraw-harness/`

Checkpoint states are `todo`, `doing`, `done`, `blocked` or `human` (human = needs
the owner's sign-off before the box can be ticked). A checkpoint's gate must pass
before the next one may start.

| CP | Checkpoint | Owner | Depends on | State | Gate (pass = next CP may start) |
|---|---|---|---|---|---|
| CP-0 | Foundation bootstrap | Agent | — | done | `redraw_harness` package imports; 45 unit tests green (`python -m unittest discover -s tests -t .`); repo gates green; PLAN/BACKLOG committed |
| CP-1 | Real endpoint adapters + sequential scheduler | Agent | CP-0 | done | KoboldCpp and ComfyUI adapters implement `InpaintEndpoint` against their documented local APIs; fake-server tests cover unavailable endpoint, timeout, bad payload, cancellation; no live model claim — **evidence:** 75/75 tests incl. `tests/fake_server.py` scripted HTTP; contracts pinned from `koboldcpp.py` @ `47d41564` (`sd_build_gen_payload` L3310, response `{"images":[…]}` L9569) and ComfyUI `server.py`/`nodes.py` @ `3c786618` (`/upload/image` L538, `/prompt` L1166, LoadImage `mask = 1 − alpha` L1797); live call still unverified |
| CP-2 | Batch folder CLI (feed folder → get folder) | Agent | CP-1 | done | `python -m redraw_harness.cli <in_dir> -o <out_dir>` processes a folder of images + masks, writes per-file reports, skips verified outputs on re-run, never writes sources; end-to-end test on a fixture folder — **evidence:** 84/84 tests incl. `tests/test_cli.py`: sidecar discovery (`x.mask.png`/`x_mask.png`/`masks/`), sha256 skip-if-verified + tamper→reprocess, `--force`, failure isolation, unavailable-endpoint report, refuse-same-dir, sources byte-identical; live call still unverified |
| CP-3 | Integration surface for nh-dw-2.0 / KoboldCpp | Human + Agent | CP-2 | blocked | A local HTTP API shaped like the existing Translator-slot pattern (`/api/extra/version` health, optional token, CORS for extension origins) so the extension can call redraw like it calls translation; owner confirms slot/port before any wiring — **prepared + decided:** slot/port decision made here per owner delegation (D-5/D-6: standalone process, default `127.0.0.1:5010`, token optional); `server.py` (`RedrawSlot`) implements the full contract with 12 local tests; cross-repo contract published in [INTEGRATION.md](INTEGRATION.md); remaining work is I-3 (extension side, other repo) |
| CP-4 | Optional vision/planner layer | Agent | CP-1 | done | Vision URL only *suggests* masks/prompts; suggestions never auto-apply (README preservation contract §2); unavailable vision must not block inpaint — **evidence:** `vision.py` (`VisionSuggester` over `/v1/chat/completions`, suggestion→mask only via post-approval `to_mask`) + CLI `--vision-url` records suggestions/`vision_error` in `report.json`; tests prove dead vision URL still yields exit 0 + verified outputs and a live suggestion outside the sidecar mask is **not** applied; 101/101 green |
| CP-5 | Real benchmark: bars / blur / mosaic quality | Human + Agent | CP-1 | blocked | Needs the owner's GPU + checkpoints: synthetic damage fixtures, plausible-redraw scoring, measured peak VRAM against the <15 GB target — **prepared:** `fixtures.py` (mask-scoped bar/blur/mosaic + irregular ellipse/polygon blobs, deterministic seeds) and `benchmark.py` (inside-mask PSNR/MAE vs pristine, `changed_outside` must be 0, JSON reports, `peak_vram_mb()` = None without torch+CUDA) with 15 local tests; live quality/VRAM numbers remain unmeasured |
| CP-6 | Aletheia Lens baseline comparison | Human | CP-5 | blocked | Run the packaged Windows tool on the same fixture folder; compare coverage/quality/preservation — not runnable in this Linux sandbox |
| CP-7 | Review/remask app (compare one-by-one, flag, redraw the mask, re-run) | Agent | CP-2, CP-4 | done | `redraw-review <in_dir> -o <out_dir>` serves a local browser UI: page-by-page original↔result compare, ok/wrong flags, brush (size control)/eraser/lasso drawing over the mask, vision auto-mask, "Run page" with a prompt, "Run all" through the batch CLI — **evidence:** 209/209 tests incl. `masktools` pixel tests, `review` session tests, and HTTP tests of the app itself (magnet-excavator pattern); `review.html` passes `node --check`; entry point `redraw-review` installed via pyproject; browser appearance needs an owner smoke (no display in sandbox) |

## Architecture (frozen for CP-0/CP-1)

```text
approved mask (user) ──► expand(margin) ──► feather(inside-only)
original ──► canonicalize (EXIF→RGBA) ──► crop(mask bbox + context, read-only)
                                              │
                                     InpaintEndpoint.generate(crop)
                                              │
full-size canvas ◄── paste generated at box (context discarded)
        │
apply(base, canvas, editable-mask)   # Image.composite: outside = original bytes
        │
verify(base, result, approved)       # zero decoded-pixel diffs outside → else raise
        │
lossless PNG (separate path; source never opened for write)
```

Key invariants, each pinned by a test in `tests/`:

1. **Outside-mask pixels are byte-identical after decode** — proven against a
   deliberately hostile `RogueEndpoint` that scribbles the entire crop.
2. **Margin is explicit** — `margin_px=0` by default; widening requires passing
   the parameter (test: pixel 2px outside mask unchanged at 0, changed at 3).
3. **Feather can only shrink** — `feather_inside` = blur ∩ original mask,
   asserted elementwise `<= mask` for several radii.
4. **Verification gates output** — `PreservationError` before any file write;
   `repair_file` refuses same-path output and re-verifies pre-write.
5. **Empty/wrong-size masks and wrong-size endpoint payloads fail loudly.**

## Decision log

| ID | Decision | Date | Rationale |
|---|---|---|---|
| D-1 | **Pillow-only dependency** (Python 3.11 stdlib otherwise; no numpy) | 2026-12-16 | Owner delegated the pick with criteria: most versatile, compatible with KoboldCpp + nh-dw integration, standalone *and* embeddable, feasible/easy to implement, test, maintain. Pillow covers PNG/JPEG/WebP/BMP decode + lossless PNG export in one battle-tested wheel; endpoints exchange images over HTTP (JSON/base64 or multipart) where numpy buys nothing; pixel-diff runs on `ImageChops` C loops. numpy can be added later behind the same functions if CP-5 profiling needs it. |
| D-2 | Local-first: default endpoints are `127.0.0.1`; remote is opt-in and disclosed | 2026-12-16 | `config.example.json`; privacy contract in README §Two endpoint roles. |
| D-3 | Output format is PNG only, separate path, source immutable | 2026-12-16 | Preservation guarantee is about decoded pixels; JPEG re-encode would silently move every byte. |
| D-4 | `InpaintEndpoint` is a structural protocol (duck-typed), not a base class | 2026-12-16 | Adapters in CP-1 stay independent; fakes prove the contract without inheritance coupling. |
| D-5 | The redraw slot is a **standalone process** (`redraw_harness.server`), not folded into the KoboldCpp fork's `webui.py` | 2026-12-16 | Owner delegated the decision ("decide it here"). Both target repos consume redraw; neither should own it; standalone keeps the fork untouched and allows ComfyUI as a backend. Full rationale + contracts: [INTEGRATION.md](INTEGRATION.md). |
| D-6 | Slot defaults to **`127.0.0.1:5010`**, token optional (`--token`); nh-dw gets a third slot ("Redraw") next to Translator/Librarian | 2026-12-16 | 5001/5002 are taken (KoboldCpp / Translator); 5010 is a convention, `--port` overrides. Owner may rename the port later without breaking the contract (URL is configuration). |
| D-7 | Component name **redraw** (folder `redraw-harness`, package `redraw_harness`, slot id `redraw`, `/api/redraw`, `X-Redraw-Token`) | 2026-12-16 | Owner: "let's call it redraw" — one label for both downstream repo sessions. |
| D-8 | Config precedence **explicit flag > config file > built-in default**; `--config` accepted by both `cli` and `server` (slot block); unknown/invalid keys fail fast (exit 2) | 2026-12-16 | Applied via `argparse.set_defaults` before parsing so explicit flags always win; loader accepts flat CLI keys *and* the illustrative `config.example.json` blocks (B-4). The example file is load-tested so docs cannot drift. |
| D-9 | Install surface: `pip install .` → `redraw` / `redraw-slot`; requires-python **≥3.11**; CI matrix 3.11/3.12/3.13 on GitHub Actions | 2026-12-16 | tomllib in the packaging test sets the floor (D-1 keeps runtime Pillow-only); P-2 CI proves a fresh-environment install — the checks this sandbox cannot run (owner asked for GitHub-side install/tests). |
| D-10 | Batch authorization policy (option B): explicit per-run `--authorize-suggested-masks` may substitute the vision suggestion for a missing sidecar mask — **off by default**, sidecar precedence, `--min-suggestion-confidence` floor, full audit | 2026-12-16 | Owner: "Yes do recommendations B". Keeps the preservation contract's "never auto-apply without explicit authorization" literal: the flag *is* the authorization; `to_mask` remains the only suggestion→mask path (the flag counts as its recorded approval); every output carries `mask_source` and the report carries the knob values. |
| D-11 | Review app toolkit: **local web app** — stdlib `http.server` + one HTML page (`redraw-review`, port 5011), drawing ops executed server-side in `masktools` | 2026-12-16 | Owner asked for an app with auto-mask, lasso/highlighter with size control, compare-one-by-one, and a prompt on re-run ("create pr…"). Chosen over Tk/Qt to keep D-1 (zero new deps) and follow the house pattern (magnet-excavator's GUI): the backend is unit-tested headless, JS stays a thin input layer, and it runs in any browser on any OS. |
| D-12 | Review loop storage: edited masks at `out_dir/edited_masks/<stem>.mask.png` with CLI precedence **edited > sidecar > vision-authorized**; flags in `out_dir/review.json`; "Run page" persists the mask it used and upserts `report.json` | 2026-12-16 | Sources stay immutable (edits live under `out_dir`); later CLI runs reproduce app results because the mask file + report entry are the same artifacts; flags are review metadata, never inputs to repair. |

## What changed from the original brief

The brief's earlier handoff favored ComfyUI + Blink Universal Workflow + NoobAI
Inpainting ControlNet up front. This plan defers that to CP-1/CP-5: the
preservation contract and batch UX must be provable *before* any model is
downloaded, and the adapter interface keeps the model choice swappable. The
handoff stack remains the CP-5 candidate, not a CP-0 requirement.

## Not verifiable here

- Live KoboldCpp/ComfyUI calls, model quality, and peak VRAM (no GPU, no
  weights in this sandbox) — CP-1 tests use fake HTTP servers only.
- Aletheia Lens runs (Windows GUI package) — CP-6.
- Whether the owner wants a separate HTTP port/slot for CP-3 — **decided**
  (D-5/D-6: standalone slot, `127.0.0.1:5010`); what remains is I-3, the
  nh-dw extension call site, which lives in the *other* repo.
