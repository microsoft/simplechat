# route_backend_plugins.py

import asyncio
import re
import builtins
import json
import time
import uuid
from copy import deepcopy
import azure.cosmos as azure_cosmos
from azure.cosmos.exceptions import CosmosHttpResponseError
from azure.identity import DefaultAzureCredential
from flask import Blueprint, jsonify, request, current_app, session
from semantic_kernel_plugins.plugin_loader import get_all_plugin_metadata
from semantic_kernel_plugins.plugin_health_checker import PluginHealthChecker, PluginErrorRecovery
from semantic_kernel_plugins.sql_odbc_utils import (
    DEFAULT_SQL_SERVER_ODBC_DRIVER,
    build_sql_server_odbc_connection_string,
    connect_with_sql_server_odbc_fallback,
    resolve_sql_auth_type,
)
from semantic_kernel_plugins.sql_connection_diagnostics import SqlConnectionContext, classify_sql_connection_error
from semantic_kernel_plugins.rocksdb_plugin import (
    AUTH_SCHEME_API_KEY,
    AUTH_SCHEME_BEARER,
    AUTH_SCHEME_NONE,
    DEFAULT_API_KEY_HEADER,
    SUPPORTED_AUTH_SCHEMES,
    normalize_rocksdb_base_url,
)
from functions_settings import get_settings, is_tabular_processing_enabled, update_settings
from functions_settings import enabled_required
from config import cosmos_global_actions_container, cosmos_personal_actions_container
from functions_authentication import *
from functions_appinsights import log_event
from functions_outbound_destinations import OutboundDestinationError, normalize_outbound_url
from functions_outbound_http import guard_login_credentials, guard_requests_session, guarded_probe_request
from functions_action_manifest import (
    ActionSettingValidation,
    McpActionOrigin,
    McpConfigurationError,
    McpStdioRemovedError,
    ScopedActionManifest,
    bind_action_origin,
    get_action_origin,
    is_retired_mcp_stdio,
    resolve_action_type,
)
from swagger_wrapper import swagger_route, get_auth_security
import logging
import os
import requests
from functions_debug import debug_print
import importlib.util
from functions_plugins import get_merged_plugin_settings
from semantic_kernel_plugins.base_plugin import BasePlugin

from functions_global_actions import *
from functions_global_actions import MANAGED_M365_ACTION_MESSAGE
from functions_personal_actions import *
from functions_group import (
    require_active_group,
    assert_group_role,
    find_group_by_id,
    get_user_role_in_group,
)
from functions_group_action_policy import (
    group_action_management_operations,
    group_action_write_roles,
    group_actions_available,
)
from functions_settings import is_action_assistant_enabled
from functions_editor_assist import EditorAssistError
from functions_editor_assist_runtime import (
    authorize_group_editor_scope,
    editor_assist_error_response,
    handle_editor_assist_request,
    is_session_admin,
)
# Action Ask AI uses the same deployment as agent instruction drafting.
from route_backend_agents import _resolve_agent_instruction_client
from functions_group_actions import (
    get_group_actions,
    get_governed_group_actions,
    get_group_action,
    save_group_action,
    delete_group_action,
    validate_group_action_payload,
)
from functions_keyvault import (
    resolve_secret_reference_for_context,
    SecretReturnType,
    redact_plugin_secret_values,
    ui_trigger_word,
    validate_secret_name_dynamic,
)
#from functions_personal_actions import delete_personal_action

from functions_debug import debug_print
from functions_azure_endpoint_validation import validate_azure_cosmos_endpoint
from json_schema_validation import (
    PLUGIN_STORAGE_MANAGED_FIELDS,
    apply_plugin_validation_defaults,
    get_allowed_auth_types_for_plugin_type,
    normalize_plugin_definition_type,
    normalize_m365_action_payload,
    is_legacy_msgraph_type,
    validate_plugin,
)
from legacy_action_validation import (
    LEGACY_ACTION_CREATION_MESSAGE,
    LegacyActionCreationError,
    validate_legacy_action_update,
)
from functions_activity_logging import (
    log_action_creation,
    log_action_update,
    log_action_deletion,
)
from functions_azure_maps import (
    AZURE_MAPS_DEFAULT_ENDPOINT,
    AZURE_MAPS_PLUGIN_TYPE,
    AZURE_MAPS_SOURCE_SHARED_SERVER,
    get_azure_maps_source,
    normalize_azure_maps_client_id,
    normalize_lookup_groups,
)
from functions_action_connection_tests import (
    test_azure_maps_connection,
    test_blob_storage_connection,
    test_planetary_computer_connection,
    test_databricks_connection,
    test_log_analytics_connection,
    test_mcp_connection,
    test_openapi_connection,
    test_snowflake_connection,
    test_tableau_connection,
    test_microsoft_decision_connection,
)
from functions_microsoft_decision_operations import (
    MICROSOFT_DECISION_PLUGIN_TYPE,
    normalize_microsoft_decision_additional_fields,
)
from functions_blob_storage_operations import (
    BLOB_STORAGE_PLUGIN_TYPE,
    derive_blob_endpoint_from_connection_string,
    get_default_blob_storage_capabilities,
    get_default_blob_storage_read_file_types,
    get_default_blob_storage_upload_file_types,
)
from functions_chart_operations import CHART_DEFAULT_ENDPOINT, CHART_PLUGIN_TYPE
from functions_databricks_operations import (
    DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE,
    DATABRICKS_PLUGIN_TYPE,
    is_builtin_databricks_discovery_type,
    normalize_databricks_additional_fields,
)
from functions_snowflake_operations import (
    SNOWFLAKE_DEFAULT_ENDPOINT,
    SNOWFLAKE_PLUGIN_TYPE,
    normalize_snowflake_additional_fields,
)
from functions_tableau_operations import (
    TABLEAU_AUTH_METHOD_PAT,
    TABLEAU_AUTH_METHOD_USERNAME_PASSWORD,
    TABLEAU_PLUGIN_TYPE,
    normalize_tableau_additional_fields,
    normalize_tableau_server_url,
)
from functions_yamcs_operations import (
    YAMCS_AUTH_METHOD_API_KEY,
    YAMCS_AUTH_METHOD_BEARER_TOKEN,
    YAMCS_AUTH_METHOD_NONE,
    YAMCS_AUTH_METHOD_USERNAME_PASSWORD,
    YAMCS_BASIC_AUTH_CONFLICT_MESSAGE,
    YAMCS_DEFAULT_PROCESSOR,
    YAMCS_PLUGIN_TYPE,
    build_yamcs_basic_auth_header,
    build_yamcs_api_key_credentials,
    normalize_yamcs_additional_fields,
    normalize_yamcs_server_url,
    wrap_yamcs_login_credentials,
    yamcs_basic_auth_conflicts_with_auth_method,
)
from functions_mcp_operations import (
    MCP_CUSTOM_HEADERS_FIELD,
    MCP_PLUGIN_TYPE,
    McpRuntimeError,
    get_mcp_error_http_status,
    normalize_mcp_additional_fields,
)
from functions_mcp_tool_pinning import (
    build_mcp_tool_fingerprints,
    validate_mcp_tool_pinning_for_save,
)
from functions_mcp_destinations import (
    McpDestinationPolicyError,
    assert_mcp_destination_allowed,
    build_mcp_destination_log_context,
    get_mcp_destination_policy_config,
)
from functions_mcp_preconfigurations import (
    assert_mcp_preconfiguration_manifest_allowed,
    build_mcp_server_preconfigurations_response,
)
from functions_mcp_presets import build_mcp_server_presets_response
from semantic_kernel_plugins.mcp_plugin_factory import McpPluginFactory
from functions_msgraph_operations import (
    MSGRAPH_PLUGIN_TYPE,
    normalize_msgraph_calendar_send_options,
    normalize_msgraph_mail_send_options,
)
from functions_m365_operations import M365_PLUGIN_TYPES, get_m365_action_definition, get_m365_default_config
from functions_m365_enterprise import get_m365_source_policy
from geospatial_settings import (
    GEOSPATIAL_PLUGIN_TYPE,
    GEOSPATIAL_SWITCHED_OFF_MESSAGE,
    apply_geospatial_defaults,
    is_geospatial_enabled,
)
from planetary_computer_settings import (
    PLANETARY_COMPUTER_DISPLAY_NAME,
    PLANETARY_COMPUTER_PLUGIN_TYPE,
    PUBLIC_CATALOG_ENDPOINT,
    SWITCHED_OFF_MESSAGE,
    apply_planetary_computer_defaults,
    is_planetary_computer_enabled,
    planetary_computer_scope_error,
)
from functions_simplechat_operations import SIMPLECHAT_PLUGIN_TYPE
from functions_simplechat_endpoint import SIMPLECHAT_DEFAULT_ENDPOINT
from functions_control_center_dashboard import (
    CONTROL_CENTER_ACTION_DEFAULT_DESCRIPTION,
    CONTROL_CENTER_ACTION_DEFAULT_ENDPOINT,
    CONTROL_CENTER_ACTION_TYPE,
)
from functions_agent_delegation import (
    AGENT_DEFAULT_ENDPOINT,
    AGENT_PLUGIN_TYPE,
    build_agent_delegation_catalog,
    resolve_delegation_group_scope,
)
from functions_workspace_identities import (
    WORKSPACE_IDENTITY_SCOPE_GLOBAL,
    WORKSPACE_IDENTITY_SCOPE_GROUP,
    WORKSPACE_IDENTITY_SCOPE_PERSONAL,
    hydrate_action_identity_reference,
    validate_action_identity_reference,
)
from functions_governance import (
    ensure_action_type_access,
    filter_governed_global_actions_for_user,
    is_action_type_access_allowed,
    upsert_item_policy,
)
from functions_legacy_action_management import (
    LEGACY_ACTION_PREFIX,
    LegacyActionConflictError,
    LegacyActionSourceUpdateError,
    is_unchanged_retired_action,
)
from functions_workspace_authoring import (
    WorkspaceAuthoringValidation,
    apply_group_action_write,
    build_action_editor_types,
    clear_editor_test_secrets,
    editor_error_response,
    ensure_editor_access,
    legacy_editor_write_body,
    personal_editor_response,
    project_shared_record,
    read_group_editor_record,
    validate_editor_action_manifest,
    validate_action_connection_update,
)


ACTION_VALIDATION_ERROR_MESSAGE = "Invalid action configuration."
ACTION_PERMISSION_ERROR_MESSAGE = "You are not authorized to save this action."
ACTION_KEY_VAULT_ERROR_MESSAGE = "Unable to store action secrets in Key Vault."
PLUGIN_VALIDATION_ERROR_MESSAGE = "Invalid plugin configuration."
PLUGIN_KEY_VAULT_ERROR_MESSAGE = "Unable to store plugin secrets in Key Vault."


DOCUMENT_SEARCH_INTERNAL_ENDPOINT = 'internal://document-search'


def _apply_plugin_runtime_defaults(plugin_payload):
    if not isinstance(plugin_payload, dict):
        raise McpConfigurationError("Action configuration must be an object.")

    try:
        normalized = normalize_m365_action_payload(plugin_payload)
    except ValueError as exc:
        raise McpConfigurationError(ACTION_VALIDATION_ERROR_MESSAGE) from exc
    if normalized is not plugin_payload:
        plugin_payload.clear()
        plugin_payload.update(normalized)
    try:
        plugin_type = resolve_action_type(plugin_payload)
    except ValueError as exc:
        raise McpConfigurationError("Invalid action type.") from exc
    plugin_payload['type'] = plugin_type
    if is_retired_mcp_stdio(plugin_payload):
        raise McpStdioRemovedError()
    if plugin_type in M365_PLUGIN_TYPES:
        return plugin_payload
    if is_legacy_msgraph_type(plugin_type):
        plugin_type = MSGRAPH_PLUGIN_TYPE
        plugin_payload['type'] = plugin_type
    if plugin_type in ['sql_schema', 'sql_query']:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = f'sql://{plugin_type}'
    elif plugin_type == CHART_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = CHART_DEFAULT_ENDPOINT
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth['type'] = 'user'
        plugin_payload['auth'] = auth
    elif plugin_type == MSGRAPH_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = get_graph_base_url()
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth['type'] = 'user'
        plugin_payload['auth'] = auth
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields.update(normalize_msgraph_mail_send_options(additional_fields))
        additional_fields.update(normalize_msgraph_calendar_send_options(additional_fields))
        policy = additional_fields.get('maximum_sharing_acknowledgement', 'always')
        if policy not in ('request', 'today', 'always'):
            raise ValueError("Invalid sharing acknowledgement policy.")
        additional_fields['maximum_sharing_acknowledgement'] = policy
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == MCP_PLUGIN_TYPE:
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields = normalize_mcp_additional_fields(additional_fields)
        plugin_payload['additionalFields'] = additional_fields

        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_method = additional_fields.get('auth_method') or 'none'
        if auth_method == 'none':
            auth['type'] = 'NoAuth'
            auth.pop('key', None)
            auth.pop('identity', None)
        elif auth_method == 'identity':
            auth['type'] = auth.get('type') or 'identity'
        elif auth.get('type') in ['', None, 'NoAuth']:
            auth['type'] = 'key'
        plugin_payload['auth'] = auth
    elif plugin_type in ['search', 'document_search']:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = DOCUMENT_SEARCH_INTERNAL_ENDPOINT
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth['type'] = 'NoAuth'
        plugin_payload['auth'] = auth
    elif plugin_type == AZURE_MAPS_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = AZURE_MAPS_DEFAULT_ENDPOINT
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth['type'] = 'identity' if auth.get('type') == 'identity' else 'key'
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields['map_source'] = get_azure_maps_source({'additionalFields': additional_fields})
        if additional_fields['map_source'] == AZURE_MAPS_SOURCE_SHARED_SERVER:
            # The shared map server is reached with SimpleChat's identity, so the action keeps no key.
            auth = {'type': 'key', 'key': ''}
        if auth['type'] == 'identity':
            auth = {'type': 'identity', 'identity': 'managed_identity'}
            client_id = additional_fields.get('azure_maps_client_id')
            # A value that isn't a client ID stays as typed, so validation can say so.
            additional_fields['azure_maps_client_id'] = normalize_azure_maps_client_id(client_id) or client_id or ''
        else:
            additional_fields.pop('azure_maps_client_id', None)
        if 'lookup_groups' in additional_fields:
            additional_fields['lookup_groups'] = normalize_lookup_groups(additional_fields['lookup_groups'])
        plugin_payload['additionalFields'] = additional_fields
        plugin_payload['auth'] = auth
    elif plugin_type == BLOB_STORAGE_PLUGIN_TYPE:
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        if not plugin_payload.get('endpoint') and auth.get('type') == 'connection_string':
            derived_endpoint = derive_blob_endpoint_from_connection_string(auth.get('key') or '')
            if derived_endpoint:
                plugin_payload['endpoint'] = derived_endpoint
        additional_fields.setdefault('blob_storage_capabilities', get_default_blob_storage_capabilities())
        additional_fields.setdefault('blob_storage_read_file_types', get_default_blob_storage_read_file_types())
        additional_fields.setdefault('blob_storage_upload_file_types', get_default_blob_storage_upload_file_types())
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type in {DATABRICKS_PLUGIN_TYPE, DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE}:
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_type = str(auth.get('type') or 'key').strip() or 'key'
        auth['type'] = auth_type
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields = normalize_databricks_additional_fields(additional_fields, auth_type=auth_type)
        if auth_type == 'servicePrincipal':
            additional_fields['auth_method'] = 'service_principal'
        elif auth_type == 'identity' and auth.get('identity') == 'managed_identity':
            additional_fields['auth_method'] = 'managed_identity'
        plugin_payload['type'] = DATABRICKS_PLUGIN_TYPE
        plugin_payload['auth'] = auth
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == SNOWFLAKE_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = SNOWFLAKE_DEFAULT_ENDPOINT
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_type = str(auth.get('type') or 'username_password').strip() or 'username_password'
        auth['type'] = auth_type
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields = normalize_snowflake_additional_fields(additional_fields, auth_type=auth_type)
        if auth_type == 'username_password':
            additional_fields['auth_method'] = 'password'
            if auth.get('identity') and not additional_fields.get('user'):
                additional_fields['user'] = auth.get('identity')
        plugin_payload['auth'] = auth
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == TABLEAU_PLUGIN_TYPE:
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_type = str(auth.get('type') or 'key').strip() or 'key'
        auth['type'] = auth_type
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields = normalize_tableau_additional_fields(additional_fields, auth_type=auth_type)
        if auth_type == 'username_password':
            additional_fields['auth_method'] = TABLEAU_AUTH_METHOD_USERNAME_PASSWORD
        elif auth_type == 'identity' and additional_fields.get('identity_auth_type') == 'username_password':
            additional_fields['auth_method'] = TABLEAU_AUTH_METHOD_USERNAME_PASSWORD
        else:
            additional_fields['auth_method'] = additional_fields.get('auth_method') or TABLEAU_AUTH_METHOD_PAT

        endpoint = normalize_tableau_server_url(plugin_payload.get('endpoint') or additional_fields.get('server_url') or '')
        if endpoint:
            plugin_payload['endpoint'] = endpoint
            additional_fields['server_url'] = endpoint
        if auth_type != 'identity' and auth.get('identity') and not additional_fields.get('pat_name') and additional_fields.get('auth_method') == TABLEAU_AUTH_METHOD_PAT:
            additional_fields['pat_name'] = auth.get('identity')

        plugin_payload['type'] = TABLEAU_PLUGIN_TYPE
        plugin_payload['auth'] = auth
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == YAMCS_PLUGIN_TYPE:
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_type = str(auth.get('type') or 'username_password').strip() or 'username_password'
        auth['type'] = auth_type
        additional_fields = plugin_payload.get('additionalFields') if isinstance(plugin_payload.get('additionalFields'), dict) else {}
        additional_fields = normalize_yamcs_additional_fields(additional_fields, auth_type=auth_type)
        if auth_type == 'username_password':
            additional_fields['auth_method'] = YAMCS_AUTH_METHOD_USERNAME_PASSWORD
        elif auth_type == 'NoAuth':
            additional_fields['auth_method'] = YAMCS_AUTH_METHOD_NONE
        elif auth_type == 'key' and additional_fields.get('auth_method') == YAMCS_AUTH_METHOD_NONE:
            additional_fields['auth_method'] = YAMCS_AUTH_METHOD_API_KEY

        endpoint = normalize_yamcs_server_url(plugin_payload.get('endpoint') or additional_fields.get('server_url') or '')
        if endpoint:
            plugin_payload['endpoint'] = endpoint
            additional_fields['server_url'] = endpoint

        plugin_payload['type'] = YAMCS_PLUGIN_TYPE
        plugin_payload['auth'] = auth
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == MICROSOFT_DECISION_PLUGIN_TYPE:
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth_type = str(auth.get('type') or 'key').strip() or 'key'
        auth['type'] = auth_type
        additional_fields = normalize_microsoft_decision_additional_fields(
            plugin_payload.get('additionalFields')
        )
        plugin_payload['type'] = MICROSOFT_DECISION_PLUGIN_TYPE
        plugin_payload['auth'] = auth
        plugin_payload['additionalFields'] = additional_fields
    elif plugin_type == SIMPLECHAT_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = SIMPLECHAT_DEFAULT_ENDPOINT
        auth = plugin_payload.get('auth') if isinstance(plugin_payload.get('auth'), dict) else {}
        auth['type'] = 'user'
        plugin_payload['auth'] = auth

    elif plugin_type == CONTROL_CENTER_ACTION_TYPE:
        # Runs as the signed-in Control Center viewer; there is no connection to configure.
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = CONTROL_CENTER_ACTION_DEFAULT_ENDPOINT
        plugin_payload['auth'] = {'type': 'user'}
        # Orchestration chooses actions by their description, so a blank one is never saved.
        if not str(plugin_payload.get('description') or '').strip():
            plugin_payload['description'] = CONTROL_CENTER_ACTION_DEFAULT_DESCRIPTION

    elif plugin_type == AGENT_PLUGIN_TYPE:
        if not str(plugin_payload.get('endpoint') or '').strip():
            plugin_payload['endpoint'] = AGENT_DEFAULT_ENDPOINT
        plugin_payload.setdefault('auth', {'type': 'user'})

    elif plugin_type == PLANETARY_COMPUTER_PLUGIN_TYPE:
        apply_planetary_computer_defaults(plugin_payload)

    elif plugin_type == GEOSPATIAL_PLUGIN_TYPE:
        apply_geospatial_defaults(plugin_payload)

    return plugin_payload


def _action_type_save_error(plugin_to_save, scope, existing=None):
    """Why an action of a type that an admin can turn off may not be saved in this scope, or None.

    Turned off, the type cannot be created. A saved action may still be kept, because a personal save
    sends every action back and would otherwise fail on this one; it does not run while turned off.
    """
    action_type = plugin_to_save.get('type')
    kept = isinstance(existing, dict) and existing.get('type') == action_type
    if action_type == GEOSPATIAL_PLUGIN_TYPE:
        return None if kept or is_geospatial_enabled(get_settings()) else GEOSPATIAL_SWITCHED_OFF_MESSAGE
    if action_type != PLANETARY_COMPUTER_PLUGIN_TYPE:
        return None
    if not kept and not is_planetary_computer_enabled(get_settings()):
        return SWITCHED_OFF_MESSAGE
    return planetary_computer_scope_error(plugin_to_save, scope)


def discover_plugin_types(include_legacy=False):
    # Dynamically discover allowed plugin types from available plugin classes.
    plugintypes_dir = os.path.join(current_app.root_path, 'semantic_kernel_plugins')
    types = set()
    for fname in os.listdir(plugintypes_dir):
        if fname.endswith('_plugin.py') and fname != 'base_plugin.py' and not fname.startswith('_'):
            module_name = fname[:-3]
            if not include_legacy and is_legacy_msgraph_type(module_name):
                continue
            file_path = os.path.join(plugintypes_dir, fname)
            try:
                spec = importlib.util.spec_from_file_location(module_name, file_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
            except Exception:
                continue
            for attr in dir(module):
                obj = getattr(module, attr)
                if (
                    isinstance(obj, type)
                    and issubclass(obj, BasePlugin)
                    and obj is not BasePlugin
                    and obj.__module__ == module.__name__
                    and not getattr(obj, 'internal_only', False)
                ):
                    # Use the type string as in the manifest (e.g., 'blob_storage')
                    # Try to get from class, fallback to module naming convention
                    type_str = getattr(obj, 'metadata', None)
                    if callable(type_str):
                        try:
                            meta = obj.metadata.fget(obj) if hasattr(obj.metadata, 'fget') else obj().metadata
                            if isinstance(meta, dict) and 'type' in meta:
                                types.add(meta['type'])
                            else:
                                types.add(module_name.replace('_plugin', ''))
                        except Exception:
                            types.add(module_name.replace('_plugin', ''))
                    else:
                        types.add(module_name.replace('_plugin', ''))
    return types if include_legacy else {plugin_type for plugin_type in types if not is_legacy_msgraph_type(plugin_type)}

HIDDEN_NEW_ACTION_PLUGIN_TYPES = {
    DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE,
    'embedding_model',
    'queue_storage',
    'ui_test',
    'sql_schema',
}


def _catalog_graph_endpoint():
    return get_graph_base_url().removesuffix('/v1.0')


def _catalog_entry(plugin_type, class_name, display, description, **extra):
    entry = {
        'type': plugin_type,
        'class': class_name,
        'display': display,
        'description': description,
    }
    if plugin_type in HIDDEN_NEW_ACTION_PLUGIN_TYPES:
        entry['hidden'] = True
        entry['legacy'] = True
    entry.update(extra)
    return entry


def get_plugin_types(allowed_type_filter=None, m365_scope=None):
    """List the action types an editor may create.

    ``m365_scope`` applies Admin Settings > Enterprise Connections: ``"global"`` drops the
    Microsoft 365 types (their global actions belong to the switches), and
    ``"workspace"`` keeps only the sources the organization turned on, offering only
    the operations it allows.
    """
    # Path to the plugin types directory (semantic_kernel_plugins)
    plugintypes_dir = os.path.join(current_app.root_path, 'semantic_kernel_plugins')
    type_entries = {}
    debug_log = []
    for fname in os.listdir(plugintypes_dir):
        if fname.endswith('_plugin.py') and fname != 'base_plugin.py' and not fname.startswith('_'):
            module_name = fname[:-3]
            module_type = module_name.replace('_plugin', '')
            if is_legacy_msgraph_type(module_type):
                continue
            file_path = os.path.join(plugintypes_dir, fname)
            debug_log.append(f"Checking plugin file: {fname}")
            try:
                spec = importlib.util.spec_from_file_location(module_name, file_path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                debug_log.append(f"Imported module: {module_name}")
            except Exception as e:
                debug_log.append(f"Failed to import {fname}: {e}")
                continue
            # Find classes that are subclasses of BasePlugin (but not BasePlugin itself)
            found = False
            for attr in dir(module):
                obj = getattr(module, attr)
                if (
                    isinstance(obj, type)
                    and issubclass(obj, BasePlugin)
                    and obj is not BasePlugin
                    and obj.__module__ == module.__name__
                    and not getattr(obj, 'internal_only', False)
                ):
                    found = True
                    if module_type in type_entries:
                        debug_log.append(f"Skipping duplicate plugin type entry: {module_type}")
                        continue
                    if module_type in M365_PLUGIN_TYPES:
                        definition = get_m365_action_definition(module_type)
                        type_entries[module_type] = _catalog_entry(
                            module_type,
                            definition['class_name'],
                            definition['display_name'],
                            definition['description'],
                            source=definition['source'],
                            capabilities=definition['capabilities'],
                            defaults=get_m365_default_config(module_type)['additionalFields'],
                            graph_endpoint=_catalog_graph_endpoint(),
                        )
                        continue
                    # Special handling for OpenAPI plugin that requires spec path
                    if 'openapi' in module_name.lower():
                        display_name = "OpenAPI"
                        description = "Connect to an API using OpenAPI JSON/YAML content and configurable authentication. Download hosted specifications before uploading them."
                        type_entries[module_type] = _catalog_entry(
                            module_type,
                            attr,
                            display_name,
                            description,
                        )
                        continue
                    
                    # Try to get display name from plugin instance
                    try:
                        # Use a more robust instantiation pattern
                        plugin_instance = None
                        instantiation_error = None
                        
                        # Try creating instance with minimal safe manifest
                        safe_manifest = {}
                        
                        # Only add minimal required fields based on plugin type
                        #TODO: This can be improved by ensuring we have additional fields from the schemas we have not created if needed. 
                        if is_builtin_databricks_discovery_type(module_type):
                            safe_manifest = {
                                'endpoint': 'https://adb-1234567890123456.7.azuredatabricks.net',
                                'auth': {'type': 'key', 'key': 'dummy'},
                                'additionalFields': {
                                    'cloud': 'azure_commercial',
                                    'workspace_url': 'https://adb-1234567890123456.7.azuredatabricks.net',
                                    'warehouse_id': 'dummy',
                                    'catalog': 'main',
                                    'schema': 'default',
                                },
                                'metadata': {'description': 'Example Databricks plugin'},
                            }
                        elif 'snowflake' in module_name.lower():
                            safe_manifest = {
                                'endpoint': SNOWFLAKE_DEFAULT_ENDPOINT,
                                'auth': {'type': 'username_password', 'identity': 'analyst', 'key': 'dummy'},
                                'additionalFields': {
                                    'account': 'organization-account',
                                    'user': 'analyst',
                                    'auth_method': 'password',
                                    'warehouse': 'COMPUTE_WH',
                                    'database': 'ANALYTICS',
                                    'schema': 'PUBLIC',
                                },
                                'metadata': {'description': 'Example Snowflake query action'},
                            }
                        elif 'tableau' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://10ax.online.tableau.com',
                                'auth': {'type': 'key', 'identity': 'pat-name', 'key': 'dummy'},
                                'additionalFields': {
                                    'server_url': 'https://10ax.online.tableau.com',
                                    'site_content_url': 'example-site',
                                    'auth_method': 'personal_access_token',
                                    'pat_name': 'pat-name',
                                    'page_size': 100,
                                    'max_results': 100,
                                    'timeout': 30,
                                },
                                'metadata': {'description': 'Example Tableau plugin'},
                            }
                        elif 'yamcs' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://yamcs.example.com:8090',
                                'auth': {'type': 'username_password', 'identity': 'operator', 'key': 'dummy'},
                                'additionalFields': {
                                    'server_url': 'https://yamcs.example.com:8090',
                                    'instance': 'simulator',
                                    'processor': YAMCS_DEFAULT_PROCESSOR,
                                    'auth_method': YAMCS_AUTH_METHOD_USERNAME_PASSWORD,
                                    'max_rows': 500,
                                    'timeout': 30,
                                },
                                'metadata': {'description': 'Example Yamcs mission control action'},
                            }
                        elif 'sql' in module_name.lower():
                            safe_manifest = {
                                'database_type': 'sqlite',
                                'connection_string': ':memory:',
                                'metadata': {'description': 'Example SQL plugin'}
                            }
                        elif 'cosmos' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://example.documents.azure.com:443/',
                                'auth': {'type': 'identity', 'identity': 'managed_identity'},
                                'additionalFields': {
                                    'database_name': 'SimpleChat',
                                    'container_name': 'documents',
                                    'partition_key_path': '/id',
                                    'field_hints': ['id', 'title', 'user_id'],
                                    'max_items': 100,
                                    'timeout': 30,
                                },
                                'metadata': {'description': 'Example Cosmos query plugin'}
                            }
                        elif 'rocksdb' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://rocksdb.example.com/api',
                                'auth': {'type': 'NoAuth'},
                                'additionalFields': {
                                    'base_url': 'https://rocksdb.example.com/api',
                                    'auth_scheme': AUTH_SCHEME_NONE,
                                    'column_family': 'default',
                                    'key_encoding': 'utf8',
                                    'value_encoding': 'utf8',
                                    'read_only': True,
                                    'max_results': 100,
                                    'max_value_bytes': 32768,
                                    'timeout': 30,
                                },
                                'metadata': {'description': 'Example RocksDB key-value action'}
                            }
                        elif 'blob_storage' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://example.blob.core.windows.net',
                                'auth': {
                                    'type': 'connection_string',
                                    'key': 'DefaultEndpointsProtocol=https;AccountName=example;AccountKey=ZmFrZQ==;EndpointSuffix=core.windows.net'
                                },
                                'additionalFields': {
                                    'container_name': 'content',
                                    'blob_prefix': 'docs',
                                    'blob_storage_capabilities': get_default_blob_storage_capabilities(),
                                    'blob_storage_read_file_types': get_default_blob_storage_read_file_types(),
                                    'blob_storage_upload_file_types': get_default_blob_storage_upload_file_types(),
                                },
                                'metadata': {'description': 'Example Blob Storage plugin'}
                            }
                        elif any(x in module_name.lower() for x in ['azure_function', 'queue_storage']):
                            safe_manifest = {
                                'endpoint': 'https://example.azure.com',
                                'auth': {'type': 'key', 'key': 'dummy'},
                                'metadata': {'description': f'Example {module_name} plugin'}
                            }
                        elif 'msgraph' in module_name.lower():
                            safe_manifest = {
                                'auth': {'type': 'user'},
                                'metadata': {'description': 'Microsoft Graph plugin'}
                            }
                        elif 'mcp' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://example.com/mcp',
                                'auth': {'type': 'NoAuth'},
                                'additionalFields': {
                                    'transport': 'streamable_http',
                                    'auth_method': 'none',
                                    'load_tools': True,
                                    'load_prompts': False,
                                    'request_timeout': 30,
                                    'connect_timeout': 10,
                                    'sse_read_timeout': 300,
                                    'allowed_tool_names': [],
                                    'mcp_tools': []
                                },
                                'metadata': {'description': 'Example MCP action'}
                            }
                        elif 'azure_maps' in module_name.lower():
                            safe_manifest = {
                                'endpoint': AZURE_MAPS_DEFAULT_ENDPOINT,
                                'auth': {'type': 'key', 'key': 'dummy'},
                                'metadata': {'description': 'Azure Maps visualization plugin'}
                            }
                        elif module_type == PLANETARY_COMPUTER_PLUGIN_TYPE:
                            safe_manifest = apply_planetary_computer_defaults({'endpoint': PUBLIC_CATALOG_ENDPOINT})
                        elif 'log_analytics' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://api.loganalytics.io',
                                'auth': {'type': 'user'},
                                'additionalFields': {'workspaceId': 'dummy', 'cloud': 'public'},
                                'metadata': {'description': 'Azure Log Analytics plugin'}
                            }
                        elif 'embedding' in module_name.lower():
                            safe_manifest = {
                                'endpoint': 'https://api.openai.com',
                                'auth': {'type': 'key', 'key': 'dummy'},
                                'metadata': {'description': 'Embedding model plugin'}
                            }
                        
                        # Try instantiation with progressively simpler approaches
                        try:
                            plugin_instance = obj(safe_manifest)
                        except (TypeError, ValueError, KeyError) as e:
                            debug_print(f"[RBEP] Failed to instantiate {attr} with safe manifest: {e}")
                            try:
                                plugin_instance = obj({})
                            except (TypeError, ValueError) as e2:
                                debug_print(f"[RBEP] Failed to instantiate {attr} with empty manifest: {e2}")
                                try:
                                    plugin_instance = obj()
                                except Exception as e3:
                                    debug_print(f"[RBEP] Failed to instantiate {attr} with no args: {e3}")
                                    instantiation_error = e3
                        except Exception as e:
                            instantiation_error = e
                        
                        if plugin_instance is None:
                            # Fallback to class name formatting
                            display_name = attr.replace('Plugin', '').replace('_', ' ')
                            description = f"Plugin for {display_name.lower()} functionality"
                            debug_log.append(f"Failed to instantiate {attr} for metadata extraction: {instantiation_error}. Using fallback display name.")
                        else:
                            try:
                                display_name = plugin_instance.display_name
                                description = plugin_instance.metadata.get("description", "")
                            except Exception as e:
                                # Fallback if display_name or metadata access fails
                                display_name = attr.replace('Plugin', '').replace('_', ' ')
                                description = f"Plugin for {display_name.lower()} functionality"
                                debug_log.append(f"Failed to get metadata from {attr}: {e}. Using fallback.")
                        
                    except Exception as e:
                        # Final fallback to class name formatting
                        display_name = attr.replace('Plugin', '').replace('_', ' ')
                        description = f"Plugin for {display_name.lower()} functionality"
                        debug_log.append(f"Complete failure to instantiate {attr}: {e}. Using final fallback.")
                    
                    if module_type == 'sql_query':
                        display_name = 'SQL Database'
                        description = (
                            'Query a SQL database with governed read controls. '
                            'Schema discovery is included automatically for agents that need table context.'
                        )
                    elif module_type == DATABRICKS_PLUGIN_TYPE:
                        description = (
                            'Run governed read-only SQL Warehouse queries against Azure Databricks, '
                            'including catalog and schema defaults for agent context.'
                        )
                    elif module_type == DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE:
                        description = (
                            'Legacy Databricks table action retained for existing configurations. '
                            'Create new Databricks actions with the Databricks SQL Warehouse connector.'
                        )
                    type_entries[module_type] = _catalog_entry(module_type, attr, display_name, description)
            if not found:
                debug_log.append(f"No valid plugin class found in {fname}")
    # Log the debug output to the server log
    types = list(type_entries.values())
    if callable(allowed_type_filter):
        types = [plugin_type for plugin_type in types if allowed_type_filter(plugin_type.get('type'))]
    if not is_geospatial_enabled(get_settings()):
        types = [plugin_type for plugin_type in types if plugin_type.get('type') != GEOSPATIAL_PLUGIN_TYPE]
    if not is_planetary_computer_enabled(get_settings()):
        types = [plugin_type for plugin_type in types if plugin_type.get('type') != PLANETARY_COMPUTER_PLUGIN_TYPE]
    if m365_scope == 'global':
        types = [plugin_type for plugin_type in types if plugin_type.get('type') not in M365_PLUGIN_TYPES]
    elif m365_scope == 'workspace':
        policy = get_m365_source_policy()
        bounded = []
        for plugin_type in types:
            if plugin_type.get('type') not in M365_PLUGIN_TYPES:
                bounded.append(plugin_type)
                continue
            allowed = policy.get(plugin_type.get('source'), frozenset())
            if not allowed:
                continue
            bounded.append({
                **plugin_type,
                'capabilities': [
                    capability for capability in plugin_type.get('capabilities') or []
                    if capability.get('function_name') in allowed
                ],
            })
        types = bounded

    print("[PLUGIN_DISCOVERY_DEBUG]", *debug_log, sep="\n")
    return jsonify(types)

bpap = Blueprint('admin_plugins', __name__)
bpap.before_request(login_required_blueprint())


@bpap.errorhandler(McpConfigurationError)
def _handle_mcp_configuration_error(exc):
    log_event(
        "[PLUGIN_VALIDATION] MCP configuration rejected",
        extra={"error_type": exc.code},
        level=logging.WARNING,
    )
    return jsonify({'success': False, 'error': exc.public_message, 'error_type': exc.code}), 400


@bpap.errorhandler(LegacyActionConflictError)
@bpap.errorhandler(LegacyActionSourceUpdateError)
def _handle_legacy_action_error(exc):
    log_event(
        "[PLUGIN_VALIDATION] Legacy action operation could not be completed",
        extra={"error_type": exc.code},
        level=logging.WARNING,
    )
    status = 409 if isinstance(exc, LegacyActionConflictError) else 500
    return jsonify({'success': False, 'error': exc.public_message, 'error_type': exc.code}), status


@bpap.route('/api/plugins/agent-targets', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_semantic_kernel')
def get_agent_action_targets():
    """List authorized, scope-compatible targets without exposing agent configuration."""
    user_id = get_current_user_id()
    try:
        catalog = build_agent_delegation_catalog(
            user_id, request.args.get('scope', 'personal'), request.args.get('group_id'),
        )
        return jsonify(catalog)
    except PermissionError:
        return jsonify({'error': 'You are not authorized to configure agent calls in this workspace.'}), 403
    except LookupError:
        return jsonify({'error': 'The requested agent workspace is unavailable.'}), 404
    except ValueError:
        return jsonify({'error': 'Invalid agent action scope.'}), 400
    except CosmosHttpResponseError as exc:
        log_event(
            "[AGENT_DELEGATION] Unable to load the target catalogue.",
            level=logging.ERROR, extra={'error_type': type(exc).__name__},
        )
        return jsonify({'error': 'Unable to load available agents.'}), 503


def _redact_plugin_for_logging(plugin):
    """Return a plugin manifest with secret-bearing values redacted for logging."""
    if not isinstance(plugin, dict):
        return plugin
    return redact_plugin_secret_values(plugin)


def _resolve_plugin_secret_context(plugin_manifest, fallback_scope_value, fallback_scope="user"):
    """Infer the expected Key Vault scope for SQL test-connection secret resolution."""
    if not isinstance(plugin_manifest, dict):
        return fallback_scope_value, fallback_scope

    origin = get_action_origin(plugin_manifest)
    if origin is None:
        raise PermissionError("Action lookup provenance is required.")
    if origin.scope_type == "global":
        return origin.action_id, "global"
    return origin.scope_id, "user" if origin.scope_type == "personal" else "group"


def _resolve_group_for_test(user_id, requested_group_id):
    """Resolve and authorize the group a group-scoped action test targets.

    When a group action test carries a top-level ``group_id`` it is authoritative
    for the whole request — saved-action load, identity, origin and secret context
    — and the active group is never a fallback. The caller must currently hold the
    ``test`` capability in that group, which routes through one policy predicate:
    Owner/Admin (Owner-only when governed), an ``active`` status, and the group
    action availability gate. So a stale active group can never redirect a
    credentialed test, and a reader can never trigger one.
    """
    group_id = str(requested_group_id or "").strip()
    if not group_id:
        raise PermissionError("A group is required for this action test.")
    group = find_group_by_id(group_id)
    if not group:
        raise PermissionError("The requested group was not found.")
    role = get_user_role_in_group(group, user_id)
    settings = get_settings()
    if "test" not in group_action_management_operations(user_id, group, role, settings):
        raise PermissionError("You do not have permission to test this group's actions.")
    return group_id


def _resolve_action_identity_context(data, existing_plugin, user_id):
    """Resolve the authoritative identity scope for an action test or save request."""
    aliases = {
        "user": "personal", "personal": "personal", "workspace": "personal",
        "group": "group", "group_action": "group",
        "global": "global", "admin": "global", "global_action": "global",
    }
    requested_value = str((data or {}).get("action_scope") or "personal").strip().lower()
    if requested_value not in aliases:
        raise ValueError("Action scope is invalid.")
    requested_scope = aliases[requested_value]
    # A top-level group_id makes this an explicit group-targeted test; it is
    # authoritative and never falls back to the active group. Its presence is the
    # single switch between the tightened V2 path and unchanged V1 legacy behaviour.
    requested_group_id = str((data or {}).get("group_id") or "").strip()
    if isinstance(existing_plugin, dict):
        origin = get_action_origin(existing_plugin)
        if origin is None:
            raise PermissionError("Action lookup provenance is required.")
        if (data or {}).get("action_scope") and requested_scope != origin.scope_type:
            raise PermissionError("Action scope does not match the existing action.")
        if origin.scope_type == "group":
            if requested_group_id:
                target_group = _resolve_group_for_test(user_id, requested_group_id)
            else:
                # Legacy (no group_id): the active group, with the Owner/Admin
                # (Owner-only when governed) edit roles a saved group test needs (M4 §2).
                target_group = require_active_group(user_id)
                app_settings = get_settings()
                allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
                assert_group_role(user_id, target_group, allowed_roles=allowed_roles)
            if target_group != origin.scope_id:
                raise PermissionError("Action does not belong to the selected group.")
            return WORKSPACE_IDENTITY_SCOPE_GROUP, target_group
        if origin.scope_type == "global":
            if requested_group_id:
                raise PermissionError("A group cannot be supplied for a non-group action.")
            if "Admin" not in session.get("user", {}).get("roles", []):
                raise PermissionError("Admin role required for global action identities")
            return WORKSPACE_IDENTITY_SCOPE_GLOBAL, WORKSPACE_IDENTITY_SCOPE_GLOBAL
        if requested_group_id:
            raise PermissionError("A group cannot be supplied for a non-group action.")
        if origin.scope_id != user_id:
            raise PermissionError("Action does not belong to the current user.")
        return WORKSPACE_IDENTITY_SCOPE_PERSONAL, user_id

    if requested_scope == "group":
        if requested_group_id:
            target_group = _resolve_group_for_test(user_id, requested_group_id)
        else:
            # Legacy transient group test (V1 sends no group_id): the active group,
            # with the Owner/Admin (Owner-only when governed) edit roles a group
            # test needs. Members can read an identity_id, and all four callers that
            # reach this branch hydrate that identity's stored credentials with
            # SecretReturnType.VALUE, so a reader must not be able to trigger one
            # (M4 §9.1). Classic only reaches these callers inside the editor.
            target_group = require_active_group(user_id)
            app_settings = get_settings()
            allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
            assert_group_role(user_id, target_group, allowed_roles=allowed_roles)
        return WORKSPACE_IDENTITY_SCOPE_GROUP, target_group
    if requested_scope == "global":
        if requested_group_id:
            raise PermissionError("A group cannot be supplied for a non-group action.")
        if "Admin" not in session.get("user", {}).get("roles", []):
            raise PermissionError("Admin role required for global action identities")
        return WORKSPACE_IDENTITY_SCOPE_GLOBAL, WORKSPACE_IDENTITY_SCOPE_GLOBAL
    if requested_group_id:
        raise PermissionError("A group cannot be supplied for a non-group action.")
    return WORKSPACE_IDENTITY_SCOPE_PERSONAL, user_id


def _validate_action_identity_for_scope(plugin_manifest, scope_type, scope_id):
    """Validate a plugin manifest's workspace identity reference for the target action scope."""
    validate_action_identity_reference(plugin_manifest, scope_type, scope_id)


def _authorize_action_test_scope(data, existing_plugin, user_id, plugin_type):
    scope_type, scope_id = _resolve_action_identity_context(data, existing_plugin, user_id)
    if existing_plugin is not None:
        stored_type = resolve_action_type(existing_plugin)
        if stored_type == DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE:
            stored_type = DATABRICKS_PLUGIN_TYPE
        if stored_type != plugin_type:
            raise PermissionError("The selected action does not match this connector.")
    if scope_type == WORKSPACE_IDENTITY_SCOPE_PERSONAL:
        ensure_editor_access('actions', user_id, get_settings())
        ensure_action_type_access('governance_user_actions', user_id, plugin_type, 'personal')
    elif scope_type == WORKSPACE_IDENTITY_SCOPE_GROUP:
        _resolve_group_for_test(user_id, scope_id)
        ensure_action_type_access('governance_group_actions', user_id, plugin_type, 'group')
    elif "Admin" not in session.get("user", {}).get("roles", []):
        raise PermissionError("Admin role required for global action tests.")
    return scope_type, scope_id


def _validate_flat_http_action_test(existing, plugin_type, endpoint, auth, fields, submitted):
    provided_auth = dict(submitted.get('auth') or {})
    provided_fields = dict(submitted.get('additionalFields') or {})
    for flat_name, auth_name in (('auth_key', 'key'), ('username', 'identity')):
        if flat_name in submitted:
            provided_auth[auth_name] = submitted[flat_name]
    for name in fields:
        if name in submitted:
            provided_fields[name] = submitted[name]
    validate_action_connection_update(
        existing,
        {'type': plugin_type, 'endpoint': endpoint, 'auth': auth, 'additionalFields': fields},
        {'auth': provided_auth, 'additionalFields': provided_fields},
    )


def _enforce_mcp_destination_policy(plugin_manifest, scope_type, scope_id, operation, user_id=None, mcp_operation_id=""):
    """Enforce outbound MCP destination policy for save, discovery, and runtime-adjacent routes."""
    if not isinstance(plugin_manifest, dict) or resolve_action_type(plugin_manifest) != MCP_PLUGIN_TYPE:
        return None

    normalized_user_id = str(user_id or get_current_user_id() or '').strip()
    policy_config = get_mcp_destination_policy_config(get_settings(), user_id=normalized_user_id)
    decision = assert_mcp_destination_allowed(
        plugin_manifest,
        scope_type=scope_type,
        scope_id=scope_id,
        policy_config=policy_config,
        operation=operation,
        user_id=normalized_user_id,
        mcp_operation_id=mcp_operation_id,
    )
    assert_mcp_preconfiguration_manifest_allowed(
        plugin_manifest,
        scope_type=scope_type,
        scope_id=scope_id,
        settings=get_settings(),
        operation=operation,
        user_id=normalized_user_id,
    )
    return decision


def _elapsed_mcp_discovery_ms(started_at):
    """Return a rounded outbound MCP discovery duration in milliseconds."""
    return round((time.perf_counter() - started_at) * 1000, 2)


def _build_mcp_discovery_log_context(
    mcp_operation_id,
    user_id,
    discovery_manifest=None,
    scope_type="",
    scope_id="",
    started_at=None,
    extra=None,
):
    """Build low-sensitivity structured telemetry for outbound MCP discovery."""
    manifest = discovery_manifest if isinstance(discovery_manifest, dict) else {}
    additional_fields = manifest.get('additionalFields') if isinstance(manifest.get('additionalFields'), dict) else {}
    auth = manifest.get('auth') if isinstance(manifest.get('auth'), dict) else {}
    context = {
        "mcp_operation_id": mcp_operation_id,
        "user_id": user_id,
        "scope_type": scope_type,
        "scope_id_present": bool(scope_id),
        "transport": additional_fields.get('transport'),
        "auth_method": additional_fields.get('auth_method'),
        "preconfiguration_id": additional_fields.get('preconfiguration_id'),
        "server_profile": additional_fields.get('server_profile'),
        "custom_header_count": len(additional_fields.get(MCP_CUSTOM_HEADERS_FIELD) or {}),
        "has_auth_secret": bool(str(auth.get('key') or '').strip()),
        "has_identity": bool(str(auth.get('identity') or '').strip()),
    }
    if manifest:
        context.update({
            f"destination_{key}": value
            for key, value in build_mcp_destination_log_context(manifest).items()
        })
    if started_at is not None:
        context["duration_ms"] = _elapsed_mcp_discovery_ms(started_at)
    context.update(extra or {})
    return context


def _hydrate_sql_test_identity(data, existing_plugin, user_id):
    """Resolve a selected workspace identity into transient SQL test credentials."""
    identity_id = str((data or {}).get("identity_id") or "").strip()
    if not identity_id:
        return None

    scope_type, scope_id = _resolve_action_identity_context(data, existing_plugin, user_id)
    test_manifest = {
        "name": "sql_connection_test",
        "type": "sql_query",
        "identity_id": identity_id,
        "auth": {"type": "identity", "identity": identity_id},
        "additionalFields": {
            "database_type": data.get("database_type"),
            "connection_string": data.get("connection_string", ""),
            "server": data.get("server", ""),
            "database": data.get("database", ""),
            "driver": data.get("driver", ""),
            "managed_identity_client_id": data.get("managed_identity_client_id", ""),
        },
    }
    return hydrate_action_identity_reference(
        test_manifest,
        scope_type,
        scope_id,
        return_type=SecretReturnType.VALUE,
    )


def _flatten_editor_test_fields(data, field_names):
    """Bridge complete editor manifests to the existing flat connector test inputs."""
    additional_fields = data.get('additionalFields', {})
    if not isinstance(additional_fields, dict):
        raise ValueError('Additional fields must be an object.')
    result = dict(data)
    result.update({field: additional_fields[field] for field in field_names if field in additional_fields})
    return result


def _is_personal_editor_test_request(data):
    scope = str(data.get('action_scope') or 'personal').strip().lower()
    context = data.get('existing_plugin') or {}
    context_scope = str(context.get('scope') or 'user').strip().lower() if isinstance(context, dict) else ''
    return scope in {'personal', 'user'} and context_scope in {'personal', 'user'}


def _assert_personal_editor_test_access(data, existing_plugin, user_id, action_type):
    ensure_editor_access('actions', user_id, get_settings())
    if not _is_personal_editor_test_request(data):
        raise PermissionError('This editor test is available only in My Workspace.')
    if existing_plugin:
        if (
            existing_plugin.get('user_id') != user_id or existing_plugin.get('is_global')
            or existing_plugin.get('is_group') or existing_plugin.get('group_id')
            or existing_plugin.get('scope') not in (None, '', 'personal', 'user')
        ):
            raise PermissionError('This action does not belong to the personal workspace.')
        ensure_action_type_access('governance_user_actions', user_id, existing_plugin.get('type'), 'personal')
    ensure_action_type_access('governance_user_actions', user_id, action_type, 'personal')


def _prepare_editor_sql_test_data(data, existing_plugin, user_id):
    action_type = data.get('type') or (existing_plugin or {}).get('type')
    if action_type not in {'sql_query', 'sql_schema'}:
        action_type = 'sql_query' if is_action_type_access_allowed(
            'governance_user_actions', user_id, 'sql_query', 'personal',
        ) else 'sql_schema'
    _assert_personal_editor_test_access(data, existing_plugin, user_id, action_type)
    result = _flatten_editor_test_fields(data, (
        'database_type', 'connection_method', 'connection_string', 'server', 'database',
        'port', 'driver', 'username', 'password', 'auth_type', 'timeout',
        'managed_identity_client_id',
    ))
    auth = result.get('auth', {})
    if not isinstance(auth, dict):
        raise ValueError('Authentication must be an object.')
    identity_manifest = _hydrate_sql_test_identity(result, existing_plugin, user_id)
    if identity_manifest:
        auth = identity_manifest.get('auth') or {}
        result['auth'] = auth
        fields = identity_manifest.get('additionalFields') or {}
        for field in (
            'connection_string', 'username', 'password', 'auth_type', 'identity_auth_type',
            'managed_identity_client_id',
        ):
            if field in fields:
                result[field] = fields[field]

    auth_type = str(auth.get('type') or result.get('auth_type') or '').strip()
    declared_mode = '' if identity_manifest else str(result.get('auth_type') or result.get('identity_auth_type') or '').strip()
    if auth_type.lower() in {'serviceprincipal', 'service_principal', 'client_secret'} or declared_mode.lower() in {
        'serviceprincipal', 'service_principal', 'client_secret',
    }:
        # The shared SQL runtime has no SP credential path. A test-only token
        # implementation would misleadingly validate an action the runtime cannot use.
        raise WorkspaceAuthoringValidation(
            'SQL service-principal fields are not supported by the SQL action runtime. '
            'Use a supported SQL authentication mode or a complete connection string.'
        )

    stored_auth = (existing_plugin or {}).get('auth') or {}
    scope_value, scope = _resolve_plugin_secret_context(existing_plugin, user_id)
    auth_key = None
    target_field = 'connection_string' if auth_type == 'connection_string' else 'password'
    if 'key' in auth and target_field not in result:
        auth_key = auth['key'] if identity_manifest else _rehydrate_action_test_secret(
            auth['key'], stored_auth.get('key'), 'SQL', 'auth.key',
        )
        if not identity_manifest:
            auth_key = _resolve_secret_value_for_action_test(
                auth_key, 'auth.key', 'SQL', scope_value, scope, ACTION_AUTH_SECRET_SOURCES,
                stored_value=stored_auth.get('key'),
            )
    if auth_type == 'connection_string':
        if auth_key is not None:
            result['connection_string'] = auth_key
        result['connection_method'] = 'connection_string'
        result['auth_type'] = 'connection_string_only'
        if not result.get('connection_string'):
            raise ValueError('A connection string is required.')
    elif auth_type == 'identity' and auth.get('identity') == 'managed_identity':
        result['auth_type'] = 'managed_identity'
    elif auth_type in {'user', 'username_password', 'basic'}:
        if identity_manifest or declared_mode not in {'integrated', 'none'}:
            result['auth_type'] = 'username_password'
        if auth.get('identity') and 'username' not in result:
            result['username'] = auth['identity']
        if auth_key is not None:
            result['password'] = auth_key
    return result


def _prepare_editor_yamcs_test_data(data, existing_plugin, user_id):
    _assert_personal_editor_test_access(data, existing_plugin, user_id, YAMCS_PLUGIN_TYPE)
    result = _flatten_editor_test_fields(data, (
        'server_url', 'instance', 'auth_method', 'username', 'tls_verify', 'timeout',
    ))
    auth = result.get('auth', {})
    if not isinstance(auth, dict):
        raise ValueError('Authentication must be an object.')
    identity_id = str(result.get('identity_id') or '').strip()
    fields = dict(result.get('additionalFields') or {})
    fields.update({
        field: result[field] for field in ('server_url', 'instance', 'auth_method', 'tls_verify', 'timeout')
        if field in result
    })
    if not auth:
        method = result.get('auth_method')
        auth = {
            'type': 'NoAuth' if method == YAMCS_AUTH_METHOD_NONE else (
                'key' if method in {YAMCS_AUTH_METHOD_API_KEY, YAMCS_AUTH_METHOD_BEARER_TOKEN} else 'username_password'
            ),
            'key': result.get('auth_key', ''),
            'identity': result.get('username', ''),
        }
    manifest = {
        'name': 'yamcs_connection_test', 'type': YAMCS_PLUGIN_TYPE,
        'endpoint': result.get('endpoint') or result.get('server_url', ''),
        'auth': dict(auth), 'additionalFields': fields,
    }
    if identity_id:
        scope_type, scope_id = _resolve_action_identity_context(result, existing_plugin, user_id)
        manifest['identity_id'] = identity_id
        manifest['auth'] = {'type': 'identity', 'identity': identity_id}
        manifest = hydrate_action_identity_reference(
            manifest, scope_type, scope_id, return_type=SecretReturnType.VALUE,
        )
        auth = manifest['auth']
        if not auth.get('key'):
            raise ValueError('The selected identity does not provide a Yamcs credential.')
        if auth.get('type') == 'username_password' and not auth.get('identity'):
            raise ValueError('The selected identity does not provide a Yamcs username.')
    _apply_plugin_runtime_defaults(manifest)
    auth = manifest['auth']
    result['auth_method'] = manifest['additionalFields']['auth_method']
    result['server_url'] = manifest['endpoint']
    if 'key' in auth:
        result['auth_key'] = auth['key']
    if 'identity' in auth:
        result['username'] = auth['identity']
    return result


ACTION_CONNECTION_TEST_AUTH_SECRET_FIELDS = ('key', 'identity', 'tenantId')
ACTION_CONNECTION_TEST_ADDITIONAL_SECRET_FIELDS = ('private_key_passphrase', 'basic_auth_password')
# Secret reference sources must match how keyvault_plugin_get_helper stored each field.
ACTION_AUTH_SECRET_SOURCES = {"action"}
ACTION_ADDITIONAL_SECRET_SOURCES = {"action-addset"}


def _resolve_secret_value_for_action_test(
    value, field_name, plugin_label, scope_value, scope, allowed_sources, *, stored_value=None,
):
    """Resolve a Key Vault reference for an action test, bound to the action's own scope.

    Callers must pass an explicit scope and the allowed reference sources for the field being
    resolved. A caller-supplied reference name is untrusted input, so resolving it without a
    scope check would let an authenticated user read another user's, group's, or global
    action's secret and forward it to a caller-controlled endpoint.
    References must also match the server-loaded value of this exact stored field;
    a transient draft or a different action's reference is not credential re-entry.

    Sources mirror how the action was stored by ``keyvault_plugin_get_helper``: ``auth.*``
    fields use ``action`` while ``additionalFields.*`` values and MCP custom headers use
    ``action-addset``.
    """
    if not isinstance(value, str) or not value:
        return value
    if value == "***REDACTED***":
        raise ValueError("A stored credential could not be resolved for testing. Re-enter its value.")
    if not validate_secret_name_dynamic(value):
        return value

    if value != stored_value:
        raise WorkspaceAuthoringValidation(
            "Stored credentials must come from the selected action's original field. Re-enter the credential."
        )
    if not scope_value or not scope:
        raise ValueError(
            f"Unable to determine the Key Vault scope for {plugin_label} field '{field_name}'."
        )

    return resolve_secret_reference_for_context(
        value,
        scope_value=scope_value,
        scope=scope,
        allowed_sources=allowed_sources,
        context_label=f"{plugin_label} field '{field_name}'",
    )


def _hydrate_mcp_custom_headers_for_test(discovery_manifest, existing_plugin, scope_value, scope):
    """Resolve or preserve MCP custom header values for transient discovery calls."""
    additional_fields = discovery_manifest.get('additionalFields') if isinstance(discovery_manifest.get('additionalFields'), dict) else {}
    custom_headers = additional_fields.get(MCP_CUSTOM_HEADERS_FIELD, {})
    if not isinstance(custom_headers, dict):
        return

    existing_additional_fields = existing_plugin.get('additionalFields') if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('additionalFields'), dict) else {}
    existing_headers = existing_additional_fields.get(MCP_CUSTOM_HEADERS_FIELD, {})
    if not isinstance(existing_headers, dict):
        existing_headers = {}

    hydrated_headers = {}
    for header_name, header_value in custom_headers.items():
        resolved_header_value = header_value
        if resolved_header_value in ('', None, ui_trigger_word, "***REDACTED***"):
            resolved_header_value = existing_headers.get(header_name)
        if resolved_header_value in (ui_trigger_word, "***REDACTED***"):
            raise ActionSettingValidation(
                f"Stored MCP custom header '{header_name}' could not be resolved. Re-enter the header value.",
                [f'additionalFields.{MCP_CUSTOM_HEADERS_FIELD}'],
            )
        if not resolved_header_value:
            continue
        hydrated_headers[header_name] = _resolve_secret_value_for_action_test(
            resolved_header_value,
            f"custom_headers.{header_name}",
            'MCP',
            scope_value,
            scope,
            ACTION_ADDITIONAL_SECRET_SOURCES,
            stored_value=existing_headers.get(header_name),
        )

    additional_fields[MCP_CUSTOM_HEADERS_FIELD] = hydrated_headers
    discovery_manifest['additionalFields'] = additional_fields


def _resolve_secret_value_for_sql_test(
    value, field_name, scope_value=None, scope="user", *, stored_value=None,
):
    """Resolve a Key Vault reference for SQL test-connection flows.

    SQL secrets live in additionalFields (connection_string, password), so they carry the
    action-addset source. Routing through the shared action-test resolver keeps the
    fail-closed behavior when a scope cannot be determined.
    """
    return _resolve_secret_value_for_action_test(
        value,
        field_name,
        'SQL',
        scope_value,
        scope,
        ACTION_ADDITIONAL_SECRET_SOURCES,
        stored_value=stored_value,
    )


def _load_existing_plugin_for_test(plugin_context, user_id, requested_group_id=None):
    """Load an existing plugin manifest with Key Vault reference names for edit-time plugin tests."""
    if plugin_context is None:
        return None
    if not isinstance(plugin_context, dict):
        raise ValueError("Action lookup context must be an object.")

    plugin_scope = str(plugin_context.get('scope') or 'user').strip().lower()
    if plugin_scope not in {'user', 'personal', 'group', 'global'}:
        raise ValueError("Action lookup scope is invalid.")
    for field in ('id', 'name'):
        value = plugin_context.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError("Action lookup identifier must be a string.")
    plugin_identifier = plugin_context.get('id') or plugin_context.get('name')
    if not plugin_identifier:
        if 'id' in plugin_context or 'name' in plugin_context:
            raise ValueError("The requested action must have an identifier.")
        return None

    if plugin_scope == 'group':
        group_id = str(requested_group_id or "").strip()
        if group_id:
            # A group_id makes the target group authoritative: load the saved action
            # from that group, authorized by the one 'test' capability predicate, and
            # never from a stale active group.
            active_group = _resolve_group_for_test(user_id, group_id)
        else:
            active_group = require_active_group(user_id)
            # A saved group action test loads stored credentials, so it requires the group
            # edit roles (Owner/Admin, Owner-only when governed), not the reader set (M4 §2).
            app_settings = get_settings()
            allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
            assert_group_role(
                user_id,
                active_group,
                allowed_roles=allowed_roles,
            )
        plugin = get_group_action(active_group, plugin_identifier, return_type=SecretReturnType.NAME)
        scope_type, scope_id = "group", active_group

    elif plugin_scope == 'global':
        # Global actions are admin-managed. Gate here so every test route inherits the check,
        # including routes that do not otherwise resolve an action identity scope.
        if "Admin" not in session.get("user", {}).get("roles", []):
            raise PermissionError("Admin role required to load a global action for testing.")
        plugin = get_global_action(plugin_identifier, return_type=SecretReturnType.NAME)
        scope_type, scope_id = "global", "global"
    else:
        if plugin_identifier.startswith(LEGACY_ACTION_PREFIX):
            plugin = get_legacy_personal_action_record(user_id, plugin_identifier)
        else:
            plugin = get_personal_action(user_id, plugin_identifier, return_type=SecretReturnType.NAME)
        scope_type, scope_id = "personal", user_id
    if plugin is None:
        raise LookupError("The requested action was not found.")
    return bind_action_origin(plugin, scope_type, scope_id)


def _action_test_origin(existing_plugin, scope_type, scope_id):
    if existing_plugin is not None:
        origin = get_action_origin(existing_plugin)
        if origin is None or (origin.scope_type, origin.scope_id) != (scope_type, scope_id):
            raise PermissionError("Action lookup provenance does not match the authorized scope.")
        return origin
    return McpActionOrigin(scope_type, scope_id)


def _action_origin_secret_context(origin):
    if origin.scope_type == "global":
        return origin.action_id, "global"
    return origin.scope_id, "user" if origin.scope_type == "personal" else "group"


def _load_existing_plugin_for_sql_test(plugin_context, user_id, requested_group_id=None):
    """Load an existing plugin manifest with Key Vault reference names for edit-time SQL tests."""
    return _load_existing_plugin_for_test(plugin_context, user_id, requested_group_id=requested_group_id)

# === USER PLUGINS ENDPOINTS ===
@bpap.route('/api/user/plugins', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_user_plugins():
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        return personal_editor_response(
            'actions', user_id, _prepare_personal_action_for_editor,
            migrate=ensure_migration_complete,
        )
    # Ensure migration is complete (will migrate any remaining legacy data)
    try:
        ensure_migration_complete(user_id)
    except (ValueError, RuntimeError, azure_cosmos.exceptions.CosmosHttpResponseError, azure_cosmos.exceptions.CosmosBatchOperationError):
        return jsonify({'error': 'Historical actions could not be migrated. They have been retained; retry or contact an administrator.'}), 409
    
    # Get plugins from the new personal_actions container
    plugins = get_governed_personal_actions(user_id)
    plugins.extend(list_legacy_personal_actions(user_id))
    
    # Always mark user plugins as is_global: False
    for plugin in plugins:
        plugin['is_global'] = False

    # Check global/merge toggles
    settings = get_settings()
    merge_global = settings.get('merge_global_semantic_kernel_with_workspace', False)
    if merge_global:
        # Import and get global actions from container
        filtered_global_plugins = filter_governed_global_actions_for_user(user_id, get_global_actions())

        # Mark global plugins
        filtered_global_plugins = [
            project_shared_record(plugin, 'actions', global_scope=True)
            for plugin in filtered_global_plugins
        ]
        
        # Merge plugins using ID as key to avoid name conflicts
        # This allows both personal and global plugins with same name to coexist
        all_plugins = {}
        
        # Add personal plugins first
        for plugin in plugins:
            key = f"personal_{plugin.get('id', plugin['name'])}"
            all_plugins[key] = plugin
            
        # Add global plugins
        for plugin in filtered_global_plugins:
            key = f"global_{plugin.get('id', plugin['name'])}"
            all_plugins[key] = plugin
            
        return jsonify(list(all_plugins.values()))
    else:
        return jsonify(plugins)

def _prepare_personal_action_for_editor(user_id, plugin, settings, existing):
    validate_legacy_action_update(plugin, existing, 'user_id', user_id)
    return _prepare_personal_action_payload(user_id, plugin, editor=True, existing=existing)


def _prepare_personal_action_payload(user_id, plugin, *, editor=False, existing=None, submitted=None):
    """Clean, default and validate a single personal action.

    This is the per-action half of the bulk save, factored out so the per-item create and
    update routes apply exactly the same identity checks, manifest validation and MCP
    destination policy. Returns ``(plugin_to_save, error_response)`` with exactly one set.
    """
    plugin_to_save = dict(plugin)
    # Remove is_global if present
    if 'is_global' in plugin_to_save:
        del plugin_to_save['is_global']

    # Ensure required fields have default values
    plugin_to_save.setdefault('name', '')
    plugin_to_save.setdefault('displayName', plugin_to_save.get('name', ''))
    plugin_to_save.setdefault('description', '')
    plugin_to_save.setdefault('metadata', {})
    plugin_to_save.setdefault('additionalFields', {})

    # Remove storage-managed fields that are not part of the plugin manifest schema,
    # but preserve the action ID so existing records can be updated in place.
    for field in PLUGIN_STORAGE_MANAGED_FIELDS:
        if field == 'id':
            continue
        plugin_to_save.pop(field, None)
    for field in ('execution_status', 'is_legacy', 'legacy_source', 'legacy_locator', 'runtime_user_id'):
        plugin_to_save.pop(field, None)

    plugin_to_save.setdefault('endpoint', '')
    _apply_plugin_runtime_defaults(plugin_to_save)
    plugin_type = plugin_to_save['type']
    action_type_error = _action_type_save_error(plugin_to_save, WORKSPACE_IDENTITY_SCOPE_PERSONAL, existing)
    if action_type_error and editor:
        # The editor shows a returned error as a general one; this one says what to do.
        raise WorkspaceAuthoringValidation(action_type_error)
    if action_type_error:
        return None, (jsonify({'error': action_type_error}), 400)
    try:
        validate_action_connection_update(existing, plugin_to_save, plugin if submitted is None else submitted)
    except WorkspaceAuthoringValidation as exc:
        return None, (jsonify({'error': exc.public_message}), 400)
    try:
        _validate_action_identity_for_scope(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_PERSONAL,
            user_id,
        )
    except (ValueError, LookupError, PermissionError):
        return None, (jsonify({'error': 'Action identity configuration is invalid.'}), 400)

    # Ensure auth has default structure
    if 'auth' not in plugin_to_save:
        plugin_to_save['auth'] = {'type': 'identity'}
    elif not isinstance(plugin_to_save['auth'], dict):
        plugin_to_save['auth'] = {'type': 'identity'}
    elif 'type' not in plugin_to_save['auth']:
        plugin_to_save['auth']['type'] = 'identity'

    debug_print(f"Plugin build: {_redact_plugin_for_logging(plugin_to_save)}")
    validation_error = validate_editor_action_manifest(plugin_to_save) if editor else validate_plugin(plugin_to_save)
    if validation_error:
        return None, (jsonify({'error': f'Plugin validation failed: {validation_error}'}), 400)
    is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(plugin_to_save, plugin_type)
    if not is_valid:
        return None, (jsonify({'error': f'Plugin validation failed: {"; ".join(validation_errors)}'}), 400)
    try:
        validate_mcp_tool_pinning_for_save(plugin_to_save, existing)
    except ValueError:
        return None, (jsonify({'error': 'Discover and approve MCP tools before saving this action.'}), 400)

    try:
        ensure_action_type_access('governance_user_actions', user_id, plugin_type, 'personal')
        _enforce_mcp_destination_policy(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_PERSONAL,
            user_id,
            operation='personal_action_save',
            user_id=user_id,
        )
    except PermissionError:
        return None, (jsonify({'error': 'MCP destination is not allowed by governance policy.'}), 403)
    except ValueError:
        return None, (jsonify({'error': 'MCP destination configuration is invalid.'}), 400)

    return plugin_to_save, None


def _prepare_group_action_payload(user_id, group_id, plugin, settings, existing):
    """Clean, default and validate one group action for the immutable editor routes.

    Mirrors ``_prepare_personal_action_payload`` (editor variant) but binds every
    scope-sensitive check to the named group: identity, action-type governance and
    MCP destination policy all resolve against ``group_id`` rather than the caller's
    personal scope. Returns ``(plugin_to_save, error_response)`` with exactly one set.
    """
    validate_legacy_action_update(plugin, existing, 'group_id', group_id)
    plugin_to_save = dict(plugin)
    if 'is_global' in plugin_to_save:
        del plugin_to_save['is_global']
    if 'is_group' in plugin_to_save:
        del plugin_to_save['is_group']

    plugin_to_save.setdefault('name', '')
    plugin_to_save.setdefault('displayName', plugin_to_save.get('name', ''))
    plugin_to_save.setdefault('description', '')
    plugin_to_save.setdefault('metadata', {})
    plugin_to_save.setdefault('additionalFields', {})

    for field in PLUGIN_STORAGE_MANAGED_FIELDS:
        if field == 'id':
            continue
        plugin_to_save.pop(field, None)
    for field in ('execution_status', 'is_legacy', 'legacy_source', 'legacy_locator', 'runtime_user_id'):
        plugin_to_save.pop(field, None)

    plugin_to_save.setdefault('endpoint', '')
    _apply_plugin_runtime_defaults(plugin_to_save)
    plugin_type = plugin_to_save['type']
    action_type_error = _action_type_save_error(plugin_to_save, WORKSPACE_IDENTITY_SCOPE_GROUP, existing)
    if action_type_error:
        raise WorkspaceAuthoringValidation(action_type_error)
    try:
        _validate_action_identity_for_scope(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_GROUP,
            group_id,
        )
    except (ValueError, LookupError, PermissionError):
        return None, (jsonify({'error': 'Action identity configuration is invalid.'}), 400)

    if 'auth' not in plugin_to_save:
        plugin_to_save['auth'] = {'type': 'identity'}
    elif not isinstance(plugin_to_save['auth'], dict):
        plugin_to_save['auth'] = {'type': 'identity'}
    elif 'type' not in plugin_to_save['auth']:
        plugin_to_save['auth']['type'] = 'identity'

    validation_error = validate_editor_action_manifest(plugin_to_save)
    if validation_error:
        return None, (jsonify({'error': f'Plugin validation failed: {validation_error}'}), 400)
    is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(plugin_to_save, plugin_type)
    if not is_valid:
        return None, (jsonify({'error': f'Plugin validation failed: {"; ".join(validation_errors)}'}), 400)
    try:
        validate_mcp_tool_pinning_for_save(plugin_to_save, existing)
    except ValueError:
        return None, (jsonify({'error': 'Discover and approve MCP tools before saving this action.'}), 400)

    try:
        ensure_action_type_access('governance_group_actions', user_id, plugin_type, 'group')
        _enforce_mcp_destination_policy(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_GROUP,
            group_id,
            operation='group_action_save',
            user_id=user_id,
        )
    except PermissionError:
        return None, (jsonify({'error': 'MCP destination is not allowed by governance policy.'}), 403)
    except ValueError:
        return None, (jsonify({'error': 'MCP destination configuration is invalid.'}), 400)

    return plugin_to_save, None


def _prepare_global_action_payload(user_id, plugin, settings, existing):
    """Clean, default and validate one global action for the V2 admin editor routes.

    Mirrors ``_prepare_group_action_payload`` with the checks the classic
    ``/api/admin/plugins`` routes apply to a global action: the type must be one the
    deployment provides (a legacy type only when editing a record that already has
    it), the identity and the MCP destination policy resolve against the global
    scope, and per-type workspace governance does not apply, because an administrator
    authors the organisation's actions. Returns ``(plugin_to_save, error_response)``
    with exactly one set; the signature matches ``apply_global_action_write``.
    """
    validate_legacy_action_update(plugin, existing)
    plugin_to_save = dict(plugin)
    if 'is_global' in plugin_to_save:
        del plugin_to_save['is_global']
    if 'is_group' in plugin_to_save:
        del plugin_to_save['is_group']

    plugin_to_save.setdefault('name', '')
    plugin_to_save.setdefault('displayName', plugin_to_save.get('name', ''))
    plugin_to_save.setdefault('description', '')
    plugin_to_save.setdefault('metadata', {})
    plugin_to_save.setdefault('additionalFields', {})

    for field in PLUGIN_STORAGE_MANAGED_FIELDS:
        if field == 'id':
            continue
        plugin_to_save.pop(field, None)
    for field in ('execution_status', 'is_legacy', 'legacy_source', 'legacy_locator', 'runtime_user_id'):
        plugin_to_save.pop(field, None)

    plugin_to_save.setdefault('endpoint', '')
    _apply_plugin_runtime_defaults(plugin_to_save)
    plugin_type = plugin_to_save['type']
    action_type_error = _action_type_save_error(plugin_to_save, WORKSPACE_IDENTITY_SCOPE_GLOBAL, existing)
    if action_type_error:
        raise WorkspaceAuthoringValidation(action_type_error)
    allowed_types = discover_plugin_types(include_legacy=existing is not None)
    if allowed_types is not None and plugin_type not in allowed_types:
        return None, (jsonify({'error': 'This action type is not available.'}), 400)
    if plugin_type in M365_PLUGIN_TYPES:
        return None, (jsonify({'error': MANAGED_M365_ACTION_MESSAGE}), 400)
    try:
        _validate_action_identity_for_scope(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_GLOBAL,
            WORKSPACE_IDENTITY_SCOPE_GLOBAL,
        )
    except (ValueError, LookupError, PermissionError):
        return None, (jsonify({'error': 'Action identity configuration is invalid.'}), 400)

    if 'auth' not in plugin_to_save:
        plugin_to_save['auth'] = {'type': 'identity'}
    elif not isinstance(plugin_to_save['auth'], dict):
        plugin_to_save['auth'] = {'type': 'identity'}
    elif 'type' not in plugin_to_save['auth']:
        plugin_to_save['auth']['type'] = 'identity'

    validation_error = validate_editor_action_manifest(plugin_to_save)
    if validation_error:
        return None, (jsonify({'error': f'Plugin validation failed: {validation_error}'}), 400)
    is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(plugin_to_save, plugin_type)
    if not is_valid:
        return None, (jsonify({'error': f'Plugin validation failed: {"; ".join(validation_errors)}'}), 400)
    try:
        validate_mcp_tool_pinning_for_save(plugin_to_save, existing)
    except ValueError:
        return None, (jsonify({'error': 'Discover and approve MCP tools before saving this action.'}), 400)

    try:
        _enforce_mcp_destination_policy(
            plugin_to_save,
            WORKSPACE_IDENTITY_SCOPE_GLOBAL,
            WORKSPACE_IDENTITY_SCOPE_GLOBAL,
            operation='global_action_save',
            user_id=user_id,
        )
    except PermissionError:
        return None, (jsonify({'error': 'MCP destination is not allowed by governance policy.'}), 403)
    except ValueError:
        return None, (jsonify({'error': 'MCP destination configuration is invalid.'}), 400)

    return plugin_to_save, None


def _save_personal_action_or_error(user_id, plugin_to_save, legacy_locator=None):
    """Persist one personal action, mapping the storage failures onto HTTP responses."""
    try:
        if legacy_locator:
            return reconfigure_legacy_personal_action(user_id, legacy_locator, plugin_to_save), None
        return save_personal_action(user_id, plugin_to_save), None
    except McpConfigurationError as exc:
        return None, _handle_mcp_configuration_error(exc)
    except LegacyActionCreationError:
        return None, (jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400)
    except (LegacyActionConflictError, LegacyActionSourceUpdateError) as exc:
        return None, _handle_legacy_action_error(exc)
    except (ValueError, LookupError) as exc:
        debug_print(f"Validation error saving personal action for user {user_id}: {exc}")
        return None, (jsonify({'error': ACTION_VALIDATION_ERROR_MESSAGE}), 400)
    except PermissionError as exc:
        debug_print(f"Governance denied saving personal action for user {user_id}: {exc}")
        return None, (jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403)
    except RuntimeError as exc:
        debug_print(f"Key Vault error saving personal action for user {user_id}: {exc}")
        return None, (jsonify({'error': ACTION_KEY_VAULT_ERROR_MESSAGE}), 500)
    except Exception as exc:
        debug_print(f"Error saving personal action for user {user_id}: {exc}")
        return None, (jsonify({'error': 'Failed to save plugin'}), 500)


def _create_personal_action(user_id, payload):
    """Create one personal action from an object body."""
    name = str(payload.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Action name is required.'}), 400

    global_plugin_names = set(
        p['name'].lower() for p in get_global_actions() if 'name' in p
    )
    if name.lower() in global_plugin_names:
        return jsonify({'error': f"'{name}' is the name of a global action."}), 409

    if get_personal_action(user_id, name, return_type=SecretReturnType.NAME):
        return jsonify({'error': f"An action named '{name}' already exists."}), 409

    plugin_to_save, error = _prepare_personal_action_payload(user_id, payload)
    if error:
        return error

    saved, error = _save_personal_action_or_error(user_id, plugin_to_save)
    if error:
        return error

    saved = saved or plugin_to_save
    log_action_creation(
        user_id=user_id,
        action_id=saved.get('id', ''),
        action_name=saved.get('name', ''),
        action_type=saved.get('type', ''),
        scope='personal',
    )
    log_event("User plugin created", extra={"user_id": user_id, "plugin_name": saved.get('name', '')})
    return jsonify(saved), 201


@bpap.route('/api/user/plugins/<action_id>', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_user_plugin(action_id):
    """Return one personal action, addressed by id or by name."""
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        return personal_editor_response('actions', user_id, _prepare_personal_action_for_editor, action_id)
    try:
        if action_id.startswith(LEGACY_ACTION_PREFIX):
            action = get_legacy_personal_action(user_id, action_id)
        else:
            action = get_personal_action(user_id, action_id, return_type=SecretReturnType.NAME)
    except PermissionError:
        return jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403
    if not action:
        return jsonify({'error': 'Plugin not found.'}), 404
    action['is_global'] = False
    return jsonify(action), 200


@bpap.route('/api/user/plugins/<action_id>', methods=['PATCH'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required("allow_user_plugins")
def update_user_plugin(action_id):
    """Apply a partial update to one personal action.

    Only the supplied keys change. The whole-collection POST cannot express this: a client
    that does not know about a field has to send it back verbatim or lose it.
    """
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        return personal_editor_response('actions', user_id, _prepare_personal_action_for_editor, action_id)
    updates = request.get_json(silent=True)
    if not isinstance(updates, dict):
        return jsonify({'error': 'Action payload must be an object.'}), 400

    legacy_locator = action_id if action_id.startswith(LEGACY_ACTION_PREFIX) else None
    try:
        if legacy_locator:
            existing = get_legacy_personal_action(user_id, legacy_locator)
        else:
            existing = get_personal_action(user_id, action_id, return_type=SecretReturnType.NAME)
    except PermissionError:
        return jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403
    if not existing:
        return jsonify({'error': 'Plugin not found.'}), 404

    merged = dict(existing)
    merged.update(updates)
    # The stored document is keyed on id, so it is carried over rather than taken from the
    # body; that keeps a rename from orphaning the existing record.
    merged['id'] = existing.get('id')

    plugin_to_save, error = _prepare_personal_action_payload(
        user_id, merged, existing=existing, submitted=updates,
    )
    if error:
        return error

    saved, error = _save_personal_action_or_error(user_id, plugin_to_save, legacy_locator)
    if error:
        return error

    saved = saved or plugin_to_save
    log_action_update(
        user_id=user_id,
        action_id=saved.get('id', ''),
        action_name=saved.get('name', ''),
        action_type=saved.get('type', ''),
        scope='personal',
    )
    log_event("User plugin updated", extra={"user_id": user_id, "plugin_name": saved.get('name', '')})
    return jsonify(saved), 200


@bpap.route('/api/user/plugins', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required("allow_user_plugins")
def set_user_plugins():
    """Create one action, or replace the whole collection.

    An object body creates a single action and is the supported form. An array body
    replaces every personal action at once; it is retained because the classic interface
    still saves that way, but it is deprecated -- concurrent editors overwrite each other,
    and an omitted element is an unintended delete.
    """
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        return personal_editor_response('actions', user_id, _prepare_personal_action_for_editor)
    payload = request.get_json(silent=True)

    if isinstance(payload, dict):
        return _create_personal_action(user_id, payload)

    if not isinstance(payload, list):
        raise McpConfigurationError("Actions must be provided as an object or a list.")
    plugins = payload
    
    # Get global plugin names (case-insensitive)
    global_plugins = get_global_actions()
    global_plugin_names = set(p['name'].lower() for p in global_plugins if 'name' in p)
    
    # Get current personal actions to determine what to delete
    current_actions = get_personal_actions(user_id, return_type=SecretReturnType.NAME)
    current_action_names = set(action['name'] for action in current_actions)
    current_action_ids = {action.get('id') for action in current_actions if action.get('id')}
    current_actions_by_id = {action['id']: action for action in current_actions if action.get('id')}
    legacy_actions = {action['id']: action for action in list_legacy_personal_actions(user_id)}
    global_actions_by_id = {action['id']: action for action in global_plugins if action.get('id')}
    
    # Filter out plugins whose name matches a global plugin name
    filtered_plugins = []
    legacy_replacements = {}
    new_plugin_names = set()
    new_plugin_ids = set()
    submitted_ids = set()
    
    for plugin in plugins:
        if not isinstance(plugin, dict):
            raise McpConfigurationError("Each action must be an object.")
        submitted_id = plugin.get('id')
        if submitted_id is not None:
            if not isinstance(submitted_id, str):
                raise McpConfigurationError("Action identifiers must be strings.")
            if submitted_id and submitted_id in submitted_ids:
                raise McpConfigurationError("Each action identifier must occur only once.")
            submitted_ids.add(submitted_id)
        legacy_action = None
        if isinstance(submitted_id, str) and submitted_id.startswith(LEGACY_ACTION_PREFIX):
            legacy_action = legacy_actions.get(submitted_id)
            if legacy_action is None:
                raise LegacyActionConflictError()
            if plugin == legacy_action:
                continue
        if is_retired_mcp_stdio(plugin):
            existing_action = current_actions_by_id.get(submitted_id)
            if existing_action is not None:
                original = get_personal_action_record(user_id, submitted_id)
                if is_unchanged_retired_action(plugin, original, 'personal', user_id):
                    continue
            global_action = global_actions_by_id.get(submitted_id)
            if global_action is not None and plugin == global_action:
                continue
            raise McpStdioRemovedError()
        if plugin.get('is_global') and submitted_id not in current_actions_by_id and any(
            stored.get('id') == submitted_id
            and stored.get('name') == plugin.get('name')
            and stored.get('type') == plugin.get('type')
            for stored in global_plugins
        ):
            continue
        metadata = plugin.get('metadata') if isinstance(plugin.get('metadata'), dict) else {}
        if is_legacy_msgraph_type(plugin.get('type') or metadata.get('type')):
            existing = None
            if submitted_id:
                try:
                    existing = cosmos_personal_actions_container.read_item(item=submitted_id, partition_key=user_id)
                except azure_cosmos.exceptions.CosmosResourceNotFoundError:
                    existing = None
            try:
                validate_legacy_action_update(plugin, existing, 'user_id', user_id)
            except LegacyActionCreationError:
                return jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400
        if (
            plugin.get('name', '').lower() in global_plugin_names
            and submitted_id not in current_actions_by_id
            and legacy_action is None
        ):
            continue  # Skip global plugins
        existing_action = (current_actions_by_id.get(submitted_id) if submitted_id else None) or legacy_action
        if existing_action is None and not submitted_id:
            matches = [action for action in current_actions if action.get('name') == plugin.get('name')]
            if len(matches) > 1:
                return jsonify({'error': 'Select an action ID before updating a duplicate name.'}), 400
            existing_action = matches[0] if matches else None
        plugin_to_save, error = _prepare_personal_action_payload(user_id, plugin, existing=existing_action)
        if error:
            return error

        if legacy_action is not None:
            prepare_legacy_personal_action_reconfiguration(user_id, submitted_id, plugin_to_save)
        filtered_plugins.append(plugin_to_save)
        if legacy_action is not None:
            legacy_replacements[submitted_id] = plugin_to_save
        new_plugin_names.add(plugin_to_save['name'])
        if plugin_to_save.get('id'):
            new_plugin_ids.add(plugin_to_save['id'])
    
    # Save each plugin to the personal_actions container
    plugins_to_delete = []
    try:
        for plugin in filtered_plugins:
            if plugin.get('id') in legacy_replacements:
                reconfigure_legacy_personal_action(user_id, plugin['id'], plugin)
            else:
                save_personal_action(user_id, plugin)
        
        # Delete any plugins that are no longer in the list
        for action in current_actions:
            if is_retired_mcp_stdio(action):
                continue
            action_id = action.get('id')
            action_name = action.get('name')
            if action_id and action_id in new_plugin_ids:
                continue
            if action_name in new_plugin_names:
                continue
            plugins_to_delete.append(action)

        for action in plugins_to_delete:
            delete_personal_action(user_id, action.get('id') or action.get('name'))
            
    except LegacyActionCreationError:
        return jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400
    except (LegacyActionConflictError, LegacyActionSourceUpdateError) as exc:
        return _handle_legacy_action_error(exc)
    except ValueError as e:
        debug_print(f"Validation error saving personal actions for user {user_id}: {e}")
        return jsonify({'error': ACTION_VALIDATION_ERROR_MESSAGE}), 400
    except PermissionError as e:
        debug_print(f"Governance denied saving personal actions for user {user_id}: {e}")
        return jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403
    except RuntimeError as e:
        debug_print(f"Key Vault error saving personal actions for user {user_id}: {e}")
        return jsonify({'error': ACTION_KEY_VAULT_ERROR_MESSAGE}), 500
    except Exception as e:
        debug_print(f"Error saving personal actions for user {user_id}: {e}")
        return jsonify({'error': 'Failed to save plugins'}), 500

    # Log individual action activities
    for plugin in filtered_plugins:
        p_name = plugin.get('name', '')
        p_id = plugin.get('id', '')
        p_type = plugin.get('type', '')
        if (p_id and p_id in current_action_ids) or p_name in current_action_names:
            log_action_update(user_id=user_id, action_id=p_id, action_name=p_name, action_type=p_type, scope='personal')
        else:
            log_action_creation(user_id=user_id, action_id=p_id, action_name=p_name, action_type=p_type, scope='personal')
    for action in plugins_to_delete:
        action_id = action.get('id', '')
        action_name = action.get('name', '')
        log_action_deletion(user_id=user_id, action_id=action_id, action_name=action_name, scope='personal')

    log_event("User plugins updated", extra={"user_id": user_id, "plugins_count": len(filtered_plugins)})
    return jsonify({'success': True})

@bpap.route('/api/user/plugins/<action_id>', methods=['DELETE'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def delete_user_plugin(action_id):
    """Delete one personal action, addressed by id or by name.

    Deliberately not gated on ``allow_user_plugins``. Creating and editing are, but removing
    an action only reduces what a user has configured, and gating it would strand existing
    actions with no way to clean them up after an administrator turns the capability off.
    Governance is still enforced, inside ``delete_personal_action``.
    """
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        return personal_editor_response('actions', user_id, _prepare_personal_action_for_editor, action_id)

    # Try to delete from personal_actions container
    try:
        if action_id.startswith(LEGACY_ACTION_PREFIX):
            deleted = delete_legacy_personal_action(user_id, action_id)
        else:
            deleted = delete_personal_action(user_id, action_id)
    except PermissionError:
        return jsonify({'error': 'You are not authorized to delete this action.'}), 403
    
    if not deleted:
        return jsonify({'error': 'Plugin not found.'}), 404
    
    log_action_deletion(user_id=user_id, action_id=action_id, action_name=action_id, scope='personal')
    log_event("User plugin deleted", extra={"user_id": user_id, "plugin_name": action_id})
    return jsonify({'success': True})


@bpap.route('/api/actions/assist', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def assist_action_editor():
    """Ask AI for the action editor: propose edits to the caller's unsaved action draft.

    Nothing is saved, and secret fields are never sent to or set by the assistant.
    """
    settings = get_settings()
    user_id = get_current_user_id()
    if not is_action_assistant_enabled(settings):
        return editor_assist_error_response(EditorAssistError('action_assistant_disabled'), user_id=user_id)

    def authorize(scope, group_id):
        if scope == 'global':
            if not is_session_admin(session.get('user')):
                raise EditorAssistError('scope_forbidden')
        elif scope == 'group':
            authorize_group_editor_scope(
                user_id, group_id,
                write_roles=group_action_write_roles(settings),
                available=group_actions_available(user_id, settings),
            )
        elif not settings.get('allow_user_plugins', False):
            raise EditorAssistError('scope_forbidden')

    return handle_editor_assist_request(
        kind='action',
        user_id=user_id,
        settings=settings,
        authorize=authorize,
        client_factory=lambda: _resolve_agent_instruction_client(settings),
    )


# === GROUP ACTION ENDPOINTS ===

@bpap.route('/api/group/plugins', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def get_group_actions_route():
    user_id = get_current_user_id()
    try:
        active_group = resolve_delegation_group_scope(user_id, request.args.get('group_id'))
        role = assert_group_role(
            user_id,
            active_group,
            allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
        )
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to list group actions.'}), 403

    actions = get_governed_group_actions(active_group, user_id, return_type=SecretReturnType.TRIGGER)

    settings = get_settings()
    merge_global = bool(settings.get('merge_global_semantic_kernel_with_workspace', False)) if settings else False

    if merge_global:
        global_actions = filter_governed_global_actions_for_user(
            user_id,
            get_global_actions(return_type=SecretReturnType.TRIGGER),
        )
        merged_actions = _merge_group_and_global_actions(actions, global_actions)
    else:
        merged_actions = [_normalize_group_action(action) for action in actions]
        merged_actions.sort(key=lambda item: (item.get('displayName') or item.get('display_name') or item.get('name') or '').lower())

    can_manage = bool(group_action_management_operations(
        user_id, find_group_by_id(active_group), role, settings,
    ))
    response = jsonify({'actions': [
        project_shared_record(
            action, 'actions', can_manage=can_manage,
            global_scope=bool(action.get('is_global')),
            group_scope=not bool(action.get('is_global')),
        )
        for action in merged_actions
    ]})
    response.headers['Cache-Control'] = 'no-store'
    return response, 200


@bpap.route('/api/group/plugins/<action_id>', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def get_group_action_route(action_id):
    user_id = get_current_user_id()
    try:
        active_group = resolve_delegation_group_scope(user_id, request.args.get('group_id'))
        role = assert_group_role(
            user_id,
            active_group,
            allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
        )
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to view this group action.'}), 403

    action = get_group_action(active_group, action_id, return_type=SecretReturnType.NAME)
    if not action:
        return jsonify({'error': 'Action not found'}), 404
    try:
        if not is_retired_mcp_stdio(action):
            ensure_action_type_access('governance_group_actions', user_id, resolve_action_type(action), 'group')
    except PermissionError:
        return jsonify({'error': 'You are not authorized to view this group action.'}), 403
    settings = get_settings()
    can_manage = bool(group_action_management_operations(
        user_id, find_group_by_id(active_group), role, settings,
    ))
    try:
        if can_manage:
            action = read_group_editor_record('actions', user_id, active_group, action['id'], settings)
        response = jsonify(project_shared_record(action, 'actions', can_manage=can_manage, group_scope=True))
    except Exception as exc:
        return editor_error_response(exc)
    response.headers['Cache-Control'] = 'no-store'
    return response, 200


@bpap.route('/api/group/plugins', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def create_group_action_route():
    user_id = get_current_user_id()
    try:
        active_group = resolve_delegation_group_scope(user_id, request.args.get('group_id'))
        app_settings = get_settings()
        allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
        role = assert_group_role(user_id, active_group, allowed_roles=allowed_roles)
        group = find_group_by_id(active_group)
        if not group or 'create' not in group_action_management_operations(user_id, group, role, app_settings):
            raise PermissionError('Group action management is unavailable.')
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to create this group action.'}), 403

    try:
        payload = request.get_json(silent=True)
        if isinstance(payload, dict) and payload.get('is_global'):
            raise WorkspaceAuthoringValidation('Global actions are managed centrally.')
        saved = apply_group_action_write(
            user_id, active_group, None, legacy_editor_write_body(payload, None, 'actions'),
            _prepare_group_action_payload, app_settings,
        )
    except Exception as exc:
        return editor_error_response(exc)

    log_action_creation(user_id=user_id, action_id=saved.get('id', ''), action_name=saved.get('name', ''), action_type=saved.get('type', ''), scope='group', group_id=active_group)
    response = jsonify(project_shared_record(saved, 'actions', can_manage=True, group_scope=True))
    response.headers['Cache-Control'] = 'no-store'
    return response, 201


@bpap.route('/api/group/plugins/<action_id>', methods=['PATCH'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def update_group_action_route(action_id):
    user_id = get_current_user_id()
    try:
        active_group = resolve_delegation_group_scope(user_id, request.args.get('group_id'))
        app_settings = get_settings()
        allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
        role = assert_group_role(user_id, active_group, allowed_roles=allowed_roles)
        group = find_group_by_id(active_group)
        if not group or 'edit' not in group_action_management_operations(user_id, group, role, app_settings):
            raise PermissionError('Group action management is unavailable.')
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to update this group action.'}), 403

    existing = get_group_action(active_group, action_id, return_type=SecretReturnType.NAME)
    if not existing:
        return jsonify({'error': 'Action not found'}), 404

    try:
        existing = read_group_editor_record('actions', user_id, active_group, existing['id'], app_settings)
        updates = request.get_json(silent=True)
        if isinstance(updates, dict) and updates.get('is_global'):
            raise WorkspaceAuthoringValidation('Global actions are managed centrally.')
        saved = apply_group_action_write(
            user_id, active_group, existing, legacy_editor_write_body(updates, existing, 'actions'),
            _prepare_group_action_payload, app_settings,
        )
    except Exception as exc:
        return editor_error_response(exc)

    log_action_update(user_id=user_id, action_id=action_id, action_name=saved.get('name', ''), action_type=saved.get('type', ''), scope='group', group_id=active_group)
    response = jsonify(project_shared_record(saved, 'actions', can_manage=True, group_scope=True))
    response.headers['Cache-Control'] = 'no-store'
    return response, 200


@bpap.route('/api/group/plugins/<action_id>', methods=['DELETE'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def delete_group_action_route(action_id):
    user_id = get_current_user_id()
    try:
        active_group = resolve_delegation_group_scope(user_id, request.args.get('group_id'))
        app_settings = get_settings()
        allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
        assert_group_role(user_id, active_group, allowed_roles=allowed_roles)
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to delete this group action.'}), 403

    try:
        existing = get_group_action(active_group, action_id, return_type=SecretReturnType.NAME)
        if existing and not is_retired_mcp_stdio(existing):
            ensure_action_type_access('governance_group_actions', user_id, resolve_action_type(existing), 'group')
        removed = delete_group_action(active_group, action_id)
    except PermissionError as exc:
        return jsonify({'error': str(exc)}), 403
    except Exception as exc:
        debug_print('Failed to delete group action %s: %s', action_id, exc)
        return jsonify({'error': 'Unable to delete action'}), 500

    if not removed:
        return jsonify({'error': 'Action not found'}), 404
    log_action_deletion(user_id=user_id, action_id=action_id, action_name=action_id, scope='group', group_id=active_group)
    return jsonify({'message': 'Action deleted'}), 200

@bpap.route('/api/user/plugins/types', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_user_plugin_types():
    user_id = get_current_user_id()
    if request.args.get('view') == 'editor':
        try:
            ensure_editor_access('actions', user_id, get_settings(), operation='read')
            discovered = get_plugin_types(
                allowed_type_filter=lambda action_type: is_action_type_access_allowed(
                    'governance_user_actions', user_id, action_type, 'personal',
                ),
                m365_scope='workspace',
            )
            response = jsonify(build_action_editor_types(discovered.get_json()))
            response.headers['Cache-Control'] = 'no-store'
            return response
        except Exception as exc:
            return editor_error_response(exc)
    return get_plugin_types(
        allowed_type_filter=lambda action_type: is_action_type_access_allowed(
            'governance_user_actions',
            user_id,
            action_type,
            'personal',
        ),
        m365_scope='workspace',
    )


@bpap.route('/api/group/plugins/types', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
@enabled_required('enable_group_workspaces')
def get_group_plugin_types():
    user_id = get_current_user_id()
    try:
        active_group = require_active_group(user_id)
        app_settings = get_settings()
        allowed_roles = ("Owner",) if app_settings.get('require_owner_for_group_agent_management') else ("Owner", "Admin")
        assert_group_role(user_id, active_group, allowed_roles=allowed_roles)
    except ValueError:
        return jsonify({'error': 'Group action scope is invalid.'}), 400
    except LookupError:
        return jsonify({'error': 'The selected group context was not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You are not authorized to list group action types.'}), 403

    return get_plugin_types(
        allowed_type_filter=lambda action_type: is_action_type_access_allowed(
            'governance_group_actions',
            user_id,
            action_type,
            'group',
        ),
        m365_scope='workspace',
    )


# === ADMIN PLUGINS ENDPOINTS ===

# GET: Return current core plugin toggle values
@bpap.route('/api/admin/plugins/settings', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def get_core_plugin_settings():
    settings = get_settings()
    return jsonify({
        'enable_time_plugin': bool(settings.get('enable_time_plugin', True)),
        'enable_http_plugin': bool(settings.get('enable_http_plugin', True)),
        'enable_wait_plugin': bool(settings.get('enable_wait_plugin', True)),
        'enable_math_plugin': bool(settings.get('enable_math_plugin', True)),
        'enable_text_plugin': bool(settings.get('enable_text_plugin', True)),
        'enable_default_embedding_model_plugin': bool(settings.get('enable_default_embedding_model_plugin', True)),
        'enable_fact_memory_plugin': bool(settings.get('enable_fact_memory_plugin', True)),
        'enable_tabular_processing_plugin': is_tabular_processing_enabled(settings),
        'enable_enhanced_citations': bool(settings.get('enable_enhanced_citations', False)),
        'enable_semantic_kernel': bool(settings.get('enable_semantic_kernel', False)),
        'allow_user_plugins': bool(settings.get('allow_user_plugins', True)),
        'allow_group_plugins': bool(settings.get('allow_group_plugins', True)),
    })

# POST: Update core plugin toggle values
@bpap.route('/api/admin/plugins/settings', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def update_core_plugin_settings():
    data = request.get_json(force=True)
    # Plugin settings payloads can carry secrets, so only their size is logged.
    log_event(
        "[PLUGINS] Received plugin settings update request.",
        extra={"field_count": len(data) if isinstance(data, dict) else 0},
    )
    # Validate input
    expected_keys = [
        'enable_time_plugin',
        'enable_http_plugin',
        'enable_wait_plugin',
        'enable_math_plugin',
        'enable_text_plugin',
        'enable_default_embedding_model_plugin',
        'allow_user_plugins',
        'allow_group_plugins'
    ]
    # Fact memory moved to Chat > Chat Experience and is saved by the admin settings form.
    # It stays accepted here so older clients do not 400, but it is never written from this
    # endpoint -- otherwise a client that omits it would silently disable fact memory.
    deprecated_optional_keys = ['enable_tabular_processing_plugin', 'enable_fact_memory_plugin']
    updates = {}
    # Check for unexpected keys in the data payload
    for key in data:
        if key not in expected_keys and key not in deprecated_optional_keys:
            return jsonify({'error': f"Unexpected field: {key}"}), 400

    # Validate required fields and their types
    for key in expected_keys:
        if key not in data:
            return jsonify({'error': f"Missing required field: {key}"}), 400
        if not isinstance(data[key], bool):
            return jsonify({'error': f"Field '{key}' must be a boolean."}), 400
        updates[key] = data[key]
    for key in deprecated_optional_keys:
        if key in data and not isinstance(data[key], bool):
            return jsonify({'error': f"Field '{key}' must be a boolean."}), 400
    logging.info("Validated plugin settings: %s", updates)
    # Update settings
    success = update_settings(updates)
    if success:
        # --- HOT RELOAD TRIGGER ---
        setattr(builtins, "kernel_reload_needed", True)
        return jsonify({'success': True, 'updated': updates}), 200
    else:
        return jsonify({'error': 'Failed to update settings.'}), 500

@bpap.route('/api/admin/plugins', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def list_plugins():
    try:
        plugins = get_global_actions(include_disabled=True)
        log_event("List plugins", extra={"action": "list", "user": str(getattr(request, 'user', 'unknown'))})
        return jsonify(plugins)
    except Exception as e:
        log_event(f"Error listing plugins: {e}", level=logging.ERROR)
        return jsonify({'error': 'Failed to list plugins.'}), 500


@bpap.route('/api/admin/plugins/<plugin_name>/enabled', methods=['PATCH'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def set_plugin_enabled(plugin_name):
    try:
        data = request.get_json(silent=True) or {}
        if 'is_enabled' not in data or not isinstance(data.get('is_enabled'), bool):
            return jsonify({'error': 'Field "is_enabled" must be a boolean.'}), 400

        is_enabled = data.get('is_enabled')
        plugins = get_global_actions(include_disabled=True)
        plugin_to_update = next((plugin for plugin in plugins if plugin.get('name') == plugin_name), None)
        if plugin_to_update is None:
            log_event("Toggle plugin enabled failed: not found", level=logging.WARNING, extra={"action": "toggle-enabled", "plugin_name": plugin_name})
            return jsonify({'error': 'Plugin not found.'}), 404
        if is_retired_mcp_stdio(plugin_to_update):
            return _handle_mcp_configuration_error(McpStdioRemovedError())

        result = update_global_action_enabled(
            plugin_to_update.get('id'),
            is_enabled,
            user_id=str(get_current_user_id())
        )
        if not result:
            return jsonify({'error': 'Failed to update action enabled state.'}), 500

        log_action_update(
            user_id=str(get_current_user_id()),
            action_id=plugin_to_update.get('id', ''),
            action_name=plugin_name,
            action_type=plugin_to_update.get('type', ''),
            scope='global'
        )
        log_event(
            "Plugin enabled state updated",
            extra={
                "action": "toggle-enabled",
                "plugin_name": plugin_name,
                "plugin_id": plugin_to_update.get('id', ''),
                "is_enabled": is_enabled,
                "user": str(get_current_user_id())
            }
        )
        setattr(builtins, "kernel_reload_needed", True)
        return jsonify({'success': True})
    except Exception as e:
        log_event(f"Error updating plugin enabled state: {e}", level=logging.ERROR)
        return jsonify({'error': 'Failed to update action enabled state.'}), 500

@bpap.route('/api/admin/plugins', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def add_plugin():
    try:
        plugins = get_global_actions(include_disabled=True)
        new_plugin = request.get_json(silent=True) or {}
        if not isinstance(new_plugin, dict):
            raise McpConfigurationError("Action configuration must be an object.")
        if is_legacy_msgraph_type(resolve_action_type(new_plugin)):
            return jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400
        governance_policy_payload = new_plugin.pop('governance_policy', None) if isinstance(new_plugin, dict) else None
        _apply_plugin_runtime_defaults(new_plugin)
        action_type_error = _action_type_save_error(new_plugin, WORKSPACE_IDENTITY_SCOPE_GLOBAL)
        if action_type_error:
            return jsonify({'error': action_type_error}), 400
        new_plugin = apply_plugin_validation_defaults(new_plugin)
        
        # Strict validation with dynamic allowed types
        allowed_types = discover_plugin_types()
        validation_error = validate_plugin(new_plugin)
        if validation_error:
            log_event("Add plugin failed: validation error", level=logging.WARNING, extra={"action": "add", "plugin": _redact_plugin_for_logging(new_plugin), "error": validation_error})
            return jsonify({'error': validation_error}), 400
        
        if allowed_types is not None and new_plugin.get('type') not in allowed_types:
            return jsonify({'error': f"Invalid plugin type: {new_plugin.get('type')}"}), 400
        if new_plugin.get('type') in M365_PLUGIN_TYPES:
            return jsonify({'error': MANAGED_M365_ACTION_MESSAGE}), 400
        
        # Enhanced manifest validation using health checker
        plugin_type = new_plugin.get('type', '')
        is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(new_plugin, plugin_type)
        if not is_valid:
            log_event("Add plugin failed: manifest validation error", level=logging.WARNING, 
                     extra={"action": "add", "plugin": _redact_plugin_for_logging(new_plugin), "errors": validation_errors})
            return jsonify({'error': f"Manifest validation failed: {'; '.join(validation_errors)}"}), 400

        try:
            _enforce_mcp_destination_policy(
                new_plugin,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                operation='global_action_add',
                user_id=str(get_current_user_id() or ''),
            )
        except McpDestinationPolicyError:
            return jsonify({'error': 'MCP destination is not allowed by governance policy.'}), 403
        except ValueError:
            return jsonify({'error': 'MCP destination configuration is invalid.'}), 400
        
        # Merge with schema to ensure all required fields are present
        schema_dir = os.path.join(current_app.root_path, 'static', 'json', 'schemas')
        merged = get_merged_plugin_settings(new_plugin.get('type'), new_plugin, schema_dir)
        new_plugin['metadata'] = merged.get('metadata', new_plugin.get('metadata', {}))
        new_plugin['additionalFields'] = merged.get('additionalFields', new_plugin.get('additionalFields', {}))

        try:
            _validate_action_identity_for_scope(
                new_plugin,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
            )
        except (ValueError, LookupError, PermissionError) as exc:
            return jsonify({'error': str(exc)}), 400
        
        # Prevent duplicate names (case-insensitive)
        if any(p['name'].lower() == new_plugin['name'].lower() for p in plugins):
            log_event("Add plugin failed: duplicate name", level=logging.WARNING, extra={"action": "add", "plugin": _redact_plugin_for_logging(new_plugin)})
            return jsonify({'error': 'Plugin with this name already exists.'}), 400
        
        # Assign a unique ID
        plugin_id = str(uuid.uuid4())
        new_plugin['id'] = plugin_id
        
        # Save to global actions container
        save_global_action(new_plugin, user_id=str(get_current_user_id()))

        if isinstance(governance_policy_payload, dict):
            upsert_item_policy(
                entity_type='global_action',
                item_id=plugin_id,
                payload=governance_policy_payload,
                actor_user_id=str(get_current_user_id() or ''),
                actor_email=str((session.get('user') or {}).get('email') or ''),
            )
        
        log_action_creation(user_id=str(get_current_user_id()), action_id=plugin_id, action_name=new_plugin.get('name', ''), action_type=new_plugin.get('type', ''), scope='global')
        log_event("Plugin added", extra={"action": "add", "plugin": _redact_plugin_for_logging(new_plugin), "user": str(get_current_user_id())})
        
        # --- HOT RELOAD TRIGGER ---
        setattr(builtins, "kernel_reload_needed", True)
        return jsonify({'success': True})
    except McpConfigurationError as exc:
        return _handle_mcp_configuration_error(exc)
    except (ValueError, LookupError) as e:
        log_event(f"Validation error adding plugin: {e}", level=logging.WARNING)
        return jsonify({'error': PLUGIN_VALIDATION_ERROR_MESSAGE}), 400
    except PermissionError:
        return jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403
    except RuntimeError as e:
        log_event(f"Key Vault error adding plugin: {e}", level=logging.ERROR)
        return jsonify({'error': PLUGIN_KEY_VAULT_ERROR_MESSAGE}), 500
    except Exception as e:
        log_event(f"Error adding plugin: {e}", level=logging.ERROR)
        return jsonify({'error': 'Failed to add plugin.'}), 500

@bpap.route('/api/admin/plugins/<plugin_name>', methods=['PUT'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def edit_plugin(plugin_name):
    try:
        plugins = get_global_actions(include_disabled=True)
        updated_plugin = request.get_json(silent=True) or {}
        if not isinstance(updated_plugin, dict):
            raise McpConfigurationError("Action configuration must be an object.")
        requested_id = updated_plugin.get('id')
        if is_legacy_msgraph_type(resolve_action_type(updated_plugin)):
            existing = None
            if requested_id:
                try:
                    existing = cosmos_global_actions_container.read_item(item=requested_id, partition_key=requested_id)
                except azure_cosmos.exceptions.CosmosResourceNotFoundError:
                    # An absent exact ID must not be recovered through a name lookup.
                    pass
            try:
                validate_legacy_action_update(updated_plugin, existing)
            except LegacyActionCreationError:
                return jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400
            if existing.get('name') != plugin_name:
                return jsonify({'error': 'Action not found.'}), 404
        governance_policy_payload = updated_plugin.pop('governance_policy', None) if isinstance(updated_plugin, dict) else None
        _apply_plugin_runtime_defaults(updated_plugin)
        action_type_error = _action_type_save_error(
            updated_plugin, WORKSPACE_IDENTITY_SCOPE_GLOBAL, existing,
        )
        if action_type_error:
            return jsonify({'error': action_type_error}), 400
        updated_plugin = apply_plugin_validation_defaults(updated_plugin)
        
        # Strict validation with dynamic allowed types
        allowed_types = discover_plugin_types(include_legacy=True)
        validation_error = validate_plugin(updated_plugin)
        if validation_error:
            log_event("Edit plugin failed: validation error", level=logging.WARNING, extra={"action": "edit", "plugin": _redact_plugin_for_logging(updated_plugin), "error": validation_error})
            return jsonify({'error': validation_error}), 400
        
        if allowed_types is not None and updated_plugin.get('type') not in allowed_types:
            return jsonify({'error': f"Invalid plugin type: {updated_plugin.get('type')}"}), 400
        if updated_plugin.get('type') in M365_PLUGIN_TYPES:
            return jsonify({'error': MANAGED_M365_ACTION_MESSAGE}), 400
        
        # Enhanced manifest validation using health checker
        plugin_type = updated_plugin.get('type', '')
        is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(updated_plugin, plugin_type)
        if not is_valid:
            log_event("Edit plugin failed: manifest validation error", level=logging.WARNING, 
                     extra={"action": "edit", "plugin": _redact_plugin_for_logging(updated_plugin), "errors": validation_errors})
            return jsonify({'error': f"Manifest validation failed: {'; '.join(validation_errors)}"}), 400

        try:
            _enforce_mcp_destination_policy(
                updated_plugin,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                operation='global_action_edit',
                user_id=str(get_current_user_id() or ''),
            )
        except McpDestinationPolicyError:
            return jsonify({'error': 'MCP destination is not allowed by governance policy.'}), 403
        except ValueError:
            return jsonify({'error': 'MCP destination configuration is invalid.'}), 400
        
        # Merge with schema to ensure all required fields are present
        schema_dir = os.path.join(current_app.root_path, 'static', 'json', 'schemas')
        merged = get_merged_plugin_settings(updated_plugin.get('type'), updated_plugin, schema_dir)
        updated_plugin['metadata'] = merged.get('metadata', updated_plugin.get('metadata', {}))
        updated_plugin['additionalFields'] = merged.get('additionalFields', updated_plugin.get('additionalFields', {}))

        try:
            _validate_action_identity_for_scope(
                updated_plugin,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
                WORKSPACE_IDENTITY_SCOPE_GLOBAL,
            )
        except (ValueError, LookupError, PermissionError) as exc:
            return jsonify({'error': str(exc)}), 400
        
        # Find the plugin by name and update it
        found_plugin = None
        for p in plugins:
            if p['name'] == plugin_name:
                found_plugin = p
                break
        
        if found_plugin:
            validate_action_connection_update(found_plugin, updated_plugin, updated_plugin)
            if is_legacy_msgraph_type(updated_plugin.get('type')) and requested_id != found_plugin.get('id'):
                return jsonify({'error': LEGACY_ACTION_CREATION_MESSAGE}), 400
            duplicate_name = updated_plugin.get('name', '').lower()
            if duplicate_name and any(
                p.get('name', '').lower() == duplicate_name and p.get('id') != found_plugin.get('id')
                for p in plugins
            ):
                log_event("Edit plugin failed: duplicate name", level=logging.WARNING, extra={"action": "edit", "plugin": _redact_plugin_for_logging(updated_plugin)})
                return jsonify({'error': 'Plugin with this name already exists.'}), 400

            # Preserve the existing ID if it exists
            if 'id' in found_plugin:
                updated_plugin['id'] = found_plugin['id']
            else:
                updated_plugin['id'] = str(uuid.uuid4())
            
            save_global_action(updated_plugin, user_id=str(get_current_user_id()))

            if isinstance(governance_policy_payload, dict):
                upsert_item_policy(
                    entity_type='global_action',
                    item_id=str(updated_plugin.get('id') or ''),
                    payload=governance_policy_payload,
                    actor_user_id=str(get_current_user_id() or ''),
                    actor_email=str((session.get('user') or {}).get('email') or ''),
                )
            
            log_action_update(user_id=str(get_current_user_id()), action_id=updated_plugin.get('id', ''), action_name=plugin_name, action_type=updated_plugin.get('type', ''), scope='global')
            log_event("Plugin edited", extra={"action": "edit", "plugin": _redact_plugin_for_logging(updated_plugin), "user": str(get_current_user_id())})
            # --- HOT RELOAD TRIGGER ---
            setattr(builtins, "kernel_reload_needed", True)
            return jsonify({'success': True})
        
        log_event("Edit plugin failed: not found", level=logging.WARNING, extra={"action": "edit", "plugin_name": plugin_name})
        return jsonify({'error': 'Plugin not found.'}), 404
    except McpConfigurationError as exc:
        return _handle_mcp_configuration_error(exc)
    except (ValueError, LookupError) as e:
        log_event(f"Validation error editing plugin: {e}", level=logging.WARNING)
        return jsonify({'error': PLUGIN_VALIDATION_ERROR_MESSAGE}), 400
    except PermissionError:
        return jsonify({'error': ACTION_PERMISSION_ERROR_MESSAGE}), 403
    except RuntimeError as e:
        log_event(f"Key Vault error editing plugin: {e}", level=logging.ERROR)
        return jsonify({'error': PLUGIN_KEY_VAULT_ERROR_MESSAGE}), 500
    except Exception as e:
        log_event(f"Error editing plugin: {e}", level=logging.ERROR)
        return jsonify({'error': 'Failed to edit plugin.'}), 500

@bpap.route('/api/admin/plugins/types', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def get_admin_plugin_types():
    return get_plugin_types(m365_scope='global')

@bpap.route('/api/admin/plugins/<plugin_name>', methods=['DELETE'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def delete_plugin(plugin_name):
    try:
        plugins = get_global_actions(include_disabled=True)
        
        # Find the plugin by name
        plugin_to_delete = None
        for p in plugins:
            if p['name'] == plugin_name:
                plugin_to_delete = p
                break
        
        if plugin_to_delete is None:
            log_event("Delete plugin failed: not found", level=logging.WARNING, extra={"action": "delete", "plugin_name": plugin_name})
            return jsonify({'error': 'Plugin not found.'}), 404
        
        # Delete from container if it has an ID
        if 'id' in plugin_to_delete:
            delete_global_action(plugin_to_delete['id'])
        
        log_action_deletion(user_id=str(get_current_user_id()), action_id=plugin_to_delete.get('id', ''), action_name=plugin_name, action_type=plugin_to_delete.get('type', ''), scope='global')
        log_event("Plugin deleted", extra={"action": "delete", "plugin_name": plugin_name, "user": str(get_current_user_id())})
        # --- HOT RELOAD TRIGGER ---
        setattr(builtins, "kernel_reload_needed", True)
        return jsonify({'success': True})
    except Exception as e:
        log_event(f"Error deleting plugin: {e}", level=logging.ERROR)
        return jsonify({'error': 'Failed to delete plugin.'}), 500
    

# === PLUGIN SETTINGS MERGE ENDPOINT ===
@bpap.route('/api/plugins/<plugin_type>/merge_settings', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def merge_plugin_settings(plugin_type):
    """
    Accepts current settings (JSON body), merges with schema defaults, returns merged settings.
    """
    # Accepts: { ...current settings... }
    current_settings = request.get_json(force=True)
    # Path to schemas
    schema_dir = os.path.join(current_app.root_path, 'static', 'json', 'schemas')
    merged = get_merged_plugin_settings(plugin_type, current_settings, schema_dir)
    return jsonify(merged)


@bpap.route('/api/plugins/<plugin_type>/auth-types', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_plugin_auth_types(plugin_type):
    """
    Returns allowed auth types for a plugin type. Uses definition file if present,
    otherwise falls back to AuthType enum in plugin.schema.json.
    """
    schema_dir = os.path.join(current_app.root_path, 'static', 'json', 'schemas')
    safe_type = normalize_plugin_definition_type(plugin_type)

    definition_path = os.path.join(schema_dir, f'{safe_type}.definition.json')

    # Resolved through the same helper the save paths enforce, so the modal cannot offer an
    # auth type the backend will later reject.
    allowed_auth_types = sorted(get_allowed_auth_types_for_plugin_type(plugin_type))
    source = "definition" if os.path.exists(definition_path) else "schema"

    result = {
        "allowedAuthTypes": allowed_auth_types,
        "source": source
    }
    if safe_type in M365_PLUGIN_TYPES:
        result['m365'] = get_m365_action_definition(safe_type)
        result['defaults'] = get_m365_default_config(safe_type)['additionalFields']
    return jsonify(result)


@bpap.route('/api/plugins/mcp/presets', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_mcp_server_presets():
    """Return validated MCP server presets for action modal configuration."""
    return jsonify(build_mcp_server_presets_response())


@bpap.route('/api/plugins/mcp/preconfigurations', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def get_mcp_server_preconfigurations():
    """Return validated MCP server preconfigurations for action modal configuration."""
    action_scope = request.args.get('scope') or 'personal'
    user_id = str(get_current_user_id() or '').strip()
    try:
        scope_type, scope_id = _resolve_action_identity_context({'action_scope': action_scope}, None, user_id)
    except PermissionError:
        return jsonify({'error': 'You are not authorized to list MCP server preconfigurations.'}), 403
    except (ValueError, LookupError):
        return jsonify({'error': 'MCP preconfiguration scope is invalid.'}), 400

    return jsonify(build_mcp_server_preconfigurations_response(
        action_scope=scope_type,
        scope_id=scope_id,
        user_id=user_id,
        settings=get_settings(),
    ))


@bpap.route('/api/plugins/mcp/discover', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def discover_mcp_tools():
    """Discover tools from an MCP server using a transient action manifest."""
    user_id = get_current_user_id()
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({'error': 'Invalid MCP discovery payload.'}), 400

    mcp_operation_id = str(uuid.uuid4())
    started_at = time.perf_counter()
    discovery_manifest = {}
    scope_type = ""
    scope_id = ""
    log_event(
        "[MCP_DISCOVERY] Started",
        extra=_build_mcp_discovery_log_context(
            mcp_operation_id,
            user_id,
            started_at=started_at,
            extra={
                "payload_key_count": len(payload.keys()),
                "plugin_context_present": isinstance(payload.get('plugin_context'), dict),
            },
        ),
        level=logging.INFO,
    )

    try:
        existing_plugin = _load_existing_plugin_for_test(payload.get('plugin_context'), user_id, requested_group_id=payload.get('group_id'))
        scope_type, scope_id = _authorize_action_test_scope(
            payload, existing_plugin, user_id, MCP_PLUGIN_TYPE,
        )
        if payload.get('clear_secret_paths'):
            existing_plugin = clear_editor_test_secrets(existing_plugin, payload['clear_secret_paths'])
        origin = _action_test_origin(existing_plugin, scope_type, scope_id)
        plugin_scope_value, plugin_scope = _action_origin_secret_context(origin)

        discovery_manifest = dict(payload)
        discovery_manifest['mcp_operation_id'] = mcp_operation_id
        discovery_manifest.pop('runtime_user_id', None)
        discovery_manifest.pop('id', None)
        if origin.action_id:
            discovery_manifest['id'] = origin.action_id
        discovery_manifest['type'] = MCP_PLUGIN_TYPE
        discovery_manifest.setdefault('name', 'mcp_discovery')
        discovery_manifest.setdefault('displayName', 'MCP Discovery')
        discovery_manifest.setdefault('description', 'Transient MCP discovery manifest')
        discovery_manifest.setdefault('metadata', {})
        discovery_manifest.setdefault('additionalFields', {})
        _apply_plugin_runtime_defaults(discovery_manifest)
        submitted_manifest = deepcopy(discovery_manifest)
        discovery_manifest = ScopedActionManifest(discovery_manifest, origin)
        _enforce_mcp_destination_policy(
            discovery_manifest,
            scope_type,
            scope_id,
            operation='mcp_discovery_prepare',
            user_id=user_id,
            mcp_operation_id=mcp_operation_id,
        )

        auth = discovery_manifest.get('auth') if isinstance(discovery_manifest.get('auth'), dict) else {}
        existing_auth = existing_plugin.get('auth') if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('auth'), dict) else {}
        if auth.get('type') != 'NoAuth':
            if auth.get('key') in ('', None, ui_trigger_word, "***REDACTED***") and existing_auth.get('key'):
                auth['key'] = existing_auth.get('key')
            if auth.get('identity') in ('', None) and existing_auth.get('identity'):
                auth['identity'] = existing_auth.get('identity')
        discovery_manifest['auth'] = auth

        if discovery_manifest.get('identity_id'):
            discovery_manifest = hydrate_action_identity_reference(
                discovery_manifest,
                scope_type,
                scope_id,
                return_type=SecretReturnType.VALUE,
            )
            discovery_manifest = ScopedActionManifest(discovery_manifest, origin)
        else:
            auth = discovery_manifest.get('auth') if isinstance(discovery_manifest.get('auth'), dict) else {}
            if auth.get('key'):
                auth['key'] = _resolve_secret_value_for_action_test(
                    auth.get('key'),
                    'auth.key',
                    'MCP',
                    plugin_scope_value,
                    plugin_scope,
                    ACTION_AUTH_SECRET_SOURCES,
                    stored_value=existing_auth.get('key'),
                )
            discovery_manifest['auth'] = auth

        _hydrate_mcp_custom_headers_for_test(discovery_manifest, existing_plugin, plugin_scope_value, plugin_scope)
        validate_action_connection_update(existing_plugin, discovery_manifest, submitted_manifest)

        is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(discovery_manifest, MCP_PLUGIN_TYPE)
        if not is_valid:
            log_event(
                "[MCP_DISCOVERY] Failed",
                extra=_build_mcp_discovery_log_context(
                    mcp_operation_id,
                    user_id,
                    discovery_manifest,
                    scope_type,
                    scope_id,
                    started_at,
                    {
                        "category": "validation",
                        "http_status": 400,
                        "failure_stage": "manifest_validation",
                        "validation_error_count": len(validation_errors or []),
                    },
                ),
                level=logging.WARNING,
            )
            return jsonify({
                'success': False,
                'error': 'MCP discovery manifest is invalid.',
                'errors': validation_errors,
                'mcp_operation_id': mcp_operation_id,
            }), 400

        _enforce_mcp_destination_policy(
            discovery_manifest,
            scope_type,
            scope_id,
            operation='mcp_tool_discovery',
            user_id=user_id,
            mcp_operation_id=mcp_operation_id,
        )

        probe_result = asyncio.run(McpPluginFactory.probe_server_from_config(discovery_manifest, origin=origin))
        tools = probe_result.get('tools', []) if isinstance(probe_result, dict) else []
        prompts = probe_result.get('prompts', []) if isinstance(probe_result, dict) else []
        fingerprints = probe_result.get('fingerprints') if isinstance(probe_result, dict) else None
        if not fingerprints:
            fingerprints = build_mcp_tool_fingerprints(tools, prompts)
        log_event(
            "[MCP_DISCOVERY] Completed",
            extra=_build_mcp_discovery_log_context(
                mcp_operation_id,
                user_id,
                discovery_manifest,
                scope_type,
                scope_id,
                started_at,
                {
                    "http_status": 200,
                    "status": "success",
                    "tool_count": len(tools),
                    "warning_count": len(probe_result.get('warnings', [])) if isinstance(probe_result, dict) else 0,
                },
            ),
            level=logging.INFO,
        )
        return jsonify({
            'success': True,
            'mcp_operation_id': mcp_operation_id,
            'tool_count': len(tools),
            'tools': tools,
            'prompt_count': len(prompts),
            'prompts': prompts,
            'fingerprints': fingerprints,
            'capabilities': probe_result.get('capabilities', {}) if isinstance(probe_result, dict) else {},
            'warnings': probe_result.get('warnings', []) if isinstance(probe_result, dict) else [],
            'transport': probe_result.get('transport') if isinstance(probe_result, dict) else None,
            'auth_method': probe_result.get('auth_method') if isinstance(probe_result, dict) else None,
        })
    except PermissionError as exc:
        category = "destination_policy" if isinstance(exc, McpDestinationPolicyError) else "authorization"
        log_event(
            "[MCP_DISCOVERY] Failed",
            extra=_build_mcp_discovery_log_context(
                mcp_operation_id,
                user_id,
                discovery_manifest,
                scope_type,
                scope_id,
                started_at,
                {
                    "category": category,
                    "http_status": 403,
                    "failure_stage": category,
                },
            ),
            level=logging.WARNING,
        )
        return jsonify({
            'error': 'MCP destination is not allowed by governance policy.',
            'mcp_operation_id': mcp_operation_id,
        }), 403
    except McpConfigurationError as exc:
        log_event(
            "[MCP_DISCOVERY] Configuration rejected",
            extra={"error_type": exc.code, "mcp_operation_id": mcp_operation_id},
            level=logging.WARNING,
        )
        return jsonify({
            'success': False,
            'error': exc.public_message,
            'error_type': exc.code,
            'mcp_operation_id': mcp_operation_id,
        }), 400
    except WorkspaceAuthoringValidation as exc:
        log_event(
            "[MCP_DISCOVERY] Configuration rejected",
            extra={
                "error_type": "invalid_editor_configuration",
                "failure_stage": "request_preparation",
                "mcp_operation_id": mcp_operation_id,
            },
            level=logging.WARNING,
        )
        return jsonify({
            'success': False,
            'error': exc.public_message,
            'error_type': 'invalid_editor_configuration',
            'details': {'stage': 'request_preparation'},
            'mcp_operation_id': mcp_operation_id,
        }), 400
    except (LookupError, ValueError) as exc:
        log_event(
            "[MCP_DISCOVERY] Failed",
            extra=_build_mcp_discovery_log_context(
                mcp_operation_id,
                user_id,
                discovery_manifest,
                scope_type,
                scope_id,
                started_at,
                {
                    "category": "validation",
                    "http_status": 400,
                    "failure_stage": type(exc).__name__,
                },
            ),
            level=logging.WARNING,
        )
        return jsonify({
            'error': 'MCP discovery request is invalid.',
            'mcp_operation_id': mcp_operation_id,
        }), 400
    except McpRuntimeError as exc:
        http_status = get_mcp_error_http_status(exc.category)
        log_event(
            "[MCP_DISCOVERY] Failed",
            extra=_build_mcp_discovery_log_context(
                mcp_operation_id,
                user_id,
                discovery_manifest,
                scope_type,
                scope_id,
                started_at,
                {
                    "category": exc.category,
                    "operation": exc.operation,
                    "retryable": exc.retryable,
                    "http_status": http_status,
                    "failure_stage": "mcp_runtime",
                },
            ),
            level=logging.WARNING,
        )
        return jsonify({
            'success': False,
            'mcp_operation_id': mcp_operation_id,
            'error': 'MCP discovery failed.',
            'error_type': exc.category,
            'operation': exc.operation,
        }), http_status
    except Exception as exc:
        log_event(
            "[MCP_DISCOVERY] Failed unexpectedly",
            extra=_build_mcp_discovery_log_context(
                mcp_operation_id,
                user_id,
                discovery_manifest,
                scope_type,
                scope_id,
                started_at,
                {
                    "category": "unexpected",
                    "http_status": 500,
                    "failure_stage": type(exc).__name__,
                },
            ),
            level=logging.ERROR,
        )
        return jsonify({'error': 'Failed to discover MCP tools.', 'mcp_operation_id': mcp_operation_id}), 500

##########################################################################################################
# Dynamic Plugin Metadata Endpoint

bpdp = Blueprint('dynamic_plugins', __name__)
bpdp.before_request(admin_required_blueprint())

@bpdp.route('/api/admin/plugins/dynamic', methods=['GET'])
@swagger_route(security=get_auth_security())
@login_required
@admin_required
def list_dynamic_plugins():
    """
    Returns metadata for all available plugin types (not registrations).
    """
    plugins = get_all_plugin_metadata()
    return jsonify(plugins)

# Helper functions for group/global action merging
def _normalize_group_action(action: dict) -> dict:
    normalized = dict(action)
    normalized['is_global'] = False
    normalized['is_group'] = True
    normalized.setdefault('scope', 'group')
    return normalized


def _normalize_global_action(action: dict) -> dict:
    normalized = dict(action)
    normalized['is_global'] = True
    normalized['is_group'] = False
    normalized.setdefault('scope', 'global')
    return normalized


def _merge_group_and_global_actions(group_actions, global_actions):
    normalized_actions = []
    seen_names = set()

    for action in group_actions:
        normalized = _normalize_group_action(action)
        action_name = (normalized.get('name') or '').lower()
        if action_name:
            seen_names.add(action_name)
        normalized_actions.append(normalized)

    for action in global_actions:
        normalized = _normalize_global_action(action)
        action_name = (normalized.get('name') or '').lower()
        if action_name and action_name in seen_names:
            continue
        normalized_actions.append(normalized)

    normalized_actions.sort(key=lambda item: (item.get('displayName') or item.get('display_name') or item.get('name') or '').lower())
    return normalized_actions


@bpap.route('/api/plugins/test-sql-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_sql_connection():
    """Test a SQL database connection using provided configuration."""
    context = SqlConnectionContext("sql_connection_test")

    def reject_configuration(message, status=400):
        log_event(
            '[SQL_CONNECTION] SQL connection check configuration was rejected.',
            level=logging.WARNING,
            extra={**context.log_properties(), 'failure_code': 'sql_configuration_rejected'},
        )
        return jsonify({
            'success': False, 'error': message,
            'details': {'diagnostic_reference': context.reference},
        }), status

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return reject_configuration('SQL test configuration must be an object.')
    if 'auth' in data and not isinstance(data['auth'], dict):
        return reject_configuration('Authentication must be an object.')
    editor_call = _is_personal_editor_test_request(data) and ('auth' in data or 'additionalFields' in data)
    user_id = get_current_user_id()

    try:
        context.stage = "identity_resolution"
        existing_plugin = _load_existing_plugin_for_sql_test(data.get('existing_plugin'), user_id, requested_group_id=data.get('group_id'))
        sql_type = data.get('type') or (existing_plugin or {}).get('type') or 'sql_query'
        if sql_type not in {'sql_query', 'sql_schema'}:
            raise PermissionError("The selected SQL action type is invalid.")
        _authorize_action_test_scope(data, existing_plugin, user_id, sql_type)
        if data.get('clear_secret_paths'):
            existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
        if editor_call:
            data = _prepare_editor_sql_test_data(data, existing_plugin, user_id)
    except PermissionError:
        return reject_configuration('You cannot use the selected SQL action or identity.', 403)
    except LookupError:
        return reject_configuration('The selected SQL action or identity is unavailable.', 404)
    except ValueError as exc:
        if editor_call:
            message = exc.public_message if isinstance(exc, WorkspaceAuthoringValidation) else 'Invalid SQL connection configuration or identity.'
            return reject_configuration(message)
        return reject_configuration('Invalid SQL connection configuration or identity.')

    context.stage = "configuration"
    database_type = (data.get('database_type') or 'sqlserver').lower()
    connection_method = data.get('connection_method', 'parameters')
    connection_string = data.get('connection_string', '')
    server = data.get('server', '')
    database = data.get('database', '')
    port = data.get('port', '')
    driver = data.get('driver', '')
    username = data.get('username', '')
    password = data.get('password', '')
    auth_type = data.get('auth_type', 'username_password')
    managed_identity_client_id = data.get('managed_identity_client_id')
    try:
        timeout = min(int(data.get('timeout', 10)), 15)  # Cap at 15 seconds for test
    except (TypeError, ValueError):
        return reject_configuration('SQL timeout must be an integer.')

    existing_additional_fields = {}
    if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('additionalFields'), dict):
        existing_additional_fields = existing_plugin['additionalFields']

    if connection_string in (ui_trigger_word, "***REDACTED***"):
        connection_string = existing_additional_fields.get('connection_string', '')
    if password in (ui_trigger_word, "***REDACTED***"):
        password = existing_additional_fields.get('password', '')

    try:
        context.stage = "identity_resolution"
        identity_manifest = None if editor_call else _hydrate_sql_test_identity(data, existing_plugin, user_id)
    except PermissionError:
        return reject_configuration('You cannot use the selected SQL action or identity.', 403)
    except LookupError:
        return reject_configuration('The selected SQL action or identity is unavailable.', 404)
    except ValueError:
        return reject_configuration('A stored SQL credential could not be resolved.')

    context.stage = "configuration"
    if identity_manifest:
        identity_additional_fields = identity_manifest.get('additionalFields') or {}
        identity_auth = identity_manifest.get('auth') or {}
        auth_type = identity_additional_fields.get('auth_type') or identity_additional_fields.get('identity_auth_type') or auth_type
        connection_string = identity_additional_fields.get('connection_string') or connection_string
        username = identity_additional_fields.get('username') or username
        password = identity_additional_fields.get('password') or password
        if identity_auth.get('type') == 'connection_string' or auth_type == 'connection_string':
            auth_type = 'connection_string_only'
            connection_method = 'connection_string'
        elif identity_auth.get('type') == 'identity' and identity_auth.get('identity') == 'managed_identity':
            auth_type = 'managed_identity'
        elif identity_auth.get('type') == 'user':
            auth_type = 'username_password'
        managed_identity_client_id = identity_additional_fields.get('managed_identity_client_id', '')

    if database_type in ('sqlserver', 'azure_sql', 'azuresql'):
        effective_auth = identity_manifest.get('auth') if identity_manifest else data.get('auth')
        auth_type = resolve_sql_auth_type(auth_type, effective_auth, database_type=database_type)
        if auth_type == 'managed_identity' and not (connection_method == 'connection_string' and connection_string):
            username = ''
            password = ''

    unresolved_fields = []
    if connection_string in (ui_trigger_word, "***REDACTED***"):
        unresolved_fields.append('connection string')
    if password in (ui_trigger_word, "***REDACTED***"):
        unresolved_fields.append('password')
    if unresolved_fields:
        field_list = ', '.join(unresolved_fields)
        return reject_configuration(f"Stored SQL secret could not be resolved for testing. Re-enter the {field_list}.")

    plugin_scope_value, plugin_scope = _resolve_plugin_secret_context(existing_plugin, user_id)

    try:
        connection_string = _resolve_secret_value_for_sql_test(
            connection_string,
            'connection_string',
            scope_value=plugin_scope_value,
            scope=plugin_scope,
            stored_value=existing_additional_fields.get('connection_string'),
        )
        password = _resolve_secret_value_for_sql_test(
            password,
            'password',
            scope_value=plugin_scope_value,
            scope=plugin_scope,
            stored_value=existing_additional_fields.get('password'),
        )
    except ValueError:
        return reject_configuration('A stored SQL credential could not be resolved.')

    if (
        editor_call and auth_type == 'username_password' and database_type != 'sqlite'
        and not (connection_method == 'connection_string' and connection_string)
        and (not username or not password)
    ):
        return reject_configuration('SQL username and password are required for this authentication mode.')

    # Map azure_sql to sqlserver
    if database_type in ('azure_sql', 'azuresql'):
        database_type = 'sqlserver'

    context.configure(
        database_type,
        connection_string_used=bool(connection_method == 'connection_string' and connection_string),
        auth_type=auth_type,
        username_password=bool(username and password) if database_type != 'sqlserver'
        else bool(auth_type == 'username_password' and username and password),
        identity_selected=bool(data.get('identity_id')), environ=os.environ,
    )
    context.stage = "driver_import"
    try:
        if database_type == 'sqlserver':
            import pyodbc
            if connection_method == 'connection_string' and connection_string:
                conn = connect_with_sql_server_odbc_fallback(
                    pyodbc.connect,
                    connection_string,
                    connect_kwargs={"timeout": timeout},
                    log_source="PluginSqlConnectionTest",
                    diagnostic_context=context, driver_module=pyodbc,
                )
            else:
                context.stage = "configuration"
                if not server or not database:
                    context.stage = "configuration"
                    return reject_configuration('Server and database are required for individual parameters connection.')
                conn_str = build_sql_server_odbc_connection_string(
                    server=server,
                    database=database,
                    driver=driver or DEFAULT_SQL_SERVER_ODBC_DRIVER,
                    port=port,
                    username=username if auth_type == 'username_password' else None,
                    password=password if auth_type == 'username_password' else None,
                    auth_type=auth_type,
                    managed_identity_client_id=managed_identity_client_id,
                )
                conn = connect_with_sql_server_odbc_fallback(
                    pyodbc.connect,
                    conn_str,
                    connect_kwargs={"timeout": timeout},
                    log_source="PluginSqlConnectionTest",
                    diagnostic_context=context, driver_module=pyodbc,
                )
            context.stage = "probe"
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.close()
            conn.close()
            return jsonify({'success': True, 'message': f'Successfully connected to {data.get("database", "database")} on {data.get("server", "server")}.'})

        elif database_type == 'postgresql':
            import psycopg2
            context.stage = "configuration"
            if connection_method == 'connection_string' and connection_string:
                context.stage = "connect"
                context.attempts = 1
                conn = psycopg2.connect(connection_string, connect_timeout=timeout)
            else:
                if not server or not database:
                    context.stage = "configuration"
                    return reject_configuration('Server and database are required.')
                conn_params = {'host': server, 'database': database, 'connect_timeout': timeout}
                if port:
                    conn_params['port'] = int(port)
                if username:
                    conn_params['user'] = username
                if password:
                    conn_params['password'] = password
                context.stage = "connect"
                context.attempts = 1
                conn = psycopg2.connect(**conn_params)
            context.stage = "probe"
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.close()
            conn.close()
            return jsonify({'success': True, 'message': f'Successfully connected to PostgreSQL database {data.get("database", "")}.'})

        elif database_type == 'mysql':
            import pymysql
            context.stage = "configuration"
            if connection_method == 'connection_string' and connection_string:
                # pymysql doesn't natively parse connection strings, so use params
                context.stage = "configuration"
                return reject_configuration('MySQL test connection requires individual parameters, not a connection string.')
            if not server or not database:
                context.stage = "configuration"
                return reject_configuration('Server and database are required.')
            conn_params = {'host': server, 'database': database, 'connect_timeout': timeout}
            if port:
                conn_params['port'] = int(port)
            if username:
                conn_params['user'] = username
            if password:
                conn_params['password'] = password
            context.stage = "connect"
            context.attempts = 1
            conn = pymysql.connect(**conn_params)
            context.stage = "probe"
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.close()
            conn.close()
            return jsonify({'success': True, 'message': f'Successfully connected to MySQL database {data.get("database", "")}.'})

        elif database_type == 'sqlite':
            import sqlite3
            context.stage = "configuration"
            db_path = connection_string or database
            if not db_path:
                context.stage = "configuration"
                return reject_configuration('Database path is required for SQLite.')
            context.stage = "connect"
            context.attempts = 1
            conn = sqlite3.connect(db_path, timeout=timeout)
            context.stage = "probe"
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            cursor.close()
            conn.close()
            return jsonify({'success': True, 'message': f'Successfully connected to SQLite database.'})

        else:
            context.stage = "configuration"
            return reject_configuration('Unsupported SQL database type.')

    except Exception as e:
        diagnostic = classify_sql_connection_error(e, database_type)
        log_event(
            '[SQL_CONNECTION] SQL connection check failed.',
            level=logging.WARNING,
            extra={**diagnostic.log_properties(), **context.log_properties(), 'operation': 'sql_connection_test'},
        )
        return jsonify({
            'success': False, 'error': diagnostic.message, 'error_code': diagnostic.code,
            'details': {'diagnostic_reference': context.reference},
        }), 400


@bpap.route('/api/plugins/test-cosmos-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_cosmos_connection():
    """Test an Azure Cosmos DB for NoSQL connection using managed identity or an account key."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid Cosmos connection test payload.'}), 400
    user_id = get_current_user_id()
    endpoint = (data.get('endpoint') or '').strip()
    database_name = (data.get('database_name') or '').strip()
    container_name = (data.get('container_name') or '').strip()
    auth_type = (data.get('auth_type') or 'identity').strip().lower()
    auth_key = (data.get('auth_key') or '').strip()
    timeout = min(max(int(data.get('timeout', 10)), 1), 30)

    if auth_type == 'managed_identity':
        auth_type = 'identity'

    if not endpoint:
        return jsonify({'success': False, 'error': 'Cosmos DB account endpoint is required.'}), 400
    try:
        # This route builds a Cosmos client directly, so the endpoint is validated here as well
        # as in the action manifest and plugin paths.
        endpoint = validate_azure_cosmos_endpoint(endpoint)
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400
    if not database_name:
        return jsonify({'success': False, 'error': 'Database name is required.'}), 400
    if not container_name:
        return jsonify({'success': False, 'error': 'Container name is required.'}), 400

    try:
        existing_plugin = _load_existing_plugin_for_test(data.get('existing_plugin'), user_id, requested_group_id=data.get('group_id'))
        _authorize_action_test_scope(data, existing_plugin, user_id, 'cosmos_query')
        if data.get('clear_secret_paths'):
            existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
    except PermissionError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 403
    except LookupError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 404
    except ValueError as exc:
        return jsonify({'success': False, 'error': str(exc)}), 400

    existing_auth = {}
    if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('auth'), dict):
        existing_auth = existing_plugin['auth']

    if auth_type == 'key':
        if auth_key in (ui_trigger_word, "***REDACTED***"):
            auth_key = existing_auth.get('key', '')

        if auth_key in (ui_trigger_word, "***REDACTED***"):
            return jsonify({'success': False, 'error': 'Stored Cosmos DB account key could not be resolved for testing. Re-enter the account key.'}), 400

        try:
            plugin_scope_value, plugin_scope = _resolve_plugin_secret_context(existing_plugin, user_id)
            auth_key = _resolve_secret_value_for_action_test(
                auth_key,
                'auth.key',
                'Cosmos DB',
                plugin_scope_value,
                plugin_scope,
                ACTION_AUTH_SECRET_SOURCES,
                stored_value=existing_auth.get('key'),
            )
        except ValueError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 400

        if not auth_key:
            return jsonify({'success': False, 'error': 'Account key is required when using key authentication.'}), 400
    elif auth_type != 'identity':
        return jsonify({'success': False, 'error': "Cosmos DB auth_type must be either 'identity' or 'key'."}), 400

    try:
        headers = {}

        def capture_response_headers(response_headers, _):
            headers.clear()
            headers.update(response_headers)

        client = azure_cosmos.CosmosClient(
            endpoint,
            credential=DefaultAzureCredential() if auth_type == 'identity' else auth_key,
            timeout=timeout,
            connection_timeout=timeout,
        )
        database_client = client.get_database_client(database_name)
        database_client.read()
        container_client = database_client.get_container_client(container_name)
        container_client.read()
        list(
            container_client.query_items(
                query='SELECT TOP 1 VALUE c.id FROM c',
                enable_cross_partition_query=True,
                max_item_count=1,
                response_hook=capture_response_headers,
            )
        )

        log_event(
            '[PLUGINS] Cosmos connection test succeeded',
            extra={
                'user_id': user_id,
                'endpoint': endpoint,
                'database_name': database_name,
                'cosmos_container_name': container_name,
                'auth_type': auth_type,
                'request_charge': headers.get('x-ms-request-charge'),
            },
            level=logging.INFO,
        )
        return jsonify({
            'success': True,
            'message': f'Successfully connected to Cosmos DB container {container_name} in database {database_name}.'
        })
    except CosmosHttpResponseError as exc:
        status_code = getattr(exc, 'status_code', None)
        if status_code in (401, 403):
            if auth_type == 'key':
                error_msg = 'Account key authentication failed. Verify the Cosmos DB account key and confirm key-based access is enabled for this account.'
            else:
                error_msg = 'Managed identity authentication or authorization failed. Ensure the application identity has Azure Cosmos DB built-in data reader access.'
            status = 403
        elif status_code == 404:
            error_msg = 'The configured database or container was not found at the specified account endpoint.'
            status = 404
        else:
            error_msg = f'Cosmos DB connection failed: {str(exc)}'
            status = 400

        log_event(
            f'[PLUGINS] Cosmos connection test failed: {exc}',
            extra={
                'user_id': user_id,
                'endpoint': endpoint,
                'database_name': database_name,
                'cosmos_container_name': container_name,
                'auth_type': auth_type,
                'status_code': status_code,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({'success': False, 'error': error_msg}), status
    except Exception as exc:
        log_event(
            f'[PLUGINS] Cosmos connection test failed unexpectedly: {exc}',
            extra={
                'user_id': user_id,
                'endpoint': endpoint,
                'database_name': database_name,
                'cosmos_container_name': container_name,
                'auth_type': auth_type,
            },
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return jsonify({
            'success': False,
            'error': 'Cosmos DB authentication failed or the account could not be reached. Verify the endpoint and the selected authentication settings.'
        }), 400


@bpap.route('/api/plugins/test-yamcs-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_yamcs_connection():
    """Test a Yamcs mission control server connection using the configured credentials."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Yamcs test configuration must be an object.'}), 400
    submitted_data = deepcopy(data)
    user_id = get_current_user_id()
    editor_call = _is_personal_editor_test_request(data) and (
        'auth' in data or 'additionalFields' in data or bool(data.get('identity_id'))
    )
    existing_plugin = None
    if editor_call:
        try:
            existing_plugin = _load_existing_plugin_for_test(data.get('existing_plugin'), user_id, requested_group_id=data.get('group_id'))
            _authorize_action_test_scope(data, existing_plugin, user_id, YAMCS_PLUGIN_TYPE)
            if data.get('clear_secret_paths'):
                existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
            data = _prepare_editor_yamcs_test_data(data, existing_plugin, user_id)
        except PermissionError:
            return jsonify({'success': False, 'error': 'You cannot use the selected Yamcs action or identity.'}), 403
        except LookupError:
            return jsonify({'success': False, 'error': 'The selected Yamcs action or identity is unavailable.'}), 404
        except ValueError:
            return jsonify({'success': False, 'error': 'Invalid Yamcs connection configuration or identity.'}), 400
    server_url = normalize_yamcs_server_url(data.get('server_url') or data.get('endpoint') or '')
    instance = (data.get('instance') or '').strip()
    auth_method = (data.get('auth_method') or YAMCS_AUTH_METHOD_USERNAME_PASSWORD).strip().lower()
    username = (data.get('username') or '').strip()
    auth_key = (data.get('auth_key') or '').strip()
    enable_basic_auth = data.get('enable_basic_auth', False)
    if isinstance(enable_basic_auth, str):
        enable_basic_auth = enable_basic_auth.strip().lower() in {'1', 'true', 'yes', 'on'}
    enable_basic_auth = bool(enable_basic_auth)
    basic_auth_username = (data.get('basic_auth_username') or '').strip()
    basic_auth_password = data.get('basic_auth_password') or ''
    tls_verify = data.get('tls_verify', True)
    if isinstance(tls_verify, str):
        tls_verify = tls_verify.strip().lower() in {'1', 'true', 'yes', 'on'}
    timeout = min(max(int(data.get('timeout', 10) or 10), 1), 30)

    if not server_url:
        return jsonify({'success': False, 'error': 'Yamcs server URL is required.'}), 400
    if not instance:
        return jsonify({'success': False, 'error': 'Yamcs instance is required.'}), 400
    if auth_method not in {
        YAMCS_AUTH_METHOD_USERNAME_PASSWORD,
        YAMCS_AUTH_METHOD_API_KEY,
        YAMCS_AUTH_METHOD_BEARER_TOKEN,
        YAMCS_AUTH_METHOD_NONE,
    }:
        return jsonify({
            'success': False,
            'error': "Yamcs auth_method must be 'username_password', 'api_key', 'bearer_token', or 'none'."
        }), 400
    if enable_basic_auth and yamcs_basic_auth_conflicts_with_auth_method(auth_method):
        return jsonify({'success': False, 'error': YAMCS_BASIC_AUTH_CONFLICT_MESSAGE}), 400

    if not editor_call:
        try:
            existing_plugin = _load_existing_plugin_for_test(data.get('existing_plugin'), user_id, requested_group_id=data.get('group_id'))
            _authorize_action_test_scope(data, existing_plugin, user_id, YAMCS_PLUGIN_TYPE)
            if data.get('clear_secret_paths'):
                existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
        except PermissionError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 403
        except LookupError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 404
        except ValueError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 400

    existing_auth = {}
    if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('auth'), dict):
        existing_auth = existing_plugin['auth']

    if auth_method != YAMCS_AUTH_METHOD_NONE:
        if auth_key in ('', ui_trigger_word, "***REDACTED***"):
            auth_key = existing_auth.get('key', '')
        if auth_key in (ui_trigger_word, "***REDACTED***"):
            return jsonify({
                'success': False,
                'error': 'Stored Yamcs credential could not be resolved for testing. Re-enter the credential.'
            }), 400

        try:
            plugin_scope_value, plugin_scope = _resolve_plugin_secret_context(existing_plugin, user_id)
            auth_key = _resolve_secret_value_for_action_test(
                auth_key,
                'auth.key',
                'Yamcs',
                plugin_scope_value,
                plugin_scope,
                ACTION_AUTH_SECRET_SOURCES,
                stored_value=existing_auth.get('key'),
            )
        except ValueError as exc:
            if editor_call:
                return jsonify({'success': False, 'error': 'The stored Yamcs credential could not be resolved.'}), 400
            return jsonify({'success': False, 'error': str(exc)}), 400

        if not auth_key:
            credential_label = 'password' if auth_method == YAMCS_AUTH_METHOD_USERNAME_PASSWORD else 'credential'
            return jsonify({'success': False, 'error': f'A Yamcs {credential_label} is required for this authentication method.'}), 400

    if auth_method == YAMCS_AUTH_METHOD_USERNAME_PASSWORD:
        if not username:
            username = existing_auth.get('identity', '')
        if not username:
            return jsonify({'success': False, 'error': 'A Yamcs username is required for username/password authentication.'}), 400

    if enable_basic_auth:
        existing_additional_fields = {}
        if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('additionalFields'), dict):
            existing_additional_fields = existing_plugin['additionalFields']

        if not basic_auth_username:
            basic_auth_username = str(existing_additional_fields.get('basic_auth_username') or '').strip()
        if basic_auth_password in ('', ui_trigger_word):
            basic_auth_password = existing_additional_fields.get('basic_auth_password') or ''
        if basic_auth_password == ui_trigger_word:
            return jsonify({
                'success': False,
                'error': 'Stored Yamcs HTTP Basic authentication password could not be resolved for testing. Re-enter the password.'
            }), 400

        try:
            plugin_scope_value, plugin_scope = _resolve_plugin_secret_context(existing_plugin, user_id)
            basic_auth_password = _resolve_secret_value_for_action_test(
                basic_auth_password,
                'additionalFields.basic_auth_password',
                'Yamcs',
                plugin_scope_value,
                plugin_scope,
                ACTION_ADDITIONAL_SECRET_SOURCES,
                stored_value=existing_additional_fields.get('basic_auth_password'),
            )
        except ValueError as exc:
            logging.warning("Failed to resolve Yamcs basic auth password for action test: %s", exc)
            return jsonify({
                'success': False,
                'error': 'Invalid Yamcs authentication configuration.'
            }), 400

        if not basic_auth_username:
            return jsonify({'success': False, 'error': 'A username is required for Yamcs HTTP Basic authentication.'}), 400
        if not basic_auth_password:
            return jsonify({'success': False, 'error': 'A password is required for Yamcs HTTP Basic authentication.'}), 400

    client = None
    try:
        try:
            from yamcs.client import Credentials, YamcsClient
        except ImportError:
            return jsonify({
                'success': False,
                'error': 'Yamcs client library is not installed on the server. Install yamcs-client to use Yamcs actions.'
            }), 400

        if auth_method == YAMCS_AUTH_METHOD_NONE:
            credentials = None
            if enable_basic_auth:
                try:
                    from yamcs.client import BasicAuthCredentials
                except ImportError:
                    return jsonify({
                        'success': False,
                        'error': 'Yamcs HTTP Basic authentication requires yamcs-client 1.8.8 or newer on the server.'
                    }), 400
                credentials = BasicAuthCredentials(basic_auth_username, basic_auth_password)
        elif auth_method == YAMCS_AUTH_METHOD_API_KEY:
            credentials = build_yamcs_api_key_credentials(auth_key)
        elif auth_method == YAMCS_AUTH_METHOD_BEARER_TOKEN:
            credentials = Credentials(access_token=auth_key)
        else:
            credentials = Credentials(username=username, password=auth_key)

        normalize_outbound_url(server_url)
        _validate_flat_http_action_test(
            existing_plugin, YAMCS_PLUGIN_TYPE, server_url,
            {'key': auth_key, 'identity': username} if auth_method != YAMCS_AUTH_METHOD_NONE else {},
            {'server_url': server_url, 'basic_auth_password': basic_auth_password if enable_basic_auth else ''},
            submitted_data,
        )

        def with_request_settings(request_callable):
            def request_with_timeout(*args, **kwargs):
                kwargs.setdefault('timeout', timeout)
                kwargs.setdefault('verify', tls_verify)
                return request_callable(*args, **kwargs)

            return request_with_timeout

        client = YamcsClient(
            server_url,
            credentials=guard_login_credentials(
                wrap_yamcs_login_credentials(credentials, with_request_settings)
            ),
            tls_verify=tls_verify,
            user_agent='SimpleChat',
        )
        session = getattr(getattr(client, 'ctx', None), 'session', None)
        if session is not None:
            guard_requests_session(session)
            if credentials is None:
                session.request = with_request_settings(session.request)

            # API key auth travels in x-api-key, so the Authorization header stays free for
            # a reverse proxy. Unauthenticated Yamcs uses BasicAuthCredentials instead.
            if enable_basic_auth and auth_method == YAMCS_AUTH_METHOD_API_KEY:
                session.headers.update({
                    'Authorization': build_yamcs_basic_auth_header(basic_auth_username, basic_auth_password)
                })

        server_info = client.get_server_info()
        instance_names = [str(getattr(item, 'name', '')) for item in client.list_instances()]
        if instance not in instance_names:
            log_event(
                '[PLUGINS] Yamcs connection test could not find the configured instance',
                extra={
                    'user_id': user_id,
                    'server_url': server_url,
                    'instance': instance,
                    'auth_method': auth_method,
                },
                level=logging.WARNING,
            )
            return jsonify({
                'success': False,
                'error': f"Connected to Yamcs, but instance '{instance}' was not found. Available instances: {', '.join(instance_names) or 'none'}."
            }), 404

        log_event(
            '[PLUGINS] Yamcs connection test succeeded',
            extra={
                'user_id': user_id,
                'server_url': server_url,
                'instance': instance,
                'auth_method': auth_method,
                'instance_count': len(instance_names),
            },
            level=logging.INFO,
        )
        return jsonify({
            'success': True,
            'message': (
                f"Successfully connected to Yamcs {getattr(server_info, 'version', '') or ''} at {server_url}. "
                f"Instance '{instance}' is available ({len(instance_names)} instance(s) total)."
            ).strip()
        })
    except (OutboundDestinationError, WorkspaceAuthoringValidation) as exc:
        return jsonify({'success': False, 'error': exc.public_message}), 400
    except Exception as exc:
        status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
        raw_message = str(exc)
        if status_code in (401, 403) or 'unauthorized' in raw_message.lower() or 'forbidden' in raw_message.lower():
            if enable_basic_auth:
                error_msg = (
                    'Authentication failed. Verify the HTTP Basic authentication username and password '
                    'the reverse proxy expects, and the Yamcs credentials if the server also requires them.'
                )
            else:
                error_msg = 'Yamcs authentication failed. Verify the selected authentication method and credentials.'
            status = 403
        elif status_code == 404:
            error_msg = 'The Yamcs server responded, but the requested resource was not found. Verify the server URL.'
            status = 404
        else:
            error_msg = 'Yamcs connection failed. Verify the server URL, TLS settings, and network access.'
            status = 400

        log_event(
            f'[PLUGINS] Yamcs connection test failed: {exc}',
            extra={
                'user_id': user_id,
                'server_url': server_url,
                'instance': instance,
                'auth_method': auth_method,
                'basic_auth_enabled': enable_basic_auth,
                'status_code': status_code,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({'success': False, 'error': error_msg}), status
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass  # Closing the test client is best effort; the response is already built.


@bpap.route('/api/plugins/test-rocksdb-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_rocksdb_connection():
    """Probe a RocksDB HTTP service and confirm it answers with the expected contract."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid RocksDB connection test payload.'}), 400
    user_id = get_current_user_id()
    auth_scheme = (data.get('auth_scheme') or AUTH_SCHEME_NONE).strip().lower()
    api_key_header = (data.get('api_key_header') or '').strip() or DEFAULT_API_KEY_HEADER
    auth_key = (data.get('auth_key') or '').strip()
    timeout = min(max(int(data.get('timeout', 10) or 10), 1), 30)

    try:
        base_url = normalize_rocksdb_base_url(data.get('base_url') or '')
    except ValueError:
        return jsonify({
            'success': False,
            'error': 'The RocksDB service base URL is invalid. Use an http or https URL that includes a host name.'
        }), 400

    if not base_url:
        return jsonify({'success': False, 'error': 'A RocksDB service base URL is required.'}), 400
    if auth_scheme not in SUPPORTED_AUTH_SCHEMES:
        return jsonify({'success': False, 'error': "Auth scheme must be one of 'none', 'bearer', or 'api_key'."}), 400

    try:
        existing_plugin = _load_existing_plugin_for_test(data.get('existing_plugin'), user_id, requested_group_id=data.get('group_id'))
        _authorize_action_test_scope(data, existing_plugin, user_id, 'rocksdb')
        if data.get('clear_secret_paths'):
            existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
    except PermissionError:
        return jsonify({'success': False, 'error': 'You do not have access to the selected action.'}), 403
    except LookupError:
        return jsonify({'success': False, 'error': 'The selected action could not be found.'}), 404
    except ValueError:
        return jsonify({'success': False, 'error': 'The selected action reference is invalid.'}), 400

    if auth_scheme != AUTH_SCHEME_NONE:
        existing_auth = {}
        if isinstance(existing_plugin, dict) and isinstance(existing_plugin.get('auth'), dict):
            existing_auth = existing_plugin['auth']

        if auth_key in (ui_trigger_word, "***REDACTED***"):
            auth_key = existing_auth.get('key', '')
        if auth_key in (ui_trigger_word, "***REDACTED***"):
            return jsonify({
                'success': False,
                'error': 'The stored RocksDB service token could not be resolved for testing. Re-enter the token.'
            }), 400

        try:
            plugin_scope_value, plugin_scope = _resolve_plugin_secret_context(existing_plugin, user_id)
            auth_key = _resolve_secret_value_for_action_test(
                auth_key,
                'auth.key',
                'RocksDB',
                plugin_scope_value,
                plugin_scope,
                ACTION_AUTH_SECRET_SOURCES,
                stored_value=existing_auth.get('key'),
            )
        except ValueError:
            return jsonify({
                'success': False,
                'error': 'The stored RocksDB service token could not be resolved. Re-enter the token.'
            }), 400

        if not auth_key:
            return jsonify({
                'success': False,
                'error': 'A service token is required when the auth scheme is bearer or api_key.'
            }), 400

    headers = {'Accept': 'application/json'}
    if auth_scheme == AUTH_SCHEME_BEARER:
        headers['Authorization'] = f'Bearer {auth_key}'
    elif auth_scheme == AUTH_SCHEME_API_KEY:
        headers[api_key_header] = auth_key

    try:
        _validate_flat_http_action_test(
            existing_plugin, 'rocksdb', base_url,
            {'key': auth_key} if auth_scheme != AUTH_SCHEME_NONE else {},
            {'base_url': base_url}, data,
        )
        response = guarded_probe_request(
            "GET",
            f'{base_url}/health',
            headers=headers,
            timeout=timeout,
        )

        if response.status_code == 404:
            # Minimal services may not implement /health, so fall back to a single-item scan.
            response = guarded_probe_request(
                "POST",
                f'{base_url}/scan',
                json={'limit': 1},
                headers=headers,
                timeout=timeout,
            )

        if response.status_code in (401, 403):
            return jsonify({
                'success': False,
                'error': 'The RocksDB service rejected the supplied credentials. Verify the auth scheme and token.'
            }), 403

        if response.status_code >= 400:
            return jsonify({
                'success': False,
                'error': f'The RocksDB service returned HTTP {response.status_code}.'
            }), 400

        try:
            response.json()
        except ValueError:
            return jsonify({
                'success': False,
                'error': 'The RocksDB service returned a non-JSON response. Confirm the base URL points at the service API root.'
            }), 400

        log_event(
            '[PLUGINS] RocksDB connection test succeeded',
            extra={'user_id': user_id, 'auth_scheme': auth_scheme, 'status_code': response.status_code},
            level=logging.INFO,
        )
        return jsonify({
            'success': True,
            'message': f'Successfully reached the RocksDB service at {base_url}.'
        })
    except (OutboundDestinationError, WorkspaceAuthoringValidation) as exc:
        return jsonify({'success': False, 'error': exc.public_message}), 400
    except requests.exceptions.SSLError:
        return jsonify({
            'success': False,
            'error': 'TLS verification failed for the RocksDB service. Install the issuing certificate authority in the application trust store.'
        }), 400
    except requests.exceptions.Timeout:
        return jsonify({
            'success': False,
            'error': f'The RocksDB service did not respond within {timeout} seconds.'
        }), 400
    except Exception as exc:
        log_event(
            '[PLUGINS] RocksDB connection test failed',
            extra={
                'user_id': user_id,
                'auth_scheme': auth_scheme,
                'error_type': type(exc).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )
        return jsonify({
            'success': False,
            'error': 'The RocksDB service could not be reached. Verify the base URL and that the service is running.'
        }), 400


def _rehydrate_action_test_secret(current_value, stored_value, plugin_label, field_label):
    """Restore a masked action secret from the stored manifest for a transient test."""
    resolved_value = current_value
    if resolved_value in ('', None, ui_trigger_word, "***REDACTED***") and stored_value:
        resolved_value = stored_value
    if resolved_value in (ui_trigger_word, "***REDACTED***"):
        raise ActionSettingValidation(
            f"The stored {plugin_label} value for '{field_label}' could not be resolved for testing. Re-enter the credential.",
            [field_label],
        )
    return resolved_value


def _prepare_action_test_manifest(data, plugin_type, plugin_label):
    """Build a hydrated, validated transient manifest for an action test-connection route."""
    if not isinstance(data, dict):
        raise ValueError('Invalid action connection test payload.')

    user_id = get_current_user_id()
    existing_plugin = _load_existing_plugin_for_test(data.get('plugin_context'), user_id, requested_group_id=data.get('group_id'))
    scope_type, scope_id = _authorize_action_test_scope(data, existing_plugin, user_id, plugin_type)
    if data.get('clear_secret_paths'):
        existing_plugin = clear_editor_test_secrets(existing_plugin, data['clear_secret_paths'])
    # Secret references are resolved against the loaded action's own Key Vault scope, never
    # against a scope derived from the request body.
    origin = _action_test_origin(existing_plugin, scope_type, scope_id)
    plugin_scope_value, plugin_scope = _action_origin_secret_context(origin)

    default_name = f'{plugin_type}_connection_test'
    manifest = {
        'name': str(data.get('name') or '').strip() or default_name,
        'displayName': str(data.get('displayName') or '').strip() or f'{plugin_label} connection test',
        'description': str(data.get('description') or '').strip() or f'Transient {plugin_label} connection test manifest',
        'type': plugin_type,
        'endpoint': str(data.get('endpoint') or '').strip(),
        'auth': dict(data.get('auth')) if isinstance(data.get('auth'), dict) else {},
        'metadata': dict(data.get('metadata')) if isinstance(data.get('metadata'), dict) else {},
        'additionalFields': dict(data.get('additionalFields')) if isinstance(data.get('additionalFields'), dict) else {},
    }

    identity_id = str(data.get('identity_id') or '').strip()
    if identity_id:
        manifest['identity_id'] = identity_id

    _apply_plugin_runtime_defaults(manifest)
    submitted_manifest = deepcopy(manifest)
    manifest = ScopedActionManifest(manifest, origin)
    if plugin_type == MCP_PLUGIN_TYPE:
        _enforce_mcp_destination_policy(
            manifest,
            scope_type,
            scope_id,
            operation='mcp_connection_test_prepare',
            user_id=user_id,
        )

    existing_auth = {}
    existing_additional_fields = {}
    if isinstance(existing_plugin, dict):
        if isinstance(existing_plugin.get('auth'), dict):
            existing_auth = existing_plugin['auth']
        if isinstance(existing_plugin.get('additionalFields'), dict):
            existing_additional_fields = existing_plugin['additionalFields']

    auth = manifest.get('auth') if isinstance(manifest.get('auth'), dict) else {}
    for auth_field in ACTION_CONNECTION_TEST_AUTH_SECRET_FIELDS:
        # Only rehydrate fields the modal actually collected, so switching an action to a
        # different authentication method never resurrects a credential the user removed.
        if auth_field not in auth:
            continue
        resolved_value = _rehydrate_action_test_secret(
            auth.get(auth_field),
            existing_auth.get(auth_field),
            plugin_label,
            f'auth.{auth_field}',
        )
        if resolved_value not in ('', None):
            auth[auth_field] = resolved_value
    manifest['auth'] = auth

    additional_fields = manifest.get('additionalFields') if isinstance(manifest.get('additionalFields'), dict) else {}
    for additional_field in ACTION_CONNECTION_TEST_ADDITIONAL_SECRET_FIELDS:
        if additional_field not in additional_fields:
            continue
        resolved_value = _rehydrate_action_test_secret(
            additional_fields.get(additional_field),
            existing_additional_fields.get(additional_field),
            plugin_label,
            f'additionalFields.{additional_field}',
        )
        if resolved_value not in ('', None):
            additional_fields[additional_field] = resolved_value

    if plugin_type == 'openapi' and not additional_fields.get('openapi_spec_content'):
        stored_spec_content = existing_additional_fields.get('openapi_spec_content')
        if stored_spec_content:
            additional_fields['openapi_spec_content'] = stored_spec_content
            additional_fields.setdefault(
                'openapi_source_type',
                existing_additional_fields.get('openapi_source_type') or 'content',
            )
    manifest['additionalFields'] = additional_fields

    if plugin_type == MCP_PLUGIN_TYPE:
        _hydrate_mcp_custom_headers_for_test(manifest, existing_plugin, plugin_scope_value, plugin_scope)

    if manifest.get('identity_id'):
        manifest = hydrate_action_identity_reference(
            manifest,
            scope_type,
            scope_id,
            return_type=SecretReturnType.VALUE,
        )
        manifest = ScopedActionManifest(manifest, origin)
    else:
        auth = manifest.get('auth') if isinstance(manifest.get('auth'), dict) else {}
        if auth.get('key'):
            auth['key'] = _resolve_secret_value_for_action_test(
                auth.get('key'),
                'auth.key',
                plugin_label,
                plugin_scope_value,
                plugin_scope,
                ACTION_AUTH_SECRET_SOURCES,
                stored_value=existing_auth.get('key'),
            )
        manifest['auth'] = auth
        additional_fields = manifest.get('additionalFields') if isinstance(manifest.get('additionalFields'), dict) else {}
        if additional_fields.get('private_key_passphrase'):
            additional_fields['private_key_passphrase'] = _resolve_secret_value_for_action_test(
                additional_fields.get('private_key_passphrase'),
                'additionalFields.private_key_passphrase',
                plugin_label,
                plugin_scope_value,
                plugin_scope,
                ACTION_ADDITIONAL_SECRET_SOURCES,
                stored_value=existing_additional_fields.get('private_key_passphrase'),
            )
            manifest['additionalFields'] = additional_fields

    validate_action_connection_update(existing_plugin, manifest, submitted_manifest)
    is_valid, validation_errors = PluginHealthChecker.validate_plugin_manifest(manifest, plugin_type)
    if not is_valid:
        raise ActionSettingValidation.from_errors(
            validation_errors, f'The {plugin_label} action configuration is invalid.',
        )

    return manifest, scope_type, scope_id


def _run_action_connection_test(plugin_type, plugin_label, tester, before_test=None):
    """Prepare a transient manifest, run one action connection test, and jsonify the result."""
    data = request.get_json(silent=True) or {}

    try:
        manifest, scope_type, scope_id = _prepare_action_test_manifest(data, plugin_type, plugin_label)
        if callable(before_test):
            before_test(manifest, scope_type, scope_id)
    except McpConfigurationError as exc:
        return _handle_mcp_configuration_error(exc)
    except PermissionError:
        return jsonify({'success': False, 'error': 'This action connection test is not authorized.'}), 403
    except LookupError:
        return jsonify({'success': False, 'error': 'The requested action was not found.'}), 404
    except WorkspaceAuthoringValidation as exc:
        log_event(
            '[ACTION_TEST] Configuration rejected',
            extra={
                'plugin_type': plugin_type, 'error_type': 'invalid_editor_configuration',
                'failure_stage': 'request_preparation',
                'plugin_context_present': isinstance(data.get('plugin_context'), dict),
            },
            level=logging.WARNING,
        )
        return jsonify({
            'success': False, 'error': exc.public_message,
            'error_type': 'invalid_editor_configuration',
            'details': {'stage': 'request_preparation'},
        }), 400
    except ActionSettingValidation as exc:
        # The paths of the settings to correct, never what was entered in them.
        settings = list(exc.settings)
        log_event(
            '[ACTION_TEST] Configuration rejected',
            extra={
                'plugin_type': plugin_type, 'error_type': 'invalid_configuration',
                'failure_stage': 'request_preparation',
                # Text under this key is kept in the record; a list would be logged as a count.
                'reason': ', '.join(settings) or 'setting_not_identified',
            },
            level=logging.WARNING,
        )
        names = ', '.join(setting.removeprefix('additionalFields.') for setting in settings)
        return jsonify({
            'success': False,
            'error': (
                f'The {plugin_label} connection was not tested. Correct these settings first: {names}.'
                if names else 'Invalid action connection test configuration.'
            ),
            'error_type': 'invalid_configuration',
            'details': {'stage': 'request_preparation', 'settings': settings},
        }), 400
    except ValueError:
        log_event(
            '[ACTION_TEST] Configuration rejected',
            extra={'plugin_type': plugin_type, 'error_type': 'invalid_configuration', 'failure_stage': 'request_preparation'},
            level=logging.WARNING,
        )
        return jsonify({
            'success': False, 'error': 'Invalid action connection test configuration.',
            'error_type': 'invalid_configuration', 'details': {'stage': 'request_preparation'},
        }), 400
    except McpRuntimeError as exc:
        return jsonify({'success': False, 'error': 'MCP operation failed.', 'error_type': exc.category}), get_mcp_error_http_status(exc.category)

    try:
        if plugin_type == MCP_PLUGIN_TYPE:
            result = tester(manifest, origin=get_action_origin(manifest))
        else:
            result = tester(manifest)
    except Exception as exc:
        log_event(
            '[ACTION_TEST] Connection test raised an unexpected error',
            extra={'plugin_type': plugin_type, 'error_type': type(exc).__name__, 'failure_stage': 'connector_test'},
            level=logging.ERROR,
        )
        return jsonify({
            'success': False,
            'error': f'The {plugin_label} connection test failed unexpectedly. Check the action configuration and try again.',
        }), 500

    status_code = int(result.get('status') or (200 if result.get('success') else 400))
    response_payload = {'success': bool(result.get('success'))}
    if result.get('success'):
        response_payload['message'] = result.get('message') or 'Connection successful.'
    else:
        response_payload['error'] = result.get('error') or 'Connection failed.'
    if result.get('details'):
        response_payload['details'] = result['details']
    if result.get('warnings'):
        response_payload['warnings'] = result['warnings']

    return jsonify(response_payload), status_code


@bpap.route('/api/plugins/test-openapi-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_openapi_action_connection():
    """Test an OpenAPI action by parsing its specification and probing the authenticated base URL."""
    return _run_action_connection_test('openapi', 'OpenAPI', test_openapi_connection)


@bpap.route('/api/plugins/test-azure-maps-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_azure_maps_action_connection():
    """Test an Azure Maps action by retrieving a single base road tile."""
    return _run_action_connection_test(AZURE_MAPS_PLUGIN_TYPE, 'Azure Maps', test_azure_maps_connection)


def _require_planetary_computer_test(manifest, scope_type, _scope_id):
    """Refuse a test while the type is off, or of a GeoCatalog outside a global action."""
    message = (
        planetary_computer_scope_error(manifest, scope_type)
        if is_planetary_computer_enabled(get_settings()) else SWITCHED_OFF_MESSAGE
    )
    if message:
        raise WorkspaceAuthoringValidation(message)


@bpap.route('/api/plugins/test-planetary-computer-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_planetary_computer_action_connection():
    """Test a Planetary Computer action by reading its catalog's collection list."""
    return _run_action_connection_test(
        PLANETARY_COMPUTER_PLUGIN_TYPE, PLANETARY_COMPUTER_DISPLAY_NAME, test_planetary_computer_connection,
        before_test=_require_planetary_computer_test,
    )


@bpap.route('/api/plugins/test-blob-storage-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_blob_storage_action_connection():
    """Test a Blob Storage action by reading container properties and listing one blob."""
    return _run_action_connection_test(BLOB_STORAGE_PLUGIN_TYPE, 'Blob Storage', test_blob_storage_connection)


@bpap.route('/api/plugins/test-databricks-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_databricks_action_connection():
    """Test a Databricks action by reading the configured SQL warehouse."""
    return _run_action_connection_test(DATABRICKS_PLUGIN_TYPE, 'Databricks', test_databricks_connection)


@bpap.route('/api/plugins/test-log-analytics-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_log_analytics_action_connection():
    """Test a Log Analytics action by running a trivial KQL query against the workspace."""
    return _run_action_connection_test('log_analytics', 'Log Analytics', test_log_analytics_connection)


@bpap.route('/api/plugins/test-mcp-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_mcp_action_connection():
    """Test an MCP action by initializing a session and listing the server's tools."""
    return _run_action_connection_test(
        MCP_PLUGIN_TYPE,
        'MCP',
        test_mcp_connection,
    )


@bpap.route('/api/plugins/test-snowflake-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_snowflake_action_connection():
    """Test a Snowflake action by opening a session and reading the account version."""
    return _run_action_connection_test(SNOWFLAKE_PLUGIN_TYPE, 'Snowflake', test_snowflake_connection)


@bpap.route('/api/plugins/test-tableau-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_tableau_action_connection():
    """Test a Tableau action by signing in to the configured server and site."""
    return _run_action_connection_test(TABLEAU_PLUGIN_TYPE, 'Tableau', test_tableau_connection)


@bpap.route('/api/plugins/test-microsoft-decision-connection', methods=['POST'])
@swagger_route(security=get_auth_security())
@login_required
@user_required
def test_microsoft_decision_action_connection():
    """Test a Microsoft Decision action without persisting its submitted configuration."""
    return _run_action_connection_test(
        MICROSOFT_DECISION_PLUGIN_TYPE,
        'Microsoft Decision',
        test_microsoft_decision_connection,
    )
