# PUB-134 — Point the Nightly Caption Eval at What Production Writes: Implementation Summary (Phase A)

**Status:** Phase A implementation complete; Phase B not started (waits for PUB-129 on `main` and the
owner's go-ahead for the live runs)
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
- [ ] AC25 — PR closes no issues (checked on the PR; no PR opened yet)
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
- Pre-existing, outside this item (security note): `services/ai.py` `_handle_overshoot` logs
  `error=str(exc)` when a condense call fails, a path `_failure_detail` never sees. Whether that log
  line reaches the public Actions log during `--nightly` depends on the script's logging setup and
  was not verified. Proposed as a separate follow-up; `publisher_v2/src/` is out of scope here.
- Between Phase A and Phase B the scheduled nightly is expected to be red on scoring (two-platform
  captions against three-platform bars), as the spec states.
