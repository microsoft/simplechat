#!/usr/bin/env python3
# test_workspace_archive_job.py
"""
Functional test for building a workspace archive package through the data management engine.
Version: 1.0.490
Implemented in: 1.0.392

This test ensures that a package holds every document version, prompt, group memory and used
conversation, that nothing which is missing or failed is presented as complete, that a stopped or
failed job carries on without copying finished items again, that a package is sealed only after
every file was read back and matched, that starting one is refused when the result could not be trusted,
and that the group is read-only while its package is built and is archived or reopened when it ends.
"""

import copy
import hashlib
import json
import re
import sys
import types
from pathlib import Path

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError, CosmosResourceExistsError, CosmosResourceNotFoundError,
)
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from functions_message_masking import apply_message_mask_action
from test_support.cosmos_query_guard import assert_cosmos_query_supported

LOADED = (
    "functions_data_management", "functions_workspace_archive", "functions_workspace_archive_approval",
    "functions_workspace_archive_package", "functions_workspace_archive_state", "functions_legal_hold",
    "functions_case_records", "functions_workspace_conversation_usage", "public_errors",
)
CONTAINERS = {
    "cosmos_data_management_jobs_container": "id", "cosmos_data_management_job_items_container": "job_id",
    "cosmos_approvals_container": "group_id", "cosmos_settings_container": "id", "cosmos_activity_logs_container": "user_id",
    "cosmos_group_documents_container": "id", "cosmos_group_prompts_container": "id",
    "cosmos_agent_facts_container": "scope_id", "cosmos_group_follow_ups_container": "group_id",
    "cosmos_group_monitoring_records_container": "group_id",
    "cosmos_workspace_conversation_usage_container": "scope_key",
    "cosmos_conversations_container": "id", "cosmos_messages_container": "conversation_id",
    "cosmos_collaboration_conversations_container": "id", "cosmos_collaboration_messages_container": "conversation_id",
    "cosmos_group_conversations_container": "id", "cosmos_group_messages_container": "conversation_id",
    "cosmos_archived_conversations_container": "id", "cosmos_archived_messages_container": "conversation_id",
    "cosmos_case_conversation_records_container": "record_key",
    "cosmos_thoughts_container": "user_id", "cosmos_archived_thoughts_container": "user_id",
    "cosmos_personal_workflow_runs_container": "user_id", "cosmos_group_workflow_runs_container": "group_id",
}


class Cosmos:
    """A container that answers the equality queries the archive sends, by partition and ETag."""

    def __init__(self, partition):
        self.partition, self.rows, self.queries, self.fail = partition, {}, [], None
        self.version = 0

    def add(self, *rows):
        for row in rows:
            self._store(row)

    def _store(self, row):
        self.version += 1
        saved = {**copy.deepcopy(dict(row)), "_etag": str(self.version), "_ts": 1}
        self.rows[(saved.get(self.partition), saved["id"])] = saved
        return CosmosDict(copy.deepcopy(saved), response_headers={})

    def read_item(self, item, partition_key, response_hook=None):
        if self.fail:
            raise self.fail
        if (partition_key, item) not in self.rows:
            raise CosmosResourceNotFoundError(message="missing")
        return CosmosDict(copy.deepcopy(self.rows[(partition_key, item)]), response_headers={})

    def create_item(self, body, response_hook=None):
        if (body.get(self.partition), body["id"]) in self.rows:
            raise CosmosResourceExistsError(message="exists")
        return self._store(body)

    def upsert_item(self, body):
        return self._store(body)

    def replace_item(self, item, body, etag=None, match_condition=None, response_hook=None):
        current = self.rows.get((body.get(self.partition), item))
        if current is None or (etag and current["_etag"] != etag):
            raise CosmosAccessConditionFailedError(message="changed")
        return self._store(body)

    def query_items(self, query, parameters=(), partition_key=None, enable_cross_partition_query=False, **_options):
        assert_cosmos_query_supported(query, ())
        assert partition_key is not None or enable_cross_partition_query
        if self.fail:
            raise self.fail
        self.queries.append(query)
        values = {entry["name"]: entry["value"] for entry in parameters}

        def field(row, path):
            for part in path.split("."):
                row = row.get(part) if isinstance(row, dict) else None
            return row
        rows = [row for (partition, _), row in self.rows.items() if partition_key in (None, partition)]
        equals = r"c\.([\w.]+) = (?:(@\w+)|'([^']*)')"

        def matches(row, clause):
            path, name, literal = clause
            return field(row, path) == (values[name] if name else literal)
        for choice in re.findall(r"\(([^()]* OR [^()]*)\)", query):
            rows = [row for row in rows if any(matches(row, clause) for clause in re.findall(equals, choice))]
            query = query.replace(choice, "")
        rows = [row for row in rows if all(matches(row, clause) for clause in re.findall(equals, query))]
        for name, path in re.findall(r"ARRAY_CONTAINS\((@\w+), c\.([\w.]+)\)", query):
            rows = [row for row in rows if field(row, path) in values[name]]
        value = re.search(r"SELECT VALUE c\.(\w+)", query)
        return iter([copy.deepcopy(row[value.group(1)] if value else row) for row in rows])


class Groups:
    """The one group, as the approval code finds, changes and searches for it."""

    def __init__(self, state):
        self.state = state

    def find(self, group_id):
        return copy.deepcopy(self.state.group) if group_id == self.state.group["id"] else None

    def change(self, group_id, apply, *, cache_reason):
        group = self.find(group_id)
        if group is not None:
            self.state.group = apply(group)
        return self.find(group_id)

    def query_items(self, query, parameters, enable_cross_partition_query):
        assert_cosmos_query_supported(query, ())
        assert "c.lifecycle.archive.state = @state" in query
        marker = marked(self.state)
        return iter([copy.deepcopy(self.state.group)] if marker and marker["state"] == parameters[0]["value"] else [])


def marked(world):
    """The group's archive marker."""
    return (world.group.get("lifecycle") or {}).get("archive")


class Blobs:
    """One storage account: containers of blobs with metadata."""
    url = "https://Packages.example/?sig=SECRET"

    def __init__(self):
        self.data, self.metadata, self.writes, self.on_write, self.on_read = {}, {}, [], None, None
        self.public_access, self.created = None, False

    def put(self, container, name, data, **metadata):
        self.data[(container, name)], self.metadata[(container, name)] = data, metadata

    def get_blob_client(self, container, blob):
        account, key = self, (container, blob)

        class Client:
            def get_blob_properties(self):
                if key not in account.data:
                    raise ResourceNotFoundError()
                return types.SimpleNamespace(size=len(account.data[key]), metadata=account.metadata[key])

            def download_blob(self):
                if key not in account.data:
                    raise ResourceNotFoundError()
                if account.on_read:
                    account.on_read(blob)
                data = account.data[key]
                return types.SimpleNamespace(chunks=lambda: iter([data[:3], data[3:]]))
        return Client()

    def get_container_client(self, name):
        account = self

        class Container:
            def exists(self):
                return account.created

            def create_container(self):
                account.created = True

            def get_container_properties(self):
                return types.SimpleNamespace(public_access=account.public_access)

            def upload_blob(self, name, data, overwrite, content_settings):
                body = data if isinstance(data, bytes) else b"".join(data)
                if account.on_write:
                    account.on_write(name)
                account.writes.append(name)
                account.put("archives", name, body)

            def get_blob_client(self, blob):
                return account.get_blob_client("archives", blob)

            def delete_blob(self, blob):
                if account.data.pop(("archives", blob), None) is None:
                    raise ResourceNotFoundError()

            def list_blobs(self, name_starts_with, include):
                return [
                    types.SimpleNamespace(name=blob, metadata=account.metadata[(container, blob)])
                    for container, blob in list(account.data) if container == "archives" and blob.startswith(name_starts_with)
                ]
        return Container()


@pytest.fixture
def world(monkeypatch):
    state = types.SimpleNamespace(
        settings={"enable_workspace_archive": True, "enable_workspace_conversation_usage_index": True},
        backfill={"full_completed_at": "2026-12-01", "counts": {"conversations": {"failed": 0}}},
        activity=[], notices=[], documents=Blobs(), archives=Blobs(),
        group={"id": "g1", "name": "Case 7", "workspace_type": "legal", "owner": {"id": "olga"}, "users": [{"userId": "uma"}],
               "model_endpoints": [{"auth": {"api_key": "SECRET"}}], "_etag": "1"},
    )
    groups = Groups(state)
    state.cosmos = {name: Cosmos(partition) for name, partition in CONTAINERS.items()}

    def module(name, **values):
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)

    module("config", CLIENTS={"storage_account_office_docs_client": state.documents}, VERSION="1.0.test",
           storage_account_group_documents_container_name="group-documents",
           cosmos_groups_container=groups, **state.cosmos)
    module("functions_appinsights", log_event=lambda *args, **kwargs: None)
    module("functions_activity_logging", log_workspace_archive_event=lambda event, **fields: state.activity.append((event, fields)),
           log_group_status_change=lambda **fields: state.activity.append((fields["new_status"], fields)),
           log_legal_hold_placed=lambda **fields: state.activity.append(("held", fields)))
    module("functions_approvals", TYPE_ARCHIVE_WORKSPACE="archive_workspace", create_approval_request=None,
           find_pending_group_request=lambda *_scope: None)
    module("functions_notifications", create_notification=lambda **fields: state.notices.append((fields["user_id"], fields["title"])))
    module("functions_group", find_group_by_id=groups.find, update_group_document_with_etag_guard=groups.change)
    module("functions_settings", get_settings=lambda: state.settings)
    module("functions_workspace_conversation_usage_backfill", get_usage_backfill_status=lambda: state.backfill)
    module("functions_cosmos_throughput", CosmosThroughputError=type("CosmosThroughputError", (Exception,), {}),
           get_container_throughput=None, get_database_throughput=None, set_database_throughput=None)
    for name in LOADED:
        monkeypatch.delitem(sys.modules, name, raising=False)
    import functions_data_management
    import functions_workspace_archive
    import functions_workspace_archive_approval
    state.engine, state.archive = functions_data_management, functions_workspace_archive
    state.approval = functions_workspace_archive_approval
    monkeypatch.setattr(state.engine, "build_backup_storage_client", lambda settings: state.archives)
    # Saves at every step, so a stop can be placed anywhere.
    monkeypatch.setattr(state.archive, "HEARTBEAT_SECONDS", 0)
    fill(state)
    yield state
    for name in LOADED:
        sys.modules.pop(name, None)


def use(world, conversation_id, **fields):
    world.cosmos["cosmos_workspace_conversation_usage_container"].add({
        "id": f"group:g1|{conversation_id}", "scope_key": "group:g1", "conversation_id": conversation_id,
        "conversation_kind": "personal", "conversation_state": "active", "conversation_title": conversation_id,
        "user_id": "uma", "documents": [{"document_id": "v2"}], "other_workspaces": [], **fields,
    })


def fill(world):
    """Two versions of one document, and one conversation of each kind."""
    cosmos = world.cosmos
    cosmos["cosmos_group_documents_container"].add(
        {"id": "v1", "group_id": "g1", "file_name": "report.pdf", "version": 1, "revision_family_id": "v1",
         "blob_path": "g1/v1/v1/report.pdf", "is_current_version": False},
        {"id": "v2", "group_id": "g1", "file_name": "report.pdf", "version": 2, "revision_family_id": "v1",
         "blob_path": "g1/report.pdf", "is_current_version": True},
        {"id": "elsewhere", "group_id": "g2", "file_name": "secret.pdf", "blob_path": "g2/secret.pdf"},
    )
    world.documents.put("group-documents", "g1/v1/v1/report.pdf", b"first version", document_id="v1")
    world.documents.put("group-documents", "g1/report.pdf", b"second version", document_id="v2")
    cosmos["cosmos_group_prompts_container"].add(
        {"id": "p1", "group_id": "g1", "type": "group_prompt", "content": "Summarize"},
        {"id": "p2", "group_id": "g2", "type": "group_prompt", "content": "Other"},
    )
    cosmos["cosmos_agent_facts_container"].add(
        {"id": "f1", "scope_id": "g1", "scope_type": "group", "value": "Fact", "value_embedding": [0.1]},
        {"id": "f2", "scope_id": "uma", "scope_type": "user", "conversation_id": "mine", "value": "Tied"},
    )
    cosmos["cosmos_group_follow_ups_container"].add(
        {"id": "n2", "group_id": "g1", "record_type": "note", "follow_up_id": "w1", "kind": "closed", "at": "2026-12-02"},
        {"id": "w1", "group_id": "g1", "record_type": "follow_up", "title": "Signed amendment", "status": "closed"},
        {"id": "n1", "group_id": "g1", "record_type": "note", "follow_up_id": "w1", "kind": "created", "at": "2026-12-01"},
        {"id": "w2", "group_id": "g2", "record_type": "follow_up", "title": "Private to g2", "status": "open"},
    )
    cosmos["cosmos_group_monitoring_records_container"].add(
        {"id": "f_2", "group_id": "g1", "record_type": "finding", "state": "dismissed", "found_at": "2026-12-02"},
        {"id": "monitor", "group_id": "g1", "record_type": "monitor", "state": "off"},
        {"id": "f_1", "group_id": "g1", "record_type": "finding", "state": "new", "found_at": "2026-12-01"},
        {"id": "f_3", "group_id": "g2", "record_type": "finding", "state": "new", "found_at": "2026-12-01"},
        {"id": "w_1", "group_id": "g1", "record_type": "outside_search", "source": "web", "text": "final rule", "state": "answered"},
        {"id": "s_1", "group_id": "g1", "record_type": "seen_result", "source": "web", "address": "https://agency.example/rule"},
        {"id": "c_1", "group_id": "g1", "record_type": "outside_check", "source": "web", "follow_up_id": "w1"},
        {"id": "w_2", "group_id": "g1", "record_type": "outside_search", "source": "agent:clerk", "text": "{}", "state": "answered"},
        {"id": "s_2", "group_id": "g1", "record_type": "seen_result", "source": "agent:clerk", "address": "24-cv-118"},
        {"id": "c_2", "group_id": "g1", "record_type": "outside_check", "source": "agent:clerk", "follow_up_id": "w1"},
    )
    cosmos["cosmos_conversations_container"].add(
        {"id": "mine", "user_id": "uma"}, {"id": "hidden", "user_id": "uma"}, {"id": "unrelated", "user_id": "uma"},
    )
    cosmos["cosmos_messages_container"].add(
        {"id": "m1", "conversation_id": "mine", "content": "Who?"},
        {"id": "m2", "conversation_id": "mine", "content": "Removed", "metadata": {"is_deleted": True}},
        {"id": "m3", "conversation_id": "hidden", "content": "AI turn"},
        {"id": "m4", "conversation_id": "unrelated", "content": "Private"},
    )
    cosmos["cosmos_thoughts_container"].add({"id": "t1", "user_id": "uma", "conversation_id": "mine", "content": "step"})
    cosmos["cosmos_collaboration_conversations_container"].add({"id": "shared", "source_conversation_id": "hidden"})
    cosmos["cosmos_collaboration_messages_container"].add({"id": "c1", "conversation_id": "shared", "content": "Hi"})
    cosmos["cosmos_archived_conversations_container"].add({"id": "kept", "user_id": "uma", "archived_at": "x"})
    cosmos["cosmos_archived_messages_container"].add({"id": "a1", "conversation_id": "kept", "content": "Old"})
    cosmos["cosmos_group_workflow_runs_container"].add({"id": "run1", "group_id": "g1", "status": "completed"})
    use(world, "mine", other_workspaces=[{"scope_type": "group", "scope_id": "g2"}])
    use(world, "shared", conversation_kind="collaboration")
    use(world, "kept", conversation_state="archived")
    use(world, "gone", conversation_state="deleted")
    use(world, "run1", conversation_kind="workflow_run")


def approved(world, archive_id="a1", legal_hold="turned_off", **fields):
    """The stored request, as it is once Olga has approved what Ada asked for."""
    approval = {
        "id": f"approval-{archive_id}", "group_id": "g1", "request_type": "archive_workspace", "status": "approved",
        "requester_id": "ada", "requester_email": "ada@example.com", "requester_name": "Ada", "reason": "Case closed",
        "approved_by_id": "olga", "approved_by_email": "olga@example.com", "approved_by_name": "Olga", "approved_at": "2026-12-02T12:00:00",
        "metadata": {"archive_id": archive_id, "case_number": "7", "legal_hold": legal_hold}, **fields,
    }
    world.cosmos["cosmos_approvals_container"].add(approval)
    return approval


def queue(world):
    return lambda plan, archive_id: world.engine.queue_data_management_job(
        "workspace_archive", requested_by="ada", requested_by_email="ada@example.com",
        options={"archive_plan": plan}, occurrence_id=archive_id,
    )


def start(world, **request):
    return world.approval.start_approved_archive(approved(world, **request), queue(world))["id"]


OLGA = {"user_id": "olga", "user_email": "", "user_name": "Olga"}


def events(world):
    return [event for event, _ in world.activity]


def run(world, archive_id=None):
    archive_id = archive_id or start(world)
    world.engine.process_data_management_job(archive_id)
    return archive_id, world.archive.public_workspace_archive(world.engine.get_data_management_job(archive_id))


def package(world, archive_id):
    prefix = f"g1/{archive_id}/"
    return {name[len(prefix):]: data for (container, name), data in world.archives.data.items() if name.startswith(prefix)}


def rows(data):
    return [json.loads(line) for line in data.splitlines()]


def test_a_package_holds_everything_the_group_has_and_nothing_else(world):
    archive_id, archive = run(world)
    assert archive["status"] == "completed" and archive["ready"] is True, archive
    assert archive["completeness"] == "complete" and archive["progress"]["percent_complete"] == 100
    files = package(world, archive_id)
    assert files["documents/v1/v1/original.pdf"] == b"first version"
    assert files["documents/v1/v2/original.pdf"] == b"second version"
    assert [prompt["id"] for prompt in json.loads(files["prompts/prompts.json"])] == ["p1"]
    assert json.loads(files["agent_memory/facts.json"]) == [{"id": "f1", "scope_id": "g1", "scope_type": "group", "value": "Fact"}]
    # Closed follow-ups are included, with their history oldest first.
    assert json.loads(files["follow_ups/follow_ups.json"]) == [{
        "id": "w1", "group_id": "g1", "record_type": "follow_up", "title": "Signed amendment", "status": "closed"}]
    assert [note["id"] for note in rows(files["follow_ups/notes.jsonl"])] == ["n1", "n2"]
    # Every finding is included, whatever was decided about it, with the setup that found it.
    assert json.loads(files["monitoring/monitor.json"]) == {"id": "monitor", "group_id": "g1", "record_type": "monitor", "state": "off"}
    assert [row["id"] for row in rows(files["monitoring/findings.jsonl"])] == ["f_1", "f_2"]
    # So is each text that was sent to a web search, and what came of it.
    assert rows(files["monitoring/web_searches.jsonl"])[0]["text"] == "final rule"
    assert [[row["id"] for row in rows(files[f"monitoring/{name}.jsonl"])] for name in ("web_searches", "web_results", "web_checks")] == [
        ["w_1"], ["s_1"], ["c_1"]]
    # What was asked of the group's agents is in files of its own.
    assert [[row["id"] for row in rows(files[f"monitoring/{name}.jsonl"])] for name in ("agent_requests", "agent_results", "agent_checks")] == [
        ["w_2"], ["s_2"], ["c_2"]]
    # A deleted message is part of the record.
    assert [row["id"] for row in rows(files["conversations/mine/conversations/messages.jsonl"])] == ["m1", "m2"]
    assert rows(files["conversations/mine/thoughts.jsonl"])[0]["id"] == "t1"
    assert rows(files["conversations/mine/agent_facts.jsonl"])[0]["id"] == "f2"
    assert rows(files["conversations/shared/collaboration/messages.jsonl"])[0]["id"] == "c1"
    assert rows(files["conversations/shared/source/hidden/conversations/messages.jsonl"])[0]["id"] == "m3"
    assert rows(files["conversations/kept/archived/messages.jsonl"])[0]["id"] == "a1"
    assert json.loads(files["conversations/run1/workflow_run.json"])["status"] == "completed"
    # Credentials are not copied, and the package says which fields of the group were left out.
    assert json.loads(files["workspace/fields_not_copied.json"]) == ["model_endpoints"]
    assert json.loads(files["workspace/group.json"])["workspace_type"] == "legal"
    everything = b"".join(files.values())
    for outside in (b"SECRET", b"secret.pdf", b"Private", b"_etag", b"value_embedding"):
        assert outside not in everything


def test_the_indexes_and_the_manifest_say_what_is_in_the_package(world):
    archive_id, archive = run(world)
    files = package(world, archive_id)
    index = {row["conversation_id"]: row for row in json.loads(files["conversations/index.json"])}
    assert index["mine"]["other_workspaces"] == [{"scope_type": "group", "scope_id": "g2"}]
    # Deleted before the archive: not a gap, but its row says which documents it used.
    assert (index["gone"]["outcome"], index["gone"]["reason"]) == ("absent", "deleted_before_the_archive")
    assert json.loads(files["conversations/gone/usage.json"])["documents"] == [{"document_id": "v2"}]
    manifest = json.loads(files["manifest.json"])
    assert {entry["path"] for entry in manifest["files"]} == set(files) - {"manifest.json", "manifest.sha256"}
    assert {"chat_attachment_files", "related_cases", "workspace_agreement_acceptances"} <= set(manifest["not_included"])
    assert "case_conversation_records" not in manifest["not_included"]
    assert manifest["notes"] == ["group_was_read_only_while_building", "group_documents_could_be_used_in_chat_while_building",
                                 "messages_after_the_approval_were_left_out"]
    assert manifest["archive"]["content_until"] == "2026-12-02T12:00:00"
    assert manifest["archive"]["case_number"] == "7" and manifest["archive"]["requested_by"]["user_id"] == "ada"
    assert archive["manifest_sha256"] in files["manifest.sha256"].decode()
    # The seal is the last thing written.
    assert world.archives.writes[-1].endswith("manifest.sha256")
    assert events(world) == ["locked", "approved", "sealed", "archived"]
    assert world.activity[-1][1]["details"]["manifest_sha256"] == archive["manifest_sha256"]
    # The group says where it went, and stays read-only.
    assert (world.group["status"], marked(world)["state"]) == ("locked", "archived")
    assert marked(world)["manifest_sha256"] == archive["manifest_sha256"]
    assert manifest["archive"]["approved_by"]["user_id"] == "olga" and manifest["archive"]["approval_id"] == "approval-a1"


@pytest.mark.parametrize("break_it, reason", [
    (lambda w: w.documents.data.pop(("group-documents", "g1/v1/v1/report.pdf")), "original_missing"),
    # Archiving the older version failed at upload, so both records name the newer file.
    (lambda w: w.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(blob_path="g1/report.pdf"),
     "original_replaced_by_another_version"),
    (lambda w: w.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(xsd_sha256="0" * 64),
     "original_differs_from_recorded_hash"),
    (lambda w: w.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(version_receipt={"schema": 1, "sha256": "0" * 64}),
     "original_differs_from_recorded_hash"),
    # Screening keeps the file in its own storage until a reviewer releases the document.
    (lambda w: w.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(blob_path=None, content_screening={"state": "review"}),
     "original_held_by_screening"),
    (lambda w: w.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(blob_path=None, source_file_available=True),
     "original_location_missing"),
    (lambda w: w.cosmos["cosmos_conversations_container"].rows.pop(("mine", "mine")), "conversation_missing"),
    (lambda w: w.cosmos["cosmos_conversations_container"].rows.pop(("hidden", "hidden")), "source_conversation_missing"),
    (lambda w: w.cosmos["cosmos_group_workflow_runs_container"].rows.clear(), "workflow_run_missing"),
])
def test_what_should_be_there_and_is_not_is_a_named_gap(world, break_it, reason):
    break_it(world)
    archive_id, archive = run(world)
    assert archive["status"] == "completed_with_warnings" and archive["completeness"] == "gaps"
    assert [gap["reason"] for gap in archive["gaps"]] == [reason]
    manifest = json.loads(package(world, archive_id)["manifest.json"])
    assert manifest["completeness"] == "gaps" and [gap["reason"] for gap in manifest["gaps"]] == [reason]
    if reason == "original_replaced_by_another_version":
        assert "documents/v1/v1/original.pdf" not in package(world, archive_id)


# --- a legal workspace's own copy of a conversation -------------------------

def remove_after_keeping(world, *names):
    """One conversation is copied to the case record, then the person removes it from their list."""
    world.settings["enable_legal_case_records"] = True
    world.group["lifecycle"] = {"legal": {"since": "2026-11-01T00:00:00+00:00", "origin": "created"}}
    cosmos = world.cosmos
    cosmos["cosmos_messages_container"].rows.clear()
    for message_id, conversation_id, role, at in (
        ("m1", "mine", "user", "2026-12-01T10:00:00"), ("m2", "mine", "assistant", "2026-12-01T10:01:00"),
        ("late", "mine", "user", "2026-12-03T10:00:00"), ("m3", "hidden", "user", "2026-12-01T10:00:00"),
    ):
        cosmos["cosmos_messages_container"].add(
            {"id": message_id, "conversation_id": conversation_id, "role": role, "timestamp": at, "content": message_id})
    cosmos["cosmos_thoughts_container"].add(
        {"id": "t1", "user_id": "uma", "conversation_id": "mine", "message_id": "m2", "content": "step"})
    used = {"scope_type": "group", "scope_id": "g1", "first_used_at": "2026-12-01T10:00:30+00:00",
            "last_used_at": "2026-12-01T10:00:30+00:00"}
    use(world, "mine", **used)
    use(world, "shared", conversation_kind="collaboration", **used)
    records = sys.modules["functions_case_records"]
    for name in names:
        assert records.sync_case_record(world.group, name) is not None
        use(world, name, **used, conversation_state="deleted",
            conversation_kind="collaboration" if name == "shared" else "personal")
        source = "hidden" if name == "shared" else name
        for container in ("cosmos_conversations_container", "cosmos_collaboration_conversations_container"):
            cosmos[container].rows.pop((name, name), None)
            cosmos[container].rows.pop((source, source), None)
        for container in ("cosmos_messages_container", "cosmos_collaboration_messages_container", "cosmos_thoughts_container"):
            rows = cosmos[container].rows
            for key in [key for key, row in rows.items() if row["conversation_id"] in (name, source)]:
                rows.pop(key)


def conversation_row(files, conversation_id):
    return next(row for row in json.loads(files["conversations/index.json"]) if row["conversation_id"] == conversation_id)


def test_a_removed_conversation_is_in_the_package_from_the_cases_own_copy(world):
    remove_after_keeping(world, "mine", "shared")
    archive_id, archive = run(world)
    assert archive["completeness"] == "complete", archive["gaps"]
    files = package(world, archive_id)
    messages = [json.loads(line) for line in files["conversations/mine/case_record/messages.jsonl"].splitlines()]
    assert sorted(message["id"] for message in messages) == ["m1", "m2"]
    # As it was stored, with what is known about the copy beside it.
    assert messages[0]["content"] == messages[0]["id"] and messages[0]["case_record"]["sha256"]
    assert b'"t1"' in files["conversations/mine/case_record/thoughts.jsonl"]
    assert json.loads(files["conversations/mine/case_record/record.json"])["group_id"] == "g1"
    row = conversation_row(files, "mine")
    # One message is from after the approval.
    assert (row["copied_from"], row["left_out_after_approval"], row["changed_after_approval"]) == ("case_record", 1, 0)
    assert b'"m3"' in files["conversations/shared/case_record/messages.jsonl"]


def test_a_conversation_that_still_exists_is_copied_from_itself_and_counted_once(world):
    remove_after_keeping(world)
    archive_id, archive = run(world)
    assert archive["completeness"] == "complete", archive["gaps"]
    files = package(world, archive_id)
    row = conversation_row(files, "mine")
    assert "copied_from" not in row and row["left_out_after_approval"] == 1
    # The case's copy was brought up to date for the package, although the group is locked.
    assert b'"m2"' in files["conversations/mine/case_record/messages.jsonl"]


@pytest.mark.parametrize("change, reason", [
    (lambda header: header["sync"].update(pending=True), "case_record_incomplete"),
    (lambda header: header.update(too_large=["message|conversations:mine|m9"]), "case_record_incomplete"),
    (lambda header: header.update(complete_from_first_use=False), "case_record_incomplete"),
    # A later turn used the group and was never copied.
    (lambda header: header["sync"].update(synced_at="2026-12-01T09:00:00+00:00"), "case_record_incomplete"),
])
def test_a_removed_conversation_that_was_not_kept_in_full_is_a_named_gap(world, change, reason):
    remove_after_keeping(world, "mine")
    change(world.cosmos["cosmos_case_conversation_records_container"].rows[("group:g1|mine", "record")])
    archive_id, archive = run(world)
    assert [(gap["id"], gap["reason"]) for gap in archive["gaps"]] == [("mine", reason)]
    assert "conversations/mine/case_record/messages.jsonl" in package(world, archive_id)


def test_a_removed_shared_conversation_without_its_hidden_source_is_a_gap(world):
    remove_after_keeping(world, "shared")
    rows = world.cosmos["cosmos_case_conversation_records_container"].rows
    del rows[("group:g1|shared", "conversation|conversations:hidden")]
    _, archive = run(world)
    assert [(gap["id"], gap["reason"]) for gap in archive["gaps"]] == [("shared", "source_conversation_missing")]


def test_a_record_that_can_not_be_brought_up_to_date_fails_the_item_and_a_retry_finishes_it(world):
    remove_after_keeping(world)
    records = world.cosmos["cosmos_case_conversation_records_container"]
    records.fail = RuntimeError("busy")
    archive_id, archive = run(world)
    assert archive["status"] == "failed" and "manifest.sha256" not in package(world, archive_id)
    records.fail = None
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    run(world, archive_id)
    assert b'"m2"' in package(world, archive_id)["conversations/mine/case_record/messages.jsonl"]
    assert "manifest.sha256" in package(world, archive_id)


def test_a_copy_made_before_copying_was_turned_off_is_still_used(world):
    remove_after_keeping(world, "mine")
    world.settings["enable_legal_case_records"] = False
    archive_id, archive = run(world)
    assert archive["completeness"] == "complete", archive["gaps"]
    assert conversation_row(package(world, archive_id), "mine")["copied_from"] == "case_record"


def test_two_versions_on_one_unstamped_file_are_not_guessed(world):
    world.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")]["blob_path"] = "g1/report.pdf"
    world.documents.put("group-documents", "g1/report.pdf", b"whose?")
    _, archive = run(world)
    assert [gap["reason"] for gap in archive["gaps"]] == ["original_shared_with_another_version"] * 2


def receive(world, document_id, data):
    record = world.cosmos["cosmos_group_documents_container"].rows[(document_id, document_id)]
    record["version_receipt"] = {"schema": 1, "sha256": hashlib.sha256(data).hexdigest(), "received_by_user_id": "uma"}


def test_the_hash_recorded_at_arrival_is_checked_and_kept_beside_the_copy(world):
    receive(world, "v1", b"first version")
    archive_id, archive = run(world)
    assert archive["completeness"] == "complete"
    files = package(world, archive_id)
    index = {row["document_id"]: row for row in json.loads(files["documents/index.json"])}
    assert index["v1"]["received_sha256"] == index["v1"]["original"]["sha256"]
    # A version from before hashes were turned on has none, and the copy's own hash is not put in its place.
    assert index["v2"]["received_sha256"] == "" and index["v2"]["original"]["sha256"]
    assert json.loads(files["documents/v1/v1/record.json"])["version_receipt"]["received_by_user_id"] == "uma"


def test_the_hash_recorded_at_arrival_settles_whose_file_it_is(world):
    world.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")]["blob_path"] = "g1/report.pdf"
    world.documents.put("group-documents", "g1/report.pdf", b"second version")
    receive(world, "v1", b"first version")
    receive(world, "v2", b"second version")
    archive_id, archive = run(world)
    assert [(gap["id"], gap["reason"]) for gap in archive["gaps"]] == [("v1", "original_shared_with_another_version")]
    files = package(world, archive_id)
    assert files["documents/v1/v2/original.pdf"] == b"second version" and "documents/v1/v1/original.pdf" not in files


def test_a_file_changed_in_a_screening_review_is_named_as_that(world):
    receive(world, "v1", b"first version")
    world.documents.put("group-documents", "g1/v1/v1/report.pdf", b"first [removed]", document_id="v1",
                        screening_content_hash=hashlib.sha256(b"first [removed]").hexdigest())
    archive_id, archive = run(world)
    assert [gap["reason"] for gap in archive["gaps"]] == ["original_changed_by_screening_review"]
    assert package(world, archive_id)["documents/v1/v1/original.pdf"] == b"first [removed]"


def test_a_group_that_is_deleted_while_its_package_is_built_leaves_gaps(world):
    def delete_group(name):
        world.group = {"id": "other"}
        world.archive.find_group_by_id = lambda group_id: None
        world.cosmos["cosmos_group_documents_container"].rows.clear()
        world.archives.on_write = None
    world.archives.on_write = delete_group
    archive_id, archive = run(world)
    assert archive["status"] == "completed_with_warnings" and archive["completeness"] == "gaps"
    assert {gap["reason"] for gap in archive["gaps"]} == {"record_missing"}
    # The package and its record outlive the group.
    assert [entry["id"] for entry in world.archive.list_workspace_archives("g1")] == [archive_id]
    assert json.loads(package(world, archive_id)["workspace/group.json"])["name"] == "Case 7"


def test_a_document_shared_from_another_group_is_left_out_and_the_manifest_says_so(world):
    world.cosmos["cosmos_group_documents_container"].rows[("elsewhere", "elsewhere")]["shared_group_ids"] = ["g1,approved"]
    archive_id, archive = run(world)
    files = package(world, archive_id)
    assert "documents_shared_from_other_groups" in json.loads(files["manifest.json"])["not_included"]
    assert archive["completeness"] == "complete"
    assert [row["document_id"] for row in json.loads(files["documents/index.json"])] == ["v1", "v2"]


def test_masked_text_is_in_the_package_with_its_mask(world):
    # Masking marks a message and leaves its text in the record, and records are copied as they are.
    whole = {"id": "k1", "conversation_id": "mine", "content": "Call Pat at noon"}
    part = {"id": "k2", "conversation_id": "mine", "content": "Call Pat at noon"}
    apply_message_mask_action(whole, "mask_all", None, "uma", "Uma")
    apply_message_mask_action(part, "mask_selection", {"start": 5, "end": 8, "text": "Pat"}, "uma", "Uma")
    world.cosmos["cosmos_messages_container"].add(whole, part)
    archive_id, _ = run(world)
    copied = {row["id"]: row for row in rows(package(world, archive_id)["conversations/mine/conversations/messages.jsonl"])}
    assert copied["k1"]["content"] == copied["k2"]["content"] == "Call Pat at noon"
    assert copied["k1"]["metadata"]["masked"] is True
    assert [(mask["start"], mask["end"], mask["text"]) for mask in copied["k2"]["metadata"]["masked_ranges"]] == [(5, 8, "Pat")]


def test_archiving_a_held_group_keeps_the_hold(world):
    hold = {"active": True, "reason": "Litigation", "case_number": "7"}
    world.group["lifecycle"] = {"hold": hold}
    archive_id, archive = run(world)
    assert archive["ready"] is True and world.group["lifecycle"]["hold"] == hold
    assert json.loads(package(world, archive_id)["workspace/group.json"])["lifecycle"]["hold"] == hold


def test_a_file_that_was_never_kept_is_absent_not_a_gap(world):
    record = world.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")]
    record["blob_path"] = None
    archive_id, archive = run(world)
    assert archive["completeness"] == "complete" and archive["item_counts"]["documents"] == {"absent": 1, "written": 1}
    index = {row["document_id"]: row for row in json.loads(package(world, archive_id)["documents/index.json"])}
    assert index["v1"]["reason"] == "original_not_kept_at_upload"


def test_a_failed_item_leaves_the_package_unsealed_and_a_retry_finishes_it(world):
    world.cosmos["cosmos_messages_container"].fail = RuntimeError("down")
    archive_id, archive = run(world)
    assert archive["status"] == "failed" and archive["ready"] is False and archive["manifest_sha256"] is None
    assert not {"manifest.json", "manifest.sha256"} & set(package(world, archive_id))
    assert events(world) == ["locked", "approved", "failed"]
    # It stays read-only for the retry, and both people are told.
    assert (world.group["status"], marked(world)["state"]) == ("locked", "archiving")
    assert sorted(world.notices) == [("ada", "Archive not finished"), ("olga", "Archive not finished")]

    world.cosmos["cosmos_messages_container"].fail = None
    copied = len([name for name in world.archives.writes if name.endswith("original.pdf")])
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    _, archive = run(world, archive_id)
    assert archive["status"] == "completed" and archive["ready"] is True
    # The documents were in the package already and were not copied again.
    assert len([name for name in world.archives.writes if name.endswith("original.pdf")]) == copied == 2


def test_files_of_a_failed_attempt_do_not_stay_in_the_package(world):
    failed = []

    def fail_once(name):
        if name.endswith("conversations/mine/agent_facts.jsonl") and not failed:
            failed.append(name)
            raise RuntimeError("down")
    world.archives.on_write = fail_once
    archive_id, archive = run(world)
    assert archive["status"] == "failed" and "conversations/mine/thoughts.jsonl" in package(world, archive_id)
    world.cosmos["cosmos_thoughts_container"].rows.clear()
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    _, archive = run(world, archive_id)
    assert archive["ready"] is True and "conversations/mine/thoughts.jsonl" not in package(world, archive_id)


def test_the_run_stops_when_everything_fails(world, monkeypatch):
    monkeypatch.setattr(world.archive, "MAX_FAILURES_IN_A_ROW", 3)

    def down(name):
        raise RuntimeError("down")
    world.archives.on_write = down
    _, archive = run(world)
    assert archive["status"] == "failed"
    assert archive["item_counts"]["workspace"] == {"failed": 1} and archive["item_counts"]["documents"] == {"pending": 2}


def test_a_package_that_does_not_match_is_never_sealed_and_can_be_repaired(world):
    def corrupt(name):
        if name.endswith("manifest.json"):
            for (container, blob) in world.archives.data:
                if blob.endswith("documents/v1/v2/original.pdf"):
                    world.archives.data[(container, blob)] = b"tampered"
    world.archives.on_write = corrupt
    archive_id, archive = run(world)
    assert archive["status"] == "failed" and archive["ready"] is False
    assert archive["verification"]["problems"] == [{"code": "hash_mismatch", "path": "documents/v1/v2/original.pdf"}]
    assert not [name for name in world.archives.writes if name.endswith("manifest.sha256")]

    world.archives.on_write = None
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    _, archive = run(world, archive_id)
    assert archive["ready"] is True
    assert package(world, archive_id)["documents/v1/v2/original.pdf"] == b"second version"


def test_a_canceled_archive_stops_unsealed_and_reopens_the_group(world):
    jobs = world.cosmos["cosmos_data_management_jobs_container"]

    def cancel(name):
        if name.endswith("original.pdf"):
            next(iter(jobs.rows.values()))["cancel_requested_at"] = "now"
    world.archives.on_write = cancel
    archive_id, archive = run(world)
    assert archive["status"] == "canceled" and "manifest.sha256" not in package(world, archive_id)
    # Stopping is not a failure of the item that was being written.
    items = world.cosmos["cosmos_data_management_job_items_container"].rows.values()
    assert not [item for item in items if item.get("outcome") == "failed"]
    assert events(world) == ["locked", "approved", "active"]
    assert world.group["status"] == "active" and marked(world) is None
    assert [entry["outcome"] for entry in world.group["lifecycle"]["archive_history"]] == ["stopped"]
    # The group can change again, so this package can't carry on. A new one needs a new request.
    world.archives.on_write = None
    with pytest.raises(world.engine.DataManagementSettingsValidationError):
        world.engine.retry_data_management_workspace_archive_job(archive_id)
    assert run(world, start(world, archive_id="a2"))[1]["ready"] is True


def test_a_stop_during_the_check_leaves_no_seal(world):
    jobs = world.cosmos["cosmos_data_management_jobs_container"]

    def cancel(name):
        if name.endswith("prompts.json"):
            next(iter(jobs.rows.values()))["cancel_requested_at"] = "now"
    world.archives.on_read = cancel
    archive_id, archive = run(world)
    assert archive["status"] == "canceled" and archive["phase"] == "verify" and archive["ready"] is False
    assert "manifest.json" in package(world, archive_id) and "manifest.sha256" not in package(world, archive_id)
    assert world.group["status"] == "active"


def test_a_worker_that_lost_the_job_writes_nothing_more(world):
    jobs = world.cosmos["cosmos_data_management_jobs_container"]

    def take_over(name):
        if name.endswith("documents/index.json"):
            next(iter(jobs.rows.values()))["lease_holder_id"] = "another worker"
    world.archives.on_write = take_over
    archive_id, archive = run(world)
    assert archive["status"] == "running" and archive["ready"] is False
    assert "manifest.sha256" not in package(world, archive_id)


def test_an_interrupted_archive_is_picked_up_again(world):
    jobs = world.cosmos["cosmos_data_management_jobs_container"]
    archive_id = start(world)
    job = next(iter(jobs.rows.values()))
    job.update({"status": "running", "last_heartbeat_at": "2020-01-01T00:00:00+00:00", "lease_holder_id": "dead"})
    submitted = []
    world.engine.submit_data_management_job = lambda app, job_id: submitted.append(job_id) or True
    world.engine.recover_data_management_jobs()
    assert submitted == [archive_id]


def test_the_check_renews_the_lease_while_it_reads(world):
    saves = []
    jobs = world.cosmos["cosmos_data_management_jobs_container"]
    replace = jobs.replace_item
    reading = []
    world.archives.on_read = reading.append

    def count(**call):
        saves.append(len(reading))
        return replace(**call)
    jobs.replace_item = count
    _, archive = run(world)
    assert archive["ready"] is True
    # A file is sent in two chunks here, and the job is saved for each of them.
    assert all(saves.count(number) >= 2 for number in range(1, len(reading) + 1))


def test_the_data_management_page_can_retry_an_archive(world, monkeypatch):
    def plain(function):
        return function
    for name, values in {
        "functions_authentication": {"admin_required": plain, "login_required": plain, "get_current_user_id": lambda: "ada"},
        "swagger_wrapper": {"get_auth_security": lambda: None, "swagger_route": lambda **_options: plain},
    }.items():
        stub = types.ModuleType(name)
        vars(stub).update(values)
        monkeypatch.setitem(sys.modules, name, stub)
    monkeypatch.setattr(sys.modules["functions_activity_logging"], "log_general_admin_action", lambda *a, **k: None, raising=False)
    monkeypatch.delitem(sys.modules, "route_backend_data_management", raising=False)
    import route_backend_data_management as route
    submitted = []
    monkeypatch.setattr(route, "submit_data_management_job", lambda app, job_id: submitted.append(job_id) or True)
    app = Flask(__name__)
    app.secret_key = "test"
    route.register_route_backend_data_management(app)
    world.cosmos["cosmos_messages_container"].fail = RuntimeError("down")
    archive_id, archive = run(world)
    assert archive["status"] == "failed"
    world.cosmos["cosmos_messages_container"].fail = None
    client = app.test_client()
    assert client.post(f"/api/admin/data-management/jobs/{archive_id}/retry").status_code == 202
    assert submitted == [archive_id] and run(world, archive_id)[1]["ready"] is True
    # An archive needs a group and a reason, so the page's own form can't start one.
    assert client.post("/api/admin/data-management/jobs", json={"operation": "workspace_archive"}).status_code == 400
    sys.modules.pop("route_backend_data_management", None)


def test_a_public_container_is_refused(world):
    world.archives.public_access = "blob"
    _, archive = run(world)
    assert archive["status"] == "failed" and world.archives.writes == []


@pytest.mark.parametrize("change, error", [
    (lambda w: w.settings.update(enable_workspace_archive=False), "PublicPermissionError"),
    (lambda w: w.settings.update(enable_workspace_conversation_usage_index=False), "PublicPermissionError"),
    # Until past conversations have been read, the list of conversations is known to be short.
    (lambda w: w.backfill.clear(), "WorkspaceArchiveConflictError"),
    (lambda w: start(w, archive_id="a0"), "WorkspaceArchiveConflictError"),
])
def test_an_archive_that_could_not_be_trusted_is_not_started(world, change, error):
    change(world)
    with pytest.raises(Exception) as refused:
        start(world)
    assert type(refused.value).__name__ == error


def test_a_reason_and_an_existing_group_are_needed(world):
    actor = {"user_id": "ada", "user_email": "", "user_name": ""}
    with pytest.raises(ValueError):
        world.archive.plan_workspace_archive("g1", **actor, reason="  ")
    with pytest.raises(ValueError):
        world.archive.plan_workspace_archive("g1", **actor, reason="x" * 1001)
    with pytest.raises(LookupError):
        world.archive.plan_workspace_archive("nope", **actor, reason="x")


def test_past_conversations_that_could_not_be_read_are_a_warning(world):
    world.backfill["counts"]["conversations"]["failed"] = 2
    archive_id, archive = run(world)
    assert archive["status"] == "completed_with_warnings"
    assert "some_past_conversations_could_not_be_read" in json.loads(package(world, archive_id)["manifest.json"])["notes"]


def test_nothing_is_built_without_an_approved_request(world):
    """Every way of running the job: queued by hand, for another package, and by one person alone."""
    plan = {**world.archive.plan_workspace_archive("g1", user_id="ada", user_email="", user_name="", reason="x"), "approval_id": None}
    alone = queue(world)(plan, "alone")["id"]
    assert run(world, alone)[1]["status"] == "failed"
    archive_id = start(world)
    job = world.cosmos["cosmos_data_management_jobs_container"].rows[(archive_id, archive_id)]
    other = queue(world)(copy.deepcopy(job["archive_plan"]), "other")["id"]
    assert run(world, other)[1]["status"] == "failed"
    request = world.cosmos["cosmos_approvals_container"].rows[("g1", "approval-a1")]
    for broken in ({"approved_by_id": "ada"}, {"status": "pending"}, {"status": "denied"}, {"request_type": "delete_group"}):
        kept = copy.deepcopy(request)
        request.update(broken)
        assert run(world, archive_id)[1]["status"] == "failed", broken
        with pytest.raises(world.engine.DataManagementSettingsValidationError):
            world.engine.retry_data_management_workspace_archive_job(archive_id)
        request.clear()
        request.update(kept)
        job = world.cosmos["cosmos_data_management_jobs_container"].rows[(archive_id, archive_id)]
        job["status"] = "queued"
    assert world.archives.writes == [] and marked(world)["archive_id"] == archive_id
    assert run(world, archive_id)[1]["ready"] is True


def test_a_group_that_was_opened_again_is_not_packaged(world):
    archive_id = start(world)
    world.group["status"] = "active"
    assert run(world, archive_id)[1]["status"] == "failed" and world.archives.writes == []


@pytest.mark.parametrize("broken", [{"approved_by_id": "ada"}, {"approved_by_id": ""}, {"status": "pending"}, {"request_type": "delete_group"}])
def test_an_archive_starts_only_with_two_people(world, broken):
    before = copy.deepcopy(world.group)
    with pytest.raises(PermissionError):
        world.approval.start_approved_archive(approved(world, **broken), queue(world))
    assert world.group == before and not world.cosmos["cosmos_data_management_jobs_container"].rows


def test_a_start_that_fails_leaves_the_group_open(world):
    def no_storage(_plan, _archive_id):
        raise ValueError("down")
    with pytest.raises(ValueError):
        world.approval.start_approved_archive(approved(world), no_storage)
    assert world.group["status"] == "active" and marked(world) is None
    # A worker that died between the two writes is noticed later, and not at once.
    start(world, archive_id="a2")
    world.cosmos["cosmos_data_management_jobs_container"].rows.clear()
    world.approval.settle_open_archives()
    assert marked(world)["archive_id"] == "a2"
    marked(world)["started_at"] = world.group["statusHistory"][-1]["changed_at"] = "2020-01-01T00:00:00+00:00"
    world.approval.settle_open_archives()
    assert world.group["status"] == "active" and marked(world) is None


@pytest.mark.parametrize("status, during", [("active", "locked"), ("upload_disabled", "locked"), ("locked", "locked"), ("inactive", "inactive")])
def test_the_group_gets_its_own_status_back(world, status, during):
    world.group["status"] = status
    archive_id = start(world)
    assert world.group["status"] == during
    person = {"user_id": "olga", "user_email": "", "user_name": "Olga"}
    world.approval.stop_group_archive("g1", archive_id, **person, cancel_job=world.engine.request_data_management_job_cancellation)
    assert world.group["status"] == status and marked(world) is None
    assert run(world, archive_id)[1]["status"] == "canceled" and world.archives.writes == []


def test_a_failed_archive_can_be_stopped(world):
    world.cosmos["cosmos_messages_container"].fail = RuntimeError("down")
    archive_id, _ = run(world)
    person = {"user_id": "olga", "user_email": "", "user_name": "Olga"}
    for wrong in ("another", None):
        with pytest.raises(world.archive.WorkspaceArchiveConflictError):
            world.approval.stop_group_archive("g1", wrong, **person, cancel_job=None)
    world.approval.stop_group_archive("g1", archive_id, **person, cancel_job=None)
    assert world.group["status"] == "active" and world.group["lifecycle"]["archive_history"][0]["closed_by"]["user_id"] == "olga"
    with pytest.raises(world.engine.DataManagementSettingsValidationError):
        world.engine.retry_data_management_workspace_archive_job(archive_id)


def test_every_reason_for_a_gap_is_counted_and_documents_are_named(world, monkeypatch):
    monkeypatch.setattr(world.archive, "ARCHIVE_LIST_LIMIT", 1)
    for name in ("g1/v1/v1/report.pdf", "g1/report.pdf"):
        world.documents.data.pop(("group-documents", name))
    world.cosmos["cosmos_conversations_container"].rows.pop(("mine", "mine"))
    archive_id, archive = run(world)
    # The list is cut short, and the counts are not.
    assert archive["gap_count"] == 3 and len(archive["gaps"]) == 1
    assert archive["gap_reasons"] == [
        {"kind": "documents", "reason": "original_missing", "count": 2},
        {"kind": "conversations", "reason": "conversation_missing", "count": 1},
    ]
    assert archive["gaps"] == [{"kind": "documents", "id": "v1", "reason": "original_missing", "file_name": "report.pdf", "version": 1}]
    assert len(json.loads(package(world, archive_id)["manifest.json"])["gaps"]) == 3


def test_a_conversation_in_the_list_of_gaps_is_not_named(world):
    world.cosmos["cosmos_conversations_container"].rows.pop(("mine", "mine"))
    use(world, "mine", conversation_title="A private title")
    _, archive = run(world)
    assert archive["gaps"] == [{"kind": "conversations", "id": "mine", "reason": "conversation_missing"}]
    assert "A private title" not in json.dumps(archive)


# What the routes that don't check for an archive can still change on the group's own record.
OLDER_ROUTES = {
    "name": {"name": "Renamed"}, "description": {"description": "Changed"}, "owner": {"owner": {"id": "uma"}},
    "admins": {"admins": ["uma"]}, "documentManagers": {"documentManagers": ["uma"]}, "users": {"users": []},
    "pendingUsers": {"pendingUsers": [{"userId": "new"}]}, "retention": {"retention_policy": {"document_retention_days": 30}},
    "downloads": {"disable_file_downloads": True}, "color": {"heroColor": "#112233"},
    "logo": {"logoBase64": "TE9HTw==", "logoVersion": 2}, "endpoints": {"model_endpoints": [{"id": "new"}]},
}
NOT_IN_THE_PACKAGE = ("color", "logo", "endpoints")
# Where agents, actions, workflows, identities and file sources are kept.
OTHER_STORES = (
    "cosmos_group_agents_container", "cosmos_group_actions_container", "cosmos_group_workflows_container",
    "cosmos_group_workspace_identities_container", "cosmos_group_file_sync_sources_container",
)


def test_older_routes_do_not_change_what_is_in_the_package(world, monkeypatch):
    source = (ROOT / "application" / "single_app" / "config.py").read_text(encoding="utf-8")
    config = sys.modules["config"]
    for name in OTHER_STORES:
        assert f"{name} = " in source, f"{name} was renamed."
        # The package is built without them, so what is changed there can't be in it.
        assert not hasattr(config, name)
    archive_id = start(world)
    copied = package_after_changes = None

    def change_everything(name):
        # The group's own files are written first. Everything is changed right after.
        nonlocal copied
        if copied is None and not name.split("/", 2)[2].startswith("workspace/"):
            copied = {path: data for path, data in package(world, archive_id).items()}
            for fields in OLDER_ROUTES.values():
                world.group.update(copy.deepcopy(fields))
    world.archives.on_write = change_everything
    _, archive = run(world, archive_id)
    assert set(copied) == {"workspace/group.json", "workspace/members.json", "workspace/fields_not_copied.json"}
    assert archive["completeness"] == "complete" and marked(world)["state"] == "archived"
    files = package(world, archive_id)
    assert {path: files[path] for path in copied} == copied
    assert json.loads(files["workspace/group.json"])["name"] == "Case 7"
    # A finished package is not written to again either, whatever is changed after it.
    for fields in OLDER_ROUTES.values():
        world.group.update({name: None for name in fields})
        package_after_changes = package(world, archive_id)
        assert package_after_changes == files
    assert hashlib.sha256(package_after_changes["manifest.json"]).hexdigest() == marked(world)["manifest_sha256"]


@pytest.mark.parametrize("change", OLDER_ROUTES)
def test_a_group_changed_after_the_approval_and_before_it_is_copied_is_a_named_gap(world, change):
    archive_id = start(world)
    world.group.update(copy.deepcopy(OLDER_ROUTES[change]))
    _, archive = run(world, archive_id)
    if change in NOT_IN_THE_PACKAGE:
        assert archive["completeness"] == "complete"
        assert b"TE9HTw" not in b"".join(package(world, archive_id).values())
    else:
        assert archive["gaps"] == [{"kind": "workspace", "id": "g1", "reason": "changed_while_archiving"}]
        assert marked(world)["state"] == "gaps"


def test_gaps_are_accepted_by_someone_other_than_the_requester(world):
    world.documents.data.pop(("group-documents", "g1/v1/v1/report.pdf"))
    archive_id, _ = run(world)
    assert (world.group["status"], marked(world)["state"], marked(world)["gap_count"]) == ("locked", "gaps", 1)
    assert "archived" not in events(world)
    with pytest.raises(PermissionError):
        world.approval.accept_archive_gaps("g1", archive_id, user_id="ada", user_email="", user_name="Ada")
    assert marked(world)["state"] == "gaps"
    world.approval.accept_archive_gaps("g1", archive_id, user_id="olga", user_email="", user_name="Olga")
    assert marked(world)["state"] == "archived" and marked(world)["gaps_accepted_by"]["user_id"] == "olga"
    # The record names the gaps the person was shown, and the package they belong to.
    assert events(world)[-2:] == ["gaps_accepted", "archived"]
    accepted = world.activity[-2][1]
    assert accepted["user_id"] == "olga" and accepted["details"]["manifest_sha256"] == marked(world)["manifest_sha256"]
    assert [(gap["id"], gap["reason"]) for gap in accepted["details"]["gaps"]] == [("v1", "original_missing")]


def test_a_role_removed_a_moment_before_the_gaps_are_accepted_counts(world):
    world.documents.data.pop(("group-documents", "g1/v1/v1/report.pdf"))
    archive_id, _ = run(world)
    seen = []

    def no_longer_an_admin(group):
        seen.append(group["id"])
        raise PermissionError()
    with pytest.raises(PermissionError):
        world.approval.accept_archive_gaps("g1", archive_id, **OLGA, check_rights=no_longer_an_admin)
    assert seen == ["g1"] and marked(world)["state"] == "gaps" and "gaps_accepted" not in events(world)


def stop(world, archive_id):
    world.approval.stop_group_archive("g1", archive_id, **OLGA, cancel_job=world.engine.request_data_management_job_cancellation)


@pytest.mark.parametrize("since", ["inactive", "active", "locked"])
def test_stopping_leaves_a_status_someone_chose_in_between(world, since):
    world.group["status"] = "upload_disabled"
    archive_id = start(world)
    world.group["status"] = since
    world.group["statusHistory"].append({"old_status": "locked", "new_status": since, "changed_at": "later"})
    stop(world, archive_id)
    assert world.group["status"] == since and marked(world) is None


def test_the_package_is_what_the_group_had_when_it_was_approved(world):
    messages = world.cosmos["cosmos_messages_container"]
    messages.add(
        {"id": "m0", "conversation_id": "mine", "content": "Before", "timestamp": "2026-12-02T11:59:00"},
        {"id": "m9", "conversation_id": "mine", "content": "After", "timestamp": "2026-12-02T12:01:00+00:00"},
    )
    messages.rows[("mine", "m0")]["_ts"] = 4_000_000_000
    use(world, "later", first_used_at="2026-12-03T00:00:00+00:00")
    use(world, "mine", first_used_at="2026-12-01T00:00:00+00:00")
    messages.fail = RuntimeError("down")
    archive_id, _ = run(world)
    messages.fail = None
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    _, archive = run(world, archive_id)
    files = package(world, archive_id)
    index = {row["conversation_id"]: row for row in json.loads(files["conversations/index.json"])}
    assert archive["ready"] is True and "later" not in index
    copied = {row["id"] for name, data in files.items() if name.startswith("conversations/mine/") and name.endswith("messages.jsonl") for row in rows(data)}
    assert "m0" in copied and "m9" not in copied
    assert (index["mine"]["left_out_after_approval"], index["mine"]["changed_after_approval"]) == (1, 1)


@pytest.mark.parametrize("container, key, change, gap", [
    ("cosmos_group_documents_container", ("v2", "v2"), {"title": "Changed"}, "v2"),
    ("cosmos_group_prompts_container", ("p1", "p1"), {"content": "Changed"}, "g1"),
    ("cosmos_agent_facts_container", ("g1", "f1"), {"value": "Changed"}, "g1"),
    ("cosmos_group_follow_ups_container", ("g1", "w1"), {"title": "Changed"}, "g1"),
    ("cosmos_group_monitoring_records_container", ("g1", "f_1"), {"state": "accepted"}, "g1"),
])
def test_a_retry_names_what_changed_since_the_archive_started(world, container, key, change, gap):
    world.archives.on_write = lambda name: (_ for _ in ()).throw(RuntimeError("down"))
    archive_id, archive = run(world)
    assert archive["status"] == "failed"
    store = world.cosmos[container]
    key = next(stored for stored in store.rows if stored[1] == key[1])
    store.replace_item(key[1], {**store.rows[key], **change})
    world.archives.on_write = None
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    _, archive = run(world, archive_id)
    assert [(entry["id"], entry["reason"]) for entry in archive["gaps"]] == [(gap, "changed_while_archiving")]
    assert marked(world)["state"] == "gaps"


def test_a_retry_does_not_go_on_in_another_storage_account(world):
    world.cosmos["cosmos_messages_container"].fail = RuntimeError("down")
    archive_id, _ = run(world)
    assert "SECRET" not in str(world.engine.get_data_management_job(archive_id))
    world.cosmos["cosmos_messages_container"].fail = None
    writes, world.archives.url = len(world.archives.writes), "https://other.example/"
    with pytest.raises(world.engine.DataManagementSettingsValidationError, match="Change it back"):
        world.engine.retry_data_management_workspace_archive_job(archive_id)
    # A job that recovery starts again without a retry is refused as well.
    job = world.engine.get_data_management_job(archive_id)
    world.cosmos["cosmos_data_management_jobs_container"].upsert_item({**job, "status": "queued"})
    assert run(world, archive_id)[1]["status"] == "failed" and len(world.archives.writes) == writes
    # Another way to sign in to the same account is not another account.
    world.archives.url = "https://packages.example?sig=OTHER"
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    assert run(world, archive_id)[1]["ready"] is True


LONG_AGO = "2020-01-01T00:00:00+00:00"


@pytest.mark.parametrize("job_status", ["queued", "running"])
@pytest.mark.parametrize("stop_was_asked", [False, True])
def test_a_job_whose_worker_disappeared_can_be_retried_or_stopped(world, job_status, stop_was_asked):
    def disappear(archive_id):
        jobs = world.cosmos["cosmos_data_management_jobs_container"]
        jobs.upsert_item({
            **world.engine.get_data_management_job(archive_id), "status": job_status, "updated_at": LONG_AGO,
            "last_heartbeat_at": LONG_AGO if job_status == "running" else None, "lease_holder_id": "dead",
            "lease_expires_at": LONG_AGO, "cancel_requested_at": LONG_AGO if stop_was_asked else None,
        })

    def shown():
        return world.approval.group_archive_view(
            "g1", user_id="ada", with_location=False, job_stalled=world.engine.workspace_archive_job_is_stalled,
        )["package"]["stalled"]
    archive_id = start(world)
    assert shown() is False
    with pytest.raises(world.engine.DataManagementSettingsValidationError):
        world.engine.retry_data_management_workspace_archive_job(archive_id)
    disappear(archive_id)
    assert shown() is True
    world.engine.retry_data_management_workspace_archive_job(archive_id)
    assert shown() is False
    disappear(archive_id)
    stop(world, archive_id)
    assert world.group["status"] == "active" and marked(world) is None
    assert world.engine.get_data_management_job(archive_id)["status"] == "canceled"
    assert run(world, archive_id)[1]["status"] == "canceled" and world.archives.writes == []


def test_the_hold_is_placed_with_the_lock_when_legal_hold_is_on(world):
    world.settings["enable_legal_hold"] = True
    archive_id = start(world, legal_hold="will_be_placed")
    hold = world.group["lifecycle"]["hold"]
    assert hold["active"] is True and hold["case_number"] == "7" and hold["placed_by"]["user_id"] == "ada"
    # Stopping the archive does not release it.
    person = {"user_id": "olga", "user_email": "", "user_name": "Olga"}
    world.approval.stop_group_archive("g1", archive_id, **person, cancel_job=world.engine.request_data_management_job_cancellation)
    assert world.group["lifecycle"]["hold"] == hold and events(world).count("held") == 1


def test_a_promised_hold_that_can_no_longer_be_placed_stops_the_start(world):
    before = copy.deepcopy(world.group)
    with pytest.raises(world.archive.WorkspaceArchiveConflictError):
        start(world, legal_hold="will_be_placed")
    assert world.group == before


def test_an_archive_that_ended_while_its_worker_stopped_is_settled_later(world):
    settle, world.approval.after_archive_job = world.approval.settle_open_archives, lambda job: None
    archive_id, archive = run(world)
    assert archive["ready"] is True and marked(world)["state"] == "archiving"
    settle()
    assert marked(world)["state"] == "archived"
    settle()
    assert events(world).count("archived") == 1


def test_a_document_still_being_processed_is_a_gap(world):
    world.cosmos["cosmos_group_documents_container"].rows[("v1", "v1")].update(blob_path=None, status="Processing page 3 of 9")
    _, archive = run(world)
    assert [gap["reason"] for gap in archive["gaps"]] == ["original_not_stored_yet"]


def test_a_group_lists_its_own_packages(world):
    archive_id, _ = run(world)
    assert [archive["id"] for archive in world.archive.list_workspace_archives("g1")] == [archive_id]
    assert world.archive.list_workspace_archives("g2") == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
