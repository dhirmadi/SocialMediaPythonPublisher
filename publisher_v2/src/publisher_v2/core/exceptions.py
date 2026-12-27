"""Exception hierarchy for the publisher.

Everything raised deliberately by the application derives from
``SocialMediaPublisherError``, so a caller can catch that one type at the
boundary. Sub-hierarchies group failures by subsystem (config, storage, AI,
publishing) and the leaf types carry the retry semantics: a
``UsageMeteringError`` must not be retried, while
``OrchestratorUnavailableError`` may be.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from publisher_v2.core.models import AIUsage


class SocialMediaPublisherError(Exception):
    """Base exception for the application."""


class ConfigurationError(SocialMediaPublisherError):
    """Configuration is invalid or missing."""


class UnsupportedSchemaError(ConfigurationError):
    """Orchestrator runtime schema version is no longer supported (#97 stage 4)."""


class TenantNotFoundError(SocialMediaPublisherError):
    """Tenant/host does not map to a valid publisher_v2 runtime."""


class OrchestratorUnavailableError(SocialMediaPublisherError):
    """Orchestrator dependency is unavailable (retryable)."""


class CredentialResolutionError(SocialMediaPublisherError):
    """Failed to resolve secret material by credentials_ref."""


class StorageError(SocialMediaPublisherError):
    """Error accessing cloud storage."""


class StorageNotFoundError(StorageError):
    """The storage answered that the object does not exist."""


class StorageConflictError(StorageError):
    """The destination of a move is taken; nothing was written (PUB-107).

    ``reason`` is ``exists`` for the same filename and ``shared_name`` for another image or a
    caption file with the same stem.
    """

    def __init__(self, message: str, *, reason: Literal["exists", "shared_name"]) -> None:
        """Store why the destination is taken."""
        super().__init__(message)
        self.reason = reason


class AIServiceError(SocialMediaPublisherError):
    """AI analysis or caption generation failed.

    ``usage`` carries the tokens the failed calls still cost (PUB-132), so a caller
    can meter them; ``None`` when nothing was billed or nothing was recorded.
    """

    usage: AIUsage | None = None


class AIUnavailableError(AIServiceError):
    """No AI service can be used right now, or the AI stage ran into its time limit (retryable)."""


class VisionReplyError(AIServiceError):
    """The vision model answered, but the reply holds no usable analysis (PUB-132, #388).

    ``category`` is one of ``refusal``, ``content_filter``, ``length``, ``empty_reply``,
    ``empty_description`` or ``json_decode_error``. The message names only the category:
    model output never goes into it.
    """

    def __init__(self, message: str, *, category: str, usage: AIUsage | None = None) -> None:
        """Store the reply ``category`` and the ``usage`` of the call(s) that produced it."""
        super().__init__(message)
        self.category = category
        self.usage = usage


class CaptionReplyError(AIServiceError):
    """The model answered, but no platform got a usable caption.

    The message never quotes model output; ``usage`` holds the tokens the reply cost.
    """

    def __init__(self, message: str, *, usage: AIUsage | None = None) -> None:
        """Store the ``usage`` of the call(s) that produced the reply."""
        super().__init__(message)
        self.usage = usage


class PublishingError(SocialMediaPublisherError):
    """Error publishing to platform."""


class PublishInProgressError(PublishingError):
    """A publish for this image is already running (#139)."""


class AlreadyPublishedError(PublishingError):
    """This image was already published and will not be published again (#139)."""


class PublishStoreUnavailableError(PublishingError):
    """The publish store could not be reached to claim a lease (PUB-047 #186).

    Deliberately fail-closed: with a store configured, a claim that raises or
    exceeds ``publish_claim_timeout_seconds`` aborts the run instead of
    publishing unleased.
    """


class CaptionCoverageError(PublishingError):
    """A per-platform caption dict does not cover exactly the enabled platforms (#147).

    Anything less lets a platform fall back to another platform's text — the
    truncated-copy-to-email bug #147 exists to close.
    """


class PlatformSelectionError(PublishingError):
    """The requested platforms are not exactly the enabled ones. The message is shown to the caller."""


class FinishOnlyError(PublishingError):
    """A request that may only finish an image would have to send something. The message is shown to the caller."""


class DeliveryChoiceError(PublishingError):
    """The choice about an unconfirmed delivery cannot be applied. The message is shown to the caller."""


class UsageMeteringError(SocialMediaPublisherError):
    """Usage metering ingest call failed (non-retryable)."""


class InsufficientBalanceError(CredentialResolutionError):
    """Workspace cannot afford this platform-billed credential."""
