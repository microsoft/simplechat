#!/usr/bin/env python3
# test_locked_chat_planned_sources.py
"""
Functional test for planned messages that search all documents in a locked conversation.
Version: 1.0.494
Implemented in: 1.0.494

This test ensures that the plan route saves the workspaces a locked conversation was held to by name, so
the case reading rule can tell what the question reached; that a workspace outside the lock is refused
whatever the page says; that a workspace the person can't use is left out, as from a search of everything;
that the search gets the same workspaces as a search of everything did; and that a later message, a
repeated one and one sent after unlocking stay within what was named. No Azure service is used.
"""

import importlib
import json

import pytest

from test_orchestration_source_kind_planning import modules, real_http_harness, source_runtime
from test_orchestration_source_scope_record import CONVERSATION, page_default, post_turn, question, resolution
from test_support.orchestration_harness_execution import compose_step, input_binding

# Re-export shared fixtures for pytest's name-based discovery.
__all__ = ["modules", "real_http_harness", "source_runtime"]

CASE, TEAM, MINE, LIBRARY = ("group", "case"), ("group", "team"), ("personal", "owner"), ("public", "library")
EVERYTHING = {"version": 1, "mode": "all", "sources": []}
PLAN = {
    "kind": "plan",
    "steps": [
        {"step_id": "read", "capability_id": "document_search", "arguments": {"query": "Which invoices are open?"}},
        compose_step("answer", inputs={
            "evidence": {"binding": input_binding("read", "prepared"), "allow_partial": False},
        }),
    ],
    "final_response": input_binding("answer"),
}


def named(*workspaces):
    return {"version": 1, "mode": "selected", "sources": [
        {"kind": "workspace", "scope": {"kind": kind, **({} if kind == "personal" else {"id": scope_id})}}
        for kind, scope_id in workspaces
    ]}


@pytest.fixture
def chat(source_runtime, monkeypatch):
    """The real route and the real list of what a person can use, in a conversation that can be locked."""
    runtime = source_runtime
    groups, publics = importlib.import_module("functions_group"), importlib.import_module("functions_public_workspaces")
    runtime.usable = {"case", "team"}
    runtime.harness.settings.update({
        "enable_user_workspace": True, "enable_group_workspaces": True, "enable_public_workspaces": True,
    })
    monkeypatch.setattr(groups, "get_user_groups", lambda _user: [
        {"id": key, "name": key, "owner": {"id": "owner"}, "users": []} for key in ("case", "team")
    ])
    monkeypatch.setattr(groups, "groups_with_accepted_agreement", lambda found, _user, _moment: [
        group for group in found if group["id"] in runtime.usable
    ])
    monkeypatch.setattr(publics, "get_all_public_workspaces", lambda: [{"id": "library", "name": "Library"}])
    monkeypatch.setattr(publics, "resolve_public_chat_workspace_ids", lambda *_args, **_values: ["library"])
    runtime.searches = []
    discovery = importlib.import_module("functions_document_source_discovery")

    def search(_query, user_id, **values):
        _, sources = discovery.admit_document_source_selection(
            values["document_source_selection"], user_id, settings=runtime.harness.settings,
            conversation_id=values["document_source_conversation_id"],
        )
        runtime.searches.append([(item["scope"]["kind"], item["scope"].get("id")) for item in sources])
        return []

    monkeypatch.setattr(importlib.import_module("functions_search"), "hybrid_search", search)

    def lock(*workspaces, locked=True):
        saved = runtime.harness.conversations.read_item(CONVERSATION, CONVERSATION)
        runtime.harness.conversations.upsert_item({
            **saved, "scope_locked": locked, "locked_contexts": [{"scope": kind, "id": key} for kind, key in workspaces],
        })

    runtime.lock = lock
    return runtime


def ask(chat, turn_id, **fields):
    text = "Which invoices are open?"
    response, events = post_turn(chat, turn_id, text, [resolution(text), json.dumps(PLAN)], **fields)
    assert response.status_code == 200 and not any(event.get("error") for event in events), (response.get_data(as_text=True), events)
    return question(chat.harness, turn_id)


def reached(message, earlier=None):
    """What the reading rule says the question could reach."""
    policy = importlib.import_module("functions_case_reading_policy")
    return policy.question_sources(message, "owner", {earlier["id"]: earlier} if earlier else None)


@pytest.mark.parametrize("workspaces, expected", [
    ((CASE,), {CASE}), ((CASE, TEAM), {CASE, TEAM}), ((CASE, MINE), {CASE, MINE}),
    ((CASE, LIBRARY), {CASE, ("public", "")}), ((TEAM, MINE), {TEAM, MINE}),
])
def test_the_question_says_which_workspaces_the_lock_held_it_to(chat, workspaces, expected):
    chat.lock(*workspaces)
    everything = ask(chat, "turn-1", document_source_selection=dict(EVERYTHING))
    before = chat.searches.pop()
    policy = importlib.import_module("functions_case_reading_policy")
    assert reached(everything) == {policy.EVERYTHING}
    message = ask(chat, "turn-2", document_source_selection=named(*workspaces), sources_from_lock=True)
    search = message["metadata"]["workspace_search"]
    assert search["document_source_selection"] == named(*workspaces) and search["source_scope"]["state"] == "stated"
    assert {(kind, "" if kind == "public" else key) for kind, key in expected} == set(reached(message))
    # The same workspaces are searched as when the page sent everything.
    assert sorted(map(str, chat.searches.pop())) == sorted(map(str, before))


@pytest.mark.parametrize("from_lock", [{}, {"sources_from_lock": True}, {"sources_from_lock": "yes"}])
def test_a_workspace_outside_the_lock_is_never_searched(chat, from_lock):
    chat.lock(CASE)
    if from_lock.get("sources_from_lock") is True:
        message = ask(chat, "turn-1", document_source_selection=named(CASE, TEAM, MINE), **from_lock)
        assert reached(message) == {CASE} and chat.searches == [[CASE]]
    else:
        response, _ = post_turn(chat, "turn-1", "Hello", [], document_source_selection=named(CASE, TEAM), **from_lock)
        assert response.status_code == 400 and not chat.harness.model_calls
    # Nothing is left when every name is outside it.
    response, _ = post_turn(chat, "turn-2", "Hello", [], document_source_selection=named(TEAM), **from_lock)
    assert response.status_code == 400 and not chat.harness.model_calls


def test_a_locked_workspace_the_person_cannot_use_now_is_left_out_as_before(chat):
    """For example a group whose agreement they still have to accept."""
    chat.lock(CASE, TEAM, MINE)
    chat.usable = {"team"}
    ask(chat, "turn-1", document_source_selection=dict(EVERYTHING))
    message = ask(chat, "turn-2", document_source_selection=named(CASE, TEAM, MINE), sources_from_lock=True)
    assert reached(message) == {TEAM, MINE}
    assert sorted(map(str, chat.searches[0])) == sorted(map(str, chat.searches[1]))
    # One the person picked is still refused, so they learn why.
    response, _ = post_turn(chat, "turn-3", "Hello", [], document_source_selection=named(CASE, TEAM))
    assert response.status_code == 400


def test_a_later_message_stays_within_what_was_named_after_the_chat_is_unlocked(chat):
    chat.lock(CASE)
    first = ask(chat, "turn-1", document_source_selection=named(CASE), sources_from_lock=True)
    chat.lock(CASE, locked=False)
    chat.searches.clear()
    later = ask(chat, "turn-2", **page_default())
    assert later["metadata"]["workspace_search"]["source_scope"]["continued_from"] == first["id"]
    assert reached(later, first) == {CASE} and chat.searches == [[CASE]]


def test_not_locked_everything_is_still_everything(chat):
    message = ask(chat, "turn-1", document_source_selection=dict(EVERYTHING))
    policy = importlib.import_module("functions_case_reading_policy")
    assert reached(message) == {policy.EVERYTHING}
    assert set(chat.searches[0]) == {CASE, TEAM, ("personal", None), LIBRARY}


def test_an_edited_question_keeps_the_names(chat):
    """An edit rebuilds its request from what the question saved, without what was worked out from it."""
    chat.lock(CASE)
    saved = ask(chat, "turn-1", document_source_selection=named(CASE), sources_from_lock=True)
    conversations = importlib.import_module("route_backend_conversations")
    context = conversations._build_replayed_document_context(saved["metadata"])
    assert context["document_source_selection"] == named(CASE)
    assert not {"doc_scope", "active_group_ids", "sources_from_lock"} & set(context)


def test_a_repeated_question_names_the_same_workspaces(chat):
    """Trying a planned message again rebuilds its request from the run's saved sources."""
    chat.lock(CASE)
    ask(chat, "turn-1", document_source_selection=named(CASE, TEAM), sources_from_lock=True)
    (run,) = [item for item in chat.harness.runs.items.values() if item.get("seeds")]
    route = importlib.import_module("route_backend_orchestration")
    again = route._regeneration_request(run, require_selection=False)
    assert again["document_source_selection"] == named(CASE)
    # The lock and the person's access are checked again, and nothing can be left out quietly this time.
    assert "sources_from_lock" not in again
    chat.lock(TEAM)
    response, _ = post_turn(chat, "turn-2", "Hello", [], document_source_selection=again["document_source_selection"])
    assert response.status_code == 400


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
