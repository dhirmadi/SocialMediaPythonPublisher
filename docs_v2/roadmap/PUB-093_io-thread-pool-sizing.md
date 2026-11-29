# PUB-093: Size the Web Worker Thread Pool for Storage I/O

| Field | Value |
|-------|-------|
| **ID** | PUB-093 |
| **Category** | Ops |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | PUB-092 (shipped in v46) |

## User Story

As the operator browsing the admin image grid, I want a page of stored thumbnails to arrive in a
few hundred milliseconds, so that paging through the grid feels instant instead of filling in over
a second or more.

## Problem

Since PUB-092 every grid thumbnail is read from the R2 thumbnail store, and nothing is rendered.
The production grid test on v46 (2026-11-29) measured:

- **One stored thumbnail on its own:** about 100–130 ms. Preview (`w960h640`) requests, which arrive
  one at a time, had a median `web_thumbnail_ms` of 135 ms.
- **Grid thumbnails (`w256h256`), about 90 per page arriving together over HTTP/2:** median 749 ms,
  p90 1.3 s, max 1.6 s, across 269 requests.

Each store read is a blocking boto3 call that runs on the event loop's default thread pool through
`asyncio.to_thread`. The app never sizes that pool, so Python 3.12 uses `min(32, os.cpu_count() + 4)`
threads. The production Eco dyno reports `os.cpu_count() == 8` (checked in a one-off dyno on
2026-11-29), so the pool has **12 threads**. About 90 requests sharing 12 threads, at about 100 ms
each, is 7–8 rounds of about 100 ms. That predicts roughly the 749 ms median that was measured.

**This is a hypothesis, not a measurement.** No log records how long a call waited for a thread, so
the queueing has not been observed directly. Other causes could contribute: R2 latency under 90
concurrent requests, the boto connection pool (32 connections), or per-request work in the app.

The boto pool (`_BOTO_MAX_POOL_CONNECTIONS = 32`, PUB-091) was sized for a 32-thread ceiling that
this dyno never reaches. Its comment says the pool "runs up to min(32, cpu+4) boto calls at once".

## Desired Outcome

- The thread wait is measured in production, so the cause is known rather than inferred.
- If thread queueing is the cause, a page of about 90 stored grid thumbnails has a median
  `web_thumbnail_ms` of at most 400 ms and a max of at most 1.0 s on the Eco dyno.
- Memory stays at or below the PUB-091 ceiling, and renders stay capped by
  `WEB_THUMBNAIL_MAX_CONCURRENCY`.

## Scope

**In scope:**
- Timing on the thumbnail store-hit log: how long the read waited for a thread (`thread_wait_ms`)
  and how long the R2 read took (`store_get_ms`).
- A runtime setting, `WEB_IO_THREADS`, that sizes the event loop's default thread pool when the web
  app starts. It defaults to 32.
- The boto connection pool is never smaller than the thread pool.
- Docs: a row for the setting in `CONFIGURATION.md`, and a corrected PUB-091 pool comment.
- A production A/B check at 12 threads (today's size) and at the new default.

**Out of scope:**
- An async S3 client (aioboto3 / aiobotocore). It would remove the thread hop entirely, but changes
  every storage call. Revisit if this item's measurements show the thread pool is not the bottleneck.
- AnyIO's separate thread limiter, which FastAPI uses for sync dependencies such as
  `get_request_service` (default 40 tokens).
- Changing the render cap, the thumbnail store, or the browser cache headers (PUB-091 / PUB-092).
- The CLI workflow (`app.py`). It does not start the web lifespan, and its thread pool is unchanged.
- Dropbox storage. Its calls also use `to_thread`, so they share the larger pool, but they are not
  measured or tuned here.

## Acceptance Criteria

- **AC1 (thread wait is logged):** Given a thumbnail served from the R2 store, when the
  `thumbnail_store_hit` log line is written, then it carries `thread_wait_ms` (time from submitting
  the read to its thread starting) and `store_get_ms` (time the R2 read took inside the thread). Both
  are non-negative numbers. No log line gains a credential, a presigned URL or a response body.
- **AC2 (setting):** Given `WEB_IO_THREADS` is unset, then `RuntimeSettings.io_threads` is 32. Given an
  integer from 4 to 64, then that value is used. Given a non-integer or a value outside 4–64, then the
  default 32 is used. The fallback is silent, like `WEB_THUMBNAIL_MAX_CONCURRENCY` and the other
  `_int_env` settings.
- **AC3 (pool sized at startup):** Given the web app starts, when the lifespan runs, then the running
  loop's default executor is a `ThreadPoolExecutor` with `max_workers == io_threads`. A call through
  `asyncio.to_thread` runs on it, which is visible through its thread-name prefix. The executor is
  shut down when the lifespan ends.
- **AC4 (concurrency follows the setting):** Given `io_threads = N` and more than N concurrent
  store-hit thumbnail reads that each block, then at most N reads run at once and all of them complete.
- **AC5 (boto pool is never smaller):** Given `io_threads = N`, when `ManagedStorage` builds its boto
  client, then `max_pool_connections` is `max(32, N)`. The PUB-091 pool test is updated to state this,
  and the PUB-091 comment is corrected.
- **AC6 (renders stay capped):** Given `io_threads` is larger than `WEB_THUMBNAIL_MAX_CONCURRENCY`, when
  more distinct uncached thumbnails are requested than the render cap, then no more than
  `WEB_THUMBNAIL_MAX_CONCURRENCY` renders run at once. The existing PUB-091 cap tests pass unchanged.
- **AC7 (CLI unchanged):** Given the CLI workflow runs (including `--preview`), then it does not set a
  default executor. Preview stays free of side effects.
- **AC8 (production A/B, manual):** Given v-next is deployed, when the operator runs the same grid
  test (open the grid, change page twice) twice, once with `WEB_IO_THREADS=12` (today's pool) and once
  unset (32), then the PR records for each run:
  - the median and max `web_thumbnail_ms` for `w256h256`;
  - the median `thread_wait_ms` and `store_get_ms`;
  - peak `memory_total`.

  The unset run meets the Desired Outcome targets, or the PR records why not (see Success Metrics).
  The config var is removed after the A/B.
- **AC9 (no linked issue):** Given this item ships, when its PR merges, then no issue needs closing.
  The PR body says so.

## Implementation Notes

- Set the pool in `web/app.py` `lifespan`:
  `asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=n, thread_name_prefix="pv2-io"))`.
  Then shut it down on exit (`executor.shutdown(wait=False, cancel_futures=True)`, or rely on
  `loop.shutdown_default_executor()` when the server's `asyncio.run` ends; pick one and test it).
- Measuring `thread_wait_ms`: record `time.monotonic()` before `asyncio.to_thread`, and wrap the
  callable so that its first line records the start time inside the thread. The difference is the
  wait. Keep the wrapper local to the store read; do not change every `to_thread` call.
- `load_runtime_settings` parses `WEB_THUMBNAIL_MAX_CONCURRENCY` through `_int_env` with a silent
  fallback. Follow that pattern (#143: request paths read the snapshot, never the environment).
- Memory: more threads let more store reads (about 9 KB each) and HEADs run at once. Renders, which
  hold full originals, stay behind the render gate. An idle thread costs little resident memory
  (its 8 MB stack is virtual).
- Test boundaries: as in PUB-091/PUB-092, fake only the boto3 client. Use a blocking fake (an
  `Event`) to count concurrent reads for AC4.

## Risks

- **The hypothesis is wrong.** If `thread_wait_ms` at 12 threads is small compared with
  `store_get_ms`, more threads will not help. The A/B at AC8 exposes this, and the instrumentation
  still pays for itself.
- **R2 slows down under more parallel requests from one dyno.** Then `store_get_ms` rises at 32
  threads, and the gain is smaller. The A/B records it.
- **Unbounded blocking work elsewhere.** Other `to_thread` callers (originals for analyse, Dropbox
  calls) also gain parallelism. For a single admin this is minor; peak memory in AC8 checks it.
- **`os.cpu_count()` is not the dyno's real CPU share.** An Eco dyno shares CPU, so the 8 reported CPUs
  are not 8 cores of capacity. The reads are I/O-bound, so this matters little, but CPU-heavy work
  must not be moved into this pool.

## Success Metrics

| Metric | Today (v46, 12 threads) | Target (32 threads) |
|---|---|---|
| Grid thumbnail median `web_thumbnail_ms` | 749 ms | ≤ 400 ms |
| Grid thumbnail max | 1.6 s | ≤ 1.0 s |
| Median `thread_wait_ms` | not measured | a small share of `web_thumbnail_ms` |
| Peak memory | 152 MB | ≤ 203 MB (PUB-091 ceiling) |

Decision rule: if at 12 threads the median `thread_wait_ms` is less than half the median
`web_thumbnail_ms`, thread queueing is not the main cause. Keep the instrumentation, keep the pool
at 32 only if the A/B shows no regression, and propose the next step from the measured split (for
example, an async S3 client).

## Related

- [PUB-091](archive/PUB-091_bounded-thumbnail-rendering.md): render cap and boto pool size (32).
- [PUB-092](archive/PUB-092_r2-thumbnail-store.md): R2 thumbnail store. Its summary records the
  749 ms median and names this follow-up.
- [PR #347 production comment](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/347#issuecomment-7255180657).
- Python docs: `loop.set_default_executor`, `asyncio.to_thread`, and `ThreadPoolExecutor`'s default
  `max_workers = min(32, os.cpu_count() + 4)`.
