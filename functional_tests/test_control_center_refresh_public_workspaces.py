#!/usr/bin/env python3
# test_control_center_refresh_public_workspaces.py
"""
Functional test for the Control Center refresh of users, groups and public workspaces.
Version: 1.0.443
Implemented in: 1.0.443

This test ensures that the scheduled refresh and the Refresh data button recalculate the stored
figures of public workspaces as they do those of users and groups, that one record or one kind that
fails does not stop the rest and is counted, and that a deleted workspace is not brought back.
"""

import ast
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ServiceRequestError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
for entry in (ROOT / "functional_tests", APP):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from test_support.cosmos_query_guard import assert_cosmos_query_supported

import functions_control_center as control_center
import functions_control_center_metrics as metrics
import functions_settings


class Records:
    """A container that lists its records, or fails."""

    def __init__(self, *records):
        self.records, self.error = list(records), None

    def query_items(self, query, enable_cross_partition_query):
        assert_cosmos_query_supported(query)
        assert enable_cross_partition_query
        if self.error:
            raise self.error
        return iter(deepcopy(self.records))


class PublicDocuments:
    """Answers the two queries the figures of a public workspace need."""

    pages = {"p-1": [3, 4], "p-2": [], "p-3": [10]}

    def query_items(self, query, parameters, enable_cross_partition_query):
        assert_cosmos_query_supported(query)
        pages = self.pages[parameters[0]["value"]]
        return iter([sum(pages) if "SUM(c.number_of_pages)" in query else len(pages)])


@pytest.fixture
def world(monkeypatch):
    world = SimpleNamespace(
        users=Records({"id": "u-1"}, {"id": "u-2"}), groups=Records({"id": "g-1"}),
        publics=Records({"id": "p-1", "name": "One"}, {"id": "p-2", "name": "Two"}, {"id": "p-3", "name": "Three"}),
        stored={"p-1": {"id": "p-1"}, "p-2": {"id": "p-2"}, "p-3": {"id": "p-3"}},
        refreshed=[], logs=[], saved=[], settings={"control_center_auto_refresh_enabled": True},
    )

    def write(workspace_id, change, cache_reason):
        assert cache_reason is None
        if workspace_id not in world.stored:
            return None
        world.stored[workspace_id] = change(deepcopy(world.stored[workspace_id]))
        return world.stored[workspace_id]

    def enhance(record, force_refresh):
        assert force_refresh is True
        world.refreshed.append(record["id"])
        return {"id": record["id"]}

    monkeypatch.setattr(control_center, "cosmos_user_settings_container", world.users)
    monkeypatch.setattr(control_center, "cosmos_groups_container", world.groups)
    monkeypatch.setattr(control_center, "cosmos_public_workspaces_container", world.publics)
    monkeypatch.setattr(control_center, "log_event", lambda message, **kwargs: world.logs.append((message, kwargs)))
    monkeypatch.setattr(control_center, "get_settings", lambda: world.settings)
    monkeypatch.setattr(control_center, "update_settings", lambda updates: world.saved.append(updates) or True)
    monkeypatch.setattr(metrics, "enhance_user_with_activity", enhance)
    monkeypatch.setattr(metrics, "enhance_group_with_activity", enhance)
    monkeypatch.setattr(metrics.config, "cosmos_public_documents_container", PublicDocuments())
    monkeypatch.setattr(metrics, "update_public_workspace_document_with_etag_guard", write)
    monkeypatch.setattr(metrics, "refresh_knowledge_graph_metrics", lambda activity, *args: (
        activity["document_metrics"].update(knowledge_graph_size=7), activity.update(knowledge_graph={"total_size": 7})))
    monkeypatch.setattr(functions_settings, "get_settings", lambda *args, **kwargs: {})
    return world


def counts(users=2, groups=1, public_workspaces=3, **failed):
    return {
        "refreshed_users": users, "refreshed_groups": groups, "refreshed_public_workspaces": public_workspaces,
        "failed_users": 0, "failed_groups": 0, "failed_public_workspaces": 0, **failed,
    }


def test_the_scheduled_refresh_stores_every_public_workspaces_figures(world):
    results = control_center.execute_control_center_refresh()
    assert results == {"success": True, "error": None, "manual_execution": False, **counts()}
    assert world.refreshed == ["u-1", "u-2", "g-1"]
    figures = {key: record["metrics"]["document_metrics"] for key, record in world.stored.items()}
    assert {key: (item["total_documents"], item["ai_search_size"]) for key, item in figures.items()} == {
        "p-1": (2, 7 * 22 * 1024), "p-2": (0, 0), "p-3": (1, 10 * 22 * 1024),
    }
    assert all(item["knowledge_graph_size"] == 7 for item in figures.values())
    assert all(record["metrics"]["calculated_at"] for record in world.stored.values())
    assert set(world.saved[0]) == {"control_center_last_refresh", "control_center_auto_refresh_next_run"}


def test_a_workspace_deleted_meanwhile_is_not_brought_back(world):
    del world.stored["p-2"]
    assert control_center.refresh_control_center_metrics() == counts()
    assert set(world.stored) == {"p-1", "p-3"}


def test_a_workspace_that_fails_is_counted_and_the_others_go_on(world):
    world.publics.records[0]["owner"] = "a name where a record belongs"
    assert control_center.refresh_control_center_metrics() == counts(public_workspaces=2, failed_public_workspaces=1)
    assert "metrics" not in world.stored["p-1"] and "metrics" in world.stored["p-3"]
    [(message, details)] = world.logs
    assert details["extra"]["record_id"] == "p-1" and "a name" not in message


@pytest.mark.parametrize("kind", ["groups", "publics"])
def test_a_kind_that_cannot_be_listed_does_not_stop_the_rest(world, kind):
    getattr(world, kind).error = ServiceRequestError("Private outage")
    expected = counts(groups=0) if kind == "groups" else counts(public_workspaces=0)
    assert control_center.refresh_control_center_metrics() == expected
    assert len(world.logs) == 1 and "Private" not in str(world.logs)


def test_the_button_runs_the_same_refresh_and_reports_it():
    """The route module needs the whole application, so its one function is run on its own."""
    tree = ast.parse((APP / "route_backend_control_center.py").read_text(encoding="utf-8"))
    route = next(node for node in ast.walk(tree)
                 if isinstance(node, ast.FunctionDef) and node.name == "api_refresh_control_center_data")
    route.decorator_list = []
    saved, namespace = [], {
        "refresh_control_center_metrics": lambda: counts(failed_public_workspaces=2),
        "update_settings": lambda updates: saved.append(updates) or True, "jsonify": lambda payload: payload,
        "datetime": control_center.datetime, "timezone": control_center.timezone,
    }
    exec(compile(ast.Module(body=[route], type_ignores=[]), "route", "exec"), namespace)
    payload, status = namespace["api_refresh_control_center_data"]()
    assert status == 200 and payload["success"] is True
    assert {key: payload[key] for key in counts()} == counts(failed_public_workspaces=2)
    assert [set(updates) for updates in saved] == [{"control_center_last_refresh"}], "The schedule stays as it is."


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
