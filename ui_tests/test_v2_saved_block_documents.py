# test_v2_saved_block_documents.py
"""
Production-SPA coverage for saved charts, diagrams and images in Documents.
Version: 1.0.418
Implemented in: 1.0.408

The real SPA runs against closed synthetic document APIs, with no live data. This test ensures that a
saved chart or diagram in the documents list is named by its kind, offers no file-only action, opens
through its document in the workspace it was opened from, and that Duplicate starts one copy.
"""

import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.workspace_authoring import connect_options  # noqa: E402,F401
from ui_tests.test_v2_document_provenance import (  # noqa: E402
    ProvenanceDocumentsFixture, details_pane, personal_document, show_details,
)
from ui_tests.test_v2_saved_blocks import CHART, DIAGRAM, fingerprint  # noqa: E402

pytestmark = pytest.mark.ui
ITEMS = {
    "chart-doc": ("chart", "simplechart", "Revenue by region", CHART),
    "diagram-doc": ("diagram", "mermaid", "Intake process", DIAGRAM),
    "image-doc": ("image", "image", "A red lighthouse", ""),
}


def item_document(identifier, artifact_type, title, **overrides):
    record = personal_document(
        identifier, title, file_name=title, file_type="", document_kind="artifact", artifact_type=artifact_type,
        tags=[artifact_type], system_tags=[artifact_type], **overrides,
    )
    record.pop("file_size")
    return record


class SavedBlockDocumentsFixture(ProvenanceDocumentsFixture):
    def __init__(self, page):
        super().__init__(page)
        self.workspace_documents.clear()
        self.workspace_documents.update({
            identifier: item_document(identifier, item[0], item[2]) for identifier, item in ITEMS.items()
        })
        self.reads = []
        self.duplicates = []

    def _dispatch(self, route, entry):
        path, method = entry.path, entry.method
        read = re.fullmatch(r"/api/saved-blocks/([^/]+)", path)
        if method == "GET" and read:
            self.reads.append(entry.query)
            _type, kind, title, source = ITEMS[read.group(1)]
            entry = {
                "source_hash": fingerprint(source), "current": 0, "chat": [],
                "revisions": [{"id": "v1", "source": source, "origin": "original", "prompt": title}],
                "artifact": {
                    "document_id": read.group(1), "title": title, "version": 1, "live": True, "can_edit": True,
                    "can_open": True, "complete": True,
                },
            }
            self._json(route, {
                "document_id": read.group(1), "title": title, "block_kind": kind, "block_index": 0,
                "source_hash": fingerprint(source), "original_source": source,
                **({"image_revisions": entry} if kind == "image" else {"block_revisions": {kind: {"0": entry}}}),
            })
        elif method == "GET" and re.fullmatch(r"/api/saved-blocks/[^/]+/image", path):
            self.reads.append({"workspace": entry.query["workspace"]})
            route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>')
        elif method == "POST" and re.fullmatch(r"/api/documents/[^/]+/duplicate", path):
            source = self.workspace_documents[path.split("/")[3]]
            self.duplicates.append(source["id"])
            title = f"{source['title']} (copy)"
            self.workspace_documents["copy"] = item_document(
                "copy", source["artifact_type"], title, derived_from={"document_id": source["id"], "artifact_version": 1},
            )
            self._json(route, {"document_id": "copy", "title": title, "workspace": "personal", "status": "ready"}, 202)
        else:
            super()._dispatch(route, entry)


@pytest.fixture
def documents(page):
    fixture = SavedBlockDocumentsFixture(page)
    fixture.open("/workspace/documents")
    yield fixture
    fixture.assert_clean()


@pytest.mark.parametrize("identifier", list(ITEMS))
def test_an_item_opens_from_its_details_and_has_no_file_actions(documents, identifier):
    artifact_type, _kind, title, _source = ITEMS[identifier]
    show_details(documents, title)
    pane = details_pane(documents)
    expect(pane.get_by_role("heading", name=artifact_type.title(), exact=True)).to_be_visible()
    for name in ("Download", "Extract metadata"):
        expect(pane.get_by_role("button", name=name)).to_have_count(0)
    expect(pane.get_by_role("button", name=re.compile(rf"Remove.*\b{artifact_type}\b"))).to_have_count(0)

    pane.get_by_role("button", name="View", exact=True).click()
    dialog = documents.page.get_by_role("dialog", name="Edit image" if artifact_type == "image" else f"Editing {title}")
    expect(dialog.get_by_text("Saved to workspace · version 1.")).to_be_visible()
    # It listens for Escape from when it takes the focus.
    expect(dialog.get_by_role("button", name="Close the editor")).to_be_focused()
    assert documents.reads and all(query == {"workspace": ["personal"]} for query in documents.reads), documents.reads
    documents.page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)


def test_duplicate_starts_one_copy_and_lists_it(documents):
    title = ITEMS["chart-doc"][2]
    show_details(documents, title)
    details_pane(documents).get_by_role("button", name="Duplicate", exact=True).click()
    expect(documents.page.get_by_role("button", name=f"Details for {title} (copy)", exact=True)).to_be_visible()
    assert documents.duplicates == ["chart-doc"]
