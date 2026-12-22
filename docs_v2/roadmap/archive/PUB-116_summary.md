# PUB-116 — Validate AI Output and AI Settings: Implementation Summary

**Status:** Done — shipped in PR #421, deployed 2026-12-22
**Date:** 2026-12-22

## Files Changed
- `utils/caption_links.py` (new) — finds URLs, email addresses, bare domains and @mentions that are not in the tenant's configured text; `has_unlisted_link` checks the raw and the formatted caption.
- `services/ai.py` — per-platform validation in `generate_multi`; candidate fill per platform, preferring captions the rule gate passed; second vision pass only on `VisionReplyError`; usage read before parsing and attached to errors; limiter slot per caption attempt.
- `services/caption_judge.py` — usage attached to errors of unusable judge replies.
- `core/workflow.py` — platforms without a valid caption are reported `no valid caption`, marked failed and not archived; final check on the formatted text before sending; stored captions with an unlisted link are written again; the stored sidecar is kept when every caption is rejected.
- `core/exceptions.py` — `CaptionReplyError`.
- `config/loader.py` — `vision_fallback_enabled` validated by the config model; null and empty mean off.
- `web/service.py`, `web/templates/index.html`, `app.py` — failed caption calls metered; a platform without a caption is shown empty.
- Tests: `test_caption_output_checks.py` (new); older tests that expected a second vision pass after a failed request, or an error for a missing platform, updated to the new behavior.

## Acceptance Criteria
- [x] AC1 — `test_malformed_platform_caption_is_rejected_for_that_platform_only`, `test_single_platform_json_caption_must_be_text`
- [x] AC2 — `test_unlisted_links`, `test_platform_without_valid_caption_fails_alone`, `test_configured_link_is_published`, `test_operator_caption_with_a_link_is_published`, `test_link_created_by_formatting_is_not_published`
- [x] AC3 — `test_vision_fallback_enabled_reads_text_booleans`
- [x] AC4 — `test_request_errors_do_not_start_a_second_vision_pass`
- [x] AC5 — `test_unusable_caption_reply_carries_its_tokens`, `test_failed_caption_call_is_metered_by_the_workflow`, `test_unparsed_vision_reply_is_metered_across_a_transient_retry`, `test_unparsed_judge_reply_carries_its_tokens`
- [x] AC6 — `test_platform_without_valid_caption_fails_alone`, `test_every_platform_rejected_reports_each_failed`, `test_retry_after_a_rejected_caption_publishes_the_platform`
- [x] AC7 — `test_each_caption_attempt_takes_a_limiter_slot`

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit ✅ (baseline: one line shift)
- Tests: 3082 passed; e2e 31 passed
- Coverage: 95% overall; `caption_links.py` 100%, `ai.py` 97%, `workflow.py` 97%

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS — warnings fixed (sidecar kept when every caption is rejected, configured email addresses, candidate fill, null setting).
- `security-auditor`: BLOCKED → resolved (mention directly after punctuation; links created by formatting). Its example inputs were rerun against the fix.

## Notes
- No model prompt changed.
- No handoff document was written; test names come from the implementation.
- Remaining hardening is tracked separately.
