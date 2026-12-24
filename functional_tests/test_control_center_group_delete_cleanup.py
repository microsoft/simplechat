#!/usr/bin/env python3
# test_control_center_group_delete_cleanup.py
"""
Functional test for approved group deletion cleanup.
Version: 1.0.368
Implemented in: 1.0.368

This test ensures that the approved "delete all documents" and "delete group" actions
remove a group's search entries, legacy conversations and legacy messages, and that
what could not be removed is reported in the result and the activity record. What a legal
hold covers is kept, and reported as kept rather than as a failure.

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

    def read_item(self, item, partition_key):
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(status_code=404)
        return CosmosDict(copy.deepcopy(self.items[(partition_key, item)]), response_headers={})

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
        self.shared = PartitionedContainer("cosmos_collaboration_conversations_container")
        self.held_documents, self.held_conversations, self.unchecked = set(), set(), set()
        self.group_held = False
        self.after_documents = lambda: None
        self.deleted_groups = []
        self.follow_ups_deleted, self.follow_ups_removed = [], True
        self.monitoring_deleted, self.monitoring_removed = [], True
        self.logged = []

        namespace = {
            "cosmos_group_documents_container": self.documents,
            "cosmos_group_conversations_container": self.conversations,
            "cosmos_group_messages_container": self.messages,
            "cosmos_activity_logs_container": self.activity,
            "CosmosResourceNotFoundError": CosmosResourceNotFoundError,
            "delete_document": self.delete_document,
            "delete_document_chunks": self.delete_document_chunks,
            "delete_group": lambda group_id, expected_etag=None: self.deleted_groups.append((group_id, expected_etag)),
            "delete_group_follow_ups": self.delete_follow_ups,
            "delete_group_monitoring": self.delete_monitoring,
            "invalidate_group_search_cache": lambda group_id: self.after_documents(),
            "cosmos_collaboration_conversations_container": self.shared,
            "assert_group_data_deletable": self.assert_group,
            "assert_group_deletable": self.assert_group,
            "assert_conversation_deletable": self.assert_conversation,
            "cancel_m365_conversation_deliveries": lambda conversation_id: None,
            "debug_print": lambda *args, **kwargs: None,
            "log_event": lambda *args, **kwargs: None,
            "log_route_exception": lambda context, exc, extra=None: self.logged.append((context, extra)),
            "uuid": uuid, "datetime": datetime,
        }
        run_definitions("functions_legal_hold.py", {
            "LegalHoldRefusal", "ConversationHeldError", "ItemHeldError", "LegalHoldUnavailableError",
        }, namespace)
        self.names = namespace
        nested = {
            "_execute_delete_documents", "_execute_delete_group",
            "_delete_legacy_group_conversations", "_assert_message_conversation_deletable",
        }
        run_definitions(
            "route_backend_control_center.py", set(), namespace,
            register="register_route_backend_control_center", nested=nested,
        )
        self.run_documents = lambda: namespace["_execute_delete_documents"](APPROVAL, *EXECUTOR)
        self.run_group = lambda: namespace["_execute_delete_group"](APPROVAL, *EXECUTOR)

    def add_document(self, identifier):
        self.documents.add(id=identifier, group_id=GROUP, type="document_metadata")
        self.search_entries[identifier] = 2

    def assert_group(self, group_id):
        if self.group_held:
            raise self.names["ItemHeldError"]()
        return "group-etag"

    def assert_conversation(self, conversation):
        if conversation["id"] in self.unchecked:
            raise self.names["LegalHoldUnavailableError"]()
        if conversation["id"] in self.held_conversations:
            raise self.names["ConversationHeldError"]()

    def delete_document(self, user_id, document_id, group_id=None):
        if document_id in self.unchecked:
            raise self.names["LegalHoldUnavailableError"]()
        if document_id in self.held_documents:
            raise self.names["ItemHeldError"]()
        if document_id in self.fail_documents:
            raise RuntimeError("document is busy")
        self.documents.delete_item(document_id, document_id)

    def delete_document_chunks(self, document_id, group_id=None):
        if document_id in self.fail_search:
            raise RuntimeError("search unavailable")
        self.search_entries.pop(document_id, None)

    def delete_follow_ups(self, group_id):
        assert self.deleted_groups, "follow-ups go only after the group itself is gone"
        self.follow_ups_deleted.append(group_id)
        return self.follow_ups_removed

    def delete_monitoring(self, group_id):
        assert self.deleted_groups, "monitoring goes only after the group itself is gone"
        self.monitoring_deleted.append(group_id)
        return self.monitoring_removed

    def record(self, record_type):
        rows = [row for row in self.activity.items.values() if row["type"] == record_type]
        assert len(rows) == 1
        return rows[0]


@pytest.fixture
def world():
    return World()


@pytest.mark.parametrize("removed", [True, False])
def test_deleting_a_group_removes_its_follow_ups_and_reports_any_left(world, removed):
    world.follow_ups_removed = removed
    result = world.run_group()
    assert world.follow_ups_deleted == [GROUP]
    assert result["success"] is removed
    assert ("Follow-ups: some could not be deleted." in result["message"]) is not removed


@pytest.mark.parametrize("removed", [True, False])
def test_deleting_a_group_removes_its_monitoring_and_reports_any_left(world, removed):
    world.monitoring_removed = removed
    result = world.run_group()
    assert world.monitoring_deleted == [GROUP]
    assert result["success"] is removed
    assert ("Monitoring: some records could not be deleted." in result["message"]) is not removed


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
    assert world.deleted_groups == [(GROUP, "group-etag")]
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
    assert world.deleted_groups == [(GROUP, "group-etag")]
    assert result["success"] is False
    assert "Could not be deleted: 1." in result["message"]
    assert "completely deleted" not in world.record("group_deletion")["description"]


def test_a_held_document_is_kept_and_not_counted_as_a_failure(world):
    for identifier in ("doc-1", "doc-2", "doc-3"):
        world.add_document(identifier)
    world.held_documents.add("doc-1")
    world.unchecked.add("doc-2")
    result = world.run_documents()
    assert world.documents.ids() == {"doc-1", "doc-2"} and set(world.search_entries) == {"doc-1", "doc-2"}
    assert result == {
        "success": False,
        "message": "Deleted 1 of 3 documents. Kept by your organization: 1. Could not be deleted: 1.",
    }
    record = world.record("group_documents_deletion")
    assert (record["documents_deleted"], record["documents_kept"], record["documents_failed"]) == (1, 1, 1)
    assert record["kept_document_ids"] == ["doc-1"] and record["failed_document_ids"] == ["doc-2"]


def test_a_hold_placed_while_the_documents_are_deleted_stops_the_rest(world):
    seed_conversations(world)
    world.after_documents = lambda: setattr(world, "group_held", True)
    conversations, messages = world.conversations.ids(), world.messages.ids()
    result = world.run_group()
    assert result == {"success": False, "message": str(world.names["ItemHeldError"]())}
    assert (world.conversations.ids(), world.messages.ids()) == (conversations, messages)
    assert world.deleted_groups == []


def test_a_conversation_held_meanwhile_is_kept_with_its_messages(world):
    seed_conversations(world)
    world.after_documents = lambda: world.held_conversations.add("conv-1")
    result = world.run_group()
    assert world.conversations.ids() == {"conv-1", "conv-other"}
    assert world.messages.ids() == {"m-1", "m-2", "m-other"}
    assert result["success"] is False
    assert "Conversations kept by your organization: 1." in result["message"]
    assert "not deleted" not in result["message"]
    record = world.record("group_deletion")
    assert (record["conversations_kept"], record["conversations_failed"], record["messages_failed"]) == (1, 0, 0)


@pytest.mark.parametrize("held_id", ["conv-gone", "shared-1"])
def test_messages_of_a_held_conversation_without_a_record_are_kept(world, held_id):
    seed_conversations(world)
    world.shared.add(id="shared-1", legacy_source_conversation_id="conv-gone")
    world.held_conversations.add(held_id)
    result = world.run_group()
    assert world.messages.ids() == {"m-stray", "m-other"}
    assert "Other messages kept: 1." in result["message"]
    record = world.record("group_deletion")
    assert (record["messages_kept"], record["messages_failed"]) == (1, 0)


def test_messages_are_kept_when_their_hold_cannot_be_checked_or_their_conversation_is_elsewhere(world):
    seed_conversations(world)
    world.messages.add(id="m-elsewhere", conversation_id="conv-other", group_id=GROUP)
    world.unchecked.add("conv-gone")
    world.run_group()
    assert world.messages.ids() == {"m-stray", "m-elsewhere", "m-other"}
    record = world.record("group_deletion")
    assert (record["messages_kept"], record["messages_failed"]) == (1, 1)


if __name__ == "__main__":
    sys.exit(pytest.main([str(Path(__file__).resolve()), "-q"]))
