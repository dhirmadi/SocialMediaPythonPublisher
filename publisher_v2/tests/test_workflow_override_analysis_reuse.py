"""PUB-081: a publish where the operator supplied every caption reuses the sidecar analysis.

Web Analyze already paid for vision and wrote the tags (and alt text) into the sidecar.
A Publish that follows with every platform's caption needs that analysis only for the
publisher context (email confirmation tags, alt text), so it must read it back from the
sidecar instead of calling vision a second time.

Everything runs through the real ``WorkflowOrchestrator``, ``AIService`` and (where used)
``CaptionStore``/``PublishStore``. Only the external boundaries are fakes: the OpenAI client
(``FakeOpenAI`` counts calls), storage (``SidecarStorage``) and the publishers.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import pytest
from caption_pipeline_fakes import (
    FakeOpenAI,
    SidecarStorage,
    fake_image_bytes,
    install_fake_openai,
    pipeline_config,
    real_ai_service,
)

from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.utils.captions import build_caption_sidecar

IMAGE = "a.jpg"
# SidecarStorage serves ``fake_image_bytes(<filename>)`` as the image, so this is the run's selected_hash.
IMAGE_SHA256 = hashlib.sha256(fake_image_bytes(IMAGE)).hexdigest()

SIDECAR_TAGS = ["sidecar_rope", "sidecar_window_light", "sidecar_floorboards"]
SIDECAR_ALT_TEXT = "SIDECAR ALT: a kneeling figure in rope by a window."
GENERATED = {
    "telegram": "Cold floorboards and warm hands, the harness finally sat right.",
    "email": "One frayed end, left alone on purpose.",
}
ANGLES = {"telegram": "craft", "email": "moment"}
FULL_OVERRIDES = {"telegram": GENERATED["telegram"], "email": "The operator rewrote this one."}

REUSE_REASON = "analysis reused from sidecar"


class ContextPublisher(Publisher):
    """Always succeeds; records the caption and the publisher context of every call."""

    def __init__(self, name: str) -> None:
        self._name = name
        self.captions: list[str] = []
        self.contexts: list[dict[str, Any] | None] = []

    @property
    def platform_name(self) -> str:
        return self._name

    def is_enabled(self) -> bool:
        return True

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        self.captions.append(caption)
        self.contexts.append(dict(context) if context is not None else None)
        return PublishResult(success=True, platform=self._name, post_id=f"{self._name}-{len(self.captions)}")


def _sidecar_meta(**changes: Any) -> dict[str, Any]:
    """The metadata web Analyze leaves behind (extended metadata on), with ``changes`` applied.

    A value of None removes the key.
    """
    meta: dict[str, Any] = {
        "image_file": IMAGE,
        "sha256": IMAGE_SHA256,
        "caption_generated": dict(GENERATED),
        "caption_angles": dict(ANGLES),
        "tags": list(SIDECAR_TAGS),
        "alt_text": SIDECAR_ALT_TEXT,
    }
    for key, value in changes.items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    return meta


class _Rig:
    """Real orchestrator over a counting fake OpenAI, a counting SidecarStorage and two context publishers."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        sidecar_meta: dict[str, Any] | None,
        alt_text_enabled: bool = True,
        with_publish_store: bool = False,
        with_caption_store: bool = False,
        debug: bool = False,
    ) -> None:
        self.monkeypatch = monkeypatch
        self.sidecar_meta = sidecar_meta
        self.alt_text_enabled = alt_text_enabled
        self.with_publish_store = with_publish_store
        self.with_caption_store = with_caption_store
        self.debug = debug
        self.engine: Any = None
        self.sidecar_reads: list[str] = []

    async def __aenter__(self) -> _Rig:
        from publisher_v2.core.workflow import WorkflowOrchestrator

        self.fake = FakeOpenAI(["telegram", "email"])
        install_fake_openai(self.monkeypatch, self.fake)
        self.storage = SidecarStorage([IMAGE])
        if self.sidecar_meta is not None:
            self.storage.sidecars[IMAGE] = build_caption_sidecar("sd prompt, fine art", self.sidecar_meta)
        real_download = self.storage.download_sidecar_if_exists

        async def _counting_download(folder: str, filename: str) -> bytes | None:
            self.sidecar_reads.append(filename)
            return await real_download(folder, filename)

        self.monkeypatch.setattr(self.storage, "download_sidecar_if_exists", _counting_download)

        config = pipeline_config(telegram=True, email=True)
        config.features.alt_text_enabled = self.alt_text_enabled
        if self.debug:
            config.content.debug = True

        kwargs: dict[str, Any] = {}
        if self.with_publish_store or self.with_caption_store:
            from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

            from publisher_v2.db.models import Base

            self.engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
            async with self.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            self.factory = async_sessionmaker(bind=self.engine, expire_on_commit=False, class_=AsyncSession)
            if self.with_publish_store:
                from publisher_v2.db.publish_store import PublishStore

                kwargs["publish_store"] = PublishStore(self.factory)
            if self.with_caption_store:
                from publisher_v2.db.caption_store import CaptionStore

                kwargs["caption_store"] = CaptionStore(self.factory)

        self.telegram = ContextPublisher("telegram")
        self.email = ContextPublisher("email")
        self.orchestrator = WorkflowOrchestrator(
            config, self.storage, real_ai_service(), [self.telegram, self.email], tenant="t1", **kwargs
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.engine is not None:
            await self.engine.dispose()

    async def history_angles(self) -> dict[str, str | None]:
        from sqlalchemy import select

        from publisher_v2.db.models import CaptionHistory

        async with self.factory() as session:
            rows = (await session.execute(select(CaptionHistory))).scalars().all()
        return {r.platform: r.angle for r in rows}


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[tuple[logging.LogRecord, dict[str, Any]]]:
    found = []
    for record in caplog.records:
        try:
            payload = json.loads(record.getMessage())
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("message") == name:
            found.append((record, payload))
    return found


# ---------------------------------------------------------------------------
# AC1 / AC2 / AC8 / AC10: a usable sidecar means zero OpenAI calls
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("with_publish_store", [False, True], ids=["no_publish_store", "publish_store"])
async def test_full_overrides_with_sidecar_analysis_make_zero_openai_calls(
    with_publish_store: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1: every caption supplied + a sidecar holding tags and alt text: no vision, no caption call.

    Covers both the store and no-store configurations (the gate sits outside the publish-store block).
    """
    caplog.set_level(logging.DEBUG)
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(), with_publish_store=with_publish_store) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert rig.fake.vision_calls == [], f"vision ran {len(rig.fake.vision_calls)} time(s) despite a usable sidecar"
        assert rig.fake.caption_calls == [], "a caption call ran although every caption was supplied"
        assert rig.fake.calls == []
        assert len(rig.telegram.captions) == 1 and len(rig.email.captions) == 1

    skipped = [p for _r, p in _events(caplog, "feature_analyze_caption_skipped")]
    assert any(p.get("reason") == REUSE_REASON for p in skipped), f"skip events: {skipped}"
    timing = [p for _r, p in _events(caplog, "workflow_timing")]
    assert timing and timing[-1].get("vision_analysis_ms") is None, timing


@pytest.mark.parametrize("alt_text_enabled", [True, False], ids=["alt_text_on", "alt_text_off"])
async def test_publishers_get_sidecar_tags_and_alt_text_when_analysis_is_reused(
    alt_text_enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2: the publisher context carries the sidecar's tags, and its alt text only with FEATURE_ALT_TEXT on."""
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(), alt_text_enabled=alt_text_enabled) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert rig.fake.vision_calls == [], "setup: vision ran, so the context did not come from the sidecar"
        for publisher in (rig.telegram, rig.email):
            assert len(publisher.contexts) == 1, publisher.platform_name
            context = publisher.contexts[0]
            assert context is not None, f"{publisher.platform_name} got no publisher context"
            assert context.get("analysis_tags") == SIDECAR_TAGS, context
            if alt_text_enabled:
                assert context.get("alt_text") == SIDECAR_ALT_TEXT, context
            else:
                assert "alt_text" not in context, context


async def test_legacy_single_override_reuses_sidecar_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC8: a legacy single ``caption_override`` covers every platform, so a usable sidecar means no vision.

    The sidecar here carries no ``sha256`` (as web Analyze writes it), which is accepted.
    """
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(sha256=None)) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_override="One caption for everyone.")

        assert result.success, result.error
        assert rig.fake.vision_calls == [], "vision ran for a legacy single override despite a usable sidecar"
        assert rig.fake.calls == []
        assert rig.email.contexts and rig.email.contexts[0] is not None
        assert rig.email.contexts[0].get("analysis_tags") == SIDECAR_TAGS


async def test_reused_analysis_publish_downloads_the_sidecar_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC10: the early read is the only sidecar download; the unedited override still records its angle."""
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(), with_caption_store=True) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert rig.fake.vision_calls == [], "setup: vision ran, so the analysis was not reused"
        from publisher_v2.services.sidecar_parser import parse_sidecar_text

        _sd, meta = parse_sidecar_text(rig.storage.sidecars[IMAGE])
        assert meta is not None and meta.get("caption_submitted"), "setup: update_sidecar_with_caption did not run"
        assert rig.sidecar_reads == [IMAGE], f"the sidecar was downloaded {len(rig.sidecar_reads)} times"
        angles = await rig.history_angles()
        assert angles == {"telegram": "craft", "email": None}, angles


# ---------------------------------------------------------------------------
# AC3–AC7: anything short of a usable, matching sidecar falls back to vision
# ---------------------------------------------------------------------------


async def test_full_overrides_without_sidecar_run_vision_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC3: no sidecar at all means vision runs once, as today."""
    async with _Rig(monkeypatch, sidecar_meta=None) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert len(rig.fake.vision_calls) == 1, f"vision ran {len(rig.fake.vision_calls)} times"
        assert rig.fake.caption_calls == []


@pytest.mark.parametrize(
    "sidecar_meta",
    [_sidecar_meta(tags=None), _sidecar_meta(tags=[])],
    ids=["tags_missing", "tags_empty"],
)
async def test_sidecar_without_tags_falls_back_to_vision(
    monkeypatch: pytest.MonkeyPatch, sidecar_meta: dict[str, Any]
) -> None:
    """AC4: a sidecar whose metadata has no usable ``tags`` is not usable.

    Usable means ``tags`` is a non-empty list: a missing key (extended metadata off) and an
    empty list both fall back to vision.
    """
    async with _Rig(monkeypatch, sidecar_meta=sidecar_meta) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert len(rig.fake.vision_calls) == 1, f"vision ran {len(rig.fake.vision_calls)} times"
        # The analysis that reached the publishers is vision's, not an empty rebuild.
        context = rig.email.contexts[0]
        assert context is not None and context.get("analysis_tags"), context
        assert context["analysis_tags"] != SIDECAR_TAGS


async def test_sidecar_for_other_bytes_falls_back_to_vision(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC5: a ``metadata.sha256`` that differs from the run's hash describes other bytes, so vision runs."""
    other = hashlib.sha256(b"some other image").hexdigest()
    assert other != IMAGE_SHA256
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(sha256=other)) as rig:
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert len(rig.fake.vision_calls) == 1, f"vision ran {len(rig.fake.vision_calls)} times"
        context = rig.email.contexts[0]
        assert context is not None and context.get("analysis_tags") != SIDECAR_TAGS, context


async def test_sidecar_read_failure_falls_back_to_vision_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC6: a sidecar download that raises means vision runs once, a content-free
    ``analysis_reuse_failed`` WARNING is logged, and the publish still succeeds.
    """
    caplog.set_level(logging.DEBUG)
    error_text = "SIDECAR-DOWNLOAD-EXPLODED"
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta()) as rig:

        async def _boom(folder: str, filename: str) -> bytes | None:
            rig.sidecar_reads.append(filename)
            raise RuntimeError(error_text)

        monkeypatch.setattr(rig.storage, "download_sidecar_if_exists", _boom)

        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert len(rig.fake.vision_calls) == 1, f"vision ran {len(rig.fake.vision_calls)} times"

    failed = _events(caplog, "analysis_reuse_failed")
    assert failed, f"no analysis_reuse_failed event logged: {caplog.text}"
    sidecar_text = build_caption_sidecar("sd prompt, fine art", _sidecar_meta())
    for record, _payload in failed:
        assert record.levelno == logging.WARNING, f"analysis_reuse_failed logged at {record.levelname}"
        message = record.getMessage()
        assert error_text not in message, f"the warning leaked the exception text: {message}"
        for leaked in (*SIDECAR_TAGS, SIDECAR_ALT_TEXT, *GENERATED.values(), sidecar_text):
            assert leaked not in message, f"the warning leaked sidecar content: {message}"


async def test_overrides_missing_a_target_still_run_vision(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC7: overrides that omit one publish target (workflow called directly) are not "every caption"."""
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta()) as rig:
        result = await rig.orchestrator.execute(
            select_filename=IMAGE, caption_overrides={"telegram": FULL_OVERRIDES["telegram"]}
        )

        assert result.success, result.error
        assert len(rig.fake.vision_calls) == 1, f"vision ran {len(rig.fake.vision_calls)} times"


@pytest.mark.parametrize("mode", ["preview", "dry_publish", "debug"])
async def test_preview_dry_and_debug_do_not_read_sidecar_before_vision(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC9: preview, dry-publish and debug never reach the new read; vision runs as today."""
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta(), debug=mode == "debug") as rig:
        await rig.orchestrator.execute(
            select_filename=IMAGE,
            caption_overrides=dict(FULL_OVERRIDES),
            preview_mode=mode == "preview",
            dry_publish=mode == "dry_publish",
        )

        assert len(rig.fake.vision_calls) == 1, f"{mode}: vision ran {len(rig.fake.vision_calls)} times"
        assert rig.sidecar_reads == [], f"{mode}: the sidecar was read {len(rig.sidecar_reads)} time(s)"


async def test_analyze_feature_off_does_not_reuse_sidecar_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    """With FEATURE_ANALYZE_CAPTION off the early read never runs, so publishers get no sidecar tags (as before)."""
    async with _Rig(monkeypatch, sidecar_meta=_sidecar_meta()) as rig:
        rig.orchestrator.config.features.analyze_caption_enabled = False
        result = await rig.orchestrator.execute(select_filename=IMAGE, caption_overrides=dict(FULL_OVERRIDES))

        assert result.success, result.error
        assert rig.fake.vision_calls == []
        # Only the post-publish caption update reads the sidecar; there is no early read.
        assert rig.sidecar_reads == [IMAGE]
        for publisher in (rig.telegram, rig.email):
            context = publisher.contexts[0] or {}
            assert "analysis_tags" not in context, context
