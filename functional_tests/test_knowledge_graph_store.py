#!/usr/bin/env python3
# test_knowledge_graph_store.py
"""
Functional test for the knowledge graph storage layer.
Version: 1.0.454
Implemented in: 1.0.350

This test ensures that graph extractions, elements and versions are stored as the contract in
docs/explanation/features/KNOWLEDGE_GRAPH.md describes: scope keys, splitting of large
extractions, version create, publish, supersede and retention, neighborhood reads, and that a
workspace without a published version returns nothing.

Records come back as the installed SDK's CosmosDict. Queries run through a small evaluator that
fails on any condition it does not know, so a query is never silently answered with every row.
"""

import json
import re
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceNotFoundError, ServiceRequestError

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from test_support.cosmos_query_guard import assert_cosmos_query_supported
from test_support.orchestration_revisions import AtomicMemoryContainer

import functions_knowledge_graph_store as store


SCOPE = "group:g-1"
QUERY = re.compile(
    r"SELECT (?P<select>\*|VALUE c\.id|VALUE c\.cluster_ids|c\.id, c\.degree|c\.id, c\.cluster_ids|"
    r"c\.item_type, c\.version[\w., ]+|VALUE COUNT\(1\)) FROM c"
    r"(?: WHERE (?P<where>.+?))?"
    r"(?: ORDER BY c\.(?P<order>\w+)(?: (?P<direction>ASC|DESC))?)?"
    r"(?: OFFSET (?P<offset>@?\w+) LIMIT (?P<limit>@?\w+))?$"
)
# The store's conditions that are more than "one property compared with one value".
GROUPS = {
    "(CONTAINS(c.name_normalized, @query) OR "
    "EXISTS(SELECT VALUE a FROM a IN c.aliases WHERE CONTAINS(a, @query, true)))":
        lambda row, params: params["@query"] in row["name_normalized"] or any(
            params["@query"] in alias.lower() for alias in row["aliases"]
        ),
    "(CONTAINS(c.source_node_name_normalized, @query) OR CONTAINS(c.target_node_name_normalized, @query))":
        lambda row, params: params["@query"] in row["source_node_name_normalized"]
        or params["@query"] in row["target_node_name_normalized"],
    "(c.source_node_id = @node_id OR c.target_node_id = @node_id)":
        lambda row, params: params["@node_id"] in (row["source_node_id"], row["target_node_id"]),
    "(ARRAY_CONTAINS(@ids, c.source_node_id) OR ARRAY_CONTAINS(@ids, c.target_node_id))":
        lambda row, params: row["source_node_id"] in params["@ids"] or row["target_node_id"] in params["@ids"],
    "EXISTS(SELECT VALUE d FROM d IN c.source_document_ids WHERE NOT ARRAY_CONTAINS(@denied, d))":
        lambda row, params: any(d not in params["@denied"] for d in row["source_document_ids"]),
    "NOT EXISTS(SELECT VALUE r FROM r IN c.required_source_ids WHERE ARRAY_CONTAINS(@denied, r))":
        lambda row, params: not any(r in params["@denied"] for r in row.get("required_source_ids") or []),
    "(c.source_entity_type != '' AND c.target_entity_type != '')":
        lambda row, params: row["source_entity_type"] != "" and row["target_entity_type"] != "",
    "(c.source_entity_type = '' OR c.target_entity_type = '')":
        lambda row, params: row["source_entity_type"] == "" or row["target_entity_type"] == "",
    "(c.item_type != 'job' OR ARRAY_CONTAINS(@summary_jobs, c.job_type))":
        lambda row, params: row["item_type"] != "job" or row["job_type"] in params["@summary_jobs"],
    "ARRAY_CONTAINS(@source_types, c.source_type)": lambda row, params: row.get("source_type") in params["@source_types"],
    "ARRAY_CONTAINS(@job_types, c.job_type)": lambda row, params: row.get("job_type") in params["@job_types"],
    "ARRAY_CONTAINS(@statuses, c.status)": lambda row, params: row.get("status") in params["@statuses"],
    "ARRAY_CONTAINS(@ids, c.id)": lambda row, params: row["id"] in params["@ids"],
    "ARRAY_CONTAINS(c.cluster_ids, @cluster_id)":
        lambda row, params: params["@cluster_id"] in (row.get("cluster_ids") or []),
    "ARRAY_LENGTH(c.cluster_ids) > 0": lambda row, params: bool(row.get("cluster_ids")),
}


def _condition(text, row, params):
    if text in GROUPS:
        return GROUPS[text](row, params)
    match = re.fullmatch(r"c\.(\w+) (=|>=) ('\w+'|@\w+)", text)
    assert match, f"The test container does not know this condition: {text}"
    field, operator, operand = match.groups()
    value = operand.strip("'") if operand.startswith("'") else params[operand]
    return row.get(field) == value if operator == "=" else row[field] >= value


class GraphContainer(AtomicMemoryContainer):
    """Partitioned SDK-shaped storage with an evaluator for the store's own queries."""

    def query_items(self, query, parameters=None, partition_key=None, **kwargs):
        assert not kwargs and partition_key, "Every graph query stays inside one partition."
        assert_cosmos_query_supported(query)
        self.queries.append((query, partition_key))
        params = {entry["name"]: entry["value"] for entry in parameters or []}
        parsed = QUERY.fullmatch(query)
        assert parsed, f"The test container does not know this query: {query}"
        where = parsed["where"] or ""
        names = {f"<{index}>": group for index, group in enumerate(GROUPS)}
        for name, group in names.items():
            where = where.replace(group, name)
        conditions = [names.get(text, text) for text in where.split(" AND ") if text]
        rows = [
            deepcopy(item) for (partition, _), item in self.items.items()
            if partition == partition_key and all(_condition(text, item, params) for text in conditions)
        ]
        if parsed["order"]:
            rows.sort(key=lambda row: row[parsed["order"]], reverse=parsed["direction"] == "DESC")
        if parsed["limit"]:
            start, count = (params[v] if v.startswith("@") else int(v) for v in (parsed["offset"], parsed["limit"]))
            rows = rows[start:start + count]
        if parsed["select"] == "VALUE COUNT(1)":
            return iter([len(rows)])
        if parsed["select"].startswith("VALUE c."):
            return iter([row[parsed["select"][len("VALUE c."):]] for row in rows])
        return iter(rows)


class SearchIndex:
    def __init__(self):
        self.documents, self.error = {}, None

    def write(self, client, operation, *, documents):
        assert client is self
        if self.error:
            raise self.error
        for document in documents:
            if operation == "upload_documents":
                self.documents[document["id"]] = document
            else:
                assert operation == "delete_documents"
                self.documents.pop(document["id"], None)

    def search(self, **kwargs):
        self.last_search = kwargs
        return [{"node_id": "n1", "name": "Ada", "entity_type": "person", "description": "", "@search.score": 2.0}]


@pytest.fixture
def world(monkeypatch):
    world = SimpleNamespace(
        extractions=GraphContainer("source_id"), elements=GraphContainer("graph_key"),
        versions=GraphContainer("scope_key"), index=SearchIndex(), settings={}, logs=[],
    )
    monkeypatch.setattr(store, "cosmos_graph_extractions_container", world.extractions)
    monkeypatch.setattr(store, "cosmos_graph_elements_container", world.elements)
    monkeypatch.setattr(store, "cosmos_graph_versions_container", world.versions)
    monkeypatch.setitem(store.CLIENTS, store.GRAPH_SEARCH_CLIENT, world.index)
    monkeypatch.setattr(store, "_execute_document_search_write", world.index.write)
    monkeypatch.setattr(store, "get_settings", lambda: world.settings)
    monkeypatch.setattr(store, "log_event", lambda message, **kwargs: world.logs.append(message))
    return world


def node(node_id, **fields):
    return {
        "id": node_id, "item_type": "node", "node_kind": "entity", "entity_type": "person",
        "name": node_id, "source_document_ids": ["d1"], **fields,
    }


def edge(source, target, weight=1, **fields):
    return {
        "id": f"{source}-{target}", "item_type": "edge", "source_node_id": source, "target_node_id": target,
        "relationship_type": "knows", "weight": weight, "source_document_ids": ["d1"],
        "source_node_name": source, "source_entity_type": "person", "target_node_name": target, **fields,
    }


def build(items=(), scope=SCOPE):
    record = store.create_version(scope)
    store.write_graph_elements(record["id"], items or [node("n1")])
    return record


def test_scope_key_follows_the_document_access_format():
    from functions_document_access_index import build_document_access_scope_key

    for scope_type in ("personal", "group", "public"):
        assert store.build_knowledge_graph_scope_key(scope_type, "id-1") == f"{scope_type}:id-1"
    assert store.build_knowledge_graph_scope_key(" Group ", " g-1 ") == SCOPE
    assert store.build_knowledge_graph_scope_key("group", "g-1") == build_document_access_scope_key("group", "g-1")
    for scope_type, scope_id in (("group", ""), ("", "g-1"), (None, None), ("chat", "c-1")):
        assert store.build_knowledge_graph_scope_key(scope_type, scope_id) is None


def test_extraction_is_split_into_parts_and_read_back_whole(world, monkeypatch):
    monkeypatch.setattr(store, "MAX_ITEM_BYTES", 1500)
    entities = [{"local_id": f"e{i}", "name": "é" * 20, "type": "person"} for i in range(30)]
    relationships = [{"source_local_id": "e1", "target_local_id": "e2", "type": "knows"} for _ in range(15)]
    part = {
        "extraction_model": "m", "ontology_revision": 3, "entities": entities, "relationships": relationships,
        "token_usage": {"prompt_tokens": 10, "completion_tokens": 4},
    }
    saved = store.save_extraction_parts("document", "d1", 7, SCOPE, [part, part])

    items = [item for (source, _), item in world.extractions.items.items() if source == "d1"]
    assert saved == len(items) > 2
    assert sorted(item["id"] for item in items) == sorted(f"d1:7:{i}" for i in range(saved))
    assert all(item["part_count"] == saved and item["scope_key"] == SCOPE for item in items)
    assert all(len(json.dumps(store._clean(item), separators=(",", ":"))) <= 1500 for item in items)

    extraction = store.get_extraction("d1", 7)
    assert extraction["entities"] == entities * 2
    assert extraction["relationships"] == relationships * 2
    assert extraction["token_usage"] == {"prompt_tokens": 20, "completion_tokens": 8}
    assert extraction["extraction_model"] == "m" and extraction["ontology_revision"] == 3
    assert store.get_extraction("d1", 8) is None

    with pytest.raises(store.KnowledgeGraphItemTooLargeError):
        store.save_extraction_parts("document", "d2", 1, SCOPE, [{"entities": [{"name": "x" * 2000}]}])


def test_stored_size_of_an_extraction_includes_its_tables(world):
    part = {"extraction_model": "m", "ontology_revision": 1, "entities": [], "relationships": [],
            "token_usage": {"prompt_tokens": 1, "completion_tokens": 1}}
    tables = [{"id": "t1", "columns": [{"name": "Supplier", "values": ["é" * 200]}]}]
    store.save_extraction_parts("document", "plain", 1, SCOPE, [part])
    store.save_extraction_parts("document", "sheet", 1, SCOPE, [{**part, "tables": tables}])

    sizes = {source: item["size_bytes"] for (source, _), item in world.extractions.items.items()}
    assert sizes["sheet"] - sizes["plain"] >= 400, "The tables of a spreadsheet are part of its size."
    assert store.get_extraction("sheet", 1)["tables"] == tables


def test_saving_again_replaces_and_an_unfinished_save_is_not_returned(world, monkeypatch):
    three = [{"entities": [{"local_id": str(i)}]} for i in range(3)]
    assert store.save_extraction_parts("document", "d1", "r1", SCOPE, three) == 3
    assert store.save_extraction_parts("document", "d1", "r1", SCOPE, three[:1]) == 1
    assert store.get_extraction("d1", "r1")["entities"] == [{"local_id": "0"}]
    assert len(world.extractions.items) == 1

    # The first of two new parts lands and the second does not.
    monkeypatch.setattr(store, "MAX_BATCH_OPERATIONS", 1)

    def stop_writes():
        world.extractions.fail_writes = True

    world.extractions.after_batch = stop_writes
    with pytest.raises(Exception):
        store.save_extraction_parts("document", "d1", "r1", SCOPE, three[:2])
    assert store.get_extraction("d1", "r1") is None


def test_unpublished_workspace_returns_nothing(world):
    record = build([node("n1"), node("n2"), edge("n1", "n2")])
    assert record["version"] == 1 and record["status"] == "building"
    graph_key = store.get_published_graph_key(SCOPE)
    assert graph_key is None
    empty = {"items": [], "page": 1, "page_size": 50, "total": 0}
    assert store.query_nodes(graph_key) == empty
    assert store.query_edges(graph_key) == empty
    assert store.get_node(graph_key, "n1") is None
    assert store.get_neighborhood(graph_key, "n1") == {"center_node_id": None, "nodes": [], "edges": [], "truncated": False}
    assert store.search_graph_entities(graph_key, search_text="n1") == []
    assert store.measure_graph_size_bytes(SCOPE) == 0
    assert store.get_workspace_graph_state(SCOPE)["building_version"] == 1

    unknown = store.get_workspace_graph_state("public:none")
    assert unknown["published_version"] is None and unknown["node_count"] == 0
    assert store.list_versions("public:none") == [] and store.get_ontology("public:none") is None


def test_publish_switches_supersedes_and_keeps_two_versions(world):
    first = build([node("n1"), node("n2"), edge("n1", "n2")])
    published = store.publish_version(SCOPE, 1, excluded_document_ids=["bad"])
    assert published["status"] == "published" and published["published_at"]
    assert (published["node_count"], published["edge_count"]) == (2, 1)
    assert published["excluded_document_ids"] == ["bad"]
    state = store.get_workspace_graph_state(SCOPE)
    assert (state["published_version"], state["building_version"], state["node_count"]) == (1, None, 2)
    assert store.get_published_graph_key(SCOPE) == first["id"] == f"{SCOPE}:v1"

    stored = [store._clean(item) for item in world.elements.items.values()]
    exact = sum(len(json.dumps(i, separators=(",", ":"), ensure_ascii=False).encode()) for i in stored)
    assert store.measure_graph_size_bytes(SCOPE) == state["size_bytes"] == published["size_bytes"] == exact

    build()
    assert store.get_published_graph_key(SCOPE) == f"{SCOPE}:v1"
    store.publish_version(SCOPE, 2)
    assert [(v["version"], v["status"]) for v in store.list_versions(SCOPE)] == [(2, "published"), (1, "superseded")]

    build()
    store.publish_version(SCOPE, 3)
    assert [(v["version"], v["status"]) for v in store.list_versions(SCOPE)] == [(3, "published"), (2, "superseded")]
    assert {key for key, _ in world.elements.items} == {f"{SCOPE}:v2", f"{SCOPE}:v3"}


@pytest.mark.parametrize("setting,kept", [(1, [4]), (3, [4, 3, 2]), ("bad", [4, 3]), (0, [4])])
def test_retention_follows_the_setting(world, setting, kept):
    world.settings["knowledge_graph_retained_versions"] = setting
    for version in range(1, 5):
        build()
        store.publish_version(SCOPE, version)
    assert [record["version"] for record in store.list_versions(SCOPE)] == kept


def test_publish_order_and_abandoned_builds(world):
    build()
    build()
    store.publish_version(SCOPE, 2)
    # Version 1 can no longer publish, so its build is removed and its number is not reused.
    assert [record["version"] for record in store.list_versions(SCOPE)] == [2]
    with pytest.raises(store.KnowledgeGraphVersionError):
        store.publish_version(SCOPE, 1)
    with pytest.raises(store.KnowledgeGraphVersionError):
        store.write_graph_elements(f"{SCOPE}:v1", [node("n1")])
    assert store.create_version(SCOPE)["version"] == 3


def test_newer_published_version_is_not_replaced_by_an_older_build(world):
    build()
    build()
    # The newer build publishes between the older publish's read and its switch.
    state = store._empty_workspace_state(SCOPE)
    world.versions.upsert_item({**state, "published_version": 2})
    with pytest.raises(store.KnowledgeGraphVersionError):
        store.publish_version(SCOPE, 1)
    assert store.get_published_graph_key(SCOPE) == f"{SCOPE}:v2"


def test_interrupted_publish_finishes_on_the_next_run(world, monkeypatch):
    build()
    store.publish_version(SCOPE, 1)
    build()
    real = store._update_item

    def fail_on_version(container, item_id, *args, **kwargs):
        # The first write to the version lists its documents; readers need it before the switch.
        if item_id == f"{SCOPE}:v2" and store.get_published_graph_key(SCOPE) == f"{SCOPE}:v2":
            raise ServiceRequestError("stopped")
        return real(container, item_id, *args, **kwargs)

    monkeypatch.setattr(store, "_update_item", fail_on_version)
    with pytest.raises(ServiceRequestError):
        store.publish_version(SCOPE, 2)
    assert store.get_published_graph_key(SCOPE) == f"{SCOPE}:v2"
    assert store.get_denied_document_ids(f"{SCOPE}:v2", []) == ["d1"]
    monkeypatch.setattr(store, "_update_item", real)
    store.publish_version(SCOPE, 2)
    assert [record["status"] for record in store.list_versions(SCOPE)] == ["published", "superseded"]


def test_failed_removal_of_an_old_version_does_not_fail_the_publish(world):
    world.settings["knowledge_graph_retained_versions"] = 1
    build()
    store.publish_version(SCOPE, 1)
    build()
    world.index.error = RuntimeError("search writes are frozen")
    assert store.publish_version(SCOPE, 2)["status"] == "published"
    assert len(world.logs) == 1 and len(store.list_versions(SCOPE)) == 2
    world.index.error = None
    build()
    store.publish_version(SCOPE, 3)
    assert [record["version"] for record in store.list_versions(SCOPE)] == [3]


def test_state_update_applies_to_a_concurrent_writers_version(world):
    build()

    def other_writer():
        key = (SCOPE, SCOPE)
        world.versions.items[key] = {**world.versions.items[key], "ontology_revision": 9, "_etag": "other"}

    world.versions.before_replace = other_writer
    store.publish_version(SCOPE, 1)
    state = store.get_workspace_graph_state(SCOPE)
    assert (state["ontology_revision"], state["published_version"]) == (9, 1)


def test_deleting_the_published_version_unpublishes_first(world):
    record = build()
    store.publish_version(SCOPE, 1)
    store.index_graph_entities(record["id"], [{"node_id": "n1", "name": "n1"}])
    store.delete_version(record["id"])
    state = store.get_workspace_graph_state(SCOPE)
    assert (state["published_version"], state["node_count"], state["size_bytes"]) == (None, 0, 0)
    assert not world.elements.items and not world.index.documents and store.list_versions(SCOPE) == []

    world.index.error = ResourceNotFoundError("the index was never created")
    record = build()
    store.delete_version(record["id"])
    assert not world.elements.items


def test_neighborhood_depth_limit_and_partition(world):
    record = build([
        *(node(name) for name in "abcde"),
        edge("a", "b", 5), edge("c", "a", 3), edge("b", "d", 2), edge("d", "e", 1), edge("a", "missing", 9),
    ])
    other = build([node("a"), node("z"), edge("a", "z", 50)], scope="group:g-2")
    key = record["id"]

    one = store.get_neighborhood(key, "a")
    assert [item["id"] for item in one["nodes"]] == ["a", "b", "c"]
    assert {item["id"] for item in one["edges"]} == {"a-b", "c-a"}
    two = store.get_neighborhood(key, "a", depth=2)
    assert {item["id"] for item in two["nodes"]} == set("abcd")
    assert {item["id"] for item in store.get_neighborhood(key, "a", depth=99)["nodes"]} == set("abcde")
    limited = store.get_neighborhood(key, "e", depth=3, limit=2)
    assert [item["id"] for item in limited["nodes"]] == ["e", "d"]
    assert [item["id"] for item in limited["edges"]] == ["d-e"]
    assert limited["truncated"] is True and one["truncated"] is False and one["center_node_id"] == "a"
    assert store.get_neighborhood(key, "none") == {"center_node_id": None, "nodes": [], "edges": [], "truncated": False}
    assert {item["id"] for item in store.get_neighborhood(other["id"], "a")["nodes"]} == {"a", "z"}
    assert {partition for _, partition in world.elements.queries} == {key, other["id"]}
    assert not any(field.startswith("_") for item in two["nodes"] + two["edges"] for field in item)


def test_node_and_edge_pages(world):
    key = build([
        node("n1", name="Ada  Lovelace", degree=2), node("n2", name="Babbage", degree=9, aliases=["ADA's friend"]),
        node("t1", node_kind="tag", entity_type=None, name="Finance"),
        edge("n1", "n2", 1), edge("n2", "t1", 4, relationship_type="tagged"),
        {"id": "c1", "item_type": "cluster", "level": 0, "node_count": 2},
    ])["id"]
    assert [item["id"] for item in store.query_nodes(key)["items"]] == ["n1", "n2", "t1"]
    assert [item["id"] for item in store.query_nodes(key, sort="degree")["items"]] == ["n2", "n1", "t1"]
    with pytest.raises(ValueError):
        store.query_nodes(key, sort="weight")
    assert [item["id"] for item in store.query_nodes(key, query=" ADA ")["items"]] == ["n1", "n2"]
    assert [item["id"] for item in store.query_nodes(key, query="ada lovelace")["items"]] == ["n1"]
    assert [item["id"] for item in store.query_nodes(key, node_kind="tag")["items"]] == ["t1"]
    assert store.query_nodes(key, entity_type="person")["total"] == 2
    second = store.query_nodes(key, page=2, page_size=2)
    assert ([item["id"] for item in second["items"]], second["total"]) == (["t1"], 3)
    assert [item["id"] for item in store.query_edges(key)["items"]] == ["n2-t1", "n1-n2"]
    assert store.query_edges(key, relationship_type="tagged")["total"] == 1
    assert store.get_node(key, "n1")["name_normalized"] == "ada lovelace"
    assert store.get_node(key, "n1-n2") is None and store.get_node(key, "none") is None
    assert store.get_node(key, "a/b") is None


def test_edges_are_found_by_an_end_name_and_by_node(world):
    key = build([
        node("n1", name="Ada"), node("n2", name="Babbage"), node("n3", name="Turing"),
        edge("n1", "n2", 1, source_node_name="Ada  Lovelace", target_node_name="Babbage", target_entity_type=None),
        edge("n2", "n3", 4, source_node_name="Babbage", target_node_name="Turing", relationship_type="taught"),
    ])["id"]
    found = store.query_edges(key, query=" ada LOVELACE")["items"]
    assert [item["id"] for item in found] == ["n1-n2"]
    assert (found[0]["source_node_name"], found[0]["target_entity_type"]) == ("Ada  Lovelace", "")
    assert [item["id"] for item in store.query_edges(key, query="babb")["items"]] == ["n2-n3", "n1-n2"]
    assert [item["id"] for item in store.query_edges(key, node_id="n3")["items"]] == ["n2-n3"]
    assert store.query_edges(key, node_id="n2", relationship_type="knows")["total"] == 1
    assert store.count_elements(key, "edge", type_name="taught") == 1
    assert store.count_elements(key, "node") == 3 and store.count_elements(None, "node") == 0


def test_neighborhood_keeps_the_most_connected_nodes(world):
    # The lightest edge leads to the best connected node.
    key = build([
        node("hub"), *(node(f"n{i}", degree=i) for i in range(1, 6)),
        *(edge("hub", f"n{i}", 10 - i) for i in range(1, 6)),
    ])["id"]
    found = store.get_neighborhood(key, "hub", limit=3)
    assert [item["id"] for item in found["nodes"]] == ["hub", "n5", "n4"] and found["truncated"] is True
    assert {item["id"] for item in found["edges"]} == {"hub-n5", "hub-n4"}
    exact = store.get_neighborhood(key, "hub", limit=6)
    assert len(exact["nodes"]) == 6 and exact["truncated"] is False
    assert store.get_neighborhood(key, "hub", limit=1)["truncated"] is True


def linked_graph():
    """An entity with 30 documents and 2 other entities, one of them two steps away."""
    related = {"target_entity_type": "person"}
    return build([
        node("a", degree=31), node("b", degree=2), node("c", degree=1),
        *(node(f"doc{n}", node_kind="document", entity_type=None, degree=9) for n in range(30)),
        edge("a", "b", 3, **related), edge("b", "c", 2, **related),
        *(edge("a", f"doc{n}", 9, relationship_type="mentioned_in") for n in range(30)),
    ])["id"]


def test_edges_are_read_by_kind(world):
    key = linked_graph()
    found = store.query_edges(key, node_id="a", edge_kind=store.EDGE_KIND_RELATIONSHIP)
    assert ([item["id"] for item in found["items"]], found["total"]) == (["a-b"], 1)
    links = store.query_edges(key, node_id="a", edge_kind=store.EDGE_KIND_LINK, page_size=5)
    assert links["total"] == 30 and {item["relationship_type"] for item in links["items"]} == {"mentioned_in"}
    assert store.query_edges(key, node_id="a")["total"] == 31, "Without a kind every edge is read."
    both = store.query_edges(key, edge_kind=store.EDGE_KIND_LINK, relationship_type="knows")
    assert both["total"] == 0, "The kind and the type both apply."
    with pytest.raises(ValueError):
        store.query_edges(key, edge_kind="documents")


def test_neighborhood_of_one_kind_is_not_crowded_out_by_the_other(world):
    key = linked_graph()
    everything = store.get_neighborhood(key, "a", depth=2, limit=5)
    assert everything["truncated"] and "b" not in {item["id"] for item in everything["nodes"]}
    entities = store.get_neighborhood(key, "a", depth=2, limit=5, edge_kind=store.EDGE_KIND_RELATIONSHIP)
    assert [item["id"] for item in entities["nodes"]] == ["a", "b", "c"]
    assert {item["id"] for item in entities["edges"]} == {"a-b", "b-c"}
    assert entities["truncated"] is False, "Only edges of the asked kind count towards the limit."
    links = store.get_neighborhood(key, "b", depth=2, edge_kind=store.EDGE_KIND_LINK)
    assert [item["id"] for item in links["nodes"]] == ["b"] and not links["edges"]
    with pytest.raises(ValueError):
        store.get_neighborhood(key, "a", edge_kind="")
    typed = store.get_neighborhood(key, "a", depth=2, limit=5, relationship_type="knows")
    assert ([item["id"] for item in typed["nodes"]], typed["truncated"]) == (["a", "b", "c"], False)
    assert store.get_neighborhood(key, "a", limit=5, relationship_type="mentioned_in")["truncated"] is True
    denied = store.get_neighborhood(key, "a", edge_kind=store.EDGE_KIND_RELATIONSHIP, denied_document_ids=["d1"])
    assert denied["center_node_id"] is None


def test_reads_leave_out_elements_of_denied_documents(world):
    key = build([
        node("n1", source_document_ids=["d1", "d2"]), node("n2", source_document_ids=["d2"]), node("n3"),
        edge("n1", "n2", source_document_ids=["d2"]), edge("n1", "n3", source_document_ids=["d1", "d2"]),
    ])["id"]
    record = store.publish_version(SCOPE, 1, excluded_document_ids=["d9"])
    assert record["document_ids"] == ["d1", "d2"]
    assert "document_ids" not in store.get_workspace_graph_state(SCOPE)

    assert store.get_denied_document_ids(key, ["d1", "d2", "d9", "other"]) == ["d9"]
    denied = store.get_denied_document_ids(key, ["d1"])
    assert denied == ["d2", "d9"]
    nodes = store.query_nodes(key, denied_document_ids=denied)
    assert ([item["id"] for item in nodes["items"]], nodes["total"]) == (["n1", "n3"], 2)
    edges = store.query_edges(key, denied_document_ids=denied)
    assert ([item["id"] for item in edges["items"]], edges["total"]) == (["n1-n3"], 1)
    assert store.count_elements(key, "node", denied_document_ids=denied) == 2
    assert store.get_node(key, "n2", denied_document_ids=denied) is None and store.get_node(key, "n2")
    around = store.get_neighborhood(key, "n1", depth=3, denied_document_ids=denied)
    assert [item["id"] for item in around["nodes"]] == ["n1", "n3"] and around["truncated"] is False
    assert store.get_neighborhood(key, "n2", denied_document_ids=denied)["center_node_id"] is None

    # An element added to the published version brings its document into the list.
    store.write_graph_elements(key, [node("n4", source_document_ids=["d4"])])
    assert store.get_denied_document_ids(key, ["d1"]) == ["d2", "d4", "d9"]
    world.versions.items[(SCOPE, key)].pop("document_ids")
    with pytest.raises(store.KnowledgeGraphVersionError):
        store.get_denied_document_ids(key, ["d1"])


def test_elements_are_checked_before_any_write(world, monkeypatch):
    key = store.create_version(SCOPE)["id"]
    bad_items = [
        {"id": "x", "item_type": "other"}, node("a/b"), node(""),
        {key_: value for key_, value in node("x").items() if key_ != "source_document_ids"},
        {key_: value for key_, value in edge("a", "b").items() if key_ != "source_document_ids"},
        node("x", source_document_ids=[]), node("x", name=" "), node("x", node_kind="thing"),
        edge("a", "b", source_node_name=None), edge("a", "b", target_node_name=""),
        edge("a", "b", relationship_type=None),
    ]
    for bad in bad_items:
        with pytest.raises(ValueError):
            store.write_graph_elements(key, [node("good"), bad])
    monkeypatch.setattr(store, "MAX_ITEM_BYTES", 1000)
    with pytest.raises(store.KnowledgeGraphItemTooLargeError):
        store.write_graph_elements(key, [node("good"), node("big", description="x" * 1000)])
    assert not world.elements.items

    assert store.write_graph_elements(key, [node(f"n{i}") for i in range(250)]) == 250
    assert len(world.elements.items) == 250
    for batch in world.elements.batch_calls:
        assert len(batch) <= 100
        assert sum(len(json.dumps(op["resourceBody"], separators=(",", ":"))) for op in batch) <= 1000
    with pytest.raises(ValueError):
        store.write_graph_elements("no-version", [])


def test_ontology_revision_goes_up_only_when_types_change(world):
    types = {
        "entity_types": [{"name": "person", "description": "A human"}],
        "relationship_types": [{"name": "knows"}],
    }
    saved = store.save_ontology(SCOPE, types)
    assert (saved["revision"], saved["origin"], saved["id"]) == (1, "proposed", f"{SCOPE}:ontology")
    assert saved["relationship_types"] == [{"name": "knows", "description": ""}]
    assert store.save_ontology(SCOPE, {**types, "origin": "edited"})["revision"] == 1
    changed = store.save_ontology(SCOPE, {**types, "entity_types": [{"name": "company"}], "origin": "edited"})
    assert changed["revision"] == 2 and store.get_ontology(SCOPE) == changed
    assert store.get_workspace_graph_state(SCOPE)["ontology_revision"] == 2
    for bad in ({**types, "origin": "guessed"}, {"entity_types": []}, {**types, "entity_types": [{}]}):
        with pytest.raises(ValueError):
            store.save_ontology(SCOPE, bad)


def test_index_entries_are_scoped_to_one_version(world, monkeypatch):
    key = build()["id"]
    assert store.index_graph_entities(key, [{"node_id": "n1", "name": "Ada", "embedding": [0.1]}]) == 1
    (document,) = world.index.documents.values()
    assert re.fullmatch(r"[A-Za-z0-9_\-=]+", document["id"])
    assert (document["scope_key"], document["graph_version"], document["node_id"]) == (SCOPE, 1, "n1")

    rows = store.search_graph_entities(key, search_text="ada", top=5)
    assert rows == [{"node_id": "n1", "name": "Ada", "entity_type": "person", "description": "", "score": 2.0}]
    assert world.index.last_search["filter"] == f"scope_key eq '{SCOPE}' and graph_version eq 1"

    calls = {}
    monkeypatch.setattr(store, "read_embedding_settings", dict)
    monkeypatch.setattr(store, "active_embedding_profile", lambda settings: "profile")
    monkeypatch.setattr(store, "assert_embedding_vector_current", lambda vector, settings: calls.update(vector=vector))
    monkeypatch.setattr(store, "embedding_search_filter", lambda *_: "embedding_profile_id eq 'p'")
    monkeypatch.setattr(store, "search_with_embedding_profile", lambda client, profile, **kw: calls.update(kw) or [])
    assert store.search_graph_entities(key, vector=[0.1]) == []
    assert calls["filter"].endswith("graph_version eq 1 and embedding_profile_id eq 'p'")
    assert calls["vector"] == [0.1] and calls["vector_queries"][0].fields == "embedding"

    store.CLIENTS.pop(store.GRAPH_SEARCH_CLIENT)
    with pytest.raises(store.KnowledgeGraphStoreError):
        store.index_graph_entities(key, [{"node_id": "n1"}])
    store.delete_graph_index_entries(key)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
