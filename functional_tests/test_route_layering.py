#!/usr/bin/env python3
# test_route_layering.py
"""
Functional test for services that no longer import route modules.
Version: 1.0.404
Implemented in: 1.0.256

This test ensures that nothing below the routes band names a route module, by import or by
string, that every definition moved out of a route has one copy which the route hands on, and
that the new base modules load nothing above the base band.
"""

import ast
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_support.chat_sources import CHAT_SOURCE_FILES


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"

# Each module that took definitions out of a route, and that route.
FROM_ROUTES = {
    **{file_name[:-3]: "route_backend_chats" for file_name in CHAT_SOURCE_FILES[:-1]},
    "functions_agent_model_endpoints": "route_backend_agents",
    "functions_chat_artifact_access": "route_enhanced_citations",
    "functions_control_center_metrics": "route_backend_control_center",
    "functions_v2_bundle": "route_frontend_v2",
}
# Definitions that moved between services, so the new modules close no cycle.
BETWEEN_SERVICES = {
    "functions_generated_artifact_history": "functions_generated_artifact_sources",
}
BASE_MODULES = ("functions_agent_stream_retry", "functions_chat_values", "functions_v2_bundle")


def read_layers():
    return json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))


def module_tree(name):
    path = APP / name.replace(".", "/")
    path = path / "__init__.py" if path.is_dir() else path.with_name(path.name + ".py")
    return ast.parse(path.read_text(encoding="utf-8-sig"))


def defined_names(name):
    found = []
    for node in module_tree(name).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.append(node.name)
        elif isinstance(node, ast.Assign):
            found += [target.id for target in node.targets if isinstance(target, ast.Name)]
    return [item for item in found if item != "__all__"]


def route_references(tree, routes):
    """Every place ``tree`` imports a route or holds its module name as a string."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names if alias.name in routes]
        elif isinstance(node, ast.ImportFrom) and node.module in routes:
            found.append((node.lineno, node.module))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in routes:
            found.append((node.lineno, node.value))
    return found


def test_nothing_below_the_routes_band_names_a_route():
    """A name looked up in ``sys.modules`` is a dependency the import guard cannot see."""
    layers = read_layers()
    routes = {name for name, band in layers["modules"].items() if band == "routes"}
    assert "route_backend_chats" in routes
    found = {
        name: references for name, band in layers["modules"].items() if band in ("base", "platform", "services")
        for references in [route_references(module_tree(name), routes)] if references
    }
    assert found == {}


def test_a_route_name_in_a_string_is_found():
    tree = ast.parse("import sys\nchats = sys.modules.get('route_backend_chats')\n")
    assert route_references(tree, {"route_backend_chats"}) == [(2, "route_backend_chats")]


def test_no_allowed_link_ends_at_a_route():
    layers = read_layers()
    assert set(FROM_ROUTES) | set(BETWEEN_SERVICES) <= set(layers["modules"])
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_each_chat_definition_has_one_copy():
    """Two copies of the stream registry or of a withheld-intent rule would drift apart unseen."""
    owners = {}
    for file_name in CHAT_SOURCE_FILES:
        for name in set(defined_names(file_name[:-3])):
            owners.setdefault(name, []).append(file_name)
    assert {name: files for name, files in owners.items() if len(files) > 1} == {}


@pytest.mark.parametrize("new,old", sorted({**FROM_ROUTES, **BETWEEN_SERVICES}.items()))
def test_the_old_module_defines_no_second_copy(new, old):
    moved = set(defined_names(new))
    assert moved
    assert not moved & set(defined_names(old))
    imported = {
        alias.name for node in module_tree(old).body
        if isinstance(node, ast.ImportFrom) and node.module == new for alias in node.names
    }
    assert imported <= moved
    assert imported or old not in FROM_ROUTES.values(), f"{old} no longer uses {new}"


@pytest.mark.parametrize("name", BASE_MODULES)
def test_the_base_modules_load_only_base_modules(name):
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2]); "
        "from pathlib import Path; root = Path(sys.argv[1]).resolve(); "
        "print('\\n'.join(sorted(n for n, m in sys.modules.items() if getattr(m, '__file__', None) "
        "and Path(m.__file__).resolve().is_relative_to(root))))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(APP), name], capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    loaded = completed.stdout.split()
    assert name in loaded
    bands = read_layers()["modules"]
    assert {module: bands.get(module) for module in loaded if bands.get(module) != "base"} == {}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
