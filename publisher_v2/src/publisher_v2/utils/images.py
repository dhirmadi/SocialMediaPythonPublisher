"""Pillow-backed image helpers: resizing and width capping for publishing.

Sets the process-wide decompression-bomb ceiling (#90/SEC-6) as an import side
effect, so this module must be imported before untrusted image bytes are
decoded.
"""

import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO

from PIL import ExifTags, Image, ImageOps

# #90 (SEC-6): global Pillow decompression-bomb ceiling. Pillow raises
# DecompressionBombError above 2x this pixel count; upload maps it to 415,
# the thumbnail path to 422.
Image.MAX_IMAGE_PIXELS = 40_000_000


def resize_image_bytes(data: bytes, max_dimension: int, quality: int = 85) -> bytes:
    """Resize image bytes so the longest side is <= max_dimension. Returns JPEG bytes.

    - Preserves aspect ratio with LANCZOS resampling.
    - Does NOT upscale images already smaller than max_dimension; they are still
      re-encoded as JPEG for downstream consistency (PUB-041 AC-04).
    - Non-RGB modes (RGBA, P, LA, etc.) are converted to RGB before JPEG encoding.
    """
    src = Image.open(BytesIO(data))
    w, h = src.size
    target: tuple[int, int] | None = None
    if max_dimension > 0 and max(w, h) > max_dimension:
        scale = max_dimension / max(w, h)
        target = (max(1, round(w * scale)), max(1, round(h * scale)))
        # PUB-091 #345: decode a JPEG at a reduced DCT scale instead of at full
        # resolution (~72 MB for 24 MP). Ask for the target size, not a square:
        # draft() stops at the smallest scale where *both* sides still cover the
        # request. A no-op for other formats. The target is computed from the
        # original size above, so output dimensions are unchanged.
        src.draft("RGB", target)
    # Apply EXIF orientation after draft() so the reduced decode still applies.
    oriented = ImageOps.exif_transpose(src) or src
    if target is not None and oriented.size != src.size:
        target = (target[1], target[0])
    img: Image.Image = oriented.convert("RGB") if oriented.mode != "RGB" else oriented

    if target is not None:
        img = img.resize(target, Image.Resampling.LANCZOS)

    # Start from an empty info dict so no comment or other source metadata is re-written.
    img.info = {}
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


@dataclass(frozen=True)
class ImageFeatures:
    """Deterministic features of the original image bytes (PUB-131), after EXIF rotation."""

    width: int
    height: int
    orientation: str  # "landscape", "portrait" or "square"
    dhash: int  # 64-bit difference hash
    captured_at: datetime | None  # EXIF DateTimeOriginal (naive), when present


# EXIF orientations that swap width and height when applied.
_SWAPPING_ORIENTATIONS = (5, 6, 7, 8)


def _exif_capture_time(exif: Image.Exif) -> datetime | None:
    raw = exif.get_ifd(ExifTags.IFD.Exif).get(ExifTags.Base.DateTimeOriginal)
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "ignore")
    if not isinstance(raw, str):
        return None
    try:
        return datetime.strptime(raw.strip("\x00 "), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def image_features(data: bytes) -> ImageFeatures:
    """Width, height and orientation after EXIF rotation, a 64-bit dHash and the EXIF capture time.

    Reads the original bytes (the resized JPEG sent to vision has no EXIF). CPU-bound: call it
    via ``asyncio.to_thread`` from async code.
    """
    with Image.open(BytesIO(data)) as src:
        exif = src.getexif()
        captured_at = _exif_capture_time(exif)
        width, height = src.size
        if exif.get(ExifTags.Base.Orientation) in _SWAPPING_ORIENTATIONS:
            width, height = height, width
        # Decode a JPEG at a reduced DCT scale: the hash needs only 9x8 pixels.
        src.draft("L", (64, 64))
        oriented = ImageOps.exif_transpose(src) or src
        small = oriented.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    pixels = small.tobytes()  # mode "L": one byte per pixel, row by row
    dhash = 0
    for row in range(8):
        for col in range(8):
            dhash = (dhash << 1) | int(pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    orientation = "landscape" if width > height else "portrait" if height > width else "square"
    return ImageFeatures(width=width, height=height, orientation=orientation, dhash=dhash, captured_at=captured_at)


def ensure_max_width(image_path: str, max_width: int = 1280, out_path: str | None = None, quality: int = 90) -> str:
    """Ensure the image is at most ``max_width`` pixels wide (#83).

    When ``out_path`` is given, the result is written there and the source file
    is NEVER modified (a straight copy when no resize is needed, so a variant
    path always exists). Without ``out_path`` the legacy in-place behavior is
    kept. EXIF orientation is applied before resizing so rotated phone photos
    don't come out sideways.
    """
    with Image.open(image_path) as img:
        oriented = ImageOps.exif_transpose(img) or img
        width, height = oriented.size
        if width <= max_width:
            if out_path and out_path != image_path:
                shutil.copyfile(image_path, out_path)
                return out_path
            return image_path
        new_height = int((max_width / width) * height)
        resized = oriented.resize((max_width, new_height), Image.Resampling.LANCZOS)
        target = out_path or image_path
        # PUB-130: keep the colour profile, or non-sRGB images shift colour. EXIF is
        # still dropped on purpose (orientation is already applied; strips GPS).
        icc = img.info.get("icc_profile")
        if icc:
            resized.save(target, quality=quality, icc_profile=icc)
        else:
            resized.save(target, quality=quality)
        return target


# Modes a JPEG file can hold; anything else is converted to RGB before encoding.
_JPEG_MODES = ("1", "L", "RGB", "CMYK")


def render_clean_variant(src_path: str, out_path: str, max_width: int | None) -> str:
    """Write a re-encoded publish copy of ``src_path`` and return the path written.

    EXIF orientation is applied, the image is narrowed to ``max_width`` only when
    wider (never without a width), and the ICC profile is kept. No EXIF, XMP,
    IPTC or PNG text is carried over. The output format follows the decoded image
    (PNG stays PNG, everything else becomes JPEG at quality 90), and the
    extension of ``out_path`` is set to match it. The source file is only read.
    """
    base, suffix = os.path.splitext(out_path)
    with Image.open(src_path) as img:
        is_png = img.format == "PNG"
        icc = img.info.get("icc_profile")
        transparency = img.info.get("transparency")
        out = ImageOps.exif_transpose(img) or img
        width, height = out.size
        if max_width and width > max_width:
            out = out.resize((max_width, int((max_width / width) * height)), Image.Resampling.LANCZOS)
        params: dict[str, object] = {}
        if is_png:
            fmt, ext = "PNG", ".png"
            if transparency is not None and out.mode in ("P", "L", "RGB"):
                params["transparency"] = transparency
        else:
            fmt = "JPEG"
            ext = suffix if suffix.lower() in (".jpg", ".jpeg") else ".jpg"
            params["quality"] = 90
            if out.mode not in _JPEG_MODES:
                out = out.convert("RGB")
        if icc:
            params["icc_profile"] = icc
        # Start from an empty info dict so no metadata the decoder picked up is re-written.
        out.info = {}
        target = f"{base}{ext}"
        try:
            out.save(target, format=fmt, **params)  # type: ignore[arg-type]
        except BaseException:
            if os.path.exists(target):
                os.unlink(target)
            raise
    return target
