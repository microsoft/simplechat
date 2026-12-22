# public_workspace.py
"""
Closed HTTP fixtures for the real V2 public workspace shell.
Version: 0.261.448
Implemented in: 0.261.132
Every context carries the server's document_management hint, as build_public_workspace_context
sends it: 0.261.167
Every context is the real builder's, held to it by
functional_tests/test_public_context_fixture_parity.py: 0.261.168
Its prompts section opens and every context carries the server's prompt_management hint: 0.261.178
Its identities and sync sections and their management hints, gated on File Sync: 0.261.182
The context carries the native membership hint and its Members manage section: 0.261.179
Every context carries the server's settings_management hint (M10C): 0.261.185
Its Settings, Activity and Statistics manage sections and the settings switches (M10C R5): 0.261.185
Its Tags section opens, as the group's does: 0.261.448
Its Manage sections stay open in every status to the people the classic manage page keeps them for
(the owner and admins; statistics also for a document manager): 0.261.448

The public surface mirrors the group shell. Its documents, tags and prompts sections are open, and a
manager role can be granted document management, the generated-artifact review and prompt
management. From M10B, a File-Sync deployment also opens read-only identities and file sources that
a manager of an active workspace manages. It never advertises native delegation, and every document,
prompt or connection read or operation carries its workspace id in the request path rather than an
active selection.
"""

import copy
import re
from urllib.parse import unquote, urlsplit

import pytest

from ui_tests.fixtures.workspace_authoring import (
    OWNER_ID, SPA_INDEX, WorkspaceAuthoringFixture, connect_options,  # noqa: F401
    personal_scope_leak,
)


PUBLIC_MANAGER_ROLES = ("Owner", "Admin", "DocumentManager")
# Every reader of a public workspace, mirroring the server's PUBLIC_DOCUMENT_READER_ROLES:
# the managers plus the plain User, all of whom may download when downloads are enabled.
PUBLIC_READER_ROLES = (*PUBLIC_MANAGER_ROLES, "User")
# The statuses the builder recognizes; it reports any other as "unknown". A workspace is viewable in
# the first three.
PUBLIC_STATUSES = ("active", "locked", "upload_disabled", "inactive")
PUBLIC_VIEWABLE_STATUSES = ("active", "locked", "upload_disabled")
# functions_public_document_policy.PUBLIC_DOCUMENT_OPERATIONS, in the server's order.
PUBLIC_DOCUMENT_OPERATIONS = (
    "upload", "edit_metadata", "tag_documents", "manage_tags",
    "delete", "download", "extract_metadata", "reprocess",
)
# functions_public_document_policy.PUBLIC_DOCUMENT_COLLABORATION_OPERATIONS, in the server's order.
PUBLIC_DOCUMENT_COLLABORATION_OPERATIONS = ("inspect", "approve_artifact", "reject_artifact", "cancel_artifact")
# functions_public_prompt_policy.PUBLIC_PROMPT_OPERATIONS, in the server's order.
PUBLIC_PROMPT_OPERATIONS = ("create", "edit", "delete")
# functions_public_identity_policy.PUBLIC_IDENTITY_OPERATIONS, in the server's order.
PUBLIC_IDENTITY_OPERATIONS = ("create", "edit", "delete")
# functions_public_file_source_policy.PUBLIC_FILE_SOURCE_OPERATIONS, in the server's order.
PUBLIC_FILE_SOURCE_OPERATIONS = ("create", "edit", "delete", "sync", "test")
# functions_public_membership_policy.PUBLIC_MEMBERSHIP_OPERATIONS, in the server's order.
PUBLIC_MEMBERSHIP_OPERATIONS = ("add_member", "review_requests", "change_role", "remove_member", "transfer_ownership")
# The statuses that let members be added or promoted (functions_public_membership_policy).
PUBLIC_MEMBER_ADD_STATUSES = ("active", "upload_disabled")
# functions_public_settings_policy.PUBLIC_SETTINGS_OPERATIONS, in the server's order, and the statuses in
# which the profile and logo can change (PUBLIC_SETTINGS_WRITABLE_STATUSES).
PUBLIC_SETTINGS_OPERATIONS = (
    "edit_name", "edit_description", "edit_color", "edit_logo", "edit_downloads", "edit_retention",
    "edit_knowledge_graph", "view_activity", "view_stats", "view_file_count",
)
PUBLIC_SETTINGS_WRITABLE_STATUSES = ("active", "upload_disabled")
SECTION_GROUPS = {
    "documents": "knowledge", "tags": "knowledge", "sync": "knowledge", "prompts": "knowledge",
    "identities": "connections",
}
# Members joins the content sections in the shared "manage" group (M10A).
PUBLIC_MANAGE_SECTION_GROUP = "manage"
# The texts build_public_workspace_context sends: why a workspace's status closes every section
# (check_public_workspace_status_allows_operation's "view").
PUBLIC_INACTIVE_REASON = "This public workspace is inactive. Access is restricted to administrators."
PUBLIC_STATUS_UNKNOWN_REASON = "This workspace's status is not recognized. Contact an administrator."
# The connections reasons build_public_workspace_context sends for the identities and sync sections
# (M10B): File Sync is the sole gate, so a manager sees the "requires File Sync" text and a reader the
# manager-only text. functions_public_identity_policy.PUBLIC_IDENTITIES_UNAVAILABLE_REASON and
# functions_public_file_source_policy.PUBLIC_FILE_SOURCES_UNAVAILABLE_REASON.
PUBLIC_IDENTITIES_UNAVAILABLE_REASON = "Identities require File Sync."
PUBLIC_FILE_SOURCES_UNAVAILABLE_REASON = "File sources require File Sync."
PUBLIC_CONNECTIONS_MANAGER_REASON = "Your role does not permit managing this public workspace's connections."
# The context route's refusals. The builder's access refusal is unreachable under today's role rules
# (every authenticated caller reads a public workspace as at least a User); the fixture keeps it as a
# client robustness scenario.
PUBLIC_CONTEXT_NOT_FOUND_ERROR = "The selected public workspace was not found."
PUBLIC_CONTEXT_DENIED_ERROR = "You do not have access to the selected public workspace."
# The reviewed refusal texts the builder gives a closed Settings, Activity or Statistics section
# (M10C), verbatim from functions_public_settings_policy.PUBLIC_SETTINGS_REFUSAL_MESSAGES.
PUBLIC_SETTINGS_MANAGER_REASON = "Only the workspace owner or an admin can do this."
PUBLIC_SETTINGS_MEMBER_REASON = "Only the workspace owner, an admin or a document manager can do this."
# chat_link_contract.CHAT_LINKS_MANAGER_REASON, which test_public_context_fixture_parity checks.
PUBLIC_CHAT_LINKS_MANAGER_REASON = "Only this workspace's owner and admins manage its links."


def public_document_management(role, status, *, download_enabled=True):
    """`public_document_capabilities` for a deployment that extracts metadata. The server sends
    this hint in every public context: a manager commands the management operations, and any reader
    -- including a plain User, mirroring classic public downloads -- may `download` when file
    downloads are enabled, exactly as the server threads `download_enabled=` into the helper."""
    operations = set()
    if status in PUBLIC_VIEWABLE_STATUSES:
        if download_enabled and role in PUBLIC_READER_ROLES:
            operations.add("download")
        if role in PUBLIC_MANAGER_ROLES:
            if status == "active":
                operations.update({"upload", "edit_metadata", "tag_documents", "manage_tags", "extract_metadata"})
            if status in ("active", "upload_disabled"):
                operations.update({"delete", "reprocess"})
    return {
        "schema_version": 1,
        "operations": [operation for operation in PUBLIC_DOCUMENT_OPERATIONS if operation in operations],
    }


def public_document_collaboration(role, status):
    """`public_document_collaboration_operations`: any reader inspects a viewable workspace's
    generated artifacts and cancels their own request while it takes changes; a manager also rejects
    then, and approves only while the workspace is active."""
    operations = set()
    if status in PUBLIC_VIEWABLE_STATUSES:
        operations.add("inspect")
        if status in ("active", "upload_disabled"):
            operations.add("cancel_artifact")
            if role in PUBLIC_MANAGER_ROLES:
                operations.add("reject_artifact")
                if status == "active":
                    operations.add("approve_artifact")
    return {
        "schema_version": 1,
        "operations": [operation for operation in PUBLIC_DOCUMENT_COLLABORATION_OPERATIONS if operation in operations],
    }


def public_prompt_management(role, status):
    """`public_prompt_management_operations`: a manager of an active workspace creates, edits and
    deletes prompts. No status but active permits a write, and a reader gets nothing. The server
    sends this hint in every public context from M9C on."""
    operations = []
    if role in PUBLIC_MANAGER_ROLES and status == "active":
        operations = list(PUBLIC_PROMPT_OPERATIONS)
    return {"schema_version": 1, "operations": operations}


def public_identity_management(role, status, file_sync):
    """`public_identity_management_operations`: a manager of an active workspace creates, edits and
    deletes identities, but only when File Sync is enabled for the workspace (its sole consumer). No
    status but active permits a write, and a reader gets nothing. The server sends this hint in every
    public context from M10B on."""
    operations = []
    if file_sync and role in PUBLIC_MANAGER_ROLES and status == "active":
        operations = list(PUBLIC_IDENTITY_OPERATIONS)
    return {"schema_version": 1, "operations": operations}


def public_file_source_management(role, status, file_sync):
    """`public_file_source_management_operations`: a manager of an active workspace creates, edits,
    deletes, syncs and tests file sources, but only when File Sync is enabled for the workspace. No
    status but active permits a write, and a reader gets nothing. The server sends this hint in every
    public context from M10B on."""
    operations = []
    if file_sync and role in PUBLIC_MANAGER_ROLES and status == "active":
        operations = list(PUBLIC_FILE_SOURCE_OPERATIONS)
    return {"schema_version": 1, "operations": operations}


def public_membership_management(role, status):
    """`public_membership_operations` for the modelled deployment (public workspaces on). A manager
    reviews requests and removes members in any status, and adds or changes roles only while the
    workspace takes members; the owner also transfers ownership. A reader gets nothing. Only the
    Owner and Admins manage membership -- a DocumentManager is a member, not a manager, here."""
    operations = set()
    if role in ("Owner", "Admin"):
        operations.update({"review_requests", "remove_member"})
        if status in PUBLIC_MEMBER_ADD_STATUSES:
            operations.update({"add_member", "change_role"})
    if role == "Owner":
        operations.add("transfer_ownership")
    return {
        "schema_version": 1,
        "operations": [operation for operation in PUBLIC_MEMBERSHIP_OPERATIONS if operation in operations],
    }


def public_settings_management(role, status, *, downloads_admin=True, retention_enabled=False,
                               knowledge_graph_allowed=False):
    """`build_public_settings_management` for the modelled deployment, which allows the administrator's
    public downloads and has public retention policies and the knowledge graph off; a settings variant
    passes the switches. The owner also turns the knowledge graph on, when it is allowed.
    The owner edits the profile and logo in an active or upload-disabled workspace; the owner and admins
    edit downloads and retention when each switch is on, and read the activity; any stored role reads the
    statistics; and the owner reads the document count."""
    owner = role == "Owner"
    manager = role in ("Owner", "Admin")
    if not owner:
        profile = "public_workspace_owner_required"
    elif status not in PUBLIC_SETTINGS_WRITABLE_STATUSES:
        profile = "public_workspace_status_unavailable"
    else:
        profile = None
    decisions = {operation: profile for operation in ("edit_name", "edit_description", "edit_color", "edit_logo")}
    if not manager:
        decisions["edit_downloads"] = "public_workspace_manager_required"
    else:
        decisions["edit_downloads"] = None if downloads_admin else "public_workspace_downloads_not_enabled"
    if not manager:
        decisions["edit_retention"] = "public_workspace_manager_required"
    else:
        decisions["edit_retention"] = None if retention_enabled else "public_workspace_retention_disabled"
    if not owner:
        decisions["edit_knowledge_graph"] = "public_workspace_owner_required"
    else:
        decisions["edit_knowledge_graph"] = (
            None if knowledge_graph_allowed else "public_workspace_knowledge_graph_not_enabled"
        )
    decisions["view_activity"] = None if manager else "public_workspace_manager_required"
    decisions["view_stats"] = None if role in PUBLIC_MANAGER_ROLES else "public_workspace_member_required"
    decisions["view_file_count"] = None if owner else "public_workspace_owner_required"
    return {
        "schema_version": 1,
        "operations": [operation for operation in PUBLIC_SETTINGS_OPERATIONS if decisions[operation] is None],
        "reasons": {
            operation: decisions[operation] for operation in PUBLIC_SETTINGS_OPERATIONS
            if decisions[operation] is not None
        },
    }


def public_context(identifier, name, *, status="active", role="User", viewer=OWNER_ID, file_sync=False,
                   allow_public_workspace_file_downloads=True, enable_retention_policy_public=False,
                   disable_file_downloads=False, enable_knowledge_graph=False):
    """`build_public_workspace_context` for the modelled deployment: public workspaces, metadata
    extraction and the administrator's public downloads on, and public retention off.

    `file_sync` toggles File Sync for the workspace, which is the sole gate on the identities and sync
    sections and their management hints (M10B); it is off in the base deployment and turned on by the
    connection suites' fixtures.

    The settings suite (M10C) passes the two settings switches, each named for the server setting it
    stands for, and the workspace's own download switch, so its hint and its handlers agree: whether the
    administrator allows this workspace's downloads, whether public retention is on, and whether the
    workspace turned its downloads off. Downloads need both the administrator's switch and the
    workspace's, as `is_public_workspace_file_download_enabled` decides."""
    status = status if status in PUBLIC_STATUSES else "unknown"
    readable = status in PUBLIC_VIEWABLE_STATUSES
    manager = role in PUBLIC_MANAGER_ROLES
    downloads_enabled = bool(allow_public_workspace_file_downloads and not disable_file_downloads)
    status_reason = None if readable else PUBLIC_INACTIVE_REASON if status == "inactive" else PUBLIC_STATUS_UNKNOWN_REASON

    def gate(enabled_flag, unavailable_reason):
        """One section entry, mirroring the builder's `section()`: a status that closes viewing wins
        over the section's own reason, and management needs an active workspace and a manager role."""
        enabled = readable and bool(enabled_flag)
        return {
            "enabled": enabled,
            "can_manage": bool(enabled and status == "active" and manager),
            "reason": None if enabled else (status_reason if not readable else unavailable_reason),
        }
    # Documents, tags and prompts open; a manager of an active workspace manages any of them. Identities
    # and sync are gated solely on File Sync for the workspace and are manager-only.
    sections = {
        "documents": {"group": "knowledge", **gate(True, None)},
        "tags": {"group": "knowledge", **gate(True, None)},
        "prompts": {"group": "knowledge", **gate(True, None)},
        "identities": {"group": "connections", **gate(
            manager and file_sync,
            PUBLIC_IDENTITIES_UNAVAILABLE_REASON if manager else PUBLIC_CONNECTIONS_MANAGER_REASON,
        )},
        "sync": {"group": "knowledge", **gate(
            manager and file_sync,
            PUBLIC_FILE_SOURCES_UNAVAILABLE_REASON if manager else PUBLIC_CONNECTIONS_MANAGER_REASON,
        )},
    }
    # Members (M10A) opens in any viewable status, and in every status for the owner and admins, as the
    # classic manage page keeps it for them; its can_manage is navigation only, gated on an active
    # workspace and a manager role like the server's section(True, manager).
    members_manager = role in ("Owner", "Admin")
    members_open = readable or members_manager
    sections["members"] = {
        "group": PUBLIC_MANAGE_SECTION_GROUP, "enabled": members_open,
        "can_manage": bool(members_open and status == "active" and members_manager),
        "reason": None if members_open else status_reason,
    }
    # Settings, Activity and Statistics (M10C) join Members, as the server builds them: Settings and
    # Activity open to the owner or an admin, Statistics to any stored role, in every status, because the
    # routes behind them check none. Anyone the decision doesn't admit meets the status's reason while the
    # workspace can't be viewed, and the role's reason otherwise. Only Settings carries can_manage
    # (navigation only); the controls come from settings_management.
    settings_manager = role in ("Owner", "Admin")
    for section_id, opens, can_manage, reason in (
        ("settings", settings_manager, settings_manager, PUBLIC_SETTINGS_MANAGER_REASON),
        ("activity", settings_manager, False, PUBLIC_SETTINGS_MANAGER_REASON),
        ("statistics", role in PUBLIC_MANAGER_ROLES, False, PUBLIC_SETTINGS_MEMBER_REASON),
    ):
        sections[section_id] = {
            "group": PUBLIC_MANAGE_SECTION_GROUP, "enabled": opens,
            "can_manage": bool(opens and status == "active" and can_manage),
            "reason": None if opens else status_reason or reason,
        }
    # Links (the chat links the workspace owns) sits in the "sharing" group and opens to the owner and
    # admins in a status that can be viewed, as build_public_workspace_context builds it.
    links_open = readable and role in ("Owner", "Admin")
    sections["links"] = {
        "group": "sharing", "enabled": links_open,
        "can_manage": bool(links_open and status == "active"),
        "reason": None if links_open else status_reason or PUBLIC_CHAT_LINKS_MANAGER_REASON,
    }
    # The knowledge graph section is left out, not closed, until administrators allow the workspace. It
    # opens to every reader; can_manage is the owner's and admins', not a document manager's.
    if enable_knowledge_graph:
        sections["graph"] = {"group": "knowledge", **gate(True, None)}
        sections["graph"]["can_manage"] = sections["graph"]["can_manage"] and settings_manager
    return {
        "schema_version": 1, "enabled": True, "viewer_id": viewer,
        "scope": {"kind": "public", "id": identifier},
        "workspace": {
            "name": name, "description": f"Published knowledge for {name}.",
            "owner": {"display_name": f"{name} owner", "email": "owner@example.test"},
            "hero_color": "#0078d4", "logo_url": None,
        },
        "role": role, "status": status, "can_manage_workspace": role in ("Owner", "Admin"),
        "sections": sections,
        "document_permissions": {
            "can_view": readable, "can_chat": readable,
            "can_upload": manager and status == "active",
            "can_edit": manager and status == "active",
            "can_delete": manager and status in ("active", "upload_disabled"),
            "can_download": readable and downloads_enabled,
        },
        "document_queries": {
            "sort_fields": [
                "_ts", "file_name", "title", "upload_date", "file_size",
                "number_of_pages", "version", "document_classification",
            ],
            "facets": True, "places": True,
        },
        "document_management": public_document_management(role, status, download_enabled=downloads_enabled),
        "document_collaboration": public_document_collaboration(role, status),
        "prompt_management": public_prompt_management(role, status),
        "identity_management": public_identity_management(role, status, file_sync),
        "file_source_management": public_file_source_management(role, status, file_sync),
        "membership_management": public_membership_management(role, status),
        "settings_management": public_settings_management(
            role, status, downloads_admin=allow_public_workspace_file_downloads,
            retention_enabled=enable_retention_policy_public, knowledge_graph_allowed=enable_knowledge_graph,
        ),
    }


class PublicWorkspaceFixture(WorkspaceAuthoringFixture):
    def __init__(self, page, *, active_workspace=None):
        super().__init__(page)
        self.public_enabled = True
        self.viewer_id = OWNER_ID
        self.active_workspace = active_workspace
        self.workspaces = {
            "pub-a": public_context("pub-a", "Research library"),
            "pub-b": public_context("pub-b", "Read-only library"),
        }
        self.denied_workspaces = set()
        self.set_active_failures = set()
        self.classic_visits = []

    def _bootstrap(self):
        payload = super()._bootstrap()
        payload["user"]["id"] = self.viewer_id
        payload["features"]["enable_public_workspaces"] = self.public_enabled
        payload["scope"].update({
            "active_public_workspace_id": self.active_workspace,
            "public_workspaces": [
                {"id": workspace_id, "name": context["workspace"]["name"]}
                for workspace_id, context in self.workspaces.items()
            ],
        })
        return payload

    def _route(self, route):
        parsed = urlsplit(route.request.url)
        path = unquote(parsed.path)
        if route.request.method == "GET":
            if path == "/v2/settings" or path.startswith("/v2/public"):
                route.fulfill(path=str(SPA_INDEX), content_type="text/html")
                return
            if path in ("/public_workspaces", "/public_directory", "/profile"):
                self.classic_visits.append((path, self.active_workspace))
                route.fulfill(content_type="text/html", body="<html><body>Classic handoff target</body></html>")
                return
        super()._route(route)

    def _dispatch(self, route, entry):
        path, method = entry.path, entry.method
        leak = personal_scope_leak(path, entry.query)
        if leak:
            # A public workspace page must never read a personal-scope resource. Record it so
            # assert_clean() fails rather than the base fixture silently answering it.
            self.unexpected_requests.append(f"{method} {path} ({leak} from a public page)")
            self._json(route, {"error": "Personal-scope reads are not available on public pages."}, 500)
            return
        match = re.fullmatch(
            r"/api/public-workspaces/([^/]+)/(documents/facets|documents/tags|prompts|membership/members|identities|file-sources)",
            path,
        )
        if method == "GET" and match:
            workspace_id, resource = match.groups()
            assert workspace_id in self.workspaces
            if resource == "documents/facets":
                payload = {
                    "total": 0, "untagged": 0, "processing": 0, "errors": 0,
                    "recent": 0, "shared_with_me": 0, "by_tag": {}, "by_classification": {},
                }
            elif resource == "documents/tags":
                payload = {"tags": []}
            elif resource in ("prompts", "membership/members") and entry.query.get("page_size") == ["1"]:
                payload = {"page": 1, "page_size": 1, "total_count": 0}
                if resource == "prompts":
                    payload["prompts"] = []
                else:
                    payload.update({
                        "members": [],
                        "membership_management": {"schema_version": 1, "operations": []},
                    })
            elif resource == "identities":
                payload = {"identities": []}
            elif resource == "file-sources":
                payload = {"file_sources": []}
            else:
                super()._dispatch(route, entry)
                return
            self._json(route, payload)
            return
        if path == "/api/public_workspaces/directory" and method == "GET":
            # The V2 picker and settings tab now share the native directory route (M9A commit 4).
            # This suite only needs the request answered with a valid page; the directory page's own
            # fixture (public_directory.py) intercepts this path first for the directory-specific
            # projection, so the two never collide.
            term = entry.query.get("search", [""])[0].lower()
            page = int(entry.query.get("page", ["1"])[0])
            size = int(entry.query.get("page_size", ["25"])[0])
            workspaces = [
                {
                    "id": workspace_id, "name": context["workspace"]["name"],
                    "description": context["workspace"]["description"],
                    "isActive": workspace_id == self.active_workspace, "status": context["status"],
                }
                for workspace_id, context in self.workspaces.items()
                if workspace_id not in self.denied_workspaces
                and term in f'{context["workspace"]["name"]} {context["workspace"]["description"]}'.lower()
            ]
            self._json(route, {
                "workspaces": workspaces[(page - 1) * size:page * size],
                "page": page, "page_size": size, "total_count": len(workspaces),
            })
        elif path.startswith("/api/v2/workspaces/public/") and method == "GET":
            workspace_id = path.rsplit("/", 1)[-1]
            if workspace_id in self.denied_workspaces:
                self._json(route, {"error": PUBLIC_CONTEXT_DENIED_ERROR}, 403)
            elif workspace_id not in self.workspaces:
                self._json(route, {"error": PUBLIC_CONTEXT_NOT_FOUND_ERROR}, 404)
            else:
                payload = copy.deepcopy(self.workspaces[workspace_id])
                payload["viewer_id"] = self.viewer_id
                self._json(route, payload)
        elif path == "/api/public_workspaces/setActive" and method == "PATCH":
            workspace_id = entry.body["workspaceId"]
            if workspace_id in self.set_active_failures:
                self._json(route, {"error": "The active public workspace could not be saved."}, 403)
            elif workspace_id in self.denied_workspaces or workspace_id not in self.workspaces:
                self._json(route, {"error": "Unavailable public workspace."}, 403)
            else:
                self.active_workspace = workspace_id
                self._json(route, {"message": "Active public workspace saved."})
        else:
            super()._dispatch(route, entry)


@pytest.fixture
def public_ui(page):
    fixture = PublicWorkspaceFixture(page)
    yield fixture
    fixture.assert_clean()
