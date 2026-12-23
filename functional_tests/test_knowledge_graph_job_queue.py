#!/usr/bin/env python3
# test_knowledge_graph_job_queue.py
"""
Functional test for the knowledge graph job records and what queues them.
Version: 1.0.362
Implemented in: 1.0.362

This test ensures that a change to a document or a workspace becomes one durable job, that a job
has one worker at a time and outlives it, and that a graph problem never fails a document operation.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_store as store
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

EXTRACT, BUILD, BACKFILL = store.JOB_EXTRACT_SOURCE, store.JOB_BUILD_VERSION, store.JOB_BACKFILL_SCOPE
DOCUMENTS_SOURCE = (ROOT / "application" / "single_app" / "functions_documents.py").read_text(encoding="utf-8")


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def claim(world, job_type=EXTRACT):
    world.make_due()
    due = store.list_due_graph_jobs(job_type, 10)
    return store.claim_graph_job(due[0], 300) if due else None


def test_a_finished_document_is_queued_once(world):
    world.upload("d1", "text")
    world.upload("d1", "text")
    assert world.job(EXTRACT, "d1")["status"] == "queued"
    assert world.job(EXTRACT, "d1")["requested_by"] == USER
    assert world.document("d1")["graph_status"] == "queued"
    assert len(world.versions.items) == 1


@pytest.mark.parametrize("file_name", ["a.xlsx", "a.csv", "a.newtype", "noextension"])
def test_other_file_types_are_not_included(world, file_name):
    world.upload("d1", "text", file_name=file_name)
    assert world.document("d1")["graph_status"] == "not_included"
    assert world.document("d1")["graph_reason"] == "The knowledge graph does not read this type of file."
    assert world.job(EXTRACT, "d1") is None
    assert world.job(BUILD)["status"] == "queued", "The file may replace a revision that is in the graph."


def test_nothing_is_recorded_while_the_graph_is_off(world):
    world.enabled = False
    world.upload("d1", "text")
    queue.notify_scope_enabled("group", GROUP, USER)
    assert not world.versions.items and "graph_status" not in world.document("d1")


def test_each_scope_type_gets_its_own_jobs(world):
    world.upload("d1", "text", scope_type="personal")
    # Public records also hold the uploader's user id.
    world.upload("d2", "text", scope_type="public", user_id=USER)
    assert world.job(EXTRACT, "d1", f"personal:{USER}") and world.job(EXTRACT, "d2", f"public:{GROUP}")
    assert queue.get_document_scope(world.document("d2", "public")) == ("public", GROUP)


@pytest.mark.parametrize("field, value, queued", [
    ("tags", ["finance"], True), ("document_classification", "Secret", True), ("title", "New", True),
    ("authors", ["Ada"], True), ("abstract", "New", True), ("keywords", ["k"], True),
    ("publication_date", "2026", True), ("organization", "Contoso", True), ("num_chunks", 9, False),
])
def test_only_graph_metadata_queues_a_build(world, field, value, queued):
    world.upload("d1", "text", ready=False, graph_status="in_graph")
    before = world.document("d1")
    queue.notify_document_metadata_changed(before, {**before, field: value}, USER)
    assert bool(world.job(BUILD)) is queued
    assert world.job(EXTRACT, "d1") is None, "Metadata needs no model call."


def test_metadata_of_a_document_outside_the_graph_is_ignored(world):
    world.upload("d1", "text", ready=False)
    before = world.document("d1")
    queue.notify_document_metadata_changed(before, {**before, "tags": ["finance"]}, USER)
    assert not world.versions.items


@pytest.mark.parametrize("enabled", [True, False])
def test_deleting_a_document_deletes_what_was_read_from_it(world, enabled):
    world.upload("d1", "Ada | Person | Engineer")
    world.run()
    assert world.extractions.items
    document = world.documents["group"].items.pop("d1")
    world.enabled = enabled
    queue.notify_document_deleted(document, None)
    assert not world.extractions.items and world.job(EXTRACT, "d1") is None
    assert (world.job(BUILD)["status"] == "queued") is enabled


def test_a_storage_failure_never_reaches_the_document_operation(world):
    world.versions.fail_reads = True
    world.upload("d1", "text")
    queue.notify_document_deleted({"id": "d1", "group_id": GROUP, "graph_status": "in_graph"})
    messages = [message for message, extra in world.logs if extra and extra.get("error_type") == "AzureError"]
    assert len(messages) == 2


def test_one_worker_holds_a_job_and_a_dead_ones_job_is_taken_over(world):
    world.upload("d1", "text")
    first = claim(world)
    assert first["attempts"] == 1 and claim(world) is None
    world.job(EXTRACT, "d1")["lease_expires_at"] = "2020-01-01T00:00:00+00:00"
    second = claim(world)
    assert second["attempts"] == 2 and second["lease_owner"] != first["lease_owner"]
    with pytest.raises(store.KnowledgeGraphJobLostError):
        store.finish_graph_job(first, status="succeeded")
    with pytest.raises(store.KnowledgeGraphJobLostError):
        store.renew_graph_job(first, 300)
    store.renew_graph_job(second, 300)
    assert store.finish_graph_job(second, status="succeeded")["lease_owner"] is None


def test_two_workers_that_saw_the_same_job_do_not_both_get_it(world):
    world.upload("d1", "text")
    world.make_due()
    due = store.list_due_graph_jobs(EXTRACT, 10)[0]
    assert store.claim_graph_job(due, 300) and store.claim_graph_job(due, 300) is None


def test_a_change_while_a_job_runs_runs_it_again(world):
    world.upload("d1", "text")
    job = claim(world)
    world.upload("d1", "new text")
    assert world.job(EXTRACT, "d1")["status"] == "running"
    saved = store.finish_graph_job(job, status="succeeded", outcome="extracted", source_revision="r1")
    assert (saved["status"], saved["attempts"], saved["rerun"]) == ("queued", 0, False)
    assert saved["source_revision"] == "r1", "The graph keeps what is known until the new text is read."


def test_queueing_again_does_not_push_a_job_back(world):
    queue.queue_graph_build(SCOPE, USER, delay_seconds=0)
    first = world.job(BUILD)["not_before"]
    queue.queue_graph_build(SCOPE, USER, delay_seconds=600)
    assert world.job(BUILD)["not_before"] == first


def test_a_build_waits_for_the_documents_of_its_own_workspace_only(world):
    queue.queue_graph_build(SCOPE, USER)
    queue.queue_graph_build("group:other", USER)
    world.upload("d1", "text")
    world.make_due()
    claimed = {(job["scope_key"], job["job_type"]) for job in jobs.claim_due_jobs(10)}
    assert claimed == {(SCOPE, EXTRACT), ("group:other", BUILD)}


def test_document_code_calls_the_queue_after_its_own_save():
    """The order matters: earlier, a later save of the whole record would undo the graph status."""
    order = {
        "the upload's activity flag": (r"doc_record\['added_to_activity_log'\] = True", r"\n        notify_document_ready\("),
        "the deleted record": (r"# Then delete from Cosmos DB", r"notify_document_deleted\(document_item"),
        "the saved metadata": (r"# 6\. Save the document", r"notify_document_metadata_changed\(original_document"),
        "the promoted revision": (r"set_document_chunk_visibility\(promoted_document, active=True\)",
                                  r"notify_document_ready\(\n                promoted_document_id"),
    }
    for step, (save, notify) in order.items():
        saved = re.search(save, DOCUMENTS_SOURCE)
        assert saved and re.search(notify, DOCUMENTS_SOURCE[saved.end():]), step
    assert DOCUMENTS_SOURCE.count("notify_document_ready(\n") == 3


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
