#!/usr/bin/env python3
# test_planetary_computer_admin_switch.py
"""
Functional test for the Planetary Computer action type's admin switch and scope rule.
Version: 1.0.364
Implemented in: 1.0.364

This test ensures that the type is off by default and, while off, is left out of the catalogs a
person or the planner chooses from, cannot be created, tested or loaded, and refuses its own calls,
with every other action type unaffected. It also ensures that only a global action may read a
GeoCatalog, which is read with SimpleChat's own identity.
"""

import ast
import logging
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.cosmos._cosmos_responses import CosmosDict

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

import functions_action_catalog as action_catalog  # noqa: E402
import geospatial_settings  # noqa: E402
import planetary_computer_settings as rules  # noqa: E402
from test_action_connection_test_named_settings import environment, routes  # noqa: E402,F401
from test_support.app_source import run_definitions  # noqa: E402

ON, OFF = {"enable_planetary_computer_action": True}, {"enable_planetary_computer_action": False}
PUBLIC = {"id": "pc", "name": "imagery", "type": "planetary_computer", "additionalFields": {}}
OWNED = {**PUBLIC, "endpoint": "https://a.b.geocatalog.spatio.azure.com", "additionalFields": {"catalog_source": "geocatalog"}}
CHART = {"id": "chart", "name": "charts", "type": "chart"}


def test_the_type_is_off_until_an_admin_turns_it_on():
    source = (APP / "functions_settings.py").read_text("utf-8")
    assert "'enable_planetary_computer_action': False," in source
    assert not rules.is_planetary_computer_enabled({}) and not rules.is_planetary_computer_enabled(None)
    assert not rules.is_planetary_computer_enabled({"enable_planetary_computer_action": "false"})


def _save_error(settings):
    namespace = {
        **{name: getattr(rules, name) for name in (
            "PLANETARY_COMPUTER_PLUGIN_TYPE", "SWITCHED_OFF_MESSAGE", "is_planetary_computer_enabled",
            "planetary_computer_scope_error",
        )},
        "GEOSPATIAL_PLUGIN_TYPE": geospatial_settings.GEOSPATIAL_PLUGIN_TYPE,
        "get_settings": lambda: settings,
    }
    return run_definitions(
        "route_backend_plugins.py", {"_action_type_save_error"}, namespace,
    )["_action_type_save_error"]


def test_the_type_cannot_be_created_while_off():
    save_error = _save_error(OFF)
    assert save_error(PUBLIC, "global") == rules.SWITCHED_OFF_MESSAGE
    assert save_error(PUBLIC, "personal", {"type": "chart"}) == rules.SWITCHED_OFF_MESSAGE
    assert save_error(CHART, "personal") is None
    # A personal save sends every action back; one kept from before must not block the others.
    assert save_error(PUBLIC, "personal", PUBLIC) is None
    assert _save_error(ON)(PUBLIC, "personal") is None


@pytest.mark.parametrize("scope", ["personal", "group"])
def test_only_a_global_action_reads_a_geocatalog(scope):
    save_error = _save_error(ON)
    assert save_error(OWNED, scope) == save_error(OWNED, scope, PUBLIC) == rules.GEOCATALOG_SCOPE_MESSAGE
    assert save_error(OWNED, "global") is None


def test_every_save_path_asks():
    tree = ast.parse((APP / "route_backend_plugins.py").read_text("utf-8"))
    asking = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        and any(isinstance(call, ast.Call) and getattr(call.func, "id", "") == "_action_type_save_error"
                for call in ast.walk(node))
    }
    assert {
        "_prepare_personal_action_payload", "_prepare_group_action_payload", "_prepare_global_action_payload",
        "add_plugin", "edit_plugin",
    } <= asking


def test_the_editor_says_why_a_save_was_refused(environment):  # noqa: F811
    def create(manifest):
        updates = {**{key: value for key, value in manifest.items() if key != "id"}, "displayName": "Imagery", "description": "", "metadata": {}}
        response = environment.client.post("/api/user/plugins?view=editor", json={
            "updates": updates, "clear_secret_paths": [], "removed_paths": [],
        })
        return response.status_code, response.get_json().get("error")

    assert create(PUBLIC) == (400, rules.SWITCHED_OFF_MESSAGE)
    environment.services.settings.update(ON)
    assert create(OWNED) == (400, rules.GEOCATALOG_SCOPE_MESSAGE)
    assert not environment.services.writes
    assert create(PUBLIC) == (201, None)


def test_the_connection_test_is_refused(routes):  # noqa: F811
    namespace = routes.env.namespace
    namespace.update({
        "SWITCHED_OFF_MESSAGE": rules.SWITCHED_OFF_MESSAGE,
        "is_planetary_computer_enabled": rules.is_planetary_computer_enabled,
        "planetary_computer_scope_error": rules.planetary_computer_scope_error,
    })
    settings = routes.env.services.settings
    path = "/api/plugins/test-planetary-computer-connection"
    response = routes.env.client.post(path, json={"additionalFields": {"catalog_source": "public_catalog"}})
    assert response.status_code == 400 and response.get_json()["error"] == rules.SWITCHED_OFF_MESSAGE
    settings.update(ON)
    response = routes.env.client.post(path, json=OWNED)
    assert response.status_code == 400 and response.get_json()["error"] == rules.GEOCATALOG_SCOPE_MESSAGE
    routes.tester.assert_not_called()
    response = routes.env.client.post(path, json={"additionalFields": {"catalog_source": "public_catalog"}})
    assert response.status_code == 200, response.get_json()


def _loader():
    namespace = {
        "deepcopy": deepcopy, "copy_action_manifest": deepcopy, "logging": logging, "log_event": Mock(),
        "planetary_computer_run_refusal": rules.planetary_computer_run_refusal,
        "geospatial_run_refusal": geospatial_settings.geospatial_run_refusal,
        "is_retired_mcp_stdio": lambda _manifest: False, "is_mcp_action": lambda _manifest: False,
        "resolve_action_type": lambda manifest: manifest["type"],
        "_apply_agent_plugin_runtime_overlays": lambda manifests, **_kwargs: manifests,
        "hydrate_workspace_identity_in_plugin": lambda manifest: manifest,
        "ActionCredentialsRequired": type("ActionCredentialsRequired", (Exception,), {}),
        "M365PolicyError": type("M365PolicyError", (Exception,), {}),
    }
    return SimpleNamespace(**run_definitions(
        "semantic_kernel_loader.py", {"prepare_action_plugin_manifest", "_prepare_plugin_manifests_for_runtime"}, namespace,
    ))


def test_a_saved_action_does_not_load_while_off():
    loader = _loader()
    with pytest.raises(PermissionError, match="turned off"):
        loader.prepare_action_plugin_manifest(PUBLIC, OFF)
    assert loader.prepare_action_plugin_manifest(PUBLIC, ON) == PUBLIC
    prepared = loader._prepare_plugin_manifests_for_runtime([PUBLIC, CHART], OFF)
    assert [bool(manifest.get("_simplechat_load_failure")) for manifest in prepared] == [True, False]
    prepared = loader._prepare_plugin_manifests_for_runtime([PUBLIC, CHART], ON)
    assert not any(manifest.get("_simplechat_load_failure") for manifest in prepared)


def test_the_planner_is_not_offered_the_action_while_off(monkeypatch):
    settings = {"enable_semantic_kernel": True, "allow_user_plugins": True, "per_user_semantic_kernel": True}
    stored = [{**action, "user_id": "user-1"} for action in (PUBLIC, CHART)]
    container = SimpleNamespace(
        query_items=lambda **_kwargs: deepcopy(stored),
        # A point read answers with the SDK's own response type.
        read_item=lambda item, partition_key: CosmosDict(
            deepcopy(next(action for action in stored if action["id"] == item)), response_headers={},
        ),
    )
    governance = SimpleNamespace(filter_actions_by_action_type_access=lambda _user, actions, *_args: actions)
    monkeypatch.setattr(action_catalog, "_container", lambda _scope: container)
    monkeypatch.setattr(action_catalog, "import_module", lambda name: {"functions_governance": governance}[name])

    def offered(switch):
        return {
            entry["id"]: entry["action_ref"]
            for entry in action_catalog.build_accessible_action_catalog("user-1", settings={**settings, **switch})
        }

    listed = offered(ON)
    assert set(listed) == {"pc", "chart"} and set(offered(OFF)) == {"chart"}
    with pytest.raises(PermissionError):
        action_catalog.resolve_action_manifest("user-1", listed["pc"], settings={**settings, **OFF})


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
