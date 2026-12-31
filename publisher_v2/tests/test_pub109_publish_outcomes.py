"""PUB-109 (workflow and store): a post that may have been delivered is never sent again by itself.

Real ``WorkflowOrchestrator`` and real ``PublishStore`` on SQLite; storage, AI stage and publishers
are the fakes. The assertions look at two things: how often each platform was sent, and what its
row says, also in a later run after the lease has passed its TTL.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from caption_pipeline_fakes import BaseDummyAnalyzer, SidecarStorage, fake_image_bytes, make_app_config, stub_ai_service
from sqlalchemy import event, select
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.models import PublishResult, WorkflowResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.models import Base, PublishRecord
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.services.publishers.unavailable import UnavailablePublisher
from publisher_v2.utils import state

TENANT = "t1"
UNCONFIRMED = "delivery unconfirmed: check the platform before reposting"
#: Upper bound of every wait on an event; no test waits this long unless it fails.
WAIT = 10.0


def sha_of(filename: str) -> str:
    """The SHA-256 of the bytes ``_Library`` serves for ``filename``."""
    return hashlib.sha256(fake_image_bytes(filename)).hexdigest()


def content_hash_of(filename: str) -> str:
    """The content hash ``_Library`` lists for ``filename``; publish rows are keyed on it."""
    return f"content-{filename}"


# --- fakes ------------------------------------------------------------------------------------


class _Gate:
    """A point the code under test stops at until the test opens it."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()

    async def wait(self) -> None:
        self.entered.set()
        await asyncio.wait_for(self.opened.wait(), timeout=WAIT)


@dataclasses.dataclass(frozen=True)
class _Mark:
    platform: str
    status: str
    token: datetime | None


class _SpyStore(PublishStore):
    """The real store. Notes leases and marks, and runs ``before_mark`` ahead of the real mark."""

    def __init__(self, factory: async_sessionmaker[AsyncSession], engine: AsyncEngine) -> None:
        super().__init__(factory)
        self.engine = engine
        self.leases: dict[str, datetime] = {}
        self.marks: list[_Mark] = []
        self.before_mark: Callable[[str, str], Awaitable[None]] | None = None

    async def acquire_lease(
        self, tenant: str, content_hash: str, platforms: list[str], owned: dict[str, datetime] | None = None
    ) -> dict[str, datetime]:
        tokens = await super().acquire_lease(tenant, content_hash, platforms, owned=owned)
        self.leases.update(tokens)
        return tokens

    async def mark(
        self,
        tenant: str,
        content_hash: str,
        platform: str,
        status: str,
        post_id: str | None = None,
        error: str | None = None,
        lease_token: datetime | None = None,
    ) -> bool:
        self.marks.append(_Mark(platform, status, lease_token))
        if self.before_mark is not None:
            await self.before_mark(platform, status)
        return await super().mark(
            tenant, content_hash, platform, status, post_id=post_id, error=error, lease_token=lease_token
        )


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[_SpyStore]:
    # File-backed: a cancel inside a database call drops the connection, and with ``:memory:``
    # the replacement connection would be a new, empty database.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publish.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield _SpyStore(async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession), engine)
    await engine.dispose()


class _Library(SidecarStorage):
    """Images with distinct bytes; ``hashing=False`` gives the listing without content hashes."""

    def __init__(self, *images: str, hashing: bool = True) -> None:
        super().__init__(images=list(images) or ["a.jpg"])
        self._hashing = hashing
        self.downloads: list[str] = []
        self.sidecar_gate: _Gate | None = None

    def supports_content_hashing(self) -> bool:
        return self._hashing

    async def list_images_with_hashes(self, folder: str) -> list[tuple[str, str]]:
        return [(name, content_hash_of(name)) for name in self._images]

    async def download_image(self, folder: str, filename: str) -> bytes:
        self.downloads.append(filename)
        return await super().download_image(folder, filename)

    async def write_sidecar_text(self, folder: str, filename: str, text: str) -> None:
        if self.sidecar_gate is not None:
            await self.sidecar_gate.wait()
        await super().write_sidecar_text(folder, filename, text)


class _History:
    """Caption history: the texts saved, without the calls that saved nothing."""

    def __init__(self, gate: _Gate | None = None) -> None:
        self.saved: list[dict[str, str]] = []
        self._gate = gate

    async def save_captions_batch(self, *, captions_by_platform: dict[str, str], **_kwargs: Any) -> int:
        if self._gate is not None:
            await self._gate.wait()
        if captions_by_platform:
            self.saved.append(captions_by_platform)
        return len(captions_by_platform)


class _Drafts:
    """Caption drafts: the platforms whose draft was closed."""

    def __init__(self) -> None:
        self.closed: list[str] = []

    async def close_published(self, tenant: str, image: str, published: dict[str, str], **_kwargs: Any) -> None:
        self.closed.extend(published)


Behaviour = Callable[[str], Awaitable[PublishResult]]


class _Platform(Publisher):
    """Notes each image it is sent, then plays one outcome per call; the last one repeats.

    An outcome is ``"ok"``, ``"failed"``, ``"ambiguous"`` or a coroutine function.
    """

    def __init__(self, name: str, *outcomes: str | Behaviour, enabled: bool = True) -> None:
        self._name = name
        self._outcomes = outcomes or ("ok",)
        self._enabled = enabled
        self.sent: list[str] = []
        self.returned = asyncio.Event()

    @property
    def platform_name(self) -> str:
        return self._name

    def is_enabled(self) -> bool:
        return self._enabled

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        outcome = self._outcomes[min(len(self.sent), len(self._outcomes) - 1)]
        image = (context or {})["image_filename"]
        self.sent.append(image)
        result = await outcome(image) if callable(outcome) else self.result(outcome)
        self.returned.set()
        return result

    def result(self, outcome: str) -> PublishResult:
        if outcome == "ok":
            return PublishResult(success=True, platform=self._name, post_id=f"{self._name}-{len(self.sent)}")
        if outcome == "failed":
            return PublishResult(success=False, platform=self._name, error="scripted rejection")
        return PublishResult(success=False, platform=self._name, error=UNCONFIRMED, ambiguous=True)


class _InFlight:
    """A send that never returns by itself.

    With ``release`` it also refuses to stop when cancelled until that event is set.
    """

    def __init__(self, release: asyncio.Event | None = None) -> None:
        self.started = asyncio.Event()
        self._release = release

    async def __call__(self, image: str) -> PublishResult:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if self._release is not None:
                await self._release.wait()
            raise
        raise AssertionError("unreachable")


class _HidesTheCancel(_InFlight):
    """A send that answers its cancel with an ordinary error, as a client library may do."""

    async def __call__(self, image: str) -> PublishResult:
        try:
            return await super().__call__(image)
        except asyncio.CancelledError:
            raise RuntimeError("connection closed") from None


class _Analyzer(BaseDummyAnalyzer):
    """The AI stage, before anything is sent: fails at once, or hangs until it is cancelled."""

    def __init__(self, *, hangs: bool) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self._hangs = hangs

    async def analyze(self, url_or_bytes: str | bytes) -> Any:
        self.started.set()
        if self._hangs:
            await asyncio.Event().wait()
        raise RuntimeError("vision failed")


class _ListingOrder(random.Random):
    """Keeps the candidates in listing order, so the first image listed is the first candidate."""

    def shuffle(self, x: Any) -> None:
        return None


# --- helpers ----------------------------------------------------------------------------------


def _orchestrator(
    publishers: list[Publisher],
    storage: _Library,
    store: PublishStore | None,
    *,
    tenant: str = TENANT,
    analyzer: Any = None,
    **kwargs: Any,
) -> WorkflowOrchestrator:
    orchestrator = WorkflowOrchestrator(
        make_app_config(content={"archive": True}),
        storage,
        stub_ai_service(analyzer),
        publishers,
        tenant=tenant,
        publish_store=store,
        **kwargs,
    )
    orchestrator._flow_rng = _ListingOrder()
    return orchestrator


async def _rows(store: _SpyStore, key: str = content_hash_of("a.jpg")) -> dict[str, PublishRecord]:
    async with store._session_factory() as session:
        rows = (await session.execute(select(PublishRecord).where(PublishRecord.content_hash == key))).scalars().all()
    return {row.platform: row for row in rows}


async def _statuses(store: _SpyStore, key: str = content_hash_of("a.jpg")) -> dict[str, str]:
    return {platform: row.status for platform, row in (await _rows(store, key)).items()}


async def _all_rows(store: _SpyStore) -> list[tuple[Any, ...]]:
    async with store._session_factory() as session:
        return [tuple(row) for row in (await session.execute(select(*PublishRecord.__table__.columns))).all()]


async def _seed(store: _SpyStore, key: str, statuses: dict[str, str], tenant: str = TENANT) -> None:
    """Rows an earlier run left behind."""
    tokens = await store.acquire_lease(tenant, key, list(statuses))
    for platform, status in statuses.items():
        if status != "leased":
            await store.mark(tenant, key, platform, status, lease_token=tokens[platform])
    store.marks.clear()


async def _pass_the_ttl(store: _SpyStore, platform: str | None = None) -> None:
    """Age the leases past the TTL, as if a long time went by."""
    statement = sa_update(PublishRecord).values(leased_at=datetime.now(UTC) - timedelta(seconds=7200))
    if platform is not None:
        statement = statement.where(PublishRecord.platform == platform)
    async with store._session_factory() as session:
        await session.execute(statement)
        await session.commit()


async def _run_after_the_ttl(store: _SpyStore, publishers: list[Publisher], storage: _Library) -> WorkflowResult:
    """A restarted process publishes the same image by name, once every lease has gone stale."""
    store.before_mark = None
    await _pass_the_ttl(store)
    return await _orchestrator(publishers, storage, store).execute(select_filename="a.jpg")


async def _settle() -> None:
    """Let every task that can run do so. Loop turns, not time."""
    for _ in range(20):
        await asyncio.sleep(0)


async def _reaches(task: asyncio.Task[Any], reached: asyncio.Event, what: str) -> None:
    """Wait until ``reached`` is set; fail at once when the run ends without getting there."""
    waiter = asyncio.create_task(reached.wait())
    await asyncio.wait({task, waiter}, timeout=WAIT, return_when=asyncio.FIRST_COMPLETED)
    waiter.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiter
    assert reached.is_set(), f"the run never got to: {what}"


async def _assert_cancelled(task: asyncio.Task[Any]) -> None:
    await asyncio.wait({task}, timeout=WAIT)
    assert task.done(), "the cancelled run did not end"
    assert task.cancelled(), "the cancellation was swallowed"


async def _finish_leftovers(*tasks: asyncio.Task[Any]) -> None:
    """Await ``tasks`` and whatever a run left running, so nothing outlives the test."""
    others = (asyncio.all_tasks() | set(tasks)) - {asyncio.current_task()}
    if others:
        await asyncio.wait(others, timeout=WAIT)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _log_lines(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    found = []
    for record in caplog.records:
        with contextlib.suppress(ValueError):
            entry = json.loads(record.getMessage())
            if isinstance(entry, dict) and entry.get("message") == message:
                found.append(record)
    return found


def _posted() -> tuple[set[str], set[str]]:
    return state.load_posted()


POSTED_A = ({sha_of("a.jpg")}, {content_hash_of("a.jpg")})
NOTHING_POSTED: tuple[set[str], set[str]] = (set(), set())


# --- AC7, AC8: ambiguous results --------------------------------------------------------------


async def test_pub109_ambiguous_marked_unknown_and_not_resent(store: _SpyStore) -> None:
    """AC7: possibly delivered is ``unknown``: not archived, and never sent again."""
    telegram, email = _Platform("telegram"), _Platform("email", "ambiguous")
    storage = _Library()

    first = await _orchestrator([telegram, email], storage, store).execute()

    assert (await _statuses(store)) == {"telegram": "published", "email": "unknown"}
    assert (await _rows(store))["email"].error == UNCONFIRMED
    assert first.publish_results["email"].success is False
    assert first.publish_results["email"].ambiguous is True
    assert first.publish_results["telegram"].ambiguous is False
    assert (first.success, first.partial, first.archived, storage.archives) == (False, True, False, 0)
    assert _posted() == NOTHING_POSTED

    second = await _run_after_the_ttl(store, [telegram, email], storage)
    await _orchestrator([telegram, email], storage, store).execute()

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])
    assert second.archived is False
    assert (await _statuses(store))["email"] == "unknown"


async def test_pub109_ambiguous_without_store_recorded_posted() -> None:
    """AC8: without a store the whole image counts as posted, the failed platform included."""
    telegram, email = _Platform("telegram", "ambiguous"), _Platform("email", "failed")
    storage = _Library()
    orchestrator = _orchestrator([telegram, email], storage, None)

    first = await orchestrator.execute()

    assert first.archived is False
    assert _posted() == POSTED_A
    automatic = await orchestrator.execute()
    by_name = await orchestrator.execute(select_filename="a.jpg")
    assert automatic.error == "No new images to post (all duplicates)"
    assert by_name.error == "Already published: a.jpg"
    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])


@pytest.mark.parametrize("with_store", [True, False], ids=["store", "no-store"])
async def test_pub109_publish_timeout_is_ambiguous(store: _SpyStore, with_store: bool) -> None:
    """Classification table: the workflow's own timeout is ambiguous and keeps its error text.

    PUB-110 added ``recorded`` and ``skipped``: the outcome was stored (or there is no store to lose it),
    and the claim did not skip the platform.
    """
    email = _Platform("email", _InFlight())
    storage = _Library()
    orchestrator = _orchestrator(
        [email], storage, store if with_store else None, settings=RuntimeSettings(publish_timeout_seconds=0.05)
    )

    result = await orchestrator.execute()

    assert dataclasses.asdict(result.publish_results["email"]) == {
        "success": False,
        "platform": "email",
        "post_id": None,
        "error": "publish timeout",
        "ambiguous": True,
        "recorded": True,
        "skipped": None,
    }
    if with_store:
        assert (await _statuses(store)) == {"email": "unknown"}
        assert _posted() == NOTHING_POSTED
    else:
        assert _posted() == POSTED_A
    await orchestrator.execute(select_filename="a.jpg")
    assert email.sent == ["a.jpg"]


async def test_pub109_cancel_inside_one_publisher_is_ambiguous_other_escapes_fail(store: _SpyStore) -> None:
    """A publisher task that ends cancelled may have delivered; any other escaping error stays failed."""

    async def _cancelled_inside(image: str) -> PublishResult:
        raise asyncio.CancelledError

    async def _escapes(image: str) -> PublishResult:
        raise ConnectionError("boom")

    telegram, email = _Platform("telegram", _cancelled_inside), _Platform("email", _escapes, "ok")
    storage = _Library()

    result = await _orchestrator([telegram, email], storage, store).execute()

    assert (await _statuses(store)) == {"telegram": "unknown", "email": "failed"}
    assert result.publish_results["telegram"].ambiguous is True
    assert result.publish_results["email"].ambiguous is False

    await _run_after_the_ttl(store, [telegram, email], storage)

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg", "a.jpg"])


async def test_pub109_timeout_hidden_by_the_publisher_is_still_ambiguous(store: _SpyStore) -> None:
    """A publisher that answers the cancel of its timeout with its own error may have delivered."""
    email = _Platform("email", _HidesTheCancel())
    storage = _Library()
    settings = RuntimeSettings(publish_timeout_seconds=0.05)

    result = await _orchestrator([email], storage, store, settings=settings).execute()

    row = (await _rows(store))["email"]
    assert (row.status, row.error) == ("unknown", "publish timeout")
    assert result.publish_results["email"].ambiguous is True

    await _run_after_the_ttl(store, [email], storage)
    assert email.sent == ["a.jpg"]


# --- AC9: overlapping runs --------------------------------------------------------------------


async def test_pub109_overlapping_runs_keep_own_lease_tokens(store: _SpyStore) -> None:
    """AC9: two images at once on one orchestrator; each row ends with its own run's result."""
    both_sending = asyncio.Event()
    sending: set[str] = set()

    def _by_image(name: str, good: str) -> _Platform:
        async def _send(image: str) -> PublishResult:
            sending.add(image)
            if sending == {"a.jpg", "b.jpg"}:
                both_sending.set()
            await asyncio.wait_for(both_sending.wait(), timeout=WAIT)
            return platform.result("ok" if image == good or len(platform.sent) > 2 else "failed")

        platform = _Platform(name, _send)
        return platform

    telegram, email = _by_image("telegram", "a.jpg"), _by_image("email", "b.jpg")
    orchestrator = _orchestrator([telegram, email], _Library("a.jpg", "b.jpg"), store)

    await asyncio.gather(orchestrator.execute(select_filename="a.jpg"), orchestrator.execute(select_filename="b.jpg"))

    assert (await _statuses(store, content_hash_of("a.jpg"))) == {"telegram": "published", "email": "failed"}
    assert (await _statuses(store, content_hash_of("b.jpg"))) == {"telegram": "failed", "email": "published"}

    await _pass_the_ttl(store)
    await orchestrator.execute(select_filename="a.jpg")
    await orchestrator.execute(select_filename="b.jpg")

    assert (sorted(telegram.sent), sorted(email.sent)) == (["a.jpg", "b.jpg", "b.jpg"], ["a.jpg", "a.jpg", "b.jpg"])


# --- AC10: sidecar ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("email_outcome", "email_row"),
    [("failed", "failed"), ("ambiguous", "unknown")],
    ids=["retry-fails-again", "retry-owns-no-lease"],
)
async def test_pub109_sidecar_untouched_when_nothing_sent(store: _SpyStore, email_outcome: str, email_row: str) -> None:
    """AC10: caption text that was never sent does not reach the sidecar."""
    telegram, email = _Platform("telegram"), _Platform("email", email_outcome)
    storage, history = _Library(), _History()
    orchestrator = _orchestrator([telegram, email], storage, store, caption_store=history)
    await orchestrator.execute(select_filename="a.jpg", caption_override="the first text")
    after_first = storage.sidecars["a.jpg"]
    assert "the first text" in after_first

    await orchestrator.execute(select_filename="a.jpg", caption_override="the second text")

    assert storage.sidecars["a.jpg"] == after_first
    assert (await _statuses(store)) == {"telegram": "published", "email": email_row}
    assert telegram.sent == ["a.jpg"]
    assert history.saved == [{"telegram": "the first text"}]


async def test_pub109_ambiguous_only_run_updates_sidecar_but_not_history(store: _SpyStore) -> None:
    """AC10: the text may be out there, so the sidecar has it; history and drafts stay success-only."""
    storage, history, drafts = _Library(), _History(), _Drafts()
    orchestrator = _orchestrator(
        [_Platform("email", "ambiguous")], storage, store, caption_store=history, caption_draft_store=drafts
    )

    await orchestrator.execute(select_filename="a.jpg", caption_override="maybe delivered")

    assert "maybe delivered" in storage.sidecars.get("a.jpg", "")
    assert (history.saved, drafts.closed) == ([], [])


# --- AC11, AC12: selection --------------------------------------------------------------------

# How the listing works, and which hash the rows of the held-back images carry.
_BRANCHES = pytest.mark.parametrize(
    ("hashing", "key_of"),
    [(True, content_hash_of), (True, sha_of), (False, sha_of)],
    ids=["hashing-by-content-hash", "hashing-by-sha256", "legacy-by-sha256"],
)


@_BRANCHES
async def test_pub109_selection_skips_unknown_blocked_image(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, key_of: Callable[[str], str]
) -> None:
    """AC11: held-back images are passed over, with one warning that links each to its hash."""
    await _seed(store, key_of("a.jpg"), {"telegram": "unknown", "email": "published"})
    await _seed(store, key_of("b.jpg"), {"telegram": "unknown", "email": "unknown"})
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library("a.jpg", "b.jpg", "c.jpg", hashing=hashing)
    # A platform that is switched off has no say in it.
    publishers: list[Publisher] = [telegram, email, _Platform("instagram", enabled=False)]

    result = await _orchestrator(publishers, storage, store).execute()

    assert result.image_name == "c.jpg"
    assert (telegram.sent, email.sent) == (["c.jpg"], ["c.jpg"])
    if key_of is content_hash_of:
        assert storage.downloads == ["c.jpg"]
    lines = _log_lines(caplog, "selection_skipped_unconfirmed")
    assert [line.levelno for line in lines] == [logging.WARNING]
    text = lines[0].getMessage()
    for skipped in ("a.jpg", "b.jpg"):
        assert skipped in text
        assert key_of(skipped) in text
    assert "c.jpg" not in text


@pytest.mark.parametrize("hashing", [True, False], ids=["hashing", "legacy"])
async def test_pub109_blocked_image_selected_by_name_reports_the_platforms(store: _SpyStore, hashing: bool) -> None:
    """AC11: choosing a held-back image by name still says which platforms block it.

    Passes before the fix as well: it guards against applying the new skip to a named image.
    """
    key = content_hash_of("a.jpg") if hashing else sha_of("a.jpg")
    await _seed(store, key, {"telegram": "unknown", "email": "published"})
    telegram, email = _Platform("telegram"), _Platform("email")

    result = await _orchestrator([telegram, email], _Library("a.jpg", "b.jpg", hashing=hashing), store).execute(
        select_filename="a.jpg"
    )

    assert (result.image_name, result.error) == ("a.jpg", None)
    assert result.publish_results["telegram"].error == "publish lease unavailable (in progress or unknown state)"
    assert result.publish_results["email"].success is True
    assert (telegram.sent, email.sent) == ([], [])


@_BRANCHES
async def test_pub109_nothing_left_but_blocked_images_names_the_count(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, key_of: Callable[[str], str]
) -> None:
    """AC11: the error counts the held-back images, and known images are not downloaded for it."""
    await _seed(store, key_of("a.jpg"), {"telegram": "unknown"})
    await _seed(store, key_of("b.jpg"), {"telegram": "unknown"})
    state.save_posted(sha_of("posted.jpg"), content_hash_of("posted.jpg"))
    telegram = _Platform("telegram")
    storage = _Library("a.jpg", "posted.jpg", "b.jpg", hashing=hashing)

    result = await _orchestrator([telegram], storage, store).execute()

    assert result.success is False
    assert result.error == "No new images to post (2 awaiting a delivery check)"
    assert telegram.sent == []
    if key_of is content_hash_of:
        assert storage.downloads == []
    assert len(_log_lines(caplog, "selection_skipped_unconfirmed")) == 1


@pytest.mark.parametrize("unavailable", [False, True], ids=["available", "unavailable"])
async def test_pub109_new_platform_or_other_tenant_is_not_blocked(store: _SpyStore, unavailable: bool) -> None:
    """AC11: only this tenant's rows count, and only when every enabled platform is covered."""
    await _seed(store, content_hash_of("a.jpg"), {"telegram": "unknown"})
    storage = _Library("a.jpg", "b.jpg")
    telegram, email = _Platform("telegram"), _Platform("email")

    preview = await _orchestrator([telegram], storage, store).execute(preview_mode=True)
    assert preview.image_name == "b.jpg", "the image held back for the only platform was not skipped"

    other_tenant = await _orchestrator([telegram], storage, store, tenant="t2").execute(preview_mode=True)
    assert other_tenant.image_name == "a.jpg"

    added: Publisher = UnavailablePublisher("email") if unavailable else email
    result = await _orchestrator([telegram, added], storage, store).execute()
    assert result.image_name == "a.jpg"
    assert telegram.sent == []
    assert email.sent == ([] if unavailable else ["a.jpg"])


async def test_pub109_blocked_hashes_rule(store: _SpyStore) -> None:
    """The store query: every platform asked for is published or unknown; True when one is unknown.

    PUB-054 made the query also name the images that are published everywhere (False).
    """
    await _seed(store, "all-unknown", {"telegram": "unknown", "email": "unknown"})
    await _seed(store, "mixed", {"telegram": "published", "email": "unknown"})
    await _seed(store, "all-published", {"telegram": "published", "email": "published"})
    await _seed(store, "one-failed", {"telegram": "unknown", "email": "failed"})
    await _seed(store, "one-leased", {"telegram": "unknown", "email": "leased"})
    await _seed(store, "one-missing", {"telegram": "unknown"})
    await _seed(store, "other-tenant", {"telegram": "unknown", "email": "unknown"}, tenant="t2")

    assert hasattr(store, "closed_hashes"), "PublishStore.closed_hashes does not exist"
    assert await store.closed_hashes(TENANT, ["telegram", "email"]) == {
        "all-unknown": True,
        "mixed": True,
        "all-published": False,
    }
    assert await store.closed_hashes(TENANT, ["telegram"]) == {
        "all-unknown": True,
        "mixed": False,
        "all-published": False,
        "one-failed": True,
        "one-leased": True,
        "one-missing": True,
    }
    assert await store.closed_hashes(TENANT, []) == {}


@pytest.mark.parametrize("failure", ["raises", "hangs"])
async def test_pub109_selection_survives_store_query_failure(
    store: _SpyStore, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """AC12: selection goes on without the answer, and the claim still refuses to send."""
    await _seed(store, content_hash_of("a.jpg"), {"telegram": "unknown"})
    queries: list[tuple[str, list[str]]] = []

    async def _broken(_store: PublishStore, tenant: str, platforms: list[str]) -> dict[str, bool]:
        queries.append((tenant, list(platforms)))
        if failure == "hangs":
            await asyncio.Event().wait()
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(PublishStore, "closed_hashes", _broken, raising=False)
    telegram = _Platform("telegram")
    orchestrator = _orchestrator(
        [telegram], _Library("a.jpg", "b.jpg"), store, settings=RuntimeSettings(publish_claim_timeout_seconds=1.0)
    )

    result = await asyncio.wait_for(orchestrator.execute(), timeout=WAIT)

    assert queries == [(TENANT, ["telegram"])]
    assert result.image_name == "a.jpg"
    assert result.publish_results["telegram"].success is False
    assert telegram.sent == []

    async def _down(*_args: Any, **_kwargs: Any) -> set[str]:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(PublishStore, "posted_platforms", _down)
    closed = await asyncio.wait_for(orchestrator.execute(), timeout=WAIT)
    assert closed.error == "publish_store_unavailable"
    assert telegram.sent == []


# --- AC13, AC14 -------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [{"preview_mode": True}, {"dry_publish": True}], ids=["preview", "dry-run"])
async def test_pub109_preview_and_dry_run_unchanged(store: _SpyStore, mode: dict[str, bool]) -> None:
    """AC13: nothing is sent or written, and the image shown is the one a real run would take."""
    await _seed(store, content_hash_of("a.jpg"), {"telegram": "unknown"})
    before = await _all_rows(store)
    writes: list[str] = []

    def _note_write(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        if not statement.lstrip().upper().startswith(("SELECT", "PRAGMA")):
            writes.append(statement)

    event.listen(store.engine.sync_engine, "before_cursor_execute", _note_write)
    telegram = _Platform("telegram")
    storage = _Library("a.jpg", "b.jpg")
    orchestrator = _orchestrator([telegram], storage, store)

    shown = await orchestrator.execute(**mode)
    await orchestrator.execute(select_filename="b.jpg", **mode)

    assert telegram.sent == []
    assert writes == []
    assert (await _all_rows(store)) == before
    assert _posted() == NOTHING_POSTED
    assert (storage.sidecars, storage.archives) == ({}, 0)
    assert shown.image_name == "b.jpg"


async def test_pub109_certain_failure_still_retried(store: _SpyStore) -> None:
    """AC14: a certain failure is sent again by the next run, straight away.

    Passes before the fix as well: it guards against holding back more than the ambiguous results.
    """
    telegram, email = _Platform("telegram"), _Platform("email", "failed", "ok")
    storage = _Library("a.jpg", "b.jpg")
    orchestrator = _orchestrator([telegram, email], storage, store)

    await orchestrator.execute()
    assert (await _statuses(store)) == {"telegram": "published", "email": "failed"}

    second = await orchestrator.execute()

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg", "a.jpg"])
    assert (await _statuses(store)) == {"telegram": "published", "email": "published"}
    assert (second.success, second.archived) == (True, True)


# --- AC16: cancel while sending ---------------------------------------------------------------


async def test_pub109_cancel_during_send_marks_in_flight_unknown(store: _SpyStore) -> None:
    """AC16: what had returned keeps its own result, what had not is ``unknown``; nothing is sent twice."""
    in_flight = _InFlight()
    telegram, email = _Platform("telegram"), _Platform("email", "failed", "ok")
    instagram = _Platform("instagram", in_flight)
    publishers: list[Publisher] = [telegram, email, instagram]
    storage, history = _Library(), _History()
    task = asyncio.create_task(
        _orchestrator(publishers, storage, store, caption_store=history).execute(
            select_filename="a.jpg", caption_override="operator text"
        )
    )
    for reached in (in_flight.started, telegram.returned, email.returned):
        await _reaches(task, reached, "sending on every platform")
    await _settle()

    task.cancel()
    await _assert_cancelled(task)

    rows = await _rows(store)
    assert {p: r.status for p, r in rows.items()} == {
        "telegram": "published",
        "email": "failed",
        "instagram": "unknown",
    }
    assert rows["telegram"].post_id == "telegram-1"
    assert _posted() == NOTHING_POSTED
    assert (storage.sidecars, history.saved, storage.archives) == ({}, [], 0)

    await _run_after_the_ttl(store, publishers, storage)

    assert (telegram.sent, email.sent, instagram.sent) == (["a.jpg"], ["a.jpg", "a.jpg"], ["a.jpg"])


@pytest.mark.parametrize("returned", ["ok", "failed"])
async def test_pub109_cancel_during_send_without_store_recorded_posted(returned: str) -> None:
    """AC16: without a store one send in flight is enough to keep the image from going out again."""
    in_flight = _InFlight()
    telegram, email = _Platform("telegram", returned), _Platform("email", in_flight)
    orchestrator = _orchestrator([telegram, email], _Library(), None)
    task = asyncio.create_task(orchestrator.execute())
    for reached in (in_flight.started, telegram.returned):
        await _reaches(task, reached, "sending on every platform")
    await _settle()

    task.cancel()
    await _assert_cancelled(task)

    assert _posted() == POSTED_A
    await orchestrator.execute()
    await orchestrator.execute(select_filename="a.jpg")
    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])


async def test_pub109_repeated_cancel_still_records_outcomes(store: _SpyStore) -> None:
    """AC16: further cancels while the outcomes are being recorded do not stop that."""
    in_flight, recording = _InFlight(), _Gate()
    telegram, email = _Platform("telegram"), _Platform("email", in_flight)
    task = asyncio.create_task(_orchestrator([telegram, email], _Library(), store).execute())
    for reached in (in_flight.started, telegram.returned):
        await _reaches(task, reached, "sending on every platform")
    await _settle()

    async def _hold(_platform: str, _status: str) -> None:
        await recording.wait()

    store.before_mark = _hold
    task.cancel()
    await _reaches(task, recording.entered, "recording the outcomes after the cancel")
    for _ in range(2):
        task.cancel()
        await _settle()
    assert not task.done(), "a further cancel cut the recording short"
    recording.opened.set()

    await _assert_cancelled(task)
    assert (await _statuses(store)) == {"telegram": "published", "email": "unknown"}


async def test_pub109_hanging_mark_does_not_hold_a_cancelled_run(store: _SpyStore) -> None:
    """AC16: recording after a cancel is limited by the claim timeout; the rows are safe without it."""
    in_flight, recording = _InFlight(), _Gate()
    telegram, email = _Platform("telegram"), _Platform("email", in_flight)
    publishers: list[Publisher] = [telegram, email]
    storage = _Library()
    settings = RuntimeSettings(publish_claim_timeout_seconds=1.0)
    task = asyncio.create_task(_orchestrator(publishers, storage, store, settings=settings).execute())
    for reached in (in_flight.started, telegram.returned):
        await _reaches(task, reached, "sending on every platform")
    await _settle()

    async def _hang(_platform: str, _status: str) -> None:
        await recording.wait()

    store.before_mark = _hang
    task.cancel()
    try:
        await _reaches(task, recording.entered, "recording the outcomes after the cancel")
        await asyncio.wait({task}, timeout=5)  # well over the limit, well under the gate's own
        assert task.done(), "a hanging mark held the cancelled run past publish_claim_timeout_seconds"
        assert task.cancelled()
        assert (await _statuses(store)) == {"telegram": "unknown", "email": "unknown"}
    finally:
        recording.opened.set()
        await _finish_leftovers(task)

    await _run_after_the_ttl(store, publishers, storage)
    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])


async def test_pub109_publisher_slow_to_stop_does_not_hold_a_cancelled_run(store: _SpyStore) -> None:
    """AC16: the limit starts at the cancel, so it also covers waiting for the publishers to stop.

    A publisher that closes its client while it is being cancelled is such a case.
    """
    release = asyncio.Event()
    in_flight = _InFlight(release)
    telegram, email = _Platform("telegram"), _Platform("email", in_flight)
    settings = RuntimeSettings(publish_claim_timeout_seconds=1.0)
    task = asyncio.create_task(_orchestrator([telegram, email], _Library(), store, settings=settings).execute())
    for reached in (in_flight.started, telegram.returned):
        await _reaches(task, reached, "sending on every platform")
    await _settle()

    task.cancel()
    try:
        await asyncio.wait({task}, timeout=5)
        assert task.done(), "a publisher that would not stop held the cancelled run"
        assert task.cancelled()
        statuses = await _statuses(store)
        assert statuses["email"] == "unknown"
        # The time may have run out before the result was written; the row is then still safe.
        assert statuses["telegram"] in {"published", "unknown"}
    finally:
        release.set()
        await _finish_leftovers(task)


async def test_pub109_cancel_hidden_by_the_publisher_is_still_unknown(store: _SpyStore) -> None:
    """AC16: a publisher that answers the cancel of the run with its own error may have delivered."""
    in_flight = _HidesTheCancel()
    email = _Platform("email", in_flight)
    storage = _Library()
    task = asyncio.create_task(_orchestrator([email], storage, store).execute())
    await _reaches(task, in_flight.started, "sending")

    task.cancel()
    await _assert_cancelled(task)

    assert (await _statuses(store)) == {"email": "unknown"}
    await _run_after_the_ttl(store, [email], storage)
    assert email.sent == ["a.jpg"]


# --- AC17: cancel after sending ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "with_store", "email_outcome"),
    [
        ("mark", True, "failed"),
        ("mark", True, "ok"),
        ("sidecar", True, "ok"),
        ("history", True, "ok"),
        ("sidecar", False, "failed"),
        ("history", False, "failed"),
    ],
    ids=lambda value: {True: "store", False: "no-store"}.get(value, value) if isinstance(value, bool) else value,
)
async def test_pub109_cancel_after_send_still_records_outcomes(
    store: _SpyStore, step: str, with_store: bool, email_outcome: str
) -> None:
    """AC17: once everything was sent, a cancel at any later step loses no outcome."""
    gate = _Gate()
    telegram, email = _Platform("telegram"), _Platform("email", email_outcome, "ok")
    publishers: list[Publisher] = [telegram, email]
    storage, history = _Library(), _History(gate if step == "history" else None)
    if step == "sidecar":
        storage.sidecar_gate = gate

    async def _hold_results(_platform: str, status: str) -> None:
        if step == "mark" and status != "unknown":
            await gate.wait()

    store.before_mark = _hold_results
    task = asyncio.create_task(
        _orchestrator(publishers, storage, store if with_store else None, caption_store=history).execute(
            select_filename="a.jpg", caption_override="operator text"
        )
    )
    await _reaches(task, gate.entered, step)

    task.cancel()
    await _settle()
    if step == "mark":
        gate.opened.set()  # otherwise the cancel itself has to end the step
    await _assert_cancelled(task)

    all_ok = email_outcome == "ok"
    if with_store:
        assert (await _statuses(store)) == {"telegram": "published", "email": "published" if all_ok else "failed"}
    # With a store only a fully published image enters the posted set.
    assert _posted() == (POSTED_A if all_ok or not with_store else NOTHING_POSTED)
    assert (history.saved, storage.archives) == ([], 0)

    storage.sidecar_gate = None
    if with_store:
        await _run_after_the_ttl(store, publishers, storage)
    else:
        await _orchestrator(publishers, storage, None).execute(select_filename="a.jpg")
    assert telegram.sent == ["a.jpg"]
    assert email.sent == (["a.jpg", "a.jpg"] if with_store and not all_ok else ["a.jpg"])


# --- AC18: the row is safe before the send ----------------------------------------------------


async def test_pub109_row_is_unknown_before_the_publisher_is_called(store: _SpyStore) -> None:
    """AC18: read from the database by the publisher itself, with the lease token of this run."""
    seen: dict[str, tuple[str, datetime, str | None]] = {}

    def _looks_at_its_row(name: str) -> _Platform:
        async def _look(_image: str) -> PublishResult:
            row = (await _rows(store))[name]
            seen[name] = (row.status, _utc(row.leased_at), row.error)
            return platform.result("ok")

        platform = _Platform(name, _look)
        return platform

    publishers: list[Publisher] = [
        _looks_at_its_row("telegram"),
        _looks_at_its_row("email"),
        UnavailablePublisher("instagram"),
    ]

    await _orchestrator(publishers, _Library(), store).execute()

    not_recorded = "send started; outcome not recorded"
    assert seen == {
        "telegram": ("unknown", store.leases["telegram"], not_recorded),
        "email": ("unknown", store.leases["email"], not_recorded),
    }
    rows = await _rows(store)
    assert {p: (r.status, r.error) for p, r in rows.items()} == {
        "telegram": ("published", None),
        "email": ("published", None),
        "instagram": ("failed", rows["instagram"].error),
    }
    # The unavailable platform sends nothing, so its row is never put on hold.
    by_platform = {p: [m.status for m in store.marks if m.platform == p] for p in rows}
    assert by_platform == {
        "telegram": ["unknown", "published"],
        "email": ["unknown", "published"],
        "instagram": ["failed"],
    }
    assert all(m.token == store.leases[m.platform] for m in store.marks)


async def test_pub109_killed_run_is_not_resent_after_the_ttl(store: _SpyStore) -> None:
    """AC18: a run that dies once it started sending never leads to a second send.

    The kill is simulated: only the first mark of each platform gets through, as if the process
    was gone before it could record anything else.
    """
    marked: set[str] = set()

    async def _dead_after_the_first(platform: str, _status: str) -> None:
        if platform in marked:
            raise RuntimeError("the process is gone")
        marked.add(platform)

    store.before_mark = _dead_after_the_first
    telegram, email = _Platform("telegram"), _Platform("email", "failed")
    publishers: list[Publisher] = [telegram, email]
    storage = _Library()
    await _orchestrator(publishers, storage, store).execute()

    assert (await _statuses(store)) == {"telegram": "unknown", "email": "unknown"}

    result = await _run_after_the_ttl(store, publishers, storage)

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])
    assert result.success is False
    assert (await _statuses(store)) == {"telegram": "unknown", "email": "unknown"}


# --- AC19: no send without the mark -----------------------------------------------------------


@pytest.mark.parametrize("why", ["mark-raises", "lease-reclaimed"])
async def test_pub109_no_send_when_the_first_mark_fails(store: _SpyStore, why: str) -> None:
    """AC19: that platform is not sent, the other one is; it goes out later, when that is safe."""
    rival = PublishStore(store._session_factory)
    rival_token: dict[str, datetime] = {}
    interfered = False

    async def _interfere(platform: str, _status: str) -> None:
        nonlocal interfered
        if platform != "telegram" or interfered:
            return
        interfered = True
        if why == "mark-raises":
            raise RuntimeError("database unavailable")
        await _pass_the_ttl(store, "telegram")
        rival_token.update(await rival.acquire_lease(TENANT, content_hash_of("a.jpg"), ["telegram"]))

    store.before_mark = _interfere
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library()
    orchestrator = _orchestrator([telegram, email], storage, store)

    first = await orchestrator.execute()

    assert (telegram.sent, email.sent) == ([], ["a.jpg"])
    assert first.publish_results["telegram"].success is False
    assert first.publish_results["telegram"].ambiguous is False
    assert first.publish_results["telegram"].error
    assert first.publish_results["email"].success is True
    assert (first.partial, first.archived) == (True, False)

    if why == "lease-reclaimed":
        row = (await _rows(store))["telegram"]
        assert (row.status, _utc(row.leased_at)) == ("leased", rival_token["telegram"]), "the other run's row changed"
        await orchestrator.execute(select_filename="a.jpg")
        assert telegram.sent == [], "sent while the other run holds the lease"
        assert await rival.mark(
            TENANT, content_hash_of("a.jpg"), "telegram", "failed", lease_token=rival_token["telegram"]
        )

    last = await orchestrator.execute(select_filename="a.jpg")

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])
    assert last.success is True
    assert (await _statuses(store)) == {"telegram": "published", "email": "published"}


async def test_pub109_cancel_before_the_send_sends_nothing(store: _SpyStore) -> None:
    """A cancel during the marks before the send: nothing goes out and no row stays ``leased``."""
    gate = _Gate()

    async def _hold(_platform: str, _status: str) -> None:
        await gate.wait()

    store.before_mark = _hold
    telegram, email = _Platform("telegram"), _Platform("email")
    task = asyncio.create_task(_orchestrator([telegram, email], _Library(), store).execute())
    await _reaches(task, gate.entered, "a mark")

    task.cancel()
    await _settle()
    gate.opened.set()
    await _assert_cancelled(task)

    assert (telegram.sent, email.sent) == ([], [])
    assert "leased" not in (await _statuses(store)).values()


async def test_pub109_cancel_during_the_release_after_an_error_propagates(store: _SpyStore) -> None:
    """The first cancel lands while a failed run gives its lease back: both must still happen."""
    releasing = _Gate()

    async def _hold(_platform: str, _status: str) -> None:
        await releasing.wait()

    store.before_mark = _hold
    telegram = _Platform("telegram")
    orchestrator = _orchestrator([telegram], _Library(), store, analyzer=_Analyzer(hangs=False))
    task = asyncio.create_task(orchestrator.execute())
    await _reaches(task, releasing.entered, "the lease release")

    task.cancel()
    await _settle()
    assert not task.done(), "the cancel cut the release short"
    releasing.opened.set()

    await _assert_cancelled(task)
    assert (await _statuses(store)) == {"telegram": "failed"}
    assert telegram.sent == []


async def test_pub109_hanging_release_does_not_hold_a_run_cancelled_early(store: _SpyStore) -> None:
    """A cancel in the AI stage starts the limit, so a hanging lease release cannot hold the run."""
    releasing = _Gate()

    async def _hang(_platform: str, _status: str) -> None:
        await releasing.wait()

    store.before_mark = _hang
    analyzer = _Analyzer(hangs=True)
    telegram = _Platform("telegram")
    storage = _Library()
    settings = RuntimeSettings(publish_claim_timeout_seconds=1.0)
    task = asyncio.create_task(
        _orchestrator([telegram], storage, store, analyzer=analyzer, settings=settings).execute()
    )
    await _reaches(task, analyzer.started, "the AI stage")

    task.cancel()
    try:
        await _reaches(task, releasing.entered, "the lease release")
        await asyncio.wait({task}, timeout=5)  # well over the limit, well under the gate's own
        assert task.done(), "a hanging release held the cancelled run past publish_claim_timeout_seconds"
        assert task.cancelled()
    finally:
        releasing.opened.set()
        await _finish_leftovers(task)

    assert telegram.sent == []
    await _run_after_the_ttl(store, [telegram], storage)
    assert telegram.sent == ["a.jpg"], "nothing was sent, so a later run has to send it"


async def test_pub109_caption_error_for_one_platform_leaves_nothing_unrecorded(
    store: _SpyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error while preparing the second platform must not let the first post go out unrecorded."""
    from publisher_v2.core import workflow

    real_format = workflow.format_caption

    def _fails_for_email(platform: str, *args: Any, **kwargs: Any) -> str:
        if platform == "email":
            raise ValueError("no text for this platform")
        return real_format(platform, *args, **kwargs)

    telegram, email = _Platform("telegram"), _Platform("email")
    orchestrator = _orchestrator([telegram, email], _Library(), store)
    # Fault injection only: no input is known to make the real function raise.
    with monkeypatch.context() as patch:
        patch.setattr(workflow, "format_caption", _fails_for_email)
        with contextlib.suppress(ValueError):
            await orchestrator.execute()
    await _settle()

    sent_first = list(telegram.sent)
    statuses = await _statuses(store)
    assert "leased" not in statuses.values(), "a row was left for the TTL"
    assert statuses["telegram"] == ("published" if sent_first else "failed")

    await orchestrator.execute(select_filename="a.jpg")

    assert (telegram.sent, email.sent) == (["a.jpg"], ["a.jpg"])


async def test_pub109_slow_marks_are_not_cut_short_in_a_normal_run(store: _SpyStore) -> None:
    """The claim timeout limits recording only after a cancel, never in a normal run.

    Passes before the fix as well: it guards against putting that limit on every mark.
    """

    async def _slow(_platform: str, _status: str) -> None:
        await asyncio.sleep(1.2)

    store.before_mark = _slow
    telegram, email = _Platform("telegram"), _Platform("email", "failed")
    settings = RuntimeSettings(publish_claim_timeout_seconds=1.0)

    await _orchestrator([telegram, email], _Library(), store, settings=settings).execute()

    assert (await _statuses(store)) == {"telegram": "published", "email": "failed"}


async def test_pub109_platform_without_a_token_is_never_marked(
    store: _SpyStore, caplog: pytest.LogCaptureFixture
) -> None:
    """A mark without a lease token would be unfenced, so it is refused with a warning."""
    key = content_hash_of("a.jpg")
    await _seed(store, key, {"telegram": "leased"})
    caplog.clear()

    landed = await _orchestrator([], _Library(), store)._mark_publish(key, "telegram", "failed", {})

    assert landed is False
    assert store.marks == []
    assert (await _statuses(store)) == {"telegram": "leased"}
    assert [r for r in caplog.records if r.levelno == logging.WARNING]
