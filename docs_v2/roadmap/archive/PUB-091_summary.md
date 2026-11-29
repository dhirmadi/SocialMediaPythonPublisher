# PUB-091 Summary: Bound Thumbnail Rendering Memory

**Spec:** [PUB-091_bounded-thumbnail-rendering.md](PUB-091_bounded-thumbnail-rendering.md)
**Branch:** `feat/pub-091-bounded-thumbnails` · **Status:** Done (v44, cap 6 set in v45, 2026-11-29)

## Files changed

| File | Change |
|------|--------|
| `publisher_v2/src/publisher_v2/config/runtime_settings.py` | New `thumbnail_max_concurrency` (env `WEB_THUMBNAIL_MAX_CONCURRENCY`, default 3; a value of 0 or below, or a non-integer, falls back to 3) |
| `publisher_v2/src/publisher_v2/services/managed_storage.py` | Process-wide `_render_gate` semaphore around download + Pillow in `_regenerate_thumbnail`; `thumbnail_render` log with `queue_wait_ms`/`render_ms`; boto `max_pool_connections=32` |
| `publisher_v2/src/publisher_v2/utils/images.py` | `resize_image_bytes` calls `draft("RGB", target)` before decoding; target computed from the original size |
| `publisher_v2/tests/test_managed_thumbnail_concurrency.py` | New: cap, cache-hit, failure, cancellation, multi-tenant, loop-change, log and pool tests |
| `publisher_v2/tests/test_runtime_settings*.py` | Setting tests; new key added to the table-driven tests |
| `publisher_v2/tests/test_vision_cost_optimization.py` | Reduced-decode, odd-size and grayscale/CMYK tests |
| `docs_v2/05_Configuration/CONFIGURATION.md` | §2.2 row for the new variable; small-dyno memory settings (`MALLOC_ARENA_MAX=2`, `WEB_CONCURRENCY=1`, `log-runtime-metrics`) |

## Acceptance criteria

| AC | Test(s) | Result |
|----|---------|--------|
| AC1 setting | `test_thumbnail_max_concurrency_setting`, `test_thumbnail_max_concurrency_defaults_to_3`, `test_thumbnail_max_concurrency_invalid_falls_back_to_3` | PASS |
| AC2 cap | `test_distinct_key_renders_never_exceed_the_cap` | PASS |
| AC3 cache hits bypass the cap | `test_cache_hits_are_served_while_the_cap_is_saturated` | PASS |
| AC4 slot release | `test_failed_render_releases_its_slot`, `test_cancelled_waiter_does_not_leak_a_slot` | PASS |
| AC5 shared cap, event-loop change | `test_cap_is_shared_across_storage_instances`, `test_gate_survives_an_event_loop_change` | PASS (loop test verified to fail when the loop check is removed) |
| AC6 render log | `test_render_logs_queue_wait_and_render_time`, `test_cache_hit_logs_no_render` | PASS |
| AC7 boto pool | `test_boto_pool_matches_thread_pool_ceiling` | PASS |
| AC8 reduced decode | `test_large_jpeg_is_decoded_at_reduced_scale`, `test_draft_preserves_exact_output_dimensions_for_odd_sizes`, `test_grayscale_and_cmyk_jpegs_resize_to_rgb` | PASS. The reviewer also compared old and new output on 636 inputs: identical size and mode |
| AC9 production | manual, after deploy | PASS at cap 6 (v45): max thumbnail 8.0 s, peak memory 203 MB, no R14. Cap 3 (v44) failed the wait criterion |
| AC10 closes #345 | PR body | `Closes #345` |

## Test results

ruff format: 253 files clean. ruff check: clean. mypy: clean (61 files). pytest: 2073 passed, 2 skipped. Coverage 93.70% overall; `managed_storage.py` 91%, `images.py` 97%, `runtime_settings.py` 99%.

## Review

A fresh code-reviewer pass returned PASS WITH NITS.
- Fixed: the loop-change test now contends for the slot. Before, an uncontended call never bound the semaphore to its loop, so the test could not fail.
- Accepted as a risk: a stalled R2 GET holds a slot (recorded in the spec's Risks).
- Deferred minors: the slot is freed on mid-render cancellation while the worker thread still holds the bytes; `del image_bytes` is redundant; the render log omits the lock wait and HEAD time and logs nothing for failed renders; the module-global gate is not safe with concurrent loops in multiple threads (not reachable today).

## Linked issues

- #345 is closed by this item (`Closes #345`).
