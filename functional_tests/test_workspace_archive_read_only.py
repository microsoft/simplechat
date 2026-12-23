#!/usr/bin/env python3
# test_workspace_archive_read_only.py
"""
Functional test for keeping an archived group's content as it is.
Version: 1.0.392
Implemented in: 1.0.392

This test ensures that the functions that save a group's documents, prompts and agent memory, and a
file sync run, refuse a group that is archived or being archived whoever calls them, that a document
that arrived before may finish processing, that other groups and personal content are not affected,
that a check that fails refuses the change, and that nothing is read while the setting is off.
The application modules run offline in a new process with in-memory storage.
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

def check(condition, message):
    if not condition:
        raise AssertionError(message)

class Rows(ResultContainer):
    """In-memory storage that finds a document by its id."""
    reads = 0
    broken = False
    def __init__(self, partition="id"):
        super().__init__()
        self.partition_field = partition
    def read_item(self, *args, **kwargs):
        self.reads += 1
        if self.broken:
            raise ConnectionError("AccountKey=secret")
        return super().read_item(*args, **kwargs)
    def replace_item(self, item, body, **kwargs):
        return self.upsert_item(body)
    def query_items(self, query="", parameters=(), **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        return iter([deepcopy(row) for row in self.items.values() if values.get("@document_id") in (None, row["id"])])

with offline_app_imports(), ExitStack() as stack:
    import config
    import functions_documents as documents
    import functions_file_sync as file_sync
    import functions_legal_hold as hold
    import functions_prompts as prompts
    from semantic_kernel_fact_memory_store import FactMemoryStore

    settings = {"enable_workspace_archive": True, "enable_workspace_conversation_usage_index": True}
    group_rows, group_docs, prompt_rows, facts = Rows(), Rows(), Rows(), Rows("scope_id")
    listed = Mock(side_effect=AssertionError("The remote folder was read."))
    for target, values in (
        (config, {"cosmos_groups_container": group_rows}),
        (hold, {"get_settings": lambda: settings}),
        (documents, {"cosmos_group_documents_container": group_docs, "add_file_task_to_file_processing_log": Mock()}),
        (prompts, {"cosmos_group_prompts_container": prompt_rows, "_invalidate_prompt_chat_bootstrap_cache": Mock(),
                   "_get_prompt_doc_with_container": lambda *a, **k: (prompt_rows.read_item("p", "p"), prompt_rows)}),
        (file_sync, {"get_file_sync_config": lambda: {"enable_file_sync": True}, "_list_remote_files": listed,
                     "_load_existing_items": Mock(return_value={}), "_update_run": lambda run, changes: {**run, **changes},
                     "_update_source_after_run": Mock(), "_log_file_sync_activity": Mock()}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))
    stack.enter_context(patch.object(FactMemoryStore, "_build_embedding_fields", lambda *a: {}))

    for state in ("archiving", "gaps", "archived"):
        group_rows.create_item({"id": state, "status": "locked", "lifecycle": {"archive": {"state": state, "archive_id": "a"}}})
    # Locked by an administrator, and a group whose archive was stopped: neither is this check's business.
    group_rows.create_item({"id": "locked", "status": "locked"})
    group_rows.create_item({"id": "team", "status": "active", "lifecycle": {"archive_history": [{"state": "archiving"}]}})
    done = {"version": 1, "file_name": "report.txt", "status": "Processing complete", "percentage_complete": 100, "title": "Before"}
    for group_id in ("archiving", "gaps", "archived", "team"):
        group_docs.create_item({**done, "id": f"doc-{group_id}", "group_id": group_id})
    prompt_rows.create_item({"id": "p", "name": "Prompt"})
    for scope in ("archiving", "gaps", "archived", "team", "uma"):
        facts.create_item({"id": "f", "scope_id": scope, "scope_type": "group", "value": "Before"})

    def new_document(group_id):
        return documents.create_document("new.txt", "uma", "new", 1, "Queued", group_id=group_id)
    def edit(group_id):
        return documents.update_document(document_id=f"doc-{group_id}", user_id="uma", group_id=group_id, title="After")
    store = FactMemoryStore(facts)
    everything = lambda: deepcopy((group_docs.items, prompt_rows.items, facts.items))

    def refused(call, label, kind=hold.GroupArchivedError):
        before = everything()
        try:
            call()
        except kind as error:
            check("secret" not in str(error) and "case" not in str(error).lower(), f"{label}: {error}")
        else:
            raise AssertionError(f"{label} was not refused.")
        check(everything() == before, f"{label} changed something.")

    for group_id in ("archiving", "gaps", "archived"):
        refused(lambda: new_document(group_id), f"A new document in {group_id}")
        refused(lambda: edit(group_id), f"A document edit in {group_id}")
        refused(lambda: prompts.create_prompt_doc("n", "c", "group_prompt", "uma", group_id=group_id), f"A new prompt in {group_id}")
        refused(lambda: prompts.update_prompt_doc("uma", "p", "group_prompt", {"name": "x"}, group_id=group_id), f"A prompt edit in {group_id}")
        refused(lambda: store.set_fact("group", group_id, "New"), f"A new memory in {group_id}")
        refused(lambda: store.delete_fact(group_id, "f"), f"Deleting a memory in {group_id}")
        refused(lambda: prompts.delete_prompt_doc("uma", "p", group_id=group_id), f"Deleting a prompt in {group_id}")
    refused(lambda: store.update_fact("archiving", "f", value="After"), "A memory edit")

    # A failed document is finished too. One that is still being processed may go on.
    row = group_docs.read_item("doc-archiving", "doc-archiving")
    group_docs.upsert_item({**row, "status": "Error: no text"})
    refused(lambda: edit("archiving"), "An edit of a failed document")
    group_docs.upsert_item({**row, "status": "Processing page 2 of 3", "percentage_complete": 40})
    documents.update_document(document_id="doc-archiving", user_id="uma", group_id="archiving", status="Processing complete")
    check(group_docs.read_item("doc-archiving", "doc-archiving")["status"] == "Processing complete", "A document could not finish.")
    refused(lambda: edit("archiving"), "An edit after it finished")

    # A sync run stops before it reads the remote folder.
    source = {"id": "s", "name": "Folder", "scope_type": "group", "group_id": "archived", "enabled": True}
    run = file_sync._process_file_sync_source(source, {"id": "r"}, "uma", "schedule")
    check(run["status"] == "failed" and not listed.mock_calls, f"File sync: {run}")

    # Other groups and a person's own memory are not affected.
    documents.assert_group_editable("locked")
    check(prompts.update_prompt_doc("uma", "p", "group_prompt", {"name": "x"}, group_id="team"), "Another group's prompt was refused.")
    store.update_fact("team", "f", value="After")
    store.update_fact("uma", "f", value="After")
    check(facts.read_item("f", "uma")["value"] == "After", "A person's own memory was refused.")

    # A group that can't be read is not assumed to be open, and the reason is not shown.
    group_rows.broken = True
    refused(lambda: new_document("team"), "A failed check", hold.GroupArchiveUnavailableError)

    # With the setting off, nothing is looked up.
    settings["enable_workspace_archive"], group_rows.reads = False, 0
    store.update_fact("archiving", "f", value="After")
    check(group_rows.reads == 0, "The group was read with the setting off.")
    print("WORKSPACE_ARCHIVE_READ_ONLY_OK")
'''


def test_an_archived_groups_content_stays_as_it_is():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert "WORKSPACE_ARCHIVE_READ_ONLY_OK" in result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
