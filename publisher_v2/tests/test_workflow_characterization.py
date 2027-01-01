"""PUB-058 part B: what a publish run does today, as the ordered log events and client calls.

These tests do not say that the behaviour is right, only what it is. They are there so that code can
move without changing what a run does. A difference is either a mistake or belongs in the PR text.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from caption_pipeline_fakes import fake_image_bytes, install_fake_openai, real_ai_service, system_text, user_text
from run_trace import (
    CONTENT_HASH,
    EMAIL_TEXT,
    IMAGE,
    TELEGRAM_TEXT,
    TENANT,
    Clients,
    Clock,
    OpenAIClient,
    Platform,
    Trace,
    recording,
    run_config,
    sidecar,
)
from sqlalchemy import select
from sqlalchemy import update as sa_update

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.core.exceptions import AIServiceError, AIUnavailableError
from publisher_v2.core.models import AIUsage, WorkflowResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.caption_store import CaptionStore
from publisher_v2.db.models import PublishRecord

PLATFORMS = ["telegram", "email"]
CONTEXT = "+alt_text +analysis_tags +image_filename"

# --- the stages of a run, in order --------------------------------------------------------------

PICK = [
    "publish_store.closed_hashes telegram,email",
    "storage.list_images_with_hashes",
    "catalog.flow_snapshot",
    "log flow_pick reason=catalog_empty mode=random_fallback",
    "storage.download_image a.jpg",
]
PICK_BY_NAME = ["storage.list_images_with_hashes", "storage.download_image a.jpg"]
CLAIM = ["publish_store.posted_platforms", "publish_store.acquire_lease telegram,email"]
VISION_CALL = ["log vision_analysis_start", "openai vision json", "log vision_analysis"]
VISION_DONE = ["usage.emit 100", "log vision_analysis_complete"]
VISION = [*VISION_CALL, "catalog_hooks.record_analysis a.jpg", *VISION_DONE]
CAPTION_CALL = [
    "log caption_generation_start",
    "history.fetch_recent_with_angles_by_platform telegram,email",
    "log caption_history_fetched source=db platforms=",
    "log caption_closing_nudge platforms=",
    "openai caption json",
]
CAPTION_DONE = ["usage.emit_all [100]", "log caption_generated", "log sd_caption_from_vision"]
CAPTION = [
    *CAPTION_CALL,
    "log caption_similarity platform=telegram",
    "log caption_similarity platform=email",
    *CAPTION_DONE,
]
DRAFTS = ["drafts.save_drafts a.jpg ['email', 'telegram'] source=workflow +angles +image_sha256 +model_version"]
SIDECAR = [
    "storage.get_file_metadata a.jpg",
    "log sidecar_upload_start",
    "storage.write_sidecar_text a.jpg",
    "log sidecar_upload_complete",
]
AI_STAGE = [*VISION, *CAPTION, *DRAFTS, *SIDECAR]
# PUB-109: every row says "unknown" before the first platform is called.
SEND = [
    "publish_store.mark telegram=unknown",
    "publish_store.mark email=unknown",
    f"publish telegram {TELEGRAM_TEXT!r} {CONTEXT}",
    f"publish email {EMAIL_TEXT!r} {CONTEXT}",
]
BOTH_PUBLISHED = ["publish_store.mark telegram=published", "publish_store.mark email=published"]
RECORD = [
    "history.save_captions_batch ['email', 'telegram'] source=ai_generated angles=['email', 'telegram']",
    "log caption_history_saved platforms=telegram,email rows_saved=2",
    "drafts.close_published a.jpg ['email', 'telegram']",
    "catalog.mark_published",
]
ARCHIVE = ["storage.archive_image a.jpg", "catalog_hooks.moved a.jpg root->archive"]
END = ["log workflow_timing", "storage_ops.flush"]
# A run that stops before the first send gives its leases back.
RELEASED = ["publish_store.mark email=failed", "publish_store.mark telegram=failed", "storage_ops.flush"]


@dataclasses.dataclass
class Rig:
    """Builds orchestrators whose every client notes its calls in ``trace``."""

    trace: Trace
    clients: Clients
    openai: OpenAIClient

    def orchestrator(
        self, *publishers: Platform, settings: RuntimeSettings | None = None, **config: Any
    ) -> WorkflowOrchestrator:
        """An orchestrator for ``publishers``; by default both platforms succeed."""
        cfg = run_config(**config)
        c = self.clients
        return WorkflowOrchestrator(
            cfg,
            c.noted_storage,
            real_ai_service(cfg.openai),
            list(publishers) or [c.platform(name) for name in PLATFORMS],
            tenant=TENANT,
            usage_meter=c.usage_meter,
            storage_ops_meter=c.ops_meter,
            catalog_hooks=c.hooks,
            image_catalog_store=c.catalog_store,
            settings=settings or RuntimeSettings(),
            **c.stores,
        )

    async def statuses(self) -> dict[str, str]:
        """The stored publish status of each platform."""
        async with self.clients.session_factory() as session:
            rows = (await session.execute(select(PublishRecord))).scalars().all()
        return {row.platform: row.status for row in rows}


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Rig]:
    async with recording(tmp_path) as (trace, clients):
        openai = OpenAIClient(trace, PLATFORMS)
        install_fake_openai(monkeypatch, openai)
        yield Rig(trace, clients, openai)


def _summary(result: WorkflowResult) -> tuple[bool, bool, bool, str | None, str | None]:
    return result.success, result.partial, result.archived, result.error, result.outcome


# --- runs that publish --------------------------------------------------------------------------


async def test_automatic_run_publishes_everywhere(rig: Rig) -> None:
    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [*PICK, *CLAIM, *AI_STAGE, *SEND, *BOTH_PUBLISHED, *RECORD, *ARCHIVE, *END]
    assert _summary(result) == (True, False, True, None, None)
    assert await rig.statuses() == {"telegram": "published", "email": "published"}
    assert rig.clients.written_sidecar() == sidecar(
        sha256=hashlib.sha256(fake_image_bytes(IMAGE)).hexdigest(),
        captions=(
            f'# caption_generated: {{"telegram": "{TELEGRAM_TEXT}", "email": "{EMAIL_TEXT}"}}\n'
            '# caption_angles: {"telegram": "sensation", "email": "moment"}\n'
        ),
    )


async def test_partial_publish_and_its_retry(rig: Rig) -> None:
    """The retry sends the stored email caption to email only, without an AI call, and then archives."""
    orchestrator = rig.orchestrator(rig.clients.platform("telegram"), rig.clients.platform("email", "failed", "ok"))

    first = await orchestrator.execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *AI_STAGE,
        *SEND,
        "publish_store.mark telegram=published",
        "publish_store.mark email=failed",
        "history.save_captions_batch ['telegram'] source=ai_generated angles=['telegram']",
        "log caption_history_saved platforms=telegram rows_saved=1",
        "drafts.close_published a.jpg ['telegram']",
        "catalog.mark_published",
        "log workflow_archive_skipped reason=partial_publish",
        *END,
    ]
    assert _summary(first) == (False, True, False, None, None)
    assert await rig.statuses() == {"telegram": "published", "email": "failed"}

    retry = await orchestrator.execute()

    assert rig.trace.take() == [
        *PICK,
        "publish_store.posted_platforms",
        "publish_store.acquire_lease email",
        "log publish_lease_summary already_published=telegram blocked= owned=email",
        "storage.download_sidecar_if_exists a.jpg",
        "log feature_analyze_caption_skipped reason=captions reused from sidecar",
        "log caption_reused_from_sidecar platforms=email",
        "publish_store.mark email=unknown",
        f"publish email {EMAIL_TEXT!r} {CONTEXT}",
        "publish_store.mark email=published",
        "history.save_captions_batch ['email'] source=ai_generated angles=['email']",
        "log caption_history_saved platforms=email rows_saved=1",
        "drafts.close_published a.jpg ['email']",
        "catalog.mark_published",
        *ARCHIVE,
        *END,
    ]
    assert _summary(retry) == (True, False, True, None, None)


async def test_archive_failure_keeps_the_publish(rig: Rig) -> None:
    rig.clients.storage.archive_fails = True

    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *AI_STAGE,
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        "storage.archive_image a.jpg",
        "log WARNING workflow_archive_failed",
        *END,
    ]
    assert _summary(result) == (True, False, False, None, None)
    assert await rig.statuses() == {"telegram": "published", "email": "published"}


OPERATOR_SEND = [
    "publish_store.mark telegram=unknown",
    "publish_store.mark email=unknown",
    f"publish telegram 'Mine.' {CONTEXT}",
    f"publish email 'Mine too.' {CONTEXT}",
    *BOTH_PUBLISHED,
    "log sidecar_caption_update_start",
    "storage.write_sidecar_text a.jpg",
    "log sidecar_caption_update_complete",
    "history.save_captions_batch ['email', 'telegram'] "
    "source={'telegram': 'manual_override', 'email': 'manual_override'} angles=[]",
    "log caption_history_saved platforms=telegram,email rows_saved=2",
    "drafts.close_published a.jpg ['email', 'telegram']",
    "catalog.mark_published",
]


async def test_operator_captions_without_a_sidecar(rig: Rig) -> None:
    """Vision still runs, for the alt text and the tags; no caption is generated."""
    result = await rig.orchestrator().execute(
        select_filename=IMAGE, caption_overrides={"telegram": "Mine.", "email": "Mine too."}
    )

    assert rig.trace.take() == [
        *PICK_BY_NAME,
        *CLAIM,
        "storage.download_sidecar_if_exists a.jpg",
        *VISION,
        "log caption_overrides_used",
        *OPERATOR_SEND,
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_operator_captions_reuse_the_analysis_in_the_sidecar(rig: Rig) -> None:
    await rig.orchestrator(features={"publish_enabled": False}).execute()
    rig.trace.take()

    result = await rig.orchestrator().execute(
        select_filename=IMAGE, caption_overrides={"telegram": "Mine.", "email": "Mine too."}
    )

    assert rig.trace.take() == [
        *PICK_BY_NAME,
        *CLAIM,
        "storage.download_sidecar_if_exists a.jpg",
        "log feature_analyze_caption_skipped reason=analysis reused from sidecar",
        "log caption_overrides_used",
        *OPERATOR_SEND,
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_one_rejected_caption_stops_that_platform_only(rig: Rig) -> None:
    rig.openai.writes(lambda _n, platform: "See https://evil.example now" if platform == "email" else "Quiet rope.")

    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *VISION,
        *CAPTION_CALL,
        "log WARNING caption_rejected reason=unlisted_link platform=email",
        "log caption_similarity platform=telegram",
        *CAPTION_DONE,
        "drafts.save_drafts a.jpg ['telegram'] source=workflow +angles +image_sha256 +model_version",
        *SIDECAR,
        "publish_store.mark email=failed",
        "publish_store.mark telegram=unknown",
        f"publish telegram 'Quiet rope.' {CONTEXT}",
        "publish_store.mark telegram=published",
        "history.save_captions_batch ['telegram'] source=ai_generated angles=['telegram']",
        "log caption_history_saved platforms=telegram rows_saved=1",
        "drafts.close_published a.jpg ['telegram']",
        "catalog.mark_published",
        "log workflow_archive_skipped reason=partial_publish",
        *END,
    ]
    assert _summary(result) == (False, True, False, None, None)
    assert result.publish_results["email"].error == "no valid caption"


async def test_no_usable_caption_sends_nothing(rig: Rig) -> None:
    """No second caption request, unlike the web analyze path."""
    rig.openai.writes(lambda _n, _platform: "")

    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *VISION,
        *CAPTION_CALL,
        "log WARNING caption_rejected reason=empty platform=telegram",
        "log WARNING caption_rejected reason=empty platform=email",
        "usage.emit 100",
        *CAPTION_DONE[1:],
        "publish_store.mark telegram=failed",
        "publish_store.mark email=failed",
        *END,
    ]
    assert _summary(result) == (False, False, False, None, None)
    assert {r.error for r in result.publish_results.values()} == {"no valid caption"}


async def test_failed_caption_call_is_metered(rig: Rig) -> None:
    """A call can fail after it used tokens, for instance when one of several candidates was unusable."""
    orchestrator = rig.orchestrator()
    error = AIServiceError("down")
    error.usage = AIUsage(response_id="r", total_tokens=70, prompt_tokens=70, completion_tokens=0)

    async def fails(*_args: Any, **_kwargs: Any) -> None:
        raise error

    orchestrator.ai_service.create_multi_caption_pair_from_analysis = fails  # type: ignore[method-assign, assignment]

    with pytest.raises(AIServiceError):
        await orchestrator.execute()

    assert "usage.emit 70" in rig.trace.take()


async def test_history_steers_the_caption_request(rig: Rig) -> None:
    """Earlier texts are in the prompt, and each platform gets an angle it did not have last time."""
    await rig.clients.publish_earlier_captions()

    await rig.orchestrator().execute()

    fetched = "log caption_history_fetched source=db platforms="
    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *[f"{line}email,telegram" if line == fetched else line for line in AI_STAGE],
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        *ARCHIVE,
        *END,
    ]
    prompt = user_text(rig.openai.caption_calls[0])
    assert "Earlier on telegram." in prompt
    assert "Earlier by email." in prompt
    assert '# caption_angles: {"telegram": "moment", "email": "sensation"}\n' in rig.clients.written_sidecar()


async def test_voice_examples_are_picked_by_content_hash(rig: Rig) -> None:
    """The learned examples are read after the history; the picks are fixed per image."""
    lines = [f"Voice line {i}." for i in range(20)]
    await rig.orchestrator(
        features={"voice_matching_enabled": True}, content={"archive": True, "voice_profile": lines}
    ).execute()

    trace = rig.trace.take()
    learned = trace.index("drafts.learned_voice_examples telegram,email")
    assert trace[learned - 1] == "log caption_history_fetched source=db platforms="
    assert trace[:learned] + trace[learned + 1 :] == [
        *PICK,
        *CLAIM,
        *AI_STAGE,
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        *ARCHIVE,
        *END,
    ]
    request = rig.openai.caption_calls[0]
    prompt = system_text(request) + "\n" + user_text(request)
    assert [line for line in prompt.splitlines() if "Voice line" in line] == [
        "1. Voice line 6.",
        "2. Voice line 15.",
        "3. Voice line 11.",
        "4. Voice line 8.",
        "5. Voice line 10.",
        "6. Voice line 16.",
    ]


# --- runs that do not publish -------------------------------------------------------------------


async def test_preview_reads_only(rig: Rig) -> None:
    result = await rig.orchestrator().execute(preview_mode=True)

    assert rig.trace.take() == [
        *PICK,
        "storage.get_temporary_link a.jpg",
        *VISION_CALL,
        *VISION_DONE,
        *CAPTION,
        *END,
    ]
    assert _summary(result) == (True, False, False, None, None)
    assert await rig.statuses() == {}


async def test_dry_publish_reads_only(rig: Rig) -> None:
    result = await rig.orchestrator().execute(dry_publish=True)

    assert rig.trace.take() == [*PICK, *VISION_CALL, *VISION_DONE, *CAPTION, *END]
    assert _summary(result) == (True, False, False, None, None)
    assert await rig.statuses() == {}


async def test_debug_reads_only(rig: Rig) -> None:
    result = await rig.orchestrator(content={"archive": True, "debug": True}).execute()

    assert rig.trace.take() == [
        *PICK,
        *VISION_CALL,
        *VISION_DONE,
        *CAPTION,
        "log workflow_archive_skipped reason=content.debug=true",
        *END,
    ]
    assert _summary(result) == (True, False, False, None, None)
    assert await rig.statuses() == {}


async def test_publish_feature_off_still_stores_the_captions(rig: Rig) -> None:
    result = await rig.orchestrator(features={"publish_enabled": False}).execute()

    assert rig.trace.take() == [*PICK, *AI_STAGE, "log feature_publish_skipped reason=FEATURE_PUBLISH=false", *END]
    assert _summary(result) == (False, False, False, None, None)


async def test_analyze_feature_off_sends_without_text(rig: Rig) -> None:
    result = await rig.orchestrator(features={"analyze_caption_enabled": False}).execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        "log feature_analyze_caption_skipped reason=FEATURE_ANALYZE_CAPTION=false",
        "log feature_caption_generation_skipped reason=FEATURE_ANALYZE_CAPTION=false",
        "publish_store.mark telegram=unknown",
        "publish_store.mark email=unknown",
        "publish telegram '' +image_filename",
        "publish email '' +image_filename",
        *BOTH_PUBLISHED,
        "history.save_captions_batch ['email', 'telegram'] source=ai_generated angles=[]",
        *RECORD[1:],
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_image_that_every_platform_has(rig: Rig) -> None:
    """An automatic run finds nothing left; a run by name archives the image without sending it."""
    await rig.orchestrator().execute()
    rig.trace.take()

    automatic = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        "publish_store.closed_hashes telegram,email",
        "storage.list_images_with_hashes",
        "log nothing_left_to_publish published=1",
        *END,
    ]
    assert _summary(automatic) == (
        False,
        False,
        False,
        "No new images to post (all duplicates)",
        "nothing_left_to_publish",
    )

    by_name = await rig.orchestrator().execute(select_filename=IMAGE)

    assert rig.trace.take() == [
        *PICK_BY_NAME,
        "publish_store.posted_platforms",
        "publish_store.acquire_lease",
        "log publish_lease_summary already_published=email,telegram blocked= owned=",
        "log feature_analyze_caption_skipped reason=nothing left to publish",
        "log feature_caption_generation_skipped reason=nothing left to publish",
        "drafts.close_published a.jpg []",
        "catalog.mark_published only_missing",
        *ARCHIVE,
        *END,
    ]
    assert _summary(by_name) == (True, False, True, None, None)


# --- leases, failures and cancels ---------------------------------------------------------------


async def test_lease_of_another_run_blocks_until_it_expires(rig: Rig) -> None:
    await rig.clients.publish_store.acquire_lease(TENANT, CONTENT_HASH, PLATFORMS)

    blocked = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        "publish_store.platform_states",
        "log publish_lease_summary already_published= blocked=email,telegram owned=",
        "log feature_analyze_caption_skipped reason=nothing left to publish",
        "log feature_caption_generation_skipped reason=nothing left to publish",
        *END,
    ]
    assert _summary(blocked) == (False, False, False, None, None)

    async with rig.clients.session_factory() as session:
        await session.execute(sa_update(PublishRecord).values(leased_at=datetime.now(UTC) - timedelta(hours=2)))
        await session.commit()
    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        "log WARNING publish_lease_reclaimed platform=telegram",
        "log WARNING publish_lease_reclaimed platform=email",
        *AI_STAGE,
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_vision_failure_releases_the_leases(rig: Rig) -> None:
    rig.openai.fails("vision")

    with pytest.raises(AIServiceError):
        await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *VISION_CALL,
        *RELEASED,
    ]
    assert await rig.statuses() == {"telegram": "failed", "email": "failed"}


async def test_run_that_outlives_its_own_lease_does_not_release_it(rig: Rig) -> None:
    async def slow_and_down(_kind: str) -> None:
        await asyncio.sleep(0.03)
        raise RuntimeError("down")

    rig.openai.before = slow_and_down
    settings = RuntimeSettings().model_copy(update={"publish_lease_ttl_seconds": 0.01})

    with pytest.raises(AIServiceError):
        await rig.orchestrator(settings=settings).execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *VISION_CALL,
        "log WARNING publish_lease_release_skipped_expired platforms=email,telegram",
        "storage_ops.flush",
    ]
    assert await rig.statuses() == {"telegram": "leased", "email": "leased"}


async def test_publish_store_down_stops_before_any_paid_call(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down(*_args: Any, **_kwargs: Any) -> set[str]:
        raise ConnectionError("database")

    monkeypatch.setattr(rig.clients.publish_store, "posted_platforms", down)

    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        "publish_store.posted_platforms",
        "log WARNING publish_store_unavailable",
        *END,
    ]
    assert _summary(result) == (False, False, False, "publish_store_unavailable", None)


async def test_caption_failure_releases_the_leases(rig: Rig) -> None:
    rig.openai.fails("caption")

    with pytest.raises(AIServiceError):
        await rig.orchestrator().execute()

    assert rig.trace.take() == [*PICK, *CLAIM, *VISION, *CAPTION_CALL, *RELEASED]
    assert await rig.statuses() == {"telegram": "failed", "email": "failed"}


@pytest.mark.parametrize(
    ("stage", "reached"), [("vision", VISION_CALL), ("caption", [*VISION, *CAPTION_CALL])], ids=["vision", "caption"]
)
async def test_ai_time_limit_releases_the_leases(rig: Rig, stage: str, reached: list[str]) -> None:
    rig.openai.hangs(stage)
    settings = RuntimeSettings().model_copy(update={"ai_stage_timeout_seconds": 0.05 if stage == "vision" else 0.5})

    with pytest.raises(AIUnavailableError, match="ai stage timeout"):
        await rig.orchestrator(settings=settings).execute()

    assert rig.trace.take() == [*PICK, *CLAIM, *reached, *RELEASED]
    assert await rig.statuses() == {"telegram": "failed", "email": "failed"}


async def test_unusable_vision_reply_stops_the_run_unless_the_operator_wrote_the_captions(rig: Rig) -> None:
    rig.openai.sees("not json")
    unusable = [
        "log vision_analysis_start",
        "openai vision json",
        "log WARNING vision_json_retry",
        "openai vision json",
        "log vision_analysis",
        "usage.emit 200",
    ]

    with pytest.raises(AIServiceError):
        await rig.orchestrator().execute()

    assert rig.trace.take() == [*PICK, *CLAIM, *unusable, *RELEASED]

    result = await rig.orchestrator().execute(select_filename=IMAGE, caption_override="Mine.")

    # Without an analysis the platforms get no alt text and no tags.
    assert rig.trace.take() == [
        *PICK_BY_NAME,
        *CLAIM,
        "storage.download_sidecar_if_exists a.jpg",
        *unusable,
        "log WARNING vision_unusable_reply_publish_continues category=json_decode_error",
        "log caption_override_used",
        "publish_store.mark telegram=unknown",
        "publish_store.mark email=unknown",
        "publish telegram 'Mine.' +image_filename",
        "publish email 'Mine.' +image_filename",
        *OPERATOR_SEND[4:],
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_history_read_failure_does_not_stop_the_run(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down(*_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("database")

    monkeypatch.setattr(CaptionStore, "fetch_recent_with_angles_by_platform", down)

    await rig.orchestrator().execute()

    fetched = "log caption_history_fetched source=db platforms="
    failed = "log WARNING caption_history_fetch_failed"
    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *[failed if line == fetched else line for line in AI_STAGE],
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        *ARCHIVE,
        *END,
    ]


async def test_sidecar_write_failure_does_not_stop_the_run(rig: Rig) -> None:
    rig.clients.storage.sidecar_fails = True

    result = await rig.orchestrator().execute()

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *VISION,
        *CAPTION,
        *DRAFTS,
        *SIDECAR[:-1],
        "log ERROR sidecar_upload_error",
        *SEND,
        *BOTH_PUBLISHED,
        *RECORD,
        *ARCHIVE,
        *END,
    ]
    assert _summary(result) == (True, False, True, None, None)


async def test_sd_captions_off_keeps_the_stored_sd_line(rig: Rig) -> None:
    """With the model and the version that wrote it."""
    rig.clients.storage.sidecars[IMAGE] = sidecar(model="old-model", sd_version="v0.9")
    config = run_config().openai.model_copy(update={"sd_caption_enabled": False})

    await rig.orchestrator(features={"publish_enabled": False}, openai=config).execute()

    assert rig.trace.take() == [
        *PICK,
        *VISION,
        *CAPTION[:-1],  # no sd_caption_from_vision
        *DRAFTS,
        "storage.download_sidecar_if_exists a.jpg",
        *SIDECAR,
        "log feature_publish_skipped reason=FEATURE_PUBLISH=false",
        *END,
    ]
    assert rig.clients.written_sidecar() == sidecar(
        sha256=hashlib.sha256(fake_image_bytes(IMAGE)).hexdigest(),
        model="old-model",
        sd_version="v0.9",
        captions=(
            f'# caption_generated: {{"telegram": "{TELEGRAM_TEXT}", "email": "{EMAIL_TEXT}"}}\n'
            '# caption_angles: {"telegram": "sensation", "email": "moment"}\n'
        ),
    )


async def test_new_sd_line_names_the_vision_model(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """Vision writes the SD line, so its model goes in the sidecar; the time of the write is logged."""
    config = run_config().openai.model_copy(update={"vision_model": "gpt-eyes", "caption_model": "gpt-pen"})

    with caplog.at_level("INFO"):
        await rig.orchestrator(openai=config).execute()

    assert "# model_version: gpt-eyes\n" in rig.clients.written_sidecar()
    timing = [r.getMessage() for r in caplog.records if "workflow_timing" in r.getMessage()]
    assert len(timing) == 1
    assert isinstance(json.loads(timing[0])["sidecar_write_ms"], int)


async def test_ai_time_limit_starts_at_vision_and_is_shared(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """150 s from the start of vision, after the download; the caption call gets what vision left."""
    clock = Clock()
    clock.install(monkeypatch)
    rig.clients.storage.downloading = clock.passes(10)

    async def takes_40_seconds(_kind: str) -> None:
        clock.passes(40)()

    rig.openai.before = takes_40_seconds

    await rig.orchestrator().execute(preview_mode=True)

    assert clock.limits == [150, 110]


async def _cancel_at(started: asyncio.Event, orchestrator: WorkflowOrchestrator) -> None:
    run = asyncio.create_task(orchestrator.execute())
    await asyncio.wait_for(started.wait(), timeout=10)
    for _ in range(20):  # let the other tasks of the run finish; loop turns, not time
        await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run


@pytest.mark.parametrize(
    ("stage", "reached"), [("vision", VISION_CALL), ("caption", [*VISION, *CAPTION_CALL])], ids=["vision", "caption"]
)
async def test_cancel_during_the_ai_stage_releases_the_leases(rig: Rig, stage: str, reached: list[str]) -> None:
    await _cancel_at(rig.openai.hangs(stage), rig.orchestrator())

    assert rig.trace.take() == [*PICK, *CLAIM, *reached, *RELEASED]
    assert await rig.statuses() == {"telegram": "failed", "email": "failed"}


async def test_cancel_during_the_send_records_what_is_known(rig: Rig) -> None:
    """Telegram had answered. Email may be out, so its row stays unknown and nothing sends it again."""
    started = asyncio.Event()

    async def hang() -> None:
        started.set()
        await asyncio.Event().wait()

    await _cancel_at(started, rig.orchestrator(rig.clients.platform("telegram"), rig.clients.platform("email", hang)))

    assert rig.trace.take() == [
        *PICK,
        *CLAIM,
        *AI_STAGE,
        *SEND,
        "publish_store.mark telegram=published",
        "publish_store.mark email=unknown",
        "storage_ops.flush",
    ]
    assert await rig.statuses() == {"telegram": "published", "email": "unknown"}
