"""PUB-110 shared harness (not collected: no ``test_`` prefix): the real app with a real publish store.

``PublishApp`` drives the real ``publisher_v2.web.app.app`` over HTTP, with ``ManagedStorage`` over
``FakeS3`` and the real stores on a SQLite file. Telegram and the mail server are the fakes of
``conftest.py``; ``Outbox`` counts every send that reached them and scripts how each one ends.
"""

from __future__ import annotations

import asyncio
import dataclasses
import smtplib
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, select, text
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from telegram.error import BadRequest, TimedOut

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.db.models import Base, PublishRecord

from .conftest import FETLIFE_RECIPIENT, IMAGE_FOLDER, FakeS3, RealAppEnv, _FakeBot, _FakeSMTP

TENANT = "default"  # the tenant of a standalone app
IMAGE = "img.jpg"
CAPTIONS = {"telegram": "Text for Telegram.", "email": "Text for FetLife."}
#: Text of an error a scripted platform raises; it must never be answered by a delivery field.
REJECTION = "scripted rejection"
#: The row error of a send whose outcome is not known, as PUB-109 writes it.
UNCONFIRMED_ERROR = "delivery unconfirmed: check the platform before reposting"
LEASE_TTL = RuntimeSettings().publish_lease_ttl_seconds
#: Upper bound of a wait for something that always comes; never a pause.
WAIT = 10.0


def s3_key(name: str) -> str:
    """The key of an image (or a sidecar) in the image folder."""
    return f"{IMAGE_FOLDER.strip('/')}/{name}"


def send_started() -> str:
    """The row error between the mark before a send and its outcome."""
    from publisher_v2.core.workflow import _SEND_STARTED

    return str(_SEND_STARTED)


# How a send ends: "ok", "failed" (refused), "unclear" (may have been delivered), or, for Telegram,
# a coroutine function that runs during the send and returns one of these.
Outcome = str | Callable[[], Awaitable[str]]


class Outbox:
    """Every send that reached Telegram or the mail server, and the script for how each one ends.

    A platform plays its script one entry per send; without entries left a send succeeds.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.attempts: list[str] = []
        self.script: dict[str, list[Outcome]] = {"telegram": [], "email": []}
        real_send_photo, real_sendmail = _FakeBot.send_photo, _FakeSMTP.sendmail

        async def _send_photo(bot: _FakeBot, chat_id: str, photo: Any, caption: str) -> Any:
            outcome = self._next("telegram")
            if callable(outcome):
                outcome = await outcome()
            if outcome == "failed":
                raise BadRequest(REJECTION)
            if outcome == "unclear":
                raise TimedOut()
            return await real_send_photo(bot, chat_id=chat_id, photo=photo, caption=caption)

        def _sendmail(server: _FakeSMTP, sender: str, rcpts: list[str], msg: str) -> None:
            if rcpts == [FETLIFE_RECIPIENT]:  # not the confirmation copy
                outcome = self._next("email")
                if outcome == "failed":
                    raise smtplib.SMTPRecipientsRefused({FETLIFE_RECIPIENT: (550, REJECTION.encode())})
                if outcome == "unclear":
                    raise smtplib.SMTPServerDisconnected("connection lost")
            real_sendmail(server, sender, rcpts, msg)

        monkeypatch.setattr(_FakeBot, "send_photo", _send_photo)
        monkeypatch.setattr(_FakeSMTP, "sendmail", _sendmail)

    def _next(self, platform: str) -> Outcome:
        self.attempts.append(platform)
        script = self.script[platform]
        return script.pop(0) if script else "ok"

    @property
    def sent(self) -> dict[str, int]:
        """Number of sends per platform, however they ended."""
        return dict(Counter(self.attempts))


@dataclasses.dataclass(frozen=True)
class Row:
    """One publish record, for comparing it before and after."""

    status: str
    error: str | None
    post_id: str | None
    leased_at: datetime
    finished_at: datetime | None


class RecordDb:
    """The publish records on a SQLite file; ``record_queries`` lists the statements that touched them."""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self.factory = factory
        self.record_queries: list[str] = []

    async def _execute(self, statement: Any) -> None:
        async with self.factory() as session:
            await session.execute(statement)
            await session.commit()

    async def seed(
        self,
        key: str,
        platform: str,
        status: str,
        *,
        error: str | None = None,
        leased_ago: float = 3600.0,
        finished_ago: float | None = 3600.0,
        tenant: str = TENANT,
    ) -> None:
        """A row another run left behind, with its timestamps this many seconds ago (``None``: not set)."""
        now = datetime.now(UTC)
        async with self.factory() as session:
            session.add(
                PublishRecord(
                    tenant=tenant,
                    content_hash=key,
                    platform=platform,
                    status=status,
                    error=error,
                    leased_at=now - timedelta(seconds=leased_ago),
                    finished_at=None if finished_ago is None else now - timedelta(seconds=finished_ago),
                )
            )
            await session.commit()

    async def update(self, key: str, platform: str, tenant: str = TENANT, **values: Any) -> None:
        """Change a row the way another process would."""
        await self._execute(
            sa_update(PublishRecord)
            .where(
                PublishRecord.tenant == tenant,
                PublishRecord.content_hash == key,
                PublishRecord.platform == platform,
            )
            .values(**values)
        )

    async def table(self) -> dict[tuple[str, str, str], Row]:
        """The whole table by (tenant, content hash, platform)."""
        async with self.factory() as session:
            rows = (await session.execute(select(PublishRecord))).scalars().all()
        return {
            (r.tenant, r.content_hash, r.platform): Row(r.status, r.error, r.post_id, r.leased_at, r.finished_at)
            for r in rows
        }

    async def rows(self, key: str, tenant: str = TENANT) -> dict[str, Row]:
        """The rows of one image, by platform."""
        return {p: row for (t, k, p), row in (await self.table()).items() if (t, k) == (tenant, key)}

    async def statuses(self, key: str, tenant: str = TENANT) -> dict[str, str]:
        return {platform: row.status for platform, row in (await self.rows(key, tenant)).items()}

    async def take_away(self) -> None:
        """From now on every statement on the publish records fails, as with an unreachable database."""
        await self._execute(text("ALTER TABLE pv2_publish_record RENAME TO pv2_taken_away"))

    async def give_back(self) -> None:
        await self._execute(text("ALTER TABLE pv2_taken_away RENAME TO pv2_publish_record"))


@asynccontextmanager
async def record_db(tmp_path: Path) -> AsyncIterator[RecordDb]:
    """A SQLite file with every table; a file, so that two connections see the same rows."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publish.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    db = RecordDb(async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession))

    def _note(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if "pv2_publish_record" in statement:
            db.record_queries.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _note)
    try:
        yield db
    finally:
        await engine.dispose()


class PublishApp:
    """The running app, seen from outside: its bucket, its sends, its rows and an admin's requests."""

    def __init__(self, env: RealAppEnv, client: httpx.AsyncClient, outbox: Outbox, db: RecordDb | None) -> None:
        self.env = env
        self.client = client
        self.outbox = outbox
        self._db = db

    @property
    def db(self) -> RecordDb:
        assert self._db is not None, "this app runs without a database"
        return self._db

    @property
    def s3(self) -> FakeS3:
        return self.env.s3

    @property
    def service(self) -> Any:
        """The service the app answers with."""
        from publisher_v2.web.dependencies import get_service

        return get_service()

    @property
    def store(self) -> Any:
        return self.service._publish_store

    @property
    def ai_calls(self) -> int:
        return len(self.env.openai.calls)

    @property
    def files(self) -> set[str]:
        """The stored objects, by path under the image folder."""
        return {path.removeprefix(f"{IMAGE_FOLDER}/") for path in self.env.files}

    def etag(self, name: str = IMAGE) -> str:
        """The version of an image: the key of its publish rows."""
        return self.s3.etag(s3_key(name))

    async def seed(self, platform: str, status: str, name: str = IMAGE, **fields: Any) -> None:
        await self.db.seed(self.etag(name), platform, status, **fields)

    async def update(self, platform: str, name: str = IMAGE, **values: Any) -> None:
        await self.db.update(self.etag(name), platform, **values)

    async def rows(self, name: str = IMAGE) -> dict[str, Row]:
        return await self.db.rows(self.etag(name))

    async def statuses(self, name: str = IMAGE) -> dict[str, str]:
        return await self.db.statuses(self.etag(name))

    async def post_publish(self, name: str = IMAGE, **body: Any) -> httpx.Response:
        """Publish as the page does: with a caption for every platform, unless ``captions`` says otherwise."""
        payload = {"captions": CAPTIONS, **body}
        return await self.client.post(
            f"/api/images/{name}/publish", json={k: v for k, v in payload.items() if v is not ...}
        )

    async def publish(self, name: str = IMAGE, **body: Any) -> dict[str, Any]:
        """``post_publish`` for a request that is answered with 200."""
        response = await self.post_publish(name, **body)
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer

    async def delivery(self, name: str = IMAGE) -> Any:
        """The ``delivery`` field an admin gets when opening the image."""
        response = await self.client.get(f"/api/images/{name}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert "delivery" in body, "the image response has no delivery field yet"
        return body["delivery"]

    async def token(self, platform: str = "email", name: str = IMAGE) -> str:
        """The token of a platform that waits for a check, as the page gets it."""
        delivery = await self.delivery(name)
        assert delivery and platform in delivery, f"no delivery state of {platform}: {delivery}"
        assert delivery[platform]["status"] == "unconfirmed", delivery
        token = delivery[platform]["token"]
        assert isinstance(token, str) and token, delivery
        return token

    async def choose(self, choice: str, token: str, platform: str = "email", name: str = IMAGE) -> httpx.Response:
        """Press "It arrived" (``arrived``) or "Send again" (``send_again``)."""
        return await self.client.post(
            f"/api/images/{name}/delivery", json={"platform": platform, "choice": choice, "token": token}
        )


def statuses_of(answer: dict[str, Any]) -> dict[str, Any]:
    """Platform -> (status, retryable) of a publish response."""
    return {name: (result.get("status"), result.get("retryable")) for name, result in answer["results"].items()}


class LoopClock:
    """Moves the time of the running event loop forward, so that a timeout ends without waiting for it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        loop = asyncio.get_running_loop()
        real = loop.time
        self.ahead = 0.0
        monkeypatch.setattr(loop, "time", lambda: real() + self.ahead)
