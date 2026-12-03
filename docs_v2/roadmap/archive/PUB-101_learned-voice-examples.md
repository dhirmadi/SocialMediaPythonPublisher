# PUB-101: Learn Voice Examples From the Captions the Owner Rewrote

| Field | Value |
|-------|-------|
| **ID** | PUB-101 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-03 |
| **Issue** | none filed: step 2 of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-100 (Done), PUB-050 (Done) |

**Verified:** PR [#373](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/373), merge commit `b1123de`, deployed as v60 by `git push`. No migrations. 2253 passed / 2 skipped; ruff format/check and mypy clean; CI green; all 12 Test-first target names present verbatim. `code-reviewer` blocker (history exclusion missed captions with hashtags or line breaks) and warning (a long Telegram edit could push out every profile line) fixed with three added tests and an AC2 clarification. Does nothing until the owner edits and publishes captions on v59+. No issue to close (none filed).

## User Story

As the owner, I want the captions I rewrote before publishing to become voice examples for the next
captions, so that the model learns my voice from what I actually publish instead of a fixed list I
wrote once.

## Problem

Voice examples come only from the tenant's `content.voice_profile` (at most 20 lines, edited by hand
in the orchestrator). The fetlife profile's lines pushed words like "quiet" and "stillness" into most
captions (PUB-099), and nothing ever updates them. Since PUB-100, every published caption the owner
changed is stored as a `published_edited` draft with the text that went out: the owner's own
writing, which the prompt never sees.

Drafts published unedited are the model's own text. Feeding them back would teach the model to copy
itself, the loop PUB-099 broke, so they are not used.

## Desired Outcome

When voice matching is on, up to two of each image's voice examples are captions the owner rewrote,
picked per image from the most recent ones. The rest still come from the voice profile.

## Scope

**In:**
- `CaptionDraftStore.learned_voice_examples` reading `published_edited` drafts.
- `blend_voice_examples` in `services/ai.py`, used by the workflow and web Analyze prompt builds.

**Out:**
- Any config switch or orchestrator change: the blend runs whenever voice matching already runs.
- Unedited drafts as examples; writing anything back to `voice_profile`.
- UI.

## Acceptance Criteria

- **AC1** `CaptionDraftStore.learned_voice_examples(tenant, platforms, limit=10)` returns the
  `published_text` of the tenant's `published_edited` drafts on any of `platforms`, newest
  `outcome_at` first, with hashtags (`#word`) removed, whitespace collapsed and ends stripped,
  empty results dropped, de-duplicated, at most `limit` entries. Other outcomes, other tenants and
  other platforms never appear. It never raises: on a database error it logs
  `caption_draft_learned_fetch_failed` (content-free) and returns `[]`.
- **AC2** `blend_voice_examples(sampled, learned, seed_source, exclude=(), max_learned=2)` compares
  texts in one normalized form for every side (hashtags removed, whitespace collapsed, ends
  stripped), since history rows keep the hashtags and line breaks the learned text loses. It drops
  learned entries whose normalized form equals that of any `exclude` or `sampled` entry, and learned
  entries longer than a quarter of the voice token budget (an example so long it would push the
  profile lines out). It then picks up to `max_learned` of the rest with a `random.Random` seeded
  from `seed_source` (same inputs, same output). The result is the picks followed by `sampled` minus
  as many entries from its end as there were picks, so its length is `max(len(sampled), picks)`; it
  passes through `truncate_voice_profile_to_budget`. With no usable learned entry it returns
  `sampled` unchanged.
- **AC3** The workflow (`execute`) and web Analyze, when voice matching is active and a draft store
  is configured, fetch learned examples for the prompt's platforms and blend them into the sampled
  examples, excluding every caption-history text fetched for the same prompt (an example must not be
  a caption the prompt tells the model to move away from), so the blend runs after the history fetch. With voice matching off no learned
  examples are fetched; without a draft store the examples are exactly as before.
- **AC4** No caption text is logged. When learned examples are used, `voice_examples_learned` is
  logged with `count` only. The fetch only reads, so it also runs in preview and dry publish. A fetch failure never fails caption generation.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_learned_voice_examples_returns_edited_text_only` | `publisher_v2/tests/test_learned_voice_examples.py` |
| AC1 | `test_learned_voice_examples_strips_hashtags_and_scopes` | same |
| AC1, AC4 | `test_learned_voice_examples_failure_returns_empty` | same |
| AC2 | `test_blend_voice_examples_picks_up_to_two_deterministically` | same |
| AC2 | `test_blend_voice_examples_skips_excluded_and_duplicates` | same |
| AC2 | `test_blend_voice_examples_without_learned_returns_sample` | same |
| AC2, AC3 | `test_history_caption_with_hashtags_and_newlines_is_excluded` | same |
| AC2 | `test_long_learned_example_is_skipped` | same |
| AC3 | `test_web_analyze_excludes_history_caption` | same |
| AC3, AC4 | `test_workflow_prompt_carries_learned_voice_example` | same |
| AC3 | `test_web_analyze_prompt_carries_learned_voice_example` | same |
| AC3 | `test_voice_matching_off_uses_no_learned_examples` | same |

Mock boundary: `caption_pipeline_fakes` (fake OpenAI capturing the prompt, `SidecarStorage`,
scripted publishers) and an in-memory SQLite database, as in `test_caption_drafts.py`.

## Risks

- Few rows at first: the table started filling at v59, so the blend does nothing until the owner
  edits and publishes. That is the intended degradation.
- An owner edit that is itself repetitive returns as an example; the two-example cap and the
  history exclusion limit that, and PUB-099's overused-words line still applies.

## Related

- PUB-100 (draft store), PUB-099 (repetition), PUB-050 (voice sampling), PUB-029 (voice matching).
