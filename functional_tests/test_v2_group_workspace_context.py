# test_v2_group_workspace_context.py
"""
Selected-group context authorization, safe projection, and activation contracts.

Version: 1.0.479
Implemented in: 0.261.126
Shared shell and native delegation integration: 0.261.127
Members navigation section (M7B): 0.261.155
The real public download predicate behind the public settings_management (M10C): 0.261.185
The Owner and Admins keep the Manage sections in every status: 0.261.448

The real context module and Flask route body run against isolated service seams.
Existing group-role/status and Flask authentication definitions execute unchanged.
These are request-boundary tests, not a claim of full Azure bootstrap coverage.
"""

import ast
import importlib.util
import json
import logging
import re
import subprocess
import sys
from copy import deepcopy
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable
from unittest.mock import Mock

import pytest
from flask import Blueprint, Flask, jsonify, request, session

from test_support.agent_delegation import APP_ROOT, execute_functions, module_stub
from test_support.versioning import assert_app_version_at_least


ROOT = Path(__file__).resolve().parents[1]
CONTEXT_PATH = "/api/v2/workspaces/group/group-a"


@pytest.fixture
def environment(monkeypatch):
    settings = {
        "enable_group_workspaces": True,
        "enable_semantic_kernel": True,
        "per_user_semantic_kernel": True,
        "allow_group_agents": True,
        "allow_group_plugins": True,
        "allow_group_custom_endpoints": True,
        "enable_multi_model_endpoints": True,
        "allow_group_workflows": True,
    }
    group = {
        "id": "group-a", "name": "Workspace A", "description": "Shared references",
        "owner": {"id": "owner", "displayName": "Owner", "email": "owner@example.test"},
        "admins": ["admin"], "documentManagers": ["manager"],
        "users": [{"userId": "reader"}], "status": "active",
        "heroColor": "#123456", "logoBase64": "fixture-only-logo", "logoVersion": 3,
        "model_endpoints": [{"key": "fixture-only-private-value", "endpoint": "internal"}],
        "connection_string": "fixture-only-private-value",
        "pendingUsers": [{"userId": "private-pending-user"}],
    }
    records = {"group-a": group, "group-b": {**deepcopy(group), "id": "group-b", "name": "Workspace B"}}
    find = Mock(side_effect=lambda group_id: deepcopy(records.get(group_id)))
    group_namespace = {"find_group_by_id": find, "Iterable": Iterable}
    execute_functions("functions_group.py", {
        "assert_group_role", "get_user_role_in_group", "check_group_status_allows_operation",
    }, group_namespace)
    groups = module_stub("functions_group", **{
        name: group_namespace[name] for name in (
            "assert_group_role", "get_user_role_in_group", "check_group_status_allows_operation",
        )
    }, find_group_by_id=find)

    sync_enabled = Mock(return_value=True)
    downloads_enabled = Mock(return_value=True)
    governance = Mock(return_value=True)
    action_governance = Mock(return_value=True)
    settings_namespace = {
        "normalize_group_workflow_allowed_group_ids": lambda value: value or [],
        "json": json,
    }
    # The download capabilities are the real predicates: the group and public settings
    # policies behind each context's settings_management call them.
    execute_functions("functions_settings.py", {
        "is_group_workflows_enabled_for_group", "get_group_workflow_management_roles",
        "is_group_workspace_file_download_admin_enabled", "_get_workspace_policy_target_id",
        "normalize_file_download_allowed_group_ids",
        "is_public_workspace_file_download_admin_enabled", "normalize_file_download_allowed_public_workspace_ids",
        "normalize_file_sync_allowed_public_workspace_ids",
    }, settings_namespace)
    branding_namespace = {
        "DEFAULT_WORKSPACE_HERO_COLOR": "#0078d4",
        "WORKSPACE_HERO_COLOR_PATTERN": re.compile(r"^#(?:[0-9a-fA-F]{6})$"),
    }
    execute_functions("functions_workspace_branding.py", {
        "normalize_workspace_hero_color", "get_workspace_logo_metadata",
    }, branding_namespace)
    sections_tree = ast.parse((APP_ROOT / "functions_workspace_sections.py").read_text(encoding="utf-8"))
    section_groups = next(
        ast.literal_eval(node.value)
        for node in sections_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "WORKSPACE_SECTION_GROUPS" for target in node.targets)
    )
    modules = {
        "functions_group": groups,
        "functions_file_sync": module_stub(
            "functions_file_sync",
            is_file_sync_enabled_for_group=sync_enabled,
            # Public workspaces are out of scope for the group builder, but the context
            # module imports this at load time (M10B). It stands in for the real predicate;
            # the public context parity test replaces it with a settings-driven stub.
            is_file_sync_enabled_for_public_workspace=Mock(return_value=False),
        ),
        "functions_governance": module_stub(
            "functions_governance", is_governance_access_allowed=governance,
            is_action_scope_access_allowed=action_governance,
        ),
        "functions_settings": module_stub(
            "functions_settings", get_settings=lambda: settings, **settings_namespace,
            is_group_workspace_file_download_enabled=downloads_enabled,
            is_public_workspace_file_download_enabled=Mock(return_value=True),
        ),
        "functions_workspace_branding": module_stub("functions_workspace_branding", **branding_namespace),
        "functions_workspace_sections": module_stub(
            "functions_workspace_sections", WORKSPACE_SECTION_GROUPS=section_groups,
        ),
        # Public workspaces are out of scope here, but the context module imports their
        # lookups at load time. These stand in for the Cosmos-backed functions only.
        "functions_public_workspaces": module_stub(
            "functions_public_workspaces",
            check_public_workspace_status_allows_operation=Mock(return_value=(True, None)),
            find_public_workspace_by_id=Mock(return_value=None),
            get_user_role_in_public_workspace=Mock(return_value=None),
        ),
    }
    # The document and prompt policy modules are pure, with no config or network, so
    # they load for real. The group context's advertised operations are then computed
    # by the same policy the routes enforce. A stub here would let a policy change
    # pass unnoticed.
    for name in ("functions_group_document_policy", "functions_group_prompt_policy",
                 "functions_public_document_policy", "functions_group_settings_policy",
                 "functions_public_settings_policy"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.syspath_prepend(str(APP_ROOT))
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    spec = importlib.util.spec_from_file_location("tested_workspace_context", APP_ROOT / "functions_workspace_context.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)

    app = Flask("workspace_context_contract")
    app.config.update(TESTING=True, SECRET_KEY="fixture-only-session-signing")
    logs = Mock()
    namespace = {
        "__name__": __name__, "Blueprint": Blueprint, "jsonify": jsonify,
        "request": request, "session": session, "wraps": wraps, "logging": logging,
        "get_settings": lambda: settings, "log_event": logs, "debug_print": Mock(),
        "get_current_user_info": lambda: {"userId": session.get("user", {}).get("oid")},
        "check_user_access_status": Mock(return_value=(True, None)),
        "get_auth_security": lambda: [{"sessionAuth": []}],
        "swagger_route": lambda **kwargs: lambda function: function,
        "build_group_workspace_context": helper.build_group_workspace_context,
        "WorkspaceContextError": helper.WorkspaceContextError, "app": app,
    }
    execute_functions("functions_authentication.py", {
        "login_required", "user_required", "get_current_user_id",
    }, namespace)
    execute_functions("functions_settings.py", {"enabled_required"}, namespace)
    bp = Blueprint("backend_v2", __name__)
    namespace["bp"] = bp
    tree = ast.parse((APP_ROOT / "route_backend_v2.py").read_text(encoding="utf-8"))
    route = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "v2_group_workspace_context")
    exec(compile(ast.Module(body=[route], type_ignores=[]), "route_backend_v2.py", "exec"), namespace)
    app.register_blueprint(bp)
    client = app.test_client()
    with client.session_transaction() as state:
        state["user"] = {"oid": "owner", "roles": ["User"]}

    return SimpleNamespace(
        helper=helper, settings=settings, records=records, client=client, namespace=namespace,
        find=find, sync=sync_enabled, downloads=downloads_enabled, governance=governance,
        action_governance=action_governance, logs=logs,
    )


def read_as(environment, user_id="owner", group_id="group-a"):
    with environment.client.session_transaction() as state:
        state["user"] = {"oid": user_id, "roles": ["User"]}
    return environment.client.get(f"/api/v2/workspaces/group/{group_id}")


def test_projection_is_allowlisted_explicit_and_uncached(environment):
    response = read_as(environment, group_id="group-b")
    body = response.get_json()
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert body["scope"] == {"kind": "group", "id": "group-b"}
    assert body["viewer_id"] == "owner"
    assert body["enabled"] is True
    assert body["sections"]["documents"]["group"] == "knowledge"
    assert body["sections"]["agents"]["group"] == "automation"
    assert body["sections"]["identities"]["group"] == "connections"
    assert body["workspace"]["name"] == "Workspace B"
    assert body["workspace"]["logo_url"] == "/api/groups/group-b/logo?v=3"
    assert body["workspace"]["hero_color"] == "#123456"
    assert body["document_queries"] == {
        "sort_fields": [
            "_ts", "file_name", "title", "upload_date", "file_size",
            "number_of_pages", "version", "document_classification",
        ],
        "facets": True, "places": True,
    }
    assert all(call.args == ("group-b",) for call in environment.find.call_args_list)
    text = response.get_data(as_text=True)
    for private_value in ("fixture-only-private-value", "fixture-only-logo", "private-pending-user", "model_endpoints"):
        assert private_value not in text


ARCHIVED = {
    "state": "archived", "archive_id": "archive-secret-id", "approval_id": "approval-secret-id", "status_before": "active",
    "requested_by": {"user_id": "ada", "email": "ada@example.test", "display_name": "Ada Requester"},
    "approved_by": {"user_id": "olga", "email": "olga@example.test", "display_name": "Olga Approver"},
    "reason": "Private investigation", "case_number": "OIG-2026-7", "started_at": "2026-12-01T09:00:00+00:00",
    "finished_at": "2026-12-02T09:00:00+00:00", "manifest_sha256": "f" * 64, "gap_count": 0,
}
SECRET = ("archive-secret-id", "approval-secret-id", "ada", "Ada", "olga", "Olga", "investigation", "OIG-2026-7", "f" * 64,
          "archive_history", "statusHistory")


def group_routes(environment, user_id):
    """The two routes that list and open a group, with their real bodies."""
    with environment.client.session_transaction() as state:
        state["user"] = {"oid": user_id, "roles": ["User"]}
    group = environment.records["group-a"]
    identity = lambda *args, **kwargs: (lambda function: function)
    namespace = {
        **environment.namespace, **{name: getattr(sys.modules["functions_group"], name) for name in (
            "find_group_by_id", "get_user_role_in_group")},
        "bp": SimpleNamespace(route=identity), "swagger_route": identity, "enabled_required": identity,
        "login_required": lambda function: function, "user_required": lambda function: function,
        "get_current_user_info": lambda: {"userId": user_id}, "get_user_groups": lambda user: [deepcopy(group)],
        "require_active_group": lambda user: "group-a", "DEFAULT_WORKSPACE_HERO_COLOR": "#0078d4",
        "GROUP_DETAILS_SETTINGS_ROLES": ("Owner", "Admin"),
        "is_group_workspace_file_download_admin_enabled": lambda *args: True,
        "is_group_workspace_file_download_enabled": lambda *args: True,
        "assert_group_role": sys.modules["functions_group"].assert_group_role,
        "log_route_exception": Mock(side_effect=AssertionError("The route failed.")),
        **{name: getattr(sys.modules["functions_workspace_branding"], name) for name in (
            "normalize_workspace_hero_color", "get_workspace_logo_metadata")},
    }
    tree = ast.parse((APP_ROOT / "route_backend_groups.py").read_text(encoding="utf-8"))
    names = ("build_group_details_payload", "api_list_groups", "api_get_group_details", "view_group_members", "_has_group_role")
    body = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(body) == len(names)
    exec(compile(ast.Module(body=body, type_ignores=[]), "route_backend_groups.py", "exec"), namespace)
    with environment.namespace["app"].test_request_context("/api/groups"):
        for call in (namespace["api_list_groups"], lambda: namespace["api_get_group_details"]("group-a"),
                     lambda: namespace["view_group_members"]("group-a")):
            answer, status = call()
            assert status == 200
            yield answer.get_data(as_text=True)


@pytest.mark.parametrize("actor", ["reader", "manager"])
@pytest.mark.parametrize("extra, archived_at", [
    ({}, "2026-12-02T09:00:00+00:00"),
    # Accepting the gaps is what archived the group.
    ({"gap_count": 2, "gaps_accepted_at": "2026-12-05T09:00:00+00:00",
      "gaps_accepted_by": {"user_id": "olga", "display_name": "Olga Approver"}}, "2026-12-05T09:00:00+00:00"),
    ({"state": "archiving", "finished_at": None}, None),
    ({"state": "gaps"}, None),
])
def test_members_see_that_a_group_is_archived_and_since_when_and_nothing_else(environment, actor, extra, archived_at):
    environment.records["group-a"].update(
        status="locked", lifecycle={"archive": {**ARCHIVED, **extra}, "archive_history": [dict(ARCHIVED)]},
        statusHistory=[{"new_status": "locked", "reason": ARCHIVED["reason"], "changed_by_email": "olga@example.test"}],
    )
    response = read_as(environment, actor)
    assert response.status_code == 200
    body = response.get_json()
    assert body["archived_at"] == archived_at and body["status"] == "locked"
    answers = [response.get_data(as_text=True), *group_routes(environment, actor)]
    assert len(answers) == 4
    for answer in answers:
        assert "Workspace A" in answer or answer == answers[-1]
        for private in SECRET:
            assert private not in answer, f"{private} is in {answer}"


def test_a_group_that_was_never_archived_or_was_opened_again_has_no_archive_date(environment):
    assert read_as(environment).get_json()["archived_at"] is None
    environment.records["group-a"]["lifecycle"] = {"archive_history": [dict(ARCHIVED)]}
    assert read_as(environment).get_json()["archived_at"] is None


@pytest.mark.parametrize("actor,status,expected", [
    ("owner", "active", ["upload", "edit_metadata", "tag_documents", "manage_tags", "delete", "download", "reprocess"]),
    ("admin", "locked", ["download"]),
    ("manager", "upload_disabled", ["delete", "download", "reprocess"]),
    ("reader", "active", []),
    ("owner", "inactive", []),
    ("owner", "unknown", []),
])
def test_management_handshake_matches_current_role_and_status(environment, actor, status, expected):
    environment.records["group-a"]["status"] = status
    response = read_as(environment, actor)
    body = response.get_json()
    assert response.status_code == 200
    assert body["document_management"] == {"schema_version": 1, "operations": expected}


def test_management_handshake_respects_extraction_and_download_settings(environment):
    environment.settings["enable_extract_meta_data"] = True
    environment.downloads.return_value = False
    response = read_as(environment)
    operations = response.get_json()["document_management"]["operations"]
    assert "extract_metadata" in operations
    assert "download" not in operations


@pytest.mark.parametrize("user_id,role,manage,automation", [
    ("owner", "Owner", True, True), ("admin", "Admin", True, True),
    ("manager", "DocumentManager", True, False), ("reader", "User", False, False),
])
def test_roles_and_document_download_boundary(environment, user_id, role, manage, automation):
    response = read_as(environment, user_id)
    body = response.get_json()
    assert response.status_code == 200
    assert body["role"] == role
    assert body["sections"]["documents"]["enabled"] is True
    assert body["sections"]["documents"]["can_manage"] is manage
    assert body["document_permissions"]["can_upload"] is manage
    assert body["document_permissions"]["can_download"] is manage
    assert body["sections"]["prompts"]["can_manage"] is manage
    assert body["sections"]["agents"]["can_manage"] is automation
    assert body["sections"]["actions"]["can_manage"] is automation
    assert body["sections"]["workflows"]["can_manage"] is automation
    assert body["sections"]["identities"]["enabled"] is manage
    assert body["sections"]["sync"]["enabled"] is manage


@pytest.mark.parametrize("status,view,upload,delete", [
    ("active", True, True, True), ("locked", True, False, False),
    ("upload_disabled", True, False, True), ("inactive", False, False, False),
    ("unexpected-status", False, False, False),
])
def test_statuses_never_advertise_unavailable_operations(environment, status, view, upload, delete):
    environment.records["group-a"]["status"] = status
    response = read_as(environment)
    body = response.get_json()
    assert response.status_code == 200
    assert body["document_permissions"]["can_view"] is view
    assert body["document_permissions"]["can_chat"] is view
    assert body["document_permissions"]["can_upload"] is upload
    assert body["document_permissions"]["can_delete"] is delete
    assert body["sections"]["documents"]["enabled"] is view
    if status != "active":
        assert all(not section["can_manage"] for section in body["sections"].values())
    if not view:
        # The Owner keeps the Manage sections in every status (see the manager test below); every
        # other section is closed with the status's reason.
        content = {key: section for key, section in body["sections"].items() if key not in MANAGE_SECTIONS}
        assert content and all(not section["enabled"] and section["reason"] for section in content.values())


MANAGE_SECTIONS = ("members", "settings", "activity", "statistics")


@pytest.mark.parametrize("user_id,manager", [
    ("owner", True), ("admin", True), ("manager", False), ("reader", False),
])
@pytest.mark.parametrize("status,viewable", [
    ("active", True), ("locked", True), ("upload_disabled", True),
    ("inactive", False), ("unexpected-status", False),
])
def test_members_section_is_open_to_every_member_in_a_viewable_group_and_to_managers_in_any_status(
    environment, user_id, manager, status, viewable,
):
    """M7B: Members sits in the group-only "manage" group. Every member may open it whenever the
    group is viewable, and only the Owner and Admins manage it, in an active group, like every
    other section. From 0.261.448 the Owner and Admins keep it in every status, so an inactive or
    unrecognized group no longer sends them to the classic manage page. It is navigation only: the
    membership hints stay in the member list."""
    environment.records["group-a"]["status"] = status
    response = read_as(environment, user_id)
    body = response.get_json()
    assert response.status_code == 200
    members = body["sections"]["members"]
    opened = viewable or manager
    assert members["group"] == "manage"
    assert members["enabled"] is opened
    assert members["can_manage"] is (viewable and manager and status == "active")
    if opened:
        assert members["reason"] is None
    else:
        assert members["reason"] and members["reason"] == body["sections"]["documents"]["reason"]
    assert "membership_management" not in body
    assert "pendingUsers" not in response.get_data(as_text=True)


@pytest.mark.parametrize("user_id,manager", [
    ("owner", True), ("admin", True), ("manager", False), ("reader", False),
])
@pytest.mark.parametrize("status", ["active", "locked", "upload_disabled", "inactive", "unexpected-status"])
def test_managers_keep_every_manage_section_in_every_status(environment, user_id, manager, status):
    """The classic manage page keeps an Owner's and an Admin's members, activity, statistics and
    settings in a locked or inactive group, and the routes behind them check no status, so the
    context keeps all four open for them while every content section follows the status. Anyone
    else still meets the status or role reason."""
    environment.records["group-a"]["status"] = status
    body = read_as(environment, user_id).get_json()
    sections = body["sections"]
    viewable = status in ("active", "locked", "upload_disabled")
    for section_id in MANAGE_SECTIONS:
        entry = sections[section_id]
        assert entry["group"] == "manage"
        if manager:
            assert entry["enabled"] is True and entry["reason"] is None
            assert entry["can_manage"] is (status == "active" and section_id in ("members", "settings"))
        elif viewable:
            assert entry["enabled"] is (section_id == "members")
        else:
            assert entry["enabled"] is False and entry["reason"] == sections["documents"]["reason"]
    assert sections["documents"]["enabled"] is viewable
    assert body["can_manage_workspace"] is manager


@pytest.mark.parametrize("user_id,manager", [
    ("owner", True), ("admin", True), ("manager", False), ("reader", False),
])
def test_conversations_is_reported_only_while_the_list_is_on(environment, user_id, manager):
    """The section is not mentioned until an administrator turns the list on, and then opens to the
    Owner and Admins in every status, as its route does."""
    assert "conversations" not in read_as(environment, user_id).get_json()["sections"]
    environment.settings["enable_group_workspace_conversation_visibility"] = True
    assert "conversations" not in read_as(environment, user_id).get_json()["sections"]
    environment.settings["enable_workspace_conversation_usage_index"] = True
    for status in ("active", "inactive"):
        environment.records["group-a"]["status"] = status
        entry = read_as(environment, user_id).get_json()["sections"]["conversations"]
        assert (entry["group"], entry["enabled"], entry["can_manage"]) == ("manage", manager, False)
        assert (entry["reason"] is None) is manager


def test_follow_ups_is_reported_to_every_member_only_while_it_is_on(environment):
    """The section is left out until an administrator turns it on, and follows the group's status."""
    assert "follow-ups" not in read_as(environment, "reader").get_json()["sections"]
    environment.settings["enable_workspace_follow_ups"] = True
    for user_id in ("owner", "admin", "manager", "reader"):
        entry = read_as(environment, user_id).get_json()["sections"]["follow-ups"]
        assert (entry["group"], entry["enabled"], entry["reason"]) == ("knowledge", True, None)
    environment.records["group-a"]["status"] = "inactive"
    entry = read_as(environment, "reader").get_json()["sections"]["follow-ups"]
    assert entry["enabled"] is False and entry["reason"]


def test_monitoring_is_reported_only_while_everything_it_needs_is_on(environment):
    """Every member may open it, and only the Owner may set it up."""
    needed = ("enable_workspace_follow_ups", "allow_group_workflows", "enable_workspace_monitoring")
    environment.settings.update(dict.fromkeys(needed, True))
    for user_id in ("owner", "admin", "manager", "reader"):
        entry = read_as(environment, user_id).get_json()["sections"]["monitoring"]
        assert (entry["group"], entry["enabled"], entry["can_manage"]) == ("automation", True, user_id == "owner")
    for name in needed:
        environment.settings[name] = False
        assert "monitoring" not in read_as(environment, "reader").get_json()["sections"], name
        environment.settings[name] = True


def test_a_legal_workspace_is_named_to_every_member_and_adds_only_its_case(environment):
    standard = read_as(environment, "reader").get_json()
    assert (standard["workspace"]["workspace_type"], standard["workspace"]["legal_since"]) == ("standard", None)
    sections = {user: read_as(environment, user).get_json()["sections"] for user in ("owner", "admin", "reader")}

    since = "2026-12-22T18:00:00+00:00"
    environment.records["group-a"].update(workspace_type="legal", lifecycle={"legal": {"since": since}})
    for user, before in sections.items():
        body = read_as(environment, user).get_json()
        assert (body["workspace"]["workspace_type"], body["workspace"]["legal_since"]) == ("legal", since)
        # The type opens the case details, which every member reads, and nothing else: the
        # conversation list still depends on its own setting.
        assert body["sections"].pop("case") == {
            "enabled": True, "can_manage": user != "reader", "reason": None, "group": "manage",
        }
        assert body["sections"] == before and "conversations" not in before and "case" not in before


@pytest.mark.parametrize("user_id,manager", [("owner", True), ("admin", True), ("manager", False), ("reader", False)])
def test_a_legal_workspace_whose_record_can_be_read_has_conversations(environment, user_id, manager):
    """Its Owner and Admins need the list to open a conversation, so it doesn't wait for the list's setting."""
    environment.settings.update(enable_legal_case_records=True, enable_legal_case_conversation_reading=True)
    body = read_as(environment, user_id).get_json()
    assert body["workspace"]["case_team_reads"] is False and "conversations" not in body["sections"]
    environment.records["group-a"].update(
        workspace_type="legal", lifecycle={"legal": {"since": "2026-12-22T18:00:00+00:00"}},
    )
    body = read_as(environment, user_id).get_json()
    assert body["workspace"]["case_team_reads"] is True
    assert body["sections"]["conversations"]["enabled"] is manager


def test_members_section_needs_no_capability_setting(environment):
    """Membership is part of every group workspace, so no feature gate turns the section off."""
    for key in (
        "enable_semantic_kernel", "per_user_semantic_kernel", "allow_group_agents", "allow_group_plugins",
        "allow_group_custom_endpoints", "enable_multi_model_endpoints", "allow_group_workflows",
    ):
        environment.settings[key] = False
    environment.sync.return_value = False
    environment.governance.return_value = False
    body = read_as(environment, "reader").get_json()
    assert body["sections"]["members"] == {"enabled": True, "can_manage": False, "reason": None, "group": "manage"}


def test_members_section_managers_are_the_membership_policy_managers():
    """The context reads the manager roles from the membership policy rather than restating them."""
    tree = ast.parse((APP_ROOT / "functions_workspace_context.py").read_text(encoding="utf-8"))
    imported = {
        (node.module, alias.name)
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert ("functions_group_membership_policy", "GROUP_MEMBERSHIP_MANAGER_ROLES") in imported
    policy_tree = ast.parse((APP_ROOT / "functions_group_membership_policy.py").read_text(encoding="utf-8"))
    [roles] = [
        ast.literal_eval(node.value) for node in policy_tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "GROUP_MEMBERSHIP_MANAGER_ROLES" for target in node.targets)
    ]
    assert roles == ("Owner", "Admin")


def test_owner_only_management_does_not_change_endpoint_roles(environment):
    environment.settings["require_owner_for_group_agent_management"] = True
    response = read_as(environment, "admin")
    body = response.get_json()
    for section in ("agents", "actions", "workflows"):
        assert body["sections"][section]["can_manage"] is False
    assert body["sections"]["endpoints"]["can_manage"] is True


def test_existing_delegation_is_not_gated_by_the_personal_kernel(environment):
    environment.settings["per_user_semantic_kernel"] = False
    response = read_as(environment)
    body = response.get_json()
    assert body["sections"]["agents"]["enabled"] is False
    assert body["sections"]["actions"]["enabled"] is False
    assert body["native_delegation"]["enabled"] is True
    assert body["native_delegation"]["can_manage"] is True
    environment.settings["allow_group_plugins"] = False
    restricted = read_as(environment)
    restricted_body = restricted.get_json()
    assert restricted_body["native_delegation"]["enabled"] is True
    assert restricted_body["native_delegation"]["can_manage"] is False


def test_native_delegation_respects_agent_governance_and_group_status(environment):
    environment.governance.side_effect = lambda feature, user_id: feature != "governance_group_agents"
    response = read_as(environment)
    body = response.get_json()
    assert body["native_delegation"]["enabled"] is False
    environment.governance.side_effect = None
    environment.governance.return_value = True
    environment.records["group-a"]["status"] = "locked"
    response = read_as(environment)
    body = response.get_json()
    assert body["native_delegation"]["enabled"] is True
    assert body["native_delegation"]["can_manage"] is False


@pytest.mark.parametrize("actor,status,expected", [
    ("owner", "active", ["create", "edit", "delete"]),
    ("admin", "active", ["create", "edit", "delete"]),
    ("manager", "active", ["create", "edit", "delete"]),
    ("reader", "active", []),
    ("admin", "locked", []),
    ("owner", "inactive", []),
    ("owner", "unknown", []),
])
def test_identity_management_matches_role_and_status(environment, actor, status, expected):
    # B2: identity_management joins action/agent management in the selected-group
    # context, so the frontend reads one workspace-level handshake, and it agrees
    # with the immutable identity list envelope for every role and status.
    environment.records["group-a"]["status"] = status
    response = read_as(environment, actor)
    body = response.get_json()
    assert response.status_code == 200
    assert body["identity_management"] == {"schema_version": 1, "operations": expected}


def test_identity_management_is_built_by_the_shared_policy_with_context_availability(environment):
    # The context must advertise exactly what the routes enforce: one availability
    # predicate resolved once and fed to the shared operations helper.
    helper = environment.helper
    for actor, role in (("owner", "Owner"), ("admin", "Admin"),
                        ("manager", "DocumentManager"), ("reader", "User")):
        available, _reason = helper.group_identities_available(
            environment.settings, "group-a",
            user_info={"userId": actor, "roles": ["User"]},
            file_sync_enabled=True,
        )
        expected = helper.group_identity_management_operations(
            role, deepcopy(environment.records["group-a"]),
            environment.settings, available=available,
        )
        body = read_as(environment, actor).get_json()
        assert body["identity_management"]["operations"] == expected


def test_identity_management_unavailable_when_semantic_kernel_and_file_sync_off(environment):
    environment.settings["enable_semantic_kernel"] = False
    environment.sync.return_value = False
    response = read_as(environment)
    body = response.get_json()
    assert response.status_code == 200
    assert body["identity_management"]["operations"] == []


@pytest.mark.parametrize("actor,status,expected", [
    ("owner", "active", ["create", "edit", "delete", "sync", "test"]),
    ("admin", "active", ["create", "edit", "delete", "sync", "test"]),
    ("manager", "active", ["create", "edit", "delete", "sync", "test"]),
    ("reader", "active", []),
    ("admin", "locked", []),
    ("owner", "inactive", []),
    ("owner", "unknown", []),
])
def test_file_source_management_matches_role_and_status(environment, actor, status, expected):
    # B2 seam: file_source_management rides the selected-group context alongside
    # identity/action/agent management, so the frontend reads one handshake that
    # agrees with the immutable file-source list envelope for every role/status.
    environment.records["group-a"]["status"] = status
    response = read_as(environment, actor)
    body = response.get_json()
    assert response.status_code == 200
    assert body["file_source_management"] == {"schema_version": 1, "operations": expected}


def test_file_source_management_is_built_by_the_shared_policy_with_context_availability(environment):
    # The context must advertise exactly what the routes enforce: one File Sync
    # availability predicate resolved once and fed to the shared operations helper.
    helper = environment.helper
    for actor, role in (("owner", "Owner"), ("admin", "Admin"),
                        ("manager", "DocumentManager"), ("reader", "User")):
        available, _reason = helper.group_file_sources_available(
            environment.settings, "group-a",
            user_info={"userId": actor, "roles": ["User"]},
            file_sync_enabled=True,
        )
        expected = helper.group_file_source_management_operations(
            role, deepcopy(environment.records["group-a"]),
            environment.settings, available=available,
        )
        body = read_as(environment, actor).get_json()
        assert body["file_source_management"]["operations"] == expected


def test_file_source_management_unavailable_when_file_sync_off(environment):
    # File sources require File Sync specifically; Semantic Kernel does not enable
    # them, so turning File Sync off empties the surface even with SK on.
    environment.sync.return_value = False
    response = read_as(environment)
    body = response.get_json()
    assert response.status_code == 200
    assert body["file_source_management"]["operations"] == []


@pytest.mark.parametrize("key,sections", [
    ("per_user_semantic_kernel", ("agents", "actions", "endpoints")),
    ("enable_semantic_kernel", ("agents", "actions", "endpoints")),
    ("allow_group_agents", ("agents", "actions")),
    ("allow_group_plugins", ("actions",)),
    ("enable_multi_model_endpoints", ("endpoints",)),
    ("allow_group_custom_endpoints", ("endpoints",)),
    ("allow_group_workflows", ("workflows",)),
])
def test_feature_gates_are_independent_of_personal_availability(environment, key, sections):
    environment.settings[key] = False
    response = read_as(environment)
    body = response.get_json()
    for section in sections:
        assert body["sections"][section]["enabled"] is False
        assert body["sections"][section]["reason"]
    assert body["sections"]["documents"]["enabled"] is True


def test_policy_helpers_receive_explicit_scope_and_current_app_roles(environment):
    environment.settings.update({
        "require_group_assignment_for_group_workflows": True,
        "group_workflow_allowed_group_ids": ["group-b"],
    })
    environment.governance.return_value = False
    environment.action_governance.return_value = False
    environment.sync.return_value = False
    environment.downloads.return_value = False
    with environment.client.session_transaction() as state:
        state["user"] = {"oid": "owner", "roles": ["User", "Admin"]}
    response = environment.client.get(CONTEXT_PATH)
    body = response.get_json()
    assert response.status_code == 200
    for section in ("agents", "actions", "endpoints", "workflows", "sync"):
        assert body["sections"][section]["enabled"] is False
    assert body["document_permissions"]["can_download"] is False
    assert environment.sync.call_args.args[1] == "group-a"
    assert environment.sync.call_args.kwargs["user_info"]["roles"] == ["User", "Admin"]
    environment.action_governance.assert_called_once_with("governance_group_actions", "owner", "group")
    response_b = read_as(environment, group_id="group-b")
    body_b = response_b.get_json()
    assert body_b["sections"]["workflows"]["enabled"] is True


@pytest.mark.parametrize("user_id,group_id,code", [
    ("outsider", "group-a", 403), ("owner", "missing", 404),
])
def test_foreign_or_deleted_groups_do_not_fall_back_to_active_scope(environment, user_id, group_id, code):
    response = read_as(environment, user_id, group_id)
    body = response.get_json()
    assert response.status_code == code
    assert "workspace" not in body


def test_membership_is_revalidated_on_the_metadata_snapshot(environment):
    initial = deepcopy(environment.records["group-a"])
    revoked = {**deepcopy(initial), "owner": {"id": "someone-else"}}
    environment.find.side_effect = [initial, revoked]
    response = read_as(environment)
    body = response.get_json()
    assert response.status_code == 403
    assert "workspace" not in body


@pytest.mark.parametrize("group_id", ["", ".", "..", " padded", "padded ", "bad/id", "bad\\id", "bad?id", "bad#id", "bad\nid"])
def test_invalid_explicit_ids_never_reach_storage(environment, group_id):
    with pytest.raises(environment.helper.WorkspaceContextError) as failure:
        environment.helper.build_group_workspace_context("owner", group_id, environment.settings)
    assert failure.value.status_code == 400
    environment.find.assert_not_called()


def test_auth_and_deployment_gates_precede_group_reads(environment):
    with environment.client.session_transaction() as state:
        state.clear()
    unauthenticated = environment.client.get(CONTEXT_PATH)
    assert unauthenticated.status_code in (302, 401)
    environment.find.assert_not_called()
    with environment.client.session_transaction() as state:
        state["user"] = {"oid": "owner", "roles": []}
    unauthorized = environment.client.get(CONTEXT_PATH)
    assert unauthorized.status_code == 403
    environment.find.assert_not_called()
    environment.settings["enable_group_workspaces"] = False
    disabled = read_as(environment)
    assert disabled.status_code == 400
    environment.find.assert_not_called()


@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, KeyError, PermissionError])
def test_policy_failure_is_explicit_not_permissive_or_an_empty_success(environment, error_type):
    environment.governance.side_effect = error_type("fixture-only-sensitive-provider-detail")
    response = read_as(environment)
    response_text = response.get_data(as_text=True)
    assert response.status_code == 503
    assert "fixture-only-sensitive-provider-detail" not in response_text
    environment.logs.assert_called_once()
    assert environment.logs.call_args.kwargs["extra"]["error_type"] == error_type.__name__


def test_browser_activation_and_race_contracts():
    result = subprocess.run(
        ["node", str(ROOT / "functional_tests" / "test_v2_group_workspace_context_logic.mjs")],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def test_implementation_version():
    assert_app_version_at_least("0.261.126")


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
