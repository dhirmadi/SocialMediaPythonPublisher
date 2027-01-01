"""PUB-139: the page names the rule that a kept caption broke. Analyze is answered in the browser."""

from __future__ import annotations

import json
from typing import Any

import pytest
from playwright.sync_api import Page, Route, expect

pytestmark = pytest.mark.e2e

DONE = "Analysis complete; caption generated."


@pytest.mark.parametrize(
    ("broken", "note"),
    [
        (None, ""),
        ({"telegram": "invented_sound"}, " No draft passed every rule. Check Telegram (invented sound)."),
        (
            {"telegram": "frame_word", "email": "<b>new</b>"},
            ' No draft passed every rule. Check Telegram (uses the word "frame"), FetLife (email) (rule not named).',
        ),
    ],
)
def test_activity_line_names_the_broken_rule(admin_page: Page, broken: Any, note: str) -> None:
    body = {
        "filename": "x", "description": "d", "mood": "m", "tags": [], "nsfw": False, "caption": "Text.",
        "platform_captions": {"telegram": "Text."}, "cached": False, "broken_rules": broken,
    }  # fmt: skip

    def _fulfill(route: Route) -> None:
        route.fulfill(content_type="application/json", body=json.dumps(body))

    admin_page.route("**/api/images/*/analyze", _fulfill)
    admin_page.locator("#btn-analyze").click()

    expect(admin_page.locator("#panel-activity")).to_contain_text(DONE + note)
    if not note:
        expect(admin_page.locator("#panel-activity")).not_to_contain_text("No draft")
