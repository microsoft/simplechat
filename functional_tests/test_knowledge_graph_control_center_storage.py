#!/usr/bin/env python3
# test_knowledge_graph_control_center_storage.py
"""
Functional test for knowledge graph storage in Control Center.
Version: 1.0.409
Implemented in: 1.0.409

This test ensures that graph storage is measured from everything a workspace's graph stores,
cached next to the other storage figures by the same refresh for users, groups and public
workspaces, kept when it cannot be read, and shown with the graph's real state. It runs on
stand-ins and reads no Azure service.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceNotFoundError, ServiceRequestError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from test_support.cosmos_query_guard import assert_cosmos_query_supported

import functions_control_center_groups as group_rows
import functions_control_center_metrics as metrics
import functions_control_center_public_workspaces as public_rows
import functions_knowledge_graph_files as files
import functions_knowledge_graph_storage as storage
import functions_knowledge_graph_store as store
import functions_settings


SCOPE = "group:g-1"


class Container:
    """Answers the few queries the measurement sends, and fails on any other."""

    def __init__(self, partition_field, items=()):
        self.partition_field, self.items, self.queries, self.error = partition_field, list(items), [], None

    def query_items(self, query, parameters=None, partition_key=None, enable_cross_partition_query=False):
        assert_cosmos_query_supported(query)
        assert bool(partition_key) != enable_cross_partition_query
        self.queries.append(query)
        if self.error:
            raise self.error
        params = {entry["name"]: entry["value"] for entry in parameters or []}
        rows = [item for item in self.items if partition_key in (None, item[self.partition_field])]
        if query == "SELECT * FROM c":
            return iter([dict(row) for row in rows])
        if "SUM(c.size_bytes)" in query:
            return iter([sum(
                row["size_bytes"] for row in rows
                if row["scope_key"] == params["@scope_key"] and "size_bytes" in row
            )])
        if query.startswith("SELECT VALUE COUNT(1)") and "node_kind" in query:
            return iter([sum(row["item_type"] == "node" and row["node_kind"] == "entity" for row in rows)])
        if query.startswith("SELECT VALUE COUNT(1)") and "@source_types" in query:
            return iter([sum(
                row["item_type"] == "job" and row["job_type"] == params["@job_type"]
                and row["source_type"] in params["@source_types"] and row["status"] in params["@statuses"]
                and row["updated_at"] >= params["@since"] for row in rows
            )])
        if query.startswith("SELECT VALUE COUNT(1)") and "@job_types" in query:
            return iter([sum(
                row["item_type"] == "job" and row["job_type"] in params["@job_types"]
                and row["status"] in params["@statuses"] for row in rows
            )])
        assert query.startswith("SELECT c.item_type, c.version"), f"Unknown query: {query}"
        return iter([dict(row) for row in rows if row["item_type"] != "job" or row["job_type"] in params["@summary_jobs"]])


class Blobs:
    def __init__(self, blobs=None):
        self.blobs = blobs

    def get_container_client(self, name):
        assert name == files.CONTAINER_NAME
        return self

    def list_blobs(self, name_starts_with):
        if self.blobs is None:
            raise ResourceNotFoundError("no container")
        return [SimpleNamespace(name=n, size=s) for n, s in self.blobs.items() if n.startswith(name_starts_with)]


def size(item):
    return len(json.dumps(item, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def state(**changes):
    return {"id": SCOPE, "scope_key": SCOPE, "item_type": "workspace_state", "published_version": None,
            "building_version": None, "build": None, **changes}


def version(number, status, size_bytes=0, ready=False, scope=SCOPE):
    return {"id": f"{scope}:v{number}", "scope_key": scope, "item_type": "version", "version": number,
            "status": status, "size_bytes": size_bytes, "entity_index_ready": ready,
            "published_at": None if status == "building" else f"2026-12-2{number}T10:00:00+00:00"}


def job(job_type, status, source_id=""):
    return {"id": f"job-{job_type}-{source_id}", "scope_key": SCOPE, "item_type": "job", "job_type": job_type,
            "source_type": "document" if source_id else None, "status": status, "updated_at": "2026-12-23T10:00:00+00:00"}


def node(graph_key, node_id, kind="entity"):
    return {"id": node_id, "graph_key": graph_key, "item_type": "node", "node_kind": kind, "name": "é",
            "source_document_ids": ["d1"]}


@pytest.fixture
def world(monkeypatch):
    world = SimpleNamespace(
        versions=Container("scope_key"), elements=Container("graph_key"), extractions=Container("source_id"),
        blobs=Blobs({"group/g-1/v1.json": 70, "group/g-1/embeddings.npz": 30, "group/g-10/v1.json": 999}),
        enabled=True, saved={}, logs=[],
    )
    monkeypatch.setattr(store, "cosmos_graph_versions_container", world.versions)
    monkeypatch.setattr(store, "cosmos_graph_elements_container", world.elements)
    monkeypatch.setattr(store, "cosmos_graph_extractions_container", world.extractions)
    monkeypatch.setattr(storage, "get_knowledge_graph_files", lambda settings: files.KnowledgeGraphFiles(world.blobs))
    monkeypatch.setattr(storage, "is_knowledge_graph_enabled_for_scope", lambda *args, **kwargs: world.enabled)
    monkeypatch.setattr(storage, "log_event", lambda message, **kwargs: world.logs.append(message))
    return world


def fill(world):
    """Published v2, retained v1, v3 being built, two extractions and one of another workspace."""
    world.versions.items = [
        state(published_version=2, building_version=3, build={"total_documents": 2}),
        version(1, "superseded", 1000, ready=True), version(2, "published", 2000, ready=True), version(3, "building"),
        job("build_version", "running"),
        version(1, "published", 5555, scope="group:g-10"),
    ]
    world.elements.items = [
        node(f"{SCOPE}:v1", "a"), node(f"{SCOPE}:v2", "a"), node(f"{SCOPE}:v2", "b"),
        node(f"{SCOPE}:v2", "doc", kind="document"), node(f"{SCOPE}:v3", "a"),
    ]
    world.extractions.items = [
        {"source_id": "d1", "scope_key": SCOPE, "size_bytes": 300},
        {"source_id": "d2", "scope_key": SCOPE, "size_bytes": 200},
        {"source_id": "d9", "scope_key": "group:g-10", "size_bytes": 7777},
    ]


def test_every_stored_part_of_one_workspace_is_counted(world):
    fill(world)
    graph = storage.measure_knowledge_graph("group", "g-1", {})

    records = sum(size(item) for item in world.versions.items if item["scope_key"] == SCOPE)
    assert graph["cosmos_size"] == records + 1000 + 2000 + size(world.elements.items[-1]) + 500
    assert graph["blob_size"] == 100
    # One entity in v1 and two in v2; the document node is not in the index.
    assert graph["search_index_size"] == 3 * (1536 * 4 + 1024)
    assert graph["total_size"] == graph["cosmos_size"] + graph["blob_size"] + graph["search_index_size"]
    # A published version's elements are never read back for this.
    assert world.elements.queries.count("SELECT * FROM c") == 1


def test_a_workspace_without_a_graph_costs_one_query(world):
    graph = storage.measure_knowledge_graph("group", "g-1", {})
    assert (graph["total_size"], graph["status"], graph["published_version"]) == (0, "not_built", None)
    assert len(world.versions.queries) == 1 and not world.elements.queries and not world.extractions.queries


def test_a_missing_blob_container_and_other_dimensions(world):
    fill(world)
    world.blobs.blobs = None
    graph = storage.measure_knowledge_graph(
        "group", "g-1", {storage.EMBEDDING_VECTOR_PROFILE_KEY: {"dimensions": 3072}},
    )
    assert graph["blob_size"] == 0
    assert graph["search_index_size"] == 3 * (3072 * 4 + 1024)


@pytest.mark.parametrize("items, status, building", [
    ([], "not_built", None),
    ([state(published_version=1), version(1, "published")], "ready", None),
    ([state(), job("extract_source", "queued", "d1")], "queued", None),
    ([state(published_version=1), version(1, "published"), job("backfill_scope", "running")], "queued", None),
    ([state(), job("build_version", "queued")], "queued", None),
    ([state(building_version=1), version(1, "building"), job("build_version", "running")], "building", 1),
    # The worker stopped for good and left the number behind.
    ([state(building_version=1), version(1, "building"), job("build_version", "failed")], "failed", None),
    ([state(published_version=1), version(1, "published"), job("build_version", "failed")], "failed", None),
    ([state(published_version=1), version(1, "published"), job("extract_source", "failed", "d1"),
      job("build_version", "succeeded"), job("index_version", "queued")], "ready", None),
])
def test_status_is_the_same_live_and_when_measured(world, items, status, building):
    world.versions.items = items
    live = store.get_workspace_graph_summary(SCOPE)
    assert (live["status"], live["building_version"]) == (status, building)
    assert store.measure_workspace_graph_storage(SCOPE)["summary"] == live


def test_reading_and_failures_are_the_same_live_and_when_measured(world):
    waiting = {**job("build_version", "queued"), "failure_code": "throttled", "error": "Busy.", "failed_at": "t1",
               "not_before": "2026-12-23T14:00:00+00:00"}
    world.versions.items = [
        state(published_version=1), {**version(1, "published"), "started_at": "2026-12-23T09:00:00+00:00"}, waiting,
        job("extract_source", "queued", "d1"), job("extract_source", "succeeded", "d2"), job("extract_source", "failed", "d3"),
        {**job("extract_source", "succeeded", "d4"), "updated_at": "2026-12-20T10:00:00+00:00"},
        {**job("extract_source", "queued", "conversation:c1"), "source_type": "conversation"},
    ]
    live = store.get_workspace_graph_summary(SCOPE)
    assert live["reading"] == {"documents": {"total": 3, "completed": 1, "failed": 1}, "other": None}
    assert live["failure"] == {
        "code": "throttled", "message": "Busy.", "failed_at": "t1", "retry_at": "2026-12-23T14:00:00+00:00",
    }
    assert live["can_rebuild"] is True
    assert store.measure_workspace_graph_storage(SCOPE)["summary"] == live


def test_published_time_is_that_of_the_version_in_use(world):
    fill(world)
    assert store.get_workspace_graph_summary(SCOPE)["published_at"] == "2026-12-22T10:00:00+00:00"


# --- The refresh the other storage figures use --------------------------------------------


class EmptyContainer:
    def query_items(self, **kwargs):
        return iter([])


@pytest.fixture
def refresh(world, monkeypatch):
    for name in ("cosmos_user_documents_container", "cosmos_group_documents_container",
                 "cosmos_public_documents_container", "cosmos_activity_logs_container",
                 "cosmos_conversations_container", "cosmos_messages_container"):
        monkeypatch.setattr(metrics.config, name, EmptyContainer())
    monkeypatch.setattr(functions_settings, "get_settings", lambda *args, **kwargs: {})
    monkeypatch.setattr(functions_settings, "update_user_settings",
                        lambda user_id, update, **kwargs: world.saved.update(update) or True)

    def save_group(group_id, change, **kwargs):
        world.saved.update(change({"id": group_id}))
        return world.saved

    monkeypatch.setattr(metrics, "update_group_document_with_etag_guard", save_group)
    return world


def test_group_refresh_caches_the_figure_and_the_cache_serves_it(refresh):
    fill(refresh)
    group = {"id": "g-1", "name": "G", "users": [], "owner": {}}
    fresh = metrics.enhance_group_with_activity(group, force_refresh=True)
    cached = refresh.saved["metrics"]
    total = cached["knowledge_graph"]["total_size"]
    assert total > 0
    assert cached["document_metrics"]["knowledge_graph_size"] == total
    assert fresh["activity"]["document_metrics"]["knowledge_graph_size"] == total
    # Graph storage is its own value; the other two are unchanged by it.
    assert cached["document_metrics"]["ai_search_size"] == cached["document_metrics"]["storage_account_size"] == 0

    refresh.versions.queries.clear()
    served = metrics.enhance_group_with_activity({**group, "metrics": cached})
    assert served["activity"]["document_metrics"]["knowledge_graph_size"] == total
    assert served["activity"]["knowledge_graph"]["published_version"] == 2
    assert not refresh.versions.queries


def test_user_refresh_caches_the_figure(refresh):
    refresh.versions.items = [{**state(published_version=1), "id": "personal:u-1", "scope_key": "personal:u-1"}]
    metrics.enhance_user_with_activity({"id": "u-1", "settings": {}}, force_refresh=True)
    cached = refresh.saved["metrics"]
    assert cached["document_metrics"]["knowledge_graph_size"] == cached["knowledge_graph"]["total_size"] > 0
    served = metrics.enhance_user_with_activity({"id": "u-1", "settings": {"metrics": cached}})
    assert served["activity"]["knowledge_graph"] == cached["knowledge_graph"]


def test_a_failed_read_keeps_the_last_figures(refresh):
    refresh.versions.error = ServiceRequestError("down")
    previous = {"document_metrics": {"knowledge_graph_size": 42}, "knowledge_graph": {"total_size": 42}}
    metrics.enhance_group_with_activity({"id": "g-1", "users": [], "owner": {}, "metrics": previous}, force_refresh=True)
    assert refresh.saved["metrics"]["document_metrics"]["knowledge_graph_size"] == 42
    assert refresh.saved["metrics"]["knowledge_graph"] == {"total_size": 42}
    assert len(refresh.logs) == 1


def test_public_workspace_refresh_uses_the_same_functions():
    # The route module cannot be imported without the whole application, so its use is read.
    source = (ROOT / "application/single_app/route_backend_control_center.py").read_text(encoding="utf-8")
    body = source[source.index("def enhance_public_workspace_with_activity"):source.index("def get_activity_trends_data")]
    assert "refresh_knowledge_graph_metrics(\n            enhanced['activity'], 'public', workspace_id" in body
    assert "apply_cached_knowledge_graph_metrics(enhanced['activity'], cached_metrics)" in body
    assert "'knowledge_graph': enhanced['activity']['knowledge_graph']," in body
    assert source.count('"knowledge_graph_size_bytes"') == 3, "Each V2 export has the column."


# --- Rows and the details page -------------------------------------------------------------


def test_rows_carry_the_cached_figure_or_none():
    record = {"id": "x", "metrics": {"document_metrics": {"knowledge_graph_size": 9}}}
    assert group_rows.group_row(record, 0, 0, None)["knowledge_graph_size"] == 9
    assert public_rows.workspace_row(record)["knowledge_graph_size"] == 9
    assert group_rows.group_row({"id": "x"}, 0, 0, None)["knowledge_graph_size"] is None
    assert public_rows.workspace_row({"id": "x"})["knowledge_graph_size"] is None


def test_details_show_the_current_state_with_the_cached_size(world):
    fill(world)
    overview = storage.read_knowledge_graph_overview("group", "g-1", {"knowledge_graph": {"total_size": 5}}, {})
    assert (overview["enabled"], overview["status"], overview["published_version"], overview["total_size"]) == (
        True, "building", 2, 5)
    world.versions.error = ServiceRequestError("down")
    overview = storage.read_knowledge_graph_overview("group", "g-1", None, {})
    assert (overview["enabled"], overview["status"], overview["total_size"]) == (None, "unavailable", None)


def test_classic_page_shows_storage_and_state_of_a_workspace_with_a_graph():
    source = (ROOT / "application/single_app/static/js/control-center.js").read_text(encoding="utf-8")
    start = source.index("    renderKnowledgeGraphMetrics(docMetrics, graph) {")
    method = source[start:source.index("\n    }\n", start) + 6]
    script = (
        "const page = {" + method + ", formatBytes: (n) => `${n} B`, escapeHtml: (t) => t.replaceAll('<', '&lt;')};"
        "const show = (size, graph) => page.renderKnowledgeGraphMetrics({knowledge_graph_size: size}, graph);"
        "console.log(JSON.stringify([show(0, null), show(0, {enabled: false}),"
        " show(5, {enabled: true, status: 'failed', published_version: 2}), show(5, {enabled: false})]));"
    )
    result = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, encoding="utf-8", check=True)
    nothing, off, failed, stored = json.loads(result.stdout)
    assert (nothing, off) == ("", "")
    assert "5 B" in failed and "On · v2 · last build failed" in failed
    assert "5 B" in stored and "Off" in stored


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
