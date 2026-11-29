# Implementation Handoff: PUB-094 — Break the Caption Closing Formula

**Hardened:** 2026-11-29
**Status:** Ready for implementation

## For Claude Code

### Test-first targets
| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_caption_metrics.py` | `test_closing_question_share_counts_trailing_questions` |
| AC2 | `publisher_v2/tests/test_caption_eval_script.py` | `test_offline_eval_reports_closing_question_share` |
| AC3 | `publisher_v2/tests/test_caption_closing_nudge.py` | `test_platform_block_asks_for_statement_after_three_questions` |
| AC4 | `publisher_v2/tests/test_caption_closing_nudge.py` | `test_platform_block_omits_closing_line_otherwise` |
| AC5 | `publisher_v2/tests/test_caption_closing_nudge.py` | `test_closing_line_uses_three_most_recent_captions` |
| AC6 | `publisher_v2/tests/test_caption_closing_nudge.py` | `test_caption_log_reports_closing_nudge_platforms` |
| AC7 | `publisher_v2/tests/test_caption_closing_nudge.py` | `test_prompt_unchanged_when_endings_already_vary` |
| AC8 | — (manual production check, no pytest) | — |
| AC9 | — (issue closing; no issue exists) | — |

`test_caption_closing_nudge.py` is a new file (no collision: checked 2026-11-29). AC1 and AC2 add
functions to existing files; do not overwrite them.

Spec-driven update to an existing test: `test_caption_eval_script.py` keeps a module-level
`MAX_METRICS` set that tests compare against the written thresholds. Add `closing_question_share` to
it. That reflects the new metric, not a weakened assertion.

### Contracts
- `utils/caption_metrics.ends_with_question(caption: str) -> bool` and
  `closing_question_share(captions: list[str]) -> float` (rules in the spec's Scope).
- `services/ai.needs_closing_nudge(spec: CaptionSpec, platform_history: list[str] | None) -> bool`:
  True only when `spec.closing == "any"`, `len(platform_history) >= 3`, and all of
  `platform_history[:3]` end with a question.
- Closing line text, exactly: `   Recent captions all ended with a question. End this one with a plain statement.`
  (three leading spaces, like the other block lines).
- `scripts/caption_eval.py`: `closing_question_share` in `MAX_METRICS` and in `score_snapshot`'s table.
  `caption_eval_thresholds.json` gains `{"closing_question_share": {"direction": "max", "value": 0.5}}`.
- Log: `log_json(logger, logging.INFO, "caption_closing_nudge", platforms=[...])` once per
  `create_multi_caption_pair_from_analysis` call, platforms sorted.

### Mock boundaries
| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI (caption call) | Fake generator / client double; no network | `publisher_v2/tests/caption_pipeline_fakes.py`, `_CannedGenerator` pattern in `test_caption_eval_script.py` |
| Logging | `caplog` at INFO, parse the JSON message | existing `log_json` tests (e.g. `test_ai_multi_caption.py`) |

No DB, storage or publisher mocks needed: `build_platform_block` is pure and history is passed in.

### Files likely touched
| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Metrics | `publisher_v2/src/publisher_v2/utils/caption_metrics.py` | — |
| Prompt | `publisher_v2/src/publisher_v2/services/ai.py` (`needs_closing_nudge`, `build_platform_block`, log in `create_multi_caption_pair_from_analysis`) | — |
| Harness | `scripts/caption_eval.py`, `publisher_v2/tests/fixtures/captions/caption_eval_thresholds.json` | — |
| Tests | `publisher_v2/tests/test_caption_metrics.py`, `publisher_v2/tests/test_caption_eval_script.py` | `publisher_v2/tests/test_caption_closing_nudge.py` |
| Docs | `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` | — |

### Non-negotiables for this item
- [ ] Preview mode: prompt rendering is pure; no new writes. The log event is the only output.
- [ ] Secrets: none involved; the log carries no caption text.
- [ ] Auth: N/A (no web route changes).
- [ ] Prompt stability: with mixed endings the platform block is unchanged (AC7). Don't touch
      `caption.rules`, platform styles, or the angle rotation.
- [ ] Coverage: ≥80% on affected modules, ≥85% overall.

### Claude Code command
```text
/implement docs_v2/roadmap/PUB-094_caption-closing-mix.md
```
