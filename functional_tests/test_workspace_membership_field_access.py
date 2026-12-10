#!/usr/bin/env python3
# test_workspace_membership_field_access.py

"""
Functional test for group workspace membership field access.
Version: 1.0.156
Implemented in: 1.0.156

This test ensures that group workspace membership fields are read only through
the workspace membership module, with exact exceptions for unrelated documents.
"""

import ast
from collections import Counter
from pathlib import Path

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
        "functions_control_center_dashboard.py",
        "get_dashboard_summary",
    ): (
        1,
        "The users key is a dashboard summary figure, not a workspace document field.",
    ),
    (
        "functions_control_center_dashboard.py",
        "summary_report_rows",
    ): (
        1,
        "The users key is a dashboard report summary, not a workspace document field.",
    ),
    (
        "functions_control_center_public_workspaces.py",
        "<module>",
    ): (
        1,
        "The Cosmos projection selects public workspace membership fields.",
    ),
    (
        "functions_control_center_public_workspaces.py",
        "workspace_members",
    ): (
        2,
        "The function projects public workspace admin and manager entries.",
    ),
    (
        "functions_data_management.py",
        "normalize_data_management_migration_plan",
    ): (
        1,
        "The users key selects a data-management migration plan entry.",
    ),
    (
        "functions_public_directory.py",
        "<module>",
    ): (
        1,
        "The module-level Cosmos query reads public workspace members.",
    ),
    (
        "functions_public_directory.py",
        "build_public_directory_row",
    ): (
        2,
        "The row builder projects public workspace admin and manager lists.",
    ),
    (
        "functions_public_membership.py",
        "approve_public_request.apply",
    ): (
        1,
        "The guarded write changes public workspace document managers.",
    ),
    (
        "functions_public_membership.py",
        "transfer_public_ownership.apply",
    ): (
        1,
        "The guarded write transfers a public workspace owner.",
    ),
    (
        "functions_public_workspaces.py",
        "get_user_public_workspaces",
    ): (
        1,
        "The Cosmos query finds public workspaces from stored member arrays.",
    ),
    (
        "functions_public_workspaces.py",
        "get_user_role_in_public_workspace",
    ): (
        2,
        "The role helper reads public workspace admin and manager fields.",
    ),
    (
        "functions_public_workspaces.py",
        "search_public_workspaces",
    ): (
        1,
        "The Cosmos query searches public workspaces from stored members.",
    ),
    (
        "route_backend_control_center.py",
        "enhance_public_workspace_with_activity",
    ): (
        8,
        "The function enhances public workspace activity and membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_take_workspace_ownership",
    ): (
        2,
        "The executor reads the public workspace membership projection.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_take_workspace_ownership.apply_take",
    ): (
        7,
        "The guarded callback mutates public workspace membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_transfer_workspace_ownership",
    ): (
        2,
        "The executor reads the public workspace membership projection.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center._execute_transfer_workspace_ownership.apply_transfer",
    ): (
        7,
        "The guarded callback mutates public workspace membership fields.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_admin_add_workspace_member.apply_member",
    ): (
        4,
        "The guarded callback adds a member to a public workspace.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_admin_add_workspace_member_single.apply_member",
    ): (
        4,
        "The guarded callback adds a public workspace member with a single role.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_get_public_workspace_members",
    ): (
        2,
        "The route lists public workspace members and roles.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_update_public_workspace_ownership",
    ): (
        2,
        "The route updates public workspace ownership.",
    ),
    (
        "route_backend_control_center.py",
        "register_route_backend_control_center.api_v2_control_center_user_detail",
    ): (
        3,
        "These hits cover only the public workspace query and loop; group reads use the module.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_add_public_member.apply",
    ): (
        2,
        "The guarded callback adds a member to a public workspace.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_handle_public_request.apply",
    ): (
        2,
        "The guarded callback handles a public workspace role request.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_list_public_members",
    ): (
        4,
        "The route lists public workspace members.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_public_workspace_activity",
    ): (
        1,
        "The Cosmos query reads a public workspace member count.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_public_workspace_stats",
    ): (
        4,
        "The route summarizes public workspace membership fields.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_remove_public_member.apply",
    ): (
        4,
        "The guarded callback removes a public workspace member.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_request_public_workspace.apply",
    ): (
        1,
        "The guarded callback appends a public workspace join request.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_transfer_public_ownership._new_owner_identity",
    ): (
        2,
        "The helper finds public workspace owner candidates.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_transfer_public_ownership.apply",
    ): (
        7,
        "The guarded callback transfers public workspace ownership.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_update_public_member_role._stored_member_identity",
    ): (
        2,
        "The helper finds a stored public workspace member.",
    ),
    (
        "route_backend_public_workspaces.py",
        "register_route_backend_public_workspaces.api_update_public_member_role.apply",
    ): (
        6,
        "The guarded callback changes a public workspace member role.",
    ),
    (
        "support_export_sources.py",
        "SupportExportSources.require_registered_user",
    ): (
        1,
        "The users key selects the support-export user container.",
    ),
    (
        "support_export_sources.py",
        "SupportExportSources.users",
    ): (
        1,
        "The users key selects the support-export user container.",
    ),
}


def _function_name(parts, name):
    return ".".join((*parts, name))


def _literal_membership_key(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in MEMBERSHIP_KEYS
    )


def _is_membership_hit(node):
    if isinstance(node, ast.Subscript):
        return _literal_membership_key(node.slice)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Attribute):
            return False
        if node.func.attr not in {"get", "setdefault", "pop"}:
            return False
        key_nodes = list(node.args[:1])
        key_nodes.extend(
            keyword.value
            for keyword in node.keywords
            if keyword.arg == "key"
        )
        return any(_literal_membership_key(key_node) for key_node in key_nodes)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return any(marker in node.value for marker in COSMOS_FIELD_MARKERS)
    return False


def _scan_node(node, filename, function_name, definition_parts, hits):
    if _is_membership_hit(node):
        hits.append((filename, function_name, node.lineno))

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        nested_name = _function_name(definition_parts, node.name)
        nested_parts = (*definition_parts, node.name)
        for child in ast.iter_child_nodes(node):
            _scan_node(
                child,
                filename,
                nested_name,
                nested_parts,
                hits,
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
                hits,
            )
        return

    for child in ast.iter_child_nodes(node):
        _scan_node(
            child,
            filename,
            function_name,
            definition_parts,
            hits,
        )


def scan_membership_field_hits(source, filename="<memory>.py"):
    tree = ast.parse(source, filename=filename)
    hits = []
    _scan_node(tree, filename, "<module>", (), hits)
    return hits


def scan_application_membership_field_hits():
    hits = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        if path.name == "functions_workspace_membership.py":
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
    counts = Counter((filename, function) for filename, function, _line in hits)
    errors = []

    for filename, function, line in hits:
        if (filename, function) not in allowlist:
            errors.append(
                f"{filename}:{function}:{line}: membership field access is not allowlisted"
            )

    for pair, (expected_count, _reason) in allowlist.items():
        actual_count = counts[pair]
        if actual_count == 0:
            errors.append(
                f"{pair[0]}:{pair[1]}: allowlisted function has no membership field hits"
            )
        elif actual_count != expected_count:
            errors.append(
                f"{pair[0]}:{pair[1]}: expected {expected_count} membership field hits, "
                f"found {actual_count}"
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

    assert hits == [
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
            1,
            "The synthetic function represents an approved non-group field use.",
        ),
    }

    validate_membership_field_hits(
        scan_membership_field_hits(initial_source, "sample.py"),
        allowlist,
    )
    with pytest.raises(
        AssertionError,
        match=r"sample\.py:allowed: expected 1 membership field hits, found 2",
    ):
        validate_membership_field_hits(
            scan_membership_field_hits(changed_source, "sample.py"),
            allowlist,
        )


def test_stale_and_unallowlisted_membership_field_hits_fail():
    stale_allowlist = {
        ("sample.py", "removed"): (
            1,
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


def test_application_membership_field_access_matches_allowlist():
    hits = scan_application_membership_field_hits()

    validate_membership_field_hits(hits)
