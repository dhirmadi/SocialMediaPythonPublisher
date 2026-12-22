# PUB-111 — Strip Image Metadata: Implementation Summary

**Status:** Done — shipped in PR #419, deployed 2026-12-22
**Date:** 2026-12-22

## Files Changed
- `utils/images.py`: new `render_clean_variant`. It applies orientation, resizes only when wider, keeps the format of the decoded image (PNG stays PNG, everything else JPEG q90 converted to RGB where needed), keeps the ICC profile, writes no source info, and removes a partly written file. `resize_image_bytes` applies orientation and writes no info.
- `core/workflow.py` `_render_publish_variants`: every platform gets a clean copy. On a failed render the platform is left out and marked failed ("variant render failed"); there is no `tmp_path` fallback. A failed chmod is logged and the copy is still used.
- `services/managed_storage.py`: thumbnails apply orientation, convert alpha, palette and I;16 images to RGB, and write no info (PNG keeps transparency). `THUMBNAIL_RENDER_VERSION = "r2"`; key `<etag>.r2.jpg`.
- `web/service.py`: thumbnail URL `?v=<etag>.r2`. `trusted_thumbnail_version` accepts both forms.
- `web/auth.py`: `_strict_header_auth_satisfied` extracted from `require_admin`, with behaviour unchanged. New `is_admin_session`.
- `web/app.py`: `temp_url` is null unless `is_admin_session` holds. `web/models.py`: `temp_url: str | None`. `index.html`: Full Size is hidden without a link.
- `web/routers/library.py`: explicit pixel-count check; above `MAX_IMAGE_PIXELS` the upload gets 415.
- Docs: SPECIFICATION.md, ARCHITECTURE.md, CONFIGURATION.md.
- Tests: four new files plus an e2e file; superseded tests in `test_publish_variants.py` and the thumbnail key/URL tests; the fakes in about 9 files now serve real tiny images (3 expected hashes recomputed from the new bytes).

## Acceptance Criteria
- [x] AC1–AC7: `test_publish_variant_metadata.py`, namely `test_narrow_jpeg_variants_carry_no_embedded_metadata`, `test_widthless_platform_gets_reencoded_png_without_text_chunks`, `test_rotated_variant_is_upright_without_orientation_tag`, `test_variant_keeps_icc_profile`, `test_variant_format_follows_decoded_image`, `test_render_failure_skips_platform_and_marks_failed`, `test_publishing_leaves_source_bytes_unchanged`
- [x] AC8/AC9: `test_thumbnail_renders_for_every_png_mode`, `test_thumbnail_is_upright_for_orientation_6`, `test_vision_resize_is_upright_for_orientation_6`
- [x] AC10: `test_public_view_gets_no_original_link`, `test_admin_gets_original_link`, `test_image_response_temp_url_is_optional`
- [x] AC11: `e2e/test_original_link_ui.py::test_full_size_button_hidden_without_original_link`
- [x] AC12: `test_upload_between_limit_and_double_is_refused`
- [x] AC13: no issue closed
- [x] AC14: `test_thumbnail_and_vision_bytes_carry_no_source_comment`, `test_thumbnail_key_and_url_carry_render_version`
- [x] AC15: `test_strict_header_mode_cookie_only_gets_no_original_link`

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit ✅ (baseline: one line shift, web/app.py 333→334)
- Tests: 2993 passed, 2 skipped (seed 280912501); e2e 31 passed
- Coverage: 95% overall

## Subagent Verdicts
- `code-reviewer`: APPROVE WITH NITS. All behaviour mutations were killed; the nits are resolved in the review round (AC14/AC15, stronger tests).
- `security-auditor`: APPROVE WITH NOTES (W1 COM comment in thumbnails → AC14; W2 strict mode → AC15). The focused re-audit of the auth refactor and the thumbnail version approved.

## Notes
- Owner decisions 2026-12-22: no strip at upload; non-admin viewers get no original link.
- `temp_url` is now null for Bearer/Basic machine clients as well (they are not admin sessions).
- Earlier thumbnails remain in R2 under their old keys, unused (a few MB).
- Remaining hardening is tracked separately.
