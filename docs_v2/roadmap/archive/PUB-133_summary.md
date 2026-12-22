# PUB-133 — Flow-Aware Image Pick: Implementation Summary

**Status:** Done. Merged in #396 (`865a3f5`) and released to production (v74) on 2026-12-17; backfill run (58 records updated). First production pick logged `mode=flow`.
PUB-131 phase 2 had already merged (#395) when this branch was cut, so the store wiring and folder
helper were reused, not duplicated.

## Files Changed

New (under `publisher_v2/`):
- `alembic/versions/008_add_catalog_last_published_at.py` — nullable timezone-aware column (rev 008, down 007).
- `src/publisher_v2/services/flow_pick.py` — pure ranker `rank(...)`, `FlowRanking`, `FlowReason`, named constants,
  and `pick_order` (fallback, `flow_pick` log fields, preview summary).

Modified (under `src/publisher_v2/`):
- `db/models.py`, `db/image_catalog_store.py` — `last_published_at`; new `FlowRow`, `mark_published`,
  `flow_snapshot`, `backfill_history`. Existing methods unchanged; `move` still updates in place.
- `core/workflow.py` — ranked order on the metadata path, `storage_not_managed` on the legacy path,
  `select_filename` bypasses the ranker, one separate `mark_published` block before the archive step.
- `core/models.py` (`WorkflowResult.pick_reason`), `utils/preview.py` (`print_pick_reason`), `app.py`.
- `web/service.py` — ranks when `publish_enabled`; snapshot cached with the listing TTL, cleared in
  `invalidate_image_listing`.
- `tools/catalog.py` — `backfill-history` subcommand; `run_catalog` ends with the backfill (second
  connection of the lock, failures logged, never change the exit code).
- `config/runtime_settings.py` — `flow_pick_disabled` (`FLOW_PICK_DISABLED`).

Docs: ARCHITECTURE.md, CONFIGURATION.md (runbook), IMAGE_CATALOG_REFERENCE.md, PUB-131 docs (batch is 009),
roadmap README, this summary and the plan.

## AC → tests
Every test name in the (deleted) handoff exists unchanged (AC18 parametrised over six reasons). Extras:
`test_constants_are_named_and_match_the_spec`, `test_malformed_catalog_value_falls_back_to_random_instead_of_raising`.

## Deviations
- `backfill_history` is one store method on one connection, not a loop of `mark_published` calls (same result,
  fits the two-connection budget).
- Existing `test_migration_007_...` now upgrades to `007` instead of `head` (head is 008).
- Handoff test fixes: archive copies image and sidecar (2 `copy_object`); a no-op posted-hash patch removed
  (suite hygiene guard).
- No `app.py` preview-print test (needs the large CLI mock config); format and reason content are tested.
- No `CHANGELOG.md` edit; this repo has no `changelog.d/`.
- Cold start reports `action="start"`, `target_length=None`. If `r >= T` and no other real location has an
  eligible candidate, the run stays and reports `continue`.
- A malformed catalog value (security review) falls back to random as `catalog_read_error`.

## Agent verdicts
Code review: approve (nits only). Security audit: pass (one robustness warning, fixed).

## Release
1. Merge, deploy; migration 008 runs on release.
2. One-off dyno (ping `/health/live` while it runs):
   `backfill-history --host fetlife.shibari.photo --dry-run`, then without `--dry-run`.
3. Watch `flow_pick` log lines; `FLOW_PICK_DISABLED=1` reverts to random.
