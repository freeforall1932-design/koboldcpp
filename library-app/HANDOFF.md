# SESSION HANDOFF — read this first

Handoff document for the koboldcpp fork + library-app project. If you (or a fresh agent session)
are picking this up, everything important is here.

---

## 1. What this project is

Cross-repo contract with **`freeforall1932-design/nh-dw-2.0`** — this fork supplies the
backend, nh-dw-2.0 supplies the UI. **Do NOT build a duplicate Chrome extension here**; the
production MV3 extension (`NHDW_Extension_v3.0.0/library.html`) lives in nh-dw-2.0 and
connects to the Colab `*.trycloudflare.com` URL via standard browser CORS — no manifest
`host_permissions` wildcards are wanted. Two things live on one branch:

1. **`colab.ipynb` (repo root)** — the official KoboldCpp Colab notebook, kept in sync with
   upstream `lostruins/koboldcpp@concedo`, plus the hardened-launch modifications:
   - **Endpoint auto-capture**: the launch cell streams output through Python, grabs the public
     trycloudflare/localtunnel URL the moment it appears, prints a copy-paste
     `🔗 PUBLIC ENDPOINT URL` banner + a machine-readable `KCPP_ENDPOINT_JSON:` line, and writes
     `/content/koboldcpp_endpoint.json` (url, api routes, status `starting→ready→stopped`) and
     `/content/koboldcpp_public_url.txt`.
   - **Readiness poller (Task 1)**: after tunnel-URL capture, a daemon polls
     `http://127.0.0.1:5001/api/extra/version` until `llm` is truthy → flips
     `endpoint_status` to `ready`, records capability booleans (vision/embeddings/jinja/
     protected) + `api_key` in the endpoint JSON, and reprints a masked
     `KCPP_ENDPOINT_JSON:` line (raw ApiPassword never hits public stdout — `***`).
   - **`CoLoadEmbeddings=True` param** (default on, decoupled from the manual-override
     checkbox tuple): co-loads `snowflake-arctic-embed-s-Q4_0.gguf` (~33 MB) with ANY
     Template preset instead of triggering the override that skips LLM+mmproj.
   - **`--jinja`** on preset launches; optional **`ApiPassword`** string param → `--password`.
   - **`Library Vision 8B (Library)` preset** (second in the dropdown, `Gemma4 E4B
     Uncensored (General)` stays first/default): loads ONLY an abliterated (refusal-removed)
     Qwen3-VL-8B GGUF + its vision mmproj — no image-gen/music/TTS models — ctx 32768.

2. **`library-app/`** — the headless half of the contract: a zero-dependency Python batch
   sidecar (`librarian.py`) that reads nh-dw-2.0's `INDEX_SCHEMA=1` catalogs + `thumbs/` +
   optional `samples/*.pack` and writes the additive visual sidecar
   `library/visual-tags/<site>.jsonl` (stage-then-promote), plus lost-title `find` with
   `--exclude-tags` / batched ≤448px SSE scoring. Vision only, NEVER OCR.
   See `library-app/README.md` for the full cross-repo data contract,
   `library-app/MODEL.md` for model choice & alternatives.

**Direction in one sentence:** index an offline manga library through nh-dw-2.0's exact
`.jsonl` schemas (thumbnail → vtags / color_layout / attributes / description sidecar), then
find lost titles from fuzzy memory ("English, wholesome + vanilla, white-haired kid in a
sundress", negative tag `full color`) by tag-filtering then batched vision-scanning remaining
thumbnails — UI stays in nh-dw-2.0.

### 1b. `colab.ipynb` maintenance contract — expect to re-align it after EVERY upstream sync

Upstream edits `colab.ipynb` **constantly** (model presets come and go — proven twice already:
the Nov sync swapped the music-model UI, the pending Dec sync touches the notebook again).
Our fork carries **4 custom pieces** upstream doesn't know about, so every Sync fork will
conflict in exactly this file (`library-app/` can never conflict — upstream doesn't have it).
On conflict, keep upstream's new content **and** re-apply/preserve these pieces:

1. **Preset dropdown entry** `Library Vision 8B (Library)` — appears in TWO places: the
   `Template = ... # @param [...]` list (second entry; `Gemma4 E4B Uncensored (General)` is
   first/default), and the matching
   `if Template == "Library Vision 8B (Library)":` preset branch (Model URL + CustomMmproj URL
   + `CustomCtxSize = "32768"`). URLs live in `library-app/MODEL.md` too.
2. **The launch block** — replaces upstream's raw `!./koboldcpp_linux …` line. Starts with
   `# --- Launch KoboldCpp and auto-capture the PUBLIC endpoint URL for app integration ---`;
   contains the URL-capture loop (trycloudflare/localtunnel regexes), the 🔗 banner, the
   `KCPP_ENDPOINT_JSON:` line, the `/content/koboldcpp_endpoint.json` /
   `/content/koboldcpp_public_url.txt` / `/content/kcpp_launch.log` writes, plus the Task-1
   hardening: readiness poller (`_poll_local_ready` → `_apply_ready` → endpoint-file rewrite +
   capability pills + masked reprint), `CoLoadEmbeddings` param (excluded from the
   manual-override tuple), `--jinja` on Customized launches, `ApiPassword` → `--password`
   with stdout masked.
3. **Integration doc cell** — markdown cell starting `## 🔗 Connect your Library app /
   nh-dw-2.0 (integration notes)` (cell index 4, after upstream's 4 cells).
4. **Health-check cell** — code cell titled `Show current endpoint / health check` (cell index 5;
   prints capability pills + auth note).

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
assert 'CoLoadEmbeddings' in s and 'ApiPassword' in s, "Task-1 params missing"
assert '--jinja' in s, "--jinja missing"
assert 'Gemma4 E4B Uncensored (General)" # @param' in s, "Gemma4 must stay first/default"
assert len(nb['cells']) >= 6 and 'Show current endpoint' in ''.join(nb['cells'][5]['source'])
py = '\n'.join(l for l in s.splitlines() if not l.lstrip().startswith(('!','%')))
compile(py, 'c3', 'exec')
print('colab.ipynb custom pieces intact')
EOF
```

## 2. Current state (as of this handoff)

| Thing | Value |
|---|---|
| Working branch | `arena/8ce23fba-koboldcpp` (branched from `91c5c0e8`). Earlier PR branches (`arena/e3c891f5`, `arena/4ff7e0b2`) are merged/closed. |
| Fork default branch | `concedo` at `91c5c0e8` = **upstream sync complete**: `LostRuins:concedo` `0704171` merged cleanly at `91c5c0e8` with **all 4 custom colab.ipynb hooks intact** (verified via the §1b integrity check). |
| Upstream status | Synced through `0704171` (Dec 5). No pending manual Sync fork. Repo is shallow (`91c5c0e` is the shallow boundary) — fetch-by-SHA beyond it fails; use `git cat-file -p` on known commits instead. |
| Task 1 (colab hardening) | DONE, uncommitted: cell 3 readiness poller + capability JSON + `CoLoadEmbeddings` + `--jinja` + `ApiPassword`; cell 4 = nh-dw-2.0 integration notes; cell 5 = health check with capability pills. Integrity check passes. |
| Task 2 (librarian) | DONE, uncommitted: `librarian.py` rewritten for nh-dw-2.0 schemas (nhdw auto-detect, sidecar stage-then-promote, RGB pre-check, SSE `stream:true` chat, `--exclude-tags`, `--batch 4` ≤448px find, `--api-key`/`--mode`/`--site`/`--limit`). |
| Task 3 (docs + tests) | DONE (pushed): README/WORKLIST/HANDOFF/WORKLOG updated to the cross-repo contract (old "Chrome extension scaffold" P1 removed); `library-app/tests/test_librarian.py` = 33 offline tests (mock SSE server + version probe + sidecar resume/staging + bad-JSON resilience + offline text-only), all green — suite now at 46 after the Feasibility MVP below. A post-push review pass fixed cell-5 raw-`api_key` printing, nhdw per-item error isolation, and offline `find --text-only`. |
| Feasibility MVP | DONE, pushed: `.full.jsonl` rich catalog adapter (nh-dw-2.0 PR #60 contract — `detect_nhdw` prefers it, authors/genres/status/thumb_path), offline `find --author/--genre/--status` filters, `embed` → `<site>.vecs.jsonl` (L2-normalized `entry_blob`, resumable, `--force`), stage 1.2 `find --recall N` cosine top-K + `--image` describe→embed→recall (implies 60), guards for offline/missing-cache/dim-mismatch. Phase 2 (Qwen3-VL-Embedding-2B int8) explicitly deferred. |
| Verification | 46/46 offline tests pass (`python3 library-app/tests/test_librarian.py`, 0 skips with Pillow installed; the 7 Pillow-dependent tests skip cleanly otherwise). **Real-model run not done yet.** |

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
| `colab.ipynb` | notebook: cell 3 = form + hardened launch/capture (readiness poller, CoLoadEmbeddings, ApiPassword, --jinja), cell 4 = nh-dw-2.0 integration docs, cell 5 = endpoint health check |
| `library-app/librarian.py` | CLI: `index` / `find` / `embed` / `tags` / `describe` / `chat`. Stdlib only (Pillow optional). Reads `INDEX_SCHEMA=1` catalogs (+ `.full.jsonl` rich companion, preferred) + thumbs + `.pack`s; writes `visual-tags` sidecars and `.vecs.jsonl` caches stage-then-promote; SSE `stream:true` everywhere; hybrid find = offline filters → optional `--recall`/`--image` cosine → `--rerank` → vision. |
| `library-app/tests/test_librarian.py` | 46 offline tests: mock KoboldCpp (`/api/extra/version` + SSE chat + `/v1/embeddings`), catalog/full-catalog/pack/thumb fixtures, sidecar staging + crash resume, RGB helper, exclude/batch find, auth resolution, bad-JSON resilience, offline text-only find, rich filters, embed cache/resume, recall ordering, image-query funnel. |
| `library-app/MODEL.md` | why abliterated Qwen3-VL-8B v2 (+mmproj); alternatives; VRAM math |
| `library-app/README.md` | cross-repo data contract (paths/schemas/rules), quickstart, layouts, tests |
| `library-app/NHDW_HANDOFF.md` | handoff to nh-dw-2.0: model menu + context/VRAM budget contract |
| `library-app/config.example.json` | copy → `config.json`, set `library_dir` (nh-dw data root or legacy folder) |

Endpoint resolution in `librarian.py`: `--url` (before or after subcommand) → `$KCPP_URL` →
`./koboldcpp_endpoint.json` → script-dir file (URL **and** `api_key` are picked up from the
file even when `--url` is passed; auth precedence `--api-key` > `$KCPP_API_KEY` > file).
Pasted URLs with trailing `/api` or `/v1` are tolerated. `tags` works offline.

## 6. How to run (quickstart)

1. Colab: open `colab.ipynb` → GPU runtime → template (default `Gemma4 E4B Uncensored
   (General)`, or `Library Vision 8B (Library)` for indexing) → optional `ApiPassword`,
   `CoLoadEmbeddings` on → run launch cell → wait for 🔗 banner / `status: ready` (the
   poller only flips it after `/api/extra/version` reports `llm`; the reprint shows
   capability pills and a masked `KCPP_ENDPOINT_JSON:`).
2. Local: download `/content/koboldcpp_endpoint.json` from the Colab Files panel next to
   `librarian.py` (or copy the URL). It carries `url` + `api_key` for Bearer auth.
3. `cp config.example.json config.json` → set `library_dir` to the nh-dw-2.0 data root
   (the folder containing `library/`, `thumbs/`, `samples/`).
4. `python3 librarian.py index` (fills `library/visual-tags/<site>.jsonl`) →
   `python3 librarian.py tags` →
   `python3 librarian.py find --tags "wholesome,vanilla" --exclude-tags "full color" --memory "..." --scan 100`.
5. Tests any time: `python3 library-app/tests/test_librarian.py` (offline, no model).

## 7. Open questions / risks

- **Real model unverified**: JSON discipline, mmproj loading in KoboldCpp, T4 VRAM fit,
  `CoLoadEmbeddings` co-load, readiness-poller behavior on a live tunnel — all paper-verified
  only. `index` promotes per-site sidecars and resumes by key, so a rough first run is safe.
- **Sample `.pack` format is plan-only**: nh-dw-2.0's Phase 8 writer hasn't landed (no
  `samplePack.ts` in the tree); `pack_slice` parses both header shapes seen in the plan but
  must be reconciled against the real writer when it ships.
- Abliterated models can hallucinate attributes on small thumbnails (see MODEL.md caveats) —
  the RGB pre-check exists precisely to keep `color_layout` honest.
- The Colab endpoint is public unless `ApiPassword` is set — anyone with the URL can use your
  GPU/model. Treat the URL (and password) as secrets; Colab VMs wipe on shutdown anyway.
- Tunnel URL changes every Colab session — apps must read it fresh each run.

## 8. Where to continue

Read `WORKLIST.md` (prioritized remaining tasks + review checklist) and `WORKLOG.md`
(what happened, when, in which commit).
