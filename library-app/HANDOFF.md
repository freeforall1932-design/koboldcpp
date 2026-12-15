# SESSION HANDOFF — read this first

Handoff document for the koboldcpp fork + library-app project. If you (or a fresh agent session)
are picking this up, everything important is here.

---

## 1. What this project is

Three things live on one branch:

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

3. **`manga-translator/`** — sibling batch tool ("go in, go out"): images + PDFs in, translations
   out as **image batch / PDF** (page + translation panel) plus txt/json (JA/KO/ZH → any target,
   NSFW-tolerant). Reuses the SAME Colab preset — no extra notebook setup. Ships a web UI
   (`webui.py`) with **two slots, two URLs, strictly separated**:
   - **Librarian** (`--librarian`): **SEARCH ONLY** — browse/find items by thumbnail+tags
     (refuses all translation endpoints). **This URL is what gets pasted into the user's
     [nh-dw-2.0](https://github.com/freeforall1932-design/nh-dw-2.0) extension/app.**
   - **Translator** (default): **the translation job** — separate URL; uploads via Studio, or
     whole-series translation picked from the library (scope cover|full, cap 400 pages/item),
     writes sidecars + index updates.
   No batch-zip — outputs download per file. API surface for both slots documented in
   `manga-translator/README.md`. See its README + MODEL.md.

**Direction in one sentence:** index an offline manga library (thumbnail → description,
attributes, auto-tags, nsfw level into `index.json`), then find lost titles from fuzzy memory
("English, wholesome + vanilla, white-haired kid in a sundress") by tag-filtering then
vision-scanning remaining thumbnails one by one. Later: chrome extension/app UI + chat.

### 1b. `colab.ipynb` maintenance contract — expect to re-align it after EVERY upstream sync

Upstream edits `colab.ipynb` **constantly** (model presets come and go — proven twice already:
the Nov sync swapped the music-model UI, the pending Dec sync touches the notebook again).
Our fork carries **4 custom pieces** upstream doesn't know about, so every Sync fork will
conflict in exactly this file (`library-app/` can never conflict — upstream doesn't have it).
On conflict, keep upstream's new content **and** re-apply/preserve these pieces:

1. **Preset dropdown entry** `Library Vision 8B (Library)` — appears in TWO places: the
   `Template = ... # @param [...]` list, and the matching
   `if Template == "Library Vision 8B (Library)":` preset branch (Model URL + CustomMmproj URL
   + `CustomCtxSize = "32768"`). URLs live in `library-app/MODEL.md` too.
2. **The launch block** — replaces upstream's raw `!./koboldcpp_linux …` line. Starts with
   `# --- Launch KoboldCpp and auto-capture the PUBLIC endpoint URL for app integration ---`;
   contains the URL-capture loop (trycloudflare/localtunnel regexes), the 🔗 banner, the
   `KCPP_ENDPOINT_JSON:` line, and the `/content/koboldcpp_endpoint.json` /
   `/content/koboldcpp_public_url.txt` / `/content/kcpp_launch.log` writes.
3. **Integration doc cell** — markdown cell starting `## 🔗 Connect your Library app / Chrome
   extension (integration notes)` (cell index 4, after upstream's 4 cells).
4. **Health-check cell** — code cell titled `Show current endpoint / health check` (cell index 5).
5. **Translator Web UI cell** (added later, cell index 6) — optional 🌐 cell that downloads
   `manga-translator/webui.py` + `translate.py` to the VM, serves the go-in/go-out translation UI
   on port 5002, tunnels it, and prints a **`🔗 TRANSLATOR WEB UI`** link. Additive — run after
   KoboldCpp is up; does not touch cells 0–5. See `../manga-translator/README.md`.

Authoritative copy of our customized notebook if ever lost: **PR #1 history** —
`https://github.com/freeforall1932-design/koboldcpp/pull/1.patch` (or the `colab.ipynb` blob in
merge commit `48696c6`).

**Per-session alignment (separate from per-sync):** pick the template that matches the run's
purpose (`Library Vision 8B (Library)` for indexing; other presets for general chat/image);
the tunnel URL rotates every Colab session (apps must read it fresh); and if a preset fails to
download, verify its HuggingFace URLs still resolve — repos get renamed/deleted (see MODEL.md).

10-second post-sync integrity check:

```bash
python3 - <<'EOF'
import json
nb = json.load(open('colab.ipynb'))
s = ''.join(nb['cells'][3]['source'])
assert s.count('Library Vision 8B (Library)') == 2, "preset entry missing"
assert 'KCPP_ENDPOINT_JSON' in s, "launch capture block missing"
assert len(nb['cells']) >= 6 and 'Show current endpoint' in ''.join(nb['cells'][5]['source'])
py = '\n'.join(l for l in s.splitlines() if not l.lstrip().startswith(('!','%')))
compile(py, 'c3', 'exec')
print('colab.ipynb custom pieces intact')
EOF
```

## 2. Current state (as of this handoff)

| Thing | Value |
|---|---|
| Working branch | PR #2 branch: `arena/4ff7e0b2-koboldcpp` (docs updates, branched from merge commit `48696c6`). PR #1 branch `arena/e3c891f5-koboldcpp` is closed/merged. |
| Fork default branch | `concedo` at `48696c6` = upstream `69dedbe` + all 5 project commits |
| Upstream status | upstream `lostruins/koboldcpp@concedo` moved to `0704171` (Dec 5) — **455 commits ahead** of our sync point `69dedbe`, incl. `colab.ipynb` edits. **Manual sync via GitHub "Sync fork" pending** (user handles it right after PR #2 merges); expect a possible conflict in `colab.ipynb` only — follow §1b to re-align. |
| Verification | `librarian.py` tested end-to-end against a mock KoboldCpp HTTP server. **Real-model run not done yet.** |
| nh-dw-2.0 contract | **Bilaterally confirmed** on issue #62 (Chromium agent, 1,063 tests passed): Translator 5002 = jobs, Librarian = search-only, CORS + optional token + /api/extra/version. No further backend change requested for that handoff. Remaining gate: first real Colab run (live tunnel + token E2E, both sides). |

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
