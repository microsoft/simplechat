#!/usr/bin/env python3
# test_global_agents_default_selection_startup.py
"""
Functional test for the default global agent check at startup.
Version: 1.0.286
Implemented in: 1.0.286

ensure_default_global_agent_exists() used to finish by choosing a default global agent
and passing settings to save_settings(), a function that exists nowhere in the app. It
reached that call only for a stored selection that was not a dict or whose name was "",
which no code writes; get_settings() fills a missing or empty selection with
"researcher" on every read. The block never saved anything, so it was removed.

This test loads the real module with its Cosmos, Key Vault and settings boundaries
replaced by in-memory stand-ins and checks that the function creates the researcher
agent when there are none, never reads or writes settings, and leaves every stored
selection as it is. It also pins the settings default the docstring relies on.
"""

import ast
import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.versioning import assert_app_version_at_least


REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "application" / "single_app"


def _module(name, **attributes):
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


class _SettingsReadForbidden(AssertionError):
    """Raised when the startup check reads app settings."""


@pytest.fixture
def startup(monkeypatch):
    """Load the real functions_global_agents with in-memory service boundaries."""
    calls = SimpleNamespace(saved_agents=[], settings_reads=[], settings_writes=[], errors=[])
    stored = {"settings": {}}

    def log_event(message, extra=None, level=logging.INFO, **kwargs):
        if level >= logging.ERROR:
            calls.errors.append(message)

    def get_settings(*args, **kwargs):
        calls.settings_reads.append(args)
        return stored["settings"]

    def update_settings(new_settings, **kwargs):
        calls.settings_writes.append(new_settings)
        return True

    class SecretReturnType:
        TRIGGER = "trigger"

    stubs = {
        "functions_appinsights": _module("functions_appinsights", log_event=log_event),
        "functions_authentication": _module("functions_authentication", get_current_user_id=lambda: "admin"),
        "config": _module("config", cosmos_global_agents_container=object()),
        "functions_keyvault": _module(
            "functions_keyvault",
            keyvault_agent_save_helper=lambda agent, *a, **k: agent,
            keyvault_agent_get_helper=lambda agent, *a, **k: agent,
            keyvault_agent_delete_helper=lambda *a, **k: None,
            keyvault_agent_cleanup_helper=lambda *a, **k: None,
            SecretReturnType=SecretReturnType,
        ),
        "agent_credential_contracts": _module(
            "agent_credential_contracts",
            AgentCredentialReentryRequired=type("AgentCredentialReentryRequired", (Exception,), {}),
        ),
        "functions_settings": _module(
            "functions_settings",
            __all__=["get_settings", "update_settings"],
            get_settings=get_settings,
            update_settings=update_settings,
        ),
        "functions_agent_payload": _module(
            "functions_agent_payload",
            sanitize_agent_payload=lambda agent: agent,
            AgentPayloadError=type("AgentPayloadError", (Exception,), {}),
        ),
        "functions_agent_delegation": _module(
            "functions_agent_delegation", validate_agent_delegation_bindings=lambda *a, **k: None,
        ),
        "functions_chat_bootstrap_cache": _module(
            "functions_chat_bootstrap_cache", bump_chat_bootstrap_global_cache_version=lambda **k: None,
        ),
    }
    for name, module in stubs.items():
        monkeypatch.setitem(sys.modules, name, module)

    name = "functions_global_agents"
    monkeypatch.delitem(sys.modules, name, raising=False)
    spec = importlib.util.spec_from_file_location(name, APP_ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)

    agents = []
    monkeypatch.setattr(module, "get_global_agents", lambda include_disabled=False, **k: list(agents))
    monkeypatch.setattr(module, "save_global_agent", lambda agent, **k: calls.saved_agents.append(agent) or agent)
    return SimpleNamespace(module=module, agents=agents, stored=stored, calls=calls)


def _run(startup, agents, stored_settings):
    startup.agents[:] = agents
    startup.stored["settings"] = stored_settings
    startup.module.ensure_default_global_agent_exists()
    assert startup.calls.errors == [], f"The startup check logged an error: {startup.calls.errors}"
    assert startup.calls.settings_reads == [], "The startup check must not read app settings"
    assert startup.calls.settings_writes == [], "The startup check must not write app settings"


def test_version_at_least_implementation():
    assert_app_version_at_least("1.0.286")


def test_agents_present_with_none_selected(startup):
    agents = [
        {"name": "disabled_first", "is_enabled": False},
        {"name": "enabled_second", "is_enabled": True},
        {"name": "enabled_third", "is_enabled": True},
    ]
    stored = {"global_selected_agent": {"name": "", "is_global": True}}
    _run(startup, agents, stored)
    assert startup.calls.saved_agents == []
    assert stored["global_selected_agent"] == {"name": "", "is_global": True}


def test_no_agents_creates_researcher(startup):
    stored = {"global_selected_agent": "legacy_string"}
    _run(startup, [], stored)
    assert [agent["name"] for agent in startup.calls.saved_agents] == ["researcher"]
    created = startup.calls.saved_agents[0]
    assert created["is_global"] is True
    assert created["is_enabled"] is True
    assert stored["global_selected_agent"] == "legacy_string"


def test_existing_selection_untouched(startup):
    selection = {"name": "enabled_second", "is_global": True, "is_group": False}
    stored = {"global_selected_agent": dict(selection)}
    _run(startup, [{"name": "enabled_second", "is_enabled": True}], stored)
    assert startup.calls.saved_agents == []
    assert stored["global_selected_agent"] == selection


def test_a_failure_creating_the_agent_is_logged(startup, monkeypatch):
    def refuse(agent, **kwargs):
        raise RuntimeError("write refused")

    monkeypatch.setattr(startup.module, "save_global_agent", refuse)
    startup.agents[:] = []
    startup.module.ensure_default_global_agent_exists()
    assert len(startup.calls.errors) == 1
    assert "write refused" in startup.calls.errors[0]
    assert startup.calls.settings_writes == []


def test_settings_default_selects_the_agent_startup_creates():
    """get_settings() fills a missing selection with the agent the startup check creates."""
    tree = ast.parse((APP_ROOT / "functions_settings.py").read_text(encoding="utf-8"))
    get_settings = next(
        node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "get_settings"
    )
    defaults = next(
        node.value for node in ast.walk(get_settings)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "default_settings" for target in node.targets)
    )
    default_selection = ast.literal_eval(defaults.values[[
        key.value if isinstance(key, ast.Constant) else None for key in defaults.keys
    ].index("global_selected_agent")])
    assert default_selection == {"name": "researcher", "is_global": True}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
