"""The Full Size button is offered only when the image response carries an original link.

``temp_url`` is ``null`` for visitors without an admin session (``web/test_original_link_admin_only.py``
pins the API side). The harness's live app runs in admin mode, so the start-up random-image response
is the real one with ``temp_url`` rewritten in the browser (``page.route``).
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, Route, expect

from .conftest import LiveApp, open_admin_page

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("temp_url", "visible"),
    [
        pytest.param(None, False, id="no-link"),
        pytest.param("keep", True, id="link-unchanged"),
    ],
)
def test_full_size_button_hidden_without_original_link(
    live_app: LiveApp, page: Page, temp_url: str | None, visible: bool
) -> None:
    """``temp_url: null`` leaves the Full Size button hidden; a set link shows it as before."""

    def _rewrite(route: Route) -> None:
        response = route.fetch()
        data = response.json()
        if temp_url != "keep":
            data["temp_url"] = temp_url
        route.fulfill(response=response, json=data)

    page.route("**/api/images/random", _rewrite)
    open_admin_page(live_app, page)

    expect(page.locator("#image")).to_be_visible()
    button = page.locator("#btn-fullsize")
    if visible:
        expect(button).to_be_visible()
    else:
        expect(button).to_be_hidden()
