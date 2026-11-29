# Implementation Handoff: PUB-092 — Store Thumbnails in R2 by Photo Fingerprint

**Hardened:** 2026-11-29
**Status:** Ready for implementation

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/web/test_library_api.py` | `test_library_objects_include_etag` |
| AC2 | `publisher_v2/tests/e2e/test_ui_behaviours.py` | `test_grid_thumbnail_url_carries_version` |
| AC3 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_image_response_thumbnail_url_carries_version` |
| AC4 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_dropbox_thumbnail_url_is_unchanged` |
| AC5 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_stored_thumbnail_served_without_original_download` |
| AC6 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_rendered_thumbnail_is_persisted_and_survives_restart` |
| AC7 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_store_write_uses_downloaded_etag_not_requested_version` |
| AC8 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_memory_entry_with_other_etag_is_not_served_for_version` |
| AC9 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_changed_photo_gets_new_thumbnail` |
| AC10 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_mismatched_version_is_not_trusted` |
| AC11 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_store_miss_is_silent_and_not_retried` |
| AC11 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_thumbnail_store_failure_still_serves_thumbnail` |
| AC12 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_versioned_thumbnail_is_long_lived` |
| AC12 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_unversioned_thumbnail_keeps_short_cache` |
| AC13 | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_matching_if_none_match_returns_304_without_storage` |
| AC14 | `publisher_v2/tests/test_storage_paths_reserved_names.py` | `test_thumbs_is_a_reserved_folder_name` |
| AC15 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_thumbnail_store_is_not_listed_as_images` |
| AC16 | `publisher_v2/tests/test_backfill_thumbnails.py` | `test_backfill_skips_existing_and_builds_missing` |
| AC16 | `publisher_v2/tests/test_backfill_thumbnails.py` | `test_backfill_dry_run_writes_nothing` |
| AC17 | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_thumbnail_source_is_logged_once` |
| AC18 | `publisher_v2/tests/test_runtime_settings_injection.py` | `test_thumbnail_max_concurrency_defaults_to_6` |
| AC18 | `publisher_v2/tests/test_runtime_settings_injection.py` | `test_thumbnail_max_concurrency_invalid_falls_back_to_6` |
| AC5/AC8 (review fix) | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_replacing_memory_entry_keeps_byte_budget_exact` |
| AC7 (review fix) | `publisher_v2/tests/test_r2_thumbnail_store.py` | `test_render_labels_memory_and_store_with_downloaded_etag_not_head` |
| AC16 (review fix) | `publisher_v2/tests/test_backfill_thumbnails.py` | `test_backfill_counts_failed_when_store_write_does_not_land` |
| AC10 (security fix) | `publisher_v2/tests/test_web_thumbnail_endpoint.py` | `test_curation_invalidates_listing_so_moved_photo_is_untrusted` |
| AC19 | manual, production | — |
| AC20 | PR body | — |

The **Test name** column is the exact `pytest` function name to create. AC18 renames two existing
PUB-091 tests; record the rename in the summary doc.

### Interfaces (the contract the tests rely on)

- `ManagedStorage.get_thumbnail(folder, filename, size=..., format=..., version: str | None = None)`
  keeps returning `bytes`. The effective ETag of the returned bytes is exposed through a second method or
  a return wrapper of the implementer's choice, recorded in the summary; `ObjectStorageProtocol` gains the
  optional `version` argument, which the Dropbox backend accepts and ignores.
- `WebImageService.trusted_thumbnail_version(filename: str, v: str | None) -> str | None` is the only
  trust decision, so endpoint tests can mock it through `client_with_mock`.
- `WebImageService` keeps `_image_cache: list[str]` and adds a filename → ETag map filled from
  `storage.list_images_with_hashes`. Existing test mocks of `storage.list_images` will need the new method
  mocked too; update them, do not weaken their assertions.
- `/api/library/objects` objects gain `etag: str`.

**Lead decisions (2026-11-29), binding for tests and code:**
- `ManagedStorage.get_thumbnail_with_etag(folder, filename, size=ThumbnailSize.W960H640, format=ThumbnailFormat.JPEG, version: str | None = None) -> tuple[bytes, str]` returns the bytes and the effective ETag. `ManagedStorage.get_thumbnail(..., version=None) -> bytes` returns `get_thumbnail_with_etag(...)[0]`.
- `ObjectStorageProtocol.get_thumbnail` gains `version: str | None = None`; `DropboxStorage.get_thumbnail` accepts and ignores it.
- `WebImageService.get_thumbnail_with_etag(filename: str, size: str = "w960h640", version: str | None = None) -> tuple[bytes, str]` (managed: delegates to storage; Dropbox: `(bytes, "")`). The existing `WebImageService.get_thumbnail(filename, size)` keeps working.
- `WebImageService.trusted_thumbnail_version(filename: str, v: str | None) -> str | None` is async (it may refresh the cached listing).
- Store key helper: `ManagedStorage._thumb_store_key(folder: str, size: str, etag: str) -> str` returning `f"{folder}/_thumbs/{size}/{etag}.jpg"` (folder stripped of slashes). Public `ManagedStorage.has_stored_thumbnail(folder, size, etag) -> bool` for the CLI (layering rule).
- Backfill CLI: `publisher_v2.tools.backfill_thumbnails` with `async def backfill(storage: ManagedStorage, prefix: str, *, dry_run: bool = False) -> dict[str, int]` (keys `built`, `skipped`, `failed`, and `would_build` when `dry_run`) and `main(argv: list[str] | None = None) -> int`. Credentials from `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT_URL`, `R2_BUCKET_NAME`, optional `R2_REGION` (same as `tools/migrate_storage.py`).

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| Cloudflare R2 (boto3 S3 client), storage-level | Patch `publisher_v2.services.managed_storage.boto3` to return an in-memory counting client that records every call (`get_object`, `head_object`, `put_object`, `list_objects_v2`) and returns per-object 32-hex ETags; a missing key raises `ClientError` with code `NoSuchKey` | Pattern of `_CountingS3` + `counting_storage` in `tests/test_managed_thumbnail_cache.py` (copy the pattern into the new file; do not import a private test class across files) |
| Cloudflare R2, web-level and e2e | In-memory fake bucket behind the real app | `FakeS3` / `managed_real_app` in `tests/web/conftest.py` — **must be changed** to give each object an MD5-hex ETag of its bytes and return it from `put_object`, `head_object`, `get_object` and listings (today it returns the constant `'"e"'`, which is not a valid fingerprint). Update any existing assertion that depends on `"e"` and say so in the summary. |
| Web service, endpoint-level | `app.dependency_overrides[get_request_service]` with a mock service exposing `get_thumbnail` and `trusted_thumbnail_version` | `client_with_mock` in `tests/test_web_thumbnail_endpoint.py` |
| Browser (e2e) | Playwright against the live app on `FakeS3` | `live_app` in `tests/e2e/conftest.py` |
| Render gate | Reset `_RENDER_GATE` per test | `_fresh_gate` pattern in `tests/test_managed_thumbnail_concurrency.py` |

No real network, R2 or Heroku access in tests.

### Files likely touched

| Area | Files to modify | Files to create |
|------|-----------------|-----------------|
| Storage | `publisher_v2/src/publisher_v2/services/managed_storage.py` (store read/write in the thumbnail path, `version`, effective ETag, `etag` in `list_objects`, `NoSuchKey` as a plain miss) | — |
| Storage protocol | `publisher_v2/src/publisher_v2/services/storage_protocol.py`, `services/storage.py` (Dropbox accepts and ignores `version`) | — |
| Web service | `publisher_v2/src/publisher_v2/web/service.py` (ETag map, `trusted_thumbnail_version`, versioned `thumbnail_url` for managed only) | — |
| Web endpoint | `publisher_v2/src/publisher_v2/web/app.py` (`v` query param, AC12 headers, AC13 304 with `If-None-Match` list and `W/` parsing) | — |
| Library router | `publisher_v2/src/publisher_v2/web/routers/library.py` (`etag` in objects) | — |
| Config | `publisher_v2/src/publisher_v2/config/schema.py` (reject `_thumbs` for keep/remove/archive folder names), `config/runtime_settings.py` (default 6) | — |
| Frontend | `publisher_v2/src/publisher_v2/web/templates/index.html` (filename → ETag map; grid `img.src` with `v`) | — |
| CLI | — | `publisher_v2/src/publisher_v2/tools/backfill_thumbnails.py` (pattern: `tools/migrate_storage.py`) |
| Docs | `docs_v2/05_Configuration/CONFIGURATION.md` (default 6, backfill command) | — |
| Test doubles | `publisher_v2/tests/web/conftest.py` (`FakeS3` ETags) | — |
| Tests | the files in the table above | `publisher_v2/tests/test_r2_thumbnail_store.py`, `publisher_v2/tests/test_backfill_thumbnails.py`, `publisher_v2/tests/test_storage_paths_reserved_names.py` |

### Non-negotiables for this item

- [ ] Preview mode: no change to the CLI `--preview` path; the backfill CLI's `--dry-run` makes zero writes (AC16).
- [ ] Secrets: the CLI reads R2 credentials from the environment only; logs carry keys, sizes and counts, never credentials or presigned URLs.
- [ ] Auth: `verify_view_permissions` stays on the thumbnail endpoint and runs before any 304 (AC13); `Cache-Control` stays `private` and `Vary: Cookie` stays on every thumbnail response.
- [ ] Immutability: long-lived headers only when the effective ETag equals a trusted `v` (AC12); the store key is always the downloaded ETag (AC7).
- [ ] Tenant isolation: the store lives under the tenant's `image_folder`; `v` is trusted only against that tenant's listing (AC10).
- [ ] Async: every new boto3 call goes through `asyncio.to_thread`; a store miss is not retried.
- [ ] Backward compatibility: requests without a trusted `v` behave exactly as today; the Dropbox backend is unchanged (AC4).
- [ ] Coverage: ≥80% on affected modules, ≥85% overall.
- [ ] Security review: run the `security-auditor` subagent on the web and cache-header changes before the PR.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-092_r2-thumbnail-store.md
```
