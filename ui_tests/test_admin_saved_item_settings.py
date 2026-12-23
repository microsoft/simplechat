#!/usr/bin/env python3
# test_admin_saved_item_settings.py
"""
Browser coverage for the saved item settings on both admin pages.
Version: 1.0.421
Implemented in: 1.0.421

This test ensures that an administrator can choose which kinds of saved item search finds, that adding older
conversations to "Used in" asks for the cost first, shows its progress and can be stopped and carried on,
and that a refusal is shown. The classic part loads the real pane markup and module on a bare page.
"""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from jinja2 import Environment
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from v2_admin_settings import AdminSettingsFixture, connect_options  # noqa: E402,F401


pytestmark = pytest.mark.ui

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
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
def test_the_modern_page_offers_both(admin, width):
    admin.open(width=width, ready_region="Personal Workspaces")
    page = admin.page
    for name in ("Maps", "Charts", "Diagrams", "Generated images"):
        expect(page.get_by_role("checkbox", name=name, exact=True)).to_be_checked()
    walk_through(page, page.locator(".admin-field", has_text="Older Conversations in Used In"), admin.backfill)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    admin.capture(f"modern-{width}", ARTIFACTS)


@pytest.fixture
def classic(page):
    pane = (APP / "templates" / "admin" / "_panes" / "workspace-types.html").read_text(encoding="utf-8")
    start = pane.index('<fieldset class="mb-2" aria-describedby="artifact_search_types_help">')
    end = pane.index("</section>", start) + len("</section>")
    markup = Environment(autoescape=True).from_string(pane[start:end]).render(
        settings={"artifact_search_types": ["map", "chart"]},
    )
    html = (
        '<!doctype html><html><head><link rel="stylesheet" href="/static/css/bootstrap.min.css"></head>'
        f'<body class="p-3">{markup}<script type="module" src="/static/js/admin/admin_usage_backfill.js"></script></body></html>'
    )
    backfill = Backfill()

    def handle(route):
        path = urlsplit(route.request.url).path
        if path == "/page.html":
            route.fulfill(content_type="text/html", body=html)
        elif path == ENDPOINT:
            backfill(route)
        elif (APP / path.lstrip("/")).is_file():
            route.fulfill(path=str(APP / path.lstrip("/")))
        else:
            route.fulfill(status=404, body="")

    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", handle)
    page.goto("https://simplechat.test/page.html")
    page.backfill = backfill
    yield page
    assert errors == []


def test_the_classic_page_offers_both(classic):
    for name, checked in (("Maps", True), ("Charts", True), ("Diagrams", False), ("Generated images", False)):
        expect(classic.get_by_role("checkbox", name=name, exact=True)).to_be_checked(checked=checked)
    walk_through(classic, classic.locator("#document-usage-backfill"), classic.backfill)


def test_a_finished_run_can_only_be_measured_again(classic):
    classic.backfill.state.update({
        "status": "complete", "measured_at": "2026-12-23T10:00:00Z", "conversations": 1, "uses": 3,
        "conversations_done": 1, "uses_failed": 1, "request_units": 33,
    })
    classic.reload()
    root = classic.locator("#document-usage-backfill")
    expect(root.get_by_role("status")).to_have_text(
        "1 older conversation added to Used in. 1 use could not be added. 33 request units used.")
    expect(root.get_by_role("button")).to_have_count(1)
    expect(root.get_by_role("button", name="Check the cost again")).to_be_visible()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
