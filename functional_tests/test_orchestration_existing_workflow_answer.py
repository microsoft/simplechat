#!/usr/bin/env python3
# test_orchestration_existing_workflow_answer.py
"""
Functional test for an answer that states a saved workflow the user already has.
Version: 1.0.231
Implemented in: 1.0.97

This test ensures that an answer step can be given a saved workflow as a typed input. In run 19
(FAA-10) the user asked to turn a review into a repeatable daily briefing while a saved workflow
already did that. The planner was told to say so in the answer instead of proposing a duplicate,
so it planned one compose step with no inputs, and that step was given nothing of the workflow:
the answer said its inputs did not establish that the workflow existed.

From 1.0.97 a compose step names the saved workflows it states in its ``workflows`` argument, by
their handles from ``workflow_planning.catalog.workflows``. The planner is shown that argument
only when its catalog lists a workflow, so every other request sees compose exactly as before.
The plan check refuses a handle the catalog did not offer and a step whose knowledge_basis is
general_knowledge, under which a stated source needs no support. When the step runs, each
workflow is read as it is saved now and given to the answer as ``existing_workflows``: its name,
schedule, whether it is turned on, and its tasks' names and instructions, with no record, task,
agent or document id. The check of the answer reads the same values as a source, claim by claim
(the only check from 1.0.201). The planner's workflow instructions now ask the user, through the elicitation
shape, whether to use a matching workflow or create a new one, and keep the preview of the
current period. A compose step that names no workflow keeps the checkpoint fingerprint an
earlier version saved, so a run that waits across the upgrade still resumes.

The planner, answer and checker models are the only stubs on the request's path. Storage is in
memory and the network is blocked.
"""

import importlib
import json
import re
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import (  # noqa: F401
    AGENT_SETTINGS,
    OWNER,
    PERSONAL_AGENT_ID,
    WATCHER_WORKFLOW_ID,
    WEEKLY_WORKFLOW_ID,
    _build,
    wf,
)
from test_orchestration_workflow_proposal_answer_outcome import CHECK_FORMATS, _answer_call, _check_format
from test_orchestration_workflow_proposal_done_when import ZONE
from test_orchestration_workflow_proposal_routes import WorkflowStore
from test_orchestration_workflow_propose_capability import _handle, _plan_request, _raw_plan, _record
from test_support.orchestration_harness_execution import HarnessEnvironment, decoded_frames
from test_support.versioning import assert_app_version_at_least
from test_support.workflow_step_preparers import workflow_step_preparers


MESSAGE = "Turn the weekly mail review into a repeatable weekly briefing."
TASK_ID = "task-record-7f3a"
DOCUMENT_ID = "document-record-9c1b"
INSTRUCTIONS = "Read my email from the past week and list what needs my attention."
# The saved workflow as the workflows container holds it: ids the answer must never be given.
SAVED_WEEKLY = {
    "id": WEEKLY_WORKFLOW_ID, "user_id": OWNER, "name": "Weekly mail review", "description": "Reviews my mail.",
    "trigger_type": "interval",
    "schedule": {
        "kind": "calendar", "frequency": "weekly", "days_of_week": ["monday"],
        "time_of_day": "08:00", "timezone": "America/New_York",
    },
    "is_enabled": True, "durable_execution": True,
    "tasks": [{
        "id": TASK_ID, "type": "instructions", "name": "Weekly focus", "instructions": INSTRUCTIONS, "order": 1,
        "runner": {"type": "agent", "selected_agent": {"id": PERSONAL_AGENT_ID, "name": "mail_helper"}},
        "document_action": {"type": "analyze", "document_ids": [DOCUMENT_ID]},
    }],
}
# What the answer step is given of that workflow.
WEEKLY_REPORT = {
    "name": "Weekly mail review",
    "schedule": "Mondays 08:00 America/New_York",
    "enabled": True,
    "tasks": [{"name": "Weekly focus", "instructions": INSTRUCTIONS}],
}
IDS = (WEEKLY_WORKFLOW_ID, TASK_ID, DOCUMENT_ID, PERSONAL_AGENT_ID)
ANSWER_DELIVERABLES = [
    {"id": "answer", "kind": "answer", "requested": "explicit", "status": "planned",
     "description": "Whether a weekly briefing already exists."},
]
ANSWER_TEXT = (
    "You asked for a weekly briefing of your mail.\n\n"
    "Your saved Weekly mail review workflow already does this every Monday at 08:00 New York time."
)


@pytest.fixture
def registry(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_registry")


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def composition(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_composition")


@pytest.fixture
def planner(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_planner")


@pytest.fixture
def checkpoints(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_checkpoints")


def _answer_step(handles, *, basis="sources"):
    arguments = {"instruction": "Say that the saved workflow already does this.", "workflows": list(handles)}
    if basis is not None:
        arguments["knowledge_basis"] = basis
    return {
        "step_id": "answer", "capability_id": "compose", "arguments": arguments,
        "inputs": {}, "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }


def _compose_inputs(capabilities):
    return next(entry for entry in capabilities if entry["id"] == "compose")["inputs"]


def _payload(messages):
    return json.loads(next(message["content"] for message in messages if message["role"] == "user"))


def _system(messages):
    return "\n".join(message["content"] for message in messages if message["role"] == "system")


def test_version_includes_the_existing_workflow_input():
    assert_app_version_at_least("1.0.97")


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------

def test_compose_names_saved_workflows_by_their_catalog_handles(registry):
    rule = registry.get_capability("compose", contract_version=2)["inputs"]["properties"]["workflows"]
    assert rule["type"] == "array" and rule["uniqueItems"] is True and rule["minItems"] == 1
    assert rule["items"] == {"type": "string", "pattern": registry.WORKFLOW_HANDLE_PATTERN}
    assert rule["maxItems"] == registry.COMPOSE_WORKFLOWS_MAX
    # The bound is the number of workflows the planner's catalog describes in full.
    context = importlib.import_module("functions_orchestration_workflow_context")
    assert registry.COMPOSE_WORKFLOWS_MAX == context.CATALOG_DETAILED_WORKFLOWS


def test_the_argument_is_shown_only_with_a_catalog_that_lists_a_workflow(registry, wf):
    projection = registry.build_planner_capability_projection(
        [registry.get_capability("compose", contract_version=2), registry.get_capability("web_search", contract_version=2)],
    )
    before = deepcopy(projection)
    for planning in (None, {}, {"catalog": {}}, {"catalog": {"workflows": []}}):
        narrowed = registry.planner_capabilities_for_workflows(projection, planning)
        inputs = _compose_inputs(narrowed)
        assert "workflows" not in inputs["properties"]
        # Everything else about compose, and every other capability, is unchanged.
        expected = deepcopy(_compose_inputs(before))
        expected["properties"].pop("workflows")
        # The other saved workflow argument needs a waitable workflow as well (from 1.0.331).
        expected["properties"].pop("saved_run_result")
        assert inputs == expected
        assert narrowed[1] == before[1]
    assert projection == before

    listed = wf.workflow_planner_projection(_build(wf, []))
    assert listed["catalog"]["workflows"]
    shown = registry.planner_capabilities_for_workflows(projection, listed)
    expected = deepcopy(_compose_inputs(before))
    expected["properties"].pop("saved_run_result")
    assert _compose_inputs(shown) == expected
    assert projection == before


def test_the_planner_asks_which_workflow_and_keeps_the_preview(planner):
    instructions = planner.WORKFLOW_PROPOSAL_INSTRUCTIONS
    assert "instead of proposing a duplicate" not in instructions
    flat = " ".join(instructions.split())
    assert (
        "When one already does what the user asks and the user has not said whether to use it or to create "
        "another, ask before planning with the workflow choice question"
    ) in flat
    # From 1.0.231 the server writes the options, each with a typed value the plan is held to.
    assert '{"reason":"workflow_choice","document_ids":[],"workflows":[' in flat
    assert 'The server writes its options ("Use <name>" for each, and "Create a new workflow")' in flat
    assert 'do the request now, in this chat turn, from that workflow\'s definition' in flat
    assert 'name its handle in "workflows" of the compose step that answers' in flat
    assert "a recurring request still gets its preview of the current period" in flat


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------

def test_the_planner_is_shown_the_argument_with_its_catalog_and_the_plan_keeps_it(monkeypatch, wf):
    planning = _build(wf, [])
    handle = _handle(planning, "workflows", "Weekly mail review")
    record = _record()
    kind, plan = _plan_request(
        monkeypatch, planning, [_raw_plan([_answer_step([handle])], deliverables=ANSWER_DELIVERABLES)], record,
        message=MESSAGE,
    )
    assert kind == "plan" and len(record.calls) == 1
    payload = _payload(record.calls[0])
    assert "workflows" in _compose_inputs(payload["capabilities"])["properties"]
    assert handle in [entry["handle"] for entry in payload["workflow_planning"]["catalog"]["workflows"]]
    answer = next(step for step in plan["steps"] if step["step_id"] == "answer")
    assert answer["arguments"]["workflows"] == [handle]


def test_a_request_without_workflow_planning_sees_compose_as_before(monkeypatch):
    record = _record()
    plain = {
        "step_id": "answer", "capability_id": "compose",
        "arguments": {"instruction": "Answer.", "knowledge_basis": "general_knowledge"},
        "inputs": {}, "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    }
    kind, _plan = _plan_request(
        monkeypatch, None, [_raw_plan([plain], deliverables=ANSWER_DELIVERABLES)], record, message=MESSAGE,
    )
    assert kind == "plan"
    payload = _payload(record.calls[0])
    assert "workflow_planning" not in payload
    assert "workflows" not in _compose_inputs(payload["capabilities"])["properties"]


def test_a_handle_the_catalog_did_not_offer_is_returned_to_the_planner(monkeypatch, wf):
    planning = _build(wf, [])
    handle = _handle(planning, "workflows", "Weekly mail review")
    invented = "workflow-daily-exercise-briefing-abc123"
    record = _record()
    kind, plan = _plan_request(monkeypatch, planning, [
        _raw_plan([_answer_step([handle, invented])], deliverables=ANSWER_DELIVERABLES),
        _raw_plan([_answer_step([handle])], deliverables=ANSWER_DELIVERABLES),
    ], record, message=MESSAGE)
    assert kind == "plan" and len(record.calls) == 2
    correction = json.dumps(record.calls[1], ensure_ascii=False)
    assert "compose_workflow_unknown" in correction
    assert next(step for step in plan["steps"] if step["step_id"] == "answer")["arguments"]["workflows"] == [handle]


def _normalize(schema, planning, steps):
    return schema.normalize_plan(
        _raw_plan(steps, deliverables=ANSWER_DELIVERABLES), "conversation-1", OWNER,
        settings=deepcopy(AGENT_SETTINGS), contract_version=2, available_capability_ids=["compose"],
        workflow_planning=planning,
        workflow_step_preparers=workflow_step_preparers(),
    )


def test_the_plan_check_refuses_what_the_step_could_not_state(schema, wf):
    planning = _build(wf, [])
    weekly = _handle(planning, "workflows", "Weekly mail review")
    watcher = _handle(planning, "workflows", "Contract watcher")

    plan = _normalize(schema, planning, [_answer_step([weekly, watcher])])
    assert plan["steps"][0]["arguments"]["workflows"] == [weekly, watcher]
    # No basis named: the answer is written from sources, which the workflows are.
    assert _normalize(schema, planning, [_answer_step([weekly], basis=None)])["steps"][0]["arguments"]["workflows"]
    _normalize(schema, planning, [_answer_step([weekly], basis="sources_and_general_knowledge")])

    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(schema, planning, [_answer_step([weekly, "workflow-not-offered-abc123"])])
    error = caught.value
    assert (error.code, error.rule) == ("plan_arguments_invalid", "compose_workflow_unknown")
    assert error.feedback["workflows_positions_not_in_catalog"] == [1]
    assert error.diagnostics["unknown_workflow_count"] == 1
    # Neither the message nor what is recorded repeats a handle, which carries the name.
    text = json.dumps([str(error), error.feedback, error.diagnostics], ensure_ascii=False)
    assert weekly not in text and "workflow-not-offered" not in text

    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(schema, planning, [_answer_step([weekly], basis="general_knowledge")])
    assert (caught.value.code, caught.value.rule) == (
        "plan_arguments_invalid", "compose_workflows_general_knowledge",
    )

    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(schema, planning, [_answer_step(["Weekly mail review"])])
    assert (caught.value.code, caught.value.rule) == ("plan_arguments_invalid", "argument_schema_invalid")

    # An unprojectable context fails closed; a stored plan checked again without one is only
    # checked for its shape, and its step resolves the handles when it runs.
    with pytest.raises(schema.PlanValidationError):
        _normalize(schema, {}, [_answer_step([weekly])])
    assert _normalize(schema, None, [_answer_step(["workflow-not-offered-abc123"])])["steps"][0]["arguments"][
        "workflows"
    ] == ["workflow-not-offered-abc123"]


# ---------------------------------------------------------------------------
# What the answer step is given
# ---------------------------------------------------------------------------

def _saved_reader(calls, records):
    def read(user_id, ids):
        calls.append((user_id, list(ids)))
        return deepcopy(records)
    return read


def test_each_named_workflow_is_given_as_it_is_saved_without_ids(wf):
    planning = _build(wf, [])
    weekly = _handle(planning, "workflows", "Weekly mail review")
    watcher = _handle(planning, "workflows", "Contract watcher")
    paused = {
        "id": WATCHER_WORKFLOW_ID, "user_id": OWNER, "name": "Contract watcher", "trigger_type": "file_sync",
        "schedule": {"kind": "interval", "unit": "hours", "value": 1}, "is_enabled": False,
        "tasks": [{"id": "task-2", "name": "", "instructions": "Summarize\nthe changed\u200b contracts."}],
    }
    foreign = {**deepcopy(SAVED_WEEKLY), "user_id": "someone-else"}
    calls = []
    reports = wf.existing_workflow_reports(
        planning, [watcher, weekly], user_id=OWNER,
        readers={"wait_workflows": _saved_reader(calls, [foreign, SAVED_WEEKLY, paused])},
    )
    assert calls == [(OWNER, sorted([WEEKLY_WORKFLOW_ID, WATCHER_WORKFLOW_ID]))]
    assert reports == [
        {
            "name": "Contract watcher", "schedule": "Monitor File Sync every hour", "enabled": False,
            "tasks": [{"name": "Task 1", "instructions": "Summarize the changed contracts."}],
        },
        WEEKLY_REPORT,
    ]
    text = json.dumps(reports, ensure_ascii=False)
    for secret in (*IDS, WATCHER_WORKFLOW_ID, "task-2", "someone-else"):
        assert secret not in text, secret


def test_a_workflow_deleted_since_planning_is_given_as_no_longer_saved(wf):
    planning = _build(wf, [])
    weekly = _handle(planning, "workflows", "Weekly mail review")
    for records in ([], [{**deepcopy(SAVED_WEEKLY), "deleting": True}]):
        reports = wf.existing_workflow_reports(
            planning, [weekly], user_id=OWNER, readers={"wait_workflows": _saved_reader([], records)},
        )
        assert reports == [{"name": "Weekly mail review", "saved": False}]


def test_a_handle_the_turn_did_not_offer_resolves_to_nothing(wf, composition):
    planning = _build(wf, [])
    weekly = _handle(planning, "workflows", "Weekly mail review")
    calls = []
    readers = {"wait_workflows": _saved_reader(calls, [SAVED_WEEKLY])}
    for named, context in (
        ([weekly, "workflow-not-offered-abc123"], planning), ([weekly], None), ([weekly], {}),
    ):
        assert wf.existing_workflow_reports(context, named, user_id=OWNER, readers=readers) is None
    assert wf.existing_workflow_reports(planning, [], user_id=OWNER, readers=readers) == []
    assert calls == []

    # The answer step refuses it with a closed code, and a step that names none reads nothing.
    step = _answer_step([weekly])
    errors = importlib.import_module("functions_orchestration_result_contracts")
    with pytest.raises(errors.ResultContractError) as caught:
        composition._existing_workflows(step, SimpleNamespace(workflow_planning=None), OWNER)
    assert (caught.value.code, caught.value.rule) == ("result_workflow_not_offered", "compose_workflow_unknown")
    plain = {**step, "arguments": {"instruction": "Answer."}}
    assert composition._existing_workflows(plain, SimpleNamespace(workflow_planning=planning), OWNER) == []


def test_a_compose_step_saved_before_the_argument_keeps_its_fingerprint(checkpoints, monkeypatch):
    # A run saved by 1.0.96 and resumed after the upgrade compares its compose step's fingerprint
    # with one computed now; a mismatch ends the resume with recovery_changed.
    current = checkpoints.get_capability

    def contract_before_the_argument(capability_id, **kwargs):
        capability = deepcopy(current(capability_id, **kwargs))
        capability["inputs"]["properties"].pop("workflows", None)
        return capability

    context = SimpleNamespace(
        user_message=MESSAGE, memory_context={}, selected_document_ids=[], plan_contract_version=2,
        task_results={}, result_aliases={}, pending_results={},
        execution_deadline_at="2030-01-01T00:00:00+00:00", composition_profiles={},
    )
    steps = {
        "plain": {**_answer_step([]), "arguments": {"instruction": "Summarize.", "knowledge_basis": "sources"}},
        "named": _answer_step(["wf-weekly-mail-review-1a2b3c"]),
    }
    steps = {
        name: {**step, "role": "render", "depends_on": [], "enabled": True, "optional": False}
        for name, step in steps.items()
    }
    now = {name: checkpoints.step_input_fingerprint(step, context, None) for name, step in steps.items()}
    monkeypatch.setattr(checkpoints, "get_capability", contract_before_the_argument)
    before = {name: checkpoints.step_input_fingerprint(step, context, None) for name, step in steps.items()}
    assert now["plain"] == before["plain"]
    # A step that names workflows is bound to the contract that offers the argument.
    assert now["named"] != before["named"]


# ---------------------------------------------------------------------------
# A run: the answer and its check
# ---------------------------------------------------------------------------

def _claim_checker(env, seen):
    """A check made claim by claim: the sentence about the workflow is a source claim.

    The items come from the person's own request. The last sentence of the answer is labelled a
    source claim and the others context. The evidence call finds the source claim supported by
    the saved workflow when ``existing_workflows`` is one of its pieces, and finds nothing
    otherwise, so under the sources basis the answer holds only when the workflow is a source.
    """
    def given():
        payload = json.loads(env.model_calls[-1]["messages"][-1]["content"])
        seen.append(payload)
        return payload

    def items():
        payload = given()
        first = re.search(r"⟦(r\d+)⟧", payload["request"]).group(1)
        return json.dumps({"items": [
            {"what": "A repeatable weekly briefing", "request_parts": [first], "deliverables": []},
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
            piece = "existing_workflows" if claim["kind"] == "source" else "user_provided_content"
            held = piece in payload["evidence"]
            replies[claim["id"]] = {
                "verdict": "supports" if held else "silent", "piece": piece if held else "", "wording": "",
            }
        return json.dumps({"verdicts": replies})
    return [items, labels, verdicts]


def _execute(monkeypatch, plan, planning, replies_for):
    env = HarnessEnvironment(monkeypatch)
    env.settings.update(deepcopy(AGENT_SETTINGS))
    env.settings["enable_chat_orchestration_completeness_check"] = True
    # The test answers the check's calls itself, to read what each is given.
    env.claim_stand_in = False
    workflows = WorkflowStore("user_id")
    workflows.upsert_item(deepcopy(SAVED_WEEKLY))
    for module in (importlib.import_module("config"), importlib.import_module("functions_personal_workflows")):
        monkeypatch.setattr(module, "cosmos_personal_workflows_container", workflows)
    real_normalize = env.schema.normalize_plan

    def normalize(raw, *args, **kwargs):
        # The harness creates the run from the planned steps and deliverables.
        return real_normalize({**raw, "deliverables": deepcopy(plan["deliverables"])}, *args, **kwargs)

    monkeypatch.setattr(env.schema, "normalize_plan", normalize)
    env.create(
        deepcopy(plan["steps"]), replies=replies_for(env), final_response=deepcopy(plan["final_response"]),
        workflow_planning=planning, time_zone=ZONE,
    )
    execution = env.prepare()
    try:
        frames = decoded_frames(execution.execute(emit=lambda frame: None))
    finally:
        execution.close()
    return env, frames


def test_the_answer_states_the_saved_workflow_and_its_check_reads_it(modules, wf, monkeypatch, composition):  # noqa: F811
    planning = _build(wf, [])
    handle = _handle(planning, "workflows", "Weekly mail review")
    record = _record()
    with monkeypatch.context() as scoped:
        kind, plan = _plan_request(
            scoped, planning, [_raw_plan([_answer_step([handle])], deliverables=ANSWER_DELIVERABLES)], record,
            message=MESSAGE,
        )
    assert kind == "plan"

    seen = []
    env, frames = _execute(
        monkeypatch, plan, planning,
        lambda env: [ANSWER_TEXT, *_claim_checker(env, seen)],
    )
    run = env.read()
    assert run["status"] == "completed", [
        (entry.get("step_id"), entry.get("status"), entry.get("failure")) for entry in run.get("execution_steps") or ()
    ]
    system, inputs, messages = _answer_call(env)
    assert inputs["existing_workflows"] == [WEEKLY_REPORT]
    assert composition.EXISTING_WORKFLOWS_POLICY in system
    # With no named basis, the answer is written from sources: the saved workflow is one.
    assert composition.KNOWLEDGE_POLICIES["sources"] in system

    checks = [_check_format(call) for call in env.model_calls if _check_format(call) in CHECK_FORMATS]
    # The answer is checked claim by claim, the only check (from 1.0.201).
    assert checks == ["requested_items", "answer_part_labels", "claim_verdicts"] and len(seen) == 3
    assert seen[2]["evidence"]["existing_workflows"] == [WEEKLY_REPORT]
    assert any(ANSWER_TEXT in (message.get("content") or "") for message in env.assistant_messages())

    # No record, task, agent or document id reaches a model, the stream or the message.
    for surface in (messages, seen, frames, env.assistant_messages()):
        text = json.dumps(surface, default=str, ensure_ascii=False)
        for secret in IDS:
            assert secret not in text, secret
