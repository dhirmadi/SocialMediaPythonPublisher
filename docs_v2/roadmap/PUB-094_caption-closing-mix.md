# PUB-094: Break the Caption Closing Formula

| Field | Value |
|-------|-------|
| **ID** | PUB-094 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | PUB-049 (Done), PUB-051 (Done) |

## User Story

As the owner posting to my Telegram channel and FetLife, I want my captions to end in different
ways, so that followers stop reading the same "What do you think…?" shape under every photo.

## Problem

Measured on production on 2026-11-29 (tenant `fetlife`, 47 posts from 2026-09-29 to 2026-11-29, each
sent to Telegram and to the FetLife email, so 94 rows in `pv2_caption_history`):

| | Telegram | FetLife email |
|---|---|---|
| Ends with a question | **47 / 47** | 42 / 47 |
| Addresses "you" | 45 / 47 | 39 / 47 |
| Published unchanged from the AI draft (sidecar `caption_generated` vs `caption_submitted`) | 47 / 47 | 44 / 47 |

The owner publishes the drafts as written, so the shape the model produces is the shape followers see.

**Root cause: the instructions contradict each other, and the most specific one wins.**

| Source | What it says about the ending |
|---|---|
| Shared `caption.rules` (`config/static/ai_prompts.yaml:63-64`), always appended | "Vary the ending: a plain statement, a direct question to the reader, or a short instruction." |
| Tenant `system_prompt` (orchestrator) | "About a third should end with a question or a direct instruction to the viewer." |
| Tenant `role_prompt` (orchestrator) | "End with an open question that invites conversation." |
| Tenant `voice_profile` (20 hand-written examples, sampled 4–6 per image) | 0 of 20 end with a question; 0 contain one. |

The `role_prompt` is a direct order sitting next to the task, so the model follows it every time.

**Nothing catches it:**
- The eval harness (PUB-049) has no closing metric. It also renders the default persona, not the
  tenant's prompts, so it would not see this tenant's order anyway.
- History reaches the next prompt only as "Recent openings to avoid" (`services/ai.py:926-931`).
  Endings are never looked at. PUB-051 removed an earlier closing-pattern line because it pushed plain
  sentences toward questions (comment at `services/ai.py:927-928`).

## Desired Outcome

No platform's recent captions all end the same way. When the last three published captions on a
platform all ended with a question, the next prompt asks for a plain statement instead, whatever the
tenant prompts say. The eval reports the share of captions ending with a question, so a prompt change
that brings the formula back fails the harness.

## Scope

**In scope:**
- `closing_question_share(captions)` in `utils/caption_metrics.py`: the fraction of captions whose last
  sentence ends with `?`, after stripping trailing whitespace, emoji and hashtags.
- The caption eval (`scripts/caption_eval.py`) scores it as a "max" metric with a fixed bar of 0.50 in
  `caption_eval_thresholds.json`. A later `--generate-thresholds` run recomputes it like the other
  bars.
- A history-driven closing line in `build_platform_block` (`services/ai.py`). It is added when the
  platform has a free closing (`spec.closing == "any"`), at least 3 captions of history were passed in,
  and the 3 most recent all end with a question. The line is
  `   Recent captions all ended with a question. End this one with a plain statement.`
  It fires on the web path and the scheduled path alike, since both build prompts there.
- A structured log field on the existing caption log saying whether the closing line was added, so
  production can count it.
- An operator step outside this repo: edit the tenant's `role_prompt` in the orchestrator's instance
  AI settings, replacing "End with an open question that invites conversation." with, for example,
  "Vary the ending: usually a plain statement; sometimes a question or a short instruction."

**Out of scope:**
- Generating several candidates and picking one (PUB-052).
- Making the harness render tenant prompts or voice examples (PUB-064 covers voice examples).
- Classifying instructions or other ending types. Only questions are counted, because that is the
  measured problem.
- Engagement data, learning from edits, fine-tuning.
- Changing the shared `caption.rules` text or the platform styles.

## Acceptance Criteria

- **AC1 (metric):** Given captions ending with `"…tonight?"`, `"…tonight? 🔥"`, `"…tonight? #rope"`,
  `"…tonight."` and `"Tell me where."`, then `closing_question_share` returns 0.6. Given an empty list, it
  returns 0.0. (`test_closing_question_share_counts_trailing_questions`)
- **AC2 (harness):** Given the offline harness scores the committed snapshot, then the report includes
  `closing_question_share` as a "max" metric checked against the bar in
  `caption_eval_thresholds.json` (0.50), and a snapshot above the bar fails the gate the same way the
  other max metrics do. (`test_offline_eval_reports_closing_question_share`)
- **AC3 (closing line added):** Given a platform with `closing == "any"` and history whose 3 most
  recent captions all end with a question, when `build_platform_block` renders it, then the block
  contains the closing line exactly once, after the `Angle:` line.
  (`test_platform_block_asks_for_statement_after_three_questions`)
- **AC4 (closing line not added):** Given fewer than 3 history captions, or 3 where at least one does
  not end with a question, or a platform with `closing` set to `"question"` or `"statement"`, then
  the block has no closing line. (`test_platform_block_omits_closing_line_otherwise`)
- **AC5 (only recent history counts):** Given 6 history captions where the 3 newest end with a
  question and older ones do not, then the line is added. Given the 3 newest include a statement, then
  it is not. (`test_closing_line_uses_three_most_recent_captions`)
- **AC6 (observability):** Given a multi-platform caption call, then the caption generation log
  carries `closing_nudge` with the platforms that got the line (an empty list when none did), and no
  caption text. (`test_caption_log_reports_closing_nudge_platforms`)
- **AC7 (no other prompt change):** Given history with mixed endings, then the rendered prompt is
  byte-identical to today's. (`test_prompt_unchanged_when_endings_already_vary`)
- **AC8 (production, manual):** Given this is deployed and the operator has edited the tenant
  `role_prompt`, when the next 20 posts have gone out, then the share of captions ending with a
  question is reported per platform from `pv2_caption_history`, beside the 47/47 and 42/47 baseline,
  together with the openers/closers score on the same 20.
- **AC9 (issue closing):** No GitHub issue is open for this work. If one is filed before the
  implementing PR merges, that PR closes it with `Closes #N`.

## Implementation Notes

- `build_platform_block` already receives `platform_history` (cut to `window_size`, default 3) and
  uses it for `recent_openings`. Reuse the same list; do not fetch more history.
- Put the question test in one helper in `utils/caption_metrics.py` and use it from both the metric and
  the prompt builder, so the two never disagree about what a question ending is. Reuse the existing
  emoji/hashtag stripping (`strip_emoji_and_hashtags` in `utils/captions.py`).
- The similarity-gate retry and the condense pass rebuild prompts from the same specs, so they keep the
  line. Do not add it twice.
- The harness's fixture history (`tests/fixtures/captions/history/*.json`) decides whether the line
  appears in nightly runs. Check its endings and record in the summary whether any fixture triggers it.
- `history_angles` in the nightly run is unaffected.

## Risks

- **The role prompt can still win.** A tenant order to always end with a question sits beside the new
  line. The line is concrete and comes later in the prompt, but the model may still follow the tenant.
  The operator edit is the main fix; the line is the guard. AC8 shows which held.
- **Flip-flopping.** After three questions the line asks for a statement, and the next caption may go
  back to questions. That gives at most three questions in a row, which is the goal. It is not a quota.
- **PUB-051 history.** An earlier closing-pattern line pushed plain sentences toward questions. This
  line names the shape to write (a plain statement), not a pattern to avoid, and only appears after
  three questions in a row.
- **Email subject line.** The FetLife email is one line of 30–35 words. A statement there may read less
  like an invitation to open. AC8 reports email separately so the owner can judge.

## Success Metrics

| Metric | Baseline (2026-11-29) | Target (next 20 posts) |
|---|---|---|
| Telegram captions ending with a question | 47 / 47 | ≤ 10 / 20 |
| Email captions ending with a question | 42 / 47 | ≤ 10 / 20 |
| Telegram openers/closers score, last 20 | 0.200 | not above 0.33 |
| Harness `closing_question_share` (snapshot) | not measured | ≤ 0.50 |

## Related

- PUB-049: caption eval harness (gets the new metric).
- PUB-051 / #138: removed the old closing-pattern line; rules say "Vary the ending".
- PUB-052: candidate selection (could later also pick on ending; not here).
- PUB-064: harness voice path (also a harness blind spot; not here).
- Orchestrator: instance AI settings form edits `role_prompt`
  (`platform-orchestrator/docs/03_Epics/007_UserFriendlyInstanceConfigUI/04_AIConfigForm`).
- No issue is closed by this item.

---

2026-11-29 — Proposed from the caption review: production data showed 47/47 Telegram captions
ending with a question; root cause traced to the tenant `role_prompt`.
