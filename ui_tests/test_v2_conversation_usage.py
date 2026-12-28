# test_v2_conversation_usage.py
"""
Browser test for the workspace Conversations list and its notices.
Version: 1.0.356
Implemented in: 1.0.356

This test ensures that a group's owner finds Conversations only while the list is on, that the
list shows who, when and which documents, that a search is sent once when it is applied, that a
refused export is explained on the page, that Control Center reads through the administrator
route, that personal and public workspaces have the list too, that the workspace page and chat
say who can list conversations, and that Admin Settings shows and restarts the reading of past
conversations. It uses the built local bundle with intercepted APIs.
"""

import re
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from data_lifecycle_admin import DataLifecycleAdminFixture  # noqa: E402
from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.public_settings import PublicSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.fixtures.workspace_authoring import OWNER_ID, SPA_INDEX, WorkspaceAuthoringFixture
from ui_tests.test_v2_control_center_groups import GroupsFixture


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "conversation_usage"
TITLE = "Vendor payments <img src=x onerror=alert(1)>"
FEATURES = ("enable_workspace_conversation_usage_index", "enable_group_workspace_conversation_visibility")


def usage_row(number, **values):
    return {
        "conversation_id": f"conversation-{number}", "conversation_kind": "personal",
        "conversation_title": TITLE, "conversation_state": "active", "state_changed_at": None,
        "user": {"id": "ana", "display_name": "Ana Analyst", "email": "ana@example.test"},
        "first_used_at": "2026-11-02T10:00:00Z", "last_used_at": "2026-12-01T10:00:00Z",
        "turn_count": 4, "sources": ["chat"], "backfilled": False, "document_count": 1,
        "documents_truncated": False, "other_workspace_count": 1,
        "documents": [{"document_id": "doc-1", "title": "Ledger 2026", "file_name": "ledger.pdf",
                       "relation": "owner", "classification": "", "turn_count": 4}],
        **values,
    }


class UsageFixture(GroupSettingsFixture):
    """The group shell with the conversation list turned on and its routes served."""

    def __init__(self, page):
        self.listed = True
        super().__init__(page)
        self.usage_reads = []
        self.export_refused = False
        self.rows = [
            usage_row(1),
            usage_row(2, conversation_title="", conversation_state="deleted", backfilled=True, turn_count=0),
        ]
        self.set_listed(True)

    def set_listed(self, listed):
        """Turn the list on or off, as the server reports it: in the features and the section."""
        self.listed = listed
        sections = self.groups["group-a"]["sections"]
        sections.pop("conversations", None)
        if listed:
            sections["conversations"] = {"group": "manage", "enabled": True, "can_manage": False, "reason": None}

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"].update({name: self.listed for name in FEATURES})
        return payload

    def _route(self, route):
        parsed = urlsplit(route.request.url)
        if "/conversation-usage" not in parsed.path:
            super()._route(route)
            return
        self.usage_reads.append((parsed.path, parse_qs(parsed.query)))
        if not parsed.path.endswith("export.csv"):
            route.fulfill(json={"conversations": self.rows, "page": 1, "page_size": 25, "total": len(self.rows)})
        elif self.export_refused:
            route.fulfill(status=503, json={"error": "This access could not be recorded. Try again."})
        else:
            route.fulfill(content_type="text/csv", body="Conversation ID\r\nconversation-1\r\n")


@pytest.fixture
def usage_ui(page):
    fixture = UsageFixture(page)
    yield fixture


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_an_owner_reads_searches_and_exports_the_list(usage_ui, theme, width, height):
    page = usage_ui.page
    usage_ui.open("/groups/group-a/conversations", theme=theme, width=width, height=height)
    listing = page.get_by_test_id("conversation-usage-list")
    expect(listing.get_by_role("heading", name=TITLE)).to_be_visible()
    expect(listing.get_by_text("Ana Analyst \u00b7 ana@example.test").first).to_be_visible()
    expect(listing.get_by_role("link", name="Ledger 2026").first).to_have_attribute(
        "href", re.compile(r"/groups/group-a/documents\?document_id=doc-1$"))
    expect(listing.get_by_text("Turns not counted")).to_be_visible()
    expect(listing.get_by_text("Deleted", exact=True).last).to_be_visible()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"group-{theme}-{width}.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    reads = len(usage_ui.usage_reads)
    listing.get_by_label("Title contains").press_sequentially("vendor")
    assert len(usage_ui.usage_reads) == reads, "typing must not read the list: every read is recorded"
    listing.get_by_role("button", name="Apply").click()
    expect(listing.get_by_role("button", name="Clear")).to_be_visible()
    path, query = usage_ui.usage_reads[-1]
    assert path == "/api/workspaces/group/group-a/conversation-usage"
    assert query["search"] == ["vendor"] and len(usage_ui.usage_reads) == reads + 1

    with page.expect_download() as download:
        listing.get_by_role("button", name="Export CSV").click()
    assert download.value.suggested_filename == "workspace-conversations.csv"
    usage_ui.export_refused = True
    listing.get_by_role("button", name="Export CSV").click()
    expect(listing.get_by_role("alert")).to_contain_text("could not be recorded")


def test_the_section_and_notice_follow_the_setting(usage_ui):
    page = usage_ui.page
    usage_ui.open("/groups/group-a")
    expect(page.get_by_role("note").filter(has_text="owner and admins can see")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile("^Conversations")).first).to_be_visible()

    usage_ui.set_listed(False)
    usage_ui.open("/groups/group-a")
    expect(page.get_by_role("link", name=re.compile("^Activity")).first).to_be_visible()
    expect(page.get_by_role("note").filter(has_text="owner and admins can see")).to_have_count(0)
    expect(page.get_by_text("Conversations", exact=True)).to_have_count(0)


class ControlCenterUsageFixture(GroupsFixture):
    def __init__(self, page, recorded):
        self.usage_paths = []
        self.recorded = recorded
        super().__init__(page)

    def _route(self, route):
        path = urlsplit(route.request.url).path
        if path == "/api/v2/bootstrap":
            # The base page answers for itself; this only adds the feature under test.
            answer = {}
            super()._route(SimpleNamespace(request=route.request, fulfill=answer.update))
            answer["json"]["features"]["enable_workspace_conversation_usage_index"] = self.recorded
            route.fulfill(**answer)
            return
        if "/conversation-usage" not in path:
            super()._route(route)
            return
        self.usage_paths.append(path)
        route.fulfill(json={"conversations": [usage_row(1)], "page": 1, "page_size": 25, "total": 1})


@pytest.mark.parametrize("recorded", [True, False])
def test_control_center_reads_through_the_administrator_route(page, recorded):
    ui = ControlCenterUsageFixture(page, recorded)
    ui.open()
    ui.drawer()
    tab = page.get_by_role("tab", name="Conversations")
    if not recorded:
        expect(page.get_by_role("tab", name="Activity")).to_be_visible()
        expect(tab).to_have_count(0)
        return
    tab.click()
    listing = page.get_by_test_id("conversation-usage-list")
    expect(listing.get_by_role("heading", name=TITLE)).to_be_visible()
    # An administrator may not belong to the group, so its documents are named and not linked.
    expect(listing.get_by_text("Ledger 2026")).to_be_visible()
    expect(listing.get_by_role("link")).to_have_count(0)
    assert set(ui.usage_paths) == {"/api/v2/control-center/workspaces/group/group-1/conversation-usage"}
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "control-center.png"))


SECTION = {"group": "manage", "enabled": True, "can_manage": False, "reason": None}


def serve_usage(fixture, route):
    """Answer the list for the simple shells; False when the request is for something else."""
    path = urlsplit(route.request.url).path
    if "/conversation-usage" not in path:
        return False
    fixture.usage_paths.append(path)
    route.fulfill(json={"conversations": [usage_row(1)], "page": 1, "page_size": 25, "total": 1})
    return True


class PublicUsageFixture(PublicSettingsFixture):
    def __init__(self, page):
        self.usage_paths = []
        super().__init__(page)
        self.workspaces["pub-a"]["sections"]["conversations"] = dict(SECTION)

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"].update({
            FEATURES[0]: True, "enable_public_workspace_conversation_visibility": True,
        })
        return payload

    def _route(self, route):
        if not serve_usage(self, route):
            super()._route(route)


class PersonalUsageFixture(WorkspaceAuthoringFixture):
    def __init__(self, page):
        self.usage_paths = []
        super().__init__(page)

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"].update({
            FEATURES[0]: True, "enable_personal_workspace_conversation_visibility": True,
        })
        payload["workspace"]["sections"]["conversations"] = dict(SECTION)
        return payload

    def _route(self, route):
        if urlsplit(route.request.url).path == "/v2/workspace/conversations":
            route.fulfill(path=str(SPA_INDEX), content_type="text/html")
        elif not serve_usage(self, route):
            super()._route(route)


@pytest.mark.parametrize("fixture, page_path, api_path, document_link", [
    (PublicUsageFixture, "/public/pub-a/conversations", "/api/workspaces/public/pub-a/conversation-usage", True),
    (PersonalUsageFixture, "/workspace/conversations", f"/api/workspaces/personal/{OWNER_ID}/conversation-usage", False),
])
def test_public_and_personal_workspaces_have_the_list(page, fixture, page_path, api_path, document_link):
    ui = fixture(page)
    ui.open(page_path)
    listing = page.get_by_test_id("conversation-usage-list")
    expect(listing.get_by_role("heading", name=TITLE)).to_be_visible()
    expect(listing.get_by_role("link", name="Ledger 2026")).to_have_count(1 if document_link else 0)
    assert set(ui.usage_paths) == {api_path}


def test_chat_says_who_can_list_the_conversation_until_dismissed(page):
    ui = PersonalUsageFixture(page)
    ui.open("/chat")
    note = page.get_by_role("note").filter(has_text="anyone who shared a document with you can see")
    composer = page.get_by_role("textbox", name=re.compile("message", re.I)).first
    expect(composer).to_be_visible()
    expect(note).to_have_count(0)
    page.get_by_role("button", name=re.compile("workspace search|search workspace|documents", re.I)).first.click()
    toggle = page.get_by_role("checkbox", name=re.compile("search", re.I)).or_(
        page.get_by_role("button", name=re.compile("search all", re.I))).first
    if toggle.is_visible():
        toggle.click()
    expect(note).to_be_visible()
    picker = page.get_by_role("region", name="Document sources")
    if picker.is_visible():
        # The open picker covers the notice, as it covers everything above the message box.
        page.keyboard.press("Escape")
        expect(picker).to_have_count(0)
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / "chat-notice.png"))
    note.get_by_role("button", name="Dismiss the conversation list notice").click()
    expect(note).to_have_count(0)


class BackfillAdminFixture(DataLifecycleAdminFixture):
    def __init__(self, page):
        super().__init__(page)
        self.settings[FEATURES[0]] = True
        self.backfill_methods = []

    def _route(self, route):
        if urlsplit(route.request.url).path != "/api/v2/admin/conversation-usage/backfill":
            super()._route(route)
            return
        self.backfill_methods.append(route.request.method)
        requested = "POST" in self.backfill_methods
        route.fulfill(json={
            "status": "requested" if requested else "completed", "current_source": "",
            "started_at": "2026-12-20T02:00:00Z", "completed_at": "2026-12-20T02:09:00Z",
            "full_completed_at": "2026-12-20T02:09:00Z", "counts": {"conversations_read": 1200, "failed": 0},
        })


def test_an_admin_sees_and_restarts_the_reading_of_past_conversations(page):
    ui = BackfillAdminFixture(page)
    ui.open_data_lifecycle()
    panel = page.get_by_test_id("conversation-usage-backfill-panel")
    panel.scroll_into_view_if_needed()
    expect(panel.get_by_text("Completed", exact=True)).to_be_visible()
    expect(panel.get_by_text("1,200")).to_be_visible()
    again = panel.get_by_role("button", name="Check all history again")
    again.click()
    expect(panel.get_by_role("status")).to_contain_text("This will start within a few minutes")
    expect(again).to_be_disabled()
    assert ui.backfill_methods == ["GET", "POST"]
    ui.assert_clean()
