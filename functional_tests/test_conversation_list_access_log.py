#!/usr/bin/env python3
# test_conversation_list_access_log.py
"""
Functional test for the activity records of conversation list views and exports.
Version: 1.0.402
Implemented in: 1.0.356

This test ensures that reading or exporting the list of conversations that used a workspace writes
a complete activity record, that a failed write is reported to the caller so it can refuse the
read, that Control Center shows the record readably, and that a workspace's own feed names its
people but shows an administrator from outside the workspace as the system.
"""

import importlib
import sys
import types
from pathlib import Path

import pytest
from azure.cosmos._cosmos_responses import CosmosDict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_control_center_activity_display as display  # noqa: E402


class ActivityContainer:
    def __init__(self):
        self.items = []
        self.error = None

    def create_item(self, body):
        if self.error:
            raise self.error
        self.items.append(body)
        return CosmosDict(dict(body), response_headers={})


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(container=ActivityContainer(), logs=[])

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    module("config", cosmos_activity_logs_container=state.container)
    module("functions_appinsights", log_event=lambda *args, **kwargs: state.logs.append((args, kwargs)))
    module("functions_debug", debug_print=lambda *args, **kwargs: None)
    monkeypatch.delitem(sys.modules, "functions_activity_logging", raising=False)
    state.log = importlib.import_module("functions_activity_logging").log_conversation_list_access
    state.log_hold = sys.modules["functions_activity_logging"].log_legal_hold_placed
    state.log_release = sys.modules["functions_activity_logging"].log_legal_hold_released
    state.log_agreement = sys.modules["functions_activity_logging"].log_workspace_agreement_changed
    state.log_case = sys.modules["functions_activity_logging"].log_case_details_changed
    state.log_legal = sys.modules["functions_activity_logging"].log_legal_workspace_created
    state.log_archive = sys.modules["functions_activity_logging"].log_workspace_archive_event
    yield state
    sys.modules.pop("functions_activity_logging", None)


@pytest.mark.parametrize("scope_type, key", [
    ("group", "group_id"), ("public", "public_workspace_id"), ("personal", "personal_workspace_id"),
])
def test_a_read_leaves_a_complete_record(world, scope_type, key):
    assert world.log("olga", "olga@example.test", scope_type, "w1", filters={"search": "bank", "state": ""}) is True
    record = world.container.items[0]
    assert (record["activity_type"], record["user_id"], record["workspace_type"]) == (
        "conversation_list_viewed", "olga", scope_type,
    )
    assert record["workspace_context"] == {"scope_type": scope_type, key: "w1"}
    assert record["conversation_list"] == {"source": "workspace", "filters": {"search": "bank"}}
    assert record["id"] and record["timestamp"]


def test_a_record_that_cannot_be_saved_is_reported(world):
    world.container.error = RuntimeError("AccountKey=secret")
    assert world.log("olga", "olga@example.test", "group", "w1", exported=True) is False
    assert world.logs and "secret" not in repr(world.logs)


def test_control_center_shows_who_read_what(world):
    world.log("adam", "adam@example.test", "group", "w1", exported=True, from_control_center=True,
              filters={"search": "bank"})
    shown = display.describe_activity(world.container.items[0])
    assert (shown["label"], shown["category"], shown["detail"]) == (
        "Conversation list exported", "chat", "Control Center",
    )
    facts = {fact["label"]: fact["value"] for fact in shown["facts"]}
    assert facts["Read by"] == "adam@example.test" and facts["Filter: Search"] == "bank"


def test_an_archive_package_is_recorded_and_shown(world):
    named = {"group_id": "g1", "archive_id": "a1", "user_id": "ada", "user_email": "ada@example.test", "reason": "Closed"}
    world.log_archive("requested", **named, case_number="24-1")
    world.log_archive("sealed", **named, details={"completeness": "gaps", "gap_count": 2, "manifest_sha256": "f" * 64})
    record = world.container.items[0]
    assert (record["activity_type"], record["user_id"]) == ("workspace_archive_requested", "ada")
    assert record["workspace_context"] == {"scope_type": "group", "group_id": "g1"} and record["id"] and record["timestamp"]
    requested, sealed = (display.describe_activity(item) for item in world.container.items)
    assert (requested["label"], requested["category"], requested["detail"]) == ("Archive package requested", "groups", "24-1")
    facts = {fact["label"]: fact["value"] for fact in sealed["facts"]}
    assert sealed["label"] == "Archive package sealed" and facts["Requested by"] == "ada@example.test"
    assert (str(facts["Gaps"]), facts["Manifest SHA-256"]) == ("2", "f" * 64)
    # The step itself has happened, so a record that can't be saved is logged and does not undo it.
    world.container.error = RuntimeError("AccountKey=secret")
    world.log_archive("sealed", **named)
    assert world.logs and "secret" not in str(world.logs)


def test_a_released_hold_is_recorded_and_shown(world):
    person = {"user_id": "abe", "email": "abe@example.test"}
    world.log_release("g1", {"case_number": "24-1", "release_reason": "Closed", "release_request_id": "a1",
                             "release_approved_by": person, "release_requested_by": {**person, "email": "olga@example.test"}})
    shown = display.describe_activity(world.container.items[0])
    facts = {fact["label"]: fact["value"] for fact in shown["facts"]}
    assert (shown["label"], shown["detail"]) == ("Legal hold released", "24-1")
    assert (facts["Requested by"], facts["Approved by"], facts["Reason"]) == ("olga@example.test", "abe@example.test", "Closed")
    assert "Placed from" not in facts


def test_a_legal_hold_is_recorded_and_shown(world):
    world.log_hold("g1", "olga", "olga@example.test", "Audit", "24-1")
    record = world.container.items[0]
    assert record["activity_type"] == "legal_hold_placed" and record["workspace_context"]["group_id"] == "g1"
    shown = display.describe_activity(record)
    facts = {fact["label"]: fact["value"] for fact in shown["facts"]}
    assert (shown["label"], shown["detail"]) == ("Legal hold placed", "24-1")
    assert (facts["Placed by"], facts["Reason"]) == ("olga@example.test", "Audit")
    # The hold is already in place and names who placed it, so a failed record does not undo it.
    world.container.error = RuntimeError("AccountKey=secret")
    world.log_hold("g1", "olga", "olga@example.test", "Audit")
    assert world.logs and "secret" not in repr(world.logs)


def test_a_created_legal_workspace_is_recorded_and_shown(world):
    world.log_legal("g1", "Case 12", "olga", "olga@example.test")
    record = world.container.items[0]
    assert (record["activity_type"], record["user_id"]) == ("legal_workspace_created", "olga")
    assert record["workspace_context"] == {"scope_type": "group", "group_id": "g1", "group_name": "Case 12"}
    assert display.describe_activity(record)["label"] == "Legal workspace created"
    # The workspace already exists and names its creator, so a failed record does not undo it.
    world.container.error = RuntimeError("AccountKey=secret")
    world.log_legal("g1", "Case 12", "olga", "olga@example.test")
    assert world.logs and "secret" not in repr(world.logs)


def test_a_changed_workspace_agreement_is_recorded_with_both_texts(world):
    before = {"enabled": True, "version": 1, "text": "Be careful.", "ask_on": ["open"]}
    after = {**before, "version": 2, "text": "Changed."}
    world.log_agreement("g1", "olga", "olga@example.test", before, after)
    record = world.container.items[0]
    assert (record["activity_type"], record["user_id"]) == ("workspace_agreement_changed", "olga")
    assert record["agreement_change"] == {"from": before, "to": after}
    assert record["workspace_context"] == {"scope_type": "group", "group_id": "g1"}
    # The agreement is already saved, so a failed record does not undo it, and no text reaches the log.
    world.container.error = RuntimeError("AccountKey=secret")
    world.log_agreement("g1", "olga", "olga@example.test", before, after)
    assert world.logs and "secret" not in repr(world.logs) and "Changed." not in repr(world.logs)


def test_changed_case_details_are_recorded_and_shown(world):
    changes = {"case_number": {"from": "", "to": "C-7"}}
    world.log_case("g1", "olga", "olga@example.test", changes)
    record = world.container.items[0]
    assert (record["activity_type"], record["user_id"], record["case_changes"]) == ("case_details_changed", "olga", changes)
    assert record["workspace_context"] == {"scope_type": "group", "group_id": "g1"}
    shown = display.describe_activity(record)
    assert shown["label"] == "Case details changed" and "C-7" in repr(shown["facts"])
    # The details are already saved, so a failed record does not undo them, and its values stay out of the log.
    world.container.error = RuntimeError("AccountKey=secret")
    world.log_case("g1", "olga", "olga@example.test", changes)
    assert world.logs and "secret" not in repr(world.logs) and "C-7" not in repr(world.logs)


@pytest.mark.parametrize("module_name, outsider", [
    ("functions_group_insights", "former_member"), ("functions_public_insights", "non_member"),
])
def test_a_workspace_feed_does_not_call_an_administrator_a_former_member(monkeypatch, module_name, outsider):
    """The feed functions are pure, so they run from source without the module's storage imports."""
    source = (ROOT / "application" / "single_app" / f"{module_name}.py").read_text(encoding="utf-8-sig")
    start = source.index("ACTIVITY_SUMMARIES = {")
    actor = source.index("def activity_actor(")
    namespace = {}
    exec(compile(source[start:source.index("\n\n\ndef ", start)], module_name, "exec"), namespace)
    exec(compile(source[actor:source.index("\n\n\ndef ", actor)], module_name, "exec"), namespace)
    workspace, names = {"id": "w1"}, {"olga": "Olga Owner"}
    for activity_type in ("conversation_list_viewed", "conversation_list_exported"):
        assert namespace["ACTIVITY_SUMMARIES"][activity_type].endswith("the list of conversations")
        assert activity_type in namespace["ACTIVITY_TYPES"]
        read = {"activity_type": activity_type, "user_id": "olga"}
        assert namespace["activity_actor"](read, workspace, names) == {"kind": "member", "display_name": "Olga Owner"}
        assert namespace["activity_actor"]({**read, "user_id": "admin"}, workspace, names) == {"kind": "system"}
    other = {"activity_type": "conversation_creation", "user_id": "gone"}
    assert namespace["activity_actor"](other, workspace, names) == {"kind": outsider}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
