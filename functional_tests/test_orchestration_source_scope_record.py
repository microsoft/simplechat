#!/usr/bin/env python3
# test_orchestration_source_scope_record.py
"""
Functional test for the chat's source scope as a server-held record.
Version: 1.0.193
Implemented in: 1.0.193

This test ensures that each orchestrated question saves whether it stated, cleared or said
nothing about its sources; that a turn which says nothing reads the conversation's latest stated
sources, reauthorized through the same admission page-sent sources go through; that the planner
is told the scope and its origin by reference, with no byte budget; that what a plan read never
becomes a selection; and that the source question is asked only when the named turns read
different sources, with candidates.
"""

import importlib
import json
from copy import deepcopy

import pytest

from test_orchestration_source_kind_planning import modules, real_http_harness, source_runtime
from test_support.orchestration_attempt_modules import attempt_modules
from test_support.orchestration_harness_execution import compose_step, input_binding


# Re-export shared fixtures for pytest's name-based discovery.
__all__ = ["modules", "real_http_harness", "source_runtime"]

CONVERSATION = "conversation-1"


def selection(*identifiers):
    return {"version": 1, "mode": "selected", "sources": [
        {"kind": "document", "id": identifier, "scope": {"kind": "personal"}} for identifier in identifiers
    ]}


def frames(response):
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n") if frame.startswith("data:")
    ]


def read_plan(identifiers):
    return {
        "kind": "plan",
        "steps": [
            {"step_id": "read", "capability_id": "document_search", "arguments": {
                "query": "Review the selected documents.", "document_ids": list(identifiers),
            }},
            compose_step("answer", inputs={
                "evidence": {"binding": input_binding("read", "prepared"), "allow_partial": False},
            }),
        ],
        "final_response": input_binding("answer"),
    }


def resolution(message, relationship="new_topic", message_ids=(), requirement=None):
    reply = {
        "relationship": relationship, "resolved_message": message,
        "message_ids": list(message_ids), "requires_retrieval": True, "clarification": "",
    }
    if requirement:
        reply["source_requirement"] = requirement
    return json.dumps(reply)


def post_turn(runtime, turn_id, message, replies, **fields):
    harness = runtime.harness
    harness.model_calls.clear()
    runtime.source_state.reads.clear()
    harness.replies = list(replies)
    body = {
        "conversation_id": CONVERSATION, "turn_id": turn_id, "message": message,
        "approval_mode": "manual", **fields,
    }
    response = runtime.client.post("/api/v2/orchestration/plan", json=body, buffered=True)
    return response, frames(response)


def page_default():
    """What the page sends when no chips are on screen: scope all and the active group."""
    return {"doc_scope": "all", "active_group_ids": [], "selected_document_ids": []}


def question(harness, turn_id):
    planning = importlib.import_module("functions_orchestration_planning")
    return harness.messages.read_item(planning.planning_question_id(CONVERSATION, turn_id), CONVERSATION)


def scope_record(harness, turn_id):
    return question(harness, turn_id)["metadata"]["workspace_search"]["source_scope"]


def planner_context(harness):
    return json.loads(harness.model_calls[-1]["messages"][1]["content"])


def resolver_context(harness):
    return json.loads(harness.model_calls[0]["messages"][1]["content"])


def stated_turn(runtime, identifiers, turn_id="turn-1"):
    message = "Review these documents."
    response, events = post_turn(
        runtime, turn_id, message, [resolution(message), json.dumps(read_plan(identifiers))],
        document_source_selection=selection(*identifiers),
    )
    assert response.status_code == 200 and not any(event.get("error") for event in events), events
    return question(runtime.harness, turn_id)["id"]


def test_request_states_clears_or_says_nothing_from_typed_fields_only(modules):
    context = importlib.import_module("functions_orchestration_context")
    state = context.request_source_scope_state
    assert state(page_default()) == "none"
    assert state({**page_default(), "active_group_ids": ["group-1"]}) == "none"
    assert state({"document_source_selection": selection("a")}) == "stated"
    assert state({"document_source_selection": {"version": 1, "mode": "all", "sources": []}}) == "stated"
    assert state({"public_workspace_selection": "visible"}) == "stated"
    assert state({"selected_document_ids": ["a"]}) == "stated"
    assert state({"tags": ["approved"]}) == "stated"
    assert state({**page_default(), "source_scope": "cleared"}) == "cleared"
    with pytest.raises(context.SourceScopeError):
        state({"source_scope": "cleared", "document_source_selection": selection("a")})
    with pytest.raises(context.SourceScopeError):
        state({"source_scope": "everything"})


def test_the_walk_skips_silent_turns_and_stops_at_cleared_or_unrecorded_ones(modules):
    context = importlib.import_module("functions_orchestration_context")

    def message(identifier, record=None, **search):
        if record is not None:
            search["source_scope"] = record
        return {"id": identifier, "metadata": {"orchestration_turn_id": identifier, "workspace_search": search}}

    stated = context.source_scope_record("stated", request={"document_source_selection": selection("a", "b")})
    silent = context.source_scope_record("none", continued_from="q1")
    cleared = context.source_scope_record("cleared")
    assert context.latest_stated_scope([message("q3", silent), message("q2", silent), message("q1", stated)]) == (
        "q1", {"document_source_selection": selection("a", "b")},
    )
    assert context.latest_stated_scope([message("q3", silent), message("q2", cleared), message("q1", stated)]) is None
    assert context.latest_stated_scope([message("q2", silent), message("q1")]) is None
    classic = {"id": "c1", "metadata": {"workspace_search": {"document_source_selection": selection("c")}}}
    assert context.latest_stated_scope([message("q2", silent), classic]) == (
        "c1", {"document_source_selection": selection("c")},
    )
    effective = context.effective_source_scopes([
        message("q3", silent), message("q2", cleared), message("q1", stated),
    ])
    assert effective == {"q3": {"document_source_selection": selection("a", "b")}, "q2": None,
                         "q1": {"document_source_selection": selection("a", "b")}}


def test_a_plan_s_documents_and_form_answers_are_recorded_as_sources_only_when_stated(modules):
    context = importlib.import_module("functions_orchestration_context")
    # What a plan read is not in the seeds, so it can never be recorded as a selection.
    assert context.source_scope_request({"doc_scope": "all", "active_group_ids": ["group-1"]}) is None
    merged = context.source_scope_request({
        "document_source_selection": selection("a"),
        "elicitation_references": [
            {"kind": "document", "id": "b", "scope": {"kind": "personal", "id": None}},
            {"kind": "document", "id": "a", "scope": {"kind": "personal", "id": None}},
            {"kind": "tag", "id": "approved", "scope": {"kind": "group", "id": "group-1"}},
            {"kind": "chat_attachment", "id": "upload", "scope": {"kind": "chat", "id": CONVERSATION}},
        ],
    })
    assert merged == {"document_source_selection": {"version": 1, "mode": "selected", "sources": [
        *selection("a", "b")["sources"],
        {"kind": "tag", "tag": "approved", "scope": {"kind": "group", "id": "group-1"}},
    ]}}


def test_a_silent_follow_up_reads_the_stated_sources_by_reference(source_runtime, monkeypatch):
    runtime, harness = source_runtime, source_runtime.harness
    identifiers = [f"document-{index}" for index in range(9)]
    first = stated_turn(runtime, identifiers)
    assert scope_record(harness, "turn-1")["state"] == "stated"
    stored = question(harness, "turn-1")["metadata"]["workspace_search"]
    assert stored["document_source_selection"] == selection(*identifiers)

    def no_probe(*args, **kwargs):
        pytest.fail("A continued selection must not be rebuilt by a relevance probe.")

    monkeypatch.setattr(importlib.import_module("functions_search"), "hybrid_search", no_probe)
    message = "Now total the amounts."
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message, "follow_up", [first], "historical_originals"),
        json.dumps(read_plan(identifiers)),
    ], **page_default())
    assert response.status_code == 200 and not any(event.get("error") for event in events), events
    record = scope_record(harness, "turn-2")
    assert record == {"version": 1, "state": "none", "origin": "continued",
                      "continued_from": first}
    assert "document_source_selection" not in question(harness, "turn-2")["metadata"]["workspace_search"]
    projected = planner_context(harness)
    assert [item["document_id"] for item in projected["selected_sources"]] == identifiers
    assert projected["source_scope"] == {
        "state": "none", "origin": "continued", "scope_message_id": first,
        "selection": "selected", "source_count": 9, "document_count": 9,
    }
    entry = projected["earlier_runs"]["runs"][-1]
    assert "requested_sources" not in entry
    assert entry["source_scope"]["scope_message_id"] == first
    assert not any(identifier in json.dumps(entry["source_scope"]) for identifier in identifiers)
    prior = resolver_context(harness)["previous_source_requests"]
    assert prior[-1]["source_scope"]["document_count"] == 9 and "document_ids" not in prior[-1]
    plan = next(event["plan"] for event in events if event.get("type") == "orchestration_plan")
    saved = harness.runs.read_item(plan["run_id"], CONVERSATION)
    assert saved["seeds"]["document_source_selection"] == selection(*identifiers)
    assert saved["seeds"]["source_scope"]["origin"] == "continued"


def test_an_inherited_source_the_person_lost_fails_like_a_page_sent_one(source_runtime):
    runtime, harness = source_runtime, source_runtime.harness
    identifiers = ["document-0", "document-1"]
    stated_turn(runtime, identifiers)
    documents = harness.config.cosmos_user_documents_container
    documents.upsert_item({**documents.read_item("document-1", "document-1"), "user_id": "someone-else"})
    message = "Again, please."
    response, events = post_turn(runtime, "turn-2", message, [], **page_default())
    sent, _ = post_turn(
        runtime, "turn-3", message, [], document_source_selection=selection(*identifiers),
    )
    assert response.status_code == sent.status_code == 403
    assert response.get_json() == sent.get_json()
    assert harness.model_calls == []


def labeled_references(monkeypatch, runtime):
    """Candidates are authorized by the shared reference authorizer, tested on its own."""
    calls = []

    def authorize(references, user_id, conversation_id, settings=None):
        calls.append(deepcopy(references))
        return [{**reference, "label": f"{reference['id']}.csv"} for reference in references]

    monkeypatch.setattr(runtime.context, "resolve_elicitation_references", authorize)
    return calls


def test_cleared_sources_are_not_continued_and_a_reference_back_asks_with_candidates(source_runtime, monkeypatch):
    runtime, harness = source_runtime, source_runtime.harness
    authorized = labeled_references(monkeypatch, runtime)
    identifiers = ["document-0", "document-1", "document-2"]
    first = stated_turn(runtime, identifiers)
    message = "Answer from general knowledge."
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message), json.dumps(read_plan([])),
    ], **page_default(), source_scope="cleared")
    assert response.status_code == 200 and not any(event.get("error") for event in events), events
    assert scope_record(harness, "turn-2") == {"version": 1, "state": "cleared"}
    assert planner_context(harness)["selected_sources"] == []
    message = "Redo the first review on those files."
    response, events = post_turn(runtime, "turn-3", message, [
        resolution(message, "follow_up", [first], "historical_originals"),
    ], **page_default())
    assert scope_record(harness, "turn-3") == {"version": 1, "state": "none"}
    asked = next(event for event in events if event.get("type") == "orchestration_elicitation")
    assert "no longer selected" in asked["elicitation"]["message"]
    candidates = [item["id"] for item in asked["elicitation"]["ui_hints"]["fields"]["source_documents"]["candidates"]]
    assert candidates == identifiers
    assert authorized[-1] == [
        {"kind": "document", "id": identifier, "scope": {"kind": "personal", "id": None}}
        for identifier in identifiers
    ]


def test_one_stated_scope_never_asks_whatever_the_resolver_names(source_runtime):
    runtime, harness = source_runtime, source_runtime.harness
    identifiers = [f"document-{index}" for index in range(5)]
    first = stated_turn(runtime, identifiers)
    names = [first]
    for index, plan_reads in enumerate((["document-0"], ["document-3", "document-4", "document-9"]), start=2):
        message = f"Follow-up {index}."
        response, events = post_turn(runtime, f"turn-{index}", message, [
            resolution(message, "follow_up", names, "historical_originals"),
            json.dumps(read_plan(plan_reads)),
        ], **page_default())
        assert not any(event.get("type") == "orchestration_elicitation" for event in events), events
        names.append(question(harness, f"turn-{index}")["id"])
        assert [item["document_id"] for item in planner_context(harness)["selected_sources"]] == identifiers


def test_two_different_stated_scopes_ask_with_both_sets_as_candidates(source_runtime, monkeypatch):
    runtime, harness = source_runtime, source_runtime.harness
    labeled_references(monkeypatch, runtime)
    first = stated_turn(runtime, ["document-0", "document-1"], "turn-1")
    second = stated_turn(runtime, ["document-2"], "turn-2")
    message = "Compare what both reviews found."
    response, events = post_turn(runtime, "turn-3", message, [
        resolution(message, "follow_up", [first, second],
                   "historical_originals"),
    ], **page_default())
    asked = next(event for event in events if event.get("type") == "orchestration_elicitation")
    assert "more than one earlier source selection" in asked["elicitation"]["message"]
    assert sorted([item["id"] for item in asked["elicitation"]["ui_hints"]["fields"]["source_documents"]["candidates"]]) == [
        "document-0", "document-1", "document-2",
    ]

    # The same set stated twice is one scope: no question.
    third = stated_turn(runtime, ["document-2"], "turn-4")
    message = "Total the second review again."
    response, events = post_turn(runtime, "turn-5", message, [
        resolution(message, "follow_up", [second, third], "historical_originals"),
        json.dumps(read_plan(["document-2"])),
    ], **page_default())
    assert not any(event.get("type") == "orchestration_elicitation" for event in events), events
    assert [item["document_id"] for item in planner_context(harness)["selected_sources"]] == ["document-2"]


def test_a_large_scope_over_many_turns_meets_no_byte_limit(source_runtime):
    runtime, harness = source_runtime, source_runtime.harness
    identifiers = [f"document-{index}" for index in range(100)]
    first = stated_turn(runtime, identifiers)
    names = [first]
    for index in range(2, 7):
        message = f"Follow-up {index}."
        response, events = post_turn(runtime, f"turn-{index}", message, [
            resolution(message, "follow_up", names, "historical_originals"),
            json.dumps(read_plan(identifiers)),
        ], **page_default())
        assert not any(event.get("error") or event.get("type") == "orchestration_elicitation"
                       for event in events), events
        names.append(question(harness, f"turn-{index}")["id"])
    ledger = planner_context(harness)["earlier_runs"]
    assert all(entry["source_scope"]["source_count"] == 100 for entry in ledger["runs"])
    assert len(json.dumps(ledger)) < 16384


def test_a_shared_conversation_turn_inherits_nothing(source_runtime, monkeypatch):
    runtime, harness = source_runtime, source_runtime.harness
    stated_turn(runtime, ["document-0"])
    route = attempt_modules()
    monkeypatch.setattr(route, "is_orchestration_backing", lambda conversation: True)
    monkeypatch.setattr(route, "_mirror_planned_turn", lambda *args, **kwargs: None)
    message = "And now?"
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message), json.dumps(read_plan([])),
    ], **page_default())
    assert response.status_code == 200 and not any(event.get("error") for event in events), events
    assert scope_record(harness, "turn-2") == {"version": 1, "state": "none"}
    assert planner_context(harness)["selected_sources"] == []


@pytest.mark.parametrize("hidden", [
    {"masked": True}, {"is_deleted": True}, {"thread_info": {"active_thread": False}},
])
def test_a_hidden_stated_turn_supplies_no_sources(source_runtime, hidden):
    runtime, harness = source_runtime, source_runtime.harness
    stated_turn(runtime, ["document-0", "document-1"])
    stored = question(harness, "turn-1")
    stored["metadata"] = {**stored["metadata"], **hidden}
    harness.messages.upsert_item(stored)
    message = "And the totals?"
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message), json.dumps(read_plan([])),
    ], **page_default())
    assert response.status_code == 200 and not any(event.get("error") for event in events), events
    assert scope_record(harness, "turn-2") == {"version": 1, "state": "none"}
    assert planner_context(harness)["selected_sources"] == []


def test_a_turn_s_own_selection_wins_and_is_never_questioned(source_runtime, monkeypatch):
    runtime, harness = source_runtime, source_runtime.harness
    labeled_references(monkeypatch, runtime)
    first = stated_turn(runtime, ["document-0", "document-1"])
    message = "Use only this one now."
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message, "follow_up", [first], "historical_originals"),
        json.dumps(read_plan(["document-5"])),
    ], document_source_selection=selection("document-5"))
    assert not any(event.get("type") == "orchestration_elicitation" for event in events), events
    assert scope_record(harness, "turn-2")["state"] == "stated"
    assert [item["document_id"] for item in planner_context(harness)["selected_sources"]] == ["document-5"]


def test_a_conversation_only_follow_up_is_not_questioned_after_sources_were_cleared(
    source_runtime, monkeypatch,
):
    runtime, harness = source_runtime, source_runtime.harness
    labeled_references(monkeypatch, runtime)
    first = stated_turn(runtime, ["document-0"])
    message = "Translate the prior answer into French."
    response, events = post_turn(runtime, "turn-2", message, [
        resolution(message, "follow_up", [first], "conversation_only"),
        json.dumps({"kind": "plan", "steps": [compose_step("answer")], "final_response": input_binding("answer")}),
    ], **page_default(), source_scope="cleared")
    assert not any(event.get("type") == "orchestration_elicitation" for event in events), events
    assert scope_record(harness, "turn-2") == {"version": 1, "state": "cleared"}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
