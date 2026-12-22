# PUB-123: JSON Log Lines and One ID per Request

| Field | Value |
|-------|-------|
| **ID** | PUB-123 |
| **Category** | Observability |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | PUB-113, PUB-135 (Done) |

## User Story

As a platform maintainer, I want to follow one request through the logs and see where an unexpected error came from, so that I can diagnose a failure after the fact.

## Problem (checked against `3d525f8`, 2026-12-22)

- Log lines were `time - logger - LEVEL - {json}`, with tracebacks and uvicorn lines as plain text, so no tool could parse the output as a whole.
- A web publish had two unrelated IDs: one for the request and one made by the workflow. Orchestrator calls made a third.
- Library routes had no request ID, duration or error event.
- An unexpected error answered with a 500 was logged without a traceback.
- `extra=` fields were dropped by the formatter.

## Desired Outcome

Every line the app writes is one JSON object, and one ID joins all lines of a request.

## Scope

**In scope:**
- JSON formatter that keeps every PUB-113 guarantee
- One request ID, carried into the workflow, library routes and orchestrator calls
- One request line per request, replacing uvicorn's access line
- Traceback on unexpected errors
- Login events show the email address masked (owner decision, 2026-12-22)

**Out of scope:**
- Log retention (#319), dashboards, distributed tracing
- Lines the app does not write: platform and router lines, the release phase, output before startup

## Acceptance Criteria

- AC1: Given `setup_logging()` has run, when the app, a library, uvicorn or a warning logs a line, with or without a traceback, then the output is exactly one physical line that parses as one JSON object with `timestamp`, `level`, `logger` and `message`. If formatting fails, the fixed fallback is JSON too.
- AC2: Given a `log_json` call, then its fields are top-level keys and event names are unchanged. A field that would overwrite `level` or `logger` is kept under another key.
- AC3: Given a secret inside a value holding quotes, backslashes or newlines, or as the value of a key such as `password`, then it is redacted and the line still parses. Every PUB-113 guarantee still holds; its tests change only where they assert the text layout.
- AC4: Given a publish request, then all lines written while handling it, including the workflow, worker threads and orchestrator calls, carry the ID returned in `X-Correlation-ID`, and the caption history row stores the same ID. Two simultaneous requests never share one.
- AC5: Given a CLI run, then all workflow lines share one generated ID. Given background work that outlives its request (catalog sync, usage and storage-ops meters), then it does not carry that request's ID.
- AC6: Given any request except a successful health check, including 4xx, 413, unknown host, library routes and a client disconnect, then exactly one `http_request` line records method, route template, status, `duration_ms` and ID. It holds no query string, IP address or file name. uvicorn's access line is no longer written.
- AC7: Given an unexpected error in any route, then exactly one ERROR line has the redacted traceback in a `traceback` field, and the client gets the same response as today.
- AC8: Given the former `extra=` calls, then their fields appear in the line.
- AC9: Given a login event, then the email appears only masked: first character, `***`, `@` and the domain; a value without a usable `@` becomes `***`.
- AC10: Given a scan of `src/publisher_v2`, then no logger call uses an f-string or `extra=`.
- AC11: No GitHub issue is closed by this item (#319 stays open).

## Implementation Notes

- Strings and sensitive keys are redacted before `json.dumps`, so the line always parses.
- `record.msg` stays a JSON string; the formatter takes the fields from a private record attribute.
- The request middleware is plain ASGI and outermost, so early refusals are covered.

## Related

- PUB-113 and PUB-135 (redaction rules), #319

## Change Log

- 2026-12-22 — Specified against `3d525f8`. Owner decision: login email masked.
- 2026-12-22 — Shipped in PR #423. Status Done; archived. Remaining work is tracked separately.
