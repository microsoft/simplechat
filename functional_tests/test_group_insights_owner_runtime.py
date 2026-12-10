#!/usr/bin/env python3
# test_group_insights_owner_runtime.py

"""
Functional test for group insights owner runtime response contracts.
Version: 1.0.154
Implemented in: 1.0.154

This test runs the real group activity and statistics query owners against plain
query projections and an SDK-shaped group point response.
"""

import copy

import functions_group_insights as group_insights
from test_support.m365 import CosmosContainer


class ActivityQueryContainer:
    def __init__(self, rows_by_query):
        self.rows_by_query = rows_by_query
        self.calls = []

    def query_items(self, *, query, parameters=None, **kwargs):
        self.calls.append({
            "query": query,
            "parameters": copy.deepcopy(parameters),
            "kwargs": kwargs,
        })
        return copy.deepcopy(self.rows_by_query[query])


def test_read_group_activity_uses_plain_projected_query_rows(monkeypatch):
    group = {
        "id": "group-1",
        "owner": {
            "id": "owner-1",
            "displayName": "Olive Owner",
            "email": "olive@example.test",
        },
        "admins": ["admin-1"],
        "documentManagers": ["manager-1"],
        "users": [
            {
                "userId": "member-1",
                "displayName": "Max Member",
                "email": "max@example.test",
            }
        ],
    }
    groups = CosmosContainer("id")
    groups.create_item(body=group)

    activity_row = {
        "id": "activity-1",
        "activity_type": "token_usage",
        "timestamp": "2026-12-10T12:00:00+00:00",
        "user_id": "member-1",
        "token_type": "chat",
        "total_tokens": 27,
    }
    queries = ActivityQueryContainer({
        group_insights.GROUP_ACTIVITY_QUERY: [activity_row],
    })

    monkeypatch.setattr(group_insights, "cosmos_activity_logs_container", queries)
    monkeypatch.setattr(group_insights, "_require_user_id", lambda user_id: user_id)
    monkeypatch.setattr(group_insights, "read_activity_limit", lambda: 20)
    monkeypatch.setattr(
        group_insights,
        "load_group_for_member",
        lambda user_id, group_id: (
            groups.read_item(item=group_id, partition_key=group_id),
            "Owner",
        ),
    )
    monkeypatch.setattr(group_insights, "require_operation", lambda *args: None)
    monkeypatch.setattr(group_insights, "get_settings", lambda: {})
    monkeypatch.setattr(group_insights, "current_session_roles", lambda: [])

    payload, status = group_insights.read_group_activity("owner-1", "group-1")

    assert status == 200
    assert payload == {
        "activity": [{
            "id": "activity-1",
            "occurred_at": "2026-12-10T12:00:00Z",
            "type": "token_usage",
            "summary": "Used 27 tokens in chat",
            "actor": {
                "kind": "member",
                "display_name": "Max Member",
            },
        }],
        "limit": 20,
    }
    assert queries.calls[0]["query"] == group_insights.GROUP_ACTIVITY_QUERY


def test_read_group_stats_rows_returns_plain_projected_query_rows(monkeypatch):
    rows_by_query = {
        group_insights.GROUP_STATS_TOKEN_TOTAL_QUERY: [
            {"usage": {"total_tokens": 11}},
        ],
        group_insights.GROUP_STATS_UPLOAD_QUERY: [
            {"timestamp": "2026-12-09T10:00:00Z"},
        ],
        group_insights.GROUP_STATS_DELETE_QUERY: [
            {"created_at": "2026-12-10T08:00:00Z"},
        ],
        group_insights.GROUP_STATS_TOKEN_SERIES_QUERY: [
            {
                "timestamp": "2026-12-10T09:00:00Z",
                "usage": {"total_tokens": 7},
            },
        ],
    }
    queries = ActivityQueryContainer(rows_by_query)
    monkeypatch.setattr(group_insights, "cosmos_activity_logs_container", queries)

    result = group_insights.read_group_stats_rows(
        {"id": "group-1"},
        {
            "start_date_iso": "2026-12-01T00:00:00Z",
            "end_date_iso": "2026-12-10T23:59:59Z",
        },
    )

    assert result == {
        name: rows_by_query[query]
        for name, query in group_insights.GROUP_STATS_QUERIES
    }
    assert [call["query"] for call in queries.calls] == [
        query
        for _name, query in group_insights.GROUP_STATS_QUERIES
    ]
