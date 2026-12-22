"""Thumbnails and vision resizing apply EXIF orientation and handle every PNG mode upload accepts.

Thumbnails go through the real app (``GET /api/images/{f}/thumbnail``) on env-first managed
storage whose boto3 S3 client is the shared ``FakeS3`` (``managed_real_app`` from
``web/conftest.py``, reused as the e2e harness does). Images are built in memory with Pillow.
"""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from web import conftest as web_conftest
from web.conftest import MANAGED_KEY_PREFIX, FakeS3

from publisher_v2.utils.images import resize_image_bytes

# The web harness's managed-storage fixture, re-exported so this module can request it.
managed_real_app = web_conftest.managed_real_app

_TAG_ORIENTATION = 0x0112


def _png(mode: str) -> bytes:
    """A 120x80 PNG in ``mode``. ``"P+tRNS"`` is a palette PNG with a transparency chunk."""
    buf = BytesIO()
    if mode == "P+tRNS":
        img = Image.new("P", (120, 80), 1)
        img.putpalette([255, 0, 0, 0, 0, 255] + [0] * (256 * 3 - 6))
        img.save(buf, format="PNG", transparency=0)
        return buf.getvalue()
    fill: Any = {"RGBA": (200, 100, 50, 128), "P": 1, "LA": (120, 128), "I;16": 30000}[mode]
    img = Image.new(mode, (120, 80), fill)
    if mode == "P":
        img.putpalette([255, 0, 0, 0, 0, 255] + [0] * (256 * 3 - 6))
    img.save(buf, format="PNG")
    return buf.getvalue()


def _rotated_jpeg(width: int, height: int) -> bytes:
    """Stored ``width`` x ``height``, left half red, right half blue, EXIF orientation 6."""
    img = Image.new("RGB", (width, height), (255, 0, 0))
    img.paste((0, 0, 255), (width // 2, 0, width, height))
    exif = Image.Exif()
    exif[_TAG_ORIENTATION] = 6
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=95, exif=exif.tobytes())
    return buf.getvalue()


def _assert_upright(data: bytes) -> None:
    """Portrait, with the stored left half (red) on top, as orientation 6 displays it."""
    with Image.open(BytesIO(data)) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        assert height > width, rgb.size
        top: Any = rgb.getpixel((width // 2, height // 10))
        bottom: Any = rgb.getpixel((width // 2, height - 1 - height // 10))
        assert top[0] > 200 and top[2] < 60, top
        assert bottom[2] > 200 and bottom[0] < 60, bottom


def _thumbnail(managed_real_app: Callable[..., FakeS3], name: str, body: bytes) -> Any:
    s3 = managed_real_app(env={"FEATURE_AUTO_VIEW": "true"})
    s3.add(f"{MANAGED_KEY_PREFIX}/{name}", body)
    from publisher_v2.web.app import app

    with TestClient(app, raise_server_exceptions=False) as client:
        return client.get(f"/api/images/{name}/thumbnail")


# --- AC8 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode",
    [
        "RGBA",
        "P",
        # Pillow cannot write a "PA" PNG; a palette PNG with alpha is stored as P plus a tRNS chunk.
        pytest.param("P+tRNS", id="PA"),
        "LA",
        "I;16",
    ],
)
def test_thumbnail_renders_for_every_png_mode(managed_real_app: Callable[..., FakeS3], mode: str) -> None:
    """Every PNG mode upload accepts gets a 200 JPEG thumbnail, not a 500."""
    res = _thumbnail(managed_real_app, "img.png", _png(mode))

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(res.content)) as thumb:
        assert thumb.format == "JPEG"
        assert thumb.size[0] > 0
        if mode == "I;16":
            # 16-bit grey is scaled to 8 bits (30000 / 257 ~= 117), not clipped to white.
            value: Any = thumb.convert("L").getpixel((thumb.size[0] // 2, thumb.size[1] // 2))
            assert abs(value - 30000 / 257) <= 3, value


# --- AC9 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored_size", "longest_side"),
    [
        # Within the default 960x640 box once upright (400x600): not enlarged.
        pytest.param((600, 400), 600, id="under-box"),
        # Shown 1200x1800, fitted into 960x640 after the rotation: 427x640.
        pytest.param((1800, 1200), 640, id="over-box"),
    ],
)
def test_thumbnail_is_upright_for_orientation_6(
    managed_real_app: Callable[..., FakeS3], stored_size: tuple[int, int], longest_side: int
) -> None:
    """A stored landscape JPEG tagged orientation 6 gets a portrait thumbnail, red half on top.

    The box is applied to the upright image, so a large portrait fits the 640 px height.
    """
    res = _thumbnail(managed_real_app, "rotated.jpg", _rotated_jpeg(*stored_size))

    assert res.status_code == 200, res.text
    _assert_upright(res.content)
    with Image.open(BytesIO(res.content)) as thumb:
        assert max(thumb.size) == longest_side, thumb.size
        assert thumb.size[1] == longest_side, thumb.size


@pytest.mark.parametrize(
    ("size", "max_dimension"),
    [
        pytest.param((3000, 2000), 1024, id="resized"),
        pytest.param((600, 400), 1024, id="under-max"),
    ],
)
def test_vision_resize_is_upright_for_orientation_6(size: tuple[int, int], max_dimension: int) -> None:
    """``resize_image_bytes`` applies orientation 6 whether or not it shrinks the image."""
    out = resize_image_bytes(_rotated_jpeg(*size), max_dimension)

    _assert_upright(out)
    with Image.open(BytesIO(out)) as img:
        assert max(img.size) == min(max(size), max_dimension)


# --- AC14 ---------------------------------------------------------------------------------------

COMMENT_MARK = b"COMMENTMARK"


def _commented_jpeg(width: int, height: int) -> bytes:
    """A JPEG with a COM segment holding ``COMMENT_MARK``."""
    buf = BytesIO()
    Image.new("RGB", (width, height), (90, 140, 60)).save(buf, format="JPEG", quality=90, comment=COMMENT_MARK)
    data = buf.getvalue()
    assert COMMENT_MARK in data  # the fixture really carries the comment
    return data


def _assert_no_comment(data: bytes) -> None:
    assert COMMENT_MARK not in data
    with Image.open(BytesIO(data)) as img:
        assert "comment" not in img.info, img.info.get("comment")


def test_thumbnail_and_vision_bytes_carry_no_source_comment(managed_real_app: Callable[..., FakeS3]) -> None:
    """Neither the thumbnail nor the vision-resized bytes carry the source's JPEG comment."""
    source = _commented_jpeg(1200, 800)

    res = _thumbnail(managed_real_app, "commented.jpg", source)
    assert res.status_code == 200, res.text
    _assert_no_comment(res.content)

    # Shrunk, and re-encoded at its own size.
    for max_dimension in (1024, 2048):
        _assert_no_comment(resize_image_bytes(source, max_dimension))


def test_thumbnail_key_and_url_carry_render_version(managed_real_app: Callable[..., FakeS3]) -> None:
    """The stored thumbnail key and the ``?v=`` URL both carry a render version beside the ETag.

    A thumbnail stored under the earlier form (``_thumbs/<size>/<etag>.jpg``) is not served:
    the first view renders again and stores under the new key.
    """
    s3 = managed_real_app(env={"FEATURE_AUTO_VIEW": "true"})
    image_key = f"{MANAGED_KEY_PREFIX}/a.jpg"
    s3.add(image_key, _rotated_jpeg(600, 400))
    etag = s3.etag(image_key)
    size = "w960h640"
    old_store_key = f"{MANAGED_KEY_PREFIX}/_thumbs/{size}/{etag}.jpg"
    old_thumb = b"EARLIER-RENDER"
    s3.add(old_store_key, old_thumb)
    from publisher_v2.web.app import app

    with TestClient(app, raise_server_exceptions=False) as client:
        details = client.get("/api/images/a.jpg")
        assert details.status_code == 200, details.text
        thumbnail_url = details.json()["thumbnail_url"]
        assert etag in thumbnail_url
        assert thumbnail_url != f"/api/images/a.jpg/thumbnail?v={etag}"

        res = client.get(thumbnail_url)

    assert res.status_code == 200, res.text
    assert res.content != old_thumb
    _assert_upright(res.content)

    written = [p["Key"] for p in s3.puts if "/_thumbs/" in p["Key"]]
    assert written, "the render was not stored"
    for key in written:
        assert key.startswith(f"{MANAGED_KEY_PREFIX}/_thumbs/"), key
        assert etag in key, key
        assert key != old_store_key, key
