# Implementation Handoff: PUB-132 — Reject an Unusable Vision Reply

**Hardened:** 2026-12-16 (Claude Code, owner-approved approach for #388; no Cursor harden pass)
**Status:** Ready for implementation
**Plan:** [PUB-132_plan.yaml](PUB-132_plan.yaml)

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_refusal_raises_refusal_category_after_one_call` |
| AC2 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_content_filter_raises_after_one_call` |
| AC3 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_length_finish_raises_length_whatever_the_content` (parametrized: empty, truncated JSON, complete JSON) |
| AC4 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_blank_content_raises_empty_reply` (parametrized: `None`, `""`, `"  "`) |
| AC5 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_reply_without_description_raises_empty_description` (parametrized: `[]`, `null`, `"x"`, `{}`, null/blank description) |
| AC6 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_non_json_twice_raises_json_decode_error_after_two_calls` |
| AC7 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_null_mood_becomes_empty_string_not_none_text` |
| AC8 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_refusal_text_never_reaches_error_or_logs` |
| AC9 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_vision_analysis_event_logs_category_as_error_type` |
| AC10 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_reply_without_refusal_or_finish_reason_attributes_still_parses` |
| AC11 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_fallback_success_adds_refused_primary_usage` |
| AC12 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_both_passes_refused_error_carries_combined_usage` |
| AC13 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_fallback_disabled_error_carries_primary_usage` |
| AC14 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_fallback_plain_error_keeps_primary_usage` |
| AC15 | `publisher_v2/tests/web/test_web_analyze_unusable_reply.py` | `test_analyze_refused_returns_500_and_writes_nothing` |
| AC16 | `publisher_v2/tests/web/test_web_analyze_unusable_reply.py` | `test_analyze_refused_meters_failed_vision_usage` |
| AC17 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_publish_without_overrides_fails_and_meters_usage` |
| AC18 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_publish_with_every_caption_supplied_continues_without_analysis` |
| AC19 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_publish_with_partial_overrides_fails` |
| AC20 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_transient_vision_failure_with_every_caption_still_fails` |
| AC21 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_preview_with_refused_vision_raises_without_side_effects` |
| AC23 | `publisher_v2/tests/test_workflow_vision_unusable_reply.py` | `test_preview_and_dry_publish_with_every_caption_have_no_side_effects` (parametrized: preview, dry_publish) |
| AC24 | `publisher_v2/tests/test_vision_unusable_reply.py` | `test_analysis_build_error_still_carries_usage` |
| AC22 | — | `Closes #388` in the PR body; checked at `/verify` |

All three test files are new (checked 2026-12-16: no file of these names exists). Create them; do not overwrite anything.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI | Scripted `FakeOpenAI`; extend `FakeCompletion` with keyword-only `refusal: str \| None = None` and `finish_reason: str \| None = "stop"`, set on the choice's `message.refusal` and the choice's `finish_reason`. `content` must accept `None`. Hand-rolled OpenAI fakes are forbidden by `test_suite_hygiene.py::test_no_hand_rolled_openai_fakes`. | `caption_pipeline_fakes.FakeOpenAI`, `FakeCompletion`, `fake_usage`; `fake_openai` fixture in `publisher_v2/tests/conftest.py`; `openai_config()`, `real_ai_service()` |
| Storage | In-memory fake that records sidecar writes | `caption_pipeline_fakes.BaseDummyStorage` / `SidecarStorage` |
| Publishers | Recording publisher; assert `publish()` calls and the `context` argument | `caption_pipeline_fakes.BaseDummyPublisher` / `ScriptedPublisher` |
| Usage meter | Recording fake with `emit` / `emit_all` | see `test_alt_text.py`, `web/test_web_service_coverage.py` for existing wiring |
| Web app | Real app wiring with a fake OpenAI | `web/conftest.py`, `web/test_per_platform_captions_real_app.py` patterns |
| Retry waits | Patch tenacity waits so retries do not sleep | see `test_vision_cost_optimization.py` (`patch_retry_wait`) |

### Files likely touched

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Exceptions | `publisher_v2/src/publisher_v2/core/exceptions.py` (`VisionReplyError`, `AIServiceError.usage`) | — |
| AI | `publisher_v2/src/publisher_v2/services/ai.py` (`_analyze_core` guard and null-safe fields; `analyze()` usage combining) | — |
| Workflow | `publisher_v2/src/publisher_v2/core/workflow.py` (vision call site ~:538-560) | — |
| Web | `publisher_v2/src/publisher_v2/web/service.py` (vision call site ~:960-968) | — |
| Tests | `publisher_v2/tests/caption_pipeline_fakes.py` (`FakeCompletion`) | the three test files above |

### Non-negotiables for this item

- [ ] Preview mode: unchanged gating; AC21 pins that a refused vision reply in preview writes nothing.
- [ ] Secrets: none touched.
- [ ] Model output never in logs or error text: refusal text and reply content are never logged or put in an exception message (AC8).
- [ ] Auth: no route or auth change. The Analyze route keeps `require_auth` + `require_admin`.
- [ ] Existing tests are not edited to pass. If one breaks, check it against this spec first (only AC3 deliberately changes PUB-051 AC8 behaviour for `finish_reason` `length`).
- [ ] Coverage: ≥80% on affected modules.

### Hardening notes

- Approach agreed with the owner in chat on 2026-12-16 after a reproduction on `origin/main`. Step 4 (AC18) goes beyond #388, which asked publish to fail; the owner chose to keep operator-captioned publishes working.
- A prototype of the guard alone left the existing suite unchanged (2320 passed; the same 4 failures as baseline, which are environment or scratch-copy artefacts and must be rechecked in this worktree).
