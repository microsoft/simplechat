# test_v2_orchestration_completed_results.py
"""
Browser coverage for the finished steps listed under a reply with no answer.
Version: 1.0.255
Implemented in: 1.0.255

The production message list renders the saved reply of a turn that ended with no answer. Each
finished step is a closed card; opening one reads its text, and a closed card reads nothing.
"""

import copy
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

import test_v2_orchestration_recovery as recovery_tests


CONVERSATION = recovery_tests.CONVERSATION
mount_recovery = recovery_tests.mount_recovery
connect_options = recovery_tests.connect_options
editor_assets = recovery_tests.editor_assets
editor_browser = recovery_tests.editor_browser
pytestmark = pytest.mark.ui
LISTED = [
    {"step_id": "review-a", "title": "Review the sources", "label": "agent reply", "form": "reply",
     "capability_id": "agent_invoke", "state": "shown", "partial": False},
    {"step_id": "analysis", "title": "Compare the reports", "label": "document analysis report", "form": "text",
     "capability_id": "document_analysis", "state": "shown", "partial": True},
    {"step_id": "review-b", "title": "Review the risks", "label": "agent reply", "form": "reply",
     "capability_id": "agent_invoke", "state": "withheld", "partial": False},
    {"step_id": "review-c", "title": "Review the costs", "label": "agent reply", "form": "reply",
     "capability_id": "agent_invoke", "state": "not_readable", "partial": False},
]


class ResultsApi(recovery_tests.RecoveryApi):
    """The recovery double plus the route that opens one listed result."""

    def __init__(self, assets):
        super().__init__(assets)
        self.results = {
            "review-a": {"state": "shown", "text": "## Source findings\n\nTwo of three sources agree.",
                         "truncated": False},
            "analysis": {"state": "shown", "text": "The reports differ on cost.", "truncated": True},
        }
        self.failures = {}

    def handle(self, route):
        path = urlsplit(route.request.url).path
        if "/results/" not in path:
            super().handle(route)
            return
        step_id = path.rsplit("/", 1)[-1]
        self.requests.append({"path": path, "method": "GET", "body": None, "url": route.request.url})
        if self.failures.pop(step_id, None):
            route.fulfill(status=503, json={"error": "This result could not be read. Try again."})
            return
        route.fulfill(json={"run_id": self.plan["run_id"], "step_id": step_id, **self.results[step_id]})


@pytest.fixture
def results_ui(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    api = ResultsApi(editor_assets)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    api.finish(api.plan["run_id"])
    api.messages[-1]["metadata"]["orchestration"]["completed_results"] = copy.deepcopy(LISTED)
    try:
        yield page, api
    finally:
        context.close()
        assert not api.errors, api.errors


def cards(page):
    return page.get_by_label("Results of the steps that finished")


def test_each_finished_step_is_a_closed_card_read_when_opened(results_ui):
    page, api = results_ui
    mount_recovery(page, api, saved=True)
    expect(cards(page).locator("details")).to_have_count(2)
    expect(cards(page)).not_to_contain_text("Review the risks")
    expect(cards(page)).not_to_contain_text("Review the costs")
    expect(cards(page).get_by_text("document analysis report, incomplete", exact=True)).to_be_visible()
    assert not api.calls("/results/review-a")

    first = cards(page).locator("details").nth(0)
    first.locator("summary").click()
    expect(first.get_by_role("heading", name="Source findings")).to_be_visible()
    expect(first.get_by_text("Two of three sources agree.", exact=True)).to_be_visible()
    assert f"conversation_id={CONVERSATION}" in api.calls("/results/review-a")[0]["url"]
    expect(first.get_by_text("Only the first part", exact=False)).to_have_count(0)
    read = len(api.calls("/results/review-a"))
    first.locator("summary").click()
    first.locator("summary").click()
    expect(first.get_by_text("Two of three sources agree.", exact=True)).to_be_visible()
    assert len(api.calls("/results/review-a")) == read

    second = cards(page).locator("details").nth(1)
    second.locator("summary").click()
    expect(second.get_by_text("Only the first part of this long result is shown.", exact=True)).to_be_visible()


def test_a_result_that_fails_to_open_can_be_tried_again(results_ui):
    page, api = results_ui
    api.failures["review-a"] = True
    mount_recovery(page, api, saved=True)
    first = cards(page).locator("details").nth(0)
    first.locator("summary").click()
    expect(first.get_by_role("alert")).to_be_visible()
    first.get_by_role("button", name="Open Review the sources again").click()
    expect(first.get_by_text("Two of three sources agree.", exact=True)).to_be_visible()
    expect(first.get_by_role("alert")).to_have_count(0)


def test_a_result_withheld_when_opened_shows_the_notice_and_no_text(results_ui):
    page, api = results_ui
    api.results["review-a"] = {"state": "withheld", "text": "", "truncated": False, "notice": "Withheld by content rules."}
    mount_recovery(page, api, saved=True)
    first = cards(page).locator("details").nth(0)
    first.locator("summary").click()
    expect(first.get_by_text("Withheld by content rules.", exact=True)).to_be_visible()


@pytest.mark.parametrize("change", ["nothing listed", "masked", "not personal"])
def test_no_cards_where_there_is_nothing_to_open(results_ui, change):
    page, api = results_ui
    message = api.messages[-1]
    if change == "nothing listed":
        message["metadata"]["orchestration"].pop("completed_results")
    elif change == "masked":
        message["metadata"]["masked_ranges"] = [{"id": "mask-1", "start": 0, "end": 5}]
    mount_recovery(page, api, saved=True)
    expect(page.get_by_text("Compare quarterly reports.", exact=True)).to_be_visible()
    if change == "not personal":
        expect(cards(page)).to_have_count(1)
        page.evaluate("() => window.OrchHarness.stores.chat.useChatStore.setState({ activeConversationKind: 'group' })")
    expect(cards(page)).to_have_count(0)
    assert not [request for request in api.requests if "/results/" in request["path"]]
