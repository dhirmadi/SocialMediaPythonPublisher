# PUB-133: Flow-Aware Image Pick

| Field | Value |
|-------|-------|
| **ID** | PUB-133 |
| **Category** | Workflow |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Proposal |
| **Dependencies** | PUB-131 phase 1 (merged in #392); a complete catalog run in production |

## User Story

As the owner, I want the daily image to follow a flow, staying in one location for a few days and
then moving on, with intensity changing gradually. The daily feed should read as a wave, not a
random jump each day. I don't want to plan or review a queue. It should run fully automatically.

## Problem

- **The next image is picked at random in two places:**
  - The publish workflow shuffles the unpublished images (`random.shuffle`, `core/workflow.py:171`
    and `:261`), then takes the first one not yet posted.
  - Publish mode in the web UI shows a random image (`random.choice`, `web/service.py:665`). The
    owner then publishes the image shown.
- **The catalog can't be used yet.** PUB-131 built `pv2_image_catalog`, with a location, pose,
  framing, colour, light and intensity label per image, plus capture time and a near-duplicate
  hash. Nothing reads it when picking.
- **Publish history can't be joined to the catalog reliably.** `pv2_publish_record` is keyed on the
  listing ETag (`lease_hash = selected_content_hash or selected_hash`, `core/workflow.py:447`).
  - Published images are copied to the archive folder.
  - An S3/R2 copy keeps the ETag for single-part uploads, but not always for multipart uploads.
  - So the ETag alone can't reliably find which catalog record was posted when.

## Desired Outcome

- Every automatic pick, from the CLI publish or from the web's publish-mode "next", is the best
  fit for the flow, judged against what was posted before.
- There is no stored queue. The flow follows from the publish history, so deletes, Keeps and new
  uploads need no rebuild.
- Without a database or a catalog, the pick falls back to today's random behaviour, so nothing
  breaks.

## Scope

1. **Publish history on the catalog.**
   - A new migration adds a nullable `last_published_at` (timezone-aware) to `pv2_image_catalog`. It
     takes the next free revision number at implementation time: 008 unless PUB-131 phase 3 has
     claimed it.
   - Every real publish sets `last_published_at = now` on the tenant's catalog records whose
     `sha256` equals the published image's SHA-256. Preview, debug and dry-publish write nothing.
     The write is best-effort: a failure is logged and never fails the publish.
   - Picking an image by name (`select_filename`, including web publishing of the shown image)
     counts too, so manual picks join the history.
   - **Backfill:** `publisher_v2.tools.catalog backfill-history --host <host> [--dry-run]`.
     - It sets `last_published_at` from `pv2_publish_record` rows with status `published`, using
       the latest `finished_at` per `content_hash`, matched to catalog records by `etag`.
     - Records with no match stay null, and the run prints how many matched and how many did not.
2. **The ranker:** a pure module, `services/flow_pick.py`. It takes the candidates (filename and
   ETag), their catalog records, and the recent history (the last 30 catalog records by
   `last_published_at`), and returns all candidates in ranked order plus a reason for the top one.
   It does no I/O.
   - **Eligible candidates.**
     - A candidate is catalogued when its record is in the image folder, has status `ok`, and its
       ETag matches the listing.
     - Uncatalogued candidates are ranked after all catalogued ones, in random order.
   - **Near-duplicates.**
     - A candidate whose dHash is within Hamming distance 6 of any record in the history goes after
       all other catalogued candidates.
   - **Location run.**
     - The current run is the most recent consecutive history entries sharing one location. Its
       length is `r`.
     - Each run has a target length `T` of 3, 4 or 5. `T` is derived deterministically from the
       run's first post: the SHA-256 of its `sha256` value, mod 3, plus 3. That keeps `T` stable
       across processes and runs.
     - While `r < T`, candidates in the run's location rank first.
     - Once `r >= T`, or when no candidate in the run's location remains, the run ends.
       Candidates in a new location then rank first. The new location is the one whose latest
       history entry is oldest (never used counts as oldest), among locations with at least 3
       candidates. If no location has 3 candidates, any location other than the current one is
       allowed.
     - `other` and a null location never start or continue a run. They rank after
       candidates that fit the run rule, and before near-duplicates.
     - **No history at all:** the run starts in the location with the most candidates.
   - **Soft score** within a tier (lower is better):
     - **Intensity:** `2 × max(0, |Δ| − 1)`, compared with the last post. Null on either side
       scores 0.
     - **Framing:** +1 when the last two posts and the candidate all share one framing.
     - **Shoot:** +1 when the candidate's `captured_at` is within 3 hours of the last post's. Model
       repeats are allowed (owner, 2026-12-16), so this is a light penalty.
   - **Randomness:** the top pick is chosen at random among the best 3 of the best tier. The rest
     follow in ranked order.
   - The weights and thresholds are named module constants.
3. **Using the ranking.**
   - **Workflow:** in `_select_image`, both paths replace `random.shuffle` with the ranked order.
     The existing posted-hash and download loop then runs over that order, unchanged. `select_filename`
     bypasses the ranker as it does today.
   - **Web:** in publish mode, `get_random_image` returns the best-ranked image not recently shown,
     so pressing "next" walks down the ranking. Curate mode is unchanged. The route and response
     contract (`/api/images/random`) are unchanged.
   - **Fallback to today's random order:**
     - no database
     - zero catalog records for the tenant
     - a catalog read error (logged)
     - the env kill switch `FLOW_PICK_DISABLED=1`
4. **Visibility.**
   - Each automatic pick logs one `log_json` line `flow_pick`, with:
     - mode (`flow` or `random_fallback` plus reason)
     - candidate count
     - chosen location
     - run position (`r+1` of `T`)
     - the last post's intensity and the chosen intensity
     - tier
   - The line includes no filename.
   - Preview (`--preview`) prints the same reason in a short form, for example "flow: window, run
     day 3/4, intensity 2→3". It stays side-effect free.
5. **Docs:**
   - `docs_v2/03_Architecture/ARCHITECTURE.md`: selection
   - the operator runbook: the kill switch and the backfill
   - the roadmap index entry

**Out of scope:**

- A stored or reviewable queue, or any queue UI. The owner chose fully automatic on 2026-12-16.
- Model identity. Parked until the models consent.
- Rules on colour mode, light key, pose or ties. They can be added as soft-score terms later, once
  the flow has been watched for a while.
- Learning from engagement.
- Changing what gets published: captions, platforms, archive.

## Acceptance Criteria

- **AC1.** Given the migration, `upgrade` adds a nullable `last_published_at` to `pv2_image_catalog`,
  and `downgrade` removes it.
- **AC2.** Given a real publish of an image whose SHA-256 matches catalog records of the tenant:
  - their `last_published_at` is set
  - preview, debug and dry-publish set nothing
  - a failed write logs a warning, and the publish still succeeds
- **AC3.** Given `backfill-history`:
  - catalog records whose ETag matches a `published` publish record get that record's latest
    `finished_at`
  - `--dry-run` writes nothing
  - the summary prints how many matched and how many did not
- **AC4.** Given history whose last 2 posts are in `window`, and a target length of 3 or more, when
  candidates exist in `window` and elsewhere, then the top pick is in `window`.
- **AC5.** Given a run that has reached its target length:
  - the top pick is in a different location
  - that location is the least recently used one among locations with at least 3 candidates
- **AC6.** Given a run's location has no candidates left, the run ends early and the rule in AC5
  applies.
- **AC7.** Given the same first post of a run, `T` is the same on every call and is in {3, 4, 5}.
- **AC8.** Given a candidate within dHash distance 6 of a history record, it ranks after every
  catalogued candidate that is not a near-duplicate.
- **AC9.** Given the last post has intensity 2, a candidate with intensity 5 scores worse than one
  with 3 in the same tier. A null intensity scores 0.
- **AC10.** Given uncatalogued candidates (no record, status not `ok`, or an ETag mismatch), they
  rank after all catalogued candidates.
- **AC11.** Given no history, the top pick is in the location with the most candidates.
- **AC12.** Given no database, zero catalog records, a catalog read error, or `FLOW_PICK_DISABLED=1`,
  selection uses random order, and the `flow_pick` log line records `random_fallback` with its
  reason.
- **AC13.** Given the workflow picks automatically, it tries candidates in ranked order. Posted-hash
  checks are unchanged, and `select_filename` bypasses the ranker.
- **AC14.** Given web publish mode, `/api/images/random` returns the best-ranked image not recently
  shown, and repeated calls walk down the ranking. Curate mode is unchanged.
- **AC15.** Given `--preview`, the pick reason is printed, and nothing is written to the database,
  storage or state.
- **AC16.** Given any pick, the `flow_pick` log line contains the mode, counts and labels, and no
  filename, URL or secret.
- **AC17.** Given this item ships, its PR closes no issues.

## Design decisions

1. **Pick at publish time, no stored queue.** *[Owner, 2026-12-16]*
   - The flow follows from the history, so there is nothing to rebuild or let go stale.
   - The cost is that upcoming posts can't be previewed beyond the next pick. The owner doesn't
     need that.
2. **History lives on the catalog, matched by SHA-256.** *[Call]*
   - The SHA-256 of the bytes survives the archive copy. The ETag may not.
   - The backfill uses the ETag only once, for history from before this item. A miss there only
     shortens the remembered history.
3. **Ranking, not filtering.** *[Call]* The ranker orders every candidate and never removes one, so
   the existing posted-check and download loop still finds a publishable image when the top choices
   fail.
4. **Model repeats are allowed.** *[Owner, 2026-12-16]* The shoot rule (capture time within 3 hours)
   is a light penalty, not a block.
5. **A kill switch in the environment, not in tenant config.** *[Call]* Tenant config comes from the
   orchestrator, and a new field would need a contract change there first. An environment variable
   is enough for one owner.

## Implementation Notes

- **Ranker inputs:** one catalog read per pick, `list_rows(tenant)` (`db/image_catalog_store.py:79`),
  split in memory into the image-folder candidates and the history. About 2.4k records is small.
  If it grows, add a query.
- **Tenant:** the ranker uses the publishing process's tenant (`self._tenant`). If the daily
  publish runs as a CLI cron in env mode (tenant `default`) while the catalog was built with
  `--host`, the catalog read finds zero records and AC12 falls back to random. Check this before
  release (see Risks).
- **Async hygiene:** the ranker is pure Python over about 2k records. No `to_thread` is needed.
- **Hamming distance:** `int(a, 16) ^ int(b, 16)`, then `.bit_count()`.

## Risks

- **Tenant mismatch** (see above) would silently keep the pick random. The `flow_pick` log line makes
  it visible. Confirm in production that the first post after release logs `mode=flow`.
- **Few candidates per location.** Rare locations can't hold a run of 3. AC5's minimum of 3
  candidates avoids starting runs that can't finish.
- **Web "recently shown" is shared.** `_recently_shown` (`web/service.py:328`, the last 50) is
  shared by every web session in the process. Viewers with auto-view browsing publish mode push
  top-ranked images into it, so the owner may not see the top pick first. That is the same as today's
  shuffle-without-replacement behaviour. The CLI publish is unaffected.
- **Label noise.** A wrong `location` label breaks a run for a day. That's acceptable. The owner can
  watch the log line.

## Success Metrics

- After release, more than 90% of automatic picks log `mode=flow`.
- Over 30 days, location runs average 3–5 posts, and the intensity changes by at most 1 step on
  more than 80% of days.

## Related

- PUB-131: image catalog (source of the labels)
- PUB-081: reuse the sidecar analysis at publish
- Research: `docs_v2/research/Image index and publication flow/`

## Change log

- 2026-12-16: proposed after the owner chose a fully automatic pick, with model repeats allowed.
