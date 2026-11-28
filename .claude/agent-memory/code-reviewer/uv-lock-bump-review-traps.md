---
name: uv-lock-bump-review-traps
description: PUB-088 dependency-bump review - uv.lock revision drift by uv version, verifying lock diffs, testing lock-floor tests without touching the worktree
metadata:
  type: project
---
- uv.lock on main is `revision = 3`. System uv 0.5.16 rewrites the whole file (drops revision + upload-time); uv 0.13.x bumps to revision 5 when a pyproject edit forces a relock. PUB-088 locked with `uvx --from uv==0.11.0`, keeping revision 3. **Why:** Heroku buildpack pins its own uv; a newer revision may be unreadable there. **How to apply:** in lock-bump reviews check `head -3 uv.lock` and `uvx --from uv==0.11.0 uv lock --check`; run tools with `uv run --no-sync`.
- Fast lock-diff audit: `git diff uv.lock | grep -vE 'sdist|wheels|\{ url'` shows only version/dependency/requires-dist changes (watch for new dependency edges, e.g. virtualenv 21.15 added packaging).
- Mutation-check file-reading tests without stashing: import the test module from a scratch script, swap its `_read` for a lambda serving `git show HEAD:<file>` content, call the test functions directly.
