"""Tests for /api/images/{filename}/thumbnail endpoint."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from publisher_v2.core.exceptions import StorageError
from publisher_v2.services.managed_storage import THUMBNAIL_RENDER_VERSION
from publisher_v2.web.app import app
from publisher_v2.web.dependencies import get_request_service


class MockWebImageService:
    """Mock WebImageService for testing."""

    def __init__(self, auto_view_enabled: bool = True):
        self.config = MagicMock()
        self.config.features = MagicMock()
        self.config.features.auto_view_enabled = auto_view_enabled
        self._thumbnail_bytes = b"\xff\xd8\xff\xe0JFIF"
        self._error = None
        # PUB-092: the fingerprint the tenant listing holds for every photo (None: nothing is
        # trusted), the effective ETag the storage reports for the bytes it returns, and a
        # record of what the endpoint asked for.
        self.listing_etag: str | None = None
        self.effective_etag = ""
        self.trust_calls: list[tuple[str, str | None]] = []
        self.thumbnail_calls: list[tuple[str, str, str | None]] = []

    async def get_thumbnail(self, filename: str, size: str = "w960h640") -> bytes:
        if self._error:
            raise self._error
        return self._thumbnail_bytes

    async def get_thumbnail_with_etag(
        self, filename: str, size: str = "w960h640", version: str | None = None
    ) -> tuple[bytes, str]:
        """PUB-092 Lead decision: bytes plus the effective ETag; delegates to ``get_thumbnail``."""
        self.thumbnail_calls.append((filename, size, version))
        return await self.get_thumbnail(filename, size), self.effective_etag

    async def trusted_thumbnail_version(self, filename: str, v: str | None) -> str | None:
        """PUB-092: trusted only when ``v`` equals the listing's fingerprint for the photo."""
        self.trust_calls.append((filename, v))
        if v is not None and self.listing_etag is not None and v == self.listing_etag:
            return v
        return None


@pytest.fixture
def mock_service():
    """Create a mock service with auto_view enabled."""
    return MockWebImageService(auto_view_enabled=True)


@pytest.fixture
def client_with_mock(mock_service):
    """Create test client with mocked service."""
    # Override the request-scoped service dependency
    app.dependency_overrides[get_request_service] = lambda request=None: mock_service
    yield TestClient(app), mock_service
    # Clean up
    app.dependency_overrides.clear()


def test_thumbnail_endpoint_returns_jpeg(client_with_mock):
    """GET /api/images/{filename}/thumbnail returns image/jpeg content type."""
    client, mock_service = client_with_mock

    response = client.get("/api/images/test.jpg/thumbnail")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content == b"\xff\xd8\xff\xe0JFIF"


def test_thumbnail_endpoint_sets_cache_headers(client_with_mock):
    """Thumbnail response includes Cache-Control header."""
    client, mock_service = client_with_mock

    response = client.get("/api/images/test.jpg/thumbnail")

    assert response.status_code == 200
    # #87 (SEC-7): the endpoint is permission-gated, so caching must be
    # private and vary on the cookie — never "public".
    assert "cache-control" in response.headers
    assert "private" in response.headers["cache-control"]
    assert "public" not in response.headers["cache-control"]
    assert "max-age=3600" in response.headers["cache-control"]
    assert response.headers.get("vary", "").lower().find("cookie") != -1


def test_thumbnail_endpoint_includes_correlation_id(client_with_mock):
    """Thumbnail response includes X-Correlation-ID header."""
    client, mock_service = client_with_mock

    response = client.get("/api/images/test.jpg/thumbnail")

    assert response.status_code == 200
    assert "x-correlation-id" in response.headers


def test_thumbnail_endpoint_accepts_size_parameter(client_with_mock):
    """Thumbnail endpoint accepts size query parameter."""
    client, mock_service = client_with_mock

    # Track the size parameter that was passed
    received_size = None
    original_get_thumbnail = mock_service.get_thumbnail

    async def capturing_get_thumbnail(filename: str, size: str = "w960h640") -> bytes:
        nonlocal received_size
        received_size = size
        return await original_get_thumbnail(filename, size)  # type: ignore[no-any-return]

    mock_service.get_thumbnail = capturing_get_thumbnail

    response = client.get("/api/images/test.jpg/thumbnail?size=w640h480")

    assert response.status_code == 200
    assert received_size == "w640h480"


def test_thumbnail_endpoint_rejects_invalid_size(client_with_mock):
    """Thumbnail endpoint rejects invalid size parameter."""
    client, mock_service = client_with_mock

    response = client.get("/api/images/test.jpg/thumbnail?size=invalid")

    assert response.status_code == 422  # Validation error


@pytest.mark.parametrize(
    ("error", "path", "status", "detail"),
    [
        pytest.param(
            "Failed to get thumbnail: path/not_found",
            "/api/images/nonexistent.jpg/thumbnail",
            404,
            "not found",
            id="thumbnail_endpoint_404_not_found",
        ),
        pytest.param(
            "Connection timeout",
            "/api/images/test.jpg/thumbnail",
            500,
            "internal error",
            id="thumbnail_endpoint_500_on_error",
        ),
    ],
)
def test_thumbnail_endpoint_storage_error_status(client_with_mock, error, path, status, detail):
    """Thumbnail endpoint returns 404 for missing images and 500 on unexpected errors."""
    client, mock_service = client_with_mock
    mock_service._error = StorageError(error)

    response = client.get(path)

    assert response.status_code == status
    assert detail in response.json()["detail"].lower()


def test_thumbnail_endpoint_requires_admin_when_auto_view_disabled(monkeypatch: pytest.MonkeyPatch):
    """Thumbnail requires admin when AUTO_VIEW is disabled.

    PUB-084 (#298): runs the real ``require_admin`` (Auth0 configured, no admin cookie) instead
    of a patched one. The 401 this used to assert was the patch's own ``side_effect``; the real
    guard answers 403 "Admin privileges required" (see web/test_route_auth_matrix.py).
    """
    mock_service = MockWebImageService(auto_view_enabled=False)
    monkeypatch.setenv("AUTH0_DOMAIN", "test.auth0.com")
    monkeypatch.setenv("AUTH0_CLIENT_ID", "cid")

    app.dependency_overrides[get_request_service] = lambda request=None: mock_service

    with TestClient(app) as client:
        response = client.get("/api/images/test.jpg/thumbnail")

    app.dependency_overrides.clear()
    assert response.status_code == 403
    assert response.json()["detail"] == "Admin privileges required"


def test_thumbnail_endpoint_503_when_admin_not_configured():
    """Thumbnail returns 503 when AUTO_VIEW disabled and admin not configured."""
    mock_service = MockWebImageService(auto_view_enabled=False)

    app.dependency_overrides[get_request_service] = lambda request=None: mock_service

    with patch("publisher_v2.web.app.is_admin_configured") as mock_admin_configured:
        mock_admin_configured.return_value = False

        with TestClient(app) as client:
            response = client.get("/api/images/test.jpg/thumbnail")

            assert response.status_code == 503
            assert "admin mode" in response.json()["detail"].lower()

    app.dependency_overrides.clear()


def test_thumbnail_endpoint_url_encodes_filename(client_with_mock):
    """Thumbnail endpoint handles URL-encoded filenames correctly."""
    client, mock_service = client_with_mock

    # Track the filename that was passed
    received_filename = None
    original_get_thumbnail = mock_service.get_thumbnail

    async def capturing_get_thumbnail(filename: str, size: str = "w960h640") -> bytes:
        nonlocal received_filename
        received_filename = filename
        return await original_get_thumbnail(filename, size)  # type: ignore[no-any-return]

    mock_service.get_thumbnail = capturing_get_thumbnail

    # Filename with spaces and special characters
    response = client.get("/api/images/my%20photo%20%281%29.jpg/thumbnail")

    assert response.status_code == 200
    # The filename should be decoded by FastAPI
    assert received_filename == "my photo (1).jpg"


def test_image_response_model_has_thumbnail_url():
    """ImageResponse model includes thumbnail_url field."""
    from publisher_v2.web.models import ImageResponse

    response = ImageResponse(
        filename="test.jpg",
        temp_url="https://storage.invalid/full/test.jpg",
        thumbnail_url="/api/images/test.jpg/thumbnail",
        sha256=None,
        caption="Test caption",
        has_sidecar=False,
    )

    assert response.thumbnail_url == "/api/images/test.jpg/thumbnail"
    assert response.temp_url == "https://storage.invalid/full/test.jpg"


def test_image_response_model_thumbnail_url_optional():
    """ImageResponse model allows thumbnail_url to be None."""
    from publisher_v2.web.models import ImageResponse

    # Should not raise - thumbnail_url is optional
    response = ImageResponse(
        filename="test.jpg",
        temp_url="https://storage.invalid/full/test.jpg",
        sha256=None,
        caption="Test caption",
        has_sidecar=False,
    )

    assert response.thumbnail_url is None


# =============================================================================================
# PUB-092: versioned thumbnail URLs, the trust decision and HTTP caching
# =============================================================================================

FP = "0123456789abcdef0123456789abcdef"  # a valid fingerprint (32 hex)  # pragma: allowlist secret
OTHER_FP = "fedcba9876543210fedcba9876543210"  # valid, but not the photo's  # pragma: allowlist secret
LONG_CACHE = "private, max-age=31536000, immutable"
SHORT_CACHE = "private, max-age=3600"


def _assert_todays_headers(response) -> None:  # type: ignore[no-untyped-def]
    """AC12: every response without a trusted, matching version keeps the pre-PUB-092 headers."""
    assert response.status_code == 200
    assert response.headers["cache-control"] == SHORT_CACHE
    assert "cookie" in response.headers.get("vary", "").lower()
    assert "etag" not in response.headers


def _assert_long_lived_headers(response, v: str, size: str) -> None:  # type: ignore[no-untyped-def]
    assert response.headers["cache-control"] == LONG_CACHE
    assert response.headers["etag"] == f'"{v}-{size}"'
    assert "cookie" in response.headers.get("vary", "").lower()


# --- real WebImageService over the boto3 / Dropbox SDK boundary ------------------------------


@pytest.fixture
def managed_service(monkeypatch: pytest.MonkeyPatch, tmp_path):  # type: ignore[no-untyped-def]
    """Build a real ``WebImageService`` on env-first managed storage; boto3's client is ``FakeS3``.

    Only the S3 client is faked (the shared harness fake, which gives each object the MD5 ETag
    S3 would). Returns ``(build, s3)``: seed ``s3`` first, then call ``build()``.
    """
    from web.conftest import MANAGED_ENV, FakeS3

    for key, value in {**MANAGED_ENV, "HOME": str(tmp_path)}.items():
        monkeypatch.setenv(key, value)
    for key in ("ORCHESTRATOR_BASE_URL", "DATABASE_URL", "CONFIG_PATH"):
        monkeypatch.delenv(key, raising=False)
    s3 = FakeS3()
    monkeypatch.setattr("publisher_v2.services.managed_storage.boto3.client", lambda *a, **k: s3)

    def _build():  # type: ignore[no-untyped-def]
        from publisher_v2.web.service import WebImageService

        return WebImageService()

    return _build, s3


class _DropboxSDK:
    """In-memory ``dropbox.Dropbox`` client: two photos in /Photos with Dropbox content hashes (64 hex)."""

    HASHES = {"a.jpg": FP * 2, "b.jpg": OTHER_FP * 2}

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        pass

    def files_list_folder(self, path: str):  # type: ignore[no-untyped-def]
        from types import SimpleNamespace

        import dropbox

        entries = [
            dropbox.files.FileMetadata(name=name, path_lower=f"{path}/{name}".lower(), content_hash=h)
            for name, h in self.HASHES.items()
        ]
        return SimpleNamespace(entries=entries, has_more=False, cursor=None)

    def files_get_temporary_link(self, path: str):  # type: ignore[no-untyped-def]
        from types import SimpleNamespace

        return SimpleNamespace(link=f"https://dl.example{path}")

    def files_download(self, path: str):  # type: ignore[no-untyped-def]
        import dropbox
        from dropbox.exceptions import ApiError

        err = dropbox.files.DownloadError.path(dropbox.files.LookupError.not_found)
        raise ApiError("req", err, None, None)

    def files_get_thumbnail_v2(self, **_kwargs: object):  # type: ignore[no-untyped-def]
        from types import SimpleNamespace

        return None, SimpleNamespace(content=b"\xff\xd8dropbox-thumb")


@pytest.fixture
def dropbox_service(monkeypatch: pytest.MonkeyPatch, tmp_path):  # type: ignore[no-untyped-def]
    """A real ``WebImageService`` on env-first Dropbox storage with the SDK client faked."""
    values = {
        "CONFIG_SOURCE": "env",
        "HOME": str(tmp_path),
        "STORAGE_PATHS": '{"root": "/Photos", "archive": "archive"}',
        "PUBLISHERS": "[]",
        "OPENAI_SETTINGS": "{}",
        "OPENAI_API_KEY": "sk-test",  # pragma: allowlist secret
        "DROPBOX_APP_KEY": "k",
        "DROPBOX_APP_SECRET": "s",
        "DROPBOX_REFRESH_TOKEN": "r",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    for key in ("ORCHESTRATOR_BASE_URL", "DATABASE_URL", "CONFIG_PATH", "STORAGE_PROVIDER"):
        monkeypatch.delenv(key, raising=False)
    with patch("publisher_v2.services.storage.dropbox.Dropbox", _DropboxSDK):
        from publisher_v2.web.service import WebImageService

        yield WebImageService()


async def test_image_response_thumbnail_url_carries_version(managed_service) -> None:  # type: ignore[no-untyped-def]
    """AC3: managed storage + a valid listing ETag -> ``thumbnail_url`` carries ``v=<etag>``.

    A photo whose listing ETag is not a valid fingerprint keeps exactly today's URL.
    """
    from web.conftest import MANAGED_KEY_PREFIX

    build, s3 = managed_service
    s3.add(f"{MANAGED_KEY_PREFIX}/my photo.jpg", b"first-photo")
    s3.add(f"{MANAGED_KEY_PREFIX}/plain.jpg", b"second-photo")
    s3.add(f"{MANAGED_KEY_PREFIX}/odd.jpg", b"third-photo", etag='"e"')  # not a valid fingerprint
    service = build()
    spaced = s3.etag(f"{MANAGED_KEY_PREFIX}/my photo.jpg")
    plain = s3.etag(f"{MANAGED_KEY_PREFIX}/plain.jpg")

    details = await service.get_image_details("my photo.jpg")
    assert details.thumbnail_url == f"/api/images/my%20photo.jpg/thumbnail?v={spaced}.{THUMBNAIL_RENDER_VERSION}"

    details = await service.get_image_details("plain.jpg")
    assert details.thumbnail_url == f"/api/images/plain.jpg/thumbnail?v={plain}.{THUMBNAIL_RENDER_VERSION}"

    details = await service.get_image_details("odd.jpg")
    assert details.thumbnail_url == "/api/images/odd.jpg/thumbnail"

    # The random-image response is built by the same helper and must agree.
    random_image = await service.get_random_image()
    expected = {
        "my photo.jpg": f"/api/images/my%20photo.jpg/thumbnail?v={spaced}.{THUMBNAIL_RENDER_VERSION}",
        "plain.jpg": f"/api/images/plain.jpg/thumbnail?v={plain}.{THUMBNAIL_RENDER_VERSION}",
        "odd.jpg": "/api/images/odd.jpg/thumbnail",
    }
    assert random_image.thumbnail_url == expected[random_image.filename]


async def test_dropbox_thumbnail_url_is_unchanged(dropbox_service) -> None:  # type: ignore[no-untyped-def]
    """AC4: on Dropbox, ``thumbnail_url`` has no ``v`` and no ``v`` is ever trusted.

    Tried: the listing's own content_hash, its 32-hex halves (valid fingerprints by shape),
    none, and junk.
    """
    service = dropbox_service

    details = await service.get_image_details("a.jpg")
    assert details.thumbnail_url == "/api/images/a.jpg/thumbnail"
    details = await service.get_image_details("b.jpg")
    assert details.thumbnail_url == "/api/images/b.jpg/thumbnail"

    for v in (FP * 2, FP, OTHER_FP, None, "not-a-fingerprint"):
        assert await service.trusted_thumbnail_version("a.jpg", v) is None

    # Lead decision: on Dropbox the service reports no effective ETag.
    data, etag = await service.get_thumbnail_with_etag("a.jpg", "w256h256", version=FP)
    assert data == b"\xff\xd8dropbox-thumb"
    assert etag == ""


async def test_mismatched_version_is_not_trusted(managed_service, client_with_mock) -> None:  # type: ignore[no-untyped-def]
    """AC10: absent, malformed or different ``v`` (or a photo missing from the listing) is not trusted.

    Service level on a real ``WebImageService`` over FakeS3; endpoint level on the mock service,
    where an untrusted ``v`` must reach storage as ``version=None`` with today's headers.
    """
    from web.conftest import MANAGED_KEY_PREFIX

    build, s3 = managed_service
    s3.add(f"{MANAGED_KEY_PREFIX}/a.jpg", b"alpha")
    s3.add(f"{MANAGED_KEY_PREFIX}/multi.jpg", b"multi", etag=f'"{FP}-4"')
    service = build()
    etag = s3.etag(f"{MANAGED_KEY_PREFIX}/a.jpg")
    assert etag not in (FP, OTHER_FP)

    # Positive controls: the photo's own fingerprint (single-part and multipart) is trusted.
    assert await service.trusted_thumbnail_version("a.jpg", etag) == etag
    assert await service.trusted_thumbnail_version("multi.jpg", f"{FP}-4") == f"{FP}-4"

    untrusted = [
        ("a.jpg", None),  # absent
        ("a.jpg", ""),  # empty
        ("a.jpg", "zzz"),  # malformed
        ("a.jpg", f'"{etag}"'),  # quoted: not a valid fingerprint
        ("a.jpg", etag[:-1]),  # 31 hex
        ("a.jpg", f"{etag}-"),  # dangling multipart suffix
        ("a.jpg", f"{etag}/../x"),  # junk after the fingerprint
        ("a.jpg", OTHER_FP),  # valid, but not this photo's
        ("multi.jpg", FP),  # the multipart ETag's prefix alone
        ("ghost.jpg", etag),  # a photo missing from the listing
        ("ghost.jpg", OTHER_FP),
    ]
    for filename, v in untrusted:
        assert await service.trusted_thumbnail_version(filename, v) is None, (filename, v)

    # Endpoint: an untrusted v takes today's path (version=None) and today's headers.
    client, mock_service = client_with_mock
    mock_service.listing_etag = FP
    mock_service.effective_etag = FP
    for query in ("", "&v=zzz", f"&v={OTHER_FP}", f"&v={FP}-"):
        mock_service.trust_calls.clear()
        mock_service.thumbnail_calls.clear()

        response = client.get(f"/api/images/a.jpg/thumbnail?size=w256h256{query}")

        _assert_todays_headers(response)
        expected_v = query.split("=", 1)[1] if query else None
        assert mock_service.trust_calls == [("a.jpg", expected_v)]
        assert mock_service.thumbnail_calls == [("a.jpg", "w256h256", None)]


# --- endpoint: AC12 / AC13 on the mock service -----------------------------------------------


def test_versioned_thumbnail_is_long_lived(client_with_mock) -> None:  # type: ignore[no-untyped-def]
    """AC12: trusted ``v`` and effective ETag == ``v`` -> one-year immutable, ETag "<v>-<size>"."""
    client, mock_service = client_with_mock
    mock_service.listing_etag = FP
    mock_service.effective_etag = FP

    response = client.get(f"/api/images/a.jpg/thumbnail?size=w256h256&v={FP}")

    assert response.status_code == 200
    assert response.content == b"\xff\xd8\xff\xe0JFIF"
    _assert_long_lived_headers(response, FP, "w256h256")
    assert mock_service.thumbnail_calls == [("a.jpg", "w256h256", FP)]

    # The default size names itself in the ETag too (the preview URL carries no size).
    response = client.get(f"/api/images/a.jpg/thumbnail?v={FP}")
    assert response.status_code == 200
    _assert_long_lived_headers(response, FP, "w960h640")

    # A multipart fingerprint is a valid version as well.
    mock_service.listing_etag = f"{FP}-7"
    mock_service.effective_etag = f"{FP}-7"
    response = client.get(f"/api/images/a.jpg/thumbnail?size=w256h256&v={FP}-7")
    _assert_long_lived_headers(response, f"{FP}-7", "w256h256")


def test_unversioned_thumbnail_keeps_short_cache(client_with_mock) -> None:  # type: ignore[no-untyped-def]
    """AC12: in every other case the headers are exactly today's.

    Covers: no ``v``; an untrusted ``v``; and a trusted ``v`` whose served bytes came from a
    different original (effective ETag != v, e.g. the photo changed inside the listing TTL),
    which must never be marked immutable.
    """
    client, mock_service = client_with_mock
    mock_service.listing_etag = FP

    cases = [
        ("", FP, None, None),  # no v
        (f"&v={OTHER_FP}", FP, OTHER_FP, None),  # untrusted v
        (f"&v={FP}", OTHER_FP, FP, FP),  # trusted v, but the bytes are from another version
        (f"&v={FP}", "", FP, FP),  # trusted v, no effective ETag reported
    ]
    for query, effective, sent_v, version in cases:
        mock_service.effective_etag = effective
        mock_service.trust_calls.clear()
        mock_service.thumbnail_calls.clear()

        response = client.get(f"/api/images/a.jpg/thumbnail?size=w256h256{query}")

        _assert_todays_headers(response)
        assert mock_service.trust_calls == [("a.jpg", sent_v)], query
        assert mock_service.thumbnail_calls == [("a.jpg", "w256h256", version)], query


def test_matching_if_none_match_returns_304_without_storage(client_with_mock, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """AC13: trusted ``v`` + matching If-None-Match -> 304, no body, long-lived headers, no storage read.

    The tag matches alone, with a ``W/`` prefix, or inside a comma-separated list. Negatives: a
    tag for another size, an untrusted ``v``, and a request failing the permission check never
    get a 304.
    """
    client, mock_service = client_with_mock
    mock_service.listing_etag = FP
    mock_service.effective_etag = FP
    real_get_thumbnail = mock_service.get_thumbnail

    def _no_storage(*_a, **_k):  # type: ignore[no-untyped-def]
        raise AssertionError("a 304 must not read the thumbnail (no HeadObject, no GetObject)")

    url = f"/api/images/a.jpg/thumbnail?size=w256h256&v={FP}"
    for if_none_match in (
        f'"{FP}-w256h256"',
        f'W/"{FP}-w256h256"',
        f'"something-else", "{FP}-w256h256"',
        f'"x",W/"{FP}-w256h256" , "y"',
    ):
        mock_service.get_thumbnail = _no_storage
        mock_service.trust_calls.clear()
        mock_service.thumbnail_calls.clear()

        response = client.get(url, headers={"If-None-Match": if_none_match})

        assert response.status_code == 304, if_none_match
        assert response.content == b""
        _assert_long_lived_headers(response, FP, "w256h256")
        assert mock_service.trust_calls == [("a.jpg", FP)]
        assert mock_service.thumbnail_calls == []

    mock_service.get_thumbnail = real_get_thumbnail

    # The tag names another size of the same photo: a normal 200.
    response = client.get(url, headers={"If-None-Match": f'"{FP}-w960h640"'})
    assert response.status_code == 200
    _assert_long_lived_headers(response, FP, "w256h256")

    # The v is not the photo's fingerprint (a deleted or changed photo): never a 304.
    response = client.get(
        f"/api/images/a.jpg/thumbnail?size=w256h256&v={OTHER_FP}",
        headers={"If-None-Match": f'"{OTHER_FP}-w256h256"'},
    )
    _assert_todays_headers(response)

    # Permission check first: admin required and no admin cookie -> today's 403, never 304.
    mock_service.config.features.auto_view_enabled = False
    monkeypatch.setenv("AUTH0_DOMAIN", "test.auth0.com")
    monkeypatch.setenv("AUTH0_CLIENT_ID", "cid")
    mock_service.trust_calls.clear()
    mock_service.thumbnail_calls.clear()
    response = client.get(url, headers={"If-None-Match": f'"{FP}-w256h256"'})
    assert response.status_code == 403
    assert mock_service.trust_calls == []
    assert mock_service.thumbnail_calls == []


@pytest.mark.parametrize("action", ["keep_image", "remove_image", "delete_image"])
async def test_curation_invalidates_listing_so_moved_photo_is_untrusted(
    managed_service, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:  # type: ignore[no-untyped-def]
    """AC10 security fix: after keep/remove/delete the photo leaves the listing at once.

    ``trusted_thumbnail_version`` reads the cached listing (30 s TTL). If curation does not
    drop that cache, a moved or deleted photo keeps a trusted ``v`` (and a 304 / immutable
    response) for up to the TTL, although it is no longer in the tenant's image folder.
    """
    from web.conftest import MANAGED_KEY_PREFIX

    for flag in ("FEATURE_KEEP_CURATE", "FEATURE_REMOVE_CURATE", "FEATURE_DELETE"):
        monkeypatch.setenv(flag, "true")
    build, s3 = managed_service
    s3.add(f"{MANAGED_KEY_PREFIX}/a.jpg", b"alpha")
    s3.add(f"{MANAGED_KEY_PREFIX}/b.jpg", b"bravo")
    service = build()
    etag = s3.etag(f"{MANAGED_KEY_PREFIX}/a.jpg")
    assert await service.trusted_thumbnail_version("a.jpg", etag) == etag  # listing now cached

    await getattr(service, action)("a.jpg")

    assert f"{MANAGED_KEY_PREFIX}/a.jpg" not in s3.objects  # the curation really moved/deleted it
    assert await service.trusted_thumbnail_version("a.jpg", etag) is None
    # The rest of the folder is still trusted after the refresh.
    other = s3.etag(f"{MANAGED_KEY_PREFIX}/b.jpg")
    assert await service.trusted_thumbnail_version("b.jpg", other) == other
