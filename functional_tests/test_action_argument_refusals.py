#!/usr/bin/env python3
# test_action_argument_refusals.py
"""
Functional test for the shared correctable refusal of an action call's arguments.
Version: 1.0.XXX
Implemented in: 1.0.102

This test ensures that functions_argument_refusal builds and reads one shape for a call an
action refused because of its arguments (success false, error_type invalid_argument, the
argument, the check's code and what is valid, from the action's own facts), and that the
Databricks, Snowflake, Tableau, MCP and SQL query actions answer the argument checks they
already make in that shape, before any outside call. A failure of another kind keeps its own
type. The Yamcs refusal, moved onto the helper, is the same answer in the shared shape (its
behaviour is tested in test_yamcs_parameter_name_refusal.py); the agent's extra round after a
refusal is tested in test_agent_argument_refusal_round.py.
"""

import asyncio
import json
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from functions_argument_refusal import (  # noqa: E402
    ARGUMENT_REFUSED, VALID_FIELDS, argument_refusal, read_argument_refusal, refusal_correction,
)
from functions_databricks_operations import (  # noqa: E402
    DATABRICKS_ALLOWED_READ_STATEMENTS, DATABRICKS_CLOUD_AZURE_COMMERCIAL, DATABRICKS_PLUGIN_TYPE,
)
from functions_snowflake_operations import (  # noqa: E402
    SNOWFLAKE_ALLOWED_READ_STATEMENTS, SNOWFLAKE_DEFAULT_ENDPOINT, SNOWFLAKE_PLUGIN_TYPE,
)
from functions_tableau_operations import TABLEAU_AUTH_METHOD_PAT, TABLEAU_PLUGIN_TYPE  # noqa: E402
from semantic_kernel_plugins.databricks_plugin_factory import DatabricksPluginFactory  # noqa: E402
from semantic_kernel_plugins.mcp_plugin import McpPlugin  # noqa: E402
from functions_mcp_connector import McpConnector  # noqa: E402
from semantic_kernel_plugins.snowflake_plugin_factory import SnowflakePluginFactory  # noqa: E402
from semantic_kernel_plugins.sql_query_plugin import SQLQueryPlugin  # noqa: E402
from semantic_kernel_plugins.tableau_plugin_factory import TableauPluginFactory  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
# The Yamcs instance test's fixture builds the plugin over a client that records every read.
from test_yamcs_no_instance_argument import _kernel, _model_call, plugin  # noqa: E402,F401 (fixture)

IMPLEMENTED_VERSION = "1.0.102"


def _assert_refusal(result, code, argument):
    """The shared shape: read back as itself, with the code and the argument."""
    assert read_argument_refusal(result) is result
    assert read_argument_refusal(json.dumps(result)) == result
    assert result["success"] is False and result["error_type"] == ARGUMENT_REFUSED
    assert result["code"] == code and result["argument"] == argument
    assert isinstance(result["error"], str) and result["error"]
    # What is valid, in the contract's own fields.
    assert any(name in result for name in VALID_FIELDS), result
    return result


# --- the contract --------------------------------------------------------------------------


def test_the_contract_builds_and_reads_one_shape():
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    refusal = argument_refusal(
        "Name the parameter by its qualified name.", code="parameter_name_not_qualified",
        argument="parameters", qualified_names=["/Exercise/Orbit-1/battery_voltage"], names=["voltage"],
    )
    assert refusal == {
        "success": False, "error": "Name the parameter by its qualified name.", "error_type": "invalid_argument",
        "code": "parameter_name_not_qualified", "argument": "parameters",
        "qualified_names": ["/Exercise/Orbit-1/battery_voltage"], "names": ["voltage"],
        # Typed as a failed call for every route (from 1.0.XXX).
        "outcome": "failed",
    }
    assert read_argument_refusal(refusal) is refusal
    assert read_argument_refusal(json.dumps(refusal)) == refusal
    assert refusal_correction(refusal) == {
        "error": "Name the parameter by its qualified name.", "code": "parameter_name_not_qualified",
        "argument": "parameters", "qualified_names": ["/Exercise/Orbit-1/battery_voltage"], "names": ["voltage"],
    }


def test_only_the_shared_shape_is_read_as_a_refusal():
    for value in (
        None, "", "not json", [], {"success": True, "rows": []},
        # A failure of another kind: the call may have done something, or nothing can correct it.
        {"success": False, "error": "Yamcs is unavailable.", "error_type": "service"},
        {"success": False, "error": "Rejected.", "error_type": "validation", "code": "x", "argument": "y"},
        # The shape's own fields are required, as tokens.
        {"success": False, "error": "Rejected.", "error_type": "invalid_argument", "argument": "query"},
        {"success": False, "error": "Rejected.", "error_type": "invalid_argument", "code": "Bad Code", "argument": "q"},
        {"success": False, "error": "Rejected.", "error_type": "invalid_argument", "code": "x", "argument": ""},
        {"error": "Rejected.", "error_type": "invalid_argument", "code": "x", "argument": "y"},
    ):
        assert read_argument_refusal(value) is None, value


def test_a_malformed_refusal_is_a_fault_in_the_plugin():
    with pytest.raises(ValueError):
        argument_refusal("", code="query_required", argument="query", expected_format="One statement.")
    with pytest.raises(ValueError):
        argument_refusal("Refused.", code="Query Required", argument="query")
    with pytest.raises(ValueError):
        argument_refusal("Refused.", code="query_required", argument="the query")
    with pytest.raises(ValueError):
        argument_refusal("Refused.", code="query_required", argument="query", allowed_values="SELECT")
    with pytest.raises(ValueError):
        argument_refusal("Refused.", code="query_required", argument="query", error_type="validation")


# --- Databricks and Snowflake: the read-only check and simple identifiers -------------------


def _databricks():
    return DatabricksPluginFactory.create_from_config({
        "id": "databricks-action-id", "name": "commercial_databricks", "type": DATABRICKS_PLUGIN_TYPE,
        "endpoint": "https://adb-1234567890123456.7.azuredatabricks.net/api/2.0/sql/statements",
        "auth": {"type": "key", "key": "test-token"},
        "additionalFields": {
            "cloud": DATABRICKS_CLOUD_AZURE_COMMERCIAL, "warehouse_id": "warehouse-123",
            "catalog": "main", "schema": "default", "read_only": True, "max_rows": 100,
        },
    })


def _snowflake():
    return SnowflakePluginFactory.create_from_config({
        "id": "snowflake-action-id", "name": "snowflake_analytics", "type": SNOWFLAKE_PLUGIN_TYPE,
        "endpoint": SNOWFLAKE_DEFAULT_ENDPOINT,
        "auth": {"type": "username_password", "identity": "ANALYST_USER", "key": "test-password"},
        "additionalFields": {
            "account": "organization-account", "user": "ANALYST_USER", "auth_method": "password",
            "warehouse": "COMPUTE_WH", "database": "ANALYTICS", "schema": "PUBLIC", "read_only": True,
            "max_rows": 100,
        },
    })


def _assert_query_checks(plugin, allowed, blocked):
    allowed = sorted(allowed)
    refusal = _assert_refusal(plugin.execute_sql_query("DELETE FROM people"), "statement_not_read_only", "query")
    assert refusal["allowed_values"] == allowed and refusal["found_statement"] == "DELETE"
    assert refusal["query"] == "DELETE FROM people" and "allowed_values" in refusal["expected_format"]
    refusal = _assert_refusal(plugin.execute_sql_query("SELECT 1; SELECT 2"), "query_not_single_statement", "query")
    assert refusal["statement_count"] == 2 and refusal["allowed_values"] == allowed
    _assert_refusal(plugin.execute_sql_query("  -- nothing  "), "query_required", "query")
    refusal = _assert_refusal(
        plugin.execute_sql_query(f"WITH rows AS (SELECT 1) {blocked} INTO copy SELECT * FROM rows"),
        "keyword_blocked_read_only", "query",
    )
    assert refusal["blocked_keyword"] == blocked and blocked in refusal["blocked_keywords"]


def _assert_identifier_checks(plugin, container_argument):
    refusal = _assert_refusal(plugin.describe_table("a.b.c.d"), "identifier_not_simple", "table_name")
    assert refusal["max_parts"] == 3 and refusal["value"] == "a.b.c.d"
    assert refusal["identifier_pattern"] == plugin._IDENTIFIER_PATTERN.pattern
    assert "identifier_pattern" in refusal["expected_format"]
    _assert_refusal(plugin.describe_table(""), "identifier_not_simple", "table_name")
    refusal = _assert_refusal(plugin.get_tables(schema="sales-2024"), "identifier_not_simple", "schema")
    assert refusal["max_parts"] == 1
    _assert_refusal(plugin.get_tables(**{container_argument: "a.b"}), "identifier_not_simple", container_argument)
    _assert_refusal(plugin.get_schemas(**{container_argument: "x y"}), "identifier_not_simple", container_argument)


def test_databricks_answers_its_argument_checks_as_refusals_before_any_request():
    plugin = _databricks()
    with patch("semantic_kernel_plugins.databricks_plugin.requests.post") as post:
        _assert_query_checks(plugin, DATABRICKS_ALLOWED_READ_STATEMENTS, "INSERT")
        _assert_identifier_checks(plugin, "catalog")
    assert post.call_count == 0


def test_snowflake_answers_its_argument_checks_as_refusals_before_any_connection():
    plugin = _snowflake()
    with patch.object(plugin, "_connect") as connect:
        _assert_query_checks(plugin, SNOWFLAKE_ALLOWED_READ_STATEMENTS, "INSERT")
        refusal = _assert_refusal(
            plugin.execute_sql_query("SELECT SYSTEM$WHITELIST()"), "system_function_blocked_read_only", "query",
        )
        assert refusal["allowed_values"] == sorted(SNOWFLAKE_ALLOWED_READ_STATEMENTS)
        _assert_identifier_checks(plugin, "database")
    assert connect.call_count == 0


def test_a_failed_statement_is_not_an_argument_refusal():
    plugin = _snowflake()
    with patch.object(plugin, "_connect", side_effect=RuntimeError("warehouse suspended")):
        result = plugin.execute_sql_query("SELECT 1")
    assert result["success"] is False and result["error_type"] == "snowflake"
    assert read_argument_refusal(result) is None


# --- Tableau: content types and the workbook ID ---------------------------------------------


def test_tableau_answers_its_argument_checks_as_refusals():
    plugin = TableauPluginFactory.create_from_config({
        "id": "tableau-action-id", "name": "tableau_read_only", "type": TABLEAU_PLUGIN_TYPE,
        "endpoint": "https://10ax.online.tableau.com",
        "auth": {"type": "key", "identity": "simplechat-agent", "key": "pat-secret"},
        "additionalFields": {
            "server_url": "https://10ax.online.tableau.com", "auth_method": TABLEAU_AUTH_METHOD_PAT,
            "pat_name": "simplechat-agent",
        },
    })
    with patch.object(plugin, "_create_server", side_effect=AssertionError("A refusal reads nothing.")):
        refusal = _assert_refusal(plugin.search_tableau_content("users"), "content_type_not_supported", "content_type")
        assert refusal["allowed_values"] == ["datasources", "projects", "views", "workbooks"]
        assert refusal["content_type"] == "users"
        refusal = _assert_refusal(plugin.get_workbook_details("  "), "workbook_id_required", "workbook_id")
        assert "list_workbooks" in refusal["expected_format"]


# --- MCP: tool names and the tool's input schema ---------------------------------------------


def _mcp_manifest(input_schema=None, **fields):
    return {
        "name": "refusal_test", "type": "mcp", "endpoint": "https://example.test/mcp", "auth": {"type": "NoAuth"},
        "additionalFields": {
            "transport": "streamable_http", "auth_method": "none", "load_tools": True,
            "validate_tool_arguments": True,
            "mcp_tools": [{
                "original_name": "echo", "function_name": "echo",
                "input_schema": input_schema or {
                    "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"],
                },
            }],
            **fields,
        },
    }


def test_mcp_answers_its_argument_checks_as_refusals_before_any_connection():
    with patch.object(McpConnector, "create_connector") as create:
        refusal = _assert_refusal(asyncio.run(McpPlugin(_mcp_manifest()).call_tool("", {})), "tool_name_required", "tool_name")
        assert refusal["allowed_values"] == ["echo"]
        refusal = _assert_refusal(
            asyncio.run(McpPlugin(_mcp_manifest()).call_tool("unknown", {})), "tool_not_configured", "tool_name",
        )
        assert refusal["allowed_values"] == ["echo"] and refusal["configured_tools"] == ["echo"]
        allowed = _mcp_manifest(allowed_tool_names=["echo"])
        refusal = _assert_refusal(asyncio.run(McpPlugin(allowed).call_tool("unknown", {})), "tool_not_allowed", "tool_name")
        assert refusal["allowed_values"] == ["echo"] and refusal["allowed_tools"] == ["echo"]
        refusal = _assert_refusal(
            asyncio.run(McpPlugin(_mcp_manifest()).call_tool("echo", {})), "arguments_failed_input_schema", "arguments",
        )
        assert refusal["input_schema"]["required"] == ["text"]
        assert any("'text' is a required property" in error for error in refusal["validation_errors"])
    assert create.call_count == 0


def test_an_mcp_tool_with_no_usable_schema_keeps_its_validation_error():
    """A schema the tool declares wrongly is the configuration's fault, not the arguments'."""
    broken = _mcp_manifest(input_schema={"type": "not-a-json-schema-type"})
    with patch.object(McpConnector, "create_connector") as create:
        result = asyncio.run(McpPlugin(broken).call_tool("echo", {"text": "hello"}))
    assert result["success"] is False and result["error_type"] == "validation"
    assert read_argument_refusal(result) is None and create.call_count == 0


# --- SQL query: the plugin's own query check --------------------------------------------------


def test_the_sql_query_check_is_answered_as_a_refusal_before_any_connection():
    plugin = SQLQueryPlugin({"server": "sql.example.test", "database": "inventory", "database_type": "sqlserver"})
    with patch.object(plugin, "_get_connection", side_effect=AssertionError("A refusal connects to nothing.")):
        for result in (
            plugin.execute_query("DELETE FROM assets"),
            plugin.execute_scalar("DELETE FROM assets"),
            plugin.query_database("How many assets?", "DELETE FROM assets"),
        ):
            refusal = _assert_refusal(result, "query_failed_validation", "query")
            assert refusal["expected_format"] == "One SELECT statement."
            assert "Only SELECT statements are allowed in read-only mode" in refusal["issues"]
            assert refusal["query"] == "DELETE FROM assets"
            assert refusal["error"].startswith("Invalid query: ")


# --- Yamcs, moved onto the helper -----------------------------------------------------------


def test_the_yamcs_refusal_is_the_same_answer_in_the_shared_shape(plugin):
    """Run 19 AGT-02's refusal: the keys and their order are those Yamcs answered before 1.0.102."""
    result = _model_call(_kernel(plugin), "get_parameter_values", {"parameters": "Orbit-1 battery voltage"})
    _assert_refusal(result, "parameter_name_not_qualified", "parameters")
    assert list(result) == [
        "success", "error", "error_type", "code", "argument", "names", "instance",
        "qualified_names_listed", "qualified_names", "qualified_names_has_more", "qualified_names_page_size",
        # Typed as a failed call for every route (from 1.0.XXX).
        "outcome",
    ]
    assert result["qualified_names"] and refusal_correction(result)["qualified_names"] == result["qualified_names"]
