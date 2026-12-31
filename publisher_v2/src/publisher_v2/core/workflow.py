"""End-to-end publishing workflow: select, analyze, caption, publish, archive.

:class:`WorkflowOrchestrator` is the single place orchestration lives. It owns image
selection and dedup, the per-platform publish leases and their marks (#139), caption
sidecar writes, usage/storage metering, and the preview and dry-publish paths — both of
which must stay side-effect free: no publish, no archive, no state or cache mutation.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import logging
import os
import random
import tempfile
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from publisher_v2.db.caption_draft_store import CaptionDraftStore
    from publisher_v2.db.caption_store import CaptionStore
    from publisher_v2.db.image_catalog_store import ImageCatalogStore
    from publisher_v2.db.publish_store import PlatformState, PublishStore
    from publisher_v2.services.catalog_hooks import CatalogHooks

from publisher_v2.config.runtime_settings import RuntimeSettings, load_runtime_settings
from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.config.static_loader import get_static_config
from publisher_v2.core.exceptions import (
    AIServiceError,
    AIUnavailableError,
    CaptionReplyError,
    FinishOnlyError,
    PublishingError,
    PublishStoreUnavailableError,
    StorageError,
    VisionReplyError,
)
from publisher_v2.core.graceful_stop import GracefulStop
from publisher_v2.core.models import CaptionSpec, ImageAnalysis, PublishResult, WorkflowResult
from publisher_v2.db.publish_store import SEND_STARTED as _SEND_STARTED
from publisher_v2.services.ai import AIService
from publisher_v2.services.flow_pick import PickOutcome, pick_order
from publisher_v2.services.publishers.base import Publisher
from publisher_v2.services.publishers.unavailable import UnavailablePublisher
from publisher_v2.services.storage_protocol import StorageProtocol

if TYPE_CHECKING:
    from publisher_v2.services.storage_ops_meter import StorageOpsMeter
    from publisher_v2.services.usage_meter import UsageMeter

from publisher_v2.utils.caption_links import configured_caption_text, has_unlisted_link
from publisher_v2.utils.captions import (
    angle_history_depth,
    format_caption,
)
from publisher_v2.utils.logging import correlation_id_var, current_correlation_id, elapsed_ms, log_json, now_monotonic
from publisher_v2.utils.state import load_posted, save_posted


@dataclasses.dataclass(slots=True)
class _ImageSelection:
    """Bundle returned by _select_image to keep execute() focused on workflow steps."""

    image_name: str
    content: bytes
    sha256: str
    content_hash: str
    dropbox_list_ms: int | None
    selection_ms: int | None
    error: str | None = None
    # PUB-133: one-line reason for an automatic pick ("flow: ..." or "random: <reason>").
    pick_reason: str | None = None


@dataclasses.dataclass(slots=True)
class _PassedOver:
    """The images automatic selection passes over, counted by reason (PUB-109, PUB-054)."""

    #: ``PublishStore.closed_hashes``: True when the image waits for a delivery check.
    closed: dict[str, bool]
    #: Held back until an operator confirms a delivery: image name -> the hash its rows are stored under.
    held_back: dict[str, str] = dataclasses.field(default_factory=dict)
    #: Published on every enabled platform.
    published: int = 0
    #: Known only from the posted-state file.
    state_file: int = 0

    def skips(self, name: str, key: str, posted: set[str]) -> bool:
        """Whether ``name`` is passed over under ``key`` (content hash or SHA-256); counts it when so."""
        if not key:
            return False
        if key in self.closed:
            if self.closed[key]:
                self.held_back[name] = key
            else:
                self.published += 1
        elif key in posted:
            self.state_file += 1
        else:
            return False
        return True

    def nothing_left_error(self) -> str:
        """The selection error when no candidate remains."""
        if self.held_back:
            return f"No new images to post ({len(self.held_back)} awaiting a delivery check)"
        return "No new images to post (all duplicates)"


@dataclasses.dataclass(slots=True)
class _RunLease:
    """The publish rows one run holds. Never shared between runs of an orchestrator (PUB-109)."""

    content_hash: str = ""
    #: #139: platform -> the ``leased_at`` this run stamped, used to fence its marks.
    tokens: dict[str, datetime] = dataclasses.field(default_factory=dict)
    #: #139: platforms whose row is still ``leased``; nothing was sent to them.
    pending: set[str] = dataclasses.field(default_factory=set)


@dataclasses.dataclass(frozen=True, slots=True)
class _PlannedSend:
    """One publisher call, worked out completely before anything is marked or sent."""

    publisher: Publisher
    image_path: str
    text: str
    context: dict[str, Any]
    timeout: float


# #139: prefix of the WorkflowResult.error a run returns when the file-based
# posted state (no publish store) refuses a re-publish. The web layer maps it to
# a 409 so the operator sees the reason instead of an empty result set.
ALREADY_PUBLISHED_ERROR = "Already published: "

# WorkflowResult.error when the chosen image, or every image, has left the folder.
SELECTED_NOT_FOUND_ERROR = "Selected file not found: "
NO_IMAGES_ERROR = "No images found"

# WorkflowResult.error of a ``finish_only`` run that would still have to send something.
NOT_EVERYTHING_PUBLISHED = "not_everything_published"

# WorkflowResult.outcome of an automatic run that had nothing new to post; also the log event (PUB-054).
NOTHING_LEFT = "nothing_left_to_publish"

# PublishResult.error for a platform whose publish copy could not be rendered.
_VARIANT_FAILED = "variant render failed"

# PublishResult.error for a platform the model wrote no usable caption for.
NO_VALID_CAPTION = "no valid caption"

# PublishResult.error for a platform that was not sent because its row could not be marked first.
_NOT_STARTED = "publish not started: the publish record could not be updated"

# PUB-109: the part of the time after a cancel that publishers get to stop in. The rest is for
# recording the outcomes.
_STOP_SHARE = 0.5


def _row_status(result: PublishResult) -> str:
    """The publish-record status of one result: only a certain failure may be sent again."""
    if result.success:
        return "published"
    return "unknown" if result.ambiguous else "failed"


def _blocked_result(platform: str, state: PlatformState | None) -> PublishResult:
    """The result of a platform this run could not claim, from the state of its row read just after."""
    if state is not None and state.status == "published":
        return PublishResult(success=True, platform=platform, skipped="already_published")
    return PublishResult(
        success=False,
        platform=platform,
        error="publish lease unavailable (in progress or unknown state)",
        # Any other change since the claim means that another run had it.
        skipped="unconfirmed" if state is not None and state.status == "unconfirmed" else "busy",
    )


def _cancelled_result(platform: str) -> PublishResult:
    return PublishResult(success=False, platform=platform, error="publish cancelled", ambiguous=True)


async def _run_send(send: _PlannedSend) -> PublishResult:
    """Call one publisher and turn every way it can end into a result.

    A send that was cut short, by its timeout or by a cancel, may have been delivered: a cancelled
    ``to_thread`` upload goes on in its thread. Only an error the publisher raised by itself is a
    certain failure.
    """
    platform = send.publisher.platform_name
    timeout = asyncio.timeout(send.timeout)
    try:
        async with timeout:
            return await send.publisher.publish(send.image_path, send.text, context=send.context)
    except asyncio.CancelledError:
        # The task belongs to the run, which waits for this result.
        return _cancelled_result(platform)
    except Exception as exc:  # publishers must not raise; one that does must not stop the others
        if timeout.expired() or isinstance(exc, TimeoutError):
            return PublishResult(success=False, platform=platform, error="publish timeout", ambiguous=True)
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            return _cancelled_result(platform)
        from publisher_v2.services.publishers._sanitize import sanitize_publisher_error

        # sanitize_publisher_error() already prepends type(exc).__name__.
        return PublishResult(success=False, platform=platform, error=sanitize_publisher_error(exc))


class WorkflowOrchestrator:
    """Runs one publish attempt end to end for a single tenant."""

    def __init__(
        self,
        config: ApplicationConfig,
        storage: StorageProtocol,
        ai_service: AIService,
        publishers: list[Publisher],
        usage_meter: UsageMeter | None = None,
        storage_ops_meter: StorageOpsMeter | None = None,
        tenant: str = "default",
        caption_store: CaptionStore | None = None,
        publish_store: PublishStore | None = None,
        settings: RuntimeSettings | None = None,
        caption_draft_store: CaptionDraftStore | None = None,
        catalog_hooks: CatalogHooks | None = None,
        image_catalog_store: ImageCatalogStore | None = None,
    ):
        """Wire the collaborators one run needs.

        Args:
            config: Resolved application config for this tenant.
            storage: Storage backend holding the image library.
            ai_service: Vision analysis and caption generation.
            publishers: Platform publishers to fan out to; may be empty.
            usage_meter: Optional AI token/cost meter.
            storage_ops_meter: Optional storage-operation meter.
            tenant: Tenant label used in logs and store keys.
            caption_store: Optional caption history store.
            publish_store: Optional per-platform publish/lease store. When present it owns
                retry semantics, and the coarse file-based posted state no longer vetoes a
                run (#139).
            settings: Runtime tunables, read once here rather than per step (#143).
            caption_draft_store: Optional caption draft store (PUB-100); None makes every
                draft call a no-op.
            image_catalog_store: Optional image-catalog store (PUB-131); PUB-133 reads it for the
                flow-aware pick and records publish history through it.
            catalog_hooks: Optional image-catalog hooks (PUB-131 phase 2); None leaves the
                catalog alone and keeps ``analyze`` as the vision entry point.
        """
        self.config = config
        self.storage = storage
        self.ai_service = ai_service
        self.publishers = publishers
        self._usage_meter = usage_meter
        self._storage_ops_meter = storage_ops_meter
        self._tenant = tenant
        self._caption_store = caption_store
        self._publish_store = publish_store
        self._caption_draft_store = caption_draft_store
        self._catalog_hooks = catalog_hooks
        self._image_catalog_store = image_catalog_store
        # PUB-133: test seam for the flow pick's randomness; None means a fresh ``random.Random()``.
        self._flow_rng: random.Random | None = None
        # #143: tunables are read once, when the orchestrator is built.
        self._settings = settings if settings is not None else load_runtime_settings()
        self.logger = logging.getLogger("publisher_v2.workflow")

    def _already_posted(
        self,
        sha256: str,
        content_hash: str,
        posted_hashes: set[str],
        posted_content_hashes: set[str],
    ) -> bool:
        """#139: file-state guard for an explicitly selected image.

        Only applies without a publish store. With a store, per-platform records
        own retry semantics (a partial publish must stay selectable), so the
        coarse file-based posted set must not veto the run.
        """
        if self._publish_store is not None:
            return False
        return bool((sha256 and sha256 in posted_hashes) or (content_hash and content_hash in posted_content_hashes))

    async def _flow_order(self, candidates: list[tuple[str, str]], image_folder: str, *, managed: bool) -> PickOutcome:
        """PUB-133: the order to try candidates in, ranked by flow or random with the reason; logs one line."""
        rng = self._flow_rng or random.Random()  # nosec B311 - image ordering, not security
        rows = None
        error: str | None = None
        fallback: str | None = None
        if self._settings.flow_pick_disabled:
            fallback = "disabled"
        elif self._image_catalog_store is None:
            fallback = "no_database"
        elif not managed:
            fallback = "storage_not_managed"
        else:
            try:
                rows = await self._image_catalog_store.flow_snapshot(self._tenant)
            except Exception as exc:
                fallback, error = "catalog_read_error", type(exc).__name__
        outcome = pick_order(candidates, rows, image_folder, rng, fallback=fallback, error=error)
        log_json(self.logger, logging.INFO, "flow_pick", **outcome.log_fields)
        return outcome

    def _load_posted(self) -> tuple[set[str], set[str]]:
        """The posted-state file, which only standalone runs use: it knows no tenants (PUB-054)."""
        return load_posted() if self._settings.is_standalone else (set(), set())

    async def _closed_hashes(self) -> dict[str, bool]:
        """Hashes no enabled platform can be sent; True when one awaits a delivery check. Read-only.

        Without an answer selection goes on as if there were none: the claim still refuses to send
        such an image.
        """
        if self._publish_store is None:
            return {}
        platforms = [p.platform_name for p in self.publishers if p.is_enabled()]
        try:
            return await asyncio.wait_for(
                self._publish_store.closed_hashes(self._tenant, platforms),
                timeout=self._settings.publish_claim_timeout_seconds,
            )
        except Exception as exc:  # any store error; see above
            log_json(self.logger, logging.WARNING, "selection_blocked_query_failed", error=type(exc).__name__)
            return {}

    async def _select_image(
        self, select_filename: str | None = None, respect_posted_state: bool = True
    ) -> tuple[_ImageSelection, _PassedOver]:
        """Select the next image to publish; an automatic pick passes over what it could send nowhere."""
        passed = _PassedOver(await self._closed_hashes() if not select_filename else {})
        selection = await self._pick_image(select_filename, respect_posted_state, passed)
        if passed.held_back:
            # The publish records have no filename: this line links each image to its rows.
            log_json(
                self.logger,
                logging.WARNING,
                "selection_skipped_unconfirmed",
                tenant=self._tenant,
                images=[{"image": name, "content_hash": key} for name, key in passed.held_back.items()],
            )
        return selection, passed

    async def _pick_image(
        self, select_filename: str | None, respect_posted_state: bool, passed: _PassedOver
    ) -> _ImageSelection:
        """Apply the dedup logic to the listing and download the chosen image.

        Uses content-hash dedup from the listing when the storage supports it,
        otherwise falls back to the legacy SHA256-only path (test/dummy storages).
        """
        image_folder = self.config.storage_paths.image_folder
        use_metadata = self.storage.supports_content_hashing()

        selected_image = ""
        content = b""
        selected_hash = ""
        selected_content_hash = ""
        dropbox_list_ms: int | None = None
        selection_ms: int | None = None
        pick_reason: str | None = None

        if use_metadata:
            list_start = now_monotonic()
            # A copy: the shuffle below must not reorder a list the storage owns.
            images_with_hashes = list(await self.storage.list_images_with_hashes(image_folder))
            dropbox_list_ms = elapsed_ms(list_start)
            if not images_with_hashes:
                return _ImageSelection("", b"", "", "", dropbox_list_ms, None, error=NO_IMAGES_ERROR)

            selection_start = now_monotonic()
            posted_hashes, posted_content_hashes = self._load_posted()

            if not select_filename:
                # Dropped before the ranking, so its reason describes the image that is chosen.
                images_with_hashes = [
                    (n, ch) for n, ch in images_with_hashes if not passed.skips(n, ch or "", posted_content_hashes)
                ]
                if not images_with_hashes:
                    none_left = passed.nothing_left_error()
                    return _ImageSelection(
                        "", b"", "", "", dropbox_list_ms, elapsed_ms(selection_start), error=none_left
                    )
                outcome = await self._flow_order(
                    [(name, ch or "") for name, ch in images_with_hashes], image_folder, managed=True
                )
                position = {name: i for i, name in enumerate(outcome.order)}
                images_with_hashes.sort(key=lambda item: position[item[0]])
                pick_reason = outcome.summary
            images = [name for name, _ in images_with_hashes]

            if select_filename:
                if select_filename not in images:
                    return _ImageSelection(
                        "",
                        b"",
                        "",
                        "",
                        dropbox_list_ms,
                        elapsed_ms(selection_start),
                        error=f"{SELECTED_NOT_FOUND_ERROR}{select_filename}",
                    )
                selected_image = select_filename
                for name, ch in images_with_hashes:
                    if name == select_filename:
                        selected_content_hash = ch or ""
                        break
                content = await self.storage.download_image(image_folder, selected_image)
                selected_hash = hashlib.sha256(content).hexdigest()
                if respect_posted_state and self._already_posted(
                    selected_hash, selected_content_hash, posted_hashes, posted_content_hashes
                ):
                    return _ImageSelection(
                        "",
                        b"",
                        "",
                        "",
                        dropbox_list_ms,
                        elapsed_ms(selection_start),
                        error=f"{ALREADY_PUBLISHED_ERROR}{select_filename}",
                    )
            else:
                for name, ch in images_with_hashes:
                    blob = await self.storage.download_image(image_folder, name)
                    digest = hashlib.sha256(blob).hexdigest()
                    if passed.skips(name, digest, posted_hashes):
                        continue
                    selected_image = name
                    content = blob
                    selected_hash = digest
                    selected_content_hash = ch or ""
                    break
        else:
            # Legacy path: list_images + SHA256-only dedup
            list_start = now_monotonic()
            # A copy: the shuffle below must not reorder a list the storage owns.
            images = list(await self.storage.list_images(image_folder))
            dropbox_list_ms = elapsed_ms(list_start)
            if not images:
                return _ImageSelection("", b"", "", "", dropbox_list_ms, None, error=NO_IMAGES_ERROR)

            selection_start = now_monotonic()
            posted_hashes, _ = self._load_posted()
            if not select_filename:
                outcome = await self._flow_order([(name, "") for name in images], image_folder, managed=False)
                images = outcome.order
                pick_reason = outcome.summary
            if select_filename:
                if select_filename not in images:
                    return _ImageSelection(
                        "",
                        b"",
                        "",
                        "",
                        dropbox_list_ms,
                        elapsed_ms(selection_start),
                        error=f"{SELECTED_NOT_FOUND_ERROR}{select_filename}",
                    )
                selected_image = select_filename
                content = await self.storage.download_image(image_folder, selected_image)
                selected_hash = hashlib.sha256(content).hexdigest()
                if respect_posted_state and self._already_posted(selected_hash, "", posted_hashes, set()):
                    return _ImageSelection(
                        "",
                        b"",
                        "",
                        "",
                        dropbox_list_ms,
                        elapsed_ms(selection_start),
                        error=f"{ALREADY_PUBLISHED_ERROR}{select_filename}",
                    )
            else:
                for name in images:
                    blob = await self.storage.download_image(image_folder, name)
                    digest = hashlib.sha256(blob).hexdigest()
                    if passed.skips(name, digest, posted_hashes):
                        continue
                    selected_image = name
                    content = blob
                    selected_hash = digest
                    break

        if not selected_image:
            return _ImageSelection(
                "",
                b"",
                "",
                "",
                dropbox_list_ms,
                elapsed_ms(selection_start),
                error=passed.nothing_left_error(),
            )

        selection_ms = elapsed_ms(selection_start)
        return _ImageSelection(
            selected_image,
            content,
            selected_hash,
            selected_content_hash,
            dropbox_list_ms,
            selection_ms,
            pick_reason=pick_reason,
        )

    async def execute(
        self,
        select_filename: str | None = None,
        dry_publish: bool = False,
        preview_mode: bool = False,
        caption_override: str | None = None,
        caption_overrides: dict[str, str] | None = None,
        finish_only: bool = False,
    ) -> WorkflowResult:
        """Run the full workflow once and return its outcome.

        On any exit path, leases this run took but never sent are marked failed so the
        next run can re-lease them — unless the run held them past the lease TTL, in which
        case another run may already own them and the release is left to the TTL (#139).

        The run uses the current request's ID; outside a request it makes one, which all lines
        logged during the run carry.

        A cancelled run still records what it sent (PUB-109): it goes on for at most
        ``publish_claim_timeout_seconds`` and then re-raises the cancellation.

        Args:
            select_filename: Publish this specific image instead of picking the next one.
            dry_publish: Run every step but skip the actual platform calls and state writes.
            preview_mode: Render what would happen; performs no publish, archive, sidecar
                write or state/cache mutation, and populates the preview-only fields of the
                result (analysis, spec, source URL, hash, folder).
            caption_override: Replace the generated caption for every platform.
            caption_overrides: Per-platform caption replacements; blank values are ignored.
            finish_only: Archive an image that every platform already has. When anything would
                still have to be sent, the run stops with ``NOT_EVERYTHING_PUBLISHED`` before it
                takes a lease or writes a caption.

        Returns:
            A WorkflowResult. Expected non-outcomes (nothing to publish, an image already
            published) come back as ``error`` text rather than an exception; an automatic run
            with nothing new to post also has ``outcome`` ``NOTHING_LEFT`` (PUB-054); an error
            prefixed with ``ALREADY_PUBLISHED_ERROR`` means file-based posted state refused
            the re-publish.

        Raises:
            AIServiceError: Vision or caption generation failed or timed out.
            StorageError: The image or its sidecar could not be read or written.
        """
        correlation_id = current_correlation_id()
        if correlation_id is not None:
            return await self._execute(
                correlation_id,
                select_filename,
                dry_publish,
                preview_mode,
                caption_override,
                caption_overrides,
                finish_only,
            )
        correlation_id = str(uuid.uuid4())
        token = correlation_id_var.set(correlation_id)
        try:
            return await self._execute(
                correlation_id,
                select_filename,
                dry_publish,
                preview_mode,
                caption_override,
                caption_overrides,
                finish_only,
            )
        finally:
            correlation_id_var.reset(token)

    async def _execute(
        self,
        correlation_id: str,
        select_filename: str | None,
        dry_publish: bool,
        preview_mode: bool,
        caption_override: str | None,
        caption_overrides: dict[str, str] | None,
        finish_only: bool,
    ) -> WorkflowResult:
        """The run itself, under ``correlation_id``; see ``execute``."""
        caption = ""
        overrides: dict[str, str] = {}
        tmp_path = ""
        variant_paths: dict[str, str] = {}
        publish_results: dict[str, PublishResult] = {}
        lease = _RunLease()
        stop = GracefulStop(self._settings.publish_claim_timeout_seconds)
        publish_targets: list[Publisher] = []
        lease_claimed_at = 0.0
        skip_ai_stage = False
        # PUB-051 AC7: captions a previous partial run generated, reused on its retry.
        reused_captions: dict[str, str] | None = None
        reused_analysis: ImageAnalysis | None = None
        reused_angles: dict[str, str] = {}
        # PUB-081: the sidecar an every-caption publish read before the AI stage ("" = none).
        prefetched_sidecar_text: str | None = None
        sidecar_analysis: ImageAnalysis | None = None
        angles: dict[str, str] = {}
        temp_link = ""
        # #84: re-anchored just before vision runs; initialized here for scope.
        ai_stage_deadline = now_monotonic() + self._settings.ai_stage_timeout_seconds
        analysis = None
        spec = None
        dropbox_list_images_ms: int | None = None
        image_selection_ms: int | None = None
        vision_analysis_ms: int | None = None
        caption_generation_ms: int | None = None
        sidecar_write_ms: int | None = None
        publish_parallel_ms: int | None = None
        archive_ms: int | None = None
        selected_image = ""
        selected_hash = ""
        selected_content_hash = ""

        def _log_timing() -> None:
            log_json(
                self.logger,
                logging.INFO,
                "workflow_timing",
                correlation_id=correlation_id,
                image=selected_image,
                dropbox_list_images_ms=dropbox_list_images_ms,
                image_selection_ms=image_selection_ms,
                vision_analysis_ms=vision_analysis_ms,
                caption_generation_ms=caption_generation_ms,
                sidecar_write_ms=sidecar_write_ms,
                publish_parallel_ms=publish_parallel_ms,
                archive_ms=archive_ms,
                preview_mode=preview_mode,
                dry_publish=dry_publish,
            )

        def _log_nothing_left(published: int) -> None:
            log_json(
                self.logger,
                logging.INFO,
                NOTHING_LEFT,
                tenant=self._tenant,
                published=published,
                held_back=len(passed.held_back),
                state_file=passed.state_file,
                correlation_id=correlation_id,
            )

        def _nothing_done(error: str, outcome: str | None = None) -> WorkflowResult:
            _log_timing()
            return WorkflowResult(
                success=False,
                image_name=selected_image,
                caption="",
                publish_results={},
                archived=False,
                error=error,
                correlation_id=correlation_id,
                outcome=outcome,
            )

        try:
            # 1. Select image
            # #139: preview and dry-publish publish nothing, so the file-based
            # "already posted" veto must not block them — ``--select X --preview``
            # stays the explicit override it has always been.
            sel, passed = await self._select_image(
                select_filename, respect_posted_state=not preview_mode and not dry_publish
            )
            dropbox_list_images_ms = sel.dropbox_list_ms
            image_selection_ms = sel.selection_ms

            if sel.error:
                if select_filename:
                    return _nothing_done(sel.error)
                _log_nothing_left(passed.published)
                return _nothing_done(sel.error, NOTHING_LEFT)

            selected_image = sel.image_name
            selected_hash = sel.sha256
            selected_content_hash = sel.content_hash

            # 2. Save to temp and get temporary link
            suffix = os.path.splitext(selected_image)[1]
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(sel.content)
                tmp.flush()
                tmp_path = tmp.name
            with contextlib.suppress(Exception):
                os.chmod(tmp_path, 0o600)

            # #93 (PERF-2): the bytes are already in hand from the dedup
            # download — vision resizes them locally, so the presigned link
            # (a billed storage op on some backends) is only needed when the
            # legacy URL path is configured or preview wants a display URL.
            vision_uses_bytes = self.config.openai.vision_max_dimension > 0
            if preview_mode or not vision_uses_bytes:
                temp_link = await self.storage.get_temporary_link(
                    self.config.storage_paths.image_folder, selected_image
                )
            analysis_source: str | bytes = sel.content if vision_uses_bytes else temp_link

            # #139: claim the publish lease BEFORE the AI stage. Claiming it after
            # meant a crash in between left a permanently leased row (the image
            # could never be published again), and a double-click paid for a full
            # vision + caption run before discovering it owned nothing.
            enabled_publishers = [p for p in self.publishers if p.is_enabled()]
            lease.content_hash = selected_content_hash or selected_hash
            will_publish = (
                self.config.features.publish_enabled
                and bool(enabled_publishers)
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            )
            publish_targets = list(enabled_publishers)
            if finish_only and not (will_publish and self._publish_store is not None and lease.content_hash):
                # Only the claim can tell that every platform has the post.
                return _nothing_done(NOT_EVERYTHING_PUBLISHED)
            if will_publish and self._publish_store is None and not self._settings.is_standalone:
                # PUB-054: without the store nothing would stop a second post of this image.
                log_json(self.logger, logging.WARNING, "publish_store_unavailable", correlation_id=correlation_id)
                return _nothing_done("publish_store_unavailable")
            if will_publish and self._publish_store is not None and lease.content_hash:
                # Stamped before the claim round-trip so the release fence below
                # can only ever over-estimate how fresh this run's lease is.
                lease_claimed_at = now_monotonic()
                # PUB-086 (#315): the claim commits one lease row per platform, so a
                # cancellation or the claim's own timeout landing mid-claim used to
                # strand the rows already committed. The store records each token
                # into lease.tokens as it leases, and the claim runs as a shielded
                # task: on cancel — however many times — wait for it to finish
                # (bounded by publish_claim_timeout_seconds), hand what it leased to
                # the finally below for a token-fenced release, then re-raise.
                claim = asyncio.create_task(
                    self._claim_publish_targets(
                        lease.content_hash,
                        enabled_publishers,
                        publish_results,
                        correlation_id,
                        lease.tokens,
                        finish_only=finish_only,
                    )
                )
                try:
                    publish_targets = await asyncio.shield(claim)
                except asyncio.CancelledError:
                    # A cancel waits for the bounded claim, so shutdown can overrun by
                    # up to publish_claim_timeout_seconds. asyncio.wait never re-raises
                    # the claim's own outcome, so nothing escapes before the handoff.
                    while not claim.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.wait({claim})
                    lease.pending = set(lease.tokens)
                    # Retrieve the outcome (no "exception never retrieved"); the
                    # outer cancellation is what propagates.
                    with contextlib.suppress(PublishingError, asyncio.CancelledError):
                        claim.result()
                    raise
                except PublishStoreUnavailableError:
                    # PUB-086 AC7: rows the claim committed before it failed are
                    # still this run's; the finally marks them failed (fenced).
                    lease.pending = set(lease.tokens)
                    # AC8 (#186): fail closed. A store is configured but could not
                    # be reached, so nothing is leased and nothing may be published.
                    # Not re-raised: the /publish call site reads success/error off
                    # the result, and the CLI maps success=False to exit 1.
                    return _nothing_done("publish_store_unavailable")
                except FinishOnlyError:
                    return _nothing_done(NOT_EVERYTHING_PUBLISHED)
                lease.pending = {p.platform_name for p in publish_targets}
                # Nothing left to publish: skip the AI stage entirely (it only
                # feeds the publish + sidecar path for this run).
                skip_ai_stage = not publish_targets
                # PUB-051 AC7: a retry of a partial publish (some platforms already
                # posted) reads the captions the first run wrote to the sidecar
                # instead of paying for vision and captioning again.
                already_posted = any(r.success for r in publish_results.values())
                wants_ai_captions = not caption_override and not any(
                    c and c.strip() for c in (caption_overrides or {}).values()
                )
                if publish_targets and already_posted and wants_ai_captions:
                    reuse = await self._reuse_generated_captions(
                        selected_image, [p.platform_name for p in publish_targets], correlation_id
                    )
                    if reuse is not None:
                        reused_captions, reused_analysis, reused_angles = reuse

            # PUB-081: every caption supplied, so a usable sidecar analysis spares the vision call.
            if (
                will_publish
                and publish_targets
                and reused_captions is None
                and self.config.features.analyze_caption_enabled
                and self._every_target_has_operator_caption(publish_targets, caption_override, caption_overrides)
            ):
                prefetch = await self._prefetch_sidecar_analysis(selected_image, selected_hash, correlation_id)
                if prefetch is not None:
                    prefetched_sidecar_text, sidecar_analysis = prefetch

            # 3. Analyze image with vision AI (feature-gated)
            if (
                self.config.features.analyze_caption_enabled
                and not skip_ai_stage
                and reused_captions is None
                and sidecar_analysis is None
            ):
                if not preview_mode:
                    log_json(
                        self.logger,
                        logging.INFO,
                        "vision_analysis_start",
                        image=selected_image,
                        correlation_id=correlation_id,
                    )
                analysis_start = now_monotonic()
                # #84: one shared deadline covers vision AND caption generation.
                ai_stage_deadline = now_monotonic() + self._settings.ai_stage_timeout_seconds
                # PUB-131 AC12: a real run with catalog hooks asks for the labels too; preview,
                # debug and dry-publish keep calling ``analyze`` exactly as before.
                detailed = (
                    getattr(self.ai_service.analyzer, "analyze_detailed", None)
                    if self._catalog_hooks is not None
                    and not preview_mode
                    and not dry_publish
                    and not self.config.content.debug
                    else None
                )
                try:
                    if detailed is not None:
                        vision = await asyncio.wait_for(
                            detailed(analysis_source),
                            timeout=max(0.05, ai_stage_deadline - now_monotonic()),
                        )
                        analysis, vision_usage = vision.analysis, vision.usage
                        if self._catalog_hooks is not None:
                            await self._catalog_hooks.record_analysis(
                                selected_image, vision, data=sel.content if vision_uses_bytes else None
                            )
                    else:
                        analysis, vision_usage = await asyncio.wait_for(
                            self.ai_service.analyzer.analyze(analysis_source),
                            timeout=max(0.05, ai_stage_deadline - now_monotonic()),
                        )
                except TimeoutError as exc:
                    raise AIUnavailableError("ai stage timeout") from exc
                except AIServiceError as exc:
                    # PUB-132: a failed vision call still cost tokens.
                    if self._usage_meter and exc.usage:
                        await self._usage_meter.emit(exc.usage)
                    if not isinstance(exc, VisionReplyError) or not self._every_target_has_operator_caption(
                        publish_targets, caption_override, caption_overrides
                    ):
                        raise
                    # The operator wrote every caption: publish those, without alt text or tags.
                    log_json(
                        self.logger,
                        logging.WARNING,
                        "vision_unusable_reply_publish_continues",
                        category=exc.category,
                        correlation_id=correlation_id,
                    )
                    analysis, vision_usage = None, None
                vision_analysis_ms = elapsed_ms(analysis_start)
                if self._usage_meter and vision_usage:
                    await self._usage_meter.emit(vision_usage)
                if not preview_mode and analysis is not None:
                    log_json(
                        self.logger,
                        logging.INFO,
                        "vision_analysis_complete",
                        image=selected_image,
                        description=analysis.description[:100],
                        mood=analysis.mood,
                        tags=analysis.tags[:5],
                        nsfw=analysis.nsfw,
                        safety_labels=analysis.safety_labels,
                        correlation_id=correlation_id,
                    )
            else:
                log_json(
                    self.logger,
                    logging.INFO,
                    "feature_analyze_caption_skipped",
                    correlation_id=correlation_id,
                    reason=(
                        "nothing left to publish"
                        if skip_ai_stage
                        else "captions reused from sidecar"
                        if reused_captions is not None
                        else "analysis reused from sidecar"
                        if sidecar_analysis is not None
                        else "FEATURE_ANALYZE_CAPTION=false"
                    ),
                )
                if sidecar_analysis is not None:
                    analysis = sidecar_analysis

            # 4. Generate caption from analysis (feature-gated)
            specs = CaptionSpec.for_platforms(self.config)
            spec = next(iter(specs.values()))  # primary spec for backward compat
            caption = ""
            sd_caption = None
            platform_captions: dict[str, str] = {}
            # Platforms the model wrote no usable caption for: nothing is sent to them.
            captionless: set[str] = set()
            # #147: per-platform operator captions win over the legacy single override.
            overrides = {p: c for p, c in (caption_overrides or {}).items() if c and c.strip()}
            if overrides:
                platform_captions = dict(overrides)
                caption = overrides.get("email") or next(iter(overrides.values()))
                sd_caption = None
                log_json(
                    self.logger,
                    logging.INFO,
                    "caption_overrides_used",
                    override_lengths={p: len(c) for p, c in overrides.items()},
                    ai_skipped=True,
                    correlation_id=correlation_id,
                )
            elif caption_override and caption_override.strip():
                caption = caption_override
                sd_caption = None
                log_json(
                    self.logger,
                    logging.INFO,
                    "caption_override_used",
                    override_length=len(caption),
                    ai_skipped=True,
                    correlation_id=correlation_id,
                )
            elif reused_captions is not None:
                # Publishers still get the alt text and tags the first run recorded.
                analysis = reused_analysis
                platform_captions = dict(reused_captions)
                # The angles the first run recorded, so this run's history rows keep them.
                angles = {p: a for p, a in reused_angles.items() if p in platform_captions}
                caption = next(iter(platform_captions.values()), "")
                log_json(
                    self.logger,
                    logging.INFO,
                    "caption_reused_from_sidecar",
                    platforms=list(platform_captions),
                    correlation_id=correlation_id,
                )
            elif self.config.features.analyze_caption_enabled and not skip_ai_stage:
                if analysis is None:
                    raise AIServiceError("Vision analysis is None but caption generation is enabled")
                if not preview_mode:
                    log_json(self.logger, logging.INFO, "caption_generation_start", correlation_id=correlation_id)
                caption_start = now_monotonic()
                # PUB-035: Fetch caption history for context intelligence
                caption_history: dict[str, list[str]] | None = None
                history_angles: dict[str, list[str | None]] | None = None
                history_cfg = get_static_config().ai_prompts.caption_history
                # Caption history is DB-only post-cleanup. When no caption_store
                # is configured we pass None — the storage-scan fallback was
                # removed because it double-listed the folder on every workflow
                # and added 8 extra GETs per publish on the hot path.
                if self._caption_store is not None:
                    try:
                        # PUB-051: the stored angle of each row feeds the content-angle rotation.
                        # Angles are read at least as deep as the pool; caption text stays at window_size.
                        db_rows = await self._caption_store.fetch_recent_with_angles_by_platform(
                            self._tenant,
                            platforms=list(specs.keys()),
                            limit=angle_history_depth(history_cfg.window_size),
                        )
                        db_history = {
                            p: [text for text, _a in rows][: history_cfg.window_size] for p, rows in db_rows.items()
                        }
                        history_angles = {p: [a for _t, a in rows] for p, rows in db_rows.items()}
                        caption_history = db_history
                        history_count = sum(len(v) for v in db_history.values()) if db_history else 0
                        log_json(
                            self.logger,
                            logging.INFO,
                            "caption_history_fetched",
                            source="db",
                            platforms=list(db_history.keys()) if db_history else [],
                            total_captions=history_count,
                            correlation_id=correlation_id,
                        )
                    except Exception:
                        log_json(
                            self.logger,
                            logging.WARNING,
                            "caption_history_fetch_failed",
                            correlation_id=correlation_id,
                            exc_info=True,
                        )

                # PUB-029/PUB-050: sample this image's voice examples when the feature is
                # enabled. Seeded per image so the same image always gets the same lines.
                voice_examples = None
                if self.config.features.voice_matching_enabled and self.config.content.voice_profile:
                    from publisher_v2.services.ai import sample_voice_examples

                    voice_examples = sample_voice_examples(
                        self.config.content.voice_profile,
                        seed_source=(selected_content_hash or selected_hash),
                        platform_tags=self.config.content.voice_profile_tags,
                        platforms=list(specs.keys()),
                    )
                    # PUB-101: blend in the owner's rewritten captions, never one from the history above.
                    if self._caption_draft_store is not None:
                        from publisher_v2.services.ai import add_learned_voice_examples

                        voice_examples = await add_learned_voice_examples(
                            self._caption_draft_store,
                            self._tenant,
                            list(specs.keys()),
                            voice_examples,
                            seed_source=(selected_content_hash or selected_hash),
                            history=caption_history,
                            correlation_id=correlation_id,
                        )

                # Use multi-platform generation if available, fall back to single-caption
                if hasattr(self.ai_service, "create_multi_caption_pair_from_analysis"):
                    try:
                        (
                            platform_captions,
                            sd_caption,
                            caption_usages,
                            angles,
                        ) = await asyncio.wait_for(
                            self.ai_service.create_multi_caption_pair_from_analysis(
                                analysis,
                                specs,
                                history=caption_history,
                                voice_examples=voice_examples,
                                history_angles=history_angles,
                                # Nobody reviews these captions before they are sent.
                                configured_text=configured_caption_text(self.config),
                            ),
                            timeout=max(0.05, ai_stage_deadline - now_monotonic()),
                        )
                    except TimeoutError as exc:
                        raise AIUnavailableError("ai stage timeout") from exc
                    except CaptionReplyError as exc:
                        # Every platform is reported failed below instead of aborting the run.
                        platform_captions, sd_caption, angles = {}, None, {}
                        caption_usages = [exc.usage] if exc.usage else []
                    except AIServiceError as exc:
                        if self._usage_meter and exc.usage:
                            await self._usage_meter.emit(exc.usage)
                        raise
                    captionless = set(specs) - set(platform_captions)
                    # Set primary caption from first platform
                    caption = next(iter(platform_captions.values()), "")
                else:
                    try:
                        caption, sd_caption, caption_usages = await asyncio.wait_for(
                            self.ai_service.create_caption_pair_from_analysis(analysis, spec),
                            timeout=max(0.05, ai_stage_deadline - now_monotonic()),
                        )
                    except TimeoutError as exc:
                        raise AIUnavailableError("ai stage timeout") from exc
                if self._usage_meter and caption_usages:
                    await self._usage_meter.emit_all(caption_usages)
                caption_generation_ms = elapsed_ms(caption_start)
                if not preview_mode:
                    log_json(
                        self.logger,
                        logging.INFO,
                        "caption_generated",
                        caption_length=len(caption),
                        platform_count=len(platform_captions),
                        correlation_id=correlation_id,
                    )
                # PUB-051: the SD prompt now comes from the neutral vision call.
                sd_from_vision = not sd_caption and self.config.openai.sd_caption_enabled and bool(analysis.sd_caption)
                if sd_from_vision:
                    sd_caption = analysis.sd_caption
                    log_json(self.logger, logging.INFO, "sd_caption_from_vision", correlation_id=correlation_id)
                if analysis and sd_caption:
                    analysis = dataclasses.replace(analysis, sd_caption=sd_caption)
                # PUB-100: every model-written caption is kept as a draft.
                if (
                    self._caption_draft_store is not None
                    and platform_captions
                    and not dry_publish
                    and not preview_mode
                    and not self.config.content.debug
                ):
                    caption_model = getattr(getattr(self.ai_service, "generator", None), "model", None)
                    await self._caption_draft_store.save_drafts(
                        self._tenant,
                        selected_image,
                        platform_captions,
                        source="workflow",
                        image_sha256=selected_hash or None,
                        model_version=str(caption_model) if caption_model else None,
                        angles=angles,
                    )
                # PUB-051: the sidecar is written whenever captions were generated, even
                # with no SD prompt (empty first line), so a partial retry can reuse them.
                # With every caption rejected, the captions an earlier run stored are kept.
                has_generated = bool(caption or platform_captions or (sd_caption and not captionless))
                if has_generated and not self.config.content.debug and not dry_publish and not preview_mode:
                    from publisher_v2.services.sidecar import generate_and_upload_sidecar, read_existing_sd_line

                    # PUB-051: no new SD prompt this run keeps the one the sidecar already has.
                    kept_sd = (
                        None
                        if sd_caption
                        else await read_existing_sd_line(
                            self.storage, self.config.storage_paths.image_folder, selected_image, correlation_id
                        )
                    )
                    if sd_from_vision:
                        model_version = getattr(self.ai_service.analyzer, "model", None) or ""
                    elif sd_caption:
                        model_version = getattr(self.ai_service.generator, "sd_caption_model", None) or getattr(
                            self.ai_service.generator, "model", ""
                        )
                    else:
                        model_version = getattr(getattr(self.ai_service, "generator", None), "model", None) or ""
                    if kept_sd is not None:
                        model_version = kept_sd.model_version or model_version
                    # Error already logged inside helper; suppress to continue workflow.
                    # sidecar_write_ms will remain None in workflow_timing on failure.
                    with contextlib.suppress(Exception):
                        sidecar_write_ms = int(
                            await generate_and_upload_sidecar(
                                storage=self.storage,
                                config=self.config,
                                filename=selected_image,
                                analysis=analysis,  # analysis is guaranteed non-None by the guard above
                                sd_caption=sd_caption or (kept_sd.sd_caption if kept_sd else ""),
                                model_version=str(model_version),
                                sha256=selected_hash,
                                correlation_id=correlation_id,
                                log_prefix="sidecar_upload",
                                platform_captions=platform_captions,
                                caption_angles=angles or None,
                                sd_caption_version=(kept_sd.sd_caption_version or None) if kept_sd else None,
                            )
                        )
            else:
                log_json(
                    self.logger,
                    logging.INFO,
                    "feature_caption_generation_skipped",
                    correlation_id=correlation_id,
                    reason="nothing left to publish" if skip_ai_stage else "FEATURE_ANALYZE_CAPTION=false",
                )

            # Last check before sending, on the exact text: covers every caption no operator supplied.
            if not overrides and not (caption_override and caption_override.strip()):
                configured = configured_caption_text(self.config)
                smart = self.config.features.smart_hashtags_enabled
                for p in publish_targets:
                    name = p.platform_name
                    text = platform_captions.get(name, caption)
                    if name not in captionless and has_unlisted_link(name, text, configured, smart_hashtags=smart):
                        captionless.add(name)
                        log_json(
                            self.logger,
                            logging.WARNING,
                            "caption_rejected",
                            event="caption_rejected",
                            platform=name,
                            reason="unlisted_link",
                            correlation_id=correlation_id,
                        )

            # 5. Publish in parallel
            if self.config.features.publish_enabled:
                if enabled_publishers and not self.config.content.debug and not dry_publish and not preview_mode:
                    publish_start = now_monotonic()
                    # Publishers get a temporary copy, so the stored name travels alongside it.
                    context = {**(self._build_publisher_context(analysis) or {}), "image_filename": selected_image}
                    # #85/#139: the per-platform lease was already claimed above,
                    # before the AI stage, so a partial publish never double-posts
                    # and a web double-click publishes once.
                    # #83: render one variant per publisher we're actually about to
                    # call this run, up front, so no publisher ever mutates the
                    # shared temp file mid-gather.
                    # An unavailable platform does no I/O and reports its own reason.
                    captioned = [
                        p
                        for p in publish_targets
                        if p.platform_name not in captionless or isinstance(p, UnavailablePublisher)
                    ]
                    variant_paths = await self._render_publish_variants(tmp_path, captioned)
                    # Every text and timeout is worked out before anything is marked or sent: an
                    # error here still releases every lease (#139).
                    # A platform whose variant did not render is not sent anything.
                    sends = {
                        p.platform_name: _PlannedSend(
                            publisher=p,
                            image_path=variant_paths[p.platform_name],
                            text=format_caption(
                                p.platform_name,
                                platform_captions.get(p.platform_name, caption),
                                smart_hashtags=self.config.features.smart_hashtags_enabled,
                            ),
                            context=context,
                            timeout=self._settings.publish_timeout_for(p.platform_name),
                        )
                        for p in publish_targets
                        if p.platform_name in variant_paths
                    }
                    not_sent = {
                        p.platform_name: PublishResult(
                            success=False,
                            platform=p.platform_name,
                            error=NO_VALID_CAPTION if p.platform_name in captionless else _VARIANT_FAILED,
                        )
                        for p in publish_targets
                        if p.platform_name not in variant_paths
                    }
                    outcomes = await self._publish_and_record(sends, not_sent, lease, stop)
                    publish_results.update({p.platform_name: outcomes[p.platform_name] for p in publish_targets})
                    # Straight after the marks: a cancel at any later step cannot lose it (PUB-109).
                    self._save_posted(publish_results.values(), selected_hash, selected_content_hash)
                    stop.raise_if_cancelled()
                    publish_parallel_ms = elapsed_ms(publish_start)
                else:
                    for p in enabled_publishers:
                        if isinstance(p, UnavailablePublisher):
                            # Does no I/O: reports the platform's fixed failure reason.
                            publish_results[p.platform_name] = await p.publish("", "")
                        elif p.platform_name in captionless:
                            publish_results[p.platform_name] = PublishResult(
                                success=False, platform=p.platform_name, error=NO_VALID_CAPTION
                            )
                        else:
                            publish_results[p.platform_name] = PublishResult(success=True, platform=p.platform_name)
                    if enabled_publishers:
                        publish_parallel_ms = 0
            else:
                log_json(
                    self.logger,
                    logging.INFO,
                    "feature_publish_skipped",
                    correlation_id=correlation_id,
                    reason="FEATURE_PUBLISH=false",
                )

            partial = False
            if publish_results:
                any_success = any(r.success for r in publish_results.values())
                all_success = all(r.success for r in publish_results.values())
                partial = any_success and not all_success
            else:
                any_success = self.config.content.debug if self.config.features.publish_enabled else False
                all_success = any_success

            # PUB-054: the image that was picked turned out, at the claim, to be published everywhere.
            nothing_left = all_success and skip_ai_stage and not select_filename
            if nothing_left:
                _log_nothing_left(passed.published + 1)

            # PUB-051: the sidecar view the override update read, reused for the override angles.
            override_sidecar_view: dict[str, Any] | None = None
            override_sidecar_update_failed = False
            # PUB-035: Update sidecar with published caption when caption_override was used.
            # PUB-109: only when this run sent it somewhere; an ambiguous send may be out there.
            sent_now = [publish_results[p.platform_name] for p in publish_targets if p.platform_name in publish_results]
            if (
                any(r.success or r.ambiguous for r in sent_now)
                and (caption_override or overrides)
                and not sd_caption
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            ):
                from publisher_v2.services.sidecar import update_sidecar_with_caption

                try:
                    update = await update_sidecar_with_caption(
                        storage=self.storage,
                        folder=self.config.storage_paths.image_folder,
                        filename=selected_image,
                        published_caption=caption,
                        # PUB-098: edited only when a submitted text differs from caption_generated.
                        caption_edited=None,
                        correlation_id=correlation_id,
                        published_platform_captions=platform_captions or None,
                        edit_check_captions={
                            p.platform_name: platform_captions.get(p.platform_name, caption) for p in publish_targets
                        },
                        existing_sidecar_text=prefetched_sidecar_text,
                    )
                except Exception:
                    # Error already logged inside the helper; the history save below
                    # records NULL override angles rather than reading the sidecar again.
                    override_sidecar_update_failed = True
                else:
                    sidecar_write_ms = int(update.duration_ms)
                    override_sidecar_view = update.prior_view

            # Save published (formatted) captions to DB for caption history
            if (
                any_success
                # #139: a run that owned nothing skipped the AI stage, so there is
                # no caption to record — the run that did publish already stored it.
                and not skip_ai_stage
                and self._caption_store is not None
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            ):
                try:
                    source = "ai_generated"
                    source_by_platform: dict[str, str] | None = None
                    # Build the actual published text per platform (after format_caption)
                    # and track truncation info for GH #73 monitoring. PUB-051 AC7: only
                    # platforms this run published successfully — a failed platform's
                    # caption was never seen, and an already-posted one is on record.
                    published_captions = self._published_captions(
                        publish_targets, publish_results, platform_captions, caption
                    )
                    truncation_info: dict[str, tuple[bool, int | None]] = {}
                    for platform, formatted in published_captions.items():
                        raw = platform_captions.get(platform, caption)
                        if len(formatted) < len(raw):
                            truncation_info[platform] = (True, len(raw))

                    if caption_override or overrides:
                        submitted_now = {p: platform_captions.get(p, caption) for p in published_captions}
                        # PUB-051: an override the operator left unedited keeps the generated angle.
                        angles = self._override_angles(
                            override_sidecar_view,
                            override_sidecar_update_failed,
                            submitted_now,
                            correlation_id,
                        )
                        # PUB-098: the web UI always submits its captions, so an override is
                        # only "manual" for a platform whose text differs from caption_generated.
                        from publisher_v2.services.sidecar import unedited_platforms

                        source = "manual_override"
                        # A failed sidecar update leaves the view None: no platform is provably unedited.
                        unedited = unedited_platforms(override_sidecar_view, submitted_now)
                        source_by_platform = {
                            p: "ai_generated" if p in unedited else "manual_override" for p in published_captions
                        }
                    caption_model = getattr(getattr(self.ai_service, "generator", None), "model", None)
                    saved = await self._caption_store.save_captions_batch(
                        tenant=self._tenant,
                        captions_by_platform=published_captions,
                        image_filename=selected_image,
                        image_sha256=selected_hash or None,
                        correlation_id=correlation_id,
                        caption_source=source,
                        caption_source_by_platform=source_by_platform,
                        model_version=str(caption_model) if caption_model else None,
                        truncation_info=truncation_info or None,
                        angles_by_platform={p: a for p, a in angles.items() if p in published_captions} or None,
                    )
                    log_json(
                        self.logger,
                        logging.INFO,
                        "caption_history_saved",
                        platforms=list(published_captions.keys()),
                        rows_saved=saved,
                        truncated_platforms=list(truncation_info.keys()),
                        correlation_id=correlation_id,
                    )
                except Exception:  # noqa: S110 — non-critical, don't break workflow
                    log_json(
                        self.logger,
                        logging.WARNING,
                        "caption_history_save_failed",
                        correlation_id=correlation_id,
                    )

            # PUB-100: close the draft of each platform this run published.
            if (
                any_success
                and self._caption_draft_store is not None
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            ):
                published_now = self._published_captions(publish_targets, publish_results, platform_captions, caption)
                await self._caption_draft_store.close_published(
                    self._tenant,
                    selected_image,
                    published_now,
                    submitted={p: platform_captions.get(p, caption) for p in published_now},
                )

            # PUB-131/PUB-133 seam: a publish has succeeded and the image has not moved yet. PUB-133 records
            # the publish on the catalog row here (via self._image_catalog_store), so the archive hook below
            # must keep updating that row in place (store.move) for the column to survive.
            # PUB-054: only a new post moves the date; one that is missing is filled in once all have the post.
            newly_posted = any(r.success for r in sent_now)
            if (
                (newly_posted or all_success)
                and selected_hash
                and self._image_catalog_store is not None
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            ):
                try:
                    now = datetime.now(UTC)
                    if newly_posted:
                        await self._image_catalog_store.mark_published(self._tenant, selected_hash, now)
                    else:
                        await self._image_catalog_store.mark_published(
                            self._tenant, selected_hash, now, only_missing=True
                        )
                except Exception as exc:
                    log_json(
                        self.logger,
                        logging.WARNING,
                        "flow_pick_history_write_failed",
                        correlation_id=correlation_id,
                        error=type(exc).__name__,
                    )

            # 6. Archive if every platform succeeded and not debug
            archived = False
            if (
                all_success
                and self.config.content.archive
                and not self.config.content.debug
                and not dry_publish
                and not preview_mode
            ):
                archive_start = now_monotonic()
                try:
                    stored_as = await self.storage.archive_image(
                        self.config.storage_paths.image_folder,
                        selected_image,
                        self.config.storage_paths.archive_folder,
                    )
                    archived = True
                    if self._catalog_hooks is not None:
                        await self._catalog_hooks.moved(
                            selected_image, source="root", target="archive", stored_as=stored_as
                        )
                except Exception:
                    # Idempotent archive: a previous run may have already moved
                    # the file (state-saved-then-crash before archive completed
                    # on disk). Log and continue rather than retrying — the
                    # image will not be re-published thanks to the saved hash.
                    log_json(
                        self.logger,
                        logging.WARNING,
                        "workflow_archive_failed",
                        correlation_id=correlation_id,
                        image=selected_image,
                        exc_info=True,
                    )
                archive_ms = elapsed_ms(archive_start)
            elif any_success and not preview_mode and not dry_publish:
                if partial:
                    skip_reason = "partial_publish"
                elif not self.config.content.archive:
                    skip_reason = "content.archive=false"
                elif self.config.content.debug:
                    skip_reason = "content.debug=true"
                else:
                    skip_reason = "archive_preconditions_unmet"
                log_json(
                    self.logger,
                    logging.INFO,
                    "workflow_archive_skipped",
                    correlation_id=correlation_id,
                    image=selected_image,
                    reason=skip_reason,
                )

            # Final summary timing log for the workflow
            image_selection_ms = image_selection_ms or 0
            _log_timing()

            return WorkflowResult(
                success=all_success and not nothing_left,
                partial=partial,
                image_name=selected_image,
                caption=caption,
                publish_results=publish_results,
                archived=archived,
                correlation_id=correlation_id,
                platform_captions=platform_captions,
                # Preview mode fields
                image_analysis=analysis if preview_mode else None,
                caption_spec=spec if preview_mode else None,
                source_url=temp_link if preview_mode else None,
                sha256=selected_hash if preview_mode else None,
                image_folder=self.config.storage_paths.image_folder if preview_mode else None,
                pick_reason=sel.pick_reason if preview_mode else None,
                outcome=NOTHING_LEFT if nothing_left else None,
            )
        except asyncio.CancelledError as cancel:
            stop.begin(cancel)  # the lease release below is limited from here on
            raise
        finally:
            if tmp_path and os.path.exists(tmp_path):  # noqa: ASYNC240 — fast local FS check in finally cleanup
                with contextlib.suppress(Exception):
                    os.unlink(tmp_path)
            # #83: remove per-publisher variants alongside the source temp file.
            for variant in variant_paths.values():
                if variant != tmp_path and os.path.exists(variant):  # noqa: ASYNC240 — fast local FS check
                    with contextlib.suppress(Exception):
                        os.unlink(variant)
            # #139: any lease still pending here was never sent — the run aborted
            # (exception or early return) between lease and publish, or the mark
            # before the send did not land (PUB-109) — so mark those rows failed and
            # let the next run re-lease them. Last in the block and kept going
            # through a cancel: a cancellation delivered at this await must neither
            # skip the temp-file cleanup above nor drop the release.
            held_for = now_monotonic() - lease_claimed_at if lease_claimed_at else 0.0
            if lease.pending and held_for >= self._settings.publish_lease_ttl_seconds:
                # #139: this run held the lease past the TTL, so another run may
                # have reclaimed it and be publishing right now. Marking it failed
                # would make it re-leasable mid-publish. Leave it to the TTL.
                log_json(
                    self.logger,
                    logging.WARNING,
                    "publish_lease_release_skipped_expired",
                    correlation_id=correlation_id,
                    platforms=sorted(lease.pending),
                    held_seconds=round(held_for, 1),
                )
                lease.pending = set()
            if lease.pending:
                already_cancelled = stop.cancelled
                await stop.finish(
                    self._mark_results(
                        lease,
                        {
                            platform: PublishResult(
                                success=False, platform=platform, error="run aborted before publish (#139)"
                            )
                            for platform in sorted(lease.pending)
                        },
                    )
                )
                if not already_cancelled:
                    # Swallowing a cancellation that landed here turned an aborted run into
                    # a normal WorkflowResult and lost an outer asyncio.timeout.
                    stop.raise_if_cancelled()

            # PUB-045: flush R2 storage ops counter even in preview mode (real R2 costs).
            # PUB-047 #185: a cancellation delivered during the lease release above
            # re-raises before this line, so that run's drained ops stay in the storage
            # counter until the periodic loop or the next run flushes them — the lease is
            # worth more than a few minutes of billing delay, and nothing is lost. Do not
            # reorder this ahead of the release to "fix" it.
            meter = getattr(self, "_storage_ops_meter", None)
            if meter is not None:
                await meter.flush()

    async def _publish_and_record(
        self,
        sends: dict[str, _PlannedSend],
        not_sent: dict[str, PublishResult],
        lease: _RunLease,
        stop: GracefulStop,
    ) -> dict[str, PublishResult]:
        """Send to every platform in parallel and record each outcome; returns a result per platform.

        PUB-109: with a store, no publisher is called before its row is ``unknown``. From there on
        only a result of the publisher itself changes the row, so a run that dies at any moment
        never leads to a second send.

        A cancel before the first send raises: nothing went out, and the caller releases the leases.
        A cancel after it is absorbed until the outcomes are recorded; the caller then has to call
        ``stop.raise_if_cancelled()``.
        """
        results = dict(not_sent)
        for platform, send in sends.items():
            if isinstance(send.publisher, UnavailablePublisher):
                # Does no I/O: reports the platform's fixed failure reason.
                results[platform] = await send.publisher.publish(send.image_path, send.text)
        ready = {platform: send for platform, send in sends.items() if platform not in results}

        if self._publish_store is not None:
            started = {
                platform: PublishResult(success=False, platform=platform, error=_SEND_STARTED, ambiguous=True)
                for platform in ready
            }
            marked = await stop.finish(self._mark_results(lease, {**results, **started}), share=_STOP_SHARE)
            stop.raise_if_cancelled()
            marked = marked or set()
            lease.pending -= marked
            for platform in ready.keys() - marked:
                results[platform] = PublishResult(success=False, platform=platform, error=_NOT_STARTED)
            ready = {platform: send for platform, send in ready.items() if platform in marked}

        # No await between the first and the last task: nothing can end the run in between.
        tasks = {platform: asyncio.create_task(_run_send(send)) for platform, send in ready.items()}
        if not tasks:
            return results
        try:
            await asyncio.wait(tasks.values())
        except asyncio.CancelledError as cancel:
            stop.begin(cancel)
            for task in tasks.values():
                task.cancel()
            await stop.wait(tasks.values(), share=_STOP_SHARE)
        sent = {
            platform: task.result() if task.done() and not task.cancelled() else _cancelled_result(platform)
            for platform, task in tasks.items()
        }
        if self._publish_store is not None:
            recorded = await stop.finish(self._mark_results(lease, sent)) or set()
            sent = {p: r if p in recorded else dataclasses.replace(r, recorded=False) for p, r in sent.items()}
        return {**results, **sent}

    def _save_posted(self, results: Iterable[PublishResult], sha256: str, content_hash: str) -> None:
        """Add the image to the file-based posted set when it must not be selected again.

        #85: with a publish store, per-platform records own retry logic — only a
        fully published image enters the set, so a partial publish stays selectable
        for the retry run. Without a store the file has no per-platform granularity:
        one platform that has the post, or may have it (PUB-109), is enough, because
        not saving would double-post.

        Runs before the archive step: if the process crashes in between, the next run
        still sees the hash and won't re-publish. The image stays in the source folder
        until a (manual) re-run completes archiving.

        PUB-054: orchestrated runs have no such file; the publish records decide there.
        """
        if not self._settings.is_standalone:
            return
        if self._publish_store is not None:
            record = all(r.success for r in results)
        else:
            record = any(r.success or r.ambiguous for r in results)
        if not record:
            return
        with contextlib.suppress(OSError):
            save_posted(sha256, content_hash)

    async def _claim_publish_targets(
        self,
        lease_hash: str,
        enabled_publishers: list[Publisher],
        publish_results: dict[str, PublishResult],
        correlation_id: str,
        lease_tokens: dict[str, datetime],
        *,
        finish_only: bool = False,
    ) -> list[Publisher]:
        """Lease platforms for this run (#85) and pre-fill publish_results.

        Already-published platforms are recorded as successes (they WERE
        published — a retry run can then complete the archive); platforms
        leased by another run or stuck in ``unknown`` are recorded as failures
        and never re-published automatically; ``skipped`` tells the two apart.
        PUB-047 #186: a store failure now fails *closed* — it raises
        :class:`PublishStoreUnavailableError` instead of falling back to
        publishing everywhere unleased.

        With ``finish_only`` it raises :class:`FinishOnlyError`, before any lease is
        taken, when a platform is not published yet.

        ``lease_tokens`` belongs to the run (PUB-109) and is filled by the store as each
        lease is taken (PUB-086), so a claim cut short by its timeout or a cancellation
        still leaves the caller what it holds. Each token is the ``leased_at`` of its
        row, which fences the later marks (#139).
        """
        store = cast("PublishStore", self._publish_store)  # only called with a store
        blocked: dict[str, PublishResult] = {}

        async def _claim() -> set[str]:
            posted = await store.posted_platforms(self._tenant, lease_hash)
            to_claim = [p.platform_name for p in enabled_publishers if p.platform_name not in posted]
            if finish_only and to_claim:
                raise FinishOnlyError("not every platform is published")
            lease_tokens.update(await store.acquire_lease(self._tenant, lease_hash, to_claim, owned=lease_tokens))
            not_owned = [name for name in to_claim if name not in lease_tokens]
            if not_owned:
                states = await store.platform_states(self._tenant, lease_hash)
                blocked.update({name: _blocked_result(name, states.get(name)) for name in not_owned})
            return posted

        try:
            # One budget covers both round-trips. At the default 10s it fires well
            # before asyncpg's 30s command_timeout — that timeout is not redundant,
            # it still bounds CaptionStore and every other DB call that is not
            # wrapped in a claim budget, so don't "simplify" either one away.
            already_published = await asyncio.wait_for(_claim(), timeout=self._settings.publish_claim_timeout_seconds)
        except FinishOnlyError:
            raise
        except Exception as exc:
            log_json(
                self.logger,
                logging.WARNING,
                "publish_store_unavailable",
                correlation_id=correlation_id,
                exc_info=True,
            )
            raise PublishStoreUnavailableError("publish store unavailable during lease claim") from exc
        owned = set(lease_tokens)
        for name in already_published:
            publish_results[name] = PublishResult(success=True, platform=name, skipped="already_published")
        publish_results.update(blocked)
        if already_published or blocked:
            log_json(
                self.logger,
                logging.INFO,
                "publish_lease_summary",
                correlation_id=correlation_id,
                already_published=sorted(already_published),
                blocked=sorted(blocked),
                owned=sorted(owned),
            )
        return [p for p in enabled_publishers if p.platform_name in owned]

    async def _mark_publish(
        self,
        lease_hash: str,
        platform: str,
        status: str,
        lease_tokens: dict[str, datetime],
        *,
        post_id: str | None = None,
        error: str | None = None,
    ) -> bool:
        """Best-effort per-platform record (#85); returns whether it landed. Never breaks the run.

        A platform without a lease token is refused: the store would write it unfenced.
        """
        if self._publish_store is None or not lease_hash:
            return False
        lease_token = lease_tokens.get(platform)
        if lease_token is None:
            log_json(self.logger, logging.WARNING, "publish_record_mark_without_lease", platform=platform)
            return False
        try:
            return await self._publish_store.mark(
                self._tenant,
                lease_hash,
                platform,
                status,
                post_id=post_id,
                error=error,
                lease_token=lease_token,
            )
        except Exception:
            log_json(self.logger, logging.WARNING, "publish_record_mark_failed", platform=platform, exc_info=True)
            return False

    async def _mark_results(self, lease: _RunLease, results: dict[str, PublishResult]) -> set[str]:
        """Record several results at once; returns the platforms whose record landed."""
        landed = await asyncio.gather(
            *[
                self._mark_publish(
                    lease.content_hash,
                    platform,
                    _row_status(result),
                    lease.tokens,
                    post_id=result.post_id,
                    error=result.error,
                )
                for platform, result in results.items()
            ]
        )
        return {platform for platform, ok in zip(results, landed, strict=True) if ok}

    def _published_captions(
        self,
        publish_targets: list[Publisher],
        publish_results: dict[str, PublishResult],
        platform_captions: dict[str, str],
        caption: str,
    ) -> dict[str, str]:
        """The formatted text of each platform this run published successfully.

        PUB-051 AC7: a failed platform's caption was never seen, and an already-posted
        one is on record, so neither is included.
        """
        published: dict[str, str] = {}
        for p in publish_targets:
            result = publish_results.get(p.platform_name)
            if result and result.success:
                published[p.platform_name] = format_caption(
                    p.platform_name,
                    platform_captions.get(p.platform_name, caption),
                    smart_hashtags=self.config.features.smart_hashtags_enabled,
                )
        return published

    async def _render_publish_variants(self, tmp_path: str, publishers: list[Publisher]) -> dict[str, str]:
        """Render one re-encoded variant per publisher before the publish gather (#83).

        Widths come from platform_limits.yaml (``resize_width_px``); platforms
        without a width get a re-encoded copy at full size. Publish copies are
        re-encoded without embedded metadata, and the source file is never handed
        to a publisher: a platform whose render fails is left out of the result.
        Publishers never resize — the same shared temp file used to be rewritten
        to 1280 and 1080 concurrently while email attached it mid-write.
        """
        from publisher_v2.utils.images import render_clean_variant

        limits = get_static_config().platform_limits
        base, suffix = os.path.splitext(tmp_path)
        variants: dict[str, str] = {}
        for publisher in publishers:
            platform = publisher.platform_name
            width = getattr(getattr(limits, platform, None), "resize_width_px", None)
            try:
                # render_clean_variant removes its own partial output when the save fails.
                out_path = await asyncio.to_thread(
                    render_clean_variant, tmp_path, f"{base}.{platform}{suffix}", width or None
                )
            except Exception:
                log_json(
                    self.logger,
                    logging.WARNING,
                    "publish_variant_render_failed",
                    platform=platform,
                )
                continue
            try:
                os.chmod(out_path, 0o600)  # noqa: ASYNC240 — fast local FS call
            except OSError:
                # Tightening permissions is best effort: the rendered variant is still used.
                log_json(
                    self.logger,
                    logging.WARNING,
                    "publish_variant_chmod_failed",
                    platform=platform,
                )
            variants[platform] = out_path
        return variants

    async def _read_sidecar_text(self, filename: str) -> str:
        """The raw sidecar text of ``filename``, or "" when it has no sidecar. May raise."""
        blob = await self.storage.download_sidecar_if_exists(self.config.storage_paths.image_folder, filename)
        return blob.decode("utf-8", errors="replace") if blob else ""

    async def _read_sidecar_view(self, filename: str) -> dict[str, Any] | None:
        """The rehydrated sidecar view of ``filename``, or None when it has no sidecar. May raise."""
        from publisher_v2.services.sidecar_parser import rehydrate_sidecar_view

        text = await self._read_sidecar_text(filename)
        if not text:
            return None
        return rehydrate_sidecar_view(text, source=filename)

    @staticmethod
    def _analysis_from_sidecar_meta(meta: dict[str, Any]) -> ImageAnalysis:
        """The tags and alt text a sidecar's metadata recorded, as an ``ImageAnalysis``."""
        tags = meta.get("tags")
        alt_text = meta.get("alt_text")
        return ImageAnalysis(
            description="",
            mood="",
            tags=[str(t) for t in tags] if isinstance(tags, list) else [],
            alt_text=alt_text if isinstance(alt_text, str) and alt_text.strip() else None,
        )

    async def _prefetch_sidecar_analysis(
        self, filename: str, selected_hash: str, correlation_id: str
    ) -> tuple[str, ImageAnalysis | None] | None:
        """PUB-081: read the sidecar once before the AI stage of an every-caption publish.

        Returns ``(text, analysis)``: ``text`` is the raw sidecar ("" when there is none), handed
        on to the override sidecar update so it does not download again; ``analysis`` is rebuilt
        from the metadata when it holds a non-empty ``tags`` list and either no ``sha256`` or the
        run's own hash, else None (vision runs). A failed read returns None after a content-free
        warning, and the run falls back to vision.
        """
        try:
            text = await self._read_sidecar_text(filename)
            if not text:
                return text, None
            from publisher_v2.services.sidecar_parser import rehydrate_sidecar_view

            meta = rehydrate_sidecar_view(text, source=filename).get("metadata") or {}
        except Exception:
            log_json(self.logger, logging.WARNING, "analysis_reuse_failed", correlation_id=correlation_id)
            return None
        tags = meta.get("tags")
        recorded_hash = meta.get("sha256")
        if not isinstance(tags, list) or not tags or (recorded_hash and recorded_hash != selected_hash):
            return text, None
        return text, self._analysis_from_sidecar_meta(meta)

    def _override_angles(
        self,
        view: dict[str, Any] | None,
        read_failed: bool,
        published: dict[str, str],
        correlation_id: str,
    ) -> dict[str, str]:
        """PUB-051: the sidecar angle of each published override the operator left unedited.

        ``view`` is the sidecar view ``update_sidecar_with_caption`` already read
        (None when there was no sidecar, or the update did not run), so this makes
        no storage call of its own. An override equal (after ``strip()``) to the
        sidecar's ``caption_generated[platform]`` keeps ``caption_angles[platform]``;
        any other platform gets no angle. When that read failed there are no angles
        and a content-free warning is logged.
        """
        if read_failed:
            log_json(self.logger, logging.WARNING, "caption_override_angles_failed", correlation_id=correlation_id)
            return {}
        if view is None:
            return {}
        from publisher_v2.services.sidecar import unedited_platforms

        recorded: dict[str, str] = view.get("caption_angles") or {}
        return {p: recorded[p] for p in unedited_platforms(view, published) if p in recorded}

    async def _reuse_generated_captions(
        self, filename: str, platforms: list[str], correlation_id: str
    ) -> tuple[dict[str, str], ImageAnalysis, dict[str, str]] | None:
        """PUB-051 AC7: the captions an earlier run generated for ``platforms``, from its sidecar.

        Returns ``(captions, analysis, angles)`` only when the sidecar's ``caption_generated``
        covers every platform; ``analysis`` is rebuilt from the sidecar metadata so
        publishers still get alt text and tags, and ``angles`` is the sidecar's
        ``caption_angles``. Read-only; any problem returns None and the run pays
        for a fresh AI stage as before.
        """
        try:
            view = await self._read_sidecar_view(filename)
            if view is None:
                return None
        except Exception:
            log_json(self.logger, logging.WARNING, "caption_reuse_failed", correlation_id=correlation_id)
            return None
        generated = view.get("caption_generated") or {}
        captions = {p: generated[p] for p in platforms if isinstance(generated.get(p), str) and generated[p].strip()}
        if len(captions) != len(platforms):
            return None
        # A stored caption may never have been reviewed: one with an unknown link is written again.
        configured = configured_caption_text(self.config)
        smart = self.config.features.smart_hashtags_enabled
        if any(has_unlisted_link(p, text, configured, smart_hashtags=smart) for p, text in captions.items()):
            return None
        analysis = self._analysis_from_sidecar_meta(view.get("metadata") or {})
        return captions, analysis, dict(view.get("caption_angles") or {})

    @staticmethod
    def _every_target_has_operator_caption(
        targets: list[Publisher], caption_override: str | None, caption_overrides: dict[str, str] | None
    ) -> bool:
        """True when the operator supplied a non-blank caption for every publish target (PUB-132)."""
        if not targets:
            return False
        if caption_override and caption_override.strip():
            return True
        supplied = {p for p, c in (caption_overrides or {}).items() if c and c.strip()}
        return all(t.platform_name in supplied for t in targets)

    def _build_publisher_context(self, analysis: ImageAnalysis | None) -> dict[str, Any] | None:
        if analysis is None:
            return None
        tags = analysis.tags
        context: dict[str, Any] = {"analysis_tags": tags} if tags is not None else {}

        if self.config.features.alt_text_enabled and analysis.alt_text:
            context["alt_text"] = analysis.alt_text

        return context or None

    async def _curate_image(
        self,
        filename: str,
        target_subfolder: str | None,
        *,
        action: str,
        preview_mode: bool = False,
        dry_run: bool = False,
    ) -> str:
        """Internal helper for Keep/Remove-style curation actions; returns the stored filename.

        When preview_mode or dry_run is True, this prints a human-readable
        description of the intended move and performs no storage operations.
        """
        if not target_subfolder:
            raise StorageError(f"Cannot {action} image {filename!r}: target subfolder is not configured")

        source_folder = self.config.storage_paths.image_folder

        if preview_mode or dry_run:
            # Non-destructive path (#96): no console printing here — the
            # orchestrator returns data; presentation belongs to the caller.
            log_json(
                self.logger,
                logging.INFO,
                "workflow_curation_preview",
                image=filename,
                action=action,
                source_folder=source_folder,
                target_subfolder=target_subfolder,
            )
            return filename

        # Live move via a server-side storage move.
        log_json(
            self.logger,
            logging.INFO,
            "workflow_curation_start",
            image=filename,
            action=action,
            source_folder=source_folder,
            target_subfolder=target_subfolder,
        )
        stored_as = await self.storage.move_image_with_sidecars(source_folder, filename, target_subfolder)
        log_json(
            self.logger,
            logging.INFO,
            "workflow_curation_complete",
            image=filename,
            stored_as=stored_as,
            action=action,
            source_folder=source_folder,
            target_subfolder=target_subfolder,
        )
        return stored_as

    async def keep_image(
        self,
        filename: str,
        *,
        preview_mode: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Move an image (and its sidecars) into the configured keep folder."""
        if not self.config.features.keep_enabled:
            raise StorageError("Keep feature is disabled via FEATURE_KEEP_CURATE toggle")
        stored_as = await self._curate_image(
            filename=filename,
            target_subfolder=self.config.storage_paths.folder_keep,
            action="keep",
            preview_mode=preview_mode,
            dry_run=dry_run,
        )
        if self._catalog_hooks is not None and not preview_mode and not dry_run:
            await self._catalog_hooks.moved(filename, source="root", target="keep", stored_as=stored_as)

    async def remove_image(
        self,
        filename: str,
        *,
        preview_mode: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Move an image (and its sidecars) into the configured remove folder."""
        if not self.config.features.remove_enabled:
            raise StorageError("Remove feature is disabled via FEATURE_REMOVE_CURATE toggle")
        await self._curate_image(
            filename=filename,
            target_subfolder=self.config.storage_paths.folder_remove,
            action="remove",
            preview_mode=preview_mode,
            dry_run=dry_run,
        )
        if self._catalog_hooks is not None and not preview_mode and not dry_run:
            await self._catalog_hooks.removed(filename)
        if self._caption_draft_store is not None and not preview_mode and not dry_run:
            await self._caption_draft_store.close_image(self._tenant, filename, "removed")

    async def delete_image(
        self,
        filename: str,
        *,
        preview_mode: bool = False,
        dry_run: bool = False,
    ) -> None:
        """Permanently delete an image (and its sidecars) from storage.

        This is a destructive operation and cannot be undone.
        """
        if not self.config.features.delete_enabled:
            raise StorageError("Delete feature is disabled via FEATURE_DELETE toggle")

        if preview_mode or dry_run:
            log_json(self.logger, logging.INFO, "workflow_delete_preview", image=filename)
            return

        log_json(self.logger, logging.INFO, "workflow_delete_start", image=filename)
        await self.storage.delete_file_with_sidecar(
            self.config.storage_paths.image_folder,
            filename,
        )
        if self._catalog_hooks is not None:
            await self._catalog_hooks.removed(filename)
        if self._caption_draft_store is not None:
            await self._caption_draft_store.close_image(self._tenant, filename, "deleted")
