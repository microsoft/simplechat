# test_v2_workflow_flow_authoring.py
"""
Offline real-bundle browser tests for editing a structured workflow's steps in the task builder.
Version: 1.0.296
Implemented in: 0.261.122
The task builder replaces List and Flow authoring: 1.0.284
Updated for the current task builder canvas: a drag waits for the canvas to stop moving: 1.0.336

Uses the existing fictional, closed API harness and real Python compiler.
Only explicit scoped Save and data-only compiler previews may write requests.
Run with PLAYWRIGHT_SERVICE_URL='' in the same pytest process; no live browser,
model, workflow admission, approval, continuation, publication or readiness call.
"""

import copy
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

# Shared fixtures and pure production imports require this local path setup.
from ui_tests.fixtures.workflow_flow import (
    FLOW_NAME,
    FLOW_RUN_ID,
    FLOW_WORKFLOW_ID,
    GROUP_ID,
    MALICIOUS_LABEL,
    WorkflowFlowFixture,
    connect_options,  # noqa: F401
    flow_binding,
    flow_workflow_record,
)
from ui_tests.fixtures.workflow_loops import record_contract
from ui_tests.fixtures.workflow_repeat_until import WorkflowRepeatFixture
from ui_tests.fixtures.workflow_workbench import (  # noqa: E402
    edit_workflow,
    leave_prompt,
    open_workflow_flow,
    open_workflow_runs,
    workflow_editor,
    workflow_editor_path,
)
from ui_tests.fixtures import workflow_task_builder as steps  # noqa: E402
from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_flow import compile_workflow_flow


pytestmark = pytest.mark.ui
AUTHORING_ID = "flow-authoring-draft"
ADVANCED = "Advanced: inputs and combined conditions"
LATER_STEPS = "Advanced: what later steps can read"
STEP_NAMES = {
    "task": "Task", "if": "Decision", "route": "Skip ahead", "for_each": "For each",
    "repeat_until": "Repeat until", "collect": "Gather results",
}
SAVE_PATHS = {"/api/user/workflows", "/api/group/workflows"}
PREVIEW_PATHS = {f"{path}/{preview}" for path in SAVE_PATHS for preview in ("flow-preview", "document-selection/preview")}


class WorkflowAuthoringFixture(WorkflowFlowFixture):
    """Permit only explicit authoring saves in the otherwise read-only harness."""

    def __init__(self, page):
        super().__init__(page)
        self.max_tasks = 20
        self.hold_save_response = False
        self.held_save_responses = []

    def _dispatch(self, route, entry):
        if entry.method == "POST" and entry.path in SAVE_PATHS:
            group_id = entry.query.get("group_id", [None])[0]
            if entry.path == "/api/group/workflows":
                assert group_id in self.group_workflows, entry
                if not self.group_can_manage:
                    self._json(route, {"error": "Workflow management access is required."}, 403)
                    return
                self._workflow_collection(route, entry, self.group_workflows[group_id], "group", group_id)
            else:
                assert not entry.query, entry
                self._workflow_collection(route, entry, self.personal_workflows, "personal")
        elif entry.method == "GET" and entry.path in {
            "/api/user/workflows/editor-options", "/api/group/workflows/editor-options",
        }:
            group = entry.path.startswith("/api/group/")
            group_id = entry.query.get("group_id", [None])[0]
            assert group_id in self.group_workflows if group else not entry.query, entry
            options = self._options(group)
            options["max_tasks"] = self.max_tasks
            options["can_manage"] = self.group_can_manage if group else True
            if group:
                options["scope"] = {"type": "group", "id": group_id}
                for agent in options["agents"]:
                    if agent.get("is_group"):
                        agent["group_id"] = group_id
            self._json(route, options)
        elif entry.method == "GET" and entry.path == "/api/group_documents":
            group_ids = entry.query.get("group_ids", [])
            assert group_ids and all(group_id in self.group_workflows for group_id in group_ids), entry
            documents = [document for group_id in group_ids for document in self.group_documents.get(group_id, [])]
            self._json(route, {"documents": documents, "total_count": len(documents)})
        else:
            super()._dispatch(route, entry)

    def _json(self, route, payload, status=200):
        if self.hold_save_response and route.request.method == "POST" and urlsplit(route.request.url).path in SAVE_PATHS:
            self.hold_save_response = False
            self.held_save_responses.append((route, copy.deepcopy(payload), status))
            return
        super()._json(route, payload, status)

    def release_save_responses(self):
        held, self.held_save_responses = self.held_save_responses, []
        for route, payload, status in held:
            super()._json(route, payload, status)

    def assert_authoring_only(self):
        assert all(
            entry.method == "POST" and entry.path in SAVE_PATHS | PREVIEW_PATHS for entry in self.non_navigation_writes
        ), self.non_navigation_writes
        forbidden = re.compile(
            r"/(?:run|approve|retry|resume|continue|publish|readiness)(?:/|$)|/runtime/decision(?:/|$)|/publication(?:/|$)"
        )
        assert not [entry for entry in self.requests if forbidden.search(entry.path)]
        assert all(asset.startswith("/static/") for asset in self.loaded_assets)

    def assert_clean(self):
        assert not self.held_flow_responses, "A compiler response gate was not released."
        assert not self.flow_response_gates, "An expected compiler request was not made."
        assert not self.held_save_responses and not self.hold_save_response
        self.assert_authoring_only()
        WorkflowRepeatFixture.assert_clean(self)


@pytest.fixture
def authoring_ui(page):
    fixture = WorkflowAuthoringFixture(page)
    yield fixture
    try:
        fixture.assert_clean()
    finally:
        fixture.release_flow_responses()
        fixture.release_save_responses()
        fixture.flow_response_gates.clear()


def seed_record(*, kind="json"):
    record = flow_workflow_record(name="Authoring seed")
    seed = copy.deepcopy(next(task for task in record["tasks"] if task["id"] == "evaluate"))
    seed.update(id="catalogue-seed", name="Seed decision" if kind == "json" else "Seed records", order=1)
    if kind == "records":
        seed["output_contract"] = record_contract()
    record.update(
        id=AUTHORING_ID,
        tasks=[seed],
        flow={"id": "root", "nodes": [{"id": "seed", "kind": "task", "task_id": seed["id"]}], "outputs": []},
    )
    record["definition_revision"] = workflow_definition_revision(record)
    compile_workflow_flow(record)
    return record


def install_seed(ui, *, kind="json"):
    record = seed_record(kind=kind)
    ui.personal_workflows[AUTHORING_ID] = record
    return copy.deepcopy(record)


def open_editor(ui, workflow_id=FLOW_WORKFLOW_ID, *, group_id=None, **options):
    if group_id:
        ui.open("/groups", **options)
        ui.select_group(group_id)
        name = ui.group_workflows[group_id][workflow_id]["name"]
        editor = edit_workflow(ui.page, name)
    else:
        ui.open(workflow_editor_path(workflow_id), **options)
        editor = workflow_editor(ui.page)
    expect(editor).to_be_visible()
    expect(editor.get_by_role("button", name="Open task builder", exact=True)).to_be_visible()
    return editor


def show_builder(editor):
    """The task builder over the editor; the steps are edited there."""
    return steps.open_builder(editor.page)


def show_page(editor):
    """Back on the workflow page, where the rest of the workflow and Save are."""
    steps.close_builder(editor.page)
    return editor


def node_button(view, node_id):
    """A step's box, by its saved id."""
    return steps.box(view.page, node_id)


def expect_selected(view, node_id):
    expect(node_button(view, node_id)).to_have_class(re.compile(r"\bselected\b"))


def select_node(view, node_id):
    """A step's settings. The root's are what the workflow returns."""
    return steps.Step(view.page, steps.FINISH if node_id == "root" else node_id)


def open_details(fields, title=steps.DETAILS):
    fields.open(title)


def selected_id(view):
    return steps.selected_step(view.page).id


def empty_regions(view):
    """The ids of the empty branches and loop bodies, from the top."""
    return [value[len("slot:"):] for value in view.locator(".react-flow__node-slot").evaluate_all(
        "elements => elements.map(element => element.dataset.id)")]


def add_block(view, kind, *, region_id="root", before_id=""):
    added = steps.add_at(view.page, STEP_NAMES[kind], region_id, before_id)
    return added.id, added


def add_task(view, name, *, region_id="root", before_id="", kind="text"):
    node_id, fields = add_block(view, "task", region_id=region_id, before_id=before_id)
    fields.get_by_label("Task name", exact=True).fill(name)
    fields.get_by_label("Instructions", exact=True).fill(f"Produce the {name.lower()} result without running this fixture.")
    open_details(fields)
    fields.get_by_label(f"Output contract for {name}", exact=True).select_option(kind)
    return node_id, fields


def add_input(fields, label, node_id, alias, *, index=1, output=None):
    fields.get_by_role("button", name=f"Add {label.lower()} input", exact=True).click()
    fields.get_by_label(f"{label} input {index} name", exact=True).fill(alias)
    fields.get_by_label(f"{label} input {index} producer", exact=True).select_option(node_id)
    if output:
        fields.get_by_label(f"{label} input {index} output", exact=True).select_option(output)


def move_block(view, node_id, *, region_id, before_id=""):
    # The drag is aimed from measured positions, so wait until the canvas has stopped moving
    # (fitting the view, redrawing after the last change) before pressing the mouse.
    page = view.page
    targets = (steps.box(page, node_id), steps.place(page, region_id, before_id))
    previous = None
    for _ in range(40):
        current = [target.bounding_box() for target in targets]
        if current == previous and all(current):
            break
        previous = current
        page.wait_for_timeout(100)
    steps.drag_to(page, node_id, region_id, before_id)


def expect_compiled(view):
    steps.expect_ready(view.page)


def expect_unvalidated(view):
    steps.expect_problems(view.page)


def save(ui, editor):
    before = len(ui.workflow_writes)
    steps.save_workflow(ui.page)
    expect(editor).to_have_count(0)
    assert len(ui.workflow_writes) == before + 1
    ui.assert_authoring_only()
    return ui.workflow_writes[-1].body


def expected_saved_payload(record):
    """The existing editor's explicit wire defaults, not a graph serializer."""
    expected = copy.deepcopy(record)
    expected.setdefault("m365_run_as_user_id", "")
    expected["tasks"].sort(key=lambda task: task["order"])
    for index, task in enumerate(expected["tasks"], 1):
        task["order"] = index
        task["runner"] = {**task["runner"], "model_endpoint_id": "", "model_id": ""}
    expected["task_prompt"] = expected["tasks"][0]["instructions"].strip()
    return expected


def test_an_edited_step_saves_the_exact_payload_and_original_revision(authoring_ui):
    ui = authoring_ui
    record = ui.personal_workflows[FLOW_WORKFLOW_ID]
    task = next(task for task in record["tasks"] if task["id"] == "evaluate")
    task["id"] = "catalogue-evaluation"
    record["flow"]["nodes"][0]["task_id"] = task["id"]
    record["untouched_integration"] = {"nested": [False, 0, None, {"name": "preserve exactly"}]}
    record["definition_revision"] = workflow_definition_revision(record)
    original = copy.deepcopy(record)
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    fields.get_by_label("Task name", exact=True).fill("Evaluate in the builder")
    expect(node_button(view, "evaluate")).to_contain_text("Evaluate in the builder")
    payload = save(ui, editor)
    expected = expected_saved_payload(original)
    next(task for task in expected["tasks"] if task["id"] == "catalogue-evaluation")["name"] = "Evaluate in the builder"
    expected["model_scope_id"] = expected["model_scope_type"] = ""
    assert payload == expected
    assert payload["definition_revision"] == original["definition_revision"]
    assert payload["untouched_integration"] == original["untouched_integration"]


def test_flow_authors_tasks_if_join_forward_route_run_when_and_root_output(authoring_ui):
    ui = authoring_ui
    install_seed(ui)
    editor = open_editor(ui, AUTHORING_ID)
    view = show_builder(editor)
    branch_id, fields = add_block(view, "if")
    open_details(fields, ADVANCED)
    add_input(fields, "If / else inputs", "seed", "decision", output="json")
    fields.get_by_label("If / else condition left input", exact=True).select_option("decision")
    fields.get_by_label("If / else condition left field", exact=True).select_option("/pass")
    then_id, else_id = empty_regions(view)
    accepted_id, _ = add_task(view, "Accepted report", region_id=then_id)
    reviewed_id, _ = add_task(view, "Reviewed report", region_id=else_id)
    fields = select_node(view, branch_id)
    open_details(fields, LATER_STEPS)
    fields.get_by_role("button", name="Add joined output", exact=True).click()
    fields.get_by_label("Join output 1 Then producer", exact=True).select_option(accepted_id)
    fields.get_by_label("Join output 1 Then output", exact=True).select_option("text")
    fields.get_by_label("Join output 1 Else producer", exact=True).select_option(reviewed_id)
    fields.get_by_label("Join output 1 Else output", exact=True).select_option("text")
    fields.get_by_label("Join output 1 kind", exact=True).select_option("text")
    join_id = view.locator(".react-flow__node-join").get_attribute("data-id")
    route_id, fields = add_block(view, "route")
    open_details(fields, ADVANCED)
    add_input(fields, "Forward route inputs", "seed", "decision", output="json")
    fields.get_by_label("Forward route condition left input", exact=True).select_option("decision")
    fields.get_by_label("Forward route condition left field", exact=True).select_option("/pass")
    note_id, fields = add_task(view, "Optional draft note")
    add_input(fields, "Optional draft note inputs", "seed", "decision", output="json")
    run_when = fields.get_by_role("checkbox", name=re.compile("^Run when"))
    run_when.focus()
    run_when.press("Space")
    expect(run_when).to_be_checked()
    fields.get_by_label("Run when for Optional draft note left input", exact=True).select_option("decision")
    fields.get_by_label("Run when for Optional draft note left field", exact=True).select_option("/add_note")
    finish_id, fields = add_task(view, "Final report")
    add_input(fields, "Final report inputs", join_id, "report", output="report")
    fields = select_node(view, route_id)
    fields.get_by_label("Forward route target", exact=True).select_option(f"node:{finish_id}")
    fields = select_node(view, "root")
    add_input(fields, "Final outputs", finish_id, "report", output="text")
    expect_compiled(view)
    payload = save(ui, editor)
    nodes = payload["flow"]["nodes"]
    assert [node["kind"] for node in nodes] == ["task", "if", "route", "task", "task"]
    assert [node["id"] for node in nodes] == ["seed", branch_id, route_id, note_id, finish_id]
    assert nodes[1]["then"]["id"] == then_id and nodes[1]["else"]["id"] == else_id
    assert nodes[1]["join"]["id"] == join_id
    # A step added after the decision also gets a "previous" output to read; the author's own is kept exactly.
    assert [item for item in nodes[1]["join"]["exports"] if item["name"] != "previous"] == [{
        "name": "report", "expected_kind": "text", "required": True,
        "then": {"node_id": accepted_id, "output": "text"},
        "else": {"node_id": reviewed_id, "output": "text"},
    }]
    assert nodes[2]["target"] == {"node_id": finish_id}
    assert nodes[3]["run_when"]["left"] == {"input": "decision", "path": "/add_note"}
    assert payload["flow"]["outputs"] == [flow_binding("report", finish_id, "text", kind="text")]
    assert len(payload["tasks"]) == 5


def test_flow_authors_saved_collection_for_each_body_binding_and_exact_collect(authoring_ui):
    ui = authoring_ui
    install_seed(ui, kind="records")
    editor = open_editor(ui, AUTHORING_ID)
    view = show_builder(editor)
    loop_id, fields = add_block(view, "for_each")
    fields.get_by_label("For each source", exact=True).select_option("input")
    fields.get_by_label("For each maximum items", exact=True).fill("3")
    fields.get_by_label("Collection input name", exact=True).fill("rows")
    fields.get_by_label("Saved collection output", exact=True).select_option(label="Seed records / records (records)")
    body_id = empty_regions(view)[0]
    item_id, fields = add_task(view, "Inspect record", region_id=body_id, kind="records")
    fields.get_by_label("Record field name", exact=True).fill("finding")
    fields.get_by_label("Record field type", exact=True).select_option("string")
    fields.get_by_role("button", name="Add record field", exact=True).click()
    fields.get_by_role("button", name="Add inspect record inputs input", exact=True).click()
    fields.get_by_label("Inspect record inputs input 1 name", exact=True).fill("item")
    fields.get_by_label("Inspect record inputs input 1 source", exact=True).select_option("loop_item")
    expect(fields.get_by_label("Inspect record inputs input 1 loop", exact=True)).to_have_value(loop_id)
    fields = select_node(view, loop_id)
    add_input(fields, "Body outputs", item_id, "findings", output="records")
    collect_id, fields = add_block(view, "collect")
    fields.get_by_label("Collect source loop", exact=True).select_option(loop_id)
    fields.get_by_label("Collect body output", exact=True).select_option("findings")
    fields.get_by_label("Collect expected count", exact=True).fill("3")
    fields.get_by_label("Collect require complete coverage", exact=True).check()
    fields = select_node(view, "root")
    add_input(fields, "Final outputs", collect_id, "findings", output="records")
    expect_compiled(view)
    payload = save(ui, editor)
    loop, collect = payload["flow"]["nodes"][1:]
    assert loop["id"] == loop_id and loop["max_items"] == 3
    assert loop["iterable"] == {"kind": "input", "name": "rows"}
    assert loop["inputs"] == [flow_binding("rows", "seed", "records", kind="records")]
    assert loop["body"]["id"] == body_id
    assert loop["body"]["outputs"] == [flow_binding("findings", item_id, "records", kind="records")]
    task = next(task for task in payload["tasks"] if task["id"] == loop["body"]["nodes"][0]["task_id"])
    assert task["inputs"][0]["source"] == {"kind": "loop_item", "loop_id": loop_id, "scope": "current"}
    assert collect["id"] == collect_id
    assert collect["source"] == {"loop_id": loop_id, "output": "findings"}
    assert collect["output_contract"]["expected_count"] == 3
    assert collect["output_contract"]["require_complete_coverage"] is True
    assert not [request for request in ui.requests if request.path.endswith("/loop-preview")]


def test_flow_authors_repeat_with_unset_maximum_typed_next_state_until_and_exports(authoring_ui):
    ui = authoring_ui
    install_seed(ui)
    editor = open_editor(ui, AUTHORING_ID)
    view = show_builder(editor)
    repeat_id, fields = add_block(view, "repeat_until")
    maximum = fields.get_by_label("Maximum rounds before manual continuation", exact=True)
    expect(maximum).to_have_value("")
    expect_unvalidated(view)
    steps.save_workflow(ui.page)
    assert not ui.workflow_writes
    view = show_builder(editor)
    expect(node_button(view, repeat_id)).to_be_visible()
    maximum = fields.get_by_label("Maximum rounds before manual continuation", exact=True)
    maximum.fill("2")
    fields.get_by_role("button", name="Add state slot", exact=True).click()
    expect(fields.get_by_label("State 1 name", exact=True)).to_be_focused()
    fields.get_by_label("State 1 name", exact=True).fill("review")
    fields.get_by_label("State 1 kind", exact=True).select_option("json")
    fields.get_by_label("State 1 initial producer", exact=True).select_option("seed")
    fields.get_by_label("State 1 initial output", exact=True).select_option("json")
    fields.get_by_role("button", name="State 1 use initial schema", exact=True).click()
    body_id = empty_regions(view)[0]
    next_id, fields = add_task(view, "Next decision", region_id=body_id, kind="json")
    for name in ("pass", "add_note"):
        fields.get_by_label("Decision field name", exact=True).fill(name)
        fields.get_by_role("button", name="Add decision field", exact=True).click()
    fields.get_by_role("button", name="Add next decision inputs input", exact=True).click()
    fields.get_by_label("Next decision inputs input 1 name", exact=True).fill("current")
    fields.get_by_label("Next decision inputs input 1 source", exact=True).select_option("repeat_state")
    expect(fields.get_by_label("Next decision inputs input 1 state", exact=True)).to_have_value("review")
    fields = select_node(view, repeat_id)
    add_input(fields, "Repeat body outputs", next_id, "next_review", output="json")
    fields.get_by_label("State 1 next body output", exact=True).select_option("next_review")
    fields.get_by_label("Stop after a round when left input", exact=True).select_option("review")
    fields.get_by_label("Stop after a round when left field", exact=True).select_option("/pass")
    fields.get_by_role("button", name="Add Repeat export", exact=True).click()
    fields.get_by_label("Repeat export 1 name", exact=True).fill("review")
    fields.get_by_label("Repeat export 1 output", exact=True).select_option("next_review")
    fields = select_node(view, "root")
    add_input(fields, "Final outputs", repeat_id, "review", output="review")
    expect_compiled(view)
    payload = save(ui, editor)
    repeat = payload["flow"]["nodes"][1]
    assert repeat["id"] == repeat_id and repeat["max_iterations"] == 2
    assert set(repeat) == {"id", "kind", "max_iterations", "state", "body", "until", "exports"}
    assert repeat["state"][0]["initial"] == {
        "kind": "node_output", "node_id": "seed", "output": "json", "scope": "current",
    }
    assert repeat["state"][0]["next"] == "next_review"
    assert repeat["state"][0]["output_contract"]["schema"] == payload["tasks"][0]["output_contract"]["schema"]
    assert repeat["until"] == {
        "op": "eq", "left": {"input": "review", "path": "/pass"}, "right": {"literal": True},
    }
    assert repeat["exports"] == [{"name": "review", "output": "next_review"}]
    assert repeat["body"]["nodes"][0]["id"] == next_id


def test_same_and_cross_region_moves_preserve_ids_and_catalogue_order(authoring_ui):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    moved_id, _ = add_task(view, "Movable report")
    move_block(view, moved_id, region_id="root", before_id="note")
    top = ["evaluate", "choose", "bypass-note", moved_id, "note", "finish"]
    expect(view.locator(f"button[data-region='root'][data-before='{moved_id}']")).to_have_count(1)
    boxes = {step: node_button(view, step).bounding_box()["x"] for step in top}
    assert sorted(top, key=boxes.get) == top
    move_block(view, moved_id, region_id="accepted-path", before_id="accept")
    expect(ui.page.get_by_role("dialog", name="Move this step?", exact=True)).to_have_count(0)
    payload = save(ui, editor)
    branch = payload["flow"]["nodes"][1]
    assert [node["id"] for node in branch["then"]["nodes"]] == [moved_id, "accept"]
    assert branch["then"]["nodes"][1] == original["flow"]["nodes"][1]["then"]["nodes"][0]
    assert branch["else"] == original["flow"]["nodes"][1]["else"]
    assert branch["join"] == original["flow"]["nodes"][1]["join"]
    assert [task["id"] for task in payload["tasks"][:-1]] == [task["id"] for task in original["tasks"]]
    assert branch["then"]["nodes"][0]["task_id"] == payload["tasks"][-1]["id"]


def test_remove_confirmation_preserves_dangling_selector_until_explicit_repair(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    steps.remove_step(page, select_node(view, "note"))
    confirmation = page.get_by_role("dialog", name="Remove this step?", exact=True)
    expect(confirmation).to_contain_text("finish")
    expect(confirmation).to_contain_text("inputs[1] (note)")
    confirmation.get_by_role("button", name="Keep draft unchanged", exact=True).click()
    expect(node_button(view, "note")).to_have_count(1)
    expect_compiled(view)
    assert not ui.workflow_writes
    steps.remove_step(page, select_node(view, "note"))
    confirmation.get_by_role("button", name="Remove step", exact=True).click()
    expect(confirmation).to_have_count(0)
    expect(node_button(view, "note")).to_have_count(0)
    expect(node_button(view, "finish")).to_be_focused()
    expect_selected(view, "finish")
    expect_unvalidated(view)
    fields = select_node(view, "finish")
    open_details(fields)
    expect(fields.get_by_label("Finish inputs input 2 producer", exact=True)).to_have_value("note")
    expect(fields.get_by_label("Finish inputs input 2 output", exact=True)).to_have_value("text")
    expect(fields.get_by_label("Finish inputs input 2 required", exact=True)).not_to_be_checked()
    steps.save_workflow(ui.page)
    expect(editor.get_by_role("alert").filter(has_text=re.compile("missing producer|undeclared output")).first).to_be_visible()
    view = show_builder(editor)
    assert not [entry for entry in ui.writes if entry.path in SAVE_PATHS]
    assert ui.personal_workflows[FLOW_WORKFLOW_ID] == original
    fields.get_by_role("button", name="Finish inputs remove input 2", exact=True).click()
    expect_compiled(view)
    payload = save(ui, editor)
    assert [node["id"] for node in payload["flow"]["nodes"]] == ["evaluate", "choose", "bypass-note", "finish"]
    assert [task["id"] for task in payload["tasks"]] == ["finish", "review", "accept", "evaluate"]
    assert next(task for task in payload["tasks"] if task["id"] == "finish")["inputs"] == original["tasks"][0]["inputs"][:1]
    assert payload["flow"]["nodes"][2]["target"] == {"node_id": "finish"}


def test_cross_region_move_confirmation_retains_exact_join_reference_and_can_be_repaired(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    move_block(view, "accept", region_id="root")
    confirmation = page.get_by_role("dialog", name="Move this step?", exact=True)
    expect(confirmation).to_contain_text("decision-join")
    expect(confirmation).to_contain_text("exports[0] (report).then")
    confirmation.get_by_role("button", name="Keep draft unchanged", exact=True).click()
    expect(steps.place(page, "accepted-path", "accept")).to_have_count(1)
    move_block(view, "accept", region_id="root")
    confirmation.get_by_role("button", name="Move step", exact=True).click()
    expect(confirmation).to_have_count(0)
    expect_unvalidated(view)
    fields = select_node(view, "choose")
    open_details(fields, LATER_STEPS)
    expect(fields.get_by_label("Join output 1 Then producer", exact=True)).to_have_value("accept")
    expect(fields.get_by_label("Join output 1 Then output", exact=True)).to_have_value("text")
    steps.save_workflow(ui.page)
    expect(editor.get_by_role("alert").filter(has_text=re.compile("earlier|reachable|scope")).first).to_be_visible()
    view = show_builder(editor)
    assert not [entry for entry in ui.writes if entry.path in SAVE_PATHS]
    move_block(view, "accept", region_id="accepted-path")
    expect(confirmation).to_contain_text("exports[0] (report).then")
    confirmation.get_by_role("button", name="Move step", exact=True).click()
    expect(confirmation).to_have_count(0)
    expect_compiled(view)
    payload = save(ui, editor)
    assert payload["flow"] == original["flow"]
    assert [task["id"] for task in payload["tasks"]] == [task["id"] for task in original["tasks"]]


def test_escape_cancels_impact_confirmation_without_closing_or_changing_authoring(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    description = "Keep this unsaved description when an impact dialog is canceled."
    editor.get_by_label("Description", exact=True).fill(description)
    view = show_builder(editor)
    for action, node_id, reference in (
        ("Move", "accept", "exports[0] (report).then"),
        ("Remove", "note", "inputs[1] (note)"),
    ):
        if action == "Move":
            move_block(view, node_id, region_id="root")
        else:
            steps.remove_step(page, select_node(view, node_id))
        confirmation = page.get_by_role("dialog", name=f"{action} this step?", exact=True)
        expect(confirmation.get_by_role("list", name="Affected draft references", exact=True)).to_contain_text(reference)
        page.keyboard.press("Escape")
        expect(confirmation).to_have_count(0)
        expect(view).to_be_visible()
        expect(leave_prompt(page)).to_have_count(0)
        expect(node_button(view, node_id)).to_be_focused()
        expect_compiled(view)
        assert ui.personal_workflows[FLOW_WORKFLOW_ID] == original
        assert not ui.workflow_writes
    expected = expected_saved_payload(original)
    expected["description"] = description
    expected["model_scope_id"] = expected["model_scope_type"] = ""
    assert save(ui, editor) == expected


def test_invalid_schema_and_unfinished_decision_fields_survive_surface_and_node_switches(authoring_ui):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    open_details(fields)
    fields.get_by_label("Decision field name", exact=True).fill("pending_choice")
    fields.get_by_label("Decision field type", exact=True).select_option("enum")
    fields.get_by_label("Decision enum values", exact=True).fill("first\nsecond\n")
    open_details(fields, "Optional JSON schema")
    fields.get_by_label("Optional JSON schema", exact=True).fill("{")
    expect(fields.get_by_role("alert").filter(has_text="JSON schema must be valid JSON.")).to_be_visible()
    expect_unvalidated(view)
    select_node(view, "finish")
    steps.save_workflow(ui.page)
    expect(editor.get_by_role("alert").filter(has_text="JSON schema must be valid JSON.").first).to_be_visible()
    assert not ui.workflow_writes
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    open_details(fields)
    open_details(fields, "Optional JSON schema")
    expect(fields.get_by_label("Optional JSON schema", exact=True)).to_have_value("{")
    expect(fields.get_by_label("Decision field name", exact=True)).to_have_value("pending_choice")
    expect(fields.get_by_label("Decision field type", exact=True)).to_have_value("enum")
    expect(fields.get_by_label("Decision enum values", exact=True)).to_have_value("first\nsecond\n")
    fields.get_by_label("Optional JSON schema", exact=True).fill(
        '{"type":"object","properties":{"pass":{"type":"boolean"},"add_note":{"type":"boolean"}},"required":["pass","add_note"]}'
    )
    fields.get_by_role("button", name="Add decision field", exact=True).click()
    expect_compiled(view)
    payload = save(ui, editor)
    task = next(task for task in payload["tasks"] if task["id"] == "evaluate")
    assert task["output_contract"]["schema"]["properties"]["pending_choice"] == {
        "type": "string", "enum": ["first", "second"],
    }
    assert payload["definition_revision"] == original["definition_revision"]
    assert all(key not in payload for key in ("field_buffers", "schemaText", "positions", "selectedId"))


def test_query_tag_buffer_survives_node_and_surface_switch_without_source_preview(authoring_ui):
    ui = authoring_ui
    install_seed(ui)
    editor = open_editor(ui, AUTHORING_ID)
    view = show_builder(editor)
    loop_id, fields = add_block(view, "for_each")
    fields.get_by_label("For each source", exact=True).select_option("workspace_query")
    fields.get_by_label("Query tags", exact=True).fill("finance, quarterly, ")
    select_node(view, "seed")
    fields = select_node(view, loop_id)
    expect(fields.get_by_label("Query tags", exact=True)).to_have_value("finance, quarterly, ")
    show_page(editor)
    view = show_builder(editor)
    fields = select_node(view, loop_id)
    expect(fields.get_by_label("Query tags", exact=True)).to_have_value("finance, quarterly, ")
    expect_compiled(view)
    payload = save(ui, editor)
    loop = payload["flow"]["nodes"][1]
    assert loop["iterable"]["filters"]["tags"] == ["finance", "quarterly"]
    assert not [request for request in ui.non_navigation_writes if request.path not in SAVE_PATHS | PREVIEW_PATHS]


def test_unfinished_field_builder_alone_participates_in_unsaved_change_protection(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    open_details(fields)
    fields.get_by_label("Decision field name", exact=True).fill("unfinished")
    fields.get_by_label("Decision field type", exact=True).select_option("enum")
    fields.get_by_label("Decision enum values", exact=True).fill("one\none\n")
    show_page(editor)
    editor.get_by_role("button", name="Cancel", exact=True).click()
    confirmation = leave_prompt(page)
    expect(confirmation).to_be_visible()
    confirmation.get_by_role("button", name="Keep editing", exact=True).click()
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    open_details(fields)
    expect(fields.get_by_label("Decision enum values", exact=True)).to_have_value("one\none\n")
    expect(fields.get_by_role("button", name="Add decision field", exact=True)).to_be_disabled()
    assert not ui.workflow_writes


@pytest.mark.parametrize("status", [400, 409, 503])
def test_save_failures_retain_flow_fields_and_never_replace_the_original_cas_revision(authoring_ui, status):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    fields.get_by_label("Task name", exact=True).fill("Retained after save failure")
    fields.get_by_label("Instructions", exact=True).fill("Retain this exact unsaved instruction.")
    expect_compiled(view)
    if status == 409:
        ui.mutate_revision(FLOW_WORKFLOW_ID)
    else:
        ui.reject_next("POST", "/api/user/workflows", status=status, error="Fictional authoring save was rejected.")
    steps.save_workflow(ui.page)
    expect(editor.get_by_role("alert").first).to_be_visible()
    expect(fields.get_by_label("Task name", exact=True)).to_have_value("Retained after save failure")
    expect(fields.get_by_label("Instructions", exact=True)).to_have_value("Retain this exact unsaved instruction.")
    assert not ui.workflow_writes
    requests = [request for request in ui.writes if request.path in SAVE_PATHS]
    assert len(requests) == 1
    assert requests[0].body["definition_revision"] == original["definition_revision"]
    show_page(editor)
    if status != 409:
        payload = save(ui, editor)
        assert payload["definition_revision"] == original["definition_revision"]
    else:
        expect(editor.get_by_role("alert").filter(has_text=re.compile("changed|reload|retained", re.I)).first).to_be_visible()
        assert ui.personal_workflows[FLOW_WORKFLOW_ID]["definition_revision"] != original["definition_revision"]


def test_pending_save_disables_semantic_edits_and_cannot_issue_a_second_write(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    fields.get_by_label("Task name", exact=True).fill("One explicit save")
    ui.hold_save_response = True
    with page.expect_request(lambda request: urlsplit(request.url).path == "/api/user/workflows" and request.method == "POST"):
        steps.save_workflow(ui.page)
    try:
        expect(editor.get_by_role("button", name="Saving…", exact=True)).to_be_disabled()
        for name in ("Open task builder", "Add task"):
            expect(editor.get_by_role("button", name=name, exact=True)).to_be_disabled()
        cancel = editor.get_by_role("button", name="Cancel", exact=True)
        if cancel.is_enabled():
            cancel.click()
        expect(leave_prompt(page)).to_have_count(0)
        expect(editor).to_be_visible()
        page.keyboard.press("Escape")
        expect(leave_prompt(page)).to_have_count(0)
        expect(editor).to_be_visible()
        assert len([request for request in ui.writes if request.path in SAVE_PATHS]) == 1
    finally:
        ui.release_save_responses()
    expect(editor).to_have_count(0)
    assert len(ui.workflow_writes) == 1


def test_active_run_race_rejects_save_without_losing_the_authored_draft(authoring_ui):
    ui = authoring_ui
    editor = open_editor(ui)
    view = show_builder(editor)
    fields = select_node(view, "evaluate")
    fields.get_by_label("Instructions", exact=True).fill("Keep this draft when an active run wins the race.")
    expect_compiled(view)
    ui.personal_workflows[FLOW_WORKFLOW_ID].update(active_run_id=FLOW_RUN_ID, status="running")
    steps.save_workflow(ui.page)
    expect(editor.get_by_role("alert").filter(has_text=re.compile("active run|running|cancel or wait", re.I)).first).to_be_visible()
    expect(fields.get_by_label("Instructions", exact=True)).to_have_value("Keep this draft when an active run wins the race.")
    assert not ui.workflow_writes
    assert len([request for request in ui.writes if request.path in SAVE_PATHS]) == 1


def test_looking_around_never_dirties_or_saves(authoring_ui):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor = open_editor(ui)
    view = show_builder(editor)
    for node_id in ("evaluate", "choose", "bypass-note", "finish", "root"):
        expect(select_node(view, node_id).get_by_role("heading").first).to_be_visible()
    for name in ("Zoom In", "Zoom Out", "Fit View"):
        view.get_by_role("button", name=name, exact=True).click()
    view.get_by_role("radio", name="Top to bottom", exact=True).click()
    view.get_by_role("radio", name="Left to right", exact=True).click()
    expect(view.get_by_text("No unsaved changes")).to_be_visible()
    show_page(editor)
    editor.get_by_role("button", name="Cancel", exact=True).click()
    expect(editor).to_have_count(0)
    assert not ui.workflow_writes
    assert ui.personal_workflows[FLOW_WORKFLOW_ID] == original


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_mobile_keyboard_add_move_and_remove_remain_usable(authoring_ui, theme):
    ui, page = authoring_ui, authoring_ui.page
    page.emulate_media(reduced_motion="reduce")
    install_seed(ui)
    editor = open_editor(ui, AUTHORING_ID, width=390, height=844, theme=theme)
    ui.assert_no_overflow()
    view = show_builder(editor)
    node_id, _fields = add_task(view, MALICIOUS_LABEL)
    view.get_by_role("button", name="Close settings", exact=True).click()
    expect(node_button(view, node_id)).to_contain_text(MALICIOUS_LABEL)
    assert not page.evaluate("Boolean(window.flowLabelExecuted)")
    expect(view.locator("img[src='x']")).to_have_count(0)
    node_button(view, node_id).focus()
    page.keyboard.press("Enter")
    earlier = view.get_by_role("toolbar").get_by_role("button", name="Run earlier", exact=True)
    earlier.focus()
    page.keyboard.press("Enter")
    expect(steps.place(page, "root", "seed")).to_have_accessible_name(re.compile("^Add a step after <"))
    ui.assert_no_overflow()
    node_button(view, node_id).focus()
    page.keyboard.press("Delete")
    expect(node_button(view, node_id)).to_have_count(0)
    expect(node_button(view, "seed")).to_be_focused()
    expect(view.get_by_role("toolbar").get_by_role("button", name="Remove", exact=True)).to_be_disabled()
    ui.assert_no_overflow()
    assert not ui.workflow_writes


def test_task_limit_rejects_add_atomically_without_dirtying_the_draft(authoring_ui):
    ui = authoring_ui
    original = install_seed(ui)
    ui.max_tasks = 1
    editor = open_editor(ui, AUTHORING_ID)
    expect(editor.get_by_role("button", name="Add task", exact=True)).to_be_disabled()
    view = show_builder(editor)
    boxes = view.locator(".react-flow__node")
    before = boxes.count()
    steps.place(ui.page, "root").press("Enter")
    view.get_by_role("menuitem", name=re.compile("^Task")).click()
    expect(view.get_by_role("alert")).to_have_text("The edit exceeds the workspace task limit.")
    expect(boxes).to_have_count(before)
    expect(view.get_by_text("No unsaved changes")).to_be_visible()
    assert ui.personal_workflows[AUTHORING_ID] == original
    assert not ui.workflow_writes


@pytest.mark.parametrize("restriction", ["reader", "active_run", "unsupported"])
def test_read_only_access_boundaries_never_offer_flow_authoring(authoring_ui, restriction):
    ui, page = authoring_ui, authoring_ui.page
    if restriction == "reader":
        ui.group_can_manage = False
        ui.open("/groups")
        ui.select_group(GROUP_ID)
        reader = edit_workflow(page, "Alpha read-only Flow", action="View")
        expect(reader).to_contain_text("View workflow")
        expect(reader.get_by_label("Workflow name", exact=True)).to_be_disabled()
        view = show_builder(reader)
        expect(select_node(view, "evaluate").get_by_label("Task name", exact=True)).to_be_disabled()
        expect(view.get_by_role("region", name="Add a step", exact=True)).to_have_count(0)
        expect(view.get_by_role("toolbar")).to_have_count(0)
        show_page(reader)
        expect(reader.get_by_role("button", name="Save workflow", exact=True)).to_have_count(0)
        expect(reader.get_by_role("button", name="Add task", exact=True)).to_have_count(0)
        reader.get_by_role("button", name="Close", exact=True).last.click()
        expect(reader).to_have_count(0)
        open_workflow_flow(page, "Alpha read-only Flow")
    elif restriction == "active_run":
        ui.personal_workflows[FLOW_WORKFLOW_ID].update(active_run_id=FLOW_RUN_ID, status="running")
        ui.open("/workspace/workflows")
        expect(page.get_by_role(
            "button", name=f"{FLOW_NAME} is running; cancel or wait before editing", exact=True,
        )).to_be_disabled()
        open_workflow_flow(page, FLOW_NAME)
    else:
        ui.personal_workflows[FLOW_WORKFLOW_ID]["flow"]["nodes"][0]["future_executor"] = {"unchanged": True}
        ui.open(workflow_editor_path(FLOW_WORKFLOW_ID))
        expect(page.get_by_role("alert").filter(has_text=re.compile("cannot safely save|unsupported", re.I)).first).to_be_visible()
        expect(page.get_by_role("button", name="Save workflow", exact=True)).to_have_count(0)
    expect(page.get_by_role("button", name="Add task", exact=True)).to_have_count(0)
    assert not ui.workflow_writes and not ui.preview_requests


@pytest.mark.parametrize("status", [401, 403, 404])
def test_access_lost_at_save_clears_the_steps_and_blocks_further_edits(authoring_ui, status):
    ui, page = authoring_ui, authoring_ui.page
    editor = open_editor(ui)
    view = show_builder(editor)
    select_node(view, "evaluate").get_by_label("Task name", exact=True).fill("Protected pending draft")
    ui.reject_next("POST", "/api/user/workflows", status=status, error="Current access to this workflow could not be confirmed.")
    steps.save_workflow(page)
    expect(page.get_by_role("alert").filter(has_text=re.compile("access|available|permission|sign in", re.I)).first).to_be_visible()
    expect(page.locator(".react-flow__node")).to_have_count(0)
    for name in ("Save workflow", "Open task builder", "Add task"):
        expect(editor.get_by_role("button", name=name, exact=True)).to_have_count(0)
    expect(page.get_by_text("Protected pending draft", exact=True)).to_have_count(0)
    assert not ui.workflow_writes


def test_saved_and_frozen_run_flow_remain_inspection_only_after_authoring_save(authoring_ui):
    ui, page = authoring_ui, authoring_ui.page
    key = ("user", FLOW_WORKFLOW_ID, FLOW_RUN_ID)
    frozen = copy.deepcopy(ui.flow_definitions[key])
    editor = open_editor(ui)
    view = show_builder(editor)
    select_node(view, "evaluate").get_by_label("Task name", exact=True).fill("Saved authored evaluation")
    save(ui, editor)
    saved_panel = open_workflow_flow(page, FLOW_NAME)
    saved = saved_panel.get_by_role("region", name="Workflow Flow", exact=True)
    expect(saved.get_by_role("heading", name="Read-only Flow", exact=True)).to_be_visible()
    expect(saved.locator("button[data-workflow-node-id='evaluate']")).to_have_accessible_name("Select Saved authored evaluation (Task)")
    expect(saved.get_by_role("button", name="Save workflow", exact=True)).to_have_count(0)
    runs = open_workflow_runs(page, FLOW_NAME)
    runs.get_by_role("button", name="Technical details for this run", exact=True).click()
    runs.get_by_role("button", name="Show Flow for this run", exact=True).click()
    run = page.get_by_role("region", name="Workflow Flow", exact=True)
    expect(run.get_by_text("Run's frozen definition", exact=True)).to_be_visible()
    expect(run.locator("button[data-workflow-node-id='evaluate']")).to_have_accessible_name("Select Frozen evaluation (Task)")
    assert ui.flow_definitions[key] == frozen
    projections = [payload for payload in ui.flow_payloads if payload["source"]["kind"] == "run"]
    assert projections
    assert projections[-1]["source"]["definition_revision"] == frozen["definition_revision"]
    assert len(ui.workflow_writes) == 1
