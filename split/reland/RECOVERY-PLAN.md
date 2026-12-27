# Recovery plan — merge, sync upstream, realign

The order of operations is: **merge PR #8 → run an upstream sync next session →
realign back onto the fork.** This file is the runbook for that whole loop, so
that a sync which force-overwrites the branch costs a few minutes instead of a
day.

Status when this was written: branch `arena/42e6dc6b-koboldcpp` at `2d7ac89ec`,
PR #8 against `concedo` (`MERGEABLE` / `CLEAN`, +87103/−1452, 89 files), merge
base with upstream `bc74893e` (2026-12-06), 77 commits from there to the tip.

---

## 0. Why this can be recovered at all

Three facts, each checked against the real tree rather than assumed:

| fact | value | why it matters |
|---|---|---|
| shape of the delta `bc74893e..HEAD` | **152 added, 5 modified, 0 deleted, 0 renamed** | re-application can only collide on the 5 modified files |
| the 5 modified files | `.gitignore`, `README.md`, `colab.ipynb`, `kcpp_agent.py`, `koboldcpp.py` | and `colab.ipynb` last changed upstream *before* the merge base → applies cleanly |
| `01-fork-base-and-split.patch` on pristine upstream | **applies with zero conflicts** (dry-run, then `git write-tree` == this tree) | the patch is a complete, faithful copy of the work |

So a sync can destroy the *branch pointer*, never the *work*: the patch carries
full file contents for all 152 new files, and a 3-way apply needs only the
pre-image blobs, which are the merge-base versions present in every upstream
clone. That is why the repair is `git apply`, not a merge.

**The one thing that is genuinely loseable is the anchor** — the ref that proves
what "good" looked like. Phase A pins it before anything else happens.

---

## Phase A — the moment PR #8 is merged (this session, ~5 minutes)

Merge with a **merge commit**, not a squash:

```bash
gh pr merge 8 --merge     # keeps the branch tip as an ancestor of concedo
```

A squash would still leave the patches usable, but it throws away the
one-command proof `git merge-base --is-ancestor` that `sync_triage.py` uses to
distinguish "intact" from "reset".

Then pin the anchor and take the three copies:

```bash
git fetch origin
git checkout concedo && git reset --hard origin/concedo

# 1. the anchor, on the remote, where a sync cannot reach it
git tag -a pre-sync-2026-12-27 -m "last good before upstream sync"
git push origin pre-sync-2026-12-27
git push origin concedo:refs/heads/backup/pre-sync-2026-12-27

# 2. the patches and bundle, rebuilt from the MERGED tip
#    (the current bundle stops at 2d7ac89ec and predates the merge commit)
git diff --binary bc74893e..HEAD -- . \
    ':(exclude)split/reland/*.patch' ':(exclude)split/reland/*.bundle' \
    > split/reland/01-fork-base-and-split.patch
git bundle create split/reland/fork-and-split.bundle bc74893e..HEAD
git add split/reland && git commit -m "Re-pin re-land artifacts to the merged tip"
git push origin concedo

# 3. a copy OUTSIDE git — a reset deletes split/reland/ from the tree
mkdir -p ~/kc-recovery-2026-12-27
cp split/reland/01-fork-base-and-split.patch \
   split/reland/fork-and-split.bundle ~/kc-recovery-2026-12-27/
sha256sum ~/kc-recovery-2026-12-27/* | tee ~/kc-recovery-2026-12-27/SHA256SUMS
```

Record the fingerprint too — Phase D compares against it:

```bash
git rev-parse pre-sync-2026-12-27^{tree}     # write this down
git ls-tree -r --name-only pre-sync-2026-12-27 | wc -l
```

**Checkpoint:** `git ls-remote --tags origin | grep pre-sync` returns a line. If
it does not, stop — nothing after this point is recoverable.

---

## Phase B — next session, before touching the sync (2 minutes)

```bash
git fetch origin --tags
git fetch upstream concedo            # the only network step, and it is safe
git ls-remote --tags origin | grep pre-sync        # anchor still there?
git cat-file -e bc74893e^{commit} && echo "3-way base available"
python3 tools/sync_preflight.py --ref upstream/concedo
```

`sync_preflight.py` prints one of three verdicts:

- `CLEAN` — no file changed on both sides; GitHub's sync button will merge, and
  Phase D will say `intact`.
- `CONFLICTS` — it lists the overlapping paths (a handful). The sync button
  will refuse to merge and offer **"Discard commits"** instead. If you accept
  that offer, Phase D will say `reset`.
- `BLOCKED` — shallow clone or no merge base. **Do not sync.** This is the
  failure mode that produced 781 "conflicts" in core files nobody touched.

---

## Phase C — the sync itself: pick a route

### Route 1 — do not press the button (recommended, deterministic)

The re-land *is* the sync. It replaces "merge 641 upstream commits into a
divergent fork" with "apply 154 files on top of current upstream":

```bash
git clone https://github.com/freeforall1932-design/koboldcpp.git kc-realign
cd kc-realign
git remote add upstream https://github.com/LostRuins/koboldcpp.git
git fetch upstream concedo
git fetch origin tag pre-sync-2026-12-27        # brings the anchor's objects

git checkout -B realign upstream/concedo
git -c advice.detachedHead=false apply --3way ~/kc-recovery-2026-12-27/01-fork-base-and-split.patch
git status --short | grep -E '^(UU|AA|DD)' || echo "NO CONFLICTS"
```

Expect a wall of `Falling back to direct application` lines — that is the added
files, which have no pre-image to 3-way against, being written verbatim. It is
not an error.

Skip straight to **Phase E**.

### Route 2 — press GitHub's sync, then triage

GitHub's "Sync fork" either merges upstream into `concedo` or, when it cannot,
offers "Discard commits" which force-resets the branch to upstream. Neither
touches the tag, the `backup/…` branch, or `arena/42e6dc6b-koboldcpp`
(`delete_branch_on_merge` is false on this repo). `concedo` is unprotected, so a
force-push back is allowed.

Go to Phase D and let the tool tell you which happened.

---

## Phase D — triage: one command

```bash
git fetch origin --tags
python3 tools/sync_triage.py --good pre-sync-2026-12-27 \
        --head origin/concedo --upstream upstream/concedo
```

| verdict | exit | what it means | what to do |
|---|---|---|---|
| `INTACT` | 0 | anchor is an ancestor, 0 paths lost | nothing to repair — read the "modified" list, then Phase F |
| `PARTIAL` | 1 | commits survived but N paths from the anchor are gone | `git checkout pre-sync-2026-12-27 -- <path>` for each, then gates |
| `RESET` | 2 | anchor is not an ancestor — the branch was force-reset | Phase C Route 1, then Phase E |
| `UNANCHORED` / `STALE` | 3 | anchor or head missing, or head older than the anchor | `git fetch --tags`; if the anchor is really gone, use the patch's own file list |

A `RESET` on this repo must report **152 lost paths and 5 modified** (verified by
pointing the tool at the pristine merge-base commit). If it reports a different
number, something other than the sync changed the branch — investigate before
applying anything.

---

## Phase E — realign, then prove it (in the scratch clone)

```bash
# gates, all four
python3 tools/twin_sync.py check
python3 -m pytest -q tests/test_twin_sync.py tests/test_conflict_report.py \
                      tests/test_sync_preflight.py tests/test_sync_triage.py
python3 -m pytest -q video-enhancer
python3 -m pytest -q manga-picture-upscale
```

Expected: twin `OK (5 shared features, 6 video-only UI ids, 18 manga-only UI
ids)`, root tools **46** passed, video **198** passed, manga **36** passed.

Then confirm the realigned tree is the old one plus upstream, nothing else:

```bash
git add -A && git commit -m "Re-land fork + split on upstream <sha>"
git diff --stat pre-sync-2026-12-27 HEAD
```

Every path in that diff must be a file **upstream changed since the merge base**
— i.e. upstream's newer version of a file we also touched. If it lists files we
never touched, the patch was applied to the wrong tree; stop and re-clone.

---

## Phase F — put it back on the fork

```bash
git push --force-with-lease origin HEAD:concedo
```

`--force-with-lease` (never a bare `--force`) fails loudly instead of silently
overwriting a sync that ran after your last fetch.

Then re-anchor and verify from a clean angle:

```bash
git fetch origin
python3 tools/sync_preflight.py --ref upstream/concedo   # expect ahead 1 / behind 0-ish
git tag -a post-sync-2026-12-27 -m "realigned onto upstream <sha>"
git push origin post-sync-2026-12-27
```

Keep `pre-sync-2026-12-27` and `backup/pre-sync-2026-12-27` forever — they are
the rollback, and they cost about 3 MB.

---

## Rollback

Any time before Phase F succeeds, the fork can be restored in one command:

```bash
git push --force origin pre-sync-2026-12-27:concedo
```

That is the entire insurance policy. It works even if the branch, the merge
commit, and every local clone are gone, because the tag is on the remote.

---

## The five files to actually read after a real merge

Only these can carry conflicting intent. For each, the question is the same:

| file | question |
|---|---|
| `koboldcpp.py` | did upstream fix the same security/launch issue we patched? If yes keep **upstream's** hunk and drop ours — do not stack both. |
| `kcpp_agent.py` | same; also check the agent CLI flags did not get renamed upstream. |
| `README.md` | trivial: keep upstream's text, re-add only the fork-specific section. |
| `.gitignore` | trivial: union of both. |
| `colab.ipynb` | upstream last changed it before the merge base — if this one rejects, the patch is being applied to the wrong base. |

---

## Traps, in the order people hit them

1. **Never `git checkout <old-ref> -- .`** — that copies a whole tree and reverts
   upstream's 641 commits in every file we never touched. Apply the *diff*.
2. **Never merge while the clone is shallow** — no merge base means every file
   conflicts with no stage-1 blob. `sync_preflight.py` exists to catch exactly
   that; `git fetch --unshallow` first.
3. **Never rely on `split/reland/` living in the branch after a reset** — the
   reset deletes the directory. That is why Phase A copies it to `~/kc-recovery-*`.
4. **Never tag after the sync** — a tag made from the damaged tree proves
   nothing; `sync_triage.py` would report `INTACT` and hide the loss.
5. **Never `git push --force`** — always `--force-with-lease`.
6. **Do not sync and merge in the same breath.** Sync (Route 1) then re-land is
   one operation; syncing *and* merging the old history is how the 781-file wall
   happened.

---

## One honest ordering note

Syncing **before** merging PR #8 would be marginally safer: today's branch is
already proven to be exactly "pristine upstream + patch", so nothing about it is
ambiguous. Merging first means the sync happens on the default branch, where a
conflict wall is most visible and most annoying to unwind. It is still fine —
the recovery above is mechanical and rehearsed — but if you want the cheaper
order, merge last, not first.
