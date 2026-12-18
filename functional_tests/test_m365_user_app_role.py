#!/usr/bin/env python3
# test_m365_user_app_role.py
"""
Functional test for the M365User app role requirement.
Version: 1.0.294
Implemented in: 1.0.294

This test ensures that Microsoft 365 can be narrowed to holders of the M365User app role:
the per-user check follows the setting and the role, a signed-in caller without the role
gets an empty source policy and a refusal that names the role, background work outside a
request keeps the organization's policy, every delegated token for a caller passes the gate,
every run a person starts, queues, resumes or continues is checked against that person's own
roles before anything is queued (durable and group runs included), scheduled runs are not,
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


RUNTIME_MODULE = APP / "functions_m365_runtime.py"
WORKFLOW_ROUTES_MODULE = APP / "route_backend_workflows.py"
MANIFEST = [{"id": "m365-mail", "type": "m365_email", "enabled_functions": ["search_mail"]}]


def _lift(path, names, namespace):
    """Run the named top-level functions of a module in ``namespace`` without importing the module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def _admission(manifests, resolved=None):
    """The real require_m365_workflow_admission over the workflow's typed Microsoft 365 manifest."""
    from functions_m365_context import M365PolicyError

    def workflow_m365_manifests(workflow):
        resolved.append(workflow["id"]) if resolved is not None else None
        if isinstance(manifests, Exception):
            raise manifests
        return manifests, dict(workflow)

    namespace = _lift(RUNTIME_MODULE, ["require_m365_workflow_admission"], {
        "M365PolicyError": M365PolicyError,
        "workflow_m365_manifests": workflow_m365_manifests,
        "load_current_workflow": lambda workflow: dict(workflow),
    })
    return namespace["require_m365_workflow_admission"]


def test_admission_refuses_a_caller_without_the_role_only_for_workflows_that_use_m365():
    """The run check reads the typed manifest only for a caller the requirement leaves out."""
    try:
        enterprise = _enterprise_module({SETTING: True})
        from functions_m365_context import M365PolicyError

        workflow = {"id": "wf-1", "user_id": "owner"}
        resolved = []
        assert _admission(MANIFEST, resolved)(workflow, ["User", ROLE]) is None
        assert resolved == [], "A holder's run should not resolve the manifest"

        try:
            _admission(MANIFEST, resolved)(workflow, ["User"])
            raise AssertionError("A caller without the role started a workflow that reads Microsoft 365")
        except enterprise.M365AccessNotGranted as refusal:
            assert refusal.code == "m365_role_required"
        assert resolved == ["wf-1"]

        assert _admission([])(workflow, ["User"]) is None, "A workflow without Microsoft 365 is not gated"
        try:
            _admission(M365PolicyError("m365_agent_unavailable", "gone"))(workflow, ["User"])
            raise AssertionError("A workflow whose Microsoft 365 use is unknown was let through")
        except enterprise.M365AccessNotGranted:
            pass
        assert _admission(MANIFEST)(workflow, ["User"], settings={SETTING: False}) is None
    finally:
        _cleanup()


def test_run_routes_refuse_a_group_member_without_the_role_with_their_own_roles():
    """The route helper checks the signed-in person, not the owner a group run later executes as."""
    try:
        _enterprise_module({SETTING: True})
        from functions_m365_context import M365PolicyError

        class RuntimeUnavailable(Exception):
            pass

        app = Flask(__name__)
        app.secret_key = "test-only"
        from flask import jsonify

        namespace = _lift(WORKFLOW_ROUTES_MODULE, ["_m365_admission_refusal"], {
            "require_m365_workflow_admission": _admission(MANIFEST),
            "M365PolicyError": M365PolicyError, "AzureError": RuntimeError, "RuntimeUnavailable": RuntimeUnavailable,
            "jsonify": jsonify, "session": session, "log_event": lambda *args, **kwargs: None, "logging": __import__("logging"),
        })
        refusal_for = namespace["_m365_admission_refusal"]
        group_workflow = {"id": "wf-group", "user_id": "group-owner", "group_id": "group-1"}

        with app.test_request_context("/api/group/workflows/wf-group/run", method="POST"):
            session["user"] = {"oid": "member", "roles": ["User"]}
            response, status = refusal_for(group_workflow)
            assert status == 403
            assert response.get_json() == {
                "error": "Your administrator has not given you access to Microsoft 365.",
                "code": "m365_role_required",
            }

        with app.test_request_context("/api/group/workflows/wf-group/run", method="POST"):
            session["user"] = {"oid": "member", "roles": ["User", ROLE]}
            assert refusal_for(group_workflow) is None
    finally:
        _cleanup()


def _body(source, name):
    tree = ast.parse(source)
    node = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    return ast.unparse(node)


def test_every_person_started_run_is_checked_before_it_is_queued_or_run():
    """Run now (durable or not), resume, durable decisions and chat-started runs check first."""
    routes = WORKFLOW_ROUTES_MODULE.read_text(encoding="utf-8")
    for name, later in (
        ("run_user_workflow", ("_queue_workflow_response(", "run_personal_workflow(")),
        ("run_group_workflow_route", ("_queue_workflow_response(", "run_group_workflow(")),
        ("resume_failed_user_workflow_items", ("acquire_distributed_task_lock(", "run_personal_workflow(")),
        ("resume_failed_group_workflow_items", ("acquire_distributed_task_lock(", "run_group_workflow(")),
        ("_workflow_runtime_response", ("decide_workflow_runtime(",)),
    ):
        body = _body(routes, name)
        gate = body.index("_m365_admission_refusal(workflow)")
        for call in later:
            assert gate < body.index(call), f"{name} reaches {call} before the M365User check"

    chat = _body((APP / "functions_orchestration_workflow_runs.py").read_text(encoding="utf-8"), "_start")
    assert chat.index("_require_m365_admission(workflow, getattr(context, 'user_roles', None), settings)") < (
        chat.index("_queue_workflow_run(")
    )


def test_scheduled_runs_are_not_checked_for_a_person():
    """A scheduled or worker-continued run has no signed-in person; its binding governs it."""
    for module in ("background_tasks.py", "functions_workflow_runtime_worker.py", "functions_workflow_runner.py"):
        source = (APP / module).read_text(encoding="utf-8")
        assert "require_m365_workflow_admission" not in source, f"{module} checks a person it does not have"
        assert "_m365_admission_refusal" not in source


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

    assert_app_version_at_least("1.0.294")


if __name__ == "__main__":
    tests = (
        test_per_user_check_follows_setting_and_role,
        test_source_policy_is_empty_for_a_caller_without_the_role,
        test_requirement_off_leaves_everyone_the_organization_policy,
        test_every_delegated_token_for_a_caller_passes_the_gate,
        test_workflow_token_follows_the_caller_and_spares_background_runs,
        test_synthetic_background_requests_are_marked,
        test_admission_refuses_a_caller_without_the_role_only_for_workflows_that_use_m365,
        test_run_routes_refuse_a_group_member_without_the_role_with_their_own_roles,
        test_every_person_started_run_is_checked_before_it_is_queued_or_run,
        test_scheduled_runs_are_not_checked_for_a_person,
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
