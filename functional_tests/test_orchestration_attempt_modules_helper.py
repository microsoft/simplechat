#!/usr/bin/env python3
# test_orchestration_attempt_modules_helper.py
"""
Functional test for the test helper that sees the orchestration route and its two modules as one.
Version: 1.0.426
Implemented in: 1.0.426

This test ensures that a name replaced through ``attempt_modules()`` is replaced in every module
that has it and put back, that a missing name fails unless the test says ``raising=False``, and
that each patch of a missing name is listed here. Such a patch changes nothing the modules call,
so an unlisted one could hide a test that no longer tests anything.
"""

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.orchestration_attempt_modules import APPLICATION, MODULE_NAMES, AttemptModules

TESTS = Path(__file__).resolve().parent
# The setup replaces this name in every module that might record an incident. The recorder that
# execution calls is replaced where it is defined, functions_chat_content_review.
LISTED = {("test_chat_content_orchestration.py", "record_chat_content_incident")}


def _facade():
    modules = [SimpleNamespace(only_route=1, shared=1), SimpleNamespace(shared=2), SimpleNamespace(shared=3)]
    return AttemptModules(modules), modules


def test_a_name_is_replaced_wherever_it_is_and_put_back():
    facade, modules = _facade()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(facade, "shared", "new")
        patch.setattr(facade, "only_route", "new")
        assert [module.shared for module in modules] == ["new"] * 3
        assert [hasattr(module, "only_route") for module in modules] == [True, False, False]
    assert modules[0].only_route == 1 and facade.shared == 1
    with pytest.MonkeyPatch.context() as patch:
        patch.delattr(facade, "shared")
        assert not any(hasattr(module, "shared") for module in modules)
    assert all(hasattr(module, "shared") for module in modules)


def test_a_missing_name_fails_unless_the_test_allows_it():
    facade, modules = _facade()
    with pytest.MonkeyPatch.context() as patch:
        with pytest.raises(AttributeError):
            patch.setattr(facade, "missing", "new")
        patch.setattr(facade, "missing", "new", raising=False)
        assert [hasattr(module, "missing") for module in modules] == [True, False, False]
        assert facade.missing == "new"
    assert not any(hasattr(module, "missing") for module in modules)


def _names(target):
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        return set().union(*(_names(item) for item in target.elts))
    return set()


def _module_names(name):
    """The names a module has at its top level, read from its source."""
    found, bodies = set(), [ast.parse((APPLICATION / f"{name}.py").read_text(encoding="utf-8")).body]
    while bodies:
        for node in bodies.pop():
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found.add(node.name)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                found.update((item.asname or item.name).split(".")[0] for item in node.names)
            elif isinstance(node, ast.Assign):
                found.update(*(_names(target) for target in node.targets))
            elif isinstance(node, ast.AnnAssign):
                found.update(_names(node.target))
            elif isinstance(node, (ast.If, ast.Try)):
                bodies.extend([node.body, node.orelse])
    return found


def _allowed_missing(tree):
    """Names set on ``modules.route`` or ``route`` with ``raising=False``."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "setattr"
            and len(node.args) >= 2 and ast.unparse(node.args[0]) in {"modules.route", "route"}
            and any(
                item.arg == "raising" and isinstance(item.value, ast.Constant) and item.value.value is False
                for item in node.keywords
            )
        ):
            yield node.args[1].value if isinstance(node.args[1], ast.Constant) else ast.unparse(node.args[1])


def test_each_patch_of_a_missing_name_is_listed():
    held = set().union(*(_module_names(name) for name in MODULE_NAMES))
    found = set()
    for path in TESTS.glob("test_*.py"):
        source = path.read_text(encoding="utf-8-sig")
        if path == Path(__file__).resolve() or "raising=False" not in source:
            continue
        found |= {(path.name, name) for name in _allowed_missing(ast.parse(source)) if name not in held}
    assert found == LISTED, "A patch of a name none of the three modules has tests nothing."


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
