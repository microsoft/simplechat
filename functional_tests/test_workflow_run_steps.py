#!/usr/bin/env python3
# test_workflow_run_steps.py
"""
Functional test for the run's step-by-step view.
Version: 1.0.299
Implemented in: 1.0.299

This test ensures that a workflow run is summed up as one status per step box: a structured run
from its real execution journal (the runner writes it, the run history reads it back with its
access checks), and a plain run from its task items. Decisions count the path each pass took,
loops count their items, skipped paths say why, a step the run never reached says so, and an
answer delivered with points to confirm is counted on its step.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

import functions_workflow_execution_history as history  # noqa: E402
from functions_workflow_execution_history import workflow_execution_summary_entries  # noqa: E402
from functions_workflow_run_steps import (  # noqa: E402
    MAX_STEP_EXECUTIONS, STEP_STATE_BY_RAW, step_state, summarize_execution_steps, summarize_task_items,
    workflow_run_steps,
)
from functions_workflow_runtime_contract import ALL_STATES  # noqa: E402
from test_workflow_structured_flow import definition, run_flow, runtime  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / "application" / "single_app" / "route_backend_workflows.py"
LOGIC = Path(__file__).with_name("test_workflow_run_steps_logic.mjs")


@pytest.fixture(autouse=True)
def journal_store(monkeypatch, request):
    """The run history reads the fixture's own store, as the deployed one reads the run's container."""
    history._proven.clear()
    if "runtime" in request.fixturenames:
        store = request.getfixturevalue("runtime")[1]
        monkeypatch.setattr("functions_workflow_execution_history.workflow_runtime_store", lambda *_: store)


def structured_steps(workflow, store, run=None, since=None):
    run = run or {"id": "run", "status": "completed", "definition_version": 3, "durable_execution": True,
                  "definition_revision": workflow["definition_revision"]}
    return workflow_run_steps(
        workflow, run,
        read_journal=lambda since, marker_of: workflow_execution_summary_entries(
            workflow, "run", reader_user_id="owner", limit=5000, since=since, marker_of=marker_of,
        ),
        read_runtime=lambda: None,
        read_items=lambda: pytest.fail("A structured run is read from its journal."),
        since=since,
    )


def journal(entries, definition=None, partial=False):
    """A read_journal that returns fixed entries, for the summary's own rules."""
    definition = definition or {"definition_version": 3, "tasks": [], "flow": {"id": "root", "nodes": []}}
    return lambda since, marker_of: {"executions": entries, "partial": partial, "definition": definition,
                                     "marker": "m1"}


@pytest.mark.parametrize("yes", [True, False])
def test_a_structured_run_has_one_row_per_step_from_its_real_journal(runtime, yes):
    workflow, store, _, _ = runtime
    run_flow(workflow, store, yes=yes)
    response = structured_steps(workflow, store)
    steps = {row["id"]: row for row in response["steps"]}

    assert response["structured"] is True and response["partial"] is False
    assert response["definition"]["flow"]["id"] == "root"
    assert [task["id"] for task in response["definition"]["tasks"]] == ["report", "no", "yes", "classify"]
    assert "instructions" not in response["definition"]["tasks"][0]
    assert steps["classify-node"]["state"] == "done"
    assert steps["choice"]["state"] == "done"
    assert (steps["choice"]["yes"], steps["choice"]["no"]) == ((1, 0) if yes else (0, 1))
    taken, passed = ("yes-node", "no-node") if yes else ("no-node", "yes-node")
    assert steps[taken]["state"] == "done"
    assert steps[passed]["state"] == "skipped" and steps[passed]["skip_reason"] == "unselected_branch"
    assert steps["report-node"]["state"] == "done"
    assert steps["report-node"]["started_at"] and steps["report-node"]["completed_at"]
    assert response["changed_since"] is False


def test_a_run_drawn_from_its_snapshot_says_when_the_workflow_changed_since(runtime):
    workflow, store, _, _ = runtime
    run_flow(workflow, store)
    run = {"id": "run", "status": "completed", "definition_version": 3, "durable_execution": True,
           "definition_revision": workflow["definition_revision"]}
    changed = {**workflow, "tasks": [{**task, "name": task["id"] + " renamed"} for task in workflow["tasks"]]}
    response = structured_steps(changed, store, run)
    assert response["changed_since"] is True
    # The definition drawn is still the one that ran.
    assert all(not task["name"].endswith("renamed") for task in response["definition"]["tasks"])


def test_steps_never_reached_have_no_row_and_a_run_paused_midway_counts_what_ran(runtime):
    workflow, store, _, _ = runtime
    with pytest.raises(SystemExit):
        run_flow(workflow, store, crash_after_choice=True)
    steps = {row["id"]: row for row in structured_steps(workflow, store)["steps"]}
    assert steps["classify-node"]["state"] == "done"
    assert "report-node" not in steps


def test_loop_items_decisions_skips_and_points_to_confirm_fold_into_one_row():
    gaps = {"task_completeness": {"status": "incomplete", "delivered_with_gaps": True}}
    entries = [
        {"node_id": "each", "node_kind": "for_each", "state": "completed", "started_at": "2026-12-18T06:00:00Z"},
        *[{"node_id": "summarize", "node_kind": "task", "state": "completed", "iteration_path": [{"index": i}],
           "started_at": f"2026-12-18T06:0{i}:00Z", "completed_at": f"2026-12-18T06:0{i}:30Z",
           **({"workflow_result": gaps} if i == 2 else {})} for i in range(3)],
        {"node_id": "summarize", "node_kind": "task", "state": "running", "iteration_path": [{"index": 3}]},
        {"node_id": "risky", "node_kind": "if", "state": "completed", "decision": {"choice": "then"}},
        {"node_id": "risky", "node_kind": "if", "state": "completed", "decision": {"choice": "else"}},
        {"node_id": "risky", "node_kind": "if", "state": "completed", "decision": {"choice": "else"}},
        {"node_id": "memo", "node_kind": "task", "state": "waiting_approval"},
        {"node_id": "memo", "node_kind": "task", "state": "skipped", "reason_code": "unselected_branch"},
        {"node_id": "jump", "node_kind": "route", "state": "completed", "decision": {"target": {"node_id": "end"}}},
        {"node_id": "jump", "node_kind": "route", "state": "completed", "decision": {"target": None}},
        {"node_id": "file", "node_kind": "task", "state": "failed", "error": "The folder could not be read.",
         "error_code": "source_unavailable"},
    ]
    steps = summarize_execution_steps(entries)
    assert steps["summarize"]["state"] == "running"
    assert (steps["summarize"]["total"], steps["summarize"]["done"], steps["summarize"]["running"]) == (4, 3, 1)
    assert steps["summarize"]["points_to_confirm"] == 1
    assert steps["summarize"]["started_at"] == "2026-12-18T06:00:00Z"
    assert steps["summarize"]["completed_at"] == "2026-12-18T06:02:30Z"
    assert (steps["risky"]["yes"], steps["risky"]["no"]) == (1, 2)
    assert steps["memo"]["state"] == "waiting" and steps["memo"]["skip_reason"] == "unselected_branch"
    assert (steps["jump"]["skipped_ahead"], steps["jump"]["no"]) == (1, 1)
    assert steps["file"]["state"] == "failed"
    assert steps["file"]["error"] == {"message": "The folder could not be read.", "code": "source_unavailable"}


def test_a_step_keeps_at_most_a_bounded_list_of_its_executions():
    entries = [{"node_id": "each-task", "state": "completed", "execution_id": f"e{i}"} for i in range(MAX_STEP_EXECUTIONS + 5)]
    row = summarize_execution_steps(entries)["each-task"]
    assert row["total"] == MAX_STEP_EXECUTIONS + 5 and len(row["executions"]) == MAX_STEP_EXECUTIONS


@pytest.mark.parametrize("raw, word", [
    ("succeeded", "done"), ("completed", "done"), ("completed_partial", "done"),
    ("waiting_approval", "waiting"), ("waiting_output", "waiting"), ("paused", "waiting"),
    ("awaiting_sign_in", "waiting"), ("failed", "failed"), ("cancelled", "failed"), ("invalid", "failed"),
    ("incomplete", "failed"), ("skipped", "skipped"), ("running", "running"), ("queued", "running"),
    ("cancelling", "running"), ("something_new", "unknown"), ("", "not_reached"), (None, "not_reached"),
])
def test_states_are_named_in_one_word(raw, word):
    assert step_state(raw) == word


def test_every_state_the_runtime_contract_defines_is_named():
    """A state added to the contract must be named here, or the run view says it can't read it."""
    assert sorted(ALL_STATES - set(STEP_STATE_BY_RAW)) == []


def test_a_finished_task_that_ended_invalid_or_incomplete_is_not_shown_running():
    rows = summarize_task_items([
        {"item_type": "task", "task_id": "a", "status": "invalid"},
        {"item_type": "task", "task_id": "b", "status": "incomplete", "error": "Two sources were missing."},
        {"item_type": "task", "task_id": "c", "status": "waiting_output"},
        {"item_type": "task", "task_id": "d", "status": "made_up_state"},
    ])
    assert rows["a"]["state"] == "failed" and rows["a"]["error"]["message"].startswith("Its result did not match")
    assert rows["b"]["state"] == "failed" and rows["b"]["error"]["message"] == "Two sources were missing."
    assert rows["c"]["state"] == "waiting" and rows["c"]["gate_kind"] == "output"
    assert rows["d"]["state"] == "unknown" and rows["d"]["running"] == 0


def test_a_plain_run_is_read_from_its_task_items_in_the_order_they_ran():
    items = [
        {"item_type": "task", "task_id": "b", "task_order": 2, "label": "Review", "status": "failed",
         "error": "Model unavailable."},
        {"item_type": "task", "task_id": "a", "task_order": 1, "label": "Collect", "status": "succeeded",
         "workflow_result": {"task_completeness": {"status": "incomplete", "delivered_with_gaps": True}}},
        {"item_type": "event", "task_id": "a"},
    ]
    workflow = {"id": "wf", "definition_version": 2, "tasks": [
        {"id": "a", "name": "Now named differently", "order": 1}, {"id": "b", "name": "Review", "order": 2},
        {"id": "c", "name": "Draft", "order": 3}, {"id": "d", "name": "Send", "order": 4},
    ]}
    response = workflow_run_steps(
        workflow, {"id": "run", "status": "failed"},
        read_journal=lambda *_: pytest.fail("A plain run has no journal."),
        read_runtime=lambda: pytest.fail("A classic run has no runtime."),
        read_items=lambda: items,
    )
    assert response["structured"] is False and response["runtime"] is None
    # The tasks after the one that stopped the run are drawn too, as not reached (no row).
    assert [(task["id"], task["name"]) for task in response["definition"]["tasks"]] == [
        ("a", "Collect"), ("b", "Review"), ("c", "Draft"), ("d", "Send"),
    ]
    assert {row["id"] for row in response["steps"]} == {"a", "b"}
    steps = {row["id"]: row for row in response["steps"]}
    assert steps["a"]["state"] == "done" and steps["a"]["points_to_confirm"] == 1
    assert steps["b"]["state"] == "failed" and steps["b"]["error"]["message"] == "Model unavailable."


def test_summarize_task_items_ignores_rows_that_are_not_tasks():
    assert summarize_task_items([{"item_type": "event", "task_id": "a"}, {"item_type": "task"}]) == {}


def test_a_very_long_run_is_marked_partial_instead_of_read_without_end(runtime):
    workflow, store, _, _ = runtime
    run_flow(workflow, store)
    entries = workflow_execution_summary_entries(workflow, "run", reader_user_id="owner", limit=2)
    assert entries["partial"] is True and len(entries["executions"]) == 2
    response = workflow_run_steps(
        {"id": "wf"}, {"id": "run", "definition_version": 3, "durable_execution": True},
        read_journal=journal([{"node_id": "n", "state": "completed"}] * 4, partial=True),
        read_runtime=lambda: {"state": "running", "version": 3}, read_items=lambda: [],
    )
    assert response["partial"] is True and response["steps"][0]["total"] == 4
    assert response["runtime"] == {"state": "running", "version": 3}


def test_an_unchanged_run_is_answered_from_its_marker_and_a_changed_one_is_read_again(runtime):
    workflow, store, _, _ = runtime
    run_flow(workflow, store)
    first = structured_steps(workflow, store)
    assert first["marker"] and first["steps"]
    rows, snapshot = store.journal_rows, store.run_definition
    store.journal_rows = lambda *_a, **_k: pytest.fail("An unchanged run is not read again.")
    store.run_definition = lambda: pytest.fail("An unchanged run's snapshot is not read again.")
    assert structured_steps(workflow, store, since=first["marker"]) == {
        "run": first["run"], "unchanged": True, "marker": first["marker"],
    }
    store.journal_rows, store.run_definition = rows, snapshot
    # A run whose status moved on is read again, even with the journal unchanged.
    moved = {"id": "run", "status": "failed", "definition_version": 3, "durable_execution": True,
             "definition_revision": workflow["definition_revision"]}
    again = structured_steps(workflow, store, run=moved, since=first["marker"])
    assert "unchanged" not in again and again["marker"] != first["marker"] and again["steps"] == first["steps"]


def test_each_record_version_is_proven_once_per_reader(runtime, monkeypatch):
    workflow, store, _, _ = runtime
    run_flow(workflow, store)
    proofs = []
    real = history.authorize_execution_payload

    def counted(*args, **kwargs):
        proofs.append((args[2]["execution_id"], kwargs["reader_user_id"]))
        return real(*args, **kwargs)

    monkeypatch.setattr(history, "authorize_execution_payload", counted)
    entries = workflow_execution_summary_entries(workflow, "run", reader_user_id="owner", limit=5000)
    assert len(proofs) == len(entries["executions"]) > 0
    workflow_execution_summary_entries(workflow, "run", reader_user_id="owner", limit=5000)
    assert len(proofs) == len(entries["executions"]), "Proven records are not proven again."
    workflow_execution_summary_entries(workflow, "run", reader_user_id="someone-else", limit=5000)
    assert len(proofs) == 2 * len(entries["executions"]), "Another reader's read proves each record itself."


def test_a_read_that_checked_a_publication_keeps_no_proofs(runtime, monkeypatch):
    workflow, store, _, _ = runtime
    run_flow(workflow, store)
    real = history.authorize_execution_payload

    def with_publication(*args, **kwargs):
        kwargs["authorization"].publications["p"] = {"publication": "p"}
        return real(*args, **kwargs)

    monkeypatch.setattr(history, "authorize_execution_payload", with_publication)
    workflow_execution_summary_entries(workflow, "run", reader_user_id="owner", limit=5000)
    assert not history._proven


def five_step_loop():
    """A For each whose body is five steps in a row, the review's costly case."""
    import test_workflow_for_each_execution as loops
    from test_workflow_structured_flow import binding, task

    workflow = loops.loop_definition()
    contract = workflow["tasks"][0]["output_contract"]
    nodes = workflow["flow"]["nodes"][1]["body"]["nodes"]
    previous = "body-node"
    for index in range(2, 6):
        task_id = f"step{index}"
        workflow["tasks"].append(task(task_id, inputs=[binding(previous, "rows", "records")], contract=contract))
        nodes.append({"id": f"{task_id}-node", "kind": "task", "task_id": task_id})
        previous = f"{task_id}-node"
    workflow["flow"]["nodes"][1]["body"]["outputs"] = [binding(previous, "findings", "records")]
    return loops, workflow


def test_a_poll_reads_the_journal_once_and_little_when_little_changed(monkeypatch):
    loops, definition = five_step_loop()
    workflow, store, container, _ = loops.loop_runtime(monkeypatch, definition=definition)
    loops.execute_loop(workflow, store, [{"id": index} for index in range(20)])
    counts = {"reads": 0, "queries": 0}
    read, query = container.read_item, container.query_items

    def counted_read(*args, **kwargs):
        counts["reads"] += 1
        return read(*args, **kwargs)

    def counted_query(*args, **kwargs):
        counts["queries"] += 1
        return query(*args, **kwargs)

    container.read_item, container.query_items = counted_read, counted_query
    first = structured_steps(workflow, store)
    executions = store.read()["journal_counts"]["execution"]
    assert executions > 100 and sum(row["total"] for row in first["steps"]) == executions
    # One journal query, however many executions; the records are proven from the rows it returned.
    assert counts["queries"] == 1
    counts.update(reads=0, queries=0)
    assert structured_steps(workflow, store, since=first["marker"])["unchanged"] is True
    assert counts == {"reads": 1, "queries": 0}
    counts.update(reads=0, queries=0)
    # A run that changed is read again, but records already proven are not proven again.
    moved = {"id": "run", "status": "failed", "definition_version": 3, "durable_execution": True,
             "definition_revision": workflow["definition_revision"]}
    structured_steps(workflow, store, run=moved, since=first["marker"])
    assert counts["queries"] == 1 and counts["reads"] <= 4


def test_a_queued_run_that_has_not_started_is_drawn_with_nothing_reached():
    from functions_workflow_runtime_contract import WorkflowRuntimeConflict

    def not_started(*_args):
        raise WorkflowRuntimeConflict("not_found", "Workflow runtime control was not found.")

    workflow = {"id": "wf", "definition_version": 3, "tasks": [{"id": "a", "name": "A", "instructions": "secret"}],
                "flow": {"id": "root", "nodes": [{"id": "a-node", "kind": "task", "task_id": "a"}]}}
    response = workflow_run_steps(
        workflow, {"id": "run", "status": "queued", "definition_version": 3, "durable_execution": True},
        read_journal=not_started, read_runtime=not_started, read_items=lambda: [],
    )
    assert response["steps"] == [] and response["runtime"] is None
    assert response["definition"]["flow"]["id"] == "root"
    assert "instructions" not in response["definition"]["tasks"][0]


def test_any_other_runtime_conflict_is_not_hidden():
    from functions_workflow_runtime_contract import WorkflowRuntimeConflict

    def conflict(*_args):
        raise WorkflowRuntimeConflict("identity_mismatch")

    with pytest.raises(WorkflowRuntimeConflict):
        workflow_run_steps(
            {"id": "wf"}, {"id": "run", "definition_version": 3, "durable_execution": True},
            read_journal=conflict, read_runtime=conflict, read_items=lambda: [],
        )


def test_both_routes_check_access_and_are_never_cached():
    source = ROUTES.read_text(encoding="utf-8")
    tree = ast.parse(source)
    routes = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in {"get_user_workflow_run_steps", "get_group_workflow_run_steps"}:
            routes[node.name] = [ast.unparse(item) for item in node.decorator_list]
    assert set(routes) == {"get_user_workflow_run_steps", "get_group_workflow_run_steps"}
    for decorators in routes.values():
        assert decorators[0].startswith("bp.route(") and "/runs/<run_id>/steps" in decorators[0]
        assert decorators[1] == "swagger_route(security=get_auth_security())"
        assert "login_required" in decorators and "user_required" in decorators
    helper = next(node for node in ast.walk(tree)
                  if isinstance(node, ast.FunctionDef) and node.name == "_workflow_run_steps_response")
    assert "_assert_workflow_flow_reader_scope" in ast.unparse(helper)
    assert "'run_steps'" in source


def test_the_run_views_words_and_tones():
    """The browser's words for each step come from lib/workflowRunSteps.ts, run under Node."""
    completed = subprocess.run(
        ["node", str(LOGIC)], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
    )
    assert completed.returncode == 0, completed.stdout[-4000:] + completed.stderr[-2000:]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
