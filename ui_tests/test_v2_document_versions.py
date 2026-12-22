# test_v2_document_versions.py
"""
Browser test for the version list in the V2 documents list.
Version: 1.0.358
Implemented in: 1.0.358

This test ensures that, with document version hashes on, a document's row opens every version
with its hash, person, way in and size; that a version without a receipt says so; that a held
version's hash is hidden; and that nothing changes while the setting is off.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_documents import connect_options, group_documents_ui  # noqa: F401
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]
HASH = "3f" * 32


@pytest.fixture
def versions_ui(group_documents_ui, monkeypatch):
    ui = group_documents_ui
    ui.hashes_on = True
    bootstrap = ui._bootstrap

    def with_setting():
        payload = bootstrap()
        payload["features"]["enable_document_version_hashes"] = ui.hashes_on
        return payload

    monkeypatch.setattr(ui, "_bootstrap", with_setting)
    ui.versions[("group-a", "same-document")][0]["version_receipt"] = {
        "schema": 1, "arrival": "file_sync", "received_at": "2026-12-22T10:00:00Z",
        "received_by_user_id": "user-1", "received_by_display_name": "Avery Example",
        "sha256": HASH, "size_bytes": 2048,
    }
    return ui


def open_documents(ui, **options):
    ui.open("/groups/group-a/documents", **options)
    expect(ui.page.get_by_role("button", name="Details for Research brief", exact=True)).to_be_visible()


def toggle(ui, name):
    return ui.page.get_by_role("button", name=f"Versions of {name}", exact=True)


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_a_row_opens_every_version_with_its_receipt(versions_ui, width, height):
    ui = versions_ui
    open_documents(ui, width=width, height=height)
    expect(toggle(ui, "Research brief")).to_have_attribute("aria-expanded", "false")
    toggle(ui, "Research brief").click()
    expect(toggle(ui, "Research brief")).to_have_attribute("aria-expanded", "true")

    current = ui.page.get_by_role("listitem").filter(has_text="Version 3 (current)")
    for text in (HASH, "Avery Example", "File sync", "2 KB"):
        expect(current.get_by_text(text, exact=True)).to_be_visible()
    expect(current.get_by_role("button", name="Copy SHA-256 hash of version 3", exact=True)).to_be_visible()
    earlier = ui.page.get_by_role("listitem").filter(has_text="Earlier research brief")
    expect(earlier.get_by_text("Not recorded", exact=True)).to_have_count(3)
    # Opening the list neither selects the document nor opens its details.
    expect(ui.page.get_by_role("checkbox", name="Select Research brief", exact=True)).not_to_be_checked()
    ui.assert_no_overflow()

    toggle(ui, "Research brief").click()
    expect(ui.page.get_by_text(HASH, exact=True)).to_have_count(0)


def test_a_version_awaiting_approval_hides_its_hash(versions_ui):
    ui = versions_ui
    open_documents(ui)
    toggle(ui, "Published report").click()
    expect(ui.page.get_by_text("The hash is hidden until this version is available.", exact=True)).to_be_visible()


def test_nothing_changes_while_the_setting_is_off(versions_ui):
    ui = versions_ui
    ui.hashes_on = False
    open_documents(ui)
    expect(toggle(ui, "Research brief")).to_have_count(0)
    ui.page.get_by_role("button", name="Details for Research brief", exact=True).click()
    ui.page.get_by_role("button", name="Version history", exact=True).click()
    expect(ui.page.get_by_text("Version 3 (current)", exact=True)).to_be_visible()
    expect(ui.page.get_by_text(HASH, exact=True)).to_have_count(0)
