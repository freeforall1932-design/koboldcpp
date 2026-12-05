# WORKLIST — remaining tasks, review checklist, known limitations

## A. Remaining tasks (priority order)

### P0 — make it real
- [ ] **First real Colab run** of the `Library Vision 8B (Library)` preset. Confirm:
  - mmproj + GGUF load without errors in KoboldCpp (arch `qwen3vl` support in the release build)
  - fits a free T4 (Q6_K 6.7 GB + mmproj 0.75 GB + 32k ctx KV ≈ 4.8 GB ≈ ~12.5/15 GB)
  - `🔗 PUBLIC ENDPOINT URL` banner appears and `/content/koboldcpp_endpoint.json` has `status: ready`
- [ ] **Prompt tuning against the real model**: send one ecchi + one safe thumbnail through
  `librarian.py describe`; check JSON strictness, `nsfw_level` realism, refusal behavior. If the
  model wraps JSON in chatter, tighten `extract_json` input or lower temperature in config.
- [ ] **Index a real slice**: point `config.json` at the actual library, run `index` on ~20 titles
  first; verify attributes/tags quality before full run (thousands of vision calls are slow on T4).

### P1 — app surface
- [ ] **Local index browser**: single-file stdlib HTTP server (e.g. `librarian.py serve` or
  `library_server.py`) serving `index.json` + thumbnails with a filter/search UI. This is the
  fastest way to browse results before any extension exists. Can also run *on Colab* via
  `google.colab.output` / served through the same tunnel if local files aren't available.
- [ ] **Chrome extension scaffold (MV3)**:
  - settings page: paste endpoint URL (or fetch `koboldcpp_endpoint.json`), test with `/api/extra/version`
  - manifest host permissions: `"https://*.trycloudflare.com/*"`, `"https://*.loca.lt/*"`
  - index browser view: grid of thumbnails + title + tags + nsfw badge, tag multi-select filter
  - detail view: description, attributes, sample pages, "chat about this"
  - lost-title search box: tags → `find`-equivalent flow calling `/v1/chat/completions` per candidate
- [ ] **Chat panel** feeding `index.json` excerpts as system context (the "librarian chat").

### P2 — quality & depth
- [ ] **Embeddings semantic search** (`/v1/embeddings`): deliberate NOT built yet — would need
  another model loaded; revisit after P0/P1. Index descriptions once, search by meaning.
- [ ] **Better matching**: in `find`, consider a second pass with `--think` only on candidates
  scoring ≥ threshold, and image-diff against user-supplied reference thumbnail.
- [ ] **Incremental indexing UX**: `--new-only` flag (currently automatic), `--retry-errors` flag.
- [ ] **nsfw_level calibration**: decide what counts as `ecchi` vs `explicit` for the user's taste;
  encode in INDEX_PROMPT.

### P3 — housekeeping
- [ ] Decide whether `library-app/` graduates to its own GitHub repo (keep patch-bundle pattern
  for handoffs when it does).
- [ ] Pin HF model URLs to a commit hash (repos can be deleted/renamed; MODEL.md lists them).
- [ ] Add a tiny `tests/` for `extract_json`, `discover_items`, tag filtering (mock server is in
  the worklog recipe; not committed — recreate from WORKLOG.md §2026-12-03 step 5).

## B. What to review (before trusting the automation)

1. **`colab.ipynb` cell 3 launch block** (the big one): the subprocess streaming loop — confirm on
   real Colab that buffering behaves (lines appear live), and that Ctrl-C / restart is clean.
   The captured-URL regexes: `trycloudflare.com` + `loca.lt`.
2. **`librarian.py` focus spots**: `discover_items` (layout assumptions: `thumb.*`, `samples/`,
   sidecar `.json`/`.txt`), `cmd_find` stage-2 loop (one request per image; no concurrency —
   intentional), `resolve_endpoint` (suffix stripping `/api`, `/v1`).
3. **`MODEL.md` model choice**: confirm `prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF`
   still exists and files are named as listed; consider alternatives if v2 artifacts look bad.
4. **Security/privacy**: endpoint public & unauthenticated (anyone with URL uses your GPU);
   NSFW persona baked into prompts — fine for private use, do not expose publicly; `index.json`
   contains explicit descriptions — it's gitignored, keep it that way.
5. **Costs/limits**: Colab session limits, captcha deaths, tunnel URL rotation — README + HANDOFF
   cover them; make sure any future app handles "endpoint died mid-run" gracefully.

## C. Known limitations (accepted for now)

- Vision scanning is sequential (~1 req/thumbnail; a 500-title tag-filtered scan will take a while
  on T4). Mitigations exist: `--scan` cap, `--text-only` preview, tag prefilter.
- `find` quality depends on remembered description being *visual* (hair/clothing/setting), not
  plot text — the prompt asks for visual details; help text nudges the user.
- No OCR/text matching: covers with distinctive title text won't be text-searched (by design).
- The notebook preset ignores `CustomMmproj` unless a text model is loaded (upstream logic) —
  preset sets both, so fine; manual checkbox flow must set both too.
- `chat` command sends no index context yet (P1 task).
