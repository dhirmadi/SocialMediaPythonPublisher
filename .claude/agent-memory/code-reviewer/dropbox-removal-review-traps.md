---
name: dropbox-removal-review-traps
description: PUB-056 PR A2 (Dropbox removal) - script placeholder tests set "" so a missing placeholder passes, base tree uncollectable after uv sync, prod-venv import recipe
metadata:
  type: project
---

- `os.environ["X"]` accepts `""`. A test that blanks variables with `setenv(name, "")` cannot see a dropped placeholder; it needs setenv then `delenv`.
- After the dependency is gone from the worktree venv, the base tree no longer collects its Dropbox tests, so base-vs-new mutant runs need a separate base venv.
- Production-install check: `UV_PROJECT_ENVIRONMENT=<scratch> uv sync --frozen --no-dev`, import every module, plus an AST pass over all imports with `find_spec` (covers lazy imports and `web.app`, which needs a session secret).
- `test_storage_protocol.py`-style docstring claims drift: `FileMetadata.file_id` is the object key on managed storage.

**Why:** found reviewing PUB-056 A2 on 2026-12-25.
**How to apply:** any dependency or backend removal, and any script-placeholder test. See [[storage-fixture-rebase-review-traps]] and [[mutation-check-review-technique]].
