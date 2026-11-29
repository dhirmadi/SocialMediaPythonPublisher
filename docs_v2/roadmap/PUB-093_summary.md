# PUB-093 — Size the Web Worker Thread Pool for Storage I/O: Implementation Summary

**Status:** Implementation Complete (AC14 production A/B pending deploy)
**Date:** 2026-11-29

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
- [ ] AC14 — production A/B (manual): to be run after deploy and recorded below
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

## Linked Issues
- None. No issue is closed by this item (AC15).

## AC14 — Production A/B record
To be filled in after deploy: per run and per arm, the request count, median, p90 and max
`web_thumbnail_ms` (`w256h256`), median `thread_wait_ms` and `store_get_ms`, peak `memory_total`, any R14,
and the decision-rule outcome.

## Notes
- `io_executor_replaced` also carries `threads=n` (extra context beyond the spec's named message).
- In `_get`, the body read stays outside the `try/except ClientError`, as before, so miss and error
  behaviour is unchanged.
