# NHDW_WIRING — wire **both** new features in one session

This is the single briefing for the nh-dw-2.0 agent session. Two features landed in this
repository that the extension has to talk to, and they are deliberately shaped the same way so
one pass wires both:

| Feature | Folder | Slot | Port | Default token header |
|---|---|---|---|---|
| **Library sorter** (Mihon categories + picture buckets + yes/no review) | `library-app/sorter.py` | `library-sorter` | **5013** | `X-Library-Sorter-Token` |
| **Manga/manhwa upscaler** (still-image upscale, strips, batch/CBZ) | `manga-picture-upscale/` | `manga-picture-upscale` | **5012** | `X-Manga-Upscale-Token` |

Existing slots stay where they are: Translator **5002**, redraw-harness **5010**,
video-enhancer **5011**. Do not merge settings, tokens, or routes between them.

Both slots share the same contract shape, which is the whole point of this document:

- `GET /api/extra/version` and `GET /api/health` → identity + capabilities, no auth on the
  public probe path *unless* a token is configured (then every `/api/*` call needs it);
- token accepted three ways: the slot header, `Authorization: Bearer <token>`, or `?token=`;
- `OPTIONS /api/*` → **204**, CORS headers on every response (`*` by default, or the exact
  `--cors-origin` allowlist, never credentials);
- errors are `{"error": "..."}` with **400** caller mistake, **401** auth, **413** too large
  (upscale), **502** model/FFmpeg failure, **500** internal;
- no caller ever supplies a command, a path, or a model file location.

---

> **2026-12-29 update:** `library-app/NHDW_UPDATE-HANDOFF.md` is now the
> consolidated nh-dw update plan — it adds the **video-enhancer (5011)**
> wiring plan, the **librarian Chat/Task alignment** (nh-dw plan §5/Phases
> 9–10 vs the shipped backend, incl. reconciliations R1–R5), and the
> **hardening sequence** (token/CORS/bind fixes, phased both-sides-safe)
> that this doc's shared contract below must ship through. This file remains
> the normative detailed contract for the sorter (§3) and upscaler (§4)
> endpoints; read the update handoff first for sequencing, then this file
> for field-level detail.

## 1. Start both slots (operator host, behind your tunnel)

```sh
# sorter: needs KoboldCpp for anything that is not --mode offline
python3 library-app/sorter.py serve --host 0.0.0.0 --port 5013 --token '<secret>' \
  --url 'https://<colab-public-url>' \
  --rules library-app/rules.json --media-rules library-app/media-rules.json

# upscaler: FFmpeg is external; a learned model needs an operator command
manga-picture-upscale-slot --host 0.0.0.0 --port 5012 --token '<secret>' \
  --models-dir /path/to/weights \
  --upscale-command 'realesrgan-ncnn-vulkan -i {input} -o {output} -n anime'
```

`--host 0.0.0.0` only when the tunnel is the intended exposure; otherwise leave both on
`127.0.0.1`. Set a token before either leaves localhost.

---

## 2. Health-gate both, then offer the tabs

```js
const SLOTS = {
  sorter:  { url: sorterUrl,  token: sorterToken,  header: "X-Library-Sorter-Token",
             result: "LibrarySorter",       slot: "library-sorter" },
  upscale: { url: upscaleUrl, token: upscaleToken, header: "X-Manga-Upscale-Token",
             result: "MangaPictureUpscale", slot: "manga-picture-upscale" },
};

async function health(entry) {
  const response = await fetch(`${entry.url}/api/extra/version`, {
    headers: entry.token ? { [entry.header]: entry.token } : {},
  });
  const identity = await response.json().catch(() => ({}));
  if (!response.ok || identity.result !== entry.result || identity.slot !== entry.slot) {
    throw new Error(identity.error || `${entry.slot} unavailable`);
  }
  return identity;   // capabilities below decide which buttons appear
}
```

| `health.capabilities` | Means | Show when true |
|---|---|---|
| sorter `sort_mihon_backup` | `/api/sort/mihon` works | "Sort my library" |
| sorter `classify_image` | a model endpoint is configured | "Where does this belong?" |
| sorter `review_answers` | `/api/sort/review` works | the yes/no review queue |
| sorter `media_review` | the slot was started with `--media-root` | the folder two-pane review (browser on the operator host) |
| sorter `media_folder_sort` | always `false` — a phone cannot hand over a local folder | keep media *folder sorting* in the CLI; only *review* is HTTP |
| sorter `second_opinion` | the slot was started with `--second-url`: escalations and "Re-ask model" go to a different endpoint than the bulk pass | nothing to gate — informational; `health.second_endpoint` names it |
| upscale `still_image_upscale`, `strip_slicing`, `upload_download` | upscaling is available | "Upscale page" |
| upscale `learned_models_runnable` | an operator command is configured | offer *learned* model names; otherwise offer lanczos only and say it is a resize |

`health.vision === false` on the sorter means the model cannot see; then `classify_image`
is `false` too and only rules-only sorting is honest.

---

## 3. Sorter contract (`library-sorter`, 5013)

### 3.1 `POST /api/sort/mihon` — sort a backup, get a restorable backup

`multipart/form-data`, one file part named **`file`** (the `.tachibk` / `.proto` / `.proto.gz`
backup), plus optional fields:

| Field | Values | Meaning |
|---|---|---|
| `mode` | `offline`, `metadata`, `auto`, `thumbnail` | `offline` = rules only, zero tokens; `auto` = metadata, then the cover, then the default bucket |
| `dry_run` | `1`/`true` | return JSON with the plan instead of a backup |
| `all_entries` | `1`/`true` | also sort catalogued entries that are not in the library |
| `rules` | rules JSON **text** | sort with these buckets instead of the slot's `--rules` file |

Response **200** `application/octet-stream` = the sorted backup bytes
(`Content-Disposition: attachment; filename="sorted.tachibk"`), with:

```text
X-Sorter-Buckets: Doujin,Manga,Manhwa / Manhua      (names, comma separated)
X-Sorter-Review: 3                                   (how many are guesses)
```

`dry_run` response **200** `application/json`:

```json
{"entries": 412, "buckets": {"Manga": 300, "Doujin": 61, "Unsorted": 51},
 "review": 51, "questions": [{"key": "1:abc#3", "title": "…", "bucket": "Doujin",
 "question": "Keep this in Doujin?",
 "candidates": [{"bucket": "Manga", "p": 0.58, "why": "runner-up reading"}]}],
 "rules": ["Doujin", "Manga", "…"], "dry_run": true}
```

The extension must **save the returned bytes to a new file** and tell the user to restore it in
Mihon (Settings → Backup → Restore). Never write into Mihon's own database, never overwrite the
uploaded backup, and always re-read `X-Sorter-Review` to know whether a review pass is worth
offering.

### 3.2 `POST /api/sort/review` — the yes/no queue (only yes or no)

Every guessed entry keeps its decided category **and** is added to the `Needs review`
category (`health.review_category`), so one Mihon filter shows every guess. Ask the user one
question per entry — nothing else:

```json
POST /api/sort/review      multipart: file=<the sorted backup>, fields:
  answers        JSON array  [{"key": "1:abc#3", "answer": true},
                              {"key": "1:abc#4", "bucket": "Manhwa / Manhua"},
                              {"key": "1:abc#5", "answer": false},
                              {"keys": ["1:abc#6", "1:abc#7", "1:abc#8"],
                               "bucket": "Doujin"}]
  reject_bucket  optional    last resort when no runner-up exists (default "Unsorted")
  review_category optional   default "Needs review"
```

A row may address **one** item (`key`) or **many** (`keys`, or `items`/`titles`) — that is the
"move all selected to X" click: one object in the array, one request, one commit.

- `answer: true` → the entry stays in its category, the `Needs review` membership is removed.
- `"bucket": "<name>"` → **straight to the correct category** (it is created if the slot's rules
  do not have it yet); the guessed category is removed and `Needs review` is cleared. This is the
  "I know where it goes" button — no second sort needed.
- `answer: false` → the category this run added is removed, `Needs review` is cleared, and the
  entry moves to the **next possible bucket** from `candidates` (the runner-up reading). Only
  when there is no candidate does it use `reject_bucket`. Memberships that existed **before**
  the sort are preserved (the report says which order the run added).
- Unanswered entries default to "keep" — the server never blocks on a prompt.
- Nothing parked for review → **200** with the input backup returned unchanged (idempotent).
- Response is the reviewed backup bytes. Save it as a new file; restore the same way.

Question text comes from the sort response (`question` field) — do not invent your own wording,
because the CLI's `sorter.py review` asks exactly the same sentence.

### 3.3 `POST /api/classify` — "where does this picture belong?"

`multipart/form-data`, one image part named `file` (png/jpg/jpeg/webp/bmp/gif), optional
`escalate=1` for the second-opinion pass. Response **200**:

```json
{"bucket": "Objects", "source": "rule+2nd", "confidence": 0.85,
 "why": "three faces visible, the fourth is out of frame",
 "needs_review": false, "question": "",
 "labels": {"subject": "object", "content": "product_shot", "dimension": "real_life",
            "nsfw": "safe", "tags": ["bezel"], "evidence": "…", "alternatives": […]},
 "probe": {"w": 1024, "h": 768, "fmt": "png"}, "review_group": "_ambiguous"}
```

This is the same decision the CLI writes into a sidecar; it is a *suggestion*, so the extension
should show the bucket + evidence and let the user accept it.

### 3.3b `POST /api/review/queue` — draw the review screen without re-asking the model

`multipart/form-data`: `file` = the sorted backup (required), optional second part
`report` = `<out>.report.jsonl` if you kept it, optional field `job` = the `X-Sorter-Job`
header from the sort. Response **200** `application/json`:

```json
{"pending": 51, "review_category": "Needs review", "reject_bucket": "Unsorted",
 "buckets": ["Doujin", "Manga", "Manhwa / Manhua", "…"],
 "source": "job-cache",
 "items": [{"key": "1:abc#3", "title": "…", "genres": ["Drama"],
            "bucket": "Doujin", "question": "Keep this in Doujin?", "confidence": 0.62,
            "candidates": [{"bucket": "Manga", "p": 0.58, "why": "runner-up reading"}]}]}
```

- `source: "job-cache"` — the slot remembers the last 16 sorts, so the returned backup resolves
  to the full queue **with candidates**; `X-Sorter-Job` on the sort response is that key.
- `source: "backup"` — parsed from the backup alone (bucket + question, empty `candidates`);
  degrade gracefully, it is not an error.
- Uploading the `report` part gives candidates even after the cache evicted the job.
- This route never calls the model and never writes anything.

### 3.4 `GET /api/rules` — the taxonomy in force

```json
{"mihon": {"kind": "mihon", "buckets": [{"name": "Manga", …}], "default_bucket": "Unsorted"},
 "media": {"buckets": [{"name": "Objects", …}], "default_bucket": "Other"}}
```

Use it to render a category picker instead of hard-coding bucket names in the extension.

### 3.4b `GET /start`, `GET /docs/<name>`, `GET /api/doctor` — navigation and pre-flight

nh-dw links; it does not shell out. So the slot serves the map, and the extension only has to put
**one** link in its navigation:

| Route | Auth | Answer |
|---|---|---|
| `GET /start` (alias `/start.html`) | none | the start page: doctor (live), review pane, worksheet commands (both halves), the no-model demo, the docs. Carries `?token=` through to `/review` |
| `GET /review` (= `/`) | none | the two-pane review page |
| `GET /docs` | none | an index of the allow-listed documents |
| `GET /docs/<name>` | none | that document as `text/plain`. `name` must be in `DOCS` (`README.md`, `MODEL.md`, `WORKLIST.md`, `REVIEW.md`, `CHANGELOG.md`, `NHDW_HANDOFF.md`, `NHDW_WIRING.md`, `WORKLOG.md`); anything else — including `../` — is a **404** |
| `GET /api/doctor` | **slot token** | `sorter.py doctor` as JSON (below), cached 30 s |

```json
{"ok": false, "kind": "media", "failures": 1, "warnings": 0,
 "checks": [{"name": "endpoint", "status": "FAIL", "detail": "no endpoint configured",
             "hint": "pass --url http://..."}, …],
 "next": "python3 sorter.py media --limit 5 --dry-run …",
 "checked_at": "2026-12-27T10:00:00+00:00", "source": "slot"}
```

`status` is `ok` / `warn` / `FAIL` / `skip`. Render all four differently: **`skip` means "not
asked", not "fine"** — the slot has no run folder of its own, so `input`/`output`/`overlap` come back
`skip` until the operator runs the CLI with `--input`/`--out`. Every `FAIL`/`warn` carries a `hint`
with the command that fixes it, and `failures > 0` is the only thing worth blocking on.

Two integration notes:

- **Do not poll faster than the cache.** The answer is cached for 30 s; a UI that refreshes on tab
  focus is fine, a `setInterval(…, 1000)` just re-renders the same payload.
- **The page needs the token to fetch the doctor** but not to load. If the slot has a token, deep-link
  `/start?token=<secret>` and the page passes it to `/api/doctor` (header) and `/review` (query).

### 3.4c `taxonomy.json` and sidecar `tags` — what `library.html` filters on

A sorted folder carries `<out>/taxonomy.json` (written by every `sorter.py media` run) and one
sidecar per picture. Both publish the same per-bucket chips:

```json
{"version": 1, "mode": "auto", "default_bucket": "Other",
 "buckets": [{"bucket": "Scenery", "priority": 20, "description": "…",
              "catch_all": false, "tags": ["scenery", "landscape", "background"]}, …]}
```

```json
{"bucket": "Scenery",
 "bucket_tags": ["scenery", "landscape", "background"],
 "tags": ["scenery", "landscape", "background", "rain", "street"]}
```

Build the filter from `taxonomy.json` once (no per-file reads), then filter files by their sidecar
`tags` (bucket chips first, then the model's own visual tags). Tags are **chips, not match
conditions**: they never decide where a file went, so a UI can rename or group them without touching
the sorter's behaviour.

### 3.5 What the sorter will never do

- touch or delete the input backup, `ComicInfo.xml` of unrelated folders, or the source images;
- send command text anywhere (it takes a *backup* or an *image*, never a command);
- sort a local folder over HTTP (that stays `sorter.py media` on the operator host);
- upscale anything (that is 5012).

---

## 4. Upscaler contract (`manga-picture-upscale`, 5012)

Unchanged and already specified in [`../manga-picture-upscale/INTEGRATION.md`](../manga-picture-upscale/INTEGRATION.md);
the summary the extension needs:

| Route | Purpose |
|---|---|
| `GET /api/extra/version`, `/api/health` | identity + `ffmpeg_available`, `learned_backend_configured`, `models_bundled:false`, `max_upload_bytes` |
| `GET /api/models`, `/api/presets` | still-image catalog, recommendations, caps |
| `POST /api/build` | JSON → command lines, `executed:false`, never runs |
| `POST /api/upscale` | multipart `file` + `content_type`, `scale`, `format`, `strip_height`, `overlap`, `image_quality`, `upscale_model` → **raw image bytes** + `X-Manga-Upscale-Scale`, `X-Manga-Upscale-Model` |
| `OPTIONS /api/*` | 204 preflight |

Rules that matter for a combined session:

- A JSON body on `POST /api/upscale` is now **400**, not a 200 plan — use `/api/build` for
  dry-run plans. (Changed in this pass; an old client that posted JSON there was silently
  getting `executed:false` and reporting success.)
- The source image is never overwritten; save the returned blob as a new file.
- Requesting a named learned model without an operator `--upscale-command` is **400**: never
  substitute lanczos and call it that model.
- Tall manhwa strips need `strip_height` (and `overlap` for learned backends) or the upscale
  risks OOM; the slot stitches and verifies the result dimensions.
- `GET /api/health` still reports `models_bundled:false` and `learned_backend_configured:false`
  on a stock install — say so in the UI instead of promising a learned upscale.

---

## 4b. Manual review at scale: batch selection + the trade-window pattern

Fifty pendings are not fifty dialogs. Treat review as **two panes**:

```text
+-- pending (review queue) ----------------+   +-- destinations ----------------------+
| [x] Mystery        -> Doujin?  [Manga .58] |   |  Keep in Doujin          (answer) |
| [x] Another Title  -> Manga?   [Doujin .51]| > |  Manga                   (bucket) |
| [ ] A Third        -> Manga?              |   |  Manhwa / Manhua         (bucket) |
| ... 48 more                               |   |  Next bucket (runner-up) (answer:false)
+-------------------------------------------+   +------------------------------------+
                       [ Commit 2 moves ]   [ Undo ]   [ Cancel ]
```

**Interaction, in the order that avoids mistakes**

1. **Load** — `POST /api/review/queue` once, render the left pane. Show `question` verbatim and
   the candidate chips as one-tap destinations (they are already ranked).
2. **Click to move it over** — clicking an item stages it in the right pane and it leaves the
   visible pending list. **Clicking it in the right pane sends it back** — the trade-window
   behaviour: nothing is decided, the item is only on the other side of the trade.
3. **Batch it** — checkbox multi-select with shift-range, plus the three helpers that matter:
   *all items with this candidate* (e.g. every `Doujin .58`), *all items currently in this
   bucket*, and a title search box. Select 20, click one destination chip, all 20 are staged.
4. **Commit** — one request, one array:

   ```js
   const answers = [];
   for (const [destination, items] of groupBy(staged, i => i.destination)) {
     const keys = items.map(item => item.key);
     answers.push(destination.kind === "keep" ? { keys, answer: true }
                : destination.kind === "next" ? { keys, answer: false }
                : { keys, bucket: destination.bucket });
   }
   const form = new FormData();
   form.append("file", sortedBackupBlob, "sorted.tachibk");
   form.append("answers", JSON.stringify(answers));
   // POST /api/sort/review -> reviewed.tachibk; save as a NEW file, then restore
   ```

5. **After commit** — save the returned bytes beside the sorted backup (the input is never
   modified). If something still looks wrong after restoring, re-run review on the *sorted*
   file: answered items are gone from `Needs review`, so the queue only shows what is left.

**Why this is safe**

- Staged is not written: until Commit there is no request at all; Cancel/Undo is client state.
- The server never mutates the uploaded backup, and a review only removes the category the sort
  added plus the `Needs review` membership — pre-existing categories survive.
- Answers are keyed to entries, not positions; unanswered entries default to **keep**, so a
  half-finished session cannot scatter the library. Re-sending the same answers is idempotent.
- Every destination is explicit: "next bucket" = `answer:false` (server picks the runner-up),
  a named bucket = `bucket:"X"` (created if missing), a deliberate park =
  `bucket:"<reject_bucket>"` — never an implicit delete.
- The CLI asks the same question with the same text, so reviewing on the phone and later running
  `sorter.py review` stay consistent.

## 4c. Same two panes for the standalone sorter (folder to bucket)

The standalone sorter gets the identical interaction, one level lower: items are pictures in
`<out>/<bucket>/_ambiguous/`, destinations are buckets (`--media-root` gates the routes).

```json
POST /api/media/queue     {"out": "/home/me/Pictures/sorted", "rules": "rules.json"}
 -> {"root": "...", "pending": 7, "buckets": ["Characters", "Objects", …],
     "items": [{"path": ".../Objects/_ambiguous/odd_a.png", "name": "odd_a.png",
                "bucket": "Objects", "question": "Keep this in Objects?",
                "evidence": "bezel and a seam are visible…", "confidence": 0.55,
                "candidates": [{"bucket": "Photographs", "p": 0.5, "why": "next best reading"}],
                "default": {"bucket": "Objects", "p": 0.55, "keep": true},
                "model": "Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K", "passes": 0}],
     "staged": [...], "committed": 12, "session": ".../review-session.json",
     "journal": [{"t": "...", "event": "stage", "changes": [{"id": "...", "to": "Photographs"}]}]}

POST /api/media/stage     {"out": "...", "staged": [{"id": "odd_a.png", "bucket": "Photographs"}]}
POST /api/media/recheck   {"out": "...", "paths": [".../odd_a.png"], "limit": 25}
 -> {"asked": 1, "updated": 1, "failed": 0, "model": "Qwen3-VL-8B-abliterated…",
     "remaining": 1, "items": [...refreshed...]}      # nothing moves, only the reading
POST /api/media/review    {"out": "...", "answers": [{"keys": ["odd_a.png"], "bucket": "Photographs"}],
                           "on_reject": "next", "dry_run": false}
 -> {"asked": 1, "kept": 0, "moved": 1, "skipped": 0, "remaining": 0, "session": "…"}
```

- The same page (`GET /` on the slot) drives both modes: Mihon = upload a sorted `.tachibk`,
  folder = type the sorted folder path. Click to stage, click in the destination pane to take it
  back, `Finish` commits once.
- Media routes are off without `--media-root DIR` and refuse any folder outside those roots.
- A non-loopback `--host` with an empty `--token` is refused at startup (`--allow-anonymous`
  overrides, and warns): the slot can move files and rewrite backups, so an exposed port must be
  authenticated. The review page never contains the token.
- `on_reject` semantics are the slot's own (`next` = runner-up bucket, `reject` = `_rejected/`),
  identical to the CLI flags — and the commit resolves them with the **same** ruleset the queue
  used (`--media-rules` or the folder's `rules.json`), so the pane cannot promise one bucket and
  file another.
- `default` is where "use the default" would file the picture: the reading with the highest
  probability, which is its current bucket only when that reading is at least as strong as every
  alternative. `model` names what answered (recorded in the sidecar at sort time), and `passes`
  counts re-asks.
- A bare filename answers nothing when two pending pictures share it (full paths always work);
  the unsafe case is reported as `unasked` instead of guessing.

## 4d. Interruptions: nothing is redone from scratch

Both modes already make committed work durable — answered pictures leave `_ambiguous/`, answered
Mihon entries leave `Needs review`, and every decision lands in `review-answers.jsonl` /
`<backup>.review.jsonl`. On top of that, the *uncommitted* selection survives a crash three ways:

| Where | What it holds | Survives |
|---|---|---|
| `review-journal.jsonl` (folder, or `--session-dir` for Mihon) | append-only log of every stage / take-back / commit, with the items and their destinations | everything — this is the record of the whole pass, and the recovery source |
| `review-session.json` in the sorted folder | last staged list + committed count (a cache over the journal) | slot restart, browser crash, machine reboot |
| `--session-dir` `stage-<job>.json` | staged Mihon answers keyed by the sorted-backup digest | slot restart: re-sort the same backup, the digest matches, the pane comes back |
| slot job cache (16 sorts, keyed by `X-Sorter-Job`) | staged Mihon answers per sorted backup | tab crash; lost on slot restart, which is what `--session-dir` fixes |
| browser `localStorage` (per folder / job) | the same staged list, restored on load | everything except a different browser |

Every stage / take-back / commit is logged *before* it is applied, so "what did I already decide?"
has an answer even when the pass never reached `Finish`. If `review-session.json` is missing,
unreadable or carries no staged list, `read_session` replays the journal instead.

The queue routes return that staged list (`staged`), so the page re-opens exactly where it was.
Re-sending the same answers is idempotent, and a `Finish` that fails mid-way keeps the staged list
so pressing **Finish** again retries only the remainder. A `Finish` also commits *only* what was
answered: the media route reports `unasked` items, leaves them in `_ambiguous/`, and keeps any
staged item the commit did not cover staged.

## 4e. Starting the two slots in Colab

`colab.ipynb` has one cell per slot. The sorter cell takes `SorterToken`, `MediaRoot` and
`SessionDir`, downloads every `library-app/*.py` through the GitHub contents API (with a small
fallback list for rate limits), starts the slot on **5013** and prints a public link — but only when
`SorterToken` is set, because the slot refuses `--host 0.0.0.0` without a token. `MediaRoot` is the
folder to paste into the page; without a KoboldCpp endpoint the slot still reviews (rules-only) and
only **Re-ask model** is disabled.

`tools/check_colab_packages.py` (run in CI) fails when a cell's download list and the package on disk
disagree, so adding a module cannot silently break the launcher.

## 5. One user flow, both features

```text
 1. pick a backup (or a page image)          extension
 2. POST /api/sort/mihon                     sorter slot 5013
 3. save sorted.tachibk, show bucket counts  extension
 4. if X-Sorter-Review > 0: POST /api/review/queue
    -> two-pane review, batch select, stage   extension (question text from the slot)
 5. POST /api/sort/review: one batch row per
    destination ("keys" + bucket/answer)      sorter slot 5013
 6. save reviewed.tachibk → user restores    Mihon (Settings → Backup → Restore)
 7. optional: for a selected page,
    POST /api/upscale                         upscale slot 5012
 8. save the returned image as a new file    extension
```

`library-app/librarian.py` (index/find) is a *different* job on the same model endpoint: it
answers "which one was that title?", the sorter answers "where does it belong?", and the
upscaler changes pixels. Do not merge their settings; do reuse one slot-URL/token pattern.

---

## 6. Verification checklist for the combined session (do it in one pass)

0. Open `<sorter>/start` and confirm the doctor renders (a red `endpoint` row is correct before a
   model is up), `/review` shows the pane, and `/docs/README.md` loads as text.
1. Start both slots with tokens; `GET /api/extra/version` on each returns the expected
   `result`/`slot`.
2. Wrong token on each slot → **401** with `{"error": …}`; `OPTIONS /api/upscale` and
   `OPTIONS /api/sort/mihon` → **204** with the allow-headers echoed.
3. Sort a real backup in `--mode offline` first (no model dependency), restore in Mihon,
   confirm the new categories appear and pre-existing memberships survived.
4. Sort again with `mode=auto` and a configured endpoint; confirm `X-Sorter-Review` > 0 when
   the model is unsure. `POST /api/review/queue` with the returned backup → pending list with
   candidates (`source:"job-cache"`). Stage three entries to one destination and two to "next
   bucket", commit as **two** batch rows, restore: the named-bucket entries landed there, the
   "next" ones in their runner-up category, and none remain in `Needs review`.
5. `POST /api/classify` one manga page and one chart screenshot; confirm different `bucket`
   values and that `labels.content` distinguishes `manga_page` from `stock_chart`.
6. Folder review: `sorter.py media` on a folder with ambiguous pictures, then the page at
   `http://host:5013/` → queue/stage/review. Kill the tab after staging, reopen: the selection is
   back from `review-session.json`. Confirm the routes refuse a folder outside `--media-root`.
7. Kill-and-reopen, then range: stage three pictures, `Finish` one of them, reload — one moves,
   two are still questions, the history shows both actions, and deleting `review-session.json`
   still leaves the staged two in place (rebuilt from `review-journal.jsonl`);
8. `POST /api/upscale` one page (lanczos) and one tall strip; verify output dimensions are
   exactly `input × scale` and the seams are clean; confirm a JSON body to `/api/upscale`
   returns **400**.
9. Extension-origin CORS: a browser fetch from the extension origin with the token reads both
   slots; without `--cors-origin` the wildcard applies, and no credentials are ever sent.

Anything that fails here is a wiring bug in the extension (or a missing operator setting),
not a reason to re-open the sorter/upscaler design.
