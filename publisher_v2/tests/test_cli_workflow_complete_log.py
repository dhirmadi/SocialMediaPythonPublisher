"""The CLI's ``workflow_complete`` line lists each publish result as ``success`` and ``post_id``.

The run's wiring is replaced the same way ``test_app_cli.py`` does it; the orchestrator returns
a result whose failed publish carries ``ZQXLOGMARK`` in ``error``. The log line keeps the
per-platform outcome and drops the error text.
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from publisher_v2.app import main_async
from publisher_v2.core.models import PublishResult

MARKER = "ZQXLOGMARK"


class _ListHandler(logging.Handler):
    """Collects records on the ``publisher_v2`` logger, which ``setup_logging`` leaves alone."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@pytest.fixture
def records() -> Any:
    handler = _ListHandler()
    logger = logging.getLogger("publisher_v2")
    logger.addHandler(handler)
    yield handler.records
    logger.removeHandler(handler)


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    try:
        payload = json.loads(record.getMessage())
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


@pytest.mark.parametrize(("outcome", "exit_code"), [(None, 1), ("nothing_left_to_publish", 3)])
async def test_workflow_complete_log_lists_success_and_post_id_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    records: list[logging.LogRecord],
    outcome: str | None,
    exit_code: int,
) -> None:
    """Each logged result is ``{"success", "post_id"}``; error text stays out of the log.

    The line also has the ``outcome`` of the run (PUB-054).
    """
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["app.py"])
    config = SimpleNamespace(
        openai=SimpleNamespace(),
        features=SimpleNamespace(analyze_caption_enabled=True, publish_enabled=True),
        content=SimpleNamespace(debug=False),
    )
    result = SimpleNamespace(
        success=False,
        image_name="image.jpg",
        archived=False,
        correlation_id="corr-1",
        outcome=outcome,
        publish_results={
            "telegram": PublishResult(success=False, platform="telegram", error=f"RuntimeError: {MARKER}"),
            "email": PublishResult(success=True, platform="email", post_id="42"),
        },
    )
    orchestrator = MagicMock()
    orchestrator.execute = AsyncMock(return_value=result)
    ai_service = MagicMock()
    ai_service.aclose = AsyncMock()
    monkeypatch.setattr("publisher_v2.app.load_application_config", lambda *_a: config)
    monkeypatch.setattr("publisher_v2.app.create_storage", lambda _cfg, **_kw: MagicMock())
    monkeypatch.setattr("publisher_v2.app.VisionAnalyzerOpenAI", lambda _cfg: MagicMock())
    monkeypatch.setattr("publisher_v2.app.CaptionGeneratorOpenAI", lambda _cfg: MagicMock())
    monkeypatch.setattr("publisher_v2.app.AIService", lambda *_a, **_kw: ai_service)
    monkeypatch.setattr("publisher_v2.app.build_publishers", lambda _cfg: [])
    monkeypatch.setattr("publisher_v2.app.WorkflowOrchestrator", lambda *_a, **_kw: orchestrator)

    assert await main_async() == exit_code

    complete = [_payload(r) for r in records if _payload(r).get("message") == "workflow_complete"]
    assert len(complete) == 1
    assert "outcome" in complete[0]
    assert complete[0]["outcome"] == outcome
    assert complete[0]["results"] == {
        "telegram": {"success": False, "post_id": None},
        "email": {"success": True, "post_id": "42"},
    }
    for record in records:
        assert MARKER not in record.getMessage()
    captured = capsys.readouterr()
    assert MARKER not in captured.err
    assert MARKER not in captured.out
