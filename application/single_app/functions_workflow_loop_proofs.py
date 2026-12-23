# functions_workflow_loop_proofs.py
"""Frozen loop membership and the proof of an iteration path, read from a run's journal.

The lineage walk in ``functions_workflow_node_results`` reads these. ``functions_workflow_iterations``
freezes a loop and reads its items for a person, through that walk, so the proofs sit below it.
"""

from copy import deepcopy

from functions_analysis_access import AnalysisResultUnavailable
from functions_workflow_identity import (
    canonical_digest, normalize_workflow_iteration_path, workflow_execution_id, workflow_node_identity,
)
from functions_workflow_repeat_proofs import load_repeat_admission, validate_repeat_source_receipt
from functions_workflow_result_sections import read_result_records
from functions_workflow_result_store import load_workflow_node_result
from functions_workflow_runtime_store import workflow_runtime_store


FROZEN_ITEMS_VERSION = "workflow-frozen-items-v1"


def _selectors(identity):
    return {name: identity[name] for name in ("node_id", "execution_id", "iteration_path", "attempt")}


def loop_execution_identity(workflow, run_id, loop_id, parent_path):
    return workflow_node_identity(
        workflow, run_id, loop_id, workflow_execution_id(workflow, run_id, loop_id, parent_path),
        1, iteration_path=parent_path,
    )


def _item_digest(item):
    return canonical_digest({key: value for key, value in item.items() if key not in {"item_id", "item_sha256"}})


def _item_id(identity, index, digest):
    return canonical_digest({"loop_execution_id": identity["execution_id"], "index": index, "item_sha256": digest})


def load_frozen_loop(workflow, run_id, identity, *, store=None, load_result=load_workflow_node_result):
    expected = loop_execution_identity(workflow, run_id, identity["node_id"], identity["iteration_path"])
    if identity != expected:
        raise AnalysisResultUnavailable("workflow_loop_identity_invalid")
    store = store or workflow_runtime_store(workflow, run_id)
    row = store.journal_read("loop", identity["execution_id"])
    payload = (row or {}).get("payload") or {}
    reference = payload.get("manifest_ref")
    if payload.get("identity") != identity or not isinstance(reference, dict):
        raise AnalysisResultUnavailable("workflow_loop_manifest_unavailable")
    manifest = load_result(workflow, run_id, None, reference, **_selectors(identity))
    pending = list(workflow["flow"]["nodes"])
    node = None
    while pending:
        candidate = pending.pop()
        if candidate["id"] == identity["node_id"] and candidate["kind"] == "for_each":
            node = candidate
            break
        if candidate["kind"] in {"for_each", "repeat_until"}:
            pending.extend(candidate["body"]["nodes"])
        elif candidate["kind"] == "if":
            pending.extend(candidate["then"]["nodes"])
            pending.extend(candidate["else"]["nodes"])
    if (
        node is None or manifest.get("contract_version") != FROZEN_ITEMS_VERSION or manifest.get("identity") != identity
        or type(manifest.get("count")) is not int or manifest["count"] != payload.get("count")
        or manifest.get("max_items") != payload.get("max_items")
        or not 0 <= manifest["count"] <= manifest["max_items"]
        or manifest.get("selection") != node["iterable"]
        or manifest["max_items"] != min(node["max_items"], (store.read().get("loop_policy") or {}).get("max_items", 500))
        or (manifest.get("outputs", {}).get("items") or {}).get("record_count") != manifest["count"]
        or manifest.get("selection_sha256") != canonical_digest(manifest.get("selection"))
    ):
        raise AnalysisResultUnavailable("workflow_loop_manifest_invalid")
    if node["iterable"]["kind"] == "input":
        binding = next((value for value in node["inputs"] if value["name"] == node["iterable"]["name"]), None)
        source = manifest.get("source_receipt") or {}
        producer = source.get("producer") or {}
        if binding is None or manifest.get("source_allow_partial") != binding["allow_partial"]:
            raise AnalysisResultUnavailable("workflow_loop_source_receipt_invalid")
        if binding["source"]["kind"] == "repeat_state":
            validate_repeat_source_receipt(
                workflow, run_id, binding["source"], source, identity["iteration_path"],
                store=store, load_result=load_result,
            )
        elif (
            producer.get("node_id") != binding["source"]["node_id"]
            or producer.get("workflow_id") != workflow["id"] or producer.get("run_id") != run_id
            or len(producer.get("iteration_path") or []) > len(identity["iteration_path"])
            or (producer.get("iteration_path") or []) != identity["iteration_path"][:len(producer.get("iteration_path") or [])]
        ):
            raise AnalysisResultUnavailable("workflow_loop_source_receipt_invalid")
    elif manifest.get("source_receipt") is not None:
        raise AnalysisResultUnavailable("workflow_loop_source_receipt_invalid")
    return manifest, reference, payload


def read_frozen_item(workflow, run_id, manifest, index, *, load_result=load_workflow_node_result):
    if type(index) is not int or not 0 <= index < manifest["count"]:
        raise AnalysisResultUnavailable("workflow_loop_item_invalid")
    identity = manifest["identity"]
    rows, total = read_result_records(
        manifest, "items",
        lambda ref: load_result(workflow, run_id, None, ref, **_selectors(identity)),
        offset=index, limit=1,
    )
    if total != manifest["count"] or len(rows) != 1:
        raise AnalysisResultUnavailable("workflow_loop_item_invalid")
    item = rows[0]
    if (
        item.get("index") != index or item.get("item_sha256") != _item_digest(item)
        or item.get("item_id") != _item_id(identity, index, item["item_sha256"])
        or item.get("kind") not in {"record", "document"}
    ):
        raise AnalysisResultUnavailable("workflow_loop_item_invalid")
    return item


def frozen_item_receipt(manifest, reference, item):
    return {
        "loop_id": manifest["identity"]["node_id"],
        "loop_execution_id": manifest["identity"]["execution_id"],
        "manifest_ref": deepcopy(reference), "item_id": item["item_id"], "index": item["index"],
        "item_sha256": item["item_sha256"],
    }


def iteration_path_proofs(workflow, run_id, identity, *, receipts=None, store=None,
                          load_result=load_workflow_node_result):
    try:
        path = normalize_workflow_iteration_path(identity.get("iteration_path") or [])
        if identity.get("node_id") and identity.get("execution_id") != workflow_execution_id(
            workflow, run_id, identity["node_id"], path,
        ):
            raise ValueError("Mismatched execution path.")
    except ValueError as exc:
        raise AnalysisResultUnavailable("workflow_iteration_receipt_invalid") from exc
    if receipts is not None and (not isinstance(receipts, list) or len(receipts) != len(path)):
        raise AnalysisResultUnavailable("workflow_iteration_receipt_invalid")
    store = store or workflow_runtime_store(workflow, run_id)
    verified, dependencies = [], []
    for index, frame in enumerate(path):
        producer = loop_execution_identity(workflow, run_id, frame["loop_id"], path[:index])
        if "iteration" in frame:
            _, expected = load_repeat_admission(workflow, run_id, producer, frame["iteration"], store=store)
            dependencies.append(("admission", producer, frame["iteration"]))
        else:
            manifest, reference, _ = load_frozen_loop(
                workflow, run_id, producer, store=store, load_result=load_result,
            )
            item = read_frozen_item(workflow, run_id, manifest, frame["index"], load_result=load_result)
            if frame["item_id"] != item["item_id"]:
                raise AnalysisResultUnavailable("workflow_loop_item_invalid")
            expected = frozen_item_receipt(manifest, reference, item)
            dependencies.append((
                "frozen_item", {"producer": producer, "manifest_ref": reference}, frame["index"], frame["item_id"],
            ))
        if receipts is not None and receipts[index] != expected:
            raise AnalysisResultUnavailable("workflow_iteration_receipt_invalid")
        verified.append(expected)
    return verified, dependencies
