#!/usr/bin/env python3
# test_orchestration_existing_workflow_catalog_sources.py
"""
Functional test for the workflows catalog reading the documents each saved workflow uses.
Version: 1.0.146
Implemented in: 1.0.146

This test ensures that the check added in 1.0.133, that an answer naming a saved workflow reads
the selected sources that workflow uses (``named_workflow_sources_unread``), fires on the real
case it was written for. In run 21 (FAA-10, build 1.0.139) the person chose their saved daily
briefing, the plan was one compose step naming that workflow with no documents, and the check
found nothing in either turn: the planner was given the ordinary coverage observation instead,
returned the same plan, and the answer said it had read none of the eight selected sources.

The cause was the catalog's own read. The check takes a workflow's documents from the catalog's
server-side handle record, and the record took them from the saved workflow's ``reference_inputs``
and ``tasks``. The catalog query selected neither, so in the app every record held no documents.
The 1.0.133 tests handed the catalog whole saved workflows through a reader override, which the
real query never returns.

From 1.0.146 the catalog query selects the ids of each workflow's reference inputs and its
tasks' document actions, and the catalog is built only from the columns that query selects, so
rows from any reader are read exactly as the query's rows are.

The saved workflow and the two plans are FAA-10's, as the app stored them, with ids, names and
free text replaced (``test_support/orchestration_faa10_existing_workflow_case.json``). The
saved workflows are read by the real reader from an in-memory container that returns what
Cosmos returns for the catalog query (``test_support/workflow_catalog_query.py``). The planner
model is the only other stub.
"""

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_orchestration_workflow_planning_context import (  # noqa: F401
    OWNER,
    SETTING,
    _build,
    wf,
)
from test_orchestration_workflow_propose_capability import _raw_plan, _record
from test_orchestration_workflow_setting_off_golden import (
    ACTIONS,
    AGENTS,
    BASE_SETTINGS,
    IDENTITY,
    _binding,
    _Completions,
)
from test_support.cosmos_query_guard import assert_cosmos_query_supported
from test_support.orchestration_harness_execution import input_binding
from test_support.versioning import assert_app_version_at_least
from test_support.workflow_catalog_query import (
    EXPECTED_CATALOG_QUERY,
    SavedWorkflowsContainer,
    catalog_row,
)


CASE = json.loads(
    (Path(__file__).parent / "test_support" / "orchestration_faa10_existing_workflow_case.json")
    .read_text(encoding="utf-8").replace("user-1", OWNER)
)
SAVED_WORKFLOW = CASE["saved_workflow"]
SELECTED = CASE["selected_documents"]
SELECTED_IDS = [document["document_id"] for document in SELECTED]
FILE_NAMES = {document["document_id"]: document["file_name"] for document in SELECTED}
# The order the saved workflow holds its eight reference inputs in.
WORKFLOW_DOCUMENT_IDS = [reference["document_id"] for reference in SAVED_WORKFLOW["reference_inputs"]]
MESSAGE = "Turn the review into a repeatable daily briefing with a clear explanation of data gaps."
CANDIDATES = [
    {
        "document_id": document["document_id"], "file_name": document["file_name"],
        "title": document["file_name"], "scope": "personal", "score": 0.9,
        "source_kind": "tabular" if document["file_name"].endswith(".csv") else "narrative",
    }
    for document in SELECTED
]


@pytest.fixture
def schema(modules):  # noqa: F811
    return importlib.import_module("functions_orchestration_schema")


@pytest.fixture
def container(monkeypatch, modules):  # noqa: F811
    """The personal workflows container holding FAA-10's saved workflow, read by the real reader."""
    saved = SavedWorkflowsContainer([SAVED_WORKFLOW])
    monkeypatch.setattr(
        importlib.import_module("config"), "cosmos_personal_workflows_container", saved, raising=False,
    )
    return saved


@pytest.fixture
def planning(wf, container):
    # No reader override for the workflows: the catalog is read as the app reads it.
    return _build(wf, [], workflows=wf._read_workflows)


def _handle(planning):
    return next(
        entry["handle"] for entry in planning["catalog"]["workflows"] if entry["name"] == SAVED_WORKFLOW["name"]
    )


def _stored_plan(turn, handle):
    """The plan the app stored for one of FAA-10's turns, naming this request's handle."""
    return json.loads(json.dumps(CASE["plans"][turn]).replace("WORKFLOW_HANDLE", handle))


def _planner_reply(turn, handle, steps=None):
    """The planner's reply that became the stored plan: its steps as the planner wrote them."""
    stored = _stored_plan(turn, handle)
    written = steps if steps is not None else [
        {
            "step_id": step["step_id"], "capability_id": step["capability_id"],
            "arguments": deepcopy(step["arguments"]), "inputs": deepcopy(step["inputs"]),
            "outputs": deepcopy(step["outputs"]),
        }
        for step in stored["steps"]
    ]
    return _raw_plan(written, final=stored["final_response"]["step_id"], deliverables=stored["deliverables"])


def _plan_request(monkeypatch, planning, replies, record):
    """Plan FAA-10's request through the real planner, with its eight sources selected."""
    context_module = importlib.import_module("functions_orchestration_context")
    planner = importlib.import_module("functions_orchestration_planner")
    services = importlib.import_module("functions_orchestration_services")
    seeds = {"document_ids": list(SELECTED_IDS)}
    request_context = context_module.build_capability_request_context(
        OWNER, deepcopy(IDENTITY), MESSAGE, deepcopy(AGENTS), deepcopy(ACTIONS), allowed_user_urls=[],
        native_bridge_for_step=_binding, external_source_admission=_binding,
        external_source_authorizer=_binding, external_source_preflight=_binding,
        capture_external_source_configuration=_binding,
    )
    request_context["workflow_planning"] = planning
    planner_context = context_module.build_planner_context(
        MESSAGE, candidates=deepcopy(CANDIDATES), seeds=deepcopy(seeds), ledger=None,
        signals=context_module.build_conversation_signals([], MESSAGE), agents=deepcopy(AGENTS),
        original_message=MESSAGE,
        request_resolution={"relationship": "new_topic", "resolved_message": MESSAGE},
        actions=deepcopy(ACTIONS), answered_questions=[], memory_context=None,
    )
    planner_context["export_catalog"] = []
    client = SimpleNamespace(chat=SimpleNamespace(completions=_Completions(deepcopy(replies), record.calls)))
    monkeypatch.setattr(planner, "resolve_planner_client", lambda _settings: (client, "deployment"))
    monkeypatch.setattr(
        planner, "log_event",
        lambda message, *args, **kwargs: record.logs.append((message, deepcopy(kwargs.get("extra")))),
    )
    return planner.plan_request(
        MESSAGE, planner_context, "conversation", OWNER, settings={**BASE_SETTINGS, SETTING: True},
        authorized_document_ids=list(SELECTED_IDS), revision=0, allow_elicitation=True, turn_id="turn",
        seeds=deepcopy(seeds), document_labels=dict(FILE_NAMES),
        request_context=request_context, planner_model=None, existing_results={},
        composition_profiles=services.composition_profiles(), export_catalog=[],
    )


def test_version_includes_the_catalog_reading_workflow_documents():
    assert_app_version_at_least("1.0.146")


def test_the_catalog_query_selects_every_column_the_catalog_reads(wf, container):
    # The query the application sends is the one the Cosmos model was written for.
    assert " ".join(wf.WORKFLOW_CATALOG_QUERY.split()) == " ".join(EXPECTED_CATALOG_QUERY.split())
    assert_cosmos_query_supported(wf.WORKFLOW_CATALOG_QUERY)
    for name, expression in wf.WORKFLOW_CATALOG_COLUMNS:
        # Each column is returned under the name the catalog reads it by.
        assert expression == f"c.{name}" or expression.endswith(f" AS {name}")

    rows = wf._read_workflows(OWNER)
    assert container.queries == [{
        "query": " ".join(EXPECTED_CATALOG_QUERY.split()), "parameters": [{"name": "@user_id", "value": OWNER}],
    }]
    assert rows == [catalog_row(SAVED_WORKFLOW)]
    # The row holds the catalog's columns only: no task instructions, runs or reference names.
    assert set(rows[0]) <= {name for name, _ in wf.WORKFLOW_CATALOG_COLUMNS}
    assert rows[0]["reference_document_ids"] == WORKFLOW_DOCUMENT_IDS
    assert rows[0]["task_document_actions"] == [SAVED_WORKFLOW["tasks"][0]["document_action"]]
    assert wf._read_workflows("someone-else") == []


def test_the_real_saved_workflow_record_keeps_its_eight_sources(wf, planning):
    handle = _handle(planning)
    assert sorted(WORKFLOW_DOCUMENT_IDS) == sorted(SELECTED_IDS) and len(SELECTED_IDS) == 8
    # Before 1.0.146 this record's document_ids was [] in the app, for every saved workflow.
    assert planning["handles"]["workflows"][handle] == {
        "id": SAVED_WORKFLOW["id"], "document_ids": WORKFLOW_DOCUMENT_IDS,
    }
    # The planner never sees the record, so the workflow's document ids stay server-side.
    projection = json.dumps(wf.workflow_planner_projection(planning), ensure_ascii=False)
    assert not any(document_id in projection for document_id in SELECTED_IDS)


@pytest.mark.parametrize("turn", ["t1", "t3"])
def test_the_real_plan_is_refused_for_the_sources_its_workflow_reads(schema, planning, turn):
    handle = _handle(planning)
    plan = _stored_plan(turn, handle)
    seeds = {"document_ids": list(SELECTED_IDS)}
    step_id = plan["final_response"]["step_id"]
    # The stored plan: one compose step naming the workflow, with no inputs and no documents.
    assert [(step["capability_id"], step["inputs"], step["depends_on"]) for step in plan["steps"]] == [
        ("compose", {}, []),
    ]
    assert plan["steps"][0]["arguments"]["workflows"] == [handle]

    assert schema.named_workflow_unread_sources(plan, seeds, planning) == [
        {"step": step_id, "workflow": 0, "document_ids": WORKFLOW_DOCUMENT_IDS},
    ]
    # In run 21 the first check raised the coverage observation (selected_documents_missing) and
    # the second accepted the plan with eight sources unread. Both now refuse it.
    for unused_sources_stand in (False, True):
        with pytest.raises(schema.PlanValidationError) as caught:
            schema.validate_plan_requirements(
                deepcopy(plan), seeds, unused_sources_stand=unused_sources_stand,
                coverage_names=dict(FILE_NAMES), workflow_planning=planning,
            )
        error = caught.value
        assert (error.code, error.rule) == ("selected_requirements_missing", "named_workflow_sources_unread")
        assert error.feedback["answer_steps_missing_workflow_sources"] == [{
            "step": step_id, "workflows_position": 0, "unread_selected_document_ids": WORKFLOW_DOCUMENT_IDS,
        }]
        assert handle not in json.dumps([str(error), error.feedback], ensure_ascii=False)


def test_the_catalog_is_built_only_from_the_columns_the_query_selects(wf, schema, container):
    """A reader that returns whole saved workflows is read as the query's rows are."""
    seeds = {"document_ids": list(SELECTED_IDS)}
    whole = _build(wf, [], workflows=lambda user_id: [deepcopy(SAVED_WORKFLOW)])
    record = whole["handles"]["workflows"][_handle(whole)]
    # reference_inputs and tasks are not catalog columns, so a whole workflow names no documents
    # here, as it named none in the app. A test must give the catalog the query's rows.
    assert record == {"id": SAVED_WORKFLOW["id"], "document_ids": []}
    assert schema.named_workflow_unread_sources(_stored_plan("t1", _handle(whole)), seeds, whole) == []

    selected = _build(wf, [], workflows=lambda user_id: [catalog_row(SAVED_WORKFLOW)])
    assert selected["handles"]["workflows"][_handle(selected)]["document_ids"] == WORKFLOW_DOCUMENT_IDS
    # A column the query does not select changes nothing, whatever it holds.
    extra = _build(wf, [], workflows=lambda user_id: [{
        **catalog_row(SAVED_WORKFLOW), "display_name": "Another name", "user_id": "someone-else",
        "reference_inputs": [{"document_id": "document-elsewhere"}],
    }])
    assert extra["catalog"]["workflows"] == selected["catalog"]["workflows"]
    assert extra["handles"]["workflows"] == selected["handles"]["workflows"]


def test_a_workflow_that_names_no_documents_has_an_empty_record(wf, monkeypatch, modules):  # noqa: F811
    bare = {
        key: deepcopy(value) for key, value in SAVED_WORKFLOW.items() if key not in ("reference_inputs", "tasks")
    }
    odd = {
        **deepcopy(SAVED_WORKFLOW), "id": "workflow-2", "name": "Odd shapes",
        "reference_inputs": [{"id": "reference-without-a-document"}, "not-a-reference", {"document_id": "document-9"}],
        "tasks": [
            {"id": "task-without-an-action"},
            {"document_action": {
                "document_ids": ["document-9", "document-10", "__dynamic_file_sync_document__"],
                "right_document_ids": ["document-11"], "left_document_id": "document-12",
            }},
        ],
    }
    monkeypatch.setattr(
        importlib.import_module("config"), "cosmos_personal_workflows_container",
        SavedWorkflowsContainer([bare, odd]), raising=False,
    )
    planning = _build(wf, [], workflows=wf._read_workflows)
    records = {record["id"]: record["document_ids"] for record in planning["handles"]["workflows"].values()}
    assert records == {
        SAVED_WORKFLOW["id"]: [],
        # Reference inputs first, then each task's document action, once each, without the
        # File Sync placeholder.
        "workflow-2": ["document-9", "document-10", "document-11", "document-12"],
    }


def test_the_real_plan_goes_back_to_the_planner_with_the_eight_sources(monkeypatch, planning):
    handle = _handle(planning)
    record = _record()
    compose = _planner_reply("t1", handle)["steps"][0]
    read = {
        "step_id": "read_selected_sources", "capability_id": "document_search",
        "arguments": {"query": "Today's performance figures and data gaps."},
    }
    tabular_ids = [document["document_id"] for document in SELECTED if document["file_name"].endswith(".csv")]
    corrected = _planner_reply("t1", handle, steps=[read, {
        **compose,
        # Six of the eight sources are spreadsheets, so the answer says how it uses them.
        "arguments": {
            **compose["arguments"], "tabular_requirement": {"document_ids": tabular_ids, "mode": "overview"},
        },
        "inputs": {"evidence": {"binding": input_binding(read["step_id"], "prepared")}},
    }])
    kind, plan = _plan_request(monkeypatch, planning, [_planner_reply("t1", handle), corrected], record)

    assert kind == "plan" and len(record.calls) == 2
    correction = json.dumps(record.calls[1], ensure_ascii=False)
    # In run 21 the second call carried the coverage observation; now it carries the finding.
    assert "named_workflow_sources_unread" in correction
    assert "selected_sources_unused" not in correction
    assert all(document_id in correction for document_id in SELECTED_IDS)
    steps = {step["step_id"]: step for step in plan["steps"]}
    assert steps[compose["step_id"]]["arguments"]["workflows"] == [handle]
    assert read["step_id"] in steps[compose["step_id"]]["depends_on"]
    assert not plan.get("source_coverage")
    # Nothing in the plan starts, proposes or changes the saved workflow.
    assert not {step["capability_id"] for step in plan["steps"]} & {
        "workflow_run", "workflow_propose", "workflow_handoff",
    }


def test_the_context_log_counts_the_workflows_that_read_documents(wf, container, monkeypatch):
    logs = []
    monkeypatch.setattr(wf, "log_event", lambda message, **kwargs: logs.append((message, kwargs.get("extra"))))
    _build(wf, [], workflows=wf._read_workflows)
    built = [extra for message, extra in logs if message.endswith("planning context built.")]
    # A count only: a run's telemetry shows whether the catalog knows what its workflows read.
    assert built and all(extra["workflows_reading_documents"] == 1 for extra in built)
    assert not any(document_id in json.dumps(logs, default=str) for document_id in SELECTED_IDS)
