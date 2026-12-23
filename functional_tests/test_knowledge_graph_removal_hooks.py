#!/usr/bin/env python3
# test_knowledge_graph_removal_hooks.py
"""
Functional test for telling the knowledge graph what was deleted.
Version: 1.0.412
Implemented in: 1.0.412

This test ensures that retention reports each conversation it deletes and that deleting a memory
reports the memory, after the record is gone. The retention module and the memory store run for
real on containers that answer as the installed Cosmos SDK does: point reads and writes return
``CosmosDict`` and query rows are plain dictionaries.
"""

import sys
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_retention_policy as retention
import semantic_kernel_fact_memory_store as memories

OLD = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
RECENT = datetime.now(timezone.utc).isoformat()


class SdkContainer:
    """Records by id. Queries return every record; the owners filter what they are given."""

    def __init__(self, *records):
        self.items = {record["id"]: record for record in records}

    def read_item(self, item, partition_key):
        if item not in self.items:
            raise CosmosResourceNotFoundError(status_code=404, message="Test record not found")
        return CosmosDict(deepcopy(self.items[item]), response_headers={})

    def upsert_item(self, body):
        self.items[body["id"]] = deepcopy(dict(body))
        return CosmosDict(deepcopy(dict(body)), response_headers={})

    def delete_item(self, item, partition_key):
        if self.items.pop(item, None) is None:
            raise CosmosResourceNotFoundError(status_code=404, message="Test record not found")

    def query_items(self, **_query):
        return iter(deepcopy(list(self.items.values())))


@pytest.fixture
def world(monkeypatch):
    reported, archived = [], SdkContainer()
    conversations = SdkContainer(
        {"id": "old", "user_id": "u-1", "title": "Old", "last_updated": OLD, "context": [], "tags": []},
        {"id": "new", "user_id": "u-1", "title": "New", "last_updated": RECENT, "context": [], "tags": []},
    )
    messages = SdkContainer({"id": "m1", "conversation_id": "old", "role": "user", "content": "Hello"})
    monkeypatch.setattr(retention, "cosmos_conversations_container", conversations)
    monkeypatch.setattr(retention, "cosmos_messages_container", messages)
    monkeypatch.setattr(retention, "cosmos_collaboration_conversations_container", SdkContainer())
    monkeypatch.setattr(retention, "cosmos_archived_conversations_container", archived)
    monkeypatch.setattr(retention, "cosmos_archived_messages_container", SdkContainer())
    monkeypatch.setattr(retention, "notify_conversation_deleted", lambda conversation: reported.append(
        (conversation["id"], conversation["user_id"], conversation["id"] in conversations.items),
    ))
    for name in (
        "log_event", "cancel_m365_conversation_deliveries", "log_conversation_archival", "log_conversation_deletion",
        "delete_blob_backed_chat_message_files", "archive_thoughts_for_conversation",
        "delete_thoughts_for_conversation", "invalidate_conversation_cache_for_item",
    ):
        monkeypatch.setattr(retention, name, lambda *args, **kwargs: None)
    return conversations, messages, archived, reported


@pytest.mark.parametrize("archiving", [False, True])
def test_retention_reports_a_conversation_once_it_is_deleted(world, monkeypatch, archiving):
    conversations, messages, archived, reported = world
    monkeypatch.setattr(retention, "get_settings", lambda: {"enable_conversation_archiving": archiving})
    result = retention.delete_aged_conversations(30, workspace_type="personal", user_id="u-1")
    assert result["count"] == 1 and set(conversations.items) == {"new"} and not messages.items
    assert set(archived.items) == ({"old"} if archiving else set())
    assert reported == [("old", "u-1", False)]


def test_retention_lists_the_records_it_governs(monkeypatch):
    """The other reads of the retention module take the same plain query rows."""
    monkeypatch.setattr(retention, "cosmos_user_settings_container", SdkContainer({"id": "u-1", "settings": {}}))
    monkeypatch.setattr(retention, "cosmos_groups_container", SdkContainer({"id": "g-1", "name": "Finance"}))
    monkeypatch.setattr(retention, "cosmos_public_workspaces_container", SdkContainer({"id": "p-1", "name": "Open"}))
    assert [item["id"] for item in retention.get_all_user_settings()] == ["u-1"]
    assert [item["id"] for item in retention.get_all_groups()] == ["g-1"]
    assert [item["id"] for item in retention.get_all_public_workspaces()] == ["p-1"]
    assert "p-1" in retention._get_existing_public_workspace_ids()

    deleted = []
    monkeypatch.setattr(retention, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(retention, "delete_document_chunks", lambda document_id, *args: None)
    monkeypatch.setattr(retention, "delete_document", lambda user_id, document_id, *args, **kwargs: deleted.append(document_id))
    monkeypatch.setattr(retention, "cosmos_user_documents_container", SdkContainer(
        {"id": "d-1", "user_id": "u-1", "file_name": "old.pdf", "last_updated": "2020-01-01T00:00:00Z"},
    ))
    assert retention.delete_aged_documents(30, workspace_type="personal", user_id="u-1")["count"] == 1
    assert deleted == ["d-1"]


def test_deleting_a_memory_reports_it(monkeypatch):
    reported, container = [], SdkContainer()
    monkeypatch.setattr(memories, "notify_memory_deleted", lambda *arguments: reported.append(arguments))
    store = memories.FactMemoryStore()
    store.container = container
    saved = store.set_fact("user", "u-1", "Answer in short sentences", memory_type="instruction")
    assert store.get_fact_item("u-1", saved["id"])["value"] == "Answer in short sentences"
    assert [item["id"] for item in store.get_facts("user", "u-1")] == [saved["id"]]
    assert store.delete_fact("u-1", saved["id"]) is True and not container.items
    assert store.delete_fact("u-1", saved["id"]) is False
    assert reported == [("u-1", saved["id"])], "Only a memory that was there is reported."


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
