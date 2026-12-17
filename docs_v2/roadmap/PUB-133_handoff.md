# Implementation Handoff: PUB-133 — Flow-Aware Image Pick

**Hardened:** 2026-12-16
**Status:** Ready for implementation in one PR. Implementation needs no catalog run. Release does:
deploy after a complete production catalog run, then run `backfill-history` (spec scope 4).

## For Claude Code

### Test-first targets

All paths are relative to `publisher_v2/`.
- **New files:** `tests/test_flow_pick.py`, `tests/test_workflow_flow_pick.py`,
  `tests/web/test_web_flow_pick.py`, `tests/tools/test_catalog_history.py`.
- **Existing files, append only:** `tests/test_alembic_migrations.py`,
  `tests/test_image_catalog_store.py`, `tests/test_runtime_settings.py`.
- Before writing, `ls` the target. No name below collides with an existing test (checked
  2026-12-16).

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `tests/test_alembic_migrations.py` | `test_migration_008_adds_and_drops_last_published_at` |
| AC2 | `tests/test_image_catalog_store.py` | `test_mark_published_stamps_all_rows_with_sha_and_keeps_newer` |
| AC2 | `tests/test_image_catalog_store.py` | `test_mark_published_ignores_other_tenants` |
| Scope 2 | `tests/test_image_catalog_store.py` | `test_flow_snapshot_projects_columns_without_analysis` |
| AC3 | `tests/test_workflow_flow_pick.py` | `test_successful_publish_marks_catalog_history_before_archive` |
| AC3 | `tests/test_workflow_flow_pick.py` | `test_select_filename_publish_marks_catalog_history` |
| AC3 | `tests/test_workflow_flow_pick.py` | `test_failed_preview_debug_and_dry_publish_do_not_mark_history` |
| AC4 | `tests/test_workflow_flow_pick.py` | `test_history_write_failure_does_not_fail_publish` |
| AC5 | `tests/tools/test_catalog_history.py` | `test_backfill_history_matches_by_etag_or_sha_and_reports_counts` |
| AC5 | `tests/tools/test_catalog_history.py` | `test_backfill_history_is_idempotent_and_keeps_newer` |
| AC5 | `tests/tools/test_catalog_history.py` | `test_backfill_history_dry_run_writes_nothing` |
| AC6 | `tests/tools/test_catalog_history.py` | `test_sync_run_ends_with_history_backfill` |
| AC7 | `tests/test_flow_pick.py` | `test_history_counts_duplicate_sha_once` |
| AC8 | `tests/test_flow_pick.py` | `test_run_continues_in_current_location_below_target` |
| AC8 | `tests/test_flow_pick.py` | `test_run_length_skips_other_and_null_locations` |
| AC9 | `tests/test_flow_pick.py` | `test_run_switches_to_least_recently_used_location_at_target` |
| AC9 | `tests/test_flow_pick.py` | `test_switch_prefers_never_used_location_and_breaks_ties_by_name` |
| AC10 | `tests/test_flow_pick.py` | `test_run_switches_early_when_location_exhausted` |
| AC11 | `tests/test_flow_pick.py` | `test_switch_accepts_small_location_when_none_has_three` |
| AC12 | `tests/test_flow_pick.py` | `test_target_length_from_first_sha_is_stable` |
| AC13 | `tests/test_flow_pick.py` | `test_candidates_ordered_by_tier` |
| AC14 | `tests/test_flow_pick.py` | `test_near_duplicate_goes_to_tier_four_and_null_dhash_never_matches` |
| AC15 | `tests/test_flow_pick.py` | `test_soft_score_intensity_framing_and_shoot` |
| AC16 | `tests/test_flow_pick.py` | `test_seeded_rng_is_deterministic_and_top_pick_from_first_three` |
| AC16 | `tests/test_flow_pick.py` | `test_order_contains_every_candidate_once` |
| AC17 | `tests/test_flow_pick.py` | `test_cold_start_targets_location_with_most_candidates` |
| AC18 | `tests/test_workflow_flow_pick.py` | `test_fallback_reasons_use_random_order_and_log_reason` (parametrised over: disabled, no_database, storage_not_managed, catalog_read_error, catalog_empty, no_catalogued_candidates) |
| AC19 | `tests/test_workflow_flow_pick.py` | `test_automatic_pick_tries_candidates_in_ranked_order` |
| AC19 | `tests/test_workflow_flow_pick.py` | `test_select_filename_bypasses_ranker` |
| AC20 | `tests/web/test_web_flow_pick.py` | `test_publish_mode_random_endpoint_walks_ranking` |
| AC20 | `tests/web/test_web_flow_pick.py` | `test_publish_disabled_keeps_random_pick` |
| AC21 | `tests/web/test_web_flow_pick.py` | `test_flow_snapshot_cached_until_listing_invalidated` |
| AC22 | `tests/test_flow_pick.py` | `test_folder_slashes_are_normalised` |
| AC23 | `tests/test_workflow_flow_pick.py` | `test_preview_returns_pick_reason_and_writes_nothing` |
| AC23 | `tests/test_workflow_flow_pick.py` | `test_print_pick_reason_formats_summary` |
| AC24 | `tests/test_workflow_flow_pick.py` | `test_flow_pick_log_has_no_filename_url_or_secret` |
| Scope 8 | `tests/test_runtime_settings.py` | `test_flow_pick_disabled_env_parsing` |
| Scope 3 | `tests/test_workflow_flow_pick.py` | `test_app_and_web_wire_catalog_store_into_orchestrator` |

AC25 closes no issues. There is no test for it.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| Database | In-memory SQLite with `Base.metadata.create_all` | `tests/catalog_fakes.py::memory_db`, `seed_row`, `catalog_rows` |
| R2 / S3 | Real `ManagedStorage` over the in-memory boto fake. ETags are real MD5. | `tests/catalog_fakes.py::CatalogS3`, `managed_storage` |
| Legacy storage path (AC18 `storage_not_managed`) | The dummy storage in `tests/test_workflow_metadata_selection.py` (`supports_content_hashing` False) | the pattern in that file |
| Publishers | Fake publisher with scripted success or failure | `tests/test_workflow_metadata_selection.py` publisher pattern; `tests/test_workflow_partial_publish.py` |
| OpenAI | Not needed for ranking. Workflow tests run with a stub AI service (as in `test_workflow_metadata_selection.py`) or `caption_pipeline_fakes.FakeOpenAI` | `tests/conftest.py::fake_openai` |
| Randomness | Inject `random.Random(seed)` into `rank`. The workflow and web take it from an attribute the tests can set. | — |
| Store failure (AC4, AC18) | A store subclass or monkeypatched method that raises `SQLAlchemyError` | — |
| Alembic | Subprocess against a temporary SQLite file | `tests/test_alembic_migrations.py::_alembic` |
| Logs (AC18, AC24) | `caplog` on the `publisher_v2` logger | — |

### Files likely touched

Paths are relative to `publisher_v2/src/publisher_v2/`.

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Migration | — | `alembic/versions/008_add_catalog_last_published_at.py` (revision "008", down "007") |
| Model and store | `db/models.py` (`ImageCatalog.last_published_at`); `db/image_catalog_store.py` (`mark_published`, `flow_snapshot`, `FlowRow`) | — |
| Ranker | — | `services/flow_pick.py` (`rank`, `FlowRanking`, `FlowReason`, constants) |
| Workflow | **`core/workflow.py`:** constructor param :76-89; metadata path :171 uses the ranking; legacy path :261 records `storage_not_managed`; `mark_published` after the publish and before archive (around :1047-1064); `pick_reason` on the preview result (:1122-1126) | — |
| Result and preview | `core/models.py` (`WorkflowResult.pick_reason`); `utils/preview.py` (`print_pick_reason`); `app.py` (call it in preview; wire the store :111-131) | — |
| Web | **`web/service.py`:** build and keep the store next to the publish store (:292-311, lazy :537-546); `get_random_image` :645-670 ranks when `publish_enabled`; cache the snapshot; clear it in `invalidate_image_listing` :552 | — |
| Settings | `config/runtime_settings.py` (`flow_pick_disabled` via `_bool_env`, :45) | — |
| Catalog CLI | `tools/catalog.py` (`backfill-history` subcommand; the sync run ends with the backfill) | — |
| PUB-131 docs | Already updated on this branch: batch renumbered to 009 | — |
| Docs | `docs_v2/03_Architecture/ARCHITECTURE.md`; the operator runbook (where PUB-131 put the catalog section); `docs_v2/roadmap/README.md` | — |

### Facts the implementer needs (verified 2026-12-16)

**Picking today**
- Production runs only the `web` process (`Procfile`). The daily image is the one publish mode
  shows (`/api/images/random` → `get_random_image`, `web/service.py:645-670`). It is then published
  via `select_filename` (`web/service.py:1224`).
- The client's mode is derived from `publish_enabled` (`index.html:2865`). Curate mode also calls
  the random endpoint (`index.html:1200`).

**History**
- `selected_hash` (the SHA-256 of the bytes) is set on every selection path
  (`core/workflow.py:186/228/275`), including `select_filename`.
- `lease_hash = selected_content_hash or selected_hash` (`core/workflow.py:447`).
- `PublishRecord` has `status="published"` and `finished_at` (`db/models.py:145-170`,
  `db/publish_store.py:230`).
- The archive is a copy plus delete (`services/managed_storage.py:477`). Catalog reconciliation
  moves a row with its other columns (`db/image_catalog_store.py:127-136`), so `last_published_at`
  survives an archive followed by a sync. An orphan delete (`tools/catalog.py`) loses it.

**Matching**
- ETags have their quotes stripped on both sides (`services/managed_storage.py:312`, `:599`;
  `tools/catalog.py:243`).
- Catalog folders are stored without leading or trailing slashes.

**Publish outcome**
- `record_posted` uses `all_success` with a publish store and `any_success` without one
  (`core/workflow.py:1050`). The archive needs `all_success`.
- PUB-133 marks history on `any_success`: the image was posted somewhere.

**Preview**
- Preview logs at WARNING (`app.py:65`), so the reason goes through `print_pick_reason`.

**Tenant**
- The web tenant is `runtime.tenant`, the same as catalog `--host`.
- The CLI tenant is `"default"`.

### Non-negotiables for this item

- [ ] **Preview, debug and dry-publish:**
  - no `mark_published`
  - no database, storage or state write
  - the ranker itself is pure
- [ ] **Failure isolation:**
  - Any catalog read error falls back to random.
  - Any history write error is logged and never fails a publish.
- [ ] **Contracts:**
  - The `/api/images/random` response schema is unchanged.
  - CLI flags are unchanged. `backfill-history` is a new subcommand.
- [ ] **Logs:** no filename, URL or secret in `flow_pick` lines.
- [ ] **Async hygiene:** the store calls are async. The ranker is pure, about 2.4k rows, and runs
  inline.
- [ ] **Coverage:** at least 80% on affected modules and 85% overall.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-133_flow-aware-image-pick.md
```

## Hardening report

**Verdict: READY.** No owner questions are open.

| Check | Result |
|---|---|
| Structural completeness | ✅ |
| AC testability | ✅ 25 ACs, each with exact pytest names. AC25 is process. |
| Coverage completeness | ✅ Every fallback reason, the failure paths, idempotency and caching are covered. |
| TDD readiness | ✅ 38 exact test names. The RNG is injectable. |
| Ambiguity | ✅ Tiers, the run, target, `T` and tie-break rules are spelled out. |
| Security and safety | ✅ Preview and dry-publish, log content, and failure isolation are each covered by an AC. |
| Adversarial review | ✅ Ran in a fresh context: 11 must-fix and 9 should-improve findings, all applied. |

**Changes made during hardening:**
- **Wiring:**
  - an `image_catalog_store` constructor parameter
  - the store wired in `app.py` and both web constructions
  - store methods `mark_published` and `flow_snapshot`
- **Migration:** PUB-133 takes 008. PUB-131 phase 3 is renumbered to 009 in its spec and handoff.
- **History:** counts distinct SHA-256 values, so duplicate records no longer inflate runs.
- **Ranking rules:**
  - five explicit tiers
  - run and target rules with name tie-breaks
  - entries without a real location are skipped
  - `T = int(sha, 16) % 3 + 3`
  - a seeded `rng`
- **Backfill:**
  - idempotent, and never moves a timestamp backwards
  - matches by ETag or SHA-256
  - runs automatically after each sync
- **Publish:** "publish" means `any_success`, outside preview, debug and dry-publish, with the
  history written before the archive.
- **Preview:** the reason is carried by `WorkflowResult.pick_reason` and printed by
  `print_pick_reason`.
- **Web:**
  - ranks only when `publish_enabled`, so curate mode is unchanged
  - the snapshot is cached with the listing TTL, which protects the viewer-accessible endpoint
- **Settings and fallbacks:**
  - the kill switch is in `RuntimeSettings`
  - fallback reasons `storage_not_managed` and `no_catalogued_candidates` added
  - folder normalisation added
- **Problem statement:** the ETag claim is softened (only multipart copies change it), and the
  CLI-cron tenant risk is dropped, because production publishes through the web.
