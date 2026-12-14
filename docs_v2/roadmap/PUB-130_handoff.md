# Implementation Handoff: PUB-130 — Cap the Image Size Sent by Email

**Hardened:** 2026-12-14
**Status:** Ready for implementation
**Plan:** [PUB-130_plan.md](PUB-130_plan.md)

## For Claude Code

### Test-first targets

| AC | Test file | Test name (exact function) |
|----|-----------|----------------------------|
| AC1 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_capped_to_2048_wide_jpeg` |
| AC2 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_applies_exif_orientation_before_capping` |
| AC3 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_at_exact_width_is_byte_identical` |
| AC4 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_keeps_png_format` |
| AC5 | `publisher_v2/tests/test_static_config_loader.py` | `test_email_resize_width_yaml_and_default_agree` |
| AC6 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_render_failure_falls_back_to_source` |
| AC7 | `publisher_v2/tests/test_publish_variants.py` | `test_email_variant_of_large_jpeg_is_under_quarter_of_source` |
| AC8 | `publisher_v2/tests/test_publish_variants.py` | `test_preview_mode_renders_no_publish_variants` |
| AC9 | `publisher_v2/tests/test_publish_variants.py` | `test_each_publisher_gets_its_own_variant` (existing #83 test, kept; comment reworded) |
| AC10 | — | No issue to close; checked in the PR body at `/verify` |

Both test files exist. Append to them; do not create or overwrite either file.

### Mock boundaries

| External service | Mock strategy | Existing fixture |
|-----------------|---------------|------------------|
| Storage (R2/Dropbox) | In-memory fake returning the source bytes | `caption_pipeline_fakes.BaseDummyStorage(images=[...], content=...)` |
| OpenAI | Stubbed AI service | `caption_pipeline_fakes.stub_ai_service()` |
| Telegram / SMTP | Never reached: a recording `Publisher` stands in | `_RecordingPublisher` in `test_publish_variants.py` |
| Pillow resize failure (AC6) | `monkeypatch.setattr("publisher_v2.utils.images.ensure_max_width", ...)`, raising only when `out_path` contains `.email` | — (`_render_publish_variants` imports it inside the function, so patching the module attribute takes effect) |

Pillow itself is not mocked anywhere else: tests build real images in memory and read the received bytes back.

### Files likely touched

| Area | Files to modify | Files to create |
|-----|-----------------|-----------------|
| Config | `publisher_v2/src/publisher_v2/config/static/platform_limits.yaml`, `publisher_v2/src/publisher_v2/config/static_loader.py` (`PlatformLimitsConfig.email` default) | — |
| Core | `publisher_v2/src/publisher_v2/core/workflow.py` (`_render_publish_variants` docstring only) | — |
| Tests | `publisher_v2/tests/test_publish_variants.py`, `publisher_v2/tests/test_static_config_loader.py` | — |

### Non-negotiables for this item

- [ ] Preview mode: variants are never rendered in preview, dry-publish or debug; AC8 pins it. No change to the gating in `execute`.
- [ ] Secrets: none touched.
- [ ] Auth: N/A (no web route changes).
- [ ] Source safety: the source temp file and the stored original are never modified (#83 `out_path` contract).
- [ ] The existing #83 assertions in `test_publish_variants.py` stay unchanged; only the module docstring and the two "email … original" comments are reworded.
- [ ] Coverage: ≥80% on affected modules.

### Hardening notes

- Effort XS, so the adversarial `architect-reviewer` pass was skipped, as the harden rules allow for trivial/S items.
- ACs were tightened: exact pixel sizes, the 2048 boundary, EXIF orientation, PNG kept as PNG, the fallback, and preview. The "under 4 MB" goal became a hand check after deploy, because synthetic images do not compress like photos.

### Claude Code command

```text
/implement docs_v2/roadmap/PUB-130_email-image-size-cap.md
```
