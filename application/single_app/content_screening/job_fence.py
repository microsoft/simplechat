# job_fence.py
"""The lease fence of a content screening scan job.

A job's runner and the screening repository both check that the job still holds its item before they
write: the repository fences the release write of a document, so this module sits below it and takes
the repository from its caller.
"""

import importlib
import re
from contextvars import ContextVar
from datetime import datetime, timezone

from content_screening.contracts import (
    hash_payload,
    normalize_identifier,
    SCOPE_TYPES,
    ScreeningConflictError,
    ScreeningValidationError,
    Subject,
)
from content_screening.permissions import assert_scope_access, ScreeningPermissionError


RUNNER_ADMISSION_ID = "screening-runner-admission"


PROCESSOR_CONTEXT = ContextVar("content_screening_job_processor", default=None)


class ScreeningJobStopped(ScreeningConflictError):
    code = "screening_job_stopped"


def _now():
    return datetime.now(timezone.utc)


def _timestamp():
    return _now().isoformat()


def _expired(value):
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return parsed.tzinfo is None or parsed <= _now()
    except (TypeError, ValueError):
        return True


def _authorize_scope(actor_id, scope_type, scope_id, *, admin_authorized=False):
    if not isinstance(scope_type, str) or scope_type not in SCOPE_TYPES:
        raise ScreeningValidationError("The screening scope is invalid.")
    if admin_authorized:
        return
    assert_scope_access(actor_id, scope_type, scope_id)


def _authorize_selection(actor_id, selection, *, admin_authorized=False):
    if selection.get("all_workspaces"):
        if not admin_authorized:
            raise ScreeningPermissionError()
        return
    _authorize_scope(actor_id, selection["scope_type"], selection["scope_id"], admin_authorized=admin_authorized)


def _assert_policy_snapshot(job, repository):
    baseline = repository.get_policy("global", "global")
    fingerprint = baseline.get("policy_fingerprint") or hash_payload(baseline["policy"]) if baseline else None
    if fingerprint != job["policy_snapshot"].get("baseline"):
        raise ScreeningConflictError(code="screening_job_policy_changed")
    selection = job["selection"]
    if not selection.get("all_workspaces"):
        workspace = repository.get_policy(selection["scope_type"], selection["scope_id"])
        fingerprint = workspace.get("policy_fingerprint") or hash_payload(workspace["policy"]) if workspace else None
        if fingerprint != job["policy_snapshot"].get("workspace"):
            raise ScreeningConflictError(code="screening_job_policy_changed")


def _assert_migration_open():
    configuration = importlib.import_module("config")
    fence = importlib.import_module("functions_data_management_search_write_fence")
    if not fence.inspect_data_management_search_write_gate(configuration.cosmos_settings_container)["available"]:
        raise ScreeningJobStopped(code="screening_migration_frozen")


def _job(repository, job_id):
    job_id = normalize_identifier(job_id, "job")
    job = repository.get(job_id, job_id)
    if not job or job.get("kind") != "job":
        raise ScreeningValidationError("The scan job was not found.", code="screening_not_found")
    return job


def _replace(repository, record, **updates):
    return repository.replace({**record, **updates, "updated_at": _timestamp()}, record.get("_etag"))


def _item_id(job_id, subject):
    return f"item-{hash_payload([job_id, subject.key])}"


def _source_fingerprint(document):
    return hash_payload({
        key: document.get(key) for key in (
            "id", "version", "file_name", "blob_container", "blob_path", "archived_blob_path",
            "blob_etag", "source_etag", "file_size",
        )
    })


def _job_administrator(job):
    grant = job.get("authorization") or {}
    return grant.get("kind") == "admin" and grant.get("actor_id") == job.get("actor_id") and bool(grant.get("issued_at"))


def _assert_authority(job, subject=None, *, repository):
    if job.get("ingestion_scan_id"):
        # An upload adapter has already enrolled this exact scan. Background
        # ingestion is a system gate, not a grant of management/review rights.
        scan = repository.get_scan(job["ingestion_scan_id"])
        if not scan or scan.get("actor_id") != job["actor_id"]:
            raise ScreeningPermissionError()
        enrolled = Subject.from_dict(scan["subject"])
        selection = job["selection"]
        if (
            enrolled.scope_type != selection.get("scope_type")
            or enrolled.scope_id != selection.get("scope_id")
            or selection.get("document_ids") != [enrolled.document_id]
            or (subject is not None and subject != enrolled)
        ):
            raise ScreeningPermissionError()
        repository.read_document(enrolled)
        return
    else:
        administrator = _job_administrator(job)
    _authorize_selection(job["actor_id"], job["selection"], admin_authorized=administrator)
    if subject is not None:
        selection = job["selection"]
        if not selection.get("all_workspaces") and (
            subject.scope_type != selection["scope_type"] or subject.scope_id != selection["scope_id"]
            or ("document_ids" in selection and subject.document_id not in selection["document_ids"])
        ):
            raise ScreeningConflictError()
        _authorize_scope(job["actor_id"], subject.scope_type, subject.scope_id, admin_authorized=administrator)


def assert_scan_job_active(job_id, subject=None, *, repository):
    """Fence scanner side effects against cancellation, policy changes, and lease loss."""
    context = PROCESSOR_CONTEXT.get()
    repository = repository or (context or {}).get("repository")
    job = _job(repository, job_id)
    lease = job.get("lease") or {}
    if (
        job.get("cancel_requested") or job.get("status") != "running" or _expired(lease.get("expires_at"))
        or (context and (context["job_id"] != job_id or lease.get("owner") != context["owner"]))
    ):
        raise ScreeningJobStopped()
    if lease.get("admitted"):
        _assert_admission(repository, job_id, lease["owner"])
    if subject is not None:
        subject = subject if isinstance(subject, Subject) else Subject.from_dict(subject)
    _assert_authority(job, subject, repository=repository)
    _assert_policy_snapshot(job, repository)
    _assert_migration_open()
    return job


def checkpoint_scan_job_item(job_id, subject, checkpoint, *, repository):
    """Persist bounded unit/window progress only for the active leased processor."""
    context = PROCESSOR_CONTEXT.get()
    if not context or context["job_id"] != job_id:
        raise ScreeningJobStopped()
    repository = repository if repository is not None else context["repository"]
    subject = subject if isinstance(subject, Subject) else Subject.from_dict(subject)
    allowed_counts = {"units_total", "units_completed", "windows_total", "windows_completed"}
    fingerprint_fields = {
        "last_unit_hash", "content_fingerprint", "policy_fingerprint", "publication_source_fingerprint",
    }
    allowed_fields = allowed_counts | {"stage"} | fingerprint_fields
    if not isinstance(checkpoint, dict) or set(checkpoint) - allowed_fields:
        raise ScreeningValidationError("The scan checkpoint is invalid.")
    for key, value in checkpoint.items():
        if key in allowed_counts and (type(value) is not int or not 0 <= value <= 1000000000):
            raise ScreeningValidationError("The scan checkpoint count is invalid.")
        if key in fingerprint_fields and (
            not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
        ):
            raise ScreeningValidationError("The scan checkpoint fingerprint is invalid.")
    if "stage" in checkpoint and checkpoint["stage"] not in {"held", "extracting", "scanning", "publishing"}:
        raise ScreeningValidationError("The scan checkpoint stage is invalid.")
    for prefix in ("units", "windows"):
        if checkpoint.get(f"{prefix}_completed", 0) > checkpoint.get(f"{prefix}_total", 1000000000):
            raise ScreeningValidationError("The scan checkpoint coverage is invalid.")
    for _attempt in range(5):
        assert_scan_job_active(job_id, subject, repository=repository)
        item = repository.get(_item_id(job_id, subject), job_id)
        if not item or (item.get("lease") or {}).get("owner") != context["owner"]:
            raise ScreeningJobStopped()
        try:
            return _replace(repository, item, checkpoint={**item.get("checkpoint", {}), **checkpoint})
        except ScreeningConflictError:
            continue
    raise ScreeningJobStopped()


def _assert_admission(repository, job_id, owner):
    record = repository.get(RUNNER_ADMISSION_ID, RUNNER_ADMISSION_ID)
    if not record or not any(
        slot.get("job_id") == job_id and slot.get("owner") == owner and not _expired(slot.get("expires_at"))
        for slot in record.get("slots", [])
    ):
        raise ScreeningJobStopped()
