# test_action_connection_test_named_settings.py
#!/usr/bin/env python3
"""
Functional test for naming the wrong setting when an action connection test is refused.
Version: 1.0.247
Implemented in: 1.0.247

This test ensures that a connection test whose configuration is refused before connecting names
the settings to correct in the response and in the log, and never repeats a setting's value.

Runs the real routes and the real manifest validator with scoped in-memory stores.
"""

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Blueprint

from functions_appinsights import _build_logger_extra
from test_support.agent_delegation import execute_functions
from test_workspace_authoring_backend import environment  # noqa: F401


SECRET = "synthetic-value-that-must-not-appear"
ROUTES = {
    "azure_maps_openlayers": "test_azure_maps", "blob_storage": "test_blob_storage", "databricks": "test_databricks",
    "log_analytics": "test_log_analytics", "microsoft_decision": "test_microsoft_decision",
    "snowflake": "test_snowflake", "tableau": "test_tableau", "planetary_computer": "test_planetary_computer",
}


@pytest.fixture
def routes(environment):  # noqa: F811
    tester, log = Mock(return_value={"success": True, "status": 200}), Mock()
    namespace = environment.namespace
    namespace.update({
        "bpap": Blueprint("named_settings", __name__), "log_event": log,
        "AZURE_MAPS_PLUGIN_TYPE": "azure_maps_openlayers", "BLOB_STORAGE_PLUGIN_TYPE": "blob_storage",
        "DATABRICKS_PLUGIN_TYPE": "databricks", "MICROSOFT_DECISION_PLUGIN_TYPE": "microsoft_decision",
        "SNOWFLAKE_PLUGIN_TYPE": "snowflake", "TABLEAU_PLUGIN_TYPE": "tableau",
        "PLANETARY_COMPUTER_PLUGIN_TYPE": "planetary_computer",
        "PLANETARY_COMPUTER_DISPLAY_NAME": "Planetary Computer",
        **{f"{name}_connection": tester for name in ROUTES.values()},
    })
    execute_functions(
        "route_backend_plugins.py",
        {"_run_action_connection_test", "_require_planetary_computer_test", *(f"{name}_action_connection" for name in ROUTES.values())},
        namespace,
    )
    environment.app.register_blueprint(namespace["bpap"])
    return SimpleNamespace(env=environment, tester=tester, log=log)


def _snowflake(endpoint="snowflake://query", auth=None, **fields):
    return {
        "endpoint": endpoint,
        "auth": auth or {"type": "username_password", "identity": "reader", "key": SECRET},
        "additionalFields": {"account": "synthetic", "warehouse": "WH", "auth_method": "password", **fields},
    }


def _refused(routes, plugin_type, payload):
    path = f"/api/plugins/{ROUTES[plugin_type].replace('_', '-')}-connection"
    response = routes.env.client.post(path, json=payload)
    body = response.get_json()
    assert response.status_code == 400, body
    assert body["success"] is False and body["error_type"] == "invalid_configuration"
    routes.tester.assert_not_called()
    records = [call for call in routes.log.call_args_list if "[ACTION_TEST]" in call.args[0]]
    assert len(records) == 1
    assert SECRET not in json.dumps(body) and SECRET not in repr(records)
    # What the record still holds once ``log_event`` has kept only its allowed text.
    return body, _build_logger_extra(records[0].args[0], records[0].kwargs["extra"])


@pytest.mark.parametrize("payload,settings", [
    (_snowflake(endpoint=f"https://{SECRET}.example.test"), ["endpoint"]),
    (_snowflake(warehouse=""), ["additionalFields.warehouse"]),
    (_snowflake(endpoint=f"https://{SECRET}.example.test", account="", warehouse=""),
     ["endpoint", "additionalFields.account", "additionalFields.warehouse"]),
    (_snowflake(auth={"type": "username_password", "identity": "reader", "key": ""}), ["auth.key"]),
    (_snowflake(auth={"type": "username_password", "identity": "", "key": SECRET}), ["additionalFields.user"]),
    # The value of the authentication type is the author's text, and is not repeated either.
    (_snowflake(auth={"type": SECRET, "identity": "reader", "key": SECRET}), ["auth.type"]),
    # A saved credential that cannot be read again is named as the one to enter.
    (_snowflake(auth={"type": "username_password", "identity": "reader", "key": "***REDACTED***"}), ["auth.key"]),
])
def test_snowflake_names_the_settings(routes, payload, settings):
    body, logged = _refused(routes, "snowflake", payload)
    assert body["details"] == {"stage": "request_preparation", "settings": settings}
    assert logged["sc_reason"] == ", ".join(settings)
    for setting in settings:
        assert setting.removeprefix("additionalFields.") in body["error"]
    assert "Snowflake" in body["error"]


@pytest.mark.parametrize("plugin_type,payload,settings", [
    ("azure_maps_openlayers", {"endpoint": "https://atlas.microsoft.com", "auth": {"type": "key", "key": ""}},
     ["auth.key"]),
    ("blob_storage", {"endpoint": f"https://{SECRET}.example.test", "auth": {"type": "key", "key": SECRET},
                      "additionalFields": {}}, ["additionalFields.container_name", "endpoint"]),
    ("databricks", {"endpoint": f"http://{SECRET}.example.test", "auth": {"type": "key", "key": SECRET},
                    "additionalFields": {}}, ["endpoint", "additionalFields.warehouse_id"]),
    ("log_analytics", {"endpoint": "", "auth": {"type": "identity", "identity": "managed_identity"},
                       "additionalFields": {}}, ["additionalFields.workspaceId"]),
    ("microsoft_decision", {"endpoint": f"http://{SECRET}.example.test", "auth": {"type": "key", "key": SECRET},
                            "additionalFields": {}}, ["additionalFields.deployment_name", "endpoint"]),
    ("tableau", {"endpoint": f"http://{SECRET}.example.test",
                 "auth": {"type": "key", "identity": "", "key": SECRET},
                 "additionalFields": {}}, ["endpoint", "additionalFields.pat_name"]),
    ("planetary_computer", {"endpoint": f"https://{SECRET}.example.test",
                            "additionalFields": {"catalog_source": "geocatalog", "max_scenes_per_search": 500}},
     ["endpoint", "additionalFields.max_scenes_per_search"]),
])
def test_every_tested_type_names_its_settings(routes, plugin_type, payload, settings):
    body, logged = _refused(routes, plugin_type, payload)
    assert body["details"]["settings"] == settings
    assert logged["sc_reason"] == ", ".join(settings)


def test_a_valid_configuration_is_still_tested(routes):
    response = routes.env.client.post("/api/plugins/test-snowflake-connection", json=_snowflake())
    assert response.status_code == 200, response.get_json()
    routes.tester.assert_called_once()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
