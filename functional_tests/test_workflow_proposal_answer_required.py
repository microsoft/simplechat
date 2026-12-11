#!/usr/bin/env python3
# test_workflow_proposal_answer_required.py
"""
Functional test for a plan that proposes a workflow selecting an answer.
Version: 1.0.179
Implemented in: 1.0.179

This test ensures that a plan with a ``workflow_propose`` step always selects a compose answer as
``final_response``: the proposal card is shown after the answer, so a plan with only the proposal
step left the turn with no reply (run 22, OIG-10 turn 1). While planning, such a plan is refused
with ``workflow_proposal_answer_required`` and the refusal goes back to the planner; saved plans
revalidate unchanged.

Real modules are imported offline; the plan steps are compiled step dictionaries.
"""

import importlib
from copy import deepcopy

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_support.versioning import assert_app_version_at_least


FINAL = {
    "version": "orchestration-input-binding-v1", "step_id": "answer",
    "output_name": "answer", "existing_result": None,
}


def test_version_includes_the_answer_rule():
    assert_app_version_at_least("1.0.179")


@pytest.fixture
def deliverables(modules):
    return importlib.import_module("functions_orchestration_deliverables")


def _answer_step():
    return {
        "step_id": "answer", "capability_id": "compose",
        "arguments": {"instruction": "Say what is proposed.", "knowledge_basis": "general_knowledge"},
        "inputs": {}, "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }


def _proposal_step():
    return {
        "step_id": "propose", "capability_id": "workflow_propose",
        "arguments": {"blueprint": {"name": "Monthly brief"}},
        "inputs": {}, "outputs": [{"name": "proposal", "kind": "structured-v1"}],
    }


def _deliverable(identifier, kind, description):
    return {"id": identifier, "kind": kind, "requested": "explicit", "description": description, "status": "planned"}


def _availability(deliverables):
    settings = {
        "enable_chat_orchestration": True, "allow_user_workflows": True,
        "enable_chat_orchestration_workflows": True,
    }
    return deliverables.build_deliverable_availability(
        settings, capabilities=[{"id": "compose"}, {"id": "workflow_propose"}], unavailable={}, export_catalog=[],
    )


def test_proposal_without_an_answer_is_refused_while_planning(deliverables):
    """OIG-10 turn 1: the plan had only the proposal step and no final_response."""
    with pytest.raises(deliverables.DeliverableError) as caught:
        deliverables.compile_deliverables(
            [_deliverable("brief", "workflow", "A monthly brief")], [_proposal_step()],
            final_response=None, availability=_availability(deliverables),
        )
    assert caught.value.rule == deliverables.WORKFLOW_PROPOSAL_ANSWER_RULE == "workflow_proposal_answer_required"
    assert "final_response" in str(caught.value)


def test_proposal_with_an_answer_compiles(deliverables):
    compiled = deliverables.compile_deliverables(
        [_deliverable("answer", "answer", "What is proposed."), _deliverable("brief", "workflow", "A monthly brief")],
        [_answer_step(), _proposal_step()], final_response=deepcopy(FINAL),
        availability=_availability(deliverables),
    )
    assert {item["kind"] for item in compiled} >= {"answer", "workflow"}


def test_saved_plans_revalidate_unchanged(deliverables):
    """Without availability (a saved plan), the rule does not apply: plans already run stay readable."""
    deliverables.compile_deliverables(
        [_deliverable("brief", "workflow", "A monthly brief")], [_proposal_step()], final_response=None,
    )


def test_the_refusal_goes_back_to_the_planner(modules):
    planner = importlib.import_module("functions_orchestration_planner")
    assert "always selects an answer" in planner.WORKFLOW_PROPOSAL_INSTRUCTIONS


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
