# PUB-102: Measure Captions the Way Production Writes Them

| Field | Value |
|-------|-------|
| **ID** | PUB-102 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | M |
| **Status** | Done |
| **Shipped date** | 2026-12-03 |
| **Issue** | none filed: step 3 of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-049 (Done), PUB-099 (Done) |

**Verified:** PR [#375](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/375), merge commit `5328393`, deployed as v61 (`Deploy 5328393b`). No migrations. PR record: 2269 passed, ruff format/check and mypy clean; CI green; all 16 Test-first target names present verbatim. `code-reviewer` PASS WITH NITS, warnings fixed with four added tests. No issue to close (none filed).

## User Story

As the owner, I want one command that writes captions the way production does and scores them on
the failures I actually see, so that a prompt or persona change is judged on numbers before it ships.

## Problem

`scripts/caption_eval.py --nightly` captions the 20 fixture analyses against a fixed fixture
history, with the default prompts and no voice examples. Production feeds each caption back as
history for the next, uses the tenant's system prompt, role prompt and voice profile, and since
PUB-099 builds its overused-words and closing-move lines from that history. So the nightly cannot
see the failures found on 2026-12-03: one word in most captions ("quiet", later "frame"), the two
platforms ending the same way, the photographer handling the model, and captions inviting the
viewer's fantasies. Those were measured with an uncommitted script (`build/pub099-sim/`), which
this item replaces.

The repository is public: a tenant's persona and real captions must never be committed.

## Desired Outcome

`caption_eval.py --rolling` runs N production-shaped passes over the fixtures with a tenant file
kept outside git, and `--score` compares the run directories of two arms side by side.

## Scope

**In:**
- `--rolling` and `--score` modes in `scripts/caption_eval.py`.
- Six metrics in `publisher_v2/utils/caption_metrics.py`.
- A committed synthetic tenant fixture.

**Out:**
- CI gating or thresholds for the rolling metrics (live-model variance; report only).
- The owner-judged photo set and the LLM judge (next item: they need the owner's ratings).
- Production code paths: nothing under `publisher_v2/src` changes except `caption_metrics.py`.

## Acceptance Criteria

- **AC1** `--rolling --out DIR [--runs N] [--tenant PATH] [--platforms telegram,email]
  [--model NAME]` (defaults: 5 runs, `telegram,email`, the configured caption model) runs N
  independent passes. Each pass captions the fixture analyses in name order through
  `AIService.create_multi_caption_pair_from_analysis`. Every non-empty caption a pass produces is passed through `format_caption(platform, text,
  smart_hashtags=…)` (the text production stores as history) and prepended to that pass's own history
  per platform, capped at the caption-history `window_size`, and its angle to
  its angle history (an empty caption adds neither), capped at `angle_history_depth(window_size)`; the fixture history is not used.
  Voice examples are `sample_voice_examples(voice_profile, <analysis name>, voice_profile_tags,
  platforms)`. All passes run one after another inside a single event loop (one `asyncio.run`), since the OpenAI
  client's connection pool is bound to the loop that opened it; pass `i` (1 to N) writes `DIR/run_<i>.json` as `{"entries": [{"analysis", "captions",
  "angles"}]}`.
- **AC2** `--tenant PATH` reads JSON with `system_prompt` and `role_prompt` (non-empty strings),
  `voice_profile` (a list of strings) and optional `voice_profile_tags` (an object of string lists);
  anything else exits non-zero naming the path and the key, never its value; the prompts replace the configured ones for the run by reaching
  `build_service(system_prompt=…, role_prompt=…, caption_model=…)` as config overrides, so the
  generator derives its prompts from them exactly as production does. `build_generator` with those
  overrides returns a generator whose system prompt starts with the given one, whose role prompt is
  the given one and whose model is the given one. Without
  `--tenant` the committed synthetic `publisher_v2/tests/fixtures/captions/tenant_example.json` is
  used. No output file and no console line contains the tenant's prompt or voice-profile text.
- **AC3** `caption_metrics.py` gains pure functions:
  `top_content_word(captions) -> tuple[str, float]` (the content word, at least four letters,
  alphabetic, not in `STOPWORDS`, found in the most captions, and the share of captions containing
  it; ties break alphabetically; `("", 0.0)` for no captions); `word_share(captions, word)`;
  `repeated_ending_share(captions, n=3)` (share of captions whose last `n` words occur as another
  caption's last `n` words); `shared_ending_share(groups, n=3)` (share of groups, one group per photo,
  in which two captions end on the same last `n` words); `photographer_handling_share(captions)` and
  `viewer_fantasy_share(captions)` (share of captions matching `PHOTOGRAPHER_HANDLING_RE` /
  `VIEWER_FANTASY_RE`, module constants covering first-person touching, tying, posing, placing, positioning or
  directing of the model (verbs that also apply to lights or props count only with `her` as the
  object, so "I adjusted the lamp" is not flagged; `I'd`/`I've`/`I was` forms count), and asking or
  placing the viewer in the scene (straight and curly apostrophes alike).
- **AC4** After the passes, `--rolling` writes `DIR/report.md` and prints the same table: per run and
  as the mean over runs, `top_content_word` share, `word_share` of the top word across all runs, the
  other four AC3
  shares (`repeated_ending_share` and `shared_ending_share` with n=3), as a markdown table with
  shares printed as decimals, plus the existing
  `opener_closer_trigram_share`, `tells_lexicon_hit_rate`, `closing_question_share` and
  `distinct_n(…, 1)`, and the three most frequent top words across runs. The mean row's top-word
  cell names the across-runs word that its `word_share` measures. It exits 0 unless
  generation fails, which exits non-zero with the existing withheld-error message.
- **AC5** `--score DIR [DIR ...]` reads each directory's `run_*.json` and prints one mean row per
  directory, the AC4 columns, without network calls or an API key. A directory with no run files
  exits non-zero naming it.
- **AC6** The rolling mode reaches OpenAI only through `build_service()`, so tests replace it with a
  fake. `--offline`, `--nightly` and `--generate-thresholds` behave as before.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_rolling_feeds_each_caption_back_as_history` | `publisher_v2/tests/test_caption_eval_rolling.py` |
| AC1 | `test_rolling_writes_one_file_per_run` | same |
| AC2 | `test_rolling_uses_tenant_prompts_and_voice_profile` | same |
| AC2 | `test_rolling_output_never_contains_tenant_text` | same |
| AC4 | `test_rolling_report_has_per_run_and_mean_rows` | same |
| AC5 | `test_score_compares_directories_offline` | same |
| AC5 | `test_score_rejects_directory_without_runs` | same |
| AC6 | `test_existing_modes_unchanged_by_rolling` | same |
| AC1 | `test_rolling_history_is_formatted_and_one_event_loop` | same |
| AC2 | `test_build_generator_applies_tenant_overrides` | same |
| AC2 | `test_rolling_rejects_malformed_tenant_file` | same |
| AC3 | `test_top_content_word_and_word_share` | `publisher_v2/tests/test_caption_metrics_rolling.py` |
| AC3 | `test_repeated_and_shared_ending_shares` | same |
| AC3 | `test_photographer_handling_share_flags_first_person_handling` | same |
| AC3 | `test_viewer_fantasy_share_flags_viewer_invitations` | same |
| AC3 | `test_handling_lexicon_ignores_lights_and_props` | same |

Mock boundary: a fake `AIService` returned from a monkeypatched `build_service()` that records the
history, voice examples and prompts it receives; no network.

## Risks

- A real persona passed with `--tenant` from inside the repository could be committed by hand. The
  docs say to keep it under `build/` (gitignored) or outside the checkout.
- Production also blends up to two learned voice examples (PUB-101) into the sampled ones; the
  rolling mode samples the profile only, since a synthetic run has no owner edits.
- `direct_address` is a deliberate content angle, so some viewer address is by design.
- Lexicon metrics flag words, not meaning; they are trend signals between arms, not verdicts.

## Related

- PUB-049 (harness), PUB-080 (multi-run thresholds), PUB-099 (repetition), PUB-101 (learned voice).
