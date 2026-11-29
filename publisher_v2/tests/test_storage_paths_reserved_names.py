"""PUB-092 AC14: ``_thumbs`` is reserved for the R2 thumbnail store.

The store lives at ``<image_folder>/_thumbs/<size>/<etag>.jpg``. A keep, remove or archive folder
with that name would move photos into the store (and stored thumbnails into curation listings), so
config validation must reject it, whatever its case, with the same error type the schema already
raises for other invalid folder values.
"""

from __future__ import annotations

import pytest

from publisher_v2.config.schema import DropboxConfig, StoragePathConfig


def _schema_folder_error_type() -> type[Exception]:
    """The error type the schema raises today for an invalid folder value (Dropbox relative root)."""
    try:
        DropboxConfig(app_key="k", app_secret="s", refresh_token="r", image_folder="no-leading-slash")
    except Exception as exc:  # noqa: BLE001 - we want the exact type, whatever it is
        return type(exc)
    raise AssertionError("the schema no longer rejects a relative Dropbox folder; pick another reference")


@pytest.mark.parametrize(
    "field",
    ["folder_keep", "folder_remove", "archive_folder"],
)
@pytest.mark.parametrize(
    "value",
    ["_thumbs", "_THUMBS", "_Thumbs", "/Photos/_thumbs", "/Photos/_thumbs/"],
)
def test_thumbs_is_a_reserved_folder_name(field: str, value: str) -> None:
    """Keep, remove or archive named ``_thumbs`` (any case, bare or resolved under the root) is rejected."""
    error_type = _schema_folder_error_type()
    kwargs = {"image_folder": "/Photos", field: value}

    with pytest.raises(error_type):
        StoragePathConfig(**kwargs)

    # Guard: names that merely contain the word stay valid.
    for allowed in ("thumbs", "_thumbs_old", "/Photos/my_thumbs"):
        StoragePathConfig(**{"image_folder": "/Photos", field: allowed})
