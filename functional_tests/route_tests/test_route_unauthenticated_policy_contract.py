#!/usr/bin/env python3
# test_route_unauthenticated_policy_contract.py
"""
Functional test for route unauthenticated access policy contract.
Version: 1.0.75
Implemented in: 0.242.069
Workflow result context coverage: 0.261.214
Workflow run status coverage: 0.261.227
Workflow hand-off coverage: 0.261.250
Access restricted screen coverage: 0.261.297
Review center ids, bulk and approvals summary coverage: 0.261.298
Review center AI assist coverage: 0.261.299
Shared map viewer coverage: 1.0.75
Workspace chat-link navigation coverage: 0.261.473

This test ensures every SimpleChat route has an explicit expected unauthenticated
access behavior: public, browser-session authenticated, admin-only, or external
bearer-token protected.
"""

import ast
from dataclasses import dataclass
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[2]
APP_DIR = ROOT_DIR / "application" / "single_app"

PUBLIC_PATHS = {
    "/",
    "/login",
    "/getAToken",
    "/getATokenApi",
    "/logout",
    "/logout/local",
    "/terms-of-use",
    "/terms-of-use/accept",
    "/terms-of-use/decline",
    "/ci-auth/session",
    "/robots933456.txt",
    "/favicon.ico",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/api/mcp",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server",
    "/static/js/<path:filename>",
    "/acceptable_use_policy.html",
    "/auth/teams/token-exchange",
    "/external/healthcheck",
    "/external/healthcheckz",
}

EXTERNAL_BEARER_PATH_PREFIXES = (
    "/external/public_documents",
)

INBOUND_MCP_BEARER_PATH_PREFIXES = (
    "/api/mcp",
)

ADMIN_PATH_PREFIXES = (
    "/admin/",
    "/api/admin/",
    "/api/v2/control-center/",
    "/api/semantic-kernel/plugins",
)

LOGIN_ONLY_PATH_PREFIXES = (
    "/custom/",
    "/api/custom/",
    "/api/approvals",
    "/swagger",
    "/api/swagger/",
    # The Access restricted screen: a suspended or blocked user is refused by user_required
    # and sent here, so it needs a signed-in session and nothing more. It only ever
    # describes the signed-in user's own restriction.
    "/access-restricted",
    "/v2/access-restricted",
    "/api/v2/access-restriction",
)

USER_SESSION_PATH_PREFIXES = (
    "/l/",
    "/bitbucket/",
    # The classic shared map viewer; the map data comes from /api/shared-maps, which checks the conversation or document.
    "/maps/",
    "/conversation/",
    "/content-review",
    "/feedback/submit",
    "/feedback/my",
    "/api/",
    "/agents",
    "/approvals",
    "/chats",
    "/conversations",
    "/group_workspaces",
    "/groups/",
    "/my_groups",
    "/my_feedback",
    "/my_public_workspaces",
    "/notifications",
    "/profile",
    "/public_workspaces",
    "/public_directory",
    "/safety_violations",
    "/set_active_group",
    "/set_active_public_workspace",
    "/support/",
    "/upload",
    "/v2",
    "/view_document",
    "/view_pdf",
    "/workspace",
    "/workflow-activity",
)

SPECIALIZED_ADMIN_PATH_PREFIXES = (
    "/feedback/review",
    "/feedback/retest",
)


@dataclass(frozen=True)
class RouteFunction:
    file_name: str
    function_name: str
    route_target: str
    path: str
    decorator_names: tuple[str, ...]
    line_number: int


def read_text(path: Path) -> str:
    """Read a UTF-8 text file from the repository."""
    return path.read_text(encoding="utf-8")


def dotted_name(node: ast.AST) -> str:
    """Return a dotted name for supported AST node types."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return dotted_name(node.func)
    return ""


def route_path(route_decorator: ast.Call) -> str:
    """Return the literal path from a Flask route decorator."""
    if route_decorator.args and isinstance(route_decorator.args[0], ast.Constant):
        return str(route_decorator.args[0].value)
    return ""


def iter_route_functions() -> list[RouteFunction]:
    """Return first-party route functions from application/single_app Python files."""
    routes = []
    for file_path in sorted(APP_DIR.glob("*.py")):
        if file_path.name == "swagger_wrapper.py":
            source = "\n".join(
                line for index, line in enumerate(read_text(file_path).splitlines(), start=1)
                if index >= 100
            )
        else:
            source = read_text(file_path)
        tree = ast.parse(source, filename=str(file_path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in node.decorator_list:
                if not isinstance(decorator, ast.Call):
                    continue
                decorator_name = dotted_name(decorator.func)
                if not decorator_name.endswith(".route"):
                    continue
                routes.append(
                    RouteFunction(
                        file_name=file_path.name,
                        function_name=node.name,
                        route_target=decorator_name.rsplit(".", 1)[0],
                        path=route_path(decorator),
                        decorator_names=tuple(dotted_name(item.func if isinstance(item, ast.Call) else item) for item in node.decorator_list),
                        line_number=node.lineno,
                    )
                )
    return routes


def matches_prefix(path: str, prefixes: tuple[str, ...]) -> bool:
    """Return True when a route path starts with any policy prefix."""
    return any(path == prefix.rstrip("/") or path.startswith(prefix) for prefix in prefixes)


def expected_policy(path: str) -> str:
    """Return the expected unauthenticated behavior category for one path."""
    if path in PUBLIC_PATHS:
        return "public"
    if matches_prefix(path, EXTERNAL_BEARER_PATH_PREFIXES):
        return "external_bearer_401"
    if matches_prefix(path, INBOUND_MCP_BEARER_PATH_PREFIXES):
        return "inbound_mcp_bearer_401_or_404"
    if matches_prefix(path, ADMIN_PATH_PREFIXES):
        return "session_admin_401_or_redirect"
    if matches_prefix(path, SPECIALIZED_ADMIN_PATH_PREFIXES):
        return "session_specialized_admin_401_or_redirect"
    if matches_prefix(path, LOGIN_ONLY_PATH_PREFIXES):
        return "session_login_401_or_redirect"
    if matches_prefix(path, USER_SESSION_PATH_PREFIXES):
        return "session_user_401_or_redirect"
    return "unclassified"


def test_every_route_has_unauthenticated_access_policy() -> None:
    """Verify every route path has an explicit unauthenticated access policy."""
    unclassified = [route for route in iter_route_functions() if expected_policy(route.path) == "unclassified"]
    assert unclassified == [], "Routes without unauthenticated policy: " + "; ".join(
        f"{route.file_name}:{route.line_number}:{route.function_name}:{route.path}"
        for route in unclassified
    )


def test_public_routes_do_not_use_session_or_bearer_auth_decorators() -> None:
    """Verify public routes are intentionally public in the source contract."""
    guarded_public = []
    for route in iter_route_functions():
        if expected_policy(route.path) != "public":
            continue
        forbidden_decorators = {
            "login_required",
            "user_required",
            "admin_required",
            "accesstoken_required",
            "control_center_required",
            "feedback_admin_required",
            "safety_violation_admin_required",
        }
        if forbidden_decorators.intersection(route.decorator_names):
            guarded_public.append(route)

    assert guarded_public == [], "Public routes have auth decorators: " + "; ".join(
        f"{route.file_name}:{route.line_number}:{route.function_name}:{route.path}"
        for route in guarded_public
    )


def test_external_routes_use_bearer_auth_decorator() -> None:
    """Verify external API routes keep bearer-token runtime auth."""
    missing_bearer = []
    for route in iter_route_functions():
        if expected_policy(route.path) != "external_bearer_401":
            continue
        if "accesstoken_required" not in route.decorator_names:
            missing_bearer.append(route)

    assert missing_bearer == [], "External bearer routes missing @accesstoken_required: " + "; ".join(
        f"{route.file_name}:{route.line_number}:{route.function_name}:{route.path}"
        for route in missing_bearer
    )


def test_sensitive_admin_routes_have_admin_or_specialized_route_decorator() -> None:
    """Verify admin routes keep route-specific admin or specialized role checks."""
    missing_admin = []
    accepted_admin_decorators = {
        "admin_required",
        "control_center_required",
        "feedback_admin_required",
        "safety_violation_admin_required",
    }
    for route in iter_route_functions():
        if expected_policy(route.path) not in {
            "session_admin_401_or_redirect",
            "session_specialized_admin_401_or_redirect",
        }:
            continue
        if not accepted_admin_decorators.intersection(route.decorator_names):
            missing_admin.append(route)

    assert missing_admin == [], "Admin routes missing admin/specialized route decorators: " + "; ".join(
        f"{route.file_name}:{route.line_number}:{route.function_name}:{route.path}"
        for route in missing_admin
    )


def test_workflow_result_context_requires_a_signed_in_user_session() -> None:
    """The chat chip's workflow result descriptor is never public or bearer-only."""
    path = "/api/user/workflows/<workflow_id>/runs/<run_id>/result-context"
    matches = [route for route in iter_route_functions() if route.path == path]

    assert [route.function_name for route in matches] == ["get_user_workflow_run_result_context"]
    assert expected_policy(path) == "session_user_401_or_redirect"
    assert {"login_required", "user_required"} <= set(matches[0].decorator_names)


def test_v2_scope_requires_a_signed_in_user_session() -> None:
    """The lightweight scope confirmation is never public or bearer-only."""
    path = "/api/v2/scope"
    matches = [route for route in iter_route_functions() if route.path == path]
    assert [route.function_name for route in matches] == ["v2_scope"]
    assert expected_policy(path) == "session_user_401_or_redirect"
    assert {"swagger_route", "login_required", "user_required"} <= set(matches[0].decorator_names)


def test_workflow_run_status_requires_a_signed_in_user_session() -> None:
    """The run card's status rows are never public or bearer-only.

    Explicit raises keep this check under ``python -O``.
    """
    path = "/api/v2/orchestration/workflow-runs/status"
    matches = [route for route in iter_route_functions() if route.path == path]

    if [route.function_name for route in matches] != ["orchestration_workflow_run_status"]:
        raise AssertionError(f"Unexpected status route functions: {[route.function_name for route in matches]}.")
    if expected_policy(path) != "session_user_401_or_redirect":
        raise AssertionError(f"Status route policy changed: {expected_policy(path)}.")
    required = {"login_required", "user_required", "enabled_required", "workflow_user_required"}
    if not required <= set(matches[0].decorator_names):
        raise AssertionError(f"Status route is missing guards: {sorted(required - set(matches[0].decorator_names))}.")
    if "accesstoken_required" in matches[0].decorator_names:
        raise AssertionError("Status route must not accept bearer tokens.")


def test_workflow_handoff_routes_require_a_signed_in_user_session() -> None:
    """The hand-off card's reads and decisions are never public or bearer-only.

    Explicit raises keep this check under ``python -O``.
    """
    prefix = "/api/v2/orchestration/runs/<run_id>/workflow-handoffs"
    expected = {
        prefix: "orchestration_workflow_handoffs",
        f"{prefix}/<handoff_id>/accept": "orchestration_accept_workflow_handoff",
        f"{prefix}/<handoff_id>/deny": "orchestration_deny_workflow_handoff",
        f"{prefix}/<handoff_id>/draft": "orchestration_workflow_handoff_draft",
    }
    matches = [route for route in iter_route_functions() if route.path.startswith(prefix)]
    found = {route.path: route.function_name for route in matches}
    if len(matches) != len(expected) or found != expected:
        raise AssertionError(f"Unexpected hand-off routes: {sorted(found.items())}.")
    required = {"login_required", "user_required", "enabled_required", "workflow_user_required"}
    for route in matches:
        if expected_policy(route.path) != "session_user_401_or_redirect":
            raise AssertionError(f"{route.function_name} policy changed: {expected_policy(route.path)}.")
        if not required <= set(route.decorator_names):
            missing = sorted(required - set(route.decorator_names))
            raise AssertionError(f"{route.function_name} is missing guards: {missing}.")
        if "accesstoken_required" in route.decorator_names:
            raise AssertionError(f"{route.function_name} must not accept bearer tokens.")


def test_plan_replay_routes_require_a_signed_in_user_session() -> None:
    """Previewing or saving a chat plan as a repeating workflow is never public or bearer-only.

    Explicit raises keep this check under ``python -O``.
    """
    path = "/api/v2/orchestration/runs/<run_id>/plan-replay"
    expected = {
        "orchestration_plan_replay_preview": path,
        "orchestration_create_plan_replay": path,
    }
    matches = [route for route in iter_route_functions() if route.path.startswith(path)]
    found = {route.function_name: route.path for route in matches}
    if len(matches) != len(expected) or found != expected:
        raise AssertionError(f"Unexpected plan replay routes: {sorted(found.items())}.")
    required = {"login_required", "user_required", "enabled_required", "workflow_user_required"}
    for route in matches:
        if expected_policy(route.path) != "session_user_401_or_redirect":
            raise AssertionError(f"{route.function_name} policy changed: {expected_policy(route.path)}.")
        if not required <= set(route.decorator_names):
            missing = sorted(required - set(route.decorator_names))
            raise AssertionError(f"{route.function_name} is missing guards: {missing}.")
        if "accesstoken_required" in route.decorator_names:
            raise AssertionError(f"{route.function_name} must not accept bearer tokens.")


def test_access_restricted_routes_require_a_session_but_not_an_unrestricted_account() -> None:
    """The Access restricted screen answers a signed-in user, never an anonymous one.

    Explicit raises keep this check under ``python -O``.
    """
    expected = {
        "/v2/access-restricted": "v2_access_restricted",
        "/api/v2/access-restriction": "v2_access_restriction",
        "/access-restricted": "access_restricted",
    }
    matches = [route for route in iter_route_functions() if route.path in expected]
    found = {route.path: route.function_name for route in matches}
    if len(matches) != len(expected) or found != expected:
        raise AssertionError(f"Unexpected Access restricted routes: {sorted(found.items())}.")
    for route in matches:
        if expected_policy(route.path) != "session_login_401_or_redirect":
            raise AssertionError(f"{route.function_name} policy changed: {expected_policy(route.path)}.")
        if "login_required" not in route.decorator_names:
            raise AssertionError(f"{route.function_name} must require a signed-in session.")
        if "user_required" in route.decorator_names or "accesstoken_required" in route.decorator_names:
            raise AssertionError(f"{route.function_name} must stay reachable by a restricted user.")
    # Every other V2 page still requires an unrestricted account.
    if expected_policy("/v2/chat") != "session_user_401_or_redirect":
        raise AssertionError("The V2 app lost its user-session policy.")


def test_review_center_routes_are_never_public_or_bearer_only() -> None:
    """The Review center's new routes answer only a signed-in session with the right role.

    Explicit raises keep this check under ``python -O``.
    """
    expected = {
        "/api/safety/logs/ids": ("get_safety_log_ids", "session_user_401_or_redirect", "safety_violation_admin_required"),
        "/api/safety/logs/bulk": ("bulk_update_safety_logs", "session_user_401_or_redirect", "safety_violation_admin_required"),
        "/feedback/review/ids": ("feedback_review_ids", "session_specialized_admin_401_or_redirect", "feedback_admin_required"),
        "/feedback/review/bulk": ("feedback_review_bulk", "session_specialized_admin_401_or_redirect", "feedback_admin_required"),
        "/api/admin/review/feedback/assist": (
            "feedback_review_assist", "session_admin_401_or_redirect", "feedback_admin_required",
        ),
        "/api/admin/review/safety/assist": (
            "safety_review_assist", "session_admin_401_or_redirect", "safety_violation_admin_required",
        ),
        "/api/approvals/stats": ("api_get_approval_stats", "session_login_401_or_redirect", "login_required"),
    }
    routes = {route.path: route for route in iter_route_functions() if route.path in expected}
    for path, (function_name, policy, guard) in expected.items():
        route = routes.get(path)
        if route is None or route.function_name != function_name:
            raise AssertionError(f"Review center route {path} moved or was renamed.")
        if expected_policy(path) != policy:
            raise AssertionError(f"{path} policy changed: {expected_policy(path)}.")
        if "login_required" not in route.decorator_names or guard not in route.decorator_names:
            raise AssertionError(f"{path} lost its guards: {route.decorator_names}.")
        if "accesstoken_required" in route.decorator_names:
            raise AssertionError(f"{path} must not accept bearer tokens.")


if __name__ == "__main__":
    tests = [
        test_every_route_has_unauthenticated_access_policy,
        test_public_routes_do_not_use_session_or_bearer_auth_decorators,
        test_external_routes_use_bearer_auth_decorator,
        test_sensitive_admin_routes_have_admin_or_specialized_route_decorator,
        test_workflow_result_context_requires_a_signed_in_user_session,
        test_workflow_run_status_requires_a_signed_in_user_session,
        test_workflow_handoff_routes_require_a_signed_in_user_session,
        test_plan_replay_routes_require_a_signed_in_user_session,
        test_access_restricted_routes_require_a_session_but_not_an_unrestricted_account,
        test_review_center_routes_are_never_public_or_bearer_only,
    ]
    results = []
    for test in tests:
        print(f"\nRunning {test.__name__}...")
        try:
            test()
            print("PASS")
            results.append(True)
        except Exception as exc:
            print(f"FAIL: {exc}")
            results.append(False)

    passed = sum(results)
    print(f"\nResults: {passed}/{len(results)} tests passed")
    raise SystemExit(0 if all(results) else 1)
