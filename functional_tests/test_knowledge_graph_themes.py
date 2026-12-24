#!/usr/bin/env python3
# test_knowledge_graph_themes.py
"""
Functional test for the themes of a knowledge graph.
Version: 1.0.457
Implemented in: 1.0.454

This test ensures that a version build groups related entities into themes from what documents
say and from nothing else, that themes and their ids stay the same when the graph around them
does, and that every reader gets a theme's members, counts, title and summary only from what they
can read: a conversation never shapes a theme, a document that is deleted after publishing leaves
it at once, and a summary is withheld from anyone who cannot read all it was written from.

The detection, jobs, build, store, read modules and the routes are the real ones. Cosmos DB,
AI Search, Blob storage and the model are stand-ins.
"""

import json
import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_store as store
import functions_knowledge_graph_themes as themes
import functions_knowledge_graph_viewer as viewer
import route_backend_knowledge_graph as routes
from test_support.knowledge_graph_world import GROUP, SCOPE, World

INSIDER, OUTSIDER = "insider", "outsider"
BASE = f"/api/knowledge-graph/group/{GROUP}"
CHAIRS = (
    "Ada | Person | Engineer\nContoso | Company | Maker of chairs\nOslo | Company | Supplier of wood\n"
    "Ada > works_for > Contoso\nContoso > owns > Oslo\nAda > works_for > Oslo"
)
PLANES = (
    "Bo | Person | Pilot\nFabrikam | Company | Airline\nLima | Company | Maker of engines\n"
    "Bo > works_for > Fabrikam\nFabrikam > owns > Lima\nBo > works_for > Lima"
)
HIDDEN_WORDS = ("Secret", "Aurora", "conversation:deal", "Merger")


# --- Detection, with no storage ---------------------------------------------------------


def entity(name, sources=("d1",), degree=1, **fields):
    return {
        "id": f"entity-{name}", "node_kind": "entity", "name": name, "degree": degree,
        "source_document_ids": list(sources),
        "source_refs": [{"document_id": source, "chunk_id": f"{source}-{name}"} for source in sources],
        **fields,
    }


def tie(first, second, weight=5, sources=("d1",), **fields):
    return {
        "source_node_id": f"entity-{first}", "target_node_id": f"entity-{second}", "weight": weight,
        "source_entity_type": "Thing", "target_entity_type": "Thing", "source_document_ids": list(sources), **fields,
    }


def ring(names, **fields):
    return [tie(first, second, **fields) for index, first in enumerate(names) for second in names[index + 1:]]


def grouped(nodes):
    """The members of each theme, by name."""
    groups = {}
    for node in nodes:
        for cluster_id in node["cluster_ids"][:1]:
            groups.setdefault(cluster_id, set()).add(node["name"])
    return sorted(map(sorted, groups.values()))


def test_entities_that_documents_tie_together_form_a_theme():
    nodes = [entity(name) for name in "abcxyz"]
    edges = [*ring("abc"), *ring("xyz"), tie("c", "x", weight=1)]
    clusters = themes.detect_themes(nodes, edges)

    assert grouped(nodes) == [["a", "b", "c"], ["x", "y", "z"]]
    assert [(cluster["level"], cluster["node_count"], cluster["parent_cluster_id"]) for cluster in clusters] == [
        (0, 3, None), (0, 3, None),
    ]
    assert all(cluster["summary"] is None and cluster["title"] is None for cluster in clusters)
    again = [entity(name) for name in "zyxcba"]
    assert themes.detect_themes(again, list(reversed(edges))) == clusters, "The order of the input changes nothing."


def test_the_most_connected_members_are_listed_first():
    nodes = [entity("a", degree=1), entity("b", degree=9), entity("c", degree=4)]
    (cluster,) = themes.detect_themes(nodes, ring("abc"))
    assert cluster["top_node_ids"] == ["entity-b", "entity-c", "entity-a"]


def test_fewer_than_three_entities_are_no_theme():
    nodes = [entity("a"), entity("b"), entity("alone")]
    assert themes.detect_themes(nodes, [tie("a", "b")]) == []
    assert [node["cluster_ids"] for node in nodes] == [[], [], []]


def test_a_small_group_is_not_lost_when_it_would_fall_into_pairs():
    """Three entities tied to each other and a fourth to one of them: two pairs are no better a split."""
    nodes = [entity(name) for name in "abcd"]
    themes.detect_themes(nodes, [*ring("abc"), tie("a", "d")])
    assert grouped(nodes) == [["a", "b", "c", "d"]]
    chain = [entity(name) for name in "abcdef"]
    themes.detect_themes(chain, [tie(first, second) for first, second in zip("abcde", "bcdef")])
    assert all(node["cluster_ids"] for node in chain)


def test_entities_named_in_one_passage_are_tied_without_a_stated_relationship():
    nodes = [entity(name) for name in "abc"]
    for node in nodes:
        node["source_refs"] = [{"document_id": "d1", "chunk_id": "d1_1"}]
    assert len(themes.detect_themes(nodes, [])) == 1
    crowded = [entity(str(number)) for number in range(themes.CO_MENTION_PASSAGE_ENTITIES + 1)]
    for node in crowded:
        node["source_refs"] = [{"document_id": "d1", "chunk_id": "d1_1"}]
    assert themes.detect_themes(crowded, []) == [], "A passage that names very many says little about any two."


@pytest.mark.parametrize("source", ["conversation:c1", "memory:m1", "generated_file:f1"])
def test_only_documents_shape_a_theme(source):
    """What a conversation, memory or generated file says joins nothing and separates nothing."""
    nodes = [entity(name) for name in "abcxyz"] + [entity("hidden", sources=(source,))]
    documents = [*ring("abc"), *ring("xyz")]
    expected = themes.detect_themes([entity(name) for name in "abcxyz"], documents)
    said_elsewhere = [
        *ring("abcxyz", weight=10, sources=(source,)),
        *(tie("hidden", name, weight=10, sources=(source,)) for name in "abcxyz"),
        # A link that names a document too still needs the other source to be seen.
        tie("c", "x", weight=10, sources=(source, "d1"), required_source_ids=[source, "d1"]),
    ]
    for node in nodes[:6]:
        node["source_document_ids"].append(source)
        node["source_refs"].append({"document_id": source, "chunk_id": "m1"})

    assert themes.detect_themes(nodes, [*documents, *said_elsewhere]) == expected
    assert grouped(nodes) == [["a", "b", "c"], ["x", "y", "z"]]
    assert nodes[-1]["cluster_ids"] == [], "An entity no document names is in no theme."


def test_cells_of_a_spreadsheet_and_schemas_form_no_theme_of_their_own():
    cells = [entity(name) for name in "abc"]
    for node in cells:
        node["source_refs"] = [{"document_id": "d1", "chunk_id": "d1_1", "locator": {"kind": "tabular"}}]
    assert themes.detect_themes(cells, ring("abc")) == []
    schema = [entity(name, attributes={"structural": True}) for name in "abc"]
    assert themes.detect_themes(schema, ring("abc")) == []
    # Beside entities a text names, they join the theme.
    mixed = [*cells, *(entity(name) for name in "xyz")]
    (cluster,) = themes.detect_themes(mixed, ring("abcxyz"))
    assert cluster["node_count"] == 6


def test_what_an_emails_structure_cites_ties_nothing_and_hides_no_tie():
    """The addresses, thread and attachments of an email all cite the passage with its header."""
    passage = [{"document_id": "d1", "chunk_id": "header"}]
    people = [entity(name, source_refs=passage) for name in ("ada", "bo", "cy")]
    structure = [
        entity(f"mailbox-{number}", degree=50, source_refs=passage, attributes={"structural": True})
        for number in range(20)
    ]
    nodes = [*people, *structure]
    (cluster,) = themes.detect_themes(nodes, [])
    assert grouped(nodes) == [["ada", "bo", "cy"]], "Only what the text names is tied by it."

    ties = [tie("ada", f"mailbox-{number}") for number in range(20)]
    (cluster,) = themes.detect_themes(nodes, ties)
    assert cluster["node_count"] == 23
    assert set(cluster["top_node_ids"][:3]) == {node["id"] for node in people}, "Addresses are listed after people."

    # Without the text's entities, however many addresses are tied, there is no theme.
    assert themes.detect_themes(structure, [tie("mailbox-0", f"mailbox-{number}") for number in range(1, 20)]) == []


def test_a_theme_keeps_its_id_while_the_graph_elsewhere_changes():
    nodes = [entity(name) for name in "abcxyz"]
    edges = [*ring("abc"), *ring("xyz")]
    before = {cluster["id"]: cluster["node_count"] for cluster in themes.detect_themes(nodes, edges)}
    previous = {node["id"]: node["cluster_ids"] for node in nodes}

    grown = [entity(name) for name in "abcxyzpqrw"]
    after = themes.detect_themes(grown, [*edges, *ring("pqr"), *(tie("w", name) for name in "xyz")], previous)

    kept = {cluster["id"]: cluster["node_count"] for cluster in after if cluster["id"] in before}
    assert sorted(kept.values()) == [3, 4], "Both earlier themes are there, one with a new member."
    assert len(after) == 3 and len({cluster["id"] for cluster in after}) == 3


def test_a_large_theme_is_split_once_into_sub_themes():
    """Beside a much larger group, two halves with some ties are one theme with two parts."""
    halves = [[f"{half}{number:02}" for number in range(25)] for half in "pq"]
    crowd = [f"z{number:03}" for number in range(110)]
    nodes = [entity(name) for name in (*halves[0], *halves[1], *crowd)]
    clusters = themes.detect_themes(nodes, [
        *ring(halves[0]), *ring(halves[1]), *ring(crowd, weight=10),
        *(tie(first, second, weight=4) for first, second in zip(*halves)),
    ])
    whole = next(cluster for cluster in clusters if cluster["level"] == 0 and cluster["node_count"] == 50)
    parts = [cluster for cluster in clusters if cluster["level"] == 1]
    assert whole["sub_theme_count"] == len(parts) == 2
    assert {cluster["parent_cluster_id"] for cluster in parts} == {whole["id"]}
    assert all(node["cluster_ids"][0] == whole["id"] and len(node["cluster_ids"]) == 2 for node in nodes[:50])
    crowded = next(cluster for cluster in clusters if cluster["node_count"] == 110)
    assert crowded["sub_theme_count"] == 0, "A theme with one part is not split."


# --- Through the build, the store and the routes ----------------------------------------


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.caller = INSIDER
    world.join_group(INSIDER, OUTSIDER)
    monkeypatch.setattr(reads, "read_readable_graph_documents", lambda scope_type, scope_id: {
        key: {"id": key, "file_name": "f.pdf", "title": item["title"]}
        for key, item in world.documents[scope_type].items.items()
    })
    monkeypatch.setattr(reads, "require_knowledge_graph_scope_access", lambda user_id, *scope: "User")
    monkeypatch.setattr(reads, "is_knowledge_graph_enabled_for_scope", lambda *args: True)
    for name in ("login_required", "user_required"):
        monkeypatch.setattr(routes, name, lambda function: function)
    monkeypatch.setattr(routes, "swagger_route", lambda **kwargs: lambda function: function)
    monkeypatch.setattr(routes, "get_current_user_id", lambda: world.caller)
    app = Flask(__name__)
    routes.register_route_backend_knowledge_graph(app)
    world.client = app.test_client()
    return world


@pytest.fixture
def two_themes(world):
    world.upload("d1", CHAIRS)
    world.upload("d2", PLANES)
    world.run()
    return world


def get(world, path, caller=OUTSIDER, status=200):
    world.caller = caller
    response = world.client.get(f"{BASE}/{path}")
    assert response.status_code == status, response.get_json()
    return response.get_json()


def clusters_of(world):
    graph_key = store.get_published_graph_key(SCOPE)
    return {
        item["id"]: item for (key, _), item in world.elements.items.items()
        if key == graph_key and item["item_type"] == "cluster"
    }


def theme_of(world, name, caller=OUTSIDER):
    return next(
        theme for theme in get(world, "themes", caller)["items"]
        if name in [member["name"] for member in theme["top_entities"]]
    )


def test_a_build_stores_the_themes_with_the_version(two_themes):
    world = two_themes
    stored = clusters_of(world)
    assert sorted(cluster["node_count"] for cluster in stored.values()) == [3, 3]
    nodes, _edges = world.graph()
    assert nodes["Ada"]["cluster_ids"] == nodes["Contoso"]["cluster_ids"] != nodes["Bo"]["cluster_ids"]
    assert nodes["Title d1"]["cluster_ids"] == [], "Only entities are in a theme."
    version = store.list_versions(SCOPE)[0]
    assert version["theme_count"] == 2
    snapshot = json.loads(world.blob.blobs[version["snapshot_path"]])
    assert {cluster["id"] for cluster in snapshot["clusters"]} == set(stored)
    assert world.model.count("knowledge_graph_extraction") == 2, "Grouping calls no model."
    assert set(dict(world.model.calls)) <= {
        "knowledge_graph_ontology", "knowledge_graph_extraction", "knowledge_graph_merges",
    }


def test_themes_are_listed_with_their_members(two_themes):
    page = get(two_themes, "themes")
    assert page["total"] == 2 and page["page"] == 1
    chairs = theme_of(two_themes, "Contoso")
    assert chairs["entity_count"] == 3 and chairs["sub_theme_count"] == 0 and chairs["level"] == 0
    assert chairs["summary"] is None and chairs["parent_id"] is None
    assert sorted(chairs["title"].split(", ")) == ["Ada", "Contoso", "Oslo"]
    assert set(chairs) == {
        "id", "level", "parent_id", "title", "entity_count", "sub_theme_count", "document_count", "summary",
        "summary_generated_at", "top_entities",
    }
    assert set(chairs["top_entities"][0]) == {"id", "name", "entity_type"}

    detail = get(two_themes, f"themes/{chairs['id']}")
    assert detail["theme"] == chairs and detail["sub_themes"] == []
    assert {node["name"] for node in detail["nodes"]["items"]} == {"Ada", "Contoso", "Oslo"}
    members = get(two_themes, f"nodes?cluster_id={chairs['id']}")
    assert members["total"] == 3 and {node["name"] for node in members["items"]} == {"Ada", "Contoso", "Oslo"}
    assert get(two_themes, "themes?level=1")["total"] == 0


def test_a_theme_is_read_with_its_sub_themes(two_themes):
    """Counted from what is stored, and counted for a reader who has lost one of the documents."""
    world = two_themes
    graph_key = store.get_published_graph_key(SCOPE)
    nodes, _edges = world.graph()
    chairs, planes = (nodes[name]["cluster_ids"][0] for name in ("Contoso", "Fabrikam"))
    store.write_graph_elements(graph_key, [
        {"id": "cluster-top", "item_type": "cluster", "level": 0, "node_count": 6, "sub_theme_count": 2,
         "top_node_ids": [nodes["Contoso"]["id"], nodes["Fabrikam"]["id"]]},
        *({**cluster, "level": 1, "parent_cluster_id": "cluster-top"} for cluster in clusters_of(world).values()),
        *({**node, "cluster_ids": ["cluster-top", *node["cluster_ids"]]} for node in nodes.values() if node["cluster_ids"]),
    ])
    whole = get(world, "themes/cluster-top")
    assert whole["theme"]["entity_count"] == 6 and whole["theme"]["sub_theme_count"] == 2
    assert {theme["id"] for theme in whole["sub_themes"]} == {chairs, planes}
    assert get(world, "themes?level=1&parent=cluster-top")["total"] == 2
    assert get(world, f"themes/{chairs}")["theme"]["parent_id"] == "cluster-top"

    del world.documents["group"].items["d2"]
    left = get(world, "themes/cluster-top")
    assert left["theme"]["entity_count"] == 3 and left["theme"]["sub_theme_count"] == 1
    assert [theme["id"] for theme in left["sub_themes"]] == [chairs]
    assert get(world, "themes?level=1&parent=cluster-top")["total"] == 1


def test_bad_arguments_and_unknown_themes(two_themes):
    assert get(two_themes, "themes?level=2", status=400)["error"]
    assert get(two_themes, "themes/cluster-none", status=404)["error"]
    node_id = get(two_themes, "nodes")["items"][0]["id"]
    assert get(two_themes, f"themes/{node_id}", status=404)["error"], "A node is not a theme."


def test_a_workspace_with_nothing_published_has_no_themes(world):
    assert get(world, "themes") == {"items": [], "page": 1, "page_size": 50, "total": 0}


def test_a_rebuild_keeps_the_themes_that_did_not_change(two_themes):
    world = two_themes
    before = {theme["id"]: theme for theme in get(world, "themes")["items"]}
    world.upload("d3", "Cy | Person | Baker\nNorthwind | Company | Bakery\nRye | Company | Mill\n"
                       "Cy > works_for > Northwind\nNorthwind > owns > Rye\nCy > works_for > Rye")
    world.run()
    after = {theme["id"]: theme for theme in get(world, "themes")["items"]}
    assert len(after) == 3 and set(before) < set(after)
    assert all(after[theme_id] == theme for theme_id, theme in before.items())


def test_a_conversation_changes_no_theme_for_anyone(two_themes):
    """It ties the two themes together and adds an entity; neither shows in a theme, in or outside it."""
    world = two_themes
    before = get(world, "themes")
    world.converse_in_group(
        "deal", "Merger talks",
        "Ada | Person | Secret negotiator\nBo | Person | Secret pilot\nAurora | Company | Secret buyer\n"
        "Contoso | Company | Secret target\nFabrikam | Company | Secret target\n"
        "Aurora > owns > Contoso\nAurora > owns > Fabrikam\nAda > works_for > Fabrikam\nBo > works_for > Contoso\n"
        "Ada > works_for > Aurora\nBo > works_for > Aurora",
        visibility_mode="invited_members", title="Merger talks", cited=["d1", "d2"], created_by_user_id=INSIDER,
    )
    world.invite("deal", INSIDER)
    world.scan()
    nodes, _edges = world.graph()
    assert "Aurora" in nodes and nodes["Aurora"]["cluster_ids"] == []
    assert store.list_versions(SCOPE)[0]["version"] == 2

    for caller in (OUTSIDER, INSIDER):
        assert get(world, "themes", caller) == before
    told = repr([
        get(world, "themes"),
        *(get(world, f"themes/{theme['id']}") for theme in before["items"]),
        *(get(world, f"nodes?cluster_id={theme['id']}") for theme in before["items"]),
    ])
    assert [word for word in HIDDEN_WORDS if word in told] == []
    assert "Secret" not in repr(list(clusters_of(world).values())), "Nothing of it is stored on a theme."
    inside = get(world, f"themes/{theme_of(world, 'Contoso', INSIDER)['id']}", INSIDER)
    contoso = next(node for node in inside["nodes"]["items"] if node["name"] == "Contoso")
    assert "Secret target" in contoso["description"], "A member's own text is still the reader's."


def test_a_document_deleted_after_publishing_takes_its_theme_away_at_once(two_themes):
    world = two_themes
    planes = theme_of(world, "Fabrikam")
    del world.documents["group"].items["d2"]

    page = get(world, "themes")
    assert page["total"] == 1 and [theme["id"] for theme in page["items"]] == [theme_of(world, "Contoso")["id"]]
    assert get(world, f"themes/{planes['id']}", status=404)["error"]
    assert get(world, f"nodes?cluster_id={planes['id']}")["total"] == 0
    assert "Fabrikam" not in repr(page) and "Bo" not in repr(page)


def test_counts_and_titles_are_those_of_the_members_the_reader_has(world):
    """One theme from two documents. Without one of them its count, title and members shrink."""
    world.upload("d1", CHAIRS)
    world.upload("d2", "Dee | Person | Buyer\nEli | Person | Seller\nContoso | Company | Maker of chairs\n"
                       "Ada | Person | Engineer\nDee > works_for > Contoso\nEli > works_for > Contoso\n"
                       "Dee > works_for > Ada\nEli > works_for > Ada")
    world.run()
    (whole,) = get(world, "themes")["items"]
    assert whole["entity_count"] == 5
    (stored,) = clusters_of(world).values()
    hidden_ids = {node["id"] for name, node in world.graph()[0].items() if name in ("Dee", "Eli")}
    assert hidden_ids & set(stored["top_node_ids"]), "The stored list names members this reader will lose."

    del world.documents["group"].items["d2"]
    (partial,) = get(world, "themes")["items"]
    assert partial["id"] == whole["id"] and partial["entity_count"] == 3
    assert sorted(partial["title"].split(", ")) == ["Ada", "Contoso", "Oslo"]
    assert {member["name"] for member in partial["top_entities"]} == {"Ada", "Contoso", "Oslo"}
    detail = get(world, f"themes/{whole['id']}")
    assert detail["nodes"]["total"] == 3 and not hidden_ids & {node["id"] for node in detail["nodes"]["items"]}
    assert "Dee" not in repr(detail) and "Eli" not in repr(detail)


def write_summary(world, theme_id, **fields):
    graph_key = store.get_published_graph_key(SCOPE)
    world.elements.items[(graph_key, theme_id)].update({
        "title": "Furniture supply", "summary": "Contoso makes chairs from Oslo's wood.",
        "summary_generated_at": "2026-12-23T10:00:00+00:00", **fields,
    })


def test_a_summary_is_shown_only_to_someone_who_can_read_all_it_was_written_from(two_themes):
    world = two_themes
    chairs = theme_of(world, "Contoso")
    write_summary(world, chairs["id"], summary_source_ids=["d1", "d2"])
    shown = get(world, f"themes/{chairs['id']}")["theme"]
    assert shown["title"] == "Furniture supply" and shown["summary"] == "Contoso makes chairs from Oslo's wood."
    assert shown["summary_generated_at"] == "2026-12-23T10:00:00+00:00"

    del world.documents["group"].items["d2"]
    withheld = get(world, f"themes/{chairs['id']}")["theme"]
    assert withheld["summary"] is None and withheld["summary_generated_at"] is None
    assert sorted(withheld["title"].split(", ")) == ["Ada", "Contoso", "Oslo"], "The written title goes with it."
    assert "Furniture" not in repr(get(world, "themes"))


def test_a_summary_that_does_not_say_what_it_was_written_from_is_never_shown(two_themes):
    chairs = theme_of(two_themes, "Contoso")
    write_summary(two_themes, chairs["id"])
    assert get(two_themes, f"themes/{chairs['id']}")["theme"]["summary"] is None
    write_summary(two_themes, chairs["id"], summary_source_ids=[])
    assert get(two_themes, f"themes/{chairs['id']}")["theme"]["summary"] is None


def test_a_theme_is_written_from_the_members_given_and_not_from_what_it_stores():
    cluster = {
        "id": "cluster-1", "level": 0, "parent_cluster_id": None, "node_count": 40,
        "top_node_ids": ["entity-hidden"], "title": "Hidden title", "summary": "Hidden summary",
        "summary_source_ids": ["d1", "conversation:deal"], "sub_theme_count": 7,
    }
    shown = viewer.compose_theme_for_viewer(
        cluster, entity_count=2, sub_theme_count=0, denied_source_ids=["conversation:deal"],
        top_members=[{"id": "entity-a", "name": "Ada", "entity_type": "Person", "description": "x"}],
    )
    assert shown == {
        "id": "cluster-1", "level": 0, "parent_id": None, "title": "Ada", "entity_count": 2, "sub_theme_count": 0,
        "document_count": None, "summary": None, "summary_generated_at": None,
        "top_entities": [{"id": "entity-a", "name": "Ada", "entity_type": "Person"}],
    }


def test_themes_are_searched_by_entity_and_by_a_summary_the_reader_may_have(two_themes):
    world = two_themes
    chairs, planes = (theme_of(world, name)["id"] for name in ("Contoso", "Fabrikam"))

    def search(text):
        page = get(world, f"themes?query={text}")
        assert page["total"] == len(page["items"])
        return [theme["id"] for theme in page["items"]]

    assert search("contoso") == [chairs] and search("nothing") == [] and set(search("o")) == {chairs, planes}
    assert get(world, "themes?query=o&page_size=1&page=2")["total"] == 2
    write_summary(world, chairs, summary_source_ids=["d1", "d2"])
    assert search("furniture") == [chairs] and search("wood.") == [chairs]
    del world.documents["group"].items["d2"]
    assert search("furniture") == [] and search("wood.") == [], "A hidden summary is not found by its words either."
    assert search("fabrikam") == [] and search("contoso") == [chairs]


def test_a_conversations_names_find_no_theme(two_themes):
    world = two_themes
    world.converse_in_group(
        "deal", "Merger talks", "Aurora | Company | Secret buyer\nContoso | Company | Secret target\nAurora > owns > Contoso",
        visibility_mode="invited_members", title="Merger talks", cited=["d1"], created_by_user_id=INSIDER,
    )
    world.invite("deal", INSIDER)
    world.scan()
    for caller in (OUTSIDER, INSIDER):
        assert get(world, "themes?query=aurora", caller)["total"] == 0
        assert get(world, "themes?query=secret", caller)["total"] == 0
    nodes, _edges = world.graph()
    assert get(world, f"nodes/{nodes['Aurora']['id']}", INSIDER)["theme"] is None


def test_files_are_counted_only_for_someone_who_can_read_them_all(two_themes):
    world = two_themes
    chairs = theme_of(world, "Contoso")
    assert chairs["document_count"] == 1
    world.upload("d3", "Broken file")
    world.model.failures["Broken file"] = 99
    world.run()
    assert store.list_versions(SCOPE)[0]["excluded_document_ids"] == ["d3"]
    assert theme_of(world, "Contoso")["document_count"] == 1, "A file the build left out hides nothing."
    del world.documents["group"].items["d2"]
    assert theme_of(world, "Contoso")["document_count"] is None


def test_a_nodes_theme_is_named_as_the_reader_may_see_it(two_themes):
    world = two_themes
    nodes, _edges = world.graph()
    chairs = theme_of(world, "Contoso")
    path = f"nodes/{nodes['Contoso']['id']}"
    assert get(world, path)["theme"] == {"id": chairs["id"], "title": chairs["title"]}
    assert get(world, f"nodes/{nodes['Title d1']['id']}")["theme"] is None
    write_summary(world, chairs["id"], summary_source_ids=["d1", "d2"])
    assert get(world, path)["theme"]["title"] == "Furniture supply"
    del world.documents["group"].items["d2"]
    assert get(world, path)["theme"] == {"id": chairs["id"], "title": chairs["title"]}


def test_addresses_and_subjects_name_a_theme_only_when_nothing_else_does():
    def titled(*members):
        return viewer.compose_theme_for_viewer(
            {"id": "cluster-1", "level": 0}, entity_count=3, sub_theme_count=0, top_members=members, denied_source_ids=[],
        )["title"]

    address = {"id": "m", "name": "ada@example.test", "attributes": {"structural": True}}
    assert titled(address, {"id": "a", "name": "Ada"}, {"id": "b", "name": "Bo"}) == "Ada, Bo, ada@example.test"
    assert titled(address) == "ada@example.test"


def test_the_store_refuses_a_theme_without_its_level_and_size(two_themes):
    graph_key = store.get_published_graph_key(SCOPE)
    for broken in ({"level": 0}, {"node_count": 3}, {"level": "0", "node_count": 3}, {"level": 0, "node_count": -1}):
        with pytest.raises(ValueError):
            store.write_graph_elements(graph_key, [{"id": "cluster-x", "item_type": "cluster", **broken}])
    assert store.get_cluster(graph_key, "cluster-x") is None
    assert store.get_cluster(None, "cluster-x") is None and store.list_clusters(None) == []
    assert store.count_cluster_members(None, []) == {} and store.list_node_clusters(None) == {}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
