# service.py
"""Revision-bound orchestration for private extraction, inspection, and release.

Application clients and document processors are resolved at the operation boundary
so importing the reusable framework does not initialize Flask or Azure resources.
"""

import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path


from content_screening import contracts as screening_contracts
from content_screening.contracts import (
    AVAILABLE_STATES,
    SCREENING_FIELD,
    DocumentHeldError,
    InspectionResult,
    ScreeningChecksRequiredError,
    ScreeningCitationsRequiredError,
    ScreeningConfigurationError,
    ScreeningConflictError,
    ScreeningError,
    ScreeningNotRequiredError,
    ScreeningPolicyRequiredError,
    ScreeningValidationError,
    Subject,
    content_fingerprint,
    hash_payload,
    is_generated_screening_exempt,
    subject_from_document,
)
# One clock for the scan, the job lease and the composer that runs them (import layering part C).
from content_screening.job_fence import _now, _timestamp
from content_screening.policies import compose_policy, default_policy, policy_is_active


LEASE_SECONDS = 1800
TERMINAL_SCAN_STATES = frozenset({"cleared", "approved_with_flags", "rejected", "deleted"})


def _repository(repository=None):
    if repository is not None:
        return repository
    # Resolve configured infrastructure only for an application operation.
    from content_screening.repository import get_repository

    return get_repository()


def _storage(storage=None):
    if storage is not None:
        return storage
    from content_screening.storage import ScreeningStorage

    return ScreeningStorage()


def _settings(settings=None):
    if settings is not None:
        return settings
    from functions_settings import get_settings

    return get_settings()


def _log(code, *, document_id=None, scan_id=None, error_type=None, level=logging.INFO):
    from functions_appinsights import log_event

    log_event(
        f"[CONTENT_SCREENING] {code}",
        extra={"document_id": document_id, "scan_id": scan_id, "error_type": error_type},
        level=level,
    )


def _read_scan(repository, scan_id):
    scan = repository.get_scan(scan_id)
    if not scan:
        raise ScreeningValidationError("The content scan was not found.", code="screening_not_found")
    return scan


def _save_scan(repository, scan, **updates):
    if not scan.get("_etag"):
        raise ScreeningConflictError()
    return repository.replace({**scan, **updates, "updated_at": _timestamp()}, scan["_etag"])


def initialize_screening_policy(*, repository=None):
    """Create the first empty baseline without overwriting a concurrent policy."""
    repository = _repository(repository)
    baseline = repository.get_policy("global", "global")
    if baseline is not None:
        return baseline
    policy = {**default_policy(), "enabled": True}
    try:
        return repository.save_policy("global", "global", policy, "system-content-screening")
    except ScreeningConflictError:
        baseline = repository.get_policy("global", "global")
        if baseline is None:
            raise
        return baseline


def get_effective_policy(subject, *, repository=None, require_active=True):
    repository = _repository(repository)
    baseline = repository.get_policy("global", "global")
    if baseline is None:
        raise ScreeningPolicyRequiredError()
    workspace = repository.get_policy(subject.scope_type, subject.scope_id)
    policy = compose_policy(
        baseline["policy"],
        workspace["policy"] if workspace else None,
    )
    if require_active and not policy_is_active(policy):
        raise ScreeningChecksRequiredError()
    return policy


def document_requires_screening(document, settings=None, *, repository=None):
    """Persisted enrollment always wins over the absence of checks for new uploads.

    A generated document carries a server-written exemption and is never enrolled.
    """
    if not isinstance(document, dict):
        raise ScreeningValidationError("The document metadata is unavailable.")
    if not screening_contracts.screening_active():
        # Withheld: nothing is enrolled, and a marker left from before the
        # release cleanup is not an enrollment.
        return False
    if SCREENING_FIELD in document:
        return True
    if is_generated_screening_exempt(document):
        return False
    settings = _settings(settings)
    if (
        settings.get("enable_content_screening") is not True
        or settings.get("enable_content_screening_workspace_uploads", True) is not True
    ):
        return False
    return policy_is_active(get_effective_policy(
        subject_from_document(document), repository=repository, require_active=False,
    ))


def validate_screening_configuration(settings=None, *, repository=None, check_storage=False,
                                     proposed_settings=False, allow_missing_policy=False,
                                     document_operation=True):
    settings = _settings(settings)
    if settings.get("enable_content_screening") is not True:
        return
    if document_operation and settings.get("enable_enhanced_citations") is not True:
        raise ScreeningCitationsRequiredError()

    repository = _repository(repository)
    baseline = repository.get_policy("global", "global")
    if baseline is None and not allow_missing_policy:
        raise ScreeningPolicyRequiredError()
    # Settings preflight may precede first activation; the write initializes the policy.
    effective = compose_policy(baseline["policy"] if baseline else default_policy())
    if effective.get("ai_checks"):
        from content_screening.model import validate_model_bindings

        validate_model_bindings(effective, settings=settings if proposed_settings is True else None)
    if check_storage:
        from config import build_enhanced_citations_blob_service_client
        from content_screening.storage import ScreeningStorage

        storage = ScreeningStorage(client=build_enhanced_citations_blob_service_client(settings))
        storage.validate_connection()


def initial_document_marker(document, settings=None):
    if not screening_contracts.screening_active():
        return None
    if not document_requires_screening(document, settings):
        return None
    subject = subject_from_document(document)
    return {
        "schema_version": 1, "state": "pending_scan", "source_revision": subject.source_revision,
        "scan_id": uuid.uuid4().hex, "content_fingerprint": None,
        "finding_count": 0, "review_required": False, "generation": 1,
        "origin_upload": True,
        "updated_at": _timestamp(),
    }


def _marker_for_scan(document, scan, state, **extra):
    previous = document.get(SCREENING_FIELD, {})
    if not isinstance(previous, dict):
        raise ScreeningConflictError()
    return {
        **previous,
        "schema_version": 1,
        "state": state,
        "source_revision": scan["subject"]["source_revision"],
        "scan_id": scan["id"],
        "content_fingerprint": scan.get("content_fingerprint"),
        "policy_fingerprint": scan["policy_fingerprint"],
        "review_required": bool(scan.get("review_required") or previous.get("review_required")),
        "review_id": scan["id"] if scan.get("review_required") or previous.get("review_required") else None,
        "finding_count": scan.get("finding_count", 0),
        "updated_at": _timestamp(),
        **extra,
    }


def _set_document_state(repository, scan, state, **updates):
    subject = Subject.from_dict(scan["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD)
    if not isinstance(marker, dict) or marker.get("scan_id") != scan["id"]:
        raise ScreeningConflictError()
    if marker.get("state") in {"deleting", "deleted", "rejected"} and state != marker["state"]:
        raise ScreeningConflictError("The document can no longer transition through this scan.")
    return repository.update_document(
        subject,
        {**updates, SCREENING_FIELD: _marker_for_scan(document, scan, state)},
        etag=document["_etag"],
    )


def begin_scan(subject, actor_id, *, repository=None, storage=None, job_id=None, scan_id=None,
               expected_document_etag=None, parent_scan_id=None):
    repository = _repository(repository)
    document = repository.read_document(subject)
    if SCREENING_FIELD not in document and is_generated_screening_exempt(document):
        raise ScreeningNotRequiredError()
    settings = _settings()
    if settings.get("enable_content_screening") is not True:
        raise ScreeningConfigurationError("Enable content screening before rescanning inspected content.")
    validate_screening_configuration(settings, repository=repository)
    policy = get_effective_policy(subject, repository=repository)
    marker = document.get(SCREENING_FIELD, {})
    if not isinstance(marker, dict):
        raise ScreeningConflictError()
    if marker.get("state") in {"deleting", "deleted", "rejected"}:
        raise DocumentHeldError("This document is no longer eligible for scanning.")
    if expected_document_etag is not None and (
        document.get("_etag") != expected_document_etag or marker.get("scan_id") != parent_scan_id
    ):
        raise ScreeningConflictError()
    scan_id = scan_id or uuid.uuid4().hex
    existing = repository.get_scan(scan_id)
    if existing:
        if (
            existing.get("subject") != subject.to_dict()
            or existing.get("actor_id") != actor_id
            or existing.get("policy_fingerprint") != hash_payload(policy)
        ):
            raise ScreeningConflictError()
        if marker.get("scan_id") == scan_id:
            return existing
        if (
            existing.get("state") != "pending_scan"
            or existing.get("admission_etag") != document.get("_etag")
            or existing.get("previous_marker", {}) != marker
        ):
            raise ScreeningConflictError()
        repository.update_document(subject, {
            SCREENING_FIELD: _marker_for_scan(
                document, existing, "pending_scan",
                generation=int(marker.get("generation", 0)) + 1,
            ),
            "status": "Content screening pending", "percentage_complete": 0,
        }, etag=document["_etag"])
        return existing

    scan = repository.create({
        "id": scan_id, "partition_key": scan_id, "kind": "scan",
        "scope_key": subject.scope_key, "scope_type": subject.scope_type,
        "scope_id": subject.scope_id, "document_id": subject.document_id,
        "subject": subject.to_dict(), "actor_id": actor_id, "job_id": job_id,
        "state": "pending_scan", "policy": policy, "policy_fingerprint": hash_payload(policy),
        "review_required": bool(
            marker.get("review_required") or marker.get("finding_count")
            or marker.get("state") in {"pending_review", "remediating"}
        ),
        "finding_count": marker.get("finding_count", 0),
        "metadata_generated": bool(marker.get("metadata_generated")),
        "trigger": "rescan",
        "content_fingerprint": None,
        "units_ref": None, "result_ref": None, "source_ref": None,
        "original_file_name": document.get("file_name") or "document",
        "previous_marker": marker,
        "admission_etag": document["_etag"],
        "previous_blob": {
            "container": document.get("blob_container"),
            "path": document.get("archived_blob_path") if document.get("is_current_version") is False else document.get("blob_path"),
        },
        "created_at": _timestamp(), "updated_at": _timestamp(),
    })
    repository.update_document(
        subject,
        {
            SCREENING_FIELD: _marker_for_scan(
                document, scan, "pending_scan",
                generation=int(marker.get("generation", 0)) + 1,
            ),
            "status": "Content screening pending", "percentage_complete": 0,
        },
        etag=document["_etag"],
    )
    if document.get("num_chunks") or document.get("number_of_pages"):
        from functions_document_revisions import set_document_chunk_visibility

        set_document_chunk_visibility(document, active=False)
    _log("scan_held", document_id=subject.document_id, scan_id=scan_id)
    return scan


def _claim_scan(repository, scan):
    lease = scan.get("lease") or {}
    if not isinstance(lease, dict):
        raise ScreeningConflictError()
    if lease.get("expires_at"):
        try:
            expires = datetime.fromisoformat(lease["expires_at"])
        except (TypeError, ValueError) as error:
            raise ScreeningConflictError() from error
        if expires.tzinfo is None:
            raise ScreeningConflictError()
        if expires > _now():
            raise ScreeningConflictError("This document is already being inspected.", code="screening_busy")
    owner = uuid.uuid4().hex
    scan = _save_scan(repository, scan, lease={
        "owner": owner, "expires_at": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(),
    })
    return scan, owner


def _renew_scan(repository, scan_id, owner):
    scan = _read_scan(repository, scan_id)
    if (scan.get("lease") or {}).get("owner") != owner:
        raise ScreeningConflictError()
    return _save_scan(repository, scan, lease={
        "owner": owner, "expires_at": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(),
    })


def _release_lease(repository, scan_id, owner):
    scan = _read_scan(repository, scan_id)
    if (scan.get("lease") or {}).get("owner") == owner:
        return _save_scan(repository, scan, lease=None)
    raise ScreeningConflictError()


def _record_failure(repository, scan_id, code, *, owner=None, retry_publication=False):
    scan = _read_scan(repository, scan_id)
    if (
        scan.get("state") in TERMINAL_SCAN_STATES | {"deleting"}
        or owner is not None and (scan.get("lease") or {}).get("owner") != owner
    ):
        _log("stale_failure_ignored", scan_id=scan_id, error_type=code, level=logging.WARNING)
        return scan
    subject = Subject.from_dict(scan["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") != scan_id or marker.get("state") in {"deleting", "deleted", "rejected"}:
        _log("superseded_failure_ignored", scan_id=scan_id, error_type=code, level=logging.WARNING)
        return scan
    state = "publishing" if retry_publication else "scan_error"
    lease = (
        {"owner": owner, "expires_at": (_now() - timedelta(seconds=1)).isoformat()}
        if retry_publication else None
    )
    scan = _save_scan(repository, scan, state=state, error_code=code, lease=lease)
    _set_document_state(
        repository, scan, state,
        status="Reviewed content publication needs a retry" if retry_publication else "Content screening failed; retry is required",
    )
    _log("scan_failed", scan_id=scan_id, document_id=scan["document_id"], error_type=code, level=logging.ERROR)
    return scan


def _job_progress(repository, subject, checkpoint=None):
    from content_screening.job_fence import (
        PROCESSOR_CONTEXT,
        ScreeningJobStopped,
        assert_scan_job_active,
        checkpoint_scan_job_item,
    )

    context = PROCESSOR_CONTEXT.get()
    if context is None:
        return True
    try:
        assert_scan_job_active(context["job_id"], subject, repository=repository)
        if checkpoint is not None:
            checkpoint_scan_job_item(context["job_id"], subject, checkpoint, repository=repository)
    except ScreeningJobStopped:
        return False
    return True


def _validate_result(result, units, policy):
    if not isinstance(result, InspectionResult):
        raise ScreeningError(code="screening_invalid_result")
    if result.content_fingerprint != content_fingerprint(units) or result.policy_fingerprint != hash_payload(policy):
        raise ScreeningConflictError()
    if result.status not in {"pass", "findings", "incomplete", "error"}:
        raise ScreeningError(code="screening_invalid_result")
    if result.status == "pass" and result.findings:
        raise ScreeningError(code="screening_invalid_result")
    if result.units_total != len(units) or not result.detectors:
        raise ScreeningError(code="screening_incomplete_coverage")
    if result.status in {"pass", "findings"}:
        for detector in result.detectors:
            if (
                detector.get("status") not in {"pass", "findings"}
                or detector.get("error_code")
                or detector.get("required_units", 0) <= 0
                or detector.get("completed_units") != detector.get("required_units")
                or detector.get("completed_windows") != detector.get("required_windows")
            ):
                raise ScreeningError(code="screening_incomplete_coverage")


def _validate_release(scan, actor_id, repository):
    scan_id = scan["id"]
    subject = Subject.from_dict(scan["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") != scan_id:
        raise ScreeningConflictError()
    if (
        scan.get("state") not in {"ready_to_publish", "pending_review", "publishing"}
        or not scan.get("coverage_complete")
        or scan.get("result_status") not in {"pass", "findings"}
    ):
        raise DocumentHeldError()
    current_policy = get_effective_policy(subject, repository=repository)
    if (
        hash_payload(current_policy) != scan["policy_fingerprint"]
        or hash_payload(scan["policy"]) != scan["policy_fingerprint"]
    ):
        raise ScreeningConflictError("The screening policy changed. Rescan before approval.")
    decision = scan.get("review_decision") or {}
    if (
        decision or scan.get("review_required") or marker.get("review_required")
        or scan.get("finding_count") or scan.get("state") == "pending_review"
    ):
        if (
            decision.get("action") not in {"approve_with_flags", "approve_clean"}
            or decision.get("actor_id") != actor_id
            or decision.get("content_fingerprint") != scan.get("content_fingerprint")
            or decision.get("policy_fingerprint") != scan["policy_fingerprint"]
            or decision.get("policy_snapshot_hash") != hash_payload(scan["policy"])
            or decision.get("scan_id") != scan_id
            or decision.get("source_revision") != subject.source_revision
            or not str(decision.get("reason", "")).strip()
            or not decision.get("decided_at")
            or decision.get("action") == "approve_with_flags" and decision.get("acknowledged_flags") is not True
        ):
            raise DocumentHeldError()
        if decision["action"] == "approve_clean" and scan.get("finding_count"):
            raise DocumentHeldError("Resolve the remaining findings or approve with flags.")
        from content_screening.permissions import assert_subject_access

        assert_subject_access(subject, actor_id, repository=repository, review=True)
    return decision


def finalize_publication_checkpoint(scan_id, *, repository=None):
    """Finish only a proven release whose final document write already committed."""
    repository = _repository(repository)
    scan = _read_scan(repository, scan_id)
    if scan.get("state") != "publishing":
        return None
    lease = scan.get("lease") or {}
    try:
        expires = datetime.fromisoformat(lease["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if expires.tzinfo is None or expires > _now():
        return None
    subject = Subject.from_dict(scan["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if marker.get("scan_id") != scan_id or marker.get("state") not in AVAILABLE_STATES:
        return None
    actor_id = (scan.get("review_decision") or {}).get("actor_id") or scan["actor_id"]
    decision = _validate_release(scan, actor_id, repository)
    publication = scan.get("publication")
    expected_state = "approved_with_flags" if decision.get("action") == "approve_with_flags" or scan.get("finding_count") else "cleared"
    if (
        not isinstance(publication, dict) or marker.get("state") != expected_state
        or marker.get("review_required") is True
        or marker.get("source_revision") != subject.source_revision
        or marker.get("content_fingerprint") != scan.get("content_fingerprint")
        or marker.get("policy_fingerprint") != scan.get("policy_fingerprint")
        or marker.get("canonical_ref") != scan.get("units_ref")
        or marker.get("active_blob") != publication.get("active_blob")
        or publication.get("content_fingerprint") != scan.get("content_fingerprint")
    ):
        raise ScreeningConflictError()
    job_id = marker.get("job_id") or scan.get("job_id")
    if job_id and not decision:
        job = repository.get(job_id, job_id)
        if not job or job.get("cancel_requested") or job.get("status") == "cancelled":
            raise ScreeningConflictError("The scan job was cancelled before release completed.")
    scan, owner = _claim_scan(repository, scan)
    scan = _save_scan(
        repository, scan, state=expected_state, lease=None,
        published_at=scan.get("published_at") or _timestamp(), postprocess_pending=True,
    )
    current = repository.read_document(subject)
    if current.get(SCREENING_FIELD) != marker:
        raise ScreeningConflictError()
    _log("publication_checkpoint_finalized", scan_id=scan_id, document_id=subject.document_id)
    return scan


def validate_screened_metadata_update(document, updates):
    """Metadata edits apply directly; a screened file keeps the source format it was inspected as."""
    if (
        screening_contracts.screening_active() and SCREENING_FIELD in document and updates.get("file_name") is not None
        and Path(str(updates["file_name"])).suffix.lower() != Path(str(document.get("file_name") or "")).suffix.lower()
    ):
        raise ScreeningValidationError("Renaming a screened file cannot change its source format.")


def prepare_document_deletion(document, actor_id, *, repository=None, storage=None):
    """Revoke a screened document before removing private evidence and originals.

    The Excel native inventory shares the private artifact storage, so its
    revision is still removed while screening is withheld.
    """
    if not screening_contracts.screening_active() or SCREENING_FIELD not in document:
        if (
            "excel_native_inventory" in document
            or str(document.get("file_name") or "").lower().endswith((".xlsx", ".xlsm", ".xls"))
        ):
            _storage(storage).delete_revision(subject_from_document(document))
        return
    repository = _repository(repository)
    subject = subject_from_document(document)
    current = repository.read_document(subject)
    marker = current.get(SCREENING_FIELD)
    marker = marker if isinstance(marker, dict) else {}
    repository.update_document(subject, {
        SCREENING_FIELD: {
            **marker, "state": "deleting", "source_revision": subject.source_revision,
            "updated_at": _timestamp(),
        },
        "status": "Deleting screened document",
    }, etag=current["_etag"])
    continuation = None
    while True:
        page = repository.query(
            "scan", subject.scope_key, filters={"document_id": subject.document_id},
            continuation=continuation, page_size=100,
        )
        for scan in page["items"]:
            if scan.get("subject") != subject.to_dict():
                continue
            _save_scan(
                repository, scan, state="deleting", units_ref=None, result_ref=None,
                source_ref=None, review_decision=None, lease=None, deleted_by=actor_id,
                policy={}, previous_marker={}, original_file_name=None,
                deletion_started_at=scan.get("deletion_started_at") or _timestamp(),
            )
        continuation = page.get("continuation")
        if not continuation:
            break
    continuation = None
    while True:
        page = repository.query(
            "model_window", subject.scope_key, filters={"document_id": subject.document_id},
            continuation=continuation, page_size=100,
        )
        for window in page["items"]:
            if window.get("subject") == subject.to_dict():
                repository.replace({
                    **window, "result_ref": None, "payload_fingerprint": None,
                    "state": "deleted", "deleted_at": _timestamp(),
                }, window["_etag"])
        continuation = page.get("continuation")
        if not continuation:
            break
    storage = _storage(storage)
    storage.delete_revision(subject)


