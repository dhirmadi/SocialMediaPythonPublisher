# Implementation Handoff: PUB-134 — Point the Nightly Caption Eval at What Production Writes

**Hardened:** 2026-12-18
**Status:** Ready for implementation (Phase A). Phase B waits for Phase A and PUB-129 on `main`
and the owner's go-ahead to spend the live runs.

## For Claude Code

### Delivery phases

| Phase | What | How | PR |
|-------|------|-----|----|
| A | AC4 to AC18, AC23, AC25, AC26 | `/implement`, test-first, no fixture data changes | one PR |
| B | AC19 to AC22, AC24, AC25, AC26 | After PUB-129 is on `main`: twenty live runs via Actions, then fixtures and their tests | second PR |

There is no AC1 to AC3: they pinned the nightly's models and were removed (see the spec). Phase A
names no model anywhere and does not change `build_service` or how `run_nightly` calls it.

Phase A must not modify anything under `publisher_v2/tests/fixtures/captions/`. The offline
`caption-eval` job in `code-quality.yml` scores the committed snapshot against the committed bars
and must stay green through Phase A.

### Test-first targets

New test file for Phase A: `publisher_v2/tests/test_caption_eval_nightly_models.py`. It does not
exist on `main` at `087c9e1`; run `ls publisher_v2/tests/test_caption_eval_*` before creating it
and expect `create mode` in the commit stat. Phase B appends to the same file.

**Red / pin.** A *red* test must fail on an assertion before the implementation. A *pin* test
guards behaviour that already holds; it passes when written, and the test engineer reports it to
the lead as a pin instead of treating the pass as a defect (precedent: PUB-095's "pin" rows).

| AC | Kind | Test name (exact function) |
|----|------|----------------------------|
| AC4 | red | `test_nightly_captions_only_platforms_with_their_own_registry_entry` |
| AC5 | red | `test_nightly_falls_back_to_telegram_when_no_history_platform_is_registered` |
| AC6 | red | `test_offline_prompt_render_uses_the_nightly_platforms` |
| AC7 | red | `test_nightly_snapshot_and_report_record_the_models_that_ran` |
| AC7 | red | `test_nightly_records_unknown_models_for_a_service_without_them` |
| AC8 | pin | `test_score_snapshot_ignores_the_provenance_keys` |
| AC9 | red | `test_nightly_failure_names_cause_status_and_code_without_the_message` |
| AC10 | red | `test_nightly_failure_reports_an_unsafe_code_as_unrecognised` (parametrised over the seven values) |
| AC11 | red | `test_nightly_failure_reports_an_unsafe_status_as_none` (parametrised over the four values) |
| AC12 | red | `test_nightly_failure_reports_an_unsafe_class_name_as_unrecognised` |
| AC13 | red | `test_nightly_failure_without_status_or_code_names_the_cause_class` |
| AC14 | red | `test_nightly_failure_without_a_cause_reports_none` |
| AC14 | red | `test_judge_failure_reports_no_cause` |
| AC15 | red | `test_rolling_failure_carries_the_same_detail_fields` |
| AC16 | red | `test_failure_detail_never_raises` |
| AC17 | red | `test_nightly_workflow_uploads_the_report_on_every_uncancelled_run` |
| AC18 | pin | `test_nightly_workflow_passes_only_the_api_key_and_no_model` |
| AC19 | Phase B | `test_every_baseline_run_records_the_baseline_models_and_live_platforms` |
| AC20 | Phase B | `test_history_fixtures_cover_only_live_platforms` |
| AC21 | Phase B | `test_committed_bars_equal_the_derived_bars_except_the_fixed_closing_bar` |
| AC22 | Phase B, existing tests in `publisher_v2/tests/test_caption_eval_script.py`, unchanged | `test_committed_thresholds_admit_every_recorded_baseline_run`, `test_offline_mode_passes_cleanly_on_the_real_committed_snapshot_and_thresholds` |
| AC23, AC24 | review-checked | no test |
| AC25 | review-checked (PR body) | no test |
| AC26 | quality gates | no test |

All new tests go in `publisher_v2/tests/test_caption_eval_nightly_models.py`.

### Existing tests the Red phase must adapt (and why)

All in `publisher_v2/tests/test_caption_eval_script.py`; line numbers are on `087c9e1`.

1. **`test_nightly_threads_angles_across_fixtures_like_sequential_publishes`** (about line 776)
   loops `for platform in fixture_history` and indexes `recorder.returned_angles[i][platform]`.
   With `instagram` no longer captioned (AC4) that raises `KeyError`. Loop over the captioned
   platforms instead (`recorder.returned_angles[0]`). Its assertion
   `call["history"] == fixture_history` stays as it is: AC4 keeps the history argument unfiltered.
2. **`test_nightly_angle_window_is_at_least_the_pool_size`** (about line 824) takes its platforms
   from `sorted(mod.load_history(FIXTURES))`. Same change.

These are spec-driven adaptations (the platform set changes by AC4), not weakened assertions.
Record both in the summary.

Nothing else in the existing tests needs to change. Their `build_service` fakes take no arguments,
which still matches the call. Several of them pass services with no `model` attribute
(`_service_around` builds `AIService(analyzer=object(), ...)`; `_TinyService` in
`test_caption_eval_judge.py`); AC7's second sentence is what keeps those green. No existing test
asserts the exact top-level keys of `snapshot.json` or the full text of `report.md` (checked
2026-12-18).

Existing withheld-error tests keep passing unchanged, because the failure line keeps the phrases
`caption generation failed` and `withheld`: `test_caption_eval_rolling.py` (about line 460) and
`test_caption_eval_judge.py` (about line 305).

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI (generation) | Replace `build_service` on the loaded script module with a fake service; no client is built. For AC7 give its generator and analyzer made-up `model` values (for example `"caption-x"`, `"vision-y"`), not real model ids | `_service_around`, `_CannedGenerator`, `_AngleRecordingService` in `test_caption_eval_script.py`; `_Harness`, `_RecordingService` in `test_caption_eval_rolling.py` |
| OpenAI (judge, AC14) | Replace `build_judge` with a fake whose `score` raises `AIServiceError` with no cause | `_Harness`, `_FakeJudge` in `test_caption_eval_judge.py` |
| OpenAI errors (AC9 to AC16) | Local exception classes with `status_code` and `code` attributes, raised as `raise AIServiceError("x") from cause`. Their `__str__` and `__repr__` raise; the marker sits in `args`. Do not construct `openai.APIStatusError`. For AC12 build the class with `type("Bad\nName", (Exception,), {})`. For AC16 make `status_code` a property that raises | none; define in the new test file |
| Fixture data (AC4 to AC6) | A temporary fixtures directory: copy `analyses/` from `FIXTURES`, write the history files the AC names. **Never the real `FIXTURES` history**: Phase B deletes `history/instagram.json` and would break these tests | `tmp_path` |
| Static registry (AC4 to AC6) | The real `get_static_config()`; its `platform_captions` keys are `telegram`, `email`, `generic` | — |
| Prompt builder (AC6) | Spy on `CaptionGeneratorOpenAI._build_multi_prompt` and record the `specs` it receives | `patch.object` |
| Workflow file (AC17, AC18) | `yaml.safe_load` of the file text | pattern of `test_ci_security_gates.py` |
| GitHub, storage, publishers | Not touched by this item | — |

### Files likely touched

| Area | Files to modify | Files to create |
|------|-----------------|-----------------|
| Harness (A) | `scripts/caption_eval.py` | — |
| Workflow (A) | `.github/workflows/caption-eval-nightly.yml` | — |
| Tests (A) | `publisher_v2/tests/test_caption_eval_script.py` (the two adaptations above, nothing else) | `publisher_v2/tests/test_caption_eval_nightly_models.py` |
| Docs (A) | `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` (section 6); docstrings and the `ZERO_BAR_EPSILON` comment in `scripts/caption_eval.py` | — |
| Fixtures (B) | `publisher_v2/tests/fixtures/captions/snapshot.json`, `caption_eval_thresholds.json`, `README.md`; delete `history/instagram.json`; replace `baseline_runs/run1.json` to `run10.json` | `baseline_runs/run11.json` to `run20.json` |
| Tests (B) | `publisher_v2/tests/test_caption_eval_nightly_models.py` (append) | — |
| Roadmap | `docs_v2/roadmap/README.md` status; `PUB-134_plan.yaml`, `PUB-134_summary.md` | — |

No file under `publisher_v2/src/` changes.

### Facts the implementer needs (verified 2026-12-18 on `origin/main` at `087c9e1`)

- `run_nightly` calls `build_service()` with no arguments (`scripts/caption_eval.py` about line
  669). That call and `build_service`'s signature stay as they are. On the real service the models
  are `service.generator.model` (`CaptionGeneratorOpenAI`, set from `config.caption_model`) and
  `service.analyzer.model` (`VisionAnalyzerOpenAI`, set from `config.vision_model`);
  `AIService` exposes both objects as public attributes.
- `AIService` builds its default best-of-n judge as
  `CaptionJudge(self.analyzer.client, self.analyzer.model)` (`services/ai.py` about line 2225).
  The nightly never analyses an image; the analyzer's model matters only as the judge's model.
  Judging fails open and logs `caption_candidate_judge_failed` (about lines 2261 to 2283).
- With `OPENAI_SETTINGS` absent the harness sets it to `{}` (`_UNUSED_ENV_PLACEHOLDERS`), so the
  defaults `gpt-4o` / `gpt-4o-mini` apply today. PUB-129 changes those defaults; this item does
  not.
- `sorted(history) or ["telegram"]` appears twice: `_generate_snapshot` (about line 566) and
  `render_prompts` (about line 411). `load_history` keys by each file's `platform` field. The
  static registry (`config/static/ai_prompts.yaml`, `platform_captions`) has exactly `telegram`,
  `email`, `generic`.
- `score_snapshot` reads only `snapshot["entries"]`; extra top-level keys are already ignored.
- `_generation_failed(exc)` builds the withheld message and is called from `run_nightly`,
  `run_rolling` and `_run_judge`, each with `raise ... from None`.
- Chain shapes in a real failure: `services/ai.py` wraps every caption failure as
  `raise AIServiceError(f"OpenAI multi-caption failed: {exc}") from exc` (about line 1977),
  tenacity runs with `reraise=True`, and the best-of-n path re-raises the lowest-index candidate's
  error with its cause intact (about line 2169). So the SDK exception is the direct `__cause__`.
  `CaptionJudge` raises `from None` (`services/caption_judge.py` about line 182), so judge
  failures have no cause; `test_caption_judge.py` pins that.
- OpenAI SDK 2.11.0: `APIStatusError` has `status_code: int`; `APIError` has
  `code: Optional[str]`, taken from the response body without coercion.
- `publisher_v2/src/publisher_v2/utils/logging.py` has `describe_error` and `root_cause`
  (PUB-131). Do not use them here; see the spec's Implementation Notes.
- The committed `closing_question_share` bar is `{"direction": "max", "value": 0.5}`, set by hand
  in PUB-094; deriving it from the ten committed runs gives 0.183333.
  `test_caption_eval_script.py` (about line 915) asserts the 0.5.
- The upload step in `caption-eval-nightly.yml` is named "Preserve the report when scoring
  failed" and has `if: failure()` (about line 74). Rename it when its condition changes. A run
  whose regenerate step fails exits before the output directory is created, so that upload only
  warns.
- The workflow's concurrency group is `caption-eval-nightly` with `cancel-in-progress: false`.
  GitHub keeps one pending run per group.
- The 2026-12-18 run with a working key took about 70 seconds in the regenerate step.

### Non-negotiables for this item

- [ ] Secrets: the failure helper reads only `__cause__`, `status_code` and `code`, and takes
      `type(...).__name__`. It never calls `str()`, `repr()` or an f-string on an exception, and
      never reads `message`, `body`, `response`, `param` or `args`.
- [ ] Secrets: type checks are exact (`type(v) is int`, `type(v) is str`), and patterns use
      `re.fullmatch`, not `re.match` with `$` (which accepts a trailing newline).
- [ ] Secrets: the helper never raises. The whole computation sits in one `try`, and the fallback
      clause is a literal.
- [ ] Secrets: do not call `describe_error` or `root_cause` from the harness.
- [ ] Secrets: every failure test asserts the `ZQXLEAKYKEY` marker is absent from stdout, stderr,
      `caplog.text` and the `SystemExit` message, and that the exit keeps
      `__cause__ is None` with `__suppress_context__` set (the callers' `from None`).
- [ ] Secrets: the workflow keeps handing the script exactly one secret and its permissions do not
      change (AC18). No new secret, permission, trigger or `OPENAI_SETTINGS` in the workflow.
- [ ] Preview mode: not applicable. The harness never publishes, archives or writes state; Phase A
      adds no storage or publisher call.
- [ ] Auth: not applicable. No web surface.
- [ ] No production code: nothing under `publisher_v2/src/` changes.
- [ ] No model name is added to `scripts/caption_eval.py` or the workflow. The models are
      PUB-129's.
- [ ] No fixture data changes in Phase A.
- [ ] `print` is allowed in `scripts/caption_eval.py` (operator-facing, existing `# noqa: T201`
      convention); this is not library code.
- [ ] Run the `security-auditor` subagent on Phase A's diff (the failure helper touches a
      redaction path).
- [ ] Coverage: ≥85% overall. `scripts/` is outside the measured source tree
      (`[tool.coverage.run] source`), so the affected-module threshold does not apply; the new
      tests still exercise every branch of the helper.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-134_nightly-eval-production-model.md
```

Phase A only. Phase B is run by hand from the procedure in the spec's Implementation Notes.

## Hardening report

### Verdict: READY for Phase A

Hardened in Claude Code on 2026-12-18 by following `.cursor/skills/product-harden/SKILL.md`. The
adversarial review (step 5) ran as a fresh read-only subagent briefed with
`.cursor/agents/architect-reviewer.md`; a second fresh `security-auditor` subagent reviewed the
failure-detail design. Neither saw the drafting conversation.

| Check | Result | Issues |
|-------|--------|--------|
| Structural completeness | ✅ | 23 ACs (26 at review, 3 removed since), above the checklist's flag of 20: 8 are single-line failure-detail cases, 4 are Phase B data pins, 4 are review or gate rows |
| AC testability | ✅ | Compound and unobservable criteria rewritten after review |
| Coverage completeness | ✅ | Error cases for every failure-detail field; empty-platform fallback |
| TDD readiness | ✅ | Every tested AC has an exact function name and a red/pin mark |
| Ambiguity check | ✅ | Exact type rules, exit shape and the source of the recorded models stated |
| Security & safety | ✅ | Stricter rules adopted; preview and auth not applicable |
| Adversarial review | ✅ ran | Architect: 7 must-fix, 9 should-improve, 2 nice-to-have. Security: 0 blockers, 4 should-fix, 4 notes. Every must-fix applied. One security note concerns existing production code outside this item and went to the owner separately |

### Changes made after the reviews

- **Removed as overengineering:** the mixed-model guard in `--generate-thresholds` (AC19 covers
  it), the stderr line naming a skipped platform, the eight-link cause walk (the SDK error is
  always the direct cause).
- **Contradictions with earlier items fixed:** the derived-bars criterion now excludes the
  `closing_question_share` bar that PUB-094 fixes by hand; the "snapshot is the latest baseline
  run" criterion is gone, because nightly PRs replace `snapshot.json` by design (PUB-049).
- **Existing tests:** two more that break in Phase A are listed with the change they need.
- **Ordering trap closed:** the platform tests use a temporary fixtures directory, so Phase B's
  deletion of `history/instagram.json` cannot break them.
- **Judge modes:** the criterion now states what a live judge failure prints (`cause=none`), since
  `CaptionJudge` drops its cause at the source and production code is out of scope.
- **Failure detail hardened:** exact type checks, `fullmatch`, a class-name rule, a status range,
  a helper that cannot raise, and a ban on the looser shared helper.
- **Duplication:** `render_prompts` and `_generate_snapshot` share one platform helper (AC6).
- **Stale docs** added to scope (AC23).
- **Red / pin** marked per criterion, so the test engineer's "never write a test that already
  passes" rule has an explicit exception list.
- **Added risk:** best-of-n judging fails open, so a wrong judge model stays green.

### Changed after hardening (2026-12-18, owner decision)

The model pin was removed. PUB-129 already moves the publisher's built-in defaults to
`gpt-6-luna`, and the nightly runs on those defaults, so a second pin in the harness would only
repeat it. Neither reviewer saw this change.

- AC1 to AC3 dropped, with their three tests and the adaptation of four `build_service` fakes.
- AC7 now records the models the service holds instead of two constants, and says what is
  recorded for a service without them.
- AC19 names the expected baseline models as a literal; the test name lost "pinned".
- AC23 no longer covers the `build_generator` / `build_service` docstrings, which do not change.
- The owner precondition ("confirm production's models before Phase A merges") is gone. Phase B
  now depends on PUB-129 being on `main`.

### Outstanding (owner decision)

1. **PUB-129 on `main` before Phase B.** A dependency, not a decision: it is a proposal today and
   has no branch or PR.
2. **Go-ahead for Phase B's twenty live runs** (repository secret, OpenAI budget, estimate well
   under a few dollars).
3. **Twenty baseline runs instead of ten.** A recommendation to cut false red nights; ten also
   satisfies every criterion.
4. **Phase B against the 2026-12-05 decision in PUB-129** ("re-set the nightly bars only if the
   runs actually miss them"). Phase B as specified re-baselines without waiting for a miss, for
   two reasons: the scored set drops from three platforms to two, and the one run since the outage
   (2026-12-18, old models) already missed three of ten bars. The alternative is to watch a few
   nights after Phase A and PUB-129 and run Phase B only on a miss; `history/instagram.json` then
   stays until that happens.
