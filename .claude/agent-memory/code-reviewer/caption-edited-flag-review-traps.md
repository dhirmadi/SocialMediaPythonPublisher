---
name: caption-edited-flag-review-traps
description: PUB-098 caption_edited/caption_source per-platform review — redundant read-failed guard is an equivalent mutant, legacy single override loses _has_operator_caption protection
metadata:
  type: project
---

PUB-098 (2026-12-02): `caption_edited` is now derived (False when every submitted platform equals `caption_generated` after strip); history `caption_source` is per platform via `caption_source_by_platform`.

- The `if override_sidecar_update_failed` guard in the history source block is an **equivalent mutant**: a failed update leaves `override_sidecar_view = None`, and `unedited_platforms(None, ...)` is already empty. Don't flag "mutant survives" as a test gap there.
- Sidecar flag checks all `publish_targets` (failed ones too, matching `caption_submitted`); history checks only successful platforms. Both compare RAW override text, not `format_caption` output. The web route strips captions before the workflow, which is why strip-equality matters.
- Legacy single `caption` body (no `captions` dict) writes no `caption_submitted`; with `caption_edited: False`, `web/service.py::_has_operator_caption` is now False, so the PUB-051 SD-missing guard no longer stops Analyze regenerating. The dict path is unaffected because it always writes `caption_submitted`.
- `publish_variant_render_failed` warnings in the `caption_pipeline_fakes` rig are noise, not a failure.

**Why:** these were the non-obvious points in the PUB-098 review.
**How to apply:** on any later change to the edit/source derivation, check these three paths: legacy override, partial publish, and read failure.
