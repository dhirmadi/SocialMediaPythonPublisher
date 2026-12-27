# PUB-126 — A Test Suite That Cannot Pass Silently: Implementation Summary

**Status:** Done, merged in PR #440
**Date:** 2026-12-27

## Files Changed
- `publisher_v2/tests/conftest.py` — network guard, installed at import; checked after each test and at the end of the session
- `pyproject.toml`, `uv.lock` — warnings as errors with one exception, strict markers and config, 60 s timeout, branch coverage, `pytest-timeout`, `pytest>=9.0.0`
- `publisher_v2/tests/test_pub126_strictness.py` — new; proves the guard, the warning rule and the strict settings in nested runs
- `publisher_v2/tests/web/conftest.py` — `admin_client`, a second client that carries the admin cookie; 44 library tests use it
- `publisher_v2/tests/e2e/conftest.py` — overrides the deprecated `base_url` fixture of `pytest-playwright`
- The test files in the spec's table, and `test_cli_tenant_option.py` (`NullPool`)
- `AGENTS.md`, `.claude/rules/testing.md` — the new rules

## Acceptance Criteria
- [x] AC1 — the four `test_pub126_*` guard tests
- [x] AC2 — `test_implicit_dotenv_loading_is_disabled`
- [x] AC3 — each repaired assertion seen red under a mutation (table in the PR)
- [x] AC4 — `test_pub126_a_new_warning_fails_the_run`, `test_pub126_warning_exceptions_are_pinned`
- [x] AC5 — `test_branch_coverage_is_measured`
- [x] AC6 — no per-request cookies; the exception list is pinned
- [x] AC7 — 119 failures with `require_admin` neutered, before and after
- [x] AC8 — `test_web_random_image_emits_telemetry`
- [x] AC9 — `test_pub126_strict_settings_and_timeout_are_on`
- [x] AC10 — whole suite with `gc.collect()` after each test: nothing unclosed
- [x] AC11 — PR body states that no issue is closed

## Quality Gates
Format, lint and types clean; 4046 passed, 1 skipped (four random orders); e2e 41 passed; coverage 95% with branches.

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS; the warning (`strict_config` not pinned) and three nits fixed
- `security-auditor`: N/A, no product code

## Notes
- Known gaps of the guard: child processes, `gethostbyname_ex`, `gethostbyaddr`, and a run in which every test is skipped.
- `0.0.0.0` is refused as a connect target; binding to it works.
