
# Manga Upscale — standalone manga/manhwa still-image upscaling

**Status:** implemented as an independent companion package with a stdlib-only
Python runtime, CLI, same-origin still-image web UI, HTTP slot, offline tests,
and an nh-dw-2.0 handoff.  The video implementation remains in
[`video-enhancer/`](../video-enhancer/).

> **Runtime honesty:** FFmpeg is an external binary.  A learned upscaler is an
> operator-supplied external command/backend, and its model weights are external
> files.  None of FFmpeg, RVE, model weights, or GPU support is bundled.  Optional
> live tests verify FFmpeg lanczos when a binary is available; learned backends,
> model files, and GPU execution remain unverified.  The default FFmpeg `lanczos`
> path is resizing, not a learned upscale.

## Scope and folder boundary

| Work | Canonical location |
|---|---|
| Manga/manhwa still-image upscaling, tall-strip slicing, batch/CBZ, standalone CLI/slot | **`manga-picture-upscale/`** (this folder) |
| Video encoding, video upscaling, RIFE/GMFSS/GIMMVFI interpolation, frame generation, video split/concat | **`video-enhancer/`** |
| Masked repair with byte-identical pixels outside an approved mask | `redraw-harness/`; whole-image upscale is a separate before/after step, never inside its mask pipeline |
| Translation/rendering | `manga-translator/`; no whole-image upscaler was added there |

`video_enhancer.image_upscale` and image-mode lint calls are retained only
as **lazy compatibility shims** for older callers.  They delegate to this
package when the companion is installed; video-only imports do not require it.
New code should use `manga_picture_upscale` directly.

## Install and run

Python 3.11 or newer is required.  The Python package has no required
third-party dependencies.

```sh
cd manga-picture-upscale
python3 -m pip install .
manga-picture-upscale --help
manga-picture-upscale-slot --help
```

FFmpeg discovery follows `--ffmpeg` → `$FFMPEG_BIN`/`$FFMPEG` → `PATH` → an
optional `imageio-ffmpeg` wheel.  Install FFmpeg separately when using the
lanczos or verification paths.

### One image (dry run by default)

```sh
manga-picture-upscale image -i page.png -o page_2x.png --scale 2x
# Add --execute only after inspecting the printed command.
manga-picture-upscale image -i page.png -o page_2x.png --scale 2x --execute
```

The output is PNG, JPEG, or WebP.  `--image-quality` is a percent for JPEG/WebP;
PNG remains lossless.  Use `verify` to check the probed dimensions:

```sh
manga-picture-upscale verify -i page.png -o page_2x.png --scale 2
```

### Tall manhwa strips

Learned upscalers can run out of memory on very tall strips.  Slice into bands,
optionally with overlap for tile context, then stitch:

```sh
manga-picture-upscale image -i episode.png -o episode_2x.png \
  --scale 2 --strip-height 2048 --overlap 64 --execute
```

The input height is probed with FFmpeg unless `--input-height` is supplied.
Without strip slicing, a tall whole-image learned upscale remains an OOM risk.

### Folder batch and CBZ

```sh
manga-picture-upscale images ./chapter_pages -o ./upscaled \
  --format png --strip-height 2048 --archive chapter.cbz --execute
```

The batch walker recognizes `.png`, `.jpg`, `.jpeg`, `.webp`, and `.bmp` directly
inside the input directory.  Existing outputs are skipped unless `--force` is
given.  Execution writes `report.json`; `--archive` packs completed pages into a
CBZ (ZIP) archive.  Dry runs do not write outputs or reports.

### Operator-supplied learned upscaler

A command template must contain `{input}` and `{output}` and may contain
`{model}`:

```sh
manga-picture-upscale image -i page.png -o page_2x.png \
  --upscale-command 'realesrgan-ncnn-vulkan -i {input} -o {output} -n anime' \
  --upscale-model 2x_AnimeJaNai_HD_V3_Sharp1_Compact_430k.pth \
  --scale 2 --execute
```

The template is parsed with `shlex`, never executed through a shell.  The
operator is responsible for installing the backend, supplying compatible
weights, and verifying model integrity.  A model name in a plan is metadata; it
does not download or execute a model.  The slot exposes `MANGA_UPSCALE_MODELS_DIR`
to an operator command when `--models-dir` is configured.

## Plans and lint

```sh
manga-picture-upscale lint plans/manhwa-strip-2x.json
manga-picture-upscale models
```

A plan is JSON with `mode: "image"`; see
[`plans/manhwa-strip-2x.json`](plans/manhwa-strip-2x.json).  Supported
content types are `auto`, `manga`, and `manhwa`.  The linter rejects video modes,
interpolation models, video containers, invalid scale/strip values, unknown
still-image models, and malformed command templates.  It warns when a named
model has no `model_sha256` pin; it does not download or verify weights.

## HTTP slot for nh-dw-2.0

Start the standalone slot (the default is local-only; use an explicit token
before exposing it through a tunnel):

```sh
manga-picture-upscale-slot --host 127.0.0.1 --port 5012 --token '<secret>'
# Or: python3 -m manga_picture_upscale.server --port 5012
```

`config.example.json` supplies the `slot` block; explicit flags override file
values and unknown slot keys are rejected.  See
[`INTEGRATION.md`](INTEGRATION.md) for the complete nh-dw-2.0 contract and
[`HANDOFF.md`](HANDOFF.md) for the implementation/verification status.

The slot provides:

- `GET /api/extra/version` and `GET /api/health` — identity and capability health;
- `GET /api/models` — model metadata and manga/manhwa recommendations;
- `POST /api/build` — JSON command construction only, never execution;
- `POST /api/upscale` — multipart image upload returning processed image bytes;
- `OPTIONS /api/*` — CORS preflight.

Callers can send image files and validated options, but **never command text**.
The operator configures `--upscale-command` and `--models-dir` at startup.

## Tests and verification status

```sh
cd manga-picture-upscale
python3 -m unittest discover -s tests -t . -v
```

The offline suite uses fake local HTTP servers, fake operator commands, and
mocked probes; it needs no network, model, GPU, or FFmpeg installation.  Two
optional live tests run when an external FFmpeg binary is available.  In this
session, a test-only `imageio-ffmpeg` n9.0.2 binary passed the live
tests, including **320×200 → 640×400** single-image scaling and an overlapped
**320×2400 → 640×4800** strip plus batch/CBZ verification.  A base Python
run without ffmpeg reports **40 tests, OK, 2 skipped** (the two live tests
need an ffmpeg binary on PATH / `$FFMPEG_BIN`); CI apt-installs ffmpeg so
the live tests run there too.

External RVE/learned upscaler backends, model downloads/integrity, GPU memory
use, and live nh-dw extension wiring remain to be verified on the operator's
machine.  No live learned-upscaling run is claimed here; FFmpeg and weights are
never bundled by this folder.
