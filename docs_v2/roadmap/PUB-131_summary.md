# PUB-131 — Image Catalog With a Batch Backfill: Implementation Summary (Phases 1 and 2)

**Status:** Phase 1 shipped and the production backfill is done (2026-12-17). Phase 2 (hooks and sync
after upload) is implemented on `feat/pub-131-phase2`, not yet pushed or merged (2026-12-17). Phase 3
(batch) is parked: the owner decided it is not needed once the backfill completed. The phase-2 section
is at the end of this file; the sections above describe phase 1.
**Date:** 2026-12-16

Phase 1 = catalog core in sync mode: AC1–AC4, AC5a, AC5b, AC6, AC9, AC11, AC14, AC15, AC16 (007),
AC18, AC19, AC20.

## Files Changed

New (paths under `publisher_v2/src/publisher_v2/` unless stated):
- `services/catalog_labels.py` — closed-choice tables, `CatalogLabels`, `normalise_labels` (case-fold,
  synonyms, rope rule, intensity rules, substitution count), `PROMPT_VERSION`, `SCHEMA_VERSION`.
  Unusable replies are classified by PUB-132's `VisionReplyError` in the analyzer; `tools/catalog.py`
  maps its category to a row status (`_REPLY_STATUS`).
- `config/openai_resolver.py` — shared `resolve_openai_config(source, runtime)` (deep copies).
- `db/image_catalog_store.py` — `ImageCatalogStore`: upsert/get/find_by_sha/copy_analysis/list_rows/
  move/delete; every write raises.
- `tools/catalog.py` — `plan`, `--mode sync`, `--dry-run`, `--host`, `--limit`, `--folder`;
  reconciliation, stop rules, per-tenant advisory lock, JSON summary, dated price constants.
- `publisher_v2/alembic/versions/007_create_image_catalog.py` — `pv2_image_catalog` (rev 007, down 006).

Modified:
- `services/ai.py` — pure `build_vision_messages`, `build_vision_request`, `parse_vision_payload`;
  `VisionResult`; `analyze_detailed(source, *, fallback=False)`; `analyze()` wraps it with unchanged
  results. `vision_fallback_triggered.original_error` is reduced to class/status/code (AC9).
- `config/static/ai_prompts.yaml` — label block added to `vision.user`; every existing line kept.
- `utils/images.py` — `ImageFeatures`, `image_features` (dHash, EXIF time, size after `exif_transpose`).
- `utils/logging.py` — `root_cause`, `describe_error` (class, status, code only).
- `db/models.py` — `ImageCatalog`. `db/__init__.py` — `init_db(..., pool_size=3, max_overflow=5)`.
- `services/managed_storage.py` — `sidecar_exists` (404 → False, other errors raise);
  `write_sidecar_text(..., if_absent=False)` → `IfNoneMatch="*"`.
- `services/storage.py`, `services/storage_protocol.py` — same keyword-only `if_absent` (Dropbox:
  `WriteMode.add`); defaults unchanged.
- `services/sidecar.py` — optional `folder=` and `if_absent=`; error log uses `describe_error`.
- `web/service.py` — `_ensure_ai_service` calls the shared resolver; backoff and #86 handling kept.
- `docs_v2/05_Configuration/CONFIGURATION.md` — operator runbook "Image catalog (PUB-131)".
- `.claude/rules/captions-sidecars.md` — AC4 exception recorded (catalog writes only missing sidecars,
  never overwrites; labels never in the sidecar).

Tests:
- New: `tests/tools/test_catalog.py`, `tests/test_image_catalog_parsing.py`,
  `tests/test_vision_request_builder.py`, `tests/test_image_features.py`,
  `tests/test_image_catalog_store.py`, `tests/web/test_resolve_openai_config.py`, helper
  `tests/catalog_fakes.py`.
- Modified: `tests/caption_pipeline_fakes.py` (`FakeCompletion` gains `finish_reason`/`refusal`,
  defaults unchanged); `tests/test_alembic_migrations.py` (appended 007 test; the 006 test now
  upgrades to "006" instead of "head", the same pinning PUB-100 did for 005).

## Acceptance Criteria

- [x] AC1 — `test_sync_run_catalogs_new_image_with_labels_features_and_versions`, `test_sync_run_writes_missing_sidecar_in_the_image_folder`
- [x] AC2 — `test_plan_includes_root_keep_archive_and_excludes_remove_folder`, `test_folder_and_limit_options_restrict_selection`
- [x] AC3 — `test_plan_skips_ok_rows_at_current_versions_with_matching_size_and_etag`, `test_plan_includes_changed_outdated_empty_or_retryable_rows`, `test_plan_stops_retrying_after_three_attempts`, `test_plan_includes_exhausted_row_when_version_changed`
- [x] AC4 — `test_existing_or_shared_stem_sidecar_is_never_touched`, `test_sidecar_head_error_other_than_404_skips_write`, `test_catalog_sidecar_write_is_conditional`
- [x] AC5a — `test_empty_or_refused_reply_gets_status_and_category`
- [x] AC5b — `test_sync_empty_or_refused_result_retried_once_at_fallback_settings`, `test_sync_ai_error_after_analyzer_fallback_is_not_retried`
- [x] AC6 — `test_out_of_list_label_stored_as_other_and_counted`, `test_intensity_normalisation`, `test_rope_fields_forced_to_none_without_rope`
- [x] AC9 — `test_catalog_output_never_contains_secrets_urls_or_image_bytes`, `test_catalog_errors_show_only_class_status_and_code`, `test_main_setup_errors_print_only_class_status_code`
- [x] AC11 — `test_plan_and_dry_run_write_nothing_and_call_no_openai`, `test_plan_and_dry_run_do_not_resolve_openai_key`
- [x] AC14 (automated part) — `test_label_values_never_reach_caption_or_judge_prompts`, `test_sync_request_payload_unchanged_apart_from_label_instructions`, `test_analyze_wrapper_returns_same_result_as_before_extraction`. **Live merge gate still open** (see below).
- [x] AC15 — `test_run_summary_reports_status_duplicates_moves_tokens_cost_substitutions`
- [x] AC16 (007) — `test_migration_007_creates_and_drops_image_catalog_table`
- [x] AC18 — `test_reconcile_moves_row_to_new_path_found_by_sha_without_openai_call`, `test_reconcile_deletes_row_whose_bytes_are_gone`, `test_sync_follows_moved_image_by_sha_when_etag_differs`, `test_folder_option_does_not_delete_rows_of_images_in_other_folders`
- [x] AC19 — `test_rerun_after_crash_plans_only_remaining_images`, `test_three_consecutive_fatal_openai_errors_stop_run_with_exit_1` (401 and 429 `insufficient_quota`), `test_three_consecutive_db_write_failures_stop_run_with_exit_1`, `test_missing_database_stops_write_steps_but_not_plan`, `test_download_or_decode_failure_marks_image_failed_and_continues`, `test_download_failure_keeps_previous_analysis_on_row`
- [x] AC20 — `test_second_concurrent_run_for_tenant_stops_before_listing`
- [x] Scope 2/3/4, impl. note — `test_dhash_is_64_bit_and_stable_under_resize`, `test_exif_capture_time_read_from_original_bytes`, `test_dimensions_and_orientation_follow_exif_rotation`, `test_upsert_keys_by_path_and_duplicate_sha_copies_analysis`, `test_store_write_errors_propagate`, `test_duplicate_copies_from_current_ok_source`, `test_host_resolves_tenant_config_and_openai_key_via_shared_resolver`, `test_web_service_uses_shared_openai_resolver`, `test_resolver_returns_deep_copy_not_sharing_nested_models`, `test_catalog_uses_small_db_pool`

## Test Results

`2403 passed, 2 skipped, 29 deselected` (random order; also green on seeds 12345 and 987).
Baseline before PUB-131: 2326 passed.

## Quality Gates

- Format: ✅ (`ruff format --check`: 290 files already formatted)
- Lint: ✅ (`ruff check`: all checks passed)
- Type check: ✅ (`mypy`: no issues in 69 source files)
- Tests: 2403 passed, 0 failed
- Coverage: 94% overall. Affected modules: `tools/catalog.py` 92%, `services/catalog_labels.py` 100%,
  `services/ai.py` 97%, `db/image_catalog_store.py` 98%, `db/models.py` 96%, `db/__init__.py` 100%,
  `config/openai_resolver.py` 100%, `utils/images.py` 94%, `utils/logging.py` 100%,
  `services/sidecar.py` 94%, `services/managed_storage.py` 95%, `services/storage.py` 93%,
  `services/storage_protocol.py` 100%, `web/service.py` 85%.

## Subagent Verdicts

- `code-reviewer`: BLOCKED in round 1 (3 blockers: `--folder` reconciliation deleting rows of images in
  other folders; a transient HEAD error able to overwrite a sidecar; the SHA follow path untested) →
  fixed test-first → **PASS WITH NITS** in round 2.
- `security-auditor`: PASS WITH NITS in round 1 (setup exceptions could print the R2 endpoint;
  a race between check and write on the sidecar; shallow resolver copy; key fetched for read-only runs) →
  all fixed → **PASS WITH NITS** in round 2.

Remaining nits (not blocking):
- Dropbox `write_sidecar_text(if_absent=True)` has no direct test. It cannot be reached from the
  catalog, which requires managed (R2) storage.
- An expected 412 conflict is logged at ERROR in `sidecar.py` before the catalog's WARNING.
- Two older `error=str(exc)` log lines remain outside the catalog path (`services/sidecar.py:311`,
  `web/service.py:455`). Follow-up.
- Bandit did not run: it is not installed in the project environment.

## Linked Issues

None closed (AC17). #388 was closed separately by PUB-132 (merged to main first). In the merge, PUB-132's
behaviour wins in the shared analyzer: an unusable reply raises `VisionReplyError(category)` and falls
back by itself. The catalog maps the category: refusal and content_filter → `refused`; length,
empty_reply and empty_description → `empty_reply`. It makes its own extra fallback call only when the
analyzer's fallback is off, so each image still gets at most 2 vision passes. `classify_reply` was removed.
The AC5a, AC5b and AC15 tests were updated to this contract; their names are unchanged.

## Merge gate still open

AC14 live check: `scripts/caption_sample.py --baseline <main commit>` on ≥5 images. The report goes in
`docs_v2/09_Reviews/` and the owner judges it. It needs a real OpenAI key, so the owner runs it.

## Notes — decisions and deviations

Lead resolutions of spec gaps:
- `attempts` increases by 1 per image run not ending `ok`. The primary call and its single AC5b retry
  count as one run. Changed bytes or an `ok` result reset it.
- The empty-description rule in AC3 applies to `ok` rows only. Read literally, failed rows (which have no
  description) would retry forever; the `attempts < 3` cap governs them. A version change includes a row
  even when its attempts are exhausted.
- OpenAI failure category: `openai`. Fatal for the stop rule, after `analyze()`'s own retries and
  fallback: auth/permission errors, and 429 `insufficient_quota`.
- A closed label field missing from the reply becomes `other` and counts as a substitution. Values are
  case-folded, and spaces and hyphens become underscores before matching.
- The analyzer's `vision_fallback_triggered` log keeps its `original_error` key, but its value is now
  class/status/code. This is log-only and the AC9 tests required it; return values are unchanged.

Deviations from the spec text, with reasons:
- **`plan` matches moved images by size+ETag first, then by SHA-256.** It does not hash every listed
  image. Only unrowed objects whose size matches a vanished row are downloaded and hashed. This keeps
  `plan` read-only and cheap while still following AC18's SHA rule. Reconciliation always covers root,
  keep and archive; `--folder` and `--limit` narrow only what gets analysed. Without this, a
  `--folder root` run would delete the rows of published images, which now sit in archive.
- **`plan` and `--dry-run` also take the tenant lock**, per AC20 as written. A `plan` started during a
  sync run stops with "a catalog run is already active". A database that is configured but unreachable
  stops every command with a one-line error. Only a *missing* database is exempt, as the spec says.
- **Catalog sidecar writes are conditional** (`IfNoneMatch="*"`), and any HEAD error other than 404
  skips the write. This goes beyond the spec's check-then-write, so AC4's "never overwrite" holds under
  concurrent web writes and transient errors.
- **gpt-6-luna prices ($0.10 in / $0.50 out per 1M) were back-derived** from the spec's $1.87
  projection and still need checking against OpenAI's pricing page. `PRICES_AS_OF` and its comment say so.
- **Folder resolution is copied** from `web/routers/library.py`, because importing the web layer into
  `tools/` loads dotenv. The copy already differs: root is slash-stripped in the catalog but not in the
  router. It must move into a shared module before the phase-2 hooks land (N4).

## Production backfill (2026-12-16/17)

Released to production as v72 (`d681e49`); migration 007 ran on Hetzner prod.

- 50-image trial: all `ok`, est $0.043.
- Full sync (`run.4723`, 18:15–00:23 CET): 2,331 selected, all `ok`, 0 refused/empty/failed, 0
  duplicates, moved or removed. 9.41M prompt + 2.25M completion tokens, est $2.06. Together with the
  trial and a first run cut off by Eco idling, all 2,424 images are catalogued.
- Labels replaced by `other` (substitutions): 4–6 per field, none for `tie_type` and `intensity`.
- About 9.5 s per image in sync mode, about 8 s of it the vision call.
- Heroku Eco idles after 30 minutes without web traffic and kills one-off dynos (the first run died
  with exit 143 after 43 images). Ping `/health/live` every 10 minutes during long runs.

**Owner check of `tie_type` (50 images):** 37 right, 13 wrong, 74% (bar 70%). 10 of the 13 should have
been `other`: the model names a tie (mostly `karada`/`chest_harness`) where there is none, clustered in
one shoot (160328_FL_65xx–66xx). One row marked right with a correction to `other` gives 72% if counted
wrong. `tie_type` is fit for soft ranking, not hard filtering.

**Batch parked.** Batch mode only made the first backfill cheaper. Sync finished it for about $2, and
later syncs only analyse new, changed or failed images. Phase 3 stays in the spec but will not be built
unless a full re-catalogue (a new model or schema version) makes it worth it.

Consumer reference: `docs_v2/02_Specifications/IMAGE_CATALOG_REFERENCE.md`.

## Left for phase 3

- Phase 3, parked (AC5c, AC7, AC8, AC10, AC16/009): batch mode with `submit`/`status`/`collect`,
  `pv2_catalog_batch`, the `batch_id`/`custom_id` columns, file cleanup and the batch fake.

# Phase 2 — hooks and sync after upload (2026-12-17)

AC12, AC13, AC21. Owner decisions 6, 7, 11 (PR #394) applied as written.

## Files Changed (phase 2)

New (under `publisher_v2/src/publisher_v2/`):
- `config/library_folders.py` — `under_root`, `resolve_folder`, `catalog_folders`: one slash-stripped
  rule shared by `web/routers/library.py` and `tools/catalog.py` (N4). Outside `web/`, so the CLI does
  not load dotenv.
- `services/catalog_hooks.py` — `CatalogHooks`: `record_analysis`, `moved`, `removed`, `mark_changed`.
  Every method swallows errors and logs a `catalog_hook_failed` warning with `describe_error` only.
- `services/catalog_sync.py` — `CatalogSyncScheduler`: per-tenant debounce, single flight, one queued
  follow-up, lock-held retry (30 s, up to 120 times), clean cancel; clock and sleep injectable.
- `web/catalog_sync.py` — `request_catalog_sync` (called by the upload route; never raises, never waits)
  and `run_service_catalog_sync` (skips with an INFO `catalog_sync_skipped` and a reason: `disabled`,
  `no_database`, `no_openai_key`, `no_managed_storage`; else `run_catalog` for the web app's tenant).

Modified:
- `core/workflow.py` — `WorkflowOrchestrator(catalog_hooks=None)`. Uses `analyze_detailed` only when hooks
  are set and the run is not preview, dry-publish or debug; otherwise `analyze()` exactly as before.
  Hooks after archive (root → archive), Keep (→ keep), Remove and delete (row deleted).
- `web/service.py` — `catalog_hooks` (built when a database and managed storage exist); Analyze records
  after a fresh analysis, not on a sidecar cache hit; `str(exc)` log line replaced by `describe_error`.
- `web/routers/library.py` — hooks after a successful move, delete and overwriting upload; the upload
  route requests a sync after any stored upload.
- `web/app.py` — shutdown closes the scheduler before the engine is disposed and resets it.
- `config/runtime_settings.py` — `catalog_sync_on_upload`, `catalog_sync_debounce_seconds`.
- `db/image_catalog_store.py` — `mark_changed` (size and ETag cleared; never creates a row); `move` takes
  a nullable ETag.
- `tools/catalog.py` — `CatalogRun.lock_held`; `run_catalog(report=False)` prints nothing (logs instead).
- `services/sidecar.py` — `describe_error` in the old error line; an expected 412 on `if_absent` logs at INFO.
- Docs: ARCHITECTURE, SPECIFICATION, CONFIGURATION (two env vars, Eco caveat, backlog warning),
  IMAGE_CATALOG_REFERENCE (freshness now live), roadmap index (PUB-131 row), `PUB-131_plan.yaml`.

Tests (new files, `create mode` confirmed in the commit): `tests/test_library_folders.py`,
`tests/test_catalog_hooks.py`, `tests/test_catalog_move_hooks.py`, `tests/test_workflow_catalog_upsert.py`,
`tests/web/test_web_analyze_catalog_upsert.py`, `tests/web/test_catalog_sync_on_upload.py`. Appended:
`tests/catalog_fakes.py`, `tests/test_image_catalog_store.py`, `tests/tools/test_catalog.py`.

## Acceptance Criteria (phase 2)

- [x] AC12 — `test_fresh_analyze_upserts_catalog_row_with_labels`, `test_analyze_without_bytes_upserts_row_without_sha`, `test_catalog_write_failure_does_not_fail_analyze`, `test_publish_with_vision_upserts_catalog_row_best_effort`, `test_preview_debug_and_dry_publish_write_no_catalog_row`, plus `test_analyze_served_from_sidecar_cache_writes_no_row`
- [x] AC13 — `test_keep_publish_archive_and_library_move_update_folder`, `test_remove_and_library_delete_delete_row`, `test_upload_overwrite_marks_row_changed`, `test_hook_write_failure_does_not_fail_the_action`
- [x] AC21 — `test_successful_upload_requests_sync_and_failed_upload_does_not`, `test_burst_of_uploads_starts_one_sync_after_quiet_period`, `test_upload_response_does_not_wait_for_sync`, `test_lock_held_queues_exactly_one_follow_up_run`, `test_disabled_or_missing_db_or_key_skips_with_info_log`, `test_sync_failure_logs_warning_and_never_affects_uploads`

## Quality Gates (phase 2)

See the final report for the exact numbers of the last run (format, ruff, mypy, pytest random order,
coverage).

## Subagent Verdicts (phase 2)

- `test-engineer`: red phase for AC12, AC13, AC21 plus hook, scheduler and wiring tests; one test line
  (`vars()` on a slots dataclass) was wrong and was removed by the lead.
- `code-reviewer`: PASS WITH NITS, no blocker. Fixed: lock-held retries raised from 10 to 120 (AC21 says
  the follow-up starts when the lock is free); the scheduler drops a tenant's state when its task ends
  (so it does not hold an evicted service); the scheduler is reset at shutdown; the give-up test asserts
  an exact count. Left: Analyze waits on the hook's HEAD and hashing before it answers (best effort, no
  timeout); the 412 downgrade matches on the `describe_error` string.
- `security-auditor`: PASS WITH NITS, no secret, route, tenant or injection finding. Left as decided by
  the owner (decision 11, "a full sync"): the upload-triggered sync has no cap, so a large backlog is
  paid for by the next upload; documented in CONFIGURATION.md.

## Notes — decisions and deviations (phase 2)

- Root is now slash-stripped in the router too (`resolve_library_folder("root")` used to return
  `image_folder` as configured). Every caller already stripped slashes when it built a key; all library
  tests pass unchanged.
- The workflow archive step passes the raw `archive_folder` to storage, while the hook resolves it under
  the image root. With the orchestrator's full prefixes they agree; with an INI-era short segment the row
  can sit under another folder until the next sync reconciles it (AC18).
- Each hook call is bounded by `HOOK_TIMEOUT_SECONDS` (10 s, `CatalogHooks(timeout=...)`): a hung R2 HEAD or
  database call logs the usual warning and the action goes on. This closes the code-reviewer's Analyze
  latency nit.
- PUB-133 coordination: `WorkflowOrchestrator(image_catalog_store=...)` is built from the session factory
  in `app.py` (CLI), `web/service.py` and the lazy orchestrator, and `WebImageService.image_catalog_store`
  keeps a reference. Phase 2 does not write through it. `execute` has a commented seam between a
  successful publish and the archive step for PUB-133's `mark_published`. The archive hook moves the row
  in place (`store.move`), which a test pins by row id. No migration added (PUB-133 owns 008; the batch table is 009). The shared
  folder helper strips leading and trailing slashes on both sides (AC22 normalisation).
- Hooks cost one R2 HEAD (size and ETag) per recorded analysis, so the next `plan` does not select the
  image as changed.
- Upload with overwrite clears the row's size and ETag instead of deleting the row.
- Library delete and upload only act on the root folder, as the routes do.
- CHANGELOG.md not edited: this repo has no `changelog.d/` directory.
- Nits from phase 1 done: `describe_error` in `services/sidecar.py` and `web/service.py`; 412 at INFO.
  Not done: a Dropbox `if_absent` test, a `json_decode_error` catalog test, a fatal-streak-reset test.
- The pool test on SQLite observes only the store's sessions (at most 1 open); the lock's one Postgres
  connection is not visible there, so "at most 2" rests on the code.
