#!/usr/bin/env python3
# test_orchestration_own_conversations.py
"""
Functional test for searching a person's own chats as a step of a plan.
Version: 1.0.494
Implemented in: 1.0.495

This test ensures that a plan is offered the search only when the person chose chats for the request; that the
choice survives planning, retries and regeneration; that only the answer may read what was found; that no saved
run, step or result holds what was said; and that the saved answer says whether it can hold what other people
wrote, also when that can't be told any more. It runs the real harness, with the search and the model replaced.
"""

import importlib
import json
import os
import sys
from copy import deepcopy

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_harness_execution import harness, initialized_application  # noqa: E402,F401
from test_support.orchestration_harness_execution import compose_step, decoded_frames, input_binding, render_step  # noqa: E402
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402

SAID = "Ben said the contract ends in June"
CHOICE = {"all": True, "group_ids": [], "conversation_ids": []}
SEEDS = {"own_chats": CHOICE}
FOUND = {
    "results": [{
        "conversation_id": "s1", "message_id": "q2", "title": "SECRET TITLE", "text": SAID,
        "asked_at": "2026-12-21T11:00:00+00:00", "author_name": "Ben", "shared": True, "others_wrote": True,
    }],
    "conversations": 3, "not_searchable_yet": 0, "refused_group_ids": [], "unavailable_count": 0, "incomplete": False,
}


def search_step(step_id="look", query="contract"):
    return {"step_id": step_id, "capability_id": "own_conversation_search", "arguments": {"query": query}}


def steps():
    return [search_step(), compose_step("draft", inputs={"said": {
        "binding": input_binding("look", "result"), "allow_partial": False,
    }})]


@pytest.fixture
def own(harness, monkeypatch):  # noqa: F811
    answers, search = (importlib.import_module(name) for name in ("functions_own_chat_answers", "functions_own_chat_search"))
    harness.settings["enable_own_conversation_search"] = True
    monkeypatch.setattr(search, "get_settings", lambda: deepcopy(harness.settings))
    monkeypatch.setattr(importlib.import_module("functions_own_chat_index"), "AzureOwnChatIndex", lambda: "index")
    harness.searches, harness.found = [], deepcopy(FOUND)

    def search_own_chats(user_id, choice, query, *, index, leave_out=None, **_values):
        harness.searches.append((user_id, choice.as_use()["own_conversation_search"], query, leave_out))
        return deepcopy(harness.found)

    monkeypatch.setattr(answers, "search_own_chats", search_own_chats)
    query_items = harness.messages.query_items

    def marked(*args, **kwargs):
        """The stand-in's messages, with the conditions on what a message says about a search applied."""
        rows = list(query_items(*args, **kwargs))
        text = kwargs.get("query") or (args[0] if args else "")
        for name in ("case_conversation_search", "own_conversation_search"):
            if f"IS_DEFINED(c.metadata.{name})" in text:
                fields = {name, "conversation_references"} if "OR IS_DEFINED" in text else {name}
                rows = [row for row in rows if fields & set(row.get("metadata") or {})]
        return rows

    monkeypatch.setattr(harness.messages, "query_items", marked)
    harness.answers = answers
    return harness


def citation(own):
    return own.answers._citation_id(FOUND["results"][0])


def run(own, plan_steps=None, reply=None, seeds=None, before=None):
    reply = reply or f"It ends in June [#{citation(own)}]."
    own.create(plan_steps or steps(), replies=[reply], final_response=input_binding("draft"), seeds=deepcopy(seeds or SEEDS))
    execution = own.prepare()
    if before:
        before()
    try:
        return decoded_frames(execution.execute())[-1]
    finally:
        execution.close()


# --- the run ----------------------------------------------------------------

def test_the_answer_is_written_from_the_passages_and_saved_with_their_place(own):
    done = run(own)
    assert done["status"] == "completed"
    assert own.searches == [("owner", CHOICE, "contract", "conversation-1")]
    assert SAID in json.dumps(own.model_calls)
    (answer,) = own.assistant_messages()
    assert answer["own_conversation_citations"] == done["own_conversation_citations"] == [{
        "citation_id": citation(own), "cited": True, "conversation_id": "s1", "message_id": "q2",
        "asked_at": "2026-12-21T11:00:00+00:00", "shared": True,
    }]
    use = answer["metadata"]["own_conversation_search"]
    assert use["all"] is True and use["from_shared_chats"] is True and use["result_count"] == 1
    assert "case_conversation_search" not in answer["metadata"] and "case_conversation_citations" not in answer


def test_nothing_that_is_saved_holds_what_was_said(own):
    run(own, reply="In June.")
    saved = json.dumps([
        list(own.runs.items.values()), list(own.steps.items.values()), list(own.messages.items.values()),
        list(own.results.container.items.values()),
    ], default=str)
    assert "contract" in saved and SAID not in saved and "SECRET TITLE" not in saved


def test_an_answer_from_ones_own_words_says_so(own):
    own.found["results"][0].update(shared=False, others_wrote=False)
    run(own)
    (answer,) = own.assistant_messages()
    assert answer["metadata"]["own_conversation_search"]["from_shared_chats"] is False


def test_a_chat_that_was_shared_meanwhile_is_not_searched(own):
    done = run(own, before=lambda: own.conversations.upsert_item({
        **own.conversations.read_item("conversation-1", "conversation-1"), "participants": [{"user_id": "ben"}],
    }))
    assert done["status"] == "failed" and own.searches == [] and SAID not in json.dumps(done)


def test_an_answer_from_a_chat_used_as_a_reference_is_marked_when_that_one_used_shared_chats(own):
    for message_id, conversation_id in (("r1", "ref-shared"), ("r2", "ref-plain")):
        own.messages.upsert_item({
            "id": message_id, "conversation_id": conversation_id, "role": "assistant", "content": "x",
            "metadata": {"own_conversation_search": {**CHOICE, "from_shared_chats": conversation_id == "ref-shared"}},
        })
    searches = importlib.import_module("functions_orchestration_conversation_searches")
    for reference, expected in (("ref-shared", True), ("ref-plain", False)):
        seeds = {"conversation_references": [{"kind": "conversation", "id": reference}]}
        answer = searches.mark_answer(
            {"conversation_id": "conversation-1", "role": "assistant"}, {"steps": []}, seeds, None, lambda _reference: None,
        )
        assert bool((answer.get("metadata") or {}).get("own_conversation_search")) is expected
        assert searches.repeats_what_others_said("conversation-1", {"steps": []}, seeds, None, None) is expected


@pytest.mark.parametrize("value, expected", [
    ({"references": [{"id": "x", "from_shared_chats": True}]}, True), ({"references": [{"id": "x"}]}, False),
    ({"conversations": [{"id": "x", "from_shared_chats": True}]}, True), ({"use": {}, "citations": []}, True),
])
def test_what_an_older_step_read_counts_too(own, value, expected):
    searches = importlib.import_module("functions_orchestration_conversation_searches")
    reference = type("Reference", (), {"output_name": "result"})()
    context = type("Context", (), {"task_results": {"old": type("Task", (), {"outputs": [reference]})()}})()
    plan = {"steps": [{"step_id": "old", "capability_id": "conversation_read"}]}
    answer = searches.mark_answer({"conversation_id": "conversation-1", "role": "assistant"}, plan, {}, context, lambda _ref: value)
    assert bool((answer.get("metadata") or {}).get("own_conversation_search")) is expected


@pytest.mark.parametrize("others_wrote", [True, False])
def test_a_memory_is_made_only_from_ones_own_words(own, monkeypatch, others_wrote):
    follow = importlib.import_module("functions_turn_follow_through")
    execution = importlib.import_module("functions_orchestration_execution")
    asked, options = [], follow.resolve_follow_through_options
    monkeypatch.setattr(follow, "resolve_follow_through_options", lambda *args, **kwargs: (
        asked.append(kwargs["memory_scope_available"]), options(*args, **kwargs),
    )[1])
    monkeypatch.setattr(importlib.import_module("functions_settings"), "get_user_settings", lambda _user_id: {"settings": {}})
    follow_through = execution.HarnessExecution._follow_through

    def scoped(self, *args, **kwargs):
        self.context.memory_context = {
            **(self.context.memory_context or {}), "status": "ready", "scope": {"id": "owner"}, "audience": {"kind": "personal"},
        }
        return follow_through(self, *args, **kwargs)

    monkeypatch.setattr(execution.HarnessExecution, "_follow_through", scoped)
    own.found["results"][0].update(shared=others_wrote, others_wrote=others_wrote)
    run(own)
    assert asked == [not others_wrote]


# --- after a restart --------------------------------------------------------

def test_passages_are_searched_for_again_when_they_are_no_longer_held(own):
    step_module = importlib.import_module("functions_orchestration_conversation_searches")

    class Reader:
        class reference:  # noqa: N801
            class producer:  # noqa: N801
                capability_id, step_id = "own_conversation_search", "look"

    class Context:
        user_id, user_email, conversation_id, run_id, seeds = "owner", "", "conversation-1", "run-1", SEEDS

    inputs = {"said": {"value": {"query": "contract"}}, "other": {"value": "kept"}}
    given, instructions = step_module.with_passages({"said": Reader(), "other": None}, inputs, Context(), "owner")
    assert given["said"]["value"]["passages"][0]["text"] == SAID and given["other"] == {"value": "kept"}
    assert inputs["said"]["value"] == {"query": "contract"} and instructions == own.answers.INSTRUCTIONS
    assert step_module.passage_markers(given["said"]["value"]) == [{"citation": f"[#{citation(own)}]"}]


def test_what_cannot_be_told_after_a_restart_counts_as_from_a_shared_chat(own):
    searches = importlib.import_module("functions_orchestration_conversation_searches")
    plan, context = {"steps": [search_step()]}, type("Context", (), {"task_results": {}})()
    assert searches.repeats_what_others_said("conversation-1", plan, SEEDS, context, lambda _reference: {}) is True
    answer = searches.mark_answer(
        {"conversation_id": "conversation-1", "role": "assistant", "content": "x"}, plan, SEEDS, context, lambda _reference: {},
    )
    assert answer["metadata"]["own_conversation_search"]["from_shared_chats"] is True


def test_a_new_attempt_searches_again(own):
    recovery = importlib.import_module("functions_orchestration_recovery")
    record = own.create(steps(), replies=["x"], final_response=input_binding("draft"), seeds=deepcopy(SEEDS))
    assert {"look", "draft"} <= set(recovery._reuse_invalidated_by_rerun(record, {"look", "draft"}, new_attempt=True))


# --- what a plan may do, and the choice in the request ------------------------

def normalize(own, plan_steps):
    return own.schema.normalize_plan(
        {"run_id": "r", "plan_id": "p", "turn_id": "t", "steps": plan_steps, "final_response": input_binding("draft")},
        "conversation-1", "owner", settings=own.settings, contract_version=2, seeds=SEEDS,
        available_capability_ids=["compose", "render_file", "own_conversation_search"],
        composition_profiles=own.service_bindings.composition_profiles(),
        workflow_step_preparers=workflow_step_preparers(),
    )


def test_only_the_answer_may_read_it_and_the_planner_cannot_choose_which_chats(own):
    assert normalize(own, steps())
    for bad in (
        [*steps(), render_step("file", "md", source="draft")],
        [search_step(), {**search_step("again"), "depends_on": ["look"]}, *steps()[1:]],
    ):
        with pytest.raises(own.schema.PlanValidationError, match="read only by the answer"):
            normalize(own, bad)
    with pytest.raises(own.schema.PlanValidationError):
        normalize(own, [{**search_step(), "arguments": {"query": "x", "conversation_ids": ["s1"]}}, *steps()[1:]])


def test_it_is_offered_only_when_chats_were_chosen_and_says_nothing_otherwise(own):
    registry = importlib.import_module("functions_orchestration_registry")
    build = importlib.import_module("functions_orchestration_context").build_capability_request_context

    def offered(**context):
        return json.dumps(registry.resolve_available_capabilities(
            own.settings, request_context=build("owner", {}, "Hello", [], **context), contract_version=2,
        ), default=str)

    assert "own_conversation_search" in offered(own_chats=CHOICE) and "own_conversation_search" not in offered()
    own.settings["enable_own_conversation_search"] = False
    assert "own_conversation_search" not in offered(own_chats=CHOICE)


def test_the_choice_is_read_from_the_request_and_absent_from_every_other_one(own):
    context = importlib.import_module("functions_orchestration_context")
    registry = importlib.import_module("functions_orchestration_registry")
    seeds = context.resolve_seeds({"own_conversation_search": {"all": True}})
    assert seeds["own_chats"] == CHOICE and context.conversation_search_options(seeds) == {"own_chats": CHOICE}
    assert registry.required_capability_ids(seeds) == ["own_conversation_search"]
    plain = context.resolve_seeds({})
    assert "own_chats" not in plain and context.conversation_search_options(plain) == {}
    both = context.resolve_seeds({"own_conversation_search": {"all": True}, "case_conversation_search": {"group_ids": ["case"]}})
    assert registry.required_capability_ids(both) == ["case_conversation_search", "own_conversation_search"]


def test_the_question_is_saved_with_the_choice_and_asking_again_keeps_it(own):
    inputs, route = (importlib.import_module(name) for name in (
        "functions_orchestration_attempt_inputs", "route_backend_orchestration",
    ))
    for previous in ({"user_message_id": "user-turn-1", "seeds": SEEDS}, {"seeds": SEEDS}):
        saved, _fingerprint, _scope = inputs._save_turn_message(
            "conversation-1", "owner", "turn-9", own.turn["content"], previous=previous,
        )
        assert own.messages.read_item(saved, "conversation-1")["metadata"]["own_conversation_search"] == CHOICE
    record = {"user_message": "When?", "conversation_id": "conversation-1", "seeds": {**SEEDS, "model": {"model_id": "m"}}}
    assert route._regeneration_request(record)["own_conversation_search"] == CHOICE


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
