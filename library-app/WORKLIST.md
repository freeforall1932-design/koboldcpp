# WORKLIST — remaining tasks, review checklist, known limitations

> **Where the build stands:** every *code* item the ask needed is in and tested — 203 sorter tests,
> a package instead of a 4.9 k-line script, a tested manifest, and one model-call path that can
> span two endpoints. **The review list is empty (#1–#24).** What is left is the real-device pass:
> the first real Colab run, prompt tuning on the actual model, one real library slice, one phone
> restore. Nobody has run this against a real model or a real photo library yet, which is why
> "The plan now" below is a measurement gate rather than a build order.
>
> Round-by-round history: `CHANGELOG.md` (one line each) and `WORKLOG.md` (the reasoning).
> Findings: `REVIEW.md`. Sections S–U are the round-by-round record and the long-form checklist;
> read this section first.

## The plan now (round 20) — read this before S–U

The ask is delivered and the review list is closed, so the plan stopped being a build order. It is
now **one measurement gate, then a decision tree**. Sections S–U below are the record of how it got
here and stay as written; this is what "next" means.

### Settled — do not re-litigate

| Decision | Why it is settled |
|---|---|
| rules → model → default; ambiguity is never auto-resolved | one unclassifiable item can never stop a run; `<bucket>/_ambiguous/` + one yes/no question is the contract |
| `sorter.py` is a 701-line façade over twelve modules | review #14, both stages; pinned by `TestLayering`, `--help` byte-identical |
| the parser lives in `library_sorter/cli.py`, the entry point stays `sorter.py` | the Colab cell runs `python3 sorter.py serve` |
| packaging is metadata + a test, not a distribution | Colab downloads files; `pyproject.toml` is for a dev machine and CI |
| one call path, two endpoints (`--url` / `--second-url`) | the bulk pass and the escalation have different budgets |
| **two presets, one per job** — `Library Sort 8B` (16k ctx) / `Library Find 8B` (32k ctx), same Q6_K + mmproj | the sorter sends one 1024 px picture and gets ~200 tokens, the librarian sends five ≤448 px ones and writes descriptions: one context size wastes a T4 either way, and the quant stays Q6_K in both — no quality traded |
| **the notebook's default is the sorting preset** | this fork exists for the job, so `Template` opens on `Library Sort 8B (Library)`; `Library Find` is second, the general `Gemma4 E4B` third. Pinned by `tools/check_colab_packages.py` — a general-chat default fails CI |
| **capacity is not the constraint, prefill time is** | `--gpulayers` defaults to autofit, so a model that does not fit VRAM still loads by spilling layers to system RAM (a T4 ≈ 15 GB VRAM + ~12 GB RAM). Sorting is image-prefill-bound, so the spill costs seconds per picture: a bigger model belongs on `--second-url`, never in the bulk pass |
| no llama.cpp patch in this fork | a vision arch is `tools/mtmd/models/<family>.cpp` (76 of them) and upstream owns it |
| images only, no OCR, no extension in this repo | the UI is nh-dw-2.0's `library.html` |
| **navigation lives in the slot** (`/start`, `/docs/<name>`, `/api/doctor`) | nh-dw links, it does not shell out; the docs allow-list is names, never paths, and `/api/doctor` answers the *same* checks as the CLI so the page and the terminal cannot disagree |
| **tags are filter chips, not match conditions** | `any`/`all`/`none` decide where a file goes; `"tags"` only decides what a browser page can filter by, so renaming a chip can never move a file |

### Phase 0 — the gate: one real-device pass (nothing else ships before it)

Run it once, in one Colab session, and write the numbers into `WORKLOG.md`. Everything after this
is chosen from those numbers.

| Measure | Where it comes from | Bar |
|---|---|---|
| ≥100 real pictures, ≥50 real Mihon entries | `--mode auto`, dry run first | the run completes unattended |
| per-bucket miss rate | the worksheet, over hand-labelled items (`--audit 40`) | recorded, not estimated |
| review volume (share of items flagged) | the worksheet (`needs_review` count) | ≤20% of items |
| the flagged items' *default* is right | the worksheet, from the review artefacts | ≥80% of them |
| escalation share | the worksheet (`source` ending in `+2nd`) | ≤20% — above that the first pass is the problem, not the model |
| one restored `.tachibk` | Mihon + a TachiyomiSY fork on a phone | restores, categories intact |
| wall clock + tokens per 100 items, VRAM headroom | the worksheet, the slot's log, `nvidia-smi` | fits a T4 with room to spare |

**The gate is now three commands, and none of them needs a GPU to be useful.** Run `doctor` first,
then the two halves of the worksheet:

```bash
python3 sorter.py doctor --url <colab-url> --input ~/Pictures/unsorted --out ~/Pictures/sorted
# every red row names its fix; doctor --json exits 1 on a FAIL, so a cell can gate on it

python3 tools/phase0_report.py --out ~/Pictures/sorted --audit 40   # worksheet + a sample to label
# fill in phase0-audit.jsonl by hand ("ok", or the bucket it should have been), then:
python3 tools/phase0_report.py --out ~/Pictures/sorted --strict     # exit 1 if a bar fails

python3 tools/phase0_report.py --mihon lib.sorted.tachibk --session-dir ./state --audit 20
python3 tools/phase0_report.py --mihon lib.sorted.tachibk --session-dir ./state --strict
```

It reads `sort-report.jsonl`, `sort-manifest.jsonl` and the review artefacts (no model, no network)
and prints every number in the table above with its bar — except the last three groups it cannot
see: VRAM headroom, the phone restore and tokens/100 come out as blanks to fill in by hand, because
a worksheet that estimates them is how an assumption gets mistaken for a measurement.
`--strict` is what turns "I think it went well" into a pass/fail. The output is markdown, so the
`WORKLOG.md` entry is a paste, not a transcription.

The **Mihon half** is scored by the same tool (`--mihon BACKUP`, truth from the pane's
`--session-dir` journal or a hand audit written next to the backup), so "≥50 picture items **and**
≥50 Mihon entries" is one table shape, not two. And `tools/demo_run.py` builds a complete run with
no model at all: if the demo's `--strict` exits 0 and the real run's does not, the difference is the
model, which is the only thing Phase 0 is supposed to be measuring.

**Reachable, not just written down.** nh-dw-2.0 does not shell out, so every surface above is one
click from the slot: `/start` (doctor live, pane, worksheet commands, demo, docs),
`/api/doctor` (same checks, JSON, token-gated, cached 30 s), `/docs/<name>` (allow-listed markdown).
A Phase 0 tool nobody can find from the UI is a tool that does not get used at 3 a.m.

### Phase 1 — the quality loop, cheapest first (each step chosen by Phase 0)

1. **Prompts** (`media_prompt`, `SECOND_OPINION_PROMPT`, `SORT_PERSONA`): free, and the confusion
   matrix says exactly which pair of labels is being mixed up.
2. **`rules.json`**: free, and the only layer the user owns. A bucket that keeps missing is usually
   two buckets wearing one name.
3. **The escalation model** (`--second-url`): Q4 files, Q6/Q8/30B argues. A config change now, not
   a code change.
4. **A sorting sidecar** (not a "detector" — it is named for the job it does): only if the misses
   are *geometry-shaped* — wrong count, wrong focus, a novel object — and Phase 0 shows a meaningful
   share of escalations failing for that reason. It answers questions about what is *inside* a
   picture (crop box, subject/face/text region, duplicate-or-same-character evidence) to improve a
   bucket and its confidence. It is not a search feature: `librarian find` and the `--second-url`
   shortlist answer "which of my things is this", and neither needs it. Its cost is real but
   optional — **0 GB of the primary endpoint's VRAM** (it is a separate process, CPU-viable), RAM
   equal to whichever model you point it at, and **off by default**: the sorter runs rules + model +
   review with no sidecar, reaches for one only when it is configured, and a missing one degrades to
   "keep the first reading" exactly like a dead `--second-url`. `MODEL.md` has the arithmetic.
   When it lands it gets **its own flag, off by default** (never implied by `--url` or
   `--second-url`), with the rules-file form (`object:`/`count:` terms) as the per-bucket switch —
   so "do I want geometry help on *this* bucket" is a file edit, and running without one stays the
   default path it is today.

### Phase 2 — deferred, each with a trigger instead of a date

| Item | Trigger |
|---|---|
| **Molmo 3** (grounding, masks, occlusion, presence probability) | llama.cpp [ggml-org/llama.cpp#34191](https://github.com/ggml-org/llama.cpp/issues/34191) merges — the port works but needs a rebase onto the restructured `tools/mtmd/`; this fork then rebases and Molmo shows up as a second endpoint |
| **Sorting sidecar** (Grounding DINO / SAM 2 / DINOv3 features) | Phase 1 step 4's condition; CPU-viable for the ambiguous set, no llama.cpp work |
| **30B-A3B / 32B dense abliterated** | two triggers, two shapes. **Full residency:** a **24 GB** GPU exists → `--second-url` points at it, zero code. **Partial residency on a T4:** Phase 0's throughput line says a layer-offloaded 30B (`-ngl` autofit spills to system RAM) fits the time budget on the 5–10% escalation slice *and* fixes the misses the 8B makes — then it is a config change, still zero code. Never in the bulk pass; never at Q2 (the `items[]` arity goes before the accuracy arrives); a pruned/1-bit ("bonsai") 30B would be a different model to re-validate, not this one shrunk — see `MODEL.md` |
| **Multi-view identity** (same object, two angles) | the sorting sidecar exists — it needs instance embeddings |
| **Qwen3-VL-Embedding-2B** for `find --recall` | ~200 labelled pairs exist to validate it (assessment §9) |

### Definition of done for the sorter

- a full library sorts without a single hand-placed file — rules + model + review covers 100%;
- every guessed item is traceable to the evidence that decided it (`sort-report.jsonl`, sidecars);
- a crash at any point resumes without re-asking (journal + manifest + session file);
- the pane never lies about where a "no" lands (one `RuleSet` on both sides);
- Phase 0's numbers are in `WORKLOG.md` (pasted from `tools/phase0_report.py`), `--strict` exits 0
  on them, and Phase 1's first two steps were chosen from them.

### Not in this repo, by design

A patched llama.cpp (upstream owns vision architectures), a Chrome extension (nh-dw-2.0 owns the UI),
OCR, video, and any cloud API. Everything here is stdlib + one optional Pillow.

## S. State after round 19

**Suites:** sorter **153**, librarian **63**, upscaler **40** (2 skipped). CI runs both offline
suites, pyflakes over the façade + `library_sorter/` + the tests, the review-page structure check
(`tools/check_review_page.py`), the Colab download-list check (`tools/check_colab_packages.py`), and
now `pip install -e library-app` + both console scripts, which is the only step that builds the
manifest rather than reading it.

Latest round: `--second-url`/`--second-api-key` split the model calls — the bulk pass stays on
`--url`, the escalation pass (second opinion, re-ask, the slot's `/api/sort/mihon`) can run on a
different server, with origin-bound credentials and a warn-only probe (`check_second`). It is the
seam that makes "Q4 files the library, Q6 argues about the hard 5%" possible without a bigger GPU,
and it is what Molmo-3-on-a-patched-fork or a sorting sidecar would plug into. `MODEL.md` has the
budget arithmetic (context → quant → second endpoint, in that order).
Round 18 (#15) added the manifest; round 17 (#14 stage 2) closed the split.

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
- **Guardrails.** `library_sorter/` package behind a façade (`sorter.py` is 598 lines and
  re-exports all 163 names of eleven modules; four `TestLayering` tests hold the contract, including
  "no module drags the entry point back in"), plus the doc set (`README` layout, `CHANGELOG`,
  `WORKLOG`, `REVIEW`, this file).

## T. Remaining — what is actually left

**One item: the real-device pass.** All of #1–#24 are closed (with #16 guarded rather than removed:
the Colab cell still lists files, but a CI check keeps the list equal to the package), the package
is split, the manifest is tested, and the model calls are splittable across two endpoints.

| Item | Size | Why it is the only thing left |
|---|---|---|
| the real-device pass — see **Phase 0** in "The plan now" above | L | it is the only step that can falsify the prompts, the taxonomy and the model choice; every offline suite we own is green, so more code cannot reduce the uncertainty |

## U. Round 20 — the plan

Superseded by **"The plan now"** at the top of this file: the five steps that used to live here are
Phase 0's checklist, and everything after Phase 0 is chosen from the numbers that pass produces.
Kept as a stub so the section letters other docs link to still resolve.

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
- [x] **A package behind the façade (review #14, stages 1–2, done)**: `sorter.py` went 4,908 →
  **701 lines**; everything it held is now twelve modules in `library_sorter/` (6,029 lines) —
  `common`, `protobuf`, `rules`, `journal`, `model`, `suggest`, `review`, `media`, `mihon`,
  `doctor`, `slot`, `cli`. The façade keeps the `sys.path` bootstrap, 194 re-exports and
  `python3 sorter.py serve`; `TestLayering` (5 tests) pins that no module imports it back,
  `--help` is byte-identical, and the Colab cell downloads the package.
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
- [x] **Model upgrade path, as far as code goes**: `--second-url` splits the escalation pass onto a
  different server, so 30B-A3B / 32B abliterated (`qwen3vlmoe`, `qwen3vl`, both loadable in this
  tree, both needing ~24 GB) no longer need to fit the *bulk* run — they need a GPU that can host
  them for 5–10% of items. Still open, and not a code task: a paid-GPU Colab preset for that server.
  **Molmo 3** stays gated on upstream (llama.cpp #34191), see the new "plan now" section.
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
