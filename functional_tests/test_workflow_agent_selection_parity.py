# functional_tests/test_workflow_agent_selection_parity.py
"""Regression tests for workflow agent selection matching chat rules (#2465)."""

from __future__ import annotations

import ast
import pathlib
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
PERSONAL_PATH = REPO_ROOT / "application" / "single_app" / "functions_personal_workflows.py"
GROUP_PATH = REPO_ROOT / "application" / "single_app" / "functions_group_workflows.py"
EDITOR_PATH = REPO_ROOT / "application" / "single_app" / "functions_workflow_editor.py"
PICKER_PATH = (
    REPO_ROOT / "application" / "v2_ui" / "src" / "components" / "workflows" / "WorkflowTaskFields.tsx"
)
CHAT_FIELDS_PATH = (
    REPO_ROOT
    / "application"
    / "v2_ui"
    / "src"
    / "components"
    / "workflows"
    / "WorkflowChatExecutionFields.tsx"
)


def _load_function(path: pathlib.Path, name: str, namespace: dict):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    func = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name
    )
    module = ast.Module(body=[func], type_ignores=[])
    exec(compile(module, filename=str(path), mode="exec"), namespace)
    return namespace[name]


class TestWorkflowAgentSelectionParity(unittest.TestCase):
    def setUp(self):
        self.personal_agents = [{"id": "p1", "name": "personal_helper"}]
        self.group_agents = [{"id": "g1", "name": "group_helper"}]
        self.global_agents = [{"id": "gl1", "name": "global_researcher"}]

        self.personal_fn = _load_function(
            PERSONAL_PATH,
            "_build_selectable_agents",
            {
                "get_personal_agents": lambda _user_id: list(self.personal_agents),
                "get_global_agents": lambda: list(self.global_agents),
            },
        )
        self.group_fn = _load_function(
            GROUP_PATH,
            "_build_selectable_agents",
            {
                "get_group_agents": lambda _group_id: list(self.group_agents),
                "get_global_agents": lambda: list(self.global_agents),
            },
        )

    def test_workspace_mode_off_includes_global_agents_even_when_workspace_agents_disabled(self):
        settings = {
            "enable_semantic_kernel": True,
            "per_user_semantic_kernel": False,
            "merge_global_semantic_kernel_with_workspace": False,
            "allow_user_agents": False,
            "allow_group_agents": False,
        }
        personal = self.personal_fn("u1", settings)
        group = self.group_fn("grp1", settings)
        self.assertEqual([a["id"] for a in personal], ["gl1"])
        self.assertTrue(personal[0]["is_global"])
        self.assertEqual([a["id"] for a in group], ["gl1"])
        self.assertTrue(group[0]["is_global"])

    def test_workspace_mode_on_with_merge_includes_workspace_and_global_agents(self):
        settings = {
            "enable_semantic_kernel": True,
            "per_user_semantic_kernel": True,
            "merge_global_semantic_kernel_with_workspace": True,
            "allow_user_agents": True,
            "allow_group_agents": True,
        }
        self.assertEqual([a["id"] for a in self.personal_fn("u1", settings)], ["p1", "gl1"])
        self.assertEqual([a["id"] for a in self.group_fn("grp1", settings)], ["g1", "gl1"])

    def test_workspace_mode_on_without_merge_hides_global_agents(self):
        settings = {
            "enable_semantic_kernel": True,
            "per_user_semantic_kernel": True,
            "merge_global_semantic_kernel_with_workspace": False,
            "allow_user_agents": True,
            "allow_group_agents": True,
        }
        self.assertEqual([a["id"] for a in self.personal_fn("u1", settings)], ["p1"])
        self.assertEqual([a["id"] for a in self.group_fn("grp1", settings)], ["g1"])

    def test_workspace_mode_on_with_merge_still_returns_global_when_workspace_agents_disallowed(self):
        settings = {
            "enable_semantic_kernel": True,
            "per_user_semantic_kernel": True,
            "merge_global_semantic_kernel_with_workspace": True,
            "allow_user_agents": False,
            "allow_group_agents": False,
        }
        self.assertEqual([a["id"] for a in self.personal_fn("u1", settings)], ["gl1"])
        self.assertEqual([a["id"] for a in self.group_fn("grp1", settings)], ["gl1"])

    def test_editor_options_does_not_gate_whole_list_on_workspace_agent_flags(self):
        source = EDITOR_PATH.read_text(encoding="utf-8")
        self.assertNotIn('settings.get("enable_semantic_kernel") and settings.get("allow_group_agents")', source)
        self.assertNotIn('settings.get("enable_semantic_kernel") and settings.get("allow_user_agents")', source)

    def test_v2_ui_explains_empty_agent_list_and_no_accessible_agents(self):
        picker = PICKER_PATH.read_text(encoding="utf-8")
        chat_fields = CHAT_FIELDS_PATH.read_text(encoding="utf-8")
        self.assertIn("options.agents.length === 0", picker)
        self.assertIn("No agents are available in this workspace", picker)
        self.assertIn("choice.reason === 'no_accessible_agents'", chat_fields)


if __name__ == "__main__":
    unittest.main()
