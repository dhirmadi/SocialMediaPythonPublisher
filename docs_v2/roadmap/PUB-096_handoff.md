# Implementation Handoff: PUB-096 — Let the Caption Prompt Carry the Whole Photo and the Whole Persona

**Hardened:** 2026-11-30
**Status:** Ready for implementation

## For Claude Code

### Test-first targets

New tests go in a new file, `publisher_v2/tests/test_ai_caption_prompt_limits.py` (checked 2026-11-30: no file
of that name exists). Budget tests stay where they are and are renamed in place.

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_ai_caption_prompt_limits.py` | `test_analysis_prose_includes_description_and_pose` |
| AC2 | same | `test_pub051_fixture_prose_carries_description` |
| AC3 | same | `test_analysis_prose_skips_whole_candidates_at_the_cap` |
| AC4 | same | `test_owner_persona_cut_ends_on_a_whole_sentence` |
| AC5 | same | `test_owner_persona_cut_falls_back_to_a_word_boundary` |
| AC6 | same | `test_owner_persona_short_or_redacted_is_preserved` |
| AC7 | same | `test_cut_at_boundary_cases` (parametrized) |
| AC8 | same | `test_caption_rules_do_not_mix_tenses` |
| AC9 | same | `test_caption_rules_defer_sentence_count_and_ending_mix_to_role` |
| AC10 | `publisher_v2/tests/test_ai_prompt_payload.py` | `test_a_tenant_persona_still_carries_the_banned_list`, `test_the_default_persona_carries_them_once` (existing, unchanged) |
| AC11 | `publisher_v2/tests/test_ai_prompt_payload.py` | `test_user_message_under_600_tokens_with_history_and_six_examples` (renamed from `…_under_500_tokens_…`), `test_ac3_holds_with_pub050_sampled_voice_examples` (bound 500 → 600), `test_heavy_tenant_user_message_stays_under_700_tokens` (renamed from `…_under_600_tokens`) |
| AC12 | — | Definition of Done: PR body states no rendered-prompt snapshot exists; budget tests and docs change instead |
| AC13 | — | Definition of Done: no new log, setting, stored value or code path; verified by review of the diff |
| AC14 | — | Definition of Done: `Closes #361` in the PR body |

**Red phase notes:**
- AC1–AC3 import `build_analysis_context` / `ANALYSIS_PROSE_MAX_CHARS` from `publisher_v2.services.ai` and
  build `ImageAnalysis` directly; AC2 reuses `_pub051_analysis` from `test_ai_prompt_payload.py` (import it,
  do not copy it).
- AC4–AC7 call `owner_persona_text(openai_config(system_prompt=...))` (`caption_pipeline_fakes.openai_config`)
  and `cut_at_boundary` directly. `cut_at_boundary` does not exist yet, so AC7 fails on import — that is the
  intended red. The AC7 table was checked against a reference implementation of the spec's rules on
  2026-11-30; every row holds.
- AC1 and AC3 give exact post-clean lengths; build the strings from plain words of those exact lengths (no
  trailing `.;,` and no injection markers, or the clean-up changes the length). AC1's expected length (579)
  and AC3's running totals were checked by arithmetic on 2026-11-30.
- AC8's second half needs the default caption system prompt as `AIService` builds it; reuse the setup in
  `test_the_default_persona_carries_them_once`.
- AC8–AC9 read `get_static_config().ai_prompts.caption.rules`. If a test clears the static-config cache,
  follow the pattern already used in `test_ai_prompt_payload.py`.
- AC11: change the bound and the name only; keep every existing presence assertion (voice examples, seed
  tags) and update the docstrings to cite PUB-096. Red: with only the cap raised and the old bounds, these
  tests fail (measured 536.5 > 500 and 632.5 > 600).

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| OpenAI | Not called by AC1–AC9 (pure functions and YAML). AC10–AC11 use the existing fake client. | `caption_pipeline_fakes.FakeOpenAI`, `_pub051_prompts` in `test_ai_prompt_payload.py` |
| Dropbox / R2 / Telegram / SMTP | None | — |

### Files likely touched

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| AI service | `publisher_v2/src/publisher_v2/services/ai.py` (`ANALYSIS_PROSE_MAX_CHARS`, `_analysis_prose`, `owner_persona_text`, new `cut_at_boundary` and `PERSONA_SANITIZE_MAX_CHARS`) | — |
| Prompts | `publisher_v2/src/publisher_v2/config/static/ai_prompts.yaml` (`caption.rules`, and "what happened" → "what happens" in `caption.system`) | — |
| Tests | `publisher_v2/tests/test_ai_prompt_payload.py` (three budget tests) | `publisher_v2/tests/test_ai_caption_prompt_limits.py` |
| Docs | `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md`, `docs_v2/roadmap/README.md` (status) | `PUB-096_plan.yaml`, `PUB-096_summary.md` |

### Non-negotiables for this item

- [ ] Preview mode: renders the same prompt as live; no new write, log event or setting.
- [ ] Security: the persona is sanitized (injection markers redacted, control characters and line breaks
  removed) over its **whole** length before it is cut: pre-cap at 20,000 characters, sanitize with
  `max_len=sys.maxsize` (never `len(collapsed)` — redaction grows the text), then `cut_at_boundary`. Analysis
  fields keep `_sanitize_analysis_field`.
- [ ] `caption.rules` stays appended once to every persona (#138); only the named sentences in `caption.rules`
  and `caption.system` change.
- [ ] `color_palette`, `tags` and `aesthetic_terms` stay out of the prose paragraph.
- [ ] Secrets / auth: N/A.
- [ ] Coverage: ≥80% on `services/ai.py`, ≥85% overall.
- [ ] Caption harness: after merge the operator compares 5 live runs of main vs branch (spec Success
  Metrics); not a CI gate.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-096_caption-prompt-limits.md
```
