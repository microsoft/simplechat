# case_record_harness.py
"""Conversations, a legal workspace and its case record, held in memory for the case record tests.

Only storage is a stand-in. It stamps ``_ts`` and ``_etag`` on every write and refuses a stale one, as
Cosmos does, because the copy finds what changed by those two fields.
"""

import copy
import sys
import types

from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosHttpResponseError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)

from test_support.cosmos_patch import apply_patch_operations
from test_support.cosmos_query_guard import assert_cosmos_query_supported

LEGAL_SINCE = "2026-12-20T09:00:00+00:00"
LEGAL_GROUP = {
    "id": "case", "name": "Case 12", "workspace_type": "legal",
    "lifecycle": {"legal": {"since": LEGAL_SINCE, "origin": "created"}, "hold": {"active": True}},
}
SETTINGS = {
    "enable_legal_case_records": True, "enable_legal_workspaces": True, "enable_legal_hold": True,
    "enable_workspace_conversation_usage_index": True,
}


class Clock:
    """The service's own seconds, shared by every container."""

    def __init__(self):
        self.now = 1_000
        self.writes = 0


class Container:
    def __init__(self, partition_field, clock):
        self.partition_field, self.clock = partition_field, clock
        self.items, self.queries, self.reads, self.log = {}, [], [], []
        self.error = None
        # (item id or None for any, what happens just before it is written)
        self.before_write = None
        self.too_large = set()

    def put(self, *bodies):
        """Store without conflict checks, as the application's own unconditional writes do."""
        for body in bodies:
            self._store(body)
        return self

    def _store(self, body):
        self.clock.writes += 1
        body = {key: value for key, value in copy.deepcopy(dict(body)).items() if key not in ("_ts", "_etag")}
        key = (body[self.partition_field], body["id"])
        self.items[key] = {**body, "_ts": self.clock.now, "_etag": f"e{self.clock.writes}"}
        self.log.append(body["id"])
        return CosmosDict(copy.deepcopy(self.items[key]), response_headers={})

    def _check(self, body=None):
        if self.error:
            raise self.error
        if body is not None and self.before_write and self.before_write[0] in (None, body["id"]):
            (_item_id, action), self.before_write = self.before_write, None
            action()
        if body is not None and body["id"] in self.too_large:
            raise CosmosHttpResponseError(status_code=413, message="Request size is too large")

    def read_item(self, item, partition_key, response_hook=None):
        self._check()
        self.reads.append(item)
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404)
        return CosmosDict(copy.deepcopy(self.items[(partition_key, item)]), response_headers={})

    def create_item(self, body, response_hook=None):
        self._check(body)
        if (body[self.partition_field], body["id"]) in self.items:
            raise CosmosResourceExistsError(status_code=409)
        return self._store(body)

    def replace_item(self, item, body, etag, match_condition, response_hook=None):
        self._check(body)
        if self.items[(body[self.partition_field], item)]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412)
        return self._store(body)

    def upsert_item(self, body):
        self._check(body)
        return self._store(body)

    def patch_item(self, item, partition_key, patch_operations):
        self._check()
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404)
        return self._store(apply_patch_operations(self.items[(partition_key, item)], patch_operations))

    def delete(self, item, partition_key):
        del self.items[(partition_key, item)]

    def query_items(self, query, parameters=(), partition_key=None, enable_cross_partition_query=False, response_hook=None):
        self._check()
        assert_cosmos_query_supported(query)
        assert (partition_key is None) == enable_cross_partition_query
        self.queries.append(query)
        given = {entry["name"]: entry["value"] for entry in parameters}
        tests = {
            "@conversation_id": lambda row, value: row.get("conversation_id") == value,
            "@conversation_ids": lambda row, value: row.get("conversation_id") in value,
            "@since": lambda row, value: row["_ts"] >= value,
            "@ids": lambda row, value: row["id"] in value,
            "@message_ids": lambda row, value: row.get("message_id") in value,
            "@record_key": lambda row, value: row.get("record_key") == value,
            "@scope_key": lambda row, value: row.get("scope_key") == value,
            "@type": lambda row, value: row.get("type") == value,
            "@kind": lambda row, value: row.get("kind") == value,
            "@scope_keys": lambda row, value: row.get("scope_key") in value,
            "@group_id": lambda row, value: any(
                entry.get("group_id") == value or entry.get("document_id") in given["@documents"]
                for entry in row.get("hybrid_citations") or []
            ),
            "@documents": lambda row, value: True,
            "@unfinished": lambda row, value: True,
            "@user_id": lambda row, value: value in (row.get("user_id"), row.get("grantee", {}).get("user_id")),
            "@status": lambda row, value: row.get("status") == value,
            "@roles": lambda row, value: row.get("role") in value,
            "@scope_type": lambda row, value: row.get("scope_type") == value,
            "@changed_before": lambda row, value: row["_ts"] < value,
            "@changed_at": lambda row, value: row["_ts"] == value,
        }
        rows = [
            row for (partition, _id), row in self.items.items()
            if partition_key in (None, partition) and all(tests[name](row, value) for name, value in given.items())
        ]
        if "IS_DEFINED(c.metadata.case_conversation_search)" in query:
            rows = [row for row in rows if "case_conversation_search" in (row.get("metadata") or {})]
        if "workspace_type = 'legal'" in query:
            rows = [row for row in rows if row.get("workspace_type") == "legal"]
        if "lifecycle.hold.active = true" in query:
            rows = [
                row for row in rows if row.get("lifecycle", {}).get("hold", {}).get("active") is True
                or row.get("lifecycle", {}).get("archive", {}).get("state") in given.get("@unfinished", [])
            ]
        if "ORDER BY c.timestamp ASC" in query:
            rows.sort(key=lambda row: row.get("timestamp") or "")
        if "ORDER BY c._ts DESC" in query:
            rows.sort(key=lambda row: row["_ts"], reverse=True)
            rows = rows[:int(query.split("TOP ")[1].split()[0])]
        if "SELECT DISTINCT VALUE c.conversation_id" in query:
            return iter(list(dict.fromkeys(row["conversation_id"] for row in rows)))
        if "SELECT VALUE c.scope_id" in query:
            return iter([row["scope_id"] for row in rows])
        if "SELECT VALUE c.id" in query or "TOP 1 VALUE c.id" in query:
            return iter([row["id"] for row in rows])
        return iter(copy.deepcopy(rows))


class World:
    """What the tests write to and look at."""

    def __init__(self):
        self.clock, self.settings, self.logs = Clock(), dict(SETTINGS), []
        self.config = types.ModuleType("config")
        for name, partition in (
            ("case_conversation_records", "record_key"), ("workspace_conversation_usage", "scope_key"),
            ("conversations", "id"), ("messages", "conversation_id"),
            ("collaboration_conversations", "id"), ("collaboration_messages", "conversation_id"),
            ("group_conversations", "id"), ("group_messages", "conversation_id"),
            ("thoughts", "user_id"), ("groups", "id"), ("settings", "id"), ("user_settings", "id"),
            ("workspace_agreements", "group_id"), ("conversation_access_grants", "scope_key"),
            ("activity_logs", "user_id"),
        ):
            setattr(self.config, f"cosmos_{name}_container", Container(partition, self.clock))
        self.config.cosmos_groups_container.put(LEGAL_GROUP, {"id": "team", "name": "Team"})

    def __getattr__(self, name):
        return getattr(self.__dict__["config"], f"cosmos_{name}_container")

    def tick(self, seconds=100):
        self.clock.now += seconds

    def use(self, conversation_id="c1", group_id="case", at="2026-12-21T10:00:30+00:00", **values):
        """List the conversation for a workspace, as the usage index does."""
        scope_type = values.pop("scope_type", "group")
        self.workspace_conversation_usage.put({
            "id": f"{scope_type}:{group_id}|{conversation_id}", "scope_key": f"{scope_type}:{group_id}",
            "scope_type": scope_type, "scope_id": group_id, "conversation_id": conversation_id,
            "conversation_kind": "personal", "conversation_state": "active", "first_used_at": at,
            "last_used_at": at, "documents": [{"document_id": "ledger"}], **values,
        })

    def say(self, message_id, role, at, *, conversation_id="c1", store="messages", **values):
        body = {"id": message_id, "conversation_id": conversation_id, "role": role, "timestamp": at,
                "content": f"text of {message_id}", **values}
        getattr(self, store).put(body)
        return body

    def record(self, conversation_id="c1", group_id="case"):
        """``{item id: item}`` of one case record."""
        key = f"group:{group_id}|{conversation_id}"
        return {item_id: item for (partition, item_id), item in self.case_conversation_records.items.items() if partition == key}

    def kept(self, conversation_id="c1", group_id="case"):
        """The ids of the messages in one case record, in the order they were said."""
        messages = [item for item in self.record(conversation_id, group_id).values() if item.get("kind") == "message"]
        return [item["message_id"] for item in sorted(messages, key=lambda item: item["message_timestamp"])]

    def install(self, monkeypatch):
        settings = types.ModuleType("functions_settings")
        settings.get_settings = lambda: self.settings
        insights = types.ModuleType("functions_appinsights")
        insights.log_event = lambda message, **fields: self.logs.append((message, fields))
        group = types.ModuleType("functions_group")
        group.find_group_by_id = lambda group_id: copy.deepcopy(self.groups.items.get((group_id, group_id)))
        group.get_user_role_in_group = lambda found, user_id: ((found or {}).get("roles") or {}).get(user_id)
        group.check_group_status_allows_operation = lambda found, _operation: (found.get("status") != "inactive", "")
        for name, module in (
            ("config", self.config), ("functions_settings", settings), ("functions_appinsights", insights),
            ("functions_group", group),
        ):
            monkeypatch.setitem(sys.modules, name, module)
        return self
