# PUB-123 — JSON Log Lines and One ID per Request: Implementation Summary

**Status:** Done — shipped in PR #423, deployed 2026-12-22
**Date:** 2026-12-22

## Files Changed
- `utils/logging.py` — JSON formatter, field redaction before serialisation, request ID variable, `mask_email`, `mask_emails`; `log_json` accepts any value.
- `web/middleware_request_log.py` (new) — request ID, `X-Correlation-ID`, one `http_request` line per request.
- `web/app.py`, `web/routers/auth.py` — traceback on unexpected errors; masked login email.
- `core/workflow.py`, `config/source.py` — use the current request ID.
- `services/catalog_sync.py`, `services/usage_meter.py` — background tasks start without a request ID.
- `config/loader.py`, `config/static_loader.py`, `utils/state.py` — calls converted to `log_json`.
- `pyproject.toml`, `uv.lock` — `fastapi>=0.165.0` (no version change).
- Tests: `test_json_log_lines.py`, `web/test_request_log.py`, `config/test_orchestrator_request_id.py`, helper `json_lines.py`; assertions on the text layout updated.

## Acceptance Criteria
- [x] AC1 — `test_every_line_is_one_json_object`, `test_format_failure_line_is_json`
- [x] AC2 — `test_log_json_fields_are_top_level`, `test_owned_keys_are_not_overwritten`
- [x] AC3 — `test_values_with_quotes_are_masked_and_line_parses`, `test_values_with_inner_whitespace_are_masked`, `test_sensitive_keys_are_masked_at_any_depth`
- [x] AC4 — `test_publish_lines_share_the_returned_id`, `test_simultaneous_requests_keep_their_own_id`, `test_incoming_request_id_reaches_the_orchestrator`
- [x] AC5 — `test_cli_run_uses_one_generated_id`, `test_catalog_sync_does_not_carry_the_request_id`, `test_meter_tasks_do_not_carry_the_request_id`
- [x] AC6 — `test_one_request_line_per_request`, `test_request_line_holds_no_path_query_or_address`, `test_uvicorn_access_line_is_not_written`
- [x] AC7 — `test_mapped_500_line_has_a_traceback`, `test_unhandled_error_writes_one_traceback_line_with_the_id`, `test_callback_exception_line_has_a_traceback`
- [x] AC8 — `test_former_extra_fields_are_written`
- [x] AC9 — `test_login_events_mask_the_email`, `test_mask_email`
- [x] AC10 — `test_no_fstring_or_extra_in_logger_calls`
- [x] AC11 — no issue closed

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit ✅ (baseline line shifts only)
- Tests: 3488 passed, 2 skipped; e2e 31 passed. Coverage: 96% overall

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS; its warnings were fixed.
- `security-auditor`: PASS, also after the fixes.

## Notes
- Staging check: 86 requests, every line valid JSON, one request line each, IDs match the orchestrator's.
- Remaining work is tracked separately.
