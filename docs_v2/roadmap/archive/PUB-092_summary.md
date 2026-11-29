# PUB-092 — Store Thumbnails in R2 by Photo Fingerprint: Implementation Summary

**Status:** Done (shipped in v46, 2026-11-29)
**Date:** 2026-11-29
**Spec:** [PUB-092_r2-thumbnail-store.md](PUB-092_r2-thumbnail-store.md) · **Plan:** [PUB-092_plan.yaml](PUB-092_plan.yaml)

## Files Changed

| File | Change |
|------|--------|
| `publisher_v2/src/publisher_v2/services/managed_storage.py` | Store read/write at `<folder>/_thumbs/<size>/<etag>.jpg`; `get_thumbnail_with_etag(..., version)`; `version` on `get_thumbnail`; `has_stored_thumbnail`; `etag` in `list_objects`; store miss is silent and not retried; source logs (`thumbnail_memory_hit` DEBUG, `thumbnail_store_hit`/`thumbnail_render`/`thumbnail_store_write` INFO, `thumbnail_store_error` WARNING); per-task ContextVar for the downloaded ETag; effective ETag prefers the download over the HEAD; memory insert evicts the old entry |
| `publisher_v2/src/publisher_v2/services/storage_protocol.py`, `services/storage.py` | `get_thumbnail` gains `version`; Dropbox accepts and ignores it |
| `publisher_v2/src/publisher_v2/web/service.py` | Filename → ETag map beside the cached listing (from `list_images_with_hashes`, managed only); `get_thumbnail_with_etag`; async `trusted_thumbnail_version`; `?v=` on `thumbnail_url` for managed storage; keep/remove/delete invalidate the listing |
| `publisher_v2/src/publisher_v2/web/app.py` | `v` query parameter; long-lived headers only when the effective ETag equals a trusted `v`; 304 for a matching `If-None-Match` (comma list, `W/`) after the permission check, with no thumbnail storage read |
| `publisher_v2/src/publisher_v2/web/routers/library.py` | `etag` on library objects (default `""`) |
| `publisher_v2/src/publisher_v2/web/templates/index.html` | `gridEtags` map; grid `img.src` gets `&v=<etag>` only for valid fingerprints; cleared on the Dropbox path |
| `publisher_v2/src/publisher_v2/config/schema.py` | `_thumbs` rejected (any case) as the last segment of keep, remove or archive folder |
| `publisher_v2/src/publisher_v2/config/runtime_settings.py` | Default `thumbnail_max_concurrency` 3 → 6 |
| `publisher_v2/src/publisher_v2/tools/migrate_storage.py` | `_build_target_storage` renamed to public `build_managed_storage_from_env()` (alias kept; env reads unchanged) |
| `publisher_v2/src/publisher_v2/tools/backfill_thumbnails.py` (new) | `backfill(storage, prefix, *, dry_run)` and `main(argv)`; per-thumbnail counts; verifies each write landed; exit 1 on any failure |
| `docs_v2/05_Configuration/CONFIGURATION.md` | Default 6; thumbnail store and backfill command; stored thumbnails are not deleted on delete/move |
| Tests | New: `test_r2_thumbnail_store.py`, `test_backfill_thumbnails.py`, `test_storage_paths_reserved_names.py`. Extended: `test_web_thumbnail_endpoint.py`, `web/test_library_api.py`, `e2e/test_ui_behaviours.py`, `test_runtime_settings*.py`. Test doubles: `web/conftest.py` `FakeS3` now gives each object the MD5 of its bytes as ETag (no existing assertion depended on the old constant `"e"`) |

## Acceptance Criteria

- [x] AC1 — listing carries `etag` (`test_library_objects_include_etag`)
- [x] AC2 — grid uses versioned URLs (`test_grid_thumbnail_url_carries_version`, e2e, managed + Dropbox)
- [x] AC3 — preview `thumbnail_url` carries `v` (`test_image_response_thumbnail_url_carries_version`)
- [x] AC4 — Dropbox unchanged (`test_dropbox_thumbnail_url_is_unchanged`)
- [x] AC5 — store hit: one GET, no HEAD, no render (`test_stored_thumbnail_served_without_original_download`)
- [x] AC6 — render persisted, survives restart (`test_rendered_thumbnail_is_persisted_and_survives_restart`)
- [x] AC7 — store key from the download (`test_store_write_uses_downloaded_etag_not_requested_version`; pin `test_render_labels_memory_and_store_with_downloaded_etag_not_head`)
- [x] AC8 — memory respects the version (`test_memory_entry_with_other_etag_is_not_served_for_version`; pin `test_replacing_memory_entry_keeps_byte_budget_exact`)
- [x] AC9 — changed photo (`test_changed_photo_gets_new_thumbnail`)
- [x] AC10 — trust decision (`test_mismatched_version_is_not_trusted`; `test_curation_invalidates_listing_so_moved_photo_is_untrusted`)
- [x] AC11 — store errors (`test_store_miss_is_silent_and_not_retried`, `test_thumbnail_store_failure_still_serves_thumbnail`)
- [x] AC12 — cache headers (`test_versioned_thumbnail_is_long_lived`, `test_unversioned_thumbnail_keeps_short_cache`)
- [x] AC13 — 304 (`test_matching_if_none_match_returns_304_without_storage`)
- [x] AC14 — reserved folder name (`test_thumbs_is_a_reserved_folder_name`)
- [x] AC15 — store not listed (`test_thumbnail_store_is_not_listed_as_images`)
- [x] AC16 — backfill (`test_backfill_skips_existing_and_builds_missing`, `test_backfill_dry_run_writes_nothing`, `test_backfill_counts_failed_when_store_write_does_not_land`)
- [x] AC17 — observability (`test_thumbnail_source_is_logged_once`)
- [x] AC18 — default concurrency 6 (`test_thumbnail_max_concurrency_defaults_to_6`, `test_thumbnail_max_concurrency_invalid_falls_back_to_6`; renamed from the PUB-091 `_to_3` tests)
- [x] AC19 — production measurement (v46): backfill built 2,938 thumbnails, 0 failed; grid test 273/273 store hits, 0 renders, grid thumbnail median 749 ms / max 1.6 s (was 8.0 s), preview median 135 ms, peak memory 152 MB (was 203 MB), no errors
- [x] AC20 — no linked issue; PR #347 body states it

All handoff test names existed exactly once (checked by script before the handoff was deleted on archive).

## Test Results

`uv run pytest -q --cov`: 2116 passed, 2 skipped, 29 deselected. `uv run pytest -m e2e publisher_v2/tests/e2e`: 29 passed.

## Quality Gates

- Format: ✅ (257 files)
- Lint: ✅
- Type check: ✅ (62 files)
- Tests: 2116 passed, 0 failed; e2e 29 passed
- Coverage: 94% overall; managed_storage 94%, web/service 85%, web/app 95%, routers/library 96%, backfill_thumbnails 93%, schema 99%, runtime_settings 99%

## Subagent Verdicts

- `code-reviewer`: PASS WITH NITS — no blockers; three warnings (byte-budget and ETag-order fixes untested, backfill counting failed writes as built) fixed with tests RED→GREEN or mutation-proven pins.
- `security-auditor`: PASS WITH NITS — auth before 304, `private` + `Vary: Cookie` everywhere, fingerprint-only store keys, no XSS, no secrets; stale-listing trust after curation fixed; orphan retention documented.

## Linked Issues

- None. #345 (PUB-091) is related only and already closed.

## Notes

- Interface choice: effective ETag via `get_thumbnail_with_etag` (tuple) rather than changing `get_thumbnail`'s return type.
- Store key helper is `_thumb_store_key(folder, size, etag)`; the CLI uses public `has_stored_thumbnail` (layering rule) and reuses `build_managed_storage_from_env` (env-read allow-list).
- Backfill counts are per thumbnail (image × size) and cover only images directly in the image folder.
- Deferred nits: store writes still use the tenacity retry (up to ~3 s inside a render slot, per spec); backfill does not call `setup_logging`, so its per-thumbnail INFO lines don't print during an operator run (the JSON summary does).
- Existing test changed by the Lead: `test_storage_ops_metering_wiring.py` gained a `list_images_with_hashes` stub, assertions unchanged.
- Production backfill: production has no `R2_*` config vars (tenant R2 credentials come from the orchestrator), so the CLI's `main()` cannot run there as-is. The backfill ran in a one-off dyno that resolves the tenant config through `get_config_source()` and calls `backfill()` directly (345 s for 2,938 thumbnails).
- Follow-up candidate (unmeasured): a stored thumbnail takes ~100–130 ms alone but the grid median is 749 ms with ~90 concurrent requests per page; the likely cause is queueing on the default `asyncio.to_thread` executor.
