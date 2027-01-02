# PUB-119: Lightroom Sync Recovers From a Stale Lock

| Field | Value |
|-------|-------|
| **ID** | PUB-119 |
| **Category** | Storage |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | — |

## User Story

As a publisher operator, I want the Lightroom sync to recover after a crash, so that uploads never stop without my knowing.

## Problem

The sync lock directory (`scripts/lightroom-r2-sync/r2-outbox-sync.sh`) is never reclaimed after SIGKILL or power loss; every later run exits 0.

## Desired Outcome

A stale lock is recovered and a live one is respected.

## Scope

**In scope:**
- PID and age check on the sync lock

**Out of scope:**
- The Dropbox migration tool: deleted by PUB-056
- Backfill thumbnails

## Acceptance Criteria

- AC1: Given a lock left by a dead process, then the next sync run proceeds and logs the recovery
- AC2: Given a lock held by a live sync run, then a second run uploads and deletes nothing
- AC3: Given `DRY_RUN=1`, then nothing is uploaded or deleted

## Implementation Notes

The script must stay compatible with macOS `/bin/bash` 3.2. Decide the age limit, and how it combines with the PID check, at hardening.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-056 (removes the migration tool)

## Change Log

- 2026-12-05 — Migration tool is deleted by PUB-056; removed all migration-tool scope and ACs, kept the sync lock, retitled (filename unchanged), ACs renumbered.
