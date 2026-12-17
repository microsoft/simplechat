# functions_workflow_repeat_state.py
"""Exact, reference-only state and sealed lifetime admissions for Repeat until.

Validator and reader imports are deferred at bound operations, so importing this
module starts no client. The proofs of saved states are in functions_workflow_repeat_proofs.
"""

import json
from copy import deepcopy

from functions_workflow_definition_contract import WorkflowInputError
from functions_workflow_identity import canonical_digest
from functions_workflow_repeat_proofs import (
    load_repeat_admission, load_repeat_head, repeat_identity, repeat_iteration_receipt, REPEAT_STATE_VERSION,
    _selectors, _transition,
)
from functions_workflow_result_store import load_workflow_node_result, _quota_bytes
from functions_workflow_runtime_contract import (
    REPEAT_SUMMARY_FIELDS,
    log_repeat_event,
    repeat_summary,
    validate_repeat_gate_summary,
)
from functions_workflow_runtime_store import WorkflowRuntimeConflict

# The names other modules import from here, including those defined in functions_workflow_runtime_contract.
__all__ = [
    "REPEAT_STATE_VERSION",
    "REPEAT_SUMMARY_FIELDS",
    "WorkflowRuntimeConflict",
    "current_repeat_state",
    "load_repeat_admission",
    "load_repeat_head",
    "log_repeat_event",
    "prepare_repeat_grant",
    "prepare_repeat_state",
    "repeat_identity",
    "repeat_iteration_receipt",
    "repeat_summary",
    "validate_repeat_gate_summary",
]


def _plain_receipt(receipt):
    return {name: deepcopy(value) for name, value in receipt.items() if name not in {"input_name", "control"}}


def current_repeat_state(workflow, run_id, path, source, *, reader_user_id, store,
                         load_result=load_workflow_node_result):
    from functions_workflow_node_results import WorkflowLineageAuthorization

    position = next((index for index, frame in enumerate(path) if frame["loop_id"] == source["loop_id"]), None)
    if position is None or "iteration" not in path[position]:
        raise WorkflowInputError("Current Repeat state is outside its admitted body.")
    identity = repeat_identity(workflow, run_id, source["loop_id"], path[:position])
    iteration = path[position]["iteration"]
    admission, _ = load_repeat_admission(workflow, run_id, identity, iteration, store=store)
    authorization = WorkflowLineageAuthorization(
        workflow, run_id, reader_user_id=reader_user_id, load_result=load_result, store=store,
    )
    state = authorization.authorize_repeat(identity, admission["before_state_ref"])
    slot = state["slots"].get(source["state_name"])
    if slot is None:
        raise WorkflowInputError("The requested Repeat state slot is not declared.")
    receipt = {
        **_plain_receipt(slot["receipt"]),
        "repeat_state": {
            **repeat_iteration_receipt(identity, iteration, admission["before_state_ref"]),
            "state_name": source["state_name"],
        },
    }
    return slot, receipt


def prepare_repeat_state(flow, node, identity, *, previous=None, previous_ref=None, outputs=None, consumed_inputs=None):
    from functions_workflow_collection_contract import _CollectionContract
    from functions_workflow_collections import (
        COLLECTION_MATERIALIZATION_BYTES, CollectionWriteBudget, RecordIdentityValidator,
    )
    from functions_workflow_node_results import (
        authorize_workflow_node_result_read, load_node_result, load_workflow_node_input, open_workflow_record_input,
    )
    from functions_workflow_result_sections import _encoded_result_size, _require_completed_result
    from functions_workflow_validation import validate_workflow_task_output, workflow_coverage_status

    execution = flow.execution
    slots = {}
    outputs = outputs or {}
    maximum = _quota_bytes(execution.settings)
    budget = CollectionWriteBudget(maximum)

    def save(value):
        execution.check()
        return execution.save_result(
            flow.workflow, flow.run_id, None, value, settings=execution.settings, **_selectors(identity),
        )

    for declaration in node["state"]:
        contract = declaration["output_contract"]
        if previous is None:
            resolved = flow.resolve([{
                "name": declaration["name"], "source": declaration["initial"], "required": True,
                "expected_kind": contract["kind"], "allow_partial": contract["allow_partial"],
            }], metadata_only=True)
            receipt = _plain_receipt(resolved["bound_inputs"][0])
        else:
            receipt = deepcopy(outputs.get(declaration["next"]))
            if receipt is None:
                raise WorkflowInputError("A required next-state output did not finish.")
        manifest, _ = authorize_workflow_node_result_read(
            flow.workflow, flow.run_id, receipt["producer"], receipt["result_ref"],
            reader_user_id=flow.actor_user_id, load_result=execution.load_result,
        )
        _require_completed_result(manifest, allow_partial=contract["allow_partial"])
        descriptor = manifest["outputs"].get(receipt["output_name"]) or {}
        if descriptor.get("result_ref") != receipt["output_ref"] or descriptor.get("kind") != contract["kind"]:
            raise WorkflowInputError("Repeat state must preserve its exact declared output kind.")
        coverage = deepcopy(manifest.get("coverage") or {})
        inherited = (previous or {}).get("slots", {}).get(declaration["name"], {})
        producer_partial = (manifest.get("workflow_validation") or {}).get("status") == "accepted_partial"
        inherited_partial = (inherited.get("workflow_validation") or {}).get("status") == "accepted_partial"
        if contract["kind"] in {"records", "document_results"}:
            reader = open_workflow_record_input(
                flow.workflow, flow.run_id, receipt["producer"], receipt["result_ref"],
                output_name=receipt["output_name"], reader_user_id=flow.actor_user_id,
                allow_partial=contract["allow_partial"], load_result=execution.load_result,
            )
            validator = _CollectionContract(contract)
            identities = None
            if contract.get("identity_field"):
                identities = RecordIdentityValidator(
                    contract["identity_field"], identity, save,
                    lambda ref: execution.load_result(flow.workflow, flow.run_id, None, ref, **_selectors(identity)),
                    max_result_bytes=maximum, budget=budget, contract_version=REPEAT_STATE_VERSION,
                    output_name=f"state:{declaration['name']}:identity",
                )
            for record in reader.iter_records():
                execution.check()
                validator.add(record)
                if identities is not None:
                    identities.add(record)
            incomplete = ["producer_coverage_incomplete"] if producer_partial or inherited_partial else []
            if contract["require_complete_coverage"] and workflow_coverage_status(coverage) != "complete":
                incomplete.append(f"coverage_{workflow_coverage_status(coverage)}")
            validation = validator.finish(
                invalid=[], incomplete=incomplete, identities=identities.finish() if identities else None,
            )
        else:
            payload, _ = load_workflow_node_input(
                flow.workflow, flow.run_id, receipt["producer"], receipt["result_ref"],
                output_name=receipt["output_name"], reader_user_id=flow.actor_user_id,
                allow_partial=contract["allow_partial"], load_result=execution.load_result,
                max_bytes=COLLECTION_MATERIALIZATION_BYTES,
            )
            output = json.loads(payload)
            validation = validate_workflow_task_output({
                **manifest, "authoritative_output": "state",
                "outputs": {"state": {"kind": output["kind"], "value": output["value"]}},
                "validation": {"status": "accepted_partial"} if producer_partial or inherited_partial else manifest.get("validation", {}),
            }, contract)
        if validation["eligible"] is not True:
            raise WorkflowInputError("Repeat state did not satisfy its declared output contract; the original output was retained.")
        limitations = list(dict.fromkeys([
            *(inherited.get("limitations") or []), *(validation.get("reason_codes") or []),
            *((manifest.get("workflow_validation") or {}).get("reason_codes") or []),
        ]))
        slots[declaration["name"]] = {
            "kind": contract["kind"], "contract_sha256": canonical_digest(contract), "receipt": receipt,
            "workflow_validation": validation, "coverage": coverage, "limitations": limitations,
            **({"prior_coverage": inherited.get("prior_coverage") or inherited.get("coverage") or {}}
               if inherited_partial else {}),
        }
    outputs_partial = any(
        (load_node_result(
            flow.workflow, flow.run_id, receipt["producer"], receipt["result_ref"], load_result=execution.load_result,
        ).get("workflow_validation") or {}).get("status") == "accepted_partial"
        for receipt in outputs.values()
    )
    state = {
        "contract_version": REPEAT_STATE_VERSION, "identity": deepcopy(identity),
        "state_index": 0 if previous is None else previous["state_index"] + 1,
        "slots": slots, "previous_state_ref": deepcopy(previous_ref), "body_outputs": deepcopy(outputs),
        "consumed_inputs": deepcopy(flow.control_receipts if consumed_inputs is None else consumed_inputs),
        "iteration_inputs": deepcopy(execution.iteration_inputs[:len(identity["iteration_path"])]),
        "partial": bool((previous or {}).get("partial")) or outputs_partial or any(
            slot["workflow_validation"]["status"] == "accepted_partial" for slot in slots.values()
        ),
    }
    budget.consume(_encoded_result_size(state))
    return state, save(state)


def prepare_repeat_grant(store, control, gate, *, actor_user_id):
    from functions_workflow_node_results import WorkflowLineageAuthorization

    if gate.get("reason_code") != "repeat_iteration_limit" or gate.get("choices") != ["continue_repeat", "cancel"]:
        raise WorkflowRuntimeConflict("invalid_repeat_gate")
    validate_repeat_gate_summary(gate.get("repeat"))
    workflow = store.run_definition()
    identity = repeat_identity(workflow, store.identity["run_id"], gate["node_id"], gate["iteration_path"])
    _, head, row = load_repeat_head(workflow, store.identity["run_id"], identity, store=store)
    transition = _transition(workflow, store.identity["run_id"], identity, head["next_iteration"] - 1, store=store)
    if (
        control["state"] != "paused" or head["state"] != "waiting_manual_continue"
        or gate.get("execution_id") != identity["execution_id"] or gate.get("attempt") != 1
        or gate.get("definition_revision") != control["definition_revision"]
        or gate["repeat"] != repeat_summary(head) or gate.get("input_digest") != canonical_digest(transition)
        or transition.get("gate_id") != gate["id"] or transition["outcome"] != "exhausted"
        or head["current_state_ref"] != transition["after_state_ref"]
        or head["batch_usage"] != head["batch_size"]
    ):
        raise WorkflowRuntimeConflict("repeat_gate_changed")
    for reader in dict.fromkeys([actor_user_id, control["actor_user_id"]]):
        authorization = WorkflowLineageAuthorization(
            workflow, store.identity["run_id"], reader_user_id=reader, store=store,
        )
        authorization.authorize_repeat(identity, head["current_state_ref"])
    return row, {
        **head, "state": "running", "batch_number": head["batch_number"] + 1,
        "batch_start_iteration": head["next_iteration"], "batch_usage": 0,
        "continuation_count": head["continuation_count"] + 1, "grant_gate_id": gate["id"],
    }


