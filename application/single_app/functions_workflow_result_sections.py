# functions_workflow_result_sections.py
"""The saved sections of a workflow or analysis result: writing, paged reading and completeness.

``functions_workflow_results`` reads a result with its lineage, and ``functions_workflow_node_results``
walks that lineage through these sections, so they sit below both.
"""

import json
from collections.abc import Mapping

from functions_workflow_result_store import DEFAULT_MAX_RESULT_SIZE_MB


WORKFLOW_RESULT_CONTRACT_VERSION = "workflow-result-v1"
ANALYSIS_RECORD_PAGE_BYTES = 128 * 1024
ANALYSIS_RECORD_PAGE_SIZE = 100
ANALYSIS_MATERIALIZATION_BYTES = 8 * 1024 * 1024
PUBLIC_ANALYSIS_VALIDATION_STATES = frozenset({"valid", "partial", "invalid", "pending", "not_validated"})


class WorkflowResultNotReadyError(ValueError):
    """A downstream task cannot consume an unfinished output as final data."""


def public_analysis_validation(validation):
    """Project legacy or unknown statuses without claiming an unperformed check."""
    public = _json_copy(validation) if isinstance(validation, Mapping) else {}

    def without_superseded_values(value):
        if isinstance(value, dict):
            return {
                key: without_superseded_values(item)
                for key, item in value.items() if key != "reported_value"
            }
        if isinstance(value, list):
            return [without_superseded_values(item) for item in value]
        return value

    public = without_superseded_values(public)
    status = public.get("status")
    public["status"] = status if isinstance(status, str) and status in PUBLIC_ANALYSIS_VALIDATION_STATES else "not_validated"
    return public


def _json_copy(value):
    return json.loads(json.dumps(value, ensure_ascii=True, allow_nan=False))


def _require_completed_result(envelope, *, allow_partial=False):
    if envelope.get("contract_version") not in {WORKFLOW_RESULT_CONTRACT_VERSION, "workflow-result-v2"}:
        raise ValueError("This workflow task result version is not supported.")
    state = (envelope.get("execution") or {}).get("status")
    validation = (envelope.get("validation") or {}).get("status")
    workflow_validation = envelope.get("workflow_validation")
    workflow_status = None
    if workflow_validation is not None:
        if (
            not isinstance(workflow_validation, Mapping) or workflow_validation.get("version") != 1
            or workflow_validation.get("eligible") is not True
        ):
            raise WorkflowResultNotReadyError("The task's output requirements were not satisfied.")
        workflow_status = workflow_validation.get("status")
        if workflow_status not in {"valid", "not_requested", "accepted_partial"}:
            raise WorkflowResultNotReadyError("The task's output requirements were not satisfied.")
    if type(allow_partial) is not bool:
        raise ValueError("Partial-result eligibility must be an explicit boolean.")
    partial = (validation == "partial" or workflow_status == "accepted_partial") and state in {"succeeded", "incomplete"}
    if state == "succeeded" and validation not in {"invalid", "pending"} and (not partial or allow_partial):
        return
    if (
        allow_partial and partial and validation not in {"invalid", "pending"}
        and state in {"succeeded", "incomplete"}
    ):
        if validation == "partial":
            require_readable_analysis_result(envelope)
        return
    raise WorkflowResultNotReadyError(
        "The previous task has no completed authoritative output. Its result and diagnostics "
        "are retained; accepted partial findings require an explicit reporting opt-in, and "
        "invalid or pending results cannot replace the required input."
    )


def require_readable_analysis_result(manifest):
    """Accepted partial findings are readable, but unfinished/invalid work is not final data."""
    state = (manifest.get("execution") or {}).get("status")
    validation = (manifest.get("validation") or {}).get("status")
    if (
        state not in {"succeeded", "incomplete", "pending"}
        or validation in {"pending", "invalid"}
        or (state in {"incomplete", "pending"} and validation != "partial")
    ):
        raise WorkflowResultNotReadyError(
            "This analysis has no readable accepted result yet. Its native execution state "
            "and diagnostics are retained; an unfinished summary cannot replace final records."
        )


def _encoded_result_size(value):
    return len(json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")))


def _save_record_pages(envelope, name, rows, save_section, max_result_bytes, kind="records"):
    pages = []
    page = []
    page_bytes = 2
    total_bytes = _encoded_result_size({
        "contract_version": envelope["contract_version"], "producer": envelope["identity"],
        "output_name": name, "kind": kind, "value": [],
    })
    for record_index, record in enumerate(rows):
        size = _encoded_result_size(record) + 1
        total_bytes += size - 1 + int(record_index > 0)
        if total_bytes > max_result_bytes:
            raise ValueError("The complete analysis record collection exceeds its configured size limit.")
        if page and (len(page) >= ANALYSIS_RECORD_PAGE_SIZE or page_bytes + size > ANALYSIS_RECORD_PAGE_BYTES):
            pages.append(page)
            page = []
            page_bytes = 2
        page.append(record)
        page_bytes += size
    if page:
        pages.append(page)
    if len(pages) <= 1:
        return None
    entries = []
    offset = 0
    for index, records in enumerate(pages):
        page_name = f"{name}:page:{index}"
        reference = save_section({
            "contract_version": envelope["contract_version"], "producer": envelope["identity"],
            "output_name": page_name, "kind": kind, "value": records,
        })
        entries.append({"output_name": page_name, "offset": offset, "count": len(records), "result_ref": reference})
        offset += len(records)
    reference = save_section({
        "contract_version": envelope["contract_version"], "producer": envelope["identity"],
        "output_name": name, "kind": "record_pages",
        "value": {"record_count": len(rows), "pages": entries},
    })
    return {"kind": kind, "storage_kind": "record_pages", "result_ref": reference, "record_count": len(rows)}


def persist_result_sections(
    envelope, save_section, *, max_result_bytes=DEFAULT_MAX_RESULT_SIZE_MB * 1024 * 1024,
):
    """Share section persistence without inventing a workflow identity for chat."""
    if type(max_result_bytes) is not int or max_result_bytes <= 0:
        raise ValueError("The result size limit is invalid.")
    if _encoded_result_size(envelope) > max_result_bytes:
        raise ValueError("The complete analysis result exceeds its configured size limit.")
    manifest = {key: _json_copy(value) for key, value in envelope.items()
                if key not in {"outputs", "presentation", "diagnostics"}}
    sections = dict(envelope["outputs"])
    sections["presentation"] = {"kind": "presentation", "value": envelope["presentation"]}
    sections["diagnostics"] = {"kind": "diagnostics", "value": envelope["diagnostics"]}
    manifest["outputs"] = {}
    if envelope.get("contract_version") == "workflow-result-v2" and len(envelope.get("consumed_inputs") or []) > 100:
        index = _save_record_pages(envelope, "lineage", envelope["consumed_inputs"], save_section, max_result_bytes)
        if index:
            manifest.pop("consumed_inputs", None)
            manifest["consumed_inputs_index"] = index
    for name, output in sections.items():
        if output["kind"] in {"records", "evidence", "document_results"} and (
            envelope.get("analysis_access") or envelope.get("contract_version") == "workflow-result-v2"
        ) and isinstance(output["value"], list):
            paged = _save_record_pages(envelope, name, output["value"], save_section, max_result_bytes, output["kind"])
            if paged is not None:
                manifest["outputs"][name] = paged
                continue
        section = {
            "contract_version": envelope["contract_version"],
            "producer": envelope["identity"],
            "output_name": name,
            "kind": output["kind"],
            "value": output["value"],
        }
        reference = save_section(section)
        manifest["outputs"][name] = {"kind": output["kind"], "result_ref": reference}
    reference = save_section(manifest)
    return manifest, reference


def read_result_records(manifest, name, load_section, *, offset=0, limit=None):
    """Read a complete-record range without loading unrelated record pages."""
    output = (manifest.get("outputs") or {}).get(name)
    if not isinstance(output, Mapping) or output.get("kind") not in {"records", "evidence", "document_results"}:
        raise ValueError("The requested output is not a record collection.")
    if output.get("storage_kind") == "record_tree":
        from functions_workflow_collections import CollectionSizeError, read_record_tree

        try:
            return read_record_tree(manifest, name, load_section, offset=offset, limit=limit)
        except CollectionSizeError as exc:
            raise WorkflowResultNotReadyError(
                "The complete saved input requires bounded processing. Its original data is retained; "
                "use a supported saved-record reporting task or a safely partitioned input.",
            ) from exc
    if type(offset) is not int or offset < 0 or (limit is not None and (type(limit) is not int or limit < 1)):
        raise ValueError("The record range is invalid.")
    reference = output.get("result_ref") or {}
    if reference.get("size_bytes", 0) > ANALYSIS_MATERIALIZATION_BYTES:
        raise WorkflowResultNotReadyError("This result requires a bounded record reader rather than whole-result materialization. The original data is retained.")

    def load_checked(ref, output_name, kind):
        section = load_section(ref)
        if (
            not isinstance(section, Mapping)
            or section.get("contract_version") != manifest.get("contract_version")
            or section.get("producer") != manifest.get("identity")
            or section.get("output_name") != output_name or section.get("kind") != kind
        ):
            raise ValueError("The saved record page does not match its result.")
        return section.get("value")

    if output.get("storage_kind") != "record_pages":
        rows = load_checked(reference, name, output["kind"])
        if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
            raise ValueError("The saved record collection is invalid.")
        if offset > len(rows):
            raise ValueError("The record offset exceeds the result.")
        return rows[offset:offset + limit] if limit is not None else rows[offset:], len(rows)

    index = load_checked(reference, name, "record_pages")
    if (
        not isinstance(index, Mapping) or type(index.get("record_count")) is not int or index["record_count"] < 0
        or type(output.get("record_count")) is not int or output["record_count"] != index["record_count"]
    ):
        raise ValueError("The saved record index is invalid.")
    pages = index.get("pages")
    if not isinstance(pages, list):
        raise ValueError("The saved record index has no pages.")
    expected_offset = 0
    total_bytes = 0
    for page_index, page in enumerate(pages):
        if (
            not isinstance(page, Mapping) or page.get("output_name") != f"{name}:page:{page_index}"
            or type(page.get("offset")) is not int or page["offset"] != expected_offset
            or type(page.get("count")) is not int or page["count"] < 1
            or not isinstance(page.get("result_ref"), Mapping)
            or type(page["result_ref"].get("size_bytes")) is not int
            or page["result_ref"]["size_bytes"] <= 0
        ):
            raise ValueError("The saved record index contains a gap or invalid page.")
        expected_offset += page["count"]
        total_bytes += page["result_ref"]["size_bytes"]
    if expected_offset != index["record_count"] or offset > expected_offset:
        raise ValueError("The saved record index count does not match.")
    if limit is None and total_bytes > ANALYSIS_MATERIALIZATION_BYTES:
        raise WorkflowResultNotReadyError("The complete analysis requires explicit record batches; it was not truncated.")
    end = min(expected_offset, offset + limit) if limit is not None else expected_offset
    records = []
    for page in pages:
        start = page["offset"]
        page_end = start + page["count"]
        if page_end <= offset or start >= end:
            continue
        if page["result_ref"]["size_bytes"] > ANALYSIS_MATERIALIZATION_BYTES:
            raise WorkflowResultNotReadyError("A saved record is too large to materialize safely. The original data is retained.")
        rows = load_checked(page["result_ref"], page["output_name"], output["kind"])
        if not isinstance(rows, list) or len(rows) != page["count"] or any(not isinstance(row, Mapping) for row in rows):
            raise ValueError("The saved record page count or shape is invalid.")
        records.extend(rows[max(0, offset - start):min(len(rows), end - start)])
    if len(records) != end - offset:
        raise ValueError("The requested records could not be reconstructed completely.")
    return records, expected_offset


def iter_result_records(manifest, name, load_section):
    """Walk a complete collection using bounded, independently verified pages."""
    offset = 0
    while True:
        rows, total = read_result_records(
            manifest, name, load_section, offset=offset, limit=ANALYSIS_RECORD_PAGE_SIZE,
        )
        yield from rows
        offset += len(rows)
        if offset >= total:
            return
        if not rows:
            raise ValueError("The saved record collection has an unreadable gap.")
