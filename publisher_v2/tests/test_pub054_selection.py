"""PUB-054: an automatic run posts something new, or ends as ``nothing_left_to_publish``.

Real ``WorkflowOrchestrator`` and real ``PublishStore`` on SQLite; storage, AI stage and publishers
are the fakes of ``test_pub109_publish_outcomes.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import pytest
import test_pub054_startup as startup
import test_pub109_publish_outcomes as pub109
from caption_pipeline_fakes import BaseDummyAnalyzer, fake_image_bytes
from catalog_fakes import catalog_rows, seed_row
from test_pub109_publish_outcomes import TENANT, _Library, _Platform, _seed, _SpyStore, content_hash_of, sha_of

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.utils.state import _cache_path

NOTHING_LEFT = "nothing_left_to_publish"
ALL_DUPLICATES = "No new images to post (all duplicates)"
PUBLISHED = {"telegram": "published", "email": "published"}
HELD_BACK = {"telegram": "published", "email": "unknown"}
RETRY = {"telegram": "published", "email": "failed"}

store = pub109.store
cli = startup.cli

# How the listing works, and which hash identifies an image in the rows and in the state file.
BRANCHES = pytest.mark.parametrize(
    ("hashing", "key_of"),
    [(True, content_hash_of), (True, sha_of), (False, sha_of)],
    ids=["hashing-by-content-hash", "hashing-by-sha256", "no-content-hash-by-sha256"],
)


@pytest.fixture(autouse=True)
def _info_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


class CountingAnalyzer(BaseDummyAnalyzer):
    """The AI stage; counts how often it was asked."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def analyze(self, url_or_bytes: str | bytes) -> Any:
        self.calls += 1
        return await super().analyze(url_or_bytes)


def workflow(
    publishers: list[Publisher],
    storage: _Library,
    store: PublishStore | None,
    *,
    archive: bool = False,
    debug: bool = False,
    publish_enabled: bool = True,
    **kwargs: Any,
) -> WorkflowOrchestrator:
    """The orchestrator of the PUB-109 tests (candidates in listing order); standalone unless ``settings`` differ."""
    kwargs.setdefault("settings", RuntimeSettings())
    orchestrator = pub109._orchestrator(publishers, storage, store, **kwargs)
    orchestrator.config.content.archive = archive
    orchestrator.config.content.debug = debug
    orchestrator.config.features.publish_enabled = publish_enabled
    return orchestrator


def write_state_file(*, hashes: list[str] | None = None, content_hashes: list[str] | None = None) -> None:
    """A state file an earlier run left, in today's format."""
    _cache_path().write_text(
        json.dumps({"dropbox_content_hashes": sorted(content_hashes or []), "hashes": sorted(hashes or [])}),
        encoding="utf-8",
    )


def record_in_state_file(key_of: Callable[[str], str], *images: str) -> None:
    keys = [key_of(image) for image in images]
    if key_of is content_hash_of:
        write_state_file(content_hashes=keys)
    else:
        write_state_file(hashes=keys)


def nothing_left_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[int, dict[str, int]]]:
    """Level and counts of each ``nothing_left_to_publish`` line."""
    lines = []
    for record in pub109._log_lines(caplog, NOTHING_LEFT):
        entry = json.loads(record.getMessage())
        lines.append((record.levelno, {name: entry.get(name) for name in ("published", "held_back", "state_file")}))
    return lines


def counts(published: int = 0, held_back: int = 0, state_file: int = 0) -> list[tuple[int, dict[str, int]]]:
    return [(logging.INFO, {"published": published, "held_back": held_back, "state_file": state_file})]


# --- AC3, AC4: what can be selected -----------------------------------------------------------


@BRANCHES
async def test_pub054_selection_skips_fully_published_images(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, key_of: Callable[[str], str]
) -> None:
    """AC3: the one image that is left is chosen, in every order of the listing."""
    await _seed(store, key_of("a.jpg"), PUBLISHED)
    await _seed(store, key_of("b.jpg"), PUBLISHED)
    await _seed(store, key_of("c.jpg"), PUBLISHED, tenant="t2")  # another tenant's post says nothing
    telegram, email = _Platform("telegram"), _Platform("email")
    # A platform that is switched off has no say in it.
    publishers: list[Publisher] = [telegram, email, _Platform("instagram", enabled=False)]

    chosen, downloads = [], []
    for order in itertools.permutations(["a.jpg", "b.jpg", "c.jpg"]):
        storage = _Library(*order, hashing=hashing)
        chosen.append((await workflow(publishers, storage, store).execute(dry_publish=True)).image_name)
        downloads.append(storage.downloads)
    assert chosen == ["c.jpg"] * 6
    if key_of is content_hash_of:
        assert downloads == [["c.jpg"]] * 6
        # Dropped before the ranking, so its reason describes the image that is chosen.
        picks = [json.loads(line.getMessage()) for line in pub109._log_lines(caplog, "flow_pick")]
        assert [pick["candidates"] for pick in picks] == [1] * 6

    result = await workflow(publishers, _Library("a.jpg", "b.jpg", "c.jpg", hashing=hashing), store).execute()

    assert (telegram.sent, email.sent) == (["c.jpg"], ["c.jpg"])
    assert (result.success, result.image_name, result.outcome) == (True, "c.jpg", None)


@BRANCHES
@pytest.mark.parametrize("email_row", ["failed", None], ids=["failed", "no-row"])
async def test_pub054_partly_published_image_is_still_selected(
    store: _SpyStore, hashing: bool, key_of: Callable[[str], str], email_row: str | None
) -> None:
    """AC4: an image that one platform still misses is chosen, and goes to that platform only."""
    await _seed(store, key_of("done.jpg"), PUBLISHED)
    # The claim looks rows up by content hash when the listing has one.
    partial_key = content_hash_of("a.jpg") if hashing else sha_of("a.jpg")
    await _seed(store, partial_key, {"telegram": "published"} | ({"email": email_row} if email_row else {}))
    record_in_state_file(key_of, "in-file.jpg")
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library("done.jpg", "in-file.jpg", "a.jpg", hashing=hashing)

    result = await workflow([telegram, email], storage, store).execute()

    assert (result.image_name, result.success) == ("a.jpg", True)
    assert (telegram.sent, email.sent) == ([], ["a.jpg"])


# --- AC5, AC6, AC7: nothing left --------------------------------------------------------------


@BRANCHES
@pytest.mark.parametrize("held_back", [0, 1])
async def test_pub054_nothing_left_outcome(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, key_of: Callable[[str], str], held_back: int
) -> None:
    """AC5: the run says so in its outcome and in one log line, and downloads nothing it knows already."""
    images = ["a.jpg", "b.jpg"]
    for image in images:
        await _seed(store, key_of(image), PUBLISHED)
    if held_back:
        images.append("held.jpg")
        await _seed(store, key_of("held.jpg"), HELD_BACK)
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library(*images, hashing=hashing)
    orchestrator = workflow([telegram, email], storage, store)

    result = await orchestrator.execute()

    assert (result.success, result.image_name, result.publish_results) == (False, "", {})
    assert result.error == ("No new images to post (1 awaiting a delivery check)" if held_back else ALL_DUPLICATES)
    assert result.outcome == NOTHING_LEFT
    assert (telegram.sent, email.sent) == ([], [])
    if key_of is content_hash_of:
        assert storage.downloads == []
    assert nothing_left_lines(caplog) == counts(published=2, held_back=held_back)

    # A post of a standalone run is in the rows and in the state file; it still counts once.
    storage._images.append("fresh.jpg")
    assert (await orchestrator.execute()).image_name == "fresh.jpg"
    caplog.clear()
    assert (await orchestrator.execute()).outcome == NOTHING_LEFT
    [(_level, numbers)] = nothing_left_lines(caplog)
    assert (sum(numbers.values()), numbers["held_back"]) == (3 + held_back, held_back)


@pytest.mark.parametrize(
    "case", ["empty-folder", "held-back", "state-file", "mixed", "published-and-in-file", "held-back-and-in-file"]
)
@BRANCHES
async def test_pub054_empty_folder_and_held_back_images_are_nothing_left(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, key_of: Callable[[str], str], case: str
) -> None:
    """AC6: the same outcome with today's error texts; each image is counted once, the rows before the file."""
    images: list[str]
    images, error, expected = {
        "empty-folder": ([], "No images found", counts()),
        "held-back": (["h1.jpg", "h2.jpg"], "No new images to post (2 awaiting a delivery check)", counts(held_back=2)),
        "state-file": (["f1.jpg", "f2.jpg"], ALL_DUPLICATES, counts(state_file=2)),
        "mixed": (
            ["h1.jpg", "p1.jpg", "f1.jpg", "f2.jpg"],
            "No new images to post (1 awaiting a delivery check)",
            counts(published=1, held_back=1, state_file=2),
        ),
        "published-and-in-file": (["p1.jpg"], ALL_DUPLICATES, counts(published=1)),
        "held-back-and-in-file": (
            ["h1.jpg"],
            "No new images to post (1 awaiting a delivery check)",
            counts(held_back=1),
        ),
    }[case]
    held = [image for image in images if image.startswith("h")]
    for image in held:
        await _seed(store, key_of(image), HELD_BACK)
    if "p1.jpg" in images:
        await _seed(store, key_of("p1.jpg"), PUBLISHED)
    in_file = images if case.endswith("and-in-file") else [image for image in images if image.startswith("f")]
    record_in_state_file(key_of, *in_file)
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library(hashing=hashing)
    storage._images = images

    result = await workflow([telegram, email], storage, store).execute()

    assert (telegram.sent, email.sent) == ([], [])
    assert (result.success, result.error) == (False, error)
    assert result.outcome == NOTHING_LEFT
    assert nothing_left_lines(caplog) == expected
    skipped = [json.loads(r.getMessage()) for r in pub109._log_lines(caplog, "selection_skipped_unconfirmed")]
    assert [[entry["image"] for entry in line["images"]] for line in skipped] == ([held] if held else [])


@pytest.mark.parametrize("hashing", [True, False], ids=["hashing", "no-content-hash"])
@pytest.mark.parametrize(
    ("case", "success", "error"),
    [
        ("empty-folder", False, "No images found"),
        ("not-in-folder", False, "Selected file not found: a.jpg"),
        ("in-state-file", False, "Already published: a.jpg"),
        ("held-back", False, None),
        ("published", True, None),
    ],
    ids=["empty-folder", "not-in-folder", "in-state-file", "held-back", "published"],
)
async def test_pub054_named_image_is_never_nothing_left(
    store: _SpyStore, caplog: pytest.LogCaptureFixture, hashing: bool, case: str, success: bool, error: str | None
) -> None:
    """AC6: a run for one image keeps today's answers and has no outcome."""
    storage = _Library("a.jpg", hashing=hashing)
    if case == "empty-folder":
        storage._images = []
    elif case == "not-in-folder":
        storage._images = ["b.jpg"]
    elif case == "in-state-file":
        write_state_file(hashes=[sha_of("a.jpg")])
    else:
        key = content_hash_of("a.jpg") if hashing else sha_of("a.jpg")
        await _seed(store, key, HELD_BACK if case == "held-back" else PUBLISHED)
    telegram, email = _Platform("telegram"), _Platform("email")
    publish_store = None if case == "in-state-file" else store  # with a store the file does not refuse a named image

    result = await workflow([telegram, email], storage, publish_store).execute(select_filename="a.jpg")

    assert (telegram.sent, email.sent) == ([], [])
    assert (result.success, result.error) == (success, error)
    assert nothing_left_lines(caplog) == []
    assert result.outcome is None


async def test_pub054_leftover_published_image_stays_in_the_folder(
    store: _SpyStore, caplog: pytest.LogCaptureFixture
) -> None:
    """AC7: an automatic run does not archive what is already published; a run for that image does."""
    await _seed(store, content_hash_of("a.jpg"), PUBLISHED)
    telegram, email = _Platform("telegram"), _Platform("email")
    storage = _Library("a.jpg")
    orchestrator = workflow([telegram, email], storage, store, archive=True)

    automatic = await orchestrator.execute()

    assert (automatic.archived, storage.archives, storage.moves) == (False, 0, [])
    assert (automatic.success, automatic.error) == (False, ALL_DUPLICATES)
    assert automatic.outcome == NOTHING_LEFT
    assert nothing_left_lines(caplog) == counts(published=1)

    by_name = await orchestrator.execute(select_filename="a.jpg")

    assert (by_name.success, by_name.archived, storage.archives) == (True, True, 1)
    assert by_name.outcome is None
    assert (telegram.sent, email.sent) == ([], [])


# --- AC5, AC6, AC8: the exit code -------------------------------------------------------------


@pytest.mark.parametrize(
    ("case", "argv", "expected"),
    [
        pytest.param("published", [], 3, id="published"),
        pytest.param("held-back", [], 3, id="held-back"),
        pytest.param("empty-folder", [], 3, id="empty-folder"),
        pytest.param("in-state-file", [], 3, id="in-state-file-without-database"),
        pytest.param("published-at-the-claim", [], 3, id="published-at-the-claim"),
        pytest.param("busy-at-the-claim", [], 1, id="busy-at-the-claim"),
        pytest.param("published", ["--preview"], 1, id="preview"),
        pytest.param("empty-folder", ["--select", "a.jpg"], 1, id="named-empty-folder"),
        pytest.param("held-back", ["--select", "a.jpg"], 1, id="named-held-back"),
        pytest.param("send-fails", [], 1, id="send-fails"),
        pytest.param("new", [], 0, id="new"),
    ],
)
async def test_pub054_cli_exit_code_when_nothing_is_left(
    store: _SpyStore,
    cli: startup.Cli,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    argv: list[str],
    expected: int,
) -> None:
    """AC5, AC6, AC8: 3 when nothing is left; 1 for a failure, a named image and a preview; 0 for a post."""
    row = {
        "published": "published",
        "published-at-the-claim": "published",
        "busy-at-the-claim": "leased",
        "held-back": "unknown",
    }.get(case)
    if row:
        await _seed(store, content_hash_of("a.jpg"), {"telegram": row})
    if case.endswith("at-the-claim"):
        _break_the_selection_query(monkeypatch)
    if case == "empty-folder":
        cli.storage._images = []
    if case == "send-fails":
        cli.telegram = _Platform("telegram", "failed")
    if case == "in-state-file":
        record_in_state_file(content_hash_of, "a.jpg")
    else:
        cli.use_database(store)

    assert await cli.run(*argv) == expected

    assert cli.telegram.sent == (["a.jpg"] if case in ("send-fails", "new") else [])


# --- AC8: the store at selection and at the claim ---------------------------------------------


def _break_the_selection_query(monkeypatch: pytest.MonkeyPatch, *, hangs: bool = False) -> list[tuple[str, list[str]]]:
    """Make the selection's store query fail; returns what it was asked."""
    asked: list[tuple[str, list[str]]] = []

    async def _broken(_store: PublishStore, tenant: str, platforms: list[str]) -> dict[str, bool]:
        asked.append((tenant, list(platforms)))
        if hangs:
            await asyncio.Event().wait()
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(PublishStore, "closed_hashes", _broken, raising=False)
    return asked


@pytest.mark.parametrize("failure", ["raises", "hangs"])
async def test_pub054_selection_survives_store_query_failure(
    store: _SpyStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: str
) -> None:
    """AC8: an image is chosen without the answer; a claim that cannot reach the store sends nothing."""
    asked = _break_the_selection_query(monkeypatch, hangs=failure == "hangs")

    async def _down(*_args: Any, **_kwargs: Any) -> set[str]:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(PublishStore, "posted_platforms", _down)
    telegram = _Platform("telegram")
    storage = _Library("a.jpg", "b.jpg")
    settings = RuntimeSettings(publish_claim_timeout_seconds=1.0)

    result = await asyncio.wait_for(
        workflow([telegram], storage, store, settings=settings).execute(), timeout=pub109.WAIT
    )

    assert asked == [(TENANT, ["telegram"])]
    assert storage.downloads == ["a.jpg"]
    assert (result.success, result.error, result.outcome) == (False, "publish_store_unavailable", None)
    assert telegram.sent == []
    assert nothing_left_lines(caplog) == []


class _RowsAppear(_Library):
    """Another run records its outcome while this one downloads the image it has chosen."""

    def __init__(self, record: Callable[[], Awaitable[None]], *images: str) -> None:
        super().__init__(*images)
        self._record = record

    async def download_image(self, folder: str, filename: str) -> bytes:
        await self._record()
        return await super().download_image(folder, filename)


@pytest.mark.parametrize("archive", [False, True], ids=["archive-off", "archive-on"])
@pytest.mark.parametrize("why", ["query-failed", "published-meanwhile"])
@pytest.mark.parametrize("email_row", ["published", "leased", "unknown"])
async def test_pub054_everything_published_at_the_claim_is_nothing_left(
    store: _SpyStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    email_row: str,
    why: str,
    archive: bool,
) -> None:
    """AC8: found at the claim it is the same outcome, and the archive step runs; busy or unconfirmed fails.

    The log line counts the image with those that were passed over at selection.
    """
    images = ["a.jpg", "published.jpg", "held.jpg", "in-file.jpg"]
    await _seed(store, content_hash_of("published.jpg"), PUBLISHED)
    await _seed(store, content_hash_of("held.jpg"), HELD_BACK)
    record_in_state_file(content_hash_of, "in-file.jpg")

    async def _record() -> None:
        await _seed(store, content_hash_of("a.jpg"), {"telegram": "published", "email": email_row})

    if why == "query-failed":
        await _record()
        _break_the_selection_query(monkeypatch)
        storage = _Library(*images)
        expected = counts(published=1, state_file=1)  # without an answer the rows pass nothing over
    else:
        storage = _RowsAppear(_record, *images)
        expected = counts(published=2, held_back=1, state_file=1)
    telegram, email, analyzer = _Platform("telegram"), _Platform("email"), CountingAnalyzer()

    result = await workflow([telegram, email], storage, store, archive=archive, analyzer=analyzer).execute()

    nothing_left = email_row == "published"
    assert (telegram.sent, email.sent, analyzer.calls) == ([], [], 0)
    assert (result.success, result.image_name) == (False, "a.jpg")
    assert result.outcome == (NOTHING_LEFT if nothing_left else None)
    assert result.archived is (nothing_left and archive)
    assert storage.archives == int(nothing_left and archive)
    assert nothing_left_lines(caplog) == (expected if nothing_left else [])


# --- AC12: the publish date in the catalog ----------------------------------------------------

EARLIER = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("rows", "email_outcome", "date", "options", "moves"),
    [
        pytest.param(PUBLISHED, "ok", EARLIER, {}, False, id="nothing-sent"),
        pytest.param(PUBLISHED, "ok", EARLIER, {"finish_only": True}, False, id="finish-button"),
        pytest.param(HELD_BACK, "ok", EARLIER, {}, False, id="unconfirmed"),
        pytest.param(RETRY, "failed", EARLIER, {}, False, id="retry-fails"),
        pytest.param(RETRY, "ambiguous", EARLIER, {}, False, id="retry-unclear"),
        pytest.param(RETRY, "ok", EARLIER, {}, True, id="retry-succeeds"),
        pytest.param({}, "failed", EARLIER, {}, True, id="one-of-two-sent"),
        pytest.param(RETRY, "failed", None, {}, False, id="no-date-retry-fails"),
        pytest.param(PUBLISHED, "ok", None, {}, True, id="no-date-nothing-sent"),
        pytest.param(PUBLISHED, "ok", None, {"finish_only": True}, True, id="no-date-finish-button"),
    ],
)
async def test_pub054_publish_date_moves_only_with_a_new_post(
    store: _SpyStore,
    rows: dict[str, str],
    email_outcome: str,
    date: datetime | None,
    options: dict[str, bool],
    moves: bool,
) -> None:
    """AC12: a run without a successful send keeps the date; a missing date is filled in once all have the post."""
    if rows:
        await _seed(store, content_hash_of("a.jpg"), rows)
    factory = store._session_factory
    await seed_row(
        factory,
        folder="Photos",
        filename="a.jpg",
        body=fake_image_bytes("a.jpg"),
        tenant=TENANT,
        last_published_at=date,
    )
    orchestrator = workflow(
        [_Platform("telegram"), _Platform("email", email_outcome)],
        _Library("a.jpg"),
        store,
        image_catalog_store=ImageCatalogStore(factory),
    )
    before = datetime.now(UTC)

    await orchestrator.execute(select_filename="a.jpg", **options)

    [row] = await catalog_rows(factory, TENANT)
    stamped = pub109._utc(row.last_published_at) if row.last_published_at else None
    if moves:
        assert stamped is not None
        assert before <= stamped <= datetime.now(UTC)
    else:
        assert stamped == date
