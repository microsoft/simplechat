#!/usr/bin/env python3
# test_legal_hold_routes.py
"""
Functional test for the legal hold routes.
Version: 1.0.422
Implemented in: 1.0.357

This test ensures that only a group's Owner and Admins, or a Control Center administrator, can
read or place a hold, that placing one is recorded, that a bad request is explained, and that a
storage error is not shown. It also ensures that the history lists every hold and request, newest
first, to the same people and no others.
"""

import importlib
import sys
import types
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, jsonify

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

ROLES = {"olga": "Owner", "adam": "Admin", "dora": "DocumentManager", "uma": "User"}
GROUP = "/api/groups/gx/legal-hold"
CENTER = "/api/v2/control-center/groups/gx/legal-hold"


def passthrough(function):
    return function


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        user="olga", control_center=False, recorded=[], error=None, group={"id": "gx"},
        settings={"enable_legal_hold": True, "enable_workspace_conversation_usage_index": True}, backfill={},
        requests=[], asked=[],
    )

    def control_center_required(level):
        def decorate(function):
            @wraps(function)
            def guarded(*args, **kwargs):
                if level != "admin" or not state.control_center:
                    return jsonify({"error": "Forbidden"}), 403
                return function(*args, **kwargs)
            return guarded
        return decorate

    def assert_group_role(user_id, group_id, allowed_roles):
        if group_id != "gx":
            raise LookupError("no group")
        if ROLES.get(user_id) not in allowed_roles:
            raise PermissionError("no")

    def update_group(group_id, apply_changes, *, cache_reason):
        if state.error:
            raise state.error
        if group_id != "gx":
            return None
        state.group = apply_changes(dict(state.group))
        return state.group

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    module("functions_appinsights", log_event=lambda *args, **kwargs: None)
    module("functions_activity_logging", log_legal_hold_placed=lambda **fields: state.recorded.append(fields))
    # test_legal_hold_release.py runs the real approvals.
    module("functions_approvals", TYPE_RELEASE_LEGAL_HOLD="release_legal_hold",
           TYPE_DELETE_HELD_ITEM="delete_held_item", create_approval_request=None,
           find_pending_group_request=lambda group_id, request_type: None,
           list_group_requests=lambda *args: state.asked.append(args) or state.requests)
    # test_legal_hold_delete_item.py runs the real one.
    module("functions_held_item_delete", describe_held_item=None)
    module("functions_authentication", login_required=passthrough, user_required=passthrough,
           get_current_user_id=lambda: state.user, control_center_required=control_center_required)
    module("functions_group", assert_group_role=assert_group_role, update_group_document_with_etag_guard=update_group,
           find_group_by_id=lambda group_id: state.group if group_id == "gx" else None)
    module("functions_settings", get_settings=lambda: state.settings)
    module("functions_workspace_conversation_usage_backfill", get_usage_backfill_status=lambda: state.backfill)
    module("swagger_wrapper", get_auth_security=lambda: None, swagger_route=lambda **_kwargs: passthrough)
    names = ("route_backend_legal_hold", "functions_legal_hold", "functions_workspace_conversation_usage", "public_errors")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = Flask(__name__)
    app.secret_key = "test"
    importlib.import_module("route_backend_legal_hold").register_route_backend_legal_hold(app)
    state.client = app.test_client()
    yield state
    for name in names:
        sys.modules.pop(name, None)


def test_only_the_owner_and_admins_use_the_group_route(world):
    for user, expected in {"olga": 200, "adam": 200, "dora": 403, "uma": 403, "stranger": 403}.items():
        world.user = user
        assert world.client.get(GROUP).status_code == expected
        if expected == 403:
            assert world.client.post(GROUP, json={"reason": "x"}).status_code == 403
    assert "lifecycle" not in world.group and not world.recorded
    world.user = "olga"
    assert world.client.get("/api/groups/other/legal-hold").status_code == 404


def test_control_center_is_for_its_administrators(world):
    world.user = "stranger"
    assert world.client.post(CENTER, json={"reason": "Audit"}).status_code == 403
    world.control_center = True
    assert world.client.post(CENTER, json={"reason": "Audit"}).status_code == 201
    assert world.recorded[0]["from_control_center"] is True and world.recorded[0]["user_id"] == "stranger"
    assert world.client.get("/api/v2/control-center/groups/other/legal-hold").status_code == 404


def test_a_hold_is_placed_once_and_recorded(world):
    assert world.client.get(GROUP).get_json() == {
        "hold": None, "release_possible": False, "release_request": None, "past_conversations_read": False,
    }
    world.backfill = {"full_completed_at": "2026-12-20T02:09:00Z"}
    placed = world.client.post(GROUP, json={"reason": "Audit", "case_number": "24-1"})
    assert placed.status_code == 201 and placed.get_json()["past_conversations_read"] is True
    assert placed.get_json()["release_possible"] is True
    shown = world.client.get(GROUP).get_json()
    assert shown["hold"]["case_number"] == "24-1" and shown["release_possible"] is True
    assert world.client.post(GROUP, json={"reason": "Again"}).status_code == 409
    assert [entry["reason"] for entry in world.recorded] == ["Audit"]


@pytest.mark.parametrize("body", [{}, {"reason": " "}, [], None])
def test_a_hold_needs_a_reason(world, body):
    answer = world.client.post(GROUP, json=body)
    assert answer.status_code == 400 and "reason" in answer.get_json()["error"]


def request_item(number, kind, status, **fields):
    return {"id": f"r{number}", "request_type": kind, "status": status, "requester_name": "Olga", "reason": "Why",
            "created_at": f"2026-12-0{number}T10:00:00", "expires_at": f"2026-12-0{number}T23:00:00",
            "approved_by_name": "Adam" if status != "pending" else None, "metadata": {"case_number": "24-1"}, **fields}


def test_the_history_lists_holds_and_requests_newest_first(world):
    old = {"active": False, "placed_at": "2026-11-01T10:00:00+00:00", "placed_by": {"email": "olga@example.test"},
           "reason": "First", "case_number": "23-9"}
    now = {"active": True, "placed_at": "2026-12-01T10:00:00+00:00", "placed_by": {"display_name": "Olga"},
           "reason": "Second", "case_number": "24-1"}
    world.group = {"id": "gx", "lifecycle": {"hold": now, "hold_history": [old]}}
    item = {"metadata": {"item_type": "document", "item_title": "ledger.pdf", "item_id": "secret-id"}}
    world.requests = [
        request_item(6, "release_legal_hold", "pending"),
        request_item(5, "delete_held_item", "failed", **item),
        request_item(4, "delete_held_item", "auto_denied", approved_by_name="System Auto-Deny", **item),
        request_item(3, "delete_held_item", "denied", **item),
        request_item(2, "delete_held_item", "executed", executed_at="2026-12-07T10:00:00", **item),
    ]
    answer = world.client.get(f"{GROUP}/history").get_json()
    assert [(row["kind"], row["status"], row["by"], row.get("decided_by")) for row in answer["history"]] == [
        ("delete", "done", "Olga", "Adam"), ("release", "waiting", "Olga", ""), ("delete", "failed", "Olga", "Adam"),
        ("delete", "expired", "Olga", ""), ("delete", "denied", "Olga", "Adam"),
        ("placed", "done", "Olga", None), ("placed", "done", "olga@example.test", None),
    ]
    assert answer["history"][0]["item_title"] == "ledger.pdf" and "item_id" not in answer["history"][0]
    assert answer["history"][1]["expires_at"] and answer["history"][0]["expires_at"] is None
    assert answer["older_left_out"] is False
    assert world.asked == [("gx", ["release_legal_hold", "delete_held_item"], 101)]
    world.requests = [request_item(1, "release_legal_hold", "denied")] * 101
    answer = world.client.get(f"{GROUP}/history").get_json()
    assert answer["older_left_out"] is True and len(answer["history"]) == 102


def test_the_history_is_for_the_same_people(world):
    for user, expected in {"olga": 200, "adam": 200, "dora": 403, "uma": 403, "stranger": 403}.items():
        world.user = user
        assert world.client.get(f"{GROUP}/history").status_code == expected
    assert world.client.get(f"{CENTER}/history").status_code == 403
    world.control_center = True
    assert world.client.get(f"{CENTER}/history").status_code == 200
    assert world.client.get("/api/v2/control-center/groups/other/legal-hold/history").status_code == 404
    world.settings = {}
    assert world.client.get(f"{CENTER}/history").status_code == 403


def test_a_legal_workspace_does_not_offer_a_release(world):
    world.group["workspace_type"] = "legal"
    placed = world.client.post(GROUP, json={"reason": "Audit"})
    assert placed.status_code == 201 and placed.get_json()["release_possible"] is False
    assert world.client.get(CENTER).status_code == 403
    world.control_center = True
    for path in (GROUP, CENTER):
        shown = world.client.get(path).get_json()
        assert shown["hold"]["active"] is True and shown["release_possible"] is False
        # The approvals stub has nothing to create a request with, so reaching it would be a 500.
        refused = world.client.post(f"{path}/release-request", json={"reason": "Closed"})
        assert refused.status_code == 409 and "legal workspace" in refused.get_json()["error"]


def test_the_setting_and_storage_errors(world):
    world.error = RuntimeError("AccountKey=secret")
    failed = world.client.post(GROUP, json={"reason": "Audit"})
    assert failed.status_code == 500 and "secret" not in failed.get_data(as_text=True) and not world.recorded
    world.settings = {}
    assert world.client.get(GROUP).status_code == 403
    assert world.client.post(GROUP, json={"reason": "Audit"}).status_code == 403


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
