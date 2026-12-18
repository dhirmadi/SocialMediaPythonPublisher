# Implementation Handoff: PUB-129 — Replace the Retiring Default OpenAI Models

**Hardened:** 2026-12-18
**Status:** Ready for implementation

## For Claude Code

### Test-first targets

New test file: `publisher_v2/tests/test_default_models.py`. It does not exist on `main` at
`34fb5c0`; run `ls publisher_v2/tests/test_default_models.py` before creating it and expect
`create mode` in the commit stat. Every new function name below was checked against
`publisher_v2/tests/` on 2026-12-18 and is unused.

**Red / pin.** A *red* test must fail on an assertion (or a missing name) before the
implementation. A *pin* test guards behaviour that already holds; it passes when written, and the
test engineer reports it to the lead as a pin instead of treating the pass as a defect.

**Imports in the new file.** `DEFAULT_VISION_MODEL`, `DEFAULT_CAPTION_MODEL` and the script's
`_build_arg_parser` do not exist yet. Import or look them up **inside** the test functions that
need them (for example `getattr(schema, "DEFAULT_VISION_MODEL")`), never at module level, so the
pins in the same file still collect and pass during Red.

| AC | Kind | Test file | Test name (exact function) |
|----|------|-----------|----------------------------|
| AC1 | red | `publisher_v2/tests/test_separate_models.py` (existing, literals updated) | `test_defaults_when_no_model_specified` |
| AC2 | red | `publisher_v2/tests/test_config_loader.py` (existing, literals updated) | `test_load_config_default_models` |
| AC3 | red | `publisher_v2/tests/test_default_models.py` | `test_schema_declares_one_default_per_model_setting` |
| AC4 | red | same | `test_env_loader_source_names_no_model_id` |
| AC5 | pin | same | `test_openai_settings_without_models_resolve_to_the_field_defaults` (parametrised: `{}`, `{"system_prompt": "x"}`) |
| AC6 | pin | same | `test_explicit_models_in_openai_settings_are_used_unchanged` (parametrised: `gpt-4o`/`gpt-4o-mini`, `gpt-4.1`/`gpt-4.1-mini`, `gpt-6-sol`/`gpt-6.1-terra`) |
| AC7 | pin | same | `test_null_or_empty_model_in_openai_settings_still_fails_validation` (parametrised: each field × `null`, `""`) |
| AC8 | pin | same | `test_orchestrator_models_override_the_schema_defaults` |
| AC9 | red | same | `test_orchestrator_payload_missing_a_model_falls_back_to_gpt_6_luna` (parametrised: omit vision, omit caption) |
| AC10 | red | same | `test_default_analyzer_sends_the_reasoning_vision_request` |
| AC11 | red | same | `test_default_generator_sends_the_effort_none_multi_caption_request` |
| AC12 | red | same | `test_benchmark_model_arguments_default_to_the_schema_defaults` |
| AC12 | red | same | `test_benchmark_model_environment_variables_override_the_defaults` |
| AC13 | red | same | `test_benchmark_vision_call_sends_the_built_vision_request_once` |
| AC13 | red | same | `test_benchmark_vision_call_does_not_retry_on_type_error` |
| AC14 | red | same | `test_only_the_price_table_and_the_pub_095_comment_name_a_retiring_model` |
| AC15 | red | same | `test_configuration_doc_has_an_upgrade_note_for_the_new_defaults` |
| AC16 | red | same | `test_configuration_doc_names_no_retiring_model_outside_the_removed_ini_section` |
| AC17 | red | same | `test_configuration_doc_marks_openai_settings_required` |
| AC18 | red | same | `test_ai_pricing_and_env_example_docs_name_gpt_6_luna_as_the_default` |
| AC19 | red | `publisher_v2/tests/test_docs_commands.py` (existing, literals updated) | `test_the_readme_env_example_loads_through_the_real_loader` |
| AC20 | pin | `publisher_v2/tests/test_default_models.py` | `test_no_openai_settings_example_holds_an_api_key` |
| AC21 | quality gates | — | no test |
| AC22 | review-checked (PR body) | — | no test |

### What each new test asserts (so the Red phase can write it from this alone)

- **AC3**: `schema.DEFAULT_VISION_MODEL == schema.DEFAULT_CAPTION_MODEL == "gpt-6-luna"`;
  `OpenAIConfig.model_fields["vision_model"].default == schema.DEFAULT_VISION_MODEL`, same for
  caption.
- **AC4**: `"gpt-" not in Path(loader.__file__).read_text()`.
- **AC5**: with `valid_env_vars`-style env (copy the env set-up of `test_config_loader.py`'s
  `valid_env_vars` fixture into the new file or reuse `env_first_config` from `conftest.py`; do not
  import a fixture from another test module), set `OPENAI_SETTINGS` to the case; assert
  `_load_openai_settings_from_env()[f]` and `getattr(load_application_config().openai, f)` both
  equal `OpenAIConfig.model_fields[f].default` for `f` in `vision_model`, `caption_model`.
- **AC6**: both explicit values come back unchanged from `load_application_config()`.
- **AC7**: `pytest.raises(pydantic.ValidationError)` around `load_application_config()`.
  Verified 2026-12-18: today's loader raises exactly that for `{"vision_model": null}` and
  `{"caption_model": ""}`.
- **AC8 / AC9**: `OrchestratorAI(credentials_ref="cred:openai", vision_model=..., caption_model=...)`
  (from `publisher_v2.config.orchestrator_models`), applied with
  `apply_orchestrator_ai_to_openai_cfg(ai, cfg)` to `cfg = OpenAIConfig()`. Pattern:
  `test_vision_cost_optimization.py::test_ac19_absent_vision_fields_keep_defaults`. Use made-up ids
  such as `"vision-x"` / `"caption-y"` for the payload values.
- **AC10**: `fake = fake_openai(script=[default_vision_payload(1, {})])`;
  `VisionAnalyzerOpenAI(openai_config())` (no model override);
  `await analyzer.analyze("http://tmp-url")`; assert on `fake.calls[0]`: `reasoning_effort == "low"`,
  `max_completion_tokens == analyzer.max_completion_tokens + REASONING_TOKEN_HEADROOM`,
  `"max_tokens" not in call`, `"temperature" not in call`. Pattern:
  `test_ai_reasoning_models.py::test_vision_on_luna_uses_low_effort_and_completion_cap`.
- **AC11**: `CaptionGeneratorOpenAI(openai_config())`, `generate_multi(analysis, {"telegram": ...,
  "email": ...})` with a scripted JSON reply; assert `reasoning_effort == "none"`, `"temperature" in
  call`, `"max_completion_tokens" in call`, and none of `max_tokens`, `frequency_penalty`,
  `presence_penalty`. Pattern:
  `test_ai_reasoning_models.py::test_generate_multi_on_luna_uses_none_effort_keeps_temperature`.
- **AC12**: load the script with `importlib.util.spec_from_file_location("vision_token_benchmark",
  REPO_ROOT / "scripts" / "vision_token_benchmark.py")` (pattern: `test_caption_eval_script.py`
  `_module()`). `monkeypatch.delenv` `OPENAI_API_KEY`, `OPENAI_VISION_MODEL`,
  `OPENAI_CAPTION_MODEL` (`raising=False`) **before** building the parser, because the defaults are
  read from the environment when the parser is built. Default case: `parse_args([])` gives the two
  `OpenAIConfig` field defaults. Env case: set both variables to made-up ids, build the parser,
  `parse_args([])` gives them.
- **AC13**: call the script's `_call_openai(fake, model, "sys", "user", "data:image/jpeg;base64,AA",
  "low")` with a `FakeOpenAI` (from `caption_pipeline_fakes`) passed directly as the client, for
  `model` = the vision field default. Success case: script `[default_vision_payload(1, {})]`;
  `len(fake.calls) == 1` and `fake.calls[0] == build_vision_request(model,
  fake.calls[0]["messages"], mod.MAX_COMPLETION_TOKENS)`. TypeError case: script
  `[TypeError("x"), default_vision_payload(1, {})]`; `pytest.raises(TypeError)` and
  `len(fake.calls) == 1`.
- **AC14**: walk `publisher_v2/src/**/*.py` and `scripts/**/*.py` (skip `__pycache__`), collect
  `(relative path, line.strip())` for each line matching `gpt-4o|gpt-4\.1`; assert the set equals
  exactly three entries: the two `tools/catalog.py` price rows (`"gpt-4o-mini": (0.15, 0.60),` and
  `"gpt-4o": (2.50, 10.00),`) and the `services/ai.py` comment that starts
  `# PUB-095: reasoning models (gpt-6-luna replaces gpt-4o-mini`.
- **AC15**: slice `CONFIGURATION.md` from the line starting `## 3.` to the line starting `## 4.`.
  Assert it contains `gpt-6-luna`, the word `catalog`, and at least one line that, after stripping
  and an optional leading `OPENAI_SETTINGS=` with surrounding single quotes removed, parses as JSON
  with both `vision_model` and `caption_model` keys. The wording "explicitly configured models are
  unaffected" is review-checked.
- **AC16**: remove the slice from the line starting `### 2.3` to the line starting `## 3.`; assert
  no `gpt-4o|gpt-4\.1` match and no `must start with` in the remainder.
- **AC17**: the line matching `^\| \`OPENAI_SETTINGS\` \|` in the section 8.2 table has a third
  cell that starts with `Yes`; the slice from `### 8.3` to `### 8.4` contains `OPENAI_SETTINGS=`.
- **AC18**: `AI_PROMPTS_AND_MODELS.md` slice `## 1.` to `## 2.`, `OPENAI_PRICING.md` slice `## 1.`
  to `## 2.`, and the whole `dotenv.v2.example`: each contains `gpt-6-luna`; in each, no line
  matching `gpt-4o|gpt-4\.1` also contains `default` or `recommend` (case-insensitive);
  `dotenv.v2.example` has no `gpt-4o|gpt-4\.1|gpt-3\.5|gpt-4-vision` match at all.
- **AC20**: every line in `README.md`, `dotenv.v2.example` and `CONFIGURATION.md` containing
  `OPENAI_SETTINGS=`: strip a leading `#`, whitespace, shell prefixes such as
  `heroku config:set `, the `OPENAI_SETTINGS=` prefix, surrounding single quotes and a trailing
  ` -a ...`; where the rest parses as a JSON object, assert `"api_key" not in it`. Assert at least
  three lines parsed (so the test cannot pass vacuously).

### Existing tests that must change (and why)

All four are spec-driven: the spec changes the behaviour they assert. Record each in the summary.

1. `publisher_v2/tests/test_separate_models.py::test_defaults_when_no_model_specified`: asserts
   `gpt-4o` / `gpt-4o-mini`. Becomes `gpt-6-luna` twice (it is AC1's test).
2. `publisher_v2/tests/test_config_loader.py::test_load_config_default_models`: same, for
   `OPENAI_SETTINGS='{}'` (AC2's test).
3. `publisher_v2/tests/config/test_loader_env_helpers.py::TestLoadOpenAISettingsFromEnv::test_parses_minimal_config`:
   asserts the helper's literals. Compare with `OpenAIConfig.model_fields[...].default` instead
   (single home, AC5); keep its `sd_caption_enabled` assertion.
4. `publisher_v2/tests/test_ai_error_paths.py::test_vision_completion_type_error_is_not_retried`:
   its last line asserts `max_tokens`, which a reasoning model does not get. Replace only that line
   with `assert fake.calls[0] == build_vision_request(analyzer.model, fake.calls[0]["messages"],
   analyzer.max_completion_tokens)` (import `build_vision_request` from
   `publisher_v2.services.ai`). Keep the one-call and `TypeError`-in-chain assertions. Hardening
   decision; see the spec's Implementation Notes.
5. `publisher_v2/tests/test_docs_commands.py::test_the_readme_env_example_loads_through_the_real_loader`
   (lines 261-262): its two literals become `"gpt-6-luna"` once the README example changes (AC19).

The Red phase updates tests 1 to 3 (they then fail until Green). Test 4's new assertion holds
before and after the change (it is model-agnostic); without the update it turns red at Green. Test 5 changes with the README edit. The baseline count
(4 of 2,575 red under an in-memory flip) did not change the loader literals, so the Green phase
re-runs the full suite and diagnoses any further red test under `.claude/rules/testing.md`; none
is adjusted without a recorded reason. Fixtures that pass a retiring id explicitly (for example
`test_ai_reasoning_models.py::test_gpt_4o_mini_*`, `config/test_orchestrator_runtime_config.py`)
stay as they are.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI (analyzer, generator) | `fake_openai` fixture installs `FakeOpenAI` as `publisher_v2.services.ai.AsyncOpenAI` | `conftest.py::fake_openai`; `caption_pipeline_fakes.py::openai_config`, `default_vision_payload` |
| OpenAI (benchmark) | Pass a `FakeOpenAI` instance as the `client` argument of `_call_openai`; never call `main()` or `_async_main` | `caption_pipeline_fakes.py::FakeOpenAI` |
| Environment / `.env` | `monkeypatch.setenv` / `delenv`; `conftest.py` already rebinds `dotenv.load_dotenv` to explicit-path-only, so importing the script reads no `.env` | `conftest.py` (module-level rebind, `_isolate_env`) |
| Orchestrator | No HTTP: call `apply_orchestrator_ai_to_openai_cfg` on `OpenAIConfig()` with an `OrchestratorAI` | — |
| Docs | Read the files from the repository root with `Path.read_text()` | `test_docs_commands.py` uses `REPO_ROOT` |
| Dropbox, storage, publishers, web | Not touched | — |

### Files likely touched

| Area | Files to modify | Files to create |
|------|-----------------|-----------------|
| Config | `publisher_v2/src/publisher_v2/config/schema.py` (two constants, two defaults, two descriptions), `publisher_v2/src/publisher_v2/config/loader.py` (import and two `parsed.get` defaults) | — |
| Script | `scripts/vision_token_benchmark.py` (docstring lines 13-14, `_build_arg_parser`, `_call_openai`) | — |
| Tests | the five existing tests above | `publisher_v2/tests/test_default_models.py` |
| Docs | `docs_v2/05_Configuration/CONFIGURATION.md` (sections 3, 4 line 384, 5 line 405, 8.2 row, 8.3 example), `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` (section 1), `docs_v2/07_AI/OPENAI_PRICING.md` (section 1), `dotenv.v2.example` (85-86, 101), `README.md` (149) | — |
| Roadmap | `docs_v2/roadmap/README.md` status | `PUB-129_plan.yaml`, `PUB-129_summary.md` |

Not touched: `CHANGELOG.md` (archive time; the summary carries the entry text),
`scripts/caption_eval.py`, any workflow file, anything under `publisher_v2/tests/fixtures/captions/`,
PUB-134's files, `tools/catalog.py`.

### Facts the implementer needs (verified 2026-12-18 on `34fb5c0`)

- `schema.py:89-96`: the two fields and their descriptions; `schema.py:193-204` validates shape
  only (no prefix rule). Pydantic does not validate defaults, so `gpt-6-luna` is checked only when
  passed explicitly (the env loader always passes it).
- `loader.py:234-235`: the two literals; `loader.py:553-554` reads `openai_settings["vision_model"]`
  and `["caption_model"]`; `loader.py:560-563` passes them to `OpenAIConfig`; `loader.py:569`
  passes `model=None`. `loader.py` already imports from `publisher_v2.config.schema`.
- `source.py:563` builds `OpenAIConfig()`; `source.py:114-117` overwrites a model only when the
  payload value is truthy. Orchestrator values are assigned, not validated (no
  `validate_assignment`); unchanged by this item.
- `services/ai.py`: `_is_reasoning_model` (157), `_reasoning_request` (160-181),
  `build_vision_request` (491-500), `REASONING_TOKEN_HEADROOM = 2048`. Every production request
  path is already adapted; the benchmark's `_call_openai` (`vision_token_benchmark.py:167-208`) is
  the only hand-built one, with an `except TypeError` retry at 195-201.
- `vision_token_benchmark.py:52-53` runs `load_dotenv()` and `logging.basicConfig` at import;
  `main()` (456-) parses arguments inline and then runs live calls.
- `FakeOpenAI.calls` stores each `create(**kwargs)` dict; `FakeOpenAI.chat.completions` is the fake
  itself, so it can be passed straight to `_call_openai`.
- `tools/catalog.py:201-207` marks a row `outdated` when its `model_version` differs from
  `config.openai.vision_model` (documented in the spec's Backward Compatibility; no code change).
- The baseline suite on `34fb5c0`: 2,575 passed, 2 skipped.

### Non-negotiables for this item

- [ ] Each default is written once: the two constants in `schema.py`. The loader and the benchmark
      import them; no other file in `publisher_v2/src/` or `scripts/` names `gpt-6-luna` as a
      default.
- [ ] Config contract: only the value of an unset model changes. Key names, return shape of
      `_load_openai_settings_from_env`, `null`/`""` rejection, explicit values, orchestrator
      precedence, CLI flags and web endpoints stay as they are. Do not widen to
      `OpenAIConfig.model_validate` over the blob (PUB-057 step 7).
- [ ] No live OpenAI call: tests use `FakeOpenAI` only and never call the benchmark's `main()`.
- [ ] Secrets: no doc example puts `api_key` in `OPENAI_SETTINGS` (AC20); the docs say the key is
      the flat `OPENAI_API_KEY`. Do not log or wrap the `OpenAIConfig` `ValidationError`.
- [ ] Preview mode: unchanged; preview prints the two model names it already prints.
- [ ] Auth: not applicable.
- [ ] No model name added to `scripts/caption_eval.py` or any workflow file.
- [ ] `CHANGELOG.md` not edited (archive time).
- [ ] Coverage: ≥85% overall, ≥80% on `config/schema.py` and `config/loader.py`. `scripts/` is
      outside the measured source tree.
- [ ] Run the `security-auditor` subagent on the final diff (config loading changes).

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-129_retiring-default-models.md
```

## Hardening report

### Verdict: READY

Hardened in Claude Code on 2026-12-18 by following `.cursor/skills/product-harden/SKILL.md`. The
adversarial review ran as a fresh read-only subagent briefed with
`.cursor/agents/architect-reviewer.md`; a second fresh `security-auditor` subagent reviewed the
config-loading change. Both received the spec and the code, not the drafter's conclusions or this
handoff.

| Check | Result | Issues |
|-------|--------|--------|
| Structural completeness | ✅ | 22 ACs, above the checklist's flag of 20: the split was the architect's must-fix (one behaviour per test); 6 are doc checks, 2 are gate/review rows |
| AC testability | ✅ | Compound AC3, AC6, AC7 and AC9 split; benchmark parsing made observable |
| Coverage completeness | ✅ | Explicit `null`/`""`, orchestrator omission per field, TypeError path, api key in examples |
| TDD readiness | ✅ | Exact names, red/pin per row, assertion sketch per new test |
| Ambiguity check | ✅ | Both open calls settled; README example text fixed; CHANGELOG conflict resolved |
| Security & safety | ✅ | No secret, auth or preview surface; live-call risk in benchmark tests closed |
| Adversarial review | ✅ ran | Architect: 6 must-fix, 6 should-improve, 4 nice-to-have. Security: 0 blockers, 5 should-fix, 10 notes. Every must-fix and should-fix applied |

### Changes made after the reviews

- **CHANGELOG (architect must-fix 1):** moved out of the item; replaced by an upgrade note in
  `CONFIGURATION.md` section 3 (AC15). The summary carries the entry text for archive time.
- **Issue AC (must-fix 2):** reworded to close no issues (AC22), per the owner decision.
- **`OPENAI_PRICING.md` (must-fix 3):** added to the doc criterion (AC18).
- **Compound criteria split (must-fix 4):** AC1 to AC22, each with one behaviour.
- **Benchmark testability (must-fix 5, security S3):** `_build_arg_parser()` extraction; tests load
  the script by path, clear three env vars, never call `main()`.
- **README example (must-fix 6):** stays explicit, ids become `gpt-6-luna`.
- **Loader shape (should-improve 2, security S1):** constants read by the loader; AC7 pins that
  `null` and `""` still fail.
- **TypeError retry (should-improve 3, security S2):** removed from the benchmark; AC13 tests it.
- **Catalog re-analysis (security S4):** added to Backward Compatibility and to the upgrade note.
- **API key in examples (security S5):** AC20 and the section 3 wording.
- **Also applied:** ADR sentence; "five tests" no longer a closed list; Change Log entries;
  legacy `model` key documented as ignored; line 384 value-only edit; skill example and the
  benchmark's reported cap listed as out of scope; AC14 matched by line text; red/pin marks.

### Rejected or deferred

- **Security N1** (a malformed key is echoed by pydantic's `ValidationError`, and the
  `schema.py:180-183` docstring claims it is not): real, verified by the auditor with a fake value,
  pre-existing and outside this item. Recommended to the owner as a separate issue; not fixed here.
- **Security N2** (orchestrator values skip the model-name validator): pre-existing; no change.
- **Security N5** (the benchmark reports 512 as its cap while sending 512 + 2048): out of scope,
  left for #283.
- **Security N6** (PIL work inside `async def` in the benchmark): pre-existing script code.

### Outstanding (owner decision)

None. Both defaults are `gpt-6-luna` (owner decision 2026-12-05, confirmed 2026-12-18); no issue is
created.
