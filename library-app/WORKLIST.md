# WORKLIST — remaining tasks, review checklist, known limitations

## A. Remaining tasks (priority order)

### P0 — make it real
- [ ] **First real Colab run** of the hardened launch cell (Task 1). Confirm:
  - mmproj + GGUF load without errors in KoboldCpp (arch `qwen3vl` support in the release build)
  - fits a free T4 (Q6_K 6.7 GB + mmproj 0.75 GB + 32k ctx KV ≈ 4.8 GB ≈ ~12.5/15 GB)
  - `🔗 PUBLIC ENDPOINT URL` banner appears **and** the readiness poller flips
    `endpoint_status` → `ready` (local `/api/extra/version` reports `llm`), the
    `KCPP_ENDPOINT_JSON:` reprint shows capability pills, `api_key` masked as `***`
  - `CoLoadEmbeddings=True` actually co-loads `snowflake-arctic-embed-s-Q4_0.gguf` (~33 MB)
    with the chosen Template **without** triggering the manual-override path that skips
    LLM+mmproj; `--jinja` appears on preset launches; `ApiPassword` reaches the server as
    `--password` while stdout stays masked
- [ ] **Prompt tuning against the real model**: send one ecchi + one safe thumbnail through
  `librarian.py describe`; check JSON strictness, `nsfw_level` realism, refusal behavior. If the
  model wraps JSON in chatter, tighten `extract_json` input or lower temperature in config.
- [ ] **Index a real slice**: point `config.json` at the actual nh-dw-2.0 data root, run
  `index --limit 20` first; verify attributes/tags/`color_layout` quality (with the RGB
  pre-check hint) before a full run (thousands of vision calls are slow on T4).

### P1 — cross-repo integration with nh-dw-2.0 (replaces the old "build a Chrome extension" item)
**Contract decision: do NOT build a duplicate extension in this repo.** The production MV3
extension lives in `freeforall1932-design/nh-dw-2.0` (`NHDW_Extension_v3.0.0/library.html`);
it connects to the Colab `*.trycloudflare.com` URL via standard browser CORS — no manifest
`host_permissions` wildcards wanted. This repo's shape is strictly: (a) hardened Colab
VLM+Embeddings backend (`colab.ipynb`) + (b) zero-dependency headless Python batch sidecar
(`librarian.py`) reading/writing nh-dw-2.0's exact `.jsonl` schemas. See README
"Cross-repo data contract".

- [ ] **First interop run against a real nh-dw-2.0 data root**: catalog (`INDEX_SCHEMA=1`)
  + `thumbs/` present, `index` fills `library/visual-tags/<site>.jsonl`, then confirm
  `library.html` accepts the sidecar (key `<site>:<id>`, contract fields first).
- [ ] **`.pack` reader validation** once nh-dw-2.0 Phase 8 lands its writer (sample packs are
  plan-only today; `pack_slice` accepts `pages[]` and parallel-array 128-byte headers —
  reconcile against the real layout, including shard directories).
- [ ] **Bearer auth interop**: Colab `ApiPassword` → endpoint JSON `api_key` → librarian
  `--api-key` / `$KCPP_URL` file pickup; verify `library.html` paste-accepts the bare URL or
  the full `KCPP_ENDPOINT_JSON:` line with the masked/unmasked variants straight.
- [ ] **Batch parity check**: librarian `--batch 4` ≤448 px JPEG SSE calls vs the extension's
  OffscreenCanvas batches — same scoring prompt semantics (`FIND_BATCH_PROMPT` array reply).
- [ ] **Deliver `NHDW_HANDOFF.md` to nh-dw-2.0** (model menu + context/VRAM budget contract,
  drafted in this repo) — file it as an issue/PR in that repo when the user gives the word.
- [ ] **`/v1/embeddings`**: `CoLoadEmbeddings` now loads the embed model by default — wire
  index-once / search-by-meaning in librarian (was P2, unblocked by Task 1b).

### P2 — quality & depth
- [x] **Bounded metadata rerank** (`find --rerank N`): model reasons over top-N titles+tags in
  ≤200-item text-only windows before the vision scan — how large libraries scale without ever
  exceeding the context (done, 2 regression tests).
- [ ] **Better matching**: in `find`, consider a second pass with `--think` only on candidates
  scoring ≥ threshold, and image-diff against user-supplied reference thumbnail.
- [ ] **Incremental indexing UX**: `--retry-errors` flag (resume is automatic via sidecar
  keys; `--limit`/`--force`/`--site` already exist).
- [ ] **nsfw_level calibration**: decide what counts as `ecchi` vs `explicit` for the user's
  taste; encode in INDEX_PROMPT.
- [ ] **Delta-file awareness**: nh-dw-2.0 can emit `meta.delta=true` catalogs — the reader
  accepts them today (rows = NEW-or-CHANGED), but a merge/dedupe policy for re-indexed
  galleries may be worth adding.

### P3 — housekeeping
- [ ] Decide whether `library-app/` graduates to its own GitHub repo (keep patch-bundle pattern
  for handoffs when it does).
- [ ] Pin HF model URLs to a commit hash (repos can be deleted/renamed; MODEL.md lists them).

## B. What to review (before trusting the automation)

1. **`colab.ipynb` cell 3 launch block** (the big one): the subprocess streaming loop — confirm on
   real Colab that buffering behaves (lines appear live), and that Ctrl-C / restart is clean.
   The captured-URL regexes: `trycloudflare.com` + `loca.lt`. Then the Task-1 additions:
   readiness poller (`_poll_local_ready` → `_apply_ready` → endpoint-file rewrite + masked
   `KCPP_ENDPOINT_JSON:` reprint), `CoLoadEmbeddings` exclusion from the manual-override tuple,
   `--jinja` on Customized launches, `ApiPassword` → `--password` (stdout masked).
2. **`librarian.py` focus spots**: `resolve_layout`/`detect_nhdw` (data-root derivation when
   `library_dir` points at `<root>/library`), `cmd_index_nhdw` stage-then-promote loop
   (`finally` promote, periodic every 10), `rgb_color_layout` thresholds (0.10 / 0.04) and
   "local measurement wins" override, `chat_call` SSE accumulation + non-stream fallback,
   `find` stage-1 `--exclude-tags` + RGB exclusion pass vs stage-2 `--batch` loop,
   `resolve_endpoint` (suffix stripping `/api`, `/v1`; endpoint-file `api_key` pickup).
3. **`MODEL.md` model choice**: confirm `prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF`
   still exists and files are named as listed; consider alternatives if v2 artifacts look bad.
4. **Security/privacy**: endpoint reachable by anyone holding the URL — `ApiPassword` now
   exists (cell 3 param) and librarian sends Bearer; keep the password out of stdout (masked
   `***` in the reprint, real token only in `/content/koboldcpp_endpoint.json`). NSFW persona
   baked into prompts — fine for private use, do not expose publicly; sidecar/`index.json`
   contain explicit descriptions — they're gitignored, keep them that way.
5. **Costs/limits**: Colab session limits, captcha deaths, tunnel URL rotation — README + HANDOFF
   cover them; SSE defeats the 100 s 524 but a dead tunnel still needs a graceful "endpoint
   died mid-run" story (sidecar promotes partial progress; index resumes by key).

## C. Known limitations (accepted for now)

- Vision scanning is sequential (1 request per batch; `--batch 4` helps but a 500-title
  tag-filtered scan will take a while on T4). Mitigations exist: `--scan` cap, `--text-only`
  preview, tag prefilter, `--exclude-tags`.
- `find` quality depends on remembered description being *visual* (hair/clothing/setting), not
  plot text — the prompt asks for visual details; help text nudges the user.
- No OCR/text matching: covers with distinctive title text won't be text-searched (by design —
  vision only).
- Sample `.pack` reading is speculative until nh-dw-2.0 Phase 8 lands (tolerant header parser,
  both known shapes; no writer exists yet to test against).
- `chat` REPL sends no index context yet (the extension's chat panel owns that UX today).
- `rgb_color_layout` needs Pillow; without it the model's `color_layout` guess stands alone.
