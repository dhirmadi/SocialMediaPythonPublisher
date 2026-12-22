"""Stand-in for a platform that is enabled in config but could not be prepared.

It takes part in a publish run and reports a failed result with a fixed
reason, so the run does not archive and the platform is tried again next time.
"""

from publisher_v2.core.models import PublishResult
from publisher_v2.services.publishers.base import Publisher

REASON_UNAVAILABLE = "credential unavailable"
REASON_NOT_CONFIGURED = "credential not configured"


class UnavailablePublisher(Publisher):
    """Publisher that always fails with a fixed reason and does no I/O."""

    def __init__(self, platform_name: str, reason: str = REASON_UNAVAILABLE) -> None:
        """Hold the platform key and the fixed reason reported on publish."""
        self._platform_name = platform_name
        self._reason = reason

    @property
    def platform_name(self) -> str:
        """Return the platform key this stand-in replaces."""
        return self._platform_name

    def is_enabled(self) -> bool:
        """Report enabled so the platform takes part in the run."""
        return True

    async def publish(self, image_path: str, caption: str, context: dict | None = None) -> PublishResult:
        """Return a failed result with the fixed reason."""
        return PublishResult(success=False, platform=self._platform_name, error=self._reason)
