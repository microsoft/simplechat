# test_v2_workspace_agreement.py
"""
Browser test for a group's workspace agreement.
Version: 1.0.402
Implemented in: 1.0.402

This test ensures that a member sees the agreement in place of the group's content and accepts
exactly the version shown; that a text changed meanwhile is shown before it can be accepted; that
Members and Settings stay available; and that the Owner sends only what changed.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.workspace_agreement import agreement_answer, agreement_ui  # noqa: F401


@pytest.mark.parametrize("theme,width,height", [("light", 1280, 900), ("dark", 390, 844)])
def test_the_content_opens_after_the_member_accepts(agreement_ui, theme, width, height):  # noqa: F811
    ui = agreement_ui
    ui.arrange("User")
    ui.open("/groups/group-a/documents", theme=theme, width=width, height=height)
    text = ui.page.get_by_role("region", name="Workspace agreement")
    expect(text).to_contain_text("Use it only for this case.")
    assert not [entry for entry in ui.requests if entry.path == "/api/group_documents" or "/documents" in entry.path and entry.path.startswith("/api/")]
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    ui.page.get_by_role("button", name="Accept", exact=True).click()
    expect(text).to_have_count(0)
    assert ui.accepts == [{"version": 1, "text_sha256": "sha-1"}]
    assert [entry for entry in ui.requests if "/documents" in entry.path and entry.path.startswith("/api/")]


def test_a_text_that_changed_is_shown_before_it_is_accepted(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.arrange("User")
    ui.refusals.append((
        409, {"error": "The agreement changed while you were reading it. Read the new one.",
              "error_code": "workspace_agreement_changed"},
        agreement_answer("User", text="The new words.", version=2),
    ))
    ui.open("/groups/group-a")
    ui.page.get_by_role("button", name="Accept", exact=True).click()
    expect(ui.page.get_by_role("region", name="Workspace agreement")).to_contain_text("The new words.")
    expect(ui.page.get_by_text("Read the new one.")).to_be_visible()
    ui.page.get_by_role("button", name="Accept", exact=True).click()
    ui.page.get_by_role("button", name="Read the workspace agreement").click()
    expect(ui.page.get_by_role("dialog", name="Workspace agreement")).to_contain_text("Version 2")
    assert [body["version"] for body in ui.accepts] == [1, 2]


def test_members_and_settings_stay_available(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.open("/groups/group-a/members")
    expect(ui.page.get_by_role("heading", name="Members").first).to_be_visible()
    expect(ui.page.get_by_role("button", name="Accept", exact=True)).to_have_count(0)


def test_the_owner_sends_only_what_changed(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.open("/groups/group-a/settings")
    editor = ui.page.get_by_test_id("workspace-agreement-editor")
    save = editor.get_by_role("button", name="Save agreement")
    expect(save).to_be_disabled()
    expect(editor.get_by_label("Uploading a document")).to_be_disabled()
    editor.get_by_label("Agreement", exact=True).fill("New words.")
    save.click()
    expect(editor).to_contain_text("Current version: 2.")
    editor.get_by_label("Opening the workspace").uncheck()
    editor.get_by_label("Uploading a document").uncheck()
    save.click()
    expect(save).to_be_disabled()
    assert ui.saves == [{"revision": "rev-1", "text": "New words."}, {"revision": "rev-2", "ask_on": ["chat"]}]


def test_another_change_is_loaded_and_the_text_is_kept(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.refusals.append((
        409, {"error": "Changed.", "error_code": "group_settings_changed"}, agreement_answer(text="Theirs.", version=5),
    ))
    ui.open("/groups/group-a/settings")
    editor = ui.page.get_by_test_id("workspace-agreement-editor")
    editor.get_by_label("Agreement", exact=True).fill("Mine.")
    editor.get_by_role("button", name="Save agreement").click()
    expect(editor.get_by_role("alert")).to_contain_text("your text is kept")
    expect(editor.get_by_label("Agreement", exact=True)).to_have_value("Mine.")
    expect(editor).to_contain_text("Current version: 5.")
    editor.get_by_role("button", name="Save agreement").click()
    expect(editor).to_contain_text("Current version: 6.")
    assert ui.saves[-1] == {"revision": "rev-5", "text": "Mine."}
