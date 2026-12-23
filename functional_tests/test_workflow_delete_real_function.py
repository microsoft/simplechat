#!/usr/bin/env python3
# test_workflow_delete_real_function.py
"""
Functional test for deleting personal and group workflows through the real functions.
Version: 1.0.281
Implemented in: 1.0.281

This test ensures that ``delete_group_workflow`` and ``delete_personal_workflow``, imported from
the real application modules, delete a workflow with two runs end to end: one run finished and one
still waiting for an approval. The workflow is marked deleting before anything else is written,
each run's runtime control is tombstoned so the waiting run cannot continue, the saved results,
public run items and runs are removed, and the definition goes last. A run of another workflow in
the same workspace is left alone. The real DELETE routes, with the real functions behind them,
return 200 and log the deletion.

Only storage is doubled: the Cosmos containers the functions write to, keyed by partition and id,
with ETag preconditions. The runtime store and result store are the real ones. Earlier tests ran
the route bodies with a mock in place of the delete function, or a stand-in copy of it, so they
never noticed that ``delete_group_workflow`` raised ``NameError`` on its first write.
"""

import copy
import json
import re
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from azure.core import MatchConditions
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)
from flask import Blueprint, Flask

import config
import functions_activity_logging
import functions_authentication
import functions_group_workflows
import functions_personal_workflows
import functions_settings
import route_backend_workflows
from functions_workflow_result_store import save_workflow_task_result
from functions_workflow_runtime_store import (
    CONTROL_ID,
    CONTROL_TYPE,
    WorkflowRuntimeConflict,
    workflow_runtime_store,
)


OWNER_ID = "owner-1"
GROUP_ID = "group-1"
WORKFLOW_ID = "workflow-1"
OTHER_WORKFLOW_ID = "workflow-2"
FINISHED_RUN_ID = "run-finished"
WAITING_RUN_ID = "run-waiting"
OTHER_RUN_ID = "run-other-workflow"
DELETED_RUN_IDS = (FINISHED_RUN_ID, WAITING_RUN_ID)
SETTINGS = {
    "allow_user_workflows": True,
    "require_member_of_workflow_user": False,
    "enable_group_workspaces": True,
    "allow_group_workflows": True,
    "require_group_assignment_for_group_workflows": False,
    "require_owner_for_group_agent_management": False,
}
_EQUALS_PARAMETER = re.compile(r"c\.(\w+)\s*=\s*(@\w+)")
_SUPPORTED_QUERY = re.compile(r"SELECT [\w., ]+ FROM c WHERE ")


class Container:
    """Cosmos container double keyed by (partition key, id), with ETag preconditions.

    Every write is appended to a log shared by all containers, so a test can check the order of
    writes across them. Queries honour the AND-joined ``c.field = @parameter`` filters these
    functions use and the public run item filter; any other query shape is refused.
    """

    def __init__(self, name, partition_field, writes):
        self.name = name
        self.partition_field = partition_field
        self.writes = writes
        self.items = {}
        self._etag = 0

    def _stored(self, body):
        self._etag += 1
        saved = json.loads(json.dumps(body))
        saved["_etag"] = f'"etag-{self._etag}"'
        self.items[(saved[self.partition_field], saved["id"])] = saved
        return CosmosDict(copy.deepcopy(saved), response_headers={})

    def seed(self, body):
        self._stored(body)

    def create_item(self, body, **kwargs):
        if (body[self.partition_field], body["id"]) in self.items:
            raise CosmosResourceExistsError(status_code=409, message="Entity already exists")
        self.writes.append((self.name, "create", body["id"], body[self.partition_field]))
        return self._stored(body)

    def upsert_item(self, body, **kwargs):
        self.writes.append((self.name, "upsert", body["id"], body[self.partition_field]))
        return self._stored(body)

    def read_item(self, item, partition_key, **kwargs):
        saved = self.items.get((partition_key, item))
        if saved is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Entity does not exist")
        return CosmosDict(copy.deepcopy(saved), response_headers={})

    def replace_item(self, item, body, etag=None, match_condition=None, **kwargs):
        key = (body[self.partition_field], item)
        if key not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Entity does not exist")
        if match_condition == MatchConditions.IfNotModified and etag != self.items[key]["_etag"]:
            raise CosmosAccessConditionFailedError(status_code=412, message="Precondition failed")
        self.writes.append((self.name, "replace", item, body[self.partition_field], copy.deepcopy(body)))
        return self._stored(body)

    def delete_item(self, item, partition_key, **kwargs):
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Entity does not exist")
        self.writes.append((self.name, "delete", item, partition_key))
        del self.items[(partition_key, item)]

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False, **kwargs):
        if not _SUPPORTED_QUERY.match(query):
            raise AssertionError(f"Unmodelled query: {query}")
        if partition_key is None and not enable_cross_partition_query:
            raise AssertionError("A query without a partition key must ask for a cross-partition query.")
        values = {parameter["name"]: parameter["value"] for parameter in parameters or []}
        filters = _EQUALS_PARAMETER.findall(query)
        if any(parameter not in values for _, parameter in filters):
            raise AssertionError(f"A query parameter has no value: {query}")
        rows = [
            copy.deepcopy(row) for (partition, _), row in self.items.items()
            if (partition_key is None or partition == partition_key)
            and all(row.get(field) == values[parameter] for field, parameter in filters)
        ]
        if functions_personal_workflows.WORKFLOW_PUBLIC_RUN_ITEMS_FILTER in query:
            rows = [row for row in rows if functions_personal_workflows.is_public_workflow_run_item(row)]
        return iter(rows)

    def ids(self, partition_key=None):
        return sorted(
            item_id for (partition, item_id) in self.items
            if partition_key is None or partition == partition_key
        )


def _scope(scope_type):
    """The containers, records and real delete function for one workspace type."""
    if scope_type == "group":
        return SimpleNamespace(
            scope_type="group", module=functions_group_workflows, partition_id=GROUP_ID,
            delete=lambda: functions_group_workflows.delete_group_workflow(GROUP_ID, WORKFLOW_ID),
            workflows_name="cosmos_group_workflows_container",
            runs_name="cosmos_group_workflow_runs_container",
            items_name="cosmos_group_workflow_run_items_container",
            partition_field="group_id", identity={"group_id": GROUP_ID, "user_id": OWNER_ID},
        )
    return SimpleNamespace(
        scope_type="personal", module=functions_personal_workflows, partition_id=OWNER_ID,
        delete=lambda: functions_personal_workflows.delete_personal_workflow(OWNER_ID, WORKFLOW_ID),
        workflows_name="cosmos_personal_workflows_container",
        runs_name="cosmos_personal_workflow_runs_container",
        items_name="cosmos_personal_workflow_run_items_container",
        partition_field="user_id", identity={"user_id": OWNER_ID},
    )


def _workflow_record(scope, workflow_id, name):
    return {
        "id": workflow_id, **scope.identity, "name": name, "description": "",
        "runner_type": "model", "trigger_type": "manual", "task_prompt": "Summarize the week.",
        "is_enabled": True, "status": "idle", "definition_version": 2, "definition_revision": 1,
        "created_at": "2026-12-01T09:00:00+00:00", "updated_at": "2026-12-01T09:00:00+00:00",
    }


def _start_run(workflow, run_id):
    """Initialize and claim a run's real runtime control; return its store and lease token."""
    store = workflow_runtime_store(workflow, run_id)
    store.initialize(
        snapshot_ref={"storage": "cosmos", "sha256": "0" * 64}, definition_revision=1,
        actor_user_id=OWNER_ID, request_id=f"start-{run_id}",
    )
    token = store.claim(owner_id="worker-1")
    assert token is not None
    return store, token


@pytest.fixture
def storage():
    """Real delete functions over doubled containers holding a workflow with two runs."""
    writes = []
    containers = {}
    for scope_type in ("personal", "group"):
        scope = _scope(scope_type)
        containers[scope.workflows_name] = Container(scope.workflows_name, scope.partition_field, writes)
        containers[scope.runs_name] = Container(scope.runs_name, scope.partition_field, writes)
        containers[scope.items_name] = Container(scope.items_name, "run_id", writes)
    activity = Container("cosmos_activity_logs_container", "user_id", writes)

    with ExitStack() as stack:
        for module in (functions_personal_workflows, functions_group_workflows, config):
            for name, container in containers.items():
                if hasattr(module, name):
                    stack.enter_context(patch.object(module, name, container))
        stack.enter_context(patch.object(functions_activity_logging, "cosmos_activity_logs_container", activity))
        # No Blob client: saved results are stored as Cosmos chunks in the run items container.
        stack.enter_context(patch.dict(config.CLIENTS, {}, clear=True))
        yield SimpleNamespace(containers=containers, writes=writes, activity=activity, stack=stack)


def _seed(storage, scope):
    """A workflow with a finished run and a run waiting for approval, plus another workflow's run."""
    workflows = storage.containers[scope.workflows_name]
    runs = storage.containers[scope.runs_name]
    items = storage.containers[scope.items_name]
    workflow = _workflow_record(scope, WORKFLOW_ID, "Weekly summary")
    other = _workflow_record(scope, OTHER_WORKFLOW_ID, "Daily digest")
    workflows.seed(workflow)
    workflows.seed(other)

    finished_store, finished_token = _start_run(workflow, FINISHED_RUN_ID)
    save_workflow_task_result(workflow, FINISHED_RUN_ID, "task-1", {"text": "The week was quiet."}, settings={})
    finished_store.transition(finished_token, state="completed")

    waiting_store, waiting_token = _start_run(workflow, WAITING_RUN_ID)
    save_workflow_task_result(workflow, WAITING_RUN_ID, "task-1", {"text": "Draft ready for review."}, settings={})
    waiting_store.wait(waiting_token, state="waiting_approval", gate={"id": "gate-1", "kind": "approval"})

    _start_run(other, OTHER_RUN_ID)
    save_workflow_task_result(other, OTHER_RUN_ID, "task-1", {"text": "Unrelated."}, settings={})

    for run_id, workflow_id, status in (
        (FINISHED_RUN_ID, WORKFLOW_ID, "completed"),
        (WAITING_RUN_ID, WORKFLOW_ID, "waiting_approval"),
        (OTHER_RUN_ID, OTHER_WORKFLOW_ID, "running"),
    ):
        runs.seed({"id": run_id, **scope.identity, "workflow_id": workflow_id, "status": status})
        items.seed({
            "id": f"{run_id}-item-1", "run_id": run_id, **scope.identity,
            "workflow_id": workflow_id, "item_type": "document", "status": "completed",
        })
    storage.writes.clear()
    return SimpleNamespace(workflow=workflow, waiting_store=waiting_store)


def _run_item_kinds(items, run_id):
    return sorted({row.get("type") or row.get("item_type") for (partition, _), row in items.items.items() if partition == run_id})


@pytest.mark.parametrize("scope_type", ["group", "personal"])
def test_delete_workflow_runs_end_to_end(storage, scope_type):
    scope = _scope(scope_type)
    seeded = _seed(storage, scope)
    items = storage.containers[scope.items_name]
    runs = storage.containers[scope.runs_name]
    workflows = storage.containers[scope.workflows_name]
    for run_id in DELETED_RUN_IDS:
        assert "workflow_result_chunk" in _run_item_kinds(items, run_id)

    deleted = scope.delete()

    assert deleted is True
    first = storage.writes[0]
    assert first[:3] == (scope.workflows_name, "replace", WORKFLOW_ID)
    assert first[4]["deleting"] is True and first[4]["status"] == "deleting"
    assert storage.writes[-1] == (scope.workflows_name, "delete", WORKFLOW_ID, scope.partition_id)

    for run_id in DELETED_RUN_IDS:
        run_writes = [index for index, write in enumerate(storage.writes) if write[3] == run_id or write[2] == run_id]
        tombstone = next(
            index for index, write in enumerate(storage.writes)
            if write[:4] == (scope.items_name, "replace", CONTROL_ID, run_id) and write[4]["deleted"] is True
        )
        assert tombstone == min(run_writes), "Each run is tombstoned before its history is removed."
        control = items.read_item(CONTROL_ID, run_id)
        assert control["deleted"] is True
        assert control["state"] == "cancelled"
        assert control["gate"] is None and control["lease"] is None
        # Only the tombstone remains, so a deleted run can never be resumed or recreated.
        assert _run_item_kinds(items, run_id) == [CONTROL_TYPE]
        assert run_id not in runs.ids(scope.partition_id)

    with pytest.raises(WorkflowRuntimeConflict) as decided:
        seeded.waiting_store.decide(
            expected_version=seeded.waiting_store.read(allow_deleted=True)["version"], gate_id="gate-1",
            choice="approve", actor_user_id=OWNER_ID, request_id="approve-after-delete",
            prepare_repeat_grant=None,
        )
    assert decided.value.code == "not_found"
    with pytest.raises(WorkflowRuntimeConflict) as claimed:
        seeded.waiting_store.claim(owner_id="worker-2")
    assert claimed.value.code == "not_found"

    assert workflows.ids(scope.partition_id) == [OTHER_WORKFLOW_ID]
    assert runs.ids(scope.partition_id) == [OTHER_RUN_ID]
    assert "workflow_result_chunk" in _run_item_kinds(items, OTHER_RUN_ID)
    assert f"{OTHER_RUN_ID}-item-1" in items.ids(OTHER_RUN_ID)
    assert items.read_item(CONTROL_ID, OTHER_RUN_ID)["deleted"] is False


@pytest.mark.parametrize("scope_type", ["group", "personal"])
def test_deleting_a_missing_workflow_writes_nothing(storage, scope_type):
    scope = _scope(scope_type)

    deleted = scope.delete()

    assert deleted is False
    assert storage.writes == []


@pytest.fixture
def client(storage):
    """The real workflow routes, registered on their blueprint, with a signed-in group owner."""
    stack = storage.stack
    stack.enter_context(patch.object(functions_settings, "get_settings", lambda *args, **kwargs: dict(SETTINGS)))
    stack.enter_context(patch.object(route_backend_workflows, "get_settings", lambda *args, **kwargs: dict(SETTINGS)))
    # Account restrictions and group membership have their own tests; here they admit the owner.
    stack.enter_context(patch.object(functions_authentication, "check_user_access_status", lambda user_id: (True, None)))
    memberships = []

    def require_active_group(user_id, allowed_roles=None, agreement=None):
        memberships.append((user_id, tuple(allowed_roles or ())))
        return GROUP_ID

    stack.enter_context(patch.object(route_backend_workflows, "require_active_group", require_active_group))

    app = Flask("workflow-delete-real-function")
    app.config.update(TESTING=True, SECRET_KEY="test-only")
    blueprint = Blueprint("backend_workflows", __name__)
    route_backend_workflows.register_route_backend_workflows(blueprint)
    app.register_blueprint(blueprint)
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        session["user"] = {"oid": OWNER_ID, "roles": ["User"], "name": "Owner", "preferred_username": "owner@example.test"}
    return SimpleNamespace(client=test_client, memberships=memberships)


@pytest.mark.parametrize("scope_type, path", [
    ("group", f"/api/group/workflows/{WORKFLOW_ID}"),
    ("personal", f"/api/user/workflows/{WORKFLOW_ID}"),
])
def test_delete_route_runs_the_real_function_and_logs_the_deletion(storage, client, scope_type, path):
    scope = _scope(scope_type)
    _seed(storage, scope)

    response = client.client.delete(path)

    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.json == {"success": True}
    assert storage.containers[scope.workflows_name].ids(scope.partition_id) == [OTHER_WORKFLOW_ID]
    assert storage.containers[scope.runs_name].ids(scope.partition_id) == [OTHER_RUN_ID]
    logged = [row for row in storage.activity.items.values() if row["activity_type"] == "workflow_deletion"]
    assert len(logged) == 1
    assert logged[0]["user_id"] == OWNER_ID
    assert logged[0]["entity"] == {"id": WORKFLOW_ID, "name": "Weekly summary"}
    assert logged[0]["workspace_type"] == scope_type
    assert logged[0]["workspace_context"] == ({"group_id": GROUP_ID} if scope_type == "group" else {})
    if scope_type == "group":
        assert client.memberships == [(OWNER_ID, ("Owner", "Admin"))]
