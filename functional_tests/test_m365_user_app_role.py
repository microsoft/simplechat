#!/usr/bin/env python3
# test_m365_user_app_role.py
"""
Functional test for the M365User app role requirement.
Version: 1.0.293
Implemented in: 1.0.293

This test ensures that Microsoft 365 can be narrowed to holders of the M365User app role:
the per-user check follows the setting and the role, a signed-in caller without the role
gets an empty source policy and a refusal that names the role, background work outside a
request keeps the organization's policy, every delegated token for a caller passes the gate,
Profile tells such a caller why there is nothing to connect, and the setting is registered,
saved and shown in Admin Settings with the role defined for the app registration.

The real functions run with stubs: no live application, settings store, credentials or Azure
service is used.
"""

import ast
import json
import sys
import types
from pathlib import Path

import pytest
from flask import Flask, session

# The shared Enterprise Connections plugin admits every caller; these tests check the real role.
pytestmark = pytest.mark.m365_enterprise_policy

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

SETTINGS_MODULE = APP / "functions_settings.py"
CONNECTIONS_MODULE = APP / "functions_m365_connections.py"
ROUTES_MODULE = APP / "route_backend_m365.py"
ROLE = "M365User"
SETTING = "require_member_of_m365_user"
_SAVED_MODULES = {}
ORG_POLICY = {"email": frozenset({"search_mail"}), "calendar": frozenset({"list_events"})}


def _settings_functions():
    """Lift the role helpers out of functions_settings without importing it (it loads config)."""
    tree = ast.parse(SETTINGS_MODULE.read_text(encoding="utf-8"))
    wanted = {"normalize_app_role_claims", "has_m365_user_app_role", "is_m365_enabled_for_user"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    assert {node.name for node in nodes} == wanted
    namespace = {"M365_USER_APP_ROLE": ROLE}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SETTINGS_MODULE), "exec"), namespace)
    return namespace


def _enterprise_module(settings):
    """functions_m365_enterprise with a stub settings module and a fixed organization policy."""
    namespace = _settings_functions()
    stub = types.ModuleType("functions_settings")
    stub.get_settings = lambda: settings
    stub.is_m365_enabled_for_user = namespace["is_m365_enabled_for_user"]
    _SAVED_MODULES.setdefault("functions_settings", sys.modules.get("functions_settings"))
    sys.modules["functions_settings"] = stub
    if str(APP) not in sys.path:
        sys.path.insert(0, str(APP))
    import functions_m365_enterprise as enterprise

    enterprise._read_source_policy = lambda: dict(ORG_POLICY)
    return enterprise


def _cleanup():
    """Put back whatever functions_settings module was loaded before the stub."""
    previous = _SAVED_MODULES.pop("functions_settings", None)
    if previous is None:
        sys.modules.pop("functions_settings", None)
    else:
        sys.modules["functions_settings"] = previous


def test_per_user_check_follows_setting_and_role():
    """Everyone passes while the requirement is off; only holders pass while it is on."""
    check = _settings_functions()["is_m365_enabled_for_user"]

    assert check({}, None) is True
    assert check({SETTING: False}, []) is True
    assert check({SETTING: True}, None) is False
    assert check({SETTING: True}, ["User"]) is False
    assert check({SETTING: True}, ["User", ROLE]) is True
    assert check({SETTING: True}, ["m365user"]) is True
    assert check({SETTING: True}, ROLE) is True


def test_source_policy_is_empty_for_a_caller_without_the_role():
    """The per-request policy, its sources and its refusals follow the caller's roles."""
    try:
        enterprise = _enterprise_module({SETTING: True})
        app = Flask(__name__)
        app.secret_key = "test-only"

        with app.test_request_context("/"):
            session["user"] = {"roles": ["User"]}
            assert enterprise.m365_caller_has_access() is False
            assert enterprise.get_m365_source_policy() == {}
            assert enterprise.m365_enabled_sources() == []
            assert enterprise.restrict_m365_functions("m365_email", ["search_mail"]) == []
            try:
                enterprise.require_m365_sources_enabled(["email"])
                raise AssertionError("A caller without the role was allowed a source")
            except enterprise.M365AccessNotGranted as refusal:
                assert refusal.code == "m365_role_required"
                assert isinstance(refusal, enterprise.M365SourceNotEnabled)
                assert isinstance(refusal, ValueError)

        with app.test_request_context("/"):
            session["user"] = {"roles": ["User", ROLE]}
            assert enterprise.m365_caller_has_access() is True
            assert enterprise.get_m365_source_policy() == ORG_POLICY
            assert enterprise.m365_enabled_sources() == ["calendar", "email"]
            enterprise.require_m365_sources_enabled(["email"])
            try:
                enterprise.require_m365_sources_enabled(["onedrive"])
                raise AssertionError("A source that is off was allowed")
            except enterprise.M365SourceNotEnabled as refusal:
                assert not isinstance(refusal, enterprise.M365AccessNotGranted)
                assert refusal.code == "m365_source_not_enabled"

        with app.test_request_context("/"):
            assert enterprise.get_m365_source_policy() == {}, "No signed-in user meets a required role"

        # Background work has no caller; it keeps the organization's bound.
        assert enterprise.m365_caller_has_access() is True
        assert enterprise.get_m365_source_policy() == ORG_POLICY
    finally:
        _cleanup()


def test_requirement_off_leaves_everyone_the_organization_policy():
    """With the setting off, a caller with no extra roles keeps every source."""
    try:
        enterprise = _enterprise_module({SETTING: False})
        app = Flask(__name__)
        app.secret_key = "test-only"
        with app.test_request_context("/"):
            session["user"] = {"roles": ["User"]}
            assert enterprise.get_m365_source_policy() == ORG_POLICY
    finally:
        _cleanup()


def test_every_delegated_token_for_a_caller_passes_the_gate():
    """get_m365_access_token checks the role before issuing a caller's token, inside its try."""
    tree = ast.parse(CONNECTIONS_MODULE.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "get_m365_access_token"
    )
    guarded = next(node for node in function.body if isinstance(node, ast.Try))
    source = ast.unparse(guarded.body)
    gate = source.index("m365_caller_has_access()")
    assert "raise M365AccessNotGranted()" in source
    assert gate < source.index("_direct_access_token("), "The role is checked after the token is issued"
    assert gate < source.index("acquire_workflow_token("), (
        "A signed-in caller's workflow run (Run now, chat, orchestration) skips the role check"
    )
    handlers = {ast.unparse(handler.type) for handler in guarded.handlers if handler.type is not None}
    assert "M365PolicyError" in handlers, "The refusal must come back as an error result, not an exception"


def test_workflow_token_follows_the_caller_and_spares_background_runs():
    """A caller without the role gets no workflow token in a request; a background run does."""
    try:
        enterprise = _enterprise_module({SETTING: True})
        import functions_m365_connections as connections

        issued = []

        class Service:
            def acquire_workflow_token(self, scopes, context):
                issued.append(context.workflow_id)
                return {"access_token": "workflow-token"}

        original = connections._service
        connections._service = Service()
        context = types.SimpleNamespace(workflow_id="wf-1")
        app = Flask(__name__)
        app.secret_key = "test-only"
        try:
            with app.test_request_context("/"):
                session["user"] = {"oid": "owner", "roles": ["User"]}
                refused = connections.get_m365_access_token(["Mail.Read"], context=context)
                assert refused.get("error") == "m365_role_required", refused
                assert issued == [], "A workflow token was issued to a caller without the role"

            with app.test_request_context("/"):
                session["user"] = {"oid": "owner", "roles": ["User", ROLE]}
                assert connections.get_m365_access_token(["Mail.Read"], context=context) == {
                    "access_token": "workflow-token"
                }

            # The workflow runner and pending delivery push a request with assembled roles.
            with app.test_request_context("/api/internal/workflows/run"):
                session["user"] = {"oid": "owner", "roles": ["User"]}
                enterprise.mark_m365_request_without_caller()
                assert enterprise.m365_caller_has_access() is True
                assert enterprise.get_m365_source_policy() == ORG_POLICY
                assert connections.get_m365_access_token(["Mail.Read"], context=context) == {
                    "access_token": "workflow-token"
                }

            # No request at all: a scheduled run.
            assert connections.get_m365_access_token(["Mail.Read"], context=context) == {
                "access_token": "workflow-token"
            }
            assert issued == ["wf-1", "wf-1", "wf-1"]
        finally:
            connections._service = original
    finally:
        _cleanup()


def test_synthetic_background_requests_are_marked():
    """The runner's and pending delivery's assembled requests say they have no caller."""
    runner = (APP / "functions_workflow_runner.py").read_text(encoding="utf-8")
    start = runner.index("def _ensure_execution_context(")
    body = runner[start:runner.index("\ndef ", start + 1)]
    assert body.index("session['user'] = {") < body.index("mark_m365_request_without_caller()")

    runtime = (APP / "functions_m365_runtime.py").read_text(encoding="utf-8")
    start = runtime.index("def delivery_context(")
    body = runtime[start:runtime.index("\n    def ", start + 1)]
    assert 'request_context_factory("/api/internal/m365-delivery") if background' in body
    assert "mark_m365_request_without_caller()" in body


def test_routes_answer_forbidden_and_tell_profile_why():
    """The refusal is a 403, and Profile is told when the role is why there are no sources."""
    routes = ROUTES_MODULE.read_text(encoding="utf-8")
    assert '"m365_role_required",' in routes
    assert '"access_granted": m365_caller_has_access(),' in routes

    profile = (APP / "templates" / "profile.html").read_text(encoding="utf-8")
    assert 'id="m365-access-not-granted"' in profile
    script = (APP / "static" / "js" / "profile" / "profile-m365.js").read_text(encoding="utf-8")
    assert "response.access_granted !== false" in script
    assert "m365-access-not-granted" in script

    cards = (ROOT / "application" / "v2_ui" / "src" / "components" / "settings" / "M365Cards.tsx").read_text(
        encoding="utf-8"
    )
    assert "response.access_granted !== false" in cards
    assert "has not given you access to Microsoft 365" in cards


def test_setting_is_registered_saved_and_shown():
    """Default, registry, admin field, form save, admin pane and app registration role agree."""
    settings_source = SETTINGS_MODULE.read_text(encoding="utf-8")
    assert f"'{SETTING}': False," in settings_source

    sys.path.insert(0, str(APP))
    try:
        from admin_app_roles import get_app_role_requirements
    finally:
        sys.path.remove(str(APP))
    entry = next(item for item in get_app_role_requirements() if item["key"] == SETTING)
    assert entry["role"] == ROLE
    assert entry["section_id"] == "m365-enterprise-connection"

    fields_source = (APP / "admin_settings_fields.py").read_text(encoding="utf-8")
    assert f'"key": "{SETTING}"' in fields_source
    assert "Require M365User App Role" in fields_source

    save_source = (APP / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    assert f"'{SETTING}': form_data.get('{SETTING}') == 'on'" in save_source

    pane = (APP / "templates" / "admin" / "_panes" / "enterprise-connections.html").read_text(encoding="utf-8")
    assert f'name="{SETTING}"' in pane
    assert f"Required app role value: <code>{ROLE}</code>." in pane

    roles = json.loads((ROOT / "deployers" / "azurecli" / "appRegistrationRoles.json").read_text(encoding="utf-8"))
    assert ROLE in {role.get("value") for role in roles}

    assert_app_version_at_least("1.0.293")


if __name__ == "__main__":
    tests = (
        test_per_user_check_follows_setting_and_role,
        test_source_policy_is_empty_for_a_caller_without_the_role,
        test_requirement_off_leaves_everyone_the_organization_policy,
        test_every_delegated_token_for_a_caller_passes_the_gate,
        test_workflow_token_follows_the_caller_and_spares_background_runs,
        test_synthetic_background_requests_are_marked,
        test_routes_answer_forbidden_and_tell_profile_why,
        test_setting_is_registered_saved_and_shown,
    )
    results = []
    for test in tests:
        print(f"Running {test.__name__}...")
        try:
            test()
            print("Test passed!")
            results.append(True)
        except Exception as exc:
            import traceback
            print(f"Test failed: {exc}")
            traceback.print_exc()
            results.append(False)
    sys.exit(0 if all(results) else 1)
