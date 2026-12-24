#!/usr/bin/env python3
# test_knowledge_graph_theme_summaries.py
"""
Functional test for the written summaries of a knowledge graph's themes.
Version: 1.0.455
Implemented in: 1.0.455

This test ensures that a theme's summary is written only when a question needs it, a few per
question and never twice for the same text, and that it is written from documents alone: nothing
a conversation or memory says is ever sent to the model for one, and an answer never gets a
summary written from a document it may not use.

The jobs, build, store, read and query modules are the real ones. Cosmos DB, AI Search, Blob
storage and the model are stand-ins. The scripted model returns the text it was given as the
summary, so a test sees exactly what each summary was written from.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_query as query
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_retrieval as retrieval
import functions_knowledge_graph_store as store
import functions_knowledge_graph_theme_summaries as summaries
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

INSIDER, OUTSIDER = "insider", "outsider"
CALL = "knowledge_graph_theme"


def subject(*names, words="public words"):
    first, second, third = names
    return (
        f"{first} | Person | {first} {words}\n{second} | Company | {second} {words}\n{third} | Company | {third} {words}\n"
        f"{first} > works_for > {second}\n{second} > owns > {third}\n{first} > works_for > {third}"
    )


CHAIRS, PLANES = subject("Ada", "Contoso", "Oslo"), subject("Bo", "Fabrikam", "Lima")


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.join_group(INSIDER, OUTSIDER)
    world.scope_type, world.scope_id, world.scope_arguments = "group", GROUP, {}

    def documents(scope_type, scope_id):
        return {
            key: {"id": key, "file_name": "f.pdf", "title": item["title"]}
            for key, item in world.documents[scope_type].items.items()
        }

    def open_reader(user_id, **scope):
        def read(scope_type, scope_id, references):
            allowed = set(documents(scope_type, scope_id)) & set(scope.get("document_ids") or documents(scope_type, scope_id))
            return {
                reference: {
                    "id": reference[1], "document_id": reference[0], "file_name": "f", "page_number": 1,
                    "scope": scope_type, "scope_id": scope_id,
                } for reference in references if reference[0] in allowed and reference[1]
            }
        return [(world.scope_type, world.scope_id)], read

    def search(client, profile=None, **arguments):
        return [
            entry for entry in world.index.documents.values()
            if entry["name"].casefold() in arguments["search_text"].casefold()
        ][:arguments["top"]]

    for module in (reads, query):
        monkeypatch.setattr(module, "read_readable_graph_documents", documents)
    monkeypatch.setattr(query, "open_workspace_chunk_reader", open_reader)
    monkeypatch.setattr(query, "get_settings", lambda: world.settings)
    monkeypatch.setattr(query, "read_embedding_settings", lambda: {})
    monkeypatch.setattr(query, "active_embedding_profile", lambda settings: None)
    monkeypatch.setattr(query, "generate_embedding", lambda *args, **kwargs: ([0.1], {}))
    monkeypatch.setattr(query, "published_graph_key_for_scope", lambda *args: published(world))
    monkeypatch.setattr(store, "read_embedding_settings", lambda: {})
    monkeypatch.setattr(store, "active_embedding_profile", lambda settings: None)
    monkeypatch.setattr(store, "assert_embedding_vector_current", lambda *args: None)
    monkeypatch.setattr(store, "embedding_search_filter", lambda *args: None)
    monkeypatch.setattr(store, "search_with_embedding_profile", search)
    monkeypatch.setattr(summaries, "log_token_usage", lambda **fields: world.tokens.append(fields))
    monkeypatch.setattr(summaries, "log_knowledge_graph_activity", lambda *fields: world.activity.append(fields))
    return world


def published(world):
    return store.get_published_graph_key(store.build_knowledge_graph_scope_key(world.scope_type, world.scope_id))


def ask(world, caller=OUTSIDER, *, scope=None, accepts_row=None, conversation_id=None, **arguments):
    return query.run_graph_query(
        caller, "themes", arguments, [scope or {}], accepts_row=accepts_row, private_conversation_id=conversation_id,
    )


def finding_types(answer):
    return {finding["type"] for finding in answer["findings"]}


def about(answer, name):
    return next(
        theme for theme in answer["themes"] if name in [member["name"] for member in theme["top_entities"]]
    )


def sent(world):
    """Everything that was sent to the model for a summary."""
    return "\n".join(content for name, content in world.model.calls if name == CALL)


@pytest.fixture
def two_themes(world):
    world.upload("d1", CHAIRS)
    world.upload("d2", PLANES)
    world.run()
    return world


# --- When a summary is written ----------------------------------------------------------


def test_a_question_writes_the_summaries_and_the_next_one_reuses_them(two_themes):
    world = two_themes
    assert world.model.count(CALL) == 0, "A build writes no summary."
    first = ask(world)
    assert [theme["summary_status"] for theme in first["themes"]] == ["written_now"] * 2
    assert world.model.count(CALL) == 2
    chairs = about(first, "Contoso")
    assert "Contoso public words" in chairs["summary"] and "Ada works_for Contoso" in chairs["summary"]
    assert "Fabrikam" not in chairs["summary"], "Each theme is written from its own entities."
    assert chairs["title"].startswith("About ") and chairs["entity_count"] == 3
    assert {document["document_id"] for document in chairs["documents"]} == {"d1"}
    assert {row["document_id"] for row in first["evidence"]} == {"d1", "d2"}, "Passages to cite come with it."

    second = ask(world, INSIDER)
    assert [theme["summary_status"] for theme in second["themes"]] == ["ready"] * 2
    assert world.model.count(CALL) == 2
    assert {theme["summary"] for theme in second["themes"]} == {theme["summary"] for theme in first["themes"]}


def test_only_six_are_written_for_one_question(world):
    for number in range(8):
        world.upload(f"d{number}", subject(f"P{number}", f"C{number}", f"D{number}"))
    world.run()
    answer = ask(world, limit=8)
    states = [theme["summary_status"] for theme in answer["themes"]]
    assert states.count("written_now") == world.model.count(CALL) == 6 and states.count("not_written") == 2
    limited = next(item for item in answer["findings"] if item["type"] == "theme_summaries_limited")
    assert limited["themes_without_summary"] == 2
    assert all(theme["summary"] is None and theme["title"] for theme in answer["themes"]
               if theme["summary_status"] == "not_written")
    ask(world, limit=8)
    assert world.model.count(CALL) == 8, "The next question writes the rest."


def test_a_rebuild_writes_only_what_changed(two_themes):
    world = two_themes
    ask(world)
    world.upload("d2", subject("Bo", "Fabrikam", "Lima", words="other words"))
    world.run()
    assert world.model.count(CALL) == 2
    build = [item for item in world.activity if item[0] == "knowledge_graph_version_build"][-1]
    assert build[5]["carried_summary_count"] == 1
    answer = ask(world)
    assert about(answer, "Contoso")["summary_status"] == "ready"
    assert about(answer, "Fabrikam")["summary_status"] == "written_now"
    assert "other words" in about(answer, "Fabrikam")["summary"]
    assert world.model.count(CALL) == 3


def test_another_model_has_the_summaries_written_again(two_themes):
    world = two_themes
    ask(world)
    world.settings["knowledge_graph_extraction_model"] = "gpt-other"
    world.upload("d3", subject("Cy", "Northwind", "Rye"))
    world.run()
    ask(world)
    assert world.model.count(CALL) == 5


def test_the_switch_stops_new_summaries_and_keeps_the_themes(two_themes):
    world = two_themes
    world.settings["knowledge_graph_theme_summaries"] = False
    answer = ask(world)
    assert world.model.count(CALL) == 0 and len(answer["themes"]) == 2
    assert {theme["summary_status"] for theme in answer["themes"]} == {"not_written"}
    assert not [item for item in world.activity if item[0] == "knowledge_graph_theme_summary"]


def test_a_failed_summary_is_a_finding_and_is_tried_again(two_themes):
    world = two_themes
    world.model.failures["Fabrikam public"] = 1
    answer = ask(world)
    assert about(answer, "Fabrikam")["summary_status"] == "unavailable"
    assert about(answer, "Fabrikam")["summary"] is None
    assert about(answer, "Contoso")["summary_status"] == "written_now"
    failed = next(item for item in answer["findings"] if item["type"] == "theme_summary_unavailable")
    assert failed["codes"] == ["call_failed"] and failed["themes_without_summary"] == 1
    assert about(ask(world), "Fabrikam")["summary_status"] == "written_now"


def test_a_summary_written_by_someone_else_meanwhile_is_kept(two_themes):
    world = two_themes
    key = published(world)
    cluster_id = store.list_clusters(key)[0]["id"]
    fields = {"title": "First", "summary": "First text", "summary_source_ids": ["d1"]}
    assert store.save_cluster_summary(key, cluster_id, **fields)["summary"] == "First text"
    size = store.list_versions(SCOPE)[0]["summary_bytes"]
    assert store.save_cluster_summary(key, cluster_id, **{**fields, "summary": "Second"})["summary"] == "First text"
    assert store.list_versions(SCOPE)[0]["summary_bytes"] == size > 0
    assert store.save_cluster_summary(key, "cluster-gone", **fields) is None


# --- What a summary may say, and who gets it --------------------------------------------


@pytest.mark.parametrize("writer", [INSIDER, OUTSIDER])
def test_a_group_conversation_never_reaches_a_summary(two_themes, writer):
    world = two_themes
    world.converse_in_group(
        "deal", "Merger talks",
        "Contoso | Company | Secret target\nAda | Person | Secret negotiator\nAurora | Company | Secret buyer\n"
        "Aurora > owns > Contoso\nAda > works_for > Contoso\nAda > works_for > Aurora",
        visibility_mode="invited_members", title="Merger talks", cited=["d1"], created_by_user_id=INSIDER,
    )
    world.invite("deal", INSIDER)
    world.converse("mine", "A question", user_id=INSIDER)
    world.scan()
    ask(world, writer, conversation_id="mine" if writer == INSIDER else None)
    assert world.model.count(CALL) == 2
    assert "Contoso public words" in sent(world)
    assert [word for word in ("Secret", "Aurora", "Merger", "deal") if word in sent(world)] == []
    answer = ask(world, OUTSIDER)
    assert [word for word in ("Secret", "Aurora", "Merger", "deal") if word in repr(answer)] == []
    assert {theme["summary_status"] for theme in answer["themes"]} == {"ready"}
    assert all(cluster["summary_source_ids"] in (["d1"], ["d2"]) for cluster in store.list_clusters(published(world)))


def test_a_personal_graphs_conversations_never_reach_a_summary(world):
    """Its text is merged, so an entity both name is left with its name and type."""
    world.scope_type, world.scope_id = "personal", USER
    world.upload("d1", CHAIRS, scope_type="personal")
    world.converse(
        "c1", "Contoso | Company | Private plans\nAda | Person | Private worry\nAda > works_for > Contoso",
    )
    world.run()
    world.scan(f"personal:{USER}")
    nodes, _edges = world.graph(f"personal:{USER}")
    assert "Private" in nodes["Contoso"]["description"]

    for conversation_id in (None, "c1"):
        answer = ask(world, USER, conversation_id=conversation_id)
        summary = about(answer, "Contoso")["summary"]
        assert "Entity: Contoso (Company)" in summary and "Oslo public words" in summary
        assert "Private" not in summary
    assert "Private" not in sent(world) and world.model.count(CALL) == 1


def test_a_document_that_goes_away_withholds_the_summary(world):
    """One theme from two documents: a summary written from both is not shown without one of them."""
    world.upload("d1", CHAIRS)
    world.upload("d2", subject("Ada", "Contoso", "Oslo", words="confidential words"))
    world.run()
    assert "confidential" in about(ask(world), "Contoso")["summary"]
    del world.documents["group"].items["d2"]
    answer = ask(world)
    theme = about(answer, "Contoso")
    assert theme["summary_status"] == "withheld" and theme["summary"] is None
    assert "confidential" not in repr(answer["themes"]) and not theme["title"].startswith("About")
    assert world.model.count(CALL) == 1, "It is written again in the next version, not over the old one."


def test_text_of_a_document_that_is_gone_is_not_sent_to_the_model(world):
    world.upload("d1", CHAIRS)
    world.upload("d2", "Ada | Person | confidential engineer\nEli | Person | confidential buyer\nEli > works_for > Ada")
    world.run()
    del world.documents["group"].items["d2"]
    theme = about(ask(world), "Contoso")
    assert theme["summary_status"] == "written_now" and "Contoso public words" in theme["summary"]
    assert "confidential" not in sent(world) and "Eli" not in sent(world)
    assert "Entity: Ada" not in sent(world), "Its description can come from the document that is gone."
    (cluster,) = store.list_clusters(published(world))
    assert cluster["summary_source_ids"] == ["d1"]


def test_a_question_about_chosen_documents_gets_no_summary(two_themes):
    world = two_themes
    ask(world)
    answer = ask(world, scope={"document_ids": ["d1"]})
    (theme,) = answer["themes"]
    assert theme["summary"] is None and theme["summary_status"] == "withheld" and theme["entity_count"] is None
    assert "theme_summary_needs_whole_workspace" in finding_types(answer)
    assert "Fabrikam" not in repr(answer) and "Bo" not in repr(answer["themes"])
    assert ask(world, scope={"tags_filter": ["x"]})["themes"][0]["summary"] is None


def test_an_agent_gets_a_summary_only_of_documents_it_was_given(two_themes):
    world = two_themes
    everything = ask(world, accepts_row=lambda row: True)
    assert {theme["summary_status"] for theme in everything["themes"]} == {"written_now"}
    only_first = ask(world, accepts_row=lambda row: row.get("document_id") == "d1")
    (theme,) = only_first["themes"]
    assert theme["summary_status"] == "ready" and "Contoso" in theme["summary"]


def test_an_agent_given_part_of_a_theme_has_nothing_written_from_the_rest(world):
    world.upload("d1", CHAIRS)
    world.upload("d2", subject("Ada", "Contoso", "Oslo", words="confidential words"))
    world.run()
    answer = ask(world, accepts_row=lambda row: row.get("document_id") == "d1")
    assert world.model.count(CALL) == 0
    (theme,) = answer["themes"]
    assert theme["summary"] is None and theme["summary_status"] == "withheld"


# --- Finding the themes -----------------------------------------------------------------


def test_a_subject_finds_its_theme(two_themes):
    answer = ask(two_themes, query="what does Contoso sell")
    assert len(answer["themes"]) == 1 and about(answer, "Contoso")["summary"]
    assert two_themes.model.count(CALL) == 1, "Only the theme that was asked about is written."
    nothing = ask(two_themes, query="weather")
    assert nothing["themes"] == [] and "no_matching_theme" in finding_types(nothing)


def test_one_theme_by_its_id_and_an_unknown_one(two_themes):
    theme_id = about(ask(two_themes), "Contoso")["id"]
    answer = ask(two_themes, theme=theme_id)
    assert [theme["id"] for theme in answer["themes"]] == [theme_id]
    assert {item["name"] for item in answer["entities"]} == {"Ada", "Contoso", "Oslo"}
    unknown = ask(two_themes, theme="cluster-none")
    assert unknown["themes"] == [] and "theme_not_found" in finding_types(unknown)


def test_a_graph_without_themes_says_so(world):
    world.upload("d1", "Ada | Person | Engineer")
    world.run()
    answer = ask(world)
    assert answer["themes"] == [] and "no_themes" in finding_types(answer)


def test_other_questions_have_no_themes_field(two_themes):
    answer = query.run_graph_query(OUTSIDER, "list_entities", {}, [{}])
    assert "themes" not in answer and two_themes.model.count(CALL) == 0


def test_a_document_search_does_not_use_themes(two_themes):
    """Only a graph question does, until it is measured what themes would do to a search."""
    ask(two_themes)
    written = two_themes.model.count(CALL)
    references, contexts, entity_count = retrieval.collect_graph_references("Oslo", [0.1], published(two_themes))
    assert entity_count == 1 and {document_id for document_id, _chunk in references} == {"d1"}
    named = {item["name"] for context in contexts.values() for item in context["entities"]}
    assert named == {"Oslo"}, "Not the other entities of its theme."
    assert "About" not in repr((references, contexts)) and two_themes.model.count(CALL) == written


# --- What is counted and recorded -------------------------------------------------------


def test_a_summary_is_written_from_what_an_email_says_before_its_addresses():
    mailboxes = [
        {"id": f"m{number:02}", "degree": 90, "attributes": {"structural": True}}
        for number in range(summaries.SUMMARY_ENTITIES)
    ]
    cluster = {"id": "cluster-1"}
    summaries.choose_summary_elements(cluster, [*mailboxes, {"id": "ada", "degree": 1}], [])
    assert cluster["summary_node_ids"][0] == "ada" and len(cluster["summary_node_ids"]) == summaries.SUMMARY_ENTITIES


def test_storage_tokens_and_activity(two_themes, monkeypatch):
    world = two_themes
    # The cached extractions are summed over every partition, which these tests' container refuses.
    monkeypatch.setattr(
        store, "cosmos_graph_extractions_container", SimpleNamespace(query_items=lambda **arguments: iter([0])),
    )
    before = store.measure_workspace_graph_storage(SCOPE)["cosmos_bytes"]
    status_before = store.get_workspace_graph_summary(SCOPE)["summary_bytes"]
    ask(world, INSIDER)
    added = store.list_versions(SCOPE)[0]["summary_bytes"]
    assert status_before == 0 and store.get_workspace_graph_summary(SCOPE)["summary_bytes"] == added > 200
    assert store.measure_workspace_graph_storage(SCOPE)["cosmos_bytes"] >= before + added

    (record,) = [item for item in world.activity if item[0] == "knowledge_graph_theme_summary"]
    assert record[1:5] == (INSIDER, "group", GROUP, "succeeded")
    assert record[5]["summary_count"] == 2 and record[5]["token_usage"] == {"prompt_tokens": 200, "completion_tokens": 20}
    assert not any(name in json.dumps(record) for name in ("Contoso", "Fabrikam", "About")), "No content is recorded."
    usage = [item for item in world.tokens if (item.get("additional_context") or {}).get("step") == "summarize_theme"]
    assert len(usage) == 1 and usage[0]["total_tokens"] == 220 and usage[0]["user_id"] == INSIDER

    ask(world, INSIDER)
    assert len([item for item in world.activity if item[0] == "knowledge_graph_theme_summary"]) == 1


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
