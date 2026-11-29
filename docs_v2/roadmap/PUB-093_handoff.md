# Implementation Handoff: PUB-093 — Size the Web Worker Thread Pool for Storage I/O

**Hardened:** 2026-11-29
**Status:** Ready for implementation

## For Claude Code

### Test-first targets
| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_store_hit_log_carries_thread_wait_and_get_timings` |
| AC2 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_store_hit_timings_describe_successful_retry_attempt` |
| AC3 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_store_hit_log_fields_are_exactly_key_size_and_timings` |
| AC4 | `publisher_v2/tests/test_runtime_settings.py` | `test_io_threads_defaults_to_32_when_unset_or_empty` (parametrize unset, `""`) |
| AC4 | `publisher_v2/tests/test_runtime_settings.py` | `test_io_threads_accepts_values_in_range` (parametrize `"4"`, `"12"`, `"64"`) |
| AC4 | `publisher_v2/tests/test_runtime_settings.py` | `test_io_threads_falls_back_silently_when_invalid_or_out_of_range` (parametrize `"abc"`, `"3"`, `"65"`, `"0"`, `"-1"`) |
| AC4 | `publisher_v2/tests/test_runtime_settings.py` | `test_io_threads_rejects_out_of_range_direct_construction` (parametrize 3, 65) |
| AC5 | `publisher_v2/tests/web/test_io_executor.py` | `test_install_io_executor_runs_to_thread_on_pv2_io_threads` |
| AC6 | `publisher_v2/tests/web/test_io_executor.py` | `test_install_io_executor_shuts_down_replaced_executor` |
| AC6 | `publisher_v2/tests/web/test_io_executor.py` | `test_install_io_executor_logs_no_warning_on_fresh_loop` |
| AC7 | `publisher_v2/tests/test_managed_thumbnail_concurrency.py` | `test_concurrent_store_reads_bounded_by_io_threads` |
| AC8 | `publisher_v2/tests/test_managed_thumbnail_concurrency.py` | `test_boto_pool_matches_thread_pool_ceiling` (existing, rewritten; parametrize N = 12 → 32, N = 64 → 64) |
| AC9 | `publisher_v2/tests/web/test_io_executor.py` | `test_lifespan_installs_io_executor_before_init_db_and_get_service` |
| AC10 | `publisher_v2/tests/web/test_io_executor.py` | `test_lifespan_logs_io_executor_installed_with_thread_count` |
| AC11 | `publisher_v2/tests/web/test_io_executor.py` | `test_to_thread_works_during_and_after_lifespan_shutdown` |
| AC12 | `publisher_v2/tests/test_managed_thumbnail_concurrency.py` | existing PUB-091 render-cap tests, unchanged (no new test) |
| AC13 | `publisher_v2/tests/test_app_cli.py` | `test_cli_never_installs_io_executor` |
| AC14 | — (manual, production) | Recorded in the PR body and `PUB-093_summary.md` |
| AC15 | — (PR body) | PR body states no issue is closed |

The **Test name** column is the exact `pytest` function name Claude Code must create. All new tests
are module-level functions, not methods of the existing `TestDefaults` / `TestEnvParsing` classes.
If a name must change, record the actual name in the summary doc.

### How each test works

- **AC1** (in `test_r2_thumbnail_store.py`, which has the store fakes and an autouse fixture that
  zeroes `_managed_wait`): install a 1-worker `ThreadPoolExecutor` as the loop's default executor;
  submit a 50 ms `time.sleep` to it; start the store-hit read at once. The fake `get_object` sleeps
  30 ms before returning the body. Assert `thread_wait_ms >= 40`, `store_get_ms >= 25`, both `int`.
  Read the line the way the existing AC17 store-hit test does (around line 504). Do not patch
  `time.monotonic`: asyncio and tenacity read the same clock.
- **AC2** (same file): `_CountingS3._record` raises `errors[(op, key)]` on every call, so it cannot
  fail just once. Add a one-shot error option to the fake (pop the error after raising it) or a
  small dedicated fake. First `get_object`: sleep 60 ms, then raise a retryable error
  (`EndpointConnectionError`, or a `ClientError` that `_is_transient_s3_error` accepts). Second:
  return at once. Assert `store_get_ms < 50`. The autouse `_managed_wait` patch keeps the retry from
  sleeping 1 s; this test must stay in this file.
- **AC3** (same file): assert the parsed payload's key set is exactly
  `{"timestamp", "message", "key", "size", "thread_wait_ms", "store_get_ms"}`.
- **AC4**: add `"WEB_IO_THREADS"` to `_ENV_KEYS` in `test_runtime_settings.py` first, so a developer's
  environment cannot leak in. Direct construction outside 4–64 raises `pydantic.ValidationError`.
- **AC5–AC6** (`tests/web/test_io_executor.py`, new; it does not exist as of 2026-11-29 — `ls`
  before `Write`): call `install_io_executor(asyncio.get_running_loop(), N)` inside a
  pytest-asyncio test (function-scoped loop, so the executor dies with the test). AC5: assert
  `threading.current_thread().name.startswith("pv2-io")` inside a `to_thread` call. AC6: install a
  first executor with `loop.set_default_executor`, then call the helper; assert the first executor
  rejects `submit` with `RuntimeError` and that `io_executor_replaced` was logged (patch the
  module's `log_json`, or use caplog — the helper does not call `setup_logging`). Fresh-loop case:
  no `io_executor_replaced`.
- **AC7** (`test_managed_thumbnail_concurrency.py`): `_storage()` installs a `NoSuchKey`
  `get_object` and builds settings without `io_threads`, so add a store-hit variant: a fake
  `get_object` that increments an in-flight counter, waits on a `threading.Event`, decrements, and
  returns a small body. Use distinct keys (the per-key single-flight lock would serialise one key)
  and a trusted version matching `_FINGERPRINT_RE`, so no HEAD runs. Poll until the counter reaches
  N (bounded, about 2 s), then `await asyncio.sleep(0.05)` and assert it is still N — this short
  fixed dwell is what proves "no N+1th". Release the event in `finally` so a failure cannot hang the
  suite. This file has no autouse `_managed_wait` patch; no retry should occur here.
- **AC8**: give `_storage()` an `io_threads` parameter (default 12) passed into `RuntimeSettings`,
  then parametrize the existing test.
- **AC9** (`tests/web/test_io_executor.py`): drive `async with lifespan(app)` as
  `tests/web/test_forwarded_scheme_real_app.py::_run_lifespan` does. No existing test patches
  `get_service`; do it here: patch `publisher_v2.web.app.install_io_executor` with a spy that wraps the
  real helper, `publisher_v2.db.init_db` (where the lifespan imports it from) and
  `publisher_v2.web.app.get_service` with recorders that append to one shared call-order list. Assert
  the order is install, `init_db`, `get_service`, and that the spy got `n == settings.io_threads`
  (set `WEB_IO_THREADS=8` with monkeypatch). Leave `DATABASE_URL` unset.
- **AC10**: same lifespan drive with `WEB_IO_THREADS=8`. caplog cannot be used (the lifespan's
  `setup_logging` drops its handler); read stderr through `capsys`, as `_run_lifespan` does, and
  assert an `io_executor_installed` line with `"threads": 8`.
- **AC11**: patch `publisher_v2.web.middleware.reset_tenant_service_factory` (the lifespan imports it from there at shutdown) to return a fake factory so its `shutdown()`
  awaits `asyncio.to_thread(lambda: None)`; run the lifespan; then call `asyncio.to_thread` once more
  on the same loop. Both must succeed.
- **AC13** (`test_app_cli.py`): a static check — read the source of `publisher_v2.app` with
  `inspect.getsource` and assert neither `install_io_executor` nor `set_default_executor` appears.
- The suite runs in random order (`pytest-randomly`). Never install a default executor on a module-
  or session-scoped loop.

### Mock boundaries
| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| R2 / boto3 S3 client | Fake client on `ManagedStorage.client` (as PUB-091/092) | `_CountingS3` in `tests/test_r2_thumbnail_store.py` (needs a one-shot error option); `_storage` / `renders` in `tests/test_managed_thumbnail_concurrency.py` (needs an `io_threads` parameter and a store-hit fake) |
| Standalone service build | `patch("publisher_v2.web.app.get_service", ...)` | none yet — new in this item |
| DB init | `patch("publisher_v2.db.init_db", ...)` for AC9; otherwise leave `DATABASE_URL` unset | — |
| Tenant factory shutdown | `patch("publisher_v2.web.middleware.reset_tenant_service_factory", ...)` for AC11 | — |

No OpenAI, Dropbox, Telegram or SMTP calls are involved.

### Files likely touched
| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Config | `publisher_v2/src/publisher_v2/config/runtime_settings.py` (`io_threads` field with `ge=4, le=64`; `WEB_IO_THREADS` parse) | — |
| Web | `publisher_v2/src/publisher_v2/web/app.py` (lifespan calls `install_io_executor`) | `publisher_v2/src/publisher_v2/web/io_executor.py` |
| Storage | `publisher_v2/src/publisher_v2/services/managed_storage.py` (`_get_stored_object` timings, `_read_stored_thumbnail` log fields, `max_pool_connections`, PUB-091 comment) | — |
| Tests | `test_r2_thumbnail_store.py`, `test_runtime_settings.py`, `test_managed_thumbnail_concurrency.py`, `test_app_cli.py` | `tests/web/test_io_executor.py` |
| Docs | `docs_v2/05_Configuration/CONFIGURATION.md` (row next to `WEB_THUMBNAIL_MAX_CONCURRENCY`) | `docs_v2/roadmap/PUB-093_summary.md` |

### Non-negotiables for this item
- [ ] Preview mode: the CLI and `--preview` never install the executor (AC13); no new side effects.
- [ ] Secrets: no new secret; the store-hit line gains only two integers (AC3).
- [ ] Auth: N/A — no route or auth change.
- [ ] Async hygiene: the store read stays in `to_thread`; no blocking call moves onto the loop; no
      CPU-heavy work moves into the pool.
- [ ] Request paths read `io_threads` from the settings snapshot, never `os.environ` (#143).
- [ ] Coverage: ≥80% on affected modules, ≥85% overall.

### Claude Code command
```text
/implement docs_v2/roadmap/PUB-093_io-thread-pool-sizing.md
```
