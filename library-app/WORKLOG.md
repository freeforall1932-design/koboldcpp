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

### Mock-server recipe (recreate for tests)
Stdlib `http.server` on 127.0.0.1:8765 that: GET `/api/extra/version` →
`{"result":"KoboldCpp","version":"…-mock"}`; POST chat/completions → if prompt contains
"Index this library thumbnail" reply `<think>…</think>` + canned JSON (tests think-stripping);
if "ONE specific item" → canned match_score JSON; else "generic reply". Fixtures: 2 flat images
(one with `.json` sidecar, one with `.txt` sidecar) + 1 folder item with `thumb.jpg`, `item.json`
sidecar, and `samples/p01.jpg`. Then run: `index`, `index --samples`, resume, `tags`,
`find --tags wholesome,vanilla --scan …`, `find --text-only`, `describe`, `chat`.
