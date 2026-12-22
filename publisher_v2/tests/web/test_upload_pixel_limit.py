"""Upload refuses images above ``Image.MAX_IMAGE_PIXELS``, not only above twice that.

Pillow raises ``DecompressionBombError`` above twice the limit and only warns between the
limit and twice it; the upload check treats that warning band as a refusal too (415, nothing
stored). Real app on env-first managed storage, boto3 faked (``library_upload``).
"""

from __future__ import annotations

import warnings

import pytest
from PIL import Image


async def test_upload_between_limit_and_double_is_refused(library_upload, monkeypatch: pytest.MonkeyPatch) -> None:
    """1600 px against a limit of 1000: inside the warning band, refused with 415 and not stored."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)  # warning above 1000, error above 2000
    data = library_upload.png(40, 40, mode="L")  # 1600 pixels

    # The refusal must not depend on how the process filters warnings.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        res = await library_upload.post(library_upload.body(data, filename="band.png"))

    assert res.status_code == 415, res.text
    assert library_upload.s3.puts == []
