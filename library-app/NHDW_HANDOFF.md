# NHDW_HANDOFF — model menu + context/VRAM budget (koboldcpp → nh-dw-2.0)

Reverse-direction handoff: `freeforall1932-design/koboldcpp` (this repo) →
`freeforall1932-design/nh-dw-2.0`. Their `LIBRARIAN_AND_MULTIROOT_PLAN.md` §1.3 handed five
issues to the Colab side; this file hands back **what actually runs on the backend** and the
**context budget contract** both sides must respect so neither the model nor the KV cache
overflows. Companion to `library-app/README.md`'s cross-repo data contract.

---

## 1. Model menu that fits the criteria

Criteria: **true vision** (VLM, never OCR) · **uncensored/abliterated** for explicit content ·
**fits a free Colab T4 (15 GB)** · koboldcpp GGUF + mmproj · `--jinja` available for
delegated Task mode · embeddings co-loadable.

| Role | Colab preset (`colab.ipynb`) | Model files | Why it fits | Approx VRAM / preset ctx |
|---|---|---|---|---|
| **Primary — index / find** | `Library Find 8B (Library)` | Qwen3-VL-8B-Instruct-abliterated-v2 **Q6_K** + **mmproj-Q8_0** | Abliterated v2 (refusals removed) built for uncensored visual captioning; strong attribute reasoning; `/no_think` for bulk, `--think` for depth | 6.7 + 0.75 + KV ≈ **12.5 GB @ 32k** (~10 GB @ 16k) |
| **Primary — sort / file** | `Library Sort 8B (Library)` | same two files | Same weights, 16k ctx: one 1024 px picture per request and ~200 output tokens, so the window is not the cost | ≈ **9.9 GB @ 16k** |
| **General chat (no longer the default)** | `Gemma4 E4B Uncensored (General)` *(third in the dropdown)* | HauhauCS Gemma-4-E4B Q5_K_M + gemma-4 mmproj-BF16 | Uncensored generalist with mmproj vision; fine for chat + casual describe, weaker fine-grained attribute extraction than the 8B pick | smaller; preset ctx **40960** |
| **Budget alternative VLM** | edit preset URLs | HauhauCS Qwen3.5-4B-Uncensored-Aggressive + mmproj | 0/465 refusals, Q4_K_M ≈ 2.6 GB — biggest T4 headroom | ~4 GB + KV |
| **Avoid for explicit work** | `Qwen3 VL 8B (Vision)` | unsloth Qwen3-VL-8B Q6_K + mmproj | Strong vision but standard alignment → **refusals on nudity** | similar to primary |
| **Not on T4** | — | 9B/27B uncensored (MODEL.md) | BF16/Q4 16–17 GB + KV — needs bigger GPU | no |

**The dropdown opens on `Library Sort 8B (Library)`** (round 24): this fork exists for the sorting
job, `Library Find 8B` is second, the general Gemma third. `tools/check_colab_packages.py` fails CI
if that default is ever flipped back.

**Always co-loaded:** `CoLoadEmbeddings=True` (default) adds
`snowflake-arctic-embed-s-Q4_0.gguf` (**~33 MB**) with *any* preset → `/v1/embeddings` works
for semantic search without touching the LLM's budget. `ApiPassword` → Bearer auth is
independent of model choice.

Per-file URLs and swap instructions: `library-app/MODEL.md`.

## 2. Context budget contract (the overflow guarantees)

Image token cost scales with **pixel area** — one raw 1600×2240 scan page can cost thousands
of tokens, ×5 pages = dead context + KV OOM risk. The backend therefore enforces:

| Rule | Value | Where |
|---|---|---|
| Every image entering a request | **≤448 px longest side, JPEG q85** — applies to file paths **and** in-memory pack bytes | `librarian.py` `_image_item_to_url` / `_shrink_to_448_jpeg` |
| Images per request | index ≤ **5** (cover + pages 2–5) · find ≤ **4** · describe ≤ 1 | `cmd_index*` / `cmd_find` / `cmd_describe` |
| Output caps (`max_tokens`) | index 900 · find single 400 · find batch ≤1600 · chat 600–800 | `chat_call` call sites |
| Worst-case request | ≈5×(≤448 px ≈ few hundred tokens) + ~700 prompt + ≤900 out ≈ **<6k tokens** | fits **16k** comfortably, safe at 32k |
| No cross-request growth | index = one gallery per call · find = stateless batches · chat REPL keeps system + **last 10 turns** | `cmd_chat` trim |
| find fan-out bound | stage-1 tag filter → `--scan` (60) → `--batch` (4) → **≤15 calls/run** | `cmd_find` |
| Metadata rerank windows | `--rerank N` scores titles+tags in text-only windows of **≤200 items ≈ ≤14k tokens** per call | `_llm_rerank` / `RERANK_CHUNK` |
| Vector recall | `--recall N` / `--image` add **one** text `/v1/embeddings` call per query; cosine ranking is local over the cached `<site>.vecs.jsonl` — **zero context cost**, library size only changes embed-time call count | `embed` / `cmd_find` stage 1.2 |

**Library size never enters one context:** 10k titles+tags ≈ 500k tokens ≈ 15× a 32k window
(50k ≈ 78×) — no ctx setting makes whole-library in-context reasoning possible, and the
pipeline never attempts it. N scales the *number* of bounded calls: offline filter (0 tokens,
all N) → optional vector recall (one embeddings call; ranking local) → rerank windows
(≤200 each) → vision (≤4 imgs each).

**KV/VRAM vs context size** (Qwen3-8B-class GQA, fp16 KV — estimates):

| ctx | KV cache | Total w/ Q6_K + mmproj + embed | Verdict |
|---|---|---|---|
| 32768 (preset today) | ~4.3–4.8 GB | ~12.5 GB | fits T4, tight |
| **16384 (recommended for pure index/find)** | ~2.2–2.4 GB | ~10 GB | headroom for embed model + runtime |
| 8192 | ~1.1 GB | ~9 GB | enough for indexing; tight for Task tool loops |

**Recommendation:** run indexing/finding sessions at `CustomCtxSize = "16384"` (edit the
`Library Find 8B (Library)` / `Library Sort 8B (Library)` branches); keep **32768** when using delegated Task/`--jinja` tool
loops or long `chat` sessions. The preset ships 32768 because Task mode needs it.

## 2b. Two new slots the extension must wire (one session, both features)

This repository now ships **two** HTTP slots for nh-dw-2.0, deliberately identical in shape:

| Slot | Port | Identity | Job |
|---|---|---|---|
| `library-sorter` (`sorter.py serve`) | **5013** | `result: "LibrarySorter"` | sort a backup into Mihon categories, classify one picture, apply yes/no review answers |
| `manga-picture-upscale` (`manga-picture-upscale-slot`) | **5012** | `result: "MangaPictureUpscale"` | still-image upscale, tall-strip slicing, batch/CBZ |

`library-app/NHDW_WIRING.md` is the combined briefing: request/response fields, capability
gating, the shared token/CORS/error contract, and one verification checklist that covers both.
Wire both in a single session rather than one at a time — the ports, tokens and health checks are
the only per-slot differences.

## 3. Parity checklist for `library.html`

- OffscreenCanvas batches already resize to **≤448 px** — keep (contract §2 row 1).
- Keep **≤4 images** per `/v1/chat/completions` scoring call — keep.
- Cap chat-panel history the same way (system + ~10 turns) — no unbounded message arrays.
- Score only **resized derivatives** (thumb cache / canvas output), never original-size pages.
- When Phase 8 `.pack` pages land: the librarian resizes client-side regardless of what the
  writer produces, so page dimensions are your choice; if the extension ever reads packs
  directly, mirror `librarian.pack_slice`'s two accepted header shapes (`pages[]` with
  off/len, or parallel `offsets[]`/`sizes[]`).
- SSE `stream: true` + accumulate `delta.content` (defeats Cloudflare ~100 s 524) — already
  done on both sides; keep.

## 4. Verification

```bash
python3 library-app/tests/test_librarian.py   # 63 offline tests, incl. the ≤448 guarantee
```

`test_index_resizes_pack_pages_to_448` builds 1000×1400 pack pages and asserts every image
data-URL in the outbound request decodes to ≤448 px — that is the contract above, executable.
The suite also covers the `.full.jsonl` companion (nh-dw PR #60), `--author/--genre/--status`,
the `embed` cache, `--recall` ordering (embed-before-vision), and the `--image` funnel.

**Open item:** default `CustomCtxSize` 16384-vs-32768 is a per-run choice for whoever presses
play; nothing in the extension needs to change either way (requests are size-bounded, not
ctx-bounded).

## 5. The Phase 0 surface, and how to link it

The extension's own navigation can point at one URL per slot and reach everything the gate needs.
Full contract in `NHDW_WIRING.md` §3.4b–c; the short version:

| Link | For |
|---|---|
| `<sorter>/start` | the map: doctor (live), review pane, worksheet commands, the no-model demo, the docs |
| `<sorter>/api/doctor` | the pre-flight as JSON (`ok`/`warn`/`FAIL`/`skip` per row, token-gated, 30 s cache) |
| `<sorter>/docs/README.md` (and `MODEL/WORKLIST/REVIEW/CHANGELOG/NHDW_*`) | the docs, in the browser, as plain text |
| `<out>/taxonomy.json` + each sidecar's `tags` | the filter chips `library.html` renders |

Why this matters for the handoff: Phase 0 is a measurement gate, and a gate nobody can open from the
UI is a gate that gets skipped. The doctor exists because the failure modes it catches (text-only
load, general-chat model, tiny context, output inside input, full disk) all cost a **whole Colab
session** to discover otherwise.

The Mihon half of the worksheet is now measurable too: `tools/phase0_report.py --mihon BACKUP
--session-dir DIR` reads `<backup>.report.jsonl` plus the pane's journal (or a hand audit written
next to the backup) and prints the same bars as the picture half — so "≥50 entries sorted, ≤20%
review volume, ≥80% default-hit" is one table for the extension team to check, not two.
