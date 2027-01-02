# User Flows — Social Media Publisher V2

Version: 3.0
Last Updated: January 2, 2027

## 1. CLI / Scheduled Flows

### 1.1 Post Now
1. Operator invokes the CLI.
2. System loads config from the environment (see `SPECIFICATION.md` §2), validates it, initializes storage/AI/publisher adapters.
3. Selects an image from managed storage, deduplicated via the storage content hash (ETag) when available, else local SHA256. Images that every enabled platform already has are passed over; when none is left, the run ends as `nothing_left_to_publish` with exit code 3 (PUB-054).
4. Analyzes (vision) and captions: three drafts, each with one caption per enabled platform. Drafts that break a persona rule are rejected and the best remaining one is kept (see `AI_PROMPTS_AND_MODELS.md` §8.3).
5. Publishes to all enabled platforms in parallel; one platform failing/timing out never blocks the others.
6. Persists "posted" state, then archives the source image when every enabled platform has the post (and archiving is on, and not in debug). After a partial publish the image stays, and the next run that picks it sends only the platforms that failed.
7. Saves the published captions to the caption-history store (for future anti-repetition context) and prints a summary with per-platform results.

### 1.2 Scheduled Post
1. Cron/systemd triggers the CLI entrypoint on a schedule.
2. Same as Post Now; logs written to file (rotation configured) instead of stdout.

### 1.3 Dry Run (`--dry-publish`)
1. Same as Post Now through caption generation.
2. Skips actual platform publish calls and skips archive.
3. Writes no sidecar and stores no captions; logs as usual. Returns success if the pipeline executed without a fatal error.

### 1.4 Preview Mode (`--preview`)
1. Same as Post Now through AI vision analysis and caption generation (real AI calls — this is not a mock).
2. Skips publish and archive entirely; skips sidecar write, DB caption-history save, and posted-state update.
3. Displays human-readable output: image details, full vision analysis (all expanded fields when present), per-platform captions, email subject/placement.
4. No state changes anywhere — managed storage, local cache files, and the caption-history DB are all untouched. R2 storage-ops metering still flushes (preview reads incur real R2 request costs even though nothing is mutated).
5. Safe to run repeatedly against the same image to iterate on config/prompts.

### 1.5 Manual Selection (`--select filename.jpg`)
- Targets a specific file by name instead of the random pick; the rest of the pipeline (analyze → caption → publish → archive) proceeds normally for that file.
- It bypasses **random selection**, not the **already-published check** (#139). Without a database, a file whose content hash is already recorded as posted exits 1 with `Already published: <filename>`, and the web UI returns 409. With a database, only the platforms that do not have the post yet are sent; when all have it, nothing is sent and the image is archived (when archiving is on). This is what stops a double-click or a repeated run from posting the same image twice.
- `--preview` and `--dry-publish` are exempt and always run, since neither publishes or archives.
- **Recovery, no database (standalone mode only):** the posted hashes live in `posted.json` under `$XDG_CACHE_HOME/publisher_v2` (default `~/.cache/publisher_v2/posted.json`); delete the image's SHA256 entry and re-run. `--preview` prints the hash without touching any state.
- **Recovery, with a database:** the per-platform publish rows hold the state; a `failed` row is re-leased by the next run automatically, and a `published` row is deliberately never re-published on its own. An image whose rows were set to `published` by hand is not finished by the next automatic run: finish it by name (`--select`) or with the finish button on the page.

## 2. Web Admin — Authentication

### 2.1 Auth0 Login (PUB-020, primary path)
1. Admin opens the web UI and clicks "Admin Login".
2. Redirected to Auth0 Universal Login (SSO honored if an Auth0 session already exists elsewhere).
3. On successful authentication, Publisher checks the verified email against the `ADMIN_LOGIN_EMAILS` allowlist (ignoring whitespace).
4. Match → redirected to `/` with the server-enforced `pv2_admin` session cookie (TTL clamped by `WEB_ADMIN_COOKIE_TTL_SECONDS`, default 3600s). No match → redirected to `/` with a "Permission Denied" message; no cookie is set.
5. Session expiry requires re-authentication through the same flow.
6. Each request checks the cookie's email against the Auth0 admin allowlist currently in force, so an email removed from the allowlist loses admin access on its next request.
7. All auth events (`auth_login_start`, `auth_login_success`, `auth_login_denied`, `auth_logout`) are structured-logged for audit.

### 2.2 Legacy Bearer/Basic Auth (CLI/script automation, unaffected by Auth0)
- `WEB_AUTH_TOKEN` (Bearer) or `WEB_AUTH_USER`/`WEB_AUTH_PASS` (Basic) gate mutating API calls independent of the browser session — used by scripts/automation, not the interactive admin UI.

### 2.3 Anonymous Viewing (`FEATURE_AUTO_VIEW=true`, optional)
- When enabled, unauthenticated visitors can view a random image (`GET /api/images/random` and thumbnails) but cannot analyze, publish, curate, or manage the library — every mutating endpoint still requires an admin session or Bearer/Basic auth.

## 3. Web Admin — Browse / Review / Publish

1. Admin opens `GET /`; UI loads feature flags (`/api/config/features`) and i18n text. (The UI does not call `/api/config/publishers`; that endpoint is kept for machine clients.)
2. UI fetches images for the grid: the library listing (`/api/library/objects`, sortable/filterable, PUB-032).
3. Two navigation modes (PUB-019), remembered in `localStorage`:
   - **Publish Mode** (default): swipe left / "Next" loads a new random image; swipe right / "Previous" is disabled (there is no meaningful "previous" for a random stream).
   - **Review Mode**: images load in alphanumeric filename order; swipe left/right or Next/Previous step forward/back through the sorted list; an "Image X of Y" position indicator is shown.
4. Admin selects an image to view details (thumbnail loads first for speed, PUB-018; full-size on demand).
5. Admin may run analyze/caption (`POST /api/images/{filename}/analyze`), publish (`POST /.../publish`), or curate:
   - **Keep** (`POST /.../keep`) — moves the image + sidecars to the keep subfolder.
   - **Remove** (`POST /.../remove`) — moves the image + sidecars to the remove subfolder.
   - **Delete** (`POST /.../delete`, admin only, gated by `delete_enabled`, off by default) — permanently deletes the image + sidecars; irreversible.
   - **Analyze** shows the captions stored with the image when there are any, without an AI call; **Regenerate** asks the AI for new ones. When no new caption is usable, the stored ones stay.
   - When no draft passed every rule, the best one is still shown, and the activity line names the platform and the broken rule (PUB-139). The note belongs to that one answer and is not stored.
6. When every enabled platform has the post and archiving is enabled, the image is archived/moved together with its sidecars in the same operation. After a partial publish it stays, and the page shows the state per platform (PUB-110).
7. Admin can view/edit their voice-profile examples (`GET`/`POST /api/config/voice-profile`) used for brand-voice-matched caption generation when `voice_matching_enabled` is on.

## 4. Web Admin — Library Management

1. Admin uploads one or more images via the grid toolbar; UI shows a client-side upload queue with per-file progress, client-side rate limiting to stay under the server's upload rate limit, and automatic retry on `429` (PUB-036).
2. While uploads are actively processing, the UI disables controls that would abandon uploads and warns on tab close (PUB-042).
3. Admin can delete objects: single delete via the per-thumbnail control, or multi-select + bulk delete with one confirmation (client-side loop over the single-delete endpoint, reusing the upload-queue progress pattern, PUB-037).
4. Admin can move objects between logical folders (root/keep/remove/archive) via `POST /api/library/objects/{filename}/move`.
5. Admin can filter by filename and sort by name/date/size (PUB-032), and choose the grid page size (10/25/50/100, remembered across sessions, PUB-044).

## 5. Secondary Flows
- **Re-queue on partial failure**: if some platforms fail, the image is not archived. The next scheduled or manual run that picks it sends only the failed platforms, with the captions of the first run. An unconfirmed delivery is never sent again on its own: the operator checks it and answers on the page (PUB-109, PUB-110). Without a database a partly published image counts as posted and is not picked again.
- **Model lifecycle warnings**: if a configured OpenAI model is approaching deprecation (orchestrator-delivered advisory metadata, PUB-040), a structured warning is logged at config load — this is observability only and never blocks a run.

## 6. Error Handling and Recovery
- Transient API errors (OpenAI, managed storage, SMTP, Telegram, orchestrator): retry with exponential backoff; permanent errors (bad request, auth failure, malformed response) fail fast without burning the retry budget.
- Platform hard failures during publish: recorded as a per-platform error result; every other enabled platform still runs to completion.
- Usage-metering call failures (`POST /v1/billing/usage`): logged and swallowed; never fail the underlying workflow.
- Configuration validation failure: exits early (CLI) or fails health-check (web) with an actionable message; never partially initializes.
- Orchestrator unavailable (5xx/timeout) on runtime-config or credential-resolve calls: treated as a transient dependency failure — retried with backoff, then surfaced as a service error rather than falling back to stale/incorrect tenant config.

## 7. UX and CLI Reference
CLI flags:
- `--config path` (accepted but ignored since #97 stage 4; configuration comes from the environment)
- `--env path/to/.env` (optional; defaults to `.env` in the working directory)
- `--debug` (overrides `content.debug` to `true` for this run)
- `--select filename.jpg` (manual target instead of random/dedup selection)
- `--dry-publish` (run the full pipeline but skip actual platform publish and archive)
- `--preview` (side-effect-free preview; see §1.4)
- `--tenant name` (tenant whose caption history and publish records the run reads and writes (default `default`; a blank value counts as not given). When the database holds rows for other tenants, the CLI requires it and otherwise exits with code 2 before doing any work; it also exits with code 2 when it cannot query the database for that check.)
- Exit codes: 0 posted, 1 failed, 2 tenant refused, 3 nothing left to publish (see `CONFIGURATION.md`)
