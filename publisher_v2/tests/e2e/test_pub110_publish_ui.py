"""PUB-110: the page says what was sent, and never asks for more than that.

The page is the real one, served by the real app. Publish, analyze and delivery requests are answered in
the browser (``page.route``), so nothing is sent anywhere; the server side of the same contract is in
``web/test_pub110_publish_response.py`` and ``web/test_pub110_delivery_choice.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from admin_identity import ADMIN_EMAIL
from playwright.sync_api import Locator, Page, Request, Route, expect

from .conftest import LiveApp, open_admin_page, record_requests

pytestmark = pytest.mark.e2e

TOKEN = "tok-email-1"
ARRIVED, SEND_AGAIN = "It arrived", "Send again"
CONFIRM_PUBLISH, CONFIRM_RESEND, CONFIRM_FINISH = "Confirm & Publish", "Confirm & Allow resend", "Confirm & Finish"
FETLIFE = "FetLife (email)"  # the page's label of the email platform

Delivery = dict[str, dict[str, str | None]]
PUBLISHED: dict[str, str | None] = {"status": "published", "token": None}
WAITING: dict[str, str | None] = {"status": "unconfirmed", "token": TOKEN}

OpenPage = Callable[[Delivery | None], Page]


def _result(status: str, *, retryable: bool = False, success: bool | None = None) -> dict[str, Any]:
    ok = status in ("published", "already_published") if success is None else success
    error = None if ok else f"reason of {status}"
    return {"success": ok, "post_id": None, "error": error, "status": status, "retryable": retryable}


def _answer(
    telegram: dict[str, Any] | None = None,
    email: dict[str, Any] | None = None,
    *,
    error: str | None = None,
    archived: bool = False,
    delivery: Delivery | None = None,
) -> dict[str, Any]:
    """A publish response as the server builds it."""
    results = {name: r for name, r in (("telegram", telegram), ("email", email)) if r is not None}
    any_success = any(r["success"] for r in results.values())
    return {
        "filename": "alpha.jpg",
        "results": results,
        "archived": archived,
        "any_success": any_success,
        "partial": any_success and not all(r["success"] for r in results.values()),
        "error": error,
        "delivery": delivery,
    }


@pytest.fixture
def open_with(live_app: LiveApp, page: Page) -> OpenPage:
    """Open the page on an image whose response carries the given ``delivery``."""

    def _open(delivery: Delivery | None) -> Page:
        _set_delivery(page, delivery)
        return open_admin_page(live_app, page)

    return _open


def _set_delivery(page: Page, delivery: Delivery | None) -> None:
    """From now on the next random image carries ``delivery``."""

    def _rewrite(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "delivery": delivery})

    page.unroute("**/api/images/random")
    page.route("**/api/images/random", _rewrite)


def _answer_with(page: Page, action: str, body: Any, status: int = 200) -> list[Any]:
    """Answer POST /api/images/<name>/<action> with ``body``; return the bodies the page sent."""
    sent: list[Any] = []

    def _fulfill(route: Route) -> None:
        sent.append(route.request.post_data_json)
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    page.unroute(f"**/api/images/*/{action}")
    page.route(f"**/api/images/*/{action}", _fulfill)
    return sent


def _press(page: Page, name: str) -> None:
    page.get_by_role("button", name=name, exact=True).click(timeout=5_000)


def _publish(page: Page) -> None:
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/publish"), timeout=5_000):
        page.locator("#btn-publish").click()
        _press(page, CONFIRM_PUBLISH)
    expect(page.locator("#btn-publish")).to_be_enabled()


def _next_images(page: Page) -> list[Request]:
    return record_requests(page, "GET", re.compile(r"/api/images/random$"))


def _editor(page: Page, platform: str) -> Locator:
    return page.locator(f'#caption-editors .caption-editor[data-platform="{platform}"] textarea')


def _panel(page: Page, platform: str) -> Locator:
    return page.locator(f'#delivery-panel [data-platform="{platform}"]')


def _choices(scope: Page | Locator) -> Locator:
    return scope.get_by_role("button", name=re.compile(f"^({ARRIVED}|{SEND_AGAIN})$"))


# --- AC1 and the other summaries --------------------------------------------------------------


def test_pub110_partial_publish_stays_on_the_image_and_names_platforms(admin_page: Page) -> None:
    """AC1: Telegram has the post, FetLife does not; the operator stays and learns what Publish does next."""
    page = admin_page
    bodies = _answer_with(page, "publish", _answer(_result("published"), _result("failed", retryable=True)))
    shown = page.locator("#image").get_attribute("src")
    moved_on = _next_images(page)

    _publish(page)

    status = page.locator("#status")
    expect(status).to_contain_text("Telegram")
    expect(status).to_contain_text(FETLIFE)
    expect(status).to_contain_text(re.compile(r"\bPublish\b.*\bonly\b", re.DOTALL))
    assert len(bodies) == 1
    assert moved_on == [], "the page moved on to another image"
    assert page.locator("#image").get_attribute("src") == shown


@pytest.mark.parametrize(
    ("answer", "says", "moves_on"),
    [
        pytest.param(
            _answer(error="publish_store_unavailable"), [r"nothing was sent", r"again"], False, id="store-unavailable"
        ),
        pytest.param(
            _answer(_result("published"), _result("failed")), [r"cannot be sent from here"], False, id="not-retryable"
        ),
        pytest.param(
            _answer(_result("not_sent", success=True), _result("not_sent", success=True), error="debug_mode"),
            [r"nothing was sent"],
            False,
            id="debug-mode",
        ),
        pytest.param(
            _answer(_result("already_published"), _result("already_published"), archived=True),
            [r"nothing new was sent"],
            True,
            id="published-before",
        ),
    ],
)
def test_pub110_summary_says_what_happened(
    admin_page: Page, answer: dict[str, Any], says: list[str], moves_on: bool
) -> None:
    """AC6, AC7, AC9, AC17: the summary of each outcome, and whether the page goes to the next image."""
    page = admin_page
    _answer_with(page, "publish", answer)
    next_images = _next_images(page)

    _publish(page)

    # Anywhere on the page: when it moves on, the next image writes its own text in the status line.
    for text in says:
        expect(page.get_by_text(re.compile(text, re.IGNORECASE)).first).to_be_visible(timeout=5_000)
    if not moves_on:
        expect(page.locator("#status")).not_to_contain_text(re.compile(r"publish complete\b", re.IGNORECASE))
    assert len(next_images) == (1 if moves_on else 0)


# --- AC4: the editors -------------------------------------------------------------------------


def test_pub110_editors_keep_their_text_when_analyze_gives_no_captions(admin_page: Page) -> None:
    """AC4: neither a 503 nor a 200 without captions empties the editors or claims a caption."""
    page = admin_page
    written = {"telegram": "Written for Telegram.", "email": "Written for FetLife."}
    for platform, text in written.items():
        _editor(page, platform).fill(text)
    no_captions = {
        "filename": "alpha.jpg",
        "description": "",
        "mood": "",
        "tags": [],
        "nsfw": False,
        "caption": "",
        "platform_captions": None,
        "platform_limits": None,
        "cached": False,
    }

    for status, body in ((503, {"detail": "AI service unavailable (ref abc)"}), (200, no_captions)):
        bodies = _answer_with(page, "analyze", body, status)
        with page.expect_response(lambda r: r.url.endswith("/analyze"), timeout=5_000):
            page.locator("#btn-analyze").click()
        expect(page.locator("#btn-analyze")).to_be_enabled()

        assert len(bodies) == 1
        for platform, text in written.items():
            expect(_editor(page, platform)).to_have_value(text)
        expect(page.locator("#status")).not_to_contain_text("caption generated")
        expect(page.locator("#status")).not_to_contain_text("Analyzing")


# --- AC8, AC11: the choices -------------------------------------------------------------------


@pytest.mark.parametrize("shown_by", ["publish", "opening-the-image"])
@pytest.mark.parametrize(
    ("button", "choice", "becomes"),
    [
        pytest.param(ARRIVED, "arrived", "published", id="it-arrived"),
        pytest.param(SEND_AGAIN, "send_again", "failed", id="send-again"),
    ],
)
def test_pub110_unconfirmed_platform_offers_both_choices(
    open_with: OpenPage, shown_by: str, button: str, choice: str, becomes: str
) -> None:
    """AC8, AC11: only the platform that waits for a check has choices, and "Send again" asks first."""
    delivery: Delivery = {"telegram": PUBLISHED, "email": WAITING}
    page = open_with(delivery if shown_by == "opening-the-image" else None)
    next_images = _next_images(page)
    if shown_by == "publish":
        expect(_choices(page)).to_have_count(0)
        _answer_with(page, "publish", _answer(_result("published"), _result("unconfirmed"), delivery=delivery))
        _publish(page)
        expect(page.locator("#status")).to_contain_text(FETLIFE)
        expect(page.locator("#status")).to_contain_text(re.compile(r"\bcheck\b", re.IGNORECASE))

    expect(page.locator("#delivery-panel")).to_be_visible()
    expect(_choices(_panel(page, "email"))).to_have_count(2)
    expect(_choices(page)).to_have_count(2)  # so none for Telegram
    answered: Delivery = {"telegram": PUBLISHED, "email": {"status": becomes, "token": None}}
    sent = _answer_with(page, "delivery", answered)
    publishes = record_requests(page, "POST", re.compile(r"/publish$"))

    if button == SEND_AGAIN:
        _panel(page, "email").get_by_role("button", name=SEND_AGAIN).click()
        _press(page, "Cancel")
        expect(page.get_by_role("button", name=CONFIRM_RESEND)).to_have_count(0)
        assert sent == [], "cancelled, so nothing may be released"
    with page.expect_response(lambda r: r.url.endswith("/delivery"), timeout=5_000):
        _panel(page, "email").get_by_role("button", name=button).click()
        if button == SEND_AGAIN:
            _press(page, CONFIRM_RESEND)

    expect(_choices(page)).to_have_count(0)
    assert sent == [{"platform": "email", "choice": choice, "token": TOKEN}]
    assert publishes == [], "the choice itself sends nothing"
    assert next_images == []


@pytest.mark.parametrize("state", ["unconfirmed", "busy"])
def test_pub110_no_choice_without_a_token(admin_page: Page, state: str) -> None:
    """AC8: without a token there is nothing to press; an unconfirmed platform cannot be released from here."""
    page = admin_page
    delivery: Delivery | None = (
        {"telegram": PUBLISHED, "email": {"status": "busy", "token": None}} if state == "busy" else None
    )
    _answer_with(page, "publish", _answer(_result("published"), _result(state), delivery=delivery))
    next_images = _next_images(page)

    _publish(page)

    expect(page.locator("#status")).to_contain_text(FETLIFE)
    if state == "unconfirmed":
        expect(page.get_by_text(re.compile("cannot be released from here", re.IGNORECASE)).first).to_be_visible()
    expect(_choices(page)).to_have_count(0)
    assert next_images == []


def test_pub110_refused_choice_shows_the_reason(open_with: OpenPage) -> None:
    """AC12: a 409 of the server is shown as text, not as HTML."""
    page = open_with({"telegram": PUBLISHED, "email": WAITING})
    reason = "Changed <b>since</b> this page was opened"
    _answer_with(page, "delivery", {"detail": reason}, status=409)

    with page.expect_response(lambda r: r.url.endswith("/delivery"), timeout=5_000):
        _panel(page, "email").get_by_role("button", name=ARRIVED).click(timeout=5_000)

    expect(page.get_by_text(reason).first).to_be_visible()


def _set_features(page: Page, **flags: bool) -> None:
    """The page sees these feature flags instead of the server's."""

    def _rewrite(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), **flags})

    page.route("**/api/config/features", _rewrite)


def test_pub110_no_choices_while_publishing_is_switched_off(live_app: LiveApp, page: Page) -> None:
    """AC13: the server refuses a choice then, so the page offers none, although the image has a token."""
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    delivery: Delivery = {"telegram": PUBLISHED, "email": WAITING}

    def _rewrite(route: Route) -> None:
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "delivery": delivery})

    image = re.compile(r"/api/images/[^/]+\.jpg$")
    page.route(image, _rewrite)
    _set_features(page, publish_enabled=False)
    cookie = mint_admin_cookie_value(host=live_app.host, email=ADMIN_EMAIL)
    page.context.add_cookies([{"name": ADMIN_COOKIE_NAME, "value": cookie, "url": live_app.base_url}])
    # Not open_admin_page: without publishing the page walks the list and never asks for a random image.
    with page.expect_response(image) as opened:
        page.goto(f"{live_app.base_url}/")
    assert opened.value.json()["delivery"] == delivery
    expect(page.locator("#status")).to_have_text("Image loaded.")
    expect(page.locator("#btn-keep")).to_be_enabled()

    expect(page.locator("#delivery-panel")).to_be_hidden()
    expect(page.locator("#delivery-panel button")).to_have_count(0)


def test_pub110_choices_go_when_admin_rights_are_lost(open_with: OpenPage, page: Page) -> None:
    """AC10: the session ends while the image stays on screen (visitors may view), so the state must go."""
    _set_features(page, auto_view_enabled=True)
    open_with({"telegram": PUBLISHED, "email": WAITING})
    expect(_choices(page)).to_have_count(2)
    _answer_with(page, "keep", {"detail": "Admin required"}, status=403)

    page.locator("#btn-keep").click()

    expect(page.locator("#btn-admin-logout")).to_be_hidden()
    expect(page.locator("#image")).to_be_visible()
    expect(page.locator("#delivery-panel")).to_be_empty()


def test_pub110_choices_go_when_no_image_is_shown(open_with: OpenPage) -> None:
    """AC8: a choice belongs to the image on screen; without one there is nothing to choose for."""
    page = open_with({"telegram": PUBLISHED, "email": WAITING})
    expect(_choices(page)).to_have_count(2)
    page.unroute("**/api/images/random")
    page.route("**/api/images/random", lambda route: route.fulfill(status=404, json={"detail": "Image not found"}))

    page.locator("#btn-next").click()

    expect(page.locator("#image")).to_be_hidden()
    expect(page.locator("#delivery-panel")).to_be_empty()


def test_pub110_choices_are_disabled_while_a_request_runs(open_with: OpenPage) -> None:
    """AC12: no choice can be made while, for example, an analysis of the image is running."""
    page = open_with({"telegram": PUBLISHED, "email": WAITING})
    buttons = [_choices(page).nth(0), _choices(page).nth(1)]
    held: list[Route] = []
    page.route("**/api/images/*/analyze", lambda route: held.append(route))

    for button in buttons:
        expect(button).to_be_enabled()
    with page.expect_request("**/api/images/*/analyze"):
        page.locator("#btn-analyze").click()
    for button in buttons:
        expect(button).to_be_disabled()
    assert len(held) == 1
    held[0].fulfill(status=503, json={"detail": "AI service unavailable"})
    for button in buttons:
        expect(button).to_be_enabled()


def test_pub110_choices_stay_when_a_publish_has_no_results(open_with: OpenPage) -> None:
    """AC6: the store was unreachable, so nothing was tried and what the page knew still holds."""
    page = open_with({"telegram": PUBLISHED, "email": WAITING})
    _answer_with(page, "publish", _answer(error="publish_store_unavailable"))

    _publish(page)

    expect(page.locator("#status")).to_contain_text("Nothing was sent")
    expect(page.locator("#delivery-panel")).to_be_visible()
    expect(_choices(_panel(page, "email"))).to_have_count(2)


# --- AC14: only finishing ---------------------------------------------------------------------


def test_pub110_finishing_a_published_image_asks_for_no_captions(open_with: OpenPage) -> None:
    """AC14: everything is published, so Publish says that nothing will be sent and asks for no text."""
    page = open_with({"telegram": PUBLISHED, "email": PUBLISHED})
    answer = _answer(_result("already_published"), _result("already_published"), archived=True)
    bodies = _answer_with(page, "publish", answer)
    analyzes = record_requests(page, "POST", re.compile(r"/analyze$"))
    # One of two captions: a publish would be stopped on the missing one.
    _editor(page, "telegram").fill("Only Telegram was written.")
    _editor(page, "email").fill("")
    _set_delivery(page, {"telegram": PUBLISHED})  # of the image that comes next

    page.locator("#btn-publish").click()
    dialog = page.locator(".modal-dialog")
    expect(dialog).to_contain_text(re.compile(r"nothing will be sent", re.IGNORECASE))
    expect(page.get_by_role("button", name=CONFIRM_PUBLISH)).to_have_count(0)
    with (
        page.expect_response(lambda r: "/api/images/random" in r.url),
        page.expect_response(lambda r: r.url.endswith("/publish"), timeout=5_000),
    ):
        _press(page, CONFIRM_FINISH)
    expect(page.locator("#btn-publish")).to_be_enabled()

    assert len(bodies) == 1
    assert bodies[0]["finish_only"] is True
    assert not bodies[0].get("captions") and not bodies[0].get("caption")
    assert analyzes == []

    # The next image still has a platform to send: the ordinary dialog, the ordinary request.
    _publish(page)
    assert len(bodies) == 2
    assert not bodies[1].get("finish_only")
