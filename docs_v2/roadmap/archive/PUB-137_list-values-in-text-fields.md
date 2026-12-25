# PUB-137: Store list replies in text fields as plain text

| Field | Value |
|-------|-------|
| **ID** | PUB-137 |
| **Category** | AI |
| **Priority** | P3 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

**Verified:** PR #431, merge `983dea4`; 3,670 tests passed, 96% coverage, 39 browser tests passed. Staging v335: a sidecar with an old list palette was read twice without a warning, and a new analysis was saved. Production v89 (2026-12-24).

## Problem (checked against `acd084d`, 2026-12-24)

The vision prompt asks for `color_palette` as an array, while `ImageAnalysis.color_palette` and the documented sidecar format are plain text (`black, white, gray`). `_opt_str` (`services/ai.py`) converts the array with `str()`, so the sidecar holds a Python list: `# color_palette: ['#1a1a1a', '#c8a27a']`. The sidecar reader takes the leading `[` for JSON, fails on the single quotes, keeps the raw text and logs `sidecar_metadata_json_invalid` on every read.

Nothing is lost and captions are not affected, but the repeated warning can hide a sidecar that is really damaged. Every other text field takes the same path if the model returns an array for it. An empty array is stored as the text `[]`.

## Desired Outcome

New sidecars hold readable text in text fields, existing ones are read without a false warning, and a damaged value is still reported.

## Scope

**In scope:**
- `services/ai.py`: how a vision reply value becomes a text field
- `services/sidecar_parser.py`: reading the old form for the phase-2 text keys

**Out of scope:**
- The vision prompt, the `ImageAnalysis` field types and the sidecar keys
- Rewriting existing sidecars or catalog rows
- A JSON object returned for a text field (unchanged)
- Values that are already valid JSON in the sidecar (unchanged)

## Acceptance Criteria

- AC1: Given a vision reply where a text field is an array (test `color_palette`, `subject`, `description` and `mood`), when it is parsed, then the field is the items joined with `, `, each stripped, with null and blank items dropped.
- AC2: Given an array that is empty or has only null or blank items, then an optional field is `None`, and `description` and `mood` are empty text.
- AC3: Given a string, a number or null, then the result is what it is today.
- AC4: Given an analysis from AC1, when its sidecar is built and read back, then `color_palette` is the same plain text and no warning is logged.
- AC5: Given an existing sidecar with a phase-2 text key holding a Python list of strings (`['#1a1a1a', '#c8a27a']`), when it is read, then the value is `#1a1a1a, #c8a27a` and nothing is logged.
- AC6: Given a text key whose bracketed value is neither JSON nor a plain list of strings (cut off, a nested list, an expression), when it is read, then the raw text is kept and `sidecar_metadata_json_invalid` is logged, as today.
- AC7: Given the same Python list under any other key (test `caption` and `tags`), then the behaviour is as today: raw text kept and the warning logged.
- AC8: This item closes no GitHub issue.

## Implementation Notes

- One conversion function in `services/ai.py`, also used for `description` and `mood`, which call `str()` directly today.
- The reader derives its key set from `_PHASE2_TEXT_FIELDS` in `utils/captions.py` (the sidecar names, for example `materials`), so the two cannot drift apart.
- Recover with `ast.literal_eval` under the same guards as `_recover_python_repr_mapping`; no other evaluation.
- No recovery log for these keys: nothing was lost, and a log on every read is the problem being fixed. A later sidecar update writes the recovered text back in the new form.
- Items of a reply array that are not strings are converted with `str()`. When reading an old list, items are stripped and blank ones dropped, as for a reply; a list that leaves nothing stays raw and is reported.
- Accepted as rare: an old list containing a null or a number stays raw and is reported (AC6); a text value that itself starts with `[` is still reported on read, as today.

## Change Log

- 2026-12-24 — Created after the owner asked for the cause of the `color_palette` warnings; owner approved the build.
- 2026-12-24 — Shipped in PR #431; Status Done, archived. Reading a newly written sidecar back is covered by automated tests only.
