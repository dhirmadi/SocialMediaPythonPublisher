# PUB-094 — Break the Caption Closing Formula: Implementation Summary

**Status:** Done (archived 2026-11-29)
**Date:** 2026-11-29

## Files Changed
- `publisher_v2/src/publisher_v2/utils/caption_metrics.py`: `ends_with_question` and `closing_question_share`.
- `publisher_v2/src/publisher_v2/services/ai.py`: `CLOSING_NUDGE_LINE`, pure `needs_closing_nudge(spec, platform_history)`,
  the line in `build_platform_block` (directly after `Angle:`, before `Recent openings to avoid:`), and one
  `caption_closing_nudge` INFO event per `create_multi_caption_pair_from_analysis` call, outside the similarity-gate retry.
- `scripts/caption_eval.py`: `closing_question_share` in `MAX_METRICS` and the score table.
- `publisher_v2/tests/fixtures/captions/caption_eval_thresholds.json`: `closing_question_share` bar, max 0.50.
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md`: closing-line rule, log event, metric, `window_size < 3` caveat.
- `publisher_v2/tests/test_caption_closing_nudge.py` (new): AC3–AC7.
- `publisher_v2/tests/test_caption_metrics.py`: AC1 test appended.
- `publisher_v2/tests/test_caption_eval_script.py`: AC2 test appended; `MAX_METRICS` gains `closing_question_share` (spec-driven).
- Spec hardened, handoff and plan added: `PUB-094_caption-closing-mix.md`, `PUB-094_handoff.md`, `PUB-094_plan.yaml`.

## Acceptance Criteria
- [x] AC1 — question-ending metric and helper (test: `test_closing_question_share_counts_trailing_questions`)
- [x] AC2 — harness reports it as a max metric, bar 0.50, fails above (test: `test_offline_eval_reports_closing_question_share`)
- [x] AC3 — line added after three questions, at the pinned position (test: `test_platform_block_asks_for_statement_after_three_questions`)
- [x] AC4 — no line with short history, mixed endings, or a mandated closing (test: `test_platform_block_omits_closing_line_otherwise`)
- [x] AC5 — only the three newest captions count (test: `test_closing_line_uses_three_most_recent_captions`)
- [x] AC6 — one `caption_closing_nudge` event per call, sorted platforms, no caption text, not repeated on retry (test: `test_caption_log_reports_closing_nudge_platforms`)
- [x] AC7 — block unchanged when endings already vary (test: `test_prompt_unchanged_when_endings_already_vary`; passes before and after by design)
- [ ] AC8 — deferred (owner observation after the `role_prompt` edit) — manual: after deploy and the operator's `role_prompt` edit, report question share on the next 20 posts per platform
- [x] AC9 — no GitHub issue exists; nothing to close

## Test Results
- Full suite: 2153 passed, 2 skipped, 29 deselected, 0 failed (seeds 1577689168 and 554627933).
- `scripts/caption_eval.py --offline`: exit 0; `closing_question_share` 0.1000 against bar 0.5000.

## Quality Gates
- Format: ✅ (`ruff format --check .`, 260 files)
- Lint: ✅
- Type check: ✅ (63 files)
- Tests: 2153 passed, 0 failed
- Coverage: 93.96% overall; `services/ai.py` 96%, `utils/caption_metrics.py` 94%

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS. Two doc-wording nits fixed afterwards in `AI_PROMPTS_AND_MODELS.md`; the
  third (status) is updated at archive. Mutation check: 6 of 6 mutants caught.
- `security-auditor`: N/A. No web, auth, secret or config-loading change; the log carries no caption text.

## Linked Issues
- None. No GitHub issue tracks this item.

## Notes
- The spec was hardened in this pass with an adversarial review skipped (effort S, no security or preview surface). The code review served as the independent read.
- Harness history fixtures (`email`, `instagram`, `telegram`, 30 captions each) contain no caption ending with a question, so nightly harness runs never render the closing line. The prompt path is covered by the unit tests, not the harness.
- Generators without `generate_multi` (test doubles only; both production generators define it) take a fallback that builds no platform blocks, so it logs no `caption_closing_nudge` event. The docs say "on the multi-platform path".
- Still to do outside this repo (spec Scope): the operator edits the tenant `role_prompt` in the orchestrator, replacing "End with an open question that invites conversation." The code line is a guard, and that tenant order can still win until it's changed.
- Superseded draft: a near-identical PUB-093 draft from the FetLife gallery analysis was dropped in favour of this item; its engagement evidence was folded into the Problem section.
