# Image indexing techniques and publication sequencing (state as of Dec 2026)

Scope: building blocks for a searchable index of a personal photo library (hundreds to tens of thousands of images) that captures style, content, type, colour, composition and quality, and for computing an ordered publication sequence from it. Research done 2026-12-05 with a limited tool budget (about 20 calls). Prices come from official pricing pages fetched that day unless marked otherwise. All prices can go stale; check them again before committing to a budget.

Legend: **[verified]** = read on the primary page this session. **[aggregator]** = third-party page, treat with caution. **[unsourced/knowledge]** = from background knowledge, not checked this session. These items appear only under Inferences or Gaps.

---

## 1. Embeddings: which model, dimensions, style vs content, licences, CPU throughput, hosted price

### Takeaway
For a self-hosted index, SigLIP 2 (Apache-2.0) is the current default choice. Immich's own benchmark puts the SigLIP 2 family at the top of its recall/speed Pareto front, well above OpenAI CLIP ViT-B/32. Among hosted APIs, Gemini Embedding 2 is the cheapest per image found ($0.00012 standard, $0.00006 batch). Voyage multimodal's free tier (150B pixels) covers the whole of a 5k–50k library. Jina CLIP v2 is CC-BY-NC (commercial use needs a licence). DINOv3 has a custom Meta licence that needs legal review; DINOv2 is Apache-2.0.

### Cited Findings
**Immich as a reference implementation**
- Immich stores CLIP embeddings in Postgres and runs vector search through the **VectorChord** extension. Its docs say only "The default search model is fast", without naming the model. The setup example uses `ViT-B-16-SigLIP__webli`. — [Immich docs: Searching](https://docs.immich.app/features/searching)
- The Immich benchmark table (English recall %, exec ms, peak RSS MiB, measured on a Ryzen 7800X3D, CPU only, f32, mean of 100 passes, excluding image decoding) — [Immich docs](https://docs.immich.app/features/searching):
  - ViT-SO400M-16-SigLIP2-384__webli: recall 85.99, 56.57 ms, 3854 MiB (Pareto-optimal)
  - ViT-L-16-SigLIP2-256__webli: 85.03, 23.77 ms, 2830 MiB
  - ViT-B-16-SigLIP2__webli: 84.86, 5.81 ms, 3038 MiB (Pareto-optimal)
  - ViT-B-32-SigLIP2-256__webli: 82.28, 3.31 ms, 3061 MiB
  - ViT-B-32__laion2b-s34b-b79k (OpenCLIP): 77.62, 2.29 ms, 1001 MiB
  - ViT-B-32__openai (original CLIP): 69.9, 2.26 ms, 1004 MiB
  - The docs call these figures estimates, useful mainly for comparing models with each other.
- Immich docs recommend NLLB models for non-English search and the xlm and siglip2 families for mixed-language use, which they describe as more flexible. — [Immich docs](https://docs.immich.app/features/searching)
- Immich publishes its ONNX exports of these models in a Hugging Face org/collection. — [HF immich-app CLIP collection](https://huggingface.co/collections/immich-app/clip)

**SigLIP 2**
- `google/siglip2-base-patch16-224` is licensed Apache-2.0. — [HF model card](https://huggingface.co/google/siglip2-base-patch16-224)
- A LiteRT conversion of the base/16-224 image tower outputs a [1, 768] float32, L2-normalised embedding. This is a derivative source, and the official card does not state the dimension. — [litert-community/SigLIP2-base-patch16-224](https://huggingface.co/litert-community/SigLIP2-base-patch16-224)
- SigLIP 2 paper: arXiv 2502.14786. — [arXiv](https://arxiv.org/html/2502.14786v1)

**CPU throughput (no clean SigLIP 2 ONNX CPU benchmark found)**
- AMD model card, SigLIP v1 base-patch16-224, CPU: about 40.8 img/s in BF16, 18.4 img/s in FP32, 5.2 img/s in FP16. Hardware-specific. — [AMD-PAVS-AI/siglip](https://huggingface.co/AMD-PAVS-AI/siglip)
- Mixpeek practitioner guide, SigLIP base on CPU: 0.555 s/image in FP32, but 13.0 s/image with BF16 autocast on a CPU without AVX512-BF16/AMX. Running one FP32 model copy per core reached about 10,250 images/hour on their machine. — [Mixpeek guide](https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu.md)
- These two sources conflict on whether BF16 helps on CPU. The difference comes down to instruction-set support (AMX/AVX512-BF16). — same two sources

**Licences of other candidates**
- Jina CLIP v2: the HF card says `cc-by-nc-4.0`. Commercial on-premises use requires contacting Jina; commercial use is otherwise available through Jina's API or cloud marketplaces. — [HF jina-clip-v2](https://huggingface.co/jinaai/jina-clip-v2); [Jina llms.txt](https://jina.ai/models/llms.txt)
- DINOv3: custom Meta "DINOv3 License" (Aug 2025). Press coverage says it allows commercial use. A GitHub issue notes the licence is custom and needs ad-hoc legal review. DINOv2 is Apache-2.0. — [Meta DINOv3 License](https://ai.meta.com/resources/models-and-libraries/dinov3-license); [dinov3 issue #31](https://github.com/facebookresearch/dinov3/issues/31)

**Hosted embedding APIs (per image)**
- **Gemini Embedding 2** (`gemini-embedding-2`): image input $0.45/1M tokens = **$0.00012 per image** standard; batch $0.225/1M = **$0.00006 per image**. Text costs $0.20/1M ($0.10 batch). [verified] — [Google AI Studio pricing](https://aistudio.google.com/docs/pricing)
- **Voyage multimodal-3/3.5**: **$0.60 per billion pixels**. Images under 50k px are charged as 50k px and images over 2 MP as 2 MP, so the cost is **$0.00003–$0.0012 per image**. Text costs $0.12/1M tokens. **Free tier: first 200M text tokens and 150B pixels per account.** Batch API is 33% cheaper but does not draw on the free allowance; the page does not confirm that multimodal models are in batch. [verified] — [Voyage pricing](https://docs.voyageai.com/docs/pricing)
- **Cohere Embed v4**: about $0.12/1M text tokens and $0.47/1M image tokens per an aggregator. Cohere's own page reportedly lists dedicated deployments only. [aggregator, unverified] — [Eden AI](https://www.edenai.co/post/best-multimodal-embeddings-apis); [devtoollab](https://devtoollab.com/blog/best-embedding-models-apis)
- **Cloudflare Workers AI**: no CLIP/SigLIP image-embedding model is listed. Its embedding models are text-only (bge, qwen3-embedding, embeddinggemma-2). [verified] — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)

### Inferences
- **Style vs content.** CLIP/SigLIP embeddings are trained on image-text pairs, so they emphasise semantic content (what is in the picture). Self-supervised DINO features capture more visual and structural similarity (texture, layout, pose), which tends to match "looks alike / same shoot" better. A sequencing index benefits from storing both: one semantic vector and one visual vector. [unsourced/knowledge; no head-to-head style-retrieval benchmark found this session]
- The Immich exec-ms figures look too fast to be image-tower CPU latency for SO400M-class models (about 400M-parameter vision tower in 27 ms on a desktop CPU). They are probably text-encoder (query) latency, since the benchmark measures text-to-image search recall. **Do not use them as image-indexing throughput.** For indexing, plan on roughly 2–20 images/s per CPU box for a base-size model, per the AMD and Mixpeek figures above.
- Immich's peak memory (about 3 GB for SigLIP2-B/16 with both towers loaded) means a 512 MB–1 GB PaaS dyno cannot host the model. Either run indexing as an offline/batch job on a bigger machine, or load only the vision tower in ONNX int8.
- Dimensions: SigLIP2-B is about 768-d (see the LiteRT figure above); SO400M variants are larger (about 1152-d, [unsourced/knowledge]); OpenCLIP ViT-B/32 is 512-d [unsourced/knowledge]. All fit easily in pgvector `halfvec` (up to 4000 dims indexable).

### Gaps
- No primary source for measured SigLIP 2 **ONNX CPU** images/s. Benchmark on the target box.
- Nomic Embed Vision v1.5 licence and OpenAI multimodal embedding availability not confirmed (OpenAI's pricing page lists no image-embedding model). MIEB / MTEB-image leaderboard numbers were not retrieved.
- No quantitative style-vs-content comparison (CLIP vs SigLIP vs DINOv2/v3) was found.

---

## 2. Structured tagging with vision LLMs: JSON schema, batch, price per image, moderation of artistic nudity

### Takeaway
Image-token accounting differs by provider: OpenAI and Claude count patches, while gpt-5 low detail is a flat 70 tokens. At roughly 1 MP input, tagging costs about $0.0001–$0.003 per image. Gemini 2.5 Flash-Lite in batch is the cheapest of the providers checked (about $0.0001/image). Every major vendor's batch API halves the price. For adult or artistic-nudity libraries, Gemini lets developers set the `sexually_explicit` filter to `off`, and it is off by default for 2.5+. OpenAI's adult-content stance is in flux. Open-weights Qwen3-VL (Apache-2.0, 2B–235B) is the self-hosted fallback.

### Cited Findings
**Image token accounting**
- **Claude**: an image costs `ceil(w/28) × ceil(h/28)` visual tokens. Standard tier: max long edge 1,568 px, max 1,568 tokens. High-res tier (Claude 4.7+): 2,576 px, 4,784 tokens. Examples: 1000×1000 → 1,296 tokens; 1092×1092 → 1,521; 1920×1080 → 1,560 (std) or 2,691 (hi-res). At Haiku 4.5's $1/1M input, a 1000×1000 image costs about **$1.30 per 1k images (input only)**. At Opus 5.5's $4/1M, it costs about $5.18 per 1k. Requests with more than 20 images apply a stricter per-image limit; keep each image at 3,000 px or less per side. [verified] — [Claude vision docs](https://platform.claude.com/docs/en/build-with-claude/vision)
- **OpenAI**: patch-based models count `ceil(w/32)·ceil(h/32)` patches × a model multiplier: gpt-5-mini 1.2, gpt-5-nano 1.5, gpt-4.1-mini 1.62, gpt-4.1-nano 2.46. A 1024×1024 image costs 1,229 tokens on gpt-5-mini, 1,536 on gpt-5-nano and 1,659 on gpt-4.1-mini. **gpt-5 (tile-based) low detail is a flat 70 tokens**. The page says gpt-5, gpt-5-mini and gpt-5-nano are **deprecated and scheduled for shutdown**. Up to 1,500 images and 512 MB per request. [verified] — [OpenAI images & vision guide](https://developers.openai.com/api/docs/guides/images-vision)

**Per-token prices (USD per 1M tokens, standard; batch = 50%)** [verified]
- OpenAI: gpt-5.6-luna $0.20 in / $1.20 out; gpt-5.4-nano $0.20 / $1.25; gpt-5.4-mini $0.75 / $4.50; gpt-5.4 $2.50 / $15; gpt-5 $1.25 / $10; gpt-5-mini $0.25 / $2; gpt-5-nano $0.05 / $0.40; gpt-4.1 $2 / $8; gpt-4.1-mini $0.40 / $1.60; gpt-4o-mini $0.15 / $0.60. Batch API is 50% of standard. — [OpenAI pricing](https://developers.openai.com/api/docs/pricing)
- Google: Gemini 2.5 Flash-Lite $0.10 in (text/image) / $0.40 out (batch $0.05 / $0.20); Gemini 3 Flash Preview $0.50 / $3.00 (batch $0.25 / $1.50); Gemini 3.1 Pro Preview $2 / $12 (≤200k). Batch is a "50% cost reduction". — [Google AI Studio pricing](https://aistudio.google.com/docs/pricing)
- Cloudflare Workers AI vision models: llama-3.2-11b-vision $0.049 / $0.676; gemma-3-12b $0.345 / $0.556; gemma-4-26b-a4b $0.10 / $0.30; mistral-small-3.1-24b $0.351 / $0.555. Also $0.011 per 1k neurons with 10k neurons/day free. — [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)

**Moderation and adult/artistic-nudity content**
- Gemini API: adjustable categories are harassment, hate_speech, **sexually_explicit**, dangerous_content and jailbreak. **For Gemini 2.5 and later the default threshold is Off.** Built-in protections against core harms such as child-safety content are always on and cannot be adjusted. [verified] — [Gemini safety settings](https://aistudio.google.com/docs/safety-settings)
- OpenAI: in late 2025 OpenAI announced an age-verified "adult mode" for ChatGPT. A March 2026 Axios report describes a retreat ("in the agent productivity game and not the entertainment content game"). Developer forum threads complain that "the policy says yes, the model says no" for artistic nudity. The current usage-policy wording on sexual content (effective 2026-11-20) was not read. — [Axios 2026-03-30](https://www.axios.com/2026/03/30/openai-abandons-porn-media-innovations); [Fortune 2025-10-16](https://fortune.com/2025/10/16/sam-altman-openai-not-moral-police-chatgpt-erotica-adult-content/); [OpenAI forum thread](https://community.openai.com/t/openai-the-policy-says-yes-the-model-says-no-stop-sterilizing-art-implement-age-verified-adult-mode/1361089/127); [OpenAI usage policies](https://openai.com/policies/usage-policies/)
- Open weights: Qwen3-VL ships dense 2B/4B/8B/32B (Instruct and Thinking) plus MoE 30B-A3B and 235B-A22B, with FP8 quantised variants, generally under Apache-2.0. Sources are aggregator and NVIDIA docs; check the HF cards. — [NVIDIA NeMo docs](https://docs.nvidia.com/nemo/automodel/model-coverage/vision-language-models/qwen3-vl-qwen3-vl-moe); [Simon Willison on Qwen3-VL](https://simonwillison.net/2025/Sep/23/qwen3-vl/); [Qwen3-VL tech report arXiv 2511.21631](https://arxiv.org/abs/2511.21631v1)

### Inferences
- **Best-practice schema** (for this project's existing OpenAI flow): use strict JSON-schema structured outputs with closed **enums** for everything you will filter or sequence on, and free text only for description fields. Enum fields: shot_type {close-up, medium, full-body, wide, detail}, orientation, setting {indoor, outdoor, studio}, lighting {natural, studio, low-key, high-key, golden-hour, mixed}, mood (small fixed vocabulary), composition {rule-of-thirds, centered, symmetric, diagonal, negative-space, leading-lines}, nudity_level (if needed), colour_mode {colour, b/w, toned}. Enums make tags joinable and countable, while free-form tags drift. Store `model`, `prompt_version` and `schema_version` per row so you can re-tag selectively. [unsourced/knowledge]
- Compute the palette and brightness deterministically (section 3) instead of asking the LLM, which is unreliable at precise colours.
- Downscale before sending. 512×512 costs 19×19 = 361 Claude tokens and 16×16 = 256 patches × multiplier on OpenAI patch models, about a quarter of the 1 MP cost. Shot type, setting and mood rarely need more than about 768 px.
- **Content-policy implication:** for a library with artistic nudity, Gemini (filters off by default, adjustable) or a self-hosted Qwen3-VL is the lowest-risk tagger. OpenAI and Anthropic can refuse or return degraded tags on some images. Design the pipeline to treat a refusal as a "needs fallback tagger" state, not a failure. Avoid sending anything that could be CSAM-adjacent to any provider; those protections are non-adjustable everywhere.

### Gaps
- Gemini image-tokens-per-image rule for 2.5/3 (tiling / `media_resolution`) was not re-read this session. Commonly cited as 258 tokens per ≤384 px image or per 768 px tile [unsourced/knowledge].
- Claude Haiku output price and Anthropic batch discount were not fetched this session (commonly 50% [unsourced/knowledge]).
- Anthropic's usage-policy treatment of non-sexual artistic nudity in image *analysis* was not checked.
- Throughput of self-hosted Qwen3-VL-8B on CPU or GPU was not found. Expect it to need a GPU; CPU inference of an 8B VLM is too slow for tens of thousands of images [unsourced/knowledge].
- vLLM guided-JSON support for Qwen3-VL was not confirmed this session.

---

## 3. Cheap deterministic features (palette, temperature, brightness/contrast, orientation, perceptual hashes, EXIF)

### Takeaway
These features cost essentially nothing (milliseconds per image on CPU with Pillow/NumPy) and should be computed for every image. They give exact, filterable columns (orientation, brightness, dominant hue, warm/cool) and near-duplicate detection, which embeddings and LLMs do imprecisely. No primary sources were fetched for this section; the items below are standard practice.

### Cited Findings
- No sources were fetched for this section within the tool budget.

### Inferences
- **Dominant palette:** downsample to about 100×100, convert to CIELab or OKLab (perceptually uniform, so Euclidean distance ≈ perceived difference), run k-means with k=5. Store the centroids and pixel shares as `palette jsonb`, plus the top colour's hue/chroma and a mean-Lab vector for colour-distance sequencing. [unsourced/knowledge]
- **Colour temperature / warmth:** the mean b* (yellow–blue) in Lab, or the mean OKLab b, is a robust warm/cool proxy. Saturation = mean chroma. A B/W detector is chroma below a threshold. [unsourced/knowledge]
- **Brightness / contrast / key:** mean L*, standard deviation of L* (RMS contrast), and the share of pixels below 0.15 or above 0.85 L for low-key/high-key classification. [unsourced/knowledge]
- **Orientation / aspect ratio:** compute from pixel dimensions after applying EXIF Orientation. Platform crops (e.g. 4:5 vs 16:9) make this a hard sequencing constraint. [unsourced/knowledge]
- **Perceptual hashes:** `imagehash` (Python) provides pHash/dHash/aHash/wHash as 64-bit values. A Hamming distance of about 10 or less flags near-duplicates or burst frames. Store them as `bigint` and query via `bit_count(a # b)` in Postgres. Embedding cosine above about 0.95 is a complementary "same shoot / same pose" signal. [unsourced/knowledge]
- **EXIF:** capture time, camera/lens, focal length, aperture and ISO are useful for "series" grouping (same session = within N minutes). Strip EXIF (GPS especially) on publish for privacy. [unsourced/knowledge]

### Gaps
- No benchmarks were fetched for palette-extraction speed or pHash duplicate thresholds; treat the thresholds above as starting points to calibrate on the actual library.

---

## 4. Aesthetic / quality scoring

### Takeaway
Off-the-shelf aesthetic predictors correlate only moderately with human ratings (AVA SRCC about 0.8 for the best MLLM-based scorers such as Q-Align/One-Align). They are fine as a weak prior or tie-breaker, but should not be the sole gate for a curated, stylistically specific library. A small head trained on the owner's own keep/reject history over the stored embeddings is likely more reliable.

### Cited Findings
- Q-Align / One-Align scores about **0.823 SRCC on AVA**, reported in a comparison table of a later paper (RvTC reaches 0.833 in the same table). Different papers' evaluation setups are not directly comparable. — [arXiv 2507.14997](https://arxiv.org/html/2507.14997v1)
- The LAION aesthetic predictor is an MLP on CLIP ViT-L/14 features trained on AVA, SAC and LAION-Logos ratings. — summarised in [arXiv 2503.06141 (Next Token Is Enough)](https://arxiv.org/html/2503.06141v1)
- A 2026 paper (AesDistill) uses both Q-Align and LAION-AES as aesthetic scorers. Its correlation numbers were not retrieved. — [arXiv 2611.25635](https://arxiv.org/pdf/2611.25635)

### Inferences
- **Practical tiering:** (1) cheap technical-quality checks such as blur (variance of Laplacian), exposure clipping and resolution [unsourced/knowledge]; (2) LAION-style MLP on CLIP/SigLIP embeddings, almost free once the embedding exists; (3) Q-Align/MLLM scoring only if a GPU is available (it is a 7B-class MLLM [unsourced/knowledge]). NIMA, MUSIQ and CLIP-IQA are older and lighter (pyiqa implements them [unsourced/knowledge]).
- Aesthetic models are trained on generic photography (AVA). They tend to under-score unconventional, low-key, or artistic-nude work, so calibrate them on the owner's own history before using them as a filter.

### Gaps
- No direct head-to-head of LAION v2.5 (SigLIP) vs Q-Align vs MUSIQ vs CLIP-IQA on the same benchmark was found. The reliability of these scorers on artistic or nude photography is undocumented.

---

## 5. Storage and query: pgvector vs dedicated vector DBs, schema, clustering

### Takeaway
At 5k–50k images, Postgres + pgvector is more than sufficient: brute-force exact search over 50k × 768-d halfvec takes milliseconds, and HNSW is optional. pgvector 0.8's iterative index scans solve the "filter + ANN returns too few rows" problem. Immich itself runs on Postgres, using VectorChord rather than a separate vector DB. A dedicated vector DB adds operational cost with no benefit at this scale.

### Cited Findings
- pgvector 0.8.0 added **iterative index scans**. Before 0.8.0 filters ran after the index scan, so a 10%-selective filter with the default `hnsw.ef_search=40` returned about 4 rows. Enable with `SET hnsw.iterative_scan = strict_order | relaxed_order`; it is bounded by `hnsw.max_scan_tuples` (default 20,000) and `hnsw.scan_mem_multiplier`. — [PostgreSQL news: pgvector 0.8.0](https://www.postgresql.org/about/news/pgvector-080-released-2952/); [pgEdge docs](https://docs.pgedge.com/pgvector/v0-8-5/iterative-index-scans/); [AWS blog](https://aws.amazon.com/blogs/database/supercharging-vector-search-performance-and-relevance-with-pgvector-0-8-0-on-amazon-aurora-postgresql)
- `halfvec` (16-bit floats) can be indexed with HNSW up to 4,000 dimensions using `halfvec_cosine_ops` / `halfvec_l2_ops`. — [pgvector README on PGXN](https://pgxn.org/dist/vector)
- Immich runs CLIP search inside Postgres via VectorChord. — [Immich docs](https://docs.immich.app/features/searching)

### Inferences
- **Schema sketch:**
  - `image(id, storage_key, sha256, width, height, orientation, taken_at, exif jsonb, phash bigint, dhash bigint, created_at)`
  - `image_embedding(image_id, model text, dim int, vec halfvec(768), PRIMARY KEY(image_id, model))`, so models can be swapped or several kept side by side (e.g. SigLIP + DINO).
  - `image_tags(image_id, tagger_model, prompt_version, shot_type, setting, lighting, mood, composition, nudity_level, colour_mode, subjects text[], description text, raw jsonb)`
  - `image_color(image_id, palette jsonb, mean_lab real[3], brightness, contrast, warmth, saturation, is_bw)`
  - `image_quality(image_id, aesthetic real, sharpness real, model)`
  - `image_cluster(image_id, run_id, cluster_id, prob)`
  - `publication_plan(position, image_id, planned_for, plan_version)`
  - Indexes: GIN on `subjects`, B-tree on enums, optional HNSW on `vec` (at 50k rows a sequential scan is fine).
- **Clustering:** k-means (k ≈ √N/2) on L2-normalised embeddings gives balanced "themes" for round-robin. HDBSCAN (after UMAP to about 10–20 dims) finds natural series and labels outliers as noise, which suits "same shoot" detection. UMAP to 2-D is for visualisation and an admin "map" view only; do not cluster on 2-D UMAP. Recluster in batch (nightly / on N new images); assign new images to the nearest centroid in between. [unsourced/knowledge]

### Gaps
- No benchmarks were fetched comparing pgvector vs Qdrant, Weaviate or LanceDB at this scale. At ≤50k vectors, latency differences are irrelevant.

---

## 6. Sequencing algorithms (features → ordered publication queue)

### Takeaway
Playlist sequencing literature treats smooth ordering as a TSP / shortest-Hamiltonian-path problem over feature distances, and finds that purely greedy nearest-neighbour degrades into rough jumps late in the sequence. For social publishing the aim is "related but not repetitive", so a minimum-distance TSP is the wrong objective on its own. Sliding-window DPP/MMR diversification combined with hard constraints (no near-duplicates or same series within N posts, orientation mix, cluster rotation) is the better fit. A greedy scheduler with lookahead usually suffices at the scale of one post per day.

### Cited Findings
- Playlist ordering is framed as a TSP: minimising the sum of distances between consecutive songs. — [Medium: Playlist optimisation as TSP](https://medium.com/dataseries/playlist-optimisation-as-a-traveling-salesperson-problem-f31f73c417fa)
- A DAFx paper orders music by applying TSP algorithms over timbral-similarity distances and compares four TSP heuristics. — [DAFx paper archive](https://dafx.de/paper-archive/details/-3ycOXFs0-fhZK8sNxoqCQ)
- A Union College project found that "once the algorithm gets too greedy, it struggles to make a smooth playlist". — [Union College poster](https://cs.union.edu/Archives/SeniorProjects/2016/CS.2016/files/curbowj/curbowj-499-poster.pdf)
- Open-source TSP playlist tools: MixWithTSP (an "enhanced TSP" for DJ mixes), Spotisorter (TSP over Spotify audio features), and a smart-shuffle-via-TSP write-up. — [MixWithTSP](https://github.com/Yoctoboy/MixWithTSP); [Spotisorter](https://awesome.ecosyste.ms/projects/github.com%2Fmandejan%2Fspotisorter); [dev.to smart shuffle](https://dev.to/felixhilden/smart-playlist-shuffle-using-travelling-salesman-58i1)
- A 2025 AI-DJ paper sequences tracks using MERT embeddings so each flows into the next. — [Sabanci AI DJ paper](https://research.sabanciuniv.edu/52373/1/AI_DJ_AM2025.pdf)
- **DPP diversification:** Chen, Zhang & Zhou (NeurIPS 2018) give an exact greedy MAP inference for DPPs in O(k·n·d)-ish time. It improves the relevance–diversity trade-off in recommendation and **adapts to diversity required only within a sliding window**, which maps directly to "no similar images within the last N posts". — [arXiv 1709.05135](https://arxiv.org/pdf/1709.05135); [NeurIPS 2018](https://papers.neurips.cc/paper_files/paper/2018/file/dbbf603ff0e99629dda5d75b6f75f966-Paper.pdf); follow-up [Lazy & fast greedy DPP, arXiv 2206.05947](https://arxiv.org/pdf/2206.05947)
- No open-source **photo** sequencing project was found in the search; all hits were music playlists. — (search result, see sources above)

### Inferences
- **Recommended composite scheduler** [inference]. At each step choose the next image `x` from the eligible pool, maximising:
  `score(x) = w_q·quality(x) + w_f·freshness/age(x) − w_s·max_sim(x, last N posted)` (MMR form), subject to hard constraints:
  - no pHash near-duplicate or same-series (EXIF time / HDBSCAN cluster) within the last N posts
  - max K per cluster per rolling window
  - orientation/shot-type alternation rules
  - a "smooth but not too smooth" **target band** on the distance to the previous post: `d_min ≤ cos_dist(prev, x) ≤ d_max`, so consecutive posts are related but not repetitive
- **Cluster round-robin** (rotate across k-means themes, picking the best-scoring item in each) is the simplest robust diversity mechanism and is easy to explain in an admin UI.
- **Themed runs:** pick a cluster or tag, then order its members with a short TSP/Hamiltonian path (OR-Tools routing with a dummy depot gives an open path; LKH for larger runs) over a blended distance `α·embedding + β·Lab colour + γ·brightness`. This yields a visually smooth mini-series of 5–10 posts. At n ≤ a few hundred, OR-Tools solves near-optimally in seconds. [unsourced/knowledge]
- **Constraint programming** (OR-Tools CP-SAT) suits a fixed horizon such as "plan the next 30 posts" with rules like "no repeats within N" and "max M per series per week". Simulated annealing over swap moves on the same objective is a simpler alternative. Both are overkill when posting about once a day; a greedy MMR/DPP pick with 3–5-step lookahead is typically enough. [unsourced/knowledge]
- **Incremental re-planning:** keep only a short committed horizon (e.g. the next 3–7 posts) and recompute the rest when new images arrive or the owner edits the queue. New images get a freshness boost so they are not starved. Persist `plan_version` so the admin UI can show diffs. [inference]

### Gaps
- No published evaluation of photo-feed sequencing quality (e.g. engagement vs smoothness) was found, and no photo-book auto-layout papers were retrieved within budget.
- OR-Tools and LKH performance figures for this problem size were not fetched (from background knowledge they are trivial at n ≤ 1k).

---

## 7. Worked numbers: indexing 5k and 50k images

### Takeaway
Embedding is cheap however it is done. Hosted embeddings cost under $10 for 50k images; Voyage is free within its 150B-pixel allowance and Gemini batch costs about $3. CPU SigLIP is about 5–45 min (5k) to about 1–5 h (50k) on one multi-core box. Vision-LLM tagging dominates the cost but is still small: about $0.60–$15 for 5k and $6–$150 for 50k, depending on model, image size and batch use. Batch APIs complete within their stated windows (typically ≤24 h [unsourced/knowledge]).

### Cited Findings (inputs used)
- CPU SigLIP base: 18.4 img/s FP32 (AMD card); about 10,250 img/h on Mixpeek's multi-core setup — [AMD-PAVS-AI/siglip](https://huggingface.co/AMD-PAVS-AI/siglip); [Mixpeek](https://mixpeek.com/guides/why-is-my-image-embedding-model-so-slow-on-cpu.md)
- Gemini Embedding 2: $0.00012/img standard, $0.00006 batch — [Google pricing](https://aistudio.google.com/docs/pricing)
- Voyage multimodal: $0.0012/img at ≥2 MP, $0.0006 at 1 MP (computed from $0.60/B px), 150B px free — [Voyage pricing](https://docs.voyageai.com/docs/pricing)
- Token counts and prices for LLMs: see section 2 — [Claude vision](https://platform.claude.com/docs/en/build-with-claude/vision); [OpenAI vision](https://developers.openai.com/api/docs/guides/images-vision); [OpenAI pricing](https://developers.openai.com/api/docs/pricing); [Google pricing](https://aistudio.google.com/docs/pricing)

### Inferences (calculations; assumptions stated)

**(a) CPU-hosted SigLIP 2 base (ONNX/PyTorch FP32, one multi-core box, excluding download time)**

| Images | @ ~2.8 img/s (Mixpeek 10,250/h) | @ ~18 img/s (AMD card) | Marginal cost |
|---|---|---|---|
| 5k | ~30 min | ~5 min | ~$0 on an owned machine; a few cents on a rented CPU VM |
| 50k | ~4.9 h | ~46 min | same |

Add image fetch/decode (R2/Dropbox download is likely the bottleneck: at 2 MB per image, 50k images is about 100 GB of transfer). Index from a downscaled ≤512 px thumbnail to cut both. Large SigLIP2 variants (L/SO400M) are roughly 4–10× slower [unsourced/knowledge].

**(b) Hosted embedding API**

| Images | Gemini Emb 2 std | Gemini Emb 2 batch | Voyage mm (1–2 MP) | Voyage after free tier |
|---|---|---|---|---|
| 5k | $0.60 | $0.30 | $3–6 list, **$0** within free 150B px | — |
| 50k | $6.00 | $3.00 | $30–60 list, **$0** (50k × 2 MP = 100B px < 150B) | — |

Wall-clock time is limited by rate limits and upload bandwidth (minutes to a couple of hours), or by the batch window.

**(c) Vision-LLM structured tagging.** Assumptions: one image of about 1 MP, about 400 prompt/schema tokens, about 250 JSON output tokens, no reasoning tokens. Reasoning models add output tokens, so set minimal reasoning effort.

| Model | Image tok | ≈ $/image std | 5k std / batch | 50k std / batch |
|---|---|---|---|---|
| Gemini 2.5 Flash-Lite | ~1,032 (tile rule, unverified) | ~$0.00024 | $1.2 / $0.6 | $12 / $6 |
| gpt-5-nano (deprecated) | 1,536 | ~$0.00020 | $1.0 / $0.5 | $10 / $5 |
| gpt-5-mini (deprecated) | 1,229 | ~$0.0009 | $4.5 / $2.3 | $45 / $23 |
| gpt-4.1-mini | 1,659 | ~$0.0012 | $6 / $3 | $61 / $31 |
| gpt-5 low detail (70 tok) | 70 | ~$0.0031 (output-dominated) | $15 / $8 | $155 / $78 |
| Gemini 3 Flash Preview | ~1,032 (unverified) | ~$0.0015 | $7 / $3.6 | $73 / $36 |
| Claude Haiku 4.5 (1000×1000) | 1,296 | ~$0.0017 input + output (output price not verified) | ≥$8.5 | ≥$85 |

- Downscaling to 512 px cuts the image-token part about 4× (e.g. Claude 361 tokens). For cheap models, cost is then dominated by output tokens.
- Successor models (gpt-5.4-nano, gpt-5.6-luna at $0.20 / $1.2x) have unknown vision multipliers; check them before choosing.
- Self-hosted Qwen3-VL needs a GPU (no throughput numbers found), but has no per-image fee and no provider refusals.

### Gaps
- Real throughput of the current Python publisher's download path (Dropbox/R2) dominates wall-clock time and should be measured.
- Gemini per-image tokenisation and Anthropic output and batch prices were not verified this session (see section 2).
- Price staleness: all API prices were fetched 2026-12-05. The OpenAI gpt-5 / 5-mini / 5-nano models are marked deprecated, so budgets based on them will need migrating to their successors.
