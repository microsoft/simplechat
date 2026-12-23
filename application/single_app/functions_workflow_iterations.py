# functions_workflow_iterations.py
"""Immutable loop membership and execution-scoped current-item receipts."""

import hashlib
import json
from copy import deepcopy

from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_identity import canonical_digest
from functions_workflow_loop_proofs import (
    FROZEN_ITEMS_VERSION, _item_digest, _item_id, iteration_path_proofs, load_frozen_loop,
    loop_execution_identity, _selectors,
)
from functions_workflow_result_store import load_workflow_node_result, _quota_bytes
from functions_workflow_runtime_store import workflow_runtime_store


def freeze_workflow_loop(execution, node, *, actor_user_id, record_input=None, consumed_inputs=()):
    """Seal membership before admitting any body invocation; never save a prefix."""
    from functions_workflow_collections import CollectionWriteBudget, RecordTreeWriter
    from functions_workflow_loop_inputs import (
        WorkflowLoopInputError, iter_workflow_loop_documents, reauthorize_workflow_loop_document,
    )
    from functions_workflow_result_sections import _encoded_result_size, iter_result_records

    identity = loop_execution_identity(
        execution.workflow, execution.run_id, node["id"], execution.iteration_path,
    )
    saved = execution.store.journal_read("loop", identity["execution_id"])
    if saved is not None:
        return load_frozen_loop(
            execution.workflow, execution.run_id, identity, store=execution.store,
            load_result=execution.load_result,
        )
    control = execution.check()
    limit = min(node["max_items"], (control.get("loop_policy") or {}).get("max_items", 500))
    iterable = node["iterable"]
    capture = {}
    source_receipt = deepcopy(record_input.receipt) if record_input is not None else None
    if iterable["kind"] == "input":
        if record_input is None:
            raise ValueError("A saved-record loop requires its exact authorized collection.")
        if record_input.record_count > limit:
            execution.pause_input(
                f"This collection contains {record_input.record_count} items. This run allows {limit}. "
                f"Select {limit} or fewer items before starting a new run.",
                code="loop_item_limit_exceeded",
            )
        entries = (
            {"kind": "record", "source_ordinal": index, "record_sha256": canonical_digest(value)}
            for index, value in enumerate(record_input.iter_records())
        )
    else:
        entries = (
            {"kind": "document", **entry}
            for entry in iter_workflow_loop_documents(
                execution.workflow, iterable, actor_user_id=actor_user_id, max_items=limit,
                settings={**execution.settings, "workflow_max_loop_items": (control.get("loop_policy") or {}).get("max_items", 500)},
                check=execution.check, capture_metadata=capture,
            )
        )

    def save(section):
        execution.check()
        return execution.save_result(
            execution.workflow, execution.run_id, None, section, settings=execution.settings,
            **_selectors(identity),
        )

    maximum = _quota_bytes(execution.settings)
    budget = CollectionWriteBudget(maximum)
    writer = RecordTreeWriter(
        identity, "items", "records", save, max_result_bytes=_quota_bytes(execution.settings),
        contract_version=FROZEN_ITEMS_VERSION, budget=budget,
    )
    membership = hashlib.sha256()
    count = 0
    for count, value in enumerate(entries, start=1):
        if count > limit:
            execution.pause_input(
                f"This selection contains at least {count} items. This run allows {limit}. "
                f"Narrow the query or select {limit} or fewer documents before starting a new run.",
                code="loop_item_limit_exceeded",
            )
        item = {**deepcopy(value), "index": count - 1}
        digest = _item_digest(item)
        item.update(item_sha256=digest, item_id=_item_id(identity, count - 1, digest))
        writer.append(item)
        membership.update(json.dumps(
            [item["index"], item["item_id"], digest], ensure_ascii=True, separators=(",", ":"),
        ).encode("ascii") + b"\n")
    if record_input is None and (
        capture.get("complete") is not True or capture.get("count") != count or capture.get("count_exact") is not True
    ):
        raise WorkflowLoopInputError(
            "The complete document selection could not be confirmed. No loop body work was admitted.",
            code="workflow_loop_capture_incomplete",
        )
    descriptor = writer.finish()
    if record_input is not None:
        record_input.recheck()
    else:
        captured = {"contract_version": FROZEN_ITEMS_VERSION, "identity": identity, "outputs": {"items": descriptor}}
        for item in iter_result_records(
            captured, "items",
            lambda ref: execution.load_result(execution.workflow, execution.run_id, None, ref, **_selectors(identity)),
        ):
            execution.check()
            reauthorize_workflow_loop_document(execution.workflow, item, actor_user_id=actor_user_id)
    manifest = {
        "contract_version": FROZEN_ITEMS_VERSION, "identity": identity,
        "outputs": {"items": descriptor}, "count": count, "max_items": limit,
        "item_key": node["item_key"], "selection": deepcopy(iterable),
        "selection_sha256": canonical_digest(iterable), "membership_sha256": membership.hexdigest(),
        "source_receipt": source_receipt, "consumed_inputs": list(consumed_inputs),
        "source_allow_partial": bool(record_input is not None and record_input.allow_partial),
        "capture": capture if record_input is None else {
            "complete": True, "count": count, "count_exact": True, "query_mode": "saved_output",
        },
        "iteration_inputs": deepcopy(execution.iteration_inputs),
        "frozen_at": execution.store._now().isoformat(),
    }
    budget.consume(_encoded_result_size(manifest))
    reference = save(manifest)
    payload = {
        "execution_id": identity["execution_id"], "node_id": node["id"],
        "identity": identity, "manifest_ref": reference, "count": count, "max_items": limit,
        "next_index": 0, "state": "running", "completed": 0, "skipped": 0, "failed": 0,
        "frozen_at": manifest["frozen_at"],
    }
    execution.store.journal_commit(
        execution.lease.token, "loop", identity["execution_id"], payload, immutable=True,
        updates={"cursor": execution.cursor()},
    )
    return manifest, reference, payload


def _authorize_frozen_document(workflow, item, reader_user_id):
    """Input check for a document item read as a loop input: access, not held, same frozen version."""
    from functions_workflow_loop_inputs import WorkflowLoopInputError, reauthorize_workflow_loop_document

    try:
        return reauthorize_workflow_loop_document(workflow, item, actor_user_id=reader_user_id)
    except WorkflowLoopInputError as exc:
        raise AnalysisResultUnavailable(exc.code) from exc


def load_frozen_item_value(workflow, run_id, manifest, item, *, reader_user_id,
                           load_result=load_workflow_node_result, source_resolver=None):
    if item["kind"] == "record":
        from functions_workflow_node_results import open_workflow_record_input

        receipt = manifest.get("source_receipt") or {}
        reader = open_workflow_record_input(
            workflow, run_id, receipt.get("producer"), receipt.get("result_ref"),
            output_name=receipt.get("output_name"), reader_user_id=reader_user_id,
            allow_partial=manifest.get("source_allow_partial", False),
            load_result=load_result, source_resolver=source_resolver,
        )
        if receipt.get("repeat_state"):
            reader.receipt["repeat_state"] = deepcopy(receipt["repeat_state"])
        rows, _ = reader.read_records(offset=item["source_ordinal"], limit=1)
        if len(rows) != 1 or canonical_digest(rows[0]) != item["record_sha256"]:
            raise AnalysisResultUnavailable("workflow_loop_item_changed")
        value = rows[0]
    else:
        _authorize_frozen_document(workflow, item, reader_user_id)
        value = item["document"]
    return {"value": deepcopy(value), "key": item["item_id"], "index": item["index"]}


def authorize_frozen_loop(workflow, run_id, binding, *, reader_user_id,
                          load_result=load_workflow_node_result, source_resolver=None, store=None, source_callback=None):
    from functions_workflow_node_results import WorkflowLineageAuthorization

    authorization = WorkflowLineageAuthorization(
        workflow, run_id, reader_user_id=reader_user_id, load_result=load_result, source_resolver=source_resolver,
        include_sources=source_callback is None, source_callback=source_callback,
        store=store or workflow_runtime_store(workflow, run_id),
    )
    authorization.walk([("frozen", binding)])
    return authorization.access()


def authorize_iteration_path(workflow, run_id, identity, *, reader_user_id, receipts=None,
                             load_result=load_workflow_node_result, source_resolver=None, store=None):
    from functions_workflow_node_results import WorkflowLineageAuthorization

    store = store or workflow_runtime_store(workflow, run_id)
    verified, dependencies = iteration_path_proofs(
        workflow, run_id, identity, receipts=receipts, store=store, load_result=load_result,
    )
    authorization = WorkflowLineageAuthorization(
        workflow, run_id, reader_user_id=reader_user_id, load_result=load_result,
        source_resolver=source_resolver, store=store,
    )
    authorization.walk(dependencies)
    return verified
