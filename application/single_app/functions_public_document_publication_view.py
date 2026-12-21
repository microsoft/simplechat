# functions_public_document_publication_view.py
"""
What a public document's publication request shows to the person looking at it.

``functions_public_document_collaboration`` shows this view, and ``functions_public_document_publication`` decides the
request through that collaboration module, so the view sits below both.
"""

import logging

from content_screening.contracts import ScreeningError
from functions_appinsights import log_event
import functions_artifact_publication as publication
from functions_group_document_projection_fence import PUBLIC_DOCUMENT_COLLABORATION_OPERATION
from functions_public_document_access import is_current_public_document
from functions_public_document_policy import (
    PUBLIC_DOCUMENT_MANAGER_ROLES,
    public_document_approval_pending,
    public_document_has_publication,
)


def _text_or_none(value):
    return value if isinstance(value, str) and value else None


def _has_publication(document):
    # Single source of truth lives in the lightweight policy layer so the
    # read/list path and this adapter cannot drift. See
    # functions_public_document_policy.public_document_has_publication.
    return public_document_has_publication(document)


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


def public_publication_view(document, user_id, public_workspace_id, *, context):
    if not _has_publication(document):
        return None
    _workspace, role, _settings, supported = context
    status = "pending_approval" if public_document_approval_pending(document) else document.get("generated_artifact_promotion_status")
    if status not in {"pending_approval", "approved", "approval_failed", "rejected", "cancelled"}:
        status = "unavailable"
    actions = []
    requester = None
    try:
        _artifact, receipt, _bound = publication.read_artifact_publication_request(document)
        requester = receipt["actor_user_id"]
        operation = document.get(PUBLIC_DOCUMENT_COLLABORATION_OPERATION) or {}
        can_approve = operation.get("phase") != "executing"
        decision = (receipt.get("decision") or {}).get("choice")
        if decision == "approved":
            status = "approved" if (receipt.get("stages") or {}).get("approval_queue") == "complete" else "approval_failed"
        elif decision in {"rejected", "cancelled"}:
            status = decision
        elif decision is not None or status != "pending_approval":
            status = "unavailable"
        if document.get("public_workspace_id") == public_workspace_id:
            if decision is None and status == "pending_approval":
                if role in PUBLIC_DOCUMENT_MANAGER_ROLES:
                    actions.append("reject_artifact")
                    if (
                        can_approve and is_current_public_document(document)
                        and _approval_available(document)
                    ):
                        actions.append("approve_artifact")
                if requester == user_id:
                    actions.append("cancel_artifact")
            elif decision == "approved" and status in {"approved", "approval_failed"}:
                # A repeated approval observes/reconciles the existing handoff;
                # the canonical receipt never queues it a second time.
                if (
                    can_approve and role in PUBLIC_DOCUMENT_MANAGER_ROLES
                    and is_current_public_document(document)
                    and _approval_available(document)
                ):
                    actions.append("approve_artifact")
            elif decision == "rejected" and role in PUBLIC_DOCUMENT_MANAGER_ROLES:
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
