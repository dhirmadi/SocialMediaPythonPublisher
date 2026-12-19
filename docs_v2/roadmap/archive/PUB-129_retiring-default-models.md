# PUB-129: Replace the Retiring Default OpenAI Models

| Field | Value |
|-------|-------|
| **ID** | PUB-129 |
| **Category** | AI |
| **Priority** | P1 (deadline 2027-01-14) |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-18 |
| **Dependencies** | PUB-095 (reasoning-model request shape, merged in PR #360). PUB-134 Phase B depends on this item; PUB-134 Phase A merges before or after it (see Risks). |

**Verified:** PR [#399](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/399), merge commit `b93c833`. 2601 passed / 2 skipped; ruff check + ruff format --check clean; mypy clean (see `PUB-129_summary.md`). Deployed to production as v75. No delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As the publisher operator, I want every built-in default model to be one that will still exist, so
that a deployment, a local run or a harness script that names no model keeps working after
2027-01-14.

## Problem

OpenAI shuts down `gpt-4o`, `gpt-4o-mini`, `gpt-4.1` and `gpt-4.1-mini` in the API on 2027-01-14
(`docs_v2/roadmap/PUB-095_reasoning-model-requests.md`, Problem). PUB-095 made the request shape work
for reasoning models, and the orchestrator moved its platform-wide models to `gpt-6-luna`
(dhirmadi/platform-orchestrator #270, closed 2026-11-29). The publisher's own defaults still name two
of the retiring models. Checked against `origin/main` at `34fb5c0` on 2026-12-18.

**The defaults, and where they are written down twice**

| Place | What it says |
|---|---|
| `publisher_v2/src/publisher_v2/config/schema.py:89-96` | `OpenAIConfig.vision_model` defaults to `gpt-4o`, `caption_model` to `gpt-4o-mini`; both field descriptions recommend those ids |
| `publisher_v2/src/publisher_v2/config/loader.py:234-235` | `_load_openai_settings_from_env` repeats both literals as `parsed.get(...)` fallbacks, then `load_application_config` passes the values to `OpenAIConfig` explicitly (`loader.py:542-543`, `560-563`), so the schema default is never the one that applies in env mode |
| `scripts/vision_token_benchmark.py:474-480` | `--vision-model` / `--caption-model` default to the same two literals through `OPENAI_VISION_MODEL` / `OPENAI_CAPTION_MODEL`; docstring lines 13-14 say so |

**Who gets a default today**

| Caller | How it ends up on the default | Evidence |
|---|---|---|
| Env-first deployment with `OPENAI_SETTINGS='{}'` or without model keys | `OPENAI_SETTINGS` is required (`loader.py:540-541` raises when unset), but its model keys are optional | `docs_v2/05_Configuration/CONFIGURATION.md:618` tells operators to set `OPENAI_SETTINGS='{}'`; `dotenv.v2.example:97-98` gives `OPENAI_SETTINGS={}` as "using defaults" |
| Orchestrated tenant whose runtime payload omits a model | `config/source.py:563` starts from `OpenAIConfig()` and `apply_orchestrator_ai_to_openai_cfg` (`source.py:114-117`) overwrites a model only when the payload carries one | Production is covered because the orchestrator sends both; the built-in default is the fallback behind it |
| Caption harness scripts, including the nightly caption eval | `scripts/caption_eval.py:172` and `scripts/caption_sample.py:153` fill `OPENAI_SETTINGS` with `{}`; the judge for `--calibrate` / `--judge` is the configured `vision_model` (`caption_eval.py:546`), and the nightly's best-of-three judge is the analyzer's model | PUB-134 pins no model: the nightly keeps running on the built-in defaults, so this item is what moves the nightly's writer and judge to `gpt-6-luna` |
| Vision benchmark | Its own literals, above | |

**One script cannot simply take a new default.** `scripts/vision_token_benchmark.py:188-200` builds its
vision request by hand with `temperature=0.4` and `max_tokens`. PUB-095 measured that `gpt-6-luna`
answers that shape with `400 Unsupported parameter: 'max_tokens'`. The script's `except TypeError`
retry does not catch an HTTP 400. Production builds the same request through `build_vision_request`
(`services/ai.py:491`), which adapts it.

**Documentation that still recommends the retiring models**

| File | Lines | Content |
|---|---|---|
| `docs_v2/05_Configuration/CONFIGURATION.md` | 343-374 (section 3) | "Recommended" `gpt-4o` + `gpt-4o-mini`, a November 2025 cost table for those models (lines 363-364 since `34fb5c0` point to `OPENAI_PRICING.md` and date the table), written in the removed INI syntax, and a claim that the legacy single `model` field is supported (the env loader always passes `model=None`, `loader.py:569`) |
| same | 384 | `sd_caption_model = gpt-4o-mini` example |
| same | 405 | "Model names must start with `gpt-4`, `gpt-3.5`, `o1`, or `o3`". `config/schema.py:193-204` dropped that rule in #81; as written it tells an operator `gpt-6-luna` is invalid |
| same | 505 | `OPENAI_SETTINGS` "No (has defaults)" in the Required column, against line 78 and `loader.py:540-541`, which require it |
| same | 286-341 (section 2.3) | INI reference marked "REMOVED, historical reference only"; names the old ids |
| `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` | 6-20 | Model strategy and November 2025 cost trade-offs, all in `gpt-4o` / `gpt-4o-mini`; lines 19-20 point to `OPENAI_PRICING.md` |
| `docs_v2/07_AI/OPENAI_PRICING.md` | 13-26 (section 1) | Added in `34fb5c0`. Lists `gpt-4o` and `gpt-4o-mini` as the local defaults in `schema.py`, `loader.py` and the benchmark, and says replacing them is tracked as PUB-129 |
| `dotenv.v2.example` | 85-86 | States the two defaults |
| `README.md` | 149 | `OPENAI_SETTINGS` example with both ids; `publisher_v2/tests/test_docs_commands.py:261-262` pins the example to those exact ids |

**Tests that pin the old defaults or lean on them.** Flipping both defaults to `gpt-6-luna` in memory
(a throwaway pytest plugin, repository untouched, 2026-12-18) turned 4 of 2,575 tests red; the
baseline run was green:

| Test | Why it fails |
|---|---|
| `publisher_v2/tests/test_separate_models.py::test_defaults_when_no_model_specified` | Asserts the schema defaults |
| `publisher_v2/tests/test_config_loader.py::test_load_config_default_models` | Asserts the loader defaults for `OPENAI_SETTINGS='{}'` |
| `publisher_v2/tests/config/test_loader_env_helpers.py::TestLoadOpenAISettingsFromEnv::test_parses_minimal_config` | Asserts the loader helper's literals |
| `publisher_v2/tests/test_ai_error_paths.py::test_vision_completion_type_error_is_not_retried` | Builds its config without a model and asserts `max_tokens` on the request; a reasoning model sends `max_completion_tokens` |

`test_docs_commands.py:261-262` is the fifth, once the README example changes. Every other test that
names a retiring id passes it explicitly to a fake client; those are fixtures and stay.

## Desired Outcome

- With no model configured, vision and caption both run on `gpt-6-luna`.
- Each default is written once, in `config/schema.py`; the loader and the benchmark script read it
  from there.
- No shipped doc or example recommends a retiring model or states one as a default.
- An operator can read in one place what changed and how to keep a model of their own choosing.

## Replacement Models

Both defaults become `gpt-6-luna`. The owner decided this on 2026-12-05; the evidence:

| Evidence | Source |
|---|---|
| Live comparison on five images, 2026-11-29: luna vision at effort `low` plus luna caption at effort `none` was cheaper per post ($0.00072 against $0.00105), as fast for captions (1.6 s against 1.8 s), and named visible detail where the old model wrote generic prose. All email captions stayed under 240 characters | PUB-095, Problem |
| 50-image vision run, 2026-12-16, 2048 px, detail `high`, effort `low`: 50 of 50 usable, no empty replies or refusals, about 7 s per image | `docs_v2/roadmap/PUB-131_image-catalog-batch-backfill.md:76-88` |
| Production catalog sync: 2,331 images selected, all `ok`, none refused, empty or failed | `docs_v2/roadmap/PUB-131_summary.md:158-160`; PUB-131 names `gpt-6-luna` as production's vision model (line 10) |
| The request shape is already in place: reasoning-model detection and `reasoning_effort="none"` for `gpt-6-luna` captions | `services/ai.py:133-135`, `157-181` |
| The orchestrator's platform-wide models are `gpt-6-luna`, so a default-configured local run or harness measures what production runs | platform-orchestrator #270 |

One limit of that evidence: PUB-095 compared `gpt-6-luna` against `gpt-4o-mini` for both stages,
because that is what production ran. No run in this repository compares it against `gpt-4o` for
vision, which is today's vision default. The PUB-131 runs show luna's vision output is usable at
scale; they do not rank it against `gpt-4o`.

## Scope

**In scope:**

- `publisher_v2/src/publisher_v2/config/schema.py`: the two defaults and their field descriptions.
- `publisher_v2/src/publisher_v2/config/loader.py`: remove the two duplicated literals so the
  schema default is the only one.
- `scripts/vision_token_benchmark.py`: take its default models from the schema, build its vision
  request with `build_vision_request` so it works on a reasoning model, drop the `except TypeError`
  retry that would re-send the unadapted shape, and move argument parsing into a function `main()`
  calls, so the defaults are testable without running the benchmark.
- The five tests named above. The count of four red tests came from an in-memory flip; the Red
  phase re-measures after the real change, and any further test that turns red is diagnosed under
  `.claude/rules/testing.md` and recorded, never adjusted silently.
- Docs and examples: `CONFIGURATION.md` sections 3 (rewritten as `OPENAI_SETTINGS` JSON, with
  the upgrade note of AC15), 4 (the value on line 384 only), 5 (line 405), the Required column at
  line 505 and the minimal example in section 8.3, which omits the required `OPENAI_SETTINGS`;
  `AI_PROMPTS_AND_MODELS.md` section 1; `OPENAI_PRICING.md` section 1 (the two "local default"
  rows and the PUB-129 sentence); `dotenv.v2.example:85-86` and its "custom models" example on
  line 101 (`gpt-4-vision-preview` / `gpt-3.5-turbo`, both long gone); `README.md:149`.

**Out of scope:**

- A `CHANGELOG.md` edit. This repository writes the entry when an item is archived (AGENTS.md
  ARCHIVE stage; PUB-131 and PUB-133 did the same). The summary carries the entry's text, ready to
  paste at archive time.
- The orchestrator's platform-wide model variables. Already on `gpt-6-luna` (#270).
- The nightly caption eval's platforms, provenance and bars: PUB-134. Its models are these
  defaults, so they change with this item and with no harness or workflow edit.
- The illustrative `model_version: gpt-4.1` in `.claude/skills/caption-sidecar-schema/SKILL.md`
  and its `.cursor` copy: an example value, not a default.
- The benchmark's reported `max_completion_tokens` (512) in its output JSON, which on a reasoning
  model is lower than the cap actually sent. Misleading, harmless; left for #283.
- The other duplicated defaults in `_load_openai_settings_from_env` and the rest of the env loader:
  PUB-057 step 7 (#287). This item removes only the two model literals.
- The benchmark's copied vision-JSON mapper and its use of `generate_with_sd`: #283, #280.
- The price table in `publisher_v2/src/publisher_v2/tools/catalog.py:66-70`. It is not a default,
  `gpt-6-luna` already has an entry, and the `gpt-4o` / `gpt-4o-mini` prices stay correct while
  those models exist.
- A warning or refusal when an operator explicitly configures a retiring model. Explicit values
  stay the operator's choice; orchestrated tenants already get lifecycle warnings (PUB-040).
- `CONFIGURATION.md` section 2.3 (removed INI reference), and the historical records under
  `docs_v2/08_Epics/`, `09_Reviews/`, `10_Testing/`, `research/` and `roadmap/archive/`.
- Test fixtures that pass a retiring id explicitly to a fake client.
- New price figures in the docs. The November 2025 per-1K cost tables go. `OPENAI_PRICING.md`
  (added in `34fb5c0`) already holds per-token prices for every model the repo names and a
  per-image vision estimate for `gpt-6-luna` from the PUB-131 measurement; the rewritten sections
  point there. No per-post caption figure exists (three caption drafts plus a judge call were never
  measured), and this item does not invent one.

## Backward Compatibility

This item changes config semantics: the meaning of "no model configured" changes. Project rules say
config semantics do not change unless asked. This change is forced, because the current defaults
stop existing on 2027-01-14 and leaving them alone turns every default-reliant run into a failure on
that date.

What an operator who relied on the defaults sees after upgrading:

| Area | Before | After |
|---|---|---|
| Vision model | `gpt-4o` | `gpt-6-luna` at reasoning effort `low` |
| Caption model | `gpt-4o-mini` | `gpt-6-luna` at reasoning effort `none` |
| Request parameters | `temperature`, penalties, `max_tokens` | PUB-095's shape: `max_completion_tokens`, no penalties, `temperature` only for captions |
| Preview configuration summary (`utils/preview.py:260-261`) | old names | `gpt-6-luna` twice |
| `model_version` on new caption drafts (`core/workflow.py:841-848`) | `gpt-4o-mini` | `gpt-6-luna` |
| Default judge for `caption_eval.py --calibrate` / `--judge` | `gpt-4o` | `gpt-6-luna` |
| Caption wording and cost per post | | Both change with the model. PUB-095 measured luna as cheaper than `gpt-4o-mini`; no figure exists against `gpt-4o` vision |
| Image catalog (`tools/catalog.py`, PUB-131) | rows written with `model_version` `gpt-4o` are current | every such row is `outdated` (`_stale_reason`, `catalog.py:201-207`, compares it with `config.openai.vision_model`), so the next catalog sync re-analyses and bills every image. Pin `vision_model` to keep the rows, or budget a full re-sync at the per-image rate in `OPENAI_PRICING.md` section 3. Orchestrated production already writes `gpt-6-luna` rows and is unaffected |

What does not change:

- An explicitly configured `vision_model`, `caption_model` or `sd_caption_model` is used as given,
  in env mode and from the orchestrator.
- An explicit `null` or `""` model in `OPENAI_SETTINGS` still fails with a pydantic
  `ValidationError`, as today. An `api_key` or legacy `model` key inside `OPENAI_SETTINGS` is still
  ignored (the key comes only from `OPENAI_API_KEY`; the loader passes `model=None`).
- No ADR: no key name, flag, endpoint or orchestrator contract changes, only the value used when a
  model is unset (`.claude/rules/architecture.md`; PUB-104's default changes had none either).
- An operator who wants the old models until the shutdown sets
  `OPENAI_SETTINGS={"vision_model": "gpt-4o", "caption_model": "gpt-4o-mini"}`. That stops working
  on 2027-01-14, and the publisher has no second model to fall back to (the `vision_fallback_*`
  settings in `config/schema.py:158-166` change image size and detail, not the model).
- An operator who does not upgrade and set no model: every vision and caption request names a
  model OpenAI has shut down from 2027-01-14.
- CLI flags, web endpoints, the `OPENAI_SETTINGS` key names and the orchestrator contract.

## Acceptance Criteria

Each criterion is marked **red** (its test fails before the implementation) or **pin** (the
behaviour holds today and the test guards it). "Retiring id" means any of `gpt-4o`, `gpt-4o-mini`,
`gpt-4.1`, `gpt-4.1-mini`; a search for them uses the pattern `gpt-4o|gpt-4\.1`.

**Defaults**

- AC1 (red): Given `OpenAIConfig` built with no model arguments, when its fields are read, then
  `vision_model` and `caption_model` are both `gpt-6-luna`.
- AC2 (red): Given `OPENAI_SETTINGS='{}'` and an otherwise valid environment, when
  `load_application_config()` runs, then `config.openai.vision_model` and
  `config.openai.caption_model` are both `gpt-6-luna`.
- AC3 (red): Given `publisher_v2.config.schema`, when it is imported, then it exposes
  `DEFAULT_VISION_MODEL` and `DEFAULT_CAPTION_MODEL`, both `gpt-6-luna`, and each is the
  `default` of the matching `OpenAIConfig` field.
- AC4 (red): Given the source text of `publisher_v2/src/publisher_v2/config/loader.py`, when it is
  searched for the substring `gpt-`, then there is no hit.
- AC5 (pin): Given `OPENAI_SETTINGS` that names neither model (`{}` and `{"system_prompt": "x"}`),
  when `_load_openai_settings_from_env()` and `load_application_config()` run, then each model
  equals `OpenAIConfig.model_fields[<field>].default` (compared with the field default, never with
  a literal).

**Explicit values are untouched**

- AC6 (pin): Given `OPENAI_SETTINGS` naming `vision_model` and `caption_model` (cases: two retiring
  ids, and two other ids), when the config loads, then both are used unchanged.
- AC7 (pin): Given `OPENAI_SETTINGS` with `vision_model` or `caption_model` set to `null` or `""`,
  when `load_application_config()` runs, then it raises `pydantic.ValidationError`.
- AC8 (pin): Given an orchestrator AI payload carrying both models, when
  `apply_orchestrator_ai_to_openai_cfg` applies it to `OpenAIConfig()`, then both are used
  unchanged.
- AC9 (red): Given an orchestrator AI payload that omits one model (each in turn), when it is
  applied to `OpenAIConfig()`, then the omitted one is `gpt-6-luna` and the other is the payload's.

**Request shape on the defaults**

- AC10 (red): Given `VisionAnalyzerOpenAI` built from `OpenAIConfig` with no model argument and a
  fake client, when `analyze` runs, then the one request carries `reasoning_effort="low"` and
  `max_completion_tokens == analyzer.max_completion_tokens + REASONING_TOKEN_HEADROOM`, and no
  `max_tokens` and no `temperature`.
- AC11 (red): Given `CaptionGeneratorOpenAI` built from `OpenAIConfig` with no model argument and
  a fake client, when `generate_multi` runs for telegram and email, then the one request carries
  `reasoning_effort="none"`, `temperature`, and `max_completion_tokens`, and no `max_tokens`,
  `frequency_penalty` or `presence_penalty`.

**Benchmark script**

- AC12 (red): Given `scripts/vision_token_benchmark.py` loaded by file path, with
  `OPENAI_VISION_MODEL` and `OPENAI_CAPTION_MODEL` unset, when `_build_arg_parser().parse_args([])`
  runs, then `vision_model` and `caption_model` equal the `OpenAIConfig` field defaults; and with
  both variables set, then they equal the variables.
- AC13 (red): Given a fake client, when the script's `_call_openai` runs for a model, then the
  client receives exactly one request, equal to `build_vision_request(model, messages,
  MAX_COMPLETION_TOKENS)`; and when that request raises `TypeError`, then the error propagates
  after that one request, with no retry.
- AC14 (red): Given `publisher_v2/src/**/*.py` and `scripts/**/*.py`, when they are searched for
  a retiring id, then the only hits are the two price-table rows in `tools/catalog.py` and the
  PUB-095 comment in `services/ai.py` (matched by file and line text, not line number). This
  covers the benchmark's docstring and argument defaults.

**Documentation**

- AC15 (red): Given `CONFIGURATION.md` section 3, when it is read, then it holds an upgrade note
  that names `gpt-6-luna` as both defaults, says explicitly configured models are unaffected,
  warns that a default-reliant catalog re-analyses on its next sync, and shows a pin example as an
  `OPENAI_SETTINGS=` line whose JSON parses and names both `vision_model` and `caption_model`.
- AC16 (red): Given `CONFIGURATION.md` without section 2.3, when it is searched, then there is no
  retiring id and no sentence requiring model names to start with `gpt-4`.
- AC17 (red): Given the `OPENAI_SETTINGS` row of the section 8.2 table in `CONFIGURATION.md`, when
  its Required cell is read, then it starts with `Yes`; and the section 8.3 minimal example sets
  `OPENAI_SETTINGS`.
- AC18 (red): Given section 1 of `AI_PROMPTS_AND_MODELS.md`, section 1 of `OPENAI_PRICING.md` and
  `dotenv.v2.example`, when they are read, then each names `gpt-6-luna`, and no line in them
  calls a retiring id a default or recommends one (`dotenv.v2.example` holds no retiring id at
  all; `OPENAI_PRICING.md` keeps its price rows in section 2).
- AC19 (red): Given the README env example, when it loads through the real loader, then both
  models are `gpt-6-luna` (the existing README loader test, with its literals updated).
- AC20 (pin): Given every `OPENAI_SETTINGS=` example in `README.md`, `dotenv.v2.example` and
  `CONFIGURATION.md`, when its JSON is parsed, then none holds an `api_key` key.

**Gates and issues**

- AC21: Given the change, when the quality gates run, then format, lint, mypy and the full test
  suite (random order) pass with coverage at or above 85% overall and 80% on the touched modules.
- AC22: Given this item ships, its PR closes no issues. No GitHub issue tracks it (open and closed
  issues searched on 2026-12-18 for the four model ids, "default model" and "PUB-129").
  #287, #283 and #280 are related and are **not** closed by this item.

## Priority Assessment

| Criterion | Score (1-5) | Notes |
|-----------|-------------|-------|
| User impact | 3 | Default-reliant env-first deployments, local runs and harness scripts; orchestrated production is not affected while the orchestrator sends both models |
| Operational necessity | 4 | Fixed external date; after it, a default-configured run cannot analyse or caption |
| Tech debt reduction | 3 | One home for the model defaults; four stale doc passages corrected |
| Strategic alignment | 4 | Defaults match what production runs |
| Effort | 1 | Two fields, one loader helper, one script, five tests, four docs |
| Risk | 2 | Behaviour change for anyone on the defaults; request shape already live in production |

Score (3 + 4 + 3 + 4) / (1 + 2) = 4.7. P1 with a deadline of 2027-01-14.

## Implementation Notes

- **Decided in hardening: constants, read by the loader.** `config/schema.py` gets
  `DEFAULT_VISION_MODEL = "gpt-6-luna"` and `DEFAULT_CAPTION_MODEL = "gpt-6-luna"` beside
  `OpenAIConfig`, used as the two field defaults. `_load_openai_settings_from_env` keeps its
  return shape and becomes `parsed.get("vision_model", DEFAULT_VISION_MODEL)` (and the same for
  caption). Not chosen: omitting the keys. It would change the helper's return shape, which
  `load_application_config` and several tests index directly, and the natural "pass only when not
  None" form would turn an explicit `null` into a silent default (AC7 pins that it still fails).
  Do not widen this to the other restated defaults: that is PUB-057 step 7, which wants
  `OpenAIConfig.model_validate` over the whole blob.
- `scripts/vision_token_benchmark.py` already imports from `publisher_v2.config.schema` (line 47)
  and imports the two constants from there. Argument parsing moves into `_build_arg_parser()`,
  which returns the `ArgumentParser` and which `main()` calls; nothing else in `main()` changes.
  `_call_openai` passes `**build_vision_request(model, messages, MAX_COMPLETION_TOKENS)` to the
  client and loses its `except TypeError` retry (production dropped the same retry; the retry
  would re-send `temperature` and `max_tokens` to a reasoning model). Its caption call goes
  through `CaptionGeneratorOpenAI.generate_with_sd`, which PUB-095 already adapts.
- Tests load the script by file path with `importlib.util.spec_from_file_location`, as
  `test_caption_eval_script.py` does. Importing it runs `load_dotenv()`; `conftest.py` rebinds
  `dotenv.load_dotenv` to an explicit-path-only version before any test module imports it, so no
  workspace `.env` is read. Tests never call `main()` (it builds a real `AsyncOpenAI` from
  `OPENAI_API_KEY`) and delete `OPENAI_API_KEY`, `OPENAI_VISION_MODEL` and `OPENAI_CAPTION_MODEL`
  with `monkeypatch` before parsing.
- **Decided in hardening: `test_vision_completion_type_error_is_not_retried` asserts the adapted
  request.** The test is about retries, not models. Its last assertion becomes
  `fake.calls[0] == build_vision_request(analyzer.model, fake.calls[0]["messages"],
  analyzer.max_completion_tokens)`: exactly the request production builds, for whatever model the
  analyzer has. Not chosen: pinning `vision_model="gpt-4o"` (puts a retiring id in the test and
  moves it off the default path) or asserting `max_completion_tokens` by hand (copies the headroom
  arithmetic).
- The README example stays explicit, with both ids changed to `gpt-6-luna`, so it doubles as the
  pin example; `test_the_readme_env_example_loads_through_the_real_loader` changes its two
  literals to match.
- Section 3 of `CONFIGURATION.md` is rewritten as `OPENAI_SETTINGS` JSON. It says the API key is
  the flat `OPENAI_API_KEY` variable and never a key in the JSON, that a legacy `model` key is
  ignored (so an operator who set one was already on the defaults), that vision quality against
  `gpt-4o` was not measured, and points to `OPENAI_PRICING.md` for prices. It carries the upgrade
  note of AC15. Section 4 changes only the value on line 384.
- The schema field descriptions (`schema.py:91`, `95`) name the old ids and need the same edit as
  the defaults.

## Risks

- **Ordering with PUB-134.** The nightly caption eval runs on the built-in defaults and PUB-134
  pins no model, so merging this item moves the nightly's writer and judge to `gpt-6-luna`. It then
  scores `gpt-6-luna` captions against bars derived from `gpt-4o-mini` runs. This does not turn a
  green nightly red: the nightly already misses three of ten bars (run of 2026-12-18). PUB-134
  Phase A (platforms, provenance, failure detail) merges before or after this item. PUB-134
  Phase B re-derives the bars from `gpt-6-luna` runs and needs this item on `main` first.
- **Vision quality against `gpt-4o`.** Not measured (see Replacement Models). Mitigation: an
  operator who needs a different vision model sets `vision_model`; nothing else changes.
- **Deadline.** The change must be released, not only merged, before 2027-01-14 for any
  deployment that tracks releases.
- **Stale judge calibration.** `--calibrate` / `--judge` default to the vision model, so their
  default judge changes with it. Production's best-of-three judge already runs on `gpt-6-luna`
  (`docs_v2/roadmap/archive/PUB-105_best-of-n-captions.md:134`), so the harness moves towards
  production, not away from it.

## Related

- `docs_v2/roadmap/PUB-095_reasoning-model-requests.md`: request shape and the model comparison.
- PUB-134 (nightly caption eval, spec on branch `feat/pub-134-nightly-eval-models`): pins no
  model and leaves the nightly on these defaults. Its Phase B (bars re-derived from `gpt-6-luna`
  runs) depends on this item; its Phase A does not.
- [PUB-131](../PUB-131_image-catalog-batch-backfill.md): lists PUB-129 as the owner of the local
  defaults; source of the vision measurements.
- [PUB-057](../PUB-057_configuration-consolidation.md) step 7 and
  [#287](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/287): every loader default
  defined once. Not closed here.
- [#283](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/283),
  [#280](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/280): benchmark and
  single-platform caption path cleanups. Not closed here.
- dhirmadi/platform-orchestrator #270: platform-wide models moved to `gpt-6-luna`.

## Change Log

- 2026-12-05: Drafted. Noted the effect of new defaults on the nightly quality bars and the stale
  model-name rule in the docs.
- 2026-12-05: Owner decisions recorded: `gpt-6-luna` for both defaults; re-baseline the nightly
  only on a real miss.
- 2026-12-18: First tracked version. Every claim re-checked against `origin/main` at `087c9e1`.
  Added: the orchestrated-tenant fallback path, the benchmark's hand-built request, the loader
  literals as a single-home requirement (AC3), the affected tests with a measured count, the
  backward-compatibility statement, the doc line list, and the issue-closing AC. Effort raised
  from XS to S for the benchmark request and the doc rewrite. Nightly work now belongs to PUB-134.
- 2026-12-18: Fast-forwarded to `34fb5c0` (adds `OPENAI_PRICING.md`): line references refreshed,
  `OPENAI_PRICING.md` section 1 added to scope, the "no price figures" statement corrected. PUB-134
  statements corrected: it pins no model, so this item moves the nightly to `gpt-6-luna`; PUB-134
  Phase B depends on this item, Phase A does not; the nightly is already red on scoring.
- 2026-12-18: Spec hardened for Claude Code handoff (independent architect and security reviews;
  see the handoff's hardening report). Criteria split to one behaviour each (AC1 to AC22) and
  marked red or pin; both open calls settled (constants read by the loader; the type-error test
  asserts the adapted request); benchmark parser extraction and retry removal specified; catalog
  re-analysis added to Backward Compatibility; CHANGELOG moved to archive time, replaced by an
  upgrade note in `CONFIGURATION.md` (AC15); AC12 reworded to close no issues (now AC22).
