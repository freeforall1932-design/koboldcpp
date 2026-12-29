
# Manga Upscale — session handoff

## What was implemented

The requested split is implemented in this branch:

- **`manga-picture-upscale/`** is now a standalone package (`manga_picture_upscale`) with its own
  `pyproject.toml`, MIT license, CLI (`manga-picture-upscale`), HTTP slot
  (`manga-picture-upscale-slot`), plans, tests, configuration example, and documentation.
- Still-image builders, tall-strip slicing, batch/CBZ support, image linting,
  FFmpeg discovery/probing, and model metadata live here.  Builders reject
  invalid scale/strip values and non-image output extensions.
- **`video-enhancer/`** remains the home for video encoding/upscaling,
  interpolation, frame generation, split/concat, and its video slot.  Its old
  image builder is a lazy compatibility shim; image lint delegates to this
  package.  Video-only use does not import the new package.
- The nh-dw-2.0 contract is in [`INTEGRATION.md`](INTEGRATION.md).  It defines
  health, token/CORS, multipart upload, raw-image response, errors, and the
  operator-only command boundary.  No nh-dw extension code was added here.

## Verified locally

- `cd manga-picture-upscale && python3 -m unittest discover -s tests -t .` — **38 tests,
  OK, 2 skipped** under the base Python (the two optional live FFmpeg tests
  skip when no binary is available).
- With a test-only `imageio-ffmpeg` n9.0.2 binary in the ignored venv, the same
  suite passes in full, including real single-image, overlapped-strip, batch,
  verification, and CBZ checks (CI runs the offline suite; the live
  tests skip there without an ffmpeg binary).
- The legacy RVE suite was run with both package directories on `PYTHONPATH`:
  **236 tests, OK, 14 skipped** under base Python, and **236/236** with the
  test-only FFmpeg binary available.
- The offline tests use fake operator commands and mocked probes.  Only the
  optional live tests use a real FFmpeg binary; no network, model, GPU, or
  learned backend is needed for the offline suite.

## Still requires operator verification

- Repeat real FFmpeg image encoding and tall-strip stitching on the target host;
  the test-only n9.0.2 lanczos result above is not a target-host/GPU guarantee.
- Any external RVE/learned upscaler command, model file compatibility, download
  integrity, GPU/VRAM use, and output quality.
- The actual nh-dw-2.0 extension client, extension-origin CORS, token flow, and
  save/download behavior.
- CI workflow execution on GitHub Actions.

Do not describe FFmpeg, RVE, model weights, or learned upscaling as bundled or
verified.  The default lanczos path is a resize, not a learned model.

## Next handoff actions

1. Install this folder and run `manga-picture-upscale --help` and
   `manga-picture-upscale-slot --help` on the operator host.
2. Run one representative manga page and one tall manhwa strip with the chosen
   external backend; inspect dimensions, seams, and artifacts.
3. Implement the nh-dw settings/client from `INTEGRATION.md`, then perform a
   live explicit-upload E2E test with authentication and CORS.
4. Keep future video changes in `video-enhancer/` and future still-image
   changes in this folder; use the lazy shims only for old callers.
