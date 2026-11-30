# PUB-096 — Let the Caption Prompt Carry the Whole Photo and the Whole Persona: Implementation Summary

**Status:** Implementation Complete
**Date:** 2026-11-30

## Files Changed

- `publisher_v2/src/publisher_v2/services/ai.py` — `ANALYSIS_PROSE_MAX_CHARS` 260 → 600; `_analysis_prose`
  candidate order puts `description` and `Pose:` ahead of the third sensory detail; new public
  `cut_at_boundary(text, max_len)`; new `PERSONA_SANITIZE_MAX_CHARS = 20_000`; `owner_persona_text` pre-caps,
  sanitizes with `max_len=sys.maxsize`, then cuts at a sentence or word boundary within 600.
- `publisher_v2/src/publisher_v2/config/static/ai_prompts.yaml` — `caption.rules`: "happening" not
  "happened", "one idea each" dropped, ending leans to plain statements, new precedence sentence
  ("Where the persona above or the request sets a sentence count or an ending mix, follow it.");
  `caption.system`: "what happens in the room".
- `publisher_v2/tests/test_ai_caption_prompt_limits.py` — new; AC1–AC9.
- `publisher_v2/tests/test_ai_prompt_payload.py` — three budget tests re-bounded (two renamed) for AC11.
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` — `Photo:` cap, measured prompt sizes, persona cut, rules
  precedence.
- `docs_v2/roadmap/README.md`, `PUB-096_caption-prompt-limits.md` — status In Progress; `PUB-096_plan.yaml`.

## Acceptance Criteria

- [x] AC1 — description and pose reach the prose, before the third sensory detail; exact 579 characters
  (test: `test_analysis_prose_includes_description_and_pose`)
- [x] AC2 — PUB-051 fixture now carries its description (test: `test_pub051_fixture_prose_carries_description`)
- [x] AC3 — overflow skips whole candidates; later ones still fit (test:
  `test_analysis_prose_skips_whole_candidates_at_the_cap`)
- [x] AC4 — persona ends on a whole sentence; 50,000-character persona bounded (test:
  `test_owner_persona_cut_ends_on_a_whole_sentence`)
- [x] AC5 — word-boundary and hard-cut fallbacks (test: `test_owner_persona_cut_falls_back_to_a_word_boundary`)
- [x] AC6 — short persona unchanged; redaction kept, including growth past 600 after redaction (test:
  `test_owner_persona_short_or_redacted_is_preserved`)
- [x] AC7 — `cut_at_boundary` table, 8 cases (test: `test_cut_at_boundary_cases`)
- [x] AC8 — no "happened" in `caption.rules` or the default system prompt (test:
  `test_caption_rules_do_not_mix_tenses`)
- [x] AC9 — ending and sentence-count wording pinned (test:
  `test_caption_rules_defer_sentence_count_and_ending_mix_to_role`)
- [x] AC10 — rules still appended once (existing tests: `test_a_tenant_persona_still_carries_the_banned_list`,
  `test_the_default_persona_carries_them_once`)
- [x] AC11 — budget bounds 600 / 600 / 700 (tests:
  `test_user_message_under_600_tokens_with_history_and_six_examples`,
  `test_ac3_holds_with_pub050_sampled_voice_examples`, `test_heavy_tenant_user_message_stays_under_700_tokens`)
- [x] AC12 — no rendered-prompt snapshot exists; noted in the PR body
- [x] AC13 — no new log event, setting, stored value or code path (confirmed by both reviewers)
- [x] AC14 — `Closes #361` in the PR body

## Test Results

Full suite, random order (seed 379204599): 2195 passed, 2 skipped, 29 deselected, 0 failed.

## Quality Gates

- Format: ✅ (262 files already formatted)
- Lint: ✅
- Type check: ✅ (63 source files, no issues)
- Tests: 2195 passed, 0 failed
- Coverage: 93.98% overall; `services/ai.py` 96%

## Subagent Verdicts

- `code-reviewer`: PASS WITH NITS — gates green, every handoff test name present verbatim, YAML diff
  limited to the named sentences. Nits: the word fallback searches for `" "` only (correct for sanitized
  input, allowed by the spec's notes); the `sanitized is None` branch is untested (unreachable in
  practice); one docs line reflowed (fixed).
- `security-auditor`: PASS WITH NITS — redaction runs over the whole persona before the cut; a prefix of
  marker-free text cannot hold a marker (fuzzed 20k strings); redaction loop ends in at most 2 passes.
  Nits: whitespace collapsing runs before the 20,000 pre-cap (linear, follows the spec order); a hard cut
  can leave a harmless `[redac` fragment.

## Linked Issues

- #361 — closed by this PR (`Closes #361` in the PR body)

## Notes

- Red-phase correction: `test_caption_rules_do_not_mix_tenses` first asserted `rules in system_prompt`.
  `caption.rules` is a folded YAML scalar, so it loads with a trailing newline, while `AIService` appends
  it stripped (#138). The test now asserts `rules.strip() in system_prompt`; the code reviewer judged the
  fix legitimate. No other test was changed after the red phase.
- The 20,000-character pre-cap has no observable test beyond "a 50,000-character persona returns ≤ 600
  characters", which the spec acknowledges.
- Success Metrics (tense, sentence count, "I checked") are production observations for the operator: 5
  live caption-harness runs of main vs this branch on the same images.
