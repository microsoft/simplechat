# route_decorators.py
"""Read the Flask route functions of an application file and their decorators.

Route files moved from ``@app.route`` to blueprint ``@bp.route`` (094424bc0), and some
routes now span several lines, so tests that counted ``@app.route(`` lines found none.
This parses the file instead and reports each route function with its decorators in
order, so a test can check placement and coverage per route.
"""

import ast
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[2] / "application" / "single_app"


def _dotted_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    if isinstance(node, ast.Call):
        return _dotted_name(node.func)
    return None


def _decorator_text(source, node):
    return ast.get_source_segment(source, node) or ""


def _is_route(node):
    name = _dotted_name(node)
    return isinstance(node, ast.Call) and bool(name) and name.endswith(".route")


def route_functions(file_name):
    """Return one dict per route function in ``application/single_app/<file_name>``.

    Each dict has ``name``, ``paths`` (every route path on the function), ``methods``
    (upper-case, ``GET`` when none are given), ``decorators`` (each decorator's source
    text, outermost first) and ``decorator_names`` (their dotted names).
    """
    source = (APP_DIR / file_name).read_text(encoding="utf-8")
    tree = ast.parse(source)
    routes = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        route_nodes = [decorator for decorator in node.decorator_list if _is_route(decorator)]
        if not route_nodes:
            continue
        paths, methods = [], set()
        for route in route_nodes:
            if route.args and isinstance(route.args[0], ast.Constant):
                paths.append(route.args[0].value)
            given = [keyword.value for keyword in route.keywords if keyword.arg == "methods"]
            if given and isinstance(given[0], (ast.List, ast.Tuple)):
                methods.update(str(item.value).upper() for item in given[0].elts if isinstance(item, ast.Constant))
            else:
                methods.add("GET")
        routes.append({
            "name": node.name,
            "paths": paths,
            "methods": methods,
            "decorators": [_decorator_text(source, decorator) for decorator in node.decorator_list],
            "decorator_names": [_dotted_name(decorator) for decorator in node.decorator_list],
        })
    return routes


def swagger_placement_issues(routes):
    """Return the names of routes whose ``@swagger_route(security=get_auth_security())``
    is missing or not immediately after the last route decorator."""
    issues = []
    for route in routes:
        last_route = max(index for index, name in enumerate(route["decorator_names"]) if name and name.endswith(".route"))
        following = route["decorators"][last_route + 1] if last_route + 1 < len(route["decorators"]) else ""
        if following.replace(" ", "") != "swagger_route(security=get_auth_security())":
            issues.append(route["name"])
    return issues


def endpoints(routes):
    """Return the set of ``(path, method)`` pairs the routes serve."""
    return {(path, method) for route in routes for path in route["paths"] for method in route["methods"]}
