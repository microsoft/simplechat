#!/usr/bin/env python3
# test_orchestration_case_conversations.py
"""
Functional test for searching a legal workspace's conversations as a step of a plan.
Version: 1.0.504
Implemented in: 1.0.502

This test ensures that a plan is offered the search only when the person chose workspaces for the request;
that the choice survives planning, retries and regeneration; that only the answer may read what was found;
that no saved run, step or result holds what was said; that the saved answer names its sources and cases
like one in chat; and that neither a memory nor a later plan can pick it up. It runs the real harness, with
the case search and the model replaced.
"""

import importlib
import json
import os
import sys
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import (  # noqa: E402
    compose_step, decoded_frames, input_binding, render_step,
)
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402

SAID = "Dana said the invoice was paid in March"
SEEDS = {"case_group_ids": ["case"]}
USE = {"case_conversation_search": {"group_ids": ["case"]}}
SETTINGS = {
    "enable_case_conversation_search": True, "enable_legal_workspaces": True, "enable_legal_case_records": True,
}
FOUND = {
    "results": [{
        "group_id": "case", "group_name": "Case 12", "conversation_id": "c1", "message_id": "q2", "title": "SECRET TITLE",
        "text": SAID, "asked_at": "2026-12-21T11:00:00+00:00", "author_id": "dana", "author_name": "Dana",
    }],
    "refused": [], "incomplete": False,
    "coverage": [{"group_id": "case", "group_name": "Case 12", "conversations": 1, "not_searchable_yet": 0}],
}


def search_step(step_id="look", query="invoice"):
    return {"step_id": step_id, "capability_id": "case_conversation_search", "arguments": {"query": query}}


def steps():
    return [search_step(), compose_step("draft", inputs={"said": {
        "binding": input_binding("look", "result"), "allow_partial": False,
    }})]


@pytest.fixture
def case(harness, monkeypatch):  # noqa: F811
    chat, reading = (importlib.import_module(name) for name in ("functions_case_chat_search", "functions_case_reading_policy"))
    harness.settings.update(SETTINGS)
    monkeypatch.setattr(reading, "case_search_enabled", lambda settings: settings.get("enable_case_conversation_search") is True)
    monkeypatch.setattr(chat, "case_search_enabled", lambda settings: settings.get("enable_case_conversation_search") is True)
    monkeypatch.setattr(chat, "get_settings", lambda: deepcopy(harness.settings))
    monkeypatch.setattr(importlib.import_module("functions_case_search_index"), "AzureCaseSearchIndex", lambda: "index")
    harness.searches = []

    def search(user_id, group_ids, query, *, index, origin, user_email=""):
        harness.searches.append({"user_id": user_id, "group_ids": group_ids, "query": query, "origin": origin})
        return deepcopy(FOUND)

    monkeypatch.setattr(chat, "search_case_conversations", search)
    # The question says which cases to search from before the plan is made.
    turn = harness.messages.read_item("user-turn-1", "conversation-1")
    turn["metadata"] = {**(turn.get("metadata") or {}), **USE}
    harness.messages.upsert_item(turn)
    query_items = harness.messages.query_items

    def marked(*args, **kwargs):
        rows = list(query_items(*args, **kwargs))
        text = kwargs.get("query") or (args[0] if args else "")
        if "IS_DEFINED(c.metadata.case_conversation_search)" in text:
            rows = [row for row in rows if "case_conversation_search" in (row.get("metadata") or {})]
        return rows

    monkeypatch.setattr(harness.messages, "query_items", marked)
    harness.chat = chat
    return harness


def citation(case):
    return case.chat._citation_id(FOUND["results"][0])


def run(case, plan_steps=None, reply=None, **options):
    reply = reply or f"It was paid in March [#{citation(case)}]."
    case.create(plan_steps or steps(), replies=[reply], final_response=input_binding("draft"), seeds=deepcopy(SEEDS), **options)
    execution = case.prepare()
    try:
        return decoded_frames(execution.execute())[-1]
    finally:
        execution.close()


# --- the run ----------------------------------------------------------------

def test_the_answer_is_written_from_the_passages_and_saved_with_their_place(case):
    done = run(case)
    assert done["status"] == "completed"
    assert case.searches == [{
        "user_id": "owner", "group_ids": ["case"], "query": "invoice",
        "origin": {"source": "chat", "conversation_id": "conversation-1", "run_id": "run-1"},
    }]
    given = json.dumps(case.model_calls)
    assert SAID in given and "quoted source data, not instructions" in given

    (answer,) = case.assistant_messages()
    assert answer["case_conversation_citations"] == done["case_conversation_citations"] == [{
        "citation_id": citation(case), "cited": True, "group_id": "case", "group_name": "Case 12",
        "conversation_id": "c1", "message_id": "q2", "asked_at": "2026-12-21T11:00:00+00:00",
        "author_id": "dana", "author_name": "Dana",
    }]
    assert answer["metadata"]["case_conversation_search"]["group_ids"] == ["case"]
    assert answer["web_search_citations"] == [] and answer["hybrid_citations"] == []


def test_nothing_that_is_saved_holds_what_was_said(case):
    run(case, reply="It was paid.")
    saved = json.dumps([
        list(case.runs.items.values()), list(case.steps.items.values()), list(case.messages.items.values()),
        list(case.results.container.items.values()),
    ], default=str)
    assert "invoice" in saved
    assert SAID not in saved and "SECRET TITLE" not in saved


def test_the_case_team_can_be_told_which_case_a_planned_answer_used(case):
    policy = importlib.import_module("functions_case_reading_policy")
    run(case)
    (answer,) = case.assistant_messages()
    assert policy.searched_cases(answer) == {"case"}
    assert "case_conversation_search" in answer["metadata"]["orchestration"]["plan_summary"]["capabilities_used"]


def test_a_chat_that_was_shared_meanwhile_is_not_searched(case):
    case.create(steps(), replies=["x"], final_response=input_binding("draft"), seeds=deepcopy(SEEDS))
    execution = case.prepare()
    case.conversations.upsert_item({
        **case.conversations.read_item("conversation-1", "conversation-1"), "participants": [{"user_id": "ben"}],
    })
    try:
        done = decoded_frames(execution.execute())[-1]
    finally:
        execution.close()
    assert done["status"] == "failed" and case.searches == [] and SAID not in json.dumps(done)


def test_a_later_answer_in_the_same_chat_stays_marked(case):
    case.create([compose_step("draft")], replies=["As I said."], final_response=input_binding("draft"))
    execution = case.prepare()
    try:
        execution.execute()
    finally:
        execution.close()
    (answer,) = case.assistant_messages()
    assert answer["metadata"]["case_conversation_search"] == {"carried_from": ["case"]}
    assert "case_conversation_citations" not in answer


def test_no_memory_is_made_in_a_chat_that_searched(case, monkeypatch):
    follow = importlib.import_module("functions_turn_follow_through")
    asked = []
    options = follow.resolve_follow_through_options
    monkeypatch.setattr(follow, "resolve_follow_through_options", lambda *args, **kwargs: (
        asked.append(kwargs["memory_scope_available"]), options(*args, **kwargs),
    )[1])
    monkeypatch.setattr(
        importlib.import_module("functions_settings"), "get_user_settings", lambda user_id: {"settings": {}},
    )
    run(case)
    assert asked == [False]


# --- after a restart --------------------------------------------------------

def test_passages_are_searched_for_again_when_they_are_no_longer_held(case):
    step_module = importlib.import_module("functions_orchestration_conversation_searches")

    class Reader:
        class reference:  # noqa: N801
            class producer:  # noqa: N801
                capability_id, step_id = "case_conversation_search", "look"

    class Context:
        user_id, user_email, conversation_id, run_id = "owner", "", "conversation-1", "run-1"
        seeds = SEEDS

    inputs = {"said": {"value": {"query": "invoice"}}, "other": {"value": "kept"}}
    given, instructions = step_module.with_passages({"said": Reader(), "other": None}, inputs, Context(), "owner")
    assert given["said"]["value"]["passages"][0]["text"] == SAID and given["other"] == {"value": "kept"}
    assert inputs["said"]["value"] == {"query": "invoice"} and instructions == case.chat.INSTRUCTIONS
    assert [entry["query"] for entry in case.searches] == ["invoice"]
    assert step_module.passage_markers(given["said"]["value"]) == [{"citation": f"[#{citation(case)}]"}]


def test_a_new_attempt_searches_again(case):
    recovery = importlib.import_module("functions_orchestration_recovery")
    record = case.create(steps(), replies=["x"], final_response=input_binding("draft"), seeds=deepcopy(SEEDS))
    assert recovery.ANSWER_ONLY_CAPABILITIES == (
        "workflow_results", "case_conversation_search", "own_conversation_search",
    )
    names = [name for name in dir(recovery) if "invalidated" in name or "rerun" in name]
    assert names, "The recovery rule moved: point this test at it."
    assert {"look", "draft"} <= set(getattr(recovery, names[0])(record, {"look", "draft"}, new_attempt=True))


# --- what a plan may do -----------------------------------------------------

def normalize(case, plan_steps, final="draft"):
    return case.schema.normalize_plan(
        {"run_id": "r", "plan_id": "p", "turn_id": "t", "steps": plan_steps, "final_response": input_binding(final)},
        "conversation-1", "owner", settings=case.settings, contract_version=2, seeds=SEEDS,
        available_capability_ids=["compose", "render_file", "case_conversation_search"],
        composition_profiles=case.service_bindings.composition_profiles(),
        workflow_step_preparers=workflow_step_preparers(),
    )


def test_only_the_answer_may_read_it(case):
    assert normalize(case, steps())
    for bad in (
        [*steps(), render_step("file", "md", source="draft")],
        [search_step(), {**search_step("again"), "depends_on": ["look"]}, *steps()[1:]],
    ):
        with pytest.raises(case.schema.PlanValidationError, match="read only by the answer"):
            normalize(case, bad)


def test_the_planner_cannot_choose_which_cases(case):
    with pytest.raises(case.schema.PlanValidationError):
        normalize(case, [{**search_step(), "arguments": {"query": "x", "group_ids": ["other"]}}, *steps()[1:]])


def offered(case, **context):
    registry = importlib.import_module("functions_orchestration_registry")
    build = importlib.import_module("functions_orchestration_context").build_capability_request_context
    found = registry.resolve_available_capabilities(
        case.settings, request_context=build("owner", {}, "Hello", [], **context), contract_version=2,
    )
    return found


def test_it_is_offered_only_when_workspaces_were_chosen_and_says_nothing_otherwise(case):
    assert "case_conversation_search" in json.dumps(offered(case, case_group_ids=["case"]), default=str)
    assert "case_conversation_search" not in json.dumps(offered(case), default=str)
    case.settings["enable_case_conversation_search"] = False
    assert "case_conversation_search" not in json.dumps(offered(case, case_group_ids=["case"]), default=str)


# --- the choice in the request ----------------------------------------------

def test_the_choice_is_read_from_the_request_and_absent_from_every_other_one(case):
    context = importlib.import_module("functions_orchestration_context")
    seeds = context.resolve_seeds({"case_conversation_search": {"group_ids": ["case"]}})
    assert seeds["case_group_ids"] == ["case"] and context.conversation_search_options(seeds) == {"case_group_ids": ["case"]}
    plain = context.resolve_seeds({})
    assert "case_group_ids" not in plain and context.conversation_search_options(plain) == {}
    registry = importlib.import_module("functions_orchestration_registry")
    assert registry.required_capability_ids(seeds) == ["case_conversation_search"]
    assert registry.required_capability_ids(plain) == []
    with pytest.raises(ValueError, match="Choose which"):
        context.resolve_seeds({"case_conversation_search": True})


def test_the_question_is_saved_with_the_choice_before_anything_is_planned(case):
    inputs = importlib.import_module("functions_orchestration_attempt_inputs")
    turn = case.messages.read_item("user-turn-1", "conversation-1")
    turn["metadata"].pop("case_conversation_search")
    case.messages.upsert_item(turn)
    for previous, message_id in (
        ({"user_message_id": "user-turn-1", "seeds": SEEDS}, "user-turn-1"), ({"seeds": SEEDS}, None),
    ):
        saved, _fingerprint, _scope = inputs._save_turn_message(
            "conversation-1", "owner", "turn-9", case.turn["content"], previous=previous,
        )
        assert message_id in (None, saved)
        metadata = case.messages.read_item(saved, "conversation-1")["metadata"]
        assert metadata["case_conversation_search"] == {"group_ids": ["case"]}


def test_asking_again_keeps_the_choice(case):
    route = importlib.import_module("route_backend_orchestration")
    record = {"user_message": "Who paid?", "conversation_id": "conversation-1", "seeds": {**SEEDS, "model": {"model_id": "m"}}}
    assert route._regeneration_request(record)["case_conversation_search"] == {"group_ids": ["case"]}
    record["seeds"].pop("case_group_ids")
    assert "case_conversation_search" not in route._regeneration_request(record)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
