# test_workspace_agent_setup_reads.py
"""Workspace selection and store reads before constructing an agent.

Version: 1.0.431
Implemented in: 1.0.431
"""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask, g

from test_support.agent_delegation import execute_functions


def workspace_loader():
    namespace = {
        "Kernel": object,
        "SecretReturnType": SimpleNamespace(NAME="name"),
        "_get_governed_personal_plugin_manifests": Mock(return_value=[]),
        "_get_governed_global_plugin_manifests": Mock(return_value=[]),
        "logging": logging,
        "log_event": Mock(),
        "debug_print": Mock(),
        "get_user_settings": Mock(return_value={"settings": {"selected_agent": {"name": "A"}}}),
        "get_personal_agents": Mock(side_effect=lambda user: [{"name": "A", "id": "personal"}]),
        "get_global_agents": Mock(side_effect=lambda: [{"name": "A", "id": "global"}]),
        "get_optional_active_group": Mock(return_value=None),
        "assert_group_role": Mock(),
        "get_group_agent": Mock(return_value={"name": "A", "id": "group"}),
        "ensure_agents_migration_complete": Mock(),
        "ensure_actions_migration_complete": Mock(),
        "load_agent_core_plugins": Mock(),
        "load_core_plugins_only": Mock(),
        "load_single_agent_for_kernel": Mock(return_value=("kernel", {"A": object()})),
        "print": Mock(),
    }
    execute_functions("functions_agent_scope.py", {
        "find_agent_by_scope", "is_selected_agent_scope_enabled", "are_global_agents_available",
    }, namespace)
    execute_functions("semantic_kernel_loader.py", {"load_user_semantic_kernel"}, namespace)
    return namespace


@pytest.mark.parametrize("merge,scope", [
    (False, "personal"), (True, "personal"), (True, "global"), (False, "group"), (True, "group"),
])
def test_selection_reads_settings_once_without_prefetching_actions(merge, scope):
    ns = workspace_loader()
    settings = {
        "per_user_semantic_kernel": True, "allow_user_agents": True, "allow_group_agents": True,
        "merge_global_semantic_kernel_with_workspace": merge,
    }
    with Flask(__name__).test_request_context():
        if scope == "global":
            g.request_agent_info = {"name": "A", "is_global": True}
        if scope == "group":
            g.conversation_group_id = "team"
            g.request_agent_info = {"name": "A", "is_group": True}
        ns["load_user_semantic_kernel"]("kernel", settings, "user", None)
    ns["get_user_settings"].assert_called_once_with("user")
    ns["ensure_actions_migration_complete"].assert_called_once_with("user")
    ns["load_agent_core_plugins"].assert_called_once()
    ns["_get_governed_personal_plugin_manifests"].assert_not_called()
    ns["_get_governed_global_plugin_manifests"].assert_not_called()
    loaded = ns["load_single_agent_for_kernel"].call_args
    assert loaded.args[1]["id"] == scope
    if scope == "group":
        ns["assert_group_role"].assert_called_once()
        assert loaded.kwargs["group_scope_id"] == "team"


def test_no_agent_does_not_start_action_setup():
    ns = workspace_loader()
    ns["get_user_settings"].return_value = {"settings": {}}
    with Flask(__name__).test_request_context():
        assert ns["load_user_semantic_kernel"]("kernel", {}, "user", None) == ("kernel", None)
    ns["load_core_plugins_only"].assert_called_once()
    ns["ensure_actions_migration_complete"].assert_not_called()
    ns["load_single_agent_for_kernel"].assert_not_called()


def test_next_build_reads_its_own_selection():
    ns = workspace_loader()
    ns["get_user_settings"].side_effect = [
        {"settings": {"selected_agent": {"name": "A"}}},
        {"settings": {"selected_agent": {"name": "A", "is_global": True}}},
    ]
    settings = {"allow_user_agents": True, "merge_global_semantic_kernel_with_workspace": True}
    with Flask(__name__).test_request_context():
        for expected in ("personal", "global"):
            ns["load_user_semantic_kernel"]("kernel", settings, "user", None)
            assert ns["load_single_agent_for_kernel"].call_args.args[1]["id"] == expected
    assert ns["get_user_settings"].call_count == 2
