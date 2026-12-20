# test_v2_workflow_ask_ai_proposal.py
"""
Real-component browser test for Ask AI on a workflow proposal's draft (Phase 3c).
Version: 0.261.317
The Workflows workbench and the routed editor page replace the list rows and the editor dialog: 0.261.271
Implemented in: 0.261.213
Shared schedule policy and save-error coverage implemented in: 0.261.317
Refs: microsoft/simplechat#1548
Updated for the current Ask AI threads, keyed by scope (workflow:personal:...): 1.0.309

Phase 4's proposal card opens the workflow editor on the proposal's draft through Edit. Ask AI
works there too: the draft has no saved workflow behind it, so a turn sends `base: null` and a
draft without an `id`, and a Save with an AI change in it opens Review before saving first, then
accepts the proposal through the card and never through the workflow save route.

The editor holds its assist thread while it is open, and the thread lives outside the chat's
conversations, so an Ask AI turn opened from a chat must not sweep that chat's idle image or plan
transcripts. Closing the editor lets its thread go, and the chat prunes as it always did.

Reuses the proposal card harness (the production MessageList, WorkflowProposalCards and
WorkflowEditorDialog in Chromium with the production CSS). `POST /api/user/workflows/assist` is
answered in the page by 3b's real pipeline with a scripted model (`fixtures/workflow_ask_ai.py`),
so no live model or Azure service is contacted.

Build CSS with the existing V2 build, keeping outputs in UI test artifacts:
npm --prefix .\\application\\v2_ui run build -- --outDir ..\\..\\ui_tests\\artifacts\\orchestration-plan-editor
Run with PLAYWRIGHT_SERVICE_URL='' and PYTHONPATH including application/single_app,
functional_tests and ui_tests/fixtures.
"""

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

# The shared fixtures import pure application helpers after setting their paths. pytest looks up
# card_ui's own fixtures by name in this module, so each comes from the module that defines it.
from ui_tests.fixtures.playwright_connection import connect_options  # noqa: E402,F401
from ui_tests.fixtures.workflow_ask_ai import ASSIST_ROUTE, AssistStub  # noqa: E402
from ui_tests.test_v2_orchestration_plan_editor import editor_assets, editor_browser  # noqa: E402,F401
from ui_tests.test_v2_orchestration_workflow_proposal_card import (  # noqa: E402,F401
    CONVERSATION,
    HOSTILE_INSTRUCTIONS,
    NAME,
    card,
    card_ui,
    editor_options,
    mount,
    open_editor,
)
from ui_tests.test_v2_workflow_change_tracking import (  # noqa: E402
    RUN_AS_NOTE,
    author,
    changed,
    changes_toggle,
    open_panel,
    side_panel,
)


pytestmark = pytest.mark.ui
DESCRIBED = "Reviews the week's email and flags anything urgent."
# An image editor's transcript on the proposal's answer, and a diagram thread in another chat.
IMAGE_THREAD = f"image:{CONVERSATION}:answer-1"
OTHER_CONVERSATION = "other-conversation"
OTHER_THREAD = f"block:{OTHER_CONVERSATION}:mermaid:other-answer:0"


@pytest.fixture
def ask_card_ui(card_ui):
    page, api = card_ui

    def record_error(url, status):
        api.expected_errors.add((urlsplit(url).path, status))

    # A proposal draft has no saved workflow to read, and these tests send no # references.
    stub = AssistStub(
        user_id="proposal-tester", record_error=record_error,
        options=lambda: editor_options(api.minimum_interval_seconds), read_base=None, resolve=None,
    )
    # Registered after the harness's catch-all route, so it answers the assist route first.
    page.route(ASSIST_ROUTE, stub.handle)
    try:
        yield page, api, stub
        stub.assert_clean()
    finally:
        stub.release()


def enable_ask_ai(page):
    """The bootstrap's per-user flag, as the server sends it when Ask AI is available to this user."""
    page.evaluate("""() => {
        const store = window.OrchHarness.stores.bootstrap.useBootstrapStore;
        const data = store.getState().data;
        store.setState({ data: { ...data, features: { ...data.features, enable_workflow_ai_assistant: true } } });
    }""")


def description_field(dialog):
    return dialog.locator("section[aria-label='Workflow basics']").get_by_label("Description", exact=True)


def thread_keys(page):
    return page.evaluate(
        "() => Object.keys(window.OrchHarness.stores.assistThread.useAssistThreadStore.getState().threads).sort()"
    )


def touch_thread(page, key, conversation, text):
    """Record a completed exchange the way an image or diagram editor does, which prunes the store around it."""
    page.evaluate("""(spec) => {
        const store = window.OrchHarness.stores.assistThread.useAssistThreadStore;
        store.getState().updateThread(spec.key, spec.conversation, (record) => ({
            ...record,
            exchanges: [...record.exchanges, {
                id: `${spec.key}:turn`, text: spec.text, status: 'done', startedAt: Date.now(), reply: 'Done.',
                draft: { text: spec.text, contextItems: [], attachedPrompt: null, promptValues: {}, uploads: [] },
            }],
        }));
    }""", {"key": key, "conversation": conversation, "text": text})


def test_a_proposal_draft_sends_no_base_and_saves_through_review(ask_card_ui):
    page, api, stub = ask_card_ui
    stub.queue(stub.changed({"op": "set_description", "description": DESCRIBED}, text="Updated the description."))
    mount(page, api)
    enable_ask_ai(page)
    dialog, _ = open_editor(page, card(page))

    toggle = dialog.get_by_role("button", name="Ask AI", exact=True)
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    panel = side_panel(dialog)
    expect(panel.get_by_role("tab", name="Ask AI", exact=True)).to_have_attribute("aria-selected", "true")
    box = panel.get_by_role("textbox", name="Message Ask AI", exact=True)
    expect(box).to_be_focused()
    box.fill("Say that it flags anything urgent.")
    box.press("Enter")
    body = stub.wait_for_requests(page, 1)

    # A proposal draft is a new draft: no base, and no id in the draft.
    assert body["base"] is None
    assert "id" not in body["draft"]
    assert body["draft"]["name"] == NAME
    assert body["draft"]["tasks"][0]["instructions"] == HOSTILE_INSTRUCTIONS
    assert (body["conversation"], body["focus"], body["references"]) == ([], None, [])

    found = panel.locator(f"[data-workflow-assist-card='{body['submission_id']}']")
    expect(found).to_have_attribute("data-state", "applied")
    expect(found.locator("[data-workflow-assist-reply]")).to_have_text("Updated the description.")
    expect(description_field(dialog)).to_have_value(DESCRIBED)
    expect(author(changed(dialog, "description"))).to_have_text("AI assist")
    expect(changes_toggle(dialog)).to_have_accessible_name("Changes (1 unsaved)")

    # The first Save reviews the AI change; only Confirm and save accepts the proposal.
    dialog.get_by_role("button", name="Save workflow", exact=True).click()
    expect(panel.get_by_role("tab", name="Changes", exact=True)).to_have_attribute("aria-selected", "true")
    review = panel.get_by_role("region", name="Review before saving", exact=True)
    expect(review.get_by_role("heading", name="Review before saving", exact=True)).to_be_focused()
    expect(review.locator("li").filter(has_text=RUN_AS_NOTE)).to_have_count(0)
    assert not api.writes(), "Save accepted the proposal before Confirm and save."
    review.get_by_role("button", name="Confirm and save", exact=True).click()
    expect(dialog).to_have_count(0)

    bodies = [call["body"] for call in api.writes()]
    assert len(bodies) == 1, bodies
    assert set(bodies[0]) == {"conversation_id", "workflow"}, sorted(bodies[0])
    assert bodies[0]["conversation_id"] == CONVERSATION
    workflow = bodies[0]["workflow"]
    assert workflow["description"] == DESCRIBED
    assert "id" not in workflow
    assert not [call for call in api.requests if call["path"].startswith("/api/user/workflows")
                and call["method"] == "POST"], "The editor saved a workflow directly."
    expect(card(page).get_by_role("status")).to_have_text("Created, paused")


@pytest.mark.parametrize("minimum", [1, 60])
def test_ask_ai_preserves_every_minute_through_review_and_proposal_save(ask_card_ui, minimum):
    page, api, stub = ask_card_ui
    api.minimum_interval_seconds = minimum
    api.draft["schedule"] = {"unit": "hours", "value": 1}
    api.draft["trigger_type"] = "interval"
    stub.queue(stub.changed(
        {"op": "set_schedule_interval", "unit": "minutes", "value": 1},
        text="The workflow now runs every minute.",
    ))
    mount(page, api)
    enable_ask_ai(page)
    dialog, _ = open_editor(page, card(page))
    dialog.get_by_role("button", name="Ask AI", exact=True).click()
    panel = side_panel(dialog)
    box = panel.get_by_role("textbox", name="Message Ask AI", exact=True)
    box.fill("Run every minute.")
    box.press("Enter")
    stub.wait_for_requests(page, 1)
    expect(panel.locator("[data-workflow-assist-card]")).to_have_attribute("data-state", "applied")
    dialog.get_by_role("button", name="Save workflow", exact=True).click()
    review = panel.get_by_role("region", name="Review before saving", exact=True)
    expect(review).to_be_visible()
    assert not api.writes()
    review.get_by_role("button", name="Confirm and save", exact=True).click()
    expect(dialog).to_have_count(0)
    writes = api.writes()
    assert len(writes) == 1
    assert writes[0]["body"]["workflow"]["schedule"] == {"unit": "minutes", "value": 1}
    expect(card(page).get_by_role("status")).to_have_text("Created, paused")


@pytest.mark.parametrize("width", [1440, 390])
def test_repeated_save_errors_reveal_and_focus_message_without_losing_ai_edits(ask_card_ui, width):
    page, api, stub = ask_card_ui
    page.set_viewport_size({"width": width, "height": 900})
    api.minimum_interval_seconds = 1
    api.draft["schedule"] = {"unit": "hours", "value": 1}
    api.draft["trigger_type"] = "interval"
    message = "This schedule runs more often than the administrator allows. Choose an interval of at least 2 minutes."
    api.accept_errors.extend([(400, message, "invalid_workflow_settings")] * 2)
    stub.queue(stub.changed({"op": "set_schedule_interval", "unit": "minutes", "value": 1}))
    mount(page, api)
    enable_ask_ai(page)
    dialog, name = open_editor(page, card(page))
    dialog.get_by_role("button", name="Ask AI", exact=True).click()
    panel = side_panel(dialog)
    box = panel.get_by_role("textbox", name="Message Ask AI", exact=True)
    box.fill("Run every minute.")
    box.press("Enter")
    stub.wait_for_requests(page, 1)
    expect(panel.locator("[data-workflow-assist-card]")).to_have_attribute("data-state", "applied")
    dialog.get_by_role("button", name="Save workflow", exact=True).click()
    review = panel.get_by_role("region", name="Review before saving", exact=True)
    review.get_by_role("button", name="Confirm and save", exact=True).click()
    error = dialog.get_by_role("alert").filter(has_text=message)
    expect(error).to_be_focused()
    expect(error).to_be_in_viewport(ratio=1)
    expect(name).to_have_value(NAME)
    assert api.writes()[0]["body"]["workflow"]["schedule"] == {"unit": "minutes", "value": 1}

    dialog.get_by_role("button", name="Ask AI", exact=True).click()
    box = panel.get_by_role("textbox", name="Message Ask AI", exact=True)
    expect(box).to_be_focused()
    dialog.get_by_role("button", name="Save workflow", exact=True).click()
    review.get_by_role("button", name="Confirm and save", exact=True).click()
    expect(error).to_be_focused()
    expect(error).to_be_in_viewport(ratio=1)
    assert len(api.writes()) == 2
    dialog.get_by_role("button", name="Save workflow", exact=True).click()
    review.get_by_role("button", name="Confirm and save", exact=True).click()
    expect(dialog).to_have_count(0)
    assert api.writes()[-1]["body"]["workflow"]["schedule"] == {"unit": "minutes", "value": 1}


@pytest.mark.parametrize("width", [1440, 390])
def test_below_minimum_is_explained_on_save_and_repeated_validation_reveals_it(card_ui, width):
    page, api = card_ui
    page.set_viewport_size({"width": width, "height": 900})
    api.minimum_interval_seconds = 61
    api.draft["trigger_type"] = "interval"
    api.draft["schedule"] = {"unit": "minutes", "value": 1}
    mount(page, api)
    dialog, name = open_editor(page, card(page))
    message = "This schedule runs more often than the administrator allows. Choose an interval of at least 61 seconds."
    error = dialog.get_by_role("alert").filter(has_text=message)
    expect(error).to_have_count(0)
    for _ in range(2):
        dialog.get_by_role("heading", name="Alerts", exact=True).scroll_into_view_if_needed()
        dialog.get_by_role("button", name="Save workflow", exact=True).click()
        expect(error).to_be_focused()
        expect(error).to_be_in_viewport(ratio=1)
        expect(name).to_have_value(NAME)
    assert not api.writes()


def test_ask_ai_is_hidden_in_a_proposal_draft_when_the_assistant_is_off(ask_card_ui):
    page, api, stub = ask_card_ui
    mount(page, api)
    dialog, _ = open_editor(page, card(page))

    # An empty task would offer Draft with AI if Ask AI were available.
    instructions = dialog.get_by_label("Instructions", exact=True).first
    instructions.fill("")
    expect(instructions).to_have_value("")
    panel = open_panel(dialog)
    expect(panel.get_by_role("tab")).to_have_count(1)
    expect(panel.locator("[data-workflow-ask-ai]")).to_have_count(0)
    expect(dialog.get_by_role("button", name="Ask AI", exact=True)).to_have_count(0)
    expect(dialog.locator("[data-workflow-ask-ai-task]")).to_have_count(0)
    expect(dialog.locator("[data-workflow-draft-ai]")).to_have_count(0)
    expect(dialog.get_by_role("button", name=re.compile(r"^(Ask AI|Draft with AI)"))).to_have_count(0)
    assert not stub.bodies


def test_the_editor_leaves_the_chats_idle_assist_threads_alone(ask_card_ui):
    page, api, stub = ask_card_ui
    stub.queue(stub.changed({"op": "set_description", "description": DESCRIBED}, text="Updated the description."))
    mount(page, api)
    enable_ask_ai(page)
    # Idle, so a touch in any other conversation would sweep it.
    touch_thread(page, IMAGE_THREAD, CONVERSATION, "Make it brighter.")
    assert thread_keys(page) == [IMAGE_THREAD]

    dialog, _ = open_editor(page, card(page))
    dialog.get_by_role("button", name="Ask AI", exact=True).click()
    panel = side_panel(dialog)
    box = panel.get_by_role("textbox", name="Message Ask AI", exact=True)
    box.fill("Say that it flags anything urgent.")
    box.press("Enter")
    body = stub.wait_for_requests(page, 1)
    found = panel.locator(f"[data-workflow-assist-card='{body['submission_id']}']")
    expect(found).to_have_attribute("data-state", "applied")

    # The editor's thread is in its own conversation, and recording the turn swept nothing.
    keys = thread_keys(page)
    # A new personal draft's thread is keyed by its scope, then the draft's own key.
    workflow_keys = [key for key in keys if key.startswith("workflow:personal:workflow:new:")]
    assert len(workflow_keys) == 1 and IMAGE_THREAD in keys, keys

    dialog.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("dialog", name="Discard unsaved workflow changes?").get_by_role(
        "button", name="Discard changes", exact=True).click()
    expect(dialog).to_have_count(0)
    # Closing the editor sweeps nothing either.
    assert thread_keys(page) == sorted([IMAGE_THREAD, workflow_keys[0]])

    # Once the editor has let its thread go, the chat prunes as before: a touch in another
    # conversation sweeps both idle threads.
    touch_thread(page, OTHER_THREAD, OTHER_CONVERSATION, "Add a legend.")
    assert thread_keys(page) == [OTHER_THREAD]
