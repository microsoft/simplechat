# functions_orchestration_analysis_results.py
"""Lossless internal Analyze/Compare projections, separate from user artifacts.

Readers and lifecycle tokens are supplied by the owning orchestration attempt.
No source is reconstructed from a preview, report paragraph, or document name.
"""

from copy import deepcopy

from functions_analysis_access import analysis_source_snapshot
from functions_appinsights import log_event, workflow_log_context
from functions_document_analysis_results import (
    ANALYSIS_RESPONSE_SHAPE_CODES, SOURCE_OBSERVATIONS, analysis_result_semantics,
)
from functions_document_citations import build_document_citation
from functions_orchestration_result_contracts import (
    NARRATIVE_READY_CHECK,
    Completeness,
    Coverage,
    RecordColumn,
    ResultContractError,
)
from functions_orchestration_results import NamedOutput, SavedAnalysisRecordSource


FINDING_COLUMNS = (
    RecordColumn("record", "object"),
    RecordColumn("evidence", "array"),
)


# Each stated gap is a limitation of the result, so a step that reads any of its outputs is
# given what the sources did not settle, not only that something was not settled.
STATED_GAP_LIMITATION_LIMIT = 8
LIMITATION_BYTES = 1024


def _stated_gap_limitations(validation):
    lines = []
    for gap in validation.get("stated_gaps") or []:
        if type(gap) is not dict or type(gap.get("statement")) is not str or not gap["statement"].strip():
            continue
        where = ", ".join(
            value.strip() for value in (gap.get("file_name"), gap.get("finding_key"))
            if type(value) is str and value.strip()
        )
        line = f'Not settled by the sources{f" ({where})" if where else ""}: {" ".join(gap["statement"].split())}'
        lines.append(line.encode("utf-8")[:LIMITATION_BYTES].decode("utf-8", errors="ignore").strip())
    lines = list(dict.fromkeys(lines))
    if len(lines) > STATED_GAP_LIMITATION_LIMIT:
        more = len(lines) - STATED_GAP_LIMITATION_LIMIT
        lines = lines[:STATED_GAP_LIMITATION_LIMIT] + [
            f"{more} more stated gaps are listed in the analysis report.",
        ]
    return lines


def _count(value):
    if type(value) is not int or value < 0:
        raise ResultContractError("result_analysis_coverage_invalid")
    return value


def _native_completeness(reader):
    manifest = reader.manifest
    validation = manifest.get("validation") or {}
    native_coverage = validation.get("coverage") or {}
    assigned = _count(native_coverage.get("assigned_work_units"))
    completed = _count(native_coverage.get("completed_work_units"))
    failed = _count(native_coverage.get("failed_work_units"))
    pending = _count(native_coverage.get("pending_work_units"))
    if completed + failed + pending != assigned:
        raise ResultContractError("result_analysis_coverage_invalid")
    coverage = Coverage(assigned, completed, "work_units")
    state = (manifest.get("execution") or {}).get("status")
    if validation.get("status") == "valid" and state == "succeeded":
        if (
            native_coverage.get("status") != "complete"
            or _count(native_coverage.get("assigned_sources")) == 0
            or native_coverage["assigned_sources"] != _count(native_coverage.get("completed_sources"))
        ):
            raise ResultContractError("result_analysis_coverage_invalid")
        status = "complete"
    elif validation.get("status") == "partial" and state in {"succeeded", "incomplete", "pending"}:
        status = "partial"
    else:
        raise ResultContractError("result_native_analysis_incomplete")
    checks = ["saved_native_record_identity", "complete_saved_record_iteration"]
    try:
        semantics = analysis_result_semantics(validation)
    except ValueError as exc:
        raise ResultContractError("result_analysis_semantics_invalid") from exc
    if semantics is not None:
        checks.append(f'analysis_semantics:{semantics["mode"]}')
    for check in validation.get("checks") or []:
        if type(check) is not dict or type(check.get("name")) is not str or type(check.get("status")) is not str:
            raise ResultContractError("result_analysis_validation_invalid")
        checks.append(f'{check["name"]}:{check["status"]}')
    checks.append('analysis_response_schema:' + (
        'repairable' if any(
            issue.get('code') in ANALYSIS_RESPONSE_SHAPE_CODES for issue in validation.get('issues') or []
            if isinstance(issue, dict)
        ) else 'passed'
    ))
    limitations = [*(validation.get("limitations") or []), *_stated_gap_limitations(validation)]
    if status == "partial":
        limitations.append("Only accepted native findings are retained; unresolved or unfinished work is not complete.")
    return status, coverage, tuple(checks), tuple(limitations)


def _log_stated_gaps(producer, manifest, count):
    """A complete analysis that states what the sources did not settle: how many, and where."""
    validation = manifest.get("validation") or {}
    gaps = [gap for gap in validation.get("stated_gaps") or [] if isinstance(gap, dict)]
    if not gaps:
        return
    log_event("[ORCHESTRATION_ANALYSIS] A complete document analysis stated gaps.", extra={
        **workflow_log_context(
            run_id=producer.run_id, conversation_id=producer.conversation_id, step_id=producer.step_id,
        ),
        "stage": "analysis_result", "capability_id": producer.capability_id,
        "stated_gap_count": len(gaps),
        **{
            f"stated_gap_{scope}_count": sum(gap.get("scope") == scope for gap in gaps)
            for scope in ("source", "finding", "record")
        },
        "record_count": count,
        **{
            name: validation.get(name) for name in ("finalized_record_count", "unresolved_candidate_count")
            if type(validation.get(name)) is int
        },
    })


def _log_partial_analysis(producer, manifest, count, public_records):
    """Why a finished analysis is partial, as the validator's own codes and counts.

    A partial analysis has no ``records`` output and its consumers refuse it unless a recovery
    accepts it, so this is the first cause of several different failures downstream.
    """
    validation = manifest.get("validation") or {}
    coverage = validation.get("coverage") or {}
    issues = [issue for issue in validation.get("issues") or [] if isinstance(issue, dict)]
    codes = sorted({issue["code"] for issue in issues if isinstance(issue.get("code"), str)})
    not_passed = sorted({
        check["name"] for check in validation.get("checks") or []
        if isinstance(check, dict) and isinstance(check.get("name"), str) and check.get("status") != "passed"
    })
    log_event("[ORCHESTRATION_ANALYSIS] A document analysis finished partial.", extra={
        **workflow_log_context(
            run_id=producer.run_id, conversation_id=producer.conversation_id, step_id=producer.step_id,
        ),
        "stage": "analysis_result", "capability_id": producer.capability_id,
        "validation_status": validation.get("status"),
        "execution_status": (manifest.get("execution") or {}).get("status"),
        "presentation_status": validation.get("presentation_status"),
        "coverage_status": coverage.get("status"),
        "validation_issue_codes": ",".join(codes[:32]),
        "validation_checks_not_passed": ",".join(not_passed[:32]),
        "validation_issue_count": len(issues),
        # Issues the analysis model stated itself (a slice or a finding it could not conclude),
        # as against findings the validator could not accept (evidence, identity, conflicts).
        "model_stated_issue_count": sum(
            issue.get("code") in ("unresolved_finding", "window_requirement_unresolved") for issue in issues
        ),
        **{
            name: validation.get(name) for name in ("finalized_record_count", "unresolved_candidate_count")
            if type(validation.get(name)) is int
        },
        "limitation_count": len(validation.get("limitations") or []),
        "record_count": count,
        "public_records_available": public_records,
        **{
            name: coverage.get(name) for name in (
                "assigned_work_units", "completed_work_units", "failed_work_units", "pending_work_units",
                "assigned_sources", "completed_sources",
            ) if type(coverage.get(name)) is int
        },
    })


def _completeness(status, count, coverage, checks, limitations, *, expected=None):
    return Completeness(
        status, count if expected is None else expected, count, coverage,
        {"complete": "valid", "partial": "partial", "failed": "invalid"}[status],
        checks, limitations,
    )


def _public_columns(reader):
    """Declare a JSON-valued projection only after checking every complete record."""
    names = None
    homogeneous = True
    count = 0
    reader.recheck()
    for unit in reader.iter_units():
        record = unit.get("record")
        values = record.get("values") if type(record) is dict else None
        if type(values) is not dict:
            raise ResultContractError("result_native_analysis_invalid")
        if names is None:
            names = tuple(values)
        elif set(values) != set(names):
            homogeneous = False
        count += 1
    if count != _count(reader.manifest.get("record_count")):
        raise ResultContractError("result_count_invalid")
    reader.recheck()
    if not homogeneous or not names:
        return ()
    return tuple(RecordColumn(name, "json", nullable=True) for name in names)


def _finding_units(reader):
    reader.recheck()
    yield from reader.iter_units()
    reader.recheck()


def _saved_analysis_citations(reader):
    citations = {}
    reader.recheck()
    for unit in reader.iter_units():
        for evidence in unit['evidence']:
            citation = build_document_citation(evidence.get('source'), evidence.get('location'))
            if citation is not None:
                citations.setdefault((citation['document_id'], citation['citation_id']), citation)
    reader.recheck()
    return list(citations.values())


def persist_saved_analysis_result(
    *, service, producer, reader, guard_token, input_fingerprint=None, upstream=(), selection_limitations=(),
    declared_outputs=(),
):
    """Retain native units, optional exact public rows, and actual report text.

    ``findings`` always has the ordered record/evidence schema, so heterogeneous
    native finding values need no invented fields or null-padding. ``records``
    is an additional public-values projection only for a complete homogeneous
    result accepted by SavedAnalysisRecordSource. Partial native results never
    pass through that stricter complete-only compatibility adapter.
    """
    manifest = reader.manifest
    expected_identity = {
        "kind": "orchestration", "user_id": producer.user_id,
        "conversation_id": producer.conversation_id, "run_id": producer.run_id,
        "step_id": producer.step_id,
    }
    authoritative = (manifest.get("outputs") or {}).get(manifest.get("authoritative_output")) or {}
    if (
        manifest.get("contract_version") != "analyze-final-v1"
        or manifest.get("identity") != expected_identity
        or authoritative.get("kind") != "records"
        or producer.capability_id != "document_analyze"
    ):
        raise ResultContractError("result_native_analysis_invalid")
    sources = analysis_source_snapshot((manifest.get("analysis_access") or {}).get("sources"))
    status, coverage, checks, limitations = _native_completeness(reader)
    limitations = tuple(dict.fromkeys((*limitations, *selection_limitations)))
    count = _count(manifest.get("record_count"))
    semantics = analysis_result_semantics(manifest.get("validation") or {})
    columns = () if semantics and semantics["mode"] == SOURCE_OBSERVATIONS else _public_columns(reader)
    projection = SavedAnalysisRecordSource(reader, columns=columns) if status == "complete" and columns else None
    findings = projection.iter_units() if projection is not None else _finding_units(reader)
    if status != "complete":
        _log_partial_analysis(producer, manifest, count, projection is not None)
    else:
        _log_stated_gaps(producer, manifest, count)
    outputs = [
        NamedOutput("findings", "records-v1", findings,
                    _completeness(status, count, coverage, checks, limitations), FINDING_COLUMNS),
    ]
    if projection is not None:
        outputs.append(NamedOutput(
            "records", "records-v1", projection.iter_records(),
            _completeness(status, count, coverage, checks, limitations), columns,
        ))
    elif "records" in (declared_outputs or ()):
        # The plan declared records and this analysis has no public-values projection: it is
        # partial, or it holds source observations. Its findings are its records (from
        # 0.261.523), with the completeness they really have, so a step that reads them
        # decides with that in hand. Before, the step failed for not producing an output
        # its plan named, and everything after it was skipped.
        outputs.append(NamedOutput(
            "records", "records-v1", _finding_units(reader),
            _completeness(status, count, coverage, checks, limitations), FINDING_COLUMNS,
        ))
    report_available = (manifest.get("validation") or {}).get("presentation_status") == "ready"
    if report_available:
        report = reader.read_report_text()
        if not report.strip():
            raise ResultContractError("result_analysis_report_missing")
        if status == "partial":
            report += (
                "\n\nOnly accepted findings are included. Other requested conclusions could not "
                "be established from the available results."
            )
        outputs.append(NamedOutput(
            "report", "markdown-v1", report,
            _completeness(status, 1, coverage, (*checks, NARRATIVE_READY_CHECK), limitations),
        ))
    outputs.append(NamedOutput(
        "coverage", "structured-v1", {
            "coverage": deepcopy(manifest.get("coverage") or {}),
            "validation": deepcopy(manifest.get("validation") or {}),
            "sources": sources,
            "citations": _saved_analysis_citations(reader),
            "report_available": report_available,
            "public_records_available": projection is not None,
            **({"source_selection_limitations": list(selection_limitations)} if selection_limitations else {}),
        },
        _completeness(status, 1, coverage, checks, limitations),
    ))
    return service.persist_task_result(
        producer=producer, role="reason", status=status, outputs=outputs,
        sources=sources, origin="grounded", guard_token=guard_token, input_fingerprint=input_fingerprint,
        upstream=upstream,
    )


def persist_comparison_result(*, service, producer, result, sources, guard_token, input_fingerprint=None):
    """Retain outcomes; only accepted results claim an input completion receipt."""
    if (
        type(result) is not dict or result.get("comparison_result_version") != "comparison-v1"
        or producer.capability_id != "document_compare"
    ):
        raise ResultContractError("result_comparison_invalid")
    status = result.get("execution_status")
    if status not in {"complete", "partial", "failed"}:
        raise ResultContractError("result_comparison_incomplete")
    value = result.get("comparison")
    if type(value) is not dict or type(value.get("items")) is not list or type(value.get("right_document_ids")) is not list:
        raise ResultContractError("result_comparison_invalid")
    expected = len(value["right_document_ids"])
    actual = len(value["items"])
    coverage = Coverage(expected, actual, "items")
    limitations = tuple(result.get("limitations") or ())
    checks = ("authorized_source_snapshots", "explicit_target_outcomes", "complete_pairwise_text")
    snapshots = analysis_source_snapshot(sources)
    outputs = [
        NamedOutput(
            "comparison", "comparison-v1", deepcopy(value),
            _completeness(status, actual, coverage, checks, limitations, expected=expected),
        ),
        NamedOutput(
            "coverage", "structured-v1", {
                "coverage": deepcopy(result.get("coverage") or {}),
                "failures": deepcopy(result.get("failures") or []),
                "limitations": list(limitations),
                "sources": snapshots,
                "citations": deepcopy(result.get("citations") or []),
                "left_document": deepcopy(result.get("left_document")),
                "right_documents": deepcopy(result.get("right_documents")),
                "report_available": result.get("report_status") == "ready",
            },
            _completeness(status, 1, coverage, checks, limitations),
        ),
    ]
    if result.get("report_status") == "ready":
        report = result.get("analysis_reply")
        if type(report) is not str or not report.strip() or not actual:
            raise ResultContractError("result_comparison_report_missing")
        if status == "partial":
            report += (
                "\n\nThese conclusions cover the available comparison results only. Conclusions "
                "for the remaining requested comparisons could not be established."
            )
        outputs.append(NamedOutput(
            "report", "markdown-v1", report,
            _completeness(status, 1, coverage, (*checks, NARRATIVE_READY_CHECK), limitations),
        ))
    receipt_options = {"input_fingerprint": input_fingerprint} if status in {"complete", "partial"} else {}
    return service.persist_task_result(
        producer=producer, role="reason", status=status, outputs=outputs,
        sources=snapshots, origin="grounded", guard_token=guard_token, **receipt_options,
    )
