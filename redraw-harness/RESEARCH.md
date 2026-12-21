# Research — localized redraw and two-model APIs

**Reviewed:** 2026-12-16

**Scope:** GitHub repository metadata, READMEs, and selected source files; no
model weights were downloaded, no model was run, and no GPU benchmark was
performed. Links point to moving default branches unless a commit is stated.

## Bottom line

**Yes, two API URLs can complement each other.** The recommended split is a
vision/planner model for suggestions and a diffusion inpainting model for
pixels. A second image model can instead specialize in flat regions while an
anime model handles detail. The harness, not either model, must enforce the
pixel-preservation contract.

**Automatic folder-in/output tools do exist.** The earlier answer was too broad:
Aletheia Lens documents automatic bar and mosaic batch processing, and a Camelia
fork documents ordered bar/mosaic passes. The narrower claim remains: I found no
verified turnkey project demonstrating Gaussian blur, strict outside-mask
preservation, and offline operation under 15 GB VRAM together. Two separate APIs
are optional for a folder workflow, not a prerequisite.

## Automatic folder-in/output tools

Ranked by fit for a user who wants to feed a folder and receive repaired files,
not by model quality. “Uncensored/abliterated” is not a meaningful category for
these image-inpainting tools; licensing and model-weight rights are separate.

| Rank | Project | Verified documentation/source | Limits |
|---|---|---|---|
| 1 | [Aletheia Lens](https://github.com/Cec1c/Aletheia-Lens) — GPL-3.0 | Windows GUI; recursive folder input, separate output folder, automatic bar/solid-block and mosaic modes; PNG output; ZIP/7Z/RAR input. Its [English README](https://github.com/Cec1c/Aletheia-Lens/blob/v1.3.0/README.en.md) and [v1.3.0 release](https://github.com/Cec1c/Aletheia-Lens/releases/tag/v1.3.0) say the release includes models, provides CPU/CUDA packages, and needs no separate Python install. The source [selects one global mode](https://github.com/Cec1c/Aletheia-Lens/blob/94871aad41290fa9210852906a0dce3e909c7c59/processer.py#L111-L132) and [filters detections by class](https://github.com/Cec1c/Aletheia-Lens/blob/94871aad41290fa9210852906a0dce3e909c7c59/detector.py#L302-L330). | UI is Chinese. Bar and mosaic are separate global modes, not automatic mixed-type routing. No dedicated Gaussian-blur mode is documented. Mode III upscales; avoid it for preservation. The manual mask editor is experimental and supports only single images in bar mode. In CUDA releases, bar/mosaic reconstruction is pinned to CPU; detection/upscaling can use GPU. No independent automatic-batch pixel-difference or VRAM test here. |
| 2 | [Decksx/autodecen (Camelia)](https://github.com/Decksx/autodecen) — no license reported by GitHub | [README](https://github.com/Decksx/autodecen#readme) and [source](https://github.com/Decksx/autodecen/blob/efa4ffa6b2c6d1a5c46e22ec08c0c7ac2a5dd1aa/api.py#L81-L95) document ordered black/white/transparent bar and mosaic passes; folder and CBZ processing; mosaic uses Aletheia in an isolated environment. | The [detector](https://github.com/Decksx/autodecen/blob/efa4ffa6b2c6d1a5c46e22ec08c0c7ac2a5dd1aa/censorship_detection.py#L60-L85) assigns at most one method per page; [automatic CBZ logic](https://github.com/Decksx/autodecen/blob/efa4ffa6b2c6d1a5c46e22ec08c0c7ac2a5dd1aa/censorship_detection.py#L145-L155) suppresses mosaic if any bar is detected in the book. The manual UI can select multiple passes, but it is not a fully mixed auto classifier. Its library queue can replace originals and move them after backup; use copies. The root license is unspecified, setup is more involved, and the README's clone URL points to upstream `windbow27/camelia`, which itself documents bars only. No blur or VRAM verification. |
| 3 | [hent-AI](https://github.com/natethegreate/hent-AI) (MIT) + [DeepCreamPy](https://github.com/Deepshift/DeepCreamPy) (AGPL-3.0) | The [hent-AI README](https://github.com/natethegreate/hent-AI#readme) documents automatic batch bar/mosaic detection, then DeepCreamPy for inpainting. DCP [alone](https://github.com/Deepshift/DeepCreamPy#readme) expects green masks drawn by the user. | Legacy dependency stack; separate applications are less convenient than Aletheia. The hent-AI README recommends separate runs for bars and mosaics and warns that using both on the same spot is difficult. No dedicated Gaussian-blur or strict batch preservation proof. |

Aletheia's [manual bar-mode compositing source](https://github.com/Cec1c/Aletheia-Lens/blob/94871aad41290fa9210852906a0dce3e909c7c59/decensor.py#L145-L174)
explicitly restores untouched pixels from the original for a supplied mask. The
batch modes instead use green overlays for mask detection; natural green pixels
can be mistaken for annotations in that legacy path. Do not equate that with a
verified batch-wide pixel guarantee. The `mosaic` term in these projects means
pixelated blocks; it does not establish automatic Gaussian-blur restoration.

## Closest project references

| Rank | Project | What it demonstrates | Fit and limitations |
|---|---|---|---|
| 1 | [manga-studio](https://github.com/ahmet360/manga-studio) — MIT | Crop-based inpainting, layered compositing, Illustrious/NoobAI family checkpoints, two ComfyUI backend lanes, and vision-model QA. [README](https://github.com/ahmet360/manga-studio#readme), [queue source](https://github.com/ahmet360/manga-studio/blob/main/studio.py#L1240-L1285) | Closest architecture to this request; it is a full manga-production pipeline, not a small standalone redraw tool. Its README says the base workflow uses ComfyUI core nodes. |
| 2 | [Inpaint-Anything](https://github.com/geekyutao/Inpaint-Anything) — Apache-2.0 | SAM for masks plus LaMa or Stable Diffusion for inpainting; demonstrates separate models with complementary roles. [README](https://github.com/geekyutao/Inpaint-Anything#readme) | Strong reference for segmentation + inpainting. The default branch documents SAM 1 and legacy dependencies; its README labels `main_2026` beta. Not manga-specific. |
| 3 | [IOPaint](https://github.com/Sanster/IOPaint) — Apache-2.0 | Local/self-hosted inpainting, LaMa and diffusion models, CLI, and a mask API. [README](https://github.com/Sanster/IOPaint#readme), [API routes](https://github.com/Sanster/IOPaint/blob/main/iopaint/api.py#L160-L173) | Strong backend reference; its README says models download automatically at startup unless prepared locally. The API returns an encoded image; our harness must still composite and verify outside-mask pixels. |
| 4 | [Krita AI Diffusion](https://github.com/Acly/krita-ai-diffusion) — GPL-3.0 | Selection-based inpainting, Illustrious support, ControlNet, and an optional ComfyUI backend. [README](https://github.com/Acly/krita-ai-diffusion#readme) | Useful UX/reference for masks and local workflows; a Krita plugin, not a standalone API service. Review GPL-3.0 before reuse. |
| 5 | [MangaInpainting](https://github.com/msxie92/MangaInpainting) — custom license | Explicit semantic inpainting plus appearance synthesis; separates structural lines from screentones. [README](https://github.com/msxie92/MangaInpainting#readme), [license](https://github.com/msxie92/MangaInpainting/blob/main/LICENSE) | Closest domain-specific research. It uses old Python/PyTorch/CUDA versions; the license requires written notice for commercial use and citation. Reference only unless that is acceptable. |
| 6 | [Manga Image Translator](https://github.com/zyddnys/manga-image-translator) — GPL-3.0 | Detection/masks and inpainting are separate stages; includes LaMa and other inpainters. [README](https://github.com/zyddnys/manga-image-translator#readme), [inpainting modules](https://github.com/zyddnys/manga-image-translator/tree/main/manga_translator/inpainting) | Useful for the mask/inpaint boundary, not a dedicated bar/blur/mosaic tool. GPL-3.0 and broader translation features make it a reference, not the default dependency. |

## Model roles

| Candidate | Role | Evidence and caveat |
|---|---|---|
| **Qwen3-VL 4B/8B Instruct** | Optional vision/planner: describe style, suggest a region or review a result | [Official GitHub](https://github.com/QwenLM/Qwen3-VL) lists these sizes and 2D grounding. It is a vision-language model, not a pixel editor; mask suggestions must be user-confirmed. The GitHub repo is Apache-2.0; check the selected weight's model card/license separately. |
| **NoobAI-XL / Illustrious-XL** | Primary anime inpainting candidates | Owner-selected in the handoff; [manga-studio](https://github.com/ahmet360/manga-studio#readme) documents the family, and [Krita AI Diffusion](https://github.com/Acly/krita-ai-diffusion#readme) explicitly lists Illustrious. Exact checkpoint, inpaint variant, ControlNet, license, and VRAM are not verified here. |
| **LaMa** | Flat backgrounds, simple textures, and conservative fill | [Official repository](https://github.com/advimman/lama) is Apache-2.0 and documents resolution-robust inpainting. It is not a reliable semantic redraw model for detailed faces, hands, or complex linework. IOPaint is a more practical wrapper to evaluate. |

### Backend integration

- [KoboldCpp fork](https://github.com/freeforall1932-design/koboldcpp): inspected
  `concedo` at `47d41564a5a7558eb459c3eaa776b188e107322c` on 2026-12-16.
  Its [README](https://github.com/freeforall1932-design/koboldcpp/blob/47d41564a5a7558eb459c3eaa776b188e107322c/README.md)
  documents SDXL image generation/editing; its
  [API source](https://github.com/freeforall1932-design/koboldcpp/blob/47d41564a5a7558eb459c3eaa776b188e107322c/koboldcpp.py#L3260-L3335)
  advertises mask input. Exact NoobAI Inpainting ControlNet loading and quality
  are not verified. The Dionysus Colab notebook intentionally strips upstream
  image generation; it is not proof that a redraw backend is configured.
- [ComfyUI](https://github.com/Comfy-Org/ComfyUI) — GPL-3.0: documented local
  API, offline mode, and Windows portable option. A candidate if the exact
  ControlNet workflow is easier to run there than through KoboldCpp. The
  workflow and model licenses are separate from the engine license.

## Recommended dual-endpoint design

```text
Approved mask + original image
  -> optional vision/planner URL: classify or suggest style/prompt
  -> inpaint URL: process only a crop containing the mask + read-only context
  -> local compositor: apply only approved mask pixels to the original
  -> pixel-difference check outside mask
  -> lossless PNG output
```

If the user wants two **image** models instead of a VLM, route flat/background
masks to LaMa and detailed art masks to NoobAI/Illustrious. Keep the same
compositing contract; do not run three models by default.

## What remains unverified

- Exact checkpoint and ControlNet compatibility in KoboldCpp versus ComfyUI.
- Model/weight licenses and redistribution rights; repository licenses do not
  automatically cover weights or third-party custom nodes.
- Peak VRAM, startup time, and quality for black bars, blur, and mosaic on the
  target GPU. Two URLs do not imply two GPUs; use sequential scheduling or
  separate hardware if concurrent loading would exceed the budget.
- Whether automatic mosaic detection is reliable on representative artwork; no
  dedicated automatic Gaussian-blur mode was verified. Manual mask approval
  remains the safe default for strict preservation.
- Exact reconstruction is not promised. The acceptance target is plausible
  redraw inside the mask and zero decoded-pixel differences outside it.
- Whether the packaged Aletheia release runs offline after download, preserves
  untouched pixels in automatic batches, and stays under 15 GB VRAM; none was
  independently tested here.

## Search scope

GitHub queries: `IOPaint`, `manga inpainting`, `anime inpainting`,
`NoobAI inpainting`, `Illustrious XL`, `NoobAI XL`, `mosaic inpainting`,
`censor inpainting`, `black bar removal`, `blur inpainting`, `DeepCreamPy`,
`hent-AI`, `DeepMosaics`, `decensor`, `mosaic removal`, `manga mosaic`, and
`anime mosaic`; targeted lookups for Aletheia Lens and Decksx/autodecen.
The early exact-term searches missed the batch tools found through project names.
No Civitai/Hugging Face model card, hosted endpoint, or model-weight benchmark
was independently checked in this session.
