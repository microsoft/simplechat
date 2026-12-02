# profile_permissions.py
"""Run the profile page's group and public workspace creation checks.

Since #912 (3fab884e5) the legacy My Groups and My Public Workspaces pages redirect to
the profile page's Groups and Public Workspaces tabs, and ``profile()`` in
``route_frontend_profile.py`` decides who may create groups and public workspaces.
``creation_permissions`` runs those statements from the application source (from the
``user_roles`` assignment up to the ``return``) with the given settings and roles, so
tests check the decision itself rather than how it is written.
"""

import ast
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2] / "application" / "single_app"
ROUTE_FILE = APP_DIR / "route_frontend_profile.py"


def _profile_function(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "profile":
            return node
    raise AssertionError("profile() not found in route_frontend_profile.py")


def _permission_statements():
    tree = ast.parse(ROUTE_FILE.read_text(encoding="utf-8"))
    body = _profile_function(tree).body
    start = next(
        index for index, statement in enumerate(body)
        if isinstance(statement, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "user_roles" for target in statement.targets)
    )
    end = next(index for index, statement in enumerate(body) if isinstance(statement, ast.Return))
    return ast.Module(body=body[start:end], type_ignores=[])


def creation_permissions(settings, roles):
    """Return ``(can_create_groups, can_create_public_workspaces)`` for these inputs."""
    namespace = {"user": {"roles": list(roles)}, "settings": dict(settings)}
    exec(compile(_permission_statements(), str(ROUTE_FILE), "exec"), namespace)
    return namespace["can_create_groups"], namespace["can_create_public_workspaces"]


def profile_render_call():
    """Return the source of the ``render_template('profile.html', ...)`` call in profile()."""
    source = ROUTE_FILE.read_text(encoding="utf-8")
    profile = _profile_function(ast.parse(source))
    for statement in profile.body:
        if isinstance(statement, ast.Return):
            return ast.get_source_segment(source, statement.value) or ""
    raise AssertionError("profile() has no return")
