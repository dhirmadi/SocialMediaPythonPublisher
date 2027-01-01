"""PUB-120 Part B: library search order, paced bulk delete, review mode after a failed load, no voice panel.

The page is the real one, served by the real app with the S3 fake. Waiting for the delete limit is
skipped with the page clock; there are no fixed waits.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Dialog, Page, Route, expect

from publisher_v2.web.routers import library

from .conftest import (
    SEED_IMAGES,
    LiveApp,
    image_key,
    jpeg_bytes,
    open_admin_page,
    open_grid,
    record_requests,
    upload_files,
)
from .test_pub110_publish_ui import _set_features
from .test_pub120_one_request_at_a_time import KEEP, _add_admin_cookie, _expect_photo, _expect_position, _open_curate
from .test_ui_behaviours import _expect_current, _wait_for_held

pytestmark = pytest.mark.e2e

FIRST, SECOND, THIRD = SEED_IMAGES
LIBRARY_LIST = re.compile(r"/api/library/objects\?")
DELETE_ONE = re.compile(r"/api/library/objects/[^/?]+$")
WINDOW_MS = 61_000


def _detail(name: str) -> re.Pattern[str]:
    return re.compile(rf"/api/images/{re.escape(name)}$")


def _tiles(page: Page) -> list[str]:
    return [str(t.get_attribute("data-filename")) for t in page.locator("#grid-container [data-filename]").all()]


def _settle(page: Page) -> None:
    """Return once the page has handled every answer it already has: a later request of its own is answered."""
    page.evaluate("() => fetch('/health/live').then((r) => r.text())")


# --- B1: the newest search wins ---------------------------------------------------------------------


@pytest.mark.parametrize("late_answer", ["result", "error", "network"])
def test_pub120b_newest_search_wins(admin_page: Page, late_answer: str) -> None:
    """B1: an older search that answers last changes nothing, whether it brings a result or an error."""
    page = admin_page
    open_grid(page)
    held: list[Route] = []
    page.route(re.compile(r"/api/library/objects\?.*q=alpha"), lambda route: held.append(route))
    with page.expect_request(re.compile(r"q=alpha")):
        page.locator("#grid-search").fill("alpha")
    _wait_for_held(page, held)

    with page.expect_response(re.compile(r"/api/library/objects\?.*q=bravo")):
        page.locator("#grid-search").fill("bravo")
    expect(page.locator("#grid-container [data-filename]")).to_have_count(1)

    event = "requestfailed" if late_answer == "network" else "requestfinished"
    with page.expect_event(event, lambda r: "q=alpha" in r.url):
        if late_answer == "result":
            held[0].continue_()
        elif late_answer == "error":
            held[0].fulfill(status=503, json={"detail": "late failure"})
        else:
            held[0].abort()
    _settle(page)
    assert _tiles(page) == [SECOND]
    expect(page.get_by_text("late failure")).to_have_count(0)
    expect(page.get_by_text("Error loading images")).to_have_count(0)


def test_pub120b_page_picked_while_the_grid_loads_stays(live_app: LiveApp, page: Page) -> None:
    """B1: the listing for Back to grid, overtaken by a page the admin picked, does not send them to page 1."""
    for n in range(25):
        live_app.s3.add(image_key(f"x-{n:02}.jpg"), jpeg_bytes())
    page.add_init_script("localStorage.setItem('pv2_grid_page_size', '10')")
    open_admin_page(live_app, page)
    open_grid(page)
    page.locator("#grid-container [data-filename]").first.click()
    expect(page.locator("#btn-keep")).to_be_enabled()
    with page.expect_response(re.compile(r"/api/images/random$")):
        _keep_here(page)
    expect(page.locator("#btn-back-to-grid")).to_be_enabled()
    held: list[Route] = []
    page.route(LIBRARY_LIST, lambda route: held.append(route), times=1)
    with page.expect_request(LIBRARY_LIST):
        page.locator("#btn-back-to-grid").click()
    _wait_for_held(page, held)

    requests = record_requests(page, "GET", re.compile(r"/api/library/objects$"))
    second: list[Route] = []
    page.route(LIBRARY_LIST, lambda route: second.append(route), times=1)
    with page.expect_request(LIBRARY_LIST):
        page.locator("#grid-pages button", has_text="3").click()
    _wait_for_held(page, second)
    with page.expect_event("requestfinished", lambda r: LIBRARY_LIST.search(r.url) is not None):
        held[0].continue_()
    _settle(page)
    second[0].continue_()
    expect(page.locator("#grid-result-count")).to_contain_text("21")
    assert len(requests) == 1


# --- B2 to B4: bulk delete --------------------------------------------------------------------------


def _start_bulk_delete(page: Page, count: int) -> None:
    open_grid(page)
    expect(page.locator("#grid-container [data-filename]")).to_have_count(count)
    page.locator("#grid-select-toggle").click()
    page.locator("#grid-select-all").click()
    page.locator("#grid-delete-selected").click()
    page.get_by_role("button", name=f"Delete {count} images").click()


def test_pub120b_large_bulk_delete_is_paced(live_app: LiveApp, page: Page) -> None:
    """B2: 23 deletes pause below the server's 20 per minute, go on by themselves, and none is refused."""
    names = [f"extra-{n:02}.jpg" for n in range(20)]
    for name in names:
        live_app.s3.add(image_key(name), jpeg_bytes())
    page.clock.install()
    open_admin_page(live_app, page)
    statuses: list[int] = []
    page.on("response", lambda r: statuses.append(r.status) if r.request.method == "DELETE" else None)

    _start_bulk_delete(page, 23)

    summary = page.locator("#delete-queue-summary")
    expect(page.locator("#delete-queue-list .uq-waiting")).to_have_count(1)
    assert len(statuses) < 20
    expect(summary).to_have_text(f"{len(statuses)}/23 done")

    sent = len(statuses)
    page.clock.fast_forward(45_000)
    _settle(page)
    assert len(statuses) == sent, "the pause was shorter than the server's minute"
    library._delete_rate_limit.clear()  # the server's minute passes together with the page's
    page.clock.fast_forward(WINDOW_MS - 45_000)
    expect(summary).to_have_text("23/23 done")
    assert statuses == [200] * 23
    assert not any(image_key(name) in live_app.s3.objects for name in [*SEED_IMAGES, *names])


def test_pub120b_refused_delete_waits_and_continues(live_app: LiveApp, page: Page) -> None:
    """B3: a 429 puts the file on hold; it is tried again without a click."""
    page.clock.install()
    open_admin_page(live_app, page)
    refusals = [429]

    def _refuse_once(route: Route) -> None:
        if refusals and route.request.method == "DELETE":
            route.fulfill(status=refusals.pop(), json={"detail": "Delete rate limit exceeded (max 20/minute)"})
        else:
            route.continue_()

    page.route(DELETE_ONE, _refuse_once)
    _start_bulk_delete(page, 3)

    expect(page.locator("#delete-queue-list .uq-waiting")).to_have_count(1)
    page.clock.fast_forward(WINDOW_MS)
    expect(page.locator("#delete-queue-summary")).to_have_text("3/3 done")


def test_pub120b_delete_refused_every_time_fails_with_retry(live_app: LiveApp, page: Page) -> None:
    """B3: after four more tries the file is marked failed, and Retry is offered."""
    page.clock.install()
    open_admin_page(live_app, page)
    for name in (SECOND, THIRD):
        live_app.s3.objects.pop(image_key(name))
    deletes = record_requests(page, "DELETE", DELETE_ONE)
    page.route(DELETE_ONE, lambda route: route.fulfill(status=429, json={"detail": "Delete rate limit exceeded"}))
    open_grid(page)
    page.locator("#grid-select-toggle").click()
    page.locator("#grid-select-all").click()
    page.locator("#grid-delete-selected").click()
    page.get_by_role("button", name="Delete 1 image").click()

    # The waits add up to more than the server's minute, so a refusal by its limit always ends.
    for tries, wait_ms in enumerate((5_000, 10_000, 20_000, 40_000), start=1):
        expect(page.locator("#delete-queue-list .uq-waiting")).to_have_count(1)
        page.clock.fast_forward(wait_ms - 3_000)
        _settle(page)
        assert len(deletes) == tries
        with page.expect_request(DELETE_ONE):
            page.clock.fast_forward(3_000)

    expect(page.get_by_role("button", name=f"Retry for {FIRST}")).to_be_visible()
    expect(page.locator("#delete-queue-list")).to_contain_text("Delete rate limit exceeded")
    assert len(deletes) == 5


def test_pub120b_retry_and_second_delete_during_a_run(admin_page: Page, live_app: LiveApp) -> None:
    """B4: Retry during a run joins that run; a second bulk delete is not started on top of it."""
    page = admin_page
    held: list[Route] = []
    first_tries = [FIRST]

    def _answer(route: Route) -> None:
        name = route.request.url.rsplit("/", 1)[-1]
        if name in first_tries:
            first_tries.remove(name)
            route.fulfill(status=503, json={"detail": "storage is busy"})
        elif name == SECOND:
            held.append(route)
        else:
            route.continue_()

    page.route(DELETE_ONE, _answer)
    _start_bulk_delete(page, 3)
    _wait_for_held(page, held)

    page.get_by_role("button", name=f"Retry for {FIRST}").click()
    page.locator("#grid-delete-selected").click()
    expect(page.get_by_role("button", name=re.compile(r"^Delete \d+ images?$"))).to_have_count(0)
    expect(page.get_by_text("Still deleting the previous selection.")).to_be_visible()

    held[0].continue_()
    expect(page.locator("#delete-queue-summary")).to_have_text("3/3 done")
    assert not any(image_key(name) in live_app.s3.objects for name in SEED_IMAGES)


def _pick(page: Page, *names: str) -> None:
    for name in names:
        page.locator(f'#grid-container [data-filename="{name}"]').click()


def test_pub120b_second_delete_during_the_grid_refresh_completes(live_app: LiveApp, page: Page) -> None:
    """B4: the first run's auto-hide does not stop a run started while the grid was still refreshing."""
    page.clock.install()
    open_admin_page(live_app, page)
    open_grid(page)
    page.locator("#grid-select-toggle").click()
    _pick(page, FIRST)
    listings: list[Route] = []
    page.route(LIBRARY_LIST, lambda route: listings.append(route))
    with page.expect_request(LIBRARY_LIST):
        page.locator("#grid-delete-selected").click()
        page.get_by_role("button", name="Delete 1 image").click()
    _wait_for_held(page, listings)

    _pick(page, SECOND, THIRD)
    held: list[Route] = []
    page.route(DELETE_ONE, lambda route: held.append(route), times=1)
    with page.expect_request(DELETE_ONE):
        page.locator("#grid-delete-selected").click()
        page.get_by_role("button", name="Delete 2 images").click()
    _wait_for_held(page, held)
    with page.expect_event("requestfinished", lambda r: LIBRARY_LIST.search(r.url) is not None):
        listings[0].continue_()
    _settle(page)
    page.clock.fast_forward(6_000)  # past the first run's auto-hide
    held[0].continue_()

    expect(page.locator("#delete-queue-summary")).to_have_text("2/2 done")
    expect(page.locator("#delete-queue")).to_be_visible()
    assert not any(image_key(name) in live_app.s3.objects for name in SEED_IMAGES)


def test_pub120b_two_dialogs_start_one_run(admin_page: Page) -> None:
    """B4: two dialogs opened by keyboard and both confirmed delete each file once."""
    page = admin_page
    deletes = record_requests(page, "DELETE", DELETE_ONE)
    held: list[Route] = []
    page.route(DELETE_ONE, lambda route: held.append(route), times=1)
    open_grid(page)
    page.locator("#grid-select-toggle").click()
    _pick(page, *SEED_IMAGES)
    page.locator("#grid-delete-selected").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    confirm = page.get_by_role("button", name="Delete 3 images")
    expect(confirm).to_have_count(2)
    with page.expect_request(DELETE_ONE):
        confirm.last.click()
    _wait_for_held(page, held)
    confirm.last.click()
    expect(page.get_by_text("Still deleting the previous selection.")).to_be_visible()

    held[0].continue_()
    expect(page.locator("#delete-queue-summary")).to_have_text("3/3 done")
    assert len(deletes) == 3


def _photos(live_app: LiveApp) -> list[str]:
    """The keys of the stored photos, without the cached thumbnails."""
    return [key for key in live_app.s3.objects if "/_thumbs/" not in key]


def _start_waiting_delete(live_app: LiveApp, page: Page, count: int = 3) -> None:
    """Bulk delete everything; the first file is refused once, so it waits and the others are queued."""
    page.clock.install()
    open_admin_page(live_app, page)
    page.route(re.compile(rf"/objects/{FIRST}$"), lambda route: route.fulfill(status=429, json={}), times=1)
    _start_bulk_delete(page, count)
    expect(page.locator("#delete-queue-list .uq-waiting")).to_have_count(1)


@pytest.mark.parametrize("left_by", ["grid-delete", "keep"])
def test_pub120b_file_handled_in_this_page_leaves_the_queue(live_app: LiveApp, page: Page, left_by: str) -> None:
    """B9: a queued file that is deleted or moved on its own leaves the queue at once; the rest is deleted."""
    _start_waiting_delete(live_app, page)
    page.locator("#grid-select-toggle").click()
    tile = page.locator(f'#grid-container [data-filename="{THIRD}"]')
    if left_by == "grid-delete":
        tile.hover()
        tile.locator("button").click()
        expect(tile).to_have_count(0)
    else:
        tile.click()
        expect(page.locator("#btn-keep")).to_be_enabled()
        with page.expect_response(KEEP):
            page.locator("#btn-keep").click()
        expect(page.locator("#btn-back-to-grid")).to_be_enabled()
        open_grid(page)
    expect(page.locator("#delete-queue-list .uq-name")).to_have_count(2)

    page.clock.fast_forward(6_000)
    expect(page.locator("#delete-queue-summary")).to_have_text("2/2 done")
    assert not any(image_key(name) in live_app.s3.objects for name in (FIRST, SECOND))


@pytest.mark.parametrize(
    ("stored", "uploaded"),
    [
        pytest.param(FIRST, FIRST, id="waiting"),
        pytest.param(THIRD, THIRD, id="queued"),
        # The server stores the composed spelling; a Mac may send the decomposed one.
        pytest.param("caf\u00e9.jpg", "cafe\u0301.jpg", id="other-spelling"),
    ],
)
@pytest.mark.parametrize("answer", ["arrives", "lost"])
def test_pub120b_replaced_photo_is_not_deleted(
    live_app: LiveApp, page: Page, stored: str, uploaded: str, answer: str
) -> None:
    """B9: a file replaced under its name is not deleted, also when the upload's answer never arrives."""
    live_app.s3.add(image_key(stored), jpeg_bytes())
    count = len(live_app.s3.objects)
    _start_waiting_delete(live_app, page, count)
    live_app.s3.objects.pop(image_key(stored))  # it left the library through another tab

    if answer == "lost":

        def _store_then_drop(route: Route) -> None:
            route.fetch()
            route.abort()

        page.route("**/api/library/upload", _store_then_drop)
    upload_files(page, uploaded)
    expect(page.locator("#upload-queue-summary")).to_have_text(
        "1/1 done" if answer == "arrives" else "0/1 done, 1 failed"
    )

    page.clock.fast_forward(6_000)
    expect(page.locator("#delete-queue-summary")).to_have_text(f"{count - 1}/{count - 1} done")
    assert _photos(live_app) == [image_key(stored)]


def test_pub120b_refused_upload_says_the_delete_was_cancelled(live_app: LiveApp, page: Page) -> None:
    """B9: uploading over a queued file is refused and takes the file out of the delete; the page says so."""
    _start_waiting_delete(live_app, page)
    upload_files(page, THIRD)
    expect(page.locator("#upload-queue-summary")).to_have_text("0/1 done, 1 failed")
    expect(page.get_by_text(f"{THIRD} was taken out of the bulk delete")).to_be_visible()

    page.clock.fast_forward(6_000)
    expect(page.locator("#delete-queue-summary")).to_have_text("2/2 done")
    assert _photos(live_app) == [image_key(THIRD)]


def test_pub120b_photo_replaced_during_its_delete_is_not_retried(live_app: LiveApp, page: Page) -> None:
    """B9: a 429 for a file that was uploaded anew while its delete was under way is not tried again."""
    page.clock.install()
    open_admin_page(live_app, page)
    held: list[Route] = []
    page.route(DELETE_ONE, lambda route: held.append(route), times=1)
    with page.expect_request(DELETE_ONE):
        _start_bulk_delete(page, 3)
    _wait_for_held(page, held)
    live_app.s3.objects.pop(image_key(FIRST))
    upload_files(page, FIRST)
    expect(page.locator("#upload-queue-summary")).to_have_text("1/1 done")

    held[0].fulfill(status=429, json={})
    expect(page.get_by_text(f"{FIRST} was taken out of the bulk delete")).to_be_visible()
    expect(page.locator("#delete-queue-summary")).to_have_text("2/2 done")
    assert _photos(live_app) == [image_key(FIRST)]


def test_pub120b_panel_closes_when_its_last_file_is_handled(live_app: LiveApp, page: Page) -> None:
    """B9: deleting the one failed file by its own button leaves no empty panel behind."""
    open_admin_page(live_app, page)
    page.route(DELETE_ONE, lambda route: route.fulfill(status=503, json={"detail": "busy"}), times=1)
    open_grid(page)
    page.locator("#grid-select-toggle").click()
    _pick(page, FIRST)
    with page.expect_response(LIBRARY_LIST):
        page.locator("#grid-delete-selected").click()
        page.get_by_role("button", name="Delete 1 image").click()
    expect(page.get_by_role("button", name=f"Retry for {FIRST}")).to_be_visible()
    page.locator("#grid-select-toggle").click()
    tile = page.locator(f'#grid-container [data-filename="{FIRST}"]')
    tile.hover()
    tile.locator("button").click()
    expect(tile).to_have_count(0)
    expect(page.locator("#delete-queue")).to_be_hidden()


def test_pub120b_leaving_during_a_delete_asks_first(live_app: LiveApp, page: Page) -> None:
    """B9: closing or reloading while files still wait to be deleted asks for confirmation; afterwards not."""
    asked: list[str] = []

    def _stay(dialog: Dialog) -> None:
        asked.append(dialog.type)
        dialog.dismiss()

    open_admin_page(live_app, page, on_dialog=_stay)
    held: list[Route] = []
    page.route(DELETE_ONE, lambda route: held.append(route), times=1)
    with page.expect_request(DELETE_ONE):
        _start_bulk_delete(page, 3)
    _wait_for_held(page, held)
    with page.expect_event("dialog"):
        page.evaluate("() => { setTimeout(() => location.reload(), 0); }")
    assert asked == ["beforeunload"]

    held[0].continue_()
    expect(page.locator("#delete-queue-summary")).to_have_text("3/3 done")
    page.reload()
    assert asked == ["beforeunload"]


def test_pub120b_uploads_are_still_paced(live_app: LiveApp, page: Page) -> None:
    """Guard: uploads share the waiting code; 10 files pause below the server's limit, then finish."""
    page.clock.install()
    open_admin_page(live_app, page)
    open_grid(page)
    statuses: list[int] = []
    page.on("response", lambda r: statuses.append(r.status) if r.url.endswith("/upload") else None)
    upload_files(page, *(f"new-{n}.jpg" for n in range(10)))
    expect(page.locator("#upload-queue-list .uq-waiting")).to_have_count(1)
    assert len(statuses) == 8

    library._upload_rate_limit.clear()
    page.clock.fast_forward(WINDOW_MS)
    expect(page.locator("#upload-queue-summary")).to_have_text("10/10 done")
    assert statuses == [200] * 10


# --- B5 to B7: review mode --------------------------------------------------------------------------


def _fail_once(page: Page, name: str, status: int) -> None:
    page.route(_detail(name), lambda route: route.fulfill(status=status, json={"detail": "no"}), times=1)


@pytest.mark.parametrize("button", ["#btn-next", "#btn-prev"])
def test_pub120b_failed_move_keeps_the_position(live_app: LiveApp, page: Page, button: str) -> None:
    """B5: a load that fails leaves the position; the same button then brings that same image."""
    _open_curate(live_app, page)
    here, position = FIRST, "1 / 3"
    if button == "#btn-prev":
        for position in ("2 / 3", "3 / 3"):  # noqa: B007 - the last position is used below
            page.locator("#btn-next").click()
            _expect_position(page, position)
        here = THIRD
    _fail_once(page, SECOND, 503)

    page.locator(button).click()
    expect(page.locator("#status")).to_have_text(f"Error loading {SECOND}")
    _expect_position(page, position)
    _expect_current(page, here)

    page.locator(button).click()
    _expect_position(page, "2 / 3")
    _expect_current(page, SECOND)


@pytest.mark.parametrize("button", ["#btn-next", "#btn-prev"])
def test_pub120b_missing_image_leaves_the_list(live_app: LiveApp, page: Page, button: str) -> None:
    """B6: an image that is gone is dropped and the one after it in that direction is shown."""
    _open_curate(live_app, page)
    target, position = THIRD, "2 / 2"
    if button == "#btn-prev":
        for reached in ("2 / 3", "3 / 3"):
            page.locator("#btn-next").click()
            _expect_position(page, reached)
        target, position = FIRST, "1 / 2"
    _fail_once(page, SECOND, 404)

    page.locator(button).click()
    _expect_position(page, position)
    _expect_current(page, target)


def _keep_here(page: Page) -> None:
    page.route(KEEP, lambda route: route.fulfill(json={"filename": "x", "destination_folder": "keep"}))
    page.locator("#btn-keep").click()


def test_pub120b_failed_load_after_keep_is_not_skipped(live_app: LiveApp, page: Page) -> None:
    """B7: when the image after a Keep fails to load, Next brings that image, not the one behind it."""
    _open_curate(live_app, page)
    _fail_once(page, SECOND, 503)
    _keep_here(page)
    expect(page.locator("#btn-next")).to_be_enabled()

    page.locator("#btn-next").click()
    _expect_position(page, "1 / 2")
    _expect_current(page, SECOND)


def test_pub120b_previous_after_a_failed_keep_skips_nothing(live_app: LiveApp, page: Page) -> None:
    """B7: when the image after a Keep fails to load, Previous brings the one just before the kept image."""
    _open_curate(live_app, page)
    page.locator("#btn-next").click()
    _expect_position(page, "2 / 3")
    _fail_once(page, THIRD, 503)
    _keep_here(page)
    expect(page.locator("#status")).to_have_text(f"Error loading {THIRD}")
    expect(page.locator("#btn-prev")).to_be_enabled()

    page.locator("#btn-prev").click()
    _expect_position(page, "1 / 2")
    _expect_current(page, FIRST)


def test_pub120b_everything_missing_does_not_empty_the_list(live_app: LiveApp, page: Page) -> None:
    """B6: 404 for everything is a server problem; one press gives up after five images."""
    for n in range(10):
        live_app.s3.add(image_key(f"x-{n:02}.jpg"), jpeg_bytes())
    _set_features(page, publish_enabled=False)
    _add_admin_cookie(live_app, page)
    page.goto(f"{live_app.base_url}/")
    _expect_position(page, "1 / 13")
    expect(page.locator("#btn-next")).to_be_enabled()
    images = re.compile(r"/api/images/[^/]+\.jpg$")
    page.route(images, lambda route: route.fulfill(status=404, json={"detail": "Not Found"}))
    requests = record_requests(page, "GET", images)
    page.locator("#btn-next").click()
    _expect_position(page, "1 / 8")
    expect(page.locator("#btn-next")).to_be_enabled()
    assert len(requests) == 5


def test_pub120b_keep_on_the_last_image_goes_back_one(live_app: LiveApp, page: Page) -> None:
    """B7 (guard): after the last image is kept, the one before it is shown; after the only one, none is."""
    _open_curate(live_app, page)
    for reached in ("2 / 3", "3 / 3"):
        page.locator("#btn-next").click()
        _expect_position(page, reached)
    _keep_here(page)
    _expect_position(page, "2 / 2")
    _expect_current(page, SECOND)
    page.locator("#btn-keep").click()
    _expect_position(page, "1 / 1")
    _expect_photo(page, FIRST)
    expect(page.locator("#btn-keep")).to_be_enabled()
    page.locator("#btn-keep").click()
    expect(page.get_by_text("No images left.")).to_be_visible()
    page.locator("#btn-keep").click()
    expect(page.locator("#status")).to_have_text("No image selected.")


def test_pub120b_keep_with_an_empty_list_loads_another_image(live_app: LiveApp, page: Page) -> None:
    """B7 (guard): photos that arrived after the list ran out are not reported as "No images left."."""
    _open_curate(live_app, page)
    for left in ("1 / 2", "1 / 1"):
        page.locator("#btn-keep").click()
        _expect_position(page, left)
        expect(page.locator("#btn-keep")).to_be_enabled()
    page.locator("#btn-keep").click()
    expect(page.get_by_text("No images left.")).to_be_visible()
    for name in ("new-1.jpg", "new-2.jpg"):
        live_app.s3.add(image_key(name), jpeg_bytes())
    open_grid(page)
    _pick(page, "new-1.jpg")
    expect(page.locator("#btn-keep")).to_be_enabled()
    page.locator("#btn-keep").click()
    _expect_current(page, "new-2.jpg")


# --- B8: no voice profile panel ---------------------------------------------------------------------


@pytest.mark.parametrize("signed_in", [True, False])
def test_pub120b_page_has_no_voice_panel(live_app: LiveApp, page: Page, signed_in: bool) -> None:
    """B8: the page neither asks for the voice profile nor carries the panel that was never shown."""
    voice = record_requests(page, "GET", re.compile(r"/api/config/voice-profile$"))
    if signed_in:
        open_admin_page(live_app, page)
    else:
        page.goto(f"{live_app.base_url}/")
        expect(page.locator("#btn-login-cta")).to_be_visible()
    assert voice == []
    expect(page.locator("#panel-voice-profile")).to_have_count(0)
