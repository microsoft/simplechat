#!/usr/bin/env python3
# test_workflow_revise_saved_turns.py
"""
Functional test: run 26's saved turns, replayed through plan validation and the proposal step.
Version: 1.0.326
Implemented in: 1.0.326

This test ensures that the two run 26 cases that ask to change a workflow get the outcome each
should, from the typed facts alone. The fixtures keep the saved turns' shape with their ids,
names and text replaced:

- WF-10: turn 1 proposed a manual workflow of two tasks (an agent task, then a default-model
  summary) and the user accepted it, enabled. Turn 2 asked to add a first task that reads the
  current readings. The saved turn 2 planned no proposal; with this change its conversation
  facts mark the accepted entry revisable, the real plan validation accepts a
  ``workflow_propose`` step that ``revises`` it with the whole three-task blueprint, and the
  proposal step describes a revision of that workflow: no per-user cap, the new first task marked
  changed and the two kept tasks not, nothing created.
- FAA-10: a long-standing saved workflow this conversation never proposed. Its turns have no
  ``conversation_proposals`` entry, so a ``revises`` relation names nothing and is refused; the
  editor pointer stays the answer.
"""

import importlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS,
    OWNER,
    PERSONAL_AGENT_ID,
    _build,
    _global_agents,
    _personal_agents,
    wf,
)
from test_orchestration_workflow_propose_capability import ANSWER, _handle, _normalize, _propose, _rejection, _step
from test_support.versioning import assert_app_version_at_least


ZONE = "America/New_York"
HANDLE = "proposal-orbit-review-1a2b3c"
WORKFLOW_ID = "00000000-0000-4000-8000-000000000026"
ROOT_PROPOSAL = "00000000-0000-4000-8000-000000000001"
REVISION = "a" * 64
REVIEW = "Review the latest completed contact readings and battery values."
SUMMARY = "Prepare a short summary for the engineer on duty."
CURRENT = "Read the current readings before anything else."


def test_version_includes_chat_revisions():
    assert_app_version_at_least("1.0.326")


def _turn_one(planning):
    """WF-10 turn 1 as accepted: manual, an agent task, then a default-model summary."""
    agent = _handle(planning, "agents", "Mail helper")
    return {
        "name": "Orbit review",
        "trigger": {"type": "manual"},
        "tasks": [
            {"title": "Review readings", "instructions": REVIEW, "runner": {"type": "agent", "agent_ref": agent}},
            {"title": "Prepare summary", "instructions": SUMMARY, "runner": {"type": "model"}},
        ],
        "run_as": "self",
    }


def _turn_two(planning):
    """WF-10 turn 2's request: a first task that reads the current readings, the rest kept."""
    blueprint = _turn_one(planning)
    agent = _handle(planning, "agents", "Mail helper")
    blueprint["tasks"].insert(
        0, {"title": "Read current readings", "instructions": CURRENT, "runner": {"type": "agent", "agent_ref": agent}},
    )
    return blueprint


def _facts(ow, planning, blueprint, *, revisable):
    """The facts turn 2 was given: the accepted turn 1 proposal, as conversation_proposal_facts lists it."""
    agents = {_handle(planning, "agents", "Mail helper"): {"id": PERSONAL_AGENT_ID, "name": "mail_helper", "is_global": False}}
    record = {"run_id": "run-1", "proposal_id": ROOT_PROPOSAL, "state": "created_enabled"}
    if revisable:
        record.update({"revisable": True, "revision_target": {
            "workflow_id": WORKFLOW_ID, "root_proposal_id": ROOT_PROPOSAL, "base_proposal_id": ROOT_PROPOSAL,
            "definition_revision": REVISION,
            "task_keys": [ow.revision_task_key(task, {"agents": agents}) for task in blueprint["tasks"]],
            "trigger_key": ow.canonical_digest(blueprint["trigger"]),
        }})
    entry = {
        "handle": HANDLE, "name": blueprint["name"], "state": "created_enabled", "turn_index": 1,
        "trigger": deepcopy(blueprint["trigger"]), "task_count": len(blueprint["tasks"]), "revisable": revisable,
        "blueprint": deepcopy(blueprint),
    }
    return {"entries": [entry], "handles": {HANDLE: record}}


def _with_facts(planning, facts):
    return {**deepcopy(planning), "conversation_proposals": facts}


def _revise_step(planning):
    return _propose(
        _turn_two(planning), task_actions=[["email"], ["email"], []],
        **{"arguments": {
            "blueprint": _turn_two(planning), "task_actions": [["email"], ["email"], []],
            "relation": {"kind": "revises", "proposal": HANDLE},
        }},
    )


def test_wf10_turn_two_revises_the_workflow_turn_one_created(modules, wf, monkeypatch):  # noqa: F811
    schema = importlib.import_module("functions_orchestration_schema")
    ow = importlib.import_module("functions_orchestration_workflows")
    personal = importlib.import_module("functions_personal_workflows")
    monkeypatch.setattr(personal, "get_personal_agents", lambda user_id: _personal_agents())
    monkeypatch.setattr(personal, "get_global_agents", _global_agents)
    base = _build(wf, [])
    planning = _with_facts(base, _facts(ow, base, _turn_one(base), revisable=True))

    # The real plan validation holds the relation to the revisable entry.
    plan = _normalize(schema, planning, [ANSWER, _revise_step(base)])
    step = _step(plan, "propose")
    assert step["arguments"]["relation"] == {"kind": "revises", "proposal": HANDLE}
    assert len(step["arguments"]["blueprint"]["tasks"]) == 3
    # Without a relation it is asked for, and "replaces" cannot name an accepted workflow.
    missing = _propose(_turn_two(base), task_actions=[["email"], ["email"], []])
    assert _rejection(schema, planning, [ANSWER, missing]).rule == "workflow_relation_required"
    replaces = deepcopy(_revise_step(base))
    replaces["arguments"]["relation"]["kind"] = "replaces"
    assert _rejection(schema, planning, [ANSWER, replaces]).rule == "workflow_relation_invalid"

    # The proposal step describes a revision of that workflow and creates nothing.
    context = SimpleNamespace(
        workflow_planning=planning, time_zone=ZONE, user_email="owner@example.com", user_roles=["User"],
    )
    producer = SimpleNamespace(run_id="run-2", step_id="propose", conversation_id="conversation-1")
    created = []
    monkeypatch.setattr(personal, "create_personal_workflow_if_absent", lambda *a, **k: created.append(a))
    from datetime import datetime, timezone

    sidecar, _card = ow.build_workflow_proposal(
        step, context, settings=deepcopy(AGENT_SETTINGS) | {"enable_chat_orchestration_workflows": True,
                                                            "allow_user_workflows": True,
                                                            "require_member_of_workflow_user": False},
        user_id=OWNER, producer=producer, created_at=datetime(2026, 12, 19, 19, 1, tzinfo=timezone.utc),
    )
    assert (sidecar["status"], sidecar["reason"]) == ("ready", None), sidecar["error_codes"]
    assert sidecar["revises"] == {
        "workflow_id": WORKFLOW_ID, "root_proposal_id": ROOT_PROPOSAL, "base_proposal_id": ROOT_PROPOSAL,
        "definition_revision": REVISION,
    }
    assert [task["changed"] for task in sidecar["summary"]["tasks"]] == [True, False, False]
    assert sidecar["summary"]["revision"] == {"trigger_changed": False, "removed_tasks": 0}
    assert sidecar["similar_workflows"] == [] and created == []


def test_wf10_after_an_editor_edit_keeps_the_editor_pointer(modules, wf):  # noqa: F811
    schema = importlib.import_module("functions_orchestration_schema")
    ow = importlib.import_module("functions_orchestration_workflows")
    base = _build(wf, [])
    planning = _with_facts(base, _facts(ow, base, _turn_one(base), revisable=False))
    rejection = _rejection(schema, planning, [ANSWER, _revise_step(base)])
    assert rejection.rule == "workflow_relation_invalid" and "workflow editor" in str(rejection)


def test_faa10_a_saved_workflow_this_conversation_never_proposed_cannot_be_revised(modules, wf):  # noqa: F811
    schema = importlib.import_module("functions_orchestration_schema")
    base = _build(wf, [])
    assert "conversation_proposals" not in base
    rejection = _rejection(schema, base, [ANSWER, _revise_step(base)])
    assert rejection.rule == "workflow_relation_invalid" and "workflow editor" in str(rejection)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
