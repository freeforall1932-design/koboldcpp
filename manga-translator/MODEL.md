# Model recommendation — CJK vision OCR + translation, uncensored

**Job:** read Japanese / Korean / Chinese text off manga pages and PDFs (incl. vertical text,
furigana, SFX), translate faithfully — including ecchi/explicit content — without refusal.

## Default — reuse the existing Colab preset (no notebook changes!)

**`prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2`** — the *same* model as the
`Library Vision 8B (Library)` Colab preset (see `../library-app/MODEL.md`). One preset serves
both tools; nothing new to maintain in `colab.ipynb`.

Why it's the right default for CJK:

- Qwen models are Chinese-native with strong Japanese coverage; Qwen3-VL's OCR handles
  multi-language text incl. vertical layout and dense pages.
- Abliterated v2 = refusals removed → translates explicit content faithfully.
- Fits the free T4 (Q6_K ≈ 6.7 GB + mmproj-Q8_0 ≈ 0.75 GB).

Manual load (checkbox flow) if you ever need it:
- Model: `https://huggingface.co/prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF/resolve/main/Qwen3-VL-8B-Instruct-abliterated-v2.Q6_K.gguf`
- mmproj: `https://huggingface.co/prithivMLmods/Qwen3-VL-8B-Instruct-abliterated-v2-GGUF/resolve/main/Qwen3-VL-8B-Instruct-abliterated-v2.mmproj-Q8_0.gguf`

## Upgrades (when a bigger GPU is available)

| Model | Why | Cost |
|---|---|---|
| **orcarouter/Qwen3.8-27B-Uncensored-GGUF** (+ `mmproj-…-f16.gguf`) | Abliterated 27B **native vision**; OCR verified on GGUF; imatrix calibrated on English+**Chinese** text | Q4_K_M ≈ 16 GB + mmproj ≈ 1 GB → 24 GB GPU |
| **soyaakinohara/Qwen4-35B-A3B-Uncensored-ja-fixed-MXFP4-GGUF** (+ its BF16 mmproj) | **Japanese-specialized SFT** ("ja-fixed") on an *uncensored* Qwen4-35B MoE (3B active), multimodal, released Dec 2026 — closest match to "abliterated AND specialized in JP/NSFW" | 33 GB MXFP4 → 48 GB-class GPU, or MoE expert-offload to CPU |
| **HauhauCS/Qwen3.5-4B-Uncensored-Aggressive** (+ mmproj) | Tiny + fast "go in go out" option, 0/465 refusals, 201 languages; 4B OCR quality is noticeably weaker on dense manga pages — fine for sparse dialogue | ~4 GB |

## Second staff — dedicated translation models (text-only, `--text-url`)

The vision model reads; a specialist translates. These are **galgame/light-novel translation
specialists** — trained on exactly the register manga uses (casual speech, slang, explicit
content) so they refuse nothing and keep tone:

| Model | Direction | Size | Notes |
|---|---|---|---|
| **SakuraLLM/Sakura-8B-Qwen3-v1.1-SFT-GGUF** | JA → **ZH-CN** | ~8 GB Q8 / less at Q4 | the classic Sakura line; galgame-grade quality |
| **SakuraLLM/Sakura-14B-Qwen3-v2.0beta1-GGUF** | JA → ZH-CN | ~14B | newest/best Sakura (Dec 2026 beta) |
| **SakuraLLM/GalTransl-v4-4B** | JA → ZH-CN | 4B | small + fresh (2026-01); preserves ruby/control symbols |

**Caveat:** the Sakura/GalTransl family translates Japanese → **Simplified Chinese**, not
English. Useful when ZH is your target (or as a high-fidelity JA→ZH pass followed by
ZH→EN via the main model). For direct JA→EN, the default Qwen3-VL does both stages well on its
own. Serve the second staff as a second KoboldCpp instance (different port) or any
OpenAI-compatible server (llama.cpp `llama-server`, Sakura's own launcher) and pass `--text-url`.

License note: Sakura/GalTransl are **CC-BY-NC-SA** — fine for personal use, not for paid services.

## Prompt/tuning notes

- `translate.py` ships with a CJK-aware persona (vertical text, furigana folding, SFX handling,
  faithful NSFW translation). If output JSON gets chatty on the 8B model, lower `temperature`
  or retry — errors are reported per file and don't abort the batch.
- Manga pages are token-hungry: a dense page can produce 30+ segments; if truncation hits,
  raise the endpoint's `--contextsize` (the Library preset sets 32768) or split long PDFs.
