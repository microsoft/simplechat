#!/usr/bin/env python3
# test_admin_saved_item_settings.py
"""
Browser coverage for the saved item settings on the V2 admin page.
Version: 1.0.475
Implemented in: 1.0.475

This test ensures that an administrator can choose which kinds of saved item search finds, that adding older
conversations to "Used in" asks for the cost first, shows its progress and can be stopped and carried on,
and that a refusal is shown.
"""

import json
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from v2_admin_settings import AdminSettingsFixture, connect_options  # noqa: E402,F401


pytestmark = pytest.mark.ui

ENDPOINT = "/api/admin/document-usage/backfill"
ARTIFACTS = "admin_saved_item_settings"


class Backfill:
    """The route, answering from memory."""

    def __init__(self):
        self.actions = []
        self.refuse = None
        self.state = {
            "status": "not_started", "measured_at": None, "conversations": None, "uses": None,
            "measure_request_units": None, "estimated_request_units": None, "conversations_done": None,
            "uses_done": None, "uses_failed": None, "request_units": None,
        }

    def __call__(self, route):
        if route.request.method == "POST":
            action = json.loads(route.request.post_data)["action"]
            self.actions.append(action)
            if self.refuse:
                route.fulfill(status=409, json={"success": False, "error": self.refuse})
                return
            self.state.update({
                "measure": {"measured_at": "2026-12-23T10:00:00Z", "conversations": 1200, "uses": 5000,
                            "measure_request_units": 42.5, "estimated_request_units": 50000},
                "start": {"status": "running", "conversations_done": 400, "request_units": 13200, "uses_failed": 0},
                "stop": {"status": "stopped"},
            }[action])
        route.fulfill(json={"success": True, "backfill": self.state})


def walk_through(page, root, backfill):
    expect(root.get_by_text("Not added yet.")).to_be_visible()
    expect(root.get_by_role("button", name="Add older conversations")).to_have_count(0)
    root.get_by_role("button", name="Check the cost", exact=True).click()
    expect(root.get_by_text("1,200 conversations cite documents 5,000 times.")).to_be_visible()
    expect(root.get_by_text("Adding them should use about 50,000 request units.")).to_be_visible()
    root.get_by_role("button", name="Add older conversations").click()
    expect(root.get_by_text("Adding older conversations: 400 of 1,200 conversations done.")).to_be_visible()
    root.get_by_role("button", name="Stop", exact=True).click()
    expect(root.get_by_text("Stopped after 400 of 1,200 conversations.")).to_be_visible()
    backfill.refuse = "Try again in a moment."
    root.get_by_role("button", name="Carry on").click()
    expect(root.get_by_role("alert")).to_have_text("Try again in a moment.")
    assert backfill.actions == ["measure", "start", "stop", "start"]


@pytest.fixture
def admin(page):
    fixture = AdminSettingsFixture(page, sections={"workspaces": ("personal-workspaces-section",)})
    fixture.backfill = Backfill()
    fixture.extra_routes.update({("GET", ENDPOINT): fixture.backfill, ("POST", ENDPOINT): fixture.backfill})
    yield fixture
    fixture.errors[:] = [error for error in fixture.errors if "status of 409" not in error]
    fixture.assert_clean()


@pytest.mark.parametrize("width", [1440, 390])
def test_the_page_offers_both(admin, width):
    admin.open(width=width, ready_region="Personal Workspaces")
    page = admin.page
    for name in ("Maps", "Charts", "Diagrams", "Generated images"):
        expect(page.get_by_role("checkbox", name=name, exact=True)).to_be_checked()
    walk_through(page, page.locator(".admin-field", has_text="Older Conversations in Used In"), admin.backfill)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    admin.capture(f"modern-{width}", ARTIFACTS)


def test_a_finished_run_can_only_be_measured_again(admin):
    admin.backfill.state.update({
        "status": "complete", "measured_at": "2026-12-23T10:00:00Z", "conversations": 1, "uses": 3,
        "conversations_done": 1, "uses_failed": 1, "request_units": 33,
    })
    admin.open(width=1440, ready_region="Personal Workspaces")
    root = admin.page.locator(".admin-field", has_text="Older Conversations in Used In")
    expect(root.get_by_text("1 older conversation added to Used in.")).to_be_visible()
    expect(root.get_by_text("1 use could not be added.")).to_be_visible()
    expect(root.get_by_role("button")).to_have_count(1)
    expect(root.get_by_role("button", name="Check the cost again")).to_be_visible()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
