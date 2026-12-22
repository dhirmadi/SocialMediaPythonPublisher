# PUB-131: Image Catalog With a Batch Backfill

| Field | Value |
|-------|-------|
| **ID** | PUB-131 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | L |
| **Status** | In Progress (phase 1 live, backfill done; phase 2 open; phase 3 parked) |
| **Dependencies** | Production vision model is gpt-6-luna (orchestrator AI_05); PUB-129 for local defaults |

## User Story

As the owner, I want every image in my library analysed once, with the result stored in a catalog
and fixed labels for location, rope, pose and intensity, so that I have the foundation to plan the
order of my daily posts instead of leaving it to a random pick.

## Problem

The app picks the image at random:
- the CLI publish uses `random.shuffle` (`core/workflow.py:171`, `:261`)
- the web UI's random image uses `random.choice` (`web/service.py:645-665`)

There is no scheduler in the repo. Publishing is started from the web UI or by an external cron
running the CLI. The app publishes to Telegram and email. The owner reposts the same image to X,
Tumblr and Instagram by other means.

The owner wants the sequence to flow: stay in one location for a few days, change gradually instead
of jumping, and never show the same model on consecutive days. This item builds the data for the
location and theme part. It does **not** enable the model rule: model identity is parked (see Out of
scope).

Today the app cannot support a planned order:

1. **Most images are unanalysed.**
   - 2026-12-16: 1,448 images in the R2 root folder.
   - 2026-12-05: 44 of the then 1,459 had a sidecar.
   - The `keep` folder was empty on 2026-12-05.
   - Archived images (965 on 2026-12-05) were published by this app. Publish writes a sidecar before
     archiving (`core/workflow.py:787-800`), so many probably have one. Not measured.
2. **No analysis is stored in the database, and the sidecar keeps only part of it.**
   - The sidecar never holds `description`, `mood`, `nsfw`, `sensory_detail` or `mood_note`
     (`utils/captions.py:214-231`).
   - The other analysis fields reach the sidecar only when `captionfile.extended_metadata_enabled`
     is on, and that defaults to off (`services/sidecar.py:81-83`).
   - The database stores captions and publish state but no analysis (`db/models.py`).
3. **The analysis can't be grouped.**
   - `background`, `pose` and `mood` are free text. "Bedroom with a mirrored wardrobe" and "rumpled
     pale bedding" can't be counted or sequenced.
   - Mood varies little. In the 50-image test there were 37 different phrasings, but "quiet" appeared
     in 33 and "contemplative" in 32.
4. **An empty reply is accepted as an analysis.**
   - `_analyze_core` reads `message.content or "{}"` (`services/ai.py:660`) and checks neither
     `message.refusal` nor `finish_reason`. A reply with no content therefore becomes an
     `ImageAnalysis` with an empty description and mood, and no error is raised. That happens when
     the model refuses through `message.refusal`, or when reasoning uses the whole token budget.
   - A partial or plain-text reply already fails, as `json_decode_error` (`ai.py:661-681`).
   - Tracked separately in [#388](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/388).

## Desired Outcome

- Commands catalog the library: root and `keep` and `archive`, using the tenant's configured folder
  names, and never the remove folder.
  - They run through the OpenAI Batch API at half the standard price.
  - A one-by-one mode is the fallback.
- Every catalogued image gets:
  - a database record holding the full analysis, the structured labels, deterministic features, and
    model, prompt and schema versions
  - a sidecar in today's format, where the image has none yet
- Re-running catalogs only images that are new, changed, or analysed at an older version. Images
  uploaded straight to R2 are picked up by the next run.
- A fresh Analyze in the web UI, and the daily publish when it runs vision, keep the record current.
- No planner or queue yet. A later item reads this catalog.

## Measured baseline (test run, 2026-12-16)

**Setup.** 50 random images from the R2 root ran through the existing Analyze code:
- gpt-6-luna, 2048 px, detail high, reasoning effort low
- synchronous, one image at a time
- without the tenant persona, which comes from the orchestrator in production
- before the new label fields existed

**Results:**
- **Usable analyses:** 50 of 50. No empty replies, no refusals. `finish_reason` was `stop` on all
  50, one call each.
- **Tokens per image:**
  - prompt: average 3,705
  - completion: average 803, maximum 1,063, including reasoning
- **Time:** about 7 s per image.

**Cost projection** for 2,424 images, which is the 2026-12-05 counts of 1,459 root plus 965 archive:
- about $0.94 by batch, $1.87 one by one
- based on gpt-6-luna prices from OpenAI's pricing page, fetched 2026-12-16
- the new fields will add prompt text and roughly 150 output tokens per image, about $0.10 more on
  the whole catalog

**Rope:**
- Rope is named in 47 of 50 images.
- The other 3 show leather or ribbon harnesses, so "harness" does not always mean rope.
- The text named specific ties only sometimes:

  | Term | Count |
  |---|---|
  | chest harness | 8 |
  | shibari (a style, not a tie) | 7 |
  | takate | 2 |
  | hishi | 2 |
  | karada | 2 |
  | kinbaku | 1 |
  | suspended | 3 |
  | "harness", any kind | 23 |

## Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| A. One-by-one CLI over the existing Analyze code | Simplest. Draws on the OpenAI organisation's rate limits that the live app also uses. Full price. | Kept as `--mode sync` |
| B. "Build catalog" button in the admin UI | Progress bar, but a long job in the single web process with a small DB pool. Restarts need handling. | Rejected |
| **C. CLI that submits to the OpenAI Batch API** | Half price. Batch jobs don't count toward the normal rate limits, so the daily publish is untouched. Up to 24 h per batch. Needs submit, status and collect steps and file cleanup. | **Chosen by owner** |
| Claude tagging the images in Claude Code | No API spend, but a second tagger whose wording drifts from future uploads. Uneven on adult content. Not reproducible. | Rejected |

C uses the same request builder and response parser as Analyze. Batch has no in-call JSON re-ask
and no automatic primary-to-fallback chain, so those become a retry batch.

## Scope

**In scope:**

1. **Structured labels.** New fields in the existing vision JSON request, each a closed choice. The
   existing free-text fields stay unchanged.

   | Field | Allowed values |
   |---|---|
   | `location` | bed, bedroom, window, studio_light, studio_dark, couch, dojo, bathroom, terrace, other |
   | `restraint` | rope, leather_or_strap, other, none |
   | `tie_type` | chest_harness, karada, hishi, futomomo, hip_harness, ebi, suspension, column_tie, other, unsure, none |
   | `rope_material` | natural_jute_hemp, white_cotton, coloured, other, none |
   | `pose_family` | standing, seated, kneeling, reclining, floor, suspended |
   | `framing` | close_up, half_body, full_body |
   | `colour_mode` | bw, colour |
   | `light_key` | high_key, low_key, mixed |
   | `intensity` | integer 1 (calm) to 5 (intense) |
   | `face_visible` | yes, partly, no |

   - An out-of-list value is stored as `other`, or null for `intensity`. It is counted, and it never
     rejects the analysis.
   - `tie_type` and `rope_material` are `none` unless `restraint` is `rope`.
   - The prompt already asks the model to name ties (`ai_prompts.yaml:37-38`). Takate kote, gote and
     tengu map to `chest_harness`.
   - Labels are parsed into their own structure, not into `ImageAnalysis`, so they cannot reach
     caption prompts.
2. **Deterministic features**, computed without AI from the original bytes, before resizing:
   - width, height and orientation, after applying EXIF rotation
   - a 64-bit difference hash (dHash) for near-duplicates, built with Pillow, so no new dependency
   - EXIF capture time, when present
3. **Database.**
   - Migration 007 adds `pv2_image_catalog`, and its downgrade drops it.
   - Migration 009, in phase 3, adds `pv2_catalog_batch`, together with the `batch_id` and
     `custom_id` columns.
   - **`pv2_image_catalog`** has one row per tenant and image path, with the unique key (tenant,
     folder, filename). It holds:
     - the SHA-256 of the bytes (indexed)
     - the storage size and ETag
     - the full analysis JSON
     - the labels as columns
     - the deterministic features
     - `model_version`, `prompt_version`, `schema_version`
     - `status`: `ok`, `empty_reply`, `refused` or `failed`, plus `submitted` from phase 3
     - the error category
     - `attempts`: OpenAI attempts that did not end in `ok`
     - `sidecar_written` (true or false)
     - timestamps
   - A row is hard-deleted when its image is deleted, or when the image has gone from storage and
     its bytes are not found at another path (scope 6).
   - A removed image has no row: Remove deletes it (design decision 6). There is no separate flag.
   - **`pv2_catalog_batch`** (phase 3) has one row per OpenAI batch: batch id, the input, output and
     error file ids, state, request count, and timestamps.
4. **Commands** in `publisher_v2/tools/catalog.py`, in the style of
   `publisher_v2/tools/backfill_thumbnails.py`. All commands take `--host`, `--limit N` and
   `--folder root|keep|archive`.
   - **`--host`.**
     - Config comes from `get_config_source()`: the orchestrator when `ORCHESTRATOR_BASE_URL` is set,
       otherwise the environment, as tenant `default`.
     - The OpenAI key comes from a shared `resolve_openai_config(source, runtime)`, extracted from
       `web/service.py:411-442` and used by both the web app and the command.
   - **`plan`** is read-only:
     - It lists images and decides what is new, changed, out of date, or due for retry (AC3).
     - It finds missing rows and moved images (AC18).
     - It prints counts and a cost estimate.
     - It writes nothing and calls no OpenAI endpoint.
   - **`--mode sync`** catalogs one image at a time:
     - It calls `analyze_detailed` (see item 5), which returns the analysis, labels and reply
       metadata.
     - It commits each row as soon as that image finishes, so a crash loses at most the image in
       flight.
     - It writes the sidecar where none exists.
     - It reconciles moved and missing rows (AC18).
   - **`submit`, `status`, `collect`** (phase 3) use the OpenAI Batch API:
     - `submit` streams the batch files and uploads each, capped at 200 MB per file, within 512 MB of
       memory. It records batches and per-image `custom_id`s, and deletes each local file right after
       upload.
     - `collect` writes rows and missing sidecars and puts failed images into one retry batch. It then
       deletes the batch's files from OpenAI.
   - **`--dry-run`** on any write step reads R2 and hashes only: no database writes, no R2 writes, no
     OpenAI calls.
   - **Stopping rules:**
     - Without a database, every step except `plan` and `--dry-run` stops with an error.
     - Listing failure: stop with an error.
     - A failed download or an undecodable image: the image gets status `failed`, with category
       `storage` or `decode`.
     - Three non-retryable OpenAI errors in a row (for example 401, or 429 `insufficient_quota`):
       stop with exit code 1 and print the summary.
     - Three database write failures in a row: stop with exit code 1. The command's store calls raise.
       Only the phase-2 hooks swallow store errors.
   - **One run per tenant:** a run takes a Postgres advisory lock for the tenant. A second run started
     meanwhile stops with "a catalog run is already active".
   - **Cost estimate:** uses dated per-model price constants (input and output per 1M tokens) kept
     in code.
5. **AI changes** in `services/ai.py`:
   - **`VisionAnalyzerOpenAI.analyze_detailed(source) -> VisionResult`.**
     - `VisionResult` carries the analysis, labels, raw JSON, `finish_reason`, `refusal` and usage.
     - `analyze()` becomes a thin wrapper that returns `(analysis, usage)` as today, so existing
       callers don't change.
   - **Three pure functions, shared by sync and batch:**
     - `build_vision_messages`, extracted from `_analyze_core`
     - `build_vision_request(model, messages, cap)`, extracted from `_create_vision_completion`,
       applying `_reasoning_request`
     - `parse_vision_payload`, which returns `ImageAnalysis` plus labels
   - **Image preparation** keeps using `_prepare_image_url`.
   - **Empty-reply classification**, in the catalog only. Any of these sets status `empty_reply` or
     `refused`, with its category:
     - empty content
     - `message.refusal`
     - `finish_reason` `length` or `content_filter`
     - an empty `description`

     Making the shared Analyze and publish paths fail on these is #388.
6. **Keeping the catalog current.**
   - **Every `plan` or sync run reconciles:**
     - A row whose path is no longer listed, but whose SHA-256 is found at another listed path, is
       moved to that path without an OpenAI call.
     - A row whose path is gone and whose bytes are found nowhere is deleted.

     This keeps the catalog correct after phase 1 alone, including changes made directly in R2.
   - **Phase 2 adds hooks** that update the row immediately. Folder names come from tenant config
     and are resolved with `resolve_library_folder`.
     - Keep and publish-archive change the folder.
     - Remove deletes the row (owner, 2026-12-17; see design decision 6).
     - Library move changes the folder.
     - Library delete deletes the row.
     - Upload with overwrite marks the row as changed.
   - **Fresh analyses** from web Analyze, and from a publish that runs vision (not in preview, debug
     or dry-publish), upsert the row with labels.
   - **The hooks are best-effort:** a failed write is logged, and the action still succeeds.
7. **Tie-label check before the full run.**
   - `--mode sync --limit 50` with the new fields.
   - The owner checks about 20 `tie_type` labels.
   - If fewer than about 70% are right, `tie_type` is still stored but documented as unreliable, and
     the planner item must not rely on it.
8. **Docs.**
   - Phase 1:
     - an operator runbook section for the catalog commands
     - an update to `.claude/rules/captions-sidecars.md` recording the AC4 exception
   - Phase 2:
     - `docs_v2/03_Architecture/ARCHITECTURE.md`: tables and commands
     - `docs_v2/02_Specifications/SPECIFICATION.md`: catalog and vision fields
     - the roadmap index entry

**Out of scope:**

- The queue, planner, schedule, or any change to how the image is picked. That is a later item.
- Face recognition or model identity. Parked until the models consent to biometric processing.
- NSFW or per-platform suitability. Another application handles it.
- Generating captions during the catalog run. Captions stay at publish time.
- Adding the labels to the sidecar. The database is the only place that holds labels.
- Making web Analyze and the daily publish fail on an empty reply. This changes the error behaviour
  of both paths, so it is tracked separately in #388. Until it ships, those paths can still save an
  empty analysis, and the catalog's next run re-analyses it.
- Cataloguing the remove (`reject`) folder: 101 images on 2026-12-05. It was excluded when the scope
  was set. The research suggests these rejects could be used later as a record of the owner's taste.
- Image embeddings, a UI for browsing or correcting labels, and Telegram view metrics.

## Acceptance Criteria

- **AC1.** Given an image with no row, when a sync run (phase 1) or `submit`+`collect` (phase 3)
  completes for it, then:
  - its row has status `ok`, with the full analysis, all labels, the deterministic features and the
    three versions
  - if it had no sidecar, a sidecar in today's format now exists beside it, in its own folder
- **AC2.** Given images in the root, keep, archive and remove folders (tenant-configured names), when
  `plan` runs, then the remove folder is excluded and the other three are included.
  `--folder` and `--limit N` restrict the selection.
- **AC3.** When `plan` runs, an image is **skipped** when its row is `ok` at the current
  `model_version`, `prompt_version` and `schema_version`, and the size and ETag still match. It is
  **included** when any of these is true:
  - the row is not `ok`, and `attempts` is below 3
  - the row's description is empty
  - any version differs
  - the bytes changed
- **AC4.** Given an image whose sidecar already exists, including one shared with another image of the
  same name stem, when the catalog writes its row, then the sidecar is not touched and
  `sidecar_written` is false.

  This is a deliberate exception to the overwrite-on-reprocessing rule in
  `.claude/rules/captions-sidecars.md`, recorded there. Existing sidecars can hold Analyze's cached
  social captions.
- **AC5a.** Given a reply that is empty, has `message.refusal`, has `finish_reason` `length` or
  `content_filter`, or has an empty `description`, when it is parsed, then its status is `refused`
  (for a refusal or content filter) or `empty_reply` (otherwise), with the category stored.
- **AC5b (sync).**
  - An `empty_reply` or `refused` result triggers exactly one more `analyze_detailed` call, at the
    fallback settings.
  - An `AIServiceError` after `analyze()`'s own fallback triggers none.
  - Each image therefore makes at most 2 `analyze_detailed` calls. Transient retries inside
    `_ai_retry` are unchanged.
- **AC5a/AC5b after PUB-132 (2026-12-16).** PUB-132 (#388) shipped first. The shared analyzer now raises
  `VisionReplyError(category)` for an unusable reply and falls back by itself. The catalog maps the
  category as follows: refusal and content_filter → `refused`; length, empty_reply and
  empty_description → `empty_reply`. The category is stored as is. The limit is now 2 vision passes
  per image. With the analyzer's fallback on, the catalog makes no extra call. With it off, the catalog
  makes exactly one `analyze_detailed(fallback=True)` call.
- **AC5c (batch, phase 3).** Failed, `empty_reply` and `refused` images go into exactly one retry
  batch at the fallback settings.
- **AC6.** Given a reply with an out-of-list value for a closed field, the field is stored as `other`
  and the analysis is kept.
  - `intensity` accepts the integers 1–5 and the strings "1"–"5". Any other value (0, 6, 3.5, a
    boolean, other text) becomes null.
  - `tie_type` and `rope_material` are stored as `none` unless `restraint` is `rope`.
  - The run summary counts substitutions per field.
- **AC7.** Given the same image and tenant, the batch line body equals the request
  `build_vision_request` produces for the sync call:
  - same model, resize, detail, reasoning effort and output cap
  - same prompts, including the owner-voice section seeded from the original bytes
- **AC8.** Given `submit` (phase 3):
  - no uploaded batch file exceeds 200 MB
  - output files expire after 7 days
  - the batch's input, output and error files are deleted from OpenAI once `collect` has stored the
    results, or when the batch fails, expires or is cancelled
  - no batch file remains on local disk after upload
- **AC9.** Given any command runs, no output or log line contains an OpenAI or R2 key, the R2 endpoint,
  a signed URL, or image bytes. Errors show only the class, HTTP status and API error code.
- **AC10.** Given `--mode sync` and batch mode for the same image, both send identical request bodies
  and use `parse_vision_payload`. The labels may differ, because the model is not deterministic.
- **AC11.** Given `plan` or `--dry-run`, no row is written, nothing is written to R2, and no OpenAI
  endpoint is called.
- **AC12.** Given a fresh web Analyze, or a publish that runs vision outside preview, debug and
  dry-publish:
  - the image's row is created or updated with the labels
  - the SHA-256 is set when the bytes are at hand
  - if the write fails, the Analyze or publish still succeeds and a warning is logged
  - preview, debug and dry-publish write no row
- **AC13.** Given each hook action (phase 2):
  - Keep, publish-archive and library move update the row's folder
  - Remove and library delete delete the row
  - upload with overwrite marks the row changed, so `plan` includes it
- **AC14.** Given the label fields in the vision prompt:
  - no label field or value reaches any caption prompt, including the caption judge prompt, which
    iterates `ImageAnalysis` fields (`services/caption_judge.py:82`)
  - the sync vision request is unchanged apart from the added label instructions
- **AC15.** Given a sync or `collect` run finishes, the summary prints:
  - counts by status and error category
  - duplicates
  - moved and removed rows
  - total tokens
  - the estimated cost, from the dated price constants
  - substitutions per closed field
- **AC16.** Given migration 007, `upgrade` creates `pv2_image_catalog` and `downgrade` drops it. Given
  migration 009 (phase 3), the same holds for `pv2_catalog_batch`.
- **AC18.** Given a row whose path is no longer listed, when `plan` or a sync run reconciles:
  - if the same SHA-256 is found at another listed path, the row moves there without an OpenAI call
  - otherwise the row is deleted
- **AC19.** Given a sync run, then:
  - each finished image's row is committed before the next image starts, so a rerun after a crash
    plans only the remaining images
  - three non-retryable OpenAI errors in a row, or three database write failures in a row, stop the
    run with exit code 1
  - a missing database stops every step except `plan` and `--dry-run`
- **AC20.** Given a catalog run already active for a tenant, a second run for that tenant stops with an
  error before listing anything.
- **AC21.** Given successful web uploads (phase 2, owner 2026-12-17):
  - each upload that stored an image (2xx) requests a catalog sync for the web app's tenant; a
    rejected or failed upload requests nothing
  - the sync starts once no upload has succeeded for `CATALOG_SYNC_DEBOUNCE_SECONDS` (default 60), so
    a queue of N files gives one run after the last file is in the bucket
  - it runs in the web process, in the background, through the same `run_catalog` sync as the CLI
    (reconciliation plus new, changed and failed images); the upload response does not wait for it
  - if the tenant lock is held (a CLI run or an earlier triggered run), one follow-up run is queued
    and starts when the lock is free; further requests while one is queued add nothing
  - with no database or no OpenAI key, or with `CATALOG_SYNC_ON_UPLOAD=false`, nothing runs and an
    INFO line says why
  - a failed or stopped run logs a warning (class, status and code only) and never affects uploads;
    the next trigger or a CLI sync resumes it

### Merge gates (not test targets)

- Every phase's PR passes the repo's quality gates: lint, format, types, tests, and coverage of at least
  80% on affected modules and 85% overall.
- Before the phase-1 PR merges, `scripts/caption_sample.py --baseline <main commit>` has been run on
  at least 5 images. The report is in `docs_v2/09_Reviews/`, and the owner has judged it.
  `scripts/caption_eval.py --offline` cannot be used here, because it starts from stored analyses and
  makes no vision call.
- **Issues (AC17):** the PRs close no issues. #388 is related and is not closed here.

## Delivery phases

The owner agreed on 2026-12-16 to deliver in three PRs, so the catalog exists after the first. A
full sync run costs about $2 and takes about 1.5 h on a one-off dyno.

| Phase | ACs | Delivers |
|---|---|---|
| 1. Catalog core, sync mode | AC1–AC4, AC5a, AC5b, AC6, AC9, AC11, AC14, AC15, AC16 (007), AC18, AC19, AC20 | The full catalog, kept correct by reconciliation on each run |
| 2. Hooks | AC12, AC13, AC21 | Immediate updates; sync after uploads; architecture and specification docs |
| 3. Batch mode | AC5c, AC7, AC8, AC10, AC16 (009) | Half-price re-runs |

The handoff (`PUB-131_handoff.md`) maps each AC to its exact test names.

## Design decisions

The owner approved this item on 2026-12-16. The builder checks that day raised these decisions. Each is marked as an owner decision or a call made
while writing; the owner can overturn any call.

1. **Tenant and config.** *[Call]*
   - Commands take `--host` and use `get_config_source()`, so the tenant matches web Analyze for that
     host: the orchestrator in production, the environment (tenant `default`) in development.
   - The OpenAI key comes from the shared `resolve_openai_config`.
   - The supported production runner is a Heroku one-off dyno, which already has the orchestrator
     service credentials.
   - The command doesn't report R2 operations to the orchestrator's storage meter, unlike the web
     app. That is acceptable for an owner-run backfill of about 1.5k reads.
2. **Batch state.** *[Call]* In phase 3 it lives in the database: `pv2_catalog_batch` (migration 009)
   plus the `batch_id` and `custom_id` columns. `submit`, `status` and `collect` can therefore run in
   different processes. `submit` builds and uploads in one process.
3. **Identity.** *[Call]*
   - Rows are keyed by path (tenant, folder, filename), because that is what the hooks know.
   - SHA-256 is stored and indexed. It is the same hash as the posted-hash state and caption history;
     the publish record keys on the ETag.
   - The same bytes at a second path get their own row, copying the analysis without an OpenAI
     call, and are counted as a duplicate.
   - Reconciliation (AC18) uses SHA-256 to follow moved images.
4. **Labels stay out of the sidecar.** *[Call]*
   - The sidecar format does not change. Existing sidecars are not touched (AC4).
   - Phase-2 sidecar fields appear only when the tenant's extended-metadata flag is on.
   - The database is the single source for labels.
5. **Versions.** *[Call]*
   - `model_version` is the model id.
   - `prompt_version` is a hand-bumped constant for the vision prompt.
   - `schema_version` is a hand-bumped constant for the label fields and their allowed values.
   - A tenant persona edit changes none of them, so it does not trigger a re-catalog, even though the
     persona section is part of the vision prompt.
   - Re-cataloguing happens only when someone runs the commands.
6. **Remove and Delete.** *[Owner, 2026-12-17]*
   - Remove deletes the row. Sync never lists the remove folder, so a row kept there would be deleted
     by the next sync anyway. Moving the image back gives it a fresh row at the next sync, which
     copies the analysis of any row with the same bytes or analyses it again.
   - Delete deletes the row, so re-uploading the same bytes later creates a fresh row without a key
     clash.
7. **Daily publish.** *[Owner, 2026-12-17]*
   - The daily publish runs in the web app, so publish hooks write under the same orchestrator tenant
     as the catalog. No CLI-publish special case is needed.
   - A publish that runs vision does a best-effort upsert (AC12). Reusing the catalog to skip vision
     belongs to PUB-081.
8. **Analyze served from the sidecar cache.** *[Call]*
   - That path calls no vision and leaves the row as it is.
   - A catalog-written sidecar has no social caption, so the first Analyze of a catalogued image
     still calls vision. It then rewrites the sidecar, as Analyze does today, and updates the row.
9. **EU processing.** *[Owner, 2026-12-16]* No. Standard processing, the same as Analyze.
10. **`restraint` field.** *[Owner, 2026-12-16]* This replaces `rope_present` from the agreed
    list, because 3 of the 50 test images show leather or ribbon harnesses, which yes/no rope can't
    describe.
11. **Uploads trigger a sync.** *[Owner, 2026-12-17; details are calls]*
    - A finished upload starts a catalog sync, so new images are catalogued without anyone running
      the CLI (AC21).
    - "Finished" is detected on the server: a quiet period after the last successful upload. The
      upload endpoint only answers after the object is in R2, and a server-side timer also covers
      uploads from a closed tab or the API, which a browser "queue done" call would miss.
    - The run is a full sync, not just the uploaded files, so it also picks up anything changed in R2
      directly. Listing about 2.4k objects takes seconds; only new or changed images call OpenAI
      (about 10 s and $0.001 each).
    - It runs in the web dyno. On Eco, a run longer than 30 minutes after the last web request can be
      killed by idling; rows commit per image, so the next trigger resumes. Uploads of a few hundred
      images at once should be followed by a CLI sync while pinging `/health/live` every 10 minutes
      (see `PUB-131_summary.md`, "Production backfill").
    - Env flags: `CATALOG_SYNC_ON_UPLOAD` (default `true`) and `CATALOG_SYNC_DEBOUNCE_SECONDS`
      (default 60).

## Implementation Notes

- **Reuse, don't fork.** See scope item 5. The extraction must leave `analyze()` and
  `_analyze_core` behaving exactly as today for existing callers, and the existing vision tests must
  pass unchanged.
- **Why labels are separate from `ImageAnalysis`.** `services/caption_judge.py:82` iterates
  `dataclasses.fields(ImageAnalysis)`, so label fields on `ImageAnalysis` would leak into the judge
  prompt.
- **Sidecar existence.** Add a public storage helper (for example `sidecar_exists(folder, filename)`)
  built on `head_object`. Today the library routes build the key inline (`web/routers/library.py:495-499`),
  and `_sidecar_key` is private.
- **Cron publish and tenants.** If the daily publish runs as a CLI cron in env mode (tenant
  `default`), while the catalog was built with `--host` (orchestrator tenant), the phase-2 publish
  hooks write under a different tenant. Reconciliation (AC18) still corrects paths on the next run.
  Owner question: see the hardening report in the handoff.
- **Images are embedded, not linked.** Each image becomes the same resized base64 JPEG Analyze sends.
  At 2048 px that is an estimated several hundred KB per image, so the full library needs several
  files. No signed R2 URLs are created.
- **Read EXIF from the original bytes**, before `resize_image_bytes` (`utils/images.py`).
- **Database pool.** The commands use a small pool (1–2 connections) on the shared production
  Postgres, which allows about 20 connections. `init_db` currently hard-codes 3+5, so it gains
  optional pool arguments, with the defaults unchanged.
- **Sidecar folder.** `generate_and_upload_sidecar` always writes to the root image folder. It gains
  an optional folder argument so `keep` and `archive` images get their sidecar beside them.
- **Hetzner cutover.** No code dependency. Migration 007 must be applied on whichever database is
  live, and a long `submit`/`collect` cycle should not straddle the cutover.
- **Batch queue limit.** Check the organisation's enqueued-token limit for gpt-6-luna. 2,424 × 3,705
  ≈ 9M input tokens, more with the new fields and retries, so the run may need several submissions.
- **Table conventions** as in `pv2_caption_draft` (`db/models.py`).

## Risks

- **OpenAI policy drift.** 0 empty replies in 50 today. A later model or policy may refuse more. The
  status column and retry batch contain it.
- **Prompt change affects captions.** New fields in the shared vision prompt could shift caption
  wording. AC14 guards it.
- **Tie labels may be wrong.** Scope item 7 decides whether the field is trusted.
- **Re-catalog cost.** Raising a version marks the whole library out of date. That costs roughly $1–2
  per full re-run, so runs are started deliberately.
- **Privacy.** Batch input files contain intimate images. AC8 deletes them from OpenAI and local disk.
  Processing is standard, non-EU, as for Analyze (decision 9).
- **Empty analyses outside the catalog.** Until #388 ships, web Analyze and publish
  can still produce empty analyses (Out of scope).

## Success Metrics

- After one full run plus one retry batch, at least 98% of eligible images are `ok`. "Eligible" means
  every listed image in scope except duplicates, images Pillow can't decode, and images over the
  batch line limit.
- Full-run OpenAI cost under $3.
- During a batch run, no rise in daily-publish errors or latency.

## Related

- Research: `docs_v2/research/Image index and publication flow/report.md`. Its planner penalises theme
  runs, the opposite of the wave the owner wants, so only its catalog part informs this item.
- PUB-081 (publish reuses the analysis, #250). This catalog is a future source for it. Not closed
  here.
- PUB-129 (retiring default models). Local defaults only. Not closed here.
- PUB-107 (move destinations must not be silently overwritten). Related through the shared-stem
  sidecar case in AC4. Not closed here.
- #388: web Analyze and publish accept an empty vision reply as a valid analysis. Not closed here.

## Change log

- 2026-12-16: owner approved; hardened for Claude Code handoff (AC14 reworked, delivery phases added, code facts folded in).
- 2026-12-16: phase 1 implemented. AC5a/AC5b were adapted to PUB-132, which fixed #388 first (see the note under AC5b).
- 2026-12-17: phase-2 decisions: daily publish is web (7), Remove deletes the row (6), uploads trigger a debounced sync (11, AC21).
- 2026-12-17: phase 1 released (prod v72). Sync backfill catalogued all 2,424 images, all `ok`, est $2.10. Owner's tie_type check: 74% (bar 70%). Phase 3 (batch) parked by the owner. Consumer reference: `02_Specifications/IMAGE_CATALOG_REFERENCE.md`.
- 2026-12-16: phase 3 batch table renumbered to migration 009, because PUB-133 takes 008 for `last_published_at`.
