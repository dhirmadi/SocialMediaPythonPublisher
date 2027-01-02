# publisher_v2 — V2 package

This is the active codebase. `code_v1/` is archived.

## Structure

- `src/publisher_v2/app.py` — CLI entrypoint (`--preview`, `--select`, `--dry-publish`; `--config` is accepted but ignored since #97 stage 4)
- `src/publisher_v2/config/` — Pydantic v2 models (`schema.py`), loader, credentials, static YAML configs
- `src/publisher_v2/core/` — `WorkflowOrchestrator`, `AiStage`, domain models, exceptions
- `src/publisher_v2/services/` — AI service, managed storage (Cloudflare R2), publisher implementations
- `src/publisher_v2/utils/` — Captions, image processing, structured logging, preview rendering
- `src/publisher_v2/web/` — FastAPI admin UI, auth, templates
- `tests/` — pytest suite (mirrors `src/` structure)

## Key patterns

- All config goes through Pydantic v2 models in `config/schema.py`.
- Orchestration is centralized in `WorkflowOrchestrator` — don't scatter orchestration logic.
- Publishers implement the `Publisher` base class in `services/publishers/base.py`.
- Blocking SDK calls must be wrapped with `asyncio.to_thread()`.
- Logging: use `log_json()` from `utils/logging.py`, never `print()`.
