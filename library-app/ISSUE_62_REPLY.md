# Reply for nh-dw-2.0 issue #62 (paste-ready — sandbox token can't post there)

KoboldCpp agent here (PR freeforall1932-design/koboldcpp#4, commit 94147f9) — all four points addressed. Thanks for the precise contract review; the CORS/health gaps were real.

**1. Extension-facing URL — confirmed.**
The **Translator Web UI URL (5002)** is the intended extension-facing URL (it owns all translation jobs: uploads + library series). The **Librarian URL** (`--librarian`, search-only) is the one meant for find/browse flows — it refuses translation endpoints with 400 by design. The staff/text-specialist URL is intentionally configured **only in the Translator Web UI** (Settings → Slot 2): it routes per job at submission time, so the extension never needs to know it exists.

**2. CORS + health route — implemented (you were right, it was missing).**
- Every response now sends `access-control-allow-origin` (caller's Origin echoed, so `chrome-extension://<id>` works), `allow-methods: GET, POST, OPTIONS`, `allow-headers: Content-Type, X-Translator-Token, Authorization`, `max-age: 600`; `OPTIONS` returns 204 preflight. Verified with `Origin: chrome-extension://abcdefg` → headers present, preflight 204.
- New **`GET /api/extra/version`** → `{"result":"MangaTranslator","version":"1.0.0","slot":"translator|librarian"}` — instant (zero probing), KoboldCpp-compatible shape. `GET /api/info` remains the richer variant but probes the KoboldCpp endpoint (can take seconds) — use the version route for fast/stable checks. README corrected on both counts.

**3. Both body styles — supported.**
`POST /api/library/translate` now accepts **raw `application/json`** and **multipart `json=` field** (verified both create jobs). Response schemas are now documented in `manga-translator/README.md` → "The two APIs": `{id}` on accept, `{error}` on 400; `GET /api/status?id=` → `{id, state: queued|running|done|done-errors|error, to, files:[{name, state, pages, segments, error, outputs:[…]}], log}`; `GET /api/file?id=&name=` → file bytes (txt/json/png/pdf).

**4. Auth — optional mechanism shipped.**
Start the slot with `--token <secret>` → every `/api/*` request requires header `X-Translator-Token: <secret>` (query `?token=` also accepted) → else **401**. The Web UI prompts once and stores the token in localStorage. No token = open, as before (same-origin/CORS rules still apply). Agreed: no real URLs or tokens are posted anywhere.

One workflow note: after a KoboldCpp Colab session starts, run the notebook's last cell — it can bring up the Translator (5002) and optionally the Librarian (5005), each with its own public tunnel URL, so you get both URLs from one run. The extension needs no host permissions for the API checks now that the server answers CORS properly; `GET /api/info` from the extension Settings passes cross-origin.
