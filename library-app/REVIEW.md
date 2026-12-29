# Repository review — findings, highest value first

Scope: `library-app/` (librarian + sorter) and `manga-picture-upscale/` in depth, plus the parts of
the wider repo they touch (`colab.ipynb`, `.github/workflows/`, root `README.md`, `.gitignore`).
Reviewed at `8906b3c` on branch `arena/2f3669ca-koboldcpp`.

What is already green, so it is not repeated below: `test_sorter.py` 99 OK, `test_librarian.py`
63 OK, `manga-picture-upscale` 40 OK (2 skipped), `pyflakes` clean, the protobuf codec, the review
journal and the two-pane slot all exercised end-to-end over HTTP.

Line numbers are from this commit; they will drift, the function names will not.

---

## P0 — data integrity and exposure

### 1. An answer can be applied to the wrong file (basename fallback) — **fixed**
`sorter.py` — `Answers._lookup` (~3765), used by `_answered`/`_wanted_bucket`.

```python
for alias in (str(name), Path(str(name)).name):
    if alias in mapping: return mapping[alias]
```

Every media answer is looked up by full path **and** by bare filename. Two buckets holding
`IMG_0001.jpg` are normal in a photo library, so answering the one in `Objects/_ambiguous/` also
answers the one in `Scenery/_ambiguous/` — and since `skip_unanswered` now means "only what was
asked", the second file is moved without ever being shown. The test suite even stages by basename
(`{"id": "odd.png"}`), which hides the problem.

**Fix:** match the full path first; accept a basename only when it resolves to exactly one pending
item (build the index in `review_media` from `files`), and count a collision as "not answered" with
a warning. Add a test with two same-named files in two buckets.

### 2. The slot can bind a public interface with no token, silently — **fixed** (refused unless `--allow-anonymous`)
`sorter.py` — `build_parser` `--host` default `127.0.0.1`, `--token` default `""`; `cmd_serve`.

The natural Colab/VM command is `--host 0.0.0.0 --port 5013`, and nothing warns when that happens
without `--token`. The slot can then move files inside `--media-root` and rewrite backups for
anyone who finds the port. `manga-picture-upscale/INTEGRATION.md` already says binding
`0.0.0.0` should be a deliberate act; the sorter does not enforce or state it.

**Fix:** if `host` is not loopback and `--token` is empty, refuse to start unless `--allow-anonymous`
is passed (or at minimum print a loud `warn()` and repeat it in the startup banner). Same guard in
the upscaler slot for symmetry.

### 3. Every unexpected slot error is thrown away — **fixed** (traceback + `slot-errors.log`)
`sorter.py` — `do_POST` (~3663): `except Exception: self._json(500, {"error": "internal slot error"})`.

Eleven `except Exception:` blocks in `sorter.py` and seventeen in `librarian.py`, none of which log.
A 500 from the review page is undiagnosable without a traceback, which is exactly the "it died
mid-way" case the journal was added for.

**Fix:** `warn(traceback.format_exc())` (optionally to `--session-dir/slot-errors.log`) and return a
short `error_id` the user can quote; keep the generic message for the client.

### 4. 99 tests never run in CI — **fixed** (`test_sorter.py` + pyflakes in `python-security.yml`)
`.github/workflows/python-security.yml` runs `library-app/tests/test_librarian.py` only.
`test_sorter.py` — the 99 tests covering the review loop, both slots, staging, the journal and the
protobuf rewrite — is run by hand. `manga-picture-upscale.yml` does cover its own package; the
sorter has no equivalent.

**Fix:** add a step for `python library-app/tests/test_sorter.py`, install `pyflakes` and run it,
and add a `library-app.yml` workflow with a `library-app/**` path filter. This is the single cheapest
durability win in the repo.

---

## P1 — correctness and gaps

### 5. The queue and the commit can resolve buckets with different rules — **fixed**
`sorter.py` — `media_apply_answers` (~4458) takes a `ruleset` argument it never uses, and passes
`rules=rules_path or None`. `slot_media_review` therefore commits against the built-in media
taxonomy even when the slot was started with `--media-rules` and the queue (via
`ruleset_now("media")`) showed candidates from *that* taxonomy.

Symptom: the page offers "Next bucket (runner-up): Photographs" and the file lands in the built-in
runner-up instead. Silent, and very hard to explain to a user.

**Fix:** delete the dead `ruleset` parameter or honour it — `review_media` should accept a
preloaded `RuleSet`, and the slot should pass the same object to both queue and commit.

### 6. `argparse.Namespace` built by hand is the engine's real interface — **fixed** (`ReviewOptions`)
`sorter.py` — `media_apply_answers` (~4463) fabricates `Namespace(yes=False, no=True, limit=None, …)`
and `review_media` reads ~30 options through `getattr(args, "...")`. Any new option defaults
silently in the web path, so the CLI and the page can diverge without a test failing.

**Fix:** a `ReviewOptions` dataclass (`no_prompt`, `skip_unanswered`, `on_reject`, `reject_bucket`,
`rules`, `limit`, `dry_run`, `manifest`) built explicitly by both `cmd_review` and the slot; drop
`getattr` soup from the engine.

### 7. Session writes are read-modify-write across threads — **fixed** (lock)
`sorter.py` — `write_session` (~4284), `save_mihon_staged`, called from a `ThreadingHTTPServer`.

Two tabs (or the page and a script) staging at the same moment can lose an update; `read_session`
→ mutate → atomic write is not a lock. Low probability, high confusion, and it is the mechanism the
whole resume story rests on.

**Fix:** a module-level `threading.Lock` keyed by resolved root (or one global — the critical
section is a few hundred microseconds), plus a test that fires ten concurrent stage requests.

### 8. A review move is not crash-atomic — **fixed** (metadata first, `.part` + rename)
`sorter.py` — `_move_with_sidecar` (~3886): `shutil.move(photo)` then `shutil.move(sidecar)`.

A crash between the two leaves a picture with no sidecar (it keeps its bucket, loses its evidence),
and a cross-device `shutil.move` is copy+unlink, so a power cut leaves a truncated file in the
destination. The tool is otherwise careful about atomic writes.

**Fix:** copy the picture to `dest.part`, move the sidecar first, `os.replace` the picture into
place, then patch the sidecar — or verify the size/digest after a copy-and-delete.

### 9. `replay_staged` passes a byte count as a line count — **fixed** (`limit=None` = all)
`sorter.py` — `replay_staged` (~4386): `read_journal(root, limit=JOURNAL_MAX_BYTES)`.

It works (the slice is larger than any real file), but it reads as a bug and will stop working the
moment someone caps the journal differently.

**Fix:** `read_journal(..., limit=None)` meaning "all", and use it here.

### 10. Stale `localStorage` can resurrect committed items — **fixed**
`sorter.py` — `REVIEW_HTML`, `restoreStaged()`: the server list is trusted only when non-empty
(`if (Array.isArray(fromQueue) && fromQueue.length)`).

After a successful `Finish` that failed to clear `localStorage` (quota, private mode, another tab's
copy), an empty server list loses to the stale browser copy and the items reappear as staged.

**Fix:** trust the server whenever the queue came from a session (`queue.session` or `journal` is
present), and stamp the local copy with the last journal timestamp so it can be rejected as older.

### 11. `on_reject` is unreachable from the page — **fixed** (select in the pane)
`sorter.py` — `REVIEW_HTML`, `finish()` hardcodes `on_reject: "next"`; `/api/media/review` validates
`next|ask|reject` and nothing ever sends the other two.

The "Reject" chip works (it answers a bucket name), but the CLI's `--on-reject reject` semantics
(straight to `_rejected/`) cannot be reached from the UI.

**Fix:** a small select in the destinations pane, or a `_rejected` chip that sends
`on_reject: "reject"`; either way, one option the page actually uses.

### 12. Each Load and each Finish walks the entire tree — **closed, and the premise was wrong**
 (measured: the walk is 4–17 ms; the real answer is "keep it, but define it once")
`sorter.py` — `media_review_queue` (~4413) and `review_media` (~3947) both use
`root.rglob("_ambiguous/*")`.

`rglob` visits every directory, so a 50k-photo library pays a full walk on every page load and every
commit, while only `<bucket>/_ambiguous/` matters.

**Fix:** iterate `root.iterdir()` and look in `<child>/_ambiguous` / `<child>/<dim>/_ambiguous`, or
keep a tiny index in `review-session.json` (paths + mtime) and refresh incrementally.

**Measured first (round 15), on synthetic libraries:**

| Tree | `rglob` | bounded two-level walk |
|---|---|---|
| 20,000 files, 12 directories (flat) | 4.5 ms | 4.2 ms — a wash |
| 10,000 files, 1,242 directories (`album/year/month/`) | 16.4 ms | 2.2 ms (7.6×) |
| 2,000 pending pictures in one group | 26.9 ms | 7.5 ms (3.6×) |

So the finding was **half wrong**: the cost scales with *directories and pending items*, not with
"50k photos", and at its worst it is 17 ms once per Load — invisible. A bounded walk also silently
**ignores** a group someone nested by hand whenever a shallower group exists, and an unreviewed
picture is worse than 14 ms. It was implemented, measured against the numbers above, and dropped.

**What survived:** the pending definition lives in **one** function, `_ambiguous_groups`, used by the
queue, the commit (`review_media`) and a re-ask (`media_recheck`) — they can no longer disagree about
what is pending. Building the tests for it turned up two real bugs, both fixed:
the walk counted *any* non-`.json` file as a pending picture (a stray `notes.txt` in a group would
have been "reviewed" and moved), and under `--layout tree` the bucket was read as `path.parent.parent.name`,
i.e. the *dimension* folder — the pane asked "Keep this in real_life?" and the shortlist was computed
from `real_life` instead of `Charts & Data`. Both are pinned by `TestAmbiguousWalk`.

If a real library ever shows a slow Load, the order is: page the queue (80 ms at 2,000 pending), then
revisit the walk — with the numbers above in hand, not the intuition.

### 13. The review page is a 19 KB string literal inside `sorter.py` — **fixed** (`web/review.html` + `tools/check_review_page.py`)
`sorter.py` — `REVIEW_HTML` (~2920–3150).

It cannot be linted, syntax-checked, diffed or reviewed like code; escaping is correct but hand-made
(`escapeHtml` covers `& < > " '`); and a typo only shows up when a human opens the page.

**Fix:** move it to `library-app/web/review.html`, serve the file (with a cache-buster), and add a
test that the page parses (`node --check` on the `<script>` block, or a tiny bracket/`${` sanity
check in Python if node is not available in CI).

---

## P2 — developer experience

### 14. `sorter.py` is 4,750 lines, `librarian.py` 2,473 — **fixed** (`sorter.py` 598 + `library_sorter/` 5,242)
Largest units: `cmd_serve` 382 lines, `cmd_mihon` 338, `cmd_media` 283, `review_mihon`/`review_media`
124 each. Everything — protobuf codec, rules engine, media flow, Mihon flow, HTTP slot, HTML — is in
two files, while `manga-picture-upscale/` is a properly split package.

**Fix:** a package beside the script (`protobuf.py`, `rules.py`, `media.py`, `mihon.py`,
`journal.py`, `slot.py`); mechanical, and it would make #5/#6 obvious instead of hidden.

**Stage 1 (done).** The package is `library-app/library_sorter/`, **not** `sorter/`: the script is
`library-app/sorter.py` and the Colab cell runs `python3 sorter.py serve`, so a `sorter/` package
would shadow its own entry point. Moved so far — `common.py` (errors, logging, text/slug, atomic
writes, sidecar moves), `protobuf.py` (codec + `MihonManga`/`MihonBackup`), `rules.py` (buckets,
matching, prompts, label canonicalisation), `journal.py` (session + journal). The members were not
contiguous by topic (`rules` blocks sat at 458–713, 942–1244, 1353–1401, 2203–2217, 3538–3609), so the
move was done on **collected AST blocks** rather than line slices, each block taking its own leading
comments and leaving the section banners behind (they now head the modules).

`sorter.py` keeps the CLI, `chat`/`check_model`, the flows and the slot, imports every moved name
back and lists them in `__all__`, so `sorter.pb_fields` / `sorter.RuleSet` / `from sorter import …`
and all 116 existing tests kept working untouched. `TestLayering` (4 new tests) pins the contract:
`__all__` resolves and has no duplicates, the façade and the modules share the same objects, nothing
moved is left duplicated in the script, and `import library_sorter.*` never imports `sorter`.

**Stage 2 (done).** The three flows and the CLI moved, so the script is **598 lines**: the `sys.path`
bootstrap, the re-export block, `__all_modules__` and `if __name__ == "__main__": main()`.

| Module | Lines | Contents |
|---|---|---|
| `media.py` | 1,114 | `probe_image` → `cmd_media`: probing, thumbnails, batching, `second_opinion`, `decide_media`, the queue/recheck/apply trio, `_ambiguous_groups` |
| `slot.py` | 849 | `SlotHandler`'s routes, `_slot_*`, `slot_health`, `DRAIN_CEILING`/`_drain_body`, `REVIEW_PAGE`/`review_page_html`, `cmd_serve` |
| `mihon.py` | 810 | `update_comicinfo`, the two classify passes, `review_mihon`, `mihon_review_queue`, `cmd_mihon` |
| `cli.py` | 349 | `build_parser`, `main`, `cmd_review`/`cmd_suggest`/`cmd_init_rules`, `_common`, `SORTER_VERSION` |
| `review.py` | 261 | `Answers`, `load_answers`, the five `_ask`/`_choose`/`_wanted` helpers, `ReviewOptions` |
| `model.py` | 205 | `chat`, `require_vision`, `check_model`, `ABLITERATED_HINTS`, `DecisionCache`, `cache_worthy` |
| `suggest.py` | 137 | `collect_suggestions` → `write_jsonl` |

The CLI had to move with them: `_slot_sort_mihon` builds Mihon argv and calls `build_parser()`, so a
parser left in the façade would have been `slot → sorter → slot`. `slot._parser()` imports it inside
the function instead — one lazy import, at the one place where the CLI genuinely is the interface.

**Three defects the move exposed.** (1) `_LABEL_LOOKUP` was filled by a module-level loop that stage 1
left behind in the façade: it ran on the *same dict object*, so `sorter.py` looked canonicalised while
`import library_sorter.rules` on its own got an empty lookup — the new `cli.py` would have shipped
with weaker label canonicalisation than the tested path. The loop now sits under the declaration.
(2) Tests patch module globals by name (`sorter.REVIEW_PAGE`, `sorter._ambiguous_groups`,
`sorter.RETRY_SLEEP`); after the split those patches hit the façade's binding and change nothing, and
a patch that changes nothing usually still passes. The tests now go through `owning_module()`, and
`TestLayering` pins `chat`/`cmd_serve`/`build_parser` to their own module's globals. (3) The leaf test
only imported four modules; it now imports all eleven in a subprocess, which is what keeps the lazy
import honest.

**Evidence, not assertion:** `--help` is byte-identical for all seven screens against the previous
commit (the long description moved to `cli.py`'s docstring unchanged), the page and every slot route
were re-checked live, and the façade keeps 163 names for the 136 tests that never learn where they
live.

### 15. No dependency manifest for `library-app` — **fixed** (`pyproject.toml` + `TestPackaging`)
No `pyproject.toml` or `requirements.txt`; tests bootstrapped with `sys.path.insert(0, parents[1])`;
Pillow was imported optionally and documented nowhere.

`library-app/pyproject.toml` now declares: stdlib-only `dependencies = []`, the one extra
`images = ["Pillow>=10"]`, the two console scripts (`library-sorter` → `sorter:main`,
`library-librarian` → `librarian:main`), and the installable surface
(`py-modules = ["sorter", "librarian"]`, `packages = ["library_sorter"]`).

**A manifest nobody executes rots, so it is tested.** `TestPackaging` (5 tests) reads the file the
same way `pip` would and fails on drift: the extra must exist and name Pillow, every `module:attr`
in `[project.scripts]` must import and be callable, the declared modules/packages must equal what is
on disk (so a renamed or added top-level module cannot go unlisted), the README must document the
install, and the review page must stay where the slot reads it. CI additionally installs the
package (`pip install -e library-app`) and runs both entry points, which is the only check that
proves the build backend and the scripts actually work; breaking a script target or dropping a
module from the manifest fails the tests locally first.

**What this does not fix, by design.** The Colab cell downloads files with the contents API — it
runs from a bare checkout of whichever branch the user picked — so installing cannot replace that
flow, and `tests/*.py` keeps its one-line `sys.path` bootstrap so `python3 library-app/tests/test_sorter.py`
still works with nothing installed. An editable install serves `web/review.html` from the source
tree; a plain wheel would not carry it, which is a layout question (the page lives beside the
modules, not inside the package), stated in the file rather than papered over. `requires-python` is
`>=3.11` because `TestPackaging` parses the manifest with `tomllib`, and the CI matrix starts at 3.11.

`python -m unittest discover` also works now that `tests/__init__.py` exists (`discover` refuses a
non-importable start directory): from `library-app/`, `python -m unittest discover -s tests -t .`
runs both suites — 204 tests — and it is what the README tells a newcomer to run.

### 16. Colab downloads packages from a hardcoded file list — **guarded** (`tools/check_colab_packages.py` in CI)
`colab.ipynb` — cells 9, 11 and 13 carry `PKG_FILES = [...]`; cell 8 fetches `webui.py` and
`translate.py` by name. Everything comes from `raw.githubusercontent.com` one file at a time.

I checked all three lists against the packages at this commit and they are complete
(`redraw_harness` 19, `video_enhancer` 11, `manga_picture_upscale` 9, including `review.html`), so
this is a trap rather than a bug: add one module and Colab breaks at import time, far from the change
that caused it.

**Fix:** a CI check that compares each cell's list with `git ls-files '<pkg>/*.py'` (or fetch a
manifest file the package owns).

### 17. The sorter slot has no Colab cell, and the root README never mentions `library-app` — **fixed**
`colab.ipynb` — zero occurrences of `sorter.py`; ports 5010–5012 are wired, 5013 is not.
`README.md` (repo root) — no mention of `library-app` at all.

The two-pane page and the nh-dw contract now depend on that slot, so the one environment the user
actually runs cannot start it, and a newcomer cannot find the tooling.

**Fix:** a "Sorter slot — two-pane review, port 5013" cell mirroring the upscaler one
(`--token`, `--media-root`, `--session-dir`, tunnel + public link), and a short "Companion Python
tools" section in the root README pointing at `library-app/README.md` and `NHDW_WIRING.md`.

### 18. Per-run state is not ignored — **fixed** (state files in `library-app/.gitignore`)
`library-app/.gitignore` ignores `rules.json`, which is right (`init-rules` generates it) — but a
curated ruleset then has nowhere tracked to live — and it does **not** ignore the files a review run
leaves behind: `review-session.json`, `review-journal.jsonl`, `review-journal.1.jsonl`,
`stage-*.json`. One demo run in the repo root makes `git status` noisy.

**Fix:** ignore the state files, add `slot-errors.log` alongside #3, and document a tracked
`rules/` directory (or `*.rules.json`) as the place for curated rulesets. *Applied in this commit.*

### 19. Docs are bigger than the code they describe — **fixed** (`CHANGELOG.md` + indexes)
`WORKLOG.md` 55 KB, `README.md` 35 KB, `NHDW_WIRING.md` 22 KB, `WORKLIST.md` 17 KB, `sorter.py`
205 KB. The changelog is the largest markdown file in the repo and it is edited by every task, which
makes merges and review noisy.

**Fix:** `CHANGELOG.md` (append-only, one line per round) + keep `WORKLOG.md` for the "why", and put
a table of contents at the top of each. Also move the two-pane section of `README.md` next to the
slot section it describes instead of appending.

### 20. Test harness duplication — **fixed** (`SlotHTTPMixin`)
`tests/test_sorter.py` — `TestMediaSlot` delegates `call`, `call_json`, `start_slot`, `multipart` to
`TestSlot` by hand, because subclassing would re-run `TestSlot`'s tests.

**Fix:** a `SlotHTTPMixin` with the helpers and a `start_slot(**kwargs)` factory; both test classes
inherit the mixin, neither inherits the other.

**Done:** `SlotHTTPMixin` holds `call`, `call_json`, `multipart` and `start_slot(...)`, which now also
takes `max_upload_mb` and `extra` so a test can set a flag without hand-building argv. `TestSlot`,
`TestMediaSlot`, and the two new classes inherit it; the four `TestSlot.call → TestMediaSlot.call`
wrappers are gone.

### 21. Missing tests worth adding (each one guards a bug above) — **fixed**
- `Answers` basename collision between two buckets (#1).
- Slot start refused / warned for public host without token (#2).
- Concurrent staging keeps both items (#7).
- `--max-upload-mb` rejection path and a JSON body at the 4 MiB boundary.
- Journal rotation at `JOURNAL_MAX_BYTES` and a torn last line.
- `--session-dir` unwritable → the slot still runs, staging degrades to memory.
- `on_reject: "reject"` through the HTTP route lands the file in `_rejected/` (#11).
- `manga-picture-upscale`: `jobs_dir` cleanup after a failed job (the `rmtree` is in a `finally` —
  assert it).

**Done, and re-audited first.** Four of the eight were already covered by later rounds (basename
collision, exposure refusal, `_rejected` over HTTP, `--allow-anonymous` warning); the four that were
genuinely missing now have tests in `TestSlotLimits` and `TestJournalResilience`:

- concurrent staging: six stage clicks at once — every one lands in the journal, and eight threads
  merging `committed` entries keep all 24 (verified to fail with the lock removed);
- `--max-upload-mb` refusal and a JSON body at exactly 4 MiB (accepted) versus 4 MiB + 1 (refused);
- journal rotation at `JOURNAL_MAX_BYTES` (contiguous tail across the rotation, no double-written
  record, live file bounded) and a torn last line (skipped, replay still rebuilds the staged list);
- an unusable `--session-dir` (parent is a file): the slot warns and still serves.

**Two behaviour fixes fell out of writing them**, both "the client sees a reset instead of the
message": a refused body (either the JSON cap or `--max-upload-mb`) is now drained up to a bounded
`DRAIN_CEILING` before the 400 goes out. Without it, a 3 MiB upload against a 1 MiB cap surfaced as
`Broken pipe` in the caller — and a browser `fetch` would report a network error rather than "your
body is too big". Both tests were confirmed to fail with the drain removed.

### 22. Mihon codec: one silent-loss path — **fixed** (packed field 17 is decoded, re-emitted as varints)
`sorter.py` — `MihonManga.categories` (~337) keeps only `isinstance(v, int)` varints for field 17.

Mihon writes repeated varints today, so this is correct now; if it ever writes a packed
length-delimited field, memberships would be dropped on rewrite without a warning.

**Fix:** detect a `(17, 2, …)` field in `MihonBackup.__init__` and refuse (or `warn`) rather than
silently producing a backup whose categories look empty.

### 23. The resume record says `"bucket": true`, not where the picture went — **fixed**
`sorter.py` — `media_apply_answers` (~3190).

`committed` was built from `answers.truth`, which is a **boolean** ("move it"), so the session got
`{"key": "hero.png", "bucket": true}`. The move itself was right — the destination lived in
`answers.buckets` — but the one file that is supposed to say what happened lost the useful half, and
a resumed session could only show a count.

**Fix:** `review_media` now returns its resolved `changes` (`id`/`from`/`to`), and `committed`
records the answer's bucket, else where the review actually moved it, else the staged target, else
`kept`/`""` — so a "no" that fell through to the runner-up bucket is recorded as that bucket.
Found by the round-14 live smoke test (`Scenery` after a "no"), fixed with a test
(`test_committed_records_the_bucket_a_no_landed_in`).

### 24. A Finish that answers nothing looks like a Finish that did nothing — **fixed**
`sorter.py` — `slot_media_review` (~2181).

`Answers.from_rows` only reads `path`/`dest`/`src`/`key`/`title`/`name` (or a `keys` list), so a row
shaped like `{"id": "odd.png", "bucket": "Scenes"}` — the natural shape, since *staged* entries use
`id` — was skipped in silence: HTTP 200, `asked: 0`, `moved: 0`, nothing written. The page sends
`keys`, so it never hit this, but the API contract in `NHDW_WIRING.md` is wider than the page.

**Fix:** rows that name no key are a `400` with the accepted field names, before anything moves
(`test_a_row_with_a_bucket_but_no_key_is_refused_not_ignored`).

---

## What is genuinely good (do not regress)

- The protobuf codec preserves field order and unknown fields byte-for-byte, re-encodes mangas in
  place and only appends categories — the safest possible rewrite for a user's library.
- `checked_root` (`--media-root`) and the per-route token check are enforced on **every** `/api/`
  path including the media routes; the failure messages are actionable and tested.
- `escapeHtml` covers all five HTML-sensitive characters and is used on every interpolated value in
  the page; the token is never baked into the served HTML.
- Atomic writes (`atomic_write_bytes`) for backups, sidecars and the session; the journal is
  append-only and tolerates torn lines.
- The upscaler slot's `build` never executes text from a request, caps uploads, and keeps the token
  comparison constant-time; its CI covers the package.
- Docs that state limits plainly ("FFmpeg/lanczos is not a learned upscale", "models are not
  bundled") — that honesty is what makes the rest of the documentation trustworthy.
