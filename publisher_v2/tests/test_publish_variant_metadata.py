"""Publish copies are re-encoded without embedded metadata, for every platform.

Every file handed to a publisher is a fresh render of the stored image: EXIF orientation
applied, the ICC profile kept, and no EXIF, XMP, IPTC or PNG text carried over. That holds
for images already within a platform's width and for platforms with no width at all. The
output format follows the decoded image, not the file name. A platform whose render fails
is not sent anything and is reported failed; the stored original is never sent.

Images are built in memory with Pillow. Publishers are recording fakes; storage is the
shared ``BaseDummyStorage``.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import struct
import tempfile
from io import BytesIO
from typing import Any

import pytest
from caption_pipeline_fakes import BaseDummyStorage, make_app_config, stub_ai_service
from PIL import Image, ImageCms, IptcImagePlugin
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.core.models import PublishResult, WorkflowResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.db.models import Base, PublishRecord
from publisher_v2.db.publish_store import PublishStore
from publisher_v2.services.publishers.base import Publisher

# Platform widths from platform_limits.yaml; "generic" has none.
WIDTHS = {"telegram": 1280, "email": 2048}

# Unique strings planted in the metadata, searched for in the sent bytes.
GPS_MARK = "GPSMARKDATUM"
SERIAL_MARK = "SERIALMARK0042"
XMP_MARK = "XMPMARK"
IPTC_MARK = "IPTCMARK"
PNG_TEXT_MARKS = ("PNGTEXTMARK", "PNGITXTMARK")

_TAG_MAKE = 0x010F
_TAG_MODEL = 0x0110
_TAG_ORIENTATION = 0x0112
_IFD_EXIF = 0x8769
_IFD_GPS = 0x8825
_TAG_BODY_SERIAL = 0xA431
_TAG_GPS_MAP_DATUM = 0x0012


# --- image builders -----------------------------------------------------------------------------


def _exif_bytes(*, orientation: int | None = None, gps: bool = True) -> bytes:
    """EXIF with camera make/model, a body serial and (optionally) a GPS IFD and orientation."""
    exif = Image.Exif()
    exif[_TAG_MAKE] = "MakeCo"
    exif[_TAG_MODEL] = "ModelX"
    if orientation is not None:
        exif[_TAG_ORIENTATION] = orientation
    if gps:
        gps_ifd = exif.get_ifd(_IFD_GPS)
        gps_ifd[1] = "N"
        gps_ifd[2] = (52.0, 22.0, 0.0)
        gps_ifd[3] = "E"
        gps_ifd[4] = (4.0, 53.0, 0.0)
        gps_ifd[_TAG_GPS_MAP_DATUM] = GPS_MARK
    exif.get_ifd(_IFD_EXIF)[_TAG_BODY_SERIAL] = SERIAL_MARK
    return exif.tobytes()


def _iptc_app13() -> bytes:
    """A JPEG APP13 segment holding one IPTC record (2:120 caption) inside a Photoshop 8BIM block."""
    record = b"\x1c\x02\x78" + struct.pack(">H", len(IPTC_MARK)) + IPTC_MARK.encode()
    block = b"8BIM" + b"\x04\x04" + b"\x00\x00" + struct.pack(">I", len(record)) + record
    if len(record) % 2:
        block += b"\x00"
    payload = b"Photoshop 3.0\x00" + block
    return b"\xff\xed" + struct.pack(">H", len(payload) + 2) + payload


def _two_tone(width: int, height: int, mode: str = "RGB") -> Image.Image:
    """Left half red, right half blue in stored pixels (so a rotation is visible).

    ``"P+tRNS"`` is a palette image (index 0 red, 1 blue); the caller saves index 0 as transparent.
    """
    if mode == "P+tRNS":
        img = Image.new("P", (width, height), 0)
        img.putpalette([255, 0, 0, 0, 0, 255] + [0] * (256 * 3 - 6))
        img.paste(1, (width // 2, 0, width, height))
        return img
    red: Any = (255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0)
    blue: Any = (0, 0, 255, 255) if mode == "RGBA" else (0, 0, 255)
    img = Image.new(mode, (width, height), red)
    img.paste(blue, (width // 2, 0, width, height))
    return img


def _tagged_jpeg(
    width: int,
    height: int,
    *,
    orientation: int | None = None,
    icc: bytes | None = None,
) -> bytes:
    """A JPEG carrying GPS EXIF, a camera serial, XMP and IPTC (plus an optional ICC profile)."""
    buf = BytesIO()
    params: dict[str, Any] = {
        "format": "JPEG",
        "quality": 95,
        "exif": _exif_bytes(orientation=orientation),
        "xmp": f'<x:xmpmeta xmlns:x="adobe:ns:meta/">{XMP_MARK}</x:xmpmeta>'.encode(),
    }
    if icc is not None:
        params["icc_profile"] = icc
    with _two_tone(width, height) as img:
        img.save(buf, **params)
    data = buf.getvalue()
    return data[:2] + _iptc_app13() + data[2:]


def _tagged_png(width: int, height: int, *, mode: str = "RGB") -> bytes:
    """A PNG carrying tEXt, iTXt and zTXt chunks."""
    info = PngInfo()
    info.add_text("Comment", PNG_TEXT_MARKS[0])
    info.add_itxt("Description", PNG_TEXT_MARKS[1])
    info.add_text("Location", "compressed text", zip=True)
    buf = BytesIO()
    params: dict[str, Any] = {"transparency": 0} if mode == "P+tRNS" else {}
    with _two_tone(width, height, mode) as img:
        img.save(buf, format="PNG", pnginfo=info, **params)
    return buf.getvalue()


def _srgb_icc() -> bytes:
    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


# --- harness ------------------------------------------------------------------------------------


class _RecordingPublisher(Publisher):
    """Records the path and bytes it was handed at publish time."""

    def __init__(self, name: str, received: dict[str, dict[str, Any]], on_publish: Any = None) -> None:
        self._name = name
        self._received = received
        self._on_publish = on_publish

    @property
    def platform_name(self) -> str:
        return self._name

    def is_enabled(self) -> bool:
        return True

    async def publish(self, image_path: str, caption: str, context: Any = None) -> PublishResult:
        with open(image_path, "rb") as f:  # noqa: ASYNC230 — test helper reads a small local file
            data = f.read()
        self._received[self._name] = {"path": image_path, "bytes": data, "context": context}
        if self._on_publish is not None:
            self._on_publish(self._name)
        return PublishResult(success=True, platform=self._name)


async def _run(
    source: bytes, filename: str, platforms: tuple[str, ...] = ("telegram", "email")
) -> tuple[WorkflowResult, dict[str, dict[str, Any]]]:
    storage = BaseDummyStorage(images=[filename], content=source)
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [_RecordingPublisher(p, received) for p in platforms]
    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    result = await orchestrator.execute()
    return result, received


def _assert_no_embedded_metadata(data: bytes) -> None:
    """No EXIF, XMP, IPTC or PNG text, read back with Pillow and searched for in the raw bytes."""
    with Image.open(BytesIO(data)) as img:
        img.load()
        assert len(img.getexif()) == 0, dict(img.getexif())
        for key in ("exif", "xmp", "XML:com.adobe.xmp", "photoshop"):
            assert key not in img.info, f"{key} in {sorted(img.info)}"
        assert IptcImagePlugin.getiptcinfo(img) is None
        assert not getattr(img, "text", {}), getattr(img, "text", {})
    for mark in (GPS_MARK, SERIAL_MARK, XMP_MARK, IPTC_MARK, *PNG_TEXT_MARKS):
        assert mark.encode() not in data, mark
    assert b"Exif" not in data


def _top_and_bottom(img: Image.Image) -> tuple[tuple[int, ...], tuple[int, ...]]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    return rgb.getpixel((w // 2, h // 10)), rgb.getpixel((w // 2, h - 1 - h // 10))  # type: ignore[return-value]


# --- AC1 ----------------------------------------------------------------------------------------


async def test_narrow_jpeg_variants_carry_no_embedded_metadata() -> None:
    """A 1000 px JPEG is within both widths, yet neither sent file carries its metadata."""
    source = _tagged_jpeg(1000, 700)
    result, received = await _run(source, "test.jpg")

    assert result.success, result.error
    assert set(received) == {"telegram", "email"}
    for platform, info in received.items():
        _assert_no_embedded_metadata(info["bytes"])
        with Image.open(BytesIO(info["bytes"])) as img:
            assert img.format == "JPEG", platform
            assert img.size == (1000, 700), platform


# --- AC2 ----------------------------------------------------------------------------------------


async def test_widthless_platform_gets_reencoded_png_without_text_chunks() -> None:
    """A platform with no resize width still gets a re-encoded PNG, without tEXt/iTXt/zTXt."""
    source = _tagged_png(900, 600)
    result, received = await _run(source, "test.png", platforms=("generic",))

    assert result.success, result.error
    sent = received["generic"]["bytes"]
    assert sent != source
    _assert_no_embedded_metadata(sent)
    with Image.open(BytesIO(sent)) as img:
        assert img.format == "PNG"
        assert img.size == (900, 600)


# --- AC3 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_size", "oriented_size"),
    [
        # Stored 600x1000, shown 1000x600: within both widths.
        pytest.param((600, 1000), (1000, 600), id="narrow"),
        # Stored 1600x3000, shown 3000x1600: wider than both widths.
        pytest.param((1600, 3000), (3000, 1600), id="wide"),
    ],
)
async def test_rotated_variant_is_upright_without_orientation_tag(
    raw_size: tuple[int, int], oriented_size: tuple[int, int]
) -> None:
    """Orientation 6 is applied: the sent image is upright (sides swapped) and carries no tag."""
    source = _tagged_jpeg(*raw_size, orientation=6)
    result, received = await _run(source, "test.jpg")

    assert result.success, result.error
    ow, oh = oriented_size
    for platform, info in received.items():
        with Image.open(BytesIO(info["bytes"])) as img:
            img.load()
            assert img.getexif().get(_TAG_ORIENTATION) is None, platform
            width, height = img.size
            expected_width = min(ow, WIDTHS[platform])
            assert width == expected_width, (platform, img.size)
            assert abs(height - expected_width * oh / ow) <= 1, (platform, img.size)
            # Stored left half (red) is the top once orientation 6 is applied.
            top, bottom = _top_and_bottom(img)
            assert top[0] > 200 and top[2] < 60, (platform, top)
            assert bottom[2] > 200 and bottom[0] < 60, (platform, bottom)


# --- AC4 ----------------------------------------------------------------------------------------


async def test_variant_keeps_icc_profile() -> None:
    """Each re-encoded variant keeps the source's ICC profile, including width-less platforms."""
    icc = _srgb_icc()
    source = _tagged_jpeg(1000, 700, icc=icc)
    result, received = await _run(source, "test.jpg", platforms=("telegram", "email", "generic"))

    assert result.success, result.error
    assert set(received) == {"telegram", "email", "generic"}
    for platform, info in received.items():
        assert info["bytes"] != source, f"{platform} got the stored file, not a re-encoded variant"
        with Image.open(BytesIO(info["bytes"])) as img:
            assert img.info.get("icc_profile") == icc, platform


# --- AC5 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "filename", "expected_mode"),
    [
        pytest.param("RGB", "test.jpg", "RGB", id="png-bytes-under-jpg-name"),
        pytest.param("RGBA", "test.png", "RGBA", id="rgba-png"),
        pytest.param("RGBA", "test.jpg", "RGBA", id="rgba-png-under-jpg-name"),
        pytest.param("P+tRNS", "test.png", "P", id="palette-png-with-trns"),
    ],
)
async def test_variant_format_follows_decoded_image(mode: str, filename: str, expected_mode: str) -> None:
    """The variant is a PNG because the bytes are a PNG, whatever the name; alpha and tRNS are kept."""
    source = _tagged_png(3000, 1000, mode=mode)
    result, received = await _run(source, filename, platforms=("telegram", "email", "generic"))

    assert result.success, result.error
    assert set(received) == {"telegram", "email", "generic"}
    for platform, info in received.items():
        assert os.path.splitext(info["path"])[1].lower() == ".png", (platform, info["path"])
        with Image.open(BytesIO(info["bytes"])) as img:
            assert img.format == "PNG", platform
            assert img.mode == expected_mode, platform
            assert img.size[0] == WIDTHS.get(platform, 3000), platform
            if mode == "P+tRNS":
                # Index 0 (the red left half) stays transparent; the blue right half stays opaque.
                assert img.info.get("transparency") == 0, (platform, img.info.get("transparency"))
                rgba = img.convert("RGBA")
                w, h = rgba.size
                left: Any = rgba.getpixel((w // 4, h // 2))
                right: Any = rgba.getpixel((3 * w // 4, h // 2))
                assert left[3] == 0, (platform, left)
                assert right[3] == 255 and right[2] > 200, (platform, right)


# --- AC6 ----------------------------------------------------------------------------------------


@pytest.fixture
async def publish_store(tmp_path: Any) -> Any:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'publish.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    yield PublishStore(factory)
    await engine.dispose()


def _render_failed_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    for record in caplog.records:
        try:
            data = json.loads(record.getMessage())
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("message") == "publish_variant_render_failed":
            lines.append(data)
    return lines


async def test_render_failure_skips_platform_and_marks_failed(
    publish_store: PublishStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed email render: email is not called, is reported and recorded failed; telegram still publishes.

    The failure is injected at Pillow's encoder: any save whose target names the email variant
    writes a partial file and then raises. The render failure is logged and no partial email
    file is left beside the source temp file.
    """
    caplog.set_level(logging.WARNING)
    real_save = Image.Image.save

    def _save(self: Image.Image, fp: Any, *args: Any, **kwargs: Any) -> None:
        target = str(getattr(fp, "name", fp))
        if ".email" in target:
            if isinstance(fp, (str, os.PathLike)):
                with open(fp, "wb") as partial:
                    partial.write(b"\xff\xd8partial")
            raise OSError("simulated encoder failure")
        real_save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", _save)

    created: list[str] = []
    real_named = tempfile.NamedTemporaryFile

    def _recording_named(*args: Any, **kwargs: Any) -> Any:
        handle = real_named(*args, **kwargs)
        created.append(handle.name)
        return handle

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _recording_named)

    source = _tagged_jpeg(3000, 2000)
    storage = BaseDummyStorage(images=["test.jpg"], content=source)
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [_RecordingPublisher("telegram", received), _RecordingPublisher("email", received)]
    orchestrator = WorkflowOrchestrator(
        make_app_config(),
        storage,
        stub_ai_service(),
        publishers,
        tenant="t1",
        publish_store=publish_store,
    )
    result = await orchestrator.execute()

    assert "email" not in received, "the email publisher was called although its render failed"
    assert set(received) == {"telegram"}
    assert received["telegram"]["bytes"] != source

    email_result = result.publish_results["email"]
    assert email_result.success is False
    assert email_result.error == "variant render failed"
    assert result.publish_results["telegram"].success is True
    assert result.partial is True

    async with publish_store._session_factory() as session:  # noqa: SLF001 — test introspection
        rows = (await session.execute(select(PublishRecord))).scalars().all()
    assert {r.platform: r.status for r in rows} == {"telegram": "published", "email": "failed"}

    failed = _render_failed_lines(caplog)
    assert [line.get("platform") for line in failed] == ["email"], failed

    assert created, "no source temp file was recorded"
    base = os.path.splitext(created[0])[0]
    assert glob.glob(f"{glob.escape(base)}.email*") == []


# --- AC7 ----------------------------------------------------------------------------------------


class _ServingStorage(BaseDummyStorage):
    """Records a copy of every body storage serves, so served bytes can be compared."""

    def __init__(self, *, images: list[str], content: bytes) -> None:
        super().__init__(images=images, content=content)
        self.served: list[bytes] = []

    async def download_image(self, folder: str, filename: str) -> bytes:
        body = await super().download_image(folder, filename)
        self.served.append(bytes(body))
        return body


async def test_publishing_leaves_source_bytes_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored object and the downloaded source temp file are byte-equal before and after rendering."""
    created: list[str] = []
    real_named = tempfile.NamedTemporaryFile

    def _recording_named(*args: Any, **kwargs: Any) -> Any:
        handle = real_named(*args, **kwargs)
        created.append(handle.name)
        return handle

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _recording_named)

    source = _tagged_jpeg(1000, 700, orientation=6, icc=_srgb_icc())
    stored = bytes(source)
    seen_at_publish: list[bytes] = []

    def _read_source(_platform: str) -> None:
        assert created, "no source temp file was recorded"
        with open(created[0], "rb") as f:
            seen_at_publish.append(f.read())

    storage = _ServingStorage(images=["test.jpg"], content=source)
    served_before = await storage.download_image("/Photos", "test.jpg")
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [
        _RecordingPublisher(p, received, on_publish=_read_source) for p in ("telegram", "email", "generic")
    ]
    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    result = await orchestrator.execute()
    served_after = await storage.download_image("/Photos", "test.jpg")

    assert result.success, result.error
    assert len(seen_at_publish) == 3
    assert all(data == stored for data in seen_at_publish)
    # What storage served: before the run, to the workflow, and after the run.
    assert served_before == stored
    assert served_after == stored
    assert len(storage.served) >= 3, "the workflow did not download the image from storage"
    assert all(data == stored for data in storage.served)
    # No publisher was handed the source temp file itself.
    assert all(info["path"] != created[0] for info in received.values())


async def test_publishers_receive_the_original_filename() -> None:
    """The sent file is a temporary copy, so the stored image's name travels in the context."""
    result, received = await _run(_tagged_jpeg(1000, 700), "lingerie-1369.jpg")

    assert result.success, result.error
    assert set(received) == {"telegram", "email"}
    for platform, info in received.items():
        assert "lingerie-1369" not in info["path"], platform
        assert info["context"]["image_filename"] == "lingerie-1369.jpg", platform
