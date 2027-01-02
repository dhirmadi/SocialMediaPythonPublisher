# Configuration — Social Media Publisher V2

Version: 2.9
Last Updated: January 2, 2027

---

## Overview

Publisher V2 uses a **three-layer configuration model** that cleanly separates:

1. **Secrets** — Sensitive credentials (`.env` only, never in repo)
2. **Dynamic Configuration** — Runtime toggles and deployment-specific settings (environment variables; `.env` locally)
3. **Static Configuration** — AI prompts, platform limits, UI text, and service limits (versioned YAML files)

This separation enables:
- Safe secret management (no accidental commits)
- Feature flags and deployment customization without code changes
- AI prompt tuning and internationalization without redeploy

**Default mode (production): Orchestrator-backed configuration**
In production, Publisher V2 runs in **orchestrator mode** (Epic 001 / Feature 022):

- The orchestrator is the **source of truth** for per-tenant runtime config (non-secret) and credential references.
- Publisher retrieves runtime config by host and resolves secrets on-demand via the orchestrator credentials endpoint.

Canonical GUI/validation contract for orchestrator-managed config fields:

- `docs_v2/02_Specifications/ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md`

---

## 1. Secrets (Environment Variables Only)
**All secrets must be set via environment variables or `.env` file. Never commit secrets to the repository.**

### Required Secrets

| Variable | Description | Example |
|----------|-------------|---------|
| `R2_ACCESS_KEY_ID` | Managed storage (Cloudflare R2, S3-compatible) access key id | `abc123...` |
| `R2_SECRET_ACCESS_KEY` | Managed storage secret access key | `xyz789...` |
| `OPENAI_API_KEY` | OpenAI API key (must start with `sk-`) | `sk-proj-...` |

**Storage settings (non-secret).** Managed storage is the only backend. A missing required `R2_*` variable stops startup with a `ConfigurationError` that names it.

| Variable | Description | Required | Example |
|----------|-------------|----------|---------|
| `R2_ENDPOINT_URL` | S3 API endpoint | Yes | `https://<account-id>.r2.cloudflarestorage.com` |
| `R2_BUCKET_NAME` | Bucket that holds the images | Yes | `my-bucket` |
| `R2_REGION` | S3 region | No (default `auto`) | `auto` |
| `STORAGE_PROVIDER` | Unset, empty or blank means `managed`; any other value stops startup with a `ConfigurationError` | No (default `managed`) | `managed` |

**Orchestrator note (Epic 001):** In multi-tenant orchestrator mode, per-tenant secrets like the OpenAI API key and the storage credentials are expected to be delivered **on demand** via the orchestrator credentials endpoint, not baked into dyno env vars. The dyno still needs orchestrator service auth.

### Optional Secrets (Platform-Specific)

| Variable | Description | Required When |
|----------|-------------|---------------|
| `TELEGRAM_BOT_TOKEN` | Telegram bot token | Telegram publishing enabled |
| `EMAIL_PASSWORD` | Email/SMTP app password | Email/FetLife publishing enabled |
| `WEB_AUTH_TOKEN` | Bearer token for web API auth | Web interface enabled |
| `WEB_AUTH_USER` | Basic auth username | Web interface enabled |
| `WEB_AUTH_PASS` | Basic auth password | Web interface enabled |
| `AUTH0_CLIENT_SECRET` | Auth0 OIDC client secret | Auth0 admin login enabled |
| `WEB_SESSION_SECRET` | Web session signing secret (cookie/session middleware) | Auth0 admin login enabled |

**Instagram was removed (PUB-089).** Telegram and Email/FetLife are the supported platforms. `INSTA_PASSWORD` is no longer read, and a leftover `{"type": "instagram", ...}` entry in `PUBLISHERS` is skipped with an `Unknown publisher type 'instagram' in PUBLISHERS - skipping` warning instead of failing startup. Migration `005` drops the `pv2_instagram_session` table.

### Web Admin (Auth0) — Required Non-Secret Env Vars

Auth0 is the only admin login (#137). Without `AUTH0_DOMAIN` and `AUTH0_CLIENT_ID` admin mode is unavailable and the UI says so. These are required when enabling Auth0 login (Feature 020). They are not “secrets” except `AUTH0_CLIENT_SECRET` and `WEB_SESSION_SECRET` above.

| Variable | Description | Example |
|----------|-------------|---------|
| `AUTH0_DOMAIN` | Auth0 tenant domain | `example.eu.auth0.com` |
| `AUTH0_CLIENT_ID` | Auth0 client id | `abc123` |
| `AUTH0_AUDIENCE` | Optional API audience | `https://publisher-api` |
| `AUTH0_CALLBACK_URL` | Callback URL registered in Auth0 | `https://<host>/auth/callback` |
| `ADMIN_LOGIN_EMAILS` | CSV allowlist of admin emails | `me@x.com,you@y.com` |
| `AUTH0_ADMIN_EMAIL_ALLOWLIST` | Alternate allowlist env var (legacy alias) | `me@x.com,you@y.com` |

---

## 2. Dynamic Configuration (Environment Variables)

> **INI support removed (#97 stage 4).** Configuration is environment-only: the JSON env vars
> `STORAGE_PATHS`, `PUBLISHERS`, `OPENAI_SETTINGS` are required; `EMAIL_SERVER`,
> `CONTENT_SETTINGS`, `CAPTIONFILE_SETTINGS`, `CONFIRMATION_SETTINGS` are optional.
> The CLI still accepts `--config <file>` for compatibility but ignores the file and logs a
> warning. Orchestrator runtime schema v1 was removed at the same time — schema v2 only.

### 2.1 Feature Toggles (Environment Variables)

Environment variables provide coarse-grained feature switches:

| Variable | Default | Behavior |
|----------|---------|----------|
| `FEATURE_ANALYZE_CAPTION` | `true` | When `false`, skips AI analysis, caption generation, and sidecar writes. |
| `FEATURE_PUBLISH` | `true` | When `false`, skips publishing (CLI + web); Web `/publish` returns HTTP 403. |
| `FEATURE_KEEP_CURATE` | `true` | When `false`, disables Keep curation action; buttons hidden, `/keep` returns 403. |
| `FEATURE_REMOVE_CURATE` | `true` | When `false`, disables Remove curation action; buttons hidden, `/remove` returns 403. |
| `FEATURE_DELETE` | `false` | When `true`, enables the permanent-delete action in the admin review workflow. |
| `FEATURE_AUTO_VIEW` | `false` | When `true`, allows non-admin users to view random images in web UI. (`AUTO_VIEW` still works as a deprecated alias and logs a warning; `FEATURE_AUTO_VIEW` wins when both are set.) |
| `FEATURE_ALT_TEXT` | `true` | When `false`, AI alt text is not attached to published images. |
| `FEATURE_SMART_HASHTAGS` | `true` | When `false`, disables smart hashtag generation. |
| `FEATURE_VOICE_MATCHING` | unset → on when `CONTENT_SETTINGS.voice_profile` is set, else off | Brand-voice caption matching. Unset: derived from the voice profile (#131). Set `true`/`false` to force it; an explicit value always wins. |
| `FEATURE_STORAGE_OPS_METERING` | `false` | When `true`, meters managed-storage operations to the orchestrator (orchestrator mode only). |
| `FEATURE_LIBRARY` | on | Overrides the library UI flag. Unset: on. |

**Accepted values:** `true/false`, `1/0`, `yes/no`, `on/off` (case-insensitive).
**Invalid values:** Raise `ConfigurationError` at startup.

> **Deploy order for `FEATURE_VOICE_MATCHING` (#131).** In orchestrator mode
> this flag became `bool | null`. Publisher must ship that handling before the
> orchestrator sends `null` or omits the field, and must not be rolled back
> past it afterwards. An older build treats `null` as a parse failure: it
> fails for any tenant without a warm cache entry — cold start, a new dyno, a
> first request — and serves stale config for the rest. An outage, not a
> degraded default, and one that looks fine for a few minutes on a warm dyno.

**Note:** Storage integration is always enabled (base feature, cannot be disabled).

### 2.2 Advanced Environment Overrides

Runtime tunables below the web/auth bootstrap layer are parsed centrally in `publisher_v2/config/runtime_settings.py` (#97 stage 2).

**When a change takes effect (#143).** Everything parsed into `RuntimeSettings` is read **once, at process start** (the FastAPI lifespan) and then carried by the components built from it. Changing such a variable in a running process has no effect — `heroku config:set` restarts the dyno, so it applies there, but a locally started `uvicorn` needs a restart. On the **auth path** nothing is snapshotted: `WEB_AUTH_TOKEN`, `WEB_AUTH_USER`, `WEB_AUTH_PASS`, `WEB_ALLOW_UNAUTHENTICATED`, `WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE`, `WEB_ADMIN_COOKIE_EPOCH`, `WEB_ADMIN_COOKIE_TTL_SECONDS`, `AUTH0_DOMAIN`/`AUTH0_CLIENT_ID` and the signing-secret trio `WEB_SESSION_SECRET`/`SECRET_KEY`/`WEB_DEV_INSECURE_SECRET` are read per request — exactly the variables `web/auth.py` reads, which `tests/test_env_centralization.py` pins by name. A few reads outside that path are also per-call rather than snapshotted and are unaffected by #143: `DATABASE_URL` (the readiness probe's availability check), and `XDG_CACHE_HOME` where the file-based posted-state resolves its cache path.

| Variable | Purpose | Default |
|----------|---------|---------|
| `AI_RATE_PER_MINUTE` | Override the OpenAI rate limit, in calls per minute | 120 (from static config) |
| `PV2_STATIC_CONFIG_DIR` | Custom static config directory. A directory written before #138 may still contain `platform_captions.*.examples`; that key is stripped with a `static_caption_examples_ignored` warning rather than failing the load, since the app reads this at startup on every instance | `<package>/config/static` |
| `WEB_DEBUG` | Enable FastAPI debug/verbose logging **only** — it no longer enables the insecure dev signing secret (#87 SEC-5) | `false` |
| `WEB_DEV_INSECURE_SECRET` | Explicit local-dev opt-in for the built-in insecure session/cookie signing secret when `WEB_SESSION_SECRET` is unset. **Never set in production.** | `false` |
| `WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE` | Strict mode (#91 SEC-3): require Bearer/Basic header auth in addition to the admin cookie when a header backend is configured | `false` |
| `WEB_ADMIN_COOKIE_EPOCH` | Cookie kill switch (#91 SEC-10): rotate the value to invalidate every outstanding admin cookie without changing `WEB_SESSION_SECRET` | (empty) |
| `WEB_SECURE_COOKIES` | Require HTTPS for cookies: sends the admin cookie with `Secure`, and enables HSTS. Truthy values are `1`, `true`, `yes`, `on` (case-insensitive); anything else is off. Until #143 the cookie flag alone used a narrower set that excluded `on`, so `WEB_SECURE_COOKIES=on` sent HSTS but a cookie without `Secure` | `true` |
| `WEB_ADMIN_COOKIE_TTL_SECONDS` | Admin session TTL (60-3600) | 3600 |
| `WEB_TRUST_FORWARDED_FOR` | Trust the proxy's forwarded headers. Set to `true` **only behind a proxy that appends the real client IP as the rightmost `X-Forwarded-For` entry and sets `X-Forwarded-Proto`** (Heroku router contract). Rate limits key on the rightmost `X-Forwarded-For` entry (everything left of it is client-supplied); the CSRF same-origin check and the Auth0 callback URL take the scheme from `X-Forwarded-Proto` (`http`/`https` only), and only when every value it carries agrees — a header whose values disagree is not trusted and the scheme falls back to the connection's own. **Required on Heroku**: without it every browser `POST` under `/api` returns 403 "CSRF check failed" (#129). | `false` |
| `DATABASE_URL` | Postgres URL. Enables caption history **and** the per-platform publish records/lease (`pv2_publish_record`, #85). **Required in orchestrated mode** (PUB-054; see "Database, nothing left to publish and exit codes" below). **Absent in standalone mode:** both degrade to the legacy file-based posted-state (`~/.cache/publisher_v2/posted.json`) — no per-platform retry granularity: a partial publish records the image as posted (any-success semantics) and failed platforms are not retried automatically. A send that may have been delivered counts as posted (PUB-109). Concurrent publishes of the same image are then serialized **in-process only** (#139): run a single web worker without a database, or set `DATABASE_URL` so the DB lease covers multi-worker deployments. | (unset) |
| `PGSSLMODE` | PUB-087: set to `PGSSLMODE=verify-full` so every database connection verifies the server certificate (asyncpg reads this libpq variable because the publisher passes no explicit `ssl` argument; that covers the web dyno and release-phase migrations). **Per app, only where `DATABASE_URL` points at Hetzner:** `fetlife-staging-org` (Hetzner `publisher_staging`) and `fetlife-production-org`, both now on Hetzner. Set it in the **same** `config:set` as a Hetzner `DATABASE_URL`. On an app still on Heroku Postgres it breaks every connection, because that certificate is not signed by the Hetzner CA. Removing it silently falls back to asyncpg's default `prefer` (encrypted, not verified). **Never put `sslmode=` or `ssl=` in `DATABASE_URL`:** `sslmode=` raises a `TypeError`, and `ssl=` becomes an explicit `ssl` argument that overrides `PGSSLMODE` and turns verification off. | (unset) |
| `PGSSLROOTCERT` | PUB-087: CA bundle for `verify-full`: `PGSSLROOTCERT=/app/certs/hetzner-sqlca.crt` (the Hetzner CA, committed at `certs/hetzner-sqlca.crt`). Set together with `PGSSLMODE`. Pointing it at a missing file fails every connection. Check after setting: a one-off dyno with `PGSSLROOTCERT=/etc/ssl/certs/ca-certificates.crt` must fail with `CERTIFICATE_VERIFY_FAILED`. | (unset) |
| `PUBLISH_TIMEOUT_SECONDS` | Default per-publisher timeout (min 5s) | 120 |
| `PUBLISH_TIMEOUT_<PLATFORM>_SECONDS` | Per-platform publish timeout override (e.g. `PUBLISH_TIMEOUT_TELEGRAM_SECONDS`) | (default timeout) |
| `AI_STAGE_TIMEOUT_SECONDS` | Hard deadline for the combined vision+caption stage (min 0.1s) | 150 |
| `PUBLISH_LEASE_TTL_SECONDS` | Age after which a `leased` publish record is treated as orphaned (its run crashed) and can be re-leased. Floored at `AI_STAGE_TIMEOUT_SECONDS + slowest publish timeout + 60s` so a live lease is never reclaimed mid-publish; the floor excludes image download/variant rendering, so keep well above the floor on slow storage. `0` (and any value below the floor) is raised to the floor rather than disabling reclaim — there is no way to turn the TTL off (#139) | 600 |
| `PUBLISH_CLAIM_TIMEOUT_SECONDS` | Budget for the publish-store claim (the `posted_platforms` + `acquire_lease` pair) at the start of a publishing run (PUB-047). **If the claim fails or exceeds this budget while `DATABASE_URL` is set, the run aborts and publishes nothing** — it no longer falls open and publishes without a lease. The CLI exits 1 and the run logs `publish_store_unavailable`; `POST /api/publish` returns 200 with `any_success=false` and an empty `results`, not a 500. After a cancel the same budget, counted from the cancel, limits how long the run may still record the outcome of what it sent (PUB-109). No effect when no publish store is configured | 10.0 |
| `DB_CONNECT_TIMEOUT_SECONDS` | asyncpg connection timeout passed as `connect_args["timeout"]` (PUB-047). Bounds how long a new Postgres connection may take to establish | 10.0 |
| `DB_COMMAND_TIMEOUT_SECONDS` | asyncpg per-statement timeout passed as `connect_args["command_timeout"]` (PUB-047). Bounds every DB call, including `CaptionStore` calls that are not covered by `PUBLISH_CLAIM_TIMEOUT_SECONDS` | 30.0 |
| `FLOW_PICK_DISABLED` | PUB-133 kill switch. `1`, `true`, `yes` or `on` (any case) turns the flow-aware pick off: the workflow and the web publish-mode pick go back to random order and log `flow_pick` with `mode=random_fallback reason=disabled` | off |
| `CATALOG_SYNC_ON_UPLOAD` | Web only (PUB-131 phase 2): after a successful library upload, start a background catalog sync once uploads stop. `false` turns it off. Needs `DATABASE_URL`, managed storage and an OpenAI key; without them nothing runs and an INFO line `catalog_sync_skipped` gives the reason | true |
| `CATALOG_SYNC_DEBOUNCE_SECONDS` | Quiet period after the last successful upload before the catalog sync starts, so a queue of N files gives one run (PUB-131). Below 0 is treated as 0 | 60 |
| `WEB_IMAGE_CACHE_TTL_SECONDS` | Override web image-listing cache TTL | (from static config) |
| `WEB_THUMBNAIL_CACHE_TTL_SECONDS` | Managed-storage thumbnail cache TTL. A hit inside the TTL costs zero storage ops; past it the object's ETag is re-checked (#140). The cache is **per process** and is invalidated by writes made through that same process — run a single web worker, or lower the TTL, if you scale out | 900 |
| `WEB_THUMBNAIL_MAX_CONCURRENCY` | Process-wide cap on managed-storage thumbnail renders (download + Pillow) in flight at once, shared by all tenants. Cache hits are not counted. Each render logs `queue_wait_ms`/`render_ms` (`thumbnail_render`): raise the cap if waits approach the 30 s router timeout, lower it if memory nears the dyno quota (#345). Default raised from 3 to 6 in PUB-092, matching production (v45) | 6 |
| `WEB_IO_THREADS` | Web only: size of the event loop's default thread pool, which runs every blocking storage call (`asyncio.to_thread`). Range 4–64; a value that is not an integer or is outside the range falls back silently to the default. The boto connection pool is sized to at least this value. Each `thumbnail_store_hit` logs `thread_wait_ms`/`store_get_ms`. Set 12 to reproduce the pre-PUB-093 pool on the production dyno. The CLI keeps Python's default pool (PUB-093) | 32 |
| `PV2_CAPTION_HISTORY_RETENTION_DAYS` | Caption history retention window | 90 |
| `TENANT_SERVICE_CACHE_MAX_SIZE` | Max cached tenant services (orchestrator mode) | 1000 |
| `TENANT_SERVICE_TTL_SECONDS` | Tenant service cache TTL | 600 |
| `LIBRARY_MAX_UPLOAD_MB` | Library upload size cap | 20 |
| `LIBRARY_SCAN_BUDGET` | Library listing scan budget (objects per request) | 5000 |
| `CONFIG_PATH` | Deprecated (#97 stage 4): INI removed; value is ignored | (unused) |
| `ENV_PATH` | Path to `.env` file | `.env` |
| `PORT` | Web server port | 8000 |

**Small-dyno memory settings (#345).** These are platform settings, not `RuntimeSettings`. Set them on
any 512 MB dyno that serves the admin grid. All three have been live on `fetlife-production-org` since
2026-11-28 (releases v42/v43); keep them when the app is rebuilt or moved.

- `MALLOC_ARENA_MAX=2`: glibc otherwise keeps a malloc arena per thread and holds on to memory freed
  by a burst of threaded thumbnail renders. A short peak then becomes the process high-water mark: on
  2026-11-28 one grid open left the dyno at 562 MB (110% of quota) for 28 idle minutes.
- `WEB_CONCURRENCY=1`: the Python buildpack defaults to 2 workers on 512 MB, and each worker has its own
  thumbnail cache and its own peak.
- Heroku `log-runtime-metrics` (`heroku labs:enable log-runtime-metrics`): logs `sample#memory_total`
  every 20 s, even under quota. Read it together with the `thumbnail_render` log when tuning
  `WEB_THUMBNAIL_MAX_CONCURRENCY`.

**Thumbnail store (PUB-092).** Managed storage keeps every rendered thumbnail in R2 at
`<image_folder>/_thumbs/<size>/<etag>.r2.jpg`, so `_thumbs` cannot be used as a keep, remove or archive
folder name. To pre-build a tenant's store (the `w256h256` grid and `w960h640` preview sizes) run the
backfill with `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT_URL`, `R2_BUCKET_NAME`
(and optional `R2_REGION`) set for that tenant's bucket:

```bash
uv run python -m publisher_v2.tools.backfill_thumbnails --prefix <image_folder> --dry-run  # report only
uv run python -m publisher_v2.tools.backfill_thumbnails --prefix <image_folder>
```

It skips thumbnails already stored, renders at most `WEB_THUMBNAIL_MAX_CONCURRENCY` at once and prints a
JSON summary (`built`, `skipped`, `failed`; `would_build` with `--dry-run`, which writes nothing).
Stored thumbnails are not deleted when a photo is deleted or moved (a move reuses them, since the copy keeps
its ETag); orphans are about 9 KB each.

**Flow-aware pick (PUB-133).** The daily image is ranked from the catalog labels and the publish
history (`pv2_image_catalog.last_published_at`). Release steps: deploy (migration 008 runs on release,
or `alembic upgrade head`), then fill the history from older posts once, on a one-off dyno:

```bash
uv run python -m publisher_v2.tools.catalog backfill-history --host <tenant host> --dry-run  # counts only
uv run python -m publisher_v2.tools.catalog backfill-history --host <tenant host>
```

It prints one JSON line: `status`, `hashes_matched`, `hashes_unmatched`, `records_updated`, `dry_run`.
It is idempotent and never moves a timestamp backwards; it needs no OpenAI key. Every writing catalog
sync runs the same backfill as its last step. On Eco, ping `/health/live` during a long one-off run.

- **Kill switch:** set `FLOW_PICK_DISABLED=1` and restart the web dyno. The pick is random again.
- **Reading the `flow_pick` log.** One INFO line per automatic pick (workflow, or web publish mode).
  Fields: `mode` (`flow` or `random_fallback`), `reason` (the fallback reason: `disabled`,
  `no_database`, `storage_not_managed` (web only), `catalog_read_error`, `catalog_empty`,
  `no_catalogued_candidates`), `candidates` (images still in the running: without those whose content hash shows that they are published, held back or in the posted-state file), and for `mode=flow` the target location,
  run length `r` of target `T`, `continue` or `switch`, previous and chosen intensity, the chosen tier
  and the candidate count per tier. It never carries a filename or URL. A wrong location label
  breaks a run for a day; look for an unexpected `switch`. A read error logs the exception class only.
- **Preview** (`--preview`) prints the pick reason, for example `flow: window, run 3/4 (continue),
  intensity 2->3, tier 1`, and writes nothing.

**Image catalog (PUB-131).** `tools/catalog.py` analyses each image once with the vision model and keeps
the result in `pv2_image_catalog`: the full analysis, fixed labels (location, restraint, tie type, rope
material, pose, framing, colour mode, light key, intensity, face visibility), deterministic features
(size, orientation, dHash, EXIF capture time) and the model, prompt and schema versions. Apply migration
007 (`alembic upgrade head`) on the live database first. Code that reads the catalog: see
[IMAGE_CATALOG_REFERENCE.md](../02_Specifications/IMAGE_CATALOG_REFERENCE.md).

```bash
uv run python -m publisher_v2.tools.catalog plan --host <tenant host>                  # read-only
uv run python -m publisher_v2.tools.catalog --mode sync --host <tenant host> --dry-run # reads and hashes only
uv run python -m publisher_v2.tools.catalog --mode sync --host <tenant host>           # analyse and write
```

- `--host`: the tenant host as the web app sees it. Config comes from the orchestrator when
  `ORCHESTRATOR_BASE_URL` is set (it also needs `ORCHESTRATOR_SERVICE_TOKEN`), otherwise from the
  environment as tenant `default`. The OpenAI key is resolved the same way as for web Analyze.
- `--folder root|keep|archive`: analyse one folder only (default: all three, by the tenant's configured
  names). The remove folder is never catalogued.
- `--limit N`: analyse at most N planned images.
- `--folder` and `--limit` narrow only what is analysed. Reconciliation always lists root, keep and
  archive, so a row whose image moved to another folder is followed, not deleted.
- `--dry-run`: downloads and hashes the planned images; writes no row, nothing to R2, calls no OpenAI.
- **Plan first.** `plan` lists the folders, follows moved images to their new path (by size and ETag,
  else by downloading and hashing same-size images that have no row), counts rows whose image is gone, and prints one JSON line: `selected`, `reasons` (`new`, `changed`, `outdated`, `retry`,
  `empty`), `moved`, `removed` and `estimated_cost_usd`. It writes nothing. A sync run then analyses only
  what the plan selects: images that are new, changed, analysed at an older version, with an empty
  description, or not `ok` with fewer than 3 attempts.
- **Sync** analyses one image at a time and commits its row before the next image, so a rerun after a
  crash picks up where it stopped. An unusable reply (PUB-132 `VisionReplyError`) is stored with its
  category: `refusal` and `content_filter` as `refused`; `length`, `empty_reply` and
  `empty_description` as `empty_reply`; `json_decode_error` (including a truncated partial-JSON reply)
  as `failed`/`openai`. At most 2 vision passes per image: the analyzer's own fallback, or, when that
  is off, one more catalog call at the fallback settings. The same bytes at a second path copy the first row's analysis without an OpenAI call
  (`duplicates`). A missing sidecar is written beside the image with a conditional PUT
  (`If-None-Match: *`); an existing sidecar is never touched, and if the sidecar check fails with
  anything but 404 the write is skipped. A failed download keeps the row's earlier analysis.
  The summary line adds `status`, `categories`, `tokens` and `substitutions` (labels stored as `other`
  or null).
- **Where to run it.** A Heroku one-off dyno of the app, which already holds the orchestrator service
  credentials and `DATABASE_URL`: `heroku run --app <app> -- python -m publisher_v2.tools.catalog ...`.
  A full sync run takes about 1.5 h. The command opens at most 2 database connections.
- **One run per tenant.** Every command, `plan` included, holds a Postgres advisory lock for its tenant.
  A second run, or a `plan` started while a sync holds the lock, stops with "a catalog run is already
  active" before listing anything.
- **Stop rules.** Without a database every step except `plan` and `--dry-run` stops at once. A listing
  failure stops the run. A failed download (`storage`), an undecodable image (`decode`) or an OpenAI
  error (`openai`) marks that image `failed` and the run goes on. Three non-retryable OpenAI errors in a
  row (401, 403, or 429 `insufficient_quota`) or three database write failures in a row stop the run
  with exit code 1, after printing the summary. Any setup error (config, database, lock) exits 1 with
  one line, `catalog: <class status code>`. Errors show only class, HTTP status and API error code.
  `plan` and `--dry-run` never fetch the OpenAI key.
- **Cost.** The estimate uses dated per-model prices in `tools/catalog.py` (`PRICES_AS_OF`). For
  gpt-6-luna the whole library costs about $2 one image at a time.
- **Sync after uploads (phase 2).** A successful web upload requests a sync of the web app's tenant. It
  starts once no upload has succeeded for `CATALOG_SYNC_DEBOUNCE_SECONDS`, runs in the web process
  (reconciliation plus new, changed and failed images) and never delays the upload response. If the
  tenant lock is held, one follow-up run waits for it (it retries every 30 seconds for up to an hour, then gives up with a warning; the next upload starts again). The run is a full sync with no cap: if hundreds of images are waiting (a backlog, a new model or schema version), the upload that triggers it starts paid vision calls for all of them, so clear a large backlog with the CLI first. A failed run logs a warning (class, status and code
  only) and the next upload or a CLI sync resumes it. It needs at most 2 database connections.
  **Eco caveat:** a web dyno idles after 30 minutes without web traffic, and a sync still running then can
  be killed. Rows commit per image, so the next trigger resumes it, but after a very large upload (a few
  hundred images) run the CLI sync instead, pinging `/health/live` every 10 minutes as in the production
  backfill notes in `roadmap/PUB-131_summary.md`.
- **Tie check before the full run.** Run `--mode sync --host <tenant host> --limit 50`, then check about
  20 `tie_type` labels by hand. If fewer than about 70% are right, `tie_type` stays stored but is
  documented as unreliable, and the later planner must not rely on it.

### Database, nothing left to publish and exit codes (PUB-054)

**Orchestrated mode requires a database.** The mode is orchestrated when `ORCHESTRATOR_BASE_URL` is set in the
process environment and `CONFIG_SOURCE` is not `env`. Without a database setting (missing or blank) the web app
and the CLI then refuse to start with a `ConfigurationError` that names the variable, also for `--preview` and
`--dry-publish`. The CLI accepts the database setting from its `--env` file, but an orchestrator address that is
only in that file does not change the mode. Orchestrated runs never read or write the posted-state file, and a run
that has no publish store sends nothing: it stops with the error `publish_store_unavailable`.

**Set the database before the first start of a new instance.** The release phase skips the migrations when the
setting is missing, so such a release passes and the app then does not start.

**Automatic runs post something new or say that nothing is left.** Automatic selection passes over images that are
`published` on every enabled platform, held back by a delivery check (see below) or, in standalone mode, listed in
the posted-state file. When no image remains, or the folder is empty, `WorkflowResult.outcome` is
`nothing_left_to_publish`, `success` is false, and one INFO line `nothing_left_to_publish` gives the number of
images passed over as `published`, `held_back` and `state_file`. The same happens when the chosen image turns out
to be published everywhere just before sending. A run for a named image (`--select`, the web page) never has this
outcome.

Published images that are still in the folder, because `content.archive` is off or archiving failed, are not
archived by an automatic run. Finish one with `--select <filename>` or with the finish button on the page.

| CLI exit code | Meaning |
|---|---|
| 0 | Posted, or a named image that was already published everywhere was finished; also a dry run or preview that worked |
| 1 | Failed; also a named image that was not found or was refused, and a preview with nothing to show |
| 2 | Tenant refused: `--tenant` is needed, or the check for other tenants failed |
| 3 | Nothing left to publish (also with `--dry-publish`) |

**Switching on a new platform with archiving off** makes every old image in the folder selectable again, for that
platform only, one per run. In standalone mode the posted-state file prevents this as long as it exists.

### Posts awaiting a delivery check (PUB-109, PUB-110)

With `DATABASE_URL` set, a post that may have been delivered (a timeout, a connection lost while
sending, a run that was stopped in the middle) gets the status `unknown` in `pv2_publish_record`. It is
never sent again by itself. When every enabled platform of an image is `published` or `unknown` and at
least one is `unknown`, automatic selection passes over the image (as it does for one that is `published` everywhere). Each time, one WARNING
`selection_skipped_unconfirmed` lists the `tenant` and, under `images`, the filename and `content_hash`
of every image passed over; the table itself has no filenames. If nothing else is left, the run ends with
`No new images to post (N awaiting a delivery check)` and exit code 3.

**From the page.** Open the image as an admin. Each platform that is waiting has two buttons. Check on the
platform whether the post arrived, then choose:

- **It arrived**: the platform counts as published. When every platform has the post, Publish finishes the image
  without sending anything.
- **Send again**: the next Publish sends it to that platform only. This is refused until 5 minutes after the
  outcome was recorded, because a slow mail server can still deliver in that time.

The buttons themselves send nothing. They are not shown while the post is still being sent. Two images with
identical bytes share one record, so a choice counts for both. Each choice writes one INFO line
`web_delivery_choice` with the image, the platform and the choice.

**From the command line**, for a setup without the web page, take `tenant` and `content_hash` from the
WARNING line and see which platforms are waiting:

```sql
SELECT platform, status, error, leased_at, finished_at
FROM pv2_publish_record
WHERE tenant = '<tenant>' AND content_hash = '<content_hash>';
```

Check on the platform whether the post arrived, then set the status: `published` when it arrived,
`failed` when it did not and must be **sent again** by the next run. An image that is now `published` on
every platform is not finished by the next automatic run: run once with `--select <filename>` to archive it.
Keep every condition below, so that no
other row, and no row of a run that is still busy, is changed:

```sql
UPDATE pv2_publish_record
SET status = 'failed'  -- or 'published'
WHERE tenant = '<tenant>' AND content_hash = '<content_hash>'
  AND platform = '<platform>' AND status = 'unknown'
  AND leased_at < now() - interval '10 minutes';
```

A row is also `unknown` while its post is being sent (error text `send started; outcome not recorded`).
`leased_at` is set at the start of the run, before the captions are written, so a run can be busy for
several minutes after it. Setting such a row to `failed` can post the image twice. The interval above is the
default `PUBLISH_LEASE_TTL_SECONDS` (600); use a longer one if that setting is higher.

### Removed

- 2026-09-19 (#137): the password admin login is removed: the `web_admin_pw` env var, `POST /api/admin/login`, `verify_admin_password` and `WEB_LOGIN_BACKOFF_CAP_SECONDS` no longer exist. Auth0 is the only admin login; admin cookies minted by the old password route are rejected. Analyze, publish, keep, remove and delete now always require the Auth0 admin cookie: a `WEB_AUTH_TOKEN`/Basic header alone gets 503 (no Auth0 configured) or 403 (no admin cookie), and a tenant without Auth0 gets 403. `WEB_ALLOW_UNAUTHENTICATED` no longer opens these routes either.
  **Operator step on rollout:** nothing reads `web_admin_pw` any more, but a value left on an existing
  instance is a live-looking credential; config vars are set per instance by the orchestrator or an
  operator, so the stale value lingers until removed. Run `heroku config:unset web_admin_pw` (or the
  equivalent) on each instance once this is deployed.

### 2.3 INI Schema (REMOVED — historical reference only)

> The INI path was deleted in #97 stage 4. The schema below is kept only to help
> migrate old `*.ini` files to the JSON env vars in section 2.4/3. The `[Dropbox]` section name is
> historical: Dropbox is no longer supported and only its folder settings carry over (to `STORAGE_PATHS`).

**Note:** The config parser supports inline comments with `;` or `#`. Values are automatically stripped of trailing comments.

```ini
[Dropbox]
image_folder = /Photos/to_post
archive = archive
; Optional curation subfolders (relative to image_folder)
folder_keep = approve
folder_remove = remove          ; legacy configs may still use folder_reject

[Content]
hashtag_string = #photography #portrait   ; Note: ignored for Email/FetLife in V2
archive = true
debug = false

[openAI]
; Recommended: Separate models for optimal quality/cost balance
vision_model = gpt-4o           ; High-quality vision analysis
caption_model = gpt-4o-mini     ; Cost-effective caption generation

; OR use legacy single model (backward compatible):
; model = gpt-4o-mini           ; Use same model for both tasks

; Defaults now come from ai_prompts.yaml (#138): the persona under caption.system,
; the multi-platform brief under caption.role, and the single-platform one under
; caption.role_single. A tenant system_prompt replaces the persona; the
; banned-constructions rules under caption.rules are appended to it either way,
; so setting your own persona does not lose them.
system_prompt = You write as ...  ; your own persona; rules are appended
role_prompt = Write one caption per platform below about this photograph.

; Stable-Diffusion sidecar (optional, defaults shown)
sd_caption_enabled = true
; no effect since PUB-058, still accepted:
sd_caption_single_call_enabled = true
; sd_caption_model = gpt-4o-mini
; sd_caption_system_prompt = You are a fine-art photography curator...
; sd_caption_role_prompt = Write two outputs (caption, sd_caption) as JSON:

[Email]
sender = me@gmail.com
recipient = someone@example.com
smtp_server = smtp.gmail.com
smtp_port = 587
; FetLife email behavior (caption placement and subject prefix)
caption_target = subject         ; subject | body | both
subject_mode = normal            ; normal | private | avatar
; Confirmation back to sender with tags
confirmation_to_sender = true
confirmation_tags_count = 5
confirmation_tags_nature = short, lowercase, human-friendly topical nouns; no hashtags; no emojis
```

## 3. OpenAI Model Selection (v2.1+)

Models are set in the `OPENAI_SETTINGS` JSON env var. Both keys are optional:

```bash
OPENAI_SETTINGS={"vision_model": "gpt-6-luna", "caption_model": "gpt-6-luna"}
```

| Key | Default | Request shape |
|-----|---------|---------------|
| `vision_model` | `gpt-6-luna` | Reasoning effort `low`, `max_completion_tokens` (PUB-095) |
| `caption_model` | `gpt-6-luna` | Reasoning effort `none`, `temperature` kept (PUB-095) |

- The defaults are declared once, in `config/schema.py` (`DEFAULT_VISION_MODEL`,
  `DEFAULT_CAPTION_MODEL`); the env loader reads them from there.
- The API key is the flat `OPENAI_API_KEY` env var. Never put it in the `OPENAI_SETTINGS` JSON; an
  `api_key` key there is ignored.
- A legacy single `model` key in `OPENAI_SETTINGS` is ignored. An operator who set only `model` was
  already running on the defaults.
- Vision and caption models stay separately configurable. An explicit `null` or `""` fails
  validation.
- Vision quality of `gpt-6-luna` was not measured against the previous vision default; caption
  quality and cost were compared in PUB-095.
- Prices: [OPENAI_PRICING.md](../07_AI/OPENAI_PRICING.md).

### Upgrade note: new defaults (PUB-129)

From PUB-129, both built-in defaults are `gpt-6-luna` (vision at reasoning effort `low`, caption at
`none`). The previous defaults are retiring models that stop working in the OpenAI API on
2027-01-14.

- Explicitly configured models are unaffected: a `vision_model`, `caption_model` or
  `sd_caption_model` you set (in `OPENAI_SETTINGS` or from the orchestrator) is used as given.
- Only a deployment that sets no model changes. To keep a model of your own choosing, pin both:

  ```bash
  OPENAI_SETTINGS={"vision_model": "<vision model id>", "caption_model": "<caption model id>"}
  ```

- Image catalog: rows written by a default-reliant deployment carry the old vision model as
  `model_version`, so the next catalog sync marks every one outdated and re-analyses (and bills)
  every image. Pin `vision_model` to the model the rows were written with to keep them, or budget a
  full re-sync at the per-image rate in [OPENAI_PRICING.md](../07_AI/OPENAI_PRICING.md) section 3.
  Orchestrated production already writes `gpt-6-luna` rows.
- A pinned retiring model stops working on 2027-01-14; there is no automatic fallback to another
  model.

## 4. Stable‑Diffusion Caption Sidecar (v2.4+)

Generate an additional fine‑art, PG‑13 training caption and write `<image>.txt` next to the image. On archive, the sidecar moves with the image.

```ini
[openAI]
sd_caption_enabled = true                 ; Master switch (default: true)
sd_caption_single_call_enabled = true     ; Accepted, no effect since PUB-058
sd_caption_model = gpt-6-luna             ; Accepted, never called since PUB-058
sd_caption_system_prompt = ...            ; Accepted, no effect since PUB-058
sd_caption_role_prompt = ...              ; Accepted, no effect since PUB-058

[CaptionFile]
; Phase 2 extended contextual metadata in sidecar (PG-13, artistic/contextual)
extended_metadata_enabled = false
```

Behavior:
- When enabled, the vision call also writes the SD caption; no separate call is made for it.
- Sidecar write is skipped in preview/dry/debug modes and does not block publishing.
- SD caption file (`<image>.txt`) format:
  - **One line only**: the `sd_caption` text (no metadata)
  - Overwritten on re-processing

## 5. Validation Rules (Pydantic)

- `STORAGE_PATHS.root` must start with `/`; no path may contain `..`
- `OPENAI_API_KEY` must start with `sk-`
- Model names (`vision_model`, `caption_model`) must be non-empty printable ASCII with no whitespace; no
  prefix allow-list (`config/schema.py` `validate_model_names`, #81)
- If Telegram enabled, both token and channel ID are required
- Feature toggle values must be valid booleans (`true/false/1/0/yes/no/on/off`)
- Keep/remove folder names must not contain path separators or `..`
- SMTP port int in {25,465,587}; default 587
- archive/debug booleans parsed strictly
- Email caption placement validation:
  - caption_target ∈ {subject, body, both}
  - subject_mode ∈ {normal, private, avatar}

## 6. Preview Mode (v2.2+)

Test your configuration without publishing or modifying anything:

```bash
# Preview (configuration comes from the environment)
make preview-v2

# Or direct command
PYTHONPATH=publisher_v2/src uv run python publisher_v2/src/publisher_v2/app.py --preview

# Preview specific image
PYTHONPATH=publisher_v2/src uv run python publisher_v2/src/publisher_v2/app.py \
  --select image.jpg \
  --preview
```

**Preview Mode Guarantees:**
- ✅ Full AI pipeline runs (vision + caption)
- ✅ Human-readable output showing all details
- ✅ No content published to any platform
- ✅ No images moved/archived in storage
- ✅ No state/cache updates
- ✅ Can preview same image multiple times

---

## 7. Configuration Reference Summary

| Layer | Source | Scope | Example |
|-------|--------|-------|---------|
| **Secrets** | `.env` only | Credentials | `OPENAI_API_KEY`, `R2_SECRET_ACCESS_KEY` |
| **Dynamic** | Environment or orchestrator | Runtime toggles | `FEATURE_PUBLISH`, `CONTENT_SETTINGS` |
| **Static** | YAML files | Prompts, limits, text | `ai_prompts.yaml`, `web_ui_text.en.yaml` |

### Configuration Load Order

1. **Environment variables** loaded from `.env` (if present)
2. **JSON-valued variables** (`STORAGE_PATHS`, `PUBLISHERS`, ...) parsed and validated
3. **Static config YAMLs** loaded from `config/static/` (or `$PV2_STATIC_CONFIG_DIR`)
4. **Pydantic validation** applied to all layers
5. **Secrets** extracted from environment only
6. **ApplicationConfig** instance created with all three layers

### Caption prompt keys in `ai_prompts.yaml` (#138)

| Key | Role |
|---|---|
| `caption.system` | The persona. A tenant `OPENAI_SETTINGS.system_prompt` replaces it. |
| `caption.rules` | Banned constructions. **Appended to whichever persona is in force**, so a tenant that writes its own persona keeps them. |
| `caption.role` | The brief used when several platforms are written in one call. |
| `caption.role_single` | The brief used by the single-platform fallbacks, which send one `Platform=` line. |
| `platform_captions.<p>.closing` | `question`, `statement` or `any`. When set, the "recent closing pattern to avoid" constraint is skipped — a mandated closing cannot also be forbidden. |
| `platform_captions.<p>.examples` | **Not supported.** Stripped with a warning; the tenant voice profile is the only source of examples. |

### AI limits in `service_limits.yaml` (PUB-105)

| Key | Meaning | Default |
|---|---|---|
| `ai.rate_per_minute` | OpenAI calls per minute; `AI_RATE_PER_MINUTE` overrides it | 120 |
| `ai.caption_candidates` | Caption drafts per photo, 1 to 5. Above 1, drafts that break a persona rule are rejected and one is kept (see `07_AI/AI_PROMPTS_AND_MODELS.md` §8.3). An override directory whose `service_limits.yaml` leaves the key out gets 1 | 3 |

### Telegram timeouts in `service_limits.yaml` (PUB-109)

Seconds, each per socket operation. Keep them below `PUBLISH_TIMEOUT_SECONDS`, which limits the whole
send. A short read timeout makes more posts end as "delivery unconfirmed".

| Key | Limits | Default |
|---|---|---|
| `telegram.connect_timeout_seconds` | opening the connection | 10 |
| `telegram.read_timeout_seconds` | waiting for the answer | 60 |
| `telegram.write_timeout_seconds` | sending a request without a file | 30 |
| `telegram.media_write_timeout_seconds` | uploading the photo | 60 |
| `telegram.pool_timeout_seconds` | waiting for a free connection | 5 |

### Best Practices

✅ **DO:**
- Keep secrets in `.env` (never commit)
- Use environment vars for feature toggles
- Edit YAML files for prompt tuning and i18n
- Override static config dir for per-environment customization
- Use the JSON-valued variables for deployment-specific folders and platform enablement

❌ **DON'T:**
- Put secrets in YAML files
- Hard-code prompts or UI text in Python/HTML
- Edit static YAML defaults directly (override with custom dir instead)
- Change feature flags in code (use env vars)

---

## 8. V2 Env-First Configuration (Feature 021)

**Version 2.7+** introduces a **env-first configuration model** that consolidates INI-based settings into structured JSON environment variables. This aligns with the future Orchestrator API contract (Epic 001) while maintaining backward compatibility.

### 8.1 Why Env-First?

- **Single source of truth**: All runtime config in one place (`.env` or platform config vars)
- **Heroku/container friendly**: No need for INI file bootstrap
- **Auditable secrets**: Secrets remain flat env vars, separate from grouped settings
- **Future-ready**: Matches the Orchestrator API's database-backed config model

### 8.2 New JSON Environment Variables

| Variable | Purpose | Required |
|----------|---------|----------|
| `STORAGE_PATHS` | Storage folder configuration | For env-first mode |
| `PUBLISHERS` | Publisher array (telegram, fetlife) | For env-first mode |
| `EMAIL_SERVER` | SMTP configuration (for email publishers) | If email publisher used |
| `OPENAI_SETTINGS` | AI model settings | Yes (`{}` is valid; every key is optional) |
| `CAPTIONFILE_SETTINGS` | Caption file metadata options | No |
| `CONFIRMATION_SETTINGS` | Email confirmation behavior | No |
| `CONTENT_SETTINGS` | Hashtags, archive, debug flags | No |

### 8.3 Example: Minimal Env-First Configuration

```bash
# Secrets (flat env vars)
OPENAI_API_KEY=sk-xxx
R2_ACCESS_KEY_ID=xxx
R2_SECRET_ACCESS_KEY=xxx
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_BUCKET_NAME=xxx
TELEGRAM_BOT_TOKEN=123456:ABC-xxx

# JSON env vars
STORAGE_PATHS={"root": "/Photos/MySocialMedia"}
PUBLISHERS=[{"type": "telegram", "channel_id": "@my_channel"}]
OPENAI_SETTINGS={}
```

### 8.4 Example: Full FetLife/Email Configuration

```bash
# Secrets
OPENAI_API_KEY=sk-xxx
R2_ACCESS_KEY_ID=xxx
R2_SECRET_ACCESS_KEY=xxx
R2_ENDPOINT_URL=https://<account-id>.r2.cloudflarestorage.com
R2_BUCKET_NAME=xxx
EMAIL_PASSWORD=your-app-password

# JSON env vars
STORAGE_PATHS={"root": "/Photos/MySocialMedia", "archive": "sent", "keep": "favorites", "remove": "trash"}
PUBLISHERS=[{"type": "fetlife", "recipient": "user@fetlife.com", "caption_target": "subject", "subject_mode": "normal"}]
EMAIL_SERVER={"sender": "mybot@gmail.com", "smtp_server": "smtp.gmail.com", "smtp_port": 587}

# Optional (#97 stage 3): "use_tls" (default true) and "smtp_username"
# (login user; defaults to sender). Port 465 uses implicit TLS (use_tls ignored);
# any other port uses STARTTLS and requires use_tls true (false is refused with
# "SMTP requires TLS: enable use_tls or use port 465"). The server certificate
# and host name are verified. Orchestrator mode maps email_server.use_tls /
# email_server.username to the same fields. SMTP socket timeout comes from
# service_limits.yaml smtp.timeout_seconds (fallback 30s).
CONFIRMATION_SETTINGS={"confirmation_to_sender": true, "confirmation_tags_count": 5}
CONTENT_SETTINGS={"archive": true, "debug": false}
```

### 8.5 Precedence Order

The JSON env vars (`STORAGE_PATHS`, `PUBLISHERS`, `EMAIL_SERVER`, ...) are the only source in standalone
mode. One older form is still read: without `EMAIL_SERVER`, the mail server comes from `SMTP_SERVER` and
`SMTP_PORT`. INI files were removed in #97 stage 4; section 9.1 lists where each INI field went.

---

## 9. Migration Guide {#migration}

### 9.1 From INI to Env-First

| INI Section | INI Field | New Env Var |
|-------------|-----------|-------------|
| `[Dropbox]` | `image_folder` | `STORAGE_PATHS.root` |
| `[Dropbox]` | `archive` | `STORAGE_PATHS.archive` |
| `[Dropbox]` | `folder_keep` | `STORAGE_PATHS.keep` |
| `[Dropbox]` | `folder_remove` | `STORAGE_PATHS.remove` |
| `[Content]` | `telegram=true` | `PUBLISHERS` array with `{"type": "telegram", ...}` |
| `[Content]` | `fetlife=true` | `PUBLISHERS` array with `{"type": "fetlife", ...}` |
| `[Content]` | `hashtag_string` | `CONTENT_SETTINGS.hashtag_string` |
| `[Content]` | `archive` | `CONTENT_SETTINGS.archive` |
| `[Content]` | `debug` | `CONTENT_SETTINGS.debug` |
| `[Email]` | `sender` | `EMAIL_SERVER.sender` |
| `[Email]` | `smtp_server` | `EMAIL_SERVER.smtp_server` |
| `[Email]` | `smtp_port` | `EMAIL_SERVER.smtp_port` |
| `[Email]` | `recipient` | `PUBLISHERS[].recipient` (in fetlife entry) |
| `[Email]` | `caption_target` | `PUBLISHERS[].caption_target` (in fetlife entry) |
| `[Email]` | `subject_mode` | `PUBLISHERS[].subject_mode` (in fetlife entry) |
| `[Email]` | `confirmation_*` | `CONFIRMATION_SETTINGS.*` |
| `[openAI]` | `vision_model` | `OPENAI_SETTINGS.vision_model` |
| `[openAI]` | `caption_model` | `OPENAI_SETTINGS.caption_model` |
| `[openAI]` | `system_prompt` | `OPENAI_SETTINGS.system_prompt` |
| `[openAI]` | `sd_caption_*` | `OPENAI_SETTINGS.sd_caption_*` |
| `[CaptionFile]` | `*` | `CAPTIONFILE_SETTINGS.*` |

### 9.2 Step-by-Step Migration

1. **Copy** `dotenv.v2.example` to `.env`
2. **Set secrets** (OpenAI, publisher-specific) and the `R2_*` storage variables (section 1)
3. **Build STORAGE_PATHS** from the folder settings in your old `[Dropbox]` section
4. **Build PUBLISHERS** from `[Content]` toggles + publisher sections
5. **Build EMAIL_SERVER** from `[Email]` (if using email publisher)
6. **Set optional settings** (CONTENT_SETTINGS, CAPTIONFILE_SETTINGS, etc.)
7. **Test** with preview mode: `make preview-v2`
8. **Remove** INI file dependency once validated

### 9.3 Heroku Migration

For Heroku apps using `FETLIFE_INI`:

#### Quick Start (Minimal Config Vars)

Set these three required JSON config vars to enable env-first mode and the `R2_*` storage variables (section 1), plus `WEB_TRUST_FORWARDED_FOR=true` for the web UI:

```bash
# Required for env-first mode
heroku config:set STORAGE_PATHS='{"root": "/Photos/MySocialMedia"}' -a YOUR_APP
heroku config:set PUBLISHERS='[{"type": "fetlife", "recipient": "user@fetlife.com"}]' -a YOUR_APP
heroku config:set OPENAI_SETTINGS='{}' -a YOUR_APP

# Required on every Heroku app for the web UI (#129): without it every browser POST under /api
# returns 403 "CSRF check failed". Do not set FORWARDED_ALLOW_IPS; it is not used (see §10.2).
heroku config:set WEB_TRUST_FORWARDED_FOR=true -a YOUR_APP

# If using email/FetLife publisher
heroku config:set EMAIL_SERVER='{"sender": "bot@gmail.com", "smtp_server": "smtp.gmail.com", "smtp_port": 587}' -a YOUR_APP
```

#### Migration Steps

1. **Set new config vars** on a canary app (keep `FETLIFE_INI` initially for safety)
2. **Validate**:
   - `/health` returns 200
   - Web UI loads
   - "Random image" works (storage access)
   - Admin login works
3. **Check logs** for `Config source: env_vars` (not deprecation warnings)
4. **Remove legacy config vars**:
   ```bash
   heroku config:unset FETLIFE_INI CONFIG_PATH -a YOUR_APP
   heroku ps:restart -a YOUR_APP
   ```
5. **Validate again** — app should work without INI
6. **Roll out** to remaining pipeline apps (batch 5-10 at a time)

#### Procfile Update

Once all apps are migrated, update your Procfile:

**Old (INI-based):**
```
web: bash -lc 'mkdir -p configfiles && printf "%s\n" "$FETLIFE_INI" > configfiles/fetlife.ini && PYTHONPATH=publisher_v2/src uvicorn publisher_v2.web.app:app --host 0.0.0.0 --port $PORT'
```

**New (env-first):**
```
web: PYTHONPATH=publisher_v2/src uvicorn publisher_v2.web.app:app --host 0.0.0.0 --port $PORT
```

#### Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `ConfigurationError: Either config_file_path...` | Missing required JSON env var | Set `STORAGE_PATHS`, `PUBLISHERS`, `OPENAI_SETTINGS` |
| `Invalid JSON in X` | Malformed JSON | Validate at jsonlint.com |
| Publishing fails | Missing publisher secret | Set `TELEGRAM_BOT_TOKEN` or `EMAIL_PASSWORD` |

See [Story 021-07: Heroku Pipeline Migration](../08_Epics/004_deployment_ops_modernization/021_config_env_consolidation/stories/07_heroku_pipeline_migration/021_07_heroku-pipeline-migration.md) for complete reference including all config var examples.

---

## 10. Orchestrator-Sourced Runtime Configuration (Epic 001)

This section explains **which configuration must live on the dyno** vs what is expected to be delivered **on demand** by the orchestrator in the multi-tenant runtime (Epic 001).

### 10.1 Operating modes (important)

- **Multi-tenant (orchestrator runtime / Epic 001, Feature 022)** (**default production mode**):
  - Dyno env vars contain only **global** settings + service auth (no per-tenant secrets).
  - Per-request, Publisher resolves tenant by host and fetches **runtime config** and **credentials** from the orchestrator.
- **Single-tenant (env-first / Feature 021)**: dyno env vars only (JSON groupings like `PUBLISHERS`, `STORAGE_PATHS`, etc.). Useful for local/dev and single-tenant deployments.
- *(Historical: a single-tenant INI mode existed until #97 stage 4 removed it. `--config` is still accepted for compatibility but the file is ignored.)*

### 10.2 Dyno-required environment variables (global, not per-tenant)

These must be configured on the single multi-tenant dyno fleet.

#### A) Orchestrator connectivity (service-to-service)

| Variable | Purpose |
|----------|---------|
| `ORCHESTRATOR_BASE_URL` | Base URL for orchestrator service API (no trailing slash) |
| `ORCHESTRATOR_SERVICE_TOKEN` | Bearer token for calling orchestrator `/v1/*` endpoints (secret; never log) |

See: `docs_v2/02_Specifications/ORCHESTRATOR_SERVICE_API_INTEGRATION_GUIDE.md` (Sections 1–2).

#### B) Global settings (platform-level)

| Variable | Purpose |
|----------|---------|
| `PV2_STATIC_CONFIG_DIR` (optional) | Override static YAML config directory for fleet-wide prompt/text tuning. `caption.system` is the persona, `caption.rules` is appended to whichever persona is in force, `caption.role`/`caption.role_single` are the multi- and single-platform briefs, and a leftover `examples:` key is stripped with a warning (#138) |

#### C) Web UI & Admin (Auth0 + HTTP auth)

In multi-tenant mode, the web UI still needs a consistent security posture per `.cursor/rules/20-web-ui-admin-security.mdc`.

| Variable(s) | Purpose |
|------------|---------|
| `WEB_AUTH_TOKEN` **or** `WEB_AUTH_USER`/`WEB_AUTH_PASS` | API-level auth gate for web endpoints |
| `AUTH0_DOMAIN`, `AUTH0_CLIENT_ID`, `AUTH0_CLIENT_SECRET`, `AUTH0_CALLBACK_URL` | Auth0 OIDC login (Feature 020) |
| `ADMIN_LOGIN_EMAILS` (or `AUTH0_ADMIN_EMAIL_ALLOWLIST`) | Admin allowlist |
| `WEB_SESSION_SECRET` | Session signing secret |
| `WEB_ADMIN_COOKIE_TTL_SECONDS` | Admin cookie TTL (server-enforced clamp) |
| `WEB_TRUST_FORWARDED_FOR` | Set `true` on Heroku so per-IP rate limits key on the rightmost `X-Forwarded-For` entry (the router-appended real client IP) and CSRF/Auth0 read the scheme from `X-Forwarded-Proto`. **Required on Heroku** (#129) |

**Heroku proxy headers (#129).** Heroku's router is not a loopback peer, so uvicorn's own proxy-header handling (`--proxy-headers`, trusted peers from `FORWARDED_ALLOW_IPS`, default `127.0.0.1`) never rewrites the request scheme there, and the `Procfile` deliberately does not pass `--forwarded-allow-ips="*"`. `FORWARDED_ALLOW_IPS` is **not used**; do not set it. The one env var Heroku requires for proxy headers is:

```bash
heroku config:set WEB_TRUST_FORWARDED_FOR=true -a YOUR_APP
```

**Do not set this flag unless a proxy really is in front of the app.** With it
set on a directly exposed instance there is no proxy value to disagree with,
so whatever the client sends is the only value present and is trusted — the
scheme becomes "whatever the caller claims". That is the flag's documented
contract rather than a defect in the parsing, and no parsing rule can detect
it; the blast radius is the scheme half of the CSRF same-origin comparison
(the host half is still the real `Host` header) and the localhost branch of
the Auth0 callback.

If the flag is missing on a dyno the app now says so once at startup
(`forwarded_headers_untrusted_on_heroku`), and a CSRF rejection caused by it
carries a `hint` naming the flag — the plain "cross-origin Origin" reason on
its own points at the browser rather than at the proxy.

**Double proxy (Cloudflare in front of Heroku).** `X-Forwarded-Proto` is
honoured only when every value it carries agrees. No position in a disagreeing
list is trustworthy: if a client sends `X-Forwarded-Proto: https` and a proxy
appends its own `http`, the leftmost entry is the client's forgery, so the app
falls back to the connection's scheme instead of guessing.

With Cloudflare's SSL mode set to **Flexible**, Cloudflare terminates TLS and
connects to Heroku over plain HTTP. The forwarded values then genuinely
disagree (`https` from Cloudflare, `http` for the hop Heroku saw), the scheme
falls back to `http`, and the 403 returns while the browser's `Origin` is
`https://…`. `WEB_TRUST_FORWARDED_FOR` does not fix it, because the header is
telling the truth about a downgraded hop. Use **Full** or **Full (strict)**,
where both hops are HTTPS, the values agree, and the scheme resolves to
`https`. Where the chain appends its value, that 403 is logged with a `hint`
naming the disagreement rather than the generic cross-origin reason. Where the
nearest proxy overwrites instead, the header simply agrees on `http`, the
scheme resolves to `http` and the 403 carries no hint — the app cannot tell
that case apart from a genuinely plain-HTTP deployment.

### 10.3 Orchestrator-delivered runtime config (non-secret)

Publisher expects these values to come from the orchestrator **runtime config** endpoint (cached by TTL).
**Note:** Publisher prefers **POST** for runtime lookup (Feature 022), with **GET fallback** on 405.

- **`features`**: publish/analyze/keep/remove/auto_view toggles
- **`storage`**: provider + paths + `credentials_ref`
- **Schema v2 (Feature 022)** also includes the env-first “parity” blocks (all **non-secret**):
  - **`publishers[]`**: publisher configs (e.g., telegram channel id, fetlife recipient)
  - **`email_server`**: SMTP server settings (**no password**, only `password_ref`)
  - **`ai`**: AI settings (**no API key**, only `credentials_ref`)
  - **`captionfile`**: caption file settings
  - **`confirmation`**: confirmation behavior settings
  - **`content`**: archive/debug/hashtags and related content settings

### 10.4 Orchestrator-delivered credentials (secrets)

Publisher expects secrets to be returned only via `POST /v1/credentials/resolve`:

- **Storage provider secrets** (managed storage access key pair, with its endpoint and bucket)
- **Publisher secrets** (e.g., Telegram bot token, Email password)
- **AI provider secrets** (e.g., OpenAI API key)

Secrets must never be embedded in runtime config payloads and must never be persisted to disk by Publisher.

### 10.5 Reference links

- Epic 001: `docs_v2/08_Epics/001_multi_tenant_orchestrator_runtime_config/001_single-dyno_multi-tenant_domain-based_runtime-config.md`
- Orchestrator integration guide: `docs_v2/02_Specifications/ORCHESTRATOR_SERVICE_API_INTEGRATION_GUIDE.md`
- Feature 022 (schema v2 integration): `docs_v2/08_Epics/001_multi_tenant_orchestrator_runtime_config/022_orchestrator_schema_v2_integration/022_feature.md`
- Orchestrator GUI validation contract (canonical field reference): `docs_v2/02_Specifications/ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md`

## See Also

- [Feature 012: Central Config & i18n](../08_Epics/004_deployment_ops_modernization/012_central_config_i18n_text/012_feature.md)
- [i18n Activation Summary](../08_Epics/004_deployment_ops_modernization/012_central_config_i18n_text/stories/01_implementation/ACTIVATION_SUMMARY.md)
- [Feature 021: Config Env Consolidation](../08_Epics/004_deployment_ops_modernization/021_config_env_consolidation/021_feature.md)
- [Architecture Documentation](../03_Architecture/ARCHITECTURE.md)
