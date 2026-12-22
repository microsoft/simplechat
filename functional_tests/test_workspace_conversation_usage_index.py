#!/usr/bin/env python3
# test_workspace_conversation_usage_index.py
"""
Functional test for the workspace conversation usage index.
Version: 1.0.356
Implemented in: 1.0.339

This test ensures that document use collected during a turn becomes one item per workspace, that
shared documents are listed for the workspace that owns them and the one they were reached through,
that nested runs, shared conversations and concurrent writers are recorded correctly, that
recording never fails a turn, that an item outlives its conversation, and that listing returns
metadata only. No Azure service is used.
"""

import copy
import sys
import threading
import types
from pathlib import Path

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)
from flask import Flask, g

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_workspace_conversation_usage as usage  # noqa: E402
from test_support.cosmos_patch import apply_patch_operations  # noqa: E402
from test_support.cosmos_query_guard import assert_cosmos_query_supported  # noqa: E402


class Container:
    """Items keyed by id and partition, with the SDK's response type and real ETag conflicts."""

    def __init__(self, partition_field, items=()):
        self.partition_field = partition_field
        self.items = {(item[partition_field], item["id"]): dict(item, _etag="0") for item in items}
        self.queries = []
        self.lock = threading.Lock()
        self.before_write = None
        self.writes = 0

    def read_item(self, item, partition_key):
        with self.lock:
            if (partition_key, item) not in self.items:
                raise CosmosResourceNotFoundError(status_code=404)
            return self._response((partition_key, item))

    def _response(self, key):
        return CosmosDict(copy.deepcopy(self.items[key]), response_headers={})

    def _store(self, body, etag):
        self.writes += 1
        key = (body[self.partition_field], body["id"])
        self.items[key] = dict(copy.deepcopy(dict(body)), _etag=etag)
        return self._response(key)

    def create_item(self, body):
        if self.before_write:
            self.before_write()
        with self.lock:
            if (body[self.partition_field], body["id"]) in self.items:
                raise CosmosResourceExistsError(status_code=409)
            return self._store(body, "1")

    def replace_item(self, item, body, etag, match_condition):
        if self.before_write:
            self.before_write()
        with self.lock:
            current = self.items[(body[self.partition_field], item)]
            if current["_etag"] != etag:
                raise CosmosAccessConditionFailedError(status_code=412)
            return self._store(body, str(int(etag) + 1))

    def patch_item(self, item, partition_key, patch_operations):
        key = (partition_key, item)
        self.items[key] = apply_patch_operations(self.items[key], patch_operations)
        return self._response(key)

    def query_items(self, query, parameters, **options):
        assert_cosmos_query_supported(query)
        self.queries.append((query, parameters, options))
        values = {entry["name"]: entry["value"] for entry in parameters}
        rows = [
            item for item in self.items.values()
            if item.get("conversation_id") == values.get("@conversation_id", item.get("conversation_id"))
            and item.get("scope_key") == values.get("@scope_key", item.get("scope_key"))
        ]
        return iter([len(rows)] if "COUNT(1)" in query else copy.deepcopy(rows))


@pytest.fixture
def world(monkeypatch):
    settings = {usage.USAGE_INDEX_ENABLED_SETTING: True}
    logs = []
    config = types.ModuleType("config")
    config.cosmos_workspace_conversation_usage_container = Container("scope_key")
    config.cosmos_conversations_container = Container("id", [
        {"id": "c1", "title": "Bank records", "user_id": "ana"},
        {"id": "hidden", "title": "Source", "user_id": "ana", "collaboration_conversation_id": "shared"},
    ])
    config.cosmos_collaboration_conversations_container = Container("id", [
        {"id": "shared", "title": "Team review", "created_by_user_id": "ben"},
    ])
    config.cosmos_user_settings_container = Container("id", [
        {"id": "ana", "display_name": "Ana", "email": "ana@example.test"},
    ])
    config.cosmos_group_documents_container = Container("id", [
        {"id": "d-shared", "group_id": "gx", "shared_group_ids": ["gz,not_approved", "gy,approved"]},
    ])
    settings_module = types.ModuleType("functions_settings")
    settings_module.get_settings = lambda: settings
    insights = types.ModuleType("functions_appinsights")
    insights.log_event = lambda message, **fields: logs.append((message, fields))
    for name, module in (
        ("config", config), ("functions_settings", settings_module), ("functions_appinsights", insights),
    ):
        monkeypatch.setitem(sys.modules, name, module)
    return types.SimpleNamespace(
        config=config, settings=settings, logs=logs,
        index=config.cosmos_workspace_conversation_usage_container,
    )


def test_point_calls_return_sdk_responses_and_refuse_a_stale_write(world):
    """The container these tests use answers point calls as azure-cosmos does."""
    created = world.index.create_item({"id": "c1", "scope_key": "group:gx"})
    read = world.index.read_item(item="c1", partition_key="group:gx")
    replaced = world.index.replace_item(
        item="c1", body=dict(read, turns=1), etag=read["_etag"], match_condition=None)
    assert all(isinstance(response, CosmosDict) for response in (created, read, replaced))
    with pytest.raises(CosmosAccessConditionFailedError):
        world.index.replace_item(item="c1", body=dict(read, turns=9), etag=read["_etag"], match_condition=None)
    assert world.index.read_item(item="c1", partition_key="group:gx")["turns"] == 1


def group_hit(document_id="d1", group_id="gx", **fields):
    return {"id": f"{document_id}_1", "document_id": document_id, "group_id": group_id,
            "title": "Ledger", "file_name": "ledger.pdf", "chunk_text": "SECRET", **fields}


def record(hits, conversation_id="c1", user_id="ana", **options):
    with usage.workspace_usage_scope(user_id, conversation_id, source=options.pop("source", "orchestration")):
        for hit in hits:
            usage.note_document_use([hit], user_id, **options)


def item(world, scope_key, conversation_id="c1"):
    return world.index.items[(scope_key, f"{scope_key}|{conversation_id}")]


def test_one_item_and_one_turn_per_workspace(world):
    record([group_hit(), group_hit(), group_hit("d2"),
            {"document_id": "p1", "public_workspace_id": "pub"}])
    assert set(world.index.items) == {("group:gx", "group:gx|c1"), ("public:pub", "public:pub|c1")}
    row = item(world, "group:gx")
    assert (row["turn_count"], row["document_count"]) == (1, 2)
    assert row["conversation_title"] == "Bank records"
    assert (row["user_display_name"], row["user_email"]) == ("Ana", "ana@example.test")
    assert row["other_workspaces"] == [{"scope_type": "public", "scope_id": "pub"}]
    assert "SECRET" not in repr(row)

    record([group_hit("d2")])
    row = item(world, "group:gx")
    assert (row["turn_count"], row["document_count"]) == (2, 2)
    assert {entry["document_id"]: entry["turn_count"] for entry in row["documents"]} == {"d1": 1, "d2": 2}


def test_shared_documents_are_listed_for_both_workspaces(world):
    record([group_hit("d-shared")], active_group_ids=["gz", "gy"])
    assert item(world, "group:gx")["documents"][0]["reached_through"] == {"scope_type": "group", "scope_id": "gy"}
    assert item(world, "group:gy")["documents"][0]["relation"] == "shared"
    assert ("group:gz", "group:gz|c1") not in world.index.items

    record([{"document_id": "mine", "user_id": "ben"}])
    assert item(world, "personal:ben")["documents"][0]["relation"] == "owner"
    assert item(world, "personal:ana")["documents"][0]["owned_by"] == {"scope_type": "personal", "scope_id": "ben"}


def test_a_document_reached_in_its_own_group_is_not_shared(world):
    record([group_hit()], active_group_ids=["gx", "gy"])
    assert set(world.index.items) == {("group:gx", "group:gx|c1")}
    assert item(world, "group:gx")["documents"][0]["reached_through"] is None


def test_app_context_collects_and_writes_when_it_closes(world):
    app = Flask(__name__)
    usage.register_workspace_usage_recording(app)
    with app.app_context():
        g.conversation_id = "c1"
        usage.note_document_use([group_hit()], "ana")
        assert not world.index.items
    assert item(world, "group:gx")["sources"] == ["chat"]

    world.index.items.clear()
    with app.app_context():
        usage.note_document_use([group_hit()], "ana")
    assert not world.index.items, "a search outside a conversation is not a conversation's use"


def test_nested_runs(world):
    with usage.workspace_usage_scope("ana", "c1", source="orchestration"):
        with usage.workspace_usage_scope("ana", "c1", source="orchestration"):
            usage.note_document_use([group_hit()], "ana")
        with usage.workspace_usage_scope("ana", "", source="workflow", run_id="r1", workflow_id="w1"):
            usage.set_workspace_usage_conversation("c2")
            usage.note_document_use([group_hit("d2")], "ana")
        with usage.workspace_usage_scope("ana", "", source="workflow", run_id="r2"):
            usage.set_workspace_usage_conversation("c1")
            usage.note_document_use([group_hit("d3")], "ana")
    chat = item(world, "group:gx")
    assert chat["turn_count"] == 1
    assert {entry["document_id"] for entry in chat["documents"]} == {"d1", "d2", "d3"}
    workflow = item(world, "group:gx", "c2")
    assert [entry["document_id"] for entry in workflow["documents"]] == ["d2"]
    assert (workflow["workflow_id"], workflow["sources"]) == ("w1", ["workflow"])


def test_a_run_without_a_conversation_is_recorded_as_the_run(world):
    with usage.workspace_usage_scope("ana", source="workflow", run_id="r1"):
        usage.note_document_use([group_hit()], "ana")
    assert item(world, "group:gx", "r1")["conversation_kind"] == "workflow_run"


def test_shared_conversation_is_listed_instead_of_its_hidden_source(world):
    record([group_hit()], conversation_id="hidden")
    row = item(world, "group:gx", "shared")
    assert (row["conversation_kind"], row["conversation_title"], row["user_id"]) == (
        "collaboration", "Team review", "ben")
    assert row["actor_user_ids"] == ["ana"]
    assert len(world.index.items) == 1


def test_candidate_searches_and_chat_uploads_are_not_use(world):
    with usage.workspace_usage_scope("ana", "c1", source="orchestration"):
        with usage.without_workspace_usage():
            usage.note_document_use([group_hit()], "ana")
        usage.note_document_context_use({"scope": "chat", "document": {"id": "u1", "user_id": "ana"}}, "ana")
    assert not world.index.items


def test_direct_reads_are_use(world):
    with usage.workspace_usage_scope("ana", "c1", source="workflow"):
        usage.note_document_context_use({
            "scope": "group", "group_id": "gy", "document": {"id": "d-shared", "group_id": "gx"},
        }, "ana")
    assert {key for key, _ in world.index.items} == {"group:gx", "group:gy"}


def test_parallel_writers_lose_nothing(world):
    barrier = threading.Barrier(4)
    waited = threading.local()

    def once():
        if not getattr(waited, "done", False):
            waited.done = True
            barrier.wait(timeout=10)

    world.index.before_write = once
    threads = [threading.Thread(target=record, args=([group_hit(f"d{number}")],)) for number in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    row = item(world, "group:gx")
    assert (row["turn_count"], row["document_count"]) == (4, 4)


def test_a_failure_never_reaches_the_turn(world):
    def broken():
        raise RuntimeError("storage is down")

    world.index.before_write = broken
    record([group_hit()])
    usage.note_document_use([group_hit()], "ana", active_group_ids=5)
    assert not world.index.items
    assert world.logs and all("[WORKSPACE_CONVERSATION_USAGE]" in message for message, _ in world.logs)

    with pytest.raises(ValueError, match="the turn's own error"):
        with usage.workspace_usage_scope("ana", "c1", source="workflow"):
            usage.note_document_use([group_hit()], "ana")
            raise ValueError("the turn's own error")


def test_setting_off_reads_and_writes_nothing(world):
    world.settings[usage.USAGE_INDEX_ENABLED_SETTING] = False
    record([group_hit()])
    assert usage.mark_conversation_usage_state("c1", "deleted") == 0
    assert not world.index.items and not world.index.queries


def test_items_outlive_their_conversation(world):
    record([group_hit(), {"document_id": "p1", "public_workspace_id": "pub"}])
    assert usage.mark_conversation_usage_state("c1", usage.deleted_conversation_state(False)) == 2
    assert {row["conversation_state"] for row in world.index.items.values()} == {"deleted"}
    # A turn still finishing when its conversation was deleted must not bring it back.
    record([group_hit("d2")])
    assert item(world, "group:gx")["conversation_state"] == "deleted"
    assert usage.deleted_conversation_state(True, by_retention=True) == "archived"
    assert usage.deleted_conversation_state(False, by_retention=True) == "retention_deleted"


def test_document_list_is_bounded(world, monkeypatch):
    monkeypatch.setattr(usage, "MAX_DOCUMENTS_PER_ITEM", 2)
    record([group_hit("d1"), group_hit("d2"), group_hit("d3")])
    row = item(world, "group:gx")
    assert [entry["document_id"] for entry in row["documents"]] == ["d2", "d3"]
    assert (row["document_count"], row["documents_truncated"]) == (3, True)


def test_listing_is_one_partition_and_metadata_only(world):
    record([group_hit(), {"document_id": "p1", "public_workspace_id": "pub"}])
    world.index.items[("group:gx", "group:gx|c1")]["internal_note"] = "not for readers"
    result = usage.list_workspace_conversation_usage("group", "gx", {
        "page": "1", "page_size": "9999", "user_id": "ana", "document_id": "d1", "state": "active",
        "search": "bank' OR 1=1", "date_from": "2026-01-01", "date_to": "2099-01-01",
    })
    assert (result["total"], result["page_size"], len(result["conversations"])) == (1, 100, 1)
    row = result["conversations"][0]
    assert row["conversation_title"] == "Bank records" and row["other_workspace_count"] == 1
    assert "not for readers" not in repr(row) and "pub" not in repr(row)
    for query, parameters, options in world.index.queries:
        assert options == {"partition_key": "group:gx"}
        assert "bank" not in query and "@search" in query


def test_an_export_reads_one_partition_and_stops_past_its_limit(world):
    record([group_hit()])
    rows = list(usage.iter_workspace_conversation_usage("group", "gx", {"search": "bank"}))
    assert [row["conversation_id"] for row in rows] == ["c1"]
    query, parameters, options = world.index.queries[-1]
    assert options["partition_key"] == "group:gx" and "bank" not in query
    assert {"name": "@limit", "value": usage.USAGE_EXPORT_MAX_ROWS + 1} in parameters


@pytest.mark.parametrize("scope_type", usage.USAGE_SCOPE_TYPES)
def test_a_list_needs_the_index_and_its_own_setting(scope_type):
    own = usage.USAGE_VISIBILITY_SETTINGS[scope_type]
    both = {usage.USAGE_INDEX_ENABLED_SETTING: True, own: True}
    assert usage.workspace_conversation_list_enabled(both, scope_type) is True
    for settings in (None, {}, {own: True}, {usage.USAGE_INDEX_ENABLED_SETTING: True}, {**both, own: "true"}):
        assert usage.workspace_conversation_list_enabled(settings, scope_type) is False
    assert usage.workspace_conversation_list_enabled(both, "other") is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
