# Twin contract — video-enhancer ↔ manga-picture-upscale

This file is **byte-identical** in both packages (`video-enhancer/TWIN.md`
and `manga-picture-upscale/TWIN.md`). `tools/twin_sync.py check` fails if the
two copies drift, if `twin_features.json` disagrees, or if a package grows a
control/API key that belongs to the other domain.

The split is a **hard boundary**:

| | `video-enhancer` | `manga-picture-upscale` |
|---|---|---|
| Media | video files | still images (pages / strips) |
| Upscaling | ✅ | ✅ |
| Frame interpolation | ✅ | ❌ |
| Video/audio/subtitle encoding | ✅ | ❌ (image encoding only) |
| Strip slicing / overlap | ❌ | ✅ |
| CBZ batch output | ❌ | ✅ |
| Upload → process → download | ✅ | ✅ |
| Dry-run build | ✅ | ✅ |
| Optional slot token | ✅ | ✅ |
| CORS | ✅ | ✅ |

## Shared features (must exist on both sides)

Defined once in `twin_features.json` → `shared_features` (identical in both
packages) and checked against the *live* preset payloads:

1. `upscale_models` — same catalog names; the still-image slot shows a subset
   (`manga_subset_video`).
2. `upload_download` — `capabilities.upload_download` on both.
3. `dry_run_build` — `capabilities.dry_run_build` on both.
4. `token_auth` — `capabilities.token_auth` on both.
5. `cors` — `capabilities.cors` on both.

## Domain exclusions (must NOT cross over)

* `video_ui_ids` / `video_api_keys` — still-image controls and keys that must
  never appear in the video package (`driveFormat`, `driveImageQuality`,
  `driveStripHeight`, `driveOverlap`, `inputHeight`, `image_output_formats`, …).
* `manga_ui_ids` / `manga_api_keys` — video-only controls and keys that must
  never appear in the still-image package (`driveInterpMode`, `driveStageOrder`,
  video/audio/subtitle encoders, `interpolate_model`, …).
* `domain_capabilities` — the exact `capabilities` flags each payload must
  report (e.g. video `video_encoding: true` / `still_image_upscale: false`).

If you need a new capability on one side only, add it to `domain_capabilities`
and update both manifests; if it belongs to both, add a `shared_features` entry.

## Commands

```bash
python3 tools/twin_sync.py check                 # CI gate: contract + payloads + UI ids
python3 tools/twin_sync.py review                # changed files + 5-step manual checklist
python3 tools/twin_sync.py sync --source video   # dry-run: copy TWIN.md + shared manifest sections
python3 tools/twin_sync.py sync --source manga --apply
python3 tests/test_twin_sync.py                  # self-test of the gate itself
```

`sync` **never** rewrites application source — it only copies `TWIN.md` and the
`schema_version` / `shared_features` / `domain_exclusions` sections of
`twin_features.json`. UI and processing logic always need the manual review.

## Workflow when you change one side

1. Mirror only shared features that make sense in both domains.
2. Adapt media types, catalogs, API fields, token headers, and job protocols.
3. Drop video-only features from the still-image package and vice versa.
4. Update both manifests for shared changes; record exceptions.
5. Run `python3 tools/twin_sync.py check`.

`.github/workflows/twin-sync.yml` runs step 5 — plus
`tests/test_twin_sync.py`, which proves the gate still fails on drifted policy,
a leaked still-image control, a missing shared helper, or disagreeing
manifests — on every push/PR that touches either package.
