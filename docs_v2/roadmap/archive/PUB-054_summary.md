# PUB-054 — Publish State Integrity: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-12-31

## Files Changed

- `core/workflow.py` — `_PassedOver` counts skipped images by reason; `nothing_left_to_publish`; stop without a store in orchestrated mode; publish-date rule; state file only in standalone mode
- `core/models.py` — `WorkflowResult.outcome`
- `db/__init__.py` — `require_database`, used by the web app and the CLI
- `db/publish_store.py` — `closed_hashes` replaces `blocked_hashes`; `_key` builds the row key
- `db/image_catalog_store.py` — `mark_published(..., only_missing=False)`
- `utils/state.py` — `load_posted`, `save_posted`
- `app.py`, `web/app.py` — start-up refusal; exit code 3; `outcome` in `workflow_complete`
- `config/runtime_settings.py` — comment on the lease floor
- `CONFIGURATION.md`, `ARCHITECTURE.md`, `USER_FLOW.md`, `SPECIFICATION.md`, `IMAGE_CATALOG_REFERENCE.md`
- Tests: `test_pub054_startup.py`, `test_pub054_selection.py`, `test_pub054_state_file.py`; helper renames and fakes in existing tests

## Acceptance Criteria

- [x] AC1 — `test_pub054_web_refuses_to_start_without_a_database`, `test_pub054_cli_refuses_to_start_without_a_database`, `test_pub054_cli_accepts_a_database_from_the_env_file`, `test_pub054_standalone_starts_without_a_database`
- [x] AC2 — `test_pub054_orchestrated_run_never_touches_the_state_file`, `test_pub054_orchestrated_run_without_a_store_sends_nothing`, `test_pub054_standalone_state_file_unchanged`
- [x] AC3 — `test_pub054_selection_skips_fully_published_images`
- [x] AC4 — `test_pub054_partly_published_image_is_still_selected`
- [x] AC5 — `test_pub054_nothing_left_outcome`, `test_pub054_cli_exit_code_when_nothing_is_left`
- [x] AC6 — `test_pub054_empty_folder_and_held_back_images_are_nothing_left`, `test_pub054_named_image_is_never_nothing_left`
- [x] AC7 (automatic archiving dropped) — `test_pub054_leftover_published_image_stays_in_the_folder`
- [x] AC8 — `test_pub054_selection_survives_store_query_failure`, `test_pub054_everything_published_at_the_claim_is_nothing_left`
- [x] AC9 — `test_pub054_state_file_read_once_and_written_once`
- [x] AC10 — checked in review
- [x] AC11 — `test_pub109_no_send_when_the_first_mark_fails[lease-reclaimed]`
- [x] AC12 — `test_pub054_publish_date_moves_only_with_a_new_post`
- [x] AC13 — #199 and #200 closed by the merge of #449

## Quality Gates

Format, lint and types clean. 4550 passed, 1 skipped; 89 browser tests passed; coverage 95%.

## Subagent Verdicts

- `code-reviewer`: PASS WITH NITS — all test gaps, the log field and the doc points were closed before the commit
- `security-auditor`: PASS

## Notes

- Standalone selection: an image listed in the state file only by content hash can no longer be picked again; images without a content hash follow the ranking instead of coming last.
- Follow-ups, both older than this item: a malformed database address can show part of its value in a start-up traceback; the state file is read and written on the event loop in standalone mode.
