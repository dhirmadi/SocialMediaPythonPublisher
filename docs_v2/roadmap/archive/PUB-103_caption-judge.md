# PUB-103: An LLM Judge Calibrated Against the Owner's Scores

| Field | Value |
|-------|-------|
| **ID** | PUB-103 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Shipped date** | 2026-12-04 |
| **Issue** | none filed: step 3 (second half) of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-102 (Done) |

**Verified:** PR [#376](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/376), merge commit `fc8dadf`, first deployed as v64 (`Deploy b9161c94`); the judge had no production call site until PUB-105. No migrations. PR record: 2285 passed in random order, `caption_judge.py` 95% covered, ruff format/check and mypy clean; CI green; all 15 Test-first target names present verbatim. The judge is not calibrated for ranking (held-out figures in PUB-105), so production uses it only to reject. No issue to close (none filed).

## User Story

As the owner, I want a judge that scores a caption the way I would, so that prompt changes and
best-of-n selection (next item) are judged on quality, not only on word counts.

## Problem

PUB-102's metrics count words and patterns: repeated words, shared endings, first-person handling,
viewer invitations. They cannot tell a vivid caption from a flat one, or say whether a caption
sounds like the tenant. The owner can, but cannot rate every run.

On 2026-12-03 a judged set was pulled from production, outside git: 30 published fetlife photos,
each with a fresh vision analysis, the caption published under the old persona and one written by
the new persona, scored 1–5 by the owner, blind. Only 9 of 102 published captions differed from the
model's draft, so the published text is not an owner-written gold standard; the owner's scores are.

The first live calibration (2026-12-03, 58 scores) gave Spearman 0.19. The owner scored the old
captions 3–5 although nearly all end in a fantasy question or stock phrase, which the persona now
bans; the judge gave them 1. The owner decided the judge follows the written persona rules, not the
blind scores: a rule break is a hard fail. Agreement is therefore measured only on captions that
keep the rules (the new-persona arm), where the owner's scores reflect quality, not rule tolerance.
That run also showed the judge saw only the text analysis, so it could not catch a caption that
misplaces what is in the photo; with the photo attached it caught both new captions the owner
scored 1. A second round (rubric v3, held-out Spearman 0.35) showed the owner scores plain,
restrained description highly, so the rubric no longer marks it down, and that "quiet" or "hushed"
rooms were the main remaining disagreement; the owner ruled them invented sound. Acceptance is then
measured on 20 fresh captions the owner scores after the rubric is frozen.

The repository is public: the judged set, the owner's scores and the tenant persona are never
committed.

## Desired Outcome

`CaptionJudge` scores one caption 1–5 for one photo against the tenant's persona. The harness
reports how closely it agrees with the owner (`--calibrate`) and adds a mean judge score per arm to
the rolling comparison (`--judge`).

## Scope

**In:**
- `publisher_v2/services/caption_judge.py`: `CaptionJudge` and its rubric prompt.
- `--calibrate` and `--judge` modes in `scripts/caption_eval.py`.
- A committed synthetic judged-set fixture.

**Out:**
- Any production call site: the judge runs only from the harness until PUB-104 (best-of-n).
- Exporting the judged set from production (a one-off; the file format is the contract).
- CI gating on judge scores.

## Acceptance Criteria

- **AC1** `CaptionJudge(client, model)` has `async score(analysis: ImageAnalysis, caption: str,
  persona: str, voice_examples: Sequence[str] = (), image_url: str | None = None) -> JudgeVerdict`, where `JudgeVerdict` is a
  frozen dataclass `(score: int, reason: str)`. It sends one chat completion with
  `response_format={"type": "json_object"}` and `temperature=0`, passed through the production
  reasoning-model adapter (`_reasoning_request`, stage `vision`), so a reasoning model such as
  gpt-6-luna runs at effort "low" without `temperature`, which it rejects: a system message holding the
  rubric and the persona, and a user message holding the analysis fields that are set and the
  caption, plus the photo as an `image_url` part when `image_url` is given (the URL is never
  logged). The rubric applies the persona rules first as hard fails, scoring 1: the caption invites
  the viewer's fantasies or asks the viewer anything; it hints at what is not visible (an invented
  sound, scent, thought or feeling, before or after; calling the room quiet, hushed, silent or still
  counts as an invented sound; words describing what is visible, such as "cool light", do not); the
  photographer handles, directs or reacts to the model; it uses "frame", "framed" or "framing". A
  caption that contradicts the photograph scores at most 2. Otherwise it scores quality: 5
  accurate, specific and about the model, with plain restrained description counted as a strength;
  3 generic, fitting many photographs, or mostly about props or restraints with little about what
  she does, her expression or where she is (owner notes, 2026-12-04); stock or repeated phrasing,
  or a generic label for a specific prop or tie, costs a point. 5 means publish as
  is, 1 unusable.
- **AC2** The reply's `score` is an integer 1–5 (a whole-number float is accepted); `reason` is a
  string, cut to 300 characters. A reply that is not JSON, lacks `score`, has a non-whole score
  (4.5) or a score outside 1–5 raises `AIServiceError` without the reply text. An empty or
  whitespace-only caption scores 1 without a call.
- **AC3** No caption, persona or reason text is logged; `caption_judge_scored` is logged with
  `score` and `model` only.
- **AC4** `--calibrate FILE --tenant PATH [--judge-model NAME]` reads
  `{"items": [{"id", "analysis", "caption", "owner_score", "arm"?, "image_url"?}]}` (`analysis` an
  `ImageAnalysis` field dump, `owner_score` an integer 1–5, `arm` an optional label, `image_url` an
  optional string passed to `score`); a malformed
  file exits non-zero naming the path and the item id, never caption text. It judges every item with
  the tenant's system prompt as the persona and its voice profile as voice examples (sampled with
  `sample_voice_examples(voice_profile, item id, voice_profile_tags)`), then prints: the item count,
  Spearman rank correlation between judge and owner scores (average ranks for ties; `n/a` when
  either side is constant), the share of items within one point, the mean owner and mean judge score
  per arm, and `judge accepted` when Spearman ≥ 0.6, else `judge not accepted`. It writes
  `FILE`'s sibling `calibration.json` with `{id, owner_score, judge_score, reason}` per item. It
  exits 0 either way; a generation failure exits non-zero with the existing withheld-error message.
- **AC5** `--judge DIR [DIR ...] --tenant PATH [--fixtures DIR] [--judge-model NAME]` judges every
  non-empty caption in each directory's `run_*.json` against the fixture analysis named by its entry
  (voice examples `sample_voice_examples(voice_profile, analysis name, voice_profile_tags)`) and prints one row per directory: mean judge score, share of captions scoring 4 or 5, share scoring
  1 or 2, and the caption count. It writes `DIR/judge.json` with `{run, analysis, platform, score,
  reason}` per caption. A directory without run files exits non-zero naming it.
- **AC6** The judge model defaults to the configured `vision_model` (the stronger configured model)
  and `--judge-model` overrides it. The modes reach OpenAI only through one seam,
  `build_judge(model)`, which resolves `None` to the configured `vision_model`, so tests replace it. No console line contains caption, persona or reason
  text. `--offline`, `--nightly`, `--generate-thresholds`, `--rolling` and `--score` behave as before.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_judge_sends_rubric_persona_analysis_and_caption` | `publisher_v2/tests/test_caption_judge.py` |
| AC1 | `test_judge_adapts_request_for_reasoning_model` | same |
| AC1 | `test_judge_sends_photo_when_given` | same |
| AC2 | `test_judge_parses_score_and_trims_reason` | same |
| AC2 | `test_judge_rejects_malformed_reply_without_echo` | same |
| AC2 | `test_judge_empty_caption_scores_one_without_call` | same |
| AC3 | `test_judge_logs_score_only` | same |
| AC4 | `test_calibrate_reports_spearman_and_arm_means` | `publisher_v2/tests/test_caption_eval_judge.py` |
| AC4 | `test_calibrate_spearman_handles_ties_and_constant_scores` | same |
| AC4 | `test_calibrate_rejects_malformed_file` | same |
| AC4 | `test_calibrate_passes_image_url` | same |
| AC5 | `test_judge_mode_scores_run_directories` | same |
| AC5 | `test_judge_mode_rejects_directory_without_runs` | same |
| AC6 | `test_judge_modes_never_print_caption_text` | same |
| AC6 | `test_existing_modes_unchanged_by_judge` | same |

Mock boundary: `install_fake_openai` / `FakeOpenAI` for `CaptionJudge`; a fake judge returned from a
monkeypatched `build_judge()` for the harness modes. No network.

## Risks

- Acceptance is measured on 20 fresh captions the owner scores after the rubric is frozen; on 20
  items Spearman is noisy, so it is a sanity check, not proof. The earlier 58 scores were used to
  shape the rubric and are no longer a fair test of it.

- 60 owner scores from one session are a small sample; Spearman on them is a rough check, so 0.6 is
  a floor for using the judge to rank drafts, not proof that it reads like the owner.
- A judge from the same model family as the writer may favour its own style; the default judge
  model is the vision model, not the caption model, for that reason.
- Each judged caption costs one call; `--judge` over five runs of 20 analyses and two platforms is
  200 calls.

## Related

- PUB-102 (rolling eval), PUB-104 (best-of-n selection, next), PUB-049 (harness).
