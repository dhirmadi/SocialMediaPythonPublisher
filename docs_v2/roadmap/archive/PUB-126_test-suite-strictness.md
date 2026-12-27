# PUB-126: A Test Suite That Cannot Pass Silently

| Field | Value |
|-------|-------|
| **ID** | PUB-126 |
| **Category** | Foundation |
| **Priority** | P2 |
| **Effort** | M |
| **Status** | Done |
| **Dependencies** | — |

## User Story

As a platform maintainer, I want tests that fail on warnings, network use and vacuous assertions, so that green means something.

## Problem

Measured on `6d69119` (2026-12-27), 4,038 tests:

- **A test calls OpenAI.** `web/test_web_service_coverage.py::TestAnalyzeAndCaptionSdCaptionFallback::test_falls_back_to_legacy_caption_on_sd_error` stubs a method the web path no longer uses, so it contacts `api.openai.com` with a dummy key. It passes because the code treats any failure as "use the fallback". It passes offline and with the connection blocked too.
- **Assertions that cannot fail, or fail too rarely:** see the list under Implementation Notes.
- **Warnings are ignored.** With warnings as errors, 47 tests fail and one errors. 44 pass cookies per request (`web/test_library_api.py` 11, `web/test_library_sort_filter.py` 33). The rest come from connections that are never closed, by the OpenAI test and by the database engine in `test_cli_tenant_option.py`. Python reports those when it frees memory, so the failure lands on a random test.
- No strict markers or config, no timeout per test, no branch coverage. Branch coverage measures 95% today.

Already true, and only pinned here: a bare `load_dotenv()` cannot read the workspace `.env` in tests; no test is skipped for a missing `.env`; with `require_admin` neutered, 119 web tests fail.

## Desired Outcome

A green run means that no test used the network, no warning was ignored, and every repaired assertion can fail.

## Scope

**In scope:**
- A network guard in the root `conftest.py`
- The weak assertions listed below
- Strict markers, strict config, warnings as errors with listed exceptions, a timeout per test
- Branch coverage, gated at the same 85
- The cookie migration and the unclosed engines

**Out of scope:**
- Moving repeated test helpers into shared modules (moved to PUB-060)
- Test-tree reorganisation
- Mutation testing
- Network use by child processes that a test starts, UDP, and event loops written in C such as `uvloop` (not installed)
- Changes under `publisher_v2/src/`

## Acceptance Criteria

- AC1: Given a test that opens a TCP connection to a non-loopback host, or looks one up with `getaddrinfo` or `gethostbyname`, when it runs, then the attempt is blocked and the run fails with the host in the message, also when the code under test catches the error, and also when it happens during import or in a shared fixture. Loopback stays open.
- AC2: Given the suite, when a bare `load_dotenv()` runs, then the workspace `.env` is not read.
- AC3: Given each repaired assertion, when the behaviour it guards is broken, then the test fails (recorded in the PR).
- AC4: Given a test that emits a warning not on the exception list, when it runs, then the run fails. A test pins the exact exception list; each entry names one message and category, with its reason in a comment.
- AC5: Given a coverage run, then branches are measured and the threshold stays 85.
- AC6: Given the suite, then no test passes cookies per request, and that warning is not on the exception list.
- AC7: Given `require_admin` is neutered, then the negative auth tests still fail after the cookie migration (count recorded in the PR; 119 before).
- AC8: Given an environment without `.env`, as in CI, then no test is skipped for that reason, and the telemetry test gets a 200 and checks the timing field.
- AC9: Given the pytest configuration, then strict markers, strict config and a 60 second timeout per test are on.
- AC10: Given the whole suite with a forced garbage collection after each test and warnings as errors, when it runs, then no unclosed database connection or socket is reported (one-off check, recorded in the PR).
- AC11: This item closes no GitHub issue.

## Implementation Notes

**Network guard.** `pytest-socket` was considered and is not used. Its error is swallowed by the code's own `except Exception`, so the OpenAI test above still passes, and with loopback allowed it does not block name lookups. Instead `conftest.py` replaces `socket.getaddrinfo`, `socket.gethostbyname` and `socket.socket.connect`/`connect_ex` once, at import, like it already does for `load_dotenv`. For a non-loopback host the replacement records the attempt and raises `OSError`. An autouse fixture reads and clears the record at teardown and fails the test when it is not empty. It does not clear at setup, so an attempt during collection fails the first test. The record is shared between threads, because asyncio resolves names in a worker thread. Allowed: `localhost`, `127.0.0.0/8`, `::1`, an empty host and Unix sockets, each as `str` and as `bytes`. The machine's own name (`socket.gethostname()`) is allowed as well, and `socket.getfqdn` stays untouched: `smtplib` looks both up on every connection.

**New dependency.** Only `pytest-timeout` (dev group; approved 2026-12-27).

**Warnings.** `filterwarnings = ["error", ...]`. One exception is needed today: `PytestRemovedIn10Warning` about `CallSpec2`, raised by the `anyio` plugin. The e2e suite also hits a deprecated session fixture in `pytest-playwright` (`base_url`); `e2e/conftest.py` overrides that fixture, so no second exception is needed.

**Weak assertions to repair:**

| Test | Today | Repair |
|---|---|---|
| `test_caption_history_db.py`: `test_build_platform_block_without_history`, `..._empty_history`, `test_none_history_produces_no_block` | Look for a text the code no longer produces | `"Recent openings to avoid"` and `"Recent endings to avoid"` are both absent |
| `web/test_library_api.py::TestNoCredentials::test_no_credentials_in_responses_or_logs` | The listing is mocked and the secret never enters the code; logs are not read | Use `managed_real_app` and let `FakeS3` fail with a `ClientError` that contains the secret: 503, and the secret is in neither the response nor the logs |
| `test_pub028_smart_hashtags.py::test_generate_prompt_byte_identical_when_smart_false` | First half adds nothing; misses the wording with a number | `"relevant hashtags" not in prompt` |
| `test_captions_platform_limits_static.py::test_format_caption_email_sanitizes_and_limits`: `" - " in out or "-" in out` | Any hyphen passes | `" - " in out` |
| `test_storage_protocol.py::test_protocol_is_runtime_checkable` | Reads private attributes | `isinstance` accepts a full double and refuses `object()` |
| `test_ai_vision_analysis_telemetry.py`: `.get("vision_analysis_ms", 0) >= 0` | Passes when the field is missing | The field is present and a number (`services/ai.py` logs a float), not `None`, text or `bool` |
| `test_e2e_performance_telemetry.py::test_web_random_image_emits_telemetry` | Accepts 200, 403, 404, 503 | 200, and `web_random_image_ms` is an `int` |
| `web_integration/`: `test_keep_remove_endpoint_success_flow`, `test_delete_endpoint_success_flow` | Accept 200 or 404 | 200, and the fake received `test.jpg` |
| `web/test_web_service_coverage.py::test_falls_back_to_legacy_caption_on_sd_error` | Stubs a method the web path no longer uses | Make `create_multi_caption_pair_from_analysis` fail and keep the stub of `create_caption_from_analysis`; check that both were called |
| `web/test_web_service_coverage.py::test_continues_on_sidecar_write_failure` | Passes when the sidecar write is never attempted | The failing write was called once |

The status changes in this table were tried on `6d69119` and pass.

**Coverage.** Set `branch = true` in `[tool.coverage.run]`. `test_coverage_gate_config.py` pins the threshold in two places; both stay 85.

**Effect on dependency updates.** A Dependabot PR that brings a new deprecation warning now fails. That is intended; the fix or a reasoned exception goes in that PR.

## Related

- Source: full code review of 2026-12-05 at commit `636cb9a`. Test paths are relative to `publisher_v2/tests/`.
- [PUB-060](../PUB-060_test-and-docs-hygiene.md)

## Change Log

- 2026-12-05 — Added AC6-AC8 so the work taken over from PUB-060 has criteria.
- 2026-12-05 — AC1 allows loopback (e2e needs it); added AC9; noted the PUB-056 premise change and the coverage-threshold decision.
- 2026-12-05 — Owner decision: keep 85 with branch coverage; add tests rather than lower it.
- 2026-12-27 — Hardened against `6d69119`: found the test that calls OpenAI; own network guard instead of `pytest-socket`; AC10 and AC11 added; shared helpers moved to PUB-060 (owner decision).
- 2026-12-27 — Corrected during implementation: `vision_analysis_ms` is a float, so the check asks for a number.
- 2026-12-27 — Added during implementation: the sidecar write failure test, the `base_url` override for e2e, and a check at the end of the session for attempts in the last fixture teardown.
- 2026-12-27 — Done: merged in PR #440.
