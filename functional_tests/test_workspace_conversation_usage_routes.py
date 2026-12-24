#!/usr/bin/env python3
# test_workspace_conversation_usage_routes.py
"""
Functional test for the workspace conversation usage routes.
Version: 1.0.356
Implemented in: 1.0.339

This test ensures that only the people who run a workspace can list the conversations that used
it, that each kind of workspace is behind its own setting, that Control Center access uses the
administrator check, that filters are validated, that every view and export is recorded first
and refused when it can't be, that an export is complete or says it isn't, that only an Admin can
see or request the backfill, and that a storage error is not shown.
"""

import csv
import importlib
import io
import sys
import types
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, jsonify

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_workspace_conversation_usage as usage  # noqa: E402

GROUP_ROLES = {"olga": "Owner", "adam": "Admin", "dora": "DocumentManager", "uma": "User"}


def passthrough(function):
    return function


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        user="olga", control_center=False, admin=False, calls=[], actions=[], error=None,
        reads=[], recorded=True, rows=[], group={"id": "gx"}, listed=[],
        settings={name: True for name in (usage.USAGE_INDEX_ENABLED_SETTING, *usage.USAGE_VISIBILITY_SETTINGS.values())},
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

    def admin_required(function):
        @wraps(function)
        def guarded(*args, **kwargs):
            if not state.admin:
                return jsonify({"error": "Forbidden"}), 403
            return function(*args, **kwargs)
        return guarded

    def assert_group_role(user_id, group_id, allowed_roles):
        if group_id != "gx":
            raise LookupError("no group")
        if GROUP_ROLES.get(user_id) not in allowed_roles:
            raise PermissionError("no")

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    module("functions_appinsights", log_event=lambda *args, **kwargs: None)
    def record_read(**fields):
        state.reads.append(fields)
        return state.recorded

    module(
        "functions_activity_logging", log_conversation_list_access=record_read,
        log_general_admin_action=lambda **fields: state.actions.append(fields),
    )
    module(
        "functions_authentication", login_required=passthrough, user_required=passthrough,
        get_current_user_id=lambda: state.user, control_center_required=control_center_required,
        admin_required=admin_required,
    )
    module(
        "functions_group", assert_group_role=assert_group_role,
        find_group_by_id=lambda group_id: state.group if group_id == "gx" else None,
    )
    module(
        "functions_public_workspaces",
        find_public_workspace_by_id=lambda value: {"id": value} if value == "pub" else None,
        get_user_role_in_public_workspace=lambda _workspace, user_id: GROUP_ROLES.get(user_id, "User"),
    )
    module("functions_settings", get_settings=lambda: state.settings)
    module(
        "swagger_wrapper", get_auth_security=lambda: None,
        swagger_route=lambda **_kwargs: passthrough,
    )
    monkeypatch.delitem(sys.modules, "route_backend_workspace_conversation_usage", raising=False)
    routes = importlib.import_module("route_backend_workspace_conversation_usage")

    def listing(scope_type, scope_id, filters):
        if state.error:
            raise state.error
        state.calls.append((scope_type, scope_id, filters))
        return {"conversations": state.listed, "total": 0}

    def exporting(scope_type, scope_id, filters):
        for row in state.rows:
            if isinstance(row, Exception):
                raise row
            yield row

    def backfill_status():
        if state.error:
            raise state.error
        return {"status": "requested" if "requested" in state.calls else "not_started"}

    monkeypatch.setattr(routes, "list_workspace_conversation_usage", listing)
    monkeypatch.setattr(routes, "iter_workspace_conversation_usage", exporting)
    monkeypatch.setattr(routes, "USAGE_EXPORT_MAX_ROWS", 3)
    monkeypatch.setattr(routes, "get_usage_backfill_status", backfill_status)
    monkeypatch.setattr(routes, "request_usage_backfill", lambda: state.calls.append("requested"))
    app = Flask(__name__)
    app.secret_key = "test"
    routes.register_route_backend_workspace_conversation_usage(app)
    state.client = app.test_client()
    yield state
    sys.modules.pop("route_backend_workspace_conversation_usage", None)


def status(world, path, user="olga"):
    world.user = user
    return world.client.get(path).status_code


@pytest.mark.parametrize("scope", ["group/gx", "public/pub"])
def test_only_owners_and_admins_list_a_shared_workspace(world, scope):
    path = f"/api/workspaces/{scope}/conversation-usage"
    assert {user: status(world, path, user) for user in [*GROUP_ROLES, "stranger"]} == {
        "olga": 200, "adam": 200, "dora": 403, "uma": 403, "stranger": 403,
    }
    assert status(world, f"/api/workspaces/{scope}-other/conversation-usage") == 404


def test_a_personal_workspace_is_only_its_owners(world):
    assert status(world, "/api/workspaces/personal/olga/conversation-usage") == 200
    assert status(world, "/api/workspaces/personal/olga/conversation-usage", "adam") == 403


@pytest.mark.parametrize("scope_type, scope_id", [("personal", "olga"), ("group", "gx"), ("public", "pub")])
def test_each_setting_is_required(world, scope_type, scope_id):
    path = f"/api/workspaces/{scope_type}/{scope_id}/conversation-usage"
    for setting in (usage.USAGE_VISIBILITY_SETTINGS[scope_type], usage.USAGE_INDEX_ENABLED_SETTING):
        world.settings[setting] = False
        assert status(world, path) == 404
        world.settings[setting] = True
    assert status(world, path) == 200
    assert status(world, "/api/workspaces/model/x/conversation-usage") == 404


def test_a_case_team_that_can_read_has_the_list_without_titles(world):
    """The list setting is off. A title is made from what was said, and not every conversation opens."""
    path = "/api/workspaces/group/gx/conversation-usage"
    world.settings[usage.USAGE_VISIBILITY_SETTINGS["group"]] = False
    world.listed = [{"conversation_id": "c1", "conversation_title": "SECRET", "other_workspace_count": 2}]
    reading = {"enable_legal_case_records": True, "enable_legal_case_conversation_reading": True}
    legal = {"id": "gx", "workspace_type": "legal", "lifecycle": {"legal": {"since": "2026-12-20T09:00:00+00:00"}}}
    world.settings.update(reading)
    assert status(world, path) == 404, "a standard group has no case record"
    world.group = legal
    assert {user: status(world, path, user) for user in GROUP_ROLES} == {"olga": 200, "adam": 200, "dora": 403, "uma": 403}
    world.user = "olga"
    body = world.client.get(f"{path}?search=SEC&user_id=dana").get_json()
    assert body["titles_shown"] is False and "SECRET" not in repr(body)
    assert body["conversations"][0]["other_workspace_count"] is None
    assert (world.calls[-1][2]["search"], world.calls[-1][2]["user_id"]) == ("", "dana")
    for setting in (*reading, usage.USAGE_INDEX_ENABLED_SETTING):
        world.settings[setting] = False
        assert status(world, path) == 404
        world.settings[setting] = True
    # With the list on, it is the list every group has.
    world.settings[usage.USAGE_VISIBILITY_SETTINGS["group"]] = True
    body = world.client.get(path).get_json()
    assert body["titles_shown"] is True and body["conversations"][0]["conversation_title"] == "SECRET"


def test_control_center_needs_its_own_role(world):
    path = "/api/v2/control-center/workspaces/group/any/conversation-usage"
    assert status(world, path) == 403
    world.control_center = True
    assert status(world, path) == 200
    world.settings[usage.USAGE_INDEX_ENABLED_SETTING] = False
    assert status(world, path) == 404


def test_filters_are_validated_and_errors_are_not_shown(world):
    path = "/api/workspaces/group/gx/conversation-usage"
    assert status(world, f"{path}?state=gone") == 400
    assert status(world, f"{path}?date_from=yesterday") == 400
    response = world.client.get(f"{path}?search={'x' * 900}&other=1&date_to=2026-12-21")
    assert response.headers["Cache-Control"] == "no-store"
    filters = world.calls[-1][2]
    assert len(filters["search"]) == 200 and "other" not in filters
    world.error = RuntimeError("AccountKey=secret")
    response = world.client.get(path)
    assert response.status_code == 500 and b"secret" not in response.data


def usage_row(conversation_id="c1", **values):
    return usage.public_usage_row({
        "conversation_id": conversation_id, "conversation_title": "Bank records", "user_id": "ana",
        "turn_count": 2, "document_count": 1,
        "documents": [{"document_id": "d1", "title": "Ledger"}, {"document_id": "d2", "file_name": "b.pdf"}],
        **values,
    })


def exported(world, path):
    response = world.client.get(path)
    assert response.status_code == 200 and response.mimetype == "text/csv"
    assert "attachment" in response.headers["Content-Disposition"]
    assert response.headers["Cache-Control"] == "no-store"
    return list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig"))))


GROUP_EXPORT = "/api/workspaces/group/gx/conversation-usage/export.csv"
ADMIN_EXPORT = "/api/v2/control-center/workspaces/group/any/conversation-usage/export.csv"


def test_an_export_has_the_same_guards_as_the_list(world):
    assert {user: status(world, GROUP_EXPORT, user) for user in [*GROUP_ROLES, "stranger"]} == {
        "olga": 200, "adam": 200, "dora": 403, "uma": 403, "stranger": 403,
    }
    assert status(world, ADMIN_EXPORT) == 403
    world.control_center = True
    assert status(world, ADMIN_EXPORT) == 200
    assert status(world, f"{GROUP_EXPORT}?state=gone") == 400
    world.settings[usage.USAGE_VISIBILITY_SETTINGS["group"]] = False
    assert (status(world, GROUP_EXPORT), status(world, ADMIN_EXPORT)) == (404, 200)


def test_an_export_is_safe_to_open_in_a_spreadsheet(world):
    world.rows = [usage_row(conversation_title="=HYPERLINK(1)"), usage_row("c2", backfilled=True, turn_count=0)]
    first, second = exported(world, GROUP_EXPORT)
    assert first["Title"] == "'=HYPERLINK(1)" and first["Turns"] == "2"
    assert first["Document names"] == "Ledger; b.pdf" and first["Document IDs"] == "d1; d2"
    # A past conversation's turns were not counted, so the cell is empty rather than zero.
    assert (second["Turns"], second["Added from history"]) == ("", "Yes")


def test_an_incomplete_export_says_so(world):
    world.rows = [usage_row(f"c{number}") for number in range(4)]
    rows = exported(world, GROUP_EXPORT)
    assert len(rows) == 4 and rows[-1]["Conversation ID"].startswith("Export stopped at 3")

    world.rows = [usage_row(), RuntimeError("AccountKey=secret")]
    rows = exported(world, GROUP_EXPORT)
    assert rows[-1]["Conversation ID"].startswith("Export incomplete") and "secret" not in repr(rows)

    world.rows = [RuntimeError("AccountKey=secret")]
    response = world.client.get(GROUP_EXPORT)
    assert response.status_code == 500 and b"secret" not in response.data


def test_every_read_is_recorded_before_anything_is_returned(world):
    world.control_center = True
    world.client.get("/api/workspaces/group/gx/conversation-usage?search=bank&page=2")
    world.client.get(GROUP_EXPORT)
    world.client.get(ADMIN_EXPORT)
    assert [(read["exported"], read["from_control_center"]) for read in world.reads] == [
        (False, False), (True, False), (True, True),
    ]
    assert world.reads[0]["filters"]["search"] == "bank" and world.reads[0]["filters"]["page"] == "2"
    assert (world.reads[0]["user_id"], world.reads[0]["scope_type"], world.reads[0]["scope_id"]) == ("olga", "group", "gx")

    # A refused reader is not recorded as having read it, and nothing is read without a record.
    world.reads.clear()
    assert status(world, GROUP_EXPORT, "uma") == 403 and world.reads == []
    world.recorded, world.calls[:] = False, []
    world.rows = [usage_row()]
    assert status(world, GROUP_EXPORT) == 503
    assert status(world, "/api/workspaces/group/gx/conversation-usage") == 503
    assert world.calls == []


def test_only_an_admin_sees_or_requests_the_backfill(world):
    path = "/api/v2/admin/conversation-usage/backfill"
    world.control_center = True
    assert (world.client.get(path).status_code, world.client.post(path).status_code) == (403, 403)
    assert world.calls == []

    world.admin = True
    assert world.client.get(path).get_json() == {"status": "not_started"}
    response = world.client.post(path)
    assert (response.get_json(), response.headers["Cache-Control"]) == ({"status": "requested"}, "no-store")
    assert [entry["action"] for entry in world.actions] == ["conversation_usage_backfill_requested"]

    world.error = RuntimeError("AccountKey=secret")
    response = world.client.get(path)
    assert response.status_code == 500 and b"secret" not in response.data
    world.settings[usage.USAGE_INDEX_ENABLED_SETTING] = False
    assert world.client.post(path).status_code == 404
    assert world.calls == ["requested"]
