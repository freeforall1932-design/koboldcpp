# Manga Translator — batch image/PDF translation ("go in, go out")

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
   - **Librarian** (`python3 webui.py --librarian`): adds the **Library** slot/tab backed by
     `../library-app/index.json` — browse indexed items (thumbnail + tags), select items,
     translate their covers/sample pages; translations are written back into the
     library as `<item>.<lang>.txt` sidecars + recorded in `index.json`.
2. **CLI** — `python3 translate.py ./my_pages -o ./out --to en` (batch folders, scriptable).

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
