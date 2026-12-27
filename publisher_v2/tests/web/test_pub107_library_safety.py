"""PUB-107: library and curation requests never destroy a file, never overlap, and say why they refuse.

Real ``publisher_v2.web.app.app``, env-first config, service, workflow and ``ManagedStorage``; only the
boto3, OpenAI, Telegram and SMTP clients are faked. A request is kept "in progress" by holding one S3
call on an event, or by holding the publish lock itself.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError

from .conftest import IMAGE_FOLDER, FakeS3, RealAppEnv, _UploadHarness
from .conftest import MANAGED_KEY_PREFIX as ROOT

MARKER = "ZQXS3MESSAGE"
BUSY_DETAIL = "Another operation on this image is in progress"
PUBLISH_BUSY_DETAIL = "Publish already in progress"  # wording belongs to PUB-110
IMAGE, SIBLING, CAPTION = b"the image", b"the other image with this stem", b"the caption"
WAIT_S = 10.0  # bounds a wait for an event that always comes; never a pause

FEATURES = {
    "FEATURE_LIBRARY": "true",
    "FEATURE_DELETE": "true",
    "FEATURE_KEEP_CURATE": "true",
    "FEATURE_REMOVE_CURATE": "true",
}
CURATION = ("keep", "remove", "delete")
ACTIONS = (*CURATION, "library_delete", "library_move")


async def _act(client: httpx.AsyncClient, action: str, name: str, source: str = "root") -> httpx.Response:
    """Send one curation or library request for the image ``name``."""
    if action == "library_delete":
        return await client.delete(f"/api/library/objects/{name}")
    if action == "library_move":
        return await client.post(
            f"/api/library/objects/{name}/move", json={"target_folder": "archive", "source_folder": source}
        )
    return await client.post(f"/api/images/{name}/{action}")


class _App:
    """The app on managed storage: its bucket, an admin client, and uploads as a browser sends them."""

    def __init__(self, s3: FakeS3, client: httpx.AsyncClient) -> None:
        self.s3 = s3
        self.client = client
        self._harness = _UploadHarness(s3)
        self.picture = self._harness.png(8, 8)

    def put(self, objects: dict[str, bytes]) -> dict[str, tuple[bytes, int]]:
        """Place objects by their path under the image folder; return the whole bucket as it is now."""
        for path, body in objects.items():
            self.s3.add(f"{ROOT}/{path}", body)
        return dict(self.s3.objects)

    @property
    def files(self) -> dict[str, bytes]:
        """The stored objects, by path under the image folder."""
        return {key.removeprefix(f"{ROOT}/"): body for key, (body, _size) in self.s3.objects.items()}

    def act(self, action: str, name: str, source: str = "root") -> Awaitable[httpx.Response]:
        return _act(self.client, action, name, source)

    async def upload(self, name: str, query: str = "") -> httpx.Response:
        response: httpx.Response = await self._harness.post(
            self._harness.body(self.picture, filename=name), query=query
        )
        return response


@pytest.fixture
def app(
    managed_real_app: Callable[..., FakeS3],
    admin_asgi_client: Callable[..., httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> _App:
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)
    return _App(managed_real_app(env=FEATURES), admin_asgi_client())


def _write_calls(s3: FakeS3) -> dict[str, int]:
    return {name: s3.calls[name] for name in ("put_object", "copy_object", "delete_object") if s3.calls[name]}


def _denied(operation: str = "Operation") -> ClientError:
    response: Any = {"Error": {"Code": "AccessDenied", "Message": MARKER}, "ResponseMetadata": {"HTTPStatusCode": 403}}
    return ClientError(response, operation)


def _timeout() -> ReadTimeoutError:
    return ReadTimeoutError(endpoint_url=f"https://{MARKER}.example")


def _assert_unavailable(response: httpx.Response) -> None:
    """503, and nothing of the storage error in the answer."""
    assert response.status_code == 503, response.text
    assert MARKER not in response.text and MARKER not in str(response.headers)
    assert "AccessDenied" not in response.text and ROOT not in response.text


def _stem_lock(filename: str) -> asyncio.Lock:
    """The lock a publish of ``filename`` holds in this process."""
    from publisher_v2.web import service as service_module
    from publisher_v2.web.dependencies import get_service

    return service_module._publish_lock(get_service()._tenant, filename)


class _Hold:
    """Holds the first ``operation`` whose key ends with ``suffix``; its thread waits until ``release``."""

    def __init__(self, operation: str, suffix: str) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()
        self._operation, self._suffix = operation, suffix

    def __call__(self, operation: str, key: str) -> None:
        if operation == self._operation and key.endswith(self._suffix) and not self.reached.is_set():
            self.reached.set()
            self.release.wait(WAIT_S)

    async def start(self, request: Awaitable[httpx.Response]) -> asyncio.Task[httpx.Response]:
        """Send ``request`` and return once its S3 call is held."""
        task = asyncio.ensure_future(request)
        assert await asyncio.to_thread(self.reached.wait, WAIT_S), "the request never made the call to hold"
        return task


@contextmanager
def _held(s3: FakeS3, operation: str, suffix: str) -> Iterator[_Hold]:
    hold = _Hold(operation, suffix)
    s3.before = hold
    try:
        yield hold
    finally:
        hold.release.set()


def _write_of(action: str) -> str:
    """The first write call of an action."""
    return "delete_object" if action.endswith("delete") else "copy_object"


# --- shared stems (AC10, AC12, AC18) ------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "query"),
    [
        pytest.param(("a.jpg",), "", id="upload"),
        pytest.param(("a.jpg",), "?overwrite=true", id="overwrite"),
        pytest.param(("a.jpg", "a.png"), "", id="upload-over-an-existing-sharer"),
        pytest.param(("a.jpg", "a.png"), "?overwrite=true", id="overwrite-an-existing-sharer"),
        pytest.param(("a.PNG",), "?overwrite=true", id="same-name-in-another-case"),
        pytest.param(None, "", id="library-move"),
    ],
)
async def test_pub107_shared_stem_upload_and_move_rejected(
    app: _App, stored: tuple[str, ...] | None, query: str
) -> None:
    """AC10: ``a.png`` never joins an image with its stem, by upload or by a library move."""
    if stored is None:
        before = app.put({"archive/a.jpg": IMAGE, "keep/a.png": SIBLING, "keep/a.txt": CAPTION})
        response = await app.act("library_move", "a.png", source="keep")
    else:
        before = app.put(dict.fromkeys(stored, IMAGE))
        response = await app.upload("a.png", query)

    assert response.status_code == 409, response.text
    assert _write_calls(app.s3) == {}
    assert app.s3.objects == before


async def test_pub107_look_alike_stems_do_not_block_an_upload(app: _App) -> None:
    """Only the exact stem counts, and only in the image folder; a lone sidecar blocks nothing."""
    app.put(
        {
            **dict.fromkeys(("a-2.jpg", "a2.jpg", "ab.png", "a.b.jpg", "A.jpg", "archive/a.jpg", "keep/a.png"), IMAGE),
            "a.txt": CAPTION,
        }
    )

    response = await app.upload("a.jpg")

    assert response.status_code == 200, response.text
    assert app.files["a.jpg"] == app.picture

    replaced = await app.upload("a.jpg", "?overwrite=true")
    assert replaced.status_code == 200, "an image does not conflict with itself: " + replaced.text


async def test_pub107_stem_check_does_not_use_the_cached_listing(app: _App) -> None:
    """Trap 5: a file another writer added after the listing was cached still counts."""
    app.put({"other.jpg": IMAGE})
    warm = await app.client.get("/api/images/other.jpg")
    assert warm.status_code == 200, warm.text
    app.put({"a.jpg": IMAGE})

    response = await app.upload("a.png")

    assert response.status_code == 409, response.text
    assert "a.png" not in app.files


@pytest.mark.parametrize("action", ["delete", "library_delete"])
async def test_pub107_delete_keeps_shared_sidecar(app: _App, action: str) -> None:
    """AC12: the sidecar stays for the image that still uses it, and the library delete says so."""
    app.put({"a.jpg": IMAGE, "a.png": SIBLING, "a.txt": CAPTION})

    response = await app.act(action, "a.jpg")

    assert response.status_code == 200, response.text
    assert app.files == {"a.png": SIBLING, "a.txt": CAPTION}
    if action == "library_delete":
        assert response.json() == {"deleted": "a.jpg", "sidecar_deleted": False}

    last = await app.act(action, "a.png")
    assert last.status_code == 200, last.text
    assert app.files == {}, "with its last image the sidecar goes too"
    if action == "library_delete":
        assert last.json() == {"deleted": "a.png", "sidecar_deleted": True}


async def test_pub107_library_delete_costs_one_listing_and_two_deletes(app: _App) -> None:
    """PUB-138 AC4 relies on this cost; the listing that checks the name is cached beforehand."""
    app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    await app.client.get("/api/images/a.jpg")
    app.s3.calls.clear()

    response = await app.act("library_delete", "a.jpg")

    assert response.status_code == 200, response.text
    assert dict(app.s3.calls) == {"list_objects_v2": 1, "delete_object": 2}


async def test_pub107_library_delete_of_a_vanished_image_is_404(app: _App) -> None:
    """Trap 4: the image went after the listing was cached; its sidecar is left alone."""
    app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    await app.client.get("/api/images/a.jpg")
    del app.s3.objects[f"{ROOT}/a.jpg"]
    app.s3.calls.clear()

    response = await app.act("library_delete", "a.jpg")

    assert response.status_code == 404, response.text
    assert dict(app.s3.calls) == {"list_objects_v2": 1}, "read from the one listing, no extra request"
    assert app.files == {"a.txt": CAPTION}


async def test_pub107_library_move_refuses_orphan_sidecar(app: _App) -> None:
    """AC18: a sidecar already at the destination is a caption the move would overwrite."""
    before = app.put({"a.jpg": IMAGE, "a.txt": CAPTION, "archive/a.txt": b"somebody else's caption"})

    response = await app.act("library_move", "a.jpg")

    assert response.status_code == 409, response.text
    assert _write_calls(app.s3) == {}
    assert app.s3.objects == before


# --- one operation per stem at a time (AC13, AC14, AC23) ----------------------------------


@pytest.mark.parametrize("name", ["a.jpg", "a.png"], ids=["same-image", "same-stem"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_pub107_curation_refused_while_publishing(app: _App, action: str, name: str) -> None:
    """AC13: a publish of ``a.jpg`` is running, so nothing may touch ``a.jpg`` or ``a.png``."""
    before = app.put({"a.jpg": IMAGE, "a.png": SIBLING, "a.txt": CAPTION, "ab.jpg": IMAGE})

    async with _stem_lock("a.jpg"):
        response = await app.act(action, name)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == (PUBLISH_BUSY_DETAIL if action in CURATION else BUSY_DETAIL)
        assert _write_calls(app.s3) == {}
        assert app.s3.objects == before

        unrelated = await app.act(action, "ab.jpg")
        assert unrelated.status_code == 200, "only this stem is locked: " + unrelated.text

    after = await app.act(action, name)
    assert after.status_code == 200, "the refusal must not outlive the publish: " + after.text


async def test_pub107_library_move_out_of_another_folder_takes_the_lock(app: _App) -> None:
    """AC13: the lock names the stem, whatever folder the image is moved from."""
    before = app.put({"keep/a.jpg": IMAGE})

    async with _stem_lock("a.jpg"):
        response = await app.act("library_move", "a.jpg", source="keep")

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == BUSY_DETAIL
    assert app.s3.objects == before


async def test_pub107_image_lock_fails_fast_per_tenant_and_stem() -> None:
    """The helper both web modules call: keyed on (tenant, stem), never queued, released on failure."""
    from publisher_v2.core.exceptions import PublishInProgressError
    from publisher_v2.web import service as service_module

    image_lock: Any = getattr(service_module, "image_lock", None)
    assert image_lock is not None, "web/service.py has no image_lock yet"

    with pytest.raises(RuntimeError, match="inside"):
        async with image_lock("t1", "a.jpg"):
            with pytest.raises(PublishInProgressError):
                async with image_lock("t1", "a.PNG"):
                    pytest.fail("the stem is held")
            async with image_lock("t2", "a.jpg"), image_lock("t1", "a.b.jpg"):
                pass
            assert service_module._publish_lock("t1", "a.png").locked()
            raise RuntimeError("inside")

    async with image_lock("t1", "a.png"):
        pass


@pytest.fixture
def publish_env(real_app_env: Callable[..., RealAppEnv]) -> RealAppEnv:
    """The app with the publish path: ``img.jpg`` in the bucket, Telegram faked, every action enabled."""
    paths = {"root": IMAGE_FOLDER, "archive": "archive", "keep": "keep", "remove": "reject"}
    return real_app_env(text_caption="One line.", env={**FEATURES, "STORAGE_PATHS": json.dumps(paths)})


@pytest.mark.parametrize("action", ACTIONS)
async def test_pub107_publish_refused_while_curating(
    publish_env: RealAppEnv, admin_asgi_client: Callable[..., httpx.AsyncClient], action: str
) -> None:
    """AC14: the image is on its way out of the folder, so a publish of it sends nothing."""
    client = admin_asgi_client()
    with _held(publish_env.s3, _write_of(action), "img.jpg") as hold:
        curation = await hold.start(_act(client, action, "img.jpg"))
        response = await client.post("/api/images/img.jpg/publish", json={"caption": "One line."})
        sent = list(publish_env.sent)
    curated = await curation

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == PUBLISH_BUSY_DETAIL
    assert sent == []
    assert curated.status_code == 200, curated.text


@pytest.mark.parametrize("query", ["", "?overwrite=true"], ids=["upload", "overwrite"])
@pytest.mark.parametrize("name", ["a.jpg", "a.png"], ids=["same-name", "same-stem"])
async def test_pub107_upload_refused_while_stem_locked(app: _App, name: str, query: str) -> None:
    """AC23: while a publish holds the stem, an upload to that name or stem writes nothing."""
    before = app.put({"b.jpg": IMAGE})

    async with _stem_lock("a.jpg"):
        response = await app.upload(name, query)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == BUSY_DETAIL
        assert app.s3.objects == before
        assert _write_calls(app.s3) == {}

    after = await app.upload(name, query)
    assert after.status_code == 200, after.text


@pytest.mark.parametrize("action", ACTIONS)
async def test_pub107_upload_refused_while_curating(app: _App, action: str) -> None:
    """AC23: keep, remove, delete and both library writes hold the same lock."""
    app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    with _held(app.s3, _write_of(action), "/a.txt" if action.endswith("delete") else "/a.jpg") as hold:
        curation = await hold.start(app.act(action, "a.jpg"))
        response = await app.upload("a.jpg", "?overwrite=true")
        puts = app.s3.calls["put_object"]
    curated = await curation

    assert response.status_code == 409, response.text
    assert response.headers.get("X-Conflict-Reason") == "busy"
    assert puts == 0
    assert curated.status_code == 200, curated.text


@pytest.mark.parametrize("step", ["head_object", "put_object"], ids=["existence-check", "write"])
async def test_pub107_upload_holds_the_lock_from_check_to_write(app: _App, step: str) -> None:
    """AC23: a second upload of the stem is refused from the first one's check until its write is done."""
    with _held(app.s3, step, "/new.jpg") as hold:
        first = await hold.start(app.upload("new.jpg"))
        second = await app.upload("new.png")
        same = await app.upload("new.jpg", "?overwrite=true")
    first_response = await first

    assert [(r.status_code, r.headers.get("X-Conflict-Reason")) for r in (second, same)] == [(409, "busy")] * 2
    assert first_response.status_code == 200, first_response.text
    assert app.files == {"new.jpg": app.picture}
    assert app.s3.calls["put_object"] == 1


# --- preview and dry run (AC15) -----------------------------------------------------------


async def test_pub107_preview_curation_touches_nothing(publish_env: RealAppEnv) -> None:
    """AC15: curation in preview or dry run makes no storage call; preview and dry publish do not archive."""
    from publisher_v2.web.dependencies import get_service

    s3 = publish_env.s3
    workflow = await get_service()._ensure_orchestrator()
    before = dict(s3.objects)
    s3.calls.clear()

    for flags in ({"preview_mode": True}, {"dry_run": True}):
        await workflow.keep_image("img.jpg", **flags)
        await workflow.remove_image("img.jpg", **flags)
        await workflow.delete_image("img.jpg", **flags)
    assert dict(s3.calls) == {}

    for flags in ({"preview_mode": True}, {"dry_publish": True}):
        result = await workflow.execute(select_filename="img.jpg", caption_override="One line.", **flags)
        assert result.archived is False
    assert (s3.calls["copy_object"], s3.calls["delete_object"]) == (0, 0)
    assert {key: s3.objects[key] for key in before} == before
    assert publish_env.sent == []

    live = await workflow.execute(select_filename="img.jpg", caption_override="One line.")
    assert live.archived is True, "the same run without the flags does archive"
    assert s3.calls["copy_object"] > 0


# --- storage faults (AC19, AC22) ----------------------------------------------------------


@pytest.mark.parametrize("error", [_denied(), _timeout()], ids=["403", "timeout"])
@pytest.mark.parametrize("action", ["library_move", "library_delete", "delete"])
async def test_pub107_library_sidecar_errors_surface(app: _App, action: str, error: Exception) -> None:
    """AC19: a refused sidecar fails the request; a move keeps both sources, a delete keeps the image."""
    app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    app.s3.faults[(_write_of(action), f"{ROOT}/a.txt")] = error

    response = await app.act(action, "a.jpg")

    if action == "delete":  # the image route keeps its own error answer; the spec fixes only the image
        assert response.status_code >= 500, response.text
        assert MARKER not in response.text
    else:
        _assert_unavailable(response)
    assert app.files == {"a.jpg": IMAGE, "a.txt": CAPTION}

    app.s3.faults.clear()
    repeated = await app.act(action, "a.jpg")
    assert repeated.status_code == 200, repeated.text


@pytest.mark.parametrize(
    ("request_", "operation", "key"),
    [
        pytest.param("upload", "put_object", "a.png", id="upload-write"),
        pytest.param("upload", "list_objects_v2", "a", id="upload-stem-listing"),
        pytest.param("library_move", "copy_object", "b.jpg", id="move-image-copy"),
        pytest.param("library_move", "delete_object", "b.jpg", id="move-image-delete"),
        pytest.param("library_move", "list_objects_v2", "b", id="move-source-listing"),
        pytest.param("library_move", "list_objects_v2", "archive/b", id="move-destination-listing"),
        pytest.param("library_delete", "list_objects_v2", "b", id="delete-listing"),
        pytest.param("library_delete", "delete_object", "b.jpg", id="delete-image"),
        pytest.param("library_delete", "list_objects_v2", "", id="known-image-listing"),
        pytest.param("list", "list_objects_v2", "", id="grid-listing"),
    ],
)
async def test_pub107_any_library_storage_error_is_503(app: _App, request_: str, operation: str, key: str) -> None:
    """AC19: any other ``StorageError`` in a library route answers 503 too, without storage text."""
    app.put({"b.jpg": IMAGE})

    def _refuse(op: str, called: str) -> None:
        # "" is a listing of the whole folder; a longer key also matches the stem listing it starts.
        wanted = f"{ROOT}/{key}"
        if op == operation and (called == wanted if not key else called.startswith(wanted)):
            raise _denied(op)

    app.s3.before = _refuse
    if request_ == "upload":
        response = await app.upload("a.png")
    elif request_ == "list":
        response = await app.client.get("/api/library/objects")
    else:
        response = await app.act(request_, "b.jpg")

    _assert_unavailable(response)
    assert app.files["b.jpg"] == IMAGE


async def test_pub107_unreadable_source_of_a_move_is_503_not_404(app: _App) -> None:
    """AC19, trap 3: a fault on the check of an image in keep must not read as "not found"."""
    before = app.put({"keep/a.jpg": IMAGE})

    def _refuse(_operation: str, key: str) -> None:
        if key.startswith(f"{ROOT}/keep"):
            raise _denied()

    app.s3.before = _refuse

    _assert_unavailable(await app.act("library_move", "a.jpg", source="keep"))
    assert app.s3.objects == before


async def test_pub107_failed_library_move_removes_own_copies(app: _App, caplog: pytest.LogCaptureFixture) -> None:
    """AC22: the failed move leaves the destination as it was, so repeating it is no conflict.

    When the clean-up itself is refused, that is logged and the answer is still 503.
    """
    before = app.put({"a.jpg": IMAGE, "a.txt": CAPTION, "archive/other.jpg": SIBLING, "archive/a-2.jpg": SIBLING})
    app.s3.faults[("copy_object", f"{ROOT}/a.txt")] = _denied("CopyObject")

    with caplog.at_level(logging.WARNING):
        _assert_unavailable(await app.act("library_move", "a.jpg"))
        assert app.s3.copied == [(f"{ROOT}/a.jpg", f"{ROOT}/archive/a.jpg")], "the image had been copied"
        assert app.s3.objects == before
        warnings_with_clean_up = len(caplog.records)
        caplog.clear()

        app.s3.faults[("delete_object", f"{ROOT}/archive/a.jpg")] = _denied("DeleteObject")
        _assert_unavailable(await app.act("library_move", "a.jpg"))
        assert len(caplog.records) > warnings_with_clean_up, "the failed removal is logged"
    assert {key: app.s3.objects[key] for key in before} == before

    app.s3.faults.clear()
    del app.s3.objects[f"{ROOT}/archive/a.jpg"]  # what the refused clean-up left
    repeated = await app.act("library_move", "a.jpg")
    assert repeated.status_code == 200, repeated.text
    assert app.files == {
        "archive/a.jpg": IMAGE,
        "archive/a.txt": CAPTION,
        "archive/other.jpg": SIBLING,
        "archive/a-2.jpg": SIBLING,
    }


@pytest.mark.parametrize("part", ["a.jpg", "a.txt"], ids=["image", "sidecar"])
async def test_pub107_copy_with_a_lost_answer_is_removed_too(app: _App, part: str) -> None:
    """AC22: a copy that took effect although every attempt timed out was also created by this request."""
    before = app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    app.s3.lost_answers[("copy_object", f"{ROOT}/{part}")] = _timeout()

    _assert_unavailable(await app.act("library_move", "a.jpg"))

    assert app.s3.objects == before
    app.s3.lost_answers.clear()
    repeated = await app.act("library_move", "a.jpg")
    assert repeated.status_code == 200, repeated.text


@pytest.mark.parametrize("effect", ["refused", "answer-lost"])
@pytest.mark.parametrize("part", ["a.jpg", "a.txt"], ids=["image", "sidecar"])
async def test_pub107_failed_source_delete_never_loses_a_file(app: _App, part: str, effect: str) -> None:
    """AC22 removes copies only before a source delete: afterwards the copy may be the only one left."""
    app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    if effect == "refused":
        app.s3.faults[("delete_object", f"{ROOT}/{part}")] = _denied("DeleteObject")
    else:
        app.s3.lost_answers[("delete_object", f"{ROOT}/{part}")] = _timeout()

    _assert_unavailable(await app.act("library_move", "a.jpg"))

    assert {IMAGE, CAPTION} <= set(app.files.values()), f"a file is lost: {app.files}"
    assert IMAGE in (app.files.get("a.jpg"), app.files.get("archive/a.jpg"))


async def test_pub107_half_done_move_names_the_complete_copy(app: _App) -> None:
    """After a refused final source delete only the destination has the caption, so the 409 must not say delete it."""
    app.put({"keep/a.jpg": IMAGE, "keep/a.txt": CAPTION})
    app.s3.faults[("delete_object", f"{ROOT}/keep/a.jpg")] = _denied("DeleteObject")
    move = {"target_folder": "root", "source_folder": "keep"}

    _assert_unavailable(await app.client.post("/api/library/objects/a.jpg/move", json=move))
    half_done = {"a.jpg": IMAGE, "a.txt": CAPTION, "keep/a.jpg": IMAGE}
    assert app.files == half_done

    app.s3.faults.clear()
    repeated = await app.client.post("/api/library/objects/a.jpg/move", json=move)

    assert repeated.status_code == 409, repeated.text
    assert repeated.headers.get("X-Conflict-Reason") == "exists"
    assert repeated.json()["detail"] == (
        "File already exists in root: a.jpg. If an earlier move failed halfway, this copy is the complete one: "
        "keep it and remove the one in keep. Otherwise delete it first to replace it."
    )
    assert app.files == half_done


async def test_pub107_clean_up_continues_after_a_refused_removal(app: _App) -> None:
    """AC22: when one copy cannot be removed, the other one still is."""
    before = app.put({"a.jpg": IMAGE, "a.txt": CAPTION})
    app.s3.lost_answers[("copy_object", f"{ROOT}/a.txt")] = _timeout()  # copied, but the request fails
    app.s3.faults[("delete_object", f"{ROOT}/archive/a.jpg")] = _denied("DeleteObject")

    _assert_unavailable(await app.act("library_move", "a.jpg"))

    assert (f"{ROOT}/a.txt", f"{ROOT}/archive/a.txt") in app.s3.copied
    assert app.files == {"a.jpg": IMAGE, "a.txt": CAPTION, "archive/a.jpg": IMAGE}
    assert {key: app.s3.objects[key] for key in before} == before


@pytest.mark.parametrize("action", ["upload", *ACTIONS])
async def test_pub107_failed_write_drops_the_cached_listing(app: _App, action: str) -> None:
    """A write can take effect although its answer was lost, so a failed one must not leave the old listing."""

    async def _listed() -> list[str]:
        response = await app.client.get("/api/images/list")
        assert response.status_code == 200, response.text
        return sorted(response.json()["filenames"])

    app.put({"a.jpg": IMAGE, "b.jpg": SIBLING})
    assert await _listed() == ["a.jpg", "b.jpg"]
    lost = ("put_object", f"{ROOT}/new.png") if action == "upload" else ("delete_object", f"{ROOT}/a.jpg")
    app.s3.lost_answers[lost] = _timeout()

    response = await (app.upload("new.png") if action == "upload" else app.act(action, "a.jpg"))

    assert response.status_code >= 500, response.text
    assert await _listed() == (["a.jpg", "b.jpg", "new.png"] if action == "upload" else ["b.jpg"])


# --- why an upload is refused (AC25) ------------------------------------------------------


@pytest.mark.parametrize("reason", ["exists", "shared_name", "busy"])
async def test_pub107_upload_conflict_names_its_reason(app: _App, reason: str) -> None:
    """AC25: each 409 of an upload carries ``X-Conflict-Reason``."""
    app.put({"a.png": IMAGE} if reason == "exists" else {"a.jpg": IMAGE})

    if reason == "busy":
        async with _stem_lock("a.jpg"):
            response = await app.upload("a.png")
    else:
        response = await app.upload("a.png")

    assert response.status_code == 409, response.text
    assert response.headers.get("X-Conflict-Reason") == reason
    detail = response.json()["detail"]
    assert isinstance(detail, str) and detail
    if reason == "exists":
        assert detail == "File already exists: a.png. Retry with ?overwrite=true to replace it."

    accepted = await app.upload("free.png")
    assert accepted.status_code == 200, accepted.text
    assert "X-Conflict-Reason" not in accepted.headers
