# test_v2_notifications_try_again_focus.py
"""
Browser regressions for where the keyboard goes after Try again on the V2 Notifications page.
Version: 1.0.336
Implemented in: 1.0.336

Try again's explanation, and the button on it, go while the read is on its way, so the keyboard
waits in the list. A read that fails again brings the button back, and the keyboard returns to
it once the explanation has been drawn, however long a slow device takes to draw it. These tests
cover:

- a retry that fails again on a CPU slowed four times returns the keyboard to Try again, on a
  desktop and a phone viewport;
- a reader who moves the keyboard elsewhere while the retry is on its way keeps it there;
- a read that fails for any other reason -- the first load, a filter change, Refresh, or a later
  failure after a Try again that worked -- never moves the keyboard to Try again.

They reuse the Notifications page harness from test_v2_notifications_page.py: the real page,
stores and notification runtime, with only the HTTP answers replaced.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.playwright_connection import connect_options  # noqa: F401
from ui_tests.test_v2_notifications_page import (
    VIEWPORTS,
    harness,  # noqa: F401
    harness_assets,  # noqa: F401
    plain_notice,
)


pytestmark = pytest.mark.ui

# Long enough for a misplaced focus move, which would follow the read within a frame or two, to land.
SETTLE_MS = 400


def retry_button(harness):
    return harness.page.locator("[data-notifications-error]").get_by_role("button", name="Try again")


def hold_failing_reads(harness):
    """Keep failing list reads waiting, as a slow server's would, until `release` answers them."""
    held = []
    answer_list = harness.answer_list

    def answer(route, query):
        if harness.list_failure and harness.hold_lists:
            harness.list_queries.append(query)
            held.append(route)
            return
        answer_list(route, query)

    def release():
        assert held, "No failing list read was held."
        harness.expected_http_failures.add(("/api/notifications", 500))
        waiting, held[:] = list(held), []
        for route in waiting:
            route.fulfill(status=500, json={"success": False, "error": "Failed to fetch notifications"})

    harness.answer_list = answer
    return held, release


@pytest.mark.parametrize("viewport", VIEWPORTS)
def test_a_retry_that_fails_again_on_a_slow_device_returns_the_keyboard_to_try_again(harness, viewport):
    harness.add(plain_notice(1))
    harness.list_failure = True
    harness.open("/notifications", **viewport)
    harness.settled()
    retry = retry_button(harness)
    expect(retry).to_be_visible()

    # A slow device: the failure is drawn well after the read has answered.
    session = harness.page.context.new_cdp_session(harness.page)
    session.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    try:
        for attempt in range(2):
            retry.focus()
            reads = len(harness.list_queries)
            harness.page.keyboard.press("Enter")
            harness.wait_for(lambda: len(harness.list_queries) == reads + 1, f"Try again {attempt + 1} did not read the list.")
            harness.settled()
            expect(retry).to_be_visible()
            harness.expect_focus(retry, "Try again")
    finally:
        session.send("Emulation.setCPUThrottlingRate", {"rate": 1})


def test_focus_moved_elsewhere_during_the_retry_is_not_taken_back(harness):
    harness.add(plain_notice(1))
    harness.list_failure = True
    harness.open("/notifications")
    harness.settled()
    retry = retry_button(harness)
    expect(retry).to_be_visible()
    held, release = hold_failing_reads(harness)

    retry.focus()
    harness.hold_lists = True
    harness.page.keyboard.press("Enter")
    harness.wait_for(lambda: len(held) == 1, "Try again did not read the list.")
    harness.expect_focus(harness.results, "the list of notifications")

    # The reader goes on to the search box while the read is on its way, and the read then fails.
    harness.search.focus()
    harness.hold_lists = False
    release()
    harness.settled()
    expect(retry).to_be_visible()
    harness.page.wait_for_timeout(SETTLE_MS)
    harness.expect_focus(harness.search, "Search notifications")


def test_a_failure_not_started_by_try_again_leaves_the_keyboard_where_it_is(harness):
    for number in range(1, 4):
        harness.add(plain_notice(number))
    harness.list_failure = True
    harness.open("/notifications")
    harness.settled()
    retry = retry_button(harness)

    # The first load fails with nothing focused: the page does not reach for Try again.
    expect(retry).to_be_visible()
    harness.page.wait_for_timeout(SETTLE_MS)
    assert harness.active() == "BODY", f"The first failed load moved focus to {harness.active()}."

    # A Try again that works, then failures that are not Try again's, with focus parked where a
    # Try again would leave it. A spent or stale request to return to the button must not act.
    harness.list_failure = False
    retry.click()
    expect(harness.row("n-001")).to_be_visible()
    expect(retry).to_have_count(0)

    harness.list_failure = True
    harness.results.focus()
    # Pressed without taking the keyboard, so focus stays parked on the list.
    harness.filter("unread").dispatch_event("click")
    harness.settled()
    expect(retry).to_be_visible()
    harness.page.wait_for_timeout(SETTLE_MS)
    harness.expect_focus(harness.results, "the list of notifications")

    harness.list_failure = False
    harness.filter("all").dispatch_event("click")
    expect(harness.row("n-001")).to_be_visible()
    # Refresh ignores a press while a read is loading, so the filter's read must have settled.
    harness.settled()
    harness.list_failure = True
    harness.js("() => document.activeElement && document.activeElement.blur()")
    harness.refresh.dispatch_event("click")
    expect(retry).to_be_visible()
    harness.page.wait_for_timeout(SETTLE_MS)
    assert harness.active() == "BODY", f"A failed refresh moved focus to {harness.active()}."
