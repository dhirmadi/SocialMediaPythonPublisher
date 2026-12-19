# PUB-129 — Replace the Retiring Default OpenAI Models: Implementation Summary

**Status:** Implementation Complete (local branch `feat/pub-129-default-models`, not pushed)
**Date:** 2026-12-18

## Files Changed

Code:
- `publisher_v2/src/publisher_v2/config/schema.py` — `DEFAULT_VISION_MODEL` and
  `DEFAULT_CAPTION_MODEL` (both `gpt-6-luna`) beside `OpenAIConfig`, used as the two field
  defaults; field descriptions no longer recommend a model.
- `publisher_v2/src/publisher_v2/config/loader.py` — `_load_openai_settings_from_env` reads the two
  constants instead of repeating `gpt-4o` / `gpt-4o-mini`. Return shape unchanged.
- `scripts/vision_token_benchmark.py` — imports the constants; argument parsing moved into
  `_build_arg_parser()` (called by `main()`); `_call_openai` sends
  `build_vision_request(model, messages, MAX_COMPLETION_TOKENS)` once, with the `except TypeError`
  retry removed; docstring and help text name no model id.

Tests:
- `publisher_v2/tests/test_default_models.py` — new; 18 test functions (26 cases).
- Five existing tests changed; see below.

Docs:
- `docs_v2/05_Configuration/CONFIGURATION.md` — §3 rewritten as `OPENAI_SETTINGS` JSON with the
  defaults, the upgrade note (explicit settings unaffected, pin example, catalog re-analysis,
  2027-01-14), the flat `OPENAI_API_KEY` rule, the ignored legacy `model` key and a pointer to
  `OPENAI_PRICING.md`; November 2025 cost tables removed. §4: `sd_caption_model` value only.
  §5: the `gpt-4`/`gpt-3.5`/`o1`/`o3` prefix rule replaced by the real shape rule. §8.2:
  `OPENAI_SETTINGS` required. §8.3: minimal example sets `OPENAI_SETTINGS={}`.
- `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md` — §1 rewritten for `gpt-6-luna` defaults and the
  PUB-095 request shape.
- `docs_v2/07_AI/OPENAI_PRICING.md` — §1: `gpt-6-luna` is the built-in default; `gpt-4o` /
  `gpt-4o-mini` retire 2027-01-14 and apply only when configured. §3: one stale sentence about the
  removed per-1K figures replaced.
- `dotenv.v2.example` — defaults `gpt-6-luna`; the custom-models example uses placeholders.
- `README.md` — example `OPENAI_SETTINGS` names `gpt-6-luna` twice.

Roadmap: `PUB-129_plan.yaml`, this summary, README row status.

## Acceptance Criteria

All new tests are in `publisher_v2/tests/test_default_models.py` unless another file is named.

- [x] AC1 (red) — schema defaults are `gpt-6-luna` (test: `test_separate_models.py::test_defaults_when_no_model_specified`)
- [x] AC2 (red) — `OPENAI_SETTINGS='{}'` loads `gpt-6-luna` twice (test: `test_config_loader.py::test_load_config_default_models`)
- [x] AC3 (red) — one constant per setting, used as the field default (test: `test_schema_declares_one_default_per_model_setting`)
- [x] AC4 (red) — `loader.py` names no `gpt-` id (test: `test_env_loader_source_names_no_model_id`)
- [x] AC5 (pin) — settings without models resolve to the field defaults (test: `test_openai_settings_without_models_resolve_to_the_field_defaults`)
- [x] AC6 (pin) — explicit models unchanged, retiring ids included (test: `test_explicit_models_in_openai_settings_are_used_unchanged`)
- [x] AC7 (pin) — `null` / `""` still raise `ValidationError` (test: `test_null_or_empty_model_in_openai_settings_still_fails_validation`)
- [x] AC8 (pin) — orchestrator models override the defaults (test: `test_orchestrator_models_override_the_schema_defaults`)
- [x] AC9 (red) — an omitted orchestrator model falls back to `gpt-6-luna` (test: `test_orchestrator_payload_missing_a_model_falls_back_to_gpt_6_luna`)
- [x] AC10 (red) — default vision request: effort `low`, adapted cap, no `max_tokens` / `temperature` (test: `test_default_analyzer_sends_the_reasoning_vision_request`)
- [x] AC11 (red) — default multi-caption request: effort `none`, temperature kept, no penalties (test: `test_default_generator_sends_the_effort_none_multi_caption_request`)
- [x] AC12 (red) — benchmark defaults and env overrides (tests: `test_benchmark_model_arguments_default_to_the_schema_defaults`, `test_benchmark_model_environment_variables_override_the_defaults`)
- [x] AC13 (red) — benchmark sends `build_vision_request` once and does not retry `TypeError` (tests: `test_benchmark_vision_call_sends_the_built_vision_request_once`, `test_benchmark_vision_call_does_not_retry_on_type_error`)
- [x] AC14 (red) — only the price rows and the PUB-095 comment name a retiring id (test: `test_only_the_price_table_and_the_pub_095_comment_name_a_retiring_model`)
- [x] AC15 (red) — upgrade note in `CONFIGURATION.md` §3 (test: `test_configuration_doc_has_an_upgrade_note_for_the_new_defaults`; "explicit settings unaffected" wording review-checked by `code-reviewer`)
- [x] AC16 (red) — no retiring id or prefix rule outside §2.3 (test: `test_configuration_doc_names_no_retiring_model_outside_the_removed_ini_section`)
- [x] AC17 (red) — `OPENAI_SETTINGS` required; §8.3 sets it (test: `test_configuration_doc_marks_openai_settings_required`)
- [x] AC18 (red) — AI, pricing and env-example docs name `gpt-6-luna` as default (test: `test_ai_pricing_and_env_example_docs_name_gpt_6_luna_as_the_default`)
- [x] AC19 (red) — README example loads with `gpt-6-luna` (test: `test_docs_commands.py::test_the_readme_env_example_loads_through_the_real_loader`)
- [x] AC20 (pin) — no `OPENAI_SETTINGS` example holds `api_key` (test: `test_no_openai_settings_example_holds_an_api_key`)
- [x] AC21 — gates green (below)
- [x] AC22 — closes no issues; #287, #283, #280 related, not closed

The `code-reviewer` re-ran the new and changed tests against the pre-implementation source: 18
failed and 13 passed, matching the handoff's red/pin column exactly.

## Existing Tests Changed

All five are listed in the handoff and change because the spec changes the behaviour they assert:

1. `test_separate_models.py::test_defaults_when_no_model_specified` — asserted `gpt-4o` /
   `gpt-4o-mini`; the defaults are now `gpt-6-luna` (AC1).
2. `test_config_loader.py::test_load_config_default_models` — same, for `OPENAI_SETTINGS='{}'`
   (AC2).
3. `config/test_loader_env_helpers.py::TestLoadOpenAISettingsFromEnv::test_parses_minimal_config`
   — asserted the loader's own literals; now compares with the `OpenAIConfig` field defaults
   (single home). Its `sd_caption_enabled` assertion is kept.
4. `test_ai_error_paths.py::test_vision_completion_type_error_is_not_retried` — asserted
   `max_tokens`, which a reasoning model does not get; its last line now asserts the request equals
   `build_vision_request(...)` for the analyzer's model. One-call and `TypeError`-chain assertions
   kept.
5. `test_docs_commands.py::test_the_readme_env_example_loads_through_the_real_loader` — its two
   literals follow the README example (AC19).

No other existing test changed, and no other test turned red at any point.

## Test Results

```
uv run pytest -q --cov --cov-report=term-missing   (Using --randomly-seed=1503264782)
2601 passed, 2 skipped, 29 deselected in 104.21s
```

Baseline before the change (`34fb5c0`): 2575 passed, 2 skipped.

## Quality Gates

- Format (`ruff format --check .`): ✅ 311 files already formatted
- Lint (`ruff check .`): ✅
- Type check (`mypy publisher_v2/src --ignore-missing-imports`): ✅ 74 source files
- Tests: ✅ 2601 passed, 0 failed, random order (seeds 1503264782; also green under 3729619723,
  1552122612, 67509251)
- Coverage: ✅ 94.53% overall; `config/loader.py` 95%, `config/schema.py` 99%. `scripts/` is
  outside the measured tree.

## Subagent Verdicts

- `test-engineer` (Red): 18 red for the right reason, 13 pins, no collateral (seed 498357353).
- `developer` (Green): all targets green, no test edited.
- `code-reviewer`: PASS WITH NITS — no blockers; traceability exact; nits on one pricing row
  (applied), bash-labelled `.env` blocks (left; §8.3/§8.4 use the same convention) and the stale
  "Last Updated" date in `AI_PROMPTS_AND_MODELS.md` (outside §1; left).
- `security-auditor`: PASS — no secret, logging, auth, preview or async issue; no test can make a
  live call or read a real `.env`.

## Linked Issues

None closed (AC22). #287, #283 and #280 are related and stay open.

## Deviations and Decisions

1. **AC16 test narrowed after Red (test bug).** The handoff said "no `must start with`" in the
   doc outside §2.3; that also matched the unrelated `sk-` and `/` rules, and the first Green pass
   reworded those lines to get past it. The test was wrong (wider than AC16), so the test engineer
   narrowed it to the model-name prefix rule (`MODEL_PREFIX_RULE`) and the developer restored the
   three lines. The matcher still catches the original rule.
2. **AC13 success test also runs on `gpt-6-luna` by name.** Run only on the field default, it would
   have passed before the change (for `gpt-4o`, `build_vision_request` returns exactly the old
   shape). It loops over `{field default, "gpt-6-luna"}`; after the change that is one model.
3. **Handoff wording on existing test 3.** The handoff said tests 1 to 3 fail until Green; test 3,
   rewritten to compare with the field default, is model-agnostic and passed throughout. The change
   itself is as specified.
4. **Pin examples use placeholders.** AC16 forbids retiring ids outside §2.3, so the upgrade note's
   pin example is `{"vision_model": "<vision model id>", "caption_model": "<caption model id>"}`;
   §3 also shows a concrete `gpt-6-luna` example. `dotenv.v2.example`'s custom-models example uses
   the same placeholders (a first draft suggested `gpt-6-sol`, twenty times luna's price, and was
   replaced).
5. **`OPENAI_PRICING.md` §3:** one sentence outside the spec's §1 scope changed, because it described
   the per-1K tables this item removes.
6. **No `CHANGELOG.md` edit** (spec Out of scope; archive time). Entry text, ready to paste under
   `## [Unreleased]`:

   ```markdown
   ### Changed - PUB-129: New Default OpenAI Models
   - **Defaults:** with no model configured, vision and captions both run on `gpt-6-luna` (vision at reasoning effort `low`, captions at `none`). `gpt-4o` and `gpt-4o-mini`, the old defaults, shut down on 2027-01-14
   - **Unaffected:** an explicit `vision_model`, `caption_model` or `sd_caption_model` in `OPENAI_SETTINGS` or from the orchestrator is used as given
   - **To pin a model:** `OPENAI_SETTINGS={"vision_model": "<id>", "caption_model": "<id>"}`
   - **Image catalog:** a deployment on the old vision default re-analyses every catalogued image on its next sync, unless `vision_model` is pinned
   - **Single home:** both defaults live in `config/schema.py`; the env loader and `scripts/vision_token_benchmark.py` read them. The benchmark now sends the production vision request shape
   - **Docs:** `CONFIGURATION.md` §3 rewritten for `OPENAI_SETTINGS`; the stale `gpt-4` model-name rule and November 2025 cost tables removed
   ```

## Not Verified

- No live OpenAI call was made (by design). `gpt-6-luna`'s live behaviour rests on PUB-095 and
  PUB-131's measurements; vision quality against `gpt-4o` remains unmeasured (spec, Risks).
- The benchmark was not run end to end.
- Pre-existing, outside this item: a malformed OpenAI key is echoed in pydantic's
  `ValidationError` text although `schema.py`'s docstring says otherwise (security review during
  hardening). Recommended as a separate issue.
