# test_v2_orchestration_reasoning_tab.py
"""
UI test for the Reasoning tab of an orchestrated answer.
Version: 1.0.245
Implemented in: 1.0.245

An orchestrated turn records no thoughts, so the tab said no reasoning steps were recorded. It now
reads them from the answer's saved run. This drives the real message list, inspector and plan panel
in a browser; HTTP responses are synthetic.
"""

import json
import re
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.orchestration import harness_build
from ui_tests.fixtures.playwright_connection import connect_options


CONVERSATION = "reasoning-conversation"
RUN = "reasoning-run"
THOUGHTS = f"/api/conversations/{CONVERSATION}/messages/answer/thoughts"
RUN_PATH = f"/api/v2/orchestration/runs/{RUN}"
NOT_FOUND = (404, {"error": "Run not found."})

__all__ = ["connect_options"]


def saved_run():
    return {
        "run_id": RUN, "conversation_id": CONVERSATION, "turn_id": "turn-1", "turn_index": 1,
        "status": "completed", "outcome": "completed", "finalization_status": "saved",
        "message_saved": True, "outputs": [],
        "plan": {
            "plan_id": "plan-1", "run_id": RUN, "turn_id": "turn-1", "conversation_id": CONVERSATION,
            "planner_contract_version": 2, "status": "running",
            "intent": {"summary": "Find the busiest pickup hour", "complexity": "simple"},
            "approval": {"mode": "auto", "timeout_seconds": 0, "state": "approved"},
            "steps": [
                {"step_id": "query", "capability_id": "action_invoke", "role": "gather",
                 "title": "Calculate peak hour", "rationale": "The table holds every trip.", "arguments": {}},
                {"step_id": "answer", "capability_id": "compose", "role": "reason",
                 "title": "Report result", "arguments": {}},
            ],
        },
    }


STEPS = [
    {"step_id": "query", "step_index": 0, "status": "completed", "summary": "Used 2 function calls.",
     "duration_ms": 4210},
    {"step_id": "answer", "step_index": 1, "status": "completed", "summary": "Answer prepared."},
]


def open_reasoning(page, origin, *, thoughts=None, run=None, orchestrated=True):
    """Mount one saved answer and open its Reasoning tab; returns the paths requested."""
    requested = []
    answers = {
        THOUGHTS: (200, thoughts or {"thoughts": [], "enabled": True}),
        RUN_PATH: run or (200, {"run": saved_run()}),
        f"{RUN_PATH}/steps": run or (200, {"run_id": RUN, "steps": STEPS}),
    }

    def respond(route):
        path = urlparse(route.request.url).path
        requested.append(path)
        status, body = answers.get(path, (200, {
            "success": True, "messages": [], "documents": [], "requests": [], "pending_actions": [],
            "actions": [], "runs": [],
        }))
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    page.route("**/api/**", respond)
    page.goto(f"{origin}/{harness_build.HARNESS_HTML_REL}")
    page.wait_for_function("() => Boolean(window.OrchHarness)")
    page.evaluate("""({message, conversation}) => {
        const H = window.OrchHarness;
        H.reset();
        H.stores.bootstrap.useBootstrapStore.setState({data: {
            user: {id: 'owner'}, settings: {}, features: {}, scope: {},
            catalogs: {models: [], agents: [], prompts: []},
        }});
        H.stores.chat.useChatStore.setState({
            activeConversationId: conversation, activeConversationKind: 'personal',
            messages: [message], streaming: false, loadingMessages: false, drawerMode: null,
            metadata: {}, metadataLoading: false, metadataError: null,
        });
        H.mount('mount-a', 'PlanEditorExperience');
    }""", {"conversation": CONVERSATION, "message": {
        "id": "answer", "conversation_id": CONVERSATION, "role": "assistant",
        "content": "The busiest hour is 6 PM.",
        "metadata": {"orchestration": {
            "run_id": RUN, "turn_id": "turn-1", "outcome": "completed",
            "finalization_status": "saved", "message_saved": True,
        }} if orchestrated else {},
    }})
    bubble = page.locator("#message-answer")
    bubble.hover()
    bubble.get_by_role("button", name=re.compile("reasoning", re.IGNORECASE)).first.click()
    return bubble, requested


@pytest.fixture
def origin():
    harness_build.ensure_bundle()
    with harness_build.start_static_server() as address:
        yield address


@pytest.mark.ui
def test_orchestrated_answer_shows_its_saved_steps_and_opens_the_plan(page, origin):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    bubble, _requested = open_reasoning(page, origin)
    expect(bubble.get_by_text("Calculate peak hour · Completed", exact=True)).to_be_visible()
    expect(bubble.get_by_text("Report result · Completed", exact=True)).to_be_visible()
    expect(bubble.get_by_text("4.2s", exact=True)).to_be_visible()
    expect(bubble.get_by_text("No reasoning steps were recorded for this response.")).to_have_count(0)

    bubble.get_by_role("button", name="Open the full plan").click()
    drawer = page.get_by_label("Review drawer")
    expect(drawer.get_by_text("Find the busiest pickup hour").first).to_be_visible()
    assert errors == []


@pytest.mark.ui
def test_a_run_the_reader_cannot_open_says_so(page, origin):
    bubble, _requested = open_reasoning(page, origin, run=NOT_FOUND)
    expect(bubble.get_by_text("The saved run behind this response is not available to you.")).to_be_visible()


@pytest.mark.ui
@pytest.mark.parametrize("thoughts,orchestrated,expected", [
    ({"thoughts": [], "enabled": False}, True, "Reasoning capture is turned off for this deployment."),
    ({"thoughts": [], "enabled": True}, False, "No reasoning steps were recorded for this response."),
    ({"thoughts": [{"id": "t", "step_type": "generation", "content": "Recorded step"}], "enabled": True},
     True, "Recorded step"),
])
def test_the_saved_run_is_not_read_when_it_is_not_needed(page, origin, thoughts, orchestrated, expected):
    bubble, requested = open_reasoning(page, origin, thoughts=thoughts, orchestrated=orchestrated)
    expect(bubble.get_by_text(expected)).to_be_visible()
    assert f"{RUN_PATH}/steps" not in requested
