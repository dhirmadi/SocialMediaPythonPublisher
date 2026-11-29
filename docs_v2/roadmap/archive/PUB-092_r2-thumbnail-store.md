# PUB-092: Store Thumbnails in R2 by Photo Fingerprint

| Field | Value |
|-------|-------|
| **ID** | PUB-092 |
| **Category** | Ops |
| **Priority** | P1 |
| **Effort** | L |
| **Status** | Done |
| **Shipped date** | 2026-11-29 |
| **Dependencies** | PUB-091 (shipped in v44) |

**Verified:** PR [#347](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/347), merge commit `d64412c`, deployed as v46; 2116 passed / 2 skipped, coverage 94% overall, e2e 29 passed; ruff + mypy clean. AC19 measured in production ([PR comment](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/347#issuecomment-7255180657)): 0 renders (273/273 store hits), grid thumbnail max 1.6 s (was 8.0 s), peak memory 152 MB (was 203 MB). No linked issue.

## User Story

As the operator browsing the admin image grid, I want thumbnails I have seen before to load at once,
even after the dyno slept, restarted or was redeployed, so that the grid is fast without paying for a
bigger dyno.

## Problem

Measured in production on 2026-11-29 (release v45, after PUB-091). Full analysis:
https://claude.ai/artifact/KodXXbFwoKQvsygsejuZnn

1. **Thumbnails live only in dyno memory.** `ManagedStorage` keeps rendered thumbnails in an in-process
   cache (50 MB, 15-minute revalidation; #86, #140). The cache is empty after every Eco sleep (30 idle
   minutes), Heroku's daily dyno restart, and every deploy or config change. Most visits start cold.
2. **A cold thumbnail costs a full original.** Each miss is one `HeadObject` plus one `GetObject` of the
   original (2.86 MB on average: 2.19 GB for 765 GETs on 2026-11-29), then a Pillow render, to produce a
   256 px JPEG of median 8.9 KB (max 15.7 KB). Two grid tests moved 2.19 GB from R2 to produce about
   6.7 MB of thumbnails.
3. **The 960 × 640 preview has the same path.** `ImageResponse.thumbnail_url` points at the same
   endpoint (default size `w960h640`), so the current photo's preview is also rebuilt from the original
   on a cold visit.
4. **Browser caching is short.** The thumbnail response is `Cache-Control: private, max-age=3600` with
   `Vary: Cookie` (#87, SEC-7), and the admin cookie lives at most 3600 s, so a browser copy rarely
   outlives one login.
5. **HTTP/2 sends whole pages at once.** Heroku Router 2.0 serves the custom domain over HTTP/2 (the
   `http-disable-http2` lab is off), so a grid page arrives as one burst. PUB-091's render cap absorbs the
   burst; with cold memory every request in it still renders from an original.

R2 cost is not the driver: November to date used about 5,100 Class B and 2,900 Class A operations
account-wide, against 10 M and 1 M free. The driver is time and dyno work.

## Desired Outcome

Every rendered thumbnail is written once to R2 under a name derived from the ETag (fingerprint) of the
original it was rendered from, plus the size. Later requests for that photo version read the ~9 KB
stored thumbnail instead of the original, whatever happened to the dyno. Because the fingerprint changes
whenever the photo's content changes, a changed photo is never served a stale thumbnail, and thumbnail
URLs that carry a verified fingerprint can be cached by the browser for a year. A moved or archived copy
with the same ETag reuses its thumbnail.

## Scope

**In scope (managed R2 storage only):**
- `etag` on each object returned by `/api/library/objects`, taken from the `ListObjectsV2` response the
  app already makes.
- The web service keeps a filename → ETag map beside its existing cached image listing, filled from the
  existing `list_images_with_hashes` (same Class A cost); the cached `list[str]` and its users are
  unchanged.
- Grid thumbnail URLs and `ImageResponse.thumbnail_url` carry `v=<etag>` when the fingerprint is known
  and valid.
- `ManagedStorage.get_thumbnail` gains an optional `version` argument and reports the ETag of the bytes
  it returns.
- A per-tenant thumbnail store at `<image_folder>/_thumbs/<size>/<etag>.jpg`, read after the in-memory
  cache and before rendering; a render writes its result there.
- `WebImageService.trusted_thumbnail_version(filename, v) -> str | None`, the single trust decision.
- HTTP caching when the served bytes match a trusted `v`: long-lived `Cache-Control`, an `ETag` header,
  and `304 Not Modified` for a matching `If-None-Match`.
- `_thumbs` rejected as a configured keep, remove or archive folder name.
- An operator CLI, `publisher_v2.tools.backfill_thumbnails`, to pre-build a tenant's store.
- Structured logs that tell memory hits, store hits and renders apart.
- Default `WEB_THUMBNAIL_MAX_CONCURRENCY` raised from 3 to 6, matching production (v45). This is a config
  default change and is called out in the summary.

**Out of scope:**
- The Dropbox backend (it uses server-side thumbnails). Its URLs, headers and behaviour stay unchanged.
- Changing `Vary: Cookie` or the admin cookie TTL. That is a security decision for a separate item.
- Serving thumbnails directly from R2 (signed URLs, public bucket, CDN) or through a Cloudflare Worker.
- Generating thumbnails at upload time. It would keep the upload buffer alive after the response, outside
  the render gate, for a saving of one render on a photo the operator is about to view.
- Deleting or pruning stored thumbnails. A move is copy-then-delete and the copy shares the ETag, so
  per-delete cleanup would break reuse; orphans are about 9 KB each. Revisit if storage matters.
- Blurred placeholders (ThumbHash), WebP/AVIF output, high-density (`srcset`) thumbnails.
- Heroku dyno type; cancelling abandoned thumbnail requests server-side.

## Definitions

- **Valid fingerprint:** a string matching `^[0-9a-fA-F]{32}(-[0-9]+)?$` (an S3 ETag with quotes
  stripped; multipart ETags included).
- **Trusted `v`:** the backend is managed storage, `v` is a valid fingerprint, and `v` equals the
  photo's ETag in the web service's filename → ETag map. `trusted_thumbnail_version` returns `v` when
  trusted and `None` otherwise.
- **Effective ETag:** the ETag of the original the returned thumbnail was rendered from (for a store hit,
  the ETag in its key).

## Acceptance Criteria

- **AC1 (listing carries the fingerprint):** Given managed storage, when `/api/library/objects` returns
  objects, then each object has an `etag` string equal to the listing's `ETag` with surrounding quotes
  removed, and the number of storage calls is the same as before this change.
  (`test_library_objects_include_etag`)
- **AC2 (grid uses versioned URLs):** Given the grid renders a page from `/api/library/objects` whose
  objects carry a valid `etag`, then each thumbnail `img.src` is
  `/api/images/<encoded name>/thumbnail?size=w256h256&v=<etag>`; objects without a valid `etag`, and the
  Dropbox listing path, keep today's URL.
  (`test_grid_thumbnail_url_carries_version`, e2e)
- **AC3 (preview uses a versioned URL):** Given managed storage and a valid ETag for the photo in the
  filename → ETag map, when `GET /api/images/<name>` is answered, then `thumbnail_url` is
  `/api/images/<encoded name>/thumbnail?v=<etag>`; otherwise `thumbnail_url` is exactly today's value.
  (`test_image_response_thumbnail_url_carries_version`)
- **AC4 (Dropbox unchanged):** Given the Dropbox backend, whose listing returns `content_hash` values,
  then `thumbnail_url` carries no `v`, and `trusted_thumbnail_version` returns `None` for any `v`.
  (`test_dropbox_thumbnail_url_is_unchanged`)
- **AC5 (store hit):** Given `<image_folder>/_thumbs/w256h256/<etag>.jpg` exists and the in-memory cache
  is empty, when `get_thumbnail(..., version=<etag>)` is called, then it returns the stored bytes with
  effective ETag `<etag>` after exactly one `GetObject` (of the stored thumbnail), with no `HeadObject`,
  no download of the original and no render; the bytes are then in the in-memory cache.
  (`test_stored_thumbnail_served_without_original_download`)
- **AC6 (render is persisted):** Given no stored thumbnail, when a thumbnail is rendered (inside the
  PUB-091 render gate), then it is written to `<image_folder>/_thumbs/<size>/<E>.jpg` with
  `Content-Type: image/jpeg`, where `E` is the ETag returned by the `GetObject` of the original. Given a
  new `ManagedStorage` instance with an empty memory cache (a simulated restart), then a call with
  `version=E` is served from the store with no `HeadObject`, and a call without `version` costs one
  `HeadObject` and then the store read, with no render in either case.
  (`test_rendered_thumbnail_is_persisted_and_survives_restart`)
- **AC7 (store key comes from the download):** Given `get_thumbnail(..., version=<old>)` where the
  original has since been replaced (its `GetObject` returns ETag `<new>`), when the store has no
  `<old>` thumbnail, then the render is stored only under `<new>`, nothing is written under `<old>`, and
  the call reports effective ETag `<new>`.
  (`test_store_write_uses_downloaded_etag_not_requested_version`)
- **AC8 (memory respects the version):** Given an in-memory entry for the key whose ETag differs from the
  requested `version`, then that entry is not returned, whatever its age; the call goes to the store for
  `version`, then to a render. Given the entry's ETag equals `version`, then it is returned with no storage
  call.
  (`test_memory_entry_with_other_etag_is_not_served_for_version`)
- **AC9 (changed photo):** Given a photo is replaced (new ETag), when its thumbnail is requested, then a new
  thumbnail is rendered and stored under the new ETag, and the thumbnail stored under the old ETag is never
  returned for it.
  (`test_changed_photo_gets_new_thumbnail`)
- **AC10 (trust decision):** Given a `v` that is absent, not a valid fingerprint, or different from the
  photo's ETag in the filename → ETag map (including a photo missing from the map), then
  `trusted_thumbnail_version` returns `None`, and the endpoint calls `get_thumbnail` without `version`
  (today's path) and sends today's headers.
  (`test_mismatched_version_is_not_trusted`)
- **AC11 (store errors):** Given the store read returns `NoSuchKey`/404, then it is a plain miss: no log
  line, no retry. Given the store read or write raises any other storage error, then the thumbnail is
  still returned (rendered from the original as today), one WARNING `thumbnail_store_error` with `key`,
  `size` and `op` (`read` or `write`) and no credentials is logged, and the response status is 200.
  (`test_store_miss_is_silent_and_not_retried`, `test_thumbnail_store_failure_still_serves_thumbnail`)
- **AC12 (cache headers):** Given a trusted `v` and an effective ETag equal to `v`, then the 200 response
  carries `Cache-Control: private, max-age=31536000, immutable`, `ETag: "<v>-<size>"` and `Vary: Cookie`.
  In every other case the headers are exactly today's (`Cache-Control: private, max-age=3600`,
  `Vary: Cookie`, no `ETag`).
  (`test_versioned_thumbnail_is_long_lived`, `test_unversioned_thumbnail_keeps_short_cache`)
- **AC13 (304):** Given a trusted `v` and an `If-None-Match` header containing `"<v>-<size>"` (alone, in a
  comma-separated list, or with a `W/` prefix), then after the existing permission check the server
  answers `304 Not Modified` with no body and the AC12 long-lived headers, with no `HeadObject` and no
  `GetObject` (at most the existing listing refresh). A request that fails the permission check gets the
  same status as today, never 304.
  (`test_matching_if_none_match_returns_304_without_storage`)
- **AC14 (reserved folder name):** Given a tenant configuration whose keep, remove or archive folder name
  is `_thumbs` (case-insensitive), then config validation rejects it with the same error type the schema
  uses for other invalid folder values.
  (`test_thumbs_is_a_reserved_folder_name`)
- **AC15 (store stays out of listings):** Given stored thumbnails exist under `<image_folder>/_thumbs/`,
  then no `_thumbs` object appears in `list_images`, `list_images_with_hashes`, `/api/library/objects`,
  the grid or random-image selection.
  (`test_thumbnail_store_is_not_listed_as_images`)
- **AC16 (backfill):** Given `python -m publisher_v2.tools.backfill_thumbnails --prefix <image_folder>` with
  R2 credentials from the environment, then for every image directly in the folder it ensures a stored
  `w256h256` and `w960h640` thumbnail by calling `ManagedStorage.get_thumbnail` with the listing ETag as
  `version` (no second render path), skips ones already stored (one `HeadObject` each on the store key,
  no download), runs at most `WEB_THUMBNAIL_MAX_CONCURRENCY` renders at once, and prints a JSON summary
  (`built`, `skipped`, `failed`). A second run builds nothing. With `--dry-run` it makes no writes and
  reports what it would build.
  (`test_backfill_skips_existing_and_builds_missing`, `test_backfill_dry_run_writes_nothing`)
- **AC17 (observability):** Given a thumbnail request, then exactly one source line is logged for it:
  `thumbnail_memory_hit` at DEBUG, or `thumbnail_store_hit` or the existing `thumbnail_render` at INFO,
  each with `key` and `size`; a store write logs `thumbnail_store_write` at INFO with `key`, `size` and
  `bytes`.
  (`test_thumbnail_source_is_logged_once`)
- **AC18 (default concurrency 6):** Given `WEB_THUMBNAIL_MAX_CONCURRENCY` is unset, `0`, negative or not an
  integer, then `thumbnail_max_concurrency == 6`; given `5`, then `5`. The PUB-091 tests
  `test_thumbnail_max_concurrency_defaults_to_3` and `test_thumbnail_max_concurrency_invalid_falls_back_to_3`
  are renamed to the names below with the expected value changed, and `CONFIGURATION.md` says 6.
  (`test_thumbnail_max_concurrency_defaults_to_6`, `test_thumbnail_max_concurrency_invalid_falls_back_to_6`)
- **AC19 (production, manual):** Given the change is deployed and the backfill has run, when the dyno is
  restarted and the PUB-091 grid test runs (open app, next picture, open grid, switch page twice, select
  an image, Analyze), then: no R14, H12 or H13; zero `thumbnail_render` logs for backfilled photos; peak
  `sample#memory_total` at most 203 MB (the PUB-091 result); and the median and maximum
  `web_thumbnail_ms` are posted on the PR beside the PUB-091 numbers (8.0 s maximum at 6 slots).
- **AC20 (issue closing):** No GitHub issue is open for this work. If one is filed before the implementing
  PR merges, that PR closes it with `Closes #N`. #345 (PUB-091) is related only, not closed by this item,
  and is already closed.

## Implementation Notes

- Keying the store by ETag, not object key, is what lets moves and archives reuse a thumbnail. AC7 and
  AC10 keep correctness if a copy's ETag differs: it costs one render.
- The ETag of a downloaded original already exists: `download_image` records it in `_last_get_etags`.
  Use it as the store key (AC7); do not add a second ETag source.
- Content-addressed store writes are safe without the `_thumb_generation` guard: bytes under `<E>` are
  by definition rendered from `<E>`. The generation guard keeps covering only the in-memory insert.
  Per-key single-flight (`_thumb_lock`, #140) is unchanged.
- The store write happens inside the render gate, so PUB-091's cap still bounds memory. The store read is
  a small GET and stays outside the gate, like memory hits.
- A store miss (`NoSuchKey`) must not go through the transient-error retry (`_is_transient_s3_error`).
- All boto3 calls stay in `asyncio.to_thread` with the existing tenacity retry layer.
- The grid keeps only filenames today (`gridImages`); add a filename → ETag map from the
  `/api/library/objects` response for building URLs.
- Cost: about 3,200 objects × 2 sizes is roughly 30–60 MB and a few thousand operations once; inside the
  R2 free tier. Storage is at 8.80 of 10 GB, noted, not a blocker.

## Safety

- **Preview mode:** the web app has no preview mode, and the CLI `--preview` path never requests
  thumbnails, so neither changes. The backfill CLI's `--dry-run` is side-effect free (AC16).
- **Auth:** the thumbnail endpoint keeps `verify_view_permissions`; the 304 path runs only after it
  (AC13). Cache headers stay `private` with `Vary: Cookie`.
- **Tenant isolation:** the store lives under each tenant's `image_folder`, and `v` is trusted only against
  that tenant's own listing (AC10), so one tenant can never be served another's thumbnail. A photo
  missing from the listing (deleted) is never trusted and can never get a 304.
- **Immutability:** long-lived headers go out only when the served bytes' effective ETag equals a trusted
  `v` (AC7, AC8, AC12), so a URL marked `immutable` always names the content it returns.
- **Secrets:** the CLI reads R2 credentials from the environment like `tools/migrate_storage.py`; nothing
  is logged beyond keys, sizes and counts.

## Risks

- R2's own documentation does not state that `CopyObject` keeps the ETag. Covered by AC10: a different
  ETag costs one render.
- The listing cache lives 30 s, so a `v` can be trusted for up to 30 s after the photo changed. AC7 and
  AC12 make that safe: the store key and the long-lived headers follow the downloaded ETag, not `v`.
- The browser benefit stays limited to one login while `Vary: Cookie` and the one-hour admin cookie
  remain. The server-side store delivers the main gain regardless.
- The speed gain is estimated, not measured: a ~9 KB R2 GET from the dyno has not been timed. AC19
  measures it.

## Related

- PUB-091 / #345: bounded thumbnail rendering (dependency; related only, not closed by this item).
- #86, #140: in-memory thumbnail cache and invalidation. #87 (SEC-7): `private` + `Vary: Cookie`, kept.
- #184: listings use `Delimiter="/"`, which is what keeps `_thumbs/` out of them.
- Analysis report: https://claude.ai/artifact/KodXXbFwoKQvsygsejuZnn

---

2026-11-29 — Spec hardened for Claude Code handoff (independent architect review applied).
