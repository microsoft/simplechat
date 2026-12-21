# test_v2_orchestration_streaming_bubble.py
"""
Browser regression for the V2 orchestration streaming bubble.
Version: 0.261.318
Implemented in: 0.261.204
Agent and tabular cards removed in: 0.261.318
Updated for the current plan card: 1.0.414 (the running card is a collapsed "quiet activity"
disclosure holding Run details and a per-step list in place of the step counter, and its status
line uses the step's purpose: "Reading evidence", "Preparing answer"; the card's own momentary
"Thinking" between steps is not the bubble's and is not counted).

An orchestrated turn shows one progress indicator at a time.

While a turn plans, the streaming bubble shows only the "N reasoning steps" toggle and a
"Planning" indicator. It used to also draw an Orchestration progress card (heading, "Current
step: Building a plan", a percentage, a step count and a progress bar) that repeated what the
toggle and the plan card already say (0.261.204), and it said "Thinking" (0.261.256).

While an approved plan runs, the plan card is the only indicator. The streaming bubble used to
show "Thinking", and its run notices, beside the card's own progress line (0.261.256). The card's
status line now says what the run is doing: "Starting", the running step's kind of work and title,
and "Preparing the answer" once every step has settled. The run's notices stay with the finished
answer's reasoning steps. Any stream that is not the run's own, such as a chat reply sent while a
run waits, still shows "Thinking". Agent and tabular activity now also shows only the reasoning
toggle and lightweight Thinking indicator, without a thought-summary progress card. Their details
remain readable during streaming and in finished/remounted responses, including failed tools.

The production controller, stores, SSE reader, MessageList and plan card run in Chromium with
production CSS. Only HTTP is deterministic: the plan and run streams are held open and fed one
server-shaped frame at a time, so each intermediate state of the bubble can be inspected. No live
model, deployment or workspace content is used.

Build CSS with the existing V2 build, keeping outputs in UI test artifacts:
npm --prefix .\\application\\v2_ui run build -- --outDir ..\\..\\ui_tests\\artifacts\\orchestration-plan-editor
Run: python -m pytest .\\ui_tests\\test_v2_orchestration_streaming_bubble.py -q
"""

import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

import test_v2_orchestration_plan_editor as editor_tests
from test_v2_orchestration_plan_editor import (  # noqa: F401
    connect_options,
    editor_assets,
    editor_browser,
)
from v2_pending_action_stubs import answer_background_poll  # noqa: E402


pytestmark = pytest.mark.ui
CONVERSATION = "streaming-bubble-chat"
PLAN = "/api/v2/orchestration/plan"
RUN = editor_tests.RUN
QUESTION = "Compare the quarterly reports and summarise how revenue changed."
DECIDING = "Deciding what this question needs."
MEMORY_NOTICE = "Saved facts could not be searched. Any available instruction memories are still included."
ANSWER = "Revenue rose 12% between the two quarters."

# Plan and run responses stay open until the test ends them, so every frame can be
# checked on screen before the next one lands. Other requests go to the page router.
INSTALL_STREAMS = r"""
(paths) => {
    const encoder = new TextEncoder();
    const passThrough = window.fetch.bind(window);
    window.__streams = {};
    window.emitFrame = (path, event) => {
        window.__streams[path].enqueue(encoder.encode('data: ' + JSON.stringify(event) + '\n\n'));
    };
    window.endStream = (path) => {
        try {
            window.__streams[path].close();
        } catch (error) {
            // The reader already stopped at the terminal frame.
        }
    };
    window.fetch = (input, init = {}) => {
        const url = new URL(input instanceof Request ? input.url : String(input), location.href);
        if (!paths.includes(url.pathname)) {
            return passThrough(input, init);
        }
        const body = new ReadableStream({
            start(controller) {
                window.__streams[url.pathname] = controller;
            },
        });
        return Promise.resolve(new Response(body, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream' },
        }));
    };
}
"""

# Records every activity label the streaming bubble draws, including one drawn for a single frame
# and replaced before a locator could see it, so a test can prove a label never appeared at all.
# The running plan card's own status line is not the bubble: between two steps it may say
# "Thinking" for a moment, so labels drawn inside the card (data-testid="quiet-activity") are
# not recorded.
WATCH_ACTIVITY_LABELS = r"""
() => {
    window.__activityLabels = [];
    const inCard = (node) => {
        const element = node && (node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement);
        return Boolean(element && element.closest('[data-testid="quiet-activity"]'));
    };
    const record = (text, context) => {
        const value = (text || '').trim();
        if ((value === 'Thinking' || value === 'Planning') && !inCard(context)) {
            window.__activityLabels.push(value);
        }
    };
    const visit = (node, parent) => {
        if (node.nodeType === Node.TEXT_NODE) {
            record(node.data, node.parentElement || parent);
            return;
        }
        if (inCard(node) || inCard(parent)) {
            return;
        }
        const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            record(walker.currentNode.data, walker.currentNode);
        }
    };
    visit(document.body, null);
    new MutationObserver((mutations) => {
        for (const mutation of mutations) {
            if (mutation.type === 'characterData') {
                record(mutation.target.data, mutation.target.parentElement || mutation.target);
            }
            mutation.addedNodes.forEach((node) => visit(node, mutation.target));
        }
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
}
"""


def planning_thought(content, status="running"):
    """A planner reasoning step, shaped exactly as build_planning_thought serializes it."""
    return {
        "type": "thought",
        "message_id": None,
        "step_index": 1,
        "step_type": "orchestration_planning",
        "content": content,
        "activity": {
            "lane_key": "orchestration",
            "kind": "orchestration_planning",
            "title": "Building a plan",
            "status": status,
        },
    }


def step_frame(step_id, status):
    """A plan step changing state, shaped as build_step_event serializes it."""
    return {"type": "orchestration_step", "step_id": step_id, "status": status, "summary": ""}


def run_done(plan, turn):
    """The run's terminal frame, shaped as build_run_done_event serializes a completed run."""
    return {
        "done": True,
        "type": "orchestration_done",
        "conversation_id": CONVERSATION,
        "message_id": "orchestrated-answer",
        "run_id": plan["run_id"],
        "full_content": ANSWER,
        "hybrid_citations": [],
        "web_search_citations": [],
        "agent_citations": [],
        "augmented": False,
        "generated_artifacts": [],
        "orchestration": {},
        "status": "completed",
        "outcome": "completed",
        "turn_id": turn,
        "attempt_index": 1,
        "retry_of_run_id": None,
        "failure": None,
        "failures": [],
        "recovery": None,
        "message_saved": True,
        "reasoning_adjustments": [],
    }


class BubbleApi:
    """Serves the harness and its production CSS; any other request fails the test."""

    def __init__(self, assets):
        self.assets = assets
        self.errors = []

    def handle(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method == "GET" and path in self.assets:
            route.fulfill(path=str(self.assets[path]))
            return
        if answer_background_poll(route):
            return
        if path == "/favicon.ico":
            route.fulfill(status=204)
            return
        self.errors.append(f"{request.method} {path}")
        route.fulfill(status=404, json={"error": "Unexpected test request."})


@pytest.fixture
def bubble_ui(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    api = BubbleApi(editor_assets)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    page.on("console", lambda message: api.errors.append(message.text) if message.type == "error" else None)
    try:
        mount(page, api)
        yield page, api
    finally:
        context.close()
        assert not api.errors, api.errors


def mount(page, api):
    page.goto(editor_tests.ORIGIN + editor_tests.HARNESS)
    page.wait_for_function("() => Boolean(window.OrchHarness)")
    for url in api.assets:
        if url.endswith(".css"):
            page.add_style_tag(url=editor_tests.ORIGIN + url)
    page.evaluate(
        """(conversation) => {
            const H = window.OrchHarness;
            H.reset();
            H.stores.bootstrap.useBootstrapStore.setState({data: {
                features: {enable_chat_orchestration: true},
                settings: {}, user: {id: 'tester', display_name: 'Tester'},
                catalogs: {models: [], agents: [], prompts: []},
                scope: {groups: [], public_workspaces: []},
                orchestration: {enabled: true, capabilities: [], default_approval_mode: 'manual'},
            }});
            H.stores.chat.useChatStore.setState({
                activeConversationId: conversation, activeConversationKind: 'personal',
                messages: [], messagesLoading: false, messagesError: null, streaming: false,
                streamError: null, streamingContent: '', thoughts: [],
                conversations: [{id: conversation, title: 'Quarterly comparison'}],
            });
            H.mount('mount-a', 'MessageList');
        }""",
        CONVERSATION,
    )
    page.evaluate(INSTALL_STREAMS, [PLAN, RUN])


def emit(page, path, event):
    page.evaluate("([path, event]) => window.emitFrame(path, event)", [path, event])


def wait_for_stream(page, path):
    page.wait_for_function("(path) => Boolean(window.__streams[path])", arg=path)


def toggle(page, count):
    label = f"{count} reasoning step{'' if count == 1 else 's'}"
    return page.get_by_role("button", name=label, exact=True)


def expect_no_progress_card(page):
    """Nothing that the orchestration progress card drew may be on screen."""
    expect(page.get_by_role("progressbar")).to_have_count(0)
    expect(page.get_by_text("Orchestration", exact=True)).to_have_count(0)
    expect(page.get_by_text("Orchestration complete", exact=True)).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^Current step: "))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^\d{1,3}%$"))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^\d+/\d+ steps?\b"))).to_have_count(0)
    expect(page.get_by_text("Orchestration captured for this response", exact=True)).to_have_count(0)


def expect_toggle_first(button):
    """The reasoning toggle opens its panel: no card is drawn above it."""
    assert button.evaluate("(node) => node.parentElement.firstElementChild === node")


def watch_activity_labels(page):
    page.evaluate(WATCH_ACTIVITY_LABELS)


def activity_labels(page):
    """Every Thinking or Planning label drawn since watch_activity_labels, in order."""
    return page.evaluate("() => window.__activityLabels")


def expect_run_status(page, text):
    """The running plan card's status line, which is the run's only progress indicator."""
    expect(page.get_by_text(text, exact=True)).to_have_attribute("role", "status")


def expect_only_the_run_card(page):
    """While a plan runs, the card is drawn and the streaming bubble is not."""
    # The running card is a one-line disclosure; its step list and Run details button sit
    # inside it, collapsed until the reader opens it.
    expect(page.get_by_test_id("quiet-activity")).to_be_visible()
    expect(page.get_by_test_id("quiet-activity").get_by_role("status")).to_be_visible()
    expect(page.locator('[aria-label="Review the running plan"]')).to_have_count(1)
    expect(page.get_by_text("Thinking", exact=True)).to_have_count(0)
    expect(page.get_by_text("Planning", exact=True)).to_have_count(0)
    # The bubble's animated dots, and its live reasoning toggle, are the bubble.
    expect(page.locator(".animate-bounce")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile(r"^\d+ reasoning steps?$"))).to_have_count(0)


def start_plan(page, approval_mode="manual"):
    page.evaluate(
        """(spec) => { void window.OrchHarness.controller.startOrchestrationPlan(spec); }""",
        {"conversationId": CONVERSATION, "message": QUESTION, "approvalMode": approval_mode, "seeds": {}},
    )
    wait_for_stream(page, PLAN)
    return page.evaluate(
        "(conversation) => window.OrchHarness.stores.orchestration.useOrchestrationStore"
        ".getState().activeTurns[conversation]",
        CONVERSATION,
    )


def finish_plan(page, turn):
    plan = editor_tests.make_plan(CONVERSATION, turn)
    emit(page, PLAN, planning_thought("Plan ready.", status="completed"))
    emit(page, PLAN, {"type": "orchestration_plan", "plan": plan, "done": True})
    page.evaluate("(path) => window.endStream(path)", PLAN)
    expect(page.get_by_role("button", name="Approve and run the plan").first).to_be_visible()
    return plan


def test_planning_bubble_shows_reasoning_toggle_and_planning_without_a_progress_card(bubble_ui):
    page, api = bubble_ui
    turn = start_plan(page)
    planning = page.get_by_text("Planning", exact=True)
    expect(planning).to_be_visible()
    expect(page.get_by_text("Thinking", exact=True)).to_have_count(0)
    expect(page.get_by_text(QUESTION, exact=True)).to_be_visible()

    emit(page, PLAN, planning_thought(DECIDING))
    steps = toggle(page, 1)
    expect(steps).to_be_visible()
    expect(steps).to_have_attribute("aria-expanded", "false")
    expect(planning).to_be_visible()
    expect_no_progress_card(page)
    # The card repeated the latest planner sentence under its bar; collapsed, it stays hidden.
    expect(page.get_by_text(DECIDING, exact=True)).to_have_count(0)
    expect_toggle_first(steps)
    toggle_box = steps.bounding_box()
    planning_box = planning.bounding_box()
    assert toggle_box and planning_box and toggle_box["y"] < planning_box["y"]

    steps.click()
    expect(steps).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_text("orchestration_planning", exact=True)).to_be_visible()
    expect(page.get_by_text(DECIDING, exact=True)).to_be_visible()
    expect_no_progress_card(page)

    finish_plan(page, turn)
    expect(planning).to_have_count(0)
    expect(page.get_by_text(DECIDING, exact=True)).to_have_count(0)
    expect_no_progress_card(page)


def test_a_run_shows_only_the_plan_card_and_its_answer_keeps_the_notice(bubble_ui):
    page, api = bubble_ui
    watch_activity_labels(page)
    turn = start_plan(page)
    emit(page, PLAN, planning_thought(DECIDING))
    expect(toggle(page, 1)).to_be_visible()
    plan = finish_plan(page, turn)

    page.get_by_role("button", name="Approve and run the plan").first.click()
    wait_for_stream(page, RUN)
    expect_only_the_run_card(page)
    expect_run_status(page, "Starting")

    emit(page, RUN, step_frame("read", "running"))
    expect_run_status(page, "Reading evidence: Read quarterly reports")

    # A run notice is a reasoning step. It no longer opens a live toggle beside the card.
    emit(page, RUN, planning_thought(MEMORY_NOTICE))
    expect(page.get_by_text(MEMORY_NOTICE, exact=True)).to_have_count(0)
    expect_only_the_run_card(page)
    expect_no_progress_card(page)

    emit(page, RUN, step_frame("read", "completed"))
    emit(page, RUN, step_frame("research", "running"))
    expect_run_status(page, "Reading evidence: Investigate context")
    emit(page, RUN, step_frame("research", "completed"))
    emit(page, RUN, step_frame("answer", "running"))
    expect_run_status(page, "Preparing answer: Write the comparison")
    # The card's collapsed step list says which steps are done and which one is running.
    expect(page.locator('ol[aria-label="Plan activity"] > li')).to_have_text([
        re.compile(r"^Read quarterly reports\s*Done"),
        re.compile(r"^Investigate context\s*Done"),
        re.compile(r"^Write the comparison\s*In progress"),
    ])

    # The answer arrives in one piece after every step settles; the wait before it is named.
    emit(page, RUN, step_frame("answer", "completed"))
    expect_run_status(page, "Preparing the answer")
    expect_only_the_run_card(page)

    emit(page, RUN, {"content": ANSWER})
    emit(page, RUN, run_done(plan, turn))
    page.evaluate("(path) => window.endStream(path)", RUN)
    expect(page.get_by_text(ANSWER, exact=True)).to_be_visible()
    expect(page.locator('[aria-label="Review the running plan"]')).to_have_count(0)

    saved = toggle(page, 1)
    expect(saved).to_be_visible()
    saved.click()
    expect(saved).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_text(MEMORY_NOTICE, exact=True)).to_be_visible()
    expect_no_progress_card(page)

    labels = activity_labels(page)
    assert "Planning" in labels, labels
    assert "Thinking" not in labels, f"Thinking was drawn during the orchestrated turn: {labels}"


def test_an_auto_approved_plan_goes_from_planning_straight_to_the_run_card(bubble_ui):
    page, api = bubble_ui
    watch_activity_labels(page)
    turn = start_plan(page, approval_mode="auto")
    expect(page.get_by_text("Planning", exact=True)).to_be_visible()

    plan = editor_tests.make_plan(CONVERSATION, turn, mode="auto")
    plan["approval"] = {"mode": "auto", "timeout_seconds": 0, "state": "approved"}
    plan["status"] = "approved"
    emit(page, PLAN, {"type": "orchestration_plan", "plan": plan, "done": True})
    page.evaluate("(path) => window.endStream(path)", PLAN)
    wait_for_stream(page, RUN)
    expect_only_the_run_card(page)
    expect_run_status(page, "Starting")

    emit(page, RUN, {"content": ANSWER})
    emit(page, RUN, run_done(plan, turn))
    page.evaluate("(path) => window.endStream(path)", RUN)
    expect(page.get_by_text(ANSWER, exact=True)).to_be_visible()
    expect(page.locator('[aria-label="Review the running plan"]')).to_have_count(0)

    labels = activity_labels(page)
    assert "Planning" in labels, labels
    assert "Thinking" not in labels, f"Thinking flashed between the plan and its run: {labels}"


def test_a_stream_that_is_not_the_run_still_shows_thinking_beside_its_card(bubble_ui):
    page, api = bubble_ui
    turn = start_plan(page)
    plan = finish_plan(page, turn)
    page.get_by_role("button", name="Approve and run the plan").first.click()
    wait_for_stream(page, RUN)
    review = page.get_by_test_id("quiet-activity")
    thinking = page.get_by_text("Thinking", exact=True)
    expect_only_the_run_card(page)

    # A chat stream takes the streaming flag with no orchestration owner. That is the state a reply
    # sent while a run waits in the same conversation leaves, with the run still on its card. Its
    # Thinking must not be mistaken for the run's and hidden.
    page.evaluate("() => window.OrchHarness.stores.chat.useChatStore.setState({orchestrationSurface: null})")
    expect(thinking).to_be_visible()
    expect(review).to_be_visible()

    emit(page, RUN, {"content": ANSWER})
    emit(page, RUN, run_done(plan, turn))
    page.evaluate("(path) => window.endStream(path)", RUN)
    expect(page.get_by_text(ANSWER, exact=True)).to_be_visible()
    expect(thinking).to_have_count(0)


@pytest.mark.parametrize("lane", ["agent", "tabular"])
@pytest.mark.parametrize("viewport", [
    {"width": 1280, "height": 900},
    {"width": 390, "height": 844},
], ids=["desktop", "mobile"])
def test_agent_and_tabular_reasoning_stays_accessible_without_progress_cards(bubble_ui, lane, viewport):
    page, api = bubble_ui
    page.set_viewport_size(viewport)
    step_type = "agent_tool_call" if lane == "agent" else "tabular_analysis"
    content = "Reading the quarterly workbook." if lane == "tabular" else "Searching the quarterly reports."
    hand_off = "Sending to agent analyst"
    thoughts = [
        {"id": "hand-off", "title": "agent_tool_call", "stepType": "agent_tool_call", "content": hand_off},
        {
            "id": "tool", "title": step_type, "stepType": step_type, "content": content,
            "activity": {
                "activity_key": "call-1",
                "kind": "tabular_tool_invocation" if lane == "tabular" else "agent_tool_invocation",
                "title": "describe_tabular_file" if lane == "tabular" else "Search",
                "status": "running", "state": "running", "lane_key": lane,
            },
        },
    ]
    page.evaluate(
        """(thoughts) => window.OrchHarness.stores.chat.useChatStore.setState({
            streaming: true, thoughts,
        })""",
        thoughts,
    )
    steps = toggle(page, 2)
    expect(steps).to_be_visible()
    expect(steps).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_text("Thinking", exact=True)).to_be_visible()
    expect_no_agent_or_tabular_progress_card(page)
    expect(page.get_by_text(content, exact=True)).to_have_count(0)
    expect_toggle_first(steps)

    steps.focus()
    steps.press("Enter")
    expect(steps).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_text(hand_off, exact=True)).to_be_visible()
    expect(page.get_by_text(content, exact=True)).to_be_visible()
    expect_no_agent_or_tabular_progress_card(page)
    steps.press("Space")
    expect(steps).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_text(content, exact=True)).to_have_count(0)

    failure = "The tool could not finish. Its failure details remain in the reasoning steps."
    thoughts[1]["activity"].update({"status": "failed", "state": "failed"})
    thoughts[1]["content"] = failure
    page.evaluate(
        "(thoughts) => window.OrchHarness.stores.chat.useChatStore.setState({thoughts})",
        thoughts,
    )
    expect_no_agent_or_tabular_progress_card(page)
    expect(page.get_by_text(failure, exact=True)).to_have_count(0)
    steps.click()
    expect(page.get_by_text(failure, exact=True)).to_be_visible()
    expect_no_agent_or_tabular_progress_card(page)

    saved = {
        "id": "agent-tabular-answer", "conversation_id": CONVERSATION,
        "role": "assistant", "content": ANSWER,
        "thoughts": [
            *thoughts,
            {"id": "answer", "title": "generation", "stepType": "generation",
             "content": "Agent responded with the available evidence."},
        ],
    }
    page.evaluate(
        """(message) => window.OrchHarness.stores.chat.useChatStore.setState({
            streaming: false, thoughts: [], messages: [message],
        })""",
        saved,
    )
    expect(page.get_by_text(ANSWER, exact=True)).to_be_visible()
    expect(page.get_by_text("Thinking", exact=True)).to_have_count(0)
    saved_steps = toggle(page, 3)
    expect(saved_steps).to_have_attribute("aria-expanded", "false")
    saved_steps.click()
    expect(page.get_by_text(failure, exact=True)).to_be_visible()
    expect_no_agent_or_tabular_progress_card(page)

    page.evaluate("""() => {
        const H = window.OrchHarness;
        H.unmount('mount-a');
        H.mount('mount-a', 'MessageList');
    }""")
    reopened_steps = toggle(page, 3)
    expect(reopened_steps).to_have_attribute("aria-expanded", "false")
    expect(page.get_by_text(failure, exact=True)).to_have_count(0)
    reopened_steps.click()
    expect(page.get_by_text(failure, exact=True)).to_be_visible()
    expect(page.get_by_text(ANSWER, exact=True)).to_be_visible()
    expect_no_agent_or_tabular_progress_card(page)


def expect_no_agent_or_tabular_progress_card(page):
    """No part of either thought-summary card appears, even when reasoning is expanded."""
    expect(page.get_by_role("progressbar")).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^(Agent progress|Tabular analysis)( complete)?$"))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^Current (tool|tabular step): "))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^\d{1,3}%$"))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^\d+/\d+ (tools?|steps?|tool calls?)\b"))).to_have_count(0)
    expect(page.get_by_text(re.compile(r"^(Agent progress|Tabular analysis) captured for this response$"))).to_have_count(0)
    expect(page.get_by_text("Completed with issues", exact=True)).to_have_count(0)
