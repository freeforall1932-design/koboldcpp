# Library App — nh-dw-2.0 vision sidecar + hardened Colab backend

This folder is koboldcpp's half of a **cross-repo contract with
[`freeforall1932-design/nh-dw-2.0`](https://github.com/freeforall1932-design/nh-dw-2.0)**:

- **The UI lives over there.** The production MV3 extension
  (`NHDW_Extension_v3.0.0/library.html`) in nh-dw-2.0 connects to this fork's Colab endpoint
  with plain browser CORS — no Chrome manifest `host_permissions` wildcards are wanted or
  built here. **Do NOT create a duplicate extension in this repo.**
- **This repo provides two things:**
  1. **`colab.ipynb` (repo root)** — a hardened VLM + Embeddings Colab backend:
     a readiness poller that flips `endpoint_status` to `ready` only after
     `http://127.0.0.1:5001/api/extra/version` reports `llm`, capability booleans
     (vision / embeddings / jinja / protected) + masked `api_key` written into
     `/content/koboldcpp_endpoint.json` (with a fresh `KCPP_ENDPOINT_JSON:` reprint),
     `CoLoadEmbeddings=True` (co-loads the ~33 MB `snowflake-arctic-embed-s-Q4_0.gguf`
     with **any** Template preset without triggering the manual-override path),
     `--jinja` on preset launches, and an optional `ApiPassword` (→ `--password`;
     the raw password is never echoed in public stdout).
  2. **`library-app/librarian.py`** — a zero-dependency (stdlib-only, Pillow optional)
     headless Python batch sidecar that reads and writes nh-dw-2.0's exact `.jsonl` schemas.

## Cross-repo data contract (nh-dw-2.0)

Given the nh-dw-2.0 **data root** (the folder containing `library/`, `thumbs/`, `samples/`):

| Path | Format | Written by |
|---|---|---|
| `<root>/library/<site>.jsonl` | `INDEX_SCHEMA=1` catalog: first line `_meta` header, then `{"_t":1,...}` tag rows, then positional gallery rows `[id, media_id, title, pages, uploaded_unix, tag_ids[], thumb_ext?]` | nh-dw-2.0 |
| `<root>/library/<site>.full.jsonl` | **rich companion** (nh-dw-2.0 PR #60): line 1 `_meta {schema:1, kind:"full", site, count}`, then one JSON object per gallery — `key`/`id`/`media_id`/`title`/`authors[]`/`genres[]`/`tags[]`/`description`/`status`(`ongoing|completed|unknown`)/`pages`/`uploaded`/`thumb_ext`/`source_url`/`thumb_path?`. Additive: the positional rows stay authoritative for `index`; `find`/`embed` prefer this file when present | nh-dw-2.0 (`fullCatalogExport.ts`) |
| `<root>/thumbs/<sha256-hex>` | cached cover image; key = sha256 of the cover URL (`https://t.nhentai.net/galleries/<media_id>/thumb.<ext>`); `thumb_path` in the full catalog points here | nh-dw-2.0 |
| `<root>/samples/<site>/[shard/]<id>__<range>.pack` | optional sample pages; ranges `1-5` / `6-10` / `1-10`; 128-byte JSON offset header + concatenated image blobs (Phase 8 writer still pending in nh-dw-2.0 — this reader accepts both `pages[]` and parallel-array headers) | nh-dw-2.0 |
| `<root>/library/visual-tags/<site>.jsonl` | **additive visual sidecar**, keyed `"<site>:<id>"` | **librarian.py** |
| `<root>/library/<site>.vecs.jsonl` | **derived text vectors** for `find --recall`: `_meta {schema:1, kind:"vecs", dim, blob:"v1"}` then `{"key","vec"}` per entry (L2-normalized, rounded). Deletable cache — rebuild with `embed`, refresh all with `embed --force` | **librarian.py `embed`** |

Sidecar record — contract fields first, additive metadata after:

```json
{
  "key": "nhentai:366224",
  "vtags": ["white hair", "sundress", "color-cover-mono-pages"],
  "color_layout": "full_color | colored_cover_mono_interior | monochrome",
  "attributes": {"hair_color": "...", "hair_style": "...", "clothing": "...",
                 "body_age_impression": "...", "setting": "...", "art_style": "..."},
  "description": "1-3 sentence visual description",
  "site": "nhentai", "id": "366224", "title": "...",
  "nsfw_level": "safe | ecchi | explicit",
  "indexed_at": "ISO-8601", "error": null
}
```

Writes are **stage-then-promote**: the full file goes to `<site>.jsonl.tmp` (with fsync) and is
atomically `os.replace`d; a leftover `.tmp` from a crashed run is merged back on resume, so an
interrupted index can never corrupt the promoted file. Vector caches, legacy indexes, and
sidecars use the same non-symlink temporary-file protection. Library-derived paths are checked
against the selected root; an explicit operator-selected legacy index/vector path may remain
outside that root, but a symlink at the destination or temporary file is rejected. Endpoint
credentials are bound to the selected origin and are not forwarded by cross-origin redirects.

### Rules of the road

- **True vision only — never OCR.** Reference scenario: *kid in sundress with white hair,
  colored on the thumbnail only — NOT full color* → negative tag `full color`, layout
  `colored_cover_mono_interior`.
- **`color_layout`**: `full_color` = every page colored · `colored_cover_mono_interior` = cover
  colored but interior pages 2–5 black-and-white · `monochrome` = no color anywhere. When cover
  + interior samples are on disk, a fast local RGB saturation pre-check (Pillow) runs first:
  cover mean saturation > 0.10 counts as colored, interior pages 2–5 mean < 0.04 as mono —
  local measurement wins over the model's guess.
- **SSE everywhere**: every chat call sends `stream: true` and accumulates `delta.content`,
  committing HTTP 200 before generation starts — this defeats Cloudflare Quick Tunnel's ~100 s
  TTFB limit (HTTP 524) that silently killed non-streaming multi-image VLM requests.
  `*.loca.lt` URLs additionally get `bypass-tunnel-reminder: true`.
- **Auth**: Colab `ApiPassword` → `api_key` field of `/content/koboldcpp_endpoint.json` →
  `Authorization: Bearer …` on chat calls (`--api-key` / `$KCPP_API_KEY` override; the version
  probe stays unauthenticated). A file-supplied key is used only for the same origin as the
  selected endpoint; cross-origin redirects drop credentials and preserved request bodies.
- **Batched find**: up to 4 candidate covers per VLM scoring request, resized ≤448 px JPEG when
  Pillow is installed (parity with the extension's OffscreenCanvas batches).

## Quickstart

1. **Start the model on Colab** — open `colab.ipynb` (repo root), GPU runtime. Defaults are
   ready to go: Template **`Gemma4 E4B Uncensored (General)`** (kept as the default dropdown
   value), or pick **`Library Vision 8B (Library)`** (Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K
   + mmproj-Q8_0) for indexing; `CoLoadEmbeddings` is on by default. Set `ApiPassword` if the
   endpoint should be protected. Press play and wait for the 🔗 **PUBLIC ENDPOINT URL** banner —
   `endpoint_status` flips to `ready` only when the local `/api/extra/version` probe reports
   `llm`, and the reprint shows capability pills + `KCPP_ENDPOINT_JSON:` (api_key masked).
2. **Get the endpoint to your machine** — copy the URL from the banner and use `--url`, or
   download `/content/koboldcpp_endpoint.json` (Files panel) next to `librarian.py`; it is
   picked up automatically for both URL and `api_key`. `KCPP_URL` env var also works.
3. **Point it at your library** — `cp config.example.json config.json` and set `library_dir`
   to the nh-dw-2.0 data root (or any legacy folder).
4. **Index it:**

   ```bash
   python3 librarian.py index            # nhdw: fills library/visual-tags/<site>.jsonl
   python3 librarian.py tags             # tag vocabulary (catalog dictionary + vtags)
   ```

5. **Find the lost title:**

   ```bash
   python3 librarian.py find \
     --tags "wholesome,vanilla" \
     --exclude-tags "full color" \
     --memory "English title, wholesome and vanilla tags. Thumbnail: white haired small kid wearing a sundress, sunny outdoor setting, soft pastel colors" \
     --rerank 240 \
     --scan 100
   ```

   Stage 1 filters by catalog tags (+ `--exclude-tags` negatives, and an offline RGB exclusion
   pass when sample packs prove a color layout). Stage 1.5 (`--rerank N`, for large libraries)
   lets the model reason over the **titles+tags of the top N candidates** in bounded text-only
   windows. Stage 2 sends only the survivors to the vision model in batches of `--batch`
   (default 4) and ranks them — results land in `find_results.json`.

6. **Optional — rich filters, vector recall, image query** (hybrid search):

   ```bash
   python3 librarian.py embed                       # build library/<site>.vecs.jsonl (resumable)
   python3 librarian.py find \
     --author "shiwasu" --genre romance --status ongoing \
     --memory "vampire girl in a gothic castle, red palette" \
     --recall 60 --rerank 240 --scan 100
   python3 librarian.py find --memory "" --image cover.jpg --scan 40
   ```

   `--author`/`--genre`/`--status` are exact offline filters (zero tokens; author/genre fall
   back to the plain tag list when no `.full.jsonl` exists, `--status` warns and is ignored
   when the catalog carries no status). `--recall N` ranks the *filtered* catalog by
   `/v1/embeddings` cosine similarity over each entry's title+authors+genres+tags+
   description+visual-profile blob and keeps the top N for the rerank/vision stages — recall
   is allowed to be approximate; rerank and the vision scan clean up the order. `--image`
   describes your picture with the VLM once, embeds that caption, and runs the same funnel
   (implies `--recall 60`). Library size changes call counts, never per-request context.

## Library layouts

**nhdw (primary)** — auto-detected when `<library_dir>/library/*.jsonl` starts with an
`INDEX_SCHEMA=1` `_meta` header. Reads the catalog + `thumbs/` + optional `samples/` packs and
writes `library/visual-tags/<site>.jsonl`. `library_dir` may be the data root **or** the
`library/` folder itself (thumbs/samples resolve to its parent).

**legacy (fallback)** — folder of images / per-item folders with sidecars → `index.json`:

```
library/
  some_manga_01.jpg
  some_manga_01.json        # optional {"title": "...", "tags": ["wholesome","vanilla"]}
  Some Manga Title/
    thumb.jpg               # thumb.* or first image found
    item.json               # optional {"title": "...", "tags": [...]}
    samples/                # optional extra pages (index --samples)
```

Force a layout with `--mode nhdw|legacy` when auto-detection isn't what you want.

## Context & VRAM budget (no overflows)

Every image is capped at **≤448 px** before it enters a request — file paths *and* pack bytes
alike — so a worst-case 5-image index call stays under ~6k tokens (fits a 16k ctx with room,
safe at the preset's 32k). Output `max_tokens` are bounded per command, `find` fan-out is
bounded (`--scan` × `--batch`), and the chat REPL trims to the last 10 turns. 
**Scaling to thousands/tens of thousands of items:** context is *per-request working memory*,
never library capacity — 10k titles+tags ≈ 500k tokens is ~15× a 32k window (50k ≈ 78×), so
no context size can hold a library and the design never tries. Library size flows through
bounded stages instead: offline tag/keyword filtering (exact, **zero tokens**, handles all N) →
`--rerank N` metadata windows (≤200 titles+tags ≈ ≤14k tokens each — size changes the *number*
of cheap text calls, not their size) → vision scan of ≤`--scan` survivors (≤4 images/call).
KV cache scales with context size: 32k ≈ 4.3–4.8 GB on an 8B-class model vs ≈ 2.2–2.4 GB at
16k — drop `CustomCtxSize` to `16384` for pure index/find sessions, keep `32768` for
`--jinja` Task mode. Full model menu + the contract for nh-dw-2.0:
**`library-app/NHDW_HANDOFF.md`**.

## Tests

```bash
python3 library-app/tests/test_librarian.py
```

63 offline tests — no network, no model: a local `ThreadingHTTPServer` mocks KoboldCpp's
`/api/extra/version` + SSE `/v1/chat/completions` + `/v1/embeddings` (deterministic
bag-of-words vectors), plus fixtures for INDEX_SCHEMA=1 catalogs, the `.full.jsonl`
companion, 128-byte `.pack` headers, thumb sha256 lookup, sidecar stage-then-promote /
crash resume, the RGB color-layout helper, `--exclude-tags`, batching, endpoint/auth
resolution, the ≤448 px resize guarantee (oversize pack pages must arrive bounded), the
`--rerank` stage (text-only selection + bounded window chunking), rich-field
`--author/--genre/--status` filters, the `embed` cache (write/resume/batching/L2 norms),
vector-recall ordering (embed-before-vision, catalog order never wins over cosine), the
`--image` describe→embed→scan funnel, origin-bound endpoint credentials, catalog/pack/thumbnail
containment, and symlink-safe sidecar/vector/index writes. With Pillow installed all 63 pass; the
7 image-dependent tests skip cleanly without it.

## Roadmap

- [x] Model selection + Colab preset (`Library Vision 8B (Library)`), hardened launch cell
      (readiness poller, capability JSON, `CoLoadEmbeddings`, `--jinja`, `ApiPassword`)
- [x] CLI indexer + lost-title finder reading/writing nh-dw-2.0 schemas (`librarian.py`)
- [x] Offline test suite (`tests/test_librarian.py`)
- [x] UI = **nh-dw-2.0's `library.html`** (other repo — nothing to build here)
- [x] Embeddings semantic search (`/v1/embeddings`): `embed` builds `<site>.vecs.jsonl`
      (snowflake via `CoLoadEmbeddings`), `find --recall N` ranks by cosine, `--image`
      runs describe→embed→recall. Real-Colab validation still rides on the interop run.
- [x] Feasibility MVP: `.full.jsonl` rich catalog (nh-dw PR #60) + `--author/--genre/
      --status` + hybrid funnel (offline filters → recall → rerank → vision), 63 tests.
- [ ] Phase 2 (post-MVP, assessment §9): Qwen3-VL-Embedding-2B int8 as a separate process
      — validate recall on ~200 labelled pairs before swapping the snowflake text tower.
- [ ] First real-Colab interop run: index a real nh-dw-2.0 data root, confirm `library.html`
      accepts the visual-tags sidecar, validate `.pack` reading once nh-dw-2.0 Phase 8 lands.

> The tunnel URL changes every Colab session — always read it from the banner / endpoint JSON
> fresh. The endpoint is only alive while the Colab VM runs (keep the tab open, answer captchas).
