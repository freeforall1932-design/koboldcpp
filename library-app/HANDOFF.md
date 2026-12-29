# SESSION HANDOFF (historical) — the PR #4 era, kept for archaeology

> **Do not treat this file as current.** It was written when the sorter was a 4.9 k-line script on
> `arena/a9d15bb6-koboldcpp` (PR #4, base `a94c793`), before the review rounds, the package split,
> the two-endpoint split and the manifest. Its §2 "current state" table is wrong in almost every
> row: branch, PR number, test counts, file layout.
>
> **Current state:** [`WORKLIST.md`](WORKLIST.md) §S (suites, what is open), its leading
> "The plan now" section (the phases and their gates), and [`WORKLOG.md`](WORKLOG.md) (why each
> round happened). This file is still useful for one thing: the cross-repo history of PRs #1–#4 and
> the upstream-sync/collab-specific notes in §1b, which nothing else records.
>
> **One datum expired since:** the `Library Vision 8B (Library)` preset this file describes is now
> two presets, `Library Find 8B (Library)` (32k ctx) and `Library Sort 8B (Library)` (16k ctx) —
> same Q6_K weights + mmproj, one per job. The rerun recipe below still applies verbatim, with the
> old name replaced by either.

Handoff document for the koboldcpp fork + library-app project, as of PR #4.

---

## 1. What this project is

Cross-repo contract with **`freeforall1932-design/nh-dw-2.0`** — this fork supplies the
backend, nh-dw-2.0 supplies the UI. **Do NOT build a duplicate Chrome extension here**; the
production MV3 extension (`NHDW_Extension_v3.0.0/library.html`) lives in nh-dw-2.0 and
connects to the Colab `*.trycloudflare.com` URL via standard browser CORS — no manifest
`host_permissions` wildcards are wanted. Three things live on one branch:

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
   Beside it, **`sorter.py`** (same endpoint, same preset, same stdlib-only style) files a
   library instead of searching it: `sort mihon` reads a `.tachibk` backup, decides a Mihon
   **category** per entry (rules → metadata model → cover vision → default) and writes a new
   backup with categories added, memberships merged, output re-parsed/validated, plus optional
   `ComicInfo.xml` merges for Local Source folders; `sort media` classifies arbitrary pictures
   (subject / 2D-3D-real dimension / content incl. manga-page vs stock-chart vs UI screenshot /
   nsfw + tags) and copies them into `out/<bucket>/` with sidecars, sha256 dedupe and a
   resumable manifest. Rules JSON is the policy; the abliterated VLM is only the perception.
   See `library-app/README.md` for the full cross-repo data contract,
   `library-app/MODEL.md` for model choice & alternatives.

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

**Direction in one sentence:** index an offline manga library through nh-dw-2.0's exact
`.jsonl` schemas (thumbnail → vtags / color_layout / attributes / description sidecar), then
find lost titles from fuzzy memory ("English, wholesome + vanilla, white-haired kid in a
sundress", negative tag `full color`) by tag-filtering then batched vision-scanning remaining
thumbnails — UI stays in nh-dw-2.0 (the `manga-translator/` slots in item 3 provide the
translation + search fallback UIs).

### 1b. `colab.ipynb` maintenance contract — expect to re-align it after EVERY upstream sync

Upstream edits `colab.ipynb` repeatedly (model presets come and go — the Nov sync swapped
the music-model UI). Our fork carries **5 custom pieces** upstream doesn't know about.
**Update 2026-12-27:** the Dec sync to upstream `e44117d` did *not* touch `colab.ipynb`
(last touched upstream 2026-12-02) and merged with zero conflicts — see
`UPSTREAM-SYNC-RULES.md`. If a future sync does conflict here, keep upstream's new content
**and** re-apply/preserve these pieces: (`library-app/` itself can never conflict —
upstream doesn't have it.)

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
5. **Translator/Librarian slots cell** (added later, cell index 6) — optional 🌐 cell that
   downloads `manga-translator/webui.py` + `translate.py` to the VM, starts the **Translator**
   slot (port 5002, own tunnel, prints `🔗 TRANSLATOR slot` link) and — via the
   `AlsoStartLibrarian` param — the search-only **Librarian** slot (port 5005, own tunnel +
   "paste into nh-dw-2.0" link). Additive — run after KoboldCpp is up; does not touch cells
   0–5. See `../manga-translator/README.md`.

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

## 2. What landed in this pass

- `sorter.py` gained the **yes/no review loop** (`review` subcommand, `<bucket>/_ambiguous/`
  groups, `Needs review` Mihon category, `review-answers.jsonl`) and an **HTTP slot**
  (`serve`, port 5013, identity `LibrarySorter`) for nh-dw-2.0.
- `librarian.prepare_image()` is now the single image-preparation path shared with the sorter
  (448 px stays the indexer's policy, 1024 px the sorter's).
- `NHDW_WIRING.md` is the combined briefing for the **sorter slot (5013)** and the
  **upscaler slot (5012)** — one session wires both; `manga-picture-upscale/INTEGRATION.md`
  points at it.
- `manga-picture-upscale/` review fixed three defects (JSON body to `/api/upscale` now 400,
  no second response after headers, batch output-name collisions for same-stem inputs).

## 2. Current state (as of this handoff)

| Thing | Value |
|---|---|
| **Update 2026-12-27** | PRs #3–#8 all merged; `concedo` at `a891071` after a clean upstream sync to `e44117d` (642 commits, 0 conflicts). Sync/merge rules: `UPSTREAM-SYNC-RULES.md`. Rows below are the Dec-15 handoff state. |
| Working branch | `arena/a9d15bb6-koboldcpp` → **PR #4** (https://github.com/freeforall1932-design/koboldcpp/pull/4) — manga-translator + two-slot web UI; **based on post-#3 `concedo`** (`a94c793`, PR #3 merged Dec 15). |
| PR #3 branch (merged) | `arena/8ce23fba-koboldcpp` — librarian hardening session, **merged into `concedo` at `a94c793`**. Earlier PR branches (`arena/e3c891f5` #1, `arena/4ff7e0b2` #2) also merged. |
| Fork default branch | `concedo` at `a94c793` = PR #3 merge on top of the user's manual sync `37d258b` (upstream `bc74893`). All 5 custom colab.ipynb hooks intact (§1b integrity check re-run post-merge). |
| Upstream status | Synced through `0704171`/`bc74893` (Dec 5). Heavy syncs stay **manual** (user, GitHub "Sync fork"); expect a `colab.ipynb` conflict every time — follow §1b to re-align. Repo is shallow — fetch-by-SHA beyond the boundary fails; use targeted `git fetch --depth=N origin <branch>`. |
| Landed in PR #3 (`32e38af`…`cf8a172`) | Tasks 1–3 (colab hardening / librarian nhdw alignment / docs+tests), review pass (`cbd7332`: cell-5 api_key mask, per-item index errors, offline `--text-only`), ≤448 px context budget + `NHDW_HANDOFF.md` (`3242dfd`), `--rerank` stage 1.5 (`cf8a172`) — WORKLOG steps 1–15 (librarian sequence). |
| Feasibility MVP (`2959548`) | `.full.jsonl` rich catalog adapter (nh-dw-2.0 PR #60 contract — `detect_nhdw` prefers it, authors/genres/status/thumb_path), offline `find --author/--genre/--status` filters, `embed` → `<site>.vecs.jsonl` (L2-normalized `entry_blob`, resumable, `--force`), stage 1.2 `find --recall N` cosine top-K + `--image` describe→embed→recall (implies 60), guards for offline/missing-cache/dim-mismatch. Phase 2 (Qwen3-VL-Embedding-2B int8) explicitly deferred. |
| Cross-repo delivery (live both sides) | `NHDW_HANDOFF.md` filed as **nh-dw-2.0 issue #61** (`caf7023`); their **PR #60 merged to `main` at `77dfab1`** including `f3bc94f` *"Skip librarian \*.vecs.jsonl (Refs #61)"* — their main emits `.full.jsonl` + skips `.vecs.jsonl`; this branch consumes `.full.jsonl` + owns `.vecs.jsonl`. Issue #61 left open as the standing handoff reference. |
| Verification (librarian) | 46/46 offline tests pass (`python3 library-app/tests/test_librarian.py`, 0 skips with Pillow installed; the 7 Pillow-dependent tests skip cleanly otherwise). **Real-model run not done yet.** |
| Verification (manga-translator) | Committed offline suite `manga-translator/tests/test_webui.py` — 52 tests, all pass (mock vision + staff endpoints, slot refusals, CORS, token matrix, issue-#62 raw-JSON + multipart contract, whole-series, staff pass; Pillow-render tests skip cleanly without Pillow) — WORKLOG steps 13–18 + 19 (PR #4 sequence). It caught+fixed two `/api/library/thumb` bugs (basename collapse, missing URL-decode). Real-model run still pending (both halves). |
| nh-dw-2.0 contract | **Bilaterally confirmed** on issue #62 (Chromium agent, 1,063 tests passed): Translator 5002 = jobs, Librarian = search-only, CORS + optional token + /api/extra/version. No further backend change requested for that handoff. Remaining gate: first real Colab run (live tunnel + token E2E, both sides). |

## 3. How to get the diff / patches (multiple ways)

The web UI shows the diff on the PR page under the **"Files changed" tab**
(https://github.com/freeforall1932-design/koboldcpp/pull/3/files). Direct downloads:

```
https://github.com/freeforall1932-design/koboldcpp/pull/3.diff
https://github.com/freeforall1932-design/koboldcpp/pull/3.patch
https://github.com/freeforall1932-design/koboldcpp/compare/concedo...arena/8ce23fba-koboldcpp.diff
```

CLI: `gh pr diff 3 -R freeforall1932-design/koboldcpp > changes.diff`

Same for PR #4: `https://github.com/freeforall1932-design/koboldcpp/pull/4.diff` /
`.../pull/4.patch` / `gh pr diff 4`.

(PR #3's diff above is authoritative for the library-app half; PR #4's diff is authoritative
for `manga-translator/` + colab cell 6. The older `library-app/patches/` offline copies
were deleted after PR #1 merged (see WORKLOG) and covered the PR-#1-era commits only.)

## 4. CRITICAL: the sandbox resets itself

The Arena sandbox has **wiped this working copy back to the base commit several times**
mid-session — 4+ across branches, **twice on `arena/8ce23fba-koboldcpp`** (the Dec 9 reset hit
after `caf7023`; recovered the same way). The remote always holds the truth. Recovery:

```bash
git fetch origin arena/8ce23fba-koboldcpp
git diff FETCH_HEAD --stat     # working tree vs the remote truth (inspect BEFORE resetting)
git reset FETCH_HEAD           # moves the branch to the remote tip, keeps your working tree
git status                     # verify only expected files differ, then commit + push
```

Use `git reset --hard FETCH_HEAD` only when you have NO local edits worth keeping (it
discards them). Everything pushed to the arena branch is permanent; only the local sandbox
is volatile. Commit + push early, push often.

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
