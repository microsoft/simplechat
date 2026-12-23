#!/usr/bin/env python3
# test_workspace_archive_routes.py
"""
Functional test for the workspace archive routes.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that only a Control Center administrator can start, read, retry or cancel an
archive package, that nothing is reachable while the setting is off, that each action is recorded
with the person who took it, that refusals are explained, and that a storage error is not shown.
"""

import importlib
import sys
import types
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, jsonify

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

GROUP = "/api/v2/control-center/groups/g1/archive-packages"
ONE = "/api/v2/control-center/archive-packages/a1"
REQUESTS = (("get", GROUP), ("post", GROUP), ("get", ONE), ("post", f"{ONE}/retry"), ("post", f"{ONE}/cancel"))
NAMES = (
    "route_backend_workspace_archive", "functions_workspace_archive", "functions_workspace_archive_package",
    "functions_workspace_conversation_usage", "public_errors",
)


def passthrough(function):
    return function


class RefusedByEngine(ValueError):
    pass


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        admin=True, enabled=True, recorded=[], submitted=[], jobs={}, listed=[], queue_error=None,
        backfill={"full_completed_at": "2026-12-01"},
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

    def queue(operation, requested_by, requested_by_email, options):
        if state.queue_error:
            raise state.queue_error
        state.jobs["a1"] = {
            "id": "a1", "operation": operation, "status": "queued", "archive_plan": options["archive_plan"],
            "requested_by": requested_by, "secret_field": "hidden",
        }
        return state.jobs["a1"]

    def change(status):
        def apply(job_id, **_actor):
            if state.jobs[job_id]["status"] == "completed":
                raise RefusedByEngine("Only failed archives can be retried.")
            state.jobs[job_id]["status"] = status
            return state.jobs[job_id]
        return apply

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    container = types.SimpleNamespace(query_items=lambda **_call: iter(state.listed))
    module("config", cosmos_data_management_jobs_container=container)
    module("functions_appinsights", log_event=lambda *args, **kwargs: None)
    module("functions_activity_logging",
           log_workspace_archive_event=lambda event, **fields: state.recorded.append((event, fields["user_id"], fields["archive_id"])))
    module("functions_authentication", login_required=passthrough,
           get_current_user_id=lambda: "ada", control_center_required=control_center_required)
    module("functions_group", find_group_by_id=lambda group_id: {"id": "g1", "name": "Case"} if group_id == "g1" else None)
    module("functions_settings", get_settings=lambda: {
        "enable_workspace_archive": state.enabled, "enable_workspace_conversation_usage_index": True,
    })
    module("functions_workspace_conversation_usage_backfill", get_usage_backfill_status=lambda: state.backfill)
    module("functions_data_management", DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE="workspace_archive",
           DataManagementSettingsValidationError=RefusedByEngine, get_data_management_job=state.jobs.get,
           queue_data_management_job=queue, request_data_management_job_cancellation=change("canceled"),
           retry_data_management_workspace_archive_job=change("queued"),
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


def test_only_a_control_center_administrator_gets_in(world):
    world.admin = False
    for method, path in REQUESTS:
        assert getattr(world.client, method)(path, json={"reason": "x"} if method == "post" else None).status_code == 403
    assert not world.jobs and not world.recorded and not world.submitted


def test_nothing_works_while_the_setting_is_off(world):
    world.enabled = False
    for method, path in REQUESTS:
        assert getattr(world.client, method)(path, json={"reason": "x"} if method == "post" else None).status_code == 403
    assert not world.jobs and not world.recorded


def test_a_package_is_started_recorded_and_followed(world):
    started = world.client.post(GROUP, json={"reason": "Case closed", "case_number": "7"})
    assert started.status_code == 202 and started.json["archive"]["reason"] == "Case closed"
    assert started.json["archive"]["ready"] is False and "secret_field" not in started.json["archive"]
    assert world.submitted == ["a1"] and world.recorded == [("requested", "ada", "a1")]
    assert world.client.get(ONE).json["archive"]["status"] == "queued"
    assert world.client.post(f"{ONE}/cancel").status_code == 202
    assert world.client.post(f"{ONE}/retry").status_code == 202
    assert [event for event, *_ in world.recorded] == ["requested", "canceled", "retried"]
    assert world.submitted == ["a1", "a1"]


def test_refusals_are_explained(world):
    assert world.client.post(GROUP, json={"reason": " "}).status_code == 400
    assert world.client.post(GROUP, data="junk").status_code == 400
    assert world.client.post(GROUP.replace("g1", "g9"), json={"reason": "x"}).status_code == 404
    world.queue_error = RefusedByEngine("Set up backup storage in Data Management first.")
    answer = world.client.post(GROUP, json={"reason": "x"})
    assert answer.status_code == 409 and "backup storage" in answer.json["error"]
    world.backfill = {}
    assert world.client.post(GROUP, json={"reason": "x"}).status_code == 409
    assert not world.recorded and not world.submitted


def test_another_kind_of_job_is_not_an_archive(world):
    world.jobs["a1"] = {"id": "a1", "operation": "backup", "status": "completed"}
    for method, path in REQUESTS[2:]:
        assert getattr(world.client, method)(path).status_code == 404


def test_a_storage_error_is_not_shown(world):
    world.queue_error = RuntimeError("AccountKey=abc")
    answer = world.client.post(GROUP, json={"reason": "x"})
    assert answer.status_code == 500 and "abc" not in answer.get_data(as_text=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
