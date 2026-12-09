#!/usr/bin/env python3
# test_orchestration_app_role.py
"""
Functional test for the OrchestrationUser app role requirement.
Version: 1.0.139
Implemented in: 1.0.139

This test ensures that chat orchestration can be narrowed to holders of the OrchestrationUser
app role: the per-user check follows the deployment switch and the role, every orchestration
route that starts or acts on a turn asks it with the caller's session roles, the V2 bootstrap
hides Orchestrate mode from a user without the role, and the setting is registered, saved and
shown in Admin Settings with the role defined for the app registration.

The real functions are lifted from their modules by AST and run with stubs, so no live
application, settings store, credentials or Azure service is used.
"""

import ast
import json
import sys
from pathlib import Path

from flask import Flask, session

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

SETTINGS_MODULE = APP / "functions_settings.py"
ORCHESTRATION_ROUTES = APP / "route_backend_orchestration.py"
BACKEND_V2 = APP / "route_backend_v2.py"
ROLE = "OrchestrationUser"
SETTING = "require_member_of_orchestration_user"

# Every route body or helper that starts, continues or changes an orchestrated turn.
GATED_FUNCTIONS = (
    "_plan_edit_identity",
    "orchestration_plan",
    "_run_saved_plan",
    "orchestration_retry",
    "orchestration_continue_paused_run",
    "regenerate_orchestration_message",
)


def _functions(path):
    """Map every function name in a module, nested ones included, to its node."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            found.setdefault(node.name, node)
    return tree, found


def _load(path, names, namespace):
    """Compile the named top-level functions of a module into ``namespace``."""
    _, found = _functions(path)
    module = ast.Module(body=[found[name] for name in names], type_ignores=[])
    exec(compile(module, str(path), "exec"), namespace)
    return namespace


def _settings_functions():
    namespace = {"ORCHESTRATION_USER_APP_ROLE": ROLE}
    return _load(
        SETTINGS_MODULE,
        ("normalize_app_role_claims", "has_orchestration_user_app_role",
         "is_chat_orchestration_enabled_for_user"),
        namespace,
    )


def test_per_user_check_follows_switch_and_role():
    """Orchestration is off for everyone when the switch is off, and for non-holders when required."""
    check = _settings_functions()["is_chat_orchestration_enabled_for_user"]

    assert check({}, [ROLE]) is False
    assert check({"enable_chat_orchestration": False, SETTING: False}, [ROLE]) is False
    assert check({"enable_chat_orchestration": True}, []) is True
    assert check({"enable_chat_orchestration": True, SETTING: False}, None) is True
    assert check({"enable_chat_orchestration": True, SETTING: True}, None) is False
    assert check({"enable_chat_orchestration": True, SETTING: True}, ["User"]) is False
    assert check({"enable_chat_orchestration": True, SETTING: True}, ["User", ROLE]) is True
    assert check({"enable_chat_orchestration": True, SETTING: True}, ["orchestrationuser"]) is True
    assert check({"enable_chat_orchestration": True, SETTING: True}, ROLE) is True


def test_routes_check_the_callers_session_roles():
    """``_orchestration_enabled`` reads the session's roles and fails closed outside a request."""
    from flask import has_request_context

    settings_ns = _settings_functions()
    namespace = _load(
        ORCHESTRATION_ROUTES,
        ("_orchestration_enabled",),
        {
            "session": session,
            "has_request_context": has_request_context,
            "is_chat_orchestration_enabled_for_user": settings_ns["is_chat_orchestration_enabled_for_user"],
        },
    )
    enabled = namespace["_orchestration_enabled"]
    required = {"enable_chat_orchestration": True, SETTING: True}
    open_to_all = {"enable_chat_orchestration": True}

    app = Flask(__name__)
    app.secret_key = "test-only"
    with app.test_request_context("/"):
        session["user"] = {"roles": ["User"]}
        assert enabled(required) is False
        assert enabled(open_to_all) is True
        session["user"] = {"roles": ["User", ROLE]}
        assert enabled(required) is True
        session.pop("user")
        assert enabled(required) is False

    assert enabled(required) is False
    assert enabled(open_to_all) is True


def test_every_acting_route_asks_the_per_user_gate():
    """Each route that starts or changes an orchestrated turn calls ``_orchestration_enabled``."""
    _, found = _functions(ORCHESTRATION_ROUTES)
    missing = []
    for name in GATED_FUNCTIONS:
        node = found.get(name)
        assert node is not None, f"{name} not found in route_backend_orchestration.py"
        calls = {
            call.func.id
            for call in ast.walk(node)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        }
        if "_orchestration_enabled" not in calls:
            missing.append(name)
    assert not missing, f"Routes that skip the orchestration role gate: {missing}"

    source = ORCHESTRATION_ROUTES.read_text(encoding="utf-8")
    assert "get('enable_chat_orchestration')" not in source, (
        "A route reads the deployment switch directly instead of the per-user gate"
    )


def test_bootstrap_hides_orchestrate_mode_without_the_role():
    """The V2 bootstrap's flag and orchestration block both follow the per-user answer."""
    source = BACKEND_V2.read_text(encoding="utf-8")
    assert '"enable_chat_orchestration": measure(' in source
    assert 'enabled_for_user=per_user_overrides.get("enable_chat_orchestration")' in source

    namespace = _load(
        BACKEND_V2,
        ("_build_orchestration",),
        {
            "resolve_available_capabilities": lambda *args, **kwargs: [],
            "build_capability_client_projection": lambda capabilities: [],
        },
    )
    build = namespace["_build_orchestration"]
    settings = {"enable_chat_orchestration": True, SETTING: True}

    assert build(settings, settings)["enabled"] is True
    assert build(settings, settings, enabled_for_user=True)["enabled"] is True
    assert build(settings, settings, enabled_for_user=False)["enabled"] is False
    off = {"enable_chat_orchestration": False}
    assert build(off, off, enabled_for_user=True)["enabled"] is False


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
    assert entry["depends_on"] == "enable_chat_orchestration"

    fields_source = (APP / "admin_settings_fields.py").read_text(encoding="utf-8")
    assert f'"key": "{SETTING}"' in fields_source
    assert "Require OrchestrationUser App Role" in fields_source

    save_source = (APP / "route_frontend_admin_settings.py").read_text(encoding="utf-8")
    assert f"'{SETTING}': form_data.get('{SETTING}') == 'on'" in save_source

    pane = (APP / "templates" / "admin" / "_panes" / "chat-orchestration.html").read_text(encoding="utf-8")
    assert f'name="{SETTING}"' in pane
    assert f"Required app role value: <code>{ROLE}</code>." in pane

    roles = json.loads((ROOT / "deployers" / "azurecli" / "appRegistrationRoles.json").read_text(encoding="utf-8"))
    assert ROLE in {role.get("value") for role in roles}

    assert_app_version_at_least("1.0.139")


if __name__ == "__main__":
    tests = (
        test_per_user_check_follows_switch_and_role,
        test_routes_check_the_callers_session_roles,
        test_every_acting_route_asks_the_per_user_gate,
        test_bootstrap_hides_orchestrate_mode_without_the_role,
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
