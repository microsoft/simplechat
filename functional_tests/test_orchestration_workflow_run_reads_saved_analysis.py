#!/usr/bin/env python3
# test_orchestration_workflow_run_reads_saved_analysis.py
"""
Functional test for a chat plan reading a saved workflow run whose tasks saved analyses.
Version: 1.0.313
Implemented in: 1.0.313

This test ensures that the result a chat plan reads from a saved workflow run (a run the plan
waited for, or a workflow_results step) includes the text of every task that saved an analysis.

Run 26 (WF-06, WF-10): "Run it now" waited for the run, and the run finished, but every task of
it saved an analysis (agent and model tasks alike). The plan's reader returned those tasks as
saved analyses and no excerpts, the plan read that as ``analysis_only`` ("a plan can't read
yet"), released the result to the chat post-back, and the answer step was told only that the
result is posted separately. The answers said the reviewers' findings and the telemetry were
missing.

The run shapes below are the saved WF-06 and WF-10 runs read from the beta, scrubbed: every id
replaced, every text replaced by synthetic text of the same length. What was kept is what the
reader branches on: each task row's ``workflow_result`` summary, each manifest's outputs, its
``consumed_inputs`` chain and whether it has ``analysis_access``.
"""

import os
import sys
from copy import deepcopy

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "application", "single_app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from azure.core.exceptions import ResourceNotFoundError  # noqa: E402
from azure.cosmos._cosmos_responses import CosmosDict  # noqa: E402

import functions_workflow_result_reader as reader  # noqa: E402
from functions_saved_analysis_input import SavedAnalysisInput  # noqa: E402
from functions_workflow_result_followup import fence_workflow_result, new_fence_nonce  # noqa: E402


USER = "user-1"
CONTRACT = "workflow-result-v1"


def _ref(seed, size):
    return {"chunk_count": 0, "schema_version": 1, "sha256": f"{seed:064x}", "size_bytes": size, "storage": "blob"}


def _access(count):
    return {
        "version": "analysis-source-access-v1",
        "sources": [
            {
                "content_sha256": f"{index + 900:064x}", "document_id": f"doc-{index}", "scope": "personal",
                "scope_id": USER, "source_revision": None, "source_version": f'"etag-{index}"',
            }
            for index in range(count)
        ],
    }


# (text length, text size_bytes, manifest has analysis_access) per task, in task order, as saved.
SAVED_RUNS = {
    # WF-06: health reviewer agent, logistics reviewer agent, consolidating model task.
    "wf06": [(8136, 8489, True), (11214, 11604, True), (8671, 9016, True)],
    # WF-10: NASA reviewer agent, summarizing model task (no analysis_access on the second).
    "wf10": [(5621, 6070, True), (864, 1168, False)],
}


def _saved_run(case):
    """Rows, manifests and text sections shaped as the saved run's, keyed for the loader."""
    workflow_id, run_id = f"{case}-workflow", f"{case}-run"
    rows, manifests, sections = [], {}, {}
    previous = None
    for order, (text_length, text_size, has_access) in enumerate(SAVED_RUNS[case], start=1):
        task_id = f"{case}-task-{order}"
        identity = {"attempt": 1, "run_id": run_id, "task_id": task_id, "workflow_id": workflow_id}
        text_ref = _ref(order * 10 + 1, text_size)
        outputs = {
            "diagnostics": {"kind": "diagnostics", "result_ref": _ref(order * 10 + 2, 50000)},
            "presentation": {"kind": "presentation", "result_ref": _ref(order * 10 + 3, 4000)},
            "text": {"kind": "text", "result_ref": text_ref},
        }
        result_ref = _ref(order * 10 + 4, 10000)
        consumed = [] if previous is None else [{
            "analysis_result": True, "input_name": "previous", "output_name": "text",
            "output_ref": previous["text_ref"], "producer": previous["identity"],
            "result_ref": previous["result_ref"],
        }]
        manifest = {
            "artifacts": [], "authoritative_output": "text", "consumed_inputs": consumed,
            "contract_version": CONTRACT, "coverage": {}, "execution": {"deferred_composition": {}, "status": "succeeded"},
            "identity": identity, "outputs": outputs, "record_count": 1, "validation": {"status": "not_requested"},
        }
        if has_access:
            manifest["analysis_access"] = _access(2)
        manifests[(task_id, result_ref["sha256"])] = manifest
        sections[(task_id, text_ref["sha256"])] = {
            "contract_version": CONTRACT, "kind": "text", "output_name": "text", "producer": identity,
            "value": f"Synthetic finding text of task {order}. " + "x" * max(0, text_length - 40),
        }
        rows.append({
            "workflow_id": workflow_id, "run_id": run_id, "task_id": task_id, "task_order": order,
            "status": "succeeded", "item_type": "task", "label": f"Task {order}",
            "workflow_result": {
                "analysis_origin": False, "analysis_result": True, "authoritative_output": "text",
                "consumed_inputs": deepcopy(consumed), "contract_version": CONTRACT,
                "output_kinds": ["text", "presentation", "diagnostics"], "output_state": "succeeded",
                "outputs": deepcopy(outputs), "producer": identity, "record_count": 1,
                "result_ref": result_ref, "source_count": 2, "validation_status": "not_validated",
            },
        })
        previous = {"identity": identity, "text_ref": text_ref, "result_ref": result_ref}
    workflow = {"id": workflow_id, "user_id": USER, "name": f"{case} workflow", "tasks": []}
    run = {
        "id": run_id, "workflow_id": workflow_id, "user_id": USER, "status": "completed",
        "completed_at": "2026-12-19T19:20:57+00:00",
    }
    return workflow, run, rows, manifests, sections


class _Points:
    """Point reads shaped as the pinned SDK returns them: a ``CosmosDict`` with headers."""

    def __init__(self, document):
        self.document = document

    def read_item(self, item, partition_key):
        if item != self.document["id"]:
            raise ResourceNotFoundError("missing")
        return CosmosDict(deepcopy(self.document), response_headers={})


class _Items:
    def __init__(self, rows):
        self.rows = rows

    def query_items(self, query, parameters, partition_key):
        return [deepcopy(row) for row in self.rows]


def _reader_args(case):
    workflow, run, rows, manifests, sections = _saved_run(case)

    def load(bound_workflow, run_id, task_id, reference, **selectors):
        key = (task_id, reference["sha256"])
        if key in manifests:
            return deepcopy(manifests[key])
        return deepcopy(sections[key])

    containers = {"workflows": _Points(workflow), "runs": _Points(run), "run_items": _Items(rows)}
    return workflow, run, rows, {"containers": containers, "load_result": load}


@pytest.fixture(autouse=True)
def _authorized(monkeypatch):
    """Authorization is unchanged by this fix; the saved-analysis loader stands in for Analyze."""
    monkeypatch.setattr(reader, "authorize_workflow_run_read", lambda *args, **kwargs: None)

    def saved_input(workflow, run_id, task_id, reference, **kwargs):
        value = object.__new__(SavedAnalysisInput)
        value.context = {"result_sha256": reference["sha256"]}
        return value, True

    monkeypatch.setattr(reader, "load_workflow_task_input", saved_input)


@pytest.mark.parametrize("case", sorted(SAVED_RUNS))
def test_default_read_returns_only_saved_analyses(case):
    """The run 26 cause: without the plan's mode, no task of the saved run is excerpted."""
    workflow, run, _rows, options = _reader_args(case)
    result = reader.read_workflow_result(USER, workflow["id"], run["id"], include_excerpts=True, **options)
    assert result["excerpts"] == []
    assert len(result["saved_inputs"]) == len(SAVED_RUNS[case])
    assert result["analysis_excerpted"] == 0


@pytest.mark.parametrize("case", sorted(SAVED_RUNS))
def test_plan_read_excerpts_every_saved_analysis(case):
    """With analysis_as_excerpts, each task's saved text reaches the plan, final output first."""
    workflow, run, _rows, options = _reader_args(case)
    default = reader.read_workflow_result(USER, workflow["id"], run["id"], include_excerpts=True, **options)
    result = reader.read_workflow_result(
        USER, workflow["id"], run["id"], include_excerpts=True, analysis_as_excerpts=True, **options,
    )
    count = len(SAVED_RUNS[case])
    assert result["saved_inputs"] == []
    assert result["analysis_only"] is False
    assert result["analysis_excerpted"] == count
    assert len(result["excerpts"]) == count
    assert result["excerpts"][0]["final"] is True
    assert result["excerpts"][0]["label"] == f"Task {count}"
    assert all(excerpt["kind"] == "text" for excerpt in result["excerpts"])
    assert all(excerpt["text"].startswith("Synthetic finding text of task") for excerpt in result["excerpts"])
    # The digest a plan stores and re-checks does not depend on how the result is read.
    assert result["descriptor"]["result_sha256"] == default["descriptor"]["result_sha256"]

    fenced = fence_workflow_result(result, nonce=new_fence_nonce())
    assert "Outputs: the saved analysis text each task wrote in this run." in fenced
    assert "[No output text could be included.]" not in fenced


@pytest.mark.parametrize("case", sorted(SAVED_RUNS))
def test_the_final_text_is_the_last_tasks_whole_text(case):
    """What the chat post-back and an as-written answer deliver (from 1.0.409)."""
    workflow, run, _rows, options = _reader_args(case)
    result = reader.read_workflow_result(
        USER, workflow["id"], run["id"], include_excerpts=True, analysis_as_excerpts=True, **options,
    )
    count = len(SAVED_RUNS[case])
    text, cut = reader.final_output_text(result)
    assert text.startswith(f"Synthetic finding text of task {count}. ")
    assert len(text) >= SAVED_RUNS[case][-1][0] - 10 and cut is False
    # Without the plan's mode there are only saved analyses, so there is no text to deliver.
    default = reader.read_workflow_result(USER, workflow["id"], run["id"], include_excerpts=True, **options)
    assert reader.final_output_text(default) is None


def test_follow_up_fence_is_unchanged_without_plan_mode():
    workflow, run, _rows, options = _reader_args("wf10")
    result = reader.read_workflow_result(USER, workflow["id"], run["id"], include_excerpts=True, **options)
    assert "saved analysis text" not in fence_workflow_result(result, nonce=new_fence_nonce())


@pytest.mark.parametrize("case", sorted(SAVED_RUNS))
def test_plan_reader_outcome_is_read(case, monkeypatch):
    """The plan's reader now reads the saved run, so a waited run is consumed, not posted."""
    import functions_orchestration_workflow_results as results

    workflow, run, _rows, options = _reader_args(case)
    calls = []

    def read(user_id, workflow_id, run_id, **kwargs):
        calls.append(kwargs.get("analysis_as_excerpts"))
        return reader.read_workflow_result(user_id, workflow_id, run_id, **kwargs, **options)

    monkeypatch.setattr(results, "_read_result", read)
    closed = results._reader_outcome(USER, workflow["id"], run, name="Workflow", newer_in_progress=False)
    assert calls == [True]
    assert closed["outcome"] == results.WORKFLOW_RESULTS_OUTCOME_READ
    assert closed["context"]["run_id"] == run["id"]


def test_plan_authorization_uses_the_plan_read():
    """A plan re-checks a result context the same way it read it."""
    import functions_orchestration_workflow_results as results

    seen = {}

    def authorize(user_id, context, **options):
        seen.update(options)
        return {}

    original = reader.authorize_workflow_result_context
    reader.authorize_workflow_result_context = authorize
    try:
        results._authorize_result_context(USER, {"workflow_id": "w", "run_id": "r", "result_sha256": "0" * 64})
    finally:
        reader.authorize_workflow_result_context = original
    assert seen == {"analysis_as_excerpts": True}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
