#!/usr/bin/env python3
# test_artifact_document_owners.py
"""
Functional test for how group tag, delete and retention code treats a map in Documents.
Version: 1.0.367
Implemented in: 1.0.367

This test ensures that the group bulk tag, tag rename, tag delete and document delete routes, and the
retention job, run on the plain rows a Cosmos query returns and follow the artifact rules: a map keeps
its own tag, a map that cannot be archived is not deleted, and retention never removes a map.
"""

import copy
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import Blueprint, Flask, jsonify, request

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.app_source import run_definitions  # noqa: E402
from test_support.workspace_artifacts import workspace_artifact_names  # noqa: E402

GROUP = "group-1"
USER = "manager-1"
ROUTES = {
    "api_bulk_tag_group_documents", "api_update_group_tag", "api_delete_group_tag", "api_delete_group_document",
}


class QueryRows:
    """Answers a query with plain dictionaries, as azure-cosmos does, and records what was asked."""

    def __init__(self):
        self.records = {}
        self.queries = []

    def query_items(self, query, parameters=None, enable_cross_partition_query=None):
        values = {item["name"]: item["value"] for item in parameters or []}
        self.queries.append((" ".join(query.split()), values))
        rows = [
            row for row in self.records.values()
            if row["group_id"] == values.get("@group_id", values.get("@partition_value"))
            and values.get("@document_id", row["id"]) == row["id"]
            and row["last_updated"] < values.get("@cutoff_date", "9999")
        ]
        return iter(copy.deepcopy(rows))


def file_record(document_id, name, tags):
    return {
        "id": document_id, "group_id": GROUP, "user_id": USER, "file_name": name, "title": name, "version": 1,
        "tags": tags, "last_updated": "2020-01-01T00:00:00Z",
    }


def map_record(document_id, name, tags):
    return {
        **file_record(document_id, name, tags),
        "document_kind": "artifact", "artifact_type": "map", "system_tags": ["map"],
        "artifact_ref": {"kind": "shared_map", "map_id": f"map-{document_id}"},
    }


@pytest.fixture
def env(monkeypatch):
    rows = QueryRows()
    # The file and the map share a name on purpose: they must stay two documents.
    rows.records = {
        "file": file_record("file", "Survey", ["map", "field"]),
        "map": map_record("map", "Survey", ["map", "field"]),
    }
    updates, deletions, invalidated = {}, [], []
    names = workspace_artifact_names()
    outcome = SimpleNamespace(refusal=None)

    def update_document(document_id, group_id, user_id, tags):
        updates[document_id] = tags

    def delete_document_revision(**kwargs):
        if outcome.refusal:
            raise outcome.refusal
        deletions.append(kwargs["document_id"])
        return {"deleted_document_ids": [kwargs["document_id"]]}

    monkeypatch.setitem(sys.modules, "functions_documents", SimpleNamespace(
        validate_tags=lambda tags: (True, None, [tag.strip().lower() for tag in tags]),
        validate_tag_color=lambda color: (True, None),
        get_or_create_tag_definition=lambda *args, **kwargs: {},
        update_document=update_document,
    ))
    monkeypatch.setitem(sys.modules, "functions_document_tag_filters", SimpleNamespace(
        normalize_tag=lambda tag: tag.strip().lower(),
    ))
    monkeypatch.setitem(sys.modules, "functions_group", SimpleNamespace(
        check_group_status_allows_operation=lambda group, operation: (True, None),
    ))

    def unchanged(function):
        return function

    blueprint = Blueprint("artifact_owners", __name__)
    run_definitions("route_backend_group_documents.py", set(), {
        **names,
        "bp": blueprint, "request": request, "jsonify": jsonify,
        "swagger_route": lambda **kwargs: unchanged, "get_auth_security": lambda: [],
        "login_required": unchanged, "user_required": unchanged, "enabled_required": lambda name: unchanged,
        "get_current_user_id": lambda: USER,
        "_require_active_group_document_context": lambda *args, **kwargs: (GROUP, {"id": GROUP}, "Owner", None),
        "_save_group_tag_definitions": lambda *args: None,
        "cosmos_group_documents_container": rows,
        "invalidate_group_search_cache": invalidated.append,
        "FILE_SYNC_SCOPE_GROUP": "group",
        "build_synced_document_delete_guard": lambda *args, **kwargs: None,
        "apply_synced_document_delete_action": lambda *args, **kwargs: None,
        "delete_document_revision": delete_document_revision,
        "log_route_exception": lambda name, error, extra=None: pytest.fail(f"{name} failed: {error!r}"),
        "log_event": lambda *args, **kwargs: None, "logging": logging,
    }, register="register_route_backend_group_documents", nested=ROUTES)
    app = Flask("artifact_owners")
    app.register_blueprint(blueprint)
    return SimpleNamespace(
        client=app.test_client(), rows=rows, updates=updates, deletions=deletions, invalidated=invalidated,
        outcome=outcome, refusal=names["ArtifactOperationError"], names=names,
    )


@pytest.mark.parametrize("action,tags,expected_file,expected_map", [
    ("remove_tags", ["map"], {"field"}, {"map", "field"}),
    ("set_tags", ["north"], {"north"}, {"map", "north"}),
    ("add_tags", ["north"], {"map", "field", "north"}, {"map", "field", "north"}),
])
def test_group_bulk_tag_keeps_the_tag_of_a_map(env, action, tags, expected_file, expected_map):
    response = env.client.post("/api/group_documents/bulk-tag", json={
        "document_ids": ["file", "map", "missing"], "action": action, "tags": tags,
    })
    assert response.status_code == 207
    body = response.get_json()
    assert [entry["document_id"] for entry in body["success"]] == ["file", "map"]
    assert [entry["document_id"] for entry in body["errors"]] == ["missing"]
    assert set(env.updates["file"]) == expected_file
    assert set(env.updates["map"]) == expected_map
    assert len(env.updates["map"]) == len(expected_map)
    assert env.invalidated == [GROUP]


def test_group_tag_rename_changes_the_file_and_keeps_the_map(env):
    response = env.client.patch("/api/group_documents/tags/map", json={"new_name": "Places"})
    assert response.status_code == 200
    body = response.get_json()
    assert (body["documents_updated"], body["system_documents_kept"]) == (1, 1)
    assert env.updates == {"file": ["places", "field"]}


def test_group_tag_delete_changes_the_file_and_keeps_the_map(env):
    response = env.client.delete("/api/group_documents/tags/map")
    assert response.status_code == 200
    assert response.get_json()["system_documents_kept"] == 1
    assert env.updates == {"file": ["field"]}


def test_a_tag_people_added_to_a_map_can_still_be_deleted(env):
    response = env.client.delete("/api/group_documents/tags/field")
    assert response.status_code == 200
    assert "system_documents_kept" not in response.get_json()
    assert env.updates == {"file": ["map"], "map": ["map"]}


def test_group_delete_answers_the_refusal_of_a_map_that_could_not_be_archived(env):
    env.outcome.refusal = env.refusal(
        "The map service did not answer.", status_code=503, code="map_server_unavailable",
    )
    response = env.client.delete("/api/group_documents/map")
    assert response.status_code == 503
    assert response.get_json() == {
        "error": "The map service did not answer.", "error_code": "map_server_unavailable",
    }
    assert env.deletions == [] and env.invalidated == []


def test_group_delete_removes_a_map_the_group_owns_and_no_other(env):
    removed = env.client.delete("/api/group_documents/map")
    assert removed.status_code == 200
    assert env.deletions == ["map"] and env.invalidated == [GROUP]
    unknown = env.client.delete("/api/group_documents/elsewhere")
    assert unknown.status_code == 404
    assert env.deletions == ["map"]


def test_retention_deletes_old_files_and_keeps_old_maps(env):
    deleted = []
    namespace = {
        **env.names,
        "cosmos_group_documents_container": env.rows,
        "cosmos_public_documents_container": None, "cosmos_user_documents_container": None,
        "datetime": datetime, "timedelta": timedelta, "timezone": timezone,
        "CosmosResourceNotFoundError": CosmosResourceNotFoundError,
        "debug_print": lambda *args, **kwargs: None,
        "log_event": lambda name, *args, **kwargs: pytest.fail(f"Retention logged an error: {name}"),
        "delete_document_chunks": lambda *args: None,
        "delete_document": lambda user_id, document_id, group_id, workspace_id: deleted.append(document_id),
    }
    run_definitions("functions_retention_policy.py", {"delete_aged_documents"}, namespace)
    result = namespace["delete_aged_documents"](30, workspace_type="group", group_id=GROUP)
    assert deleted == ["file"]
    assert (result["count"], [entry["id"] for entry in result["details"]]) == (1, ["file"])
    query, values = env.rows.queries[-1]
    assert "c.document_kind" in query and values["@partition_value"] == GROUP


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
