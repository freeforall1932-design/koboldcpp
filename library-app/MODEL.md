# Model recommendation — vision + thinking, uncensored, for library indexing

**Job:** look at manga/doujin thumbnails and describe *visual* attributes (hair, apparent age,
clothing, setting, palette — not OCR), reason about tag matches, find a lost title from a fuzzy
memory description. Must not refuse on ecchi/nudity content.

> Everything below loads **only** a text+vision LLM (+ mmproj). No stable-diffusion, music, speech,
> TTS or embeddings models — the preset intentionally strips those, as requested.

## Primary pick — `Library Vision 8B (Library)` Colab preset

**prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2** (GGUF, `qwen3vl` arch + mmproj):

- **Abliterated v2.0** — safety refusals and content filters removed; built for *uncensored, highly
  detailed captioning* of explicit/sensitive visual content with reduced artifacts vs v1.
- **Vision:** Qwen3-VL — strong spatial/attribute reasoning, native multi-resolution handling
  (matches "white hair, small kid, sundress" style descriptions reliably).
- **Thinking:** the Qwen3-VL-Instruct chat template supports thinking mode; Qwen models also accept
  the `/no_think` soft-switch — `librarian.py` uses `/no_think` for fast bulk scanning and
  `--think` when you want deep reasoning per image.
- **Fits a free Colab T4 (15 GB)**: Q6_K ≈ 6.7 GB + mmproj-Q8_0 ≈ 0.75 GB + 32k ctx KV ≈ 4.8 GB.

The Colab preset (`colab.ipynb`, repo root) ships exactly these files:

| File | URL |
|---|---|
| Main model (Q6_K) | `https://huggingface.co/prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF/resolve/main/Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K.gguf` |
| Vision mmproj (Q8_0) | `https://huggingface.co/prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF/resolve/main/Qwen3-VL-8B-Instruct-abliterated-v2.mmproj-Q8_0.gguf` |

Context is set to **32768** by the preset. If the T4 ever feels tight, drop the preset's model URL to
`Q4_K_M` (~5 GB) — vision quality loss is small. On a beefier GPU use `Q8_0` (~8.7 GB) + mmproj-f16.

## Alternatives (swap by editing the preset URLs)

| Model | Notes | VRAM (approx) |
|---|---|---|
| **HauhauCS/Qwen3.5-4B-Uncensored-HauhauCS-Aggressive** (+ its mmproj-BF16) | Natively multimodal, thinking by default, **0/465 refusals**, tiny (Q4_K_M 2.6 GB). New hybrid arch released 2026-03; card says koboldcpp-compatible but demands recent builds and ~128K ctx for full thinking — heavier KV than the 8B pick. | ~4 GB + KV |
| **HauhauCS/Qwen3.5-9B-Uncensored-Aggressive** (+ mmproj) | Same family, smarter; BF16 listed at 17 GB — check for smaller quants on the repo page. | ~17 GB (BF16) |
| **orcarouter/Qwen3.8-27B-Uncensored** (+ mmproj-f16) | 27B dense abliterated, vision + thinking verified on GGUF; needs a 24 GB GPU at Q4. | ~16 GB + KV |
| **Mistral Small 3.2 24B** (in the notebook's vision presets) | Low-refusal *by training*, not abliterated — good but will balk at explicit nudity description more than the picks above. | ~14 GB (Q4) |

## Changing the model

1. Easiest: edit the three URLs inside the `Library Vision 8B (Library)` branch of `colab.ipynb`
   (model, mmproj, context size). Keep the **mmproj** — without it there is no image input at all.
2. Or check **LoadTextModel** manually in the notebook and paste any GGUF URL + mmproj URL
   (this overrides the template dropdown).

## Uncensoring caveats (be aware, not afraid)

- Abliteration removes refusal *behavior*; it does not make the model smarter. v2 of this repo
  targets reduced artifacts, but expect occasional odd phrasing — the JSON-schema prompts in
  `librarian.py` keep output parseable anyway.
- Failure mode to expect (per the abliteration literature): rare hallucinated attributes on very
  small/low-res thumbnails. If match results look noisy, re-run `find` with `--think` for deeper
  per-image reasoning, or re-index the specific items with a higher-res thumbnail.
- Keep prompts as *indexing/description* tasks (what `librarian.py` does) — descriptive metadata
  extraction is the use case these abliterated vision models are least likely to derail on.

## Both tools share one preset — and both need it abliterated

`librarian.py` (index + find) and `sorter.py` (`mihon` + `media`) speak to the **same**
KoboldCpp endpoint and the same `Library Vision 8B (Library)` preset. Nothing extra to load:

| Flow | What the model is asked | Why abliteration matters |
|---|---|---|
| `index` / `find` | describe thumbnails, score cover batches | an ecchi cover described as *"I can't help with that"* breaks the JSON contract |
| `sort mihon` | pick a category from metadata, then from the cover | a refusal reads as "unparseable answer", which the sorter turns into `Unsorted` |
| `sort media` | classify arbitrary pictures (2D/3D/real, art/**explicit**/charts/UI) | explicit art and manga pages are *the normal input*, not an edge case |

`sorter.py` therefore checks `/v1/models` on startup and prints a warning when the served model
does not look abliterated/uncensored (matching names: `abliterat`, `uncensor`, `unfiltered`,
`dolphin`, `hermes`, `noromaid`, `fimbulvetr`, `lexi`, `amoral`, …). Add `--require-abliterated`
to turn that warning into a hard stop — recommended for unattended `--auto` runs over a whole
library, where discovering 400 bad rows afterwards costs more than the check.

**Quant advice differs slightly from indexing.** Indexing uploads ≤448 px covers; the media
sorter sends full pictures (or `--resize` for ≤448 px JPEGs when Pillow is installed). Full-size
image prefill is the expensive part, so:

- T4 / 15 GB: keep `Q6_K` + `mmproj-Q8_0` + 32k ctx for *both* flows, or drop to `Q4_K_M`
  (≈5.0 GB) when a media run is large — subject/content labels survive that quant well.
- Sorting is a *classification* task, not a captioning one: `--think` is usually wasted tokens
  here (and slower). Keep temperature at the tool's default (0.1).
- `--batch N` (default 4) is the throughput knob, not context: N images ride in one request and
  the reply is an `items[]` array. If a model ever returns the wrong count, the sorter silently
  re-asks those images one at a time — correctness first, speed second.

### If a different model is wanted

Any GGUF + mmproj that (a) accepts multiple images, (b) follows a strict JSON schema, and
(c) does not refuse NSFW works. The two realistic swaps:

| Model | When |
|---|---|
| `HauhauCS/Qwen3.5-4B-Uncensored-HauhauCS-Aggressive` + mmproj-BF16 | faster bulk sorting on a small GPU; weaker on fine attributes (hair/clothing), fine for `subject`/`content`/`dimension` labels |
| `orcarouter/Qwen3.8-27B-Uncensored` + mmproj-f16 | hardest cases only (collages, ambiguous crops); needs a 24 GB card at Q4 |

Keep the abliterated 8B as the default: it is the best quality/VRAM point for *both* describing
and classifying, and one preset keeps the two tools interchangeable.
