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

### Quant, context, or a second endpoint — what to cut first

People reach for Q5/Q4 when a T4 runs out of room. It works, but it is usually the *third* best
lever, because the budget is not dominated by the weights:

| Lever | What it frees (8B / T4) | What it costs |
|---|---|---|
| 32k -> 16k ctx | **≈2.2–2.4 GB** (`CustomCtxSize = 16384`) | multi-image batches and long descriptions share the window; one-image requests at ≤1024 px still fit easily |
| Q6_K -> Q4_K_M (6.7 -> ≈5.0 GB) | **≈1.7 GB** | a re-download; label quality holds up well for *sorting* (8-way buckets), degrades first on fine attribute wording and JSON discipline |
| Q6_K -> Q3_K_M (≈3.9 GB) | ≈2.8 GB | starts losing schema obedience — the failure mode is "wrong count in `items[]`", which costs re-asks, not wrong buckets |
| mmproj Q8_0 -> keep | — | it is only 0.75 GB; quantising the projector hurts *vision* first, so leave it |
| **a second endpoint** (`--second-url`) | **0 GB on the primary** | one more server (a bigger quant, a different model, or a local CPU one) that only argues about the leftovers |

The reason the last row is worth the plumbing: the escalation pass touches ~5–10% of items, so it
can live somewhere that would never survive a full run — a Q8 or f16 build, a 30B/32B on a paid
GPU, or a model running on the Colab CPU while the GPU stays busy. Everything else (bulk filing)
stays fast on the quant that fits.

Order I would actually spend the bytes:

1. **Drop ctx to 16k** if the run is one-image-at-a-time (`--batch 1`). Free, reversible, no
   re-download, and it is the largest single win on a T4.
2. **Drop to Q4_K_M** for large media runs. Sorting is classification: subject/content/dimension
   survive Q4 fine, and the ambiguity + review loop bounds the cost of a worse call to "one more
   item to look at", never "a wrong commit".
3. **Add a second endpoint** rather than upgrade the primary. Q4 files the library, Q6/Q8 (or 30B)
   argues about the hard 5%, and the bulk pass never waits on the big model.
4. Only then consider Q3 — and expect the `items[]` arity re-asks to eat the speed win.

What *not* to do: quantise the mmproj (vision degrades first), or lower `--max-side` to 448 px for
the media flow (the pictures are the evidence; downscaling to indexing size is how "chart" turns
into "screenshot").

### If a different model is wanted

Any GGUF + mmproj that (a) accepts multiple images, (b) follows a strict JSON schema, and
(c) does not refuse NSFW works. The two realistic swaps:

| Model | When |
|---|---|
| `HauhauCS/Qwen3.5-4B-Uncensored-HauhauCS-Aggressive` + mmproj-BF16 | faster bulk sorting on a small GPU; weaker on fine attributes (hair/clothing), fine for `subject`/`content`/`dimension` labels |
| `orcarouter/Qwen3.8-27B-Uncensored` + mmproj-f16 | hardest cases only (collages, ambiguous crops); needs a 24 GB card at Q4 |

Keep the abliterated 8B as the default: it is the best quality/VRAM point for *both* describing
and classifying, and one preset keeps the two tools interchangeable.

## For *hard* object understanding: what actually beats the 8B, and what cannot run yet

The sorter asks a harder question than the indexer did: *what is this thing* when it is
partly hidden, cropped, seen from an odd angle, mirrored, wrapped, recoloured, or simply
not something the model has seen before. That is object understanding under uncertainty,
and the honest ranking of alternatives is not just "a bigger VLM".

### First, what this build can load at all

KoboldCpp's vision path is `tools/mtmd/` + `src/models/`. In **this** tree the registered
image projectors include `qwen3vl`, `qwen3vlmoe` (text side: `qwen3vl`, `qwen3vlmoe`),
`qwen2vl`, `gemma4v`, `internvl`, `pixtral`, `glm4v`, `hunyuanvl`, `minicpmv`, `lfm3vl`,
`ling3vl`, `mimovl`, `step3vl`, `llama4` — and **no** `molmo`, `ovis`, or `deepseek-vl`.
That single fact rules several "best model" candidates in or out before benchmarks matter.

### The realistic upgrades, in order of how much work they cost you

| # | Option | Loads in this build? | What you gain | Cost |
|---|---|---|---|---|
| 1 | **Huihui-Qwen3-VL-30B-A3B-Instruct-abliterated** (`qwen3vlmoe`, MoE: 30B total / ~3B active) | **Yes** — arch is registered; imatrix GGUFs exist (Q4_K_M ≈ 18.7 GB, IQ4_XS ≈ 16.5 GB, Q3_K_M ≈ 14.8 GB) | Same family as the current pick, same prompt/schema, noticeably better spatial + 3D reasoning at roughly 8B-class speed because only ~3B params fire per token | needs ~24 GB VRAM (or a paid Colab GPU); abliterated text tower, image tower untouched |
| 2 | **Huihui / prithivMLmods Qwen3-VL-32B abliterated** (`qwen3vl`) | **Yes** — mmproj-Q8_0 is ≈0.9 GB, Q4_K_M ≈ 19.9 GB, Q3_K_M ≈ 16.1 GB | Best dense quality in the family (Qwen3-VL-32B leads the 3D-grounding tables vs both 8B and 30B-A3B) | dense, so slower per image than the MoE; 24 GB card at Q4 |
| 3 | **Molmo 3 (4B / 8B)** by Ai2 | **No, not today** | This is the model built for exactly this problem: native 2D/3D pointing, **segmentation masks**, depth + surface normals, cross-view point matching *including recognising when a point is occluded*, and a per-query **presence likelihood** you can threshold | GGUFs exist but need a **patched** llama.cpp — upstream support is still an open proposal ([llama.cpp #34191](https://github.com/ggml-org/llama.cpp/issues/34191)), so KoboldCpp cannot load the mmproj (`unknown projector type: molmo3`) |
| 4 | **Specialist ensemble**: Grounding DINO / SAM 3 for boxes+masks, DINOv3 features for instance matching and novelty, VLM only for naming and reasoning | **No** — KoboldCpp exposes chat + text embeddings, not detection or image embeddings | The actual accuracy jump for "novel object, awkward angle": geometry models do not need to have seen the object, they segment what is there. (Published 3D-grounding numbers show specialists crushing general VLMs: e.g. N3D-VLM-7B 0.48 3D-IoU vs Qwen3-VL-30B-A3B 0.27 on RefCOCO-style sets.) | a second runtime/process; the same shape as the planned Qwen3-VL-Embedding "Phase 2" item |

### Where the current 8B still wins

- Fits a **free T4** (Q6_K 6.73 GB + mmproj 0.75 GB + 32k ctx) — none of the 30B/32B options do.
- Already abliterated for captioning, so ecchi/explicit covers do not derail a run.
- Sort decisions are coarse (character vs object vs manga page vs stock chart). The gap
  between 8B and 30B-A3B shows up in *fine* judgement — an occluded object's identity, the
  runner-up probability, "why is this colour like that" — not in the bucket itself.

### What no model on this list fixes

A single VLM still answers from priors. Given 30% of an unfamiliar object, it will name the
nearest familiar thing with false confidence, and a larger model mainly makes that answer
*more plausible*, not *more correct*. The only structural fix is to stop treating the first
answer as the answer, which is what `sorter.py` now does:

1. **evidence** — the model must name the cues it used (bezel, seam, silhouette, typography,
   lighting direction, reflection) instead of only the label;
2. **alternatives with probabilities** — a close runner-up is recorded, not averaged away;
3. **a dedicated second pass** (`--escalate`, on by default) that re-asks only the unresolved
   items as a ranked shortlist, plus `most_likely_present` (is the named object even in frame?);
4. **review, not guessing** — when the shortlist stays ambiguous or presence is < 0.5 the file
   is still filed but flagged in the report/sidecar (`needs_review`, `ambiguous`);
5. **rules stay in charge** — labels come from the model, placement from `rules.json`, so
   fixing a bucket never costs another model call.

Order of operations I would actually recommend: keep the abliterated 8B on a T4 → move to
**30B-A3B abliterated** when you have a 24 GB card → adopt **Molmo 3** once KoboldCpp's
llama.cpp carries the patch (watch the upstream PR) → add a **grounding/segmentation specialist**
only if you start caring about *which pixels* are the object, not which bucket it goes in.

Sources: [Ai2 Molmo 3 announcement](https://huggingface.co/blog/allenai/molmo3),
[Molmo3-8B model card](https://huggingface.co/allenai/Molmo3-8B),
[molmo3-4b GGUF (patched llama.cpp required)](https://huggingface.co/brevitech/molmo3-4b-gguf),
[llama.cpp Molmo3 port discussion](https://github.com/ggml-org/llama.cpp/issues/34191),
[Huihui-Qwen3-VL-30B-A3B-Instruct-abliterated](https://huggingface.co/huihui-ai/Huihui-Qwen3-VL-30B-A3B-Instruct-abliterated),
[i1 quants for it](https://huggingface.co/mradermacher/Huihui-Qwen3-VL-30B-A3B-Instruct-abliterated-i1-GGUF),
[Qwen3-VL-32B abliterated GGUF](https://huggingface.co/mradermacher/Qwen3-VL-32B-Thinking-abliterated-GGUF),
[N3D-VLM 3D-grounding comparison](https://arxiv.org/html/2512.16561),
[Qwen3-VL technical report (grounding/3D sections)](https://aiskyeye.com/wp-content/uploads/2026/05/0402%E7%BB%84%E4%BC%9Aqwen3-vl.pdf).

## One model endpoint, two jobs, two image budgets

`librarian.py` and `sorter.py` share this preset and the same plumbing (endpoint probe, SSE chat
calls, atomic writes, abliterated-model check) but ask different questions, so they must not
share an image budget:

| | librarian (index / find) | sorter (decide / file) |
|---|---|---|
| Pictures per request | up to **5** | **1** (a batch of 4–8 in mihon metadata mode, text only) |
| Longest side | **≤448 px** — breadth wins, a page is only there to be recognised | **≤1024 px** (`--max-side`) — small text is the evidence (`manga_page` vs `comic_panel`, `stock_chart` vs `ui_screenshot`) |
| Output tokens | 900 (index), 400–1600 (find) | ~200 (one decision) |
| Failure policy | retry, then skip the picture | retry, then rules-only; never abort the run |

The 448-px cap is a **policy of the indexer**, not a law of the vision front-end: it keeps a
five-image request in the low thousands of tokens. The sorter sends one image and can afford
4–5× the pixels. Both now call one function — `librarian.prepare_image()` — so there is a single
shrink implementation and a single "Pillow missing" warning; only the number differs.

Practical consequence on a free T4: run indexing at `CustomCtxSize = 16384` with ≤448 px uploads,
then run the sorter with `--max-side 1024 --batch 4` (its own requests stay far below that
window). Do not run both at once against one T4 — they queue behind the same model, and the
sorter's perception cache makes a second pass free anyway.

