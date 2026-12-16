---
description: "Caption and sidecar schema stability rules"
paths:
  - "publisher_v2/src/publisher_v2/**caption**"
  - "publisher_v2/src/publisher_v2/**sidecar**"
  - "publisher_v2/src/publisher_v2/utils/**"
  - "publisher_v2/src/publisher_v2/services/ai*"
  - "publisher_v2/src/publisher_v2/core/models*"
---

# Caption & sidecar rules (do not break)

- Keep existing JSON fields untouched; **add** new fields (e.g. `sd_caption`) — never rename or repurpose.
- Write `<image>.txt` alongside the image containing only `sd_caption`; overwrite on reprocessing.
  - **Exception (PUB-131 AC4):** the image catalog (`tools/catalog.py`) writes a sidecar only where none
    exists, and never overwrites one, including a sidecar whose name stem is shared with another image.
    Existing sidecars can hold Analyze's cached social captions. Catalog labels never go in the sidecar;
    the database is their only home.
- Ensure caption files move with the image on archive.
- Caption style: PG-13 fine-art; include pose, styling/material, lighting, mood.
- Respect sidecar schemas and extended analysis fields documented in:
  - `docs_v2/roadmap/archive/PUB-003_expanded-vision-analysis.md`
  - `docs_v2/roadmap/archive/PUB-004_caption-extended-metadata.md`
- Do not change field names/semantics without updating specs, tests, and migration notes.
