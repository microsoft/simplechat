#!/usr/bin/env python3
# test_knowledge_graph_content_sources.py
"""
Functional test for conversations, memories, generated files, prompts and agents in a knowledge graph.
Version: 1.0.397
Implemented in: 1.0.397

This test ensures that each kind of source joins a graph through the scheduled scan, the cached
reading, the version build and publishing, and that the access rule holds: an item enters a graph
only when everyone who can open that graph can already see the item. Most tests here try to get
an item into a graph it does not belong in, or to keep it there after its audience changed. What each
member of a group sees of its conversations is in test_knowledge_graph_conversation_viewers.py.

The jobs, store, build, content, read and query modules are the real ones. Cosmos DB, AI Search,
Blob storage and the model are stand-ins.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_content as content
import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_query as query
import functions_knowledge_graph_queue as queue
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_store as store
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

EXTRACT = store.JOB_EXTRACT_SOURCE
MINE, PUBLIC = f"personal:{USER}", f"public:{GROUP}"
OTHER = "user-2"
ADA = "Ada | Person | Engineer"
CONTOSO = "Contoso | Company | Maker"
WORKS = "Ada > works_for > Contoso"


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    # What a reader may see of the documents: every one that is stored.
    monkeypatch.setattr(reads, "read_readable_graph_documents", lambda scope_type, scope_id: {
        key: {"id": key, "file_name": item["file_name"], "title": item["title"]}
        for key, item in world.documents[scope_type].items.items()
    })
    monkeypatch.setattr(query, "read_readable_graph_documents", reads.read_readable_graph_documents)
    monkeypatch.setattr(reads, "require_knowledge_graph_scope_access", lambda *args: "Owner")
    monkeypatch.setattr(reads, "is_knowledge_graph_enabled_for_scope", lambda *args: world.enabled)
    return world


def generated_file(world, conversation_id, name="report.md", text=CONTOSO, **metadata):
    message_id = f"{conversation_id}_generated_file_{len(world.records['messages'].items)}"
    path = f"{USER}/{conversation_id}/generated/{name}"
    world.file_bytes[path] = text.encode()
    world.records["messages"].add(
        id=message_id, conversation_id=conversation_id, role="file", filename=name, timestamp="9999",
        file_content_source="blob", blob_container="personal-chat", blob_path=path,
        metadata={"is_generated_chat_artifact": True, "generated_artifact_summary": "A summary", **metadata},
    )
    return message_id


def memory(world, memory_id, value, scope_type="user", scope_id=USER, **fields):
    world.records["agent_facts"].add(
        id=memory_id, scope_type=scope_type, scope_id=scope_id, value=value, memory_type="fact", **fields,
    )


def names(world, scope_key):
    return set(world.graph(scope_key)[0])


def stored_sources(world):
    """The source ids the model's readings are kept for."""
    return {key[0] for key in world.extractions.items}


def everything_stored(world):
    return repr([*world.elements.items.values(), *world.extractions.items.values(), *world.blob.blobs.values()])


# --- Each source joins ---------------------------------------------------------------------


def test_a_conversation_is_read_and_linked_to_the_documents_it_cited(world):
    world.upload("d1", CONTOSO, scope_type="personal")
    world.converse("c1", "Who is Ada?", f"{ADA}\n{CONTOSO}\n{WORKS}", cited=["d1", "gone"])
    world.scan(MINE)
    nodes, edges = world.graph(MINE)
    assert set(nodes) == {"Ada", "Contoso", "Title d1", "Chat c1"}
    assert nodes["Chat c1"]["node_kind"] == "conversation"
    assert nodes["Chat c1"]["attributes"] == {"conversation_id": "c1"}
    assert nodes["Contoso"]["source_document_ids"] == ["d1", "conversation:c1"]
    assert nodes["Ada"]["source_refs"] == [{"document_id": "conversation:c1", "chunk_id": "m2", "page_number": 2}]
    cited = edges[("Chat c1", "cited", "Title d1")]
    assert cited["source_document_ids"] == cited["required_source_ids"] == ["conversation:c1", "d1"]
    assert ("Ada", "mentioned_in", "Chat c1") in edges
    assert all(item["source_document_ids"] for item in [*nodes.values(), *edges.values()])
    version, = [entry for entry in store.list_versions(MINE) if entry["status"] == "published"]
    assert version["source_counts"] == {"conversation": 1} and version["document_count"] == 1
    entry, = [item for item in world.activity if (item[-1].get("source_id"))]
    assert entry[0] == "knowledge_graph_extraction" and entry[-1]["source_id"] == "conversation:c1"


def test_a_graph_can_hold_conversations_without_documents(world):
    world.converse("c1", "Hello", ADA)
    world.scan(MINE)
    assert names(world, MINE) == {"Ada", "Chat c1"}


def test_memories_are_read_and_linked_to_their_conversation(world):
    world.converse("c1", "Remember this", "Done")
    memory(world, "f1", ADA, conversation_id="c1")
    memory(world, "f2", CONTOSO, conversation_id="deleted-chat")
    world.scan(MINE)
    nodes, edges = world.graph(MINE)
    assert set(nodes) == {"Ada", "Contoso", "Chat c1", ADA, CONTOSO}
    assert nodes[ADA]["node_kind"] == "memory"
    assert (ADA, "from_conversation", "Chat c1") in edges
    assert not any(edge[0] == CONTOSO for edge in edges), "A conversation that is gone is not named."
    calls = len(world.model.calls)
    world.records["agent_facts"].items["f1"]["updated_at"] = "2026-12-20"
    world.scan(MINE)
    assert len(world.model.calls) == calls, "Storing an embedding moves the timestamp, not the text."


def test_generated_files_are_read_or_described(world):
    world.upload("d1", ADA, scope_type="personal")
    world.converse("c1", "Write it up", "Here it is", cited=["d1"])
    report = generated_file(world, "c1")
    generated_file(world, "c1", name="slides.pptx", text="binary")
    world.records["messages"].items["m2"]["metadata"]["generated_analysis_artifacts"] = [{"artifact_message_id": report}]
    world.scan(MINE)
    nodes, edges = world.graph(MINE)
    assert nodes["report.md"]["node_kind"] == "generated_file" and nodes["report.md"]["description"] == "A summary"
    assert ("Contoso", "mentioned_in", "report.md") in edges
    assert ("report.md", "from_conversation", "Chat c1") in edges
    assert ("report.md", "based_on", "Title d1") in edges, "The documents its answer cited."
    assert "slides.pptx" in nodes and "binary" not in everything_stored(world)


def test_prompts_and_agents_join_without_a_model_call(world):
    world.upload("d1", ADA, tags=["Finance"])
    world.run()
    calls = len(world.model.calls)
    world.records["group_prompts"].add(
        id="p1", group_id=GROUP, type="group_prompt", name="Weekly summary", content="Private prompt text",
    )
    knowledge = {"enabled": True, "scopes": {"group_ids": [GROUP]}, "document_ids": ["d1", "elsewhere"], "tags": []}
    world.records["group_agents"].add(
        id="a1", group_id=GROUP, name="helper", display_name="Finance helper", instructions="Private instructions",
        azure_openai_gpt_key="secret-key", other_settings={"assigned_knowledge": knowledge},
    )
    world.records["group_agents"].add(id="a2", group_id=GROUP, name="tagger", other_settings={"assigned_knowledge": {
        **knowledge, "document_ids": [], "tags": ["finance"],
    }})
    world.records["group_agents"].add(id="a3", group_id=GROUP, name="reader", other_settings={"assigned_knowledge": {
        **knowledge, "document_ids": [], "tags": [],
    }})
    world.scan()
    nodes, edges = world.graph()
    assert len(world.model.calls) == calls
    assert {name: nodes[name]["node_kind"] for name in ("Weekly summary", "Finance helper", "Finance team")} == {
        "Weekly summary": "prompt", "Finance helper": "agent", "Finance team": "workspace",
    }
    assert ("Weekly summary", "belongs_to", "Finance team") in edges
    assert ("Finance helper", "uses_knowledge", "Title d1") in edges
    assert ("tagger", "uses_knowledge", "Finance") in edges
    assert ("reader", "uses_knowledge", "Finance team") in edges
    stored = everything_stored(world)
    for private in ("Private prompt text", "Private instructions", "secret-key", "elsewhere"):
        assert private not in stored

    version = store.get_workspace_graph_state(SCOPE)["published_version"]
    world.scan()
    assert store.get_workspace_graph_state(SCOPE)["published_version"] == version, "Nothing changed, so nothing is built."
    world.records["group_prompts"].items["p1"]["name"] = "Monthly summary"
    world.scan()
    assert "Monthly summary" in names(world, SCOPE) and "Weekly summary" not in names(world, SCOPE)


# --- The access rule -----------------------------------------------------------------------


def test_a_personal_conversation_never_enters_a_group_or_public_graph(world):
    """Everything a stored record can say about a group is said here; the chat is still one person's."""
    world.upload("d1", CONTOSO)
    for number, chat_type in enumerate(("personal_single_user", "group-single-user", "public", "group_multi_user", None)):
        world.converse(
            f"c{number}", "Summarize the group's file", f"Secret{number} | Person | Private", chat_type=chat_type,
            group_id=GROUP, public_workspace_id=GROUP, workspace_type="group", cited=["d1"],
            scope={"type": "group", "group_id": GROUP}, scope_locked=True,
            context=[{"type": "primary", "scope": "group", "id": GROUP, "name": "Finance team"}],
            locked_contexts=[{"scope": "group", "id": GROUP}],
        )
        generated_file(world, f"c{number}", name=f"private{number}.md", text=f"SecretFile{number} | Person | Private")
    world.scan(SCOPE, PUBLIC)
    assert names(world, SCOPE) == {"Contoso", "Title d1"}
    assert store.get_published_graph_key(PUBLIC) is None
    assert "Secret" not in everything_stored(world) and "conversation" not in everything_stored(world)

    world.scan(MINE)
    assert {f"Secret{number}" for number in range(5)} <= names(world, MINE)
    assert "Title d1" not in names(world, MINE), "The group's document is not named in the person's graph."
    assert names(world, SCOPE) == {"Contoso", "Title d1"}


def test_only_the_groups_own_conversations_enter_its_graph(world):
    world.upload("d1", ADA)
    world.converse_in_group("whole", "Who is Ada?", ADA)
    world.converse_in_group("invited", "Between us", "Grace | Person | Admiral", visibility_mode="invited_members")
    world.converse_in_group("other", "Elsewhere", "Foreign | Person | Private", group_id="g-2")
    world.converse_in_group("closed", "Before", "Closed | Person | Private", status="deleted")
    world.converse_in_group("people", "Between two", "Pair | Person | Private", chat_type="personal_multi_user")
    # The hidden records behind the shared ones belong to the person who started them.
    world.converse("whole-hidden", "Who is Ada?", "Hidden | Person | Private", collaboration_conversation_id="whole")
    world.converse("backing", "Run it", "Backing | Person | Private", conversation_kind="collaboration_source")
    world.converse("run", "Nightly", "Workflow | Person | Private", chat_type="workflow", group_id=GROUP)
    generated_file(world, "whole-hidden", name="shared.md", text=CONTOSO)
    generated_file(world, "invited-hidden", name="invited.md", text="Fabrikam | Company | Bank")
    world.scan(SCOPE, MINE, PUBLIC)
    assert names(world, SCOPE) == {
        "Ada", "Chat whole", "Contoso", "shared.md", "Grace", "Chat invited", "Fabrikam", "invited.md", "Title d1",
    }
    assert store.get_published_graph_key(MINE) is None and store.get_published_graph_key(PUBLIC) is None
    stored = everything_stored(world)
    for private in ("Foreign", "Closed", "Pair", "Hidden", "Backing", "Workflow"):
        assert private not in stored


def test_memories_stay_personal(world):
    memory(world, "f1", ADA)
    memory(world, "f2", "Secret | Person | Private", scope_id=OTHER)
    memory(world, "f3", "GroupFact | Person | Shared", scope_type="group", scope_id=GROUP)
    # A group whose id a person's partition would also match.
    memory(world, "f4", "Crossed | Person | Shared", scope_type="group", scope_id=USER)
    world.scan(MINE, SCOPE, PUBLIC)
    assert names(world, MINE) == {"Ada", ADA}
    assert store.get_published_graph_key(SCOPE) is None and store.get_published_graph_key(PUBLIC) is None
    assert stored_sources(world) == {"memory:f1"}


def test_prompts_and_agents_stay_in_their_workspace(world):
    world.records["user_prompts"].add(id="mine", user_id=USER, type="user_prompt", name="Mine")
    world.records["user_prompts"].add(id="theirs", user_id=OTHER, type="user_prompt", name="Theirs")
    world.records["group_prompts"].add(id="ours", group_id=GROUP, type="group_prompt", name="Ours")
    # An older public prompt, stored beside the group ones under a workspace of the same id.
    world.records["group_prompts"].add(id="old", group_id=GROUP, type="public_prompt", name="Old public")
    world.records["public_prompts"].add(id="open", public_id=GROUP, type="public_prompt", name="Open")
    world.records["personal_agents"].add(id="a1", user_id=USER, name="my-agent")
    world.records["group_agents"].add(id="a2", group_id="g-2", name="their-agent")
    world.scan(MINE, SCOPE, PUBLIC)
    assert names(world, MINE) == {"Mine", "my-agent", "Finance team"}
    assert names(world, SCOPE) == {"Ours", "Finance team"}
    assert names(world, PUBLIC) == {"Old public", "Open", "Finance team"}


@pytest.mark.parametrize("metadata", [
    {"generated_artifact_approval_required": True, "generated_artifact_approval_state": "pending"},
    {"generated_artifact_approval_required": True, "generated_artifact_approval_state": "denied"},
    {"generated_artifact_approval_required": True},
    {"generated_artifact_lifecycle_state": "staged"},
    {"is_deleted": True},
    {"generated_artifact_workspace_publications": [{"document_id": "d9"}]},
    {"analysis_result_required": True},
    {"generated_artifact_source": {"kind": "workflow"}},
])
def test_a_file_the_group_cannot_simply_open_stays_out(world, metadata):
    world.converse_in_group("whole", "Write it", "Here")
    generated_file(world, "whole-hidden", text="Secret | Person | Private", **metadata)
    world.scan()
    assert names(world, SCOPE) == {"Chat whole"} and "Secret" not in everything_stored(world)


def test_a_file_its_owner_may_not_open_stays_out(world):
    world.converse("c1", "Write it", "Here")
    world.refused_files.add(generated_file(world, "c1", text="Secret | Person | Private", analysis_result_required=True))
    world.scan(MINE)
    assert names(world, MINE) == {"Chat c1"} and "Secret" not in everything_stored(world)


def test_an_audience_that_shrinks_hides_the_item_at_once_and_then_removes_it(world):
    world.upload("d1", CONTOSO)
    world.converse_in_group("whole", "Who?", f"{ADA}\n{CONTOSO}", cited=["d1"])
    world.scan()
    assert "Ada" in {item["name"] for item in reads.read_graph_nodes(USER, "group", GROUP)["items"]}
    # Out of the group: the conversation is not the group's any more.
    world.records["collaboration_conversations"].items["whole"]["scope"]["group_id"] = "g-2"

    page = reads.read_graph_nodes(USER, "group", GROUP)
    assert {item["name"] for item in page["items"]} == {"Contoso", "Title d1"} and page["total"] == 2
    assert all(item["source_document_ids"] == ["d1"] for item in page["items"])
    edges = reads.read_graph_edges(USER, "group", GROUP)["items"]
    assert [(edge["source_node_name"], edge["relationship_type"]) for edge in edges] == [("Contoso", "mentioned_in")]

    world.scan()
    assert names(world, SCOPE) == {"Contoso", "Title d1"} and stored_sources(world) == {"d1"}


def test_an_item_that_left_after_it_was_read_is_kept_out_of_the_build(world):
    world.converse("c1", "Hello", ADA)
    queue.queue_source_scan(MINE)
    for _ in range(2):  # The scan, then the reading. The build is still to come.
        world.make_due()
        for job in jobs.claim_due_jobs(1):
            jobs.run_graph_job(job)
    assert stored_sources(world) == {"conversation:c1"}
    world.records["conversations"].items["c1"]["collaboration_conversation_id"] = "shared-now"
    world.run()
    assert store.get_published_graph_key(MINE) is None


def test_a_link_needs_both_of_its_ends(world):
    """A caller who can open the conversation but not a document it cites must not learn its name."""
    world.upload("d1", CONTOSO)
    world.converse_in_group("whole", "Who?", ADA, cited=["d1"])
    world.scan()
    del world.documents["group"].items["d1"]
    edges = reads.read_graph_edges(USER, "group", GROUP)["items"]
    assert {edge["relationship_type"] for edge in edges} == {"mentioned_in"}
    assert "Title d1" not in repr(edges)
    chat = world.graph()[0]["Chat whole"]
    around = reads.read_graph_neighborhood(USER, "group", GROUP, chat["id"], depth=1, limit=50)
    assert "Title d1" not in repr(around)


# --- Reading, schedule and removal ---------------------------------------------------------


def test_the_read_api_names_sources_apart_from_documents(world):
    world.upload("d1", ADA, scope_type="personal")
    world.converse("c1", "Who?", ADA)
    world.scan(MINE)
    ada = world.graph(MINE)[0]["Ada"]
    answer = reads.read_graph_node(USER, "personal", USER, ada["id"])
    assert [item["id"] for item in answer["source_documents"]] == ["d1"]
    assert answer["sources"] == [{"id": "conversation:c1", "source_type": "conversation", "name": "Chat c1"}]
    assert all(item["included"] for item in reads.read_graph_status(USER, "personal", USER)["sources"])
    counts = {item["source_type"]: item["count"] for item in reads.read_graph_status(USER, "personal", USER)["sources"]}
    assert counts == {"conversation": 1, "memory": 0, "generated_file": 0, "prompt": 0, "agent": 0}


def test_the_scan_runs_once_per_interval_for_graphs_that_are_on(world):
    world.owners["personal"].turned_on = [USER]
    start = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
    assert jobs.queue_due_source_scans(world.settings, start) == start + timedelta(minutes=60)
    assert world.job(store.JOB_SCAN_SOURCES, scope_key=MINE)["status"] == "queued"
    world.run()
    jobs.queue_due_source_scans(world.settings, start + timedelta(minutes=59))
    assert world.job(store.JOB_SCAN_SOURCES, scope_key=MINE)["status"] == "succeeded"
    jobs.queue_due_source_scans(world.settings, start + timedelta(minutes=60))
    assert world.job(store.JOB_SCAN_SOURCES, scope_key=MINE)["status"] == "queued"
    assert world.job(store.JOB_SCAN_SOURCES) is None, "This group's graph is not on."


def test_a_conversation_is_read_once_it_rests_and_only_when_it_changed(world):
    world.converse("c1", "Hello", ADA, last_updated=datetime.now(timezone.utc).isoformat())
    world.scan(MINE)
    assert world.model.calls == [], "Somebody is still having this conversation."
    record = world.records["conversations"].items["c1"]
    record["last_updated"] = "2026-12-01T10:00:00"
    world.scan(MINE)
    calls, version = len(world.model.calls), store.get_workspace_graph_state(MINE)["published_version"]
    record.update(last_updated="2026-12-02T10:00:00", is_pinned=True)
    world.scan(MINE)
    assert len(world.model.calls) == calls, "Pinning moves the timestamp. The text was read before."
    assert store.get_workspace_graph_state(MINE)["published_version"] == version
    world.say("messages", "c1", ["And who else?", CONTOSO])
    record["last_updated"] = "2026-12-03T10:00:00"
    world.scan(MINE)
    assert "Contoso" in names(world, MINE)
    assert len({key[1] for key in world.extractions.items if key[0] == "conversation:c1"}) == 1


def test_text_nobody_sees_any_more_is_not_read(world):
    world.converse("c1", "Hello", ADA, "Go on", "Secret | Person | Private")
    message = world.records["messages"].items["m4"]
    world.scan(MINE)
    assert "Secret" in names(world, MINE)
    message["metadata"]["masked"] = True
    queue.notify_conversation_text_removed("c1", USER)
    world.run()
    assert "Secret" not in names(world, MINE) and "Ada" in names(world, MINE)
    assert "Secret" not in repr(list(world.extractions.items.values()))
    for metadata in ({"is_deleted": True}, {"thread_info": {"active_thread": False}}):
        message["metadata"] = metadata
        assert "Secret" not in repr(content.conversation_text_units([message]))


@pytest.mark.parametrize("graph_is_on", [True, False])
def test_deleting_a_conversation_deletes_what_was_read_from_it_and_its_files(world, graph_is_on):
    world.converse("c1", "Hello", ADA)
    world.converse("c2", "Hello", "Grace | Person | Admiral")
    generated_file(world, "c1")
    world.scan(MINE)
    assert len(stored_sources(world)) == 3
    world.enabled = graph_is_on
    queue.notify_conversation_deleted(world.records["conversations"].items.pop("c1"), USER)
    assert stored_sources(world) == {"conversation:c2"}
    if graph_is_on:
        assert "Ada" not in {item["name"] for item in reads.read_graph_nodes(USER, "personal", USER)["items"]}
        world.run()
        assert names(world, MINE) == {"Grace", "Chat c2"}


def test_deleting_a_memory_deletes_what_was_read_from_it(world):
    memory(world, "f1", ADA)
    world.scan(MINE)
    del world.records["agent_facts"].items["f1"]
    queue.notify_memory_deleted(USER, "f1")
    assert stored_sources(world) == set()
    world.run()
    assert names(world, MINE) == set()


def test_an_item_that_cannot_be_read_does_not_hold_up_the_others(world):
    world.converse("c1", "Hello", ADA)
    world.converse("c2", "Hello", "unreadable")
    world.model.failures["unreadable"] = 1000
    world.scan(MINE)
    assert names(world, MINE) == {"Ada", "Chat c1"}
    version, = store.list_versions(MINE)
    assert version["excluded_document_ids"] == ["conversation:c2"]
    calls = len(world.model.calls)
    world.scan(MINE)
    assert len(world.model.calls) == calls, "It is tried again when it changes."
    world.model.failures.clear()
    world.records["conversations"].items["c2"]["last_updated"] = "2026-12-05T10:00:00"
    world.scan(MINE)
    assert "Chat c2" in names(world, MINE)


# --- Questions of the graph ----------------------------------------------------------------


@pytest.fixture
def ask(world, monkeypatch):
    """Ask the person's graph; the chunk reader finds the first chunk of every stored document."""
    def open_reader(user_id, **_scope):
        def read(scope_type, scope_id, references):
            return {
                reference: {"id": reference[1], "document_id": reference[0], "file_name": "f", "page_number": 1}
                for reference in references if reference[0] in world.documents["personal"].items and reference[1]
            }
        return [("personal", USER)], read

    monkeypatch.setattr(query, "open_workspace_chunk_reader", open_reader)
    monkeypatch.setattr(query, "get_settings", lambda: world.settings)
    monkeypatch.setattr(
        query, "published_graph_key_for_scope",
        lambda scope_type, scope_id, settings: store.get_published_graph_key(f"{scope_type}:{scope_id}"),
    )
    world.upload("d1", ADA, scope_type="personal")
    world.converse("c1", "Who?", "Ada | Person | Told in private\nGrace | Person | Admiral\nAda > works_for > Grace")
    world.scan(MINE)

    def run(scope=None, **arguments):
        return query.run_graph_query(USER, "list_entities", {}, [scope or {}], **arguments)

    return run


def test_a_private_conversation_can_use_the_persons_own_conversations(world, ask):
    answer = ask(private_conversation_id="c1")
    found = {item["name"]: item for item in answer["entities"]}
    assert set(found) == {"Ada", "Grace"}
    assert found["Grace"]["sources"] == [{"id": "conversation:c1", "type": "conversation", "name": "Chat c1"}]
    assert "Told in private" in found["Ada"]["description"]
    assert [row["document_id"] for row in answer["evidence"]] == ["d1"]


@pytest.mark.parametrize("changes", [
    {"collaboration_conversation_id": "x"}, {"conversation_kind": "collaborative"},
    {"chat_type": "personal_multi_user"}, {"is_hidden": True}, {"user_id": OTHER},
])
def test_an_answer_other_people_read_uses_documents_only(world, ask, changes):
    world.converse("asking", "Who is there?")
    world.records["conversations"].items["asking"].update(changes)
    answer = ask(private_conversation_id="asking")
    assert [item["name"] for item in answer["entities"]] == ["Ada"]
    assert "private" not in repr(answer) and "c1" not in repr(answer) and "Grace" not in repr(answer)


@pytest.mark.parametrize("scope", [
    {"document_ids": ["d1"]}, {"tags_filter": ["Finance"]}, {"document_source_selection": {"sources": []}},
])
def test_a_question_limited_to_documents_uses_documents_only(world, ask, scope):
    assert [item["name"] for item in ask(scope, private_conversation_id="c1")["entities"]] == ["Ada"]


def test_agents_and_callers_without_a_conversation_use_documents_only(world, ask):
    assert [item["name"] for item in ask()["entities"]] == ["Ada"]
    answer = ask(private_conversation_id="c1", accepts_row=lambda row: True)
    assert [item["name"] for item in answer["entities"]] == ["Ada"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
