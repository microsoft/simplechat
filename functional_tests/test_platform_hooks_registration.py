#!/usr/bin/env python3
# test_platform_hooks_registration.py
"""
Functional test for the platform hooks registered once at startup.
Version: 1.0.310
Implemented in: 1.0.233

This test ensures that settings, Key Vault and the generated artifact source dispatch reach the
services they call only through named hooks, that both process entries register every hook, and that a hook called before
registration fails loudly: its error passes through the broad ``except Exception``
handlers around some hook calls instead of being logged and swallowed.
"""

import ast
import importlib
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

HOOK_CALLERS = (
    "functions_settings.py", "functions_keyvault.py", "functions_generated_artifact_sources.py",
    "functions_generated_file_events.py", "functions_documents.py",
)
PROCESS_ENTRIES = ("app.py", "simplechat_scheduler.py")


def _fresh_hooks():
    sys.modules.pop("platform_hooks", None)
    return importlib.import_module("platform_hooks")


def _tree(name):
    return ast.parse((APP / name).read_text(encoding="utf-8"), filename=name)


def _hook_calls(tree):
    """Yield (name, call node) for every platform_hook('name') call."""
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "platform_hook"
        ):
            assert len(node.args) == 1 and isinstance(node.args[0], ast.Constant), ast.dump(node)
            yield node.args[0].value, node


def test_unregistered_hook_passes_through_broad_exception_handlers():
    hooks = _fresh_hooks()
    assert not issubclass(hooks.PlatformHookNotRegisteredError, Exception)
    for name in hooks.PLATFORM_HOOK_NAMES:
        with pytest.raises(hooks.PlatformHookNotRegisteredError) as raised:
            try:
                hooks.platform_hook(name)()
            except Exception:  # the shape of the handlers around the profile and agent hooks
                pytest.fail(f"{name}: an unregistered hook was caught by except Exception")
        assert raised.value.hook_name == name
        assert "platform_hook_registration" in str(raised.value)


def test_registration_rules():
    hooks = _fresh_hooks()
    with pytest.raises(ValueError):
        hooks.register_platform_hooks(not_a_hook=len)
    with pytest.raises(TypeError):
        hooks.register_platform_hooks(get_current_user_id="not callable")
    with pytest.raises(ValueError):
        hooks.platform_hook("not_a_hook")
    hooks.register_platform_hooks(get_current_user_id=len)
    assert hooks.platform_hook("get_current_user_id") is len
    assert "get_current_user_id" not in hooks.unregistered_platform_hooks()
    _fresh_hooks()


def test_every_hook_is_called_and_every_call_names_a_hook():
    hooks = _fresh_hooks()
    called = set()
    for name in HOOK_CALLERS:
        for hook_name, _node in _hook_calls(_tree(name)):
            assert hook_name in hooks.PLATFORM_HOOK_NAMES, f"{name} calls unknown hook {hook_name}"
            called.add(hook_name)
    assert called == set(hooks.PLATFORM_HOOK_NAMES)


def test_no_hook_call_sits_under_a_handler_that_catches_base_exception():
    """A bare except or except BaseException would swallow an unregistered hook."""
    for name in HOOK_CALLERS:
        tree = _tree(name)
        hook_nodes = {id(node) for _hook, node in _hook_calls(tree)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Try):
                continue
            catches_all = any(
                handler.type is None
                or (isinstance(handler.type, ast.Name) and handler.type.id == "BaseException")
                or (
                    isinstance(handler.type, ast.Tuple)
                    and any(isinstance(e, ast.Name) and e.id == "BaseException" for e in handler.type.elts)
                )
                for handler in node.handlers
            )
            if not catches_all:
                continue
            inside = {id(n) for stmt in node.body for n in ast.walk(stmt)}
            assert not (inside & hook_nodes), f"{name}:{node.lineno} catches BaseException around a hook call"


def test_registration_module_registers_every_hook_from_its_owner():
    """Each hook is a module-level function that imports its owner when called."""
    hooks = _fresh_hooks()
    tree = _tree("platform_hook_registration.py")
    module_imports = {node.module for node in tree.body if isinstance(node, ast.ImportFrom)}
    module_imports.update(
        alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names
    )
    assert module_imports == {"platform_hooks"}, f"registration imports {module_imports} at module level"
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "register_platform_hooks"
    ]
    assert len(calls) == 1
    registered = {kw.arg: kw.value.id for kw in calls[0].keywords}
    assert set(registered) == set(hooks.PLATFORM_HOOK_NAMES)
    owners = {
        "authorize_analysis_artifact": "functions_saved_analysis",
        "authorize_orchestration_output_artifact": "functions_orchestration_artifacts",
        "authorize_workflow_saved_output_artifact": "functions_workflow_artifacts",
        "embedding_settings_write_guard": "functions_embedding_compatibility",
        "generated_file_ready": "functions_workspace_saves",
        "get_all_global_agents": "functions_global_agents",
        "get_current_user_id": "functions_authentication",
        "get_user_profile_image": "functions_authentication",
        "initialize_screening_policy": "content_screening.service",
        "load_orchestration_artifact_binding": "functions_orchestration_artifacts",
        "load_workflow_artifact_binding": "functions_workflow_artifacts",
        "mark_key_vault_secret_reminder_disabled": "functions_keyvault_reminders",
        "prepare_uploaded_raster": "functions_raster_layers",
        "resolve_application_identity_for_use": "functions_model_endpoint_app_identity",
        "resolve_key_vault_secret_reminder_config": "functions_keyvault_reminders",
        "upsert_key_vault_secret_reminder": "functions_keyvault_reminders",
        "validate_screening_configuration": "content_screening.service",
        "validate_workflow_artifact_binding": "functions_workflow_artifacts",
    }
    for hook_name, value in registered.items():
        assert value == hook_name, f"{hook_name} registered as {value}"
        function = functions[hook_name]
        first = function.body[0]
        assert isinstance(first, ast.ImportFrom), f"{hook_name} must import its owner first"
        assert first.module == owners[hook_name], f"{hook_name} imports from {first.module}"
        assert [alias.name for alias in first.names] == [hook_name]


def test_registering_imports_no_owner_module():
    """Importing the registration adds nothing to the import order until a hook is called."""
    owner_modules = {
        "functions_embedding_compatibility", "functions_global_agents",
        "content_screening.service", "functions_keyvault_reminders",
        "functions_model_endpoint_app_identity", "functions_workspace_saves",
    }
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules); "
        "import platform_hook_registration, platform_hooks; "
        "assert not platform_hooks.unregistered_platform_hooks(); "
        "print(sorted(set(sys.modules) - before))"
    )
    result = subprocess.run([sys.executable, "-c", script, str(APP)], capture_output=True, text=True, check=True)
    loaded = set(ast.literal_eval(result.stdout.strip().splitlines()[-1]))
    assert loaded == {"platform_hooks", "platform_hook_registration"}, loaded
    assert not (loaded & owner_modules)


@pytest.mark.parametrize("entry", PROCESS_ENTRIES)
def test_each_process_entry_registers_and_checks_the_hooks_at_module_level(entry):
    """Importing the module registers the hooks; the call stops startup if one is missing."""
    body = _tree(entry).body
    check = "require_registered_platform_hooks"
    imported = [
        index for index, node in enumerate(body)
        if isinstance(node, ast.ImportFrom) and node.module == "platform_hook_registration"
        and any(alias.name == check for alias in node.names)
    ]
    called = [
        index for index, node in enumerate(body)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and getattr(node.value.func, "id", None) == check
    ]
    assert len(imported) == 1 and len(called) == 1, f"{entry} must import and call {check} at module level"
    assert imported[0] < called[0]


def test_the_startup_check_raises_when_a_hook_is_missing(monkeypatch):
    registration = importlib.import_module("platform_hook_registration")
    registration.require_registered_platform_hooks()
    monkeypatch.setattr(registration, "unregistered_platform_hooks", lambda: ("get_current_user_id",))
    with pytest.raises(RuntimeError, match="get_current_user_id"):
        registration.require_registered_platform_hooks()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
