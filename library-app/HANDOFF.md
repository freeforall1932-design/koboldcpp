# SESSION HANDOFF — read this first

Handoff document for the koboldcpp fork + library-app project. If you (or a fresh agent session)
are picking this up, everything important is here.

---

## 1. What this project is

Two things live on one branch:

1. **`colab.ipynb` (repo root)** — the official KoboldCpp Colab notebook, kept in sync with
   upstream `lostruins/koboldcpp@concedo`, plus two modifications:
   - **Endpoint auto-capture**: the launch cell streams output through Python, grabs the public
     trycloudflare/localtunnel URL the moment it appears, prints a copy-paste
     `🔗 PUBLIC ENDPOINT URL` banner + a machine-readable `KCPP_ENDPOINT_JSON:` line, and writes
     `/content/koboldcpp_endpoint.json` (url, api routes, status `starting→ready→stopped`) and
     `/content/koboldcpp_public_url.txt`.
   - **`Library Vision 8B (Library)` preset**: loads ONLY an abliterated (refusal-removed)
     Qwen3-VL-8B GGUF + its vision mmproj — no image-gen/music/TTS models — ctx 32768.

2. **`library-app/`** — the seed of the user's *other* repo: a manga-library indexer / lost-title
   finder that uses the Colab endpoint. Vision-based (looks at thumbnails, NOT OCR).
   See `library-app/README.md` for usage, `library-app/MODEL.md` for model choice & alternatives.

**Direction in one sentence:** index an offline manga library (thumbnail → description,
attributes, auto-tags, nsfw level into `index.json`), then find lost titles from fuzzy memory
("English, wholesome + vanilla, white-haired kid in a sundress") by tag-filtering then
vision-scanning remaining thumbnails one by one. Later: chrome extension/app UI + chat.

## 2. Current state (as of this handoff)

| Thing | Value |
|---|---|
| Working branch | `arena/e3c891f5-koboldcpp` (session branch — do all work here) |
| Base upstream | `lostruins/koboldcpp@concedo` at `69dedbe` — fork `concedo` is **identical** to it (0/0) |
| Commits on branch | see `git log --oneline f41f621..HEAD` (7ad92f3 → 5ee924e → 66c1e6f → 83f0d88 → docs commit) |
| Pull request | **PR #1 — MERGED** into `concedo` as merge commit `48696c6` (2026-12-05 22:03 UTC) |
| Upstream status | upstream `lostruins/koboldcpp@concedo` moved to `0704171` (Dec 5) — **455 commits ahead** of our sync point `69dedbe`, incl. `colab.ipynb` edits. **Manual sync via GitHub "Sync fork" pending** (user handles it); expect a possible conflict in `colab.ipynb` only — `library-app/` cannot conflict (folder doesn't exist upstream). |
| Verification | `librarian.py` tested end-to-end against a mock KoboldCpp HTTP server. **Real-model run not done yet.** |

## 3. How to get the diff / patches (multiple ways)

The web UI shows the diff on the PR page under the **"Files changed" tab**
(https://github.com/freeforall1932-design/koboldcpp/pull/1/files). Direct downloads:

```
https://github.com/freeforall1932-design/koboldcpp/pull/1.diff
https://github.com/freeforall1932-design/koboldcpp/pull/1.patch
https://github.com/freeforall1932-design/koboldcpp/compare/concedo...arena/e3c891f5-koboldcpp.diff
```

CLI: `gh pr diff 1 -R freeforall1932-design/koboldcpp > changes.diff`

Offline copies are committed in **`library-app/patches/`** (covers the 4 project commits on top of
the upstream sync `69dedbe`; the sync itself is plain upstream `concedo` content — re-fetchable):
- `0001…0004-*.patch` — one `git format-patch` file per commit (apply with `git am *.patch`)
- `full-changes.diff` — single combined diff of all project changes vs `69dedbe`
  (apply with `git apply full-changes.diff`)

## 4. CRITICAL: the sandbox resets itself

The Arena sandbox has **wiped and reverted this working copy to base commit `f41f621` three
times** mid-session (fresh checkout). If files look missing:

```bash
git fetch origin arena/e3c891f5-koboldcpp
git reset --hard origin/arena/e3c891f5-koboldcpp   # only if you have no local edits!
```

Everything pushed to `origin/arena/e3c891f5-koboldcpp` is permanent; only the local sandbox is
volatile. Commit + push early, push often.

## 5. Key files

| File | Purpose |
|---|---|
| `colab.ipynb` | notebook: cell 3 = form + launch/capture, cell 4 = integration docs, cell 5 = endpoint health check |
| `library-app/librarian.py` | CLI: `index` / `find` / `tags` / `describe` / `chat`. Stdlib only, no pip. |
| `library-app/MODEL.md` | why abliterated Qwen3-VL-8B v2 (+mmproj); alternatives; VRAM math |
| `library-app/README.md` | library layouts, index.json schema, quickstart, roadmap |
| `library-app/config.example.json` | copy → `config.json`, set `library_dir` |
| `library-app/patches/` | offline patch bundle (see §3) |

Endpoint resolution in `librarian.py`: `--url` (before or after subcommand) → `$KCPP_URL` →
`./koboldcpp_endpoint.json` → script-dir file. Pasted URLs with trailing `/api` or `/v1` are
tolerated. `tags` works offline.

## 6. How to run (quickstart)

1. Colab: open `colab.ipynb` → GPU runtime → template **`Library Vision 8B (Library)`** → run
   launch cell → wait for 🔗 banner / `status: ready`.
2. Local: download `/content/koboldcpp_endpoint.json` from the Colab Files panel next to
   `librarian.py` (or copy the URL).
3. `cp config.example.json config.json` → set `library_dir`.
4. `python3 librarian.py index` → `python3 librarian.py tags` →
   `python3 librarian.py find --tags "wholesome,vanilla" --memory "..." --scan 100`.

## 7. Open questions / risks

- **Real model unverified**: JSON discipline, mmproj loading in KoboldCpp, T4 VRAM fit — all
  paper-verified only. `index` saves per-item errors and resumes, so a rough first run is safe.
- Abliterated models can hallucinate attributes on small thumbnails (see MODEL.md caveats).
- The Colab endpoint is public and unauthenticated — anyone with the URL can use your GPU/model.
  Treat the URL as a secret; Colab VMs wipe on shutdown anyway.
- Tunnel URL changes every Colab session — apps must read it fresh each run.

## 8. Where to continue

Read `WORKLIST.md` (prioritized remaining tasks + review checklist) and `WORKLOG.md`
(what happened, when, in which commit).
