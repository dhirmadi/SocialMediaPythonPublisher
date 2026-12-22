"""PUB-131 scope 2: deterministic image features from the original bytes, without AI.

``publisher_v2.utils.images.image_features(data) -> ImageFeatures`` gives width, height and
orientation after EXIF rotation, a 64-bit difference hash and the EXIF capture time. Pillow is not
mocked: every image is built in memory, including one with EXIF Orientation 6 and DateTimeOriginal.
"""

from __future__ import annotations

import io
from datetime import datetime

from PIL import ExifTags, Image, ImageDraw

from publisher_v2.utils.images import resize_image_bytes


def _pattern(size: tuple[int, int] = (512, 384), *, mirrored: bool = False) -> Image.Image:
    """A non-uniform image: a horizontal gradient with a few dark blocks (so a dHash has real bits)."""
    w, h = size
    img = Image.new("L", size)
    img.putdata([int(255 * x / (w - 1)) for _y in range(h) for x in range(w)])
    draw = ImageDraw.Draw(img)
    draw.rectangle((w // 8, h // 6, w // 3, h // 2), fill=20)
    draw.ellipse((w // 2, h // 2, int(w * 0.85), int(h * 0.9)), fill=235)
    rgb = img.convert("RGB")
    return rgb.transpose(Image.Transpose.FLIP_LEFT_RIGHT) if mirrored else rgb


def _jpeg(img: Image.Image, exif: Image.Exif | None = None) -> bytes:
    buf = io.BytesIO()
    if exif is not None:
        img.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    else:
        img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _exif(*, orientation: int | None = None, taken: str | None = None) -> Image.Exif:
    exif = Image.Exif()
    if orientation is not None:
        exif[ExifTags.Base.Orientation] = orientation
    if taken is not None:
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.DateTimeOriginal] = taken
    return exif


def _distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def test_dhash_is_64_bit_and_stable_under_resize() -> None:
    """Scope 2: the dHash is a 64-bit integer; a resized copy stays within a few bits, another image does not."""
    from publisher_v2.utils.images import image_features

    original = _jpeg(_pattern())
    smaller = resize_image_bytes(original, 200)
    different = _jpeg(_pattern(mirrored=True))

    first = image_features(original).dhash
    again = image_features(original).dhash
    resized = image_features(smaller).dhash
    other = image_features(different).dhash

    assert isinstance(first, int) and not isinstance(first, bool)
    assert 0 <= first < 2**64
    assert first != 0 and other != 0, "a patterned image sets hash bits"
    assert first == again, "the hash is deterministic"
    assert _distance(first, resized) <= 4, "a resized copy must stay a near-duplicate"
    assert _distance(first, other) >= 16, "a different image must not look like a near-duplicate"


def test_exif_capture_time_read_from_original_bytes() -> None:
    """Scope 2: the capture time comes from EXIF DateTimeOriginal in the original bytes; none without it."""
    from publisher_v2.utils.images import image_features

    with_time = _jpeg(_pattern((120, 90)), _exif(taken="2024:05:06 07:08:09"))
    without = _jpeg(_pattern((120, 90)))

    assert image_features(with_time).captured_at == datetime(2024, 5, 6, 7, 8, 9)
    assert image_features(without).captured_at is None
    # The resized JPEG Analyze sends has lost its EXIF: the features must be read before resizing.
    assert image_features(resize_image_bytes(with_time, 60)).captured_at is None


def test_dimensions_and_orientation_follow_exif_rotation() -> None:
    """Scope 2: width, height and orientation are those after applying EXIF rotation."""
    from publisher_v2.utils.images import image_features

    # Stored 400x200 (landscape) with Orientation 6: it displays rotated, 200x400 (portrait).
    rotated = _jpeg(Image.new("RGB", (400, 200), (90, 60, 30)), _exif(orientation=6, taken="2023:01:02 03:04:05"))
    rotated_features = image_features(rotated)
    assert (rotated_features.width, rotated_features.height) == (200, 400)
    assert rotated_features.orientation == "portrait"
    assert rotated_features.captured_at == datetime(2023, 1, 2, 3, 4, 5)

    landscape = image_features(_jpeg(Image.new("RGB", (400, 200), (90, 60, 30))))
    assert (landscape.width, landscape.height, landscape.orientation) == (400, 200, "landscape")

    square = image_features(_jpeg(Image.new("RGB", (150, 150), (90, 60, 30))))
    assert (square.width, square.height, square.orientation) == (150, 150, "square")

    png = io.BytesIO()
    Image.new("RGBA", (30, 90), (1, 2, 3, 255)).save(png, format="PNG")
    tall = image_features(png.getvalue())
    assert (tall.width, tall.height, tall.orientation, tall.captured_at) == (30, 90, "portrait", None)
