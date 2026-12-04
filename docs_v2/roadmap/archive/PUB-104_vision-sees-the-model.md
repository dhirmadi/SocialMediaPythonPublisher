# PUB-104: The Vision Analysis Sees the Model, Not Only the Rope

| Field | Value |
|-------|-------|
| **ID** | PUB-104 |
| **Category** | AI |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Shipped date** | 2026-12-04 |
| **Issue** | none filed: step 4 of the 2026-12-03 caption improvement plan |
| **Dependencies** | PUB-099 (Done), PUB-103 (Done: the judged rounds that found this) |

**Verified:** PR [#377](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/377) (prompts, merge commit `1e7c554`, v62) and PR [#378](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/378) (AC4 high-detail default, merge commit `a314e5a`, v63). No migrations. PR record: 2276 passed; CI green on both; all 7 Test-first target names present verbatim. Rollout step 3 (the tenant persona line) is the owner's config edit, not part of this item. No issue to close (none filed).

## User Story

As the owner, I want captions that say what the model does and how she looks, with the rope named
for what it is, so that the caption is about her and not an inventory of rope.

## Problem

On 2026-12-04 the owner scored 20 fresh captions and noted, photo by photo, what they missed: her
cheeky look, that she sits at the photographer's feet looking up, the strength of a suspension, a
mirror showing her from behind, nipple clamps (written as "metal ornaments"), a tangram fox, and the
tie itself (a takate kote written as "decorative rope wraps").

The analyses show why. Production runs vision at `detail: low` (about 512 px; `high` only in the
fallback), and the vision prompt asks for neutral metadata, so `pose`, `subject` and `camera` stay
thin and `distinctive_detail` is nearly always the rope. The caption rules then say "open by naming a
physical object visible in this photo", so 9 of 20 captions opened on the rope.

A read-only experiment on the same 20 photos ran vision at `detail: high` with a subject-focus block
and added a lead-with-her caption rule. The analyses named the clamps, her expression and the camera
position; no caption opened on the rope. Blind, the owner preferred the new caption for 13 photos and
the old one for 7. The 7 old winners were the ones where the new caption lost the rope as shibari
("a complex rope harness", or no rope at all): the rope should stay, as one specific clause.

The caption rules are appended to every tenant's persona and stay tenant-neutral (#138): they say
"the person" and "props or restraints", never rope. The shibari wording belongs in the vision
prompt, which already covers rope-art traditions, and in the fetlife persona.

## Desired Outcome

Vision describes the person first: what she does, her expression and gaze, where she is relative to
the camera, a distinctive detail about her, named ties and plainly named props. Captions open on the
person and give a prop or restraint one specific clause.

## Scope

**In:**
- `config/static/ai_prompts.yaml`: a subject-focus block in `vision.user`; the opening and
  prop rules in `caption.rules`; "frame" removed from `caption.rules`.

**Out:**
- Code paths and schema fields. The vision detail default is changed in a follow-up (AC4), because
  the orchestrator cannot set it per tenant.
- The fetlife persona's shibari line: tenant material, edited in the orchestrator by the owner.
- Best-of-n selection (PUB-105).

## Acceptance Criteria

- **AC1** The vision user prompt that reaches the client (`VisionAnalyzerOpenAI.analyze`) contains a
  subject-focus block saying: `pose` gives what the person is doing and where they are relative to the
  camera and the photographer; `subject` gives their expression and where their eyes go; `camera`
  says where the camera stands relative to them (above, level, below); `distinctive_detail` prefers a
  detail of the person (expression, gesture, gaze, tension) over props or restraints; a recognisable
  rope-art tie or pattern is named (examples: takate kote, gote, futomomo, hishi, tengu, ebi,
  suspension) instead of "decorative rope"; accessories and props are named plainly and accurately
  without describing explicit anatomy or acts; a mirror reflection is described for what it shows.
  The existing metadata guidelines are unchanged.
- **AC2** `caption.rules` tells the writer to open on the person (what they are doing, their
  expression, where their eyes go, where they are relative to the photographer), never on a prop,
  restraint or piece of furniture, and to give a prop or restraint one specific clause naming what it
  is or what it does to the person, never a generic label. The old "open by naming a physical object
  visible in this photo" instruction is gone. The rules never contain "frame" (the fetlife persona
  bans the word and the model echoes prompt words), and still contain no "rope" or "kink" (#138).
- **AC3** The rules still reach the system message when a tenant supplies its own persona.
- **AC4** (rollout follow-up, owner decision 2026-12-04) `OpenAIConfig` and the `OPENAI_SETTINGS`
  loader default to `vision_detail="high"` and `vision_max_dimension=2048`, the settings the blind
  comparison ran at; an explicit value still wins. The orchestrator projects neither field (it emits
  only models, prompts and the credentials ref), so every tenant runs on this default.

## Test-first targets

| AC | Test name (exact function) | File |
|----|----------------------------|------|
| AC1 | `test_vision_prompt_asks_for_the_person_first` | `publisher_v2/tests/test_vision_subject_focus.py` |
| AC2 | `test_caption_rules_open_on_the_person` | same |
| AC2 | `test_caption_rules_stay_tenant_neutral_and_never_say_frame` | same |
| AC3 | `test_subject_rules_reach_tenant_persona_system_message` | same |
| AC4 | `test_vision_defaults_to_high_detail_at_2048` | `publisher_v2/tests/test_vision_high_detail_default.py` |
| AC4 | `test_env_settings_without_vision_keys_default_to_high` | same |
| AC4 | `test_explicit_low_detail_still_wins` | same |

Mock boundary: `install_fake_openai` / `FakeOpenAI` capturing the messages sent. No network.

## Rollout

1. Merge and deploy (prompt-only).
2. The orchestrator turned out not to project `vision_detail`, so the default changed instead
   (AC4, deployed as v63): about 4,500 vision tokens per image instead of about 1,500.
3. Owner adds the shibari line to the fetlife persona: name the tie or what the rope does to her, in
   one clause, after her.

## Risks

- A wrong tie name is worse than none; the prompt names a tie only when recognisable. Monitor the
  owner's edits (PUB-100 drafts) for tie corrections.
- Prompt words are echoed as openers (PUB-051); the block avoids scene words.
- 13–7 on 20 photos is a direction, not significance (sign test p ≈ 0.13).

## Related

- PUB-103 (judge and judged rounds), PUB-099 (repetition), PUB-051 (prompt craft), #138 (neutral
  rules), PUB-105 (best-of-n, next).
