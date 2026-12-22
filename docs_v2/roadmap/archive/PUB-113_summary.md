# PUB-113 — Secrets never reach logs: Implementation Summary

**Status:** Done — merged as PR #411 (`f67e2d0`), production v79
**Date:** 2026-12-21

## Files Changed
- `publisher_v2/src/publisher_v2/utils/logging.py` — `describe_exception`; `describe_error = describe_exception(root_cause(exc))` (output unchanged); own `render_traceback` (class-only lines, cause/context separators, `__suppress_context__`, cycle guard, ExceptionGroup members, no notes/SyntaxError text); `RedactingFormatter(inner, access=)` (shallow record copy, never touches `exc_text`, exception args one level deep described, chain str/repr removed from the message part when ≥4 chars, whole-line `sanitize`, fixed `log format error: <Class>` on failure, access mode cuts query from 5-tuple args); new linear patterns (key=value stems incl. `token`, `access_key(_id)`, `auth_pass`, existing markers kept; Authorization; URL userinfo; X-Amz Signature/Credential/Security-Token; Telegram pattern with digit lookbehind); `setup_logging` adopts uvicorn handlers idempotently, `captureWarnings`, `raiseExceptions=False`, sys/threading excepthooks (`uncaught_exception` CRITICAL), pinned third-party levels; `logging.lastResort` wrapped at import.
- `config/credentials.py`, `config/schema.py`, `config/orchestrator_models.py` — `hide_input_in_errors=True` on every model.
- `services/publishers/telegram.py`, `email.py` — failure log uses `describe_error`; `PublishResult.error` unchanged (D1).
- `services/publishers/_sanitize.py` — also applies `sanitize()`; docstring corrected.
- `app.py` — `workflow_complete` results carry `success` and `post_id` only.
- `tools/backfill_thumbnails.py` — `main` calls `setup_logging`.
- `scripts/vision_token_benchmark.py` — failure log uses `describe_error`.
- Tests: new `test_log_formatter.py`, `test_log_process_hooks.py`, `test_config_models_validation_errors.py`, `test_publisher_failure_log.py`, `test_cli_workflow_complete_log.py`; extended `test_failure_log_guard.py` (scanner: nested handler scopes, class bodies, traceback aliases, `scripts/`, exemption removed); `conftest.py` restores uvicorn/pinned loggers, hooks, `raiseExceptions`, warnings capture, `lastResort`; `test_caption_eval_script.py` precondition updated (AC29 reverses the echo it relied on).

## Acceptance Criteria
All handoff tests exist verbatim and pass: AC1–AC35 incl. AC12b, AC13b, AC14b, AC27b; regression pins AC38–AC44. AC36 (preview side-effect free) and AC37 (no issue closed; #319 related only) are review checks — AC36 confirmed by both reviewers, AC37 at PR time.

## Test Results
2843 passed, 2 skipped, 0 failed — seeds 387975231 (developer), 3792112624 and 987654 (code-reviewer), and `-p no:randomly`.

## Quality Gates
- Format: ✅  Lint: ✅  Type check: ✅ (74 files)
- Coverage: 94.93% overall; `utils/logging.py` 96%, `app.py` 91%, config 99–100%, publishers 94–96%, `_sanitize.py` 95%, `backfill_thumbnails.py` 93%.

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS (two rounds; 63 mutants, survivors only equivalent or listed below).
- `security-auditor`: APPROVE (round 1 APPROVE WITH CHANGES: quadratic Telegram pattern on unauthenticated access lines — fixed; real uvicorn run 120k-digit request 13.3 s → 6.5 ms; zero markers on any stream vs 3 on base).

## Linked Issues
- None closed. #319 (log retention) related only.

## Notes / deviations
- Import-time `setup_logging` in `web/app.py` replaced by wrapping `logging.lastResort` (pytest imports `web/app.py` during collection) — AC27b.
- Removal of exception text limited to the message part, ≥4 chars (AC14b), after the first implementation mangled timestamps.
- `pass` stem replaced by `auth_pass` (counters like `first_pass` were masked).
- Lookahead keeps earlier specific markers (`[TELEGRAM_TOKEN_REDACTED]`).
- Unpinned nits: mapping-args branch, `color_message` pop, `raiseExceptions=False`, `sanitize()` inside `sanitize_publisher_error`, guard top-level ClassDef scan.
- Remaining hardening is tracked separately.

## PR and deploy
- Merged as PR #411, merge commit `f67e2d0`, 2026-12-21.
- Staging v314 verified: access lines without query strings, no tracebacks or format errors.
- Promoted to production as v79, 2026-12-21.
