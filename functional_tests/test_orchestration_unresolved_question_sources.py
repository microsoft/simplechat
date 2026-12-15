# test_orchestration_unresolved_question_sources.py
#!/usr/bin/env python3
"""
Functional test for the sources a plan may use when the request resolver raised a question.
Version: 1.0.247
Implemented in: 1.0.247

The resolver reads the conversation only. When it raises a question instead of resolving the
request, its question goes to the planner, which knows the documents, agents and actions. This
test ensures that such a request reaches the planner with every source allowed, whatever the
resolver said about retrieval, and that a request the resolver did resolve as a change to an
earlier answer still stays inside the conversation.

Uses the production orchestration routes, resolver and planner with scripted model replies.
"""

import json
import sys

import pytest

from test_orchestration_conversation_context import LATEST
from test_orchestration_conversation_context_routes import (
    _compose_only_plan, _install_search, _plan, _planned, _replace_history, _resolution, _run,
    _search_then_answer_plan,
)
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: F401


QUESTION = "In our sample orders, which market segment has the most customers, and how many is that?"


def _planner_payload(harness, index=1):
    return json.loads(harness.model_calls[index]["messages"][1]["content"])


def _unresolved(**overrides):
    return _resolution(**{
        "relationship": "clarification", "resolved_message": QUESTION, "message_ids": [],
        "requires_retrieval": False, "source_requirement": "none",
        "clarification": "Which sample orders do you mean?", **overrides,
    })


@pytest.mark.parametrize("resolver_fields", [
    {"requires_retrieval": False, "source_requirement": "none"},
    {"requires_retrieval": False, "source_requirement": "conversation_only"},
    {"requires_retrieval": False, "source_requirement": "conversation_only", "message_ids": ["u1", "a2"]},
    {"requires_retrieval": True, "source_requirement": "none"},
])
def test_an_unresolved_question_leaves_every_source_to_the_planner(
    real_http_harness, monkeypatch, resolver_fields,
):
    harness = real_http_harness.harness
    _replace_history(harness)
    queries = []
    _install_search(monkeypatch, queries)
    harness.replies = [_unresolved(**resolver_fields), _search_then_answer_plan(QUESTION), "There are 3."]

    plan = _planned(real_http_harness, message_text=QUESTION)

    # The plan that gathers is accepted on the first reply: nothing was refused and asked again.
    assert [step["capability_id"] for step in plan["steps"]] == ["document_search", "compose"]
    assert len(harness.model_calls) == 2
    payload = _planner_payload(harness)
    assert payload["source_policy"] == "retrieval_allowed"
    assert "document_search" in payload["capability_availability"]["available"]
    resolution = payload["request_resolution"]
    assert resolution["open_question"] == "Which sample orders do you mean?"
    # Undecided, as for a request that had nothing to resolve: not the resolver's guess.
    assert resolution["requires_retrieval"] is None
    assert resolution["source_requirement"] == "none"
    # The saved run says the same, so an edit of this plan may gather too.
    stored = harness.runs.read_item(plan["run_id"], "conversation-1")
    assert stored["request_resolution"]["requires_retrieval"] is None

    events = _run(real_http_harness, plan)
    assert not any(event.get("error") for event in events), events
    assert queries


def test_an_unresolved_question_keeps_the_earlier_sources_it_needs(real_http_harness):
    """What the request needs is kept; only a limit on sources is dropped."""
    harness = real_http_harness.harness
    _replace_history(harness)
    harness.replies = [
        _unresolved(source_requirement="historical_originals", message_ids=["u1"]), _compose_only_plan(),
    ]
    _planned(real_http_harness, message_text=QUESTION)
    payload = _planner_payload(harness)
    assert payload["source_policy"] == "retrieval_allowed"
    assert payload["request_resolution"]["source_requirement"] == "historical_originals"


def test_a_resolved_change_to_an_earlier_answer_stays_in_the_conversation(real_http_harness):
    harness = real_http_harness.harness
    _replace_history(harness)
    harness.replies = [
        _resolution(
            resolved_message="Show the last answer as a table.", message_ids=["a2"],
            requires_retrieval=False, source_requirement="conversation_only",
        ),
        _compose_only_plan("Show the last answer as a table."),
    ]
    plan = _planned(real_http_harness, message_text="Put that in a table.")
    assert [step["capability_id"] for step in plan["steps"]] == ["compose"]
    payload = _planner_payload(harness)
    assert payload["source_policy"] == "conversation_only"
    assert payload["request_resolution"]["requires_retrieval"] is False
    assert "document_search" not in payload["capability_availability"]["available"]


def test_the_planner_may_still_ask_the_question(real_http_harness):
    from test_support.resolver_questions import planner_question

    harness = real_http_harness.harness
    _replace_history(harness)
    question = "Which sample orders do you mean?"
    harness.replies = [_unresolved(resolved_message=LATEST), planner_question(question)]
    events = _plan(real_http_harness)
    asked = [event["elicitation"] for event in events if event.get("elicitation")]
    assert asked and asked[0]["message"] == question


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
