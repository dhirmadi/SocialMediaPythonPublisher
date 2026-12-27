"""PUB-110: a fault answers with the status of its type, says nothing of its message, and is logged once.

The mapping itself is checked with a stub service that raises each type on every image route. The rest
runs the real service, workflow and ``ManagedStorage``; only the S3, OpenAI, Telegram, mail and
orchestrator clients are fakes.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpx
import pytest
from admin_identity import ADMIN_EMAIL
from botocore.exceptions import ClientError, NoCredentialsError
from caption_pipeline_fakes import is_vision_call, make_app_config

from publisher_v2.config.schema import TelegramConfig
from publisher_v2.config.source import RuntimeConfig
from publisher_v2.core import exceptions
from publisher_v2.utils.captions import build_caption_sidecar
from publisher_v2.web.service import WebImageService

from .conftest import IMAGE_FOLDER, FakeS3, RealAppEnv
from .publish_harness import WAIT, LoopClock, Outbox, s3_key
from .test_publish_platform_unavailable import _ScriptedCredentialSource, _value
from .test_route_auth_matrix import _StubService

# In every raised message: the text that used to decide the status, and a word that may not leak.
MARKER = "ZQXSECRET"
MESSAGE = f"path/not_found: image not found {MARKER}"
IMAGE_URL = "/api/images/img.jpg"
IMAGE_ROUTES: dict[str, tuple[str, str, str]] = {
    # name -> (method, url, the service method behind it)
    "list": ("GET", "/api/images/list", "list_images"),
    "random": ("GET", "/api/images/random", "get_random_image"),
    "details": ("GET", IMAGE_URL, "get_image_details"),
    "thumbnail": ("GET", f"{IMAGE_URL}/thumbnail", "get_thumbnail_with_etag"),
    "analyze": ("POST", f"{IMAGE_URL}/analyze", "analyze_and_caption"),
    "publish": ("POST", f"{IMAGE_URL}/publish", "publish_image"),
    "keep": ("POST", f"{IMAGE_URL}/keep", "keep_image"),
}


@pytest.fixture
async def client(admin_env: None) -> AsyncIterator[httpx.AsyncClient]:
    """An admin's client that gets the 500 of an unhandled error instead of the error itself."""
    from publisher_v2.web.app import app
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
        headers={"X-Requested-With": "XMLHttpRequest"},
        cookies={ADMIN_COOKIE_NAME: mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL)},
    ) as http:
        yield http


@pytest.fixture
def start(real_app_env: Callable[..., RealAppEnv]) -> Callable[..., RealAppEnv]:
    """Start the real app; ``env`` adds variables."""

    def _start(**env: str) -> RealAppEnv:
        return real_app_env(
            text_caption="A caption.", captions={"telegram": "A caption."}, env={"FEATURE_KEEP_CURATE": "true", **env}
        )

    return _start


@pytest.fixture
def admin_env(start: Callable[..., RealAppEnv], monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment an admin cookie is signed and accepted in; no waiting between storage attempts."""
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)
    start()


@pytest.fixture
def serve() -> Iterator[Callable[[Any], None]]:
    """Answer the requests with a given service."""
    from publisher_v2.web.app import app
    from publisher_v2.web.dependencies import get_request_service

    def _serve(service: Any) -> None:
        app.dependency_overrides[get_request_service] = lambda: service

    yield _serve
    app.dependency_overrides.clear()


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    try:
        entry = json.loads(record.getMessage())
    except ValueError:
        return {}
    return entry if isinstance(entry, dict) else {}


def _assert_fault(response: httpx.Response, status: int, caplog: pytest.LogCaptureFixture) -> None:
    """The fixed answer of a 5xx, and its one ERROR line with the traceback and the same ID."""
    assert response.status_code == status, response.text
    correlation_id = response.headers.get("X-Correlation-ID")
    assert correlation_id, "the error went past the mapping and its log line"
    detail = response.json()["detail"]
    assert correlation_id in detail
    assert MARKER not in response.text and "not found" not in detail.lower()
    with_traceback = [r for r in caplog.records if r.levelno == logging.ERROR and r.exc_info]
    assert len(with_traceback) == 1, [r.getMessage() for r in with_traceback]
    assert _payload(with_traceback[0]).get("correlation_id") == correlation_id


# --- AC5: the type decides --------------------------------------------------------------------


def _make(name: str) -> Exception:
    if name == "VisionReplyError":
        error: Exception = exceptions.VisionReplyError(MESSAGE, category="refusal")
        return error
    kind = getattr(exceptions, name, None) or {
        "FileNotFoundError": FileNotFoundError,
        "RuntimeError": RuntimeError,
    }.get(name)
    assert kind is not None, f"core/exceptions.py has no {name} yet"
    raised: Exception = kind(MESSAGE)
    return raised


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("FileNotFoundError", 404),
        ("StorageNotFoundError", 404),
        ("AIUnavailableError", 503),
        ("AIServiceError", 502),
        ("VisionReplyError", 502),
        ("CaptionReplyError", 502),
        ("StorageError", 503),
        ("CredentialResolutionError", 503),
        ("InsufficientBalanceError", 503),
        ("OrchestratorUnavailableError", 503),
        ("ConfigurationError", 500),
        ("RuntimeError", 500),
    ],
)
async def test_pub110_status_follows_the_exception_type(
    client: httpx.AsyncClient,
    serve: Callable[[Any], None],
    caplog: pytest.LogCaptureFixture,
    name: str,
    status: int,
) -> None:
    """AC5: the same message, which says "not found", with every type and on every image route."""
    error = _make(name)

    for route, (method, url, service_method) in IMAGE_ROUTES.items():
        stub = _StubService(storage=None)
        getattr(stub, service_method).side_effect = error
        serve(stub)
        caplog.clear()

        response = await client.request(method, url)

        assert response.status_code == status, f"{route}: {response.status_code} {response.text}"
        if status == 404:
            assert response.json()["detail"] == "Image not found", route
            assert not [r for r in caplog.records if r.levelno >= logging.ERROR], route
        else:
            _assert_fault(response, status, caplog)


def test_pub110_new_exception_types_keep_their_parents() -> None:
    """Handoff, Interfaces: handlers of the parent classes keep working."""
    parents = {
        "StorageNotFoundError": "StorageError",
        "AIUnavailableError": "AIServiceError",
        "PlatformSelectionError": "PublishingError",
        "FinishOnlyError": "PublishingError",
        "DeliveryChoiceError": "PublishingError",
    }
    missing = [name for name in parents if not hasattr(exceptions, name)]
    assert missing == []
    for name, parent in parents.items():
        assert issubclass(getattr(exceptions, name), getattr(exceptions, parent)), name


MISSING_CODES = ("NoSuchKey", "404", "NotFound")


def _s3_error(code: str) -> ClientError:
    """An S3 error whose text says the opposite of its code: only the code may count."""
    message = f"access denied {MARKER}" if code in MISSING_CODES else MESSAGE
    return ClientError({"Error": {"Code": code, "Message": message}}, "Operation")


@pytest.mark.parametrize("code", [*MISSING_CODES, "AccessDenied", "NoSuchBucket", "InternalError"])
@pytest.mark.parametrize("route", ["thumbnail", "analyze", "publish"])
async def test_pub110_missing_object_and_storage_fault_are_told_apart(
    client: httpx.AsyncClient, start: Callable[..., RealAppEnv], caplog: pytest.LogCaptureFixture, route: str, code: str
) -> None:
    """AC5: the image is in the listing, but reading it fails: only "no such object" is a 404."""
    env = start()

    def _refuse(_operation: str, key: str) -> None:
        if key == s3_key("img.jpg"):
            raise _s3_error(code)

    env.s3.before = _refuse
    method, url, _service_method = IMAGE_ROUTES[route]

    response = await client.request(method, url)

    if code in MISSING_CODES:
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "Image not found"
    else:
        _assert_fault(response, 503, caplog)
    assert env.sent == []


async def test_pub110_storage_fault_on_details_and_list_is_503(
    client: httpx.AsyncClient,
    start: Callable[..., RealAppEnv],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC5: opening an image no longer reports a storage fault as 404, and the listing uses the same mapping."""
    env = start()
    assert (await client.get(IMAGE_URL)).status_code == 200

    def _cannot_sign(*_args: Any, **_kwargs: Any) -> str:
        raise NoCredentialsError()

    with monkeypatch.context() as patch:
        patch.setattr(env.s3, "generate_presigned_url", _cannot_sign)
        _assert_fault(await client.get(IMAGE_URL), 503, caplog)

    caplog.clear()
    env.s3.faults[("get_object", s3_key("img.txt"))] = _s3_error("AccessDenied")
    _assert_fault(await client.get(IMAGE_URL), 503, caplog)

    caplog.clear()
    env = start()  # nothing cached
    env.s3.faults[("list_objects_v2", s3_key(""))] = _s3_error("AccessDenied")
    _assert_fault(await client.get("/api/images/list"), 503, caplog)


async def test_pub110_storage_raises_its_own_type_for_a_missing_object(start: Callable[..., RealAppEnv]) -> None:
    """Implementation Notes: the storage call helper raises it, so a caller need not read the message."""
    from publisher_v2.web.dependencies import get_service

    start()
    storage = get_service().storage

    with pytest.raises(exceptions.StorageError) as raised:
        await storage.download_image(IMAGE_FOLDER, "gone.jpg")

    assert type(raised.value).__name__ == "StorageNotFoundError"
    assert await storage.download_sidecar_if_exists(IMAGE_FOLDER, "img.jpg") is None, "still not an error"


@pytest.mark.parametrize("route", ["analyze", "publish"])
async def test_pub110_ai_time_limit_is_503(
    client: httpx.AsyncClient, start: Callable[..., RealAppEnv], caplog: pytest.LogCaptureFixture, route: str
) -> None:
    """AC5: the AI stage ran into its own time limit, in the service (analyze) and in the workflow (publish)."""
    env = start(AI_STAGE_TIMEOUT_SECONDS="0.1")

    async def _hang(**_kwargs: Any) -> Any:
        await asyncio.wait_for(asyncio.Event().wait(), WAIT)

    env.openai.create = _hang  # type: ignore[method-assign]
    method, url, _service_method = IMAGE_ROUTES[route]

    _assert_fault(await client.request(method, url), 503, caplog)
    assert env.sent == []


async def test_pub110_fallback_caption_time_limit_is_503(
    client: httpx.AsyncClient,
    start: Callable[..., RealAppEnv],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC5: vision answers, the captions run into the time limit, and so does the caption-only fallback."""
    env = start()
    clock = LoopClock(monkeypatch)
    real_create = env.openai.create
    hanging: list[str] = []

    async def _captions_hang(**kwargs: Any) -> Any:
        if is_vision_call(kwargs):
            return await real_create(**kwargs)
        hanging.append("caption")
        clock.ahead += 3600  # far past the time limit, without waiting for it
        return await asyncio.Event().wait()

    env.openai.create = _captions_hang  # type: ignore[method-assign]

    _assert_fault(await client.post(f"{IMAGE_URL}/analyze"), 503, caplog)
    assert len(env.openai.vision_calls) == 1
    assert len(hanging) == 2, "the captions, then the fallback"
    assert set(env.files) == {f"{IMAGE_FOLDER}/img.jpg"}, "nothing was written"


# --- AC4: no AI service -----------------------------------------------------------------------

OPENAI_REF = "ref-openai"
SOCIAL = {"telegram": "A stored caption."}


def _orchestrated(source: _ScriptedCredentialSource | None, *, analyze: bool = True) -> WebImageService:
    """The service of a tenant whose OpenAI key comes from the orchestrator; ``None``: no credential ref."""
    config = make_app_config(
        openai={"api_key": None},
        features={"analyze_caption_enabled": analyze, "publish_enabled": True},
        platforms={"telegram_enabled": True},
        telegram=TelegramConfig(bot_token=_value("bot"), channel_id="@chan"),
        content={"archive": True},
    )
    runtime = RuntimeConfig(
        host="testserver", tenant="a", config=config, credentials_refs={"openai": OPENAI_REF} if source else {}
    )
    return WebImageService(runtime=runtime, config_source=source or _ScriptedCredentialSource({}))  # type: ignore[arg-type]


def _put_sidecar(s3: FakeS3, sd_prompt: str) -> None:
    text = build_caption_sidecar(sd_prompt, {"caption": SOCIAL["telegram"], "caption_generated": SOCIAL})
    s3.add(s3_key("img.txt"), text.encode())


UNAVAILABLE_AI: dict[str, Callable[[], _ScriptedCredentialSource | None]] = {
    "no-credential-ref": lambda: None,
    "not-resolved": lambda: _ScriptedCredentialSource(
        {OPENAI_REF: [exceptions.CredentialResolutionError(f"upstream {MARKER}")]}
    ),
    "orchestrator-down": lambda: _ScriptedCredentialSource(
        {OPENAI_REF: [exceptions.OrchestratorUnavailableError(f"upstream {MARKER}")]}
    ),
    "no-key-in-it": lambda: _ScriptedCredentialSource({OPENAI_REF: [{"provider": "openai", "version": "1"}]}),
}


@pytest.mark.parametrize("cause", UNAVAILABLE_AI)
async def test_pub110_analyze_without_ai_service_is_503(
    client: httpx.AsyncClient,
    start: Callable[..., RealAppEnv],
    serve: Callable[[Any], None],
    caplog: pytest.LogCaptureFixture,
    cause: str,
) -> None:
    """AC4: no made-up empty analysis; what is stored is still served, also without an SD prompt."""
    env = start()
    source = UNAVAILABLE_AI[cause]()
    serve(_orchestrated(source))
    analyze = f"{IMAGE_URL}/analyze"

    _assert_fault(await client.post(analyze), 503, caplog)
    caplog.clear()
    _assert_fault(await client.post(analyze), 503, caplog)  # now within the back-off
    if source is not None:
        assert source.calls[OPENAI_REF] == 1, "the back-off still holds"
    assert set(env.files) == {f"{IMAGE_FOLDER}/img.jpg"}, "nothing was written"

    for sd_prompt in ("a stored prompt", ""):
        _put_sidecar(env.s3, sd_prompt)
        served = await client.post(analyze)
        assert served.status_code == 200, served.text
        assert (served.json()["caption"], served.json()["platform_captions"]) == (SOCIAL["telegram"], SOCIAL)

    stored = dict(env.files)
    caplog.clear()
    _assert_fault(await client.post(analyze, params={"force_refresh": "true"}), 503, caplog)
    assert dict(env.files) == stored
    assert env.openai.calls == []


async def test_pub110_analyze_switched_off_keeps_its_answer(
    client: httpx.AsyncClient, start: Callable[..., RealAppEnv], serve: Callable[[Any], None]
) -> None:
    """AC4: with the feature off the empty 200 stays, and a stored caption is served without an SD prompt too."""
    env = start()
    serve(_orchestrated(None, analyze=False))

    empty = await client.post(f"{IMAGE_URL}/analyze")

    assert empty.status_code == 200, empty.text
    assert (empty.json()["caption"], empty.json()["platform_captions"]) == ("", None)

    _put_sidecar(env.s3, "")
    stored = await client.post(f"{IMAGE_URL}/analyze")

    assert stored.status_code == 200, stored.text
    assert (stored.json()["caption"], stored.json()["platform_captions"]) == (SOCIAL["telegram"], SOCIAL)


async def test_pub110_publish_that_needs_the_missing_ai_service_is_503(
    client: httpx.AsyncClient,
    start: Callable[..., RealAppEnv],
    serve: Callable[[Any], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC5: the stand-in AI service raises the "unavailable" type, also in the middle of a publish."""
    start()
    outbox = Outbox(monkeypatch)
    serve(_orchestrated(None))

    _assert_fault(await client.post(f"{IMAGE_URL}/publish"), 503, caplog)
    assert outbox.sent == {}
