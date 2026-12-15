# WORKLOG — chronological session log

Session spanned two days (sandbox was wiped between them): sync + first commits on 2026-12-03,
review pass + PR + docs on 2026-12-05. Branch: `arena/e3c891f5-koboldcpp` (fork of
`freeforall1932-design/koboldcpp@concedo`, itself synced to `lostruins/koboldcpp@concedo`).

---

### Step 1 — State audit (session start)
- Found workspace = pristine checkout at base `f41f621` ("updated readme", Oct 17), zero local commits.
- `colab.ipynb` present but 2 upstream commits behind the notebook at the user's link
  (`lostruins/koboldcpp@concedo`): missing "Official links" line + `MusicModel` dropdown (AceStep/YuE2).

### Step 2 — Upstream sync verification
- User's fork `concedo` synced with upstream: GitHub compare = `ahead_by:1315, behind_by:0` vs old base.
- Fetched `origin/concedo` (first fetch timed out but completed in background — beware),
  fast-forwarded the session branch: `f41f621 → 69dedbe` ("updated lite", Nov 22).
- Verified `colab.ipynb` blob `9373048a` == upstream byte-identical.

### Step 3 — Commit `7ad92f3`: colab endpoint capture
- Replaced raw `!./koboldcpp_linux …` launch line with a Python streaming launcher (same command):
  captures trycloudflare/localtunnel URL, prints banner + `KCPP_ENDPOINT_JSON:` line, writes
  `/content/koboldcpp_endpoint.json` + `/content/koboldcpp_public_url.txt` + `/content/kcpp_launch.log`,
  sets `KOBOLDCPP_ENDPOINT_URL`, status `starting→ready→stopped`.
- Added integration-doc cell (CORS facts verified in koboldcpp.py: per-origin ACAO `*`,
  methods/headers allowed; route table) + endpoint health-check cell.
- **Tested**: extracted the new block from the notebook and ran it against a fake
  `koboldcpp_linux` emitting the same tunnel lines — capture/banner/files/status all verified.
- Sandboxed machine has no `/content` (Colab-only path); test used `/tmp` substitution.

### — SANDBOX WIPE #1 —
- Workspace reverted to `f41f621`; commit survived on remote; restored via
  `git reset --hard origin/arena/e3c891f5-koboldcpp`.

### Step 4 — Commit `5ee924e`: library-app + Colab preset
- Researched current uncensored VLMs (HF): picked **prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2**
  (abliterated v2, 0-refusal captioning, Qwen3-VL vision + thinking, GGUF + mmproj-Q8_0, T4-sized).
  Alternatives logged in MODEL.md (HauhauCS Qwen3.5-4B/9B Uncensored-Aggressive, orcarouter Qwen3.8-27B).
- Created `library-app/`: `MODEL.md`, `README.md`, `config.example.json`, `librarian.py`
  (index/find/tags/describe/chat, stdlib-only), notebook preset `Library Vision 8B (Library)`
  (model + mmproj only, ctx 32768) + doc-cell note.
- **Mock-server test found & fixed 5 bugs**: `Path.suffix` on a str in sidecar discovery;
  `tags` command demanded a live endpoint; tuple unpacking in index loop; sample records
  colliding on one key (`::sample`); samples-branch resume filter using wrong record keys.

### Step 5 — Commit `66c1e6f`: hygiene
- Removed accidentally committed test artifact `library-app/find_results.json`; added `.gitignore`.

### — SANDBOX WIPE #2 (Dec 3–5 gap) — restored from remote again —

### Step 6 — Dec 5, commit `83f0d88`: review pass (7 fixes)
1. README quickstart used nonexistent `--all` flag → removed (default = match ALL; `--any` opts in).
2. `--url` before the subcommand was silently clobbered by subparser defaults → separate dest.
3. Pasted URLs ending `/api` or `/v1` now stripped (KoboldCpp output invites this mistake).
4. `match_score: "8/10"` string coercion before ranking sort.
5. Lost-title relevance sort now counts sidecar tags, not just auto tags.
6. `chat` REPL keeps system persona when trimming history.
7. gitignore `index.json` / `config.json` / `koboldcpp_endpoint.json` (user data).
- All re-verified against the mock server (5 flows).

### Step 7 — Dec 5, PR opened
- **PR #1** `concedo ← arena/e3c891f5-koboldcpp`
  https://github.com/freeforall1932-design/koboldcpp/pull/1 — kept OPEN, not merged (visibility).

### — SANDBOX WIPE #3 (Dec 5) — restored again —

### Step 8 — Dec 5, docs + offline patch bundle (this commit)
- User couldn't find the diff in the GitHub UI → HANDOFF.md documents every download route
  (PR `.diff`/`.patch` URLs verified working: 955 lines served) and `library-app/patches/`
  now holds `git format-patch` files + a combined `full-changes.diff` vs base `f41f621`.
- Wrote `HANDOFF.md`, `WORKLIST.md` (tasks/review/limitations), `WORKLOG.md` (this file).

### Step 9 — Dec 5, PR #1 MERGED
- Merged `concedo ← arena/e3c891f5-koboldcpp` (--merge, no conflicts): merge commit `48696c6`.
  All project changes (colab.ipynb + library-app/) now live on the fork's default branch.
- Upstream checked before merging: 455 new commits since `69dedbe` (head `0704171` "fixed qwen4
  mtp draft assert"), touching colab.ipynb + ~hundreds of C++/ggml files → sync deliberately NOT
  done here (too heavy; user does it manually via GitHub Sync fork).
- A post-merge doc update (commit `2f78979`) was mistakenly pushed to the closed session branch,
  stranding it there; it is re-applied here as **PR #2** (`arena/4ff7e0b2-koboldcpp`) — the
  HANDOFF/WORKLOG status rows you are reading now are that content, delivered properly.

### Step 10 — Dec 5, patch bundle removed (PR #2 update)
- All PR #1 commits confirmed merged on `concedo` → `library-app/patches/` deleted per user
  decision (user will manually Sync fork right after this PR merges). Permanent offline copies
  remain available via the PR #1 `.diff` / `.patch` URLs (see HANDOFF §3); HANDOFF references
  to the bundle updated accordingly.

### Step 11 — Dec 5, colab.ipynb maintenance contract documented (PR #2 update)
- New HANDOFF §1b: upstream edits colab.ipynb every sync (proven twice), so after each manual
  Sync fork the notebook must be re-aligned — §1b lists the 4 custom pieces to preserve
  (Library Vision preset entry ×2, launch/capture block, doc + health-check cells), the
  authoritative copy (PR #1 .patch / merge commit 48696c6), per-session alignment notes, and
  a 10-second post-sync integrity check script. HANDOFF §2 rows refreshed to post-merge state.

---

### Step 12 — Dec 7, three-task session (branch `arena/8ce23fba-koboldcpp`, from `91c5c0e8`)

**Upstream sync confirmed**: `LostRuins:concedo` `0704171` merged cleanly at `91c5c0e8`
(parent2 of the merge commit) with **all 4 custom colab.ipynb hooks intact** — the §1b
integrity check passes. Repo is shallow at `91c5c0e` (fetch-by-SHA beyond it impossible).

**Task 1 — colab.ipynb hardening (cells 3+4+5, verified):**
- Readiness poller: after tunnel-URL capture, daemon hits `127.0.0.1:5001/api/extra/version`
  until `llm` → `_apply_ready` flips `endpoint_status` to `ready`, records capability booleans
  (llm/vision/embeddings/jinja/protected) + `api_key` in `/content/koboldcpp_endpoint.json`,
  reprints masked `KCPP_ENDPOINT_JSON:` (real token never in stdout — `***`).
- `CoLoadEmbeddings=True` param decoupled from `has_checked_box` → `snowflake-arctic-embed-s-Q4_0.gguf`
  (~33 MB) co-loads with any Template preset without the manual-override that skips LLM+mmproj.
- `--jinja` on Customized preset launches; optional `ApiPassword` → `--password` (masked).
- Dropdown: `Gemma4 E4B Uncensored (General)` kept first/default, `Library Vision 8B (Library)`
  second. Cell 4 = nh-dw-2.0 integration notes (CORS, no host_permissions, route table);
  cell 5 = health check with capability pills + auth note.

**Task 2 — librarian.py rewrite for nh-dw-2.0 (verified by tests):**
- Reads `INDEX_SCHEMA=1` catalogs (`_meta`, `{"_t":1}` tag rows, positional gallery rows),
  `<root>/thumbs/<sha256(cover-url)>`, optional `<root>/samples/<site>/[shard/]<id>__<range>.pack`
  (128-byte JSON header, both `pages[]` and parallel-array shapes; ranges `1-5`/`6-10`/`1-10`).
- Writes additive sidecar `<root>/library/visual-tags/<site>.jsonl`, keyed `"<site>:<id>"`,
  contract fields `vtags`/`color_layout`/`attributes`/`description` + site/id/title/nsfw_level/
  indexed_at/error — stage-then-promote (`*.tmp` fsync → `os.replace`), leftover `.tmp` merged
  back on crash resume.
- `INDEX_PROMPT`/`FIND_PROMPT` classify `color_layout` ∈ `full_color|colored_cover_mono_interior|
  monochrome` (cover vs interior pages 2–5), extract hair_color/hair_style/clothing/
  body_age_impression/setting/art_style; `--exclude-tags` (stage-1 tag drop + offline RGB drop).
- Fast RGB saturation pre-check (Pillow): cover >0.10 colored / interior 2–5 <0.04 mono —
  local measurement wins over the model's guess. Never OCR.
- `chat_call` → `stream: true` SSE accumulating `delta.content` (defeats Cloudflare Quick
  Tunnel ~100 s HTTP 524); `bypass-tunnel-reminder: true` for `*.loca.lt`.
- `find` batches `--batch` (default 4) thumbnails ≤448 px JPEG per VLM scoring prompt;
  legacy `index.json` kept as optional fallback (`--mode auto|nhdw|legacy`).

**Task 3 — docs + tests:**
- README/WORKLIST/HANDOFF/WORKLOG rewritten around the cross-repo integration contract;
  old P1 "Chrome extension scaffold" removed (UI = nh-dw-2.0 `library.html`, never here).
- `library-app/tests/test_librarian.py` — **29 offline tests, all green**: mock
  `ThreadingHTTPServer` serving `/api/extra/version` + SSE `/v1/chat/completions`
  (stream accumulation, plain-JSON fallback, `stream:true` assertion), endpoint/auth
  resolution (file `api_key`, CLI precedence, `/api`/`/v1` suffix tolerance, loca.lt header),
  INDEX_SCHEMA=1 parsing, pack slicing both header shapes, thumb sha256 lookup, sidecar
  stage-then-promote + torn-tmp crash resume, RGB helper (4 layouts + bytes-cover),
  data-root derivation, and end-to-end `index`/`find` (batch, `--exclude-tags`, `--text-only`).

### Step 13 — Dec 7, review pass (follow-up commit)
- Sandbox reset between turns (local branch fell back to `91c5c0e`); restored by verifying
  working-tree hashes against remote `32e38af` and resetting HEAD to it — no work lost.
- **Cell 5 health check leaked the raw `api_key`**: it pretty-printed the whole endpoint
  file, token included. Now masked to `***` before printing (rule: raw ApiPassword never
  in stdout; the real token stays in `/content/koboldcpp_endpoint.json` only).
- **nhdw `index` crashed on one bad model reply** (unparseable JSON raised out of the row
  loop): per-item `try/except` added — failures print a warning, write no record (so the
  next run retries them), and `SystemExit`/Ctrl-C still abort with the sidecar promoted.
- **`find --text-only` went offline**: `main()` no longer resolves an endpoint for it
  (it never makes a model call); regression test runs it with no `--url` at all.
- Single-candidate `find` path now resizes covers ≤448 px like the batch path.
- Mock server gained scripted response lists; one regression test added (bad-JSON
  resilience) and the text-only test strengthened (runs with no endpoint at all) →
  **30 offline tests, all green** — the 6 Pillow-dependent tests skip cleanly when
  Pillow is absent (the sandbox reset also wiped the pip install; reinstalled to
  `--break-system-packages`).

### Step 14 — Dec 7, context-budget pass + nh-dw-2.0 handoff
- User asked which models fit the criteria and how to stop model/context overflow.
- **Found & fixed a real overflow vector**: `('bytes', …)` image items (sample-pack pages)
  ignored the resize flag — raw full-size scan pages went to the model unsized. Extracted
  `_shrink_to_448_jpeg()` and applied it to path *and* bytes items; `index` (nhdw + legacy)
  and `describe` now pass `resize=True` too (find already did). Worst-case request is now
  bounded: ≤5 images × ≤448 px + bounded `max_tokens` ≈ <6k tokens.
- New test `test_index_resizes_pack_pages_to_448`: builds 1000×1400 pack pages, asserts
  every outbound data-URL decodes to ≤448 px → **31 offline tests, all green**.
- Wrote **`library-app/NHDW_HANDOFF.md`** — reverse-direction handoff to nh-dw-2.0: model
  menu fitting the criteria (Library Vision 8B primary / Gemma4 default / budget 4B alt /
  censored-vs-not notes + embeddings co-load), context/VRAM contract table (≤448 px, ≤5 imgs,
  output caps, <6k worst case, KV 32k≈4.8 GB vs 16k≈2.4 GB, ctx recommendation 16384 for
  index/find vs 32768 for Task mode), `library.html` parity checklist. Delivery as an
  issue/PR in that repo is pending the user's go-ahead (WORKLIST P1).

### Step 15 — Dec 7, scale question: bounded metadata rerank (`--rerank`)
- User pushed back: with thousands/tens of thousands of items, "32k is not nearly enough to
  reason each thumbnail title and filtering by tags". Correct in the literal sense — 10k
  titles+tags ≈ 500k tokens ≈ 15× a 32k window (50k ≈ 78×); no context holds a library.
- Answer implemented as **stage 1.5**: `find --rerank N` scores the top-N title+tag
  candidates with the model in **text-only windows of RERANK_CHUNK=200** (≈ ≤14k tokens per
  call), merges scores, keeps the global top `--scan` for the vision stage. Library size
  scales the NUMBER of cheap bounded calls, never per-request context. Offline tag/keyword
  filtering still handles all N for zero tokens upstream of it.
- New tests: rerank is text-only + selects before vision; RERANK_CHUNK=1 forces one window
  per candidate (chunking proof) → **33 offline tests, all green**. Docs: README scale
  paragraph + `--rerank 240` in quickstart, NHDW_HANDOFF contract row, WORKLIST P2 done.

### Step 16 — Dec 7, feasibility MVP: full catalog + filters + embedding recall + image query
- Context: assessment-first gate on the user's real goal (local librarian over an already
  curated Mihon-style catalog — retrieval-augmented, never name-from-memory). Assessment
  delivered in chat (T4 budget: 8B Q5_K_M default with Q6_K optional, 16k ctx kept — context
  is per-request memory, not library capacity; recall may be approximate because rerank +
  vision + the human clean up the order). User said **"build the MVP"**.
- nh-dw-2.0 landed the catalog side first: **their PR #60** (`arena/0c808536-nh-dw-2-0`,
  `fullCatalogExport.ts`) emits `<root>/library/<site>.full.jsonl` — `_meta
  {schema:1,kind:"full",site,count}` + one JSON object per gallery with authors/genres/
  status/source_url/thumb_path, stage-then-promote, additive to the positional rows.
  Parsed against that canonical file, not the handoff prose (handoff example showed
  namespaced tags; the code emits plain names — parser accepts both shapes).
- **librarian.py MVP** (13 new tests → **46 offline tests, all green** with Pillow):
  - `detect_nhdw` prefers `<site>.full.jsonl` per site (`*.full.jsonl` never counts as a
    row catalog, mirroring `isFullCatalogFileName`); `cmd_index` re-globs the positional
    rows (index reads ROW format only — the companion is derived from rows, never reversed).
  - `parse_full_catalog` (strict `schema:1,kind:"full"` header, count-mismatch warning),
    rich candidates: explicit `authors[]` win with `artist:`/`group:` tag fallback,
    `genres[]`, `status`, `thumb_path` first + URL-hash/pack cover fallback, catalog blurb
    joined with the VLM description. Base rows now derive authors/genres from tag `ns`.
  - Offline rich filters on `find`: `--author` / `--genre` (both fall back to tags on older
    catalogs) / `--status` (ignored with a warning when no status data exists).
  - `embed` subcommand → `<root>/library/<site>.vecs.jsonl`: `entry_blob()` (title+authors+
    genres+tags+description+color_layout+attributes+status), batched `/v1/embeddings`
    (`--batch`, default 16), L2-normalized + rounded, `_meta {schema:1,kind:"vecs",dim,blob}`,
    stage-then-promote, resume skips cached keys, `--force` full refresh, blob-version
    mismatch warning.
  - Stage 1.2 `find --recall N`: one query embed → cosine top-K over the *filtered* catalog
    → existing rerank/vision funnel; recall order is never re-sorted; uncovered/new
    candidates reported. `--image` = VLM describe (new `describe_image()` helper, shared
    with `describe`) → embed caption → same funnel, implies `--recall 60`; caption becomes
    the memory used by rerank + vision prompts and `find_results.json`.
  - Guards: `--recall`/`--image` + `--text-only` die (offline), missing cache dies with
    "run embed first", dim mismatch dies advising `embed --force`, missing query file dies.
  - `cmd_tags` counts full-catalog entries (names per entry) when the companion is present.
- Tests: MockKobold gained `/v1/embeddings` (deterministic bag-of-words `fake_embed`, dim
  64) + a unified `log` for cross-endpoint ordering. New: full-catalog preference/parsing/
  ns-derivation/thumb fallback (5), filters offline + status-no-data (2), embed write/resume/
  batching + recall ordering + missing-cache/text-only deaths + image funnel (6).
- Docs: README contract rows (`.full.jsonl`, `.vecs.jsonl`) + hybrid quickstart + 46-test
  list + roadmap, WORKLIST MVP block, NHDW_HANDOFF recall row + count, HANDOFF state rows.

### Step 17 — Dec 7, delivered `NHDW_HANDOFF.md` to nh-dw-2.0
- User said "Deliver handoff" → WORKLIST P1 item executed: filed
  **[nh-dw-2.0 issue #61](https://github.com/freeforall1932-design/nh-dw-2.0/issues/61)**
  ("Handoff from koboldcpp: model menu + context/VRAM budget contract") — first issue in
  that repo (no duplicates existed).
- Body = delivery preamble + the full current `library-app/NHDW_HANDOFF.md` (8 KB): model
  menu table, ≤448 px / bounded-fanout / rerank-window / vector-recall budget rows,
  KV-vs-ctx table (16384 for index/find, 32768 for Task mode), `library.html` parity
  checklist, 46-test verification.
- Preamble's two operational notes: (1) their `.full.jsonl` (PR #60) is consumed exactly as
  `fullCatalogExport.ts` emits it; (2) new librarian-owned `<site>.vecs.jsonl` — requested
  `loadAllIndexes()` skip alongside `*.full.jsonl`/`*.tmp`; plus the Q5_K_M ~1 GB headroom
  option (preset URLs unchanged).
- WORKLIST P1 delivery item → [x] with the issue link.

### Step 18 — Dec 8, nh-dw-2.0 merged PR #60 including the issue-#61 skip
- Checked their progress: **PR #60 MERGED into `main`** (merge `77dfab1`, Dec 8 15:37 UTC)
  — `<site>.full.jsonl` export (UI button + `export-full.js` CLI) + Phase 12a Hitomi bridge.
- The nh-dw agent had already read **issue #61** and landed `f3bc94f` *"Skip librarian
  *.vecs.jsonl alongside *.full.jsonl and *.tmp (Refs #61)"* inside that PR:
  - `fullCatalogExport.ts` gained `vecsCatalogFileNameForSite` / `isVecsCatalogFileName` /
    `isLibrarianCompanionFileName` and **`isCatalogIndexFileName`** with an explicit truth
    table (`<site>.jsonl` → parsed; `.full`/`.vecs`/`.tmp`/non-jsonl → skipped).
  - `loadAllIndexes()` parses only `isCatalogIndexFileName` files; `deleteIndexFile()`
    now cleans index `.tmp`, full (+`.tmp`), and vecs (+`.tmp`).
  - Tests updated (+79 lines across `full-catalog-export.test.js` / `library-ui.test.js`).
- Cross-repo contract is therefore live on BOTH sides: their `main` emits `.full.jsonl`
  and skips `.vecs.jsonl`; koboldcpp PR #3 consumes `.full.jsonl` and owns `.vecs.jsonl`.
  Issue #61 left open as the standing handoff reference (close on request).

### Step 19 — Dec 9, wrap-up: what mattered (final state)
Everything below is the durable distillation of this branch — read this before WORKLOG's
step-by-step detail (steps 1–18) or WORKLIST's task lists.

**Delivered (PR #3, 8 commits `32e38af`…`99c3746`):**
- Hardened `colab.ipynb` (readiness poller, capability JSON + masked `api_key`,
  `CoLoadEmbeddings`, `--jinja`, `ApiPassword`) — 4 custom hooks that must survive every
  upstream sync (HANDOFF §1b integrity check).
- `library-app/librarian.py` — stdlib-only sidecar reading/writing nh-dw-2.0's exact
  schemas: `index` (vision sidecar, stage-then-promote, RGB pre-check), hybrid
  `find` (offline filters → optional `embed`/`--recall`/`--image` cosine → `--rerank`
  windows → ≤448 px batched vision), `embed`, `tags`, `describe`, `chat`.
- Docs as the cross-repo contract: README (paths/schemas/quickstart), NHDW_HANDOFF
  (delivered as nh-dw-2.0 issue #61), WORKLIST/WORKLOG/HANDOFF.

**Standing rules (from the user — do not regress):**
1. **Vision only, NEVER OCR** (system prompts say so; nh-dw side owns the same rule).
2. **No duplicate extension in this repo** — UI lives in nh-dw-2.0 `library.html`, plain CORS.
3. **Scale correction:** libraries are thousands–tens of thousands; *context is per-request
   working memory and never holds the library*. All N flows through bounded stages:
   offline filters (0 tok) → optional recall (1 embeddings call, ranking local) →
   `--rerank` ≤200-item windows → vision ≤4 imgs. Size changes CALL COUNTS, never context.
4. **Metadata (`.full.jsonl`) is the authoritative index**; the VLM never names from memory —
   retrieval-augmented only. Recall may be approximate; rerank/vision/the human clean up.
5. **Builds were assessment-gated** — code only after explicit go-ahead ("build the MVP").

**Key numbers:** suite **46/46** offline tests · every image **≤448 px** · `RERANK_CHUNK=200`
(≈ ≤14k tok) · default `--recall` 60 · KV: 16k ≈ 2.4 GB (index/find) vs 32k ≈ 4.8 GB
(Task mode) · 8B Q6_K primary, Q5_K_M ≈ −1 GB headroom option · snowflake co-load ~33 MB.

**Cross-repo state:** their PR #60 merged (`77dfab1`) incl. `f3bc94f` `.vecs.jsonl` skip
(Refs #61); contract live on both sides. Issue #61 = standing handoff reference (close on
request).

**What remains (WORKLIST):** P0 real-Colab run (only blocker to "make it real"), real
interop run against a data root, Phase-8 `.pack` writer reconciliation, Phase-2
Qwen3-VL-Embedding-2B (validate on ~200 labelled pairs first), prompt tuning against the
real model.

**Recovery:** sandbox resets happened twice — `git fetch` + `git reset FETCH_HEAD`
(HANDOFF §4). Remote is truth; push early.

### Mock-server recipe → superseded
The ad-hoc mock recipe below is superseded by the committed suite — run
`python3 library-app/tests/test_librarian.py` (mock server + fixtures included).
Historical recipe (for archaeology): stdlib `http.server` on 127.0.0.1:8765 that: GET
`/api/extra/version` → `{"result":"KoboldCpp","version":"…-mock"}`; POST chat/completions → if
prompt contains "Index this library thumbnail" reply `<think>…</think>` + canned JSON (tests
think-stripping); if "ONE specific item" → canned match_score JSON; else "generic reply".
Fixtures: 2 flat images (one with `.json` sidecar, one with `.txt` sidecar) + 1 folder item with
`thumb.jpg`, `item.json` sidecar, and `samples/p01.jpg`. Then run: `index`, `index --samples`,
resume, `tags`, `find --tags wholesome,vanilla --scan …`, `find --text-only`, `describe`, `chat`.
