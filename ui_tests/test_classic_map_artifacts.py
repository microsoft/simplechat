# test_classic_map_artifacts.py
"""
Browser test for maps, charts and diagrams in the classic document lists.
Version: 1.0.421
Implemented in: 1.0.367

This test ensures that the shared helper the classic personal and group lists use gives a map, chart or
diagram a View link and icon, gives a file neither, and writes a hostile title only as text. The lists themselves are
checked for using it and for hiding the file-only controls.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
SCRIPT = ROOT / "static" / "js" / "workspace-artifacts.js"
MAP = {
    "id": "doc-1", "title": "Field survey", "document_kind": "artifact", "artifact_type": "map",
    "artifact_ref": {"map_id": "map-0123456789abcdef0123"},
}

pytestmark = pytest.mark.ui


@pytest.fixture
def row(page):
    page.set_content("<div id='row'></div>")
    page.add_script_tag(path=str(SCRIPT))

    def draw(document, workspace="personal"):
        page.evaluate(
            "([doc, workspace]) => { document.getElementById('row').innerHTML ="
            " WorkspaceArtifacts.iconHtml(doc) + WorkspaceArtifacts.viewButtonHtml(doc, workspace); }",
            [document, workspace],
        )
        return page.locator("#row")

    return draw


def test_a_map_row_opens_the_live_map(row):
    link = row(MAP, "group:team-1").get_by_role("link", name="View map: Field survey")
    assert link.get_attribute("href") == "/maps/map-0123456789abcdef0123?document_id=doc-1&workspace=group%3Ateam-1"


@pytest.mark.parametrize("artifact_type,label,icon", [("chart", "Chart", "bi-bar-chart-line"), ("diagram", "Diagram", "bi-diagram-3")])
def test_a_chart_or_diagram_opens_in_the_modern_interface(page, row, artifact_type, label, icon):
    document = {"id": "doc 1", "title": "Revenue", "document_kind": "artifact", "artifact_type": artifact_type}
    drawn = row(document)
    link = drawn.get_by_role("link", name=f"View {artifact_type}: Revenue")
    assert link.get_attribute("href") == "/v2/workspace/documents?document_id=doc+1"
    assert f"{label}: " in drawn.inner_text() and drawn.locator(f".{icon}").count() == 2
    assert row(document, "group:team-1").get_by_role("link").get_attribute("href") == (
        "/v2/groups/team-1/documents?document_id=doc+1"
    )
    assert page.evaluate("(doc) => WorkspaceArtifacts.iconClass(doc)", document) == icon


def test_a_file_row_is_unchanged(row):
    for document in ({"id": "f", "title": "a.pdf"}, {**MAP, "artifact_ref": {"map_id": "../admin"}}):
        assert row(document).inner_html() == ""


def test_a_hostile_title_stays_text(page, row):
    # xss-check: ignore - hostile title this test proves never becomes markup.
    title = '"><img src=x onerror="window.__ran = true">'
    drawn = row({**MAP, "id": title, "title": title})
    assert drawn.locator("img").count() == 0
    assert drawn.get_by_role("link").get_attribute("aria-label") == f"View map: {title}"
    assert drawn.get_by_role("link").get_attribute("href").startswith("/maps/map-0123456789abcdef0123?document_id=%22%3E")
    assert page.evaluate("window.__ran === undefined")


def test_duplicate_makes_a_copy_and_refreshes_the_list(page):
    asked = []

    def answer(route):
        asked.append((route.request.method, route.request.url.split("simplechat.test", 1)[1]))
        if "doc%202" in route.request.url:
            route.fulfill(status=403, json={"error": "You cannot add to this group."})
        else:
            route.fulfill(status=201, json={"document_id": "copy-1", "title": "Field survey (copy)"})

    page.route("**/api/**", answer)
    page.route("**/list", lambda route: route.fulfill(content_type="text/html", body="<ul id='row'></ul>"))
    page.goto("https://simplechat.test/list")
    page.add_script_tag(path=str(SCRIPT))
    page.evaluate("""([map, group]) => {
        window.said = [];
        window.showToast = (message, kind) => window.said.push([kind, message]);
        document.addEventListener('workspace-artifact-duplicated', (event) => window.said.push(['refresh', event.detail.workspace]));
        const items = WorkspaceArtifacts;
        document.getElementById('row').innerHTML = items.duplicateItemHtml(map, 'personal')
            + items.duplicateItemHtml(group, 'group:team-1', true)
            + items.duplicateItemHtml(map, 'group:team-1', false) + items.duplicateItemHtml({id: 'f'}, 'personal');
    }""", [MAP, {**MAP, "id": "doc 2"}])
    buttons = page.get_by_role("button", name="Duplicate")
    assert buttons.count() == 2, "not for a file, nor for someone who cannot add to the group"
    buttons.nth(0).click()
    page.wait_for_function("window.said.length === 2")
    buttons.nth(1).click()
    page.wait_for_function("window.said.length === 3")
    assert asked == [("POST", "/api/documents/doc-1/duplicate"), ("POST", "/api/group_documents/doc%202/duplicate?group_id=team-1")]
    assert page.evaluate("window.said") == [
        ["success", 'Created "Field survey (copy)".'], ["refresh", "personal"], ["danger", "You cannot add to this group."],
    ]


def test_both_classic_lists_use_it():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert "js/workspace-artifacts.js" in base
    for path in ("static/js/workspace/workspace-documents.js", "static/js/workspace/workspace-tags.js",
                 "templates/group_workspaces.html"):
        source = (ROOT / path).read_text(encoding="utf-8")
        assert "WorkspaceArtifacts?.viewButtonHtml(" in source and "WorkspaceArtifacts?.isArtifact(" in source, path
        assert "WorkspaceArtifacts?.duplicateItemHtml(" in source and "WorkspaceArtifacts?.iconHtml(" in source, path
