# PUB-079 — Dependabot Scope: Implementation Summary

**Status:** Done
**Date:** 2026-12-22

## Files Changed
- `.github/dependabot.yml` — `pip` entry removed; `uv` entry excludes `code_v1/**`
- `publisher_v2/tests/test_ci_security_gates.py` — see below

## Acceptance Criteria
- [x] AC1 — `test_dependabot_excludes_the_archived_v1_tree`, red before the change
- [x] AC2 — `test_dependabot_declares_no_pip_entry`; `test_dependabot_config_groups_weekly_pip_and_actions_updates` (PUB-055 AC5) is renamed `test_dependabot_config_groups_weekly_uv_and_actions_updates` and covers `uv` and `github-actions`
- [x] AC3 — quality gates pass
- [x] AC4 — no issue closed

## Notes
- The tests were shown to fail without the exclusion, with `code_v1/*` (top level only) and with `**` (hides the live manifests).
- `exclude-paths` is documented for version updates only. If a security update targets `code_v1/`, close it and dismiss the alert as not used.
- The forced Dependabot run in the PR checklist is checked after merge and recorded on the pull request.
