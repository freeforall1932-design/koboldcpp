# Worklog — why, round by round

A one-line-per-round digest lives in `CHANGELOG.md`; this file keeps the reasoning, the failed
options and the numbers behind each round. Newest sections are at the bottom.

## Index
1. Sorter — `sorter.py` (Mihon categories + standalone picture sorting)
2. Sorter review pass — 18 defects, the hard-object question, and a model answer
3. Review loop, the librarian/sorter compromise, and wiring both nh-dw features at once
4. Review follow-up: "no" now means "the next bucket", not "the bin"
5. Manual review as a batch operation (nh-dw two-pane "trade" review)
6. Two-pane review for the standalone sorter + crash resume in both modes
7. Log the whole manual pass, not just the commit
8. Pending items keep their most likely bucket, and the pane can ask again
9. Exposure guard and a move that cannot leave half a file
10. Page truth, a Colab cell for the sorter, and a changelog
11. The page is a file, and the codec no longer guesses
12. The 4.9 k-line file becomes a package (review #14, stage 1)
13. Pending defined once, and a finding that did not survive its measurement
14. One test harness, four tests nobody had written, and a reset that hid a message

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

### Step 12 — Dec 5, manga-translator/ variant added (post manual sync)
- User synced the fork manually (`37d258b` = upstream + project work); §1b integrity check
  confirmed all colab custom pieces survived. Upstream HEAD now `bc74893` (fork slightly behind
  again — normal drift).
- New folder `manga-translator/` (PR #3): `translate.py` (batch images+PDFs → translated
  .txt/.json; pdf text-layer fast path via pdftotext, scan path via pdftoppm+vision; optional
  --text-url "second staff" translation endpoint), README, MODEL.md (CJK uncensored picks:
  default = same Qwen3-VL-8B preset; orcarouter 27B / soyaakinohara Qwen4-35B-A3B-ja-fixed as
  upgrades; SakuraLLM Sakura/GalTransl as JA→ZH text staff, CC-BY-NC-SA caveat).
- Mock-tested: image/pdf-text/pdf-scan paths, resume, --force, staff array + per-segment
  fallback, zero-page guard. No colab.ipynb changes (deliberate — keeps sync surface unchanged).

### Step 13 — Dec 5, web UI + rendered outputs for manga-translator (PR #4 update)
- User provided GIFScythe browser prototypes (from Google Drive: kimi + sonnet zips) as the UI
  reference — design language: zinc-950 dark, lime-400 accent, 3-pane studio (queue | preview |
  settings), segmented mode pills, results list + Download-all-zip, run log.
- `manga-translator/webui.py` built: single-file stdlib server + embedded UI, two versions —
  standalone (drop files → translated zip) and `--librarian` (Library tab from ../library-app
  index.json: browse items by thumbnail/tags, translate covers/sample pages, write
  `<item>.<lang>.txt` sidecars + annotate index.json).
- Output-back-as-files: `translate.py` now renders `<name>_translated.png` (images) /
  `<name>_translated.pdf` (PDFs) — original page + translation panel (Pillow optional,
  --no-render to skip). v1 limitation documented: panel below page, not bubble typesetting.
- colab.ipynb: new optional cell 6 (🌐 Translator Web UI) — downloads webui.py+translate.py from
  the fork (GitRef param), serves port 5002, second cloudflared tunnel, prints the UI link.
  Additive only; 1b integrity check still passes. HANDOFF §1b got a 5th custom piece.
- Mock-tested E2E: standalone (image→png panel, scan-pdf→pdf, text-pdf→pdf, zip), librarian
  (browse, translate, sidecars written for flat + folder items, index annotated). Bugs caught &
  fixed: PIL Image name missing in _panel_height, librarian keys basename-stripped ("a b/thumb.jpg"
  → "thumb.jpg"), sidecar filename mapping (out_stem), run_translation_job indentation rewrite.

### Step 14 — Dec 5, UI rework: two slots (Translator/Librarian), zip removed (PR #4 update)
- Per user: removed the GIFScythe-inherited "Download all (.zip)" button + /api/download route —
  outputs now download per file from the Results list (txt/json/png/pdf links via /api/file).
- Renamed all UI text: title MANGA<TRANSLATOR>, header pill shows slot, panels renamed
  ("Endpoints" with slot 1 vision / slot 2 "the Translator" dedicated model URL, "Outputs").
- Formalized two slots: **translator** (default launch — pure go-in/go-out, own settings panels)
  and **librarian** (--librarian — adds Library tab + Library-config panel). README/docstring
  updated; GIFScythe kept as design-attribution line in docs only.
- Re-tested E2E: zero zip refs in page, button wiring verified, /api/download → 404,
  /api/file serves txt + rendered png (200 image/png), librarian flow intact.

### Step 15 — Dec 5, whole-series translation + nh-dw-2.0 coordination documented (PR #4 update)
- User clarified the architecture: "nh dw" = their other repo
  github.com/freeforall1932-design/nh-dw-2.0 — the extension/app the librarian slot's URL gets
  pasted into (find title/thumbnail). Translator slot = translate an ENTIRE title/series;
  standalone = the drive-thru UI for everything else.
- Added scope="cover"|"full" to POST /api/library/translate + "whole series" checkbox in the
  Library tab: full walks EVERY image under the item folder (capped MAX_PAGES_PER_ITEM=400),
  out_stem flattened from relpath, sidecar aggregation unchanged. render defaults false for
  library jobs (pass render:true in the body to get page PNGs too).
- README: three-tier table (Librarian=find/nh-dw-2.0, Translator=whole series, Standalone=drive-thru)
  + "Librarian API" endpoint table for the nh-dw-2.0 integration. HANDOFF §1.3 updated.

### Step 16 — Dec 5, slot separation enforced: librarian=search-only, translator=jobs (PR #4 update)
- User corrected the model: librarian is for SEARCHING; the translator is a SEPARATE URL that
  does the translation job. Previously translation was wired into the librarian API — wrong.
- Enforced: librarian slot now REFUSES /api/start and /api/library/translate (400 with hint);
  librarian UI shows only the Library tab (search box + browse, no translate controls,
  "Search-only" note). Translator slot (default) owns ALL translation endpoints: /api/start,
  /api/library/translate (cover|full scope), /api/status, /api/file — plus its own Library tab
  for whole-series jobs. New GET /api/library/search?q&tag&nsfw for nh-dw-2.0.
- colab cell 6 rewritten: starts the Translator on 5002 (+ tunnel, link) and optionally the
  Librarian on 5005 (+ tunnel, link) via AlsoStartLibrarian param — two URLs from one run.
- README: split API tables (Librarian=search-only / Translator=jobs). HANDOFF §1.3 rewritten.
- NOTE: one edit_file reported success but did not persist (_html_page tabs); caught by the
  served-page test (both tabs on librarian page), re-applied and verified. Servers must be
  restarted after editing webui.py (module caching).
- Tested: API matrix (librarian 400/400/200/200; translator 200/200), tab layout per slot,
  search (?q=sundress → Moonlit Garden; ?tag=wholesome → 2), whole-series job on translator.

### Step 17 — Dec 5, nh-dw-2.0 issue #62 contract implemented (PR #4 update)
- The nh-dw-2.0 Chromium agent opened issue #62 (handoff): asked to confirm the extension-facing
  URL and implement CORS/health/auth/JSON-body support in webui.py.
- Implemented + tested: (1) confirmed Translator URL = extension-facing, staff URL stays in the
  Translator Web UI (it routes per job); (2) CORS on every response (origin echo, GET/POST/OPTIONS,
  X-Translator-Token allowed) + OPTIONS 204 preflight + instant GET /api/extra/version
  (KoboldCpp-shaped, no probing) alongside the slower /api/info; (3) /api/library/translate now
  accepts raw application/json AND multipart json= field; response schemas documented in README;
  (4) optional --token auth → X-Translator-Token header or ?token= on /api/*, 401 otherwise,
  UI prompts + stores in localStorage (afetch wrapper on all 7 fetch calls).
- Verified: version route 9ms; preflight 204 w/ chrome-extension origin echoed; both body styles
  create jobs; token 401/200 matrix; page reachable without token.

### Step 18 — Dec 5, nh-dw-2.0 contract CONFIRMED bilaterally (issue #62 loop closed)
- The nh-dw-2.0 Chromium agent (branch arena/0e216a57-nh-dw-2-0) replied on issue #62 confirming
  every contract point: Translator 5002 owns jobs incl. series; Librarian 5005 search-only (400s);
  staff URL only in Translator Settings Slot 2; /api/extra/version = fast health (fallback to
  /api/info on 404); CORS ok for chrome-extension:// + X-Translator-Token; raw JSON AND multipart
  json= accepted. Chromium side: Settings saves URL+optional token locally, token sent only as
  X-Translator-Token to the Translator URL, Librarian URLs reported as search-only, no auto
  uploads/host permissions. 1,063 tests passed (4 pending), smoke/E2E/packaging passed.
- **No further backend change requested** — koboldcpp side holds at 94147f9 for this handoff.
- Remaining gate (both sides): first REAL Colab run — live tunnel URL + real token E2E; the
  4 pending Chromium tests presumably ride on that too. Merge PR #4 first, then nh-dw-2.0
  can pin its Translator URL flow against concedo.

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

**Delivered (PR #3, commits `32e38af` onward):**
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

### — PR #3 MERGED into this branch (Dec 15) — integration round

`concedo` advanced to `a94c793` (PR #3 — the parallel librarian-hardening session,
`arena/8ce23fba`). This branch merged the updated `concedo` in. Conflict surface was exactly
as predicted: `colab.ipynb` auto-merged (their Task-1 launch hardening + this session's cell 6
— verified intact below) and `library-app/HANDOFF.md` (resolved by hand: their cross-repo
text as base, manga-translator/slot content re-applied, §2 table unified).
`WORKLOG.md` auto-merged. Note it now holds TWO parallel step sequences: steps 12–18 above in
the PR #4 sequence are manga-translator work; the `arena/8ce23fba` sequence further down
(their steps 12–19, Dec 7–9) is the librarian session's independent numbering.

Post-merge review results:
- Their `librarian.py` (1,993 ln) landed cleanly — this branch never touched it; HANDOFF §1
  item 2 + the MVP rows describe it. `NHDW_HANDOFF.md` (= nh-dw-2.0 issue #61) and
  `library-app/tests/test_librarian.py` (46 offline tests) are now part of the tree.
- `python3 library-app/tests/test_librarian.py` passes 46/46 on the merged tree — the
  canonical librarian verification (the librarian mock recipe above stays superseded by it;
  the `/tmp/mtest` mock rig remains the webui/translator rig).
- colab.ipynb integrity re-checked post-merge: 7 cells; `Library Vision 8B (Library)` preset +
  hardened launch block (`_poll_local_ready`, `CoLoadEmbeddings`, `ApiPassword` masking) +
  nh-dw-2.0 doc cell + health-check cell + 🌐 slot cell (Translator 5002 / Librarian 5005)
  all present; JSON valid; all code cells compile (%%html cell skipped).
- `webui.py` / `translate.py` untouched by the merge — slot separation + issue-#62 contract
  still exactly as verified in steps 16–18. Boot smoke re-run: librarian slot refuses
  translation endpoints (400 + hint), translator slot serves them; `/api/extra/version`
  instant on both slots with correct `slot=` field.

### Step 19 — Dec 15, committed offline test suite for manga-translator (PR #4 update)

The librarian side shipped `library-app/tests/test_librarian.py` (46 tests) with PR #3, but
the translator half's verification still lived in the ephemeral `/tmp/mtest` rig. Added
`manga-translator/tests/test_webui.py` — **52 offline tests** (`unittest`, mirrors the
librarian suite's conventions: mock endpoints on ephemeral ports, temp-dir fixtures, fake
poppler shims, Pillow-gated rendered-output tests that skip cleanly). Covers slot
separation refusals, CORS/preflight, token matrix, the instant version route, raw-JSON vs
multipart bodies on `/api/library/translate` (issue-#62 contract), whole-series scope +
sidecars, upload→job→status→file flow, staff second pass, think flag, Pillow fallbacks.

Result: all 52 pass with Pillow (1 inverted skip) and without Pillow (2 skips + the
render-fallback test runs). To enable that, `webui.py` got a testability hoist: `PAGE_HTML`
is now rendered at module import instead of inside `main()` (behavior identical).

**The suite caught two real webui.py bugs on its first run — both fixed:**
1. `/api/library/thumb` used `os.path.basename(key)`, so nested keys like
   `Series X/thumb.jpg` collapsed to `thumb.jpg` → foldered items' thumbnails 404'd in the
   real UI (grey boxes via onerror). Replaced with a resolve-based containment check
   (nested keys resolve; `../` traversal still blocked).
2. The same route never URL-decoded the key — the UI sends `encodeURIComponent` output, so
   any key with a space or slash 404'd even when flat. Added `unquote(key)` (mirroring the
   search route).

README gained an "Offline test suite" section; HANDOFF §2's manga-translator verification
row points at it. The `/tmp/mtest` rig is superseded for webui verification.

---

## Sorter — `sorter.py` (Mihon categories + standalone picture sorting)

**Goal.** `librarian.py` finds a lost title; nothing filed a library. Asked for "a simple sorter
same like librarian": for Mihon, sort titles into buckets from their own tags/genres (and
recommend new ones), keeping the metadata readable inside the app; standalone, sort a folder of
pictures by what the picture *is* (character vs object vs scenery vs a manga page vs a stock
chart) across 2D/3D/real-life. Both must use an abliterated VLM and neither may stop mid-run.

**What shipped.**

- `library-app/sorter.py` — new entry point, reuses `librarian.py`'s endpoint resolution,
  streaming SSE calls, vision encoding and atomic writes; stdlib only.
  - `mihon`: reads `.tachibk` (gzip/zip/raw protobuf), decides a category per entry through a
    rules → metadata-model → cover-vision → default funnel, writes a NEW backup with categories
    created and memberships merged, validates the result by re-parsing, and optionally merges
    the bucket into `ComicInfo.xml` for Local Source folders.
  - `media`: classifies pictures on subject/dimension/content/nsfw + tags and copies them into
    `out/<bucket>/` (or `bucket/dimension/`), with sidecars, a resumable sha256 manifest,
    dedupe, and per-file error containment.
  - `suggest` / `init-rules`: taxonomy proposals from a backup's genres or a media report, and
    starter rule files.
- `library-app/tests/test_sorter.py` — 37 offline tests against the same mock KoboldCpp server
  used by the librarian suite.
- Docs: README "Sorter" section (rules schema, both modes, failure contract, Mihon wire facts),
  MODEL.md "both tools share one preset", WORKLIST section + limitations.

**Decisions worth remembering.**

- Categories, not genres, are the channel Mihon actually shows and sorts by; `BackupManga.categories`
  holds category **order** values (verified in `MangaRestorer`/`CategoriesRestorer`), so the writer
  emits both the category list and the membership lists and treats any dangling order as a bug.
- Membership is merged, never replaced: a restore must not silently drop folders the user made
  by hand.
- `favorite` defaults to true on the wire (kotlinx omits defaults), so "not in the library" has to
  be inferred from an explicit `false`; those entries are skipped unless `--all-entries` is given.
- Rules are the policy, the model is the perception: `priority` dominates, matched-term count only
  breaks ties. A bucket with no conditions matches everything, so the file — not hidden logic —
  decides when the model gets a say.
- Automode is per-flag, not per-prompt: `--auto` never blocks, `--confirm` asks exactly once
  (about new buckets only), and a non-tty stdin is always treated as unattended. This is what
  makes the same command usable in Colab and from a cron job.
- Both flows warn when the served model is not abliterated; refusals are the one failure mode
  that looks like "low quality" in the report, so `--require-abliterated` exists for bulk runs.

**Validation done here (sandbox).** 37 sorter tests + 63 librarian tests pass; the model call path
was exercised end-to-end against the mock server (metadata pass, suggestion accept/reject, garbage
reply fallback, resume-without-re-asking). Not yet validated: a real phone restore and a real
folder run against the live Colab endpoint (see WORKLIST P1.5).

## Sorter review pass — 18 defects, the hard-object question, and a model answer

**Ask.** Research whether a better model exists for *this* job (identifying an object from one
awkward, partial, possibly-unseen view — colour, containment, context — and bucketing it on a
probability rather than a certainty), and re-audit the sorter's logic and usage for gaps.

**Model answer (see MODEL.md for the full table).** Nothing loadable in KoboldCpp today beats the
abliterated Qwen3-VL family by *architecture*, so the ranked answer is: (1) same arch, more
capacity — **Huihui-Qwen3-VL-30B-A3B-abliterated** (`qwen3vlmoe` is registered in this tree,
MoE ≈3B active, imatrix GGUFs 14.8–18.7 GB) or the dense **32B abliterated** (`qwen3vl`,
mmproj 0.9 GB); both want ~24 GB. (2) The model actually designed for this problem is **Molmo 3
(4B/8B)**: occlusion-aware multi-view pointing, native segmentation, depth/normals, and a
*per-query presence likelihood* — but its mmproj needs a patched llama.cpp (upstream proposal
open), so KoboldCpp cannot load it yet. (3) The structural fix is an ensemble
(Grounding DINO / SAM 3 / DINOv3 + VLM for naming), which is a second process, not a preset.
Decision: keep the 8B as the T4 default, document the upgrade order, and make the *pipeline*
honest about uncertainty instead of pretending a bigger model solves it.

**Pipeline changes that came out of the review**

| Defect | Why it mattered | Fix |
|---|---|---|
| Batched replies mapped by position | one reordered `items[]` mislabels a whole batch silently | match by the model's `index`, re-ask one-by-one on arity mismatch |
| metadata-unsure ended the funnel | in `--mode auto` a low-confidence text answer never got the cover pass | hold it as provisional and escalate to the cover; fall back to it if the download dies |
| resume re-billed the model | a warm cache still sent every picture (labels were cached, but never consulted before the call) | classify only files without cached labels |
| cached verdicts outlived rules edits | rename a bucket and the old answer was reused forever | cache carries a rules fingerprint; answers whose bucket no longer exists are dropped |
| decision keys collided | entries with empty/duplicate `url` shared one decision | unique keys (`source:#index~n`), used for decisions, report, ComicInfo |
| text-only endpoint | failed per item, mid-run, after paying for setup | `/api/extra/version` check refuses to start when images are needed |
| unbounded uploads | phone photos → huge prefill, slow or truncated requests | `--max-side` (default 1024) downscale via Pillow, warn otherwise |
| odd extensions | `avif/jxl/tif` collected, server rejects them mid-run | decode-safe default set; `--ext` opts in with a warning |
| label drift | `human`, `thing`, `trading screen`, `nudity` silently missed every rule | synonym canonicalisation onto the schema enums, unknowns kept as tags |
| fuzzy bucket names | "Doujin" vs "Doujinshi" became a *new* bucket suggestion | `difflib` name resolution with a 0.78 cutoff |
| suggestion forking | "Trading Screen" and "Trading Screens" became two buckets | near-duplicate merge before confirm |
| invisible ambiguity | no runner-up, no evidence, no presence signal | `evidence` + `alternatives[]` + `most_likely_present`, `looks_ambiguous` → review flag, `--escalate` shortlist pass |
| escalation spam | a dead endpoint produced one warning per picture | capped by `--max-errors` |
| escalation lost its trail | `+2nd` decisions shipped an empty `meta` (found in a manual smoke run) | re-labelled meta/evidence carried into report + sidecar |
| slug collisions | "A/B" and "A:B" merged into one folder | `SlugRegistry` disambiguates |
| 64 KiB header window | EXIF-heavy JPEGs got no dimensions | 256 KiB |
| unbounded cache file | one line per re-decision, forever | compact past 8 MiB |
| accepted buckets evaporated | the "recommended" bucket had to be accepted again next run | `learned-rules.json` seeded from the items' labels/genres |

**Tests.** 62 (was 44): label canonicalisation, index mapping, ambiguity, escalation (`+2nd` and
`--no-escalate`), rules-edit re-bucketing with zero model calls, cache invalidation on rules
change, url-less keys, vision guard, upload downscaling, slug registry, learned-rule write-back.
Librarian's 63 still pass; Pillow installed locally so nothing skips.

## Review loop, the librarian/sorter compromise, and wiring both nh-dw features at once

**Ask.** (1) Ambiguous items should stay in their bucket but in their own group, and the follow-up
must be a plain yes/no question. (2) Does the sorter duplicate what `librarian.py` already does in
the same slot — is there a reconcile or a compromise? (3) Review `manga-picture-upscale/` too and
produce one briefing so the nh-dw-2.0 agent session wires *both* this feature and the upscaler
together instead of going back and forth.

**1. Yes/no review (implemented).** A guessed item is no longer just flagged:

- media: the copy goes to `<bucket>/_ambiguous/<file>` (`<bucket>/<dim>/_ambiguous/` in tree
  layout) — in its bucket, visibly unsettled; sidecar keeps the full decision;
- Mihon: the entry keeps its decided category **and** gains `Needs review` (created on demand),
  plus `<out>.review.jsonl` with one `question` per entry;
- `sorter.py review` asks `Keep this in <bucket>? [Y/n]` per item (evidence printed above it),
  then: **yes** → promote in place / drop the review membership; **no** → `_rejected/` (or
  `--reject-bucket`) / remove *the order this run added* and use `Unsorted`. Pre-existing
  memberships survive because the sort report says which order the run assigned.
- Batch/unattended: `--yes`, `--no`, `--answers answers.jsonl`, `--dry-run`, `--limit`, and every
  answer appended to `review-answers.jsonl`. Manifest and sidecars are rewritten on promotion.

**2. The reconcile (answer + code).** The two tools do not overlap in state or purpose —
identify vs decide — but they did duplicate *policy* in three places. Reconciled:

| Overlap | Decision |
|---|---|
| Image prep | one function, `librarian.prepare_image(path, max_side, quality)`; the sorter's `prepare_image_item` delegates. 448 px stays the indexer's **policy**, 1024 px the sorter's; the code no longer differs, and the "Pillow missing -> send full-size" fallback is gone. |
| Plumbing (endpoint probe, SSE chat, think strip, JSON extract, atomic write, model guard) | stays in `librarian.py`; `sorter.py` imports it (already did — now documented as the rule instead of an accident) |
| Run order / one GPU | index (≤448 px, 5 images) → sort (1 image, 1024 px, cached) → upscale (separate slot). One endpoint, sequential, no shared cache exists to corrupt |

Deliberately *not* merged: prompts (identify vs decide, plus the sorter's evidence/alternatives
contract), caches (`index.json` vs `sort-cache.jsonl`), and Mihon write-back (the indexer never
writes to a library). README gained a reconciliation table; MODEL.md a per-job budget table.

**3. Upscale review + combined wiring.**

- Reviewed `manga-picture-upscale/` (server, CLI, builders, UI). Three real defects fixed with
  tests: `POST /api/upscale` answered a JSON body with **200 + `executed:false`** (a client could
  believe the page was upscaled — now 400, plan belongs to `/api/build`); a failure after response
  headers (including a mid-download `BrokenPipeError`) tried to write a second response (now
  guarded); batch output names collided for `page.jpg` + `page.png` in one folder (now
  `page.png` + `page.jpg.png`, stable across runs). Their suite went 38 → **40 tests, OK**.
- Added the sorter's own slot — `sorter.py serve` on **5013**, identity `LibrarySorter`, token
  `X-Library-Sorter-Token`, CORS/OPTIONS/error shape copied from the upscaler — with
  `/api/extra/version`, `/api/health`, `/api/rules`, `/api/sort/mihon` (backup bytes, or a
  dry-run JSON plan), `/api/classify` (one picture → decision + labels + question) and
  `/api/sort/review` (answers in, reviewed backup out; idempotent when nothing is parked).
- Wrote **`NHDW_WIRING.md`**: the single briefing for the extension session — both ports, both
  health identities, capability flags that decide which buttons appear, the full field-level
  contract for each route, the one user flow (sort → ask → review → restore → optional upscale),
  and one verification checklist that covers both features in a single pass.
- `manga-picture-upscale/INTEGRATION.md` and `library-app/NHDW_HANDOFF.md` now point at that
  combined document and record the `/api/upscale` 400 change.

**Tests.** `test_sorter.py` 62 -> **79** (review loop for media and Mihon, dry-run/answers-file/
reject paths, slot health/auth/sort/dry-run/classify/review/idempotence, non-multipart refusal);
`test_librarian.py` 63 unchanged; upscaler suite **40**. pyflakes clean on every touched file.

## Review follow-up: "no" now means "the next bucket", not "the bin"

**Ask.** When the answer is "no", does the item drop into a rejection pile, or does it move to
the next possible bucket — or straight to the manually correct one?

**Answer, before this change:** it went to `_rejected/` (media) / `Unsorted` (Mihon) — a dead end
that then needed a manual move. **Now:**

- the shortlist is computed *at sort time* (`candidate_buckets`): each `alternatives[]` entry is
  mapped through the rules engine to a real bucket (media: alternative labels -> `rules.match`;
  Mihon: bucket names -> fuzzy name resolution), plus any `suggest_bucket`; it is stored in the
  report row and returned by the slot, best first;
- **`--on-reject next` (default)**: a "no" re-files the item into the top candidate immediately —
  no model call, no prompt;
- **`--on-reject ask`**: prints the candidates under the question and accepts a number, any bucket
  name (new ones are created on purpose), or blank to reject;
- **`--on-reject reject`**: previous behaviour (park in `_rejected/` / `Unsorted`);
- **answers can name the bucket directly** — `{"name": "a.png", "bucket": "Charts & Data"}` (CLI)
  or `{"key": "1:abc#4", "bucket": "Manhwa / Manhua"}` (slot) puts the item straight into the
  right bucket; the guessed category and the review membership are removed.
- Mihon review now defaults to the built-in taxonomy (same fuzzy resolution as the sort), so a
  "no" lands in `Doujin`/`Manga`/… instead of depending on a `--reject-bucket` flag.

Tests 79 -> **86** (fall-through to the runner-up for media and Mihon, `--on-reject reject`,
`ask` with a number and with a typed new bucket, answers-file bucket jump, slot bucket jump).
`review-answers.jsonl`/`<backup>.review.jsonl` now record the candidates that were offered.

## Manual review as a batch operation (nh-dw two-pane "trade" review)

**Ask.** If manual sorting is unavoidable, tell nh-dw how to make it batch-friendly — pick a
destination and apply it to a selection, or a trade-window where clicking moves an item to the
other side and clicking it there brings it back.

**Server support added** (so the UI can be drawn without guesswork):

- `POST /api/review/queue` — pending items with `question`, decided `bucket`, `genres`,
  `confidence` and the ranked `candidates`; no model call, nothing written. The slot keeps the
  last 16 sort summaries keyed by the returned backup's sha256 (`X-Sorter-Job` header), so the
  queue comes back with candidates from the backup alone; a cache miss degrades to parsing the
  backup (`source:"backup"`, empty candidates) instead of failing.
- `answers` rows accept **`keys`** (or `items`/`titles`) as well as a single `key`, so "move all
  selected to X" is one object in one request — one commit for the whole batch.
- `_slot_sort_mihon`'s dry-run summary now includes `candidates` and `genres` per question.

**Documented UX** (`NHDW_WIRING.md` §4b): two panes; click to stage, click again to take it back
(trade-window); multi-select with shift-range plus "all with this candidate" / "all in this
bucket" / title search; destination chips are the pre-ranked candidates; **Commit** sends one
batch row per destination (`answer:true` = keep, `answer:false` = next bucket, `bucket:"X"` =
named, `bucket:"<reject>"` = deliberate park), and the returned file is always saved as a new
backup. Staged state is client-side only; unanswered entries default to keep; re-sending the same
answers is idempotent.

Tests: 86 -> **89** (queue from job cache, queue fallback without a job, batch `keys` row).

## Two-pane review for the standalone sorter + crash resume in both modes

**Ask.** The standalone sorter should be wired like the Mihon one: two windows, bucket to bucket,
change the destination, confirm with Finish — and if something fails half-way, keep the cached
answers / last action so nothing starts from scratch. Same for nh-dw.

**Server.** Media mode was CLI-only, so the same interaction had nothing to talk to. Added:

- `media_review_queue(out, ruleset)` — pending pictures from `<out>/**/_ambiguous/` with
  `question`, `evidence`, decided bucket and the ranked `candidates` (from the sidecar's
  `alternatives`, mapped through the rules). No model call.
- `media_apply_answers(...)` — one commit through `review_media(..., no_prompt=True)`, so the web
  path and `sorter.py review` share one engine.
- Routes: `POST /api/media/queue`, `/api/media/stage`, `/api/media/review` (JSON), and
  `/api/review/stage` for Mihon (staged answers attached to the `X-Sorter-Job` key). Media routes
  are **off** unless the slot is started with `--media-root DIR` and refuse any path outside it.
- `review-session.json` in the sorted folder holds the staged list + commit count; `staged` comes
  back in every queue response so a refresh/crash resumes. Mihon uses the job cache for the same,
  with the browser's `localStorage` as the third copy. Committed work was already durable
  (answered items leave `_ambiguous/` / `Needs review`), so a retry only covers the remainder.
- `GET /` on the slot now serves a self-contained two-pane page (no build step, no CDN): mode
  switch (Mihon backup upload vs sorted folder), shift-range + All/None + filter, destination
  chips from the candidates, staged groups with click-to-return, `Finish` = one commit, progress
  bar, error text that keeps the staged list for a retry.

**Docs.** README: the review loop gained the page, the route table and the resume story.
`NHDW_WIRING.md`: capability `media_review`, §4c (folder to bucket contract) and §4d (the three
places the staged selection survives), plus a verification step for kill-and-reopen.

Tests: 89 -> **94** (queue/stage/finish round trip, routes need `--media-root`, routes refuse
outside paths, the page is served without the token baked in, Mihon staging remembered by job).

## Log the whole manual pass, not just the commit

**Ask.** Make sure the logging covers the entire manual sorting work — including the actions taken
before Finish actually applies anything — and keep that usable when a run dies half-way.

**What was missing.** A snapshot (`review-session.json`) said where things stood, but nothing said
*how they got there*: staging clicks were overwritten in place, the Mihon staged list lived only in
memory plus the browser, and a `Finish` quietly promoted every unasked picture out of `_ambiguous/`
(`no_prompt` counts unanswered as "keep"), which resolved items the human never looked at.

**What was added.**

- `review-journal.jsonl` (media: the sorted folder; Mihon: `--session-dir`): one JSON line per
  stage / take-back / commit with the changed items, their from/to bucket and a timestamp. Append,
  never rewrite; rotated at 4 MB. Bad lines are skipped, so a torn write costs one line.
- `staged_changes(before, after)` — the journal stores the *diff*, so a batch of ten clicks reads
  like ten decisions, not ten copies of the selection.
- `read_session` now replays the journal when the snapshot is missing, unreadable or has no staged
  list — the snapshot is documented and implemented as a cache.
- `--session-dir DIR` on the slot: `stage-<digest>.json` keeps Mihon staging on disk keyed by the
  sorted-backup digest, so re-sorting the same backup after a slot restart resumes the pane, and
  `/api/sort/review` journals its commit there too.
- The stage routes return the journal tail, the page renders it as *What I already decided* (with a
  local echo for clicks whose POST has not landed yet), and `finish` reports `unasked`/`remaining`.
- `media_apply_answers` gained `skip_unanswered`: a `Finish` commits exactly the answers it was
  given, leaves the rest in `_ambiguous/`, and keeps an unanswered staged item staged.

Tests: 94 -> **99** (staging is journaled before Finish, journal rebuild after a lost snapshot,
commit is journaled and clears only what it answered, a restarted slot resumes Mihon staging from
`--session-dir`, a narrow Finish leaves the other item as a question).

## Pending items keep their most likely bucket, and the pane can ask again

**Ask.** Pictures that a manual pass leaves unanswered should stay pending *under the bucket they
are most likely in* and be answerable by the model again, with the candidate attributed to the model
that produced it.

- Every queue row now carries `default` (`{bucket, p, keep}`): the reading with the highest
  probability, which is the current bucket only when nothing else scores higher. The page renders it
  as a green chip (`default: Photographs 0.55` / `keep 0.72`) and a new **Use defaults** button
  stages every pending item under its own default in one click — still only staged.
- Rows also carry `model` (recorded in the sidecar when the picture was sorted) and `passes`;
  the row shows `Qwen3-VL-8B-abliterated… ·2x` and a tooltip with the full name, so "which model is
  the candidate" is answerable per picture.
- `POST /api/media/recheck {out, paths?, limit?}` re-asks the model (`second_opinion`) about the
  selection or everything pending. It never moves a file: the sidecar's decision, shortlist, model
  and `recheck.passes` are refreshed and the journal records a `recheck` event with the from/to
  bucket. The page's **Re-ask model** button drives it, and a failed re-ask keeps the old reading.
- A `Finish` that leaves work behind writes a `defer` event naming what is still a question and
  where it would land, so the log explains an unfinished run instead of just ending.

**Fixes from `REVIEW.md` in the same pass:** an answer can no longer be applied through a bare
filename when two pending pictures share it (#1); the commit resolves "next bucket" with the same
ruleset the queue displayed (#5); `ReviewOptions` replaces the hand-built `argparse.Namespace` and
the `getattr` soup inside `review_media` (#6); unexpected slot errors are logged with a traceback and
to `--session-dir/slot-errors.log` (#3); `write_session` merges under a lock (#7).

Tests: 99 -> **105** (same-name collision, commit/queue taxonomy agreement, `default_bucket`
preference, re-ask updates without moving, re-ask without an endpoint explains itself,
`ReviewOptions` is the interface and `from_args` still maps the CLI).

## Exposure guard and a move that cannot leave half a file

Two of the review findings, both about not losing or leaking data.

- `sorter.py serve --host 0.0.0.0` with no `--token` used to start quietly and let anyone on the
  network use the review routes (which move files and rewrite backups). It now refuses at startup
  with a message naming both fixes (`--token`, or `--allow-anonymous` for a deliberate exposure);
  `--allow-anonymous` still starts but warns on stderr. `is_loopback()` covers `127.0.0.0/8`,
  `localhost`, `::1` and the empty host.
- `_move_with_sidecar` is now metadata-first and atomic: the sidecar is written to the destination
  first, then the picture moves by `os.replace`; across filesystems the copy goes to `<name>.part`,
  is flushed with `fsync`, and only then renamed. A failed move removes the sidecar it had already
  written, so the picture stays a pending question with no orphan metadata next to it — the old code
  did `shutil.move` twice and could leave a truncated picture or a file with no reading.

Tests: 105 -> **112** (atomic move keeps the sidecar and no `.part`, unique name when the target
exists, cross-device copy path, failed move leaves the picture pending and no metadata, public bind
refused, `--allow-anonymous` warns, loopback detection).

## Page truth, a Colab cell for the sorter, and a changelog

- **Stale browser state** (#10): `restoreStaged()` preferred the server only when its list was
  non-empty, so a `localStorage` copy from an earlier run could resurrect items that had already been
  committed. The server's `staged` array is now authoritative whenever it is present (an empty array
  is an answer), the browser copy is the fallback for uploads that were never staged on the slot, and
  the status line says which of the two the selection came from.
- **`on_reject` is reachable** (#11): a select in the destinations pane decides whether a "Next
  bucket" click falls through to the runner-up or files into `_rejected`. It is remembered per folder
  (`localStorage`) and sent with the commit; the CLI's `--on-reject reject` has an HTTP equivalent
  now, with a test that the file really lands in `_rejected/`.
- **Colab cell for the sorter** (#14): the notebook had cells for translator/librarian, redraw, video
  and upscale but none for the slot the nh-dw wiring depends on. It downloads every `library-app/*.py`
  through the contents API (fallback list for rate limits), takes `SorterToken`/`MediaRoot`/
  `SessionDir`, starts on 5013 and only tunnels when a token is set — because the slot now refuses a
  public bind without one. `--url` is taken from `/content/koboldcpp_endpoint.json` so **Re-ask
  model** works in Colab, and the health line prints `media_review` and the model name.
- **Download lists cannot rot** (#13): `tools/check_colab_packages.py` compares every `PKG_FILES`
  list with the package on disk (and the sorter cell's fallback with `library-app`), and
  `python-security.yml` runs it. Verified in both directions: a phantom file and a missing
  `sorter.py` both fail.
- **Docs split** (#19): `CHANGELOG.md` carries one line per round, `WORKLOG.md` keeps the reasoning
  and gained an index, `README.md` starts with a pointer to both, and the root README has a
  "Companion Python tools" table (slots 5005/5013/5010/5011/5012) so the tooling is findable.

Tests: 112 -> **113**.

## The page is a file, and the codec no longer guesses

- **`web/review.html`**: `REVIEW_HTML` was a 24 KB string inside `sorter.py` — impossible to lint,
  syntax-check, or diff like the code it is. It is now a real file served by `review_page_html()`,
  which re-reads on mtime (edit it and press reload, no restart). The slot warns at startup when the
  file is missing, `GET /` answers with a clear 500 rather than a stack trace, and
  `tools/check_review_page.py` (in CI) verifies the doctype, the closing tag, one `<script>`, every
  id the script looks up, that no token is baked in, and — when Node is present — `node --check` on
  the script block. All four failure modes were verified by breaking them on purpose.
- **The Colab cell follows the page**: it now fetches `web/review.html` too, and
  `check_colab_packages.py` fails if the fallback list loses it, so a rate-limited run cannot serve a
  slot with no page.
- **Mihon packed categories** (#22): `MihonManga.categories` reads field 17 whether Mihon writes one
  varint per category or a packed length-delimited blob, and `with_categories` always re-emits
  varints. Previously a packed encoding looked like "no categories" and a rewrite dropped every
  membership; refusing would have been safe but a decoding fix is strictly better.
- **`read_journal(limit=None)`** (#9) means "the whole log" instead of passing `JOURNAL_MAX_BYTES`
  as a line count from `replay_staged`.

Tests: 113 -> **116**.

## The 4.9 k-line file becomes a package (review #14, stage 1)

`sorter.py` held 4,908 lines and **126 top-level definitions**: the protobuf codec, the rules
engine, the media flow, the Mihon flow, the HTTP slot and the two-pane page's server side — while
`manga-picture-upscale/` next door is a properly split package. The review's suggested fix
(`library-app/sorter/`) cannot work as written: `library-app/sorter.py` *is* the entry point (the
Colab cell runs `python3 sorter.py serve`), and a package directory shadows it. So the package is
`library_sorter/` beside the script, and the script stays a **façade**.

**Why blocks, not slices.** A first pass with `ast` showed the topics interleave: `rules` code sat at
458–713, 942–1244, 1353–1401, 2203–2217 and 3538–3609, because everything added after the first
review was appended near its caller instead of its family. Cutting line ranges would have gutted the
file, so the move collected **named AST blocks** (`{"module": {"names": [...], "blocks": [[start,
end], …]}}`), merging adjacent blocks, and extended each one upward over its own comment lines but
never over a `# ---- #` section banner.

**What moved (1,502 lines).**

| Module | Lines | Contents |
|---|---|---|
| `common.py` | 261 | `ModelError`/`SlotError`, `warn`/`info`/`now_iso`/`chunked`, `atomic_write_bytes`, `sha256_file`, `norm_text`/`slugify`, `SlugRegistry`/`unique_destination`, `_move_file`/`_move_with_sidecar`/`_patch_sidecar`, `is_loopback`, the two `urllib` shims, `LOOPBACK_HOSTS`, `die` |
| `protobuf.py` | 350 | `_pb_read_varint` … `load_backup`: codec, gzip/zip/raw containers, `MihonCategory`/`MihonManga`/`MihonBackup` |
| `rules.py` | 709 | `Haystack`, `Bucket`, `RuleSet`, `load_rules`/`default_rules`, the five prompts, `_LABEL_SYNONYMS`, `canon_label`, `*_haystack`, `make_decision`, `resolve_bucket`, `looks_ambiguous`, `candidate_buckets`, `default_bucket`, `rules_fingerprint` |
| `journal.py` | 182 | `REVIEW_SESSION`/`REVIEW_JOURNAL` + `_SESSION_LOCK`, `read_session`/`write_session`, `journal_append`/`read_journal`/`_entry_id`, `staged_changes`/`replay_staged` |

`sorter.py` went 4,908 → 3,479 and keeps the CLI, `chat`/`check_model`, `DecisionCache`, the media
and Mihon flows, the slot and `review_page_html`.

**Keeping 116 tests green without editing them.** The tests reach into `sorter.` for
`pb_fields`, `RuleSet`, `SlugRegistry`, `_move_with_sidecar`, `replay_staged`, the constants… so the
façade imports every moved name back (`from library_sorter.rules import (Haystack as Haystack, …)`)
and lists all 88 in `__all__`. That is also what pyflakes needed: this version does not treat a
redundant alias as a re-export, but `__all__` marks the names as used, so the CI static check stays
clean without `# noqa` noise.

The four new `TestLayering` tests are the split's own regression net: `__all__` resolves and has no
duplicates; `sorter.pb_fields is library_sorter.protobuf.pb_fields` (same objects, not copies); an
`ast` walk of `sorter.py` proves no moved definition was left behind to shadow the module; and a
subprocess asserts `import library_sorter.*` leaves `"sorter" not in sys.modules` — the leaves must
never need the CLI.

**Pyflakes did the import bookkeeping.** First run after the move named exactly what each module
needed (`json` for `_patch_sidecar`, `difflib`/`hashlib` for the rules engine, `die` via `common`)
and what it did not (`struct`, `zipfile`, `Counter`, the module-level `urllib.parse`). Four orphan
section banners were left in the façade where code used to be; they were moved to head the modules
they describe instead of being deleted.

**Colab + CI.** The sorter cell asks the contents API for `library-app/*.py`; it now makes a second
call for `library-app/library_sorter`, downloads to `{DEST}/library_sorter/`, and the fallback list
carries all five package files. `check_colab_packages.py` derives the required entries from
`library_sorter/*.py` on disk, so a new module fails CI until the cell lists it (verified by
renaming an entry: the check named it and exited 1).

**Two things the live smoke test caught** (both pre-existing, both fixed here because they are
two lines each and the review log is the point of rounds 5–8):

- `media_apply_answers` wrote the session's `committed` list from `answers.truth` — a **boolean** —
  so the resume record read `{"key": "hero.png", "bucket": true}`. The move was correct; the log
  was not. `review_media` now returns its resolved `changes` (`id`/`from`/`to`), and `committed`
  records the answer's bucket, else where the review put it, else the staged target, else `kept`.
  Driving the pane by hand is how this surfaced: a "no" landed in `Scenery` and the session said
  `true`.
- `Answers.from_rows` reads `path`/`dest`/`src`/`key`/`title`/`name` (or `keys`), so a row shaped
  `{"id": "hero.png", "bucket": "Scenery"}` — the shape the *staged* entries use — was dropped
  silently: 200, `asked: 0`, nothing moved, indistinguishable from "nothing to do". It is a 400 now,
  naming the accepted fields. The page always sent `keys`, so no test noticed; the API doc is wider
  than the page.

Tests: 116 -> **122**.

## Pending defined once, and a finding that did not survive its own measurement

Review #12 ("each Load and each Finish walks the entire tree") looked like the last real performance
item, and the plan was a bounded walk with an `rglob` fallback. The first job was to measure.

**First implementation was 15x slower.** Replacing `rglob` with
`root.iterdir()` -> `child / "_ambiguous"` -> `child.is_dir()` cost **65.6 ms** on a 20k-file library
where `rglob` took 4.4 ms, because `Path.is_dir()` issues one `stat` per entry while `rglob`'s
scandir-based selector uses the type the directory listing already carries. Re-written on
`os.scandir` + `DirEntry.is_dir()` it came back to 4.2 ms -- and that measurement is the reason the
final code does not use `pathlib` for a walk.

**Then the premise fell apart.**

| Tree | `rglob` | bounded walk |
|---|---|---|
| 20,000 files, 12 dirs (flat, the common case) | 4.47 ms | 4.16 ms |
| 10,000 files, 1,242 dirs (`album/year/month/`) | 16.40 ms | 2.16 ms |
| 2,000 pending pictures in one group | 26.87 ms | 7.48 ms |

The walk is cheap: 4 ms typical, 17 ms on a pathological tree, paid once per Load. The numbers also
showed where the queue's cost really is -- **per pending item** (80 ms for 2,000 pictures = sidecar
JSON + candidate shortlists), not per library file, which is the opposite of what the finding assumed.

**And the bounded walk had a correctness smell.** It only looked two levels deep, so a group nested by
hand (`Objects/a/b/_ambiguous/`) was invisible *whenever a shallow group existed* -- found when alone,
skipped when not, the worst of both worlds. A picture that never gets reviewed is worse than 14 ms, so
the walk stays `rglob`, and the docstring now carries the numbers plus the one condition under which to
revisit it.

**What the round actually delivered.** The pending definition had been written three times
(`review_media`, `media_review_queue`, `media_recheck`) -- the drift #5 fixed for the rules taxonomy. It
is one function now, `_ambiguous_groups`, and writing its tests found two live bugs:

- the filter was "a file that is not `.json`", so a stray `notes.txt` inside `_ambiguous/` counted as
  a pending picture and a Finish would have moved it into a bucket. It now requires one of the
  extensions a sort run actually copies (`IMAGE_EXTS | EXTRA_EXTS`).
- under `--layout tree` the bucket was read as `path.parent.parent.name`, which is the *dimension*
  folder: the pane asked "Keep this in real_life?" and computed the shortlist from `real_life`
  instead of `Charts & Data`. Both sites now take the first path component under the root; a "yes"
  still promotes in place, inside the dimension folder.

Verified live on the slot: 4 pending (`Characters`, `Objects`, `Scenery`, plus a tree-layout
`Charts & Data/real_life/_ambiguous/chart.png`), the stray `notes.txt` untouched, the deep group named
`Charts & Data`, a cross-bucket move landed in `Charts & Data/box.png`, and the journal records the
true `from` bucket.

Tests: 122 -> **128**.

## One test harness, four tests nobody had written, and a reset that hid a message

Round 16 was #20 + #21: the test harness duplication, then the four tests the original review listed
and nobody had written. The order matters -- the mixin is what makes the tests cheap.

**#20, the mixin.** `TestMediaSlot` used to re-declare `call`, `call_json`, `start_slot` and
`multipart` as wrappers around `TestSlot`'s, because subclassing a `TestCase` re-runs its tests. A
`SlotHTTPMixin` is the honest shape: both classes inherit it, neither inherits the other, and the
wrappers are gone. `start_slot` grew `max_upload_mb` and `extra`, so a test can set a flag without
building argv by hand -- which is exactly what the two new tests needed.

**#21, re-audited before writing anything.** Of the eight tests on the list, four were already
covered by later rounds (basename collision, exposure refusal, `_rejected` over HTTP, the
`--allow-anonymous` warning). The remaining four are now in `TestSlotLimits` and
`TestJournalResilience`.

**The bug the upload test found.** The first version of the cap test used 1 MiB + 4 KiB against a
1 MiB cap and passed, because the whole body fits in a socket buffer and the client finishes writing
before the server closes. Driving the same thing against the live slot with a 3 MiB body produced
`Broken pipe` in the caller: `_slot_multipart` decided "too big" and returned 400 without reading the
body, so the unread bytes became a TCP reset. A browser `fetch` reports that as a network error --
"your body is too big" was unreachable for any upload larger than the socket buffer. Both refusal
paths (the 4 MiB JSON cap and `--max-upload-mb`) now drain the body up to `DRAIN_CEILING` (64 MiB)
before answering, and the test uses a body bigger than a socket buffer so it would have caught it.
Removing the drain makes both tests fail; that is how they were checked.

**Dialog on rotation.** The first rotation test asserted "no record is ever lost" and failed with
records 0-3 missing: the journal keeps **one** generation (`review-journal.1.jsonl`), and a second
rotation replaces it. That bound is deliberate (the snapshot is the resume source; the journal is
history), so the test now pins what is actually promised: a contiguous recent tail, no record written
twice, live file bounded.

**The concurrency test is not theatre.** With `_SESSION_LOCK` swapped for a no-op, eight threads
merging `committed` entries lose writes and the test fails; with the lock it keeps all 24. The HTTP
half is the other guarantee: six stage clicks fired at once all appear in the journal, because every
click is logged (round 9's rule) even when two land in the same instant.

Tests: 128 -> **135**.

## The rest of the file becomes a package (review #14, stage 2)

Stage 1 left a façade of 3,571 lines holding the media flow, the Mihon flow, the HTTP slot and the
CLI. Stage 2 emptied it: `sorter.py` is **598 lines** — a docstring, the `sys.path` bootstrap, the
re-export block and `if __name__ == "__main__"`. The package is twelve files / 5,242 lines.

| Module | Lines | Units |
|---|---|---|
| `media.py` | 1,114 | 21 |
| `slot.py` | 849 | 17 |
| `mihon.py` | 810 | 12 |
| `cli.py` | 349 | 7 |
| `review.py` | 261 | 9 |
| `model.py` | 205 | 6 |
| `suggest.py` | 137 | 4 |

**The plan was group-per-topic, and the graph made it easy.** Before writing anything the units were
grouped and their references counted: `media → model, review, suggest`, `mihon → media, model,
review, suggest`, `slot → media, mihon, review`. Three modules in the middle, no cycles, so the write
order was the dependency order and pyflakes could be trusted as the checker.

**The one thing the plan got wrong: the CLI could not stay put.** `_slot_sort_mihon` does not call
`cmd_mihon` with a hand-built namespace — it builds **argv** and hands it to `build_parser()`, because
the Mihon flags have defaults worth reusing rather than copying. A parser in the façade would have
made `slot → sorter → slot`. So `build_parser`/`main` and the three small commands moved into
`cli.py`, and `slot._parser()` imports it inside the function: one lazy import, at the single place
where the CLI really is the interface. `TestLayering` now imports all eleven modules in a subprocess
and asserts `'sorter' not in sys.modules`, which is what stops that import drifting to module level.

**Three defects the move exposed.** Moving code is the cheapest audit there is, and this one paid:

1. **`_LABEL_LOOKUP` was filled by a loop, not a literal.** Stage 1 moved `_LABEL_SYNONYMS` and
   `_LABEL_LOOKUP = {}` into `rules.py` but not the module-level `for` loop that populates the lookup,
   which is not a definition and so was not in the name map. It stayed in the façade and ran against
   the *imported dict object*, so `sorter.py` behaved perfectly while `import library_sorter.rules`
   alone had an empty lookup: `canon_label` would silently canonicalise nothing. Anyone importing
   the package directly — which is exactly what the new `cli.py` does — would have shipped with
   weaker label matching, and no test would have noticed, because every test goes through `sorter`.
   The loop now lives under the declaration it fills.
2. **Patching the façade can patch nothing.** The tests reach for module globals by name
   (`sorter.REVIEW_PAGE`, `sorter._ambiguous_groups`, `sorter.RETRY_SLEEP = 0`). After the split those
   names still exist on the façade, but the code reads its own module's global, so the patch changes a
   binding nobody reads. A patch that silently does nothing usually leaves the test passing — the one
   case that failed loudly (`_ambiguous_groups` → "recheck made its own list") was an assertion
   *inside* the patch. The suite now has `owning_module()`: it finds the `library_sorter` module whose
   namespace holds that same object and patches there, so a name that moves again fails with a clear
   message instead of passing quietly. For stdlib modules (`os`, `shutil`, `ET`) the test imports the
   module itself, since patching an attribute on the one shared module object is the same thing.
3. **The leaf test was too small to mean anything.** It imported four modules. It now imports all
   eleven, which is the only version that can catch a lazy import promoted to module scope. A fifth
   test imports `library_sorter.rules` on its own and asserts `canon_label('subject', 'human')` is
   still `character`; deleting the fill loop makes it fail, which is how it was checked.

**`--help` is byte-identical, checked, not assumed.** The long description was `sorter.py`'s docstring
and `argparse` prints `__doc__` as the description; moving the parser would have silently replaced
thirty lines of help with "The command line: one parser, one `main`…". So the description moved to
`cli.py`'s docstring verbatim and the façade got a short one of its own, then the seven help screens
were diffed against the previous commit (a copy of the old `sorter.py` in a temp dir, so `prog` matched
too): identical, to the byte. The façade's docstring now documents the module order instead, which is
what a reader of `sorter.py` actually needs.

**Verification.** 136 sorter tests, 63 librarian, 40 upscaler (2 skipped), pyflakes clean over the
façade + twelve modules + the tests, `check_review_page` and `check_colab_packages` green (the Colab
fallback list grew by seven modules — the check caught that before I did), and a live slot on 5013:
page byte-identical to `web/review.html`, `/api/health` answering, `POST /api/media/queue` returning
the four pending pictures, `POST /api/sort/mihon` returning a 238-byte restorable backup.

**Left:** #15 (`pyproject.toml`, metadata only) and the real-device pass. There is no structural work
left on the list, which means the next round is about the model, not the code.

## A manifest nobody executes rots (review #15)

The last item on the review list, and the smallest: `library-app` had no `pyproject.toml`, no
`requirements.txt`, a test suite that bootstrapped `sys.path` by hand, and one optional dependency
(Pillow) that was imported in a `try:` block and documented nowhere. It is now a file — stdlib-only
`dependencies`, `images = ["Pillow>=10"]` as the single extra, `library-sorter` and
`library-librarian` as real console scripts, `py-modules = ["sorter", "librarian"]` plus
`packages = ["library_sorter"]`, which is exactly the tree after round 17. `pip install -e
'library-app[images]'` works, `library-sorter --help` prints the same seven command groups as
`python3 sorter.py --help`, and `import sorter` no longer needs the cwd to be `library-app`.

**The interesting part is not the TOML, it is what keeps it true.** A manifest is a set of claims
about a directory that nothing checks, so it drifts the moment a module is renamed — and the failure
mode is nasty: `pip install` keeps succeeding, the package keeps importing, and one entry point
silently points at a function that moved. `TestPackaging` (5 tests) reads the file the way `pip`
would and fails on drift:

| Check | What it catches |
|---|---|
| the extra exists and names Pillow | someone "fixes" an import by making Pillow required, or drops the extra |
| every `module:attr` in `[project.scripts]` imports and is callable | a renamed `main`, a moved command |
| declared `py-modules`/`packages` == modules and packages on disk (minus `tests`) | a new top-level module that would not be installed, a deleted one still claimed |
| the README documents `pip install` and `[images]` | the extra becoming folklore |
| `web/review.html` is at `sorter.REVIEW_PAGE` and is not claimed as package data | the page moving, or the manifest lying about shipping it |

Breaking a script target and dropping `librarian` from `py-modules` makes two of them fail — checked
that way before writing the docs. CI goes one step further than a test can: it runs
`pip install -e library-app` and both console scripts in the 3.11/3.12/3.13 matrix, which is the only
check that exercises the build backend instead of parsing its input.

**Two deliberate non-fixes, written into the file rather than papered over.** The Colab cell
downloads files with the contents API because it runs from a bare checkout of whatever branch the
user picked — installing cannot replace that, so the notebook keeps downloading and
`tests/*.py` keeps its one-line `sys.path` bootstrap (`python3 library-app/tests/test_sorter.py`
must work with nothing installed, which is how CI and every bug report run it). And a wheel would
not carry `web/review.html`, which sits beside the modules because `sorter.py` is the entry point,
so the file says "editable install" out loud instead of pretending the package is wheel-complete.
`requires-python` is `>=3.11` for a mundane reason — `TestPackaging` parses the manifest with
`tomllib` — and the CI matrix starts there anyway.

`tests/__init__.py` was the one thing needed to make `python -m unittest discover` work at all
(`discover` refuses a start directory it cannot import), so the newcomer command in the README is
now `python -m unittest discover -s library-app/tests -t library-app`: 204 tests, no install, no
flags, both suites.

Tests: 136 -> **141**. Nothing else in the tree changed, and the review list is now empty for the
first time: #1–#24 are all closed, so the only thing left is the real-device pass.

## A second endpoint for the hard 5%

The sorter has always had two kinds of model call: the bulk pass that files everything, and the
escalation that argues with the few items the first pass could not settle. It also only ever had one
endpoint, which quietly coupled two decisions that have nothing to do with each other — "what do I
run for 10,000 pictures" and "what do I run for the 5% I actually care about".

`second_opinion(base, ...)` took the endpoint as a parameter from the day it was written; the CLI
just never let you set it. So this round is mostly plumbing, and it is the plumbing that matters:
`--second-url` / `--second-api-key` on `media`, `mihon` and `serve`. The bulk pass uses `--url`,
full stop. Only the escalation goes elsewhere, and in the slot that means the "Re-ask model" button
and the escalation inside `/api/sort/mihon`.

**Credentials were the one real design question.** `librarian.request_headers` binds the API key to
the origin it was resolved for — a rule added when the librarian learned not to forward Colab
passwords across a redirect. A second endpoint on another origin therefore arrives *unauthenticated*,
which is safe but useless if that endpoint wants a token. The fix is not to relax the binding: it is
`chat(..., api_key=None)`, which builds headers with the origin check switched off and adds exactly
the key the caller passed. `--second-api-key` is what passes it, and if it is missing for a
cross-origin second endpoint the startup check says so in as many words.

**A broken second endpoint must not cost the run.** `check_second()` probes once at startup and
warns for the three ways this goes wrong — unreachable, `vision=false`, or the same URL as `--url`
(which is not an error, just a pointless split) — and does not die. Per item, the escalation loop
already had the right behaviour from round 9: a model error increments a counter, warns on the first
and the last, and leaves the item with its first reading and its review flag. The new test asserts
exactly that: a dead second endpoint still produces a sorted library, one flagged picture, and
`bucket == "Objects"` from the first pass.

**Why this is worth a round at all** — the answer to "why not just run Q4?":

| Lever | Frees on a T4 (8B) | Costs |
|---|---|---|
| 32k -> 16k ctx | ≈2.2–2.4 GB | smaller batches |
| Q6_K -> Q4_K_M | ≈1.7 GB | a re-download; label quality holds for 8-way buckets |
| **a second endpoint** | **0 GB on the primary** | one more server, used for ~5% of items |

Put the cheap model on the bulk pass and the good one behind `--second-url`: the escalation can be a
Q8/f16 build, a 30B/32B on a paid GPU, a CPU-only model, or a patched fork nobody wants in the main
path. That is also why this round came before any Molmo/sorting-sidecar work: those arrive as *a URL*, not
as changes to the primary path, and now there is somewhere to put them. `MODEL.md` carries the
arithmetic and the order to spend bytes in (context first, then quant, then a second endpoint; never
quantise the mmproj — vision degrades first).

**Tests (12 new, 141 -> 153).** Routing (the bulk pass must not touch the second), the default (one
endpoint does both), per-endpoint bearers (primary key never crosses origins), a dead second
endpoint, the Mihon escalation, the slot's health/re-ask/argv forwarding, flag presence on exactly
the three commands that call a model, and one the live smoke produced: a slot started with *only*
`--second-url` refused the re-ask, because the route still demanded a primary endpoint. Two mutations
were checked: routing the escalation back to `base` fails three tests, and making the slot's re-ask
ignore the second endpoint fails another.

## The plan becomes a gate (round 20)

Everything on the review list is closed, every offline suite is green, and the last two rounds added
a manifest and a second endpoint — so the document that said "here is the build order" was answering
a question nobody has any more. The honest state is: **one unmeasured thing is left**, and every
option we have been discussing (bigger quants, a 30B, Molmo, a sorting sidecar) is a *response* to that
measurement, not a next step. So `WORKLIST.md` now opens with that instead of a checklist.

**Why a gate and not a task list.** We can argue about Q4 vs Q6, Molmo vs Qwen, sidecar vs prompts
for another ten rounds, and none of it is decidable offline: the only facts that pick between them
are the confusion matrix, the review volume and the escalation share from a real library slice. So
Phase 0 lists the seven numbers to record — per-bucket miss rate, review share (bar: ≤20%), how often
the default is right (≥80%), escalation share (≤20%), restore success, time/tokens per 100 items,
VRAM headroom — and Phase 1 is ordered by cost with each step *chosen by* those numbers: prompts
(free) → rules (free, user-owned) → the escalation model (a flag now) → a sorting sidecar (only if
the misses are geometry-shaped).

**Triggers instead of dates.** Phase 2 is a table of deferrals, each with the event that unfreezes
it: Molmo 3 when llama.cpp #34191 merges (it is open, the port works, it needs a rebase onto the
restructured `tools/mtmd/`), a sorting sidecar when Phase 1's condition holds, 30B/32B when a 24 GB
GPU exists, multi-view identity when that sidecar exists, Qwen3-VL-Embedding when ~200 labelled pairs
exist to validate it. Nothing in that table needs arguing about now, which is the point.

**Two documents were actively wrong.** `HANDOFF.md` still announced itself as "read this first" with
a current-state table from the PR #4 era — the branch, the base commit, the test counts, the file
layout, all of it superseded. It now opens with a historical banner and a pointer to §S; what it
uniquely holds (the PR #1–#4 history, the upstream-sync runbook) survives. And the stage-1 checkbox
in `WORKLIST.md` still said "Remaining: `media.py`, `mihon.py`, `slot.py`" two rounds after those
moved.

**One thing the revision deliberately does not do:** rewrite §A. The long-form checklist is where the
reasoning behind each decision lives, and a plan that quietly rewrites its own history is how you end
up unable to answer "why is this like this". §A stays; the new section sits above it and says what is
current.

No code changed this round, so the suites are unchanged: 153 / 63 / 40, 216 under one discover.

## The worksheet makes the gate measurable (round 21)

Round 20 turned the plan into a gate: one real-device pass, seven numbers, a bar for each. What it
did not do is make producing those numbers cheap, and a gate whose numbers come from scrolling a
JSONL file by eye is a gate that will be negotiated with. So this round is a single tool —
`tools/phase0_report.py` — whose entire job is to read what a run already wrote and print the table.

**Why a script and not a checklist.** All seven numbers are already on disk, just in four different
places: counts and deciders in `sort-report.jsonl`, throughput in `sort-manifest.jsonl`'s `ts`,
per-bucket misses in the review artefacts, and the escalation share in a `source` suffix. Any one of
them is a `grep`; all seven, consistently, with the same bars applied, is a tool. It also means the
numbers are reproducible by someone else from the same folder — which is the difference between a
measurement and a recollection.

**It can't lie about three of them.** VRAM headroom needs `nvidia-smi` during the run, the phone
restore needs a phone, and tokens per 100 needs the slot's log; none of those exist inside the sorted
folder. The tool prints them as blanks under a "fill these in by hand" heading. That was a deliberate
constraint rather than an omission: a worksheet that silently estimates the numbers it cannot see is
exactly how "the T4 has headroom" becomes an assumption nobody verified.

**The unreviewed majority was the real defect.** Miss rate and default-hit rate can only be computed
over items a human actually looked at, and the shape of a real pass is 100 items sorted, 4 reviewed.
Reporting "0% miss rate" off those four is worse than reporting nothing, because it reads like a pass.
Hence `--audit N`: a seeded sample of the *unreviewed* items written out with empty `verdict` fields,
labelled by hand in five minutes, and folded back in automatically on the next run (no `--labels`
needed, which is the flag nobody remembers). `--seed` exists because the first version of the test
suite assumed which filenames the sample would contain, and it didn't.

**Two counting bugs, both fixed.** The first: `+2nd` — the escalation marker — was falling into the
`model` bucket, so the decider breakdown both double-counted those items and could show a decider
total above 100%. Deciders (rule / model / default, summing to the item count) and the escalation
share are now two separate lines, and that is the honest framing anyway: escalation is a *cost*
number, not a fourth opinion. The second: "which items are still unreviewed" was implemented with
the resolver that falls back from a path to a bare name, so every report row matched itself and the
audit sample came out empty. Filtering on the answered set instead of a lookup fixed it, and the
lesson generalises — a lookup with fallbacks answers "can this key be resolved", not "was this key
answered".

**Verified end to end on a synthetic 12-item folder** (4 flagged, 1 genuine miss, 2 escalated):
`Characters 5 (41.7%) reviewed 2, 0.0%` · `Scenery 4 (33.3%) reviewed 1, 100.0%` ·
`Objects 3 (25.0%) reviewed 1, 0.0%`; `Who decided: model 58.3% (7) · rule 41.7% (5)`;
`Re-read by the escalation pass: 2 (16.7%)`; review volume 33.3% **FAIL**, default-right 75.0%
**FAIL**, escalation 16.7% **PASS**, with `Where the misses went: Scenery -> Charts & Data (1)` —
i.e. it points Phase 1's cheap prompt/rules step at a named confusion instead of at everything. On
that fixture `--strict` exits 1, which is the behaviour a Colab cell needs to gate on.
`12 items in 9.0 min → 1.3/min` comes from the manifest timestamps, coffee breaks included.

**The sorting-sidecar question, answered** (it was called a "detector sidecar" at the time, and round
22 renamed it for the job rather than the technique). The obvious follow-up to Phase 1 step 4 is "does it
search Mihon, or does it do the sorting?" — the sorting. A sorting sidecar answers questions about
the *image itself* (where the crop box is, which region is the subject/face/text, whether two
pictures are the same object), which improves a bucket and its confidence for `media`. Nothing about
it touches Mihon `find`: that path is `librarian find` over the catalog, plus the `--second-url`
shortlist when a single reading is ambiguous. They are different jobs with different failure modes
(a wrong bucket versus a wrong search result), and only the first one is geometry-shaped. Written
into `WORKLIST.md` Phase 1 so the next session doesn't re-litigate it.

**It travels with the notebook.** The Colab cell already asks the contents API for every module
rather than keeping a list, so it now asks for `library-app/tools/` as well and the fallback list
(what a rate-limited run uses) carries `tools/phase0_report.py`; `check_colab_packages.py` walks
that list and fails on a name that does not exist. A Phase 0 pass can therefore be scored in the
same session that produced the folder, which is where the folder actually lives.

Suites this round: **162 / 63 / 40** (2 skipped), **225** under one `discover`, `check_review_page`
and `check_colab_packages` green, pyflakes clean including the new `tools/` directory. Phase 0 itself
still needs the Colab session and a real library — this round only made it cheap to score.

## Named for the job, and one preset per job (round 22)

Two small things that were making the plan harder to read than it is.

**The name.** "Detector sidecar" described the *technique* and hid the *purpose*, and the purpose is
the whole point: the sorter sorts files into buckets by tag, and a sidecar only ever helps that by
answering questions about what is inside a picture. Called a detector, it sounded like a search
feature — which is exactly the question that came back ("is this for Mihon or for sorting?"). So it
is a **sorting sidecar** now, in the plan and in every doc that mentions it. "Detection" stays where
it is literally true (Grounding DINO is an object detector; SAM produces masks) — renaming *those*
would be lying in the other direction.

**The presets.** One `Library Vision 8B (Library)` preset served both jobs, which forced one context
size onto two opposite requests: `sorter.py media` sends **one 1024 px picture** and wants ~200
tokens back, while `librarian.py index/find` sends **up to five ≤448 px pictures** and writes long
descriptions. 32k for the sorter wastes ≈2.4 GB of a T4; 16k for the librarian truncates the batch.
The lazy fix is to quantise down until both fit, and that is precisely the trade nobody wants — so
the split is by *window*, not by *quality*:

| Preset | Job | Ctx | T4 |
|---|---|---|---|
| `Library Sort 8B (Library)` | `media` / `mihon` | 16384 | ≈9.9 GB (Q6_K 6.7 + mmproj 0.75 + KV ≈2.4) |
| `Library Find 8B (Library)` | `index` / `find` | 32768 | ≈12.3 GB |

Same Q6_K weights, same mmproj-Q8_0, same abliterated model in both — the only thing that changes
is how much window you pay for. It also puts the *first* lever from `MODEL.md`'s "what to cut first"
into the notebook instead of into a paragraph people skim: row one of that list was always "drop ctx
to 16k if you are one-image-at-a-time", and now one dropdown entry does it.

**The drift this creates, and the check for it.** A preset name lives in four places — the dropdown
list, the `if Template ==` branch, `MODEL.md`, and every doc that says "pick this one". Renaming one
of them and not the others is how a user selects a preset that loads nothing, or loads a model with
no mmproj and therefore no image input at all. `tools/check_colab_packages.py` already guarded the
*sitter's* Colab download lists against exactly this class of rot, so it now guards the presets too:
offered by the dropdown, complete (`Model` + `CustomMmproj` + `CustomCtxSize`), documented in
`MODEL.md`, and no branch that nobody can select. CI runs it, so the failure lands in a pull request
rather than in a user's Colab session.

**Why the 30B question got arithmetic instead of an opinion.** "A 30B is a bit much" is right, and
it deserved numbers rather than agreement: at Q3_K_M the 30B-A3B is ≈14.8 GB *plus* ≈0.9 GB mmproj
*plus* a 4k window ≈ 16.3 GB against a 15 GB T4; the 32B dense is worse (≈17.7 GB). Q2 weights would
nominally fit and would lose the `items[]` schema first — the model would come back with the wrong
number of answers, which costs re-asks and review items, i.e. it is slower *and* worse. And the
"bonsai" route (prune / 1-bit re-parameterise it) is not this model at a smaller size: it is another
model, with another mmproj question and another confusion matrix to earn. So the honest line is 8B on
a T4, 30B when someone has a 24 GB card, and `--second-url` is the seam that makes the second case
zero code.

**What the sidecar costs, written down.** Same round, because "does it eat RAM" is a fair question to
ask before anything is built: 0 GB of the primary endpoint's VRAM (it is a separate process and can
live on the CPU), RAM equal to whichever model it points at (sub-GB to a few GB for the
grounding/segmentation class), **off by default**, and a missing or dead sidecar degrades to "keep
the first reading", which is already the escalation path's contract. It also stays firmly a *sorting*
feature: `librarian find` and the `--second-url` shortlist answer "which of my things is this" and
need none of it.

Suites unchanged this round (no library code path changed): **162 / 63 / 40** (2 skipped), **225**
under one discover; `colab.ipynb` is still valid JSON, `check_colab_packages` now reports
"4 download list(s) match the packages, 2 library preset(s) complete and documented", and pyflakes is
clean.

## "It loads, it's just slow" — correcting a claim I had made too strong (round 23)

Round 22 ended with "8B on a T4, 30B only when the machine is 24 GB", justified by arithmetic: 30B
at Q3_K_M is ≈16.3 GB with its mmproj and a 4k window, a T4 has 15 GB, therefore it does not fit. The
arithmetic is right and the conclusion was wrong, because the premise was "fits **in VRAM**" and
nobody said that part out loud. The obvious question — "Colab has CPU and RAM too, can't they be
combined?" — is the correction.

**Yes, and it is not even an option you have to find.** `--gpulayers` (`-ngl`) defaults to `-1`,
which is *autofit*: KoboldCpp fills VRAM with as many layers as fit, keeps the KV cache in VRAM, and
runs the rest of the layers on the CPU with their weights coming from system RAM. `-ngl 0` is
CPU-only; a positive number is a manual split. For a MoE there is also `--overridetensors` (`-ot`),
which is llama.cpp's tensor-level override: keep the expert blocks in RAM, leave attention on the
GPU. So a free Colab T4 — ≈15 GB VRAM plus ~12 GB of system RAM, ≈27 GB combined — does load a 30B:

| Model | Total (weights + mmproj + 4k) | On GPU | In RAM |
|---|---|---|---|
| 8B Q6_K (`Library Sort`/`Find`) | ≈9.9–12.3 GB | all | 0 |
| 30B-A3B Q4_K_M | ≈20.2 GB | ≈13.5 GB | ≈6.7 GB |
| 30B-A3B Q3_K_M | ≈16.3 GB | ≈13.5 GB | ≈2.8 GB |
| 32B dense Q3_K_M | ≈17.7 GB | ≈13.5 GB | ≈4.2 GB |

**Why it still does not go in the bulk pass.** Not capacity — *prefill*. The sorter's unit of work is
one 1024 px picture ≈ 1.3k tokens of prefill plus a ~200-token answer, and prefill is precisely the
step where CPU-resident layers hurt most: the whole picture has to be pushed through every layer
before a single token comes out. Moving 15–35 % of the layers to the CPU lands in "several times
slower per picture" territory, and a run of 100+ pictures is then measured in an afternoon instead of
minutes. That is the same trade as dropping `--max-side`, except with nothing to show for it on the
quality side, because the 8B is already the model that gets most buckets right.

**Why it does belong behind `--second-url`.** The escalation pass sees 5–10 % of items. There, "several
times slower" is several times slower *on ten pictures*, which is affordable — and it is exactly the
shape `--second-url` was built for in round 19: the bulk pass stays on the resident 8B, the leftovers
go to a model that would never survive a whole run. So the 30B gets two triggers instead of one
("a 24 GB GPU" for full residency, "Phase 0's seconds-per-100 says the offloaded one pays" for partial
residency), and both are config changes rather than code.

**What did not change.** Q2 weights are still not a plan: at that point the `items[]` arity goes
before the accuracy arrives, and re-asks cost more than the bigger model saves. And "bonsai"-style
pruning/1-bit re-parameterisation is still a different model with a different quality question to
re-earn — that objection was about *the model changing shape*, not about capacity, so the offload
correction does not touch it.

The meta-lesson is worth keeping: "does it fit?" was the wrong question, and the docs now ask "what
does it cost?" with a units column — VRAM, RAM, and seconds. All three appear in Phase 0's worksheet,
which is why this costs a paragraph and a table rather than a rewrite.

Suites unchanged (**162 / 63 / 40**, **225** under one discover), `colab.ipynb` valid JSON,
`check_colab_packages` still reports 4 download lists + 2 complete presets, pyflakes clean.

## The default is a decision, so the default is the job (round 24)

Every round of docs so far said the same thing in different words — this repo exists to sort a
library — and then the first thing a Colab session did was load `Gemma4 E4B Uncensored (General)`,
a general-chat model with no relevance to `sorter.py` or `librarian.py`. Anyone following the
quickstart had to change the dropdown before the first run meant anything, and anyone who did not
change it got a server with a model that would happily chat about a picture instead of bucketing it.
A default that every documented path overrides is not a default; it is a step.

So `Template` now opens on **`Library Sort 8B (Library)`**. Reasons, in order:

1. **The sorting job is the headline.** `WORKLIST.md` gates everything on sorting measurements, the
   Phase 0 worksheet scores sorting runs, `--second-url` exists to improve sorting calls. The default
   should be the model that does the thing the repo is for.
2. **It is the most headroom for the money.** 16k ctx, ≈9.9 GB of a 15 GB T4 — the run that a first
   timer is most likely to do (a few hundred pictures) has ~5 GB of slack, which is exactly where
   review-pane + embeddings + a browser tab live.
3. **The alternative is one click away, and the docs say so.** `Library Find 8B` is second for
   `index`/`find` and `--jinja` Task mode; the general Gemma is third and untouched.

Two follow-throughs, because a default is a claim like any other:

- **The branches moved to the front of the `if`-chain**, so the cell reads in the same order as the
  dropdown. Purely cosmetic, but this file is read by humans before it is run by Colab.
- **CI pins the default.** `tools/check_colab_packages.py` now reads `Template`'s *assigned value*
  (not the first list entry — the first version of this check got that wrong and passed a notebook
  whose dropdown had been restored to Gemma; the negative test caught it) and fails if it is not a
  `(Library)` preset. Its output names the default, so the CI log is a one-line answer to "what does
  a fresh session load?".

The general lesson, which is the same one as the preset split: **whatever the first click does is
the product.** The prose-heavy docs were describing a repo whose first click loaded something else.

Suites unchanged (**162 / 63 / 40**, **225** under one discover); `colab.ipynb` valid JSON;
`check_colab_packages` reports "4 download list(s) match the packages, 2 library preset(s) complete
and documented (default: Library Sort 8B (Library))"; pyflakes clean.

## Reachable, measurable, and demonstrable — round 25

Round 24 fixed the first click. Round 25 answers the question the gate was dodging: *can anyone
find and run the gate?* Four tools, one rule — if nh-dw cannot link to it, it does not exist.

### 1. `doctor`, because a Colab session is the expensive part

`tools/phase0_report.py` measures a run that happened. Nothing measured the ten minutes before it:
wrong preset, a text-only load (`vision: false`), a general-chat model that refuses on the first
ecchi cover and breaks the JSON contract, a 2048-token context, an endpoint that is up but on the
*review* port, `--out` inside `--input` (which re-scans the output on the next run), a full disk on a
copy-only sort. Every one of those is a five-second check and a wasted session otherwise.

`sorter.py doctor` is eleven rows, each `ok`/`warn`/`FAIL`/`skip`, and the two design decisions that
mattered:

- **It probes the endpoint itself, never `resolve_endpoint`.** The resolver is allowed to fall back
  to a placeholder; a doctor that reports green because of a fallback is worse than no doctor. A dead
  VM must read red.
- **`skip` is not a pass.** No `--out` means no free-space row, and the row *says* "pass --out PATH",
  because the failure mode of a checklist is a row that nobody can distinguish from success.

Every red row carries the command that fixes it, and `--json` exits 1 on any `FAIL` so a notebook can
gate. The same rows are served at `/api/doctor` (below) — one implementation, two faces.

### 2. The Mihon half was unmeasurable

`WORKLIST.md` has said "≥50 picture items **and** ≥50 Mihon entries" for rounds. Only the picture
half had a worksheet. The Mihon run leaves `<backup>.report.jsonl`; what it does not leave is
`review-answers.jsonl`, because a Mihon review pass journals into `--session-dir` instead.

So `--mihon BACKUP` reads the report and takes truth from the pane's journal, then from a hand audit
written next to the backup — and reuses `build_report`'s arithmetic rather than a copy of it, because
two implementations of one bar is how the two halves of a gate start disagreeing. Two bugs found on
the way, both from assuming the picture half's field names:

- `key_of()` read `source` as an identity. In a *report row* `source` is the **decider**
  (`model`/`rule`/`default`), so every rule-decided entry collapsed onto one key and the reviewed
  counts came out wrong. Identity is now `src`/`path`/`key`/`id`/`title`, never `source`.
- Hand labels use titles, and the first version indexed rows by path only. A label naming the
  bucket an item already landed in also counted as a miss — it does not; naming the same bucket is a
  pass, which is what a human means by it.

### 3. Tags, for the page that has to filter 3,000 files

nh-dw-2.0's `library.html` needs chips, and asking it to parse `rules.json` (with `any`/`all`/`none`
and namespaces) would couple the UI to the rules engine forever. So a bucket now publishes `tags`:
explicit `"tags": [...]` if the rules file has it, else derived from its own match terms. They travel
in `<out>/taxonomy.json` (one file for the whole taxonomy), in each sidecar (`bucket_tags` = the
stable half; `tags` = that plus the model's visual tags for the picture) and in the report rows.

The line I did not blur: **tags are filter chips, not match conditions.** Adding `"tags": ["portrait"]`
does not make the rule fire on portraits. If chips decided matches, renaming a chip for the UI would
move files — the worst possible coupling between a display concern and a filesystem one.

### 4. A demo run, so the tools are tested before the GPU bill

Twelve synthetic PNGs (hand-rolled zlib/struct writer — the sorter reads dimensions from the header,
so Pillow is not needed), sorted into seven buckets, two parked in `_ambiguous/`, answers in the pane's
log, one hand-labelled miss. Every Phase 0 bar passes, so `--strict` exiting 0 is a test of the
*tooling*: if the demo goes red, the worksheet broke, not the model. `--serve` starts the slot on those
artefacts, so `/start` and `/review` are clickable with no endpoint at all.

`DEMO.md` is written with that run's paths, because a demo whose instructions say `demo-run/out` while
you ran `--out /tmp/x` is a demo that teaches you to distrust it.

### 5. Navigation — the part the ask was actually about

"Make sure nh-dw can navigate through all of this." nh-dw links; it does not shell out. So the slot
serves the map:

- `GET /start` — the page: doctor live (fetches `/api/doctor`), the pane, the worksheet commands
  (both halves, plus `--strict`), the demo, and the docs. Persian, RTL, same visual language as the
  review pane, and it carries `?token=` through to the pane link so a token-protected slot is still
  usable.
- `GET /api/doctor` — the CLI's report as JSON, behind the slot token, cached 30 s. A polling tab
  must not turn into a stream of probes against a Colab VM that is already paying for tokens.
- `GET /docs/<name>` — allow-listed markdown as `text/plain`. The allow-list is a list of **names**
  (`DOCS`), never a path: `/docs/../sorter.py` is a 404 and a test pins it. `/start` and `/docs/` sit
  outside `/api/`, so the map loads without a token; the doctor behind it does not.

The page lives in `web/start.html`, next to `web/review.html` — a file, not a Python string, for the
same reason the pane became a file: a 16 KB page inside a module cannot be linted or reviewed. Both
are re-read on change, so editing one never needs a slot restart.

The Colab cell now prints the `/start` link next to the auth reminder, and its fallback download list
carries `web/start.html`, `library_sorter/doctor.py` and `tools/demo_run.py` — a file the notebook
does not fetch is a feature the Colab user does not have.

Suites: **203 / 63 / 40** (sorter +18 doctor, +7 Mihon worksheet, +6 tags/taxonomy, +10 demo/start),
**225** under one discover; pyflakes clean; `colab.ipynb` valid JSON and byte-stable under its own
dumper; `check_colab_packages` unchanged ("4 download list(s) match …, default: Library Sort 8B
(Library)").
