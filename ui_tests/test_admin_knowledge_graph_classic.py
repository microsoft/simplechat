# test_admin_knowledge_graph_classic.py
"""
Browser coverage for the classic Knowledge Graph admin tab.
Version: 1.0.373
Implemented in: 1.0.373

Renders the real pane with the production admin script over a closed HTTP boundary. Covers the
graph index message beside those of the other search indexes (create, add fields), the status
line in the tab and indexing graphs that were built without the index, and the list of users who
may have a personal graph.
"""

import copy
import json
import re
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

    def _markup(self):
        environment = Environment(loader=FileSystemLoader(str(TEMPLATES)), autoescape=select_autoescape(["html"]))
        environment.globals["url_for"] = lambda endpoint, **values: "/static/" + values.get("filename", "")
        pane = environment.get_template("admin/_panes/knowledge-graph.html").render(
            settings=self.settings, admin_landing_tab="knowledge-graph",
        )
        source = (TEMPLATES / "admin_settings.html").read_text(encoding="utf-8")
        message = re.search(
            r'{% if settings.enable_knowledge_graph %}\s*<div id="index-warning-graph".*?{% endif %}', source, re.DOTALL,
        )
        warning = environment.from_string(message.group()).render(settings=self.settings)
        button, form = '<button id="floating-save-btn"', '<form id="admin-settings-form"'
        markup = super()._markup()
        assert markup.count(button) == 1 and markup.count(form) == 1
        return markup.replace(button, pane + button).replace(form, warning + form)

    def _route(self, route):
        if not route.request.url.startswith(ORIGIN + "/"):
            return super()._route(route)
        path = urlsplit(route.request.url).path
        body = route.request.post_data_json if route.request.method == "POST" and path.startswith("/api/") else None
        if path == "/api/admin/settings/check_index_fields" and body["indexType"] == "graph" and self.graph_check:
            self.index_requests.append(copy.deepcopy(body))
            status, payload = self.graph_check
            self.fulfill(route, payload, status)
        elif path in (
            "/api/admin/settings/create_index", "/api/admin/settings/fix_index_fields",
            "/api/admin/knowledge-graph/search-index/reindex",
        ):
            self.graph_requests.append((path.rsplit("/", 1)[-1], copy.deepcopy(body)))
            self.graph_check = None
            self.progress = {**self.progress, "jobs": self.progress["published"]}
            self.fulfill(route, {"status": "success"})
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


def test_the_graph_index_is_created_from_the_message_beside_the_others(admin):
    admin.graph_check = MISSING_INDEX
    admin.progress = {"published": 2, "waiting": 2, "jobs": 0}
    status = admin.open_index()
    page = admin.page
    expect(status).to_have_text("The search index is not ready, so search finds nothing in any graph.")
    link = page.get_by_role("link", name="Go to the Knowledge Graph Index Message", exact=True)
    expect(link).to_have_attribute("href", "#index-warning-graph")
    assert [request["indexType"] for request in admin.index_requests] == ["user", "group", "public", "graph"]
    message = page.locator("#index-warning-graph")
    expect(message).to_contain_text("The search index was not found.")
    admin.capture("classic-index-missing")
    link.click()
    expect(message).to_be_in_viewport()
    # The page reloads after a change, as it does for the other indexes.
    message.get_by_role("button", name="Create graph Index", exact=True).click()
    expect(message).to_be_hidden()
    expect(status).to_have_text("The search index is ready. Adding graphs to it: 2 left.")
    assert admin.graph_requests == [("create_index", {"indexType": "graph"})]


def test_missing_fields_that_could_not_be_added_can_be_added_by_hand(admin):
    admin.graph_check = (200, {"indexExists": True, "missingFields": ["scope_key", "aliases"]})
    status = admin.open_index()
    message = admin.page.locator("#index-warning-graph")
    expect(message).to_contain_text("Missing fields: scope_key, aliases")
    message.get_by_role("button", name="Fix graph Index", exact=True).click()
    expect(status).to_have_text("The search index is ready. New graphs are added to it when they are built.")
    assert admin.graph_requests == [("fix_index_fields", {"indexType": "graph"})]


def test_fields_added_by_the_check_count_as_ready(admin):
    admin.graph_check = (200, {"indexExists": True, "missingFields": [], "autoFixed": True, "fieldsAdded": ["aliases"]})
    status = admin.open_index()
    expect(admin.page.locator("#index-warning-graph")).to_contain_text("Automatically added fields: aliases")
    expect(status).to_contain_text("The search index is ready.")


def test_the_index_is_not_checked_while_the_feature_is_off(admin):
    admin.settings["enable_knowledge_graph"] = False
    admin.open()
    expect(admin.page.locator("#index-warning-graph")).to_have_count(0)
    admin.page.wait_for_load_state("networkidle")
    assert [request["indexType"] for request in admin.index_requests] == ["user", "group", "public"]


@pytest.mark.parametrize("waiting,text,button", [
    (1, "The search index is ready, but 1 published graph cannot be searched yet.", "Index Them Now"),
    (0, "The search index is ready. All 2 published graphs can be searched.", "Index All Graphs Again"),
])
def test_graphs_can_be_indexed_again(admin, waiting, text, button):
    admin.progress = {"published": 2, "waiting": waiting, "jobs": 0}
    status = admin.open_index()
    expect(status).to_have_text(text)
    admin.page.get_by_role("button", name=button, exact=True).click()
    expect(status).to_have_text("The search index is ready. Adding graphs to it: 2 left.")
    assert admin.graph_requests[0][1]["all"] is (waiting == 0)


def test_a_settings_conflict_asks_for_a_reload(admin):
    admin.graph_check = (409, {
        "code": "settings_conflict", "needsReload": True, "error": "Settings changed since this page was loaded.",
    })
    status = admin.open_index()
    expect(status).to_contain_text("Reload the page.")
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
