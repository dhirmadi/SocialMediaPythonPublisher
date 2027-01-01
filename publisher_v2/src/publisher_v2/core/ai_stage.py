"""The AI stage: analyze an image, write its captions, store both (PUB-058).

A publish run (:mod:`publisher_v2.core.workflow`) and web analyze
(:class:`publisher_v2.web.service.WebImageService`) go through the same :class:`AiStage`. What differs
between the two is either in their :class:`StageProfile` or an argument of the step it concerns.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.exceptions import AIServiceError, AIUnavailableError
from publisher_v2.core.models import AIUsage, CaptionSpec, ImageAnalysis
from publisher_v2.services import sidecar
from publisher_v2.services.ai import AIService, VisionResult, add_learned_voice_examples, sample_voice_examples
from publisher_v2.services.storage_protocol import StorageProtocol
from publisher_v2.utils.captions import angle_history_depth
from publisher_v2.utils.logging import log_json, now_monotonic

if TYPE_CHECKING:
    from publisher_v2.db.caption_draft_store import CaptionDraftStore
    from publisher_v2.db.caption_store import CaptionStore
    from publisher_v2.services.usage_meter import UsageMeter


@dataclasses.dataclass(frozen=True, slots=True)
class StageProfile:
    """The log events of one caller; None means that it does not log that step."""

    sidecar_log_prefix: str
    history_failed: str
    history_failed_level: int
    history_fetched: str | None = None
    sd_caption_found: str | None = None


PUBLISH_RUN = StageProfile(
    sidecar_log_prefix="sidecar_upload",
    history_failed="caption_history_fetch_failed",
    history_failed_level=logging.WARNING,
    history_fetched="caption_history_fetched",
    sd_caption_found="sd_caption_from_vision",
)
WEB_ANALYZE = StageProfile(
    sidecar_log_prefix="web_sidecar_upload",
    history_failed="web_caption_history_fetch_failed",
    history_failed_level=logging.DEBUG,
)


@dataclasses.dataclass(frozen=True, slots=True)
class Vision:
    """One vision reply. ``labelled`` holds the catalog labels when they were asked for."""

    analysis: ImageAnalysis
    usage: AIUsage | None
    labelled: VisionResult | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class CaptionContext:
    """What a caption request takes along besides the analysis."""

    history: dict[str, list[str]] | None = None
    history_angles: dict[str, list[str | None]] | None = None
    voice_examples: list[str] | None = None


@dataclasses.dataclass(frozen=True, slots=True)
class Stored:
    """The SD prompt in use, and how long the sidecar took; None when it was not written."""

    sd_caption: str | None
    sidecar_write_ms: int | None


def voice_matching_active(config: ApplicationConfig) -> bool:
    """True when a caption prompt for this tenant carries voice examples.

    A caller that has to hash the whole image for the seed checks this first.
    """
    return bool(config.features.voice_matching_enabled and config.content.voice_profile)


class AiStage:
    """The AI stage of one image. Its time limit starts when the object is made and covers every AI call."""

    def __init__(
        self,
        profile: StageProfile,
        config: ApplicationConfig,
        ai_service: AIService,
        storage: StorageProtocol,
        *,
        tenant: str,
        logger: logging.Logger,
        correlation_id: str | None,
        time_limit_seconds: float,
        usage_meter: UsageMeter | None = None,
        caption_store: CaptionStore | None = None,
        caption_draft_store: CaptionDraftStore | None = None,
    ) -> None:
        """Bind the stage to one tenant's clients and start the clock."""
        self._profile = profile
        self._config = config
        self._ai = ai_service
        self._storage = storage
        self._tenant = tenant
        self._logger = logger
        self._correlation_id = correlation_id
        self._usage_meter = usage_meter
        self._caption_store = caption_store
        self._caption_draft_store = caption_draft_store
        # #84: one shared deadline, so a hung upstream cannot hold a request past Heroku's limit.
        self._deadline = now_monotonic() + time_limit_seconds

    async def _in_time[T](self, call: Awaitable[T]) -> T:
        try:
            return await asyncio.wait_for(call, timeout=max(0.05, self._deadline - now_monotonic()))
        except TimeoutError as exc:
            raise AIUnavailableError("ai stage timeout") from exc

    async def meter(self, usage: AIUsage | None) -> None:
        """Report the tokens of one AI call, if there are any."""
        if self._usage_meter and usage:
            await self._usage_meter.emit(usage)

    async def analyze(self, source: str | bytes, *, with_labels: bool) -> Vision:
        """Ask vision about the image; the caller meters the usage of the reply.

        ``with_labels`` asks for the catalog labels too (PUB-131), if the analyzer can.

        Raises:
            AIServiceError: Vision failed. Its usage is metered already: a failed call costs tokens (PUB-132).
        """
        analyzer = self._ai.analyzer
        detailed = getattr(analyzer, "analyze_detailed", None) if with_labels else None
        try:
            if detailed is not None:
                labelled: VisionResult = await self._in_time(detailed(source))
                return Vision(labelled.analysis, labelled.usage, labelled)
            analysis, usage = await self._in_time(analyzer.analyze(source))
            return Vision(analysis, usage)
        except AIServiceError as exc:
            await self.meter(exc.usage)
            raise

    async def caption_context(self, specs: dict[str, CaptionSpec], *, voice_seed: str) -> CaptionContext:
        """The earlier captions of each platform and the owner's voice examples.

        ``voice_seed`` picks the examples, so that one image always gets the same ones (PUB-050). It is
        not read without voice matching. A history that cannot be read is logged and left out.
        """
        platforms = list(specs)
        history: dict[str, list[str]] | None = None
        history_angles: dict[str, list[str | None]] | None = None
        if self._caption_store is not None:
            try:
                # PUB-051: angles are read at least as deep as the pool; caption text stays at window_size.
                window = get_static_config().ai_prompts.caption_history.window_size
                rows = await self._caption_store.fetch_recent_with_angles_by_platform(
                    self._tenant, platforms=platforms, limit=angle_history_depth(window)
                )
                history = {p: [text for text, _angle in items][:window] for p, items in rows.items()}
                history_angles = {p: [angle for _text, angle in items] for p, items in rows.items()}
                if self._profile.history_fetched:
                    log_json(
                        self._logger,
                        logging.INFO,
                        self._profile.history_fetched,
                        source="db",
                        platforms=list(history),
                        total_captions=sum(len(texts) for texts in history.values()),
                        correlation_id=self._correlation_id,
                    )
            except Exception:
                level = self._profile.history_failed_level
                log_json(
                    self._logger,
                    level,
                    self._profile.history_failed,
                    correlation_id=self._correlation_id,
                    exc_info=level >= logging.WARNING,
                )

        voice_examples: list[str] | None = None
        if voice_matching_active(self._config):
            voice_examples = sample_voice_examples(
                self._config.content.voice_profile,
                seed_source=voice_seed,
                platform_tags=self._config.content.voice_profile_tags,
                platforms=platforms,
            )
            if self._caption_draft_store is not None:
                # PUB-101: blend in the owner's rewritten captions, never one from the history above.
                voice_examples = await add_learned_voice_examples(
                    self._caption_draft_store,
                    self._tenant,
                    platforms,
                    voice_examples,
                    seed_source=voice_seed,
                    history=history,
                    correlation_id=self._correlation_id,
                )
        return CaptionContext(history, history_angles, voice_examples)

    async def write_captions(
        self,
        analysis: ImageAnalysis,
        specs: dict[str, CaptionSpec],
        context: CaptionContext,
        *,
        configured_text: str | None,
        on_broken_rules: Callable[[dict[str, str]], None] | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Write a caption per platform; returns ``(captions, angles)`` without the platforms that got none.

        ``configured_text`` is the tenant's own text when nobody reviews the captions: one with a link or
        @mention that is not in it is rejected. None skips that check. ``on_broken_rules`` gets the rule
        per platform when a returned caption broke one (PUB-139).

        Raises:
            CaptionReplyError: No platform got a usable caption. The caller meters ``usage``.
            AIServiceError: The call failed or ran out of time. The caller meters ``usage``.
        """
        captions, _sd_caption, usages, angles = await self._in_time(
            self._ai.create_multi_caption_pair_from_analysis(
                analysis,
                specs,
                history=context.history,
                voice_examples=context.voice_examples,
                history_angles=context.history_angles,
                configured_text=configured_text,
                on_broken_rules=on_broken_rules,
            )
        )
        if self._usage_meter and usages:
            await self._usage_meter.emit_all(usages)
        return captions, angles

    async def write_plain_caption(self, analysis: ImageAnalysis, spec: CaptionSpec) -> str:
        """Ask for one caption without history, angles or voice, in the time that is left.

        Raises:
            AIServiceError: This request failed too. Its usage is metered already.
        """
        try:
            caption, usages = await self._in_time(self._ai.create_caption_from_analysis(analysis, spec))
        except AIServiceError as exc:
            await self.meter(exc.usage)
            raise
        if self._usage_meter and usages:
            await self._usage_meter.emit_all(usages)
        return caption

    async def store(
        self,
        filename: str,
        analysis: ImageAnalysis,
        captions: dict[str, str],
        angles: dict[str, str],
        *,
        live: bool,
        draft_source: str,
        write_sidecar: bool,
        image_sha256: str = "",
    ) -> Stored:
        """Keep the captions as drafts (PUB-100) and write the sidecar; nothing is written unless ``live``.

        The SD prompt comes from vision (PUB-051). Without a new one, the line that the sidecar already
        has stays, with the model and the version that wrote it. A failed write is logged, not raised.
        """
        sd_caption = (analysis.sd_caption or None) if self._config.openai.sd_caption_enabled else None
        if sd_caption and self._profile.sd_caption_found:
            log_json(self._logger, logging.INFO, self._profile.sd_caption_found, correlation_id=self._correlation_id)
        caption_model: Any = getattr(self._ai.generator, "model", None)
        if self._caption_draft_store is not None and captions and live:
            await self._caption_draft_store.save_drafts(
                self._tenant,
                filename,
                captions,
                source=draft_source,
                image_sha256=image_sha256 or None,
                model_version=str(caption_model) if caption_model else None,
                angles=angles,
            )
        if not (write_sidecar and live):
            return Stored(sd_caption, None)

        folder = self._config.storage_paths.image_folder
        kept_sd = None
        if sd_caption:
            model_version = getattr(self._ai.analyzer, "model", None) or ""
        else:
            kept_sd = await sidecar.read_existing_sd_line(self._storage, folder, filename, self._correlation_id)
            model_version = (kept_sd.model_version if kept_sd else None) or caption_model or ""
        try:
            write_ms = await sidecar.generate_and_upload_sidecar(
                storage=self._storage,
                config=self._config,
                filename=filename,
                analysis=analysis,
                sd_caption=sd_caption or (kept_sd.sd_caption if kept_sd else ""),
                model_version=str(model_version),
                sha256=image_sha256,
                correlation_id=self._correlation_id,
                log_prefix=self._profile.sidecar_log_prefix,
                platform_captions=captions or None,
                caption_angles=angles or None,
                sd_caption_version=(kept_sd.sd_caption_version or None) if kept_sd else None,
            )
        except Exception:
            return Stored(sd_caption, None)  # logged by the helper
        return Stored(sd_caption, int(write_ms))
