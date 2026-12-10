#!/usr/bin/env python3
# test_group_classic_activity_stats_owner_runtime.py
"""
Functional test for classic group activity and stats Cosmos owner runtime.
Version: 1.0.153
Implemented in: 1.0.153

This test runs the real classic activity and stats routes against the shared
CosmosContainer and verifies that their query-row responses are preserved.
"""

import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"


def test_classic_activity_and_stats_routes_consume_cosmos_query_rows():
    probe = r"""
import importlib
from unittest.mock import patch

from flask import Blueprint, Flask
from test_support.m365 import CosmosContainer
from test_support.offline_bootstrap import offline_app_imports

with offline_app_imports():
    config = importlib.import_module("config")
    groups = CosmosContainer("id")
    activity_rows = [
        {
            "id": "activity-token-1",
            "created_at": "2026-12-09T12:00:00",
            "timestamp": "2026-12-09T12:00:00",
            "activity_type": "token_usage",
            "workspace_context": {"group_id": "group-1"},
            "usage": {"total_tokens": 23},
        },
        {
            "id": "activity-upload-1",
            "created_at": "2026-12-09T13:00:00",
            "timestamp": "2026-12-09T13:00:00",
            "activity_type": "document_creation",
            "workspace_context": {"group_id": "group-1"},
        },
    ]

    class ActivityQueryRows:
        def query_items(self, *, query, **_kwargs):
            if "SELECT TOP" in query:
                return list(activity_rows)
            if "SELECT a.timestamp, a.created_at, a.usage" in query:
                return [{
                    "timestamp": activity_rows[0]["timestamp"],
                    "created_at": activity_rows[0]["created_at"],
                    "usage": activity_rows[0]["usage"],
                }]
            if "SELECT a.usage" in query:
                return [{"usage": activity_rows[0]["usage"]}]
            if "a.activity_type = 'document_creation'" in query:
                return [{
                    "timestamp": activity_rows[1]["timestamp"],
                    "created_at": activity_rows[1]["created_at"],
                }]
            if "a.activity_type = 'document_deletion'" in query:
                return []
            raise AssertionError(f"Unexpected activity query: {query}")

    activity_logs = ActivityQueryRows()
    config.cosmos_groups_container = groups
    config.cosmos_activity_logs_container = activity_logs

    functions_group = importlib.import_module("functions_group")
    routes = importlib.import_module("route_backend_groups")
    functions_group.cosmos_groups_container = groups
    routes.cosmos_groups_container = groups
    routes.cosmos_activity_logs_container = activity_logs

    groups.create_item(body={
        "id": "group-1",
        "name": "Team",
        "owner": {
            "id": "owner-1",
            "displayName": "Olive Owner",
            "email": "olive.owner@example.test",
        },
        "admins": ["admin-1"],
        "documentManagers": ["manager-1"],
        "users": [
            {"userId": "owner-1", "displayName": "Olive Owner"},
            {"userId": "admin-1", "displayName": "Adam Admin"},
        ],
        "metrics": {
            "document_metrics": {
                "total_documents": 4,
                "storage_account_size": 2048,
                "ai_search_size": 512,
            },
        },
    })
    def identity(function):
        return function

    app = Flask("classic_group_owner_runtime")
    bp = Blueprint("backend_groups", __name__)
    with patch.object(routes, "login_required", identity), \
         patch.object(routes, "user_required", identity), \
         patch.object(routes, "create_group_role_required", identity), \
         patch.object(routes, "enabled_required", lambda *_args, **_kwargs: identity), \
         patch.object(routes, "swagger_route", lambda **_kwargs: identity), \
         patch.object(
             routes,
             "get_current_user_info",
             lambda: {"userId": "owner-1", "email": "olive.owner@example.test", "displayName": "Olive Owner"},
         ):
        routes.register_route_backend_groups(bp)
        app.register_blueprint(bp)
        client = app.test_client()

        activity_response = client.get("/api/groups/group-1/activity?limit=10")
        assert activity_response.status_code == 200, activity_response.get_json()
        assert [activity["id"] for activity in activity_response.get_json()] == [
            "activity-token-1",
            "activity-upload-1",
        ]

        stats_response = client.get(
            "/api/groups/group-1/stats"
            "?start_date=2026-12-09&end_date=2026-12-09"
        )
        assert stats_response.status_code == 200, stats_response.get_json()
        stats = stats_response.get_json()
        assert stats["totalDocuments"] == 4
        assert stats["totalMembers"] == 2
        assert stats["totalTokens"] == 23
        assert stats["documentActivity"] == {
            "labels": ["12/9"],
            "uploads": [1],
            "deletes": [0],
        }
        assert stats["tokenUsage"] == {
            "labels": ["12/9"],
            "data": [23],
        }
    """
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(APP), str(ROOT / "functional_tests"))),
    }
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
