"""PUB-120 Part A: one image request at a time, and an answer reaches only the image that asked.

The page is the real one, served by the real app with the S3 fake. Analyze, publish and keep requests are
answered in the browser (``page.route``), so nothing is sent or moved.

A test that proves "nothing happened" records every API request, answers the held one, waits until the
controls are enabled again and only then reads the record. There are no fixed waits.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import pytest
from admin_identity import ADMIN_EMAIL
from playwright.sync_api import Page, Request, Route, expect
from web.conftest import R2_ENDPOINT

from .conftest import E2E_ENV, E2E_PLATFORMS, SEED_IMAGES, LiveApp, jpeg_bytes, open_admin_page, open_grid
from .test_pub110_publish_ui import CONFIRM_PUBLISH, _editor, _set_features
from .test_ui_behaviours import _current_filename, _expect_current, _wait_for_held

pytestmark = pytest.mark.e2e

FIRST, SECOND, THIRD = SEED_IMAGES  # curate mode walks the images in name order
ANALYZE = re.compile(r"/api/images/[^/]+/analyze(\?|$)")
KEEP = re.compile(r"/api/images/[^/]+/keep$")
PUBLISH = re.compile(r"/api/images/[^/]+/publish$")
RANDOM = re.compile(r"/api/images/random$")
THUMBNAIL = re.compile(r"/api/images/[^/]+/thumbnail(\?|$)")
IMAGE_LIST = re.compile(r"/api/images/list$")
ADMIN_STATUS = re.compile(r"/api/admin/status$")
ORIGINAL = re.compile(re.escape(R2_ENDPOINT))

ANSWER_TEXT = "text written for the image that asked"
OWN_TEXT = "text the operator typed"
ADMIN_ACTIONS = ("#btn-analyze", "#btn-publish", "#btn-keep", "#btn-remove", "#btn-delete", "#btn-back-to-grid")

# Swipe over the photo by ``dx`` pixels (positive: to the left). Returns whether the photo moved along.
_SWIPE_JS = """(dx) => {
  const area = document.querySelector(".image-container");
  const touch = (type, x) => {
    const event = new Event(type, { bubbles: true });
    event.changedTouches = [{ screenX: x, screenY: 0 }];
    area.dispatchEvent(event);
  };
  touch("touchstart", 200);
  touch("touchend", 200 - dx);
  return /swiping-/.test(area.className);
}"""


# --- helpers ----------------------------------------------------------------------------------------


def _swipe_left(page: Page) -> bool:
    return bool(page.evaluate(_SWIPE_JS, 100))


def _swipe_right(page: Page) -> bool:
    return bool(page.evaluate(_SWIPE_JS, -100))


def _hold(page: Page, url: re.Pattern[str], start: Callable[[], object]) -> list[Route]:
    """Run ``start`` and wait for the request it sends to ``url``; that and later ones stay unanswered."""
    held: list[Route] = []
    page.route(url, lambda route: held.append(route))
    with page.expect_request(url):
        start()
    _wait_for_held(page, held)
    return held


def _record_api(page: Page) -> list[str]:
    """Collect every API request from now on as "METHOD /path", thumbnails excepted."""
    seen: list[str] = []

    def _on_request(request: Request) -> None:
        path = urlsplit(request.url).path
        if path.startswith("/api/") and not path.endswith("/thumbnail"):
            seen.append(f"{request.method} {path}")

    page.on("request", _on_request)
    return seen


def _analysis(text: str = ANSWER_TEXT, *, cached: bool = False) -> dict[str, Any]:
    """An analyze answer as the server builds it, with ``text`` as the caption of every platform."""
    return {
        "filename": FIRST,
        "description": "d",
        "mood": "m",
        "tags": [],
        "nsfw": False,
        "caption": text,
        "platform_captions": dict.fromkeys(E2E_PLATFORMS, text),
        "platform_limits": {"telegram": 1024, "email": 240},
        "sd_caption": None,
        "cached": cached,
    }


def _expect_editors(page: Page, text: str) -> None:
    for platform in E2E_PLATFORMS:
        expect(_editor(page, platform)).to_have_value(text)


def _fill_editors(page: Page, text: str) -> None:
    for platform in E2E_PLATFORMS:
        _editor(page, platform).fill(text)


def _expect_photo(page: Page, name: str) -> None:
    """The detail view shows the photo ``name``. Works after an analysis and for a viewer too, when the
    details panel has no "File:" line."""
    expect(page.locator("#panel-grid")).to_be_hidden()
    expect(page.locator("#image")).to_have_attribute("src", re.compile(rf"/api/images/{re.escape(name)}/thumbnail"))
    expect(page.locator("#image")).to_be_visible()


def _photo(page: Page) -> str:
    match = re.search(r"/api/images/([^/]+)/thumbnail", page.locator("#image").get_attribute("src") or "")
    assert match, "no photo on screen"
    return match.group(1)


def _wait_for_thumbnail(page: Page) -> None:
    page.wait_for_function("() => { const i = document.getElementById('image'); return i.complete && i.naturalWidth; }")


def _go_to_another(page: Page, move: Callable[[], object]) -> str:
    """Run ``move`` in publish mode and return the image it brought.

    The server shows every image once before it repeats one, so the first two moves always change it.
    """
    before = _photo(page)
    with page.expect_response(lambda r: RANDOM.search(r.url) is not None and r.ok, timeout=5_000):
        move()
    # Next is off while the page loads an image and on again once it has rendered it.
    expect(page.locator("#btn-next")).to_be_enabled()
    after = _photo(page)
    assert after != before
    return after


def _expect_position(page: Page, text: str) -> None:
    expect(page.locator("#position-indicator")).to_have_text(text)


def _add_admin_cookie(live_app: LiveApp, page: Page) -> None:
    from publisher_v2.web.auth import ADMIN_COOKIE_NAME, mint_admin_cookie_value

    value = mint_admin_cookie_value(host=live_app.host, email=ADMIN_EMAIL)
    page.context.add_cookies([{"name": ADMIN_COOKIE_NAME, "value": value, "url": live_app.base_url}])


def _open_curate(live_app: LiveApp, page: Page) -> None:
    """Open the page as an admin in curate mode, on the first image of the review list.

    Not ``open_admin_page``: that one waits for a random image, which curate mode never asks for.
    """
    _set_features(page, publish_enabled=False)
    _add_admin_cookie(live_app, page)
    page.goto(f"{live_app.base_url}/")
    _expect_position(page, "1 / 3")
    _expect_current(page, FIRST)
    expect(page.locator("#btn-keep")).to_be_enabled()


@pytest.fixture
def auto_view_app(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> LiveApp:
    """``live_app`` with auto-view on: a visitor without admin rights may see the images."""
    monkeypatch.setitem(E2E_ENV, "FEATURE_AUTO_VIEW", "true")
    app: LiveApp = request.getfixturevalue("live_app")
    return app


# --- AC1: nothing moves while a caption request runs ------------------------------------------------


@pytest.mark.parametrize(
    ("move", "curate"),
    [
        pytest.param(_swipe_left, False, id="swipe-left"),
        pytest.param(_swipe_right, True, id="swipe-right"),
        # Next is disabled during Analyze today too: a regression guard.
        pytest.param("#btn-next", False, id="next"),
        pytest.param("#btn-prev", True, id="previous"),
        pytest.param("#btn-back-to-grid", False, id="back-to-grid"),
        pytest.param("#btn-regenerate", False, id="regenerate"),
    ],
)
def test_pub120_nothing_moves_while_analyze_runs(
    live_app: LiveApp, page: Page, move: str | Callable[[Page], bool], curate: bool
) -> None:
    """AC1: while Analyze runs, a swipe or button sends no request, the image stays and gets its answer.

    Swipe right and Previous only do something in curate mode with an earlier image to go to, so they
    start on the second one. Regenerate is only offered after a cached answer, so every case starts
    with one.
    """
    if curate:
        _open_curate(live_app, page)
        page.locator("#btn-next").click()
        _expect_position(page, "2 / 3")
        _expect_current(page, SECOND)
        expect(page.locator("#btn-analyze")).to_be_enabled()
    else:
        open_admin_page(live_app, page)
    asked = _photo(page)
    earlier = _hold(page, ANALYZE, page.locator("#btn-analyze").click)
    earlier[0].fulfill(json=_analysis("an earlier, cached text", cached=True))
    _expect_editors(page, "an earlier, cached text")
    expect(page.locator("#btn-regenerate")).to_be_visible()
    expect(page.locator("#btn-analyze")).to_be_enabled()

    held = _hold(page, ANALYZE, page.locator("#btn-analyze").click)
    requests = _record_api(page)
    if isinstance(move, str):
        blocked = page.locator(move).is_disabled()
        if move == "#btn-next":
            # The browser's own click, which a disabled button ignores. A dispatched event would reach the
            # handler of a disabled button, which no operator can do, and make this guard red today.
            page.locator(move).evaluate("(button) => button.click()")
        else:
            page.locator(move).dispatch_event("click")
    else:
        blocked = not move(page)
    held[0].fulfill(json=_analysis())

    expect(page.locator("#btn-analyze")).to_be_enabled()
    assert requests == [], "a second request started while Analyze was running"
    assert blocked, "the button was not shown disabled, or the swipe was animated"
    _expect_photo(page, asked)
    _expect_editors(page, ANSWER_TEXT)


def test_pub120_nothing_moves_while_regenerate_runs(admin_page: Page) -> None:
    """AC1: the same for Regenerate: a swipe sends no request, and the image on screen gets its new text."""
    page = admin_page
    asked = _photo(page)
    earlier = _hold(page, ANALYZE, page.locator("#btn-analyze").click)
    earlier[0].fulfill(json=_analysis("an earlier, cached text", cached=True))
    _expect_editors(page, "an earlier, cached text")
    expect(page.locator("#btn-analyze")).to_be_enabled()

    held = _hold(page, ANALYZE, page.locator("#btn-regenerate").click)
    assert held[0].request.url.endswith("?force_refresh=true")
    requests = _record_api(page)
    animated = _swipe_left(page)
    held[0].fulfill(json=_analysis())

    expect(page.locator("#btn-analyze")).to_be_enabled()
    assert requests == [], "a second request started while Regenerate was running"
    assert not animated
    _expect_photo(page, asked)
    _expect_editors(page, ANSWER_TEXT)


# --- AC2: the publish dialog ------------------------------------------------------------------------


def test_pub120_publish_sends_the_image_the_dialog_was_opened_for(admin_page: Page) -> None:
    """AC2: Next pressed by keyboard behind the open publish dialog does nothing; confirming sends the
    captions of the image the dialog was opened for, to that image."""
    page = admin_page
    asked = _current_filename(page)
    _fill_editors(page, OWN_TEXT)
    page.locator("#btn-publish").click()
    confirm = page.get_by_role("button", name=CONFIRM_PUBLISH, exact=True)
    expect(confirm).to_be_visible()
    requests = _record_api(page)

    blocked = page.locator("#btn-next").is_disabled()
    page.locator("#btn-next").focus()
    page.keyboard.press("Enter")
    held = _hold(page, PUBLISH, confirm.click)
    body = held[0].request.post_data_json
    held[0].fulfill(status=500, json={"detail": "not sent"})

    expect(page.locator("#status")).to_have_text("not sent")
    expect(page.locator("#btn-publish")).to_be_enabled()
    assert requests == [f"POST /api/images/{asked}/publish"], "the page moved on behind the dialog"
    assert body == {"captions": dict.fromkeys(E2E_PLATFORMS, OWN_TEXT)}
    assert blocked, "Next was not shown disabled behind the dialog"
    _expect_current(page, asked)


# --- AC3: the review list ---------------------------------------------------------------------------


def test_pub120_keep_removes_only_its_own_image_from_the_review_list(live_app: LiveApp, page: Page) -> None:
    """AC3: a swipe during Keep does nothing; afterwards only the kept image has left the review list.

    The position ("1 / 2") and a walk to the end and back show which images are left.
    """
    _open_curate(live_app, page)
    held = _hold(page, KEEP, page.locator("#btn-keep").click)
    requests = _record_api(page)
    animated = _swipe_left(page)
    held[0].fulfill(json={"filename": FIRST, "destination_folder": "keep"})

    _expect_position(page, "1 / 2")
    _expect_current(page, SECOND)
    expect(page.locator("#btn-next")).to_be_enabled()
    assert requests == [f"GET /api/images/{SECOND}"], "more than the one next image was loaded"
    assert not animated

    page.locator("#btn-next").click()
    _expect_position(page, "2 / 2")
    _expect_current(page, THIRD)
    page.locator("#btn-prev").click()
    _expect_position(page, "1 / 2")
    _expect_current(page, SECOND)


# --- AC4: one image load at a time ------------------------------------------------------------------


@pytest.mark.parametrize("start", ["swipe", "next-button", "grid-tile"])
def test_pub120_a_second_swipe_does_not_start_a_second_load(admin_page: Page, start: str) -> None:
    """AC4: while an image is loading, however that load was started, a swipe starts no second load."""
    page = admin_page
    before = _photo(page)
    picked = next(name for name in SEED_IMAGES if name != before)
    if start == "grid-tile":
        open_grid(page)
        url, expected = re.compile(rf"/api/images/{re.escape(picked)}$"), f"GET /api/images/{picked}"
    else:
        url, expected = RANDOM, "GET /api/images/random"
    requests = _record_api(page)
    if start == "swipe":
        held = _hold(page, url, lambda: _swipe_left(page))
    elif start == "next-button":
        held = _hold(page, url, page.locator("#btn-next").click)
    else:
        held = _hold(page, url, page.locator(f'#grid-container [data-filename="{picked}"]').click)

    _swipe_left(page)
    held[0].fallback()

    expect(page.locator("#btn-next")).to_be_enabled()
    assert requests == [expected], "the second swipe started a load of its own"
    if start == "grid-tile":
        _expect_current(page, picked)
    else:
        assert _photo(page) != before


# --- AC5: the controls come back --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ending", "status", "still_admin"),
    [
        pytest.param(lambda r: r.fulfill(json=_analysis()), "Analysis complete", True, id="success"),
        pytest.param(lambda r: r.fulfill(status=500, json={"detail": "broken"}), "broken", True, id="server-error"),
        pytest.param(lambda r: r.fulfill(status=403, json={}), "session expired", False, id="403"),
        pytest.param(lambda r: r.abort(), "Failed to fetch", True, id="network-error"),
        # A 200 the page cannot render: the error comes from the page's own code.
        pytest.param(
            lambda r: r.fulfill(content_type="application/json", body="null"), "null", True, id="unusable-answer"
        ),
        pytest.param("cancel", "Publish cancelled.", True, id="cancelled-dialog"),
        pytest.param("break", "the dialog broke", True, id="dialog-error"),
    ],
)
def test_pub120_controls_work_again_after_each_ending(
    auto_view_app: LiveApp, page: Page, ending: Callable[[Route], None] | str, status: str, still_admin: bool
) -> None:
    """AC5: however an action ends, swipe and Next work again, and for an admin the grid and actions too.

    Auto-view is on because a 403 shows the page as a visitor sees it, who may then still navigate.
    "dialog-error" is an exception before the request: the browser's own ``confirm``, which Delete asks,
    is replaced by one that throws. A cancelled publish must send nothing; were it sent, the browser
    stops it before it reaches the app's publishers.
    """
    open_admin_page(auto_view_app, page)
    published: list[str] = []

    def _stop_publish(route: Route) -> None:
        published.append(route.request.url)
        route.abort()

    page.route(PUBLISH, _stop_publish)
    if ending == "cancel":
        page.locator("#btn-publish").click()
        page.get_by_role("button", name="Cancel", exact=True).click()
        expect(page.locator("#btn-publish")).to_be_enabled()
        assert published == [], "Cancel published the image"
    elif ending == "break":
        page.evaluate("() => { window.confirm = () => { throw new Error('the dialog broke'); }; }")
        page.locator("#btn-delete").click()
    else:
        assert callable(ending)
        ending(_hold(page, ANALYZE, page.locator("#btn-analyze").click)[0])
    expect(page.locator("#status")).to_contain_text(status)
    expect(page.locator("#btn-next")).to_be_enabled()

    _go_to_another(page, lambda: _swipe_left(page))
    shown = _go_to_another(page, page.locator("#btn-next").click)

    if not still_admin:
        expect(page.locator("#btn-analyze")).to_be_hidden()
        return
    for button in ADMIN_ACTIONS:
        expect(page.locator(button)).to_be_enabled()
    picked = next(name for name in SEED_IMAGES if name != shown)
    open_grid(page)
    page.locator(f'#grid-container [data-filename="{picked}"]').click()
    _expect_current(page, picked)
    assert published == []


# --- AC6: an answer for another image ---------------------------------------------------------------


def test_pub120_answer_for_another_image_is_not_applied(admin_page: Page) -> None:
    """AC6: an answer for an image no longer on screen leaves the editors alone, and the status names it.

    With AC1 in place an operator cannot get here, so the test changes the page's current image itself.
    """
    page = admin_page
    asked = _current_filename(page)
    other = next(name for name in SEED_IMAGES if name != asked)
    _fill_editors(page, OWN_TEXT)
    held = _hold(page, ANALYZE, page.locator("#btn-analyze").click)
    page.evaluate("(name) => { currentFilename = name; }", other)
    held[0].fulfill(json=_analysis())

    expect(page.locator("#btn-analyze")).to_be_enabled()
    _expect_editors(page, OWN_TEXT)
    expect(page.locator("#status")).to_contain_text(asked)


# --- AC7: what worked before still works ------------------------------------------------------------


@pytest.mark.parametrize("who", ["curate-admin", "viewer"])
def test_pub120_navigation_still_works(auto_view_app: LiveApp, page: Page, who: str) -> None:
    """AC7 (guard): with no request running, a curating admin walks the list and a viewer gets new images."""
    if who == "curate-admin":
        _open_curate(auto_view_app, page)
        page.locator("#btn-next").click()
        _expect_position(page, "2 / 3")
        _expect_current(page, SECOND)
        page.locator("#btn-prev").click()
        _expect_position(page, "1 / 3")
        _expect_current(page, FIRST)
        return
    with page.expect_response(RANDOM):
        page.goto(f"{auto_view_app.base_url}/")
    expect(page.locator("#image")).to_be_visible()
    expect(page.locator("#btn-next")).to_be_enabled()
    expect(page.locator("#admin-controls")).to_be_hidden()
    shown = [_photo(page)]
    for _ in range(2):
        shown.append(_go_to_another(page, page.locator("#btn-next").click))
    assert sorted(shown) == list(SEED_IMAGES)
    _expect_photo(page, shown[-1])


def test_pub120_an_early_swipe_does_not_replace_the_start_up_load(auto_view_app: LiveApp, page: Page) -> None:
    """AC7: a swipe before the page knows who is looking does nothing; the start-up load still opens the
    review list on its first image.

    A random image asked for by the swipe would stay unanswered, so the list's own image is what is read.
    """
    page.route(RANDOM, lambda route: None)
    _set_features(page, publish_enabled=False)
    _add_admin_cookie(auto_view_app, page)
    held = _hold(page, ADMIN_STATUS, lambda: page.goto(f"{auto_view_app.base_url}/"))
    requests = _record_api(page)
    _swipe_left(page)
    listing = _hold(page, IMAGE_LIST, held[0].continue_)
    # The admin controls are on screen by now, but the start-up load still runs.
    expect(page.locator("#btn-keep")).to_be_visible()
    shown_disabled = [page.locator(button).is_disabled() for button in ("#btn-keep", "#btn-next")]
    listing[0].continue_()

    _expect_position(page, "1 / 3")
    _expect_current(page, FIRST)
    expect(page.locator("#btn-keep")).to_be_enabled()
    assert requests == ["GET /api/images/list", f"GET /api/images/{FIRST}"], "the early swipe started a load"
    assert shown_disabled == [True, True], "the controls looked usable before the start-up load was done"


# --- AC8: the previous photo ------------------------------------------------------------------------


@pytest.mark.parametrize("thumbnail", ["loads", "fails"])
def test_pub120_previous_photo_is_hidden_while_the_next_one_loads(admin_page: Page, thumbnail: str) -> None:
    """AC8: once the next image is current its predecessor's photo is gone, without the page moving; the
    photo area shows again when the new thumbnail has loaded or failed."""
    page = admin_page
    area, photo = page.locator(".image-container"), page.locator("#image")
    _wait_for_thumbnail(page)
    expect(photo).to_be_visible()
    before, box = _photo(page), area.bounding_box()
    assert box

    held = _hold(page, THUMBNAIL, page.locator("#btn-next").click)
    expect(page.locator("#btn-keep")).to_be_enabled()
    after = _photo(page)
    assert after != before
    _expect_current(page, after)

    expect(photo).to_be_hidden()
    loading_box = area.bounding_box()
    assert loading_box and loading_box["height"] == box["height"]

    if thumbnail == "loads":
        held[0].fulfill(content_type="image/jpeg", body=jpeg_bytes())
    else:
        held[0].abort()
    expect(photo).to_be_visible()


def test_pub120_photo_shows_again_after_the_placeholder(admin_page: Page) -> None:
    """AC8: the next image is still loading its photo when a failed Next puts the placeholder there; when
    that same image then comes back, its photo is visible."""
    page = admin_page
    photo, placeholder = page.locator("#image"), page.locator("#image-placeholder")
    _wait_for_thumbnail(page)
    page.route(THUMBNAIL, lambda route: None)
    with page.expect_response(RANDOM) as answered:
        page.locator("#btn-next").click()
    image = answered.value.json()
    _expect_current(page, image["filename"])
    expect(photo).to_be_hidden()

    page.route(RANDOM, lambda route: route.fulfill(status=500, json={"detail": "no image now"}))
    page.locator("#btn-next").click()
    expect(page.locator("#status")).to_have_text("no image now")
    expect(placeholder).to_be_visible()

    page.unroute(THUMBNAIL)
    page.route(RANDOM, lambda route: route.fulfill(json=image))
    page.locator("#btn-next").click()
    _expect_current(page, image["filename"])
    _expect_photo(page, image["filename"])
    expect(placeholder).to_be_hidden()


def test_pub120_same_photo_loaded_again_stays_visible(admin_page: Page) -> None:
    """AC8: when Next brings the image already on screen, its photo stays visible, without a flicker."""
    page = admin_page
    _wait_for_thumbnail(page)
    expect(page.locator("#image")).to_be_visible()
    shown = _photo(page)
    src = page.locator("#image").get_attribute("src")
    page.evaluate(
        """() => {
          const photo = document.getElementById("image");
          window.testHidden = 0;
          new MutationObserver(() => {
            if (getComputedStyle(photo).visibility === "hidden") window.testHidden += 1;
          }).observe(photo, { attributes: true });
        }"""
    )
    again = {"filename": shown, "thumbnail_url": src, "temp_url": None}
    page.route(RANDOM, lambda route: route.fulfill(json=again))
    with page.expect_response(RANDOM):
        page.locator("#btn-next").click()

    # The original link went with this answer, which shows that the page has rendered it.
    expect(page.locator("#btn-fullsize")).to_be_hidden()
    expect(page.locator("#btn-next")).to_be_enabled()
    _expect_photo(page, shown)
    assert page.locator("#image").get_attribute("src") == src
    assert page.evaluate("window.testHidden") == 0, "the photo was hidden although it did not change"


# --- AC9: Full Size ---------------------------------------------------------------------------------


@pytest.mark.parametrize("can_share", [True, False], ids=["shared", "opened-in-a-tab"])
def test_pub120_full_size_shares_the_name_of_its_own_photo(admin_page: Page, can_share: bool) -> None:
    """AC9: moving on while Full Size prepares a photo still shares that photo under its own name, or
    opens that photo when the browser cannot share files."""
    page = admin_page
    asked = _photo(page)
    page.evaluate(
        """(canShare) => {
          window.testShared = [];
          window.testOpened = [];
          const define = (name, value) => Object.defineProperty(navigator, name, { value, configurable: true });
          define("canShare", () => canShare);
          define("share", async ({ files, text }) => {
            window.testShared.push({ name: files[0].name, text, content: await files[0].text() });
          });
          window.open = (url) => { window.testOpened.push(url); return null; };
        }""",
        can_share,
    )
    held = _hold(page, ORIGINAL, page.locator("#btn-fullsize").click)
    link = held[0].request.url
    assert f"/{asked}?" in link
    _go_to_another(page, page.locator("#btn-next").click)
    held[0].fulfill(headers={"Access-Control-Allow-Origin": "*"}, content_type="image/jpeg", body=f"the photo {asked}")

    expect(page.locator("#status")).to_have_text("Shared successfully." if can_share else "Opened in new tab.")
    shared, opened = page.evaluate("[window.testShared, window.testOpened]")
    if can_share:
        assert shared == [{"name": asked, "text": asked, "content": f"the photo {asked}"}]
        assert opened == []
    else:
        assert (shared, opened) == ([], [link])
