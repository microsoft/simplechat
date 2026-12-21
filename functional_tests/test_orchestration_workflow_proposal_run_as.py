#!/usr/bin/env python3
# test_orchestration_workflow_proposal_run_as.py
"""
Functional test for the Run as user a proposed workflow is saved with.
Version: 1.0.409
Implemented in: 1.0.409

This test ensures that a workflow proposed in chat runs as the user only when one of its tasks
uses a Microsoft 365 action.

Run 26 (WF-05): the planner wrote ``run_as: self`` on a workflow whose tasks were an agent with no
Microsoft 365 action and the default model. The workflow was saved with a Run as user, and a chat
plan never waits for a workflow with one, so "run it now" could never answer from its result.
"""

import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_orchestration_workflow_planning_context import modules, wf  # noqa: E402, F401
from test_orchestration_workflow_propose_capability import (  # noqa: E402, F401
    _blueprint,
    _handle,
    _propose,
    _normalize,
    _step,
    _task,
    ANSWER,
    ow,
    planning,
    schema,
)

MODEL_TASK = {"title": "Summary", "instructions": "Summarize the figures.", "runner": {"type": "model"}}


def _prepared(schema, planning, tasks, task_actions, run_as="self"):
    blueprint = _blueprint(planning, tasks=tasks, run_as=run_as)
    plan = _normalize(schema, planning, [ANSWER, _propose(blueprint, task_actions=task_actions)])
    return _step(plan, "propose")["arguments"]["blueprint"]


def test_run_as_is_cleared_when_no_task_uses_microsoft_365(schema, planning):  # noqa: F811
    """WF-05's saved proposal: ``run_as: self``, an agent with one non-Microsoft 365 kind, the default model."""
    researcher = _task(_handle(planning, "agents", "Researcher"))
    prepared = _prepared(schema, planning, [researcher, MODEL_TASK], [["mcp"], []])
    assert prepared["run_as"] == "none"


def test_run_as_is_kept_for_a_microsoft_365_agent(schema, planning):  # noqa: F811
    mail = _task(_handle(planning, "agents", "Mail helper"))
    assert _prepared(schema, planning, [mail, MODEL_TASK], [["email"], []])["run_as"] == "self"
    # The agent loads its Microsoft 365 actions whatever task_actions says, so the run still needs it.
    assert _prepared(schema, planning, [mail], [[]])["run_as"] == "self"


@pytest.mark.parametrize("entry, expected", [
    ({"needs_run_as": False}, False), ({"needs_run_as": True}, True), ({}, None), (None, None),
])
def test_an_agent_whose_actions_are_unknown_keeps_its_run_as(ow, planning, entry, expected):  # noqa: F811
    context = deepcopy(planning)
    handle = _handle(context, "agents", "Researcher")
    context["agent_capabilities"][handle] = entry
    assert ow._run_as_need({"tasks": [_task(handle)]}, [[]], context) is expected


def test_a_model_task_that_reads_microsoft_365_needs_it(ow, planning):  # noqa: F811
    assert ow._run_as_need({"tasks": [MODEL_TASK]}, [["email"]], planning) is True
    assert ow._run_as_need({"tasks": [MODEL_TASK]}, [[]], planning) is False


def test_the_saved_workflow_can_be_waited_for():
    from functions_orchestration_workflow_run_wait import QUICK_RUN_REASON_RUN_AS, quick_run_eligibility

    settings = {
        "enable_chat_orchestration": True, "allow_user_workflows": True,
        "enable_chat_orchestration_workflow_runs": True, "enable_chat_workflow_results": True,
        "enable_chat_orchestration_workflow_run_wait": True,
    }
    workflow = {"id": "w", "user_id": "u", "durable_execution": True, "definition_version": 2,
                "tasks": [{"id": "1"}, {"id": "2"}], "m365_run_as_user_id": ""}
    assert quick_run_eligibility(workflow, settings) == (True, None)
    assert quick_run_eligibility({**workflow, "m365_run_as_user_id": "u"}, settings) == (False, QUICK_RUN_REASON_RUN_AS)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
