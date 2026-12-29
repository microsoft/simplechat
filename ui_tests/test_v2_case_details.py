# test_v2_case_details.py
"""
Browser test for the Case section of a legal workspace.
Version: 1.0.439
Implemented in: 1.0.439

This test ensures that an editor changes one card at a time and sends only
what they changed; that an empty case opens every card; that another person's save is loaded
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


def edit_card(section, title):
    section.get_by_role("button", name=f"Edit {title}", exact=True).click()
    card = section.get_by_role("region", name=title)
    # The page moves the focus here in the next frame. Text typed before that goes to this field.
    expect(card.locator("input, textarea, select").first).to_be_focused()
    return card


@pytest.mark.parametrize("theme,width,height", [("light", 1280, 900), ("dark", 390, 844)])
def test_an_editor_changes_one_card_and_sends_only_what_changed(case_ui, theme, width, height):  # noqa: F811
    section = open_case(case_ui, theme=theme, width=width, height=height)
    expect(section.get_by_role("textbox")).to_have_count(0)
    card = edit_card(section, "About the case")
    number = card.get_by_label("Case number")
    expect(number).to_be_focused()
    expect(number).to_have_value("C-7")
    save = card.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    number.fill("C-70")
    # The other cards wait, so everything Save sends is in the open card.
    expect(section.get_by_role("button", name="Edit Dates and records")).to_be_disabled()
    assert card.get_by_label("Status").locator("option").all_text_contents() == ["Open", "Cold", "Closed"]
    card.get_by_label("Status").select_option("cold")
    save.click()
    expect(section.get_by_role("textbox")).to_have_count(0)
    expect(section.get_by_test_id("case-summary")).to_contain_text("C-70")
    assert case_ui.saves == [{"revision": "rev-1", "case_number": "C-70", "status": "cold"}]
    assert case_ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_related_cases_and_custom_fields_have_their_own_cards(case_ui):  # noqa: F811
    section = open_case(case_ui)
    card = edit_card(section, "References and related cases")
    card.get_by_label("Related cases").select_option("case-3")
    card.get_by_role("button", name="Remove C-8").click()
    card.get_by_role("button", name="Save", exact=True).click()
    expect(section.get_by_role("link", name="Third case")).to_be_visible()
    card = edit_card(section, "More fields")
    card.get_by_label("Claim", exact=True).fill("15.5")
    card.get_by_role("button", name="Save", exact=True).click()
    expect(section.get_by_role("spinbutton")).to_have_count(0)
    assert [{key: value for key, value in saved.items() if key != "revision"} for saved in case_ui.saves] == [
        {"related_cases": ["case-3"]}, {"custom": {"claim": 15.5}},
    ]


def test_a_case_with_nothing_in_it_opens_every_card(case_ui):  # noqa: F811
    case = case_answer()
    case["details"] = {
        **{name: "" for name in ("case_number", "case_title", "lead_investigator", "records_schedule", "classification", "case_type")},
        "status": "open", "opened_on": None, "closed_on": None, "disposition_date": None,
        "related_cases": [], "reference_numbers": [], "custom": {},
    }
    case_ui.case = case
    section = open_case(case_ui)
    save = section.get_by_role("button", name="Save case details")
    expect(save).to_be_disabled()
    section.get_by_label("Case number").fill("C-1")
    section.get_by_label("Records schedule").fill("GRS 1")
    section.get_by_label("Status").select_option("closed")
    section.get_by_label("Closed", exact=True).fill("2026-06-01")
    save.click()
    expect(section.get_by_test_id("case-summary")).to_contain_text("C-1")
    expect(save).to_have_count(0)
    assert case_ui.saves == [{
        "revision": "rev-1", "case_number": "C-1", "records_schedule": "GRS 1", "status": "closed", "closed_on": "2026-06-01",
    }]


def test_another_persons_save_is_loaded_under_the_edits(case_ui):  # noqa: F811
    fresh = case_answer()
    fresh["revision"] = "rev-9"
    fresh["details"].update(case_title="Renamed by someone", case_number="C-9")
    case_ui.refusals.append((409, {"error": "Changed.", "error_code": "group_settings_changed"}, fresh))
    card = edit_card(open_case(case_ui), "About the case")
    card.get_by_label("Case number").fill("C-mine")
    card.get_by_role("button", name="Save", exact=True).click()
    expect(card.get_by_label("Case title")).to_have_value("Renamed by someone")
    expect(card.get_by_label("Case number")).to_have_value("C-mine")
    expect(card.get_by_role("status")).to_contain_text("both changed: Case number")
    card.get_by_role("button", name="Save", exact=True).click()
    expect(card.get_by_role("textbox")).to_have_count(0)
    assert case_ui.saves[-1] == {"revision": "rev-9", "case_number": "C-mine"}


def test_a_refused_save_keeps_the_edits(case_ui):  # noqa: F811
    message = "The case can't close before it opened."
    case_ui.refusals.append((400, {"error": message, "error_code": "invalid_request"}, None))
    card = edit_card(open_case(case_ui), "About the case")
    card.get_by_label("Case title").fill("Kept")
    card.get_by_role("button", name="Save", exact=True).click()
    expect(card.get_by_role("alert")).to_contain_text(message)
    expect(card.get_by_label("Case title")).to_have_value("Kept")
    card.get_by_role("button", name="Cancel").click()
    expect(card.get_by_role("textbox")).to_have_count(0)
    expect(card).to_contain_text("Supplier fraud")
    assert len(case_ui.saves) == 1


def test_a_member_reads_the_case_and_edits_nothing(case_ui):  # noqa: F811
    case_ui.make_legal(role="User")
    case_ui.case = case_answer(can_edit=False)
    case_ui.case["details"]["disposition_date"] = "2026-01-02"
    section = open_case(case_ui)
    for text in ("C-7", "Lee Investigator", "R-1, R-2", "District", "Only the Owner or an Admin"):
        expect(section).to_contain_text(text)
    expect(section.get_by_role("note")).to_contain_text("Review what should happen to its records")
    expect(section.get_by_role("link", name="C-8")).to_have_attribute("href", "/v2/groups/case-2")
    expect(section.get_by_role("textbox")).to_have_count(0)
    expect(section.get_by_role("button")).to_have_count(0)


def test_a_standard_group_has_no_case_section(group_settings_ui):  # noqa: F811
    ui = group_settings_ui
    ui.open("/groups/group-a")
    expect(ui.page.get_by_role("link", name="Members").first).to_be_visible()
    expect(ui.page.get_by_role("link", name="Case", exact=True)).to_have_count(0)
    assert not [entry for entry in ui.requests if entry.path == CASE_PATH]
