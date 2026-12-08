#!/usr/bin/env python3
# test_code_scanning_quality_cleanup.py
"""
Functional test for the code scanning quality cleanup.
Version: 1.0.103
Implemented in: 1.0.103

This test ensures that the quality findings fixed in 1.0.103 stay fixed in the
application code: every empty exception handler says why it ignores the error,
there are no bare ``except:`` clauses, dictionary literals have no repeated
keys, no ``return`` sits inside a ``finally`` block, and ``app.py`` exits
through ``sys.exit``.
"""

import ast
import io
import os
import sys
import tokenize
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

APP_DIR = Path(__file__).resolve().parents[1] / "application" / "single_app"


def _app_sources():
    for path in sorted(APP_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        yield path, source, ast.parse(source, filename=str(path))


def _comment_lines(source):
    lines = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            lines.add(token.start[0])
    return lines


def _relative(path):
    return path.relative_to(APP_DIR).as_posix()


def _caught_names(handler_type):
    if isinstance(handler_type, ast.Tuple):
        return {name for element in handler_type.elts for name in _caught_names(element)}
    if isinstance(handler_type, ast.Name):
        return {handler_type.id}
    if isinstance(handler_type, ast.Attribute):
        return {handler_type.attr}
    return set()


def test_empty_exception_handlers_explain_themselves():
    """A broad ``except Exception`` whose body is only ``pass`` says why on or above the ``pass``."""
    print("Testing empty exception handlers...")
    missing = []
    for path, source, tree in _app_sources():
        comments = _comment_lines(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if len(node.body) != 1 or not isinstance(node.body[0], ast.Pass):
                continue
            if not _caught_names(node.type) & {"Exception", "BaseException"}:
                continue
            pass_line = node.body[0].lineno
            if not comments.intersection(range(node.lineno, pass_line + 1)):
                missing.append(f"{_relative(path)}:{pass_line}")
    assert not missing, f"Empty exception handlers without a comment: {missing}"
    print("Test passed!")


def test_no_bare_except_clauses():
    """Handlers name the exceptions they catch."""
    print("Testing bare except clauses...")
    bare = []
    for path, _source, tree in _app_sources():
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                bare.append(f"{_relative(path)}:{node.lineno}")
    assert not bare, f"Bare except clauses: {bare}"
    print("Test passed!")


def test_dictionary_literals_have_unique_keys():
    """A repeated constant key in a dict literal silently drops the earlier value."""
    print("Testing dictionary literal keys...")
    repeated = []
    for path, _source, tree in _app_sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            seen = set()
            for key in node.keys:
                if not isinstance(key, ast.Constant):
                    continue
                if key.value in seen:
                    repeated.append(f"{_relative(path)}:{key.lineno} {key.value!r}")
                seen.add(key.value)
    assert not repeated, f"Repeated dictionary keys: {repeated}"
    print("Test passed!")


def test_no_return_inside_finally():
    """A ``return`` in ``finally`` swallows any exception raised in the ``try``."""
    print("Testing return inside finally...")
    found = []
    for path, _source, tree in _app_sources():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            for statement in node.finalbody:
                for inner in ast.walk(statement):
                    if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                        break
                    if isinstance(inner, ast.Return):
                        found.append(f"{_relative(path)}:{inner.lineno}")
    assert not found, f"return inside finally: {found}"
    print("Test passed!")


def test_app_exits_through_sys_exit():
    """``exit()`` is the interactive helper from ``site``; the app uses ``sys.exit``."""
    print("Testing app.py exit calls...")
    tree = ast.parse((APP_DIR / "app.py").read_text(encoding="utf-8"))
    bare_exit = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"exit", "quit"}
    ]
    assert not bare_exit, f"app.py calls exit() or quit() at lines {bare_exit}"
    print("Test passed!")


if __name__ == "__main__":
    checks = [
        test_empty_exception_handlers_explain_themselves,
        test_no_bare_except_clauses,
        test_dictionary_literals_have_unique_keys,
        test_no_return_inside_finally,
        test_app_exits_through_sys_exit,
    ]
    failed = 0
    for check in checks:
        try:
            check()
        except AssertionError as error:
            failed += 1
            print(f"Test failed: {error}")
    sys.exit(1 if failed else 0)
