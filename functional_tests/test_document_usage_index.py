# test_document_usage_index.py
#!/usr/bin/env python3
"""
Functional test for the document usage index behind "Used in".
Version: 1.0.349
Implemented in: 1.0.349

This test ensures that every place that records a document's use also writes the reverse index;
that the index stores ids, kinds and times only; that a reader is told only about conversations
they can open, with no count or hint of any other; that removing a citation, a conversation or a
document removes its uses; and that a failed index write never reaches the chat turn.

Runs the real functions_document_usage, functions_document_provenance and
functions_collaboration_participation modules on in-memory containers. No Azure resources,
credentials or application startup are used.
"""

import ast
from copy import deepcopy
from importlib import import_module
import json
from pathlib import Path
import re
import sys
import types

from azure.cosmos import CosmosDict
from azure.cosmos.exceptions import (
    CosmosAccessConditionFailedError,
    CosmosResourceExistsError,
    CosmosResourceNotFoundError,
)
import pytest

APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from test_support.versioning import assert_app_version_at_least


MODULES_UNDER_TEST = (
    "functions_document_usage", "functions_document_provenance", "functions_collaboration_participation",
)
STORED_FIELDS = {
    "id", "conversation_id", "document_id", "conversation_kind", "collaboration_conversation_id", "user_id",
    "group_id", "document_scope", "use_kinds", "first_used_at", "last_used_at", "last_message_id",
    "schema_version",
}


def point_response(item):
    return CosmosDict(deepcopy(item), response_headers={})


def not_found():
    return CosmosResourceNotFoundError(status_code=404, message="Not found")


class Container:
    """A Cosmos container that keeps partitions, ETags and the few queries these modules send."""

    def __init__(self, partition_field="id"):
        self.partition_field = partition_field
        self.items = {}
        self.revision = 0
        self.writes = 0
        self.failure = None

    def _store(self, body):
        if self.failure is not None:
            raise self.failure
        self.revision += 1
        self.writes += 1
        saved = {**deepcopy(body), "_etag": f"etag-{self.revision}"}
        self.items[(saved[self.partition_field], saved["id"])] = saved
        return point_response(saved)

    def add(self, **body):
        return self._store(body)

    def read_item(self, item, partition_key):
        if (partition_key, item) not in self.items:
            raise not_found()
        return point_response(self.items[(partition_key, item)])

    def create_item(self, body):
        if (body[self.partition_field], body["id"]) in self.items:
            raise CosmosResourceExistsError(status_code=409, message="Exists")
        return self._store(body)

    def _check(self, key, etag):
        if key not in self.items:
            raise not_found()
        if etag is not None and self.items[key]["_etag"] != etag:
            raise CosmosAccessConditionFailedError(status_code=412, message="Changed")

    def replace_item(self, item, body, etag=None, match_condition=None):
        self._check((body[self.partition_field], item), etag)
        return self._store(body)

    def delete_item(self, item, partition_key, etag=None, match_condition=None):
        self._check((partition_key, item), etag)
        del self.items[(partition_key, item)]

    def query_items(self, query, parameters=(), partition_key=None, enable_cross_partition_query=False):
        if self.failure is not None:
            raise self.failure
        assert partition_key is not None or enable_cross_partition_query, query
        values = {parameter["name"]: parameter["value"] for parameter in parameters}
        rows = [row for (partition, _), row in self.items.items() if partition_key in (None, partition)]
        if "c.conversation_id = @conversation_id" in query:
            rows = [row for row in rows if row["conversation_id"] == values["@conversation_id"]]
        elif "c.user_id != @user_id" in query:
            rows = [
                row for row in rows if row["user_id"] != values["@user_id"]
                and (row["conversation_kind"] == "collaborative" or row["collaboration_conversation_id"])
            ]
        elif "c.user_id = @user_id" in query:
            rows = [row for row in rows if row["user_id"] == values["@user_id"]]
        else:
            assert " WHERE " not in query, query
        if "ORDER BY c.last_used_at DESC" in query:
            rows.sort(key=lambda row: row["last_used_at"], reverse=True)
        top = re.search(r"TOP (\d+)", query)
        return iter(deepcopy(rows[:int(top[1])] if top else rows))


class World:
    def __init__(self):
        self.settings = {"enable_collaborative_conversations": True}
        self.usage = Container("document_id")
        self.conversations = Container()
        self.collaborations = Container()
        self.states = Container("user_id")
        self.groups = {}
        self.logs = []

    def log_event(self, message, extra=None, level=None, **kwargs):
        self.logs.append((message, deepcopy(extra)))

    def assert_group_role(self, user_id, group_id, allowed_roles=()):
        role = self.groups.get(group_id, {}).get("roles", {}).get(user_id)
        if role not in allowed_roles:
            raise PermissionError("Not a member of this group")
        return role

    def item(self, document_id, conversation_id):
        return self.usage.items.get((document_id, conversation_id))

    def share(self, shared_id, title, members, *, owner="owner", group_id=None, visibility="invited_members"):
        """A shared conversation, its hidden source and each person's membership state."""
        source_id = f"{shared_id}-source"
        self.conversations.add(
            id=source_id, user_id=owner, title=title, is_hidden=True,
            conversation_kind="collaboration_source", collaboration_conversation_id=shared_id,
        )
        self.collaborations.add(
            id=shared_id, title=title, conversation_kind="collaborative", created_by_user_id=owner,
            chat_type="group_multi_user" if group_id else "personal_multi_user", participants=[],
            source_conversation_id=source_id,
            scope={"type": "group", "group_id": group_id, "visibility_mode": visibility} if group_id else {},
        )
        for user_id, status in members.items():
            self.states.add(id=f"{user_id}:{shared_id}", user_id=user_id, membership_status=status)
        return self.conversations.read_item(source_id, source_id)


@pytest.fixture
def world(monkeypatch):
    state = World()

    def stub(name, **values):
        module = types.ModuleType(name)
        module.__dict__.update(values)
        monkeypatch.setitem(sys.modules, name, module)

    stub(
        "config", cosmos_document_usage_container=state.usage,
        cosmos_conversations_container=state.conversations,
        cosmos_collaboration_conversations_container=state.collaborations,
        cosmos_collaboration_user_state_container=state.states,
    )
    stub("functions_appinsights", log_event=state.log_event)
    stub("functions_settings", get_settings=lambda: state.settings)
    stub(
        "functions_group", assert_group_role=state.assert_group_role, find_group_by_id=state.groups.get,
        check_group_status_allows_operation=lambda group, operation: (operation in group["allows"], "Closed"),
    )
    for name in MODULES_UNDER_TEST:
        monkeypatch.delitem(sys.modules, name, raising=False)
    participation = import_module("functions_collaboration_participation")
    monkeypatch.setitem(sys.modules, "functions_collaboration", participation)
    state.index = import_module("functions_document_usage")
    state.provenance = import_module("functions_document_provenance")
    # Run index writes in line; one test covers the background pool itself.
    monkeypatch.setattr(state.index, "_submit", lambda operation, *arguments: state.index._run(operation, arguments))
    yield state
    for name in MODULES_UNDER_TEST:
        sys.modules.pop(name, None)


def used_in(world, reader, *document_ids):
    return world.provenance.list_document_usage(reader, document_ids or ["doc-1"])


def titles(entries):
    return [entry["title"] for entry in entries]


def personal(world, conversation_id="chat-1", user_id="owner", title="Budget review", **fields):
    return world.conversations.add(id=conversation_id, user_id=user_id, title=title, **fields)


def test_version_supports_the_usage_index():
    assert_app_version_at_least("1.0.349")


def test_an_item_holds_ids_kinds_and_times_but_no_title_or_content(world):
    conversation = personal(world, tags=[{"value": "private"}])
    world.index.merge_cited_documents_and_record_usage(
        conversation,
        [{"document_id": "doc-1", "citation_id": "doc-1_4", "title": "Payroll", "file_name": "payroll.pdf",
          "group_id": "group-1", "chunk_text": "secret"}],
        message_id="answer-1",
    )
    item = world.item("doc-1", "chat-1")
    assert set(item) - {"_etag"} == STORED_FIELDS
    assert item["use_kinds"] == ["cited"] and item["last_message_id"] == "answer-1"
    assert item["document_scope"] == {"type": "group", "id": "group-1"}
    assert item["user_id"] == "owner" and item["conversation_kind"] == "personal"
    assert item["first_used_at"] == item["last_used_at"]
    stored = json.dumps(item)
    assert not [text for text in ("Budget", "Payroll", "payroll", "secret", "private") if text in stored]


def test_the_merge_keeps_its_result_and_indexes_only_this_answers_citations(world):
    conversation = personal(world, used_documents_tracking_version=1, used_documents=[{"document_id": "older"}])
    used = world.index.merge_cited_documents_and_record_usage(conversation, [{"citation_id": "doc-1_2"}])
    assert [document["document_id"] for document in used] == ["older", "doc-1"]
    assert conversation["used_documents"] == used
    assert world.item("doc-1", "chat-1") and world.item("older", "chat-1") is None


def test_kinds_accumulate_and_a_repeat_in_the_same_minute_writes_nothing(world):
    conversation = personal(world)
    record = world.index.record_document_usage
    record(conversation, ["doc-1"], "selected", message_id="q1", used_at="2026-12-01T10:00:01")
    record(conversation, ["doc-1"], "cited", message_id="a1", used_at="2026-12-01T10:00:09")
    writes = world.usage.writes
    record(conversation, ["doc-1"], "cited", message_id="a1", used_at="2026-12-01T10:00:30")
    assert world.usage.writes == writes
    record(conversation, ["doc-1"], "cited", message_id="a2", used_at="2026-12-02T10:00:00Z")
    item = world.item("doc-1", "chat-1")
    assert item["use_kinds"] == ["selected", "cited"] and item["last_message_id"] == "a2"
    assert item["first_used_at"] == "2026-12-01T10:00:01+00:00"
    assert item["last_used_at"] == "2026-12-02T10:00:00+00:00"


def test_a_concurrent_first_write_is_merged_not_lost(world, monkeypatch):
    conversation = personal(world)
    original, raced = world.usage.create_item, []

    def create_after_another(body):
        if not raced:
            raced.append(True)
            original({**body, "use_kinds": ["selected"]})
        return original(body)

    monkeypatch.setattr(world.usage, "create_item", create_after_another)
    world.index.record_document_usage(conversation, ["doc-1"], "cited")
    assert world.item("doc-1", "chat-1")["use_kinds"] == ["selected", "cited"]


def test_selected_sources_leave_out_what_the_server_added(world):
    conversation = personal(world)
    world.index.record_selected_sources(conversation, {"workspace_search": {
        "selected_document_ids": ["picked", "agent-knowledge", "upload"],
        "requested_document_ids": ["picked", "unreadable"],
        "auto_linked_chat_upload_document_ids": ["upload"],
    }}, message_id="q1")
    kinds = {document_id: item["use_kinds"] for (document_id, _), item in world.usage.items.items()}
    assert kinds == {"picked": ["selected"], "upload": ["attached"]}
    world.index.record_selected_sources(conversation, {}, selected_document_ids=["analyzed", "all", None])
    assert world.item("analyzed", "chat-1")["use_kinds"] == ["selected"]
    assert len(world.usage.items) == 3


def test_a_failed_write_is_logged_with_ids_only_and_never_raised(world):
    conversation = personal(world)
    world.usage.failure = RuntimeError("Budget review is unavailable")
    used = world.index.merge_cited_documents_and_record_usage(conversation, [{"document_id": "doc-1"}])
    world.index.rebuild_used_documents_and_reconcile_usage(conversation, [])
    world.index.delete_usage_for_conversation("chat-1")
    world.index.delete_usage_for_document("doc-1")
    assert used[0]["document_id"] == "doc-1"
    assert len(world.logs) == 4 and "Budget review" not in json.dumps(world.logs)


def test_writes_run_off_the_turns_thread_on_a_snapshot(world, monkeypatch):
    monkeypatch.undo()
    submitted = []
    monkeypatch.setattr(world.index, "_executor", types.SimpleNamespace(
        submit=lambda function, *arguments: submitted.append((function, arguments)),
    ))
    conversation = {"id": "chat-1", "user_id": "owner"}
    world.index.record_document_usage(conversation, ["doc-1"], "cited")
    conversation["user_id"] = "changed"
    assert world.usage.items == {}
    monkeypatch.setattr(world.index, "config", types.SimpleNamespace(cosmos_document_usage_container=world.usage))
    function, arguments = submitted[0]
    function(*arguments)
    assert world.item("doc-1", "chat-1")["user_id"] == "owner"


def test_removing_a_citation_removes_only_the_cited_use(world):
    conversation = personal(world, last_updated="2026-12-01T10:00:00")
    for document_id in ("kept", "removed", "also-selected"):
        world.index.record_document_usage(conversation, [document_id], "cited")
    world.index.record_document_usage(conversation, ["also-selected"], "selected")
    world.index.rebuild_used_documents_and_reconcile_usage(conversation, [
        {"role": "assistant", "cited_hybrid_citations": [{"document_id": "kept"}, {"document_id": "returned"}]},
        {"role": "assistant", "metadata": {"is_deleted": True}, "cited_hybrid_citations": [{"document_id": "removed"}]},
    ])
    kinds = {document_id: item["use_kinds"] for (document_id, _), item in world.usage.items.items()}
    assert kinds == {"kept": ["cited"], "also-selected": ["selected"], "returned": ["cited"]}
    # A use found by a rebuild happened when the conversation was last active, not now.
    assert world.item("returned", "chat-1")["last_used_at"] == "2026-12-01T10:00:00+00:00"


def test_the_owner_sees_their_conversation_and_nobody_else_learns_of_it(world):
    world.index.record_document_usage(personal(world), ["doc-1"], "cited", used_at="2026-12-01T10:00:00Z")
    assert used_in(world, "owner") == [{
        "title": "Budget review", "href": "/chat?conversationId=chat-1",
        "use_kinds": ["cited"], "last_used_at": "2026-12-01T10:00:00+00:00",
    }]
    assert used_in(world, "colleague") == []


def test_titles_are_read_when_asked_and_a_missing_conversation_is_dropped(world):
    world.index.record_document_usage(personal(world), ["doc-1"], "cited")
    personal(world, title="Renamed")
    assert titles(used_in(world, "owner")) == ["Renamed"]
    world.conversations.delete_item("chat-1", "chat-1")
    assert used_in(world, "owner") == []


@pytest.mark.parametrize(("status", "expected"), [
    ("accepted", ["Launch plan"]), ("pending", []), ("removed", []), ("declined", []), (None, []),
])
def test_only_accepted_members_see_a_shared_conversation(world, status, expected):
    members = {"owner": "accepted", **({"member": status} if status else {})}
    source = world.share("shared-1", "Launch plan", members)
    world.index.record_document_usage(source, ["doc-1"], "selected")
    entries = used_in(world, "member")
    assert titles(entries) == expected
    if expected:
        assert entries[0]["href"] == "/chat?conversationId=shared-1"


def test_a_shared_conversation_is_one_entry_however_its_uses_were_recorded(world):
    source = world.share("shared-1", "Launch plan", {"owner": "accepted", "member": "accepted"})
    shared = world.collaborations.read_item("shared-1", "shared-1")
    world.index.record_document_usage(source, ["doc-1"], "selected", used_at="2026-12-01T10:00:00Z")
    world.index.record_document_usage(shared, ["doc-1"], "cited", used_at="2026-12-01T10:05:00Z")
    for reader in ("owner", "member"):
        entries = used_in(world, reader)
        assert titles(entries) == ["Launch plan"], reader
        assert entries[0]["use_kinds"] == ["cited", "selected"]
        assert entries[0]["last_used_at"] == "2026-12-01T10:05:00+00:00"


def test_shared_conversations_are_not_listed_while_sharing_is_turned_off(world):
    source = world.share("shared-1", "Launch plan", {"owner": "accepted", "member": "accepted"})
    world.index.record_document_usage(source, ["doc-1"], "cited")
    world.settings["enable_collaborative_conversations"] = False
    assert used_in(world, "member") == [] and used_in(world, "owner") == []


def test_a_group_conversation_needs_the_group_role_and_its_own_membership(world):
    world.groups["group-1"] = {"roles": {"owner": "Owner", "peer": "User"}, "allows": {"view", "chat"}}
    open_chat = world.share("team", "Team chat", {}, group_id="group-1", visibility="group_membership")
    invited = world.share("invited", "Invited only", {"owner": "accepted"}, group_id="group-1")
    world.index.record_document_usage(open_chat, ["doc-1"], "cited")
    world.index.record_document_usage(invited, ["doc-1"], "cited")
    assert titles(used_in(world, "peer")) == ["Team chat"]
    assert sorted(titles(used_in(world, "owner"))) == ["Invited only", "Team chat"]
    assert used_in(world, "outsider") == []
    world.groups["group-1"]["allows"] = {"view"}
    assert used_in(world, "peer") == []


def test_hidden_conversations_are_not_listed(world):
    hidden = personal(world, "group-run", title="Group run", is_hidden=True, chat_type="workflow")
    world.index.record_document_usage(hidden, ["doc-1"], "cited")
    assert world.item("doc-1", "group-run")["conversation_kind"] == "workflow"
    source = world.share("shared-1", "Launch plan", {"member": "accepted"})
    world.index.record_document_usage(source, ["doc-1"], "cited")
    assert titles(used_in(world, "member")) == ["Launch plan"]
    world.states.add(id="member:shared-1", user_id="member", membership_status="accepted", is_hidden=True)
    assert used_in(world, "member") == [] and used_in(world, "owner") == []


def test_every_version_counts_and_other_peoples_use_cannot_crowd_out_the_readers(world):
    world.index.record_document_usage(personal(world), ["version-1"], "cited", used_at="2026-01-01T00:00:00Z")
    for number in range(world.provenance._MAX_USAGE_ITEMS_PER_VERSION + 5):
        other = personal(world, f"other-{number}", "stranger", "Not yours")
        world.index.record_document_usage(other, ["version-2"], "cited")
    world.index.record_document_usage(personal(world, "chat-2", title="Second"), ["version-2"], "cited")
    entries = used_in(world, "owner", "version-2", "version-1")
    assert titles(entries) == ["Second", "Budget review"]
    assert set(entries[0]) == {"title", "href", "use_kinds", "last_used_at"}


def test_an_unauthorizable_conversation_is_left_out_without_failing_the_list(world, monkeypatch):
    for number in (1, 2):
        chat = personal(world, f"chat-{number}", title=f"Chat {number}")
        world.index.record_document_usage(chat, ["doc-1"], "cited")
    original = world.provenance._usage_conversation

    def fail_one(user_id, item, settings):
        if item["conversation_id"] == "chat-1":
            raise RuntimeError("Chat 1 could not be read")
        return original(user_id, item, settings)

    monkeypatch.setattr(world.provenance, "_usage_conversation", fail_one)
    assert titles(used_in(world, "owner")) == ["Chat 2"]
    assert "Chat 1" not in json.dumps(world.logs)


def test_deleting_a_conversation_or_a_document_removes_its_items(world):
    for conversation_id in ("chat-1", "chat-2"):
        world.index.record_document_usage(personal(world, conversation_id), ["doc-1", "doc-2"], "cited")
    world.index.delete_usage_for_conversation("chat-1")
    assert set(world.usage.items) == {("doc-1", "chat-2"), ("doc-2", "chat-2")}
    world.index.delete_usage_for_document("doc-1")
    assert set(world.usage.items) == {("doc-2", "chat-2")}


def application_calls(name):
    """``{module: call count}`` across the application, ignoring definitions and comments."""
    found = {}
    for path in APP_ROOT.glob("*.py"):
        source = path.read_text(encoding="utf-8-sig")
        if name not in source:
            continue
        count = sum(
            isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == name
            for node in ast.walk(ast.parse(source))
        )
        if count:
            found[path.stem] = count
    return found


def test_no_module_records_citations_without_the_index():
    for bare in ("merge_cited_documents_into_conversation", "rebuild_conversation_used_documents"):
        assert set(application_calls(bare)) == {"functions_document_usage"}, bare
    assert application_calls("merge_cited_documents_and_record_usage") == {
        "route_backend_chats": 5, "functions_collaboration": 1,
        "functions_workflow_runner": 2, "functions_orchestration_execution": 1,
    }
    assert application_calls("rebuild_used_documents_and_reconcile_usage") == {
        "route_backend_conversations": 1, "functions_collaboration": 1, "functions_simplechat_operations": 1,
    }


def test_selections_uploads_and_deletes_reach_the_index():
    assert application_calls("record_selected_sources") == {"route_backend_chats": 4}
    recorders = application_calls("record_document_usage")
    own_calls = recorders.pop("functions_document_usage", 0)
    assert own_calls
    # functions_map_artifacts and functions_saved_blocks record that a conversation showed or edited an item.
    assert recorders == {
        "functions_orchestration_attempt_inputs": 1, "route_frontend_chats": 1, "functions_map_artifacts": 1, "functions_saved_blocks": 3,
    }
    # A selected map is also shown in the conversation, at every place a selection is recorded.
    assert application_calls("attach_selected_maps") == {"route_backend_chats": 4}
    assert application_calls("delete_usage_for_document") == {"functions_documents": 1}
    assert application_calls("delete_usage_for_conversation") == {
        "route_backend_conversations": 2, "functions_retention_policy": 1,
        "functions_collaboration": 2, "functions_simplechat_operations": 1,
    }


@pytest.mark.parametrize(("module", "path", "setting"), [
    ("route_backend_documents", "/api/documents/<document_id>/usage", "enable_user_workspace"),
    ("route_backend_group_documents", "/api/group_documents/<document_id>/usage", "enable_group_workspaces"),
    ("route_backend_public_document_reads",
     "/api/public-workspaces/<workspace_id>/documents/<document_id>/usage", "enable_public_workspaces"),
])
def test_usage_routes_are_guarded_and_authorize_the_document_first(module, path, setting):
    source = (APP_ROOT / f"{module}.py").read_text(encoding="utf-8-sig")
    route = next(
        node for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef)
        and any(path == getattr(getattr(item, "args", [None])[0], "value", None)
                for item in node.decorator_list if isinstance(item, ast.Call) and item.args)
    )
    decorators = [ast.unparse(item) for item in route.decorator_list]
    assert decorators[1:5] == [
        "swagger_route(security=get_auth_security())", "login_required", "user_required",
        f"enabled_required('{setting}')",
    ]
    body = ast.unparse(route)
    check = "get_document_record(user_id, document_id) is None" if setting == "enable_user_workspace" else "read_versions("
    assert 0 < body.index(check) < body.index("list_document_usage(")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
