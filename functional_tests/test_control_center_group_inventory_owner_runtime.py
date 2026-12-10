# test_control_center_group_inventory_owner_runtime.py
"""
Functional test for the Control Center group inventory owner.
Version: 1.0.152
Implemented in: 1.0.152

This test executes the real inventory owner with query-only fakes and plain
projection rows, pinning every query and the resulting group totals.
"""

from functions_control_center_groups import load_group_inventory


EXPECTED_GROUPS_QUERY = (
    "SELECT c.id, c.name, c.description, c.owner, c.users, c.admins, "
    "c.documentManagers, c.status, c.createdDate, c.metrics FROM c"
)
EXPECTED_DOCUMENTS_QUERY = (
    "SELECT VALUE c.group_id FROM c "
    "WHERE c.type = 'document_metadata' AND IS_STRING(c.group_id)"
)
EXPECTED_TOKENS_QUERY = (
    "SELECT c.workspace_context.group_id AS group_id, "
    "c.usage.total_tokens AS tokens FROM c "
    "WHERE c.activity_type = 'token_usage' "
    "AND IS_STRING(c.workspace_context.group_id) "
    "AND IS_NUMBER(c.usage.total_tokens)"
)
EXPECTED_ACTIVITY_GROUP_EXPRESSION = (
    "IIF(IS_STRING(c.group_id) AND c.group_id != '', c.group_id, "
    "IIF(IS_STRING(c['group']['group_id']) "
    "AND c['group']['group_id'] != '', c['group']['group_id'], "
    "c.workspace_context.group_id))"
)
EXPECTED_ACTIVITY_QUERY = (
    f"SELECT {EXPECTED_ACTIVITY_GROUP_EXPRESSION} AS group_id, "
    "c.timestamp FROM c "
    f"WHERE IS_STRING({EXPECTED_ACTIVITY_GROUP_EXPRESSION}) "
    f"AND {EXPECTED_ACTIVITY_GROUP_EXPRESSION} != '' "
    "AND IS_STRING(c.timestamp)"
)


class QueryOnlyContainer:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.queries = []

    def query_items(self, *, query, enable_cross_partition_query):
        assert enable_cross_partition_query is True
        self.queries.append(query)
        return iter(next(self.responses))


def test_load_group_inventory_uses_plain_projection_rows_and_exact_queries():
    groups = QueryOnlyContainer([[
        {
            "id": "alpha",
            "name": "Alpha",
            "owner": {"id": "owner-alpha"},
            "users": [{
                "userId": "member-alpha",
                "displayName": "Alpha Member",
                "email": "alpha@example.test",
            }],
            "admins": [],
            "documentManagers": [],
        },
        {
            "id": "beta",
            "name": "Beta",
            "owner": {"id": "owner-beta"},
            "users": [{
                "userId": "owner-beta",
                "displayName": "Beta Owner",
                "email": "beta@example.test",
            }],
            "admins": [],
            "documentManagers": [],
        },
        {
            "id": "idle",
            "name": "Idle",
            "owner": {"id": "owner-idle"},
            "users": [],
            "admins": [],
            "documentManagers": [],
        },
    ]])
    documents = QueryOnlyContainer([[
        "alpha",
        "alpha",
        "beta",
        "orphan",
    ]])
    activity = QueryOnlyContainer([
        [
            {"group_id": "alpha", "tokens": 100},
            {"group_id": "alpha", "tokens": 2.5},
            {"group_id": "beta", "tokens": 7},
            {"group_id": "orphan", "tokens": 50},
        ],
        [
            {"group_id": "alpha", "timestamp": "2026-10-01T08:00:00Z"},
            {"group_id": "alpha", "timestamp": "2026-10-06T09:00:00Z"},
            {"group_id": "beta", "timestamp": "2026-09-30T23:59:59Z"},
            {"group_id": "alpha", "timestamp": "2026-10-03T00:00:00Z"},
        ],
    ])

    inventory = load_group_inventory(groups, documents, activity)

    assert groups.queries == [EXPECTED_GROUPS_QUERY]
    assert documents.queries == [EXPECTED_DOCUMENTS_QUERY]
    assert activity.queries == [EXPECTED_TOKENS_QUERY, EXPECTED_ACTIVITY_QUERY]
    rows = {row["id"]: row for row in inventory["rows"]}
    assert set(rows) == {"alpha", "beta", "idle"}
    assert rows["alpha"]["members"] == 2
    assert (
        rows["alpha"]["documents"],
        rows["alpha"]["tokens"],
        rows["alpha"]["last_activity"],
    ) == (2, 102, "2026-10-06T09:00:00Z")
    assert (
        rows["beta"]["documents"],
        rows["beta"]["tokens"],
        rows["beta"]["last_activity"],
    ) == (1, 7, "2026-09-30T23:59:59Z")
    assert (
        rows["idle"]["documents"],
        rows["idle"]["tokens"],
        rows["idle"]["last_activity"],
    ) == (0, 0, None)
    assert isinstance(rows["alpha"]["tokens"], int)
    assert inventory["calculated_at"]
