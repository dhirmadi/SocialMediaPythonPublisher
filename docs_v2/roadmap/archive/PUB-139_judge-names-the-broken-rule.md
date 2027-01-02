# PUB-139: The Judge Names the Rule a Caption Breaks

| Field | Value |
|-------|-------|
| **ID** | PUB-139 |
| **Category** | AI |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | PUB-103, PUB-105 |

## User Story

As the owner, I want to see when the kept caption breaks a rule, and which one, so that I can fix that part instead of finding it myself.

## Problem

With three drafts per photo (PUB-105), the judge rejects drafts that break a persona rule. Two things stay hidden:

- The log has the score, not the rule. On 2026-12-31 the judge rejected 4 of 6 texts for one photo, and nobody can tell if that was right.
- When no draft passes, the best one is used and the page says nothing.

## Scope

- The judge reply gets a third key, `rule`, with one name from a fixed list. The scoring rules do not change.
- The log records that name. Caption text and the judge's reason stay out of the log.
- Web analyze returns the platforms whose kept caption broke a rule, and the page shows it in the activity line.

**Out of scope:** changing what the judge rejects, blocking a publish, showing the rejected drafts, storing the names in the sidecar (a caption served from the cache has no note).

| Name | Meaning |
|---|---|
| `invites_viewer` | Asks the viewer something or invites a fantasy. Also used for the text check before the judge |
| `invented_sound` | A sound that cannot be seen, also a quiet or silent room |
| `invented_detail` | An invented scent, thought, feeling or story |
| `photographer_acts` | The photographer handles, directs, ties, poses or reacts |
| `frame_word` | Uses "frame", "framed" or "framing" |
| `unusable` | Scores 1 for another reason |
| `unknown` | The judge gave no name, or one that is not in this list |

## Acceptance Criteria

- AC1: Given a judge reply with a `rule` from the list, when it scores 1, then the verdict carries that name; any other text, or none, gives `unknown`, and the text itself is never logged. Given a score above 1, the verdict has no rule
- AC2: Given a rejected draft, when the log is read, then `caption_judge_scored` has `rule` and `caption_candidates_selected` has `rejected_rules`, a count per name
- AC3: Given no draft passes every rule, when web analyze answers, then `broken_rules` maps each platform whose kept caption broke a rule to its name; otherwise it is null
- AC4: Given `broken_rules`, when the page shows the answer, then the activity line names the platform and the rule in plain words
- AC5: Given the judged set, when `--calibrate` runs with the old and the new rubric, then the new one agrees with the owner's scores at least as well, apart from run-to-run noise. This is a paid check by hand, before release

## Change Log

- 2027-01-02: In production (v101). Done.
- 2027-01-01: Created after a read-only check of the judge. On staging its rejections were right; on production the reason could not be seen.
