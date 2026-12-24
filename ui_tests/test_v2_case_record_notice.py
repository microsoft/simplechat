# test_v2_case_record_notice.py
"""
Browser test for the notices about a legal workspace's case record.
Version: 1.0.461
Implemented in: 1.0.425

This test ensures that chat says a legal workspace keeps the conversation as soon as the workspace is
chosen and before anything is sent, that the line can't be dismissed and goes when the workspace is no
longer a source, that a workspace without a record shows none, that the delete question says the copy
stays, and that the workspace page describes the record only when there is one. It uses the built local
bundle with intercepted APIs.
"""

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.group_settings import GroupSettingsFixture
from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401

pytestmark = [pytest.mark.ui, pytest.mark.usefixtures("documents_ready_bootstrap")]

SCREENSHOTS = Path(__file__).resolve().parents[1] / "artifacts" / "case_record"
NAME = "Research group"


class CaseRecordFixture(GroupSettingsFixture):
    """A legal workspace, with or without a case record."""

    def __init__(self, page, keeps_record=True):
        self.keeps_record = keeps_record
        super().__init__(page)
        self.groups["group-a"]["workspace"].update({
            "workspace_type": "legal", "legal_since": "2026-12-20T09:00:00+00:00", "keeps_case_record": keeps_record,
        })

    def _bootstrap(self):
        payload = super()._bootstrap()
        for group in payload["scope"]["groups"]:
            if group["id"] == "group-a" and self.keeps_record:
                group["keeps_case_record"] = True
        return payload

    def _route(self, route):
        url = urlsplit(route.request.url)
        if url.path != "/api/v2/document-sources":
            super()._route(route)
            return
        scope = {"kind": "group", "id": "group-a", "name": NAME, "key": "group:group-a", "document_count": 3,
                 "match_reason": None}
        browsed = scope if parse_qs(url.query).get("workspace") == [scope["key"]] else None
        route.fulfill(json={
            "workspaces": [scope], "eligible_workspace_count": 1, "matching_workspace_count": 1,
            "workspace_next": None, "documents": [], "tags": [], "source_total": 3, "source_next": None,
            "complete": True, "browsed_workspace": browsed,
        })


def choose_workspace(page):
    page.get_by_role("button", name="Documents").first.click()
    picker = page.get_by_role("region", name="Document sources")
    picker.get_by_role("button", name=re.compile("Select whole workspace")).click()
    picker.get_by_role("button", name="Done").click()
    expect(picker).to_have_count(0)


@pytest.mark.parametrize("theme, width, height", [("light", 1440, 900), ("dark", 390, 844)])
def test_chat_says_the_workspace_keeps_the_conversation_before_it_is_sent(page, theme, width, height):
    ui = CaseRecordFixture(page)
    ui.open("/chat", theme=theme, width=width, height=height)
    line = page.get_by_role("note", name="Case record")
    expect(page.get_by_role("textbox", name=re.compile("message", re.I)).first).to_be_visible()
    expect(line).to_have_count(0)
    if width < 768:
        page.get_by_role("button", name="Tools").first.click()
    choose_workspace(page)
    expect(line).to_contain_text(f"This conversation is kept as part of {NAME}\u2019s record.")
    expect(line.get_by_role("button")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    SCREENSHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOTS / f"chat-{theme}-{width}.png"))

    page.get_by_role("button", name=re.compile(f"^Remove .*{NAME}")).first.click()
    expect(line).to_have_count(0)


def test_a_workspace_without_a_record_shows_no_line(page):
    CaseRecordFixture(page, keeps_record=False).open("/chat")
    choose_workspace(page)
    expect(page.get_by_role("note", name="Case record")).to_have_count(0)


@pytest.mark.parametrize("keeps_record", [True, False])
def test_the_delete_question_and_the_workspace_page_say_only_what_is_true(page, keeps_record):
    ui = CaseRecordFixture(page, keeps_record=keeps_record)
    ui.open("/chat")
    page.get_by_role("button", name="Actions for Existing conversation").click()
    page.get_by_role("menuitem", name=re.compile("^Delete")).or_(
        page.get_by_role("button", name=re.compile("^Delete"))).first.click()
    question = page.get_by_role("dialog", name="Delete conversation")
    expect(question).to_contain_text("cannot be recovered")
    expect(question.get_by_text("its copy stays")).to_have_count(1 if keeps_record else 0)

    ui.open("/groups/group-a")
    page.get_by_role("button", name="What this means").click()
    notice = page.get_by_text("This is a legal workspace, so it is always on legal hold.")
    expect(notice).to_contain_text("Your conversations are as private as they are in any other group.")
    rule = "keeps a copy of the conversations" if keeps_record else "can\u2019t be deleted for now. Your conversations are"
    expect(notice).to_contain_text(rule)
