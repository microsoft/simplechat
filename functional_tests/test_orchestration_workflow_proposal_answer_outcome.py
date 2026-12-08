#!/usr/bin/env python3
# test_orchestration_workflow_proposal_answer_outcome.py
"""
Functional test for an answer that reports a workflow proposal: it says what the card shows.
Version: 1.0.122
Implemented in: 1.0.10

This test ensures that the answer written in a turn that proposes a workflow is told what the
proposal card after it shows, so the two agree. "Every Monday read my email and tell me what I
should do this week", planned with a model-run task that needs email while no agent has the
Email action, is described as unavailable for the reason no_suitable_agent. A compiled plan runs
every proposal before its other steps, the executor records what became of the proposal, and the
answer-writing model is given that outcome as typed values (``proposed_workflows``: the status,
the card's reason and its fixed text, and the action the task is missing) with guidance to say
the workflow cannot be created as planned, and why. The check of the answer reads the same
outcome as evidence. The requester's proposal route shows the same state and reason. A ready
proposal keeps the guidance it had, and the card offers it for approval.

A task on the default model can also read the Microsoft 365 sources an organization turned on in
Enterprise Connections (0.261.557). The incident case turns no source on, so email reaches the
default model no other way. The same plan where Enterprise Connections serve email is ready, and
the answer is told so: the outcome follows what the proposal found, whichever runner covers it.

The answer check can also be made claim by claim (``enable_chat_orchestration_claim_check``,
1.0.4): one call lists what the person's request asks for, one labels the parts of the answer
the server numbered (from 1.0.51), and others ask the pieces of evidence about each claim. The
proposal reaches the listing as what the card after the answer shows, never as an item of the
answer, and its outcome is one of the pieces, so a claim about the proposal is checked against
what the card shows in that check too. The incident case runs with both checks.

The answer decides readiness by the card's rule: the outcome cases below check each outcome
against the card's own assessment of the same proposal, so the two cannot drift apart.

The planner, answer and checker models are the only stubs on the request's path. Storage is in
memory and the network is blocked.
"""

import importlib
import json
import re
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_m365_workflow_task_sources import SWITCH_EMAIL
from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_deliverable import (
    _answer,
    _answer_step,
    _availability,
    _compile,
    _proposal_step,
    _workflow,
)
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS,
    OWNER,
    _build,
    _global_agents,
    _personal_agents,
    wf,
)
from test_orchestration_workflow_proposal_done_when import CONVERSATION, RUN, STEP, ZONE, _only, _routes
from test_orchestration_workflow_proposal_routes import WorkflowStore, status
from test_orchestration_workflow_propose_capability import (
    ANSWER,
    _handle,
    _plan_request,
    _propose,
    _raw_plan,
    _record,
    _step,
)
from test_support.m365_enterprise import set_m365_source_policy
from test_support.orchestration_harness_execution import HarnessEnvironment, decoded_frames
from test_support.versioning import assert_app_version_at_least


CARD = (
    Path(__file__).resolve().parents[1]
    / "application" / "v2_ui" / "src" / "components" / "chat" / "WorkflowProposalCard.tsx"
)
NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
INSTRUCTIONS = "Read my email from the past week and list what I should focus on this week."
WEEKLY_MONDAY = {"type": "calendar", "frequency": "weekly", "days_of_week": ["monday"], "time_of_day": "08:00"}
NO_SUITABLE_AGENT_TEXT = "None of your agents can do everything this workflow needs."
# The guidance a ready proposal gave the answer before 1.0.10, unchanged.
READY_GUIDANCE = (
    "A card after this answer proposes a workflow: A Monday email review. Nothing is created or "
    "scheduled until the user approves it on that card. Do not say the workflow was created, "
    "scheduled, or turned on, and leave its details to the card."
)
UNAVAILABLE_GUIDANCE = (
    "A card after this answer shows the proposed workflow (A Monday email review) as one that cannot "
    f"be created as planned, for this reason: {NO_SUITABLE_AGENT_TEXT} A task in it needs these "
    "actions, which its runner does not have: email."
)
# The scripted answers: what a model told each outcome would write.
ANSWER_TEXT = {
    "unavailable": (
        "This week, answer the budget review first and prepare Thursday's client call.\n\n"
        "The Monday workflow cannot be created as planned: none of your agents can read your email."
    ),
    "ready": (
        "This week, answer the budget review first and prepare Thursday's client call.\n\n"
        "The card below proposes a Monday review; nothing is scheduled until you approve it."
    ),
}
READY = {"status": "ready", "reason": None, "reason_text": None, "missing_actions": []}
UNAVAILABLE = {
    "status": "unavailable", "reason": "no_suitable_agent", "reason_text": NO_SUITABLE_AGENT_TEXT,
    "missing_actions": ["email"],
}
NOT_PREPARED = {"status": "not_prepared", "reason": None, "reason_text": None, "missing_actions": []}
# The response formats of the answer check's calls, one call or claim by claim.
CHECK_FORMATS = {
    "task_completeness_assessment", "requested_items", "answer_part_labels", "claim_verdicts", "claim_conclusions",
}


@pytest.fixture
def ow(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_workflows")


@pytest.fixture
def deliverables(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_deliverables")


def test_version_includes_the_proposal_outcome():
    assert_app_version_at_least("1.0.10")


# ------------------------------------------------------------------------------------------
# The plan runs a proposal first
# ------------------------------------------------------------------------------------------

def test_a_compiled_plan_runs_each_proposal_before_its_other_steps_in_their_order(modules):  # noqa: F811
    schema = importlib.import_module("functions_orchestration_schema")
    steps = [
        {"step_id": "gather", "capability_id": "compose", "depends_on": []},
        {"step_id": "answer", "capability_id": "compose", "depends_on": ["gather"]},
        {"step_id": "propose", "capability_id": "workflow_propose", "depends_on": []},
        {"step_id": "note", "capability_id": "compose", "depends_on": []},
    ]
    ordered = schema._workflow_proposals_first(schema.order_dependency_steps(deepcopy(steps)))
    assert [step["step_id"] for step in ordered] == ["propose", "gather", "answer", "note"]


# ------------------------------------------------------------------------------------------
# What became of a proposal, by the card's readiness rule
# ------------------------------------------------------------------------------------------

def _blueprint():
    return {
        "name": "Monday email review", "trigger": dict(WEEKLY_MONDAY, timezone=ZONE),
        "tasks": [{"title": "Weekly focus", "instructions": INSTRUCTIONS, "runner": {"type": "model"}}],
        "run_as": "self",
    }


def _sidecar(blueprint, **changes):
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    sidecar = {
        "proposal_id": "proposal-1", "status": "ready", "reason": None,
        "created_at": "2026-12-04T12:00:00+00:00", "expires_at": "2026-12-11T12:00:00+00:00",
        "blueprint_digest": contracts.canonical_digest(blueprint),
        "summary": {"tasks": [{"runner": "model", "action_kinds": [], "requested_actions": []}]},
    }
    sidecar.update(deepcopy(changes))
    return sidecar


def _card_assessment(monkeypatch, sidecar, blueprint):
    """The card's own state and reason for a proposal nobody has decided on yet."""
    proposals = importlib.import_module("functions_orchestration_workflow_proposals")
    monkeypatch.setattr(proposals, "_read_workflow", lambda user_id, proposal_id: None)
    proposal = proposals._Proposal(
        proposal_id=sidecar["proposal_id"], step_id=STEP, producer={}, sidecar=sidecar, blueprint=blueprint,
        blueprint_ok=proposals._blueprint_matches(blueprint, sidecar), decision=None,
    )
    assessment = proposals._assess(proposal, blocked_reason=None, removed=False, user_id=OWNER, now=NOW)
    return assessment.state, assessment.reason


NEEDS_EMAIL = {"summary": {"tasks": [{"runner": "model", "action_kinds": [], "requested_actions": ["email"]}]}}
HAS_EMAIL = {"summary": {"tasks": [{"runner": "agent", "action_kinds": ["email"], "requested_actions": ["email"]}]}}
# A task on the default model that Enterprise Connections serve email: the sidecar records the
# source's kind as the task's own (0.261.557).
MODEL_HAS_EMAIL = {"summary": {"tasks": [{"runner": "model", "action_kinds": ["email"], "requested_actions": ["email"]}]}}


@pytest.mark.parametrize(("changes", "expected"), [
    ({}, READY),
    ({"status": "unavailable", "reason": "no_suitable_agent", **NEEDS_EMAIL}, UNAVAILABLE),
    ({"status": "unavailable", "reason": "quota_reached", **HAS_EMAIL}, {
        "status": "unavailable", "reason": "quota_reached", "missing_actions": [],
        "reason_text": "You have reached the limit on workflows created from chat. Delete one in Workflows to make room.",
    }),
    ({"status": "unavailable", "reason": "model_unavailable", **MODEL_HAS_EMAIL}, {
        "status": "unavailable", "reason": "model_unavailable", "missing_actions": [],
        "reason_text": "The default model is not available for workflows, so this proposal cannot be created.",
    }),
    # A sidecar not made for the step's blueprint, or undated, is one the card cannot offer.
    ({"blueprint_digest": "0" * 64, **NEEDS_EMAIL}, {
        "status": "unavailable", "reason": "proposal_unavailable", "missing_actions": [],
        "reason_text": "This proposal cannot be created as planned.",
    }),
    ({"created_at": None}, {
        "status": "unavailable", "reason": "proposal_unavailable", "missing_actions": [],
        "reason_text": "This proposal cannot be created as planned.",
    }),
])
def test_the_outcome_is_what_the_card_shows_before_anyone_decides(ow, monkeypatch, changes, expected):
    blueprint = _blueprint()
    sidecar = _sidecar(blueprint, **changes)
    step = {"step_id": STEP, "capability_id": "workflow_propose", "arguments": {"blueprint": blueprint}}

    outcome = ow.workflow_proposal_outcome(step, "completed", {"workflow_proposal": sidecar})
    assert outcome == expected

    state, reason = _card_assessment(monkeypatch, sidecar, blueprint)
    if outcome["status"] == "ready":
        assert (state, reason) == ("pending", None)
    else:
        assert (state, reason) == ("unavailable", outcome["reason"])
        assert ow.WORKFLOW_PROPOSAL_REASON_TEXT[reason] == outcome["reason_text"]


def test_a_reason_outside_the_closed_list_is_given_the_general_reason(ow):
    blueprint = _blueprint()
    sidecar = _sidecar(blueprint, status="unavailable", reason="something_new")
    step = {"step_id": STEP, "capability_id": "workflow_propose", "arguments": {"blueprint": blueprint}}
    outcome = ow.workflow_proposal_outcome(step, "completed", {"workflow_proposal": sidecar})
    assert (outcome["status"], outcome["reason"]) == ("unavailable", "proposal_unavailable")
    assert outcome["reason_text"] == "This proposal cannot be created as planned."


@pytest.mark.parametrize(("status", "result"), [
    ("failed", {"workflow_proposal": {"status": "ready"}}),
    ("cancelled", None),
    ("skipped", {}),
    # A completed step whose description could not be rebuilt leaves no card.
    ("completed", {"task_result": object()}),
])
def test_a_proposal_that_did_not_complete_with_a_description_is_not_prepared(ow, status, result):
    step = {"step_id": STEP, "capability_id": "workflow_propose", "arguments": {"blueprint": _blueprint()}}
    assert ow.workflow_proposal_outcome(step, status, result) == NOT_PREPARED


def test_the_answer_and_the_card_share_the_outcome_words_and_reason_texts(ow, deliverables):
    assert deliverables.PROPOSAL_OUTCOME_READY == ow.WORKFLOW_PROPOSAL_STATUS_READY
    assert deliverables.PROPOSAL_OUTCOME_UNAVAILABLE == ow.WORKFLOW_PROPOSAL_STATUS_UNAVAILABLE
    assert set(ow.WORKFLOW_PROPOSAL_REASON_TEXT) == set(ow.WORKFLOW_PROPOSAL_REASONS)

    # The card's fixed text for each reason a proposal can carry is the text the answer is given.
    source = CARD.read_text(encoding="utf-8")
    block = source.split("const REASON_TEXT: Record<string, string> = {", 1)[1].split("};", 1)[0]
    for reason in ow.WORKFLOW_PROPOSAL_REASONS:
        text = ow.WORKFLOW_PROPOSAL_REASON_TEXT[reason]
        assert "'" not in text
        assert f"    {reason}: '{text}',\n" in block.replace("\r\n", "\n"), reason


# ------------------------------------------------------------------------------------------
# What the answer step is told
# ------------------------------------------------------------------------------------------

def _answer_with_proposal(*, enabled=True):
    steps = [_answer_step(), _proposal_step(**({} if enabled else {"enabled": False}))]
    _compile([_answer(), _workflow()], steps, availability=_availability() if enabled else None)
    return next(step for step in steps if step["step_id"] == "answer")


def _guidance(deliverables, answer, outcome):
    return "\n".join(deliverables.compose_deliverable_guidance(answer, [], {"propose": outcome}))


def test_a_ready_proposal_keeps_the_guidance_it_had(deliverables):
    answer = _answer_with_proposal()
    guidance = _guidance(deliverables, answer, READY)
    assert READY_GUIDANCE.replace("A Monday email review", "A workflow that reviews email every Monday") in guidance
    assert deliverables.proposed_workflow_reports(answer, {"propose": READY}) == [
        {"description": "A workflow that reviews email every Monday", "status": "ready"},
    ]


def test_an_unavailable_proposal_is_reported_as_unavailable_with_its_reason(deliverables):
    answer = _answer_with_proposal()
    guidance = _guidance(deliverables, answer, UNAVAILABLE)
    assert UNAVAILABLE_GUIDANCE.replace("A Monday email review", "A workflow that reviews email every Monday") in guidance
    assert "say that this workflow cannot be created as planned, and why" in guidance
    assert "Do not say that it is ready for approval, or that it will be created" in guidance
    assert "where the instruction expects it to be ready, this outcome holds" in guidance
    assert "proposes a workflow:" not in guidance
    assert deliverables.proposed_workflow_reports(answer, {"propose": UNAVAILABLE}) == [{
        "description": "A workflow that reviews email every Monday", "status": "unavailable",
        "reason": "no_suitable_agent", "reason_text": NO_SUITABLE_AGENT_TEXT, "missing_actions": ["email"],
    }]


def test_a_proposal_that_could_not_be_prepared_is_neither_claimed_nor_promised(deliverables):
    answer = _answer_with_proposal()
    guidance = _guidance(deliverables, answer, NOT_PREPARED)
    assert "could not be prepared, so no card follows this answer" in guidance
    assert "A card after this answer" not in guidance
    assert deliverables.proposed_workflow_reports(answer, {"propose": NOT_PREPARED}) == [
        {"description": "A workflow that reviews email every Monday", "status": "not_prepared"},
    ]


@pytest.mark.parametrize("proposals", [None, {}, {"propose": {"status": "maybe"}}, {"other": READY}])
def test_a_reported_proposal_without_its_outcome_breaks_the_contract(deliverables, proposals):
    contracts = importlib.import_module("functions_orchestration_result_contracts")
    answer = _answer_with_proposal()
    for build in (
        lambda: deliverables.compose_deliverable_guidance(answer, [], proposals),
        lambda: deliverables.proposed_workflow_reports(answer, proposals),
    ):
        with pytest.raises(contracts.ResultContractError) as caught:
            build()
        assert caught.value.code == "result_workflow_proposal_outcome_missing"


def test_a_turned_off_proposal_is_not_reported(deliverables):
    answer = _answer_with_proposal(enabled=False)
    assert "A card after this answer" not in "\n".join(deliverables.compose_deliverable_guidance(answer, []))
    assert deliverables.proposed_workflow_reports(answer, None) == []


# ------------------------------------------------------------------------------------------
# The incident, end to end: the answer, its check and the card agree
# ------------------------------------------------------------------------------------------

def _model_runner_blueprint():
    return {
        "name": "Monday email review",
        "description": "Reads my email every Monday and lists what to focus on that week.",
        "trigger": dict(WEEKLY_MONDAY),
        "tasks": [{"title": "Weekly focus", "instructions": INSTRUCTIONS, "runner": {"type": "model"}}],
        "alerts": {"mode": "every_run", "severity": "info"},
        "run_as": "self",
    }


def _agent_blueprint(planning):
    blueprint = _model_runner_blueprint()
    blueprint["tasks"][0]["runner"] = {"type": "agent", "agent_ref": _handle(planning, "agents", "Mail helper")}
    return blueprint


def _plan(monkeypatch, planning, blueprint):
    """The real planner, answering with one scripted plan: this week's answer and the proposal."""
    record = _record()
    with monkeypatch.context() as scoped:
        kind, plan = _plan_request(
            scoped, planning, [_raw_plan([ANSWER, _propose(blueprint, task_actions=[["email"]])])], record,
        )
    assert kind == "plan" and len(record.calls) == 1
    return plan


def _execute(monkeypatch, plan, planning, replies_for, *, claim_check=False):
    """Run the plan through the real executor, with the answer check turned on.

    ``replies_for(env)`` returns the scripted model replies, which may read the environment.
    With ``claim_check`` the answer is checked claim by claim.
    """
    env = HarnessEnvironment(monkeypatch)
    env.settings.update(deepcopy(AGENT_SETTINGS))
    env.settings["enable_chat_orchestration_completeness_check"] = True
    if claim_check:
        env.settings["enable_chat_orchestration_claim_check"] = True
    workflows = WorkflowStore("user_id")
    personal = importlib.import_module("functions_personal_workflows")
    for module in (importlib.import_module("config"), personal):
        monkeypatch.setattr(module, "cosmos_personal_workflows_container", workflows)
    monkeypatch.setattr(personal, "get_personal_agents", lambda user_id: _personal_agents())
    monkeypatch.setattr(personal, "get_global_agents", _global_agents)
    real_normalize = env.schema.normalize_plan

    def normalize(raw, *args, **kwargs):
        # The harness creates the run from the planned steps, offering only its own capabilities.
        raw = {**raw, "deliverables": deepcopy(plan["deliverables"])}
        kwargs["available_capability_ids"] = [*(kwargs.get("available_capability_ids") or ()), "workflow_propose"]
        return real_normalize(raw, *args, **kwargs)

    monkeypatch.setattr(env.schema, "normalize_plan", normalize)
    env.create(
        deepcopy(plan["steps"]), replies=replies_for(env), final_response=deepcopy(plan["final_response"]),
        workflow_planning=planning, time_zone=ZONE,
    )
    execution = env.prepare()
    progress = []
    try:
        frames = decoded_frames(execution.execute(emit=progress.append))
    finally:
        execution.close()
    return env, workflows, frames, decoded_frames(progress)


def _checker(env, seen):
    """The checker's reply: it records what the check was given and finds each requirement met."""
    def reply():
        payload = json.loads(env.model_calls[-1]["messages"][-1]["content"])
        seen.append(payload)
        quote = next(line for line in payload["candidate"].splitlines() if line.strip())
        return json.dumps({"requirements": [
            {
                "id": item["id"], "requirement": item["requirement"], "status": "satisfied", "reason": "",
                # Each judgment says what it is about (from 1.0.6).
                "evidence_refs": [], "answer_quote": quote, "aspect": "content",
            }
            for item in payload.get("previous_requirements") or ()
        ]})
    return reply


def _claim_checker(env, seen):
    """The three replies of a check made claim by claim, each recording what its call was given.

    The items are listed from the person's own request (from 1.0.51): the proposal is what the
    card after the answer shows, so it reaches that call as another step's deliverable and is
    never an item of this answer. The server numbers each sentence of the answer, and the
    labels name them by number: the one about the week addresses the request and is context,
    taken from the person's own message; the last, about the workflow, is a source claim. The
    call that asks the evidence finds the workflow sentence supported by the proposal's outcome
    when that is one of its pieces, and finds nothing about it otherwise.
    """
    def given():
        payload = json.loads(env.model_calls[-1]["messages"][-1]["content"])
        seen.append(payload)
        return payload

    def items():
        payload = given()
        first = re.search(r"⟦(r\d+)⟧", payload["request"]).group(1)
        return json.dumps({"items": [
            {"what": "What to focus on this week", "request_parts": [first], "deliverables": []},
        ]})

    def labels():
        payload = given()
        last = payload["label"][-1]
        return json.dumps({"labels": {
            unit: {
                "role": "source" if unit == last else "context",
                "addresses": [] if unit == last else [item["id"] for item in payload["items"]],
                "rests_on": [],
            }
            for unit in payload["label"]
        }, "person_only": []})

    def verdicts():
        payload = given()
        replies = {}
        for claim in payload["claims"]:
            piece = "proposed_workflows" if claim["kind"] == "source" else "user_provided_content"
            held = piece in payload["evidence"]
            replies[claim["id"]] = {
                "verdict": "supports" if held else "silent", "piece": piece if held else "", "wording": "",
            }
        return json.dumps({"verdicts": replies})
    return [items, labels, verdicts]


def _check_format(call):
    response_format = call.get("response_format")
    if not isinstance(response_format, dict):
        return None
    return (response_format.get("json_schema") or {}).get("name")


def _answer_call(env):
    """The answer-writing request: its system guidance and the inputs it was given."""
    calls = [call for call in env.model_calls if _check_format(call) not in CHECK_FORMATS]
    assert len(calls) == 1
    messages = calls[0]["messages"]
    system = "\n".join(message["content"] for message in messages if message["role"] == "system")
    inputs = []
    for message in messages:
        if message["role"] != "user":
            continue
        try:
            inputs.append(json.loads(message["content"]))
        except (TypeError, ValueError):
            continue
    assert len(inputs) == 1
    return system, inputs[0], messages


@pytest.mark.parametrize("case, check", [
    ("unavailable", "one_call"), ("ready", "one_call"), ("ready_on_the_model", "one_call"),
    ("unavailable", "claim_by_claim"),
])
def test_the_answer_its_check_and_the_card_agree_on_the_proposal(modules, wf, monkeypatch, case, check):  # noqa: F811
    outcome = "unavailable" if case == "unavailable" else "ready"
    claim_check = check == "claim_by_claim"
    if case == "unavailable":
        # As in the incident: the organization has turned no Microsoft 365 source on in
        # Enterprise Connections, no agent has the Email action, and the task runs on the
        # default model.
        set_m365_source_policy(monkeypatch, {})
        planning = _build(wf, [], {**AGENT_SETTINGS, "allow_user_plugins": False})
        assert "model_capabilities" not in planning
        assert not any(
            "email" in (entry.get("action_kinds") or ()) for entry in planning["agent_capabilities"].values()
        )
        blueprint = _model_runner_blueprint()
    elif case == "ready_on_the_model":
        # The same plan where Enterprise Connections serve email to the default model.
        set_m365_source_policy(monkeypatch, {"email": {"get_my_messages"}})
        planning = _build(
            wf, [], {**AGENT_SETTINGS, "allow_user_plugins": False},
            organization_m365=lambda user_id, policy: [deepcopy(SWITCH_EMAIL)],
        )
        assert planning["model_capabilities"]["action_kinds"] == ["email"]
        blueprint = _model_runner_blueprint()
    else:
        planning = _build(wf, [])
        blueprint = _agent_blueprint(planning)
    plan = _plan(monkeypatch, planning, blueprint)
    assert [step["capability_id"] for step in plan["steps"]] == ["workflow_propose", "compose"]
    workflow = next(entry for entry in plan["deliverables"] if entry["kind"] == "workflow")
    assert _step(plan, STEP)["arguments"]["blueprint"]["tasks"][0]["runner"]["type"] == (
        "agent" if case == "ready" else "model"
    )

    seen = []
    env, workflows, frames, streamed = _execute(
        monkeypatch, plan, planning,
        lambda env: [ANSWER_TEXT[outcome], *(_claim_checker(env, seen) if claim_check else [_checker(env, seen)])],
        claim_check=claim_check,
    )
    run = env.read()
    assert run["status"] == "completed", [
        (entry.get("step_id"), entry.get("status"), entry.get("failure")) for entry in run.get("execution_steps") or ()
    ]
    sidecar = env.steps.read_item(f"{RUN}:{STEP}", RUN)["workflow_proposal"]
    assert workflows.items == {}

    # The proposal ran before the answer, which was given its outcome.
    step_event = importlib.import_module("functions_orchestration_events").EVENT_TYPE_STEP
    started = [frame["step_id"] for frame in streamed if frame.get("type") == step_event and frame.get("step_id")]
    assert started and started[0] == STEP
    system, inputs, messages = _answer_call(env)
    if outcome == "unavailable":
        assert (sidecar["status"], sidecar["reason"]) == ("unavailable", "no_suitable_agent")
        reports = [{
            "description": workflow["description"], "status": "unavailable", "reason": "no_suitable_agent",
            "reason_text": NO_SUITABLE_AGENT_TEXT, "missing_actions": ["email"],
        }]
        assert UNAVAILABLE_GUIDANCE in system
        assert "proposes a workflow:" not in system
    else:
        assert (sidecar["status"], sidecar["reason"]) == ("ready", None)
        reports = [{"description": workflow["description"], "status": "ready"}]
        assert READY_GUIDANCE in system
        assert "cannot be created as planned" not in system
    assert inputs["proposed_workflows"] == reports

    # The check of the answer reads the same outcome. Made in one call, it is also given the
    # guidance the answer was given. Made claim by claim, the outcome is one of the pieces of
    # evidence the claims are asked about, and the claim about the workflow holds on it.
    checks = [_check_format(call) for call in env.model_calls if _check_format(call) in CHECK_FORMATS]
    if claim_check:
        assert checks == ["requested_items", "answer_part_labels", "claim_verdicts"] and len(seen) == 3
        assert [entry["description"] for entry in seen[0]["other_steps_deliver"]] == [workflow["description"]]
        assert seen[2]["evidence"]["proposed_workflows"] == reports
    else:
        assert checks == ["task_completeness_assessment"] and len(seen) == 1
        assert seen[0]["evidence"]["proposed_workflows"] == reports
        assert (UNAVAILABLE_GUIDANCE if outcome == "unavailable" else READY_GUIDANCE) in seen[0]["contract"]["generation_policy"]
    assert any(ANSWER_TEXT[outcome] in (message.get("content") or "") for message in env.assistant_messages())

    # Only closed values about the proposal reach the models, and the stream and the message
    # carry none of its server-only description.
    for surface in (messages, seen, frames, streamed, env.assistant_messages()):
        text = json.dumps(surface, default=str, ensure_ascii=False)
        for secret in (sidecar["proposal_id"], sidecar["blueprint_digest"], "requester_user_id"):
            assert secret not in text, secret
    assert INSTRUCTIONS not in json.dumps(messages, ensure_ascii=False)

    # The requester's card shows the same state and reason.
    h, _record_ = _routes(modules, monkeypatch, env)
    shown = _only(status(h, run_id=RUN, conversation_id=CONVERSATION))
    task = shown["summary"]["tasks"][0]
    if outcome == "unavailable":
        assert (shown["state"], shown["reason"]) == ("unavailable", reports[0]["reason"])
        assert importlib.import_module("functions_orchestration_workflows").WORKFLOW_PROPOSAL_REASON_TEXT[
            shown["reason"]
        ] == reports[0]["reason_text"]
        assert shown["actions"]["accept"] is False and shown["actions"]["edit"] is False
        # The card's "Needs" line names the action the answer was told the task is missing.
        assert (task["requested_actions"], task["action_kinds"]) == (["email"], [])
    else:
        assert (shown["state"], shown["reason"]) == ("pending", None)
        assert shown["actions"]["accept"] is True
        # The task's runner, an agent or the default model, has the action the task needs.
        assert task["requested_actions"] == ["email"] and "email" in task["action_kinds"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
