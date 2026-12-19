"""Per-file migration failures log the error through ``describe_error``; counting and continuing are unchanged."""

from __future__ import annotations

import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest

from publisher_v2.utils.logging import describe_error

MARKER = "ZQXEXCMESSAGE"


class _UpstreamError(Exception):
    """A storage-SDK style error with status and code, the marker in its message."""

    def __init__(self, status_code: int, code: str) -> None:
        super().__init__(f"storage call failed {MARKER}")
        self.status_code = status_code
        self.code = code


def _source(failing_op: str, error: Exception) -> AsyncMock:
    source = AsyncMock()
    source.list_images_with_hashes = AsyncMock(return_value=[("bad.jpg", "h1"), ("good.jpg", "h2")])

    async def _download_image(_folder: str, filename: str) -> bytes:
        if failing_op == "download" and filename == "bad.jpg":
            raise error
        return b"image-" + filename.encode()

    async def _download_sidecar(_folder: str, filename: str) -> bytes | None:
        if failing_op == "sidecar" and filename == "bad.jpg":
            raise error
        return b"caption"

    source.download_image = AsyncMock(side_effect=_download_image)
    source.download_sidecar_if_exists = AsyncMock(side_effect=_download_sidecar)
    return source


def _target(failing_op: str, error: Exception) -> AsyncMock:
    target = AsyncMock()
    target.uploaded = {}

    async def _put_object(key: str, body: bytes, content_type: str = "") -> None:
        if failing_op == "upload" and key.endswith("bad.jpg"):
            raise error
        target.uploaded[key] = body

    target.exists = AsyncMock(return_value=False)
    target.put_object = AsyncMock(side_effect=_put_object)
    return target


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


@pytest.mark.parametrize(
    ("failing_op", "event", "level", "copied", "errors"),
    [
        pytest.param("sidecar", "migration_sidecar_error", logging.WARNING, 2, 0, id="sidecar"),
        pytest.param("download", "migration_download_error", logging.ERROR, 1, 1, id="download"),
        pytest.param("upload", "migration_upload_error", logging.ERROR, 1, 1, id="upload"),
    ],
)
async def test_migration_errors_log_describe_error(
    failing_op: str,
    event: str,
    level: int,
    copied: int,
    errors: int,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A failed sidecar copy, download or upload logs the error's class, status and code and the run goes on."""
    from publisher_v2.tools.migrate_storage import run_migration

    error = _UpstreamError(503, "ServiceUnavailable")
    source = _source(failing_op, error)
    target = _target(failing_op, error)
    caplog.set_level(logging.DEBUG)

    result = await run_migration(
        source=source,
        target=target,
        source_folder="/Photos",
        target_prefix="t/i",
        subfolders=[],
        dry_run=False,
        limit=None,
    )

    assert result.copied == copied
    assert result.errors == errors
    assert "t/i/good.jpg" in target.uploaded, "the run must continue past the failing file"

    records = _records(caplog, event)
    assert len(records) == 1, caplog.text
    rec, payload = records[0]
    assert rec.levelno == level
    assert payload["file"] == "bad.jpg"
    assert payload["error"] == describe_error(error)
    assert payload["error"] == "_UpstreamError status=503 code=ServiceUnavailable"

    for record in caplog.records:
        assert MARKER not in record.getMessage()
        assert MARKER not in repr(record.args)
    assert MARKER not in caplog.text
    captured = capsys.readouterr()
    assert MARKER not in captured.out
    assert MARKER not in captured.err
