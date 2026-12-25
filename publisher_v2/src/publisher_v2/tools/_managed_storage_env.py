"""Managed storage for the operator CLIs, built from the ``R2_*`` environment variables."""

from __future__ import annotations

import os
from typing import Any


def build_managed_storage_from_env() -> Any:
    """Construct ManagedStorage from the R2_* env vars (bypasses ApplicationConfig)."""
    from publisher_v2.config.schema import ManagedStorageConfig
    from publisher_v2.services.managed_storage import ManagedStorage

    config = ManagedStorageConfig(
        access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        endpoint_url=os.environ["R2_ENDPOINT_URL"],
        bucket=os.environ["R2_BUCKET_NAME"],
        region=os.environ.get("R2_REGION", "auto"),
    )

    return ManagedStorage(config)
