# PUB-093: Size the Web Worker Thread Pool for Storage I/O

| Field | Value |
|-------|-------|
| **ID** | PUB-093 |
| **Category** | Ops |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-11-29 |
| **Dependencies** | PUB-092 (shipped in v46) |

**Verified:** PR [#351](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/351), merge commit `cb8d061`, deployed as v47; 2140 passed / 2 skipped, coverage 94% overall; ruff check + ruff format --check clean; mypy clean. AC14 production A/B recorded in PR [#352](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/352) (merge commit `e442cb3`): queueing confirmed, default kept at 32; grid thumbnail median 476 → 289 ms, p90 1063 → 656 ms, thread wait 320 → 114 ms, peak memory 136 MB, no R14. The second ABBA pair ran the other way; see the summary.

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
  p90 1.3 s, max 1.6 s, across 269 requests (the `w256h256` subset of the 273 store hits the PUB-092
  summary records).

Each store read is a blocking boto3 call that runs on the event loop's default thread pool through
`asyncio.to_thread` (`ManagedStorage._get_stored_object`). The app never sizes that pool, so Python
3.12 uses `min(32, os.cpu_count() + 4)` threads. The production Eco dyno reports
`os.cpu_count() == 8` (checked in a one-off dyno on 2026-11-29), so the pool has **12 threads**.

**What the queueing model predicts.** About 90 reads sharing 12 threads at about 100 ms each run in
7–8 rounds. Waits spread evenly from 0 to about 700 ms, so the model predicts a **max of about
800 ms** and a **median of about 450 ms** (about 350 ms waiting plus about 100 ms reading). The
measured median (749 ms) and max (1.6 s) are both higher. Thread queueing can therefore explain
part of the latency, but about 300 ms of the median is not explained by it.

**This is a hypothesis, not a measurement.** No log records how long a call waited for a thread, so
the queueing has not been observed directly. Other contributors are likely: R2 latency under 90
concurrent requests, the boto connection pool (32 connections), GIL contention among threads doing
TLS reads, AnyIO's thread hop for the synchronous `verify_view_permissions` dependency (inside
`web_thumbnail_ms`), or per-request work in the app.

The boto pool (`_BOTO_MAX_POOL_CONNECTIONS = 32`, PUB-091) was sized for a 32-thread ceiling that
this dyno never reaches. Its comment says the pool "runs up to min(32, cpu+4) boto calls at once".

## Desired Outcome

- The thread wait is measured in production, so the share of latency it causes is known rather than
  inferred.
- The thread pool is sized explicitly (default 32) instead of by the dyno's reported CPU count, and
  the size in effect is visible in the startup log.
- A repeatable A/B (AC14) decides, by a fixed rule, whether 32 threads is kept and what comes next.
- If thread queueing is confirmed, grid thumbnail p90 `web_thumbnail_ms` is at most 1.0 s on the Eco
  dyno at 32 threads.
- Peak memory stays at or below 203 MB (the v45 measured peak; the Eco quota is 512 MB) with no R14,
  and renders stay capped by `WEB_THUMBNAIL_MAX_CONCURRENCY`.

## Scope

**In scope:**
- Timing on the thumbnail store-hit log: how long the read waited for a thread (`thread_wait_ms`)
  and how long the R2 read took (`store_get_ms`).
- A runtime setting, `WEB_IO_THREADS`, that sizes the event loop's default thread pool when the web
  app starts. It defaults to 32. A startup log line records the size.
- The boto connection pool is never smaller than the thread pool.
- Docs: a row for the setting in `CONFIGURATION.md`, and a corrected PUB-091 pool comment.
- A production A/B check at 12 threads (today's size) and at the new default.

**Out of scope:**
- An async S3 client (aioboto3 / aiobotocore). It would remove the thread hop entirely, but changes
  every storage call. Revisit if this item's measurements show the thread pool is not the bottleneck.
- AnyIO's separate thread limiter, which FastAPI uses for sync dependencies such as
  `get_request_service` and `verify_view_permissions` (default 40 tokens). Its hop is inside
  `web_thumbnail_ms` but is not measured here.
- A `correlation_id` on `thumbnail_store_hit`. The storage layer has no request context, and passing
  one down would change the storage API. The A/B compares medians over the same time window instead.
- Timing the HEAD (`head_object`) that runs before the store GET when a request has no trusted `v`.
  The grid always sends a trusted `v`, so the A/B does not hit it.
- Changing the render cap, the thumbnail store, or the browser cache headers (PUB-091 / PUB-092).
- The CLI workflow (`app.py`). It does not start the web lifespan, and its thread pool is unchanged.
- Offline tools (`tools/migrate_storage.py`, `tools/backfill_thumbnails.py`). They build
  `ManagedStorage` from the environment, so a `WEB_IO_THREADS` above 32 also enlarges their boto pool
  (AC8). Their thread pool is unchanged. This is harmless and not tuned here.
- Dropbox storage. Its calls also use `to_thread`, so they share the larger pool, but they are not
  measured or tuned here.

## Acceptance Criteria

- **AC1 (thread wait is logged):** Given the default executor has one worker that is busy for 50 ms,
  and the fake `get_object` takes 30 ms, when a store-hit thumbnail read is started during that
  busy time, then its `thumbnail_store_hit` line carries `thread_wait_ms` of at least 40 and
  `store_get_ms` of at least 25. Both are `int` values, computed as `int(seconds * 1000)` like
  `queue_wait_ms`. `thread_wait_ms` runs from just before `asyncio.to_thread` until the callable
  starts in a worker thread; `store_get_ms` runs from that start until the R2 body has been read.
- **AC2 (timings describe the successful attempt):** Given the first store GET takes 60 ms and then
  raises a retryable error once, and the second GET succeeds at once, when `_managed_retry` retries,
  then the `thumbnail_store_hit` line's `store_get_ms` is below 50 (the second attempt's value, not a
  sum over attempts).
- **AC3 (no secrets in the log):** Given a store hit, then the `thumbnail_store_hit` line's fields are
  exactly `timestamp`, `message`, `key`, `size`, `thread_wait_ms` and `store_get_ms`. No credential,
  presigned URL or response body is logged.
- **AC4 (setting):** Given `WEB_IO_THREADS` is unset or empty, then `RuntimeSettings.io_threads` is
  32. Given an integer from 4 to 64 inclusive, then that value is used. Given a non-integer, or an
  integer below 4 or above 64, then the default 32 is used. The fallback is silent (no log, no
  error), using the same `_int_env` parse as `WEB_THUMBNAIL_MAX_CONCURRENCY`; the 4–64 range is new
  to this setting. Constructing `RuntimeSettings(io_threads=...)` directly outside 4–64 raises a
  validation error.
- **AC5 (helper sizes `to_thread`):** Given `install_io_executor(loop, N)` has run on the running
  loop, when code on that loop calls `asyncio.to_thread`, then the callable runs in a thread whose
  name starts with `pv2-io`.
- **AC6 (helper never leaks an executor):** Given the loop already has a default executor, when
  `install_io_executor(loop, N)` runs, then the old executor is shut down (`wait=False`) and an
  `io_executor_replaced` warning is logged. Given the loop has none, no warning is logged.
- **AC7 (concurrency follows the setting):** Given `install_io_executor(loop, N)` has run and N + 2
  store-hit thumbnail reads for distinct keys, each with a trusted version, are started at once with
  a fake `get_object` that blocks until released, then the number of reads inside `get_object`
  reaches N and is still N 50 ms later, and all N + 2 reads complete after release.
- **AC8 (boto pool is never smaller):** Given `io_threads = N`, when `ManagedStorage` builds its boto
  client, then `max_pool_connections` is `max(32, N)` (32 for N = 12, 64 for N = 64). The PUB-091
  pool test is updated to state this, and the PUB-091 comment is corrected.
- **AC9 (lifespan installs first, from settings):** Given the web lifespan starts, then it calls
  `install_io_executor` with `app.state.runtime_settings.io_threads`, after the settings snapshot is
  set and before `init_db` and before `to_thread(get_service)`.
- **AC10 (startup log):** Given the web lifespan starts, then it logs `io_executor_installed` with
  `threads` equal to `io_threads`.
- **AC11 (pool lifetime):** Given the lifespan's shutdown block runs, then the `to_thread` calls in
  it (such as `ManagedStorage.aclose()` during factory shutdown) succeed, and a `to_thread` call on
  the same loop after the lifespan has exited also succeeds. The lifespan does not shut the executor
  down itself; the loop's `shutdown_default_executor()`, run by `asyncio.run` / `asyncio.Runner`,
  does.
- **AC12 (renders stay capped):** The existing PUB-091 render-cap tests pass unchanged. (The render
  gate is an asyncio semaphore acquired before any thread hop, so the pool size cannot raise the
  number of renders.)
- **AC13 (CLI unchanged):** Given the CLI module `publisher_v2.app`, then it does not reference
  `install_io_executor` or `set_default_executor`. Preview stays free of side effects.
- **AC14 (production A/B, manual):** Given v-next is deployed, the operator runs four grid tests in
  ABBA order. Each restart is checked by the `io_executor_installed` line before testing.
  1. `heroku config:set WEB_IO_THREADS=12` (restarts; log shows `threads=12`). Run the test.
  2. `heroku config:unset WEB_IO_THREADS` (restarts; the code default applies; log shows
     `threads=32`). Run the test.
  3. `heroku ps:restart` (log shows `threads=32`). Run the test.
  4. `heroku config:set WEB_IO_THREADS=12` (log shows `threads=12`). Run the test.
  5. `heroku config:unset WEB_IO_THREADS` to leave production on the code default.

  **The grid test:** the same desktop browser window and size every time, DevTools open with
  "Disable cache" on, grid page size set to 100 before the first run. Open the grid on page 1 and
  scroll to the bottom (warm-up, discarded). Then go to pages 2, 3 and 4, scrolling each to the
  bottom, and wait until every thumbnail has loaded before moving on.

  **The analysis** uses only pages 2–4 of each run: `web_thumbnail` lines with `size=w256h256` and no
  `not_modified`, and `thumbnail_store_hit` lines with `size=w256h256`, from the same time window.
  If that window has any `thumbnail_render` line, its key is dropped from the medians. Each arm's
  figures pool its two runs.

  For each run and for each arm the PR records:
  - the request count, median, p90 and max `web_thumbnail_ms`;
  - the median `thread_wait_ms` and `store_get_ms`;
  - peak `memory_total`, and whether any R14 appeared.

  The PR then applies the decision rule in Success Metrics and records which outcome it reached.
- **AC15 (no linked issue):** Given this item ships, when its PR merges, then no issue needs closing.
  The PR body says so.

## Implementation Notes

- **Helper module.** Create `publisher_v2/web/io_executor.py` with
  `install_io_executor(loop: asyncio.AbstractEventLoop, n: int) -> ThreadPoolExecutor`. It reads the
  loop's current default executor (`getattr(loop, "_default_executor", None)`, a CPython attribute;
  comment why), shuts it down with `wait=False` and logs `io_executor_replaced` if one exists, builds
  `ThreadPoolExecutor(max_workers=n, thread_name_prefix="pv2-io")`, calls
  `loop.set_default_executor(...)`, logs `io_executor_installed` with `threads=n`, and returns the
  executor. `web/app.py` imports it by name, so tests can patch
  `publisher_v2.web.app.install_io_executor`.
- **Where in the lifespan (AC9).** Right after `app.state.runtime_settings = load_runtime_settings()`,
  before `init_db` and before `await asyncio.to_thread(get_service)`. Installing later would replace
  the loop's lazily created 12-thread default executor; AC6 makes that safe, but it should not happen.
- **Why no explicit shutdown (AC11).** An `executor.shutdown()` at the end of the lifespan would make
  later `to_thread` calls on the same loop fail with "cannot schedule new futures after shutdown".
  `ManagedStorage.aclose()` calls `to_thread`, and `tests/web/test_forwarded_scheme_real_app.py`
  runs `async with lifespan(app)` on the test loop. `asyncio.run` and `asyncio.Runner` (uvicorn,
  anyio's TestClient portal, pytest-asyncio's loop) already call `loop.shutdown_default_executor()`
  on exit.
- **Measuring the timings (AC1, AC2).** In `_get_stored_object`, record `time.monotonic()` just before
  `asyncio.to_thread`. Make the first line of `_get` record `time.monotonic()` again, and record a
  third time after the body read. Return the two durations with the bytes (for example a small
  result dataclass). A contextvar does not work, because `to_thread` runs the callable in a copied
  context. Each `_managed_retry` attempt measures itself, so the value returned is the successful
  attempt's. `_read_stored_thumbnail` puts both numbers on the `thumbnail_store_hit` line. Keep this
  local to the store read; do not change other `to_thread` calls. Tests must not patch
  `time.monotonic`: asyncio and tenacity read the same clock.
- **Setting (AC4).** `load_runtime_settings` parses `WEB_THUMBNAIL_MAX_CONCURRENCY` through `_int_env`
  with a silent fallback. Follow that parse and add the 4–64 range check (#143: request paths read
  the snapshot, never the environment). `RuntimeSettings` gains
  `io_threads: int = Field(default=32, ge=4, le=64)`.
- **Boto pool (AC8).** `ManagedStorage.__init__` already has `self._settings` before it builds
  `BotoConfig`. Use `max(_BOTO_MAX_POOL_CONNECTIONS, self._settings.io_threads)`. The client is built
  once per `ManagedStorage`, which the tenant factory caches.
- **What `web_thumbnail_ms` covers.** It starts in `get_request_telemetry`, after the
  `get_request_service` hop, and includes the `verify_view_permissions` hop. It excludes middleware
  time, so it is not comparable with browser-side timings.
- **Memory.** More threads let more store reads and HEADs run at once. Each store read holds one
  small stored thumbnail (an estimate of about 9 KB for `w256h256`, not measured). Renders, which
  hold full originals, stay behind the render gate, which holds no thread while waiting. An idle
  thread costs little resident memory (its 8 MB stack is virtual).
- **Test boundaries.** As in PUB-091/PUB-092, fake only the boto3 client. The handoff lists the fakes
  and fixtures each test needs.

## Risks

- **The hypothesis is wrong, or only partly right.** The model already leaves about 300 ms of the
  median unexplained. If `thread_wait_ms` at 12 threads is small compared with `web_thumbnail_ms`,
  more threads will not help much. The A/B at AC14 exposes this, and the instrumentation still pays
  for itself.
- **R2 slows down under more parallel requests from one dyno.** Then `store_get_ms` rises at 32
  threads, and the gain is smaller. The A/B records it.
- **GIL contention.** 32 threads reading TLS responses compete for the GIL with the event loop. This
  can inflate `store_get_ms`, `thread_wait_ms` and `web_thumbnail_ms` together. The regression branch
  of the decision rule catches a net loss.
- **Noise.** One dyno, one browser and shared R2 give noisy numbers. ABBA order, a discarded warm-up
  page, two runs per arm, and p90 instead of max for the target reduce it but do not remove it. The
  tolerance bands in the decision rule absorb small differences.
- **Unbounded blocking work elsewhere.** Other `to_thread` callers (originals for analyse, Dropbox
  calls) also gain parallelism. For a single admin this is minor; peak memory in AC14 checks it.
- **`os.cpu_count()` is not the dyno's real CPU share.** An Eco dyno shares CPU, so the 8 reported CPUs
  are not 8 cores of capacity. The reads are I/O-bound, so this matters little, but CPU-heavy work
  must not be moved into this pool.

## Success Metrics

| Metric | Today (v46, 12 threads, one run) | Used for |
|---|---|---|
| Grid thumbnail median `web_thumbnail_ms` | 749 ms | decision rule |
| Grid thumbnail p90 `web_thumbnail_ms` | 1.3 s | decision rule; target ≤ 1.0 s if confirmed |
| Grid thumbnail max `web_thumbnail_ms` | 1.6 s | recorded only |
| Median `thread_wait_ms` | not measured | decision rule |
| Median `store_get_ms` | not measured | recorded only (explains a gain or a loss) |
| Peak memory | 152 MB | decision rule (≤ 203 MB, no R14) |

Under the queueing model, 32 threads run 90 reads in about 3 rounds, so waits spread from 0 to about
200 ms and the median `thread_wait_ms` falls to about 100 ms, from about 350 ms at 12 threads. If the
unexplained ~300 ms stays the same, the median `web_thumbnail_ms` lands near 500 ms. It may not stay
the same: if it comes from R2 or the GIL, it can grow with concurrency.

**Decision rule.** Compare the two arms' pooled figures (AC14). Check the outcomes in this order and
take the first that matches:

1. **Regression:** at 32 threads the median `web_thumbnail_ms` is more than 10% above the 12-thread
   arm, or the p90 is more than 20% above it, or peak memory is above 203 MB, or any R14 appeared.
   Open a follow-up to set the default to 12, and record why.
2. **Queueing confirmed:** the 12-thread arm's median `thread_wait_ms` is at least 100 ms, the
   32-thread arm's median `thread_wait_ms` is at most half of it, and the median `web_thumbnail_ms`
   fell by at least half as much as the median `thread_wait_ms` fell. Keep the default at 32. Record
   whether the p90 target (≤ 1.0 s) was met; if not, propose the next step from the measured split.
3. **Queueing not the main cause:** anything else. Keep the default at 32 (no regression was found),
   keep the instrumentation, and propose the next step from the measured split (for example, an
   async S3 client, or a look at the AnyIO hop).

## Related

- [PUB-091](archive/PUB-091_bounded-thumbnail-rendering.md): render cap and boto pool size (32); the
  203 MB peak was measured there at v45.
- [PUB-092](archive/PUB-092_r2-thumbnail-store.md): R2 thumbnail store. Its summary records the
  749 ms median and names this follow-up.
- [PR #347 production comment](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/347#issuecomment-7255180657).
- Python docs: `loop.set_default_executor`, `loop.shutdown_default_executor`, `asyncio.to_thread`, and
  `ThreadPoolExecutor`'s default `max_workers = min(32, os.cpu_count() + 4)`.

---

2026-11-29 — Spec hardened for Claude Code handoff (two independent reviews). The queueing model now
predicts the max, not the median. The absolute 400 ms median target is replaced by an ordered,
exhaustive decision rule with tolerance bands. The A/B is ABBA, cache-free, page size 100, with a
warm-up page and a startup log that confirms the pool size. The timings are pinned to the successful
retry attempt and tested with measurable delays. The pool work is split into helper, replacement,
ordering, startup log and lifetime ACs. 203 MB is labelled as the v45 peak, not a ceiling.
