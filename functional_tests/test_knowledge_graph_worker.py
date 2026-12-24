#!/usr/bin/env python3
# test_knowledge_graph_worker.py
"""
Functional test for building and publishing a knowledge graph.
Version: 1.0.362
Implemented in: 1.0.362

This test ensures that documents become a published version with merged entities, that only changed
documents are paid for again, that a failed document is left out and flagged, that a build that
stops halfway leaves readers with the version before, and that merging follows the model's answer.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceNotFoundError, ServiceRequestError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_build as build
import functions_knowledge_graph_failures as failures
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_store as store
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

EXTRACT, BUILD = store.JOB_EXTRACT_SOURCE, store.JOB_BUILD_VERSION
ADA = "Ada | Person | Engineer"
CONTOSO = "Contoso | Company | Maker"
WORKS = "Ada > works_for > Contoso"


@pytest.fixture
def world(monkeypatch):
    return World(monkeypatch)


def published(world):
    return store.get_workspace_graph_state(SCOPE)["published_version"]


def test_documents_become_a_published_graph(world):
    world.upload("d1", f"{ADA}\n{CONTOSO}\n{WORKS}", tags=["Finance"], document_classification="Internal",
                 authors=["Grace"], abstract="About Ada")
    world.upload("d2", "ada | Person | Writes code", tags=["finance"])
    world.run()

    nodes, edges = world.graph()
    assert set(nodes) == {"Ada", "Contoso", "Title d1", "Title d2", "Finance", "Internal"}
    ada = nodes["Ada"]
    assert (ada["node_kind"], ada["entity_type"], ada["name_normalized"]) == ("entity", "Person", "ada")
    assert sorted(ada["source_document_ids"]) == ["d1", "d2"]
    assert {ref["chunk_id"] for ref in ada["source_refs"]} == {"d1_1", "d2_1"}
    assert ada["description"] == "Engineer\nWrites code"
    assert ada["degree"] == 3
    assert nodes["Title d1"]["attributes"]["authors"] == ["Grace"]
    assert nodes["Title d1"]["description"] == "About Ada"
    assert sorted(nodes["Finance"]["source_document_ids"]) == ["d1", "d2"]
    assert "None" not in nodes, "An unclassified document has no classification node."

    works = edges[("Ada", "works_for", "Contoso")]
    assert (works["weight"], works["source_document_ids"], works["source_entity_type"]) == (5, ["d1"], "Person")
    assert set(edges) == {
        ("Ada", "works_for", "Contoso"), ("Ada", "mentioned_in", "Title d1"), ("Ada", "mentioned_in", "Title d2"),
        ("Contoso", "mentioned_in", "Title d1"), ("Title d1", "tagged", "Finance"), ("Title d2", "tagged", "Finance"),
        ("Title d1", "classified_as", "Internal"),
    }
    assert all(item["source_document_ids"] for item in [*nodes.values(), *edges.values()])
    for document_id in ("d1", "d2"):
        document = world.document(document_id)
        assert (document["graph_status"], document["graph_version"], document["graph_error"]) == ("in_graph", 1, None)

    version, = store.list_versions(SCOPE)
    assert version["status"] == "published" and version["entity_index_ready"] and version["document_count"] == 2
    assert {entry["name"] for entry in world.index.documents.values()} == {"Ada", "Contoso"}
    snapshot = json.loads(world.blob.blobs[version["snapshot_path"]])
    assert version["snapshot_path"] == f"group/{GROUP}/v1.json" and len(snapshot["nodes"]) == 6
    assert store.get_workspace_graph_state(SCOPE)["build"] is None
    assert [entry[0] for entry in world.activity] == [
        "knowledge_graph_extraction", "knowledge_graph_extraction", "knowledge_graph_version_build",
        "knowledge_graph_version_publish",
    ]
    assert {entry["additional_context"]["step"] for entry in world.tokens} == {
        "propose_ontology", "extract", "embed_entities", "merge_entities",
    }
    assert all(entry["user_id"] == USER and entry["group_id"] == GROUP for entry in world.tokens)


def test_a_new_version_pays_only_for_the_changed_document(world):
    world.upload("d1", ADA)
    world.upload("d2", CONTOSO)
    world.run()
    calls, embedded = world.model.count("knowledge_graph_extraction"), len(world.embedded)
    world.upload("d2", "Fabrikam | Company | Maker")
    world.run()
    assert world.model.count("knowledge_graph_extraction") == calls + 1
    assert len(world.embedded) == embedded + 1
    assert world.model.count("knowledge_graph_ontology") == 1
    nodes, _ = world.graph()
    assert "Fabrikam" in nodes and "Contoso" not in nodes and published(world) == 2
    assert len({key[1] for key in world.extractions.items if key[0] == "d2"}) == 1, "The older reading is deleted."


def test_a_tag_change_costs_no_model_call(world):
    world.upload("d1", ADA)
    world.run()
    calls, embedded = len(world.model.calls), len(world.embedded)
    before = dict(world.document("d1"))
    world.document("d1")["tags"] = ["Legal"]
    queue.notify_document_metadata_changed(before, world.document("d1"), USER)
    world.run()
    assert "Legal" in world.graph()[0]
    assert (len(world.model.calls), len(world.embedded)) == (calls, embedded)


def test_a_failed_document_is_left_out_and_flagged(world):
    world.upload("d1", ADA)
    world.upload("d2", "unreadable")
    world.model.failures["unreadable"] = 1000
    world.run()
    assert "Title d2" not in world.graph()[0] and "Ada" in world.graph()[0]
    failed = world.document("d2")
    assert (failed["graph_status"], failed["graph_version"]) == ("failed", None)
    assert failed["graph_error"] and "Private" not in failed["graph_error"]
    version, = store.list_versions(SCOPE)
    assert version["excluded_document_ids"] == ["d2"]
    assert world.job(EXTRACT, "d2")["attempts"] == len(failures.RETRY_DELAYS_SECONDS) + 1

    world.model.failures.clear()
    queue.notify_scope_enabled("group", GROUP, USER)
    world.run()
    assert world.document("d2")["graph_status"] == "in_graph" and store.list_versions(SCOPE)[0]["excluded_document_ids"] == []


def test_a_failed_part_is_read_again_without_the_rest(world):
    world.upload("d1", *["filler"] * 4, f"{ADA}\n{CONTOSO}\n{WORKS}")
    world.model.failures["Ada"] = 1
    world.run()
    assert world.model.count("knowledge_graph_extraction") == 3, "Two parts, and one of them once more."
    assert ("Ada", "works_for", "Contoso") in world.graph()[1]


def test_an_unusable_model_fails_at_once_and_a_new_choice_tries_again(world):
    world.owners["group"].turned_on = [GROUP]
    world.settings["knowledge_graph_extraction_model"] = ""
    jobs.reconcile_changed_settings(world.settings)
    world.upload("d1", ADA)
    world.run()
    assert world.job(EXTRACT, "d1")["attempts"] == 1
    assert world.document("d1")["graph_status"] == "failed" and published(world) is None
    world.settings["knowledge_graph_extraction_model"] = "gpt-test"
    jobs.reconcile_changed_settings(world.settings)
    world.run()
    assert world.document("d1")["graph_status"] == "in_graph"


def test_text_that_is_not_searchable_yet_is_tried_again(world):
    world.upload("d1", ADA)
    late, world.chunks["d1"] = world.chunks["d1"], []
    world.make_due()
    job, = jobs.claim_due_jobs(1)
    jobs.run_graph_job(job)
    assert (world.job(EXTRACT, "d1")["status"], world.document("d1")["graph_status"]) == ("queued", "queued")
    world.chunks["d1"] = late
    world.run()
    assert world.document("d1")["graph_status"] == "in_graph"


def test_the_model_decides_what_is_the_same_and_it_stays_so(world):
    world.upload("d1", f"International Business Machines | Company | Computers\n{ADA}\nAda > works_for > International Business Machines")
    world.upload("d2", "IBM | Company | Computers\nLinus | Person | Engineer\nLinus > works_for > IBM")
    world.model.same = {frozenset(("IBM", "International Business Machines"))}
    world.run()
    nodes, edges = world.graph()
    company, = [node for node in nodes.values() if node["entity_type"] == "Company"]
    assert {company["name"], *company["aliases"]} == {"IBM", "International Business Machines"}
    assert sorted(company["source_document_ids"]) == ["d1", "d2"]
    assert sum(relationship == "works_for" for _, relationship, _ in edges) == 2
    assert "Linus" in nodes and "Ada" in nodes, "Similar people stay apart."

    asked = world.model.count("knowledge_graph_merges")
    world.model.same = set()
    queue.queue_graph_build(SCOPE, USER)
    world.run()
    again, = [node for node in world.graph()[0].values() if node["entity_type"] == "Company"]
    assert again["id"] == company["id"] and again["aliases"] == company["aliases"]
    assert world.model.count("knowledge_graph_merges") == asked, "A settled entity is not asked about again."


def test_who_can_read_an_edge_can_read_both_of_its_ends(world):
    """An edge shows its ends' names, so each of its documents must also be on both ends."""
    world.upload("d1", f"{ADA}\n{CONTOSO}\n{WORKS}", tags=["Finance"], document_classification="Internal")
    world.upload("d2", "Ada L | Person | Engineer\nContoso Ltd | Company | Maker\nAda L > works_for > Contoso Ltd",
                 tags=["finance"], document_classification="internal")
    world.model.same = {frozenset(("Ada", "Ada L")), frozenset(("Contoso", "Contoso Ltd"))}
    world.run()
    nodes, edges = world.graph()
    by_id = {node["id"]: node for node in nodes.values()}
    assert any(len(edge["source_document_ids"]) == 2 for edge in edges.values()), "The merged edge has both documents."
    for edge in edges.values():
        for end in ("source", "target"):
            node = by_id[edge[f"{end}_node_id"]]
            assert set(edge["source_document_ids"]) <= set(node["source_document_ids"])
            assert edge[f"{end}_node_name"] == node["name"]
            assert edge[f"{end}_entity_type"] == (node["entity_type"] or "")


def test_entities_that_could_not_be_asked_about_are_asked_at_the_next_build(world):
    world.upload("d1", "IBM | Company | Computers\nBig Blue | Company | Computers")
    world.model.same = {frozenset(("IBM", "Big Blue"))}
    world.model.failures["[Entry"] = 1
    world.run()
    nodes, _ = world.graph()
    assert nodes["Big Blue"]["attributes"] == {"merge_pending": True}
    assert store.list_versions(SCOPE)[0]["merge_pending_count"] == 1
    queue.queue_graph_build(SCOPE, USER)
    world.run()
    assert "Big Blue" not in world.graph()[0] or "IBM" not in world.graph()[0]


def test_a_build_that_stops_leaves_the_version_before_and_no_remains(world, monkeypatch):
    world.upload("d1", ADA)
    world.run()
    world.upload("d2", CONTOSO)
    write = jobs.write_graph_elements

    def fail_once(graph_key, items):
        write(graph_key, items)
        monkeypatch.setattr(jobs, "write_graph_elements", write)
        raise ServiceRequestError("Private test outage")

    monkeypatch.setattr(jobs, "write_graph_elements", fail_once)
    world.make_due()
    for _ in range(2):
        world.make_due()
        for job in jobs.claim_due_jobs(5):
            jobs.run_graph_job(job)
    assert published(world) == 1 and "Contoso" not in world.graph()[0]
    assert {key[0] for key in world.elements.items} == {f"{SCOPE}:v1"}
    assert world.job(BUILD)["status"] == "queued"
    world.run()
    assert "Contoso" in world.graph()[0]


def test_a_document_deleted_while_it_is_read_leaves_nothing(world):
    world.upload("d1", ADA)

    def delete(name, _content):
        if name == "knowledge_graph_extraction":
            world.model.before_reply = None
            queue.notify_document_deleted(world.documents["group"].items.pop("d1"), USER)

    world.model.before_reply = delete
    world.run()
    assert not world.extractions.items and world.job(EXTRACT, "d1") is None and published(world) is None


def test_deleting_the_last_document_publishes_an_empty_graph(world):
    world.upload("d1", ADA)
    world.run()
    queue.notify_document_deleted(world.documents["group"].items.pop("d1"), USER)
    world.run()
    assert world.graph() == ({}, {}) and published(world) == 2


def test_only_current_owned_and_approved_documents_are_read(world):
    world.upload("d1", ADA)
    world.run()
    # A new revision is a new document; the old record stays, archived.
    world.document("d1")["is_current_version"] = False
    world.upload("d1b", CONTOSO, revision_family_id="d1", version=2, file_name="d1.pdf")
    world.upload("d2", "Held | Person | x", generated_artifact_promotion_status="pending_approval")
    world.upload("d3", "Shared | Person | x", ready=False, group_id="other", shared_group_ids=[f"{GROUP},approved"])
    world.run()
    assert {name for name, node in world.graph()[0].items() if node["node_kind"] == "entity"} == {"Contoso"}
    assert (world.document("d1")["graph_status"], world.document("d1")["graph_version"]) == ("not_included", None)
    assert world.document("d2")["graph_status"] == "not_included" and "graph_status" not in world.document("d3")


def test_turning_a_graph_on_reads_the_documents_that_are_there(world):
    world.upload("d1", ADA, ready=False)
    world.upload("d2", "text", ready=False, file_name="d2.xlsx")
    world.upload("d3", "text", ready=False, status="Error: failed")
    queue.notify_scope_enabled("group", GROUP, USER)
    world.run()
    assert world.document("d1")["graph_status"] == "in_graph"
    assert world.document("d2")["graph_status"] == "not_included" and "graph_status" not in world.document("d3")


def test_an_admin_change_reaches_the_workspaces_it_lets_in_once(world):
    world.owners["group"].turned_on = [GROUP]
    world.upload("d1", ADA, ready=False)
    jobs.reconcile_changed_settings(world.settings)
    assert world.job(store.JOB_BACKFILL_SCOPE)["status"] == "queued"
    world.run()
    assert published(world) == 1
    jobs.reconcile_changed_settings(world.settings)
    assert world.job(store.JOB_BACKFILL_SCOPE)["status"] == "succeeded", "Unchanged settings queue nothing."


def test_turning_the_graph_off_stops_queued_work(world):
    world.upload("d1", ADA)
    world.enabled = False
    world.run()
    assert world.job(EXTRACT, "d1") is None and not world.model.calls
    assert world.document("d1")["graph_status"] is None


def test_a_job_that_keeps_taking_its_process_down_ends(world):
    world.upload("d1", ADA)
    world.make_due()
    for _ in range(jobs.MAX_ATTEMPTS):
        jobs.claim_due_jobs(1)
        world.job(EXTRACT, "d1")["lease_expires_at"] = ""
    world.run()
    assert world.document("d1")["graph_error"] == failures.FILE_INTERRUPTED_MESSAGE and not world.model.calls


@pytest.mark.parametrize("missing", ["index", "storage"])
def test_a_version_is_published_without_the_index_or_storage(world, monkeypatch, missing):
    if missing == "index":
        world.index.error = ResourceNotFoundError("Private test index")
    else:
        world.files = None
    world.upload("d1", ADA)
    world.run()
    version, = store.list_versions(SCOPE)
    assert version["status"] == "published"
    assert version["entity_index_ready"] is (missing != "index")
    assert (version["snapshot_path"] is None) is (missing == "storage")


def test_snapshots_go_with_their_versions(world):
    world.upload("d1", ADA)
    for _ in range(3):
        queue.queue_graph_build(SCOPE, USER)
        world.run()
    assert published(world) == 3
    assert {name for name in world.blob.blobs if name.endswith(".json")} == {f"group/{GROUP}/v2.json", f"group/{GROUP}/v3.json"}


def test_limits_keep_every_document_and_cap_the_rest():
    draft = build.GraphDraft()
    for number in range(300):
        draft.add_document({"id": f"d{number}", "file_name": "a.pdf"}, {
            "entities": [{
                "local_id": "e", "name": "Ada", "type": "Person", "description": f"Fact {number} " + "x" * 90,
                "source_refs": [{"chunk_id": f"{number}_{chunk}", "page_number": 1} for chunk in range(30)],
            }], "relationships": [],
        })
    nodes, _, _ = draft.build()
    ada = next(node for node in nodes if node["name"] == "Ada")
    assert len(ada["source_document_ids"]) == 300
    assert len(ada["source_refs"]) == build.MAX_SOURCE_REFS == len({ref["document_id"] for ref in ada["source_refs"]})
    assert len(ada["description"]) <= build.MAX_DESCRIPTION_CHARS


def test_the_loop_claims_under_the_lock_and_does_nothing_while_off(world, monkeypatch):
    ran, locks = [], []
    monkeypatch.setattr(jobs, "run_graph_job", lambda job: ran.append(job["source_id"]))
    worker = jobs.KnowledgeGraphWorker(
        acquire_lock=lambda name, lease_seconds: locks.append(name) or {"id": name},
        release_lock=lambda lock: locks.append("released"),
        app=SimpleNamespace(app_context=lambda: __import__("contextlib").nullcontext()),
    )
    world.settings["enable_knowledge_graph"] = False
    world.upload("d1", ADA)
    world.make_due()
    assert worker.tick() == 0 and not locks
    world.settings["enable_knowledge_graph"] = True
    assert worker.tick() == 1
    for thread in worker._threads:
        thread.join(5)
    assert ran == ["d1"] and locks == ["knowledge_graph_job_scan", "released"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
