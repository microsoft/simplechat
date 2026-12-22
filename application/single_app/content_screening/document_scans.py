# document_scans.py
"""Screened document intake: the scan pipeline, its job runner and the review decisions that act on it.

These functions call the screening service, the job queue and the review store, all of which sit
below this module. The routes, the background task loop and the document intake entry points
(functions_document_intake) import them from here. Document processing is reached through
function-local imports, so this module loads without the application configuration.
"""

import copy
import importlib
import json
import logging
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from azure.core.exceptions import AzureError

from content_screening import contracts as screening_contracts
from content_screening.contracts import (
    AVAILABLE_STATES,
    content_fingerprint,
    ContentUnit,
    document_is_available,
    DocumentHeldError,
    Finding,
    hash_payload,
    HELD_STATES,
    is_generated_screening_exempt,
    metadata_fingerprint,
    normalize_units,
    SCREENING_FIELD,
    ScreeningChecksRequiredError,
    ScreeningConfigurationError,
    ScreeningConflictError,
    ScreeningError,
    ScreeningNotRequiredError,
    ScreeningPolicyRequiredError,
    ScreeningValidationError,
    Subject,
    subject_from_document,
)
from content_screening.extraction import (
    capture_extraction,
    capture_table_source,
    CONTENT_METADATA_FIELDS,
    ExtractionCapture,
    publication_context,
    TABLE_EXTENSIONS,
)
from content_screening.job_fence import (
    _assert_authority,
    _assert_migration_open,
    _assert_policy_snapshot,
    _authorize_selection,
    _expired,
    _job,
    _replace,
    _source_fingerprint,
    assert_scan_job_active,
    PROCESSOR_CONTEXT,
    ScreeningJobStopped,
)
from content_screening.jobs import (
    _active_scan_lease,
    _actor,
    _assert_owned,
    _authorize_job,
    _cancel_started_items,
    _claim_item,
    _claim_job,
    _completed_scan,
    _counts,
    _defer_scan_lease,
    _enumerate,
    _error_code,
    _final_status,
    _finish_item,
    _Heartbeat,
    _heartbeat,
    _keep_held,
    _log,
    _mutate_job,
    _new_job,
    _publication_matches_document,
    _release_admission,
    _repo,
    _reset_items,
    _safe_count,
    _save_discovery_cursor,
    _ScanLeaseBusy,
    _selection,
    _verified_admin,
    COMPLETED_SCAN_STATES,
    COMPLETION_DISCOVERY_ID,
    ENUMERATION_PAGE_SIZE,
    MAX_ATTEMPTS,
    MAX_DISCOVERY_PAGES,
    MAX_ITEMS_PER_RUN,
    PUBLICATION_DISCOVERY_ID,
)
from content_screening.permissions import assert_subject_access
from content_screening.policies import compose_policy, policy_is_active
from content_screening.reviews import (
    _audit,
    _authorized_scan,
    _complete_result,
    _hold_failed_review,
    _mark_document,
    _read_result,
    _read_units,
    _replace_scan,
    _require_current,
    _retryable_publication,
    apply_edits,
    get_review,
    MAX_REASON_CHARACTERS,
    MUTABLE_STATES,
    review_summary,
)
from content_screening.service import (
    _claim_scan,
    _job_progress,
    _log as _service_log,
    _marker_for_scan,
    _now,
    _read_scan,
    _record_failure,
    _release_lease,
    _renew_scan,
    _repository,
    _save_scan,
    _set_document_state,
    _settings,
    _storage,
    _timestamp,
    _validate_release,
    _validate_result,
    begin_scan,
    document_requires_screening,
    get_effective_policy,
    prepare_document_deletion,
)
from functions_legal_hold import assert_document_deletable


def prepare_document_upload(document_id, user_id, temp_file_path, original_filename, group_id=None, public_workspace_id=None,
                            extraction_mode_override=None):
    if not screening_contracts.screening_active():
        return None
    settings = _settings()
    document = _document_for_upload(document_id, user_id, group_id, public_workspace_id)
    if not document_requires_screening(document, settings):
        return None
    if settings.get("enable_content_screening") is not True:
        raise DocumentHeldError("Enable content screening before replacing inspected content.")
    repository, storage = _repository(), _storage()
    subject = subject_from_document(document)
    marker = document.get(SCREENING_FIELD, {})
    scan_id = marker.get("scan_id") if marker.get("state") == "pending_scan" else None
    scan = begin_scan(subject, user_id, repository=repository, scan_id=scan_id)
    if not scan.get("source_ref"):
        source_ref = storage.write_source(subject, scan["id"], temp_file_path, original_filename)
        scan = _save_scan(
            repository, scan, source_ref=source_ref, original_file_name=original_filename, trigger="upload",
            extraction_mode_override=extraction_mode_override,
        )
    from content_screening.jobs import enqueue_document_scan

    enqueue_document_scan(subject, user_id, scan_id=scan["id"], repository=repository)
    return scan


def _document_for_upload(document_id, user_id, group_id=None, public_workspace_id=None):
    # Document creation/authentication belongs to the existing intake route.
    from functions_documents import get_document_metadata

    document = get_document_metadata(document_id, user_id, group_id, public_workspace_id)
    if not document:
        raise ScreeningValidationError("The document was not found.")
    return document


def process_screened_upload(document_id, user_id, temp_file_path, original_filename, processor, group_id=None, public_workspace_id=None, extraction_mode_override=None):
    repository, storage = _repository(), _storage()
    document = _document_for_upload(document_id, user_id, group_id, public_workspace_id)
    marker = document.get(SCREENING_FIELD) or {}
    scan = repository.get_scan(marker["scan_id"]) if marker.get("scan_id") else None
    if not scan or not scan.get("source_ref"):
        scan = prepare_document_upload(
            document_id, user_id, temp_file_path, original_filename, group_id, public_workspace_id,
        )
    if scan is None:
        raise ScreeningConfigurationError()
    try:
        subject = Subject.from_dict(scan["subject"])
        from content_screening.jobs import enqueue_document_scan

        if extraction_mode_override and scan.get("extraction_mode_override") != extraction_mode_override:
            scan = _save_scan(repository, scan, extraction_mode_override=extraction_mode_override)
        job = enqueue_document_scan(subject, user_id, scan_id=scan["id"], repository=repository)
        run_scan_job(job["id"], repository=repository)
        return _read_scan(repository, scan["id"])
    finally:
        if temp_file_path:
            Path(temp_file_path).unlink(missing_ok=True)


def _extract_and_inspect(scan, actor_id, source_path, processor, *, repository, storage, extraction_mode_override=None):
    subject = Subject.from_dict(scan["subject"])
    scan, owner = _claim_scan(repository, _read_scan(repository, scan["id"]))
    capture = ExtractionCapture(subject, scan["id"], scan["original_file_name"], artifact_storage=storage)
    last_heartbeat = _now()

    def heartbeat():
        nonlocal last_heartbeat
        if not _job_progress(repository, subject):
            capture.failure_code = "screening_cancelled"
            raise ScreeningError(code="screening_cancelled")
        if (_now() - last_heartbeat).total_seconds() >= 30:
            _renew_scan(repository, scan["id"], owner)
            last_heartbeat = _now()

    capture.heartbeat = heartbeat
    try:
        scan = _save_scan(repository, scan, state="extracting")
        _set_document_state(repository, scan, "pending_scan", status="Extracting private content for screening")
        if Path(source_path).suffix.lower() in TABLE_EXTENSIONS:
            capture_table_source(capture, source_path)
        elif Path(source_path).suffix.lower() in {".txt", ".md", ".log", ".xml", ".yaml", ".yml", ".json"}:
            text = Path(source_path).read_text(encoding="utf-8-sig")
            if Path(source_path).suffix.lower() == ".json":
                text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            capture.add_text(text)
            capture.preloaded_text = True
        with capture_extraction(capture):
            processor(
                document_id=subject.document_id,
                user_id=subject.scope_id if subject.scope_type == "personal" else actor_id,
                temp_file_path=str(source_path), original_filename=scan["original_file_name"],
                group_id=subject.scope_id if subject.scope_type == "group" else None,
                public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
                extraction_mode_override=extraction_mode_override,
            )
        units = capture.finish(repository.read_document(subject))
        _release_lease(repository, scan["id"], owner)
        return inspect_scan(
            scan["id"], units, actor_id, repository=repository, storage=storage,
        )
    except ScreeningError as error:
        _record_failure(repository, scan["id"], error.code, owner=owner)
        raise
    except (AzureError, OSError, UnicodeError, ValueError) as error:
        _record_failure(repository, scan["id"], "screening_extraction_failed", owner=owner)
        raise ScreeningError(code="screening_extraction_failed") from error


def inspect_scan(scan_id, units, actor_id, *, repository=None, storage=None, engine=None, publish=True):
    repository, storage = _repository(repository), _storage(storage)
    units = normalize_units(units)
    scan = _read_scan(repository, scan_id)
    subject = Subject.from_dict(scan["subject"])
    fingerprint = content_fingerprint(units)
    if scan.get("content_fingerprint") not in (None, fingerprint):
        raise ScreeningConflictError("A source change requires a new scan.")
    previous = scan
    if not previous.get("result_ref"):
        previous_id = scan.get("parent_scan_id") or (scan.get("previous_marker") or {}).get("scan_id")
        previous = repository.get_scan(previous_id) if previous_id else None
    previous_units = None
    previous_result = None
    if previous and previous.get("units_ref") and previous.get("result_ref"):
        previous_units = {
            unit.unit_id: unit.to_dict()
            for unit in normalize_units(storage.read_json(previous["units_ref"], subject))
        }
        previous_result = storage.read_json(previous["result_ref"], subject)
    scan, owner = _claim_scan(repository, scan)
    try:
        units_ref = storage.write_json(subject, scan_id, f"units-{content_fingerprint(units)}", [
            unit.to_dict() for unit in units
        ])
        scan = _save_scan(
            repository, scan, state="scanning", units_ref=units_ref,
            content_fingerprint=content_fingerprint(units), units_total=len(units), error_code=None,
            coverage_complete=False, result_status=None,
        )
        _set_document_state(repository, scan, "scanning", status="Scanning extracted content")
        default_engine = engine is None
        if default_engine:
            from content_screening.engine import inspect_content

            engine = inspect_content
        last_heartbeat = _now()

        def progress(event):
            nonlocal last_heartbeat
            if not _job_progress(repository, subject):
                return False
            if (_now() - last_heartbeat).total_seconds() >= 30:
                _renew_scan(repository, scan_id, owner)
                checkpoint = {
                    "stage": "scanning", "content_fingerprint": content_fingerprint(units),
                    "policy_fingerprint": scan["policy_fingerprint"],
                }
                if isinstance(event, dict):
                    for source, target in (
                        ("required_units", "units_total"), ("completed_units", "units_completed"),
                        ("required_windows", "windows_total"), ("completed_windows", "windows_completed"),
                    ):
                        if type(event.get(source)) is int and event[source] >= 0:
                            checkpoint[target] = event[source]
                if not _job_progress(repository, subject, checkpoint):
                    return False
                last_heartbeat = _now()
            return True

        engine_options = {"on_progress": progress}
        if default_engine and scan["policy"].get("ai_checks"):
            from content_screening.checkpoints import ModelWindowCheckpoints
            from content_screening.model import evaluate_model_units

            def evaluate_checkpointed_model(content_units, check, *, on_progress=None):
                checkpoints = ModelWindowCheckpoints(
                    subject, scan_id, check, owner, repository=repository, storage=storage,
                )
                return evaluate_model_units(
                    content_units, check, on_progress=on_progress, checkpoint_store=checkpoints,
                )

            engine_options["model_evaluator"] = evaluate_checkpointed_model
        result = engine(subject, units, scan["policy"], **engine_options)
        _validate_result(result, units, scan["policy"])
        if previous_result and previous_units and scan.get("review_required"):
            current_units = {unit.unit_id: unit.to_dict() for unit in units}
            finding_ids = {finding.finding_id for finding in result.findings}
            for raw_finding in previous_result.get("findings", []):
                unit_id = raw_finding.get("unit_id")
                if current_units.get(unit_id) != previous_units.get(unit_id):
                    continue
                finding = Finding(**{
                    key: value for key, value in raw_finding.items()
                    if key in Finding.__dataclass_fields__
                })
                if finding.finding_id not in finding_ids:
                    result.findings.append(finding)
                    finding_ids.add(finding.finding_id)
            if result.findings and result.status == "pass":
                result.status = "findings"
        result_payload = result.to_dict()
        result_ref = storage.write_json(
            subject, scan_id, f"inspection-result-{hash_payload(result_payload)}", result_payload,
        )
        scan = _read_scan(repository, scan_id)
        if (scan.get("lease") or {}).get("owner") != owner:
            raise ScreeningConflictError()
        has_findings = bool(result.findings)
        current_document = repository.read_document(subject)
        current_marker = current_document.get(SCREENING_FIELD) or {}
        if current_marker.get("scan_id") != scan_id:
            raise ScreeningConflictError()
        review_required = bool(
            scan.get("review_required") or current_marker.get("review_required") or has_findings or not publish
        )
        state = (
            "scan_error" if result.status == "error" else
            "incomplete" if result.status == "incomplete" else
            "pending_review" if review_required else "ready_to_publish"
        )
        scan = _save_scan(
            repository, scan, state=state, result_ref=result_ref,
            result_status=result.status,
            coverage_complete=result.status in {"pass", "findings"},
            finding_count=len(result.findings),
            review_required=review_required,
            error_code=result.error_code,
            usage=result.usage,
            postprocess_pending=review_required,
            lease=None,
        )
        if state in {"scan_error", "incomplete"}:
            _set_document_state(repository, scan, state, status="Content screening incomplete; retry is required")
            return scan
        if review_required:
            _set_document_state(repository, scan, "pending_review", status="Content review required")
            from content_screening.reviews import ensure_review

            ensure_review(scan, actor_id, repository=repository)
            return _read_scan(repository, scan_id)
        return publish_scan(scan_id, actor_id, repository=repository, storage=storage)
    except ScreeningError as error:
        _record_failure(repository, scan_id, error.code, owner=owner)
        raise
    except (AzureError, OSError) as error:
        _record_failure(repository, scan_id, "screening_storage_failed", owner=owner)
        raise ScreeningError(code="screening_storage_failed") from error


def publish_scan(scan_id, actor_id, *, repository=None, storage=None, publisher=None):
    repository, storage = _repository(repository), _storage(storage)
    scan = _read_scan(repository, scan_id)
    subject = Subject.from_dict(scan["subject"])
    if scan["state"] in AVAILABLE_STATES:
        document = repository.read_document(subject)
        if (document.get(SCREENING_FIELD) or {}).get("scan_id") != scan_id:
            raise ScreeningConflictError()
        return scan
    decision = _validate_release(scan, actor_id, repository)
    units = normalize_units(storage.read_json(scan["units_ref"], subject))
    if content_fingerprint(units) != scan["content_fingerprint"]:
        raise ScreeningConflictError()
    scan, owner = _claim_scan(repository, scan)
    try:
        scan = _save_scan(repository, scan, state="publishing")
        document = _set_document_state(repository, scan, "publishing", status="Publishing reviewed content")
        publication_generation = document[SCREENING_FIELD].get("generation")
        if publisher is None:
            from functions_documents import _publish_screened_document

            publisher = _publish_screened_document
        last_heartbeat = _now()

        def heartbeat():
            nonlocal last_heartbeat
            if not _job_progress(repository, subject):
                raise ScreeningError(code="screening_cancelled")
            if (_now() - last_heartbeat).total_seconds() >= 30:
                _renew_scan(repository, scan_id, owner)
                last_heartbeat = _now()

        with publication_context(subject, scan_id, heartbeat):
            updates = publisher(document, units, scan, actor_id, storage=storage)
        current = repository.read_document(subject)
        current_marker = current.get(SCREENING_FIELD) or {}
        latest_scan = _read_scan(repository, scan_id)
        try:
            lease_expiration = datetime.fromisoformat((latest_scan.get("lease") or {})["expires_at"])
        except (KeyError, TypeError, ValueError) as error:
            raise ScreeningConflictError() from error
        if (
            current_marker.get("scan_id") != scan_id
            or current_marker.get("state") != "publishing"
            or current_marker.get("generation") != publication_generation
            or current_marker.get("content_fingerprint") != scan["content_fingerprint"]
            or (latest_scan.get("lease") or {}).get("owner") != owner
            or latest_scan.get("state") != "publishing"
            or lease_expiration.tzinfo is None or lease_expiration <= _now()
            or hash_payload(get_effective_policy(subject, repository=repository)) != scan["policy_fingerprint"]
        ):
            raise ScreeningConflictError()
        if decision:
            if latest_scan.get("review_decision") != decision:
                raise ScreeningConflictError()
            _validate_release(latest_scan, actor_id, repository)
        if not _job_progress(repository, subject):
            raise ScreeningError(code="screening_cancelled")
        state = "approved_with_flags" if decision.get("action") == "approve_with_flags" or scan.get("finding_count") else "cleared"
        marker = _marker_for_scan(
            current, scan, state,
            review_required=False,
            canonical_ref=scan["units_ref"],
            sanitized=bool(scan.get("sanitized")),
            active_blob={
                "container": updates.get("blob_container"), "path": updates.get("blob_path"),
                "etag": updates.get("blob_etag"), "content_hash": updates.get("blob_content_hash"),
            },
        )
        latest_scan = _read_scan(repository, scan_id)
        _save_scan(repository, latest_scan, publication={
            "active_blob": marker["active_blob"],
            # Records the metadata released with this scan. Later metadata
            # edits apply directly and do not revoke the release.
            "metadata_fingerprint": metadata_fingerprint({**current, **updates}),
            "content_fingerprint": scan["content_fingerprint"],
        })
        repository.update_document(subject, {
            **updates, SCREENING_FIELD: marker, "status": "Processing complete",
            "percentage_complete": 100,
        }, etag=current["_etag"])
        scan = _read_scan(repository, scan_id)
        scan = _save_scan(
            repository, scan, state=state, published_at=_timestamp(), lease=None,
            postprocess_pending=True,
        )
        _service_log("content_published", document_id=subject.document_id, scan_id=scan_id)
    except ScreeningError as error:
        _record_failure(
            repository, scan_id, error.code, owner=owner,
            retry_publication=(
                error.code != "screening_cancelled"
                and not isinstance(error, (ScreeningConflictError, ScreeningValidationError, DocumentHeldError))
            ),
        )
        raise
    except (AzureError, OSError, RuntimeError) as error:
        _record_failure(repository, scan_id, "screening_publication_failed", owner=owner, retry_publication=True)
        raise ScreeningError(code="screening_publication_failed") from error
    return _after_publication(scan, actor_id, repository=repository)


def create_candidate_scan(scan_id, units, actor_id, *, repository=None, storage=None, run_inline=False):
    repository, storage = _repository(repository), _storage(storage)
    previous = _read_scan(repository, scan_id)
    subject = Subject.from_dict(previous["subject"])
    from content_screening.permissions import assert_subject_access

    document = assert_subject_access(subject, actor_id, repository=repository, review=True)
    if (
        (document.get(SCREENING_FIELD) or {}).get("scan_id") != scan_id
        or previous.get("state") not in {"pending_review", "remediating"}
    ):
        raise ScreeningConflictError()
    units = normalize_units([
        unit for unit in normalize_units(units)
        if unit.locator.get("kind") != "metadata"
    ])
    candidate = begin_scan(
        subject, actor_id, repository=repository,
        expected_document_etag=document["_etag"], parent_scan_id=scan_id,
    )
    candidate = _save_scan(
        repository, candidate, source_ref=previous.get("source_ref"),
        original_file_name=previous["original_file_name"],
        parent_scan_id=scan_id, review_required=True, sanitized=True, trigger="remediation",
        units_ref=storage.write_json(
            subject, candidate["id"], f"units-{content_fingerprint(units)}",
            [unit.to_dict() for unit in units],
        ),
        content_fingerprint=content_fingerprint(units), units_total=len(units),
    )
    _set_document_state(repository, candidate, "pending_scan", status="Cleaned candidate queued for inspection")
    if run_inline:
        return inspect_scan(
            candidate["id"], units, actor_id, repository=repository, storage=storage, publish=False,
        )
    from content_screening.jobs import enqueue_document_scan

    enqueue_document_scan(subject, actor_id, scan_id=candidate["id"], repository=repository)
    return candidate


def scan_existing_document(subject, actor_id, job_id=None, *, repository=None, storage=None):
    repository, storage = _repository(repository), _storage(storage)
    if not isinstance(subject, Subject):
        subject = Subject.from_dict(subject)
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    pending = repository.get_scan(marker["scan_id"]) if marker.get("scan_id") else None
    if pending and pending.get("state") in {"publishing", "ready_to_publish"}:
        decision_actor = (pending.get("review_decision") or {}).get("actor_id") or actor_id
        return publish_scan(pending["id"], decision_actor, repository=repository, storage=storage)
    if pending and pending.get("policy_fingerprint") != hash_payload(get_effective_policy(subject, repository=repository)):
        if job_id is not None:
            raise ScreeningConflictError("The screening policy changed. Start a new scan job.")
        fresh = begin_scan(subject, actor_id, repository=repository, job_id=job_id)
        scan = _save_scan(
            repository, fresh, source_ref=pending.get("source_ref"),
            units_ref=pending.get("units_ref"), original_file_name=pending["original_file_name"],
            sanitized=bool(pending.get("sanitized")), parent_scan_id=pending["id"],
        )
        pending = scan
    if pending and pending.get("state") in {"pending_scan", "extracting", "scanning", "scan_error", "incomplete"}:
        scan = pending
    else:
        scan = begin_scan(subject, actor_id, repository=repository, job_id=job_id)
    if scan.get("units_ref"):
        units = normalize_units(storage.read_json(scan["units_ref"], subject))
        return inspect_scan(scan["id"], units, actor_id, repository=repository, storage=storage)
    if marker.get("canonical_ref"):
        units = normalize_units(storage.read_json(marker["canonical_ref"], subject))
        previous_scan_id = (scan.get("previous_marker") or {}).get("scan_id")
        previous_scan = repository.get_scan(previous_scan_id) if previous_scan_id else pending
        scan = _save_scan(
            repository, scan, sanitized=bool(marker.get("sanitized")),
            source_ref=previous_scan.get("source_ref") if previous_scan else None,
        )
        body = [unit for unit in units if unit.locator.get("kind") != "metadata"]
        for name in CONTENT_METADATA_FIELDS:
            value = document.get(name)
            if value not in (None, "", [], {}):
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                body.append(ContentUnit(f"metadata-{name}", text, {"kind": "metadata", "field": name}))
        return inspect_scan(scan["id"], body, actor_id, repository=repository, storage=storage)

    from functions_documents import (
        _get_screening_source_bytes,
        _get_screening_existing_chunks,
        _process_document_upload_background_impl,
    )

    if scan.get("source_ref"):
        source_bytes = storage.read_bytes(scan["source_ref"], subject)
    else:
        source_bytes = _get_screening_source_bytes(document)
    if source_bytes is not None:
        suffix = Path(scan["original_file_name"]).suffix or ".txt"
        with tempfile.TemporaryDirectory(prefix="simplechat-screening-") as directory:
            source_path = Path(directory) / f"source{suffix}"
            source_path.write_bytes(source_bytes)
            if not scan.get("source_ref"):
                scan = _save_scan(repository, scan, source_ref=storage.write_source(
                    subject, scan["id"], str(source_path), scan["original_file_name"],
                ))
            return _extract_and_inspect(
                scan, actor_id, str(source_path), _process_document_upload_background_impl,
                repository=repository, storage=storage,
                extraction_mode_override=scan.get("extraction_mode_override"),
            )
    if Path(scan["original_file_name"]).suffix.lower() in TABLE_EXTENSIONS:
        _record_failure(repository, scan["id"], "screening_table_source_missing")
        raise ScreeningError(code="screening_table_source_missing")
    chunks = _get_screening_existing_chunks(document)
    units = [
        ContentUnit(
            f"legacy-segment-{index}", chunk.get("chunk_text", ""),
            {"kind": "legacy_segment", "segment_number": index, "legacy_page_number": chunk.get("page_number")},
        )
        for index, chunk in enumerate(chunks, start=1)
    ]
    scan = _save_scan(repository, scan, coverage_source="indexed_snapshot", sanitized=True)
    return inspect_scan(scan["id"], units, actor_id, repository=repository, storage=storage)


def reprocess_document(subject, actor_id, extraction_mode, *, repository=None, storage=None):
    repository, storage = _repository(repository), _storage(storage)
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("sanitized"):
        raise ScreeningValidationError("A cleaned derivative must be edited through content review, not re-extracted from its original.")
    previous = repository.get_scan(marker["scan_id"]) if marker.get("scan_id") else None
    scan = begin_scan(subject, actor_id, repository=repository)
    from functions_documents import _get_screening_source_bytes, _process_document_upload_background_impl
    from content_screening.jobs import enqueue_document_scan

    if previous and previous.get("source_ref"):
        content = storage.read_bytes(previous["source_ref"], subject)
    else:
        content = _get_screening_source_bytes(document)
    if content is None:
        _record_failure(repository, scan["id"], "screening_source_missing")
        raise ScreeningError(code="screening_source_missing")
    suffix = Path(scan["original_file_name"]).suffix or ".pdf"
    with tempfile.TemporaryDirectory(prefix="simplechat-screening-") as directory:
        path = Path(directory) / f"source{suffix}"
        path.write_bytes(content)
        scan = _save_scan(
            repository, scan,
            source_ref=storage.write_source(subject, scan["id"], str(path), scan["original_file_name"]),
            extraction_mode_override=extraction_mode,
            trigger="reprocess",
        )
        job = enqueue_document_scan(subject, actor_id, scan_id=scan["id"], repository=repository)

        run_scan_job(job["id"], repository=repository)
        return _read_scan(repository, scan["id"])


def delete_screened_document(scan_id, actor_id, *, repository=None, storage=None):
    """Delete an authorized review target without making it temporarily available."""
    repository = _repository(repository)
    scan = _read_scan(repository, scan_id)
    if scan.get("state") == "deleted":
        return scan
    subject = Subject.from_dict(scan["subject"])
    from content_screening.permissions import assert_scope_access

    assert_scope_access(actor_id, subject.scope_type, subject.scope_id, review=True)
    try:
        document = repository.read_document(subject)
    except ScreeningConflictError as error:
        if (
            error.code != "screening_source_missing"
            or scan.get("state") != "deleting"
            or not scan.get("deletion_started_at") or not scan.get("deleted_by")
        ):
            raise
        _storage(storage).delete_revision(subject)
        from functions_documents import delete_document_chunks

        delete_document_chunks(
            subject.document_id,
            group_id=subject.scope_id if subject.scope_type == "group" else None,
            public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
        )
        return _save_scan(repository, scan, state="deleted", deleted_at=_timestamp())
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") != scan_id:
        raise ScreeningConflictError()
    assert_document_deletable(document)
    prepare_document_deletion(document, actor_id, repository=repository, storage=storage)
    from functions_documents import delete_document, delete_document_chunks

    scope = {
        "group_id": subject.scope_id if subject.scope_type == "group" else None,
        "public_workspace_id": subject.scope_id if subject.scope_type == "public" else None,
    }
    delete_document_chunks(subject.document_id, **scope)
    delete_document(
        subject.scope_id if subject.scope_type == "personal" else actor_id,
        subject.document_id, **scope,
    )
    scan = _read_scan(repository, scan_id)
    return _save_scan(repository, scan, state="deleted", deleted_at=_timestamp())


def _after_publication(scan, actor_id, *, repository):
    """Keep existing metadata/notification features behind the admission boundary."""
    subject = Subject.from_dict(scan["subject"])
    from content_screening.job_fence import PROCESSOR_CONTEXT

    if PROCESSOR_CONTEXT.get() is not None:
        return _save_scan(repository, _read_scan(repository, scan["id"]), postprocess_pending=True)
    settings = _settings()
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") != scan["id"]:
        return scan
    if (scan.get("trigger") == "upload" or marker.get("origin_upload")) and not document.get("added_to_activity_log"):
        from functions_activity_logging import log_document_creation_transaction

        activity = log_document_creation_transaction(
            user_id=subject.scope_id if subject.scope_type == "personal" else actor_id,
            document_id=subject.document_id, workspace_type=subject.scope_type,
            file_name="Screened document",
            file_type=Path(document.get("file_name") or "").suffix,
            file_size=document.get("file_size"), page_count=document.get("number_of_pages"),
            embedding_tokens=document.get("embedding_tokens"),
            embedding_model=document.get("embedding_model_deployment_name"),
            version=document.get("version"),
            group_id=subject.scope_id if subject.scope_type == "group" else None,
            public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
            additional_metadata={"screening_scan_id": scan["id"]},
            idempotency_key=f"screened-document:{subject.key}",
        )
        if activity is not None:
            document = repository.update_document(
                subject, {"added_to_activity_log": True}, etag=document["_etag"],
            )
        scan = _save_scan(
            repository, _read_scan(repository, scan["id"]),
            activity_error=None if activity is not None else "activity_recording_pending",
        )
    if document.get("embedding_tokens") and not scan.get("embedding_usage_recorded"):
        from functions_activity_logging import log_token_usage

        usage = log_token_usage(
            user_id=subject.scope_id if subject.scope_type == "personal" else actor_id,
            token_type="embedding", total_tokens=document["embedding_tokens"],
            model=document.get("embedding_model_deployment_name") or "",
            workspace_type=subject.scope_type, document_id=subject.document_id,
            file_name="Screened document",
            group_id=subject.scope_id if subject.scope_type == "group" else None,
            public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
            additional_context={"screening_scan_id": scan["id"]},
            idempotency_key=f"screening-embedding:{scan['id']}",
        )
        scan = _save_scan(
            repository, _read_scan(repository, scan["id"]), embedding_usage_recorded=usage is not None,
            usage_error=None if usage is not None else "usage_recording_pending",
        )
    if document.get("created_from_chat_upload"):
        from functions_documents import sync_chat_upload_workspace_attachment_status

        if not sync_chat_upload_workspace_attachment_status(document):
            _service_log("attachment_status_update_pending", scan_id=scan["id"], level=logging.WARNING)
            scan = _save_scan(repository, _read_scan(repository, scan["id"]), attachment_sync_pending=True)
        elif scan.get("attachment_sync_pending"):
            scan = _save_scan(repository, _read_scan(repository, scan["id"]), attachment_sync_pending=False)
    if (
        settings.get("enable_content_screening") is True
        and settings.get("enable_extract_meta_data") is True
        and (scan.get("trigger") == "upload" or marker.get("origin_upload"))
        and not scan.get("metadata_generated")
    ):
        scan = _save_scan(repository, scan, metadata_generated=True)
        repository.update_document(subject, {
            SCREENING_FIELD: {**marker, "metadata_generated": True},
        }, etag=document["_etag"])
        from functions_documents import process_metadata_extraction_background

        process_metadata_extraction_background(
            subject.document_id,
            subject.scope_id if subject.scope_type == "personal" else actor_id,
            group_id=subject.scope_id if subject.scope_type == "group" else None,
            public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
        )
        document = repository.read_document(subject)
        if (document.get(SCREENING_FIELD) or {}).get("scan_id") != scan["id"]:
            return scan
    if settings.get("enable_notifications") is True and not scan.get("completion_notified"):
        from functions_notifications import create_notification

        notification = create_notification(
            user_id=subject.scope_id if subject.scope_type == "personal" else None,
            group_id=subject.scope_id if subject.scope_type == "group" else None,
            public_workspace_id=subject.scope_id if subject.scope_type == "public" else None,
            notification_type="document_processing_complete",
            title="Document content is ready",
            message="Screening and any required review have completed.",
            link_url={"personal": "/workspace", "group": "/group_workspaces", "public": "/public_directory"}[subject.scope_type],
            link_context={
                "workspace_type": subject.scope_type, "document_id": subject.document_id,
                "group_id": subject.scope_id if subject.scope_type == "group" else None,
                "public_workspace_id": subject.scope_id if subject.scope_type == "public" else None,
            },
            metadata={"document_id": subject.document_id, "screening_scan_id": scan["id"]},
            idempotency_key=f"content-screening-ready:{scan['id']}",
        )
        current = _read_scan(repository, scan["id"])
        scan = _save_scan(
            repository, current, completion_notified=notification is not None,
            notification_error=None if notification is not None else "notification_delivery_pending",
        )
        if notification is None:
            _service_log("notification_delivery_pending", document_id=subject.document_id, scan_id=scan["id"], level=logging.WARNING)
    return scan


def reconcile_scan_completion(scan_id, *, repository=None):
    """Retry non-content completion work without starting another source scan."""
    repository = _repository(repository)
    scan = _read_scan(repository, scan_id)
    if scan.get("state") == "pending_review":
        from content_screening.reviews import ensure_review

        document = repository.read_document(Subject.from_dict(scan["subject"]))
        if (document.get(SCREENING_FIELD) or {}).get("scan_id") != scan_id:
            return _save_scan(repository, scan, postprocess_pending=False)
        receipt = ensure_review(scan, scan["actor_id"], repository=repository)
        current = _read_scan(repository, scan_id)
        if current.get("state") != "pending_review" or current.get("subject") != scan.get("subject"):
            return current
        complete = (
            isinstance(receipt, dict) and receipt.get("notifications_complete") is True
            and bool(current.get("approval_id"))
            and current["approval_id"] == receipt.get("id")
        )
        return _save_scan(
            repository, current, postprocess_pending=not complete,
            review_notifications_complete=complete,
        )
    if scan.get("state") not in AVAILABLE_STATES:
        return scan
    _after_publication(scan, scan["actor_id"], repository=repository)
    current = _read_scan(repository, scan_id)
    return _save_scan(repository, current, postprocess_pending=bool(
        current.get("notification_error") or current.get("activity_error")
        or current.get("usage_error") or current.get("attachment_sync_pending")
    ))


def _configuration_snapshot(selection, repository):
    service = importlib.import_module("content_screening.service")
    settings = service._settings()
    if settings.get("enable_content_screening") is not True:
        raise ScreeningConfigurationError("Enable content screening before creating a scan job.")
    service.validate_screening_configuration(settings, repository=repository, check_storage=True)
    baseline = repository.get_policy("global", "global")
    if baseline is None:
        raise ScreeningPolicyRequiredError()
    workspace = None
    if not selection.get("all_workspaces"):
        workspace = repository.get_policy(selection["scope_type"], selection["scope_id"])
        if not policy_is_active(compose_policy(baseline["policy"], workspace["policy"] if workspace else None)):
            raise ScreeningChecksRequiredError()
    return {
        "baseline": baseline.get("policy_fingerprint") or hash_payload(baseline["policy"]) if baseline else None,
        "workspace": workspace.get("policy_fingerprint") or hash_payload(workspace["policy"]) if workspace else None,
    }


def _screening_enabled():
    return importlib.import_module("content_screening.service")._settings().get("enable_content_screening") is True


def create_scan_job(actor_id, selection, *, is_admin=False, repository=None):
    repository, actor_id, selection = _repo(repository), _actor(actor_id), _selection(selection)
    administrator = _verified_admin(actor_id, is_admin)
    _authorize_selection(actor_id, selection, admin_authorized=administrator)
    _assert_migration_open()
    snapshot = _configuration_snapshot(selection, repository)
    job = _new_job(actor_id, selection, administrator, snapshot)
    job["partition_key"] = job["id"]
    created = repository.create(job)
    _log("job_created", job_id=created["id"])
    return created


def request_scan_job_action(job_id, actor_id, action, *, is_admin=False, repository=None):
    repository, actor_id = _repo(repository), _actor(actor_id)
    administrator = _verified_admin(actor_id, is_admin)
    if action not in {"cancel", "resume", "retry"}:
        raise ScreeningValidationError("The scan job action is invalid.")
    snapshot = None
    if action != "cancel":
        job = _job(repository, job_id)
        _authorize_job(job, actor_id, administrator=administrator)
        _assert_migration_open()
        snapshot = _configuration_snapshot(job["selection"], repository)

    def change(job):
        _authorize_job(job, actor_id, administrator=administrator)
        if action == "cancel":
            if job["status"] in {"completed", "completed_with_findings"}:
                return None
            return {
                "cancel_requested": True, "cancel_requested_at": _timestamp(),
                "cancel_complete": False, "cancel_continuation": None,
                "status": "running" if job.get("lease") and not _expired(job["lease"].get("expires_at")) else "queued",
            }
        if job.get("lease") and not _expired(job["lease"].get("expires_at")):
            raise ScreeningConflictError("The scan job is still running.")
        if job["status"] not in {"cancelled", "failed", "incomplete"}:
            raise ScreeningConflictError("The scan job cannot be resumed in its current state.")
        _assert_policy_snapshot(job, repository)
        if snapshot != job["policy_snapshot"]:
            raise ScreeningConflictError(code="screening_job_policy_changed")
        return {
            "status": "queued", "cancel_requested": False, "cancel_requested_at": None, "lease": None,
            "resume_generation": int(job.get("resume_generation", 0)) + 1, "reset_pending": True,
            "reset_continuation": None, "error_code": None, "cancel_complete": False,
            "work_continuation": None,
        }

    result = _mutate_job(repository, job_id, change)
    _log(f"job_{action}_requested", job_id=job_id)
    return result


def _resumable_publication(repository, job, item, document, scan):
    marker = document.get(SCREENING_FIELD) or {}
    if (
        not scan or scan.get("state") != "publishing" or not item.get("started")
        or scan.get("subject") != item["subject"] or scan.get("id") != item["scan_id"]
        or item.get("job_id") != job["id"] or marker.get("job_id") != job["id"]
        or marker.get("job_item_id") != item["id"] or marker.get("scan_id") != item["scan_id"]
        or marker.get("state") not in AVAILABLE_STATES | {"publishing"}
        or marker.get("state") in AVAILABLE_STATES and marker.get("review_required")
        or str(marker.get("source_revision", "")) != item["subject"]["source_revision"]
        or scan.get("coverage_complete") is not True or scan.get("result_status") not in {"pass", "findings"}
        or not scan.get("content_fingerprint")
        or (item.get("checkpoint") or {}).get("publication_source_fingerprint") != _source_fingerprint(document)
        or not _publication_matches_document(scan, document)
    ):
        return False
    service = importlib.import_module("content_screening.service")
    return hash_payload(service.get_effective_policy(
        Subject.from_dict(item["subject"]), repository=repository,
    )) == scan["policy_fingerprint"]


def _finalize_publishing_scan(repository, scan, *, item=None):
    if scan.get("state") != "publishing" or not _expired((scan.get("lease") or {}).get("expires_at")):
        return None
    service = importlib.import_module("content_screening.service")
    subject = Subject.from_dict(scan["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") == scan["id"] and marker.get("state") in AVAILABLE_STATES:
        if (
            scan.get("coverage_complete") is not True
            or scan.get("result_status") not in {"pass", "findings"}
            or not _publication_matches_document(scan, document)
        ):
            raise ScreeningConflictError(code="screening_publication_incomplete")
        expected_source = ((item or {}).get("checkpoint") or {}).get("publication_source_fingerprint")
        if expected_source is not None and expected_source != _source_fingerprint(document):
            raise ScreeningConflictError(code="screening_source_changed")
        units = normalize_units(service._storage().read_json(scan["units_ref"], subject))
        if content_fingerprint(units) != scan.get("content_fingerprint"):
            raise ScreeningConflictError()
    return service.finalize_publication_checkpoint(scan["id"], repository=repository)


def _hold_document(repository, job, item, owner, *, use_service=False):
    subject = Subject.from_dict(item["subject"])
    for _attempt in range(5):
        _assert_owned(repository, job["id"], owner)
        _assert_authority(job, subject, repository=repository)
        _assert_migration_open()
        expires_at = _active_scan_lease(repository, item)
        if expires_at is not None:
            raise _ScanLeaseBusy(expires_at)
        document = repository.read_document(subject)
        if SCREENING_FIELD not in document and is_generated_screening_exempt(document):
            raise ScreeningNotRequiredError()
        marker = document.get(SCREENING_FIELD, {})
        if (
            not isinstance(marker, dict)
            or SCREENING_FIELD in document and (
                not isinstance(marker.get("state"), str) or marker["state"] not in AVAILABLE_STATES | HELD_STATES
            )
            or marker.get("state") in {"rejected", "deleting", "deleted"}
        ):
            raise ScreeningConflictError(code="screening_source_unavailable")
        if (
            marker.get("scan_id") not in (None, item["scan_id"])
            and marker.get("state") in {"pending_scan", "scanning", "remediating", "publishing"}
        ):
            raise ScreeningConflictError(code="screening_scan_already_running")
        scan = repository.get_scan(item["scan_id"])
        if use_service and scan is None and item.get("started"):
            raise ScreeningConflictError(code="screening_scan_missing")
        if scan is not None and (
            scan.get("subject") != subject.to_dict()
            or scan.get("actor_id") != job["actor_id"]
            or scan.get("state") in {"rejected", "deleting", "deleted"}
        ):
            raise ScreeningConflictError(code="screening_source_unavailable")
        lease = (scan or {}).get("lease") or {}
        if scan and scan.get("state") not in COMPLETED_SCAN_STATES and lease and not _expired(lease.get("expires_at")):
            raise _ScanLeaseBusy(lease["expires_at"])
        if use_service and scan and scan.get("state") == "publishing":
            finalized = _finalize_publishing_scan(repository, scan, item=item)
            if finalized is not None:
                scan = finalized
            else:
                latest_scan = repository.get_scan(scan["id"])
                if latest_scan is None or latest_scan.get("_etag") != scan.get("_etag"):
                    continue
        if scan and scan.get("state") in COMPLETED_SCAN_STATES:
            if _completed_scan(repository, item):
                return item
            raise ScreeningConflictError(code="screening_completion_conflict")
        if scan and marker.get("scan_id") != item["scan_id"] and (
            scan.get("state") != "pending_scan"
            or scan.get("admission_etag") != document["_etag"]
            or scan.get("previous_marker", {}) != marker
        ):
            raise ScreeningConflictError()
        release_needs_recovery = bool(
            scan and scan.get("state") == "publishing" and marker.get("state") in AVAILABLE_STATES
        )
        source_changed = item.get("source_fingerprint") not in (None, _source_fingerprint(document))
        if (release_needs_recovery or source_changed) and not _resumable_publication(
            repository, job, item, document, scan,
        ):
            raise ScreeningConflictError(code="screening_source_changed")
        if use_service and (scan is None or marker.get("scan_id") != item["scan_id"]):
            service = importlib.import_module("content_screening.service")
            service.begin_scan(
                subject, job["actor_id"], repository=repository, job_id=job["id"], scan_id=item["scan_id"],
                expected_document_etag=document["_etag"], parent_scan_id=marker.get("scan_id"),
            )
            continue
        updated = {
            **marker, "schema_version": 1, "source_revision": subject.source_revision,
            "state": "pending_scan", "scan_id": item["scan_id"], "job_id": job["id"], "job_item_id": item["id"],
            "generation": int(marker.get("generation", 0)) + int(
                marker.get("scan_id") != item["scan_id"] or marker.get("state") in AVAILABLE_STATES
            ),
            "updated_at": _timestamp(),
            "review_required": bool(marker.get("review_required") or marker.get("finding_count") or marker.get("state") == "pending_review"),
        }
        try:
            repository.update_document(subject, {SCREENING_FIELD: updated}, etag=document["_etag"])
            current = repository.get(item["id"], job["id"])
            if (current.get("lease") or {}).get("owner") != owner:
                raise ScreeningJobStopped()
            return _replace(
                repository, current, started=True, started_at=current.get("started_at") or _timestamp(),
                checkpoint={**current.get("checkpoint", {}), "stage": "held", "scan_id": item["scan_id"]},
            )
        except ScreeningConflictError:
            continue
    raise ScreeningConflictError()


def _default_processor(subject, actor_id, *, job_id, repository, scan_id):
    service = importlib.import_module("content_screening.service")
    existing = repository.get_scan(scan_id)
    if existing and (
        existing.get("subject") != subject.to_dict() or existing.get("actor_id") != actor_id
    ):
        raise ScreeningConflictError()
    if existing and existing.get("state") in COMPLETED_SCAN_STATES:
        if _completed_scan(repository, {"scan_id": scan_id, "subject": subject.to_dict()}):
            return existing
        raise ScreeningConflictError(code="screening_completion_conflict")
    if existing is None:
        service.begin_scan(subject, actor_id, repository=repository, job_id=job_id, scan_id=scan_id)
    return scan_existing_document(subject, actor_id, job_id=job_id, repository=repository)


def _process_item(repository, job, item, owner, processor, *, completion_only=False):
    subject = Subject.from_dict(item["subject"])
    try:
        completed = _completed_scan(repository, item)
        if completed:
            scan = repository.get_scan(item["scan_id"])
            _finish_item(
                repository, job["id"], item["id"], owner, status=completed, error_code=None,
                finding_count=_safe_count(scan.get("finding_count")), completed_at=_timestamp(),
            )
            return item["scan_id"]
        if completion_only:
            _finish_item(repository, job["id"], item["id"], owner, status="queued", error_code=None)
            return None
        _assert_authority(job, subject, repository=repository)
        _assert_policy_snapshot(job, repository)
        item = _hold_document(repository, job, item, owner, use_service=processor is None)
        context_token = PROCESSOR_CONTEXT.set({"job_id": job["id"], "owner": owner, "repository": repository})
        try:
            with _Heartbeat(repository, job["id"], owner, item["id"]) as heartbeat:
                assert_scan_job_active(job["id"], subject, repository=repository)
                result = (
                    processor(subject, job["actor_id"], job_id=job["id"])
                    if processor is not None
                    else _default_processor(
                        subject, job["actor_id"], job_id=job["id"], repository=repository, scan_id=item["scan_id"],
                    )
                )
                if heartbeat.lost.is_set():
                    raise ScreeningJobStopped()
                assert_scan_job_active(job["id"], subject, repository=repository)
        finally:
            PROCESSOR_CONTEXT.reset(context_token)
        state = result.get("state", result.get("status")) if isinstance(result, dict) else None
        document = repository.read_document(subject)
        marker = document.get(SCREENING_FIELD) or {}
        if marker.get("scan_id") != item["scan_id"]:
            raise ScreeningConflictError()
        if processor is None and state in {"pending_review", "findings", "approved_with_flags", "cleared", "pass", "completed"}:
            if not _completed_scan(repository, item):
                raise ScreeningError(code="screening_incomplete_coverage")
        finding_count = max(
            _safe_count(marker.get("finding_count")),
            _safe_count(result.get("finding_count")) if isinstance(result, dict) else 0,
        )
        if state in {"pending_review", "findings", "approved_with_flags"}:
            if document_is_available(document) and marker.get("state") != "approved_with_flags":
                raise ScreeningError(code="screening_findings_unheld")
            status = "findings"
        elif state in {"cleared", "pass", "completed"}:
            if not document_is_available(document) or marker.get("review_required") or finding_count:
                raise ScreeningError(code="screening_publication_incomplete")
            status = "completed"
        elif state == "incomplete":
            status = "incomplete"
            _keep_held(repository, item, "screening_incomplete")
        else:
            raise ScreeningError(code="screening_processing_failed")
        _finish_item(
            repository, job["id"], item["id"], owner, status=status,
            error_code="screening_incomplete" if status == "incomplete" else None,
            finding_count=finding_count, completed_at=_timestamp(),
        )
        return item["scan_id"] if status in {"completed", "findings"} else None
    except Exception as exc:
        code = _error_code(exc)
        current_job = _assert_owned(repository, job["id"], owner, allow_cancel=True)
        if code == "screening_busy" and not current_job.get("cancel_requested"):
            expires_at = exc.expires_at if isinstance(exc, _ScanLeaseBusy) else _active_scan_lease(repository, item)
            if expires_at is not None:
                _defer_scan_lease(repository, current_job, item, owner, expires_at, claimed=True)
                return None
        _keep_held(repository, item, code)
        if current_job.get("cancel_requested") or isinstance(exc, ScreeningJobStopped):
            status = "incomplete"
        elif isinstance(exc, (PermissionError, LookupError)):
            status, code = "incomplete" if item.get("started") else "skipped", "screening_permission_revoked"
        elif isinstance(exc, ScreeningConflictError):
            status = "incomplete" if item.get("started") else "skipped"
        elif code == "screening_policy_empty":
            status = "incomplete" if item.get("started") else "skipped"
        elif code == "screening_table_source_missing":
            status = "incomplete"
        elif int(item.get("attempts", 0)) >= MAX_ATTEMPTS:
            status = "failed"
        else:
            status = "retry"
        _finish_item(
            repository, job["id"], item["id"], owner, status=status, error_code=code,
            next_attempt_at=(_now() + timedelta(seconds=30 * max(1, item.get("attempts", 1)))).isoformat() if status == "retry" else None,
        )
        _log("job_item_incomplete", job_id=job["id"], error_type=type(exc).__name__)
    return None


def _reconcile_scan_completion(repository, scan_id):
    """Completion failures must not re-hold a released source or its child scan."""
    try:
        if PROCESSOR_CONTEXT.get() is not None:
            raise ScreeningJobStopped()
        scan = repository.get_scan(scan_id)
        if not scan or scan.get("state") not in COMPLETED_SCAN_STATES or not scan.get("postprocess_pending"):
            return False
        if not _completed_scan(repository, {"scan_id": scan_id, "subject": scan["subject"]}):
            document = repository.read_document(Subject.from_dict(scan["subject"]))
            marker = document.get(SCREENING_FIELD)
            inactive_review = (
                scan["state"] == "pending_review" and isinstance(marker, dict)
                and marker.get("scan_id") and marker["scan_id"] != scan_id
            )
            if not inactive_review:
                return False
        if repository.count("work_item", filters={
            "scan_id": scan_id, "status": ["queued", "running", "retry"],
        }):
            return False
        reconcile_scan_completion(scan_id, repository=repository)
        return True
    except Exception as exc:
        _log("scan_completion_pending", error_type=type(exc).__name__)
        return False


def _reconcile_finished_scan(repository, scan):
    items = repository.query("work_item", filters={"scan_id": scan["id"]}, page_size=1)
    for item in items["items"]:
        job = _job(repository, item["job_id"])
        if job["status"] in {"queued", "running"}:
            run_scan_job(item["job_id"], repository=repository, completion_only=True)
    _reconcile_scan_completion(repository, scan["id"])


def _finalize_pending_publications_once(repository):
    checkpoint = repository.get(PUBLICATION_DISCOVERY_ID, PUBLICATION_DISCOVERY_ID)
    page = repository.query(
        "scan", filters={"state": "publishing"},
        continuation=(checkpoint or {}).get("continuation"), page_size=MAX_ITEMS_PER_RUN,
    )
    for scan in page["items"]:
        if not _expired((scan.get("lease") or {}).get("expires_at")):
            continue
        try:
            items = repository.query("work_item", filters={"scan_id": scan["id"]}, page_size=1)["items"]
            finalized = _finalize_publishing_scan(repository, scan, item=items[0] if items else None)
            if finalized is not None:
                _reconcile_finished_scan(repository, finalized)
        except Exception as exc:
            _log("scan_publication_pending", error_type=type(exc).__name__)
    _save_discovery_cursor(repository, PUBLICATION_DISCOVERY_ID, checkpoint, page["continuation"])


def _reconcile_pending_scans_once(repository):
    checkpoint = repository.get(COMPLETION_DISCOVERY_ID, COMPLETION_DISCOVERY_ID)
    page = repository.query(
        "scan", filters={"state": sorted(COMPLETED_SCAN_STATES), "postprocess_pending": True},
        continuation=(checkpoint or {}).get("continuation"), page_size=MAX_ITEMS_PER_RUN,
    )
    for scan in page["items"]:
        try:
            _reconcile_finished_scan(repository, scan)
        except Exception as exc:
            _log("scan_completion_pending", error_type=type(exc).__name__)
    _save_discovery_cursor(repository, COMPLETION_DISCOVERY_ID, checkpoint, page["continuation"])


def _process_pending_items(repository, job, owner, processor, *, can_scan):
    processed, continuation = 0, job.get("work_continuation")
    for _page_index in range(MAX_DISCOVERY_PAGES):
        page = repository.query(
            "work_item", filters={"job_id": job["id"], "status": ["queued", "running", "retry"]},
            continuation=continuation, page_size=ENUMERATION_PAGE_SIZE,
        )
        stopped = False
        for index, candidate in enumerate(page["items"]):
            job = _assert_owned(repository, job["id"], owner)
            try:
                completed = bool(_completed_scan(repository, candidate))
            except ScreeningConflictError:
                completed = False
            if not can_scan and not completed:
                continue
            item = _claim_item(repository, job, candidate, owner, completed=completed)
            if item is None:
                continue
            scan_id = _process_item(
                repository, job, item, owner, processor, completion_only=not can_scan,
            )
            if scan_id:
                _reconcile_scan_completion(repository, scan_id)
            processed += 1
            job = _heartbeat(repository, job["id"], owner)
            if job.get("cancel_requested") or processed >= MAX_ITEMS_PER_RUN:
                stopped = True
                if index == len(page["items"]) - 1:
                    continuation = page["continuation"]
                break
        if not stopped:
            continuation = page["continuation"]
        job = _mutate_job(
            repository, job["id"], lambda current: {"work_continuation": continuation}, owner=owner,
        )
        if stopped or continuation is None:
            break
    return job


def run_scan_job(job_id, *, processor=None, repository=None, completion_only=False):
    repository = _repo(repository)
    job = _job(repository, job_id)
    can_scan = not completion_only and (processor is not None or _screening_enabled())
    claimed = _claim_job(repository, job)
    if claimed is None:
        return _job(repository, job_id)
    job, owner = claimed
    error_code = None
    try:
        _assert_migration_open()
        if job.get("cancel_requested"):
            _cancel_started_items(repository, job, owner)
        else:
            if can_scan:
                _assert_authority(job, repository=repository)
                _assert_policy_snapshot(job, repository)
                job = _reset_items(repository, job, owner)
            if not job.get("reset_pending"):
                if can_scan:
                    job = _enumerate(repository, job, owner)
                _process_pending_items(repository, job, owner, processor, can_scan=can_scan)
    except Exception as exc:
        error_code = _error_code(exc)
        _log("job_slice_stopped", job_id=job_id, error_type=type(exc).__name__)
    try:
        job = _assert_owned(repository, job_id, owner, allow_cancel=True)
        if job.get("cancel_requested") and not job.get("cancel_complete"):
            job = _cancel_started_items(repository, job, owner)
        counts = _counts(repository, job)
        status = _final_status(job, counts)
        if error_code and not job.get("cancel_requested"):
            status = "queued" if error_code == "screening_migration_frozen" else "incomplete"
        result = _mutate_job(
            repository, job_id,
            lambda current: {
                "counts": counts,
                "status": ("cancelled" if current.get("cancel_complete") else "queued") if current.get("cancel_requested") else status,
                "lease": None, "error_code": error_code, "heartbeat_at": _timestamp(),
            },
            owner=owner,
        )
        _release_admission(repository, job_id, owner)
        return result
    except ScreeningJobStopped:
        return _job(repository, job_id)


def check_due_scan_jobs_once(*, repository=None, max_jobs=2):
    """Discover queued/stale jobs across pages without loading their item arrays."""
    repository = _repo(repository)
    if type(max_jobs) is not int or not 1 <= max_jobs <= 10:
        raise ScreeningValidationError("The scheduler batch size is invalid.")
    _assert_migration_open()
    _finalize_pending_publications_once(repository)
    _reconcile_pending_scans_once(repository)
    can_scan = _screening_enabled()
    processed, continuation = [], None
    for _page_index in range(MAX_DISCOVERY_PAGES):
        page = repository.query(
            "job", filters={"status": ["queued", "running"]}, continuation=continuation,
            page_size=ENUMERATION_PAGE_SIZE,
        )
        for job in page["items"]:
            if not can_scan and not job.get("cancel_requested"):
                continue
            if job.get("lease") and not _expired(job["lease"].get("expires_at")):
                continue
            run_scan_job(job["id"], repository=repository)
            processed.append(job["id"])
            if len(processed) >= max_jobs:
                return processed
        continuation = page["continuation"]
        if continuation is None:
            break
    return processed


def remediate_review(scan_id, actor_id, etag, edits, *, repository=None, storage=None):
    from functions_approvals import resolve_content_screening_approval

    repository, storage = _repository(repository), _storage(storage)
    scan, subject, document = _authorized_scan(scan_id, actor_id, repository)
    _require_current(scan, document, etag)
    if scan.get("state") not in MUTABLE_STATES:
        raise ScreeningConflictError()
    units = _read_units(scan, subject, storage)
    candidate, _removed, _warnings = apply_edits(units, edits)
    scan = _replace_scan(
        repository, scan, state="remediating", review_decision=None,
        review_operation_id=uuid.uuid4().hex, review_operation_started_at=_timestamp(),
    )
    try:
        _mark_document(repository, subject, document, scan, "remediating")
        _audit(repository, scan, actor_id, "remediate")
        assert_subject_access(subject, actor_id, repository=repository)
        result = create_candidate_scan(
            scan_id, candidate, actor_id, repository=repository, storage=storage,
        )
    except Exception:
        _hold_failed_review(repository, scan_id, scan["review_operation_id"])
        raise
    if (
        result.get("parent_scan_id") != scan_id or result.get("review_required") is not True
        or result.get("state") in AVAILABLE_STATES
    ):
        raise ScreeningConflictError()
    resolve_content_screening_approval(scan, actor_id, "remediate")
    return get_review(result["id"], actor_id, repository=repository)


def decide_review(scan_id, actor_id, etag, action, reason, *, acknowledge_flags=False,
                  repository=None, storage=None):
    if not isinstance(action, str) or action not in {
        "approve_with_flags", "approve_clean", "reject", "delete", "retry_publication",
    }:
        raise ScreeningValidationError()
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON_CHARACTERS:
        raise ScreeningValidationError()
    if type(acknowledge_flags) is not bool:
        raise ScreeningValidationError()
    if action == "approve_with_flags" and acknowledge_flags is not True:
        raise ScreeningValidationError(code="screening_acknowledgement_required")
    from content_screening.service import get_effective_policy
    from functions_approvals import resolve_content_screening_approval

    repository = _repository(repository)
    scan, subject, document = _authorized_scan(
        scan_id, actor_id, repository, metadata_only=action == "delete",
    )
    if document is None:
        if action != "delete" or not isinstance(etag, str) or not etag or etag != scan.get("_etag"):
            raise ScreeningConflictError()
        result = delete_screened_document(scan_id, actor_id, repository=repository, storage=storage)
        resolve_content_screening_approval(result, actor_id, "delete")
        return review_summary(result)
    _require_current(scan, document, etag)
    if action == "delete":
        assert_document_deletable(document)
    retry = action == "retry_publication"
    if retry:
        if not _retryable_publication(scan) or (scan.get("review_decision") or {}).get("actor_id") != actor_id:
            raise ScreeningConflictError()
    elif scan.get("state") not in MUTABLE_STATES and not (
        action == "delete" and scan.get("state") in {"rejected", "deleting"}
    ):
        raise ScreeningConflictError()
    if action.startswith("approve") or retry:
        if not retry and scan.get("state") != "pending_review":
            raise DocumentHeldError()
        storage = _storage(storage)
        units = _read_units(scan, subject, storage)
        result = _read_result(scan, subject, storage)
        if not _complete_result(scan, units, result):
            raise DocumentHeldError()
        if hash_payload(get_effective_policy(subject, repository=repository)) != scan["policy_fingerprint"]:
            raise ScreeningConflictError()
        release_action = scan["review_decision"]["action"] if retry else action
        if release_action == "approve_clean" and (
            result["status"] != "pass" or result["findings"]
            or not scan.get("parent_scan_id") or scan.get("sanitized") is not True
        ):
            raise DocumentHeldError()
    decision = copy.deepcopy(scan["review_decision"]) if retry else {
        "scan_id": scan_id, "source_revision": subject.source_revision,
        "content_fingerprint": scan.get("content_fingerprint"),
        "policy_fingerprint": scan.get("policy_fingerprint"),
        "policy_snapshot_hash": hash_payload(scan.get("policy")),
        "actor_id": actor_id, "action": action, "reason": reason.strip(),
        "decided_at": _timestamp(), "acknowledged_flags": acknowledge_flags,
    }
    state = "rejected" if action == "reject" else "deleting" if action == "delete" else "publishing"
    scan = _replace_scan(
        repository, scan, state=state, review_decision=decision,
        review_operation_id=uuid.uuid4().hex, review_operation_started_at=_timestamp(),
    )
    try:
        _mark_document(repository, subject, document, scan, state)
        _audit(repository, scan, actor_id, action)
        assert_subject_access(subject, actor_id, repository=repository)
        if action.startswith("approve") or retry:
            result = publish_scan(scan_id, actor_id, repository=repository, storage=storage)
        elif action == "delete":
            result = delete_screened_document(scan_id, actor_id, repository=repository, storage=storage)
        else:
            result = scan
    except Exception:
        _hold_failed_review(repository, scan_id, scan["review_operation_id"])
        raise
    resolve_content_screening_approval(result, actor_id, decision["action"])
    if action == "delete":
        return review_summary(result)
    return get_review(scan_id, actor_id, repository=repository)


