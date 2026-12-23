# test_v2_document_graph_badge.py
"""
Browser coverage for the knowledge graph badge on V2 documents.
Version: 1.0.409
Implemented in: 1.0.357

Checks each graph_status the contract defines in the documents table, the tiles and the details pane
of the real production SPA, and that a document without one shows no badge anywhere.
"""

import copy
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_documents import GroupDocumentsFixture, connect_options  # noqa: F401
from ui_tests.fixtures.knowledge_graph import DISABLED_STATUS


pytestmark = pytest.mark.ui
SCREENSHOTS = Path(os.environ.get(
    "SIMPLECHAT_UI_SCREENSHOTS", str(Path(__file__).parent / "artifacts" / "knowledge-graph"),
))
STATES = [
    ({"graph_status": "not_included"}, "Not in graph", "isn't part of the workspace's knowledge graph"),
    ({"graph_status": "not_included", "graph_reason": "No speech was found in this recording."}, "Not in graph",
     "No speech was found in this recording."),
    ({"graph_status": "queued"}, "Graph: queued", "Waiting for its entities"),
    ({"graph_status": "extracting"}, "Graph: extracting", "are being extracted"),
    ({"graph_status": "extracted"}, "Graph: extracted", "when the next version is published"),
    ({"graph_status": "in_graph", "graph_version": 3}, "In graph", "knowledge graph, version 3"),
    ({"graph_status": "failed", "graph_error": "The file is too large to read."}, "Graph: failed", "The file is too large to read."),
]


class GraphDocumentsFixture(GroupDocumentsFixture):
    """The page asks whether the graph is on only when a document it lists has a graph status."""

    def _dispatch(self, route, entry):
        if entry.method == "GET" and entry.path == "/api/knowledge-graph/group/group-a/status":
            self._json(route, {**DISABLED_STATUS, "enabled": True})
            return
        super()._dispatch(route, entry)


@pytest.fixture
def graph_documents_ui(page):
    fixture = GraphDocumentsFixture(page)
    yield fixture
    fixture.assert_clean()


def set_status(ui, fields):
    record = next(item for item in ui.documents["group-a"] if item["id"] == "same-document")
    record.update(copy.deepcopy(fields))


def open_documents(ui, **options):
    ui.open("/groups/group-a/documents", **options)
    expect(details_button(ui)).to_be_visible()


def details_button(ui):
    return ui.page.get_by_role("button", name="Details for Research brief", exact=True)


@pytest.mark.parametrize("fields,label,detail", STATES, ids=[state[0]["graph_status"] for state in STATES])
@pytest.mark.parametrize("width", [1440, 390])
def test_badge_shows_in_the_table_the_tiles_and_the_details(graph_documents_ui, fields, label, detail, width):
    ui = graph_documents_ui
    set_status(ui, fields)
    open_documents(ui, width=width, height=900)
    badge = ui.page.locator(f"[data-graph-status='{fields['graph_status']}']")
    expect(ui.page.get_by_role("row").locator(badge)).to_have_text(label)
    expect(badge).to_have_count(1)
    if width < 768:
        ui.page.get_by_role("button", name="Document view options", exact=True).click()
    ui.page.get_by_role("button", name="Tiles view", exact=True).click()
    expect(ui.page.get_by_role("row")).to_have_count(0)
    expect(badge).to_have_text(label)
    details_button(ui).click()
    section = ui.page.get_by_role("complementary").filter(has=ui.page.get_by_role("heading", name="Knowledge graph", exact=True))
    expect(section.locator(badge)).to_have_text(label)
    expect(section.get_by_text(detail)).to_be_visible()
    ui.assert_no_overflow()
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    ui.page.screenshot(path=str(SCREENSHOTS / f"badge-{fields['graph_status']}-{width}.png"))


def test_a_document_without_a_status_has_no_badge(graph_documents_ui):
    ui = graph_documents_ui
    open_documents(ui)
    details_button(ui).click()
    expect(ui.page.get_by_role("complementary").filter(has_text="Research brief").first).to_be_visible()
    expect(ui.page.locator("[data-graph-status]")).to_have_count(0)
    expect(ui.page.get_by_role("heading", name="Knowledge graph", exact=True)).to_have_count(0)
