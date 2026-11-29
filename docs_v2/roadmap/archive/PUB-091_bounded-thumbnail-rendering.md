# PUB-091: Bound Thumbnail Rendering Memory

| Field | Value |
|-------|-------|
| **ID** | PUB-091 |
| **Category** | Ops |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-11-29 |
| **Dependencies** | — |

**Verified:** PR [#346](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/346), merge commit `8dbe0ca`, deployed as v44; #345 closed; 2073 passed / 2 skipped, coverage 93.70% overall; ruff + mypy clean. AC9 in production: cap 3 (v44) kept memory low but failed the wait criterion, so `WEB_THUMBNAIL_MAX_CONCURRENCY=6` was set (v45) and passed: max thumbnail 8.0 s, peak memory 203 MB, no R14. PUB-092 later made 6 the default.

## User Story

As the operator of a 512 MB Eco dyno, I want opening the admin image grid to keep memory well under
quota, so that a vision analysis started right after it completes instead of losing its worker.

## Problem

Issue #345. On 2026-11-28, with release v41 (`546a1b38`) and the buildpack default `WEB_CONCURRENCY=2`,
opening the image grid on `fetlife-production-org` exhausted dyno memory twice:

- **18:47 UTC.** About 40 `w256h256` thumbnail requests fired at once and urllib3 logged
  "Connection pool is full". At 18:47:27 Heroku logged `mem=562M(109.7%)` and R14. Memory then stayed
  at 562 MB for 28 minutes with almost no traffic, with R14 every ~22 s (77 times), until a restart at
  19:15.
- **20:06 UTC.** Page switching produced about 190 thumbnail requests, with pool warnings from
  20:06:36. At 20:06:44 Heroku logged `mem=649M(126.9%)`. An analysis started at 20:06:52, with the
  dyno already over quota. At 20:07:00 the router returned H13, and uvicorn's supervisor killed the
  worker because it missed its 5 s health-check ping (there was no R15).

The code causes:

1. `ManagedStorage.get_thumbnail` deduplicates requests for the same key only (`_thumb_lock`, #140).
   Distinct keys each download the full original and render it in the default thread pool (12 threads
   on these dynos), so nothing bounds in-flight renders by memory. Pillow's `thumbnail()` already uses
   `draft()` for JPEGs, so the cost of each render is mostly the downloaded original plus buffer copies.
2. The boto3 client keeps the default `max_pool_connections=10`, below the thread-pool ceiling, so
   connections are discarded and reopened under load.
3. `utils/images.resize_image_bytes` (vision analysis) decodes the full image (about 72 MB for 24 MP RGB)
   before downsizing.
4. After a threaded burst, glibc malloc keeps the freed memory, so a transient peak becomes the process
   high-water mark. Mitigated operationally with `MALLOC_ARENA_MAX=2` (release v43) and
   `WEB_CONCURRENCY=1` (v42).

## Desired Outcome

Thumbnail renders are capped process-wide, so peak memory from the grid is bounded and small. The R2
pool no longer churns. Analysis decodes JPEGs at reduced scale. Each render logs its queue wait, so the
cap can be tuned against the 30 s router timeout.

## Scope

**In scope:** a process-wide render semaphore in `services/managed_storage.py`; the new setting
`WEB_THUMBNAIL_MAX_CONCURRENCY`; a `thumbnail_render` log with `queue_wait_ms`/`render_ms`; an explicit boto
pool size; `draft()` in `resize_image_bytes`; documentation of the setting and of the small-dyno memory
settings.

**Out of scope:** the Dropbox storage backend (it uses server-side thumbnails); Heroku dyno size; the uvicorn
health-check timeout (a symptom of swapping, not a cause); cancelling abandoned requests server-side.

## Acceptance Criteria

- **AC1:** Given `WEB_THUMBNAIL_MAX_CONCURRENCY` is unset, `0`, negative or not an integer, when runtime
  settings load, then `thumbnail_max_concurrency == 3`; given `5`, then `5`.
  (`test_thumbnail_max_concurrency_setting`, `test_thumbnail_max_concurrency_defaults_to_3`,
  `test_thumbnail_max_concurrency_invalid_falls_back_to_3`)
- **AC2:** Given a cap of N and more than N concurrent `get_thumbnail` calls on distinct keys, then no more
  than N download+render spans are ever in flight, and all calls complete.
  (`test_distinct_key_renders_never_exceed_the_cap`)
- **AC3:** Given the cap is saturated, when a cached thumbnail is requested, then it is served without
  waiting for a slot. (`test_cache_hits_are_served_while_the_cap_is_saturated`)
- **AC4:** Given a render fails or a queued call is cancelled, then its slot is released.
  (`test_failed_render_releases_its_slot`, `test_cancelled_waiter_does_not_leak_a_slot`)
- **AC5:** Given two `ManagedStorage` instances (two tenants), then they share one cap, and the gate keeps
  working across event loops. (`test_cap_is_shared_across_storage_instances`,
  `test_gate_survives_an_event_loop_change`)
- **AC6:** Given a thumbnail regeneration, then one `thumbnail_render` log is emitted with integer
  `queue_wait_ms` and `render_ms`; a cache hit emits none.
  (`test_render_logs_queue_wait_and_render_time`, `test_cache_hit_logs_no_render`)
- **AC7:** The boto client is built with `max_pool_connections == 32`.
  (`test_boto_pool_matches_thread_pool_ceiling`)
- **AC8:** Given a large JPEG, `resize_image_bytes` decodes it at reduced scale (the source of the final
  resize is at most 2× the target), with output dimensions identical to before, including odd sizes and
  grayscale/CMYK inputs, which come out as RGB.
  (`test_large_jpeg_is_decoded_at_reduced_scale`, `test_draft_preserves_exact_output_dimensions_for_odd_sizes`,
  `test_grayscale_and_cmyk_jpegs_resize_to_rgb`)
- **AC9 (production, manual):** Given the change is deployed, when the grid is opened, pages are switched
  twice and Analyze runs, then: no R14, H12 or H13; no "Connection pool is full"; peak
  `sample#memory_total` well under 512 MB and back near baseline within about 2 minutes; and max
  `queue_wait_ms + render_ms` under 10 000.
- **AC10:** Given this item ships, when its implementing PR merges, then #345 is closed with
  `Closes #345` in the PR body.

## Risks

- Abandoned thumbnail requests are not cancelled server-side, so a page switch queues the old page
  behind the cap. AC9's wait criterion catches this. The fix is to raise the cap while memory has
  headroom.
- A stalled R2 GET holds its slot through the boto read timeout and retries (up to ~3 minutes), so a few
  stalls can starve the whole grid. Accepted: before the cap, a stalled R2 already left every parallel
  thumbnail waiting just as long, so the grid hit H12 either way; the download must stay inside the gate
  because its bytes are the memory being capped. Revisit with a short-timeout, no-retry thumbnail
  download if AC9 or production logs show slow `thumbnail_render` spans while R2 is healthy.

## Related

- #345 (closed by this item); verification comment
  https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/345#issuecomment-7245261622
- #140 (thumbnail cache single-flight), #143 (RuntimeSettings), PUB-041 (vision resize). These are
  context only and are not closed here.
- PUB-077 assumed the old shared Heroku Postgres. Mentioned only; not closed here.
