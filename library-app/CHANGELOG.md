# Changelog — one line per round

Newest first. The reasoning behind each round lives in `WORKLOG.md`; this file is for skimming and
for "when did that change?".

## Round 25 — the gate becomes reachable: doctor, both worksheet halves, filter tags, a no-model demo
- **`sorter.py doctor`** (new module): eleven checks — endpoint (with where the URL came from),
  capabilities (vision true/false/missing), model name (abliterated or not), context length
  (`<2048` fail, `<8192` warn), escalation endpoint, Pillow, rules load, input readable, output
  writable with ≥1 GiB free, `--out` inside `--input`, `--session-dir` writable. Every red row
  carries the command that fixes it; `--json` emits `{ok, kind, failures, warnings, checks[], next}`
  and exits 1 on any `FAIL`, so a notebook cell can gate on it. `skip` is never a pass.
- **The Mihon half of Phase 0** is scored by the same tool: `phase0_report.py --mihon BACKUP
  [--session-dir DIR]` reads `<backup>.report.jsonl` and the pane's journal (or
  `phase0-audit.jsonl` written next to the backup, with titles) and prints the same table — the
  same bars, the same `Where the misses went` line, `Category` instead of `Bucket`.
- **Filter tags**: every bucket publishes `tags` (explicit in the rules file, else derived from its
  own terms). They land in `<out>/taxonomy.json`, in each sidecar (`bucket_tags` = the stable half,
  `tags` = taxonomy + this picture's visual tags) and in the report rows — the chips nh-dw-2.0's
  `library.html` filters on. Tags are chips, not match conditions: `any`/`all`/`none` still decide.
- **`tools/demo_run.py`**: builds a complete 12-picture run with no model and no GPU (sidecars,
  report, manifest, taxonomy, parked items, answers, hand audit), and a `--serve` that puts the pane
  and the start page on screen. Every Phase 0 bar passes on it, so `--strict` exiting 0 is a test of
  the *tooling*; `demo-run/DEMO.md` repeats the commands with that run's paths.
- **Navigation, not just existence**: the slot now serves `GET /start` (doctor live, pane, worksheet
  commands, demo, docs), `GET /docs/<name>` (allow-listed markdown as `text/plain`, names only —
  `/docs/../sorter.py` is a 404) and `GET /api/doctor` (the same checks as the CLI, cached 30 s,
  behind the slot token). The Colab cell prints `/start` and `/review` links and downloads
  `web/start.html` + `tools/demo_run.py` + `library_sorter/doctor.py`.
- 203 sorter tests (was 180): doctor, the Mihon worksheet, tags/taxonomy, the demo, and the new
  routes — including that a polling tab sees the cached doctor answer and that `/api/doctor` is 401
  without the token.

## Round 24 — the notebook opens on the job, not on a chat model
- The launch cell's `Template` dropdown now **defaults to `Library Sort 8B (Library)`**, which is what
  a fresh Colab session press-plays. It used to open on `Gemma4 E4B Uncensored (General)`: this fork
  exists to sort a library, so the default was a guaranteed-wrong first run — right model for nothing
  this repo does. `Library Find 8B (Library)` is second (switch for `index`/`find` and `--jinja` Task
  mode), the general Gemma is third and unchanged for anyone who wants a chat model.
- The two library branches moved to the **front** of the preset `if`-chain so the cell reads in the
  same order as the dropdown, and the notebook's markdown says which one to pick for which command.
- `tools/check_colab_packages.py` now pins the default: `Template`'s assigned value must be a
  `(Library)` preset, or CI fails — a default is exactly the kind of thing a well-meaning edit flips
  back while the docs keep claiming otherwise. Its output names it too ("…, 2 library preset(s)
  complete and documented (default: Library Sort 8B (Library))"), and the check was verified by
  flipping the default to Gemma locally and watching it exit 1.
- Docs follow: README's quickstart opens with "the dropdown already points at the job", `MODEL.md`
  says why the sorting preset is the default, `librarian.py`'s docstring stopped calling Gemma the
  default, and `WORKLIST.md` records the default as a settled decision with the CI pin.

## Round 23 — a too-strong claim corrected: offload, not "it doesn't fit"
- Round 22 said a 30B on a T4 "does not fit". That was a statement about **full GPU residency**, and
  as written it was wrong: `--gpulayers` (`-ngl`) defaults to **-1 = autofit**, so KoboldCpp fills
  VRAM, keeps the KV cache there, and runs the remaining layers **on the CPU out of system RAM**.
  Free Colab's combined budget (≈15 GB VRAM + ~12 GB RAM ≈ 27 GB) therefore holds a 30B-A3B at Q3 or
  Q4 — it loads, partially. `--overridetensors NAME=CPU` (llama.cpp's `-ot`) is the efficient split
  for a MoE: experts in RAM, attention on the GPU.
- What actually rules it out of the **bulk pass** is prefill time, which is the wrong currency for a
  job where one 1024 px picture is ≈1.3k tokens of prefill: 15–35 % of layers on the CPU lands
  several times slower per picture, and the CPU-resident layers are slowest at exactly that step.
- So the plan now separates the two shapes instead of banning the model: **full residency** = a
  24 GB GPU; **partial residency** = a legitimate `--second-url` escalation server, where it only
  sees the flagged 5–10 %. Phase 0's throughput line decides, and either outcome is a config change.
- Still true and unchanged: Q2 weights are not a plan (the `items[]` arity fails before the accuracy
  arrives), and a pruned/1-bit 30B is a different model to re-validate, not this one shrunk.
- Docs: `MODEL.md` gains the offload table and the verdict table (bulk / escalation / full),
  `README.md`'s VRAM-budget section states that a non-resident model still loads, `WORKLIST.md`
  records "capacity is not the constraint, prefill time is" as settled plus a two-trigger row for the
  30B, and the notebook's preset note says the same thing where the choice is actually made.

## Round 22 — the sidecar is named for the job, and the presets split per job
- The Phase 1 item is a **sorting sidecar** now, everywhere (WORKLIST, MODEL, CHANGELOG, WORKLOG,
  REVIEW): it is named for the job it serves — sorting pictures into buckets by tag — not for the
  technique it uses. "Detection" survives only where it means literal boxes and masks (a Grounding
  DINO checkpoint really is an object detector).
- One preset becomes **two, one per job**: `Library Sort 8B (Library)` (16384 ctx) and
  `Library Find 8B (Library)` (32768 ctx) — the *same* Qwen3-VL-8B-Instruct-abliterated-v2 Q6_K +
  mmproj-Q8_0 in both, so nothing is traded on quant quality, only the window is: sorting sends one
  1024 px picture and gets ~200 tokens back, index/find sends up to five ≤448 px pictures and writes
  descriptions. On a T4 that is ≈9.9 GB versus ≈12.3 GB, and neither leaves the model short.
- `tools/check_colab_packages.py` grew a preset check, because a renamed preset drifts in four
  places at once: every `(Library)` preset must be offered by the dropdown, must set `Model`,
  `CustomMmproj` *and* `CustomCtxSize`, and must be mentioned in `library-app/MODEL.md`; a branch
  the dropdown never offers is flagged as dead. Output is now "…, 2 library preset(s) complete and
  documented".
- `MODEL.md` gains the arithmetic that settles the 30B question: at Q3_K_M the 30B-A3B is ≈16.3 GB
  with its mmproj and a 4k window, the 32B dense ≈17.7 GB — neither fits a 15 GB T4, and a ~2-bit
  30B loses the `items[]` schema before it gains accuracy. Pruning / 1-bit re-parameterisation is a
  *different* model to re-validate, not this one shrunk, so 30B stays a 24 GB-GPU item.
- `MODEL.md` also answers the cost/switch question: a sorting sidecar costs **0 GB of the primary
  endpoint's VRAM** (separate process, CPU-viable), RAM equal to whichever model it points at, is
  **off by default**, and a missing one degrades to "keep the first reading" — like a dead
  `--second-url`.
- Every doc that named the old preset was updated (README quickstart + roadmap, `NHDW_HANDOFF.md`
  table, `manga-translator` README/MODEL, `librarian.py`'s docstring, `model.py`'s vision=false
  hint); `HANDOFF.md` is historical and got a one-line "this datum expired" note instead of a
  rewrite.

## Round 21 — the Phase 0 gate gets a worksheet (and the sidecar question gets an answer)
- `tools/phase0_report.py`: one command over the folder `media` already wrote
  (`--out ~/Pictures/sorted`) that prints the seven Phase 0 numbers with their bars — items and
  per-bucket shares, **who decided** (rule / model / default), review volume (≤20%), **default-hit
  rate** (≥80%), escalation share (≤20%) on its own line, **miss rate per bucket**, and throughput
  from the manifest's `ts`. Markdown by default so the `WORKLOG` entry is a paste, `--json` for a
  notebook, `--strict` to exit 1 when a bar fails. No model, no network: it reads `sort-report.jsonl`,
  `sort-manifest.jsonl` and the review artefacts (answers log → journal → session).
- Four of the plan's seven measures come out of the folder; the three it **cannot** read — VRAM
  headroom, the one restored `.tachibk`, tokens per 100 items — are printed as blanks instead of
  being guessed. A worksheet that awards itself those would be the exact failure the plan revision
  was written to prevent.
- The sorter's Colab cell now downloads `library-app/tools/` too (`_py_files("tools")`, plus an
  entry in the fallback list that `check_colab_packages.py` verifies), so the worksheet can be run
  in the session that produced the folder — it was already stdlib-only and model-free.
- `--audit N [--seed S]` writes `phase0-audit.jsonl` — seeded-random **unreviewed** items with empty
  `verdict` fields. Fill them with `ok` or the bucket it should have been and the next run folds them
  in with no flags, so a 100-item run reviewed four times stops reporting four items of truth.
- Escalations are not a fourth decider: `+2nd` was landing in the `model` bucket *and* being counted
  in the escalation share. The report now prints deciders (summing to 100%) and
  `Re-read by the escalation pass` separately.
- Three defects the new tests caught: `read_jsonl` crashed on a folder that had no answers log, the
  "what is still unreviewed" filter matched every report row against itself (it now keys off the
  answered set), and a hand label of `ok` was being stored as a *bucket* named ok.
- 9 new tests (`TestPhase0Report`) → **162** in `test_sorter.py`; `library-app/tools/*.py` joined the
  CI pyflakes step, so a tool outside the package cannot rot silently.
- Docs: README gets the command, the table of what each number means and where it comes from, and the
  blanks caveat; its test counts (216 / 153) were stale and are now 225 / 162. `WORKLIST.md` Phase 0
  points every row at the command and a passing `--strict` is now part of "definition of done".
- Scope clarified in `WORKLIST.md` Phase 1: the sidecar belongs to the **sorting** job (what
  is *in* a picture → better bucket + confidence), not to `librarian find` / Mihon search — that path
  is the escalation shortlist and needs none of it.

## Round 20 — the plan becomes a gate, and the docs stop lying
- `WORKLIST.md` opens with **"The plan now"**: the settled decisions (rules-first, the 598-line
  façade, the CLI in `cli.py`, packaging-as-metadata, two endpoints, no llama.cpp patch), then
  **Phase 0** (one real-device pass, with the seven numbers it has to produce and a bar for each),
  **Phase 1** (the quality loop in cost order: prompts → rules → escalation model → a sidecar,
  the last only if the misses are geometry-shaped) and **Phase 2** (deferred items mapped to
  *triggers*, not dates: Molmo 3 ↔ llama.cpp #34191 merging, a sorting sidecar ↔ Phase 1's
  condition, 30B/32B ↔ a 24 GB GPU, multi-view identity ↔ that sidecar existing).
- §T and §U collapse into a pointer at it: there is exactly one plan in the file now, and the
  round-by-round record stays untouched below.
- `HANDOFF.md` gets a **historical** banner. It still claimed PR #4, `arena/a9d15bb6-koboldcpp`,
  `a94c793` and "46/46 tests" as the current state, i.e. it would have misled the next session
  more than it helped; what it uniquely records (PRs #1–#4, the upstream-sync runbook) is still
  there.
- Stale facts fixed: the stage-1 checkbox said "Remaining: `media.py`, `mihon.py`, `slot.py`"
  (round 17 finished them), the "model upgrade path" item is now `--second-url` rather than a
  Colab preset, and the README roadmap claimed "105 offline tests".
- `NHDW_WIRING.md` gains the `second_opinion` capability row and `health.second_endpoint`, so the
  extension team's capability table stays complete (both are informational — nothing to gate on).

## Round 19 — a second endpoint for the hard 5% (`--second-url`)
- `--second-url` / `--second-api-key` (on `media`, `mihon` and `serve`): the bulk pass always uses
  `--url`, and only the escalation pass — second opinion, and the slot's re-ask / `/api/sort/mihon`
  — goes to the second one. 5-10% of items, so it can be a model that would never fit a full run:
  a bigger quant, a 30B, a local CPU build, or a patched sidecar.
- Credentials stay origin-bound: `--api-key` is never sent to another origin (that rule predates
  this round), so `chat()` grew an explicit `api_key=` for the escalation request and
  `--second-api-key` is what feeds it. A missing key warns at startup instead of failing per item.
- A broken escalation endpoint costs review items, not the run: `check_second()` probes it once at
  startup and only warns (unreachable, `vision=false`, or literally the same URL as `--url`), and
  per-item failures still degrade to "keep the first reading".
- The slot advertises the split: `/api/health` gains `second_endpoint` and
  `capabilities.second_opinion`, `_slot_sort_mihon` forwards the flags as argv, and the re-ask route
  prefers the second endpoint.
- `MODEL.md` gained the budget section people actually need before reaching for Q5/Q4: context
  first (~2.2-2.4 GB), then Q6 -> Q4 (~1.7 GB), then a second endpoint (0 GB on the primary);
  quantising the mmproj is the one thing not to do, because vision degrades first.
- Tests 141 -> 153 (routing, default, per-endpoint bearer, dead endpoint, Mihon escalation, slot
  health / re-ask / argv forwarding, flag presence, and a slot with *no* primary model re-asking
  through the second one). Mutation-checked: routing the escalation back to the primary fails three
  of them; making the re-ask ignore the second fails another.

## Round 18 — a manifest, and a test that will not let it rot (review #15)
- `library-app/pyproject.toml`: stdlib-only `dependencies`, the one extra `images = ["Pillow>=10"]`,
  console scripts `library-sorter` / `library-librarian`, and the installable surface
  (`sorter.py`, `librarian.py`, `library_sorter/`). `pip install -e 'library-app[images]'` works,
  both entry points run, and `import sorter` no longer needs the directory to be the cwd.
- `TestPackaging` (5 tests) executes the file instead of trusting it: the extra names Pillow, every
  `module:attr` script target imports and is callable, the declared modules equal what is on disk,
  the README documents the install, and the review page stays where the slot reads it. Breaking a
  script target or dropping `librarian` from the manifest fails the suite locally.
- CI installs the package and runs both console scripts after pyflakes — the only step that proves
  the build backend works, since the offline tests read the file rather than build it.
- `tests/__init__.py` so `python -m unittest discover -s tests -t .` runs both suites (204 tests);
  the per-file `sys.path` bootstrap stays, because Colab never installs anything.
- Tests 136 -> 141.

## Round 17 — the sorter is a package (review #14, stage 2: the flows and the CLI)- `sorter.py` 3,571 -> **598 lines**: the media flow, the Mihon flow, the HTTP slot and the CLI moved
  to `library_sorter/{media,mihon,slot,cli}.py`, with `model.py`, `suggest.py` and `review.py` for
  the pieces they share. The package is 12 files / **5,242 lines**; the facade is now the `sys.path`
  bootstrap, the re-export block and `python3 sorter.py serve`.
- The CLI moved too, which the plan did not call for: `_slot_sort_mihon` builds Mihon argv and needs
  the real parser (not a copy of its defaults), so a parser left in the facade would have been an
  import cycle. `cli.py` owns `build_parser`/`main`, and `slot._parser()` imports it inside the
  function — the one lazy import in the package, documented where it happens.
- Three defects the move exposed, all fixed: `_LABEL_LOOKUP` was filled by a loop left behind in the
  facade, so `import library_sorter.rules` alone got an empty lookup (weaker canonicalisation for
  anything but `sorter.py`); tests that patched `sorter.SOMETHING` could have kept passing while
  patching nothing (`owning_module()` finds the module that reads the name, and `TestLayering` now
  pins `chat`/`cmd_serve`/`build_parser` to their own globals); and `sorter.__all_modules__` publishes
  the eleven-module dependency order so the leaf test can import them all and prove none drags the
  entry point back in. A fifth `TestLayering` test imports `library_sorter.rules` alone and checks
  `canon_label` still canonicalises — it fails if the loop is removed, which is how it was verified.
- `--help` for all seven screens is byte-identical to before the split (checked against the previous
  commit), 136 tests green, pyflakes clean, live slot re-verified (page byte-identical, health, media
  queue, `POST /api/sort/mihon`).

## Round 16 — one test harness, four tests that were never written, and a reset that hid a message
- `SlotHTTPMixin` replaces `TestMediaSlot`'s four hand-written delegations; `TestSlot`,
  `TestMediaSlot` and the two new classes inherit it, and `start_slot` takes `max_upload_mb`/`extra`.
- The four genuinely missing tests now exist: concurrent staging (six clicks logged, 24 merged
  entries kept), `--max-upload-mb` refusal, a JSON body at exactly 4 MiB vs 4 MiB + 1, journal
  rotation + a torn last line, and an unusable `--session-dir` (warns, keeps serving).
- Found while writing them: a refused body was never drained, so the caller saw `Broken pipe`
  instead of the 400 — a browser would call it a network error. Both refusal paths now drain up to a
  bounded `DRAIN_CEILING` first.
- Tests 128 -> 135.

## Round 15 — one definition of "pending", and a finding that did not survive measurement
- Review #12 said every Load and every Finish walks the whole tree. Measured: 4.5 ms flat 20k-file
  library, 16.4 ms on a 10k-file library with 1,242 directories, 80 ms for a queue of 2,000 pending
  items. A bounded walk is 7.6× faster on the deep tree but silently ignores a hand-nested group, so
  it was dropped; the walk stays and is now defined **once** (`_ambiguous_groups`) for the pane, the
  commit and a re-ask.
- Two bugs the new tests found, fixed: any non-`.json` file counted as a pending picture (a stray
  `notes.txt` would be reviewed and moved), and under `--layout tree` the bucket was named after the
  *dimension* folder, so the pane asked "Keep this in real_life?" and shortlisted from the wrong
  bucket.
- Tests 122 -> 128.

## Round 14 — the sorter becomes a package (review #14, stage 1)
- `sorter.py` (4,908 lines) is now a façade: the protobuf codec, the rules engine + prompts, the
  session/journal layer and the shared plumbing moved to `library_sorter/{common,protobuf,rules,
  journal}.py` (1,502 lines); the façade keeps the CLI, the model calls and the flows, at 3,479.
  Every moved name is re-exported, so `sorter.pb_fields`, `from sorter import …` and the whole suite
  kept working without a single test edit.
- The package is `library_sorter/`, not `sorter/`: `sorter.py` is what the Colab cell runs, and a
  `sorter/` package would collide with it.
- Four layering tests hold the split (`__all__` resolves, same objects, no duplicated definitions,
  leaves never import the CLI); the Colab cell downloads the package with its own contents-API call
  and `check_colab_packages.py` fails if a module is missing from the fallback list.
- Two findings the live smoke test produced, fixed on the spot: the session's `committed` list stored
  `"bucket": true` instead of the destination (it now records where a "no" actually landed, from the
  review's own resolved changes), and a Finish row with no key (`{"id": …}` instead of `keys`) was
  dropped in silence — it is now a 400 that lists the accepted field names.
- Tests 116 -> 122.

## Round 13 — the page becomes a file, the codec stops guessing
- `web/review.html` replaces the 24 KB string literal in `sorter.py`; the slot re-reads it on mtime,
  `tools/check_review_page.py` validates ids + script syntax (node when present) in CI, and the Colab
  cell now downloads it with the modules (the download-list check enforces that).
- Mihon categories are read from both repeated varints and a packed field 17, then always written
  back as varints — no more silent membership loss if Mihon changes encoding.
- `read_journal(limit=None)` means "all lines" instead of passing a byte count as a line count.
- Tests 116.

## Round 12 — page answers the server, Colab cell, docs split
- The server's staged list wins even when empty (a stale browser copy can no longer resurrect
  committed items), and the page says where a restored selection came from.
- A "Next bucket" click can now mean `_rejected` (`on_reject` select, remembered per folder).
- New Colab cell: sorter slot on 5013 with `SorterToken`/`MediaRoot`/`SessionDir`, public link only
  with a token; `tools/check_colab_packages.py` guards every cell's download list in CI.
- `CHANGELOG.md` added; `WORKLOG.md` keeps the reasoning and gained an index; root `README.md`
  finally mentions these tools.

## Round 11 — exposure guard + a move that cannot leave half a file
- `serve --host 0.0.0.0` without `--token` is refused (`--allow-anonymous` overrides, and warns).
- Review moves are metadata-first and atomic: `os.replace`, or `.part` + `fsync` across filesystems;
  a failed move removes the sidecar it wrote and leaves the picture pending.
- Tests 112. (`7948292`)

## Round 10 — pending items keep their likeliest bucket, and the model can be asked again
- Queue rows carry `default` `{bucket, p, keep}`, `model` and `passes`; the page shows them.
- `POST /api/media/recheck` re-asks the model about pending pictures, moving nothing.
- `Use defaults` stages a whole folder under those buckets; `Finish` writes a `defer` event.
- Fixes from `REVIEW.md`: basename answer collisions, commit/queue taxonomy mismatch,
  `ReviewOptions` replaces the hand-built namespace, tracebacks are logged, session writes lock.
- Tests 105. (`f99f34d`)

## Round 9 — journal the whole manual pass
- `review-journal.jsonl` records every stage / take-back / commit before it applies.
- The staged list is rebuilt from the journal when the snapshot is lost; `--session-dir` keeps
  Mihon staging across a slot restart.
- `Finish` commits only what was answered; the rest stay open questions (`unasked`/`remaining`).
- Tests 99. (`8906b3c`)

## Round 8 — two-pane review for the standalone sorter, resumable on both sides
- `GET /` serves the trade-window page for a sorted folder (`--media-root` gates it).
- `/api/media/{queue,stage,review}` + `/api/review/stage`; `review-session.json` and `localStorage`.
- Tests 94. (`ccddc7f`)

## Round 7 — manual review as a batch operation
- Batched answers (`keys`), `mihon_review_queue()`, `/api/review/queue`, `X-Sorter-Job` cache.
- Tests 89. (`bbfd0eb`)

## Round 6 — "no" falls through to the next bucket
- `candidate_buckets`, `--on-reject next|ask|reject`, `--rules`, `Answers`, audit lines.
- Tests 86. (`5a306e1`)

## Round 5 — review loop, slot, one wiring brief
- Yes/no review for both modes, `serve` slot with token/CORS, sorter+upscaler handed to nh-dw
  together in `NHDW_WIRING.md`.
- Tests 79. (`03fcd0f`)

## Round 4 — review pass over the sorter
- 18 defects fixed; the "hard object" question and the model verdict recorded in `MODEL.md`.

## Round 3 — the sorter itself
- `sorter.py`: Mihon backup rewriting (categories + ComicInfo.xml) and the standalone media sorter
  (2D/3D/real-life, main focus, copies into `out/<bucket>/`, rules + confirm fallback).

## Round 2 — review notes
- `REVIEW.md` (this branch's findings), `HANDOFF.md`, `NHDW_HANDOFF.md`.

## Round 1 — librarian
- `librarian.py`: search/browse index for nh-dw, endpoint resolution, vision plumbing.
