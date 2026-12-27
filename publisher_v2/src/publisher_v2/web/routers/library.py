"""Admin Library API router — CRUD for managed storage objects.

Only active when the library feature is enabled (features.library_enabled).
All endpoints require require_auth + require_admin.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import unicodedata
from collections.abc import AsyncIterator, Iterator
from pathlib import PurePosixPath
from typing import Any, Literal

from botocore.exceptions import ClientError
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from publisher_v2.config.library_folders import resolve_folder
from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import StoragePathConfig
from publisher_v2.core.exceptions import PublishInProgressError, StorageConflictError, StorageError
from publisher_v2.services.catalog_hooks import CatalogHooks
from publisher_v2.services.storage_protocol import ObjectStorageProtocol
from publisher_v2.utils.logging import log_json, safe_error_code
from publisher_v2.utils.memory_io import reader_over
from publisher_v2.web.auth import require_admin, require_auth
from publisher_v2.web.catalog_sync import request_catalog_sync
from publisher_v2.web.dependencies import get_request_service
from publisher_v2.web.routing import GuardedRoute, auth_then_admin, check_before_body
from publisher_v2.web.service import WebImageService, image_lock
from publisher_v2.web.settings import get_runtime_settings

logger = logging.getLogger("publisher_v2.web.library")

router = APIRouter(prefix="/api/library", tags=["library"], route_class=GuardedRoute)


def _library_list_prefix(paths: StoragePathConfig, logical: str) -> str:
    """S3 list prefix with trailing slash. ``logical`` is '', 'archive', 'keep', or 'remove'."""
    root = paths.image_folder.strip("/")
    if not logical:
        return f"{root}/"
    if logical == "archive":
        block = resolve_folder(paths, "archive")
    elif logical == "keep":
        block = resolve_folder(paths, "keep")
    elif logical == "remove":
        block = resolve_folder(paths, "remove")
    else:
        return f"{root}/"
    return f"{block.strip('/')}/"


ALLOWED_MIME_TYPES = {"image/jpeg", "image/png"}
VALID_TARGET_FOLDERS = {"keep", "remove", "archive", "root"}

# Pillow format names mapped to a trustworthy MIME we will store/serve.
_PILLOW_FORMAT_TO_MIME: dict[str, str] = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
}


_MAX_IMAGE_DIMENSION_PX = 12_000


def _verify_image_bytes(data: bytes | bytearray | memoryview) -> str:
    """Validate ``data`` via magic-byte parsing and return the trustworthy MIME.

    Raises HTTPException(415) when the bytes do not parse as an allowed image,
    matching the contract of ``ALLOWED_MIME_TYPES``.
    """
    # Imported lazily — Pillow is heavy and only needed on upload.
    from PIL import Image, UnidentifiedImageError

    # Make sure the global bomb ceiling from utils.images is applied even if
    # nothing imported that module yet in this process.
    import publisher_v2.utils.images  # noqa: F401

    pixel_limit_detail = "Image exceeds the allowed pixel count"
    try:
        # #136: read the buffer in place — no BytesIO copy of the upload.
        with Image.open(reader_over(data)) as img:
            img.verify()
            fmt = (img.format or "").upper()
        # verify() invalidates the parser — reopen for dimensions (#90).
        with Image.open(reader_over(data)) as img2:
            width, height = img2.size
    except Image.DecompressionBombError:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=pixel_limit_detail,
        ) from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Uploaded file is not a recognized image",
        ) from None

    # Between MAX_IMAGE_PIXELS and twice that Pillow only warns; refuse that band
    # with an explicit check instead of a (process-wide, thread-unsafe) warning filter.
    max_pixels = Image.MAX_IMAGE_PIXELS
    if max_pixels is not None and width * height > max_pixels:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=pixel_limit_detail,
        )

    if width > _MAX_IMAGE_DIMENSION_PX or height > _MAX_IMAGE_DIMENSION_PX:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Image dimensions {width}x{height} exceed {_MAX_IMAGE_DIMENSION_PX}px",
        )

    mime = _PILLOW_FORMAT_TO_MIME.get(fmt)
    if mime is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported image format: {fmt or 'unknown'}",
        )
    return mime


# In-memory rate limit stores: {cookie_value: [timestamp, ...]}
_upload_rate_limit: dict[str, list[float]] = {}
_delete_rate_limit: dict[str, list[float]] = {}
_RATE_LIMIT_WINDOW = 60.0  # seconds
_RATE_LIMIT_MAX = 10  # uploads per window
_DELETE_RATE_LIMIT_MAX = 20  # deletes per window (higher: deletes are lighter)


# ---------------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------------


class LibraryObject(BaseModel):
    """One listed image: bare filename (not the full object key), byte size, modified timestamp."""

    key: str
    size: int
    last_modified: str
    # PUB-092 AC1: the listing's ETag without quotes ("" when unknown).
    etag: str = ""


class LibraryListResponse(BaseModel):
    """One page of the library grid.

    ``cursor`` is only populated on the legacy storage-cursor path; the
    buffered path (filter/sort/offset/anchor) paginates in memory and leaves it
    None. ``total_in_window`` and ``truncated`` describe the scanned window,
    not the whole bucket: ``truncated`` True means the scan budget was hit, so
    the count is a lower bound. ``anchor_offset`` is set only when an
    ``anchor_key`` was found, and carries the offset of the page holding it.
    """

    objects: list[LibraryObject]
    cursor: str | None = None
    total_in_window: int = 0
    truncated: bool = False
    anchor_offset: int | None = None


class LibraryUploadResponse(BaseModel):
    """Result of an upload: the stored filename (possibly sanitized) and the bytes written."""

    key: str
    size: int


class LibraryDeleteResponse(BaseModel):
    """Result of a delete: the filename removed, and whether a .txt sidecar went with it."""

    deleted: str
    sidecar_deleted: bool


class LibraryMoveRequest(BaseModel):
    """Move request body; both folders must be one of VALID_TARGET_FOLDERS.

    ``source_folder`` (PUB-048 AC7) defaults to ``"root"``, which is exactly what
    the router assumed before it existed — existing callers are unaffected.
    """

    target_folder: str = Field(max_length=64)
    source_folder: str = Field(default="root", max_length=64)


class LibraryMoveResponse(BaseModel):
    """Result of a move: the filename moved and the folder it now lives in."""

    moved: str
    destination: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _check_library_available(service: WebImageService) -> None:
    """Raise 404 if library is not available for this instance."""
    if not service.config.features.library_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Library is not available for this instance",
        )


def _get_max_upload_bytes(settings: RuntimeSettings) -> int:
    """Max upload size in bytes (LIBRARY_MAX_UPLOAD_MB, default 20 MB; #143: injected)."""
    return settings.library_max_upload_mb * 1024 * 1024


def _sanitize_filename(filename: str) -> str:
    """Sanitize upload filename: strip path traversal, normalize unicode, drop hostile chars."""
    name = PurePosixPath(filename).name
    name = unicodedata.normalize("NFC", name)
    # Drop control characters (incl. NUL) and bidi/format characters that
    # enable deceptive filename rendering (RTL override etc.).
    name = "".join(ch for ch in name if unicodedata.category(ch) not in {"Cc", "Cf"})
    # Strip path separators that survived basename extraction (defense in depth).
    name = name.replace("/", "").replace("\\", "")
    # Block pure-dot prefixes and parent traversal sequences.
    if name in {"", ".", ".."} or name.startswith(".."):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename")
    if name.startswith("."):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename")
    if len(name) > 255:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Filename too long")
    return name


def _prune_rate_dict(store: dict[str, list[float]], now: float) -> None:
    """#91 (SEC-10): drop cookie keys whose entries have all aged out."""
    stale = [key for key, stamps in store.items() if not stamps or now - stamps[-1] >= _RATE_LIMIT_WINDOW]
    for key in stale:
        store.pop(key, None)


def _check_rate_limit(request: Request) -> None:
    """Check upload rate limit (10/minute per admin session)."""
    cookie_val = request.cookies.get("pv2_admin", "anonymous")
    now = time.time()
    _prune_rate_dict(_upload_rate_limit, now)

    if cookie_val not in _upload_rate_limit:
        _upload_rate_limit[cookie_val] = []

    # Prune old entries
    _upload_rate_limit[cookie_val] = [t for t in _upload_rate_limit[cookie_val] if now - t < _RATE_LIMIT_WINDOW]

    if len(_upload_rate_limit[cookie_val]) >= _RATE_LIMIT_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Upload rate limit exceeded (max 10/minute)",
        )

    _upload_rate_limit[cookie_val].append(now)


def _check_delete_rate_limit(request: Request) -> None:
    """Check delete rate limit (20/minute per admin session)."""
    cookie_val = request.cookies.get("pv2_admin", "anonymous")
    now = time.time()
    _prune_rate_dict(_delete_rate_limit, now)

    if cookie_val not in _delete_rate_limit:
        _delete_rate_limit[cookie_val] = []

    _delete_rate_limit[cookie_val] = [t for t in _delete_rate_limit[cookie_val] if now - t < _RATE_LIMIT_WINDOW]

    if len(_delete_rate_limit[cookie_val]) >= _DELETE_RATE_LIMIT_MAX:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Delete rate limit exceeded (max 20/minute)",
        )

    _delete_rate_limit[cookie_val].append(now)


def _check_delete_enabled(service: WebImageService) -> None:
    """Raise 403 if delete feature is disabled."""
    if not service.config.features.delete_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Delete feature is disabled",
        )


def _sanitize_filter(q: str | None) -> str | None:
    """Sanitize filter query: strip path traversal chars, null bytes, enforce max length."""
    if not q:
        return None
    cleaned = q.replace("/", "").replace("\\", "").replace("..", "").replace("\x00", "")
    cleaned = cleaned.strip()[:100]
    return cleaned or None


def _get_scan_budget(settings: RuntimeSettings) -> int:
    """Listing scan budget (LIBRARY_SCAN_BUDGET, default 5000; #143: injected)."""
    return settings.library_scan_budget


_SORT_KEYS = {
    "name": lambda obj: obj["key"].lower(),
    "last_modified": lambda obj: obj["last_modified_raw"],
    "size": lambda obj: obj["size"],
}

_VALID_SORT_FIELDS = {"name", "last_modified", "size"}
_VALID_ORDER_VALUES = {"asc", "desc"}


async def _list_objects_buffered(
    service: WebImageService,
    prefix: str,
    q: str | None,
    sort: str,
    order: str,
    offset: int,
    limit: int,
    scan_budget: int,
    anchor_key: str | None = None,
) -> dict[str, Any]:
    """Scan up to scan_budget keys, filter, sort, paginate in memory.

    When *anchor_key* is provided the offset is overridden to the page
    containing that filename (same sort/filter), so the grid opens on the
    page that holds the anchor image.
    """
    storage: ObjectStorageProtocol = service.storage  # type: ignore[assignment]
    _image_suffixes = (".jpg", ".jpeg", ".png")
    sanitized_q = _sanitize_filter(q)

    # #96: the router talks ONLY to the storage protocol; page fetching,
    # bucket names and PUB-045 metering live inside ManagedStorage.
    items: list[dict[str, Any]] = []
    continuation: str | None = None
    truncated = False
    for _ in range(500):  # safety cap on pages
        if len(items) >= scan_budget:
            truncated = True
            break
        page = await storage.list_objects(prefix, cursor=continuation, limit=min(1000, scan_budget - len(items)))
        for obj in page["items"]:
            key: str = obj["key"]
            fname = key.rsplit("/", 1)[-1] if "/" in key else key
            if not fname.lower().endswith(_image_suffixes):
                continue
            items.append(
                {
                    "key": fname,
                    "size": obj.get("size", 0),
                    "last_modified_raw": obj.get("last_modified") or "",
                    "last_modified": str(obj.get("last_modified") or ""),
                    "etag": obj.get("etag") or "",
                }
            )
            if len(items) >= scan_budget:
                if page["is_truncated"]:
                    truncated = True
                break
        if not page["is_truncated"] or not page["cursor"]:
            break
        continuation = page["cursor"]

    # Apply filter
    if sanitized_q:
        q_lower = sanitized_q.lower()
        items = [it for it in items if q_lower in it["key"].lower()]

    # Sort
    sort_key = _SORT_KEYS[sort]
    items.sort(key=sort_key, reverse=(order == "desc"))

    total_in_window = len(items)

    # When anchor_key is given, find its position and override offset
    anchor_offset: int | None = None
    effective_offset = offset
    if anchor_key:
        for idx, it in enumerate(items):
            if it["key"] == anchor_key:
                effective_offset = (idx // limit) * limit
                anchor_offset = effective_offset
                break
        # anchor not found in window → keep caller-supplied offset

    # Paginate
    page_items = items[effective_offset : effective_offset + limit]

    # Build response objects (drop last_modified_raw)
    objects = [
        {"key": it["key"], "size": it["size"], "last_modified": it["last_modified"], "etag": it["etag"]}
        for it in page_items
    ]

    return {
        "objects": objects,
        "cursor": None,
        "total_in_window": total_in_window,
        "truncated": truncated,
        "anchor_offset": anchor_offset,
    }


async def _list_objects_from_storage(
    service: WebImageService, prefix: str, cursor: str | None, limit: int
) -> dict[str, Any]:
    """List objects from managed storage with size/metadata.

    Uses S3 ``Delimiter='/'`` so only **immediate** child objects under ``prefix``
    are returned (same semantics as :meth:`ManagedStorage.list_images`). Without
    this, keys under ``{root}/archive/`` would also match ``{root}/`` and appear
    incorrectly as files in the library "root" view.
    """
    # Library endpoints only run for ManagedStorage (guarded by _check_library_available)
    storage: ObjectStorageProtocol = service.storage  # type: ignore[assignment]
    _image_suffixes = (".jpg", ".jpeg", ".png")

    objects: list[dict[str, Any]] = []
    continuation: str | None = cursor
    page_cap = min(max(limit, 1), 200)

    for _ in range(100):
        if len(objects) >= limit:
            break
        page = await storage.list_objects(prefix, cursor=continuation, limit=page_cap)
        for obj in page["items"]:
            key: str = obj["key"]
            fname = key.rsplit("/", 1)[-1] if "/" in key else key
            if not fname.lower().endswith(_image_suffixes):
                continue
            objects.append(
                {
                    "key": fname,
                    "size": obj.get("size", 0),
                    "last_modified": str(obj.get("last_modified") or ""),
                    "etag": obj.get("etag") or "",
                }
            )
            if len(objects) >= limit:
                next_cursor: str | None = page["cursor"] if page["is_truncated"] else None
                return {"objects": objects[:limit], "cursor": next_cursor}
        if not page["is_truncated"] or not page["cursor"]:
            return {"objects": objects, "cursor": None}
        continuation = page["cursor"]

    return {"objects": objects[:limit], "cursor": None}


def _invalidate_listing(service: WebImageService) -> None:
    """Drop the service's cached listing after a write (#144).

    Called directly rather than through getattr: a rename would then be a type
    error here instead of a silent no-op that brings back the 30-second window
    where a just-uploaded file cannot be moved.
    """
    service.invalidate_image_listing()


def _catalog_hooks(service: Any) -> CatalogHooks | None:
    """The service's catalog hooks (PUB-131), or None; the isinstance guard keeps mock services working."""
    hooks = getattr(service, "catalog_hooks", None)
    return hooks if isinstance(hooks, CatalogHooks) else None


def _log_storage_fault(event: str, operation: str, exc: StorageError) -> None:
    """Log the class and S3 error code of a storage fault; neither goes into the response."""
    cause = exc.__cause__ or exc
    fields = {"operation": operation, "error_type": type(cause).__name__}
    if isinstance(cause, ClientError):
        fields["code"] = safe_error_code(cause.response.get("Error", {}).get("Code")) or "unknown"
    log_json(logger, logging.WARNING, event, **fields)


def _conflict(detail: str, reason: Literal["exists", "shared_name", "busy"]) -> HTTPException:
    """A 409 that names its reason in ``X-Conflict-Reason`` (PUB-107)."""
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail, headers={"X-Conflict-Reason": reason})


@contextlib.contextmanager
def _storage_faults_as_503(operation: str) -> Iterator[None]:
    """Answer 503, without the storage error text, when storage fails (PUB-107)."""
    try:
        yield
    except StorageError as exc:
        _log_storage_fault("library_storage_failed", operation, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Storage did not respond as expected. Please retry."
        ) from None


@contextlib.asynccontextmanager
async def _exclusive(service: WebImageService, filename: str, operation: str) -> AsyncIterator[None]:
    """Hold the image's lock from the first check to the last write; 409 when it is held, 503 on a storage fault."""
    try:
        async with image_lock(service._tenant, filename):
            with _storage_faults_as_503(operation):
                yield
    except PublishInProgressError:
        raise _conflict("Another operation on this image is in progress", "busy") from None


async def _object_exists_or_503(storage: ObjectStorageProtocol, key: str, operation: str) -> bool:
    """Whether ``key`` exists, for a write guard; 503 when the store cannot say (PUB-063).

    The S3 error code goes to the log only, never into the response.
    """
    try:
        return await storage.object_exists(key)
    except StorageError as exc:
        _log_storage_fault("library_existence_check_failed", operation, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not confirm whether the file exists. Please retry.",
        ) from None


async def _upload_to_storage(
    service: WebImageService, filename: str, data: bytes | bytearray, content_type: str, overwrite: bool = False
) -> dict[str, Any]:
    """Upload file to managed storage (protocol-only, #96; metering inside)."""
    folder = service.config.storage_paths.image_folder
    key = f"{folder.strip('/')}/{filename}".lstrip("/")
    storage: ObjectStorageProtocol = service.storage  # type: ignore[assignment]
    # PUB-048 AC9: a silent overwrite of an existing image is data loss.
    if not overwrite and await _object_exists_or_503(storage, key, "upload"):
        raise _conflict(f"File already exists: {filename}. Retry with ?overwrite=true to replace it.", "exists")
    # PUB-107 AC10: images that share a stem would share one caption file.
    others = [n for n in await storage.names_with_stem(folder, filename) if n != filename and not n.endswith(".txt")]
    if others:
        raise _conflict(
            f"Another photo already uses this name with a different extension: {others[0]}. Rename your file.",
            "shared_name",
        )
    try:
        await storage.put_object(key, data, content_type)
    finally:
        _invalidate_listing(service)
    hooks = _catalog_hooks(service)
    if overwrite and hooks is not None:
        await hooks.mark_changed(filename)
    return {"key": key, "size": len(data)}


async def _delete_from_storage(service: WebImageService, filename: str) -> dict[str, Any]:
    """Delete image + sidecar from managed storage (protocol-only, #96)."""
    # PUB-048 AC10: only image names the root listing knows may be deleted —
    # without this, a raw sidecar key (or any unlisted object) was deletable.
    await service.ensure_known_image(filename)
    try:
        outcome = await service.storage.delete_file_with_sidecar(service.config.storage_paths.image_folder, filename)
    finally:
        _invalidate_listing(service)
    if not outcome.found:
        raise FileNotFoundError(f"File not found: {filename}")
    hooks = _catalog_hooks(service)
    if hooks is not None:
        await hooks.removed(filename)
    return {"deleted": filename, "sidecar_deleted": outcome.sidecar_removed}


def resolve_library_folder(paths: StoragePathConfig, logical: str) -> str:
    """Resolve a logical folder name (VALID_TARGET_FOLDERS) to a storage key prefix.

    The rule lives in ``config.library_folders`` (shared with the catalog, PUB-131), so INI-era
    short segments and the orchestrator's full prefixes resolve the same way everywhere.
    """
    try:
        return resolve_folder(paths, logical)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


async def _move_in_storage(
    service: WebImageService, filename: str, target_folder: str, source_folder: str = "root"
) -> dict[str, Any]:
    """Move image + sidecar from the source folder to the target folder."""
    paths = service.config.storage_paths
    try:
        dest_folder = resolve_library_folder(paths, target_folder)
    except HTTPException as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid target_folder: {target_folder}"
        ) from exc
    src_folder = resolve_library_folder(paths, source_folder)

    src_key = f"{src_folder.strip('/')}/{filename}".lstrip("/")
    dst_key = f"{dest_folder.strip('/')}/{filename}".lstrip("/")

    # PUB-048 AC6: a self-move is a mistake in the request, not a conflict.
    if src_key == dst_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File is already in {target_folder}",
        )

    storage: ObjectStorageProtocol = service.storage  # type: ignore[assignment]
    # PUB-048 AC11: refuse an existing name before any copy or delete.
    # No overwrite escape hatch (deliberate): delete the destination first.
    exists = _conflict(
        f"File already exists in {target_folder}: {filename}. If an earlier move failed halfway, this copy is the "
        f"complete one: keep it and remove the one in {source_folder}. Otherwise delete it first to replace it.",
        "exists",
    )
    if await _object_exists_or_503(storage, dst_key, "move"):
        raise exists
    try:
        await storage.move_between_folders(src_folder, dest_folder, filename)
    except StorageConflictError as exc:
        if exc.reason == "exists":
            raise exists from None
        raise _conflict(
            f"Another photo or a caption file in {target_folder} already uses the name of {filename}.", "shared_name"
        ) from None
    finally:
        _invalidate_listing(service)
    hooks = _catalog_hooks(service)
    if hooks is not None:
        await hooks.moved(filename, source=source_folder, target=target_folder)
    return {"moved": filename, "destination": target_folder}


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get("/objects", response_model=LibraryListResponse)
async def list_objects(
    request: Request,
    prefix: str = "",
    cursor: str | None = None,
    limit: int = 50,
    q: str | None = None,
    sort: str = "name",
    order: str = "asc",
    offset: int = 0,
    anchor_key: str | None = None,
    service: WebImageService = Depends(get_request_service),
) -> LibraryListResponse:
    """List objects under instance prefix (paginated).

    When *anchor_key* is provided the server locates the filename within the
    sorted/filtered result set and returns the page containing it (overriding
    *offset*).  The computed offset is returned as ``anchor_offset`` so the
    client can sync its pagination state.
    """
    await require_auth(request)
    require_admin(request)
    _check_library_available(service)

    # Validate sort/order
    if sort not in _VALID_SORT_FIELDS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid sort field: {sort}")
    if order not in _VALID_ORDER_VALUES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid order: {order}")

    # Clamp limit
    limit = min(max(1, limit), 200)
    offset = max(0, offset)

    paths = service.config.storage_paths
    if prefix in ("archive", "keep", "remove"):
        storage_prefix = _library_list_prefix(paths, prefix)
    else:
        storage_prefix = _library_list_prefix(paths, "")

    # anchor_key forces the buffered path (needs full scan + sort to locate)
    use_buffered = (
        q is not None or sort != "name" or order != "asc" or offset > 0 or cursor is None or anchor_key is not None
    )
    use_legacy = not use_buffered and cursor is not None

    with _storage_faults_as_503("list"):
        if use_legacy:
            result = await _list_objects_from_storage(service, storage_prefix, cursor, limit)
            result["total_in_window"] = 0
            result["truncated"] = False
        else:
            scan_budget = _get_scan_budget(get_runtime_settings(request))
            result = await _list_objects_buffered(
                service, storage_prefix, q, sort, order, offset, limit, scan_budget, anchor_key=anchor_key
            )

    return LibraryListResponse(**result)


# Room for the multipart envelope (boundary lines, part headers) on top of the file cap.
_MULTIPART_OVERHEAD_BYTES = 16 * 1024
# #136: one part's headers may not exceed this (python-multipart does not bound them).
_MAX_PART_HEADER_BYTES = 8 * 1024
# #136: a whole upload must arrive within this many seconds (slow-body hold-open).
_UPLOAD_READ_TIMEOUT_SECONDS = 300.0


async def _read_single_file_part(request: Request, max_bytes: int) -> tuple[bytearray, str | None]:
    """Stream the multipart body and keep only the ``file`` part (#136).

    Chunks from ``request.stream()`` are fed to python-multipart's streaming
    parser as they arrive; only the file part's bytes are kept. Reading stops
    with 413 as soon as the file passes ``max_bytes`` or the raw body passes
    ``max_bytes`` plus the envelope allowance, so the rest of an oversized
    stream is never consumed and peak memory is the file plus one chunk.
    """
    from python_multipart.exceptions import MultipartParseError
    from python_multipart.multipart import MultipartParser, parse_options_header
    from starlette.requests import ClientDisconnect

    max_mb = max_bytes // (1024 * 1024)
    too_large = HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"File too large (> {max_bytes} bytes). Maximum: {max_mb} MB",
    )
    ctype, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if ctype.lower() != b"multipart/form-data" or not boundary:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Expected multipart/form-data")

    file_buf = bytearray()
    header_too_large = HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Multipart part headers too large")
    field, value = bytearray(), bytearray()
    state: dict[str, Any] = {
        "headers": {},
        "header_bytes": 0,
        "capture": False,
        "filename": None,
        "file_part_ended": False,
        "body_ended": False,
    }
    seen_file = False

    def _count_header(n: int) -> None:
        state["header_bytes"] += n
        if state["header_bytes"] > _MAX_PART_HEADER_BYTES:
            raise header_too_large

    def on_part_begin() -> None:
        state["headers"] = {}
        state["header_bytes"] = 0
        state["capture"] = False

    def on_header_field(data: bytes, start: int, end: int) -> None:
        _count_header(end - start)
        field.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        _count_header(end - start)
        value.extend(data[start:end])

    def on_header_end() -> None:
        state["headers"][bytes(field).lower()] = bytes(value)
        field.clear()
        value.clear()

    def on_headers_finished() -> None:
        nonlocal seen_file
        _disp, disp_params = parse_options_header(state["headers"].get(b"content-disposition", b""))
        if disp_params.get(b"name") == b"file" and not seen_file:
            seen_file = True
            state["capture"] = True
            raw_name = disp_params.get(b"filename")
            state["filename"] = raw_name.decode("utf-8", "replace") if raw_name is not None else None

    def on_part_data(data: bytes, start: int, end: int) -> None:
        if state["capture"]:
            file_buf.extend(data[start:end])
            if len(file_buf) > max_bytes:
                raise too_large

    def on_part_end() -> None:
        state["capture"] = False
        if seen_file and state["file_part_ended"] is False:
            state["file_part_ended"] = True

    def on_end() -> None:
        state["body_ended"] = True

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
            "on_end": on_end,
        },
    )
    body_limit = max_bytes + _MULTIPART_OVERHEAD_BYTES
    received = 0
    try:
        async with asyncio.timeout(_UPLOAD_READ_TIMEOUT_SECONDS):
            async for chunk in request.stream():
                received += len(chunk)
                if received > body_limit:
                    raise too_large
                parser.write(chunk)
                # Everything that is not file data (part headers, other fields,
                # whitespace, junk parts) shares the envelope allowance. The
                # allowance is relative to the current chunk, so a single huge
                # ASGI chunk is bounded by the body limit above rather than by
                # this check; junk is counted, never buffered, so the cost is
                # parsing CPU, not memory.
                if received - len(file_buf) > _MULTIPART_OVERHEAD_BYTES + len(chunk):
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Multipart envelope too large")
        parser.finalize()
    except TimeoutError:
        raise HTTPException(status_code=status.HTTP_408_REQUEST_TIMEOUT, detail="Upload took too long") from None
    except MultipartParseError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Malformed multipart body") from None
    except ClientDisconnect:
        # The client went away mid-upload (e.g. cancelled): nothing to store, no 500.
        log_json(logger, logging.INFO, "library_upload_client_disconnect", received=received)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Upload interrupted") from None
    if not seen_file:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing 'file' part")
    if not state["file_part_ended"] or not state["body_ended"]:
        # python-multipart's finalize() is a documented no-op, so a body that
        # stops mid-part — a client that died, or one that lies about
        # Content-Length — otherwise parses as a complete upload and stores a
        # truncated object. JPEG verify() does not decode, so Pillow passes it.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Incomplete multipart body")
    return file_buf, state["filename"]


# Dropping the UploadFile parameter is what keeps FastAPI from parsing the body
# (#136) — but it also dropped this endpoint's requestBody from the schema, so
# /docs showed no file field and generated clients lost the multipart body.
# Declared by hand instead.
_UPLOAD_REQUEST_BODY = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {"file": {"type": "string", "format": "binary"}},
                    "required": ["file"],
                }
            }
        },
    }
}


@router.post("/upload", response_model=LibraryUploadResponse, openapi_extra=_UPLOAD_REQUEST_BODY)
async def upload_file(
    request: Request,
    overwrite: bool = False,
    service: WebImageService = Depends(get_request_service),
) -> LibraryUploadResponse:
    """Upload image to managed storage.

    #136: the route takes no ``UploadFile`` — FastAPI would otherwise parse (and
    spool) the whole multipart body before any of the checks below ran. Auth,
    admin, rate limit and the declared Content-Length are all checked before the
    first body byte is read.
    """
    await require_auth(request)
    require_admin(request)
    _check_library_available(service)

    # #90 (SEC-6): rate limit BEFORE reading any body bytes.
    _check_rate_limit(request)

    max_bytes = _get_max_upload_bytes(get_runtime_settings(request))
    max_mb = max_bytes // (1024 * 1024)

    # Reject on the declared Content-Length before touching the body.
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > max_bytes + _MULTIPART_OVERHEAD_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"File too large (Content-Length {declared}). Maximum: {max_mb} MB",
                )
        except ValueError:
            pass

    data, raw_filename = await _read_single_file_part(request, max_bytes)

    # Validate content via magic bytes (do NOT trust client-supplied
    # Content-Type). Pillow parsing is CPU-bound — off the event loop (#90).
    # The bytearray is passed as-is: no second copy of the upload (#136).
    #
    # Do NOT append to `data` past this point. Both calls below take a
    # memoryview over this bytearray (utils/memory_io.reader_over), and a
    # bytearray cannot be resized while an exported buffer is live — an
    # `extend()` here raises BufferError at runtime, not at import.
    # Sanitize filename first: the destination key's suffix decides whether the
    # request can succeed at all (PUB-048 AC8), so reject before the Pillow
    # decode rather than after it.
    filename = _sanitize_filename(raw_filename or "upload.jpg")
    if not filename.lower().endswith(WebImageService._IMAGE_SUFFIXES):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file extension: {filename}. Allowed: " + ", ".join(WebImageService._IMAGE_SUFFIXES),
        )

    content_type = await asyncio.to_thread(_verify_image_bytes, data)

    async with _exclusive(service, filename, "upload"):
        result = await _upload_to_storage(service, filename, data, content_type, overwrite=overwrite)
    log_json(logger, logging.INFO, "library_upload", filename=filename, size=len(data))
    request_catalog_sync(request, service)
    return LibraryUploadResponse(**result)


@router.delete("/objects/{filename}", response_model=LibraryDeleteResponse)
async def delete_object(
    filename: str,
    request: Request,
    service: WebImageService = Depends(get_request_service),
) -> LibraryDeleteResponse:
    """Delete object + sidecar from managed storage."""
    await require_auth(request)
    require_admin(request)
    _check_library_available(service)
    _check_delete_enabled(service)
    _check_delete_rate_limit(request)

    safe_name = _sanitize_filename(filename)
    try:
        async with _exclusive(service, safe_name, "delete"):
            result = await _delete_from_storage(service, safe_name)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {filename}") from exc

    log_json(logger, logging.INFO, "library_delete", filename=filename)
    return LibraryDeleteResponse(**result)


@router.post("/objects/{filename}/move", response_model=LibraryMoveResponse)
@check_before_body(auth_then_admin)
async def move_object(
    filename: str,
    body: LibraryMoveRequest,
    request: Request,
    service: WebImageService = Depends(get_request_service),
) -> LibraryMoveResponse:
    """Move image + sidecar to target folder."""
    await require_auth(request)
    require_admin(request)
    _check_library_available(service)

    if body.target_folder not in VALID_TARGET_FOLDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid target_folder: {body.target_folder}. Must be one of: {', '.join(VALID_TARGET_FOLDERS)}",
        )
    if body.source_folder not in VALID_TARGET_FOLDERS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid source_folder: {body.source_folder}. Must be one of: {', '.join(VALID_TARGET_FOLDERS)}",
        )

    # #144: the raw path parameter used to be interpolated straight into the
    # source and destination keys. Sanitize it, and require it to be in the
    # listing — a move writes a new key as well as removing one, so a name that
    # sanitizes cleanly but does not exist would create an empty destination.
    # Note this is STRICTER than delete, which sanitizes without a listing
    # check; see #128 for whether delete should match.
    safe_name = _sanitize_filename(filename)
    async with _exclusive(service, safe_name, "move"):
        try:
            if body.source_folder == "root":
                await service.ensure_known_image(safe_name)
            else:
                # PUB-048 AC7: ensure_known_image only ever reads the root listing.
                # ensure_known_object applies the same suffix gate and heads the key
                # in the resolved source folder.
                source_prefix = resolve_library_folder(service.config.storage_paths, body.source_folder)
                await service.ensure_known_object(source_prefix, safe_name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {safe_name}") from exc

        result = await _move_in_storage(service, safe_name, body.target_folder, body.source_folder)
    log_json(
        logger,
        logging.INFO,
        "library_move",
        filename=safe_name,
        destination=body.target_folder,
        source=body.source_folder,
    )
    return LibraryMoveResponse(**result)
