"""ManagedStorage — S3-compatible storage adapter implementing StorageProtocol.

Targets Cloudflare R2 but works with any S3-compatible backend (AWS S3, MinIO).
Every S3 call runs in a thread through ``_call``/``_run``; the two existence checks
(``head_object``, ``object_exists``) keep their own error contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import io
import itertools
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from weakref import WeakKeyDictionary, WeakValueDictionary

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, HTTPClientError, IncompleteReadError
from botocore.exceptions import ConnectionError as BotoConnectionError
from PIL import ExifTags, Image, ImageOps
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from publisher_v2.config.runtime_settings import RuntimeSettings, load_runtime_settings
from publisher_v2.config.schema import ManagedStorageConfig
from publisher_v2.core.exceptions import StorageConflictError, StorageError, StorageNotFoundError
from publisher_v2.services.storage_protocol import DeleteOutcome, FileMetadata, ThumbnailFormat, ThumbnailSize
from publisher_v2.utils.logging import log_json, safe_error_code
from publisher_v2.utils.memory_io import reader_over

logger = logging.getLogger("publisher_v2.services.managed_storage")

# Beyond this many keys the generation counter is pruned of entries that no
# longer guard a cached thumbnail (#140).
_THUMB_GENERATION_MAX_KEYS = 4096
# Same for the single-flight lock map.
_THUMB_LOCK_MAX_KEYS = 4096
# PUB-091 #345 / PUB-093: the boto connection pool is never smaller than the configured
# web thread pool (WEB_IO_THREADS), which runs that many boto calls at once. A smaller
# urllib3 pool (boto's default is 10) discards and reopens connections under load
# ("Connection pool is full"). 32 is the floor.
_BOTO_MAX_POOL_CONNECTIONS = 32
# PUB-091 #345: one render gate per event loop, shared by every ManagedStorage
# instance (every tenant), so the cap bounds the process, not each tenant.
_RENDER_GATE: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
# PUB-107: (endpoint, bucket, folder) -> lock, shared by every ManagedStorage instance, so two moves
# never choose the same destination name. An entry lives as long as a move holds or awaits its lock.
_FOLDER_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, WeakValueDictionary[tuple[str, str, str], asyncio.Lock]] = (
    WeakKeyDictionary()
)
# PUB-092: the ETag the calling task's last download_image GET returned: the store key must
# name the bytes just downloaded. Set in the task, never inside the thread, whose context is a copy.
_DOWNLOAD_ETAG: contextvars.ContextVar[str | None] = contextvars.ContextVar("pv2_download_etag", default=None)

# Map protocol ThumbnailSize values to (width, height) for Pillow resize
_SIZE_MAP: dict[str, tuple[int, int]] = {
    "w256h256": (256, 256),
    "w480h320": (480, 320),
    "w640h480": (640, 480),
    "w960h640": (960, 640),
    "w1024h768": (1024, 768),
}

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")

# PUB-092: an S3 ETag without quotes (multipart included). Only such a value names a
# stored thumbnail, so nothing else can shape a store key.
_FINGERPRINT_RE = re.compile(r"[0-9a-fA-F]{32}(-[0-9]+)?")
# PUB-092: rendered thumbnails persist under <image_folder>/_thumbs/<size>/<etag>.<render version>.jpg.
_THUMB_STORE_DIR = "_thumbs"
# Bumped when thumbnail rendering changes, so earlier renders are neither read from the
# store nor served from browser cache (the ``?v=`` URL carries it too).
THUMBNAIL_RENDER_VERSION = "r2"


@dataclass(frozen=True, slots=True)
class _StoredRead:
    """One store GET (PUB-093): the body, or None on a miss, and the attempt's timings in seconds."""

    data: bytes | None
    thread_wait_s: float
    store_get_s: float


def is_fingerprint(value: str | None) -> bool:
    """True when ``value`` is a valid fingerprint (PUB-092 Definitions)."""
    return isinstance(value, str) and _FINGERPRINT_RE.fullmatch(value) is not None


def _is_missing_key_error(exc: ClientError) -> bool:
    """True for the 404 answers that only mean "no such object"."""
    code = str((exc.response or {}).get("Error", {}).get("Code", ""))
    return code in ("NoSuchKey", "404", "NotFound")


def _stem(filename: str) -> str:
    return os.path.splitext(filename)[0]


def _shares_stem(filename: str, names: Mapping[str, str]) -> bool:
    """True when an image other than ``filename`` has its stem, and so uses the same sidecar."""
    sidecar = f"{_stem(filename)}.txt"
    return any(_stem(name) == _stem(filename) and name not in (filename, sidecar) for name in names)


def _stored_name(filename: str, source: Mapping[str, str], taken: Mapping[str, str]) -> str:
    """The name a moved image gets, from the ``{name: etag}`` listings of both folders (PUB-107).

    First a name that already holds this image (a repeated move): same ETag, no other caption, and no
    other image that would gain this one's caption.
    Otherwise the original name, or the smallest free ``<stem>-<k><ext>`` with ``k >= 2``.
    """
    stem, ext = os.path.splitext(filename)
    etag, caption = source.get(filename), source.get(f"{stem}.txt")
    numbered = re.compile(rf"{re.escape(stem)}-([1-9][0-9]*){re.escape(ext)}")
    suffixes = sorted(int(match[1]) for name in taken if (match := numbered.fullmatch(name)))
    for name in [filename, *(f"{stem}-{k}{ext}" for k in suffixes if k >= 2)]:
        stored_caption = taken.get(f"{_stem(name)}.txt")
        fits = stored_caption == caption or (stored_caption is None and not _shares_stem(name, taken))
        if etag and taken.get(name) == etag and (caption is None or fits):
            return name

    taken_stems = {_stem(name) for name in taken}
    if stem not in taken_stems:
        return filename
    return next(f"{stem}-{k}{ext}" for k in itertools.count(2) if f"{stem}-{k}" not in taken_stems)


def _is_transient_s3_error(exc: BaseException) -> bool:
    """True for faults worth another attempt: 5xx, throttling (429) and transport errors.

    ``_call`` raises ``StorageError``, so the botocore error is its ``__cause__`` (#183).
    """
    if isinstance(exc, StorageError):
        cause = exc.__cause__
        if cause is None or cause is exc:
            return False
        return _is_transient_s3_error(cause)
    # HTTPClientError covers read timeouts and dropped connections, which are no BotoConnectionError.
    if isinstance(exc, BotoConnectionError | HTTPClientError | IncompleteReadError):
        return True
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        if status >= 500 or status == 429 or code in ("SlowDown", "ServiceUnavailable", "InternalError"):
            return True
    return False


_EXPONENTIAL_WAIT = wait_exponential(multiplier=1, min=1, max=8)


def _managed_wait(retry_state) -> float:  # type: ignore[no-untyped-def]
    """Backoff between managed-storage attempts: exponential 1s then 2s (#183)."""
    return float(_EXPONENTIAL_WAIT(retry_state))


# #93: tenacity is the single retry layer; __init__ turns boto's own off. The wait is called
# through a module-level name so tests can monkeypatch it to 0.0.
_managed_retry = retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=lambda retry_state: _managed_wait(retry_state),
    retry=retry_if_exception(_is_transient_s3_error),
)


async def _call[T](fn: Callable[[], T], what: str) -> T:
    """Run ``fn`` in a thread, once; an S3 or transport error becomes ``StorageError("<what>: ...")``.

    "No such object" becomes its subclass ``StorageNotFoundError``.
    """
    try:
        return await asyncio.to_thread(fn)
    except (ClientError, BotoCoreError) as exc:
        missing = isinstance(exc, ClientError) and _is_missing_key_error(exc)
        raise (StorageNotFoundError if missing else StorageError)(f"{what}: {exc}") from exc


@_managed_retry
async def _run[T](fn: Callable[[], T], what: str) -> T:
    """``_call`` with retries. ``fn`` makes one S3 call and counts it, so each attempt is metered."""
    return await _call(fn, what)


# #140: (endpoint, bucket, key, size) → (thumbnail bytes, stored_at, etag)
_ThumbKey = tuple[str, str, str, str]
_ThumbEntry = tuple[bytes, float, str]


class ManagedStorage:
    """S3-compatible storage backend implementing StorageProtocol."""

    def __init__(self, config: ManagedStorageConfig, settings: RuntimeSettings | None = None) -> None:
        """Build the boto3 S3 client and the per-instance thumbnail cache.

        Args:
            config: Endpoint, bucket, region and access keys for the S3-compatible backend.
            settings: Runtime tunables for the thumbnail cache. Read once here rather than
                per request (#143); defaults to :func:`load_runtime_settings`.

        The thumbnail cache, generation counters, single-flight locks and the R2 operation
        counter are per instance on purpose (#86): a module-global cache let tenants sharing
        a key path see each other's thumbnails.
        """
        self.config = config
        # #143: thumbnail cache tunables are read once here, not per request.
        self._settings = settings if settings is not None else load_runtime_settings()
        boto_config = BotoConfig(
            connect_timeout=30,
            read_timeout=60,
            # #93: tenacity is the single retry layer. Not "max_attempts": that counts
            # resends, so 1 would still send each request twice.
            retries={"total_max_attempts": 1, "mode": "standard"},
            max_pool_connections=max(_BOTO_MAX_POOL_CONNECTIONS, self._settings.io_threads),
        )
        self.client: Any = boto3.client(
            "s3",
            aws_access_key_id=config.access_key_id,
            aws_secret_access_key=config.secret_access_key,
            endpoint_url=config.endpoint_url,
            region_name=config.region,
            config=boto_config,
        )
        self._bucket = config.bucket
        # PUB-045: R2 storage operation counter (drained by StorageOpsMeter)
        self._ops_count: int = 0
        self._ops_lock = threading.Lock()
        # #86: per-instance thumbnail cache with a TTL and a byte budget — a
        # module-global cache let tenants with the same key path see each other's
        # thumbnails and served stale entries after re-uploads.
        # #140: keyed by (endpoint, bucket, key, size) — NOT by ETag, so a cache
        # hit needs no head_object. The ETag rides along in the entry and is only
        # re-checked once the entry is older than the TTL.
        self._thumb_cache: OrderedDict[_ThumbKey, _ThumbEntry] = OrderedDict()
        # #140: bumped on every write to a key; a thumbnail read that started
        # before the bump is dropped instead of cached.
        self._thumb_generation: OrderedDict[str, int] = OrderedDict()
        # Per-key single-flight locks, with the loop each was created on.
        self._thumb_locks: OrderedDict[_ThumbKey, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = OrderedDict()
        self._thumb_cache_bytes = 0

    def _count_ops(self, n: int = 1) -> None:
        """Increment the R2 operation counter (thread-safe). PUB-045."""
        with self._ops_lock:
            self._ops_count += n

    def drain_ops_count(self) -> int:
        """Atomically read and reset the operation counter. PUB-045."""
        with self._ops_lock:
            count = self._ops_count
            self._ops_count = 0
            return count

    def _key(self, folder: str, filename: str) -> str:
        """Build an S3 object key from folder + filename."""
        return f"{folder.strip('/')}/{filename}".lstrip("/")

    def _sidecar_key(self, folder: str, filename: str) -> str:
        """Build the .txt sidecar key for an image."""
        return self._key(folder, f"{_stem(filename)}.txt")

    @staticmethod
    def _move_destination_prefix(folder: str, target_subfolder: str) -> str:
        """Resolve destination key prefix for curation moves.

        ``target_subfolder`` is either a single segment (``keep``) or an absolute
        key prefix under the bucket (``tenant/root/keep`` from orchestrator).
        """
        fn = folder.strip("/")
        ts = target_subfolder.strip("/")
        if not ts:
            return fn
        if ts.startswith(fn + "/") or ts == fn:
            return ts
        return f"{fn}/{ts}"

    async def _list_names(self, prefix: str, suffixes: tuple[str, ...], what: str) -> list[tuple[str, str]]:
        """``(filename, etag)`` of the objects at ``prefix``, not below it; a fault restarts the listing."""

        def _list() -> list[tuple[str, str]]:
            out: list[tuple[str, str]] = []
            paginator = self.client.get_paginator("list_objects_v2")
            try:
                # #184: Delimiter elides nested keys (archive/) server-side, so only
                # immediate children are paged and billed.
                for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix, Delimiter="/"):
                    self._count_ops()  # PUB-045: count each page as one R2 request
                    for obj in page.get("Contents", []):
                        fname = obj["Key"].rsplit("/", 1)[-1]
                        if fname.lower().endswith(suffixes):
                            out.append((fname, (obj.get("ETag") or "").strip('"')))
            except (ClientError, BotoCoreError):
                self._count_ops()  # the page request that failed
                raise
            return out

        return await _run(_list, what)

    async def _list_images(self, folder: str, what: str) -> list[tuple[str, str]]:
        return await self._list_names(f"{folder.strip('/')}/", _IMAGE_EXTENSIONS, what)

    async def _list_stem(self, folder: str, filename: str, what: str) -> dict[str, str]:
        """``{name: etag}`` of the images and sidecars whose name starts with the stem of ``filename``."""
        prefix = self._key(folder, _stem(filename))
        names = await self._list_names(prefix, (*_IMAGE_EXTENSIONS, ".txt"), what)
        # Unlike an image suffix, ".txt" has one spelling: "a.TXT" is no sidecar.
        return {name: etag for name, etag in names if name.endswith(".txt") or not name.lower().endswith(".txt")}

    async def list_images(self, folder: str) -> list[str]:
        """Return the image filenames directly under ``folder`` (no recursion).

        Only .jpg/.jpeg/.png are returned. Each listing page counts as one billable
        R2 request.

        Raises:
            StorageError: The listing failed after retries.
        """
        return [name for name, _etag in await self._list_images(folder, "Failed to list images")]

    async def list_images_with_hashes(self, folder: str) -> list[tuple[str, str]]:
        """Return ``(filename, etag)`` for the images directly under ``folder``.

        The ETag comes from the listing itself, so this costs no more than
        :meth:`list_images`.

        Raises:
            StorageError: The listing failed after retries.
        """
        return await self._list_images(folder, "Failed to list images with hashes")

    async def download_image(self, folder: str, filename: str) -> bytes:
        """Download an image and return its bytes, verifying the advertised length.

        The response ETag is left in ``_DOWNLOAD_ETAG`` for the calling task, so a
        thumbnail render can label its result at no extra request.

        Raises:
            StorageError: The download failed after retries, or the body was shorter than ContentLength.
        """

        def _download() -> tuple[bytes, str]:
            self._count_ops()
            resp = self.client.get_object(Bucket=self._bucket, Key=self._key(folder, filename))
            expected_length = resp.get("ContentLength")
            body = cast(bytes, resp["Body"].read())
            if expected_length is not None and len(body) != expected_length:
                raise StorageError(
                    f"Incomplete download for {filename}: expected {expected_length} bytes, got {len(body)}"
                )
            return body, (resp.get("ETag") or "").strip('"')

        body, etag = await _run(_download, f"Failed to download {filename}")
        _DOWNLOAD_ETAG.set(etag)
        return body

    async def get_temporary_link(self, folder: str, filename: str) -> str:
        """Return a presigned GET URL for the object, valid for one hour.

        Presigning is local to the client, so this issues no request and is not metered.

        Raises:
            StorageError: The URL could not be generated.
        """

        def _link() -> str:
            params = {"Bucket": self._bucket, "Key": self._key(folder, filename)}
            return cast(str, self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=3600))

        return await _run(_link, f"Failed to get temporary link for {filename}")

    async def get_file_metadata(self, folder: str, filename: str) -> FileMetadata:
        """Return normalized file identity/version metadata (#96)."""

        def _meta() -> FileMetadata:
            key = self._key(folder, filename)
            self._count_ops()  # PUB-045: count head_object
            resp = self.client.head_object(Bucket=self._bucket, Key=key)
            etag = (resp.get("ETag") or "").strip('"') or None
            modified = str(resp.get("LastModified") or "") or None
            size = resp.get("ContentLength")
            return FileMetadata(file_id=key, revision=etag, modified_at=modified, size=size)

        return await _run(_meta, f"Failed to get metadata for {filename}")

    async def write_sidecar_text(self, folder: str, filename: str, text: str, *, if_absent: bool = False) -> None:
        """Write the UTF-8 caption sidecar next to ``filename``, overwriting any existing one.

        ``if_absent`` (PUB-131) sends ``IfNoneMatch="*"``: an existing sidecar makes the PUT fail
        with 412 PreconditionFailed (raised as ``StorageError``) instead of being overwritten.

        Raises:
            StorageError: The upload failed after retries.
        """

        def _upload() -> None:
            self._count_ops()  # PUB-045: count put_object
            extra: dict[str, str] = {"IfNoneMatch": "*"} if if_absent else {}
            self.client.put_object(
                Bucket=self._bucket,
                Key=self._sidecar_key(folder, filename),
                Body=text.encode("utf-8"),
                ContentType="text/plain; charset=utf-8",
                **extra,
            )

        await _run(_upload, f"Failed to upload sidecar for {filename}")

    async def download_sidecar_if_exists(self, folder: str, filename: str) -> bytes | None:
        """Return the sidecar bytes for ``filename``, or None when there is no sidecar.

        The request is metered even when it 404s, because R2 bills it.

        Raises:
            StorageError: The download failed for any reason other than absence.
        """

        def _download() -> bytes | None:
            self._count_ops()  # PUB-045: count request even on 404 (R2 bills it)
            try:
                resp = self.client.get_object(Bucket=self._bucket, Key=self._sidecar_key(folder, filename))
            except ClientError as exc:
                if _is_missing_key_error(exc):
                    return None
                raise
            return cast(bytes, resp["Body"].read())

        return await _run(_download, f"Failed to download sidecar for {filename}")

    async def _delete_key(self, key: str, what: str) -> None:
        def _delete() -> None:
            self._count_ops()
            self.client.delete_object(Bucket=self._bucket, Key=key)

        await _run(_delete, what)

    async def _copy_key(self, src_key: str, dst_key: str, what: str) -> None:
        def _copy() -> None:
            self._count_ops()  # PUB-045: R2 bills a copy even when the source is missing
            self.client.copy_object(
                Bucket=self._bucket, Key=dst_key, CopySource={"Bucket": self._bucket, "Key": src_key}
            )

        await _run(_copy, what)

    async def _copy_pairs(self, pairs: list[tuple[str, str]], what: str, undo: bool) -> list[str]:
        """Copy (source, destination) pairs, the image first; return the sources that were copied.

        Only a not-found answer for a sidecar is tolerated. ``undo`` removes the copies again on
        failure, also one whose answer was lost: the caller knows the destinations did not exist.
        """
        copied: list[str] = []
        attempted: list[str] = []
        try:
            for src_key, dst_key in pairs:
                attempted.append(dst_key)
                try:
                    await self._copy_key(src_key, dst_key, what)
                except StorageError as exc:
                    if src_key == pairs[0][0] or not isinstance(exc, StorageNotFoundError):
                        raise
                else:
                    copied.append(src_key)
        except StorageError:
            for dst_key in attempted if undo else ():
                try:
                    await self._delete_key(dst_key, what)
                except StorageError as exc:
                    error = type(exc.__cause__ or exc).__name__
                    log_json(logger, logging.WARNING, "library_move_cleanup_failed", error=error)
            raise
        return copied

    async def _move_keys(
        self, pairs: list[tuple[str, str]], what: str, *, keep_sidecar: bool = False, undo: bool = False
    ) -> None:
        """Move (source, destination) pairs, the image first and its sidecar, if any, second.

        Everything is copied before anything is deleted, and the image is deleted last, so a
        failed copy leaves the source complete. ``keep_sidecar`` leaves the source sidecar in place.
        The image's thumbnails are invalidated even on failure: a partly applied move would
        otherwise leave a stale one on the destination (#140).
        """
        image = pairs[0]
        try:
            copied = await self._copy_pairs(pairs, what, undo)
            for src_key in reversed(copied[:1] if keep_sidecar else copied):
                await self._delete_key(src_key, what)
        finally:
            self.invalidate_thumbnail(*image)

    def _folder_lock(self, folder: str) -> asyncio.Lock:
        """The lock for choosing names in and copying to ``folder`` (PUB-107), scoped to the running loop."""
        locks = _FOLDER_LOCKS.setdefault(asyncio.get_running_loop(), WeakValueDictionary())
        return locks.setdefault((self.config.endpoint_url, self._bucket, folder.strip("/")), asyncio.Lock())

    async def _move_image(
        self,
        src: str,
        dst: str,
        filename: str,
        stored: str,
        source: Mapping[str, str],
        what: str,
        *,
        undo: bool = False,
    ) -> None:
        """Move ``filename`` and its sidecar, if ``source`` (the listing of ``src``) has one, to ``stored``."""
        pairs = [(self._key(src, filename), self._key(dst, stored))]
        if f"{_stem(filename)}.txt" in source:
            pairs.append((self._sidecar_key(src, filename), self._sidecar_key(dst, stored)))
        await self._move_keys(pairs, what, keep_sidecar=_shares_stem(filename, source), undo=undo)

    async def _move_to_free_name(self, src: str, dst: str, filename: str, what: str) -> str:
        """Move an image and its sidecar to a name that is free in ``dst``; return that name."""
        if src.strip("/") == dst.strip("/"):
            raise StorageError(f"{what}: the destination is the source folder")
        async with self._folder_lock(dst):
            source = await self._list_stem(src, filename, what)
            stored = _stored_name(filename, source, await self._list_stem(dst, filename, what))
            await self._move_image(src, dst, filename, stored, source, what)
        return stored

    async def archive_image(self, folder: str, filename: str, archive_folder: str) -> str:
        """Move an image and its sidecar into ``archive_folder``; return the name it is stored under.

        A taken name gets a suffix. A missing sidecar is not an error.

        Raises:
            StorageError: A listing, copy or delete failed after retries (the call can be repeated),
                or ``archive_folder`` is ``folder``.
        """
        return await self._move_to_free_name(folder, archive_folder, filename, f"Failed to archive {filename}")

    async def move_image_with_sidecars(self, folder: str, filename: str, target_subfolder: str) -> str:
        """Move an image and its sidecar into ``target_subfolder`` relative to ``folder``; return the stored name.

        A taken name gets a suffix. A missing sidecar is not an error.

        Raises:
            StorageError: A listing, copy or delete failed after retries (the call can be repeated),
                or the target is ``folder`` itself.
        """
        dest_prefix = self._move_destination_prefix(folder, target_subfolder)
        what = f"Failed to move {filename} to {target_subfolder}"
        return await self._move_to_free_name(folder, dest_prefix, filename, what)

    async def move_between_folders(self, src_folder: str, dst_folder: str, filename: str) -> None:
        """Move an image and its sidecar between two full folder prefixes, never under another name.

        Both folders are locked: the source may itself be a curation folder, where a late retry of
        our delete would hit an image that was just stored under the freed name.

        Raises:
            StorageConflictError: The destination has the name, its stem or its sidecar. Nothing was written.
            StorageError: A listing, copy or delete failed after retries. The copies are removed
                again unless a source delete was attempted.
        """
        what = f"Failed to move {filename}"
        # Sorted, so that two opposite moves cannot wait for each other.
        first, second = sorted((src_folder.strip("/"), dst_folder.strip("/")))
        if first == second:
            raise StorageError(f"{what}: the destination is the source folder")
        async with self._folder_lock(first), self._folder_lock(second):
            source = await self._list_stem(src_folder, filename, what)
            taken = await self._list_stem(dst_folder, filename, what)
            if filename in taken:
                raise StorageConflictError(f"{what}: the name exists", reason="exists")
            if _stem(filename) in map(_stem, taken):
                raise StorageConflictError(f"{what}: the name is shared", reason="shared_name")
            await self._move_image(src_folder, dst_folder, filename, filename, source, what, undo=True)

    async def names_with_stem(self, folder: str, filename: str) -> list[str]:
        """Names directly in ``folder`` with the stem of ``filename``: images and the sidecar, freshly listed.

        Raises:
            StorageError: The listing failed after retries.
        """
        names = await self._list_stem(folder, filename, f"Failed to list the names like {filename}")
        return [name for name in names if _stem(name) == _stem(filename)]

    async def delete_file_with_sidecar(self, folder: str, filename: str) -> DeleteOutcome:
        """Delete an image's sidecar, unless another image shares it, and then the image.

        One listing decides; an absent image deletes nothing. The cached thumbnail is
        invalidated even if the delete fails.

        Raises:
            StorageError: The listing or a delete failed after retries; the image is deleted last.
        """
        key = self._key(folder, filename)
        what = f"Failed to delete {filename}"
        try:
            names = await self._list_stem(folder, filename, what)
            if filename not in names:
                return DeleteOutcome(found=False, sidecar_removed=False)
            remove_sidecar = f"{_stem(filename)}.txt" in names and not _shares_stem(filename, names)
            if remove_sidecar:
                try:
                    await self._delete_key(self._sidecar_key(folder, filename), what)
                except StorageError as exc:
                    if not isinstance(exc, StorageNotFoundError):
                        raise
            await self._delete_key(key, what)
            return DeleteOutcome(found=True, sidecar_removed=remove_sidecar)
        finally:
            self.invalidate_thumbnail(key)

    async def ensure_folder_exists(self, folder_path: str) -> None:
        """No-op — S3 has no real folders."""
        return

    # ------------------------------------------------------------------
    # Object-level operations (#96): the admin library router calls ONLY
    # these — no more reaching into ._bucket/.client from the web layer.
    # PUB-045 metering stays inside each method.
    # ------------------------------------------------------------------

    async def list_objects(self, prefix: str, cursor: str | None = None, limit: int = 1000) -> dict[str, Any]:
        """One listing page (Delimiter='/'): immediate children only."""

        def _list() -> dict[str, Any]:
            kwargs: dict[str, Any] = {
                "Bucket": self._bucket,
                "Prefix": prefix,
                "Delimiter": "/",
                "MaxKeys": min(1000, max(1, limit)),
            }
            if cursor:
                kwargs["ContinuationToken"] = cursor
            self._count_ops()  # PUB-045: each list page is a billable request
            resp = self.client.list_objects_v2(**kwargs)
            items = [
                {
                    "key": obj["Key"],
                    "size": obj.get("Size", 0),
                    "last_modified": obj.get("LastModified"),
                    # PUB-092 AC1: the fingerprint rides along at no extra request.
                    "etag": (obj.get("ETag") or "").strip('"'),
                }
                for obj in resp.get("Contents", [])
            ]
            return {
                "items": items,
                "cursor": resp.get("NextContinuationToken") if resp.get("IsTruncated") else None,
                "is_truncated": bool(resp.get("IsTruncated")),
            }

        return await _run(_list, f"Failed to list objects under {prefix}")

    async def put_object(self, key: str, data: bytes | bytearray | memoryview, content_type: str) -> None:
        """Upload raw bytes to an absolute ``key``, invalidating any cached thumbnail for it.

        A bytearray/memoryview body is wrapped in a zero-copy seekable reader rather than
        copied by botocore (#136).

        Raises:
            StorageError: The upload failed after retries.
        """

        def _put() -> None:
            self._count_ops()
            # #136: botocore copies a bytearray Body (io.BytesIO for checksums);
            # hand it a zero-copy file instead, a new one per attempt because it is
            # closed below. Seekable: botocore reads it for the checksum, then rewinds.
            if isinstance(data, bytes):
                self.client.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)
                return
            reader = reader_over(data)
            try:
                self.client.put_object(Bucket=self._bucket, Key=key, Body=reader, ContentType=content_type)
            finally:
                # Release the memoryview rather than leaving the caller's buffer
                # un-resizable until the reader is collected.
                reader.close()

        try:
            await _run(_put, f"Failed to put object {key}")
        finally:
            self.invalidate_thumbnail(key)

    async def head_object(self, key: str) -> dict[str, Any] | None:
        """Return ``size``/``etag``/``last_modified`` for ``key``, or None if it is absent.

        Never raises: any ClientError yields None. A non-404 code (403, throttling) is
        logged as a warning first, because presence is the migration tool's only resume
        gate and a silent "missing" would re-copy the whole library (#142).
        """

        def _head() -> dict[str, Any] | None:
            self._count_ops()
            try:
                resp = self.client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                # #142: presence is now the migration tool's only resume gate, so a
                # 403 or a throttle read as "missing" would silently re-copy the
                # whole library. Absence is expected and stays quiet; anything else
                # is a fault worth a line.
                code = str((exc.response or {}).get("Error", {}).get("Code", ""))
                if code not in ("404", "NoSuchKey", "NotFound"):
                    log_json(
                        logger,
                        logging.WARNING,
                        "head_object_failed",
                        code=safe_error_code(code) or "unknown",
                        key_length=len(key),
                    )
                return None
            return {
                "size": resp.get("ContentLength"),
                "etag": (resp.get("ETag") or "").strip('"') or None,
                "last_modified": resp.get("LastModified"),
            }

        return await asyncio.to_thread(_head)

    async def object_exists(self, key: str) -> bool:
        """True when ``key`` exists, False when the store says it does not (PUB-063). One counted head_object.

        Unlike ``head_object``, only a 404 means "absent": any other answer (403, throttling) and any
        transport fault raises, so a write guard never mistakes a fault for absence. One request, never
        retried: the operator retries.

        Raises:
            StorageError: The store did not say whether the object exists. The text names only the
                class of the cause, never the key or the S3 message.
        """

        def _head() -> bool:
            self._count_ops()
            try:
                self.client.head_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                if _is_missing_key_error(exc):
                    return False
                raise
            return True

        try:
            return await asyncio.to_thread(_head)
        except (ClientError, BotoCoreError) as exc:
            raise StorageError(f"Failed to check whether the object exists: {type(exc).__name__}") from exc

    async def sidecar_exists(self, folder: str, filename: str) -> bool:
        """True when the ``.txt`` sidecar for ``filename`` in ``folder`` exists (PUB-131). One head_object.

        Follows ``object_exists``: only a 404 means "absent", so a caller that writes only where no
        sidecar exists never mistakes a fault for absence.

        Raises:
            StorageError: The store did not say whether the sidecar exists.
        """
        return await self.object_exists(self._sidecar_key(folder, filename))

    async def exists(self, key: str) -> bool:
        """True when the object is present (#142). One head_object, counted."""
        return await self.head_object(key) is not None

    async def delete_object(self, key: str) -> None:
        """Delete an absolute ``key``, invalidating its cached thumbnail even on failure.

        Raises:
            StorageError: The delete failed after retries.
        """
        try:
            await self._delete_key(key, f"Failed to delete object {key}")
        finally:
            self.invalidate_thumbnail(key)

    async def move_object(self, src_key: str, dst_key: str) -> None:
        """Move one absolute key to another as a copy, then a delete (one metered op per request).

        Thumbnails for both keys are invalidated even when the move fails.

        Raises:
            StorageError: The copy or the delete failed after retries.
        """
        await self._move_keys([(src_key, dst_key)], f"Failed to move {src_key} -> {dst_key}")

    def supports_content_hashing(self) -> bool:
        """ETag-based content hashing is supported."""
        return True

    async def get_thumbnail(
        self,
        folder: str,
        filename: str,
        size: ThumbnailSize = ThumbnailSize.W960H640,
        format: ThumbnailFormat = ThumbnailFormat.JPEG,
        version: str | None = None,
    ) -> bytes:
        """Generate thumbnail via Pillow with a tenant-safe, TTL-bounded cache (#86, #140).

        See :meth:`get_thumbnail_with_etag` for ``version`` and the R2 store (PUB-092).
        """
        data, _etag = await self.get_thumbnail_with_etag(folder, filename, size=size, format=format, version=version)
        return data

    async def get_thumbnail_with_etag(
        self,
        folder: str,
        filename: str,
        size: ThumbnailSize = ThumbnailSize.W960H640,
        format: ThumbnailFormat = ThumbnailFormat.JPEG,
        version: str | None = None,
    ) -> tuple[bytes, str]:
        """Return the thumbnail bytes and the effective ETag they were rendered from (PUB-092).

        Lookup order: the in-memory cache, then the R2 store at
        ``<folder>/_thumbs/<size>/<etag>.<render version>.jpg``, then a render from the original (which is
        written to the store). With ``version`` (the photo's expected ETag) a memory entry
        counts only when its ETag equals ``version``, and the store is read for ``version``
        without a HEAD. Without it, a HEAD of the original supplies the ETag. The effective
        ETag is ``""`` when it could not be determined.
        """
        key = self._key(folder, filename)
        cache_key = (self.config.endpoint_url, self._bucket, key, str(size))
        wanted = version if is_fingerprint(version) else None

        # #140: N concurrent misses on one key would each pay HEAD + GET + Pillow.
        # The first caller through does the work; the rest wait and then find the
        # entry in the cache.
        async with self._thumb_lock(cache_key):
            return await self._get_thumbnail_locked(folder, filename, cache_key, size, format, wanted)

    def _thumb_store_key(self, folder: str, size: str, etag: str) -> str:
        """The R2 store key of a thumbnail rendered from the original with ``etag`` (PUB-092)."""
        return self._key(folder, f"{_THUMB_STORE_DIR}/{size}/{etag}.{THUMBNAIL_RENDER_VERSION}.jpg")

    async def has_stored_thumbnail(self, folder: str, size: str, etag: str) -> bool:
        """True when the store holds the ``size`` thumbnail for ``etag`` (one HeadObject; PUB-092)."""
        if not is_fingerprint(etag):
            return False
        return await self.exists(self._thumb_store_key(folder, str(size), etag))

    def _thumb_lock(self, cache_key: _ThumbKey) -> asyncio.Lock:
        """One lock per cache key, rebuilt if the running loop changed.

        A service instance outlives the loop that created it in tests (and after
        a restarted loop in production), and awaiting a lock bound to a dead loop
        raises rather than blocking.
        """
        loop = asyncio.get_running_loop()
        existing = self._thumb_locks.get(cache_key)
        if existing is None or existing[0] is not loop:
            existing = (loop, asyncio.Lock())
        self._thumb_locks[cache_key] = existing
        self._thumb_locks.move_to_end(cache_key)
        # Evicting a held lock would let the next arrival build a fresh one and
        # lose mutual exclusion, so skip anything currently locked; the map also
        # keeps a loop alive, which is the other reason to keep it small.
        for key in [k for k in self._thumb_locks if len(self._thumb_locks) > _THUMB_LOCK_MAX_KEYS]:
            if key == cache_key or self._thumb_locks[key][1].locked():
                continue
            del self._thumb_locks[key]
        return existing[1]

    async def _get_thumbnail_locked(
        self,
        folder: str,
        filename: str,
        cache_key: _ThumbKey,
        size: ThumbnailSize,
        format: ThumbnailFormat,
        version: str | None,
    ) -> tuple[bytes, str]:
        now = time.time()
        entry = self._thumb_cache.get(cache_key)
        if version is not None:
            # PUB-092 AC8: a memory entry for another ETag is never served for
            # ``version``, whatever its age; a matching one costs nothing.
            if entry is not None and entry[2] == version:
                self._thumb_cache.move_to_end(cache_key)
                self._log_memory_hit(cache_key)
                return entry[0], version
            etag = version
        elif entry is not None:
            data, stored_at, etag = entry
            if now - stored_at <= self._settings.thumbnail_cache_ttl_seconds:
                # #140: a fresh entry costs nothing — no head_object, no download.
                self._thumb_cache.move_to_end(cache_key)
                self._log_memory_hit(cache_key)
                return data, etag
            current_etag = ""
            with contextlib.suppress(Exception):
                meta = await self.get_file_metadata(folder, filename)
                current_etag = meta.revision or ""
            if current_etag and current_etag == etag:
                # Object unchanged: renew the entry instead of downloading again.
                self._thumb_cache[cache_key] = (data, now, etag)
                self._thumb_cache.move_to_end(cache_key)
                self._log_memory_hit(cache_key)
                return data, etag
            self._evict_thumb(cache_key)
            # The HEAD above already produced the new ETag — don't pay for it twice.
            etag = current_etag
        else:
            etag = ""
            with contextlib.suppress(Exception):
                meta = await self.get_file_metadata(folder, filename)
                etag = meta.revision or ""

        if format == ThumbnailFormat.JPEG:
            stored = await self._read_stored_thumbnail(folder, cache_key, etag, now)
            if stored is not None:
                return stored, etag
        # With a version, the label comes from the download, never from ``version`` (AC7).
        return await self._regenerate_thumbnail(
            folder, filename, cache_key, size, format, now, "" if version is not None else etag
        )

    def _log_memory_hit(self, cache_key: _ThumbKey) -> None:
        log_json(logger, logging.DEBUG, "thumbnail_memory_hit", key=cache_key[2], size=cache_key[3])

    async def _read_stored_thumbnail(self, folder: str, cache_key: _ThumbKey, etag: str, now: float) -> bytes | None:
        """Read the stored thumbnail for ``etag`` (PUB-092); None on a miss or any store error.

        A miss is silent. Any other error is logged once and the caller renders as before.
        The result enters the memory cache only if no write hit the key meanwhile (#140).
        """
        if not is_fingerprint(etag):
            return None
        generation = self._thumb_generation.get(cache_key[2], 0)
        try:
            read = await self._get_stored_object(self._thumb_store_key(folder, cache_key[3], etag))
        except Exception as exc:
            self._log_store_error(cache_key, "read", exc)
            return None
        if read.data is None:
            return None
        data = read.data
        log_json(
            logger,
            logging.INFO,
            "thumbnail_store_hit",
            key=cache_key[2],
            size=cache_key[3],
            thread_wait_ms=int(read.thread_wait_s * 1000),
            store_get_ms=int(read.store_get_s * 1000),
        )
        if self._thumb_generation.get(cache_key[2], 0) == generation:
            self._store_thumb(cache_key, data, now, etag)
        return data

    async def _write_stored_thumbnail(self, folder: str, cache_key: _ThumbKey, etag: str, data: bytes) -> None:
        """Persist a render under the ETag of the original it came from (PUB-092); never raises."""
        try:
            await self._put_stored_object(self._thumb_store_key(folder, cache_key[3], etag), data)
        except Exception as exc:
            self._log_store_error(cache_key, "write", exc)
            return
        log_json(logger, logging.INFO, "thumbnail_store_write", key=cache_key[2], size=cache_key[3], bytes=len(data))

    @staticmethod
    def _log_store_error(cache_key: _ThumbKey, op: str, exc: BaseException) -> None:
        cause = exc.__cause__ if isinstance(exc, StorageError) and exc.__cause__ is not None else exc
        code = ""
        if isinstance(cause, ClientError):
            code = str((cause.response or {}).get("Error", {}).get("Code", ""))
        log_json(
            logger,
            logging.WARNING,
            "thumbnail_store_error",
            key=cache_key[2],
            size=cache_key[3],
            op=op,
            error=type(cause).__name__,
            code=safe_error_code(code) or None,
        )

    @_managed_retry
    async def _get_stored_object(self, key: str) -> _StoredRead:
        """GET one store object; ``data`` is None when it is absent (a miss is not retried).

        PUB-093: also times this attempt's wait for a pool thread and its GET plus body read, so it
        carries the retry itself: ``queued_at`` is read once per attempt.
        A contextvar cannot carry them back: ``to_thread`` runs ``_get`` in a copied context.
        """
        queued_at = time.monotonic()

        def _get() -> _StoredRead:
            started_at = time.monotonic()
            self._count_ops()
            try:
                resp = self.client.get_object(Bucket=self._bucket, Key=key)
            except ClientError as exc:
                if not _is_missing_key_error(exc):
                    raise
                return _StoredRead(None, started_at - queued_at, time.monotonic() - started_at)
            data = cast(bytes, resp["Body"].read())
            return _StoredRead(data, started_at - queued_at, time.monotonic() - started_at)

        return await _call(_get, "Failed to read stored thumbnail")

    async def _put_stored_object(self, key: str, data: bytes) -> None:
        """PUT one store object as ``image/jpeg``."""

        def _put() -> None:
            self._count_ops()
            self.client.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType="image/jpeg")

        await _run(_put, "Failed to write stored thumbnail")

    async def _regenerate_thumbnail(
        self,
        folder: str,
        filename: str,
        cache_key: _ThumbKey,
        size: ThumbnailSize,
        format: ThumbnailFormat,
        now: float,
        etag: str,
    ) -> tuple[bytes, str]:
        """Download and render one thumbnail, caching it unless the object changed meanwhile.

        Returns the bytes and the effective ETag. The render is written to the R2 store
        under the ETag the GET of the original returned (PUB-092 AC6/AC7), inside the
        render gate so PUB-091's cap still bounds memory.
        """
        generation = self._thumb_generation.get(cache_key[2], 0)
        # PUB-091 #345: each render holds a full original in memory, and the admin
        # grid asks for ~40 distinct keys at once, so cap renders process-wide.
        # The browser abandoning a request does not cancel it server-side: after a
        # page switch the old page still queues here, which is why the wait is logged.
        queued_at = time.monotonic()
        async with _render_gate(self._settings.thumbnail_max_concurrency):
            started_at = time.monotonic()
            token = _DOWNLOAD_ETAG.set(None)
            try:
                image_bytes = await self.download_image(folder, filename)
                recorded = _DOWNLOAD_ETAG.get() or ""
            finally:
                _DOWNLOAD_ETAG.reset(token)
            # #140: a HEAD that failed leaves etag empty, and an entry stored without
            # one can never be revalidated. The GET above already carried the ETag,
            # so take it from there rather than buying a second HEAD. PUB-092: the
            # GET's ETag names these bytes, so it wins over the earlier HEAD.
            etag = recorded or etag
            thumb_bytes = await asyncio.to_thread(_generate_thumbnail, image_bytes, str(size), str(format))
            del image_bytes
            finished_at = time.monotonic()
            # PUB-092: content-addressed, so no generation guard is needed for the store.
            if format == ThumbnailFormat.JPEG and is_fingerprint(recorded):
                await self._write_stored_thumbnail(folder, cache_key, recorded, thumb_bytes)
        log_json(
            logger,
            logging.INFO,
            "thumbnail_render",
            key=cache_key[2],
            size=str(size),
            queue_wait_ms=int((started_at - queued_at) * 1000),
            render_ms=int((finished_at - started_at) * 1000),
        )
        # #140: cache only when no write landed on this key while we were
        # downloading — otherwise these bytes are already stale, so they go to
        # this caller and nowhere else.
        if self._thumb_generation.get(cache_key[2], 0) == generation:
            self._store_thumb(cache_key, thumb_bytes, now, etag)
        return thumb_bytes, etag

    def invalidate_thumbnail(self, *keys: str) -> None:
        """Drop every cached thumbnail for these object keys (#140).

        Called by this class's own write methods, so every caller — library
        router, curation, publish-archive — is covered. The generation counter
        also discards a thumbnail whose download started before the write, which
        would otherwise be stored after the eviction and served for a full TTL.
        """
        for key in keys:
            normalized = key.strip("/")
            self._thumb_generation[normalized] = self._thumb_generation.get(normalized, 0) + 1
            self._thumb_generation.move_to_end(normalized)
            for cache_key in [k for k in self._thumb_cache if k[2] == normalized]:
                self._evict_thumb(cache_key)
        # The counter gained an entry per distinct key ever written and was only
        # cleared in aclose(), so a long-lived tenant service grew it without
        # bound. Drop the oldest entries that no longer guard a cached thumbnail;
        # a key with no cache entry has nothing to invalidate a download against.
        if len(self._thumb_generation) > _THUMB_GENERATION_MAX_KEYS:
            cached = {k[2] for k in self._thumb_cache}
            for key in [k for k in self._thumb_generation if k not in cached]:
                if len(self._thumb_generation) <= _THUMB_GENERATION_MAX_KEYS:
                    break
                del self._thumb_generation[key]

    def _evict_thumb(self, cache_key: _ThumbKey) -> None:
        entry = self._thumb_cache.pop(cache_key, None)
        if entry is not None:
            self._thumb_cache_bytes -= len(entry[0])

    def _store_thumb(self, cache_key: _ThumbKey, data: bytes, now: float, etag: str) -> None:
        budget = self._settings.thumbnail_cache_max_bytes
        if len(data) > budget:
            return
        # Replacing an entry (PUB-092: a version miss leaves the old one in place)
        # must not count its bytes twice.
        self._evict_thumb(cache_key)
        while self._thumb_cache and self._thumb_cache_bytes + len(data) > budget:
            oldest_key = next(iter(self._thumb_cache))
            self._evict_thumb(oldest_key)
        self._thumb_cache[cache_key] = (data, now, etag)
        self._thumb_cache_bytes += len(data)

    async def aclose(self) -> None:
        """Close the underlying boto3 client and drop the thumbnail cache (#86)."""
        self._thumb_cache.clear()
        self._thumb_cache_bytes = 0
        self._thumb_generation.clear()
        self._thumb_locks.clear()
        with contextlib.suppress(Exception):
            await asyncio.to_thread(self.client.close)


def _render_gate(limit: int) -> asyncio.Semaphore:
    """Return the process-wide thumbnail render semaphore for the running loop (#345).

    Rebuilt only when the loop changes: a semaphore bound to a dead loop raises
    instead of blocking (tests, or a restarted loop). The first limit seen on a
    loop wins; every instance reads the same env-derived setting, and rebuilding
    for a different limit would hand out a second, independent set of slots.
    """
    global _RENDER_GATE
    loop = asyncio.get_running_loop()
    if _RENDER_GATE is None or _RENDER_GATE[0] is not loop:
        _RENDER_GATE = (loop, asyncio.Semaphore(max(1, limit)))
    return _RENDER_GATE[1]


def _generate_thumbnail(image_bytes: bytes, size_str: str, fmt_str: str) -> bytes:
    """CPU-bound thumbnail generation with Pillow."""
    dims = _SIZE_MAP.get(size_str, (960, 640))
    img: Image.Image = Image.open(io.BytesIO(image_bytes))
    # Fit the box as the image is displayed: swap it when the EXIF orientation turns the image.
    if img.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
        dims = (dims[1], dims[0])
    img.thumbnail(dims, Image.Resampling.LANCZOS)
    img = ImageOps.exif_transpose(img) or img

    buf = io.BytesIO()
    output_format = "PNG" if fmt_str == "png" else "JPEG"
    if output_format == "JPEG":
        img = _rgb_on_white(img)
    # Start from an empty info dict so no comment or other source metadata is re-written;
    # a PNG keeps only its transparency.
    transparency = img.info.get("transparency") if output_format == "PNG" else None
    img.info = {} if transparency is None else {"transparency": transparency}
    img.save(buf, format=output_format)
    return buf.getvalue()


def _rgb_on_white(img: Image.Image) -> Image.Image:
    """Convert ``img`` to RGB for JPEG, compositing any transparency onto white."""
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if img.mode.startswith("I;16"):
        # Scale 16-bit samples to 8 bits; a plain convert would clip them.
        img = img.convert("I").point(lambda v: v / 256)
    return img.convert("RGB")
