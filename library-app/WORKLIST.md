# WORKLIST — remaining tasks, review checklist, known limitations

> **Where the build stands:** every *code* item the ask needed is in and tested. What is left is
> (a) the real-device pass — first real Colab run, prompt tuning on the actual model, one real
> library slice (section A, P0: nobody has run this against a real model or a real photo library
> yet), and (b) the follow-ups in section T. This part is the short version; the rest of the file is
> the long-form checklist from the first review pass. Round-by-round history: `CHANGELOG.md` (one
> line each) and `WORKLOG.md` (the reasoning). Findings: `REVIEW.md`.

## S. State after round 14 (`e6b79c5`)

**Suites:** sorter **122**, librarian **63**, upscaler **40** (2 skipped). CI runs both offline
suites, pyflakes over the façade + `library_sorter/` + the tests, the review-page structure check
(`tools/check_review_page.py`) and the Colab download-list check (`tools/check_colab_packages.py`).
Live-verified this round: page served byte-identically from disk, queue → stage → unstage → Finish
journaled as it happens, session records real destinations, keyless Finish rows are a 400.

### Done — the ask, delivered

- **Two sorters, one engine.** Mihon backups (categories **and** ComicInfo.xml, a protobuf codec
  that keeps field order and unknown fields byte-for-byte, packed field 17 decoded) and standalone
  pictures (copy-only into `out/<bucket>/`, 2D/3D/real-life + main focus, thumbnail fallback,
  abliterated-model guard).
- **Rules first, model second.** Offline rule match → metadata pass → vision pass; ambiguous items
  are detected (confidence + runner-up) and kept *inside their bucket* in `_ambiguous/`, never filed
  as decided; a second opinion pass exists for the hard ones; labels are canonicalised and cached.
- **The human pass.** Two-pane trade window in both modes (click to stage, click to take back, one
  destination per batch, destination changeable), `Finish`/`Done` is the only irreversible step, a
  "no" escalates to the runner-up bucket or `_rejected/`, and every stage/unstage/commit is on disk
  before it applies, so a crash resumes instead of restarting.
- **The slot nh-dw talks to** (port 5013, sibling of the upscaler on 5012): `/api/health`, Mihon
  sort/classify/review, media queue/stage/review/recheck, token on every route, `--media-root`
  containment, atomic moves, `slot-errors.log`; `web/review.html` served from disk with an mtime
  cache. A Colab cell starts it, tunnels only with a token, and a CI check keeps its download list
  equal to the package on disk.
- **Guardrails.** `library_sorter/` package behind a façade (`sorter.py` keeps the CLI and
  re-exports all 88 moved names; four `TestLayering` tests hold the contract), plus the doc set
  (`README` layout, `CHANGELOG`, `WORKLOG`, `REVIEW`, this file).

## T. Remaining — what is actually left

Code items first (the real-device pass is section A, P0 — it needs a Colab session and a photo
library, not a patch; it is the highest-value thing on the whole list and the only one that can
falsify the prompts and the model choice).

| # | Item | Size | Why it matters |
|---|---|---|---|
| **12** | `rglob` on every Load, Finish and Re-check (3 sites: `review_media`, `media_review_queue`, `media_recheck`) | S–M | a 50k-photo library pays a full tree walk on every page load and every commit, while only `<bucket>/_ambiguous/` (or `<bucket>/<dim>/_ambiguous/` under `--layout tree`) matters. Top remaining **P1**. |
| **21** | four tests that are genuinely still missing: concurrent staging (#7), `--max-upload-mb` + a JSON body at the 4 MiB boundary, journal rotation at `JOURNAL_MAX_BYTES` with a torn last line, unwritable `--session-dir` | S each | each guards a bug that was fixed without a test, or a failure mode only the live smoke exercises today. (The other four on the old list are covered now: basename collision, exposure refusal, `_rejected` over HTTP.) |
| **20** | `SlotHTTPMixin` instead of `TestMediaSlot` hand-delegating `call`/`call_json`/`start_slot`/`multipart` | S | makes #21's four tests cheap, and removes the "never subclass `TestSlot`" trap from the next person's path. |
| **14b** | stage 2 of the split: `media.py`, `mihon.py`, `slot.py` | L | the flows are the last of the once-4.9k-line module. Do it *after* #12/#21 so those patches land where they will live. |
| **15** | `library-app/pyproject.toml` (Pillow as an optional extra, console scripts) | S | declares the only optional dependency. Caveat: the Colab cell downloads files instead of installing, so it cannot replace the `sys.path` bootstrap — packaging metadata, not a fix. |

Closed since the review was written: #1–#11, #13, #16 (guarded), #17, #18 (ignore rules applied),
#19, #22, #23, #24. Open: #12, #15, #20, #21, #14 stage 2.

## U. Round 15 — the plan

**Recommended: #12, the tree walk.** Highest value per line left on the list, and the only remaining
item a user feels (Load and Finish on a real library).

1. **One helper, three call sites.** `_ambiguous_groups(root)` in the media flow: `root.iterdir()` →
   `<child>/_ambiguous/*`, one level deeper for `<child>/<dim>/_ambiguous/*` (the only two shapes the
   writers produce — `_media_destination` and `_review_destination`). `review_media`,
   `media_review_queue` and `media_recheck` all call it, so the pane, the commit and a re-ask can no
   longer disagree about what is pending (that is #5's rule applied to the file list).
2. **Never lose an item to a fast path.** If the shallow walk finds nothing but an `_ambiguous`
   directory exists deeper, fall back to the old `rglob` **once** and `warn` with the path, so a
   hand-nested folder still gets reviewed — slowly, and loudly.
3. **No index yet.** Measure first; the fallback makes skipping the session index safe. If a real
   50k library is still slow, the index (paths + mtime in `review-session.json`) goes into the one
   helper, not into three loops.
4. **Tests.** (a) a deep sentinel tree is not visited when a shallow group exists (patch
   `Path.rglob` to raise and assert the queue still answers); (b) a deep-only layout is found *and*
   warns; (c) all three call sites return the same list. Then the live smoke on the demo tree plus a
   3-level fixture.
5. **Finish line.** sorter suite 122 → ~125, librarian 63, pyflakes clean, both repo checks green,
   `REVIEW.md` #12 marked fixed, `CHANGELOG`/`WORKLOG`/here updated, live slot re-verified.

**Why not the others first.**
- *#20 + #21 (tests)* — best value per line, but no user-visible change, and nothing is currently
  broken; they read better as the round *after* #12.
- *#14 stage 2* — the biggest diff on the list and zero behaviour change. It also moves the three
  `rglob` sites, so doing #12 first means the fix travels with the code instead of being rewritten.
- *#15 (`pyproject.toml`)* — 30 minutes, but the Colab path cannot use it, so it is metadata only.

## A. Remaining tasks (priority order)

### P0 — make it real
- [ ] **First real Colab run** of the hardened launch cell (Task 1). Confirm:
  - mmproj + GGUF load without errors in KoboldCpp (arch `qwen3vl` support in the release build)
  - fits a free T4 (Q6_K 6.7 GB + mmproj 0.75 GB + 32k ctx KV ≈ 4.8 GB ≈ ~12.5/15 GB)
  - `🔗 PUBLIC ENDPOINT URL` banner appears **and** the readiness poller flips
    `endpoint_status` → `ready` (local `/api/extra/version` reports `llm`), the
    `KCPP_ENDPOINT_JSON:` reprint shows capability pills, `api_key` masked as `***`
  - `CoLoadEmbeddings=True` actually co-loads `snowflake-arctic-embed-s-Q4_0.gguf` (~33 MB)
    with the chosen Template **without** triggering the manual-override path that skips
    LLM+mmproj; `--jinja` appears on preset launches; `ApiPassword` reaches the server as
    `--password` while stdout stays masked
- [ ] **Prompt tuning against the real model**: send one ecchi + one safe thumbnail through
  `librarian.py describe`; check JSON strictness, `nsfw_level` realism, refusal behavior. If the
  model wraps JSON in chatter, tighten `extract_json` input or lower temperature in config.
- [ ] **Index a real slice**: point `config.json` at the actual nh-dw-2.0 data root, run
  `index --limit 20` first; verify attributes/tags/`color_layout` quality (with the RGB
  pre-check hint) before a full run (thousands of vision calls are slow on T4).

### P1 — cross-repo integration with nh-dw-2.0 (replaces the old "build a Chrome extension" item)
**Contract decision: do NOT build a duplicate extension in this repo.** The production MV3
extension lives in `freeforall1932-design/nh-dw-2.0` (`NHDW_Extension_v3.0.0/library.html`);
it connects to the Colab `*.trycloudflare.com` URL via standard browser CORS — no manifest
`host_permissions` wildcards wanted. This repo's shape is strictly: (a) hardened Colab
VLM+Embeddings backend (`colab.ipynb`) + (b) zero-dependency headless Python batch sidecar
(`librarian.py`) reading/writing nh-dw-2.0's exact `.jsonl` schemas. See README
"Cross-repo data contract".

- [ ] **First interop run against a real nh-dw-2.0 data root**: catalog (`INDEX_SCHEMA=1`)
  + `thumbs/` present, `index` fills `library/visual-tags/<site>.jsonl`, then confirm
  `library.html` accepts the sidecar (key `<site>:<id>`, contract fields first).
- [ ] **`.pack` reader validation** once nh-dw-2.0 Phase 8 lands its writer (sample packs are
  plan-only today; `pack_slice` accepts `pages[]` and parallel-array 128-byte headers —
  reconcile against the real layout, including shard directories).
- [ ] **Bearer auth interop**: Colab `ApiPassword` → endpoint JSON `api_key` → librarian
  `--api-key` / `$KCPP_URL` file pickup; verify `library.html` paste-accepts the bare URL or
  the full `KCPP_ENDPOINT_JSON:` line with the masked/unmasked variants straight.
- [ ] **Batch parity check**: librarian `--batch 4` ≤448 px JPEG SSE calls vs the extension's
  OffscreenCanvas batches — same scoring prompt semantics (`FIND_BATCH_PROMPT` array reply).
- [x] **Deliver `NHDW_HANDOFF.md` to nh-dw-2.0** (model menu + context/VRAM budget contract,
  drafted in this repo) — delivered as
  [nh-dw-2.0 issue #61](https://github.com/freeforall1932-design/nh-dw-2.0/issues/61)
  (full file + delivery notes: `.full.jsonl` consumed per PR #60, new `*.vecs.jsonl` skip
  request for `loadAllIndexes()`, Q5_K_M headroom option).
- [x] **`/v1/embeddings`**: `CoLoadEmbeddings` now loads the embed model by default — wire
  index-once / search-by-meaning in librarian (was P2, unblocked by Task 1b).
  Shipped as `embed` + `find --recall` (see Feasibility MVP below); real-Colab validation
  still rides on P0.

### Feasibility MVP (assessment §8) — DONE, pushed with this PR
- [x] **`.full.jsonl` rich catalog adapter**: `detect_nhdw` prefers `<site>.full.jsonl`
  (nh-dw-2.0 PR #60 / `fullCatalogExport.ts` contract), parses authors/genres/status/
  thumb_path, falls back to `artist:`/`group:` namespaced tags when `authors[]` is empty;
  positional rows stay authoritative for `index` (row-catalog re-glob).
- [x] **Offline rich filters on `find`**: `--author` / `--genre` / `--status` (zero tokens;
  author/genre fall back to plain tags on older catalogs; `--status` warns and is ignored
  when the catalog carries no status data).
- [x] **`embed` subcommand** → `<root>/library/<site>.vecs.jsonl`: L2-normalized
  `entry_blob()` vectors (title+authors+genres+tags+description+visual profile), batched
  `/v1/embeddings`, stage-then-promote, resume skips cached keys, `--force` refresh.
- [x] **Stage 1.2 vector recall**: `find --recall N` = query embed → cosine top-K over the
  filtered catalog → existing rerank/vision funnel (recall order never re-sorted; recall may
  be approximate — later stages and the human clean up the order). `--image` = VLM describe
  → embed caption → same funnel (implies `--recall 60`).
- [x] **Guards**: `--recall`/`--image` die cleanly with `--text-only`; missing vector cache
  dies with "run embed first"; dim mismatch dies advising `embed --force`.
- [ ] **Phase 2 (explicitly NOT in the MVP)**: Qwen3-VL-Embedding-2B int8 as a separate
  process — validate recall on ~200 labelled pairs before swapping the snowflake text
  tower (assessment §9; koboldcpp's `/v1/embeddings` is text-only, so a multimodal embedder
  needs its own runtime).

### P1.5 — sorter (`sorter.py`) — DONE, needs one real-device pass

- [x] **Mini protobuf codec + Mihon backup model**: fields parsed into
  `(number, wire_type, value)` triples so unknown/fork fields survive byte-for-byte; gzip,
  raw `.proto` and zip containers all accepted; output re-parsed and validated (manga count +
  every referenced category order defined) before promotion.
- [x] **Category semantics verified against Mihon source** (`BackupManga.categories` = category
  *order* values, resolved through `BackupCategory.order` → name → DB id; `favorite` absent
  means true): existing categories keep orders/flags, memberships are merged not replaced,
  non-library entries skipped unless `--all-entries`.
- [x] **Four-stage decision funnel**: rules (offline) → metadata-only model pass →
  cover vision pass (downloaded, cached) → default bucket + `needs_review`. Every stage is
  optional (`--mode offline|metadata|auto|thumbnail`) and no single failure aborts a run.
- [x] **New-bucket suggestions**: the model may propose a bucket; accepted via `--confirm`
  (interactive, `all`/`none`/indices), or unattended with `--auto --accept-suggestions
  --accept-min N`. Suggestions repeating an existing bucket are dropped.
- [x] **`media` mode**: 2D/3D/real-life + subject (character/object/scenery/text/chart) +
  content (manga page vs stock chart vs UI screenshot) + nsfw + tags, mapped through the same
  rules; copy-by-default into `out/<bucket>/`, `--layout tree` for `bucket/dimension`,
  sha256 dedupe, JSON sidecars, resumable manifest, per-file error containment and
  offline degradation after `--max-errors`.
- [x] **ComicInfo.xml** (Local Source) merge: additive/idempotent `Genre`/`Tags`/`Summary`,
  broken file preserved as `.broken`.
- [x] **`suggest` + `init-rules`**: offline taxonomy from backup genres or a media report, and
  starter rule files for both kinds.
- [x] **Abliterated guard**: `/v1/models` check with `--require-abliterated` hard stop.
- [x] **44 offline tests** (`tests/test_sorter.py`).
- [x] **Review pass (gap/flaw audit)** — 18 defects found and fixed, each with a regression test:
  positional batch mapping (model reorders `items[]`), metadata-unsure ending the funnel instead
  of escalating to the cover, resume re-billing every picture to the model while ignoring the
  cache, cached Mihon verdicts surviving a rules rename, decision keys colliding for url-less
  entries, text-only endpoints discovered item-by-item instead of up front, unbounded upload
  size, unsupported extensions collected by default, label drift (`human`, `trading screen`)
  missing rules, fuzzy bucket names treated as new buckets, near-duplicate suggestions forking
  two buckets, ambiguity/evidence/presence invisible in the output, escalation warning spam on a
  dead endpoint, escalated decisions losing their audit trail, slug-colliding bucket folders
  merging, 64 KiB JPEG header window, unbounded cache growth, and accepted buckets evaporating
  after a run (now `learned-rules.json`).
- [x] **Hard-object handling**: `evidence` + `alternatives[]` + `most_likely_present` on every
  answer, `looks_ambiguous` review flagging, and a `--escalate` second-opinion pass that re-asks
  only the unresolved items as a ranked shortlist. See MODEL.md for why a bigger VLM alone does
  not fix this.
- [ ] **Real phone restore**: build a `.tachibk` from a real Mihon install, sort it, restore on
  the device (Mihon **and** a fork — TachiyomiSY/Komikku declare extra root fields), confirm
  categories land and memberships of pre-existing categories are intact.
- [ ] **Real folder run**: 200–500 mixed pictures through `media --mode auto` on a Colab T4;
  check label accuracy (manga page vs chart vs UI), tune `MEDIA_PROMPT` if `chart_ui`/
  `text_document` bleed into each other.
- [ ] **Mihon dedupe of suggestions** across runs: today accepted suggestions become rules only
  if the user edits `rules.json`; consider writing accepted names back into the rules file.
- [x] **Yes/no review loop** (`sorter.py review`, `_ambiguous/` group, `Needs review` category,
  `review-answers.jsonl`): guess -> one question -> promote, fall through to the runner-up bucket,
  or name the right bucket; `--on-reject next|ask|reject`, `--yes`/`--no`/`--answers`/`--dry-run`/
  `--limit`. Shortlist computed at sort time (`candidates` in the report and the slot), so "no"
  costs zero model calls.
- [x] **The review page is a file**: `web/review.html` served with an mtime cache, checked in CI
  (`tools/check_review_page.py`: ids, script syntax, no baked token), shipped by the Colab cell.
  Packed Mihon category fields are decoded instead of dropped.
- [x] **Page truth + a Colab cell for the sorter**: the server's staged list wins even when empty,
  `on_reject` (runner-up vs `_rejected`) is a real choice, `colab.ipynb` starts the sorter on 5013
  with `--media-root`/`--session-dir` and only tunnels with a token, and
  `tools/check_colab_packages.py` keeps every cell's download list honest in CI.
- [x] **Exposure guard + atomic review move**: a non-loopback `--host` without `--token` is
  refused, and a reviewed picture+sidecar move can no longer leave a truncated file or orphan
  metadata.
- [x] **Pending items keep a default + the model can be asked again**: each row carries the
  likeliest bucket (`default`), the model that answered, and a re-ask route that refreshes the
  reading without moving anything; `Use defaults` stages a whole folder under those buckets.
- [x] **Journal the whole manual pass**: `review-journal.jsonl` records every stage / take-back /
  commit before it applies (folder, or `--session-dir` for Mihon), the staged list is rebuilt from
  it when the snapshot is lost, and `Finish` commits only the answers it was given — the rest stay
  open questions instead of being silently kept.
- [x] **Two-pane review for the standalone sorter**: `GET /` page + `/api/media/{queue,stage,review}`
  (gated by `--media-root`), bucket-to-bucket staging with click-to-return and one `Finish`
  commit; staged selections resume from `review-session.json` / the job cache / `localStorage`, so
  an interrupted session never restarts the whole folder.
- [x] **Batch/trade-window review for nh-dw**: `POST /api/review/queue` (pending + candidates,
  job cache keyed by the returned backup, graceful fallback) and batched answer rows
  (`{"keys": [...], "bucket": "X"}`), documented as a two-pane stage/commit flow in
  `NHDW_WIRING.md` §4b.
- [x] **nh-dw HTTP slot** (`sorter.py serve`, port 5013, `LibrarySorter` identity): health,
  `/api/rules`, `/api/sort/mihon` (bytes or dry-run JSON), `/api/classify`, `/api/sort/review`
  (idempotent when nothing is parked). Same token/CORS/error shape as `manga-picture-upscale-slot`.
- [x] **Resume record + a Finish that cannot silently answer nothing** (review #23/#24, found by the
  round-14 smoke test): the session's `committed` list stores the destination a "no" landed in, and
  answer rows that name no key are a 400 instead of a no-op Finish.
- [x] **A package behind the façade (review #14, stage 1)**: `library_sorter/{common,protobuf,rules,
  journal}.py` own 1,502 lines of leaf code, `sorter.py` (4,908 → 3,479) keeps the CLI, the model
  calls, the flows and the slot and re-exports every moved name; `TestLayering` pins the contract and
  the Colab cell downloads the package. Remaining: `media.py`, `mihon.py`, `slot.py`.
- [x] **Combined nh-dw briefing** — `NHDW_WIRING.md` covers the sorter slot **and** the upscaler
  slot in one document (ports 5013/5012, capability gating, one verification checklist) so the
  extension session wires both at once.
- [x] **`manga-picture-upscale` review**: fixed a JSON body on `POST /api/upscale` being answered
  with a silent `executed:false` plan (now 400), a second response being written after headers
  were sent (broken-pipe/500), and batch output names colliding for `page.jpg` + `page.png`.
- [ ] **Multi-view identity**: two photographs of the same object from different angles are
  sorted independently; nothing links them. The real fix is an instance embedding (DINOv3-class
  or Molmo 3 cross-view correspondence) run as a separate process — the same shape as the
  Qwen3-VL-Embedding "Phase 2" item below.
- [ ] **Model upgrade path**: 30B-A3B / 32B abliterated Qwen3-VL are loadable in this tree
  (`qwen3vlmoe`, `qwen3vl`) but need ~24 GB VRAM — add a Colab preset once a paid GPU is the
  target; and revisit **Molmo 3** (native occlusion-aware pointing, presence probability,
  segmentation) when `tools/mtmd/` carries the upstream patch.
- [ ] **Default taxonomy**: no NSFW buckets by default (rules shipped are tame); add an optional
  `--preset nsfw` taxonomy once the user's taste is known.
- [ ] **Video/extras**: out of scope for now (images only).

### P2 — quality & depth
- [x] **Bounded metadata rerank** (`find --rerank N`): model reasons over top-N titles+tags in
  ≤200-item text-only windows before the vision scan — how large libraries scale without ever
  exceeding the context (done, 2 regression tests).
- [ ] **Better matching**: in `find`, consider a second pass with `--think` only on candidates
  scoring ≥ threshold, and image-diff against user-supplied reference thumbnail.
- [ ] **Incremental indexing UX**: `--retry-errors` flag (resume is automatic via sidecar
  keys; `--limit`/`--force`/`--site` already exist).
- [ ] **nsfw_level calibration**: decide what counts as `ecchi` vs `explicit` for the user's
  taste; encode in INDEX_PROMPT.
- [ ] **Delta-file awareness**: nh-dw-2.0 can emit `meta.delta=true` catalogs — the reader
  accepts them today (rows = NEW-or-CHANGED), but a merge/dedupe policy for re-indexed
  galleries may be worth adding.

### P3 — housekeeping
- [ ] Decide whether `library-app/` graduates to its own GitHub repo (keep patch-bundle pattern
  for handoffs when it does).
- [ ] Pin HF model URLs to a commit hash (repos can be deleted/renamed; MODEL.md lists them).

## B. What to review (before trusting the automation)

1. **`colab.ipynb` cell 3 launch block** (the big one): the subprocess streaming loop — confirm on
   real Colab that buffering behaves (lines appear live), and that Ctrl-C / restart is clean.
   The captured-URL regexes: `trycloudflare.com` + `loca.lt`. Then the Task-1 additions:
   readiness poller (`_poll_local_ready` → `_apply_ready` → endpoint-file rewrite + masked
   `KCPP_ENDPOINT_JSON:` reprint), `CoLoadEmbeddings` exclusion from the manual-override tuple,
   `--jinja` on Customized launches, `ApiPassword` → `--password` (stdout masked).
2. **`librarian.py` focus spots**: `resolve_layout`/`detect_nhdw` (data-root derivation when
   `library_dir` points at `<root>/library`), `cmd_index_nhdw` stage-then-promote loop
   (`finally` promote, periodic every 10), `rgb_color_layout` thresholds (0.10 / 0.04) and
   "local measurement wins" override, `chat_call` SSE accumulation + non-stream fallback,
   `find` stage-1 `--exclude-tags` + RGB exclusion pass vs stage-2 `--batch` loop,
   `resolve_endpoint` (suffix stripping `/api`, `/v1`; endpoint-file `api_key` pickup).
3. **`MODEL.md` model choice**: confirm `prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF`
   still exists and files are named as listed; consider alternatives if v2 artifacts look bad.
4. **Security/privacy**: endpoint reachable by anyone holding the URL — `ApiPassword` now
   exists (cell 3 param) and librarian sends Bearer; keep the password out of stdout (masked
   `***` in the reprint, real token only in `/content/koboldcpp_endpoint.json`). NSFW persona
   baked into prompts — fine for private use, do not expose publicly; sidecar/`index.json`
   contain explicit descriptions — they're gitignored, keep them that way.
5. **Costs/limits**: Colab session limits, captcha deaths, tunnel URL rotation — README + HANDOFF
   cover them; SSE defeats the 100 s 524 but a dead tunnel still needs a graceful "endpoint
   died mid-run" story (sidecar promotes partial progress; index resumes by key).

## C. Known limitations (accepted for now)

- `sorter.py` `mihon` never writes into Mihon's database: restore is the only path, so the
  user must copy the file to the device. Categories it creates are not merged into an existing
  `rules.json` automatically (edit the file or re-run `suggest`).
- `sorter.py` `media` classifies one image at a time internally; `--batch` only amortises HTTP
  overhead. A 1000-image folder on a T4 is still roughly 20–40 minutes.
- The media taxonomy is a fixed label set (subject/dimension/content/nsfw) plus free tags — a
  bucket that needs a distinction the model was not asked for only appears via `suggest_bucket`.

- Vision scanning is sequential (1 request per batch; `--batch 4` helps but a 500-title
  tag-filtered scan will take a while on T4). Mitigations exist: `--scan` cap, `--text-only`
  preview, tag prefilter, `--exclude-tags`.
- `find` quality depends on remembered description being *visual* (hair/clothing/setting), not
  plot text — the prompt asks for visual details; help text nudges the user.
- No OCR/text matching: covers with distinctive title text won't be text-searched (by design —
  vision only).
- Sample `.pack` reading is speculative until nh-dw-2.0 Phase 8 lands (tolerant header parser,
  both known shapes; no writer exists yet to test against).
- `chat` REPL sends no index context yet (the extension's chat panel owns that UX today).
- `rgb_color_layout` needs Pillow; without it the model's `color_layout` guess stands alone.
