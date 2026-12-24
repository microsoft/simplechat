#!/usr/bin/env python3
# test_legal_hold.py
"""
Functional test for legal hold on group workspaces and the conversations it keeps.
Version: 1.0.461
Implemented in: 1.0.357

This test ensures that a hold keeps the conversations that used the group's documents, that the
check costs nothing while legal hold is off and refuses the delete when it can't be completed,
that placing a hold keeps the rest of the group and happens once, that the settings a hold needs
can't be turned off under it, and that every place that deletes conversation data either checks for
a hold or is a reviewed exception.
"""

import ast
import copy
import sys
import types
from pathlib import Path

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

SETTINGS = {"enable_legal_hold": True, "enable_workspace_conversation_usage_index": True}


class QueryContainer:
    """Answers a query with plain JSON values and records what was asked."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.error = None

    def query_items(self, **call):
        self.calls.append(call)
        if self.error:
            raise self.error
        return iter(self.answer({entry["name"]: entry["value"] for entry in call.get("parameters") or []}))


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(settings=dict(SETTINGS), usage=[], logs=[])
    state.groups = {
        "held": {"id": "held", "name": "Case", "users": [{"userId": "u1"}], "_etag": "1",
                 "lifecycle": {"hold": {"active": True}, "kept": "yes"}},
        "free": {"id": "free", "name": "Team", "users": [{"userId": "u2"}], "_etag": "1", "lifecycle": {"kept": "yes"}},
    }
    state.group_container = QueryContainer(lambda _: [
        key for key, group in state.groups.items() if group.get("lifecycle", {}).get("hold", {}).get("active") is True
    ])
    state.usage_container = QueryContainer(lambda values: [
        row["id"] for row in state.usage
        if row["conversation_id"] in values["@conversation_ids"] and row["scope_key"] in values["@scope_keys"]
    ][:1])

    def update_group(group_id, apply_changes, *, cache_reason):
        if group_id not in state.groups:
            return None
        state.groups[group_id] = apply_changes(copy.deepcopy(state.groups[group_id]))
        return CosmosDict(dict(state.groups[group_id]), response_headers={})

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    module("config", cosmos_groups_container=state.group_container,
           cosmos_workspace_conversation_usage_container=state.usage_container)
    module("functions_appinsights", log_event=lambda *args, **kwargs: state.logs.append((args, kwargs)))
    module("functions_group", update_group_document_with_etag_guard=update_group)
    module("functions_settings", get_settings=lambda: state.settings)
    for name in ("functions_legal_hold", "functions_workspace_conversation_usage", "public_errors"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    import functions_legal_hold
    state.hold = functions_legal_hold
    yield state
    for name in ("functions_legal_hold", "functions_workspace_conversation_usage", "public_errors"):
        sys.modules.pop(name, None)


def use(world, conversation_id, group_id="held"):
    world.usage.append({"id": f"{group_id}:{conversation_id}", "conversation_id": conversation_id,
                        "scope_key": f"group:{group_id}"})


@pytest.mark.parametrize("conversation", [
    {"id": "used"},
    {"id": "hidden", "collaboration_conversation_id": "used"},
    {"id": "shared", "source_conversation_id": "used"},
    {"id": "shared", "legacy_source_conversation_id": "used"},
    {"id": "new", "group_id": "held"},
    {"id": "new", "scope": {"group_id": "held"}},
    {"id": "new", "context": [{"scope": "group", "id": "held", "type": "secondary"}]},
])
def test_a_conversation_of_a_held_group_is_kept(world, conversation):
    use(world, "used")
    with pytest.raises(world.hold.ConversationHeldError) as refused:
        world.hold.assert_conversation_deletable(conversation)
    assert refused.value.status_code == 409 and isinstance(refused.value, PermissionError)
    # The person may be the subject of the matter, so the refusal names no group and no hold.
    assert "hold" not in str(refused.value).lower() and "case" not in str(refused.value).lower()


@pytest.mark.parametrize("conversation", [
    {"id": "other"}, {"id": "used", "group_id": "free"},
    {"id": "other", "context": [{"scope": "public", "id": "held"}, "junk"], "scope": "junk"},
])
def test_other_conversations_can_be_deleted(world, conversation):
    use(world, "used", "free")
    world.hold.assert_conversation_deletable(conversation)


def test_nothing_is_read_while_legal_hold_is_off_or_no_group_is_held(world):
    use(world, "used")
    world.settings["enable_legal_hold"] = False
    world.hold.assert_conversation_deletable({"id": "used"})
    assert not world.group_container.calls and not world.usage_container.calls
    world.settings["enable_legal_hold"] = True
    world.groups["held"]["lifecycle"]["hold"]["active"] = False
    world.hold.assert_conversation_deletable({"id": "used"})
    assert len(world.group_container.calls) == 1 and not world.usage_container.calls


@pytest.mark.parametrize("container", ["group_container", "usage_container"])
def test_a_check_that_fails_refuses_the_delete(world, container):
    getattr(world, container).error = ResourceNotFoundError("AccountKey=secret")
    with pytest.raises(world.hold.LegalHoldUnavailableError) as refused:
        world.hold.assert_conversation_deletable({"id": "used"})
    assert refused.value.status_code == 503 and "secret" not in str(refused.value)
    assert world.logs


def place(world, group_id="free", **values):
    return world.hold.place_legal_hold(group_id, **{
        "user_id": "u2", "user_email": "a@example.test", "user_name": "Ana", "reason": " Audit ", "case_number": "7", **values,
    })


def test_placing_a_hold_keeps_the_rest_of_the_group_and_holds_at_once(world):
    use(world, "used", "free")
    hold = place(world)
    stored = world.groups["free"]
    assert stored["lifecycle"] == {"kept": "yes", "hold": hold} and stored["users"] == [{"userId": "u2"}]
    assert hold["reason"] == "Audit" and hold["placed_by"]["display_name"] == "Ana" and hold["placed_at"]
    with pytest.raises(world.hold.ConversationHeldError):
        world.hold.assert_conversation_deletable({"id": "used"})
    with pytest.raises(world.hold.LegalHoldConflictError):
        place(world)
    assert world.groups["free"]["lifecycle"]["hold"] == hold


def test_a_hold_needs_a_reason_a_group_and_its_settings(world):
    for reason in ("", "   ", None, "x" * 1001):
        with pytest.raises(world.hold.PublicValueError):
            place(world, reason=reason)
    with pytest.raises(world.hold.PublicLookupError):
        place(world, "missing")
    for name in SETTINGS:
        world.settings = {**SETTINGS, name: False}
        with pytest.raises(world.hold.PublicPermissionError):
            place(world)
    assert "hold" not in world.groups["free"]["lifecycle"]


@pytest.mark.parametrize("name", list(SETTINGS))
def test_settings_a_hold_needs_cannot_be_turned_off_under_it(world, name):
    updates = {name: False, "enable_legal_hold": False} if name != "enable_legal_hold" else {name: False}
    assert name in world.hold.legal_hold_setting_errors(updates, SETTINGS)
    world.group_container.error = ResourceNotFoundError("down")
    assert name in world.hold.legal_hold_setting_errors(updates, SETTINGS)
    world.group_container.error = None
    world.groups["held"]["lifecycle"]["hold"]["active"] = False
    assert world.hold.legal_hold_setting_errors(updates, SETTINGS) == {}


def test_other_settings_saves_are_untouched(world):
    world.group_container.error = ResourceNotFoundError("down")
    assert world.hold.legal_hold_setting_errors({"app_title": "x"}, SETTINGS) == {}
    assert world.hold.legal_hold_setting_errors({"app_title": "x"}, {}) == {}
    assert "enable_legal_hold" in world.hold.legal_hold_setting_errors({"enable_legal_hold": True}, {})
    assert "enable_legal_hold" in world.hold.legal_hold_setting_errors(
        {"enable_workspace_conversation_usage_index": False}, SETTINGS,
    )


def test_the_admin_save_refuses_to_turn_protection_off_under_a_hold(world, monkeypatch):
    check = world.hold.legal_hold_setting_errors
    # The harness imports the real application modules, so the stand-ins go first.
    monkeypatch.undo()
    from test_content_screening_admin_settings_fix import invoke, patch_handler
    namespace = patch_handler(dict(SETTINGS))
    namespace["legal_hold_setting_errors"] = lambda updates, current: check(updates, current)
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(cosmos_groups_container=world.group_container))
    payload, status = invoke(namespace, {"enable_legal_hold": False})
    assert status == 400 and "legal hold" in payload["field_errors"]["enable_legal_hold"]
    namespace["update_settings"].assert_not_called()
    world.groups["held"]["lifecycle"]["hold"]["active"] = False
    assert invoke(namespace, {"enable_legal_hold": False})[1] == 200


# Every function that deletes a conversation or message record. A new one fails this test until it
# checks for a hold ("checked"), is only reached through one that does, or removes work the
# application did not finish. Only a delete of a whole conversation ("checked, whole") may use the
# check that allows it once a legal workspace has its own copy.
DELETES = {
    ("route_backend_conversations.py", "delete_conversation"): "checked, whole",
    ("route_backend_conversations.py", "delete_multiple_conversations"): "checked, whole",
    ("route_backend_conversations.py", "delete_message"): "checked",
    ("functions_collaboration.py", "delete_collaboration_message"): "checked",
    ("functions_retention_policy.py", "_delete_standard_conversation_for_retention"): "checked, whole",
    ("functions_collaboration.py", "_delete_item_if_present"): "reached through _delete_collaboration_conversation_records",
    ("functions_orchestration_backing_deletion.py", "delete_orchestration_backing"):
        "reached through _delete_collaboration_conversation_records",
    ("functions_simplechat_operations.py", "_cleanup_failed_fork"): "unfinished copy",
    ("functions_simplechat_operations.py", "delete_generated_chat_artifact_for_user"): "canceled answer",
    ("functions_simplechat_operations.py", "delete_staged_orchestration_chat_artifact_for_user"): "abandoned output",
    # Skips the output a run kept, unless its conversation was already deleted.
    ("functions_orchestration_artifacts.py", "cleanup"): "abandoned output",
    ("functions_orchestration_recovery.py", "_delete_artifact_records"): "records a saved answer does not name",
    ("route_backend_chats.py", "*"): "canceled or refused answer",
    ("route_backend_control_center.py", "*"): "whole group deletion, blocked with the group's documents",
}
RECORDS = ("messages_container", "message_container", "conversations_container", "conversation_container")


CONVERSATION_MODULES = {name for name, _ in DELETES}


def _enclosing_deletes(tree, any_container):
    found = []

    def visit(node, owner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "delete_item":
            receiver = ast.unparse(node.func.value)
            if receiver.endswith(RECORDS) or any_container and receiver == "container":
                found.append(owner)
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(tree, None)
    return found


def test_every_delete_of_conversation_data_is_decided():
    seen, undecided = set(), []
    for path in sorted(APP.glob("*.py")):
        source = path.read_text(encoding="utf-8-sig")
        if "delete_item" not in source:
            continue
        for owner in _enclosing_deletes(ast.parse(source), path.name in CONVERSATION_MODULES):
            key = (path.name, owner.name)
            key = key if key in DELETES else (path.name, "*")
            if key not in DELETES:
                undecided.append((path.name, owner.name))
                continue
            seen.add(key)
            check = {"checked": "deletable", "checked, whole": "removable"}.get(DELETES[key])
            for name in ("deletable", "removable") if check else ():
                assert (f"assert_conversation_{name}(" in ast.unparse(owner)) == (name == check), f"{key}: wrong check"
    assert not undecided, f"Decide whether a legal hold must stop these deletes: {undecided}"
    assert seen == set(DELETES), f"No longer deletes anything: {set(DELETES) - seen}"
    records = (APP / "functions_collaboration.py").read_text(encoding="utf-8-sig")
    core = next(node for node in ast.parse(records).body if getattr(node, "name", "") == "_delete_collaboration_conversation_records")
    lines = {}
    for node in ast.walk(core):
        if isinstance(node, ast.Call):
            lines.setdefault(ast.unparse(node.func), node.lineno)
    for later in ("_cancel_collaboration_pending_deliveries", "delete_orchestration_backing", "_delete_item_if_present"):
        assert lines["assert_conversation_removable"] < lines[later]


def test_participants_are_not_told_a_held_conversation_is_gone():
    source = (APP / "route_backend_collaboration.py").read_text(encoding="utf-8-sig")
    route = source[source.index("def collaboration_delete_action_api("):]
    assert route.index("assert_conversation_removable(") < route.index("'collaboration.deleted'")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
