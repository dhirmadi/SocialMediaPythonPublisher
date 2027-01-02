# Changelog

All notable changes to the Social Media Python Publisher project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed - PUB-124: The Contributor and Security Documents Match the Code (2027-01-02)
- **Contributing:** `CONTRIBUTING.md` is short and correct: license GPL-3.0-or-later (it said MIT), working links, the real tools and the 85% coverage gate
- **Security policy:** reports go through GitHub's private form; only the newest state of `main` is supported; no promised response times
- **Agent files:** they no longer teach INI configuration or the old admin model; Auth0 is the only admin login
- **Removed:** `.github/DOCUMENTATION_GUIDE.md`, which described folders that do not exist
- **Tests:** `test_docs_consistency.py` fails on a broken link, a wrong license or a removed feature in these documents

### Added - PUB-139: The Judge Names the Rule a Caption Breaks (v101, 2027-01-02)
- **Log:** `caption_judge_scored` holds the broken rule and `caption_candidates_selected` a count per rule (`rejected_rules`), from a fixed list of names; no caption text or reason is logged
- **Analyze:** the answer has `broken_rules` when no draft passed every rule, and the page names the platform and the rule in the activity line
- **Judge:** the scoring rules are unchanged, but the new request text makes it slightly stricter: 13 to 14 rejections per 48 captions against 11 to 12

### Changed - PUB-058: One Analyze, Caption and Sidecar Step (v99 and v100, 2027-01-01 and 2027-01-02)
- **Shared step:** publish runs and web Analyze both use `AiStage` in `core/ai_stage.py`; before, each had its own copy
- **Regenerate:** keeps the captions stored with the image when no new caption is usable; before, they were lost
- **Removed:** the similarity gate that wrote a caption again when it was close to an earlier one, the single-platform caption and SD call, and other code that never ran. Similarity is still logged
- **Settings without effect:** `sd_caption_single_call_enabled`, `sd_caption_model`, `sd_caption_system_prompt` and `sd_caption_role_prompt` are still accepted
- **Tests:** the order of log events and client calls of both paths is recorded

### Fixed - PUB-120: The Admin Page Keeps Every Action on Its Own Photo (v94 and v98, 2026-12-28 and 2027-01-01)
- **One image request at a time:** while Analyze, Publish or another action runs, the page does not move to another photo, so a caption cannot land on the wrong one
- **Search:** the newest library search wins; a late answer to an older one is ignored
- **Bulk delete:** more than 20 photos are deleted at a pace the server allows; a name that is moved, deleted or uploaded meanwhile leaves the queue
- **Review mode:** the position moves only when a photo has loaded
- **Removed:** the voice profile panel, which was never shown; its endpoints are unchanged

### Changed - Dependencies: FastAPI 0.170 and Telegram 22.8 (v96 and v97, 2026-12-31 and 2027-01-01)
- **Upgrades:** `python-telegram-bot` 22.8, `fastapi` 0.170.9, `starlette` 1.11.2, `uvicorn` 0.58.0, `authlib` 1.10.0, `boto3` 1.45.11; `httpx` goes back to 0.28.1, the newest version that the Telegram library accepts
- **`HEAD` requests:** answered with the status of `GET` instead of 405, and with the right tenant; `/auth/callback` and routes that change something still answer 405
- **CI:** the TruffleHog version matches its action again, and a test compares the two

### Changed - PUB-054: The Publish Record Is Reliable per Tenant (v95, 2026-12-31)
- **Database required:** in orchestrated mode the web app and the CLI refuse to start without `DATABASE_URL`; the posted-state file is no longer used there
- **Nothing left:** automatic runs pass over images that every platform already has; when none remains the outcome is `nothing_left_to_publish` and the CLI exits with 3
- **Publish date:** finishing an image without sending anything no longer changes its publish date in the catalog

### Changed - PUB-110: Publish Responses Tell What Happened (v93, 2026-12-27)
- **Publish answer:** new fields `partial`, `error` and `delivery`, and `status` and `retryable` per platform; the page stays on the image after a partial publish
- **Unconfirmed deliveries:** an admin answers "It arrived" or "Send again" on the page (`POST /api/images/{filename}/delivery`)
- **`platforms` in the request:** a list that is not exactly the enabled set gets 400; before, it was ignored
- **Status codes:** follow the type of the error: 404, 502, 503 or 500

### Fixed - PUB-109: No Second Post After an Unclear Delivery (v92, 2026-12-27)
- **Outcomes:** every send ends as published, failed or unknown, and the record is marked before the send; only a certain failure is sent again automatically
- **Archiving:** an image is archived only when every enabled platform has the post
- **Telegram:** one client per publish, with its own timeouts in `service_limits.yaml`

### Changed - PUB-126: A Test Suite That Cannot Pass Silently (2026-12-27)
- **Guards:** a test fails when it uses the network, raises an unlisted warning or runs longer than 60 seconds; branch coverage counts
- Tests only; nothing to deploy

### Fixed - PUB-107: Managed Storage Never Overwrites or Half-Moves an Image (v91, 2026-12-27)
- **Keep, remove and archive:** a taken name gets a number (`image-2.jpg`) instead of being overwritten
- **Order:** every copy comes before the first delete, and a repeated move reuses the copy it left
- **Shared captions:** a caption file that another image with the same stem uses stays
- **Conflicts:** a second action on the same image gets 409; library answers carry `X-Conflict-Reason`

### Removed - PUB-056: Dropbox Backend (v90 and v91, 2026-12-25 and 2026-12-27)
- **Breaking:** managed storage is the only backend. `STORAGE_PROVIDER` may be unset or `managed`; any other value stops startup. The migration tool is last available at `a7c06cd`
- **Storage calls:** one helper with one retry layer of three attempts; every storage error becomes `StorageError`
- **Kept:** the field names `dropbox_file_id`, `dropbox_rev` and `dropbox_content_hashes`, so that old sidecars and state still load

### Fixed - PUB-137: List Replies Stored as Plain Text (v89, 2026-12-24)
- **Sidecar:** a vision reply that is a list for a text field, such as `color_palette`, is stored as text, and lists already on disk are read without a warning

### Fixed - PUB-063 and PUB-136: Safe and Clear Uploads (v88, 2026-12-24)
- **Upload and move:** answer 503 and write nothing when storage cannot confirm whether the name exists; before, a storage fault could overwrite an image
- **Upload queue:** each failed row shows its reason; a photo that already exists has no Retry button

### Changed - PUB-079 and CI: Dependabot Scope and Nightly Eval (2026-12-22)
- **Dependabot:** leaves the archived V1 tree alone; the `pip` entry is gone, `uv` covers the project
- **Nightly caption eval:** only reports, and opens one issue after two failures of the same kind in a row
- No application code; nothing to deploy

### Changed - PUB-123: JSON Log Lines and One ID per Request
- **Log format:** every line the app writes after startup is one JSON object (`timestamp`, `level`, `logger`, `message`, the event's fields, `correlation_id`, `traceback`). Anything that parses the old `time - name - LEVEL - {json}` layout needs adjusting
- **Request ID:** taken from a safe `X-Request-ID` or generated, returned in `X-Correlation-ID`, and carried into the workflow, caption history and orchestrator calls
- **Request line:** one `http_request` line per request (method, route template, status, duration) replaces uvicorn's access line; successful health checks are not logged
- **Errors and logins:** unexpected errors carry a traceback without exception text; login events show the email address masked
- **Dependency:** `fastapi>=0.165.0`

### Changed - PUB-116: Validate AI Output and AI Settings Before They Are Used
- **Captions per platform:** missing, empty and non-text captions are rejected for that platform only; it is reported as `no valid caption`, nothing is sent there and the image is not archived
- **Links:** on publishes without an operator-supplied caption, a caption with a URL, domain, email address or @mention that is not in the tenant's configured text is not published
- **Vision fallback:** runs only when the model's reply is unusable, not after a failed request; `vision_fallback_enabled` accepts text booleans
- **Usage:** tokens of unusable replies are metered, and every caption attempt takes a rate-limiter slot

### Fixed - Email Attachments Keep the Original Filename (#420)
- **Attachment name:** the image attached to an email has the original file's name; the extension follows the format that is sent

### Security - PUB-111: Strip Location and Device Metadata From Everything That Leaves the System
- **Publish copies:** every platform gets a re-encoded, upright copy without EXIF, XMP, IPTC or text chunks (ICC profile kept); if that fails, the platform is reported failed and the source file is not sent
- **Original link:** `temp_url` is returned to admin sessions only and is `null` otherwise; the Full Size button is hidden without it
- **Thumbnails:** upright, and rendered for every PNG mode
- **Upload:** images above the pixel limit get 415

### Security - PUB-114: Revocation Takes Effect Within a Stated Bound
- **Runtime config:** a 404 or "not bound" answer drops the cached entry; an expired entry is served only while the orchestrator is unreachable, for at most 3600 s
- **Admin session:** counts as admin only while its email address is on the current allowlist
- **Caption history:** retention keeps its minimum per platform
- **CLI:** `--tenant` selects the tenant; with a database that holds other tenants' rows it is required (exit code 2)

### Security - PUB-115: Web Request Hardening: Authenticate Before Parsing, Bound Every Body
- **Auth before body:** publish, voice-profile and library move run their auth checks (unchanged order and status codes) before the JSON body is read, so anonymous invalid JSON gets 401/403 instead of 422
- **Body cap:** request bodies are capped at 1 MiB (upload keeps its own limit), by declared `Content-Length` and while streaming; oversize bodies get 413 before auth, CSRF and tenant lookup
- **Headers:** `Permissions-Policy` on every response; `Cache-Control: no-store` on `/api/` responses that set none (thumbnails keep their cache headers)
- **Orchestrator URL:** `ORCHESTRATOR_BASE_URL` must be https (http only on localhost, 127.0.0.1, ::1)
- **Login callback:** provider error codes pass through only from a fixed list; the page shows fixed messages, never the raw `auth_error` value
- **Field limits:** length limits on publish, voice-profile and move request fields (422)

### Security - PUB-112: Verify the SMTP Server's Certificate
- **Verified TLS:** every SMTP connection uses `ssl.create_default_context()`, so the certificate and host name are checked before login
- **Ports:** port 465 uses implicit TLS; other ports require STARTTLS; `use_tls=false` on a port other than 465 is refused before connecting

### Fixed - PUB-108: A Credential Failure Must Not Silently Drop a Platform
- **Platform stays enabled:** a failed or missing credential no longer turns the platform off on the cached tenant service; the platform is reported as a failed result, the image is not archived, and the next publish retries resolution
- **Debug runs:** an unavailable platform is reported as failed instead of sent

### Security - PUB-113: Secrets Never Reach the Logs
- **One formatter:** root, uvicorn and fallback log handlers are wrapped in `RedactingFormatter`. Tracebacks list frames and exception class names only; exception arguments, notes and embedded reprs never reach the line; pattern masking runs on the whole formatted line; a formatting failure writes a fixed `log format error: <Class>` line instead of raising
- **Access lines:** uvicorn access lines drop the query string, so login callback parameters are no longer logged
- **Process hooks:** warnings and uncaught exceptions (main thread and threads) go through logging; third-party client loggers are pinned to WARNING
- **Config models:** every config and credential model hides its input in validation errors
- **Call sites:** publisher failure logs and the CLI completion log carry class descriptions and outcomes only; the log-call guard test also scans `scripts/` and nested handler scopes

### Security - PUB-135: Log the Exception Class, Never Its Text
- **`describe_error`:** failure logs record `<Class>[ status=<int>][ code=<str>]` of the root cause instead of the exception message, which could quote provider response bodies
- **Guard:** an AST test fails when a log call inside an `except` block passes exception text instead of `describe_error`

### Changed - PUB-081: Publish Reuses the Sidecar Analysis When Every Caption Is Supplied
- **Reuse:** a real publish where the operator supplied every caption (or a legacy single `caption_override`) reads the sidecar once before the AI stage. When its metadata holds a non-empty `tags` list and no `sha256` or the run's own hash, publish reuses that analysis and makes no OpenAI call; the skip reason is `analysis reused from sidecar`
- **Fallback:** a missing, stale or tagless sidecar runs vision as before; a failed read does too and logs `analysis_reuse_failed` (WARNING, correlation id only)
- **One read:** the text read is handed to the override sidecar update, so the sidecar is still downloaded once. Preview, dry-publish and debug are unchanged
- Needs `extended_metadata_enabled` on the tenant so sidecars carry tags (turned on for fetlife 2026-12-21). Deployed as v78. Closes #250

### Changed - PUB-134: The Nightly Caption Eval Measures What Production Writes
- **Platforms:** the nightly captions only platforms with their own entry in the caption registry (`email`, `telegram`); the removed Instagram style is no longer scored
- **Provenance:** every snapshot records `caption_model` and `vision_model`, and the report carries a `Models:` line
- **Failure line:** a failed run names the upstream error class, HTTP status and OpenAI error code (`cause=… status=… code=…`) under strict allow-list rules; the upstream message stays withheld
- **Workflow:** the report artifact is uploaded on every run that was not cancelled, not only on failures
- **Baseline:** bars re-derived from twenty live `gpt-6-luna` runs on `main` at `8d1ba34`; `closing_question_share` stays fixed at 0.5. The fixtures README compares old and new bars like for like: six loosened, two tightened
- No production code changed; nothing to deploy

### Added - PUB-133: Flow-Aware Image Pick
- **Pick:** the daily image follows a flow: a few days in one location, intensity changing gradually. The pure ranker `services/flow_pick.py` orders candidates by location run, five tiers (target location, other location, `other`/null, near-duplicate, uncatalogued) and a soft score. Nothing is stored; the flow follows from the publish history
- **History:** migration 008 adds `pv2_image_catalog.last_published_at`, keyed by SHA-256. It is written after a publish where any platform succeeded (not preview, debug or dry-publish), before the archive; a failed write logs `flow_pick_history_write_failed` and never fails the publish
- **Where it applies:** web publish mode (`/api/images/random`, only when `publish_enabled`) and the workflow's automatic pick on managed storage; `select_filename` is unchanged. Any missing prerequisite falls back to random order with a logged reason
- **Backfill:** `python -m publisher_v2.tools.catalog backfill-history --host <host> [--dry-run]` fills history from `pv2_publish_record`; every writing catalog sync runs it as its last step
- **Visibility:** one `flow_pick` INFO line per automatic pick (no filename or URL); preview prints the pick reason
- **Setting:** `FLOW_PICK_DISABLED=1` turns it off
- Deployed as v74; backfill updated 58 records

### Fixed - PUB-132: An Unusable Vision Reply Fails Instead of Passing as an Empty Analysis
- **Guard:** a vision reply that is a refusal, content-filtered, cut off by length, empty, missing its description or not JSON raises `VisionReplyError` (an `AIServiceError` with a `category`); the existing fallback pass retries once at the fallback size
- **Outcome:** if the retry also fails, web Analyze returns an error and writes nothing, and publish posts nothing unless the operator supplied a caption for every target, in which case those captions go out without alt text or tags
- **Metering:** tokens of failed vision calls are still metered, combined across the fallback
- Closes #388

### Added - PUB-131: Image Catalog (v72, 2026-12-17)
- **Catalog:** `pv2_image_catalog` (migration 007) holds one vision analysis, closed labels and image features per image; `tools/catalog.py` fills it
- **Kept current:** Analyze, publish, keep, remove, move, delete and uploads update it; a failed catalog write never fails the action
- **Not built:** the batch phase, which was not needed after the backfill of 2,424 images

### Changed - PUB-130: Emailed Images Capped at 2048 px Wide
- **Email variant:** the email publisher gets a downsized variant like Telegram does, capped at 2048 px wide after EXIF orientation; aspect ratio and source format are kept, and an image already within the limit is sent unchanged
- **Config:** `resize_width_px` for `email` in `platform_limits.yaml` and in the `PlatformLimitsConfig.email` default
- Stored originals keep full resolution. Deployed as v71

### Changed - PUB-129: `gpt-6-luna` Is the Built-In Default Model
- **Defaults:** with no model configured, vision and captions both run on `gpt-6-luna`, replacing the retiring OpenAI models
- **One source:** each default is written once in `config/schema.py`; the loader and the benchmark script read it from there
- **Docs:** no shipped doc or example recommends a retiring model; operators can read in one place what changed and how to keep a model of their own choosing
- Deployed as v75

### Added - PUB-105: Several Caption Drafts, One That Breaks No Rule
- **Setting:** `service_limits.ai.caption_candidates` (default 1, range 1–5; the shipped YAML sets 3)
- **Rule gate:** with more than one draft, a draft is rejected when a caption is empty, invites the viewer's fantasies, or the PUB-103 judge scores it 1; the draft least similar to recent captions is kept. The judge never ranks passing drafts, and a judge failure never loses a caption
- **Rate limit:** the AI default rises from 20 to 120 calls per minute so web Analyze stays inside the request limit; `AI_RATE_PER_MINUTE` still overrides it
- **Usage and logging:** judge calls are metered; selection logs counts only
- Deployed as v64

### Changed - PUB-104: The Vision Analysis Describes the Person First
- **Vision prompt:** asks what the person does, their expression and gaze, where they are relative to the camera, and for named ties and props
- **Caption rules:** open on the person, never on a prop or restraint, and give a prop one specific clause
- **Defaults:** `vision_detail` is now `high` and `vision_max_dimension` 2048 (about 4,500 vision tokens per image instead of about 1,500); explicit values still win
- Deployed as v62 (prompts) and v63 (defaults)

### Added - PUB-103: LLM Caption Judge
- **Judge:** `CaptionJudge` scores a caption 1–5 against the tenant persona; persona-rule breaks score 1
- **Harness:** `scripts/caption_eval.py --calibrate` compares the judge with owner scores, `--judge` scores rolling run directories
- First deployed with v64, where PUB-105 is its first production caller

### Added - PUB-102: Captions Measured the Way Production Writes Them
- **Harness:** `scripts/caption_eval.py --rolling` runs production-shaped passes with a tenant file kept outside git; `--score` compares run directories offline
- **Metrics:** top content word, repeated and shared endings, photographer handling and viewer fantasy shares (report only, no CI gate)
- Deployed as v61

### Added - PUB-101: Voice Examples Learned From the Captions the Owner Rewrote
- **Caption prompt:** when voice matching is on, up to two of an image's voice examples are captions the owner edited before publishing (`published_edited` drafts), picked per image from the ten newest; the rest still come from `content.voice_profile`
- **Never learned:** drafts published unedited (the model's own text), captions still in the prompt's recent history (compared with hashtags and whitespace normalized), and edits longer than a quarter of the voice token budget
- **Logging:** `voice_examples_learned` with `count` only; the fetch only reads and never fails caption generation
- Deployed as v60

### Added - PUB-100: Every Caption Draft Kept With Its Outcome
- **Database:** migration 006 creates `pv2_caption_draft`, one row per platform per generated draft
- **Outcomes:** a new draft supersedes open ones; publish closes drafts as `published_unedited` or `published_edited`, remove as `removed`, delete as `deleted`; a failed platform stays open
- **Metric:** `CaptionDraftStore.outcome_summary(tenant, since)` returns counts and the unedited-publish rate
- **Unchanged:** preview, dry publish and `content.debug` store nothing; store failures are logged without caption text and never fail the action; no backfill
- Deployed as v59

### Changed - PUB-099: Captions Stop Repeating the Same Words and Closers
- **Caption prompt:** shows the last words of recent captions, the content words several recent captions share (not this photo's own), and recurring closing moves, each as something to avoid; same-call platforms get different focus details from the photo
- **Measured:** live rolling sim top-word share 0.60 → 0.43; same-photo shared endings 0
- Deployed as v58

### Fixed - PUB-098: A Caption Is Recorded as Edited Only When the Operator Changed It
- **Caption history:** an override publish stores `caption_source` per platform: `ai_generated` when the submitted text equals (after `strip()`) the sidecar's `caption_generated[platform]`, `manual_override` when it differs or cannot be compared. The web UI sends the displayed caption back on every publish, so before this every publish was recorded as `manual_override`
- **Sidecar:** `caption_edited` is `False` when every submitted platform is unedited, `True` otherwise; `caption_submitted`, `caption` and `caption_updated_at` are written as before
- **Unchanged:** non-override publishes, and the single sidecar read per override publish
- **Not backfilled:** rows and sidecars written before v57 keep the old label
- Deployed as v57

### Changed - PUB-097: Orchestrator Lookup Skipped for Unrouted Paths
- **Tenant middleware:** the runtime config is resolved through the orchestrator only when a route matches both path and method (the app's own route table, no allowlist). Scanner paths such as `/.env` get the router's 404 and wrong methods its 405 without an orchestrator call, so bot traffic no longer wakes the orchestrator's Eco dyno (#364)
- **Unchanged:** routed requests, the tenant-not-found 404, the orchestrator-unavailable 503 and `/health*`
- **Visible change:** on an unknown host, unrouted paths answer with the router's 404/405 instead of the tenant 404, and a trailing-slash variant of a real route redirects (307) before the tenant check
- Deployed as v55

### Changed - PUB-096: Caption Prompt Carries the Whole Photo and the Whole Persona
- **Photo prose:** the caption prompt's `Photo:` line holds up to 600 characters (was 260), and the description and pose come before the third sensory detail, so the caption call sees what is happening in the frame
- **Persona:** the owner persona is redacted whole, then cut at a sentence or word boundary within 600 characters instead of mid-word (`cut_at_boundary`)
- **Caption rules:** "happening" instead of "happened", the ending leans to plain statements, and a persona or request that sets a sentence count or ending mix takes precedence (#361)
- **Measured on the live caption harness (5 runs each, `gpt-6-luna`):** past-tense email captions 0.35 → 0.11; closing-question and machine-tell shares unchanged. Deployed as v55

### Added - PUB-095: Request Shape for Reasoning Models
- **Adapter:** one pure function adapts requests for model ids starting with `gpt-5`, `gpt-6`, `o1`, `o3` or `o4`: `max_tokens` becomes `max_completion_tokens`, `reasoning_effort` is `low` for vision and `none` for captions where the model accepts it, the penalty parameters are dropped, and `temperature` is sent only at effort `none`
- **Headroom:** at effort `low` the token cap gains 2048 tokens for reasoning
- Non-reasoning models keep their request byte for byte. Closes #359

### Changed - PUB-094: Break the Caption Closing Formula
- **Closing nudge:** when a platform's three most recent captions all ended with a question, its prompt block asks for a plain statement instead (`needs_closing_nudge`; skipped when the platform mandates a closing)
- **Observability:** one `caption_closing_nudge` INFO event per caption call lists the nudged platforms, never caption text
- **Eval guard:** the caption eval scores `closing_question_share` as a max metric with a hand-set bar of 0.50 (committed snapshot 0.10)
- **Question test:** `ends_with_question` strips emoji, hashtags and closing quotes/brackets; `?`, `?!` and `!?` endings all count (#357)
- **Still open:** the tenant `role_prompt` that orders a question ending must be edited in the orchestrator; the nudge is only a guard

### Changed - PUB-093: Web Worker Thread Pool Sized for Storage I/O
- **Thread pool:** the web app's default `asyncio.to_thread` pool is now a `pv2-io` pool of `WEB_IO_THREADS` threads (default 32, range 4–64; was Python's default of 12 on the Eco dyno), installed at startup and logged as `io_executor_installed`
- **Boto pool:** managed storage's S3 connection pool is `max(32, WEB_IO_THREADS)`, so threads never wait on a connection
- **Observability:** `thumbnail_store_hit` logs `thread_wait_ms` and `store_get_ms` for the successful attempt
- **Measured in production (v47, ABBA A/B):** grid thumbnail median 289 ms (was 476 ms at 12 threads), p90 656 ms (was 1063 ms), thread wait 114 ms (was 320 ms), peak memory 136 MB

### Changed - PUB-092: Thumbnails Stored in R2 by Photo Fingerprint
- **Thumbnail store:** managed-storage thumbnails are saved at `<image_folder>/_thumbs/<size>/<etag>.jpg`; a later request costs one small GET instead of downloading and re-rendering the original, and survives restarts
- **Browser caching:** grid and preview thumbnail URLs carry a verified `?v=<etag>`; such responses are `private, max-age=31536000, immutable` with an `ETag`, and a matching `If-None-Match` gets a 304 after the permission check. Unversioned requests and Dropbox keep today's behaviour
- **Config:** `_thumbs` is rejected as a keep, remove or archive folder name; `WEB_THUMBNAIL_MAX_CONCURRENCY` defaults to 6 (was 3)
- **Tooling:** `python -m publisher_v2.tools.backfill_thumbnails --prefix <image_folder> [--dry-run]` pre-builds the store
- **Measured in production (v46):** grid thumbnail max 1.6 s (was 8.0 s), zero renders, peak memory 152 MB (was 203 MB)

### Fixed - PUB-091: Bounded Thumbnail Rendering Memory
- **Memory:** opening the admin grid no longer exhausts the 512 MB dyno: managed-storage thumbnail renders (download + Pillow) are capped process-wide by `WEB_THUMBNAIL_MAX_CONCURRENCY`, cache hits bypass the cap, and JPEGs are decoded at reduced scale (`draft`) before resizing (#345)
- **Observability:** each render logs `queue_wait_ms` and `render_ms`; the boto connection pool is sized to the thread-pool ceiling
- **Docs:** small-dyno memory settings (`WEB_CONCURRENCY=1`, `MALLOC_ARENA_MAX=2`, `log-runtime-metrics`)

### Removed - PUB-089: Instagram Publisher Removed, Pillow Upgraded to 13
- **Instagram removed:** the descoped Instagram publisher, its session store, `instagrapi`, the
  Instagram config surface (`InstagramConfig`, `PlatformsConfig.instagram_enabled`,
  `INSTA_PASSWORD`) and the Instagram slots in the static YAML are gone. Instagram could not run in
  orchestrated mode already (PLT_12)
- **Existing configs keep starting:** an `instagram` entry in `PUBLISHERS` is now skipped with the
  `Unknown publisher type` warning instead of failing on a missing `INSTA_PASSWORD`; an
  orchestrator `instagram` publisher is ignored
- **Endpoint contract change:** `GET /api/config/publishers` returns only `telegram` and `email`;
  the `instagram` key is dropped. The bundled UI and the orchestrator do not call it
- **Database:** migration `005` drops `pv2_instagram_session` (`DROP TABLE IF EXISTS`); its
  downgrade recreates the table as `003` defined it
- **Dependencies:** Pillow 12.3.0 → 13.0.0 (floor `pillow>=13.0.0`), clearing the 42 Pillow
  advisories; `instagrapi`, `pycryptodomex` and `pysocks` leave the lock
- Log redaction of Instagram session shapes stays as defence in depth

### Fixed - PUB-090: Auto-Hide Race in the Enqueue e2e Test
- `test_enqueuing_clears_finished_queue_entries` waits for the dismiss button to be visible before fast-forwarding the auto-hide clock, like its sibling tests, so the e2e job no longer fails intermittently
- Test-only change; nothing to deploy

### Security - PUB-088: Unblocked Dependency Advisories Cleared
- **Upgrades:** authlib, joserfc, certifi, filelock and virtualenv locked at or above their fixing versions; `pyproject.toml` floor raised to `authlib>=1.9.1`
- **Guard:** a test pins the advisory floors in `uv.lock` so a later lock change cannot regress them
- The remaining pillow advisories were cleared by PUB-089

### Added - PUB-087: Database Server TLS Certificate Verification
- **CA:** the Hetzner database CA ships in the slug as `certs/hetzner-sqlca.crt` (public certificate only), guarded by a test
- **Config:** setting `PGSSLMODE=verify-full` and `PGSSLROOTCERT=/app/certs/hetzner-sqlca.crt` makes every connection, web and release-phase migrations alike, refuse a server whose certificate the CA did not sign; documented in `CONFIGURATION.md`, to be set at cutover, not before
- No Python changes

### Changed - Caption Eval: Widen the Live Baseline From Five Runs to Ten
- Caption Eval Nightly was failing its own offline scoring step on about 60% of nights (9 of the
  last 15 as of 2026-10-13), always on a different metric (`tfidf_bigram_cosine`,
  `tells_lexicon_hit_rate`, `word_count_variance`, `two_sentence_emoji_rhythm_share`), with no
  change to the caption generator or prompts to explain it — ordinary `gpt-4o-mini` run-to-run
  variance exceeding the five-run baseline's observed range
- PUB-080's own "Risks" section named this exact failure mode and its fix: "add runs to
  `baseline_runs/` and regenerate; do not widen the margin." Added five more live runs
  (`baseline_runs/run6.json` … `run10.json`) and regenerated `caption_eval_thresholds.json` from
  the worst score across all ten; `snapshot.json` now mirrors the latest run instead of run5. The
  metrics, direction and 10% margin are unchanged
- `test_committed_thresholds_admit_every_recorded_baseline_run` passes against all ten runs; the
  snapshot that failed [run 38343263968](https://github.com/dhirmadi/SocialMediaPythonPublisher/actions/runs/38343263968)
  (`tfidf_bigram_cosine` 0.0054 vs the old 0.0051 bar) now scores cleanly against the new 0.0055 bar

### Fixed - PUB-086: Release Leases Claimed Before a Cancellation
- **Publish leases:** a run cancelled (shutdown, client disconnect) or timed out after a lease row committed now releases it, fenced by its token, instead of leaving the image blocked on that platform until the 600 s lease TTL expired (#315)
- **Cancellation:** the claim finishes under a shield (bounded by `publish_claim_timeout_seconds`), then the cancellation is re-raised; repeated cancels and a claim timeout after a cancel are handled

### Fixed - PUB-085: Gitleaks CI Honesty and Admin-UI Behaviour Coverage
- **CI:** the `pre-commit` job skips `gitleaks` explicitly (it scans only staged changes, so it could never fail in CI); `SECURITY.md` names it a local commit hook and lists the CI secret scanners (#303)
- **Browser tests:** ten Playwright flows pin the admin-UI behaviours that lost their only test in PUB-084 (back-to-grid page, page-size persistence and lock, 429 retry, Escape/ARIA, leave-page guards, no password prompt) (#305)
- **Upload queue:** enqueuing clears finished (done and failed) entries and never drops in-flight uploads; fixed a skipped file when entries were removed mid-run, and auto-hide timers that could empty or hide a later batch

### Fixed - PUB-084: DRY Review Standalone Batch
- **Test isolation:** autouse `XDG_CACHE_HOME` per test; no test touches the developer's real `~/.cache` posted-state
- **Instagram:** dropped the unused `tenant` parameter; one module-level session key; documented single-instance-per-database limit
- **Test fakes:** `FakeOpenAI` with scripted replay replaces eleven hand-rolled OpenAI chains; `make_app_config` replaces per-file config builders; web fakes each defined once; 19 unused conftest fixtures deleted
- **Route-auth matrix:** 15 admin routes × 14 scenarios with real guards; no test patches out `require_auth`/`require_admin`
- **CI tooling:** pre-commit ruff hooks run the `uv.lock`-pinned version; one shared `.github/actions/setup` composite action; one TruffleHog step per event; `make check-secrets` replaces duplicated pipeline steps
- **Browser tests:** `pytest-playwright` e2e suite replaces ~140 `index.html` source-grep tests; covers upload lock, bulk-delete retry, curation actions, logout, analyze and grid delete
- **Dead code:** deleted `heroku_hetzner_clone.py`, four migration scripts, `tools/__main__.py`, `web/sidecar_parser.py` shim; shared `_spawn_if_loop` in meters
- **Caption limits:** `format_caption` truncates with `smart_truncate`; output never exceeds the platform limit; email subject reserves room for `"Private: "`/`"Avatar: "` prefix
- **JS dedup:** `index.html` −140 lines via shared `postImageAction`, `deleteLibraryObject`, `DEFAULT_FEATURES`, and image-list loader
- **Logout fix:** click handler registered once instead of on every `disableButtons()` call (#272)

### Changed - PUB-080: Re-baseline the Caption Eval From Live Output
- The caption-eval snapshot and thresholds now come from live `gpt-4o-mini` output (five nightly
  runs on `main` @ `4e146ad`, 2026-09-27) instead of PUB-049's synthetic bootstrap, so the nightly
  no longer fails its own scoring step on every run
- `scripts/caption_eval.py --generate-thresholds` takes `--snapshot` more than once and sets each
  bar to the worst score across the runs, with the unchanged 10% margin; `--offline` rejects more
  than one snapshot. Bars at the mean would have failed all five baseline runs, because identical
  runs vary far more than 10% (opener share 0.07–0.30)
- The five runs are committed under `publisher_v2/tests/fixtures/captions/baseline_runs/`; a test
  fails if any recorded run crosses the committed bars
- **Verified live 2026-09-27:** post-merge nightly runs were green through scoring; after the repo
  was set to let Actions open PRs, the nightly opened its first snapshot PR (#268)

### Fixed - PUB-066: Unblock Dependabot's Python Updaters
- Removed the stale, hand-written `requirements-dev.txt`: its `-r requirements.txt` line pointed at
  a file deleted by the `uv` migration, and this dangling reference was the confirmed cause of
  Dependabot's `pip` and `uv` updaters both aborting with `Error during file fetching; aborting:
  /requirements.txt not found` (only `github-actions`, which does not scan requirements files,
  succeeded)
- `.github/DEVELOPMENT.md`, `CONTRIBUTING.md` and `SECURITY.md` install/upgrade instructions
  switched from `pip install -r requirements*.txt` to `uv sync` / `uv sync --group dev` / `uv lock
  --upgrade`
- New `publisher_v2/tests/test_requirements_files.py` guards against recurrence: no tracked
  `requirements*.txt` may reference a missing `-r`/`--requirement` target, and no tracked Markdown
  file may instruct installing from an absent one (fenced- and indented-code-aware, mutation-tested)
- **Verified live 2026-09-27:** after #253 forced an immediate Dependabot re-check, `pip` completed
  successfully and `uv` progressed past file fetching to a resolvable dependency conflict
  (`dependency_file_not_resolvable`, tracked separately as PUB-076) — proof the file-fetch abort is
  gone. Eight Python dependency PRs opened within three minutes, restoring the weekly-PR metric
  PUB-055 had claimed but could not deliver for Python packages

### Fixed - PUB-047 and PUB-061: Storage, Metering and Database Waits Are Bounded (2026-09-21)
- **Storage:** transient R2 errors are retried, and a listing no longer pays for nested folders
- **Metering:** usage is sent in the background, so a slow orchestrator does not delay Analyze; one attempt of at most 8 seconds
- **Database:** connection, command and claim time limits; a run that cannot reach the publish records publishes nothing

### Security - PUB-048: Auth and Library Uniformity (2026-09-21)
- **Strict mode:** `WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE=1` holds on every admin route; the CSRF exemption needs a header that verifies; the API docs pages are off
- **Library:** move takes a `source_folder` and refuses a move onto itself; upload refuses an existing name unless `overwrite` is set; delete accepts only listed images

### Security - PUB-065: Dependency Security Upgrades (2026-09-21)
- **Upgrades:** the packages behind 98 known advisories, `authlib` and `cryptography` among them, so that the audit in CI can block

### Changed - PUB-051: Caption Prompt and Register Repair
- Structure-directive rotation replaced by a content-angle pool (`CONTENT_ANGLES`) rotated least-recently-used over a new stored `angle` column (`pv2_caption_history.angle`, additive Alembic migration 004); platforms in one call get distinct angles while the pool allows; the similarity-gate retry never reuses the rejected angle
- Caption prompt slimmed: no closing-pattern line, at most two openings to avoid (emoji/hashtags stripped), analysis rendered as a short prose paragraph without colour palette, tags or aesthetic terms; smart-hashtag platforms get up to five plain-word topics
- Caption call samples at temperature 0.9, `frequency_penalty` 0.3, `presence_penalty` 0.6 and requests platform keys only
- `sd_caption` now comes from the neutral-register vision call (gpt-4o), not the caption completion; `sd_caption_single_call_enabled` and the `sd_caption_*` overrides no longer affect the multi-platform path
- Vision `sensory_detail`/`mood_note` written under an owner-voice section (tenant persona when set) with a senses pool seeded from the image hash; a non-JSON vision reply is retried once before the fallback
- Default caption persona rewritten as a person; `caption.rules` gives a "write X instead of Y" line for every tell in `DEFAULT_TELLS_LEXICON`; each platform style is a speaker-to-audience stance
- Caption history records only platforms that published successfully, with their angle (also for reused and unedited-override captions via the sidecar's new `caption_angles`); a partial-publish retry reuses the sidecar's `caption_generated` and makes no AI calls
- Angle history is read `max(caption_history.window_size, len(CONTENT_ANGLES))` deep so every angle rotates (a 3-deep window cycled through only four of six); caption-text history stays at `window_size`, and web Analyze now uses `window_size` too (was 8)
- The sidecar is written whenever captions were generated, even without an SD prompt (empty line 1, or the earlier SD prompt kept); an override publish no longer moves the social caption into the SD line; web Analyze regenerates when SD prompts are on and the cached SD line is empty, unless the sidecar holds operator captions (then it is a cache hit, as before); a caption-generation rewrite does not carry a legacy social caption on line 1 forward as an SD prompt
- Vision calls (including the JSON retry and fallback) now share the `AIService` rate limiter; `scripts/caption_eval.py --nightly` threads angles across fixtures and reports their distribution
- Security: the sidecar's `sd_caption` line is flattened to one line; analysis-field sanitisation redacts every injection-marker occurrence
- Security: line breaks are treated as spaces before injection-marker redaction
- Caption openers: angles are topic noun phrases, the prompt asks each caption to open differently and not to start with its angle's words, email replies lose any `Subject:` label and line breaks, em dashes are removed, and `caption.rules` gains CRAFT guidance drawn from the owner's style guide (#179). Live harness (5 runs each vs main, after the AC9 follow-up): opener share 0.30 → 0.17, tells rate 0.077 → 0.020, TF-IDF to history 0.0052 → 0.0046
- AC9 follow-up: `caption.rules` asks for present tense, short sentences and no similes, and to open on a physical object in the photo (angle-echo openers banned); smart-hashtag platforms add image hashtags from Topics beyond the seeds

### Added - PUB-050: Owner Voice Corpus in Every Caption Prompt
- `content.voice_profile_tags` (`dict[str, list[str]] | None`): maps a platform name to the subset of `voice_profile` examples preferred for that platform. Plumbed through `ContentConfig`, `OrchestratorContent`, `_build_app_config_v2` and the `CONTENT_SETTINGS` env loader, and added to `REDACT_KEYS` — it carries the same sensitive operator text as `voice_profile`
- `services/ai.py`: new pure `sample_voice_examples(...)` deterministically samples four to six owner examples per image, seeded by the image's content hash (cron) or a hash of the image bytes, else the filename (web), then applies the existing 500-token budget. Replaces the flat `truncate_voice_profile_to_budget(...)` call in `core/workflow.py` and `web/service.py` — the same image now always gets the same examples, different images get different ones, instead of every prompt carrying one identical block
- Tag preference is a **union** across every currently-enabled platform, because one shared prompt covers all of them; a tag whose text is absent from `voice_profile` is ignored rather than raising. A tenant with all three platforms enabled and a generously-tagged corpus will see little preference effect — documented as an accepted limit of the shared-prompt architecture, not a defect
- `GET`/`POST /api/config/voice-profile` now return `persisted: false` and `orchestrator_field: "content.voice_profile"`, and the voice-profile editor says so after a save: the setter is process-local and does not survive a restart
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` §8.1 documents the field, the sampling algorithm, both seed sources and the union semantics
- Backward compatible: a config with `voice_profile` and no `voice_profile_tags` gets uniform seeded sampling with no platform preference

### Added - PUB-049: Caption Evaluation Harness
- `utils/caption_metrics.py`: nine offline caption-diversity metrics (opener/closer 3-gram share, sentence/word-count variance, two-sentence-plus-emoji rhythm share, tells-lexicon hit rate, distinct-1/distinct-2, TF-IDF bigram cosine to history, vision-field content-word overlap) — no new runtime dependency, TF-IDF hand-rolled
- `scripts/caption_eval.py`: `--offline` (zero network calls, scores the committed snapshot against checked-in thresholds, <10s), `--nightly` (regenerates the snapshot through the real publish pipeline and writes the diff/score table to disk), and `--generate-thresholds` (derives `caption_eval_thresholds.json` from a snapshot with a documented margin)
- New `caption-eval` CI job in `.github/workflows/code-quality.yml` fails the build when a metric regresses past its threshold
- New `.github/workflows/caption-eval-nightly.yml` (`schedule`/`workflow_dispatch` only) regenerates the snapshot and opens a PR with the diff, scoring keylessly before opening so a regression fails the run instead of a red PR
- `utils/captions.py`: `_words` promoted to public `words()`, plus shared `word_ngrams()`, so `trigram_jaccard` and the new metrics share one tokenizer
- `scripts/caption_sample.py`: retired the trigram-only "Delta" column and "Mean similarity to the previous image" section in favor of the harness's tells-rate/TF-IDF-cosine deltas
- Demonstrates the metric gap the item exists to close: a constructed six-caption clone set is flagged by the new metrics (tells rate 1.00, TF-IDF cosine 0.0544) while `trigram_jaccard` stays at 0.0323, under its 0.45 gate threshold

### Added - PUB-046: Email Caption Length Control
- Few-shot `examples` and word-count `guidance` added to the email platform prompt (`ai_prompts.yaml`)
- Caption length instructions switched from character counts to word counts for platforms with `max_length <= 300` — LLMs follow word limits far more reliably than character limits
- `max_tokens` ceilings and lower temperature (`0.5`) applied to short-limit caption calls to reduce overshoot
- Two-pass condense fallback: on overshoot, a second API call shortens the caption while preserving tone and the trailing engagement question, before falling back to mechanical `smart_truncate`
- Structured `caption_condensed` / `caption_condense_failed` telemetry events

### Added - PUB-045: R2 Storage Ops Metering
- Thread-safe operation counter in `ManagedStorage` tracks all R2 API calls (list, get, put, delete, copy)
- `StorageOpsMeter` service drains counter and emits `storage_ops_requests` usage events to Orchestrator with idempotent keys (`r2ops:{tenant_id}:{yyyy-mm-dd}:{HH}`)
- Feature-flagged via `FEATURE_STORAGE_OPS_METERING` (default off)
- Counter increments before each boto3 call to capture billable failed requests and retries
- Preview mode (`--preview`) still flushes the counter — R2 operations during preview incur real billable requests (AC-C7)

### Added - PUB-028: Smart Hashtag Generation
- AI-generated, image-specific hashtags embedded in caption prompts when `features.smart_hashtags_enabled` is true (default)
- Vision analysis signals (tags, mood, style, aesthetic_terms) drive hashtag relevance — no additional OpenAI API call
- Seed hashtags from `content.hashtag_string` merged alongside AI-generated tags
- Telegram hashtags disabled (`ai_prompts.yaml` `telegram.hashtags: false`) — Telegram captions no longer include hashtag clutter
- Post-generation cleanup: lowercase, dedup, `#`-prefixed via `normalize_generated_hashtags()`
- Full backward compatibility: `smart_hashtags_enabled=False` produces byte-identical pre-PUB-028 behavior

### Added - PUB-044: Configurable Grid Page Size
- Page-size selector in the grid toolbar with options: 10, 25, 50, 100 (default 25)
- Selection persisted in `localStorage` (`pv2_grid_page_size`), survives page refreshes and sessions
- Pagination controls (prev/next, page numbers, result count) dynamically adapt to selected page size
- Selector disabled during upload/delete queue processing (PUB-042 UI lock integration)

### Fixed - PUB-043: Orchestrator runtime — email publisher type
- Schema v2 `_build_app_config_v2` treats orchestrator publisher `type: "email"` the same as `fetlife` for shared `email_server` / SMTP wiring, so tenants with the canonical orchestrator type get `platforms.email_enabled` and `credentials_refs["smtp"]` ([GitHub #69](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/69))

### Added - PUB-042: Upload Queue — Lock UI During Active Uploads
- Grid controls (close modal, Escape, overlay click, bulk delete, sort/filter, refresh, select toggle) disabled while uploads are processing
- Confirmation dialog when attempting to close the modal during active uploads
- `beforeunload` warning when closing the browser tab during uploads
- Visual status banner ("Uploading — please wait...") in the queue panel
- Controls automatically re-enabled once upload queue finishes; failed-with-retry state does not lock the UI

### Added - PUB-029: Brand Voice Matching
- Bounded voice profile injection (500-token default budget) with explicit delimiters and “style references only” instruction to harden against prompt injection
- Admin-only Web UI editor + API (`GET/POST /api/config/voice-profile`) updates runtime voice profile in-memory (no orchestrator writeback)
- INI fallback supports `[Content] voice_profile` as JSON list; preview reports voice matching status without printing examples

### Added - PUB-026: AI Alt Text Generation
- Vision analysis now includes `alt_text` (≤125 chars, screen-reader style) in the returned `ImageAnalysis`
- `alt_text` is gated downstream via `features.alt_text_enabled` and flows through publisher context + web `AnalysisResponse`
- Sidecar extended metadata includes `alt_text` when present; CLI preview displays it

### Added - PUB-041: Vision Cost Optimization & Richer Caption Inputs
- Default vision path resizes images to 1024px longest side + `detail: "low"` (~93% token cost reduction on typical DSLR inputs)
- Configurable quality-escalation fallback to higher resolution + `detail: "high"` on vision parse failure
- Caption prompts enriched with `lighting`, `composition`, `pose`, `aesthetic_terms`, `color_palette`, `style` from vision analysis (bounded, None-safe)
- 5 new `OpenAIConfig` fields: `vision_max_dimension`, `vision_detail`, `vision_fallback_enabled`, `vision_fallback_max_dimension`, `vision_fallback_detail`
- Full backward compatibility: `vision_max_dimension=0` + `vision_detail="high"` restores pre-PUB-041 behavior
- Structured log events for fallback triggering and fallback result

### Added - PUB-039: AI Caption Feature Flags & Voice Profile
- Three new runtime feature flags from orchestrator: `alt_text_enabled`, `smart_hashtags_enabled`, `voice_matching_enabled`
- `voice_profile` on `ContentConfig` — operator-managed example captions (1–20 strings) for few-shot tone matching
- Orchestrator voice profile **prepends** to YAML-defined examples in caption prompts when `voice_matching_enabled=True`
- Standalone env var support: `FEATURE_ALT_TEXT`, `FEATURE_SMART_HASHTAGS`, `FEATURE_VOICE_MATCHING`
- `voice_profile` redacted in config logging (sensitive user content)

### Added - PUB-040: OpenAI Model Lifecycle Warnings
- `ModelLifecycle` Pydantic model for advisory deprecation metadata from orchestrator
- `vision_model_lifecycle` and `caption_model_lifecycle` fields on `OpenAIConfig`
- Structured log warnings emitted on fresh config fetch when models are deprecated (`info`/`warning`/`critical` severity)
- Graceful degradation for malformed lifecycle payloads (no crash)
- Cache-aware: warnings only on fresh fetch, not on cache hits

### Changed
- FetLife email confirmation (`confirmation_to_sender`) is delivered to **Auth0 admin / login allowlist** addresses when configured (`ADMIN_LOGIN_EMAILS` / orchestrator `auth.allowed_emails`); if none are set, confirmation still goes to the SMTP sender address. Preview output documents the resolved recipient list.

### Added - PUB-035: Caption Context Intelligence
- **Style examples** in `ai_prompts.yaml` — per-platform few-shot voice examples for human-sounding captions
- **Trend guidance** per platform — manually curated instructions on current platform conventions and anti-patterns
- **Caption history sliding context window** — fetches N most recent published captions from sidecars and injects into the AI prompt for anti-repetition and voice consistency
- **`CaptionHistoryConfig`** — configurable `window_size` (default 8) and `max_tokens_budget` (default 1000)
- No vector database needed — uses existing storage infrastructure and prompt engineering

### Added - PUB-038: Grid Toolbar Redesign
- **Two-zone toolbar layout** — Find zone (search + sort + order) on the left, Actions zone (upload + refresh) on the right
- Compact sort order toggle, primary gradient styling for upload, icon-only refresh button
- Responsive layout with clear visual hierarchy and functional grouping
- Result count integrated below the find zone

### Added - PUB-037: Multi-Select & Bulk Delete
- **Multi-select mode** in the image grid — toggle via toolbar button, ctrl/cmd+click or long-press to select multiple thumbnails
- **Bulk delete** with single confirmation dialog, sequential deletion with per-file progress
- Select all on page, selection counter, Escape to exit multi-select
- Gated behind existing `delete_enabled` feature flag

### Added - PUB-036: Upload Queue with Client-Side Rate Limiting
- **Visual upload queue** showing per-file status: queued, uploading, done, failed
- **Sequential processing** with client-side pacing to stay within the server's 10/min rate limit
- **Auto-retry on 429** with backoff instead of permanent failure
- Grid refreshes on completion to show newly uploaded images

### Added - PUB-034: Usage Metering
- **`OrchestratorClient.post_usage()`** method calls `POST /v1/billing/usage` with retry, idempotency key dedup, and proper error handling (422 → `UsageMeteringError`, 403 → `CredentialResolutionError`)
- **`AIUsage` dataclass** returned from all OpenAI API calls (vision analysis + caption generation) carrying `response_id`, `total_tokens`, `prompt_tokens`, `completion_tokens`
- **`UsageMeter` fire-and-forget collaborator** — emits `ai_tokens` metric after each successful AI call; failures are logged but never block the workflow
- **403 disambiguation** on `resolve_credentials` — new `InsufficientBalanceError` subclass distinguishes "out of credits" from "bad service token"
- Standalone mode: no metering calls when no orchestrator is configured

### Added - PUB-025: Platform-Adaptive Captions
- **Per-platform caption generation** — single OpenAI call produces distinct captions tailored to each enabled platform (Telegram, Instagram, Email) instead of one caption formatted N ways
- **`CaptionSpec.for_platforms()`** factory builds platform-specific specs from `ai_prompts.yaml` style registry
- **`generate_multi()` / `generate_multi_with_sd()`** methods on `CaptionGeneratorOpenAI` for multi-platform JSON responses
- **Platform style registry** in `config/static/ai_prompts.yaml` — per-platform style directives, max lengths, and hashtag policies
- **Workflow + web service integration** — `WorkflowOrchestrator.execute()` and `WebImageService.analyze_and_caption()` use multi-caption generation; individual captions passed to each publisher
- Backwards-compatible: `for_config()` preserved, single-caption fallback for generators without multi support

### Added - PUB-033: Unified Image Browser
- **Thumbnail grid view** replaces both the old browse modal and the separate library panel — one unified experience for browsing and managing images
- **Grid ↔ detail view state machine** — click a thumbnail to enter detail view (analyze/publish/keep/remove), "Upload/Select images" button returns to the grid preserving search/sort/page state
- **Two-path data fetching** — managed storage uses `GET /api/library/objects` with full sort/filter/offset; Dropbox uses `GET /api/images/list` with client-side pagination
- **Search, sort, upload, delete** integrated into the grid toolbar (managed storage only), gated by `library_enabled` and `delete_enabled` feature flags
- **`storage_provider` field** added to `GET /api/config/features` response — frontend uses this to branch UI capabilities
- **Old code removed** — `#panel-library` HTML, `showBrowseModal()`, `apiGetRandom()`, `initReviewMode()`, review mode variables, and all library-panel-specific JS functions
- Mobile-responsive grid layout (2 columns on small screens, 3-4 on larger)

### Added - PUB-032: Admin Library — Sorting & Filtering
- **Buffered-window sort/filter** on `GET /api/library/objects` — scan up to `scan_budget` S3 keys (default 5000, configurable via `LIBRARY_SCAN_BUDGET`), filter/sort in memory, paginate with offset/limit
- Sort by `name` (default), `last_modified`, or `size` in `asc`/`desc` order
- Filename substring filter (`q` parameter, case-insensitive, path-traversal-safe)
- Response extended with `total_in_window` (count of matching objects) and `truncated` (true when scan budget reached)
- Offset-based pagination (`offset`/`limit`) for sort/filter path; legacy `cursor`-based pagination preserved for backwards compatibility
- Invalid `sort`/`order` values return 400 with clear JSON error
- **Web UI**: search input (300ms debounce), sort dropdown, order toggle, "Showing X–Y of Z" count, Previous/Next pagination
- Empty state and truncation indicator in UI
- 609 tests passing including dedicated sort/filter test suite

### Added - PUB-031: Managed Storage Migration & Admin Library
- **Migration CLI** (`publisher_v2/tools/migrate_storage.py`) — standalone async tool for copying images + sidecars from Dropbox to managed storage (Cloudflare R2)
- Supports `--dry-run`, `--limit N`, `--resume` (idempotent skip on existing keys), structured JSON progress logging
- Preserves subfolder structure (`archive/`, `keep/`, `remove/`) during migration
- Per-file error handling with summary at exit; no secrets in log output
- **Admin Library API** (`web/routers/library.py`) — 4 endpoints for managed storage file management:
  - `GET /api/library/objects` — paginated object listing with folder filter
  - `POST /api/library/upload` — multipart upload with MIME (`image/jpeg`, `image/png`) and size (20 MB) validation
  - `DELETE /api/library/objects/{filename}` — delete image + sidecar
  - `POST /api/library/objects/{filename}/move` — move between logical folders
- All library endpoints gated behind `require_auth` + `require_admin`; upload rate-limited to 10/min per session
- Returns 404 for Dropbox-only instances (library is managed-storage-only)
- **Admin Library UI** — library panel in admin section with upload, delete, move controls; paginated object list with folder filter; confirmation dialogs; mobile-responsive
- **Feature flag**: `FeaturesConfig.library_enabled` auto-enabled for managed instances, overridable via `FEATURE_LIBRARY` env var
- `/api/config/features` extended with `library_enabled`
- `python-multipart` dependency added for file upload handling
- Architecture docs updated with library endpoints and migration CLI reference
- 554 tests passing including migration, library API, feature flag, and UI test suites

### Added - PUB-024: Managed Storage Adapter
- **`ManagedStorage`** adapter (`services/managed_storage.py`) implementing `StorageProtocol` for S3-compatible backends (Cloudflare R2, AWS S3, MinIO)
- All 14 protocol methods: `list_images`, `download_image`, `get_temporary_link` (pre-signed URLs), `get_thumbnail` (Pillow + LRU cache), `archive_image`, `move_image_with_sidecars`, `delete_file_with_sidecar`, `write_sidecar_text`, `download_sidecar_if_exists`, `get_file_metadata`, `list_images_with_hashes`, `supports_content_hashing`, `ensure_folder_exists` (no-op)
- All S3 operations wrapped in `asyncio.to_thread` with exponential backoff retry on transient errors
- **`StoragePathConfig`** — provider-agnostic path model replacing all 26 `config.dropbox.*` path accesses with `config.storage_paths.*`
- **`ManagedStorageConfig`** and **`ManagedStorageCredentials`** models for R2/S3 credential handling
- **Storage factory** (`create_storage()`) dispatching `DropboxStorage` or `ManagedStorage` based on config
- `ApplicationConfig.dropbox` now optional (`DropboxConfig | None`); model validator enforces exactly one provider
- `OrchestratorConfigSource` branches on `storage.provider` — managed tenants resolve R2 credentials, Dropbox tenants work identically
- Standalone mode supports `STORAGE_PROVIDER=managed` with `R2_*` env vars
- `SanitizingFilter` updated to redact R2/S3 credential keys in logs
- `boto3` + `boto3-stubs` added as dependencies; `Pillow` already present
- 508 tests passing, including dedicated suites for managed storage, config, and storage factory

### Added - PUB-023: Storage Protocol Extraction
- **`StorageProtocol`** formal interface (`typing.Protocol`) in `services/storage_protocol.py` defining all 14 storage methods consumed by workflow, web service, and sidecar utilities
- **Protocol-level thumbnail types** (`ThumbnailSize`, `ThumbnailFormat` as `StrEnum`) replacing Dropbox SDK enums in the public interface
- **`supports_content_hashing()`** capability method replacing fragile `hasattr`/`getattr` duck-typing in workflow image selection
- All consumers (`WorkflowOrchestrator`, `WebImageService`, `generate_and_upload_sidecar`) now type-hint `StorageProtocol` instead of `DropboxStorage`
- `BaseDummyStorage` and test dummies updated to implement the protocol
- Pure refactor — zero behavior change; unblocks PUB-024 (Managed Storage Adapter)

### Added - Feature 022: Orchestrator Schema V2 Integration
- **ConfigSource abstraction** to support env-first standalone mode and orchestrator-backed multi-tenant mode
- **Host normalization/validation** and tenant extraction utilities
- **Orchestrator runtime config integration** (schema v1 + v2 parsing) with in-memory LRU+TTL caching and stale serving
- **Credential resolution** via orchestrator (`dropbox`, `openai`, `telegram`, `smtp`) with retry policy and in-memory caching + single-flight
- **POST-preferred runtime-by-host** with GET fallback on 405 (per-process cached decision)
- **Tenant-aware web middleware** and per-tenant service lifecycle (LRU+TTL tenant service cache)
- **Health endpoints**: `/health/live` and `/health/ready` (readiness checks orchestrator connectivity when configured)

## [2.6.0] - 2025-11-22

### Added - Feature 012: Centralized Configuration & i18n
- **Static configuration layer** for AI prompts, platform limits, service limits, preview text, and web UI text
- Five new YAML configuration files under `publisher_v2/config/static/`:
  - `ai_prompts.yaml` — Vision analysis and caption generation prompts
  - `platform_limits.yaml` — Caption lengths, hashtag limits, resize widths
  - `service_limits.yaml` — Rate limits, delays, timeouts, cache TTLs
  - `preview_text.yaml` — CLI preview mode headers and messages
  - `web_ui_text.en.yaml` — Web UI strings (buttons, panels, placeholders, dialogs)
- `StaticConfig` loader with graceful fallback to in-code defaults
- `PV2_STATIC_CONFIG_DIR` environment variable for custom config directory
- `AI_RATE_PER_MINUTE` environment variable override for OpenAI rate limiting
- **i18n capability** for web UI — all user-facing text externalized and ready for localization
- `/api/config/web_ui_text` endpoint for client-side i18n text access
- Jinja2 template injection of localized text with fallbacks

### Changed
- AI prompts now read from static config with fallback to existing defaults (zero behavior change)
- Platform caption limits now read from static config (Instagram 2200/30 hashtags, Telegram 4096, Email 240)
- Web UI text now sourced from YAML with English as default locale
- Service limits (AI rate, Instagram delays, web cache TTL) externalized to YAML
- Preview mode text now sourced from static config
- `WebImageService` cache TTL configurable via static config (default 30s preserved)
- Instagram publisher delay range configurable via static config (default [1,3] preserved)
- Documentation updated: `CONFIGURATION.md`, `ARCHITECTURE.md`, `README.md`, and new i18n guides

### Technical
- All changes are **backward-compatible** — static config is optional and falls back to existing defaults
- Static config loaded once at startup and cached (`@lru_cache`)
- Zero runtime performance impact (1-2ms startup overhead)
- All 210 tests passing
- No breaking changes to CLI, web API, or configuration schema

### Documentation
- Feature 012 request, design, plans, and shipped docs in `docs_v2/08_Epics/004_deployment_ops_modernization/012_central_config_i18n_text/`
- i18n activation summary with how-to guides in `docs_v2/08_Epics/004_deployment_ops_modernization/012_i18n_activation_summary.md`
- Full implementation review with verification in `docs_v2/09_Reviews/20251122_fullreview.md`
- Updated configuration reference with three-layer model

---

### Added (V1 archived)
- Comprehensive documentation in `docs/` folder
  - Complete user guide (DOCUMENTATION.md)
  - Detailed code review report (CODE_REVIEW_REPORT.md)
  - Design specifications (DESIGN_SPECIFICATIONS.md)
  - Quick reference summary (REVIEW_SUMMARY.md)
  - SMTP update documentation (SMTP_UPDATE_SUMMARY.md)
  - Setup guide moved to `docs/reports/` (SETUP_COMPLETE.md)
- GitHub integration
  - Security scan workflow (automated weekly scans)
  - Code quality workflow (automated checks)
  - Bug report template
  - Feature request template
  - Pull request template
- Development tools
  - Makefile with 15+ commands
  - Pre-commit hooks configuration
  - EditorConfig for consistent formatting
  - requirements-dev.txt for development dependencies
- Security enhancements
  - Enhanced .gitignore with 40+ security patterns
  - .cursorignore to protect sensitive data from AI indexing
  - SECURITY.md with security policy
  - Automated secret scanning
- Configurable SMTP settings in Email configuration
  - `smtp_server` option to support any SMTP provider
  - `smtp_port` option to customize port (587, 465, 25)
  - Backward compatible with default Gmail settings
- CHANGELOG.md in project root for version tracking

### Changed
- **BREAKING**: Moved all documentation to `docs/` folder
- **IMPORTANT**: Email SMTP server is now configurable via INI file
  - Previously hardcoded to `smtp.gmail.com:587`
  - Now supports Gmail, Outlook, Yahoo, and custom SMTP servers
  - Defaults to Gmail if not specified (backward compatible)
- Updated example configuration file with better comments
- Improved configuration file formatting and clarity
- Updated README with new documentation structure
- Organized reports into `docs/reports/` subdirectory
- Updated CODE_REVIEW_REPORT.md to reflect recent improvements
  - Overall rating improved from B- (6.0/10) to B+ (7.1/10)
  - Documented all resolved issues
  - Added "Recent Improvements" section

### Fixed
- Hardcoded SMTP server issue - now configurable via config file
- Configuration file example had inconsistent formatting
- Missing default values for optional Email configuration
- Documentation organization improved for better navigation

### Security
- Added 4 layers of credential protection
- Implemented automated security scanning
- Added secret detection in pre-commit hooks
- Enhanced gitignore to prevent credential leaks

## [1.0.0] - 2025-10-31

### Added
- Initial release
- Multi-platform social media posting (Instagram, Telegram, Email)
- AI-powered caption generation using OpenAI GPT
- Image analysis using Replicate BLIP-2
- Dropbox integration for image storage and archiving
- Configuration via INI files and environment variables
- Session management for Instagram authentication
- Debug mode for testing without archiving
- Async/await operations for I/O efficiency

### Features
- Random image selection from Dropbox
- Automatic AI-generated captions
- Multi-platform distribution
- Automatic image archiving
- Configurable hashtags
- Image resizing for Telegram

---

## Migration Guide

### Upgrading to Configurable SMTP

If you're upgrading from a version before the SMTP configuration change:

#### What Changed
The email SMTP server and port were previously hardcoded to Gmail (`smtp.gmail.com:587`). They are now configurable in your INI file.

#### Action Required (Optional)
Your existing configuration will continue to work with Gmail. However, to use other email providers or customize settings, add these lines to your config:

```ini
[Email]
sender = your-email@provider.com
recipient = recipient@example.com
smtp_server = smtp.gmail.com     # Add this line
smtp_port = 587                   # Add this line
```

#### For Other Providers

**Outlook/Office365:**
```ini
smtp_server = smtp.office365.com
smtp_port = 587
```

**Yahoo Mail:**
```ini
smtp_server = smtp.mail.yahoo.com
smtp_port = 587
```

**Custom SMTP:**
```ini
smtp_server = mail.yourdomain.com
smtp_port = 587  # Or 465 for SSL
```

#### Backward Compatibility
If you don't add these settings, the application will default to Gmail settings, maintaining backward compatibility with existing configurations.

---

## Notes

- Version numbers follow [Semantic Versioning](https://semver.org/)
- Keep this file updated with each release
- Document breaking changes clearly
- Include migration guides for major changes
