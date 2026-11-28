# PUB-088: Clear the Unblocked Dependency Advisories

| Field | Value |
|-------|-------|
| **ID** | PUB-088 |
| **Category** | Ops |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Proposal |
| **Dependencies** | — (PUB-089 clears the remaining pillow advisories) |

## User Story

As a platform maintainer, I want the locked dependencies that have published fixes upgraded, so that
the pip-audit gate PUB-055 made blocking reports only the advisories that are genuinely blocked.

## Problem

`security-scan` is red on `main`. The weekly run failed on 2026-11-16 and 2026-11-23, and every PR
inherits the failure (seen on #337). Running the gate's exact command locally on 2026-11-28
(`uv export … | pip-audit==2.10.1 --no-deps`, with the empty `.github/pip-audit-ignore.toml`) reports
**82 known vulnerabilities in 6 packages**. Every advisory has a fixed release:

| Package | Locked | Advisories | Version that fixes all | How it is pulled in |
|---|---|---|---|---|
| pillow | 12.3.0 | 42 | 13.0.0 | direct (`pillow>=10.0.0`); **capped `<13` by instagrapi 2.x** |
| virtualenv | 21.13.0 | 16 | 21.14.10 | dev only, via `pre-commit` |
| filelock | 3.32.7 | 13 | 4.2.1 | dev only, via `virtualenv` / `python-discovery` |
| authlib | 1.8.0 | 8 | 1.9.1 | direct (`authlib>=1.6.5`), Auth0 admin login |
| certifi | 2025.11.12 | 2 | 2026.10.18 | transitive, via `requests` / `httpx` |
| joserfc | 1.7.5 | 1 | 1.7.6 | transitive, via `authlib` |

A dry-run lock (`uv lock --dry-run --upgrade-package …`) resolves five of the six without touching
anything else of note:

| Package | Resolves to |
|---|---|
| authlib | 1.9.10 |
| joserfc | 1.8.0 |
| certifi | 2026.11.20 |
| filelock | 4.3.2 |
| virtualenv | 21.15.14 |
| side effect: distlib | 0.4.4 |
| side effect: packaging | 26.4 |

**Pillow does not move.** Every instagrapi release from 2.6.9 to 2.18.20 requires `pillow<13`, and
`pyproject.toml` caps instagrapi `<3` on purpose. PUB-089 removes the descoped Instagram publisher
and instagrapi, which unblocks pillow 13.

The open Dependabot group PR #336 does not cover this. It bumps 19 **direct** dependencies, including
authlib to 1.9.5 alongside large jumps such as fastapi 0.141 → 0.162 and uvicorn 0.38 → 0.54. It
leaves out the four transitive packages above.

## Desired Outcome

The five unblocked packages are locked at or above their fixing versions. The pip-audit gate then
reports only the 42 pillow advisories, and admin login (authlib) and the pre-commit toolchain
(virtualenv, filelock) work as before. The gate goes fully green when PUB-089 ships.

## Scope

**In scope:**
- `uv lock --upgrade-package` for authlib, joserfc, certifi, filelock and virtualenv. The side bumps
  uv chooses for distlib and packaging are accepted if the suite stays green.
- Raise the direct floor in `pyproject.toml` to `authlib>=1.9.1`, so a future resolution cannot drop
  below the fix.
- A test that pins the advisory floors in `uv.lock`, so a later lock change cannot silently regress
  them.

**Out of scope:**
- pillow and instagrapi (PUB-089).
- Dependabot PR #336's other bumps (fastapi, uvicorn, asyncpg, …). They are reviewed on their own.
  asyncpg 0.32 needs a re-check of the PUB-087 assumption that asyncpg honours
  `PGSSLMODE`/`PGSSLROOTCERT`.
- Ignore entries in `.github/pip-audit-ignore.toml`. Every advisory has a fix, so none is accepted.
- Dependabot configuration (PUB-079) and CI gate plumbing (PUB-078).

## Acceptance Criteria

- AC1: Given `uv.lock` after this item, when it is parsed with `tomllib`, then the locked versions
  meet these floors: authlib ≥ 1.9.1, joserfc ≥ 1.7.6, certifi ≥ 2026.10.18, filelock ≥ 4.2.1 and
  virtualenv ≥ 21.14.10.
- AC2: Given `pyproject.toml`, when the `authlib` requirement is read, then its lower bound is
  ≥ 1.9.1.
- AC3: Given the gate's exact command from `.github/workflows/security-scan.yml`, when it runs on
  this branch, then every remaining advisory belongs to `pillow`. None names authlib, joserfc,
  certifi, filelock or virtualenv.
- AC4: Given the upgraded lock, when the full suite (`uv run pytest`) and the e2e job run, then both
  pass. That includes the Auth0 login and callback tests in `publisher_v2/tests/web/test_auth0.py`.
- AC5: Given the upgraded lock, when `uv run pre-commit run --all-files` runs, then no hook *errors
  out*, because virtualenv and filelock sit under pre-commit. Hooks that already fail on `main` for
  content reasons may still fail. Record the before and after hook list in the summary.
- AC6: Given this item ships, when its PR merges, then no GitHub issue is closed. None tracks this
  red gate.

## Implementation Notes

- `uv lock --upgrade-package authlib --upgrade-package joserfc --upgrade-package certifi
  --upgrade-package filelock --upgrade-package virtualenv` is the whole lock change. Do not run a
  blanket `uv lock --upgrade`.
- filelock 3 → 4 is a major bump, but filelock is only reached through virtualenv in the dev group.
  Nothing in `publisher_v2/src` imports it. Confirm with
  `grep -rn filelock publisher_v2/src` (expected: no hits).
- authlib 1.8 → 1.9.x: read the upstream changelog for the Starlette/FastAPI OAuth client that
  `publisher_v2/web` uses for Auth0. Note any behaviour change in the summary.
- AC1's test can parse `uv.lock` with `tomllib` and compare with `packaging.version.Version`;
  packaging is already in the lock.

## Risks

- **An authlib behaviour change breaks the Auth0 callback**, which is the only admin login (#137).
  Mitigation: AC4. After deploy, sign in once at `https://fetlife.shibari.photo`.
- **The packaging 25 → 26 side bump** changes version-parsing edge cases. Mitigation: AC4. Exclude it
  with `--no-upgrade-package packaging` only if the suite fails.

## Success Metrics

- `security-scan` on this PR lists only pillow advisories: 42, down from 82.

## Related

- PUB-089: removes Instagram and instagrapi, then upgrades pillow to 13.
- PUB-055: made the pip-audit gate blocking. #204 is owned there and **not closed here**.
- PUB-078 / PUB-079: CI gate and Dependabot cleanup batches, not touched here.
- Dependabot #336: overlaps on authlib only. If #336 merges first, AC1 and AC2 may already hold for
  authlib, and this item shrinks to the four transitive packages.
