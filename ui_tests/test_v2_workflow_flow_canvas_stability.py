# test_v2_workflow_flow_canvas_stability.py
"""
Offline real-bundle browser regressions for a stable workflow Flow canvas (#1573).
Version: 1.0.299
Implemented in: 0.261.205
The task builder's canvas replaces the editor's Flow surface: 1.0.284

A re-render that doesn't change the diagram must not rebuild the React Flow nodes. New node
objects reset React Flow's measured handle bounds, so every edge is removed from the page
until the nodes are measured again, and a later rebuild can leave the edges missing. These
tests watch the canvas with a MutationObserver while the task builder takes typing and moves
between steps, and while a read-only run Flow receives runtime polls. No node or
control edge may be removed or added. The canvas handlers must still reach the latest editor
state afterwards: pointer and keyboard selection, collapse, keyboard navigation and a focus
request.

A focus or selection change rebuilds only the nodes it changes, and those keep their measured
handles, so no control edge leaves the page. Rapid focus and selection changes, which rebuild
the same nodes again before React Flow measures them, must leave every control edge drawn once
the canvas settles.

Reuses the closed Flow harnesses, the local production assets and the real compiler. No live
app, model, workflow admission, publication or Azure browser is contacted. Run with
PLAYWRIGHT_SERVICE_URL='' and PYTHONPATH including ui_tests/fixtures.
"""

import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

# The shared fixtures import pure application helpers after setting their paths.
from ui_tests import test_v2_workflow_flow_authoring as authoring
from ui_tests.fixtures import workflow_task_builder as steps
from ui_tests.fixtures.workflow_flow import FLOW_NAME, FLOW_RUN_ID, FLOW_WORKFLOW_ID, workflow_flow_ui  # noqa: F401
from ui_tests.fixtures.workflow_workbench import open_workflow_runs  # noqa: E402
from ui_tests.test_v2_workflow_flow_authoring import authoring_ui, connect_options  # noqa: F401


pytestmark = pytest.mark.ui

EDGE = ".workflow-flow-control-edge"

# Counts every control edge and React Flow node removed from or added to the canvas, including
# those inside a removed or added element, and the fewest control edges the canvas showed.
INSTALL_PROBE = """
(root) => {
    window.__flowCanvasChurn?.observer.disconnect();
    const selectors = { edges: '.workflow-flow-control-edge', nodes: '.react-flow__node' };
    const count = (element, selector) => element.nodeType === Node.ELEMENT_NODE
        ? Number(element.matches(selector)) + element.querySelectorAll(selector).length : 0;
    const state = {
        removedEdges: 0, addedEdges: 0, removedNodes: 0, addedNodes: 0,
        fewestEdges: root.querySelectorAll(selectors.edges).length,
    };
    const record = (mutations) => {
        for (const mutation of mutations) {
            for (const element of mutation.removedNodes) {
                state.removedEdges += count(element, selectors.edges);
                state.removedNodes += count(element, selectors.nodes);
            }
            for (const element of mutation.addedNodes) {
                state.addedEdges += count(element, selectors.edges);
                state.addedNodes += count(element, selectors.nodes);
            }
        }
        state.fewestEdges = Math.min(state.fewestEdges, root.querySelectorAll(selectors.edges).length);
    };
    const observer = new MutationObserver(record);
    observer.observe(root, { childList: true, subtree: true });
    window.__flowCanvasChurn = { observer, record, state };
    return state.fewestEdges;
}
"""

READ_PROBE = """
() => {
    const probe = window.__flowCanvasChurn;
    probe.record(probe.observer.takeRecords());
    return { ...probe.state };
}
"""

NEXT_FRAMES = "() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))"

# Returns every drawn control edge whose ends are not on a node handle, measured the way React
# Flow measures handles. An edge drawn from stale handle bounds misses its handle.
DETACHED_EDGES = """
(root) => {
    const viewport = root.querySelector('.react-flow__viewport');
    const zoom = new DOMMatrixReadOnly(getComputedStyle(viewport).transform).m22;
    const anchors = { source: [], target: [] };
    for (const node of root.querySelectorAll('.react-flow__node')) {
        const [x, y] = node.style.transform.match(/-?[\\d.]+/g).map(Number);
        const bounds = node.getBoundingClientRect();
        for (const handle of node.querySelectorAll('.react-flow__handle')) {
            const rect = handle.getBoundingClientRect();
            const left = x + (rect.left - bounds.left) / zoom;
            const top = y + (rect.top - bounds.top) / zoom;
            const width = handle.offsetWidth;
            const height = handle.offsetHeight;
            const side = handle.dataset.handlepos;
            const point = side === 'top' ? [left + width / 2, top]
                : side === 'bottom' ? [left + width / 2, top + height]
                    : side === 'left' ? [left, top + height / 2] : [left + width, top + height / 2];
            anchors[handle.classList.contains('source') ? 'source' : 'target'].push(point);
        }
    }
    const near = (points, [x, y]) => points.some(([px, py]) => Math.abs(px - x) <= 0.5 && Math.abs(py - y) <= 0.5);
    return [...root.querySelectorAll('.workflow-flow-control-edge')].flatMap((edge) => {
        const path = edge.querySelector('.react-flow__edge-path').getAttribute('d');
        const numbers = path.match(/-?\\d*\\.?\\d+(?:e[-+]?\\d+)?/gi).map(Number);
        const start = numbers.slice(0, 2);
        const end = numbers.slice(-2);
        return near(anchors.source, start) && near(anchors.target, end) ? [] : [{ edge: edge.dataset.id, start, end }];
    });
}
"""

# The node buttons a pointer can reach at their centers, in canvas order.
CLICKABLE_NODES = """
(root) => [...root.querySelectorAll('button[data-workflow-node-id]')].flatMap((button) => {
    const bounds = button.getBoundingClientRect();
    const x = bounds.left + bounds.width / 2;
    const y = bounds.top + bounds.height / 2;
    return button.contains(document.elementFromPoint(x, y)) ? [{ id: button.dataset.workflowNodeId, x, y }] : [];
})
"""


def settle(page, delay=400):
    """Leave time for React effects, a debounced preview and a ResizeObserver pass to happen."""
    page.evaluate(NEXT_FRAMES)
    page.wait_for_timeout(delay)
    page.evaluate(NEXT_FRAMES)


def install_probe(page, view):
    settle(page)
    edges = view.locator(".react-flow").evaluate(INSTALL_PROBE)
    assert edges > 0, "The canvas must show control edges before it is watched."
    return edges


def assert_no_churn(page, edges, moment):
    settle(page)
    churn = page.evaluate(READ_PROBE)
    assert churn == {
        "removedEdges": 0, "addedEdges": 0, "removedNodes": 0, "addedNodes": 0, "fewestEdges": edges,
    }, f"The Flow canvas rebuilt its nodes {moment}: {churn}"


def assert_edges_meet_handles(view, moment):
    settle(view.page)
    detached = view.locator(".react-flow").evaluate(DETACHED_EDGES)
    assert detached == [], f"Control edges miss their node handles {moment}: {detached}"


def is_save(request):
    return request.method == "POST" and urlsplit(request.url).path == "/api/user/workflows"


BUILDER_LINE = ".wf-builder-line"


def install_builder_probe(page, dialog):
    """The same watch on the task builder's canvas, whose lines are drawn by the builder itself."""
    settle(page)
    edges = dialog.locator(".react-flow").evaluate(INSTALL_PROBE.replace(EDGE, BUILDER_LINE))
    assert edges > 0, "The builder must show its lines before it is watched."
    return edges


def test_typing_and_selecting_in_the_task_builder_keep_every_box_and_line_mounted(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    authoring.open_editor(ui)
    dialog = steps.open_builder(page)
    edges = install_builder_probe(page, dialog)
    evaluate = steps.Step(page, "evaluate")
    evaluate.get_by_label("Instructions", exact=True).fill("Keep this unsaved instruction while the builder re-renders.")
    evaluate.open()
    field = evaluate.get_by_label("Decision field name", exact=True)
    field.click()
    page.keyboard.type("extra")
    expect(field).to_have_value("extra")
    expect(field).to_be_focused()
    assert_no_churn(page, edges, "while typing in a step's settings")
    for step in ("finish", "choose", "note", "evaluate", "choose", "finish"):
        box = steps.box(page, step)
        box.focus()
        page.keyboard.press("Enter")
    expect(steps.settings(page)).to_have_attribute("data-workflow-authoring-id", "finish")
    assert_no_churn(page, edges, "while moving between steps")
    expect(evaluate.get_by_label("Decision field name", exact=True)).to_have_value("extra")
    assert not ui.workflow_writes


def test_runtime_polls_keep_read_only_flow_nodes_and_edges_mounted(workflow_flow_ui):
    ui, page = workflow_flow_ui, workflow_flow_ui.page
    key = ("user", FLOW_WORKFLOW_ID, FLOW_RUN_ID)
    # An active durable run makes the runtime panel poll, with an equal runtime every time.
    ui.workflow_runs[FLOW_WORKFLOW_ID][0]["status"] = "running"
    ui.workflow_runtimes[key]["state"] = "running"
    ui.open("/workspace/workflows")
    runs = open_workflow_runs(page, FLOW_NAME)
    runs.get_by_role("button", name="Technical details for this run", exact=True).click()
    runs.get_by_role("button", name="Show Flow for this run", exact=True).click()
    view = page.get_by_role("region", name="Workflow Flow", exact=True)
    expect(view.get_by_text("Run's frozen definition", exact=True)).to_be_visible()
    expect(view.get_by_text("Loading bounded execution overlay...", exact=True)).to_have_count(0)
    expect(view.locator(EDGE).first).to_be_attached()
    edges = install_probe(page, view)
    polls = ui.runtime_get_count[key]

    def is_runtime_poll(response):
        return response.request.method == "GET" and urlsplit(response.url).path.endswith(f"/runs/{FLOW_RUN_ID}/runtime")

    for _ in range(2):
        with page.expect_response(is_runtime_poll, timeout=10_000):
            pass
    assert ui.runtime_get_count[key] >= polls + 2
    assert_no_churn(page, edges, "on runtime polls that did not change the run")
    expect(view.get_by_role("alert")).to_have_count(0)
    ui.assert_read_only()
