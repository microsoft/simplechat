# jobs.py
"""Durable, paged workspace scans with per-document holds and fenced leases.

Futures are not job state. A scheduler invocation performs a bounded slice and
leaves enumeration, retries, cancellation, and work-item outcomes in Cosmos.
Application authorization, logging, and scanning dependencies load on demand.
"""

import copy
import logging
import re
import threading
import uuid
from datetime import timedelta

from content_screening.contracts import (
    AVAILABLE_STATES,
    SCREENING_FIELD,
    SCOPE_TYPES,
    ScreeningConflictError,
    ScreeningError,
    ScreeningValidationError,
    Subject,
    document_is_available,
    hash_payload,
    normalize_identifier,
    subject_from_document,
)
from content_screening.repository import MAX_DOCUMENT_SELECTION, get_repository
from content_screening.job_fence import (
    _assert_admission,
    _assert_authority,
    _authorize_selection,
    _expired,
    _item_id,
    _job,
    _now,
    _replace,
    _source_fingerprint,
    _timestamp,
    RUNNER_ADMISSION_ID,
    ScreeningJobStopped,
)
from content_screening.permissions import ScreeningPermissionError


LEASE_SECONDS = 300
HEARTBEAT_SECONDS = 30
MAX_ATTEMPTS = 3
ENUMERATION_PAGE_SIZE = 50
MAX_ENUMERATION_PAGES = 2
MAX_ITEMS_PER_RUN = 25
MAX_DISCOVERY_PAGES = 20
MAX_CONCURRENT_JOBS = 2
COMPLETION_DISCOVERY_ID = "screening-completion-discovery"
PUBLICATION_DISCOVERY_ID = "screening-publication-discovery"
COMPLETED_SCAN_STATES = AVAILABLE_STATES | {"pending_review"}
SCOPE_ORDER = ("personal", "group", "public")
ITEM_STATUSES = ("queued", "running", "retry", "completed", "findings", "incomplete", "failed", "skipped")
FINISHED_JOB_STATUSES = frozenset({"completed", "completed_with_findings", "incomplete", "failed", "cancelled"})


class _ScanLeaseBusy(ScreeningConflictError):
    code = "screening_busy"

    def __init__(self, expires_at):
        super().__init__("The active content scan has not released its lease.")
        self.expires_at = expires_at


def _log(code, *, job_id=None, error_type=None):
    # Logging configuration may import application settings; defer until use.
    from functions_appinsights import log_event

    log_event(
        f"[CONTENT_SCREENING] {code}",
        extra={"job_id": job_id, "error_type": error_type},
        level=logging.WARNING if error_type else logging.INFO,
        debug_only=not bool(error_type),
    )


def _repo(repository):
    return repository if repository is not None else get_repository()


def _actor(actor_id):
    return normalize_identifier(actor_id, "actor")


def _verified_admin(actor_id, requested=False):
    if requested is not True:
        return False
    # Request claims are server-authenticated; a JSON is_admin flag is not.
    from flask import has_request_context, session

    if not has_request_context():
        raise ScreeningPermissionError()
    user = session.get("user") or {}
    identity = user.get("oid") or user.get("id") or user.get("user_id")
    if identity != actor_id or "Admin" not in (user.get("roles") or []):
        raise ScreeningPermissionError()
    return True


def _selection(value):
    if not isinstance(value, dict) or set(value) - {"scope_type", "scope_id", "document_ids", "all_workspaces"}:
        raise ScreeningValidationError("The scan selection is invalid.")
    if value.get("all_workspaces") is True:
        if any(value.get(key) is not None for key in ("scope_type", "scope_id", "document_ids")):
            raise ScreeningValidationError("An all-workspaces scan cannot contain a second selection.")
        return {"all_workspaces": True}
    if value.get("all_workspaces") is not None and type(value["all_workspaces"]) is not bool:
        raise ScreeningValidationError("The all-workspaces selection is invalid.")
    scope_type = value.get("scope_type")
    if not isinstance(scope_type, str) or scope_type not in SCOPE_TYPES:
        raise ScreeningValidationError("The screening scope is invalid.")
    result = {"scope_type": scope_type, "scope_id": normalize_identifier(value.get("scope_id"), "scope")}
    if "document_ids" in value:
        ids = value["document_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_DOCUMENT_SELECTION:
            raise ScreeningValidationError("The document selection is invalid.")
        result["document_ids"] = sorted({normalize_identifier(item, "document") for item in ids})
    return result


def _mutate_job(repository, job_id, mutation, *, owner=None):
    for _attempt in range(5):
        job = _job(repository, job_id)
        if owner is not None and (
            (job.get("lease") or {}).get("owner") != owner
            or _expired((job.get("lease") or {}).get("expires_at"))
        ):
            raise ScreeningJobStopped()
        updates = mutation(copy.deepcopy(job))
        if updates is None:
            return job
        try:
            return _replace(repository, job, **updates)
        except ScreeningConflictError:
            continue
    raise ScreeningJobStopped()


def _new_job(actor_id, selection, admin_authorized, policy_snapshot, *, job_id=None):
    timestamp = _timestamp()
    return {
        "id": job_id or f"job-{uuid.uuid4().hex}", "kind": "job",
        "scope_key": "global:all" if selection.get("all_workspaces") else f"{selection['scope_type']}:{selection['scope_id']}",
        "scope_type": selection.get("scope_type", "global"), "scope_id": selection.get("scope_id", "all"),
        "actor_id": actor_id, "selection": selection, "policy_snapshot": policy_snapshot,
        # Only create_scan_job mints this grant from verified request claims.
        "authorization": {"actor_id": actor_id, "kind": "admin" if admin_authorized else "scope", "issued_at": timestamp},
        "status": "queued", "cancel_requested": False, "lease": None,
        "enumeration": {
            "scope_index": 0, "continuation": None, "complete": False, "pages": 0,
            "unresolved_ids": list(selection.get("document_ids", [])),
        },
        "resume_generation": 0, "reset_pending": False,
        "counts": {**{status: 0 for status in ITEM_STATUSES}, "total": 0},
        "created_at": timestamp, "updated_at": timestamp,
    }


def _authorize_job(job, actor_id, *, administrator=False):
    _authorize_selection(actor_id, job["selection"], admin_authorized=administrator)


def get_scan_job(job_id, actor_id, *, is_admin=False, repository=None):
    repository, actor_id = _repo(repository), _actor(actor_id)
    job = _job(repository, job_id)
    _authorize_job(job, actor_id, administrator=_verified_admin(actor_id, is_admin))
    return job


def list_scan_jobs(actor_id, *, scope_type=None, scope_id=None, is_admin=False, continuation=None, page_size=50, repository=None):
    repository, actor_id = _repo(repository), _actor(actor_id)
    administrator = _verified_admin(actor_id, is_admin)
    scope_key, filters = None, {}
    if scope_type is not None or scope_id is not None:
        selection = _selection({"scope_type": scope_type, "scope_id": scope_id})
        _authorize_selection(actor_id, selection, admin_authorized=administrator)
        scope_key = f"{selection['scope_type']}:{selection['scope_id']}"
    elif not administrator:
        filters["actor_id"] = actor_id
    page = repository.query("job", scope_key, filters=filters, continuation=continuation, page_size=page_size)
    visible = []
    for job in page["items"]:
        try:
            _authorize_job(job, actor_id, administrator=administrator)
        except (PermissionError, LookupError):
            continue
        visible.append(job)
    return {"items": visible, "continuation": page["continuation"]}


def scan_id_for_job(job_id, subject):
    return hash_payload(["job-scan", job_id, subject.key])


def _new_item(job, subject, *, scan_id=None, document=None):
    return {
        "id": _item_id(job["id"], subject), "partition_key": job["id"],
        "kind": "work_item", "job_id": job["id"], "subject": subject.to_dict(),
        "actor_id": job["actor_id"], "scan_id": scan_id or scan_id_for_job(job["id"], subject),
        "status": "queued", "attempts": 0, "lease": None,
        "resume_generation": job.get("resume_generation", 0),
        "checkpoint": {"stage": "queued"}, "started": False,
        "source_fingerprint": _source_fingerprint(document) if document is not None else None,
        "finding_count": 0,
    }


def _create_item(repository, job, subject, *, scan_id=None, document=None):
    record = _new_item(job, subject, scan_id=scan_id, document=document)
    try:
        return repository.create(record)
    except ScreeningConflictError:
        existing = repository.get(record["id"], job["id"])
        if (
            not existing or existing.get("subject") != subject.to_dict()
            or existing.get("job_id") != job["id"] or existing.get("scan_id") != record["scan_id"]
        ):
            raise
        return existing


def _verify_ingestion_job(job, subject, scan_id, actor_id):
    if (
        job.get("kind") != "job" or job.get("actor_id") != actor_id
        or job.get("ingestion_scan_id") != scan_id
        or job.get("selection") != {
            "scope_type": subject.scope_type, "scope_id": subject.scope_id,
            "document_ids": [subject.document_id],
        }
    ):
        raise ScreeningConflictError("The queued scan does not match this enrollment.")


def enqueue_document_scan(subject, actor_id, *, scan_id=None, repository=None):
    """Idempotently enroll an already-authorized ingestion/reprocessing scan.

    Internal upload/reprocessing adapters must stage and authorize the exact scan
    before calling this helper. It never grants workspace or evidence access,
    and must not be exposed as an alternative to role-checked create_scan_job.
    """
    repository, actor_id = _repo(repository), _actor(actor_id)
    subject = subject if isinstance(subject, Subject) else Subject.from_dict(subject)
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    scan_id = scan_id or marker.get("scan_id")
    scan = repository.get_scan(scan_id) if scan_id else None
    if (
        not scan or scan.get("subject") != subject.to_dict() or scan.get("actor_id") != actor_id
        or marker.get("scan_id") != scan_id
    ):
        raise ScreeningConflictError("Only the active authorized scan can be queued.")
    job_id = f"job-{hash_payload([subject.key, scan_id])}"
    existing = repository.get(job_id, job_id)
    if existing:
        _verify_ingestion_job(existing, subject, scan_id, actor_id)
        _create_item(repository, existing, subject, scan_id=scan_id, document=document)
        return existing
    selection = {"scope_type": subject.scope_type, "scope_id": subject.scope_id, "document_ids": [subject.document_id]}
    baseline = repository.get_policy("global", "global")
    workspace = repository.get_policy(subject.scope_type, subject.scope_id)
    snapshot = {
        "baseline": baseline.get("policy_fingerprint") or hash_payload(baseline["policy"]) if baseline else None,
        "workspace": workspace.get("policy_fingerprint") or hash_payload(workspace["policy"]) if workspace else None,
    }
    job = _new_job(actor_id, selection, False, snapshot, job_id=job_id)
    job.update({
        "partition_key": job_id, "ingestion_scan_id": scan_id,
        "counts": {**job["counts"], "queued": 1, "total": 1},
    })
    try:
        job = repository.create(job)
    except ScreeningConflictError:
        job = _job(repository, job_id)
    _verify_ingestion_job(job, subject, scan_id, actor_id)
    _create_item(repository, job, subject, scan_id=scan_id, document=document)
    return job


def _assert_owned(repository, job_id, owner, *, allow_cancel=False):
    job = _job(repository, job_id)
    lease = job.get("lease") or {}
    if lease.get("owner") != owner or _expired(lease.get("expires_at")):
        raise ScreeningJobStopped()
    if lease.get("admitted"):
        _assert_admission(repository, job_id, owner)
    if job.get("cancel_requested") and not allow_cancel:
        raise ScreeningJobStopped(code="screening_job_cancelled")
    return job


def _admission(repository, job_id, owner, *, renew=False):
    for _attempt in range(5):
        record = repository.get(RUNNER_ADMISSION_ID, RUNNER_ADMISSION_ID)
        slots = [slot for slot in (record or {}).get("slots", []) if not _expired(slot.get("expires_at"))]
        current = next((slot for slot in slots if slot.get("job_id") == job_id and slot.get("owner") == owner), None)
        if renew and current is None:
            raise ScreeningJobStopped()
        if current is None and len(slots) >= MAX_CONCURRENT_JOBS:
            return False
        slot = {
            "job_id": job_id, "owner": owner,
            "expires_at": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(),
        }
        slots = [entry for entry in slots if entry is not current] + [slot]
        try:
            if record is None:
                repository.create({
                    "id": RUNNER_ADMISSION_ID, "partition_key": RUNNER_ADMISSION_ID,
                    "kind": "checkpoint", "scope_key": "global:system", "slots": slots,
                })
            else:
                _replace(repository, record, slots=slots)
            return True
        except ScreeningConflictError:
            continue
    raise ScreeningJobStopped()


def _release_admission(repository, job_id, owner):
    for _attempt in range(5):
        record = repository.get(RUNNER_ADMISSION_ID, RUNNER_ADMISSION_ID)
        if record is None:
            return
        remaining = [
            slot for slot in record.get("slots", [])
            if slot.get("job_id") != job_id or slot.get("owner") != owner
        ]
        if remaining == record.get("slots"):
            return
        try:
            _replace(repository, record, slots=remaining)
            return
        except ScreeningConflictError:
            continue


def _claim_job(repository, job):
    if job["status"] in FINISHED_JOB_STATUSES and not job.get("cancel_requested"):
        return None
    lease = job.get("lease") or {}
    if lease and not _expired(lease.get("expires_at")):
        return None
    owner = uuid.uuid4().hex
    try:
        claimed = _replace(
            repository, job, status="running",
            lease={"owner": owner, "expires_at": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat()},
            heartbeat_at=_timestamp(),
        )
        if not _admission(repository, job["id"], owner):
            _mutate_job(repository, job["id"], lambda current: {"status": "queued", "lease": None}, owner=owner)
            return None
        claimed = _mutate_job(
            repository, job["id"],
            lambda current: {"lease": {**current["lease"], "admitted": True}},
            owner=owner,
        )
        return claimed, owner
    except ScreeningConflictError:
        return None


def _heartbeat(repository, job_id, owner, item_id=None):
    expires = (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat()
    _admission(repository, job_id, owner, renew=True)
    job = _mutate_job(
        repository, job_id,
        lambda current: {"lease": {"owner": owner, "expires_at": expires, "admitted": True}, "heartbeat_at": _timestamp()},
        owner=owner,
    )
    if item_id:
        for _attempt in range(5):
            item = repository.get(item_id, job_id)
            if not item or (item.get("lease") or {}).get("owner") != owner:
                raise ScreeningJobStopped()
            try:
                _replace(repository, item, lease={"owner": owner, "expires_at": expires}, heartbeat_at=_timestamp())
                break
            except ScreeningConflictError:
                continue
        else:
            raise ScreeningJobStopped()
    return job


class _Heartbeat:
    def __init__(self, repository, job_id, owner, item_id):
        self.repository, self.job_id, self.owner, self.item_id = repository, job_id, owner, item_id
        self.stop = threading.Event()
        self.lost = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self.stop.wait(HEARTBEAT_SECONDS):
            try:
                job = _heartbeat(self.repository, self.job_id, self.owner, self.item_id)
                if job.get("cancel_requested"):
                    return
            except Exception:
                self.lost.set()
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.stop.set()
        self.thread.join(timeout=HEARTBEAT_SECONDS + 1)


def _enumerate(repository, job, owner):
    for _page_index in range(MAX_ENUMERATION_PAGES):
        job = _assert_owned(repository, job["id"], owner)
        _assert_authority(job, repository=repository)
        progress = copy.deepcopy(job["enumeration"])
        if progress["complete"]:
            return job
        selection = job["selection"]
        scopes = SCOPE_ORDER if selection.get("all_workspaces") else (selection["scope_type"],)
        scope_type = scopes[progress["scope_index"]]
        page = repository.query_documents(
            scope_type, selection.get("scope_id"), document_ids=selection.get("document_ids"),
            continuation=progress["continuation"], page_size=ENUMERATION_PAGE_SIZE,
        )
        for document in page["items"]:
            _assert_owned(repository, job["id"], owner)
            subject = subject_from_document(document)
            if subject.scope_type != scope_type:
                raise ScreeningConflictError(code="screening_enumeration_scope_changed")
            _assert_authority(job, subject, repository=repository)
            _create_item(repository, job, subject, scan_id=job.get("ingestion_scan_id"), document=document)
            if subject.document_id in progress.get("unresolved_ids", []):
                progress["unresolved_ids"].remove(subject.document_id)
        progress["pages"] += 1
        progress["continuation"] = page["continuation"]
        if page["continuation"] is None:
            progress["scope_index"] += 1
            progress["complete"] = progress["scope_index"] >= len(scopes)
        if progress["complete"]:
            for document_id in progress.get("unresolved_ids", []):
                missing = Subject(selection["scope_type"], selection["scope_id"], document_id, "missing")
                item = _create_item(repository, job, missing)
                if item["status"] == "queued":
                    _replace(repository, item, status="skipped", error_code="screening_source_missing")
        job = _mutate_job(repository, job["id"], lambda current: {"enumeration": progress}, owner=owner)
        _heartbeat(repository, job["id"], owner)
    return job


def _reset_items(repository, job, owner):
    if not job.get("reset_pending"):
        return job
    page = repository.query(
        "work_item", filters={"job_id": job["id"]},
        continuation=job.get("reset_continuation"), page_size=ENUMERATION_PAGE_SIZE,
    )
    for item in page["items"]:
        if item["status"] not in {"failed", "incomplete", "retry"}:
            continue
        if int(item.get("resume_generation", 0)) >= job["resume_generation"]:
            continue
        _assert_owned(repository, job["id"], owner)
        _replace(
            repository, item, status="queued", attempts=0, lease=None, error_code=None,
            next_attempt_at=None, resume_generation=job["resume_generation"],
        )
    return _mutate_job(
        repository, job["id"],
        lambda current: {"reset_pending": page["continuation"] is not None, "reset_continuation": page["continuation"]},
        owner=owner,
    )


def _active_scan_lease(repository, item):
    subject = Subject.from_dict(item["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if not isinstance(marker, dict):
        raise ScreeningConflictError()
    scan_ids = [item["scan_id"]]
    if marker.get("scan_id") and marker["scan_id"] != item["scan_id"]:
        scan_ids.append(marker["scan_id"])
    for scan_id in scan_ids:
        scan = repository.get_scan(scan_id)
        if scan is None:
            continue
        if scan.get("subject") != item["subject"]:
            raise ScreeningConflictError()
        if scan.get("state") in {"cleared", "approved_with_flags", "pending_review", "rejected", "deleted"}:
            continue
        lease = scan.get("lease") or {}
        if lease and not _expired(lease.get("expires_at")):
            return lease["expires_at"]
    return None


def _defer_scan_lease(repository, job, item, owner, expires_at, *, claimed=False):
    _assert_owned(repository, job["id"], owner)
    updates = {
        "status": "queued", "error_code": None, "next_attempt_at": expires_at,
        "attempts": max(0, int(item.get("attempts", 0)) - int(claimed)),
    }
    if claimed:
        return _finish_item(
            repository, job["id"], item["id"], owner,
            checkpoint_stage="waiting_for_scan_lease", **updates,
        )
    if item.get("checkpoint", {}).get("stage") == "waiting_for_scan_lease" and item.get("next_attempt_at") == expires_at:
        return item
    return _replace(
        repository, item, **updates, lease=None,
        checkpoint={**item.get("checkpoint", {}), "stage": "waiting_for_scan_lease"},
    )


def _claim_item(repository, job, item, owner, *, completed=False):
    if item["status"] not in {"queued", "running", "retry"}:
        return None
    if not completed and item["status"] == "retry" and not _expired(item.get("next_attempt_at")):
        return None
    if item.get("lease") and not _expired(item["lease"].get("expires_at")):
        return None
    _assert_owned(repository, job["id"], owner)
    if not completed:
        _assert_authority(job, Subject.from_dict(item["subject"]), repository=repository)
    try:
        expires_at = _active_scan_lease(repository, item)
    except ScreeningConflictError:
        # Let the claimed item record a missing/replaced source explicitly.
        expires_at = None
    try:
        if expires_at is not None:
            _defer_scan_lease(repository, job, item, owner, expires_at)
            return None
        return _replace(
            repository, item, status="running", attempts=int(item.get("attempts", 0)) + int(not completed),
            lease={"owner": owner, "expires_at": (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat()},
            next_attempt_at=None,
            checkpoint={**item.get("checkpoint", {}), "stage": "claimed"},
        )
    except ScreeningConflictError:
        return None


def _publication_matches_document(scan, document):
    marker, publication = document.get(SCREENING_FIELD), scan.get("publication")
    if not isinstance(marker, dict) or not isinstance(publication, dict):
        return False
    active_blob = {
        "container": document.get("blob_container"), "path": document.get("blob_path"),
        "etag": document.get("blob_etag"), "content_hash": document.get("blob_content_hash"),
    }
    return bool(
        scan.get("units_ref")
        and all(isinstance(value, str) and value for value in active_blob.values())
        and scan["units_ref"] == marker.get("canonical_ref")
        and scan.get("content_fingerprint") == marker.get("content_fingerprint") == publication.get("content_fingerprint")
        and scan.get("policy_fingerprint") == marker.get("policy_fingerprint") == hash_payload(scan.get("policy"))
        and publication.get("active_blob") == marker.get("active_blob") == active_blob
        and bool(scan.get("sanitized")) == bool(marker.get("sanitized"))
    )


def _keep_held(repository, item, code):
    subject = Subject.from_dict(item["subject"])
    for _attempt in range(5):
        try:
            document = repository.read_document(subject)
            marker = document.get(SCREENING_FIELD) or {}
            if not isinstance(marker, dict) or marker.get("scan_id") != item["scan_id"]:
                return
            state = marker.get("state")
            if not isinstance(state, str) or state in {"pending_review", "remediating", "rejected", "deleting", "deleted"}:
                return
            repository.update_document(subject, {
                SCREENING_FIELD: {
                    **marker, "state": "incomplete", "error_code": code, "updated_at": _timestamp(),
                    "generation": int(marker.get("generation", 0)) + int(state in AVAILABLE_STATES),
                },
            }, etag=document["_etag"])
            return
        except ScreeningConflictError:
            continue


def _finish_item(repository, job_id, item_id, owner, **updates):
    _assert_owned(repository, job_id, owner, allow_cancel=True)
    checkpoint_stage = updates.pop("checkpoint_stage", updates["status"])
    for _attempt in range(5):
        current = repository.get(item_id, job_id)
        if not current or (current.get("lease") or {}).get("owner") != owner:
            raise ScreeningJobStopped()
        try:
            return _replace(
                repository, current, **updates, lease=None,
                checkpoint={**current.get("checkpoint", {}), "stage": checkpoint_stage},
            )
        except ScreeningConflictError:
            continue
    raise ScreeningJobStopped()


def _completed_scan(repository, item):
    scan = repository.get_scan(item["scan_id"])
    if not scan or scan.get("subject") != item["subject"]:
        return None
    subject = Subject.from_dict(item["subject"])
    document = repository.read_document(subject)
    marker = document.get(SCREENING_FIELD) or {}
    if (
        not isinstance(marker, dict) or marker.get("scan_id") != scan["id"]
        or marker.get("state") != scan.get("state")
        or scan.get("state") not in COMPLETED_SCAN_STATES
        or scan.get("coverage_complete") is not True
        or scan.get("result_status") not in {"pass", "findings"}
        or not scan.get("content_fingerprint")
        or scan["content_fingerprint"] != marker.get("content_fingerprint")
        or scan.get("policy_fingerprint") != marker.get("policy_fingerprint")
        or str(marker.get("source_revision", "")) != subject.source_revision
    ):
        return None
    if scan.get("state") == "pending_review" and marker.get("review_required"):
        return "findings"
    if (
        scan.get("state") in AVAILABLE_STATES and not marker.get("review_required")
        and document_is_available(document) and _publication_matches_document(scan, document)
    ):
        return "findings" if scan.get("finding_count") else "completed"
    return None


def _error_code(exc):
    code = exc.code if isinstance(exc, ScreeningError) else "screening_processing_failed"
    return code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,80}", code) else "screening_processing_failed"


def _save_discovery_cursor(repository, checkpoint_id, checkpoint, continuation):
    try:
        if checkpoint is None:
            repository.create({
                "id": checkpoint_id, "partition_key": checkpoint_id,
                "kind": "checkpoint", "scope_key": "global:system",
                "continuation": continuation,
            })
        else:
            _replace(repository, checkpoint, continuation=continuation)
    except ScreeningConflictError:
        # A competing scheduler can safely replay these idempotent callbacks.
        return


def _safe_count(value):
    return value if type(value) is int and 0 <= value <= 1000000000 else 0


def _counts(repository, job):
    counts = {
        status: repository.count("work_item", filters={"job_id": job["id"], "status": status})
        for status in ITEM_STATUSES
    }
    counts["total"] = sum(counts.values())
    return counts


def _cancel_started_items(repository, job, owner):
    page = repository.query(
        "work_item", filters={"job_id": job["id"]},
        continuation=job.get("cancel_continuation"),
        page_size=ENUMERATION_PAGE_SIZE,
    )
    for item in page["items"]:
        if item["status"] not in {"running", "retry", "queued"}:
            continue
        if item["status"] == "queued" and not item.get("started"):
            continue
        if item.get("lease") and item["lease"].get("owner") != owner and not _expired(item["lease"].get("expires_at")):
            continue
        _assert_owned(repository, job["id"], owner, allow_cancel=True)
        _keep_held(repository, item, "screening_job_cancelled")
        _replace(repository, item, status="incomplete", error_code="screening_job_cancelled", lease=None)
    return _mutate_job(
        repository, job["id"],
        lambda current: {"cancel_continuation": page["continuation"], "cancel_complete": page["continuation"] is None},
        owner=owner,
    )


def _final_status(job, counts):
    if job.get("cancel_requested"):
        return "cancelled" if job.get("cancel_complete") else "queued"
    if job.get("reset_pending") or not job["enumeration"]["complete"] or any(counts[key] for key in ("queued", "running", "retry")):
        return "queued"
    if counts["failed"] and not any(counts[key] for key in ("completed", "findings", "incomplete", "skipped")):
        return "failed"
    if counts["failed"] or counts["incomplete"] or counts["skipped"]:
        return "incomplete"
    return "completed_with_findings" if counts["findings"] else "completed"


