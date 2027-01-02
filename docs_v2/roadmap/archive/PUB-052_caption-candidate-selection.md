# PUB-052: Caption Candidate Selection and Model Trial

| Field | Value |
|-------|-------|
| **ID** | PUB-052 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Superseded |
| **Dependencies** | PUB-049 (Done), PUB-051 (Done) |

**Superseded (2026-12-05)** by shipped [PUB-102](PUB-102_rolling-caption-eval.md), [PUB-103](PUB-103_caption-judge.md), [PUB-105](PUB-105_best-of-n-captions.md) and the model work in [PUB-095](PUB-095_reasoning-model-requests.md). Not implemented as written; the text below is history. This item closes no issue.

| AC | What happened | Leftover |
|----|---------------|----------|
| AC1 | PUB-105 AC4 picks, among candidates that pass its rules, the lowest trigram-Jaccard similarity to history. It does not use TF-IDF distance or a tells score, and does not guarantee a clone is never chosen | none |
| AC2 | Replaced: PUB-105 makes three separate generations plus judge calls | none |
| AC3 | PUB-105 AC4: ties keep the earliest candidate; no seed | none |
| AC4 | PUB-105 AC5 logs `caption_candidates_selected` with counts and the chosen index, no per-candidate scores | dropped |
| AC5 | Not done: threshold, gate and regeneration loop are still in `services/ai.py` | [PUB-058](PUB-058_workflow-stages-and-layering.md) AC14 |
| AC6 | Web and CLI both use `window_size` text history and `angle_history_depth`. The depth of 30 was not adopted | dropped |
| AC7 | Replaced by PUB-102's rolling metrics; the TF-IDF comparison was not recorded | dropped |
| AC8 | A five-image model comparison was run on 2026-11-29 (PUB-095, #195 comment). The two 20-analysis snapshots and a recorded blind reading as specified: not recorded | owner closes #195 and #182 or not; production model variables are outstanding in PUB-095 |
| AC9 | #193 moves to PUB-058 AC13. #195 and #182 have no owning item: for the owner to close (model named; a monthly budget is not recorded) | owner |
| AC10 | Not done. The always-`None` `sd_caption` slot and `excluded_directives` move to PUB-058 AC15 (part of #280). The single overshoot helper (part of #281, which is already closed) has no owner: the condense-or-truncate block is still pasted three times and those copies log no `event` field | PUB-058 AC15; overshoot helper: PUB-127 |

## User Story

As a publisher operator curating content, I want the pipeline to generate a few candidate captions and keep the one least like what was posted recently and least like a machine, so that diversity is something the system does on every run rather than a gate that never fires.

## Problem

`services/ai.py` generates once via `_generate_once` (a closure inside `create_multi_caption_pair_from_analysis`, ~line 1800), scores each platform against history with trigram Jaccard via `_apply_similarity_gate` (~line 1828), and regenerates with a diversity clause if any score exceeds `CAPTION_SIMILARITY_THRESHOLD = 0.45` (line 121). PUB-049 establishes that the metric scores real clones at 0.04, so the gate fires only on near-verbatim reuse, which a 0.9-temperature model (PUB-051's setting) essentially never produces; the `caption_similarity` telemetry (~line 1890) reports comfortable diversity forever, and when the gate does fire the regeneration re-picks the content angle via `pick_content_angle` (PUB-051's replacement for the old `pick_structure_directive`). Both web (`web/service.py:954`) and cron (`core/workflow.py:609`) now use `angle_history_depth(window_size)` as their limit — but the text-based history window is still `window_size=3` (the default in `CaptionHistoryConfig`), not the 30 needed for selection. Separately, `caption_model` is gpt-4o-mini (`config/schema.py:85`), the cheapest 2024 model; the name validator now accepts any model (#81), so a trial is a config change, but done before the pipeline is repaired a better model would hide whether the pipeline improved.

## Desired Outcome

Every run requests three candidates and selects per platform by lowest tells score and largest TF-IDF-bigram distance from the last 30 captions, logging the scores and the winner. The trigram gate, its threshold and the regeneration loop are gone. Web and cron use the same history depth. After that lands, one alternative model is trialled on the same fixture and the owner reads both sets blind.

## Scope

**In scope:**
- `n=3` (or three temperatures if `n` is unsupported with JSON mode for the configured model; the PR states which)
- Selector using `utils/caption_metrics.py` with a fixed weighting; `caption_candidate_selected` log event with per-candidate scores
- Removal of the trigram gate, `CAPTION_SIMILARITY_THRESHOLD` and the regeneration loop; `caption_similarity` telemetry keeps its event name and reports the selector's scores
- History depth 30 for selection on both web and cron; openings-to-avoid from the last two
- Condense pass on the selected candidate only
- Model trial: two nightly runs (current model and the #182 model) on the same 20 analyses; blind reading by the owner; switch in the orchestrator payload if it wins

**In scope (absorbed 2026-09-27 from the DRY review, [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291)):** this item already rewrites the gate and the condense path, so it also removes their dead weight:
- Drop the always-`None` `sd_caption` element from `create_multi_caption_pair_from_analysis`'s return and from `_apply_similarity_gate`; every caller stops unpacking it (part of [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280))
- Delete `excluded_directives` (always returns `frozenset()`) and its `exclude` parameter (part of [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280))
- The overshoot block "condense if short, else `smart_truncate` and log", pasted into `generate`, `generate_with_sd` and `_parse_platform_captions`, becomes one `_fit_to_length(caption, spec)` that always logs `event="caption_truncated"` (part of [#281](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/281))

**Out of scope:**
- Prompt wording (PUB-051)
- Embedding-based similarity (a later item if TF-IDF proves insufficient)

## Acceptance Criteria

- AC1: Given a fake client returning three candidates of which one is a clone of history, when selection runs, then the clone is never chosen
- AC2: Given a run, when the fake client's calls are counted, then one caption request was made (not two) and the happy path does not exceed two OpenAI calls per image plus the optional condense
- AC3: Given a fixed seed, when selection runs twice on the same candidates, then the same winner is chosen
- AC4: Given selection completes, when logs are inspected, then `caption_candidate_selected` carries per-candidate scores and the winner's index
- AC5: Given the codebase, when it is searched, then `CAPTION_SIMILARITY_THRESHOLD` and the trigram regeneration loop no longer exist
- AC6: Given the real web service and the real orchestrator with a fake store, when each fetches history, then both fetch the same depth
- AC7: Given the PUB-049 harness, when the PR body is written, then TF-IDF cosine to history drops against the PUB-051 result and tells rate does not rise
- AC8: Given two nightly snapshots (current model, trial model), when the owner reads them blind, then the reading and the score tables are recorded on the trial issue and the decision is made from both
- AC9: Given this item ships, when its implementing PR merges, then #193 and #195 are closed by that PR (`Closes #193`, `Closes #195` in its body) with the evidence, and #182 is closed once the trial model and budget it asks for are recorded in this spec
- AC10: Given `src`, when it is searched, then `create_multi_caption_pair_from_analysis` returns no always-`None` element, `excluded_directives` does not exist, and exactly one function implements the overshoot condense-or-truncate step; every truncation it performs logs `event="caption_truncated"`. The implementing PR body says "Part of #280" and "Part of #281" (both are closed elsewhere).

## Implementation Notes

- Two sub-issues: #193 (selector) and #195 (model trial, owner-assigned, no code).
- Weighting suggestion: `score = tells_rate * 2 + cosine_to_history`; lowest wins. Make the weights settings so the harness can sweep them.
- Keep `trigram_jaccard` only if the metrics module still uses it; otherwise delete with its tests.

## Risks

- Three candidates triple caption-completion tokens; at gpt-4o-mini prices this is cents per run. The trial model may cost more; #182 sets the budget.
- Selecting for distance from history can drift toward oddness; the tells term and the owner's reading are the counterweight.

## Success Metrics

- Harness cosine-to-history below the PUB-051 result on every nightly run for two weeks.
- Owner's blind reading prefers the selected output.

## Related

- Tracker [#177](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/177); sub-issues [#193](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/193), [#195](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/195), [#182](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/182)
- [PUB-040: OpenAI Model Lifecycle Warnings](PUB-040_model-lifecycle-warnings.md) — the model config this trial uses
- Prior fixes #82 (similarity gate), #144 (telemetry gate)
- 2026-09-27 DRY review [#291](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/291): parts of [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280) and [#281](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/281) absorbed (Scope, AC10)

## Change Log

- 2026-09-27 — Post-PUB-051 refresh: updated Status to Not Started (both dependencies now Done), refreshed Problem section with post-PUB-051 function names (`pick_content_angle` replaces `pick_structure_directive`, `CONTENT_ANGLES` replaces `STRUCTURE_DIRECTIVES`), updated line references to match current `ai.py` layout, noted that both web and cron now use `angle_history_depth(window_size)` but text window is still 3.
- 2026-09-27 — Issue-closing contract: added an AC naming every GitHub issue this item closes (implementing PR carries `Closes #N`), so no issue is left stale.
- 2026-09-27 — Absorbed parts of #280 (always-`None` `sd_caption` slot, `excluded_directives`) and #281 (overshoot block pasted three times) from the DRY/over-engineering review (#291); added scope block and AC10. Handoff gets a matching note.
