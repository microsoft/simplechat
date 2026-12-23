#!/usr/bin/env python3
# test_knowledge_graph_entity_index.py
"""
Functional test for putting published knowledge graphs in the search index.
Version: 1.0.373
Implemented in: 1.0.373

This test ensures that a graph published while the search index did not exist becomes searchable
once an administrator creates it, without a new version and without paying for embeddings that are
stored, that a version removed meanwhile leaves nothing in the index, and that the admin API counts
and queues only graphs that are in use.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceNotFoundError, ServiceRequestError
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_failures as failures
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_store as store
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

ADA = "Ada | Person | Engineer"
CONTOSO = "Contoso | Company | Maker"


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.owners["group"].turned_on = [GROUP]
    return world


def publish_without_index(world):
    world.index.error = ResourceNotFoundError("Private test index")
    world.upload("d1", f"{ADA}\n{CONTOSO}\nAda > works_for > Contoso")
    world.run()
    world.index.error = None
    assert not store.list_versions(SCOPE)[0]["entity_index_ready"] and not world.index.documents


def indexed(world):
    return {entry["name"] for entry in world.index.documents.values()}


def test_a_graph_built_without_the_index_becomes_searchable(world):
    publish_without_index(world)
    calls, embedded = len(world.model.calls), len(world.embedded)
    assert jobs.get_entity_index_progress(world.settings) == {"published": 1, "waiting": 1, "jobs": 0}
    assert jobs.queue_entity_index_jobs(world.settings, requested_by=USER) == 1
    assert jobs.get_entity_index_progress(world.settings)["jobs"] == 1
    world.run()

    assert indexed(world) == {"Ada", "Contoso"}, "Documents are not entities and are not indexed."
    node_ids = {node["id"] for node in world.graph()[0].values() if node["node_kind"] == "entity"}
    assert {entry["node_id"] for entry in world.index.documents.values()} == node_ids
    assert {entry["graph_version"] for entry in world.index.documents.values()} == {1}
    version, = store.list_versions(SCOPE)
    assert version["entity_index_ready"] is True and version["status"] == "published"
    assert (len(world.model.calls), len(world.embedded)) == (calls, embedded), "Stored embeddings are used again."
    assert jobs.get_entity_index_progress(world.settings) == {"published": 1, "waiting": 0, "jobs": 0}
    assert world.job(store.JOB_INDEX_VERSION)["outcome"] == "indexed"
    assert world.cache_resets == [("group", GROUP)], "Searches kept from before found nothing in the graph."


def test_a_search_cache_reset_exists_for_every_kind_of_workspace():
    import utils_cache

    assert jobs._SEARCH_CACHE_RESETS == {
        "personal": utils_cache.invalidate_personal_search_cache,
        "group": utils_cache.invalidate_group_search_cache,
        "public": utils_cache.invalidate_public_workspace_search_cache,
    }


def test_the_same_entries_result_as_from_a_build(world):
    world.upload("d1", f"{ADA}\n{CONTOSO}")
    world.run()
    built = {key: (entry["node_id"], list(entry["embedding"])) for key, entry in world.index.documents.items()}
    world.index.documents.clear()
    jobs.queue_entity_index_jobs(world.settings, everything=True)
    assert jobs.get_entity_index_progress(world.settings)["waiting"] == 1, "An index created again holds nothing."
    world.run()
    assert {key: (e["node_id"], list(e["embedding"])) for key, e in world.index.documents.items()} == built


def test_without_stored_embeddings_they_are_made_again_and_the_build_cache_is_kept(world):
    publish_without_index(world)
    cache = f"group/{GROUP}/embeddings.npz"
    stored = world.blob.blobs.pop(cache)
    embedded = len(world.embedded)
    jobs.queue_entity_index_jobs(world.settings)
    world.run()
    assert len(world.embedded) == embedded + 2 and indexed(world) == {"Ada", "Contoso"}
    assert cache not in world.blob.blobs, "Only a build decides what is kept for the next one."
    world.blob.blobs[cache] = stored


def test_an_index_that_is_still_missing_ends_the_job_without_a_retry(world):
    publish_without_index(world)
    world.index.error = ResourceNotFoundError("Private test index")
    jobs.queue_entity_index_jobs(world.settings)
    world.run()
    job = world.job(store.JOB_INDEX_VERSION)
    assert (job["status"], job["outcome"], job["attempts"]) == ("succeeded", "index_missing", 1)
    assert world.cache_resets == []
    assert jobs.get_entity_index_progress(world.settings)["waiting"] == 1


def test_a_failed_upload_is_tried_again_and_says_nothing_private(world):
    publish_without_index(world)
    world.index.error = ServiceRequestError("Private test outage")
    jobs.queue_entity_index_jobs(world.settings)
    world.run()
    job = world.job(store.JOB_INDEX_VERSION)
    assert (job["status"], job["attempts"]) == ("failed", len(failures.RETRY_DELAYS_SECONDS) + 1)
    assert job["error"] == failures.describe_failure(store.JOB_INDEX_VERSION, None)
    assert world.document("d1")["graph_status"] == "in_graph", "The document itself did not fail."


def test_a_version_removed_while_it_is_indexed_leaves_no_entries(world, monkeypatch):
    publish_without_index(world)
    record = jobs.record_version_details

    def remove_first(graph_key, **details):
        store.delete_version(graph_key)
        record(graph_key, **details)

    monkeypatch.setattr(jobs, "record_version_details", remove_first)
    jobs.queue_entity_index_jobs(world.settings)
    world.run()
    assert not world.index.documents and world.job(store.JOB_INDEX_VERSION)["outcome"] == "superseded"


def test_indexing_goes_ahead_of_reading_documents(world):
    publish_without_index(world)
    world.upload("d2", ADA)
    jobs.queue_entity_index_jobs(world.settings)
    world.make_due()
    job, = jobs.claim_due_jobs(1)
    assert job["job_type"] == store.JOB_INDEX_VERSION


def test_only_graphs_in_use_are_counted_and_queued(world, monkeypatch):
    publish_without_index(world)
    world.owners["group"].turned_on = []
    assert jobs.get_entity_index_progress(world.settings) == {"published": 0, "waiting": 0, "jobs": 0}
    assert jobs.queue_entity_index_jobs(world.settings, everything=True) == 0
    world.owners["group"].turned_on = [GROUP]
    monkeypatch.setattr(jobs, "is_knowledge_graph_allowed_for_scope", lambda *args: False)
    assert jobs.queue_entity_index_jobs(world.settings, everything=True) == 0
    assert world.job(store.JOB_INDEX_VERSION) is None


def test_only_the_version_readers_use_counts(world):
    publish_without_index(world)
    queue.queue_graph_build(SCOPE, USER)
    world.run()
    assert [version["version"] for version in store.list_versions(SCOPE)] == [2, 1]
    # A publish that stopped halfway can leave the older version saying it is published.
    world.versions.items[(SCOPE, f"{SCOPE}:v1")]["status"] = "published"
    assert store.list_published_versions() == [
        {"scope_key": SCOPE, "graph_key": f"{SCOPE}:v2", "entity_index_ready": True},
    ]


# ---------------------------------------------------------------------------
# The admin API
# ---------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    import route_backend_knowledge_graph_index as routes

    calls = []
    for decorator in ("login_required", "admin_required"):
        def mark(function, name=decorator):
            calls.append((name, function.__name__))
            return function
        monkeypatch.setattr(routes, decorator, mark)
    monkeypatch.setattr(routes, "get_settings", lambda: {"enable_knowledge_graph": True})
    monkeypatch.setattr(routes, "get_current_user_id", lambda: "admin-1")
    monkeypatch.setattr(routes, "log_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(routes, "get_entity_index_progress", lambda settings: {"published": 2, "waiting": 1, "jobs": 0})
    queued = []
    monkeypatch.setattr(
        routes, "queue_entity_index_jobs", lambda settings, **options: queued.append(options) or 1,
    )
    app, blueprint = Flask(__name__), Blueprint("graph_index", __name__)
    routes.register_route_backend_knowledge_graph_index(blueprint)
    app.register_blueprint(blueprint)
    return SimpleNamespace(http=app.test_client(), calls=calls, queued=queued, routes=routes)


def test_the_admin_api_reports_and_queues(client):
    assert sorted(name for name, _ in client.calls) == ["admin_required"] * 2 + ["login_required"] * 2
    response = client.http.get("/api/admin/knowledge-graph/search-index")
    assert response.get_json() == {"published": 2, "waiting": 1, "jobs": 0}
    assert response.headers["Cache-Control"] == "no-store"
    for body, everything in ((None, False), ({}, False), ({"all": "yes"}, False), ([], False), ({"all": True}, True)):
        response = client.http.post("/api/admin/knowledge-graph/search-index/reindex", json=body)
        assert (response.status_code, response.get_json()) == (202, {"queued": 1})
        assert client.queued[-1] == {"requested_by": "admin-1", "everything": everything}


def test_a_failure_carries_no_internal_detail(client, monkeypatch):
    def fail(settings):
        raise ServiceRequestError("Private test outage")

    monkeypatch.setattr(client.routes, "get_entity_index_progress", fail)
    response = client.http.get("/api/admin/knowledge-graph/search-index")
    assert response.status_code == 500 and "Private" not in response.get_data(as_text=True)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
