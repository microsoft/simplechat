# test_v2_notifications_row_action_focus.py
"""
Browser regression for where the keyboard goes after a row's button on the V2 Notifications page.
Version: 1.0.336
Implemented in: 1.0.336

Mark read and Dismiss are disabled while their change is on its way, which drops the keyboard on
the page, and the list is then read again. Once that read has been drawn, the keyboard goes to the
changed row's first control, or to the list when the row has gone. The page used to wait one frame
after the read answered, so a device that drew the answer later than that put the keyboard on a
control of the old row, which the answer then removed, leaving the keyboard on the page. These
tests hold back the render of the read's answer, as a slow device would, so the frame always comes
first, and check that the keyboard still lands where it should:

- a notice marked read keeps its row, and the keyboard lands on that row's first control;
- a dismissed notice loses its row, and the keyboard lands in the list.

They reuse the Notifications page harness from test_v2_notifications_page.py: the real page,
stores and notification runtime, with only the HTTP answers replaced.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.playwright_connection import connect_options  # noqa: F401
from ui_tests.test_v2_notifications_page import (
    harness,  # noqa: F401
    harness_assets,  # noqa: F401
    plain_notice,
)


pytestmark = pytest.mark.ui

# React schedules its renders through a MessageChannel. Holding each message back this long puts
# the render of the read's answer after the next frame, as on a device that draws late.
RENDER_DELAY_MS = 150
HOLD_RENDERS = """(delay) => {
    const original = MessagePort.prototype.postMessage;
    window.__releaseRenders = () => { MessagePort.prototype.postMessage = original; };
    MessagePort.prototype.postMessage = function (...args) {
        window.setTimeout(() => original.apply(this, args), delay);
    };
}"""


def focused_row(harness):
    return harness.js("() => document.activeElement?.closest('li')?.dataset.notificationId ?? null")


def focus_in_list(harness):
    return harness.js(
        "() => Boolean(document.activeElement?.closest('[data-testid=\"notifications-results\"]'))"
    )


def press_and_draw_the_answer_late(harness, notice_id, name):
    """Press a row's button, hold the list read it starts, then answer it with its render held."""
    held = []
    answer_list = harness.answer_list
    harness.answer_list = lambda route, query: held.append((route, query))
    harness.action(notice_id, name).focus()
    harness.page.keyboard.press("Enter")
    harness.wait_for(lambda: len(held) == 1, f"{name} did not read the list again.")
    harness.answer_list = answer_list
    harness.js(HOLD_RENDERS, RENDER_DELAY_MS)
    try:
        for route, query in held:
            answer_list(route, query)
        harness.settled()
    finally:
        harness.js("() => window.__releaseRenders()")


def test_marking_read_on_a_slow_device_keeps_the_keyboard_on_the_row(harness):
    for number in range(1, 4):
        harness.add(plain_notice(number))
    harness.open("/notifications")
    harness.settled()

    press_and_draw_the_answer_late(harness, "n-002", "read")
    expect(harness.row("n-002")).to_have_attribute("data-unread", "false")
    harness.wait_for(
        lambda: focused_row(harness) == "n-002",
        "Focus did not land on the row that was marked read.",
    )


def test_dismissing_on_a_slow_device_keeps_the_keyboard_in_the_list(harness):
    for number in range(1, 4):
        harness.add(plain_notice(number))
    harness.open("/notifications")
    harness.settled()

    press_and_draw_the_answer_late(harness, "n-002", "dismiss")
    expect(harness.row("n-002")).to_have_count(0)
    harness.wait_for(
        lambda: focus_in_list(harness),
        "Focus left the list with the dismissed row.",
    )
