# functions_workflow_execution_history.py
"""Authorized safe projections of the schema-2 execution journal.

The caller has already authorized the workflow and run. Projections prove the
identity and lineage of what they show; the documents an execution read are
provenance and are not re-checked here.
"""

import threading
import time
from collections import OrderedDict

from functions_analysis_access import build_analysis_access
from functions_workflow_flow import compile_workflow_flow
from functions_workflow_identity import normalize_workflow_iteration_path, workflow_execution_id, workflow_node_identity
from functions_workflow_journal import public_workflow_journal_entry
from functions_workflow_limits import WORKFLOW_MAX_EXECUTION_ADMISSIONS
from functions_workflow_node_results import (
    WorkflowLineageAuthorization, authorize_workflow_node_result_read, load_node_result, result_selectors,
)
from functions_workflow_result_store import read_workflow_node_result_page
from functions_workflow_runtime_store import WorkflowRuntimeConflict, workflow_runtime_store
from functions_workflow_policy_errors import workflow_result_availability


def authorize_execution_payload(workflow, run_id, payload, *, reader_user_id, authorization=None):
    authorization = authorization or WorkflowLineageAuthorization(
        workflow, run_id, reader_user_id=reader_user_id, store=workflow_runtime_store(workflow, run_id),
    )
    if payload.get("iteration_path"):
        authorization.walk([("path", payload, payload.get("iteration_inputs") or [])])
    if payload.get("node_kind") == "for_each":
        store = authorization.store
        loop = store.journal_read("loop", payload["execution_id"])
        if loop:
            authorization.walk([("frozen", {
                "producer": loop["payload"]["identity"], "manifest_ref": loop["payload"]["manifest_ref"],
            })])
    if payload.get("node_kind") == "repeat_until" or payload.get("decision_kind") == "repeat_transition" or payload.get("repeat"):
        loop = authorization.store.journal_read("loop", payload["execution_id"])
        if loop:
            head = loop["payload"]
            reference = payload.get("after_state_ref") or head["current_state_ref"]
            authorization.authorize_repeat(head["identity"], reference)
    references = payload.get("reference_sources") or []
    if references:
        # Validate the stored reference receipts' shape; the references themselves are provenance.
        build_analysis_access(references)
    summary = payload.get("workflow_result") or {}
    if summary.get("result_ref"):
        authorization.authorize_result(summary["producer"], summary["result_ref"])
    authorization.walk(("receipt", receipt) for receipt in payload.get("consumed_inputs") or [])


def workflow_execution_history(workflow, run_id, *, reader_user_id, kind="execution", execution_id=None,
                               cursor=None, limit=50, authorization=None, node_id=None, iteration_path=None):
    exact = node_id is not None or iteration_path is not None
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Execution history pages require a limit between 1 and 100.")
    if exact and (
        not isinstance(node_id, str) or not node_id or not isinstance(iteration_path, list)
        or kind != "execution" or execution_id is not None or cursor is not None
    ):
        raise ValueError("An exact execution requires only a paired node and iteration path.")
    store = workflow_runtime_store(workflow, run_id)
    if store.read().get("schema_version") != 2:
        raise ValueError("Execution history is available only for structured workflow runs.")
    workflow = store.run_definition()
    authorization = authorization or WorkflowLineageAuthorization(workflow, run_id, reader_user_id=reader_user_id, store=store)
    if exact:
        compiled = compile_workflow_flow(workflow)
        entry = compiled["nodes"].get(node_id)
        if node_id == compiled["flow"]["id"]:
            entry = {"node": {"id": node_id, "kind": "root"}, "region_id": node_id}
        if entry is None:
            raise ValueError("The selected structural node has no execution identity.")
        path = normalize_workflow_iteration_path(iteration_path)
        selected_id = workflow_execution_id(workflow, run_id, node_id, path)
        row = store.journal_read("execution", selected_id)
        if row is None:
            # No payload exists to supply receipts: prove membership from the
            # frozen items and sealed admissions, never from the requested path alone.
            authorization.walk([("path", {
                "node_id": node_id, "execution_id": selected_id, "iteration_path": path,
            }, None)])
            return {"executions": [], "next_cursor": None, "total_count": 0}
        payload = row["payload"]
        expected = {
            "execution_id": selected_id, "node_id": node_id, "iteration_path": path,
            "node_kind": entry["node"]["kind"], "region_id": entry["region_id"],
            "task_id": entry["node"].get("task_id"),
        }
        if any(payload.get(name) != value for name, value in expected.items()):
            raise ValueError("The execution payload does not match the frozen node and path.")
        authorize_execution_payload(workflow, run_id, payload, reader_user_id=reader_user_id, authorization=authorization)
        return {"executions": [public_workflow_journal_entry(row, "execution")], "next_cursor": None, "total_count": 1}
    if execution_id:
        execution = store.journal_read("execution", execution_id)
        if execution is None:
            raise LookupError("Execution not found.")
    page = store.journal_page(kind, execution_id=execution_id, cursor=cursor, limit=limit)
    # Read the bound internal records too: safe decision projections intentionally omit source references.
    for item in page["items"]:
        if kind == "decision":
            key = (
                ["repeat-transition", item["execution_id"], item["iteration"]] if item.get("decision_kind") == "repeat_transition"
                else ["gate", item["gate_id"]] if item.get("gate_id") else ["control", item["execution_id"]]
            )
            row = store.journal_read("decision", key)
            payload = row["payload"]
        else:
            key = item["execution_id"] if kind == "execution" else [item["execution_id"], item["attempt"]]
            row = store.journal_read(kind, key)
            if row is None:
                raise LookupError("The execution journal changed while it was being read.")
            payload = row["payload"]
        authorize_execution_payload(workflow, run_id, payload, reader_user_id=reader_user_id, authorization=authorization)
    name = {"execution": "executions", "attempt": "attempts", "decision": "decisions"}[kind]
    result = {name: page["items"], "next_cursor": page["next_cursor"]}
    if kind == "execution":
        result["total_count"] = page["total_count"]
    return result


# Execution records a run summary has already proven, by reader and record version: a record is
# replaced only with its ETag matched, so a new version is proven again. Proofs that checked a
# publication for the reader are never kept, since that access can change while the record does not.
_PROVEN_LIMIT = 50000
_PROVEN_SECONDS = 600
_proven = OrderedDict()
_proven_lock = threading.Lock()


def _proven_key(workflow, run_id, reader_user_id, row):
    etag = row.get("_etag")
    if not isinstance(etag, str) or not etag:
        return None
    return (workflow.get("id"), run_id, reader_user_id, row.get("id"), etag)


def _was_proven(key, now):
    with _proven_lock:
        proven_at = _proven.get(key)
        if proven_at is None or now - proven_at > _PROVEN_SECONDS:
            return False
        _proven.move_to_end(key)
        return True


def _remember_proven(keys, now):
    with _proven_lock:
        for key in keys:
            _proven[key] = now
            _proven.move_to_end(key)
        while len(_proven) > _PROVEN_LIMIT:
            _proven.popitem(last=False)


def workflow_execution_summary_entries(workflow, run_id, *, reader_user_id, limit, since=None, marker_of=None):
    """Every execution's public entry for one run, read once for its step-by-step summary.

    One control read, one snapshot read, one journal query and one lineage authorization serve
    the whole read. Each record is proven from the row the query returned, with the same
    ``authorize_execution_payload`` the history pages apply to their re-read of it, once per
    record version for each reader (``_proven``): a poll of a running workflow proves only the
    records that changed since the last one.

    ``marker_of(control)`` names what the summary was read from. Every journal commit advances
    the control row's version in the same batch as its record, so a caller that sends back the
    marker it last saw (``since``) is answered ``unchanged`` from the control read alone.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("A run summary needs a positive execution limit.")
    store = workflow_runtime_store(workflow, run_id)
    control = store.read()
    if control.get("schema_version") != 2:
        raise ValueError("Execution history is available only for structured workflow runs.")
    marker = marker_of(control) if marker_of else None
    if since is not None and marker is not None and since == marker:
        return {"unchanged": True, "marker": marker}
    definition = store.run_definition()
    authorization = WorkflowLineageAuthorization(definition, run_id, reader_user_id=reader_user_id, store=store)
    rows = store.journal_rows("execution", control, limit=limit + 1)
    entries, proven, now = [], [], time.monotonic()
    for row in rows[:limit]:
        key = _proven_key(workflow, run_id, reader_user_id, row)
        if key is None or not _was_proven(key, now):
            authorize_execution_payload(definition, run_id, row["payload"], reader_user_id=reader_user_id,
                                        authorization=authorization)
            if key is not None:
                proven.append(key)
        entries.append(public_workflow_journal_entry(row, "execution"))
    if not authorization.publications:
        _remember_proven(proven, now)
    return {"executions": entries, "partial": len(rows) > limit, "definition": definition, "marker": marker}


def workflow_execution_result_page(workflow, run_id, execution_id, attempt, *, reader_user_id,
                                   output="authoritative", offset=0, limit=2000):
    store = workflow_runtime_store(workflow, run_id)
    workflow = store.run_definition()
    record = store.journal_read("attempt", [execution_id, attempt])
    if record is None:
        raise LookupError("Execution attempt not found.")
    payload = record["payload"]
    summary = payload.get("workflow_result") or {}
    identity = summary.get("producer") or {}
    expected = workflow_node_identity(
        workflow, run_id, payload["node_id"], execution_id, attempt,
        task_id=payload.get("task_id"), iteration_path=payload.get("iteration_path") or [],
    )
    if not summary.get("result_ref"):
        authorize_execution_payload(workflow, run_id, payload, reader_user_id=reader_user_id)
        reason = workflow_result_availability(payload)["reason"]
        error = WorkflowRuntimeConflict(
            "workflow_result_unavailable",
            "A generated candidate is unverified. No result artifact was committed." if reason == "candidate_unverified"
            else "No result artifact was committed for this exact attempt. Generated work may still exist.",
        )
        error.reason = reason
        raise error
    if identity != expected:
        raise ValueError("The exact attempt result identity is invalid.")
    manifest, _ = authorize_workflow_node_result_read(
        workflow, run_id, identity, summary["result_ref"], reader_user_id=reader_user_id,
    )
    name = manifest.get("authoritative_output") if output == "authoritative" else output
    reference = summary["result_ref"] if name == "manifest" else (manifest.get("outputs", {}).get(name) or {}).get("result_ref")
    if not reference:
        raise LookupError("The selected output was not produced.")
    descriptor = (manifest.get("outputs") or {}).get(name) or {}
    for _ in range(WORKFLOW_MAX_EXECUTION_ADMISSIONS):
        selected = descriptor.get("selected_producer")
        if not selected or name == "manifest":
            break
        identity = selected["producer"]
        manifest = load_node_result(workflow, run_id, identity, selected["result_ref"])
        descriptor = (manifest.get("outputs") or {}).get(selected["output_name"]) or {}
        if descriptor.get("result_ref") != selected["output_ref"]:
            raise ValueError("The selected producer output changed.")
        reference = descriptor["result_ref"]
    else:
        raise ValueError("The selected producer lineage is invalid.")
    return {
        **read_workflow_node_result_page(
            workflow, run_id, identity.get("task_id"), reference, **result_selectors(identity), offset=offset, limit=limit,
        ), "output_name": name,
    }
