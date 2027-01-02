---
name: storage-fixture-rebase-review-traps
description: PUB-056 PR A1 (Dropbox fixtures to managed) - base-vs-new mutant recipe, comparison-table rows to distrust, unpinned orchestrated managed mapping
metadata:
  type: project
---

For a tests-only fixture rebase, run each source mutant against two scratch trees: `git archive HEAD` (old tests) and an rsync of the worktree (new tests). Only a mutant killed by old and surviving new is a regression; most survivors are old gaps.

- `make_app_config()` now yields managed storage; Dropbox needs `dropbox=DROPBOX_SECTION`. A web-service stub must be `list_images_with_hashes` / `get_thumbnail_with_etag`.
- `ManagedStorage.get_thumbnail*` default size is unpinned: the web route always passes a size, so route tests cannot prove it.
- `TestEnsureFolderExists.test_noop` asserts `mock.assert_not_called()` on the parent MagicMock, which ignores child calls: cannot fail.
- Swapping `bucket` for another field in the orchestrated managed mapping (`config/source.py`) survives the config tests.

**Why:** found while reviewing PUB-056 A1 (2026-12-25); A2 deletes the Dropbox side and relies on these claims.
**How to apply:** recheck these on the A2 review. See [[mutation-check-review-technique]] and [[storage-protocol-review-traps]].
