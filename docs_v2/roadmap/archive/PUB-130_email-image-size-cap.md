# PUB-130: Cap the Image Size Sent by Email

| Field | Value |
|-------|-------|
| **ID** | PUB-130 |
| **Category** | Publishing |
| **Priority** | P2 |
| **Effort** | XS |
| **Status** | Done |
| **Shipped date** | 2026-12-14 |
| **Dependencies** | — |

**Verified:** PR [#387](https://github.com/dhirmadi/SocialMediaPythonPublisher/pull/387), merge commit `d8c0a22`. 2326 passed / 2 skipped in random order (seed 2783053671), coverage 94% overall; ruff check + ruff format --check clean; mypy clean (see `PUB-130_summary.md`). Deployed to production as v71. No delivery review record; archived 2026-12-19 from the merged PR.

## User Story

As the owner, I want the emailed photo to stay a few megabytes at most, so that a full-resolution camera original does not go out as a 15 MB attachment.

## Problem

On 2026-12-14 the email publisher attached `323A0553.jpg` at 15.3 MB. The usual post is 1–4 MB (archive median 2.9 MB).

The file was not altered on the way. It is a camera original (`323A…` name) that was never exported smaller, unlike the `YYMMDD_FL_NNNN.jpg` files. The email path sends whatever is stored:

- `config/static/platform_limits.yaml` and the `PlatformLimitsConfig` defaults in `config/static_loader.py` set `resize_width_px: 1280` for Telegram only.
- `WorkflowOrchestrator._render_publish_variants` (`core/workflow.py`, #83) gives a platform with no width the untouched source path, so email attaches the original bytes.

As of 2026-12-14 the production queue (R2 `heroku`, `fetlife/fetlife/`) holds 1,450 images: 136 `323A…` files with a median of 14.5 MB, and 98 images over 10 MB. Without a cap, about one post in ten will send a 10–15 MB attachment.

## Desired Outcome

The email publisher gets a downsized variant, like Telegram, rendered by the existing per-platform variant step. An image already within the limit is sent unchanged.

## Scope

**In scope:**
- A `resize_width_px` for `email` in `platform_limits.yaml` and in the `PlatformLimitsConfig.email` default, so both agree.
- Rewording the #83 test docstring and comments in `publisher_v2/tests/test_publish_variants.py` that say email receives the untouched original. This is a deliberate contract change from this item, not a test fix. Their assertions stay as they are (see Implementation Notes).
- The `_render_publish_variants` docstring in `core/workflow.py`, which names email as the example of a platform with no width.
- Docs: none outside the roadmap and the archived epics state that email sends the original (checked during hardening, 2026-12-14), so no `docs_v2/` page changes.

**Out of scope:**
- Re-exporting or rewriting the stored originals in R2. The archive keeps full resolution.
- Capping by bytes, or capping height for portrait images. `ensure_max_width` caps width only. See Risks.
- Telegram's width (stays 1280).
- Thumbnails, the vision-analysis resize (`resize_image_bytes`), and upload limits.

## Acceptance Criteria

The email width is **2048 px**. "Width" means the width after EXIF orientation is applied, as `ensure_max_width` measures it.

- **AC1** Given a 3000×2000 JPEG source, when a publish renders variants, then the email publisher receives a JPEG of exactly 2048×1365 (width capped, aspect ratio kept, height truncated as `ensure_max_width` computes it).
- **AC2** Given a 4000×3000 JPEG source with EXIF Orientation 6 (rotate 90° clockwise), when a publish renders variants, then the email publisher receives a 2048×2730 image: orientation applied before the width is measured and capped.
- **AC3** Given a JPEG source exactly 2048 px wide, when a publish renders variants, then the email publisher receives bytes identical to the source (boundary: equal width is not resized).
- **AC4** Given a PNG source wider than 2048 px, when a publish renders variants, then the email publisher receives a PNG 2048 px wide. The source format is kept; this item does not convert formats.
- **AC5** Given the packaged `platform_limits.yaml`, and separately an empty static config directory, when the static config loads, then `platform_limits.email.resize_width_px == 2048` in both cases (YAML and `PlatformLimitsConfig` default agree).
- **AC6** Given `ensure_max_width` raises for the email variant, when a publish renders variants, then email receives the source bytes, the publish still succeeds, and `publish_variant_render_failed` is logged with `platform="email"` (#83 fallback, now reachable for email).
- **AC7** Given a 6000×4000 JPEG source, when a publish renders variants, then the email variant is 2048×1365 and its byte size is under 25% of the source's.
- **AC8** Given `execute(preview_mode=True)`, when it runs, then `ensure_max_width` is never called and no publisher's `publish()` is called (preview stays side-effect free; variants are rendered only on the real publish path).
- **AC9** Given a 2000×1000 source, when a publish renders variants, then Telegram still receives a 1280-wide variant and email and Telegram get distinct paths (#83 contract for Telegram unchanged).
- **AC10** Given this item resolves no GitHub issue, when its PR merges, then no `Closes #N` line is required. If an issue is opened for it before implementation, list it here and close it with `Closes #N` in the PR body.

## Implementation Notes

- Probably a config-only change plus tests: `_render_publish_variants` already reads `resize_width_px` per platform and writes a separate variant file, so email never touches Telegram's file.
- Width: **2048 px** (owner decision 2026-12-14), the same as the vision default (`vision_max_dimension`). `ensure_max_width` saves resized JPEGs at quality 90. A 2048-wide landscape frame comes out around 1–2 MB, and a 2048-wide portrait (2048×3072) around 2–3.5 MB.
- The temp file keeps the source's extension (`workflow.py`, `NamedTemporaryFile(suffix=...)`), and `ensure_max_width` saves by that extension. So a JPEG stays JPEG and a PNG stays PNG (AC4). Stored images are `.jpg`, `.jpeg` or `.png` only (`managed_storage._IMAGE_EXTENSIONS`).
- Preview, debug and dry-publish never reach `_render_publish_variants`: the call is inside the `not preview_mode and not dry_publish and not debug` branch of `execute`. No code change is needed for AC8; the test pins it.
- The existing #83 tests in `test_publish_variants.py` use a 2000×1000 source, below 2048, so their `received["email"]["bytes"] == source` assertions stay true. Only their docstring and comments ("email the untouched original", "Email has no resize_width_px") become wrong and must be reworded. The `_render_publish_variants` docstring's "(e.g. email)" example changes to `generic`.
- `ensure_max_width` saves without passing `exif=`, so resized email variants lose EXIF (camera, time, any GPS). That is a privacy plus. Images under the width are copied with EXIF intact, as today.
- The ICC colour profile is kept on resize (added after the final review, 2026-12-14): before this item email sent the original with its profile, and dropping it would shift the colours of Adobe RGB, Display P3 and CMYK exports. Telegram variants gain the profile too.

## Risks

- **Decided 2026-12-14 (owner): 2048 px is enough for the FetLife email upload.** Full resolution is not needed there.
- A width cap misses a narrow but very tall image, or one under the width with very large bytes (e.g. an uncompressed PNG). The current queue has no such case. A long-side or byte cap would be a follow-up.

## Success Metrics

- Email attachments for `323A…` originals drop from about 14.5 MB to under 4 MB. Checked by hand on the first `323A…` post after deploy (synthetic test images do not compress like photos, so AC7 uses a ratio instead).
- No change for the `FL_` exports already under the width.

## Related

- #83 (per-platform publish variants), which introduced `_render_publish_variants` and the "email gets the original" rule this item changes. Not closed here.
- PUB-041 (vision resize, `resize_image_bytes`) and PUB-091 (#345, JPEG draft decode). Context only.
