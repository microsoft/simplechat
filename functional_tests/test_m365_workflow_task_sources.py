#!/usr/bin/env python3
# test_m365_workflow_task_sources.py
"""
Functional test for workflow tasks that read Microsoft 365 without an agent.
Version: 0.261.556
Implemented in: 0.261.556

This test ensures that a workflow task running on the model can name the Microsoft 365
sources it reads, and that the organization's Enterprise Connection actions serve them:
the task needs no agent. A proposal from chat may put such a task on the default model,
the server writes its sources from task_actions and requires Run as, the draft keeps them,
a save refuses them on an agent task or for a source that is off, the workflow's Microsoft
365 manifests include the switch action, and the model runner loads it.
"""

import importlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import _build, wf  # noqa: F401
from test_orchestration_workflow_propose_capability import (  # noqa: F401
    ANSWER,
    INSTRUCTIONS,
    WEEKLY_TRIGGER,
    _normalize,
    _propose,
    _rejection,
    _step,
    ow,
    schema,
)
from test_support.m365_enterprise import set_m365_source_policy

pytestmark = pytest.mark.m365_enterprise_policy

SWITCH_EMAIL = {
    "id": "email-switch", "name": "m365_email", "type": "m365_email", "is_enabled": True,
    "managed_by": "enterprise_connections",
    "additionalFields": {"m365_capabilities": {"get_my_messages": True, "send_mail": False}},
}


def _model_task(title="Prepare weekly priorities from email"):
    return {"title": title, "instructions": INSTRUCTIONS, "runner": {"type": "model"}}


def _model_blueprint(**changes):
    blueprint = {"name": "Weekly Email Priorities", "trigger": deepcopy(WEEKLY_TRIGGER),
                 "tasks": [_model_task()], "run_as": "self"}
    blueprint.update(deepcopy(changes))
    return blueprint


@pytest.fixture
def email_on(monkeypatch, modules):  # noqa: F811
    set_m365_source_policy(monkeypatch, {"email": {"get_my_messages", "send_mail"}})


@pytest.fixture
def org_planning(wf, email_on):  # noqa: F811
    return _build(wf, [], organization_m365=lambda user_id, policy: [deepcopy(SWITCH_EMAIL)])


def test_the_switch_action_serves_a_task_and_a_source_that_is_off_does_not(email_on):
    enterprise = importlib.import_module("functions_m365_enterprise")
    older = {**SWITCH_EMAIL, "id": "older", "managed_by": None, "created_at": "2025-01-01"}
    assert enterprise.m365_task_source_actions(["email"], [older, SWITCH_EMAIL]) == [SWITCH_EMAIL]
    assert enterprise.m365_source_action("email", [older]) == older, "Without a managed one, the oldest serves."
    with pytest.raises(enterprise.M365SourceNotEnabled):
        enterprise.m365_task_source_actions(["calendar"], [SWITCH_EMAIL])
    with pytest.raises(enterprise.M365SourceNotEnabled):
        enterprise.m365_task_source_actions(["email"], [{**SWITCH_EMAIL, "is_enabled": False}])
    with pytest.raises(ValueError):
        enterprise.normalize_m365_task_sources(["teams"])
    assert enterprise.normalize_m365_task_sources(["spo", "email"]) == ["email", "spo"]


def test_the_planner_is_told_what_the_default_model_can_read(wf, org_planning):  # noqa: F811
    assert org_planning["model_capabilities"]["action_kinds"] == ["email"]
    projection = wf.workflow_planner_projection(org_planning)
    assert projection["default_model"] == {"action_kinds": ["email"]}


def test_with_no_source_on_the_planning_context_is_unchanged(wf, monkeypatch, modules):  # noqa: F811
    set_m365_source_policy(monkeypatch, {})
    planning = _build(wf, [])
    assert "model_capabilities" not in planning
    assert "default_model" not in wf.workflow_planner_projection(planning)


def test_a_model_task_that_reads_email_needs_no_agent(schema, org_planning):  # noqa: F811
    plan = _normalize(schema, org_planning, [ANSWER, _propose(_model_blueprint())])
    blueprint = _step(plan, "propose")["arguments"]["blueprint"]
    assert blueprint["tasks"][0]["m365_sources"] == ["email"], "The server writes the task's sources."
    error = _rejection(schema, org_planning, [ANSWER, _propose(_model_blueprint(run_as="none"))])
    assert (error.code, error.rule) == ("workflow_blueprint_invalid", "run_as_required")


def test_the_proposal_card_is_ready_and_names_the_source(ow, org_planning):  # noqa: F811
    blueprint = _model_blueprint()
    blueprint["tasks"][0]["m365_sources"] = ["email"]
    reason = ow.workflow_proposal_reason([], blueprint=blueprint, task_actions=[["email"]], planning=org_planning)
    assert reason is None, "Before, this was 'None of your agents can do everything this workflow needs.'"
    used = {"agents": {}, "documents": {}, "sources": {}}
    summary, _stored, _schedule = ow._proposal_summary(blueprint, [["email"]], org_planning, used, "UTC")
    assert summary["tasks"][0]["runner"] == "model" and summary["tasks"][0]["action_kinds"] == ["email"]
    assert summary["m365"]["sources"] == ["email"] and summary["m365"]["required"] is True


def test_without_the_source_a_model_task_still_has_no_runner(ow, wf, monkeypatch, modules):  # noqa: F811
    set_m365_source_policy(monkeypatch, {})
    planning = _build(wf, [])
    reason = ow.workflow_proposal_reason([], blueprint=_model_blueprint(), task_actions=[["email"]], planning=planning)
    assert reason == "no_suitable_agent"


def test_the_draft_keeps_sources_only_on_a_model_task(modules):  # noqa: F811
    drafts = importlib.import_module("functions_workflow_drafts")
    blueprint = _model_blueprint(trigger={**WEEKLY_TRIGGER, "timezone": "UTC"})
    blueprint["tasks"][0]["m365_sources"] = ["email"]
    assert drafts.validate_workflow_blueprint(blueprint) == []
    agent_task = {**_model_task(), "runner": {"type": "agent", "agent_ref": "agent-a"}, "m365_sources": ["email"]}
    errors = drafts._m365_source_errors({"tasks": [agent_task]})
    assert [error["code"] for error in errors] == ["m365_sources_runner_invalid"]


def test_saving_refuses_sources_on_an_agent_task_or_a_source_that_is_off(email_on):
    workflows = importlib.import_module("functions_personal_workflows")
    model = {"name": "Read mail", "instructions": "List what needs me.", "m365_sources": ["email"]}
    [saved] = workflows._normalize_workflow_tasks({"runner_type": "model", "tasks": [model]})
    assert saved["m365_sources"] == ["email"]
    with pytest.raises(ValueError, match="runs on an agent"):
        workflows._normalize_workflow_tasks({"runner_type": "agent", "tasks": [model]})
    with pytest.raises(ValueError, match="Calendar"):
        workflows._normalize_workflow_tasks({"runner_type": "model", "tasks": [{**model, "m365_sources": ["calendar"]}]})


def test_the_workflow_runs_the_switch_action_for_a_model_task(monkeypatch, email_on):
    runtime = importlib.import_module("functions_m365_runtime")
    stores = {
        "functions_global_actions": {"get_global_actions": lambda **_kwargs: [deepcopy(SWITCH_EMAIL)]},
        "functions_global_agents": {"get_global_agents": lambda: []},
        "functions_personal_agents": {"get_personal_agents": lambda user_id: []},
        "functions_personal_actions": {"get_personal_actions": lambda user_id, **_kwargs: []},
        "functions_settings": {"get_settings": lambda: {}},
    }
    for module_name, names in stores.items():
        module = importlib.import_module(module_name)
        for name, value in names.items():
            monkeypatch.setattr(module, name, value)
    workflow = {
        "id": "workflow-1", "user_id": "user-1", "runner_type": "model",
        "tasks": [{"id": "task-1", "runner": {"type": "inherit"}, "m365_sources": ["email"]}],
    }
    manifests, fingerprint = runtime.workflow_m365_manifests(workflow)
    assert [(manifest["id"], manifest["enabled_functions"]) for manifest in manifests] == [
        ("email-switch", ["get_my_messages"]),
    ]
    assert fingerprint["m365_revision_authorship"], "The switch action is part of the revision a run approves."
    on_agent = {**workflow, "runner_type": "agent", "selected_agent": {}}
    assert runtime.workflow_m365_manifests(on_agent)[0] == [], "An agent task uses only its agent's actions."


def test_the_model_runner_loads_the_switch_action(monkeypatch, email_on):
    runner = importlib.import_module("functions_workflow_runner")
    global_actions = importlib.import_module("functions_global_actions")
    monkeypatch.setattr(global_actions, "get_global_actions", lambda **_kwargs: [deepcopy(SWITCH_EMAIL)])
    loaded = []
    monkeypatch.setattr(
        runner, "load_agent_specific_plugins",
        lambda kernel, names, settings, **kwargs: loaded.append((names, kwargs["mode_label"], kwargs["user_id"])),
    )
    workflow = {"task_m365_sources": ["email"]}
    assert runner._workflow_model_chat_capabilities_enabled(workflow) is True
    runner._load_workflow_task_m365_actions(SimpleNamespace(), workflow, {}, "user-1")
    assert loaded == [(["email-switch"], "global", "user-1")]
    runner._load_workflow_task_m365_actions(SimpleNamespace(), {}, {}, "user-1")
    assert len(loaded) == 1, "A task with no sources loads nothing."
