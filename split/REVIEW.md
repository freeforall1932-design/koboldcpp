# Code review — video vs. manga from the previous PR

> Historical record (PR #8, 2026-12-27): the packages under review were the
> pre-split `real-video-enhancer/` + `manga-upscale/` diff. The split has since
> landed as `video-enhancer/` + `manga-picture-upscale/`; `split/patches/` and
> `split/MANIFEST.md` were removed 2026-12-27. Living docs: the package
> HANDOFFs and `UPSTREAM-SYNC-RULES.md`.

Reviewed the two feature packages extracted from the previous-PR patch
(`fbcbea81c37c`). Line references are to the post-image of that patch unless
noted. Test counts come from running the suites in a clean venv.

Headline: **both packages are unusually disciplined** — pure command builders,
honest labels about what an algorithm does and does not do, strict input
containment on the server, and real unit tests. The issues below are mostly
duplication, coupling, and a couple of small CORS/normalisation edges — not
correctness bugs in the core algorithms.

---

## 1. Video — `real-video-enhancer/`

Covers **upscaling**, **frame interpolation/generation**, and **encoding**.

### What's good
- **Two vocabularies kept apart.** `encode.py` carefully separates *RVE preset
  strings* (`x264_nvenc`, `copy_audio`) from *FFmpeg encoder names*
  (`h264_nvenc`, `copy`) and never crosses them — this is the exact bug the
  runbook's §2.1 table exists to prevent.
- **Honest algorithm labels.** The builder refuses to pretend:
  - FFmpeg `minterpolate` is labelled CPU motion-compensated interpolation and
    explicitly **"NOT RIFE"**, with a warning on every use
    (`build_ffmpeg_encode_command`).
  - A `scale` filter is described as a lanczos *resize*, not a learned upscale.
  - AV1 is flagged as software-only on a T4.
  - Copying audio/subtitle into `.mp4` warns it can drop the stream.
- **NVENC fallback logic is right.** `nvenc_ok=False` → software fallback;
  `nvenc_ok=None` → keep the preset but warn it's unverified. (`resolve_video_preset`.)
- **Quality tiers are quality-based, never bitrate.** `high|balanced|compact`
  map to CRF/CQ + preset per encoder family (`QUALITY_PROFILES`); non-dial
  encoders (ffv1/prores/vulkan) warn instead of silently ignoring the tier.
- **Builders are pure** — they return argv and warnings; only the explicit
  `smoke`/`encode --execute` paths run anything, and smoke uses a synthetic
  `testsrc` clip.
- **220 tests pass.**

### Issues / suggestions
1. **Duplicated upscaling logic.** `real_video_enhancer/image_upscale.py` and
   `manga_upscale/image_upscale.py` independently implement the *same*
   lanczos-scale + strip/overlap/stitch maths. They will drift. Consider one
   shared helper (or have the video package depend on the manga one, or a tiny
   `upscale-common`), since both are pure command builders.
2. **"Frame generation" is really interpolation.** The feature does RIFE (via the
   RVE backend) or FFmpeg `minterpolate`; there is no generative/diffusion frame
   *generation*. If the product wording says "frame generation", that is a
   naming overreach — keep it "interpolation".
3. **`build_rve_command` defaults.** `interpolate_factor` defaults to `2` even
   when the plan doesn't say so, and `scene_detect_method`/`threshold` default
   (`pyscenedetect`/`3.5`) are baked in. Fine, but make them explicit in
   `lint`/docs so a plan's absence of a value isn't silently 2×.
4. **`probe_ffmpeg` set expression** —
   `sorted(set(PRESET…) | set(AUDIO…) - {"copy"})` relies on `-` binding tighter
   than `|`. It *is* correct Python (`A | (B - {"copy"})`), but it reads
   ambiguously; add parentheses.
5. `image_upscale.py` in this patch is a big **−316 line refactor** into
   `encode.py`/`config.py`/`estimate.py`/`runbook.py`. Those extracted modules
   already exist on `HEAD`, so treat patch `02` as "finish the refactor" — review
   it together with them, not in isolation.

---

## 2. Manga — `manga-upscale/`

Covers **still-image upscaling** and **encoding** (no video).

### What's good
- **Upscaling is honest and pluggable.** Default is FFmpeg lanczos (a resize,
  documented as *not* a learned upscale). A learned upscaler is an
  operator-supplied `upscale_command` template with `{input}`/`{output}` (and
  optional `{model}`) placeholders — uploaders can never inject command text,
  and no models are bundled or downloaded.
- **Strip slicing + overlap stitching is carefully correct.** `slice_ranges`
  steps by `strip_height - overlap`; the stitch stage trims the shared rows with
  factor-scaled crops so **no output row is duplicated or dropped**
  (`build_image_upscale`, the `crop_y`/`keep` block). This is the hard part of
  manhwa (10k+px) processing and it's done right, with tests.
- **Encoding is sane.** PNG lossless; WebP defaults to lossless unless a quality
  is given; JPEG maps a 1–100 percent to ffmpeg `qscale` and clamps. Giving a
  quality with PNG emits a "ignored, PNG is lossless" warning instead of
  pretending.
- **CBZ** packing via stdlib `zipfile`; batch mode writes `report.json` and
  skips existing outputs unless `--force`.
- **Server hardening is strong**: constant-time token compare
  (`hmac.compare_digest`), token on `X-Manga-Upscale-Token`/`Bearer`/`?token=`,
  streamed multipart to a temp file with a 64 MiB cap, `MAX_IMAGE_PIXELS` /
  `MAX_OUTPUT_PIXELS` = 100M, filename reduced to a safe basename, a strict
  client-field allowlist, job temp-dirs removed in `finally`, and *command/backend
  paths rejected from API callers*. `do_POST`/`do_GET` both check auth.
- **30 tests pass.**

### Issues / suggestions
1. **CORS reflects any Origin.** `_cors()` sends
   `Access-Control-Allow-Origin: <request Origin or *>`. There's no
   `Allow-Credentials`, and the token is a custom header (not a cookie), so the
   practical risk is limited — but reflecting arbitrary origins is still a
   weakness. Reuse the `cors_origin_allowed()` allowlist helper that already
   exists in `koboldcpp.py` (added in the security PR) instead of echoing the
   Origin.
2. **`parse_multipart` does double I/O.** The whole body is spooled to a temp
   file, then mmapped and re-scanned for boundaries, then the file part is
   copied out again. Correct and bounded by the 64 MiB cap, but a streaming
   parser would avoid the extra passes for large pages.
3. **`twin_features.json` is byte-identical** to the video package's copy (see
   below) — duplicated, not shared.
4. The UI (`ui.py`, 379 lines) and `server.py` (695 lines) are large single
   modules; consider splitting handlers from rendering for reviewability.

---

## 3. Shared / cross-cutting issues

1. **`twin_features.json` duplicated bit-for-bit** in
   `manga-upscale/` and `real-video-enhancer/`. If it is shared metadata, keep
   one copy (e.g. under `tools/`) and reference it; `tools/twin_sync.py` (patch
   `01`) appears to exist to *enforce parity* between the twins — so either make
   that the single source of truth or drop one copy.
2. **`plans/manhwa-strip-2x.json` also exists in both packages.** Same story —
   one canonical plan, or clearly mark them as independent examples.
3. **Colab coupling.** The *video* Colab cell downloads the `manga_upscale`
   companion (`MANGA_RAW`, ~9 files), so "video" currently depends on "manga".
   After the split, that download belongs in the manga cell only.
4. **Hardcoded branch ref.** Colab pins `GitRef = "arena/ea81c37c-koboldcpp"`
   in two places. After the split/merge this should be `concedo` (or the new
   per-feature branch); leaving a stale branch name is a foot-gun.
5. **Security code is already merged.** `koboldcpp.py` hardening
   (`read_chunked_body`, `read_request_body`, `cors_origin_allowed`,
   `header_password_matches`, `OriginBoundRequestRedirect`), `kcpp_agent.py`,
   `library-app` containment, `tests/test_security_regressions.py`, and
   `python-security.yml` are all on `HEAD`. They are **not** part of video/manga
   and were bundled only because the old branch accumulated everything.

---

## 4. Test evidence

| package | command (venv) | result |
|---|---|---|
| manga-upscale | `pytest tests -k "not live and not packaging"` | **30 passed**, 5 deselected, 11 subtests |
| real-video-enhancer | `pytest tests -k "not live and not smoke"` | **220 passed**, 16 deselected, 32 subtests |

Live/ffmpeg-dependent tests were deselected because this sandbox has no ffmpeg
GPU/encoders; they should be run in CI where ffmpeg is present (the packages'
own workflows already do this).

---

## 5. Verdict

- **Video PR:** ship it; address (1) shared-logic duplication and (2) the
  "generation" wording. No blocking correctness issues.
- **Manga PR:** ship it; address (1) CORS allowlist and (4) Colab branch-ref
  before merge. (`manga-translator/*` is **already merged** on `HEAD` — 100% of
  its added lines are present, same as `library-app/*`; no rebase is needed. The
  plain-apply "conflict" is only line-context drift — `git apply --3way` merges it
  to a zero diff.)
- **Split hygiene:** de-duplicate `twin_features.json` / `manhwa-strip-2x.json`
  and un-couple the Colab cells so the two PRs are truly independent.
