# PUB-118: Database and Migration Operational Safety

| Field | Value |
|-------|-------|
| **ID** | PUB-118 |
| **Category** | Ops |
| **Priority** | P2 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | PUB-077; Hetzner cutover |

## User Story

As a platform maintainer, I want migrations that cannot stall a shared database, so that a release never stalls the database or the services using it.

## Problem

Alembic sets no `lock_timeout` or `statement_timeout` for migrations; migration 005 dropped objects in the release phase while old dynos were live. Pool sizing is covered by PUB-077 and TLS by PUB-087.

## Desired Outcome

Migrations fail fast instead of queueing locks, and destructive changes follow expand/contract.

## Scope

**In scope:**
- `lock_timeout` and `statement_timeout` in the Alembic environment
- A written expand/contract rule and a test that flags destructive operations without an explicit marker

**Out of scope:**
- Pool settings (PUB-077)
- TLS (PUB-087)
- `pool_recycle` (rejected in PUB-077)

## Acceptance Criteria

- AC1: Given an online migration against PostgreSQL, then `lock_timeout` and `statement_timeout` are set on its connection before any revision runs (test); a blocked migration failing within the timeout is shown once against a real server and recorded in the summary
- AC2: Given a revision after 006 whose `upgrade()` contains a drop, through an `op.drop_*` call or raw SQL, without the marker, then a test fails
- AC3: The whole revision chain still upgrades from empty, including on SQLite as the existing migration tests run it

## Implementation Notes

Starts after the Hetzner cutover. The release-phase migration connection must fit the post-cutover connection limit recorded in PUB-077; verify at hardening what else shares that server.

CI has no PostgreSQL and `test_alembic_migrations.py` runs on SQLite, so the timeouts must apply to PostgreSQL only. PUB-053 #202 (an index drop) may add a revision before this item; it needs the marker when this lands.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root; line numbers are from that commit.
- PUB-077, PUB-087

## Change Log

- 2026-12-05 — Sized against the post-cutover connection limit; removed the shared control-plane premise from the user story.
- 2026-12-05 — ACs made testable without PostgreSQL in CI; raw-SQL drops covered; chain no longer pinned to 006.
