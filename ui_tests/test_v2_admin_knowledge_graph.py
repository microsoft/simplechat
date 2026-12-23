# test_v2_admin_knowledge_graph.py
"""
Browser coverage for the V2 knowledge graph admin controls and the user's opt-in.
Version: 1.0.373
Implemented in: 1.0.373

Loads the production SPA over a closed HTTP boundary, with the real admin field schema and the
real settings normalizer. Covers the graph index beside the other search indexes (create, add
fields, errors), its status line in the knowledge graph section, indexing graphs that were
built without it, the list of users who may have a personal graph, and what a
user sees in Preferences when their personal graph is allowed, not allowed, or no longer allowed.
"""

import copy
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

sys.path.insert(0, str(Path(__file__).resolve().parent / "fixtures"))

from playwright_connection import connect_options  # noqa: F401
from v2_admin_settings import AdminSettingsFixture

from ui_tests.fixtures.v2_admin_settings import SPA_INDEX
from ui_tests.fixtures.workspace_authoring import WorkspaceAuthoringFixture


pytestmark = pytest.mark.ui
ADA = {"id": "user-ada", "displayName": "Ada Example", "email": "ada@contoso.test"}
READY = (200, {"indexExists": True, "missingFields": []})
MISSING_INDEX = {
    "error": "The search index was not found.", "indexExists": False, "needsCreation": True,
}


class KnowledgeGraphAdmin(AdminSettingsFixture):
    """The knowledge graph section with an in-memory search index and published graphs."""

    def __init__(self, page):
        super().__init__(page, validate_updates=True, sections={
            "knowledge": ("azure-ai-search-section", "knowledge-graph-section"),
        })
        self.settings.update({"enable_knowledge_graph": True, "enable_knowledge_graph_personal": True})
        self.check = READY
        self.checks = []
        self.progress = {"published": 0, "waiting": 0, "jobs": 0}
        self.writes = []
        self.write_error = None
        self.expected_http_errors = 0
        self.extra_routes.update({
            ("POST", "/api/admin/settings/check_index_fields"): self._check,
            ("GET", "/api/admin/knowledge-graph/search-index"): lambda route: route.fulfill(json=self.progress),
            ("POST", "/api/admin/settings/create_index"): self._write,
            ("POST", "/api/admin/settings/fix_index_fields"): self._write,
            ("POST", "/api/admin/knowledge-graph/search-index/reindex"): self._write,
            ("GET", "/api/userSearch"): lambda route: route.fulfill(json=[ADA]),
            ("GET", f"/api/user/info/{ADA['id']}"): lambda route: route.fulfill(json=ADA),
        })

    def _fulfill(self, route, status, payload):
        self.expected_http_errors += status >= 400
        route.fulfill(status=status, json=payload)

    def _check(self, route):
        body = route.request.post_data_json
        self.checks.append((body["indexType"], body["autoFix"]))
        self._fulfill(route, *(self.check if body["indexType"] == "graph" else READY))

    def _write(self, route):
        self.writes.append((route.request.url.rsplit("/", 1)[-1], copy.deepcopy(route.request.post_data_json)))
        if self.write_error:
            self._fulfill(route, 500, {"error": self.write_error})
            return
        self.check = READY
        self.progress = {**self.progress, "jobs": self.progress["published"]}
        self._fulfill(route, 200, {"success": True})

    def assert_clean(self):
        resource_errors = [error for error in self.errors if error.startswith("Failed to load resource:")]
        assert len(resource_errors) <= self.expected_http_errors, self.errors
        self.errors = [error for error in self.errors if error not in resource_errors]
        super().assert_clean()

    def open(self, **options):
        super().open(ready_region="Knowledge Graph", **options)
        self.open_group("Building the graph")
        panel = self.page.get_by_test_id("knowledge-graph-index-panel")
        panel.scroll_into_view_if_needed()
        return panel


    def open_indexes(self, **options):
        super().open(ready_region="Azure AI Search", **options)
        panel = self.page.get_by_test_id("search-indexes-panel")
        panel.scroll_into_view_if_needed()
        return panel

    def open_group(self, name):
        self.page.get_by_role("button", name=re.compile(f"^{name}")).click()


@pytest.fixture
def admin(page):
    fixture = KnowledgeGraphAdmin(page)
    yield fixture
    fixture.assert_clean()


def row(panel, name):
    return panel.get_by_role("list", name="Search indexes", exact=True).get_by_role("listitem").filter(has_text=name)


@pytest.mark.parametrize("theme,width", [("light", 1440), ("dark", 390)])
def test_the_graph_index_is_created_beside_the_other_indexes(admin, theme, width):
    admin.check = (404, MISSING_INDEX)
    admin.progress = {"published": 3, "waiting": 3, "jobs": 0}
    panel = admin.open_indexes(theme=theme, width=width)
    graph = row(panel, "Knowledge graph")
    expect(graph.get_by_text("Not created", exact=True)).to_be_visible()
    for name in ("Personal workspaces", "Group workspaces", "Public workspaces"):
        expect(row(panel, name).get_by_text("Ready", exact=True)).to_be_visible()
        expect(row(panel, name).get_by_role("button")).to_have_count(0)
    # Checked one after another, adding missing fields, as the classic page does.
    assert [item for item in admin.checks if item[1]] == [(kind, True) for kind in ("user", "group", "public", "graph")]
    admin.capture(f"index-missing-{theme}-{width}", folder="knowledge-graph-admin")

    graph.get_by_role("button", name="Create index: Knowledge graph", exact=True).click()
    expect(panel.get_by_text("Knowledge graph: the index was created.")).to_be_visible()
    expect(graph.get_by_text("Ready", exact=True)).to_be_visible()
    assert admin.writes == [("create_index", {"indexType": "graph"})]


def test_the_graph_index_is_listed_only_while_the_feature_is_on(admin):
    admin.settings["enable_knowledge_graph"] = False
    panel = admin.open_indexes()
    expect(row(panel, "Public workspaces").get_by_text("Ready", exact=True)).to_be_visible()
    expect(row(panel, "Knowledge graph")).to_have_count(0)
    assert "graph" not in {kind for kind, _fix in admin.checks}


def test_missing_fields_that_could_not_be_added_can_be_added_by_hand(admin):
    admin.check = (200, {"indexExists": True, "missingFields": ["scope_key", "aliases"], "autoFixFailed": True,
                         "error": "Automatic repair failed."})
    panel = admin.open_indexes()
    graph = row(panel, "Knowledge graph")
    expect(graph).to_contain_text("The index lacks these fields: scope_key, aliases. Automatic repair failed.")
    graph.get_by_role("button", name="Add missing fields: Knowledge graph", exact=True).click()
    expect(panel.get_by_text("Knowledge graph: the missing fields were added.")).to_be_visible()
    assert admin.writes == [("fix_index_fields", {"indexType": "graph"})]


def test_the_status_line_points_to_the_search_indexes(admin):
    admin.check = (404, MISSING_INDEX)
    panel = admin.open()
    expect(panel.get_by_text("Not created", exact=True)).to_be_visible()
    expect(panel.get_by_role("button", name="Create index")).to_have_count(0)
    # Reading the status never changes the index.
    assert ("graph", False) in admin.checks
    panel.get_by_role("button", name="Open search indexes", exact=True).click()
    indexes = admin.page.get_by_test_id("search-indexes-panel")
    expect(indexes).to_be_in_viewport()
    indexes.get_by_role("button", name="Create index: Knowledge graph", exact=True).click()
    expect(panel.get_by_text("Ready", exact=True)).to_be_visible()


def test_the_status_line_follows_the_graphs_being_indexed(admin):
    admin.progress = {"published": 3, "waiting": 3, "jobs": 3}
    panel = admin.open()
    expect(panel.get_by_text("Adding graphs to the index: 3 left.")).to_be_visible()
    admin.progress = {"published": 3, "waiting": 0, "jobs": 0}
    expect(panel.get_by_text("All 3 published graphs can be searched.")).to_be_visible(timeout=10_000)
    admin.capture("status-ready", folder="knowledge-graph-admin")


@pytest.mark.parametrize("waiting,text,button", [
    (1, "1 published graph cannot be searched yet.", "Index them now"),
    (0, "All 2 published graphs can be searched.", "Index all graphs again"),
])
def test_graphs_can_be_indexed_again(admin, waiting, text, button):
    admin.progress = {"published": 2, "waiting": waiting, "jobs": 0}
    panel = admin.open()
    expect(panel.get_by_text(text)).to_be_visible()
    panel.get_by_role("button", name=button, exact=True).click()
    expect(panel.get_by_text("The graphs are being added to the search index.")).to_be_visible()
    expect(panel.get_by_role("button", name=button, exact=True)).to_have_count(0)
    assert admin.writes == [("reindex", {"all": waiting == 0})]


@pytest.mark.parametrize("check,pill,text", [
    ((400, {"error": "Azure AI Search is not configured.", "needsConfiguration": True}),
     "Not configured", "Azure AI Search is not configured."),
    ((500, {"error": "The index could not be read."}), "Check failed", "The index could not be read."),
])
def test_an_index_that_cannot_be_checked_says_why(admin, check, pill, text):
    admin.check = check
    graph = row(admin.open_indexes(), "Knowledge graph")
    expect(graph.get_by_text(pill, exact=True)).to_be_visible()
    expect(graph.get_by_text(text)).to_be_visible()
    expect(graph.get_by_role("button")).to_have_count(0)


def test_a_failed_create_keeps_the_button(admin):
    admin.check = (404, MISSING_INDEX)
    admin.write_error = "The search service refused the request."
    panel = admin.open_indexes()
    create = panel.get_by_role("button", name="Create index: Knowledge graph", exact=True)
    create.click()
    expect(panel.get_by_text("The search service refused the request.")).to_be_visible()
    expect(create).to_be_enabled()


def test_a_user_is_searched_for_assigned_saved_and_removed(admin):
    admin.open()
    admin.open_group("Assigned users")
    page = admin.page
    people = page.get_by_test_id("user-assignment-knowledge_graph_allowed_user_ids")
    expect(people.get_by_text("Nobody is assigned.")).to_be_visible()
    people.get_by_role("button", name="Find people", exact=True).click()
    people.get_by_role("searchbox", name=re.compile("Search people")).fill("ada")
    people.get_by_role("button", name="Add Ada Example", exact=True).click()
    assigned = people.get_by_role("list", name="Assigned users", exact=True)
    expect(assigned.get_by_text("Ada Example", exact=True)).to_be_visible()
    admin.capture("users-assigned", folder="knowledge-graph-admin")
    page.get_by_role("button", name=re.compile("^Save")).first.click()
    page.wait_for_function("() => ![...document.querySelectorAll('button')].some(item => /^Sav(e|ing)/.test(item.innerText) && !item.disabled)")
    assert admin.patches[-1] == {"knowledge_graph_allowed_user_ids": [ADA["id"]]}
    assigned.get_by_role("button", name="Remove Ada Example", exact=True).click()
    expect(people.get_by_text("Nobody is assigned.")).to_be_visible()


def test_the_user_list_is_shown_only_while_it_counts(admin):
    admin.settings["knowledge_graph_require_user_assignment"] = False
    admin.open()
    admin.open_group("Assigned users")
    expect(admin.page.get_by_role("checkbox", name=re.compile("^Only assigned users"))).not_to_be_checked()
    expect(admin.page.get_by_test_id("user-assignment-knowledge_graph_allowed_user_ids")).to_have_count(0)


class PreferencesFixture(WorkspaceAuthoringFixture):
    """The user's own settings page, with the flag the server resolves for them."""

    allowed = False
    allowed_sources = ("conversation", "memory")

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["features"]["enable_knowledge_graph_personal"] = self.allowed
        payload["features"].update({f"knowledge_graph_personal_source_{name}": True for name in self.allowed_sources})
        return payload

    def _route(self, route):
        path = route.request.url.split("?")[0]
        if route.request.method == "GET" and path.endswith("/v2/settings"):
            route.fulfill(path=str(SPA_INDEX), content_type="text/html")
        elif route.request.method == "GET" and path.endswith("/api/profile/fact-memory"):
            route.fulfill(json={"facts": []})
        elif route.request.method == "GET" and path.endswith("/api/m365/preferences"):
            route.fulfill(json={
                "success": True, "preferences": {"sources": {}, "extended_analysis": {}},
                "csrf_token": "ui-test-token", "available_sources": [], "access_granted": True,
            })
        else:
            super()._route(route)


@pytest.mark.parametrize("allowed,opted_in,label", [
    (True, False, "Build a knowledge graph for my workspace"),
    (False, True, "Keep my choice for when it is allowed again"),
    (False, False, None),
])
def test_preferences_follow_what_the_administrator_allows(page, allowed, opted_in, label):
    ui = PreferencesFixture(page)
    ui.allowed = allowed
    ui.preferences["knowledge_graph_enabled"] = opted_in
    ui.open("/settings")
    expect(page.get_by_role("heading", name="Memory and data", exact=True)).to_be_visible()
    if label is None:
        expect(page.get_by_role("heading", name="Knowledge graph", exact=True)).to_have_count(0)
    else:
        toggle = page.get_by_role("checkbox", name=label)
        toggle.scroll_into_view_if_needed()
        expect(toggle).to_be_checked(checked=opted_in)
        page.get_by_text(label, exact=True).click()
        if opted_in:
            expect(toggle).to_have_count(0)
        else:
            expect(toggle).to_be_checked()
        page.wait_for_timeout(1000)  # the settings store saves after a pause
        assert ui.preferences["knowledge_graph_enabled"] is (not opted_in)
    ui.assert_clean()


def test_a_person_switches_a_source_off_in_preferences(page):
    ui = PreferencesFixture(page)
    ui.allowed = True
    ui.preferences["knowledge_graph_enabled"] = True
    ui.open("/settings")
    conversations = page.get_by_test_id("knowledge-graph-source-conversation")
    memories = page.get_by_test_id("knowledge-graph-source-memory")
    memories.scroll_into_view_if_needed()
    expect(conversations).to_be_checked()
    expect(memories).to_be_checked()
    expect(page.get_by_test_id("knowledge-graph-source-agent")).to_have_count(0)
    memories.uncheck()
    page.wait_for_timeout(1000)  # the settings store saves after a pause
    assert ui.preferences["knowledge_graph_include_memories"] is False
    assert "knowledge_graph_include_conversations" not in ui.preferences
    ui.assert_clean()
