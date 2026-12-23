#!/usr/bin/env python3
# test_knowledge_graph_source_controls.py
"""
Functional test for choosing what a knowledge graph includes.
Version: 1.0.415
Implemented in: 1.0.415

This test ensures that the three levels of control work: an administrator allows a kind of source
for a kind of workspace, an owner or user switches a kind off, and a person removes a single
conversation, memory or generated file and adds it back. Each is on until someone says otherwise,
hides the items at once, and is reflected in the next published version. No control lets an item
into a graph whose audience cannot see it.

The routes, resolver, jobs, store and read modules are the real ones. Cosmos DB, AI Search, Blob
storage and the model are stand-ins.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "functional_tests", ROOT / "application" / "single_app"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import functions_knowledge_graph_jobs as jobs
import functions_knowledge_graph_reads as reads
import functions_knowledge_graph_settings as settings_module
import functions_knowledge_graph_source_items as items
import functions_knowledge_graph_store as store
import route_backend_knowledge_graph as routes
from test_support.knowledge_graph_world import GROUP, SCOPE, USER, World

MINE = f"personal:{USER}"
ADA, CONTOSO = "Ada | Person | Engineer", "Contoso | Company | Maker"


# --- The resolver --------------------------------------------------------------------------


@pytest.fixture
def records(monkeypatch):
    stored = SimpleNamespace(user={}, group={}, settings={})
    monkeypatch.setattr(settings_module.functions_settings, "get_settings", lambda: stored.settings)
    monkeypatch.setattr(
        settings_module.functions_settings, "read_user_settings_snapshot",
        lambda user_id, allow_cross_user: {"settings": stored.user},
    )
    import functions_group

    monkeypatch.setattr(functions_group, "find_group_by_id", lambda group_id: {"knowledge_graph": stored.group})
    return stored


@pytest.mark.parametrize("scope_type,sources", settings_module.KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE.items())
def test_every_source_is_on_until_an_administrator_leaves_it_out(monkeypatch, records, scope_type, sources):
    import functions_public_workspaces

    monkeypatch.setattr(functions_public_workspaces, "find_public_workspace_by_id", lambda workspace_id: {})
    included = settings_module.get_knowledge_graph_sources_for_scope
    assert included(scope_type, "x") == list(sources)
    for source_type in sources:
        records.settings = {settings_module.knowledge_graph_source_setting(scope_type, source_type): False}
        assert included(scope_type, "x") == [name for name in sources if name != source_type]
    other = "group" if scope_type != "group" else "personal"
    records.settings = {settings_module.knowledge_graph_source_setting(other, "prompt"): False}
    assert included(scope_type, "x") == list(sources), "Each kind of workspace has its own switches."


def test_an_owner_can_switch_a_source_off_but_not_past_the_administrator(records):
    included = settings_module.get_knowledge_graph_sources_for_scope
    records.group = {"enabled": True, "include_conversations": False}
    records.user = {"knowledge_graph_enabled": True, "knowledge_graph_include_memories": False}
    assert "conversation" not in included("group", GROUP) and "prompt" in included("group", GROUP)
    assert "memory" not in included("personal", USER) and "conversation" in included("personal", USER)
    records.group["include_conversations"] = True
    records.settings = {"knowledge_graph_group_include_conversations": False}
    assert "conversation" not in included("group", GROUP)
    records.group["include_memories"] = True
    assert "memory" not in included("group", GROUP), "No switch puts memories in a group's graph."


def test_the_source_names_are_those_of_the_store():
    names = {name for sources in settings_module.KNOWLEDGE_GRAPH_SOURCES_BY_SCOPE.values() for name in sources}
    assert names == set(store.CONTENT_SOURCE_TYPES)


def test_an_administrators_change_is_noticed_by_the_job_loop():
    for name in settings_module.KNOWLEDGE_GRAPH_SOURCE_SETTINGS:
        assert jobs._settings_fingerprint({name: True}) != jobs._settings_fingerprint({name: False}), name


# --- What a switch and a removal do to the graph -------------------------------------------


@pytest.fixture
def world(monkeypatch):
    world = World(monkeypatch)
    world.role, world.caller, world.changes = "Owner", USER, []
    monkeypatch.setattr(reads, "read_readable_graph_documents", lambda scope_type, scope_id: {
        key: {"id": key, "file_name": "", "title": ""} for key in world.documents[scope_type].items
    })
    for module in (reads, items):
        monkeypatch.setattr(module, "require_knowledge_graph_scope_access", lambda *args: world.role)
        monkeypatch.setattr(module, "is_knowledge_graph_enabled_for_scope", lambda *args: world.enabled)
    monkeypatch.setattr(items, "get_knowledge_graph_sources_for_scope", world._included_sources)
    monkeypatch.setattr(items, "log_knowledge_graph_settings_change", lambda *args: world.changes.append(args))
    # Sign-in is replaced; the route bodies and their error boundary are real.
    for name in ("login_required", "user_required"):
        monkeypatch.setattr(routes, name, lambda function: function)
    monkeypatch.setattr(routes, "swagger_route", lambda **kwargs: lambda function: function)
    monkeypatch.setattr(routes, "get_current_user_id", lambda: world.caller)
    app = Flask(__name__)
    routes.register_route_backend_knowledge_graph(app)
    world.client = app.test_client()
    return world


def names(world, scope_key=MINE):
    return set(world.graph(scope_key)[0])


def seen(scope_type="personal", scope_id=USER):
    return {item["name"] for item in reads.read_graph_nodes(USER, scope_type, scope_id)["items"]}


def change(world, source_id, included, scope=f"personal/{USER}"):
    return world.client.patch(f"/api/knowledge-graph/{scope}/sources/{source_id}", json={"included": included})


def test_switching_a_source_off_hides_it_at_once_and_leaves_it_out_of_the_next_version(world):
    world.converse("c1", "Hello", ADA)
    world.records["user_prompts"].add(id="p1", user_id=USER, type="user_prompt", name="Summary")
    world.scan(MINE)
    assert {"Ada", "Chat c1", "Summary"} <= names(world)
    world.switched_off = {"conversation"}
    assert "Ada" not in seen() and "Summary" in seen()
    status = {entry["source_type"]: entry for entry in reads.read_graph_status(USER, "personal", USER)["sources"]}
    assert (status["conversation"]["included"], status["conversation"]["count"]) == (False, 0)
    world.scan(MINE)
    assert names(world) == {"Summary", "Finance team"} and not world.extractions.items
    world.switched_off = {"prompt", "conversation"}
    world.scan(MINE)
    assert names(world) == set()
    world.switched_off = set()
    world.scan(MINE)
    assert {"Ada", "Chat c1", "Summary"} <= names(world)


def test_one_conversation_is_removed_and_added_back(world):
    world.converse("c1", "Hello", ADA)
    world.converse("c2", "Hello", CONTOSO)
    world.scan(MINE)
    answer = change(world, "conversation:c1", False)
    assert (answer.status_code, answer.get_json()) == (200, {"id": "conversation:c1", "removed": True})
    assert seen() == {"Contoso", "Chat c2"}, "Hidden before the next version."
    world.run()
    assert names(world) == {"Contoso", "Chat c2"}
    assert {key[0] for key in world.extractions.items} == {"conversation:c2"}
    world.scan(MINE)
    assert names(world) == {"Contoso", "Chat c2"}, "It stays out."

    assert change(world, "conversation:c1", True).get_json() == {"id": "conversation:c1", "removed": False}
    world.run()
    assert {"Ada", "Chat c1"} <= names(world)
    named = {"source_type": "conversation", "source_id": "conversation:c1"}
    assert [entry[3:] for entry in world.changes] == [
        ({**named, "included": True}, {**named, "included": False}),
        ({**named, "included": False}, {**named, "included": True}),
    ]
    change(world, "conversation:c1", True)
    assert len(world.changes) == 2, "Asking again changes nothing and logs nothing."


def test_a_memory_and_a_file_can_be_removed(world):
    world.records["agent_facts"].add(id="f1", scope_type="user", scope_id=USER, value=ADA, memory_type="fact")
    world.converse("c1", "Write it", "Here")
    world.file_bytes["path"] = CONTOSO.encode()
    world.records["messages"].add(
        id="c1_generated_file_1", conversation_id="c1", role="file", filename="report.md", timestamp="9",
        blob_container="personal-chat", blob_path="path", metadata={"is_generated_chat_artifact": True},
    )
    world.scan(MINE)
    assert {"Ada", "Contoso"} <= names(world)
    assert change(world, "memory:f1", False).status_code == 200
    assert change(world, "generated_file:c1_generated_file_1", False).status_code == 200
    world.run()
    assert names(world) == {"Chat c1"}


def test_the_list_names_what_can_be_removed(world):
    world.converse("c1", "Hello", ADA, last_updated="2026-12-01T10:00:00")
    world.converse("c2", "Hello", CONTOSO, last_updated="2026-12-02T10:00:00", title="Budget talk")
    world.records["user_prompts"].add(id="p1", user_id=USER, type="user_prompt", name="Summary")
    world.scan(MINE)
    change(world, "conversation:c1", False)
    url = f"/api/knowledge-graph/personal/{USER}/sources"
    page = world.client.get(url).get_json()
    assert [(item["id"], item["removed"], item["in_graph"], item["can_change"]) for item in page["items"]] == [
        ("conversation:c2", False, True, True), ("conversation:c1", True, True, True),
    ]
    assert [item["name"] for item in world.client.get(f"{url}?query=budget").get_json()["items"]] == ["Budget talk"]
    second = world.client.get(f"{url}?page=2&page_size=1").get_json()
    assert (second["total"], [item["id"] for item in second["items"]]) == (2, ["conversation:c1"])
    assert world.client.get(f"{url}?source_type=memory").get_json()["total"] == 0
    assert world.client.get(f"{url}?source_type=prompt").status_code == 400
    world.switched_off = {"conversation"}
    assert world.client.get(url).get_json()["items"] == []


def test_only_a_manager_or_whoever_started_it_changes_a_group_conversation(world):
    world.converse_in_group("g1", "Hello", ADA, created_by_user_id="starter")
    world.scan()
    scope, world.role = f"group/{GROUP}", "User"
    world.join_group("somebody", "starter")
    world.caller = "somebody"
    assert change(world, "conversation:g1", False, scope).status_code == 403
    listed = world.client.get(f"/api/knowledge-graph/{scope}/sources").get_json()["items"]
    assert [item["can_change"] for item in listed] == [False]
    world.caller = "starter"
    assert change(world, "conversation:g1", False, scope).status_code == 200
    world.caller, world.role = "somebody", "Admin"
    assert change(world, "conversation:g1", True, scope).status_code == 200
    world.run()
    assert "Ada" in names(world, SCOPE)


def test_adding_back_never_lets_in_what_the_audience_cannot_see(world):
    """The answer for something outside the audience is that of something that does not exist."""
    world.converse("mine", "Private", "Secret | Person | Private", group_id=GROUP)
    world.converse_in_group("other", "Elsewhere", "Secret | Person | Private", group_id="g-2")
    world.records["agent_facts"].add(id="f1", scope_type="user", scope_id=USER, value="Secret", memory_type="fact")
    world.records["group_prompts"].add(id="p1", group_id=GROUP, type="group_prompt", name="Ours")
    scope = f"group/{GROUP}"
    for source_id in (
        "conversation:mine", "conversation:other", "memory:f1", "conversation:none", "prompt:p1", "d1", "planet:x",
    ):
        for included in (True, False):
            assert change(world, source_id, included, scope).status_code == 404, source_id
    world.scan()
    assert names(world, SCOPE) == {"Ours", "Finance team"} and world.changes == []
    assert change(world, "conversation:other", True).status_code == 404


def test_a_malformed_change_and_a_graph_that_is_off_are_refused(world):
    world.converse("c1", "Hello", ADA)
    url = f"/api/knowledge-graph/personal/{USER}/sources/conversation:c1"
    for body in ({}, {"included": "no"}, []):
        assert world.client.patch(url, json=body).status_code == 400
    world.enabled = False
    assert change(world, "conversation:c1", False).status_code == 403
    assert world.client.get(f"/api/knowledge-graph/personal/{USER}/sources").status_code == 403


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
