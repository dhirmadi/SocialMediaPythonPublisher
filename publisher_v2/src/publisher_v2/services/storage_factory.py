"""Storage factory — creates the storage backend from config."""

from __future__ import annotations

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import ApplicationConfig
from publisher_v2.services.storage_protocol import StorageProtocol


def create_storage(config: ApplicationConfig, settings: RuntimeSettings | None = None) -> StorageProtocol:
    """Return the ManagedStorage built from ``config.managed``.

    ``settings`` carries the already-parsed :class:`RuntimeSettings` so backends
    built on a request path do not re-read the environment (#143).
    """
    from publisher_v2.services.managed_storage import ManagedStorage

    return ManagedStorage(config.managed, settings=settings)
