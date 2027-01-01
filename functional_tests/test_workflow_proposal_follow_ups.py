#!/usr/bin/env python3
# test_workflow_proposal_follow_ups.py
"""
Functional test for workflow proposal follow-ups in one conversation.
Version: 1.0.179
Implemented in: 1.0.179

This test ensures that a follow-up turn knows the conversation's earlier proposals and says how a
new proposal relates to them (run 22, OIG-10 turn 2 made a second proposal and both were accepted,
leaving two saved workflows):

- ``conversation_proposal_facts`` lists the latest proposals of earlier turns with the card's own
  states, the newest open or accepted one with its blueprint, and never the current turn's;
- while one is pending or accepted, a ``workflow_propose`` step must carry ``relation``
  (``workflow_relation_required``), and ``replaces`` may name only a pending proposal;
- a ready proposal that replaces one marks it ``replaced``: its card offers nothing, and accept and
  deny answer ``proposal_replaced``; a proposal the user already decided is never replaced;
- the planner sees the entries, never the server-side handle map, and the route adds the facts
  only while workflow proposals are on.

Real modules are imported offline, with in-memory stores.
"""

import importlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_proposal_routes import (  # noqa: F401
    BLUEPRINT, CONVERSATION, OWNER, READY_PLANNING, RUN, SECOND, STEP, accept, decision, deny, h, login, only,
    seed_run,
)
from test_support.versioning import assert_app_version_at_least


TURN_ONE = "turn-1"
TURN_TWO = "turn-2"


def test_version_includes_proposal_follow_ups():
    assert_app_version_at_least("1.0.179")


def _facts(h, turn_id=TURN_TWO):
    runs = [record for record in h.runs.items.values()]
    return h.proposals.conversation_proposal_facts(runs, user_id=OWNER, turn_id=turn_id)


def _planning(facts, **extra):
    return {**deepcopy(READY_PLANNING), "conversation_proposals": facts, **extra}


# ---------------------------------------------------------------------------
# The fact the planner gets
# ---------------------------------------------------------------------------

def test_earlier_pending_proposal_is_listed_with_its_blueprint(h):
    seed_run(h, turn_id=TURN_ONE, turn_index=1)
    facts = _facts(h)
    [entry] = facts["entries"]
    assert entry["state"] == "pending"
    assert entry["name"] == BLUEPRINT["name"]
    assert entry["trigger"] == BLUEPRINT["trigger"]
    assert entry["task_count"] == 1
    assert entry["blueprint"]["tasks"][0]["instructions"] == BLUEPRINT["tasks"][0]["instructions"]
    assert entry["handle"].startswith("proposal-")
    assert facts["handles"][entry["handle"]] == {"run_id": RUN, "proposal_id": h.proposal_id, "state": "pending"}
    # Ids never reach the planner.
    assert h.proposal_id not in str(entry) and RUN not in str(entry)


def test_the_current_turn_is_left_out(h):
    seed_run(h, turn_id=TURN_TWO)
    assert _facts(h, turn_id=TURN_TWO) == {"entries": [], "handles": {}}


def test_projection_carries_entries_only(modules):
    context = importlib.import_module("functions_orchestration_workflow_context")
    facts = {"entries": [{"handle": "proposal-a-123456", "state": "pending"}],
             "handles": {"proposal-a-123456": {"run_id": "run", "proposal_id": "id", "state": "pending"}}}
    projection = context.workflow_planner_projection(_planning(facts))
    assert projection["conversation_proposals"] == facts["entries"]
    assert "run_id" not in str(projection)
    assert "conversation_proposals" not in context.workflow_planner_projection(deepcopy(READY_PLANNING))


def test_registry_accepts_the_relation(modules):
    registry = importlib.import_module("functions_orchestration_registry")
    relation = registry.get_capability("workflow_propose")["inputs"]["properties"]["relation"]
    assert relation["properties"]["kind"]["enum"] == ["replaces", "revises", "new"]
    assert relation["additionalProperties"] is False


# ---------------------------------------------------------------------------
# The relation rule
# ---------------------------------------------------------------------------

def _relation_error(h, relation, facts):
    arguments = {"blueprint": deepcopy(BLUEPRINT)}
    if relation is not None:
        arguments["relation"] = relation
    schema = importlib.import_module("functions_orchestration_schema")
    with pytest.raises(schema.PlanValidationError) as caught:
        h.ow._check_relation(arguments, _planning(facts))
    return caught.value


def test_relation_required_while_a_proposal_is_open(h):
    seed_run(h, turn_id=TURN_ONE)
    facts = _facts(h)
    handle = facts["entries"][0]["handle"]
    assert _relation_error(h, None, facts).rule == "workflow_relation_required"
    assert _relation_error(h, {"kind": "replaces", "proposal": "proposal-unknown"}, facts).rule == (
        "workflow_relation_invalid"
    )
    assert _relation_error(h, {"kind": "new", "proposal": handle}, facts).rule == "workflow_relation_invalid"
    h.ow._check_relation({"relation": {"kind": "replaces", "proposal": handle}}, _planning(facts))
    h.ow._check_relation({"relation": {"kind": "new"}}, _planning(facts))


def test_no_relation_needed_without_open_proposals(h):
    h.ow._check_relation({}, deepcopy(READY_PLANNING))
    seed_run(h, turn_id=TURN_ONE)
    login(h)
    assert deny(h).status_code == 200
    facts = _facts(h)
    assert facts["entries"][0]["state"] == "denied"
    h.ow._check_relation({}, _planning(facts))


# ---------------------------------------------------------------------------
# Replacing
# ---------------------------------------------------------------------------

def test_a_replaced_proposal_offers_nothing(h):
    seed_run(h, turn_id=TURN_ONE)
    facts = _facts(h)
    reference = facts["handles"][facts["entries"][0]["handle"]]
    assert h.proposals.replace_conversation_proposal(
        reference, replaced_by="newer", user_id=OWNER, conversation_id=CONVERSATION,
    ) is True
    assert decision(h)["state"] == "replaced" and decision(h)["replaced_by"] == "newer"
    login(h)
    card = only(h)
    assert card["state"] == "replaced"
    assert not any(card["actions"].values())
    for response in (accept(h, mode="paused"), deny(h)):
        assert response.status_code == 409
        assert response.get_json()["code"] == "proposal_replaced"
    # Later turns see it as replaced, so no relation is needed for it.
    assert _facts(h)["entries"][0]["state"] == "replaced"


def test_a_decided_proposal_is_never_replaced(h):
    seed_run(h, turn_id=TURN_ONE)
    login(h)
    assert deny(h).status_code == 200
    reference = {"run_id": RUN, "proposal_id": h.proposal_id}
    assert h.proposals.replace_conversation_proposal(
        reference, replaced_by="newer", user_id=OWNER, conversation_id=CONVERSATION,
    ) is False
    assert decision(h)["state"] == "denied"


def test_the_step_marks_what_it_replaces_only_when_ready(h):
    seed_run(h, turn_id=TURN_ONE)
    facts = _facts(h)
    handle = facts["entries"][0]["handle"]
    step = {"step_id": STEP, "arguments": {"relation": {"kind": "replaces", "proposal": handle}}}
    context = SimpleNamespace(
        workflow_planning=_planning(facts), conversation_id=CONVERSATION, run_id=SECOND,
    )
    unavailable = {"proposal_id": "newer", "status": "unavailable"}
    assert h.ow._replace_earlier_proposal(step, context, unavailable, user_id=OWNER) is None
    assert decision(h) is None
    ready = {"proposal_id": "newer", "status": "ready"}
    assert h.ow._replace_earlier_proposal(step, context, ready, user_id=OWNER) == h.proposal_id
    assert decision(h)["state"] == "replaced"


# ---------------------------------------------------------------------------
# The route adds the facts
# ---------------------------------------------------------------------------

def test_route_adds_facts_and_the_schedule_answer_for_this_request_only(h):
    seed_run(h, turn_id=TURN_ONE)
    stored = deepcopy(READY_PLANNING)
    answer = {"target": "trigger", "value": {"type": "manual"}}
    planning = h.modules.route._planning_with_turn_facts(
        stored, [{"workflow_schedule": answer}], settings=deepcopy(h.settings),
        retained_runs=list(h.runs.items.values()), user_id=OWNER, conversation_id=CONVERSATION, turn_id=TURN_TWO,
    )
    assert planning["schedule_answer"] == answer
    assert "schedule_answer" not in stored
    assert stored["conversation_proposals"]["entries"][0]["state"] == "pending"
    off = {**deepcopy(h.settings), "enable_chat_orchestration_workflows": False}
    untouched = deepcopy(READY_PLANNING)
    assert h.modules.route._planning_with_turn_facts(
        untouched, [], settings=off, retained_runs=[], user_id=OWNER, conversation_id=CONVERSATION, turn_id=TURN_TWO,
    ) is untouched
    assert "conversation_proposals" not in untouched


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
