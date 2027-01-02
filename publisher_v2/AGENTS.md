# publisher_v2 — Active Codebase

Shared rules, commands and quality gates are in the root `AGENTS.md`. This file only says where things are.

## Structure

- `src/publisher_v2/app.py` — CLI entrypoint (`--preview`, `--dry-publish`, `--select`, `--tenant`)
- `src/publisher_v2/config/` — Pydantic v2 models, loader, credentials, static YAML configs
- `src/publisher_v2/core/` — `WorkflowOrchestrator`, `AiStage`, domain models, exceptions
- `src/publisher_v2/db/` — Caption history and drafts, publish records, image catalog
- `src/publisher_v2/services/` — AI service, managed storage (Cloudflare R2), publisher implementations
- `src/publisher_v2/tools/` — Image catalog and thumbnail command-line tools
- `src/publisher_v2/utils/` — Captions, image processing, structured logging, preview rendering
- `src/publisher_v2/web/` — FastAPI admin UI, auth, templates
- `tests/` — pytest suite (mirrors `src/` structure)

## Key patterns

- All config goes through Pydantic v2 models in `config/schema.py`.
- Orchestration is centralized in `WorkflowOrchestrator` — don't scatter orchestration logic.
- Publishers implement the `Publisher` base class in `services/publishers/base.py`.
