#!/usr/bin/env python3
# test_workflow_choose_task_resume.py
"""
Functional test for resuming a durable workflow run past a completed "choose" task.
Version: 1.0.282
Implemented in: 1.0.282

This test ensures that a durable workflow run whose completed task let the run choose its document
action resumes after it waited: the completed task is not run again, its saved choice is checked
against the same prepared task the original pass used, so the action-picking model is not called
again and the run is not paused with "The saved task inputs changed", and the waiting task runs.

The real runner module, durable execution controllers and runtime store are used. Only the edges
are faked: Cosmos containers, document enumeration and source checks, the model, and the document
action the choice selects.
"""

import copy
import importlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
for _path in (APP_ROOT, ROOT / "functional_tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from test_orchestration_harness_execution import initialized_application  # noqa: E402,F401
from test_workflow_durable_execution import Clock, RuntimeContainer  # noqa: E402


RUN_ID = "run"
OWNER = "owner"
CHOICE = {"action": "comparison", "summary": "Compare the two files.", "left": "document_1", "right": ["document_2"]}
DOCUMENTS = [
    {"document_id": f"doc-{index}", "file_name": f"contract-{index}.pdf", "scope_type": "personal", "scope_id": OWNER}
    for index in (1, 2)
]
SETTINGS = {"enable_workflow_completeness_check": False}
RUN_TIME = "Local date and time: Tuesday 15 September 2026, 09:00 (UTC)."
TEXT_CONTRACT = {"kind": "text"}
# The saved state of a run waiting for approval, captured with the 1.0.277 runner before this fix.
SAVED_RUNS = ROOT / "functional_tests" / "fixtures" / "workflow_choose_task_waiting_runs.json"


def choose_action():
    return {
        "type": "choose", "target_mode": "selected",
        "document_ids": [document["document_id"] for document in DOCUMENTS],
        "document_sources": [
            {"scope_type": "personal", "document_id": document["document_id"]} for document in DOCUMENTS
        ],
    }


def instructions_task(identifier, instructions, **fields):
    return {
        "id": identifier, "name": identifier.title(), "type": "instructions", "instructions": instructions,
        "runner": {"type": "inherit"}, **fields,
    }


def choose_task(identifier="review", **fields):
    return instructions_task(
        identifier, "Review the two supplier contracts and set out how their terms differ.",
        document_action=choose_action(), **fields,
    )


def approval_task(identifier="summary", **fields):
    return instructions_task(
        identifier, "Write a short summary of the review for the team.",
        approval={"required": True, "message": "Approve the summary."}, **fields,
    )


def v2_workflow(tasks, **fields):
    return {
        "id": "workflow", "user_id": OWNER, "name": "Contract review", "definition_version": 2,
        "durable_execution": True, "runner_type": "model", "chat_capabilities_enabled": False,
        "allow_url_access": False, "tasks": tasks, **fields,
    }


# Each case is one durable version 2 workflow: a completed task chose its action, a later one waits.
V2_CASES = {
    "plain": lambda: v2_workflow([choose_task(), approval_task()]),
    "output_contract": lambda: v2_workflow([choose_task(output_contract=TEXT_CONTRACT), approval_task()]),
    "reads_earlier_output": lambda: v2_workflow([
        instructions_task("notes", "List the supplier names in the contracts."),
        choose_task(), approval_task(),
    ]),
    "run_time_context": lambda: v2_workflow([choose_task(), approval_task()], run_time_prompt_context=RUN_TIME),
    "workflow_level_action": lambda: v2_workflow(
        [instructions_task("review", "Review the two supplier contracts and set out how their terms differ."),
         approval_task()],
        document_action=choose_action(),
    ),
    "all_of_them": lambda: v2_workflow([
        instructions_task("notes", "List the supplier names in the contracts."),
        choose_task(output_contract=TEXT_CONTRACT), approval_task(),
    ], run_time_prompt_context=RUN_TIME),
}


class World:
    """The real runner, with its storage, documents, model and document action at the edges."""

    def __init__(self, monkeypatch, container=None):
        self.runner = importlib.import_module("functions_workflow_runner")
        self.result_store = importlib.import_module("functions_workflow_result_store")
        self.runtime_store = importlib.import_module("functions_workflow_runtime_store")
        self.execution = importlib.import_module("functions_workflow_execution")
        loop_inputs = importlib.import_module("functions_workflow_loop_inputs")
        choice = importlib.import_module("functions_workflow_action_choice")
        self.container = container if container is not None else RuntimeContainer()
        self.clock = Clock()
        self.choice_calls = []
        self.task_calls = []
        self.choice_inputs = []
        self.document_actions = []
        self.run_items = []
        runner = self.runner

        def results(*args, **kwargs):
            return self.result_store.WorkflowResultStore(self.container)

        monkeypatch.setattr(self.result_store, "_configured_result_store", results)
        monkeypatch.setattr(self.result_store, "_configured_store", results)

        def completion(**kwargs):
            if kwargs.get("response_format") == {"type": "json_object"}:
                self.choice_calls.append(copy.deepcopy(kwargs["messages"]))
                content = json.dumps(CHOICE)
            else:
                self.task_calls.append(copy.deepcopy(kwargs["messages"]))
                content = "The suppliers are Northwind and Contoso, and their notice periods differ."
            return SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=content, refusal=None))],
                usage=None,
            )

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))
        monkeypatch.setattr(runner, "_resolve_model_workflow_client", lambda *args, **kwargs: (client, "gpt-4o", "aoai"))
        monkeypatch.setattr(runner, "_raise_if_workflow_run_cancelled", lambda *args, **kwargs: None)
        monkeypatch.setattr(runner, "get_settings", lambda *args, **kwargs: copy.deepcopy(SETTINGS))
        monkeypatch.setattr(
            runner, "_save_workflow_run_item_record",
            lambda wf, item: self.run_items.append(copy.deepcopy(item)) or item,
        )
        monkeypatch.setattr(runner, "_add_workflow_activity_thought", lambda *args, **kwargs: None)

        def documents(workflow, iterable, **kwargs):
            for document in DOCUMENTS:
                yield {"document": dict(document), "source": {"document_id": document["document_id"]}}

        monkeypatch.setattr(loop_inputs, "iter_workflow_loop_documents", documents)
        monkeypatch.setattr(loop_inputs, "reauthorize_workflow_loop_document", lambda workflow, entry, **kwargs: entry)

        real_retained = choice.retained_choice

        def retained(inputs, invoke, retain):
            self.choice_inputs.append(copy.deepcopy(inputs))
            return real_retained(inputs, invoke, retain)

        monkeypatch.setattr(choice, "retained_choice", retained)

        def document_action(workflow, settings, **kwargs):
            self.document_actions.append(copy.deepcopy(workflow.get("document_action") or {}))
            return {"reply": "Contract 1 gives 30 days' notice; contract 2 gives 60 days' notice.",
                    "token_usage": {}, "model_deployment_name": "gpt-4o", "provider": "aoai"}

        monkeypatch.setattr(runner, "_execute_document_action_workflow", document_action)
        monkeypatch.setattr(runner, "_initialize_document_run_items", lambda *args, **kwargs: None)
        monkeypatch.setattr(runner, "_build_run_item_activity_callback", lambda *args, **kwargs: None)

    def store(self, workflow):
        return self.runtime_store.WorkflowRuntimeStore(self.container, workflow, RUN_ID, clock=self.clock)

    def start(self, workflow):
        self.store(workflow).initialize(
            snapshot_ref={"storage": "cosmos", "schema_version": 1, "sha256": "a" * 64, "size_bytes": 100, "chunk_count": 1},
            definition_revision="b" * 64, actor_user_id=OWNER, request_id="request",
        )

    def controller(self, workflow):
        if workflow["definition_version"] == 3:
            return importlib.import_module("functions_workflow_structured_execution").StructuredWorkflowExecution
        return self.execution.DurableWorkflowExecution

    def execute(self, workflow, owner):
        """One worker pass: claim the run, run the real task sequence, release the claim."""
        store = self.store(workflow)
        with self.runtime_store.WorkflowRuntimeLease(store, owner_id=owner) as lease:
            execution = self.controller(workflow)(store, lease, workflow, RUN_ID, settings=SETTINGS)
            with self.execution.workflow_execution_scope(execution):
                return self.runner._execute_workflow_task_sequence(
                    copy.deepcopy(workflow), copy.deepcopy(SETTINGS), "conversation", RUN_ID, None, {},
                    actor_user_id=OWNER,
                )

    def run_to_approval(self, workflow):
        with pytest.raises(self.execution.WorkflowSuspended):
            self.execute(workflow, "worker-1")
        control = self.store(workflow).read()
        assert control["state"] == "waiting_approval", control
        return control

    def approve(self, workflow):
        store = self.store(workflow)
        control = store.read()
        gate = control["gate"]
        assert gate["kind"] == "approval", gate
        store.decide(
            expected_version=control["version"], gate_id=gate["id"], choice="approve",
            actor_user_id=OWNER, request_id="approve-request",
            prepare_repeat_grant=importlib.import_module("functions_workflow_repeat_state").prepare_repeat_grant,
        )


def resume_and_check(world, workflow, task_ids):
    """Approve the waiting task, resume with a new worker, and check the choice was not made again."""
    choices_before = len(world.choice_calls)
    actions_before = len(world.document_actions)
    task_calls_before = len(world.task_calls)
    world.approve(workflow)
    result = world.execute(workflow, "worker-2")
    control = world.store(workflow).read()
    assert control["state"] not in {"paused", "waiting_approval", "waiting_recovery"}, control.get("gate")
    # The completed task is not run again and the action-picking model is not asked again.
    assert len(world.choice_calls) == choices_before
    assert len(world.document_actions) == actions_before
    # Only the waiting task called the task model on the resumed pass.
    assert len(world.task_calls) == task_calls_before + 1
    assert [item["task_id"] for item in result["task_results"]] == task_ids
    assert all(item["status"] == "succeeded" for item in result["task_results"]), result["task_results"]
    return result


@pytest.mark.usefixtures("initialized_application")
@pytest.mark.parametrize("case", sorted(V2_CASES))
def test_a_version_2_run_resumes_past_its_completed_choose_task(monkeypatch, case):
    world = World(monkeypatch)
    workflow = V2_CASES[case]()
    world.start(workflow)
    world.run_to_approval(workflow)
    assert len(world.choice_calls) == 1 and len(world.document_actions) == 1
    original_inputs = world.choice_inputs[-1]

    resume_and_check(world, workflow, [task["id"] for task in workflow["tasks"]])

    # The resumed check fingerprinted exactly what the original pass fingerprinted.
    assert world.choice_inputs[-1] == original_inputs
    assert len(world.choice_inputs) == 2


def v3_workflow(*, with_contract):
    structured = importlib.import_module("test_workflow_structured_flow")
    notes = structured.task("notes")
    notes["instructions"] = "List the supplier names in the contracts."
    review = structured.task("review", inputs=[structured.binding("notes-node", name="notes")],
                             contract=TEXT_CONTRACT if with_contract else None)
    review["instructions"] = "Review the two supplier contracts and set out how their terms differ."
    review["document_action"] = choose_action()
    summary = structured.task("summary", inputs=[structured.binding("review-node", name="review")])
    summary["instructions"] = "Write a short summary of the review for the team."
    summary["approval"] = {"required": True, "message": "Approve the summary."}
    return {
        "id": "workflow", "user_id": OWNER, "name": "Contract review", "definition_version": 3,
        "durable_execution": True, "runner_type": "model", "chat_capabilities_enabled": False,
        "allow_url_access": False, "tasks": [notes, review, summary],
        "flow": {"id": "root", "outputs": [], "nodes": [
            {"id": "notes-node", "kind": "task", "task_id": "notes"},
            {"id": "review-node", "kind": "task", "task_id": "review"},
            {"id": "summary-node", "kind": "task", "task_id": "summary"},
        ]},
    }


@pytest.mark.usefixtures("initialized_application")
@pytest.mark.parametrize("with_contract", [False, True])
def test_a_version_3_run_resumes_past_its_completed_choose_task(monkeypatch, with_contract):
    structured = importlib.import_module("test_workflow_structured_flow")
    workflow, store, container, clock = structured.create_structured_runtime(
        v3_workflow(with_contract=with_contract), monkeypatch,
    )
    world = World(monkeypatch, container=container)
    world.clock = clock
    world.run_to_approval(workflow)
    assert len(world.choice_calls) == 1 and len(world.document_actions) == 1
    original_inputs = world.choice_inputs[-1]

    resume_and_check(world, workflow, ["notes", "review", "summary"])

    assert all(inputs == original_inputs for inputs in world.choice_inputs[1:]), world.choice_inputs


@pytest.mark.usefixtures("initialized_application")
@pytest.mark.parametrize("case", sorted(V2_CASES))
def test_a_run_waiting_at_deployment_resumes(monkeypatch, case):
    """A run whose choice the 1.0.277 runner saved, waiting for approval, resumes after the update."""
    saved = json.loads(SAVED_RUNS.read_text(encoding="utf-8"))[case]
    container = RuntimeContainer()
    for row in saved["rows"]:
        container.items[(row["run_id"], row["id"])] = copy.deepcopy(row)
    container.version = max(int(row["_etag"]) for row in saved["rows"])
    world = World(monkeypatch, container=container)
    workflow = V2_CASES[case]()
    assert world.store(workflow).read()["state"] == "waiting_approval"

    resume_and_check(world, workflow, [task["id"] for task in workflow["tasks"]])

    # The resumed check fingerprinted what the 1.0.277 runner saved.
    assert world.choice_inputs[-1] == saved["choice_inputs"]
