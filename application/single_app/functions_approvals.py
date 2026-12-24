# functions_approvals.py

"""
Approval workflow functions for Control Center administrative operations.
Handles approval requests for sensitive operations like ownership transfers,
group deletions, and document deletions.
"""

import uuid
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from urllib.parse import quote
from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosAccessConditionFailedError
from content_screening.contracts import (
    ScreeningConflictError,
    ScreeningError,
    Subject,
    hash_payload,
)
from content_screening.permissions import assert_scope_access, reviewer_ids
from content_screening.approval_review import can_review_approval
from config import cosmos_approvals_container, cosmos_groups_container
from functions_appinsights import log_event
from functions_notifications import (
    create_notification,
    create_m365_approval_notification,
    delete_notifications_by_metadata,
)
from functions_group import find_group_by_id, get_user_role_in_group
from functions_conversation_access_review import (
    access_request_assignment, can_decide_access_request, can_see_access_request, owners_will_be_told,
)
from functions_settings import get_settings
from functions_debug import debug_print
from functions_m365_approvals import (
    M365_APPROVAL_TYPES,
    get_m365_approval_service,
    is_m365_approval,
    is_m365_approval_subject,
    sanitize_m365_approval,
)
from public_errors import PublicError
from functions_safety_remediation import (
    SAFETY_REQUEST_DENIED,
    SAFETY_REQUEST_EXPIRED,
    release_safety_log_after_approval_decision,
)

# Names other modules take from this one, through `from functions_approvals import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "TYPE_ARCHIVE_WORKSPACE",
    "TYPE_BLOCK_USER",
    "TYPE_DELETE_DOCUMENTS",
    "TYPE_DELETE_GROUP",
    "TYPE_DELETE_HELD_ITEM",
    "TYPE_DELETE_USER_DOCUMENTS",
    "TYPE_RELEASE_LEGAL_HOLD",
    "TYPE_SUSPEND_USER",
    "TYPE_TAKE_OWNERSHIP",
    "TYPE_TRANSFER_OWNERSHIP",
    "TYPE_VIEW_WORKSPACE_CONVERSATIONS",
    "TYPE_WARN_USER",
    "ApprovalDecisionConflict",
    "approve_request",
    "create_approval_request",
    "deny_request",
    "get_authorized_approval",
    "get_pending_approvals",
    "mark_approval_executed",
]


# Approval request statuses
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_DENIED = "denied"
STATUS_AUTO_DENIED = "auto_denied"
STATUS_EXECUTED = "executed"
STATUS_FAILED = "failed"

# Approval request types
TYPE_TAKE_OWNERSHIP = "take_ownership"
TYPE_TRANSFER_OWNERSHIP = "transfer_ownership"
TYPE_DELETE_DOCUMENTS = "delete_documents"
TYPE_DELETE_GROUP = "delete_group"
TYPE_DELETE_USER_DOCUMENTS = "delete_user_documents"
TYPE_WARN_USER = "warn_user"
TYPE_SUSPEND_USER = "suspend_user"
TYPE_BLOCK_USER = "block_user"
TYPE_CONTENT_SCREENING_REVIEW = "content_screening_review"
TYPE_RELEASE_LEGAL_HOLD = "release_legal_hold"
TYPE_ARCHIVE_WORKSPACE = "archive_workspace"
TYPE_VIEW_WORKSPACE_CONVERSATIONS = "view_workspace_conversations"
TYPE_DELETE_HELD_ITEM = "delete_held_item"

# The group's current Owner and Admins decide these, with a platform admin as fallback. Who that is
# is read from the group when someone looks or decides, not from the request. A decision is saved
# only if nobody decided first, and the request is kept after it expires.
# For a request to read conversations, functions_conversation_access_review narrows who that is.
GROUP_ADMIN_APPROVAL_TYPES = frozenset({
    TYPE_RELEASE_LEGAL_HOLD, TYPE_ARCHIVE_WORKSPACE, TYPE_DELETE_HELD_ITEM, TYPE_VIEW_WORKSPACE_CONVERSATIONS,
})
GROUP_ADMIN_APPROVER_ROLES = ('Owner', 'Admin')

USER_TARGETED_APPROVAL_TYPES = {
    TYPE_DELETE_USER_DOCUMENTS,
    TYPE_WARN_USER,
    TYPE_SUSPEND_USER,
    TYPE_BLOCK_USER,
}

SAFETY_USER_APPROVAL_TYPES = {
    TYPE_WARN_USER,
    TYPE_SUSPEND_USER,
    TYPE_BLOCK_USER,
}

# TTL settings
TTL_AUTO_DENY_DAYS = 3
TTL_AUTO_DENY_SECONDS = TTL_AUTO_DENY_DAYS * 24 * 60 * 60  # 3 days in seconds

PENDING_APPROVAL_ADMIN_NOTIFICATION_TYPES = ['approval_request_pending']


class ApprovalDecisionConflict(PublicError):
    """Someone else decided the request first, or it expired."""


def _is_group_admin_approval(approval: Dict[str, Any]) -> bool:
    return approval.get('request_type') in GROUP_ADMIN_APPROVAL_TYPES


def _is_current_group_admin(group_id: str, user_id: str) -> bool:
    """Whether the user is the group's Owner or an Admin now."""
    return bool(user_id) and get_user_role_in_group(find_group_by_id(group_id), user_id) in GROUP_ADMIN_APPROVER_ROLES


def _save_decision(approval: Dict[str, Any]) -> Dict[str, Any]:
    """Store a decision. One on a group admin request fails if the request changed since it was read."""
    if not _is_group_admin_approval(approval):
        cosmos_approvals_container.upsert_item(approval)
        return approval
    try:
        return dict(cosmos_approvals_container.replace_item(
            item=approval['id'], body=approval,
            etag=approval['_etag'], match_condition=MatchConditions.IfNotModified,
        ))
    except CosmosAccessConditionFailedError as error:
        raise ApprovalDecisionConflict('Someone else already decided this request. Refresh to see it.') from error


def list_pending_group_requests(group_id: str, request_type: str, **metadata: Any) -> List[Dict[str, Any]]:
    """The group's pending requests of this type that have not expired, newest first.

    Named values must match the request's metadata.
    """
    pending = [
        approval for approval in cosmos_approvals_container.query_items(
            query='SELECT * FROM c WHERE c.request_type = @request_type AND c.status = @status',
            parameters=[
                {'name': '@request_type', 'value': request_type}, {'name': '@status', 'value': STATUS_PENDING},
            ],
            partition_key=group_id,
        ) if not _has_expired(approval)
        and all((approval.get('metadata') or {}).get(name) == value for name, value in metadata.items())
    ]
    return sorted(pending, key=_get_approval_sort_value, reverse=True)


def find_pending_group_request(group_id: str, request_type: str, **metadata: Any) -> Optional[Dict[str, Any]]:
    """The group's newest pending request of this type that has not expired, or None."""
    return next(iter(list_pending_group_requests(group_id, request_type, **metadata)), None)


def list_group_requests(group_id: str, request_types: List[str], limit: int) -> List[Dict[str, Any]]:
    """The group's newest requests of these types, whatever was decided about them.

    A request that ran out before anyone decided is returned as auto-denied, because the job that
    records that may not have run yet.
    """
    requests = cosmos_approvals_container.query_items(
        query=(
            'SELECT TOP @limit * FROM c WHERE ARRAY_CONTAINS(@request_types, c.request_type) '
            'ORDER BY c.created_at DESC'
        ),
        parameters=[
            {'name': '@limit', 'value': limit}, {'name': '@request_types', 'value': list(request_types)},
        ],
        partition_key=group_id,
    )
    return [
        {**approval, 'status': STATUS_AUTO_DENIED, 'approved_at': approval.get('expires_at')}
        if approval.get('status') == STATUS_PENDING and _has_expired(approval) else dict(approval)
        for approval in requests
    ]


def _has_expired(approval: Dict[str, Any]) -> bool:
    expires_at = _parse_approval_time(approval.get('expires_at'))
    return bool(expires_at and datetime.utcnow() >= expires_at)


def get_approval_roles_for_request_type(request_type: str) -> List[str]:
    """Return role assignments eligible to review the supplied approval type."""
    if request_type in M365_APPROVAL_TYPES or request_type == TYPE_CONTENT_SCREENING_REVIEW:
        return []
    if request_type in SAFETY_USER_APPROVAL_TYPES:
        settings = get_settings()
        if settings.get('require_member_of_control_center_admin', False):
            return ['ControlCenterAdmin']
        return ['Admin']

    return ['Admin', 'ControlCenterAdmin']


def _normalize_user_roles(user_roles: Optional[List[str]]) -> List[str]:
    """Return a safe role list for approval authorization checks."""
    if not user_roles:
        return []
    if isinstance(user_roles, list):
        return user_roles
    if isinstance(user_roles, (tuple, set)):
        return list(user_roles)
    return [str(user_roles)]


def _get_approval_metadata(approval: Dict[str, Any]) -> Dict[str, Any]:
    """Return approval metadata when it is a dictionary, otherwise an empty dict."""
    metadata = approval.get('metadata')
    if isinstance(metadata, dict):
        return metadata
    return {}


def _get_approval_sort_value(approval: Dict[str, Any]) -> str:
    """Return a stable created-at value for local approval sorting."""
    created_at = approval.get('created_at')
    if isinstance(created_at, datetime):
        return created_at.isoformat()
    if isinstance(created_at, str):
        return created_at
    return ''


def create_content_screening_approval(scan, actor_id):
    """Return a review and transient notification acknowledgement, never source data."""
    subject = Subject.from_dict(scan["subject"])
    approval_id = f"content-screening-{hash_payload([scan['id'], subject.to_dict()])}"
    now = datetime.now(timezone.utc).isoformat()
    approval = {
        "id": approval_id,
        "group_id": subject.scope_key,
        "request_type": TYPE_CONTENT_SCREENING_REVIEW,
        "status": STATUS_PENDING,
        "group_name": "Workspace content",
        "requester_id": actor_id,
        "requester_email": "",
        "requester_name": "Content screening",
        "reason": "Extracted content requires an authorized workspace review.",
        "created_at": now,
        "expires_at": None,
        "ttl": -1,
        "metadata": {
            "scan_id": scan["id"],
            "subject": subject.to_dict(),
            "review_url": (
                f"/content-review?scope_type={subject.scope_type}"
                f"&scope_id={quote(subject.scope_id, safe='')}&scan_id={quote(scan['id'], safe='')}"
            ),
        },
    }
    try:
        approval = cosmos_approvals_container.create_item(body=approval)
    except Exception as error:
        if getattr(error, "status_code", None) != 409:
            raise ScreeningError(code="screening_review_store_failed") from error
        approval = cosmos_approvals_container.read_item(
            item=approval_id, partition_key=subject.scope_key,
        )
        metadata = _get_approval_metadata(approval)
        if (
            approval.get("request_type") != TYPE_CONTENT_SCREENING_REVIEW
            or metadata.get("scan_id") != scan["id"]
            or metadata.get("subject") != subject.to_dict()
        ):
            raise ScreeningConflictError()
    notifications_complete = False
    if approval.get("status") == STATUS_PENDING:
        notifications_complete = _create_content_screening_notifications(approval, subject)
    return {**approval, "notifications_complete": notifications_complete}


def _create_content_screening_notifications(approval, subject):
    """Acknowledge only persisted personal notices for every current scoped reviewer."""
    try:
        recipients = reviewer_ids(subject)
    except Exception as error:
        _log_content_screening_notification_failure(error)
        return False
    if not isinstance(recipients, (list, tuple)) or not recipients:
        return False
    complete = True
    for user_id in recipients:
        if not isinstance(user_id, str) or not user_id:
            complete = False
            continue
        try:
            receipt = create_notification(
                user_id=user_id,
                notification_type="approval_request_pending",
                title="Content review required",
                message="Workspace content is held until an authorized reviewer makes a decision.",
                link_url=approval["metadata"]["review_url"],
                link_context={"scan_id": approval["metadata"]["scan_id"]},
                metadata={
                    "approval_id": approval["id"],
                    "request_type": TYPE_CONTENT_SCREENING_REVIEW,
                },
                idempotency_key=f"content-screening-review:{approval['id']}",
            )
        except Exception as error:
            complete = False
            _log_content_screening_notification_failure(error)
            continue
        metadata = _get_approval_metadata(receipt) if isinstance(receipt, dict) else {}
        context = receipt.get("link_context") if isinstance(receipt, dict) else None
        if (
            not isinstance(receipt, dict) or not isinstance(receipt.get("id"), str) or not receipt["id"]
            or receipt.get("scope") != "personal" or receipt.get("user_id") != user_id
            or receipt.get("group_id") or receipt.get("public_workspace_id") or receipt.get("assignment")
            or receipt.get("notification_type") != "approval_request_pending"
            or metadata.get("approval_id") != approval["id"]
            or metadata.get("request_type") != TYPE_CONTENT_SCREENING_REVIEW
            or not isinstance(context, dict) or context.get("scan_id") != approval["metadata"]["scan_id"]
        ):
            complete = False
    return complete


def _log_content_screening_notification_failure(error):
    try:
        log_event(
            "[CONTENT_SCREENING] review_notification_failed",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
    except Exception:
        return


def resolve_content_screening_approval(scan, actor_id, action):
    """Project a completed dedicated review; this never publishes document content."""
    approval_id = scan.get("approval_id")
    if not approval_id:
        return None
    expected_states = {
        "approve_with_flags": "approved_with_flags",
        "approve_clean": "cleared",
        "reject": "rejected",
        "delete": "deleted",
        "remediate": "remediating",
    }
    if action not in expected_states or scan.get("state") != expected_states[action]:
        raise ScreeningConflictError()
    subject = Subject.from_dict(scan["subject"])
    assert_scope_access(actor_id, subject.scope_type, subject.scope_id)
    approval = cosmos_approvals_container.read_item(
        item=approval_id, partition_key=subject.scope_key,
    )
    metadata = _get_approval_metadata(approval)
    if (
        approval.get("request_type") != TYPE_CONTENT_SCREENING_REVIEW
        or metadata.get("scan_id") != scan["id"]
        or metadata.get("subject") != subject.to_dict()
    ):
        raise ScreeningConflictError()
    if approval.get("status") != STATUS_PENDING:
        if metadata.get("decision_action") == action:
            return approval
        raise ScreeningConflictError()
    if not approval.get("_etag"):
        raise ScreeningConflictError()
    updated = {
        **approval,
        "status": STATUS_DENIED if action == "reject" else STATUS_EXECUTED,
        "approved_by_id": actor_id,
        "approved_at": datetime.now(timezone.utc).isoformat(),
        "approval_comment": "Resolved through the dedicated content review workflow.",
        "ttl": -1,
        "expires_at": None,
        "metadata": {**metadata, "decision_action": action},
    }
    # Cosmos concurrency is needed only for this dedicated lifecycle, not legacy approvals.
    from azure.core import MatchConditions

    try:
        updated = cosmos_approvals_container.replace_item(
            item=approval_id, body=updated, etag=approval["_etag"],
            match_condition=MatchConditions.IfNotModified,
        )
    except Exception as error:
        if getattr(error, "status_code", None) in {409, 412}:
            raise ScreeningConflictError() from error
        raise ScreeningError(code="screening_review_store_failed") from error
    _clear_pending_admin_notifications(approval_id, safe_errors=True)
    return updated


def create_approval_request(
    request_type: str,
    group_id: str,
    requester_id: str,
    requester_email: str,
    requester_name: str,
    reason: str,
    metadata: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Create a new approval request for a sensitive Control Center operation.
    
    Args:
        request_type: Type of request (take_ownership, transfer_ownership, delete_documents, delete_group, delete_user_documents)
        group_id: ID of the group being affected (or user_id for user-related requests)
        requester_id: User ID of the person requesting the action
        requester_email: Email of the requester
        requester_name: Display name of the requester
        reason: Explanation/justification for the request
        metadata: Additional request-specific data (e.g., new_owner_id for transfers, user_name for user documents)
    
    Returns:
        Created approval request document
    """
    if request_type in M365_APPROVAL_TYPES:
        raise ValueError("Microsoft 365 requests must use the subject-owned approval service.")
    if request_type == TYPE_CONTENT_SCREENING_REVIEW:
        raise PermissionError("Use the dedicated content review workflow.")
    try:
        # For user document deletion requests, use metadata for display info
        # Initialize group variable for notifications (may be None for non-group operations)
        group = None
        
        if request_type in USER_TARGETED_APPROVAL_TYPES:
            # For user document deletions, group_id is actually the user_id (partition key)
            group_name = metadata.get('user_name') or metadata.get('user_email') or metadata.get('user_id') or 'Unknown User'
            group_owner = {}
        elif metadata and metadata.get('entity_type') == 'workspace':
            # For public workspace operations
            from config import cosmos_public_workspaces_container
            try:
                workspace = cosmos_public_workspaces_container.read_item(item=group_id, partition_key=group_id)
                group_name = workspace.get('name', 'Unknown Workspace')
                workspace_owner = workspace.get('owner', {})
                if isinstance(workspace_owner, dict):
                    group_owner = {
                        'id': workspace_owner.get('userId'),
                        'email': workspace_owner.get('email'),
                        'displayName': workspace_owner.get('displayName')
                    }
                else:
                    # Old format where owner is just a string ID
                    group_owner = {'id': workspace_owner, 'email': 'unknown', 'displayName': 'unknown'}
                
                # Normalize workspace owner structure to match group owner structure for notifications
                # Workspace uses 'userId' but notification function expects 'id'
                workspace['owner'] = group_owner
                
                # Set group to workspace for notification purposes
                group = workspace
            except Exception as ex:
                log_event("[APPROVALS] Workspace not found for approval request", {
                    'group_id': group_id,
                    'request_type': request_type
                }, level=logging.ERROR)
                raise ValueError(f"Workspace {group_id} not found")
        else:
            # Get group details for group-based approvals
            group = find_group_by_id(group_id)
            if not group:
                raise ValueError(f"Group {group_id} not found")
            
            group_name = group.get('name', 'Unknown Group')
            group_owner = group.get('owner', {})
        
        # Create approval request document
        approval_id = str(uuid.uuid4())
        now = datetime.utcnow()
        
        approval_request = {
            'id': approval_id,
            'group_id': group_id,  # Partition key
            'request_type': request_type,
            'status': STATUS_PENDING,
            'group_name': group_name,
            'requester_id': requester_id,
            'requester_email': requester_email,
            'requester_name': requester_name,
            'reason': reason,
            'group_owner_id': group_owner.get('id'),
            'group_owner_email': group_owner.get('email'),
            'group_owner_name': group_owner.get('displayName', group_owner.get('email')),
            'created_at': now.isoformat(),
            'expires_at': (now + timedelta(days=TTL_AUTO_DENY_DAYS)).isoformat(),
            # Auto-deny after 3 days. A request about held material is kept as a record.
            'ttl': -1 if request_type in GROUP_ADMIN_APPROVAL_TYPES else TTL_AUTO_DENY_SECONDS,
            'approved_by_id': None,
            'approved_by_email': None,
            'approved_by_name': None,
            'approved_at': None,
            'approval_comment': None,
            'executed_at': None,
            'execution_result': None,
            'metadata': metadata or {}
        }
        
        # Save to Cosmos DB
        cosmos_approvals_container.create_item(body=approval_request)
        
        # Log event
        log_event("[APPROVALS] Created approval request", {
            'approval_id': approval_id,
            'request_type': request_type,
            'group_id': group_id,
            'group_name': group_name,
            'requester': requester_email,
            'reason': reason
        })
        debug_print(f"Created approval request: {approval_request}")
        
        # Create notifications for eligible approvers
        _create_approval_notifications(
            approval_request,
            group if request_type not in USER_TARGETED_APPROVAL_TYPES else None,
        )
        _create_requester_pending_notification(approval_request)
        
        return approval_request
        
    except Exception as e:
        log_event("[APPROVALS] Error creating approval request", {
            'error': str(e),
            'request_type': request_type,
            'group_id': group_id,
            'requester': requester_email
        }, level=logging.ERROR)
        debug_print(f"Error creating approval request: {e}")
        raise


def get_pending_approvals(
    user_id: str,
    user_roles: List[str],
    page: int = 1,
    per_page: int = 20,
    include_completed: bool = False,
    request_type_filter: Optional[str] = None,
    status_filter: str = 'pending',
    tenant_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Get approval requests that the user is eligible to approve.
    
    Args:
        user_id: Current user ID
        user_roles: List of roles the user has (e.g., ['admin', 'ControlCenterAdmin'])
        page: Page number for pagination
        per_page: Items per page
        include_completed: Include approved/denied/executed requests
        request_type_filter: Filter by request type
        status_filter: Filter by specific status ('pending', 'approved', 'denied', 'executed', 'all')
    
    Returns:
        Dictionary with approvals list, total count, and pagination info
    """
    try:
        safe_user_roles = _normalize_user_roles(user_roles)

        # Build query based on filters
        filter_parts = [
            "(NOT IS_DEFINED(c.record_kind) OR "
            "(c.record_kind != 'm365_user_policy' AND c.record_kind != 'm365_audit'))"
        ]
        parameters = []
        
        # Status filter
        if status_filter != 'all':
            # If specific status requested (pending, approved, denied, executed)
            filter_parts.append("c.status = @status")
            parameters.append({"name": "@status", "value": status_filter})
        # else: 'all' means no status filter
        
        # Request type filter
        if request_type_filter:
            filter_parts.append("c.request_type = @request_type")
            parameters.append({"name": "@request_type", "value": request_type_filter})

        query = "SELECT * FROM c"
        if filter_parts:
            query = f"{query} WHERE {' AND '.join(filter_parts)}"
        
        debug_print(f"📋 [GET_APPROVALS] Query: {query}")
        debug_print(f"📋 [GET_APPROVALS] Parameters: {parameters}")
        debug_print(f"📋 [GET_APPROVALS] status_filter: {status_filter}")
        
        # Execute cross-partition query (we need to see all groups)
        items = list(cosmos_approvals_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True
        ))
        items.sort(key=_get_approval_sort_value, reverse=True)
        
        debug_print(f"📋 [GET_APPROVALS] Found {len(items)} total items from query")
        
        # Filter by user visibility.
        # Pending requests may be visible to requesters who can deny but cannot approve.
        eligible_approvals = []
        for approval in items:
            try:
                if is_m365_approval(approval) and tenant_id != approval.get('tenant_id'):
                    continue
                if _can_user_view(approval, user_id, safe_user_roles):
                    eligible_approvals.append(
                        sanitize_m365_approval(get_m365_approval_service().get_approval(approval['id'], user_id))
                        if is_m365_approval(approval) else approval
                    )
            except Exception as ex:
                log_event("[APPROVALS] Skipping malformed approval during eligibility check", {
                    'approval_id': approval.get('id') if isinstance(approval, dict) else None,
                    'error': str(ex)
                }, level=logging.WARNING)
                debug_print(f"Skipping malformed approval during eligibility check: {ex}")
        
        debug_print(f"📋 [GET_APPROVALS] After eligibility filter: {len(eligible_approvals)} approvals")
        
        # Paginate
        total_count = len(eligible_approvals)
        start_idx = (page - 1) * per_page
        end_idx = start_idx + per_page
        paginated_approvals = eligible_approvals[start_idx:end_idx]
        
        debug_print(f"User {user_id} fetched pending approvals: page {page}, per_page {per_page}, total {total_count}")

        return {
            'approvals': paginated_approvals,
            'total': total_count,
            'page': page,
            'per_page': per_page,
            'total_pages': (total_count + per_page - 1) // per_page
        }
        
    except Exception as e:
        log_event("[APPROVALS] Error fetching pending approvals", {
            'error': str(e),
            'user_id': user_id,
            'user_roles': _normalize_user_roles(user_roles)
        })
        debug_print(f"Error fetching pending approvals: {e}")
        raise


def approve_request(
    approval_id: str,
    group_id: str,
    approver_id: str,
    approver_email: str,
    approver_name: str,
    comment: Optional[str] = None,
    approval: Optional[Dict[str, Any]] = None,
    decision: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Approve an approval request.
    
    Args:
        approval_id: ID of the approval request
        group_id: Group ID (partition key)
        approver_id: User ID of approver
        approver_email: Email of approver
        approver_name: Display name of approver
        comment: Optional comment from approver
        decision: What else was decided: the Microsoft 365 choice, or for a request to read
            conversations whether to tell the people in them (notify_owner)
    
    Returns:
        Updated approval request document
    """
    try:
        # Get the approval request
        if approval is None:
            approval = cosmos_approvals_container.read_item(
                item=approval_id,
                partition_key=group_id
            )

        if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
            raise PermissionError("Use the dedicated content review workflow.")
        
        if is_m365_approval(approval):
            if group_id != approver_id or not is_m365_approval_subject(approval, approver_id):
                raise PermissionError("Only the data user can approve this Microsoft 365 request.")
            if decision is None:
                raise ValueError("An explicit Microsoft 365 decision is required.")
            return get_m365_approval_service().decide(approval_id, approver_id, decision)

        if _is_group_admin_approval(approval) and (
            approval['status'] != STATUS_PENDING or _has_expired(approval)
        ):
            raise ApprovalDecisionConflict('This request was already decided or has expired. Refresh to see it.')

        # Validate status
        if approval['status'] != STATUS_PENDING:
            debug_print(f"Cannot approve request with status: {approval['status']}")
            raise ValueError(f"Cannot approve request with status: {approval['status']}")

        if approval.get('requester_id') == approver_id:
            raise PermissionError("Requesters cannot approve their own approval requests.")
        
        if _is_group_admin_approval(approval) and approval['request_type'] == TYPE_VIEW_WORKSPACE_CONVERSATIONS:
            approval['notify_owner'] = owners_will_be_told(get_settings(), (decision or {}).get('notify_owner'))

        # Update approval status
        approval['status'] = STATUS_APPROVED
        approval['approved_by_id'] = approver_id
        approval['approved_by_email'] = approver_email
        approval['approved_by_name'] = approver_name
        approval['approved_at'] = datetime.utcnow().isoformat()
        approval['approval_comment'] = comment
        approval['ttl'] = -1  # Remove TTL so it doesn't auto-delete

        # Save updated approval
        approval = _save_decision(approval)
        
        # Log event
        log_event("[APPROVALS] Request approved", {
            'approval_id': approval_id,
            'request_type': approval['request_type'],
            'group_id': group_id,
            'approver': approver_email,
            'comment': comment
        })
        debug_print(f"Approved request: {approval}")    

        _clear_pending_admin_notifications(approval_id)
        
        # Create notification for requester
        create_notification(
            user_id=approval['requester_id'],
            notification_type='approval_request_approved',
            title=f"Request Approved: {_format_request_type(approval['request_type'])}",
            message=f"Your request for {approval['group_name']} has been approved by {approver_name}.",
            link_url='/approvals',
            link_context={
                'approval_id': approval_id
            },
            metadata={
                'approval_id': approval_id,
                'request_type': approval['request_type'],
                'group_id': group_id,
                'approver_email': approver_email,
                'comment': comment
            }
        )
        
        return approval
        
    except Exception as e:
        log_event("[APPROVALS] Error approving request", {
            'error': str(e),
            'approval_id': approval_id,
            'group_id': group_id,
            'approver': approver_email
        })
        debug_print(f"Error approving request: {e}")
        raise


def deny_request(
    approval_id: str,
    group_id: str,
    denier_id: str,
    denier_email: str,
    denier_name: str,
    comment: str,
    auto_denied: bool = False,
    approval: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Deny an approval request.
    
    Args:
        approval_id: ID of the approval request
        group_id: Group ID (partition key)
        denier_id: User ID of person denying (or 'system' for auto-deny)
        denier_email: Email of denier
        denier_name: Display name of denier
        comment: Reason for denial
        auto_denied: Whether this is an automatic denial
    
    Returns:
        Updated approval request document
    """
    try:
        # Get the approval request
        if approval is None:
            approval = cosmos_approvals_container.read_item(
                item=approval_id,
                partition_key=group_id
            )

        if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
            raise PermissionError("Use the dedicated content review workflow.")
        
        if is_m365_approval(approval):
            service = get_m365_approval_service()
            if auto_denied:
                return sanitize_m365_approval(service.expire(service.get_approval(approval_id, group_id)))
            if group_id != denier_id or not is_m365_approval_subject(approval, denier_id):
                raise PermissionError("Only the data user can deny this Microsoft 365 request.")
            if approval['request_type'] == 'm365_source_sharing':
                decision = {'decisions': {source: {'duration': 'no'} for source in approval['sources']}}
            else:
                decision = {'choice': 'fast' if approval['request_type'] == 'm365_extended_analysis' else 'deny'}
            return service.decide(approval_id, denier_id, decision)

        if _is_group_admin_approval(approval) and approval['status'] != STATUS_PENDING:
            raise ApprovalDecisionConflict('This request was already decided. Refresh to see it.')

        # Validate status (allow denying pending requests)
        if approval['status'] not in [STATUS_PENDING]:
            debug_print(f"Cannot deny request with status: {approval['status']}")
            raise ValueError(f"Cannot deny request with status: {approval['status']}")
        
        # Update approval status
        approval['status'] = STATUS_AUTO_DENIED if auto_denied else STATUS_DENIED
        approval['approved_by_id'] = denier_id
        approval['approved_by_email'] = denier_email
        approval['approved_by_name'] = denier_name
        approval['approved_at'] = datetime.utcnow().isoformat()
        approval['approval_comment'] = comment
        approval['ttl'] = -1  # Remove TTL

        # Save updated approval
        approval = _save_decision(approval)
        
        # Log event
        log_event("[APPROVALS] Request denied", {
            'approval_id': approval_id,
            'request_type': approval['request_type'],
            'group_id': group_id,
            'denier': denier_email,
            'auto_denied': auto_denied,
            'comment': comment
        })
        debug_print(f"Request denied: {approval_id}")

        _clear_pending_admin_notifications(approval_id)

        if approval.get('request_type') in SAFETY_USER_APPROVAL_TYPES:
            _release_denied_safety_request(approval, auto_denied)
        
        # Create notification for requester (only if not auto-denied)
        if not auto_denied:
            reason_suffix = f" Reason provided: {comment}" if comment else ""
            create_notification(
                user_id=approval['requester_id'],
                notification_type='approval_request_denied',
                title=f"Request Denied: {_format_request_type(approval['request_type'])}",
                message=(
                    f"Your request for {approval['group_name']} was denied by {denier_name}."
                    f"{reason_suffix}"
                ),
                link_url='/approvals',
                link_context={
                    'approval_id': approval_id
                },
                metadata={
                    'approval_id': approval_id,
                    'request_type': approval['request_type'],
                    'group_id': group_id,
                    'denier_email': denier_email,
                    'comment': comment
                }
            )
        
        return approval
        
    except Exception as e:
        log_event("[APPROVALS] Error denying request", {
            'error': str(e),
            'approval_id': approval_id,
            'group_id': group_id,
            'denier_id': denier_id,
            'comment': comment,
            'auto_denied': auto_denied
        })
        debug_print(f"Error denying request: {e}")  
        raise


def _release_denied_safety_request(approval: Dict[str, Any], auto_denied: bool) -> None:
    """Unlock the violation a denied or expired warn, suspend or block request was for.

    The denial itself has already been saved. A failure here is logged rather than raised:
    the violation is settled again the next time a reviewer lists or opens it.
    """
    try:
        release_safety_log_after_approval_decision(
            approval,
            SAFETY_REQUEST_EXPIRED if auto_denied else SAFETY_REQUEST_DENIED,
        )
    except Exception as exc:
        log_event("[APPROVALS] The safety violation could not be released after its request was denied.", {
            'approval_id': approval.get('id'),
            'request_type': approval.get('request_type'),
            'auto_denied': auto_denied,
            'error_type': type(exc).__name__,
        }, level=logging.WARNING)


def withdraw_approval_request(
    approval_id: str,
    group_id: str,
    withdrawn_by_id: str,
    withdrawn_by_email: str,
    withdrawn_by_name: str,
    comment: str,
) -> Optional[Dict[str, Any]]:
    """Deny a pending request its own creator could not record, and remove its notices.

    Used when the record a request was raised from changed while the request was being
    created, so nothing links the two and the request must never be approved. The denial is
    written only while the request is still pending, conditionally on the version read, so it
    never overwrites a decision made meanwhile. The notices the request sent -- that it waits
    for reviewers, and that it was submitted -- are removed: the requester was already told
    nothing was requested. Returns the denied request, or None when it was already decided.
    """
    current = cosmos_approvals_container.read_item(item=approval_id, partition_key=group_id)
    if current.get('status') != STATUS_PENDING:
        log_event("[APPROVALS] A request to withdraw was already decided, so it was left as it is.", {
            'approval_id': approval_id,
            'request_type': current.get('request_type'),
            'status': current.get('status'),
        }, level=logging.WARNING)
        return None

    current.update({
        'status': STATUS_DENIED,
        'approved_by_id': withdrawn_by_id,
        'approved_by_email': withdrawn_by_email,
        'approved_by_name': withdrawn_by_name,
        'approved_at': datetime.utcnow().isoformat(),
        'approval_comment': comment,
        'ttl': -1,
    })
    etag = current.get('_etag')
    if etag:
        stored = cosmos_approvals_container.replace_item(
            item=approval_id,
            body=current,
            etag=etag,
            match_condition=MatchConditions.IfNotModified,
        )
    else:
        stored = cosmos_approvals_container.upsert_item(current)

    _clear_pending_admin_notifications(approval_id)
    _clear_requester_pending_notification(approval_id)
    log_event("[APPROVALS] Request withdrawn", {
        'approval_id': approval_id,
        'request_type': current.get('request_type'),
        'group_id': group_id,
        'withdrawn_by': withdrawn_by_email,
    })
    return stored if isinstance(stored, dict) else current


def mark_approval_executed(
    approval_id: str,
    group_id: str,
    success: bool,
    result_message: str
) -> Dict[str, Any]:
    """
    Mark an approved request as executed (or failed).
    
    Args:
        approval_id: ID of the approval request
        group_id: Group ID (partition key)
        success: Whether execution was successful
        result_message: Result message or error
    
    Returns:
        Updated approval request document
    """
    try:
        # Get the approval request
        approval = cosmos_approvals_container.read_item(
            item=approval_id,
            partition_key=group_id
        )
        if is_m365_approval(approval):
            raise ValueError("Microsoft 365 approval decisions and execution states are separate.")
        if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
            raise PermissionError("Use the dedicated content review workflow.")
        
        # Update execution status
        approval['status'] = STATUS_EXECUTED if success else STATUS_FAILED
        approval['executed_at'] = datetime.utcnow().isoformat()
        approval['execution_result'] = result_message
        
        # Save updated approval
        cosmos_approvals_container.upsert_item(approval)
        
        # Log event
        log_event("[APPROVALS] Request executed", {
            'approval_id': approval_id,
            'request_type': approval['request_type'],
            'group_id': group_id,
            'success': success,
            'result': result_message
        })
        debug_print(f"Marked approval as executed: {approval_id}, success: {success}")
        
        return approval
        
    except Exception as e:
        log_event("[APPROVALS] Error marking request as executed", {
            'error': str(e),
            'approval_id': approval_id,
            'group_id': group_id,
            'success': success,
            'result': result_message
        })
        debug_print(f"Error marking approval as executed: {e}")
        raise


def get_approval_by_id(approval_id: str, group_id: str) -> Optional[Dict[str, Any]]:
    """
    Get a specific approval request by ID.
    
    Args:
        approval_id: ID of the approval request
        group_id: Group ID (partition key)
    
    Returns:
        Approval request document or None if not found
    """
    try:
        approval = cosmos_approvals_container.read_item(
            item=approval_id,
            partition_key=group_id
        )
        if approval.get('record_kind') in {'m365_user_policy', 'm365_audit'}:
            return None
        return approval
    except Exception:
        log_event("[APPROVALS] Approval not found", {
            'approval_id': approval_id,
            'group_id': group_id
        })
        debug_print(f"Approval not found: {approval_id}")
        return None


def get_authorized_approval(
    approval_id: str,
    group_id: str,
    user_id: str,
    user_roles: List[str],
    require_approval_rights: bool = False,
    require_denial_rights: bool = False,
) -> Dict[str, Any]:
    """Return an approval only if the current user is allowed to view or approve it."""
    if require_approval_rights and require_denial_rights:
        raise ValueError("Approval and denial authorization checks are mutually exclusive")

    approval = get_approval_by_id(approval_id, group_id)
    if not approval:
        raise LookupError("Approval not found")
    if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW and (
        require_approval_rights or require_denial_rights
    ):
        raise PermissionError("Use the dedicated content review workflow.")

    if require_approval_rights:
        is_authorized = _can_user_approve(approval, user_id, user_roles)
    elif require_denial_rights:
        is_authorized = _can_user_deny(approval, user_id, user_roles)
    else:
        is_authorized = _can_user_view(approval, user_id, user_roles)

    if not is_authorized:
        raise PermissionError("You are not authorized to access this approval")

    if is_m365_approval(approval):
        return sanitize_m365_approval(get_m365_approval_service().get_approval(approval_id, user_id))
    return approval


def auto_deny_expired_approvals() -> int:
    """
    Auto-deny approval requests that have expired (older than 3 days).
    This function should be called by a scheduled job.
    
    Returns:
        Number of approvals auto-denied
    """
    try:
        # Query for pending approvals
        query = "SELECT * FROM c WHERE c.status = @status"
        parameters = [{"name": "@status", "value": STATUS_PENDING}]
        
        pending_approvals = list(cosmos_approvals_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True
        ))
        
        now = datetime.utcnow()
        denied_count = 0
        
        for approval in pending_approvals:
            if is_m365_approval(approval):
                updated = get_m365_approval_service().expire(approval)
                if updated['status'] == 'expired':
                    denied_count += 1
                continue
            if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
                continue
            expires_at = datetime.fromisoformat(approval['expires_at'])
            
            # Check if expired
            if now >= expires_at:
                try:
                    deny_request(
                        approval_id=approval['id'],
                        group_id=approval['group_id'],
                        denier_id='system',
                        denier_email='system@simplechat',
                        denier_name='System Auto-Deny',
                        comment='Request automatically denied after 3 days without approval.',
                        auto_denied=True
                    )
                    denied_count += 1
                except Exception as e:
                    log_event("[APPROVALS] Error auto-denying expired approval", {
                        'approval_id': approval['id'],
                        'error': str(e)
                    })
                    debug_print(f"Error auto-denying approval {approval['id']}: {e}")
        
        if denied_count > 0:
            log_event("[APPROVALS] Auto-denied expired approvals", {
                'denied_count': denied_count
            })
            debug_print(f"Auto-denied {denied_count} expired approvals")
        
        return denied_count
        
    except Exception as e:
        log_event("[APPROVALS] Error in auto_deny_expired_approvals", {
            'error': str(e)
        })
        debug_print(f"Error in auto_deny_expired_approvals: {e}")
        return 0


def _can_user_view(
    approval: Dict[str, Any],
    user_id: str,
    user_roles: List[str]
) -> bool:
    """
    Check if a user can view a specific approval request (including completed ones).
    
    Visibility rules (more permissive than approval rights):
    - User is the requester, OR
    - User is the approver, OR
    - User is the group owner, OR
    - User is the personal workspace owner (for user document operations), OR
    - User has 'ControlCenterAdmin' role, OR
    - User has 'Admin' role
    
    Args:
        approval: Approval request document
        user_id: User ID to check
        user_roles: List of roles the user has
    
    Returns:
        True if user can view, False otherwise
    """
    if is_m365_approval(approval):
        return is_m365_approval_subject(approval, user_id)
    if approval.get('record_kind') in {'m365_user_policy', 'm365_audit'}:
        return False
    if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
        return can_review_approval(approval, user_id)
    safe_user_roles = _normalize_user_roles(user_roles)
    metadata = _get_approval_metadata(approval)

    # Check if user was involved in the request
    is_requester = approval.get('requester_id') == user_id
    is_approver = approval.get('approved_by_id') == user_id
    
    # Check if user is the group owner
    is_group_owner = approval.get('group_owner_id') == user_id
    if _is_group_admin_approval(approval):
        if approval['request_type'] == TYPE_VIEW_WORKSPACE_CONVERSATIONS:
            return can_see_access_request(approval, user_id, safe_user_roles)
        is_group_owner = _is_current_group_admin(approval['group_id'], user_id)

    # Check if user is the personal workspace owner (for user document deletion)
    is_personal_workspace_owner = False
    if approval.get('request_type') == TYPE_DELETE_USER_DOCUMENTS:
        target_user_id = metadata.get('user_id')
        is_personal_workspace_owner = target_user_id == user_id

    is_affected_user = False
    if approval.get('request_type') in SAFETY_USER_APPROVAL_TYPES:
        target_user_id = metadata.get('user_id')
        is_affected_user = target_user_id == user_id
    
    # Check if user has admin roles
    has_control_center_admin = 'ControlCenterAdmin' in safe_user_roles
    has_admin = 'Admin' in safe_user_roles or 'admin' in safe_user_roles
    has_request_role = any(
        role in safe_user_roles for role in get_approval_roles_for_request_type(approval.get('request_type'))
    )
    
    # User can view if they meet any of these criteria
    return (
        is_requester
        or is_approver
        or is_group_owner
        or is_personal_workspace_owner
        or is_affected_user
        or has_request_role
        or has_control_center_admin
        or has_admin
    )


def _can_user_approve(
    approval: Dict[str, Any],
    user_id: str,
    user_roles: List[str]
) -> bool:
    """
    Check if a user is eligible to approve a specific request.
    
    Eligibility rules:
    - User must be the group owner (for group operations), OR
    - User must be the personal workspace owner (for user document operations), OR
    - User must have 'ControlCenterAdmin' role, OR
    - User must have 'Admin' role
    - User cannot be the requester
    
    Args:
        approval: Approval request document
        user_id: User ID to check
        user_roles: List of roles the user has
    
    Returns:
        True if user can approve, False otherwise
    """
    if is_m365_approval(approval):
        return is_m365_approval_subject(approval, user_id)
    if approval.get('record_kind') in {'m365_user_policy', 'm365_audit'}:
        return False
    if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
        return can_review_approval(approval, user_id)
    safe_user_roles = _normalize_user_roles(user_roles)
    metadata = _get_approval_metadata(approval)

    if approval.get('requester_id') == user_id:
        return False

    # Check if user is the group owner (for group-based approvals)
    is_group_owner = approval.get('group_owner_id') == user_id
    if _is_group_admin_approval(approval):
        if approval['request_type'] == TYPE_VIEW_WORKSPACE_CONVERSATIONS:
            return can_decide_access_request(approval, user_id, safe_user_roles)
        is_group_owner = _is_current_group_admin(approval['group_id'], user_id)
    
    # Check if user is the personal workspace owner (for user document deletion)
    is_personal_workspace_owner = False
    if approval.get('request_type') == TYPE_DELETE_USER_DOCUMENTS:
        # For user document deletion, check if user owns the documents
        target_user_id = metadata.get('user_id')
        is_personal_workspace_owner = target_user_id == user_id
    
    if approval.get('request_type') in SAFETY_USER_APPROVAL_TYPES:
        has_request_role = any(
            role in safe_user_roles for role in get_approval_roles_for_request_type(approval.get('request_type'))
        )
        if not has_request_role:
            return False

        return True

    # Check if user has admin roles (check both capitalized and lowercase)
    has_control_center_admin = 'ControlCenterAdmin' in safe_user_roles
    has_admin = 'Admin' in safe_user_roles or 'admin' in safe_user_roles
    
    # User must have at least one eligibility criterion
    if not (is_group_owner or is_personal_workspace_owner or has_control_center_admin or has_admin):
        return False
    
    return True


def _can_user_deny(
    approval: Dict[str, Any],
    user_id: str,
    user_roles: List[str]
) -> bool:
    """
    Check if a user is eligible to deny a specific request.

    Requesters may deny their own pending approval requests to cancel them,
    while approval remains restricted to a different eligible reviewer.
    """
    if is_m365_approval(approval):
        return is_m365_approval_subject(approval, user_id)
    if approval.get('request_type') == TYPE_CONTENT_SCREENING_REVIEW:
        return can_review_approval(approval, user_id)
    if approval.get('requester_id') == user_id:
        return True

    return _can_user_approve(approval, user_id, user_roles)


APPROVAL_STATS_OLDEST_LIMIT = 5
APPROVAL_STATS_SCAN_LIMIT = 10000
APPROVAL_STATS_OUTCOMES = {
    STATUS_APPROVED: 'approved',
    STATUS_DENIED: 'denied',
    STATUS_EXECUTED: 'executed',
    STATUS_FAILED: 'failed',
    STATUS_AUTO_DENIED: 'expired',
    'expired': 'expired',
}


def _parse_approval_time(value: Any) -> Optional[datetime]:
    """Return a stored approval time as naive UTC, as the approval records write it."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def summarize_visible_approvals(
    approvals: List[Dict[str, Any]],
    user_id: str,
    user_roles: List[str],
    days: int,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Summarize approval requests for the Approvals dashboard.

    ``approvals`` must be what ``get_pending_approvals`` returned for this user, which has
    already applied the visibility rules; nothing here widens them, so a request the caller
    cannot see is never counted. "Waiting on me" counts pending requests the caller may
    approve; decided requests are counted when their decision falls in the last ``days``.
    """
    current = now or datetime.utcnow()
    window_start = current - timedelta(days=days)
    soon = current + timedelta(hours=24)
    safe_roles = _normalize_user_roles(user_roles)

    pending = [approval for approval in approvals if approval.get('status') == STATUS_PENDING]
    actionable = [approval for approval in pending if _can_user_approve(approval, user_id, safe_roles)]

    decided = {'approved': 0, 'denied': 0, 'executed': 0, 'failed': 0, 'expired': 0}
    for approval in approvals:
        outcome = APPROVAL_STATS_OUTCOMES.get(str(approval.get('status') or '').lower())
        if not outcome:
            continue
        decided_at = None
        for field in ('executed_at', 'approved_at', 'decided_at', 'updated_at'):
            decided_at = _parse_approval_time(approval.get(field))
            if decided_at:
                break
        if decided_at and decided_at >= window_start:
            decided[outcome] += 1

    pending_by_type: Dict[str, int] = {}
    for approval in pending:
        request_type = str(approval.get('request_type') or 'unknown')
        pending_by_type[request_type] = pending_by_type.get(request_type, 0) + 1

    def expires_soon(approval):
        expires_at = _parse_approval_time(approval.get('expires_at'))
        return bool(expires_at and expires_at <= soon)

    oldest = sorted(actionable, key=_get_approval_sort_value)[:APPROVAL_STATS_OLDEST_LIMIT]
    return {
        'window': {'days': days},
        'waiting_on_me': len(actionable),
        'my_pending_requests': sum(1 for approval in pending if approval.get('requester_id') == user_id),
        'expiring_within_24h': sum(1 for approval in actionable if expires_soon(approval)),
        'pending_visible': len(pending),
        'decided_in_window': decided,
        'pending_by_type': [
            {'request_type': request_type, 'count': count}
            for request_type, count in sorted(pending_by_type.items(), key=lambda pair: (-pair[1], pair[0]))
        ],
        'oldest_actionable': [
            {
                'id': approval.get('id'),
                'group_id': approval.get('group_id'),
                'request_type': approval.get('request_type'),
                'group_name': approval.get('group_name'),
                'created_at': approval.get('created_at'),
                'expires_at': approval.get('expires_at'),
            }
            for approval in oldest
        ],
    }


def _create_approval_notifications(
    approval: Dict[str, Any],
    group: Optional[Dict[str, Any]]
) -> None:
    """
    Create notifications for all users who can approve the request using assignment-based targeting.
    Notifications target users by roles (Admin, ControlCenterAdmin) and/or ownership IDs.
    
    For user management (delete_user_documents):
        - Notifies: Control Center Admins, Admins, and the affected user
    For group management (transfer_ownership, delete_documents, delete_group, take_ownership):
        - Notifies: Control Center Admins, Admins, and the group owner
    
    Args:
        approval: Approval request document
        group: Group document (None for user-related approvals)
    """
    if is_m365_approval(approval):
        create_m365_approval_notification(sanitize_m365_approval(approval))
        return
    try:
        log_event("[APPROVALS] Creating assignment-based approval notifications", {
            'approval_id': approval['id'],
            'group_id': approval['group_id'],
            'request_type': approval['request_type']
        })
        debug_print(f"Creating assignment-based approval notifications for approval: {approval['id']}")
        
        # Build assignment criteria based on request type
        assignment = {
            'roles': get_approval_roles_for_request_type(approval['request_type'])
        }
        
        # Add ownership-based targeting
        if approval['request_type'] in USER_TARGETED_APPROVAL_TYPES:
            # For user document deletion: notify the user whose documents are being deleted
            user_id = approval.get('metadata', {}).get('user_id')
            if user_id:
                assignment['personal_workspace_owner_id'] = user_id
                log_event("[APPROVALS] Targeting user for document deletion", {
                    'user_id': user_id,
                    'approval_id': approval['id']
                })
                debug_print(f"Added personal workspace owner {user_id} to notification assignment")
        elif approval['request_type'] == TYPE_VIEW_WORKSPACE_CONVERSATIONS:
            assignment = access_request_assignment(approval, group, assignment['roles'])
        elif _is_group_admin_approval(approval):
            # The people who can decide it. The requester has their own notice.
            assignment['user_ids'] = sorted(
                {(group.get('owner') or {}).get('id'), *(group.get('admins') or [])}
                - {None, '', approval['requester_id']}
            )
        else:
            # For group operations: notify the group owner
            if group:
                group_owner_id = group.get('owner', {}).get('id')
                if group_owner_id:
                    assignment['group_owner_id'] = group_owner_id
                    log_event("[APPROVALS] Targeting group owner", {
                        'group_owner_id': group_owner_id,
                        'approval_id': approval['id']
                    })
                    debug_print(f"Added group owner {group_owner_id} to notification assignment")
            else:
                log_event("[APPROVALS] No group provided for group-based approval", {
                    'approval_id': approval['id'],
                    'request_type': approval['request_type']
                }, level=logging.WARNING)
        
        log_event("[APPROVALS] Notification assignment", {
            'approval_id': approval['id'],
            'assignment': assignment
        })
        debug_print(f"Notification assignment for approval {approval['id']}: {assignment}")
        
        # For transfer ownership requests, also notify the new owner (informational)
        if approval['request_type'] == TYPE_TRANSFER_OWNERSHIP:
            new_owner_id = approval.get('metadata', {}).get('new_owner_id')
            if new_owner_id and new_owner_id != approval['requester_id']:
                # Create informational notification for new owner
                try:
                    log_event("[APPROVALS] Notifying new owner", {
                        'user_id': new_owner_id,
                        'approval_id': approval['id']
                    })
                    debug_print(f"Notifying new owner {new_owner_id} about transfer request")
                    create_notification(
                        group_id=approval['group_id'],
                        notification_type='approval_request_pending',
                        title=f"Ownership Transfer Pending",
                        message=f"{approval['requester_name']} has requested to transfer ownership of {approval['group_name']} to you. Awaiting approval.",
                        link_url='/approvals',
                        link_context={
                            'approval_id': approval['id']
                        },
                        metadata={
                            'approval_id': approval['id'],
                            'request_type': approval['request_type'],
                            'group_id': approval['group_id'],
                            'requester_email': approval['requester_email']
                        },
                        assignment={
                            'personal_workspace_owner_id': new_owner_id  # Only new owner sees this
                        }
                    )
                    debug_print(f"Successfully notified new owner {new_owner_id}")
                except Exception as notify_error:
                    log_event("[APPROVALS] Error notifying new owner", {
                        'error': str(notify_error),
                        'user_id': new_owner_id,
                        'approval_id': approval['id']
                    })
                    debug_print(f"Error notifying new owner {new_owner_id}: {str(notify_error)}")
        
        # Create single notification with assignment - visible to all eligible approvers
        try:
            log_event("[APPROVALS] Creating approval notification with assignment", {
                'approval_id': approval['id'],
                'assignment': assignment
            })
            debug_print(f"Creating approval notification with assignment for approval {approval['id']}")
            create_notification(
                group_id=approval['group_id'],
                notification_type='approval_request_pending',
                title=f"Approval Required: {_format_request_type(approval['request_type'])}",
                message=f"{approval['requester_name']} requests {_format_request_type(approval['request_type'])} for {approval['group_name']}. Reason: {approval.get('reason', 'Not provided')}",
                link_url='/approvals',
                link_context={
                    'approval_id': approval['id']
                },
                metadata={
                    'approval_id': approval['id'],
                    'request_type': approval['request_type'],
                    'group_id': approval['group_id'],
                    'requester_email': approval['requester_email'],
                    'reason': approval['reason']
                },
                assignment=assignment
            )
            debug_print(f"Successfully created approval notification with assignment for approval {approval['id']}")
        except Exception as notify_error:
            log_event("[APPROVALS] Error creating approval notification", {
                'error': str(notify_error),
                'approval_id': approval['id']
            })
            debug_print(f"Error creating approval notification for approval {approval['id']}: {str(notify_error)}")
    
    except Exception as e:
        log_event("[APPROVALS] Error notifying users about approval request", {
            'error': str(e),
            'approval_id': approval['id']
        })
        debug_print(f"Error notifying users about approval request {approval['id']}: {str(e)}")
        # Don't raise - notifications are non-critical


def _create_requester_pending_notification(approval: Dict[str, Any]) -> None:
    """Notify the requester that their approval request is awaiting review."""
    if is_m365_approval(approval):
        return
    try:
        create_notification(
            user_id=approval['requester_id'],
            notification_type='approval_request_pending_submitter',
            title=f"Request Submitted: {_format_request_type(approval['request_type'])}",
            message=(
                f"Your request for {approval['group_name']} is pending approval. "
                "You'll be notified when a reviewer makes a decision."
            ),
            link_url='/approvals',
            link_context={
                'approval_id': approval['id']
            },
            metadata={
                'approval_id': approval['id'],
                'request_type': approval['request_type'],
                'group_id': approval['group_id']
            }
        )
    except Exception as e:
        log_event("[APPROVALS] Error notifying requester of pending approval", {
            'error': str(e),
            'approval_id': approval['id']
        }, level=logging.WARNING)
        debug_print(f"Error notifying requester of pending approval {approval['id']}: {e}")


def _clear_requester_pending_notification(approval_id: str) -> None:
    """Remove the requester's "request submitted" notice for a request that was withdrawn."""
    try:
        delete_notifications_by_metadata(
            metadata_filters={'approval_id': approval_id},
            notification_types=['approval_request_pending_submitter'],
        )
    except Exception as e:
        log_event("[APPROVALS] Error clearing the requester's pending notification", {
            'error_type': type(e).__name__,
            'approval_id': approval_id,
        }, level=logging.WARNING)


def _clear_pending_admin_notifications(approval_id: str, *, safe_errors=False) -> None:
    """Remove stale pending-review notifications once an approval is resolved."""
    try:
        delete_notifications_by_metadata(
            metadata_filters={'approval_id': approval_id},
            notification_types=PENDING_APPROVAL_ADMIN_NOTIFICATION_TYPES,
            **({"safe_errors": True} if safe_errors else {}),
        )
    except Exception as e:
        if safe_errors:
            log_event(
                "[CONTENT_SCREENING] notification_cleanup_failed",
                extra={"error_type": type(e).__name__},
                level=logging.WARNING,
            )
            return
        log_event("[APPROVALS] Error clearing pending admin notifications", {
            'error': str(e),
            'approval_id': approval_id
        }, level=logging.WARNING)
        debug_print(f"Error clearing pending admin notifications for {approval_id}: {e}")


def _format_request_type(request_type: str) -> str:
    """
    Format request type for display.
    
    Args:
        request_type: Request type constant
    
    Returns:
        Human-readable request type string
    """
    type_labels = {
        'm365_source_sharing': "Microsoft 365 source sharing",
        'm365_extended_analysis': "Microsoft 365 extended analysis",
        'm365_workflow_run_as': "Microsoft 365 workflow Run as",
        TYPE_TAKE_OWNERSHIP: "Take Ownership",
        TYPE_TRANSFER_OWNERSHIP: "Transfer Ownership",
        TYPE_DELETE_DOCUMENTS: "Delete All Documents",
        TYPE_DELETE_GROUP: "Delete Group",
        TYPE_DELETE_USER_DOCUMENTS: "Delete All User Documents",
        TYPE_WARN_USER: "Warn User",
        TYPE_SUSPEND_USER: "Suspend User",
        TYPE_BLOCK_USER: "Block User",
        TYPE_CONTENT_SCREENING_REVIEW: "Content Screening Review",
        TYPE_RELEASE_LEGAL_HOLD: "Release Legal Hold",
        TYPE_ARCHIVE_WORKSPACE: "Archive Group",
        TYPE_VIEW_WORKSPACE_CONVERSATIONS: "Read Group Conversations",
        TYPE_DELETE_HELD_ITEM: "Delete an Item on Legal Hold",
    }
    return type_labels.get(request_type, request_type)
