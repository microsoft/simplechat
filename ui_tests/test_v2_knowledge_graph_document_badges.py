# test_v2_knowledge_graph_document_badges.py
"""
UI test for the knowledge graph badge of a document in the V2 interface.
Version: 1.0.395
Implemented in: 1.0.395

This test ensures that a file's graph badge moves on without reloading the page, that a file which
just finished processing picks up its badge, and that no badge is shown where the graph is off.
"""

import copy
from datetime import datetime, timezone

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.knowledge_graph import DISABLED_STATUS
from ui_tests.fixtures.public_documents import PublicDocumentsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401


pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]


class BadgeFixture(PublicDocumentsFixture):
    graph_status = {**DISABLED_STATUS, "enabled": True, "status": "queued"}

    def record(self, identifier):
        return next(row for row in self.documents["pub-a"] if row["id"] == identifier)

    def _dispatch(self, route, entry):
        if entry.path == "/api/knowledge-graph/public/pub-a/status":
            self._json(route, self.graph_status)
            return
        super()._dispatch(route, entry)

    def start(self):
        self.page.clock.install()
        self.open("/public/pub-a/documents")
        expect(self.page.get_by_role("button", name="Details for Research brief", exact=True)).to_be_visible()

    def badge(self, title):
        row = self.page.get_by_role("row").filter(
            has=self.page.get_by_role("button", name=f"Details for {title}", exact=True))
        return row.locator("[data-graph-status]").first


@pytest.fixture
def ui(page):
    fixture = BadgeFixture(page)
    yield fixture
    fixture.assert_clean()


def stamp():
    return datetime.now(timezone.utc).isoformat()


def test_a_badge_moves_on_by_itself(ui):
    ui.record("same-document").update(graph_status="queued", graph_updated_at=stamp())
    ui.start()
    expect(ui.badge("Research brief")).to_have_attribute("data-graph-status", "queued")
    ui.record("same-document").update(graph_status="in_graph", graph_version=1)
    ui.page.clock.run_for(31_000)
    expect(ui.badge("Research brief")).to_have_attribute("data-graph-status", "in_graph")


def test_a_file_that_just_finished_picks_up_its_badge(ui):
    ui.start()
    expect(ui.badge("Indexing source")).to_have_count(0)
    # The file is ready one read before the graph is told about it.
    record = ui.record("processing-report")
    record.update(percentage_complete=100, status="Processing complete")
    with ui.page.expect_response(lambda response: response.url.endswith("/documents/processing-report")):
        ui.page.clock.run_for(5_100)
    record.update(graph_status="queued", graph_updated_at=stamp())
    ui.page.clock.run_for(5_100)
    expect(ui.badge("Indexing source")).to_have_attribute("data-graph-status", "queued")


def test_no_badge_where_the_graph_is_off(ui):
    ui.graph_status = copy.deepcopy(DISABLED_STATUS)
    ui.record("same-document").update(graph_status="in_graph", graph_version=1, graph_updated_at=stamp())
    ui.start()
    expect(ui.badge("Research brief")).to_have_count(0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
