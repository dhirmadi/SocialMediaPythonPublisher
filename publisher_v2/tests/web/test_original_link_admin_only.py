"""The presigned link to the stored original (``temp_url``) is handed to admin sessions only.

With public view on (``FEATURE_AUTO_VIEW=true``) a visitor without an admin session sees the
image through its thumbnail; ``temp_url`` comes back ``null``. An admin session gets the
presigned link as before. Drives the real app on env-first managed storage (``FakeS3``); the
admin cookie is minted for ``ADMIN_EMAIL``, which ``MANAGED_ENV`` puts on the allowlist.

The page side (no Full Size button without a link) is a browser flow:
``tests/e2e/test_original_link_ui.py``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from io import BytesIO

import pytest
from admin_identity import ADMIN_EMAIL
from fastapi.testclient import TestClient
from PIL import Image

from .conftest import MANAGED_KEY_PREFIX, FakeS3

ENDPOINTS = [
    pytest.param("/api/images/random", id="random"),
    pytest.param("/api/images/a.jpg", id="details"),
]


def _jpeg() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 48), (120, 80, 60)).save(buf, format="JPEG")
    return buf.getvalue()


@pytest.fixture
def public_view_client(managed_real_app: Callable[..., FakeS3]) -> Iterator[TestClient]:
    """The real app with public view on and one image, ``a.jpg``, in the managed root."""
    s3 = managed_real_app(env={"FEATURE_AUTO_VIEW": "true"})
    s3.add(f"{MANAGED_KEY_PREFIX}/a.jpg", _jpeg())
    from publisher_v2.web.app import app

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("path", ENDPOINTS)
def test_public_view_gets_no_original_link(public_view_client: TestClient, path: str) -> None:
    """No admin session: the image is served with its thumbnail URL and ``temp_url: null``."""
    res = public_view_client.get(path)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["filename"] == "a.jpg"
    assert body["thumbnail_url"].startswith("/api/images/a.jpg/thumbnail")
    assert "temp_url" in body
    assert body["temp_url"] is None


@pytest.mark.parametrize("path", ENDPOINTS)
def test_admin_gets_original_link(public_view_client: TestClient, path: str) -> None:
    """An admin session still gets the presigned link to the original."""
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    public_view_client.cookies.set(ADMIN_COOKIE_NAME, mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL))
    res = public_view_client.get(path)

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["filename"] == "a.jpg"
    assert body["temp_url"] is not None
    assert f"/{MANAGED_KEY_PREFIX}/a.jpg?X-Amz-Signature=" in body["temp_url"]


def test_image_response_temp_url_is_optional() -> None:
    """``ImageResponse.temp_url`` is ``str | None``: an image response can be built without a link."""
    from publisher_v2.web.models import ImageResponse

    resp = ImageResponse(filename="a.jpg", temp_url=None, has_sidecar=False)
    assert resp.temp_url is None


# --- AC15 ---------------------------------------------------------------------------------------

_STRICT_TOKEN = "strict-mode-token"  # pragma: allowlist secret


@pytest.mark.parametrize("path", ENDPOINTS)
def test_strict_header_mode_cookie_only_gets_no_original_link(
    managed_real_app: Callable[..., FakeS3], path: str
) -> None:
    """Strict header mode: the admin cookie alone gets ``temp_url: null``; cookie plus header gets the link.

    The same rule ``require_admin`` applies: with ``WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE`` on and a
    header backend configured, a cookie without a valid header is not an admin session.
    """
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    s3 = managed_real_app(
        env={
            "FEATURE_AUTO_VIEW": "true",
            "WEB_AUTH_TOKEN": _STRICT_TOKEN,
            "WEB_REQUIRE_HEADER_AUTH_WITH_COOKIE": "1",
        }
    )
    s3.add(f"{MANAGED_KEY_PREFIX}/a.jpg", _jpeg())
    from publisher_v2.web.app import app

    with TestClient(app) as client:
        client.cookies.set(ADMIN_COOKIE_NAME, mint_admin_cookie_value(host="testserver", email=ADMIN_EMAIL))

        cookie_only = client.get(path)
        assert cookie_only.status_code == 200, cookie_only.text
        assert cookie_only.json()["filename"] == "a.jpg"
        assert cookie_only.json()["temp_url"] is None

        with_header = client.get(path, headers={"Authorization": f"Bearer {_STRICT_TOKEN}"})
        assert with_header.status_code == 200, with_header.text
        assert with_header.json()["temp_url"] is not None
