# functions_workflow_validation.py
"""Deterministic task-output validation, independent of model prose."""

import json
from collections.abc import Mapping

from jsonschema import Draft202012Validator

from functions_call_outcomes import (
    CALL_FAILED, CALL_NOT_FOUND, CALL_RETURNED, answer_input, call_request_record, called_operation, cited_action_key,
    is_refused_result, made_good, refused_operation_name, request_coverage, result_object, returned_count,
)
from functions_workflow_definitions import normalize_workflow_output_contract, workflow_output_kind_matches


def workflow_output_contract_instruction(contract):
    """Describe trusted authored output requirements without asking for fabricated coverage."""
    if not contract:
        return ""
    normalized = normalize_workflow_output_contract(contract)
    descriptions = {
        "any": "Use the output format requested by the task.",
        "text": "Return the task's final answer as readable text.",
        "records": "Return the finalized records as one JSON array of objects.",
        "json": "Return the finalized output as one JSON object or array.",
        "document_results": "Retain a distinct finalized result for each source document.",
    }
    instructions = [
        "[Workflow output requirements]",
        descriptions[normalized["kind"]],
        "Do not include competing intermediate versions in the final output.",
        "Never invent records or evidence to satisfy the expected count, schema, or coverage, including when a tool or source call fails.",
        "The application validates the result; do not claim validation succeeded in place of producing the data.",
    ]
    if "expected_count" in normalized:
        instructions.append(f"Expected collection size: {normalized['expected_count']}.")
    if "identity_field" in normalized:
        instructions.append(f"Each record requires a unique nonempty identity in: {normalized['identity_field']}.")
    if "schema" in normalized:
        schema = normalized["schema"]
        if isinstance(schema, Mapping) and schema.get("type") == "object" and schema.get("additionalProperties") is not False:
            instructions.append(
                "Include all fields and details requested by the task instructions or returned by tools alongside the required schema properties."
            )
        instructions.extend(["Schema for the complete final value:", json.dumps(schema, ensure_ascii=True)])
    if "prepared_for" in normalized:
        prepared = normalized["prepared_for"]
        schema = prepared_content_schema_for(prepared)
        instructions.append(
            f"The value is the prepared content of a {prepared['output_format']} file with profile "
            f"{prepared['profile']}; the application makes the file from it and checks it as the file's renderer does."
        )
        if workflow_prepared_content_places_images(prepared):
            instructions.append("No images are supplied to this task, so the value places no image.")
        if schema:
            instructions.extend(["Schema for the complete final value:", json.dumps(schema, ensure_ascii=True)])
    return "\n".join(instructions)


def prepared_content_schema_for(prepared_for):
    """The registry schema of the file a task's content is written for (from 1.0.212)."""
    # The export registry loads only for a task whose output is written for a file.
    from functions_generated_export_registry import prepared_content_schema

    return prepared_content_schema(prepared_for["output_format"], prepared_for["profile"])


def workflow_prepared_content_places_images(prepared_for):
    """Whether the file's prepared content can place images: its registry format is rich media."""
    from functions_generated_export_registry import GENERATED_FILE_EXPORT_REGISTRY

    entry = next(item for item in GENERATED_FILE_EXPORT_REGISTRY if prepared_for["output_format"] in item.aliases)
    return entry.rich_media


def workflow_check_contract(contract):
    """A task's output contract as its answer check and corrections read it (from 1.0.212).

    Content written for a file is given its registry schema, so the correction is held to the
    same shape as the first answer, and the claim check reads only the fields that schema marks
    as content (``x-content``), not a slide's measurements.
    """
    if not contract:
        return {}
    normalized = normalize_workflow_output_contract(contract)
    if "prepared_for" not in normalized:
        return dict(contract)
    schema = prepared_content_schema_for(normalized["prepared_for"])
    return {**normalized, **({"schema": schema} if schema else {})}


def _citation_outcome(citation):
    """What a cited call came to: its record's ``outcome``, or ``success`` before 1.0.330, else None."""
    outcome = citation.get("outcome")
    if isinstance(outcome, str) and outcome in (CALL_RETURNED, CALL_NOT_FOUND, CALL_FAILED):
        return outcome
    success = citation.get("success")
    if not isinstance(success, bool):
        return None
    return CALL_RETURNED if success else CALL_FAILED


def workflow_answer_inputs(result):
    """What a task's answer was to read and what each came to (from 1.0.414).

    ``result`` is the task's execution result. A task a chat run did, and one that read links,
    states its inputs (``answer_inputs``). An agent task's are the calls it made itself.
    """
    result = result if isinstance(result, Mapping) else {}
    inputs = [dict(item) for item in result.get("answer_inputs") or () if isinstance(item, Mapping)]
    if result.get("orchestration_run_id"):
        return inputs  # Its cited calls are its chat run's, which that run's inputs state.
    calls = []
    for citation in result.get("agent_citations") or ():
        outcome = _citation_outcome(citation) if isinstance(citation, Mapping) else None
        if outcome is None:
            continue
        value = result_object(citation.get("function_result"))
        arguments = citation.get("function_arguments")
        calls.append({
            "label": str(citation.get("plugin_name") or citation.get("tool_name") or "Tool call"),
            "action": cited_action_key(citation), "plugin": str(citation.get("plugin_name") or ""),
            "function": str(citation.get("function_name") or ""), "outcome": outcome,
            "arguments": dict(arguments) if isinstance(arguments, Mapping) else {},
            **({"count": returned_count(citation.get("_verification_evidence", citation.get("function_result")))}
               if outcome == CALL_RETURNED else {
                   "error_type": value.get("error_type"), "status_code": value.get("status_code"),
                   "refused": is_refused_result(value),
                   "name_refused": refused_operation_name(citation.get("function_name"), value),
                   # Known to have only read when the service answered "not there", or by its method.
                   "reads_only": outcome == CALL_NOT_FOUND or value.get("method") in ("GET", "HEAD"),
               }),
        })
    for position in range(len(calls)):
        if made_good(calls, position):
            calls[position]["corrected"] = True
    coverage = request_coverage([call_request_record(call, label=call["label"]) for call in calls])
    return [*inputs, *([answer_input("tools", coverage)] if coverage else [])]


def failed_workflow_tool_citation_count(citations):
    """Count the failed tool calls no later call made good.

    Each citation's ``outcome`` is its invocation record's, set by the one rule of every route
    (``functions_call_outcomes.call_outcome``); one saved without it is read by ``success``. A failed call is made good by a later call that
    succeeded by the rule the orchestration action step reads (``made_good``, from 1.0.329): the
    same function with the same arguments, or the same operation when the failed call was
    refused for what it asked. Before, only the same arguments made it good, so an agent that
    corrected a refused query would have left its task failed. Calls of one action with the same
    function and arguments count once.
    """
    if not isinstance(citations, list):
        return 0
    records = []
    anonymous_failures = 0
    for item in citations:
        if not isinstance(item, Mapping):
            continue
        outcome = _citation_outcome(item)
        if outcome is None:
            continue
        failed_call = outcome == CALL_FAILED
        plugin_name = str(item.get("plugin_name") or "").strip()
        function_name = str(item.get("function_name") or "").strip()
        tool_name = str(item.get("tool_name") or "").strip()
        arguments_key = ""
        if "function_arguments" in item and item.get("function_arguments") is not None:
            try:
                arguments_key = json.dumps(
                    item.get("function_arguments"), sort_keys=True, separators=(",", ":"), default=str,
                )
            except (TypeError, ValueError):
                arguments_key = str(item.get("function_arguments"))
        elif isinstance(item.get("arguments_sha256"), str):
            arguments_key = item["arguments_sha256"]
        if not (plugin_name or function_name or tool_name or arguments_key):
            anonymous_failures += failed_call
            continue
        result = item.get("function_result")
        called = called_operation(function_name, result_object(item.get("function_arguments")))
        # ``tool_name`` is the label a person reads. It can name the file, title or person of the
        # call, so a refused call and its correction may differ in it: it stands for the function
        # only in a citation that has none. What tells two calls apart is the action each went to.
        records.append({
            "action": cited_action_key(item), "plugin": plugin_name, "function": function_name or tool_name,
            "arguments": arguments_key, "called": called,
            "outcome": outcome,
            "refused": failed_call and is_refused_result(result),
            "name_refused": failed_call and refused_operation_name(function_name, result),
            "error_type": result_object(result).get("error_type") if failed_call else None,
        })
    failed = {
        (record["action"], record["plugin"], record["function"], record["arguments"]) for position, record in enumerate(records)
        if record["outcome"] == CALL_FAILED and not made_good(records, position)
    }
    return len(failed) + anonymous_failures


def workflow_coverage_status(coverage):
    """Recognize explicit completion/count evidence; absent evidence is unknown."""
    if not isinstance(coverage, Mapping) or not coverage:
        return "unknown"
    progress = coverage.get("progress_meta") or {}
    if not isinstance(progress, Mapping):
        return "incomplete"
    state = progress.get("status") or coverage.get("status")
    if state is not None and not isinstance(state, str):
        return "incomplete"
    if state in {"pending", "queued", "running", "processing", "retrying"}:
        return "pending"
    if state in {"failed", "partial", "incomplete", "canceled", "cancelled"}:
        return "incomplete"
    if coverage.get("partial_coverage") is True:
        return "incomplete"
    for field in (
        "failed_windows", "failed_chunks", "failed_documents", "failed_count",
        "missing_count", "missing_document_count", "unprocessed_count", "failed_work_units", "pending_work_units",
    ):
        value = coverage.get(field)
        if value is not None and not (
            type(value) is int and value == 0 or isinstance(value, list) and not value
        ):
            return "incomplete"
    observed_counts = False
    for total_key, processed_key in (
        ("total_windows", "processed_windows"),
        ("total_chunks", "processed_chunks"),
        ("expected_count", "processed_count"),
        ("assigned_sources", "completed_sources"),
        ("assigned_work_units", "completed_work_units"),
    ):
        total, processed = coverage.get(total_key), coverage.get(processed_key)
        if total_key not in coverage and processed_key not in coverage:
            continue
        if type(total) is not int or type(processed) is not int or total < 0 or processed != total:
            return "incomplete"
        observed_counts = True
    if observed_counts or state in {"completed", "complete", "valid"}:
        return "complete"
    return "unknown"


def validate_workflow_task_output(envelope, contract=None):
    """Return counts/reason codes only; retain a producer's stricter validation."""
    normalized = normalize_workflow_output_contract(contract) if contract is not None else None
    output_name = envelope.get("authoritative_output")
    output = (envelope.get("outputs") or {}).get(output_name)
    reasons = []
    incomplete = []
    counts = {}
    prepared = None
    producer_state = (envelope.get("execution") or {}).get("status")
    producer_validation = envelope.get("validation") or {}
    producer_status = producer_validation.get("status")
    if producer_state in {"pending", "queued", "running"}:
        incomplete.append("producer_pending")
    elif producer_state != "succeeded":
        incomplete.append("producer_incomplete")
    if producer_status == "invalid":
        reasons.append("producer_validation_failed")
    elif producer_status in {"partial", "incomplete", "accepted_partial"}:
        incomplete.append("producer_coverage_incomplete")
    elif producer_validation.get("valid") is False:
        reasons.append("producer_validation_failed")
    coverage = envelope.get("coverage")
    if envelope.get("analysis_origin") is True and isinstance(producer_validation.get("coverage"), Mapping):
        # Finalized Analyze coverage is authoritative; its presentation progress
        # can still be at ready_to_save while these validation counts are final.
        coverage = producer_validation["coverage"]
    coverage_state = workflow_coverage_status(coverage)
    if coverage_state == "incomplete":
        incomplete.append("producer_coverage_incomplete")
    elif coverage_state == "pending":
        incomplete.append("producer_pending")
    agent_citations = ((envelope.get("provenance") or {}).get("citations") or {}).get("agent_citations") or []
    # The saved references hold no call's result, so they cannot say that a refused call was
    # corrected. A succeeded producer was already judged on the whole records, when its result was
    # built (``functions_workflow_results._execution_state``), and had no failed call left.
    failed_tool_calls = 0 if producer_state == "succeeded" else failed_workflow_tool_citation_count(agent_citations)
    if failed_tool_calls:
        reasons.append("tool_invocation_failed")
        counts["failed_tool_calls"] = failed_tool_calls
    if not isinstance(output, Mapping) or "value" not in output:
        reasons.append("missing_authoritative_output")
        value = None
    else:
        value = output["value"]
    kind = (output or {}).get("kind")
    if kind == "records" and (
        not isinstance(value, list) or not all(isinstance(row, Mapping) for row in value)
    ):
        reasons.append("output_not_records")
    elif kind == "text" and not isinstance(value, str):
        reasons.append("output_not_text")
    if normalized is not None:
        required_kind = normalized["kind"]
        if not workflow_output_kind_matches(kind, required_kind):
            reasons.append("output_kind_mismatch")
        if "schema" in normalized:
            validator = Draft202012Validator(normalized["schema"])
            # Avoid unbounded user-visible error messages and never return values
            # from the model output in a validation diagnostic.
            error_count = 0
            for _error in validator.iter_errors(value):
                error_count += 1
                if error_count == 100:
                    break
            if error_count:
                reasons.append("output_schema_mismatch")
                counts["schema_errors"] = error_count
        if isinstance(value, list):
            counts["actual_count"] = len(value)
        if "expected_count" in normalized:
            expected = normalized["expected_count"]
            counts["expected_count"] = expected
            if not isinstance(value, list):
                reasons.append("output_not_collection")
            elif len(value) < expected:
                incomplete.append("missing_output_items")
            elif len(value) > expected:
                reasons.append("unexpected_output_items")
        if "identity_field" in normalized and isinstance(value, list):
            field = normalized["identity_field"]
            identities = set()
            missing = duplicates = 0
            for row in value:
                identity = row.get(field) if isinstance(row, Mapping) else None
                if type(identity) not in {str, int} or isinstance(identity, str) and not identity.strip():
                    missing += 1
                    continue
                canonical = json.dumps(identity, ensure_ascii=True)
                if canonical in identities:
                    duplicates += 1
                identities.add(canonical)
            counts.update(missing_identity_count=missing, duplicate_identity_count=duplicates)
            if missing:
                reasons.append("missing_output_identity")
            if duplicates:
                reasons.append("duplicate_output_identity")
        if normalized["require_complete_coverage"]:
            if coverage_state != "complete":
                incomplete.append(f"coverage_{coverage_state}")
        if "prepared_for" in normalized and value is not None:
            prepared = prepared_content_deficiency(normalized["prepared_for"], value)
            if prepared is not None:
                reasons.append(prepared["code"])
                counts["prepared_content_issue_count"] = len(prepared["issues"])
    if reasons:
        status = "invalid"
    elif incomplete:
        # A policy can accept partial data but never an unfinished producer.
        can_accept = (
            normalized is not None and normalized["allow_partial"]
            and producer_state in {"succeeded", "incomplete"}
            and "producer_pending" not in incomplete
        )
        status = "accepted_partial" if can_accept else "incomplete"
    elif normalized is None or not any((
        normalized["kind"] != "any",
        bool(normalized.get("schema")),
        "expected_count" in normalized,
        "identity_field" in normalized,
        "prepared_for" in normalized,
        normalized["require_complete_coverage"],
    )):
        status = "not_requested"
    else:
        status = "valid"
    report = {
        "version": 1,
        "status": status,
        "eligible": status in {"valid", "not_requested", "accepted_partial"},
        "reason_codes": list(dict.fromkeys(reasons + incomplete)),
        "counts": counts,
    }
    if prepared is not None:
        report["prepared_content"] = prepared
    return report


# What a value written for a file broke, by the owners' own error codes (from 1.0.212). Each is
# closed; the differences name paths, rules and measurements, never the content.
PREPARED_CONTENT_SCHEMA_MISMATCH = "output_profile_schema_mismatch"
PREPARED_CONTENT_COUNT_MISMATCH = "output_profile_count_mismatch"
PREPARED_CONTENT_LAYOUT_INVALID = "output_profile_layout_invalid"
PREPARED_CONTENT_LIMIT_EXCEEDED = "output_profile_limit_exceeded"
_PREPARED_CONTENT_CODES = {
    "invalid_data": PREPARED_CONTENT_SCHEMA_MISMATCH,
    "unsupported_content": PREPARED_CONTENT_SCHEMA_MISMATCH,
    "count_mismatch": PREPARED_CONTENT_COUNT_MISMATCH,
    "layout_overflow": PREPARED_CONTENT_LAYOUT_INVALID,
    "limit_exceeded": PREPARED_CONTENT_LIMIT_EXCEEDED,
    "size_limit": PREPARED_CONTENT_LIMIT_EXCEEDED,
    "value_limit": PREPARED_CONTENT_LIMIT_EXCEEDED,
    "record_limit": PREPARED_CONTENT_LIMIT_EXCEEDED,
}


def prepared_content_deficiency(prepared_for, value):
    """What a task's JSON output written for a file broke, or ``None`` when the file can be made from it.

    The output is held to its file by ``check_prepared_content``, the check a chat compose step's
    output is held to. A workflow task is supplied no images, so an image the value places is a
    difference too. Returns ``{"code", "issues"}``: a closed code and at most eight differences.
    An error that is not about the value (a renderer or storage failure) is raised.
    """
    # The export framework loads only for a task whose output is written for a file.
    from functions_generated_export_contracts import GeneratedFileExportError
    from functions_generated_file_exports import check_prepared_content
    from functions_office_file_renderers import OfficeRenderError

    try:
        check_prepared_content(
            prepared_for["output_format"], prepared_for["profile"], value, available_images=(),
        )
    except (GeneratedFileExportError, OfficeRenderError) as exc:
        code = _PREPARED_CONTENT_CODES.get(getattr(exc, "code", None))
        if code is None:
            raise
        issues = getattr(exc, "issues", None) or ([exc.detail] if getattr(exc, "detail", None) else [])
        return {"code": code, "issues": [dict(issue) for issue in issues[:8] if isinstance(issue, Mapping)]}
    return None


def workflow_run_outcome(task_results):
    """Completion is derived from all executed tasks, not the last message."""
    states = []
    for task in task_results:
        report = (task.get("result") or {}).get("workflow_validation") or task.get("workflow_validation") or {}
        states.append(report.get("status", "not_requested"))
        if task.get("status") == "failed":
            return {"status": "failed", "success": False}
    if "invalid" in states:
        return {"status": "invalid", "success": False}
    if "incomplete" in states:
        return {"status": "incomplete", "success": False}
    if "accepted_partial" in states:
        return {"status": "completed_partial", "success": True}
    return {"status": "completed", "success": True}
