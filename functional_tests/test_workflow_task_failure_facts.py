#!/usr/bin/env python3
# test_workflow_task_failure_facts.py
"""
Functional test for durable workflow task failures: the document run item write and failure facts.
Version: 1.0.207
Implemented in: 1.0.207

This test ensures that:

* an accepted hand-off runs its per-document Analyze task through the runner's real document
  action path, including the real document run item write into the run's journal, and completes
  (run 23, TRIB-10: that write was refused as ``identity_mismatch`` for every document that did
  not come from File Sync, so every durable Analyze or Compare task failed on its first write);
* a document run item keeps File Sync's workspace in its own fields and never in the journal's
  identity fields;
* an exception no policy names, in a task that can act only inside the run's checkpoints, is
  recorded with typed facts and a WARNING record and ends the task, with no recovery gate;
* a failure that repeats on the same inputs is recorded as terminal;
* a task that recorded a possible effect before failing (a queued background run) still waits at
  a recovery gate, and the gate carries the failure facts;
* replay safety is derived from the task: Analyze and Compare on a model with no chat capabilities
  and no Microsoft 365 source are effect-free; an agent runner, chat capabilities or Microsoft 365
  are not.

Only the edges are faked, as in test_workflow_handoff_end_to_end.py: Cosmos containers, the model,
the analysis itself, document enumeration and the lease heartbeat. The runner's dispatch, its
document run items and the runtime journal are real.
"""

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
for _path in (APP_ROOT, ROOT / "functional_tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest  # noqa: E402

from test_orchestration_harness_routes import modules  # noqa: E402,F401
from test_orchestration_workflow_handoff_routes import (  # noqa: E402
    accept,
    expect,
    hw,  # noqa: F401
    query_loop,
    seed_handoff_run,
    stored_runs,
    stored_workflow,
)
from test_orchestration_workflow_proposal_routes import OWNER, login  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_workflow_handoff_end_to_end import FINDING, WORKFLOW_CONVERSATION, drive, e2e  # noqa: E402,F401


MINIMUM_VERSION = "1.0.207"


def _start(e2e, count=1):
    hw = e2e.hw
    e2e.use_documents(count)
    seed_handoff_run(hw, loop=query_loop(hw))
    login(hw)
    expect(accept(hw), 201)
    runs = stored_runs(hw)
    assert len(runs) == 1, runs
    return runs[0]["id"]


def _real_document_action(e2e, monkeypatch, action):
    """Keep the runner's real dispatch, faking only the analysis the document action runs."""
    runner = e2e.runner
    monkeypatch.setattr(runner, "_execute_workflow_dispatch", e2e.real_dispatch)
    calls = []

    def document_action(workflow, settings, **kwargs):
        config = workflow.get("document_action") or {}
        calls.append(list(config.get("document_ids") or []))
        return action(workflow, config, kwargs)

    monkeypatch.setattr(runner, "_execute_document_action_workflow", document_action)
    # The answer check is a model call of its own, with its own tests; the fixture's model does
    # not answer it.
    monkeypatch.setattr(
        runner, "_check_workflow_completeness", lambda result, envelope, **kwargs: (result, envelope),
    )
    return calls


def _analysis_result(e2e, workflow, config):
    native = sys.modules["functions_native_analysis_results"]
    key = config["document_ids"][0]
    source = e2e.sources[key]
    result = native.adapt_native_analysis_result(
        user_id=OWNER, conversation_id=WORKFLOW_CONVERSATION, source=source,
        complete_output={
            "status": "completed", "source_file_name": source["file_name"],
            "source_authorization": {"source": "workspace"}, "kind": "records",
            "value": [{"finding": FINDING}],
        },
        source_resolver=lambda values, **kwargs: [
            {**e2e.sources[value if isinstance(value, str) else value["document_id"]],
             "authorization_status": "authorized"} for value in values
        ],
        analysis_producer=copy.deepcopy(workflow.get("_analysis_producer")),
    )
    return {"reply": result["reply"], "analysis_result": result}


def _journal_rows_for(e2e, run_id):
    """Every record the run's journal partition holds, as saved."""
    return [copy.deepcopy(row) for (partition, _id), row in e2e.journal.items.items() if partition == run_id]


def _document_items(e2e, run_id):
    return [item for item in _journal_rows_for(e2e, run_id) if item.get("item_type") == "document"]


def _runtime(e2e, run_id):
    return e2e.make_store(stored_workflow(e2e.hw), run_id).read()


def _unit_failures(e2e):
    return [
        entry for entry in e2e.logs if "[WORKFLOW_RUNTIME] Task unit failed." in entry["message"]
    ]


def test_a_handoff_analyze_writes_its_document_run_items_and_completes(e2e, monkeypatch):
    calls = _real_document_action(
        e2e, monkeypatch, lambda workflow, config, kwargs: _analysis_result(e2e, workflow, config),
    )
    run_id = _start(e2e, count=2)

    _continuations, state = drive(e2e, run_id)

    assert state == "completed", _runtime(e2e, run_id)
    assert sorted(ids[0] for ids in calls) == sorted(e2e.keys), calls
    items = _document_items(e2e, run_id)
    assert {item["document_id"] for item in items} == set(e2e.keys), items
    for item in items:
        # The journal's identity, never File Sync's workspace, is in scope_type and scope_id.
        assert (item["scope_type"], item["scope_id"]) == ("personal", OWNER), item
        assert item["file_sync_scope_type"] is None and item["file_sync_scope_id"] is None, item
        assert item["source"] == "workflow", item
    assert not _unit_failures(e2e), _unit_failures(e2e)


def test_an_unnamed_failure_in_an_effect_free_task_is_recorded_and_ends_without_a_gate(e2e, monkeypatch):
    def fail(workflow, config, kwargs):
        raise RuntimeError("an internal detail that must not be recorded")

    _real_document_action(e2e, monkeypatch, fail)
    run_id = _start(e2e)

    _continuations, state = drive(e2e, run_id)

    runtime = _runtime(e2e, run_id)
    assert state == "failed", runtime
    assert runtime.get("gate") in (None, {}), runtime.get("gate")
    records = _unit_failures(e2e)
    assert len(records) == 1, records
    extra = records[0]["extra"]
    facts = json.loads(extra)
    assert {name: facts.get(name) for name in (
        "decision", "error_code", "exception_type", "effect_certainty", "terminal_failure", "unit_kind",
    )} == {
        "decision": "retry", "error_code": "workflow_task_exception", "exception_type": "RuntimeError",
        "effect_certainty": "none", "terminal_failure": False, "unit_kind": "task",
    }, facts
    assert "an internal detail" not in extra and run_id not in extra, extra
    task_items = [item for item in _journal_rows_for(e2e, run_id) if item.get("item_type") == "task"]
    failed = [item for item in task_items if item.get("status") == "failed"]
    assert failed, task_items


def test_a_failure_that_repeats_on_the_same_inputs_is_terminal(e2e, monkeypatch):
    access = sys.modules["functions_analysis_access"]

    def fail(workflow, config, kwargs):
        raise access.AnalysisResultUnavailable("analysis_source_manifest_invalid")

    _real_document_action(e2e, monkeypatch, fail)
    run_id = _start(e2e)

    _continuations, state = drive(e2e, run_id)

    assert state == "failed", _runtime(e2e, run_id)
    records = _unit_failures(e2e)
    assert len(records) == 1, records
    facts = json.loads(records[0]["extra"])
    assert (facts["decision"], facts["terminal_failure"], facts["error_code"]) == (
        "fail", True, "analysis_source_manifest_invalid",
    ), facts


def test_a_task_that_recorded_an_effect_waits_at_a_gate_with_its_facts(e2e, monkeypatch):
    execution = sys.modules["functions_workflow_execution"]

    def fail(workflow, config, kwargs):
        execution.note_workflow_effect()
        raise RuntimeError("failed after queuing background work")

    _real_document_action(e2e, monkeypatch, fail)
    run_id = _start(e2e)

    e2e.runtime_worker.continue_durable_workflow_run(stored_workflow(e2e.hw), run_id)

    runtime = _runtime(e2e, run_id)
    assert runtime["state"] == "waiting_recovery", runtime
    gate = runtime["gate"]
    assert (gate["kind"], gate["error_code"], gate["effect_certainty"]) == (
        "recovery", "workflow_task_exception", "possible",
    ), gate
    assert gate["exception_type"] == "RuntimeError", gate
    records = _unit_failures(e2e)
    assert len(records) == 1 and json.loads(records[0]["extra"])["decision"] == "gate", records


@pytest.mark.parametrize(("task", "effect_free"), [
    ({"runner_type": "model", "document_action": {"type": "analyze"}}, True),
    ({"runner_type": "model", "document_action": {"type": "comparison"}}, True),
    ({"runner_type": "model", "document_action": {"type": "none"}}, True),
    ({"runner_type": "model"}, True),
    ({"runner_type": "agent", "document_action": {"type": "merge"}}, True),
    ({"runner_type": "model", "chat_execution": {"mode": "orchestration"}}, True),
    ({"runner_type": "agent", "document_action": {"type": "analyze"}}, False),
    ({"runner_type": "model", "chat_capabilities_enabled": True, "document_action": {"type": "analyze"}}, False),
    ({"runner_type": "model", "task_m365_sources": [{"kind": "mail"}], "document_action": {"type": "analyze"}}, False),
    ({"runner_type": "model", "document_action": {"type": "search"}}, False),
], ids=[
    "analyze", "compare", "no-action", "no-action-config", "merge-on-agent", "chat-execution-child",
    "agent-analyze", "chat-capabilities", "microsoft-365", "search",
])
def test_replay_safety_is_derived_from_the_task(modules, task, effect_free):
    runner = sys.modules.get("functions_workflow_runner")
    if runner is None:
        import importlib

        runner = importlib.import_module("functions_workflow_runner")
    assert runner._workflow_task_effect_free(task) is effect_free


def test_failure_facts_never_come_back_empty(modules):
    import importlib

    errors = importlib.import_module("functions_workflow_policy_errors")
    store = importlib.import_module("functions_workflow_runtime_store")

    unnamed = errors.workflow_task_failure(ValueError("x"), task_effect="none")
    assert unnamed == {
        "error": errors.WORKFLOW_TASK_EXCEPTION_MESSAGE, "error_code": "workflow_task_exception",
        "failure_phase": "execution", "effect_certainty": "none", "terminal_failure": False,
        "exception_type": "ValueError",
    }, unnamed
    record = errors.workflow_task_failure(
        store.WorkflowRuntimeConflict("identity_mismatch", "Workflow runtime record identity does not match this journal."),
        task_effect="none",
    )
    assert (record["error_code"], record["terminal_failure"]) == ("identity_mismatch", True), record
    lost = errors.workflow_task_failure(store.WorkflowRuntimeConflict("ownership_lost"), task_effect="none")
    assert (lost["error_code"], lost["terminal_failure"]) == ("ownership_lost", False), lost
    acted = errors.workflow_task_failure(ValueError("x"), task_effect="none", recorded_effect="possible")
    assert (acted["effect_certainty"], acted["terminal_failure"]) == ("possible", False), acted
    policy = errors.workflow_task_failure(errors.WorkflowPolicyError("some_policy", "Refused."), task_effect="possible")
    assert (policy["effect_certainty"], policy["terminal_failure"]) == ("none", True), policy


def test_version_is_at_least_the_fix_release():
    assert_app_version_at_least(MINIMUM_VERSION)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
