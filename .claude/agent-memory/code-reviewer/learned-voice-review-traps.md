---
name: learned-voice-review-traps
description: PUB-101 learned voice examples - normalized learned text vs raw history exclude leaks (#tags, newlines); picks-first budget cut evicts profile; web exclude untested
metadata:
  type: project
---

PUB-101 (CaptionDraftStore.learned_voice_examples + blend_voice_examples) review on 2026-12-03:

- caption history (CaptionStore) and draft published_text store the SAME string (both from
  `_published_captions`). The learned side strips hashtags and collapses whitespace; if the
  exclude comparison only strip()s the raw history text, telegram captions with #tags and any
  multi-line caption (email keeps "\n") leak through. Tests use single-line ASCII HISTORY_LINE,
  so they pass. Probe: format_caption(platform, raw) -> normalize -> blend(exclude=[published]).
- truncate_voice_profile_to_budget `break`s at the first entry over budget (500 tokens ~2000
  chars). Putting learned picks first means a long telegram edit (limit 4096) evicts every
  profile line or empties the block. FetLife email (240 chars) is safe.
- Web Analyze test seeds no caption-history rows, so dropping `exclude=` in web/service.py survives.

**Why:** any feature mixing normalized DB text with raw prompt text hits this compare-key mismatch.
**How to apply:** compare on one normalization key on both sides; check ordering vs budget cut.
See [[caption-draft-store-review-traps]], [[mutation-check-review-technique]].
