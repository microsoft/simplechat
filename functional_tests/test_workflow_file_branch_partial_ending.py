#!/usr/bin/env python3
# test_workflow_file_branch_partial_ending.py
"""
Functional test for a run that ends partly complete when a file cannot be made.
Version: 1.0.213
Implemented in: 1.0.211

This test ensures that a failure on a workflow's file branch (a file task, or a task only file
tasks read) never costs the whole run: under either error strategy the report and every other
file are kept, the file task whose content was not produced is skipped without starting, the
missing file is named with a closed reason and cause, and the run ends completed_partial with
partial_causes. A failure anywhere else still halts the run as before. From 1.0.213 a Merge
task's outcome is counted by the same rule: one with nothing to merge (not needed) leaves the run
complete, and one that failed makes it partly complete.
"""

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from functions_workflow_execution import workflow_execution_scope  # noqa: E402
from functions_workflow_flow import compile_workflow_flow  # noqa: E402
from functions_workflow_results import authorize_workflow_task_result_read, persist_workflow_task_result  # noqa: E402
from functions_workflow_runtime_store import WorkflowRuntimeLease  # noqa: E402
from functions_workflow_structured_execution import StructuredWorkflowExecution  # noqa: E402
from test_workflow_structured_flow import create_structured_runtime, task  # noqa: E402


def text_binding(node_id, name="input"):
    return {"name": name, "source": {"kind": "node_output", "node_id": node_id, "output": "text"},
            "required": True, "expected_kind": "text"}


def file_task(identifier, source_node):
    return {
        **task(identifier, inputs=[text_binding(source_node, "content")]),
        "output_contract": {"kind": "text"},
        "file_output": {
            "deliverable": {"id": identifier, "description": f"The {identifier}"},
            "output_format": "md", "profile": "prepared_text_v1",
        },
    }


def definition(*, strategy="halt", files=("memo",), report_reads_content=False):
    """A report, then per file a content task that reads the report and a file task that reads it.

    The hand-off's own shape (content written from the run's results, a file made from it, the
    report as the run's one output) with any number of files.
    """
    tasks, nodes = [task("report")], [{"id": "report-node", "kind": "task", "task_id": "report"}]
    for name in files:
        tasks.append(task(f"{name}-content", inputs=[text_binding("report-node")]))
        nodes.append({"id": f"{name}-content-node", "kind": "task", "task_id": f"{name}-content"})
        tasks.append(file_task(f"{name}-file", f"{name}-content-node"))
        nodes.append({"id": f"{name}-file-node", "kind": "task", "task_id": f"{name}-file"})
    outputs = [{"name": "report", "source": {"kind": "node_output", "node_id": "report-node", "output": "text"},
                "required": True, "expected_kind": "text"}]
    if report_reads_content:
        # The first file's content is also a declared output: it is no longer only a file's source.
        outputs.append({"name": "content", "source": {
            "kind": "node_output", "node_id": f"{files[0]}-content-node", "output": "text",
        }, "required": True, "expected_kind": "text"})
    return {
        "id": "workflow", "user_id": "owner", "definition_version": 3, "durable_execution": True,
        "runner_type": "model", "chat_capabilities_enabled": False,
        "error_handling": {"strategy": strategy, "retry_count": 0},
        "tasks": tasks,
        "flow": {"id": "root", "nodes": nodes, "outputs": outputs},
    }


def run(workflow, monkeypatch, *, fail_tasks=(), file_results=None):
    """Run the sequence with a model that fails for ``fail_tasks`` and a stub file renderer."""
    from test_workflow_task_result_handoff import build_inventory_run

    workflow, store, _, _ = create_structured_runtime(workflow, monkeypatch)
    runner, _, _, _, _, _ = build_inventory_run(1)
    calls = []
    files = []
    started = []

    def completion(**kwargs):
        calls.append(kwargs)
        if started[-1] in fail_tasks:
            raise RuntimeError("The model call failed.")
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=f"TEXT-{started[-1]}"))], usage=None)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completion)))

    def make_file(workflow, task, **kwargs):
        files.append(task["id"])
        return copy.deepcopy((file_results or {}).get(task["id"]) or {
            "reply": "Made the file.",
            "file_output": {"state": "delivered", "card": {"file_name": f"{task['id']}.md"}},
        }), list(kwargs.get("explicit_inputs") or [])

    original_save = runner["_save_workflow_task_run_item"]

    def save(workflow, run_id, task, status, *args, **kwargs):
        if status == "queued":
            started.append(task["id"])
        return original_save(workflow, run_id, task, status, *args, **kwargs)

    runner.update({
        "get_workflow_alert_signals": lambda: [],
        "_resolve_model_workflow_client": lambda *args, **kwargs: (
            runner["WorkflowModelClient"](client, "gpt-4.1", "aoai"), "gpt-4.1", "aoai",
        ),
        "persist_workflow_task_result": lambda envelope, **kwargs: persist_workflow_task_result(
            envelope, **{**kwargs, "settings": {"max_file_size_mb": 10}},
        ),
        "authorize_workflow_task_result_read": authorize_workflow_task_result_read,
        "_execute_workflow_file_output": make_file,
        "_save_workflow_task_run_item": save,
    })
    with WorkflowRuntimeLease(store, owner_id="dispatcher-worker") as lease:
        execution = StructuredWorkflowExecution(store, lease, workflow, "run")
        with workflow_execution_scope(execution):
            result = runner["_execute_workflow_task_sequence"](
                workflow, runner["get_settings"](), "conversation", "run", None, {}, actor_user_id="owner",
            )
    return result, started, files, store


def outcomes(result):
    return [
        (item["deliverable"]["id"], item["state"], item.get("reason"), item.get("source_task_id"))
        for item in result["deliverable_outcomes"]
    ]


def test_the_file_branch_is_the_file_tasks_and_what_only_they_read():
    compiled = compile_workflow_flow(definition(files=("memo", "brief")))
    assert compiled["file_branch"] == {
        "memo-content-node", "memo-file-node", "brief-content-node", "brief-file-node",
    }
    # The report is the run's output and every content task reads it, so it is never on it.
    assert "report-node" not in compiled["file_branch"]
    # Content that the run also declares as an output is not only a file's source.
    shared = compile_workflow_flow(definition(report_reads_content=True))
    assert shared["file_branch"] == {"memo-file-node"}


def test_a_failed_content_task_keeps_the_report_and_ends_partly_complete(monkeypatch):
    result, started, files, store = run(definition(), monkeypatch, fail_tasks={"memo-content"})
    assert result["workflow_outcome"] == {"status": "completed_partial", "success": True}
    assert result["partial_causes"] == ["files_not_delivered"]
    # The file task was skipped without starting: no model call, no render, no task result.
    assert started == ["report", "memo-content"]
    assert files == []
    assert [(item["task_id"], item["status"]) for item in result["task_results"]] == [
        ("report", "succeeded"), ("memo-content", "failed"),
    ]
    assert result["task_error_count"] == 1
    assert result["workflow_outputs"][0]["producer"]["node_id"] == "report-node"
    assert outcomes(result) == [("memo-file", "not_delivered", "source_not_produced", "memo-content")]
    assert result["deliverable_outcomes"][0]["cause"] == "workflow_task_exception"
    assert result["file_counts"] == {"delivered": 0, "not_delivered": 1}


def test_one_failed_file_leaves_the_other_files_delivered(monkeypatch):
    result, started, files, _ = run(
        definition(files=("memo", "brief", "notes")), monkeypatch, fail_tasks={"brief-content"},
    )
    assert result["workflow_outcome"]["status"] == "completed_partial"
    assert files == ["memo-file", "notes-file"]
    assert "brief-file" not in started
    assert outcomes(result) == [
        ("memo-file", "delivered", None, None),
        ("brief-file", "not_delivered", "source_not_produced", "brief-content"),
        ("notes-file", "delivered", None, None),
    ]
    assert result["file_counts"] == {"delivered": 2, "not_delivered": 1}


def test_every_file_failing_still_delivers_the_report(monkeypatch):
    result, _, files, _ = run(
        definition(files=("memo", "brief")), monkeypatch, fail_tasks={"memo-content", "brief-content"},
    )
    assert result["workflow_outcome"] == {"status": "completed_partial", "success": True}
    assert files == []
    assert result["workflow_outputs"][0]["producer"]["node_id"] == "report-node"
    assert result["file_counts"] == {"delivered": 0, "not_delivered": 2}


def test_content_that_is_not_accepted_ends_partly_complete(monkeypatch):
    workflow = definition()
    # The content task must return JSON; the model's plain text fails its output contract.
    content = next(item for item in workflow["tasks"] if item["id"] == "memo-content")
    content["output_contract"] = {"kind": "json"}
    memo = next(item for item in workflow["tasks"] if item["id"] == "memo-file")
    memo["inputs"] = [{"name": "content", "source": {
        "kind": "node_output", "node_id": "memo-content-node", "output": "json",
    }, "required": True, "expected_kind": "json"}]
    memo["file_output"].update(output_format="json", profile="structured_value_v1")
    result, started, files, _ = run(workflow, monkeypatch)
    assert result["workflow_outcome"] == {"status": "completed_partial", "success": True}
    assert files == []
    assert "memo-file" not in started
    assert outcomes(result) == [("memo-file", "not_delivered", "source_not_produced", "memo-content")]
    assert result["deliverable_outcomes"][0]["cause"] == "output_invalid"


def test_continue_strategy_ends_the_same_way(monkeypatch):
    result, started, files, _ = run(definition(strategy="continue"), monkeypatch, fail_tasks={"memo-content"})
    assert result["workflow_outcome"] == {"status": "completed_partial", "success": True}
    assert started == ["report", "memo-content"]
    assert outcomes(result) == [("memo-file", "not_delivered", "source_not_produced", "memo-content")]


def test_a_refused_render_ends_the_run_partly_complete(monkeypatch):
    refused = {"memo-file": {"reply": "Not delivered.", "file_output": {
        "state": "not_delivered", "reason": "render_refused:limit_exceeded",
    }}}
    result, _, files, _ = run(definition(), monkeypatch, file_results=refused)
    assert files == ["memo-file"]
    assert result["workflow_outcome"] == {"status": "completed_partial", "success": True}
    assert result["partial_causes"] == ["files_not_delivered"]
    assert outcomes(result) == [("memo-file", "not_delivered", "render_refused:limit_exceeded", None)]


def test_a_delivered_file_leaves_the_run_complete(monkeypatch):
    result, _, files, _ = run(definition(), monkeypatch)
    assert files == ["memo-file"]
    assert result["workflow_outcome"] == {"status": "completed", "success": True}
    assert "partial_causes" not in result
    assert result["file_counts"] == {"delivered": 1, "not_delivered": 0}


MERGE_TASK = {"id": "merge-sales", "document_action": {"type": "merge", "merge_kind": "pdf", "output_format": "pdf",
                                                      "output_file_name": "Board pack"}}


@pytest.mark.parametrize(("merge_item", "status", "counts"), [
    # Nothing to merge: no file was due, so the run is whole.
    ({"status": "succeeded", "result": {"file_output": {"state": "not_needed", "reason": "nothing_to_merge"}}},
     "completed", {"delivered": 1, "not_delivered": 0}),
    # A merge that failed while the run went on is a file not delivered.
    ({"status": "failed", "error_code": "selected_file_unavailable"},
     "completed_partial", {"delivered": 1, "not_delivered": 1}),
])
def test_a_merge_outcome_is_counted_by_the_same_rule(monkeypatch, merge_item, status, counts):
    import functions_workflow_deliverables as deliverables

    real = deliverables.workflow_deliverable_outcomes

    def with_merge(workflow, task_results=None):
        return [*real(workflow, task_results), deliverables.workflow_merge_outcome(MERGE_TASK, merge_item)]

    monkeypatch.setattr(deliverables, "workflow_deliverable_outcomes", with_merge)
    result, _, _, _ = run(definition(), monkeypatch)
    assert result["workflow_outcome"] == {"status": status, "success": True}
    assert result["file_counts"] == counts
    assert ("partial_causes" in result) is (status == "completed_partial")


def test_a_failed_report_still_halts_the_run(monkeypatch):
    with pytest.raises(Exception):
        run(definition(), monkeypatch, fail_tasks={"report"})


def test_content_the_run_also_outputs_still_halts_the_run(monkeypatch):
    with pytest.raises(Exception):
        run(definition(report_reads_content=True), monkeypatch, fail_tasks={"memo-content"})


def test_a_file_task_inside_a_loop_is_not_on_the_file_branch():
    from functions_workflow_flow import _file_branch

    catalogue = {"collect": {}, "loop-file": {"file_output": {}}, "file": {"file_output": {}}}
    task_nodes = {"collect": "collect-node", "loop-file": "loop-file-node", "file": "file-node"}
    dependencies = {"loop-file-node": [("collect-node", "text")], "file-node": [("collect-node", "text")]}
    branch = _file_branch(catalogue, task_nodes, dependencies, {"loop-file-node": ["each"]})
    # Inside a loop the run's own per-item rules stay; a producer read there is not only a file's.
    assert branch == {"file-node"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
