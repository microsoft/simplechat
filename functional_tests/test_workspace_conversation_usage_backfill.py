#!/usr/bin/env python3
# test_workspace_conversation_usage_backfill.py
"""
Functional test for adding past conversations to the workspace conversation usage index.
Version: 1.0.354
Implemented in: 1.0.354

This test ensures that saved, archived and deleted conversations are listed for the workspaces
whose documents they used, that only document evidence counts, that what the live recorder wrote
is kept, that a stopped pass carries on where it was, that running again changes nothing, and
that the daily pass reads only what changed. No Azure service is used.
"""

import copy
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from azure.cosmos._cosmos_responses import CosmosDict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_workspace_conversation_usage as usage  # noqa: E402
import functions_workspace_conversation_usage_backfill as backfill  # noqa: E402
from test_support.cosmos_query_guard import assert_cosmos_query_supported  # noqa: E402
from test_workspace_conversation_usage_index import Container, group_hit, item, record, world  # noqa: E402,F401


class Pages:
    """One query's pages, with a continuation token until the last one."""

    def __init__(self, rows, size, start):
        self.rows, self.size, self.at = rows, size, start
        self.continuation_token = None

    def __iter__(self):
        return self

    def __next__(self):
        if self.at >= len(self.rows):
            raise StopIteration
        page = self.rows[self.at:self.at + self.size]
        self.at += self.size
        self.continuation_token = str(self.at) if self.at < len(self.rows) else None
        return iter(copy.deepcopy(page))


class SourceContainer(Container):
    """A conversation or activity container that is read in pages."""

    def __init__(self, items=()):
        super().__init__("id", items)
        self.reads = []
        self.error = None

    def query_items(self, query, parameters, enable_cross_partition_query, max_item_count):
        assert_cosmos_query_supported(query)
        assert "ORDER BY" not in query and enable_cross_partition_query
        values = {entry["name"]: entry["value"] for entry in parameters}
        assert set(re.findall(r"@\w+", query)) == set(values)
        rows = [row for row in self.items.values() if row.get("_ts", 0) >= values.get("@since", 0)]
        if "activity_type" in query:
            rows = [row for row in rows if row["activity_type"] == "conversation_deletion"]
        source = self

        class Query:
            def by_page(self, continuation_token=None):
                source.reads.append((values.get("@since"), continuation_token))
                if source.error:
                    raise source.error
                return Pages(rows, max_item_count, int(continuation_token or 0))
        return Query()

    def upsert_item(self, body):
        self.items[(body["id"], body["id"])] = dict(copy.deepcopy(body), _etag="0")
        return self._response((body["id"], body["id"]))


def document_tag(document_id="d1", scope_type="group", scope_id="gx", **fields):
    return {"category": "document", "document_id": document_id, "title": "Ledger", "file_name": "ledger.pdf",
            "classification": "None", "chunk_ids": ["x"], "scope": {"type": scope_type, "id": scope_id}, **fields}


def conversation(conversation_id, *tags, **fields):
    return {"id": conversation_id, "title": f"About {conversation_id}", "user_id": "ana", "_ts": 100,
            "last_updated": "2026-05-02T10:00:00", "tags": list(tags), **fields}


@pytest.fixture
def past(world, monkeypatch):  # noqa: F811
    world.sources = {}
    for name, attribute, *_rest in backfill.BACKFILL_SOURCES:
        world.sources[name] = SourceContainer()
        setattr(world.config, attribute, world.sources[name])
    world.config.cosmos_settings_container = SourceContainer()
    world.clock = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)

    def now():
        world.clock += timedelta(milliseconds=1)
        return world.clock
    monkeypatch.setattr(backfill, "_now", now)

    def add(source, *items):
        for entry in items:
            world.sources[source].upsert_item(entry)
    world.add = add
    return world


def test_saved_conversations_are_listed_for_each_workspace_they_used(past):
    past.add("conversations", conversation(
        "c1", document_tag(), document_tag("p1", "public", "pub"), {"category": "model", "value": "m"}, "old text tag",
        last_grounded_document_refs=[{"document_id": "d2", "scope": "group", "scope_id": "gx", "file_name": "b.pdf"}],
        created_at="2026-05-01T10:00:00",
    ))
    assert backfill.run_usage_backfill_once() is False

    row = item(past, "group:gx")
    assert [entry["document_id"] for entry in row["documents"]] == ["d1", "d2"]
    assert (row["document_count"], row["turn_count"], row["conversation_state"]) == (2, 0, "active")
    assert (row["first_used_at"], row["last_used_at"]) == ("2026-05-01T10:00:00", "2026-05-02T10:00:00")
    assert (row["user_display_name"], row["conversation_title"]) == ("Ana", "About c1")
    assert row["documents"][0]["classification"] == ""
    assert row["other_workspaces"] == [{"scope_type": "public", "scope_id": "pub"}]
    assert usage.public_usage_row(row)["backfilled"] is True
    assert item(past, "public:pub")["documents"][0]["document_id"] == "p1"


def test_a_workspace_without_a_used_document_is_not_listed(past):
    """A group agent names its group in the context and the lock, whether or not it read a document."""
    contexts = [{"type": "primary", "scope": "group", "id": "agent-group"}]
    past.add("conversations", conversation("c1", context=contexts, locked_contexts=contexts),
             conversation("c2", document_tag(), context=contexts, locked_contexts=contexts))
    past.add("collaboration_conversations", conversation("s1", locked_contexts=contexts))
    backfill.run_usage_backfill_once()
    assert set(past.index.items) == {("group:gx", "group:gx|c2")}


def test_deleted_and_archived_conversations_keep_what_happened_to_them(past):
    def deletion(conversation_id, archived=False, **extra):
        return {"id": f"log-{conversation_id}", "activity_type": "conversation_deletion", "user_id": "ana",
                "timestamp": "2026-06-01T10:00:00", "_ts": 100, "deletion_details": {"is_archived": archived},
                "conversation": {"conversation_id": conversation_id, "title": "Gone", "tags": [document_tag()]},
                "additional_context": extra}
    past.add("activity_log", deletion("user"), deletion("old", deletion_reason="retention_policy"),
             deletion("kept", archived=True, deletion_reason="retention_policy"),
             deletion("team", conversation_kind="collaboration"),
             {"id": "x", "activity_type": "conversation_creation", "_ts": 100})
    past.add("archived_conversations", conversation("copy", document_tag(), archived_at="2026-06-02T10:00:00"))
    backfill.run_usage_backfill_once()
    states = {key[1].split("|")[1]: row["conversation_state"] for key, row in past.index.items.items()}
    assert states == {"user": "deleted", "old": "retention_deleted", "kept": "archived", "team": "deleted", "copy": "archived"}
    assert item(past, "group:gx", "copy")["state_changed_at"] == "2026-06-02T10:00:00"
    assert item(past, "group:gx", "team")["conversation_kind"] == "collaboration"


def test_a_shared_conversation_is_listed_as_itself(past):
    past.add("collaboration_conversations", {"id": "shared", "title": "Team review", "created_by_user_id": "ben"})
    past.add("conversations", conversation("hidden", document_tag(), collaboration_conversation_id="shared"))
    backfill.run_usage_backfill_once()
    row = item(past, "group:gx", "shared")
    assert (row["conversation_title"], row["user_id"], row["conversation_kind"]) == ("Team review", "ben", "collaboration")
    assert len(past.index.items) == 1


def test_recorded_use_is_kept_and_only_missing_documents_are_added(past):
    past.add("conversations", conversation("c1", document_tag(), document_tag("d0")))
    record([group_hit()])
    before = item(past, "group:gx")
    backfill.run_usage_backfill_once()
    row = item(past, "group:gx")
    assert (row["turn_count"], row["last_used_at"], row["sources"]) == (1, before["last_used_at"], ["orchestration"])
    assert [(entry["document_id"], entry["turn_count"]) for entry in row["documents"]] == [("d0", 0), ("d1", 1)]
    assert row["first_used_at"] == "2026-05-02T10:00:00"

    record([group_hit("d0")])
    assert (item(past, "group:gx")["document_count"], item(past, "group:gx")["turn_count"]) == (2, 2)


def test_a_turn_that_writes_at_the_same_time_is_not_lost(past):
    past.add("conversations", conversation("c1", document_tag("d0")))

    def live_turn():
        past.index.before_write = None
        record([group_hit()])
    past.index.before_write = live_turn
    backfill.run_usage_backfill_once()
    row = item(past, "group:gx")
    assert [(entry["document_id"], entry["turn_count"]) for entry in row["documents"]] == [("d0", 0), ("d1", 1)]
    assert row["turn_count"] == 1
    assert backfill.get_usage_backfill_status()["counts"]["conversations"] == {"read": 1, "written": 1, "failed": 0}


def test_settings_items_come_back_as_sdk_responses(past):
    """The state container answers as azure-cosmos does, and progress survives the round trip."""
    saved = past.config.cosmos_settings_container.upsert_item({"id": "x", "value": 1})
    assert isinstance(saved, CosmosDict)
    assert isinstance(past.config.cosmos_settings_container.read_item(item="x", partition_key="x"), CosmosDict)
    requested_at = backfill.request_usage_backfill()
    backfill.run_usage_backfill_once()
    assert backfill.get_usage_backfill_status()["started_at"] > requested_at


def test_running_again_writes_nothing(past):
    past.add("conversations", *(conversation(f"c{n}", document_tag()) for n in range(3)))
    backfill.run_usage_backfill_once()
    writes = past.index.writes
    backfill.request_usage_backfill()
    assert backfill.get_usage_backfill_status()["status"] == "requested"
    backfill.run_usage_backfill_once()
    assert past.index.writes == writes == 3
    status = backfill.get_usage_backfill_status()
    assert (status["status"], status["mode"]) == ("completed", "full")
    assert status["counts"]["conversations"] == {"read": 3, "written": 0, "failed": 0}


def test_a_stopped_pass_carries_on_from_its_saved_place(past, monkeypatch):
    monkeypatch.setattr(backfill, "BACKFILL_PAGE_SIZE", 2)
    past.add("conversations", *(conversation(f"c{n}", document_tag()) for n in range(5)))
    assert backfill.run_usage_backfill_once(budget_seconds=0) is True
    assert len(past.index.items) == 2
    assert backfill.get_usage_backfill_status()["current_source"] == "conversations"
    while backfill.run_usage_backfill_once(budget_seconds=0):
        pass
    assert len(past.index.items) == 5
    assert [token for _since, token in past.sources["conversations"].reads] == [None, "2", "4"]
    assert backfill.get_usage_backfill_status()["counts"]["conversations"]["read"] == 5


def test_the_daily_pass_reads_only_changes_and_finds_renames_and_missed_deletions(past):
    past.add("conversations", conversation("c1", document_tag()), conversation("c2", document_tag()))
    backfill.run_usage_backfill_once()
    started = datetime.fromisoformat(backfill.get_usage_backfill_status()["started_at"])
    reads = len(past.sources["conversations"].reads)
    past.clock += timedelta(hours=23)
    backfill.run_usage_backfill_once()
    assert len(past.sources["conversations"].reads) == reads, "the next pass is not due yet"

    later = int(started.timestamp()) + 10
    past.add("conversations", conversation("c1", document_tag(), title="Renamed", _ts=later))
    past.add("activity_log", {
        "id": "log", "activity_type": "conversation_deletion", "user_id": "ana", "timestamp": "2026-12-22T12:00:00",
        "_ts": later, "conversation": {"conversation_id": "c2", "title": "About c2", "tags": [document_tag()]},
    })
    past.clock += timedelta(hours=2)
    backfill.run_usage_backfill_once()
    status = backfill.get_usage_backfill_status()
    assert (status["mode"], status["counts"]["conversations"]["read"]) == ("changes", 1)
    assert past.sources["conversations"].reads[-1][0] == int((started - timedelta(hours=1)).timestamp())
    assert item(past, "group:gx")["conversation_title"] == "Renamed"
    assert item(past, "group:gx", "c2")["conversation_state"] == "deleted"
    assert status["full_completed_at"] < status["completed_at"]


def test_one_bad_conversation_or_page_does_not_stop_the_rest(past):
    past.add("conversations", conversation("bad", document_tag(), last_grounded_document_refs=7),
             conversation("good", document_tag()))
    past.sources["archived_conversations"].error = RuntimeError("secret detail")
    assert backfill.run_usage_backfill_once() is False
    status = backfill.get_usage_backfill_status()
    assert (status["status"], status["current_source"]) == ("running", "archived_conversations")
    assert status["counts"]["conversations"] == {"read": 2, "written": 1, "failed": 1}
    assert "secret detail" not in repr(past.logs)

    past.sources["archived_conversations"].error = None
    backfill.run_usage_backfill_once()
    assert backfill.get_usage_backfill_status()["status"] == "completed"


def test_a_full_document_list_is_not_counted_twice(past):
    tags = [document_tag(f"d{n}") for n in range(usage.MAX_DOCUMENTS_PER_ITEM + 5)]
    past.add("conversations", conversation("c1", *tags))
    for _run in range(2):
        backfill.request_usage_backfill()
        backfill.run_usage_backfill_once()
    row = item(past, "group:gx")
    assert (len(row["documents"]), row["document_count"]) == (usage.MAX_DOCUMENTS_PER_ITEM, len(tags))
    assert row["documents_truncated"] is True


def test_nothing_is_read_while_the_index_is_off(past):
    past.settings[usage.USAGE_INDEX_ENABLED_SETTING] = False
    past.add("conversations", conversation("c1", document_tag()))
    assert backfill.run_usage_backfill_once() is False
    assert not past.index.items and not past.sources["conversations"].reads
    assert backfill.get_usage_backfill_status() == {"status": "not_started"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
