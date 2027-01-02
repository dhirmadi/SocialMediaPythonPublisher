"""PUB-058 part B: what web analyze does today, as the ordered log events and client calls.

The counterpart of ``test_workflow_characterization.py`` for the other caller of ``core/ai_stage.py``.
The docstrings below say where the two differ.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from caption_pipeline_fakes import default_caption_text, install_fake_openai, real_ai_service, system_text, user_text
from run_trace import (
    EMAIL_TEXT,
    IMAGE,
    PLAIN_CAPTION,
    TELEGRAM_TEXT,
    TENANT,
    Clients,
    Clock,
    OpenAIClient,
    Trace,
    recording,
    run_config,
    sidecar,
)

from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.exceptions import AIServiceError, AIUnavailableError, StorageError
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.services.caption_judge import JudgeVerdict

LOOK_UP = ["storage.list_images", "storage.download_sidecar_if_exists a.jpg"]
VISION_CALL = [
    "log web_vision_analysis_start",
    "storage.download_image a.jpg",
    "openai vision json",
    "log vision_analysis",
]
VISION = [*VISION_CALL, "usage.emit 100"]
HISTORY = ["history.fetch_recent_with_angles_by_platform telegram,email"]
CAPTION_CALL = ["log caption_closing_nudge platforms=", "openai caption json"]
CAPTION_DONE = [
    "log caption_similarity platform=telegram",
    "log caption_similarity platform=email",
    "usage.emit_all [100]",
]
NO_USABLE_CAPTION = [
    *CAPTION_CALL,
    "log WARNING caption_rejected reason=empty platform=telegram",
    "log WARNING caption_rejected reason=empty platform=email",
    "log ERROR web_sd_caption_error",
    "usage.emit 100",
    "openai caption",
    "usage.emit_all [100]",
]
# The catalog hook runs last here; the workflow calls it straight after vision.
SIDECAR = [
    "storage.get_file_metadata a.jpg",
    "log web_sidecar_upload_start",
    "storage.write_sidecar_text a.jpg",
    "log web_sidecar_upload_complete",
    "catalog_hooks.record_analysis a.jpg sidecar_written=True",
]
END = ["storage_ops.flush"]


class Rig:
    """Builds web services whose every client notes its calls in ``trace``."""

    def __init__(self, trace: Trace, clients: Clients, openai: OpenAIClient, build: Callable[..., Any]) -> None:
        self.trace, self.clients, self.openai, self._build = trace, clients, openai, build

    def service(self, **config: Any) -> Any:
        """A web service on the recorded clients."""
        service, c = self._build(listing=(IMAGE,)), self.clients
        service.config = run_config(**config)
        service.ai_service = real_ai_service(service.config.openai)
        service.storage = c.noted_storage
        service.catalog_hooks = c.hooks
        service._tenant = TENANT
        service._caption_store = c.stores["caption_store"]
        service._caption_draft_store = c.stores["caption_draft_store"]
        service._usage_meter = c.usage_meter
        service._storage_ops_meter = c.ops_meter
        self.trace.take()
        return service


@pytest.fixture
async def rig(
    analyze_service: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Rig]:
    async with recording(tmp_path) as (trace, clients):
        openai = OpenAIClient(trace, ["telegram", "email"])
        install_fake_openai(monkeypatch, openai)
        yield Rig(trace, clients, openai, analyze_service)


async def test_first_analyze_then_cached_then_regenerate(rig: Rig) -> None:
    service = rig.service()

    fresh = await service.analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR,
        *END,
    ]
    assert fresh.model_dump() == {
        "filename": IMAGE,
        "description": "A woman kneels on a bare wooden floor, hemp rope crossing her shoulders",
        "mood": "patient",
        "tags": ["rope_art", "negative_space", "jute_harness", "window_light", "kneeling_pose"],
        "nsfw": True,
        "caption": EMAIL_TEXT,  # email first; the workflow takes the first platform
        "sd_caption": "SD_FROM_VISION_CALL_1",
        "alt_text": "A kneeling person with rope across the shoulders on a wooden floor.",
        "sidecar_written": True,
        "platform_captions": {"telegram": TELEGRAM_TEXT, "email": EMAIL_TEXT},
        "platform_limits": {"telegram": 4096, "email": 240},
        "cached": False,
        "broken_rules": None,
    }
    # No sha256 line, unlike the sidecar a workflow run writes.
    assert rig.clients.written_sidecar() == sidecar(
        captions=(
            f'# caption_generated: {{"telegram": "{TELEGRAM_TEXT}", "email": "{EMAIL_TEXT}"}}\n'
            '# caption_angles: {"telegram": "sensation", "email": "moment"}\n'
        )
    )

    cached = await service.analyze_and_caption(IMAGE)

    # The image listing is cached too, so only the sidecar is read.
    assert rig.trace.take() == [
        "storage.download_sidecar_if_exists a.jpg",
        "log web_analyze_sidecar_cache_hit",
        *END,
    ]
    assert (cached.cached, cached.sidecar_written, cached.caption) == (True, False, EMAIL_TEXT)

    again = await service.analyze_and_caption(IMAGE, force_refresh=True)

    assert rig.trace.take() == [
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=regenerate +angles +model_version",
        *SIDECAR,
        *END,
    ]
    assert (again.cached, again.sd_caption) == (False, "SD_FROM_VISION_CALL_2")


async def test_no_usable_caption_asks_for_one_plain_caption(rig: Rig) -> None:
    """The workflow makes no second request. The plain caption is not a draft and not in the sidecar."""
    rig.openai.writes(lambda _n, _platform: "")

    response = await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *NO_USABLE_CAPTION,
        # Are there captions to keep? No: the sidecar is written.
        "storage.download_sidecar_if_exists a.jpg",
        *SIDECAR,
        *END,
    ]
    assert (response.caption, response.platform_captions, response.broken_rules) == (PLAIN_CAPTION, None, None)
    assert rig.clients.written_sidecar() == sidecar()


async def test_debug_writes_nothing(rig: Rig) -> None:
    response = await rig.service(content={"debug": True}).analyze_and_caption(IMAGE)

    assert rig.trace.take() == [*LOOK_UP, *VISION, *HISTORY, *CAPTION_CALL, *CAPTION_DONE, *END]
    assert (response.sidecar_written, response.caption) == (False, EMAIL_TEXT)


async def test_debug_without_a_usable_caption_reads_no_sidecar(rig: Rig) -> None:
    rig.openai.writes(lambda _n, _platform: "")

    response = await rig.service(content={"debug": True}).analyze_and_caption(IMAGE, force_refresh=True)

    assert rig.trace.take() == ["storage.list_images", *VISION, *HISTORY, *NO_USABLE_CAPTION, *END]
    assert (response.sidecar_written, response.caption) == (False, PLAIN_CAPTION)


async def test_vision_failure_writes_nothing(rig: Rig) -> None:
    rig.openai.fails("vision")

    with pytest.raises(AIServiceError):
        await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [*LOOK_UP, *VISION_CALL, *END]


async def test_unusable_vision_reply_is_metered_and_fails(rig: Rig) -> None:
    rig.openai.sees("not json")

    with pytest.raises(AIServiceError):
        await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION_CALL[:-1],
        "log WARNING vision_json_retry",
        "openai vision json",
        "log vision_analysis",
        "usage.emit 200",
        *END,
    ]


async def test_caption_failure_tries_the_plain_caption_and_then_fails(rig: Rig) -> None:
    rig.openai.fails("caption")

    with pytest.raises(AIServiceError):
        await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        "log ERROR web_sd_caption_error",
        "openai caption",
        *END,
    ]


@pytest.mark.parametrize("stage", ["vision", "caption"])
async def test_ai_time_limit(rig: Rig, stage: str) -> None:
    """Out of time in the caption call, the plain caption is still asked for; the workflow stops at once."""
    rig.openai.hangs(stage)
    service = rig.service()
    service._settings = service._settings.model_copy(
        update={"ai_stage_timeout_seconds": 0.05 if stage == "vision" else 0.5}
    )

    with pytest.raises(AIUnavailableError, match="ai stage timeout"):
        await service.analyze_and_caption(IMAGE)

    after = {
        "vision": [*VISION_CALL],
        "caption": [*VISION, *HISTORY, *CAPTION_CALL, "log ERROR web_sd_caption_error", "openai caption"],
    }
    assert rig.trace.take() == [*LOOK_UP, *after[stage], *END]


async def test_history_read_failure_does_not_stop_analyze(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Logged at DEBUG only, so not in the list; the workflow logs a warning."""

    async def down(*_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("database")

    monkeypatch.setattr(CaptionStore, "fetch_recent_with_angles_by_platform", down)

    response = await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR,
        *END,
    ]
    assert response.caption == EMAIL_TEXT


async def test_sidecar_write_failure_is_reported(rig: Rig) -> None:
    rig.clients.storage.sidecar_fails = True

    response = await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR[:3],
        "log ERROR web_sidecar_upload_error",
        "catalog_hooks.record_analysis a.jpg sidecar_written=False",
        *END,
    ]
    assert (response.sidecar_written, response.caption) == (False, EMAIL_TEXT)


async def test_sd_captions_off_keeps_the_stored_sd_line(rig: Rig) -> None:
    """With the model and the version that wrote it."""
    rig.clients.storage.sidecars[IMAGE] = sidecar(model="old-model", sd_version="v0.9")
    config = run_config().openai.model_copy(update={"sd_caption_enabled": False})

    response = await rig.service(openai=config).analyze_and_caption(IMAGE, force_refresh=True)

    assert rig.trace.take() == [
        "storage.list_images",
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=regenerate +angles +model_version",
        "storage.download_sidecar_if_exists a.jpg",
        *SIDECAR,
        *END,
    ]
    assert response.sd_caption is None
    assert rig.clients.written_sidecar() == sidecar(
        model="old-model",
        sd_version="v0.9",
        captions=(
            f'# caption_generated: {{"telegram": "{TELEGRAM_TEXT}", "email": "{EMAIL_TEXT}"}}\n'
            '# caption_angles: {"telegram": "sensation", "email": "moment"}\n'
        ),
    )


async def test_caption_with_an_unlisted_link_is_kept(rig: Rig) -> None:
    """The operator reviews these captions. The workflow rejects such a caption, as nobody sees it first."""
    linked = "See https://evil.example now"
    rig.openai.writes(lambda _n, platform: linked if platform == "email" else "Quiet rope.")

    response = await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR,
        *END,
    ]
    assert response.platform_captions == {"telegram": "Quiet rope.", "email": linked}
    assert f'"email": "{linked}"' in rig.clients.written_sidecar()


async def test_kept_caption_that_breaks_a_rule_is_in_the_answer(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """PUB-139 AC3: every email draft scores 1."""
    monkeypatch.setattr(get_static_config().service_limits.ai, "caption_candidates", 2)
    service = rig.service()

    class Judge:
        async def score(self, _analysis: Any, caption: str, *_args: Any, **_kwargs: Any) -> JudgeVerdict:
            return JudgeVerdict(1, "", "invented_sound") if "email" in caption else JudgeVerdict(4, "")

    service.ai_service._judge = Judge()

    response = await service.analyze_and_caption(IMAGE)
    cached = await service.analyze_and_caption(IMAGE)
    rig.trace.take()

    assert response.broken_rules == {"email": "invented_sound"}
    assert (cached.cached, cached.broken_rules) == (True, None)


async def test_regenerate_without_a_usable_caption_keeps_the_stored_captions(rig: Rig) -> None:
    """PUB-058 part C: the sidecar stays as it is, as in a workflow run. Before, its captions were lost."""
    service = rig.service()
    await service.analyze_and_caption(IMAGE)
    before = rig.clients.storage.sidecar_text
    rig.trace.take()
    rig.openai.writes(lambda _n, _platform: "")

    response = await service.analyze_and_caption(IMAGE, force_refresh=True)

    assert rig.trace.take() == [
        *VISION,
        *HISTORY,
        *NO_USABLE_CAPTION,
        "storage.download_sidecar_if_exists a.jpg",
        "log web_stored_captions_kept",
        "catalog_hooks.record_analysis a.jpg sidecar_written=True",
        *END,
    ]
    assert rig.clients.storage.sidecar_text == before
    assert (response.caption, response.platform_captions, response.sidecar_written) == (PLAIN_CAPTION, None, False)

    rig.openai.writes(default_caption_text)
    cached = await service.analyze_and_caption(IMAGE)
    assert (cached.cached, cached.caption) == (True, EMAIL_TEXT)


async def test_unreadable_sidecar_is_not_overwritten_without_captions(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can tell whether it holds captions, so it stays."""
    service = rig.service()
    await service.analyze_and_caption(IMAGE)
    before = rig.clients.storage.sidecar_text

    async def down(*_args: Any) -> None:
        raise StorageError("down")

    monkeypatch.setattr(rig.clients.storage, "download_sidecar_if_exists", down)
    rig.openai.writes(lambda _n, _platform: "")

    response = await service.analyze_and_caption(IMAGE, force_refresh=True)

    assert rig.clients.storage.sidecar_text == before
    assert response.caption == PLAIN_CAPTION


async def test_failing_plain_caption_is_metered(rig: Rig) -> None:
    rig.openai.writes(lambda _n, _platform: "")
    rig.openai.plain_caption = ""

    with pytest.raises(AIServiceError):
        await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        "log WARNING caption_rejected reason=empty platform=telegram",
        "log WARNING caption_rejected reason=empty platform=email",
        "log ERROR web_sd_caption_error",
        "usage.emit 100",
        "openai caption",
        "usage.emit 100",
        *END,
    ]


async def test_ai_time_limit_includes_the_download_and_is_shared(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """150 s for the download, vision, the captions and the plain caption together."""
    clock = Clock()
    service = rig.service()
    clock.install(monkeypatch)
    rig.clients.storage.downloading = clock.passes(10)
    rig.openai.writes(lambda _n, _platform: "")

    async def takes_40_seconds(_kind: str) -> None:
        clock.passes(40)()

    rig.openai.before = takes_40_seconds

    await service.analyze_and_caption(IMAGE)

    assert clock.limits == [140, 100, 60]


async def test_alt_text_feature_off(rig: Rig) -> None:
    response = await rig.service(features={"alt_text_enabled": False}).analyze_and_caption(IMAGE)

    assert response.alt_text is None


async def test_analyze_feature_off_makes_no_ai_call(rig: Rig) -> None:
    response = await rig.service(features={"analyze_caption_enabled": False}).analyze_and_caption(IMAGE)

    assert rig.trace.take() == [*LOOK_UP, "log web_feature_analyze_disabled", *END]
    assert (response.caption, response.sidecar_written) == ("", False)


async def test_history_steers_the_caption_request(rig: Rig) -> None:
    """The same as in the workflow."""
    await rig.clients.publish_earlier_captions()

    await rig.service().analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR,
        *END,
    ]
    prompt = user_text(rig.openai.caption_calls[0])
    assert "Earlier on telegram." in prompt
    assert "Earlier by email." in prompt
    assert '# caption_angles: {"telegram": "moment", "email": "sensation"}\n' in rig.clients.written_sidecar()


async def test_voice_examples_are_picked_by_image_bytes(rig: Rig) -> None:
    """Another seed than the workflow, which uses the content hash: the same image gets other examples."""
    lines = [f"Voice line {i}." for i in range(20)]
    service = rig.service(features={"voice_matching_enabled": True}, content={"voice_profile": lines})

    await service.analyze_and_caption(IMAGE)

    assert rig.trace.take() == [
        *LOOK_UP,
        *VISION,
        *HISTORY,
        "drafts.learned_voice_examples telegram,email",
        *CAPTION_CALL,
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['email', 'telegram'] source=analyze +angles +model_version",
        *SIDECAR,
        *END,
    ]
    request = rig.openai.caption_calls[0]
    prompt = system_text(request) + "\n" + user_text(request)
    assert [line for line in prompt.splitlines() if "Voice line" in line] == [
        "1. Voice line 19.",
        "2. Voice line 15.",
        "3. Voice line 3.",
        "4. Voice line 6.",
    ]
