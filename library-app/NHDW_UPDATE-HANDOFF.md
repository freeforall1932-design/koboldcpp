# NHDW_UPDATE-HANDOFF — consolidated nh-dw-2.0 update plan (2026-12-29)

`freeforall1932-design/koboldcpp` (this repo) → `freeforall1932-design/nh-dw-2.0`.
One plan for everything the extension still has to wire or align:

1. **new slot templates** — video-enhancer (5011) and manga-picture-upscale /
   image upscaling (5012), with the sorter (5013) included for completeness;
2. **the librarian new feature** — Librarian `Chat` tab / "Lost Classic" +
   delegated `Task` mode (nh-dw plan §5, Phases 9–10), aligned against the
   backend this repo already ships;
3. **the hardening fixes** from the 2026-12-benchmark review of this repo
   (tokenless public tunnels, wildcard/reflect-anywhere CORS, non-constant-time
   token compares, non-loopback binds without a token), sequenced so neither
   side breaks the other.

Companion docs (unchanged, still normative where they overlap):

| Doc | Owns |
|---|---|
| `library-app/NHDW_HANDOFF.md` | model menu + context/VRAM budget contract (§1–5) |
| `library-app/NHDW_WIRING.md` | detailed sorter + upscaler request/response contracts (§3–4) |
| `manga-picture-upscale/INTEGRATION.md`, `redraw-harness/INTEGRATION.md` | per-slot contracts |
| nh-dw `docs/plans/LIBRARIAN_AND_MULTIROOT_PLAN.md` | nh-dw-side roadmap (Phases 7–12); §1.2/§1.4 need the amendments in §6.4 below |

**Ownership boundary (unchanged):** nh-dw-2.0 owns the MV3 extension,
`library.html`, and the on-disk `.jsonl` schemas. This repo owns the Colab
backend (`colab.ipynb`, `koboldcpp.py` whitelist), the headless
`librarian.py` batch sidecar, and the six HTTP slots. No duplicate extension
is built here; no slot logic moves there. Chrome tree first — the Firefox
tree has no library feature at all today, so Firefox parity is explicitly
out of scope for this plan.

---

## 1. Connection map — every template as of 2026-12-29

Verified against nh-dw `main` @ `aec7b14` and this repo @ `2323b68c`.

| Template / slot | Port | nh-dw client module | Probe (identity gate) | Auth header | Settings storage (all `*.TokenUrl`-bound) | Status |
|---|---|---|---|---|---|---|
| KoboldCpp core | 5001 | *(future)* `koboldClient.ts` (nh-dw plan Phase 9) | `GET /api/extra/version` → caps (`llm`,`vision`,`embeddings`,`jinja`) | `Authorization: Bearer <ApiPassword>` | via `KCPP_ENDPOINT_JSON` paste | Chat/Task only; not called for slots |
| Translator (`webui.py`) | 5002 | `translatorEndpoint.ts`, `translatorJobs.ts`, `webUiApi.ts` | same path → `{result:"MangaTranslator", slot:"translator"}` (+ legacy `/api/info`) | `X-Translator-Token` | `libraryTranslator{Url,Token,TokenUrl}` | **Wired** |
| Librarian (`webui.py --librarian`) | 5005 | `librarianEndpoint.ts` | same path → `slot:"librarian"` (wrong-slot detection) | `X-Translator-Token` (same server flag) | `libraryLibrarian{Url,Token,TokenUrl}` | **Wired** (search-only) |
| Redraw slot | 5010 | `redrawEndpoint.ts` | same path → `{result:"RedrawHarness", slot:"redraw", version}` | `X-Redraw-Token` | `libraryRedraw{Url,Token,TokenUrl}` | **Wired** |
| Video-enhancer slot | 5011 | — | `{result:"RealVideoEnhancer", slot:"video-enhancer", version}` | `X-Video-Enhancer-Token` | — | **Not wired** (§3 below) |
| Manga-picture-upscale slot | 5012 | — | `{result:"MangaPictureUpscale", slot:"manga-picture-upscale", capabilities:{…}}` | `X-Manga-Upscale-Token` | — | **Not wired** (§4) |
| Library sorter slot | 5013 | — | `{result:"LibrarySorter", slot:"library-sorter", capabilities:{…}}` | `X-Library-Sorter-Token` | — | **Not wired** (§5) |

Mechanics every change below must respect:

- Fetches run from the extension library page (`chrome-extension://<id>`).
  Manifest `host_permissions` deliberately exclude localhost/tunnel hosts
  (guarded by nh-dw `test/manifest.test.js`), so **CORS preflight from the
  extension origin is on the critical path** for every slot, and a custom
  token header triggers it. The fix is server-side allowlisting
  (`--cors-origin chrome-extension://<id>`), never broader host permissions.
- nh-dw already implements the right client pattern for wired slots:
  per-slot URL+token storage, **token bound to its URL** (changing the URL
  clears the token), `credentials:"omit"`, `redirect:"error"`, status-specific
  errors, and 401 messages that already say *"Enter the token from --token
  in Settings."* New endpoint modules must copy this pattern, not invent one.
- Probes send the token when one is configured; all `/api/*` routes —
  including the probe itself — require it when set. Identity mismatch or a
  wrong-slot URL must keep failing closed with the existing messages.

## 2. Hardening alignment — the review fixes, sequenced both-sides-safe

Findings being fixed (2026-12-29 review of this repo): translator Colab cell
tunnels 5002/5005 publicly with **no token parameter at all**; `webui.py`
defaults `--bind 0.0.0.0` with an optional token; redraw reflects **any**
`Origin` and has no `--cors-origin` option; video/manga default to
`Access-Control-Allow-Origin: *` justified as "token-gated" while tokens are
optional; token compares are `==` in translator/video/redraw (sorter/manga
already use `hmac.compare_digest`); only the sorter refuses a tokenless
non-loopback bind.

Compatibility rules for the whole sequence:

- Headers, probe payloads, `{"error":…}` shapes, `?token=` acceptance, and
  the legacy `/api/info` fallback **do not change** during the transition.
- Defaults flip **last** (Phase D), after both sides shipped. Until then the
  wildcard/echo behaviour remains reachable only as today; every new
  restriction is additive (allowlist option, warning, constant-time compare)
  or opt-in (`--token` actually passed).
- Rollback at every step is a flag: each slot ends the sequence with an
  explicitly-named insecure opt-in (translator's `--allow-any-origin` is the
  precedent) so a mid-session user on an old extension is never stranded.

### Phase A — pin the contract (both repos, no behaviour change)

- koboldcpp: assert in each slot's HTTP contract tests the exact probe
  payload (`result`/`slot`/`version`), 401-with-token-set behaviour, and
  `OPTIONS` → 204 shape.
- nh-dw: existing endpoint-module tests already pin probe identity and
  wrong-slot rejection; add the same pins for any payload field Phase B–D
  touches (none expected — that is the point of pinning first).

### Phase B — server-side hardening, additive only (koboldcpp)

- All slots: `hmac.compare_digest` for token checks (translator
  `webui.py` `_auth_ok`, video `server.py`, redraw `server.py`).
- Redraw: add `--cors-origin` (repeatable) + config support; when an
  allowlist is configured, echo only listed origins (never reflect arbitrary
  `Origin`); keep today's behaviour when none is configured (Phase D flips it).
- Video/manga/sorter mains: warn loudly on a tokenless non-loopback bind
  (sorter already refuses — keep its refusal, align the message text).
- Translator: Colab cell gains a `TranslatorToken` param wired to `--token`
  (parity with cells 9/11/13/15), and the cell warns when tunnelling with an
  empty token. `--bind` default stays `0.0.0.0` until Phase D.

### Phase C — nh-dw minimum (nh-dw only)

- Library settings: display this extension's origin
  (`chrome-extension://<own-id>`, from `chrome.runtime.id`) with a copy
  button, labelled as the value to paste into the Colab `CorsOrigins` field.
  This is the only client change the hardening needs for wired slots.
- No endpoint module changes. Token fields/bindings/401 copy already exist.

### Phase D — notebook wiring + default flips (coordinated)

- `colab.ipynb`: add `CorsOrigins` params to the redraw/video/manga/sorter
  cells (only the translator cell has one today) and pass them through;
  add `--cors-origin` to the **KoboldCpp core launch** too — required by the
  Chat feature (§6.1, R1), not by any wired slot. Print per-slot
  "paste this URL + this token into nh-dw Settings" lines.
- Flip defaults, both repos released first: slots answer CORS allowlist-only
  (translator behaviour becomes the house behaviour); translator default
  bind → `127.0.0.1` (cloudflared forwards to localhost, tunnels unaffected);
  tokenless non-loopback bind → refused on every slot (sorter precedent).
- Changelog/HANDOFF notes in both repos, including the escape-hatch flag
  spelling per slot.

### Phase E — verification (combined session, extends `NHDW_WIRING.md` §6)

Compat matrix, old extension ↔ new server and new ↔ new, per wired slot:
token set / unset × preflight from extension origin × probe wrong-slot ×
401 message × job submit + file download. Plus: tokenless public tunnel must
now be either refused (bind) or loudly warned (notebook) — never silent.

---

## 3. New slot: video-enhancer (5011) — wiring plan

No nh-dw client exists and no wiring doc exists yet; `video-enhancer/RESEARCH.md`
only notes the slot can be spoken to. The server contract is already frozen in
`video_enhancer/server.py`'s module docstring — this section turns it into a
wiring brief in the same shape as `NHDW_WIRING.md`. It is deliberately scoped
in two steps because the extension is a gallery *downloader*: uploading a
downloaded video back to a slot is a different commitment speculatively
included in step V2, not assumed in V1.

**Contract (as shipped):** probe `GET /api/extra/version` →
`{result:"RealVideoEnhancer", version, slot:"video-enhancer"}` (instant, no
backend probing). `GET /api/presets` → every enum offered (RVE presets, model
filenames, preset→encoder mapping, `*_labeled` twins, `numbering_guide`).
`POST /api/lint` → `{findings, errors, warnings}` (200 with findings; 400 only
for a malformed body). `POST /api/build` / `POST /api/encode` → `{argv,
command, …}`; a plan that fails lint → 400 with findings attached. These three
execute nothing. Drive-thru: `POST /api/jobs` (multipart file + validated enum
fields only, never a command string; one concurrent job), `GET /api/jobs?id=`,
`GET /api/jobs/file?id=&name=`, `DELETE /api/jobs?id=`,
`GET /api/drive/info` (ffmpeg/NVENC/minterpolate/operator-backend
capabilities), `POST /api/model-probe`. Errors `{"error": …}` with
400/401/404/405/413/500. Auth: `X-Video-Enhancer-Token` (or `?token=`), or
`Authorization: Bearer`.

- **V0 — freeze (koboldcpp, docs+tests only).** Fix the server docstring's
  stale CORS line ("origin echoed") to match `cors_origin_value`
  (Phase B/D behaviour). Pin probe/presets/lint/build/encode payloads in
  `tests/test_server.py`. Respect `tools/twin_sync.py`: video and
  manga-picture-upscale are contract twins — any envelope change lands in
  both or neither.
- **V1 — plan-builder client (nh-dw).** New `src/library/videoEndpoint.ts`
  cloned from `redrawEndpoint.ts`'s shape: `libraryVideo{Url,Token,TokenUrl}`
  storage, URL/token normalizers identical in spirit, probe with identity
  check, `presets()` driving a small form (enum selects from the payload, not
  hardcoded — the `*_labeled` twins exist for the human labels), `lint()`,
  `build()`/`encode()` showing the resulting command for copy/execution on
  the operator host. Gate the tab on probe success; gate the drive-thru
  section (if shown at all) on `GET /api/drive/info`. No file upload in V1.
- **V2 — drive-thru jobs (owner decision, §8).** Only if the owner wants
  in-extension processing of downloaded videos: `POST /api/jobs` with the
  download blob, poll `GET /api/jobs?id=` (one concurrent job — queue in UI),
  download via `/api/jobs/file`, `DELETE` to cancel. Size/timeouts need their
  own budget discussion (slot default upload cap is far above redraw's 64 MB
  client message; the client must read its limit from `/api/drive/info` or
  health rather than hardcode one).
- **Tests:** nh-dw mock-fetch tests per module (probe identity, wrong-slot,
  401 with/without token, lint-400 surfacing findings, presets rendering);
  koboldcpp side already covers server contracts offline — V0 pins are the
  cross-repo fixture both suites assert against.

## 4. New slot: manga-picture-upscale / image upscaling (5012) — wiring plan

Already briefed: `manga-picture-upscale/INTEGRATION.md` is normative and
`NHDW_WIRING.md` §4 + §2 give the session shape. Restated as a checklist so
this handoff is self-contained; no re-litigation of the contract.

- **Client:** new `src/library/upscaleEndpoint.ts`, same cloned shape as
  redraw (`libraryUpscale{Url,Token,TokenUrl}`, `X-Manga-Upscale-Token`,
  probe identity `{result:"MangaPictureUpscale", slot:"manga-picture-upscale"}`).
- **Capability gating (from health/`/api/extra/version`):**
  `still_image_upscale` / `strip_slicing` / `upload_download` → show the
  feature; `learned_models_runnable` true → offer model names, false → offer
  the resize (lanczos) path only and label it a resize, never an upscale.
- **Flow:** user-selected page(s) the extension already holds (tab fetch /
  downloaded blobs — no new download machinery) → `POST /api/upscale`
  (multipart; operator-configured template server-side — the caller never
  supplies a command, path, or model location) → processed blob(s) back;
  strip mode and batch/CBZ per `INTEGRATION.md` §"Upscale request". Result
  is saved as a new file, never over the source (redraw precedent).
- **Errors:** surface `{"error":…}` verbatim by status — 400 caller mistake,
  401 token (existing copy pattern), 413 too large (read the cap from health,
  don't hardcode redraw's 64 MB), 502 operator backend/FFmpeg failure.
- **Sequencing with sorter:** wire both in one nh-dw session per
  `NHDW_WIRING.md` (shared probe/token/UI patterns), but as two endpoint
  modules/two test files — settings, tokens, and routes stay per-slot
  ("Do not merge settings, tokens, or routes between them" — WIRING §0).
- **Tests:** mock-fetch probe/gating/413/502 tests in nh-dw; koboldcpp
  `tests/test_server.py` HTTP contract tests already pin the server side.

## 5. Sorter slot (5013) — status pointer (no new plan)

Fully briefed in `NHDW_WIRING.md` §3 (sort/mihon restore-ready backup,
classify, yes/no review queue, media review queue; `media_folder_sort`
always `false` by design — a phone cannot hand over a local folder) and the
Phase 0 surface in `NHDW_HANDOFF.md` §5 (`<sorter>/start`, `/api/doctor`,
taxonomy sidecars). This handoff adds only: (a) its token/CORS/bind behaviour
goes through §2 Phases B/D like every slot (it is already the strictest —
refuses tokenless non-loopback — so it only gains compare_digest parity
checks and the notebook `CorsOrigins` param); (b) nh-dw wiring order vs
upscaler is §4 above; (c) the Phase 0 gate (one real-device pass, numbers in
`library-app/WORKLOG.md` via `tools/phase0_report.py`) remains the
precondition for trusting sorter outputs, independent of wiring.

## 6. Librarian new feature — Chat / "Lost Classic" / delegated Task

Three different things share the name *librarian*; keep them separate:

- **(a) Librarian slot 5005** — search-only HTTP API. Shipped, wired (§1).
- **(b) Librarian Chat/Task feature** — nh-dw `library.html` Chat tab calling
  **KoboldCpp core 5001 directly** (plan §5, Phases 9–10). Not yet in nh-dw
  code (no `koboldClient.ts`/`softRank.ts`/`librarianTask.ts` in the tree).
- **(c) `librarian.py` CLI** — this repo's batch backend reading/writing
  nh-dw's on-disk schemas. Shipped; the reference implementation whose
  semantics (b) must match.

### 6.1 Frozen cross-repo contract for Chat/Task (both sides, already agreed — restated)

From `NHDW_HANDOFF.md` §2–3 (backend) and nh-dw plan §5.2–5.3 (client);
neither side may unilaterally change a row:

| Rule | Value |
|---|---|
| Every image in any request | ≤448 px longest side, JPEG q85 — file paths **and** pack bytes, both directions (extension OffscreenCanvas / thumb derivatives only, never raw pages) |
| Images per call | Chat scoring ≤4 · backend index ≤5, find ≤4, describe ≤1 |
| Transport | `stream:true` SSE, accumulate `delta.content` (defeats Cloudflare ~100 s 524); never a silent non-streaming call |
| Context discipline | Chat: system + last ~10 turns. Task: TS-owned blackboard summary ≤2,500 tokens + current slice/4 images per call; library size never enters one context (filter → recall → rerank windows ≤200 → vision) |
| Retrieval semantics | Hard `MUST`/`MUST_NOT` bitset first; uncertain memories are weighted soft tags/IDF soft-OR (a missing guessed tag never eliminates a row); negative inference belongs in `MUST_NOT` (e.g. "not full color") |
| Embeddings | one `/v1/embeddings` call per query (snowflake co-loaded, ~33 MB); cosine ranking local over `<site>.vecs.jsonl`; zero context cost |
| Visual pre-check | canvas chroma gate before spending VLM calls (nh-dw plan §1.4 thresholds: cover saturation >0.10 and interior <0.04 reads as "colored cover, monochrome interior"); verified traits persist to `visual-tags/<site>.jsonl` keyed `<site>:<id>` |
| Tool protocol | native OpenAI `tools` only when `/api/extra/version` reports `jinja:true`; otherwise the structured-action JSON schema (`refine_weights`/`inspect_covers`/`inspect_samples`/`ask_user`/`finish`) — every GGUF works |
| Task budgets (starting defaults) | 8 LLM rounds / 32 cover checks / 10 sample-pack checks, `Pause`/`Steer`/`Stop`, checkpointed to IndexedDB (`TaskRunState`) so a tab reload resumes |
| Model menu | `NHDW_HANDOFF.md` §1 is normative (dropdown opens **Library Sort 8B**, Find 8B second; abliterated Qwen3-VL-8B Q6_K + mmproj-Q8_0; Gemma E4B is the *former* default) |

### 6.2 Backend inventory (this repo, shipped)

`librarian.py`: `index` (visual-tags sidecar), `find` (offline
`--author/--genre/--status` filters over `.full.jsonl`, stage-1.2
`find --recall N` + `--image` describe→embed→recall, ≤448 px pack-page
resize proven by test), `embed` → `<site>.vecs.jsonl` (stage-then-promote,
resumable), `tags`/`describe`/`chat`; `.full.jsonl` adapter per nh-dw PR #60
contract (authors/genres/status/thumb_path, positional rows authoritative);
tolerant `.pack` reader (dual header shapes). Colab: embeddings co-loaded by
default, presets per §6.1 last row. **No backend feature work is required for
Chat/Task to start** — the gaps are R1–R5 below, all alignment, plus the
still-pending real-device pass (`library-app/WORKLIST.md` P0/P1).

### 6.3 nh-dw-side inventory (their repo, shipped vs planned)

Shipped: `.full.jsonl` export (`fullCatalogExport.ts`), catalog skip rules
for `.full.jsonl`/`.vecs.jsonl`/`*.tmp`, thumb cache, slots (§1).
Planned (their plan §6): Phase 7 multi-volume, Phase 8 Sources/slices/sample
packs, Phase 9 `koboldClient.ts` + Chat + `softRank.ts`, Phase 10
`librarianTask.ts` + `visualVerify.ts` + visual-tags writing. Suggested
module mapping for their sessions: Phase 9's `koboldClient.ts` must reuse
the §1 client pattern verbatim (token-URL binding for the core
`ApiPassword` bearer, `credentials:"omit"`, SSE reader with body-timeout
re-arm as in `webUiApi.ts`), and capability pills come from the probe —
`vision:false` disables visual stages rather than degrading silently.

### 6.4 Reconciliations — stale or conflicting statements to fix while wiring

- **R1 — core CORS assumption.** nh-dw plan §1.2 states KoboldCpp answers
  preflights with `Access-Control-Allow-Origin: chrome-extension://<id>`
  (i.e. reflects any extension origin). This fork's `koboldcpp.py` (PR #7)
  allows same-origin or an explicit `--cors-origin` allowlist only — it never
  reflects arbitrary origins. Consequence: Chat (surface b) needs the Colab
  KoboldCpp launch to receive `--cors-origin chrome-extension://<id>`
  (Phase D adds the notebook param) and nh-dw plan §1.2 must be amended to
  say so. The zero-`host_permissions` invariant itself is unchanged.
- **R2 — sidecar naming.** nh-dw plan §5.2's funnel diagram says
  `captions/<site>.jsonl`; §1.4/Phase 10 and this repo's writer say
  `visual-tags/<site>.jsonl`. Freeze **`visual-tags/`** as canonical
  (key `<site>:<id>`, contract fields in `library-app/README.md`
  "Cross-repo data contract"); amend §5.2's diagram.
- **R3 — `.pack` shape freeze.** nh-dw Phase 8 writer has not landed (no
  `samplePack.ts`); this repo's reader is deliberately tolerant of two
  header shapes. Freeze one layout (128-byte JSON header: offsets table
  form) *before* Phase 8 ships, then validate `pack_slice` against real
  writer output including shard directories (`WORKLIST.md` P1 open item).
  Phase 10 sample-stage checks depend on this; cover-only Task mode does not.
- **R4 — endpoint paste/auth.** Plan §1.2's paste parser (bare URL or full
  `KCPP_ENDPOINT_JSON:` line, `api_key` extraction) must match what the
  notebook actually prints today and the fork's password semantics
  (empty primary password = public generation routes; a configured
  `ApiPassword` requires the Bearer). Reuse the §1 token-URL binding for
  the core token too — a pasted tunnel URL from a previous Colab session
  must never silently carry its old token.
- **R5 — superseded menu/default text.** nh-dw plan §1.1/§1.4 still describe
  the Gemma preset as default and the old preset names. Amend to point at
  `NHDW_HANDOFF.md` §1 instead of restating values (single source of truth,
  no second copy to drift — the failure mode behind §2's doc-count fixes).

### 6.5 Sequencing vs the hardening phases

Chat/Task UI work (nh-dw Phases 9–10) may proceed against a local/loopback
backend at any time, but a *public-tunnel* Chat session is only supported
after Phase D (core `--cors-origin` param + slot defaults flipped). Phase 8
packs (R3) gate only the sample-page stage of Task mode, not cover search.
The P1 interop checklist in `library-app/WORKLIST.md` (first real data-root
run, bearer interop, `--batch 4` prompt parity vs OffscreenCanvas batches)
is the acceptance test for (b)↔(c) parity and stays open until run for real.

## 7. Consolidated PR sequence

koboldcpp (this repo; merge-commit only, per `UPSTREAM-SYNC-RULES.md`):

| # | Scope | Depends on |
|---|---|---|
| K1 | Phase A pins + Phase B additive hardening (compare_digest ×3, redraw `--cors-origin`, translator Colab `TranslatorToken`, tokenless-bind warnings, video docstring CORS line) | — |
| K2 | Phase D notebook params (per-cell `CorsOrigins`, core `--cors-origin`) — no default flips yet | K1 |
| K3 | Phase D default flips + escape-hatch flags + HANDOFF/CHANGELOG notes | K1, N2 shipped |
| K4 | Independent fixes (below) — any order | — |

nh-dw-2.0 (their sessions; Chrome tree):

| # | Scope | Depends on |
|---|---|---|
| N1 | Phase C: extension-origin display in library settings + copy | — (tiny, do first) |
| N2 | Phase A pins for wired slots (mostly exists) | — |
| N3 | `upscaleEndpoint.ts` (§4) + `sorterEndpoint.ts` (`NHDW_WIRING.md` §3) | WIRING briefs (exist) |
| N4 | `videoEndpoint.ts` V1 plan-builder (§3) | V0 freeze (K1) |
| N5 | Chat/Task Phases 9–10 + plan amendments R1/R2/R5 (§6) | K2 for public-tunnel use; R3 before sample stage |
| N6 | Phase D client verification (no code expected beyond error copy if any) | K3 |

**Parallel track (no cross-repo coupling, land independently):** video CLI
`split --execute` NameError fix + execute-path tests; repo-wide pyflakes in
CI; root sync-tool suites (`test_sync_preflight/test_sync_triage/
test_conflict_report`) wired into a workflow with correct path filters;
manga-picture CI apt-installs ffmpeg (live tests currently always skip);
translator test-shim `sys.executable` shebang; redraw-review port 5011→5014
collision with the video slot; stale test-counts in living docs; sorter
cover-download redirect hardening (reuse the origin-bound opener).

## 8. Open decisions for the owner

1. **Video V2 scope:** plan-builder only (V1), or in-extension drive-thru
   uploads of downloaded videos (V2)? Sizes/timeouts/queueing UX differ.
2. **`.pack` header shape** (R3): freeze this repo's reader-tolerant dual
   form down to one layout before nh-dw Phase 8 writes files.
3. **Context default:** `CustomCtxSize` 16384 (index/find headroom) vs
   32768 (Task/`--jinja` loops) per preset — backend-only choice, extension
   unaffected (§6.1 budgets are ctx-independent), already flagged in
   `NHDW_HANDOFF.md` §4.
4. **Notebook token UX:** user-typed `*Token` params (current pattern on
   cells 9/11/13/15) vs auto-generated printed once per session — affects
   every cell incl. the new translator one; pick one house style in K1.
5. **Firefox:** library/slot features remain Chrome-only until a parity
   port is scheduled; nothing in this plan should widen that gap silently.

## 9. Verification checklist (combined session, extends `NHDW_WIRING.md` §6)

- [ ] Phase A pins green on both repos for translator/librarian/redraw.
- [ ] K1: tokenless loopback still works everywhere (back-compat);
      wrong-token → 401 on every `/api/*` incl. probe; preflight from the
      extension origin → 204 with allowlist echo, no reflection without one.
- [ ] N1: origin shown in settings matches `chrome.runtime.id`; pasting it
      into Colab `CorsOrigins` makes a tokenless probe succeed from
      `library.html` (both wired slots).
- [ ] K2/N3/N4: upscaler + sorter + video V1 tabs appear only when their
      probe identity matches; capability gates hide learned-model/video
      actions correctly; `media_folder_sort` never offered over HTTP.
- [ ] K3 flips: wildcard gone by default on every slot; tunnelled probes
      with token succeed, without token fail with the *existing* 401 copy;
      escape-hatch flag restores old behaviour (documented rollback drill).
- [ ] Librarian (surface b): Chat against a public tunnel works only with
      core `--cors-origin` set (R1); ≤448 px / ≤4 images / SSE assertions
      from `NHDW_HANDOFF.md` §3 hold in the extension's outbound requests;
      batch-prompt parity vs `librarian.py --batch 4` (WORKLIST P1).
- [ ] First real interop run (WORKLIST P1): real nh-dw data root →
      `index` → `library.html` accepts `visual-tags/` sidecar; `.pack`
      sample check only after R3 freeze + real Phase 8 writer output.

