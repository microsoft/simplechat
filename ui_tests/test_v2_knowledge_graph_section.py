# test_v2_knowledge_graph_section.py
"""
Browser coverage for the V2 knowledge graph section, its tabs and the overview indicator.
Version: 1.0.457
Implemented in: 1.0.357

Loads the real production SPA over a closed HTTP boundary that serves the read API contract from the
interface's own generated graph. Covers personal, group and public workspaces, a public reader who is
not a member, the feature being off, neighborhood expansion from the keyboard and from the drawing,
search, type filtering, every tab, failures with a retry, and light and dark at desktop and phone sizes.
"""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.knowledge_graph import (
    DISABLED_STATUS, GroupGraphFixture, PersonalGraphFixture, PublicGraphFixture,
)
from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: F401


pytestmark = pytest.mark.ui
SCREENSHOTS = Path(os.environ.get(
    "SIMPLECHAT_UI_SCREENSHOTS", str(Path(__file__).parent / "artifacts" / "knowledge-graph"),
))
SCOPES = {"personal": PersonalGraphFixture, "group": GroupGraphFixture, "public": PublicGraphFixture}


@pytest.fixture
def make_ui(page):
    made = []

    def make(scope="group", **options):
        ui = SCOPES[scope](page, **options)
        made.append(ui)
        return ui

    yield make
    for ui in made:
        ui.assert_clean()


def canvas(ui):
    return ui.page.get_by_test_id("knowledge-graph-canvas")


def details(ui):
    return ui.page.get_by_role("complementary", name="Selected node", exact=True)


def node_count(ui):
    return int(canvas(ui).get_attribute("data-node-count"))


def painted_pixels(ui):
    """How many pixels the drawing has put on its canvases. Counts of nodes say nothing about this."""
    return canvas(ui).evaluate("""element => [...element.querySelectorAll('canvas')].reduce((total, layer) => {
        if (!layer.width || !layer.height) return total;
        const pixels = layer.getContext('2d').getImageData(0, 0, layer.width, layer.height).data;
        let painted = 0;
        for (let index = 3; index < pixels.length; index += 4) if (pixels[index]) painted += 1;
        return total + painted;
    }, 0)""")


def expect_painted(ui, minimum=3000):
    ui.page.wait_for_function("""minimum => {
        const element = document.querySelector('[data-testid="knowledge-graph-canvas"]');
        const box = element.getBoundingClientRect();
        return box.width > 200 && box.height > 200;
    }""", arg=minimum)
    ui.page.wait_for_timeout(400)  # the drawing settles into view over 250 ms
    assert painted_pixels(ui) > minimum, "The graph drawing is blank."


def open_graph(ui, tab=None, **options):
    ui.open(f"{ui.path}/graph{f'?tab={tab}' if tab else ''}", **options)
    expect(ui.page.get_by_role("heading", name="Knowledge graph", exact=True)).to_be_visible()


def open_hub(ui, **options):
    """Open the graph tab and wait for the neighborhood it starts on."""
    open_graph(ui, **options)
    hub = ui.hub()
    expect(canvas(ui)).to_have_attribute("data-node-count", str(min(60, len(ui.neighbors(hub["id"])) + 1)))
    expect(details(ui).get_by_role("heading", name=hub["name"], exact=True)).to_be_visible()
    return hub


def choose_tab(ui, name):
    ui.page.get_by_role("tab", name=name, exact=True).click()
    expect(ui.page.get_by_role("tabpanel", name=name, exact=True)).to_be_visible()


def capture(ui, name):
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    ui.page.wait_for_timeout(400)  # the drawing settles into view over 250 ms
    ui.page.screenshot(path=str(SCREENSHOTS / f"{name}.png"))


@pytest.mark.parametrize("scope", list(SCOPES))
def test_section_is_absent_while_the_feature_is_off(make_ui, scope):
    ui = make_ui(scope, reported=False)
    ui.open(ui.path)
    expect(ui.page.get_by_role("heading", name="Overview", exact=True)).to_be_visible()
    expect(ui.page.get_by_text("Knowledge graph")).to_have_count(0)
    assert ui.graph_requests == []


@pytest.mark.parametrize("scope", list(SCOPES))
def test_graph_opens_on_the_most_connected_node(make_ui, scope):
    ui = make_ui(scope)
    hub = open_hub(ui)
    neighborhoods = [request for request in ui.graph_requests if request[0] == "neighborhood"]
    assert [request[1] for request in neighborhoods] == [hub["id"]], "only one neighborhood is loaded"
    assert neighborhoods[0][2] == {"depth": "1", "limit": "60"}
    panel = details(ui)
    expect(panel.get_by_text(hub["description"])).to_be_visible()
    files = panel.get_by_role("region", name="Sources", exact=True)
    expect(files.get_by_role("listitem")).to_have_count(len(hub["source_document_ids"]))
    # Personal documents have no address of their own; the shared workspaces' do.
    expect(files.get_by_role("link")).to_have_count(0 if scope == "personal" else len(hub["source_document_ids"]))
    # Not wired until graph_query exists.
    expect(ui.page.get_by_role("button", name="Ask about this")).to_have_count(0)


def test_source_file_opens_in_the_same_workspace(make_ui):
    ui = make_ui("group")
    hub = open_hub(ui)
    link = details(ui).get_by_role("region", name="Sources", exact=True).get_by_role("link").first
    expect(link).to_have_attribute("href", re.compile(
        rf"/v2/groups/group-a/documents\?document_id=({'|'.join(hub['source_document_ids'])})$"))


def test_expanding_a_neighbor_adds_only_its_new_nodes(make_ui):
    ui = make_ui("group")
    hub = open_hub(ui)
    before = node_count(ui)
    shown = {hub["id"], *ui.neighbors(hub["id"])}
    neighbor = max((ui.by_id[item] for item in ui.neighbors(hub["id"])),
                   key=lambda node: len(ui.neighbors(node["id"]) - shown))
    expected = len(shown | ui.neighbors(neighbor["id"]))
    connections = details(ui).get_by_role("region", name=re.compile("^Connections"))
    more = connections.get_by_role("button", name=re.compile("^Show all"))
    if more.count():
        more.click()
    target = connections.get_by_role("button", name=re.compile(rf"{re.escape(neighbor['name'])}$")).first
    target.focus()
    ui.page.keyboard.press("Enter")
    expect(details(ui).get_by_role("heading", name=neighbor["name"], exact=True)).to_be_visible()
    expect(canvas(ui)).to_have_attribute("data-node-count", str(expected))
    assert expected > before


def test_clicking_a_node_in_the_drawing_expands_it(make_ui):
    ui = make_ui("group")
    hub = open_hub(ui)
    ui.page.wait_for_timeout(500)
    box = canvas(ui).bounding_box()
    before = node_count(ui)
    # The hub sits in the middle of its rings; sweep outwards until a neighbor is hit.
    for step in range(8, 60):
        for dx, dy in ((0, -1), (1, 0), (0, 1), (-1, 0), (0.7, 0.7), (-0.7, -0.7)):
            x, y = box["width"] / 2 + dx * step * 6, box["height"] / 2 + dy * step * 6
            if not (0 < x < box["width"] - 60 and 0 < y < box["height"]):
                continue
            canvas(ui).click(position={"x": x, "y": y})
            if not details(ui).get_by_role("heading", name=hub["name"], exact=True).count():
                expect(ui.page.get_by_role("button", name="Loading connections...")).to_have_count(0)
                assert len([item for item in ui.graph_requests if item[0] == "neighborhood"]) == 2
                assert node_count(ui) >= before
                return
    raise AssertionError("No neighbor could be clicked in the drawing.")


def test_search_starts_the_graph_from_the_chosen_entity(make_ui):
    ui = make_ui("group")
    hub = open_hub(ui)
    far = next(node for node in ui.graph["nodes"] if node["entity_type"] == "Person"
               and node["id"] not in ui.neighbors(hub["id"]) and len(ui.neighbors(node["id"])) >= 2)
    ui.page.get_by_role("combobox", name="Search in type", exact=True).select_option("Person")
    ui.page.get_by_role("searchbox", name="Find an entity", exact=True).fill(far["name"])
    results = ui.page.get_by_role("list", name="Search results", exact=True)
    results.get_by_role("button", name=re.compile(re.escape(far["name"]))).first.click()
    expect(details(ui).get_by_role("heading", name=far["name"], exact=True)).to_be_visible()
    expect(canvas(ui)).to_have_attribute("data-node-count", str(len(ui.neighbors(far["id"])) + 1))
    search = [item for item in ui.graph_requests if item[0] == "nodes" and "query" in item[2]][-1]
    assert search[2]["entity_type"] == "Person" and search[2]["query"] == far["name"]


def test_type_filter_hides_and_restores_nodes(make_ui):
    ui = make_ui("group")
    open_hub(ui)
    before = node_count(ui)
    toggle = ui.page.get_by_role("group", name="Types shown", exact=True).get_by_role("button", name=re.compile("^Person"))
    people = int(re.search(r"\d+", toggle.inner_text()).group(0))
    toggle.click()
    expect(toggle).to_have_attribute("aria-pressed", "false")
    expect(canvas(ui)).to_have_attribute("data-node-count", str(before - people))
    toggle.click()
    expect(canvas(ui)).to_have_attribute("data-node-count", str(before))


def test_drawing_controls_keep_the_same_nodes(make_ui):
    ui = make_ui("group")
    open_hub(ui)
    before = node_count(ui)
    for name in ("Zoom in", "Zoom out", "Rearrange", "Fit everything"):
        ui.page.get_by_role("button", name=name, exact=True).click()
    expect(canvas(ui)).to_have_attribute("data-node-count", str(before))


def theme_card(ui, theme):
    return ui.page.get_by_role("list", name="Themes", exact=True).get_by_role("listitem").filter(
        has=ui.page.get_by_role("button", name=theme["title"], exact=True),
    )


def test_themes_tab_opens_a_theme_and_shows_it_in_the_graph(make_ui):
    ui = make_ui("group")
    open_graph(ui, "themes")
    themes = [theme for theme in ui.graph["themes"] if theme["level"] == 0]
    whole = next(theme for theme in themes if theme["sub_theme_count"])
    unwritten = next(theme for theme in themes if not theme["summary"])
    expect(ui.page.get_by_text(f"1–{len(themes)} of {len(themes)} themes")).to_be_visible()
    card = theme_card(ui, whole)
    expect(card.get_by_text(whole["summary"])).to_be_visible()
    expect(card.get_by_text(
        f"{whole['entity_count']} entities · {whole['document_count']} files · 2 sub-themes",
    )).to_be_visible()
    expect(theme_card(ui, unwritten).get_by_text("No summary to show yet.")).to_be_visible()
    # Reading is all this page does: nothing on it has a summary written.
    expect(ui.page.get_by_role("tabpanel").get_by_role("button", name=re.compile("write|generate|summar", re.I))).to_have_count(0)

    card.get_by_role("button", name=whole["title"], exact=True).click()
    expect(ui.page).to_have_url(re.compile(rf"tab=themes&theme={whole['id']}$"))
    expect(card.get_by_role("region", name="Sub-themes", exact=True).get_by_role("listitem")).to_have_count(2)
    members = ui.theme_members(whole["id"])
    expect(card.get_by_role("region", name="Entities", exact=True).get_by_role("listitem")).to_have_count(len(members))
    card.get_by_role("button", name=f"Show {members[1]['name']} in the graph", exact=True).click()
    expect(ui.page.get_by_role("tab", name="Graph", exact=True)).to_have_attribute("aria-selected", "true")
    expect(details(ui).get_by_role("heading", name=members[1]["name"], exact=True)).to_be_visible()
    expect(ui.page).to_have_url(re.compile(r"/groups/group-a/graph$"))


def test_themes_are_searched_by_what_they_hold(make_ui):
    ui = make_ui("group")
    open_graph(ui, "themes")
    wanted = next(theme for theme in ui.graph["themes"] if theme["level"] == 0)
    member = ui.theme_members(wanted["id"])[-1]["name"]
    box = ui.page.get_by_role("searchbox", name="Search themes", exact=True)
    box.fill(member)
    expect(theme_card(ui, wanted)).to_have_count(1)
    box.fill("nothing by this name")
    expect(ui.page.get_by_text("No themes match")).to_be_visible()


def test_the_selected_nodes_theme_opens_from_the_graph(make_ui):
    ui = make_ui("group")
    hub = open_hub(ui)
    theme = next(theme for theme in ui.graph["themes"] if theme["id"] == hub["cluster_ids"][0])
    details(ui).get_by_role("region", name="Theme", exact=True).get_by_role("button", name=theme["title"], exact=True).click()
    expect(ui.page.get_by_role("tab", name="Themes", exact=True)).to_have_attribute("aria-selected", "true")
    opened = theme_card(ui, theme).get_by_role("button", name=theme["title"], exact=True)
    expect(opened).to_have_attribute("aria-expanded", "true")
    opened.click()
    expect(opened).to_have_attribute("aria-expanded", "false")


def test_a_theme_on_another_page_of_the_list_is_shown_above_it(make_ui):
    ui = make_ui("group")
    first = next(theme for theme in ui.graph["themes"] if theme["level"] == 0)
    ui.graph["themes"] = [
        *({**first, "id": f"filler-{number}", "title": f"Filler {number}"} for number in range(20)), *ui.graph["themes"],
    ]
    open_graph(ui, f"themes&theme={first['id']}")
    opened = ui.page.get_by_role("region", name="Opened theme", exact=True)
    expect(opened.get_by_role("button", name=first["title"], exact=True)).to_have_attribute("aria-expanded", "true")
    expect(ui.page.get_by_text("1–20 of 32 themes")).to_be_visible()


@pytest.mark.parametrize("resource,retry", [("themes", "Retry themes"), ("theme", "Retry theme")])
def test_a_failed_theme_read_can_be_retried(make_ui, resource, retry):
    ui = make_ui("group")
    ui.fail_graph_once(resource)
    first = next(theme for theme in ui.graph["themes"] if theme["level"] == 0)
    open_graph(ui, f"themes&theme={first['id']}")
    ui.page.get_by_role("button", name=retry, exact=True).click()
    expect(theme_card(ui, first).get_by_role("region", name="Entities", exact=True).get_by_role("listitem").first).to_be_visible()
    expect(ui.page.get_by_role("alert")).to_have_count(0)


def test_a_node_in_no_theme_and_a_graph_without_themes(make_ui):
    ui = make_ui("group")
    ui.graph["themes"] = []
    open_hub(ui)
    expect(details(ui).get_by_role("region", name="Sources", exact=True).get_by_role("listitem").first).to_be_visible()
    expect(details(ui).get_by_role("region", name="Theme", exact=True)).to_have_count(0)
    choose_tab(ui, "Themes")
    expect(ui.page.get_by_text("No themes yet")).to_be_visible()


def test_schema_tab_lists_both_kinds_of_type(make_ui):
    ui = make_ui("group")
    open_graph(ui)
    choose_tab(ui, "Schema")
    for region, types in (("Entity types", "entity_types"), ("Relationship types", "relationship_types")):
        section = ui.page.get_by_role("region", name=region, exact=True)
        expect(section.get_by_role("listitem")).to_have_count(len(ui.graph["schema"][types]))
        first = ui.graph["schema"][types][0]
        expect(section.get_by_role("listitem").first).to_contain_text(first["name"])
        expect(section.get_by_role("listitem").first).to_contain_text(str(first["count"]))


def test_entities_tab_pages_filters_and_opens_the_graph(make_ui):
    ui = make_ui("group")
    open_graph(ui, "entities")
    entities = ui.page.get_by_role("list", name="Entities", exact=True).get_by_role("listitem")
    expect(entities).to_have_count(50)
    # Files and tags are nodes too, but they are not entities.
    total = sum(node["node_kind"] == "entity" for node in ui.graph["nodes"])
    assert total < len(ui.graph["nodes"])
    expect(ui.page.get_by_text(f"1–50 of {total} entities")).to_be_visible()
    ui.page.get_by_role("button", name="Next", exact=True).click()
    expect(ui.page.get_by_text(f"51–100 of {total} entities")).to_be_visible()
    ui.page.get_by_role("combobox", name="Entity type", exact=True).select_option("Site")
    sites = [node for node in ui.graph["nodes"] if node["entity_type"] == "Site"]
    expect(entities).to_have_count(len(sites))
    first = min(sites, key=lambda node: node["name"].lower())
    ui.page.get_by_role("button", name=f"Show {first['name']} in the graph", exact=True).click()
    expect(ui.page.get_by_role("tab", name="Graph", exact=True)).to_have_attribute("aria-selected", "true")
    expect(details(ui).get_by_role("heading", name=first["name"], exact=True)).to_be_visible()


def test_relationships_tab_reads_as_sentences(make_ui):
    ui = make_ui("group")
    open_graph(ui, "relationships")
    ui.page.get_by_role("combobox", name="Relationship type", exact=True).select_option("leads")
    leads = [edge for edge in ui.graph["edges"] if edge["relationship_type"] == "leads"]
    rows = ui.page.get_by_role("list", name="Relationships", exact=True).get_by_role("listitem")
    expect(rows).to_have_count(min(50, len(leads)))
    expect(rows.first).to_contain_text(ui.by_id[leads[0]["source_node_id"]]["name"])
    expect(rows.first).to_contain_text(ui.by_id[leads[0]["target_node_id"]]["name"])
    ui.page.get_by_role("searchbox", name="Search relationships by entity name", exact=True).fill("nobody by this name")
    expect(ui.page.get_by_text("No relationships match")).to_be_visible()


@pytest.mark.parametrize("scope,role,history", [
    ("personal", None, True), ("group", "Owner", True), ("group", "User", False), ("public", None, False),
])
def test_versions_tab_shows_the_history_only_to_managers(make_ui, scope, role, history):
    ui = make_ui(scope, building=True, **({"role": role} if role else {}))
    open_graph(ui, "versions")
    now = ui.page.get_by_role("region", name="In use now", exact=True)
    expect(now.get_by_text("320", exact=True)).to_be_visible()
    expect(now.get_by_role("progressbar", name="Building version 4")).to_be_visible()
    section = ui.page.get_by_role("region", name="Version history", exact=True)
    if history:
        expect(section.get_by_role("listitem")).to_have_count(4)
        for label in ("Published", "Building", "Replaced", "Failed"):
            expect(section.get_by_text(label, exact=True)).to_be_visible()
        expect(section.get_by_text("1 item couldn't be read and was left out.")).to_be_visible()
    else:
        expect(section).to_have_count(0)
        assert not [item for item in ui.graph_requests if item[0] == "versions"]


def test_tabs_follow_the_keyboard_and_the_address(make_ui):
    ui = make_ui("group")
    open_graph(ui, "schema")
    ui.page.get_by_role("tab", name="Schema", exact=True).focus()
    ui.page.keyboard.press("ArrowRight")
    expect(ui.page.get_by_role("tab", name="Entities", exact=True)).to_be_focused()
    expect(ui.page).to_have_url(re.compile(r"\?tab=entities$"))
    ui.page.keyboard.press("Home")
    expect(ui.page).to_have_url(re.compile(r"/groups/group-a/graph$"))


def test_workspace_without_a_graph_says_so(make_ui):
    ui = make_ui("group")
    ui.graph["status"] = dict(DISABLED_STATUS)
    open_graph(ui)
    expect(ui.page.get_by_text("The knowledge graph isn't turned on for this workspace")).to_be_visible()
    expect(ui.page.get_by_text("The workspace's owner can turn it on in its Settings.")).to_be_visible()
    expect(ui.page.get_by_role("tablist")).to_have_count(0)
    assert {item[0] for item in ui.graph_requests} == {"status"}


def test_first_build_shows_progress_before_anything_is_published(make_ui):
    ui = make_ui("group")
    ui.graph["status"] = {
        **DISABLED_STATUS, "enabled": True, "status": "building", "building_version": 1,
        "build": {
            "total_documents": 10, "completed_documents": 9, "failed_documents": 1, "phase": "writing",
            "phase_number": 4, "phase_count": 6, "phase_completed": 500, "phase_total": 1000,
        },
    }
    open_graph(ui)
    expect(ui.page.get_by_text("Nothing published yet")).to_be_visible()
    expect(ui.page.get_by_role("progressbar", name="Building version 1")).to_have_attribute("aria-valuenow", "58")
    expect(ui.page.get_by_text(
        "Building version 1: storing the graph, step 4 of 6, 500 of 1,000.")).to_be_visible()


@pytest.mark.parametrize("completed,percent", [(0, "0"), (11, "30")])
def test_reading_files_is_counted_from_nothing(make_ui, completed, percent):
    ui = make_ui("group")
    failed = 1 if completed else 0
    ui.graph["status"] = {
        **DISABLED_STATUS, "enabled": True, "status": "queued",
        "reading": {"documents": {"total": 40, "completed": completed, "failed": failed}, "other": None},
    }
    open_graph(ui)
    expect(ui.page.get_by_role("progressbar", name="Reading files")).to_have_attribute("aria-valuenow", percent)
    expect(ui.page.get_by_text(f"Reading files: {completed + failed} of 40 read")).to_be_visible()


def failed_status(**changes):
    return {
        **DISABLED_STATUS, "enabled": True, "status": "failed", "can_rebuild": True,
        "failure": {"code": "embedding_unavailable", "message": "The embedding model is not available.",
                    "failed_at": "2026-12-23T10:00:00Z", "retry_at": None}, **changes,
    }


def test_a_failed_build_says_why_and_can_be_started_again(make_ui):
    ui = make_ui("group")
    ui.graph["status"] = failed_status()
    open_graph(ui)
    problem = ui.page.get_by_role("status", name="Knowledge graph problem")
    expect(problem).to_contain_text(
        "The last build failed. The embedding model is not available. It isn't tried again by itself.")
    ui.fail_graph_once("rebuild", status=409, error="Nothing in this knowledge graph failed.")
    again = problem.get_by_role("button", name="Build again", exact=True)
    again.click()
    expect(problem.get_by_role("alert")).to_contain_text("Nothing in this knowledge graph failed.")
    again.click()
    expect(problem).to_have_count(0)
    assert len(ui.rebuilds) == 2


def test_a_waiting_build_says_when_it_is_tried_again_and_a_reader_gets_no_button(make_ui):
    ui = make_ui("group", role="User")
    ui.graph["status"] = failed_status(status="queued", can_rebuild=False)
    ui.graph["status"]["failure"]["retry_at"] = "2026-12-23T14:00:00Z"
    open_graph(ui)
    problem = ui.page.get_by_role("status", name="Knowledge graph problem")
    expect(problem).to_contain_text("It is tried again at Dec 23, 2026")
    expect(problem.get_by_role("button")).to_have_count(0)


def test_files_that_failed_can_be_read_again_after_a_build_that_went_through(make_ui):
    ui = make_ui("group")
    ui.graph["status"]["can_rebuild"] = True
    open_graph(ui)
    problem = ui.page.get_by_role("status", name="Knowledge graph problem")
    expect(problem).to_contain_text("Some files couldn't be read")
    problem.get_by_role("button", name="Try those files again", exact=True).click()
    expect(problem).to_have_count(0)
    assert len(ui.rebuilds) == 1


@pytest.mark.parametrize("resource,retry", [
    ("status", "Retry knowledge graph"), ("neighborhood", "Try again"), ("nodes", "Try again"), ("node", "Retry files"),
])
def test_a_failed_read_says_so_and_can_be_retried(make_ui, resource, retry):
    ui = make_ui("group")
    ui.fail_graph_once(resource)
    open_graph(ui)
    expect(ui.page.get_by_role("alert")).to_contain_text("The knowledge graph is temporarily unavailable.")
    ui.page.get_by_role("button", name=retry, exact=True).click()
    expect(details(ui).get_by_role("heading", name=ui.hub()["name"], exact=True)).to_be_visible()
    expect(ui.page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("scope", list(SCOPES))
@pytest.mark.parametrize("state,label", [
    ("on", "On"), ("building", "On, updating"), ("off", "Not turned on"), ("failed", "Status unavailable"),
    ("queued", "On, building"), ("build_failed", "On, build failed"), ("not_built", "On, nothing published"),
])
def test_overview_shows_whether_the_graph_is_on(make_ui, scope, state, label):
    ui = make_ui(scope, building=state == "building")
    if state == "off":
        ui.graph["status"] = dict(DISABLED_STATUS)
    if state in ("queued", "build_failed", "not_built"):
        ui.graph["status"] = {
            **DISABLED_STATUS, "enabled": True, "status": "failed" if state == "build_failed" else state,
        }
    if state == "failed":
        ui.fail_graph_once("status")
    ui.open(ui.path)
    card = ui.page.get_by_role("link").filter(has_text="Knowledge graph").filter(has_text="how they connect")
    expect(card.get_by_text(label, exact=True)).to_be_visible()
    assert {item[0] for item in ui.graph_requests} == {"status"}
    if state == "on":
        capture(ui, f"overview-{scope}")


@pytest.mark.parametrize("theme,width,height", [
    ("light", 1440, 900), ("dark", 1440, 900), ("light", 390, 844), ("dark", 390, 844),
])
def test_every_tab_fits_and_is_captured(make_ui, theme, width, height):
    ui = make_ui("group", building=True)
    open_hub(ui, theme=theme, width=width, height=height)
    expect_painted(ui)
    name = f"{theme}-{width}"
    capture(ui, f"graph-{name}")
    ui.assert_no_overflow()
    for tab in ("Themes", "Schema", "Entities", "Relationships", "Sources", "Versions"):
        choose_tab(ui, tab)
        expect(ui.page.get_by_role("tabpanel", name=tab, exact=True).get_by_role("listitem").first).to_be_visible()
        capture(ui, f"{tab.lower()}-{name}")
        ui.assert_no_overflow()


def test_a_conversation_is_removed_and_added_back(make_ui):
    ui = make_ui("personal")
    ui.read_from_conversations = True
    open_hub(ui)
    expect(details(ui).get_by_text("Planning meeting 1", exact=True)).to_be_visible()
    choose_tab(ui, "Sources")
    panel = ui.page.get_by_role("tabpanel", name="Sources", exact=True)
    expect(panel.get_by_text("12 conversations", exact=True)).to_be_visible()
    panel.get_by_placeholder("Search sources").fill("meeting 12")
    expect(panel.get_by_role("list", name="Sources", exact=True).get_by_role("listitem")).to_have_count(1)
    panel.get_by_role("button", name="Remove Planning meeting 12 from the graph", exact=True).click()
    expect(panel.get_by_text("Removed", exact=True)).to_be_visible()
    panel.get_by_role("button", name="Add Planning meeting 12 back", exact=True).click()
    expect(panel.get_by_text("In graph", exact=True)).to_be_visible()
    assert ui.source_changes == [
        ("conversation:c12", {"included": False}), ("conversation:c12", {"included": True}),
    ]


def test_a_reader_sees_the_sources_without_a_remove_button(make_ui):
    ui = make_ui("public")
    open_hub(ui)
    choose_tab(ui, "Sources")
    panel = ui.page.get_by_role("tabpanel", name="Sources", exact=True)
    expect(panel.get_by_text("Planning meeting 1", exact=True)).to_be_visible()
    expect(panel.get_by_role("button", name=re.compile("^Remove"))).to_have_count(0)


def test_a_large_graph_stays_usable(make_ui):
    """Open busy neighborhoods of a 5,000-node graph one after another; the view keeps up."""
    ui = make_ui("group", nodes=5000)
    node = open_hub(ui)
    shown = set()
    for _step in range(5):
        if ui.page.get_by_role("button", name="Show more connections", exact=True).count():
            ui.page.get_by_role("button", name="Show more connections", exact=True).click()
        shown |= {node["id"], *ui.neighbors(node["id"])}
        expect(canvas(ui)).to_have_attribute("data-node-count", str(len(shown)))
        connections = details(ui).get_by_role("region", name=re.compile("^Connections"))
        connections.get_by_role("button", name=re.compile("^Show all")).click()
        node = max((ui.by_id[item] for item in ui.neighbors(node["id"])),
                   key=lambda item: len(ui.neighbors(item["id"]) - shown))
        connections.get_by_role("button", name=re.compile(rf"{re.escape(node['name'])}$")).first.click()
        expect(details(ui).get_by_role("heading", name=node["name"], exact=True)).to_be_visible()
        expect(ui.page.get_by_role("button", name="Loading connections...")).to_have_count(0)
    capture(ui, "graph-large")
    ui.page.get_by_role("button", name="Rearrange", exact=True).click()
    expect_painted(ui)
    capture(ui, "graph-large-arranged")
    assert len(shown) > 200
