# PUB-111: Strip Location and Device Metadata From Everything That Leaves the System

| Field | Value |
|-------|-------|
| **ID** | PUB-111 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a publisher operator, I want published and publicly viewed images to carry no GPS or device metadata, so that a post or a public page never reveals where or with what a photo was taken.

## Problem

Re-checked against `main` at `91c15ed` (2026-12-22). Paths are relative to `publisher_v2/src/publisher_v2/`.

1. **Publish copies** were re-encoded only when an image had to be narrowed; otherwise, or when the render failed, the source file was used (`core/workflow.py` `_render_publish_variants`).
2. **Public view** (`FEATURE_AUTO_VIEW=true`) returned the presigned link to the stored original (`temp_url`) to every viewer. The UI uses it only for the Full Size button.
3. **Thumbnails** did not apply EXIF orientation and failed with a 500 on RGBA, P, PA, LA and I;16 PNGs, which upload accepts.
4. **Vision resize** did not apply EXIF orientation.
5. **Upload pixel limit:** `Image.MAX_IMAGE_PIXELS = 40_000_000` only warned between 40 and 80 MP.

## Owner decisions

- 2026-12-05: images already stored, and images the Lightroom sync writes to the bucket, are not stripped at rest.
- 2026-12-22, replacing the earlier upload-strip plan:
  - **Stored originals stay untouched; no stripping at upload.** Publish history, posted state and the catalog all key on the stored bytes (ETag/sha256). The flow pick's shoot-window penalty reads EXIF `DateTimeOriginal` from the original. Stripping at upload would break both. The former AC8 (strip at upload) and AC10 (carry history to the stripped hash) are dropped.
  - **Non-admin viewers get no link to the original.** Public view keeps thumbnails (already re-encoded without metadata); the Full Size button is not offered to them. Admin sessions are unchanged.

## Desired Outcome

Every file sent to a platform is re-encoded without metadata and correctly oriented. Nothing reaches a non-admin viewer except metadata-free renders.

## Scope

**In scope:**
- Re-encode every publish copy for every platform. This covers images within width and platforms without a width: orientation applied, ICC profile kept, no EXIF/XMP/IPTC/PNG text. The output format follows the decoded image (JPEG→JPEG, PNG→PNG), not the file extension.
- No fallback to the source file when a render fails: that platform is not sent and is reported failed.
- Orientation and mode conversion in thumbnails and in vision resizing.
- `temp_url` only for admin requests. It is `null` otherwise, and the UI hides Full Size when it is `null`.
- Upload refuses images above `MAX_IMAGE_PIXELS` with 415.

**Out of scope:**
- Changing stored originals: no upload strip, no pass over the bucket.
- Lightroom export settings.
- Visible watermarks.

## Acceptance Criteria

- **AC1:** Given a 1000 px wide JPEG with GPS EXIF, XMP and a camera serial, when published to Telegram and email, then neither sent file contains EXIF, XMP, IPTC or PNG text chunks. This holds although the image is within both widths.
- **AC2:** Given a PNG with tEXt/iTXt chunks, when published to a platform with no `resize_width_px`, then the sent file is a re-encoded PNG without those chunks.
- **AC3:** Given a JPEG with orientation 6, both narrower and wider than the platform width, then the sent variant is upright (width and height swapped relative to the stored pixels) and carries no orientation tag.
- **AC4:** Given an image with an ICC profile, then the sent variant keeps the same profile.
- **AC5:** Given PNG bytes stored under a `.jpg` name, and an RGBA PNG, then the variant renders without error in the image's own format.
- **AC6:** Given the variant render fails for one platform, then that publisher is not called, its result is failed with error `"variant render failed"`, its publish record is marked failed (not posted, not unknown), and the other platforms still publish. The source file is never sent.
- **AC7:** Publishing does not change the stored object or the downloaded source temp file: bytes before and after are equal.
- **AC8:** Given RGBA, P, PA, LA and I;16 PNGs, then `GET /api/images/{f}/thumbnail` returns 200 with a JPEG.
- **AC9:** Given a stored JPEG with orientation 6, then its thumbnail and the bytes from `resize_image_bytes` are upright.
- **AC10:** Given public view on (`auto_view_enabled`) and no admin session, then `GET /api/images/random` and `GET /api/images/{filename}` return `temp_url: null`. With an admin session, `temp_url` is the presigned link as before. `ImageResponse.temp_url` becomes `str | None`.
- **AC11:** Given `temp_url` is `null`, then the UI does not show the Full Size button. Given it is set, the behaviour is unchanged.
- **AC12:** Given an upload whose pixel count is above `Image.MAX_IMAGE_PIXELS` but below twice that, then upload returns 415 and nothing is stored.
- **AC13:** No GitHub issue is closed by this item.
- **AC14:** Thumbnails and the vision-resized bytes carry no JPEG comment (COM) or other `info` text from the source. Thumbnails are stored and addressed under a render version (stored key and `?v=` URL both change), so thumbnails rendered before this item are rendered again on first view rather than served from R2 or browser cache.
- **AC15:** With strict header mode on (`WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE`), a request with the admin cookie but no valid header gets `temp_url: null` — the same rule `require_admin` applies. #197 is a thumbnail concurrency issue owned by PUB-053.

## Implementation Notes

- One helper renders a clean variant. It opens the image, runs `ImageOps.exif_transpose`, resizes only when wider than the width (or never, without a width), and saves in `img.format`:
  - JPEG: convert modes JPEG cannot hold to RGB, quality 90.
  - PNG: as is.
  - Pass `icc_profile` when present. Never pass `exif=` or `pnginfo=`.
  - The variant file extension follows the output format.
- `ensure_max_width` keeps its signature for other callers, or is replaced at its call site only; no other behaviour change.
- AC6: record the failure through the same path as a publisher exception, so lease handling stays as it is today (#139).
- Thumbnails: `exif_transpose`, then convert to RGB (composite alpha on white) before the JPEG save.
- AC10: decide per request with `is_admin_request(request)`; `verify_view_permissions` is unchanged. The API change is additive (nullable field); admin clients see no difference.
- AC12: in `_verify_image_bytes`, treat `Image.DecompressionBombWarning` as an error (e.g. `warnings.catch_warnings()` + `simplefilter("error", Image.DecompressionBombWarning)`). Do not change the global filter.
- Test images are built in memory with Pillow; no binary fixtures.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`; re-checked 2026-12-22 at `91c15ed`.
- PUB-130 (email width 2048, ICC kept on resize), PUB-131 (`image_features` reads the original), PUB-133 (flow pick shoot-window penalty).
- PUB-053 / #197 (thumbnail decode concurrency; not closed here).

## Change Log

- 2026-12-05 — Added AC8 and AC9 (upload strip, thumbnail/vision orientation); recorded open points on stored images and content hashes.
- 2026-12-05 — Owner decisions recorded: stored files stay as they are; added AC10 (already published original recognised).
- 2026-12-22 — Review round: added AC14 (thumbnail/vision COM comment, thumbnail render version so earlier thumbnails re-render) and AC15 (strict header mode for the original link).
- 2026-12-22 — Rewritten against `91c15ed`. Owner decision: no upload strip (former AC8/AC10 dropped, history and capture time keep working); non-admin viewers get no original link (new AC10/AC11). Added: narrow images and width-less platforms (AC1/AC2), format follows the decoded image (AC5), failure reporting (AC6). The pixel limit now covers the 40–80 MP warning band (AC12). Status Hardened.
- 2026-12-22 — Shipped in PR #419. Status Done; archived.
