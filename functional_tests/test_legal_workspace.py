#!/usr/bin/env python3
# test_legal_workspace.py
"""
Functional test for creating a legal workspace.
Version: 1.0.479
Implemented in: 1.0.402

This test ensures that a legal workspace is saved once, already legal and already on a hold in the
shape legal hold itself writes; that nothing is created when the feature, legal hold, conversation
recording or the required app role is missing; that a standard group is stored exactly as before;
that only a group's members are told it is a legal workspace; that the setting can't be on without
the settings it needs; that an archive package copies all of its legal fields; and that no module that reads conversations reads the workspace type.
"""

import ast
import importlib
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

from test_support.group_directory_harness import group_directory_environment

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

import functions_legal_workspace_policy as policy  # noqa: E402

LEGAL_SETTINGS = {
    "enable_legal_workspaces": True, "enable_legal_hold": True, "enable_workspace_conversation_usage_index": True,
}
LEGAL_FIELDS = {"workspace_type", "lifecycle"}

# Every module that knows about legal workspaces, and what it does with it. In a legal workspace the
# case team may read conversations, but only from its own copy, only from after it became legal and only
# once members were told: functions_case_reading_policy decides, and test_case_reading tests it. A module
# added here has to say what it uses the type for, and one that reads conversations has to use that rule.
TYPE_READERS = {
    "functions_legal_workspace_policy.py": "defines the type and who may create one",
    "functions_legal_workspace.py": "creates one",
    "functions_group_directory_policy.py": "the hint that offers creating one",
    "functions_group_directory.py": "creates one on request and names the type to members",
    "functions_legal_hold.py": "refuses to release its hold",
    "functions_case_details.py": "case details exist only for one; reads the group alone",
    "functions_control_center_groups.py": "shows and filters the case fields to administrators",
    "functions_workspace_agreement_policy.py": "always gives one an agreement; decides from the group alone",
    "functions_workspace_agreement_settings.py": "keeps its agreement on and offers the standard text; reads the group alone",
    "functions_workspace_context.py": "offers the case details and names the type on the workspace page",
    "functions_case_record_policy.py": "decides which groups keep a copy of the conversations that use them",
    "functions_case_conversation_search.py": "says why a standard workspace was not searched; reads the group alone",
    "functions_case_records.py": "makes that copy, from when the group became legal, and hands it to functions_case_reading",
    "functions_workspace_archive_state.py": "keeps the case status in step with the group's archive; reads the group alone",
    "route_backend_v2.py": "refuses the setting without the settings it needs",
}


@pytest.fixture(scope="module")
def module_env():
    with group_directory_environment() as env:
        yield env


@pytest.fixture
def env(module_env):
    module_env.reset()
    module_env.legal_workspaces.clear()
    module_env.settings.update(LEGAL_SETTINGS)
    module_env.as_user("outsider-1")
    yield module_env
    module_env.reset()


def create_legal(env, **extra):
    return env.create({"name": "Case 12", "description": "Fraud", "workspace_type": "legal", **extra})


# --- creating one -----------------------------------------------------------

def test_a_legal_workspace_is_saved_once_already_legal_and_on_hold(env):
    response = create_legal(env)
    assert response.status_code == 201, response.get_json()
    row = response.get_json()["group"]
    assert (row["name"], row["userRole"], row["workspace_type"]) == ("Case 12", "Owner", "legal")
    assert [call[0] for call in env.write_calls()] == ["create_item"]

    stored = env.stored_group(row["id"])
    creator = {"user_id": "outsider-1", "email": "oscar.outsider@example.test", "display_name": "Oscar Outsider"}
    since = stored["lifecycle"]["legal"]["since"]
    assert datetime.fromisoformat(since).tzinfo is not None
    assert stored["workspace_type"] == "legal"
    assert stored["lifecycle"]["legal"] == {"since": since, "origin": "created", "by": creator}
    assert stored["lifecycle"]["hold"] == {
        "active": True, "reason": "Legal workspace", "case_number": "", "placed_at": since,
        "placed_by": creator, "source": "legal_workspace",
    }
    assert policy.legal_since(stored) == since
    assert env.legal_workspaces == [{
        "group_id": row["id"], "group_name": "Case 12", "user_id": "outsider-1",
        "user_email": "oscar.outsider@example.test",
    }]
    assert [entry["notification_type"] for entry in env.notifications] == ["group_created"]


def test_the_hold_has_the_shape_legal_hold_writes_and_reads(env, monkeypatch):
    monkeypatch.delitem(sys.modules, "functions_legal_hold", raising=False)
    legal_hold = importlib.import_module("functions_legal_hold")
    try:
        env.seed_group("standard-1")
        placed = legal_hold.place_legal_hold(
            "standard-1", user_id="u", user_email="e", user_name="n", reason="Matter", case_number="7",
        )
        stored = env.stored_group(create_legal(env).get_json()["group"]["id"])
        hold = legal_hold.active_hold(stored)
        assert hold is not None
        assert set(placed) <= set(hold)
        assert set(placed["placed_by"]) == set(hold["placed_by"])
        assert {name: type(value) for name, value in placed.items()} == {name: type(hold[name]) for name in placed}
        # Legal hold's own refusal to place a second hold sees this one.
        with pytest.raises(legal_hold.LegalHoldConflictError):
            legal_hold.place_legal_hold(stored["id"], user_id="u", user_email="e", user_name="n", reason="Again")
        with pytest.raises(legal_hold.ItemHeldError):
            legal_hold.assert_group_deletable(stored["id"])
        assert legal_hold.hold_can_be_released(stored) is False
        assert legal_hold.hold_can_be_released(env.stored_group("standard-1")) is True
        assert policy.LEGAL_WORKSPACE_NEEDS == (
            legal_hold.LEGAL_HOLD_ENABLED_SETTING, legal_hold.USAGE_INDEX_ENABLED_SETTING,
        )
    finally:
        sys.modules.pop("functions_legal_hold", None)


def test_an_archive_package_copies_every_legal_field(env, monkeypatch):
    monkeypatch.delitem(sys.modules, "functions_workspace_archive", raising=False)
    archive = importlib.import_module("functions_workspace_archive")

    class Files(dict):
        json = dict.__setitem__

    def packaged(group):
        files = Files()
        monkeypatch.setattr(archive, "find_group_by_id", lambda _group_id: group)
        assert archive._write_workspace({}, {"group_id": group["id"]}, files, None)[0] == archive.OUTCOME_WRITTEN
        return files["workspace/group.json"], files["workspace/fields_not_copied.json"]

    try:
        legal = env.stored_group(create_legal(env).get_json()["group"]["id"])
        standard = env.stored_group(env.create({"name": "Team", "description": ""}).get_json()["group"]["id"])
        copied, left_out = packaged(legal)
        assert {name: copied[name] for name in LEGAL_FIELDS} == {name: legal[name] for name in LEGAL_FIELDS}
        # A field that only a legal workspace has must be copied, not just named as left out.
        assert left_out == packaged(standard)[1]
    finally:
        sys.modules.pop("functions_workspace_archive", None)


@pytest.mark.parametrize("settings,roles,code", [
    ({"enable_legal_workspaces": False}, ("User",), "legal_workspaces_disabled"),
    ({"enable_legal_workspaces": "true"}, ("User",), "legal_workspaces_disabled"),
    ({"enable_legal_hold": False}, ("User",), "legal_hold_required"),
    ({"enable_workspace_conversation_usage_index": False}, ("User",), "legal_hold_required"),
    ({"require_member_of_create_legal_workspace": True}, ("User", "Admin", "CreateGroups"),
     "create_legal_workspaces_role_required"),
    # The rules for creating any group still apply first.
    ({"enable_group_creation": False}, ("User", "CreateLegalWorkspaces"), "group_creation_disabled"),
    ({"require_member_of_create_group": True}, ("User", "CreateLegalWorkspaces"), "create_groups_role_required"),
])
def test_a_refused_legal_workspace_creates_nothing(env, settings, roles, code):
    env.settings.update(settings)
    env.as_user("outsider-1", roles=roles)
    response = create_legal(env)
    assert (response.status_code, response.get_json()["error_code"]) == (403, code)
    assert env.write_calls() == [] and env.notifications == [] and env.legal_workspaces == []
    assert env.directory().get_json()["group_directory"]["can_create_legal_workspace"] is False


def test_the_app_role_opens_narrowed_creation(env):
    env.settings["require_member_of_create_legal_workspace"] = True
    env.as_user("outsider-1", roles=("User", "CreateLegalWorkspaces"))
    assert env.directory().get_json()["group_directory"]["can_create_legal_workspace"] is True
    assert create_legal(env).status_code == 201


@pytest.mark.parametrize("value", ["Legal", "", None, True, ["legal"], "public"])
def test_an_unknown_type_is_refused_rather_than_made_standard(env, value):
    response = create_legal(env, workspace_type=value)
    assert (response.status_code, response.get_json()) == (400, {
        "error": "The workspace type must be standard or legal.", "error_code": "invalid_request",
    })
    assert env.write_calls() == []


@pytest.mark.parametrize("body", [{}, {"workspace_type": "standard"}])
def test_a_standard_group_is_stored_without_the_new_fields(env, body):
    response = env.create({"name": "Team", **body})
    row = response.get_json()["group"]
    assert row["workspace_type"] == "standard"
    assert not LEGAL_FIELDS & set(env.stored_group(row["id"]))
    assert env.legal_workspaces == []


def test_the_classic_create_route_can_not_make_one(env):
    response = env.call("POST", "/api/groups", {"name": "Classic", "description": "", "workspace_type": "legal"})
    assert response.status_code == 201
    assert not LEGAL_FIELDS & set(env.stored_group(response.get_json()["id"]))


def test_type_fields_never_replace_what_every_group_has(env, monkeypatch):
    monkeypatch.setattr(env.modules.group.functions_authentication, "get_current_user_info", lambda: {
        "userId": "outsider-1", "email": "e", "displayName": "n",
    })
    group = env.modules.group.create_group("Kept", "", {"id": "forced", "owner": {}, "users": [], "extra": 1})
    assert group["id"] != "forced" and group["owner"]["id"] == "outsider-1" and group["extra"] == 1


# --- who is told ------------------------------------------------------------

def test_only_members_are_told_a_group_is_a_legal_workspace(env):
    env.seed_group("case", "Case", pending=("applicant-1",), workspace_type="legal")
    env.seed_group("team", "Team")
    for caller in ("owner-1", "admin-1", "manager-1", "member-1"):
        env.as_user(caller)
        types = {row["id"]: row["workspace_type"] for row in env.directory().get_json()["groups"]}
        assert types == {"case": "legal", "team": "standard"}
    for caller in ("applicant-1", "outsider-1"):
        env.as_user(caller)
        response = env.directory()
        assert all("workspace_type" not in row for row in response.get_json()["groups"])
        assert '"legal"' not in response.get_data(as_text=True)


# --- the policy -------------------------------------------------------------

@pytest.mark.parametrize("group", [None, {}, {"workspace_type": None}, {"workspace_type": "LEGAL"},
                                   {"lifecycle": {"legal": {"since": "2026-12-22T00:00:00+00:00"}}}])
def test_anything_but_the_exact_type_is_standard(group):
    assert policy.workspace_type(group) == "standard"
    assert not policy.is_legal_workspace(group)
    assert policy.legal_since(group) is None


@pytest.mark.parametrize("lifecycle", [None, {}, {"legal": None}, {"legal": {}}, {"legal": {"since": "soon"}},
                                       {"legal": {"since": 5}}, {"legal": {"since": "2026-12-22T00:00:00"}}])
def test_a_start_that_can_not_be_read_is_none(lifecycle):
    group = {"workspace_type": "legal", "lifecycle": lifecycle}
    assert policy.is_legal_workspace(group) and policy.legal_since(group) is None


@pytest.mark.parametrize("updates,current,fields", [
    ({"enable_legal_workspaces": True}, {}, {"enable_legal_workspaces"}),
    ({"enable_legal_workspaces": True}, {"enable_legal_hold": True}, {"enable_legal_workspaces"}),
    (dict(LEGAL_SETTINGS), {}, set()),
    ({"enable_legal_hold": False}, LEGAL_SETTINGS, {"enable_legal_hold"}),
    ({"enable_workspace_conversation_usage_index": False}, LEGAL_SETTINGS,
     {"enable_workspace_conversation_usage_index"}),
    ({"enable_legal_hold": False, "enable_legal_workspaces": False}, LEGAL_SETTINGS, set()),
    ({"enable_legal_hold": False}, {"enable_legal_hold": True}, set()),
    # A save about something else is not blocked by it.
    ({"app_title": "x"}, {"enable_legal_workspaces": True}, set()),
])
def test_the_setting_can_not_be_on_without_what_it_needs(updates, current, fields):
    assert set(policy.legal_workspace_setting_errors(updates, current)) == fields


def test_both_settings_are_off_by_default_and_declared():
    source = (APP / "functions_settings.py").read_text(encoding="utf-8")
    fields = (APP / "admin_settings_fields.py").read_text(encoding="utf-8")
    for key in (policy.LEGAL_WORKSPACES_ENABLED_SETTING, policy.LEGAL_WORKSPACE_CREATORS_SETTING):
        assert re.search(rf"'{key}': False,", source)
        assert f'"key": "{key}"' in fields


# --- privacy ----------------------------------------------------------------

def _reads_the_type(path):
    source = path.read_text(encoding="utf-8")
    if "functions_legal_workspace" not in source and "lifecycle.legal" not in source:
        return False
    if "c.lifecycle.legal" in source:
        return True
    return path.name.startswith("functions_legal_workspace") or any(
        (isinstance(node, ast.ImportFrom) and str(node.module or "").startswith("functions_legal_workspace"))
        or (isinstance(node, ast.Import) and any(name.name.startswith("functions_legal_workspace") for name in node.names))
        for node in ast.walk(ast.parse(source))
    )


def test_no_module_that_reads_conversations_reads_the_workspace_type():
    found = {path.name for path in APP.rglob("*.py") if _reads_the_type(path)}
    assert found == set(TYPE_READERS), (
        "Decide what each new reader does with a legal workspace, and record it in TYPE_READERS: "
        f"{sorted(found ^ set(TYPE_READERS))}"
    )
    # The two readers that could touch conversations don't: they hold no conversation container.
    for name in ("functions_legal_workspace.py", "functions_legal_workspace_policy.py",
                 "functions_group_directory.py", "functions_group_directory_policy.py"):
        assert "conversations_container" not in (APP / name).read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
