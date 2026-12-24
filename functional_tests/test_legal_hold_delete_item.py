#!/usr/bin/env python3
# test_legal_hold_delete_item.py
"""
Functional test for deleting one item on legal hold with two people.
Version: 1.0.441
Implemented in: 1.0.413

This test ensures that a document with its versions, a prompt or an agent memory on legal hold is
deleted only after a different person approves it, that the approval covers that item alone, that
nothing is deleted when the item or the hold changed or a second hold applies, that a group that is
archived or being archived refuses it, that a synced file does not come back, and that a record stays. The application modules and routes run offline in a new
process with in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
PROBE = r'''
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import Mock, patch
from test_support.offline_bootstrap import offline_app_imports
from test_support.orchestration_results import ResultContainer
from test_support.safety_review_harness import _test_client, check, sign_in

class Rows(ResultContainer):
    """In-memory storage. A query matches the plain equality parameters the approvals code uses."""
    def __init__(self, partition="id"):
        super().__init__()
        self.partition_field = partition
    def query_items(self, query="", parameters=(), partition_key=None, **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        return iter([deepcopy(row) for row in self.items.values()
                     if partition_key in (None, row.get("group_id"))
                     and values.get("@status") in (None, row.get("status"))
                     and values.get("@request_type") in (None, row.get("request_type"))
                     and values.get("@file_name") in (None, row.get("file_name"))
                     and values.get("@pid") in (None, row.get("id"))
                     and values.get("@group_id") in (None, row.get("group_id"))])

with offline_app_imports(), ExitStack() as stack:
    from flask import Blueprint, Flask
    import functions_activity_logging as activity_logging
    import functions_approvals as approvals
    import functions_authentication as auth
    import functions_group as groups
    import config
    import functions_document_revisions as revisions
    import functions_documents as documents
    import functions_file_sync as file_sync
    import functions_held_item_delete as held_items
    import functions_legal_hold as hold
    import functions_prompts as prompts
    import semantic_kernel_fact_memory_store as memory
    import route_backend_control_center as control_center
    import route_backend_legal_hold as hold_routes

    settings = {"enable_legal_hold": True, "enable_workspace_conversation_usage_index": True,
                "enable_group_workspaces": True}
    group_rows, approval_rows, activity, notices = Rows(), Rows("group_id"), Rows("user_id"), []
    group_docs, prompt_rows, facts = Rows(), Rows(), Rows("scope_id")
    chunks, blobs, ignored = Mock(), Mock(), Mock()
    for target, values in (
        (groups, {"cosmos_groups_container": group_rows, "bump_chat_bootstrap_global_cache_version": Mock()}),
        (approvals, {"cosmos_approvals_container": approval_rows, "get_settings": lambda: settings,
                     "create_notification": lambda **fields: notices.append(fields),
                     "delete_notifications_by_metadata": Mock()}),
        (config, {"cosmos_group_documents_container": group_docs, "cosmos_groups_container": group_rows}),
        (documents, {"cosmos_group_documents_container": group_docs, "delete_document_chunks": chunks,
                     "delete_from_blob_storage": blobs,
                     "delete_document_access_index_for_document_fail_open": Mock(return_value={"success": True})}),
        (revisions, {"cosmos_group_documents_container": group_docs}),
        (file_sync, {"set_file_sync_path_ignored": ignored, "_read_file_sync_source_for_document_action": lambda *a: {"id": "source"},
                     "get_document_metadata": lambda document_id, **k: group_docs.read_item(document_id, document_id)}),
        (prompts, {"cosmos_group_prompts_container": prompt_rows, "_invalidate_prompt_chat_bootstrap_cache": Mock()}),
        (memory.FactMemoryStore.__init__, {"__defaults__": (facts,)}),
        (held_items, {"invalidate_group_search_cache": Mock()}),
        (hold, {"list_held_group_ids": lambda: {row["id"] for row in group_rows.items.values() if hold.active_hold(row)}}),
        (activity_logging, {"cosmos_activity_logs_container": activity}),
        (hold, {"get_settings": lambda: settings}),
        (hold_routes, {"get_settings": lambda: settings, "get_usage_backfill_status": lambda: {}}),
        (auth, {"get_settings": lambda: settings, "debug_print": lambda *a, **k: None,
                "check_user_access_status": lambda *a, **k: (True, None)}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))

    app = Flask("legal-hold-release")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-only")
    for name, register in (("cc", control_center.register_route_backend_control_center),
                           ("hold", hold_routes.register_route_backend_legal_hold)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    client = _test_client(app)

    def as_user(user_id, *roles):
        sign_in(client, user_id, roles=roles or ("User",), name=user_id.title())

    def group():
        return group_rows.read_item("case", "case")

    def ask(item_type, item_id, reason="It was added by mistake."):
        return client.post("/api/groups/case/legal-hold/item-delete-request",
                           json={"item_type": item_type, "item_id": item_id, "reason": reason})

    def decide(approval_id):
        return client.post(f"/api/approvals/{approval_id}/approve", json={"group_id": "case", "comment": "Reviewed"})

    def request_id(answer):
        check(answer.status_code == 201, answer.get_data(as_text=True))
        return answer.get_json()["delete_request"]["id"]

    def held(call, label):
        try:
            call()
        except hold.ItemHeldError:
            return
        raise AssertionError(f"{label} was deleted while on hold.")

    def add_document(identifier, name, version=1, group_id="case", **fields):
        group_docs.create_item({"id": identifier, "group_id": group_id, "file_name": name, "version": version,
                                "type": "document_metadata", "revision_family_id": name, **fields})

    group_rows.create_item({"id": "case", "name": "Case", "owner": {"id": "olga", "email": "olga@example.test"},
                            "admins": ["adam"], "documentManagers": ["dora"], "users": [{"userId": "uma"}]})
    group_rows.create_item({"id": "second", "name": "Second", "lifecycle": {"hold": {"active": True, "placed_at": "p"}}})
    add_document("a1", "a.txt", 1, is_current_version=False)
    add_document("a2", "a.txt", 2, is_current_version=True, file_sync={"source_id": "source", "remote_path": "a.txt"})
    add_document("b1", "b.txt")
    add_document("both", "both.txt", shared_group_ids=["second,approved"])
    add_document("theirs", "theirs.txt", group_id="other", shared_group_ids=["case,approved"])
    for name in ("p1", "p2"):
        prompt_rows.create_item({"id": name, "group_id": "case", "type": "group_prompt", "name": name, "updated_at": "1"})
    for name in ("f1", "f2"):
        facts.create_item({"id": name, "scope_id": "case", "scope_type": "group", "value": f"Fact {name}", "updated_at": "1"})

    # Without a hold no approval is needed, and only an Owner or Admin can ask.
    as_user("olga")
    check(ask("document", "a2").status_code == 409, "A group that is not on hold needs no request.")
    check(client.post("/api/groups/case/legal-hold", json={"reason": "Audit", "case_number": "24-1"}).status_code == 201, "Hold.")
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(ask("document", "a2").status_code == 403, f"{person} asked.")
    as_user("olga")
    for item_type, item_id, reason, expected in (
        ("document", "a2", " ", 400), ("conversation", "a2", "x", 400), ("document", "", "x", 400),
        ("document", "missing", "x", 404), ("document", "theirs", "x", 404), ("document", "both", "x", 409),
        ("prompt", "missing", "x", 404), ("memory", "missing", "x", 404),
    ):
        answer = ask(item_type, item_id, reason)
        check(answer.status_code == expected, f"{item_type}/{item_id}: {answer.status_code} {answer.get_data(as_text=True)}")
    with patch.object(hold, "list_held_group_ids", Mock(side_effect=ConnectionError("AccountKey=secret"))):
        answer = ask("document", "b1")
        check(answer.status_code == 503 and "secret" not in answer.get_data(as_text=True), "A hold that can't be checked.")
    check(not approval_rows.items, "A refused request was stored.")

    # One request per item. The one who asked can't approve it, and nothing changes until it is approved.
    first = request_id(ask("document", "a2"))
    check(ask("document", "a2").status_code == 409, "The same item was asked about twice.")
    prompt_request, memory_request = request_id(ask("prompt", "p1")), request_id(ask("memory", "f1"))
    as_user("olga", "Admin", "ControlCenterAdmin")
    check(decide(first).status_code == 403, "The requester approved.")
    check(set(group_docs.items) and len(group_docs.items) == 5 and not chunks.mock_calls, "Asking deleted something.")

    # Approved: every version goes, the synced file is ignored, and everything else stays held.
    as_user("adam")
    answer = decide(first)
    check(answer.status_code == 200, answer.get_data(as_text=True))
    names = lambda container: {row["id"] for row in container.items.values()}
    check(names(group_docs) == {"b1", "both", "theirs"}, str(names(group_docs)))
    check(ignored.call_count == 1 and ignored.call_args.args[1:3] == ("a.txt", True), str(ignored.mock_calls))
    check({call.kwargs["document_id"] for call in chunks.mock_calls} == {"a1", "a2"}, str(chunks.mock_calls))
    check(decide(prompt_request).status_code == 200 and names(prompt_rows) == {"p2"}, "The prompt.")
    # A legal workspace's hold can't be released, but one of its items can still be deleted by two people.
    group_rows.upsert_item({**group(), "workspace_type": "legal"})
    check(not hold.hold_can_be_released(group()), "The group must count as a legal workspace.")
    check(decide(memory_request).status_code == 200 and names(facts) == {"f2"}, "The memory.")
    check(hold.active_hold(group())["reason"] == "Audit", "The hold must stay.")
    held(lambda: documents.delete_document_revision("adam", "b1", group_id="case"), "Another document")
    held(lambda: prompts.delete_prompt_doc(None, "p2", group_id="case"), "Another prompt")
    held(lambda: memory.FactMemoryStore().delete_fact("case", "f2"), "Another memory")

    # What was deleted stays on record, with both people.
    records = [row for row in activity.items.values() if row["activity_type"] == "held_item_deleted"]
    check(len(records) == 3, str(records))
    saved = next(row for row in records if row["legal_hold"]["item_type"] == "document")
    check((saved["user_id"], saved["legal_hold"]["requested_by"], saved["legal_hold"]["item_title"], saved["legal_hold"]["case_number"])
          == ("adam", approval_rows.read_item(first, "case")["requester_email"], "a.txt", "24-1"), str(saved))
    check([entry["id"] for entry in saved["legal_hold"]["item_state"]] == ["a1", "a2"], str(saved))

    # Changed since asking: a new version, an edited prompt, a second hold, or a different hold.
    def refused_after(item_type, item_id, change, label):
        as_user("olga")
        pending = request_id(ask(item_type, item_id))
        change()
        as_user("adam")
        answer = decide(pending)
        check(answer.status_code == 409, f"{label}: {answer.status_code} {answer.get_data(as_text=True)}")
        check(approval_rows.read_item(pending, "case")["status"] == "failed", f"{label}: the request must show that it failed.")
    refused_after("prompt", "p2", lambda: prompt_rows.upsert_item({**prompt_rows.read_item("p2", "p2"), "updated_at": "2"}), "Edited prompt")
    refused_after("document", "b1", lambda: add_document("b2", "b.txt", 2), "New version")
    refused_after("document", "b1", lambda: group_docs.upsert_item(
        {**group_docs.read_item("b1", "b1"), "shared_group_ids": ["second,approved"]}), "Second hold")
    def replace_hold():
        current = group()
        current["lifecycle"]["hold"]["placed_at"] = "2027-01-01T00:00:00+00:00"
        group_rows.upsert_item(current)
    refused_after("memory", "f2", replace_hold, "Another hold")
    check(names(group_docs) == {"b1", "b2", "both", "theirs"} and names(prompt_rows) == {"p2"} and names(facts) == {"f2"}, "A refused request deleted something.")

    # The exemption is for one group and the named items, and ends with the block.
    with hold.approved_item_delete("case", ["b2"]):
        hold.assert_document_deletable(group_docs.read_item("b2", "b2"))
        held(lambda: hold.assert_document_deletable(group_docs.read_item("b1", "b1")), "An item that was not named")
        held(lambda: hold.assert_group_data_deletable("case"), "Everything at once")
    held(lambda: hold.assert_document_deletable(group_docs.read_item("b2", "b2")), "After the block")

    # An archived group, or one being archived, refuses it at every step: when someone asks, when a
    # request from before the archive is approved, and when the archive starts during the delete.
    settings["enable_workspace_archive"] = True
    group_docs.upsert_item({**group_docs.read_item("b1", "b1"), "shared_group_ids": []})
    items = (("document", "b1"), ("prompt", "p2"), ("memory", "f2"))
    left = (names(group_docs), names(prompt_rows), names(facts))
    def set_archive(state):
        current = group()
        current["lifecycle"].pop("archive", None)
        if state:
            current["lifecycle"]["archive"] = {"state": state}
        group_rows.upsert_item(current)
    def archive_refuses(call, label):
        try:
            call()
        except hold.GroupArchivedError:
            return
        raise AssertionError(f"{label} was deleted from an archived group.")
    ignored.reset_mock()
    for state in ("archiving", "gaps", "archived"):
        set_archive(None)
        as_user("olga")
        waiting = [request_id(ask(*item)) for item in items]
        set_archive(state)
        for item in items:
            answer = ask(*item)
            check(answer.status_code == 409 and "archived" in answer.get_json()["error"], f"{state}, asking for {item}: {answer.get_data(as_text=True)}")
        as_user("adam")
        for pending in waiting:
            answer = decide(pending)
            check(answer.status_code == 409 and "archived" in answer.get_json()["error"], f"{state}, approving: {answer.get_data(as_text=True)}")
            check(approval_rows.read_item(pending, "case")["status"] == "failed", f"{state}: the request must show that it failed.")
        with hold.approved_item_delete("case", ["b1", "b2", "p2", "f2"]):
            archive_refuses(lambda: documents.delete_document_revision("adam", "b1", group_id="case"), f"{state}: the document")
            archive_refuses(lambda: prompts.delete_prompt_doc(None, "p2", group_id="case"), f"{state}: the prompt")
            archive_refuses(lambda: memory.FactMemoryStore().delete_fact("case", "f2"), f"{state}: the memory")
    check((names(group_docs), names(prompt_rows), names(facts)) == left and not ignored.mock_calls, "Something was deleted from an archived group.")
    set_archive(None)
    as_user("olga")
    again = request_id(ask("prompt", "p2"))
    as_user("adam")
    check(decide(again).status_code == 200 and names(prompt_rows) == set(), "A group that was opened again must allow it.")
    # The delete itself refuses a request without a second person, however it was reached.
    for broken in ({"approved_by_id": "olga"}, {"approved_by_id": ""}, {"status": "pending"}):
        try:
            held_items.delete_held_item({"group_id": "case", "requester_id": "olga", "approved_by_id": "adam", "status": "approved", **broken})
        except PermissionError:
            continue
        raise AssertionError(f"Deleted with {broken}.")
    print("HELD_ITEM_DELETE_OK")
'''


def test_a_held_item_is_deleted_only_by_two_people():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert "HELD_ITEM_DELETE_OK" in result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
