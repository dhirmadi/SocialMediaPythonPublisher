"""REL-1 (#83): per-platform image variants rendered once by the orchestrator.

Publishers must never write to a path they did not create; Telegram gets the
1280-wide variant, email a 2048-wide one (PUB-130); an image already within a
width is passed through unchanged.
"""

from __future__ import annotations

import random
from io import BytesIO
from typing import Any

import pytest
from caption_pipeline_fakes import BaseDummyStorage, make_app_config, stub_ai_service
from PIL import Image

from publisher_v2.core.models import PublishResult
from publisher_v2.core.workflow import WorkflowOrchestrator
from publisher_v2.services.publishers.base import Publisher


def _png_bytes(width: int = 2000, height: int = 1000, *, mode: str = "RGB") -> bytes:
    buf = BytesIO()
    color: Any = (255, 0, 0, 128) if mode == "RGBA" else "red"
    with Image.new(mode, (width, height), color=color) as img:
        img.save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes(
    width: int,
    height: int,
    *,
    orientation: int | None = None,
    mode: str = "RGB",
    quality: int = 95,
    noise: bool = False,
) -> bytes:
    """A JPEG of the given raw size; ``orientation`` writes EXIF tag 0x0112.

    ``noise`` fills it with seeded random pixels so the file is large, as a photo is.
    """
    buf = BytesIO()
    color: Any = (0, 0, 0, 0) if mode == "CMYK" else "red"
    if noise:
        raw = random.Random(130).randbytes(width * height * 3)
        source = Image.frombytes("RGB", (width, height), raw)
    else:
        source = Image.new(mode, (width, height), color=color)
    with source as img:
        exif = Image.Exif()
        if orientation is not None:
            exif[0x0112] = orientation
        img.save(buf, format="JPEG", quality=quality, exif=exif.tobytes())
    return buf.getvalue()


class _RecordingPublisher(Publisher):
    """Records the path and bytes it was handed at publish time."""

    def __init__(self, name: str, received: dict[str, dict[str, Any]]) -> None:
        self._name = name
        self._received = received

    @property
    def platform_name(self) -> str:
        return self._name

    def is_enabled(self) -> bool:
        return True

    async def publish(self, image_path: str, caption: str, context: Any = None) -> PublishResult:
        with open(image_path, "rb") as f:  # noqa: ASYNC230 — test helper reads a tiny local file
            data = f.read()
        with Image.open(BytesIO(data)) as img:
            width = img.size[0]
        self._received[self._name] = {"path": image_path, "bytes": data, "width": width}
        return PublishResult(success=True, platform=self._name)


async def test_each_publisher_gets_its_own_variant() -> None:
    source = _png_bytes(2000, 1000)
    storage = BaseDummyStorage(images=["test.jpg"], content=source)
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [
        _RecordingPublisher("telegram", received),
        _RecordingPublisher("email", received),
    ]

    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    result = await orchestrator.execute()

    assert result.success, result.error
    assert received["telegram"]["width"] == 1280
    # 2000 px is under email's 2048 cap — it must receive the original bytes.
    assert received["email"]["bytes"] == source
    # Distinct paths: no publisher shares a mutated file with another.
    paths = {info["path"] for info in received.values()}
    assert len(paths) == 2


async def test_source_temp_file_unchanged_and_variants_cleaned_up() -> None:
    source = _png_bytes(2000, 1000)
    storage = BaseDummyStorage(images=["test.jpg"], content=source)
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [
        _RecordingPublisher("telegram", received),
        _RecordingPublisher("email", received),
    ]

    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    result = await orchestrator.execute()

    assert result.success, result.error
    # Under the email cap, so email's variant is a byte copy of the source.
    assert received["email"]["bytes"] == source
    # All temp files (source + variants) are removed after the run.
    import os

    for info in received.values():
        assert not os.path.exists(info["path"])  # noqa: ASYNC240 — test assertion


async def _run_publish(source: bytes, filename: str) -> dict[str, dict[str, Any]]:
    """Run one real publish of ``source`` to recording telegram and email publishers."""
    storage = BaseDummyStorage(images=[filename], content=source)
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [
        _RecordingPublisher("telegram", received),
        _RecordingPublisher("email", received),
    ]
    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    result = await orchestrator.execute()
    assert result.success, result.error
    return received


async def test_email_variant_capped_to_2048_wide_jpeg() -> None:
    """PUB-130 AC1: a 3000x2000 JPEG reaches email as a 2048x1365 JPEG."""
    received = await _run_publish(_jpeg_bytes(3000, 2000), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "JPEG"
        assert img.size == (2048, 1365)


async def test_email_variant_applies_exif_orientation_before_capping() -> None:
    """PUB-130 AC2: width is measured after EXIF orientation; 4000x3000 rotated -> 2048x2730."""
    received = await _run_publish(_jpeg_bytes(4000, 3000, orientation=6), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.size == (2048, 2730)


async def test_email_variant_at_exact_width_is_byte_identical() -> None:
    """PUB-130 AC3: an image exactly 2048 wide is not resized."""
    source = _jpeg_bytes(2048, 1000)
    received = await _run_publish(source, "test.jpg")
    assert received["email"]["bytes"] == source


async def test_email_variant_keeps_png_format() -> None:
    """PUB-130 AC4: a wide PNG reaches email as a 2048-wide PNG, not a JPEG."""
    received = await _run_publish(_png_bytes(3000, 1000), "test.png")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "PNG"
        assert img.size[0] == 2048


async def test_email_variant_render_failure_falls_back_to_source(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """PUB-130 AC6: a failed email variant falls back to the source and is logged."""
    from publisher_v2.utils import images

    real = images.ensure_max_width

    def _fail_for_email(image_path: str, max_width: int = 1280, out_path: str | None = None, quality: int = 90) -> str:
        if out_path and ".email" in out_path:
            raise OSError("simulated render failure")
        return real(image_path, max_width, out_path, quality)

    monkeypatch.setattr(images, "ensure_max_width", _fail_for_email)
    source = _jpeg_bytes(3000, 2000)
    with caplog.at_level("WARNING", logger="publisher_v2.workflow"):
        received = await _run_publish(source, "test.jpg")

    assert received["email"]["bytes"] == source
    assert received["telegram"]["width"] == 1280
    assert any("publish_variant_render_failed" in r.getMessage() and "email" in r.getMessage() for r in caplog.records)


async def test_email_variant_of_large_jpeg_is_under_quarter_of_source() -> None:
    """PUB-130 AC7: a 6000x4000 photo-sized JPEG shrinks to 2048x1365 and under 25% of its bytes."""
    source = _jpeg_bytes(6000, 4000, noise=True)
    email = (await _run_publish(source, "test.jpg"))["email"]["bytes"]
    with Image.open(BytesIO(email)) as img:
        assert img.size == (2048, 1365)
    assert len(email) < len(source) * 0.25


async def test_preview_mode_renders_no_publish_variants(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUB-130 AC8: preview never renders variants and never calls a publisher."""
    from publisher_v2.utils import images

    calls: list[str] = []
    real = images.ensure_max_width

    def _spy(image_path: str, max_width: int = 1280, out_path: str | None = None, quality: int = 90) -> str:
        calls.append(image_path)
        return real(image_path, max_width, out_path, quality)

    monkeypatch.setattr(images, "ensure_max_width", _spy)
    storage = BaseDummyStorage(images=["test.jpg"], content=_jpeg_bytes(3000, 2000))
    received: dict[str, dict[str, Any]] = {}
    publishers: list[Publisher] = [
        _RecordingPublisher("telegram", received),
        _RecordingPublisher("email", received),
    ]
    orchestrator = WorkflowOrchestrator(make_app_config(), storage, stub_ai_service(), publishers)
    await orchestrator.execute(preview_mode=True)

    assert calls == []
    assert received == {}


async def test_email_variant_handles_cmyk_jpeg() -> None:
    """PUB-130 review focus: a wide CMYK JPEG is resized, not sent through the fallback."""
    received = await _run_publish(_jpeg_bytes(3000, 2000, mode="CMYK"), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "JPEG"
        assert img.size == (2048, 1365)


async def test_email_variant_keeps_png_alpha() -> None:
    """PUB-130 review focus: a wide RGBA PNG keeps its alpha channel."""
    received = await _run_publish(_png_bytes(3000, 1000, mode="RGBA"), "test.png")
    with Image.open(BytesIO(received["email"]["bytes"])) as img:
        assert img.format == "PNG"
        assert img.mode == "RGBA"
        assert img.size[0] == 2048


async def test_email_variant_rotated_under_width_is_copied() -> None:
    """PUB-130 review focus: raw 3000x2000 with Orientation 6 is 2000 wide oriented, so it is copied as is."""
    source = _jpeg_bytes(3000, 2000, orientation=6)
    received = await _run_publish(source, "test.jpg")
    assert received["email"]["bytes"] == source


async def test_email_variant_keeps_icc_profile() -> None:
    """PUB-130 final review: a resized variant keeps the source's ICC colour profile.

    Before PUB-130 email sent the original, profile included; dropping it on resize
    would shift colours of Adobe RGB, Display P3 and CMYK exports.
    """
    from PIL import ImageCms

    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    buf = BytesIO()
    with Image.new("RGB", (3000, 2000), color="red") as img:
        img.save(buf, format="JPEG", quality=95, icc_profile=icc)
    received = await _run_publish(buf.getvalue(), "test.jpg")
    with Image.open(BytesIO(received["email"]["bytes"])) as out:
        assert out.size == (2048, 1365)
        assert out.info.get("icc_profile") == icc
