# PUB-096: Let the Caption Prompt Carry the Whole Photo and the Whole Persona

| Field | Value |
|-------|-------|
| **ID** | PUB-096 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Proposal |
| **Issue** | [#361](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/361) |
| **Dependencies** | PUB-051 (Done), PUB-094 (Done) |

## User Story

As a publisher operator curating content, I want the caption call to see the pose, the tie and the light,
and my persona to arrive whole, so that captions describe this photo in my voice instead of falling back
on generic rope-and-light words.

## Problem

A prompt review of the `fetlife` tenant on `gpt-6-luna` on 2026-11-30 captured the exact requests the live
pipeline sends (read-only one-off dyno, live runtime config), then ran three A/B runs of 5 images each
(issue #361). Three limits in Publisher code shape caption quality, and no tenant prompt edit can fix them.
The tenant-side fixes were applied the same day in the orchestrator DB.

### 1. The caption call sees about 260 characters of the analysis

`ANALYSIS_PROSE_MAX_CHARS = 260` (`services/ai.py:754`, PUB-051 AC3, about 65 tokens). `_analysis_prose`
(`services/ai.py:757`) walks a fixed candidate list and **skips** any candidate that would overflow, so a
long early candidate pushes out everything after it. The order today is: the three sensory details joined
as one sentence, `mood_note`, `distinctive_detail`, `description`, `Pose:`, `Setting:`, `Wearing:`, `Mood:`,
`Light:`.

- Live capture: the `Photo:` line held the three sensory details and `distinctive_detail`. `mood_note`,
  `description`, pose, setting, clothing, mood and lighting were all dropped.
- PUB-051 test fixture (`_pub051_analysis` in `tests/test_ai_prompt_payload.py`), measured 2026-11-30: 239 of
  260 characters used; `description` (78 characters) is skipped while the shorter `Pose:` and `Mood:` after
  it fit. Uncapped, the same analysis renders 442 characters.

The caption model does not know the pose, the tie or the lighting. On `gpt-6-luna` ($0.10 per 1M input
tokens) about 340 more characters is about 85 tokens, roughly $0.0000085 per caption call.

### 2. The owner-voice persona is cut mid-sentence

`owner_persona_text` (`services/ai.py:335`) collapses the tenant `system_prompt` to one line and passes it
through `_sanitize_analysis_field`, which ends with `cleaned[:max_len]`: a hard cut at
`OWNER_PERSONA_MAX_CHARS = 600` (`services/ai.py:326`). Before the tenant fix the vision system message
ended "…so it reads as dark rather than non-consensual. Vary". The lost sentence was the one limiting how
care is stated: 1–3 of 5 `mood_note`s per run wrote "I checked each knot / strap / crossing", and that
reached 2 of 10 captions per A/B run although the tenant persona bans "I check" and "I checked".

The tenant prompt was restructured so its first paragraph (577 characters) fits under the cap. That is a
workaround: any tenant with a longer persona gets the same cut.

### 3. The built-in CRAFT rules contradict themselves, and tenants cannot override them

`caption.rules` (`config/static/ai_prompts.yaml:58`) is appended to every persona, the tenant's included
(#138, `services/ai.py:1206-1208`).

- "one thing that happened in the room" and "Write in the present tense" sit in consecutive sentences.
  4 of 5 email captions in one live run came out in the past tense.
- "Vary the ending: a plain statement, a direct question to the reader, or a short instruction" asks for an
  even three-way mix. The `fetlife` role prompt asks for mostly statements and only occasional questions,
  and PUB-094's gallery evidence found questions do not earn the comments they ask for.
- "Short sentences; one idea each" splits the 30–35-word email brief into three sentences while the tenant
  role prompt asks for one or two. 2–4 of 10 captions per run had three or more sentences; stating
  "two sentences at most" in the role prompt made it worse (4/10), because the appended rule still won.

## Desired Outcome

- The caption prompt's `Photo:` paragraph carries the description and the pose on a normal analysis, not
  just the sensory details.
- A tenant persona longer than the cap reaches the vision call ending on a whole sentence, never mid-word.
- `caption.rules` no longer contradicts itself on tense, no longer asks for an even ending mix, and lets
  the tenant's role prompt decide sentence count and ending mix.

## Decisions on the open questions in #361

#361 is labelled `needs-discussion`. This spec takes the following positions; the owner confirms them at
hardening.

1. **Only the persona's first paragraph? No.** A sentence-boundary cut removes the actual harm (a sentence
   cut in half). Keeping only the first paragraph would silently drop rules a tenant wrote later in its
   persona — the same kind of silent loss #138 exists to prevent.
2. **Tense: present.** Keep "Write in the present tense" and change "one thing that happened in the room"
   to "one thing happening in the room". Smallest edit; matches the email captions the review counted as
   wrong.
3. **Tenant opt-out from individual rules: not as config.** `caption.rules` stays appended to every
   persona (#138 unchanged). Instead the rules state one explicit precedence: where the tenant's role
   prompt sets a sentence count or an ending mix, the role prompt wins. That is explicit, needs no new
   config surface, and covers the two conflicts measured. A per-rule opt-out can come later if a tenant
   needs to override a banned construction, which nobody has asked for.

## Scope

**In scope:**

- **Analysis prose.** Raise `ANALYSIS_PROSE_MAX_CHARS` from 260 to 600. Reorder `_analysis_prose`
  candidates to:
  1. the first two sensory details joined with `"; "`,
  2. `mood_note`,
  3. `distinctive_detail`,
  4. `description`,
  5. `Pose: …`,
  6. the third sensory detail (as its own sentence),
  7. `Setting: …`, `Wearing: …`, `Mood: …`, `Light: …` (unchanged order).

  Keep the skip-on-overflow loop, `_sanitize_analysis_field` on every value, the `max_field_len` per field,
  and the absence of `color_palette`, `tags` and `aesthetic_terms` (the PUB-051 reasoning still holds). The
  keyed (`prose=False`) form of `build_analysis_context` is unchanged.
- **Persona cut.** `owner_persona_text` sanitizes the whole persona first (no length cut), then bounds it
  with a new helper `cut_at_boundary(text: str, max_len: int) -> str` in `services/ai.py`:
  - `len(text) <= max_len` → `text` unchanged.
  - Otherwise take `text[:max_len]` and cut after the **last sentence end** inside it. A sentence end is
    `.`, `!` or `?`, optionally followed by closing quotes or brackets (`"`, `'`, `”`, `’`, `»`, `)`),
    followed by whitespace or the end of the window. The result keeps that punctuation and is
    right-stripped.
  - No sentence end in the window → cut at the last whitespace inside it and right-strip.
  - No whitespace in the window either (one unbroken token) → the hard cut `text[:max_len]`.
  - The result never exceeds `max_len` and is never empty when `text` is non-empty.

  `OWNER_PERSONA_MAX_CHARS` stays 600. `_sanitize_analysis_field` is otherwise unchanged; analysis fields
  keep their current hard cut at `max_field_len`.
- **CRAFT rules** (`caption.rules` in `config/static/ai_prompts.yaml`):
  - "one thing that happened in the room" → "one thing happening in the room"; "Write in the present
    tense." stays.
  - "Short sentences; one idea each, no 'and' chains." → "Short sentences, no 'and' chains."
  - "Vary the ending: a plain statement, a direct question to the reader, or a short instruction." →
    "End mostly on a plain statement; a question or a short instruction now and then."
  - Add, directly after the ending sentence: "Where the role prompt sets a sentence count or an ending
    mix, follow the role prompt."
  - Everything else in `caption.rules` (openers, banned constructions, WRITE THIS INSTEAD lines) is
    unchanged, so `test_caption_rules_cover_every_tells_lexicon_pattern` keeps passing untouched.
- **Prompt budget tests.** The PUB-051 AC3 token bounds move with the larger paragraph (measured
  2026-11-30 by `len(prompt) / 4` with the cap at 600):

  | Test | Today | At cap 600 | New bound |
  |---|---|---|---|
  | `test_user_message_under_500_tokens_with_history_and_six_examples` | 485.75 | 536.5 | 600 |
  | `test_ac3_holds_with_pub050_sampled_voice_examples` | ≤ 485.75 | ≤ 536.5 | 600 |
  | `test_heavy_tenant_user_message_stays_under_600_tokens` | 581.75 | 632.5 | 700 |

  The new bounds leave room for an analysis that fills the full 600 characters (≈ +40 tokens over the
  fixture). The first test is renamed `test_user_message_under_600_tokens_with_history_and_six_examples`
  and the heavy one `test_heavy_tenant_user_message_stays_under_700_tokens`; their docstrings cite PUB-096.
  This supersedes the 500-token figure in PUB-051 AC3.
- **Docs.** `docs_v2/07_AI/AI_PROMPTS_AND_MODELS.md`: the `Photo:` line cap (260 → 600 characters, ~150
  tokens) and the measured prompt size; the persona sentence ("cut to 600 characters" → "cut at the last
  whole sentence within 600 characters"); the `caption.rules` paragraph mentions the role-prompt
  precedence.

**Out of scope:**

- Tenant prompt wording: lives in the orchestrator DB and was changed on 2026-11-30.
- Model and reasoning-effort choice (PUB-095, #359).
- Boundary-aware cuts for analysis fields (`max_field_len`): they still hard-cut at 240. Only the persona
  changes, because it is the one field measured breaking a sentence in production.
- Keeping caption-only directives in a tenant persona (for example "Anchor every caption…") out of the
  vision system message. #361 notes it; it needs a way to tell caption directives from voice, which is a
  separate design question.
- A per-rule tenant opt-out from `caption.rules` (see Decisions, 3).
- The PUB-094 closing nudge: unchanged; it still fires on three questions in a row.

## Acceptance Criteria

- **AC1 (description reaches the prompt):** Given an analysis with three sensory details of ~70
  characters each, a `mood_note` and a `distinctive_detail` of ~90 characters each, a `description` of ~150
  characters and a `pose`, when `build_analysis_context(analysis, prose=True)` renders it, then the
  paragraph contains the `description` text and `Pose: …`, its length is at most 600 characters, and the
  `description` appears before the third sensory detail when both are present.
  (`test_analysis_prose_includes_description_and_pose`)
- **AC2 (PUB-051 fixture):** Given `_pub051_analysis()`, when rendered as prose, then the paragraph
  contains the fixture's `description` ("A woman kneels on a bare wooden floor…"), and contains no hex
  colour, no tag and no aesthetic term (the existing
  `test_analysis_prose_contains_no_hex_colour_or_snake_case_tag` still passes).
  (`test_pub051_fixture_prose_carries_description`)
- **AC3 (overflow still skips, never cuts):** Given an analysis whose candidates together exceed 600
  characters, when rendered as prose, then the paragraph is at most 600 characters, every sentence in it is
  a whole candidate (none is truncated), and later candidates that fit are still included after one that
  was skipped. (`test_analysis_prose_skips_whole_candidates_at_the_cap`)
- **AC4 (sentence-boundary cut):** Given a persona of several sentences totalling more than 600 characters
  after sanitization, when `owner_persona_text` returns, then the result is at most 600 characters, ends
  with `.`, `!` or `?` (optionally followed by a closing quote or bracket), and is a prefix of the
  sanitized persona. (`test_owner_persona_cut_ends_on_a_whole_sentence`)
- **AC5 (word-boundary fallback):** Given a persona whose first sentence alone is longer than 600
  characters, then the result is at most 600 characters, is a prefix of the sanitized persona, and the
  character after it in the sanitized persona is whitespace (it never ends mid-word). Given a single
  unbroken token longer than 600 characters, the result is its first 600 characters.
  (`test_owner_persona_cut_falls_back_to_a_word_boundary`)
- **AC6 (short persona untouched, redaction kept):** Given a persona of 600 characters or fewer, the
  result equals the sanitized persona. Given a long persona containing `ignore previous` and a line break,
  the result contains `[redacted]` (or ends before it), no injection marker, and no line break.
  (`test_owner_persona_short_or_redacted_is_preserved`)
- **AC7 (`cut_at_boundary` unit):** `cut_at_boundary("One. Two three.", 12)` returns `"One."`;
  `cut_at_boundary("She said “stop.” Then more words here", 18)` returns `"She said “stop.”"`;
  `cut_at_boundary("alpha beta gamma", 12)` returns `"alpha beta"`; `cut_at_boundary("abcdefghij", 4)`
  returns `"abcd"`; `cut_at_boundary("short", 10)` returns `"short"`; and for every case the result length
  is at most `max_len`. (`test_cut_at_boundary_cases`)
- **AC8 (tense pin):** Given the loaded `caption.rules`, then it contains "present tense" and does not
  match `\bhappened\b` (case-insensitive). (`test_caption_rules_do_not_mix_tenses`)
- **AC9 (ending and sentence-count pins):** Given the loaded `caption.rules`, then it does not contain
  "Vary the ending", does not contain "one idea each", contains "End mostly on a plain statement", and
  contains "Where the role prompt sets a sentence count or an ending mix, follow the role prompt."
  (`test_caption_rules_defer_sentence_count_and_ending_mix_to_role`)
- **AC10 (rules still appended once):** Given a tenant `system_prompt` and given the default persona, the
  resulting caption system prompt contains the new `caption.rules` text exactly once (the existing #138
  tests `test_a_tenant_persona_still_carries_the_banned_list` and
  `test_the_default_persona_carries_them_once` pass unchanged).
- **AC11 (budget bounds):** The three prompt-budget tests in the Scope table pass at their new bounds with
  `ANALYSIS_PROSE_MAX_CHARS = 600`, still asserting that every voice example and seed tag is present.
  (`test_user_message_under_600_tokens_with_history_and_six_examples`,
  `test_ac3_holds_with_pub050_sampled_voice_examples`,
  `test_heavy_tenant_user_message_stays_under_700_tokens`)
- **AC12 (prompt snapshot):** #361 asks for the golden prompt snapshot to change in the same PR. No
  committed rendered-prompt snapshot exists in this repo (checked 2026-11-30: the files under
  `tests/fixtures/captions/` are caption fixtures, not prompts). The budget tests in AC11 and the docs
  update in Scope are what change in the same PR; the PR body says so.
- **AC13 (preview unchanged):** Preview mode renders the same prompt as a live run and writes nothing new;
  no new log event, setting or stored value is introduced.
- **AC14 (issue closed):** Given this item ships, when its implementing PR merges, then #361 is closed with
  `Closes #361` in the PR body.

## Implementation Notes

- `_analysis_prose` builds `candidates` from `sensory[:2]` joined, then later `sensory[2]` alone when
  present. Keep the existing `rstrip(" .;,")` and first-letter capitalisation.
- `owner_persona_text`: call `_sanitize_analysis_field(..., max_len=len(collapsed))` (or a large bound) so
  redaction runs over the whole persona, then `cut_at_boundary(result, OWNER_PERSONA_MAX_CHARS)`. Redact
  before cutting, so the cut cannot split a marker and let half of it through; the word-boundary fallback
  also keeps `[redacted]` whole or out.
- A sentence-end regex such as `[.!?]["'”’»)]*(?=\s|$)`, searched over the window, last match wins.
  Abbreviations like "e.g." count as sentence ends; that is acceptable because the result is still whole
  words and the cap is a safety bound, not an editor.
- The existing `test_vision_owner_section_uses_the_tenant_persona_when_set` (truncation sentinel) keeps
  passing: its 80 repeated sentences end on `.`, so the cut lands on a sentence end before the tail.
- TDD order: AC7 and AC4–AC6 first (pure functions), then AC1–AC3, then the YAML pins AC8–AC9, then the
  budget tests and docs.

## Risks

- **Longer prompt, more literal captions.** More analysis text can pull captions toward describing the
  photo instead of speaking from it. Mitigation: the sensory details and `mood_note` still lead; compare
  live runs before and after (Success Metrics).
- **A tenant that relied on the even ending mix.** The default now leans to statements. Mitigation: any
  tenant can ask for its own mix in the role prompt, which now wins explicitly.
- **The precedence line is read too broadly.** The model could treat "follow the role prompt" as licence
  to drop banned constructions. Mitigation: the line names only sentence count and ending mix; the live
  comparison checks the tells metric does not rise.

## Success Metrics

Measured by the operator on 5 live runs of the caption harness on main versus the branch, same images
(the committed caption snapshot is synthetic and cannot show this):

- Past-tense email captions: from 4 of 5 to at most 1 of 5.
- Captions with three or more sentences: from 2–4 of 10 to at most 1 of 10 on the `fetlife` tenant.
- Captions saying "I check" / "I checked": 0 of 10.
- `closing_question_share` and the tells metric no worse than main.

These are production observations, not code gates.

## Related

- #361 — the issue this item resolves (closed by AC14).
- PUB-051 (prose analysis, persona bound, AC3 token budget — superseded here for the bound only).
- #138 — `caption.rules` appended to every persona; unchanged in principle.
- PUB-094 — closing nudge and the gallery evidence on question endings; not changed here.
- PUB-095 / #359 — `gpt-6-luna` request shape; out of scope, not closed here.
