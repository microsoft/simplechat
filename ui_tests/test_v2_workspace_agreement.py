# test_v2_workspace_agreement.py
"""
Browser test for a group's workspace agreement.
Version: 1.0.440
Implemented in: 1.0.440

This test ensures that a member sees the agreement in place of the group's content and accepts
exactly the version shown; that a text changed meanwhile is read again before it can be accepted; that
an agreement asked only before chatting can be accepted; that Members and Settings stay available; and that
the Owner sees what a save changes and whom it stops before saving.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.workspace_agreement import agreement_answer, agreement_ui  # noqa: F401


def accept(ui):
    ui.page.get_by_label("I have read this agreement").check()
    ui.page.get_by_role("button", name="Accept", exact=True).click()


def open_editor(ui):
    ui.open("/groups/group-a/settings")
    card = ui.page.get_by_test_id("workspace-agreement-editor")
    card.get_by_role("button", name="Change", exact=True).click()
    return card, ui.page.get_by_role("dialog")


@pytest.mark.parametrize("theme,width,height", [("light", 1280, 900), ("dark", 390, 844)])
def test_the_content_opens_after_the_member_accepts(agreement_ui, theme, width, height):  # noqa: F811
    ui = agreement_ui
    ui.arrange("User")
    ui.open("/groups/group-a/documents", theme=theme, width=width, height=height)
    text = ui.page.get_by_role("region", name="Workspace agreement")
    expect(text).to_contain_text("Use it only for this case.")
    assert not [entry for entry in ui.requests if entry.path == "/api/group_documents" or "/documents" in entry.path and entry.path.startswith("/api/")]
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    # Nothing is ticked for the person.
    expect(ui.page.get_by_label("I have read this agreement")).not_to_be_checked()
    expect(ui.page.get_by_role("button", name="Accept", exact=True)).to_be_disabled()
    accept(ui)
    expect(text).to_have_count(0)
    assert ui.accepts == [{"version": 1, "text_sha256": "sha-1"}]
    ui.page.wait_for_load_state("networkidle")
    assert [entry.path for entry in ui.requests if "documents" in entry.path and entry.path.startswith("/api/")], [entry.path for entry in ui.requests]


def test_a_text_that_changed_is_shown_and_read_again(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.arrange("User")
    ui.refusals.append((
        409, {"error": "The agreement changed while you were reading it. Read the new one.",
              "error_code": "workspace_agreement_changed"},
        agreement_answer("User", text="The new words.", version=2),
    ))
    ui.open("/groups/group-a")
    accept(ui)
    expect(ui.page.get_by_role("region", name="Workspace agreement")).to_contain_text("The new words.")
    expect(ui.page.get_by_text("Read the new one.")).to_be_visible()
    expect(ui.page.get_by_label("I have read this agreement")).not_to_be_checked()
    accept(ui)
    ui.page.get_by_role("button", name="Read the workspace agreement").click()
    expect(ui.page.get_by_role("dialog", name="Workspace agreement")).to_contain_text("Version 2")
    assert [body["version"] for body in ui.accepts] == [1, 2]


def test_an_agreement_asked_only_before_chatting_can_be_accepted(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.arrange("User")
    ui.answer["agreement"]["ask_on"] = ["chat"]
    ui.groups["group-a"]["agreement"]["needed"] = False
    ui.open("/groups/group-a")
    expect(ui.page.get_by_text("before you chat with its documents")).to_be_visible()
    ui.page.get_by_role("button", name="Read and accept the agreement").click()
    accept(ui)
    expect(ui.page.get_by_role("button", name="Read the workspace agreement")).to_be_visible()
    assert ui.accepts == [{"version": 1, "text_sha256": "sha-1"}]


def test_members_and_settings_stay_available(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.open("/groups/group-a/members")
    expect(ui.page.get_by_role("heading", name="Members").first).to_be_visible()
    expect(ui.page.get_by_role("button", name="Accept", exact=True)).to_have_count(0)


def test_the_owner_checks_the_change_before_it_is_saved(agreement_ui):  # noqa: F811
    ui = agreement_ui
    card, dialog = open_editor(ui)
    check = dialog.get_by_role("button", name="Review changes")
    expect(check).to_be_disabled()
    dialog.get_by_role("textbox", name="Agreement").fill("Use it **only** for this case.\nNew words.")
    check.click()
    expect(dialog.get_by_role("list", name="Changed lines").get_by_role("listitem")).to_have_text(["+ Added: New words."])
    expect(dialog.get_by_role("note")).to_contain_text("Everyone will need to accept the agreement again.")
    expect(dialog.get_by_role("note")).to_contain_text("scheduled workflows and File Sync on this group pause until each person accepts")
    assert ui.saves == []
    dialog.get_by_role("button", name="Save and ask everyone again").click()
    expect(dialog).to_have_count(0)
    expect(card).to_contain_text("Version 2")

    # Asking at fewer times asks nobody again, and only that is sent.
    card.get_by_role("button", name="Change", exact=True).click()
    expect(dialog.get_by_label("Uploading a document")).to_be_disabled()
    dialog.get_by_label("Opening the workspace").uncheck()
    dialog.get_by_label("Uploading a document").uncheck()
    check.click()
    expect(dialog).to_contain_text("Members won't need to accept it again.")
    dialog.get_by_role("button", name="Save", exact=True).click()
    expect(dialog).to_have_count(0)
    assert ui.saves == [
        {"revision": "rev-1", "text": "Use it **only** for this case.\nNew words."}, {"revision": "rev-2", "ask_on": ["chat"]},
    ]


def test_closing_the_dialog_keeps_the_text(agreement_ui):  # noqa: F811
    ui = agreement_ui
    card, dialog = open_editor(ui)
    dialog.get_by_role("textbox", name="Agreement").fill("Half written.")
    ui.page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(card.get_by_role("status")).to_contain_text("aren\u2019t saved")
    card.get_by_role("button", name="Continue editing").click()
    expect(dialog.get_by_role("textbox", name="Agreement")).to_have_value("Half written.")
    dialog.get_by_role("button", name="Discard").click()
    expect(card.get_by_role("status")).to_have_count(0)
    assert ui.saves == []


def test_another_change_is_loaded_and_the_text_is_kept(agreement_ui):  # noqa: F811
    ui = agreement_ui
    ui.refusals.append((
        409, {"error": "Changed.", "error_code": "group_settings_changed"}, agreement_answer(text="Theirs.", version=5),
    ))
    card, dialog = open_editor(ui)
    dialog.get_by_role("textbox", name="Agreement").fill("Mine.")
    dialog.get_by_role("button", name="Review changes").click()
    dialog.get_by_role("button", name="Save and ask everyone again").click()
    expect(dialog.get_by_role("alert")).to_contain_text("kept your changes")
    expect(dialog.get_by_role("list", name="Changed lines")).to_contain_text("Theirs.")
    dialog.get_by_role("button", name="Save and ask everyone again").click()
    expect(card).to_contain_text("Version 6")
    assert ui.saves[-1] == {"revision": "rev-5", "text": "Mine."}


def test_a_legal_workspace_offers_the_new_standard_text_and_fixes_the_platforms_sentence(agreement_ui):  # noqa: F811
    ui = agreement_ui
    sentence = "The Owner and Admins of this workspace can read conversations that use it."
    ui.answer.update(required=True)
    ui.answer["editor"].update(added=[sentence], default={"text": "The new standard text.", "changed": True})
    ui.open("/groups/group-a/settings")
    card = ui.page.get_by_test_id("workspace-agreement-editor")
    expect(card.get_by_role("note")).to_contain_text("You can keep your text or use the new one.")
    card.get_by_role("button", name="See the new standard text").click()
    expect(card.get_by_text("The new standard text.")).to_be_visible()
    card.get_by_role("button", name="Change the text").click()
    dialog = ui.page.get_by_role("dialog")
    expect(dialog.get_by_text(sentence)).to_be_visible()
    expect(dialog.get_by_role("textbox", name="Agreement")).not_to_have_value(sentence)
    expect(dialog.get_by_role("checkbox")).to_have_count(0)
    dialog.get_by_role("button", name="Cancel").click()
    card.get_by_role("button", name="Use it").click()
    dialog.get_by_role("button", name="Save and ask everyone again").click()
    expect(dialog).to_have_count(0)
    assert ui.saves == [{"revision": "rev-1", "text": "The new standard text."}]
