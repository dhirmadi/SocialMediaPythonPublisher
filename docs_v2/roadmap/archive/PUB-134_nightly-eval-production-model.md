# PUB-134: Point the Nightly Caption Eval at What Production Writes

| Field | Value |
|-------|-------|
| **ID** | PUB-134 |
| **Category** | AI |
| **Priority** | P1 (the nightly is red, and its bars describe a setup that no longer exists) |
| **Effort** | M |
| **Status** | Done |
| **Shipped date** | 2026-12-18 |
| **Dependencies** | PUB-129 (built-in default models become `gpt-6-luna`; must be on `main` before Phase B, see Ordering), PUB-089 (Instagram removal, Done), PUB-080 (live baseline procedure, Done) |

**Verified:** PRs [#400](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/400) (Phase A, merge commit
`8d1ba34`) and [#401](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/401) (Phase B, merge commit
`ccf66b9`). Nothing to deploy: the item changes a script, a workflow, tests and fixtures. Delivery review on
`ccf66b9`, 2026-12-18: approved with notes, 23 of 23 criteria; 2630 passed / 2 skipped in random order (seed
3985667617), coverage 94.53% overall; ruff check + ruff format --check clean; mypy clean. First run against the
new bars: Actions run 50331471368 (manual dispatch on `ccf66b9`), every step green, `Models:` line naming
`gpt-6-luna` twice. Not yet observable on the shipping date: the Success Metrics that need scheduled nights
(at least 8 of 10 green) or a real generation failure.

## User Story

As the publisher operator curating content, I want the nightly caption evaluation to measure the
captions production actually writes, and to say why it failed when it cannot run, so that a red
night means "captions got worse" and nothing else.

## Problem

The Caption Eval Nightly workflow (PUB-049) was red on every run from 2026-11-29 to 2026-12-18.
Investigating it on 2026-12-18 found four separate defects.

**1. It measures models production no longer uses.** The workflow passes no model, the harness
fills `OPENAI_SETTINGS` with `{}`, and the publisher's built-in defaults apply: `gpt-4o-mini` writes
the captions and `gpt-4o` (the analyzer's model) judges the best-of-three drafts (PUB-105). The
orchestrator's item to move the platform to `gpt-6-luna` for both closed on 2026-11-29
(platform-orchestrator #270). OpenAI shuts down `gpt-4o` and `gpt-4o-mini` on 2027-01-14, so the
nightly as written stops working on that date regardless. PUB-129 fixes the cause by changing the
built-in defaults. What is left for this item is that nothing in a snapshot or report says which
models wrote it, and that the bars (defect 3) must be re-derived once the models change.

**2. It measures a platform production no longer has.** The nightly captions every platform that
has a file under `tests/fixtures/captions/history/`: `email`, `instagram`, `telegram`. PUB-089
removed Instagram on 2026-11-28 and left the harness fixtures alone "as historical data", because
regenerating them needs live runs. Since then `build_specs` silently resolves `instagram` to the
`generic` style, so one third of the 60 scored captions come from a prompt no tenant receives,
scored against bars that were derived with the old Instagram style.

**3. Its bars describe neither.** Nine of the ten bars in `caption_eval_thresholds.json` derive
from ten runs of `gpt-4o-mini` taken 2026-09-27 and 2026-10-13 (the tenth, `closing_question_share`,
is fixed at 0.50 by PUB-094). Twelve commits have changed the caption path since the last green
night (PUB-099 to PUB-105). The first run after the outage (Actions run 50251123682, 2026-12-18)
missed three bars: `tells_lexicon_hit_rate` 0.0833 against 0.0733, `vision_field_overlap` 0.1727
against 0.1713, `word_count_variance` 6.91 against 7.20. One run cannot say whether that is a
regression, the Instagram fallback, or noise.

**4. It cannot say why it failed.** The outage itself was a dead API key behind the
`OPENAI_API_KEY` repository secret. For twenty nights the log said only:

```
caption generation failed (AIServiceError). Check OPENAI_API_KEY, the model name and the
account's budget; the underlying error is withheld because it can quote key material.
```

Withholding the message is right. But the HTTP status and OpenAI's machine-readable error code
carry no key material, and either one would have named the cause on the first night. It took an
offline reproduction and log timing to rule out the code, the SDK and the quota.

Background noise, for scale: before the outage the same commit went red on scoring on 5 of 20
nights, every time on one bar (`tfidf_bigram_cosine`, scores 0.0056 to 0.0066 against 0.0055).

## Desired Outcome

- The nightly keeps running on the publisher's built-in default models, which PUB-129 makes the
  models production uses. This item names no model anywhere.
- The nightly captions only platforms that still have their own entry in the static caption
  registry.
- Every nightly snapshot records which models wrote it.
- The failure line names the upstream exception class, HTTP status and OpenAI error code, and
  never prints an upstream message.
- The committed baseline runs and bars come from those models and the live platforms.

## Ordering

- **Phase A and PUB-129 can merge in either order.** Phase A names no model: it records whatever
  models the service was built with.
- **Phase B starts only when both are on `main`.** The baseline runs must come from the models the
  nightly will keep using. AC19 fails a baseline run taken on anything else.
- Production already runs `gpt-6-luna` for captions and vision (orchestrator setting; the image
  catalog reference records that production's rows were written by it on 2026-12-17). Once
  PUB-129 is on `main`, the nightly and production use the same models.

## Scope

**In scope**

Phase A, code (TDD, no fixture data changes):

- `scripts/caption_eval.py`: platform selection, snapshot provenance, safe failure detail.
- `.github/workflows/caption-eval-nightly.yml`: upload the report on every run that was not
  cancelled, so baseline runs can be collected from Actions whether or not they score green.
- The two doc passages that describe the nightly.

Phase B, data (operator-assisted, its own PR, after Phase A and PUB-129 are on `main`):

- Twenty live `--nightly` runs on `main`, replacing `baseline_runs/run1.json` to `run10.json`.
- `snapshot.json` and `caption_eval_thresholds.json` regenerated from them.
- `history/instagram.json` deleted.
- `tests/fixtures/captions/README.md` provenance rewritten.

**Out of scope**

- The publisher's built-in default models (`config/schema.py` `vision_model` / `caption_model`,
  and the same two literals in `config/loader.py` `_load_openai_settings_from_env`). They are
  still `gpt-4o` / `gpt-4o-mini` and stop existing on 2027-01-14 for any deployment that sets no
  model. PUB-129 owns that change, and with it the nightly's models: the nightly keeps running on
  the built-in defaults, and this item adds no model name to the harness or the workflow.
- The bar scheme itself (worst score across the baseline runs, plus the 10% margin). PUB-080's
  remedy for noise stays "add runs, do not widen the margin".
- The `closing_question_share` bar. It stays fixed at 0.50 (PUB-094).
- Alerting on a red nightly.
- Reading the model from the orchestrator at run time. The nightly has no orchestrator access and
  must not gain it.
- A guard against deriving bars from snapshots of mixed models. AC19 holds every committed
  baseline run to one model pair, which covers the case that matters.
- `--rolling`, `--score`, `--calibrate` and `--judge` model selection. Their failure line changes
  only because they share the failure helper (AC14, AC15).
- Everything under `publisher_v2/src/`. No production code changes in this item, so the judge
  modes keep dropping their upstream cause at the source (AC15).

## Acceptance Criteria

Phase A is implemented test-first. Each criterion is marked **red** (its test fails before the
implementation) or **pin** (the behaviour holds today and the test guards it; the handoff tells
the test engineer which is which). Phase B's criteria are pinned by tests written in Phase B's PR,
because they assert the committed fixture data.

AC1 to AC3 pinned the nightly's models inside the harness. They were removed on 2026-12-18: PUB-129
owns the models. The numbers are not reused.

### Phase A: platforms (`scripts/caption_eval.py`)

A platform "has its own registry entry" when its name is a key of
`get_static_config().ai_prompts.platform_captions` other than `generic`. One helper returns the
nightly's platforms: the history platforms that have their own registry entry, sorted, or
`["telegram"]` when none does. `_generate_snapshot` and `render_prompts` both use it.

- **AC4** ✅ (red) Given a fixtures directory with history files for `email`, `instagram` and
  `telegram`, when `_generate_snapshot` runs, then every call to the service receives specs with
  exactly the keys `email` and `telegram`, every snapshot entry's `captions` has exactly those
  keys, and the `history` argument is still the full, unfiltered fixture history.
- **AC5** ✅ (red) Given a fixtures directory whose only history file is for `instagram`, when
  `_generate_snapshot` runs, then it captions `telegram` alone.
- **AC6** ✅ (red) Given the fixtures directory of AC4, when `render_prompts` runs, then every
  `_build_multi_prompt` call receives specs with exactly the keys `email` and `telegram`.

### Phase A: provenance (`scripts/caption_eval.py`)

- **AC7** ✅ (red, two tests) Given a service whose generator has `model` X and whose analyzer has
  `model` Y, when `--nightly` succeeds, then the top-level object of `snapshot.json` holds
  `caption_model: X` and `vision_model: Y` beside `entries`, and `report.md` holds the line
  `Models: caption=X, vision/judge=Y`. Given a service whose generator or analyzer has no `model`
  attribute (the fakes in the existing tests), then the run still succeeds, the missing value is
  `null` in `snapshot.json` and `unknown` in the report line.
- **AC8** ✅ (pin) Given a snapshot, when it is scored with and without the two provenance keys,
  then `score_snapshot` returns equal tables.

### Phase A: failure detail (`scripts/caption_eval.py`)

The failure line keeps today's two sentences and gains one detail clause:

```
caption generation failed (AIServiceError; cause=<C> status=<S> code=<K>). Check OPENAI_API_KEY, ...
```

The detail describes the **direct `__cause__`** of the caught `AIServiceError` and nothing deeper.

| Field | Value | Fallback |
|-------|-------|----------|
| `<C>` | `type(cause).__name__` when it fully matches `[A-Za-z_][A-Za-z0-9_]{0,63}` | `none` when there is no cause; `unrecognised` when the name does not match |
| `<S>` | `cause.status_code` when `type(...) is int` and it is between 100 and 599 | `none` |
| `<K>` | `cause.code` when `type(...) is str` and it fully matches `[a-z_]{1,40}` | `none` when the attribute is absent or `None`; `unrecognised` otherwise |

The helper reads `__cause__`, `status_code` and `code` and no other attribute. It never converts
an exception to text. It never raises: if computing the detail raises anything, the clause is
`cause=unknown status=none code=none`.

In every test of this section the fake cause carries the marker `ZQXLEAKYKEY` in its `args`, its
`__str__` and `__repr__` raise, and the test asserts the marker is absent from stdout, stderr, the
log capture and the `SystemExit` message.

- **AC9** ✅ (red) Given a cause with `status_code == 401` and `code == "invalid_api_key"`, when
  `--nightly` fails, then the exit message contains `cause=<its class name>`, `status=401` and
  `code=invalid_api_key`, and still contains `caption generation failed` and `withheld`.
- **AC10** ✅ (red) Given a cause whose `code` is one of `"sk-ZQXLEAKYKEY"`, `"invalid_api_key\n"`,
  `""`, a 41-character lowercase string, an instance of a `str` subclass, an `int` or a `dict`,
  when `--nightly` fails, then the message contains `code=unrecognised`.
- **AC11** ✅ (red) Given a cause whose `status_code` is one of `True`, `99999`, `"401"` or an
  instance of an `int` subclass, when `--nightly` fails, then the message contains `status=none`.
- **AC12** ✅ (red) Given a cause whose class name is not a plain identifier (it contains a newline),
  when `--nightly` fails, then the message contains `cause=unrecognised` and no newline.
- **AC13** ✅ (red) Given a cause with neither `status_code` nor `code` (a connection error), when
  `--nightly` fails, then the message contains `cause=<its class name> status=none code=none`.
- **AC14** ✅ (red) Given an `AIServiceError` with no `__cause__`, when `--nightly` fails and when
  `--judge` fails, then each message contains `cause=none status=none code=none`. (`CaptionJudge`
  raises its error `from None`, so this is what a live judge failure prints.)
- **AC15** ✅ (red) Given the cause of AC9, when `--rolling` fails, then the message carries the same
  three fields.
- **AC16** ✅ (red) Given a cause whose `status_code` is a property that raises, when `--nightly`
  fails, then the run still ends in `SystemExit` with a message containing
  `cause=unknown status=none code=none`, and no traceback is printed.

### Phase A: workflow (`.github/workflows/caption-eval-nightly.yml`)

- **AC17** ✅ (red) Given the workflow file, when it is parsed, then the step that uses
  `actions/upload-artifact` has `if: ${{ !cancelled() }}`, is pinned to a 40-character commit SHA,
  and uploads `build/caption-eval/`.
- **AC18** ✅ (pin) Given the workflow file, when it is parsed, then the regenerate step's `env` has
  exactly one key, `OPENAI_API_KEY`; its `run` command names no model; and the job's `permissions`
  are exactly `contents: write` and `pull-requests: write`.

### Phase B: data (`publisher_v2/tests/fixtures/captions/`)

- **AC19** ✅ Given the committed fixtures, when `baseline_runs/run*.json` are read, then every file
  has 20 entries, `caption_model == "gpt-6-luna"`, `vision_model == "gpt-6-luna"`, and `captions`
  keys of exactly `email` and `telegram` in every entry.
- **AC20** ✅ Given the committed fixtures, when `load_history` reads them, then its keys are exactly
  `email` and `telegram` (`history/instagram.json` is deleted).
- **AC21** ✅ Given the committed fixtures, when the bars are derived from all baseline runs with
  `generate_thresholds(worst_scores(...))`, then they equal the committed
  `caption_eval_thresholds.json` for every metric except `closing_question_share`, which is
  `{"direction": "max", "value": 0.5}`.
- **AC22** ✅ Given the committed fixtures, when the existing tests
  `test_committed_thresholds_admit_every_recorded_baseline_run` and
  `test_offline_mode_passes_cleanly_on_the_real_committed_snapshot_and_thresholds` run, then both
  pass unchanged.

### Documentation (review-checked, no test)

- **AC23** ✅ Given Phase A's PR, when it is reviewed, then the `--nightly` paragraph of the module
  docstring in `scripts/caption_eval.py` and section 6 of `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md`
  state the platform rule, that the nightly runs on the publisher's built-in default models, and
  that each snapshot records them; and the `ZERO_BAR_EPSILON` comment states the pool as 40
  captions (smallest nonzero rate 1/40 = 0.025).
- **AC24** ✅ Given Phase B's PR, when it is reviewed, then `tests/fixtures/captions/README.md`
  records the model pair, the `main` commit, the dates, the Actions run ids and the platform set
  of the baseline runs; says which bar is fixed by hand and which are derived; and holds a table of
  every bar's old and new value.

### Both phases

- **AC25** ✅ Given this item ships, its PRs close no issues. No GitHub issue tracks the nightly
  outage or the model mismatch (open issues checked 2026-12-18).
- **AC26** ✅ Quality gates green on each PR: `ruff format --check`, `ruff check`, `mypy`, full
  `pytest` in random order, coverage ≥85% overall.

## Implementation Notes

- **Models.** `run_nightly` keeps calling `build_service()` with no arguments, and
  `build_service` keeps its signature. The provenance values are read from the service it returns:
  `service.generator.model` and `service.analyzer.model`. The second is also the judge's model,
  because `AIService` builds its default judge as
  `CaptionJudge(self.analyzer.client, self.analyzer.model)`. Read them with a `None` default: the
  seam is typed `Any` and the existing tests pass services without those attributes (AC7).
- **Why no pin.** An earlier draft pinned the models in the harness. With PUB-129 that would name
  the model in a third place (publisher defaults, orchestrator, harness) for no gain. A local run
  can still differ from the scheduled one when `.env` carries `OPENAI_SETTINGS`; that is why
  Phase B collects its runs from Actions, where the workflow passes no settings (AC18), and why
  AC19 checks the recorded models of every committed run.
- **Platform selection** replaces `sorted(history) or ["telegram"]` in both `_generate_snapshot`
  and `render_prompts`. `build_specs` keeps its `generic` fallback: tests and `--rolling` use it.
  The `history` passed to the service stays unfiltered; an existing test pins that.
- **Between Phase A and Phase B the scheduled nightly is expected to be red on scoring**: it
  writes two-platform captions and scores them against three-platform `gpt-4o-mini` bars. The offline `caption-eval` job in `code-quality.yml` stays green, because
  Phase A changes no committed fixture. Keep the gap short.
- **Failure detail** is one helper used by `_generation_failed`, which `run_nightly`,
  `run_rolling` and `_run_judge` already share. It does not use
  `publisher_v2.utils.logging.describe_error`: that helper passes `code` through unfiltered,
  which suits mixed-case storage error codes in application logs, while this line goes to a public
  Actions log and gets the stricter rule above.
- **Phase B procedure.** After Phase A and PUB-129 are on `main`:
  1. Dispatch the workflow twenty times, **one at a time**, waiting for each to finish:
     `gh workflow run "Caption Eval Nightly"`. The workflow's concurrency group keeps a single
     pending run, so a second dispatch made while one is queued replaces it. Read the first run's
     report before dispatching the rest: its `Models:` line must name `gpt-6-luna` twice.
  2. For each run: `gh run download <id> -n caption-eval-report`, copy its `snapshot.json` to
     `baseline_runs/run<N>.json`. A run whose regenerate step failed has no snapshot; dispatch
     another.
  3. Delete the old `run1.json` to `run10.json` and `history/instagram.json`. Copy the last run
     (numeric order: `run20`, not `run9`) to `snapshot.json`. Regenerate the bars with the command
     in the fixtures README, then set `closing_question_share` back to
     `{"direction": "max", "value": 0.5}` by hand.
  4. Record old and new bars in the README, then run the suite.
  The runs need only the repository secret, no local key. They spend the OpenAI budget: each run is
  20 fixtures with three drafts and a judge call each. PUB-095 measured `gpt-6-luna` at $0.00072
  per post including vision; twenty runs should stay well under a few dollars (estimate, not
  measured).
- A run that scores green during collection force-pushes the nightly's standing PR #324. That is
  harmless. Later nightly PRs replace `snapshot.json` as they always have; nothing ties it to a
  baseline run after Phase B.

## Risks

- **Re-baselining makes today's output the reference.** If captions got worse when the models
  changed (`gpt-6-luna` is sent no frequency or presence penalty), the new bars absorb
  that. The old-against-new bar table (AC24) is there so the owner sees every bar that loosened,
  and by how much, before merging Phase B.
- **The defaults and production can drift apart.** The nightly follows the publisher's built-in
  defaults; production follows the orchestrator's setting. Nothing ties the two together. If the
  orchestrator moves the platform model again, the nightly keeps measuring the old one and stays
  green. The report line (AC7) makes the nightly's models visible; nothing detects the drift.
  Changing the defaults later means repeating Phase B if the bars are then missed.
- **A failing judge is quiet.** Best-of-n judging fails open: when the judge call fails, every
  draft passes and the run logs `caption_candidate_judge_failed`. PUB-129 moves the judge to a new
  model, so a judge that fails on it gives a green nightly with unjudged captions. Check the first
  run's log for that line (Success Metrics).
- **Noise remains.** Bars from the worst of twenty runs plus 10% will still produce occasional red
  nights with nothing wrong. Twenty runs instead of ten is the cheap part of the remedy; the bar
  scheme is out of scope.
- **Printing a server-supplied string.** `code` comes from OpenAI's response body. The rule admits
  only a plain `str` of lowercase letters and underscores, at most 40 characters. The cost is that
  a code containing a digit prints `unrecognised`; the status and class still name the fault.

## Success Metrics

- The first scheduled run after Phase A and PUB-129 are both on `main` has the line
  `Models: caption=gpt-6-luna, vision/judge=gpt-6-luna` in its report and no
  `caption_candidate_judge_failed` line in its log.
- After Phase B merges, at least 8 of the next 10 scheduled nights are green with no caption-path
  change in between. Fewer means more baseline runs are needed (PUB-080's remedy).
- The next time generation fails, the failing run's own log names the status and code.

## Related

- PUB-049 (the harness), PUB-080 (live baseline and the re-baseline procedure), PUB-089
  (Instagram removal; deferred these fixtures), PUB-094 (the fixed `closing_question_share` bar),
  PUB-095 (reasoning-model request shape), PUB-102, PUB-105 (best-of-n judge on the analyzer's
  model), PUB-131 (`describe_error`).
- PUB-129 (retiring default models; a proposal, not yet on `main`). It moves the publisher's
  built-in defaults to `gpt-6-luna`, which is what puts the nightly on production's models. It
  also records an owner decision of 2026-12-05 to re-set the nightly bars only if runs actually
  miss them, as a separate change. Phase B is that change; see the handoff's outstanding
  decisions.
- dhirmadi/platform-orchestrator #270 (platform AI moved to `gpt-6-luna`), closed 2026-11-29. Not
  closed by this item.
- PR #324 (`chore/caption-eval-nightly`): the nightly's own standing PR. Not closed by this item.
- Investigation of 2026-12-18: Actions runs 50217049285 (dead key), 50251123682 (new key, three
  bars missed).

---

2026-12-18: shipped and archived. The handoff's open points were settled as follows: twenty baseline
runs, and a re-baseline without waiting for a miss (the run of 2026-12-18 on the old models had already
missed three bars).

2026-12-18: model pin removed after hardening (AC1 to AC3 dropped, AC7, AC19 and AC23 reworded).
The models are PUB-129's; this item depends on it for Phase B. Owner decision.

2026-12-18: spec hardened for Claude Code handoff (independent architect and security reviews; see
the handoff's hardening report).
