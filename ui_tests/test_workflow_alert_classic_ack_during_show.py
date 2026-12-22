# test_workflow_alert_classic_ack_during_show.py
"""
UI test for a workflow alert acknowledged elsewhere while its modal is still opening.
Version: 1.0.336
Implemented in: 1.0.336

Bootstrap ignores Modal.hide() during the show transition. These cases check that an alert
retired in that window (by a poll or a broadcast acknowledgment) still closes once the modal is
shown, and that the held close never hides a different alert.
"""

import re

import pytest

from test_workflow_alert_classic_acknowledgment import (
    OfflineWorkflowAlertHarness,
    _alert,
    _require_playwright,
)


# A long show transition makes "still opening" a wide, certain window rather than a race. Bootstrap
# reads the dialog's computed transition duration, so the modal's own events keep their order.
SLOW_SHOW_SETUP = """
(() => {
    const style = document.createElement('style');
    style.textContent = '#workflowAlertModal .modal-dialog { transition-duration: 1.5s !important; }';
    document.head.appendChild(style);

    // Recorded in the capture phase so each event is logged before the page's own handler runs
    // (the page's shown handler may hide at once, and its hidden handler may show the next alert).
    window.__modalEvents = [];
    ['show', 'shown', 'hide', 'hidden'].forEach(name => {
        document.addEventListener(`${name}.bs.modal`, event => {
            if (event.target.id === 'workflowAlertModal') {
                window.__modalEvents.push(name);
            }
        }, true);
    });

    const soundManager = window.simpleChatWorkflowAlertSound;
    const originalStop = soundManager.stop;
    window.__stoppedSoundIds = [];
    soundManager.stop = function(notificationId) {
        window.__stoppedSoundIds.push(String(notificationId));
        return originalStop.apply(this, arguments);
    };
})();
"""

MODAL = "#workflowAlertModal"


def _event_count(page, name):
    return page.evaluate(f"window.__modalEvents.filter(name => name === '{name}').length")


def _open_slowly(harness, alert):
    """Deliver one alert and return once its modal has started, but not finished, opening."""
    page = harness.page
    page.evaluate(SLOW_SHOW_SETUP)
    harness.alerts = [alert]
    harness.refresh_alerts()
    page.wait_for_function("window.__modalEvents.includes('show')")
    assert _event_count(page, "shown") == 0, "the modal finished opening before the test could act"


def _assert_closed_after_shown(page, expect, alert_id):
    # The modal is not displayed until its backdrop fades in, so wait on the close itself.
    page.wait_for_function("window.__modalEvents.includes('hidden')", timeout=5000)
    expect(page.locator(MODAL)).not_to_be_visible()
    events = page.evaluate("window.__modalEvents")
    assert events[:4] == ["show", "shown", "hide", "hidden"], events
    assert alert_id in page.evaluate("window.__stoppedSoundIds")
    # Retired elsewhere, so the closed alert must not come back as a banner.
    expect(page.locator("#workflowAlertAckBanner")).not_to_be_visible()


@pytest.mark.ui
def test_poll_that_retires_the_alert_during_show_closes_it_once_shown():
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    alert = _alert("poll-during-show", require_acknowledgment=True, sound="repeat", priority="critical")

    with OfflineWorkflowAlertHarness(None, playwright_sync, []) as harness:
        page = harness.page
        _open_slowly(harness, alert)

        harness.alerts = []
        harness.refresh_alerts()
        page.wait_for_function("window.__stoppedSoundIds.includes('poll-during-show')")
        assert _event_count(page, "shown") == 0, "the poll landed after the modal had opened"

        _assert_closed_after_shown(page, expect, "poll-during-show")


@pytest.mark.ui
def test_broadcast_acknowledgment_during_show_closes_the_alert_once_shown():
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    alert = _alert("broadcast-during-show", require_acknowledgment=True, sound="repeat", priority="critical")

    with OfflineWorkflowAlertHarness(None, playwright_sync, []) as harness:
        page = harness.page
        _open_slowly(harness, alert)

        # The server no longer returns it either, so a background poll agrees with the broadcast.
        harness.alerts = []
        page.evaluate(
            """
            new BroadcastChannel('simplechat.workflowAlerts').postMessage({
                type: 'acknowledged',
                ids: ['broadcast-during-show']
            });
            """
        )
        page.wait_for_function("window.__stoppedSoundIds.includes('broadcast-during-show')")
        assert _event_count(page, "shown") == 0, "the broadcast landed after the modal had opened"

        _assert_closed_after_shown(page, expect, "broadcast-during-show")


@pytest.mark.ui
def test_held_close_does_not_hide_a_different_alert_shown_next():
    # The page cannot swap the modal to another alert mid-show (the next alert waits for
    # hidden.bs.modal), so the closest real path is a poll that retires the opening alert and
    # brings a new one in the same answer: the new one must open after and stay open.
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    retired = _alert("retired-during-show", require_acknowledgment=True, sound="repeat", priority="critical")
    arriving = _alert("arrives-during-show", require_acknowledgment=True, sound="off", priority="high")

    with OfflineWorkflowAlertHarness(None, playwright_sync, []) as harness:
        page = harness.page
        _open_slowly(harness, retired)

        harness.alerts = [arriving]
        harness.refresh_alerts()
        page.wait_for_function("window.__stoppedSoundIds.includes('retired-during-show')")
        assert _event_count(page, "shown") == 0, "the poll landed after the modal had opened"

        page.wait_for_function(
            "window.__modalEvents.filter(name => name === 'shown').length === 2", timeout=8000
        )
        events = page.evaluate("window.__modalEvents")
        assert events == ["show", "shown", "hide", "hidden", "show", "shown"], events
        expect(page.locator("#workflowAlertModalLabel")).to_have_text("Alert arrives-during-show")
        expect(page.locator(MODAL)).to_have_class(re.compile(r"\bshow\b"))
        expect(page.locator(MODAL)).to_be_visible()


@pytest.mark.ui
def test_held_close_is_dropped_when_the_alert_is_pending_again_by_shown():
    # A broadcast retires the opening alert, then a complete poll still returns it as pending.
    # The re-check at shown.bs.modal keeps it open instead of closing a live alert.
    playwright_sync = _require_playwright()
    expect = playwright_sync.expect
    alert = _alert("pending-again", require_acknowledgment=True, sound="repeat", priority="critical")

    with OfflineWorkflowAlertHarness(None, playwright_sync, []) as harness:
        page = harness.page
        _open_slowly(harness, alert)

        page.evaluate(
            """
            new BroadcastChannel('simplechat.workflowAlerts').postMessage({
                type: 'acknowledged',
                ids: ['pending-again']
            });
            """
        )
        page.wait_for_function("window.__stoppedSoundIds.includes('pending-again')")
        played_before = page.evaluate("window.__workflowAlertPlayed.length")
        harness.refresh_alerts()
        # The page tracks the returned alert as pending again, which starts its sound again.
        page.wait_for_function(f"window.__workflowAlertPlayed.length > {played_before}")
        assert _event_count(page, "shown") == 0, "the poll landed after the modal had opened"

        page.wait_for_function("window.__modalEvents.includes('shown')", timeout=5000)
        assert page.evaluate("window.__modalEvents") == ["show", "shown"]
        expect(page.locator(MODAL)).to_be_visible()
        expect(page.locator("#workflowAlertModalLabel")).to_have_text("Alert pending-again")
