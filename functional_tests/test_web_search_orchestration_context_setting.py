#!/usr/bin/env python3
# test_web_search_orchestration_context_setting.py
"""
Functional test for the orchestration web search conversation context setting.
Version: 1.0.93
Implemented in: 1.0.93

This test ensures that an orchestrated web search sends only the user's current
message unless an administrator turns on enable_chat_orchestration_web_search_context,
that the setting defaults to off in the application and in both admin interfaces, and
that the web search notice users see follows the setting while it keeps its built-in
wording. The adapter behavior itself is exercised in test_orchestration_deep_research.py.
"""

import ast
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "application" / "single_app"
sys.path.insert(0, str(REPO_ROOT / "functional_tests"))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

SETTING_KEY = "enable_chat_orchestration_web_search_context"
IMPLEMENTED_IN_VERSION = "1.0.93"


def _read(path):
    return path.read_text(encoding="utf-8")


def _load_from(path, names):
    """Execute only the named top-level assignments and functions of an app module."""
    tree = ast.parse(_read(path))
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            body.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in names for target in node.targets
        ):
            body.append(node)
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def _notice_helpers():
    return _load_from(APP_DIR / "functions_settings.py", {
        "WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT",
        "WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT",
        "resolve_web_search_user_notice_text",
    })


def test_notice_follows_the_setting_while_it_keeps_the_built_in_wording():
    """Default wording switches with the setting; an administrator's own text does not."""
    helpers = _notice_helpers()
    resolve = helpers["resolve_web_search_user_notice_text"]
    default_text = helpers["WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT"]
    context_text = helpers["WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT"]
    allowed = {"enable_chat_orchestration": True, SETTING_KEY: True}

    assert resolve({}) == default_text
    assert resolve({"web_search_user_notice_text": default_text}) == default_text
    assert resolve({**allowed, "web_search_user_notice_text": default_text}) == context_text
    assert resolve({**allowed, "web_search_user_notice_text": "  "}) == context_text
    assert resolve({"web_search_user_notice_text": context_text}) == default_text
    # Orchestration off means no orchestrated search runs, so the setting does not apply.
    assert resolve({SETTING_KEY: True}) == default_text
    assert resolve({**allowed, "web_search_user_notice_text": "Our own wording."}) == (
        "Our own wording."
    )
    assert "history is not sent" in default_text
    assert "earlier in this" in context_text


def test_setting_defaults_to_current_message_only_everywhere():
    """The application default, the V2 admin schema and the classic form agree."""
    settings_source = _read(APP_DIR / "functions_settings.py")
    assert f"'{SETTING_KEY}': False," in settings_source

    # admin_settings_fields stays importable without config by design.
    sys.path.insert(0, str(APP_DIR))
    from admin_settings_fields import get_field_definition

    field = get_field_definition(SETTING_KEY)
    assert field["type"] == "switch"
    assert field["default"] is False
    assert field["notice"]
    assert {"key": "enable_web_search", "equals": True} in field["depends_on"]

    classic_route = _read(APP_DIR / "route_frontend_admin_settings.py")
    assert f"form_data.get('{SETTING_KEY}') == 'on'" in classic_route
    classic_pane = _read(APP_DIR / "templates" / "admin" / "_panes" / "chat-orchestration.html")
    assert f'name="{SETTING_KEY}"' in classic_pane


def test_adapters_read_the_setting_before_sending_a_query():
    """Both orchestration search steps choose their outbound text from the setting."""
    adapters = _read(APP_DIR / "functions_orchestration_adapters.py")
    web_step = adapters[adapters.index("def run_web_search("):]
    web_step = web_step[:web_step.index("perform_web_search(")]
    assert "_web_search_context_allowed(settings)" in web_step
    assert "_current_message_search_text(context)" in web_step

    research_step = adapters[adapters.index("def run_deep_research("):]
    research_step = research_step[:research_step.index("perform_research_web_searches(\n")]
    assert "_web_search_context_allowed(settings)" in research_step


def test_workflow_tasks_search_with_their_own_instructions():
    """A workflow task's request carries the earlier task's output; its search must not."""
    workflow_execution = _read(APP_DIR / "functions_workflow_chat_execution.py")
    assert '"web_search_request": str(workflow.get("task_search_query") or "").strip() or request' in (
        workflow_execution
    )
    runner = _read(APP_DIR / "functions_workflow_runner.py")
    builder = runner[runner.index("def _build_workflow_task_execution_workflow("):]
    builder = builder[:builder.index("\ndef ", 1)]
    # Captured before the earlier output and other context blocks are appended.
    assert builder.index("task_search_query = task_instructions") < builder.index(
        "[Previous workflow task output]"
    )
    runs = _read(APP_DIR / "functions_orchestration_runs.py")
    assert "'web_search_request'," in runs
    execution = _read(APP_DIR / "functions_orchestration_execution.py")
    assert execution.count('web_search_request=self.record.get("web_search_request")') == 2


def test_v2_bootstrap_uses_the_notice_resolver():
    """The SPA's notice comes from the resolver, not straight from the stored text."""
    route = _read(APP_DIR / "route_backend_v2.py")
    notices = route[route.index("def _build_notices("):]
    notices = notices[:notices.index("\ndef ", 1)]
    assert "resolve_web_search_user_notice_text(public_settings)" in notices


if __name__ == "__main__":
    assert_app_version_at_least(IMPLEMENTED_IN_VERSION)
    tests = [
        test_notice_follows_the_setting_while_it_keeps_the_built_in_wording,
        test_setting_defaults_to_current_message_only_everywhere,
        test_adapters_read_the_setting_before_sending_a_query,
        test_workflow_tasks_search_with_their_own_instructions,
        test_v2_bootstrap_uses_the_notice_resolver,
    ]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(json.dumps({"passed": len(tests) - failed, "failed": failed}))
    sys.exit(1 if failed else 0)
