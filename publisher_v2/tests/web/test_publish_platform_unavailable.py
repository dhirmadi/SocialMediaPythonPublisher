"""Publishing when a platform cannot be prepared (orchestrated web path).

An enabled platform whose credential cannot be resolved still takes part in the publish: it
reports a failed result with a fixed reason, keeps the image out of the archive, stays enabled
in config and is prepared again on the next publish.

Fakes sit only at external boundaries: the orchestrator credential source (scripted per
credential ref), storage (``BaseDummyStorage``), ``telegram.Bot`` and ``smtplib.SMTP`` (the shared
web fakes). The publish store is the real store on in-memory SQLite.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest
from caption_pipeline_fakes import BaseDummyStorage, make_app_config
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.schema import EmailConfig, TelegramConfig
from publisher_v2.config.source import RuntimeConfig
from publisher_v2.core.exceptions import (
    AlreadyPublishedError,
    CredentialResolutionError,
    OrchestratorUnavailableError,
    TenantNotFoundError,
)
from publisher_v2.core.models import CaptionSpec
from publisher_v2.db.models import Base
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.web.models import PublishResponse
from publisher_v2.web.service import WebImageService

from .conftest import FETLIFE_RECIPIENT, _FakeBot, _FakeSMTP

SMTP_REF = "ref-smtp"
TELEGRAM_REF = "ref-telegram"
CAPTION = "A caption."
UNAVAILABLE = "credential unavailable"
NOT_CONFIGURED = "credential not configured"
BOTH = {"telegram", "email"}


# --- builders -----------------------------------------------------------------------------------


def _value(tag: str) -> str:
    """A credential value built at runtime."""
    return "value-" + tag


def _smtp_payload(password: Any) -> dict[str, Any]:
    return {"provider": "smtp", "version": "1", "password": password}


def _telegram_payload(bot_token: Any) -> dict[str, Any]:
    return {"provider": "telegram", "version": "1", "bot_token": bot_token}


def _smtp_ok() -> dict[str, Any]:
    return _smtp_payload(_value("mail"))


def _telegram_ok() -> dict[str, Any]:
    return _telegram_payload(_value("bot"))


def _jpeg(shade: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (shade % 256, 40, 90)).save(buf, format="JPEG")
    return buf.getvalue()


class _FolderStorage(BaseDummyStorage):
    """Storage double: distinct bytes per filename; a download can be held until released."""

    def __init__(self, images: list[str], shade: int = 0) -> None:
        super().__init__(images=list(images))
        self._bytes = {name: _jpeg(shade + 20 * i) for i, name in enumerate(images)}
        self.reached = {name: asyncio.Event() for name in images}
        self.hold: dict[str, asyncio.Event] = {}

    async def download_image(self, folder: str, filename: str) -> bytes:
        self.reached[filename].set()
        gate = self.hold.get(filename)
        if gate is not None:
            await gate.wait()
        return self._bytes[filename]


ScriptItem = Any  # payload dict, exception instance, or a zero-arg coroutine function returning either


class _ScriptedCredentialSource:
    """Config source double: answers each credential ref from its own script and counts calls per ref.

    Each call to a ref consumes the next script entry; the last entry repeats once the script runs out.
    """

    def __init__(self, scripts: dict[str, list[ScriptItem]]) -> None:
        self._scripts = {ref: list(items) for ref, items in scripts.items()}
        self.calls: Counter[str] = Counter()

    async def get_credentials(self, host: str, ref: str, tenant: str | None = None) -> dict[str, Any]:
        self.calls[ref] += 1
        script = self._scripts[ref]
        item = script[min(self.calls[ref], len(script)) - 1]
        if callable(item):
            item = await item()
        if isinstance(item, BaseException):
            raise item
        return item


def _runtime(
    *,
    refs: dict[str, str] | None = None,
    telegram: bool = True,
    email: bool = True,
    debug: bool = False,
    publish_enabled: bool = True,
) -> RuntimeConfig:
    cfg = make_app_config(
        openai={"api_key": None},
        features={"analyze_caption_enabled": False, "publish_enabled": publish_enabled},
        platforms={"telegram_enabled": telegram, "email_enabled": email},
        telegram=TelegramConfig(channel_id="@chan") if telegram else None,
        email=(
            EmailConfig(
                sender="sender@example.test",
                recipient=FETLIFE_RECIPIENT,
                smtp_server="smtp.example.test",
                confirmation_to_sender=False,
            )
            if email
            else None
        ),
        content={"archive": True, "debug": debug},
    )
    return RuntimeConfig(
        host="a.example.test",
        tenant="a",
        config=cfg,
        credentials_refs=refs if refs is not None else {"telegram": TELEGRAM_REF, "smtp": SMTP_REF},
    )


def _service(
    source: _ScriptedCredentialSource,
    runtime: RuntimeConfig,
    storage: _FolderStorage,
    store: PublishStore | None,
) -> WebImageService:
    with patch("publisher_v2.web.service.create_storage") as fake_storage:
        fake_storage.return_value = storage
        service = WebImageService(runtime=runtime, config_source=source)  # type: ignore[arg-type]
    service.storage = storage  # type: ignore[assignment]
    service._publish_store = store
    return service


async def _publish(service: WebImageService, filename: str = "a.jpg", **kwargs: Any) -> PublishResponse:
    if "caption_overrides" not in kwargs:
        kwargs["caption_override"] = CAPTION
    return await service.publish_image(filename, **kwargs)


def _failed(reason: str, *, retryable: bool = True) -> dict[str, Any]:
    """The whole result of a platform that was certainly not sent; PUB-110 added ``status`` and ``retryable``."""
    return {"success": False, "post_id": None, "error": reason, "status": "failed", "retryable": retryable}


# --- fixtures -------------------------------------------------------------------------------------


@pytest.fixture
def sends() -> Iterator[None]:
    """Route Telegram and SMTP to the shared recording fakes, with empty send logs."""
    _FakeBot.sent = []
    _FakeSMTP.subjects = []
    with (
        patch("publisher_v2.services.publishers.telegram.telegram.Bot", _FakeBot),
        patch("publisher_v2.services.publishers.email.smtplib.SMTP", _FakeSMTP),
    ):
        yield
    _FakeBot.sent = []
    _FakeSMTP.subjects = []


@pytest.fixture
async def publish_store() -> AsyncIterator[PublishStore]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield PublishStore(async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession))
    await engine.dispose()


# --- AC1 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [OrchestratorUnavailableError, CredentialResolutionError])
async def test_smtp_failure_reports_failed_and_does_not_archive(
    failure: type[Exception], sends: None, publish_store: PublishStore
) -> None:
    """Email that cannot be prepared reports a failed result; Telegram still goes out; no archive."""
    source = _ScriptedCredentialSource({TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [failure("upstream 503")]})
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(), storage, publish_store)

    response = await _publish(service)

    assert response.results.get("email") == _failed(UNAVAILABLE)
    assert response.results["telegram"]["success"] is True
    assert len(_FakeBot.sent) == 1
    assert _FakeSMTP.subjects == []
    assert response.archived is False
    assert storage.archives == 0
    assert service.config.platforms.email_enabled is True


# --- AC2 ------------------------------------------------------------------------------------------


async def test_retry_sends_only_the_failed_platform(sends: None, publish_store: PublishStore) -> None:
    """Once the credential resolves, the next publish sends only email and then archives."""
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [OrchestratorUnavailableError("upstream 503"), _smtp_ok()]}
    )
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(), storage, publish_store)

    first = await _publish(service)
    assert first.results.get("email") == _failed(UNAVAILABLE)
    assert first.archived is False
    assert len(_FakeBot.sent) == 1

    second = await _publish(service)

    assert len(_FakeBot.sent) == 1, "Telegram was already published and must not be sent again"
    assert len(_FakeSMTP.subjects) == 1
    assert second.results["email"]["success"] is True
    assert second.any_success is True
    assert second.archived is True
    assert storage.archives == 1


# --- AC3 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [OrchestratorUnavailableError, CredentialResolutionError])
async def test_telegram_failure_mirrors_smtp(
    failure: type[Exception], sends: None, publish_store: PublishStore
) -> None:
    """Telegram that cannot be prepared fails, email goes out, and the retry sends only Telegram."""
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [failure("upstream 503"), _telegram_ok()], SMTP_REF: [_smtp_ok()]}
    )
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(), storage, publish_store)

    first = await _publish(service)

    assert first.results.get("telegram") == _failed(UNAVAILABLE)
    assert first.results["email"]["success"] is True
    assert _FakeBot.sent == []
    assert len(_FakeSMTP.subjects) == 1
    assert first.archived is False
    assert storage.archives == 0
    assert service.config.platforms.telegram_enabled is True

    second = await _publish(service)

    assert len(_FakeBot.sent) == 1
    assert len(_FakeSMTP.subjects) == 1, "email was already published and must not be sent again"
    assert second.results["telegram"]["success"] is True
    assert second.archived is True
    assert storage.archives == 1


# --- AC4 ------------------------------------------------------------------------------------------


def _decode_failure() -> json.JSONDecodeError:
    return json.JSONDecodeError("Expecting value", "<body>", 0)


@pytest.mark.parametrize(
    ("platform", "item"),
    [
        pytest.param("email", {"provider": "smtp", "version": "1"}, id="email-missing-field"),
        pytest.param("email", {"provider": "telegram", "version": "1"}, id="email-wrong-provider"),
        pytest.param("email", TypeError("bad payload type"), id="email-type-error"),
        pytest.param("email", _decode_failure(), id="email-json-decode"),
        pytest.param("email", TenantNotFoundError("no tenant"), id="email-tenant-not-found"),
        pytest.param("email", _smtp_payload(""), id="email-empty-password"),
        pytest.param("telegram", {"provider": "telegram", "version": "1"}, id="telegram-missing-field"),
        pytest.param("telegram", TypeError("bad payload type"), id="telegram-type-error"),
        pytest.param("telegram", _decode_failure(), id="telegram-json-decode"),
        pytest.param("telegram", TenantNotFoundError("no tenant"), id="telegram-tenant-not-found"),
        pytest.param("telegram", _telegram_payload(""), id="telegram-empty-bot-token"),
    ],
)
async def test_invalid_payload_reports_failed(
    platform: str, item: ScriptItem, sends: None, publish_store: PublishStore
) -> None:
    """A credential payload that cannot be used reports the platform as failed, as a resolution error does."""
    scripts = {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [_smtp_ok()]}
    scripts[SMTP_REF if platform == "email" else TELEGRAM_REF] = [item]
    other = "telegram" if platform == "email" else "email"
    storage = _FolderStorage(["a.jpg"])
    service = _service(_ScriptedCredentialSource(scripts), _runtime(), storage, publish_store)

    response = await _publish(service)

    assert response.results.get(platform) == _failed(UNAVAILABLE)
    assert response.results[other]["success"] is True
    assert response.archived is False
    assert storage.archives == 0
    assert getattr(service.config.platforms, f"{platform}_enabled") is True


# --- AC5 ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["telegram", "email"])
async def test_missing_ref_reports_not_configured(platform: str, sends: None, publish_store: PublishStore) -> None:
    """An enabled platform with no credential ref reports 'credential not configured' and blocks the archive."""
    other = "email" if platform == "telegram" else "telegram"
    refs = {"telegram": TELEGRAM_REF} if platform == "email" else {"smtp": SMTP_REF}
    source = _ScriptedCredentialSource({TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [_smtp_ok()]})
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(refs=refs), storage, publish_store)

    response = await _publish(service)

    assert response.results.get(platform) == _failed(NOT_CONFIGURED)
    assert response.results[other]["success"] is True
    sent = {"telegram": _FakeBot.sent, "email": _FakeSMTP.subjects}
    assert sent[platform] == []
    assert len(sent[other]) == 1
    assert response.archived is False
    assert storage.archives == 0
    assert getattr(service.config.platforms, f"{platform}_enabled") is True


# --- AC6 ------------------------------------------------------------------------------------------


async def test_all_unavailable_sends_nothing(sends: None, publish_store: PublishStore) -> None:
    """With every enabled platform unprepared, nothing is sent and each platform reports its reason."""
    source = _ScriptedCredentialSource({SMTP_REF: [CredentialResolutionError("upstream 503")]})
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(refs={"smtp": SMTP_REF}), storage, publish_store)

    response = await _publish(service)

    assert _FakeBot.sent == []
    assert _FakeSMTP.subjects == []
    assert response.archived is False
    assert storage.archives == 0
    assert response.any_success is False
    assert response.results == {"telegram": _failed(NOT_CONFIGURED), "email": _failed(UNAVAILABLE)}


# --- AC7 ------------------------------------------------------------------------------------------


def _gated_failure(entered: asyncio.Event, release: asyncio.Event) -> Callable[[], Awaitable[Exception]]:
    async def _item() -> Exception:
        entered.set()
        await release.wait()
        return OrchestratorUnavailableError("upstream 503")

    return _item


async def test_resolution_retried_each_publish(sends: None, publish_store: PublishStore) -> None:
    """A failed resolution is attempted again on the next publish, and overlapping publishes keep every platform."""
    # A later publish asks the credential source again for the ref that failed.
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [OrchestratorUnavailableError("upstream 503")]}
    )
    service = _service(source, _runtime(), _FolderStorage(["a.jpg", "b.jpg"]), publish_store)
    await _publish(service, "a.jpg")
    assert source.calls[SMTP_REF] == 1
    await _publish(service, "b.jpg")
    assert source.calls[SMTP_REF] == 2, "the failed credential must be resolved again on the next publish"

    # Order 1: run A's failing resolution completes after run B has prepared its publishers
    # and before B selects them.
    entered, release = asyncio.Event(), asyncio.Event()
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [_gated_failure(entered, release), _smtp_ok()]}
    )
    storage = _FolderStorage(["c.jpg", "d.jpg"], shade=100)
    storage.hold["d.jpg"] = asyncio.Event()
    service = _service(source, _runtime(), storage, publish_store)

    run_a = asyncio.create_task(_publish(service, "c.jpg"))
    await asyncio.wait_for(entered.wait(), timeout=5)
    run_b = asyncio.create_task(_publish(service, "d.jpg"))
    await asyncio.wait_for(storage.reached["d.jpg"].wait(), timeout=5)
    release.set()
    response_a = await asyncio.wait_for(run_a, timeout=5)
    storage.hold["d.jpg"].set()
    response_b = await asyncio.wait_for(run_b, timeout=5)

    assert set(response_a.results) == BOTH
    assert set(response_b.results) == BOTH

    # Order 2: run B prepares its publishers after run A's resolution failed and before A selects them.
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [OrchestratorUnavailableError("upstream 503"), _smtp_ok()]}
    )
    storage = _FolderStorage(["e.jpg", "f.jpg"], shade=200)
    storage.hold["e.jpg"] = asyncio.Event()
    service = _service(source, _runtime(), storage, publish_store)

    run_a = asyncio.create_task(_publish(service, "e.jpg"))
    await asyncio.wait_for(storage.reached["e.jpg"].wait(), timeout=5)
    response_b = await asyncio.wait_for(_publish(service, "f.jpg"), timeout=5)
    storage.hold["e.jpg"].set()
    response_a = await asyncio.wait_for(run_a, timeout=5)

    assert source.calls[SMTP_REF] == 2
    assert set(response_a.results) == BOTH
    assert set(response_b.results) == BOTH


# --- AC8 ------------------------------------------------------------------------------------------


async def test_platform_flags_survive_failure(sends: None, publish_store: PublishStore) -> None:
    """After a failed resolution the platform is still listed as enabled and still needs a caption."""
    from publisher_v2.web.app import api_get_publishers_config

    source = _ScriptedCredentialSource({TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [CredentialResolutionError("x")]})
    storage = _FolderStorage(["a.jpg", "b.jpg"])
    service = _service(source, _runtime(), storage, publish_store)

    await _publish(service, "a.jpg")

    assert await api_get_publishers_config(service=service) == {"telegram": True, "email": True}
    assert set(CaptionSpec.for_platforms(service.config)) == BOTH
    # Per-platform captions must still cover email: no coverage refusal.
    response = await _publish(service, "b.jpg", caption_overrides={"telegram": "Tg text.", "email": "Mail text."})
    assert set(response.results) == BOTH


# --- AC14 -----------------------------------------------------------------------------------------


async def test_standalone_skips_unready_platform_without_result(sends: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """In standalone mode an enabled platform that is not ready is skipped as before: no result, no stand-in."""
    from publisher_v2.services.publishers.unavailable import UnavailablePublisher

    cfg = make_app_config(
        features={"analyze_caption_enabled": False, "publish_enabled": True},
        platforms={"telegram_enabled": True, "email_enabled": True},
        telegram=TelegramConfig(bot_token=_value("bot"), channel_id="@chan"),
        email=EmailConfig(sender="", recipient=FETLIFE_RECIPIENT, password=_value("mail")),
        content={"archive": True},
    )
    monkeypatch.setattr("publisher_v2.web.service.load_application_config", lambda config_path, env_path: cfg)
    storage = _FolderStorage(["a.jpg"])
    with patch("publisher_v2.web.service.create_storage") as fake_storage:
        fake_storage.return_value = storage
        service = WebImageService()
    service.storage = storage  # type: ignore[assignment]

    response = await _publish(service)

    assert "email" not in response.results
    assert response.results["telegram"]["success"] is True
    assert service.config.platforms.email_enabled is True
    assert not any(isinstance(p, UnavailablePublisher) for p in service.publishers)
    assert _FakeSMTP.subjects == []
    assert len(_FakeBot.sent) == 1


# --- AC9 ------------------------------------------------------------------------------------------


async def test_publish_disabled_resolves_nothing(sends: None, publish_store: PublishStore) -> None:
    """With publishing switched off, publish is refused before any credential is looked up."""
    source = _ScriptedCredentialSource({TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [_smtp_ok()]})
    service = _service(source, _runtime(publish_enabled=False), _FolderStorage(["a.jpg"]), publish_store)

    with pytest.raises(PermissionError):
        await _publish(service)

    assert sum(source.calls.values()) == 0
    assert _FakeBot.sent == []
    assert _FakeSMTP.subjects == []


# --- AC10 -----------------------------------------------------------------------------------------


def _marker() -> str:
    # Built at runtime so the source holds no credential-shaped literal.
    return "v1" + "ZQX" + "marker" + "7"


_MARKER = _marker()


@pytest.mark.parametrize(
    ("platform", "item"),
    [
        pytest.param("email", OrchestratorUnavailableError(f"upstream {_MARKER}"), id="email-unavailable"),
        pytest.param("email", CredentialResolutionError(f"resolve {_MARKER}"), id="email-resolution"),
        pytest.param("email", TenantNotFoundError(f"tenant {_MARKER}"), id="email-tenant"),
        pytest.param("email", TypeError(f"type {_MARKER}"), id="email-type"),
        pytest.param("email", json.JSONDecodeError(f"decode {_MARKER}", _MARKER, 0), id="email-decode"),
        pytest.param("email", {"provider": "smtp", "version": 1, "password": _MARKER}, id="email-schema-invalid"),
        pytest.param(
            "telegram", {"provider": "telegram", "version": 1, "bot_token": _MARKER}, id="telegram-schema-invalid"
        ),
        pytest.param("telegram", CredentialResolutionError(f"resolve {_MARKER}"), id="telegram-resolution"),
    ],
)
async def test_no_payload_or_exception_text_logged(
    platform: str,
    item: ScriptItem,
    sends: None,
    publish_store: PublishStore,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed preparation reports only the fixed reason; no log line or response carries payload or error text."""
    caplog.set_level(logging.DEBUG)
    scripts = {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [_smtp_ok()]}
    scripts[SMTP_REF if platform == "email" else TELEGRAM_REF] = [item]
    service = _service(_ScriptedCredentialSource(scripts), _runtime(), _FolderStorage(["a.jpg"]), publish_store)

    response = await _publish(service)

    assert response.results.get(platform) == _failed(UNAVAILABLE)
    assert caplog.records, "the publish must have logged through the captured handlers"
    assert _MARKER not in caplog.text
    for record in caplog.records:
        assert _MARKER not in record.getMessage()
        assert _MARKER not in repr(record.__dict__)
    assert _MARKER not in response.model_dump_json()


# --- AC12 -----------------------------------------------------------------------------------------


async def test_debug_does_not_report_unavailable_as_sent(sends: None) -> None:
    """In content.debug mode an unprepared platform is still a failed result, and nothing is sent."""
    source = _ScriptedCredentialSource({SMTP_REF: [OrchestratorUnavailableError("upstream 503")]})
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(refs={"smtp": SMTP_REF}, telegram=False, debug=True), storage, None)

    response = await _publish(service)

    assert response.results.get("email") == _failed(UNAVAILABLE)
    assert response.any_success is False
    assert _FakeBot.sent == []
    assert _FakeSMTP.subjects == []
    assert response.archived is False


# --- AC13 -----------------------------------------------------------------------------------------


async def test_no_store_partial_refuses_repost(sends: None) -> None:
    """Without a publish store a partial publish leaves the image in place and refuses a repost."""
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [OrchestratorUnavailableError("upstream 503")]}
    )
    storage = _FolderStorage(["a.jpg"])
    service = _service(source, _runtime(), storage, None)

    first = await _publish(service)

    # PUB-110 AC7: Telegram has the post, and without a store that blocks the whole image.
    assert first.results.get("email") == _failed(UNAVAILABLE, retryable=False)
    assert first.archived is False
    assert storage.archives == 0
    assert "a.jpg" in await storage.list_images("/Photos")
    assert len(_FakeBot.sent) == 1

    with pytest.raises(AlreadyPublishedError):
        await _publish(service)
    assert len(_FakeBot.sent) == 1
    assert _FakeSMTP.subjects == []

    # Every platform unavailable: nothing went out, so a second publish is not refused.
    source = _ScriptedCredentialSource(
        {
            TELEGRAM_REF: [CredentialResolutionError("upstream 503")],
            SMTP_REF: [OrchestratorUnavailableError("upstream 503")],
        }
    )
    storage = _FolderStorage(["b.jpg"], shade=150)
    service = _service(source, _runtime(), storage, None)

    first = await _publish(service, "b.jpg")
    second = await _publish(service, "b.jpg")

    assert first.any_success is False
    assert second.results == {"telegram": _failed(UNAVAILABLE), "email": _failed(UNAVAILABLE)}
    assert len(_FakeBot.sent) == 1
    assert _FakeSMTP.subjects == []
