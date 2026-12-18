# test_data_management_backup_retry.py
#!/usr/bin/env python3
"""
Functional test for retrying a Data Management backup from its checkpoints.
Version: 1.0.287
Implemented in: 1.0.287

This test ensures that retrying a failed or canceled backup through the real
retry function saves pending, queued checkpoint state, keeps completed
resources, clears the cancellation, and leaves a job a worker can claim and
resume from its checkpoints. It also runs the admin retry route with the real
retry function behind it.
"""

import copy
import importlib.util
from pathlib import Path
import sys
import types

from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)
import werkzeug


if not hasattr(werkzeug, "__version__"):
    werkzeug.__version__ = "3"


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"
MODULE_PATH = APP_ROOT / "functions_data_management.py"
ROUTE_MODULE_PATH = APP_ROOT / "route_backend_data_management.py"
sys.path.insert(0, str(APP_ROOT))

from functions_data_management_backup_state import (
    complete_backup_resource,
    fail_backup_resource,
    initialize_backup_state,
    start_backup_attempt,
    start_backup_resource,
)


BACKUP_ID = "22222222-2222-2222-2222-222222222222"
SOURCE_SCOPE = "primary-app"
SOURCE_CUTOFF_AT = "2026-12-01T10:00:00+00:00"
BACKUP_PLAN = {
    "backup_type": "full",
    "source_scope": SOURCE_SCOPE,
    "source_cutoff_at": SOURCE_CUTOFF_AT,
    "resources": ["cosmos:users", "cosmos:documents"],
}
COMPLETED_RESOURCE = "cosmos:users"
FAILED_RESOURCE = "cosmos:documents"


class FakeJobContainer:
    """Store jobs and locks with Cosmos SDK responses and errors.

    Point reads and writes return installed-SDK CosmosDict responses with a new
    ETag on every write, a missing id raises CosmosResourceNotFoundError, a
    duplicate create raises CosmosResourceExistsError, and a replace with a
    stale ETag raises CosmosAccessConditionFailedError. Query rows are plain JSON.
    """

    def __init__(self, documents):
        self.documents = {}
        self.etag_counter = 0
        for document in documents:
            self._store(document)

    def _store(self, body):
        self.etag_counter += 1
        stored = copy.deepcopy(dict(body))
        stored["_etag"] = f"etag-{self.etag_counter}"
        self.documents[stored["id"]] = stored
        return CosmosDict(copy.deepcopy(stored), response_headers={})

    def read_item(self, item, partition_key):
        assert item == partition_key
        if item not in self.documents:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        return CosmosDict(copy.deepcopy(self.documents[item]), response_headers={})

    def create_item(self, body):
        if body["id"] in self.documents:
            raise CosmosResourceExistsError(status_code=409, message="Conflict")
        return self._store(body)

    def replace_item(self, item, body, etag=None, match_condition=None):
        current = self.documents.get(item)
        if current is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Not found")
        if etag is not None and current.get("_etag") != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Precondition failed")
        return self._store(body)

    def upsert_item(self, body):
        return self._store(body)

    def query_items(self, query, parameters=None, partition_key=None, **_kwargs):
        """Answer the job-timeline query the job detail read issues."""
        assert "c.job_id = @job_id" in query
        parameter_map = {item["name"]: item["value"] for item in (parameters or [])}
        assert partition_key == parameter_map["@job_id"]
        return [
            copy.deepcopy(document)
            for document in self.documents.values()
            if document.get("job_id") == parameter_map["@job_id"] and
            document.get("type") == parameter_map["@type"]
        ]


def load_data_management_module(monkeypatch, job_container, module_name):
    """Load the real Data Management module over fake storage."""
    config_module = types.ModuleType("config")
    config_module.CLIENTS = {}
    config_module.VERSION = "1.0.287"
    config_module.cosmos_data_management_jobs_container = job_container
    config_module.cosmos_data_management_job_items_container = job_container
    config_module.cosmos_settings_container = job_container
    monkeypatch.setitem(sys.modules, "config", config_module)

    appinsights_module = types.ModuleType("functions_appinsights")
    appinsights_module.log_event = lambda *_args, **_kwargs: None
    monkeypatch.setitem(sys.modules, "functions_appinsights", appinsights_module)

    throughput_module = types.ModuleType("functions_cosmos_throughput")

    class FakeCosmosThroughputError(Exception):
        pass

    throughput_module.CosmosThroughputError = FakeCosmosThroughputError
    throughput_module.get_container_throughput = lambda *_args, **_kwargs: {}
    throughput_module.get_database_throughput = lambda *_args, **_kwargs: {}
    throughput_module.set_database_throughput = lambda *_args, **_kwargs: {}
    monkeypatch.setitem(sys.modules, "functions_cosmos_throughput", throughput_module)

    spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    assert spec and spec.loader
    spec.loader.exec_module(module)
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    events = []
    monkeypatch.setattr(
        module,
        "_record_data_management_job_event",
        lambda job_id, step_name, _job, **kwargs: events.append((job_id, step_name, kwargs)),
    )
    return module, events


def build_checkpointed_backup_state():
    """Build state for a backup that finished one resource and failed another."""
    state = initialize_backup_state(
        None,
        BACKUP_ID,
        BACKUP_PLAN,
        SOURCE_SCOPE,
        SOURCE_CUTOFF_AT,
    )
    start_backup_attempt(state, "attempt-1", 1)
    start_backup_resource(state, COMPLETED_RESOURCE, "export")
    complete_backup_resource(
        state,
        COMPLETED_RESOURCE,
        result={"artifact_path": "backups/users.jsonl.enc", "item_count": 3},
    )
    start_backup_resource(state, FAILED_RESOURCE, "export")
    fail_backup_resource(state, FAILED_RESOURCE, "interrupted")
    return state


def build_failed_backup_job():
    state = build_checkpointed_backup_state()
    state.update({"status": "failed", "phase": "export"})
    return {
        "id": BACKUP_ID,
        "type": "data_management_job",
        "operation": "backup",
        "backup_type": "full",
        "status": "failed",
        "source_scope": SOURCE_SCOPE,
        "source_cutoff_at": SOURCE_CUTOFF_AT,
        "completed_at": "2026-12-01T10:30:00+00:00",
        "updated_at": "2026-12-01T10:30:00+00:00",
        "last_error": "interrupted",
        "lease_generation": 1,
        "backup_plan": copy.deepcopy(BACKUP_PLAN),
        "backup_state": state,
        "result": {"warnings": ["partial"]},
    }


def build_canceled_backup_job():
    state = build_checkpointed_backup_state()
    state.update({
        "status": "canceled",
        "phase": "canceled",
        "completed_at": "2026-12-01T10:20:00+00:00",
        "cancel_requested_at": "2026-12-01T10:15:00+00:00",
        "cancel_requested_by": "admin-id",
        "cancel_reason": "Maintenance window",
    })
    return {
        "id": BACKUP_ID,
        "type": "data_management_job",
        "operation": "backup",
        "backup_type": "full",
        "status": "canceled",
        "source_scope": SOURCE_SCOPE,
        "source_cutoff_at": SOURCE_CUTOFF_AT,
        "completed_at": "2026-12-01T10:20:00+00:00",
        "updated_at": "2026-12-01T10:20:00+00:00",
        "cancel_requested_at": "2026-12-01T10:15:00+00:00",
        "cancel_requested_by": "admin-id",
        "cancel_requested_by_email": "admin@example.test",
        "cancel_reason": "Maintenance window",
        "lease_generation": 1,
        "backup_plan": copy.deepcopy(BACKUP_PLAN),
        "backup_state": state,
        "result": {},
    }


def build_prestart_canceled_backup_job():
    return {
        "id": BACKUP_ID,
        "type": "data_management_job",
        "operation": "backup",
        "backup_type": "full",
        "status": "canceled",
        "source_scope": SOURCE_SCOPE,
        "completed_at": "2026-12-01T10:01:00+00:00",
        "updated_at": "2026-12-01T10:01:00+00:00",
        "cancel_requested_at": "2026-12-01T10:00:30+00:00",
        "cancel_requested_by": "admin-id",
        "cancel_requested_by_email": "admin@example.test",
        "cancel_reason": "Queued by mistake",
        "backup_state": None,
        "result": {},
    }


def assert_queued_job_cleared(saved_job):
    assert saved_job["status"] == "queued"
    assert saved_job["completed_at"] is None
    assert saved_job["last_error"] is None
    assert saved_job["lease_holder_id"] is None
    assert saved_job["lease_expires_at"] is None
    assert saved_job["backup_source_lock"] is None
    assert saved_job["result"] == {}
    assert saved_job["cancel_requested_at"] is None
    assert saved_job["cancel_requested_by"] is None
    assert saved_job["cancel_requested_by_email"] is None
    assert saved_job["cancel_reason"] is None
    assert saved_job["last_message"] == "Backup retry queued from durable checkpoints"


def assert_checkpoint_state_requeued(saved_state):
    assert saved_state["backup_id"] == BACKUP_ID
    assert saved_state["status"] == "pending"
    assert saved_state["phase"] == "queued"
    assert saved_state["completed_at"] is None
    assert saved_state["cancel_requested_at"] is None
    assert saved_state["cancel_requested_by"] is None
    assert saved_state["cancel_reason"] is None
    resources = saved_state["resources"]
    assert resources[COMPLETED_RESOURCE]["status"] == "completed"
    assert resources[COMPLETED_RESOURCE]["result"]["artifact_path"] == "backups/users.jsonl.enc"
    assert resources[FAILED_RESOURCE]["status"] == "failed"


def assert_worker_resumes_from_checkpoints(module, job_container):
    """Claim the retried job and open its state the way execute_backup_job does."""
    claimed_job = module._try_claim_data_management_job(BACKUP_ID, settings={})
    assert claimed_job is not None
    assert claimed_job["status"] == "running"
    assert claimed_job["backup_source_lock"]["lease_generation"] == 2
    lock_id = module._get_backup_source_lock_id(SOURCE_SCOPE)
    assert lock_id in job_container.documents

    resumed_state = module.initialize_backup_state(
        claimed_job.get("backup_state"),
        claimed_job.get("id"),
        claimed_job["backup_plan"],
        claimed_job["backup_plan"]["source_scope"],
        claimed_job["backup_plan"]["source_cutoff_at"],
    )
    module.start_backup_attempt(
        resumed_state,
        claimed_job.get("backup_attempt_id"),
        claimed_job.get("lease_generation"),
    )
    assert resumed_state["status"] == "in_progress"
    assert resumed_state["resume_count"] == 1
    attempt_count = len(resumed_state["attempt_history"])
    assert attempt_count == 2
    completed_is_done = module.is_backup_resource_completed(resumed_state, COMPLETED_RESOURCE)
    failed_is_done = module.is_backup_resource_completed(resumed_state, FAILED_RESOURCE)
    assert completed_is_done
    assert not failed_is_done
    resumed_resource = module.start_backup_resource(resumed_state, FAILED_RESOURCE, "export")
    assert resumed_resource["attempts"] == 2


def test_failed_backup_retry_requeues_checkpoint_state(monkeypatch):
    """A failed backup with checkpoints is queued, keeps its work and can resume."""
    job_container = FakeJobContainer([build_failed_backup_job()])
    module, events = load_data_management_module(
        monkeypatch,
        job_container,
        "data_management_backup_retry_failed_test_module",
    )

    retried_job = module.retry_data_management_backup_job(BACKUP_ID)

    saved_job = job_container.documents[BACKUP_ID]
    assert retried_job["status"] == "queued"
    assert_queued_job_cleared(saved_job)
    assert_checkpoint_state_requeued(saved_job["backup_state"])
    assert events == [(
        BACKUP_ID,
        "backup-retry-queued",
        {
            "status": "queued",
            "message": "Backup retry queued from durable checkpoints",
            "details": {"source_cutoff_at": SOURCE_CUTOFF_AT, "resume_count": 0},
        },
    )]
    assert_worker_resumes_from_checkpoints(module, job_container)


def test_canceled_backup_retry_clears_cancellation(monkeypatch):
    """A canceled backup with checkpoints keeps the cancellation only as history."""
    job_container = FakeJobContainer([build_canceled_backup_job()])
    module, _events = load_data_management_module(
        monkeypatch,
        job_container,
        "data_management_backup_retry_canceled_test_module",
    )

    module.retry_data_management_backup_job(BACKUP_ID)

    saved_job = job_container.documents[BACKUP_ID]
    assert_queued_job_cleared(saved_job)
    assert saved_job["last_cancellation"] == {
        "requested_at": "2026-12-01T10:15:00+00:00",
        "requested_by": "admin-id",
        "requested_by_email": "admin@example.test",
        "reason": "Maintenance window",
    }
    saved_state = saved_job["backup_state"]
    assert_checkpoint_state_requeued(saved_state)
    assert saved_state["last_cancellation"] == {
        "requested_at": "2026-12-01T10:15:00+00:00",
        "requested_by": "admin-id",
        "reason": "Maintenance window",
    }
    assert_worker_resumes_from_checkpoints(module, job_container)


def test_prestart_canceled_backup_retry_is_queued(monkeypatch):
    """A backup canceled before it started is queued with no checkpoint state."""
    job_container = FakeJobContainer([build_prestart_canceled_backup_job()])
    module, _events = load_data_management_module(
        monkeypatch,
        job_container,
        "data_management_backup_retry_prestart_test_module",
    )

    module.retry_data_management_backup_job(BACKUP_ID)

    saved_job = job_container.documents[BACKUP_ID]
    assert_queued_job_cleared(saved_job)
    assert saved_job["backup_state"] is None
    assert saved_job["last_cancellation"]["reason"] == "Queued by mistake"
    claimed_job = module._try_claim_data_management_job(BACKUP_ID, settings={})
    assert claimed_job is not None
    assert claimed_job["status"] == "running"


def load_route_module(monkeypatch, data_management_module):
    """Load the admin routes with the real Data Management module behind them."""
    monkeypatch.setitem(sys.modules, "functions_data_management", data_management_module)

    authentication_module = types.ModuleType("functions_authentication")
    authentication_module.admin_required = lambda function: function
    authentication_module.login_required = lambda function: function
    authentication_module.get_current_user_id = lambda: "admin-id"
    monkeypatch.setitem(sys.modules, "functions_authentication", authentication_module)

    swagger_module = types.ModuleType("swagger_wrapper")
    swagger_module.get_auth_security = lambda: []
    swagger_module.swagger_route = lambda **_kwargs: lambda function: function
    monkeypatch.setitem(sys.modules, "swagger_wrapper", swagger_module)

    admin_actions = []
    activity_module = types.ModuleType("functions_activity_logging")
    activity_module.log_general_admin_action = (
        lambda *_args, **kwargs: admin_actions.append((_args, kwargs))
    )
    monkeypatch.setitem(sys.modules, "functions_activity_logging", activity_module)

    module_name = "data_management_backup_retry_route_test_module"
    spec = importlib.util.spec_from_file_location(module_name, ROUTE_MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    assert spec and spec.loader
    spec.loader.exec_module(module)
    monkeypatch.delitem(sys.modules, module_name, raising=False)
    return module, admin_actions


class CapturingExecutor:
    """Record the job the route hands to the app executor."""

    def __init__(self):
        self.submissions = []

    def submit(self, function, *args):
        self.submissions.append((function, args))


def test_retry_route_queues_checkpointed_backup(monkeypatch):
    """The admin retry route returns 202 and submits the requeued backup."""
    from flask import Blueprint, Flask

    job_container = FakeJobContainer([build_failed_backup_job()])
    data_management_module, _events = load_data_management_module(
        monkeypatch,
        job_container,
        "data_management_backup_retry_route_functions_test_module",
    )
    route_module, admin_actions = load_route_module(monkeypatch, data_management_module)

    app = Flask(__name__)
    executor = CapturingExecutor()
    app.extensions["executor"] = executor
    blueprint = Blueprint("data_management_backup_retry_test", __name__)
    route_module.register_route_backend_data_management(blueprint)
    app.register_blueprint(blueprint)

    response = app.test_client().post(f"/api/admin/data-management/jobs/{BACKUP_ID}/retry")

    payload = response.get_json()
    assert response.status_code == 202, payload
    assert payload["success"] is True
    assert payload["job"]["id"] == BACKUP_ID
    assert payload["job"]["status"] == "queued"
    assert payload["job"]["submitted_to_executor"] is True
    assert executor.submissions == [
        (data_management_module.process_data_management_job, (BACKUP_ID,))
    ]
    saved_job = job_container.documents[BACKUP_ID]
    assert_queued_job_cleared(saved_job)
    assert_checkpoint_state_requeued(saved_job["backup_state"])
    admin_action_count = len(admin_actions)
    assert admin_action_count == 1
    assert admin_actions[0][0][2] == "data_management_job_retry_queued"


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
