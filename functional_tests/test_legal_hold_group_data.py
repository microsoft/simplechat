#!/usr/bin/env python3
# test_legal_hold_group_data.py
"""
Functional test for the documents, prompts, agent memory and group that a legal hold keeps.
Version: 1.0.361
Implemented in: 1.0.361

This test ensures that the real document, prompt, agent memory, retention, file sync, publication
and group deletes refuse held data before anything changes, that data which is not held is still
deleted, and that every place that deletes group data checks for a hold or is a reviewed exception.
The first test runs the application modules offline in a new process with in-memory storage.
"""

import ast
import os
import re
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
from azure.cosmos.exceptions import CosmosAccessConditionFailedError, CosmosResourceNotFoundError
from test_support.offline_bootstrap import offline_app_imports
from test_support.orchestration_results import ResultContainer

def check(condition, message):
    if not condition:
        raise AssertionError(message)

class Rows(ResultContainer):
    """In-memory storage that answers the queries used here by their equality parameters."""
    def __init__(self, partition="id"):
        super().__init__()
        self.partition_field = partition
    def query_items(self, query="", parameters=(), **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        scope = values.get("@partition_value") or values.get("@group_id") or values.get("@conversation_ids")
        rows = [deepcopy(row) for row in self.items.values()]
        if isinstance(scope, list):
            return iter([row["id"] for row in rows if row["conversation_id"] in scope and row["scope_key"] in values["@scope_keys"]])
        return iter([row for row in rows if scope in (None, row.get("group_id"), row.get("user_id"))])

with offline_app_imports(), ExitStack() as stack:
    import config
    import functions_artifact_publication as publication
    import functions_document_revisions as revisions
    import functions_documents as documents
    import functions_file_sync as file_sync
    import functions_group as groups
    import functions_group_document_management as management
    import functions_legal_hold as hold
    import functions_prompts as prompts
    import functions_retention_policy as retention
    from semantic_kernel_fact_memory_store import FactMemoryStore

    held, broken, enabled = {"case"}, [False], [True]
    group_docs, user_docs, public_docs = Rows(), Rows(), Rows()
    prompt_rows, facts, group_rows = Rows(), Rows("scope_id"), Rows()
    conversations, shared, usage = Rows(), Rows(), Rows("scope_key")
    chunks, blobs, ignored = Mock(), Mock(), Mock()

    def held_groups():
        if broken[0]:
            raise ConnectionError("AccountKey=secret")
        return set(held)

    for target, values in (
        (hold, {"list_held_group_ids": held_groups, "get_settings": lambda: {"enable_legal_hold": enabled[0]}}),
        (config, {"cosmos_groups_container": group_rows, "cosmos_workspace_conversation_usage_container": usage,
                  "cosmos_group_documents_container": group_docs,
                  "cosmos_conversations_container": conversations, "cosmos_collaboration_conversations_container": shared}),
        (groups, {"cosmos_groups_container": group_rows, "bump_chat_bootstrap_global_cache_version": Mock()}),
        (documents, {"cosmos_group_documents_container": group_docs, "cosmos_user_documents_container": user_docs,
                     "cosmos_public_documents_container": public_docs, "delete_document_chunks": chunks,
                     "delete_from_blob_storage": blobs,
                     "delete_document_access_index_for_document_fail_open": Mock(return_value={"success": True})}),
        (revisions, {"cosmos_group_documents_container": group_docs, "cosmos_user_documents_container": user_docs}),
        (retention, {"cosmos_group_documents_container": group_docs, "cosmos_user_documents_container": user_docs,
                     "delete_document_chunks": chunks}),
        (file_sync, {"set_file_sync_path_ignored": ignored, "_read_file_sync_source_for_document_action": lambda *a: {"id": "source"},
                     "get_document_metadata": lambda document_id, **k: group_docs.read_item(document_id, document_id)}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))

    def add(container, **row):
        container.create_item(row)
    common = {"type": "document_metadata", "file_name": "evidence.txt", "last_updated": "2000-01-01T00:00:00Z", "version": 1,
              "is_current_version": True}
    add(group_docs, id="v1", group_id="case", revision_family_id="family", **{**common, "is_current_version": False})
    add(group_docs, id="v2", group_id="case", revision_family_id="family", **{**common, "version": 2},
        file_sync={"source_id": "source", "remote_path": "evidence.txt"})
    add(group_docs, id="lent", group_id="team", shared_group_ids=["case,approved"], **common)
    add(group_docs, id="free", group_id="team", shared_group_ids=["other,approved"], **common)
    add(group_docs, id="free-old", group_id="team", **common)
    upload = {"user_id": "owner", "created_from_chat_upload": True, **common}
    add(user_docs, id="upload-used", conversation_id="used", **upload)
    add(user_docs, id="upload-named", conversation_id="named", **upload)
    add(user_docs, id="upload-shared", conversation_id="shared", **upload)
    add(user_docs, id="upload-free", conversation_id="elsewhere", **upload)
    add(user_docs, id="mine", user_id="owner", **common)
    add(usage, id="case:used", conversation_id="used", scope_key="group:case")
    add(conversations, id="named", group_id="case")
    add(shared, id="shared", scope={"group_id": "case"})
    everything = lambda: deepcopy((group_docs.items, user_docs.items, facts.items, group_rows.items))

    def family(target, **kwargs):
        return [row for row in map(deepcopy, group_docs.items.values()) if row.get("revision_family_id") == target.get("revision_family_id") and target.get("revision_family_id")] or [target]
    stack.enter_context(patch.object(documents, "_get_document_family_items_from_document", family))

    def refused(call, label, kind=hold.ItemHeldError):
        before = everything()
        try:
            call()
        except kind as error:
            check("secret" not in str(error) and "hold" not in str(error).lower(), f"{label}: {error}")
        else:
            raise AssertionError(f"{label} was not refused.")
        check(everything() == before and not chunks.mock_calls and not blobs.mock_calls and not ignored.mock_calls, f"{label} changed something.")

    # Documents: every version, one version, a document lent to the held group, and chat uploads.
    for mode in ("all_versions", "current_only"):
        for identifier in ("v1", "v2"):
            refused(lambda: documents.delete_document_revision("u", identifier, mode, group_id="case"), f"{mode}/{identifier}")
            refused(lambda: documents.delete_document_revision(
                "u", identifier, mode, group_id="case", strict=True,
                family_documents=family(group_docs.read_item(identifier, identifier))), f"strict {mode}/{identifier}")
    refused(lambda: documents.delete_document("u", "v1", group_id="case"), "delete_document")
    refused(lambda: documents.delete_document_revision("u", "lent", group_id="team"), "A document lent to a held group")
    for identifier in ("upload-used", "upload-named", "upload-shared"):
        refused(lambda: documents.delete_document_revision("owner", identifier), identifier)
    refused(lambda: file_sync.apply_synced_document_delete_action("group", "v2", "u", "ignore_remote", group_id="case"), "ignore_remote")
    refused(lambda: publication.decide_artifact_publication("u", group_docs.read_item("v2", "v2"), "rejected"), "Rejecting a pending file")
    error_payload, error_status = management.group_operation_error(hold.ItemHeldError(), "delete", document_id="v2")
    check((error_payload["error"], error_status) == ("item_retained", 409), f"The answer must say it is kept: {error_payload}")

    # A check that fails refuses too, and the reason stays in the log.
    broken[0] = True
    refused(lambda: documents.delete_document_revision("u", "free", group_id="team"), "A failed check", hold.LegalHoldUnavailableError)
    documents.assert_document_deletable({"id": "mine", "user_id": "owner"})  # Nothing to look up.
    broken[0] = False

    # Prompts, agent memory and the group.
    with patch.object(prompts, "_get_prompt_doc_with_container", lambda *a, **k: ({"id": "p"}, prompt_rows)), \
            patch.object(prompts, "_invalidate_prompt_chat_bootstrap_cache", Mock()):
        add(prompt_rows, id="p", group_id="case")
        refused(lambda: prompts.delete_prompt_doc("u", "p", group_id="case"), "A prompt")
        check("p" in {row["id"] for row in prompt_rows.items.values()}, "The prompt must be kept.")
        check(prompts.delete_prompt_doc("u", "p", group_id="team") is True and not prompt_rows.items, "Another group's prompt is deleted.")
    add(facts, id="fact", scope_id="case")
    add(facts, id="mine", scope_id="owner")
    refused(lambda: FactMemoryStore(facts).delete_fact("case", "fact"), "Agent memory")
    check(FactMemoryStore(facts).delete_fact("owner", "mine") is True, "A person's own memory is deleted.")

    add(group_rows, id="case", lifecycle={"hold": {"active": True}})
    add(group_rows, id="clean", lifecycle={"hold": {"active": False}})
    refused(lambda: hold.assert_group_deletable("case"), "The group")
    check(hold.assert_group_deletable("gone") is None, "A missing group has nothing to keep.")
    etag = hold.assert_group_deletable("clean")
    stored = group_rows.read_item("clean", "clean")
    group_rows.upsert_item({**stored, "lifecycle": {"hold": {"active": True}}})
    try:
        groups.delete_group("clean", expected_etag=etag)
    except CosmosAccessConditionFailedError:
        pass
    else:
        raise AssertionError("A hold placed after the check must stop the delete.")

    # Retention keeps held documents and deletes the rest, search entries included.
    result = retention.delete_aged_documents(30, workspace_type="group", group_id="case")
    check(result == {"count": 0, "details": []} and not chunks.mock_calls, f"Retention deleted held documents: {result}")
    result = retention.delete_aged_documents(30, workspace_type="group", group_id="team")
    check({row["id"] for row in result["details"]} == {"free", "free-old"}, f"Retention: {result}")
    check({call.args[0] for call in chunks.mock_calls} == {"free", "free-old"}, "Held search entries must stay.")
    result = retention.delete_aged_documents(30, workspace_type="personal", user_id="owner")
    check({row["id"] for row in result["details"]} == {"upload-free", "mine"}, f"Personal retention: {result}")

    # A file deleted at its source is kept, and the run is not counted as failed.
    counts, recorded = {}, []
    with patch.object(file_sync, "_record_item_run_result", lambda source, item, fields, status: recorded.append((item, status, "error_message" in fields))):
        file_sync._handle_remote_deletes(
            {"id": "source", "scope_type": "group", "group_id": "case", "remote_delete_policy": "hard_delete"},
            {"item": {"document_id": "v2"}}, set(), counts)
    check(recorded == [("item", "remote_missing", False)] and not counts, f"File sync: {recorded} {counts}")
    check(("v2", "v2") in group_docs.items, "The synced document must be kept.")

    # Deleting a whole group: approved before the hold was placed, requested during it, or by its owner.
    import inspect
    from flask import Blueprint, Flask, session
    import functions_authentication as auth
    import route_backend_control_center as control_center
    import route_backend_groups as group_routes
    legacy, legacy_messages, activity, canceled = Rows(), Rows(), Rows(), Mock()
    for target, values in (
        (control_center, {"cosmos_group_conversations_container": legacy, "cosmos_group_messages_container": legacy_messages,
                          "cosmos_group_documents_container": group_docs, "cosmos_groups_container": group_rows,
                          "cosmos_activity_logs_container": activity, "cancel_m365_conversation_deliveries": canceled,
                          "invalidate_group_search_cache": Mock(), "create_approval_request": Mock(side_effect=AssertionError("Nobody may be asked."))}),
        (group_routes, {"get_settings": lambda: {"enable_group_workspaces": True},
                        "find_group_by_id": lambda group_id: {**group_rows.read_item(group_id, group_id), "owner": {"id": "owner"}},
                        "get_current_user_info": lambda: {"userId": "owner"}}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))
    app = Flask("legal-hold-groups")
    app.config.update(TESTING=True, SECRET_KEY="legal-hold-test-secret")
    for name, register in (("cc", control_center.register_route_backend_control_center), ("groups", group_routes.register_route_backend_groups)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    view = lambda name: inspect.unwrap(app.view_functions[name])
    execute = inspect.getclosurevars(view("cc.api_approve_request")).nonlocals["_execute_approved_action"]
    delete_group = inspect.getclosurevars(execute).nonlocals["_execute_delete_group"]
    delete_group_documents = inspect.getclosurevars(execute).nonlocals["_execute_delete_documents"]
    approval = {"id": "approval", "group_id": "case", "group_name": "Case", "requester_id": "admin", "requester_email": "a@example.test"}
    add(legacy, id="legacy", group_id="case")
    add(legacy, id="used", group_id="closing")
    add(group_rows, id="closing")
    add(group_rows, id="team")
    chunks.reset_mock(), blobs.reset_mock()
    before = everything()
    with app.test_request_context(json={"reason": "cleanup"}):
        session["user"] = {"oid": "admin", "roles": ["Admin"]}
        for call, label in ((delete_group, "group"), (delete_group_documents, "documents")):
            result = call(approval, "admin", "a@example.test", "Admin")
            check(result == {"success": False, "message": str(hold.ItemHeldError())}, f"Approved {label} deletion: {result}")
        result = delete_group({**approval, "group_id": "closing"}, "admin", "a@example.test", "Admin")
        check(result == {"success": False, "message": str(hold.ConversationHeldError())}, f"A conversation held for another group: {result}")
        # "team" is not held, but it owns a document shared with the held group.
        result = delete_group({**approval, "group_id": "team"}, "admin", "a@example.test", "Admin")
        check(result == {"success": False, "message": str(hold.ItemHeldError())}, f"A group that owns a held document: {result}")
        answer, status = view("groups.api_delete_group")("team")
        check((status, answer.get_json()["code"]) == (409, "item_retained"), f"Its owner: {status} {answer.get_json()}")
        held.clear()
        hold.assert_group_deletable("team")  # Raises when it is still refused.
        held.add("case")
        requests = [name for name in app.view_functions if name.startswith("cc.") and "delete_group" in name]
        check(len(requests) == 2, f"Expected the two deletion requests: {requests}")
        for name in requests:
            answer, status = view(name)("case")
            check((status, answer.get_json()["code"]) == (409, "item_retained"), f"{name}: {status} {answer.get_json()}")
        answer, status = view("groups.api_delete_group")("case")
        check((status, answer.get_json()["code"]) == (409, "item_retained"), f"The owner: {status} {answer.get_json()}")
    check(everything() == before and len(legacy.items) == 2 and not activity.items, "A refused group deletion changed something.")
    check(not canceled.mock_calls and not chunks.mock_calls and not blobs.mock_calls, "A refused group deletion had an effect.")

    # With legal hold off nothing is looked up, and the document is deleted.
    enabled[0], broken[0] = False, True
    documents.delete_document_revision("u", "v2", group_id="case")
    check(not {row["id"] for row in group_docs.items.values()} & {"v1", "v2"}, "With legal hold off, every version is deleted.")
    print("LEGAL_HOLD_GROUP_DATA_OK")
'''


def test_the_real_deletes_keep_held_group_data():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LEGAL_HOLD_GROUP_DATA_OK" in result.stdout


# Every function that deletes a document, its search entries, a prompt, agent memory or a group.
# A new one fails this test until it checks for a hold or is reviewed. ``delete_document`` checks
# too, but a caller that changes something first must check before that.
DELETES = {
    "functions_documents.py": {
        "delete_document": "assert_document_deletable",
        "delete_document_revision": "assert_document_deletable",
        "_process_document_reprocess_extraction_background_impl": "replaces search entries, keeps the file",
        "_complete_document_search_sync_pass": "a finished search update's record",
        "_delete_document_search_sync_record": "a finished search update's record",
    },
    "functions_follow_ups.py": {"delete_group_follow_ups": "assert_group_data_deletable"},
    "functions_workspace_monitoring.py": {"delete_group_monitoring": "assert_group_data_deletable"},
    "functions_prompts.py": {"delete_prompt_doc": "assert_group_data_deletable"},
    "semantic_kernel_fact_memory_store.py": {"delete_fact": "assert_group_data_deletable"},
    "functions_group.py": {"delete_group": "callers pass the ETag of assert_group_deletable"},
    "functions_retention_policy.py": {"delete_aged_documents": "assert_document_deletable"},
    "functions_document_intake.py": {
        "queue_personal_workspace_upload_from_temp_file": "an upload that was never queued",
        "queue_group_workspace_upload_from_temp_file": "an upload that was never queued",
    },
    "content_screening/document_scans.py": {"delete_screened_document": "assert_document_deletable"},
    "content_screening/publication.py": {"publish_document": "replaces search entries, keeps the file"},
    "route_backend_control_center.py": {
        "api_bulk_public_workspace_action": "assert_document_deletable",
        "_execute_delete_documents": "assert_group_data_deletable",
        "_execute_delete_public_workspace_documents": "assert_document_deletable",
        "_execute_delete_user_documents": "deletes the document first, which checks",
        "_execute_delete_group": "assert_group_deletable",
    },
    "route_backend_groups.py": {"api_delete_group": "assert_group_deletable"},
}
FUNCTIONS = {"delete_document", "delete_document_revision", "delete_document_chunks", "delete_document_version_chunks", "delete_group"}
# These only call delete_document_revision, which checks before it changes anything.
SHARED_DELETE = {"delete_document_revision"}
CONTAINERS = re.compile(r"documents_container|prompts_container|facts_container|cosmos_groups_container|follow_ups_container|monitoring_records_container")
GENERIC = {
    "functions_documents.py", "functions_follow_ups.py", "functions_prompts.py", "functions_workspace_monitoring.py",
    "functions_workspace_monitoring_findings.py", "semantic_kernel_fact_memory_store.py",
}


def _deletes(path):
    name = path.relative_to(APP).as_posix()

    def visit(node, owner):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node
        if isinstance(node, ast.Call):
            called = ast.unparse(node.func)
            short = called.split(".")[-1]
            stored = short == "delete_item" and (name in GENERIC or CONTAINERS.search(called))
            if owner is not None and (stored or short in FUNCTIONS - SHARED_DELETE):
                yield owner
        for child in ast.iter_child_nodes(node):
            yield from visit(child, owner)

    return name, list(visit(ast.parse(path.read_text(encoding="utf-8-sig")), None))


def test_every_delete_of_group_data_is_decided():
    seen, undecided = set(), []
    for path in sorted(APP.rglob("*.py")):
        name, owners = _deletes(path)
        for owner in owners:
            decision = DELETES.get(name, {}).get(owner.name)
            if decision is None:
                undecided.append((name, owner.name))
                continue
            seen.add((name, owner.name))
            if decision.startswith("assert_"):
                assert f"{decision}(" in ast.unparse(owner), f"{name}: {owner.name} no longer checks for a hold"
    assert not undecided, f"Decide whether a legal hold must stop these deletes: {undecided}"
    assert seen == {(name, owner) for name, owners in DELETES.items() for owner in owners}


@pytest.mark.parametrize("name, function, before", [
    ("functions_documents.py", "delete_document_revision", "delete_document_chunks("),
    ("functions_documents.py", "delete_document", "prepare_document_deletion("),
    ("functions_retention_policy.py", "delete_aged_documents", "delete_document_chunks("),
    ("content_screening/document_scans.py", "decide_review", "_replace_scan("),
    ("functions_group_document_publication.py", "decide_group_document_publication", "_replace(document"),
    ("route_backend_control_center.py", "_execute_delete_group", "cancel_m365_conversation_deliveries("),
])
def test_the_check_runs_before_anything_changes(name, function, before):
    tree = ast.parse((APP / name).read_text(encoding="utf-8-sig"))
    source = next(ast.unparse(node) for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == function)
    assert re.search(r"assert_\w+_deletable\(", source).start() < source.index(before)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
