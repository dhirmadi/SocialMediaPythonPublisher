# Current codebase: image selection, analysis and storage (Publisher V2 + orchestrator)

Snapshot: SocialMediaPythonPublisher `main` at `b0d8cf6` (2026-12-04); platform-orchestrator at `1ea5884` (2026-12-01). All paths below are relative to `/Users/evert/Documents/GitHub/SocialMediaPythonPublisher` unless prefixed `orchestrator:` (= `/Users/evert/Documents/GitHub/platform-orchestrator`). Sources are local files cited as path:line; no web sources were used.

## 1. How the next image is chosen today

### Takeaway
Selection is a random shuffle of a fresh storage listing on every run. The only filter is a dedup veto against a local `posted.json` file of hashes. There is no ordering, scoring, queue or index. Keep/Remove are folder moves that take an image out of the source folder; they are not lists that selection reads.

### Cited Findings
- `WorkflowOrchestrator._select_image` (`publisher_v2/src/publisher_v2/core/workflow.py:141-325`) is the only selector. `execute()` calls it at `workflow.py:402`. Preview and dry-publish runs skip the posted-state veto (`respect_posted_state=False`).
- **Metadata path** (`storage.supports_content_hashing()` is True for both R2 and Dropbox, `services/managed_storage.py:722-724`, `services/storage.py:456`): the run lists `(filename, content_hash)` (`workflow.py:162`), loads the posted hash sets (`workflow.py:168-169`), then calls `random.shuffle(images_with_hashes)` (`workflow.py:171`).
  - When every listed hash is already posted, the run returns early with "No new images to post (all duplicates)" (`workflow.py:203-228`).
  - Images whose content hash is not posted are tried first (`workflow.py:231-240`). Each candidate is **downloaded in full** to compute a SHA-256, and the first one whose digest is not in `posted_hashes` wins (`workflow.py:242-251`).
- **Legacy path** (`workflow.py:252-291`): `list_images` → `random.shuffle` (`:261`) → download each image and use SHA-256 only.
- **Explicit selection** (`--select` on the CLI, or the web Publish button): `select_filename` bypasses the random pick but still applies the posted veto, returning `ALREADY_PUBLISHED_ERROR` (`workflow.py:173-201`). Web publish always passes the operator-chosen filename: `web/service.py:1147`, which calls `orchestrator.execute(select_filename=filename, ...)` around `service.py:1218`. The CLI flags `--select`, `--dry-publish` and `--preview` are defined at `publisher_v2/src/publisher_v2/app.py:37-44`.
- **Dedup state is a local file.** `utils/state.py:29-33` writes `posted.json` under `$XDG_CACHE_HOME/publisher_v2` (default `~/.cache/publisher_v2`). It holds SHA-256 hashes and provider content hashes, guarded by an fcntl lock and atomic rename (`state.py:41-185`). The file is written after publish and before archive (`workflow.py:1037`, `:1040`).
- **The DB publish store is consulted only after selection.** `_already_posted` returns False whenever a publish store exists (`workflow.py:124-139`). The lease claim runs after selection and before AI (`workflow.py:442-516`). If every platform for the hash is already published, the run skips AI with nothing to publish (`workflow.py:504-507`).
  - PUB-054 (Proposal) documents this gap: "Selection ignores the store", and posted state is "not tenant-keyed" (`docs_v2/roadmap/PUB-054_publish-state-integrity.md:18-22`).
  - PUB-054 proposes a bulk store lookup during selection and a distinct `nothing_left_to_publish` outcome (`PUB-054...md:27-33`).
- **Archive is the main practical dedup.** After a successful publish the image moves to `archive_folder` (`workflow.py:1046-1060`; `storage.archive_image`). Listing returns only the immediate children of `image_folder`, so archived, kept and removed images drop out of the candidate set (`managed_storage.py:240-252`, `:268-279`).
- **Keep/Remove are curation moves.** `keep_image` and `remove_image` move the image plus its sidecars into `image_folder/keep` or `image_folder/reject` (`web/service.py:1247-1304`; defaults in `config/schema.py:37-38`). Both are gated by the `keep_enabled`/`remove_enabled` flags and are admin-only routes (`web/app.py:~649-712`). There is no "approved queue" concept: a kept image is no longer in the source folder.
- `GET /api/images/random` (`web/app.py:523-540`, `web/service.py:645-672`) is **viewing only**. It picks at random from the cached listing and excludes the last 50 shown images, using an in-memory `deque(maxlen=50)` (`service.py:327`, `:659-666`). It does not affect publishing.

### Inferences
- On Heroku the dyno filesystem is ephemeral, so `posted.json` resets on every restart or deploy. In production, dedup therefore actually depends on (a) archive moving published files out of the folder and (b) the `pv2_publish_record` lease check, which happens after a random pick. This is consistent with PUB-054's problem statement.
- Every automatic pick downloads at least one full image before deciding, and downloads more when it hits posted duplicates.

### Gaps
- No code or doc describes any priority, weighting or ordering of candidates beyond shuffle plus "content hash not yet posted".

## 2. Storage backends, listing and upload hooks

### Takeaway
There are two backends behind `StorageProtocol`: Dropbox (legacy) and an S3-compatible "managed" backend that targets Cloudflare R2. Listing is poll-based, with no events. The admin Library upload endpoint is the only place where a new image enters through the app.

### Cited Findings
- `create_storage` picks `ManagedStorage` when `config.managed` is set, otherwise `DropboxStorage` (`services/storage_factory.py:10-29`). The protocol is in `services/storage_protocol.py` (list_images :54, list_images_with_hashes :65, download_image :75, get_temporary_link :84, write_sidecar_text :102, archive_image :120, move_image_with_sidecars :129, delete_file_with_sidecar :138, list_objects :194).
- **ManagedStorage** (`services/managed_storage.py:1-5`) says it "Targets Cloudflare R2 but works with any S3-compatible backend".
  - It uses boto3 wrapped in `asyncio.to_thread`. Config fields are access key, secret, `endpoint_url`, `bucket` and `region="auto"` (`config/schema.py:49-56`).
  - `list_images_with_hashes` uses paginated `list_objects_v2` with `Delimiter="/"`, takes the **ETag** as the content hash at no extra cost, and counts each page as one billable R2 op (`managed_storage.py:286-318`).
  - Only `.jpg/.jpeg/.png` files are listed.
- **DropboxStorage**: `list_images_with_hashes` returns the Dropbox `content_hash` (`services/storage.py:280-297`).
- **Thumbnails** (PUB-092) are persisted in R2 at `<image_folder>/_thumbs/<size>/<etag>.jpg` (`managed_storage.py:71-72`). The `_thumbs` folder name is reserved (`config/schema.py:40-45`).
- **Web listing cache**: the in-memory, per-service image list has a TTL from `WEB_IMAGE_CACHE_TTL_SECONDS` (`web/service.py:316-327`, `:563-600`; `config/runtime_settings.py:178`). It is invalidated by library writes (`service.py:553-560`).
- **Upload**: `POST /api/library/upload` is admin-only, rate-limited and checks magic bytes (`web/routers/library.py:791-852`); it is managed storage only (`_check_library_available`). Other library routes are list (`:572`), delete (`:853`) and move (`:875`). The upload handler does not trigger analysis or record anything in the DB.
- No webhook, R2 event-notification or queue consumer exists in `publisher_v2/src` (searched for scheduler/cron/event terms, section 6).
- The prod image location comes from user memory, not the repo: R2 bucket `heroku` under `fetlife/fetlife/`, and `.env R2_BUCKET_NAME=publisher-media` is stale (memory file `r2-production-bucket.md`). The orchestrator repo root contains `fetlife_dropbox_to_r2.checkpoint.json`, a migration artifact.

### Inferences
- An index could be kept fresh in one of two ways. (a) Hook the upload handler and the library move/delete routes, the curation routes and archive. (b) Periodically reconcile against `list_objects_v2`, which is cheap because the ETag is in the listing. Uploads made outside the app, such as direct R2 or Dropbox writes, are only visible through (b).

### Gaps
- Nothing in the repo documents whether R2 event notifications or Cloudflare Queues are enabled on the bucket.

## 3. Vision analysis: fields, timing, model, cost, persistence

### Takeaway
Vision runs per image, at the moment an operator clicks Analyze in the web UI or during a publish run (CLI or web) when no reusable captions exist. The full `ImageAnalysis` is never stored as a whole. Part of it (tags, subject, lighting, palette, alt text, and so on) goes into the `.txt` sidecar next to the image. `description`, `mood`, `nsfw`, `sensory_detail` and `mood_note` are not persisted anywhere.

### Cited Findings
- **`ImageAnalysis` fields** (`core/models.py:21-53`):
  - Required: `description` and `mood`.
  - Optional: `tags`, `nsfw`, `safety_labels`, `sd_caption`, `subject`, `style`, `lighting`, `camera`, `clothing_or_accessories`, `aesthetic_terms`, `pose`, `composition`, `background`, `color_palette`, `alt_text`, `distinctive_detail` (#81), `sensory_detail` and `mood_note` (#138; "never written to SD/sidecar metadata").
- **Analyzer**: `VisionAnalyzerOpenAI` (`services/ai.py:438-732`) uses `response_format=json_object` (`ai.py:487`). It has a primary pass plus one fallback pass (`ai.py:532-580`) and also returns `AIUsage` token counts (`core/models.py:11-18`).
- **Model and detail defaults**: `vision_model="gpt-4o"`, `caption_model="gpt-4o-mini"` (`config/schema.py:89-95`).
  - `vision_max_dimension=2048`, `vision_detail="high"`, fallback 2048/high (`schema.py:148-169`). The comment says "PUB-104: high/2048 by default (owner decision 2026-12-04); the orchestrator does not project these fields, so tenants run on the default."
  - The orchestrator *can* send `ai.vision_model` and `vision_*` (`config/orchestrator_models.py:120-150`; mapping in `config/source.py:114-138`).
  - Reasoning-model support (`gpt-5*`, `o*`) is in `ai.py:~129-178`. PUB-095 notes OpenAI shuts down `gpt-4o`/`gpt-4o-mini` in the API on 2027-01-14 (`docs_v2/roadmap/PUB-095_reasoning-model-requests.md:20`).
- **Cost data points**:
  - PUB-104 says high detail is "about 4,500 vision tokens per image instead of about 1,500" (`docs_v2/roadmap/archive/PUB-104_vision-sees-the-model.md:100-102`).
  - PUB-041 says that, under the original high-detail full-res setup, a 4000×6000 photo was "~1105 image tokens per call" (`archive/PUB-041_vision-cost-optimization.md:20`).
  - `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md:15-17` estimates ~$4.55 per 1K images for gpt-4o vision + gpt-4o-mini caption. This predates PUB-104's switch to high detail, so it is likely stale.
  - PUB-105 best-of-3 captions: "3 + 6 calls instead of 1" per photo with two platforms, and "One photo a day makes the cost negligible" (`archive/PUB-105_best-of-n-captions.md:127-131`).
- **When analysis runs**:
  - (a) Publish run, `workflow.py:526-545`: gated by `features.analyze_caption_enabled`. It is skipped when the lease finds nothing to publish, or when the captions of a partial-publish retry are reused from the sidecar (`workflow.py:508-523`, `:1360-1391`).
  - (b) The web Analyze button (`web/service.py:780-1130`) is **sidecar-first**: a sidecar holding a real social caption is a cache hit and no vision call is made (`service.py:867-899`, log event `web_analyze_sidecar_cache_hit`). `force_refresh` bypasses it, and a fresh analysis runs at `service.py:962`.
  - (c) Preview mode (`--preview`) does run vision but writes nothing (`workflow.py:330-333` docstring).
  - PUB-081 (Proposal): a web publish with every caption supplied still re-runs vision, costing "4.8s of a 13.4s publish" (`docs_v2/roadmap/PUB-081_publish-reuses-analysis-with-overrides.md:21`).
- **Sidecar persistence** (`services/sidecar.py:30-125`; format in `utils/captions.py:194-300`):
  - Layout: line 1 is the SD prompt, then a `# ---` line, then `# key: value` lines. The file is written via `storage.write_sidecar_text` next to the image.
  - Phase-1 keys: `image_file`, `sha256`, `created`, `sd_caption_version`, `model_version`, `dropbox_file_id`/`dropbox_rev` from `get_file_metadata`, `artist_alias`.
  - Phase-2 keys, written only if `captionfile.extended_metadata_enabled` (`sidecar.py:80-82`): `subject`, `lighting`, `pose`, `camera`, `materials`, `art_style`, `composition`, `background`, `color_palette`, `alt_text`, `distinctive_detail`, `tags`, `aesthetic_terms`, `moderation` (= safety_labels) (`captions.py:212-249`).
  - Caption keys: `caption_generated` (JSON of per-platform captions), `caption_angles`, and optionally `caption`/`caption_edited`.
  - Writers: workflow `:789`, web Analyze `service.py:1115`. Curation and archive move sidecars together with the image (`move_image_with_sidecars`).
- **Reading analysis back**: `_reuse_generated_captions` rebuilds an `ImageAnalysis` with `description=""` and `mood=""`, recovering only `tags` and `alt_text` from the sidecar (`workflow.py:1383-1391`). This confirms that description and mood are not persisted.
- The Library list exposes `has_sidecar` ("analysis metadata already exists") per object (`web/models.py:24-36`).
- AI token usage is metered to the orchestrator per tenant through `UsageMeter.emit` (`services/usage_meter.py:62-126`).

### Inferences
- A persistent index would need to store the full `ImageAnalysis` JSON, because the sidecar is lossy (no description/mood/nsfw) and is not queryable.
- Analysing a backlog up front costs about 4.5k vision tokens per image at the current high detail, plus output tokens. Pricing per token is not recorded in the repo.

### Gaps
- No current per-call dollar figure in the repo for gpt-4o at high/2048. The 1K-image estimate in `AI_PROMPTS_AND_MODELS.md` is likely stale.
- The production `vision_model` override sent by the orchestrator was not verified. User memory notes "orchestrator drops vision_detail".

## 4. Database

### Takeaway
Optional async Postgres via SQLAlchemy 2 + asyncpg, with Alembic migrations run at Heroku release. There are three live `pv2_` tables: caption history, caption drafts and per-platform publish records. There is no image, analysis, score or engagement table.

### Cited Findings
- **Engine**: `db/__init__.py:1-60`. All DB features degrade to no-ops without `DATABASE_URL` (`:4`, `:39-58`).
- **Release**: the Procfile's `release:` runs `alembic -c publisher_v2/alembic.ini upgrade head` if `DATABASE_URL` is set. The Procfile also has a single `web:` uvicorn process.
- **Migrations** (`publisher_v2/alembic/versions/`): `001_create_caption_history`, `002_create_publish_record`, `003_create_instagram_session`, `004_add_caption_angle_column`, `005_drop_instagram_session`, `006_create_caption_draft`.
- **Models** (`db/models.py`). The table prefix is `pv2_` to avoid collisions with orchestrator tables "in the shared Postgres instance" (`:1-5`).
  - `pv2_caption_history` (`:19-49`): tenant, platform, caption_text, image_filename, image_sha256, correlation_id, model_version, caption_source, was_truncated, original_length, angle, created_at. Store: `db/caption_store.py`.
  - `pv2_caption_draft` (`:52-84`, PUB-100): tenant, image_filename, image_sha256, platform, draft_text, model_version, angle, source, created_at, outcome (`published_unedited | published_edited | superseded | removed | deleted`), published_text, outcome_at. Store: `db/caption_draft_store.py`.
  - `pv2_publish_record` (`:87-116`): tenant, content_hash, platform, status (`leased → published | failed | unknown`), post_id, error, leased_at, finished_at. It has a unique key on (tenant, content_hash, platform). Store: `db/publish_store.py` with `acquire_lease` :64, `mark` :202, `posted_platforms` :264.
- `pv2_publish_record` is the closest thing to published history. It holds per-platform `post_id` (the Telegram message_id) and timestamps, keyed by content hash, not filename.
- **DB location**:
  - Since 2026-09-27, prod `fetlife-production-org` has used the orchestrator's Heroku Postgres `postgresql-defined-25454` (essential-0, 20 connections). With `WEB_CONCURRENCY=2` (`docs_v2/roadmap/PUB-077_db-pool-budget.md:18-21`), PUB-077 (Proposal) caps the pool.
  - PUB-087 (Not Started): the DB is "moving from Heroku Postgres (essential-0, attached to org-prod) to a Hetzner-managed Postgres 17 server (n0ov.your-database.de, database and role publisher)", using TLS via `PGSSLMODE=verify-full` + `PGSSLROOTCERT` (`PUB-087_db-tls-certificate-verification.md:20-44`).
  - User memory says the PUB-087 docs were merged and the next steps are implementation, then cutover.

### Inferences
- The new index would be a new `pv2_*` table plus an Alembic migration 007. The 20-connection shared budget (or the Hetzner server after cutover) argues for low-frequency batch writes.

### Gaps
- Whether the Hetzner cutover has happened as of 2026-12-05 is not confirmed in the repo. PUB-087 is still "Not Started" in the README.

## 5. Engagement data and platforms

### Takeaway
There is no engagement capture of any kind. Publishing targets are Telegram (bot `send_photo` to a channel) and email. FetLife is reached through the email publisher, using the upload-by-email flow. The only feedback signals stored are operator caption edits (drafts) and publish status.

### Cited Findings
- Publisher modules: `services/publishers/{base,email,telegram}.py`. Instagram was removed (PUB-089), and Bluesky/Mastodon are Not Started (PUB-027/030).
- **Telegram**: `bot.send_photo(chat_id=channel_id, ...)` returns `post_id=str(message.message_id)` (`services/publishers/telegram.py:69-72`).
- **Email**: "Used for the FetLife-style upload-by-email flow". It can also send a confirmation copy with tags to admins (`services/publishers/email.py:1-5`). Success returns no post_id (`email.py:171`).
- FetLife-specific config includes the caption in the subject, plus a `Private:`/`Avatar:` subject prefix (`config/schema.py:227-256`). The config type `fetlife` lives in the `PUBLISHERS` env and needs `recipient` (`config/loader.py:354-360`).
- A grep for `reaction|views|likes|engagement|getUpdates|message_reaction` in `publisher_v2/src` finds no engagement code.
- Operator-feedback signals in use today:
  - Caption drafts with outcome (PUB-100), used by learned voice (PUB-101).
  - Rolling caption eval (PUB-102), and the LLM judge calibrated on owner scores (PUB-103).
  - None of these is an image-level signal.

### Inferences
- "Viewers" has no data representation. Telegram channel views and reactions would need a new integration (Bot API updates, or MTProto for view counts). FetLife offers no API in this codebase.

### Gaps
- No doc describes FetLife audience metrics or any plan to collect them.

## 6. Scheduling and publish cadence

### Takeaway
Publisher V2 has no scheduler, worker or cron in the repo. The Procfile is web + release only. Publishing in practice is operator-triggered from the web UI (Analyze → Publish of a chosen image), or by an external cron running the CLI. Roadmap docs describe the cadence as roughly one image per day.

### Cited Findings
- Procfile: `web:` uvicorn plus `release:` alembic only. There is no APScheduler, Celery or RQ in `pyproject.toml`, and no scheduler code in `publisher_v2/src` (grep found none).
- The docs say "Cron/systemd triggers the CLI entrypoint on a schedule" (`docs_v2/02_Specifications/USER_FLOW.md:17-18`). They also say "Scheduled post: Cron or external scheduler triggers CLI entrypoint" (`docs_v2/03_Architecture/SYSTEM_DESIGN.md:71`) and list "Cron/systemd/CI scheduler for recurring jobs" (`docs_v2/03_Architecture/ARCHITECTURE.md:194`).
- Cadence: "one tenant publishes about one image a day" (`docs_v2/roadmap/archive/PUB-100_caption-drafts.md:104`); "One photo a day" (`PUB-105...md:131`).
- The orchestrator uses Heroku Scheduler for its own ledger jobs only: low-balance hourly, storage metering 00:30, seat metering 01:00, provision reconciliation 01:30 (`orchestrator:docs/09_Operations/scheduler.md:13-24`). The orchestrator's Procfile is `web` + `release` only, and nothing there triggers publisher publishing.

### Inferences
- A "planned publication order" today would feed manual publishing. Automated cadence would need a new trigger: a Heroku Scheduler one-off on the publisher app, an orchestrator-driven call, or an in-process loop. For the in-process option, note the Eco/Basic dyno sleep and single-dyno constraints (section 8).

### Gaps
- Whether any Heroku Scheduler entry exists on `fetlife-production-org` is not recorded in either repo. The orchestrator runbook covers only `org-prod`.

## 7. Multi-tenancy and orchestrator config

### Takeaway
The per-host config comes from `GET /v1/runtime/by-host` (schema v2, cached by `ttl_seconds`). The flags for curation and analyze are orchestrator mandate columns. A new tenant-level toggle or setting would need orchestrator changes, because the orchestrator owns the contract: a mandate column, the runtime projection and the schema doc. Publisher models accept extra keys.

### Cited Findings
- Publisher-side models mirror the by-host response and all use `extra="allow"` (`config/orchestrator_models.py:1-10`).
  - `OrchestratorFeatures`: `publish_enabled`, `analyze_caption_enabled`, `keep_enabled`, `remove_enabled`, `auto_view_enabled`, `alt_text_enabled`, `smart_hashtags_enabled`, `voice_matching_enabled`, `storage_ops_metering_enabled`.
  - `OrchestratorStoragePaths`: `root`, `archive`, `keep`, `remove`. `OrchestratorStorage` holds `provider`, `credentials_ref` and `paths`.
- The contract doc lists the blocks `features`, `storage`, `auth`, `publishers`, `email_server`, `ai`, `captionfile`, `confirmation`, `content` and `platform_captions`, plus `config_version` (a sha256) and `ttl_seconds` (600 in the example) (`orchestrator:docs/02_Architecture/publisher-v2-service-api.md:104-207`).
- Orchestrator source: `instance_mandates` columns `feature_auto_view`, `feature_publish`, `feature_keep_curate`, `feature_remove_curate`, `feature_analyze_caption` and `feature_delete`, plus a `runtime_config_v2` JSON (`orchestrator:orchestrator/db/models.py:218-235`). They are projected in `orchestrator:orchestrator/services/runtime_config.py:703-714`.
- Rule from CLAUDE.md: when a change spans both repos, update the orchestrator (the contract owner) first.
- Tenant identity in Publisher DB rows is the `tenant` string column on all `pv2_` tables (`db/models.py`).

### Inferences
- An index that only reads storage and DB needs no new orchestrator field. A per-tenant on/off flag, cadence settings or ordering policy would need a new mandate column or `content`/`features` key in the orchestrator, plus a schema-doc update.

### Gaps
- Not checked: whether the orchestrator UI lets you edit arbitrary `runtime_config_v2` JSON without a migration.

## 8. Roadmap and infrastructure facts

### Takeaway
The highest PUB number used is **PUB-105** (best-of-N captions, Done). The recent stream PUB-098 to PUB-105 is all caption quality. None of it covers an image index, analysis caching or publication ordering. The related open proposals are PUB-054 (selection consults store), PUB-081 (reuse sidecar analysis) and PUB-087 (Hetzner DB TLS).

### Cited Findings
- `docs_v2/roadmap/README.md` index, Done items:
  - PUB-098 caption edited flag, PUB-099 caption repetition, PUB-100 caption drafts.
  - PUB-101 learned voice examples, PUB-102 rolling caption eval, PUB-103 caption judge.
  - PUB-104 vision sees the model, PUB-105 best-of-n captions.
- README index, open items:
  - PUB-052 caption candidate selection (Not Started). PUB-054 publish state integrity (Proposal).
  - PUB-056 Dropbox removal (Proposal). PUB-058 workflow stages (Proposal).
  - PUB-077 DB pool (Proposal). PUB-081 reuse analysis (Proposal). PUB-087 DB TLS (Not Started).
- A grep of `docs_v2` for PUB IDs tops out at PUB-105. The files `PUB-095_reasoning-model-requests.md` and the PUB-104/105 archives exist.
- **Library features shipped**: PUB-031 managed storage + admin library, PUB-032 sort/filter, PUB-033 unified browser, PUB-036 upload queue, PUB-037 bulk delete, PUB-092 R2 thumbnail store.
- **Heroku facts in the repo**:
  - Prod app `fetlife-production-org` with `WEB_CONCURRENCY=2` (`PUB-077...md:18-21`).
  - Shared 20-connection Postgres (`PUB-077...md:14-18`).
  - Orchestrator `org-prod` web formation has been Eco since 2026-11-28 (`orchestrator:docs/09_Operations/scheduler.md:26-31`).
- **Infra facts from user memory, not the repo**:
  - Publisher prod is back on a Basic dyno (2026-11-29), with a single web dyno.
  - Deploys go staging → `pipelines:promote` only.
  - Latest release v67 (2026-12-04).
  - Prod images live in R2 bucket `heroku` under `fetlife/fetlife/`.
  - The Hetzner PG targets are n0ot/n0ov.

### Inferences
- A new item would be PUB-106 or higher. It naturally depends on, or overlaps with, PUB-054 (selection consulting the store and tenant-keyed state) and PUB-081 (reusing stored analysis).

### Gaps
- The exact current dyno type for the publisher is not stated in the repo; the only source is user memory.
