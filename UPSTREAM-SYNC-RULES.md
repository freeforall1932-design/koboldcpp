# Upstream sync rules — keeping this fork conflict-free

These rules replace the old `split/reland/` contingency kit (patches + bundle +
recovery runbook, removed 2026-12-27 as unused). That kit existed to *recover*
from a bad sync. The sync of 2026-12-27 (`e44117d` into `concedo` as `a891071`,
642 upstream commits, **zero conflicts**) proved the better strategy: **never
create the conditions for a conflict in the first place.** Follow these rules
whenever you merge, sync upstream, or add/modify anything, and syncs stay a
non-event.

## Why syncs are clean here — the invariant to protect

The fork's entire delta over upstream is additive. As of the 2026-12-27 sync
(upstream tip `e44117d`), `git diff upstream/concedo..HEAD` is:

```
152 files  A  (added — upstream never had them, cannot conflict)
  5 files  M  (modified — see the whitelist below; the only files that can)
  0 files  D  (deleted)
  0 files  R  (renamed)
```

Everything fork-owned lives in new top-level packages (`library-app/`,
`manga-translator/`, `manga-picture-upscale/`, `redraw-harness/`,
`video-enhancer/`), fork-only root tests (`tests/test_*.py`), fork tools
(`tools/twin_sync.py`, `tools/sync_preflight.py`, `tools/sync_triage.py`,
`tools/conflict_report.py`), fork workflows, and `split/` (the historical
record of the PR #8 partition — provenance, not a recovery mechanism; its
former `patches/` outputs were removed 2026-12-27 as unused contingency).

Removing the 5 reland files, the 7 split patches + manifest, and adding this
rules file (2026-12-27) makes the current shape 140 A + 5 M + 0 D. **The invariant is the form** — additions
plus whitelist modifications only, zero deletions/renames — not the exact
count. **Protect this shape. Every rule below exists to keep the delta in
this form.**

## The whitelist — the only upstream files this fork may modify

| File | Why the fork touches it |
|---|---|
| `koboldcpp.py` | Security hardening (CORS allowlist, endpoint containment, auth matrices) |
| `kcpp_agent.py` | Agent lockstep (TLS/opt-in flags, URL validation) |
| `README.md` | Documenting the fork's `--cors-origin` behaviour |
| `.gitignore` | Local-only ignores (e.g. `google_drive/`) |
| `colab.ipynb` | Fork slot cells (translator/redraw/video/manga) + one branch setting |

Modifying any other upstream-existing file — or renaming/moving/deleting any
upstream file — is **out of bounds**. If a feature seems to require it, stop
and find the additive design instead (new file, new package, config key, CLI
flag, import of the existing entry point).

## Hard bans

- **Never edit, rename, delete, or move upstream-owned files** outside the
  whitelist. In particular upstream churn zones (`ggml/`, `common/`, `src/`,
  `otherarch/`, upstream `tools/*`, upstream `.github/workflows/kcpp-build-*`)
  are read-only for this fork. The 2026-12-27 sync rewrote 1,673 files in those
  areas; had the fork touched any, that sync would have conflicted.
- **Never reformat, reflow, or wholesale-rewrite a whitelist file.** Surgical,
  isolated hunks only — ideally self-contained functions. Diff noise *is*
  conflict surface.
- **Never squash-merge into `concedo`** (merge commits only:
  `gh pr merge <n> --merge`). Squashing destroys the ancestry that
  `tools/sync_triage.py` relies on to prove a sync was intact.
- **Never force-push, force-reset, or "Discard commits" on `concedo`.** If
  GitHub's Sync fork offers "Discard commits", that is a stop signal, not an
  invitation — it means pre-flight was skipped or a ban above was broken.
- **Never merge or sync in a shallow clone, and never merge without a merge
  base.** That is what produced the historical 781-path conflict wall (every
  file at stage 2/3, nothing at stage 1 = no common ancestor). Fix the clone
  first (`git fetch --unshallow` / deepen), then re-check.
- **Never `git checkout <ref> -- .`** to "restore" a tree — it silently
  reverts upstream's commits in every file the fork never touched. Restore
  individual paths only, after the triage cross-check in §5.
- **Never add a second branch-name literal to `colab.ipynb`.** The single
  `KOBOLDCPP_GIT_REF` setting (default `"concedo"`) is the only branch name in
  the notebook; every slot cell reads it. Upstream launch cells are taken
  verbatim on sync; fork changes go in the settings cell and appended slot
  cells only — never edit upstream cells in place.
- **Never let the twin packages drift.** `video-enhancer/TWIN.md` +
  `twin_features.json` and their `manga-picture-upscale/` counterparts are
  byte-identical; `tools/twin_sync.py check` must pass (CI enforces it).

## Rules for doing anything (new work)

1. **New feature = new package or extension of a fork package**: own top-level
   directory, own `pyproject.toml`, own tests, own `.gitignore`. Reuse the
   core through its public entry points; do not reach inside upstream files
   to hook into them.
2. **Whitelist edits are surgical and tested**: smallest possible hunk,
   isolated helper functions, a regression test alongside (see
   `tests/test_security_regressions.py` for the pattern), and docs updated in
   the same change (e.g. the README `--cors-origin` paragraph).
3. **Before opening a PR, check the delta shape yourself:**
   ```bash
   git fetch upstream
   git diff --name-status upstream/concedo...HEAD
   ```
   Expect `A` lines (fork paths) and `M` lines **only** for the five whitelist
   files. Any `D`/`R`, or an `M` outside the whitelist, means redesign before
   review — not after a conflict.
4. **Run the gates before review:**
   ```bash
   python3 tools/twin_sync.py check
   python3 -m unittest tests.test_twin_sync tests.test_sync_preflight \
       tests.test_sync_triage tests.test_conflict_report \
       tests.test_security_regressions
   (cd video-enhancer && python3 -m pytest tests -q -k "not live and not smoke")
   (cd manga-picture-upscale && python3 -m pytest tests -q -k "not live and not smoke")
   ```

## Rules for merging PRs into `concedo`

1. **Pre-flight first** (in a full clone):
   ```bash
   git fetch upstream
   python3 tools/sync_preflight.py --ref upstream/concedo
   ```
   - `CLEAN` → merge normally.
   - `CONFLICTS` → the printed both-sides list is the *upper bound* on
     conflicts. Shrink the fork's edit surface on those paths (move the change
     to a new file/config) and re-check. Do not merge and "resolve it later".
   - `BLOCKED` → do not merge. Fix the clone (unshallow) or the history
     (no merge base) first.
2. **Merge commit, not squash** (`gh pr merge <n> --merge`), and keep branch
   deletion off so the head ref survives as part of the ancestry record.
3. **After merging, confirm CI actually ran** (`gh pr checks` / Actions tab).
   No check runs usually means Actions is disabled in repo settings — fix that
   before merging more, so merges are never validated by nobody.

## Rules for syncing upstream (in order)

1. **Full clone only.** Deepen/unshallow until `sync_preflight` stops saying
   `BLOCKED`; confirm a merge base exists.
2. **Pin and push the anchor:** annotated tag at the current `origin/concedo`,
   pushed to the remote where a sync cannot reach it:
   ```bash
   git tag -a pre-sync-<YYYY-MM-DD> -m "last good before upstream sync"
   git push origin pre-sync-<YYYY-MM-DD>
   ```
   Keep old `pre-sync-*` tags forever — they cost ~nothing and are the entire
   rollback (`git push --force origin pre-sync-<date>:concedo`).
3. **Pre-flight** as above. Proceed only on `CLEAN`. (`CONFLICTS` ⇒ a rule
   above was broken; fix the fork delta first. `BLOCKED` ⇒ fix the clone.)
4. **Merge upstream** — GitHub's "Sync fork" button or, in a full clone:
   ```bash
   git -c merge.renameLimit=10000 merge upstream/concedo
   ```
   With the rules followed, expect **zero conflicts**: fork files don't exist
   upstream, and `colab.ipynb` is untouched upstream since before the old
   merge base.
5. **Verify the merge before pushing anything else:**
   - `concedo` is ahead of upstream, **behind 0**; merge base is the old
     upstream tip.
   - Delta shape vs the *new* upstream tip is still `A` + whitelist-`M` only,
     zero `D`/`R`.
   - **Read the five whitelist files semantically**, not just textually: did
     upstream fix the same issue the fork patched? If yes, keep upstream's
     hunk and drop the fork's — never stack both. (`colab.ipynb`: take
     upstream's launch cells, keep settings + slot cells appended.)
   - Run all gates from §3 (twin check, root tests, package suites,
     `py_compile koboldcpp.py kcpp_agent.py`).
6. **If in doubt after the sync, triage — and cross-check before restoring:**
   ```bash
   python3 tools/sync_triage.py --good pre-sync-<date> \
       --head origin/concedo --upstream upstream/concedo
   ```
   With `--upstream` given, the tool discounts paths upstream itself deleted
   since the merge base (verified on the 2026-12-27 sync: 47 paths discounted,
   verdict `INTACT`, exit 0). Without `--upstream` no discount is possible and
   such paths still count as lost — so pass `--upstream`, and **before
   restoring any listed path** cross-check: if it exists in the old upstream
   base but not in the new upstream ref, its deletion is upstream's —
   restoring it would undo upstream. Only restore genuinely fork-owned
   losses.
7. **Tag the result:** `post-sync-<YYYY-MM-DD>` at the merged tip, pushed.
   Then — and only then — is the cycle closed.

## If a conflict wall ever happens anyway

Stop. Do not resolve by wholesale "ours"/"theirs". In order:

1. `git ls-files -u > /tmp/conflicts.txt` →
   `python3 tools/conflict_report.py /tmp/conflicts.txt --mine`
   to see if any conflicted path is actually fork-relevant (historically:
   779 of 781 were untouched core files — a history problem, see the shallow
   clone ban).
2. Abort the merge, fix the clone/history, re-run pre-flight.
3. If a genuine whitelist-file conflict remains, resolve only those files
   (the §5 semantic rule applies), then re-run every gate before pushing.

---

*One-line version: additive-only changes, five-file whitelist, pre-flight
before every merge/sync, anchor tag before every sync, merge commits only,
full clones only — and syncs stay boring, which is the point.*
