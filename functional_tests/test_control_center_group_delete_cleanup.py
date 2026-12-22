#!/usr/bin/env python3
# test_control_center_group_delete_cleanup.py
"""
Functional test for approved group deletion cleanup.
Version: 1.0.365
Implemented in: 1.0.365

This test ensures that the approved "delete all documents" and "delete group" actions
remove a group's search entries, legacy conversations and legacy messages, and that
what could not be removed is reported in the result and the activity record.

The real route functions run against containers that enforce partition keys the way
Cosmos DB does, and against a delete_document that returns None as the real one does.
"""

import ast
import copy
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.app_source import run_definitions


GROUP = "group-1"
APPROVAL = {
    "id": "approval-1", "group_id": GROUP, "group_name": "Group One",
    "requester_id": "owner", "requester_email": "owner@example.test",
}
EXECUTOR = ("admin", "admin@example.test", "Admin")


def container_partition_field(container_name):
    """The partition key field config.py creates ``container_name`` with."""
    for node in ast.parse((APP / "config.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == container_name:
            for keyword in node.value.keywords:
                if keyword.arg == "partition_key":
                    return keyword.value.keywords[0].value.value.lstrip("/")
    raise AssertionError(f"{container_name} is not created in config.py")


class PartitionedContainer:
    """Items are addressed by id and partition key; a wrong key finds nothing."""

    def __init__(self, name):
        self.field = container_partition_field(name)
        self.items = {}
        self.fail_deletes = set()

    def add(self, **item):
        self.items[(item[self.field], item["id"])] = item

    def create_item(self, body):
        # An activity record has no user, so its partition key can be missing.
        self.items[(body.get(self.field), body["id"])] = copy.deepcopy(body)
        return CosmosDict(copy.deepcopy(body), response_headers={})

    def ids(self):
        return {identifier for _, identifier in self.items}

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False):
        assert partition_key is not None or enable_cross_partition_query, "A query needs a scope."
        values = {entry["name"]: entry["value"] for entry in parameters or []}
        rows = [
            item for (key, _), item in self.items.items()
            if partition_key is None or key == partition_key
        ]
        for field, name in re.findall(r"c\.(\w+) = (@\w+)", query):
            rows = [row for row in rows if row.get(field) == values[name]]
        for field, value in re.findall(r"c\.(\w+) = '([^']*)'", query):
            rows = [row for row in rows if row.get(field) == value]
        return iter(copy.deepcopy(rows))

    def delete_item(self, item, partition_key):
        if item in self.fail_deletes:
            raise RuntimeError("storage unavailable")
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404)
        del self.items[(partition_key, item)]


class World:
    def __init__(self):
        self.documents = PartitionedContainer("cosmos_group_documents_container")
        self.conversations = PartitionedContainer("cosmos_group_conversations_container")
        self.messages = PartitionedContainer("cosmos_group_messages_container")
        self.activity = PartitionedContainer("cosmos_activity_logs_container")
        self.search_entries = {}
        self.fail_documents = set()
        self.fail_search = set()
        self.deleted_groups = []
        self.logged = []

        namespace = {
            "cosmos_group_documents_container": self.documents,
            "cosmos_group_conversations_container": self.conversations,
            "cosmos_group_messages_container": self.messages,
            "cosmos_activity_logs_container": self.activity,
            "CosmosResourceNotFoundError": CosmosResourceNotFoundError,
            "delete_document": self.delete_document,
            "delete_document_chunks": self.delete_document_chunks,
            "delete_group": self.deleted_groups.append,
            "invalidate_group_search_cache": lambda group_id: None,
            "cancel_m365_conversation_deliveries": lambda conversation_id: None,
            "debug_print": lambda *args, **kwargs: None,
            "log_event": lambda *args, **kwargs: None,
            "log_route_exception": lambda context, exc, extra=None: self.logged.append((context, extra)),
            "uuid": uuid, "datetime": datetime,
        }
        nested = {"_execute_delete_documents", "_execute_delete_group"}
        source = (APP / "route_backend_control_center.py").read_text(encoding="utf-8")
        if "def _delete_legacy_group_conversations(" in source:
            nested.add("_delete_legacy_group_conversations")
        run_definitions(
            "route_backend_control_center.py", set(), namespace,
            register="register_route_backend_control_center", nested=nested,
        )
        self.run_documents = lambda: namespace["_execute_delete_documents"](APPROVAL, *EXECUTOR)
        self.run_group = lambda: namespace["_execute_delete_group"](APPROVAL, *EXECUTOR)

    def add_document(self, identifier):
        self.documents.add(id=identifier, group_id=GROUP, type="document_metadata")
        self.search_entries[identifier] = 2

    def delete_document(self, user_id, document_id, group_id=None):
        if document_id in self.fail_documents:
            raise RuntimeError("document is busy")
        self.documents.delete_item(document_id, document_id)

    def delete_document_chunks(self, document_id, group_id=None):
        if document_id in self.fail_search:
            raise RuntimeError("search unavailable")
        self.search_entries.pop(document_id, None)

    def record(self, record_type):
        rows = [row for row in self.activity.items.values() if row["type"] == record_type]
        assert len(rows) == 1
        return rows[0]


@pytest.fixture
def world():
    return World()


def test_the_real_delete_document_returns_nothing():
    """The stub above returns None because the real function does. Keep them in step."""
    tree = ast.parse((APP / "functions_documents.py").read_text(encoding="utf-8"))
    function = next(node for node in tree.body if getattr(node, "name", None) == "delete_document")
    assert not [node for node in ast.walk(function) if isinstance(node, ast.Return) and node.value is not None]


def test_deleting_all_documents_removes_their_search_entries_and_counts_them(world):
    world.add_document("doc-1")
    world.add_document("doc-2")
    result = world.run_documents()
    assert world.documents.ids() == set()
    assert world.search_entries == {}
    assert result["success"] is True and result["message"] == "Deleted 2 documents"
    record = world.record("group_documents_deletion")
    assert record["documents_deleted"] == 2 and record["documents_failed"] == 0
    assert record["description"].startswith("All documents deleted from group")


def test_a_document_that_cannot_be_deleted_is_reported_and_keeps_its_search_entries(world):
    world.add_document("doc-1")
    world.add_document("doc-2")
    world.fail_documents.add("doc-1")
    result = world.run_documents()
    assert world.documents.ids() == {"doc-1"} and set(world.search_entries) == {"doc-1"}
    assert result == {"success": False, "message": "Deleted 1 of 2 documents. Could not be deleted: 1."}
    record = world.record("group_documents_deletion")
    assert record["documents_deleted"] == 1 and record["documents_failed"] == 1
    assert record["failed_document_ids"] == ["doc-1"]
    assert "All documents deleted" not in record["description"]
    assert world.logged


def test_search_entries_left_behind_are_reported_with_the_document(world):
    world.add_document("doc-1")
    world.fail_search.add("doc-1")
    result = world.run_documents()
    assert result["success"] is False
    assert result["message"] == "Deleted 0 of 1 documents. Deleted, but still in the search index: 1."
    record = world.record("group_documents_deletion")
    assert record["documents_search_cleanup_failed"] == 1
    assert record["search_cleanup_failed_document_ids"] == ["doc-1"]


def seed_conversations(world):
    world.conversations.add(id="conv-1", group_id=GROUP)
    world.conversations.add(id="conv-2", group_id=GROUP)
    world.conversations.add(id="conv-other", group_id="group-2")
    # Messages belong to a conversation; group_id is not a field every one carries.
    world.messages.add(id="m-1", conversation_id="conv-1")
    world.messages.add(id="m-2", conversation_id="conv-1", group_id=GROUP)
    world.messages.add(id="m-3", conversation_id="conv-2")
    world.messages.add(id="m-stray", conversation_id="conv-gone", group_id=GROUP)
    world.messages.add(id="m-other", conversation_id="conv-other", group_id="group-2")


def test_deleting_a_group_removes_its_conversations_and_messages(world):
    seed_conversations(world)
    result = world.run_group()
    assert world.conversations.ids() == {"conv-other"}
    assert world.messages.ids() == {"m-other"}
    assert result == {"success": True, "message": "Group completely deleted"}
    assert world.deleted_groups == [GROUP]
    record = world.record("group_deletion")
    assert (record["conversations_deleted"], record["messages_deleted"]) == (2, 4)
    assert (record["conversations_failed"], record["messages_failed"]) == (0, 0)


def test_a_message_that_cannot_be_deleted_keeps_its_conversation_and_is_reported(world):
    seed_conversations(world)
    world.messages.fail_deletes.add("m-2")
    result = world.run_group()
    assert world.conversations.ids() == {"conv-1", "conv-other"}
    assert world.messages.ids() == {"m-2", "m-other"}
    assert result["success"] is False
    assert "Conversations not deleted: 1. Messages not deleted: 1." in result["message"]
    record = world.record("group_deletion")
    assert (record["conversations_failed"], record["messages_failed"]) == (1, 1)
    assert "completely deleted" not in record["description"]


def test_a_group_deletion_reports_documents_that_remain(world):
    world.add_document("doc-1")
    world.fail_documents.add("doc-1")
    result = world.run_group()
    assert world.deleted_groups == [GROUP]
    assert result["success"] is False
    assert "Could not be deleted: 1." in result["message"]
    assert "completely deleted" not in world.record("group_deletion")["description"]


if __name__ == "__main__":
    sys.exit(pytest.main([str(Path(__file__).resolve()), "-q"]))
