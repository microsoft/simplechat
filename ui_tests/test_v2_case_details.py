# test_v2_case_details.py
"""
Browser test for the Case section of a legal workspace.
Version: 1.0.402
Implemented in: 1.0.402

This test ensures that an editor sends only what they changed; that another person's save is loaded
under their edits; that a member reads the case with nothing to edit; that archived can't be chosen;
that a disposition date says nothing was deleted; and that a standard group has no Case section.
"""

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.case_details import CASE_PATH, case_answer, case_ui  # noqa: F401
from ui_tests.fixtures.group_settings import group_settings_ui  # noqa: F401


def open_case(ui, **options):
    ui.open("/groups/group-a/case", **options)
    section = ui.page.get_by_test_id("case-details")
    expect(section).to_be_visible()
    return section


@pytest.mark.parametrize("theme,width,height", [("light", 1280, 900), ("dark", 390, 844)])
def test_an_editor_sends_only_what_changed(case_ui, theme, width, height):  # noqa: F811
    section = open_case(case_ui, theme=theme, width=width, height=height)
    save = section.get_by_role("button", name="Save case details")
    expect(section.get_by_label("Case number")).to_have_value("C-7")
    expect(save).to_be_disabled()
    section.get_by_label("Case number").fill("C-70")
    section.get_by_label("Claim", exact=True).fill("15.5")
    section.get_by_label("Related cases").select_option("case-3")
    section.get_by_role("button", name="Remove C-8").click()
    section.get_by_label("Status").select_option("closed")
    section.get_by_label("Closed", exact=True).fill("2026-06-01")
    assert section.get_by_label("Status").locator("option").all_text_contents() == ["Open", "Cold", "Closed"]
    save.click()
    expect(save).to_be_disabled()
    assert case_ui.saves == [{
        "revision": "rev-1", "case_number": "C-70", "status": "closed", "closed_on": "2026-06-01",
        "related_cases": ["case-3"], "custom": {"claim": 15.5},
    }]
    assert case_ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_another_persons_save_is_loaded_under_the_edits(case_ui):  # noqa: F811
    fresh = case_answer()
    fresh["revision"] = "rev-9"
    fresh["details"].update(case_title="Renamed by someone", case_number="C-9")
    case_ui.refusals.append((409, {"error": "Changed.", "error_code": "group_settings_changed"}, fresh))
    section = open_case(case_ui)
    section.get_by_label("Case number").fill("C-mine")
    section.get_by_role("button", name="Save case details").click()
    expect(section.get_by_label("Case title")).to_have_value("Renamed by someone")
    expect(section.get_by_label("Case number")).to_have_value("C-mine")
    expect(section.get_by_role("status")).to_contain_text("both changed: Case number")
    section.get_by_role("button", name="Save case details").click()
    expect(section.get_by_role("button", name="Save case details")).to_be_disabled()
    assert case_ui.saves[-1] == {"revision": "rev-9", "case_number": "C-mine"}


def test_a_refused_save_keeps_the_edits(case_ui):  # noqa: F811
    message = "The case can't close before it opened."
    case_ui.refusals.append((400, {"error": message, "error_code": "invalid_request"}, None))
    section = open_case(case_ui)
    section.get_by_label("Case title").fill("Kept")
    section.get_by_role("button", name="Save case details").click()
    expect(section.get_by_role("alert")).to_contain_text(message)
    expect(section.get_by_label("Case title")).to_have_value("Kept")
    section.get_by_role("button", name="Discard").click()
    expect(section.get_by_label("Case title")).to_have_value("Supplier fraud")


def test_a_member_reads_the_case_and_edits_nothing(case_ui):  # noqa: F811
    case_ui.make_legal(role="User")
    case_ui.case = case_answer(can_edit=False)
    case_ui.case["details"]["disposition_date"] = "2026-01-02"
    section = open_case(case_ui)
    for text in ("C-7", "Lee Investigator", "R-1, R-2", "District", "Only the Owner or an Admin"):
        expect(section).to_contain_text(text)
    expect(section.get_by_role("note")).to_contain_text("Nothing has been deleted")
    expect(section.get_by_role("link", name="C-8")).to_have_attribute("href", "/v2/groups/case-2")
    expect(section.get_by_role("textbox")).to_have_count(0)
    expect(section.get_by_role("button")).to_have_count(0)


def test_a_standard_group_has_no_case_section(group_settings_ui):  # noqa: F811
    ui = group_settings_ui
    ui.open("/groups/group-a")
    expect(ui.page.get_by_role("link", name="Members").first).to_be_visible()
    expect(ui.page.get_by_role("link", name="Case", exact=True)).to_have_count(0)
    assert not [entry for entry in ui.requests if entry.path == CASE_PATH]
