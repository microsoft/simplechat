#!/usr/bin/env python3
# test_knowledge_graph_conversation_viewers.py
"""
Functional test for what each member sees of a group's conversations in its knowledge graph.
Version: 1.0.416
Implemented in: 1.0.416

This test ensures that a group's graph can hold conversations only some members may open without
telling the others anything about them: not by an element, a link, a name, a description, a count,
a type, a search match or an activity record. Every test compares a member who is in the
conversation with one who is not, or with one who was removed after the graph was published.

Who can open a conversation is decided by the application's own access check over stored records.
The jobs, build, store, read, search and query modules and the routes are the real ones. Cosmos DB,
AI Search, Blob storage and the model are stand-ins.
"""

import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_content as content
import functions_knowledge_graph_query as query
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_retrieval as retrieval
import functions_knowledge_graph_source_items as items
import functions_knowledge_graph_store as store
import route_backend_knowledge_graph as routes
from test_knowledge_graph_tabular_build import INVOICES, VENDORS, add_spreadsheets
from test_support.knowledge_graph_world import GROUP, SCOPE, World

INSIDER, OUTSIDER, OWNER = "insider", "outsider", "user-1"
BASE = f"/api/knowledge-graph/group/{GROUP}"
# Nobody outside the conversation may read any of these words anywhere.
HIDDEN_WORDS = ("Secret", "Aurora", "takeover", "Zephyr", "Merger", "talks", "conversation:deal", "deal_")


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.caller = INSIDER
    world.join_group(INSIDER, OUTSIDER)
    monkeypatch.setattr(reads, "read_readable_graph_documents", lambda scope_type, scope_id: {
        key: {"id": key, "file_name": "f.pdf", "title": item["title"]}
        for key, item in world.documents[scope_type].items.items()
    })
    monkeypatch.setattr(query, "read_readable_graph_documents", reads.read_readable_graph_documents)
    for module in (reads, items):
        monkeypatch.setattr(
            module, "require_knowledge_graph_scope_access",
            lambda user_id, *scope: "Owner" if user_id == OWNER else "User",
        )
        monkeypatch.setattr(module, "is_knowledge_graph_enabled_for_scope", lambda *args: True)
    monkeypatch.setattr(items, "get_knowledge_graph_sources_for_scope", world._included_sources)
    monkeypatch.setattr(items, "log_knowledge_graph_settings_change", lambda *args: world.activity.append(args))
    for name in ("login_required", "user_required"):
        monkeypatch.setattr(routes, name, lambda function: function)
    monkeypatch.setattr(routes, "swagger_route", lambda **kwargs: lambda function: function)
    monkeypatch.setattr(routes, "get_current_user_id", lambda: world.caller)
    app = Flask(__name__)
    routes.register_route_backend_knowledge_graph(app)
    world.client = app.test_client()
    return world


@pytest.fixture
def deal(world):
    """Contoso is in a document everyone has. A conversation between two people says more about it."""
    world.upload("d1", "Contoso | Company | Maker of chairs\nAda | Person | Engineer\nAda > works_for > Contoso")
    world.converse_in_group(
        "deal", "Merger talks",
        "Contoso | Company | Secret takeover target\nAda | Person | Secret negotiator\nAurora | Company | Secret buyer\n"
        "Aurora > owns > Contoso\nAda > works_for > Contoso\nAda > works_for > Aurora",
        visibility_mode="invited_members", title="Merger talks", cited=["d1"], created_by_user_id=INSIDER,
    )
    world.invite("deal", INSIDER)
    world.scan()
    return world


def get(world, path, caller, status=200):
    world.caller = caller
    response = world.client.get(f"{BASE}/{path}")
    assert response.status_code == status, response.get_json()
    return response.get_json()


def names(world, caller):
    return {item["name"] for item in get(world, "nodes?page_size=200", caller)["items"]}


def everything(world, caller):
    """Every answer of the read API to one caller, as text."""
    pages = [get(world, path, caller) for path in (
        "status", "schema", "nodes?page_size=200", "nodes?sort=degree", "edges?page_size=200", "sources",
    )]
    for node in pages[2]["items"]:
        pages.append(get(world, f"nodes/{node['id']}", caller))
        pages.append(get(world, f"nodes/{node['id']}/neighborhood?depth=2&limit=500", caller))
    return repr(pages)


def test_the_graph_holds_the_conversation_and_records_where_each_part_came_from(deal):
    nodes, edges = deal.graph()
    assert {"Aurora", "Merger talks", "Contoso"} <= set(nodes)
    assert nodes["Aurora"]["source_document_ids"] == ["conversation:deal"]
    assert nodes["Contoso"]["source_document_ids"] == ["d1", "conversation:deal"]
    assert nodes["Contoso"]["description"] == "Maker of chairs", "Stored apart from what everyone may read."
    assert edges[("Merger talks", "cited", "Title d1")]["required_source_ids"] == ["conversation:deal", "d1"]
    assert "Secret" not in repr(list(deal.index.documents.values())), "The search index holds no such text."


def test_someone_in_the_conversation_sees_what_it_adds(deal):
    assert names(deal, INSIDER) == {"Contoso", "Ada", "Aurora", "Title d1", "Merger talks"}
    contoso = next(item for item in get(deal, "nodes", INSIDER)["items"] if item["name"] == "Contoso")
    assert contoso["description"] == "Maker of chairs\nSecret takeover target"
    assert contoso["source_document_ids"] == ["d1", "conversation:deal"]
    detail = get(deal, f"nodes/{contoso['id']}", INSIDER)
    assert [source["name"] for source in detail["sources"]] == ["Merger talks"]
    # Its connections: Ada, Aurora, the document and the conversation.
    assert contoso["degree"] == len(get(deal, f"edges?node_id={contoso['id']}", INSIDER)["items"]) == 4


def test_a_member_outside_the_conversation_learns_nothing_of_it(deal):
    told = everything(deal, OUTSIDER)
    assert "Contoso" in told and "Maker of chairs" in told
    assert [word for word in HIDDEN_WORDS if word in told] == []
    assert names(deal, OUTSIDER) == {"Contoso", "Ada", "Title d1"}


@pytest.mark.parametrize("caller", [OUTSIDER, INSIDER])
def test_every_count_is_what_the_caller_can_reach(deal, caller):
    nodes, edges = (get(deal, f"{name}?page_size=200", caller) for name in ("nodes", "edges"))
    status = get(deal, "status", caller)
    assert (status["node_count"], status["edge_count"]) == (nodes["total"], edges["total"])
    assert (nodes["total"], edges["total"]) == (len(nodes["items"]), len(edges["items"]))
    assert status["size_bytes"] is None, "The size is that of the whole version."
    counts = {entry["source_type"]: entry["count"] for entry in status["sources"]}
    assert counts["conversation"] == (1 if caller == INSIDER else 0)
    shown = {node["id"] for node in nodes["items"]}
    for edge in edges["items"]:
        assert {edge["source_node_id"], edge["target_node_id"]} <= shown, "No link ends in something unseen."
    for node in nodes["items"]:
        touching = [edge for edge in edges["items"] if node["id"] in (edge["source_node_id"], edge["target_node_id"])]
        assert node["degree"] == len(touching), node["name"]
        around = get(deal, f"nodes/{node['id']}/neighborhood?depth=1&limit=500", caller)
        assert len(around["edges"]) >= len(touching) and around["truncated"] is False
    schema = get(deal, "schema", caller)
    assert {entry["name"]: entry["count"] for entry in schema["entity_types"]} == {
        "Person": 1, "Company": 2 if caller == INSIDER else 1,
    }


def test_the_same_graph_without_the_conversation_looks_the_same_to_an_outsider(deal, monkeypatch):
    """The strongest check: an outsider's answers equal those of a graph that never held it."""
    def answers():
        nodes = get(deal, "nodes?page_size=200", OUTSIDER)
        edges = get(deal, "edges?page_size=200", OUTSIDER)
        status = get(deal, "status", OUTSIDER)
        return nodes, edges, [status[name] for name in ("node_count", "edge_count", "size_bytes", "sources")]

    held = answers()
    del deal.records["collaboration_conversations"].items["deal"]
    deal.scan()
    assert "Aurora" not in deal.graph()[0]
    assert answers() == held


def test_an_entity_known_only_from_the_conversation_does_not_exist_for_others(deal):
    aurora = deal.graph()[0]["Aurora"]
    assert get(deal, f"nodes/{aurora['id']}", INSIDER)["node"]["description"] == "Secret buyer"
    for path in (f"nodes/{aurora['id']}", f"nodes/{aurora['id']}/neighborhood"):
        missing = get(deal, path, OUTSIDER, status=404)
        assert missing == get(deal, path.replace(aurora["id"], "entity-none"), OUTSIDER, status=404)
    assert get(deal, "nodes?query=aurora", OUTSIDER)["total"] == 0
    assert get(deal, "edges?query=aurora", OUTSIDER)["total"] == 0
    assert get(deal, f"edges?node_id={aurora['id']}", OUTSIDER)["total"] == 0


@pytest.mark.parametrize("change", ["state", "participant", "group"])
def test_someone_removed_after_the_version_was_published_loses_it_at_once(deal, change):
    record = deal.records["collaboration_conversations"].items["deal"]
    if change == "participant":  # Known from the conversation's own list of people, without a state record.
        deal.user_states.items.clear()
        record["participants"] = [{"user_id": INSIDER, "display_name": "In", "email": "", "status": "accepted"}]
    assert "Aurora" in names(deal, INSIDER)
    version = store.get_workspace_graph_state(SCOPE)["published_version"]
    if change == "state":
        deal.invite("deal", INSIDER, status="removed")
    elif change == "participant":
        record["participants"][0]["status"] = "removed"
    else:
        deal.group["users"] = [entry for entry in deal.group["users"] if entry["userId"] != INSIDER]
    assert store.get_workspace_graph_state(SCOPE)["published_version"] == version, "No new version was needed."
    told = everything(deal, INSIDER)
    assert [word for word in HIDDEN_WORDS if word in told] == []


def test_an_invitation_that_was_not_accepted_opens_nothing(deal):
    deal.invite("deal", OUTSIDER, status="pending")
    assert "Aurora" not in names(deal, OUTSIDER)
    deal.invite("deal", OUTSIDER)
    assert "Aurora" in names(deal, OUTSIDER)


def test_the_groups_owner_is_no_exception(deal):
    told = everything(deal, OWNER)
    assert [word for word in HIDDEN_WORDS if word in told] == []
    versions = get(deal, "versions", OWNER)["items"]
    assert [word for word in HIDDEN_WORDS if word in repr(versions)] == []
    status = get(deal, "status", OWNER)
    assert (versions[0]["node_count"], versions[0]["edge_count"]) == (status["node_count"], status["edge_count"])
    assert versions[0]["size_bytes"] is None
    world = deal
    world.caller = OWNER
    refused = world.client.patch(f"{BASE}/sources/conversation:deal", json={"included": False})
    unknown = world.client.patch(f"{BASE}/sources/conversation:none", json={"included": False})
    assert refused.status_code == unknown.status_code == 404 and refused.get_json() == unknown.get_json()


def test_a_conversation_that_failed_is_not_reported_to_others(world):
    world.upload("d1", "Contoso | Company | Maker")
    world.converse_in_group("deal", "Hello", "unreadable", visibility_mode="invited_members")
    world.invite("deal", INSIDER)
    world.model.failures["unreadable"] = 1000
    world.scan()
    assert get(world, "versions", OWNER)["items"][0]["excluded_document_ids"] == []
    world.invite("deal", OWNER)
    assert get(world, "versions", OWNER)["items"][0]["excluded_document_ids"] == ["conversation:deal"]


def test_activity_the_owner_can_read_does_not_describe_it(deal):
    deal.caller = INSIDER
    assert deal.client.patch(f"{BASE}/sources/conversation:deal", json={"included": False}).status_code == 200
    records = repr(deal.activity)
    assert "conversation" in records, "That a conversation was read is recorded, with its cost."
    assert [word for word in HIDDEN_WORDS if word in records] == []
    built = [entry[-1] for entry in deal.activity if entry[0] == "knowledge_graph_version_build"][-1]
    assert not {"node_count", "edge_count", "source_counts"} & set(built)


def test_a_file_made_in_the_conversation_follows_it(world):
    world.upload("d1", "Contoso | Company | Maker")
    world.converse_in_group("deal", "Write", "Here", visibility_mode="invited_members", title="Merger talks")
    world.invite("deal", INSIDER)
    world.file_bytes["path"] = b"Zephyr | Company | Secret plan"
    world.records["messages"].add(
        id="deal_generated_file_1", conversation_id="deal-hidden", role="file", filename="talks.md", timestamp="9",
        blob_container="personal-chat", blob_path="path", metadata={"is_generated_chat_artifact": True},
    )
    world.scan()
    assert {"Zephyr", "talks.md"} <= names(world, INSIDER)
    assert names(world, OUTSIDER) == {"Contoso", "Title d1"}


# --- Text that more than one source had a part in --------------------------------------------


def two_conversations(world, first, second, *, same=()):
    world.upload("d1", "Ada | Person | Engineer")
    world.converse_in_group("deal", "Hello", first, visibility_mode="invited_members", title="Merger talks")
    world.converse_in_group("other", "Hello", second, visibility_mode="invited_members", title="Lunch")
    world.invite("deal", INSIDER)
    world.invite("other", OUTSIDER)
    world.model.same.update(frozenset(pair) for pair in same)
    world.scan()


def test_two_conversations_that_name_one_thing_keep_their_words_apart(world):
    two_conversations(world, "Contoso | Company | Secret target", "Contoso | Company | Serves good soup")
    assert set(world.graph()[0]) == {"Ada", "Title d1", "Contoso", "Merger talks", "Lunch"}
    seen = {
        caller: next(item for item in get(world, "nodes", caller)["items"] if item["name"] == "Contoso")
        for caller in (INSIDER, OUTSIDER)
    }
    assert seen[INSIDER]["description"] == "Secret target" and seen[OUTSIDER]["description"] == "Serves good soup"
    assert [seen[caller]["degree"] for caller in (INSIDER, OUTSIDER)] == [1, 1]
    world.invite("deal", OUTSIDER)
    both = next(item for item in get(world, "nodes", OUTSIDER)["items"] if item["name"] == "Contoso")
    assert both["description"].splitlines() == ["Secret target", "Serves good soup"] and both["degree"] == 2


def test_a_name_from_one_conversation_is_not_shown_through_another(world):
    """The model says both names are one company. As one node it would show each reader the other's name."""
    two_conversations(
        world, "Zephyr | Company | Secret name", "Contoso | Company | Lunch place", same=[("Zephyr", "Contoso")],
    )
    assert names(world, OUTSIDER) == {"Ada", "Title d1", "Contoso", "Lunch"}
    assert names(world, INSIDER) == {"Ada", "Title d1", "Zephyr", "Merger talks"}
    told = everything(world, OUTSIDER)
    assert [word for word in HIDDEN_WORDS if word in told] == []


def test_another_name_joins_a_shared_entity_only_for_those_who_know_it(world):
    world.upload("d1", "Contoso | Company | Maker")
    world.converse_in_group("deal", "Hello", "Zephyr | Company | Secret name", visibility_mode="invited_members")
    world.invite("deal", INSIDER)
    world.model.same.add(frozenset(("Zephyr", "Contoso")))
    world.scan()
    for _round in range(2):  # The merge is remembered by the next version, and still not told.
        contoso = {
            caller: next(item for item in get(world, "nodes", caller)["items"] if item["name"] in ("Contoso", "Zephyr"))
            for caller in (INSIDER, OUTSIDER)
        }
        assert {node["name"] for node in contoso.values()} == {"Contoso"}
        assert contoso[INSIDER]["aliases"] == ["Zephyr"] and contoso[OUTSIDER]["aliases"] == []
        assert "Zephyr" not in everything(world, OUTSIDER)
        world.upload("d2", "Ada | Person | Engineer")
        world.run()


@pytest.fixture
def supplies(world, monkeypatch):
    """Two spreadsheets, a letter, and a conversation that names what the spreadsheets give as other names."""
    add_spreadsheets(world, monkeypatch)
    world.upload_table("vendors", VENDORS)
    # Without its last row, only the conversation uses the name that two vendors share.
    world.upload_table("invoices", INVOICES.replace("4,Cedar Services,7\n", ""))
    world.upload("letter", "Juniper Systems LLC | Company | Our supplier")
    world.converse_in_group(
        "deal", "Hello",
        "Cedar Services | Company | Secret supplier\nN7-VB | Company | Secret code name\n"
        "Cedar Ledger Supply LLC | Company | Secret target",
        visibility_mode="invited_members", title="Merger talks",
    )
    world.invite("deal", INSIDER)
    world.scan()
    return world


def test_spreadsheets_and_a_conversation_meet_without_telling_an_outsider(supplies):
    """An outsider's graph is, to the last attribute, the one of a workspace that never held the conversation."""
    def answers():
        pages = [get(supplies, f"{name}?page_size=200", OUTSIDER) for name in ("nodes", "edges")]
        return pages, [get(supplies, f"nodes/{node['id']}", OUTSIDER) for node in pages[0]["items"]]

    held, told = answers(), everything(supplies, OUTSIDER)
    assert "vendors.csv" in told and "row_count" in told, "What spreadsheets give is there."
    assert [word for word in HIDDEN_WORDS if word in told] == []
    unclear = supplies.graph()[0]["Cedar Services"]
    assert unclear["id"] not in told, "Not even as the id of a possible match."
    del supplies.records["collaboration_conversations"].items["deal"]
    supplies.scan()
    assert "Cedar Services" not in supplies.graph()[0]
    assert answers() == held


def test_someone_in_the_conversation_sees_it_join_the_spreadsheets(supplies):
    found = {item["name"]: item for item in get(supplies, "nodes?page_size=200", INSIDER)["items"]}
    juniper, cedar, unclear = (
        found[name] for name in ("Juniper Systems LLC", "Cedar Ledger Supply LLC", "Cedar Services")
    )
    assert "N7-VB" not in found and "N7-VB" in juniper["aliases"], "The identifier joins it to the vendor."
    assert juniper["description"].splitlines() == ["Our supplier", "Secret code name"]
    assert cedar["description"] == "Secret target"
    assert set(unclear["attributes"]["possible_same_as"]) == {juniper["id"], cedar["id"]}
    assert not {"merged_from", "merged_by_alias"} & set(juniper["attributes"])
    places = [ref["locator"]["file_name"] for ref in juniper["source_refs"] if ref.get("locator")]
    assert set(places) == {"vendors.csv", "invoices.csv"}


def test_a_conversation_does_not_have_the_model_asked_about_a_name_from_a_spreadsheet(world, monkeypatch):
    """The answer could join two names for everyone, so only a text everyone has brings the question."""
    add_spreadsheets(world, monkeypatch)
    world.upload_table("vendors", VENDORS)
    vendors = {"Juniper Systems LLC", "Cedar Ledger Supply LLC"}
    world.model.same.add(frozenset(vendors))
    world.converse_in_group("deal", "Hello", "Juniper Systems LLC | Company | Secret", visibility_mode="invited_members")
    world.invite("deal", INSIDER)
    world.scan()
    assert world.model.count("knowledge_graph_merges") == 0
    assert vendors <= names(world, OUTSIDER)
    juniper = next(item for item in get(world, "nodes", INSIDER)["items"] if item["name"] == "Juniper Systems LLC")
    assert juniper["description"] == "Secret", "The conversation did join it."


def test_the_weight_of_a_relationship_is_that_of_the_callers_sources():
    from functions_knowledge_graph_viewer import compose_for_viewer

    edge = {
        "item_type": "edge", "source_document_ids": ["d1", "conversation:a", "conversation:b"], "weight": 2,
        "description": "Known", "viewer_text": [
            {"source_id": "conversation:a", "description": "A", "weight": 9},
            {"source_id": "conversation:b", "description": "B", "weight": 4},
        ],
    }
    assert compose_for_viewer(edge, set().__contains__)["weight"] == 2
    assert compose_for_viewer(edge, {"conversation:b"}.__contains__)["weight"] == 4
    only = {**edge, "source_document_ids": ["conversation:a", "conversation:b"], "description": "", "weight": 4}
    shown = compose_for_viewer({**only, "weight": 9}, {"conversation:b"}.__contains__)
    assert (shown["weight"], shown["description"], "viewer_text" in shown) == (4, "B", False)


def test_the_types_of_the_graph_never_come_from_a_conversation(world):
    """Types are shown to every member, so without a document the general ones are used."""
    world.converse_in_group("deal", "Hello", "Ada | Person | Secret", visibility_mode="invited_members")
    world.invite("deal", INSIDER)
    world.scan()
    assert world.model.count("knowledge_graph_ontology") == 0
    assert "Organization" in {entry["name"] for entry in get(world, "schema", OUTSIDER)["entity_types"]}


def test_types_are_proposed_from_documents_only(deal):
    proposals = [text for name, text in deal.model.calls if name == "knowledge_graph_ontology"]
    assert len(proposals) == 1 and "Secret" not in proposals[0]


# --- Search and graph questions --------------------------------------------------------------


@pytest.fixture
def index(deal, monkeypatch):
    """The entity index answers with every entity whose name is in the text, hidden or not."""
    def search(client, profile=None, **arguments):
        return [
            entry for entry in deal.index.documents.values()
            if entry["name"].casefold() in arguments["search_text"].casefold()
        ][:arguments["top"]]

    monkeypatch.setattr(store, "read_embedding_settings", lambda: {})
    monkeypatch.setattr(store, "active_embedding_profile", lambda settings: None)
    monkeypatch.setattr(store, "assert_embedding_vector_current", lambda *args: None)
    monkeypatch.setattr(store, "embedding_search_filter", lambda *args: None)
    monkeypatch.setattr(store, "search_with_embedding_profile", search)
    return deal


def test_index_matches_are_filtered_before_they_are_returned(index):
    key = store.get_published_graph_key(SCOPE)
    found = store.search_graph_entities(key, search_text="Aurora and Contoso", vector=[0.1])
    assert {row["name"] for row in found} == {"Aurora", "Contoso"}
    denied = {"denied_document_ids": ["conversation:deal"]}
    found = store.search_graph_entities(key, search_text="Aurora and Contoso", vector=[0.1], **denied)
    assert [row["name"] for row in found] == ["Contoso"]
    assert store.search_graph_entities(key, search_text="Aurora and Contoso", vector=[0.1], top=1, **denied) == found


def test_a_document_search_uses_nothing_that_only_a_conversation_says(index):
    """Its result is kept and shared between members, so it is the same for each of them."""
    key = store.get_published_graph_key(SCOPE)
    references, contexts, entity_count = retrieval.collect_graph_references("Aurora Contoso Ada", [0.1], key)
    assert entity_count == 2 and {document_id for document_id, _chunk in references} == {"d1"}
    assert [word for word in HIDDEN_WORDS if word in repr((references, contexts))] == []
    assert {(item["source"], item["type"], item["target"]) for context in contexts.values()
            for item in context["relationships"]} == {("Ada", "works_for", "Contoso")}
    assert retrieval.collect_graph_references("Aurora", [0.1], key) == ([], {}, 0)


@pytest.fixture
def ask(index, monkeypatch):
    world = index

    def open_reader(user_id, **_scope):
        def read(scope_type, scope_id, references):
            return {
                reference: {"id": reference[1], "document_id": reference[0], "file_name": "f", "page_number": 1}
                for reference in references if reference[0] == "d1" and reference[1]
            }
        return [("group", GROUP)], read

    monkeypatch.setattr(query, "open_workspace_chunk_reader", open_reader)
    monkeypatch.setattr(query, "get_settings", lambda: world.settings)
    monkeypatch.setattr(query, "read_embedding_settings", lambda: {})
    monkeypatch.setattr(query, "active_embedding_profile", lambda settings: None)
    monkeypatch.setattr(query, "generate_embedding", lambda *args, **kwargs: ([0.1], {}))
    monkeypatch.setattr(query, "published_graph_key_for_scope", lambda *args: store.get_published_graph_key(SCOPE))
    for caller in (INSIDER, OUTSIDER, OWNER):
        world.converse(f"chat-{caller}", "A question", user_id=caller)

    def run(caller, operation, conversation_id=None, **arguments):
        return query.run_graph_query(
            caller, operation, arguments, [{}], private_conversation_id=conversation_id or f"chat-{caller}",
        )

    return run


QUESTIONS = (
    ("list_entities", {}), ("list_relationships", {}), ("find_entities", {"query": "Aurora"}),
    ("find_entities", {"query": "who is Aurora"}), ("neighborhood", {"entity": "Contoso", "depth": 3}),
    ("neighborhood", {"entity": "Contoso", "relationship_type": "owns"}),
    ("path", {"from_entity": "Ada", "to_entity": "Contoso"}), ("path", {"from_entity": "Ada", "to_entity": "Aurora"}),
)


@pytest.mark.parametrize("operation,arguments", QUESTIONS)
@pytest.mark.parametrize("caller", [OUTSIDER, OWNER])
def test_no_graph_question_tells_someone_outside(ask, caller, operation, arguments):
    answer = ask(caller, operation, **arguments)
    asked = repr(arguments)
    # The caller's own words come back in a finding that says nothing was found.
    for finding in answer["findings"]:
        finding.pop("value", None), finding.pop("from_entity", None), finding.pop("to_entity", None)
    assert [word for word in HIDDEN_WORDS if word in repr(answer)] == []
    if "Aurora" in asked:
        assert "entity_not_found" in {finding["type"] for finding in answer["findings"]}


def test_a_graph_question_uses_the_conversation_for_someone_in_it(ask):
    answer = ask(INSIDER, "list_entities")
    found = {item["name"]: item for item in answer["entities"]}
    assert "Aurora" in found and found["Aurora"]["sources"][0]["name"] == "Merger talks"
    assert found["Contoso"]["connection_count"] == 4
    related = ask(INSIDER, "list_relationships")["relationships"]
    assert ("Aurora", "owns", "Contoso") in {(item["source"], item["type"], item["target"]) for item in related}


def test_connection_counts_in_an_answer_are_the_callers(ask):
    counts = {item["name"]: item["connection_count"] for item in ask(OUTSIDER, "list_entities")["entities"]}
    assert counts == {"Contoso": 2, "Ada": 2}


def test_an_answer_in_a_shared_conversation_uses_no_conversation_even_for_someone_in_it(ask):
    answer = ask(INSIDER, "list_entities", conversation_id="deal")
    assert {item["name"] for item in answer["entities"]} == {"Contoso", "Ada"}
    assert [word for word in HIDDEN_WORDS if word in repr(answer)] == []


def test_a_check_that_fails_is_an_error_and_not_an_open_door(deal, monkeypatch):
    def broken(*args, **kwargs):
        raise ConnectionError("Private storage failure")

    monkeypatch.setattr(content, "assert_user_can_view_collaboration_conversation", broken)
    answer = get(deal, "nodes", INSIDER, status=500)
    assert "Private" not in repr(answer)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
