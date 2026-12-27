# Manga Translator — batch image/PDF translation ("go in, go out")

Part of a three-tier setup with the [nh-dw-2.0](https://github.com/freeforall1932-design/nh-dw-2.0)
extension/app:

| Slot | What it's for | Where |
|---|---|---|
| **Librarian** | **SEARCH ONLY** — find titles by thumbnail/tags (`/api/library/search`, `/api/library`). No translation. **This URL is what you paste into nh-dw-2.0.** | `webui.py --librarian` |
| **Translator** | **The translation job** — a separate URL that translates: uploaded files, or whole series picked from the library | `webui.py` (default) / `translate.py` |
| **Standalone** | Everything outside nh-dw-2.0 — the same Translator UI is a drive-thru: files in → files out | same file, run anywhere |

Companion to `../library-app/`. Where the librarian *indexes*, this tool *translates*:
drop a folder of images and/or PDFs (manga pages, doujin, scanned PDFs), get translations out.
Built for Japanese / Korean / Chinese sources — including explicit (NSFW) content — into any
target language (default English).

**Two ways to use it (same engine, `translate.py`):**

1. **Web UI (recommended)** — `webui.py`, design adapted from the GIFScythe prototype
   (dark zinc + lime, queue/preview/settings panes). Drop files in the browser,
   download each output file from the Results list. **Two slots:**
   - **Translator** (`python3 webui.py`, default): pure go-in/go-out — upload images/PDFs,
     get the translation files back. Works on Colab *and* locally. Two endpoint slots:
     slot 1 = vision (KoboldCpp), slot 2 = **the Translator** — an optional dedicated
     translation-model URL (Sakura/GalTransl) that does the translating.
   - **Librarian** (`python3 webui.py --librarian`): **search only** — browse indexed items
     (thumbnail + tags) through the Library tab and refuse translation jobs. The separate
     Translator slot can translate **cover+samples** or the **whole series** (capped at 400
     pages/item), writing `<item>.<lang>.txt` sidecars and recording them in `index.json`.
2. **CLI** — `python3 translate.py ./my_pages -o ./out --to en` (batch folders, scriptable).

## The two APIs (each slot has its own URL)

**CORS & health (both slots):**
- CORS allows same-origin browser calls by default. Use repeated `--cors-origin <origin>`
  options for an extension or another explicitly trusted origin (including
  `chrome-extension://...` origins); unlisted origins receive no allow-origin header.
  `--allow-any-origin` is an explicitly insecure compatibility option and reflects any Origin;
  use it only for a trusted local setup. `OPTIONS` preflight returns 204 with the applicable
  headers. Requests without an Origin retain the existing `*` health/API response header.
- `GET /api/extra/version` → instant health check (no endpoint probing):
  `{"result":"MangaTranslator","version":"1.0.0","slot":"translator|librarian"}`.
  (`GET /api/info` is the richer variant; it uses the startup endpoint when available and may
  probe during fallback resolution, so it can take seconds.)
- **Optional auth** (recommended for public tunnels): start with `--token <secret>` → all `/api/*`
  requests then require header `X-Translator-Token: <secret>` (or `?token=<secret>`); anything
  else gets **401**. The UI page prompts for the token once and stores it in localStorage.
  Never commit/post real tokens.

### Librarian URL — search-only (paste into nh-dw-2.0)

Start with `python3 webui.py --librarian`. Translation endpoints are **refused** here (400) by
design — this slot only finds things:

| Endpoint | Purpose |
|---|---|
| `GET /api/extra/version` | instant health check (see above) |
| `GET /api/library` | all indexed items `{items:[{key,title,tags,thumb,nsfw,has_translation}]}` |
| `GET /api/library/search?q=<text>&tag=<tag>&nsfw=<level>` | filtered search (substring in title/key/tags; exact tag) |
| `GET /api/library/thumb?key=<key>` | thumbnail image bytes |

### Translator URL — does the translation job (separate URL)

Start with `python3 webui.py` (the default slot, no flag). UI: Studio (drop files) + Library
tab (pick items → translate cover or whole series):

| Endpoint | Request | Response |
|---|---|---|
| `POST /api/start` | multipart: `files[]`, `to`, `endpoint`, `staff`, `dpi`, `think`, `render`, `force_scan` | `200 {"id"}` / `400 {"error"}` |
| `POST /api/library/translate` | **raw JSON** (`Content-Type: application/json`) **or** multipart field `json=` — body `{keys:[...], to, scope:"cover"\|"full", endpoint?, staff?, render?}` | `200 {"id"}` / `400 {"error"}` |
| `GET /api/status?id=<id>` | — | `{"id","state":"queued\|running\|done\|done-errors\|error","to","files":[{"name","state":"running\|done\|error","pages","segments","error","outputs":[file names]}],"log":[...]}` |
| `GET /api/file?id=<id>&name=<name>` | — | file bytes (inline; txt/json/png/pdf) |

The optional `endpoint` and `staff` request fields are overrides only when they exactly match an
operator-approved `--url`/`--staff-url` endpoint; arbitrary browser-supplied destinations are
rejected with `403`. Outbound redirects do not forward a preserved request body or credentials
to a different origin.

Both slots read the same `webui_config.json` (library_dir/index_path) and KoboldCpp endpoint
resolution. Library paths are fixed at startup with `--library-dir`/`--index-path` or that file;
`POST /api/config` is refused rather than allowing a remote request to replace the trusted root.
Run the slots as two instances on different ports when you need both URLs at once (the Colab
cell can do this — tick *AlsoStartLibrarian*). For extension or web-app callers, set the
Colab form's comma-separated `CorsOrigins` field; the launcher passes each value as an explicit
`--cors-origin` to both slots. Blank keeps same-origin-only access.

`translate.py` / `webui.py` = the engine; nh-dw-2.0 only ever needs the two URLs above.

## The Colab flow (template → link → files in → files out)

1. Open `colab.ipynb` → pick **`Library Vision 8B (Library)`** → run the launch cell (🔗 link).
2. Run the last cell: **🌐 (Optional) Start the Translator Web UI** — it downloads
   `webui.py` + `translate.py` to the VM, starts it on port 5002, opens a second cloudflare
   tunnel, and prints a **`🔗 TRANSLATOR WEB UI`** link.
3. Open that link → drop images/PDFs → press **Translate** → download each file from the
   Results list (`.txt` / `.json` / `_translated.png` / `_translated.pdf`).

No changes to the KoboldCpp cells; the UI cell is optional and self-contained. (It fetches the
tool files from `github.com/freeforall1932-design/koboldcpp` — set `GitRef` to `concedo` after
the translator PR merges, or to the arena branch name before that.)

## The deal (CLI simple in → out)

```bash
# 1. start the model (same Colab preset as the library tool — no extra setup):
#    open colab.ipynb -> "Library Vision 8B (Library)" -> play -> copy the endpoint URL
# 2. translate a whole folder:
python3 translate.py ./my_pages -o ./out --to en
# 3. read ./out/*.txt (human-readable) and ./out/*.json (structured)
```

- **Images**: `.jpg .jpeg .png .webp .bmp .gif` — each file = one page, one vision call.
- **PDFs**: automatic two-path handling (needs `poppler-utils`, preinstalled on Colab;
  locally `apt install poppler-utils`):
  - has a text layer → text extracted directly (`pdftotext`), translated without vision (fast);
  - scanned/no text layer → pages rasterized (`pdftoppm`, `--dpi`, default 150) and each page
    goes through the vision model (OCR + translation).
- **Batch-safe**: outputs are written per file as they complete; existing outputs are skipped on
  re-run (`--force` to redo). Interrupted runs just pick up where they stopped.

## Output format — always files back (image batch or PDF)

Every translated file produces:

- `<name>.txt` / `<name>.json` — readable + structured segments
- **`<name>_translated.png`** (image inputs) or **`<name>_translated.pdf`** (PDF inputs,
  one multi-page PDF) — the original page(s) with a **translation panel attached below**
  (original lines in grey, translations in white). Requires Pillow (preinstalled on Colab;
  `pip install pillow` locally; `--no-render` to skip).

> v1 honest limitation: the panel is attached below the page — it is not bubble-by-bubble
> typesetting (that needs text-position data the vision API doesn't return). The web UI shows
> the same files for preview before download.



`out/<name>.txt` — readable:

```
== page 1 ==
[Riko] また勝ったな…                       (dialogue)
  → You won again, huh…

   ドッキーン                              (sfx)
  → DOKIIIN (heart-pounding crash)
```

`out/<name>.json` — structured, same content: `{source, language, pages:[{page, segments:[{kind,
speaker, original, translation}]}], translated_to}`. The JSON is what you'd feed to an app,
a Google Doc pipeline, or the library index later.

## The "second staff" (optional quality boost)

By default the single vision model both reads AND translates — one endpoint, simplest flow.
For maximum translation quality you can run a dedicated translation model as a second endpoint:

```bash
python3 translate.py ./pages --to en \
  --url http://...trycloudflare.com/            # vision+OCR staff
  --text-url http://localhost:5002              # translation specialist staff
```

Stage 1 then only extracts the original text (vision), stage 2 translates it (text specialist).
See `MODEL.md` for which models make good "second staff" (SakuraLLM / GalTransl — galgame
translation specialists, adult-content tolerant by training domain).

## Offline test suite

`python3 manga-translator/tests/test_webui.py` — 74 offline tests, no network, no model
(plain `unittest`; mirrors `library-app/tests/test_librarian.py`). Two local mock servers
stand in for the vision endpoint and the optional staff endpoint; temp-dir fixtures provide
the library/index.json and uploaded images/PDFs (fake `pdftotext`/`pdftoppm` shims stand in
for poppler). Covers: slot separation (librarian = search-only refusals), same-origin and
allowlisted CORS/preflight plus the explicit any-origin opt-in, `--token` auth matrix, the
instant `/api/extra/version` health route, raw-JSON AND multipart bodies on
`/api/library/translate` (the nh-dw-2.0 issue-#62 contract), malformed request framing,
cross-origin redirect payload rejection, whole-series scope + sidecar writing, the upload →
job → status → file-download flow, staff second pass, the think flag, and Pillow-missing
fallbacks (rendered-output tests skip cleanly without Pillow), DPI bounds, and explicit
index/endpoint validation. A real-`pdftoppm` smoke test runs when Pillow and Poppler are
installed, and skips otherwise. `.github/workflows/python-security.yml` runs this suite across
Python 3.11–3.13 with Pillow and Poppler, alongside the Librarian and core/agent suites.
Run it after any change to `webui.py` / `translate.py` — the ephemeral `/tmp` mock rig from
early rounds is fully superseded for webui (the librarian side has its own committed suite).

## Notes

- Same endpoint resolution as `librarian.py`: `--url` > `$KCPP_URL` >
  `koboldcpp_endpoint.json` (cwd or script dir). Paste-with-`/api`-suffix tolerated.
- `--think` enables deep reasoning per page (slower; useful for dense/damage pages). Default is
  fast mode (`/no_think`).
- The persona instructs faithful translation of mature/explicit content without refusal or
  sanitization — that is the point of the uncensored model choice (see MODEL.md).
- Text-layer PDFs skip vision entirely; if the "text layer" is garbage (bad OCR PDFs), force the
  scan path with `--force-scan`.
- Google Drive/Docs: the CLI writes local files on purpose; if you want batch results pushed to
  your Drive or assembled into a Doc, ask in the Arena session (connectors are available there)
  — keeping this tool filesystem-only is what makes it "go in, go out".

## Relationship to `../library-app`

- `library-app/librarian.py` indexes/thumbnails/tags; `manga-translator/translate.py` translates
  full pages. Use the same Colab endpoint for both.
- If the library's covers/descriptions are in Japanese/Korean/Chinese, translate them here first,
  then feed the translated text into the library's sidecar `.txt` tag files — no code changes
  needed on either side.
