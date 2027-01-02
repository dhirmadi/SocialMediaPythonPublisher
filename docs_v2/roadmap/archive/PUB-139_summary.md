# PUB-139 — The judge names the broken rule: Implementation Summary

**Status:** PR #458 merged (`e94cb80`), production v101
**Date:** 2027-01-02

## Files Changed
- `publisher_v2/src/publisher_v2/services/caption_judge.py` — the reply gets a `rule` from a fixed list; anything else becomes `unknown`
- `publisher_v2/src/publisher_v2/services/ai.py` — `rejected_rules` in `caption_candidates_selected`; the `on_broken_rules` callback
- `publisher_v2/src/publisher_v2/core/ai_stage.py`, `web/service.py`, `web/models.py` — `broken_rules` in the analyze answer
- `publisher_v2/src/publisher_v2/web/templates/index.html` — the note in the activity line
- Tests: `test_caption_judge.py`, `test_caption_candidates.py`, `web/test_web_analyze_characterization.py`, `e2e/test_pub139_broken_rules_note.py`

## Acceptance Criteria
- AC1 to AC4: met, each with tests
- AC5: met. Old and new judge on 48 owner-scored captions, three runs each:

| | Old judge | New judge |
|---|---|---|
| Rank agreement with the owner | 0.06 to 0.17 | 0.19 to 0.26 |
| Captions scored 1 | 11 to 12 | 13 to 14 |
| Mean score | 3.29 to 3.40 | 3.19 to 3.44 |

## Quality Gates
- Format, lint, type check: clean
- Tests: 4704 passed; 126 browser tests passed
- Coverage: 95% overall

## Subagent Verdicts
- `code-reviewer`: PASS WITH NITS; the nits are fixed

## Linked Issues
None.

## Notes
- Agreement is weak for both versions, far below the 0.6 set as the bar for trusting the scores, so the judge keeps rejecting only and never ranks.
- Staging, one photo: all three drafts were rejected, the log named a rule for each, and the page showed the rule of the kept caption.
