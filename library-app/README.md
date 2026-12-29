# Library app — librarian + sorter

> Round-by-round history: [`CHANGELOG.md`](CHANGELOG.md) (one line each) and [`WORKLOG.md`](WORKLOG.md)
> (the reasoning). Review findings: [`REVIEW.md`](REVIEW.md).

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

1. **Start the model on Colab** — open `colab.ipynb` (repo root), GPU runtime. **The dropdown
   already points at the job**: `Template` opens on **`Library Sort 8B (Library)`**
   (Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K + mmproj-Q8_0, 16k ctx, ≈9.9 GB on a T4), so press
   play and you have a sorting model. Switch to **`Library Find 8B (Library)`** — the second
   entry, same files, 32k ctx — for `index`/`find` and `--jinja` Task mode; the general
   **`Gemma4 E4B Uncensored (General)`** is third if you want a chat model instead.
   `CoLoadEmbeddings` is on by default. Set `ApiPassword` if the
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

## Navigating from nh-dw — the whole Phase 0 surface, in one page

nh-dw-2.0 does not shell out: it links. So the slot serves its own map, and every Phase 0 tool
is one click from the extension's UI:

| Where | What it is | Why nh-dw links it |
|---|---|---|
| `GET /start` | **the start page**: doctor (live), review pane, worksheet commands, the demo, the docs | the one link the extension needs; it carries the token through (`/start?token=…`) |
| `GET /review` | the two-pane review page (Persian, RTL) | the actual work: one yes/no question per guess |
| `GET /api/doctor` | `sorter.py doctor` as JSON (`{ok, kind, failures, warnings, checks[], next}`) | render green/red without parsing text; cached 30 s so a polling tab cannot hammer the VM |
| `GET /docs/<name>` | allow-listed markdown from this folder, as `text/plain` | the docs are clickable in the browser instead of living only in the repo |
| `sorter.py doctor …` | the same checks on the command line | the pre-flight before a real run (see below) |
| `tools/phase0_report.py` | the worksheet, both halves | the numbers the gate is judged on |
| `tools/demo_run.py` | a whole run with **no model** | try the pane + worksheet before spending a Colab session |

`/start` and `/docs/` are outside `/api/`, so they load without the token; `/api/doctor` is
inside it and needs the same token as every other `/api/` route. The allow-list is a list of
file **names** (`DOCS` in `library_sorter/slot.py`), never a path — `/docs/../sorter.py` is a
404, and the tests pin that.

```bash
python3 sorter.py serve --host 127.0.0.1 --port 5013 --token '<secret>' \
  --media-root ~/Pictures/sorted --session-dir ./state --url '<colab-url>'
# → http://127.0.0.1:5013/start    the map
# → http://127.0.0.1:5013/review   the pane
```

## Sorter (`sorter.py`) — file a library into buckets, no guessing by hand

`librarian.py` answers *"which one was that title?"*. `sorter.py` answers *"where does this
item belong?"* and writes the answer back where the app can see it. Two modes, one rules
engine, the same abliterated vision preset.

```bash
python3 sorter.py init-rules --kind mihon --out rules.json     # starter taxonomy
python3 sorter.py mihon --backup mihon.tachibk --out sorted.tachibk --rules rules.json --confirm
python3 sorter.py media --input ~/Pictures/unsorted --out ~/Pictures/sorted --auto
python3 sorter.py suggest --backup mihon.tachibk --out rules.json   # buckets from your genres

# token-tight or VRAM-tight? one call per picture, smaller uploads, no second pass
python3 sorter.py media --input ~/Pictures/unsorted --out ~/Pictures/sorted \
    --rules rules.json --max-side 768 --no-escalate

# the guesses: one yes/no question each (media folders or a sorted Mihon backup)
python3 sorter.py review --out ~/Pictures/sorted
python3 sorter.py review --backup sorted.tachibk --out reviewed.tachibk

# the slot nh-dw-2.0 talks to (sibling of manga-picture-upscale on 5012)
# in Colab: run the "Sorter slot — two-pane review, port 5013" cell (it downloads this
# folder, starts the slot with --media-root/--session-dir and prints a public link)
python3 sorter.py serve --port 5013 --token '<secret>' --url "$KCPP_URL" \
    --media-root ~/Pictures/sorted \        # enables the folder review routes
    --session-dir ~/.sorter-slot            # keeps Mihon review state across restarts
# a non-loopback --host without --token is refused (this slot can move files);
# pass --allow-anonymous only if that exposure is intended
# then open http://127.0.0.1:5013/start — the map (doctor, pane, worksheet, docs);
#                http://127.0.0.1:5013/review — the two-pane page itself
```

### Layout — `sorter.py` is a façade over `library_sorter/`

| Path | Lines | What lives there |
|---|---|---|
| `sorter.py` | ~700 | the entry point: `sys.path` bootstrap, the re-exports, `python3 sorter.py serve` |
| `library_sorter/cli.py` | ~400 | `build_parser`, `main`, `doctor`/`review`/`suggest`/`init-rules` |
| `library_sorter/doctor.py` | ~460 | the pre-flight: `CHECKS`, `doctor_report`, `render`, `cmd_doctor` |
| `library_sorter/media.py` | ~1,100 | the picture flow: probing, thumbnails, batching, second opinion, the review queue, re-ask |
| `library_sorter/mihon.py` | ~810 | the backup flow: ComicInfo.xml, the classify passes, the review queue |
| `library_sorter/slot.py` | ~970 | `serve`: routes (`/start`, `/docs`, `/api/doctor`), token, containment, the pages |
| `library_sorter/rules.py` | ~780 | buckets (+ their filter `tags`), rule matching, taxonomy, prompts, ambiguity |
| `library_sorter/protobuf.py` | ~350 | protobuf codec, gzip/zip/raw containers, `MihonManga`/`MihonBackup` |
| `library_sorter/review.py` | ~260 | answers file, destinations, `ReviewOptions` |
| `library_sorter/common.py` | ~260 | errors, logging, text/slug helpers, atomic writes, sidecar moves |
| `library_sorter/model.py` | ~200 | the KoboldCpp client: `chat`, vision check, decision cache |
| `library_sorter/journal.py` | ~180 | `review-session.json` + the append-only `review-journal.jsonl` |
| `library_sorter/suggest.py` | ~140 | `suggest` / `init-rules` |

The modules are leaves in dependency order (`sorter.__all_modules__` lists them) — nothing in
`library_sorter/` imports `sorter.py`, and the one borrowed name (`slot` uses `build_parser`) is
imported inside the function that needs it. `sorter.py` imports every public name back
(`sorter.pb_fields`, `sorter.RuleSet`, …), so existing scripts, `from sorter import …` and the whole
test suite kept working through the split; `--help` is byte-identical to the pre-split CLI. Five
tests in `tests/test_sorter.py::TestLayering` hold that contract in place. `REVIEW.md` #14 is closed.

### `mihon` — sort a Mihon/Tachiyomi backup into categories

Input is a normal backup (`.tachibk` = gzipped protobuf; raw `.proto` and a zip holding one
are accepted too). The sorter decides one **category** per library entry, then writes a **new**
backup with those categories added:

| Step | What happens |
|---|---|
| 1. rules | offline match on the entry's own `genre[]`, title, author, description — zero tokens, no endpoint needed (`--mode offline`) |
| 2. metadata | the model reads titles+genres+descriptions in batches (no images) and picks a category |
| 3. cover | still unsure? the cover (`thumbnailUrl`) is downloaded once, cached under `<out>.thumbs/`, and shown to the vision model |
| 4. default | anything still unresolved lands in `default_bucket` and is flagged `needs_review` — the run always finishes |

Categories are what Mihon shows as filterable library folders, so this is the sort that is
actually *readable in the app*. Wire facts the sorter respects (verified against
`mihonapp/mihon` `Backup.kt` / `MangaRestorer` / `CategoriesRestorer`):

- `BackupManga.categories` is a list of category **order** values (field 17), resolved through
  `BackupCategory.order` (field 2) → name → DB id. Every referenced order must be defined in
  `backupCategories` or the membership is dropped — the sorter emits both sides and validates
  the result before writing.
- Existing categories keep their order/flags; a bucket whose name already exists reuses that
  order instead of creating a duplicate. Memberships are **merged** (existing ∪ new), never
  replaced.
- `favorite` absent means `true` (kotlinx omits defaults), so read-only entries are skipped by
  default (`--all-entries` overrides) — catalogued-but-not-in-library items would otherwise get
  folders nobody sees.
- Everything the sorter does not touch (`chapters`, `tracking`, `history`, `notes`, `memo`,
  `excludedScanlators`, unknown fork fields) is re-emitted **byte-for-byte** by a minimal
  protobuf codec, then verified by re-parsing the output; a failed check writes nothing.

Then: copy the new file to the phone → Mihon → Settings → Backup → Restore (backup file).
Existing categories/memberships survive; new ones appear at the end. Nothing is written into
the app database directly — restore is the only supported path.

**Local Source folders:** with `--local-root ~/Mihon/local`, each decision is also merged into
that manga folder's `ComicInfo.xml` (`Genre`, `Tags`, `Summary`), which Mihon reads for Local
Source entries. The merge is additive and idempotent; a broken file is backed up to
`ComicInfo.xml.broken` first and never lost.

### `media` — sort arbitrary pictures by what the picture *is*

Point it at a folder of mixed images; each one is classified on four axes and then filed by
your rules:

| Field | Values | Why |
|---|---|---|
| `subject` | `character`, `object`, `scenery`, `text_document`, `chart_ui`, `other` | *what the picture is mainly about* |
| `dimension` | `2d`, `3d`, `real_life`, `hybrid` | drawing/render/photograph/mixed — the wide 2D→3D→real spectrum |
| `content` | `manga_page`, `comic_panel`, `illustration`, `anime_screenshot`, `photo`, `product_shot`, `stock_chart`, `data_chart`, `ui_screenshot`, `text_document`, `meme`, `other` | keeps "a screenshot of a manga page" apart from "a screenshot of a trading app" |
| `nsfw` | `safe`, `ecchi`, `explicit` | described plainly, never refused |

Plus 3–8 free-form `tags` and a one-line `caption`. Rules map those labels onto buckets, so
"sort to what I ask" is a file you edit, not a prompt you re-type:

```
out/
  Characters/  Objects/  Scenery/  Charts & Data/  Screenshots & Text/
  Manga & Comics/  Illustration/  Photographs/  Other/
  sort-manifest.jsonl   sort-report.jsonl   sort-cache.jsonl
```

- **Copy by default** (`--move`, `--link` available). Originals are never modified.
- `--layout tree` adds a second level (`out/Characters/3d/…`).
- Every file gets a `<name>.json` sidecar (decision + probe + source path) and a line in the
  **manifest**; re-running resumes: same sha256 → skipped, no duplicate, no second model call.
- Identical files are deduplicated by sha256 before any request is made.
- Failures are per-file: a model error, a corrupt image or an unwritable destination is counted
  and the run continues; after `--max-errors` consecutive model failures it drops to rules-only
  instead of dying. Nothing is ever left half-sorted.

### Ambiguous pictures: shortlist, second opinion, review

A complex object at an awkward angle usually has a runner-up. The sorter refuses to average
that away — it asks the model for the *evidence* and for the competing readings:

- every classification carries `evidence` (which visible cues — bezel, seam, silhouette,
  typography, lighting, reflection — support the labels);
- `alternatives[]` records the other readings with rough probabilities;
- when a runner-up is nearly as likely as the answer, the item is filed **and** flagged
  (`ambiguous: true`, `needs_review: true`) instead of being presented as certain — and it is
  placed in its bucket's own `_ambiguous/` group (`out/Objects/_ambiguous/pic.png`), so it is
  still with its own kind but visibly one question away from being settled;
- `--escalate` (default on) re-asks only the unresolved items once, as a ranked shortlist with
  `most_likely_present` ("is the thing you named even in frame?"). A shortlist result replaces
  the first answer outright; `most_likely_present < 0.5` keeps the review flag;
- `--no-escalate` trades that pass for tokens (one call per picture, ambiguous ones stay flagged);
- `--second-url URL` (+ `--second-api-key`) sends *only* that escalation pass somewhere else: a
  bigger model, a different quant, or a patched/experimental server, while the bulk pass stays on
  `--url`. It is 5–10% of the items, so the second server never has to fit a full run — see
  `MODEL.md` for the RAM/quant arithmetic. `serve` takes the same pair (the slot's "Re-ask model"
  button and `/api/sort/mihon` both use it) and reports it in `/api/health` as
  `second_endpoint` / `capabilities.second_opinion`.

Both flows write the full audit trail — labels, evidence, shortlist, probabilities — into
`sort-report.jsonl` and each `<file>.json` sidecar, so a wrongly bucketed picture can be traced
to the decision that made it.

### The review loop: one yes/no question per guess

Nothing is ever presented as certainty, and nothing is thrown away either. A guessed picture sits
in `<bucket>/_ambiguous/`, a guessed Mihon entry sits in its decided category **and** in the
`Needs review` category, and then one command asks exactly one question per item:

```text
blurry.png
  evidence: only one corner is visible
Keep this in Objects? [Y/n]
```

- **yes** — media: the file moves up into the bucket (sidecar + manifest updated);
  Mihon: the `Needs review` membership is removed, the category stays.
- **no** — the next possible bucket is already known, so the file goes **straight there**:
  the runner-up reading from `alternatives[]` is mapped through the rules to a real bucket
  (`Photographs`, `Doujin`, …) and the entry is re-filed into it — no re-prompting the model, no
  junk pile. Only when there is no runner-up does it fall back to `_rejected/` (media) or
  `Unsorted` (Mihon); memberships that existed before the sort are left alone.
- **no, and you know better** — name the bucket and it jumps straight there:
  `--answers` accepts `{"name": "blurry.png", "bucket": "Charts & Data"}`, and
  `--on-reject ask` prints the candidates under the question
  (`1. Photographs 0.50`, `2. Scenery 0.44`, …) so you pick a number, type any bucket name, or
  leave it blank to reject.
- answers can also be **batched**: `{"keys": ["a.png", "b.png"], "bucket": "Charts & Data"}`
  re-files a whole selection in one row (this is what the nh-dw two-pane review screen sends).
- `--on-reject {next,ask,reject}` picks that behaviour (`next` is the default);
  `--yes` / `--no` answer everything at once, `--dry-run` prints the plan and moves nothing,
  `--limit N` does a few per sitting. Every answer is appended to `review-answers.jsonl`
  (`<backup>.review.jsonl` for Mihon) with its candidates, so the decision is auditable later.

The shortlist is computed at sort time and stored in each report row (`candidates`) and returned
by the slot, so a UI can show the same options without guessing. `--rules` tells the review pass
which taxonomy to resolve against (default: the built-in one of the same kind).

#### Two-pane review (bucket to bucket), same shape for both modes

`python3 sorter.py serve` also serves a self-contained review page at **`http://host:5013/`**
(`library-app/web/review.html` — plain HTML/CSS/JS, no build step; `tools/check_review_page.py`
checks its ids and script in CI, and the Colab cell downloads it with the modules):

```
+-- pending --------------------------------+   +-- destinations ---------------------+
| [x] odd_a.png   Objects   [Photographs]  |   |  Photographs   Scenery   …          |
| [ ] odd_b.png   Objects   [Photographs]  | > |  Keep  Next bucket  Reject          |
+------------------------------------------+   +-------------------------------------+
| staged: Photographs (2)  ← click an item to take it back    [ Finish ]              |
```

- **Click to stage, click again to take it back** — nothing moves until **Finish**.
- Shift-click ranges, `All`/`None`, a filter box, and one click on a destination chip stages the
  whole selection; every item carries its own runner-up chips.
- **Mihon mode**: load a sorted `.tachibk`, review, Finish downloads `reviewed.tachibk`.
  **Folder mode**: point at a sorted folder (`--media-root` gates it), review, Finish moves the
  files on disk.
- **Interruptions resume**: staged choices are saved to `review-session.json` in the folder (Mihon
  keeps them against the slot's job key, and on disk under `--session-dir`) *and* to the browser's
  `localStorage`, so a refresh, a closed tab or a crash brings the same selection back — committed
  work is never redone, because answered pictures leave `_ambiguous/` (media) and the `Needs review`
  category (Mihon).
- **Everything is logged before it is committed**: every stage, take-back and commit appends a line
  to `review-journal.jsonl` (media: in the sorted folder; Mihon: in `--session-dir`), rendered as a
  *What I already decided* list under the destinations. The snapshot is only a cache — if
  `review-session.json` is lost or corrupt, the staged list is rebuilt from the journal, so an
  interrupted pass resumes from the last action instead of from the top.
- **Finish commits what you selected, not the whole folder**: unpicked items stay in `_ambiguous/`
  as open questions (the response reports them as `unasked`/`remaining`), and a staged item that a
  narrower commit did not answer stays staged.
- **A pending item carries its own default**: every row shows the bucket the reading most likely
  points at (`default: Photographs 0.55`, or `keep 0.72` when it is already there) and the model that
  answered (`Qwen3-VL-8B-abliterated… ·2x` after re-asks). **Use defaults** stages every pending
  picture under that bucket in one click, so "sort the rest the way the model sees it" is one
  selection plus Finish — nothing is applied until then.
- **Review moves are atomic and metadata-first**: the sidecar lands before the picture, the
  picture arrives by rename (or a `.part` copy plus rename across filesystems), and a failed move
  leaves the picture pending with no orphan metadata in the destination bucket.
- **Re-ask model** sends the selection (or everything pending) back to the model for a fresh
  reading. It never moves a file: the sidecar's decision, shortlist and model name are refreshed,
  the pass counter goes up, and the journal records the change of mind — so a stale first reading
  can be argued with instead of parked forever.
- **A bare filename is only an answer when it is unique.** Two buckets may hold `IMG_0001.jpg`;
  answering by name then does nothing (and is reported as `unasked`) rather than deciding a file
  nobody looked at. Full paths always work.

| Route (JSON except where noted) | Purpose |
|---|---|
| `POST /api/media/queue` `{out, rules?}` | pending pictures + candidate chips |
| `POST /api/media/stage` `{out, staged[]}` | persist + journal the staged selection (crash resume) |
| `POST /api/media/review` `{out, answers[], on_reject?, dry_run?}` | apply one commit; returns remaining |
| `POST /api/media/recheck` `{out, paths?, rules?, limit?}` | ask the model again about pending pictures (moves nothing) |
| `POST /api/review/queue` (multipart backup) | same for a sorted Mihon backup |
| `POST /api/review/stage` `{job, staged[]}` | persist staged Mihon answers against the job key |

Media routes are **off** unless the slot is started with `--media-root DIR` (repeatable) and refuse
any path outside those roots — the slot never wanders the filesystem on a caller's word.

### `doctor` — the pre-flight, so a run fails before it starts

A Colab session is the expensive part. `doctor` answers *"is this setup able to run at all?"*
in one command, with a row per thing that has to be true:

```bash
python3 sorter.py doctor --url http://127.0.0.1:5001 \
  --input ~/Pictures/unsorted --out ~/Pictures/sorted
python3 sorter.py doctor --backup lib.tachibk --rules rules.json --json
python3 sorter.py doctor --url ... --second-url ... --session-dir ./state
```

| Row | Green means | Red means |
|---|---|---|
| `endpoint` | `/api/extra/version` answered, with the base **and** where it came from (`--url`, `$KCPP_URL`, `koboldcpp_endpoint.json`) | no URL configured, unreachable, or not the KoboldCpp port |
| `capabilities` | the build reports `vision: true` | `vision: false` — a text-only load (the presets name the fix) |
| `model` | the model name looks abliterated/uncensored | a general-chat model: it will refuse, and a refusal breaks the JSON contract |
| `context` | reported by `/api/extra/true_max_context_length` | `< 2048` tokens; `< 8192` is a warning (`--batch 1`) |
| `escalation` | `--second-url` is up, vision-capable, and has its own key | it is the primary endpoint again, unreachable, or unauthenticated |
| `pillow` | exact dimensions and ≤448 px downscaling | missing (still works, but probe costs more) |
| `rules` | the rules file (or the built-in taxonomy) loads, with bucket count and mode | missing, unreadable, or one bucket |
| `input` | the folder has pictures / the backup opens | nothing found, wrong format |
| `output` | writable, and ≥1 GiB free for a copy-only sort | unwritable, or the run would fill the disk |
| `overlap` | `--out` and `--input` are separate trees | the output is inside the input: it will be re-scanned |
| `session` | `--session-dir` is writable | staged review answers would be lost on a restart |

Every red row carries the command that fixes it, `WARN` rows are survivable, and `SKIP` rows
mean "you did not ask that question" (`--out` missing → no free-space row) — a skip is never a
pass. `--json` prints `{ok, kind, failures, warnings, checks[], next}` and exits 1 when anything
is `FAIL`, so it can gate a notebook cell. Run it **before** the first sort, and again after
switching presets.

### The Phase 0 worksheet — turn a run into numbers, not impressions

`WORKLIST.md` makes one real-device pass the gate for everything else, and a gate is only a gate
if it produces a table. After the run (and after the review loop has been through the flagged
items), one command reads the files the run already wrote:

```bash
python3 tools/phase0_report.py --out ~/Pictures/sorted            # the worksheet
python3 tools/phase0_report.py --out ... --json                   # same numbers, for a notebook
python3 tools/phase0_report.py --out ... --strict                 # exit 1 if a bar fails
python3 tools/phase0_report.py --out ... --audit 40 --seed 1      # sample the unreviewed 40
```

It reads `sort-report.jsonl`, `sort-manifest.jsonl` and the review artefacts
(`review-answers.jsonl`, then the journal, then `review-session.json`) — no model, no network, so
it runs against a folder copied out of Colab just as well as in the session that made it. The
sorter's Colab cell downloads it with the modules (`/content/libraryapp/tools/phase0_report.py`),
and the cell's fallback list carries it too, so a rate-limited notebook still gets the worksheet:

| Printed | Meaning | Bar |
|---|---|---|
| items, per-bucket count and share | what the run filed, and how unevenly | — |
| **who decided** — rule / model / default | how much the free rules layer actually carried | — |
| review volume | share of items flagged `needs_review` | ≤20% |
| **default-hit rate** | of the reviewed items, how many were *already* in the right bucket | ≥80% |
| escalation share | share re-asked by the `+2nd` pass — counted on its own line, never as a decider | ≤20% |
| **miss rate per bucket** | misses ÷ reviewed items in that bucket | recorded, not estimated |
| throughput | `ts` deltas in the manifest → items/minute, whole wall clock | fits a T4 |

Then a `Where the misses went` line (`Scenery -> Charts & Data (1)`) so Phase 1's prompt/rule
step has a target instead of a guess.

Four of the plan's seven measures are computed from the run itself (review volume, default-hit,
escalation share, per-bucket miss rate); the other three **cannot** be, and are printed as blanks on
purpose — VRAM headroom (`nvidia-smi` during the run), the one restored `.tachibk` on a phone, and
tokens per 100 items. A tool that filled those in would be inventing them.

The miss and default-hit rates only exist where a human looked, so a 100-item run reviewed four
times would report four items of truth. `--audit N` closes that hole: it writes
`phase0-audit.jsonl` with `verdict` empty for N seeded-random **unreviewed** items — fill in `ok`
or the bucket it should have been, and the next run folds them in automatically (no `--labels`
needed) as if they had been reviewed.

#### The Mihon half — the same worksheet, for categories

Phase 0 is two runs, not one: ≥50 picture items **and** ≥50 Mihon entries. The Mihon run leaves
`<backup>.report.jsonl` next to the backup, so the same tool scores it:

```bash
sorter.py mihon --backup lib.tachibk --out lib.sorted.tachibk --limit 50
python3 tools/phase0_report.py --mihon lib.sorted.tachibk --session-dir ./state
python3 tools/phase0_report.py --mihon lib.sorted.tachibk --audit 20 --seed 1
```

Same bars, same table — the only differences are the nouns (`Category` instead of `Bucket`,
entries instead of items) and where the truth comes from. A Mihon pass has no
`review-answers.jsonl`: the CLI writes the backup and asks for an answers file, while the pane
journals a `commit` with the titles it moved. So the truth order is **the pane's journal
(`--session-dir`) → `phase0-audit.jsonl`** (hand labels, picked up automatically once filled
in). Categories touched, review volume, escalation share and per-category miss rate all come
out the same way — including the `Where the misses went` line
(`Scenery -> Charts & Data (1)`).

`--audit N` for the Mihon half writes `phase0-audit.jsonl` **next to the backup** with the
entry's `key` **and** its `title`, because nobody can label a row made of `1:m/1234` by hand.

### The demo run — the whole pipeline with no model at all

Before a Colab session exists, `tools/demo_run.py` builds the **artefacts** a finished run
leaves behind (pictures, sidecars, report, manifest, taxonomy, review answers, hand audit) so
the pane and the worksheet can be exercised for free:

```bash
python3 tools/demo_run.py --out demo-run              # write the demo library
python3 tools/phase0_report.py --out demo-run/out     # the worksheet, all bars PASS
python3 tools/demo_run.py --out demo-run --serve      # /start and /review on 5013
```

12 synthetic pictures go into 7 buckets, 2 land in `_ambiguous/`, one hand-labelled miss stays
visible, and every Phase 0 bar passes — so `--strict` exits 0 and a *broken* worksheet tool
shows up as a failing demo instead of a bad surprise on a T4. Nothing talks to KoboldCpp;
`/api/doctor` from that server is red on the endpoint row, which is the correct answer for a
demo with no VM. `demo-run/DEMO.md` repeats the commands with that run's paths.

### Perception is cached, policy is not

`sorter.py` caches the **labels** (`subject`/`content`/`dimension`/`nsfw`/tags/evidence) per file
sha256, and re-applies `rules.json` on every run. Editing the rules re-buckets an entire folder
instantly with **zero** model calls; only genuinely unseen files cost anything. (Mihon mode
caches the model's verdict instead, keyed to a fingerprint of the rules — rename a bucket and
the stale answer is dropped rather than reused.)

Accepted suggestion buckets are written to `learned-rules.json` (`<backup>.learned-rules.json`
for Mihon): a complete rules file with the new bucket seeded from the labels/genres that wanted
it. Pass it as `--rules` next time and the sorter stops asking.

### Librarian and sorter: two jobs, one library, one model endpoint

They are not rivals and they do not share a "section" of state — they answer different
questions and are reconciled at three points only.

| | `librarian.py` | `sorter.py` |
|---|---|---|
| Question | *which one was that title?* (identify, search, verify) | *where does it belong?* (decide, file, review) |
| Input breadth | up to 5 pictures per request (cover + pages) | one picture, or a backup's metadata |
| Image budget | **≤448 px** JPEG — breadth over detail | **≤1024 px** — small text *is* the evidence |
| Output | `index.json` + `.full.jsonl` (byte-exact records) | `out/<bucket>/` copies + sidecars + `sort-report.jsonl` |
| Writes into your library | never | Mihon backup + `ComicInfo.xml` (+ copies) |
| Cost control | resize + ≤4-image batches | perception cache + escalate only the unresolved |

The reconciliation, concretely:

1. **One image-preparation path** — `librarian.prepare_image(path, max_side, quality)` is a
   single function both tools call (`encode_image` for the indexer, `prepare_image_item` for the
   sorter). The old 448-px hard cap was a *policy*, not a law: the policy differs per job, the
   code no longer does. That is the compromise — no duplicated shrink logic, no silent
   "sent the full-size original" fallback.
2. **One plumbing layer** — endpoint discovery, SSE chat calls, think-stripping, JSON
   extraction, atomic writes and the abliterated-model warning all live in `librarian.py`;
   `sorter.py` imports them instead of re-implementing (that is why both show the same
   `endpoint OK: … [vision=True …]` banner).
3. **One run order, shared endpoint** — index first (`librarian`), then sort (`sorter`), then
   upscale if asked (`manga-picture-upscale`). All three can use the same KoboldCpp preset; on a
   single T4 they queue, they do not run concurrently. Nothing in one tool depends on another's
   cache, so any of them can be re-run alone.

Where they deliberately stay separate: prompts (identify vs decide), caches (`index.json` vs
`sort-cache.jsonl`), and refusal handling (the sorter never refuses a caption, the indexer
prefers accurate attribute extraction).

### Upload bounds, formats, and the vision guard

- `--max-side N` (default 1024) downscales an upload whose longest side exceeds N px before it
  goes on the wire (Pillow required; without it you get a warning for very large files). Image
  token cost scales with area, so this is the context-budget guarantee for a folder of phone
  photos — `--max-side 0` disables it, `--resize` keeps librarian's stricter ≤448 px path.
- Only formats the vision front-end can actually decode are picked up by default
  (`jpg/jpeg/png/webp/gif/bmp`). `--ext tif,avif` opts into more, with a warning that they may
  fail server-side mid-run.
- Before a run that will send pictures, the tool asks `/api/extra/version` and **refuses to
  start** on a text-only endpoint (`vision=false`) instead of failing item by item.
- `--require-abliterated` turns the model-name warning into a hard stop.

### Filter tags — what nh-dw's `library.html` filters on

Every bucket publishes `tags`: short, lowercase chips that a browser page can build its filter
from without understanding the rules engine. They come from the bucket's `"tags"` list when the
rules file gives one, otherwise from its own match terms plus its name, so a rules file that
never mentions tags still produces a usable filter.

They land in three places, all written by the run:

| File | Field | Use |
|---|---|---|
| `taxonomy.json` (in `--out`) | `buckets[].tags` | one small file for the whole taxonomy: build the chip list once, no sidecar reads |
| `<file>.png.json` (sidecar) | `bucket_tags` | the stable half — the chips this picture's bucket publishes |
| `<file>.png.json` (sidecar) | `tags` | `bucket_tags` first, then the model's own visual tags for this picture |
| `sort-report.jsonl` (a row) | `tags` | the same list, so the worksheet and a JSON consumer see it too |

```json
{"bucket": "Scenery",
 "bucket_tags": ["scenery", "landscape", "background"],
 "tags": ["scenery", "landscape", "background", "rain", "street"]}
```

Tags are **filter chips, not match conditions**: adding `"tags": ["portrait"]` to a bucket does
not make the rule fire on portraits — `any`/`all`/`none` still decide. That split is deliberate:
renaming a chip must never change where a file goes.

### Rules file

```json
{
  "default_bucket": "Unsorted",
  "mode": "auto",
  "confidence_floor": 0.55,
  "allow_new_buckets": true,
  "new_bucket_min_items": 2,
  "buckets": [
    {"name": "Vanilla", "priority": 20,
     "any": {"genre": ["romance", "slice of life"], "tag": ["wholesome", "vanilla"]},
     "none": {"tag": ["guro", "scat"]},
     "description": "gentle, non-explicit romance/fluff"},
    {"name": "Volumes", "priority": 15, "any": ["re:vol\\.?\\s*\\d+"]}
  ]
}
```

| Key | Meaning |
|---|---|
| `any` | at least one term must hit (dict of namespaces, or bare term list) |
| `all` | every term must hit |
| `none` | if any term hits, the bucket is disqualified |
| `priority` | higher wins; matched-term count only breaks ties |
| `description` | sent to the model as the bucket's meaning — this is how the model learns *your* taste |
| terms | `namespace:value` (`genre:`, `tag:`, `subject:`, `content:`, `dimension:`, `nsfw:`, `author:`, `aspect:`, `size:`) · bare word (word-boundary match on title/description/caption) · `re:<regex>` |
| bucket without `any`/`all` | matches everything — keep it last, or leave it out to let the model decide |

### Automatic vs asking about new tags

| Mode | Behaviour |
|---|---|
| `--auto` | never prompts. Suggested buckets are created only with `--accept-suggestions`, and only when at least `--accept-min` (default: rules' `new_bucket_min_items`) items want them |
| `--confirm` | after classification, prints the suggested new buckets with item counts and asks once: `a` = all, `n` = skip, `1,3` = those. Accepted ones become real buckets, then the run is unattended |
| neither | asks when stdin is a terminal, stays unattended when it is not (cron/Colab safe) |

`--dry-run` classifies and writes only the report; `--limit N` is the smoke-test knob;
`--require-abliterated` refuses to start on a filtered model.

### Never stalls, never loses data

| Risk | Handling |
|---|---|
| model refuses / returns prose | `extract_json` → per-batch retry → per-item retry → default bucket + report row |
| endpoint dies mid-run | decisions are cached in `<out>.cache.jsonl`; re-run resumes exactly where it stopped |
| cover 404 / offline | that item is decided from metadata, or defaulted, and flagged |
| one bad image in a folder | counted, skipped, run continues |
| wrong output path | input backup is never opened for writing; `--out` == `--backup` is refused |
| corrupt rewrite | output is re-parsed and validated (counts + category orders) before promotion |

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
16k — which is the whole reason the notebook ships two presets (`Library Find` at 32768 for scans
and `--jinja` Task mode, `Library Sort` at 16384 for `media`/`mihon`).

**A model that does not fit in VRAM still loads.** `--gpulayers` defaults to `-1` (autofit): as many
layers as fit in VRAM, the rest on the CPU out of system RAM, so a free Colab T4 (15 GB VRAM +
~12 GB RAM) can hold a 30B — at Q3/Q4 with layers spilled. What that costs is *prefill time*, and
this job is prefill-bound (one 1024 px picture ≈ 1.3k tokens), so a spilled model belongs behind
`--second-url` where it only sees the hard 5–10%, never in the bulk pass. `MODEL.md` has the
arithmetic. Full model menu + the contract for nh-dw-2.0: **`library-app/NHDW_HANDOFF.md`**.

## Install and tests — `pyproject.toml`

Nothing needs installing to *use* this from Colab: the notebook downloads the files with the
contents API (see `tools/check_colab_packages.py`), so a checkout is the primary way to run it.
A developer machine can install the directory instead:

```bash
pip install -e 'library-app[images]'   # Pillow is the only optional dependency
library-sorter --help                  # sorter.py  (mihon / media / serve / review / suggest)
library-librarian --help               # librarian.py (index / find / embed / tags / describe)
```

`images` is the only extra. Both tools are standard library only; without Pillow the sorter falls
back to its file-header probe and the librarian to whatever the sidecars already say, so nothing
breaks and nothing is silent — `check_model` still reports what it has. `python -m pyflakes` and
the suites need no install at all:

```bash
python -m unittest discover -s library-app/tests -t library-app   # both suites, 225 tests
```

`TestPackaging` reads `pyproject.toml` and fails if it drifts: a script pointing at a function that
moved, a module missing from the manifest, or the README forgetting the extra.

## Tests

```bash
python3 library-app/tests/test_librarian.py   # 63 tests
python3 library-app/tests/test_sorter.py      # 203 tests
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

`test_sorter.py` (203 tests, same mock-server approach) covers the protobuf codec (wire order and
unknown fields), gzip/zip/raw backup containers, category creation + membership merge +
`favorite` defaulting, report/cache output, `--out == --backup` refusal, dangling-order
tolerance, the rules engine (priority, tie-break, `all`/`none`, namespaces, `re:` terms, word
boundaries, catch-alls), ComicInfo.xml create/merge/idempotence/broken-file recovery, header
probing, the media flow (buckets, sidecars, manifest, tree layout), resume-without-re-asking,
garbage model output falling back instead of aborting, suggestion accept/reject, and the
abliterated-model guard, plus the robustness layer added after review: label-synonym
canonicalisation (`human`→`character`, `candlestick chart`→`stock_chart`), batched replies matched
by the model's own `index` instead of position, ambiguity detection from `alternatives[]`, the
escalation pass (`+2nd`), rules-edit re-bucketing from cached labels with zero model calls, cached
answers dropped when the rules fingerprint changes, unique decision keys for url-less entries,
vision-capability refusal, upload downscaling, bucket-folder collisions, learned-rules write-back,
the `_ambiguous/` + `Needs review` yes/no review loop (media and Mihon) including the
`next`/`ask`/`reject` fall-through and bucket-by-name answers, and the `serve` HTTP slot
(health, auth, sort, dry-run, classify, review), and the layering of the split
(all 163 `__all__` re-exports resolve, the façade and `library_sorter/` share the same objects, no
moved definition is duplicated, and importing all eleven modules never drags in the entry point),
the packaging manifest (`pyproject.toml` parses, every console script resolves, the declared
modules equal the directory, the README documents the extra), and the two-endpoint split
(`--second-url` routing, per-endpoint bearers, a dead escalation endpoint leaving the first reading,
and the slot forwarding the flags), and the Phase 0 worksheet (`tools/phase0_report.py` against a
synthetic report + answers + journal: the per-bucket counts and miss rates, deciders kept apart from
the escalation count, `--strict` exiting 1 on a failed bar, the seeded `--audit` skeleton, and a
filled-in audit file being picked up without `--labels`).

## Roadmap

- [x] Model selection + Colab presets (one per job: `Library Find 8B` / `Library Sort 8B`, both
      Qwen3-VL-8B-abliterated-v2 Q6_K + mmproj), hardened launch cell (readiness poller, capability
      JSON, `CoLoadEmbeddings`, `--jinja`, `ApiPassword`)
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
- [x] **Sorter** (`sorter.py` → `library_sorter/`): rule-first bucketing for Mihon backups
      (categories + ComicInfo.xml, add-only, validated rewrite) and for arbitrary picture folders
      (2D/3D/real, character vs object vs screenshot vs chart), with model fallback, suggestion
      confirm/auto, resume, a two-pane review loop with a journal, an HTTP slot, a pre-flight doctor, and 203 offline
      tests. The escalation pass can run on a second endpoint (`--second-url`), and
      `tools/phase0_report.py` turns a real run into the seven Phase 0 numbers.
- [ ] Sorter: validate a rewritten `.tachibk` on a real phone restore (Mihon + a TachiyomiSY
      fork) — schema is confirmed in source, but a round-trip through the app is the final word.
- [ ] Sorter: expose the media taxonomy per-bucket `tags` in the sidecar so the nh-dw-2.0 UI can
      filter sorted folders the same way it filters the library.

> The tunnel URL changes every Colab session — always read it from the banner / endpoint JSON
> fresh. The endpoint is only alive while the Colab VM runs (keep the tab open, answer captchas).
