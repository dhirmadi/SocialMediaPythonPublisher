---
name: email-image-cap-review-traps
description: PUB-130 email 2048 cap - ensure_max_width drops ICC and EXIF on resize (Pillow 13 does not carry icc_profile), fallback leaves partial .email file, mutation scripts denied by auto-mode
metadata:
  type: project
---

PUB-130 review (2026-12-14, email resize_width_px 2048 via #83 _render_publish_variants):

- `utils/images.ensure_max_width` saves with only `quality=`: Pillow 13 drops `icc_profile` AND EXIF on
  resize (probed). Under-width images are byte copies and keep both. Spec accepted EXIF loss as privacy;
  ICC loss (Adobe RGB / Display P3 exports, CMYK) shifts colors and was not in the spec.
- Fallback path maps the platform to tmp_path, so a half-written `{base}.{platform}{suffix}` is never
  unlinked by the finally loop (it only iterates variant_paths values).
- Email attachment filename is the variant basename (`tmpXXXX.email.jpg`).
- AC8-style preview tests that do not assert `result.success` can pass if execute dies early.
- Auto-mode classifier denied sed/perl source-mutation scripts and even a read-only scratch probe
  script in this session; a first probe importing ensure_max_width did run. Fall back to static
  reasoning and list mutation as "declined" when denied. See [[mutation-check-review-technique]].
