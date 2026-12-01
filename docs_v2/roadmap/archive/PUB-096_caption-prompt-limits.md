# PUB-096: Let the Caption Prompt Carry the Whole Photo and the Whole Persona

| Field | Value |
|-------|-------|
| **ID** | PUB-096 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-01 (deployed as v55) |
| **Issue** | [#361](https://github.com/dhirmadi/SocialMediaPythonPublisher/issues/361) |
| **Dependencies** | PUB-051 (Done), PUB-094 (Done) |

**Verified:** PR [#362](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/362), merge commit `58535da`, merged 2026-12-01; closes #361. 2195 passed / 2 skipped, coverage 93.98% overall; ruff check + ruff format --check clean; mypy clean. Live caption-harness A/B (5 runs each, `gpt-6-luna`): past-tense email captions 0.35 → 0.11 (target ≤ 0.20, met). Archived before deployment (production was v54); **deployed as v55** on 2026-12-01 (promoted from staging, `683cd7c`). The Success Metrics that need the `fetlife` tenant prompt (sentence count, "I check" at zero) are production observations on captions from v55 onward.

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
  260 characters used; `description` (71 characters) is skipped while the shorter `Pose:` and `Mood:` after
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
- Neither `caption.rules` nor the default persona mixes tenses; the rules no longer ask for an even ending
  mix, and the tenant's persona or role prompt decides sentence count and ending mix.

## Decisions on the open questions in #361

#361 is labelled `needs-discussion`. The owner approved these three positions, and the new prompt-budget
bounds in Scope, on 2026-11-30 at hardening.

1. **Only the persona's first paragraph? No.** A sentence-boundary cut removes the actual harm (a sentence
   cut in half). Keeping only the first paragraph would silently drop rules a tenant wrote later in its
   persona — the same kind of silent loss #138 exists to prevent.
2. **Tense: present.** Keep "Write in the present tense" in `caption.rules`, change "one thing that
   happened in the room" to "one thing happening in the room", and change the default persona's "what
   happened in the room" (`caption.system`) to "what happens in the room", so neither the rules nor the
   default persona mixes tenses. Smallest edit; matches the email captions the review counted as wrong.
3. **Tenant opt-out from individual rules: not as config.** `caption.rules` stays appended to every
   persona (#138 unchanged). Instead the rules state one explicit precedence: where the persona or the
   request sets a sentence count or an ending mix, that wins. ("Persona" and "request" are the names the
   model can see: the tenant persona sits above the rules in the system message, and the role prompt opens
   the user message without a label, `services/ai.py:1442`.) That is explicit, needs no new config
   surface, and covers the two conflicts measured. A per-rule opt-out can come later if a tenant needs to
   override a banned construction, which nobody has asked for.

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

  Keep the skip-on-overflow loop (a candidate that does not fit is left out whole and later ones are still
  tried), `_sanitize_analysis_field` on every value, the `max_field_len` per field, and the absence of
  `color_palette`, `tags` and `aesthetic_terms` (the PUB-051 reasoning still holds). The keyed
  (`prose=False`) form of `build_analysis_context` is unchanged.
- **Persona cut.** `owner_persona_text`:
  1. collapses whitespace as today, then takes the first `PERSONA_SANITIZE_MAX_CHARS = 20_000` characters
     (a hard pre-cap so the redaction loop never runs over an unbounded string; no real persona is near it);
  2. sanitizes that with `_sanitize_analysis_field(..., max_len=sys.maxsize)` — an effectively unbounded
     length, because redaction makes text **longer** (`</` → `[redacted]`), so a bound such as
     `len(collapsed)` would hard-cut mid-word again;
  3. bounds the result with a new public helper `cut_at_boundary(text: str, max_len: int) -> str` in
     `services/ai.py`, at `OWNER_PERSONA_MAX_CHARS` (stays 600).

  `cut_at_boundary` rules, applied in order:
  - `len(text) <= max_len` → `text` unchanged.
  - **Sentence end:** a run matching `[.!?]["'”’»)]*` whose end index `e` satisfies `e <= max_len` and
    (`e == len(text)` or `text[e].isspace()`) — judged against the **full** text, not the window, so
    "3.5" or "example.com" is not a sentence end. The last such `e` wins; return `text[:e]`.
  - **Word boundary:** otherwise, the last whitespace at an index `i` with `0 < i <= max_len` (that is,
    searched in `text[:max_len + 1]`, so a window that already ends on a word boundary keeps its last
    word); return `text[:i].rstrip()`.
  - **Hard cut:** otherwise (one unbroken token), `text[:max_len]`.
  - The result is a prefix of `text`, never exceeds `max_len`, and is never empty when `text` is non-empty.

  Because the cut runs on already-redacted text and returns a prefix of it, it cannot leave half an
  injection marker that redaction would have caught. `_sanitize_analysis_field` itself is unchanged;
  analysis fields keep their hard cut at `max_field_len`.
- **CRAFT rules** (`caption.rules` in `config/static/ai_prompts.yaml`):
  - "one thing that happened in the room" → "one thing happening in the room"; "Write in the present
    tense." stays.
  - "Short sentences; one idea each, no 'and' chains." → "Short sentences, no 'and' chains."
  - "Vary the ending: a plain statement, a direct question to the reader, or a short instruction." →
    "End mostly on a plain statement; a question or a short instruction now and then."
  - Add, directly after the ending sentence: "Where the persona above or the request sets a sentence count
    or an ending mix, follow it."
  - Everything else in `caption.rules` (openers, banned constructions, WRITE THIS INSTEAD lines) is
    unchanged, so `test_caption_rules_cover_every_tells_lexicon_pattern` keeps passing untouched.
- **Default persona tense** (`caption.system` in `config/static/ai_prompts.yaml`): "what happened in the
  room" → "what happens in the room". Nothing else in `caption.system` changes.
- **Prompt budget tests.** The PUB-051 AC3 token bounds move with the larger paragraph (measured
  2026-11-30 by `len(prompt) / 4` with the cap at 600; approved by the owner at hardening):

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
  whole sentence within 600 characters"); the `caption.rules` paragraph mentions the persona/request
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

Test fixtures below give lengths **after** `_sanitize_analysis_field` and the `rstrip(" .;,")` clean-up:
plain words, no trailing punctuation, no injection markers.

- **AC1 (order and description):** Given an analysis with `sensory_detail` = three strings of exactly 70
  characters each (S1, S2, S3), `mood_note` and `distinctive_detail` of exactly 90 characters each,
  `description` of exactly 150 characters, `pose` of exactly 20 characters, and `background`,
  `clothing_or_accessories`, `mood` and `lighting` empty, when `build_analysis_context(analysis,
  prose=True)` renders it, then: the paragraph contains `description`, `Pose: <pose>` and S3 in full; the
  index of `description` is less than the index of S3; S1 and S2 appear joined by `"; "`; and the
  paragraph is exactly 579 characters (candidate costs 144 + 92 + 92 + 152 + 28 + 72 = 580, minus the last
  separator, plus the closing `.`). (`test_analysis_prose_includes_description_and_pose`)
- **AC2 (PUB-051 fixture):** Given `_pub051_analysis()`, when rendered as prose, then the paragraph
  contains the fixture's `description` ("A woman kneels on a bare wooden floor, hemp rope crossing her
  shoulders", 71 characters), and contains no hex colour, no tag and no aesthetic term. This is a
  regression pin for the live symptom (the description was dropped at 260); the order is pinned by AC1.
  (`test_pub051_fixture_prose_carries_description`)
- **AC3 (overflow skips whole candidates):** Given `sensory_detail` = two strings of exactly 149
  characters (joined candidate 300, cost 302), `mood_note` of exactly 238 (cost 240, running 542),
  `distinctive_detail` of exactly 100 (cost 102, would reach 644), `description` of exactly 50 (cost 52,
  running 594), and every other field empty, when rendered as prose, then the `distinctive_detail` text
  is absent entirely, the `description` text is present in full, and the paragraph is at most 600
  characters. (`test_analysis_prose_skips_whole_candidates_at_the_cap`)
- **AC4 (sentence-boundary cut):** Given a persona of several sentences whose sanitized length exceeds 600,
  when `owner_persona_text` returns, then the result is at most 600 characters, ends with `.`, `!` or `?`
  (optionally followed by a closing quote or bracket), is a prefix of the sanitized persona, and the
  character after it in the sanitized persona is whitespace. Given a persona of 50,000 characters, it
  returns a result of at most 600 characters without error.
  (`test_owner_persona_cut_ends_on_a_whole_sentence`)
- **AC5 (word-boundary fallback):** Given a persona whose first sentence alone is longer than 600
  characters, then the result is at most 600 characters, is a prefix of the sanitized persona, and the
  character after it in the sanitized persona is whitespace (it never ends mid-word). Given a single
  unbroken token longer than 600 characters, the result is its first 600 characters.
  (`test_owner_persona_cut_falls_back_to_a_word_boundary`)
- **AC6 (short persona untouched, redaction kept):**
  - Given a persona whose sanitized length is at most 600, the result equals the sanitized persona.
  - Given a persona over 600 characters that starts with a sentence containing `ignore previous` and
    contains a line break, the result contains `[redacted]`, contains no injection marker
    (`_INJECTION_RE` finds nothing), and contains no line break.
  - Given a persona of at most 600 raw characters that contains enough `</` markers that redaction takes
    its sanitized length past 600, and whose text past character 600 is mid-sentence, the result is at most
    600 characters, ends on a sentence end as in AC4, and contains no `</`.
  (`test_owner_persona_short_or_redacted_is_preserved`)
- **AC7 (`cut_at_boundary` unit), parametrized; for every case the result length is at most `max_len`:**

  | `text` | `max_len` | Result |
  |---|---|---|
  | `"One. Two three."` | 12 | `"One."` |
  | `"One. Two"` | 4 | `"One."` |
  | `"She said “stop.” Then more words here"` | 18 | `"She said “stop.”"` |
  | `"alpha beta gamma"` | 12 | `"alpha beta"` |
  | `"alpha beta gamma"` | 10 | `"alpha beta"` |
  | `"Version 3.5 is out"` | 10 | `"Version"` |
  | `"abcdefghij"` | 4 | `"abcd"` |
  | `"short"` | 10 | `"short"` |

  (`test_cut_at_boundary_cases`)
- **AC8 (tense pin):** Given the loaded `caption.rules`, then it contains "present tense" and does not
  match `\bhappened\b` (case-insensitive); and the default caption system prompt (`caption.system` plus
  the appended rules, as `AIService` builds it with no tenant persona) does not match `\bhappened\b`
  either. (`test_caption_rules_do_not_mix_tenses`)
- **AC9 (ending and sentence-count pins):** Given the loaded `caption.rules`, then it does not contain
  "Vary the ending", does not contain "one idea each", contains "End mostly on a plain statement", and
  contains "Where the persona above or the request sets a sentence count or an ending mix, follow it."
  (`test_caption_rules_defer_sentence_count_and_ending_mix_to_role`)
- **AC10 (rules still appended once):** Given a tenant `system_prompt` and given the default persona, the
  resulting caption system prompt contains the new `caption.rules` text exactly once. Covered by the
  existing #138 tests `test_a_tenant_persona_still_carries_the_banned_list` and
  `test_the_default_persona_carries_them_once`, which pass unchanged.
- **AC11 (budget bounds):** The three prompt-budget tests in the Scope table pass at their new bounds with
  `ANALYSIS_PROSE_MAX_CHARS = 600`, still asserting that every voice example and seed tag is present.
  (`test_user_message_under_600_tokens_with_history_and_six_examples`,
  `test_ac3_holds_with_pub050_sampled_voice_examples`,
  `test_heavy_tenant_user_message_stays_under_700_tokens`)

### Definition of Done (process items, no new test)

- **AC12 (prompt snapshot):** #361 asks for the golden prompt snapshot to change in the same PR. No
  committed rendered-prompt snapshot exists in this repo (checked 2026-11-30: the files under
  `tests/fixtures/captions/` are caption fixtures, not prompts; only `services/ai.py:1447` renders
  `Photo:`). The budget tests in AC11 and the docs update in Scope change in the same PR, and the PR body
  says so.
- **AC13 (preview unchanged):** The change is pure string functions and YAML text: no new log event,
  setting, stored value or code path, so preview renders the same prompt as a live run and writes nothing
  new. Verified by review of the diff.
- **AC14 (issue closed):** Given this item ships, when its implementing PR merges, then #361 is closed with
  `Closes #361` in the PR body.

## Implementation Notes

- `_analysis_prose` builds `candidates` from `sensory[:2]` joined, then later `sensory[2]` alone when
  present. Keep the existing `rstrip(" .;,")` and first-letter capitalisation.
- `owner_persona_text`: pre-cap at `PERSONA_SANITIZE_MAX_CHARS`, sanitize with `max_len=sys.maxsize`, then
  `cut_at_boundary(result, OWNER_PERSONA_MAX_CHARS)`. Do **not** pass `len(collapsed)` as the sanitize
  bound (redaction grows the text; see Scope).
- Sentence ends: iterate `re.finditer(r"[.!?][\"'”’»)]*", text[:max_len])` and keep a match only if its
  end `e` satisfies `e == len(text) or text[e].isspace()` on the **full** `text`. Abbreviations like "e.g."
  followed by a space count as sentence ends; acceptable, because the result is still whole words and the
  cap is a safety bound, not an editor.
- Word boundary: `text.rfind(" ", 1, max_len + 1)` works because sanitization has already turned every
  whitespace character into a single space.
- The existing `test_vision_owner_section_uses_the_tenant_persona_when_set` (truncation sentinel) keeps
  passing: its 80 repeated sentences end on `.` followed by a space, so the cut lands on a sentence end
  before the tail.
- TDD order: AC7 and AC4–AC6 first (pure functions), then AC1–AC3, then the YAML pins AC8–AC9, then the
  budget tests and docs.

## Risks

- **Longer prompt, more literal captions.** More analysis text can pull captions toward describing the
  photo instead of speaking from it. Mitigation: the sensory details and `mood_note` still lead; compare
  live runs before and after (Success Metrics).
- **A tenant that relied on the even ending mix.** The default now leans to statements. Mitigation: any
  tenant can ask for its own mix in its persona or role prompt, which now wins explicitly.
- **The precedence line is read too broadly.** The model could treat "follow it" as licence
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

## Change Log

- 2026-11-30 — Spec hardened for Claude Code handoff. Owner approved the three Decisions and the new
  budget bounds. Independent review applied: sentence end judged on the full text, unbounded sanitize
  before the cut plus a 20,000-character pre-cap, word fallback keeps a word that ends at the window,
  precedence line names the persona and the request, default persona tense fixed, exact AC1/AC3 fixtures,
  AC12–AC14 moved to Definition of Done.
