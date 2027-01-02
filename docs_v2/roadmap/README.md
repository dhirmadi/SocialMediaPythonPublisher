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
| PUB-052 | AI | [Caption Candidate Selection and Model Trial](archive/PUB-052_caption-candidate-selection.md) | P1 | S | PUB-049 (Done), PUB-051 (Done) | Superseded |
| PUB-053 | Web UI | [Shared-Dyno Isolation](PUB-053_shared-dyno-isolation.md) | P1 | L | PUB-047, PUB-083 | Proposal |
| PUB-054 | Foundation | [Publish State Integrity](archive/PUB-054_publish-state-integrity.md) | P1 | M | PUB-047, PUB-109, PUB-110 (all Done) | Done |
| PUB-055 | Ops | [CI Security Gates](archive/PUB-055_ci-security-gates.md) | P1 | S | — | Done |
| PUB-056 | Storage | [Remove the Dropbox Backend and Consolidate Storage](archive/PUB-056_dropbox-removal-or-typing.md) | P1 | M | PUB-047, PUB-063 | Done |
| PUB-107 | Storage | [Managed Storage Never Silently Overwrites or Half-Moves an Image](archive/PUB-107_managed-storage-no-silent-overwrite.md) | P0 | M | PUB-056, PUB-063 | Done |
| PUB-138 | Storage | [One Storage Protocol and a Library Router That Uses It](PUB-138_one-storage-protocol-and-library-router.md) | P1 | M | PUB-056 (Done), PUB-107 (Done) | Proposal |
| PUB-057 | Config | [Delete Dead Settings and Config Paths That Never Run](PUB-057_configuration-consolidation.md) | P1 | M | PUB-138, PUB-058 | Proposal |
| PUB-058 | Foundation | [One Caption Path and Less Dead Code in the Workflow](archive/PUB-058_workflow-stages-and-layering.md) | P2 | M | PUB-054, PUB-105 (all Done) | Done |
| PUB-059 | Web UI | [Web Route, Publisher and Service Duplication Cleanup](PUB-059_web-factory-and-typed-captions.md) | P2 | M | PUB-058 | Proposal |
| PUB-060 | Foundation | [Test and Docs Hygiene](PUB-060_test-and-docs-hygiene.md) | P2 | M | PUB-057, PUB-058, PUB-124 | Proposal |
| PUB-061 | Foundation | [Storage-Ops Drain Deadline — Stop Under-Billing a Slow-but-Alive Orchestrator](archive/PUB-061_storage-ops-drain-deadline.md) | P2 | XS | PUB-047 | Done |
| PUB-062 | Foundation | [Drain-Only Request Timeout — Deliver Batches a Slow Orchestrator Can Still Answer](PUB-062_drain-request-timeout.md) | P2 | XS | PUB-061 | Deferred |
| PUB-063 | Foundation | [Distinguish "absent" from "could not tell" in head_object](archive/PUB-063_head-object-fail-open.md) | P1 | S | PUB-048 | Done |
| PUB-064 | AI | [Make the Caption Harness Exercise the Voice Path](archive/PUB-064_harness-voice-path-coverage.md) | P1 | S | PUB-049, PUB-050 | Superseded |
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
| PUB-077 | Ops | [Fit the DB Connection Pool into the Database's Connection Limit](PUB-077_db-pool-budget.md) | P1 | S | PUB-047, Hetzner cutover | Proposal |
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
| **Proposals From the 2026-12-05 Code Review** ||||||
| PUB-118 | Ops | [Database and Migration Operational Safety](PUB-118_database-operational-safety.md) | P2 | S | PUB-077, Hetzner cutover | Proposal |
| PUB-119 | Storage | [Lightroom Sync Recovers From a Stale Lock](PUB-119_migration-and-sync-tool-safety.md) | P1 | S | — | Proposal |
| PUB-121 | Web UI | [Admin UI Meets WCAG 2.2 AA](PUB-121_admin-ui-accessibility.md) | P2 | M | PUB-120 (Done), PUB-128 (frontend split) | Proposal |
| PUB-124 | Foundation | [Documentation Matches the Code](PUB-124_documentation-accuracy.md) | P1 | S | — | Proposal |
| PUB-125 | Foundation | [Strict Typing and a Wider Lint Rule Set](PUB-125_static-analysis-strictness.md) | P2 | M | — | Proposal |
| PUB-127 | Foundation | [Remove Dead Files and Code Not Owned by Another Item](PUB-127_repository-hygiene-and-dead-code.md) | P2 | S | — | Proposal |
| PUB-128 | Foundation | [Split the Oversized Modules Not Covered Elsewhere](PUB-128_module-decomposition.md) | P3 | L | PUB-056, PUB-058, PUB-120 (all Done) | Proposal |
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
| PUB-131 | AI | [Image Catalog With a Batch Backfill](PUB-131_image-catalog-batch-backfill.md) | P1 | L | PUB-132 (Done) | In Progress (phases 1 and 2 live; phase 3, batch, parked) |
| PUB-133 | Workflow | [Flow-Aware Image Pick](archive/PUB-133_flow-aware-image-pick.md) | P2 | M | PUB-131 phase 1 (Done) | Done |
| **New Platforms** ||||||
| PUB-027 | Publishing | [Bluesky Publisher](PUB-027_bluesky-publisher.md) | P1 | M | — | Deferred |
| PUB-030 | Publishing | [Mastodon / Fediverse Publisher](PUB-030_mastodon-fediverse-publisher.md) | P1 | M | — | Deferred |

## Order of Work (2027-01-02)

The open items in the order they are planned. It replaces the order of 2026-09-27, most of which has shipped.
Security hardening that is not published yet is planned separately.

| Step | Items | Why here |
|------|-------|----------|
| 1. Gates | [PUB-078](PUB-078_ci-security-gate-cleanup-batch.md), [PUB-124](PUB-124_documentation-accuracy.md), first part of [PUB-125](PUB-125_static-analysis-strictness.md) | Every later change passes through them |
| 2. Lifecycle and operations | [PUB-083](PUB-083_tenant-factory-shutdown-race.md), then [PUB-053](PUB-053_shared-dyno-isolation.md); [PUB-119](PUB-119_migration-and-sync-tool-safety.md); after the database move [PUB-077](PUB-077_db-pool-budget.md), then [PUB-118](PUB-118_database-operational-safety.md) | The pool is sized against the limit of the new database |
| 3. Structure | [PUB-138](PUB-138_one-storage-protocol-and-library-router.md), [PUB-057](PUB-057_configuration-consolidation.md), [PUB-059](PUB-059_web-factory-and-typed-captions.md), [PUB-127](PUB-127_repository-hygiene-and-dead-code.md), backend part of [PUB-128](PUB-128_module-decomposition.md), rest of PUB-125 | Refactor after behaviour has stopped changing |
| 4. Interface | Frontend split of PUB-128, then [PUB-121](PUB-121_admin-ui-accessibility.md) | Split before the accessibility work |
| 5. Close | [PUB-060](PUB-060_test-and-docs-hygiene.md) | Cleans up what the steps above leave behind |

**No fixed place:** [PUB-082](PUB-082_runtime-platform-captions.md), which nothing blocks, and phase 3 of PUB-131, which is parked.

**Deferred:** PUB-027, PUB-030, PUB-062 and PUB-071.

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
