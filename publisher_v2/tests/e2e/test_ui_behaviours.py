"""Admin UI behaviours that lost their only (source-grep) test in PUB-084 wave 3 (PUB-085, #305).

Each flow drives the real app in a headless browser, the same harness as ``test_admin_flows.py``.
Every wait is on DOM state or network traffic, never a fixed sleep. Server behaviour comes from the
real app, except where a test says it answers a request in the browser with ``page.route``.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Dialog, Page, Request, Route, expect
from playwright.sync_api import Error as PlaywrightError

from .conftest import (
    SEED_IMAGES,
    LiveApp,
    fail_existence_check,
    held_uploads,
    image_key,
    jpeg_bytes,
    open_admin_page,
    open_grid,
    record_requests,
    upload_files,
)

pytestmark = pytest.mark.e2e

LIBRARY_LIST = re.compile(r"/api/library/objects$")
UPLOAD_URL = "/api/library/upload"
GRID_TILES = "#grid-container [data-filename]"
# The client's first 429 backoff (RETRY_BACKOFF_MS in index.html).
RETRY_BACKOFF_MS = 5_000
# How long an all-done upload queue stays on screen (AUTO_HIDE_DELAY_MS in index.html).
AUTO_HIDE_DELAY_MS = 5_000
# Short, so a missing dialog or close fails in seconds rather than after the 30 s default.
_EVENT_TIMEOUT_MS = 5_000


def _query(request: Request) -> dict[str, list[str]]:
    return parse_qs(urlsplit(request.url).query)


def _current_filename(page: Page) -> str:
    """The image the detail view shows, read from its "File:" line."""
    details = page.locator("#details")
    expect(details).to_contain_text("File: ")
    match = re.search(r"File: (\S+)", details.inner_text())
    assert match, f"no file name in the details panel: {details.inner_text()!r}"
    return match.group(1)


def _expect_current(page: Page, name: str) -> None:
    """Wait until the detail view shows ``name`` on its "File:" line.

    The image's own response arrives before the page has rendered it: until then the details panel
    still names the previous image, so a one-shot read races the page.
    """
    file_line = page.locator("#details > div").filter(has=page.locator("strong", has_text="File:"))
    expect(file_line).to_have_text(f"File: {name}")
    assert _current_filename(page) == name


# --- GH-59: back to grid ----------------------------------------------------------------------------


def test_back_to_grid_opens_the_page_holding_the_current_image(admin_page: Page, live_app: LiveApp) -> None:
    """GH-59: Back to grid asks the server for the current image's page and opens on it.

    Thirty fillers sorting before every seeded name are added after the page loaded, so the current
    (random, seeded) image sits on page 2 of 25 while the grid's own offset is still page 1.
    """
    page = admin_page
    current = _current_filename(page)
    assert current in SEED_IMAGES
    fillers = [f"a{i:02d}.jpg" for i in range(30)]
    for name in fillers:
        live_app.s3.add(image_key(name), jpeg_bytes())
    total = len(fillers) + len(SEED_IMAGES)
    lists = record_requests(page, "GET", LIBRARY_LIST)

    open_grid(page)

    assert len(lists) == 1, f"opening the grid listed {len(lists)} times"
    assert _query(lists[0]).get("anchor_key") == [current]
    expect(page.locator(f'#grid-container [data-filename="{current}"]')).to_have_class(re.compile(r"\bcurrent\b"))
    expect(page.locator("#grid-result-count")).to_have_text(f"Showing 26–{total} of {total}")
    expect(page.locator("#grid-pages button.active")).to_have_text("2")


def test_back_to_grid_falls_back_when_the_page_is_empty(live_app: LiveApp, page: Page) -> None:
    """GH-59: when the grid's last page is gone and the current image with it, the grid opens on page 1.

    30 images (page 2 holds five); the operator opens charlie.jpg from page 2, then another writer
    deletes all but three images, charlie.jpg included. Back to grid finds no anchor, gets an empty
    page 2, and must fall back to page 1 rather than show "No images found".

    The start-up image is random (any of the 30), so the grid may first open on either page; the
    flow clicks page 2 and charlie.jpg's tile itself and waits for the detail view to show it.
    """
    fillers = [f"b{i:02d}.jpg" for i in range(27)]
    for name in fillers:
        live_app.s3.add(image_key(name), jpeg_bytes())
    page = open_admin_page(live_app, page)
    open_grid(page)
    with page.expect_response(lambda r: "/api/library/objects" in r.url and r.ok):
        page.locator("#grid-pages button", has_text=re.compile(r"^2$")).click()
    expect(page.locator("#grid-result-count")).to_have_text("Showing 26–30 of 30")
    with page.expect_response(lambda r: r.url.split("?", 1)[0].endswith("/api/images/charlie.jpg") and r.ok):
        page.locator('#grid-container [data-filename="charlie.jpg"]').click()
    expect(page.locator("#panel-grid")).to_be_hidden()
    _expect_current(page, "charlie.jpg")

    survivors = {image_key(name) for name in ("alpha.jpg", "b00.jpg", "b01.jpg")}
    for key in [key for key in live_app.s3.objects if key not in survivors]:
        del live_app.s3.objects[key]
    lists = record_requests(page, "GET", LIBRARY_LIST)

    page.locator("#btn-back-to-grid").click()

    expect(page.locator(GRID_TILES)).to_have_count(3)
    expect(page.locator("#grid-result-count")).to_have_text("Showing 1–3 of 3")
    expect(page.locator("#grid-empty")).to_be_hidden()
    assert [(_query(r).get("offset"), _query(r).get("anchor_key")) for r in lists] == [
        (["25"], ["charlie.jpg"]),
        (["0"], None),
    ]


# --- PUB-044 / PUB-042: page size ------------------------------------------------------------------


def test_page_size_is_remembered_across_reloads(admin_page: Page, live_app: LiveApp) -> None:
    """PUB-044: the chosen page size survives a reload (localStorage) and is what the grid asks for.

    Back to grid opens the current image's page, and the reload shows a random image: one the page
    names, whose page of ten the test works out from the name order the grid sorts by.
    """
    page = admin_page
    fillers = [f"d{i:02d}.jpg" for i in range(12)]
    for name in fillers:
        live_app.s3.add(image_key(name), jpeg_bytes())
    names = sorted([*SEED_IMAGES, *fillers])
    total = len(names)
    open_grid(page)
    expect(page.locator("#grid-result-count")).to_have_text(f"Showing 1–{total} of {total}")

    with page.expect_request(lambda r: LIBRARY_LIST.search(r.url.split("?", 1)[0]) is not None) as changed:
        page.locator("#grid-page-size").select_option("10")
    assert _query(changed.value).get("limit") == ["10"]
    expect(page.locator("#grid-result-count")).to_have_text(f"Showing 1–10 of {total}")

    with page.expect_response(lambda r: "/api/images/random" in r.url and r.ok):
        page.reload()
    expect(page.locator("#btn-keep")).to_be_enabled()
    current = _current_filename(page)
    first = names.index(current) // 10 * 10
    page_names = names[first : first + 10]
    lists = record_requests(page, "GET", LIBRARY_LIST)
    open_grid(page)

    expect(page.locator("#grid-page-size")).to_have_value("10")
    assert [_query(r).get("limit") for r in lists] == [["10"]]
    expect(page.locator("#grid-result-count")).to_have_text(f"Showing {first + 1}–{first + len(page_names)} of {total}")
    expect(page.locator(GRID_TILES)).to_have_count(len(page_names))


def test_page_size_control_is_locked_while_uploading(admin_page: Page, live_app: LiveApp) -> None:
    """PUB-042: the page-size select is disabled while an upload runs, and keeps its value after."""
    page = admin_page
    page_size = page.locator("#grid-page-size")
    open_grid(page)
    expect(page_size).to_be_enabled()
    with page.expect_response(lambda r: "/api/library/objects" in r.url and r.ok):
        page_size.select_option("10")

    with held_uploads(live_app):
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "delta.jpg")
        expect(page.locator("#upload-queue-status")).to_be_visible()
        expect(page_size).to_be_disabled()

    expect(page.locator("#upload-queue-summary")).to_have_text("1/1 done")
    expect(page_size).to_be_enabled()
    expect(page_size).to_have_value("10")


# --- PUB-036 / GH-60: the upload queue --------------------------------------------------------------


def test_rate_limited_upload_waits_and_retries(live_app: LiveApp, page: Page) -> None:
    """GH-60: a 429 puts the file in the waiting state; after the backoff it is sent again and completes.

    The 429 is answered in the browser (``page.route``, first upload request only): the app's own
    limiter keeps a 60 s window, longer than the client's backoff, so a real 429 would be answered
    again on every retry. Later requests go through to the real app. The page's clock is Playwright's,
    so the test jumps the backoff instead of waiting it out.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    answered_429: list[int] = []

    def _limit_first(route: Route) -> None:
        if not answered_429:
            answered_429.append(429)
            route.fulfill(status=429, content_type="application/json", body=json.dumps({"detail": "Slow down"}))
        else:
            route.continue_()

    page.route(f"**{UPLOAD_URL}", _limit_first)
    open_grid(page)
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 429):
        upload_files(page, "delta.jpg")

    row = page.locator("#upload-queue-list .upload-queue-item")
    expect(row).to_have_count(1)
    expect(row).to_have_class(re.compile(r"\buq-waiting\b"))
    expect(row.locator(".uq-name")).to_have_text("delta.jpg (rate limited…)")
    expect(page.locator("#upload-queue-status")).to_be_visible()
    assert len(uploads) == 1
    assert image_key("delta.jpg") not in live_app.s3.objects

    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.ok):
        page.clock.fast_forward(RETRY_BACKOFF_MS)

    expect(page.locator("#upload-queue-summary")).to_have_text("1/1 done")
    expect(row).to_have_class(re.compile(r"\buq-done\b"))
    expect(page.locator("#upload-queue-status")).to_be_hidden()
    assert len(uploads) == 2
    assert image_key("delta.jpg") in live_app.s3.objects


def test_enqueuing_clears_finished_queue_entries(live_app: LiveApp, page: Page) -> None:
    """GH-60, PUB-085 AC6: picking new files drops every finished entry, so the queue shows only the new batch.

    Spec change (owner decision 2026-09-28): this flow first pinned that a failed entry survived the
    next pick, keeping its Retry button. The owner ruled that a defect: completed and failed entries
    are both cleared, and the summary counts only the new batch.

    The failure is the real app's: alpha.jpg already exists, so its upload is refused with 409. Since
    PUB-136 such a row offers no Retry, because retrying can never succeed.
    A batch with a failure never auto-hides, so the queue is still on screen for the second pick.
    The second batch succeeds, which arms the auto-hide timer; the page clock is paused before that
    pick so the timer cannot empty the queue under the assertions, then jumped to show it firing.
    The jump waits for the dismiss button, the final render, so the timer is armed before the clock moves.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    queue = page.locator("#upload-queue")
    names = page.locator("#upload-queue-list .uq-name")
    summary = page.locator("#upload-queue-summary")
    dismiss = page.locator("#upload-queue-dismiss")
    open_grid(page)

    upload_files(page, "delta.jpg", "alpha.jpg")
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(names).to_have_text(["delta.jpg", "alpha.jpg"])
    expect(page.locator("#upload-queue-list .uq-failed .uq-name")).to_have_text(["alpha.jpg"])
    expect(page.get_by_role("button", name=re.compile(r"^Retry for "))).to_have_count(0)

    page.clock.pause_at(page.evaluate("Date.now()") + 1)
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.ok):
        upload_files(page, "echo.jpg")

    expect(names).to_have_text(["echo.jpg"])
    expect(page.get_by_role("button", name=re.compile(r"^Retry for "))).to_have_count(0)
    expect(summary).to_have_text("1/1 done")
    expect(queue).to_be_visible()
    assert image_key("echo.jpg") in live_app.s3.objects

    # With no stale failure left, the new, all-done batch auto-hides like any other.
    expect(dismiss).to_be_visible()  # the final render; the auto-hide timer is armed right after it
    page.clock.fast_forward(AUTO_HIDE_DELAY_MS)
    expect(queue).to_be_hidden()


def test_enqueuing_mid_upload_keeps_in_flight_entries(live_app: LiveApp, page: Page) -> None:
    """PUB-085 AC6: picking files while an upload runs keeps the in-flight entry; the new file queues after it.

    Only finished entries are cleared on enqueue. ``held_uploads`` keeps delta.jpg's S3 put open, so
    delta.jpg is still uploading when echo.jpg is picked. The page clock is paused before the pick so
    the all-done auto-hide cannot empty the queue under the final assertions.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    rows = page.locator("#upload-queue-list .upload-queue-item")
    names = page.locator("#upload-queue-list .uq-name")
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)

    with held_uploads(live_app) as release:
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "delta.jpg")
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))

        upload_files(page, "echo.jpg")

        expect(names).to_have_text(["delta.jpg", "echo.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))
        expect(rows.nth(1)).to_have_class(re.compile(r"\buq-queued\b"))
        assert image_key("delta.jpg") not in live_app.s3.objects

        with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.ok):
            release.set()

    expect(page.locator("#upload-queue-summary")).to_have_text("2/2 done")
    expect(names).to_have_text(["delta.jpg", "echo.jpg"])
    expect(rows).to_have_class([re.compile(r"\buq-done\b"), re.compile(r"\buq-done\b")])
    assert image_key("delta.jpg") in live_app.s3.objects
    assert image_key("echo.jpg") in live_app.s3.objects


def test_enqueuing_mid_upload_after_a_failure_sends_every_file(
    live_app: LiveApp, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PUB-085 AC6: clearing a failed entry that sits before the running upload must not skip the next file.

    alpha.jpg fails first (the real app's 409: it already exists); delta.jpg's S3 put is then held
    (``held_uploads``), and echo.jpg is picked while delta.jpg uploads. Clearing alpha.jpg shifts the
    entries left under the running queue loop; a loop that walks array positions then steps past
    echo.jpg, which stays queued and is never sent. Every file must be sent exactly once. The page
    clock is paused so the all-done auto-hide cannot empty the queue under the final assertions.

    The browser does not expose an XHR file body, so "sent once per file" is counted at the S3
    boundary (puts per key) plus the total number of upload POSTs (alpha.jpg's 409 never reaches S3).
    """
    puts: Counter[str] = Counter()
    real_put = live_app.s3.put_object

    def _counting_put(**kwargs: Any) -> dict[str, Any]:
        puts[kwargs["Key"]] += 1
        return real_put(**kwargs)

    monkeypatch.setattr(live_app.s3, "put_object", _counting_put)
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    rows = page.locator("#upload-queue-list .upload-queue-item")
    names = page.locator("#upload-queue-list .uq-name")
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)

    with held_uploads(live_app) as release:
        upload_files(page, "alpha.jpg", "delta.jpg")
        expect(names).to_have_text(["alpha.jpg", "delta.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-failed\b"))
        expect(rows.nth(1)).to_have_class(re.compile(r"\buq-uploading\b"))

        upload_files(page, "echo.jpg")

        expect(names).to_have_text(["delta.jpg", "echo.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))
        expect(rows.nth(1)).to_have_class(re.compile(r"\buq-queued\b"))
        release.set()

    expect(page.locator("#upload-queue-summary")).to_have_text("2/2 done")
    expect(names).to_have_text(["delta.jpg", "echo.jpg"])
    expect(rows).to_have_class([re.compile(r"\buq-done\b"), re.compile(r"\buq-done\b")])
    assert len(uploads) == 3  # alpha.jpg (409), delta.jpg, echo.jpg: no file skipped, none sent twice
    assert puts[image_key("delta.jpg")] == 1
    assert puts[image_key("echo.jpg")] == 1
    assert puts[image_key("alpha.jpg")] == 0
    assert image_key("delta.jpg") in live_app.s3.objects
    assert image_key("echo.jpg") in live_app.s3.objects


def test_auto_hide_never_drops_a_batch_enqueued_after_a_clean_one(
    live_app: LiveApp, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PUB-085 AC6: the auto-hide armed by a clean batch must not empty or hide a batch picked within its delay.

    delta.jpg uploads cleanly, which arms the all-done auto-hide timer (the final render shows the
    dismiss button, then the timer is set). Within the delay, echo.jpg and foxtrot.jpg are picked and
    echo.jpg's S3 put is held (``held_uploads``); the page clock then jumps past delta.jpg's delay
    while echo.jpg is still uploading. Picking the new batch must cancel that pending auto-hide: this
    flow pins the cancel-on-enqueue path. (A guard inside the timer callback alone would also pass
    here; the timer armed while another batch already runs is pinned by
    ``test_auto_hide_never_drops_a_batch_picked_during_the_grid_refresh``.) A timer left armed that
    empties the queue stops the running loop on the emptied array: foxtrot.jpg is never sent and the
    panel vanishes. The batch must finish, and the panel hide only after its own clean finish plus
    its own delay.

    Sends are counted at the S3 boundary (puts per key) plus the number of upload POSTs.
    """
    puts: Counter[str] = Counter()
    real_put = live_app.s3.put_object

    def _counting_put(**kwargs: Any) -> dict[str, Any]:
        puts[kwargs["Key"]] += 1
        return real_put(**kwargs)

    monkeypatch.setattr(live_app.s3, "put_object", _counting_put)
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    queue = page.locator("#upload-queue")
    dismiss = page.locator("#upload-queue-dismiss")
    summary = page.locator("#upload-queue-summary")
    rows = page.locator("#upload-queue-list .upload-queue-item")
    names = page.locator("#upload-queue-list .uq-name")
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)

    upload_files(page, "delta.jpg")
    expect(summary).to_have_text("1/1 done")
    expect(dismiss).to_be_visible()  # the final render; the auto-hide timer is armed right after it
    assert len(uploads) == 1

    with held_uploads(live_app) as release:
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "echo.jpg", "foxtrot.jpg")
        expect(names).to_have_text(["echo.jpg", "foxtrot.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))

        # delta.jpg's auto-hide delay elapses while echo.jpg is still uploading.
        page.clock.fast_forward(AUTO_HIDE_DELAY_MS)

        expect(queue).to_be_visible()
        expect(names).to_have_text(["echo.jpg", "foxtrot.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))
        expect(rows.nth(1)).to_have_class(re.compile(r"\buq-queued\b"))
        release.set()

        expect(summary).to_have_text("2/2 done")

    expect(dismiss).to_be_visible()  # batch 2's final render: its own auto-hide timer is armed now
    expect(names).to_have_text(["echo.jpg", "foxtrot.jpg"])
    expect(rows).to_have_class([re.compile(r"\buq-done\b"), re.compile(r"\buq-done\b")])
    assert len(uploads) == 3  # delta.jpg, echo.jpg, foxtrot.jpg: nothing dropped, nothing sent twice
    assert puts[image_key("delta.jpg")] == 1
    assert puts[image_key("echo.jpg")] == 1
    assert puts[image_key("foxtrot.jpg")] == 1
    assert image_key("foxtrot.jpg") in live_app.s3.objects

    # The clean second batch hides on its own delay, not before.
    page.clock.fast_forward(AUTO_HIDE_DELAY_MS - 1)
    expect(queue).to_be_visible()
    page.clock.fast_forward(1)
    expect(queue).to_be_hidden()


def _wait_for_held(page: Page, held: list[Route]) -> None:
    """Let Playwright dispatch pending route events until ``held`` has captured a route (bounded)."""
    for _ in range(200):
        if held:
            return
        page.evaluate("() => 0")
    raise AssertionError("the grid listing request was never intercepted")


def test_auto_hide_never_drops_a_batch_picked_during_the_grid_refresh(live_app: LiveApp, page: Page) -> None:
    """PUB-085 AC6: a clean batch finishing while another batch runs must not arm an auto-hide over it.

    The queue loop releases its lock before it refreshes the grid, so files can be picked while a
    finished batch still waits on that refresh; they start a second loop. The first loop must not
    then arm its all-done auto-hide: the second batch is running, and if it finishes with a failure
    inside the delay, a stale timer empties the queue and hides the panel, losing the failed entry
    and its Retry button.

    delta.jpg uploads cleanly; its grid refresh (the library listing) is held in the browser
    (``page.route``). echo.jpg (S3 put held, ``held_uploads``) and alpha.jpg (its upload fails) are
    picked, then the listing is released: the first loop finishes (delta.jpg's tile appears) while
    echo.jpg still uploads. echo.jpg is then released and alpha.jpg fails. The page clock is paused
    throughout and jumped past the delay at the end.

    alpha.jpg's failure is a real 503, S3 refusing the existence check (``fail_existence_check``), not a
    409 for an existing file: since PUB-136 a 409 row has no Retry button, and this flow clicks it.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    queue = page.locator("#upload-queue")
    dismiss = page.locator("#upload-queue-dismiss")
    summary = page.locator("#upload-queue-summary")
    rows = page.locator("#upload-queue-list .upload-queue-item")
    names = page.locator("#upload-queue-list .uq-name")
    retry_alpha = page.get_by_role("button", name="Retry for alpha.jpg")
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)
    fail_existence_check(live_app, "alpha.jpg")

    hold_next_listing: list[bool] = []
    held: list[Route] = []

    def _hold_listing(route: Route) -> None:
        if hold_next_listing:
            hold_next_listing.clear()
            held.append(route)
        else:
            route.continue_()

    page.route(re.compile(r"/api/library/objects(\?|$)"), _hold_listing)
    hold_next_listing.append(True)
    with page.expect_request(lambda r: r.method == "GET" and LIBRARY_LIST.search(r.url.split("?", 1)[0]) is not None):
        upload_files(page, "delta.jpg")
    expect(summary).to_have_text("1/1 done")
    _wait_for_held(page, held)
    assert len(uploads) == 1

    with held_uploads(live_app) as release:
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "echo.jpg", "alpha.jpg")
        expect(names).to_have_text(["echo.jpg", "alpha.jpg"])
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))

        # delta.jpg's loop finishes its grid refresh while echo.jpg is still uploading.
        held.pop().continue_()
        expect(page.locator('#grid-container [data-filename="delta.jpg"]')).to_be_visible()
        expect(rows.nth(0)).to_have_class(re.compile(r"\buq-uploading\b"))

        with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503):
            release.set()

    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(page.get_by_text("1 upload(s) failed: alpha.jpg")).to_have_count(1)
    expect(dismiss).to_be_visible()  # the second batch's final render
    assert len(uploads) == 3

    page.clock.fast_forward(AUTO_HIDE_DELAY_MS + 1)

    expect(queue).to_be_visible()
    expect(names).to_have_text(["echo.jpg", "alpha.jpg"])
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(retry_alpha).to_be_visible()
    failed_toasts = page.get_by_text("1 upload(s) failed: alpha.jpg")
    toasts_before = failed_toasts.count()
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503, timeout=_EVENT_TIMEOUT_MS):
        retry_alpha.click()
    expect(failed_toasts).to_have_count(toasts_before + 1)  # the retry's batch has finished
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(dismiss).to_be_visible()
    assert len(uploads) == 4  # delta.jpg, echo.jpg, alpha.jpg, and alpha.jpg's one retry


def test_auto_hide_never_drops_a_batch_after_two_overlapping_clean_ones(live_app: LiveApp, page: Page) -> None:
    """PUB-085 AC6: two clean batches finishing out of order must not leave an auto-hide nothing can cancel.

    Batch A (delta.jpg) uploads cleanly; its grid refresh (the library listing) is held in the browser
    (``page.route``). Batch B (echo.jpg) is picked and finishes completely, its own refresh included,
    so it arms its auto-hide. A's refresh is then let through and A arms its auto-hide too. If A's
    timer replaces the only stored handle, B's timer is orphaned: batch C (foxtrot.jpg, plus alpha.jpg,
    whose upload fails) cancels only A's timer, C finishes with a failure, and B's timer then empties
    the queue and hides the panel, losing alpha.jpg's failed row and its Retry button.

    alpha.jpg's failure is a real 503, S3 refusing the existence check (``fail_existence_check``), not a
    409 for an existing file: since PUB-136 a 409 row has no Retry button, and this flow clicks it.

    A's held listing is answered with the real app's response captured when the request was made
    (``route.fetch``), before echo.jpg existed. The page ignores that older answer (PUB-120 B1), so the
    echo.jpg tile stays. The page clock is paused throughout and jumped past the delay at the end.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    queue = page.locator("#upload-queue")
    dismiss = page.locator("#upload-queue-dismiss")
    summary = page.locator("#upload-queue-summary")
    names = page.locator("#upload-queue-list .uq-name")
    retry_alpha = page.get_by_role("button", name="Retry for alpha.jpg")
    echo_tile = page.locator('#grid-container [data-filename="echo.jpg"]')
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)
    fail_existence_check(live_app, "alpha.jpg")

    hold_next_listing: list[bool] = []
    held: list[Route] = []
    held_responses: list[Any] = []

    def _hold_listing(route: Route) -> None:
        if hold_next_listing:
            hold_next_listing.clear()
            held_responses.append(route.fetch())  # the listing as the server answers it now
            held.append(route)
        else:
            route.continue_()

    page.route(re.compile(r"/api/library/objects(\?|$)"), _hold_listing)

    # Batch A: delta.jpg uploads cleanly; its grid refresh is held.
    hold_next_listing.append(True)
    with page.expect_request(lambda r: r.method == "GET" and LIBRARY_LIST.search(r.url.split("?", 1)[0]) is not None):
        upload_files(page, "delta.jpg")
    expect(summary).to_have_text("1/1 done")
    _wait_for_held(page, held)

    # Batch B: echo.jpg finishes completely, its own grid refresh included, and arms its auto-hide.
    upload_files(page, "echo.jpg")
    expect(echo_tile).to_be_visible()
    expect(names).to_have_text(["echo.jpg"])
    expect(summary).to_have_text("1/1 done")
    expect(dismiss).to_be_visible()

    # Batch A's refresh now completes (with the listing from before echo.jpg) and A arms its auto-hide.
    with page.expect_event("requestfinished", lambda r: LIBRARY_LIST.search(r.url.split("?", 1)[0]) is not None):
        held.pop().fulfill(response=held_responses.pop())
    # A request of its own, answered after that one: by then the page has handled A's answer.
    page.evaluate("() => fetch('/health/live').then((r) => r.text())")
    expect(echo_tile).to_be_visible()
    assert len(uploads) == 2

    # Batch C, picked within both delays, finishes with a failure.
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503):
        upload_files(page, "foxtrot.jpg", "alpha.jpg")
    expect(page.get_by_text("1 upload(s) failed: alpha.jpg")).to_have_count(1)
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(dismiss).to_be_visible()  # batch C's final render
    assert len(uploads) == 4

    page.clock.fast_forward(AUTO_HIDE_DELAY_MS + 1)  # past both A's and B's auto-hide delays

    expect(queue).to_be_visible()
    expect(names).to_have_text(["foxtrot.jpg", "alpha.jpg"])
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(retry_alpha).to_be_visible()
    failed_toasts = page.get_by_text("1 upload(s) failed: alpha.jpg")
    toasts_before = failed_toasts.count()
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503, timeout=_EVENT_TIMEOUT_MS):
        retry_alpha.click()
    expect(failed_toasts).to_have_count(toasts_before + 1)  # the retry's batch has finished
    expect(summary).to_have_text("1/2 done, 1 failed")
    expect(dismiss).to_be_visible()
    assert len(uploads) == 5  # delta.jpg, echo.jpg, foxtrot.jpg, alpha.jpg, and alpha.jpg's one retry
    assert image_key("foxtrot.jpg") in live_app.s3.objects


def test_picking_only_rejected_files_leaves_the_queue_untouched(live_app: LiveApp, page: Page) -> None:
    """PUB-085 AC6: a pick the client rejects in full (here a GIF) enqueues nothing, so it changes nothing.

    Only a pick that enqueues files clears the finished entries and cancels a pending auto-hide.

    Part 1: delta.jpg uploads cleanly, arming the auto-hide; a GIF-only pick must leave delta.jpg's
    row in place and the auto-hide still due on its original delay. Part 2: echo.jpg uploads
    cleanly (arming a new auto-hide), then alpha.jpg is picked within that delay and fails.
    That real pick cancels echo.jpg's auto-hide, so the panel stays
    past its delay; a second GIF-only pick must leave alpha.jpg's failed row and a working Retry.
    The page clock is paused throughout and jumped to fire the timers.

    alpha.jpg's failure is a real 503, S3 refusing the existence check (``fail_existence_check``), not a
    409 for an existing file: since PUB-136 a 409 row has no Retry button, and this flow clicks it.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    queue = page.locator("#upload-queue")
    dismiss = page.locator("#upload-queue-dismiss")
    summary = page.locator("#upload-queue-summary")
    names = page.locator("#upload-queue-list .uq-name")
    retry_alpha = page.get_by_role("button", name="Retry for alpha.jpg")
    input_el = page.locator("#grid-upload-input")
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)
    fail_existence_check(live_app, "alpha.jpg")

    def _pick_gif(name: str) -> None:
        input_el.set_input_files(files=[{"name": name, "mimeType": "image/gif", "buffer": b"GIF89a"}])
        expect(page.get_by_text(f"Skipped {name}: only JPEG/PNG allowed")).to_be_visible()

    # Part 1: a clean batch, then a GIF-only pick within its auto-hide delay.
    upload_files(page, "delta.jpg")
    expect(summary).to_have_text("1/1 done")
    expect(dismiss).to_be_visible()  # the final render; the auto-hide timer is armed right after it

    _pick_gif("foxtrot.gif")

    expect(queue).to_be_visible()
    expect(names).to_have_text(["delta.jpg"])
    expect(summary).to_have_text("1/1 done")
    assert len(uploads) == 1
    page.clock.fast_forward(AUTO_HIDE_DELAY_MS - 1)
    expect(queue).to_be_visible()
    page.clock.fast_forward(1)
    expect(queue).to_be_hidden()  # delta.jpg's own auto-hide, not cancelled by the GIF

    # Part 2: a clean batch, a failing one picked within its delay, then a GIF-only pick.
    upload_files(page, "echo.jpg")
    expect(summary).to_have_text("1/1 done")
    expect(dismiss).to_be_visible()  # echo.jpg's auto-hide is armed now
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503):
        upload_files(page, "alpha.jpg")
    expect(page.get_by_text("1 upload(s) failed: alpha.jpg")).to_have_count(1)
    expect(dismiss).to_be_visible()  # alpha.jpg's batch has finished
    expect(names).to_have_text(["alpha.jpg"])
    expect(summary).to_have_text("0/1 done, 1 failed")

    _pick_gif("golf.gif")

    page.clock.fast_forward(AUTO_HIDE_DELAY_MS + 1)  # past echo.jpg's (cancelled) auto-hide
    expect(queue).to_be_visible()
    expect(names).to_have_text(["alpha.jpg"])
    expect(summary).to_have_text("0/1 done, 1 failed")
    expect(retry_alpha).to_be_visible()
    assert len(uploads) == 3  # delta.jpg, echo.jpg, alpha.jpg

    failed_toasts = page.get_by_text("1 upload(s) failed: alpha.jpg")
    toasts_before = failed_toasts.count()
    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503, timeout=_EVENT_TIMEOUT_MS):
        retry_alpha.click()
    expect(failed_toasts).to_have_count(toasts_before + 1)  # the retry's batch has finished
    expect(dismiss).to_be_visible()
    expect(names).to_have_text(["alpha.jpg"])
    expect(summary).to_have_text("0/1 done, 1 failed")
    assert len(uploads) == 4  # alpha.jpg's retry sent exactly one request


# --- PUB-037: multi-select keyboard and ARIA --------------------------------------------------------


def test_escape_leaves_multi_select_and_items_expose_aria(admin_page: Page) -> None:
    """PUB-037: in multi-select each tile is a focusable checkbox; Escape leaves the mode and clears it."""
    page = admin_page
    open_grid(page)
    tiles = page.locator(GRID_TILES)
    expect(tiles).to_have_count(len(SEED_IMAGES))
    bravo = page.locator('#grid-container [data-filename="bravo.jpg"]')
    charlie = page.locator('#grid-container [data-filename="charlie.jpg"]')

    page.locator("#grid-select-toggle").click()
    expect(page.locator("#grid-select-bar")).to_be_visible()
    for i in range(len(SEED_IMAGES)):
        tile = tiles.nth(i)
        expect(tile).to_have_attribute("tabindex", "0")
        expect(tile).to_have_attribute("role", "checkbox")
        expect(tile).to_have_attribute("aria-checked", "false")

    bravo.click()
    expect(bravo).to_have_attribute("aria-checked", "true")
    charlie.focus()
    page.keyboard.press("Space")
    expect(charlie).to_have_attribute("aria-checked", "true")
    expect(page.get_by_role("checkbox", checked=True)).to_have_count(2)
    expect(page.locator("#grid-select-count")).to_have_text("2 selected")

    page.keyboard.press("Escape")

    expect(page.locator("#grid-select-bar")).to_be_hidden()
    expect(page.locator("#grid-select-toggle")).to_have_text("☐ Select")
    expect(page.locator("#grid-delete-selected")).to_be_hidden()
    expect(page.get_by_role("checkbox")).to_have_count(0)
    for i in range(len(SEED_IMAGES)):
        expect(tiles.nth(i)).not_to_have_attribute("aria-checked", re.compile(".*"))
    # Leaving the mode dropped the selection: re-entering starts with nothing checked.
    page.locator("#grid-select-toggle").click()
    expect(page.get_by_role("checkbox", checked=False)).to_have_count(len(SEED_IMAGES))


# --- PUB-042: leaving the page while uploading ------------------------------------------------------


def test_leaving_the_page_while_uploading_is_guarded(live_app: LiveApp, page: Page) -> None:
    """PUB-042: closing the page mid-upload raises the beforeunload prompt; once done, it closes freely.

    The prompt is dismissed, so the page (and its upload) stays.
    """
    dialogs: list[str] = []

    def _dismiss(dialog: Dialog) -> None:
        dialogs.append(dialog.type)
        dialog.dismiss()

    page = open_admin_page(live_app, page, on_dialog=_dismiss)
    open_grid(page)  # a real click: Chromium only raises beforeunload after a user gesture
    with held_uploads(live_app):
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "delta.jpg")
        expect(page.locator("#upload-queue-status")).to_be_visible()

        with page.expect_event("dialog", timeout=_EVENT_TIMEOUT_MS) as prompt:
            page.close(run_before_unload=True)
        assert prompt.value.type == "beforeunload"
        expect(page.locator("#upload-queue-status")).to_be_visible()
        assert not page.is_closed()

    expect(page.locator("#upload-queue-summary")).to_have_text("1/1 done")
    expect(page.locator("#upload-queue-status")).to_be_hidden()
    assert image_key("delta.jpg") in live_app.s3.objects
    with page.expect_event("close", timeout=_EVENT_TIMEOUT_MS):
        page.close(run_before_unload=True)
    assert dialogs == ["beforeunload"]


def test_selecting_a_grid_item_while_uploading_asks_first(live_app: LiveApp, page: Page) -> None:
    """PUB-042: opening an image from the grid mid-upload asks first; No stays in the grid, Yes opens it.

    Without an upload running the same click opens the image without asking.
    """
    dialogs: list[str] = []
    answers = iter([False, True])

    def _answer(dialog: Dialog) -> None:
        dialogs.append(f"{dialog.type}: {dialog.message}")
        dialog.accept() if next(answers) else dialog.dismiss()

    page = open_admin_page(live_app, page, on_dialog=_answer)
    grid = page.locator("#panel-grid")
    open_grid(page)
    with page.expect_response(lambda r: r.url.split("?", 1)[0].endswith("/api/images/alpha.jpg") and r.ok):
        page.locator('#grid-container [data-filename="alpha.jpg"]').click()
    expect(grid).to_be_hidden()
    _expect_current(page, "alpha.jpg")
    assert dialogs == []

    open_grid(page)
    opens = record_requests(page, "GET", re.compile(r"/api/images/bravo\.jpg$"))
    with held_uploads(live_app):
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(UPLOAD_URL)):
            upload_files(page, "delta.jpg")
        expect(page.locator("#upload-queue-status")).to_be_visible()
        bravo = page.locator('#grid-container [data-filename="bravo.jpg"]')

        bravo.click()
        assert dialogs == [
            "confirm: Uploads are still in progress. Leaving the grid will cancel remaining uploads. Continue?"
        ]
        expect(grid).to_be_visible()
        assert opens == []

        with page.expect_response(lambda r: r.request in opens):
            bravo.click()
        assert len(dialogs) == 2
        expect(grid).to_be_hidden()
        _expect_current(page, "bravo.jpg")


# --- #137: no password login --------------------------------------------------------------------------


def test_password_auth_mode_never_shows_a_password_prompt(live_app: LiveApp, page: Page) -> None:
    """#137: a server reporting the removed ``password`` auth mode gets no password prompt of any kind.

    The real app only reports ``auth0`` or ``none``, so the features response is the real one with
    ``auth_mode`` rewritten to ``password`` in the browser (``page.route``). The visitor is logged out.
    """
    dialogs: list[str] = []

    def _record_dialog(dialog: Dialog) -> None:
        dialogs.append(f"{dialog.type}: {dialog.message}")
        dialog.dismiss()

    def _password_mode(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "auth_mode": "password"})

    home = f"{live_app.base_url}/"
    navigations: list[str] = []

    def _record_navigation(request: Request) -> None:
        if request.is_navigation_request() and request.frame == page.main_frame:
            navigations.append(request.url)

    def _click_hidden(selector: str) -> None:
        """Fire a scripted click on a hidden button, then prove it started no navigation."""
        page.locator(selector).dispatch_event("click", timeout=_EVENT_TIMEOUT_MS)
        # Barrier: a request the page starts after the click handler has run. Playwright reports a
        # page's requests in the order it issues them, so a navigation the handler started is
        # recorded by the time this fetch's request is.
        try:
            with page.expect_request(lambda r: r.url.endswith("/api/admin/status"), timeout=_EVENT_TIMEOUT_MS):
                page.evaluate("() => { fetch('/api/admin/status'); }")
        except PlaywrightError:
            # A navigation can destroy the page's context under the barrier; the assertion below names it.
            if not navigations:
                raise
        assert navigations == [], f"a scripted click on the hidden {selector} navigated to {navigations}"
        expect(page, f"a scripted click on the hidden {selector} left the page").to_have_url(
            home, timeout=_EVENT_TIMEOUT_MS
        )

    page.on("dialog", _record_dialog)
    page.route("**/api/config/features", _password_mode)
    # A regression that starts a login must not reach Auth0: the browser answers it itself.
    page.route("**/auth/**", lambda route: route.fulfill(status=200, content_type="text/html", body="login"))
    with page.expect_response(lambda r: r.url.endswith("/api/config/features")) as features:
        page.goto(home)
    assert features.value.json()["auth_mode"] == "password"
    expect(page.locator("#status")).to_have_text(re.compile(r"^Ready\. "))
    page.on("request", _record_navigation)

    expect(page.locator("#admin-unavailable")).to_be_visible()
    expect(page.locator("#btn-admin")).to_be_hidden()
    expect(page.locator("#btn-login-cta")).to_be_hidden()
    expect(page.locator("#btn-admin-logout")).to_be_hidden()
    # Even a scripted click on a (hidden) login button asks for nothing and goes nowhere.
    _click_hidden("#btn-admin")
    _click_hidden("#btn-login-cta")
    expect(page.locator("#status")).to_have_text(re.compile(r"^Ready\. "))
    expect(page.locator("input[type=password]")).to_have_count(0)
    assert dialogs == []


# --- PUB-092 AC2: versioned grid thumbnail URLs ------------------------------------------------------

_FINGERPRINT = re.compile(r"^[0-9a-fA-F]{32}(-[0-9]+)?$")


def _grid_srcs(page: Page, count: int) -> dict[str, str]:
    """Wait for ``count`` grid tiles and return each tile's ``img`` ``src`` attribute, by filename."""
    tiles = page.locator(GRID_TILES)
    expect(tiles).to_have_count(count)
    srcs: dict[str, str] = {}
    for i in range(count):
        tile = tiles.nth(i)
        name = tile.get_attribute("data-filename")
        src = tile.locator("img").get_attribute("src")
        assert name and src is not None
        srcs[name] = src
    return srcs


def test_grid_thumbnail_url_carries_version(live_app: LiveApp, page: Page) -> None:
    """AC2: grid thumbnails carry ``&v=<etag>`` when the listing object has a valid fingerprint.

    The real listing gives each object the MD5 ETag of its bytes. delta.jpg carries an ETag that is
    not a fingerprint and echo.jpg's ``etag`` is removed in the browser; both keep today's URL.
    """
    from urllib.parse import quote

    live_app.s3.add(image_key("my photo.jpg"), jpeg_bytes((1, 2, 3)))
    live_app.s3.add(image_key("delta.jpg"), jpeg_bytes((4, 5, 6)), etag='"e"')
    live_app.s3.add(image_key("echo.jpg"), jpeg_bytes((7, 8, 9)))
    names = sorted([*SEED_IMAGES, "my photo.jpg", "delta.jpg", "echo.jpg"])

    def today(name: str) -> str:
        return f"/api/images/{quote(name, safe='')}/thumbnail?size=w256h256"

    def _drop_echo_etag(route: Route) -> None:
        response = route.fetch()
        data = response.json()
        for obj in data.get("objects", []):
            if obj.get("key") == "echo.jpg":
                obj.pop("etag", None)
        route.fulfill(response=response, json=data)

    page.route(re.compile(r"/api/library/objects(\?|$)"), _drop_echo_etag)
    open_admin_page(live_app, page)
    open_grid(page)

    srcs = _grid_srcs(page, len(names))

    expected: dict[str, str] = {}
    for name in names:
        etag = live_app.s3.etag(image_key(name))
        if name in ("delta.jpg", "echo.jpg"):
            expected[name] = today(name)
        else:
            assert _FINGERPRINT.match(etag), etag
            expected[name] = f"{today(name)}&v={etag}"
    assert srcs == expected


# --- PUB-056 AC7a: the grid lists through the library -------------------------------------------------


@pytest.mark.parametrize("features_fail", [False, True], ids=["features_answer", "features_fail"])
def test_pub056_grid_lists_through_the_library(live_app: LiveApp, page: Page, features_fail: bool) -> None:
    """AC7a: opening the grid, and opening and closing an image, list only via ``/api/library/objects``.

    The same holds when ``/api/config/features`` answers 500 and the page runs on its own defaults.
    """
    if features_fail:
        page.route("**/api/config/features", lambda route: route.fulfill(status=500, json={"detail": "down"}))
    library_lists = record_requests(page, "GET", LIBRARY_LIST)
    image_lists = record_requests(page, "GET", re.compile(r"/api/images/list$"))
    tiles = page.locator(GRID_TILES)

    open_admin_page(live_app, page)
    page.locator("#btn-back-to-grid").click()
    expect(tiles).to_have_count(len(SEED_IMAGES))
    assert (len(library_lists), len(image_lists)) == (1, 0)

    name = SEED_IMAGES[0]
    page.locator(f'#grid-container [data-filename="{name}"]').click()
    expect(page.locator("#panel-grid")).to_be_hidden()
    _expect_current(page, name)
    page.locator("#btn-back-to-grid").click()
    expect(page.locator(f'#grid-container [data-filename="{name}"]')).to_have_class(re.compile(r"\bcurrent\b"))
    expect(tiles).to_have_count(len(SEED_IMAGES))
    assert (len(library_lists), len(image_lists)) == (2, 0)
