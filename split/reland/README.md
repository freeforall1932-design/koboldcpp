# Re-landing this work on a fresh upstream

Short version: **your plan works**, and this directory is the patch to do it with.
The full merge → sync → realign runbook, including what to do when the sync has
already force-reset the branch, is [`RECOVERY-PLAN.md`](RECOVERY-PLAN.md).
Take upstream as the new base, throw away the conflicted working tree, apply the
patch, resolve at most four files. The numbers below are why it's safe here.

## Why the patch is easy to re-apply

The patch is the delta from the real merge base (`bc74893e`, 2026-12-06) to this
branch, and it is shaped almost entirely like *new files*:

```
152 files  A  (added — upstream never had them, cannot conflict)
  5 files  M  (modified — these are the only ones that can)
  0 files  D  (deleted — nothing in the patch deletes anything)
```

The five modified files, and whether upstream has moved since the merge base:

| file | upstream last touched | expectation |
|---|---|---|
| `koboldcpp.py` | 2026-12-23 | 3-way merge, **read the result** |
| `kcpp_agent.py` | 2026-12-14 | 3-way merge, **read the result** |
| `README.md` | 2026-12-20 | 3-way merge, trivial |
| `.gitignore` | 2026-12-10 | 3-way merge, trivial |
| `colab.ipynb` | 2026-12-02 — *before* the merge base | applies cleanly |

So the worst case is four files, and two of them are trivial.

## Artifacts

| file | what it is | when to use |
|---|---|---|
| `01-fork-base-and-split.patch` | everything from `bc74893e` to this branch: the fork's own work **and** the split (154 files, 2.4 MB) | you are rebuilding from pristine upstream |
| `02-split-only.patch` | only this branch's 11 commits (89 files, 997 KB) | the fork's earlier work is already on the target |
| `fork-and-split.bundle` | the same commits as a git bundle (needs `bc74893e` present at the receiver) | you want real commits, not a diff |

Both patches reverse-check against this tree, i.e. they are exactly what this
branch changed:

```bash
git apply --check --reverse split/reland/01-fork-base-and-split.patch   # ok
```

## The re-land (patch route)

```bash
# 1. pristine upstream — no conflicts to inherit, nothing "force deleted"
git clone https://github.com/LostRuins/koboldcpp.git koboldcpp-upstream
cd koboldcpp-upstream
git checkout concedo

# 2. the patch's pre-image must exist here (it is an ancestor of upstream)
git cat-file -e bc74893ef2ea394273bdc0a43bb4368a85d13151^{commit} && echo "base present"

# 3. apply with 3-way: the 145 additions land, the 5 modified files merge
git apply --3way /path/to/01-fork-base-and-split.patch

# 4. only conflicts remain as UU/AA
git status --short | grep -E '^(UU|AA|DD)'
```

Resolve what's left (at most `koboldcpp.py`, `kcpp_agent.py`, `README.md`,
`.gitignore`), then verify:

```bash
python3 tools/twin_sync.py check
python3 tests/test_twin_sync.py
python3 tests/test_conflict_report.py
python3 tests/test_sync_preflight.py
python3 tests/test_sync_triage.py
(cd video-enhancer && python3 -m pytest tests -q -k "not live and not smoke")
(cd manga-picture-upscale && python3 -m pytest tests -q -k "not live and not smoke")
```

Expected: 198 video / 36 manga / 46 root-tool tests, twin check OK.

## The re-land (bundle route, keeps the commits)

```bash
cd koboldcpp-upstream
git fetch /path/to/fork-and-split.bundle 'refs/heads/*:refs/remotes/fork/*'
git checkout -b reland concedo
git cherry-pick bc74893e..fork/arena/42e6dc6b-koboldcpp   # 77 commits, 11 of them ours
```

Slower and noisier than `git apply --3way` because the fork's own 66 commits are
replayed too, and the fork contains merge commits (`16d582956` is a merge). Use
this only if you need the individual commits preserved.

## Two traps

1. **Don't `git checkout <our-branch> -- .`** — that copies the whole *tree*, so
   every core file we never touched would revert upstream's 641 commits. Apply
   the *diff*, not the tree.
2. **Don't merge the two histories again while the clone is shallow.** That is
   what produced the 781-file wall: no merge base, so every path conflicted at
   stage 2/3 with nothing at stage 1. Run `python3 tools/sync_preflight.py`
   first; if it says `BLOCKED`, fix the clone before doing anything else.

## After the re-land

The old branch and this fork copy stay as the archive. Push the re-landed
history as a new branch off upstream and continue there:

```bash
git switch -c arena/reland-split
git push origin arena/reland-split
```

From then on, upstream syncs are ordinary: the work is on top of upstream, the
split packages are additive, and `sync_preflight` has nothing to report.
