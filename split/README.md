# Splitting the previous PR: video vs. manga

This directory separates the bundled diff from the previous PR into independent,
applyable pieces so **video** work and **manga** work can be reviewed and merged
on their own.

**Source diff:** `google_drive/01a2b238-c347-7331-8637-fbcbea81c37c.patch`
(the cumulative branch diff for `arena/ea81c37c-koboldcpp`, the branch behind
PR #7). 57 file blocks, ~10.8k diff lines. Every block is routed to exactly one
output patch in [`MANIFEST.md`](MANIFEST.md).

> Scope note: this task only touched upscaling / frame-interpolation / encoding
> code and repository plumbing. There is no NSFW content involved — the prior
> session's safety flag came from an upstream *sync update check*, not from
> anything in these files.

---

## Live restructure (applied on this branch)

Beyond the historical patch split below, the **live packages were restructured**
so video and picture/manga are separate, properly-named top-level folders:

| Before | After |
|---|---|
| `real-video-enhancer/` (video **and** still-image) | `video-enhancer/` — **video only** (module `video_enhancer`) |
| still-image code embedded in the video package | `manga-picture-upscale/` — own package (module `manga_picture_upscale`) |

- `real-video-enhancer/` → **`video-enhancer/`**; Python module
  `real_video_enhancer` → `video_enhancer`; workflow
  `real-video-enhancer.yml` → `video-enhancer.yml`.
- The **still-image** surface was moved out of the video package: the
  `image_upscale` module, the `image`/`images`/`verify` CLI commands,
  `POST /api/image`, the drive-thru still-image branch, and the
  `__init__` exports. Its canonical home is now **`manga-picture-upscale/`**
  (built from the pending standalone manga package, module
  `manga_picture_upscale`, workflow `manga-picture-upscale.yml`).
- `video-enhancer` is now **video-only** (subcommands: `lint build encode
  probe model-probe models smoke split concat`); `manga-picture-upscale`
  owns still images (subcommands: `lint models image images verify`).
- The last still-image UI in the video page is gone too: the hidden
  `.tpl-image-only` rows (`driveFormat`, `driveImageQuality`,
  `driveStripHeight`), the Picture/Video template switch, and the
  wrong-kind hint now describe a **video-only** slot. `_presets_payload()`
  gained an explicit `capabilities` block so the twin contract can check
  both sides honestly.
- **`colab.ipynb`** now has a dedicated **`manga-picture-upscale` slot cell**
  (port **5012**, health `MangaPictureUpscale`) next to the video slot cell
  (port 5011); the video cell no longer lists the deleted `image_upscale.py`.
- **Mirroring (`twin_sync`) is restored and re-scoped** to the new folders:
  `tools/twin_sync.py` (`check` / `review` / `sync`), identical
  `TWIN.md` + `twin_features.json` in both packages, and
  `.github/workflows/twin-sync.yml`. The contract is now 5 *shared* features
  (`upscale_models`, `upload_download`, `dry_run_build`, `token_auth`, `cors`)
  plus explicit domain exclusions, so still-image controls/keys can no longer
  creep back into the video package (and vice versa).
- **CORS hardened on both sides.** `cors_origin_value()` never reflects an
  arbitrary `Origin`: `*` when open, echo only `--cors-origin` allowlisted
  origins, otherwise no header. Wired through both slots, both mains and
  `config` (`slot.cors_origin`), and enforced by the twin contract
  (`source_symbol`), so the helper can't exist on one side only.
- **Three engine bugs fixed**: `probe_ffmpeg` precedence (`A | B - {"copy"}`
  only filtered `B`; the union is now parenthesised and covers subtitles),
  `build_rve_command` no longer invents `interpolate_factor: 2`, and
  `parse_multipart` copies the file part from the mmap slice instead of
  re-reading the spool (second pass over the same bytes).
- **The still-image engine is gone from the video package**, not just its
  UI: `runbook.CONTENT_TYPES` is `(auto, anime, live-action)`,
  `lint.MODES` is `('video',)`, `estimate_render` lost `kind`/`strip_height`
  and every image branch, and `config`/`drive`/`server` lost
  `upscale_command`/`strip_height`/`overlap`. An `image`/`manga` plan now
  fails with a pointer to `manga-picture-upscale`.
- **The twin gate is now self-testing.** `tests/test_twin_sync.py` (12 tests)
  runs the checker against a throwaway copy of both packages and breaks it one
  way at a time — drifted `TWIN.md`, a still-image control re-appearing in the
  video UI, a video-only control in the manga UI, a missing shared
  `cors_origin_value`, disagreeing manifests — each of which must fail. It
  also pins `sync`'s safety property: dry run by default, and `--apply`
  rewrites only `TWIN.md` + the shared manifest sections, never source
  (verified by hashing both server modules before/after). Replacing `check()`
  with `return []` turns exactly those 5 mutation tests red.
- **`colab.ipynb` has one branch setting instead of six.** A new
  *Notebook settings* cell defines `KOBOLDCPP_GIT_REF`; every slot cell reads
  it (`globals().get("KOBOLDCPP_GIT_REF") or "concedo"`), so the dead
  `arena/a9d15bb6` / `arena/fc0fadb6` dropdown entries are gone and the
  post-merge change is a single line.
- **Sync rules: [`UPSTREAM-SYNC-RULES.md`](../UPSTREAM-SYNC-RULES.md)** — the
  binding rules for merging, syncing upstream, and adding work so that syncs
  stay conflict-free (additive-only delta: additions plus 5 whitelist
  modifications, **zero deletions**). This replaces the former `reland/`
  patch/bundle recovery kit, removed 2026-12-27 as unused contingency: the
  2026-12-27 sync merged 642 upstream commits with zero conflicts, so
  prevention — not recovery patches — is the policy.
- **Transition guide: [`MIGRATION.md`](MIGRATION.md)** — paths, modules, CLI
  commands, slot ports/tokens, moved config keys, the stricter CORS default, and
  a recipe for syncing upstream without fighting the restructure.
- **`tools/sync_preflight.py`** answers "will this sync conflict?" *before* the
  merge: shallow clone, merge base present, divergence, and the files changed on
  both sides (the upper bound on conflicts). The 781-path report carried with
  this work has **zero stage-1 rows**, i.e. that merge had no common ancestor —
  a history problem, not a content one.
- **`tools/sync_triage.py`** answers the question you actually have *after* a
  sync: given a tag pinned before it, is the branch still an ancestor chain
  (`intact`), did paths vanish (`partial`), or was the branch force-reset
  (`reset`)? A `reset` lists exactly the paths to restore from the anchor tag
  — 148 fork-added paths on this tree. (Cross-check first: paths upstream
  itself deleted in the sync window are not losses — see the sync rules.)
- **`tools/conflict_report.py`** turns a `git ls-files -u` dump into the short
  list that is actually yours. On the 781-path conflict report attached to this
  work it reports 779 core-upstream files and exactly two decisions:
  `colab.ipynb` and `kcpp_agent.py`.
- Tests after the restructure: **video-enhancer 198 passed**,
  **manga-picture-upscale 36 passed**, **twin self-test 12 passed**,
  **conflict-report 12 passed**, **sync-preflight 9 passed**,
  **sync-triage 13 passed**,
  `twin_sync.py check` **OK**.

The patches in `patches/` below are the **historical previous-PR diff** and
still use the *old* paths (`real-video-enhancer/…`, `manga-upscale/…`); they are
kept for provenance. The live tree reflects the table above.

---

## The three concerns that were bundled

The old PR mashed together three unrelated bodies of work:

| Concern | What it is | Where it lives |
|---|---|---|
| **Video** | upscaling, frame interpolation/generation, encoding | `real-video-enhancer/` + its workflow |
| **Manga** | still-image upscaling + encoding | `manga-upscale/` + `manga-translator/` + its workflow |
| **Security / library** | HTTP + file-containment hardening (this is what PR #7 was *titled*), plus librarian/agent changes | `koboldcpp.py`, `kcpp_agent.py`, `library-app/`, security tests |

Plus a `twin-sync` utility shared by both feature packages, and Colab/README glue
that references both.

---

## Why did some files look like they needed a rebase (and others didn't)?

**Neither does — they are already merged.** Every file in the source patch that
*targets an existing file* is already 100% present on `HEAD`, except the video
deltas which are genuinely pending. Measured against the current tree:

| File group | Added lines already present | Verdict |
|---|---|---|
| `koboldcpp.py`, `kcpp_agent.py`, `library-app/*` | 100% | already merged |
| `manga-translator/*` | 100% | already merged |
| `README.md`, `python-security.yml`, `tests/test_security_regressions.py` | 100% | already merged |
| `real-video-enhancer/*` (video delta) | ~0–20% | **pending** |
| `manga-upscale/*`, `twin_sync`, `real-video-enhancer/TWIN.md` | absent (new files) | **pending** |

A plain `git apply --check` fails on `manga-translator/*` (and on `library-app/*`)
only because the surrounding lines **drifted** after the patch was captured — not
because content is missing. `git apply --3way` merges them and produces **zero
diff**, which proves the changes are already on the branch. So `03b` was
misclassified as "needs rebase"; it is actually **already applied**, exactly like
`librarian`.

---

## Output patches (in `patches/`)

| # | Patch | Concern | Files | Lines | Status vs `HEAD` |
|---|---|---|---|---|---|
| 01 | `01-shared-twin-sync.patch` | shared prereq | 3 | 406 | ✅ new — applies clean |
| 02 | `02-video-upscale-interp-encode.patch` | **video** | 15 | 1118 | ✅ pending delta — applies clean |
| 03a | `03a-manga-upscale-package.patch` | **manga** (new pkg) | 26 | 3823 | ✅ new — applies clean |
| 04 | `04-colab-and-readme-integration.patch` | glue (both) | 2 | 213 | ⚠️ partial (see below) |
| 05a | `05a-already-merged-security-tests.patch` | security | 2 | 827 | ℹ️ already merged |
| 05b | `05b-security-hardening-and-library.patch` | security + library | 5 | 2573 | ℹ️ already merged |
| 05c | `05c-already-merged-manga-translator.patch` | manga (translator) | 4 | 1894 | ℹ️ already merged |

Only `01`, `02`, and `03a` are genuinely pending; `05a/b/c` are supplied **for
provenance only** (their content is already on `HEAD`). `04` is partial: the
`README.md` hunks are already merged, while the Colab cells carry the new
video/manga slots — and the notebook mixes both features.

---

## Recommended PR split

**PR A — Video (upscaling + frame interpolation/generation + encoding)**
- `patches/02-video-upscale-interp-encode.patch`
- optional: the *video* Colab cell (see note below)

**PR B — Manga (upscaling + encoding)**
- `patches/03a-manga-upscale-package.patch` (the only pending manga code)
- the *manga* Colab cells
  (`manga-translator/*` needs no patch — it is already on `HEAD`)

**Prerequisite for both (tiny, merge first or fold into either):**
- `patches/01-shared-twin-sync.patch` — `tools/twin_sync.py` +
  `.github/workflows/twin-sync.yml` + `tests/test_twin_sync.py`, all-new files,
  applies cleanly.

The Colab notebook is the one file that is genuinely shared: the "video" cell
*also* downloads the `manga_upscale` companion, and there is a separate "manga
slot" cell. To keep the two PRs independent, apply the notebook changes as a
separate integration PR, or split the notebook by cell:
- video cell → PR A **after removing** its `manga_upscale` download block,
- manga-slot cell → PR B.

---

## What "split" changed vs. the original patch

Nothing in the code was edited to make it split — the patches are byte-exact
subsets of the original diff, partitioned by path. The only judgement calls are
at the edges:

- **Colab** is kept whole in `04` (it wires both features; splitting the JSON by
  hunk would produce non-applying fragments).
- **`twin_features.json`** is byte-identical in `manga-upscale/` and
  `real-video-enhancer/` — see the review; it is duplicated, not split.
- **README** goes with `04` (documents both).

---

## Verification done while splitting

- `git apply --check` per patch (results in the table above).
- `git apply --3way` on the already-merged files → **zero diff** (proof they are
  already applied, not merely context-drift).
- `python -m py_compile` on both packages — clean.
- `manga-upscale` unit tests: **30 passed** (5 live/packaging deselected).
- `real-video-enhancer` unit tests: **220 passed** (16 live/smoke deselected).

See [`REVIEW.md`](REVIEW.md) for the code review and the concrete issues found.
