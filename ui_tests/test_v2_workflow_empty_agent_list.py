# test_v2_workflow_empty_agent_list.py
"""
Real-bundle check of the workflow editor when there are no agents to choose from (issue 2465).
Version: 1.0.426
Implemented in: 1.0.426

Uses the closed workflow API fixture. No workflow runs and no model calls are made. Set
SIMPLECHAT_EMPTY_AGENTS_SHOTS to a folder to save pictures of the editor there.
"""

import copy
import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

from ui_tests.fixtures.workflow_editor import connect_options, workflow_ui  # noqa: E402,F401
from ui_tests.fixtures.workflow_workbench import create_workflow  # noqa: E402
from ui_tests.test_v2_workflow_chat_controls import options as chat_options  # noqa: E402

# pytest finds this fixture by name; the reference shows static analysis that the import is used.
_CONNECT_OPTIONS_EXPORT = connect_options
pytestmark = pytest.mark.ui
SENTENCE = "You don't have any agents yet. Create one in your workspace and it will show up here."


def empty_options():
    values = copy.deepcopy(chat_options())
    values["agents"] = []
    values["agents_unavailable_reason"] = "no_workspace_agents"
    values["chat_execution"]["capabilities"] = [
        {"id": "web_search", "label": "Web search", "available": True},
        {"id": "agent_invoke", "label": "Agents", "available": False, "reason": "no_accessible_agents"},
        {"id": "url_fetch", "label": "Read a link", "available": False, "reason": "caller_access_required"},
        {"id": "deep_research", "label": "Deep research", "available": False, "reason": "feature_disabled"},
    ]
    return values


def picture(page, name):
    folder = os.environ.get("SIMPLECHAT_EMPTY_AGENTS_SHOTS")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.parametrize("width", [1440, 390])
def test_an_empty_agent_list_is_greyed_out_and_explained(workflow_ui, width):  # noqa: F811
    ui, page = workflow_ui, workflow_ui.page
    ui.editor_option_overrides = empty_options()
    ui.open("/workspace/workflows", width=width)
    editor = create_workflow(page)
    editor.get_by_label("Runner type", exact=True).select_option("agent")
    picker = editor.get_by_label("Agent", exact=True)
    expect(picker).to_be_disabled()
    expect(picker.locator("option")).to_have_text(["No agents available"])
    expect(picker).to_have_accessible_description(SENTENCE)
    picker.scroll_into_view_if_needed()
    picture(page, f"empty-agent-list-{width}")

    editor.get_by_label("Chat capabilities", exact=True).select_option("selected")
    choices = editor.get_by_role("group", name="Required capabilities and outputs")
    expect(choices).to_contain_text(SENTENCE)
    expect(choices).to_contain_text("An administrator hasn't given you access to this.")
    expect(choices).to_contain_text("An administrator has this turned off.")
    for code in ("no_accessible_agents", "caller_access_required", "feature_disabled"):
        expect(editor).not_to_contain_text(code)
    choices.scroll_into_view_if_needed()
    picture(page, f"unavailable-capabilities-{width}")


def test_the_picker_stays_open_when_there_are_agents(workflow_ui):  # noqa: F811
    ui, page = workflow_ui, workflow_ui.page
    ui.open("/workspace/workflows")
    editor = create_workflow(page)
    editor.get_by_label("Runner type", exact=True).select_option("agent")
    picker = editor.get_by_label("Agent", exact=True)
    expect(picker).to_be_enabled()
    expect(picker.locator("option").first).to_have_text("Select an agent")
