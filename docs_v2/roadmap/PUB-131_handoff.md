# Implementation Handoff: PUB-131 — Image Catalog With a Batch Backfill

**Hardened:** 2026-12-16
**Status:** Ready for implementation, phase 1 first. The spec status is Not Started until
`/implement` begins.

## For Claude Code

### Delivery phases

The spec's "Delivery phases" section defines three PRs. Each one passes every quality gate on its own.

| Phase | ACs |
|---|---|
| 1. Catalog core, sync mode | AC1–AC4, AC5a, AC5b, AC6, AC9, AC11, AC14, AC15, AC16 (007), AC18, AC19, AC20 |
| 2. Hooks | AC12, AC13, AC21 |
| 3. Batch mode | AC5c, AC7, AC8, AC10, AC16 (009) |

AC17 closes no issues. #388 is related and is not closed by any phase.

### Test-first targets

All paths are relative to `publisher_v2/`.
- Every file is new except `tests/test_alembic_migrations.py`. Append to that one; do not recreate it.
- Tool tests go in `tests/tools/`, which already holds `test_migrate_storage.py`.
- No name below collides with an existing test (checked 2026-12-16).

**Phase 1**

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `tests/tools/test_catalog.py` | `test_sync_run_catalogs_new_image_with_labels_features_and_versions` |
| AC1 | `tests/tools/test_catalog.py` | `test_sync_run_writes_missing_sidecar_in_the_image_folder` |
| AC2 | `tests/tools/test_catalog.py` | `test_plan_includes_root_keep_archive_and_excludes_remove_folder` |
| AC2 | `tests/tools/test_catalog.py` | `test_folder_and_limit_options_restrict_selection` |
| AC3 | `tests/tools/test_catalog.py` | `test_plan_skips_ok_rows_at_current_versions_with_matching_size_and_etag` |
| AC3 | `tests/tools/test_catalog.py` | `test_plan_includes_changed_outdated_empty_or_retryable_rows` |
| AC3 | `tests/tools/test_catalog.py` | `test_plan_stops_retrying_after_three_attempts` |
| AC4 | `tests/tools/test_catalog.py` | `test_existing_or_shared_stem_sidecar_is_never_touched` |
| AC5a | `tests/test_image_catalog_parsing.py` | `test_empty_or_refused_reply_gets_status_and_category` (parametrised over: empty content, `message.refusal`, `length`, `content_filter`, empty `description`) |
| AC5b | `tests/tools/test_catalog.py` | `test_sync_empty_or_refused_result_retried_once_at_fallback_settings` |
| AC5b | `tests/tools/test_catalog.py` | `test_sync_ai_error_after_analyzer_fallback_is_not_retried` |
| AC6 | `tests/test_image_catalog_parsing.py` | `test_out_of_list_label_stored_as_other_and_counted` |
| AC6 | `tests/test_image_catalog_parsing.py` | `test_intensity_normalisation` (parametrised over: 1–5 as integers, "1"–"5", 0, 6, 3.5, True, "high") |
| AC6 | `tests/test_image_catalog_parsing.py` | `test_rope_fields_forced_to_none_without_rope` |
| AC9 | `tests/tools/test_catalog.py` | `test_catalog_output_never_contains_secrets_urls_or_image_bytes` |
| AC9 | `tests/tools/test_catalog.py` | `test_catalog_errors_show_only_class_status_and_code` |
| AC11 | `tests/tools/test_catalog.py` | `test_plan_and_dry_run_write_nothing_and_call_no_openai` |
| AC14 | `tests/test_image_catalog_parsing.py` | `test_label_values_never_reach_caption_or_judge_prompts` |
| AC14 | `tests/test_vision_request_builder.py` | `test_sync_request_payload_unchanged_apart_from_label_instructions` |
| AC14 | `tests/test_vision_request_builder.py` | `test_analyze_wrapper_returns_same_result_as_before_extraction` |
| AC15 | `tests/tools/test_catalog.py` | `test_run_summary_reports_status_duplicates_moves_tokens_cost_substitutions` |
| AC16 | `tests/test_alembic_migrations.py` | `test_migration_007_creates_and_drops_image_catalog_table` |
| AC18 | `tests/tools/test_catalog.py` | `test_reconcile_moves_row_to_new_path_found_by_sha_without_openai_call` |
| AC18 | `tests/tools/test_catalog.py` | `test_reconcile_deletes_row_whose_bytes_are_gone` |
| AC19 | `tests/tools/test_catalog.py` | `test_rerun_after_crash_plans_only_remaining_images` |
| AC19 | `tests/tools/test_catalog.py` | `test_three_consecutive_fatal_openai_errors_stop_run_with_exit_1` |
| AC19 | `tests/tools/test_catalog.py` | `test_three_consecutive_db_write_failures_stop_run_with_exit_1` |
| AC19 | `tests/tools/test_catalog.py` | `test_missing_database_stops_write_steps_but_not_plan` |
| AC19 | `tests/tools/test_catalog.py` | `test_download_or_decode_failure_marks_image_failed_and_continues` |
| AC20 | `tests/tools/test_catalog.py` | `test_second_concurrent_run_for_tenant_stops_before_listing` |
| Scope 2 | `tests/test_image_features.py` | `test_dhash_is_64_bit_and_stable_under_resize` |
| Scope 2 | `tests/test_image_features.py` | `test_exif_capture_time_read_from_original_bytes` |
| Scope 2 | `tests/test_image_features.py` | `test_dimensions_and_orientation_follow_exif_rotation` |
| Scope 3, D3 | `tests/test_image_catalog_store.py` | `test_upsert_keys_by_path_and_duplicate_sha_copies_analysis` |
| Scope 3 | `tests/test_image_catalog_store.py` | `test_store_write_errors_propagate` |
| Scope 4, D1 | `tests/tools/test_catalog.py` | `test_host_resolves_tenant_config_and_openai_key_via_shared_resolver` |
| Scope 4 | `tests/web/test_resolve_openai_config.py` | `test_web_service_uses_shared_openai_resolver` |
| Impl. note | `tests/tools/test_catalog.py` | `test_catalog_uses_small_db_pool` |

**Phase 2**

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC12 | `tests/web/test_web_analyze_catalog_upsert.py` | `test_fresh_analyze_upserts_catalog_row_with_labels` |
| AC12 | `tests/web/test_web_analyze_catalog_upsert.py` | `test_analyze_without_bytes_upserts_row_without_sha` |
| AC12 | `tests/web/test_web_analyze_catalog_upsert.py` | `test_catalog_write_failure_does_not_fail_analyze` |
| AC12 | `tests/test_workflow_catalog_upsert.py` | `test_publish_with_vision_upserts_catalog_row_best_effort` |
| AC12 | `tests/test_workflow_catalog_upsert.py` | `test_preview_debug_and_dry_publish_write_no_catalog_row` |
| AC13 | `tests/test_catalog_move_hooks.py` | `test_keep_publish_archive_and_library_move_update_folder` |
| AC13 | `tests/test_catalog_move_hooks.py` | `test_remove_and_library_delete_delete_row` |
| AC13 | `tests/test_catalog_move_hooks.py` | `test_upload_overwrite_marks_row_changed` |
| AC13 | `tests/test_catalog_move_hooks.py` | `test_hook_write_failure_does_not_fail_the_action` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_successful_upload_requests_sync_and_failed_upload_does_not` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_burst_of_uploads_starts_one_sync_after_quiet_period` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_upload_response_does_not_wait_for_sync` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_lock_held_queues_exactly_one_follow_up_run` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_disabled_or_missing_db_or_key_skips_with_info_log` |
| AC21 | `tests/web/test_catalog_sync_on_upload.py` | `test_sync_failure_logs_warning_and_never_affects_uploads` |

**Phase 3**

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC5c | `tests/tools/test_catalog_batch.py` | `test_collect_queues_failed_images_in_one_retry_batch` |
| AC7 | `tests/test_vision_request_builder.py` | `test_batch_line_body_matches_sync_request_payload` |
| AC8 | `tests/tools/test_catalog_batch.py` | `test_batch_files_never_exceed_200_mb` |
| AC8 | `tests/tools/test_catalog_batch.py` | `test_submit_sets_seven_day_output_expiry` |
| AC8 | `tests/tools/test_catalog_batch.py` | `test_collect_deletes_openai_files_after_storing_results` |
| AC8 | `tests/tools/test_catalog_batch.py` | `test_failed_expired_or_cancelled_batch_files_are_deleted` |
| AC8 | `tests/tools/test_catalog_batch.py` | `test_no_local_batch_file_remains_after_upload` |
| AC10 | `tests/tools/test_catalog_batch.py` | `test_sync_and_batch_send_identical_payloads_and_share_parser` |
| AC16 | `tests/test_alembic_migrations.py` | `test_migration_009_creates_and_drops_catalog_batch_table` |

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI chat completions | Patch `publisher_v2.services.ai.AsyncOpenAI` | `tests/conftest.py::fake_openai` → `caption_pipeline_fakes.install_fake_openai` / `FakeOpenAI`. **Extend `FakeCompletion`** (`caption_pipeline_fakes.py:134`) with optional `finish_reason` and `refusal`. The defaults keep today's behaviour, so existing tests are unaffected. |
| OpenAI errors (AC19) | `FakeOpenAI(script=...)` raising `openai.AuthenticationError` / `RateLimitError` with `code="insufficient_quota"` | `caption_pipeline_fakes.FakeOpenAI` |
| OpenAI files and batches (phase 3) | A new in-memory fake for `files.create/delete/content` and `batches.create/retrieve`, which records calls | None. Add it to `caption_pipeline_fakes.py`. |
| R2 / S3 | Custom boto fake. There is no moto in this repo. | `tests/web/conftest.py::FakeS3` (`fake_s3`), or the `_CountingS3` pattern in `tests/test_backfill_thumbnails.py` |
| Orchestrator (D1) | Stub `ConfigSource` with `get_config(host)` and `get_credentials(...)` | `env_first_config` / `mock_openai_env` in `tests/conftest.py`; `tests/config/` |
| Database | In-memory SQLite: `create_async_engine("sqlite+aiosqlite:///:memory:")` + `Base.metadata.create_all` | Pattern in `tests/test_caption_drafts.py:55-60` |
| Advisory lock (AC20) | The lock is a small function: on Postgres it takes `pg_try_advisory_lock`; on SQLite it is a no-op | The test patches the lock function to report "held" |
| Alembic | Subprocess against a temporary SQLite file | `tests/test_alembic_migrations.py::_alembic` |
| Pillow | Not mocked. Build real images in memory, including one with EXIF Orientation 6 and DateTimeOriginal. | — |

### Files likely touched

Paths are relative to `publisher_v2/src/publisher_v2/`.

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| AI (P1) | **`services/ai.py`:** extract `build_vision_messages` from `_analyze_core` :626-654, `build_vision_request` from `_create_vision_completion` :480-491 (without the limiter or network call), and `parse_vision_payload` from :684-706. Add `analyze_detailed() -> VisionResult`; `analyze()` wraps it. **`config/static/ai_prompts.yaml`** (`vision.user`): the label keys and allowed values; takate kote, gote and tengu map to `chest_harness`. | `services/catalog_labels.py`: closed-choice tables, normalisation, the rope rule, and empty-reply classification |
| Config (P1) | **`web/service.py`** :411-442: extract `resolve_openai_config(source, runtime) -> OpenAIConfig`, in a shared module such as `config/openai_resolver.py`. The web service calls it. | the resolver module |
| Features (P1) | **`utils/images.py`:** `image_features(data: bytes) -> ImageFeatures` (dHash, EXIF time, size after `exif_transpose`) | — |
| DB (P1) | **`db/models.py`** (`ImageCatalog`); **`db/__init__.py`**: optional `pool_size`/`max_overflow` on `init_db`, defaults unchanged | `db/image_catalog_store.py`: writes raise, and only the phase-2 hook call sites wrap them. `alembic/versions/007_create_image_catalog.py` (revision "007", down "006") |
| Storage and sidecar (P1) | **`services/sidecar.py`:** optional `folder` on `generate_and_upload_sidecar`, used for both `get_file_metadata` (:64) and `write_sidecar_text` (:104). **`services/managed_storage.py`:** public `sidecar_exists(folder, filename)` | — |
| CLI (P1, P3) | — | `tools/catalog.py`: `plan`, `--mode sync`, `--dry-run`, `--host`, `--limit`, `--folder` in P1; `submit`, `status`, `collect` in P3 |
| Hooks (P2) | **`core/workflow.py`:** `_curate_image` :1404-1456, `delete_image` :1496, archive :1053, after the `analyze` call :540. **`web/service.py`:** after the `analyze` call :962; hash the bytes when present. **`web/routers/library.py`:** `_move_in_storage` :520, `_delete_from_storage` :481, `_upload_to_storage` :463. Folders are resolved via `resolve_library_folder`. | — |
| Batch (P3) | `db/models.py` (`CatalogBatch`, plus the `batch_id`/`custom_id` columns) | `alembic/versions/009_create_catalog_batch.py` |
| Tests | `tests/caption_pipeline_fakes.py` (extend `FakeCompletion`; add the batch fake in P3); `tests/test_alembic_migrations.py` (append) | the test files in the tables above |
| Docs | **P1:** the operator runbook section, and `.claude/rules/captions-sidecars.md` (the AC4 exception). **P2:** `docs_v2/03_Architecture/ARCHITECTURE.md`, `docs_v2/02_Specifications/SPECIFICATION.md`, `docs_v2/roadmap/README.md` | — |

### Facts the implementer needs (verified 2026-12-16)

**Request shape**
- `_create_vision_completion` (`services/ai.py:480-491`) sends `response_format={"type":"json_object"}`, temperature and `max_tokens`, then applies `_reasoning_request(stage="vision")`.
- For gpt-6-luna that becomes effort "low", `max_completion_tokens = 1024 + 2048`, and no temperature.
- `vision_max_completion_tokens` isn't in `OpenAIConfig`, so the cap is always 1024.

**Owner-voice seed**
- `senses_seed(bytes)` hashes the original bytes (`ai.py:321-329`).
- Seed from the original bytes, not the resized JPEG.

**Retries**
- `analyze()` already falls back once on `AIServiceError` (`ai.py:563-603`).
- `_ai_retry` retries transient errors up to 3 times (`ai.py:97-101`). Non-retryable errors are classified at `ai.py:66-91`.
- The JSON re-ask is at `ai.py:655-683`.

**Prompt**
- The vision prompt already asks for rope ties by name (`ai_prompts.yaml:37-38`).

**Sidecar**
- `generate_and_upload_sidecar` writes to `image_folder` (`services/sidecar.py:64`, `:104`).
- Phase-2 fields need `captionfile.extended_metadata_enabled`.

**Listing**
- `list_images_with_hashes` returns (filename, ETag) without size.
- `list_objects(prefix)` (`managed_storage.py:574`) gives key, size, ETag and last_modified per page.

**EXIF**
- `resize_image_bytes` doesn't apply EXIF orientation. Use `ImageOps.exif_transpose` for size and orientation.

**Config source**
- `get_config_source()` (`config/source.py:644-658`) returns the orchestrator source when `ORCHESTRATOR_BASE_URL` is set (it also needs `ORCHESTRATOR_SERVICE_TOKEN`). Otherwise it returns `EnvConfigSource`, tenant `default` (`source.py:213-227`).
- Never print or log a config object: `OpenAIConfig` repr includes `api_key`.

**Database**
- `init_db` returns `None` without `DATABASE_URL` (`db/__init__.py:44-77`).

**Caption judge**
- `services/caption_judge.py:82` iterates `dataclasses.fields(ImageAnalysis)`. That is why labels live outside `ImageAnalysis`.

**Caption harness**
- `scripts/caption_eval.py --offline` makes no vision call.
- The AC14 merge gate uses `scripts/caption_sample.py --baseline <commit>`.

### Non-negotiables for this item

- [ ] **Preview and dry-run:**
  - `plan` and `--dry-run` write nothing and call no OpenAI endpoint (AC11).
  - Publish hooks don't run in preview, debug or dry-publish (AC12), matching the sidecar gate at `workflow.py:762`.
- [ ] **Secrets:**
  - No key, endpoint, signed URL or image bytes in any output (AC9).
  - Errors are reduced to class, HTTP status and API error code.
- [ ] **Auth:** no new web routes. Phase-2 hooks sit inside routes that already require admin.
- [ ] **Async hygiene:** hashing, dHash, EXIF and resizing run via `asyncio.to_thread`.
- [ ] **Sidecar stability:**
  - The format is unchanged.
  - Existing sidecars are never overwritten by the catalog (AC4).
  - The rule file records the exception in the phase-1 PR.
- [ ] **Failure isolation:** hooks never fail their action. The CLI raises and stops on repeated DB failures (AC19).
- [ ] **Database:** the catalog commands open at most 2 connections. There is one run per tenant at a time (AC20).
- [ ] **Coverage:** at least 80% on affected modules and 85% overall in each phase's PR.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-131_image-catalog-batch-backfill.md
```

Run it once per phase, naming the phase.

## Hardening report

**Verdict: READY for phase 1.** Two owner questions remain (see Outstanding). Neither blocks phase 1.

| Check | Result |
|---|---|
| Structural completeness | ✅ |
| AC testability | ✅ after the rework below. Process gates moved to "Merge gates". |
| Coverage completeness | ✅ Error cases, crash and resume, and concurrency added (AC19, AC20). |
| TDD readiness | ✅ 56 exact test names across three phases. |
| Ambiguity | ✅ Retry counts, intensity normalisation, re-run inclusion and stop rules defined. |
| Security and safety | ✅ Preview/dry-run, secrets and the sidecar rule are each covered by an AC. |
| Adversarial review | ✅ Ran (`architect-reviewer` rubric, fresh context): 8 must-fix and 9 should-improve findings beyond the self-audit. |

**Changes made during hardening:**
- **AC14.** It became an automated isolation test (caption and judge prompts) plus a live `caption_sample.py` merge gate. The offline harness can't see vision prompt changes.
- **Vision code.** Added `analyze_detailed` / `VisionResult` and a third pure builder, `build_vision_request`. Without them, sync mode and the hooks can't get labels or reply metadata from the shared analyzer.
- **AC5.** Split into AC5a (classification), AC5b (sync: at most 2 calls per image) and AC5c (batch retry).
- **Removing and deleting.** Delete now hard-deletes the row, which fixes the unique-key clash. `removed_at`/`deleted_at` are dropped; a removed image is recognised by its folder.
- **Reconciliation.** Added AC18, so phase 1 alone keeps paths correct, including direct R2 changes.
- **AC3.** Now retries non-`ok` or empty rows, up to 3 attempts.
- **Error handling.** AC19 and AC20 add crash/resume, stop rules and one run per tenant.
- **Batch table.** `pv2_catalog_batch` moved to migration 008 in phase 3 (renumbered to 009 by PUB-133, which took 008).
- **CLI config.** `--env --tenant` dropped; `--host` uses `get_config_source()`. The OpenAI resolver is shared with the web service.
- **CLI options.** Added `--limit` and `--folder`, which the 50-image tie check needs.
- **Store errors.** The store raises; only the hooks swallow errors.
- **Smaller fixes.** Cost estimate from dated price constants. Intensity rules spelled out. Runbook and sidecar-rule update moved to phase 1. Line references corrected (`:540`, `:962`, `library.py:495-499`).

**Resolved 2026-12-16/17:** sidecars stay (1); batch is parked (2); the daily publish runs in the web
app, so no CLI-publish special case (3). Phase 2 also gained AC21: uploads trigger a debounced sync.

**Formerly outstanding (kept for history):**
1. **Should the catalog write sidecars at all?**
   - The reviewer suggests dropping them. That would remove the folder parameter, the AC4 exception and every R2 write from the command.
   - The owner asked for "all images having the sidecar", so they stay in scope unless the owner says otherwise.
2. **Should phase 3 (Batch) become its own roadmap item?**
   - Sync builds the catalog for about $2, and Batch saves about $1 per full run.
   - It stays as phase 3 unless the owner moves it.
3. **How is the daily publish triggered?**
   - Web UI, or a CLI cron in env mode? If it's a cron, phase-2 publish hooks write under tenant `default`, while the catalog lives under the orchestrator tenant.
   - The answer decides whether phase 2 must skip CLI-publish hooks.
