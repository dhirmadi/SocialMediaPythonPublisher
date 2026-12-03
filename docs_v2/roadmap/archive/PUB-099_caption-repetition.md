# PUB-099: Stop Captions Repeating the Same Words and Closers

| Field | Value |
|-------|-------|
| **ID** | PUB-099 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-03 |
| **Issue** | none filed: found during the 2026-12-02 caption-quality review |
| **Dependencies** | PUB-051 (Done), PUB-094 (Done) |

**Verified:** PR [#371](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/371), merge commit `7b484bd`, deployed as v58 by `git push`. No migrations, clean start. 2228 passed / 2 skipped, coverage 94% (`services/ai.py` 96%); ruff format/check and mypy clean; CI green; Test-first target names present verbatim. `code-reviewer` PASS WITH NITS, both warnings fixed. Live sim (5 rolling runs per arm, gpt-6-luna, the production persona at the time): top-word share 0.60 → 0.43, "I let" closers and same-photo shared endings 0. The fetlife persona was revised in the orchestrator on 2026-12-03 to remove the words it was echoing; that is config, not this item. No issue to close (none filed).

## User Story

As the owner, I want each caption to read as written for its own photo, so that followers do not see
the same word and the same closing line on every post.

## Problem

Since the switch to `gpt-6-luna` (2026-11-30) the captions are concrete but templated. Production
history (tenant `fetlife`, 3 images, 6 captions, 2026-11-30 → 2026-12-02):

- "quiet" appears in 5 of 6 captions.
- 4 of 6 close on the same move: "I let the quiet stay intact", "I leave the quiet undisturbed",
  "I let the quiet remain hers", "the room keeps its quiet breath".
- "beneath" appears in 4 of 6; the two captions written for one image share most of their details
  ("crease … beneath her shoulder", "lifted gaze", "warm light … face").

A first live comparison (5 rolling-history runs each, production persona, `gpt-6-luna`) showed the
overused-words line cutting the most repeated word's share from 0.66 to about 0.48 and "quiet" from
0.37 to 0.27, while "I let…" closers stayed at about 15% and the two captions of one photo still
shared endings ("…on the cold floor"); AC8 and AC9 address those two.

The sidecar drafts from the same days show the same pattern (12 drafts: "quiet" in 10, the "I let…"
closer in 6).

Causes, from the prompt the model sees:

- The tenant voice profile carries "so quiet I could hear the lamp", "Real control is quiet" and
  "the stillness", and the persona asks for a light "sign of care" that is never the same twice. The
  model never sees its own earlier closers, so it settles on one sign of care ("I let the quiet…").
- `build_platform_block` lists the two most recent *openings* to avoid (PUB-051), but nothing about
  endings or words the recent captions keep reusing.
- Captions written in one call are told only to open differently ("Each caption opens differently."),
  so they share details and wording.

## Desired Outcome

The caption prompt carries, from the history it already fetches, the recent endings and the words
the recent captions overuse, and asks the captions of one call to use different details. All of it is
derived from data; nothing tenant-specific is hard-coded.

## Scope

**In:**
- A `Recent endings to avoid:` line per platform block, built like the openings line.
- One `Words recent captions keep using; do not use them here:` line for the whole call, from the
  history of every platform in the call, excluding words that describe the current photo.
- The multi-platform note asks for different details as well as different openings.

**Out:**
- Changing the tenant persona or voice profile (owner-owned, in the orchestrator).
- Rewriting or rejecting a generated caption after the fact.
- The single-platform fallback prompts.
- The vision owner-voice fields (`sensory_detail`, `mood_note`).
- Changing `caption_history.window_size` (stays 3).

## Acceptance Criteria

- **AC1** Given a platform with caption history, when its block is built, then it has one line
  `   Recent endings to avoid: "<e1>"; "<e2>"` immediately after the openings line, where each ending
  is the last 6 words of one of the two most recent captions (emoji and hashtags stripped first,
  most recent first). With no history there is no endings line.
- **AC2** Given the history of every platform in the call, when a content word (lowercase token of at
  least 4 letters, not in `caption_metrics.STOPWORDS`) appears in at least 3 of those captions, then
  the prompt has one line `Words recent captions keep using; do not use them here: w1, w2, …`
  placed after the platform notes, listing at most 6 such words, most frequent first (ties: the word
  seen first in the most recent captions first).
- **AC3** A word that appears in the current photo's neutral analysis (description, tags with
  underscores as spaces, subject, clothing_or_accessories, pose, background, lighting,
  distinctive_detail) is never listed, so a word for what is in this photo (for example "rope") stays
  usable. The owner-voice fields (`sensory_detail`, `mood_note`) do not exempt a word: they are written
  in the same voice that produces the repetition.
- **AC4** With fewer than 3 history captions, or no word over the threshold, there is no overused-words
  line.
- **AC5** Given more than one platform in the call, the note reads
  `Each caption opens differently, uses different details and ends differently.`; with one platform
  there is no note, as today.
- **AC6** The caption request's other content is unchanged: the PUB-094 closing line, the openings
  line, angles, constraints and the JSON key list keep their text and order. The PUB-094 pin
  `test_prompt_unchanged_when_endings_already_vary` (`test_caption_closing_nudge.py`) gains the AC1
  endings line as its last line; nothing else in that literal changes.
- **AC8** Given history captions whose last sentence (split on `.`, `!`, `?` or `;`, emoji and
  hashtags stripped) starts with the same two words in at least 2 captions across every platform in
  the call, then the prompt has one line `Closing moves recent captions keep using; end differently:
  "<w1 w2> …", …` after the overused-words line, at most 3 moves, most frequent first (ties: first
  seen in the newest captions). With no such move there is no line.
- **AC9** Given more than one platform in the call, each platform block gets a `   Focus: <detail>`
  line right after its `Angle:` line (or where `Angle:` would be), with a different photo detail per
  platform, taken in platform order from: `distinctive_detail`, then each `sensory_detail` entry, then
  `pose`, then `background` (sanitized like the analysis prose, empty and duplicate details skipped,
  and a detail containing one of the AC2 overused words skipped).
  A platform left without a detail gets no line. With one platform there is no `Focus:` line. The
  angle note reads `An angle or focus is the subject, not its first words.` when any block has a
  focus line, and the multi-platform note reads
  `Each caption opens differently, uses different details and ends differently.` (replacing AC5's
  text).
- **AC7** The user-message size guards in `test_ai_prompt_payload.py` rise by 100 tokens (`len/4`):
  600 → 700 for the 8-deep, three-platform fixture (measured 637 with PUB-099) and 700 → 800 for the
  heavy-tenant fixture (measured 733). Production sends 3 history captions per platform, where the
  new lines add about 75 tokens.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_platform_block_lists_recent_endings_after_openings` | `publisher_v2/tests/test_caption_repetition.py` |
| AC1 | `test_platform_block_without_history_has_no_endings_line` | same |
| AC2 | `test_overused_words_line_lists_words_in_three_captions` | same |
| AC2 | `test_overused_words_capped_at_six_most_frequent_first` | same |
| AC3 | `test_overused_words_skip_words_of_current_photo` | same |
| AC4 | `test_no_overused_words_line_below_threshold` | same |
| AC5 | `test_multi_platform_note_asks_for_different_details` | same |
| AC6 | `test_multi_prompt_keeps_existing_lines_in_order` | same |
| AC1, AC6 | `test_prompt_unchanged_when_endings_already_vary` (updated) | `publisher_v2/tests/test_caption_closing_nudge.py` |
| AC8 | `test_recurring_closing_moves_line_lists_last_sentence_starts` | `publisher_v2/tests/test_caption_repetition.py` |
| AC8 | `test_no_closing_moves_line_without_repeats` | same |
| AC9 | `test_each_platform_gets_its_own_focus_detail` | same |
| AC9 | `test_focus_detail_is_sanitized_and_skips_overused_words` | same |
| AC9 | `test_single_platform_has_no_focus_line` | same |
| AC7 | `test_user_message_under_600_tokens_with_history_and_six_examples`, `test_ac3_holds_with_pub050_sampled_voice_examples`, `test_heavy_tenant_user_message_stays_under_700_tokens` (bounds updated; names kept) | `publisher_v2/tests/test_ai_prompt_payload.py` |

Mock boundary: none needed; `build_platform_block`, `overused_words` and
`AIService._build_multi_prompt` are pure prompt builders.

## Verification

Live caption harness, as for PUB-051: 5 runs of `main` and 5 of the branch with `gpt-6-luna` and the
same fixtures, comparing means. Success: share of captions containing the most repeated content word
and the opener/closer trigram share go down; tells and closing-question share do not rise.

**Measured 2026-12-03** (`build/pub099-sim`, not committed; rolling history, production persona and
voice profile, `gpt-6-luna`, telegram + email, 10 fixture photos, 5 runs per arm):

| Metric (per-run mean) | main | PUB-099 | PUB-099 + persona draft |
|---|---|---|---|
| Captions with the run's top content word | 0.60 | 0.43 | 0.43 |
| Captions with "quiet" | 0.32 | 0.31 | 0.01 |
| Captions with "I let" | 0.08 | 0.12 | 0.00 |
| Photos whose two captions share the last 3 words | 0.02 | 0.00 | 0.00 |
| Captions sharing their last 3 words within a run | 0.04 | 0.00 | 0.00 |
| Opener/closer trigram share | 0.04 | 0.04 | 0.02 |
| Tells / question endings | 0 / 0 | 0 / 0 | 0 / 0 |

The code change removes cross-caption and same-photo repetition; the persona draft (care carried by
tone, no "letting the quiet…", one of the two "quiet" voice examples dropped, one to three
sentences) removes the house word and the "I let…" closer. The persona lives in the orchestrator and
is changed there, not by this item.

## Risks

- A listed word can be echoed (models sometimes use a word they were told to avoid). The line names
  at most 6 words and only words that already recur, so the downside is bounded.
- Quoted endings could be copied as a shape. Openings have been quoted the same way since PUB-051
  without that effect.
- Words of a past image's subject (for example "mirror") need 3 captions to qualify, which takes at
  least two images, so one image's subject does not get banned.

## Related

- PUB-051 (openings to avoid, content angles), PUB-094 (closing nudge), PUB-096 (prompt limits),
  PUB-098 (caption edited flag, same review).
