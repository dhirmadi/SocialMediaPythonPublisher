---
name: caption-repetition-review-traps
description: PUB-099 caption repetition review - focus_details sanitizer untested, sensory focus vs overused-words conflict, history already filtered to call platforms
metadata:
  type: project
---

PUB-099 review (2026-12-03, PASS WITH NITS):

- `focus_details` runs vision text through `_sanitize_analysis_field` but no test feeds it an injection
  marker; dropping the sanitizer survives the suite. Ask for a redaction test on any new vision-to-prompt path.
- AC3 says owner-voice fields (`sensory_detail`) exempt nothing from the overused-words ban, yet AC9 feeds
  `sensory_detail` into `Focus:` lines, so one prompt can say "Focus: the quiet room" and "do not use: quiet".
- Both history producers (workflow `fetch_recent_with_angles_by_platform(platforms=list(specs))`, web/service.py)
  already restrict history to the call's platforms, so "pooled across every platform in the call" holds.
- `caption_ending`/`caption_opening` `.strip('"')` can leave an unbalanced inner quote; endings of <6-word
  captions duplicate the opening.

**Why:** non-obvious facts behind the PUB-099 verdict.
**How to apply:** on later caption prompt diffs, check new vision-derived lines for a sanitizer test and
cross-check new "avoid" lines against lines that inject owner-voice text. See [[caption-closing-nudge-review-traps]].
