# PUB-093 — Size the Web Worker Thread Pool for Storage I/O: Implementation Summary

**Status:** Done (shipped in v47, 2026-11-29; AC14 A/B queueing confirmed)
**Date:** 2026-11-29
**Spec:** [PUB-093_io-thread-pool-sizing.md](PUB-093_io-thread-pool-sizing.md) · **Plan:** [PUB-093_plan.yaml](PUB-093_plan.yaml)

## Files Changed
- `publisher_v2/src/publisher_v2/web/io_executor.py` (new) — `install_io_executor(loop, n)`: shuts down
  any existing default executor (`io_executor_replaced` warning), installs a `pv2-io` `ThreadPoolExecutor`,
  logs `io_executor_installed threads=n`.
- `publisher_v2/src/publisher_v2/web/app.py` — lifespan installs the executor right after the settings
  snapshot, before `init_db` and `to_thread(get_service)`; no shutdown at lifespan exit.
- `publisher_v2/src/publisher_v2/config/runtime_settings.py` — `io_threads: int = Field(default=32, ge=4,
  le=64)`; `WEB_IO_THREADS` parsed via `_int_env` with a silent fallback outside 4–64.
- `publisher_v2/src/publisher_v2/services/managed_storage.py` — `_StoredRead` dataclass;
  `_get_stored_object` times thread wait and the R2 read per attempt; `thumbnail_store_hit` carries
  `thread_wait_ms` and `store_get_ms`; boto `max_pool_connections = max(32, io_threads)`; PUB-091 comment
  corrected.
- `docs_v2/05_Configuration/CONFIGURATION.md` — `WEB_IO_THREADS` row.
- Tests: `tests/web/test_io_executor.py` (new), `test_r2_thumbnail_store.py` (one-shot error option on
  `_CountingS3`), `test_runtime_settings.py` (`WEB_IO_THREADS` in `_ENV_KEYS`),
  `test_managed_thumbnail_concurrency.py` (`_storage(io_threads=...)`, pool test parametrized),
  `test_app_cli.py`.

## Acceptance Criteria
- [x] AC1 — thread wait and R2 read timed (test: `test_store_hit_log_carries_thread_wait_and_get_timings`)
- [x] AC2 — timings describe the successful retry attempt (test: `test_store_hit_timings_describe_successful_retry_attempt`)
- [x] AC3 — store-hit fields exactly `timestamp, message, key, size, thread_wait_ms, store_get_ms` (test: `test_store_hit_log_fields_are_exactly_key_size_and_timings`)
- [x] AC4 — `WEB_IO_THREADS` parse and validation (tests: `test_io_threads_defaults_to_32_when_unset_or_empty`, `test_io_threads_accepts_values_in_range`, `test_io_threads_falls_back_silently_when_invalid_or_out_of_range`, `test_io_threads_rejects_out_of_range_direct_construction`)
- [x] AC5 — `to_thread` runs on `pv2-io` threads (test: `test_install_io_executor_runs_to_thread_on_pv2_io_threads`)
- [x] AC6 — replaced executor is shut down and warned (tests: `test_install_io_executor_shuts_down_replaced_executor`, `test_install_io_executor_logs_no_warning_on_fresh_loop`)
- [x] AC7 — concurrency bounded by `io_threads` (test: `test_concurrent_store_reads_bounded_by_io_threads`)
- [x] AC8 — boto pool `max(32, N)` (test: `test_boto_pool_matches_thread_pool_ceiling`, parametrized; the 12→32 case passes trivially by design)
- [x] AC9 — lifespan installs first, from settings (test: `test_lifespan_installs_io_executor_before_init_db_and_get_service`)
- [x] AC10 — startup log (test: `test_lifespan_logs_io_executor_installed_with_thread_count`)
- [x] AC11 — pool lives through lifespan shutdown and after (test: `test_to_thread_works_during_and_after_lifespan_shutdown`; stricter than the handoff recipe — it also asserts both calls run on `pv2-io` threads, so it fails without the install)
- [x] AC12 — existing PUB-091 render-cap tests pass unchanged
- [x] AC13 — CLI never installs the executor (test: `test_cli_never_installs_io_executor`; static check, passes by construction)
- [x] AC14 — production A/B (manual): run 2026-11-29 on v47 (config releases v48–v51), recorded below
- [x] AC15 — no linked issue; PR body says so

## Test Results
Full suite, random order (seed 2527928110, code-reviewer run): 2140 passed, 2 skipped, 0 failed.
Also green with `-p no:randomly`. The 25 new or changed tests passed 5 further random-order runs.

## Quality Gates
- Format: ✅ (259 files unchanged)
- Lint: ✅
- Type check: ✅ (63 source files)
- Tests: 2140 passed, 0 failed
- Coverage: 94% overall; `io_executor.py` 100%, `runtime_settings.py` 99%, `managed_storage.py` 94%, `web/app.py` 95%

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS — all gates rerun, all 15 test names match the handoff, two mutations
  (no executor install; summed retry timings) each caught. Nits: the AC1 40 ms threshold leaves ~10 ms of
  setup slack (lengthen the busy sleep if it ever flakes); the summary was not yet written; the config row
  could mention the offline-tool boto pool.
- `security-auditor`: PASS WITH NITS — no secrets or bodies logged, setting bounded to 64, CLI/preview
  untouched, shutdown order safe under uvicorn's `asyncio.Runner`. Nits: `loop._default_executor` reads
  `None` under uvloop (not installed today); the replaced warning may be louder than needed.

All 16 handoff test names existed exactly once (checked by script before the handoff was deleted on archive).

## Linked Issues
- None. No issue is closed by this item (AC15).

## AC14 — Production A/B record
Run 2026-11-29, 16:21–16:36 UTC, on `fetlife-production-org` (v47 code; config releases v48–v51), in
ABBA order: 12, 32, 32, 12 threads. Every restart was checked against its `io_executor_installed`
line before the run. Production was left on the code default (`WEB_IO_THREADS` unset, 32 threads).

**Method, and how it differs from the spec's grid test.** The runs were driven from one Chrome tab
(the admin grid, page size 100) by a script that loaded pages 1–4 and waited for every thumbnail
on a page before moving to the next. Page 1 was the warm-up and is discarded. Two differences:
- Instead of DevTools "Disable cache", each run appended a unique `&_ab=<run>` to the thumbnail
  URLs (the server ignores it). Every request was therefore a cache miss with no `If-None-Match`,
  so none returned `not_modified`.
- Instead of scrolling, `loading="eager"` was forced, so each page asks for all 100 thumbnails at
  once. Both arms got exactly the same load. It is a harsher burst than a human scrolling through.

Windows run from the end of page 1 to the end of page 4. Runs 1 and 2 picked up 1 and 5 extra lines
at the window edges. No `thumbnail_render` line fell in any window, so no keys were dropped.

| Run | Threads | Requests | Median ms | p90 ms | Max ms | Median `thread_wait_ms` | Median `store_get_ms` | Peak `memory_total` | R14 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 12 | 301 | 745 | 1287 | 1515 | 446 | 89 | 127.3 MB | none |
| 2 | 32 | 305 | 241 | 298 | 1392 | 94 | 72 | 135.6 MB | none |
| 3 | 32 | 300 | 418 | 667 | 760 | 132.5 | 96.5 | 128.9 MB | none |
| 4 | 12 | 300 | 341 | 549 | 633 | 237 | 63 | 126.7 MB | none |
| **12-thread arm (1+4)** | 12 | 601 | **476** | **1063** | 1515 | **320** | 79 | 127.3 MB | none |
| **32-thread arm (2+3)** | 32 | 605 | **289** | **656** | 1392 | **114** | 82 | 135.6 MB | none |

**Decision rule** (checked in order):
1. Regression: no. At 32 threads the median is 39% lower and the p90 38% lower, peak memory is
   135.6 MB (limit 203 MB), and no R14 appeared.
2. Queueing confirmed: **yes.** The 12-thread median wait is 320 ms (≥ 100). The 32-thread median
   wait is 114 ms (≤ 160, half of 320). The median `web_thumbnail_ms` fell 187 ms, which is at least
   half of the 206 ms drop in wait (103 ms).

**Outcome: keep the default at 32.** The p90 target (≤ 1.0 s) is met: 656 ms.

**Caveats.**
- The two pairs disagree. Pair 1 (runs 1 and 2) favours 32 threads by a wide margin. Pair 2 (runs 4
  and 3) has 32 threads slower overall (418 vs 341 ms), even though its wait is lower (132 vs
  237 ms) and its R2 read is slower (96.5 vs 63 ms). That fits the spec's risk that the
  remaining time grows with concurrency. The pooled figures satisfy the rule, but run 1 carries much
  of the gain.
- Thread wait was lower at 32 threads in both pairs.
- The leftover time (median minus wait minus R2 read) is about 77 ms at 12 threads and about 93 ms
  at 32. The spec's estimate of about 300 ms unexplained does not hold for this load.

## Notes
- `io_executor_replaced` also carries `threads=n` (extra context beyond the spec's named message).
- In `_get`, the body read stays outside the `try/except ClientError`, as before, so miss and error
  behaviour is unchanged.
