
# Twin synchronization policy — video and manga

`video-enhancer/` (video) and `manga-picture-upscale/` (still images) are
independent standalone projects with a deliberately shared contract, not two
copies of one program. This file and `twin_features.json` are kept in both
folders. The matrix describes what may be mirrored and what must be adapted or
dropped; it is not permission to copy code blindly.

## The rule

When someone changes UI, logic, or adds/removes/edits a feature in either
folder, review the change against **both** projects:

1. **Mirror** a shared capability when it makes sense in both domains (for
   example scale, still-image formats, image quality, strip overlap, explicit
   upload/download, dry-run preview, token/CORS, or batch CBZ).
2. **Adapt** the implementation to the destination. Use the destination's
   media types, model catalog, API fields, token header, and job protocol.
   Manga's content types and models are subsets of RVE's; RVE's extra video
   content and models are not automatically manga options.
3. **Drop** domain-incompatible features. Static manga has no frame
   interpolation, frame generation, video encoding, audio/subtitle presets,
   interpolation stage order, or video quality tiers. Do not add those to the
   manga UI or API. Video chunk splitting is not the same as image-strip
   slicing.
4. **Record the decision** in the manifest and, for a non-obvious adaptation,
   in the relevant README/HANDOFF. A new feature not represented in the matrix
   needs an explicit human decision; CI cannot infer intent from arbitrary
   source edits.

The current shared matrix is in `twin_features.json`. Its `shared_features`
entries drive automated checks. Its `domain_exclusions` entries prevent video
UI/API features from being copied into manga and record the expected
video/manga capability differences.

## Safe automation and human review

From the repository root:

```sh
# Check both manifest copies and the real preset/UI contracts.
python3 tools/twin_sync.py check

# Show the changed files and a manual mirror/adapt/drop checklist.
python3 tools/twin_sync.py review

# Dry-run synchronization of ONLY the shared policy/manifest.
python3 tools/twin_sync.py sync --source video
python3 tools/twin_sync.py sync --source manga

# Apply that declarative synchronization after reviewing the diff.
python3 tools/twin_sync.py sync --source video --apply
```

`sync` never edits Python, HTML, command builders, or job logic. It only
synchronizes `TWIN.md` and the shared sections of `twin_features.json` from the
selected folder to the other folder. UI/logic changes still require the manual
adaptation step above. `check` fails on missing/mismatched shared contracts or
on forbidden manga UI/API entries; it does not claim to prove visual quality,
backend compatibility, or live browser behavior.

The dedicated `.github/workflows/twin-sync.yml` workflow runs the check when
either folder, the synchronization tool, or its tests change. The normal
video and manga test suites remain the authority for their own behavior.

## Current adaptation examples

- Scale 1–4× and still-image PNG/WebP/JPEG formats are shared. Video container
  and encoder choices are not.
- `image_quality` is a JPEG/WebP percent in both image paths; it is not RVE's
  `high`/`balanced`/`compact` video encoding tier.
- Manga offers `auto`, `manga`, and `manhwa`; RVE additionally has video content
  types. Manga's still-image model catalog is a subset of RVE's catalog.
- Strip height and overlap are shared image features. Frame interpolation and
  video frame generation are excluded from manga.
- Both slots support explicit upload/process/download and optional token/CORS.
  Their endpoints, headers, and job protocols are adapted rather than copied.
- Both retain dry-run command construction. RVE's video plan builder and
  manga's still-image preview are different UIs for the same safety boundary.
