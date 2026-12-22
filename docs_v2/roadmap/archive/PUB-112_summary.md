# PUB-112 — Verify the SMTP Server's Certificate: Implementation Summary

**Status:** Done — shipped in PR #415, deployed 2026-12-21
**Date:** 2026-12-21

## Files Changed
- `publisher_v2/src/publisher_v2/services/publishers/email.py` — `_open_smtp` helper; one `ssl.create_default_context()` per send; port 465 → `SMTP_SSL(..., context=)`; other ports `starttls(context=)` before login; `use_tls=False` on non-465 refused before `asyncio.to_thread` with fixed error.
- `publisher_v2/tests/test_email_transport.py` — new, 11 cases (AC1–AC6), incl. real loopback STARTTLS server with self-signed cert.
- Fakes accept `context=` (AC7): `test_publisher_failure_log.py`, `test_publishers_platforms.py`, `web/conftest.py`, `test_email_dead_config.py`; `use_tls_false_skips_starttls` case removed; module docstring of `test_email_dead_config.py` reworded (outside strict AC7 wording, accepted).
- `.secrets.baseline` — existing `test_email_dead_config.py` entry line 144 → 143 (line shift only; version kept 1.4.0; no new allowlist entry).
- Docs (AC8): `ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md` use_tls row + bullets, `SPECIFICATION.md:154`, `CONFIGURATION.md:556-560`.

## Acceptance Criteria
- [x] AC1 — `test_starttls_uses_verifying_context`, `test_starttls_keeps_configured_timeout`
- [x] AC2 — `test_certificate_failure_skips_login`, `test_self_signed_server_never_receives_auth`
- [x] AC3 — `test_port_465_uses_implicit_tls`, `test_port_465_ignores_use_tls_false`
- [x] AC4 — `test_plaintext_refused_without_connecting`
- [x] AC5 — `test_server_without_starttls_skips_login`
- [x] AC6 — `test_failure_paths_never_log_password` (3 cases)
- [x] AC7 — existing suite green with updated fakes
- [x] AC8 — docs updated neutrally
- [x] AC9 — no issue closed (PR body must say so)

## Quality Gates
- Format ✅ Lint ✅ mypy ✅ pre-commit (all hooks on changed files) ✅
- Tests: 2886 passed, 2 skipped (seeds 1027517439, 1596786884, 3835846239, 1213801934, and -p no:randomly)
- Coverage: 95% overall; email.py 96% (missed lines outside new code)

## Subagent Verdicts
- `code-reviewer`: BLOCKED → resolved. Blocker: test constant named `PASSWORD` tripped detect-secrets (name-based) → renamed `LOGIN_SENTINEL`. Mutation checks: all meaningful mutants killed (no context, SMTP on 465, refusal removed, unverified context, login before starttls, timeout dropped). Surviving mutant "starttls only if use_tls" is behaviour-equivalent.
- `security-auditor`: APPROVE WITH NOTES — 9 loopback probes (hostname mismatch, self-signed, STARTTLS 454, STARTTLS not advertised, plaintext, implicit TLS self-signed/mismatch, valid controls): AUTH only ever after verified TLS; password never in logs/errors. Note: trust store follows SSL_CERT_FILE/SSL_CERT_DIR (stdlib normal).

## Notes
- Base code at 19773f0 could not use port 465 at all (SMTP waits for plaintext greeting).
- Docs drift outside scope: schema reference still says `email_server.username` is ignored; code uses it for login. Candidate for a separate small docs fix.
- Deploy check: the production SMTP server was confirmed to offer STARTTLS with a valid certificate; a verified handshake (TLS 1.3) was checked from a staging one-off dyno before promotion.
