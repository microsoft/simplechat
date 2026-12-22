#!/usr/bin/env python3
# test_knowledge_graph_settings_resolver.py
"""
Functional test for the knowledge graph enablement resolver.
Version: 1.0.353
Implemented in: 1.0.353

This test ensures that ``is_knowledge_graph_enabled_for_scope`` is on only when the master
switch, the switch for the workspace type, the allowlist of groups, public workspaces or users
(while assignment is required) and
the owner's own toggle all say so, for every combination of them and all three scope types.
It also pins that a missing assignment setting counts as required, that an owner's record is
not read while administrators disallow the workspace, and that a failed read is raised.
"""

import importlib.util
import itertools
import json
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.agent_delegation import APP_ROOT, execute_functions, module_stub  # noqa: E402


GROUP = "5b6d0c5e-4f3a-4b8e-9d2c-1a7e3f9b2c41"
OTHER_GROUP = "d3b07384-d9a7-4f3b-8c2e-6f1a2b3c4d5e"
SCOPE_IDS = {"personal": "user-1", "group": GROUP, "public": "public-1"}
ALLOWLISTS = {
    "personal": ("knowledge_graph_allowed_user_ids", "user-other"),
    "group": ("knowledge_graph_allowed_group_ids", OTHER_GROUP),
    "public": ("knowledge_graph_allowed_public_workspace_ids", "public-other"),
}


class Environment:
    """The real resolver over in-memory workspace records."""

    def __init__(self):
        self.records = {scope: None for scope in SCOPE_IDS}
        self.reads = []
        self.settings = {}

    def read(self, scope, scope_id):
        self.reads.append((scope, scope_id))
        record = self.records[scope]
        if isinstance(record, Exception):
            raise record
        return record

    def set_owner_toggle(self, scope, enabled):
        if scope == "personal":
            self.records[scope] = {"id": "user-1", "settings": {"knowledge_graph_enabled": enabled}}
        else:
            self.records[scope] = {"id": SCOPE_IDS[scope], "knowledge_graph": {"enabled": enabled}}


@pytest.fixture
def env(monkeypatch):
    environment = Environment()
    monkeypatch.syspath_prepend(str(APP_ROOT))
    import functions_group_assignment_ids

    namespace = {
        "json": json,
        "normalize_group_workflow_allowed_group_ids":
            functions_group_assignment_ids.normalize_group_workflow_allowed_group_ids,
    }
    names = {
        "normalize_file_sync_allowed_public_workspace_ids",
        "normalize_knowledge_graph_allowed_group_ids",
        "normalize_knowledge_graph_allowed_public_workspace_ids",
        "normalize_knowledge_graph_allowed_user_ids",
    }
    execute_functions("functions_settings.py", names, namespace)
    snapshot_calls = environment.snapshot_calls = []

    def read_user_settings_snapshot(user_id, allow_cross_user=False):
        snapshot_calls.append(allow_cross_user)
        return environment.read("personal", user_id)

    monkeypatch.setitem(sys.modules, "functions_settings", module_stub(
        "functions_settings", get_settings=lambda: environment.settings,
        read_user_settings_snapshot=read_user_settings_snapshot, **{name: namespace[name] for name in names},
    ))
    monkeypatch.setitem(sys.modules, "functions_group", module_stub(
        "functions_group", find_group_by_id=lambda group_id: environment.read("group", group_id),
    ))
    monkeypatch.setitem(sys.modules, "functions_public_workspaces", module_stub(
        "functions_public_workspaces",
        find_public_workspace_by_id=lambda workspace_id: environment.read("public", workspace_id),
    ))
    spec = importlib.util.spec_from_file_location(
        "tested_knowledge_graph_settings", APP_ROOT / "functions_knowledge_graph_settings.py",
    )
    environment.module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(environment.module)
    return environment


def settings_for(scope, *, master, type_switch, required, listed):
    key, other = ALLOWLISTS[scope]
    # The other switch says the opposite, so using the wrong one fails.
    users, workspaces = (required, not required) if scope == "personal" else (not required, required)
    return {
        "enable_knowledge_graph": master,
        f"enable_knowledge_graph_{scope}": type_switch,
        "knowledge_graph_require_workspace_assignment": workspaces,
        "knowledge_graph_require_user_assignment": users,
        key: [other, SCOPE_IDS[scope]] if listed else [other],
    }


@pytest.mark.parametrize("scope", list(SCOPE_IDS))
@pytest.mark.parametrize("master,type_switch,required,listed,owner", list(itertools.product((True, False), repeat=5)))
def test_every_combination(env, scope, master, type_switch, required, listed, owner):
    env.set_owner_toggle(scope, owner)
    settings = settings_for(scope, master=master, type_switch=type_switch, required=required, listed=listed)
    allowed = master and type_switch and (not required or listed)

    assert env.module.is_knowledge_graph_allowed_for_scope(scope, SCOPE_IDS[scope], settings) is allowed
    assert env.reads == [], "The administrator's part never reads a workspace record"
    assert env.module.is_knowledge_graph_enabled_for_scope(scope, SCOPE_IDS[scope], settings) is (allowed and owner)
    assert env.reads == ([(scope, SCOPE_IDS[scope])] if allowed else [])


@pytest.mark.parametrize("scope", list(SCOPE_IDS))
def test_the_defaults_and_an_empty_document_leave_it_off(env, scope):
    env.set_owner_toggle(scope, True)
    assert env.module.is_knowledge_graph_enabled_for_scope(scope, SCOPE_IDS[scope], {}) is False
    assert env.module.is_knowledge_graph_enabled_for_scope(scope, SCOPE_IDS[scope]) is False


@pytest.mark.parametrize("scope", list(ALLOWLISTS))
def test_a_missing_assignment_setting_counts_as_required(env, scope):
    env.set_owner_toggle(scope, True)
    assert env.module.is_knowledge_graph_enabled_for_scope(
        scope, SCOPE_IDS[scope], {"enable_knowledge_graph": True, f"enable_knowledge_graph_{scope}": True},
    ) is False


def test_personal_needs_its_own_switch_even_with_the_master_on(env):
    env.set_owner_toggle("personal", True)
    assert env.module.is_knowledge_graph_enabled_for_scope("personal", "user-1", {
        "enable_knowledge_graph": True, "knowledge_graph_require_user_assignment": False,
    }) is False


def test_settings_are_loaded_when_none_are_given(env):
    env.set_owner_toggle("group", True)
    env.settings = settings_for("group", master=True, type_switch=True, required=True, listed=True)
    assert env.module.is_knowledge_graph_enabled_for_scope("group", GROUP) is True


@pytest.mark.parametrize("scope_type,scope_id", [
    ("legal", GROUP), ("", GROUP), (None, GROUP), ("group", ""), ("group", None), ("group", "   "), ("public", 7),
])
def test_an_unknown_scope_is_never_enabled(env, scope_type, scope_id):
    settings = {"enable_knowledge_graph": True, "knowledge_graph_require_workspace_assignment": False,
                "enable_knowledge_graph_legal": True}
    assert env.module.is_knowledge_graph_enabled_for_scope(scope_type, scope_id, settings) is False
    assert env.reads == []


@pytest.mark.parametrize("stored", [None, {}, {"knowledge_graph": None}, {"knowledge_graph": "yes"},
                                    {"knowledge_graph": {"enabled": "true"}}, {"knowledge_graph": {"enabled": 1}}])
def test_only_a_stored_true_turns_a_workspace_on(env, stored):
    env.records["group"] = stored
    settings = settings_for("group", master=True, type_switch=True, required=False, listed=False)
    assert env.module.is_knowledge_graph_enabled_for_scope("group", GROUP, settings) is False


def test_the_personal_read_works_without_a_signed_in_user(env):
    env.set_owner_toggle("personal", True)
    settings = settings_for("personal", master=True, type_switch=True, required=True, listed=True)
    assert env.module.is_knowledge_graph_enabled_for_scope("personal", "user-1", settings) is True
    assert env.snapshot_calls == [True]


@pytest.mark.parametrize("scope", list(SCOPE_IDS))
def test_a_failed_read_is_raised_not_reported_as_off(env, scope):
    env.records[scope] = RuntimeError("storage unavailable")
    settings = settings_for(scope, master=True, type_switch=True, required=False, listed=False)
    with pytest.raises(RuntimeError):
        env.module.is_knowledge_graph_enabled_for_scope(scope, SCOPE_IDS[scope], settings)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
