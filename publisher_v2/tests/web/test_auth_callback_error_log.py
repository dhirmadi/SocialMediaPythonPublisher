"""A failing Auth0 callback logs the error through ``describe_error`` and still redirects."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from json_lines import configured_root, events

from publisher_v2.config.schema import Auth0Config
from publisher_v2.utils.logging import describe_error
from publisher_v2.web.dependencies import get_request_service

MARKER = "ZQXEXCMESSAGE"


class _UpstreamError(Exception):
    """An identity-provider style error: status, code and description, with the marker in its text."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(f"token exchange failed {MARKER}")
        self.status_code = status_code
        self.code = code
        self.description = f"description {MARKER}"


@pytest.fixture
def client() -> Iterator[TestClient]:
    env = {"WEB_SESSION_SECRET": "test-session-key", "WEB_DEBUG": "1"}  # pragma: allowlist secret
    with patch.dict("os.environ", env):
        from publisher_v2.web.app import app

        with TestClient(app) as c:
            yield c


@pytest.fixture
def service() -> Iterator[MagicMock]:
    with patch("publisher_v2.web.routers.auth.WebImageService") as service_cls:
        instance = service_cls.return_value
        instance.config.auth0 = Auth0Config(
            domain="test.auth0.com",
            client_id="test-client-id",
            client_secret="test-client-value",  # pragma: allowlist secret
            callback_url="http://testserver/auth/callback",
            admin_emails="admin@example.com",
        )
        yield instance


@pytest.fixture
def oauth() -> Iterator[MagicMock]:
    with patch("publisher_v2.web.routers.auth.oauth") as mock:
        mock._registry = {"auth0": True}
        mock.auth0 = AsyncMock()
        yield mock


def _records(caplog: pytest.LogCaptureFixture, event: str) -> list[tuple[logging.LogRecord, dict[str, Any]]]:
    out = []
    for rec in caplog.records:
        try:
            payload = json.loads(rec.getMessage())
        except ValueError:
            continue
        if isinstance(payload, dict) and payload.get("message") == event:
            out.append((rec, payload))
    return out


def test_auth_callback_exception_logs_describe_error(
    client: TestClient,
    service: MagicMock,
    oauth: MagicMock,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The callback's failure line carries the error's class, status and code; the redirect is unchanged."""
    from publisher_v2.web.app import app

    error = _UpstreamError(400, "invalid_grant")
    oauth.auth0.authorize_access_token.side_effect = error
    app.dependency_overrides[get_request_service] = lambda request=None: service
    _handler, stream = configured_root(logging.DEBUG)
    # ``setup_logging`` replaced the root handlers; caplog still supplies the records checked below.
    logging.getLogger().addHandler(caplog.handler)
    try:
        response = client.get("/auth/callback?code=123&state=xyz", follow_redirects=False)
    finally:
        app.dependency_overrides = {}

    assert response.status_code == 303
    assert response.headers["location"] == "/?auth_error=callback_failed"

    records = _records(caplog, "auth_callback_exception")
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == logging.ERROR
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=400 code=invalid_grant"

    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in repr(record.args)
    # caplog's own formatter prints the text of ``exc_info``; the line that counts is the handler's.
    assert len(events(stream.getvalue(), "auth_callback_exception")) == 1
    assert MARKER not in stream.getvalue()
    captured = capsys.readouterr()
    assert MARKER not in captured.out
    assert MARKER not in captured.err
