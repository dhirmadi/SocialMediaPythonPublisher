"""Records a run as one ordered list: its log events and its calls to clients (PUB-058 part B).

Real orchestrator or web service, real AI service, real stores on SQLite. OpenAI, the object storage, the
platforms and the meters are fakes. A line starts with ``log`` or with the client that was called, so a
changed order, a missing call and an extra call all show up as a changed line.

Log events are recorded from INFO up, with the fields in ``_LOG_FIELDS``. A call is noted when it starts;
what it returned or raised shows only in what the run does next.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from caption_pipeline_fakes import (
    FakeCompletion,
    FakeOpenAI,
    SidecarStorage,
    fake_usage,
    is_vision_call,
    make_app_config,
    openai_config,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.core.models import PublishResult
from publisher_v2.db.caption_draft_store import CaptionDraftStore
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.image_catalog_store import ImageCatalogStore
from publisher_v2.db.models import Base
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.utils.logging import _FIELDS_ATTR

TENANT = "t1"
IMAGE = "a.jpg"
CONTENT_HASH = "content-a.jpg"
#: What the fake writes in the first caption call.
TELEGRAM_TEXT = "cobalt telegram morning, kettle ticking, draft number 1."
EMAIL_TEXT = "cobalt email morning, kettle ticking, draft number 1."
#: The reply to a caption request that does not ask for JSON (the web fallback).
PLAIN_CAPTION = "A plain caption."

#: Log fields that say what the run decided. Times, ids and texts are left out.
_LOG_FIELDS = (
    "reason",
    "mode",
    "category",
    "source",
    "platform",
    "platforms",
    "already_published",
    "blocked",
    "owned",
    "rows_saved",
    "published",
)


def _plain(value: Any) -> str:
    return ",".join(str(v) for v in value) if isinstance(value, list) else str(value)


class Trace(logging.Handler):
    """The ordered list, filled by the ``publisher_v2`` loggers and by ``wrap``."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: list[str] = []
        #: Calls nobody described. ``recording`` fails on them: the code under test may swallow the error.
        self.unknown: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        entry = getattr(record, _FIELDS_ATTR, None)
        if entry is None:  # not written by log_json
            entry = {"message": str(record.msg)}
        level = "" if record.levelno == logging.INFO else f" {record.levelname}"
        fields = "".join(f" {name}={_plain(entry[name])}" for name in _LOG_FIELDS if name in entry)
        self.lines.append(f"log{level} {entry['message']}{fields}")

    def note(self, line: str) -> None:
        """Add one client call."""
        self.lines.append(line)

    def take(self) -> list[str]:
        """The lines so far; the next ones start a new list."""
        lines, self.lines = self.lines, []
        return lines

    def wrap(self, label: str, target: Any, **describe: Callable[..., str]) -> Any:
        """``target`` with each method named in ``describe`` noted as it is called."""
        return _Noted(self, label, target, describe)


class _Noted:
    """Passes everything on to the wrapped object. A method without a description may not be called."""

    def __init__(self, trace: Trace, label: str, target: Any, describe: dict[str, Callable[..., str]]) -> None:
        self._trace, self._label, self._target, self._describe = trace, label, target, describe

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._target, name)
        if not callable(value):
            return value
        if name not in self._describe:
            self._trace.unknown.append(f"{self._label}.{name}")
            raise AssertionError(f"{self._label}.{name} has no description")

        def call(*args: Any, **kwargs: Any) -> Any:
            detail = self._describe[name](*args, **kwargs)
            self._trace.note(f"{self._label}.{name} {detail}".rstrip())
            return value(*args, **kwargs)

        return call


class Storage(SidecarStorage):
    """Images with a content hash each; the two flags make the archive move or the sidecar write raise."""

    archive_fails = False
    sidecar_fails = False
    #: Runs as an image is downloaded.
    downloading: Callable[[], None] | None = None

    async def download_image(self, folder: str, filename: str) -> bytes:
        if self.downloading is not None:
            self.downloading()
        return await super().download_image(folder, filename)

    async def write_sidecar_text(self, folder: str, filename: str, text: str) -> None:
        if self.sidecar_fails:
            raise RuntimeError("sidecar write failed")
        await super().write_sidecar_text(folder, filename, text)

    async def list_images_with_hashes(self, folder: str) -> list[tuple[str, str]]:
        return [(name, f"content-{name}") for name in self._images]

    async def archive_image(self, folder: str, filename: str, archive_folder: str) -> str:
        if self.archive_fails:
            raise RuntimeError("archive failed")
        return await super().archive_image(folder, filename, archive_folder)


class OpenAIClient(FakeOpenAI):
    """``FakeOpenAI`` that notes each call and reports usage; ``before`` runs ahead of every reply."""

    def __init__(self, trace: Trace, platforms: list[str], **kwargs: Any) -> None:
        super().__init__(platforms, **kwargs)
        self._trace = trace
        self.before: Callable[[str], Any] | None = None
        #: The reply to a caption request that does not ask for JSON.
        self.plain_caption = PLAIN_CAPTION

    async def create(self, **kwargs: Any) -> FakeCompletion:
        kind = "vision" if is_vision_call(kwargs) else "caption"
        self._trace.note(f"openai {kind}{' json' if 'response_format' in kwargs else ''}")
        if self.before is not None:
            await self.before(kind)
        reply = await super().create(**kwargs)
        if kind == "caption" and "response_format" not in kwargs:
            reply = FakeCompletion(self.plain_caption)
        reply.usage = fake_usage()
        return reply

    def sees(self, vision_reply: str) -> None:
        """Let every vision call answer ``vision_reply`` from here on."""
        self._vision_payload = lambda _n, _kwargs: vision_reply

    def fails(self, stage: str) -> None:
        """Let every ``stage`` call ("vision" or "caption") raise from here on."""

        async def before(kind: str) -> None:
            if kind == stage:
                raise RuntimeError("down")

        self.before = before

    def hangs(self, stage: str) -> asyncio.Event:
        """Let every ``stage`` call wait until it is cancelled; the event is set when one has started."""
        started = asyncio.Event()

        async def before(kind: str) -> None:
            if kind == stage:
                started.set()
                await asyncio.Event().wait()

        self.before = before
        return started

    def writes(self, caption_text: Callable[[int, str], str]) -> None:
        """Let ``caption_text(call number, platform)`` write the captions from here on."""
        self._caption_text = caption_text


class Platform(Publisher):
    """Notes the text it is sent, then plays one outcome per call; the last one repeats."""

    def __init__(self, trace: Trace, name: str, *outcomes: str | Callable[[], Any]) -> None:
        self._trace, self._name, self._outcomes, self._calls = trace, name, outcomes or ("ok",), 0

    @property
    def platform_name(self) -> str:
        return self._name

    def is_enabled(self) -> bool:
        return True

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        outcome = self._outcomes[min(self._calls, len(self._outcomes) - 1)]
        self._calls += 1
        extra = "".join(f" +{key}" for key in sorted(context or {}))
        self._trace.note(f"publish {self._name} {caption!r}{extra}")
        if callable(outcome):
            await outcome()
        if outcome == "ok":
            return PublishResult(success=True, platform=self._name, post_id=f"{self._name}-1")
        return PublishResult(success=False, platform=self._name, error="scripted rejection")


class _Hooks:
    """Catalog hooks that do nothing; their calls are what matters."""

    async def record_analysis(self, filename: str, result: Any, **_kwargs: Any) -> None: ...

    async def moved(self, filename: str, **_kwargs: Any) -> None: ...


class _Meter:
    """Usage and storage meters that do nothing; their calls are what matters."""

    async def emit(self, usage: Any) -> None: ...

    async def emit_all(self, usages: list[Any]) -> None: ...

    async def flush(self) -> None: ...


def run_config(**overrides: Any) -> ApplicationConfig:
    """Telegram and email, archiving on, vision on resized bytes, as in production.

    Production also writes three caption candidates; ``conftest.py`` pins tests to one.
    """
    return make_app_config(
        **{
            "openai": openai_config(vision_max_dimension=2048),
            "platforms": {"telegram_enabled": True, "email_enabled": True},
            "content": {"archive": True},
            "captionfile": {"extended_metadata_enabled": True},
            **overrides,
        }
    )


#: What one vision reply of ``FakeOpenAI`` puts in the sidecar, between the model and the captions.
SIDECAR_ANALYSIS = """\
# subject: kneeling figure in rope
# lighting: hard window light from camera left
# pose: kneeling, head slightly bowed
# camera: eye level, normal focal length, shallow depth of field
# materials: natural jute rope harness
# art_style: studio shibari, fine-art figure study
# composition: centered figure, generous negative space above
# background: bare plaster wall and wooden floorboards
# color_palette: #1a1a1a, #c8a27a, #f2efe9
# alt_text: A kneeling person with rope across the shoulders on a wooden floor.
# distinctive_detail: a frayed rope end left deliberately untrimmed
# tags: ["rope_art", "negative_space", "jute_harness", "window_light", "kneeling_pose"]
# aesthetic_terms: ["chiaroscuro", "tenebrism", "minimalism"]
# moderation: ["adult_nudity_non_explicit"]
"""


def sidecar(*, sha256: str = "", captions: str = "", model: str = "", sd_version: str = "v1.0") -> str:
    """The whole sidecar of a first analysis, with ``*`` for the time; ``model`` defaults to the vision model."""
    model = model or openai_config().vision_model
    return (
        "SD_FROM_VISION_CALL_1\n\n# ---\n# image_file: a.jpg\n"
        "# dropbox_file_id: id:XYZ\n# file_id: id:XYZ\n# dropbox_rev: 123\n# revision: 123\n"
        + (f"# sha256: {sha256}\n" if sha256 else "")
        + f"# created: *\n# sd_caption_version: {sd_version}\n# model_version: {model}\n"
        + SIDECAR_ANALYSIS
        + captions
    )


class Clients:
    """Every client of one run, each noting its calls in the same ``Trace``."""

    def __init__(self, trace: Trace, factory: async_sessionmaker[AsyncSession], lease_ttl: float) -> None:
        self.storage = Storage(images=[IMAGE])
        self.publish_store = PublishStore(factory, lease_ttl_seconds=lease_ttl)
        self.session_factory = factory
        self._trace = trace

        def name(_folder: str, filename: str, *_args: Any, **_kwargs: Any) -> str:
            return filename

        def nothing(*_args: Any, **_kwargs: Any) -> str:
            return ""

        def mark(_tenant: str, _hash: str, platform: str, status: str, **kwargs: Any) -> str:
            fenced = "" if kwargs.get("lease_token") else " UNFENCED"
            return f"{platform}={status}{fenced}"

        def drafts(_tenant: str, image: str, texts: dict[str, str], *, source: str, **extra: Any) -> str:
            return f"{image} {sorted(texts)} source={source}" + "".join(f" +{n}" for n in sorted(extra) if extra[n])

        def history(**kwargs: Any) -> str:
            sources = kwargs["caption_source_by_platform"] or kwargs["caption_source"]
            angles = sorted(kwargs["angles_by_platform"] or {})
            return f"{sorted(kwargs['captions_by_platform'])} source={sources} angles={angles}"

        self.noted_storage = trace.wrap(
            "storage",
            self.storage,
            list_images=nothing,
            list_images_with_hashes=nothing,
            download_image=name,
            get_temporary_link=name,
            get_file_metadata=name,
            download_sidecar_if_exists=name,
            write_sidecar_text=name,
            archive_image=name,
        )
        self.stores: dict[str, Any] = {
            "publish_store": trace.wrap(
                "publish_store",
                self.publish_store,
                closed_hashes=lambda _t, platforms: ",".join(platforms),
                posted_platforms=nothing,
                acquire_lease=lambda _t, _h, platforms, **_k: ",".join(platforms),
                platform_states=nothing,
                mark=mark,
            ),
            "caption_store": trace.wrap(
                "history",
                CaptionStore(factory),
                fetch_recent_with_angles_by_platform=lambda _t, platforms, limit: ",".join(platforms),
                save_captions_batch=history,
            ),
            "caption_draft_store": trace.wrap(
                "drafts",
                CaptionDraftStore(factory),
                save_drafts=drafts,
                learned_voice_examples=lambda _t, platforms, **_k: ",".join(platforms),
                close_published=lambda _t, image, published, **_k: f"{image} {sorted(published)}",
            ),
        }
        self.catalog_store = trace.wrap(
            "catalog",
            ImageCatalogStore(factory),
            flow_snapshot=nothing,
            mark_published=lambda _t, _sha, _at, only_missing=False: "only_missing" if only_missing else "",
        )
        self.hooks = trace.wrap(
            "catalog_hooks",
            _Hooks(),
            record_analysis=lambda filename, _result, **k: filename + "".join(f" {n}={k[n]}" for n in k if n != "data"),
            moved=lambda filename, *, source, target, **_k: f"{filename} {source}->{target}",
        )
        self.usage_meter = trace.wrap(
            "usage", _Meter(), emit=lambda u: f"{u.total_tokens}", emit_all=lambda us: f"{[u.total_tokens for u in us]}"
        )
        self.ops_meter = trace.wrap("storage_ops", _Meter(), flush=nothing)

    async def publish_earlier_captions(self) -> None:
        """History of one earlier post on each platform, with the angles a first run would pick."""
        await CaptionStore(self.session_factory).save_captions_batch(
            tenant=TENANT,
            captions_by_platform={"telegram": "Earlier on telegram.", "email": "Earlier by email."},
            angles_by_platform={"telegram": "sensation", "email": "moment"},
        )

    def written_sidecar(self) -> str:
        """The sidecar as last written, with ``*`` for the time."""
        text = re.sub(r"(?m)^# created: .*$", "# created: *", self.storage.sidecar_text or "")
        return text.rstrip("\n") + "\n"

    def platform(self, name: str, *outcomes: str | Callable[[], Any]) -> Platform:
        """A platform that plays ``outcomes``."""
        return Platform(self._trace, name, *outcomes)


class Clock:
    """A clock that only moves when told to, and the time limits that were set while it was in use."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.limits: list[float] = []

    def __call__(self) -> float:
        return self.now

    def passes(self, seconds: float) -> Callable[..., None]:
        """A callback that moves the clock."""

        def move(*_args: Any) -> None:
            self.now += seconds

        return move

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Time the AI stage with this clock, and note each limit it gives to ``asyncio.wait_for``."""

        def wait_for(awaitable: Any, timeout: float) -> Any:  # noqa: ASYNC109 - the signature of asyncio.wait_for
            self.limits.append(timeout)
            return asyncio.wait_for(awaitable, timeout)

        monkeypatch.setattr("publisher_v2.core.ai_stage.now_monotonic", self)
        monkeypatch.setattr("publisher_v2.core.ai_stage.asyncio", _Module(asyncio, wait_for=wait_for))


class _Module:
    """A module with some names replaced."""

    def __init__(self, module: Any, **replaced: Any) -> None:
        self._module = module
        self.__dict__.update(replaced)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module, name)


@asynccontextmanager
async def recording(tmp_path: Path, lease_ttl: float = 600.0) -> AsyncIterator[tuple[Trace, Clients]]:
    """A ``Trace`` listening to the application's loggers, and the clients that note their calls in it."""
    # File-backed: a cancel inside a database call drops the connection, and a new connection to
    # ``:memory:`` would be an empty database.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'run.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    trace = Trace()
    logger = logging.getLogger("publisher_v2")
    level = logger.level
    logger.addHandler(trace)
    logger.setLevel(logging.INFO)
    try:
        yield trace, Clients(trace, async_sessionmaker(bind=engine, expire_on_commit=False), lease_ttl)
        assert trace.unknown == [], "calls without a description"
    finally:
        logger.removeHandler(trace)
        logger.setLevel(level)
        await engine.dispose()
