# PUB-131: Image Catalog With a Batch Backfill

| Field | Value |
|-------|-------|
| **ID** | PUB-131 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | L |
| **Status** | Proposal |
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
2. **Deterministic features**, computed without AI from the original bytes, before resizing:
   - width, height and orientation
   - a 64-bit difference hash (dHash) for near-duplicates, built with Pillow, so no new dependency
   - EXIF capture time, when present
3. **Database.** Migration 007 adds two tables. Its downgrade drops both.
   - **`pv2_image_catalog`:** one row per tenant and image path. Unique key: tenant, folder,
     filename. It holds:
     - the SHA-256 of the bytes (indexed)
     - the storage size and ETag
     - the full analysis JSON
     - the labels as columns
     - the deterministic features
     - `model_version`, `prompt_version`, `schema_version`
     - `status`: `pending`, `submitted`, `ok`, `empty_reply`, `refused`, `failed`
     - error category
     - `batch_id` and the request `custom_id`
     - `sidecar_written` (true or false)
     - `removed_at` and `deleted_at`
     - timestamps
   - **`pv2_catalog_batch`:** one row per OpenAI batch, holding batch id, input, output and error file
     ids, state, request count, and timestamps.
4. **Commands** (`publisher_v2/tools/catalog.py`, same style as `publisher_v2/tools/backfill_thumbnails.py`):
   - **`plan`:** read-only. Lists images, decides what is new, changed or out of date, and prints
     counts and a cost estimate. Writes nothing and calls no OpenAI endpoint.
   - **`submit`:** builds the batch files as a stream, uploads each, then creates the batches. It
     records batches and per-image `custom_id`s in the database and deletes the local file right after
     upload. Files are capped at 200 MB and built within the 512 MB memory of a Heroku Basic dyno.
   - **`status`:** shows batch progress.
   - **`collect`:** downloads results and parses them with the Analyze parser, then writes rows and
     missing sidecars. It puts `empty_reply`, `refused` and failed images into one retry batch with the
     fallback settings, and deletes the batch's input, output and error files from OpenAI.
   - **`--mode sync`:** catalogs one image at a time through the existing analyzer. For small runs,
     or when Batch is unavailable.
   - **`--dry-run`** on `submit`, `collect` and `--mode sync`: performs R2 reads and hashing only.
     No database writes, no R2 writes, no OpenAI calls.
5. **Empty-reply detection in the catalog.**
   - In catalog parsing, any of these sets status `empty_reply` or `refused` with its category:
     - empty content
     - `message.refusal`
     - `finish_reason` `length` or `content_filter`
     - an analysis whose `description` is empty
   - Changing the shared Analyze and publish path to do the same is out of scope here (see Out of
     scope).
6. **Keeping the catalog current.** These actions update the row's folder, filename or flags. The
   folder names come from tenant config (`storage_paths`):
   - Keep, Remove, and publish-archive
   - library move (`/objects/{filename}/move`)
   - library delete
   - upload with overwrite, which replaces the bytes and makes the row out of date

   A fresh web Analyze, and a publish that runs vision, upsert the row with the new labels. This is
   best-effort: a failed write is logged and never fails the Analyze or the publish.
7. **Tie-label check before the full run.**
   - Run `--mode sync` on 50 images with the new fields.
   - The owner checks about 20 `tie_type` labels.
   - If fewer than about 70% are right, `tie_type` is still stored but documented as unreliable, and
     the planner item must not rely on it.
8. **Docs:**
   - `docs_v2/03_Architecture/ARCHITECTURE.md`: the new tables and commands
   - `docs_v2/02_Specifications/SPECIFICATION.md`: catalog and vision fields
   - an operator runbook section for the catalog commands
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

- **AC1.** Given an image with no row, when `submit` and then `collect` complete, then:
  - its row has status `ok`, with the full analysis, all labels, the deterministic features and all
    three versions
  - if it had no sidecar, a sidecar in today's format now exists beside it
- **AC2.** Given images in the root, keep, archive and remove folders (tenant-configured names), when
  `plan` runs, then the remove folder is excluded and the other three are included.
- **AC3.** Given a row at the current versions whose size and ETag still match, when `plan` runs, then
  the image is skipped. It is included again when any of these is true:
  - any of `model_version`, `prompt_version` or `schema_version` differs from the current value
  - the bytes changed
- **AC4.** Given an image whose sidecar already exists, including a sidecar shared with another image
  of the same name stem, when the catalog writes its row, then the sidecar is not touched and
  `sidecar_written` is false.

  This is a deliberate deviation from the overwrite-on-reprocessing rule in
  `.claude/rules/captions-sidecars.md`. Existing sidecars can hold Analyze's cached social captions,
  and overwriting them would lose those captions.
- **AC5.** Given a reply with empty content, `message.refusal`, `finish_reason` `length` or
  `content_filter`, or an empty `description`, when `collect` parses it, then:
  - the status is `refused` (refusal or content filter) or `empty_reply` (anything else), with the
    category stored
  - the image goes into exactly one retry batch
- **AC6.** Given a reply with an out-of-list value for a closed field, when it is parsed, then the
  field is stored as `other` (null for `intensity`) and the analysis is kept. The run summary counts
  the substitutions per field.
- **AC7.** Given `submit` builds requests for a tenant, then each request matches what web Analyze
  would send for the same image:
  - the same model, resize, detail, reasoning effort and output cap
  - the same system and user prompts, including the owner-voice section seeded from the image bytes
    (`senses_seed`)

  No uploaded file exceeds 200 MB.
- **AC8.** Given `submit` creates a batch, then:
  - its output files expire after 7 days
  - when `collect` stores the results, or a batch fails, expires or is cancelled, the batch's input,
    output and error files are deleted from OpenAI
  - no batch file remains on local disk after upload
- **AC9.** Given any command runs, then no output or log line contains:
  - an OpenAI or R2 key
  - the R2 endpoint
  - a signed URL
  - image bytes

  Errors show only the class, HTTP status and API error code.
- **AC10.** Given `--mode sync` and batch mode for the same images, then both send identical request
  payloads and use the same parser. The labels may differ, because the model is not deterministic.
- **AC11.** Given `--dry-run` or `plan`, then no row is written, nothing is written to R2, and no
  OpenAI endpoint is called.
- **AC12.** Given a fresh web Analyze or a publish that runs vision, then the image's row is created or
  updated with the new labels. If that write fails, the Analyze or publish still succeeds and a
  warning is logged.
- **AC13.** Given each listed move or delete action, then the row's folder, filename, `removed_at` or
  `deleted_at` changes to match. A re-upload of a deleted image's bytes at a path creates a new row.
- **AC14.** Given the caption harness, when it runs before and after the vision prompt change, then:
  - caption quality is not worse by the harness's own measures
  - no label value appears in a caption prompt
- **AC15.** Given a `collect` or sync run finishes, then the summary prints:
  - counts by status and error category
  - duplicates found (same SHA-256 at two paths)
  - total tokens and estimated cost
  - substitutions per closed field
- **AC16.** Given migration 007, then `upgrade` creates both tables and `downgrade` drops them. The
  code passes the repo's quality gates: lint, format, types, tests, and coverage of at least 80% on
  affected modules and 85% overall.
- **AC17 (issues).** Given this item ships, then its PR closes no issues. The empty-reply bug in the
  shared Analyze path is #388, which is related to this item and not closed by it.

## Design decisions

The owner approved this item on 2026-12-16. The builder checks that day raised these decisions. Each is marked as an owner decision or a call made
while writing; the owner can overturn any call.

1. **Tenant and config.** *[Call]*
   - Commands take `--host`. They resolve runtime config and credentials through the orchestrator,
     the same way the web app does, so rows are keyed by the same tenant as web Analyze, and requests
     use the tenant's prompts and persona.
   - The supported runner is a Heroku one-off dyno, which already has the orchestrator service
     credentials.
   - `--env --tenant <name>` reads plain environment variables, for development only. Today's
     `tools/*` read env only, so adding the orchestrator path to a CLI is in scope.
2. **Batch state.** *[Call]* Batch state lives in the database: `pv2_catalog_batch` plus the columns
   on each row. `submit`, `status` and `collect` can therefore run in different processes, hours
   apart. `submit` builds and uploads in one process, so no files are handed between steps.
3. **Identity.** *[Call]*
   - Rows are keyed by path (tenant, folder, filename), because that is what Keep, Remove, publish
     and the library routes know.
   - SHA-256 is stored and indexed. It is the same hash as the posted-hash state and caption
     history; the publish record keys on the storage ETag instead.
   - When the same bytes sit at a second path, the second row copies the analysis without a new
     OpenAI call and is counted as a duplicate.
   - Web Analyze computes the SHA-256 when it holds the bytes. Otherwise the next catalog run fills
     it in.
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
6. **Remove and Delete.** *[Call]* The row is kept.
   - Remove sets `removed_at`, and the folder becomes the remove folder.
   - Moving the image back to root clears `removed_at`.
   - Delete removes the bytes and sets `deleted_at`. It cannot be undone.
7. **Daily publish.** *[Call]* A best-effort upsert when the publish runs vision (AC12). Reusing the
   catalog to skip vision belongs to PUB-081.
8. **Analyze served from the sidecar cache.** *[Call]*
   - That path calls no vision and leaves the row as it is.
   - A catalog-written sidecar has no social caption, so the first Analyze of a catalogued image
     still calls vision. It then rewrites the sidecar, as Analyze does today, and updates the row.
9. **EU processing.** *[Owner, 2026-12-16]* No. Standard processing, the same as Analyze.
10. **`restraint` field.** *[Owner, 2026-12-16]* This replaces `rope_present` from the agreed
    list, because 3 of the 50 test images show leather or ribbon harnesses, which yes/no rope can't
    describe.

## Implementation Notes

- **Reuse, don't fork.** Extract from `VisionAnalyzerOpenAI._analyze_core` (`services/ai.py:606`)
  two functions: the message building (system prompt, owner section, user prompt, image payload) and
  the JSON-to-`ImageAnalysis` parsing. Batch lines and the sync call both use them, and
  `_reasoning_request(stage="vision")` applies to batch lines too.
- **Images are embedded, not linked.** Each image becomes the same resized base64 JPEG Analyze sends.
  At 2048 px that is an estimated several hundred KB per image, so the full library needs several
  files. No signed R2 URLs are created.
- **Read EXIF from the original bytes**, before `resize_image_bytes` (`utils/images.py`).
- **Database pool.** The commands use a small pool (1–2 connections) on the shared production
  Postgres, which allows about 20 connections.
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
