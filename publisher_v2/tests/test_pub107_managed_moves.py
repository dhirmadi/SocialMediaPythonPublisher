"""PUB-107: a move of managed storage never overwrites an image or caption, and can be repeated.

The real ``ManagedStorage`` (and, for the catalog, the real workflow, hooks and store) over ``CatalogS3``,
the in-memory bucket. ``archive_image`` serves the publish archive, ``move_image_with_sidecars`` Keep and
Remove, ``move_between_folders`` the library move, which refuses a taken name instead of choosing another.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from caption_pipeline_fakes import BaseDummyPublisher, make_app_config, stub_ai_service
from catalog_fakes import (
    MODEL,
    R2_ENDPOINT,
    TENANT,
    CatalogS3,
    catalog_rows,
    colour_of_bytes,
    image,
    managed_storage,
    memory_db,
    seed_row,
    sha256,
)

from publisher_v2.core.exceptions import StorageError
from publisher_v2.services.managed_storage import ManagedStorage

ROOT = "Photos"
OLD, OLD_CAPTION = b"the image that was there first", b"the first caption"
NEW, NEW_CAPTION = b"another image with the same name", b"another caption"
WAIT_S = 10.0  # bounds a wait for an event that always comes; never a pause

Move = Callable[[ManagedStorage, str], Awaitable[Any]]


async def _keep(storage: ManagedStorage, filename: str) -> Any:
    return await storage.move_image_with_sidecars(f"/{ROOT}", filename, "keep")


async def _remove(storage: ManagedStorage, filename: str) -> Any:
    # The orchestrator sends a full key prefix where standalone config has one segment.
    return await storage.move_image_with_sidecars(f"/{ROOT}", filename, f"{ROOT}/reject")


async def _archive(storage: ManagedStorage, filename: str) -> Any:
    return await storage.archive_image(f"/{ROOT}", filename, f"/{ROOT}/archive")


async def _library(storage: ManagedStorage, filename: str) -> Any:
    move: Any = getattr(storage, "move_between_folders", None)
    assert move is not None, "ManagedStorage has no move_between_folders yet"
    return await move(ROOT, f"{ROOT}/shelf", filename)


KEEP = pytest.param(_keep, f"{ROOT}/keep", id="keep")
REMOVE = pytest.param(_remove, f"{ROOT}/reject", id="remove")
ARCHIVE = pytest.param(_archive, f"{ROOT}/archive", id="archive")
LIBRARY = pytest.param(_library, f"{ROOT}/shelf", id="library")
RENAMING = [KEEP, REMOVE, ARCHIVE]  # the moves that choose a free name
ALL_MOVES = [*RENAMING, LIBRARY]


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("publisher_v2.services.managed_storage._managed_wait", lambda _state: 0.0)


def _bucket(objects: dict[str, bytes]) -> CatalogS3:
    s3 = CatalogS3()
    for key, body in objects.items():
        s3.add(key, body)
    return s3


def _denied(operation: str) -> ClientError:
    return CatalogS3.error("AccessDenied", operation, 403)


def _timeout() -> ReadTimeoutError:
    return ReadTimeoutError(endpoint_url=R2_ENDPOINT)


async def _assert_collision_gets_suffix(move: Move, target: str) -> None:
    s3 = _bucket(
        {
            f"{target}/image.jpg": OLD,
            f"{target}/image.txt": OLD_CAPTION,
            f"{ROOT}/image.jpg": NEW,
            f"{ROOT}/image.txt": NEW_CAPTION,
        }
    )

    stored = await move(managed_storage(s3), "image.jpg")

    assert s3.objects == {
        f"{target}/image.jpg": OLD,
        f"{target}/image.txt": OLD_CAPTION,
        f"{target}/image-2.jpg": NEW,
        f"{target}/image-2.txt": NEW_CAPTION,
    }
    assert stored == "image-2.jpg", "the caller must learn the stored name"


# --- the chosen name (AC1, AC2, AC3) ------------------------------------------------------


async def test_pub107_keep_collision_gets_suffix() -> None:
    """AC1: the pair already kept is byte-identical; the new pair is stored as ``image-2``."""
    await _assert_collision_gets_suffix(_keep, f"{ROOT}/keep")


@pytest.mark.parametrize(("move", "target"), [REMOVE, ARCHIVE])
async def test_pub107_remove_and_archive_collision_get_suffix(move: Move, target: str) -> None:
    """AC2: AC1 holds for the remove and the archive folder."""
    await _assert_collision_gets_suffix(move, target)


@pytest.mark.parametrize(
    "taken",
    [
        pytest.param("image.png", id="png-with-the-stem"),
        pytest.param("image.JPEG", id="upper-case-jpeg-with-the-stem"),
        pytest.param("image.txt", id="orphan-sidecar"),
    ],
)
@pytest.mark.parametrize(("move", "target"), RENAMING)
async def test_pub107_stem_or_orphan_sidecar_counts_as_taken(move: Move, target: str, taken: str) -> None:
    """AC3: an image with the same stem, or only a sidecar, also takes the name."""
    s3 = _bucket({f"{target}/{taken}": OLD, f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})

    stored = await move(managed_storage(s3), "image.jpg")

    assert s3.objects == {
        f"{target}/{taken}": OLD,
        f"{target}/image-2.jpg": NEW,
        f"{target}/image-2.txt": NEW_CAPTION,
    }
    assert stored == "image-2.jpg"


@pytest.mark.parametrize(("move", "target"), RENAMING)
@pytest.mark.parametrize("filename", ["image.jpg", "scan.JPEG", "my.photo.PNG", "image-2.jpg"])
async def test_pub107_free_name_is_kept_and_returned(move: Move, target: str, filename: str) -> None:
    """A free name does not change, and the stored name is returned."""
    stem = filename.rsplit(".", 1)[0]
    s3 = _bucket({f"{ROOT}/{filename}": NEW, f"{ROOT}/{stem}.txt": NEW_CAPTION})

    stored = await move(managed_storage(s3), filename)

    assert s3.objects == {f"{target}/{filename}": NEW, f"{target}/{stem}.txt": NEW_CAPTION}
    assert stored == filename


async def test_pub107_smallest_free_suffix_is_chosen() -> None:
    """Images and sidecars both take a suffix; the first gap is used, not the number after the last."""
    taken = ["image.jpg", "image-2.png", "image-3.txt", "image-5.jpg"]
    s3 = _bucket({**{f"{ROOT}/keep/{name}": OLD for name in taken}, f"{ROOT}/image.jpg": NEW})

    assert await _keep(managed_storage(s3), "image.jpg") == "image-4.jpg"

    assert s3.objects == {**{f"{ROOT}/keep/{name}": OLD for name in taken}, f"{ROOT}/keep/image-4.jpg": NEW}


@pytest.mark.parametrize(
    ("filename", "stored_as", "sidecar"),
    [
        ("scan.JPEG", "scan-2.JPEG", "scan-2.txt"),
        ("my.photo.jpg", "my.photo-2.jpg", "my.photo-2.txt"),
        ("image-2.png", "image-2-2.png", "image-2-2.txt"),
    ],
)
async def test_pub107_suffix_goes_before_the_extension(filename: str, stored_as: str, sidecar: str) -> None:
    """The suffix extends the whole stem and the extension keeps its case."""
    stem = filename.rsplit(".", 1)[0]
    s3 = _bucket(
        {f"{ROOT}/keep/{filename}": OLD, f"{ROOT}/{filename}": NEW, f"{ROOT}/{stem}.txt": NEW_CAPTION},
    )

    assert await _keep(managed_storage(s3), filename) == stored_as

    assert s3.objects == {
        f"{ROOT}/keep/{filename}": OLD,
        f"{ROOT}/keep/{stored_as}": NEW,
        f"{ROOT}/keep/{sidecar}": NEW_CAPTION,
    }


LOOK_ALIKES = ("image-20.jpg", "image2.jpg", "imageother.jpg", "imageother.txt", "image.old.jpg", "Image.jpg")


async def test_pub107_look_alike_names_take_nothing() -> None:
    """Names that only start like the stem, in either folder, neither take the name nor share the sidecar."""
    around = {f"{folder}/{name}": OLD for folder in (ROOT, f"{ROOT}/keep") for name in LOOK_ALIKES}
    s3 = _bucket({**around, f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})

    assert await _keep(managed_storage(s3), "image.jpg") == "image.jpg"

    assert s3.objects == {**around, f"{ROOT}/keep/image.jpg": NEW, f"{ROOT}/keep/image.txt": NEW_CAPTION}


async def test_pub107_objects_in_a_folder_named_like_the_stem_are_ignored() -> None:
    """``keep.jpg`` lists by the prefix ``Photos/keep``, which the keep folder itself also matches."""
    s3 = _bucket({f"{ROOT}/keep/keep.png": OLD, f"{ROOT}/keep.jpg": NEW, f"{ROOT}/keep.txt": NEW_CAPTION})

    assert await _archive(managed_storage(s3), "keep.jpg") == "keep.jpg"

    assert s3.objects == {
        f"{ROOT}/keep/keep.png": OLD,
        f"{ROOT}/archive/keep.jpg": NEW,
        f"{ROOT}/archive/keep.txt": NEW_CAPTION,
    }


async def test_pub107_taken_names_beyond_the_first_listing_page_count() -> None:
    """A truncated listing is read to its end, for the destination and for the source; each page is metered."""
    taken = {f"{ROOT}/keep/{name}": OLD for name in ("image-2.jpg", "image-3.png", "image.jpg", "image.txt")}
    s3 = _bucket(
        {
            **taken,
            f"{ROOT}/image-9.jpg": OLD,  # sorts before the pair, so the pair is on later pages
            f"{ROOT}/image.jpg": NEW,
            f"{ROOT}/image.png": OLD,
            f"{ROOT}/image.txt": NEW_CAPTION,
        }
    )
    s3.page_size = 1
    storage = managed_storage(s3)

    assert await _keep(storage, "image.jpg") == "image-4.jpg"

    assert s3.objects == {
        **taken,
        f"{ROOT}/keep/image-4.jpg": NEW,
        f"{ROOT}/keep/image-4.txt": NEW_CAPTION,
        f"{ROOT}/image-9.jpg": OLD,
        f"{ROOT}/image.png": OLD,
        f"{ROOT}/image.txt": NEW_CAPTION,  # shared with image.png, which is on the third page
    }
    assert s3.count("list_objects_v2") == 8, "four pages per folder"
    assert storage.drain_ops_count() == len(s3.calls)


@pytest.mark.parametrize("listing", ["source", "destination"])
@pytest.mark.parametrize(("move", "target"), ALL_MOVES)
async def test_pub107_unreadable_listing_writes_nothing(move: Move, target: str, listing: str) -> None:
    """A name is never chosen, and a sidecar never judged unshared, from a listing that failed."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION, f"{target}/image.jpg": OLD})
    before = dict(s3.objects)
    s3.fail_list[f"{ROOT if listing == 'source' else target}/image"] = _denied("ListObjectsV2")

    with pytest.raises(StorageError):
        await move(managed_storage(s3), "image.jpg")

    assert s3.writes() == []
    assert s3.objects == before


# --- failures and repeats (AC4 to AC8) ----------------------------------------------------


@pytest.mark.parametrize("error", [_denied("CopyObject"), _timeout()], ids=["403", "timeout"])
@pytest.mark.parametrize(("move", "_target"), ALL_MOVES)
async def test_pub107_sidecar_copy_error_keeps_sources(
    move: Move, _target: str, error: ClientError | ReadTimeoutError
) -> None:
    """AC4: a sidecar that cannot be copied fails the move with both sources in place."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})
    s3.fail_copy[f"{ROOT}/image.txt"] = error

    with pytest.raises(StorageError) as raised:
        await move(managed_storage(s3), "image.jpg")

    assert raised.value.__cause__ is error
    assert s3.objects[f"{ROOT}/image.jpg"] == NEW
    assert s3.objects[f"{ROOT}/image.txt"] == NEW_CAPTION


@pytest.mark.parametrize("listed", [False, True], ids=["never-had-one", "gone-after-the-listing"])
@pytest.mark.parametrize(("move", "target"), ALL_MOVES)
async def test_pub107_missing_sidecar_still_moves(move: Move, target: str, listed: bool) -> None:
    """AC5: a sidecar that does not exist (any more) is no error; the image moves."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW})
    if listed:
        s3.add(f"{ROOT}/image.txt", NEW_CAPTION)

        def _sidecar_vanishes(operation: str, _key: str) -> None:
            if operation == "copy_object":
                s3.objects.pop(f"{ROOT}/image.txt", None)

        s3.before = _sidecar_vanishes

    await move(managed_storage(s3), "image.jpg")

    assert s3.objects == {f"{target}/image.jpg": NEW}


@pytest.mark.parametrize("occupied", [False, True], ids=["name-free", "name-taken"])
@pytest.mark.parametrize("step", ["copy_sidecar", "delete_sidecar", "delete_image"])
@pytest.mark.parametrize(("move", "target"), RENAMING)
async def test_pub107_repeat_after_partial_failure_leaves_one_copy(
    move: Move, target: str, step: str, occupied: bool
) -> None:
    """AC6: repeating the move reuses the copy the failed one left, also under a suffixed name."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})
    others = {f"{target}/image.jpg": OLD, f"{target}/image.txt": OLD_CAPTION} if occupied else {}
    for key, body in others.items():
        s3.add(key, body)
    faults, key = {
        "copy_sidecar": (s3.fail_copy, f"{ROOT}/image.txt"),
        "delete_sidecar": (s3.fail_delete, f"{ROOT}/image.txt"),
        "delete_image": (s3.fail_delete, f"{ROOT}/image.jpg"),
    }[step]
    faults[key] = _denied("Operation")
    storage = managed_storage(s3)
    with pytest.raises(StorageError):
        await move(storage, "image.jpg")
    assert NEW in [body for k, body in s3.objects.items() if k.startswith(target)], "the image copy succeeded"
    faults.clear()

    stored = await move(storage, "image.jpg")

    stem = "image-2" if occupied else "image"
    assert s3.objects == {**others, f"{target}/{stem}.jpg": NEW, f"{target}/{stem}.txt": NEW_CAPTION}
    assert stored == f"{stem}.jpg"


MULTIPART_ETAG = "0123456789abcdef0123456789abcdef-3"  # pragma: allowlist secret


async def test_pub107_repeat_recognises_a_multipart_etag() -> None:
    """A multipart ETag that survives the copy is as good as an MD5 one for Resume."""
    s3 = _bucket({f"{ROOT}/image.txt": NEW_CAPTION})
    s3.add(f"{ROOT}/image.jpg", NEW, etag=MULTIPART_ETAG)
    s3.fail_copy[f"{ROOT}/image.txt"] = _denied("CopyObject")
    storage = managed_storage(s3)
    with pytest.raises(StorageError):
        await _keep(storage, "image.jpg")
    s3.fail_copy.clear()

    assert await _keep(storage, "image.jpg") == "image.jpg"

    assert s3.objects == {f"{ROOT}/keep/image.jpg": NEW, f"{ROOT}/keep/image.txt": NEW_CAPTION}


async def test_pub107_multipart_etag_changed_by_the_copy_makes_a_duplicate() -> None:
    """When the copy got a new ETag, Resume does not match: a suffixed duplicate, never an overwrite.

    Equal sizes are no fallback (spec, implementation notes).
    """
    s3 = _bucket({f"{ROOT}/image.txt": NEW_CAPTION})
    s3.add(f"{ROOT}/image.jpg", NEW, etag=MULTIPART_ETAG)
    s3.rehash_on_copy = True
    s3.fail_copy[f"{ROOT}/image.txt"] = _denied("CopyObject")
    storage = managed_storage(s3)
    with pytest.raises(StorageError):
        await _keep(storage, "image.jpg")
    s3.fail_copy.clear()

    assert await _keep(storage, "image.jpg") == "image-2.jpg"

    assert s3.objects == {
        f"{ROOT}/keep/image.jpg": NEW,
        f"{ROOT}/keep/image-2.jpg": NEW,
        f"{ROOT}/keep/image-2.txt": NEW_CAPTION,
    }


@pytest.mark.parametrize(("move", "target"), ALL_MOVES)
async def test_pub107_copies_precede_deletes(move: Move, target: str) -> None:
    """AC7: both copies, then the source sidecar, then the source image."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})

    await move(managed_storage(s3), "image.jpg")

    writes = s3.writes()
    assert sorted(writes[:2]) == [("copy_object", f"{target}/image.jpg"), ("copy_object", f"{target}/image.txt")]
    assert writes[2:] == [("delete_object", f"{ROOT}/image.txt"), ("delete_object", f"{ROOT}/image.jpg")]


@pytest.mark.parametrize(("move", "target"), ALL_MOVES)
async def test_pub107_delete_retry_is_idempotent(move: Move, target: str) -> None:
    """AC8: the final delete took effect but its answer was lost; the retried delete ends the move well."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})
    s3.lost_answers[("delete_object", f"{ROOT}/image.jpg")] = [_timeout()]

    await move(managed_storage(s3), "image.jpg")

    assert s3.objects == {f"{target}/image.jpg": NEW, f"{target}/image.txt": NEW_CAPTION}
    assert s3.count("delete_object", f"{ROOT}/image.jpg") == 2
    assert s3.count("copy_object") == 2, "only the delete is repeated, never the move"


@pytest.mark.parametrize(("move", "_target"), ALL_MOVES)
async def test_pub107_image_gone_after_the_listing_keeps_its_caption(move: Move, _target: str) -> None:
    """Not-found is tolerated for the sidecar only: without its image no caption is moved or deleted."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})

    def _image_vanishes(operation: str, _key: str) -> None:
        if operation == "copy_object":
            s3.objects.pop(f"{ROOT}/image.jpg", None)

    s3.before = _image_vanishes

    with pytest.raises(StorageError):
        await move(managed_storage(s3), "image.jpg")

    assert s3.objects == {f"{ROOT}/image.txt": NEW_CAPTION}


# --- shared sidecars (AC11, AC12) ---------------------------------------------------------


@pytest.mark.parametrize("sibling", ["a.png", "a.JPEG", "a.JPG"])
@pytest.mark.parametrize(("move", "target"), ALL_MOVES)
async def test_pub107_shared_sidecar_copied_not_removed(move: Move, target: str, sibling: str) -> None:
    """AC11: the sidecar goes along with the image and stays for the other image that uses it."""
    s3 = _bucket({f"{ROOT}/a.jpg": NEW, f"{ROOT}/{sibling}": OLD, f"{ROOT}/a.txt": NEW_CAPTION})

    await move(managed_storage(s3), "a.jpg")

    assert s3.objects == {
        f"{target}/a.jpg": NEW,
        f"{target}/a.txt": NEW_CAPTION,
        f"{ROOT}/{sibling}": OLD,
        f"{ROOT}/a.txt": NEW_CAPTION,
    }
    assert s3.count("delete_object", f"{ROOT}/a.txt") == 0


async def test_pub107_keeping_both_sharers_preserves_both_pairs() -> None:
    """The second image of a shared pair finds its stem taken in the destination."""
    s3 = _bucket({f"{ROOT}/a.jpg": NEW, f"{ROOT}/a.png": OLD, f"{ROOT}/a.txt": NEW_CAPTION})
    storage = managed_storage(s3)

    assert [await _keep(storage, "a.jpg"), await _keep(storage, "a.png")] == ["a.jpg", "a-2.png"]

    assert s3.objects == {
        f"{ROOT}/keep/a.jpg": NEW,
        f"{ROOT}/keep/a.txt": NEW_CAPTION,
        f"{ROOT}/keep/a-2.png": OLD,
        f"{ROOT}/keep/a-2.txt": NEW_CAPTION,
    }


@pytest.mark.parametrize(
    ("objects", "left", "outcome", "deletes"),
    [
        pytest.param(["a.jpg", "a.txt"], [], (True, True), ["a.txt", "a.jpg"], id="pair"),
        pytest.param(["a.jpg", "ab.png"], ["ab.png"], (True, False), None, id="no-sidecar"),
        pytest.param(["a.jpg", "a.PNG", "a.txt"], ["a.PNG", "a.txt"], (True, False), ["a.jpg"], id="shared"),
        pytest.param(["a.txt"], ["a.txt"], (False, False), [], id="image-gone"),
        pytest.param(["a.png", "a.txt"], ["a.png", "a.txt"], (False, False), [], id="only-the-sharer"),
    ],
)
async def test_pub107_delete_reports_what_it_removed(
    objects: list[str], left: list[str], outcome: tuple[bool, bool], deletes: list[str] | None
) -> None:
    """AC12, AC19: one listing decides; the sidecar goes first; an absent image deletes nothing."""
    s3 = _bucket({f"{ROOT}/{name}": NEW for name in objects})
    storage = managed_storage(s3)

    result: Any = await storage.delete_file_with_sidecar(f"/{ROOT}", "a.jpg")

    assert (getattr(result, "found", None), getattr(result, "sidecar_removed", None)) == outcome
    assert sorted(s3.objects) == sorted(f"{ROOT}/{name}" for name in left)
    if deletes is not None:
        assert [key for op, key in s3.calls if op == "delete_object"] == [f"{ROOT}/{name}" for name in deletes]
        assert storage.drain_ops_count() == len(s3.calls) == 1 + len(deletes), "one listing, then the deletes"


# --- never resumed, never the same folder (AC17, AC20) ------------------------------------


@pytest.mark.parametrize(("move", "target"), RENAMING)
async def test_pub107_same_bytes_different_caption_not_resumed(move: Move, target: str) -> None:
    """AC17: equal image bytes with another caption are not the same pair; both captions survive."""
    s3 = _bucket(
        {
            f"{target}/image.jpg": NEW,
            f"{target}/image.txt": OLD_CAPTION,
            f"{ROOT}/image.jpg": NEW,
            f"{ROOT}/image.txt": NEW_CAPTION,
        }
    )

    assert await move(managed_storage(s3), "image.jpg") == "image-2.jpg"

    assert s3.objects == {
        f"{target}/image.jpg": NEW,
        f"{target}/image.txt": OLD_CAPTION,
        f"{target}/image-2.jpg": NEW,
        f"{target}/image-2.txt": NEW_CAPTION,
    }


@pytest.mark.parametrize("stem", ["image", "image-2"], ids=["original-name", "suffixed-name"])
@pytest.mark.parametrize(("move", "target"), RENAMING)
async def test_pub107_resume_gives_no_caption_to_another_image(move: Move, target: str, stem: str) -> None:
    """Resume: a caption never lands beside another image that has the same stem and no caption."""
    there = {f"{target}/image.jpg": OLD, f"{target}/{stem}.jpg": NEW, f"{target}/{stem}.png": OLD}
    s3 = _bucket({**there, f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})
    free = {"image": "image-2", "image-2": "image-3"}[stem]

    assert await move(managed_storage(s3), "image.jpg") == f"{free}.jpg"

    assert s3.objects == {**there, f"{target}/{free}.jpg": NEW, f"{target}/{free}.txt": NEW_CAPTION}


@pytest.mark.parametrize("caption", [None, NEW_CAPTION], ids=["no-caption", "caption-already-there"])
async def test_pub107_resume_beside_another_image_when_no_caption_is_added(caption: bytes | None) -> None:
    """Resume: a shared stem alone makes no duplicate; only a caption that would be new there does."""
    there = {f"{ROOT}/keep/image.jpg": NEW, f"{ROOT}/keep/image.png": OLD}
    source = {f"{ROOT}/image.jpg": NEW}
    if caption is not None:
        there[f"{ROOT}/keep/image.txt"] = source[f"{ROOT}/image.txt"] = caption
    s3 = _bucket({**there, **source})

    assert await _keep(managed_storage(s3), "image.jpg") == "image.jpg"

    assert s3.objects == there


async def test_pub107_same_bytes_without_a_source_caption_keeps_the_stored_caption() -> None:
    """Resume: a source without a sidecar reuses the name, and the caption stored there stays."""
    s3 = _bucket(
        {
            f"{ROOT}/keep/image.jpg": NEW,
            f"{ROOT}/keep/image.txt": OLD_CAPTION,
            f"{ROOT}/image.jpg": NEW,
        }
    )

    assert await _keep(managed_storage(s3), "image.jpg") == "image.jpg"

    assert s3.objects == {f"{ROOT}/keep/image.jpg": NEW, f"{ROOT}/keep/image.txt": OLD_CAPTION}


@pytest.mark.parametrize(
    "move",
    [
        pytest.param(lambda s: s.archive_image("/Photos", "image.jpg", "Photos/"), id="archive"),
        pytest.param(lambda s: s.move_image_with_sidecars("/Photos", "image.jpg", "Photos"), id="full-prefix"),
        pytest.param(lambda s: s.move_image_with_sidecars("/Photos", "image.jpg", "/"), id="empty-segment"),
    ],
)
async def test_pub107_same_folder_move_refused(move: Callable[[ManagedStorage], Awaitable[Any]]) -> None:
    """AC20: moving a file onto itself would delete it; it is refused before any copy or delete."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})
    before = dict(s3.objects)

    with pytest.raises(StorageError):
        await move(managed_storage(s3))

    assert s3.writes() == []
    assert s3.objects == before


# --- the library move (AC10, AC18, AC22) --------------------------------------------------


@pytest.mark.parametrize(
    ("taken", "reason"),
    [
        ("image.jpg", "exists"),
        ("image.png", "shared_name"),
        ("image.JPG", "shared_name"),
        ("image.txt", "shared_name"),
    ],
)
async def test_pub107_library_move_refuses_a_taken_name(taken: str, reason: str) -> None:
    """AC10, AC18: the library move never renames; a conflict is raised before any write and names its reason."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION, f"{ROOT}/shelf/{taken}": OLD})
    before = dict(s3.objects)

    with pytest.raises(StorageError) as raised:
        await _library(managed_storage(s3), "image.jpg")

    assert type(raised.value).__name__ == "StorageConflictError"
    assert getattr(raised.value, "reason", None) == reason
    assert s3.writes() == []
    assert s3.objects == before


async def test_pub107_library_move_does_not_resume() -> None:
    """The same bytes at the destination are a conflict too (owner decision; PUB-048 AC11 stands)."""
    s3 = _bucket({f"{ROOT}/image.jpg": NEW, f"{ROOT}/shelf/image.jpg": NEW})

    with pytest.raises(StorageError) as raised:
        await _library(managed_storage(s3), "image.jpg")

    assert getattr(raised.value, "reason", None) == "exists"
    assert s3.writes() == []


async def test_pub107_library_move_ignores_look_alike_names() -> None:
    around = {f"{folder}/{name}": OLD for folder in (ROOT, f"{ROOT}/shelf") for name in LOOK_ALIKES}
    s3 = _bucket({**around, f"{ROOT}/image.jpg": NEW, f"{ROOT}/image.txt": NEW_CAPTION})

    await _library(managed_storage(s3), "image.jpg")

    assert s3.objects == {**around, f"{ROOT}/shelf/image.jpg": NEW, f"{ROOT}/shelf/image.txt": NEW_CAPTION}


async def test_pub107_names_with_stem_reads_a_fresh_listing() -> None:
    """The stem check: this stem only, images and the sidecar only, directly in the folder, every page."""
    s3 = _bucket({f"{ROOT}/{name}": OLD for name in (*LOOK_ALIKES, "image.jpg", "image.PNG", "image.txt")})
    s3.add(f"{ROOT}/image.mp4", OLD)
    s3.add(f"{ROOT}/image/image.jpg", OLD)
    s3.page_size = 1
    storage: Any = managed_storage(s3)
    names_with_stem = getattr(storage, "names_with_stem", None)
    assert names_with_stem is not None, "ManagedStorage has no names_with_stem yet"

    assert sorted(await names_with_stem(f"/{ROOT}", "image.jpeg")) == ["image.PNG", "image.jpg", "image.txt"]
    assert storage.drain_ops_count() == len(s3.calls)

    s3.add(f"{ROOT}/image.jpeg", NEW)
    assert "image.jpeg" in await names_with_stem(f"/{ROOT}", "image.jpg"), "no cached answer"


# --- concurrent moves (AC21) --------------------------------------------------------------


class _HeldCopy:
    """Holds the first ``copy_object`` of a bucket, whose thread waits until ``release`` is set."""

    def __init__(self, s3: CatalogS3) -> None:
        self.reached = threading.Event()
        self.release = threading.Event()
        s3.before = self._before

    def _before(self, operation: str, _key: str) -> None:
        if operation == "copy_object" and not self.reached.is_set():
            self.reached.set()
            self.release.wait(WAIT_S)

    async def start(self, move: Awaitable[Any]) -> asyncio.Task[Any]:
        """Start ``move`` and return once its first copy is held."""
        task = asyncio.ensure_future(move)
        assert await asyncio.to_thread(self.reached.wait, WAIT_S), "the move never copied"
        return task


@pytest.mark.parametrize("instances", ["one-instance", "two-instances"])
@pytest.mark.parametrize(("move", "target"), RENAMING)
async def test_pub107_concurrent_moves_choose_different_names(move: Move, target: str, instances: str) -> None:
    """AC21: ``image.jpg`` (which becomes ``image-2``) and ``image-2.jpg`` move at once; nothing is lost.

    The first move is held between choosing ``image-2`` and copying to it. Without a lock on the
    destination the second one finishes under that name meanwhile, and the first then overwrites it. With
    the lock it cannot finish, so the wait below runs to its short limit; that limit can only make this
    test miss a fault on a very slow machine, never fail correct code.
    """
    other, other_caption = b"the image called image-2", b"its caption"
    s3 = _bucket(
        {
            f"{target}/image.jpg": OLD,
            f"{target}/image.txt": OLD_CAPTION,
            f"{ROOT}/image.jpg": NEW,
            f"{ROOT}/image.txt": NEW_CAPTION,
            f"{ROOT}/image-2.jpg": other,
            f"{ROOT}/image-2.txt": other_caption,
        }
    )
    storage = managed_storage(s3)
    second_storage = storage if instances == "one-instance" else managed_storage(s3)
    held = _HeldCopy(s3)
    try:
        first = await held.start(move(storage, "image.jpg"))
        second = asyncio.ensure_future(move(second_storage, "image-2.jpg"))
        await asyncio.wait({second}, timeout=0.3)
    finally:
        held.release.set()
    stored = await asyncio.gather(first, second)

    pairs = {
        stem: (s3.objects.get(f"{target}/{stem}.jpg"), s3.objects.get(f"{target}/{stem}.txt"))
        for stem in ["image", *(str(name).rsplit(".", 1)[0] for name in stored)]
    }
    assert pairs["image"] == (OLD, OLD_CAPTION)
    assert sorted(pairs.values()) == sorted([(OLD, OLD_CAPTION), (NEW, NEW_CAPTION), (other, other_caption)])
    assert len(s3.objects) == 6, "each image and caption is stored once"


async def test_pub107_library_move_waits_for_a_curation_move() -> None:
    """AC21: the library move checks and copies under the same destination lock, so it sees the chosen name."""
    s3 = _bucket({f"{ROOT}/keep/image.jpg": OLD, f"{ROOT}/image.jpg": NEW, f"{ROOT}/archive/image-2.jpg": OLD_CAPTION})
    storage: Any = managed_storage(s3)
    library_move = getattr(storage, "move_between_folders", None)
    assert library_move is not None, "ManagedStorage has no move_between_folders yet"
    held = _HeldCopy(s3)
    try:
        curation = await held.start(_keep(storage, "image.jpg"))
        library = asyncio.ensure_future(library_move(f"{ROOT}/archive", f"/{ROOT}/keep", "image-2.jpg"))
        await asyncio.wait({library}, timeout=0.3)
    finally:
        held.release.set()

    assert await curation == "image-2.jpg"
    with pytest.raises(StorageError) as raised:
        await library
    assert getattr(raised.value, "reason", None) == "exists"
    assert s3.objects == {
        f"{ROOT}/keep/image.jpg": OLD,
        f"{ROOT}/keep/image-2.jpg": NEW,
        f"{ROOT}/archive/image-2.jpg": OLD_CAPTION,
    }


async def test_pub107_moves_into_different_folders_do_not_wait() -> None:
    """The lock is per destination folder: a slow Keep holds up no archive."""
    s3 = _bucket({f"{ROOT}/a.jpg": NEW, f"{ROOT}/b.jpg": OLD})
    storage = managed_storage(s3)
    held = _HeldCopy(s3)
    try:
        kept = await held.start(_keep(storage, "a.jpg"))
        assert await asyncio.wait_for(_archive(storage, "b.jpg"), WAIT_S / 2) == "b.jpg"
        assert not kept.done()
    finally:
        held.release.set()
    await kept


class _HeldCalls:
    """Holds each given ``(operation, key)`` call once, until ``release``; a copy is named by its destination.

    ``skip`` lets that many earlier calls of each through, to hold a retry.
    """

    def __init__(self, s3: CatalogS3, *calls: tuple[str, str], skip: int = 0) -> None:
        self.release = threading.Event()
        self._reached = {call: threading.Event() for call in calls}
        self._skip = dict.fromkeys(calls, skip)
        s3.before = self._before

    def _before(self, operation: str, key: str) -> None:
        reached = self._reached.get((operation, key))
        if reached is None or reached.is_set():
            return
        if self._skip[(operation, key)]:
            self._skip[(operation, key)] -= 1
            return
        reached.set()
        self.release.wait(WAIT_S)

    async def all_held(self) -> None:
        for call, reached in self._reached.items():
            assert await asyncio.to_thread(reached.wait, WAIT_S), f"{call} was never made"


async def test_pub107_library_move_locks_its_source_folder() -> None:
    """A late retry of the source delete must not hit an image that Keep stored under the freed name.

    ``keep/image-2.jpg`` moves out; its delete took effect, the answer was lost, and the retry is held.
    A Keep of ``image.jpg`` now would choose the free ``image-2``, which the retry would then delete. As
    in the test above, the short limit is only reached by correct code.
    """
    other = b"the image that leaves the keep folder"
    s3 = _bucket({f"{ROOT}/keep/image.jpg": OLD, f"{ROOT}/keep/image-2.jpg": other, f"{ROOT}/image.jpg": NEW})
    delete = ("delete_object", f"{ROOT}/keep/image-2.jpg")
    s3.lost_answers[delete] = [_timeout()]
    storage = managed_storage(s3)
    held = _HeldCalls(s3, delete, skip=1)
    try:
        library = asyncio.ensure_future(storage.move_between_folders(f"{ROOT}/keep", f"{ROOT}/shelf", "image-2.jpg"))
        await held.all_held()
        kept = asyncio.ensure_future(_keep(storage, "image.jpg"))
        await asyncio.wait({kept}, timeout=0.3)
    finally:
        held.release.set()
    await asyncio.wait_for(asyncio.gather(library, kept), WAIT_S)

    assert s3.objects == {
        f"{ROOT}/keep/image.jpg": OLD,
        f"{ROOT}/keep/image-2.jpg": NEW,
        f"{ROOT}/shelf/image-2.jpg": other,
    }


async def test_pub107_opposite_library_moves_do_not_deadlock() -> None:
    """Both folders are locked in one fixed order, whichever is the source.

    A Keep and an archive hold one folder each while the opposite moves queue up. Were each move to lock
    its source first, both would get that one and then wait for the other for ever.
    """
    names = ("keep/a.jpg", "archive/b.jpg", "c.jpg", "d.jpg")
    s3 = _bucket({f"{ROOT}/{name}": name.encode() for name in names})
    storage = managed_storage(s3)
    held = _HeldCalls(s3, ("copy_object", f"{ROOT}/keep/c.jpg"), ("copy_object", f"{ROOT}/archive/d.jpg"))
    tasks = [asyncio.ensure_future(_keep(storage, "c.jpg")), asyncio.ensure_future(_archive(storage, "d.jpg"))]
    try:
        await held.all_held()
        tasks += [
            asyncio.ensure_future(storage.move_between_folders(f"{ROOT}/keep", f"{ROOT}/archive", "a.jpg")),
            asyncio.ensure_future(storage.move_between_folders(f"{ROOT}/archive", f"{ROOT}/keep", "b.jpg")),
        ]
        await asyncio.sleep(0)  # both run up to the first lock they have to wait for
    finally:
        held.release.set()
    _done, stuck = await asyncio.wait(tasks, timeout=WAIT_S / 2)
    for task in stuck:
        task.cancel()

    assert not stuck, "the opposite moves wait for each other"
    await asyncio.gather(*tasks)
    assert s3.objects == {
        f"{ROOT}/archive/a.jpg": b"keep/a.jpg",
        f"{ROOT}/keep/b.jpg": b"archive/b.jpg",
        f"{ROOT}/keep/c.jpg": b"c.jpg",
        f"{ROOT}/archive/d.jpg": b"d.jpg",
    }


@pytest.mark.parametrize("spelling", [f"/{ROOT}/archive", f"{ROOT}/archive/"], ids=["leading", "trailing"])
async def test_pub107_folder_lock_ignores_outer_slashes(spelling: str) -> None:
    """AC21 holds when two callers spell the same folder with and without an outer slash."""
    s3 = _bucket({f"{ROOT}/archive/image.jpg": OLD, f"{ROOT}/image.jpg": NEW, f"{ROOT}/image-2.jpg": NEW_CAPTION})
    storage = managed_storage(s3)
    held = _HeldCalls(s3, ("copy_object", f"{ROOT}/archive/image-2.jpg"))
    try:
        first = asyncio.ensure_future(storage.archive_image(ROOT, "image.jpg", spelling))
        await held.all_held()
        second = asyncio.ensure_future(storage.archive_image(ROOT, "image-2.jpg", f"{ROOT}/archive"))
        await asyncio.wait({second}, timeout=0.3)
    finally:
        held.release.set()

    assert await asyncio.wait_for(asyncio.gather(first, second), WAIT_S) == ["image-2.jpg", "image-2-2.jpg"]
    assert s3.objects == {
        f"{ROOT}/archive/image.jpg": OLD,
        f"{ROOT}/archive/image-2.jpg": NEW,
        f"{ROOT}/archive/image-2-2.jpg": NEW_CAPTION,
    }


# --- what follows a move: thumbnails and the catalog (AC24) -------------------------------


async def test_pub107_thumbnail_of_the_chosen_name_is_invalidated() -> None:
    """A cached thumbnail of an earlier ``keep/image-2.jpg`` is not served for the image now stored there."""
    s3 = _bucket({f"{ROOT}/keep/image.jpg": image("green"), f"{ROOT}/keep/image-2.jpg": image("blue")})
    storage = managed_storage(s3)
    assert colour_of_bytes(await storage.get_thumbnail(f"{ROOT}/keep", "image-2.jpg")) == "blue"
    del s3.objects[f"{ROOT}/keep/image-2.jpg"]  # removed by another writer: the cached thumbnail stays
    s3.add(f"{ROOT}/image.jpg", image("red"))

    assert await _keep(storage, "image.jpg") == "image-2.jpg"

    assert colour_of_bytes(await storage.get_thumbnail(f"{ROOT}/keep", "image-2.jpg")) == "red"


@pytest.mark.parametrize("action", ["keep", "archive"])
async def test_pub107_catalog_follows_the_stored_name(action: str) -> None:
    """AC24: the moved row carries the stored name; the row that has the original name is unchanged."""
    from publisher_v2.core.workflow import WorkflowOrchestrator
    from publisher_v2.db.image_catalog_store import ImageCatalogStore
    from publisher_v2.services.catalog_hooks import CatalogHooks

    older, moved = image("blue"), image("red")
    target = f"{ROOT}/{action}"
    cfg = make_app_config(
        storage_paths={
            "image_folder": f"/{ROOT}",
            "archive_folder": "archive" if action == "keep" else f"/{ROOT}/archive",
            "folder_keep": "keep",
            "folder_remove": "reject",
        },
        content={"archive": True},
    )
    s3 = _bucket({f"{target}/image.jpg": older, f"{ROOT}/image.jpg": moved})
    async with memory_db() as factory:
        await seed_row(factory, folder=target, filename="image.jpg", body=older)
        await seed_row(factory, folder=ROOT, filename="image.jpg", body=moved)
        hooks = CatalogHooks(ImageCatalogStore(factory), TENANT, cfg.storage_paths, MODEL)
        workflow = WorkflowOrchestrator(
            cfg,
            managed_storage(s3),
            stub_ai_service(),
            [BaseDummyPublisher()],
            tenant=TENANT,
            catalog_hooks=hooks,
        )  # type: ignore[arg-type]

        if action == "keep":
            await workflow.keep_image("image.jpg")
        else:
            result = await workflow.execute(select_filename="image.jpg")
            assert result.archived is True

        rows = {(row.folder, row.filename): row.sha256 for row in await catalog_rows(factory)}
        assert rows == {(target, "image.jpg"): sha256(older), (target, "image-2.jpg"): sha256(moved)}
