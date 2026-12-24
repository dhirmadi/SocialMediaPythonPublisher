"""PUB-136: a failed queue row says why, and offers Retry only when it can help.

Each flow drives the real app in a headless browser, the same harness as ``test_ui_behaviours.py``.
Failures come from the real app, except where a test answers the upload in the browser with
``page.route`` because the app never sends that response. The page clock is paused where an
all-done queue would otherwise auto-hide under the assertions.
"""

from __future__ import annotations

import json
import re

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from .conftest import (
    LiveApp,
    fail_existence_check,
    held_uploads,
    image_key,
    open_admin_page,
    open_grid,
    record_requests,
    upload_files,
)

pytestmark = pytest.mark.e2e

UPLOAD_URL = "/api/library/upload"
EXISTS_REASON = "A photo with this name already exists. Rename your file, or delete the existing photo first."
UNCONFIRMED_REASON = "Could not confirm whether the file exists. Please retry."


def _upload_row(page: Page, name: str) -> Locator:
    """The upload queue row of ``name``, found by its visible name (a waiting row appends a note)."""
    pattern = re.compile(rf"^{re.escape(name)}( \(rate limited…\))?$")
    return page.locator("#upload-queue-list .upload-queue-item").filter(
        has=page.locator(".uq-name", has_text=pattern),
    )


def _expect_reason(row: Locator, reason: str) -> None:
    """The row has failed and shows exactly ``reason`` as visible text."""
    expect(row).to_have_class(re.compile(r"\buq-failed\b"))
    expect(row.locator(".uq-reason")).to_have_text(reason)
    expect(row.locator(".uq-reason")).to_be_visible()


def _expect_no_reason(row: Locator) -> None:
    expect(row).to_have_count(1)
    expect(row.locator(".uq-reason:visible")).to_have_count(0)


def _answer_uploads(page: Page, status: int, content_type: str, body: str) -> None:
    """Answer every upload in the browser with this response."""
    page.route(f"**{UPLOAD_URL}", lambda route: route.fulfill(status=status, content_type=content_type, body=body))


def test_pub136_existing_file_shows_reason_without_retry(admin_page: Page, live_app: LiveApp) -> None:
    """AC1: an existing name shows the page's own text, no Retry, and the stored photo is untouched.

    Checked at phone width: the reason sits below the file name and wraps instead of being cut off.
    """
    page = admin_page
    stored = live_app.s3.objects[image_key("alpha.jpg")]
    open_grid(page)
    page.set_viewport_size({"width": 375, "height": 800})

    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 409):
        upload_files(page, "alpha.jpg")

    expect(page.locator("#upload-queue-dismiss")).to_be_visible()  # the batch's final render
    row = _upload_row(page, "alpha.jpg")
    _expect_reason(row, EXISTS_REASON)
    expect(row.get_by_role("button", name=re.compile("Retry"))).to_have_count(0)
    name_box, reason_box = row.locator(".uq-name").bounding_box(), row.locator(".uq-reason").bounding_box()
    assert name_box and reason_box
    assert reason_box["y"] >= name_box["y"] + name_box["height"] - 1, "the reason is not below the file name"
    assert row.locator(".uq-reason").evaluate("el => el.scrollWidth <= el.clientWidth"), "the reason is cut off"
    assert live_app.s3.objects[image_key("alpha.jpg")] == stored
    assert image_key("alpha.jpg") not in [put["Key"] for put in live_app.s3.puts]  # thumbnails are put too


def test_pub136_unconfirmed_existence_shows_reason_and_retry_works(live_app: LiveApp, page: Page) -> None:
    """AC2: the real app's 503 text is shown with a Retry; once Retry succeeds the row is done, without a reason."""
    page.clock.install()
    page = open_admin_page(live_app, page)
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)
    fail_existence_check(live_app, "delta.jpg", times=1)

    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.status == 503):
        upload_files(page, "delta.jpg")

    row = _upload_row(page, "delta.jpg")
    _expect_reason(row, UNCONFIRMED_REASON)
    assert image_key("delta.jpg") not in live_app.s3.objects

    with page.expect_response(lambda r: r.url.endswith(UPLOAD_URL) and r.ok):
        row.get_by_role("button", name="Retry for delta.jpg").click()

    expect(row).to_have_class(re.compile(r"\buq-done\b"))
    _expect_no_reason(row)
    expect(row.get_by_role("button")).to_have_count(0)
    assert image_key("delta.jpg") in live_app.s3.objects


@pytest.mark.parametrize(
    ("status", "content_type", "body"),
    [
        pytest.param(503, "text/html", "<html><body><h1>Application error</h1></body></html>", id="html-body"),
        pytest.param(
            422,
            "application/json",
            json.dumps({"detail": [{"loc": ["body", "file"], "msg": "Field required", "type": "missing"}]}),
            id="detail-is-a-list",
        ),
    ],
)
def test_pub136_unusable_detail_falls_back_to_status(
    admin_page: Page, status: int, content_type: str, body: str
) -> None:
    """AC3: without a text ``detail`` the row shows ``Upload failed (<status>)`` and keeps Retry."""
    page = admin_page
    _answer_uploads(page, status, content_type, body)
    open_grid(page)

    upload_files(page, "delta.jpg")

    row = _upload_row(page, "delta.jpg")
    _expect_reason(row, f"Upload failed ({status})")
    expect(row.get_by_role("button", name="Retry for delta.jpg")).to_be_visible()


def test_pub136_reason_is_shown_as_literal_text(admin_page: Page) -> None:
    """AC4: HTML in the server's detail is shown as typed: no element is created and no script runs."""
    page = admin_page
    detail = 'Bad file <img src="x" onerror="window.pub136Injected = true"><b>name</b>'
    _answer_uploads(page, 400, "application/json", json.dumps({"detail": detail}))
    open_grid(page)

    upload_files(page, "delta.jpg")

    expect(page.locator("#upload-queue-dismiss")).to_be_visible()  # the batch's final render
    row = _upload_row(page, "delta.jpg")
    _expect_reason(row, detail)
    expect(row.locator(".uq-reason *")).to_have_count(0)
    expect(page.locator('img[src="x"]')).to_have_count(0)
    assert page.evaluate("window.pub136Injected") is None


def test_pub136_failed_delete_shows_reason_and_keeps_retry(admin_page: Page, live_app: LiveApp) -> None:
    """AC5: a refused delete shows the server's reason and keeps a working Retry.

    bravo.jpg disappears from storage after the grid listed it, so the real app answers 404 with a
    text detail. It is back before Retry, which then deletes it and clears the reason.
    """
    page = admin_page
    deletes = record_requests(page, "DELETE", re.compile(r"/api/library/objects/[^/]+$"))
    open_grid(page)
    bravo = image_key("bravo.jpg")
    body, _ = live_app.s3.objects.pop(bravo)

    page.locator("#grid-select-toggle").click()
    page.locator('#grid-container [data-filename="bravo.jpg"]').click()
    page.locator("#grid-delete-selected").click()
    with page.expect_response(lambda r: r.request in deletes and r.status == 404):
        page.get_by_role("button", name="Delete 1 image", exact=True).click()

    row = page.locator("#delete-queue-list .upload-queue-item")
    expect(row.locator(".uq-name")).to_have_text("bravo.jpg")
    _expect_reason(row, "File not found: bravo.jpg")
    retry = row.get_by_role("button", name="Retry for bravo.jpg")
    expect(retry).to_be_visible()

    live_app.s3.add(bravo, body)
    with page.expect_response(lambda r: r.request in deletes and r.ok):
        retry.click()

    expect(row).to_have_class(re.compile(r"\buq-done\b"))
    _expect_no_reason(row)
    assert bravo not in live_app.s3.objects


def test_pub136_failed_delete_with_unusable_detail_falls_back_to_status(admin_page: Page, live_app: LiveApp) -> None:
    """AC5: a refused delete without a text ``detail`` shows ``Delete failed (<status>)`` and keeps Retry."""
    page = admin_page
    body = json.dumps({"detail": [{"loc": ["path", "filename"], "msg": "Invalid name", "type": "value_error"}]})

    def _refuse_delete(route: Route) -> None:
        if route.request.method == "DELETE":
            route.fulfill(status=422, content_type="application/json", body=body)
        else:
            route.continue_()

    page.route("**/api/library/objects/*", _refuse_delete)
    open_grid(page)

    page.locator("#grid-select-toggle").click()
    page.locator('#grid-container [data-filename="bravo.jpg"]').click()
    page.locator("#grid-delete-selected").click()
    page.get_by_role("button", name="Delete 1 image", exact=True).click()

    row = page.locator("#delete-queue-list .upload-queue-item")
    expect(row.locator(".uq-name")).to_have_text("bravo.jpg")
    _expect_reason(row, "Delete failed (422)")
    expect(row.get_by_role("button", name="Retry for bravo.jpg")).to_be_visible()
    assert image_key("bravo.jpg") in live_app.s3.objects


def test_pub136_other_rows_show_no_reason(live_app: LiveApp, page: Page) -> None:
    """AC6: only the failed row has a reason; every name's hover text is the full file name.

    One queue holds a done, a failed (the real 409), an uploading (S3 put held) and a queued row.
    The last file's upload is then answered 429 in the browser, which shows it as waiting.
    """
    page.clock.install()
    page = open_admin_page(live_app, page)
    uploads = record_requests(page, "POST", re.compile(re.escape(UPLOAD_URL) + "$"))
    queued = f"golf-{'long-' * 30}name.jpg"  # truncated on screen, whole in the hover text
    files = ["delta.jpg", "alpha.jpg", "echo.jpg", queued]

    def _limit_the_last_file(route: Route) -> None:
        if len(uploads) >= len(files):
            route.fulfill(status=429, content_type="application/json", body=json.dumps({"detail": "Slow down"}))
        else:
            route.continue_()

    page.route(f"**{UPLOAD_URL}", _limit_the_last_file)
    open_grid(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 1)

    def _expect_rows(*states: str) -> None:
        for name, state in zip(files, states, strict=True):
            row = _upload_row(page, name)
            expect(row).to_have_class(re.compile(rf"\buq-{state}\b"))
            expect(row.locator(".uq-name")).to_have_attribute("title", name)
            if state == "failed":
                _expect_reason(row, EXISTS_REASON)
            else:
                _expect_no_reason(row)

    with held_uploads(live_app, only="echo.jpg") as release:
        upload_files(page, *files)
        _expect_rows("done", "failed", "uploading", "queued")
        release.set()

    _expect_rows("done", "failed", "done", "waiting")
