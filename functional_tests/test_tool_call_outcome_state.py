#!/usr/bin/env python3
# test_tool_call_outcome_state.py
"""
Functional test for the "Searched: nothing returned" state of a tool call.
Version: 1.0.397
Implemented in: 1.0.330

This test ensures that what a tool call came to is typed once, where the invocation logger
records the call, and is carried unchanged to every place that lists calls: the call records of
chat, agent steps, workflows and tabular analysis, their saved compact form, the live thought,
the workflow activity record and an exported conversation. A record saved without the field is
shown from its ``success``, as before: nothing is read from its result.

The calls go through the real OpenAPI plugin and invocation logger; only the HTTP reply is stubbed.
"""

import ast
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT, stubbed_config  # noqa: E402
from test_not_found_result_all_routes import Reply, agent_calls, app, records  # noqa: E402,F401

OUTCOMES = {200: "returned", 404: "not_found", 500: "failed"}
# The modules that make a record of a logged call, and how many such records each one makes.
RECORD_BUILDERS = {
    "route_backend_chats.py": 3, "functions_orchestration_adapters.py": 1,
    "functions_workflow_runner.py": 1, "functions_tabular_generated_outputs.py": 1,
}


def _source(name):
    with open(os.path.join(APP_ROOT, name), encoding="utf-8") as handle:
        return handle.read()


def _calls(app, monkeypatch):
    invocations = []
    for status in OUTCOMES:
        invocations.extend(agent_calls(app, monkeypatch, [Reply(status)]).invocations())
    return invocations


def test_the_logger_types_each_call_once_and_its_record_carries_it(app, monkeypatch):
    for status, outcome in OUTCOMES.items():
        budget = agent_calls(app, monkeypatch, [Reply(status)])
        assert [inv.outcome for inv in budget.invocations()] == [outcome]
        cited = records(app, budget)
        assert [(c["outcome"], c["success"]) for c in cited] == [(outcome, outcome != "failed")]


def test_every_record_of_a_logged_call_copies_the_outcome():
    """Each record that copies a call's ``success`` copies its ``outcome`` and never works it out."""
    for name, expected in RECORD_BUILDERS.items():
        found = 0
        for node in ast.walk(ast.parse(_source(name))):
            if not isinstance(node, ast.Dict):
                continue
            values = {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
            if not {"tool_name", "function_result", "success"} <= set(values):
                continue
            success = ast.unparse(values["success"])
            if not success.endswith(".success") and "'success', None" not in success:
                continue
            found += 1
            assert "outcome" in values, f"{name}:{node.lineno} records a call without its outcome"
            copied = ast.unparse(values["outcome"])
            assert copied.startswith("getattr(") and "'outcome', None" in copied, f"{name}:{node.lineno}: {copied}"
        assert found == expected, f"{name} makes {found} call records; name any new one here"


def test_the_live_thought_keeps_its_lifecycle_and_says_nothing_was_found(app, monkeypatch):
    from semantic_kernel_plugins.plugin_invocation_thoughts import format_plugin_invocation_thought

    seen = []
    for invocation in _calls(app, monkeypatch):
        thought = format_plugin_invocation_thought(invocation)
        activity = thought["activity"]
        seen.append((activity["status"], activity["outcome"], thought["content"].endswith(" found nothing")))
        assert thought["content"].endswith(" failed") == (activity["status"] == "failed")
    assert seen == [
        ("completed", "returned", False), ("completed", "not_found", True), ("failed", "failed", False),
    ]
    # A record made without the field reads as it did.
    old = SimpleNamespace(plugin_name="P", function_name="f", parameters={}, result={}, success=True)
    thought = format_plugin_invocation_thought(old)
    assert thought["content"].endswith("P.f") and thought["activity"]["status"] == "completed"


def test_the_workflow_activity_record_carries_it():
    with stubbed_config():
        from functions_workflow_activity import build_workflow_activity_snapshot

        def thought(key, index, status, **activity):
            return {
                "id": f"t-{key}-{index}", "step_index": index, "step_type": "agent_tool_call", "content": key,
                "timestamp": f"2026-01-01T00:00:0{index}+00:00",
                "activity": {"activity_key": key, "kind": "tool_invocation", "title": key, "status": status, **activity},
            }

        snapshot = build_workflow_activity_snapshot(
            run_record={"id": "run", "status": "completed"},
            thoughts=[
                thought("search", 1, "running", outcome=None),
                thought("search", 2, "completed", outcome="not_found"),
                thought("old", 3, "completed"),
                thought("odd", 4, "completed", outcome="something else"),
            ],
        )
    found = {item["id"]: item for item in snapshot["activities"]}
    assert (found["search"]["status"], found["search"]["outcome"]) == ("completed", "not_found")
    assert found["search"]["completed_at"], "a call that found nothing is a finished call"
    assert [event["outcome"] for event in found["search"]["events"]] == [None, "not_found"]
    assert found["old"]["outcome"] is None and found["odd"]["outcome"] is None


def test_the_saved_compact_record_keeps_it():
    with stubbed_config(SECRET_KEY="test"):
        from functions_message_artifacts import build_compact_agent_citation

        compact = build_compact_agent_citation({"tool_name": "T", "success": True, "outcome": "not_found"})
        assert compact["outcome"] == "not_found"
        assert "outcome" not in build_compact_agent_citation({"tool_name": "T", "success": True})


def _export_functions(*names):
    """The export's own functions, without importing the application its route module needs."""
    import functions_call_outcomes as outcomes
    import json
    from html import escape
    from typing import Any, Dict, List, Optional, Tuple

    scope = {
        "json": json, "_escape_html": escape, "Any": Any, "Dict": Dict, "List": List, "Optional": Optional,
        "Tuple": Tuple, "CALL_OUTCOME_LABELS": outcomes.CALL_OUTCOME_LABELS,
        "recorded_outcome": outcomes.recorded_outcome,
    }
    tree = ast.parse(_source("route_backend_conversation_export.py"))
    wanted = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in wanted} == set(names)
    exec(compile(ast.Module(body=wanted, type_ignores=[]), "export", "exec"), scope)
    return SimpleNamespace(**{name: scope[name] for name in names})


@pytest.mark.parametrize("record, printed, absent", [
    ({"success": True, "outcome": "returned"}, "Tool call succeeded", "Success"),
    ({"success": True, "outcome": "not_found"}, "Searched: nothing returned", "Success"),
    ({"success": False, "outcome": "failed"}, "Tool call failed", "Success"),
    ({"success": True}, "Success", "Outcome"),
    # The typed result of a call saved before the field is not read.
    ({"success": True, "function_result": {"outcome": "not_found", "reads_only": True}}, "Success", "Outcome:"),
])
def test_an_export_prints_it_and_an_old_record_prints_its_success(record, printed, absent):
    export = _export_functions(
        "_normalize_citations", "_tool_call_outcome_detail", "_append_citations_markdown", "_append_html_citations",
        "_append_markdown_mapping", "_append_code_block", "_format_markdown_key", "_stringify_markdown_value",
        "_remove_empty_values",
    )
    citation = {"tool_name": "Reports.search", "function_name": "search", **record}
    normalized = export._normalize_citations({"agent": [citation]})
    assert normalized[0]["outcome"] == record.get("outcome"), "JSON carries the typed value"
    lines = []
    export._append_citations_markdown(lines, {"citations": normalized})
    markdown = "\n".join(lines)
    parts = []
    export._append_html_citations(parts, {"citations": normalized})
    pdf = "".join(parts)
    for text in (markdown, pdf):
        assert printed in text and absent not in text, text


def test_no_record_or_surface_applies_the_rule_itself():
    """The logger applies it, and the two orchestration steps for the note the answer is given."""
    callers = set()
    for folder, _, files in os.walk(APP_ROOT):
        if any(part in folder for part in ("node_modules", "static", "__pycache__")):
            continue
        for name in files:
            if name.endswith(".py") and name != "functions_call_outcomes.py":
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8", errors="ignore") as handle:
                    if "call_outcome(" in handle.read().replace("_function_result_outcome(", ""):
                        callers.add(name)
    assert callers == {
        "plugin_invocation_logger.py", "functions_orchestration_adapters.py", "functions_orchestration_actions.py",
    }


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
