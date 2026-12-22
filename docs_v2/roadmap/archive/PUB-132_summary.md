# PUB-132 — Reject an Unusable Vision Reply: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-12-16

## Files Changed
- `publisher_v2/src/publisher_v2/core/exceptions.py` — `AIServiceError.usage` (class default `None`); new `VisionReplyError(AIServiceError)` with `category` and `usage`.
- `publisher_v2/src/publisher_v2/services/ai.py` — `_analyze_core` rejects refusal, `content_filter`, `length`, blank content and a reply without a description, with the category as the telemetry `error_type`; non-JSON keeps its one re-ask and now raises `VisionReplyError`; `description`/`mood` are null-safe; every error carries the usage of the calls it cost. `analyze()` adds the failed primary pass's usage to the fallback result, or to the fallback's error.
- `publisher_v2/src/publisher_v2/core/workflow.py` — meters a failed vision call's usage; continues without an analysis (warning `vision_unusable_reply_publish_continues`, `category=`) when the failure is a `VisionReplyError` and every publish target has an operator caption; new helper `_every_target_has_operator_caption`.
- `publisher_v2/src/publisher_v2/web/service.py` — meters a failed vision call's usage, then re-raises (generic 500, nothing written).
- `publisher_v2/tests/caption_pipeline_fakes.py` — `FakeCompletion` accepts `content=None`, `refusal`, `finish_reason` (default `"stop"`).
- `publisher_v2/tests/test_vision_unusable_reply.py` — AC1–AC14, AC24 (new).
- `publisher_v2/tests/test_workflow_vision_unusable_reply.py` — AC17–AC21, AC23 (new).
- `publisher_v2/tests/web/test_web_analyze_unusable_reply.py` — AC15–AC16 (new).
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md`, `docs_v2/02_Specifications/SPECIFICATION.md` — one sentence each: a length-truncated or otherwise unusable reply goes straight to the fallback pass.

## Acceptance Criteria
- [x] AC1 — refusal (`test_refusal_raises_refusal_category_after_one_call`)
- [x] AC2 — content filter (`test_content_filter_raises_after_one_call`)
- [x] AC3 — length, any content (`test_length_finish_raises_length_whatever_the_content`)
- [x] AC4 — blank content (`test_blank_content_raises_empty_reply`)
- [x] AC5 — no description (`test_reply_without_description_raises_empty_description`)
- [x] AC6 — non-JSON twice (`test_non_json_twice_raises_json_decode_error_after_two_calls`)
- [x] AC7 — null mood (`test_null_mood_becomes_empty_string_not_none_text`)
- [x] AC8 — no model text in errors or logs (`test_refusal_text_never_reaches_error_or_logs`)
- [x] AC9 — category as `error_type` (`test_vision_analysis_event_logs_category_as_error_type`)
- [x] AC10 — old reply shape still parses (`test_reply_without_refusal_or_finish_reason_attributes_still_parses`)
- [x] AC11 — fallback success adds primary usage (`test_fallback_success_adds_refused_primary_usage`)
- [x] AC12 — both refused, combined usage (`test_both_passes_refused_error_carries_combined_usage`)
- [x] AC13 — fallback disabled (`test_fallback_disabled_error_carries_primary_usage`)
- [x] AC14 — fallback plain error keeps primary usage (`test_fallback_plain_error_keeps_primary_usage`)
- [x] AC15 — web Analyze 500, writes nothing (`test_analyze_refused_returns_500_and_writes_nothing`)
- [x] AC16 — web Analyze meters (`test_analyze_refused_meters_failed_vision_usage`)
- [x] AC17 — publish fails and meters (`test_publish_without_overrides_fails_and_meters_usage`)
- [x] AC18 — every caption supplied continues (`test_publish_with_every_caption_supplied_continues_without_analysis`)
- [x] AC19 — partial overrides fail (`test_publish_with_partial_overrides_fails`)
- [x] AC20 — transient failure still fails (`test_transient_vision_failure_with_every_caption_still_fails`)
- [x] AC21 — preview raises, no side effects (`test_preview_with_refused_vision_raises_without_side_effects`)
- [ ] AC22 — `Closes #388` in the PR body (checked at PR time)
- [x] AC23 — preview / dry-publish continue path has no side effects (`test_preview_and_dry_publish_with_every_caption_have_no_side_effects`)
- [x] AC24 — analysis build error carries usage (`test_analysis_build_error_still_carries_usage`)

## Test Results
- Red phase: 41 failed, 3 passed (AC10, AC20, AC9[json_decode_error] pin unchanged behaviour). Re-confirmed by `code-reviewer` against `HEAD` source.
- Final: 2373 passed, 2 skipped, 29 deselected (random seeds 2307333235 and 1581004071). Baseline before this item: 2326 passed.

## Quality Gates
- Format: ✅ (281 files already formatted)
- Lint: ✅
- Type check: ✅ (65 source files)
- Tests: 2373 passed, 0 failed
- Coverage: 94% overall; `exceptions.py` 100%, `services/ai.py` 97%, `core/workflow.py` 96%, `web/service.py` 86%. The only new uncovered line is the empty-targets early return in `_every_target_has_operator_caption` (defensive: vision does not run without targets).

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS — 16 source mutations run; 14 caught, the 2 survivors fixed (AC24 test, unreachable branch removed). AC19 tightened, plan paths completed.
- `security-auditor`: PASS WITH NITS — no model output in errors, logs or responses; route auth unchanged; preview safe. Nits fixed: AC23 test, empty-targets consistency.

## Linked Issues
- #388 — closed by this PR (`Closes #388` in the PR body).

## Notes
- AC18 goes beyond #388 (which asked publish to fail): owner decision 2026-12-16 to keep operator-captioned publishes working when the model refuses.
- Partial `caption_overrides` plus a non-blank `caption_override` counts as covered. The web route rejects partial per-platform overrides (`CaptionCoverageError`) and the CLI passes none, so the case cannot occur today.
- Not changed (existing): a transient error during the non-JSON re-ask makes tenacity re-run `_analyze_core`, losing the first attempt's usage (under-count, never double). Also the generic `OpenAI analysis failed: {exc}` message logs SDK error text. Both are candidates for PUB-131's refactor of `_analyze_core`.
- Merge conflict expected with PUB-131 (`../SMPP-pub-131`, refactors `_analyze_core` and hooks the same `analyze` call sites) and with uncommitted PUB-081 work (`../SMPP-pub081`, same region of `workflow.py`).
