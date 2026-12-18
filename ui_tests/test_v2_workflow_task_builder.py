# test_v2_workflow_task_builder.py
"""
Offline real-bundle browser tests for the workflow task builder.
Version: 1.0.284
Implemented in: 1.0.275
The Tasks card and the builder are the only way to edit steps: 1.0.284

Uses the closed API fixture of the Flow authoring tests and the real Python compiler, so a
workflow built by dragging is one the server accepts. No model, run or publication is reached.
Build the V2 application first (npm run build in application/v2_ui), then run with
PLAYWRIGHT_SERVICE_URL=''.
"""

import copy
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

# The fixtures put the application on the path, so they come before its modules.
from ui_tests.fixtures.workflow_flow import FLOW_WORKFLOW_ID, connect_options, flow_workflow_record  # noqa: F401
from ui_tests.fixtures.workflow_workbench import workflow_editor, workflow_editor_path
from ui_tests.test_v2_workflow_flow_authoring import authoring_ui  # noqa: F401
from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_flow import compile_workflow_flow


pytestmark = pytest.mark.ui
PLAIN_ID = "task-builder-plain"
WIDE = {"width": 1600, "height": 1000}


def plain_record(count=3):
    """A saved ordered list: no flow, and no task says what it reads."""
    record = flow_workflow_record(name="Plain list")
    record.pop("flow")
    record.pop("limits")
    template = record["tasks"][0]
    record.update(id=PLAIN_ID, definition_version=2, tasks=[{
        "id": f"step-{index}", "type": "instructions", "name": f"Step {index}", "order": index,
        "instructions": f"Do part {index} of the work.", "runner": copy.deepcopy(template["runner"]),
    } for index in range(1, count + 1)])
    record["definition_revision"] = workflow_definition_revision(record)
    return record


def open_builder(ui, workflow_id, *, width=WIDE["width"], height=WIDE["height"]):
    ui.page.set_viewport_size({"width": width, "height": height})
    ui.open(workflow_editor_path(workflow_id))
    ui.page.set_viewport_size({"width": width, "height": height})
    editor = workflow_editor(ui.page)
    expect(editor).to_be_visible()
    editor.get_by_role("button", name="Open task builder", exact=True).click()
    builder = ui.page.get_by_role("dialog", name="Task builder", exact=True)
    expect(builder).to_be_visible()
    expect(builder.locator(".react-flow__node").first).to_be_visible()
    ui.page.wait_for_timeout(500)  # The first fit of the drawing to the window.
    return editor, builder


def box(builder, step_id):
    return builder.locator(f".react-flow__node[data-id='{step_id}']")


def middle(locator):
    bounds = locator.bounding_box()
    assert bounds, "The element must be on screen."
    return bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2


def add_button(builder, after):
    return builder.get_by_role("button", name=f"Add a step after {after}", exact=True).first


def drag(page, start, end):
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move((start[0] + end[0]) / 2, (start[1] + end[1]) / 2, steps=6)
    page.mouse.move(*end, steps=6)
    page.mouse.up()
    page.wait_for_timeout(400)


def order(builder, ids):
    """The steps as they read on the canvas, left to right."""
    return sorted(ids, key=lambda step_id: middle(box(builder, step_id))[0])


def save(ui, editor, builder):
    builder.get_by_role("button", name="Done", exact=True).click()
    expect(builder).to_have_count(0)
    before = len(ui.workflow_writes)
    editor.get_by_role("button", name="Save workflow", exact=True).click()
    try:
        expect(editor).to_have_count(0)
    except AssertionError:
        raise AssertionError(f"Save did not finish: {editor.get_by_role('alert').all_inner_texts()} "
                             f"{editor.get_by_role('status').all_inner_texts()}") from None
    assert len(ui.workflow_writes) == before + 1
    return ui.workflow_writes[-1].body


def test_a_saved_structured_workflow_opens_drawn_and_unchanged(authoring_ui):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor, builder = open_builder(ui, FLOW_WORKFLOW_ID)
    compiled = compile_workflow_flow(original)
    for node_id in compiled["nodes"]:
        expect(box(builder, node_id)).to_have_count(1)
    expect(builder.get_by_text("No unsaved changes")).to_be_visible()
    expect(builder.get_by_text("Nothing to fix", exact=True)).to_be_visible()
    for name in ("Top to bottom", "Left to right"):
        builder.get_by_role("radio", name=name, exact=True).click()
        ui.page.wait_for_timeout(300)
        expect(builder.get_by_text("No unsaved changes")).to_be_visible()
    # Technical ids stay out of what the boxes say.
    words = " ".join(builder.locator(".react-flow__node").all_inner_texts())
    assert not [node_id for node_id in compiled["nodes"] if "-" in node_id and node_id in words], words
    builder.get_by_role("button", name="Back to workflow", exact=True).click()
    expect(builder).to_have_count(0)
    expect(editor.get_by_role("button", name="Open task builder", exact=True)).to_be_focused()
    assert not ui.workflow_writes
    assert ui.personal_workflows[FLOW_WORKFLOW_ID] == original


def test_dragging_a_box_to_another_line_changes_the_running_order(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record()
    editor, builder = open_builder(ui, PLAIN_ID)
    steps = ["step-1", "step-2", "step-3"]
    assert order(builder, steps) == steps
    drag(ui.page, middle(box(builder, "step-3")), middle(add_button(builder, "Start")))
    assert order(builder, steps) == ["step-3", "step-1", "step-2"]
    expect(builder.get_by_role("complementary", name="Step settings", exact=True)).to_have_count(0)
    # Dropped back on its own place, it stays.
    start = middle(box(builder, "step-1"))
    drag(ui.page, start, (start[0] + 25, start[1] + 10))
    assert order(builder, steps) == ["step-3", "step-1", "step-2"]
    payload = save(ui, editor, builder)
    assert payload["definition_version"] == 2, "A plain list stays a plain list."
    assert "flow" not in payload
    assert [task["id"] for task in payload["tasks"]] == ["step-3", "step-1", "step-2"]


def test_a_step_dragged_from_the_palette_lands_on_the_line_under_it(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record()
    editor, builder = open_builder(ui, PLAIN_ID)
    palette = builder.get_by_role("region", name="Add a step", exact=True)
    palette.get_by_role("button", name="Task", exact=True).drag_to(add_button(builder, "Step 1"))
    settings = builder.get_by_role("complementary", name="Step settings", exact=True)
    expect(settings.get_by_label("Task name", exact=True)).to_be_focused()
    settings.get_by_label("Task name", exact=True).fill("Check the first part")
    settings.get_by_label("Instructions", exact=True).fill("Check the first part and list what is missing.")
    payload = save(ui, editor, builder)
    assert [task["name"] for task in payload["tasks"]] == ["Step 1", "Check the first part", "Step 2", "Step 3"]


def test_a_line_from_one_box_to_another_makes_the_second_run_next(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record()
    editor, builder = open_builder(ui, PLAIN_ID)
    source = box(builder, "step-1").locator(".react-flow__handle.source")
    target = box(builder, "step-3").locator(".react-flow__handle.target")
    drag(ui.page, middle(source), middle(target))
    assert order(builder, ["step-1", "step-2", "step-3"]) == ["step-1", "step-3", "step-2"]


def test_a_loop_is_added_filled_by_dragging_and_saved_as_a_workflow_the_server_accepts(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record(4)
    editor, builder = open_builder(ui, PLAIN_ID)
    add_button(builder, "Step 1").click()
    menu = builder.get_by_role("menu", name="Add a step", exact=True)
    expect(menu.get_by_role("menuitem")).to_have_count(6)
    menu.get_by_role("menuitem", name=re.compile("^Decision")).click()
    ask = ui.page.get_by_role("dialog", name="Use decisions and loops in this workflow?", exact=True)
    ask.get_by_role("button", name="Keep the plain list", exact=True).click()
    expect(builder.get_by_text("No unsaved changes")).to_be_visible()

    add_button(builder, "Step 1").click()
    menu.get_by_role("menuitem", name=re.compile("^Decision")).click()
    ask.get_by_role("button", name="Add it", exact=True).click()
    expect(builder.get_by_role("button", name=re.compile("to fix before saving$"))).to_be_visible()
    decision = builder.locator(".react-flow__node-if")
    expect(decision).to_have_count(1)
    expect(builder.locator(".react-flow__node-slot")).to_have_count(2)
    builder.get_by_role("button", name="Close settings", exact=True).click()
    ui.page.wait_for_timeout(500)

    drag(ui.page, middle(box(builder, "step-2")), middle(builder.locator(".react-flow__node-slot").first))
    move = ui.page.get_by_role("dialog", name=re.compile("^Move this"))
    if move.count():
        move.get_by_role("button", name=re.compile("^Move")).click()
    expect(builder.locator(".react-flow__node-slot")).to_have_count(1)
    expect(builder.get_by_role("button", name="Undo", exact=True)).to_be_enabled()
    builder.get_by_role("button", name="Undo", exact=True).click()
    undo = ui.page.get_by_role("dialog", name=re.compile("^Undo workflow edit"))
    if undo.count():
        undo.get_by_role("button", name="Undo change", exact=True).click()
    expect(builder.locator(".react-flow__node-slot")).to_have_count(2)


def test_editing_a_structured_workflow_saves_a_definition_the_compiler_accepts(authoring_ui):
    ui = authoring_ui
    original = copy.deepcopy(ui.personal_workflows[FLOW_WORKFLOW_ID])
    editor, builder = open_builder(ui, FLOW_WORKFLOW_ID)
    builder.get_by_role("button", name="Add a step after Start", exact=True).click()
    builder.get_by_role("menu", name="Add a step", exact=True).get_by_role("menuitem", name=re.compile("^Task")).click()
    settings = builder.get_by_role("complementary", name="Step settings", exact=True)
    expect(settings.get_by_label("Task name", exact=True)).to_be_focused()
    settings.get_by_label("Task name", exact=True).fill("Set the scene")
    expect(builder.get_by_role("button", name="1 thing to fix before saving", exact=True)).to_be_visible()
    expect(settings.get_by_role("list", name="Things to fix on this step", exact=True)).to_contain_text("Set the scene needs instructions")
    settings.get_by_label("Instructions", exact=True).fill("Describe what this run is about.")
    expect(builder.get_by_text("Nothing to fix", exact=True)).to_be_visible()
    payload = save(ui, editor, builder)
    compiled = compile_workflow_flow(payload)
    added = next(task for task in payload["tasks"] if task["name"] == "Set the scene")
    assert compiled["flow"]["nodes"][0]["task_id"] == added["id"]
    assert payload["flow"]["nodes"][1:] == original["flow"]["nodes"], "Every other step is saved as it was."
    assert payload["definition_revision"] == original["definition_revision"]


def test_keyboard_reaches_steps_moves_them_and_escape_backs_out(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record()
    editor, builder = open_builder(ui, PLAIN_ID)
    steps = ["step-1", "step-2", "step-3"]
    box(builder, "step-2").focus()
    ui.page.keyboard.press("Enter")
    settings = builder.get_by_role("complementary", name="Step settings", exact=True)
    expect(settings).to_be_visible()
    actions = builder.get_by_role("toolbar", name="Actions for Step 2", exact=True)
    actions.get_by_role("button", name="Run earlier", exact=True).focus()
    ui.page.keyboard.press("Enter")
    ui.page.wait_for_timeout(400)
    assert order(builder, steps) == ["step-2", "step-1", "step-3"]
    ui.page.keyboard.press("Escape")
    expect(settings).to_have_count(0)
    expect(builder).to_be_visible()
    ui.page.keyboard.press("Escape")
    expect(builder).to_have_count(0)
    expect(editor).to_be_visible()


def test_a_phone_shows_the_steps_and_opens_settings_over_them(authoring_ui):
    ui = authoring_ui
    ui.personal_workflows[PLAIN_ID] = plain_record()
    _editor, builder = open_builder(ui, PLAIN_ID, width=390, height=844)
    builder.get_by_role("radio", name="Top to bottom", exact=True).click()
    ui.page.wait_for_timeout(400)
    centres = [middle(box(builder, step_id))[1] for step_id in ("step-1", "step-2", "step-3")]
    assert centres == sorted(centres)
    box(builder, "step-1").click()
    settings = builder.get_by_role("complementary", name="Step settings", exact=True)
    expect(settings).to_be_visible()
    assert settings.bounding_box()["width"] >= 380
    assert ui.page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    settings.get_by_role("button", name="Close settings", exact=True).click()
    expect(settings).to_have_count(0)


def test_a_server_without_the_structured_format_offers_a_plain_list(authoring_ui):
    ui = authoring_ui
    serve = ui._options
    ui._options = lambda group: {**serve(group), "supported_definition_versions": [1, 2]}
    ui.personal_workflows[PLAIN_ID] = plain_record()
    editor, builder = open_builder(ui, PLAIN_ID)
    palette = builder.get_by_role("region", name="Add a step", exact=True)
    expect(palette.get_by_role("button")).to_have_count(1)
    expect(palette.get_by_role("button", name="Task", exact=True)).to_be_visible()
    box(builder, "builder:finish").click()
    settings = builder.get_by_role("complementary", name="Step settings", exact=True)
    expect(settings).to_contain_text("This workflow returns the result of its last task.")
    expect(settings.get_by_role("button", name="Turn on detailed settings", exact=True)).to_have_count(0)
    add_button(builder, "Step 1").click()
    expect(builder.get_by_role("menu", name="Add a step", exact=True).get_by_role("menuitem")).to_have_count(1)
    builder.get_by_role("menuitem").click()
    settings.get_by_label("Task name", exact=True).fill("Check the first part")
    settings.get_by_label("Instructions", exact=True).fill("Check the first part.")
    payload = save(ui, editor, builder)
    assert payload["definition_version"] == 2 and "flow" not in payload
    assert [task["name"] for task in payload["tasks"]][:2] == ["Step 1", "Check the first part"]
