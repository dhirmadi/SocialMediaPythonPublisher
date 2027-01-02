# AI Models and Prompting — Social Media Publisher V2

Version: 2.2
Last Updated: January 2, 2027

## 1. Model Strategy
- OpenAI only (MaaS).
- **Separate models for vision and caption** (v2.1+), set with `vision_model` and `caption_model` in
  `OPENAI_SETTINGS` (orchestrated tenants get them from the orchestrator).
- **Built-in default for both: `gpt-6-luna`** (PUB-129), the model the orchestrator configures
  platform-wide. Vision runs at reasoning effort `low`, captions at `none`.
- Reasoning-model request shape (PUB-095): `max_completion_tokens` instead of `max_tokens`, no
  frequency or presence penalties, `temperature` only on caption calls.
- The models PUB-129 replaced retire in the OpenAI API on 2027-01-14; they still run until then
  when configured explicitly.
- Optional future: local embeddings for deduplication (out of scope for V2)

Prices and the measured per-image vision cost for `gpt-6-luna` are in
[OPENAI_PRICING.md](OPENAI_PRICING.md).

## 2. Vision Analysis Prompt (OpenAI)
System:
“You are an expert vision curator for social media and AI art datasets. Produce a detailed but structured breakdown suitable for downstream captioning and SD prompts. Return strict JSON only; no prose.”

User (with image input):
“Analyze this image and return strict JSON with keys:
description, mood, tags (array), nsfw (boolean), safety_labels (array),
subject, style, lighting, camera, clothing_or_accessories,
aesthetic_terms (array), pose, composition, background, color_palette.
Description ≤ 30 words. If unknown, use null or empty array. No extra text.”

Expected JSON:
```json
{
  "description": "A subject ...",
  "mood": "serene, nostalgic",
  "tags": ["portrait", "film", "golden_hour", "..."],
  "nsfw": false,
  "safety_labels": [],
  "subject": "single adult subject, torso framed, facing camera",
  "style": "fine-art editorial, monochrome",
  "lighting": "soft directional, high-contrast",
  "camera": "50mm equivalent, shallow depth of field",
  "clothing_or_accessories": "rope harness (body-form)",
  "aesthetic_terms": ["minimalist", "graphic"],
  "pose": "upright stance, shoulders squared, chin lifted",
  "composition": "center-weighted portrait, negative space around subject",
  "background": "plain studio backdrop",
  "color_palette": "black, white, gray"
}
```

### Caption-facing fields (#138, PUB-051)
The same vision call also returns two fields written **for the caption writer, not the dataset**:
`sensory_detail` (2–3 concrete details a person in the room would feel or notice) and `mood_note`
(one first-person sentence). They lead the caption prompt's analysis paragraph and are **never**
written to the SD/sidecar metadata, which stays neutral.

PUB-051 made this one call with **two registers**: the system message is the unchanged neutral
`vision.system` prompt, followed by a section opening with the fixed marker `OWNER-VOICE SECTION:`
(`services/ai.py` `OWNER_PERSONA_MARKER`) that governs only those two fields, in the owner's voice.
That section offers a **senses pool** (4 of 12 senses) chosen by a seed from the first 8 bytes of
the SHA-256 of the image bytes, so the fields stop circling the same five nouns. When vision only
has a URL, the seed is hashed from the URL string: a presigned URL changes on every request, so
that seed is stable per URL string, not per image. When the tenant has its own caption persona
(`OpenAIConfig.system_prompt` differs from the schema default — the same rule the caption
generator uses), the owner section quotes it, flattened to one line, with instruction-injection
markers redacted and cut at the last whole sentence within 600 characters (a word boundary when no
sentence fits), after redaction; without one it describes the default owner voice.
The neutral `vision.system` text always comes first and is never changed by the persona. Because
both registers share one completion, the persona can still influence the neutral fields
(`nsfw`, `safety_labels`, `alt_text`, `sd_caption`) — the same authority a tenant already has
through its caption `system_prompt`; nothing gates publishing on those fields.

The same neutral call also returns **`sd_caption`**, the Stable Diffusion prompt written to the
sidecar, but only when `sd_caption_enabled` is true: the request is the `vision.sd_caption` text in
`ai_prompts.yaml`, appended to `vision.user` only then. With SD prompts off, vision is never asked
for `sd_caption` and no `vision_sd_caption_missing` warning is logged. The caption completion no
longer produces it: the workflow logs one INFO `sd_caption_from_vision` event (correlation id only,
no content) when the SD prompt comes from vision, and the old `sd_caption_start` /
`sd_caption_complete` events around the caption call are gone. Consequently:

- `sd_caption_single_call_enabled`, `sd_caption_system_prompt` and `sd_caption_role_prompt` are still
  accepted but have no effect (PUB-058 removed the single-platform caption+SD call);
- `sd_caption_model` is not called either;
- multi-platform captions use `model`.

A reply that is not JSON is asked for once more at the same resolution and detail before the
fallback pass runs. A refused, filtered, length-truncated, blank or description-less reply goes
straight to the fallback pass, and fails the analysis if that pass is unusable too (PUB-132).

## 3. Caption Prompt (OpenAI)
System (shipped default, `config/static/ai_prompts.yaml` `caption.system`, PUB-051): the persona is
written as a person ("You made these photographs, and you are writing about your own work for the
people who follow it. …"), followed by `caption.rules`: the BANNED CONSTRUCTIONS list and one
"write X instead of Y" line for every pattern in `utils/caption_metrics.DEFAULT_TELLS_LEXICON`.
The rules ask for the present tense and for endings that are mostly plain statements; where the
persona or the request sets a sentence count or an ending mix, the rules say to follow it (PUB-096).
User prompt: the one-sentence brief, the STYLE REFERENCES block, one block per platform (stance,
hashtags, guidance, one content angle, a `Focus:` photo detail when several platforms share the call,
at most two openings and two endings to avoid), lines naming the words and closing moves the recent
captions overuse (PUB-099), the analysis as a short
prose paragraph (`Photo: …`, capped at 600 characters, ~150 tokens, so the description and pose fit
(PUB-096); no tags, colour palette or aesthetic terms), one `Constraints:` line with every hard
length limit, and the JSON key list —
the platforms only. A platform with smart hashtags also gets one `Topics:` line: up to five of the
vision tags as plain words (underscores become spaces), sanitized like the other analysis fields
and deduplicated; other platforms get no topics. On the PUB-051 test fixture (history plus six
~60-character voice examples) it measures about 537 tokens by `len(prompt) / 4` (an approximation
of the tokenizer, not an exact count). Voice examples dominate the size: the voice-profile budget
(`DEFAULT_VOICE_PROFILE_TOKEN_BUDGET`, 500 tokens) alone can exceed that, so a tenant with long
examples or seed hashtags gets a larger prompt (a heavy fixture measures about 633). The call samples at temperature 0.9,
`frequency_penalty` 0.3, `presence_penalty` 0.6 (an all-short-platform call keeps 0.5).

User:
- Inputs:
  - description (≤30 words), mood, tags
  - platform: telegram|email
  - style: “minimal poetic” | “friendly promotional” | “documentary”
  - hashtag_string: appended raw hashtags
  - max_length: platform constraint
Instruction:
“Write one caption. Prioritize authenticity, specificity, and imagery. 1–2 short sentences. Respect max_length. Avoid emojis unless the style requires them. No quotes around the output. Do not include platform names. If platform=email (FetLife), do not use hashtags.”

Post‑Processing:
- Trim whitespace
- Remove em dashes from every caption (PUB-051), rewriting only at the dash site
- Short-limit platforms (`max_length <= 300`, e.g. the FetLife email subject): strip a leading `Subject:`/`Subject line:` label and join lines into one line (PUB-051); the condense pass output is cleaned the same way
- Enforce length (truncate with unicode ellipsis if needed)
- Normalize spacing before hashtags

## 4. Hashtag Guidance
- Use provided `hashtag_string` from config to ensure consistency (except Email/FetLife)
- Email/FetLife: never include hashtags (formatter strips them and enforces ≤240 chars)

## 5. Safety and NSFW
- If `nsfw` true or safety_labels non‑empty:
  - Avoid sexual explicitness in copy
  - Always allow Telegram/email unless configured otherwise

## 6. Evaluation and Tuning
- Keep a small golden set of images and expected captions
- Monthly prompt refinements based on engagement (future)
- `scripts/caption_eval.py` is the caption evaluation harness (PUB-049). `--offline` scores the committed
  snapshot in CI; `--nightly` regenerates it against the fixed fixture history with the default prompts.
- `--nightly` captions only the fixture-history platforms that have their own entry in the static
  `platform_captions` registry (`generic` does not count), falling back to `telegram` when none does (PUB-134).
  It passes no model, so it runs on the publisher's built-in default models; each snapshot records them as
  `caption_model` and `vision_model` (the vision model also judges the best-of-n drafts), and `report.md` repeats
  them in a `Models: caption=..., vision/judge=...` line.
- `--rolling` (PUB-102) writes captions the way production does: N independent passes (default 5) over the
  fixture analyses, each caption fed back as that pass's history, with a tenant's `system_prompt`,
  `role_prompt` and `voice_profile` from a `--tenant` JSON file. It writes `run_<i>.json` per pass and a
  `report.md` table of per-run and mean shares: top content word, `word_share`, repeated and shared endings,
  photographer handling, viewer fantasy, plus the existing opener/closer, tells, closing-question and
  distinct-1 metrics. `--score DIR [DIR ...]` compares the run directories of two arms offline. The numbers are
  trend signals between arms, not gates.

  ```bash
  PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --rolling --out build/rolling/main \
      --tenant build/tenant.json
  PYTHONPATH=publisher_v2/src uv run python scripts/caption_eval.py --score build/rolling/main build/rolling/branch
  ```

  The repository is public: keep a real tenant file under `build/` (gitignored) or outside the checkout.
  Without `--tenant` the synthetic `publisher_v2/tests/fixtures/captions/tenant_example.json` is used.

## 7. Tone Control (FetLife)
- Set tone via `system_prompt` and `role_prompt` in the INI:
  - Example: “kinky, playful, respectful; consent‑forward; no hashtags or emojis; ≤240 chars; end with an open question”
- Prompts can be iterated safely with `--preview` to audition variations

## 8. Voice Examples and Caption Diversity (#82, #138)

- **Tenant voice profile is the only source of examples (#138).** No static example captions
  ship with the app. An `examples` key left in a `PV2_STATIC_CONFIG_DIR` override is **stripped
  with a `static_caption_examples_ignored` warning**, not rejected — that directory is a
  fleet-wide override read at startup, so refusing it would take every instance down for a key
  whose contents never reach a prompt. A tenant without a `content.voice_profile` gets no
  few-shot examples at all. The examples are rendered **once**, in the hardened STYLE REFERENCES
  block; they used to be repeated inside every platform block as well.
- **Default persona is tenant-neutral (#138).** The shipped `caption.system` is the persona
  only — since PUB-051 written as a person ("You made these photographs, and you are writing
  about your own work for the people who follow it…"; see `ai_prompts.yaml`). A tenant
  `system_prompt` replaces that persona, and the banned-constructions list under
  `caption.rules` is **appended automatically to whichever persona is in force**, so you do not
  copy it by hand and cannot lose it by writing your own. (A hand-written
  `PV2_STATIC_CONFIG_DIR` override replaces `ai_prompts.yaml` wholesale, so one without a
  `caption.rules:` key does lose them — keep the key when you override that file.) For example
  (the persona a rope-art tenant would set; PUB-051 keeps anything rope-specific out of the
  shipped default):

  > You are the photographer and rigger behind this work, a man writing in the first person to
  > people who follow it. Dark, dominant, and demanding of the viewer's attention, never of their
  > imagination. Describe what is in the frame and what happened in the room; never invite the
  > viewer to picture themselves in the scene. Pair dominance with a trace of consent or care
  > (negotiation, checking, aftercare) so it reads as dark, not non-consensual. Anchor at least one
  > concrete detail: light, rope, body, location. Default to she/her for the model. Keep captions
  > to 150-230 characters, no explicit sexual description, no em dashes. About a third end with a
  > question or a direct instruction to the viewer.

  This persona is condensed from the owner's style guide in issue #179. The same issue holds 20
  owner-written example captions; they belong in the tenant's `content.voice_profile`
  (dhirmadi/platform-orchestrator#223), not in the shipped prompt, so that the default stays
  tenant-neutral and the voice comes from real writing rather than from instructions.

- **Platform briefs are stances (PUB-051).** Each `platform_captions.<name>.style` names who is
  speaking to whom (see `ai_prompts.yaml`: each names speaker and audience, and none carries a scene or time phrase
  the model could copy as an opener).
  The email caption is the subject line text itself (one line, 30 to 35 words, no `Subject:` label;
  a label or line break the model adds anyway is stripped); it does
  not mandate a closing question. `platform_captions.<name>.closing` (`question` | `statement` |
  `any`, default `any`) can mandate a closing. Hard length limits appear once, in a trailing
  `Constraints:` line. Platforms whose style has `hashtags: false` get no hashtag-generation
  instruction.
- `features.voice_matching_enabled` now defaults to **true when `content.voice_profile` is
  non-empty**; an explicit value in config always wins.
- Caption history reaches the prompt as **constraints, not examples**: the first six words of
  the **two most recent** captions ("openings to avoid"), after emoji and hashtags are stripped.
  There is no "closing patterns to avoid" line (PUB-051: "avoid: statement" pushed plain sentences
  toward questions). Full historical captions are never quoted into a prompt.
- **Endings and overused words (PUB-099).** Right after the openings line each block lists the last
  six words of the same two captions (`Recent endings to avoid:`). After the platform notes, one line
  names the content words (4+ letters, not stopwords) found in at least 3 of the history captions
  across every platform in the call, at most 6, most frequent first: `Words recent captions keep
  using; do not use them here: …`. A word in the current photo's neutral analysis (description,
  tags, subject, clothing, pose, background, lighting, distinctive detail) is never listed; the
  owner-voice fields exempt nothing. A second line names up to 3 recurring closing moves: the first
  two words of the last sentence (split on `.`, `!`, `?`, `;`) shared by 2+ history captions, as
  `Closing moves recent captions keep using; end differently: "i let …"`. With more than one platform
  each block gets its own `Focus:` detail (distinctive detail, then sensory details, pose,
  background; a different one per platform; a detail containing an overused word is skipped), the angle note reads "An angle or focus is the subject,
  not its first words." and the call note reads "Each caption opens differently, uses different
  details and ends differently."
- **Closing line after three questions (PUB-094).** When a platform has `closing: any` and the
  three most recent captions in its history all end with a question (after emoji and hashtags are
  stripped, then trailing whitespace and closing quotes/brackets), its block gets one extra line,
  right after the `Angle:` line (or just before `Recent openings to avoid:` when there is no angle):
  "Recent captions all ended with a question. End this one with a plain statement." On the
  multi-platform path, each `create_multi_caption_pair_from_analysis` call logs one
  `caption_closing_nudge` INFO event listing the platforms that got it (no caption text). The
  caption eval scores `closing_question_share` (`utils/caption_metrics.py`), the share of captions
  ending with a question, as a "max" metric with a bar of 0.50. A tenant whose
  `caption_history.window_size` is below 3 never gets the line.
- Every platform block carries exactly one **content angle** (PUB-051, `utils/captions.CONTENT_ANGLES`:
  sensation, moment, detail, craft, atmosphere, direct_address) naming what the caption dwells on.
  The angle is stored with each history row (`pv2_caption_history.angle`, migration 004) and
  picked per platform, least-recently-used over that platform's stored angles, ties broken by
  pool order; rows without one count as never used. Stored angles are read
  `angle_history_depth(window_size) = max(window_size, len(CONTENT_ANGLES))` rows deep (the
  caption-text history stays at `window_size`): with a three-deep window the rotation only ever
  cycled through four of the six angles. Within one call platforms get **distinct
  angles** while the pool allows: platforms are taken in spec order, and each skips (in its own
  LRU order) angles an earlier platform already took; if every candidate is taken it falls back to
  its plain LRU pick rather than failing. The web Analyze path reads the same stored angles
  (`fetch_recent_with_angles_by_platform`), so both paths feed one rotation.
- **Similarity** is measured, not acted on (PUB-058): every run logs one `caption_similarity` event
  per returned caption (`platform`, `max_similarity`, `history_size`), the highest word-trigram
  Jaccard similarity to that platform's history. With several candidates the least similar one that
  passes the rule gate is chosen (PUB-105); nothing is generated again.
- The sidecar records the angles next to the captions: `caption_angles` maps each platform to
  the angle key its `caption_generated` caption was written under (metadata only, written by the
  workflow and by web Analyze; on read, values that are not pool keys are dropped).
- Caption history records only the platforms a run **published successfully**. A retry of a
  partial publish reads the captions the first run wrote to the sidecar (`caption_generated`)
  and makes no OpenAI call; the rows it adds carry the sidecar's `caption_angles` for each
  platform, and the retry never rewrites the sidecar. A publish with operator overrides reads the
  sidecar once: a platform whose published override equals `caption_generated[platform]` (both
  stripped) keeps `caption_angles[platform]` and is stored as `caption_source = ai_generated`; an
  edited one, or any read failure, records no angle and `caption_source = manual_override`
  (PUB-098 — the web UI submits its captions on every publish, so an override alone is not an edit).
  The sidecar's `caption_edited` is `False` when every submitted platform is unedited.

### 8.1 Per-image sampling of the voice corpus (PUB-050)

The STYLE REFERENCES block no longer carries the whole `content.voice_profile` in the same order
on every call. `sample_voice_examples()` (`services/ai.py`) picks a **4–6 example** subset per
image, so a ten-to-twenty-line corpus reads as a voice rather than as a fixed template.

**Algorithm** (pure and deterministic):

1. Dedup the profile, preserving first-seen order, as the candidate pool.
2. If `content.voice_profile_tags` and the platform list are both non-empty, partition the pool
   into `preferred` (tagged for at least one of those platforms) and `rest`, each preserving
   **pool** order. Otherwise `preferred` is empty and `rest` is the whole pool.
3. Seed `random.Random` with `int.from_bytes(sha256(seed_source).digest()[:8], "big")` and draw
   `target = min(len(pool), rng.randint(4, 6))`.
4. Shuffle `preferred`, then `rest`, with that same generator; take from `preferred` first, then
   `rest`, until `target` items are collected.
5. Apply the existing 500-token budget truncation (drop from the end). This is the one path that
   can legitimately yield fewer than four examples, for an unusually long corpus.

**How short is "reasonably short"?** Step 5 is a hard ~2000-character ceiling on the *whole*
sample, so the corpus's average example length decides whether the 4–6 target survives it.
Measured on a 12-item pool: examples averaging **under ~300 characters** never drop the result
below four; at **~400 characters** every sample is capped at exactly four; at **500 characters or
more** every sample returns fewer than four. Aim for examples in the 150–300 character range —
that is also the length a real caption tends to be.

**Determinism assumption (worth knowing before you rely on it).** Reproducibility here rests on
`random.Random.randint` and `random.Random.shuffle` behaving identically across interpreters.
CPython only *guarantees* that for `random()` and `getrandbits()`; `randint`/`shuffle` are
explicitly excluded from its compatibility promise. Verified byte-identical on CPython 3.10, 3.11,
3.12, 3.13 and 3.14a3 as of 2026-09, so there is no live problem — but a future CPython change to
either method would silently re-roll every image's sample, with no error and no log line. If
per-image stability ever has to be guaranteed across interpreter upgrades, the fix is to replace
those two calls with arithmetic over `getrandbits`, not to pin the interpreter.

**Seed sources** — same image, same examples; different images, different examples. Both callers hand the
seed to `AiStage.caption_context` in `core/ai_stage.py`:

| Call site | `seed_source` |
|-----------|---------------|
| `core/workflow.py` (cron publish / preview) | `selected_content_hash or selected_hash` |
| `web/service.py::WebImageService.analyze_and_caption` | `sha256` of the image bytes when `openai.vision_max_dimension > 0` (the modern default), else the filename (the presigned-URL path never downloads the image) |

**`content.voice_profile_tags`** is an optional `dict[str, list[str]]` mapping a platform name
(`telegram` / `email`) to the subset of `voice_profile` strings preferred for that
platform. A tag whose text is no longer in `voice_profile` is **ignored, never an error** — an
edit that touches one list and not the other must not break caption generation. Omitting the
field entirely keeps the previous behaviour: uniform seeded sampling with no platform preference.

A **key** that names no currently-enabled platform (the classic case: the publisher *type*
`fetlife` instead of the platform name `email`) buys the tenant nothing, so it is not silent: when
*no* tag key matches any enabled platform, `sample_voice_examples` logs a `WARNING`
`voice_profile_tags_matched_no_enabled_platform` carrying the tag key names **truncated to 32
characters** (a plain prefix, no ellipsis) and the enabled platform names — never the tagged text.
At most **10 keys** are listed, sorted; the payload's `tag_key_count` always carries the real
number of keys, so a truncated list is recognisable as one and the true scale of the
misconfiguration stays visible (`voice_profile_tags` has no size cap of its own).
Expect to see a cut key in your logs: the keys are unvalidated free text, so an inverted mapping
(`{"<a whole example caption>": ["telegram"]}`) would otherwise spill caption text into tenant
logs once per image; 32 characters is far too short to carry a caption and far more than enough to
name any real platform intact. It is diagnostic only — captioning continues normally on
the untagged path. Note the asymmetry: a key that *does* match but whose listed **text** is no
longer in `voice_profile` is ignored silently by design, and produces no log line.

**Tag at least six examples per platform.** The target count is drawn *before* `preferred` is
consulted (step 3 precedes step 4), so a tagged pool smaller than the largest possible target
cannot fill every draw and the remainder is topped up from untagged examples. The leak rate is not
an empirical curiosity — it is exactly `P(target > tagged)`, and `target` is uniform over {4, 5, 6}:
**3 tagged → 100%**, **4 tagged → 2/3**, **5 tagged → 1/3**, **6 or more tagged → 0%**. (Measured
over 2000 seeds on a 12-item pool: 100%, 67%, 34%, 0% — matching the arithmetic.) So
"four to six examples" is *not* the number to tag: tagging four looks like it should be enough and
leaks on two runs in three. Six per platform (or per union of enabled platforms — see below) is
the point where preference is guaranteed.

**Multi-platform semantics — do not overread the tags.** One shared prompt covers every enabled
platform at once, so the workflow passes *all* currently-enabled platform names in one call.
Tag preference is therefore the **union** of the examples tagged for any enabled platform, not
per-platform differentiation: a tenant with telegram and email both enabled and a
generously-tagged corpus will see little or no preference effect, because the union is close to
the whole corpus. Tagging buys a real narrowing only for a tenant running a single platform, or
one whose tags cover a small slice of the corpus. This is an accepted limitation of the
shared-prompt architecture, not a defect.

**Where to set both fields:** `content.voice_profile` and `content.voice_profile_tags` in the
orchestrator runtime config (schema v2), or in the `CONTENT_SETTINGS` JSON environment variable
for a standalone instance. Both are treated as sensitive free text and are listed in
`config/loader.py`'s `REDACT_KEYS` for config-dump redaction — note that this is a narrow
guarantee: `REDACT_KEYS` is consumed only by `_safe_log_config`, which has no production callers
today and matches top-level keys only, so a nested `{"content": {...}}` dump would not be redacted
by it. The one place the field is actually logged today is the unmatched-key warning above, which
protects it directly by truncating keys and never logging values. `POST /api/config/voice-profile` edits the profile **for one process
only** — it answers `persisted: false` and names `content.voice_profile` as the orchestrator
field to set for the change to survive a restart or reach the cron publisher.

### 8.2 Learned voice examples (PUB-101)

When voice matching runs and a caption draft store (PUB-100) is configured, up to **two** of each
image's sampled voice examples are replaced by captions the owner rewrote before publishing.
`CaptionDraftStore.learned_voice_examples()` reads the tenant's `published_edited` drafts for the
prompt's platforms, newest first (at most 10), with hashtags removed and whitespace collapsed.
Unedited drafts are the model's own text and are never used, so the model is not taught to copy
itself. `blend_voice_examples()` (`services/ai.py`) compares every side in one normalized form
(`normalize_voice_text`: hashtags removed, whitespace collapsed, ends stripped), drops any learned
text equal to a sampled example or to a caption-history text fetched for the same prompt, and any
longer than a quarter of the voice token budget, then picks up to two of the rest with
an RNG seeded per image (same image, same picks), puts them first and shortens the sample from its
end by the same number, then applies the usual token budget. Both the workflow and web Analyze do
this after the history fetch; the fetch is read-only, so it also runs in preview and dry publish.
A database error logs `caption_draft_learned_fetch_failed` (content-free) and leaves the sample
unchanged; when picks are used, `voice_examples_learned` logs their `count` only, never the text.
Without a draft store, or with voice matching off, the examples are exactly as in 8.1.

### 8.3 Drafts and the judge (PUB-105, PUB-139)

With `caption_candidates` above 1 (`service_limits.yaml`, 3 as shipped), web Analyze and publish runs
write that many drafts per photo at the same time. Each draft holds one caption per platform. Then a
rule gate looks at every caption:

1. **Text check.** A caption that invites the viewer's fantasy is rejected without asking the judge.
2. **Judge.** `CaptionJudge` (`services/caption_judge.py`) sends the vision model the persona, the voice
   examples, the analysis and the caption, and gets a score from 1 to 5. Only a 1 rejects.

Of the drafts that pass, the one least similar to the caption history is kept. The scores of the others do
not rank them: the judge agrees too weakly with the owner's own scores for that. When no draft passes, the
one with the fewest rejected platforms is kept. A judge call that fails counts as a pass.

A rejection has a name from a fixed list:

| Name | The caption |
|---|---|
| `invites_viewer` | Asks the viewer something or invites a fantasy (also the text check) |
| `invented_sound` | Has a sound that cannot be seen, or a quiet or silent room |
| `invented_detail` | Has an invented scent, thought, feeling or story |
| `photographer_acts` | Lets the photographer handle, direct, tie, pose or react |
| `frame_word` | Uses "frame", "framed" or "framing" |
| `unusable` | Scores 1 for another reason |
| `unknown` | Was rejected, but the judge gave no name from this list |

**Where to see it.** `caption_judge_scored` logs `score` and, for a 1, `rule`. `caption_candidates_selected`
logs `passed` and `rejected_rules`, a count per name. Neither holds caption text or the judge's reason. When
a kept caption breaks a rule, web Analyze returns it in `broken_rules` and the page names it in the
activity line. It is not stored, so a caption served from the sidecar has no note.

**Comparing judges.** `scripts/caption_eval.py --calibrate` compares the judge with the owner's scores
(paid calls). Before PUB-139 was released, the judge with rule names was compared with the one before it, on 48 captions,
three runs each: rank agreement 0.19 to 0.26 against 0.06 to 0.17, and 13 to 14 rejections against 11 to 12.
