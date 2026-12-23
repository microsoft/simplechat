# functions_group_document_publication_view.py
"""
What a group document's publication request shows to the person looking at it.

``functions_group_document_collaboration`` shows this view, and ``functions_group_document_publication`` decides the
request through that collaboration module, so the view sits below both.
"""

import logging

from content_screening.contracts import ScreeningError
from functions_appinsights import log_event
import functions_artifact_publication as publication
from functions_artifact_publication_readiness import PUBLICATION_BINDING
from functions_group_document_access import is_current_group_document
from functions_group_document_policy import GROUP_DOCUMENT_MANAGER_ROLES, group_document_approval_pending
from functions_group_document_projection_fence import GROUP_DOCUMENT_COLLABORATION_OPERATION
from functions_workspace_artifacts import is_artifact_document


def _text_or_none(value):
    return value if isinstance(value, str) and value else None


def _has_publication(document):
    return bool(
        group_document_approval_pending(document) or document.get("generated_artifact_promotion_status")
        or document.get("generated_artifact_publication_receipt_id") or document.get(PUBLICATION_BINDING)
    )


def _approval_available(document):
    try:
        return publication.artifact_publication_approval_available(document)
    except ScreeningError as error:
        log_event(
            "[DOCUMENTS] Publication screening admission could not be established.",
            extra={"document_id": document.get("id"), "exception_type": type(error).__name__},
            level=logging.ERROR,
        )
        return False


def _artifact_request_view(document, user_id, group_id, role, supported):
    """A chart or diagram that waited for approval. Its record is the request, with no file behind it."""
    status = document.get("generated_artifact_promotion_status")
    requester = _text_or_none(document.get("generated_artifact_requested_by_user_id"))
    actions = set()
    if status == "pending_approval" and document.get("group_id") == group_id:
        if role in GROUP_DOCUMENT_MANAGER_ROLES:
            actions |= {"approve_artifact", "reject_artifact"}
        if requester == user_id:
            actions.add("cancel_artifact")
    return {
        "status": status,
        "is_requester": requester == user_id,
        "requested_by_user_id": requester,
        "requested_by_display_name": _text_or_none(document.get("generated_artifact_requested_by_display_name")),
        "requested_at": _text_or_none(document.get("generated_artifact_requested_at")),
        "actions": [action for action in supported if action in actions],
    }


def group_publication_view(document, user_id, group_id, *, context):
    if not _has_publication(document):
        return None
    _group, role, _settings, supported = context
    if is_artifact_document(document):
        return _artifact_request_view(document, user_id, group_id, role, supported)
    status = "pending_approval" if group_document_approval_pending(document) else document.get("generated_artifact_promotion_status")
    if status not in {"pending_approval", "approved", "approval_failed", "rejected", "cancelled"}:
        status = "unavailable"
    actions = []
    requester = None
    try:
        _artifact, receipt, _bound = publication.read_artifact_publication_request(document)
        requester = receipt["actor_user_id"]
        operation = document.get(GROUP_DOCUMENT_COLLABORATION_OPERATION) or {}
        can_approve = operation.get("phase") != "executing"
        decision = (receipt.get("decision") or {}).get("choice")
        if decision == "approved":
            status = "approved" if (receipt.get("stages") or {}).get("approval_queue") == "complete" else "approval_failed"
        elif decision in {"rejected", "cancelled"}:
            status = decision
        elif decision is not None or status != "pending_approval":
            status = "unavailable"
        if document.get("group_id") == group_id:
            if decision is None and status == "pending_approval":
                if role in GROUP_DOCUMENT_MANAGER_ROLES:
                    actions.append("reject_artifact")
                    if (
                        can_approve and is_current_group_document(document)
                        and _approval_available(document)
                    ):
                        actions.append("approve_artifact")
                if requester == user_id:
                    actions.append("cancel_artifact")
            elif decision == "approved" and status in {"approved", "approval_failed"}:
                # A repeated approval observes/reconciles the existing handoff;
                # the canonical receipt never queues it a second time.
                if (
                    can_approve and role in GROUP_DOCUMENT_MANAGER_ROLES
                    and is_current_group_document(document)
                    and _approval_available(document)
                ):
                    actions.append("approve_artifact")
            elif decision == "rejected" and role in GROUP_DOCUMENT_MANAGER_ROLES:
                actions.append("reject_artifact")
            elif decision == "cancelled" and requester == user_id:
                actions.append("cancel_artifact")
    except (LookupError, PermissionError, ValueError, KeyError):
        status = "unavailable"
        actions = []
    except Exception as error:
        status = "unavailable"
        actions = []
        log_event(
            "[DOCUMENTS] Publication action eligibility could not be established.",
            extra={"document_id": document.get("id"), "exception_type": type(error).__name__},
            level=logging.ERROR,
        )
    return {
        "status": status,
        "is_requester": bool(requester and requester == user_id),
        "requested_by_user_id": _text_or_none(requester or document.get("generated_artifact_requested_by_user_id")),
        "requested_by_display_name": _text_or_none(document.get("generated_artifact_requested_by_display_name")),
        "requested_at": _text_or_none(document.get("generated_artifact_requested_at")),
        "actions": [action for action in supported if action in actions],
    }
