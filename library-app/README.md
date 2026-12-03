# Library App — vision indexer for your offline manga library

This folder is the home for **your other repo** (the library indexing chrome extension / app) inside this
koboldcpp fork. It currently holds the server-side brain of the project:

- **`MODEL.md`** — which model to load, why, and alternatives (vision + thinking + uncensored).
- **`librarian.py`** — a dependency-free CLI that talks to the Colab KoboldCpp endpoint:
  - `index` — walks your offline library, **looks at every thumbnail with the vision model** (not OCR),
    and writes a structured `index.json` (description, visual attributes, auto-tags, nsfw level).
  - `find` — the **lost-title finder**: you describe what you remember ("English, wholesome + vanilla tags,
    thumbnail had white hair, a small kid in a sundress, ...") → it filters your library by tags, then
    **scans the remaining thumbnails one by one** and ranks matches.
  - `tags` — list every tag in the index with counts (to plan filters).
  - `describe` / `chat` — one-off vision description / mini REPL.
- **`config.example.json`** — copy to `config.json` and set your library path.

Nothing else is required to run it — `librarian.py` uses only the Python standard library.

## Quickstart

1. **Start the model on Colab** — open `colab.ipynb` (repo root) and pick the
   **`Library Vision 8B (Library)`** template. It loads *only* what this job needs:
   an abliterated (refusal-removed) Qwen3-VL-8B GGUF + its vision mmproj. No image-gen, music, TTS or
   speech models are loaded. Press play, wait for the 🔗 **PUBLIC ENDPOINT URL** banner.
2. **Get the endpoint to your machine** — either copy the URL from the banner and use `--url`,
   or download `/content/koboldcpp_endpoint.json` from the Colab VM (Files panel → download) and drop it
   next to `librarian.py` (it is picked up automatically). `KCPP_URL` env var also works.
3. **Point it at your library** — `cp config.example.json config.json` and set `library_dir`.
4. **Index it:**

   ```bash
   python3 librarian.py index            # first run: describes every thumbnail
   python3 librarian.py tags             # see the tag vocabulary
   ```

5. **Find the lost title:**

   ```bash
   python3 librarian.py find \
     --tags "wholesome,vanilla" --all \
     --memory "English title, wholesome and vanilla tags. Thumbnail: white haired small kid wearing a sundress, sunny outdoor setting, soft pastel colors" \
     --scan 100
   ```

   Stage 1 filters your index by tags (and optionally a text prefilter over cached descriptions),
   stage 2 sends each remaining thumbnail to the vision model and asks "does this match what I
   remember?" — results are ranked and saved to `find_results.json`.

## Library layout conventions

Both layouts work; tags are optional but make stage-1 filtering much stronger.

**Flat mode** — a folder of images, optional sidecar tags:

```
library/
  some_manga_01.jpg
  some_manga_01.json        # optional {"title": "...", "tags": ["wholesome","vanilla"]}
  another_01.png
  another_01.txt            # optional: comma-separated tags
```

**Folder mode** — one folder per title, samples supported:

```
library/
  Some Manga Title/
    thumb.jpg               # thumbnail = thumb.* or first image found
    item.json               # optional {"title": "...", "tags": [...]}
    samples/                # optional extra pages (indexed with --samples)
      p01.jpg
```

## index.json schema (per item)

```json
{
  "key": "relative/path/of/thumb.jpg",
  "title": "from sidecar or filename",
  "tags": ["wholesome", "vanilla", "white hair", "sundress", "..."],
  "description": "1-3 sentence visual description of the thumbnail",
  "attributes": {
    "hair": "white, shoulder length",
    "age_impression": "small child (6-10)",
    "clothing": "white sundress with floral trim",
    "setting": "sunlit field",
    "art_style": "soft watercolor-ish digital",
    "color_palette": "warm pastels",
    "notable_features": ["hair ribbon", "barefoot"]
  },
  "nsfw_level": "safe | ecchi | explicit"
}
```

The auto-generated `attributes` + `tags` are what make future searches cheap: most "lost title"
lookups can be answered from `index.json` alone, with vision rescans only for shortlisted candidates.

## Roadmap (this folder will grow into your other repo)

- [x] Model selection + Colab preset (`Library Vision 8B (Library)`)
- [x] CLI indexer + lost-title finder (`librarian.py`)
- [ ] Chrome extension / app UI: index browser (thumbnails, tags, sample pages), search bar,
      chat panel. It can `fetch()` the KoboldCpp endpoint directly — the server sends
      `Access-Control-Allow-Origin: *`, so no proxy is needed; just add
      `"https://*.trycloudflare.com/*"` (and `"https://*.loca.lt/*"` for the fallback) to the
      extension manifest's host permissions.
- [ ] In-app chat: the same endpoint serves `POST /v1/chat/completions` (OpenAI-compatible).
      Feeding it `index.json` excerpts as context turns it into the "librarian" chat.
- [ ] Optional embeddings later (`/v1/embeddings`) for semantic search — deliberately kept out of
      the current preset to keep the model load minimal, as requested.

> The tunnel URL changes every Colab session — always read it from the banner / endpoint JSON fresh.
> The endpoint is only alive while the Colab VM runs (keep the tab open, answer captchas).
