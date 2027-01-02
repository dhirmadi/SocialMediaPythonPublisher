# Product Roadmap — Social Media Publisher V2

## Purpose

This roadmap defines the product evolution path for the Social Media Python Publisher V2 — an automated content distribution platform with AI-generated captions. Images are sourced from managed storage (Cloudflare R2), analyzed by OpenAI Vision, captioned, and published to Telegram and email. A FastAPI web admin UI provides manual control.

Each roadmap item is a self-contained markdown file in this folder. Shipped items live in `archive/`.

## Roadmap Index

| ID | Category | Item | Priority | Effort | Dependencies | Status |
|----|----------|------|----------|--------|--------------|--------|
| **Foundation (Shipped)** ||||||
| PUB-000 | Foundation | [Preview Mode](archive/PUB-000_preview-mode.md) | INF | S | — | Done |
| PUB-001 | AI | [Caption File (SD Prompt)](archive/PUB-001_caption-file.md) | INF | M | — | Done |
| PUB-003 | AI | [Expanded Vision Analysis JSON](archive/PUB-003_expanded-vision-analysis.md) | INF | M | — | Done |
| PUB-004 | AI | [Caption File Extended Metadata](archive/PUB-004_caption-extended-metadata.md) | INF | S | PUB-001 | Done |
| PUB-006 | Foundation | [Core Workflow Dedup Performance](archive/PUB-006_core-workflow-dedup.md) | INF | M | — | Done |
| PUB-015 | Storage | [Cloud Storage Adapter (Dropbox)](archive/PUB-015_cloud-storage-dropbox.md) | INF | M | — | Done |
| PUB-016 | Observability | [Structured Logging & Redaction](archive/PUB-016_structured-logging.md) | INF | S | — | Done |
| PUB-017 | Publishing | [Multi-Platform Publishing Engine](archive/PUB-017_multi-platform-publishing.md) | INF | M | — | Done |
| **Web UI & Curation (Shipped)** ||||||
| PUB-005 | Web UI | [Web Interface MVP](archive/PUB-005_web-interface-mvp.md) | INF | L | — | Done |
| PUB-010 | Web UI | [Keep/Remove Curation Controls](archive/PUB-010_keep-remove-curation.md) | INF | M | PUB-005 | Done |
| PUB-018 | Web UI | [Thumbnail Preview Optimization](archive/PUB-018_thumbnail-preview.md) | INF | M | PUB-005, PUB-015 | Done |
| PUB-019 | Web UI | [Swipe Gestures & Workflow Modes](archive/PUB-019_swipe-workflow-modes.md) | INF | L | PUB-005, PUB-010 | Done |
| PUB-020 | Web UI | [Auth0 Login Migration](archive/PUB-020_auth0-login.md) | INF | M | PUB-005 | Done |
| **Runtime & Telemetry (Shipped)** ||||||
| PUB-007 | Observability | [Cross-Cutting Performance & Observability](archive/PUB-007_performance-observability.md) | INF | M | — | Done |
| PUB-008 | Publishing | [Publisher Async Throughput Hygiene](archive/PUB-008_async-throughput.md) | INF | S | PUB-017 | Done |
| PUB-009 | Config | [Feature Toggle System](archive/PUB-009_feature-toggles.md) | INF | S | — | Done |
| **Deployment & Ops (Shipped)** ||||||
| PUB-011 | Ops | [Heroku App Cloning with Hetzner DNS](archive/PUB-011_heroku-hetzner-cloning.md) | INF | L | — | Done |
| PUB-012 | Config | [Centralized Config & i18n Text](archive/PUB-012_central-config-i18n.md) | INF | M | — | Done |
| PUB-021 | Config | [Config Env Consolidation](archive/PUB-021_config-env-consolidation.md) | INF | L | PUB-012 | Done |
| **Multi-Tenant Orchestrator (Shipped)** ||||||
| PUB-022 | Foundation | [Orchestrator Schema V2 Integration](archive/PUB-022_orchestrator-schema-v2.md) | INF | XL | PUB-021 | Done |
| **Managed Storage** ||||||
| PUB-023 | Foundation | [Storage Protocol Extraction](archive/PUB-023_storage-protocol-extraction.md) | P1 | S | PUB-015 | Done |
| PUB-024 | Storage | [Managed Storage Adapter](archive/PUB-024_managed-storage-adapter.md) | P1 | M | PUB-023 | Done |
| PUB-031 | Storage / Web UI | [Managed Storage Migration & Admin Library](archive/PUB-031_managed-storage-migration-admin-library.md) | P1 | L | PUB-023, PUB-024 | Done |
| PUB-032 | Web UI / Storage | [Admin Library — Sorting & Filtering](archive/PUB-032_library-list-sort-filter.md) | P1 | M | PUB-031 | Done |
| **Web UI (Shipped)** ||||||
| PUB-033 | Web UI | [Unified Image Browser](archive/PUB-033_unified-image-browser.md) | P1 | L | PUB-031, PUB-032 | Done |
| PUB-036 | Web UI | [Upload Queue](archive/PUB-036_upload-queue.md) | P1 | S | PUB-031, PUB-033 | Done |
| PUB-037 | Web UI | [Multi-Select & Bulk Delete](archive/PUB-037_bulk-delete.md) | P2 | S | PUB-033, PUB-036 | Done |
| PUB-038 | Web UI | [Grid Toolbar Redesign](archive/PUB-038_toolbar-redesign.md) | P2 | S | PUB-033, PUB-036, PUB-037 | Done |
| **AI-Powered Content** ||||||
| PUB-025 | AI | [Platform-Adaptive Captions](archive/PUB-025_platform-adaptive-captions.md) | P1 | S | — | Done |
| PUB-026 | AI | [AI Alt Text Generation](archive/PUB-026_ai-alt-text.md) | P1 | S | — | Done |
| PUB-035 | AI | [Caption Context Intelligence](archive/PUB-035_caption-context-intelligence.md) | P1 | S–M | PUB-025 | Done |
| PUB-028 | AI | [Smart Hashtag Generation](archive/PUB-028_smart-hashtag-generation.md) | P2 | S | PUB-025 | Done |
| PUB-029 | AI | [Brand Voice Matching](archive/PUB-029_brand-voice-matching.md) | P2 | S–M | PUB-025, PUB-039 | Done |
| **Orchestrator AI Integration** ||||||
| PUB-039 | Config / AI | [AI Caption Feature Flags & Voice Profile](archive/PUB-039_ai-caption-feature-flags.md) | P1 | S | PUB-025, PUB-035 | Done |
| PUB-040 | Config / Observability | [OpenAI Model Lifecycle Warnings](archive/PUB-040_model-lifecycle-warnings.md) | P1 | S | PUB-022 | Done |
| PUB-043 | Config | [Orchestrator email publisher type](archive/PUB-043_orchestrator-email-publisher-type.md) | P0 | S | PUB-022 | Done |
| **AI Cost & Quality** ||||||
| PUB-041 | AI / Observability | [Vision Cost Optimization & Richer Caption Inputs](archive/PUB-041_vision-cost-optimization.md) | P0 | M | PUB-025, PUB-034, PUB-039 | Done |
| **Web UI / UX** ||||||
| PUB-042 | Web UI / UX | [Upload Queue: Lock UI During Active Uploads](archive/PUB-042_upload-queue-lock-ui.md) | P2 | S | PUB-036, PUB-037 | Done |
| PUB-044 | Web UI / UX | [Configurable Grid Page Size](archive/PUB-044_configurable-grid-page-size.md) | P2 | S | PUB-033 | Done |
| **Billing & Metering** ||||||
| PUB-034 | Foundation | [Usage Metering](archive/PUB-034_usage-metering.md) | P1 | S | Orchestrator #14 | Done |
| PUB-045 | Foundation | [R2 Storage Ops Metering](archive/PUB-045_storage-ops-metering.md) | P1 | S | PUB-034, PUB-024, Orchestrator BIL_10 | Done |
| **AI Quality** ||||||
| PUB-046 | AI | [Email Caption Length Control](archive/PUB-046_email-caption-length-control.md) | P1 | S | PUB-025, PUB-029, PUB-039 | Done |
| **Post-Review Plan 2026-09-21 (tracker #177)** ||||||
| PUB-047 | Foundation | [Reliability Batch — R2 Retries, Listing Cost, Meter Flush, Postgres Bounds](archive/PUB-047_reliability-batch.md) | P0 | S | — | Done |
| PUB-048 | Web UI | [Auth and Library Uniformity](archive/PUB-048_auth-and-library-uniformity.md) | P0 | S | — | Done |
| PUB-049 | AI | [Caption Evaluation Harness](archive/PUB-049_caption-evaluation-harness.md) | P0 | M | — | Done |
| PUB-050 | AI | [Owner Voice Corpus in Every Caption Prompt](archive/PUB-050_owner-voice-corpus.md) | P0 | M | PUB-049 | Done |
| PUB-051 | AI | [Caption Prompt and Register Repair](archive/PUB-051_caption-prompt-and-register-repair.md) | P0 | M | PUB-049 | Done |
| PUB-052 | AI | [Caption Candidate Selection and Model Trial](PUB-052_caption-candidate-selection.md) | P1 | S | PUB-049 (Done), PUB-051 (Done) | Not Started |
| PUB-053 | Web UI | [Shared-Dyno Isolation](PUB-053_shared-dyno-isolation.md) | P1 | L | PUB-047, PUB-083 | Proposal |
| PUB-054 | Foundation | [Publish State Integrity](archive/PUB-054_publish-state-integrity.md) | P1 | M | PUB-047, PUB-109, PUB-110 (all Done) | Done |
| PUB-055 | Ops | [CI Security Gates](archive/PUB-055_ci-security-gates.md) | P1 | S | — | Done |
| PUB-056 | Storage | [Remove the Dropbox Backend and Consolidate Storage](archive/PUB-056_dropbox-removal-or-typing.md) | P1 | M | PUB-047, PUB-063 | Done |
| PUB-107 | Storage | [Managed Storage Never Silently Overwrites or Half-Moves an Image](archive/PUB-107_managed-storage-no-silent-overwrite.md) | P0 | M | PUB-056, PUB-063 | Done |
| PUB-138 | Storage | [One Storage Protocol and a Library Router That Uses It](PUB-138_one-storage-protocol-and-library-router.md) | P1 | M | PUB-056 (Done), PUB-107 (Done) | Proposal |
| PUB-057 | Config | [Configuration Consolidation](PUB-057_configuration-consolidation.md) | P1 | L | PUB-138 | Proposal |
| PUB-058 | Foundation | [One Caption Path and Less Dead Code in the Workflow](archive/PUB-058_workflow-stages-and-layering.md) | P2 | M | PUB-054, PUB-105 (all Done) | Done |
| PUB-059 | Web UI | [Web App Factory, Routers and Typed Platform Captions](PUB-059_web-factory-and-typed-captions.md) | P2 | M | PUB-057, PUB-058 | Proposal |
| PUB-060 | Foundation | [Test and Docs Hygiene](PUB-060_test-and-docs-hygiene.md) | P2 | M | PUB-059 | Proposal |
| PUB-061 | Foundation | [Storage-Ops Drain Deadline — Stop Under-Billing a Slow-but-Alive Orchestrator](archive/PUB-061_storage-ops-drain-deadline.md) | P2 | XS | PUB-047 | Done |
| PUB-062 | Foundation | [Drain-Only Request Timeout — Deliver Batches a Slow Orchestrator Can Still Answer](PUB-062_drain-request-timeout.md) | P2 | XS | PUB-061 | Not Started |
| PUB-063 | Foundation | [Distinguish "absent" from "could not tell" in head_object](archive/PUB-063_head-object-fail-open.md) | P1 | S | PUB-048 | Done |
| PUB-064 | AI | [Make the Caption Harness Exercise the Voice Path](PUB-064_harness-voice-path-coverage.md) | P1 | S | PUB-049, PUB-050 | Proposal |
| PUB-065 | Ops | [Dependency Security Upgrades](archive/PUB-065_dependency-security-upgrades.md) | P1 | S | Blocks PUB-055 | Done |
| PUB-066 | Ops | [Unblock Dependabot's Python Updaters](archive/PUB-066_dependabot-python-updaters.md) | P1 | XS | PUB-055 | Done |
| PUB-067 | Ops | [SHA-Pin `code-quality.yml`](archive/PUB-067_sha-pin-code-quality-workflow.md) | P2 | S | PUB-055 | Superseded by PUB-078 |
| PUB-068 | Ops | [Add `publisher_v2/alembic` to the Bandit Scan Roots](archive/PUB-068_bandit-alembic-scan-root.md) | P3 | XS | PUB-055 | Superseded by PUB-078 |
| PUB-069 | Ops | [Single Source of Truth for the pip-audit Version Pin](archive/PUB-069_pip-audit-version-single-source.md) | P3 | XS | PUB-055 | Superseded by PUB-078 |
| PUB-070 | Foundation | [Migrate Off `TestClient`'s Per-Request `cookies=`](archive/PUB-070_starlette-testclient-cookie-migration.md) | P2 | S | PUB-065 | Absorbed by PUB-060 |
| PUB-071 | Ops | [Triage the `openai` 3.x Major Upgrade](PUB-071_triage-openai-3x.md) | P3 | M | PUB-065 | Deferred |
| PUB-072 | Ops | [Assert Every Declared Dependabot Ecosystem Has a Manifest It Can Read](archive/PUB-072_dependabot-ecosystem-manifest-check.md) | P2 | XS | PUB-055, PUB-066 | Superseded by PUB-079 |
| PUB-073 | Ops | [Close the Requirements-Guard's Two Known Blind Spots](archive/PUB-073_requirements-guard-completeness.md) | P2 | XS | PUB-066 | Superseded by PUB-079 |
| PUB-074 | Foundation | [Require Mutation Proof for Regression-Guard Tests in Review](archive/PUB-074_guard-tests-must-be-proven-to-fail.md) | P1 | XS | — | Superseded by PUB-079 |
| PUB-075 | Ops | [Scope Dependabot to the Dependencies We Actually Maintain](archive/PUB-075_dependabot-scope-to-live-tree.md) | P1 | S | PUB-066 | Superseded by PUB-079 |
| PUB-076 | Ops | [The `uv` Updater Cannot Resolve — `instagrapi` Pins `pydantic` Exactly](archive/PUB-076_uv-resolution-instagrapi-pydantic.md) | P1 | S | PUB-066 | Superseded by PUB-079 |
| PUB-077 | Ops | [Fit the DB Connection Pool into the Shared 20-Connection Postgres](PUB-077_db-pool-budget.md) | P1 | S | PUB-047 | Proposal |
| PUB-078 | Ops | [CI Security-Gate Cleanup Batch](PUB-078_ci-security-gate-cleanup-batch.md) | P2 | S | PUB-055 | Proposal |
| PUB-079 | Ops | [Dependabot Scope: Exclude the Archived Tree and Decide the `pip` Entry](archive/PUB-079_dependabot-correctness-and-scope-batch.md) | P1 | S | PUB-055, PUB-066 | Done |
| PUB-080 | AI | [Re-baseline the Caption Eval From Live Output](archive/PUB-080_caption-eval-live-baseline.md) | P1 | S | PUB-049, PUB-051 | Done |
| PUB-081 | AI | [Publish Reuses the Sidecar Analysis When Every Caption Is Supplied](archive/PUB-081_publish-reuses-analysis-with-overrides.md) | P2 | S | PUB-051 (Done) | Done |
| PUB-082 | AI | [Consume the Orchestrator's Per-Instance Caption Overrides](PUB-082_runtime-platform-captions.md) | P1 | M | PUB-046, PUB-051 | Proposal |
| PUB-083 | Web UI | [Close the Tenant Factory Shutdown Race](PUB-083_tenant-factory-shutdown-race.md) | P2 | S | — (before PUB-053 #197) | Proposal |
| PUB-084 | Foundation | [DRY Review Standalone Batch](archive/PUB-084_dry-review-standalone-batch.md) | P2 | L | — (waves 1-2 before PUB-054, PUB-056) | Done |
| PUB-085 | Foundation | [Gitleaks CI Honesty and Admin-UI Behaviour Coverage](archive/PUB-085_gitleaks-ci-honesty-and-ui-e2e-coverage.md) | P2 | M | PUB-084 | Done |
| PUB-086 | Foundation | [Release Leases Claimed Before a Cancellation](archive/PUB-086_release-leases-claimed-before-cancel.md) | P1 | S | — (related PUB-054) | Done |
| PUB-087 | Config | [Verify the Database Server's TLS Certificate](archive/PUB-087_db-tls-certificate-verification.md) | P1 | S | — (paired with orchestrator SEC_08) | Done |
| PUB-088 | Ops | [Clear the Unblocked Dependency Advisories](archive/PUB-088_unblocked-dependency-advisories.md) | P1 | S | — | Done |
| PUB-089 | Publishing | [Remove the Descoped Instagram Publisher and Upgrade Pillow to 13](archive/PUB-089_remove-instagram-unblock-pillow.md) | P1 | L | PUB-088 | Done |
| PUB-090 | Testing | [Fix the Auto-Hide Race in the Enqueue e2e Test](archive/PUB-090_e2e-auto-hide-race.md) | P1 | XS | — | Done |
| PUB-091 | Ops | [Bound Thumbnail Rendering Memory](archive/PUB-091_bounded-thumbnail-rendering.md) | P1 | S | — | Done |
| PUB-092 | Ops | [Store Thumbnails in R2 by Photo Fingerprint](archive/PUB-092_r2-thumbnail-store.md) | P1 | L | PUB-091 | Done |
| PUB-093 | Ops | [Size the Web Worker Thread Pool for Storage I/O](archive/PUB-093_io-thread-pool-sizing.md) | P2 | S | PUB-092 | Done |
| PUB-094 | AI | [Break the Caption Closing Formula](archive/PUB-094_caption-closing-mix.md) | P1 | S | PUB-049 (Done), PUB-051 (Done) | Done |
| PUB-095 | AI | [Request Shape for Reasoning Models (gpt-6-luna)](archive/PUB-095_reasoning-model-requests.md) | P0 | S | — (orchestrator side: platform-orchestrator #270) | Done |
| PUB-096 | AI | [Let the Caption Prompt Carry the Whole Photo and the Whole Persona](archive/PUB-096_caption-prompt-limits.md) | P1 | S | PUB-051 (Done), PUB-094 (Done) | Done |
| PUB-097 | Ops | [Skip the Orchestrator Lookup for Unrouted Paths](archive/PUB-097_skip-tenant-lookup-unrouted.md) | P2 | XS | — | Done |
| PUB-098 | AI | [Record a Caption as Edited Only When the Operator Changed It](archive/PUB-098_caption-edited-flag.md) | P2 | S | PUB-051 (Done) | Done |
| PUB-099 | AI | [Stop Captions Repeating the Same Words and Closers](archive/PUB-099_caption-repetition.md) | P1 | S | PUB-051 (Done), PUB-094 (Done) | Done |
| PUB-100 | AI | [Keep Every Caption Draft and What Happened to It](archive/PUB-100_caption-drafts.md) | P1 | M | PUB-098 (Done) | Done |
| PUB-101 | AI | [Learn Voice Examples From the Captions the Owner Rewrote](archive/PUB-101_learned-voice-examples.md) | P1 | S | PUB-100 (Done), PUB-050 (Done) | Done |
| PUB-102 | AI | [Measure Captions the Way Production Writes Them](archive/PUB-102_rolling-caption-eval.md) | P1 | M | PUB-049 (Done), PUB-099 (Done) | Done |
| PUB-103 | AI | [An LLM Judge Calibrated Against the Owner's Scores](archive/PUB-103_caption-judge.md) | P1 | M | PUB-102 (Done) | Done |
| PUB-104 | AI | [The Vision Analysis Sees the Model, Not Only the Rope](archive/PUB-104_vision-sees-the-model.md) | P1 | S | PUB-099 (Done), PUB-103 (Done) | Done |
| PUB-105 | AI | [Write Several Caption Drafts and Keep One That Breaks No Rule](archive/PUB-105_best-of-n-captions.md) | P1 | M | PUB-103 (Done), PUB-104 (Done) | Done |
| PUB-139 | AI | [The Judge Names the Rule a Caption Breaks](archive/PUB-139_judge-names-the-broken-rule.md) | P2 | S | PUB-103 (Done), PUB-105 (Done) | Done |
| PUB-129 | AI | [Replace the Retiring Default OpenAI Models](archive/PUB-129_retiring-default-models.md) | P1 | S | PUB-095 (Done) | Done |
| PUB-130 | Publishing | [Cap the Image Size Sent by Email](archive/PUB-130_email-image-size-cap.md) | P2 | XS | — | Done |
| PUB-132 | AI | [Reject an Unusable Vision Reply Instead of Treating It as an Empty Analysis](archive/PUB-132_vision-unusable-reply.md) | P2 | S | — | Done |
| PUB-134 | AI | [Point the Nightly Caption Eval at What Production Writes](archive/PUB-134_nightly-eval-production-model.md) | P1 | M | PUB-129, PUB-089 (Done), PUB-080 (Done) | Done |
| PUB-135 | Observability | [Log the Exception Class, Never Its Text](archive/PUB-135_exception-text-in-logs.md) | P2 | S | — | Done |
| PUB-136 | Web UI | [Show Why an Upload Failed](archive/PUB-136_upload-failure-reason.md) | P2 | S | PUB-063 | Done |
| PUB-126 | Foundation | [A Test Suite That Cannot Pass Silently](archive/PUB-126_test-suite-strictness.md) | P2 | M | — | Done |
| PUB-109 | Publishing | [Publish Outcomes: No Resends After Ambiguous or Partial Success](archive/PUB-109_publish-outcome-integrity.md) | P0 | M | PUB-063, PUB-107, PUB-112, PUB-126 (all Done) | Done |
| PUB-110 | Web UI | [Publish Responses Tell the Operator What Actually Happened](archive/PUB-110_publish-response-truthfulness.md) | P1 | M | PUB-109 (Done) | Done |
| PUB-120 | Web UI | [Admin UI Runs One Image Request at a Time](archive/PUB-120_one-image-request-at-a-time.md), [Part B](archive/PUB-120_admin-page-fixes.md) | P1 | S | PUB-110 (Done) | Done |
| PUB-137 | AI | [Store List Replies in Text Fields as Plain Text](archive/PUB-137_list-values-in-text-fields.md) | P3 | S | — | Done |
| PUB-113 | Observability | [Secrets Never Reach the Logs](archive/PUB-113_secrets-never-reach-logs.md) | P1 | L | PUB-135 (Done) | Done |
| PUB-108 | Publishing | [A Credential Failure Must Not Silently Drop a Platform](archive/PUB-108_credential-failure-must-not-drop-platform.md) | P0 | S | — | Done |
| PUB-112 | Publishing | [Verify the SMTP Server's Certificate](archive/PUB-112_smtp-tls-verification.md) | P1 | S | — | Done |
| PUB-115 | Web UI | [Web Request Hardening: Authenticate Before Parsing, Bound Every Body](archive/PUB-115_web-request-hardening.md) | P1 | S | — | Done |
| PUB-111 | Publishing | [Strip Location and Device Metadata From Everything That Leaves the System](archive/PUB-111_strip-image-metadata.md) | P1 | S | — | Done |
| PUB-114 | Foundation | [Revocation Takes Effect Within a Stated Bound](archive/PUB-114_revocation-takes-effect.md) | P1 | M | — | Done |
| PUB-116 | AI | [Validate AI Output and AI Settings Before They Are Used](archive/PUB-116_ai-output-and-config-validation.md) | P2 | S | — | Done |
| PUB-123 | Observability | [JSON Log Lines and One ID per Request](archive/PUB-123_json-log-lines.md) | P2 | M | PUB-113, PUB-135 (Done) | Done |
| **Image Catalog** ||||||
| PUB-131 | AI | [Image Catalog With a Batch Backfill](PUB-131_image-catalog-batch-backfill.md) | P1 | L | PUB-132 (Done) | Phase 1 shipped (v72, 2,424 rows); phase 2 (hooks, sync after upload) implemented; phase 3 (batch) parked |
| PUB-133 | Workflow | [Flow-Aware Image Pick](archive/PUB-133_flow-aware-image-pick.md) | P2 | M | PUB-131 phase 1 (Done) | Done |
| **New Platforms** ||||||
| PUB-027 | Publishing | [Bluesky Publisher](PUB-027_bluesky-publisher.md) | P1 | S | PUB-059 | Not Started |
| PUB-030 | Publishing | [Mastodon / Fediverse Publisher](PUB-030_mastodon-fediverse-publisher.md) | P1 | S | PUB-059 | Not Started |

## Recommended Execution Order (2026-09-27)

Cross-cutting sequencing across every open (non-`Done`) item, set by product management on
2026-09-27. This does **not** overwrite each item's own `Priority` field (P0-P3 stay as hardened) —
it is the order to actually pull items into IMPLEMENT in, gated **security → stabilization →
features**. Rationale: security closes real blast-radius and supply-chain gaps first; stabilization
fixes active production/correctness risk and pays down the debt that gates the next platform;
features ship last because PUB-027/030 are blocked on stabilization work landing (PUB-059) while
PUB-052/081/082 have no blockers left and can run in parallel with stabilization.

Items already `Done` (PUB-055, PUB-065, PUB-066, PUB-061, PUB-079) are excluded — they are shipped and archived.

### 1. Security (do first)

Simplified from an earlier 12-row list on 2026-09-27: eight small, independent CI/Dependabot fixes
had zero dependency on each other (only on already-`Done` items), so they're grouped below into
**parallel lanes** by which files they touch, and the eight originals were merged into two tracked
specs — [PUB-078](PUB-078_ci-security-gate-cleanup-batch.md) and
[PUB-079](archive/PUB-079_dependabot-correctness-and-scope-batch.md) — superseding
PUB-067/068/069/072/073/075/076 (see each file's `Superseded` note; no scope was added or removed).

**Lanes 1-3 have zero file overlap and can run fully concurrently, starting now** (PUB-083 in lane 2
must land before PUB-053 in lane 3). Lane 4 (PUB-079) shipped on 2026-12-22, lane 1 (PUB-063) on 2026-12-24. Lane 5 (PUB-078) is
deferred — pick it up after stabilization or when convenient.

| Lane | ID | Item | Priority | Effort | Why here |
|------|----|------|----------|--------|----------|
| 1 (solo) | [PUB-063](archive/PUB-063_head-object-fail-open.md) | `head_object` fail-open write guards | P1 | S | ✅ Done 2026-12-24 — a transient 403/503 read as "object absent", so an upload/move guard could overwrite an existing image; both now answer 503. |
| 2 (solo, small) | [PUB-083](PUB-083_tenant-factory-shutdown-race.md) | Close the tenant factory shutdown race | P2 | S | Small, self-contained prerequisite for PUB-053's #197 factory-lock work. Gives #197/#201 an invariant to keep. |
| 3 (solo, internally parallel) | [PUB-053](PUB-053_shared-dyno-isolation.md) | Shared-dyno isolation (host lookups, thumbnails, rate limits, executors, keys) | P1 | L | The largest security batch: cross-tenant amplification, decode bombs, shared rate-limit buckets, hung Instagram threads starving storage, per-purpose key derivation. Already decomposed into 6 sub-issues (#196-#203) that are themselves parallelizable across engineers/agents. Closes #168-#170 too. Requires PUB-083 first. |
| 5 (deferred) | [PUB-078](PUB-078_ci-security-gate-cleanup-batch.md) | CI security-gate cleanup (SHA-pin `code-quality.yml`, bandit's alembic gap, pip-audit version drift) | P2 | S | Defense-in-depth, not urgent. Three XS/S fixes finishing what PUB-055 started. No incident or active risk; pick up after stabilization or when convenient. |

> **Removed from this table:** PUB-074 (folded into PUB-079), PUB-070 (absorbed by PUB-060), PUB-071 (deferred — no advisory, P3, blocks nothing).

### 2. Stabilization (do second)

| Order | ID | Item | Priority | Effort | Why here / why this position |
|-------|----|------|----------|--------|-------------------------------|
| 0 | [PUB-084](archive/PUB-084_dry-review-standalone-batch.md) | DRY review standalone batch (waves 1-2 first) | P2 | L | ✅ Done — Wave 1 isolates posted-state in tests before PUB-054/058 rename its helpers; wave 2's `make_app_config` shrinks PUB-056 step 1 from 92 files to one; wave 5 lands before PUB-052. |
| 1 | [PUB-077](PUB-077_db-pool-budget.md) | Fit the DB pool into the shared 20-connection Postgres | P1 | S | Not hypothetical — the orchestrator already hit `TooManyConnectionsError` once (#246) sharing this database. The control plane failing takes every tenant down. Highest-urgency stabilization item. |
| 2 | [PUB-054](archive/PUB-054_publish-state-integrity.md) | Publish state integrity (tenant-keyed state, dedup, lease) | P1 | M | ✅ Done — Cross-tenant 409 leakage, "success with nothing published" loops, and double-post risk on crash. Also unblocks PUB-058 (dependency). |
| 3 | [PUB-064](PUB-064_harness-voice-path-coverage.md) | Make the caption harness exercise the voice path | P1 | S | Cheap, isolated fix for a harness that is currently structurally blind to the PUB-050 feature it's supposed to be measuring — every caption-quality decision downstream (including PUB-052) is flying without instruments until this lands. |
| 4 | [PUB-138](PUB-138_one-storage-protocol-and-library-router.md) | One storage protocol (split from PUB-056, whose parts A and B shipped) | P1 | M | Removes the `type: ignore` and `isinstance` checks around the web layer; blocks PUB-057. |
| 5 | [PUB-057](PUB-057_configuration-consolidation.md) | Configuration consolidation | P1 | L | One config model, one bool parser, a written precedence table. Needs PUB-138 first; blocks PUB-059. |
| 6 | [PUB-058](archive/PUB-058_workflow-stages-and-layering.md) | One caption path, less dead code in the workflow | P2 | M | ✅ Done — Rewritten 2027-01-01 as three small parts: dead code, tests, one shared analyze and caption step. |
| 7 | [PUB-059](PUB-059_web-factory-and-typed-captions.md) | Web app factory, routers, typed platform captions | P2 | M | Needs PUB-057 + PUB-058. Directly re-scopes PUB-027/PUB-030 to cheap, so it gates the features track below. |
| 8 | [PUB-060](PUB-060_test-and-docs-hygiene.md) | Test and docs hygiene | P2 | M | Needs PUB-059 (removes several `conftest.py` resets it would otherwise fight). Last because it's cleanup of the state the items above leave behind, not a risk fix. |

### 3. Features (do third)

| Order | ID | Item | Priority | Effort | Why here / why this position |
|-------|----|------|----------|--------|-------------------------------|
| 1 | [PUB-052](PUB-052_caption-candidate-selection.md) | Caption candidate selection and model trial | P1 | S | No blockers left (PUB-049, PUB-051 both Done) — ready today, and depends on PUB-064 above being true for its own Success Metrics to mean anything. |
| 2 | [PUB-082](PUB-082_runtime-platform-captions.md) | Consume orchestrator per-instance caption overrides | P1 | M | No blockers left (PUB-046, PUB-051 both Done, orchestrator AI_03/PLT_12 shipped). Owner-confirmed need; the orchestrator already sends the data, publisher drops it on the floor. |
| 3 | [PUB-081](archive/PUB-081_publish-reuses-analysis-with-overrides.md) | Publish reuses sidecar analysis when every caption supplied | P2 | S | ✅ Done — shipped 2026-12-21 (#407, v78). Saves one vision call per web publish where every caption is supplied. |
| 4 | [PUB-027](PUB-027_bluesky-publisher.md) | Bluesky publisher | P1 | S | Blocked on PUB-059 (typed captions make this a cheap add instead of an eight-file change). Queue immediately behind PUB-052. |
| 5 | [PUB-030](PUB-030_mastodon-fediverse-publisher.md) | Mastodon / Fediverse publisher | P1 | S | Same blocker as PUB-027; sibling item, same effort. |

> **Optional early pull:** The PUB-138 → 057 → 058 → 059 chain is ~3 months of serial work before
> PUB-027/030 become cheap S-effort items. Consider pulling **one** publisher (e.g. PUB-027) ahead
> of PUB-059, accepting the "eight-file change" cost once to ship real user value sooner. The second
> platform then becomes the cheap add after PUB-059 lands. This trades a bit of throwaway wiring for
> shipping 2 months earlier.

### Changes from 2026-09-27 roadmap review

- PUB-070 absorbed into PUB-060 (same domain: test-suite hygiene, same priority P2).
- PUB-074 (already superseded by PUB-079) removed from execution order Lane 2.
- PUB-071 deferred — no advisory, P3, blocks nothing.
- PUB-078 moved from security-first to deferred — defense-in-depth, no active risk.
- PUB-079 trimmed from 14 ACs to 11; live-verification steps moved to PR checklist.
- PUB-057/058 code-facts noted as handoff-time concerns, not spec-hardcoded line numbers.
- PUB-027 or PUB-030 may optionally be pulled ahead of PUB-059 (see Features §3 note above).
- PUB-081 and PUB-082 added to Features execution order (were in index but missing from sequencing).
- PUB-083 added to Security execution order as prerequisite for PUB-053.
- PUB-084 added (2026-09-27, #291 review standalone batch) at the head of Stabilization; PUB-053 runs #201 last, after PUB-056.

## Priority Definitions

| Priority | Meaning |
|----------|---------|
| **INF** | Infrastructure — shipped foundation. Not actively developed. |
| **P0** | Critical — blocks other work or addresses a production issue |
| **P1** | High — next items to build; clear user or operational value |
| **P2** | Medium — valuable but can wait; may need design |
| **P3** | Future — ideas, research, or long-term vision |

## Effort Estimates

| Size | Description |
|------|-------------|
| **S** | Small — single module, < 1 week |
| **M** | Medium — multiple modules, 1-2 weeks |
| **L** | Large — significant feature, 2-4 weeks |
| **XL** | Extra Large — major initiative, 1+ month |

## Categories

| Category | What it covers |
|----------|---------------|
| Foundation | Core workflow, orchestration, domain models |
| Web UI | FastAPI web admin, templates, UX |
| Publishing | Platform publishers (Telegram, Email) |
| Storage | Dropbox adapter, file management, archival |
| AI | OpenAI Vision analysis, caption generation |
| Config | Configuration loading, env vars, feature flags |
| Ops | Deployment, Heroku, DNS, scripts |
| Observability | Logging, metrics, performance |

## Status Values

| Status | Meaning |
|--------|---------|
| `Proposal` | Idea captured, needs scoping |
| `Not Started` | Scoped with ACs, ready to implement |
| `In Progress` | Actively being implemented |
| `Done` | Delivered and verified |
| `Deferred` | Deprioritized, may revisit |
| `Superseded` | Replaced by another item |

## Lifecycle

Each roadmap item follows a 7-stage lifecycle across two tools:

```
Cursor:  CREATE → HARDEN → [handoff] → REVIEW → DEPLOY → ARCHIVE
Claude:                      IMPLEMENT → VERIFY
```

See `/product-lifecycle` for the full guide.

Archived items carry a **Verified** evidence line (PR #, merge commit, test/coverage numbers)
under their header table, added by `/product-archive` — not just a bare `Done` status word.
This is what makes drift (a `Done` item that quietly regressed) checkable at a glance instead
of only surfacing during a manual `/product-health-check`.

## Historical Context

Items PUB-000 through PUB-022 were migrated from the original Epics/Features/Stories hierarchy in `docs_v2/08_Epics/` (now archived). The original detailed story-level documentation is preserved there for reference.

## Related

- [Architecture](../03_Architecture/ARCHITECTURE.md)
- [Architecture Decision Records](../03_Architecture/adr/README.md)
- [Specification](../02_Specifications/SPECIFICATION.md)
- [Configuration](../05_Configuration/CONFIGURATION.md)
- [Testing](../10_Testing/README.md)
- [Quality Reviews](../09_Reviews/QUALITY_METRICS.md)
- [Archived Epics (historical)](../08_Epics/README.md)
