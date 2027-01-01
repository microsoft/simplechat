#!/usr/bin/env python3
# test_workflow_agent_list_rule.py
"""
Functional test for the agents a workflow offers, saves and runs (issue 2465).
Version: 1.0.426
Implemented in: 1.0.426

This test ensures that personal and group workflows offer the agents chat's rule allows, that a
save and a task runner accept exactly what the editor offers, that the governance policies apply
to both, that the loader can run a global agent while Workspace Mode is off, and that an empty
list always carries a reason the editor can explain.
"""

import ast
import builtins
import itertools
import sys
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))
sys.path.insert(0, str(ROOT / "functional_tests"))

from functions_agent_scope import (  # noqa: E402
    are_global_agents_available,
    filter_agents_by_governance,
    find_agent_by_scope,
    is_selected_agent_scope_enabled,
)

USER = "user-1"
GROUP = "group-1"
OWN = {"id": "own", "name": "own_agent"}
OFF = {"id": "off", "name": "off_agent", "is_enabled": False}
GLOBAL = {"id": "shared", "name": "shared_agent", "is_global": True}
SCOPES = ("personal", "group")


def settings(workspace_mode=False, merge=False, own=True, agents=True):
    return {
        "enable_semantic_kernel": agents,
        "per_user_semantic_kernel": workspace_mode,
        "merge_global_semantic_kernel_with_workspace": merge,
        "allow_user_agents": own,
        "allow_group_agents": own,
    }


def load(filename, names, namespace):
    """Compile real top-level functions with their dependencies supplied."""
    tree = ast.parse((APP_ROOT / filename).read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), filename, "exec"), namespace)
    return namespace


def governance(denied=()):
    """A governance decision that denies the given features or item ids."""
    def is_allowed(feature_key, user_id, item_entity_type=None, item_id=None):
        assert user_id == USER
        return feature_key not in denied and item_id not in denied

    return is_allowed


class Workflows:
    """One scope's real list, workflow-level save check and task-runner check."""

    def __init__(self, scope, denied=()):
        self.scope = scope
        common = {
            "are_global_agents_available": are_global_agents_available,
            "filter_agents_by_governance": filter_agents_by_governance,
            "is_governance_access_allowed": governance(denied),
            "get_global_agents": lambda: [dict(GLOBAL)],
            "get_personal_agents": lambda user_id: [dict(OWN), dict(OFF)],
            "get_group_agents": lambda group_id: [dict(OWN), dict(OFF)],
            "assert_group_role": lambda *args, **kwargs: "User",
            "GROUP_WORKFLOW_MEMBER_ROLES": ("Owner", "User"),
            "WORKFLOW_TASK_RUNNER_TYPES": {"inherit", "agent", "model"},
            "_normalize_text": lambda value, *args, **kwargs: str(value or "").strip(),
        }
        names = {"_build_selectable_agents", "_find_matching_agent", "_normalize_selected_agent"}
        if scope == "personal":
            self.names = load("functions_personal_workflows.py", names | {
                "normalize_personal_workflow_task_runner", "resolve_personal_workflow_agent_type",
            }, common)
            self.prefix = (USER,)
        else:
            self.names = load("functions_group_workflows.py", names | {
                "normalize_group_workflow_task_runner", "get_group_workflow_agent_options",
            }, common)
            self.prefix = (USER, GROUP)

    def reference(self, agent):
        is_global = bool(agent.get("is_global"))
        return {"id": agent["id"], "name": agent["name"], "is_global": is_global,
                "is_group": self.scope == "group" and not is_global}

    def offered(self, values):
        return [agent["id"] for agent in self.names["_build_selectable_agents"](*self.prefix, values)
                if agent.get("is_enabled", True)]

    def saves(self, agent, values):
        return self._accepts(lambda: self.names["_normalize_selected_agent"](
            *self.prefix, values, self.reference(agent)))

    def runs_task(self, agent, values):
        normalize = self.names[f"normalize_{self.scope}_workflow_task_runner"]
        return self._accepts(lambda: normalize(
            *self.prefix, {"type": "agent", "selected_agent": self.reference(agent)}, values))

    @staticmethod
    def _accepts(call):
        try:
            call()
        except ValueError:
            return False
        return True


@pytest.mark.parametrize("workspace_mode,merge,expected", [
    (False, False, True), (False, True, True), (True, False, False), (True, True, True),
])
def test_global_agents_follow_one_rule(workspace_mode, merge, expected):
    assert are_global_agents_available(settings(workspace_mode, merge)) is expected


@pytest.mark.parametrize("scope", SCOPES)
def test_the_list_a_save_and_a_task_runner_agree_in_every_combination(scope):
    workflows = Workflows(scope)
    for workspace_mode, merge, own in itertools.product((False, True), repeat=3):
        values = settings(workspace_mode, merge, own)
        expected = (["own"] if own else []) + (["shared"] if not workspace_mode or merge else [])
        assert workflows.offered(values) == expected, values
        for agent in (OWN, GLOBAL):
            offered = agent["id"] in expected
            assert workflows.saves(agent, values) is offered, (agent, values)
            assert workflows.runs_task(agent, values) is offered, (agent, values)


@pytest.mark.parametrize("scope", SCOPES)
def test_governance_policies_apply_to_the_list_the_save_and_the_task_runner(scope):
    feature = "governance_user_agents" if scope == "personal" else "governance_group_agents"
    for denied, blocked, kept in (("shared", GLOBAL, OWN), (feature, OWN, GLOBAL),
                                  ("governance_global_agents_usage", GLOBAL, OWN)):
        workflows = Workflows(scope, denied=(denied,))
        assert workflows.offered(settings()) == [kept["id"]]
        assert workflows.saves(kept, settings()) and workflows.runs_task(kept, settings())
        assert not workflows.saves(blocked, settings()) and not workflows.runs_task(blocked, settings())


def test_a_disabled_agent_is_never_offered_to_a_task_and_agents_off_offers_nothing():
    for scope in SCOPES:
        workflows = Workflows(scope)
        assert not workflows.runs_task(OFF, settings())
        assert not workflows.runs_task(GLOBAL, settings(agents=False))
    assert Workflows("group").names["get_group_workflow_agent_options"](USER, GROUP, settings(agents=False)) == []


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def run_loader(values, selected):
    """Run the real per-user loader up to the point it builds the agent it resolved."""
    tree = ast.parse((APP_ROOT / "semantic_kernel_loader.py").read_text(encoding="utf-8-sig"))
    node = next(item for item in tree.body
                if isinstance(item, ast.FunctionDef) and item.name == "load_user_semantic_kernel")
    names = {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}
    # Everything the function reaches is replaced except the selection rules under test.
    namespace = {name: MagicMock(name=name) for name in names if not hasattr(builtins, name)}
    loaded = []

    def build(kernel, agent_cfg, *args, **kwargs):
        loaded.append(agent_cfg)
        return kernel, {agent_cfg["name"]: object()}

    namespace.update({
        "Kernel": object, "g": g, "print": lambda *args, **kwargs: None,
        "are_global_agents_available": are_global_agents_available,
        "find_agent_by_scope": find_agent_by_scope,
        "is_selected_agent_scope_enabled": is_selected_agent_scope_enabled,
        "get_personal_agents": lambda *args, **kwargs: [dict(OWN)],
        "get_global_agents": lambda *args, **kwargs: [dict(GLOBAL)],
        "get_group_agents": lambda *args, **kwargs: [],
        "get_user_settings": lambda *args, **kwargs: {"settings": {}},
        "require_active_group": MagicMock(side_effect=ValueError("No active group")),
        "_get_governed_personal_plugin_manifests": lambda *args, **kwargs: [],
        "_get_governed_global_plugin_manifests": lambda *args, **kwargs: [],
        "load_single_agent_for_kernel": build,
    })
    exec(compile(ast.Module(body=[node], type_ignores=[]), "semantic_kernel_loader.py", "exec"), namespace)
    with Flask("workflow-agent-list").app_context():
        g.request_agent_info, g.force_enable_agents = dict(selected), True
        g.conversation_group_id = None
        namespace["load_user_semantic_kernel"](MagicMock(), values, USER, None)
    return [agent["id"] for agent in loaded]


@pytest.mark.parametrize("own", [True, False])
def test_the_loader_runs_a_global_agent_exactly_when_workflows_offer_it(own):
    selected = {"id": "shared", "name": "shared_agent", "is_global": True, "is_group": False}
    for workspace_mode, merge in itertools.product((False, True), repeat=2):
        values = settings(workspace_mode, merge, own)
        expected = ["shared"] if are_global_agents_available(values) else []
        assert run_loader(values, selected) == expected, values


def test_a_missing_personal_agent_is_not_replaced_by_the_default_global_agent():
    # With Workspace Mode off, global agents join the loader only for a workflow that chose one.
    values = {**settings(), "global_selected_agent": {"name": "shared_agent"}}
    assert run_loader(values, {"id": "gone", "name": "gone", "is_global": False}) == []
    assert run_loader(values, {"id": "own", "name": "own_agent", "is_global": False}) == ["own"]


# ---------------------------------------------------------------------------
# The reason for an empty list
# ---------------------------------------------------------------------------

@contextmanager
def creation_rules(denied=False):
    configured = load("functions_group_agent_policy.py", {"group_agents_configured"}, {})["group_agents_configured"]
    policy = ModuleType("functions_group_agent_policy")
    policy.group_agents_available = lambda user_id, values: (not denied and configured(values), None)
    rules = ModuleType("functions_governance")
    rules.is_governance_access_allowed = lambda *args, **kwargs: not denied
    with patch.dict(sys.modules, {policy.__name__: policy, rules.__name__: rules}):
        yield


@pytest.mark.parametrize("group_id", ["", GROUP])
def test_an_empty_list_says_who_can_fill_it(group_id):
    unavailable = load(
        "functions_workflow_editor.py", {"workflow_agents_unavailable_reason"}, {},
    )["workflow_agents_unavailable_reason"]

    def reason(values, denied=False):
        with creation_rules(denied):
            return unavailable(USER, values, group_id=group_id)

    assert reason(settings(agents=False)) == "agents_disabled"
    assert reason(settings(workspace_mode=True)) == "no_workspace_agents"
    # Nobody here can create an agent, so the editor must not suggest it.
    assert reason(settings(workspace_mode=True, own=False)) == "no_published_agents"
    assert reason(settings(workspace_mode=False)) == "no_published_agents"
    assert reason(settings(workspace_mode=True), denied=True) == "no_published_agents"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
