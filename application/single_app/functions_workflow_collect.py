# functions_workflow_collect.py
"""Exact, model-free collection of declared per-item output receipts."""

from copy import deepcopy


from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_collection_contract import _CollectionContract
from functions_workflow_identity import workflow_node_identity
from functions_workflow_loop_proofs import read_frozen_item
from functions_workflow_node_results import open_workflow_record_input, result_selectors
from functions_workflow_result_store import _quota_bytes
from functions_workflow_results import workflow_result_summary
from functions_workflow_result_sections import _encoded_result_size


def collect_workflow_loop(execution, node, loop_node, frozen, frozen_ref, loop_state, *, actor_user_id,
                          control_receipts=()):
    from functions_workflow_collections import CollectionWriteBudget, RecordTreeWriter, RecordIdentityValidator

    if loop_state.get("state") != "completed" or loop_state.get("next_index") != frozen["count"]:
        raise ValueError("Collect requires the complete traversal of its frozen loop.")
    export = next(
        (binding for binding in loop_node["body"]["outputs"] if binding["name"] == node["source"]["output"]), None,
    )
    if export is None:
        raise ValueError("The collected body output is not declared.")
    attempt = int(execution.unit("collect").get("attempt") or 1)
    selectors = execution.selectors(attempt=attempt)
    identity = workflow_node_identity(
        execution.workflow, execution.run_id, node["id"], selectors["execution_id"],
        attempt, iteration_path=selectors["iteration_path"],
    )
    maximum = _quota_bytes(execution.settings)
    budget = CollectionWriteBudget(maximum)

    def save(section):
        execution.check()
        return execution.save_result(
            execution.workflow, execution.run_id, None, section, settings=execution.settings, **selectors,
        )

    def load(reference):
        return execution.load_result(
            execution.workflow, execution.run_id, None, reference, **selectors,
        )

    kind = node["output_contract"]["kind"]
    output_name = "documents" if kind == "document_results" else "records"
    records = RecordTreeWriter(identity, output_name, kind, save, max_result_bytes=maximum, budget=budget)
    lineage = RecordTreeWriter(identity, "lineage", "records", save, max_result_bytes=maximum, budget=budget)
    contributors = RecordTreeWriter(identity, "contributors", "records", save, max_result_bytes=maximum, budget=budget)
    coverage_pages = RecordTreeWriter(identity, "item_coverage", "records", save, max_result_bytes=maximum, budget=budget)
    validator = _CollectionContract(node["output_contract"])
    identity_validator = (
        RecordIdentityValidator(
            node["output_contract"]["identity_field"], records, load,
        ) if node["output_contract"].get("identity_field") else None
    )
    counts = {"expected_count": frozen["count"], "processed_count": 0, "empty_count": 0,
              "skipped_count": 0, "failed_count": 0, "partial_count": 0}
    invalid, incomplete = [], []
    for receipt in control_receipts:
        lineage.append(receipt)
    for index in range(frozen["count"]):
        execution.check()
        item = read_frozen_item(
            execution.workflow, execution.run_id, frozen, index, load_result=execution.load_result,
        )
        row = execution.store.journal_read("iteration", [frozen["identity"]["execution_id"], item["item_id"]])
        outcome = (row or {}).get("payload") or {}
        if outcome.get("index") != index or outcome.get("item_sha256") != item["item_sha256"]:
            raise AnalysisResultUnavailable("workflow_iteration_outcome_invalid")
        coverage = {"item_id": item["item_id"], "index": index, "state": outcome.get("state")}
        if outcome.get("state") not in {"completed", "skipped"}:
            counts["failed_count"] += 1
            invalid.append("failed_loop_item")
            coverage_pages.append(coverage)
            continue
        exports = execution.load_result(
            execution.workflow, execution.run_id, None, outcome["exports_ref"], **result_selectors(frozen["identity"]),
        )
        if (
            exports.get("version") != "workflow-loop-exports-v1"
            or exports.get("loop_execution_id") != frozen["identity"]["execution_id"]
            or exports.get("item_id") != item["item_id"] or exports.get("index") != index
        ):
            raise AnalysisResultUnavailable("workflow_iteration_outcome_invalid")
        receipt = exports["exports"].get(export["name"])
        if receipt is None:
            counts["skipped_count"] += 1
            (invalid if export["required"] else incomplete).append(
                "missing_required_body_output" if export["required"] else "optional_body_output_skipped",
            )
            coverage_pages.append({**coverage, "state": "skipped"})
            continue
        producer = receipt.get("producer") or {}
        expected_path = frozen["identity"]["iteration_path"] + [{
            "loop_id": loop_node["id"], "item_id": item["item_id"], "index": index,
        }]
        if producer.get("iteration_path") != expected_path or producer.get("node_id") != export["source"]["node_id"]:
            raise AnalysisResultUnavailable("workflow_body_export_scope_invalid")
        reader = open_workflow_record_input(
            execution.workflow, execution.run_id, producer, receipt["result_ref"],
            output_name=receipt["output_name"], reader_user_id=actor_user_id,
            allow_partial=export["allow_partial"] and node["output_contract"]["allow_partial"],
            load_result=execution.load_result,
        )
        if reader.kind != kind or reader.receipt["output_ref"] != receipt["output_ref"]:
            raise AnalysisResultUnavailable("workflow_body_export_invalid")
        start = validator.count
        for record in reader.iter_records():
            records.append(record)
            validator.add(record)
            if identity_validator is not None:
                identity_validator.add(record)
        reader.recheck()
        length = validator.count - start
        lineage.append(receipt)
        contributors.append({
            **receipt, "item_id": item["item_id"], "item_index": index,
            "record_offset": start, "record_count": length, "producer_record_offset": 0,
        })
        partial = (reader.manifest.get("workflow_validation") or {}).get("status") == "accepted_partial"
        if partial:
            counts["partial_count"] += 1
            incomplete.append("producer_coverage_incomplete")
        counts["processed_count"] += 1
        counts["empty_count"] += int(length == 0)
        coverage_pages.append({
            **coverage, "state": "completed_partial" if partial else "completed_empty" if not length else "completed",
            "record_count": length,
        })
    validation = validator.finish(
        invalid=invalid, incomplete=incomplete,
        identities=identity_validator.finish() if identity_validator is not None else None,
    )
    coverage = {
        **counts, "record_count": validator.count,
        "status": "completed" if validation["status"] == "valid" else "incomplete",
    }
    manifest = {
        "contract_version": "workflow-result-v2", "identity": identity,
        "execution": {"status": "succeeded" if validation["eligible"] else validation["status"]},
        "authoritative_output": output_name, "outputs": {output_name: records.finish()},
        "consumed_inputs_index": lineage.finish(), "contributors_index": contributors.finish(),
        "item_coverage_index": coverage_pages.finish(),
        "coverage": coverage, "workflow_validation": validation,
        "validation": {"status": "partial" if validation["status"] == "accepted_partial" else validation["status"]},
        "record_count": validator.count, "analysis_origin": False,
        "iteration_inputs": deepcopy(execution.iteration_inputs),
        "frozen_loop": {"producer": frozen["identity"], "manifest_ref": frozen_ref},
    }
    if identity_validator is not None:
        manifest["record_identity_index"] = identity_validator.index_descriptor
    budget.consume(_encoded_result_size(manifest))
    reference = save(manifest)
    return workflow_result_summary(manifest, reference)
