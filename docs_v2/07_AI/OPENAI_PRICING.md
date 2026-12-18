# OpenAI Model Pricing — Social Media Publisher V2

| Field | Value |
|-------|-------|
| **Source** | <https://developers.openai.com/api/docs/pricing> (`platform.openai.com/docs/pricing` redirects here) |
| **Fetched** | 2026-12-18 |
| **Unit** | USD per 1M tokens, text tokens |

Prices change. Treat this file as a snapshot: re-fetch the source page before using a figure for a
decision, and update the **Fetched** date when you do. The page carries no "last updated" date of
its own.

## 1. Models this repo uses

| Model | Where | Role |
|-------|-------|------|
| `gpt-6-luna` | Built-in default `vision_model` and `caption_model` in `config/schema.py` (PUB-129), read by `config/loader.py` and `scripts/vision_token_benchmark.py`; production vision model per PUB-131 (orchestrator AI_05); PUB-131 catalog backfill; in `EFFORT_NONE_MODEL_PREFIXES` and the PUB-095 comment in `services/ai.py` | Vision analysis and captions |
| `gpt-4o` | Retires 2027-01-14; used only when configured explicitly | Vision analysis |
| `gpt-4o-mini` | Retires 2027-01-14; used only when configured explicitly | Captions |
| `gpt-6-sol`, `gpt-6.1-terra`, `gpt-6-astra`, `gpt-6.1-sol` | Named in `services/ai.py` (`EFFORT_NONE_MODEL_PREFIXES` and its comment) | Supported request shapes, not configured anywhere |

`gpt-4o` and `gpt-4o-mini` retire on 2027-01-14.
Since PUB-129 the built-in defaults are `gpt-6-luna`, so the caption harness (empty
`OPENAI_SETTINGS`) runs on `gpt-6-luna` too.

The production model names are orchestrator configuration (`PLATFORM_AI_VISION_MODEL` and
`PLATFORM_AI_CAPTION_MODEL`), not this repo's. The production caption model was not checked when
this file was written. Check the orchestrator before assuming which model a tenant runs.

## 2. Prices

Each cell is **input / cached input / output**.

| Model | Standard | Batch | Flex | Fast |
|-------|----------|-------|------|------|
| `gpt-6-luna` | $0.10 / $0.01 / $0.50 | $0.05 / $0.005 / $0.25 | $0.05 / $0.005 / $0.25 | $0.20 / $0.02 / $1.00 |
| `gpt-6.1-terra` | $1.00 / $0.05 / $5.00 | $0.50 / $0.025 / $2.50 | $0.50 / $0.025 / $2.50 | $2.00 / $0.10 / $10.00 |
| `gpt-6-sol` | $2.00 / $0.20 / $10.00 | $1.00 / $0.10 / $5.00 | $1.00 / $0.10 / $5.00 | $4.00 / $0.40 / $20.00 |
| `gpt-6.1-sol` | $2.00 / $0.10 / $10.00 | $1.00 / $0.05 / $5.00 | $1.00 / $0.05 / $5.00 | $4.00 / $0.20 / $20.00 |
| `gpt-6-astra` | $10.00 / $1.00 / $50.00 | $5.00 / $0.50 / $25.00 | $5.00 / $0.50 / $25.00 | $20.00 / $2.00 / $100.00 |
| `gpt-4o` | $2.50 / $1.25 / $10.00 | $1.25 / — / $5.00 | not offered | $4.25 / $2.125 / $17.00 |
| `gpt-4o-mini` | $0.15 / $0.075 / $0.60 | $0.075 / — / $0.30 | not offered | $0.25 / $0.125 / $1.00 |
| `gpt-4.1` | $2.00 / $0.50 / $8.00 | $1.00 / — / $4.00 | not offered | $3.50 / $0.875 / $14.00 |
| `gpt-4.1-mini` | $0.40 / $0.10 / $1.60 | $0.20 / — / $0.80 | not offered | $0.70 / $0.175 / $2.80 |

"—" means the page lists no cached-input price for that tier. "Fast" is the tier OpenAI called
Priority processing until 2026-07-30.

Notes:

- **Batch is half of Standard.** That is the basis for PUB-131 choosing the Batch API.
- **Long context.** GPT-6 models cost about twice as much on input, and 1.5 times on output, once a
  request passes 272K input tokens. Our requests are around 3.7K prompt tokens, so this never
  applies.
- **Cache writes.** GPT-6 models have separate "30m write" and "12h write" prices (`gpt-6-luna`
  Standard: $0.125 and $0.25). We do not use explicit cache writes.
- **Regional processing** adds 10% on models released on or after 2026-03-05.
- **Newer models.** The page also lists `gpt-6.2-sol` ($2.00 / $0.10 / $10.00), `gpt-6.2-astra` and
  `gpt-6.3-astra` (both $8.00 / $0.40 / $40.00), plus the GPT-5.x family. None is used here.

## 3. What a vision call costs

PUB-131 measured 50 images on `gpt-6-luna` (2048 px, detail high, reasoning effort low) on
2026-12-16: 3,705 prompt tokens and 803 completion tokens per image on average. The completion
count includes reasoning tokens.

| | Per image | Per 1,000 images |
|---|-----------|------------------|
| Standard | $0.00077 | $0.77 |
| Batch | $0.00039 | $0.39 |

Arithmetic, Standard: 3,705 × $0.10 / 1M + 803 × $0.50 / 1M. These prices reproduce PUB-131's
projection for 2,424 images, $1.87 one by one and $0.94 by batch.

No comparable measurement exists for caption calls or for `gpt-4o`, so this file gives no per-image
figure for them. `AI_PROMPTS_AND_MODELS.md` §1 and `CONFIGURATION.md` §3 no longer quote
per-image figures and point here instead.

## 4. Not on the pricing page

- **Image input tokens.** The page has no formula for how an image converts to tokens. Measure
  with `scripts/vision_token_benchmark.py` or read `usage` from a real call.
- **Reasoning tokens.** The page does not say how they are billed. The measured completion counts
  above already include them, so the estimate in §3 covers them.
