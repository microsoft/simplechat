# functions_group.py

import copy

from azure.core import MatchConditions
from functions_model_persona import validate_model_persona_settings_document

from azure.cosmos import exceptions
from config import *
import uuid
from datetime import datetime
from flask import session
import functions_authentication
import functions_settings
from typing import Iterable
from azure.core import MatchConditions

from functions_chat_bootstrap_cache import bump_chat_bootstrap_global_cache_version
from functions_appinsights import log_event
from functions_workspace_agreement import (
    needs_acceptance,
    require_workspace_agreement,
    require_workspace_run_agreement,
)
from functions_workspace_agreement_policy import WorkspaceAgreementRequired, WorkspaceAgreementUnavailable
from functions_workspace_branding import DEFAULT_WORKSPACE_HERO_COLOR
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError


# Names other modules take from this one, through `from functions_group import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "GROUP_WRITE_CONFLICT_CODE",
    "GROUP_WRITE_CONFLICT_MESSAGE",
    "GroupDocumentWriteConflict",
    "assert_group_role",
    "agreed_request_groups",
    "require_group_run_agreement",
    "check_group_status_allows_operation",
    "delete_group",
    "discover_group_records",
    "find_group_by_id",
    "get_group_document_reviewer_ids",
    "get_user_groups",
    "get_user_role_in_group",
    "groups_with_accepted_agreement",
    "is_user_in_group",
    "require_active_group",
    "require_group_agreement",
    "search_groups",
    "update_active_group_for_user",
    "update_group_document_with_etag_guard",
]


# How many times a conditional group-document write re-reads and re-applies its
# change after losing a race to another writer before it reports a conflict.
GROUP_DOCUMENT_WRITE_ATTEMPTS = 3


class GroupDocumentWriteConflict(RuntimeError):
    """The group document kept changing while a write was being applied to it."""


# Every group route answers GroupDocumentWriteConflict the same way: 409 with this
# code and this reviewed sentence. Other modules import these rather than copy them.
GROUP_WRITE_CONFLICT_CODE = "group_write_conflict"
GROUP_WRITE_CONFLICT_MESSAGE = "The group changed while your request was being saved. Try again."


def create_group(name, description, workspace_fields=None):
    """Creates a new group. The creator is the Owner by default.

    ``workspace_fields`` are the extra fields of a workspace type, saved in the same write. They
    never replace a field every group has.
    """
    user_info = functions_authentication.get_current_user_info()
    if not user_info:
        raise Exception("No user in session")

    new_group_id = str(uuid.uuid4())
    now_str = datetime.utcnow().isoformat()

    group_doc = {
        **(workspace_fields or {}),
        "id": new_group_id,
        "name": name,
        "description": description,
        "heroColor": DEFAULT_WORKSPACE_HERO_COLOR,
        "logoBase64": "",
        "logoVersion": 1,
        "owner":
            {
                "id": user_info["userId"],
                "email": user_info["email"],
                "displayName": user_info["displayName"]
            },
        "admins": [],
        "documentManagers": [],
        "users": [
            {
                "userId": user_info["userId"],
                "email": user_info["email"],
                "displayName": user_info["displayName"]
            }
        ],
        "pendingUsers": [],
        "disable_file_downloads": False,
        "retention_policy": {
            "conversation_retention_days": "default",
            "document_retention_days": "default"
        },
        "createdDate": now_str,
        "modifiedDate": now_str
    }
    cosmos_groups_container.create_item(group_doc)
    bump_chat_bootstrap_global_cache_version(reason="group_created")
    return group_doc

def search_groups(search_query, user_id):
    """
    Return the groups the user is a member of whose name or description contains the
    search term, ignoring case, as the group directory and the admin search do.
    """
    query = """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE u
            FROM u IN c.users
            WHERE u.userId = @user_id
        )
    """

    params = [
        { "name": "@user_id", "value": user_id }
    ]
    normalized_query = str(search_query or "").strip().lower()
    if normalized_query:
        query += (
            " AND (CONTAINS(LOWER(c.name), @search)"
            " OR (IS_DEFINED(c.description) AND CONTAINS(LOWER(c.description), @search))) "
        )
        params.append({"name": "@search", "value": normalized_query})

    results = list(cosmos_groups_container.query_items(
        query=query,
        parameters=params,
        enable_cross_partition_query=True
    ))
    return results


def search_all_groups(search_query, limit=10):
    """
    Return groups matching a search term for admin management workflows.
    """
    normalized_query = str(search_query or '').strip().lower()
    if not normalized_query:
        return []

    query = """
        SELECT *
        FROM c
        WHERE CONTAINS(LOWER(c.name), @search)
           OR (IS_DEFINED(c.description) AND CONTAINS(LOWER(c.description), @search))
    """
    params = [
        {"name": "@search", "value": normalized_query}
    ]
    results = list(cosmos_groups_container.query_items(
        query=query,
        parameters=params,
        enable_cross_partition_query=True
    ))
    return results[:max(1, min(int(limit or 10), 50))]

GROUP_DIRECTORY_MAX_LIMIT = 200
GROUP_DIRECTORY_DEFAULT_LIMIT = 50

GROUP_DIRECTORY_TYPE_FILTER = "(c.type = 'group' OR NOT IS_DEFINED(c.type))"


def _to_group_directory_row(group_doc):
    """Project a group document down to the fields an assignment picker needs."""
    return {
        "id": str(group_doc.get("id") or ""),
        "name": group_doc.get("name") or "",
        "description": group_doc.get("description") or "",
        "member_count": len(group_doc.get("users") or []),
    }


def find_groups_by_ids(group_ids):
    """Return directory rows for specific group ids, skipping ids that no longer exist.

    Used to label an assignment an administrator has already saved. Ids that
    resolve to nothing are simply absent from the result, which lets the caller
    tell a live assignment apart from one pointing at a deleted group.
    """
    wanted_ids = [str(group_id or "").strip() for group_id in (group_ids or [])]
    wanted_ids = [group_id for group_id in wanted_ids if group_id]
    if not wanted_ids:
        return []

    query = f"""
        SELECT c.id, c.name, c.description, c.users
        FROM c
        WHERE {GROUP_DIRECTORY_TYPE_FILTER} AND ARRAY_CONTAINS(@ids, c.id)
    """
    results = list(cosmos_groups_container.query_items(
        query=query,
        parameters=[{"name": "@ids", "value": wanted_ids}],
        enable_cross_partition_query=True
    ))

    rows_by_id = {row["id"]: row for row in (_to_group_directory_row(doc) for doc in results)}
    # Preserve the order the caller asked in, so a saved assignment keeps the
    # order an administrator built it in rather than Cosmos's storage order.
    return [rows_by_id[group_id] for group_id in wanted_ids if group_id in rows_by_id]


def list_groups_for_admin_directory(search_query="", limit=GROUP_DIRECTORY_DEFAULT_LIMIT):
    """Return ``(rows, truncated)`` for an administrator's group assignment picker.

    An empty search browses the directory. The query asks for one row more than
    ``limit`` so a truncated result can be reported instead of silently hiding
    groups, which matters because an administrator who cannot see a group has no
    way to tell whether it is missing or merely beyond the cap.
    """
    normalized_query = str(search_query or "").strip().lower()
    capped_limit = max(1, min(int(limit or GROUP_DIRECTORY_DEFAULT_LIMIT), GROUP_DIRECTORY_MAX_LIMIT))

    filters = [GROUP_DIRECTORY_TYPE_FILTER]
    parameters = []
    if normalized_query:
        filters.append(
            "(CONTAINS(LOWER(c.name), @search)"
            " OR (IS_DEFINED(c.description) AND CONTAINS(LOWER(c.description), @search))"
            " OR LOWER(c.id) = @search)"
        )
        parameters.append({"name": "@search", "value": normalized_query})

    # No ORDER BY: Cosmos drops documents that lack the sorted property, which
    # would hide legacy groups saved without a name. The page is sorted below.
    query = f"""
        SELECT c.id, c.name, c.description, c.users
        FROM c
        WHERE {' AND '.join(filters)}
        OFFSET 0 LIMIT @limit
    """
    parameters.append({"name": "@limit", "value": capped_limit + 1})

    results = list(cosmos_groups_container.query_items(
        query=query,
        parameters=parameters,
        enable_cross_partition_query=True
    ))

    truncated = len(results) > capped_limit
    rows = [_to_group_directory_row(doc) for doc in results[:capped_limit]]
    rows.sort(key=lambda row: (row["name"].lower(), row["id"]))
    return rows, truncated


def get_user_groups(user_id):
    """
    Fetch all groups for which this user is a member.
    """
    query = """
        SELECT *
        FROM c
        WHERE EXISTS (
            SELECT VALUE x
            FROM x IN c.users
            WHERE x.userId = @user_id
        )
    """

    params = [{ "name": "@user_id", "value": user_id }]
    results = list(cosmos_groups_container.query_items(
        query=query,
        parameters=params,
        enable_cross_partition_query=True
    ))
    return results

def find_group_by_id(group_id):
    """Retrieve a single group doc by its ID."""
    try:
        group_doc = cosmos_groups_container.read_item(
            item=group_id,
            partition_key=group_id
        )
        return group_doc
    except exceptions.CosmosResourceNotFoundError:
        return None

def update_active_group_for_user(group_id, user_id=None):
    if not user_id:
        user_id = functions_authentication.get_current_user_id()

    assert_group_role(
        user_id,
        group_id,
        allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
    )

    new_settings = {
        "activeGroupOid": group_id
    }
    functions_settings.update_user_settings(user_id, new_settings)

def get_user_role_in_group(group_doc, user_id):
    """Determine the user's role in the given group doc."""
    if not group_doc:
        return None

    if group_doc.get("owner", {}).get("id") == user_id:
        return "Owner"
    elif user_id in group_doc.get("admins", []):
        return "Admin"
    elif user_id in group_doc.get("documentManagers", []):
        return "DocumentManager"
    else:
        for u in group_doc.get("users", []):
            if u["userId"] == user_id:
                return "User"

    return None


def get_group_document_reviewer_ids(group_doc):
    group_doc = group_doc or {}
    candidates = [
        (group_doc.get("owner") or {}).get("id"),
        *(group_doc.get("admins") or []),
        *(group_doc.get("documentManagers") or []),
    ]
    return sorted({
        user_id for user_id in candidates
        if isinstance(user_id, str) and user_id
        and get_user_role_in_group(group_doc, user_id) in {"Owner", "Admin", "DocumentManager"}
    })


def discover_group_records(search=""):
    """The sharing directory uses the same all-group visibility as showAll=true."""
    search = str(search or "").lower()
    groups = list(cosmos_groups_container.query_items(
        query="SELECT * FROM c WHERE c.type = 'group' or NOT IS_DEFINED(c.type)",
        enable_cross_partition_query=True,
    ))
    return [
        group for group in groups
        if not search or any(search in str(group.get(field) or "").lower() for field in ("name", "description", "id"))
    ]


def require_active_group(
    user_id: str,
    allowed_roles: Iterable[str] = ("Owner", "Admin", "DocumentManager", "User"),
    agreement: str = None,
) -> str:
    """Return the active group id for a user after validating current membership.

    ``agreement`` is passed to ``assert_group_role``.
    """
    settings = functions_settings.get_user_settings(user_id)
    active_group_id = settings.get("settings", {}).get("activeGroupOid")
    if not active_group_id:
        raise PublicValueError("No active group selected")

    # Named only where it is used, so a caller that doesn't need it asks for exactly what it did before.
    checks = {"agreement": agreement} if agreement else {}
    assert_group_role(user_id, active_group_id, allowed_roles=allowed_roles, **checks)
    return active_group_id


def get_optional_active_group(user_id):
    """Resolve an optional scope, repairing only confirmed lost membership/deletion."""
    settings = functions_settings.get_user_settings(user_id)
    active_group_id = settings.get("settings", {}).get("activeGroupOid")
    if not active_group_id:
        return None

    group_doc = find_group_by_id(active_group_id)
    if group_doc and get_user_role_in_group(group_doc, user_id):
        return active_group_id

    repaired = functions_settings._clear_stale_active_group(user_id, active_group_id)
    log_event(
        "[USER_SETTINGS] Stale active group is no longer selected.",
        extra={"user_id": user_id, "group_id": active_group_id, "persisted": repaired},
    )
    return None


def assert_group_role(
    user_id: str, group_id: str, allowed_roles: Iterable[str] = ("Owner", "Admin"), agreement: str = None,
) -> str:
    """Ensure the user holds one of the allowed roles for the group.

    ``agreement`` is ``"open"``, ``"upload"`` or ``"chat"`` where the caller reads, adds to or uses the
    group's content. The user must then also have accepted the group's current workspace agreement.
    Managing the group itself, such as its members and settings, passes nothing: a manager has to
    be able to change an agreement they haven't accepted.
    """
    group_doc = find_group_by_id(group_id)
    if not group_doc:
        raise PublicLookupError("Group not found")

    role = get_user_role_in_group(group_doc, user_id)
    if not role:
        raise PublicPermissionError("User is not a member of this group")

    allowed = {r.lower() for r in allowed_roles}
    if role.lower() not in allowed:
        raise PublicPermissionError("Insufficient permissions for this group")

    if agreement:
        require_workspace_agreement(group_doc, user_id, agreement)
    return role


def require_group_agreement(user_id, group_id, moment):
    """Require the agreement where membership is checked elsewhere. Does nothing for anyone who isn't a member."""
    group_doc = find_group_by_id(group_id)
    if group_doc and get_user_role_in_group(group_doc, user_id):
        require_workspace_agreement(group_doc, user_id, moment)


def require_group_run_agreement(group_id, user_id, moment):
    """Require the agreement of whoever a run works as. ``None`` means no person: the current Owner counts."""
    group_doc = find_group_by_id(group_id)
    if not group_doc:
        raise LookupError("Group not found")
    if user_id is None:
        require_workspace_run_agreement(group_doc, moment)
        return
    try:
        require_workspace_agreement(group_doc, user_id, moment)
    except WorkspaceAgreementRequired as error:
        if not get_user_role_in_group(group_doc, user_id):
            # They left the group, so they can't accept and aren't told about it.
            error.user_id = None
        raise


def agreed_request_groups(data, group_ids, user_id):
    """The ``group_ids`` of a chat request, without those whose agreement still has to be accepted.

    A page also sends groups nobody picked: the active group, or every group when the person searches
    everything. Those are left out. One the person picked is refused instead, so they learn why. It
    is named in ``selected_group_ids``, or is any of them when the search is limited to groups.
    """
    selected = data.get("selected_group_ids")
    selected = selected if isinstance(selected, list) else []
    agreed = []
    for group_id in group_ids:
        group_doc = find_group_by_id(group_id)
        if group_doc and get_user_role_in_group(group_doc, user_id):
            if group_id in selected or data.get("doc_scope") == "group":
                require_workspace_agreement(group_doc, user_id, "chat")
            elif needs_acceptance(group_doc, user_id, "chat"):
                continue
        agreed.append(group_id)
    return agreed


def groups_with_accepted_agreement(groups, user_id, moment):
    """The ``groups`` a search nobody named a group for may use: those whose agreement is accepted.

    A group a person names is refused instead, with ``assert_group_role``, so they learn why.
    """
    usable = []
    for group in groups:
        try:
            if not needs_acceptance(group, user_id, moment):
                usable.append(group)
        except WorkspaceAgreementUnavailable:
            continue
    return usable


def map_group_list_for_frontend(groups, current_user_id):
    """
    Utility to produce a simplified list of group data
    for the front-end, including userRole and isActive.
    """
    active_group_id = session.get("active_group")
    response = []
    for g in groups:
        role = get_user_role_in_group(g, current_user_id)
        response.append({
            "id": g["id"],
            "name": g["name"],
            "description": g.get("description", ""),
            "userRole": role,
            "isActive": (g["id"] == active_group_id)
        })
    return response

def delete_group(group_id, *, expected_etag):
    """
    Deletes a group from Cosmos DB. Typically only owner can do this.

    ``expected_etag`` comes from ``functions_legal_hold.assert_group_deletable``, which every
    caller must call first. None deletes without a condition.
    """
    condition = {"etag": expected_etag, "match_condition": MatchConditions.IfNotModified} if expected_etag else {}
    cosmos_groups_container.delete_item(item=group_id, partition_key=group_id, **condition)
    bump_chat_bootstrap_global_cache_version(reason="group_deleted")

def is_user_in_group(group_doc, user_id):
    """
    Helper to check if a user is in the given group's users[] or is the owner.
    """
    if group_doc.get("owner", {}).get("id") == user_id:
        return True

    for u in group_doc.get("users", []):
        if u["userId"] == user_id:
            return True
    return False


def check_group_status_allows_operation(group_doc, operation_type):
    """
    Check if the group's status allows the specified operation.
    
    Args:
        group_doc: The group document from Cosmos DB
        operation_type: One of 'upload', 'delete', 'chat', 'view'
    
    Returns:
        tuple: (allowed: bool, reason: str)
    
    Status definitions:
        - active: All operations allowed
        - locked: Read-only mode (view and chat only, no modifications)
        - upload_disabled: No new uploads, but deletions and chat allowed
        - inactive: No operations allowed except admin viewing
    """
    if not group_doc:
        return False, "Group not found"
    
    status = group_doc.get('status', 'active')  # Default to 'active' if not set
    
    # Define what each status allows
    status_permissions = {
        'active': {
            'upload': True,
            'delete': True,
            'chat': True,
            'view': True
        },
        'locked': {
            'upload': False,
            'delete': False,
            'chat': True,
            'view': True
        },
        'upload_disabled': {
            'upload': False,
            'delete': True,
            'chat': True,
            'view': True
        },
        'inactive': {
            'upload': False,
            'delete': False,
            'chat': False,
            'view': False
        }
    }
    
    # Get permissions for current status
    permissions = status_permissions.get(status, status_permissions['active'])
    
    # Check if operation is allowed
    allowed = permissions.get(operation_type, False)
    
    # Generate helpful reason message if not allowed
    if not allowed:
        reasons = {
            'locked': {
                'upload': 'This group is locked (read-only mode). Document uploads are disabled.',
                'delete': 'This group is locked (read-only mode). Document deletions are disabled.'
            },
            'upload_disabled': {
                'upload': 'Document uploads are disabled for this group.'
            },
            'inactive': {
                'upload': 'This group is inactive. All operations are disabled.',
                'delete': 'This group is inactive. All operations are disabled.',
                'chat': 'This group is inactive. All operations are disabled.',
                'view': 'This group is inactive. Access is restricted to administrators.'
            }
        }
        
        reason = reasons.get(status, {}).get(operation_type, 
                                             f'This operation is not allowed when group status is "{status}".')
        return False, reason
    
    return True, ""


def get_group_model_endpoints(group_id: str):
    """Return the model endpoint list stored on a group document."""
    group_doc = find_group_by_id(group_id)
    if not group_doc:
        return []
    endpoints = group_doc.get("model_endpoints")
    if isinstance(endpoints, list):
        return endpoints
    return []


def update_group_model_endpoints(
    group_id: str,
    endpoints,
    *,
    user_id=None,
    outcome=None,
    expected_etag=None,
):
    """Replace the model endpoint list on the group document.

    This is the collection writer behind the legacy ``POST /api/group/model-endpoints``.
    The list replaces the stored one, so the last bulk or per-item endpoint writer
    wins, as before. It is applied to the copy ``update_group_document_with_etag_guard``
    reads: membership, status and every other field come from that copy, and a group
    deleted meanwhile raises ``LookupError`` rather than being recreated. With
    ``user_id``, the caller must still be the group's Owner or an Admin on that copy
    (``PermissionError`` otherwise). ``outcome``, when given, receives the endpoints
    the committed write replaced (``previous``) and wrote (``saved``), so the caller
    removes superseded credentials only after the commit. A group that keeps changing
    raises ``GroupDocumentWriteConflict``.
    """
    if not isinstance(endpoints, list):
        raise PublicValueError("model_endpoints must be a list")

    def apply(group_doc):
        if (
            expected_etag is not None
            and str(group_doc.get("_etag") or "") != str(expected_etag)
        ):
            raise GroupDocumentWriteConflict(
                "The group model endpoint catalog changed. Reload and try again."
            )
        if user_id is not None:
            role = get_user_role_in_group(group_doc, user_id)
            if not role:
                raise PublicPermissionError("User is not a member of this group")
            if role not in ("Owner", "Admin"):
                raise PublicPermissionError("Insufficient permissions for this group")
            if group_doc.get("status", "active") != "active":
                raise PublicPermissionError("Model endpoint editing requires an active group")
        validate_model_persona_settings_document({
            **group_doc,
            "model_endpoints": endpoints,
        })
        previous = group_doc.get("model_endpoints")
        if outcome is not None:
            outcome.update(
                previous=[endpoint for endpoint in previous if isinstance(endpoint, dict)]
                if isinstance(previous, list) else [],
                saved=endpoints,
            )
        group_doc["model_endpoints"] = endpoints
        group_doc["modifiedDate"] = datetime.utcnow().isoformat()
        return group_doc

    committed = update_group_document_with_etag_guard(
        group_id, apply, cache_reason="group_model_endpoints_updated",
    )
    if committed is None:
        raise PublicLookupError("Group not found")
    return committed


def _stored_group_fields(document):
    """A group document without the Cosmos system properties (``_etag``, ``_ts``, ...)."""
    return {key: value for key, value in (document or {}).items() if not key.startswith("_")}


def update_group_document_with_etag_guard(group_id, apply_changes, *, cache_reason, attempts=GROUP_DOCUMENT_WRITE_ATTEMPTS):
    """Apply one change to the stored group document and write it back conditionally.

    The group document also carries membership, status and every other group-scoped
    setting, so a writer that changes one part of it must never restore the rest from
    an outdated copy. ``apply_changes`` receives a private copy of the document just
    read and returns the document to write; the replace is conditional on that read's
    ``_etag`` (``IfNotModified``). When another writer lands in between, the document
    is read again and ``apply_changes`` is re-applied to the newer copy, up to
    ``attempts`` writes, after which ``GroupDocumentWriteConflict`` is raised. Because
    it can run more than once, ``apply_changes`` must derive its result only from the
    copy it is given; raising from it abandons the write with nothing stored.

    A group that is missing at read time or at replace time is never recreated: the
    function returns ``None`` and writes nothing. When a re-read finds exactly the body
    this call sent, the earlier replace committed and only its response was lost (a
    transport retry of a committed write fails its own precondition), so that is
    reported as the committed write rather than as a conflict.

    A committed write returns the stored document and bumps the global chat bootstrap
    cache with ``cache_reason``. ``cache_reason`` is required, and ``None`` is the
    explicit choice for a change no bootstrap payload reads, such as a join request,
    which commits without a bump.
    """
    attempted = None
    for attempt in range(attempts + 1):
        try:
            current = cosmos_groups_container.read_item(item=group_id, partition_key=group_id)
        except exceptions.CosmosResourceNotFoundError:
            return None
        if attempted is not None and _stored_group_fields(current) == _stored_group_fields(attempted):
            if cache_reason is not None:
                bump_chat_bootstrap_global_cache_version(reason=cache_reason)
            return current
        if attempt == attempts:
            break
        attempted = apply_changes(copy.deepcopy(current))
        try:
            written = cosmos_groups_container.replace_item(
                item=group_id,
                body=attempted,
                etag=current.get("_etag"),
                match_condition=MatchConditions.IfNotModified,
            )
        except exceptions.CosmosResourceNotFoundError:
            return None
        except exceptions.CosmosAccessConditionFailedError:
            continue
        if cache_reason is not None:
            bump_chat_bootstrap_global_cache_version(reason=cache_reason)
        return written
    raise GroupDocumentWriteConflict("The group document kept changing while it was being saved.")
