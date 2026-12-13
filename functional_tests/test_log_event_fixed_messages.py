#!/usr/bin/env python3
# test_log_event_fixed_messages.py
"""
Functional test for fixed telemetry messages.
Version: 1.0.196
Implemented in: 1.0.196

This test ensures that a telemetry record's message is a fixed string and every variable
value goes in ``extra``, where the logger decides what leaves (ids as hashes, names and
emails as lengths). Under ``application/single_app``:

- a non-debug ``log_event`` call passes a string literal, a constant name, or an f-string
  made only of constant names as its message;
- no module outside ``functions_appinsights.py`` logs through ``logging`` directly
  (``logger.info(...)``, ``logging.error(...)``, ``current_app.logger.warning(...)``);
- no direct logger call passes ``extra=``, whose keys the exporter would send untouched.

Calls that predate the rule are held per module in
``test_support/log_event_built_messages_held.json``. A module may not go above its held
count; lower it when a module is converted. Run this file with ``--write-held`` to print the
current counts.
"""

import ast
import functools
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
HELD_PATH = ROOT / "functional_tests" / "test_support" / "log_event_built_messages_held.json"
LOGGING_MODULE = "functions_appinsights.py"
SKIPPED_DIRECTORIES = {"__pycache__", "static", "templates", "node_modules"}
LOGGER_METHODS = {"info", "warning", "warn", "error", "exception", "critical", "log"}
# Receivers that are a logging.Logger: the logging module, a module or instance logger,
# Flask's app.logger, or logging.getLogger(...) itself.
LOGGER_RECEIVER_RE = re.compile(r"(?:^|\.)(?:logging|logger|_logger|LOGGER|log)$|\.logger$|getLogger\(.*\)$")
CONSTANT_NAME_RE = re.compile(r"_?[A-Z][A-Z0-9_]*")


def _modules():
    for directory, directories, files in os.walk(APP):
        directories[:] = [name for name in directories if name not in SKIPPED_DIRECTORIES]
        for name in sorted(files):
            if name.endswith(".py"):
                path = Path(directory) / name
                yield path.relative_to(APP).as_posix(), path


def _keyword(node, name):
    return next((keyword.value for keyword in node.keywords if keyword.arg == name), None)


def _is_fixed_message(node):
    """A literal, a name, or an f-string / concatenation built only from constant names."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.Name):
        # A module constant, or a wrapper forwarding its own message parameter.
        return True
    if isinstance(node, ast.JoinedStr):
        return all(
            isinstance(part, ast.Constant)
            or (
                isinstance(part, ast.FormattedValue)
                and isinstance(part.value, ast.Name)
                and CONSTANT_NAME_RE.fullmatch(part.value.id)
                and part.format_spec is None
            )
            for part in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return all(
            (isinstance(side, ast.Constant) and isinstance(side.value, str))
            or (isinstance(side, ast.Name) and CONSTANT_NAME_RE.fullmatch(side.id))
            or (isinstance(side, (ast.JoinedStr, ast.BinOp)) and _is_fixed_message(side))
            for side in (node.left, node.right)
        )
    return False


def _is_log_event(node):
    function = node.func
    return (isinstance(function, ast.Name) and function.id == "log_event") or (
        isinstance(function, ast.Attribute) and function.attr == "log_event"
    )


def _direct_logger_method(node):
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr not in LOGGER_METHODS:
        return None
    receiver = ast.unparse(function.value)
    return function.attr if LOGGER_RECEIVER_RE.search(receiver) else None


@functools.lru_cache(maxsize=1)
def count_sites():
    """Per module: built log_event messages, direct logger calls, direct calls with extra."""
    built, direct, direct_extra = Counter(), Counter(), []
    for module, path in _modules():
        if module == LOGGING_MODULE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _is_log_event(node):
                debug_only = _keyword(node, "debug_only")
                if isinstance(debug_only, ast.Constant) and debug_only.value is True:
                    continue
                message = node.args[0] if node.args else _keyword(node, "message")
                if message is None:
                    continue
                if not _is_fixed_message(message) or _keyword(node, "message_args") is not None:
                    built[module] += 1
                continue
            if _direct_logger_method(node):
                direct[module] += 1
                if _keyword(node, "extra") is not None:
                    direct_extra.append(f"{module}:{node.lineno}")
    return built, direct, tuple(direct_extra)


def _held():
    return json.loads(HELD_PATH.read_text(encoding="utf-8"))


def _over(counts, held):
    return {
        module: f"{count} (held {held.get(module, 0)})"
        for module, count in sorted(counts.items())
        if count > held.get(module, 0)
    }


def test_log_event_messages_are_fixed_strings():
    """A module may not add a built message: values go in extra."""
    built, _, _ = count_sites()
    over = _over(built, _held()["built_log_event_messages"])
    assert not over, (
        "log_event messages must be fixed strings; put each value in extra "
        f"(ids under a *_id key, names under a *_name key). Over the held count: {over}"
    )


def test_modules_do_not_log_through_logging_directly():
    """Records go through log_event, which applies the identifier rule."""
    _, direct, _ = count_sites()
    over = _over(direct, _held()["direct_logger_calls"])
    assert not over, f"Use log_event instead of a logging call. Over the held count: {over}"


def test_no_direct_logger_call_passes_extra():
    """The exporter sends a direct call's extra keys as written, ids and content included."""
    _, _, direct_extra = count_sites()
    assert not direct_extra, f"Direct logger calls with extra=: {direct_extra}"


def test_held_counts_name_existing_modules():
    """A held entry for a module that no longer exists is removed with it."""
    modules = {module for module, _ in _modules()}
    held = _held()
    stale = sorted(
        module
        for section in ("built_log_event_messages", "direct_logger_calls")
        for module in held[section]
        if module not in modules
    )
    assert not stale, f"Held counts for modules that do not exist: {stale}"


if __name__ == "__main__":
    if "--write-held" in sys.argv:
        built, direct, _ = count_sites()
        print(json.dumps({
            "built_log_event_messages": dict(sorted(built.items())),
            "direct_logger_calls": dict(sorted(direct.items())),
        }, indent=2))
        sys.exit(0)
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
