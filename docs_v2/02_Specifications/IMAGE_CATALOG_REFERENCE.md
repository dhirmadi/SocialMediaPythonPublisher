# Image Catalog — Reference for Consumers (PUB-131)

The image catalog keeps one vision analysis per image, so features that choose, order or describe
images can read it without calling OpenAI again. This page is the contract for code that **reads** the
catalog. How to run and operate it is in
[CONFIGURATION.md → Image catalog (PUB-131)](../05_Configuration/CONFIGURATION.md). Its design and
acceptance criteria are in [PUB-131](../roadmap/PUB-131_image-catalog-batch-backfill.md).

**State on 2026-12-17:** production (`fetlife-production-org`, Hetzner Postgres) holds 2,424 rows, all
`ok`. That is every image in root, keep and archive at the time of the backfill. Model `gpt-6-luna`,
prompt `vision-2026-12-16`, schema `labels-1`.

## Where the data lives

| | |
|---|---|
| Table | `pv2_image_catalog` (migration `007_create_image_catalog`) |
| ORM model | `publisher_v2.db.models.ImageCatalog` |
| Repository | `publisher_v2.db.image_catalog_store.ImageCatalogStore` |
| Label vocabulary | `publisher_v2.services.catalog_labels` (`CLOSED_FIELDS`, `CatalogLabels`, versions) |
| Written by | `python -m publisher_v2.tools.catalog --mode sync`, the sync that a web upload starts, and the phase-2 hooks in web Analyze, publish and the library actions. See [Freshness](#freshness). |

The catalog needs `DATABASE_URL`. Without a database there is no catalog, and a consumer must fall back to
its behaviour without one. See [Rules for consumers](#rules-for-consumers).

## Keys and identity

- **Path key, unique:** `(tenant, folder, filename)`.
  - `tenant` is `runtime.tenant`, the same value the web service and the publish store use.
  - `folder` is the full storage key prefix, with no leading or trailing slash: for example
    `fetlife/fetlife` (root), `fetlife/fetlife/keep`, `fetlife/fetlife/archive`.
    The names of keep and archive come from the tenant's config.
  - `filename` is the object name, for example `210724_FL_9602.jpg`.
- **Content key, indexed:** `(tenant, sha256)`. `sha256` is the hex SHA-256 of the original stored bytes.
  It is the same value `WorkflowOrchestrator` computes for the image it selects
  (`hashlib.sha256(content).hexdigest()`), so a pipeline can find an image's row by its hash
  whatever folder the image is in now.
- The same bytes at two paths give two rows, and the second copies the first row's analysis.
  `find_by_sha` returns every row for a hash.

Folders covered: root, keep and archive. The remove (reject) folder is never catalogued.

## Columns

### Status (read this first)

| Column | Meaning |
|---|---|
| `status` | `ok`, `empty_reply`, `refused` or `failed`. **Only `ok` rows carry an analysis and labels.** |
| `error_category` | Null when `ok`. `failed` rows: `storage`, `decode` or `openai`. `refused` rows: `refusal` or `content_filter`. `empty_reply` rows: `length`, `empty_reply` or `empty_description`. |
| `attempts` | How many runs ended without `ok`. The catalog stops retrying at 3, until a version changes. |

### Analysis

| Column | Meaning |
|---|---|
| `analysis` | JSON, equal to `dataclasses.asdict(ImageAnalysis)` (`publisher_v2.core.models`): `description`, `mood`, `tags`, `nsfw`, `safety_labels`, `sd_caption`, `subject`, `style`, `lighting`, `camera`, `clothing_or_accessories`, `aesthetic_terms`, `pose`, `composition`, `background`, `color_palette`, `alt_text`, `distinctive_detail` and the caption-facing fields. Only `description` and `mood` are certain to be filled. Rebuild the object with `ImageAnalysis(**row.analysis)`. |

### Labels (closed choices)

Each label column holds one value from a fixed list. Values are lower case, with underscores.

| Column | Allowed values |
|---|---|
| `location` | `bed`, `bedroom`, `window`, `studio_light`, `studio_dark`, `couch`, `dojo`, `bathroom`, `terrace`, `other` |
| `restraint` | `rope`, `leather_or_strap`, `other`, `none` |
| `tie_type` | `chest_harness`, `karada`, `hishi`, `futomomo`, `hip_harness`, `ebi`, `suspension`, `column_tie`, `other`, `unsure`, `none` |
| `rope_material` | `natural_jute_hemp`, `white_cotton`, `coloured`, `other`, `none` |
| `pose_family` | `standing`, `seated`, `kneeling`, `reclining`, `floor`, `suspended` (or `other`, see below) |
| `framing` | `close_up`, `half_body`, `full_body` (or `other`) |
| `colour_mode` | `bw`, `colour` (or `other`) |
| `light_key` | `high_key`, `low_key`, `mixed` (or `other`) |
| `face_visible` | `yes`, `partly`, `no` (or `other`) |
| `intensity` | Integer 1–5, or null |

Rules behind the values:

- **`other` can mean two things.** It is a real answer where the list includes it. In every field it
  also stands for a reply the model gave outside the list or left out. That happens in about 0.2% of
  rows (4–6 per field in the backfill; none for `tie_type` and `intensity`). Treat `other` as
  "no usable label".
- **`tie_type` and `rope_material` are `none` whenever `restraint` is not `rope`.**
- `takate_kote`, `gote` and `tengu` are stored as `chest_harness`.
- `intensity` is null when the model gave no valid 1–5 value.
- Use the tuples in `catalog_labels` in code, not copies of these lists.
  `SCHEMA_VERSION` changes when the lists change.

### Image features (computed from the bytes, no model)

| Column | Meaning |
|---|---|
| `width`, `height` | Pixels after EXIF rotation |
| `orientation` | `landscape`, `portrait` or `square` |
| `dhash` | 64-bit difference hash as 16 hex characters. Images with a small Hamming distance look alike: `bin(int(a, 16) ^ int(b, 16)).count("1")`. |
| `captured_at` | EXIF `DateTimeOriginal`, naive local camera time. Null when the file has none. |
| `size`, `etag` | Object size and storage ETag at the last sync |

### Versions and bookkeeping

| Column | Meaning |
|---|---|
| `model_version` | Vision model that wrote the row, for example `gpt-6-luna` |
| `prompt_version` | `catalog_labels.PROMPT_VERSION` at the time |
| `schema_version` | `catalog_labels.SCHEMA_VERSION` at the time |
| `sidecar_written` | True when the catalog wrote the image's `.txt` sidecar. It only writes one where none existed. |
| `created_at`, `updated_at` | Row timestamps (UTC) |

## How good the labels are

The owner checked `tie_type` on 50 images on 2026-12-16. 37 were right (74%), above the 70% bar. Of the
13 wrong, 10 should have been `other`: **the model names a tie (`karada`, `chest_harness`) where there is
none.** Use `tie_type` as a soft signal, for ranking or variety, not as a hard filter. The other labels
were not checked one by one. Check a sample before relying on a label for anything the audience sees.

The labels never reach captions. They are kept apart from `ImageAnalysis` on purpose, because
`caption_judge` reads every `ImageAnalysis` field (PUB-131 AC14). A feature that puts labels into a
caption or judge prompt needs its own leakage check.

## Freshness

Phase 2 is live: the catalog is updated at the moment of each action, and a sync after uploads covers
the rest. Hook writes are best effort. If one fails, the action still succeeds, a warning is logged,
and the next sync corrects the row.

| Event | Effect on the catalog |
|---|---|
| New image uploaded | A sync starts after `CATALOG_SYNC_DEBOUNCE_SECONDS` (default 60) without another successful upload, and adds the row. |
| Upload with overwrite | The row's size and ETag are cleared, so the next `plan` or sync re-analyses the image. |
| Image analysed in the web UI (fresh, not from the sidecar cache) | The row is created or updated with the labels. The SHA-256 and features are set when the bytes were read. A cache hit leaves the row as it is. |
| Image published with vision (not preview, debug or dry-publish) | The row is created or updated before the archive step. |
| Image published (root → archive), Keep, library move | The row's folder changes. |
| Remove, library delete | The row is deleted. Moving a removed image back gives it a fresh row at the next sync. |
| Change made directly in R2 | Not seen until the next sync, which reconciles by size, ETag and SHA-256. |

A sync handles only new, changed, failed or out-of-date images, so it is quick and cheap: about 10
seconds and $0.001 per new image. The upload-triggered sync runs in the web process under the tenant's
lock; a CLI run at the same time makes it wait, with one follow-up queued. On the Eco dyno a very large
upload can outlast the idle timeout: run the CLI sync with the keep-alive instead
(`CONFIGURATION.md`, "Image catalog").

## Store API (`ImageCatalogStore`)

Built on a session factory from `publisher_v2.db.init_db`. Every method raises on a database error;
the caller decides how to degrade.

| Method | Use |
|---|---|
| `get(tenant, folder, filename)` | One row by path, or None |
| `find_by_sha(tenant, sha256)` | All rows for the same bytes, ordered by folder and filename |
| `list_rows(tenant)` | Every row of a tenant, with the analysis JSON. About 2,400 rows today. |
| `flow_snapshot(tenant)` | PUB-133. Column-projected read as `FlowRow` (folder, filename, etag, sha256, status, location, intensity, framing, dhash, captured_at, last_published_at), without the analysis JSON. Used by the flow ranker. |
| `mark_published(tenant, sha256, at, *, only_missing=False)` | PUB-133. Sets `last_published_at` on every row of the tenant with that sha256 where it is null or older, or with `only_missing` only where it is null; returns the count. Never moves a timestamp back. |
| `upsert`, `copy_analysis`, `move`, `delete`, `mark_changed` | Writes, for the catalog tool and the phase-2 hooks (`services/catalog_hooks.py`, which swallow errors) |

There is no filtered query yet, such as "ok rows in root with `location = dojo`". A feature that needs
one should add a method to `ImageCatalogStore` with its own tests. Don't put SQL in the pipeline.

`last_published_at` (migration 008, nullable, timezone-aware) is the publish history. `move` updates a row in place, so it survives the archive move; a row delete (Remove, orphan) loses it.

## Rules for consumers

1. Filter on `status == "ok"` before reading `analysis` or labels.
2. Find the image by `(tenant, sha256)` when you have its bytes; fall back to the path.
3. Missing row, no database, or a database error: carry on without the catalog. Publishing must never
   depend on it.
4. Treat `other`, `unsure` and null `intensity` as unknown.
5. Read only. Writes go through the catalog tool or the phase-2 hooks, so versions and attempts stay
   consistent.
6. Don't log the analysis text or image names at INFO in new code paths without need. The analysis
   describes intimate images.
