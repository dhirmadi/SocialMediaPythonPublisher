"""PUB-131 shared helpers for the image-catalog tests (not collected: no ``test_`` prefix).

Only external systems are faked:

- ``CatalogS3`` is the boto3 S3 client under the real ``ManagedStorage`` (an in-memory bucket with
  real MD5 ETags that records every call), in the style of ``_CountingS3`` in
  ``test_backfill_thumbnails.py`` and ``FakeS3`` in ``web/conftest.py``.
- OpenAI is ``caption_pipeline_fakes.FakeOpenAI``; ``by_colour`` scripts its reply per image, read
  from the pixel colour of the image the request carries, so a test does not depend on the order
  in which the catalog visits images.
- The database is in-memory (or file) SQLite with ``Base.metadata.create_all``.

New ``publisher_v2`` modules (``db.models.ImageCatalog``, ``tools.catalog``...) are imported inside
the helpers, so this module imports before they exist.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import openai
from botocore.exceptions import BotoCoreError, ClientError
from caption_pipeline_fakes import VISION_NEUTRAL, FakeCompletion, fake_usage, image_part, make_app_config
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from publisher_v2.config.runtime_settings import RuntimeSettings
from publisher_v2.config.schema import ApplicationConfig, ManagedStorageConfig, OpenAIConfig
from publisher_v2.services.managed_storage import ManagedStorage

# --- secrets the catalog must never print (AC9) -----------------------------------------

R2_ENDPOINT = "https://acct-0f1e2d3c4b5a.r2.cloudflarestorage.com"
R2_ENDPOINT_HOST = "acct-0f1e2d3c4b5a.r2.cloudflarestorage.com"
R2_ACCESS_KEY = "R2ACCESSKEYID0123456789ABCDEF"
R2_SECRET_KEY = "r2-secret-access-key-must-never-print"  # pragma: allowlist secret
OPENAI_KEY = "sk-catalog-test-key-must-never-print"  # pragma: allowlist secret
BUCKET = "bucket-pub131"

TENANT = "tenant-a"
MODEL = "gpt-6-luna"
PRIMARY_DETAIL = "high"
FALLBACK_DETAIL = "low"

# --- vision replies ----------------------------------------------------------------------

# A valid set of closed-choice labels, as the model would return them (top-level keys).
LABELS: dict[str, Any] = {
    "location": "bedroom",
    "restraint": "rope",
    "tie_type": "chest_harness",
    "rope_material": "natural_jute_hemp",
    "pose_family": "kneeling",
    "framing": "full_body",
    "colour_mode": "colour",
    "light_key": "low_key",
    "intensity": 3,
    "face_visible": "partly",
}
LABEL_FIELDS = tuple(LABELS)
SD_CAPTION = "kneeling figure, jute chest harness, low-key window light, quiet mood"


def vision_payload(labels: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """The JSON object a vision reply carries: today's neutral fields, an SD prompt and the labels."""
    payload: dict[str, Any] = dict(VISION_NEUTRAL)
    payload["sd_caption"] = SD_CAPTION
    payload.update(LABELS if labels is None else labels)
    payload.update(overrides)
    return payload


_PAYLOAD: Any = object()


def vision_reply(
    labels: dict[str, Any] | None = None,
    *,
    content: Any = _PAYLOAD,
    finish_reason: str | None = "stop",
    refusal: str | None = None,
    usage: tuple[int, int] = (60, 40),
    **overrides: Any,
) -> FakeCompletion:
    """A vision completion. ``content`` (str or None) replaces the JSON payload, e.g. ``""`` for an empty reply."""
    body = json.dumps(vision_payload(labels, **overrides)) if content is _PAYLOAD else content
    prompt, completion = usage
    return FakeCompletion(
        body,
        usage=fake_usage(total=prompt + completion, prompt=prompt, completion=completion),
        finish_reason=finish_reason,
        refusal=refusal,
    )


# --- images ------------------------------------------------------------------------------

COLOURS: dict[str, tuple[int, int, int]] = {
    "red": (220, 30, 30),
    "green": (30, 200, 30),
    "blue": (30, 30, 220),
    "yellow": (230, 230, 30),
    "magenta": (220, 30, 220),
    "cyan": (30, 220, 220),
    "white": (245, 245, 245),
    "black": (10, 10, 10),
    "grey": (128, 128, 128),
    "orange": (240, 140, 20),
}


def image(colour: str, size: tuple[int, int] = (64, 48)) -> bytes:
    """A real, decodable JPEG of one solid colour. Same colour and size → identical bytes."""
    buf = io.BytesIO()
    Image.new("RGB", size, COLOURS[colour]).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def png(colour: str, size: tuple[int, int] = (64, 48)) -> bytes:
    """A real PNG of one solid colour."""
    buf = io.BytesIO()
    Image.new("RGB", size, COLOURS[colour]).save(buf, format="PNG")
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def colour_of_request(kwargs: dict[str, Any]) -> str:
    """The named colour of the image a vision request carries (decoded from its data URL)."""
    part = image_part(kwargs)
    assert part is not None, "vision request carries no image"
    url = str(part["url"])
    assert url.startswith("data:image/"), "catalog vision requests embed the image"
    return colour_of_bytes(base64.b64decode(url.split(",", 1)[1]))


def detail_of_request(kwargs: dict[str, Any]) -> str:
    part = image_part(kwargs)
    assert part is not None, "vision request carries no image"
    return str(part["detail"])


def colour_of_bytes(data: bytes) -> str:
    """The named colour nearest to the centre pixel of an encoded image."""
    with Image.open(io.BytesIO(data)) as img:
        rgb = img.convert("RGB")
        pixel = rgb.getpixel((rgb.width // 2, rgb.height // 2))
    assert isinstance(pixel, tuple)
    return min(COLOURS, key=lambda name: sum((a - b) ** 2 for a, b in zip(COLOURS[name], pixel, strict=False)))


def by_colour(replies: dict[str, Any]) -> Callable[[dict[str, Any]], Any]:
    """A ``FakeOpenAI`` script entry answering per image colour.

    Each value is a reply (``FakeCompletion``, exception, ...) or a list of replies served in
    order for that colour (the last repeats). ``seen`` on the returned callable counts calls per colour.
    """
    counts: Counter[str] = Counter()

    def _reply(kwargs: dict[str, Any]) -> Any:
        colour = colour_of_request(kwargs)
        assert colour in replies, f"unexpected vision call for a {colour} image"
        counts[colour] += 1
        value = replies[colour]
        if isinstance(value, list):
            return value[min(counts[colour], len(value)) - 1]
        return value

    _reply.seen = counts  # type: ignore[attr-defined]
    return _reply


def openai_error(cls: type[openai.APIStatusError], status: int, code: str, message: str) -> openai.APIStatusError:
    """A real ``openai`` status error, as the SDK raises it for an HTTP error reply."""
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions"))
    return cls(message, response=response, body={"code": code, "message": message, "type": "invalid_request_error"})


# --- S3 / R2 -----------------------------------------------------------------------------


def _md5(body: bytes) -> str:
    return hashlib.md5(body, usedforsecurity=False).hexdigest()


class CatalogS3:
    """In-memory boto3 S3 client: per-key objects with MD5 ETags; every call recorded.

    ``calls`` holds ``(operation, key)``; ``puts`` the keys written and ``put_kwargs`` the full
    ``put_object`` arguments (body left out). ``fail_get[key]`` / ``fail_head[key]`` make
    ``get_object`` / ``head_object`` on that key raise the given ``ClientError``;
    ``fail_copy[source key]`` / ``fail_delete[key]`` do the same for ``copy_object`` / ``delete_object``,
    until the entry is removed; ``fail_copy`` also takes a transport error. Copying a missing source
    raises ``NoSuchKey``, as S3 does. A key in
    ``hide_from_head`` answers HEAD with 404 although it exists (a write racing the check).
    ``put_object`` honours ``IfNoneMatch="*"``: 412 ``PreconditionFailed`` when the key exists.
    ``add(..., etag=...)`` sets a non-MD5 ETag (e.g. multipart ``"abc-2"``) for those bytes; a copy keeps
    it, unless ``rehash_on_copy`` is set (S3 may give the copy of a multipart upload a new ETag).

    PUB-107: ``fail_list[prefix]`` fails a listing whose ``Prefix`` starts with it; ``outage`` fails every call;
    ``lost_answers[(operation, key)]`` holds errors raised, one per call, AFTER the call took effect (a
    copy is named by its destination key); ``page_size`` splits listings into pages; ``before`` is called
    with ``(operation, key)`` at the start of every call, in the calling thread, so a test can hold it.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []
        self.puts: list[str] = []
        self.fail_get: dict[str, ClientError] = {}
        self.fail_head: dict[str, ClientError] = {}
        self.fail_copy: dict[str, ClientError | BotoCoreError] = {}
        self.fail_delete: dict[str, ClientError] = {}
        self.fail_list: dict[str, ClientError | BotoCoreError] = {}
        self.outage: BotoCoreError | None = None
        self.lost_answers: dict[tuple[str, str], list[ClientError | BotoCoreError]] = {}
        self.page_size: int | None = None
        self.rehash_on_copy = False
        self.before: Callable[[str, str], None] | None = None
        self.hide_from_head: set[str] = set()
        self.put_kwargs: list[dict[str, Any]] = []
        self._etags: dict[str, str] = {}
        self._lock = threading.Lock()

    # -- seeding and inspection --

    def add(self, key: str, body: bytes, etag: str | None = None) -> None:
        self.objects[key] = body
        if etag is not None:
            self._etags[key] = etag
        else:
            self._etags.pop(key, None)

    def etag(self, key: str) -> str:
        """The ETag without quotes, as ``ManagedStorage`` reports it."""
        return self._etags.get(key) or _md5(self.objects[key])

    def _quoted_etag(self, key: str) -> str:
        return '"' + self.etag(key) + '"'

    def count(self, operation: str, key: str | None = None) -> int:
        return sum(1 for op, k in self.calls if op == operation and (key is None or k == key))

    def writes(self) -> list[tuple[str, str]]:
        return [(op, k) for op, k in self.calls if op in ("put_object", "copy_object", "delete_object")]

    def _record(self, operation: str, key: str) -> None:
        with self._lock:
            self.calls.append((operation, key))
        if self.before is not None:
            self.before(operation, key)
        if self.outage is not None:
            raise self.outage

    def _lose_answer(self, operation: str, key: str) -> None:
        errors = self.lost_answers.get((operation, key))
        if errors:
            raise errors.pop(0)

    @staticmethod
    def error(code: str, operation: str, status: int) -> ClientError:
        return ClientError(
            {"Error": {"Code": code, "Message": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, operation
        )

    # -- boto3 client surface --

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("head_object", key)
        if key in self.fail_head:
            raise self.fail_head[key]
        if key not in self.objects or key in self.hide_from_head:
            raise self.error("404", "HeadObject", 404)
        body = self.objects[key]
        return {"ETag": self._quoted_etag(key), "ContentLength": len(body), "LastModified": None}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        self._record("get_object", key)
        if key in self.fail_get:
            raise self.fail_get[key]
        if key not in self.objects:
            raise self.error("NoSuchKey", "GetObject", 404)
        body = self.objects[key]
        return {"Body": io.BytesIO(body), "ETag": self._quoted_etag(key), "ContentLength": len(body)}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        body = kwargs["Body"]
        data = body.read() if hasattr(body, "read") else bytes(body)
        self._record("put_object", key)
        self.put_kwargs.append({k: v for k, v in kwargs.items() if k != "Body"})
        if kwargs.get("IfNoneMatch") == "*" and key in self.objects:
            raise self.error("PreconditionFailed", "PutObject", 412)
        self.puts.append(key)
        self.objects[key] = data
        self._etags.pop(key, None)
        return {"ETag": f'"{_md5(data)}"'}

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        self._record("copy_object", kwargs["Key"])
        src = kwargs["CopySource"]["Key"]
        if src in self.fail_copy:
            raise self.fail_copy[src]
        if src not in self.objects:
            raise self.error("NoSuchKey", "CopyObject", 404)
        etag = self._etags.get(src)
        self.add(kwargs["Key"], self.objects[src], None if self.rehash_on_copy else etag)
        self._lose_answer("copy_object", kwargs["Key"])
        return {}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self._record("delete_object", kwargs["Key"])
        if kwargs["Key"] in self.fail_delete:
            raise self.fail_delete[kwargs["Key"]]
        self.objects.pop(kwargs["Key"], None)
        self._lose_answer("delete_object", kwargs["Key"])
        return {}

    def _page(self, prefix: str, delimiter: str | None) -> dict[str, Any]:
        for failing, error in self.fail_list.items():
            if prefix.startswith(failing):
                raise error
        contents: list[dict[str, Any]] = []
        common: set[str] = set()
        for key in sorted(self.objects):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if delimiter and delimiter in rest:
                common.add(prefix + rest.split(delimiter, 1)[0] + delimiter)
                continue
            body = self.objects[key]
            contents.append({"Key": key, "Size": len(body), "LastModified": None, "ETag": self._quoted_etag(key)})
        return {"Contents": contents, "CommonPrefixes": [{"Prefix": p} for p in sorted(common)], "IsTruncated": False}

    def _page_from(self, token: str | None, **kwargs: Any) -> dict[str, Any]:
        """The listing page that starts at ``token``: the whole listing unless ``page_size`` is set."""
        page = self._page(kwargs.get("Prefix", ""), kwargs.get("Delimiter"))
        if self.page_size is None:
            return page
        start = int(token or 0)
        end = start + self.page_size
        contents = page["Contents"]
        if end < len(contents):
            page = {**page, "IsTruncated": True, "NextContinuationToken": str(end)}
        return {**page, "Contents": contents[start:end]}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        self._record("list_objects_v2", kwargs.get("Prefix", ""))
        return self._page_from(kwargs.pop("ContinuationToken", None), **kwargs)

    def get_paginator(self, _name: str) -> Any:
        fake = self

        class _Paginator:
            def paginate(self, **kwargs: Any) -> Iterator[dict[str, Any]]:
                """As in boto: each page is one request, sent when the page is taken."""
                token: str | None = None
                while True:
                    fake._record("list_objects_v2", kwargs.get("Prefix", ""))
                    page = fake._page_from(token, **kwargs)
                    yield page
                    token = page.get("NextContinuationToken")
                    if token is None:
                        return

        return _Paginator()

    def generate_presigned_url(self, _method: str, Params: dict[str, Any], **_kwargs: Any) -> str:  # noqa: N803
        self._record("generate_presigned_url", Params["Key"])
        return f"{R2_ENDPOINT}/{Params['Bucket']}/{Params['Key']}?X-Amz-Signature=deadbeefcafe"

    def close(self) -> None:
        return None


def script_listing(client: MagicMock, keys: Iterable[str]) -> None:
    """Make a ``MagicMock`` S3 client list ``keys`` (honouring ``Prefix`` and ``Delimiter``), as one page.

    For tests that script single calls of a mock client (PUB-107: moves and deletes list first).
    """
    fake = CatalogS3()
    for key in keys:
        fake.add(key, key.encode())
    client.list_objects_v2.side_effect = fake.list_objects_v2
    client.get_paginator.return_value.paginate.side_effect = fake.get_paginator("list_objects_v2").paginate


def managed_config() -> ManagedStorageConfig:
    return ManagedStorageConfig(
        access_key_id=R2_ACCESS_KEY,
        secret_access_key=R2_SECRET_KEY,
        endpoint_url=R2_ENDPOINT,
        bucket=BUCKET,
        region="auto",
    )


def managed_storage(s3: CatalogS3) -> ManagedStorage:
    """The real ``ManagedStorage`` over ``s3``."""
    with patch("publisher_v2.services.managed_storage.boto3") as boto:
        boto.client = MagicMock(return_value=s3)
        return ManagedStorage(managed_config(), settings=RuntimeSettings())


# --- config ------------------------------------------------------------------------------


def catalog_openai_config(**overrides: Any) -> OpenAIConfig:
    """Vision on ``MODEL``; primary detail high, fallback detail low; the analyzer's own fallback on."""
    kwargs: dict[str, Any] = {
        "api_key": OPENAI_KEY,
        "vision_model": MODEL,
        "vision_max_dimension": 0,
        "vision_detail": PRIMARY_DETAIL,
        "vision_fallback_enabled": True,
        "vision_fallback_max_dimension": 512,
        "vision_fallback_detail": FALLBACK_DETAIL,
    }
    kwargs.update(overrides)
    return OpenAIConfig(**kwargs)


def catalog_app_config(*, openai_cfg: OpenAIConfig | None = None, **paths: Any) -> ApplicationConfig:
    """Managed storage under ``/Photos`` with keep/archive/reject subfolders (override via ``paths``)."""
    storage_paths: dict[str, Any] = {
        "image_folder": "/Photos",
        "archive_folder": "archive",
        "folder_keep": "keep",
        "folder_remove": "reject",
    }
    storage_paths.update(paths)
    return make_app_config(
        managed=managed_config(),
        storage_paths=storage_paths,
        openai=openai_cfg or catalog_openai_config(),
    )


# --- database ----------------------------------------------------------------------------


@asynccontextmanager
async def memory_db() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """An in-memory SQLite database with every table created."""
    from publisher_v2.db.models import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        yield async_sessionmaker(bind=engine, expire_on_commit=False, class_=AsyncSession)
    finally:
        await engine.dispose()


async def catalog_rows(factory: async_sessionmaker[AsyncSession], tenant: str | None = TENANT) -> list[Any]:
    """Every ``ImageCatalog`` row (for ``tenant``; all tenants when None), ordered by filename."""
    from publisher_v2.db.models import ImageCatalog

    stmt = select(ImageCatalog).order_by(ImageCatalog.filename, ImageCatalog.folder)
    if tenant is not None:
        stmt = stmt.where(ImageCatalog.tenant == tenant)
    async with factory() as session:
        return list((await session.execute(stmt)).scalars().all())


def rows_by_name(rows: list[Any]) -> dict[str, Any]:
    return {row.filename: row for row in rows}


def current_versions() -> dict[str, str]:
    """The versions a row must carry to count as current (AC3)."""
    from publisher_v2.services.catalog_labels import PROMPT_VERSION, SCHEMA_VERSION

    return {"model_version": MODEL, "prompt_version": PROMPT_VERSION, "schema_version": SCHEMA_VERSION}


async def seed_row(
    factory: async_sessionmaker[AsyncSession],
    *,
    folder: str,
    filename: str,
    body: bytes,
    tenant: str = TENANT,
    **fields: Any,
) -> None:
    """Insert one catalog row as a finished, current ``ok`` analysis of ``body`` (override via ``fields``)."""
    from publisher_v2.db.models import ImageCatalog

    values: dict[str, Any] = {
        "tenant": tenant,
        "folder": folder,
        "filename": filename,
        "sha256": sha256(body),
        "size": len(body),
        "etag": _md5(body),
        "analysis": {"description": "an earlier analysis", "mood": "calm"},
        "status": "ok",
        "error_category": None,
        "attempts": 0,
        "sidecar_written": False,
        **{k: v for k, v in LABELS.items()},
        **current_versions(),
    }
    values.update(fields)
    async with factory() as session:
        session.add(ImageCatalog(**values))
        await session.commit()


# --- output ------------------------------------------------------------------------------


def summary_from(stdout: str) -> dict[str, Any]:
    """The run summary: the last JSON object line on stdout that carries ``status``."""
    found: dict[str, Any] | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "status" in data:
            found = data
    assert found is not None, "no JSON summary line with 'status' on stdout"
    return found


# --- phase 2: hooks and vision results ----------------------------------------------------


def vision_result(labels: dict[str, Any] | None = None, **analysis_overrides: Any) -> Any:
    """A ``VisionResult`` as ``analyze_detailed`` returns it: a plain analysis plus the closed-choice labels."""
    from publisher_v2.core.models import ImageAnalysis
    from publisher_v2.services.ai import VisionResult
    from publisher_v2.services.catalog_labels import CatalogLabels

    fields: dict[str, Any] = {
        "description": "A kneeling figure in jute rope",
        "mood": "patient",
        "tags": ["rope_art"],
        "nsfw": False,
        "safety_labels": [],
        "sd_caption": SD_CAPTION,
    }
    fields.update(analysis_overrides)
    return VisionResult(
        analysis=ImageAnalysis(**fields),
        labels=CatalogLabels(**(LABELS if labels is None else labels)),
        raw_json=None,
        finish_reason="stop",
        refusal=None,
        usage=None,
        substitutions=[],
    )


def broken_store() -> Any:
    """A real ``ImageCatalogStore`` whose every database call fails with a secret-laden ``OperationalError``."""
    from sqlalchemy.exc import OperationalError

    from publisher_v2.db.image_catalog_store import ImageCatalogStore

    def _factory() -> Any:
        raise OperationalError("SELECT secret-statement", {"p": "secret-param"}, Exception("password=hunter2"))

    return ImageCatalogStore(_factory)  # type: ignore[arg-type]


def assert_hook_failure_logged(caplog: Any) -> None:
    """A ``catalog_hook_failed`` WARNING that names the error class and leaks neither message nor SQL."""
    records = [r for r in caplog.records if "catalog_hook_failed" in r.getMessage()]
    assert records, "no catalog_hook_failed log line"
    assert all(r.levelname == "WARNING" for r in records)
    text = "\n".join(r.getMessage() for r in records)
    assert "OperationalError" in text
    for secret in ("hunter2", "secret-statement", "secret-param"):
        assert secret not in text
