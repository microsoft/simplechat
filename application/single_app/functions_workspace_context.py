# functions_workspace_context.py

"""Safe, explicitly scoped context for the shared V2 workspace shell.

This projection describes navigation and operation eligibility, not authorization
to a particular document or resource. Resource routes must still check access.
"""

import re
from urllib.parse import quote

from chat_link_contract import (
    CHAT_LINK_WORKSPACE_MANAGER_ROLES,
    CHAT_LINKS_DISABLED_REASON,
    CHAT_LINKS_MANAGER_REASON,
    CHAT_LINKS_SECTION_GROUP,
    chat_links_enabled,
)
from content_screening.permissions import REVIEW_ROLES as SCREENING_REVIEW_ROLES
from functions_file_sync import (
    is_file_sync_enabled_for_group,
    is_file_sync_enabled_for_public_workspace,
)
from functions_follow_ups_policy import follow_ups_enabled
from functions_governance import is_governance_access_allowed
from functions_group import (
    assert_group_role,
    check_group_status_allows_operation,
    find_group_by_id,
    get_user_role_in_group,
)
from functions_group_document_policy import (
    group_document_collaboration_operations,
    group_document_management_operations,
)
from functions_group_prompt_policy import group_prompt_management_operations
from functions_group_action_policy import (
    group_action_management_operations,
    group_actions_available,
)
from functions_group_agent_policy import (
    group_agent_management_operations,
    group_agents_available,
)
from functions_group_identity_policy import (
    group_identities_available,
    group_identity_management_operations,
)
from functions_group_endpoint_policy import (
    GROUP_ENDPOINTS_DISABLED_REASON,
    GROUP_ENDPOINT_WRITE_ROLES,
    group_endpoint_management_operations,
    group_endpoints_available,
)
from functions_group_file_source_policy import (
    group_file_source_management_operations,
    group_file_sources_available,
)
from functions_group_workflow_policy import group_workflow_management_operations
from functions_group_membership_policy import GROUP_MEMBERSHIP_MANAGER_ROLES
from functions_group_settings_policy import (
    GROUP_MANAGER_REQUIRED,
    GROUP_SETTINGS_MANAGER_ROLES,
    build_group_settings_management,
    group_settings_decisions,
)
try:
    from functions_group_settings import REFUSAL_MESSAGES
except ImportError:
    # Isolated context tests load this module with a stubbed functions_group; keep the
    # navigation seam tied to the one server text it needs without importing the full
    # settings writer boundary in that harness.
    REFUSAL_MESSAGES = {GROUP_MANAGER_REQUIRED: "Only the group owner or an admin can do this."}
from functions_case_reading_policy import case_team_may_read
from functions_case_record_policy import keeps_case_record
from functions_legal_workspace_policy import is_legal_workspace, legal_since, workspace_type
from functions_settings import (
    get_group_workflow_management_roles,
    is_group_workflows_enabled_for_group,
    is_group_workspace_file_download_enabled,
    is_public_workspace_file_download_enabled,
)
from functions_workspace_agreement import needs_acceptance
from functions_workspace_agreement_policy import ASK_ON_OPEN, WorkspaceAgreementUnavailable, current_agreement
from functions_workspace_archive_state import archived_at
from functions_workspace_branding import get_workspace_logo_metadata, normalize_workspace_hero_color
from functions_workspace_conversation_usage import workspace_conversation_list_enabled
from functions_workspace_monitoring_policy import monitoring_enabled
from functions_workspace_sections import WORKSPACE_SECTION_GROUPS
from functions_public_document_policy import (
    public_document_collaboration_operations,
    public_document_capabilities,
)
from functions_public_prompt_policy import (
    public_prompt_management_operations,
)
from functions_public_identity_policy import (
    public_identities_available,
    public_identity_management_operations,
    PUBLIC_IDENTITIES_UNAVAILABLE_REASON,
)
from functions_public_file_source_policy import (
    public_file_sources_available,
    public_file_source_management_operations,
    PUBLIC_FILE_SOURCES_UNAVAILABLE_REASON,
)
from functions_public_membership_policy import (
    PUBLIC_MEMBERSHIP_MANAGER_ROLES,
    public_membership_operations,
)
from functions_public_settings_policy import (
    PUBLIC_MANAGER_REQUIRED,
    PUBLIC_MEMBER_REQUIRED,
    PUBLIC_SETTINGS_MANAGER_ROLES,
    PUBLIC_SETTINGS_REFUSAL_MESSAGES,
    build_public_settings_management,
    public_settings_decisions,
)
from functions_public_workspaces import (
    check_public_workspace_status_allows_operation,
    find_public_workspace_by_id,
    get_user_role_in_public_workspace,
)


GROUP_READER_ROLES = ("Owner", "Admin", "DocumentManager", "User")
GROUP_CONTENT_MANAGER_ROLES = ("Owner", "Admin", "DocumentManager")
GROUP_STATUSES = ("active", "locked", "upload_disabled", "inactive")
PUBLIC_READER_ROLES = ("Owner", "Admin", "DocumentManager", "User")
PUBLIC_CONTENT_MANAGER_ROLES = ("Owner", "Admin", "DocumentManager")
PUBLIC_STATUSES = ("active", "locked", "upload_disabled", "inactive")
INVALID_SCOPE_ID = re.compile(r"[/\\?#\x00-\x1f\x7f]")
# The group-only navigation group that holds workspace management sections (M7B Members;
# M7C adds settings, activity and statistics to it).
GROUP_MANAGE_SECTION_GROUP = "manage"


class WorkspaceContextError(Exception):
    """An expected, user-safe context lookup failure."""

    def __init__(self, public_message, status_code):
        super().__init__(public_message)
        self.public_message = public_message
        self.status_code = status_code


def _links_section(section, role, settings):
    """The Links section of a group or public workspace, built with that context's section rule."""
    enabled = chat_links_enabled(settings)
    manager = role in CHAT_LINK_WORKSPACE_MANAGER_ROLES
    return section(
        enabled and manager,
        enabled and manager,
        CHAT_LINKS_MANAGER_REASON if enabled else CHAT_LINKS_DISABLED_REASON,
    )


def _agreement_state(group, user_id, settings):
    """Whether the group has an agreement and the viewer still has to accept it before opening its content.

    It only decides what the page shows. Each content route checks for itself.
    """
    agreement = current_agreement(group, settings)
    if agreement is None:
        return {"applies": False, "needed": False}
    try:
        needed = needs_acceptance(group, user_id, ASK_ON_OPEN, settings=settings)
    except WorkspaceAgreementUnavailable:
        needed = True
    return {"applies": True, "needed": needed}


def build_group_workspace_context(user_id, group_id, settings, *, user_info=None):
    """Resolve one authorized group without reading or changing active preferences."""
    if (
        not isinstance(group_id, str)
        or not group_id
        or group_id in (".", "..")
        or group_id != group_id.strip()
        or INVALID_SCOPE_ID.search(group_id)
    ):
        raise WorkspaceContextError("Invalid group identifier.", 400)
    if not user_id or not settings.get("enable_group_workspaces", False):
        raise WorkspaceContextError("Group workspaces are unavailable.", 403)

    try:
        assert_group_role(user_id, group_id, allowed_roles=GROUP_READER_ROLES)
    except PermissionError as exc:
        raise WorkspaceContextError("You do not have access to the selected group.", 403) from exc
    except LookupError as exc:
        raise WorkspaceContextError("The selected group was not found.", 404) from exc
    group = find_group_by_id(group_id)
    if not group:
        raise WorkspaceContextError("The selected group was not found.", 404)
    # Recheck the returned snapshot as membership may have changed since the guard's read.
    role = get_user_role_in_group(group, user_id)
    if role not in GROUP_READER_ROLES:
        raise WorkspaceContextError("You do not have access to the selected group.", 403)

    stored_status = group.get("status", "active")
    status = stored_status if stored_status in GROUP_STATUSES else "unknown"
    view_allowed, status_reason = check_group_status_allows_operation(group, "view")
    if status == "unknown":
        view_allowed = False
        status_reason = "This group's status is not recognized. Contact an administrator."
    active = status == "active"
    manager = role in GROUP_CONTENT_MANAGER_ROLES
    automation_manager = role in get_group_workflow_management_roles(settings)
    semantic_kernel = bool(settings.get("enable_semantic_kernel", False))
    file_sync_enabled = is_file_sync_enabled_for_group(settings, group_id, user_info=user_info)
    sync_enabled = manager and file_sync_enabled
    # The single availability predicate the immutable identity routes also call, so
    # the Identities section and the routes agree on one gate (Semantic Kernel or
    # File Sync). ``manager`` still gates the section, so this stays manager-only.
    identities_available, _identities_reason = group_identities_available(
        settings, group_id, user_info=user_info, file_sync_enabled=file_sync_enabled,
    )
    # The single availability predicate the immutable file source routes also call,
    # so the Sync section and the routes agree on one gate (File Sync for this
    # group). ``manager`` still gates the section, so this stays manager-only.
    file_sources_available, _file_sources_reason = group_file_sources_available(
        settings, group_id, user_info=user_info, file_sync_enabled=file_sync_enabled,
    )

    delegation_configured = semantic_kernel and bool(settings.get("allow_group_agents", False))
    delegation_allowed = delegation_configured and is_governance_access_allowed("governance_group_agents", user_id)
    # The single availability predicate the immutable agent routes also call, so
    # the Agents section and the routes agree on one gate (mirrors actions/B3).
    agents_available, agents_reason = group_agents_available(user_id, settings)
    actions_available, actions_reason = group_actions_available(user_id, settings)
    # The same one-predicate rule for the immutable-target endpoint routes (M5C).
    endpoints_available, endpoints_reason = group_endpoints_available(user_id, settings)
    workflows_enabled = is_group_workflows_enabled_for_group(settings, group_id)

    def section(enabled, can_manage=False, reason="This section is not enabled for this group.", *, viewable=None):
        # ``viewable`` overrides the status gate for the Manage sections an Owner or Admin keeps in
        # every status; every other section waits for a status that lets the caller view the group.
        visible = view_allowed if viewable is None else viewable
        available = bool(visible and enabled)
        return {
            "enabled": available,
            "can_manage": bool(available and active and can_manage),
            "reason": None if available else (status_reason if not visible else reason),
        }

    governance_reason = "Your administrator has restricted access to this capability."
    manager_reason = "Your role does not permit managing this group's connections."
    sections = {
        "documents": section(True, manager),
        "tags": section(True, manager),
        "prompts": section(True, manager),
        "agents": section(
            agents_available, automation_manager,
            agents_reason or "Group agents are not enabled.",
        ),
        "actions": section(
            actions_available, automation_manager,
            actions_reason or "Group actions are not enabled.",
        ),
        "endpoints": section(
            endpoints_available, role in GROUP_ENDPOINT_WRITE_ROLES,
            endpoints_reason or GROUP_ENDPOINTS_DISABLED_REASON,
        ),
        "workflows": section(
            workflows_enabled, automation_manager,
            "Workflows are not enabled or assigned to this group.",
        ),
        "identities": section(
            manager and identities_available, manager,
            manager_reason if not manager else "Identities require File Sync or Semantic Kernel.",
        ),
        "sync": section(
            sync_enabled, manager,
            manager_reason if not manager else "File Sync is not available for this group.",
        ),
    }
    for section_id, entry in sections.items():
        entry["group"] = WORKSPACE_SECTION_GROUPS[section_id]
    # Members (M7B) is a group-only section in the "manage" group, so the personal section
    # registry and its groups are untouched. Every member may open it in any status that
    # lets them view the group, like every other section, and the Owner and Admins keep it in
    # every status: the classic manage page shows a locked or inactive group's members to them,
    # and the membership routes check no status except to add a member, which the member list's
    # own hint withholds. Which membership controls it offers comes from that hint, never from
    # this navigation entry.
    members_manager = role in GROUP_MEMBERSHIP_MANAGER_ROLES
    sections["members"] = {
        **section(True, members_manager, viewable=bool(view_allowed or members_manager)),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Settings, Activity and Statistics (M7C) join Members in the "manage" group. Their
    # availability is the native group settings decision, so the navigation, the settings
    # read and the routes agree on one gate: Settings and both insight views open to a
    # manager (Owner or Admin), in every status, because the settings and insight routes
    # check none and the classic manage page keeps them too. A locked, inactive or
    # unrecognized status instead closes the profile and logo inside Settings, through
    # settings_management, so the view is read-only there. The controls each offers still
    # come from settings_management, never from this entry.
    manage_manager = role in GROUP_SETTINGS_MANAGER_ROLES
    manage_viewable = bool(view_allowed or manage_manager)
    manage_decisions = group_settings_decisions(role, group, settings, (user_info or {}).get("roles"))
    manage_reason = REFUSAL_MESSAGES[GROUP_MANAGER_REQUIRED]
    sections["settings"] = {
        **section(manage_manager, manage_manager, manage_reason, viewable=manage_viewable),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Case is reported only for a legal workspace. Every member may read it; who may edit comes from
    # its own read.
    if is_legal_workspace(group):
        sections["case"] = {
            **section(True, manage_manager, viewable=manage_viewable),
            "group": GROUP_MANAGE_SECTION_GROUP,
        }
    sections["activity"] = {
        **section(manage_decisions["view_activity"] is None, reason=manage_reason, viewable=manage_viewable),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Conversations is reported only while an administrator has turned the list on. Like
    # Activity, its route admits the Owner and Admins in every status. A legal workspace also has it
    # while its Owner and Admins can read its case record.
    if workspace_conversation_list_enabled(settings, "group") or case_team_may_read(group, settings):
        sections["conversations"] = {
            **section(manage_manager, reason=manage_reason, viewable=manage_viewable),
            "group": GROUP_MANAGE_SECTION_GROUP,
        }
    sections["statistics"] = {
        **section(manage_decisions["view_stats"] is None, reason=manage_reason, viewable=manage_viewable),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Links holds the chat links this group owns. Only the Owner and Admins create, list and
    # revoke them, in a status that lets them view the group, and only while chat links are on.
    sections["links"] = {
        **_links_section(section, role, settings),
        "group": CHAT_LINKS_SECTION_GROUP,
    }

    # Follow-ups is reported only while an administrator has turned it on. Every member adds
    # follow-ups and notes; what else they may do comes with each follow-up.
    if follow_ups_enabled(settings):
        sections["follow-ups"] = {**section(True, True), "group": "knowledge"}

    # Monitoring too. Every member reads its findings; who sets it up and who reviews come from its own read.
    if monitoring_enabled(settings):
        sections["monitoring"] = {**section(True, role == "Owner"), "group": "automation"}

    logo = get_workspace_logo_metadata(group)
    owner = group.get("owner") or {}
    return {
        "schema_version": 1,
        "enabled": True,
        "viewer_id": user_id,
        "scope": {"kind": "group", "id": group_id},
        "workspace": {
            "name": str(group.get("name") or "Untitled group"),
            "description": str(group.get("description") or ""),
            "owner": {
                "display_name": str(owner.get("displayName") or ""),
                "email": str(owner.get("email") or ""),
            },
            "hero_color": normalize_workspace_hero_color(group.get("heroColor")),
            "logo_url": (
                f"/api/groups/{quote(group_id, safe='')}/logo?v={logo['logoVersion']}"
                if logo["hasLogo"] else None
            ),
            "workspace_type": workspace_type(group),
            "legal_since": legal_since(group),
            "keeps_case_record": keeps_case_record(group, settings),
            "case_team_reads": case_team_may_read(group, settings),
        },
        "agreement": _agreement_state(group, user_id, settings),
        "role": role,
        "status": status,
        "archived_at": archived_at(group),
        "can_manage_workspace": role in ("Owner", "Admin"),
        "sections": sections,
        "native_delegation": {
            **section(
                delegation_allowed,
                automation_manager and bool(settings.get("allow_group_plugins", False)),
                governance_reason if delegation_configured else "Group agents are not enabled.",
            ),
            "group": "automation",
        },
        "document_permissions": {
            "can_view": bool(view_allowed),
            "can_chat": bool(view_allowed and check_group_status_allows_operation(group, "chat")[0]),
            "can_upload": bool(manager and active),
            "can_edit": bool(manager and active),
            "can_delete": bool(manager and view_allowed and check_group_status_allows_operation(group, "delete")[0]),
            "can_download": bool(
                manager and view_allowed and is_group_workspace_file_download_enabled(settings, group)
            ),
        },
        "document_queries": {
            "sort_fields": [
                "_ts", "file_name", "title", "upload_date", "file_size",
                "number_of_pages", "version", "document_classification",
            ],
            "facets": True,
            "places": True,
        },
        "document_management": {
            "schema_version": 1,
            "operations": group_document_management_operations(
                group, role, settings,
                download_enabled=is_group_workspace_file_download_enabled(settings, group),
            ),
        },
        "document_collaboration": {
            "schema_version": 1,
            "operations": group_document_collaboration_operations(group, role, settings),
        },
        # The authorization every group-scoped /api/content-screening route checks
        # (content_screening.permissions.assert_scope_access): the group's Owner, Admin or
        # DocumentManager, in any status, since those routes check none. The Documents
        # section offers the screening controls from it, so it never shows a member controls
        # the server would refuse. Whether scans can start is still the screening
        # configuration's decision, which the controls read for themselves.
        "screening_management": {
            "schema_version": 1,
            "operations": ["manage"] if role in SCREENING_REVIEW_ROLES else [],
        },
        "prompt_management": {
            "schema_version": 1,
            "operations": group_prompt_management_operations(group, role, settings),
        },
        "action_management": {
            "schema_version": 1,
            "operations": group_action_management_operations(
                user_id, group, role, settings, available=actions_available,
            ),
        },
        "agent_management": {
            "schema_version": 1,
            "operations": group_agent_management_operations(
                user_id, group, role, settings, available=agents_available,
            ),
        },
        "identity_management": {
            "schema_version": 1,
            "operations": group_identity_management_operations(
                role, group, settings, available=identities_available,
            ),
        },
        "endpoint_management": {
            "schema_version": 1,
            "operations": group_endpoint_management_operations(
                user_id, group, role, settings, available=endpoints_available,
            ),
        },
        "file_source_management": {
            "schema_version": 1,
            "operations": group_file_source_management_operations(
                role, group, settings, available=file_sources_available,
            ),
        },
        # The workflow operations the V2 section offers, from the roles the /api/group/workflows
        # routes check: run and cancel for every member (GROUP_WORKFLOW_MEMBER_ROLES), create,
        # edit and delete for the workflow management roles. Active groups only, as the section's
        # controls have always been; the routes themselves check no status.
        "workflow_management": {
            "schema_version": 1,
            "operations": group_workflow_management_operations(
                role, group, available=bool(view_allowed and workflows_enabled), manager=automation_manager,
            ),
        },
        # The decision the native group settings routes enforce and their settings read
        # publishes; the header offers Settings from it without an extra read.
        "settings_management": build_group_settings_management(
            role, group, settings, (user_info or {}).get("roles"),
        ),
    }


def build_public_workspace_context(user_id, workspace_id, settings, *, user_info=None):
    """Resolve one explicit public workspace without reading or changing active preferences.

    This is the read-only M3A slice. The workspace is always taken from the caller's
    explicit target, never from a stored active-workspace preference, and this context
    is an interface hint only: every document route reauthorizes independently.
    """
    if (
        not isinstance(workspace_id, str)
        or not workspace_id
        or workspace_id in (".", "..")
        or workspace_id != workspace_id.strip()
        or INVALID_SCOPE_ID.search(workspace_id)
    ):
        raise WorkspaceContextError("Invalid public workspace identifier.", 400)
    if not user_id or not settings.get("enable_public_workspaces", False):
        raise WorkspaceContextError("Public workspaces are unavailable.", 403)

    workspace = find_public_workspace_by_id(workspace_id)
    if not workspace:
        raise WorkspaceContextError("The selected public workspace was not found.", 404)
    role = get_user_role_in_public_workspace(workspace, user_id)
    if role not in PUBLIC_READER_ROLES:
        raise WorkspaceContextError("You do not have access to the selected public workspace.", 403)

    stored_status = workspace.get("status", "active")
    status = stored_status if stored_status in PUBLIC_STATUSES else "unknown"
    view_allowed, status_reason = check_public_workspace_status_allows_operation(workspace, "view")
    if status == "unknown":
        view_allowed = False
        status_reason = "This workspace's status is not recognized. Contact an administrator."
    active = status == "active"
    manager = role in PUBLIC_CONTENT_MANAGER_ROLES

    # File Sync is the sole consumer of a public workspace's identities and the only
    # gate on its file sources, so resolve it once here and share it with both
    # availability predicates -- exactly the ones the immutable identity and file
    # source routes call, so the sections, the projections and the routes agree.
    file_sync_enabled = is_file_sync_enabled_for_public_workspace(
        settings, workspace_id, user_info=user_info,
    )
    identities_available, _identities_reason = public_identities_available(
        settings, workspace_id, user_info=user_info, file_sync_enabled=file_sync_enabled,
    )
    file_sources_available, _file_sources_reason = public_file_sources_available(
        settings, workspace_id, user_info=user_info, file_sync_enabled=file_sync_enabled,
    )

    def section(enabled, can_manage=False, reason="This section is not available for this public workspace.", *, viewable=None):
        # ``viewable`` overrides the status gate for the Manage sections the classic manage page
        # keeps for the people it names in every status; every other section waits for a status
        # that lets the caller view the workspace.
        visible = view_allowed if viewable is None else viewable
        available = bool(visible and enabled)
        return {
            "enabled": available,
            "can_manage": bool(available and active and can_manage),
            "reason": None if available else (status_reason if not visible else reason),
        }

    # Public workspaces offer document browsing and management, a tag vocabulary a manager of an
    # active workspace maintains and every reader browses (the group's Tags rule), a prompts
    # library (M9C), and -- from M10B -- identities and file sources that a manager of an active
    # workspace manages, both gated on File Sync for this workspace. Sections public workspaces
    # will never have -- agents, actions, endpoints and workflows -- are left out of the registry
    # entirely rather than shown as "not available yet".
    connections_manager_reason = "Your role does not permit managing this public workspace's connections."
    sections = {
        "documents": section(True, manager),
        "tags": section(True, manager),
        "prompts": section(True, manager),
        "identities": section(
            manager and identities_available, manager,
            connections_manager_reason if not manager else PUBLIC_IDENTITIES_UNAVAILABLE_REASON,
        ),
        "sync": section(
            manager and file_sources_available, manager,
            connections_manager_reason if not manager else PUBLIC_FILE_SOURCES_UNAVAILABLE_REASON,
        ),
    }
    for section_id, entry in sections.items():
        entry["group"] = WORKSPACE_SECTION_GROUPS[section_id]
    # Members (M10A) is a public management section in the "manage" group, mirroring the
    # group Members section (M7B). Every member may open it in any status that lets them
    # view the workspace, like every other section, and the Owner and Admins keep it in every
    # status: the classic manage page shows a locked or inactive workspace's members to them, and
    # the membership routes check no status except to add a member or change a role, which the
    # member list's own hint withholds. Which membership controls it offers comes from
    # membership_management and each member row's actions, never from this navigation entry.
    # The public section registry keeps its own ids (M9A); "members" sits in the shared "manage"
    # group without touching the personal or group registries.
    members_manager = role in PUBLIC_MEMBERSHIP_MANAGER_ROLES
    sections["members"] = {
        **section(True, members_manager, viewable=bool(view_allowed or members_manager)),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Settings, Activity and Statistics (M10C) join Members in the "manage" group. Their
    # availability is the native public settings decision, so the navigation, the settings read
    # and the routes agree on one gate: Settings opens to the owner or an admin, Activity to the
    # owner or an admin, and Statistics to any stored role, in every status, because the settings
    # and insight routes check none and the classic manage page keeps them too. A locked,
    # inactive or unrecognized status instead closes the profile and logo inside Settings, through
    # settings_management, so the view is read-only there. Anyone the decision doesn't admit still
    # meets the status's reason while the workspace can't be viewed. The controls each offers
    # still come from settings_management, never from these entries.
    settings_decisions = public_settings_decisions(role, workspace, settings)
    settings_manager = role in PUBLIC_SETTINGS_MANAGER_ROLES
    activity_allowed = settings_decisions["view_activity"] is None
    statistics_allowed = settings_decisions["view_stats"] is None
    settings_manager_reason = PUBLIC_SETTINGS_REFUSAL_MESSAGES[PUBLIC_MANAGER_REQUIRED]
    sections["settings"] = {
        **section(
            settings_manager, settings_manager, settings_manager_reason,
            viewable=bool(view_allowed or settings_manager),
        ),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    sections["activity"] = {
        **section(activity_allowed, reason=settings_manager_reason, viewable=bool(view_allowed or activity_allowed)),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Conversations is reported only while an administrator has turned the list on, and opens to
    # the people Settings opens to, as its route does.
    if workspace_conversation_list_enabled(settings, "public"):
        sections["conversations"] = {
            **section(
                settings_manager, reason=settings_manager_reason,
                viewable=bool(view_allowed or settings_manager),
            ),
            "group": GROUP_MANAGE_SECTION_GROUP,
        }
    sections["statistics"] = {
        **section(
            statistics_allowed,
            reason=PUBLIC_SETTINGS_REFUSAL_MESSAGES[PUBLIC_MEMBER_REQUIRED],
            viewable=bool(view_allowed or statistics_allowed),
        ),
        "group": GROUP_MANAGE_SECTION_GROUP,
    }
    # Links holds the chat links this public workspace owns, managed by its owner and admins.
    sections["links"] = {
        **_links_section(section, role, settings),
        "group": CHAT_LINKS_SECTION_GROUP,
    }

    logo = get_workspace_logo_metadata(workspace)
    owner = workspace.get("owner") or {}
    return {
        "schema_version": 1,
        "enabled": True,
        "viewer_id": user_id,
        "scope": {"kind": "public", "id": workspace_id},
        "workspace": {
            "name": str(workspace.get("name") or "Untitled workspace"),
            "description": str(workspace.get("description") or ""),
            "owner": {
                "display_name": str(owner.get("displayName") or ""),
                "email": str(owner.get("email") or ""),
            },
            "hero_color": normalize_workspace_hero_color(workspace.get("heroColor")),
            "logo_url": (
                f"/api/public_workspaces/{quote(workspace_id, safe='')}/logo?v={logo['logoVersion']}"
                if logo["hasLogo"] else None
            ),
        },
        "role": role,
        "status": status,
        "can_manage_workspace": role in ("Owner", "Admin"),
        "sections": sections,
        "document_permissions": {
            "can_view": bool(view_allowed),
            "can_chat": bool(view_allowed and check_public_workspace_status_allows_operation(workspace, "chat")[0]),
            "can_upload": bool(manager and active),
            "can_edit": bool(manager and active),
            "can_delete": bool(
                manager and view_allowed
                and check_public_workspace_status_allows_operation(workspace, "delete")[0]
            ),
            "can_download": bool(
                view_allowed and is_public_workspace_file_download_enabled(settings, workspace)
            ),
        },
        "document_management": {
            "schema_version": 1,
            "operations": public_document_capabilities(
                workspace, role, settings,
                download_enabled=is_public_workspace_file_download_enabled(settings, workspace),
            ),
        },
        "document_collaboration": {
            "schema_version": 1,
            "operations": public_document_collaboration_operations(workspace, role, settings),
        },
        "prompt_management": {
            "schema_version": 1,
            "operations": public_prompt_management_operations(workspace, role, settings),
        },
        "identity_management": {
            "schema_version": 1,
            "operations": public_identity_management_operations(
                role, workspace, settings, available=identities_available,
            ),
        },
        "file_source_management": {
            "schema_version": 1,
            "operations": public_file_source_management_operations(
                role, workspace, settings, available=file_sources_available,
            ),
        },
        # Membership (M10A) advertises the management operations this caller may perform on
        # the workspace, on the same terms as the native member-list envelope. It is a hint
        # only: every membership route reauthorizes on a fresh copy. The group context has
        # no equivalent top-level field; the group front end reads these operations from the
        # member-list response instead, so this is a deliberate public-only addition.
        "membership_management": {
            "schema_version": 1,
            "operations": public_membership_operations(role, workspace, settings),
        },
        "document_queries": {
            "sort_fields": [
                "_ts", "file_name", "title", "upload_date", "file_size",
                "number_of_pages", "version", "document_classification",
            ],
            "facets": True,
            "places": True,
        },
        # The decision the native public settings and insights routes enforce and their
        # settings read publishes (M10C), so the workspace can offer Settings, Activity and
        # Statistics without another read.
        "settings_management": build_public_settings_management(role, workspace, settings),
    }
