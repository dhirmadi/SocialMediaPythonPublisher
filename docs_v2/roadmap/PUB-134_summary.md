# PUB-134 — Point the Nightly Caption Eval at What Production Writes: Implementation Summary

**Status:** Done. Phase A is the body of this document; Phase B and the delivery review are the last
sections.
**Date:** 2026-12-18

## Files Changed

- `scripts/caption_eval.py`
  - `nightly_platforms(history)`: the history platforms that are keys of the static
    `platform_captions` registry other than `generic`, sorted, or `["telegram"]`. Replaces
    `sorted(history) or ["telegram"]` in `_generate_snapshot` and `render_prompts`. The `history`
    handed to the service stays unfiltered; `build_specs` keeps its `generic` fallback.
  - Provenance in `run_nightly`: `caption_model` / `vision_model` read from
    `service.generator.model` / `service.analyzer.model` with a `None` default, written beside
    `entries` in `snapshot.json` (null when absent) and as `Models: caption=X, vision/judge=Y` in
    `report.md` (`unknown` when absent). `build_service` and its no-argument call are unchanged.
  - `_failure_detail(exc)`, used by `_generation_failed` (shared by `--nightly`, `--rolling`,
    `--judge`): `cause=<C> status=<S> code=<K>` from the direct `__cause__` only, with exact type
    checks, `re.fullmatch`, one `try` and the literal fallback `cause=unknown status=none code=none`.
    Never stringifies an exception; does not use `describe_error` / `root_cause`. Callers keep
    `raise ... from None`.
  - Docs (AC23): new `--nightly` docstring paragraph (platform rule, built-in default models,
    recorded models); `ZERO_BAR_EPSILON` comment now states 40 captions, 1/40 = 0.025.
- `.github/workflows/caption-eval-nightly.yml` — upload step renamed "Upload the report unless the
  run was cancelled", `if: ${{ !cancelled() }}` (was `failure()`), comment updated. SHA pin, path,
  retention, secrets, permissions and triggers unchanged.
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` — section 6 bullet: platform rule, default models,
  recorded `caption_model` / `vision_model` and the `Models:` line.
- `publisher_v2/tests/test_caption_eval_nightly_models.py` — new, 17 test functions (26 cases).
- `publisher_v2/tests/test_caption_eval_script.py` — the two handoff adaptations (below).
- `docs_v2/roadmap/PUB-134_plan.yaml` (new), this summary, the spec's status line, and the
  README index status cell.

No file under `publisher_v2/src/` or `publisher_v2/tests/fixtures/` changed. No model is named in
the harness or the workflow.

## Acceptance Criteria (Phase A)

- [x] AC4 — only registry-backed platforms captioned, history unfiltered
  (test: `test_nightly_captions_only_platforms_with_their_own_registry_entry`)
- [x] AC5 — telegram fallback (test: `test_nightly_falls_back_to_telegram_when_no_history_platform_is_registered`)
- [x] AC6 — prompt render uses the same platforms (test: `test_offline_prompt_render_uses_the_nightly_platforms`)
- [x] AC7 — models recorded in snapshot and report
  (tests: `test_nightly_snapshot_and_report_record_the_models_that_ran`,
  `test_nightly_records_unknown_models_for_a_service_without_them`)
- [x] AC8 — pin: scoring ignores provenance keys (test: `test_score_snapshot_ignores_the_provenance_keys`)
- [x] AC9 — cause, status, code named, message withheld
  (test: `test_nightly_failure_names_cause_status_and_code_without_the_message`)
- [x] AC10 — unsafe code → `unrecognised`, seven cases (test: `test_nightly_failure_reports_an_unsafe_code_as_unrecognised`)
- [x] AC11 — unsafe status → `none`, four cases (test: `test_nightly_failure_reports_an_unsafe_status_as_none`)
- [x] AC12 — unsafe class name → `unrecognised`, no newline
  (test: `test_nightly_failure_reports_an_unsafe_class_name_as_unrecognised`)
- [x] AC13 — connection-style cause (test: `test_nightly_failure_without_status_or_code_names_the_cause_class`)
- [x] AC14 — no cause, nightly and judge
  (tests: `test_nightly_failure_without_a_cause_reports_none`, `test_judge_failure_reports_no_cause`)
- [x] AC15 — rolling carries the same fields (test: `test_rolling_failure_carries_the_same_detail_fields`)
- [x] AC16 — helper never raises (test: `test_failure_detail_never_raises`)
- [x] AC17 — report uploaded on every uncancelled run
  (test: `test_nightly_workflow_uploads_the_report_on_every_uncancelled_run`)
- [x] AC18 — pin: one secret, no model, permissions unchanged
  (test: `test_nightly_workflow_passes_only_the_api_key_and_no_model`)
- [x] AC23 — docs (review-checked by `code-reviewer`)
- [x] AC25 — PR closes no issues (PR #400 carries no `Closes` line)
- [x] AC26 — quality gates green (below)

Phase B (AC19 to AC22, AC24) is not part of this change.

Red phase: 24 of 26 cases failed on assertions before the implementation; the two pins (AC8, AC18)
passed by design. Every failure test asserts the `ZQXLEAKYKEY` marker is absent from stdout, stderr,
`caplog.text` and the `SystemExit` message, and that the exit has `__cause__ is None` and
`__suppress_context__` set.

## Adapted Existing Tests

Both in `publisher_v2/tests/test_caption_eval_script.py`, as the handoff prescribes (AC4 changes the
captioned platform set, so looping over the fixture history would raise `KeyError` on `instagram`):

1. `test_nightly_threads_angles_across_fixtures_like_sequential_publishes` — loops over
   `recorder.returned_angles[0]` instead of `fixture_history`. `call["history"] == fixture_history`
   unchanged.
2. `test_nightly_angle_window_is_at_least_the_pool_size` — platforms from
   `sorted(recorder.returned_angles[0])` instead of `sorted(mod.load_history(FIXTURES))`; the then
   unused `mod` binding became `_mod`.

## Test Results

- New file: 26 passed. Caption-eval test files together: 68 passed.
- Full suite, random order: 2601 passed, 2 skipped, 29 deselected at seeds 1313724337, 1559365705, 2965793131,
  3696365850.
- `scripts/caption_eval.py --offline`: prompt render ok, all metrics within their bars.

## Quality Gates

- Format: ✅ (`ruff format --check .`, 311 files)
- Lint: ✅ (`ruff check .`)
- Type check: ✅ (`mypy publisher_v2/src --ignore-missing-imports`, 74 files)
- Tests: 2601 passed, 0 failed
- Coverage: 94.53% overall (seed 4149487843). `scripts/` is outside the measured source tree.

## Subagent Verdicts

- `code-reviewer`: BLOCKED (resolved) → PASS WITH NITS. Blocker: `test_failure_detail_never_raises`
  asserted a bare "Traceback" was absent, which an unrelated earlier test's stale root log handler
  could print (seed 1313724337). The test engineer replaced it with strings only this failure could
  print; AC16's assertions are otherwise unchanged. Open nits, accepted: the two adapted tests would
  pass vacuously if no platform were captioned; the helper catches `Exception`, not `BaseException`.
- `security-auditor`: PASS WITH NOTES, no blockers. Run on the diff before the test-assertion fix and
  the docstring re-wrap; neither touched the helper or the workflow.

## Linked Issues

None. No GitHub issue tracks the nightly outage or the model mismatch (AC25); the PR body must not
contain `Closes`.

## Notes

- Provenance keys are written before `entries` in `snapshot.json`; the `Models:` line sits directly
  under the report title. An empty-string model prints `unknown` in the report and `""` in the JSON.
- `_failure_detail` catches `Exception`, so a `BaseException` raised from a hostile property would
  propagate. Real SDK errors use plain attributes; this is a deliberate reading of "never raises".
- Pre-existing, outside this item: the upload step's pin comment says "tag v4 == v4.6.2" while the
  trailer says `# v7.0.2` (the PR step has the same mismatch). Left unchanged.
- Between Phase A and Phase B the scheduled nightly is expected to be red on scoring (two-platform
  captions against three-platform bars), as the spec states.

## Phase B: the re-baseline (2026-12-18)

Run by hand from the spec's procedure, after Phase A and PUB-129 were on `main`. No file under
`publisher_v2/src/`, `scripts/` or `.github/` changed.

### What was done

- Twenty `--nightly` runs of the Caption Eval Nightly workflow on `main` at `8d1ba34`, dispatched one
  at a time between 13:22 and 14:34 UTC. Actions run ids are in the fixtures README. Every run
  generated all 40 captions on `gpt-6-luna` (caption and judge); none was retried or discarded. Each
  run was red on its scoring step, as expected against the old bars.
- `baseline_runs/run1.json` to `run10.json` replaced and `run11.json` to `run20.json` added, each a
  byte copy of a run's `snapshot.json`. `snapshot.json` is a copy of `run20.json`.
- `history/instagram.json` deleted.
- `caption_eval_thresholds.json` regenerated with the README command, then `closing_question_share`
  set back to `{"direction": "max", "value": 0.5}` by hand (derived: 0.01).
- `tests/fixtures/captions/README.md`: provenance rewritten, old/new bar table added.

### Acceptance Criteria (Phase B)

- [x] AC19 — every baseline run has 20 entries, records `gpt-6-luna` twice and captions only `email`
  and `telegram` (test: `test_every_baseline_run_records_the_baseline_models_and_live_platforms`;
  failed on the old fixtures)
- [x] AC20 — the history fixtures cover only `email` and `telegram`
  (test: `test_history_fixtures_cover_only_live_platforms`; failed on the old fixtures)
- [x] AC21 — committed bars equal the derived bars except the fixed closing bar
  (test: `test_committed_bars_equal_the_derived_bars_except_the_fixed_closing_bar`; a pin, it also
  held for the old fixtures)
- [x] AC22 — `test_committed_thresholds_admit_every_recorded_baseline_run` and
  `test_offline_mode_passes_cleanly_on_the_real_committed_snapshot_and_thresholds` pass unchanged
- [x] AC24 — fixtures README records the model pair, commit, date, run ids and platform set, says
  which bar is fixed by hand, and holds the old/new table (review-checked)
- [x] AC25 — closes no issues
- [x] AC26 — quality gates, below

All three new tests are in `publisher_v2/tests/test_caption_eval_nightly_models.py` under the exact
names in the handoff.

### Bars, old against new

The committed old bars pooled three platforms. "Like for like" compares the new bar with the old
bars re-derived from the same ten runs on `email` and `telegram` only. The fixtures README holds
the full table with the score ranges.

| Bar | Direction | Old (committed) | Old, two platforms | New | Against committed | Like for like |
|---|---|---|---|---|---|---|
| `opener_closer_trigram_share` | max | 0.33 | 0.2475 | 0.385 | looser (+17%) | looser (+56%) |
| `two_sentence_emoji_rhythm_share` | max | 0.01 | 0.01 | 0.01 | unchanged | unchanged |
| `tells_lexicon_hit_rate` | max | 0.073333 | 0.0825 | 0.01 | tighter (-86%) | tighter (-88%) |
| `tfidf_bigram_cosine` | max | 0.005522 | 0.006845 | 0.00878 | looser (+59%) | looser (+28%) |
| `vision_field_overlap` | max | 0.171276 | 0.17491 | 0.47378 | looser (+177%) | looser (+171%) |
| `closing_question_share` | max | 0.5 | 0.5 | 0.5 | unchanged (fixed by hand) | unchanged (fixed by hand) |
| `sentence_count_variance` | min | 0.359 | 0.287438 | 0.21375 | looser (-40%) | looser (-26%) |
| `word_count_variance` | min | 7.199 | 3.54994 | 7.146 | looser (-1%) | tighter (+101%) |
| `distinct_1` | min | 0.285968 | 0.339425 | 0.269751 | looser (-6%) | looser (-21%) |
| `distinct_2` | min | 0.706061 | 0.735313 | 0.655878 | looser (-7%) | looser (-11%) |

### Findings for the owner

- **Like for like, six bars loosened and two tightened.** This is the spec's first risk made
  concrete: the bars now describe what is written today and say nothing about whether it is good.
  - Worse than the old runs: `vision_field_overlap` about three times as high (mean 0.136 to 0.413);
    openers and closers repeat more (mean 0.10 to 0.23); `distinct_1` and `distinct_2` lower, with
    ranges that no longer overlap the old ones.
  - Better: no tells and no closing question in 800 captions; caption length varies about three
    times as much.
  - The old runs are from September and October on `gpt-4o-mini`, so the difference is the model
    change plus every caption-path change since (PUB-099 to PUB-105), not the model alone.
- **Two bars are at the 0.01 floor** (tells, emoji rhythm) because all 800 baseline captions scored 0.
  One hit in a night's 40 captions is 0.025 and turns that night red.
- **Expected false red rate is about one night in ten** (leave-one-out over the twenty runs: 2 of 20,
  on `word_count_variance` and `tfidf_bigram_cosine`). Bars from the first ten runs alone admitted
  all of runs 11 to 20.
- Each baseline run sent a GitHub "all jobs have failed" notification. A re-baseline does that by
  design; the procedure does not say so.

### Review (Phase B)

- `code-reviewer` (fresh context, read-only): PASS WITH NITS, no blockers. It byte-compared all
  twenty runs with the downloaded artifacts, confirmed each run id on `8d1ba34`, recomputed the bars
  and every figure, and mutation-tested the three new tests. Its two warnings are applied here: the
  first version of the bar table compared against the three-platform bars only and understated four
  changes, and it gave the overlap increase as 2.4 times where the runs show about three. Its nit on
  a stale pool-size comment in `test_caption_eval_script.py` is applied (comment only).
- The judge ran on all twenty runs: the delivery review read every run's log and found no
  `caption_candidate_judge_failed` line.

### Test Results and Quality Gates (Phase B)

- Caption-eval test files together: 71 passed.
- Full suite, random order: 2630 passed, 2 skipped, 29 deselected.
- Format ✅ (312 files), lint ✅, mypy ✅ (74 files), coverage 94.5% overall (seed 668047556 in review).
- `scripts/caption_eval.py --offline`: prompt render ok, all metrics within their bars.

## Delivery Review (2026-12-18)

Run by a fresh read-only reviewer on `main` at `ccf66b9`, following `.cursor/agents/delivery-reviewer.md`.

- **Verdict: approved with notes.** 23 of 23 criteria passed; every test name matches the handoff.
  Replaying the tests against the pre-Phase-A script failed 24 and passed 5 (the pins); 17 of 19
  targeted mutations were caught.
- **Gates, rerun:** 2630 passed, 2 skipped, 29 deselected (seed 3985667617); coverage 94.53%; format,
  lint and mypy clean; `--offline` within bars.
- **Baseline:** all twenty runs byte-equal their artifacts, on `8d1ba34`, sequential, none discarded.
- **Two test gaps, closed in the archiving change:** nothing pinned that the failure detail describes
  the direct cause and nothing deeper, nor that a `generic` history file is not captioned. Both
  behaviours were correct; `test_failure_detail_describes_the_direct_cause_and_nothing_deeper` and
  `test_nightly_platforms_never_include_generic` now pin them.
- **First run against the new bars:** Actions run 50331471368 on `ccf66b9` (manual dispatch), every
  step green, all ten metrics within their bars.
- **Success Metrics still open:** scheduled nights (first one 2026-12-19 03:20 UTC; at least 8 of the
  next 10 green) and the failure line on a real failure.
