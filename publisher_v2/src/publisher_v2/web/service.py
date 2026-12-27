"""WebImageService: the orchestration layer behind the web admin API.

One instance is built per tenant and owns that tenant's storage adapter, AI
service, publishers and workflow orchestrator, so the FastAPI routes stay thin.
Business logic is delegated to those components rather than duplicated here.

In standalone mode the config is loaded from the environment at construction
time; in orchestrator mode it is a deep copy of the cached runtime config (#86)
and the AI service and workflow orchestrator are bound lazily, because the
credentials behind them are resolved on first use.
"""

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import random
import time
import urllib.parse
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Literal, cast
from weakref import WeakKeyDictionary

from dotenv import load_dotenv
from pydantic import ValidationError

# Load .env early so CONFIG_PATH can come from it (for local development).
# This is idempotent and won't override existing env vars (e.g., on Heroku).
# Called at module import time to avoid test interference.
load_dotenv()

from publisher_v2.config.credentials import SMTPCredentials, TelegramCredentials  # noqa: E402
from publisher_v2.config.loader import load_application_config  # noqa: E402
from publisher_v2.config.openai_resolver import resolve_openai_config  # noqa: E402
from publisher_v2.config.runtime_settings import RuntimeSettings, load_runtime_settings  # noqa: E402
from publisher_v2.config.schema import ApplicationConfig  # noqa: E402
from publisher_v2.config.source import ConfigSource, RuntimeConfig  # noqa: E402
from publisher_v2.config.static_loader import get_static_config  # noqa: E402
from publisher_v2.core.exceptions import (  # noqa: E402
    AIServiceError,
    AIUnavailableError,
    AlreadyPublishedError,
    CaptionCoverageError,
    CredentialResolutionError,
    DeliveryChoiceError,
    FinishOnlyError,
    OrchestratorUnavailableError,
    PlatformSelectionError,
    PublishInProgressError,
    TenantNotFoundError,
)
from publisher_v2.core.models import CaptionSpec, PublishResult, WorkflowResult  # noqa: E402
from publisher_v2.core.workflow import (  # noqa: E402
    ALREADY_PUBLISHED_ERROR,
    NO_IMAGES_ERROR,
    NOT_EVERYTHING_PUBLISHED,
    SELECTED_NOT_FOUND_ERROR,
    WorkflowOrchestrator,
)
from publisher_v2.db import get_session_factory  # noqa: E402
from publisher_v2.db.caption_draft_store import CaptionDraftStore  # noqa: E402
from publisher_v2.db.caption_store import CaptionStore  # noqa: E402
from publisher_v2.db.image_catalog_store import FlowRow, ImageCatalogStore  # noqa: E402
from publisher_v2.db.publish_store import PlatformState, PublishStore  # noqa: E402
from publisher_v2.services.ai import (  # noqa: E402
    AIService,
    CaptionGeneratorOpenAI,
    NullAIService,
    VisionAnalyzerOpenAI,
    VisionResult,
    add_learned_voice_examples,
    sample_voice_examples,
)
from publisher_v2.services.catalog_hooks import CatalogHooks  # noqa: E402
from publisher_v2.services.flow_pick import PickOutcome, pick_order  # noqa: E402
from publisher_v2.services.managed_storage import (  # noqa: E402
    THUMBNAIL_RENDER_VERSION,
    ManagedStorage,
    is_fingerprint,
)
from publisher_v2.services.publishers import build_publishers  # noqa: E402
from publisher_v2.services.publishers.base import Publisher  # noqa: E402
from publisher_v2.services.publishers.unavailable import (  # noqa: E402
    REASON_NOT_CONFIGURED,
    REASON_UNAVAILABLE,
    UnavailablePublisher,
)
from publisher_v2.services.sidecar_parser import rehydrate_sidecar_view  # noqa: E402
from publisher_v2.services.storage_factory import create_storage  # noqa: E402
from publisher_v2.services.storage_ops_meter import StorageOpsMeter  # noqa: E402
from publisher_v2.services.storage_protocol import (  # noqa: E402
    ObjectStorageProtocol,
    StorageProtocol,
    ThumbnailSize,
)
from publisher_v2.services.usage_meter import UsageMeter  # noqa: E402
from publisher_v2.utils.captions import angle_history_depth  # noqa: E402
from publisher_v2.utils.logging import describe_error, log_json  # noqa: E402
from publisher_v2.web.models import (  # noqa: E402
    AnalysisResponse,
    CurationResponse,
    DeliveryState,
    ImageResponse,
    PublishResponse,
)

# How long opening an image may wait for its delivery state.
_DELIVERY_LOOKUP_SECONDS = 2.0


def _delivery_token(etag: str, leased_at: datetime) -> str:
    """Names one delivery of one version of an image."""
    if leased_at.tzinfo is None:  # SQLite returns UTC without a zone
        leased_at = leased_at.replace(tzinfo=UTC)
    return hashlib.sha256(f"{etag}|{leased_at.astimezone(UTC).isoformat()}".encode()).hexdigest()


def _delivery_map(etag: str, states: dict[str, PlatformState]) -> dict[str, DeliveryState]:
    return {
        platform: DeliveryState(
            status=state.status,
            token=_delivery_token(etag, state.leased_at) if state.status == "unconfirmed" else None,
        )
        for platform, state in states.items()
    }


def _publish_status(result: PublishResult, *, debug: bool) -> str:
    """The status an operator sees; ARCHITECTURE.md lists them."""
    if debug and result.success:
        return "not_sent"
    if result.skipped:
        return result.skipped
    if result.success:
        return "published"
    return "unconfirmed" if result.ambiguous else "failed"


def _platform_results(
    result: WorkflowResult, enabled: set[str], *, has_store: bool, debug: bool
) -> dict[str, dict[str, Any]]:
    """The answer per platform, with what an operator can do next."""
    # A platform that was published earlier and is switched off now says nothing about this publish.
    # Whatever this run did itself is always reported.
    outcomes = {
        name: outcome
        for name, outcome in result.publish_results.items()
        if name in enabled or outcome.skipped != "already_published"
    }
    # Without a database one post, or a possible one, blocks the whole image.
    blocked = not has_store and not debug and any(r.success or r.ambiguous for r in outcomes.values())
    results: dict[str, dict[str, Any]] = {}
    for name, outcome in outcomes.items():
        status = _publish_status(outcome, debug=debug)
        results[name] = {
            "success": outcome.success,
            "post_id": outcome.post_id,
            "error": outcome.error,
            "status": status,
            "retryable": status == "failed" and outcome.recorded and not blocked,
        }
    return results


def _platform_caption_dict(view: dict[str, Any], key: str) -> dict[str, str] | None:
    """One of the sidecar's per-platform caption dicts (non-empty strings only)."""
    value = view.get(key)
    if not isinstance(value, dict):
        return None
    out = {str(k): v for k, v in value.items() if isinstance(v, str) and v.strip()}
    return out or None


def _edited_scalar_caption(view: dict[str, Any]) -> str | None:
    """A pre-#147 sidecar's operator edit: the scalar ``caption`` with ``caption_edited``.

    Sidecars written before this change recorded an edit only in the scalar, so
    preferring the AI dict for them would show the original text back for every
    image published before the upgrade — the same symptom the per-platform key
    fixes for new ones.
    """
    metadata = view.get("metadata")
    if not isinstance(metadata, dict):
        return None
    if str(metadata.get("caption_edited", "")).strip().lower() not in ("true", "1", "yes"):
        return None
    caption = view.get("caption")
    return str(caption) if isinstance(caption, str) and caption.strip() else None


def _has_operator_caption(view: dict[str, Any]) -> bool:
    """PUB-051: the sidecar records an operator caption (a ``caption_submitted`` map or an edited ``caption``)."""
    return bool(_platform_caption_dict(view, "caption_submitted")) or _edited_scalar_caption(view) is not None


def _generated_captions(view: dict[str, Any]) -> dict[str, str] | None:
    """#147: what the editors should show — what was submitted, else what the AI wrote.

    ``caption_submitted`` wins: after a publish with operator edits, showing the
    AI's original text back would hide the edits and, on a retry of a failed
    platform, silently re-publish the text the operator had replaced. A legacy
    sidecar carries that edit in the scalar instead, so it is spread across the
    platforms the AI dict knows about rather than being lost to it.
    """
    submitted = _platform_caption_dict(view, "caption_submitted")
    if submitted:
        return submitted
    generated = _platform_caption_dict(view, "caption_generated")
    edited = _edited_scalar_caption(view)
    if edited and generated:
        return dict.fromkeys(generated, edited)
    # No AI dict to spread the edit across: the scalar is served on its own by
    # _select_cached_social_caption, and the UI fills each editor from it.
    return generated


def _voice_matching_active(config: ApplicationConfig) -> bool:
    """True when a caption prompt for this tenant would actually carry voice examples.

    Callers check this *before* building a seed: computing one costs a sha256 over
    the whole image, and on the default tenant (matching off) the result would be
    thrown away. Mirrors the guard at ``core/workflow.py``'s call site.
    """
    if not getattr(config.features, "voice_matching_enabled", False):
        return False
    return bool(getattr(config.content, "voice_profile", None))


def _select_voice_examples(
    config: ApplicationConfig,
    seed_source: str,
    platform_tags: dict[str, list[str]] | None = None,
    platforms: list[str] | None = None,
) -> list[str] | None:
    """Return voice examples to inject into caption prompts (PUB-029/PUB-050).

    None when voice matching is disabled or the profile is empty/unset; otherwise
    the per-image sample for ``seed_source``, token-budget truncated.
    """
    if not _voice_matching_active(config):
        return None
    profile = config.content.voice_profile
    return sample_voice_examples(
        profile,
        seed_source=seed_source,
        platform_tags=platform_tags,
        platforms=platforms,
    )


# #139: without a publish store there is no DB lease, so serialize per-image
# publishes in-process — two concurrent clicks must not both get past the
# file-based "already posted" check. Kept process-wide rather than on the
# service: ``get_service`` is lru_cached, so a second instance needs only a
# first-call race, and a lock held on an instance that loses that race would
# protect nothing.
_PUBLISH_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, OrderedDict[tuple[str, str], asyncio.Lock]] = (
    WeakKeyDictionary()
)
# PUB-107: keyed on the stem, because images that share one share a caption file. Curation,
# upload and the library routes take the same lock through ``image_lock``.
# One lock per (tenant, stem) ever used would grow for the life of the
# process, so old idle ones are dropped; a held lock is never evicted, since the
# next arrival would then build a fresh one and the serialization would be lost.
_PUBLISH_LOCK_MAX_KEYS = 1024


def _publish_lock(tenant: str, filename: str) -> asyncio.Lock:
    """The (tenant, stem of ``filename``) publish lock, scoped to the running event loop."""
    loop = asyncio.get_running_loop()
    per_loop = _PUBLISH_LOCKS.get(loop)
    if per_loop is None:
        per_loop = OrderedDict()
        _PUBLISH_LOCKS[loop] = per_loop
    key = (tenant, os.path.splitext(filename)[0])
    lock = per_loop.get(key)
    if lock is None:
        lock = asyncio.Lock()
    per_loop[key] = lock
    per_loop.move_to_end(key)
    for stale in [k for k in per_loop if len(per_loop) > _PUBLISH_LOCK_MAX_KEYS]:
        if stale == key or per_loop[stale].locked():
            continue
        del per_loop[stale]
    return lock


@contextlib.asynccontextmanager
async def image_lock(tenant: str, filename: str) -> AsyncIterator[None]:
    """Hold the publish lock of ``filename``'s stem; raises ``PublishInProgressError`` at once when it is held.

    It fails fast instead of queueing: a publish can run for minutes, and the caller would hit a
    proxy timeout first.
    """
    lock = _publish_lock(tenant, filename)
    if lock.locked():
        raise PublishInProgressError(f"Another operation on {filename} is in progress")
    async with lock:
        yield


class WebImageService:
    """Thin orchestration layer for the web interface.

    This service delegates to existing storage, AI, and workflow components
    and avoids duplicating business logic wherever possible.
    """

    # Class default so services built without __init__ (test doubles) read "no catalog".
    catalog_hooks: CatalogHooks | None = None
    image_catalog_store: ImageCatalogStore | None = None

    # PUB-100: class default so a service built without __init__ (tests, partial wiring)
    # treats drafts as a no-op, like having no database.
    _caption_draft_store: CaptionDraftStore | None = None

    # Goes up with every change of the folder: a listing that started before one is not cached.
    _listing_generation = 0

    def __init__(
        self,
        runtime: RuntimeConfig | None = None,
        config_source: ConfigSource | None = None,
        settings: RuntimeSettings | None = None,
    ) -> None:
        """Build the per-tenant service and every component it delegates to.

        Args:
            runtime: Orchestrator runtime config for this tenant. ``None``
                selects standalone mode, where config is loaded from
                ``CONFIG_PATH``/``ENV_PATH`` and the environment instead.
            config_source: Config source the runtime came from; needed to reach
                the orchestrator client for usage and storage-ops metering.
            settings: Runtime tunables. #143: read once here and snapshotted for
                the life of the service, so later environment changes do not
                alter behaviour mid-process. Defaults to the process settings.

        Storage, publishers, caption/publish stores and (standalone only) the
        workflow orchestrator are constructed eagerly; the AI service is only
        built when an API key is already available, since in orchestrator mode
        it is resolved lazily. A missing database degrades gracefully: the
        caption and publish stores stay ``None``.
        """
        self.logger = logging.getLogger("publisher_v2.web")
        # #143: runtime tunables are read once, when the service is built.
        self._settings = settings if settings is not None else load_runtime_settings()

        self._runtime = runtime
        self._config_source = config_source

        if runtime is None:
            # Standalone env-first initialization (existing behavior)
            config_path = os.environ.get("CONFIG_PATH")
            env_path = os.environ.get("ENV_PATH")

            # CONFIG_PATH is optional when all required env vars are set
            # (STORAGE_PATHS, PUBLISHERS, OPENAI_SETTINGS)
            cfg = load_application_config(config_path, env_path)
        else:
            # #86: deep-copy so nothing this service does can mutate the
            # runtime config object cached inside the orchestrator source.
            cfg = runtime.config.model_copy(deep=True)

        storage: StorageProtocol = create_storage(cfg, settings=self._settings)

        # AI may be resolved lazily in orchestrator mode (cfg.openai.api_key may be None)
        ai_service: AIService | None = None
        if getattr(cfg.openai, "api_key", None):
            analyzer = VisionAnalyzerOpenAI(cfg.openai)
            generator = CaptionGeneratorOpenAI(cfg.openai)
            ai_service = AIService(analyzer, generator, settings=self._settings)

        publishers: list[Publisher] = build_publishers(cfg)

        self.config = cfg
        self.storage = storage
        self.ai_service = ai_service
        self.publishers = publishers
        # Build usage meter for orchestrated mode
        self._usage_meter: UsageMeter | None = None
        if runtime is not None and config_source is not None:
            client = getattr(config_source, "orchestrator_client", None)
            if client is not None:
                self._usage_meter = UsageMeter(client=client, tenant_id=runtime.tenant)

        # PUB-045: Build storage ops meter when feature is enabled in orchestrator mode
        # with ManagedStorage. Standalone mode is unaffected (meter stays None).
        self._storage_ops_meter: StorageOpsMeter | None = None
        self._init_storage_ops_meter()

        # Caption history DB store (optional — graceful degradation if no DB)
        self._caption_store: CaptionStore | None = None
        self._publish_store: PublishStore | None = None
        # PUB-100: caption drafts and their outcomes; None without a database.
        self._caption_draft_store = None
        sf = get_session_factory()
        if sf is not None:
            self._caption_store = CaptionStore(sf, settings=self._settings)
            self._caption_draft_store = CaptionDraftStore(sf, settings=self._settings)
            self._publish_store = PublishStore(sf, lease_ttl_seconds=self._settings.publish_lease_ttl_seconds)

        self._tenant = runtime.tenant if runtime is not None else "default"

        # PUB-131 phase 2: catalog hooks need a database and managed (R2) storage.
        # The store is kept for PUB-133, which reads and marks rows through it; hooks wrap their own.
        self.image_catalog_store: ImageCatalogStore | None = ImageCatalogStore(sf) if sf is not None else None
        self.catalog_hooks: CatalogHooks | None = None
        if sf is not None and isinstance(storage, ManagedStorage):
            self.catalog_hooks = CatalogHooks(
                ImageCatalogStore(sf), self._tenant, cfg.storage_paths, cfg.openai.vision_model, storage=storage
            )

        # Keep legacy behavior for standalone mode: orchestrator is ready immediately.
        # In orchestrator mode we build it lazily to allow late-binding publishers/AI.
        if runtime is None:
            if ai_service is None:
                analyzer = VisionAnalyzerOpenAI(cfg.openai)
                generator = CaptionGeneratorOpenAI(cfg.openai)
                ai_service = AIService(analyzer, generator, settings=self._settings)
                self.ai_service = ai_service
            self.orchestrator: WorkflowOrchestrator | None = WorkflowOrchestrator(
                cfg,
                storage,
                ai_service,
                publishers,
                tenant=self._tenant,
                caption_store=self._caption_store,
                publish_store=self._publish_store,
                settings=self._settings,
                caption_draft_store=self._caption_draft_store,
                catalog_hooks=self.catalog_hooks,
                image_catalog_store=self.image_catalog_store,
            )
        else:
            self.orchestrator = None
        # Short-lived in-memory cache for image listings to avoid
        # repeated list_images calls on hot paths (see CR 005-004).
        # Filename -> ETag; the ETag is "" for a storage that is not managed (PUB-092).
        self._image_cache: dict[str, str] | None = None
        self._image_cache_expiry: float | None = None
        # PUB-133: flow snapshot cached with the listing TTL; ``_flow_rng`` is a test seam (None: fresh Random).
        self._flow_rows: list[FlowRow] | None = None
        self._flow_rows_expiry: float | None = None
        self._flow_rng: random.Random | None = None
        limits = get_static_config().service_limits
        # #97 stage 2: env override parsed centrally; None -> static-config default.
        env_ttl = self._settings.web_image_cache_ttl_seconds
        self._image_cache_ttl_seconds: float = env_ttl if env_ttl is not None else limits.web.image_cache_ttl_seconds
        # #86: bounded — was an unbounded list.
        self._recently_shown: deque[str] = deque(maxlen=50)
        # #86: transient AI credential failures back off instead of flipping
        # feature flags; re-resolution is retried after the window expires.
        self._ai_unavailable_until: float | None = None

    def _init_storage_ops_meter(self) -> None:
        """PUB-045: build the storage ops meter when conditions are met.

        Meter is only constructed when orchestrator mode is active, an
        orchestrator client is available, ``ManagedStorage`` is the storage
        backend, and the feature flag is enabled.

        The flag comes from the app config only (#97 stage 1): loader.py in
        standalone mode, runtime config in orchestrator mode. The previous
        ``FEATURE_STORAGE_OPS_METERING`` env re-read is gone.
        """
        self._storage_ops_meter = None
        if self._runtime is None or self._config_source is None:
            return
        if not getattr(self.config.features, "storage_ops_metering_enabled", False):
            return
        if not isinstance(self.storage, ManagedStorage):
            return
        client = getattr(self._config_source, "orchestrator_client", None)
        if client is None:
            return
        self._storage_ops_meter = StorageOpsMeter(
            client=client,
            tenant_id=self._runtime.tenant,
            storage=self.storage,
        )
        self._storage_ops_meter.start_periodic_flush()
        log_json(
            self.logger,
            logging.INFO,
            "storage_ops_meter_initialized",
            tenant_id=self._runtime.tenant,
        )

    def _is_orchestrated(self) -> bool:
        return self._runtime is not None and self._config_source is not None

    async def aclose(self) -> None:
        """Release per-tenant resources on eviction/replacement (#86).

        Stops the storage-ops meter (final flush included), closes the OpenAI
        clients when the AI service provides ``aclose`` and the storage client
        when it does. Never raises.
        """
        meter = self._storage_ops_meter
        if meter is not None:
            try:
                await meter.aclose()
            except Exception:
                log_json(self.logger, logging.WARNING, "storage_ops_meter_close_failed", exc_info=True)
        usage_meter = self._usage_meter
        if usage_meter is not None:
            try:
                await usage_meter.aclose()
            except Exception:
                log_json(self.logger, logging.WARNING, "usage_meter_close_failed", exc_info=True)
        for target in (self.ai_service, self.storage):
            close = getattr(target, "aclose", None)
            if close is None:
                continue
            try:
                await close()
            except Exception:
                log_json(self.logger, logging.WARNING, "service_resource_close_failed", exc_info=True)

    def _cred_ref(self, key: str) -> str | None:
        if not self._runtime or not self._runtime.credentials_refs:
            return None
        return self._runtime.credentials_refs.get(key)

    _AI_BACKOFF_SECONDS = 60.0

    def _ai_backed_off(self) -> bool:
        until = self._ai_unavailable_until
        return until is not None and time.monotonic() < until

    def _start_ai_backoff(self) -> None:
        self._ai_unavailable_until = time.monotonic() + self._AI_BACKOFF_SECONDS

    async def _ensure_ai_service(self) -> AIService | None:
        """Resolve the AI service lazily in orchestrator mode.

        #86: failures NEVER mutate feature flags (the config used to be shared
        by reference with the orchestrator runtime cache, so one transient
        credential failure disabled AI for the tenant until eviction). Instead
        a 60s instance-level backoff suppresses retries, then resolution is
        attempted again.
        """
        if self.ai_service is not None:
            return self.ai_service
        if not self._is_orchestrated() or self._runtime is None or self._config_source is None:
            return None
        if not self.config.features.analyze_caption_enabled:
            return None
        if self._ai_backed_off():
            return None

        ref = self._cred_ref("openai")
        if not ref:
            # No ref available — treat as unavailable for now, retry later.
            self._start_ai_backoff()
            return None

        try:
            # PUB-131 D1: the resolver the catalog command shares.
            new_openai = await resolve_openai_config(self._config_source, self._runtime)
            self.config = self.config.model_copy(update={"openai": new_openai})
            analyzer = VisionAnalyzerOpenAI(new_openai)
            generator = CaptionGeneratorOpenAI(new_openai)
            self.ai_service = AIService(analyzer, generator, settings=self._settings)
            self._ai_unavailable_until = None
            return self.ai_service
        except (CredentialResolutionError, OrchestratorUnavailableError):
            log_json(self.logger, logging.WARNING, "ai_credential_resolution_failed", host=self._runtime.host)
            self._start_ai_backoff()
            return None
        except (ValidationError, json.JSONDecodeError, TenantNotFoundError, TypeError) as exc:
            log_json(
                self.logger,
                logging.ERROR,
                "ai_credential_unexpected_error",
                host=self._runtime.host,
                error=describe_error(exc),
            )
            self._start_ai_backoff()
            return None

    async def _ensure_email_publisher(self) -> str | None:
        """Resolve the SMTP password if needed; return a failure reason, or None.

        Never changes ``config.platforms.email_enabled``: a platform that cannot
        be prepared is reported as failed by ``_ensure_publishers`` instead.
        """
        if not self._is_orchestrated() or self._runtime is None or self._config_source is None:
            return None
        if not self.config.platforms.email_enabled or not self.config.email:
            return None
        if getattr(self.config.email, "password", None):
            return None
        ref = self._cred_ref("smtp")
        if not ref:
            return REASON_NOT_CONFIGURED
        try:
            data = await self._config_source.get_credentials(self._runtime.host, ref, tenant=self._runtime.tenant)
            creds = SMTPCredentials.model_validate(data)
            new_email = self.config.email.model_copy(update={"password": creds.password})
            self.config = self.config.model_copy(update={"email": new_email})
            return None
        except (CredentialResolutionError, OrchestratorUnavailableError):
            log_json(self.logger, logging.WARNING, "email_credential_resolution_failed", host=self._runtime.host)
            return REASON_UNAVAILABLE
        except (ValidationError, json.JSONDecodeError, TenantNotFoundError, TypeError) as exc:
            log_json(
                self.logger,
                logging.ERROR,
                "email_credential_unexpected_error",
                host=self._runtime.host,
                error=describe_error(exc),
            )
            return REASON_UNAVAILABLE

    async def _ensure_telegram_publisher(self) -> str | None:
        """Resolve the Telegram bot token if needed; return a failure reason, or None.

        Never changes ``config.platforms.telegram_enabled``: a platform that cannot
        be prepared is reported as failed by ``_ensure_publishers`` instead.
        """
        if not self._is_orchestrated() or self._runtime is None or self._config_source is None:
            return None
        if not self.config.platforms.telegram_enabled or not self.config.telegram:
            return None
        if getattr(self.config.telegram, "bot_token", None):
            return None
        ref = self._cred_ref("telegram")
        if not ref:
            return REASON_NOT_CONFIGURED
        try:
            data = await self._config_source.get_credentials(self._runtime.host, ref, tenant=self._runtime.tenant)
            creds = TelegramCredentials.model_validate(data)
            new_tg = self.config.telegram.model_copy(update={"bot_token": creds.bot_token})
            self.config = self.config.model_copy(update={"telegram": new_tg})
            return None
        except (CredentialResolutionError, OrchestratorUnavailableError):
            log_json(self.logger, logging.WARNING, "telegram_credential_resolution_failed", host=self._runtime.host)
            return REASON_UNAVAILABLE
        except (ValidationError, json.JSONDecodeError, TenantNotFoundError, TypeError) as exc:
            log_json(
                self.logger,
                logging.ERROR,
                "telegram_credential_unexpected_error",
                host=self._runtime.host,
                error=describe_error(exc),
            )
            return REASON_UNAVAILABLE

    async def _ensure_publishers(self) -> None:
        """In orchestrator mode, resolve optional publisher credentials lazily before publishing.

        Every platform enabled in config ends up in the list, either as a ready
        publisher or as an ``UnavailablePublisher`` that reports a failed result,
        so the run never archives without it. The list is built locally and
        assigned once, since the service is shared by overlapping requests.
        """
        reasons = {
            "email": await self._ensure_email_publisher(),
            "telegram": await self._ensure_telegram_publisher(),
        }
        publishers = build_publishers(self.config)
        if self._is_orchestrated():
            enabled_in_config = {
                "email": self.config.platforms.email_enabled,
                "telegram": self.config.platforms.telegram_enabled,
            }
            publishers = [
                UnavailablePublisher(p.platform_name, reasons.get(p.platform_name) or REASON_UNAVAILABLE)
                if enabled_in_config.get(p.platform_name) and not p.is_enabled()
                else p
                for p in publishers
            ]
        self.publishers = publishers

    async def _ensure_orchestrator(self) -> WorkflowOrchestrator:
        if self.orchestrator is not None:
            self.orchestrator.publishers = self.publishers
            # #86: never leave a cached NullAIService in place once the real
            # AI service becomes resolvable again.
            refreshed = await self._ensure_ai_service()
            if refreshed is not None:
                self.orchestrator.ai_service = refreshed
            return self.orchestrator

        ai = await self._ensure_ai_service()
        ai_service = ai if ai is not None else NullAIService()
        self.orchestrator = WorkflowOrchestrator(
            self.config,
            self.storage,
            ai_service,  # type: ignore[arg-type]
            self.publishers,
            usage_meter=self._usage_meter,
            storage_ops_meter=self._storage_ops_meter,
            tenant=self._tenant,
            caption_store=self._caption_store,
            publish_store=self._publish_store,
            settings=self._settings,
            caption_draft_store=self._caption_draft_store,
            catalog_hooks=self.catalog_hooks,
            image_catalog_store=self.image_catalog_store,
        )
        return self.orchestrator

    def invalidate_image_listing(self) -> None:
        """Drop the cached folder listing (#144).

        ensure_known_image reads this cache, so a library write must clear it or
        a file uploaded seconds ago cannot be moved until the TTL lapses — while
        the library panel, which lists storage directly, already shows it.
        """
        self._listing_generation += 1
        self._image_cache = None
        self._image_cache_expiry = None
        self._flow_rows = None
        self._flow_rows_expiry = None

    async def _get_cached_images(self) -> dict[str, str]:
        """Return the listing as filename -> ETag, cached when within TTL, otherwise refreshed from storage.

        The single-flight lock prevents a thundering herd when many concurrent
        requests miss the cache simultaneously — only one runs ``list_images``
        and the rest wait for the same result.
        """
        now = time.monotonic()
        if self._image_cache is not None and self._image_cache_expiry is not None and now < self._image_cache_expiry:
            return self._image_cache

        # Lazy-init the lock — async constructs prefer this so __init__ stays sync.
        lock = getattr(self, "_image_cache_lock", None)
        if lock is None:
            import asyncio as _asyncio

            lock = _asyncio.Lock()
            self._image_cache_lock = lock

        async with lock:
            now = time.monotonic()
            if (
                self._image_cache is not None
                and self._image_cache_expiry is not None
                and now < self._image_cache_expiry
            ):
                return self._image_cache
            folder = self.config.storage_paths.image_folder
            generation = self._listing_generation
            if isinstance(self.storage, ManagedStorage):
                images = dict(await self.storage.list_images_with_hashes(folder))
            else:
                images = dict.fromkeys(await self.storage.list_images(folder), "")
            if generation == self._listing_generation:
                self._image_cache = images
                self._image_cache_expiry = now + self._image_cache_ttl_seconds
            return images

    async def _build_image_response(self, filename: str, temp_link: str, etag: str) -> ImageResponse:
        """Build an ImageResponse from a filename, its temp link and its ETag in the listing.

        Shared helper: handles sidecar loading and thumbnail URL generation
        consistently. A missing sidecar is not an error — the caption fields
        come back ``None`` and ``has_sidecar`` is false.
        """
        sidecar_result = await self.storage.download_sidecar_if_exists(self.config.storage_paths.image_folder, filename)

        caption = None
        sd_caption = None
        metadata: dict[str, Any] | None = None
        has_sidecar = False
        caption_generated: dict[str, str] | None = None

        if sidecar_result:
            text = sidecar_result.decode("utf-8", errors="ignore")
            view = rehydrate_sidecar_view(text, source=filename)
            sd_caption = view.get("sd_caption")
            caption = view.get("caption")
            metadata = view.get("metadata")
            has_sidecar = bool(view.get("has_sidecar"))
            caption_generated = _generated_captions(view)

        thumbnail_url = f"/api/images/{urllib.parse.quote(filename, safe='')}/thumbnail"
        if is_fingerprint(etag):
            # PUB-092 AC3: the preview URL names the photo version it shows, plus the
            # render version so a browser does not reuse an earlier render.
            thumbnail_url = f"{thumbnail_url}?v={etag}.{THUMBNAIL_RENDER_VERSION}"

        return ImageResponse(
            filename=filename,
            temp_url=temp_link,
            thumbnail_url=thumbnail_url,
            sha256=None,
            caption=caption,
            sd_caption=sd_caption,
            metadata=metadata,
            has_sidecar=has_sidecar,
            caption_generated=caption_generated,
            platform_limits=self._platform_limits(),
        )

    async def get_random_image(self) -> ImageResponse:
        """Return a random image, shuffling without replacement.

        Recently shown filenames are skipped until the pool is exhausted, then
        the exclusion list resets and the cycle starts again.

        Raises:
            FileNotFoundError: The image folder listing is empty.
        """
        images = await self._get_cached_images()
        if not images:
            raise FileNotFoundError("No images found")

        # Exclude recently-shown images for shuffle-without-replacement behavior
        ranked: list[str] | None = None
        if self.config.features.publish_enabled:
            # PUB-133: publish mode shows the best fit for the flow first; curate mode stays random.
            ranked = (await self._flow_pick(images)).order
        candidates = [img for img in (ranked or list(images)) if img not in self._recently_shown]
        if not candidates:
            # Full cycle complete — reset and use all images
            self._recently_shown.clear()
            candidates = list(ranked or images)

        # nosec B311 — picks an image to show, not a token
        selected = candidates[0] if ranked is not None else random.choice(candidates)  # nosec B311
        self._recently_shown.append(selected)

        folder = self.config.storage_paths.image_folder
        temp_link = await self.storage.get_temporary_link(folder, selected)
        return await self._build_image_response(selected, temp_link, images[selected])

    async def _flow_snapshot(self) -> list[FlowRow]:
        """The catalog's flow rows, cached for the listing TTL and cleared with the listing."""
        now = time.monotonic()
        if self._flow_rows is not None and self._flow_rows_expiry is not None and now < self._flow_rows_expiry:
            return self._flow_rows
        store = self.image_catalog_store
        if store is None:
            return []
        generation = self._listing_generation
        rows = await store.flow_snapshot(self._tenant)
        if generation == self._listing_generation:
            self._flow_rows = rows
            self._flow_rows_expiry = now + self._image_cache_ttl_seconds
        return rows

    async def _flow_pick(self, images: dict[str, str]) -> PickOutcome:
        """PUB-133: ranked order of the listing for the flow, or random with the fallback reason; logs one line."""
        candidates = list(images.items())
        rows: list[FlowRow] | None = None
        fallback: str | None = None
        error: str | None = None
        if self._settings.flow_pick_disabled:
            fallback = "disabled"
        elif self.image_catalog_store is None:
            fallback = "no_database"
        elif not isinstance(self.storage, ManagedStorage):
            fallback = "storage_not_managed"
        else:
            try:
                rows = await self._flow_snapshot()
            except Exception as exc:
                fallback, error = "catalog_read_error", type(exc).__name__
        outcome = pick_order(
            candidates,
            rows,
            self.config.storage_paths.image_folder,
            self._flow_rng or random.Random(),  # nosec B311 - image ordering, not security
            fallback=fallback,
            error=error,
        )
        log_json(self.logger, logging.INFO, "flow_pick", **outcome.log_fields)
        return outcome

    _IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")

    async def ensure_known_image(self, filename: str) -> dict[str, str]:
        """#91 (SEC-11): only names from the image listing may reach storage.

        Blocks sidecar names (.txt), traversal-ish names and anything not in
        the current folder listing. Raises FileNotFoundError (mapped to 404).
        Returns the listing it looked in, as filename -> ETag.
        """
        if not filename or not filename.lower().endswith(self._IMAGE_SUFFIXES):
            raise FileNotFoundError(f"Image {filename} not found")
        images = await self._get_cached_images()
        if filename not in images:
            raise FileNotFoundError(f"Image {filename} not found")
        return images

    async def ensure_known_object(self, folder: str, filename: str) -> None:
        """PUB-048 (AC7): existence check for an image outside the root listing.

        ``ensure_known_image`` only ever consults the root folder listing, so a
        move whose source is keep/remove/archive needs its own existence check.
        The suffix gate is deliberately the same one ``ensure_known_image``
        applies: ``.txt`` sidecars live next to images in every folder this
        reaches, and an existence-only check would make a raw sidecar key
        addressable. Raises FileNotFoundError (mapped to 404), or StorageError when
        storage cannot say whether the image exists (PUB-107).
        """
        if not filename or not filename.lower().endswith(self._IMAGE_SUFFIXES):
            raise FileNotFoundError(f"Image {filename} not found")
        storage = cast(ObjectStorageProtocol, self.storage)
        key = f"{folder.strip('/')}/{filename}".lstrip("/")
        if not await storage.object_exists(key):
            raise FileNotFoundError(f"Image {filename} not found")

    async def get_image_details(self, filename: str) -> ImageResponse:
        """Fetch details for a specific image by filename."""
        images = await self.ensure_known_image(filename)
        temp_link = await self.storage.get_temporary_link(self.config.storage_paths.image_folder, filename)
        return await self._build_image_response(filename, temp_link, images[filename])

    def _enabled_platforms(self) -> set[str]:
        """The platforms switched on in the configuration, also those without a usable credential."""
        return set(CaptionSpec.for_platforms(self.config)) - {"generic"}

    async def _platform_states(self, store: PublishStore, etag: str) -> dict[str, PlatformState]:
        """The state of each enabled platform that has a publish record for this image version."""
        states = await store.platform_states(self._tenant, etag)
        enabled = self._enabled_platforms()
        return {platform: state for platform, state in states.items() if platform in enabled}

    async def delivery_status(self, filename: str) -> dict[str, DeliveryState] | None:
        """What the publish records say about an image, or None when that is not known.

        Never raises and takes at most ``_DELIVERY_LOOKUP_SECONDS``: the image must load without it.
        """
        store = self._publish_store
        if store is None:
            return None
        try:
            async with asyncio.timeout(_DELIVERY_LOOKUP_SECONDS):
                etag = (await self._get_cached_images()).get(filename)
                return _delivery_map(etag, await self._platform_states(store, etag)) if etag else None
        except Exception as exc:
            log_json(self.logger, logging.WARNING, "delivery_lookup_failed", image=filename, error=describe_error(exc))
            return None

    async def resolve_delivery(
        self, filename: str, platform: str, choice: Literal["arrived", "send_again"], token: str
    ) -> dict[str, DeliveryState]:
        """Record what the operator found for an unconfirmed delivery; sends and archives nothing.

        Raises:
            FileNotFoundError: ``filename`` is not in the image folder.
            PermissionError: Publishing is switched off.
            PublishInProgressError: Another operation holds the image.
            DeliveryChoiceError: This delivery is not waiting for a check, or it changed since the page showed it.
        """
        await self.ensure_known_image(filename)
        if not self.config.features.publish_enabled:
            raise PermissionError("Publish feature is disabled via FEATURE_PUBLISH toggle")
        store = self._publish_store
        if store is None:
            raise DeliveryChoiceError("Without a database a delivery cannot be released from here.")
        async with image_lock(self._tenant, filename):
            # A fresh listing: an image replaced under the same name must not match the old record.
            self.invalidate_image_listing()
            etag = (await self.ensure_known_image(filename))[filename]
            states = await self._platform_states(store, etag) if etag else {}
            state = states.get(platform)
            if state is None or state.status != "unconfirmed":
                raise DeliveryChoiceError("This platform is not waiting for a check. Open the image again.")
            if token != _delivery_token(etag, state.leased_at):
                raise DeliveryChoiceError("The image or its delivery changed since you opened it. Open it again.")
            status: Literal["published", "failed"] = "published" if choice == "arrived" else "failed"
            if not await store.resolve_unknown(self._tenant, etag, platform, status, state.leased_at):
                raise DeliveryChoiceError(
                    "Nothing was changed. The delivery changed in the meantime, or it ended less than "
                    "5 minutes ago and can still arrive. Check the platform and try again later."
                    if choice == "send_again"
                    else "Nothing was changed: the delivery changed in the meantime. Open the image again."
                )
        log_json(self.logger, logging.INFO, "web_delivery_choice", image=filename, platform=platform, choice=choice)
        states[platform] = PlatformState(status=status, leased_at=state.leased_at)
        return _delivery_map(etag, states)

    async def list_images(self) -> dict[str, Any]:
        """Return a sorted list of all valid image filenames, with their count.

        Uses the short-lived in-memory listing cache to avoid hitting storage
        too frequently, so a just-added image may not appear immediately.
        """
        images = await self._get_cached_images()
        sorted_images = sorted(images)
        return {"filenames": sorted_images, "count": len(sorted_images)}

    _THUMBNAIL_SIZES = {
        "w256h256": ThumbnailSize.W256H256,
        "w480h320": ThumbnailSize.W480H320,
        "w640h480": ThumbnailSize.W640H480,
        "w960h640": ThumbnailSize.W960H640,
        "w1024h768": ThumbnailSize.W1024H768,
    }

    async def get_thumbnail(
        self,
        filename: str,
        size: str = "w960h640",
    ) -> bytes:
        """Return thumbnail bytes for the specified image.

        Args:
            filename: Image filename
            size: Thumbnail size string (maps to protocol ThumbnailSize enum)

        Returns:
            JPEG thumbnail bytes
        """
        data, _etag = await self.get_thumbnail_with_etag(filename, size)
        return data

    async def get_thumbnail_with_etag(
        self,
        filename: str,
        size: str = "w960h640",
        version: str | None = None,
    ) -> tuple[bytes, str]:
        """Return thumbnail bytes and the effective ETag they were rendered from (PUB-092).

        Managed storage reports the ETag of the original behind the bytes; any other
        storage reports ``""`` and ignores ``version``.
        """
        await self.ensure_known_image(filename)
        thumb_size = self._THUMBNAIL_SIZES.get(size, ThumbnailSize.W960H640)
        folder = self.config.storage_paths.image_folder
        if isinstance(self.storage, ManagedStorage):
            return await self.storage.get_thumbnail_with_etag(folder, filename, size=thumb_size, version=version)
        return await self.storage.get_thumbnail(folder, filename, size=thumb_size), ""

    async def trusted_thumbnail_version(self, filename: str, v: str | None) -> str | None:
        """Return the fingerprint ``v`` names when it is this tenant's current one for ``filename``, else None.

        The single trust decision (PUB-092): managed storage only, ``v`` must be a valid
        fingerprint, optionally followed by ``.`` and the current thumbnail render version,
        and the fingerprint must equal the ETag in the (possibly refreshed) cached listing.
        The bare fingerprint is returned.
        """
        if v is not None:
            v = v.removesuffix(f".{THUMBNAIL_RENDER_VERSION}")
        if not isinstance(self.storage, ManagedStorage) or not is_fingerprint(v):
            return None
        return v if (await self._get_cached_images()).get(filename) == v else None

    async def analyze_and_caption(
        self, filename: str, correlation_id: str | None = None, force_refresh: bool = False
    ) -> AnalysisResponse:
        """Analyze an image and generate its captions, returning the full response.

        A cached sidecar is reused unless ``force_refresh`` is set, in which case
        the AI is re-run. ``correlation_id`` is threaded into the structured logs
        for this request. The storage ops counter is flushed afterwards whether
        or not the analysis succeeded.

        Raises:
            FileNotFoundError: ``filename`` is not in the current image listing.
            AIUnavailableError: A fresh analysis is needed and there is no AI service for it.
        """
        await self.ensure_known_image(filename)
        try:
            return await self._analyze_and_caption_impl(filename, correlation_id, force_refresh)
        finally:
            # PUB-045: flush R2 storage ops counter regardless of outcome.
            meter = getattr(self, "_storage_ops_meter", None)
            if meter is not None:
                await meter.flush()

    def _select_cached_social_caption(self, view: dict[str, Any]) -> str | None:
        """Pick the legacy single ``caption`` to serve from a sidecar cache view (#80, #147).

        Email-first among what would be *submitted* — the per-platform email
        entry when email is enabled — then the published/edited ``caption``,
        then the entry for the first enabled platform, then any entry. Never the
        SD prompt. The full per-platform dict is returned separately as
        ``platform_captions``.
        """
        generated = _generated_captions(view) or {}
        if self.config.platforms.email_enabled and generated.get("email"):
            return generated["email"]
        cached = view.get("caption")
        if cached:
            return str(cached)
        if not generated:
            return None
        return self._primary_caption(generated) or next(iter(generated.values()), None)

    def _primary_caption(self, captions: dict[str, str] | None) -> str:
        """#147: the legacy ``caption`` field: email when enabled, else the first enabled platform."""
        if not captions:
            return ""
        from publisher_v2.core.models import CaptionSpec

        if self.config.platforms.email_enabled and captions.get("email"):
            return captions["email"]
        for platform in CaptionSpec.for_platforms(self.config):
            if captions.get(platform):
                return captions[platform]
        return ""

    def _platform_limits(self) -> dict[str, int]:
        """#147: caption length limit for each enabled platform, from platform_limits.yaml."""
        from publisher_v2.config.static_loader import get_static_config
        from publisher_v2.core.models import CaptionSpec

        limits = get_static_config().platform_limits
        out: dict[str, int] = {}
        for platform in CaptionSpec.for_platforms(self.config):
            entry = getattr(limits, platform, None) or limits.generic
            out[platform] = int(entry.max_caption_length or limits.generic.max_caption_length or 0)
        return out

    async def _stored_analysis(self, filename: str) -> tuple[AnalysisResponse | None, bool]:
        """The answer the sidecar can give, and whether it is complete; ``(None, False)`` without a caption.

        #80: only a real social caption (published/edited ``caption`` or a ``caption_generated``
        entry) counts; the SD prompt on line one is a Stable Diffusion prompt, never a caption.
        """
        blob = await self.storage.download_sidecar_if_exists(self.config.storage_paths.image_folder, filename)
        if not blob:
            return None, False
        view = rehydrate_sidecar_view(blob.decode("utf-8", errors="ignore"), source=filename)
        caption = self._select_cached_social_caption(view)
        if not caption:
            return None, False
        # PUB-051: with SD prompts on, an empty SD line is incomplete so Analyze generates one —
        # unless the sidecar holds an operator caption, which a regeneration would overwrite.
        sd_missing = (
            getattr(self.config.openai, "sd_caption_enabled", True)
            and not view.get("sd_caption")
            and not _has_operator_caption(view)
        )
        stored = AnalysisResponse(
            filename=filename,
            description="",
            mood="",
            tags=[],
            nsfw=False,
            caption=caption,
            sd_caption=view.get("sd_caption") or None,
            sidecar_written=False,
            cached=True,
            platform_captions=_generated_captions(view),
            platform_limits=self._platform_limits(),
        )
        return stored, not sd_missing

    async def _analyze_and_caption_impl(
        self, filename: str, correlation_id: str | None = None, force_refresh: bool = False
    ) -> AnalysisResponse:
        # #140: since #93 vision reads bytes, so only the legacy
        # vision_max_dimension == 0 path still needs a link. Fetching one anyway
        # is dead weight (presigning is local signing, not a billed op).
        # Existence is already enforced by the analyze_and_caption wrapper's
        # ensure_known_image(), which reads the cached listing — so an
        # image deleted since the last listing now fails in the download rather
        # than in the (dropped) temp-link call: same request, different
        # exception, until the TTL lapses.
        temp_link = ""
        if self.config.openai.vision_max_dimension <= 0:
            temp_link = await self.storage.get_temporary_link(self.config.storage_paths.image_folder, filename)

        # Sidecar-first cache path when not forcing refresh.
        stored, complete = (None, False) if force_refresh else await self._stored_analysis(filename)
        enabled = self.config.features.analyze_caption_enabled
        ai = await self._ensure_ai_service() if enabled and not complete else None
        if stored is not None and ai is None:
            log_json(
                self.logger,
                logging.INFO,
                "web_analyze_sidecar_cache_hit",
                image=filename,
                correlation_id=correlation_id,
            )
            return stored

        if not enabled:
            log_json(
                self.logger,
                logging.INFO,
                "web_feature_analyze_disabled",
                image=filename,
                correlation_id=correlation_id,
            )
            return AnalysisResponse(
                filename=filename,
                description="",
                mood="",
                tags=[],
                nsfw=False,
                caption="",
                sd_caption=None,
                sidecar_written=False,
            )
        if ai is None:
            raise AIUnavailableError("no AI service for this tenant")

        # Run analysis when cache is bypassed or missing.
        log_json(
            self.logger,
            logging.INFO,
            "web_vision_analysis_start",
            image=filename,
            correlation_id=correlation_id,
        )
        # #84: same hard AI-stage deadline as the workflow — a hung upstream
        # must fail the request, not hold the dyno past Heroku's H12 window.
        ai_stage_deadline = time.monotonic() + self._settings.ai_stage_timeout_seconds
        # #93 (PERF-2): pass bytes so vision never re-downloads the image; the
        # legacy presigned-URL path remains for vision_max_dimension == 0.
        analysis_source: str | bytes = temp_link
        if self.config.openai.vision_max_dimension > 0:
            analysis_source = await self.storage.download_image(self.config.storage_paths.image_folder, filename)
        # PUB-131 AC12: with catalog hooks (and no debug) ask for the labels as well; the
        # analysis itself is the same, and the labels never reach the caption stage.
        detailed = (
            getattr(ai.analyzer, "analyze_detailed", None)
            if self.catalog_hooks is not None and not self.config.content.debug
            else None
        )
        vision_result: VisionResult | None = None
        try:
            if detailed is not None:
                detailed_result: VisionResult = await asyncio.wait_for(
                    detailed(analysis_source), timeout=max(0.05, ai_stage_deadline - time.monotonic())
                )
                vision_result = detailed_result
                analysis, vision_usage = detailed_result.analysis, detailed_result.usage
            else:
                analysis, vision_usage = await asyncio.wait_for(
                    ai.analyzer.analyze(analysis_source),
                    timeout=max(0.05, ai_stage_deadline - time.monotonic()),
                )
        except TimeoutError as exc:
            raise AIUnavailableError("ai stage timeout") from exc
        except AIServiceError as exc:
            # PUB-132: a failed vision call still cost tokens; meter them, then fail as before.
            if self._usage_meter and exc.usage:
                await self._usage_meter.emit(exc.usage)
            raise
        if self._usage_meter and vision_usage:
            await self._usage_meter.emit(vision_usage)

        from publisher_v2.core.models import CaptionSpec

        specs = CaptionSpec.for_platforms(self.config)
        spec = next(iter(specs.values()))  # primary spec for backward compat

        # Generate per-platform captions + sd_caption via centralized AIService helper.
        sd_caption = None
        platform_captions_dict: dict[str, str] | None = None
        # PUB-029/PUB-050: sample voice examples per image when voice matching is enabled.
        # Guarded like `core/workflow.py`'s call site: the seed is a sha256 over the whole
        # image, so the default tenant (matching off) must not pay for one nobody reads.
        voice_examples = None
        if _voice_matching_active(self.config):
            # The vision_max_dimension > 0 branch already holds the image bytes; the
            # presigned-URL path never downloads, so it seeds on the name instead.
            # Hashing multi-MB bytes is ~10ms of CPU: off the event loop it goes.
            if isinstance(analysis_source, bytes):
                image_bytes = analysis_source
                voice_seed = await asyncio.to_thread(lambda: hashlib.sha256(image_bytes).hexdigest())
            else:
                voice_seed = filename
            voice_examples = _select_voice_examples(
                self.config,
                seed_source=voice_seed,
                platform_tags=getattr(self.config.content, "voice_profile_tags", None),
                platforms=list(specs.keys()),
            )

        # Fetch caption history for anti-repetition
        caption_history: dict[str, list[str]] | None = None
        # PUB-051: each platform's stored angles (most-recent-first) feed the angle rotation.
        history_angles: dict[str, list[str | None]] | None = None
        angles: dict[str, str] = {}
        if self._caption_store is not None:
            try:
                # Angles are read at least as deep as the pool; caption text stays at window_size.
                window = get_static_config().ai_prompts.caption_history.window_size
                rows = await self._caption_store.fetch_recent_with_angles_by_platform(
                    self._tenant, platforms=list(specs.keys()), limit=angle_history_depth(window)
                )
                caption_history = {p: [text for text, _a in items][:window] for p, items in rows.items()}
                history_angles = {p: [a for _t, a in items] for p, items in rows.items()}
            except Exception:
                log_json(self.logger, logging.DEBUG, "web_caption_history_fetch_failed", correlation_id=correlation_id)

        # PUB-101: blend in the owner's rewritten captions, never one from the history above.
        # Without a draft store the sample stays exactly as before.
        if voice_examples is not None and self._caption_draft_store is not None:
            voice_examples = await add_learned_voice_examples(
                self._caption_draft_store,
                self._tenant,
                list(specs.keys()),
                voice_examples,
                seed_source=voice_seed,
                history=caption_history,
                correlation_id=correlation_id,
            )

        try:
            caption_budget = max(0.05, ai_stage_deadline - time.monotonic())
            if hasattr(ai, "create_multi_caption_pair_from_analysis"):
                platform_captions_dict, sd_caption, caption_usages, angles = await asyncio.wait_for(
                    ai.create_multi_caption_pair_from_analysis(
                        analysis,
                        specs,
                        history=caption_history,
                        voice_examples=voice_examples,
                        history_angles=history_angles,
                    ),
                    timeout=caption_budget,
                )
                caption = self._primary_caption(platform_captions_dict)
            else:
                caption, sd_caption, caption_usages = await asyncio.wait_for(
                    ai.create_caption_pair_from_analysis(analysis, spec), timeout=caption_budget
                )
            if self._usage_meter and caption_usages:
                await self._usage_meter.emit_all(caption_usages)
        except Exception as exc:
            log_json(
                self.logger,
                logging.ERROR,
                "web_sd_caption_error",
                image=filename,
                error=describe_error(exc),
                correlation_id=correlation_id,
            )
            if self._usage_meter and isinstance(exc, AIServiceError) and exc.usage:
                await self._usage_meter.emit(exc.usage)
            # Best-effort fallback to legacy caption-only behaviour, still
            # bounded by whatever remains of the AI-stage deadline (#84).
            try:
                caption, fallback_usages = await asyncio.wait_for(
                    ai.create_caption_from_analysis(analysis, spec),
                    timeout=max(0.05, ai_stage_deadline - time.monotonic()),
                )
            except TimeoutError as timeout_exc:
                raise AIUnavailableError("ai stage timeout") from timeout_exc
            except AIServiceError as fallback_exc:
                if self._usage_meter and fallback_exc.usage:
                    await self._usage_meter.emit(fallback_exc.usage)
                raise
            if self._usage_meter and fallback_usages:
                await self._usage_meter.emit_all(fallback_usages)

        # PUB-100: keep every model-written caption as a draft.
        if self._caption_draft_store is not None and platform_captions_dict and not self.config.content.debug:
            caption_model = getattr(getattr(ai, "generator", None), "model", None)
            await self._caption_draft_store.save_drafts(
                self._tenant,
                filename,
                platform_captions_dict,
                source="regenerate" if force_refresh else "analyze",
                model_version=str(caption_model) if caption_model else None,
                angles=angles,
            )

        # PUB-051: the SD prompt now comes from the vision call; the caption stage
        # only supplies one on the single-platform fallback path.
        sd_enabled = getattr(self.config.openai, "sd_caption_enabled", True)
        sd_from_vision = not sd_caption and sd_enabled and bool(analysis.sd_caption)
        if sd_from_vision:
            sd_caption = analysis.sd_caption

        # Attach sd_caption for downstream sidecar metadata builder
        if sd_caption:
            analysis = dataclasses.replace(analysis, sd_caption=sd_caption)

        # Write sidecar (mimic workflow sidecar behaviour)
        sidecar_written = False
        # PUB-051: captions are persisted even without an SD prompt (empty first line).
        if (sd_caption or caption or platform_captions_dict) and not self.config.content.debug:
            from publisher_v2.services.sidecar import generate_and_upload_sidecar, read_existing_sd_line

            # PUB-051: no new SD prompt this run keeps the one the sidecar already has.
            kept_sd = (
                None
                if sd_caption
                else await read_existing_sd_line(
                    self.storage, self.config.storage_paths.image_folder, filename, correlation_id
                )
            )
            if sd_from_vision:
                model_version = getattr(ai.analyzer, "model", None) or ""
            elif sd_caption:
                model_version = getattr(ai.generator, "sd_caption_model", None) or getattr(ai.generator, "model", "")
            else:
                model_version = getattr(getattr(ai, "generator", None), "model", None) or ""
            if kept_sd is not None:
                model_version = kept_sd.model_version or model_version
            try:
                await generate_and_upload_sidecar(
                    storage=self.storage,
                    config=self.config,
                    filename=filename,
                    analysis=analysis,
                    sd_caption=sd_caption or (kept_sd.sd_caption if kept_sd else ""),
                    model_version=str(model_version),
                    sha256="",  # Optional here
                    correlation_id=correlation_id,
                    log_prefix="web_sidecar_upload",
                    platform_captions=platform_captions_dict,
                    caption_angles=angles or None,
                    sd_caption_version=(kept_sd.sd_caption_version or None) if kept_sd else None,
                )
                sidecar_written = True
            except Exception:  # noqa: S110 — error already logged in helper  # nosec B110
                pass

        if vision_result is not None and self.catalog_hooks is not None:
            await self.catalog_hooks.record_analysis(
                filename,
                vision_result,
                data=analysis_source if isinstance(analysis_source, bytes) else None,
                sidecar_written=sidecar_written,
            )

        return AnalysisResponse(
            filename=filename,
            description=analysis.description,
            mood=analysis.mood,
            tags=analysis.tags,
            nsfw=analysis.nsfw,
            caption=caption,
            sd_caption=sd_caption,
            alt_text=analysis.alt_text if self.config.features.alt_text_enabled else None,
            sidecar_written=sidecar_written,
            platform_captions=platform_captions_dict,
            platform_limits=self._platform_limits(),
        )

    async def publish_image(
        self,
        filename: str,
        platforms: list[str] | None = None,
        caption_override: str | None = None,
        caption_overrides: dict[str, str] | None = None,
        finish_only: bool = False,
    ) -> PublishResponse:
        """Publish a specific image by delegating to the existing WorkflowOrchestrator.

        ``platforms`` cannot select: a list that is not exactly the enabled set is
        refused, because everything would go out anyway. ``finish_only`` archives an
        image that every platform already has and never sends.

        When caption_override is provided, the orchestrator skips AI caption
        generation and uses the caller-supplied text instead. ``caption_overrides``
        (#147) does the same per platform and wins over ``caption_override``.

        Raises:
            PlatformSelectionError: ``platforms`` is not the enabled set.
            CaptionCoverageError: ``caption_overrides`` does not cover the enabled set.
            FileNotFoundError: The image is not, or no longer, in the folder.
            PublishInProgressError: Another operation holds the image.
            AlreadyPublishedError: No database, and the image was published before.
            FinishOnlyError: ``finish_only`` while a platform does not have the post.
        """
        if platforms is not None:
            wanted = self._enabled_platforms()
            if not platforms or set(platforms) != wanted:
                raise PlatformSelectionError(
                    f"platforms must be left out or name exactly the enabled platforms: {', '.join(sorted(wanted))}"
                )
        if caption_overrides:
            # #147: validated here, not only in the route — every caller of this
            # method (route, scripts, future callers) must get the same refusal,
            # or a partial dict lets one platform receive another's text.
            enabled = set(CaptionSpec.for_platforms(self.config))
            missing = sorted(enabled - set(caption_overrides))
            unknown = sorted(set(caption_overrides) - enabled)
            if missing or unknown:
                raise CaptionCoverageError(
                    f"captions must cover every enabled platform; missing={missing} unknown={unknown}"
                )
        # After the caption check: a malformed dict is a 400 whatever the
        # filename, which is what the route answered before the check moved here.
        await self.ensure_known_image(filename)
        if not self.config.features.publish_enabled:
            log_json(
                self.logger,
                logging.INFO,
                "web_feature_publish_disabled",
                image=filename,
            )
            raise PermissionError("Publish feature is disabled via FEATURE_PUBLISH toggle")

        if caption_overrides:
            log_json(
                self.logger,
                logging.INFO,
                "web_publish_caption_overrides",
                image=filename,
                override_lengths={p: len(c) for p, c in caption_overrides.items()},
            )
        elif caption_override:
            log_json(
                self.logger,
                logging.INFO,
                "web_publish_caption_override",
                image=filename,
                override_length=len(caption_override),
            )

        # Resolve optional publisher secrets lazily (telegram/smtp) before publishing.
        await self._ensure_publishers()

        orchestrator = await self._ensure_orchestrator()
        execute_kwargs: dict[str, Any] = {"caption_override": caption_override}
        if caption_overrides:
            execute_kwargs["caption_overrides"] = caption_overrides
        if finish_only:
            execute_kwargs["finish_only"] = True
        try:
            async with self._curating(filename):
                result = await orchestrator.execute(
                    select_filename=filename,
                    dry_publish=False,
                    preview_mode=False,
                    **execute_kwargs,
                )
        except PublishInProgressError:
            log_json(self.logger, logging.INFO, "web_publish_already_in_progress", image=filename)
            raise
        self._raise_for_refused_run(result, filename)
        return await self._publish_response(result, filename)

    def _raise_for_refused_run(self, result: WorkflowResult, filename: str) -> None:
        """Raise for a run that stopped for a reason with its own status code."""
        error = result.error or ""
        if error.startswith(ALREADY_PUBLISHED_ERROR):
            # #139: no publish store, and this image is already in the posted set.
            log_json(self.logger, logging.INFO, "web_publish_already_published", image=filename)
            raise AlreadyPublishedError(error)
        if error == NO_IMAGES_ERROR or error.startswith(SELECTED_NOT_FOUND_ERROR):
            raise FileNotFoundError(error)
        if error == NOT_EVERYTHING_PUBLISHED:
            raise FinishOnlyError("Nothing was sent: this image cannot be finished now")

    async def _publish_response(self, result: WorkflowResult, filename: str) -> PublishResponse:
        debug = self.config.content.debug
        results = _platform_results(
            result, self._enabled_platforms(), has_store=self._publish_store is not None, debug=debug
        )
        succeeded = [r["success"] for r in results.values()]
        error = result.error
        if error is None and not results:
            error = "no_platform_enabled"
        elif error is None and debug:
            error = "debug_mode"
        return PublishResponse(
            filename=filename,
            results=results,
            archived=result.archived,
            any_success=any(succeeded),
            partial=any(succeeded) and not all(succeeded),
            error=error,
            delivery=await self.delivery_status(filename) if results and not result.archived else None,
        )

    @contextlib.asynccontextmanager
    async def _curating(self, filename: str) -> AsyncIterator[None]:
        """Hold the image's lock, and drop the cached listing afterwards, also after a failure.

        PUB-092: a photo that left the folder must not stay in the listing (or keep a trusted v).
        """
        async with image_lock(self._tenant, filename):
            try:
                yield
            finally:
                self.invalidate_image_listing()

    async def keep_image(self, filename: str) -> CurationResponse:
        """Keep the specified image by moving it (and its sidecars) into the configured keep folder."""
        await self.ensure_known_image(filename)
        if not self.config.features.keep_enabled:
            log_json(
                self.logger,
                logging.INFO,
                "web_feature_keep_disabled",
                image=filename,
            )
            raise PermissionError("Keep feature is disabled via FEATURE_KEEP_CURATE toggle")

        orchestrator = await self._ensure_orchestrator()
        async with self._curating(filename):
            await orchestrator.keep_image(filename, preview_mode=False, dry_run=False)

        dest = self.config.storage_paths.folder_keep or ""
        return CurationResponse(
            filename=filename,
            action="keep",
            destination_folder=dest,
            preview_only=False,
        )

    async def remove_image(self, filename: str) -> CurationResponse:
        """Remove the specified image by moving it (and its sidecars) into the configured remove folder."""
        await self.ensure_known_image(filename)
        if not self.config.features.remove_enabled:
            log_json(
                self.logger,
                logging.INFO,
                "web_feature_remove_disabled",
                image=filename,
            )
            raise PermissionError("Remove feature is disabled via FEATURE_REMOVE_CURATE toggle")

        orchestrator = await self._ensure_orchestrator()
        async with self._curating(filename):
            await orchestrator.remove_image(filename, preview_mode=False, dry_run=False)

        dest = self.config.storage_paths.folder_remove or ""
        return CurationResponse(
            filename=filename,
            action="remove",
            destination_folder=dest,
            preview_only=False,
        )

    async def delete_image(self, filename: str) -> CurationResponse:
        """Permanently delete the specified image from storage.

        This is a destructive operation and cannot be undone.
        """
        await self.ensure_known_image(filename)
        if not self.config.features.delete_enabled:
            log_json(
                self.logger,
                logging.INFO,
                "web_feature_delete_disabled",
                image=filename,
            )
            raise PermissionError("Delete feature is disabled via FEATURE_DELETE toggle")

        orchestrator = await self._ensure_orchestrator()
        async with self._curating(filename):
            await orchestrator.delete_image(filename, preview_mode=False, dry_run=False)

        return CurationResponse(
            filename=filename,
            action="delete",
            destination_folder="",  # No destination - permanently deleted
            preview_only=False,
        )

    async def verify_curation_folders(self) -> None:
        """Proactively ensure that configured Keep/Remove folders exist in storage.

        Safe to call repeatedly (idempotent). Only creates the folders for
        curation actions that are enabled and configured; does nothing when
        neither is.
        """
        tasks = []
        image_folder = self.config.storage_paths.image_folder.rstrip("/")

        if self.config.features.keep_enabled and self.config.storage_paths.folder_keep:
            keep_path = f"{image_folder}/{self.config.storage_paths.folder_keep}"
            tasks.append(self.storage.ensure_folder_exists(keep_path))

        if self.config.features.remove_enabled and self.config.storage_paths.folder_remove:
            remove_path = f"{image_folder}/{self.config.storage_paths.folder_remove}"
            tasks.append(self.storage.ensure_folder_exists(remove_path))

        if tasks:
            log_json(self.logger, logging.INFO, "web_verifying_curation_folders", count=len(tasks))
            await asyncio.gather(*tasks)
