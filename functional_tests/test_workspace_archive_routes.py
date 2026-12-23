#!/usr/bin/env python3
# test_workspace_archive_routes.py
"""
Functional test for the workspace archive routes.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that only a group's Owner and Admins, or a Control Center administrator, can ask
for an archive, follow it, retry it, stop it or accept its gaps, that nothing is reachable while the
setting is off, that no route here starts a package, that one group's routes don't reach another
group's archive, that refusals are explained, and that a storage error is not shown.
"""

import importlib
import sys
import types
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, jsonify

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

GROUP = "/api/groups/g1/archive"
CONTROL_CENTER = "/api/v2/control-center/groups/g1/archive"
PACKAGES = "/api/v2/control-center/groups/g1/archive-packages"
ONE = "/api/v2/control-center/archive-packages/a1"
CHANGES = ("request", "retry", "stop", "accept-gaps")
GROUP_REQUESTS = (("get", GROUP), *(("post", f"{GROUP}/{change}") for change in CHANGES))
ADMIN_REQUESTS = (
    ("get", CONTROL_CENTER), *(("post", f"{CONTROL_CENTER}/{change}") for change in CHANGES), ("get", PACKAGES), ("get", ONE),
)
NAMES = (
    "route_backend_workspace_archive", "functions_workspace_archive", "functions_workspace_archive_package",
    "functions_workspace_archive_state", "functions_workspace_conversation_usage", "public_errors",
)


def passthrough(function):
    return function


class RefusedByEngine(ValueError):
    pass


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        admin=True, person="ada", enabled=True, recorded=[], submitted=[], calls=[], jobs={}, storage_error=None, error=None,
        stalled=lambda job: False, check_rights=None,
    )

    def control_center_required(level):
        def decorate(function):
            @wraps(function)
            def guarded(*args, **kwargs):
                if level != "admin" or not state.admin:
                    return jsonify({"error": "Forbidden"}), 403
                return function(*args, **kwargs)
            return guarded
        return decorate

    def assert_group_role(user_id, group_id, allowed_roles):
        if group_id != "g1":
            raise LookupError("Group not found")
        if {"ada": "Admin", "olga": "Owner", "dora": "DocumentManager", "uma": "User"}.get(user_id) not in allowed_roles:
            raise PermissionError("internal detail")

    def record(name):
        def call(group_id, *args, **fields):
            if state.error:
                raise state.error
            fields.pop("cancel_job", None)
            state.check_rights = fields.pop("check_rights", None)
            state.calls.append((name, group_id, *args, fields.get("user_id")))
        return call

    def require_storage():
        if state.storage_error:
            raise state.storage_error

    def retry(job_id):
        if state.jobs[job_id]["status"] != "failed":
            raise RefusedByEngine("Only failed archives can be retried.")
        state.jobs[job_id]["status"] = "queued"
        return state.jobs[job_id]

    def view(group_id, *, user_id, with_location, job_stalled):
        assert job_stalled is state.stalled
        return {"group_id": group_id, "user_id": user_id, "with_location": with_location}

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    container = types.SimpleNamespace(query_items=lambda **_call: iter(state.jobs.values()))
    module("config", cosmos_data_management_jobs_container=container)
    module("functions_appinsights", log_event=lambda *args, **kwargs: None)
    module("functions_activity_logging",
           log_workspace_archive_event=lambda event, **fields: state.recorded.append((event, fields["user_id"], fields["archive_id"])))
    module("functions_authentication", login_required=passthrough, user_required=passthrough,
           get_current_user_id=lambda: state.person, control_center_required=control_center_required)
    module("functions_group", find_group_by_id=None, assert_group_role=assert_group_role,
           get_user_role_in_group=lambda group, user_id: group.get(user_id))
    module("functions_settings", get_settings=lambda: {
        "enable_workspace_archive": state.enabled, "enable_workspace_conversation_usage_index": True,
    })
    module("functions_workspace_conversation_usage_backfill", get_usage_backfill_status=None)
    module("functions_workspace_archive_approval", ask_to_archive_group=record("ask"), stop_group_archive=record("stop"),
           accept_archive_gaps=record("accept"), group_archive_view=view)
    module("functions_data_management", DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE="workspace_archive",
           DataManagementSettingsValidationError=RefusedByEngine, get_data_management_job=state.jobs.get,
           require_workspace_archive_storage=require_storage, request_data_management_job_cancellation=None,
           retry_data_management_workspace_archive_job=retry,
           workspace_archive_job_is_stalled=state.stalled,
           submit_data_management_job=lambda app, job_id: state.submitted.append(job_id))
    module("swagger_wrapper", get_auth_security=lambda: None, swagger_route=lambda **_kwargs: passthrough)
    for name in NAMES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = Flask(__name__)
    app.secret_key = "test"
    importlib.import_module("route_backend_workspace_archive").register_route_backend_workspace_archive(app)
    state.client = app.test_client()
    yield state
    for name in NAMES:
        sys.modules.pop(name, None)


def send(world, method, path, body=None):
    return getattr(world.client, method)(path, json=(body or {"reason": "x", "archive_id": "a1"}) if method == "post" else None)


def add_job(world, group_id="g1", status="failed", **fields):
    plan = {"group_id": group_id, "reason": "Case closed", "case_number": "7"}
    world.jobs["a1"] = {"id": "a1", "operation": "workspace_archive", "status": status, "archive_plan": plan, "secret_field": "hidden", **fields}


def nothing_happened(world):
    return not world.calls and not world.recorded and not world.submitted


def test_only_the_right_people_get_in(world):
    add_job(world)
    world.admin = False
    for method, path in ADMIN_REQUESTS:
        assert send(world, method, path).status_code == 403, path
    for person in ("dora", "uma", "stranger"):
        world.person = person
        for method, path in GROUP_REQUESTS:
            answer = send(world, method, path)
            assert answer.status_code == 403 and "internal" not in answer.get_data(as_text=True), (person, path)
    assert nothing_happened(world)
    for person in ("ada", "olga"):
        world.person = person
        assert send(world, "get", GROUP).status_code == 200


def test_nothing_works_while_the_setting_is_off(world):
    add_job(world)
    world.enabled = False
    for method, path in GROUP_REQUESTS + ADMIN_REQUESTS:
        assert send(world, method, path).status_code == 403
    assert nothing_happened(world)


@pytest.mark.parametrize("base, with_location", [(GROUP, False), (CONTROL_CENTER, True)])
def test_each_change_is_made_as_the_person_who_asked(world, base, with_location):
    add_job(world)
    asked = send(world, "post", f"{base}/request")
    # The answer is what the group looks like now. Only an administrator is told where a package is.
    assert asked.status_code == 201 and asked.json == {"group_id": "g1", "user_id": "ada", "with_location": with_location}
    # Asking starts nothing.
    assert world.submitted == []
    assert send(world, "post", f"{base}/stop").status_code == 202
    assert send(world, "post", f"{base}/accept-gaps").status_code == 200
    assert world.calls == [("ask", "g1", "ada"), ("stop", "g1", "a1", "ada"), ("accept", "g1", "a1", "ada")]
    assert send(world, "post", f"{base}/retry").status_code == 202
    assert world.submitted == ["a1"] and world.recorded == [("retried", "ada", "a1")]
    # It is running again, so it can't be retried twice.
    assert send(world, "post", f"{base}/retry").status_code == 409 and world.submitted == ["a1"]


def test_no_route_starts_a_package(world):
    assert world.client.post(PACKAGES, json={"reason": "x"}).status_code == 405
    for change in ("retry", "cancel"):
        assert world.client.post(f"{ONE}/{change}").status_code == 404


def test_a_group_does_not_reach_another_groups_archive(world):
    add_job(world, group_id="g2")
    assert send(world, "post", f"{GROUP}/retry").status_code == 404
    assert send(world, "post", f"{CONTROL_CENTER}/retry").status_code == 404
    assert send(world, "post", GROUP.replace("g1", "g2") + "/retry").status_code == 404
    assert nothing_happened(world)


def test_refusals_are_explained(world):
    from public_errors import PublicPermissionError, PublicValueError
    from functions_workspace_archive import WorkspaceArchiveConflictError
    for error, status in ((PublicValueError("Enter a reason."), 400), (PublicPermissionError("Someone else has to."), 403),
                          (WorkspaceArchiveConflictError("Already asked."), 409)):
        world.error = error
        answer = send(world, "post", f"{GROUP}/request")
        assert (answer.status_code, answer.json["error"]) == (status, str(error))
    world.error = None
    world.storage_error = RefusedByEngine("Set up backup storage in Data Management first.")
    answer = send(world, "post", f"{GROUP}/request")
    assert answer.status_code == 409 and "backup storage" in answer.json["error"] and not world.calls


def test_an_administrator_reads_the_packages(world):
    add_job(world)
    assert [archive["id"] for archive in world.client.get(PACKAGES).json["archives"]] == ["a1"]
    archive = world.client.get(ONE).json["archive"]
    assert archive["reason"] == "Case closed" and archive["ready"] is False and "secret_field" not in archive


def test_another_kind_of_job_is_not_an_archive(world):
    world.jobs["a1"] = {"id": "a1", "operation": "backup", "status": "failed"}
    assert world.client.get(ONE).status_code == 404
    assert send(world, "post", f"{GROUP}/retry").status_code == 404


def test_a_storage_error_is_not_shown(world):
    world.error = RuntimeError("AccountKey=abc")
    answer = send(world, "post", f"{GROUP}/request")
    assert answer.status_code == 500 and "abc" not in answer.get_data(as_text=True)


def test_the_role_is_read_again_from_the_group_that_is_changed(world):
    assert send(world, "post", f"{GROUP}/accept-gaps").status_code == 200
    world.check_rights({"ada": "Admin"})
    for role in ("DocumentManager", None):
        with pytest.raises(PermissionError):
            world.check_rights({"ada": role})
    # An administrator's right does not come from the group.
    assert send(world, "post", f"{CONTROL_CENTER}/accept-gaps").status_code == 200 and world.check_rights is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
