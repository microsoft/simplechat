#!/usr/bin/env python3
# test_workspace_membership_field_access.py

"""
Functional test for group workspace membership field access.
Version: 1.0.157
Implemented in: 1.0.156

This test ensures that group workspace membership fields are read only through
the workspace membership module, with exact exceptions for unrelated documents.
"""

import ast
from collections import Counter
from pathlib import Path
import re

import pytest


APP_ROOT = (
    Path(__file__).resolve().parents[1]
    / "application"
    / "single_app"
)
MEMBERSHIP_KEYS = {
    "users",
    "admins",
    "documentManagers",
    "pendingUsers",
}
COSMOS_FIELD_MARKERS = (
    "c.users",
    "c.admins",
    "c.documentManagers",
    "c.pendingUsers",
)
ALLOWLIST = {
    (
        "admin_settings_fields.py",
        "<module>",
    ): (
        (
            "['migrate', 'migration', 'destination', 'target', 'users', 'groups', "
            "'public workspaces', 'preflight', 'review', 'mirror', 'catch up', "
            "'baseline', 'ru boost', 'writer freeze']",
        ),
        "The users string is an admin-search keyword for data migration.",
    ),
    (
        "content_screening/permissions.py",
        "_public_workspace_reviewer_candidates",
    ): (
        (("('admins', 'documentManagers')"),),
        "The helper reads only public workspace reviewer fields.",
    ),
    (
        "functions_approvals.py",
        "create_approval_request",
    ): (
        ("workspace['owner']",),
        "The write normalizes an approval record's public workspace owner.",
    ),
    (
        "functions_control_center_dashboard.py",
        "<module>",
    ): (
        (
            "('users', 'user_id')",
            "('users', 'groups', 'public_workspaces')",
            "{'user': 'users', 'group': 'groups', 'public_workspace': 'public_workspaces'}",
        ),
        "The users strings name dashboard entity categories, not workspace members.",
    ),
    (
        "functions_chat_links.py",
        "_normalize_record",
    ): (
        (
            "{'id': reference, 'record_type': CHAT_LINK_RECORD_TYPE, "
            "'schema_version': schema_version, 'created_by_user_id': creator_id, "
            "'created_by_display_name': display_name or None, 'created_at': "
            "iso_utc(created_at), 'expires_at': iso_utc(expires_at) if expires_at "
            "else None, 'lifetime_days': lifetime_days, 'owner': owner, "
            "'_reasoning_effort_bound': 'reasoning_effort' in record, **config}",
        ),
        "The unpacked owner field is chat-link record normalization, not a workspace write.",
    ),
    (
        "functions_chat_links.py",
        "_shared_projection",
    ): (
        (
            '{\'reference\': record[\'id\'], \'path\': f"/l/{record[\'id\']}", '
            "'created_at': record['created_at'], 'expires_at': "
            "record['expires_at'], 'lifetime_days': record['lifetime_days'], "
            "'owner': _owner_projection(record['owner']), 'audience': "
            "record['audience'], 'created_by_display_name': "
            "record.get('created_by_display_name'), 'reasoning_effort': "
            "record['reasoning_effort'], **_document_summary(record)}",
        ),
        "The unpacked owner field is a chat-link response projection.",
    ),
    (
        "functions_public_workspaces.py",
        "build_public_workspace_public_summary",
    ): (
        (
            "{'id': ws_doc.get('id', ''), 'name': ws_doc.get('name', ''), "
            "'description': ws_doc.get('description', ''), 'owner': "
            "{'displayName': owner.get('displayName', ''), 'email': "
            "owner.get('email', '')}, 'status': ws_doc.get('status', 'active'), "
            "'heroColor': normalize_workspace_hero_color(ws_doc.get('heroColor')), "
            "**logo_metadata, 'userRole': None, 'isMember': False}",
        ),
        "The unpacked owner field is a public workspace response payload.",
    ),
    (
        "functions_public_workspaces.py",
        "build_public_workspace_member_payload",
    ): (
        (
            "{'id': ws_doc.get('id', ''), 'name': ws_doc.get('name', ''), "
            "'description': ws_doc.get('description', ''), 'owner': "
            "{'displayName': owner.get('displayName', ''), 'email': "
            "owner.get('email', '')}, 'status': ws_doc.get('status', 'active'), "
            "'heroColor': normalize_workspace_hero_color(ws_doc.get('heroColor')), "
            "**logo_metadata, 'userRole': role, 'isMember': bool(role), "
            "'disable_file_downloads': bool(ws_doc.get('disable_file_downloads', False))}",
        ),
        "The unpacked owner field is a public workspace member response payload.",
    ),
    (
        "route_backend_groups.py",
        "register_route_backend_groups.api_list_groups",
    ): (
        (
            "{'id': g['id'], 'name': g.get('name', 'Untitled Group'), "
            "'description': g.get('description', ''), 'owner': {'displayName': "
            "owner.get('displayName', ''), 'email': owner.get('email', '')}, "
            "'heroColor': normalize_workspace_hero_color(g.get('heroColor'), "
            "DEFAULT_WORKSPACE_HERO_COLOR), **logo_metadata, 'userRole': role, "
            "'isActive': g['id'] == db_active_group_id, 'status': "
            "g.get('status', 'active')}",
        ),
        "The unpacked owner field is a group-list response payload, not a write.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_list_public_workspaces",
    ): (
        (
            "{'id': ws['id'], 'name': ws.get('name', ''), 'description': "
            "ws.get('description', ''), 'owner': {'displayName': "
            "owner.get('displayName', ''), 'email': owner.get('email', '')}, "
            "'heroColor': normalize_workspace_hero_color(ws.get('heroColor'), "
            "DEFAULT_WORKSPACE_HERO_COLOR), **logo_metadata, 'userRole': role, "
            "'status': ws.get('status', 'active'), 'disable_file_downloads': "
            "bool(ws.get('disable_file_downloads', False)), "
            "'file_downloads_admin_enabled': "
            "is_public_workspace_file_download_admin_enabled(app_settings, ws), "
            "'file_downloads_enabled': "
            "is_public_workspace_file_download_enabled(app_settings, ws), "
            "'isActive': ws['id'] == active_id}",
        ),
        "The unpacked owner field is a public workspace list response payload.",
    ),
    (
        "functions_control_center_dashboard.py",
        "get_dashboard_summary",
    ): (
        ("base['users']",),
        "The users key is a dashboard summary figure, not a workspace document field.",
    ),
    (
        "functions_control_center_dashboard.py",
        "summary_report_rows",
    ): (
        ("summary.get('users')",),
        "The users key is a dashboard report summary, not a workspace document field.",
    ),
    (
        "functions_control_center_public_workspaces.py",
        "<module>",
    ): (
        (
            "'c.id, c.name, c.description, c.owner, c.admins, "
            "c.documentManagers, c.status, c.createdDate, c.metrics'",
        ),
        "The public workspace projection selects public membership fields.",
    ),
    (
        "functions_control_center_public_workspaces.py",
        "workspace_members",
    ): (
        (
            "workspace.get('admins')",
            "workspace.get('documentManagers')",
        ),
        "The function projects public workspace admin and manager entries.",
    ),
    (
        "functions_data_management.py",
        "<module>",
    ): (
        (
            "{'users', 'groups', 'public_workspaces'}",
            "('users', 'groups', 'public_workspaces')",
        ),
        "The strings identify data-management target categories.",
    ),
    (
        "functions_data_management.py",
        "_copy_ai_search_to_target",
    ): (
        (("('users', 'user_id', DATA_MANAGEMENT_SEARCH_ARTIFACTS[0])"),),
        "The users entry identifies the search index being migrated.",
    ),
    (
        "functions_data_management.py",
        "_document_migration_scope_hash",
    ): (
        (("('users', 'user_id')"),),
        "The users entry identifies the document migration scope.",
    ),
    (
        "functions_data_management.py",
        "_migration_blob_container_target_type",
    ): (
        (
            "{getattr(app_config, 'storage_account_user_documents_container_name', ''): "
            "'users', getattr(app_config, "
            "'storage_account_group_documents_container_name', ''): 'groups', "
            "getattr(app_config, 'storage_account_public_documents_container_name', ''): "
            "'public_workspaces'}",
        ),
        "The users value is a blob-migration target type, not membership.",
    ),
    (
        "functions_data_management.py",
        "_preflight_target_ai_search_migration_access",
    ): (
        (("('users', DATA_MANAGEMENT_SEARCH_ARTIFACTS[0])"),),
        "The users entry identifies the search-index preflight target.",
    ),
    (
        "functions_data_management.py",
        "_reconcile_ai_search_migration",
    ): (
        (("('users', 'user_id', DATA_MANAGEMENT_SEARCH_ARTIFACTS[0])"),),
        "The users entry identifies the search-index reconciliation target.",
    ),
    (
        "functions_data_management.py",
        "normalize_data_management_migration_plan",
    ): (
        ("raw_plan.get('users')",),
        "The users key selects a data-management migration plan entry.",
    ),
    (
        "functions_public_directory.py",
        "<module>",
    ): (
        (
            "'SELECT c.id, c.name, c.description, c.owner.userId AS ownerId, "
            "c.heroColor, c.logoVersion, c.status, (IS_STRING(c.logoBase64) AND "
            "LENGTH(TRIM(c.logoBase64)) > 0) AS logoPresent, ARRAY(SELECT VALUE a "
            "FROM a IN c.admins WHERE a = @user_id OR a.userId = @user_id) AS "
            "callerAdmins, ARRAY(SELECT VALUE m FROM m IN c.documentManagers WHERE "
            "m = @user_id OR m.userId = @user_id) AS callerDocumentManagers, "
            "ARRAY(SELECT VALUE p FROM p IN c.pendingDocumentManagers WHERE p = "
            "@user_id OR p.userId = @user_id) AS callerPending FROM c'",
        ),
        "The module-level Cosmos query reads public workspace members.",
    ),
    (
        "functions_public_directory.py",
        "build_public_directory_row",
    ): (
        (
            "workspace.get('admins')",
            "workspace.get('documentManagers')",
        ),
        "The row builder projects public workspace admin and manager lists.",
    ),
    (
        "functions_public_insights.py",
        "_member_count",
    ): (
        (("('admins', 'documentManagers')"),),
        "The counter reads only public workspace membership lists.",
    ),
    (
        "functions_public_insights.py",
        "_member_names",
    ): (
        (("('admins', 'documentManagers')"),),
        "The name lookup reads only public workspace membership lists.",
    ),
    (
        "functions_public_membership.py",
        "_member_entries",
    ): (
        (
            "('admins', 'Admin')",
            "('documentManagers', 'DocumentManager')",
        ),
        "The helper projects public workspace admin and manager entries.",
    ),
    (
        "functions_public_membership.py",
        "_normalize_member_lists",
    ): (
        (("('admins', 'documentManagers')"),),
        "The normalizer updates only public workspace membership lists.",
    ),
    (
        "functions_public_membership.py",
        "_stored_member_identity",
    ): (
        (("('admins', 'documentManagers')"),),
        "The identity lookup reads only public workspace membership lists.",
    ),
    (
        "functions_public_membership.py",
        "add_public_member.apply",
    ): (
        ("'admins'", "'documentManagers'"),
        "The guarded write adds a member to a public workspace role list.",
    ),
    (
        "functions_public_membership.py",
        "approve_public_request.apply",
    ): (
        (
            "fresh['documentManagers']",
            "_list_field(fresh, 'documentManagers')",
        ),
        "The guarded write changes public workspace document managers.",
    ),
    (
        "functions_public_membership.py",
        "change_public_member_role.apply",
    ): (
        (
            "_remove_member_id(fresh, 'admins', member_id)",
            "_remove_member_id(fresh, 'documentManagers', member_id)",
            "'admins'",
            "'documentManagers'",
        ),
        "The guarded write changes a public workspace member role.",
    ),
    (
        "functions_public_membership.py",
        "remove_public_member.apply",
    ): (
        (
            "_remove_member_id(fresh, 'admins', member_id)",
            "_remove_member_id(fresh, 'documentManagers', member_id)",
        ),
        "The guarded write removes a public workspace member.",
    ),
    (
        "functions_public_membership.py",
        "transfer_public_ownership.apply",
    ): (
        (
            "_remove_member_id(fresh, 'admins', new_owner_id)",
            "_remove_member_id(fresh, 'documentManagers', new_owner_id)",
            "fresh['owner']",
            "_remove_member_id(fresh, 'admins', old_owner_id)",
            "_remove_member_id(fresh, 'documentManagers', old_owner_id)",
            "fresh['documentManagers']",
            "_list_field(fresh, 'documentManagers')",
        ),
        "The guarded callback transfers a public workspace owner.",
    ),
    (
        "functions_public_workspaces.py",
        "get_user_public_workspaces",
    ): (
        (
            "'\\n        SELECT * FROM c\\n        WHERE c.owner.userId = @uid\\n"
            "           OR ARRAY_CONTAINS(c.admins, @uid)\\n           OR EXISTS (\\n"
            "               SELECT VALUE dm\\n               FROM dm IN "
            "c.documentManagers\\n               WHERE dm.userId = @uid\\n"
            "           )\\n    '",
        ),
        "The Cosmos query finds public workspaces from stored member arrays.",
    ),
    (
        "functions_public_workspaces.py",
        "get_user_role_in_public_workspace",
    ): (
        (
            "ws_doc.get('admins', [])",
            "ws_doc.get('documentManagers', [])",
        ),
        "The role helper reads public workspace admin and manager fields.",
    ),
    (
        "functions_public_workspaces.py",
        "search_public_workspaces",
    ): (
        (
            "'\\n        SELECT * FROM c\\n        WHERE (c.owner.userId = @uid\\n"
            "            OR ARRAY_CONTAINS(c.admins, @uid)\\n            OR EXISTS "
            "(\\n                SELECT VALUE dm\\n                FROM dm IN "
            "c.documentManagers\\n                WHERE dm.userId = @uid\\n"
            "            ))\\n    '",
        ),
        "The Cosmos query searches public workspaces from stored members.",
    ),
    (
        "route_backend_control_center.py",
        "enhance_public_workspace_with_activity",
    ): (
        (
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
        ),
        "The function enhances public workspace activity and membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_take_workspace_ownership",
    ): (
        (
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
        ),
        "The executor reads the public workspace membership projection.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_take_workspace_ownership.apply_take",
    ): (
        (
            "fresh['owner']",
            "fresh.get('admins', [])",
            "fresh['admins']",
            "fresh.get('documentManagers', [])",
            "fresh['documentManagers']",
            "fresh.setdefault('admins', [])",
            "fresh.get('admins', [])",
            "fresh.get('documentManagers', [])",
        ),
        "The guarded callback mutates public workspace membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_transfer_workspace_ownership",
    ): (
        (
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
        ),
        "The executor reads the public workspace membership projection.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_transfer_workspace_ownership.apply_transfer",
    ): (
        (
            "fresh['owner']",
            "fresh.get('admins', [])",
            "fresh['admins']",
            "fresh.get('documentManagers', [])",
            "fresh['documentManagers']",
            "fresh.setdefault('admins', [])",
            "fresh.get('admins', [])",
            "fresh.get('documentManagers', [])",
        ),
        "The guarded callback mutates public workspace membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_admin_add_workspace_member.apply_member",
    ): (
        (
            "fresh.get('admins', [])",
            "fresh.get('documentManagers', [])",
            "fresh.setdefault('admins', [])",
            "fresh.setdefault('documentManagers', [])",
        ),
        "The guarded callback adds a member to a public workspace.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_admin_add_workspace_member_single.apply_member",
    ): (
        (
            "fresh.get('admins', [])",
            "fresh.get('documentManagers', [])",
            "fresh.setdefault('admins', [])",
            "fresh.setdefault('documentManagers', [])",
        ),
        "The guarded callback adds a public workspace member with a single role.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_get_public_workspace_members",
    ): (
        (
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
        ),
        "The route lists public workspace members and roles.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_update_public_workspace_ownership",
    ): (
        (
            "workspace.get('admins', [])",
            "workspace.get('documentManagers', [])",
        ),
        "The route updates public workspace ownership.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_v2_control_center_create_chat_link",
    ): (
        ("body.pop('owner', {'kind': 'global'})",),
        "The pop removes a chat-link owner argument, not a workspace owner.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_v2_control_center_public_workspace_detail",
    ): (
        ("role_workspace['owner']",),
        "The write normalizes a public workspace copy for its role helper.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_v2_control_center_user_detail",
    ): (
        (
            "'SELECT c.id, c.name, c.owner, c.admins, c.documentManagers FROM c "
            "WHERE c.owner.userId = @user_id OR ARRAY_CONTAINS(c.admins, @user_id) "
            "OR EXISTS (SELECT VALUE manager FROM manager IN c.documentManagers "
            "WHERE manager.userId = @user_id OR manager = @user_id)'",
            "workspace.get('admins')",
            "workspace.get('documentManagers')",
        ),
        "These hits cover only public workspace access; group reads use the module.",
    ),
    (
        "route_backend_public_workspaces.py",
        "_is_bare_string_member",
    ): (
        (("('admins', 'documentManagers')"),),
        "The helper inspects legacy public workspace member entries.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_add_public_member.apply",
    ): (
        (
            "ws.get('documentManagers', [])",
            "ws.setdefault('documentManagers', [])",
        ),
        "The guarded callback adds a member to a public workspace.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_handle_public_request.apply",
    ): (
        (
            "ws.get('documentManagers', [])",
            "ws.setdefault('documentManagers', [])",
        ),
        "The guarded callback handles a public workspace role request.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_list_public_members",
    ): (
        (
            "ws.get('admins', [])",
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
            "ws.get('documentManagers', [])",
        ),
        "The route lists public workspace members.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_public_workspace_activity",
    ): (
        ("ws.get('admins', [])",),
        "The route reads public workspace admins to authorize activity viewing.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_public_workspace_stats",
    ): (
        (
            "ws.get('admins', [])",
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
            "ws.get('documentManagers', [])",
        ),
        "The route summarizes public workspace membership fields.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_remove_public_member.apply",
    ): (
        (
            "ws['admins']",
            "ws.get('admins', [])",
            "ws['documentManagers']",
            "ws.get('documentManagers', [])",
        ),
        "The guarded callback removes a public workspace member.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_request_public_workspace.apply",
    ): (
        ("ws.get('documentManagers', [])",),
        "The guarded callback appends a public workspace join request.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_transfer_public_ownership._new_owner_identity",
    ): (
        (
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
        ),
        "The helper finds public workspace owner candidates.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_transfer_public_ownership.apply",
    ): (
        (
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
            "ws['owner']",
            "ws['documentManagers']",
            "ws['admins']",
            "ws.setdefault('documentManagers', [])",
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
        ),
        "The guarded callback transfers public workspace ownership.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_update_public_member_role._stored_member_identity",
    ): (
        (
            "ws.get('documentManagers', [])",
            "ws.get('admins', [])",
        ),
        "The helper finds a stored public workspace member.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_update_public_member_role.apply",
    ): (
        (
            "ws['admins']",
            "ws.get('admins', [])",
            "ws['documentManagers']",
            "ws.get('documentManagers', [])",
            "ws.setdefault('admins', [])",
            "ws.setdefault('documentManagers', [])",
        ),
        "The guarded callback changes a public workspace member role.",
    ),
    (
        "route_chat_links.py",
        "register_route_chat_links.chat_link_create",
    ): (
        ("body.pop('owner', None)",),
        "The pop removes a chat-link owner argument, not a workspace owner.",
    ),
    (
        "semantic_kernel_plugins/control_center_plugin.py",
        "ControlCenterPlugin._describe_filters",
    ): (
        (("('user', 'users', 'user_id')"),),
        "The users string names a Control Center filter entity kind.",
    ),
    (
        "semantic_kernel_plugins/control_center_plugin.py",
        "ControlCenterPlugin.find_entities.run",
    ): (
        ("'users'",),
        "The users string is the dashboard's fallback entity kind.",
    ),
    (
        "semantic_kernel_plugins/control_center_plugin.py",
        "ControlCenterPlugin.get_top_activity.run",
    ): (
        ("'users'",),
        "The users string is the dashboard's fallback entity kind.",
    ),
    (
        "support_export_sources.py",
        "SupportExportSources.require_registered_user",
    ): (
        ("self.containers['users']",),
        "The users key selects the support-export user container.",
    ),
    (
        "support_export_sources.py",
        "SupportExportSources.users",
    ): (
        ("self.containers['users']",),
        "The users key selects the support-export user container.",
    ),
}


def _function_name(parts, name):
    return ".".join((*parts, name))


def _is_membership_literal(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in MEMBERSHIP_KEYS
    )


def _is_query_string(value):
    upper_value = value.upper()
    if not any(
        marker in upper_value
        for marker in ("SELECT", "FROM", "WHERE", "JOIN", "ARRAY_CONTAINS")
    ):
        return False
    return any(
        re.search(
            rf"(?:\b[A-Za-z_][A-Za-z0-9_]*\.{key}\b|"
            rf"\[(?:'|\"){key}(?:'|\")\])",
            value,
        )
        for key in MEMBERSHIP_KEYS
    )


def _has_cosmos_field_marker(value):
    return any(marker in value for marker in COSMOS_FIELD_MARKERS)


def _dict_literal(node, key):
    for dict_key, value in zip(node.keys, node.values):
        if (
            isinstance(dict_key, ast.Constant)
            and dict_key.value == key
        ):
            return value
    return None


def _is_patch_operation(node):
    if not isinstance(node, ast.Dict):
        return False
    operation = _dict_literal(node, "op")
    path = _dict_literal(node, "path")
    return (
        operation is not None
        and isinstance(path, ast.Constant)
        and isinstance(path.value, str)
        and any(
            path.value.startswith(f"/{key}")
            for key in (*MEMBERSHIP_KEYS, "owner")
        )
    )


def _is_owner_write(node):
    if isinstance(node, ast.Call):
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and (
                any(keyword.arg == "owner" for keyword in node.keywords)
                or any(
                    isinstance(argument, ast.Dict)
                    and _dict_literal(argument, "owner") is not None
                    for argument in node.args
                )
            )
        ):
            return True
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "dict"
            and any(keyword.arg == "owner" for keyword in node.keywords)
        ):
            return True
    if (
        isinstance(node, ast.Dict)
        and any(key is None for key in node.keys)
        and _dict_literal(node, "owner") is not None
    ):
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"setdefault", "pop"}
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "owner"
    ):
        return True
    if not (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and node.slice.value == "owner"
    ):
        return False
    return isinstance(node.ctx, (ast.Store, ast.Del))


def _is_descendant_of(node, roots, parents):
    current = node
    root_ids = {id(root) for root in roots if root is not None}
    while current is not None:
        if id(current) in root_ids:
            return True
        current = parents.get(id(current))
    return False


def _is_parameter_default(node, parents):
    current = node
    while current is not None:
        parent = parents.get(id(current))
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defaults = [*parent.args.defaults, *parent.args.kw_defaults]
            return _is_descendant_of(node, defaults, parents)
        if isinstance(parent, ast.Lambda):
            defaults = [*parent.args.defaults, *parent.args.kw_defaults]
            return _is_descendant_of(node, defaults, parents)
        current = parent
    return False


def _is_bare_string_statement(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Expr)
        and parent.value is node
    )


def _is_compare_operand(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Compare)
        and any(isinstance(operator, (ast.Eq, ast.NotEq)) for operator in parent.ops)
        and (node is parent.left or node in parent.comparators)
    )


def _is_workspace_membership_argument(node, parents):
    parent = parents.get(id(node))
    call = parent
    direct_argument = (
        isinstance(call, ast.Call)
        and node in call.args
    )
    if (
        isinstance(parent, ast.keyword)
        and parent.value is node
    ):
        call = parents.get(id(parent))
        direct_argument = isinstance(call, ast.Call)
    if not isinstance(call, ast.Call) or not direct_argument:
        return False
    function = call.func
    return (
        isinstance(function, ast.Attribute)
        and isinstance(function.value, ast.Name)
        and function.value.id == "workspace_membership"
    )


def _is_unpacked_dict_key(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Dict)
        and node in parent.keys
        and any(key is None for key in parent.keys)
    )


def _is_plain_dict_key(node, parents):
    parent = parents.get(id(node))
    return (
        isinstance(parent, ast.Dict)
        and node in parent.keys
        and all(key is not None for key in parent.keys)
    )


def _literal_hit_expression(node, parents):
    parent = parents.get(id(node))
    if (
        isinstance(parent, ast.Compare)
        and any(
            isinstance(operator, (ast.In, ast.NotIn))
            for operator in parent.ops
        )
    ):
        return parent
    if isinstance(parent, (ast.Subscript, ast.Call, ast.Dict, ast.JoinedStr)):
        return parent
    if isinstance(parent, (ast.Tuple, ast.List, ast.Set)):
        return parent
    if isinstance(parent, ast.keyword):
        grandparent = parents.get(id(parent))
        return grandparent if isinstance(grandparent, ast.Call) else parent
    return node


def _membership_hit_expression(node, parents):
    if _is_patch_operation(node) or _is_owner_write(node):
        return node

    if isinstance(node, ast.keyword) and node.arg in MEMBERSHIP_KEYS:
        return node

    if not (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
    ):
        return None

    if _is_query_string(node.value) or _has_cosmos_field_marker(node.value):
        parent = parents.get(id(node))
        return parent if isinstance(parent, ast.JoinedStr) else node

    if not _is_membership_literal(node):
        return None
    if (
        _is_plain_dict_key(node, parents)
        and not _is_unpacked_dict_key(node, parents)
    ):
        return None
    if _is_compare_operand(node, parents):
        return None
    if _is_parameter_default(node, parents):
        return None
    if _is_bare_string_statement(node, parents):
        return None
    if _is_workspace_membership_argument(node, parents):
        return None
    return _literal_hit_expression(node, parents)


def _scan_node(
    node,
    filename,
    function_name,
    definition_parts,
    parents,
    hits,
    seen_hits,
):
    hit_expression = _membership_hit_expression(node, parents)
    if hit_expression is not None:
        hit_key = (
            filename,
            function_name,
            id(hit_expression),
        )
        if hit_key not in seen_hits:
            seen_hits.add(hit_key)
            hits.append((
                filename,
                function_name,
                hit_expression.lineno,
                ast.unparse(hit_expression),
            ))

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        nested_name = _function_name(definition_parts, node.name)
        nested_parts = (*definition_parts, node.name)
        for child in ast.iter_child_nodes(node):
            _scan_node(
                child,
                filename,
                nested_name,
                nested_parts,
                parents,
                hits,
                seen_hits,
            )
        return

    if isinstance(node, ast.ClassDef):
        nested_parts = (*definition_parts, node.name)
        for child in ast.iter_child_nodes(node):
            _scan_node(
                child,
                filename,
                function_name,
                nested_parts,
                parents,
                hits,
                seen_hits,
            )
        return

    for child in ast.iter_child_nodes(node):
        _scan_node(
            child,
            filename,
            function_name,
            definition_parts,
            parents,
            hits,
            seen_hits,
        )


def scan_membership_field_hits(source, filename="<memory>.py"):
    tree = ast.parse(source, filename=filename)
    parents = {
        id(child): parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    hits = []
    _scan_node(tree, filename, "<module>", (), parents, hits, set())
    return hits


def scan_application_membership_field_hits():
    hits = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        if (
            path.relative_to(APP_ROOT).as_posix()
            == "functions_workspace_membership.py"
        ):
            continue
        filename = path.relative_to(APP_ROOT).as_posix()
        hits.extend(
            scan_membership_field_hits(
                path.read_text(encoding="utf-8"),
                filename,
            )
        )
    return hits


def validate_membership_field_hits(hits, allowlist=ALLOWLIST):
    counts = Counter(
        (filename, function)
        for filename, function, _line, _expression in hits
    )
    expressions = Counter(
        (filename, function, expression)
        for filename, function, _line, expression in hits
    )
    errors = []

    for filename, function, line, _expression in hits:
        if (filename, function) not in allowlist:
            errors.append(
                f"{filename}:{function}:{line}: membership field access is not allowlisted"
            )

    for pair, (expected_expressions, _reason) in allowlist.items():
        expected = Counter(expected_expressions)
        actual = Counter({
            expression: count
            for (filename, function, expression), count in expressions.items()
            if (filename, function) == pair
        })
        if not actual:
            errors.append(
                f"{pair[0]}:{pair[1]}: allowlisted function has no membership field hits"
            )
        elif actual != expected:
            missing = list((expected - actual).elements())
            unexpected = list((actual - expected).elements())
            errors.append(
                f"{pair[0]}:{pair[1]}: pinned expressions differ; "
                f"missing={missing}, unexpected={unexpected}"
            )

    if errors:
        raise AssertionError("\n".join(errors))


def test_scanner_reports_every_membership_field_pattern():
    source = "\n".join([
        'module_value = document["users"]',
        "def outer():",
        '    document["admins"] = True',
        '    del document["documentManagers"]',
        '    document.get("pendingUsers")',
        '    document.setdefault("users", [])',
        '    document.pop("admins", None)',
        '    plain_query = "SELECT * FROM c WHERE c.users IS_DEFINED"',
        '    formatted_query = f"SELECT * FROM c WHERE c.admins = \'{value}\'"',
        '    manager_query = "SELECT * FROM c WHERE c.documentManagers IS_DEFINED"',
        '    pending_query = "SELECT * FROM c WHERE c.pendingUsers IS_DEFINED"',
        "    def nested():",
        '        return document.pop("pendingUsers")',
        "class Handler:",
        "    async def apply(self):",
        '        return document["users"]',
    ])

    hits = scan_membership_field_hits(source, "sample.py")

    assert [(filename, function, line) for filename, function, line, _expression in hits] == [
        ("sample.py", "<module>", 1),
        ("sample.py", "outer", 3),
        ("sample.py", "outer", 4),
        ("sample.py", "outer", 5),
        ("sample.py", "outer", 6),
        ("sample.py", "outer", 7),
        ("sample.py", "outer", 8),
        ("sample.py", "outer", 9),
        ("sample.py", "outer", 10),
        ("sample.py", "outer", 11),
        ("sample.py", "outer.nested", 13),
        ("sample.py", "Handler.apply", 16),
    ]


def test_allowlisted_function_count_changes_when_a_read_is_added():
    initial_source = "\n".join([
        "def allowed():",
        '    return document["users"]',
    ])
    changed_source = "\n".join([
        initial_source,
        '    extra = document.get("admins")',
    ])
    allowlist = {
        ("sample.py", "allowed"): (
            ("document['users']",),
            "The synthetic function represents an approved non-group field use.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(initial_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:allowed: pinned expressions differ",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(changed_source, "sample.py"),
            allowlist,
        )


def test_stale_and_unallowlisted_membership_field_hits_fail():
    stale_allowlist = {
        ("sample.py", "removed"): (
            ("document['users']",),
            "The synthetic pair is expected to catch a stale allowlist entry.",
        ),
    }
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:removed: allowlisted function has no membership field hits",
    ):
        validate_membership_field_hits([], stale_allowlist)

    source = "\n".join([
        "def unexpected():",
        '    return document["pendingUsers"]',
    ])
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:unexpected:2: membership field access is not allowlisted",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(source, "sample.py"),
            {},
        )


def test_scanner_reports_indirect_queries_patches_and_owner_writes():
    source = "\n".join([
        "key = 'users'",
        "for field in ('admins', 'documentManagers', 'users'):",
        "    value = document[field]",
        "identifier = itemgetter('pendingUsers')",
        "lookup = dict.get(document, 'users')",
        "membership = 'admins' in document",
        "expanded = {**document, 'users': []}",
        "document.update(users=[])",
        "patch = {'op': 'replace', 'path': '/owner/id', 'value': 'new-owner'}",
        "document['owner'] = {'id': 'new-owner'}",
        "del document['owner']",
        "document.setdefault('owner', {})",
        "document.pop('owner', None)",
        "query = 'SELECT * FROM g WHERE g.admins IS_DEFINED'",
        "nested_query = 'SELECT VALUE item FROM item IN g WHERE "
        "item[\\\"users\\\"] = @id'",
        "def nested():",
        "    document['owner'] = {}",
    ])

    hits = scan_membership_field_hits(source, "indirect.py")
    actual = [(function, line, expression) for _filename, function, line, expression in hits]

    assert [function for function, _line, _expression in actual] == [
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "<module>",
        "nested",
    ]
    assert [line for _function, line, _expression in actual] == [
        1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 17,
    ]
    assert "g.admins" in actual[12][2]
    assert '["users"]' in actual[13][2]
    assert actual[0][2] == "'users'"
    assert actual[1][2] == "('admins', 'documentManagers', 'users')"
    assert actual[5][2] == "{**document, 'users': []}"
    assert actual[6][2] == "users=[]"
    assert actual[7][2].startswith("{'op': 'replace'")
    assert actual[8][2] == "document['owner']"


def test_workspace_membership_only_exempts_direct_key_arguments():
    source = "\n".join([
        'nested_count = workspace_membership.stored_member_count(group.get("users"))',
        'nested_payload = workspace_membership.helper({"users": doc["users"]})',
        'safe_positional = workspace_membership.control_center_route_membership_field('
        'group, "users")',
        'safe_keyword = workspace_membership.helper(group, key="admins")',
    ])

    assert [
        expression
        for _filename, _function, _line, expression
        in scan_membership_field_hits(source, "module_arguments.py")
    ] == [
        "group.get('users')",
        "doc['users']",
    ]


def test_scanner_reports_cosmos_fragments_without_query_keywords():
    source = "\n".join([
        'fragment = "c.id, c.owner, c.documentManagers, "',
        'formatted = f"projection: c.admins, {suffix}"',
    ])

    assert [
        expression
        for _filename, _function, _line, expression
        in scan_membership_field_hits(source, "fragments.py")
    ] == [
        "'c.id, c.owner, c.documentManagers, '",
        "f'projection: c.admins, {suffix}'",
    ]


def test_membership_tests_pin_the_whole_receiver_expression():
    public_source = "\n".join([
        "present = 'users' in public_workspace",
        "missing = 'admins' not in public_workspace",
    ])
    group_source = "\n".join([
        "present = 'users' in group_workspace",
        "missing = 'admins' not in group_workspace",
    ])
    allowlist = {
        ("sample.py", "<module>"): (
            (
                "'users' in public_workspace",
                "'admins' not in public_workspace",
            ),
            "The synthetic exception pins public workspace membership tests.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(public_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:<module>: pinned expressions differ",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(group_source, "sample.py"),
            allowlist,
        )


def test_scanner_reports_owner_update_and_unpack_writes_only():
    source = "\n".join([
        "document.update(owner={'id': 'owner-1'})",
        "document.update({'owner': {'id': 'owner-2'}})",
        "copied = dict(document, owner={'id': 'owner-3'})",
        "expanded = {**document, 'owner': {'id': 'owner-4'}}",
        "other(owner={'id': 'not-a-write'})",
        "workspace_membership.helper(owner={'id': 'also-not-a-write'})",
        "plain_payload = {'owner': {'id': 'response'}}",
    ])

    assert [
        expression
        for _filename, _function, _line, expression
        in scan_membership_field_hits(source, "owner_writes.py")
    ] == [
        "document.update(owner={'id': 'owner-1'})",
        "document.update({'owner': {'id': 'owner-2'}})",
        "dict(document, owner={'id': 'owner-3'})",
        "{**document, 'owner': {'id': 'owner-4'}}",
    ]


def test_scanner_exempts_only_the_required_non_document_forms():
    source = "\n".join([
        'payload = {"users": [], "admins": [], "pendingUsers": []}',
        "same_users = field == 'users'",
        "different_admins = field != 'admins'",
        "def configured(value='documentManagers', other='pendingUsers'):",
        "    '''Users can be selected by the implementation.'''",
        "    'users'",
        "    return value, other",
        "safe = workspace_membership.member_helper(document, 'users')",
        "owner_read = document['owner']",
        "owner_get = document.get('owner')",
    ])

    assert scan_membership_field_hits(source, "exceptions.py") == []


def test_swapped_pinned_expression_fails_even_when_the_count_is_unchanged():
    public_source = "\n".join([
        "def allowed():",
        "    return public_workspace.get('admins')",
    ])
    group_source = "\n".join([
        "def allowed():",
        "    return group_workspace.get('admins')",
    ])
    allowlist = {
        ("sample.py", "allowed"): (
            ("public_workspace.get('admins')",),
            "The synthetic exception pins a public workspace read.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(public_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:allowed: pinned expressions differ",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(group_source, "sample.py"),
            allowlist,
        )


def test_application_membership_field_access_matches_allowlist():
    hits = scan_application_membership_field_hits()

    validate_membership_field_hits(hits)
