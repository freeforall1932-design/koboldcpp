# Migrating to the split (video-enhancer / manga-picture-upscale)

Everything here is about **moving an existing install, config or script onto the
split**, and about **syncing upstream** without the restructure turning into a
conflict every time. (The historical previous-PR patches in `patches/` were
removed 2026-12-27 as unused contingency — recoverable from git history at
`aa69136` — and must not be used to re-land anything.)

## 1. Paths and modules

| Before | After |
|---|---|
| `real-video-enhancer/` (video **and** still images) | `video-enhancer/` — video only |
| `real_video_enhancer` (module) | `video_enhancer` |
| still-image code inside the video package | `manga-picture-upscale/` (module `manga_picture_upscale`) |
| `.github/workflows/real-video-enhancer.yml` | `video-enhancer.yml` + `manga-picture-upscale.yml` |
| `tools/twin_sync.py` pointed at the old folders | points at the new ones; contract re-scoped |

The upstream product name `REAL-Video-Enhancer` is unchanged in prose; only
folder and import paths moved.

## 2. CLI

`video-enhancer` keeps:

```
lint  build  encode  probe  model-probe  models  smoke  split  concat
```

`image`, `images` and `verify` **moved** to `manga-picture-upscale`:

```
lint  models  image  images  verify
```

If a script called `python -m real_video_enhancer.cli image …`, that becomes
`python -m manga_picture_upscale.cli image …` (module path *and* package root).

## 3. Local slots: ports, tokens, health

| Slot | Package | Default port | Token header | `/api/extra/version` |
|---|---|---|---|---|
| Video | `video-enhancer` | **5011** | `X-Video-Enhancer-Token` | `RealVideoEnhancer` |
| Still image | `manga-picture-upscale` | **5012** | `X-Manga-Upscale-Token` | `MangaPictureUpscale` |

Both answer `GET /api/health` and `GET /api/presets`. The video slot no longer
serves `POST /api/image`; the still-image slot serves `POST /api/upscale`
(with `/api/image` kept as an alias there).

## 4. Config keys

**Video slot** — removed (they were still-image settings):

- `slot.upscale_command`
- plan `strip_height`, plan `overlap`

Unknown keys are rejected, so an old config copied into the video slot now
fails loudly instead of being silently ignored. Move those keys to the
still-image slot's config, which still takes `upscale_command`, `strip_height`
and `overlap`.

**Both slots** — added `cors_origin` (list of exact browser origins). The
still-image slot also accepts a free-text `note`, matching the video slot.

## 5. CORS behaviour is stricter (read this if you embed the UI)

Before, every `Origin` was echoed back. Now:

- default: `Access-Control-Allow-Origin: *` (the API is token-gated and never
  sets `Access-Control-Allow-Credentials`);
- with `--cors-origin https://your.app` (repeatable) or `slot.cors_origin`:
  only those origins get the header, everything else gets none.

If you embed a slot page in another origin, pass that origin explicitly:

```bash
python3 -m video_enhancer.server --port 5011 --cors-origin https://your.app
```

## 6. Environment variables

Unchanged, but note which package reads what:

- video: `RVE_WORKDIR`, `RVE_PYTHON`, `RVE_BACKEND_PY`, `RVE_MODELS_DIR`,
  `FFMPEG_BIN` / `FFMPEG`, `FFPROBE`
- still image: `FFMPEG_BIN` / `FFMPEG`, `FFPROBE`

## 7. The twin contract

`TWIN.md` and `twin_features.json` now exist in **both** packages and must stay
byte-identical; `python3 tools/twin_sync.py check` enforces that plus the shared
feature list and the "no still-image control in the video UI" rule. If you add a
capability to one side, update the manifest in both (`sync --source …` copies
only the shared sections).

## 8. Syncing upstream without fighting the split

The restructure was done with `git mv`, so git can follow it — give rename
detection enough room and let it carry the renames through the merge:

**Always run the pre-flight first.** A merge attempted in a clone without a
usable merge base conflicts on *every* file — that is exactly what a 781-path
report with **zero stage-1 rows** means (stage 2 = ours, stage 3 = theirs,
nothing at stage 1 = git found no common ancestor). Truncated (shallow) or
rewritten history produces that, and no amount of rename detection fixes it.

```bash
git fetch upstream
python3 tools/sync_preflight.py --ref upstream/concedo
```

- `BLOCKED` → do not merge. Shallow clone: `git fetch --unshallow`. No common
  ancestor: stop and repair the history/clone instead of merging — see
  [`UPSTREAM-SYNC-RULES.md`](../UPSTREAM-SYNC-RULES.md).
- `CONFLICTS` → it prints the *only* list worth reading: files changed on both
  sides since the merge base. A 3-way conflict is a subset of it.
- `CLEAN` → nothing overlaps; merge normally.

**If the pre-flight says `BLOCKED` (or the conflict wall already happened), do
not merge at all — fix the clone/history and shrink the fork delta instead.**
The sync may only ever collide on the five whitelist files (`koboldcpp.py`,
`kcpp_agent.py`, `README.md`, `.gitignore`, `colab.ipynb`) because everything
else is additive (140 added files, no deletions);
[`UPSTREAM-SYNC-RULES.md`](../UPSTREAM-SYNC-RULES.md) is the binding rulebook
for merges and syncs.

If the sync has **already** run and the branch looks emptied out, do not reason
about it by hand: pin nothing, invent nothing, and run the post-mortem —
[`tools/sync_triage.py`](../tools/sync_triage.py) compares the branch against a
tag taken beforehand and prints `intact` / `partial` / `reset` plus the list of
paths that vanished. [`UPSTREAM-SYNC-RULES.md`](../UPSTREAM-SYNC-RULES.md) is
the sync rulebook, including the anchor-tag rollback
(`git push --force origin pre-sync-<date>:concedo`) and the triage cross-check
— paths upstream itself deleted are not losses and must not be restored.

Then merge, letting git follow the restructure's renames:

```bash
git -c merge.renameLimit=10000 merge upstream/concedo
```

Then, when the conflict list looks enormous:

```bash
git ls-files -u > /tmp/conflicts.txt
python3 tools/conflict_report.py /tmp/conflicts.txt --mine
```

That prints the stage counts, a by-area table, and only the paths that are
yours. On the report attached to this work (781 conflicted paths, **no stage-1
rows**) the answer is:

```
by area
  core upstream                      779
  agent / library                      1
  notebook (colab.ipynb)               1

needs a decision (non-core areas)
  both modified                      colab.ipynb
  both modified                      kcpp_agent.py
```

Our two packages do not exist upstream, so a *core* sync must never surface
`video-enhancer/` or `manga-picture-upscale/` paths. If one appears, something
was renamed on both sides — stop and look at it instead of resolving blindly.

`colab.ipynb` conflicts every time because we append cells while upstream edits
the launch cells. Resolution recipe:

1. take upstream's version of the launch/mobile cells verbatim;
2. keep the **Notebook settings** cell and the four optional slot cells
   (translator, redraw, video, manga) appended at the end;
3. leave `KOBOLDCPP_GIT_REF` as the single place a branch is named;
4. run `python3 tests/test_twin_sync.py` and `python3 tools/twin_sync.py check`.

`kcpp_agent.py` conflicts only when upstream touches the agent; it is shared
core code, so take upstream's changes and re-apply our hunks by hand.
