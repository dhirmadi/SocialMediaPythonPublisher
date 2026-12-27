"""PUB-110: the publish response says what was sent, and a request never sends more than it says.

Everything goes through the real app over HTTP (``publish_harness.py``). The assertions look at the
answer, at how often each platform was really sent, and at the rows in the publish store.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from caption_pipeline_fakes import png_bytes

from publisher_v2.core.exceptions import OrchestratorUnavailableError, PublishingError

from .conftest import FETLIFE_PUBLISHER, IMAGE_FOLDER, TELEGRAM_PUBLISHER, RealAppEnv, _jpeg, _UploadHarness
from .publish_harness import (
    CAPTIONS,
    IMAGE,
    LEASE_TTL,
    UNCONFIRMED_ERROR,
    WAIT,
    Outbox,
    PublishApp,
    record_db,
    s3_key,
    send_started,
    statuses_of,
)
from .test_publish_platform_unavailable import (
    SMTP_REF,
    TELEGRAM_REF,
    _FolderStorage,
    _runtime,
    _ScriptedCredentialSource,
    _service,
    _telegram_ok,
)

OTHER = "other.png"
FEATURES = {
    "FEATURE_LIBRARY": "true",
    "FEATURE_DELETE": "true",
    "FEATURE_KEEP_CURATE": "true",
    "FEATURE_REMOVE_CURATE": "true",
}
Start = Callable[..., Awaitable[PublishApp]]
#: The answer to every refused ``finish_only``: it holds for each cause, so it names none.
CANNOT_FINISH = "Nothing was sent: this image cannot be finished now"
DEBUG_SETTINGS = {"CONTENT_SETTINGS": json.dumps({"hashtag_string": "", "archive": True, "debug": True})}


@pytest.fixture
async def start(
    real_app_env: Callable[..., RealAppEnv],
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[Start]:
    """Start the app: ``start(database=..., publishers=[...], env={...})``. The folder holds two images."""
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)
    async with AsyncExitStack() as stack:

        async def _start(
            *,
            database: bool = True,
            publishers: tuple[dict[str, str], ...] = (TELEGRAM_PUBLISHER, FETLIFE_PUBLISHER),
            env: dict[str, str] | None = None,
        ) -> PublishApp:
            db = await stack.enter_async_context(record_db(tmp_path)) if database else None
            paths = {"root": IMAGE_FOLDER, "archive": "archive", "keep": "keep", "remove": "reject"}
            values = {**FEATURES, "STORAGE_PATHS": json.dumps(paths), **(env or {})}
            app_env = real_app_env(publishers=publishers, captions=CAPTIONS, text_caption="One line.", env=values)
            if db is not None:
                factory = db.factory
                monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: factory)
            app_env.s3.add(s3_key(OTHER), png_bytes(16, 16, (10, 200, 30)))
            return PublishApp(app_env, admin_asgi_client(), Outbox(monkeypatch), db)

        yield _start


# --- AC1: partial is partial ------------------------------------------------------------------


async def test_pub110_partial_publish_is_reported_as_partial(start: Start) -> None:
    """AC1: one platform has the post, the other certainly not; the next publish sends only that one."""
    app = await start()
    app.outbox.script["email"] = ["failed"]

    first = await app.publish()

    assert (first["any_success"], first.get("partial"), first["archived"]) == (True, True, False)
    assert first["error"] is None
    assert first["results"]["telegram"] == {
        "success": True,
        "post_id": "1",
        "error": None,
        "status": "published",
        "retryable": False,
    }
    email = first["results"]["email"]
    assert set(email) == {"success", "post_id", "error", "status", "retryable"}
    assert (email["success"], email["post_id"], email["status"], email["retryable"]) == (False, None, "failed", True)
    assert email["error"]
    assert app.outbox.sent == {"telegram": 1, "email": 1}

    second = await app.publish()

    assert app.outbox.sent == {"telegram": 1, "email": 2}
    assert statuses_of(second) == {"telegram": ("already_published", False), "email": ("published", False)}
    assert (second["any_success"], second["partial"], second["archived"]) == (True, False, True)


async def test_pub110_nothing_sent_is_not_partial(start: Start) -> None:
    """AC1: with every platform refused there is no success and nothing partial."""
    app = await start()
    app.outbox.script = {"telegram": ["failed"], "email": ["failed"]}

    answer = await app.publish()

    assert (answer["any_success"], answer.get("partial"), answer["archived"]) == (False, False, False)
    assert statuses_of(answer) == {"telegram": ("failed", True), "email": ("failed", True)}


@pytest.mark.parametrize(
    ("outcome", "status", "retryable", "delivered"),
    [("failed", "failed", True, False), ("unclear", "unconfirmed", False, False), ("ok", "published", False, True)],
    ids=["refused", "unconfirmed", "delivered"],
)
async def test_pub110_platform_that_is_switched_off_does_not_count(
    start: Start, outcome: str, status: str, retryable: bool, delivered: bool
) -> None:
    """AC1: Telegram has the post from before it was switched off; the answer is only about FetLife."""
    app = await start(publishers=(FETLIFE_PUBLISHER,))
    await app.seed("telegram", "published")
    key = app.etag()
    telegram = (await app.rows())["telegram"]
    app.outbox.script["email"] = [outcome]

    answer = await app.publish(captions={"email": "Text."})

    assert app.outbox.sent == {"email": 1}
    assert statuses_of(answer) == {"email": (status, retryable)}
    assert (answer["any_success"], answer["partial"], answer["archived"]) == (delivered, False, delivered)
    assert (f"archive/{IMAGE}" in app.files, IMAGE in app.files) == (delivered, not delivered)
    assert (await app.db.rows(key))["telegram"] == telegram


# --- AC2: the platform list -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("refused", "accepted"),
    [
        pytest.param([], ..., id="empty"),
        pytest.param(["telegram"], None, id="one-of-two"),
        pytest.param(["email"], ["telegram", "email"], id="the-other-one"),
        pytest.param(["telegram", "telegram"], ["telegram", "email", "telegram"], id="repeated-name"),
        pytest.param(["telegram", "email", "generic"], ["email", "telegram"], id="with-generic"),
        pytest.param(["telegram", "instagram"], ..., id="unknown-name"),
    ],
)
async def test_pub110_platform_list_must_match_the_enabled_set(start: Start, refused: list[str], accepted: Any) -> None:
    """AC2: any other list is refused before anything else; omitted, null and the full set publish."""
    app = await start()

    for name in (IMAGE, "not-in-the-folder.jpg"):  # the list is checked first, so both answer the same
        response = await app.post_publish(name, platforms=refused)
        assert response.status_code == 400, response.text
        assert response.json()["detail"]
    assert app.outbox.sent == {}
    assert await app.db.table() == {}
    assert app.ai_calls == 0
    assert app.s3.calls["list_objects_v2"] == 0, "storage was asked before the list was checked"

    answer = await app.publish(platforms=accepted)

    assert app.outbox.sent == {"telegram": 1, "email": 1}
    assert answer["archived"] is True


async def test_pub110_platform_without_a_credential_belongs_to_the_enabled_set(start: Start) -> None:
    """AC2, Definitions: a platform that is switched on counts, also when its credential cannot be resolved."""
    app = await start(database=False)  # for the faked Telegram and mail clients
    source = _ScriptedCredentialSource(
        {TELEGRAM_REF: [_telegram_ok()], SMTP_REF: [OrchestratorUnavailableError("upstream 503")]}
    )
    service = _service(source, _runtime(), _FolderStorage(["a.jpg"]), None)

    with pytest.raises(PublishingError):
        await service.publish_image("a.jpg", ["telegram"], caption_override="Text.")
    assert app.outbox.sent == {}
    assert sum(source.calls.values()) == 0, "credentials were asked before the list was checked"

    answer = (await service.publish_image("a.jpg", ["email", "telegram"], caption_override="Text.")).model_dump()

    assert app.outbox.sent == {"telegram": 1}
    assert statuses_of(answer) == {"telegram": ("published", False), "email": ("failed", False)}


# --- AC3: the listing -------------------------------------------------------------------------


async def _listed(app: PublishApp) -> list[str]:
    response = await app.client.get("/api/images/list")
    assert response.status_code == 200, response.text
    return sorted(response.json()["filenames"])


async def test_pub110_archived_image_leaves_the_listing(start: Start) -> None:
    """AC3: the listing was cached before the publish; the next one does not have the image."""
    app = await start()
    assert await _listed(app) == [IMAGE, OTHER]

    answer = await app.publish()

    assert answer["archived"] is True
    assert await _listed(app) == [OTHER]


class _HeldAnswer:
    """Lets a call do its work and holds its answer until ``release``; runs in the S3 worker threads."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()

    def hold(self) -> None:
        self.reached.set()
        self.release.wait(WAIT)

    async def is_reached(self, what: str) -> None:
        assert await asyncio.to_thread(self.reached.wait, WAIT), f"never reached: {what}"


def _act(app: PublishApp, action: str) -> Awaitable[httpx.Response]:
    if action == "publish":
        return app.post_publish()
    if action == "library_delete":
        return app.client.delete(f"/api/library/objects/{IMAGE}")
    if action == "library_move":
        move = {"target_folder": "archive", "source_folder": "root"}
        return app.client.post(f"/api/library/objects/{IMAGE}/move", json=move)
    if action == "library_upload":
        harness = _UploadHarness(app.s3)
        return harness.post(harness.body(harness.png(8, 8), filename="new.png"))
    return app.client.post(f"/api/images/{IMAGE}/{action}")


@pytest.mark.parametrize(
    "action", ["publish", "keep", "remove", "delete", "library_delete", "library_move", "library_upload"]
)
async def test_pub110_overtaken_listing_is_not_cached(start: Start, action: str) -> None:
    """AC3: a listing read before the change and answered after it must not become the cached one.

    The request that used the overtaken listing still names the photo versions of that listing.
    """
    app = await start()
    write, listing = _HeldAnswer(), _HeldAnswer()
    operation = {"library_upload": "put_object"}.get(action, "delete_object" if "delete" in action else "copy_object")
    changed = s3_key("new.png" if action == "library_upload" else IMAGE)

    def _hold_the_write(called: str, key: str) -> None:
        if (called, key) == (operation, changed) and not write.reached.is_set():
            write.hold()

    real_page = app.s3._page

    def _hold_the_listing(prefix: str, delimiter: str | None) -> dict[str, Any]:
        page = real_page(prefix, delimiter)
        if prefix == s3_key("") and write.reached.is_set() and not listing.reached.is_set():
            listing.hold()
        return page

    app.s3.before = _hold_the_write
    app.s3._page = _hold_the_listing  # type: ignore[method-assign]
    try:
        change = asyncio.ensure_future(_act(app, action))
        await write.is_reached(f"the write of {action}")
        app.service._image_cache_expiry = 0.0  # the cached listing has become too old
        overtaken = asyncio.ensure_future(app.client.get(f"/api/images/{OTHER}"))
        await listing.is_reached("a new listing")
        write.release.set()
        changed_response = await change
        listing.release.set()
        overtaken_response = await overtaken
    finally:
        write.release.set()
        listing.release.set()

    assert changed_response.status_code == 200, changed_response.text
    assert overtaken_response.status_code == 200, overtaken_response.text
    assert f"?v={app.etag(OTHER)}" in overtaken_response.json()["thumbnail_url"]
    expected = [IMAGE, "new.png", OTHER] if action == "library_upload" else [OTHER]
    assert await _listed(app) == expected


async def test_pub110_overtaken_flow_rows_are_not_cached(start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: the same for the catalog rows that rank the next image."""
    app = await start()
    store = app.service.image_catalog_store
    real_snapshot = store.flow_snapshot
    read, go_on = asyncio.Event(), asyncio.Event()
    reads = 0

    async def _held_once(tenant: str) -> Any:
        nonlocal reads
        reads += 1
        rows = await real_snapshot(tenant)
        if reads == 1:
            read.set()
            await asyncio.wait_for(go_on.wait(), WAIT)
        return rows

    monkeypatch.setattr(store, "flow_snapshot", _held_once)
    overtaken = asyncio.ensure_future(app.client.get("/api/images/random"))
    await asyncio.wait_for(read.wait(), WAIT)
    app.service.invalidate_image_listing()
    go_on.set()
    assert (await overtaken).status_code == 200

    assert (await app.client.get("/api/images/random")).status_code == 200
    assert reads == 2, "the overtaken rows were cached"
    assert (await app.client.get("/api/images/random")).status_code == 200
    assert reads == 2, "rows that were not overtaken are still cached"


# --- AC6: errors of the run -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "status", "error"),
    [
        pytest.param("image-left-the-folder", 404, None, id="image-left-the-folder"),
        pytest.param("folder-is-empty", 404, None, id="folder-is-empty"),
        pytest.param("no-platform", 200, "no_platform_enabled", id="no-platform"),
        pytest.param("store-unreachable", 200, "publish_store_unavailable", id="store-unreachable"),
    ],
)
async def test_pub110_workflow_errors_reach_the_caller(start: Start, case: str, status: int, error: str | None) -> None:
    """AC6: a run that sent nothing says why."""
    app = await start(publishers=() if case == "no-platform" else (TELEGRAM_PUBLISHER, FETLIFE_PUBLISHER))
    await _listed(app)  # what the page has on screen
    if case in ("image-left-the-folder", "folder-is-empty"):
        del app.s3.objects[s3_key(IMAGE)]
    if case == "folder-is-empty":
        del app.s3.objects[s3_key(OTHER)]
    if case == "store-unreachable":
        await app.db.take_away()

    response = await app.post_publish(captions=...)

    assert response.status_code == status, response.text
    assert app.outbox.sent == {}
    body = response.json()
    if status == 404:
        assert body["detail"] == "Image not found"
        return
    assert body.get("error") == error
    assert (body["results"], body["any_success"], body["partial"], body["archived"]) == ({}, False, False, False)

    if case == "store-unreachable":
        await app.db.give_back()
        assert (await app.publish())["archived"] is True, "it can be tried again"
        assert app.outbox.sent == {"telegram": 1, "email": 1}


# --- AC7: what can be sent again --------------------------------------------------------------


@pytest.mark.parametrize(
    ("telegram", "status"), [("ok", "published"), ("unclear", "unconfirmed")], ids=["delivered", "maybe-delivered"]
)
async def test_pub110_no_database_partial_is_not_retryable(start: Start, telegram: str, status: str) -> None:
    """AC7: without a database one post, or a possible one, blocks the image; with nothing sent it does not."""
    app = await start(database=False)
    app.outbox.script = {"telegram": ["failed", telegram], "email": ["failed", "failed"]}

    nothing_out = await app.publish()

    assert statuses_of(nothing_out) == {"telegram": ("failed", True), "email": ("failed", True)}

    second = await app.publish()

    assert statuses_of(second) == {"telegram": (status, False), "email": ("failed", False)}
    assert (second["any_success"], second["partial"]) == ((True, True) if telegram == "ok" else (False, False))
    assert second["delivery"] is None
    assert app.outbox.sent == {"telegram": 2, "email": 2}

    third = await app.post_publish()

    assert third.status_code == 409, third.text
    assert app.outbox.sent == {"telegram": 2, "email": 2}


async def test_pub110_unrecorded_failure_is_not_retryable(start: Start) -> None:
    """AC7: a refusal that could not be stored leaves an ``unknown`` row, so Publish will not send it again."""
    app = await start(publishers=(TELEGRAM_PUBLISHER,))

    async def _lose_the_database() -> str:
        await app.db.take_away()
        return "failed"

    app.outbox.script["telegram"] = [_lose_the_database]
    captions = {"telegram": "Text."}

    first = await app.publish(captions=captions)

    assert statuses_of(first) == {"telegram": ("failed", False)}
    assert first["results"]["telegram"]["error"]

    await app.db.give_back()
    assert await app.statuses() == {"telegram": "unknown"}
    second = await app.publish(captions=captions)

    assert statuses_of(second) == {"telegram": ("busy", False)}, "the send began just now, as far as the row says"
    assert app.outbox.sent == {"telegram": 1}


# --- AC8: unconfirmed and busy ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        pytest.param({"status": "leased", "leased_ago": 5, "finished_ago": None}, "busy", id="another-run-holds-it"),
        pytest.param(
            {"status": "unknown", "error": "sending", "leased_ago": 5, "finished_ago": 5}, "busy", id="being-sent"
        ),
        pytest.param(
            {"status": "unknown", "error": "sending", "leased_ago": 2 * LEASE_TTL, "finished_ago": 5},
            "busy",
            id="being-sent-after-a-long-ai-stage",
        ),
        pytest.param(
            {"status": "unknown", "error": "sending", "leased_ago": 2 * LEASE_TTL, "finished_ago": None},
            "busy",
            id="being-sent-without-a-time",
        ),
        pytest.param(
            {"status": "unknown", "error": "sending", "leased_ago": 3 * LEASE_TTL, "finished_ago": 2 * LEASE_TTL},
            "unconfirmed",
            id="run-died-while-sending",
        ),
        pytest.param(
            {"status": "unknown", "error": UNCONFIRMED_ERROR, "leased_ago": 6, "finished_ago": 5},
            "unconfirmed",
            id="outcome-unclear",
        ),
    ],
)
async def test_pub110_unconfirmed_and_busy_platforms(start: Start, row: dict[str, Any], expected: str) -> None:
    """AC8: email is blocked by a row of an earlier run; Telegram goes out, and the answer says which it is."""
    app = await start()
    fields = {**row, "error": send_started() if row.get("error") == "sending" else row.get("error")}
    await app.seed("email", **fields)
    before = (await app.rows())["email"]

    answer = await app.publish()

    assert app.outbox.sent == {"telegram": 1}
    assert statuses_of(answer) == {"telegram": ("published", False), "email": (expected, False)}
    assert (answer["results"]["email"]["success"], answer["any_success"], answer["partial"]) == (False, True, True)
    assert answer["archived"] is False
    assert (await app.rows())["email"] == before
    delivery = answer["delivery"]
    assert delivery["telegram"] == {"status": "published", "token": None}
    assert delivery["email"]["status"] == expected
    if expected == "unconfirmed":
        assert delivery["email"]["token"] == await app.token("email"), "the same token as on opening the image"
    else:
        assert delivery["email"]["token"] is None


async def test_pub110_unclear_send_is_unconfirmed_with_a_token(start: Start) -> None:
    """AC8: a send of this very request whose outcome is not clear; the next publish does not repeat it."""
    app = await start()
    app.outbox.script["email"] = ["unclear"]

    first = await app.publish()
    second = await app.publish()

    assert app.outbox.sent == {"telegram": 1, "email": 1}
    assert statuses_of(first) == {"telegram": ("published", False), "email": ("unconfirmed", False)}
    assert statuses_of(second) == {"telegram": ("already_published", False), "email": ("unconfirmed", False)}
    for answer in (first, second):
        assert (answer["any_success"], answer["partial"], answer["archived"]) == (True, True, False)
        assert answer["delivery"]["email"]["status"] == "unconfirmed"
        assert answer["delivery"]["email"]["token"]
    assert await app.statuses() == {"telegram": "published", "email": "unknown"}


def _platform_states(app: PublishApp) -> Callable[..., Awaitable[Any]]:
    real = getattr(app.store, "platform_states", None)
    assert real is not None, "PublishStore has no platform_states yet"
    found: Callable[..., Awaitable[Any]] = real
    return found


@pytest.mark.parametrize(
    ("became", "expected"), [("published", "already_published"), ("failed", "busy")], ids=["published", "other-change"]
)
async def test_pub110_blocked_row_that_changes_before_it_is_read(
    start: Start, monkeypatch: pytest.MonkeyPatch, became: str, expected: str
) -> None:
    """Implementation Notes: between the claim and the read, another run finished with the platform."""
    app = await start()
    await app.seed("email", "leased", leased_ago=5, finished_ago=None)
    real = _platform_states(app)

    async def _changed_first(*args: Any) -> Any:
        await app.update("email", status=became, finished_at=datetime.now(UTC))
        return await real(*args)

    monkeypatch.setattr(app.store, "platform_states", _changed_first)

    answer = await app.publish()

    assert app.outbox.sent == {"telegram": 1}
    assert statuses_of(answer) == {"telegram": ("published", False), "email": (expected, False)}
    assert answer["archived"] is (became == "published")


async def test_pub110_unreadable_state_of_a_blocked_platform_sends_nothing(
    start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Implementation Notes: an error while reading the blocked platforms fails closed, like the rest of the claim."""
    app = await start()
    await app.seed("email", "unknown", error=UNCONFIRMED_ERROR)
    _platform_states(app)

    async def _fails(*_args: Any) -> Any:
        raise ConnectionError("database went away")

    with monkeypatch.context() as patch:
        patch.setattr(app.store, "platform_states", _fails)
        answer = await app.publish()

    assert (answer["results"], answer["error"]) == ({}, "publish_store_unavailable")
    assert app.outbox.sent == {}
    assert await app.statuses() == {"telegram": "failed", "email": "unknown"}, "the lease was given back"


# --- AC9, AC14: nothing left to send ----------------------------------------------------------


async def test_pub110_already_published_everywhere_sends_nothing(start: Start) -> None:
    """AC9: only the archiving that an earlier run missed is done."""
    app = await start()
    await app.seed("telegram", "published")
    await app.seed("email", "published")
    before = await app.db.table()

    answer = await app.publish()

    assert app.outbox.sent == {}
    assert app.ai_calls == 0
    assert statuses_of(answer) == {
        "telegram": ("already_published", False),
        "email": ("already_published", False),
    }
    assert (answer["any_success"], answer["partial"], answer["error"]) == (True, False, None)
    assert answer["archived"] is True
    assert app.files == {f"archive/{IMAGE}", OTHER}
    assert await app.db.table() == before


@pytest.mark.parametrize(
    "case",
    ["replaced-image", "platform-switched-on", "failed", "lease-expired", "being-sent", "unconfirmed", "no-database"],
)
async def test_pub110_finish_only_never_sends(start: Start, case: str) -> None:
    """AC14: ``finish_only`` with a platform that is not published is refused, without a trace.

    The page thought that everything was published; a send would be one nobody asked for.
    """
    app = await start(database=case != "no-database")
    if case != "no-database":
        await app.seed("telegram", "published")
        if case == "replaced-image":
            await app.seed("email", "published")
            app.s3.add(s3_key(IMAGE), png_bytes(20, 20, (1, 2, 3)))
        elif case == "failed":
            await app.seed("email", "failed", error="refused")
        elif case == "lease-expired":
            await app.seed("email", "leased", leased_ago=2 * LEASE_TTL, finished_ago=None)
        elif case == "being-sent":
            await app.seed("email", "unknown", error=send_started(), leased_ago=9, finished_ago=5)
        elif case == "unconfirmed":
            await app.seed("email", "unknown", error=UNCONFIRMED_ERROR)
    rows = await app.db.table() if case != "no-database" else {}
    files = dict(app.env.files)

    response = await app.post_publish(captions=..., finish_only=True)

    assert app.outbox.sent == {}
    assert app.ai_calls == 0
    assert dict(app.env.files) == files
    if case != "no-database":
        assert await app.db.table() == rows, "a refusal leaves no row behind and changes none"
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == CANNOT_FINISH


async def test_pub110_finish_only_is_refused_in_debug_mode(start: Start) -> None:
    """AC14, AC17: every platform has the post, but debug mode archives nothing; the text blames no platform."""
    app = await start(env=DEBUG_SETTINGS)
    await app.seed("telegram", "published")
    await app.seed("email", "published")
    rows, files = await app.db.table(), dict(app.env.files)

    response = await app.post_publish(captions=..., finish_only=True)

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == CANNOT_FINISH
    assert app.outbox.sent == {}
    assert app.ai_calls == 0
    assert (await app.db.table(), dict(app.env.files)) == (rows, files)


async def test_pub110_finish_only_completes_a_published_image(start: Start) -> None:
    """AC14: with every platform published the request only finishes the image."""
    app = await start()
    await app.seed("telegram", "published")
    await app.seed("email", "published")

    # Not every published platform: the workflow itself names the refusal (handoff, Interfaces).
    workflow = await app.service._ensure_orchestrator()
    try:
        refused = await workflow.execute(select_filename=OTHER, finish_only=True)
    except TypeError as exc:
        pytest.fail(f"the workflow takes no finish_only yet: {exc}")
    assert refused.error == "not_everything_published"

    answer = await app.publish(captions=..., finish_only=True)

    assert answer["archived"] is True
    assert statuses_of(answer) == {
        "telegram": ("already_published", False),
        "email": ("already_published", False),
    }
    assert app.outbox.sent == {}
    assert app.ai_calls == 0


# --- AC17: debug mode -------------------------------------------------------------------------


@pytest.mark.parametrize("database", [True, False], ids=["database", "no-database"])
async def test_pub110_debug_mode_says_nothing_was_sent(start: Start, database: bool) -> None:
    """AC17: ``success`` and ``any_success`` stay as they are, ``status`` and ``error`` tell the truth."""
    app = await start(database=database, env=DEBUG_SETTINGS)

    answer = await app.publish()

    assert app.outbox.sent == {}
    assert statuses_of(answer) == {"telegram": ("not_sent", False), "email": ("not_sent", False)}
    assert answer["error"] == "debug_mode"
    assert [result["success"] for result in answer["results"].values()] == [True, True]
    assert (answer["any_success"], answer["archived"]) == (True, False)
    assert app.s3.objects[s3_key(IMAGE)][0] == _jpeg(), "the image is where it was"
    if database:
        assert await app.db.table() == {}
