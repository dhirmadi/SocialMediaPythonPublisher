# PUB-112: Verify the SMTP Server's Certificate

| Field | Value |
|-------|-------|
| **ID** | PUB-112 |
| **Category** | Publishing |
| **Priority** | P1 |
| **Effort** | S |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a publisher operator, I want my SMTP password sent only to the genuine mail server, so that nobody on the network path can capture it.

## Problem

`server.starttls()` is called with no SSL context (`services/publishers/email.py:129` at `19773f0`). On Python 3.12 that context does not verify the certificate or host name. With `use_tls=False` the login is sent in plaintext. Port 465 (implicit TLS) is not supported at all: `smtplib.SMTP` waits for a plaintext greeting that never comes.

## Desired Outcome

TLS is always verified before credentials are sent. There is no opt-out.

## Scope

**In scope:**
- One verified context from `ssl.create_default_context()` for every SMTP connection
- STARTTLS with that context on ports other than 465
- Implicit TLS (`smtplib.SMTP_SSL`) for port 465
- Always verify the certificate and refuse to authenticate over plaintext; no opt-out setting (owner decision, 2026-12-05). `use_tls=False` on a port other than 465 therefore stops working
- Update the existing test fakes and the one existing test that pins plaintext behaviour (AC7)
- Neutral doc update of the `email_server.use_tls` row (AC8)

**Out of scope:**
- DKIM/SPF/DMARC
- Database TLS (PUB-087)
- A custom CA bundle or pinning setting
- Changing `is_enabled()`, config models or the orchestrator contract

## Acceptance Criteria

- AC1: Given a port other than 465 and `use_tls=True`, then `starttls(context=ctx)` is called before `login`, where `ctx.verify_mode == ssl.CERT_REQUIRED` and `ctx.check_hostname is True`. The connection still uses the configured static SMTP timeout.
- AC2: Given a server whose certificate does not verify, then `login` is never called and nothing is sent; publish returns `success=False`. Proven twice: (a) a fake whose `starttls` raises `ssl.SSLCertVerificationError` (no `login`, no `sendmail`); (b) a real loopback SMTP server that offers STARTTLS with a self-signed certificate — the server never receives an `AUTH` command (skip if `cryptography` is not importable).
- AC3: Given port 465, then `smtplib.SMTP_SSL(host, 465, timeout=..., context=ctx)` is used with the same verified context, `smtplib.SMTP` is not constructed and `starttls` is not called — whatever `use_tls` says.
- AC4: Given `use_tls=False` and a port other than 465, then publish returns `success=False` with `error == "SMTP requires TLS: enable use_tls or use port 465"`, no SMTP connection is opened (neither `SMTP` nor `SMTP_SSL` constructed), `login` is never called, and no setting allows it.
- AC5: Given a server that does not advertise STARTTLS (`starttls` raises `smtplib.SMTPNotSupportedError`), then `login` is never called and publish returns `success=False`.
- AC6: No password appears in any log line or in `PublishResult.error` from the AC2, AC4 and AC5 paths (password sentinel built at runtime, never a literal in source).
- AC7: Existing SMTP fakes accept the `context` keyword (`test_publisher_failure_log.py`, `test_publishers_platforms.py`, `web/conftest.py`, `test_email_dead_config.py`); `test_use_tls_controls_starttls[use_tls_false_skips_starttls]` is replaced by AC4's behaviour. No other existing test changes.
- AC8: `docs_v2/02_Specifications/ORCHESTRATOR_RUNTIME_CONFIG_SCHEMA_REFERENCE.md` describes `use_tls` as it now behaves (port 465 → implicit TLS; other ports require STARTTLS, `use_tls=false` refused) without describing the earlier behaviour as a weakness.
- AC9: No GitHub issue is closed by this item.

## Implementation Notes

- Platform SMTP projected by the orchestrator always sets `use_tls: True`; the port comes from `PLATFORM_SMTP_PORT`. A workspace `email_server` override can carry its own port/`use_tls`. Before deploying, confirm the production SMTP host and port, and that no workspace override sets `use_tls: false` or uses a self-signed server.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Paths are relative to `publisher_v2/src/publisher_v2/` unless they start at the repo root.
- PUB-087

## Change Log

- 2026-12-05 — Owner decision: SMTP always verifies certificates, no opt-out. Scope and AC4 updated.
- 2026-12-21 — Hardened against `19773f0`: exact AC4 error text and no connection opened; AC3 independent of `use_tls`; AC2 real loopback proof; AC5 no-STARTTLS server; AC7 test fakes and the plaintext test; AC8 docs; AC9 no issue. Status → Hardened.
- 2026-12-21 — Shipped in PR #415. Status Done; archived.
