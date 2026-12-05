# Infrastructure options for an image-indexing and publication-planning pipeline (Hetzner / Heroku / Cloudflare, late 2026)

All pages were fetched on 2026-12-05 unless a note says otherwise. Hetzner prices are in EUR excluding VAT. Everything else is in USD. Anything marked "(unverified)" comes from memory or from a secondary source, not from a page fetched for this note.

Sizing assumptions used in the cost examples:
- Backfill: 5,000 images (small tenant) or 50,000 images (large tenant).
- Steady state: about 10 to 30 uploads per day (roughly 300 to 900 per month).

## Cloudflare: R2 events, Queues, Workers, Workflows, Workers AI, Vectorize, D1, AI Gateway, Hyperdrive, Images, Cron

### Takeaway
Cloudflare can run the whole event chain for almost nothing: R2 upload → event notification → Queue → consumer Worker or Workflow → Workers AI → Postgres on Hetzner (through Hyperdrive) or Vectorize. At this volume, Queues, Vectorize and Workflows all stay inside the allowances that come with Workers Paid. The Workers AI catalogue now lists a multimodal image-embedding model (`@cf/google/embeddinggemma-2`, 768 dimensions, priced per token) and several vision LLMs. It has no CLIP, SigLIP or uform model. I found no Workers AI rule that speaks directly to adult or nude imagery.

### Cited Findings

**R2 event notifications**
- Two event types. `object-create` fires on PutObject, CopyObject and CompleteMultipartUpload. `object-delete` fires on DeleteObject and LifecycleDeletion. The message carries `account`, `action`, `bucket`, `object{key,size,eTag}`, `eventTime`, and `copySource` (CopyObject only) — [R2 event notifications](https://developers.cloudflare.com/r2/buckets/event-notifications/)
- Up to 100 rules per bucket, with optional prefix and suffix filters (for example a per-tenant prefix, or `.jpg`). Overlapping rules are rejected. Each queue takes up to 5,000 messages per second — [R2 event notifications](https://developers.cloudflare.com/r2/buckets/event-notifications/)
- Setup needs a bucket, a queue, and either a consumer Worker or HTTP pull enabled on the queue. The command is `wrangler r2 bucket notification create <BUCKET> --event-type object-create --queue <QUEUE> [--prefix] [--suffix]`. The page says nothing about delivery guarantees, ordering or a separate price for notifications — [R2 event notifications](https://developers.cloudflare.com/r2/buckets/event-notifications/)
- Practical consequence: HTTP pull means a Python worker (a Heroku worker dyno or a Hetzner box) can pull R2 events straight off the queue, with no JavaScript consumer at all — [R2 event notifications](https://developers.cloudflare.com/r2/buckets/event-notifications/)

**Queues**
- Pricing: Workers Free gives 10,000 operations per day with retention fixed at 24 hours. Workers Paid includes 1M operations per month, then charges $0.40 per million. Each 64 KB of a message is one operation. A typical delivery costs 3 operations (write, read, delete), and each retry adds a read. There are no egress charges. Retention defaults to 4 days and can be set up to 14 days — [Queues pricing](https://developers.cloudflare.com/queues/platform/pricing/)
- Limits: messages up to 128 KB; up to 100 retries per message; consumer batches up to 100 messages; batch wait up to 60 s; 250 concurrent push-consumer invocations; 15 minutes of consumer wall time per invocation; consumer CPU time 30 s by default, configurable up to 5 minutes; pull `visibilityTimeout` 12 h; `delaySeconds` up to 24 h; backlog up to 25 GB per queue — [Queues limits](https://developers.cloudflare.com/queues/platform/limits/)

**Workflows (durable multi-step jobs)**
- Included on Free and Paid. Paid includes 10M requests per month (then $0.30 per million), 30M CPU-ms (then $0.02 per million ms), 1 GB-month of storage (then $0.20 per GB-month) and 500,000 steps per month (then $0.80 per 100,000). Free gets 3,000 steps per day. Billing for steps and storage starts on 2026-08-10 — [Workflows pricing](https://developers.cloudflare.com/workflows/reference/pricing/)
- Retries and rollback handlers do not count as steps. Time spent waiting on an API or in `step.sleep` uses no CPU time. CPU per step can be raised to 5 minutes. Instance state is kept 7 days on Paid by default, configurable up to 30 — [Workflows pricing](https://developers.cloudflare.com/workflows/reference/pricing/)

**Workers AI models and pricing**
- Free allowance is 10,000 neurons per day. Above that, Workers Paid charges $0.011 per 1,000 neurons — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- Models in the catalogue that take images: `llama-3.2-11b-vision-instruct`, `llava-1.5-7b-hf` (Beta), `moondream3.1-9B-A2B`, `mistral-small-3.1-24b-instruct`, `llama-4-scout-17b-16e-instruct`, `kimi-k2.6`, `qwen3.8-27b`, `deepseek-v4.1-flash-1017`, `inkling-2-small` and others. Also `embeddinggemma-2` (multimodal embeddings) and `resnet-50` (image classification). uform, DETR and Gemma 3 are not in the catalogue. CLIP and SigLIP are not either — [Workers AI models](https://developers.cloudflare.com/workers-ai/models/)
- `@cf/google/embeddinggemma-2`: 768 dimensions by default, with Matryoshka truncation to 128, 256 or 512. It accepts text, images, video and audio, and puts them all in one vector space, so text-to-image search works. Images must be sent as base64 data URIs; remote URLs are not accepted. An image costs about 260 tokens. The context window is 8,192 tokens. Price is $0.0017 per million input tokens. Cloudflare hosts it with "zero data retention" — [embeddinggemma-2 model page](https://developers.cloudflare.com/workers-ai/models/embeddinggemma-2/)
- `llama-3.2-11b-vision-instruct`: $0.049 per M input tokens and $0.676 per M output tokens (4,410 and 61,493 neurons per M) — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- `moondream3.1-9B-A2B`: $0.300 per M input tokens and $1.000 per M output tokens — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)
- `resnet-50`: $2.51 per million images ($0.00251 per image, about 228 neurons each). The pricing page lists no image-embedding models; the only embedding models it prices are text-only — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)

**Vectorize**
- Limits: up to 1,536 dimensions (float32); 20M vectors per index; 10 KiB of metadata per vector; 10 metadata indexes per index, each indexing up to 64 bytes per vector; topK 50 when values or metadata are returned (100 without); 50,000 namespaces per index on Paid; upserts of 1,000 per batch from Workers (5,000 over HTTP) — [Vectorize limits](https://developers.cloudflare.com/vectorize/platform/limits/)
- Pricing on Paid: 50M queried dimensions and 10M stored dimensions per month included. After that, $0.01 per million queried dimensions and $0.05 per 100M stored dimensions. No charge for CPU, egress or active hours. Cloudflare's own estimate for 50,000 vectors × 768 dimensions with 200,000 queries a month is $1.94 before allowances — [Vectorize pricing](https://developers.cloudflare.com/vectorize/platform/pricing/)

**Hyperdrive (to reach Postgres on Hetzner)**
- Included on Free (100,000 queries per day) and Paid (unlimited queries). Pooling, caching and egress cost nothing extra — [Hyperdrive pricing](https://developers.cloudflare.com/hyperdrive/platform/pricing/)
- A private database can be reached through Cloudflare Tunnel (`cloudflared` makes an outbound connection, so no inbound port is opened) protected by an Access Service Auth token. Workers VPC is offered as an alternative. Hyperdrive requires the database to accept TLS. A hostname on Cloudflare is needed for the tunnel — [Hyperdrive private DB](https://developers.cloudflare.com/hyperdrive/configuration/connect-to-private-database/)

**Cloudflare Images transformations (thumbnails before analysis)**
- 5,000 unique transformations per month are free. Paid charges $0.50 per 1,000 after that. Transformations work on images stored in R2, and calls through the Workers Images binding are billed at the same rate. On Free, going over the limit returns error 9422 and is not charged — [Images pricing](https://developers.cloudflare.com/images/pricing/)

**AI Gateway**
- Offers caching, rate limiting, logging and analytics (requests, tokens, cost), routing and fallbacks. It supports OpenAI, Anthropic, Gemini, Workers AI, Replicate and others, on all plans — [AI Gateway](https://developers.cloudflare.com/ai-gateway/)
- AI Gateway Guardrails use Llama Guard categories, including S12 Sexual Content, which can log or block requests — [Guardrails usage considerations (preview docs)](https://codex-container-api-docs.previews.developers.cloudflare.com/ai-gateway/features/guardrails/usage-considerations/)

**Content policy**
- Cloudflare says third-party models in the catalogue may be governed by each model's own licence or acceptable use policy (AUP), so restrictions depend on the model — [Workers AI privacy](https://developers.cloudflare.com/workers-ai/privacy/); [Cloudflare Responsible AI](https://cloudflare.com/trust-hub/responsible-ai/)
- The Developer Platform service-specific terms list content such as child sexual exploitation and human trafficking as illegal or harmful. In the excerpt I saw, consensual adult nudity was not addressed — [Service-Specific Terms](https://www.cloudflare.com/zh-cn/service-specific-terms-developer-platform)

### Inferences
- **Cost of a 50k backfill on Workers AI:**
  - `embeddinggemma-2` embeddings: 50,000 × 260 tokens = 13M tokens, about $0.02 at the listed price. That price is far below every other embedding API I checked, so re-check it on the pricing page before relying on it. In neurons it is negligible.
  - `llama-3.2-11b-vision` tagging: assuming about 1,600 input tokens (image plus prompt) and 200 output tokens per image (my assumption; the image token count is not documented on the pages fetched), roughly $0.0002 per image, or about $10 for 50k and $1 for 5k.
  - `resnet-50` is surprisingly expensive per image: about $125 for 50k.
- **Queues:** 50,000 messages × 3 = 150k operations, inside the 1M included. Steady state is trivial.
- **Vectorize:** 50,000 × 768 = 38.4M stored dimensions. The 28.4M above the allowance costs about $0.014 per month. Storing per-tenant indexes or namespaces is effectively free. Metadata filters (for example tenant, orientation, colour bucket) are limited to 10 indexed fields of 64 bytes each.
- **Images:** 50k unique thumbnail transformations is about $22.50 one-off (45k × $0.50 per 1,000). Steady state (under 1,000 per month) is free. Making thumbnails with Pillow in Python costs nothing and avoids a second Cloudflare product.
- **Two possible wirings:**
  - A JavaScript Worker consumer, or a Workflow with steps such as fetch R2 → thumbnail → embed → tag → write to Postgres through Hyperdrive.
  - Keep the Python worker and use HTTP pull from the queue. This keeps the app Python-only and still gets push-style R2 events.
- **Free and Paid:** the Free plan's 24 h queue retention and 3,000 Workflow steps per day are tight for a 50k backfill. Workers Paid ($5 per month, from memory, unverified) is the realistic tier.
- **Hyperdrive and the Hetzner Postgres:** it fits the planned Hetzner Postgres, which the project already sets up with TLS (PGSSLMODE/PGSSLROOTCERT). Tunnel + Access avoids opening 5432 to the internet.

### Gaps
- Whether R2 event notifications deliver at least once, and whether duplicates or reordering can happen, is not stated. Design for duplicates (idempotent upserts keyed by bucket, key and eTag).
- AI Gateway pricing, the log-storage limits of the free tier, and any EU log-residency option were not on the overview page.
- Workers AI inference region: I found no statement that inference stays in the EU. The only privacy claim found is zero retention for embeddinggemma-2.
- Image token counts for the vision LLMs on Workers AI are not documented in the pages fetched.
- I found no explicit Workers AI policy on artistic nudity. The vision LLMs themselves may refuse or produce sanitized tags for nude images; this needs empirical testing.
- D1 and Cron Triggers pricing were not fetched. From memory (unverified): Cron Triggers are free and included in Workers, and D1 has a free tier with per-row-read and per-row-write pricing. With Postgres on Hetzner as the system of record, D1 is likely unnecessary.
- The Workers Paid base price ($5 per month) was not re-verified.

## Hetzner: Cloud servers, GPU servers, CPU inference, Postgres with pgvector, Object Storage

### Takeaway
Hetzner cloud prices rose again: the line-up is now CX23/33/43/53, CAX11–41, CPX02–62 and CCX13–63. A CX43 (8 vCPU, 16 GB) costs €16.49 per month, and many plans show "currently unavailable", which points to capacity constraints. GEX44 and GEX130 are gone. The cheapest GPU box is now the GEX45 at €214 per month plus €209 setup, which is overkill here. CPU-only SigLIP or CLIP inference on a CX or CAX box is practical for this volume. pgvector at 50k × 768 needs only a few hundred MB.

### Cited Findings

**Cost-Optimized plans (shared vCPU, NBG1 and HEL1)**

| Plan | vCPU | Arch | RAM | Disk | Price per month |
|---|---|---|---|---|---|
| CX23 | 2 | x86 | 4 GB | 40 GB | €5.99 |
| CAX11 | 2 | ARM | 4 GB | 40 GB | €6.49 |
| CX33 | 4 | x86 | 8 GB | 80 GB | €8.99 |
| CAX21 | 4 | ARM | 8 GB | 80 GB | €10.99 |
| CX43 | 8 | x86 | 16 GB | 160 GB | €16.49 |
| CAX31 | 8 | ARM | 16 GB | 160 GB | €21.49 |
| CX53 | 16 | x86 | 32 GB | 320 GB | €29.99 |
| CAX41 | 16 | ARM | 32 GB | 320 GB | €41.49 |

- All plans above include 20 TB of traffic. The page marked all of them "currently unavailable" at the time of fetch. ARM is now dearer than x86 at the same size — [Hetzner Cost-Optimized](https://www.hetzner.com/cloud/cost-optimized/)

**Regular Performance plans (CPX, AMD, prices include IPv4, 20 TB traffic in the EU)**

| Plan | vCPU | RAM | Price per month |
|---|---|---|---|
| CPX02 | 1 | 1 GB | HEL1 €5.49, FSN1/NBG1 €6.49 |
| CPX12 | 2 | 2 GB | €9.99 |
| CPX22 | 2 | 4 GB | HEL1 €16.99 |
| CPX32 | 4 | 8 GB | HEL1 €30.49, NBG1 €35.99 |
| CPX42 | 8 | 16 GB | HEL1 €59.49 |
| CPX52 | 12 | 24 GB | €85.49 |
| CPX62 | 16 | 32 GB | €110.99 |

- HEL1 is cheaper than the German locations — [Hetzner Regular Performance](https://www.hetzner.com/cloud/regular-performance/)

**General Purpose plans (CCX, dedicated vCPU)**

| Plan | vCPU | RAM | HEL1 | NBG1 |
|---|---|---|---|---|
| CCX13 | 2 | 8 GB | €36.99 | €43.49 |
| CCX23 | 4 | 16 GB | €73.49 | €86.49 |
| CCX33 | 8 | 32 GB | €117.99 | €138.99 |
| CCX43 | 16 | 64 GB | €234.99 | — |

- These plans also showed "currently unavailable" at the time of fetch — [Hetzner General Purpose](https://www.hetzner.com/cloud/general-purpose/)
- The Hetzner cloud overview lists category starting prices of €5.99 (Cost-Optimized), €5.49 (Regular Performance) and €36.99 (General Purpose) — [Hetzner Cloud](https://www.hetzner.com/cloud)

**GPU dedicated servers**

| Server | GPU | CPU / RAM | Price per month | Setup fee | Location |
|---|---|---|---|---|---|
| GEX45 | RTX PRO 4000 Blackwell SFF 24 GB | i5-13500, 64 GB | €214 | €209 | HEL1 |
| GEX63 | RTX PRO 6000 Blackwell Max-Q 96 GB | — | €999 | €999 | HEL1 |
| GEX131 | RTX PRO 6000 Max-Q 96 GB | — | from €1,499 | €1,499 | FSN1/HEL1 |
| GEX430 | 4× RTX PRO 6000 | — | €3,599 | €3,599 | HEL1 |

- GEX44 and GEX130 are no longer listed — [Hetzner GPU matrix](https://www.hetzner.com/dedicated-rootserver/matrix-gpu/)

**CPU inference throughput**
- An AMD model card reports siglip-base-patch16-224 on CPU at 40.84 images per second in BF16 and 5.19 in FP16 (PyTorch; hardware not stated) — [AMD-PAVS-AI SigLIP](https://huggingface.co/AMD-PAVS-AI/siglip)
- Mixpeek measured SigLIP base in fp32 at 0.26–0.56 s per image on an AMD EPYC node with 1–4 threads, about 1.3 s on a shared Xeon hyperthread, and about 10,250 images per hour (about 2.8 per second) through a full pipeline. CPU autocast was dramatically slower (13 s per image). Precision settings matter — [Mixpeek: why is my image embedding model slow on CPU](https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu)
- ONNX exports of SigLIP and SigLIP2 exist on Hugging Face. None publish CPU throughput — [deepghs/siglip_onnx](https://huggingface.co/deepghs/siglip_onnx); [SigLIP2 ONNX bundle](https://huggingface.co/horrible/siglip2-base-patch16-224)

**Object Storage**
- €6.49 per month base price, which includes 1 TB of storage and 1 TB of egress. Storage overage is about €0.0087 per TB-hour. Egress overage is listed as about €1 per TB (the page wording looks like a typo). Ingress, internal traffic and API calls are free. There is a 64 KB minimum billed object size. Locations are FSN1, HEL1 and NBG1. It is S3-compatible. The page does not mention event notifications — [Hetzner Object Storage](https://www.hetzner.com/storage/object-storage/)

### Inferences
- **CPU throughput:** at about 0.3–0.5 s per image per worker in fp32 (Mixpeek EPYC figures), a CX43 running 4–8 parallel workers might reach roughly 8–25 images per second. That is my extrapolation, not a benchmark. A 50k backfill would then take about 1–2 hours, and 5k a few minutes. Even a pessimistic 2 images per second finishes 50k in about 7 hours. Steady state (tens per day) is negligible. No GPU is needed. The €214 + €209 GEX45 only makes sense for local vision-LLM tagging at scale.
- **One box for Postgres and the embedder:** the box being set up for Postgres could also run an ONNX embedder sidecar if RAM allows. A separate CX33 (€8.99) or CX43 (€16.49) worker isolates the database from CPU spikes. Watch the "currently unavailable" stock banners when choosing a location.
- **pgvector memory (my calculation):** 50,000 × 768 × 4 bytes = 154 MB of raw float32 vectors. The HNSW graph (m=16) adds very roughly 50,000 × (2 × 16 × 4–8 bytes) plus tuple overhead, so the index is about 200–300 MB in total. `halfvec` storage roughly halves that. Many tenants together at 50k each would still fit in an 8–16 GB server. pgvector facts were not re-fetched; see Gaps.
- **Hetzner Object Storage vs R2:** without documented event notifications, Hetzner Object Storage would need polling or an app-side enqueue on upload, so it is a weaker fit than R2 for event-driven indexing.

### Gaps
- pgvector specifics were not fetched from GitHub: dimension limits for indexed `vector` vs `halfvec` (from memory: HNSW indexes `vector` up to 2,000 dimensions and `halfvec` up to 4,000; unverified), `maintenance_work_mem` guidance for HNSW builds, and the current release. Whether the planned Postgres build has pgvector installed is a deployment detail. On Debian or Ubuntu, `postgresql-NN-pgvector` packages exist (from memory, unverified).
- There is no ONNX CPU benchmark for SigLIP on a Hetzner CX or CAX specifically. A local benchmark is recommended.
- I could not verify the Hetzner 2025/2026 price-change announcement itself, only the current list prices.
- CAX (ARM) ONNX Runtime performance relative to x86 was not measured.

## Heroku: running ML embedding in a dyno, Scheduler, cost

### Takeaway
Running an ONNX SigLIP-base image encoder on an Eco, Basic or Standard-1X dyno is borderline: the memory quota is 512 MB. On Standard-2X (1 GB, $50 per month) it is realistic but slow and expensive compared with Hetzner (CX43 at €16.49 for 16 GB) or a per-token API. The slug limit is now 1,000 MB compressed, not 500 MB, so `onnxruntime` plus the model fits. Torch is also possible but wasteful. Recommendation: keep Heroku as orchestrator and API, and run the inference elsewhere.

### Cited Findings
- Default maximum compressed slug size is 1,000 MB, and can be raised by support ticket. Smaller slugs boot faster — [Heroku limits](https://devcenter.heroku.com/articles/limits)
- Memory: eco, basic and standard-1x restart with R15 at 1 GB (2× a 512 MB quota). Standard-2x restarts at 2 GB (1 GB quota). Performance-M restarts at 5 GB (2.5 GB quota). On Fir-generation apps, dynos restart at 100% of quota — [Heroku limits](https://devcenter.heroku.com/articles/limits)
- Web processes must bind to the port within 60 s, and requests time out at 30 s (H12). Inference therefore belongs in a worker dyno, not a web request — [Heroku limits](https://devcenter.heroku.com/articles/limits)

**Dyno prices**

| Dyno | Price per month | RAM |
|---|---|---|
| Eco | $5 | 0.5 GB |
| Basic | $7 | 0.5 GB |
| Standard-1X | $25 | 0.5 GB |
| Standard-2X | $50 | 1 GB |
| Performance-M | $250 | 2.5 GB |
| Performance-L | $500 | 14 GB |

- Postgres Essential-0, -1 and -2 cost $5, $9 and $20 — [Heroku pricing](https://www.heroku.com/pricing)

### Inferences
- **Memory budget on 512 MB:** a SigLIP-base vision tower in fp32 is roughly 350–400 MB of weights (from memory, unverified). With ONNX Runtime, Python and the app, it would exceed the 512 MB quota. That causes swapping and R14 errors (memory quota exceeded), and pushes toward the R15 restart at 1 GB. An int8-quantized model (about 100 MB) might fit, at some cost to quality.
- **Standard-2X:** 1 GB would work, but $50 per month buys far more compute at Hetzner.
- **Shared vCPU:** dyno vCPU is shared, so expect throughput at or below the "shared hyperthread, about 1.3 s per image" figure from Mixpeek. That is fine for tens per day, but a 50k backfill would take on the order of 18 hours.
- **Scheduler:** Heroku Scheduler (or a clock process) can run a nightly "re-plan publication order" job. The planning computation over 50k rows is cheap and fits in the existing worker.

### Gaps
- Heroku Scheduler pricing was not shown on the pricing page. From memory (unverified): the add-on is free, and you pay the dyno-hours of one-off dynos.
- Real memory footprint of SigLIP ONNX models was not measured.

## Hosted embedding and vision API pricing (5k and 50k images)

### Takeaway
Embeddings are nearly free everywhere at this scale:
- Workers AI embeddinggemma-2: about $0.02 per 50k (if the listed price is correct).
- Voyage multimodal: about $8 per 50k at 512² images, and covered by Voyage's free allowance.
- Self-hosting on Modal serverless GPUs: cents to about $1.

Vision tagging with an LLM costs more:
- OpenAI gpt-5-nano or gpt-5-mini: roughly $8–45 per 50k on my token assumptions.
- Workers AI Llama 3.2 Vision: about $10 per 50k.

### Cited Findings
- **Voyage** (`voyage-multimodal-3` and `-3.5`): $0.60 per billion pixels. Images under 50k pixels are billed as 50k ($0.00003 minimum), and images over 2M pixels as 2M ($0.0012 maximum). The free allowance is 200M text tokens plus 150B pixels — [Voyage pricing](https://docs.voyageai.com/docs/pricing)
- **OpenAI** (per 1M tokens):

  | Model | Input | Output | Note |
  |---|---|---|---|
  | gpt-5-mini | $0.25 | $2.00 | Flex/Batch: $0.125 input, $1.00 output; model page marks it deprecated |
  | gpt-5-nano | $0.05 | $0.40 | |
  | gpt-5.4-mini | $0.75 | $4.50 | |
  | gpt-5.4-nano | $0.20 | $1.25 | |

  Image token multipliers are not clearly documented. A community post reports 1.2× for mini and 1.5× for nano (unverified) — [OpenAI pricing](https://developers.openai.com/api/docs/pricing); [GPT-5 mini model page](https://developers.openai.com/api/docs/models/gpt-5-mini); [OpenAI community thread](https://community.openai.com/t/introducing-gpt-5-4-mini-and-nano-our-most-capable-small-models-yet/1377015/6)
- **Modal** (per second): T4 $0.000150, L4 $0.000206, A10 $0.000275, A100 40 GB $0.000608, H100 $0.001192. CPU costs $0.0000131 per physical core per second and memory $0.00000222 per GiB per second. The Starter plan includes $30 of credits per month — [Modal pricing](https://modal.com/pricing)
- **RunPod serverless** (hourly rates shown): 16 GB class (A4000, RTX 4000) $0.58/h; 24 GB class (L4, A5000, 3090) $0.75/h; RTX 4090 $1.34/h. Per-second and flex/active splits were not visible — [RunPod pricing](https://www.runpod.io/pricing)
- **Workers AI:** embeddinggemma-2 at $0.0017 per M tokens (about 260 tokens per image) and Llama 3.2 11B Vision at $0.049 in / $0.676 out per M — [embeddinggemma-2](https://developers.cloudflare.com/workers-ai/models/embeddinggemma-2/); [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)

### Inferences
Cost estimates (my arithmetic; token counts per image are assumptions):

| Option | 5k images | 50k images |
|---|---|---|
| Workers AI embeddinggemma-2 (260 tok/img) | <$0.01 | ~$0.02 |
| Voyage multimodal (512×512 = 262k px ≈ $0.000157/img) | ~$0.80 (free tier) | ~$7.90 (free tier covers it) |
| Modal L4 self-hosted SigLIP (assume 20–100 img/s batched, plus cold starts) | <$0.10 | ~$0.10–0.60 |
| Hetzner CX43 CPU (fixed €16.49/month) | included | included (hours of runtime) |
| Workers AI Llama 3.2 Vision tags (1,600 in / 200 out tok) | ~$1 | ~$10 |
| OpenAI gpt-5-nano tags (1,000 in / 300 out) | ~$0.85 | ~$8.50 |
| OpenAI gpt-5-mini tags (1,000 in / 300 out; Batch halves) | ~$4.25 | ~$42 (~$21 batch) |

- Colour features (dominant colours, histograms, brightness) should be computed locally with Pillow or numpy. That costs nothing and needs no model.
- The app already uses OpenAI Vision for captions. Reusing that single vision call to also emit tags avoids a second vision pass.

### Gaps
- Google Vertex `multimodalembedding@001` and Gemini image-input pricing: the fetched page was truncated, so this is unverified.
- Jina embeddings pricing was not fetched.
- Replicate per-second pricing was not fetched.
- OpenAI's exact image token count for gpt-5-family models is unclear even in OpenAI's own community forum.
- I could not confirm that OpenAI offers an image-embedding endpoint. From memory, its embedding models are text-only (unverified).

## Recommended event-driven wiring patterns (upload → queue → analysis → Postgres; backfill; idempotency)

### Takeaway
Use R2 `object-create` notifications (filtered by tenant prefix or image suffix) into one Cloudflare Queue. Consume it either with a Python worker using HTTP pull, or with a Worker/Workflow. Write results to Postgres+pgvector with idempotent upserts keyed by (bucket, key, eTag). Run the backfill by listing the bucket and sending the same message shape into the same queue. Dropbox-sourced images need an app-side enqueue, because Dropbox has no R2 events.

### Cited Findings
- Notification messages carry `bucket`, `object.key`, `object.size`, `object.eTag`, `action` and `eventTime`. Delete events omit size and eTag. Prefix and suffix filters are available, and overlapping rules are disallowed — [R2 event notifications](https://developers.cloudflare.com/r2/buckets/event-notifications/)
- Queue capabilities: HTTP-pull consumers with a `visibilityTimeout` of up to 12 h; up to 100 retries; `delaySeconds` up to 24 h for back-off; batches of up to 100; `sendBatch` of up to 100 messages or 256 KB. Retries add read operations. Dead-letter queues are supported (messages sent to a DLQ add write operations) — [Queues limits](https://developers.cloudflare.com/queues/platform/limits/); [Queues pricing](https://developers.cloudflare.com/queues/platform/pricing/)
- Workflows give durable steps whose retries are not billed as steps, plus sleeps that use no CPU. That suits steps like "embed → tag (rate-limited) → write" — [Workflows pricing](https://developers.cloudflare.com/workflows/reference/pricing/)
- Hyperdrive lets a Worker write to the Hetzner Postgres through Tunnel+Access over TLS — [Hyperdrive private DB](https://developers.cloudflare.com/hyperdrive/configuration/connect-to-private-database/)

### Inferences
- **Pattern A: Python-only (fewest new moving parts).**
  - Flow: R2 → Queue (HTTP pull) → existing Heroku worker pulls a batch → for each key, check `images(tenant, key, etag)` in Postgres. Skip if `analysis_version` is current.
  - Otherwise: download the object, make a 512px thumbnail (Pillow), compute colour features locally, and call the embedding API (Workers AI REST, Voyage, or an ONNX service on Hetzner) plus vision tagging (OpenAI through AI Gateway for caching and rate limits).
  - Then upsert in one transaction and acknowledge the message. If anything fails, do not acknowledge, so the message becomes visible again after the visibility timeout. A DLQ catches messages that keep failing.
- **Pattern B: Cloudflare-native.**
  - Flow: R2 → Queue → consumer Worker starts one Workflow instance per image. The instance ID is derived from bucket, key and eTag, so duplicate events dedupe.
  - Steps: (1) Images binding thumbnail; (2) `env.AI.run('@cf/google/embeddinggemma-2')`; (3) vision tags; (4) Hyperdrive insert, or Vectorize upsert plus a Postgres row.
  - The trade-off is a TypeScript codebase next to the Python app.
- **Pattern C: Hetzner inference service.**
  - A small FastAPI and ONNX Runtime SigLIP service on a CX33 or CX43 next to Postgres, called by Pattern A's worker over a private network or TLS.
  - Data stays in Hetzner DE/FI, and there are no per-call costs.
- **Backfill.** A one-off job lists the R2 prefix (and Dropbox folders) and enqueues the same message shape with `sendBatch` (100 per call). Concurrency is bounded by the consumer batch size, which also respects OpenAI rate limits. At 50k messages × 3 operations = 150k Queue operations, it fits inside the included 1M.
- **Idempotency.**
  - Use a unique constraint on (tenant_id, storage_key, etag) and `INSERT … ON CONFLICT DO UPDATE`.
  - Store `analysis_version` and `model_id` so a model change triggers a controlled re-embed rather than a mix of vector spaces.
  - Handle `object-delete` events by soft-deleting the index row.
  - Overwrites arrive as `object-create` with a new eTag.
- **Publication planning.** Ordering (for example, maximising visual diversity between consecutive posts using embedding distance plus colour features) can run as a nightly Heroku Scheduler job or Cron Trigger over Postgres. It needs no event path.

### Gaps
- Exactly-once vs at-least-once delivery of R2 notifications is undocumented in the pages fetched.
- Dead-letter queue configuration syntax was not fetched.
- Whether HTTP pull consumers can be used with R2 notification queues from outside Cloudflare without extra authentication (an API token is required, from memory) was not verified.

## Data protection: EU residency and sending adult images to US APIs

### Takeaway
- **EU residency is achievable** with Hetzner (FSN1/NBG1 in Germany, HEL1 in Finland) and an R2 bucket created with the `eu` jurisdiction.
- **An existing R2 bucket cannot be moved into the EU jurisdiction.** A new bucket plus a data copy is required.
- **Inference location is the weak point.** Workers AI, OpenAI and Voyage offer no EU-inference guarantee in the pages fetched.
- **Adult imagery is a policy risk on external APIs.** Self-hosted embedding on Hetzner avoids both the residency and the content-policy issues.

### Cited Findings
- R2 jurisdictional restrictions (`eu`, `fedramp`, `us`) guarantee that objects are stored within the jurisdiction. An EU bucket is created with "Specify jurisdiction" or the `<account>.eu.r2.cloudflarestorage.com` endpoint. "Once an R2 bucket is created, the jurisdiction cannot be changed". Workers bindings need a `jurisdiction` field. Location hints (for example `weur`) are best effort only. Logpush does not work with jurisdiction buckets — [R2 data location](https://developers.cloudflare.com/r2/reference/data-location/)
- Hetzner Object Storage and cloud servers are offered in FSN1, NBG1 (Germany) and HEL1 (Finland) — [Hetzner Object Storage](https://www.hetzner.com/storage/object-storage/); [Hetzner Cost-Optimized](https://www.hetzner.com/cloud/cost-optimized/)
- Workers AI embeddinggemma-2 is hosted by Cloudflare with zero data retention — [embeddinggemma-2](https://developers.cloudflare.com/workers-ai/models/embeddinggemma-2/)
- Workers AI third-party models may carry their own licence or AUP terms. Cloudflare's harmful-content terms name content such as child sexual exploitation and abuse explicitly — [Workers AI privacy](https://developers.cloudflare.com/workers-ai/privacy/); [Service-Specific Terms](https://www.cloudflare.com/zh-cn/service-specific-terms-developer-platform)

### Inferences
- **R2 bucket:** if the current production bucket was not created with `eu` jurisdiction (it is not known here), true EU residency for stored images means creating a new EU bucket and migrating. Event notifications would then be configured on the new bucket.
- **Inference on artistic nudes:** sending artistic nudes to US-hosted inference (OpenAI, Voyage, Workers AI global edge) is generally permitted for classification and description of lawful adult content under typical AUPs (from memory, unverified). The real risks are:
  - Refusals or degraded tags from vision LLMs.
  - Automated abuse flags on the account.
  - GDPR transfer issues if images show identifiable people (special-category-adjacent intimate imagery). That needs a lawful basis plus SCCs or DPF coverage.
- **Self-hosting removes those risks:** the content-policy-neutral, EU-resident option is a self-hosted SigLIP or CLIP ONNX embedder plus local colour features on Hetzner, with LLM tagging optional or limited to text derived from existing captions.

### Gaps
- OpenAI's current usage policy on sexual or nude image inputs, and its EU data-residency options (OpenAI has offered "data residency in Europe" for some API customers, from memory, unverified), were not fetched.
- Whether Workers AI inference for EU users runs in EU data centres is not documented in the fetched pages.
- Voyage AI data-retention and region terms were not fetched.
- Whether the current production R2 bucket has the EU jurisdiction is unknown and should be checked in the Cloudflare dashboard.
