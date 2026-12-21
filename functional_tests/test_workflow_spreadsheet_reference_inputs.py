# test_workflow_spreadsheet_reference_inputs.py
#!/usr/bin/env python3
"""
Functional test for workflow tasks that read spreadsheet shared references.
Version: 1.0.318
Implemented in: 1.0.318

This test ensures that a workflow task with a spreadsheet (CSV or Excel) shared reference reads
the complete file the way chat does, instead of answering from the index's schema summary (its
columns and first three rows). The summary stays in the prompt, typed as a preview; the file
becomes a selected document of the task's chat execution, which requires tabular_analyze. A task
that can't run that way fails with a typed code and never answers from the preview (run 26,
WF-08: a monthly shelter check saw only the first three rows of each CSV).
"""

import json
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Worktree application imports follow module-path setup.
import functions_workflow_chat_execution
from functions_workflow_bindings import (
    SPREADSHEET_PREVIEW_CONTENT,
    load_workflow_reference,
    resolve_workflow_task_inputs,
)
from functions_workflow_configuration import WorkflowConfigurationError, chat_execution_reading_spreadsheets
from test_workflow_task_result_handoff import build_inventory_run


OWNER = "owner"
WORKFLOW = {"id": "workflow", "user_id": OWNER}
# A synthetic WF-08 shape: three spreadsheets, each indexed as one schema-summary chunk.
SPREADSHEETS = {
    "capacity-source": ("shelter-capacity.csv", "shelter_id,gross_beds\nS1,100\nS2,80\nS3,50"),
    "occupancy-source": ("shelter-occupancy.csv", "shelter_id,occupied,status\nS1,75,APPROVED\nS2,30,APPROVED\nS4,25,APPROVED"),
    "unavailable-source": ("shelter-unavailable.csv", "shelter_id,unavailable_beds\nS1,10\nS2,5\nS4,1"),
}
NARRATIVE = ("policy-source", "shelter-policy.docx", "Report every shelter, highest occupancy first.")


def reference(document_id, handle=None):
    return {
        "id": f"ref-{document_id}", "name": handle or document_id, "document_id": document_id,
        "scope_type": "personal", "scope_id": OWNER,
    }


def file_name_of(document_id):
    if document_id == NARRATIVE[0]:
        return NARRATIVE[1]
    return SPREADSHEETS[document_id][0]


def document_context(**kwargs):
    document_id = kwargs["document_id"]
    return {"scope": "personal", "document": {
        "id": document_id, "user_id": OWNER, "_etag": f"etag-{document_id}", "file_name": file_name_of(document_id),
    }}


def summary_chunk(document_id):
    if document_id == NARRATIVE[0]:
        return NARRATIVE[2]
    file_name, rows = SPREADSHEETS[document_id]
    preview = "\n".join(rows.split("\n")[:4])
    return (
        f"Tabular data file: {file_name}\nPreview (first 3 rows):\n{preview}\n\n"
        "This file is available for detailed analysis via the Tabular Processing plugin."
    )


def document_chunks(**kwargs):
    return {
        "scope": "personal", "scope_id": OWNER, "chunk_count": 1, "returned_chunk_count": 1,
        "chunks": [{"chunk_text": summary_chunk(kwargs["document_id"])}],
    }


def load(document_id, **kwargs):
    return load_workflow_reference(
        WORKFLOW, reference(document_id), resolve_document=document_context, load_chunks=document_chunks, **kwargs,
    )


def test_spreadsheet_reference_is_typed_tabular_and_narrative_is_not():
    spreadsheet = load("capacity-source")
    assert spreadsheet["source_kind"] == "tabular"
    assert spreadsheet["file_name"] == "shelter-capacity.csv"
    narrative = load(NARRATIVE[0])
    assert narrative["source_kind"] == "narrative"
    assert narrative["text"] == NARRATIVE[2]


def test_a_frozen_snapshot_saved_before_the_kind_existed_gets_it_from_the_authorized_document():
    snapshot = load("capacity-source")
    legacy = {key: value for key, value in snapshot.items() if key not in {"source_kind", "file_name"}}
    resumed = load_workflow_reference(
        WORKFLOW, reference("capacity-source"), snapshot=legacy, resolve_document=document_context,
        load_chunks=lambda **kwargs: pytest.fail("Unchanged content stays frozen."),
    )
    assert resumed["source_kind"] == "tabular"
    assert resumed["source"] == snapshot["source"]


def wf08_inputs(task_reference_ids):
    workflow = {**WORKFLOW, "reference_inputs": [
        reference(document_id) for document_id in [*SPREADSHEETS, NARRATIVE[0]]
    ]}
    return resolve_workflow_task_inputs(
        workflow, {"inputs": [], "reference_ids": task_reference_ids}, {},
        load_output=lambda *args, **kwargs: pytest.fail("No task output binding."),
        load_reference=lambda ref, **kwargs: load(ref["document_id"], **kwargs),
    )


def test_prompt_keeps_the_spreadsheet_summary_typed_as_a_preview_and_lists_the_files_to_read():
    result = wf08_inputs([f"ref-{document_id}" for document_id in [*SPREADSHEETS, NARRATIVE[0]]])
    shared = json.loads(result["reference_context"])["shared_references"]
    by_id = {entry["source"]["document_id"]: entry for entry in shared}
    for document_id in SPREADSHEETS:
        entry = by_id[document_id]
        assert entry["content"] == SPREADSHEET_PREVIEW_CONTENT
        assert "text" not in entry
        assert "Preview (first 3 rows)" in entry["preview"]
        assert "source_kind" not in entry and "file_name" not in entry
    # A narrative reference keeps the shape it had before.
    assert set(by_id[NARRATIVE[0]]) == {"reference_id", "name", "source", "text"}
    assert [item["document_id"] for item in result["tabular_reference_documents"]] == list(SPREADSHEETS)
    assert result["tabular_reference_documents"][0]["file_name"] == "shelter-capacity.csv"
    assert result["reference_sources"] == [entry["source"] for entry in shared]


def test_a_task_without_spreadsheet_references_reports_none():
    result = wf08_inputs([f"ref-{NARRATIVE[0]}"])
    assert "tabular_reference_documents" not in result


@pytest.mark.parametrize("configuration,expected", [
    (None, {"version": 1, "mode": "selected", "required_capabilities": ["tabular_analyze"], "visual_requirements": []}),
    ({"version": 1, "mode": "orchestration", "required_capabilities": [], "visual_requirements": []},
     {"version": 1, "mode": "selected", "required_capabilities": ["tabular_analyze"], "visual_requirements": []}),
    ({"version": 1, "mode": "selected", "required_capabilities": ["render_file"], "visual_requirements": ["chart"]},
     {"version": 1, "mode": "selected", "required_capabilities": ["render_file", "tabular_analyze"],
      "visual_requirements": ["chart"]}),
    ({"version": 1, "mode": "selected", "required_capabilities": ["tabular_analyze"], "visual_requirements": []},
     {"version": 1, "mode": "selected", "required_capabilities": ["tabular_analyze"], "visual_requirements": []}),
    ({"version": 1, "mode": "off", "required_capabilities": [], "visual_requirements": []}, None),
])
def test_spreadsheet_tasks_require_tabular_analysis_and_keep_other_requirements(configuration, expected):
    assert chat_execution_reading_spreadsheets(configuration) == expected


def test_an_invalid_saved_configuration_is_not_silently_replaced():
    with pytest.raises(WorkflowConfigurationError):
        chat_execution_reading_spreadsheets({"version": 1, "mode": "sometimes"})


def test_chat_seeds_select_the_spreadsheets_in_their_own_workspaces():
    workflow = {
        **WORKFLOW, "document_action": {"type": "none"}, "runner_type": "model",
        "workflow_spreadsheet_documents": [
            {"document_id": "capacity-source", "scope_type": "personal", "scope_id": OWNER, "file_name": "shelter-capacity.csv"},
            {"document_id": "group-sheet", "scope_type": "group", "scope_id": "group-1", "file_name": "beds.xlsx"},
            {"document_id": "public-sheet", "scope_type": "public", "scope_id": "public-1", "file_name": ""},
        ],
    }
    seeds = functions_workflow_chat_execution.build_workflow_chat_seeds(workflow, {"required_capabilities": ["tabular_analyze"]})
    assert seeds["document_ids"] == ["capacity-source", "group-sheet", "public-sheet"]
    assert seeds["document_labels"] == {"capacity-source": "shelter-capacity.csv", "group-sheet": "beds.xlsx"}
    assert seeds["active_group_ids"] == ["group-1"]
    assert seeds["active_public_workspace_ids"] == ["public-1"]
    assert seeds["doc_scope"] == "all"
    assert seeds["required_capabilities"] == ["tabular_analyze"]
    personal_only = functions_workflow_chat_execution.build_workflow_chat_seeds(
        {**workflow, "workflow_spreadsheet_documents": workflow["workflow_spreadsheet_documents"][:1]},
        {"required_capabilities": ["tabular_analyze"]},
    )
    assert personal_only["doc_scope"] == "personal"
    assert personal_only["active_group_ids"] == [] and personal_only["active_public_workspace_ids"] == []


def test_seeds_without_spreadsheets_are_unchanged():
    workflow = {**WORKFLOW, "document_action": {"type": "none"}, "runner_type": "model"}
    seeds = functions_workflow_chat_execution.build_workflow_chat_seeds(workflow, {"required_capabilities": []})
    assert seeds["document_ids"] == [] and seeds["document_labels"] == {} and seeds["doc_scope"] == "personal"


SETTINGS = {"enable_workflow_completeness_check": False, "enable_chat_orchestration": True}


def spreadsheet_run(monkeypatch, *, chat_execution=None, settings=SETTINGS, strategy="halt", alert_rules=None,
                    retained_records=None):
    """One WF-08-shaped task through the real task loop; only the chat runtime is doubled."""
    runner, workflow, _records, requests, _artifacts, _items = build_inventory_run(1)
    workflow["definition_version"] = 2
    # Continue keeps a failed task's record in the result, so its typed code can be read.
    workflow["error_handling"] = {"strategy": strategy, "retry_count": 0}
    workflow["reference_inputs"] = [reference(document_id) for document_id in SPREADSHEETS]
    task = {
        "id": "calculate", "type": "instructions", "name": "Calculate adjusted shelter occupancy",
        "instructions": "Produce one complete record for every shelter in the capacity dataset.",
        "inputs": [], "document_action": {"type": "none"},
        "reference_ids": [f"ref-{document_id}" for document_id in SPREADSHEETS],
    }
    if chat_execution is not None:
        task["chat_execution"] = chat_execution
    if alert_rules is not None:
        workflow.update(alert_mode="rules", alert_rules=alert_rules)
    workflow["tasks"] = [task]
    runner["load_workflow_reference"] = lambda workflow, ref, **kwargs: load_workflow_reference(
        workflow, ref, resolve_document=document_context, load_chunks=document_chunks, **kwargs,
    )
    runner["chat_execution_reading_spreadsheets"] = chat_execution_reading_spreadsheets
    runner["_workflow_model_core_execution_context"] = lambda *args, **kwargs: nullcontext()
    children = []

    def child(execution_workflow, settings, *, configuration, **kwargs):
        children.append({
            "configuration": configuration,
            "prompt": execution_workflow["task_prompt"],
            "seeds": functions_workflow_chat_execution.build_workflow_chat_seeds(execution_workflow, configuration),
        })
        return {
            "reply": "S1 83.33%, S2 40.00%, S3 missing approved occupancy, S4 71.43%.",
            "execution_status": "succeeded", "chat_execution_enabled": True,
            **({} if retained_records is None else {"retained_records": retained_records}),
        }

    monkeypatch.setattr(functions_workflow_chat_execution, "execute_workflow_chat_task", child)
    result = runner["_execute_workflow_task_sequence"](
        workflow, settings, "conversation-shelter", "run-shelter", None, {}, actor_user_id=OWNER,
    )
    return result, children, requests


def test_spreadsheet_task_reads_every_row_through_chat_tabular_analysis(monkeypatch):
    result, children, requests = spreadsheet_run(monkeypatch)
    assert requests == [], "The task must not answer from the preview on the bare model."
    assert len(children) == 1
    child = children[0]
    assert child["configuration"]["mode"] == "selected"
    assert child["configuration"]["required_capabilities"] == ["tabular_analyze"]
    assert child["seeds"]["document_ids"] == list(SPREADSHEETS)
    assert child["seeds"]["document_labels"]["capacity-source"] == "shelter-capacity.csv"
    assert "spreadsheet_preview" in child["prompt"]
    assert "read every row with tabular analysis" in child["prompt"]
    assert result["task_results"][0]["status"] == "succeeded"
    assert "S4 71.43%" in result["reply"]


def test_a_record_value_alert_names_its_field_to_the_calculation_and_gets_its_records(monkeypatch):
    """The task request states the field the alert compares, and the alert gets the records' references."""
    alert = {
        "id": "over", "enabled": True, "scope": {"type": "task", "task_id": "calculate"},
        "condition": {"type": "record_value", "field": "occupancy_percentage", "operator": "gt", "value": 90},
    }
    records = [{"step_id": "calculate", "reference": {"output_name": "records"}}]
    result, children, _requests = spreadsheet_run(monkeypatch, alert_rules=[alert], retained_records=records)
    assert '[Required record fields]' in children[0]["prompt"]
    assert '- "occupancy_percentage" (number)' in children[0]["prompt"]
    [output] = result["alert_task_outputs"]
    assert (output["task_id"], output["record_sets"]) == ("calculate", records)

    # A workflow without such a rule sends the request it always sent.
    result, children, _requests = spreadsheet_run(monkeypatch)
    assert '[Required record fields]' not in children[0]["prompt"]
    assert result["alert_task_outputs"][0]["record_sets"] == []


def test_a_task_that_turned_chat_execution_off_fails_with_a_typed_code(monkeypatch):
    result, children, requests = spreadsheet_run(
        monkeypatch, chat_execution={"version": 1, "mode": "off", "required_capabilities": [], "visual_requirements": []},
        strategy="continue",
    )
    assert children == [] and requests == []
    failed = result["task_results"][0]
    assert failed["status"] == "failed"
    assert failed["error_code"] == "workflow_spreadsheet_reference_unreadable"
    assert "Turn chat execution on" in failed["error"]


@pytest.mark.parametrize("settings", [
    {**SETTINGS, "enable_chat_orchestration": False},
    {**SETTINGS, "chat_orchestration_enabled_capabilities": ["compose", "document_search"]},
])
def test_spreadsheet_analysis_unavailable_fails_instead_of_answering_from_the_preview(monkeypatch, settings):
    result, children, requests = spreadsheet_run(monkeypatch, settings=settings, strategy="continue")
    assert children == [] and requests == []
    failed = result["task_results"][0]
    assert failed["status"] == "failed"
    assert failed["error_code"] == "workflow_spreadsheet_reference_unreadable"


def test_saved_wf08_definition_reads_its_spreadsheets_in_full_and_reports_from_that_result(monkeypatch):
    """The real case's saved definition, scrubbed: task 1 reads the three CSVs, task 2 reports."""
    from types import SimpleNamespace

    saved = json.loads((Path(__file__).parent / "fixtures" / "workflow_spreadsheet_reference_wf08.json").read_text("utf-8"))
    assert saved["has_chat_execution"] is False and saved["chat_capabilities_enabled"] is False
    runner, workflow, _records, _requests, _artifacts, _items = build_inventory_run(1)
    names = {item["id"]: item["file_name"] for item in saved["reference_inputs"]}
    workflow.update({
        key: saved[key] for key in ("definition_version", "durable_execution", "runner_type", "chat_capabilities_enabled")
    })
    workflow["error_handling"] = saved["error_handling"]
    workflow["reference_inputs"] = [{
        "id": item["id"], "name": item["id"], "document_id": item["id"],
        "scope_type": item["scope_type"], "scope_id": OWNER,
    } for item in saved["reference_inputs"]]
    workflow["tasks"] = [{key: value for key, value in task.items()} for task in saved["tasks"]]

    def saved_context(**kwargs):
        document_id = kwargs["document_id"]
        return {"scope": "personal", "document": {
            "id": document_id, "user_id": OWNER, "_etag": f"etag-{document_id}", "file_name": names[document_id],
        }}

    def saved_chunks(**kwargs):
        # One schema-summary chunk per spreadsheet, as the saved documents were indexed.
        return {
            "scope": "personal", "scope_id": OWNER, "chunk_count": 1, "returned_chunk_count": 1,
            "chunks": [{"chunk_text": (
                f"Tabular data file: {names[kwargs['document_id']]}\nPreview (first 3 rows):\n...\n\n"
                "This file is available for detailed analysis via the Tabular Processing plugin."
            )}],
        }

    runner["load_workflow_reference"] = lambda workflow, ref, **kwargs: load_workflow_reference(
        workflow, ref, resolve_document=saved_context, load_chunks=saved_chunks, **kwargs,
    )
    runner["chat_execution_reading_spreadsheets"] = chat_execution_reading_spreadsheets
    runner["_workflow_model_core_execution_context"] = lambda *args, **kwargs: nullcontext()
    report_prompts = []

    def report(**kwargs):
        report_prompts.append(kwargs["messages"][-1]["content"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="No shelter is over 90 percent."))], usage=None,
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=report)))
    runner["_resolve_model_workflow_client"] = lambda *args, **kwargs: (
        runner["WorkflowModelClient"](client, {
            "modelName": "report-fixture", "contextWindow": 128000, "outputTokenLimit": 32768,
            "outputTokenAccounting": "total_generation",
        }, "aoai"), "report-fixture", "aoai",
    )
    children = []

    def child(execution_workflow, settings, *, configuration, **kwargs):
        children.append(functions_workflow_chat_execution.build_workflow_chat_seeds(execution_workflow, configuration))
        return {
            "reply": "shelter_id,occupancy_percentage\nS1,83.33\nS2,40.00\nS3,\nS4,71.43",
            "execution_status": "succeeded", "chat_execution_enabled": True,
        }

    monkeypatch.setattr(functions_workflow_chat_execution, "execute_workflow_chat_task", child)
    result = runner["_execute_workflow_task_sequence"](
        workflow, SETTINGS, "conversation-shelter", "run-shelter", None, {}, actor_user_id=OWNER,
    )
    assert [item["status"] for item in result["task_results"]] == ["succeeded", "succeeded"]
    assert len(children) == 1
    assert children[0]["document_ids"] == ["ref-1", "ref-2", "ref-3"]
    assert children[0]["required_capabilities"] == ["tabular_analyze"]
    assert children[0]["document_labels"] == names
    # Task 2 has no spreadsheet reference: it runs as saved, on the computed rows of task 1.
    assert len(report_prompts) == 1 and "S4,71.43" in report_prompts[0]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
