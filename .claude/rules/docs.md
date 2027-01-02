---
description: "Documentation authoring rules for V2: roadmap items, lifecycle, PUB-NNN naming"
paths:
  - "docs_v2/**"
  - "CHANGELOG.md"
  - "README.md"
---

# Documentation authoring (V2)

- `docs_v2/` is the canonical documentation tree. `docs_v1/` is archived — never edit.
- **Roadmap items** live at `docs_v2/roadmap/PUB-NNN_slug.md` (active) or `docs_v2/roadmap/archive/PUB-NNN_slug.md` (shipped).
- When changing user-visible behavior, config semantics, or API contracts, update the relevant docs in `docs_v2/`.
- Preserve endpoint contracts in `docs_v2/03_Architecture/ARCHITECTURE.md` unless a change request says otherwise.
- **When an item ships**, its archive pull request updates all of these together:
  1. `CHANGELOG.md`: an entry under `[Unreleased]`, newest first, edited directly. Headline
     `### <Added|Changed|Fixed|Removed|Security> - PUB-NNN: <what changed> (vNNN, YYYY-MM-DD)`, where vNNN is the
     production release; without a deploy, the date only. Then a few lines on what changes for an operator or
     developer, breaking changes first. Changes without a roadmap item, such as dependency updates, get an entry too.
  2. `docs_v2/roadmap/README.md`: the index row and, when it is listed there, the execution order. The status in
     the index and in the item's own file must agree.
  3. Every living document that the change makes untrue: `README.md`, `docs_v2/01_*` to `docs_v2/07_*`,
     `.claude/rules/`, `AGENTS.md` and `publisher_v2/**/AGENTS.md`. Check statements against the code.
- The changelog and the published roadmap are public: never name a held security item or an unfixed weakness there.
- Prefer small, high-signal doc updates; don't rewrite large sections unless asked.
