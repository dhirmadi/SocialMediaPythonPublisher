# PUB-133: Flow-Aware Image Pick

| Field | Value |
|-------|-------|
| **ID** | PUB-133 |
| **Category** | Workflow |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-131 phase 1 (merged in #392); a complete catalog run in production |

**Shipped date:** 2026-12-17
**Verified:** PR #396, merge commit `865a3f5`; 2575 passed / 2 skipped, coverage 95% overall; ruff check, ruff format --check and mypy clean. Production v74: migration 008 applied, `backfill-history` matched 58 hashes (7 unmatched) and updated 58 records, a second run updated 0. A production publish-mode pick logged `flow_pick mode=flow` (target `studio_light`, tier 1, 1,447 candidates). The 30-day success metrics are not measured yet.

## User Story

As the owner, I want the daily image to follow a flow, staying in one location for a few days and
then moving on, with intensity changing gradually. The daily feed should read as a wave, not a
random jump each day. I don't want to plan or review a queue. It should run fully automatically.

## Problem

- **Production picks the image in the web UI.** The only production process is `web` (`Procfile`).
  - In publish mode, the UI asks `/api/images/random`, which picks with `random.choice`
    (`web/service.py:665`).
  - The owner then publishes the image shown, through `select_filename` (`web/service.py:1224`).
- **The workflow's automatic pick is random too.** The CLI and any caller without `select_filename`
  get a shuffled order (`random.shuffle`, `core/workflow.py:171` and `:261`).
- **The catalog can't be used yet.** PUB-131 built `pv2_image_catalog`, with location, pose,
  framing, colour, light and intensity labels per image, plus capture time and a near-duplicate
  hash. Nothing reads it when picking. The workflow and web service hold no catalog store
  (`core/workflow.py:76-89`).
- **The catalog has no publish history.**
  - `pv2_publish_record` is keyed on `lease_hash = selected_content_hash or selected_hash`
    (`core/workflow.py:447`), which is the listing ETag on managed storage.
  - It can be joined to catalog records by ETag. Archiving is a copy plus delete
    (`services/managed_storage.py:477`), and a single-part copy keeps the ETag, but a multipart one
    can change it.
  - A history keyed on the content hash (SHA-256) avoids that.

## Desired Outcome

- The image that publish mode shows first is the best fit for the flow, judged against what was
  posted before. Pressing "next" walks down the ranking.
- The workflow's automatic pick uses the same ranking.
- There is no stored queue. The flow follows from the publish history, so deletes, Keeps and new
  uploads need no rebuild.
- Without what it needs (database, catalog, managed storage), the pick falls back to today's random
  behaviour and says why.

## Scope

1. **Migration 008** adds a nullable, timezone-aware `last_published_at` to `pv2_image_catalog`
   (revision "008", down "007"). PUB-131 phase 3's batch table moves to migration 009. Its spec and
   handoff are updated in this item's PR.
2. **Store methods** in `db/image_catalog_store.py`:
   - **`mark_published(tenant, sha256, at)`** sets `last_published_at = at` on every record of
     the tenant with that `sha256`, where the column is null or older. It returns the count.
   - **`flow_snapshot(tenant) -> list[FlowRow]`**: a column-projected read, without the
     `analysis` JSON. `FlowRow` is a frozen dataclass with these columns: `folder`, `filename`,
     `etag`, `sha256`, `status`, `location`, `intensity`, `framing`, `dhash`, `captured_at`,
     `last_published_at`.
3. **Wiring.**
   - `WorkflowOrchestrator.__init__` gains `image_catalog_store: ImageCatalogStore | None = None`.
   - Callers build it from the same session factory as the publish store, where a database exists:
     - `app.py:111-131`
     - `web/service.py:292-311`
     - the lazy orchestrator at `web/service.py:537-546`
   - The web service keeps a reference for ranking.
4. **Recording history.**
   - **On publish:** after a publish where at least one platform succeeded (`any_success`), and not
     in preview, debug or dry-publish, the workflow calls `mark_published(tenant, selected_hash,
     now)`.
     - The call comes before the archive step.
     - It is wrapped so a failure logs `flow_pick_history_write_failed` and never fails the publish.
     - `select_filename` publishes, including every web publish, are recorded the same way.
   - **`publisher_v2.tools.catalog backfill-history --host <host> [--dry-run]`:**
     - For each `pv2_publish_record` row with status `published`, it takes the latest
       `finished_at` per `content_hash`.
     - It calls `mark_published` for each catalog record whose `etag` or `sha256` equals that
       `content_hash`.
     - It is idempotent: a re-run never moves a timestamp backwards.
     - It prints counts: hashes matched, unmatched, and records updated.
   - **After a sync:** `--mode sync` runs the same backfill as its last step. An image published
     before it was catalogued gains its history once a later sync catalogs it.
5. **The ranker:** a pure module, `services/flow_pick.py`, with
   `rank(candidates, rows, image_folder, rng) -> FlowRanking`.
   - **Inputs:**
     - `candidates`: `(filename, etag)` pairs from the listing
     - `rows`: the `flow_snapshot`
     - `rng`: a `random.Random`
   - **Output:** `FlowRanking(order: list[str], reason: FlowReason)`. `order` holds every candidate
     exactly once. There is no I/O.
   - **Definitions:**
     - **Folder match:** compare after stripping leading and trailing `/` on both sides. Catalog
       folders are stored stripped.
     - **Catalogued candidate:** a record in the image folder with the same filename, status `ok`,
       and an `etag` equal to the listing ETag.
     - **History:** the last 30 distinct non-null `sha256` values, ordered by their maximum
       `last_published_at`.
       - Each entry takes its labels from a record with that `sha256` and status `ok`. If there is
         none, its labels are null.
       - Records without `last_published_at` are not history.
     - **Real location:** any location value except `other` or null.
     - **Current run:** walk the history from newest to oldest, skipping entries without a real
       location.
       - The run's location `L` is the first real location found.
       - `r` is the number of consecutive entries with location `L`, still skipping those without
         a real location.
     - **Target length:** `T = int(first_sha, 16) % 3 + 3`, where `first_sha` is the hex `sha256`
       of the oldest entry in the current run.
     - **Near-duplicate:** a candidate whose `dhash` is within Hamming distance 6 of any history
       entry's `dhash`. A null on either side never matches.
     - **Eligible:** catalogued and not a near-duplicate.
   - **Target location:**
     - No real location in history (cold start): the real location with the most eligible
       candidates.
     - `r < T` and `L` has an eligible candidate: `L` (continue).
     - Otherwise (switch): among real locations other than `L` with at least 3 eligible candidates,
       pick the one whose latest history entry is oldest. Never used counts as oldest. If no
       location has 3, accept 1 or more.
     - **Ties:** location name, ascending.
     - No eligible candidate in any real location: no target.
   - **Tiers.** Every candidate falls into exactly one tier, and the tiers are ordered:
     1. eligible, in the target location
     2. eligible, in another real location
     3. eligible, with location `other` or null
     4. catalogued near-duplicate
     5. uncatalogued: no record, status not `ok`, or an ETag mismatch
   - **Soft score** within tiers 1–4 (lower is better), against the newest history entry:
     - **Intensity:** `2 × max(0, |Δ| − 1)`. A null on either side scores 0.
     - **Framing:** +1 when the two newest history entries and the candidate all share one
       non-null framing.
     - **Shoot:** +1 when the candidate's `captured_at` is within 3 hours of the newest entry's.
       Model repeats are allowed (owner, 2026-12-16), so this is light.
   - **Order:**
     - Shuffle the candidates with `rng`, then sort stably by (tier, score). Tier 5 stays in
       shuffled order.
     - Then pick one of the first `min(3, size)` of the first non-empty tier with
       `rng.randrange` and move it to the front.
   - **`FlowReason`** records:
     - mode `flow`
     - target location
     - `r`, `T`, and whether the run continues or switches
     - the newest entry's intensity and the chosen intensity
     - the chosen tier
     - candidate counts per tier
   - The weights and thresholds are named module constants.
6. **Fallback.** Selection falls back to today's random order, with mode `random_fallback` and one
   of these reasons:
   - `disabled`: the kill switch is on
   - `no_database`: no catalog store
   - `storage_not_managed`: the legacy listing path, or storage without catalog support
   - `catalog_read_error`: logged with the exception class only
   - `catalog_empty`: zero records for the tenant
   - `no_catalogued_candidates`
7. **Using the ranking.**
   - **Workflow:**
     - On the metadata path of `_select_image`, `random.shuffle` is replaced by the ranked order,
       or by the shuffle on fallback.
     - The legacy `list_images` path keeps its shuffle and records `storage_not_managed`.
     - The posted-hash, fast-path and download loop run unchanged over the order.
     - `select_filename` bypasses the ranker.
   - **Web:**
     - When `config.features.publish_enabled` is true, `get_random_image` returns the first image
       in ranked order that is not in `_recently_shown`. If every image has been shown, it clears
       the list and starts again, as today.
     - When `publish_enabled` is false, it stays random. The client's mode follows
       `publish_enabled` (`index.html:2865`), and curate mode also calls this endpoint
       (`index.html:1200`).
     - The route and response contract are unchanged.
   - **Snapshot cache:** the web service caches `flow_snapshot` with the image-listing TTL and
     clears it in `invalidate_image_listing` (`web/service.py:552`). That way the endpoint, which
     can be viewer-accessible with auto-view, doesn't read the database on every call. A publish
     already invalidates the listing.
8. **Kill switch.** `RuntimeSettings.flow_pick_disabled` is read from `FLOW_PICK_DISABLED` via
   `_bool_env` (`config/runtime_settings.py:45`). The truthy values are `1`, `true`, `yes` and `on`,
   case-insensitive and stripped. The default is off.
9. **Visibility.**
   - Every automatic pick, in the workflow or web, logs one `log_json` INFO line `flow_pick`. It
     carries the mode, the fallback reason or the `FlowReason` fields, and the candidate count.
     No filename, URL or secret.
   - **Preview:** `WorkflowResult` gains `pick_reason: str | None`, set only in preview.
     `utils/preview.py` gains `print_pick_reason(reason)`, which `app.py` calls in preview, for
     example "flow: window, run 3/4 (continue), intensity 2→3, tier 1".
10. **Docs:**
    - `docs_v2/03_Architecture/ARCHITECTURE.md`: selection and history
    - the operator runbook: the kill switch, the backfill, and how to read the `flow_pick` log
    - `docs_v2/roadmap/PUB-131_*`: batch moved to migration 009
    - the roadmap index entry

**Out of scope:**

- A stored or reviewable queue, or any queue UI. The owner chose fully automatic on 2026-12-16.
- Model identity. Parked until the models consent.
- Rules on colour mode, light key, pose or ties. They can be added as soft-score terms later.
- Learning from engagement.
- Captions, platforms and archive behaviour.

## Acceptance Criteria

- **AC1.** Given migration 008, `upgrade` adds a nullable `last_published_at` to `pv2_image_catalog`
  and `downgrade` removes it. The revision chain is 006 → 007 → 008.
- **AC2.** Given `mark_published`:
  - every record of the tenant with that sha256 gets the timestamp
  - a record with a newer timestamp keeps it
  - records of another tenant are untouched
- **AC3.** Given a publish where at least one platform succeeds:
  - `mark_published` is called with the published image's SHA-256 before the archive, including
    for `select_filename`
  - a publish where every platform failed, and preview, debug and dry-publish, do not call it
- **AC4.** Given `mark_published` raises during a publish, the publish result is unchanged and a
  `flow_pick_history_write_failed` warning is logged.
- **AC5.** Given `backfill-history`:
  - records matching a `published` publish record by `etag` or `sha256` get its latest `finished_at`
  - a second run changes nothing
  - an existing newer timestamp is kept
  - `--dry-run` writes nothing
  - the summary prints matched, unmatched and updated counts
- **AC6.** Given a sync run, its last step runs the history backfill.
- **AC7.** Given two records with the same sha256 in different folders, both with
  `last_published_at`, the history counts that sha once.
- **AC8.** Given history newest-first `window, window, bed`, and a run whose first sha gives
  `T = 4`, then `r = 2` and the top pick is in `window`.
  - A history entry with location `other` or null between the two `window` entries is skipped and
    `r` is still 2.
- **AC9.** Given `r >= T`:
  - the top pick is in the least recently used other real location with at least 3 eligible
    candidates
  - a never-used location beats a used one
  - ties go by name, ascending
- **AC10.** Given the run's location has no eligible candidate, the run switches early, by AC9's
  rule.
- **AC11.** Given no location has 3 eligible candidates, a location with 1 or 2 is chosen.
- **AC12.** Given `first_sha = "00…03"` (hex, 64 characters), `T = 3`. The value is
  `int(first_sha, 16) % 3 + 3` and is the same on every call.
- **AC13.** Given a mix of candidates, the order respects the tiers 1 to 5: target location, other
  real location, `other`/null, near-duplicate, uncatalogued.
- **AC14.** Given a candidate within dHash distance 6 of a history entry, it is in tier 4. Given a
  null dhash on either side, it is never a near-duplicate.
- **AC15.** Given the newest entry has intensity 2:
  - a tier-1 candidate with intensity 5 scores 4, and one with 3 scores 0
  - a null intensity scores 0
  - the framing and shoot rules each add 1 when they apply
- **AC16.** Given a seeded `rng`:
  - the ranking is deterministic
  - the top pick is always one of the first 3 of the first non-empty tier, or of fewer when the tier
    is smaller
  - `order` contains every candidate exactly once
- **AC17.** Given no real location in history, the target is the real location with the most
  eligible candidates, ties by name.
- **AC18.** Given each fallback reason (disabled, no database, legacy storage, read error, empty
  catalog, no catalogued candidates), the order is random and the `flow_pick` line has mode
  `random_fallback` and that reason.
- **AC19.** Given the workflow picks automatically on managed storage:
  - it tries candidates in ranked order
  - posted-hash checks are unchanged
  - `select_filename` bypasses the ranker
- **AC20.** Given web with `publish_enabled` true:
  - `/api/images/random` returns the best-ranked image not recently shown, and repeated calls walk
    down the ranking
  - with `publish_enabled` false, the pick is random
  - the response schema is unchanged
- **AC21.** Given repeated web calls within the listing TTL, `flow_snapshot` is read once. After
  `invalidate_image_listing` it is read again.
- **AC22.** Given folder `"/root/"` in config and `"root"` in the catalog, candidates match.
- **AC23.** Given `--preview`:
  - the pick reason is printed
  - nothing is written to the database, storage or state
  - `mark_published` is not called
- **AC24.** Given any `flow_pick` log line, it contains no filename, URL or secret.
- **AC25.** Given this item ships, its PR closes no issues.

## Design decisions

1. **Pick at publish time, no stored queue.** *[Owner, 2026-12-16]* The flow follows from the
   history, so there is nothing to rebuild or let go stale.
2. **History lives on the catalog, keyed by SHA-256.** *[Call]* The hash survives copies. The backfill
   matches by ETag or SHA-256 once, for older posts. History counts distinct hashes, so duplicate
   records don't inflate runs.
3. **Ranking, not filtering.** *[Call]* Every candidate stays in the order, so the existing posted
   check and download loop still find a publishable image.
4. **Model repeats are allowed.** *[Owner, 2026-12-16]* The shoot rule is a light penalty.
5. **Kill switch in `RuntimeSettings`, not tenant config.** *[Call]* Tenant config comes from the
   orchestrator and would need a contract change first.
6. **Migration 008 now, batch to 009.** *[Call]* PUB-131 phase 3 is not started, so renumbering it
   keeps one linear chain.
7. **Web ranks only when publishing is enabled.** *[Call]* The client's publish/curate mode is
   derived from that flag, so curate behaviour does not change.

## Implementation Notes

- **Hamming distance:** `(int(a, 16) ^ int(b, 16)).bit_count()`.
- **Snapshot size:** about 2.4k rows without JSON is small. The ranker is pure Python, so no
  `to_thread` is needed.
- **Tenant:** the web uses `runtime.tenant`, the same as the catalog's `--host`. The CLI uses
  `"default"` and, in env mode, will mostly take the `catalog_empty` fallback. That is acceptable:
  production publishes through the web.
- **Logging in preview:** `app.py:65` sets WARNING in preview, so the preview reason goes through
  `print_pick_reason`, not the log.

## Risks

- **Web "recently shown" is shared.** `_recently_shown` (`web/service.py:328`, the last 50) is
  shared by every web session in the process. Viewers browsing with auto-view push top-ranked images
  into it, so the owner may not see the top pick first. Today's behaviour is the same.
- **Label noise.** A wrong `location` label breaks a run for a day. The `flow_pick` line makes it
  visible.
- **History gaps.** Posts made before the catalog existed, with an ETag changed by a multipart copy,
  stay out of history. That only shortens the remembered history.

## Success Metrics

- After release, more than 90% of web publish-mode picks log `mode=flow`.
- Over 30 days, location runs average 3–5 posts, and the intensity changes by at most 1 step on
  more than 80% of days.

## Related

- PUB-131: image catalog (source of the labels; phase 3 renumbered to migration 009)
- PUB-081: reuse the sidecar analysis at publish
- Research: `docs_v2/research/Image index and publication flow/`

## Change log

- 2026-12-16: proposed after the owner chose a fully automatic pick, with model repeats allowed.
- 2026-12-16: hardened. An adversarial review found 11 must-fix items, all applied:
  - wiring
  - migration number
  - history counting distinct hashes
  - explicit tiers, run and target rules
  - the `T` formula
  - an injectable RNG
  - an idempotent backfill
  - the definition of a publish
  - how the preview reason reaches output
  - web ranking only when publishing is enabled
  - folder normalisation
