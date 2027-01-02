# Architecture — Social Media Publisher V2

Version: 2.7
Last Updated: January 2, 2027

## 1. Architecture Pattern

Layered architecture with service abstractions, dependency injection, and a **three-layer configuration model**.

```
CLI (uv run) / Scheduler / Web (FastAPI)
        ↓
Application Layer (Workflow Orchestrator, Use Cases)
        ↓
Domain Layer (Models: Image, Caption, Post, Results)
        ↓
Infrastructure Layer (Adapters)
  - Storage: StorageProtocol (ManagedStorage, S3-compatible)
  - AI: VisionAnalyzerOpenAI, CaptionGeneratorOpenAI, CaptionJudge (OpenAI‑only)
  - Publishers: Telegram, Email (pluggable)
        ↓
External Services (Cloudflare R2, OpenAI, Telegram, SMTP)
```

## 2. Components

### Core Services
- **WorkflowOrchestrator**: Coordinates select → analyze → caption → publish → archive
- **StorageProtocol + ManagedStorage**: List, download, temporary link, archive (Cloudflare R2 or another S3-compatible store, PUB-024)
- **AiStage** (`core/ai_stage.py`, PUB-058): the one analyze, caption and sidecar step. Publish runs and web Analyze both use it
- **AIService**: Composes VisionAnalyzer + CaptionGenerator and applies style templates. Writes several caption drafts and keeps one (PUB-105)
- **CaptionJudge** (`services/caption_judge.py`): scores a draft against the tenant persona; a score of 1 rejects it and names the broken rule (PUB-139)
- **Publishers**: TelegramPublisher, EmailPublisher
- **Image catalog** (PUB-131): `pv2_image_catalog`, one vision analysis, closed labels and image features per image, filled by `tools/catalog.py`; read through `ImageCatalogStore`. Phase 2 keeps it current from the web app and the workflow: `services/catalog_hooks.py` (`CatalogHooks`, best effort: a failed catalog write logs a warning and the action succeeds) upserts after a fresh Analyze or a publish that ran vision, moves the row on Keep, publish-archive and library move, and deletes it on Remove and delete; `services/catalog_sync.py` (`CatalogSyncScheduler`) starts a debounced background `run_catalog` sync in the web process after successful uploads (`web/catalog_sync.py`; per-tenant advisory lock, one queued follow-up). Folder names resolve through `config/library_folders.py`, shared with the library router and the CLI. See [Image Catalog Reference](../02_Specifications/IMAGE_CATALOG_REFERENCE.md).
- **Flow-aware pick** (PUB-133): the daily image follows a flow (a few days in one location, intensity changing gradually) with no stored queue. `services/flow_pick.py` is a pure ranker: `rank(candidates, rows, image_folder, rng)` returns every candidate once, ordered by five tiers (target location, other real location, `other`/null, near-duplicate by dHash distance <= 6, uncatalogued) and a soft score (intensity jump, framing, same shoot). The flow is derived from history: `pv2_image_catalog.last_published_at` (migration 008), keyed by SHA-256 so it survives archive copies. `ImageCatalogStore.mark_published` records it after a run that posted to any platform (not preview, debug or dry-publish), before the archive step; a run that sent nothing because every platform already has the post only fills in a missing date (PUB-054); a failure logs `flow_pick_history_write_failed` and never fails the publish. `flow_snapshot` is a column-projected read (no analysis JSON). `backfill-history` and the end of every catalog sync fill history from `pv2_publish_record` (idempotent, never moves a timestamp back). The workflow ranks on the managed-storage metadata path of `_select_image`; `select_filename` bypasses it. The web `get_random_image` ranks when `publish_enabled` is true (snapshot cached with the listing TTL, cleared by `invalidate_image_listing`); otherwise it stays random. Any missing prerequisite or read error falls back to random order with a reason (`disabled`, `no_database`, `storage_not_managed` (web only), `catalog_read_error`, `catalog_empty`, `no_catalogued_candidates`). Kill switch: `FLOW_PICK_DISABLED`.

### Configuration (Three-Layer Model)
- **Config Loader** (Pydantic): Loads and validates all three config layers
  - **Secrets Layer**: `.env` only (never in repo)
  - **Dynamic Layer**: environment variables or the orchestrator (feature flags, deployment settings)
  - **Static Layer**: YAML files (AI prompts, platform limits, UI text, service limits)
- **FeaturesConfig**: Boolean toggles (`analyze_caption_enabled`, `publish_enabled`) applied globally
- **StaticConfig**: Versioned YAML files for prompts, limits, and internationalization

### Utilities
- Image ops, logging, rate limiting, retries, ID generation, caption formatting

## 3. Interfaces (summaries)
Storage:
- list_images(folder) -> list[str]
- list_images_with_hashes(folder) -> list[tuple[str, str]]  (filename, content hash: the ETag)
- download_image(folder, filename) -> bytes
- get_temporary_link(folder, filename) -> str
- get_thumbnail(folder, filename, size, format) -> bytes (server-side thumbnail, Feature 018)
- archive_image(folder, filename, archive_folder) -> str  (the stored filename)
- move_image_with_sidecars(folder, filename, target_subfolder) -> str  (the stored filename)
- delete_file_with_sidecar(folder, filename) -> DeleteOutcome(found, sidecar_removed)
- move_between_folders(src_folder, dst_folder, filename) -> None  (library move; never renames)

Moves and deletes (PUB-107):
- Archive, keep and remove never overwrite. A name is taken when the destination holds an image or a `.txt`
  file with the same stem. The image and its caption are then stored under the smallest free number:
  `image-2.jpg` and `image-2.txt`. Repeating a failed move reuses the copy it left,
  unless that would give another image with the same stem a caption.
- Every copy comes before the first delete. The caption file is deleted before the image.
- A caption file that another image with the same stem uses stays in the source folder.
- A library move does not rename. It refuses a taken name. If it fails before the first source delete, it
  removes the copies it made.
- Publish, keep, remove, delete, upload, library delete and library move share one lock per tenant and stem.
  The lock covers this process only. Choosing a destination name and copying to it also holds a lock per folder.

AI:
- VisionAnalyzer.analyze(url_or_bytes) -> ImageAnalysis(caption, tags, mood, nsfw_flags)
- CaptionGenerator.generate(analysis, style, hashtags, platform) -> str
- AIService.create_caption(url_or_bytes, style, hashtags, platform) -> str

Publishers (async):
- publish(image_path, caption, context: dict | None) -> PublishResult(success: bool, post_id: Optional[str], error: Optional[str])
- is_enabled() -> bool

Web API (FastAPI):

**Breaking change (#137): admin actions are Auth0-only.** The four image actions
(`POST /api/images/{filename}/analyze`, `.../publish`, `.../keep`, `.../remove`) call
`require_admin` **unconditionally** — they used to skip it when no admin login was configured. The
library routes, including `DELETE /api/library/objects/{filename}`, already called it and still do.
`WEB_AUTH_TOKEN` Bearer and `WEB_AUTH_USER`/`WEB_AUTH_PASS` Basic satisfy `require_auth` but never
`require_admin`, so **machine clients can no longer call those endpoints**: `503` when Auth0 is not
configured, `403` when it is but no admin cookie is presented. `WEB_ALLOW_UNAUTHENTICATED=1` does
not open them. The admin cookie is minted only by the Auth0 callback; the password login
(`web_admin_pw`, `POST /api/admin/login`) is gone.

**Strict mode (PUB-048):** `WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE=1` is now enforced inside
`require_admin` itself, not only inside `require_auth`. With a header backend configured, every
route that calls `require_admin` answers `401` ("Header authentication required in addition to the
admin cookie") for a cookie-only request — including the read-only view-permission call site in
`app.py` and `GET`/`POST /api/config/voice-profile`, which used to call `require_admin` alone and so
returned `200` for a cookie alone. A request with no or an invalid admin cookie still gets `403`
("Admin privileges required"); the header is re-verified, so a valid Bearer/Basic header plus a valid
cookie is unchanged. `/docs`, `/redoc` and `/openapi.json` are not served at all (`404`).

- `GET /` → HTML UI (with i18n text injection from static config)
- `GET /api/images/list` → ImageListResponse (filenames in the image folder)
- `GET /api/images/random` → ImageResponse (random image with metadata, includes `thumbnail_url`; `temp_url`, the link to the stored original, is set for admin sessions and `null` otherwise)
- `GET /api/images/{filename}` → ImageResponse (one image). For admin sessions this and `/random` also carry
  `delivery` (PUB-110): `{platform: {status, token}}` for each enabled platform with a publish record, status
  `published`, `failed`, `unconfirmed` or `busy`. `token` is set only when `unconfirmed`. `delivery` is `null` for
  other viewers, without a database, and when the lookup fails or takes longer than 2 seconds
- `GET /api/images/{filename}/thumbnail` → JPEG thumbnail bytes (fast preview, Feature 018)
- `POST /api/images/{filename}/analyze` → AnalysisResponse (run AI analysis). #147: `platform_captions` carries one caption per enabled platform and is the field to read. The legacy scalar `caption` is now **the email caption when email is enabled** (it was the first platform's), so a machine client that reads `caption` for Telegram gets a text trimmed to email's 240-character limit — read `platform_captions["telegram"]` instead. After a publish, both fields serve what that run submitted (`caption_submitted` in the sidecar) in preference to the AI's `caption_generated`. `503` when the AI service is unavailable and no stored caption can be served; with `FEATURE_ANALYZE_CAPTION=false` the answer stays `200` with empty captions (PUB-110). `broken_rules` (PUB-139): `{platform: rule name}` when no draft passed every caption rule, for each returned caption that broke one; otherwise `null`, also on a cached answer
- `POST /api/images/{filename}/publish` → PublishResponse (publish to platforms); `409` when a publish or another operation on the same image, or on an image with the same stem, is already running in this process (PUB-107), or (no `DATABASE_URL`) when the image is already in the posted set (#139); `400` when `captions` does not cover exactly the enabled platforms (#147 — enforced in `WebImageService.publish_image`, not only in the route, so every caller gets the same refusal). See "Publish answers" below
- `POST /api/images/{filename}/delivery` → the new `delivery` map (PUB-110, admin only). Body
  `{"platform", "choice": "arrived" | "send_again", "token"}`: records what the operator found for an `unconfirmed`
  platform. `arrived` makes the record `published`, `send_again` makes it `failed` so that the next publish sends it.
  Sends and archives nothing. `409` with the reason when the platform is not waiting for a check, the image or the
  delivery changed since the token was issued, `send_again` comes within 5 minutes of the outcome, there is no
  database, or another operation holds the image; `403` with `FEATURE_PUBLISH=false`
- `POST /api/images/{filename}/keep` → CurationResponse (move to keep folder; a taken name gets a number)
- `POST /api/images/{filename}/remove` → CurationResponse (move to remove folder; a taken name gets a number)
- `POST /api/images/{filename}/delete` → CurationResponse (delete the caption file, then the image)
  Keep, remove and delete answer `409` "Publish already in progress" when a publish, an upload or another
  operation holds the image or its stem. Nothing is written (PUB-107)
- `GET /api/config/features` → dict (high-level feature flags; `storage_provider` is always `managed`)
- `GET /api/config/publishers` → dict[str, bool] (platform enablement state; keys `telegram`, `email` — PUB-089 dropped `instagram`)
- `GET /api/admin/status` → AdminStatusResponse (admin session status)
- `POST /api/admin/logout` → AdminStatusResponse (admin logout)
- `GET /auth/login` → Auth0 OIDC redirect, `GET /auth/callback` → mints the admin cookie (the only way to obtain one, #137)
- `GET /health/live` → {"status": "ok"} (liveness)
- `GET /health/ready` → {"status": "ok"} (readiness; may check orchestrator connectivity when configured)
- `GET /health` → {"status": "ok"} (legacy/compat)

Publish answers (PUB-110):
- `results` leaves out a platform that was published earlier and is switched off now.
- `any_success`: at least one of them has the post. `partial`: another one does not. `archived`: the image was moved.
- `results[platform]`: `success`, `post_id`, `error`, `status` and `retryable`. Only a `failed` platform can be
  retryable, meaning that the next publish sends it.

  | `status` | Meaning | `success` |
  |---|---|---|
  | `published` | Sent by this request | true |
  | `already_published` | Sent earlier, nothing sent now | true |
  | `failed` | Certainly not delivered. Not retryable when the outcome could not be recorded, or when there is no database and another platform has, or may have, the post | false |
  | `unconfirmed` | May have been delivered; check the platform | false |
  | `busy` | Another run holds it or is sending it | false |
  | `not_sent` | Debug mode, nothing was sent | true |
- `error`: `publish_store_unavailable`, `no_platform_enabled` or `debug_mode` when nothing was sent, else `null`.
- `delivery`: as in ImageResponse, for an image that is still in the folder.
- `platforms` in the request may be left out or `null`; any list that is not exactly the enabled set gets `400`.
- `finish_only: true` only archives an image that every platform already has. When anything would still have to be
  sent, without a database, or in debug mode, the answer is `409` and nothing is claimed, generated or sent.

Status codes of the image routes (PUB-110) follow the type of the error, never its message:
- `404` "Image not found": the image or its stored object is missing, also when it left the folder since the last listing.
- `502`: the AI service gave no usable answer.
- `503`: the AI service is unavailable or ran into the time limit, or storage, a credential or the orchestrator failed.
- `500`: anything else.
- Every `502`, `503` and `500` is logged once at ERROR with the traceback. The answer has a fixed text and the
  correlation ID, never the text of the error.

The image listing is cached for 30 seconds by default. Publish, keep, remove, delete and library writes clear it, and
a listing that started before such a change is used once but not cached.

Admin Library API (PUB-031):

Common answers (PUB-107):
- `409` carries the header `X-Conflict-Reason`: `exists` (the filename is taken), `shared_name` (another image or a
  caption file has the same stem) or `busy` (another operation on this image or stem is in progress; retry later).
  Nothing is written.
- `503` on any storage fault. The answer never contains the storage error. Retry the request.

- `GET /api/library/objects` → LibraryListResponse (paginated object list; query params: prefix, cursor, limit)
- `POST /api/library/upload` → LibraryUploadResponse (multipart upload; MIME allowlist, 20 MB limit, rate limited).
  Query param `overwrite` (bool, default false). 415 when the name's suffix is not `.jpg`/`.jpeg`/`.png`
  — checked before the image decode, so JPEG bytes cannot be written under a sidecar `.txt` name;
  409 `exists` when the name already exists and `overwrite` is not set (PUB-048 AC8/AC9);
  409 `shared_name` when another image has the same stem, also with `overwrite`; 409 `busy` (PUB-107);
  503 when storage cannot say whether the name exists and `overwrite` is not set — nothing is written, retry (PUB-063)
- `DELETE /api/library/objects/{filename}` → LibraryDeleteResponse (delete image + sidecar). 404 unless the
  name has an image suffix **and** is in the root listing — a raw sidecar key cannot be deleted (PUB-048 AC10).
  The caption file is deleted first. It stays, with `sidecar_deleted: false`, when another image has the same stem.
  When its delete fails, the answer is 503 and the image stays. 409 `busy` (PUB-107)
- `POST /api/library/objects/{filename}/move` → LibraryMoveResponse (move to keep/remove/archive/root).
  Body field `source_folder` (same four values, default `root`) selects the source prefix; the sidecar follows it.
  400 when the resolved source and target keys are equal, 409 `exists` when the destination name already exists
  (no overwrite flag — delete the destination first), 404 when a non-root source object is missing or is not
  an image key, 503 when storage cannot say whether the destination name exists (PUB-063).
  409 `shared_name` when the destination holds an image or a caption file with the same stem; 409 `busy` (PUB-107).
  Every 400, 404 and 409 comes before any copy or delete (PUB-048 AC6/AC7/AC11).
  A 503 can follow a partial move: before the first source delete the copies are removed again; after it nothing
  is removed, so both folders can hold the image. Then keep the destination copy, which is complete, and
  remove the source copy, whose caption may be gone

## 4. Execution Model
- Async entrypoint; wrap blocking SDK methods with `asyncio.to_thread`.
- Parallel publishing, one task per platform; one platform's failure or timeout does not stop the others.
- Retries (tenacity) for transient failures; per‑service backoff.
- Rate limiting per external API.

## 5. Data Flow (Sequence)
1) Orchestrator selects candidate image (no duplicate hash, meets filters), preferring the storage content hash (ETag) for de‑duplication and falling back to local SHA256 when needed.
2) Storage returns tmp link or bytes.
3) Vision analysis extracts description, tags, mood, safety.
4) Caption generator writes three drafts of platform‑aware copy; the rule gate keeps one (PUB-105).
5) Publishers run in parallel on per-platform copies re-encoded without embedded metadata (oriented, ICC profile kept, capped at `resize_width_px`); a platform whose copy fails to render is skipped and recorded failed. Each send ends as published, failed (certainly not delivered) or unknown (possibly delivered); only failed is retried automatically (PUB-109). With a publish store, the platform's `pv2_publish_record` row goes from `leased` to `unknown` before the publisher is called and to the outcome after it, so a run that dies while sending never leads to a second send; automatic selection passes over images held back by `unknown` and images `published` on every enabled platform; with nothing left the run ends as `nothing_left_to_publish` (PUB-054).
6) Update posted state. Orchestrated mode requires a database and keeps it only in `pv2_publish_record`: it never touches the state file, and without a publish store it sends nothing (PUB-054). Standalone mode also updates the state file (with a publish store: when every platform succeeded; without: when any platform has the post or may have it) with SHA256 and, when available, the storage content hash (kept in `posted.json` under the historical key `dropbox_content_hashes`); if every platform succeeded and not debug → archive; cleanup temp; log metrics.

### Feature Toggle Integration (v2.5+)
- `FEATURE_ANALYZE_CAPTION=false` → orchestrator skips steps 3–4; preview + web return cached sidecar data when available and log `feature_analyze_caption_skipped`.
- `FEATURE_PUBLISH=false` → orchestrator skips step 5 entirely (no publisher invocations, no archive). Web `/publish` returns 403 when toggle is off.
- Toggles are read once during config load and are exposed via `ApplicationConfig.features` for all layers (CLI, workflow, web). Storage remains always-on.

## 6. Deployment
- Local or server with **uv** + Python 3.12
- Cron/systemd/CI scheduler for recurring jobs
- Optional containerization; secrets via env
- Heroku: `WEB_TRUST_FORWARDED_FOR=true` is required (CSRF and the Auth0 callback read the scheme from `X-Forwarded-Proto`); `FORWARDED_ALLOW_IPS` is not used and the `Procfile` does not trust all proxies. See [CONFIGURATION §10.2](../05_Configuration/CONFIGURATION.md) (#129)

## 7. Observability
- Structured logging with correlation IDs and redaction: `utils/logging.py` writes one JSON object per line
- Request ID: `web/middleware_request_log.py` (outermost) takes a safe `X-Request-ID` or makes a UUID, returns it as `X-Correlation-ID`, and every line, the workflow, worker threads and orchestrator calls carry it. The plain 500 of an unhandled error has no such header; its log lines do carry the ID. A CLI run makes its own; background tasks that outlive a request (catalog sync, usage and storage-ops meters) carry none
- One `http_request` line per request (`method`, `route` template, `status`, `duration_ms`), except successful health checks; it replaces uvicorn's access line
- Success/failure counters per platform
- Timing for analysis, captioning, publishing and the storage listing (`dropbox_list_images_ms`, a historical field name)
- Static config load warnings (missing/corrupt YAML files)

## 8. Configuration Architecture

### Three-Layer Model

```
┌─────────────────────────────────────────────┐
│ SECRETS (.env only)                         │
│ - R2_SECRET_ACCESS_KEY, OPENAI_API_KEY, etc.│
│ - Never in repo, env-only                   │
└─────────────────────────────────────────────┘
            ↓
┌─────────────────────────────────────────────┐
│ DYNAMIC (environment or orchestrator)       │
│ - Feature flags: FEATURE_ANALYZE_CAPTION    │
│ - Platform enablement: PUBLISHERS           │
│ - Folders: STORAGE_PATHS                    │
└─────────────────────────────────────────────┘
            ↓
┌─────────────────────────────────────────────┐
│ STATIC (YAML files, versioned)              │
│ - AI prompts: ai_prompts.yaml               │
│ - Platform limits: platform_limits.yaml     │
│ - Service limits: service_limits.yaml       │
│ - Preview text: preview_text.yaml           │
│ - Web UI text: web_ui_text.en.yaml          │
└─────────────────────────────────────────────┘
            ↓
┌─────────────────────────────────────────────┐
│ ApplicationConfig (Pydantic)                │
│ - Validated, typed, immutable               │
│ - Single source of truth at runtime         │
└─────────────────────────────────────────────┘
```

### Static Config Loader

- **Location**: `publisher_v2/config/static_loader.py`
- **Load Time**: Once at process startup (cached via `@lru_cache`)
- **Fallback**: Graceful degradation to in-code defaults if files missing/corrupt
- **Override**: `PV2_STATIC_CONFIG_DIR` env var for per-environment customization
- **Performance**: ~1-2ms startup overhead, zero runtime cost

### Benefits

1. **Safety**: Secrets never accidentally committed (layer separation)
2. **Flexibility**: AI prompts tunable without code changes
3. **Internationalization**: UI text externalized for multi-language support
4. **Testability**: Static config can be mocked/overridden per test
5. **Observability**: Config load warnings logged but don't crash app

---

## See Also

- [Configuration Documentation](../05_Configuration/CONFIGURATION.md)
- [Feature 012: Central Config & i18n](../08_Epics/004_deployment_ops_modernization/012_central_config_i18n_text/012_feature.md)
- [System Design](./SYSTEM_DESIGN.md)
- [Image Catalog Reference](../02_Specifications/IMAGE_CATALOG_REFERENCE.md)
