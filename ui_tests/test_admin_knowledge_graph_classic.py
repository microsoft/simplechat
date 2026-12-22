# test_admin_knowledge_graph_classic.py
"""
Browser coverage for the classic Knowledge Graph admin tab.
Version: 1.0.369
Implemented in: 1.0.369

Renders the real pane with the production admin script over a closed HTTP boundary. Covers the
search index block (create, add fields, index graphs that were built without it), that it keeps
the form's settings revision valid and holds Save while it works, and the list of users who may
have a personal graph.
"""

import copy
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from admin_diagnostics import TEMPLATES, ClassicAdminDiagnosticsFixture
from playwright_connection import connect_options  # noqa: F401
from v2_admin_settings import ORIGIN, REPO_ROOT


pytestmark = pytest.mark.ui
ADA = {"id": "user-ada", "displayName": "Ada Example", "email": "ada@contoso.test"}
MISSING_INDEX = (404, {
    "error": "The search index was not found.", "indexExists": False, "needsCreation": True,
})


class ClassicKnowledgeGraphFixture(ClassicAdminDiagnosticsFixture):
    def __init__(self, page):
        super().__init__(page)
        self.settings.update({"enable_knowledge_graph": True, "enable_knowledge_graph_personal": True})
        # What the graph index check answers in place of a complete index.
        self.graph_check = None
        self.progress = {"published": 0, "waiting": 0, "jobs": 0}
        self.graph_requests = []
        self.hold_writes = False
        self.held_write = None

    def _markup(self):
        environment = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
        environment.globals["url_for"] = lambda endpoint, **values: "/static/" + values.get("filename", "")
        pane = environment.get_template("admin/_panes/knowledge-graph.html").render(
            settings=self.settings, admin_landing_tab="knowledge-graph",
        )
        button = '<button id="floating-save-btn"'
        markup = super()._markup()
        assert markup.count(button) == 1
        return markup.replace(button, pane + button)

    def complete_write(self, route):
        self.graph_check = None
        self.revision += 1
        self.progress = {**self.progress, "jobs": self.progress["published"]}
        self.fulfill(route, {"success": True, "settings_etag": self.etag})

    def release_write(self):
        route, self.held_write, self.hold_writes = self.held_write, None, False
        self.complete_write(route)

    def _route(self, route):
        if not route.request.url.startswith(ORIGIN + "/"):
            return super()._route(route)
        path = urlsplit(route.request.url).path
        body = route.request.post_data_json if route.request.method == "POST" and path.startswith("/api/") else None
        if path == "/api/admin/settings/check_index_fields" and body["indexType"] == "graph":
            assert body["autoFix"] is False, "Looking at the page must never change the index."
            if self.graph_check:
                status, payload = self.graph_check
                self.fulfill(route, payload, status)
            else:
                self.complete_index(route)
        elif path in (
            "/api/admin/settings/create_index", "/api/admin/settings/fix_index_fields",
            "/api/admin/knowledge-graph/search-index/reindex",
        ):
            self.graph_requests.append((path.rsplit("/", 1)[-1], copy.deepcopy(body)))
            assert body["settings_etag"] == self.etag
            if self.hold_writes:
                self.held_write = route
            else:
                self.complete_write(route)
        elif path == "/api/admin/knowledge-graph/search-index":
            self.fulfill(route, self.progress)
        elif path == "/api/admin/file-sync/users/search":
            self.fulfill(route, {"users": [ADA]})
        else:
            super()._route(route)

    def open_index(self):
        self.open()
        self.page.locator("#knowledge-graph-index").scroll_into_view_if_needed()
        return self.page.locator("#knowledge-graph-index-status")

    def capture(self, name):
        folder = REPO_ROOT / "ui_tests" / "artifacts" / "knowledge-graph-admin"
        folder.mkdir(parents=True, exist_ok=True)
        self.page.locator("#knowledge-graph-section").screenshot(path=str(folder / f"{name}.png"))


@pytest.fixture
def admin(page):
    fixture = ClassicKnowledgeGraphFixture(page)
    yield fixture
    fixture.assert_clean()


def test_create_index_holds_save_and_keeps_the_form_valid(admin):
    admin.graph_check = MISSING_INDEX
    admin.progress = {"published": 2, "waiting": 2, "jobs": 0}
    status = admin.open_index()
    page = admin.page
    expect(status).to_have_text("The index is not created. Until it is, search finds nothing in any graph.")
    admin.capture("classic-index-missing")
    page.locator("#knowledge_graph_retained_versions").fill("4")
    save = page.locator("#floating-save-btn")
    expect(save).to_be_enabled()

    admin.hold_writes = True
    page.get_by_role("button", name="Create Index", exact=True).click()
    expect(save).to_be_disabled()
    page.wait_for_timeout(200)
    admin.release_write()
    expect(status).to_have_text("The index is ready. Adding graphs to it: 2 left.")
    expect(save).to_be_enabled()
    assert [name for name, _body in admin.graph_requests] == ["create_index"]

    save.click()
    expect(page.get_by_text("Saved fixture settings.", exact=True)).to_be_visible()
    assert admin.submissions[0]["admin_settings_etag"] == [admin.etag]
    assert admin.submissions[0]["knowledge_graph_retained_versions"] == ["4"]


def test_missing_fields_are_named_and_added(admin):
    admin.graph_check = (200, {"indexExists": True, "missingFields": ["scope_key", "aliases"]})
    status = admin.open_index()
    expect(status).to_have_text("The index lacks these fields: scope_key, aliases.")
    admin.page.get_by_role("button", name="Add Missing Fields", exact=True).click()
    expect(status).to_have_text("The index is ready. New graphs are added to it when they are built.")
    assert [name for name, _body in admin.graph_requests] == ["fix_index_fields"]


@pytest.mark.parametrize("waiting,text,button", [
    (1, "The index is ready, but 1 published graph cannot be searched yet.", "Index Them Now"),
    (0, "The index is ready. All 2 published graphs can be searched.", "Index All Graphs Again"),
])
def test_graphs_can_be_indexed_again(admin, waiting, text, button):
    admin.progress = {"published": 2, "waiting": waiting, "jobs": 0}
    status = admin.open_index()
    expect(status).to_have_text(text)
    admin.page.get_by_role("button", name=button, exact=True).click()
    expect(status).to_have_text("The index is ready. Adding graphs to it: 2 left.")
    assert admin.graph_requests[0][1]["all"] is (waiting == 0)


def test_a_settings_conflict_asks_for_a_reload(admin):
    admin.graph_check = (409, {
        "code": "settings_conflict", "needsReload": True, "error": "Settings changed since this page was loaded.",
    })
    status = admin.open_index()
    expect(status).to_contain_text("Reload the page")
    expect(admin.page.locator("#floating-save-btn")).to_be_disabled()


def test_a_user_is_searched_for_assigned_and_submitted(admin):
    admin.open_index()
    page = admin.page
    page.get_by_role("button", name="Manage Users", exact=True).click()
    modal = page.locator("#knowledgeGraphUserAssignmentModal")
    expect(modal).to_be_visible()
    modal.get_by_label("Search Users").fill("a")
    modal.get_by_role("button", name="Search", exact=True).click()
    expect(modal.locator("#knowledge-graph-user-assignment-status")).to_have_text(
        "Enter at least 2 characters to search.")
    modal.get_by_label("Search Users").fill("ada")
    modal.get_by_role("button", name="Search", exact=True).click()
    row = modal.get_by_role("row").filter(has_text=ADA["displayName"])
    expect(row).to_contain_text(ADA["email"])
    row.get_by_role("button").click()
    modal.get_by_role("button", name="Done", exact=True).click()
    expect(modal).to_be_hidden()
    expect(page.locator("#knowledge-graph-user-assignment-summary")).to_contain_text("1 user")
    admin.capture("classic-user-assigned")
    page.locator("#floating-save-btn").click()
    expect(page.get_by_text("Saved fixture settings.", exact=True)).to_be_visible()
    assert json.loads(admin.submissions[0]["knowledge_graph_allowed_user_ids"][0]) == [ADA["id"]]


def test_lists_are_shown_only_while_their_switches_make_them_count(admin):
    admin.open_index()
    page = admin.page
    manage = page.get_by_role("button", name="Manage Users", exact=True)
    expect(manage).to_be_visible()
    groups = page.get_by_role("button", name="Manage Groups", exact=True)
    expect(groups).to_be_visible()
    page.locator("#enable_knowledge_graph_group").uncheck()
    expect(groups).to_be_hidden()
    page.locator("#knowledge_graph_require_user_assignment").uncheck()
    expect(manage).to_be_hidden()
    page.locator("#knowledge_graph_require_user_assignment").check()
    page.locator("#enable_knowledge_graph_personal").uncheck()
    expect(manage).to_be_hidden()
