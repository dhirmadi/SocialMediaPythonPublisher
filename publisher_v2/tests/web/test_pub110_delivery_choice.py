"""PUB-110: the delivery state of an image, and the two choices that release a held-back platform.

A wrong release is a duplicate post, so every refusal is checked on the row itself and on what a later
publish sends. Timestamps are written into the database; no test waits for time to pass.
Everything goes through the real app and the real publish store on SQLite (``publish_harness.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from caption_pipeline_fakes import png_bytes

from .conftest import FETLIFE_PUBLISHER, TELEGRAM_PUBLISHER, RealAppEnv
from .publish_harness import (
    CAPTIONS,
    IMAGE,
    LEASE_TTL,
    TENANT,
    UNCONFIRMED_ERROR,
    WAIT,
    LoopClock,
    Outbox,
    PublishApp,
    Row,
    record_db,
    s3_key,
    send_started,
    statuses_of,
)

ROW_ERROR = "ZQXROWERROR"
#: "Send again" is refused until this long after the outcome was recorded.
RESEND_WAIT = 300
CHOICES = ("arrived", "send_again")
Start = Callable[..., Awaitable[PublishApp]]


@pytest.fixture
async def start(
    real_app_env: Callable[..., RealAppEnv],
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> AsyncIterator[Start]:
    """Start the app on Telegram and FetLife; ``start(database=..., env={...})``."""
    async with AsyncExitStack() as stack:

        async def _start(*, database: bool = True, env: dict[str, str] | None = None) -> PublishApp:
            db = await stack.enter_async_context(record_db(tmp_path)) if database else None
            app_env = real_app_env(
                publishers=(TELEGRAM_PUBLISHER, FETLIFE_PUBLISHER), captions=CAPTIONS, text_caption="One line.", env=env
            )
            if db is not None:
                factory = db.factory
                monkeypatch.setattr("publisher_v2.web.service.get_session_factory", lambda: factory)
            return PublishApp(app_env, admin_asgi_client(), Outbox(monkeypatch), db)

        yield _start


async def _waiting(app: PublishApp, **fields: Any) -> str:
    """Telegram has the post, email may have it; return the token the page gets for email."""
    await app.seed("telegram", "published")
    await app.seed("email", "unknown", **{"error": UNCONFIRMED_ERROR, **fields})
    return await app.token("email")


def _refused(response: httpx.Response) -> None:
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert isinstance(detail, str) and detail, "the answer gives the reason"
    assert ROW_ERROR not in response.text and UNCONFIRMED_ERROR not in response.text


# --- AC10: what an admin sees -----------------------------------------------------------------


@pytest.mark.parametrize("route", [IMAGE, "random"])
async def test_pub110_delivery_is_shown_to_admins_only(
    start: Start, admin_asgi_client: Callable[..., httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """AC10: an admin gets the state per platform without error texts; for others the database is not asked."""
    app = await start(env={"FEATURE_AUTO_VIEW": "true"})
    bearer = "token-" + "b" * 12
    monkeypatch.setenv("WEB_AUTH_TOKEN", bearer)
    await app.seed("telegram", "published")
    await app.seed("email", "unknown", error=ROW_ERROR)
    await app.seed("instagram", "failed")  # not a platform of this app (any more)

    response = await app.client.get(f"/api/images/{route}")

    assert response.status_code == 200, response.text
    delivery = response.json().get("delivery")
    assert delivery is not None, "the image response has no delivery field yet"
    assert set(delivery) == {"telegram", "email"}
    assert delivery["telegram"] == {"status": "published", "token": None}
    assert set(delivery["email"]) == {"status", "token"}
    assert delivery["email"]["status"] == "unconfirmed"
    assert delivery["email"]["token"]
    assert ROW_ERROR not in response.text

    visitor = admin_asgi_client(admin=False)
    app.db.record_queries.clear()
    for headers in ({}, {"Authorization": f"Bearer {bearer}"}):
        seen = await visitor.get(f"/api/images/{route}", headers=headers)
        assert seen.status_code == 200, seen.text
        assert seen.json()["delivery"] is None
    assert app.db.record_queries == []


async def test_pub110_no_delivery_without_records_or_a_version(start: Start) -> None:
    """AC10, Implementation Notes: no rows is an empty map; an image without an ETag has no state to look up."""
    app = await start()
    assert await app.delivery() == {}

    app.s3.add(s3_key(IMAGE), png_bytes(9, 9, (4, 5, 6)), etag='""')
    app.service.invalidate_image_listing()
    assert await app.delivery() is None


async def test_pub110_no_delivery_without_a_database(start: Start) -> None:
    """AC8, AC12: without a database there is no state, and a choice is refused."""
    app = await start(database=False)
    assert await app.delivery() is None

    for choice in CHOICES:
        _refused(await app.choose(choice, "any-token"))


@pytest.mark.parametrize("fault", ["error", "hangs"])
async def test_pub110_image_loads_when_the_delivery_lookup_fails(
    start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    """AC10: the image is there without its state, within 2 seconds, with one WARNING."""
    app = await start()
    await app.seed("email", "unknown", error=ROW_ERROR)
    caplog.set_level(logging.INFO)
    if fault == "error":
        await app.db.take_away()
        response = await app.client.get(f"/api/images/{IMAGE}")
    else:
        asked = asyncio.Event()

        async def _hang(*_args: Any) -> Any:
            asked.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(app.store, "platform_states", _hang, raising=False)
        clock = LoopClock(monkeypatch)
        request = asyncio.ensure_future(app.client.get(f"/api/images/{IMAGE}"))
        waiter = asyncio.ensure_future(asked.wait())
        await asyncio.wait({request, waiter}, timeout=WAIT, return_when=asyncio.FIRST_COMPLETED)
        waiter.cancel()
        assert asked.is_set(), "opening the image never asked for the delivery state"
        clock.ahead = 1.5
        for _ in range(20):
            await asyncio.sleep(0)
        assert not request.done(), "the lookup gets 2 seconds"
        clock.ahead = 2.1
        await asyncio.wait({request}, timeout=WAIT)
        assert request.done(), "the image waits for the lookup"
        response = await request

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["filename"] == IMAGE
    assert "delivery" in body and body["delivery"] is None
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert warnings[0].levelno == logging.WARNING


SENDING = "<send started>"
STATES = [
    # id, row, state
    ("published", {"status": "published"}, "published"),
    ("failed", {"status": "failed", "error": "refused"}, "failed"),
    ("held-by-a-run", {"status": "leased", "leased_ago": 5, "finished_ago": None}, "busy"),
    ("held-almost-too-long", {"status": "leased", "leased_ago": LEASE_TTL - 30, "finished_ago": None}, "busy"),
    ("never-sent", {"status": "leased", "leased_ago": LEASE_TTL + 30, "finished_ago": None}, "failed"),
    ("being-sent", {"status": "unknown", "error": SENDING, "leased_ago": 9, "finished_ago": 5}, "busy"),
    (
        "being-sent-long-after-the-lease",
        {"status": "unknown", "error": SENDING, "leased_ago": 3 * LEASE_TTL, "finished_ago": LEASE_TTL - 30},
        "busy",
    ),
    (
        "being-sent-no-time",
        {"status": "unknown", "error": SENDING, "leased_ago": 3 * LEASE_TTL, "finished_ago": None},
        "busy",
    ),
    (
        "died-while-sending",
        {"status": "unknown", "error": SENDING, "leased_ago": 3 * LEASE_TTL, "finished_ago": LEASE_TTL + 30},
        "unconfirmed",
    ),
    (
        "unclear-just-now",
        {"status": "unknown", "error": UNCONFIRMED_ERROR, "leased_ago": 6, "finished_ago": 1},
        "unconfirmed",
    ),
    ("unclear-without-a-text", {"status": "unknown", "error": None}, "unconfirmed"),
]


def _row(fields: dict[str, Any]) -> dict[str, Any]:
    return {**fields, "error": send_started() if fields.get("error") == SENDING else fields.get("error")}


@pytest.mark.parametrize(("row", "state"), [pytest.param(r, s, id=i) for i, r, s in STATES])
async def test_pub110_state_of_every_row_is_reported(start: Start, row: dict[str, Any], state: str) -> None:
    """AC10, Definitions: the state of each kind of row; only a platform that waits for a check has a token."""
    app = await start()
    await app.seed("email", **_row(row))

    delivery = await app.delivery()

    assert set(delivery) == {"email"}
    assert delivery["email"]["status"] == state
    assert bool(delivery["email"]["token"]) is (state == "unconfirmed")

    # The store answers the claim and this field with one method (handoff, Interfaces).
    states = await app.store.platform_states(TENANT, app.etag())
    assert (states["email"].status, states["email"].leased_at) == (state, (await app.rows())["email"].leased_at)
    assert await app.store.platform_states("other", app.etag()) == {}


# --- AC11: the two choices --------------------------------------------------------------------


@pytest.mark.parametrize("finished_ago", [5, 3600], ids=["just-now", "long-ago"])
async def test_pub110_arrived_marks_published_without_a_send(start: Start, finished_ago: int) -> None:
    """AC11: "It arrived" only changes the row; the next publish finishes the image without a send."""
    app = await start()
    token = await _waiting(app, finished_ago=finished_ago)
    before = await app.rows()
    files = dict(app.env.files)

    response = await app.choose("arrived", token)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "telegram": {"status": "published", "token": None},
        "email": {"status": "published", "token": None},
    }
    after = await app.rows()
    assert after["email"].status == "published"
    assert after["email"].leased_at == before["email"].leased_at
    assert after["telegram"] == before["telegram"]
    assert app.outbox.sent == {}
    assert app.ai_calls == 0
    assert dict(app.env.files) == files, "the choice archives nothing"

    answer = await app.publish()

    assert app.outbox.sent == {}
    assert statuses_of(answer) == {
        "telegram": ("already_published", False),
        "email": ("already_published", False),
    }
    assert answer["archived"] is True


async def test_pub110_send_again_sends_only_that_platform_on_the_next_publish(start: Start) -> None:
    """AC11: "Send again" only changes the row; the next publish sends email, once, and nothing else."""
    app = await start()
    token = await _waiting(app, finished_ago=RESEND_WAIT + 10)
    before = await app.rows()
    files = dict(app.env.files)

    response = await app.choose("send_again", token)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "telegram": {"status": "published", "token": None},
        "email": {"status": "failed", "token": None},
    }
    after = await app.rows()
    assert after["email"].status == "failed"
    assert after["email"].leased_at == before["email"].leased_at
    assert after["telegram"] == before["telegram"]
    assert app.outbox.sent == {}
    assert app.ai_calls == 0
    assert dict(app.env.files) == files

    answer = await app.publish()

    assert app.outbox.sent == {"email": 1}
    assert statuses_of(answer) == {"telegram": ("already_published", False), "email": ("published", False)}
    assert answer["archived"] is True


async def test_pub110_choice_touches_only_the_own_tenant_and_image(start: Start) -> None:
    """AC12: another tenant with the same bytes, and another image of this one, keep their rows."""
    app = await start()
    app.s3.add(s3_key("other.png"), png_bytes(16, 16, (10, 200, 30)))
    leased_at = datetime.now(UTC) - timedelta(hours=1)
    token = await _waiting(app)
    await app.update("email", leased_at=leased_at)
    token = await app.token("email")
    others = [("other-tenant", app.etag()), (TENANT, app.etag("other.png"))]
    for tenant, key in others:
        await app.db.seed(key, "email", "unknown", error=UNCONFIRMED_ERROR, tenant=tenant)
        await app.db.update(key, "email", tenant, leased_at=leased_at)
    before = await app.db.table()

    response = await app.choose("send_again", token)

    assert response.status_code == 200, response.text
    after = await app.db.table()
    assert after.pop((TENANT, app.etag(), "email")).status == "failed"
    del before[(TENANT, app.etag(), "email")]
    assert after == before


# --- AC12: refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "choices"),
    [
        pytest.param({"status": "published"}, CHOICES, id="published"),
        pytest.param({"status": "failed", "error": ROW_ERROR}, CHOICES, id="failed"),
        pytest.param({"status": "leased", "finished_at": None}, CHOICES, id="lease-expired"),
        pytest.param({"error": SENDING, "finished_ago": 5}, CHOICES, id="being-sent"),
        pytest.param({"error": SENDING, "finished_at": None}, CHOICES, id="being-sent-no-time"),
        pytest.param({"finished_ago": RESEND_WAIT - 10}, ("send_again",), id="within-five-minutes"),
        pytest.param({"finished_ago": 1}, ("send_again",), id="just-now"),
        pytest.param({"finished_at": None}, ("send_again",), id="no-outcome-time"),
        pytest.param(None, CHOICES, id="wrong-token"),
        pytest.param("no-row", CHOICES, id="no-row"),
    ],
)
async def test_pub110_choice_is_refused_unless_waiting_for_a_check(
    start: Start, row: dict[str, Any] | str | None, choices: tuple[str, ...]
) -> None:
    """AC12: the token is the right one in every case but the last two, so it is the row that refuses."""
    app = await start()
    token = await _waiting(app, leased_ago=2 * LEASE_TTL)
    if isinstance(row, dict):
        values = {**row, "error": send_started() if row.get("error") == SENDING else row.get("error", ROW_ERROR)}
        if "finished_ago" in values:
            values["finished_at"] = datetime.now(UTC) - timedelta(seconds=values.pop("finished_ago"))
        await app.update("email", **values)
    platform = "email"
    if row is None:
        token = token[:-1] + ("0" if token[-1] != "0" else "1")
    elif row == "no-row":
        platform = "instagram"
    before = await app.db.table()

    for choice in choices:
        _refused(await app.choose(choice, token, platform))

    assert await app.db.table() == before
    assert app.outbox.sent == {}


async def test_pub110_resolve_unknown_repeats_every_condition(start: Start) -> None:
    """AC12: the UPDATE itself refuses, whatever the service checked before it."""
    app = await start()
    store, key = app.store, app.etag()
    assert hasattr(store, "resolve_unknown"), "PublishStore has no resolve_unknown yet"
    await app.seed("email", "unknown", error=UNCONFIRMED_ERROR, leased_ago=2 * LEASE_TTL)
    leased_at = (await app.rows())["email"].leased_at
    now = datetime.now(UTC)
    released: dict[str, Any] = {
        "status": "unknown",
        "error": UNCONFIRMED_ERROR,
        "finished_at": now - timedelta(hours=1),
    }

    async def _stays(tenant: str, content_hash: str, platform: str, status: str, token: datetime) -> None:
        before = await app.db.table()
        assert await store.resolve_unknown(tenant, content_hash, platform, status, token) is False
        assert await app.db.table() == before

    for status in ("published", "failed"):
        await _stays("other", key, "email", status, leased_at)
        await _stays(TENANT, "another-hash", "email", status, leased_at)
        await _stays(TENANT, key, "telegram", status, leased_at)
        await _stays(TENANT, key, "email", status, leased_at + timedelta(microseconds=1))
        changes: list[dict[str, Any]] = [
            {"status": "published"},
            {"status": "failed"},
            {"status": "leased"},
            {"error": send_started(), "finished_at": now},
            {"error": send_started(), "finished_at": None},
        ]
        for changed in changes:
            await app.update("email", **changed)
            await _stays(TENANT, key, "email", status, leased_at)
            await app.update("email", **released)
    for too_early in (datetime.now(UTC) - timedelta(seconds=RESEND_WAIT - 10), None):
        await app.update("email", finished_at=too_early)
        await _stays(TENANT, key, "email", "failed", leased_at)

    await app.update("email", finished_at=datetime.now(UTC) - timedelta(seconds=RESEND_WAIT + 10))
    assert await store.resolve_unknown(TENANT, key, "email", "failed", leased_at) is True
    row = (await app.rows())["email"]
    assert (row.status, row.leased_at) == ("failed", leased_at)
    await _stays(TENANT, key, "email", "published", leased_at)


async def test_pub110_simultaneous_choices_only_one_lands(start: Start) -> None:
    """AC12: two admins choose at the same moment, in one process and in two."""
    app = await start()
    token = await _waiting(app)

    responses = await asyncio.gather(app.choose("arrived", token), app.choose("send_again", token))

    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    won = "published" if responses[0].status_code == 200 else "failed"
    assert (await app.statuses())["email"] == won

    # Two processes share no lock: the database alone decides.
    key = app.etag()
    for _ in range(5):
        await app.update("email", status="unknown", error=UNCONFIRMED_ERROR)
        leased_at = (await app.rows())["email"].leased_at
        wanted = ("published", "failed", "published", "failed")
        landed = await asyncio.gather(
            *(app.store.resolve_unknown(TENANT, key, "email", status, leased_at) for status in wanted)
        )
        assert landed.count(True) == 1, landed
        assert (await app.statuses())["email"] == wanted[landed.index(True)]
    assert app.outbox.sent == {}


@pytest.mark.parametrize("meanwhile", ["other-choice", "later-send"])
@pytest.mark.parametrize("choice", CHOICES)
async def test_pub110_row_that_changes_after_it_was_read_is_not_released(
    start: Start, monkeypatch: pytest.MonkeyPatch, choice: str, meanwhile: str
) -> None:
    """AC12: another process changes the row between the token check and the UPDATE."""
    app = await start()
    token = await _waiting(app)
    now = datetime.now(UTC)
    change: dict[str, Any] = (
        {"status": "published" if choice == "send_again" else "failed"}
        if meanwhile == "other-choice"
        else {"error": send_started(), "leased_at": now, "finished_at": now}
    )
    real = app.store.platform_states
    changed: dict[str, Row] = {}

    async def _then_changed(*args: Any) -> Any:
        states = await real(*args)
        if not changed:
            await app.update("email", **change)
            changed.update(await app.rows())
        return states

    monkeypatch.setattr(app.store, "platform_states", _then_changed)

    response = await app.choose(choice, token)

    assert changed, "the choice never read the row"
    _refused(response)
    assert await app.rows() == changed


async def test_pub110_stale_page_cannot_release_a_later_send(start: Start) -> None:
    """AC12: the page was opened before the email was sent once more, again with an unclear outcome.

    What the operator checked was the first mail. Releasing the second one on that would be a third.
    """
    app = await start()
    old_page = await _waiting(app)
    released = await app.choose("send_again", await app.token("email"))
    assert released.status_code == 200, released.text
    app.outbox.script["email"] = ["unclear"]
    await app.publish()
    assert app.outbox.sent == {"email": 1}
    # Long enough ago that the five minutes are not what refuses.
    await app.update("email", finished_at=datetime.now(UTC) - timedelta(hours=1))
    before = await app.db.table()

    for choice in CHOICES:
        _refused(await app.choose(choice, old_page))

    assert await app.db.table() == before
    await app.publish()
    assert app.outbox.sent == {"email": 1}, "the second mail was sent again"

    new_page = await app.token("email")
    assert new_page != old_page
    assert (await app.choose("arrived", new_page)).status_code == 200


async def test_pub110_stale_page_cannot_release_a_replaced_image(start: Start) -> None:
    """AC12: another image was stored under the same name after the page was opened.

    The listing is still cached, and the new image's row has the same ``leased_at``: only the version tells
    the two apart.
    """
    app = await start()
    old_key = app.etag()
    old_page = await _waiting(app)
    leased_at = (await app.rows())["email"].leased_at
    app.s3.add(s3_key(IMAGE), png_bytes(20, 20, (1, 2, 3)))
    assert app.etag() != old_key

    before = await app.db.table()
    for choice in CHOICES:
        _refused(await app.choose(choice, old_page))
    assert await app.db.table() == before, "the row of the old image was changed for the new one"

    await app.seed("email", "unknown", error=UNCONFIRMED_ERROR)
    await app.update("email", leased_at=leased_at)
    before = await app.db.table()
    for choice in CHOICES:
        _refused(await app.choose(choice, old_page))
    assert await app.db.table() == before

    assert (await app.choose("arrived", await app.token("email"))).status_code == 200
    assert await app.db.statuses(old_key) == {"telegram": "published", "email": "unknown"}


async def test_pub110_running_send_is_not_released_after_a_long_ai_stage(start: Start) -> None:
    """AC12: the run took its lease long ago and began to send a moment ago, in another process.

    ``leased_at`` is past the lease TTL, ``finished_at`` is when the send began. Releasing it would send twice.
    """
    app = await start()
    token = await _waiting(app, leased_ago=2 * LEASE_TTL)
    leased_at = (await app.rows())["email"].leased_at
    await app.update("email", error=send_started(), finished_at=datetime.now(UTC) - timedelta(seconds=2))
    before = await app.db.table()

    assert (await app.delivery())["email"] == {"status": "busy", "token": None}
    for choice in CHOICES:
        _refused(await app.choose(choice, token))
    answer = await app.publish()

    assert statuses_of(answer)["email"] == ("busy", False)
    assert app.outbox.sent == {}
    assert await app.db.table() == before

    # The run is alive: its own outcome still lands.
    assert await app.store.mark(TENANT, app.etag(), "email", "published", lease_token=leased_at) is True


async def test_pub110_released_run_can_still_record_the_true_outcome(start: Start) -> None:
    """Implementation Notes: a choice leaves ``leased_at`` alone, so a run that is still alive is not shut out."""
    app = await start()
    token = await _waiting(app)
    leased_at = (await app.rows())["email"].leased_at
    assert (await app.choose("send_again", token)).status_code == 200

    assert await app.store.mark(TENANT, app.etag(), "email", "published", lease_token=leased_at) is True

    await app.publish()
    assert app.outbox.sent == {}


# --- AC13: the route --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "status"),
    [
        ("anonymous", 401),
        ("bearer-only", 403),
        ("publish-switched-off", 403),
        ("unknown-image", 404),
        ("sidecar-name", 404),
        ("unknown-choice", 422),
        ("busy-image", 409),
    ],
)
async def test_pub110_choice_route_guards(
    start: Start,
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    status: int,
) -> None:
    """AC13: who may choose, and for what; a refused request changes no row."""
    app = await start()
    bearer = "token-" + "b" * 12
    monkeypatch.setenv("WEB_AUTH_TOKEN", bearer)
    token = await _waiting(app)
    before = await app.db.table()
    body: dict[str, Any] = {"platform": "email", "choice": "arrived", "token": token}
    url = f"/api/images/{IMAGE}/delivery"

    if case in ("anonymous", "bearer-only"):
        visitor = admin_asgi_client(admin=False)
        headers = {"Authorization": f"Bearer {bearer}"} if case == "bearer-only" else {}
        json_type = {**headers, "Content-Type": "application/json"}
        responses = [
            await visitor.post(url, json=body, headers=headers),
            # Refused before the body is read: otherwise a body that is no JSON gets a 422.
            await visitor.post(url, content=b"{not json", headers=json_type),
        ]
        assert responses[0].json() == responses[1].json()
    elif case == "busy-image":
        from publisher_v2.web.service import image_lock

        async with image_lock(TENANT, IMAGE):
            responses = [await app.client.post(url, json=body)]
    else:
        if case == "publish-switched-off":
            monkeypatch.setattr(app.service.config.features, "publish_enabled", False)
        name = {"unknown-image": "gone.jpg", "sidecar-name": "img.txt"}.get(case, IMAGE)
        if case == "unknown-choice":
            body["choice"] = "published"
        responses = [await app.client.post(f"/api/images/{name}/delivery", json=body)]

    assert [r.status_code for r in responses] == [status] * len(responses), [r.text for r in responses]
    assert responses[0].json()["detail"] != "Not Found", "the route does not exist yet"
    assert await app.db.table() == before


async def test_pub110_choice_is_logged_once(start: Start, caplog: pytest.LogCaptureFixture) -> None:
    """AC13: one INFO line of the choice names the platform and the choice; none for a refused one."""
    app = await start()
    token = await _waiting(app)

    def _lines() -> list[dict[str, Any]]:
        found = []
        for record in caplog.records:
            try:
                entry = json.loads(record.getMessage())
            except ValueError:
                continue
            if isinstance(entry, dict) and "choice" in entry:
                assert record.levelno == logging.INFO
                found.append(entry)
        return found

    with caplog.at_level(logging.INFO):
        _refused(await app.choose("arrived", token + "x"))
        assert _lines() == []
        assert (await app.choose("arrived", token)).status_code == 200

    lines = _lines()
    assert [(entry["platform"], entry["choice"]) for entry in lines] == [("email", "arrived")]
    assert token not in json.dumps(lines)
