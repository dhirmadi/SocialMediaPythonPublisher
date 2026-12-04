# PUB-105: Write Several Caption Drafts and Keep One That Breaks No Rule

| Field | Value |
|-------|-------|
| **ID** | PUB-105 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Shipped date** | 2026-12-04 |
| **Issue** | none filed: step 5 of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-103 (Done), PUB-104 (Done, v62–v63) |

**Verified:** PR [#379](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/379), merge commit `b9161c9`, deployed as v64. No migrations. PR record: 2312 passed in random order, ruff format/check and mypy clean; CI green; all 16 Test-first target names present verbatim; two review rounds plus a mutation check. No issue to close (none filed).

## User Story

As the owner, I want the system to write a few drafts per photo and drop the ones that break my
persona rules, so that a rule-breaking caption rarely reaches me.

## Problem

One caption call per photo means one draft. When it breaks a persona rule (it asks the viewer
something, invents a sound, has the photographer handle the model), the owner has to regenerate or
rewrite it. PUB-103's judge recognises rule breaks: on the old-persona captions, which nearly all
break a rule, it failed 29 of 29. It does not yet rank quality the way the owner does (held-out
Spearman 0.35, and 0.08 on a set the owner scored almost all 5), so it may reject but must not
choose.

## Desired Outcome

With `caption_candidates` set above 1, `AIService` writes that many drafts, rejects drafts with a
rule break, and keeps the surviving draft least similar to recent captions. With 1, behaviour is
exactly as today.

## Scope

**In:**
- `service_limits.ai.caption_candidates` (static, default 1; set to 3 in the shipped YAML).
- Candidate generation, the rule gate and the selection inside
  `AIService.create_multi_caption_pair_from_analysis`.

**Out:**
- Ranking by the judge's 1–5 quality score (not calibrated).
- A per-tenant setting (the orchestrator would not project it; one tenant today).
- Judging against the photo (the gate checks rules, which are textual; no image tokens).
- UI showing rejected drafts.

## Acceptance Criteria

- **AC1** `AIServiceLimits` has `caption_candidates: int` (default 1, at least 1, at most 5);
  `service_limits.yaml` sets it to 3. `AIService.__init__` accepts an optional `judge` (an object
  with `CaptionJudge.score`'s signature). When it is None and `caption_candidates > 1`, `AIService`
  builds `CaptionJudge(analyzer.client, analyzer.model)` on first use (imported lazily: the judge
  module imports `services.ai`). With `caption_candidates == 1` nothing changes: one generation, the
  existing #82 similarity gate, no judge call, the same return value.
- **AC2** With `caption_candidates = n > 1`, `create_multi_caption_pair_from_analysis` produces n
  candidates. Each candidate is today's single path: one generation under the same angles, then the
  #82 similarity gate. The n candidates run concurrently (`asyncio.gather`), each OpenAI call still
  inside the shared rate limiter. A candidate whose generation raises is dropped; if all n raise, the
  exception of the lowest-index candidate propagates as today. The return value keeps its shape: the chosen candidate's
  captions, `None`, every candidate's usages, and the angles.
- **AC3** The rule gate rejects a candidate when any platform's caption is empty, matches
  `caption_metrics.VIEWER_FANTASY_RE`, or the judge scores it 1. The judge is called once per
  non-empty platform caption that passed the regex (a candidate's other platforms are still judged
  when one fails the regex, so rejections can be counted per platform), with the generator's final
  `system_prompt` (persona plus the appended static rules) as `persona`
  and the call's `voice_examples`, and no image. Judge calls go through the rate limiter. A judge
  call that raises counts as a pass for that caption (a judge failure never blocks a caption) and is
  logged as `caption_candidate_judge_failed` with the error type only.
- **AC4** Selection: among candidates that pass, keep the one with the lowest similarity, defined
  as the mean over platforms of the highest `trigram_jaccard` between its caption and that
  platform's history (0 with no history); ties keep the earliest candidate. If none pass, keep the
  one with the fewest rejected platforms, then the lowest similarity, then the earliest. The judge's
  score never orders passing candidates.
- **AC5** With n > 1, one `caption_candidates_selected` log line per call with `candidates`,
  `generated`, `passed`, `chosen`, and the per-platform-caption counts `rejected_regex` (empty or
  regex), `rejected_judge` (scored 1) and `judge_failed` (judge raised); counts and an index only.
  With n == 1 the line is not logged.
  No caption, persona or reason text is logged.
- **AC7** (review finding: web Analyze must finish inside Heroku's 30 s request limit) The static
  `service_limits.ai.rate_per_minute` default rises from 20 to 120. `AsyncRateLimiter` spaces call
  starts by `60 / rate` seconds behind a lock, so at 20 the 3 generations and 6 judge calls of one
  Analyze waited about 27 s in the limiter alone. Measured on production on 2026-12-04, unthrottled:
  vision 6.5–8 s, three parallel generations 1.8–3 s, six parallel judge calls 2.3–2.9 s. At 120 the
  limiter adds about 5 s, so Analyze takes about 16 s. `AI_RATE_PER_MINUTE` still overrides it.
- **AC8** (review findings) A candidate whose generation raises logs `caption_candidate_failed` with
  `index` and `error_type` only. Building the default judge is part of judging: if it raises, every
  regex-passing caption counts as a pass, `judge_failed` counts them, and
  `caption_candidate_judge_failed` is logged once with the error type; captions are never lost.
  The judge is not built when no caption passed the regex.
- **AC9** (review finding: judge calls must be metered) `CaptionJudge` gains `async
  score_with_usage(...) -> tuple[JudgeVerdict, AIUsage | None]` with `score`'s parameters; `score`
  returns its verdict. When the judge has `score_with_usage`, `AIService` calls it and appends every
  non-None usage to the returned usages, so judge tokens reach the usage meter like caption tokens.
  A judge with only `score` (a test fake) still works.
- **AC6** Callers are unchanged: the workflow and web Analyze store only the chosen captions as
  drafts (PUB-100) and in the sidecar. Preview and dry publish behave as today (they already
  generate captions; the gate only reads).

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_single_candidate_is_unchanged_and_never_judges` | `publisher_v2/tests/test_caption_candidates.py` |
| AC1 | `test_caption_candidates_setting_bounds_and_yaml_default` | same |
| AC1 | `test_default_judge_reuses_the_analyzer_client_and_model` | same |
| AC2 | `test_generates_n_candidates_concurrently_through_the_limiter` | same |
| AC2 | `test_failed_candidate_is_dropped_and_all_failing_raises` | same |
| AC3 | `test_regex_and_judge_reject_rule_breaking_candidates` | same |
| AC3 | `test_judge_failure_counts_as_pass` | same |
| AC4 | `test_least_similar_passing_candidate_is_chosen` | same |
| AC4 | `test_judge_score_never_orders_passing_candidates` | same |
| AC4 | `test_no_passing_candidate_keeps_fewest_rejections` | same |
| AC5 | `test_selection_log_has_counts_only` | same |
| AC6 | `test_workflow_stores_only_the_chosen_drafts` | same |
| AC7 | `test_rate_default_lets_best_of_three_fit_the_request_limit` | same |
| AC8 | `test_failed_candidate_and_judge_build_failure_are_logged_and_never_lose_captions` | same |
| AC9 | `test_judge_usage_is_returned_with_caption_usage` | same |
| AC9 | `test_judge_score_with_usage_returns_verdict_and_usage` | `publisher_v2/tests/test_caption_judge.py` |

Mock boundary: `install_fake_openai` / `FakeOpenAI` scripted per call for the generator; a fake
judge passed as `judge=`; for AC1's default judge, assert on the object built (client identity,
model). AC6 uses `caption_pipeline_fakes` and an in-memory SQLite draft store, as in
`test_caption_drafts.py`. No network.

## Risks

- Cost and latency: n caption calls plus up to n × platforms judge calls per photo. With n = 3 and
  two platforms that is 3 + 6 calls instead of 1. AC7 keeps Analyze near 16 s; a slow OpenAI day can
  still approach 30 s. One photo a day makes the cost negligible.
- The rolling eval and caption sample scripts build the production `AIService`, so they measure
  best-of-n captions; their rule-break rates are lower by construction than n = 1 baselines.
- The judge is the vision model (gpt-6-luna), the same family as the writer, so it may favour the
  writer's style. That matters less when it only rejects.
- `VIEWER_FANTASY_RE` also matches deliberate direct address. The static rules already forbid
  placing the reader in the scene, so a match is a rule break for every tenant.

## Related

- PUB-103 (judge), PUB-099 / #82 (similarity), PUB-100 (drafts), PUB-104 (vision focus).
