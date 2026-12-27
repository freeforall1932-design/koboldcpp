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

## Output patches (in `patches/`)

| # | Patch | Concern | Files | Lines | Applies to `HEAD`? |
|---|---|---|---|---|---|
| 01 | `01-shared-twin-sync.patch` | shared prereq | 3 | 406 | ✅ clean |
| 02 | `02-video-upscale-interp-encode.patch` | **video** | 15 | 1118 | ✅ clean |
| 03a | `03a-manga-upscale-package.patch` | **manga** (new pkg) | 26 | 3823 | ✅ clean |
| 03b | `03b-manga-translator-integration.patch` | **manga** (translator) | 4 | 1894 | ⚠️ conflicts* |
| 04 | `04-colab-and-readme-integration.patch` | glue (both) | 2 | 213 | ⚠️ conflicts† |
| 05a | `05a-already-merged-security-tests.patch` | security (merged) | 2 | 827 | ℹ️ already in tree |
| 05b | `05b-security-hardening-and-library.patch` | security + library | 5 | 2573 | ℹ️ already merged |

\* the current `manga-translator/*` files have moved on since the patch base, so
these hunks need a rebase onto today's `manga-translator/`.
† `README.md` / `colab.ipynb` also moved on; and the Colab cell itself mixes the
two features (see below).

`05a`/`05b` are supplied **for provenance only** — their content is already on
`HEAD` (`read_chunked_body`, `tests/test_security_regressions.py`,
`python-security.yml` are all present). They are *not* part of video or manga.

---

## Recommended PR split

**PR A — Video (upscaling + frame interpolation/generation + encoding)**
- `patches/02-video-upscale-interp-encode.patch`
- optional: the *video* Colab cell (see note below)

**PR B — Manga (upscaling + encoding)**
- `patches/03a-manga-upscale-package.patch`
- `patches/03b-manga-translator-integration.patch` (rebase first)
- the *manga* Colab cells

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
- `python -m py_compile` on both packages — clean.
- `manga-upscale` unit tests: **30 passed** (5 live/packaging deselected).
- `real-video-enhancer` unit tests: **220 passed** (16 live/smoke deselected).

See [`REVIEW.md`](REVIEW.md) for the code review and the concrete issues found.
