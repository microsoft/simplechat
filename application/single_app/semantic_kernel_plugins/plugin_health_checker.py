# plugin_health_checker.py
"""
Plugin health checking and validation utilities for Semantic Kernel plugins.
Provides comprehensive validation and error reporting for plugin instances.
"""

import logging
import traceback
from typing import Dict, Any, List, Optional, Tuple
from urllib.parse import urlparse
from semantic_kernel_plugins.base_plugin import BasePlugin
from functions_appinsights import log_event
from functions_action_manifest import (
    MCP_STDIO_REMOVED_MESSAGE,
    McpConfigurationError,
    SettingError,
    is_retired_mcp_stdio,
    resolve_action_type,
)
from functions_azure_endpoint_validation import (
    validate_azure_blob_endpoint,
    validate_azure_cosmos_endpoint,
    validate_azure_databricks_endpoint,
    validate_azure_entra_authority_host,
    validate_azure_monitor_query_endpoint,
    validate_azure_queue_endpoint,
)
from functions_azure_maps import (
    AZURE_MAPS_DEFAULT_ENDPOINT,
    AZURE_MAPS_PLUGIN_TYPE,
    AZURE_MAPS_SOURCE_SHARED_SERVER,
    get_azure_maps_source,
    is_azure_maps_endpoint,
    normalize_azure_maps_client_id,
)
from functions_blob_storage_operations import (
    BLOB_STORAGE_PLUGIN_TYPE,
    derive_blob_endpoint_from_connection_string,
)
from functions_databricks_operations import (
    DATABRICKS_CLOUD_AZURE_COMMERCIAL,
    DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE,
    DATABRICKS_PLUGIN_TYPE,
    normalize_databricks_additional_fields,
)
from functions_snowflake_operations import (
    SNOWFLAKE_AUTH_METHOD_KEY_PAIR,
    SNOWFLAKE_AUTH_METHOD_OAUTH,
    SNOWFLAKE_AUTH_METHOD_PASSWORD,
    SNOWFLAKE_DEFAULT_ENDPOINT,
    SNOWFLAKE_PLUGIN_TYPE,
    normalize_snowflake_additional_fields,
)
from functions_tableau_operations import (
    TABLEAU_AUTH_METHOD_PAT,
    TABLEAU_AUTH_METHOD_USERNAME_PASSWORD,
    TABLEAU_DEFAULT_MAX_RESULTS,
    TABLEAU_DEFAULT_PAGE_SIZE,
    TABLEAU_DEFAULT_TIMEOUT,
    TABLEAU_MAX_MAX_RESULTS,
    TABLEAU_MAX_PAGE_SIZE,
    TABLEAU_MAX_TIMEOUT,
    TABLEAU_MIN_MAX_RESULTS,
    TABLEAU_MIN_PAGE_SIZE,
    TABLEAU_MIN_TIMEOUT,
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
    YAMCS_MAX_MAX_ROWS,
    YAMCS_MAX_TIMEOUT,
    YAMCS_MIN_MAX_ROWS,
    YAMCS_MIN_TIMEOUT,
    YAMCS_PLUGIN_TYPE,
    YAMCS_SUPPORTED_AUTH_METHODS,
    YAMCS_SUPPORTED_AUTH_TYPES,
    normalize_yamcs_additional_fields,
    normalize_yamcs_server_url,
    yamcs_basic_auth_conflicts_with_auth_method,
)
from functions_microsoft_decision_operations import (
    MICROSOFT_DECISION_PLUGIN_TYPE,
    validate_microsoft_decision_manifest,
)
from functions_mcp_operations import (
    MCP_CUSTOM_HEADERS_FIELD,
    MCP_MAX_RETRY_BACKOFF_SECONDS,
    MCP_MAX_RETRY_COUNT,
    MCP_MAX_TIMEOUT_SECONDS,
    MCP_PLUGIN_TYPE,
    MCP_REMOTE_TRANSPORTS,
    MCP_SUPPORTED_AUTH_METHODS,
    MCP_SUPPORTED_TRANSPORTS,
    get_mcp_custom_header_validation_errors,
    is_valid_mcp_header_name,
    normalize_mcp_additional_fields,
    normalize_mcp_auth_method,
    validate_mcp_endpoint_for_transport,
)
from functions_simplechat_endpoint import SIMPLECHAT_DEFAULT_ENDPOINT
from functions_bitbucket_operations import BitbucketError, normalize_bitbucket_manifest
from geospatial_settings import GEOSPATIAL_PLUGIN_TYPE, geospatial_setting_errors
from planetary_computer_settings import PLANETARY_COMPUTER_PLUGIN_TYPE, planetary_computer_setting_errors
from functions_agent_delegation import AGENT_ACTION_VALIDATION_ERROR, AGENT_PLUGIN_TYPE, validate_agent_action_manifest
from json_schema_validation import validate_plugin_auth_type_allowed
from semantic_kernel_plugins.rocksdb_plugin import (
    AUTH_SCHEME_NONE,
    MAX_RESULTS_CEILING,
    MAX_TIMEOUT,
    MAX_VALUE_BYTES_CEILING,
    ROCKSDB_PLUGIN_TYPE,
    SUPPORTED_AUTH_SCHEMES,
    SUPPORTED_KEY_ENCODINGS,
    SUPPORTED_VALUE_ENCODINGS,
    normalize_rocksdb_base_url,
)


class PluginHealthChecker:
    """Utility class for checking plugin health and validity."""

    @staticmethod
    def _endpoint_origin_errors(endpoint, validator, setting='endpoint'):
        """Return validation errors for an endpoint that receives application credentials.

        Actions that authenticate with the application identity must only reach canonical Azure
        service origins. Without this check a caller-supplied endpoint would receive a token
        minted for the application's own workload identity. ``setting`` is where the address was
        entered.
        """
        if not str(endpoint or '').strip():
            return []
        try:
            validator(endpoint)
        except ValueError as exc:
            return [SettingError(str(exc), setting)]
        return []

    @staticmethod
    def validate_plugin_manifest(manifest: Dict[str, Any], plugin_type: str) -> Tuple[bool, List[str]]:
        """
        Validate a plugin manifest against basic requirements.
        
        Args:
            manifest: The plugin manifest to validate
            plugin_type: The type of plugin being validated
            
        Returns:
            Tuple of (is_valid, list_of_errors)
        """
        errors = []
        
        # Basic manifest validation
        if not isinstance(manifest, dict):
            errors.append("Manifest must be a dictionary")
            return False, errors
        try:
            plugin_type = resolve_action_type(manifest)
        except ValueError:
            return False, ["Action type must be a string."]
        manifest = manifest.copy()
        if plugin_type:
            manifest['type'] = plugin_type
        if is_retired_mcp_stdio(manifest):
            return False, [MCP_STDIO_REMOVED_MESSAGE]
        
        # Required fields
        required_fields = ['name', 'type']
        for field in required_fields:
            if field not in manifest:
                errors.append(f"Missing required field: {field}")

        if plugin_type == AGENT_PLUGIN_TYPE:
            try:
                validate_agent_action_manifest(manifest)
            except ValueError:
                errors.append(AGENT_ACTION_VALIDATION_ERROR)
            return not errors, errors

        auth_type_error = validate_plugin_auth_type_allowed(manifest)
        if auth_type_error:
            errors.append(SettingError(auth_type_error, 'auth.type'))

        # Validate specific plugin types
        if plugin_type in ['azure_function', 'queue_storage']:
            if 'endpoint' not in manifest:
                errors.append(f"Plugin type '{plugin_type}' requires 'endpoint' field")
            if 'auth' not in manifest:
                errors.append(f"Plugin type '{plugin_type}' requires 'auth' field")
            if plugin_type == 'queue_storage':
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(
                        manifest.get('endpoint'),
                        validate_azure_queue_endpoint,
                    )
                )

        elif plugin_type == BLOB_STORAGE_PLUGIN_TYPE:
            additional_fields = manifest.get('additionalFields', {})
            if not isinstance(additional_fields, dict):
                additional_fields = {}

            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = (auth.get('type') or '').strip().lower()
            endpoint = (manifest.get('endpoint') or '').strip()
            container_name = str(
                manifest.get('container_name') or additional_fields.get('container_name') or ''
            ).strip()

            if not auth:
                errors.append(SettingError("Blob storage plugin requires 'auth' field", 'auth'))
            if not container_name:
                errors.append(SettingError(
                    "Blob storage plugin requires 'container_name' in additionalFields",
                    'additionalFields.container_name',
                ))
            if auth_type not in {'connection_string', 'identity', 'key'}:
                errors.append(SettingError(
                    "Blob storage plugin requires auth.type values 'connection_string', 'identity', or 'key'",
                    'auth.type',
                ))
            if auth_type == 'connection_string':
                if not auth.get('key'):
                    errors.append(SettingError(
                        "Blob storage plugin requires auth.key when auth.type='connection_string'",
                        'auth.key',
                    ))
                else:
                    derived_endpoint = derive_blob_endpoint_from_connection_string(auth.get('key') or '')
                    errors.extend(
                        PluginHealthChecker._endpoint_origin_errors(
                            derived_endpoint or endpoint,
                            validate_azure_blob_endpoint,
                            'auth.key' if derived_endpoint else 'endpoint',
                        )
                    )
            if auth_type == 'key':
                if not endpoint:
                    errors.append(SettingError(
                        "Blob storage plugin requires an 'endpoint' field when auth.type='key'",
                        'endpoint',
                    ))
                if not auth.get('key'):
                    errors.append(SettingError(
                        "Blob storage plugin requires auth.key when auth.type='key'",
                        'auth.key',
                    ))
            if auth_type == 'identity' and not endpoint:
                errors.append(SettingError(
                    "Blob storage plugin requires an 'endpoint' field when auth.type='identity'",
                    'endpoint',
                ))
            if auth_type in {'identity', 'key'} and endpoint:
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(endpoint, validate_azure_blob_endpoint)
                )

        elif plugin_type in {DATABRICKS_PLUGIN_TYPE, DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE}:
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = str(auth.get('type') or 'key').strip()
            additional_fields = normalize_databricks_additional_fields(
                manifest.get('additionalFields', {}),
                auth_type=auth_type,
            )
            endpoint = str(manifest.get('endpoint') or additional_fields.get('workspace_url') or '').strip()
            parsed_endpoint = urlparse(endpoint)
            identity_id = str(manifest.get('identity_id') or '').strip()

            if additional_fields.get('cloud') != DATABRICKS_CLOUD_AZURE_COMMERCIAL:
                errors.append(SettingError(
                    "Databricks plugin currently supports only additionalFields.cloud='azure_commercial'",
                    'additionalFields.cloud',
                ))
            if parsed_endpoint.scheme != 'https' or not parsed_endpoint.netloc:
                errors.append(SettingError("Databricks plugin requires an HTTPS workspace endpoint", 'endpoint'))
            else:
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(endpoint, validate_azure_databricks_endpoint)
                )
            if not additional_fields.get('warehouse_id'):
                errors.append(SettingError(
                    "Databricks plugin requires additionalFields.warehouse_id",
                    'additionalFields.warehouse_id',
                ))
            if auth_type not in {'key', 'identity', 'servicePrincipal'}:
                errors.append(SettingError(
                    "Databricks plugin supports auth.type values 'key', 'identity', or 'servicePrincipal'",
                    'auth.type',
                ))
            if auth_type == 'key' and not auth.get('key'):
                errors.append(SettingError(
                    "Databricks plugin requires auth.key for PAT or bearer-token authentication",
                    'auth.key',
                ))
            if auth_type == 'identity' and not auth.get('identity') and not identity_id:
                errors.append(SettingError(
                    "Databricks plugin requires auth.identity for managed identity or reusable identity authentication",
                    'auth.identity',
                ))
            if auth_type == 'servicePrincipal':
                if not auth.get('identity') or not auth.get('key') or not auth.get('tenantId'):
                    errors.append(SettingError(
                        "Databricks service principal auth requires auth.identity, auth.key, and auth.tenantId",
                        *(f'auth.{field}' for field in ('identity', 'key', 'tenantId') if not auth.get(field)),
                    ))

        elif plugin_type == SNOWFLAKE_PLUGIN_TYPE:
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = str(auth.get('type') or 'username_password').strip()
            identity_id = str(manifest.get('identity_id') or '').strip()
            additional_fields = normalize_snowflake_additional_fields(
                manifest.get('additionalFields', {}),
                auth_type=auth_type,
            )
            endpoint = str(manifest.get('endpoint') or SNOWFLAKE_DEFAULT_ENDPOINT).strip()
            auth_method = additional_fields.get('auth_method')
            snowflake_user = additional_fields.get('user') or auth.get('identity')

            if endpoint != SNOWFLAKE_DEFAULT_ENDPOINT:
                errors.append(SettingError(
                    f"Snowflake plugin requires endpoint='{SNOWFLAKE_DEFAULT_ENDPOINT}'",
                    'endpoint',
                ))
            if not additional_fields.get('account'):
                errors.append(SettingError(
                    "Snowflake plugin requires additionalFields.account",
                    'additionalFields.account',
                ))
            if not additional_fields.get('warehouse'):
                errors.append(SettingError(
                    "Snowflake plugin requires additionalFields.warehouse",
                    'additionalFields.warehouse',
                ))
            if auth_type not in {'key', 'identity', 'username_password'}:
                errors.append(SettingError(
                    "Snowflake plugin supports auth.type values 'key', 'identity', or 'username_password'",
                    'auth.type',
                ))
            if auth_type == 'identity' and not auth.get('identity') and not identity_id:
                errors.append(SettingError(
                    "Snowflake reusable identity auth requires auth.identity or identity_id",
                    'auth.identity',
                ))
            if auth_method == SNOWFLAKE_AUTH_METHOD_PASSWORD:
                if auth_type == 'username_password' and (not snowflake_user or not auth.get('key')):
                    errors.append(SettingError(
                        "Snowflake password auth requires a user and password",
                        *(() if snowflake_user else ('additionalFields.user',)),
                        *(() if auth.get('key') else ('auth.key',)),
                    ))
            elif auth_method in {SNOWFLAKE_AUTH_METHOD_KEY_PAIR, SNOWFLAKE_AUTH_METHOD_OAUTH}:
                if not snowflake_user:
                    errors.append(SettingError(
                        "Snowflake key-pair and OAuth auth require additionalFields.user",
                        'additionalFields.user',
                    ))
                if auth_type == 'key' and not auth.get('key'):
                    errors.append(SettingError("Snowflake key-pair and OAuth auth require auth.key", 'auth.key'))
            else:
                errors.append(SettingError(
                    "Snowflake plugin requires additionalFields.auth_method to be password, key_pair, or oauth",
                    'additionalFields.auth_method',
                ))

        elif plugin_type == TABLEAU_PLUGIN_TYPE:
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = str(auth.get('type') or 'key').strip()
            raw_additional_fields = manifest.get('additionalFields', {})
            if not isinstance(raw_additional_fields, dict):
                raw_additional_fields = {}
            additional_fields = normalize_tableau_additional_fields(raw_additional_fields, auth_type=auth_type)
            endpoint = normalize_tableau_server_url(
                manifest.get('endpoint') or additional_fields.get('server_url') or ''
            )
            parsed_endpoint = urlparse(endpoint)
            identity_id = str(manifest.get('identity_id') or '').strip()
            raw_auth_method = str(raw_additional_fields.get('auth_method') or '').strip().lower()
            auth_method = additional_fields.get('auth_method')

            if parsed_endpoint.scheme != 'https' or not parsed_endpoint.netloc:
                errors.append(SettingError(
                    "Tableau plugin requires an HTTPS Tableau Server or Tableau Cloud endpoint",
                    'endpoint',
                ))
            if auth_type not in {'key', 'username_password', 'identity'}:
                errors.append(SettingError(
                    "Tableau plugin supports auth.type values 'key', 'username_password', or 'identity'",
                    'auth.type',
                ))
            if raw_auth_method and raw_auth_method not in {TABLEAU_AUTH_METHOD_PAT, TABLEAU_AUTH_METHOD_USERNAME_PASSWORD}:
                errors.append(SettingError(
                    "Tableau plugin supports additionalFields.auth_method values 'personal_access_token' or 'username_password'",
                    'additionalFields.auth_method',
                ))
            if auth_method == TABLEAU_AUTH_METHOD_PAT:
                if auth_type == 'key' and not auth.get('key'):
                    errors.append(SettingError("Tableau personal access token auth requires auth.key", 'auth.key'))
                if auth_type == 'key' and not (auth.get('identity') or additional_fields.get('pat_name')):
                    errors.append(SettingError(
                        "Tableau personal access token auth requires auth.identity or additionalFields.pat_name",
                        'additionalFields.pat_name',
                    ))
                if auth_type == 'identity' and not auth.get('identity') and not identity_id:
                    errors.append(SettingError(
                        "Tableau reusable identity auth requires auth.identity or identity_id",
                        'auth.identity',
                    ))
                if auth_type == 'identity' and additional_fields.get('identity_auth_type') == 'api_key' and not additional_fields.get('pat_name'):
                    errors.append(SettingError(
                        "Tableau API key reusable identity auth requires additionalFields.pat_name",
                        'additionalFields.pat_name',
                    ))
            elif auth_method == TABLEAU_AUTH_METHOD_USERNAME_PASSWORD:
                if auth_type == 'username_password' and (not auth.get('identity') or not auth.get('key')):
                    errors.append(SettingError(
                        "Tableau username/password auth requires auth.identity and auth.key",
                        *(f'auth.{field}' for field in ('identity', 'key') if not auth.get(field)),
                    ))
                if auth_type == 'identity' and not auth.get('identity') and not identity_id:
                    errors.append(SettingError(
                        "Tableau reusable username/password identity auth requires auth.identity or identity_id",
                        'auth.identity',
                    ))
                if auth_type == 'key':
                    errors.append(SettingError(
                        "Tableau username/password auth cannot use auth.type='key'",
                        'auth.type',
                    ))

            range_fields = {
                'page_size': (TABLEAU_DEFAULT_PAGE_SIZE, TABLEAU_MIN_PAGE_SIZE, TABLEAU_MAX_PAGE_SIZE),
                'max_results': (TABLEAU_DEFAULT_MAX_RESULTS, TABLEAU_MIN_MAX_RESULTS, TABLEAU_MAX_MAX_RESULTS),
                'timeout': (TABLEAU_DEFAULT_TIMEOUT, TABLEAU_MIN_TIMEOUT, TABLEAU_MAX_TIMEOUT),
            }
            for field_name, (_default, minimum, maximum) in range_fields.items():
                raw_value = raw_additional_fields.get(field_name)
                if raw_value in [None, '']:
                    continue
                try:
                    parsed_value = int(raw_value)
                except (TypeError, ValueError):
                    errors.append(SettingError(
                        f"Tableau additionalFields.{field_name} must be an integer",
                        f'additionalFields.{field_name}',
                    ))
                    continue
                if parsed_value < minimum or parsed_value > maximum:
                    errors.append(SettingError(
                        f"Tableau additionalFields.{field_name} must be between {minimum} and {maximum}",
                        f'additionalFields.{field_name}',
                    ))

        elif plugin_type == YAMCS_PLUGIN_TYPE:
            from action_credential_contracts import validate_credential_requirements

            try:
                personal_slots = validate_credential_requirements(manifest)
            except ValueError:
                return False, ["Invalid personal action credential requirements."]
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = str(auth.get('type') or 'username_password').strip()
            raw_additional_fields = manifest.get('additionalFields', {})
            if not isinstance(raw_additional_fields, dict):
                raw_additional_fields = {}
            additional_fields = normalize_yamcs_additional_fields(raw_additional_fields, auth_type=auth_type)
            endpoint = normalize_yamcs_server_url(
                manifest.get('endpoint') or additional_fields.get('server_url') or ''
            )
            parsed_endpoint = urlparse(endpoint)
            identity_id = str(manifest.get('identity_id') or '').strip()
            raw_auth_method = str(raw_additional_fields.get('auth_method') or '').strip().lower()
            auth_method = additional_fields.get('auth_method')
            if "service" in personal_slots:
                auth_method = personal_slots["service"]["auth_type"]

            if parsed_endpoint.scheme not in {'http', 'https'} or not parsed_endpoint.netloc:
                errors.append("Yamcs plugin requires an http(s) Yamcs server URL")
            if not additional_fields.get('instance'):
                errors.append("Yamcs plugin requires additionalFields.instance")
            if auth_type not in YAMCS_SUPPORTED_AUTH_TYPES:
                errors.append("Yamcs plugin supports auth.type values 'NoAuth', 'key', 'identity', or 'username_password'")
            if raw_auth_method and raw_auth_method not in YAMCS_SUPPORTED_AUTH_METHODS:
                errors.append("Yamcs plugin supports additionalFields.auth_method values 'username_password', 'api_key', 'bearer_token', or 'none'")
            if "service" in personal_slots:
                pass
            elif auth_type == 'identity' and not auth.get('identity') and not identity_id:
                errors.append("Yamcs reusable identity auth requires auth.identity or identity_id")
            elif auth_method == YAMCS_AUTH_METHOD_USERNAME_PASSWORD:
                if auth_type == 'username_password' and (not auth.get('identity') or not auth.get('key')):
                    errors.append("Yamcs username/password auth requires auth.identity and auth.key")
            elif auth_method in {YAMCS_AUTH_METHOD_API_KEY, YAMCS_AUTH_METHOD_BEARER_TOKEN}:
                if auth_type == 'key' and not auth.get('key'):
                    errors.append("Yamcs API key and bearer token auth require auth.key")
            elif auth_method == YAMCS_AUTH_METHOD_NONE and auth_type not in {'NoAuth', 'identity'}:
                errors.append("Yamcs unauthenticated access requires auth.type='NoAuth'")

            if additional_fields.get('enable_basic_auth'):
                basic_auth_identity_id = str(additional_fields.get('basic_auth_identity_id') or '').strip()
                if yamcs_basic_auth_conflicts_with_auth_method(auth_method):
                    errors.append(YAMCS_BASIC_AUTH_CONFLICT_MESSAGE)
                # A referenced identity supplies both values at runtime, so only unreferenced
                # configurations must carry an inline username and password.
                if not basic_auth_identity_id and "proxy" not in personal_slots:
                    if not additional_fields.get('basic_auth_username'):
                        errors.append("Yamcs HTTP Basic authentication requires additionalFields.basic_auth_username")
                    if not additional_fields.get('basic_auth_password'):
                        errors.append("Yamcs HTTP Basic authentication requires additionalFields.basic_auth_password")

            yamcs_range_fields = {
                'max_rows': (YAMCS_MIN_MAX_ROWS, YAMCS_MAX_MAX_ROWS),
                'timeout': (YAMCS_MIN_TIMEOUT, YAMCS_MAX_TIMEOUT),
            }
            for field_name, (minimum, maximum) in yamcs_range_fields.items():
                raw_value = raw_additional_fields.get(field_name)
                if raw_value in [None, '']:
                    continue
                try:
                    parsed_value = int(raw_value)
                except (TypeError, ValueError):
                    errors.append(f"Yamcs additionalFields.{field_name} must be an integer")
                    continue
                if parsed_value < minimum or parsed_value > maximum:
                    errors.append(f"Yamcs additionalFields.{field_name} must be between {minimum} and {maximum}")

        elif plugin_type == MICROSOFT_DECISION_PLUGIN_TYPE:
            errors.extend(validate_microsoft_decision_manifest(manifest))

        elif plugin_type in ['sql_query', 'sql_schema']:
            additional_fields = manifest.get('additionalFields', {})
            if not isinstance(additional_fields, dict):
                additional_fields = {}

            database_type = manifest.get('database_type') or additional_fields.get('database_type')
            connection_string = manifest.get('connection_string') or additional_fields.get('connection_string')
            server = manifest.get('server') or additional_fields.get('server')
            database = manifest.get('database') or additional_fields.get('database')
            identity_uses_connection_string = (
                bool(manifest.get('identity_id'))
                and additional_fields.get('identity_auth_type') == 'connection_string'
            )

            if not database_type:
                errors.append(f"SQL plugin requires 'database_type' field")
            if not connection_string and not identity_uses_connection_string and not (server and database):
                errors.append("SQL plugin requires either 'connection_string' or 'server' and 'database' fields")

        elif plugin_type == 'cosmos_query':
            additional_fields = manifest.get('additionalFields', {})
            if not isinstance(additional_fields, dict):
                additional_fields = {}

            endpoint = manifest.get('endpoint')
            database_name = manifest.get('database_name') or additional_fields.get('database_name')
            container_name = manifest.get('container_name') or additional_fields.get('container_name')
            partition_key_path = manifest.get('partition_key_path') or additional_fields.get('partition_key_path')
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = (auth.get('type') or 'identity').strip()

            if not endpoint:
                errors.append("Cosmos plugin requires an 'endpoint' field")
            else:
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(endpoint, validate_azure_cosmos_endpoint)
                )
            if not database_name:
                errors.append("Cosmos plugin requires 'database_name' in additionalFields")
            if not container_name:
                errors.append("Cosmos plugin requires 'container_name' in additionalFields")
            if not partition_key_path:
                errors.append("Cosmos plugin requires 'partition_key_path' in additionalFields")
            if auth_type not in {'identity', 'key'}:
                errors.append("Cosmos plugin only supports auth.type values 'identity' and 'key'")
            if auth_type == 'key' and not auth.get('key'):
                errors.append("Cosmos plugin requires auth.key when auth.type='key'")

        elif plugin_type == "bitbucket":
            try:
                normalize_bitbucket_manifest(manifest, allow_empty=True)
            except BitbucketError as error:
                errors.append(error.public_message)

        elif plugin_type == PLANETARY_COMPUTER_PLUGIN_TYPE:
            errors.extend(
                SettingError(message, setting) for message, setting in planetary_computer_setting_errors(manifest)
            )

        elif plugin_type == GEOSPATIAL_PLUGIN_TYPE:
            errors.extend(SettingError(message, setting) for message, setting in geospatial_setting_errors(manifest))

        elif plugin_type == ROCKSDB_PLUGIN_TYPE:
            errors.extend(PluginHealthChecker._validate_rocksdb_manifest(manifest))

        elif plugin_type == 'log_analytics':
            additional_fields = manifest.get('additionalFields', {})
            if not isinstance(additional_fields, dict):
                additional_fields = {}
            if 'workspaceId' not in additional_fields:
                errors.append(SettingError(
                    "Log Analytics plugin requires 'workspaceId' in additionalFields",
                    'additionalFields.workspaceId',
                ))

            # A custom cloud lets the manifest choose the token authority and the query endpoint.
            # For delegated auth the endpoint override also becomes the OAuth scope, so both values
            # must be constrained to documented Azure hosts.
            if str(additional_fields.get('cloud') or '').strip().lower() == 'custom':
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(
                        additional_fields.get('authorityHost'),
                        validate_azure_entra_authority_host,
                        'additionalFields.authorityHost',
                    )
                )
                errors.extend(
                    PluginHealthChecker._endpoint_origin_errors(
                        additional_fields.get('endpointOverride'),
                        validate_azure_monitor_query_endpoint,
                        'additionalFields.endpointOverride',
                    )
                )

        elif plugin_type == 'simplechat':
            endpoint = manifest.get('endpoint')
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            if not endpoint:
                errors.append(f"SimpleChat plugin requires an 'endpoint' field (use {SIMPLECHAT_DEFAULT_ENDPOINT})")
            if auth.get('type') != 'user':
                errors.append("SimpleChat plugin requires auth.type='user'")

        elif plugin_type == MCP_PLUGIN_TYPE:
            try:
                additional_fields = normalize_mcp_additional_fields(manifest.get('additionalFields', {}))
            except McpConfigurationError as exc:
                return False, [exc.public_message]
            transport = additional_fields.get('transport')
            endpoint = str(manifest.get('endpoint') or '').strip()
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            auth_type = str(auth.get('type') or 'NoAuth').strip()
            auth_method = normalize_mcp_auth_method(additional_fields.get('auth_method'))

            if transport not in MCP_SUPPORTED_TRANSPORTS:
                errors.append(SettingError(
                    "MCP plugin requires additionalFields.transport to be streamable_http, sse, or websocket",
                    'additionalFields.transport',
                ))

            if transport in MCP_REMOTE_TRANSPORTS:
                errors.extend(
                    SettingError(message, 'endpoint')
                    for message in validate_mcp_endpoint_for_transport(endpoint, transport)
                )

            if auth_type not in {'NoAuth', 'key', 'identity'}:
                errors.append(SettingError(
                    "MCP plugin supports auth.type values 'NoAuth', 'key', or 'identity'",
                    'auth.type',
                ))
            if auth_method not in MCP_SUPPORTED_AUTH_METHODS:
                errors.append(SettingError(
                    "MCP plugin requires a supported additionalFields.auth_method",
                    'additionalFields.auth_method',
                ))
            if auth_method in {'bearer', 'api_key', 'basic'} and auth_type != 'key':
                errors.append(SettingError(
                    "MCP bearer, api_key, and basic auth methods require auth.type='key'",
                    'auth.type',
                ))
            if auth_method in {'bearer', 'api_key', 'basic'} and not auth.get('key'):
                errors.append(SettingError("MCP credential-based auth methods require auth.key", 'auth.key'))
            if auth_method == 'api_key':
                api_key_header_name = str(additional_fields.get('api_key_header_name') or '').strip()
                if not api_key_header_name:
                    errors.append(SettingError(
                        "MCP api_key auth requires additionalFields.api_key_header_name",
                        'additionalFields.api_key_header_name',
                    ))
                elif not is_valid_mcp_header_name(api_key_header_name):
                    errors.append(SettingError(
                        "MCP api_key auth requires a valid additionalFields.api_key_header_name",
                        'additionalFields.api_key_header_name',
                    ))
            if auth_method == 'basic' and not auth.get('identity'):
                errors.append(SettingError("MCP basic auth requires auth.identity for the username", 'auth.identity'))

            custom_headers = additional_fields.get(MCP_CUSTOM_HEADERS_FIELD)
            errors.extend(
                SettingError(message, f'additionalFields.{MCP_CUSTOM_HEADERS_FIELD}')
                for message in get_mcp_custom_header_validation_errors(custom_headers)
            )
            if transport == 'websocket' and (auth_method != 'none' or custom_headers):
                errors.append(SettingError(
                    "MCP websocket transport does not support custom or authentication headers",
                    'additionalFields.transport',
                ))

            for timeout_field in ('request_timeout', 'connect_timeout', 'sse_read_timeout'):
                timeout_value = additional_fields.get(timeout_field)
                if not isinstance(timeout_value, int) or timeout_value < 1 or timeout_value > MCP_MAX_TIMEOUT_SECONDS:
                    errors.append(SettingError(
                        f"MCP {timeout_field} must be between 1 and {MCP_MAX_TIMEOUT_SECONDS} seconds",
                        f'additionalFields.{timeout_field}',
                    ))

            retry_count = additional_fields.get('retry_count')
            if not isinstance(retry_count, int) or retry_count < 0 or retry_count > MCP_MAX_RETRY_COUNT:
                errors.append(SettingError(
                    f"MCP retry_count must be between 0 and {MCP_MAX_RETRY_COUNT}",
                    'additionalFields.retry_count',
                ))

            retry_backoff = additional_fields.get('retry_backoff_seconds')
            if not isinstance(retry_backoff, int) or retry_backoff < 1 or retry_backoff > MCP_MAX_RETRY_BACKOFF_SECONDS:
                errors.append(SettingError(
                    f"MCP retry_backoff_seconds must be between 1 and {MCP_MAX_RETRY_BACKOFF_SECONDS} seconds",
                    'additionalFields.retry_backoff_seconds',
                ))

            allowed_tool_names = additional_fields.get('allowed_tool_names')
            if not isinstance(allowed_tool_names, list):
                errors.append(SettingError(
                    "MCP allowed_tool_names must be an array when provided",
                    'additionalFields.allowed_tool_names',
                ))

            mcp_tools = additional_fields.get('mcp_tools')
            if not isinstance(mcp_tools, list):
                errors.append(SettingError(
                    "MCP mcp_tools must be an array when provided",
                    'additionalFields.mcp_tools',
                ))
            else:
                for tool in mcp_tools:
                    if not isinstance(tool, dict):
                        errors.append(SettingError(
                            "Each MCP tool metadata entry must be an object",
                            'additionalFields.mcp_tools',
                        ))
                        continue
                    if not str(tool.get('original_name') or '').strip():
                        errors.append(SettingError(
                            "Each MCP tool metadata entry requires original_name",
                            'additionalFields.mcp_tools',
                        ))
                    if not str(tool.get('function_name') or '').strip():
                        errors.append(SettingError(
                            "Each MCP tool metadata entry requires function_name",
                            'additionalFields.mcp_tools',
                        ))

        elif plugin_type == AZURE_MAPS_PLUGIN_TYPE:
            endpoint = manifest.get('endpoint')
            auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}
            if not endpoint:
                errors.append(SettingError(
                    f"Azure Maps plugin requires an 'endpoint' field (use {AZURE_MAPS_DEFAULT_ENDPOINT})",
                    'endpoint',
                ))
            additional_fields = manifest.get('additionalFields')
            if auth.get('type') not in ('key', 'identity'):
                errors.append(SettingError("Azure Maps plugin requires auth.type='key' or 'identity'", 'auth.type'))
            elif get_azure_maps_source(manifest) == AZURE_MAPS_SOURCE_SHARED_SERVER:
                pass  # The shared map server has its own sign-in.
            elif auth.get('type') == 'identity':
                client_id = additional_fields.get('azure_maps_client_id') if isinstance(additional_fields, dict) else None
                if not normalize_azure_maps_client_id(client_id):
                    errors.append(SettingError(
                        "Azure Maps with managed identity requires the Azure Maps account's client ID, a GUID",
                        'additionalFields.azure_maps_client_id',
                    ))
                if endpoint and not is_azure_maps_endpoint(endpoint):
                    errors.append(SettingError(
                        "Azure Maps with managed identity works only with Azure Maps' own service addresses",
                        'endpoint',
                    ))
            elif not auth.get('key'):
                errors.append(SettingError(
                    "Azure Maps plugin requires auth.key with an Azure Maps subscription key",
                    'auth.key',
                ))
            lookup_groups = additional_fields.get('lookup_groups') if isinstance(additional_fields, dict) else None
            if lookup_groups is not None and not isinstance(lookup_groups, dict):
                errors.append(SettingError(
                    "Azure Maps location lookups must be an object of on or off switches",
                    'additionalFields.lookup_groups',
                ))
        
        return len(errors) == 0, errors

    @staticmethod
    def _validate_rocksdb_manifest(manifest: Dict[str, Any]) -> List[str]:
        """Validate a RocksDB action manifest against the RocksDB HTTP service contract."""
        errors: List[str] = []
        additional_fields = manifest.get('additionalFields', {})
        if not isinstance(additional_fields, dict):
            additional_fields = {}

        auth = manifest.get('auth', {}) if isinstance(manifest.get('auth'), dict) else {}

        key_encoding = str(additional_fields.get('key_encoding') or 'utf8').strip().lower()
        if key_encoding not in SUPPORTED_KEY_ENCODINGS:
            errors.append("RocksDB plugin key_encoding must be either 'utf8' or 'base64'")

        value_encoding = str(additional_fields.get('value_encoding') or 'utf8').strip().lower()
        if value_encoding not in SUPPORTED_VALUE_ENCODINGS:
            errors.append("RocksDB plugin value_encoding must be one of 'utf8', 'base64', or 'json'")

        for field_name, minimum, maximum in (
            ('max_results', 1, MAX_RESULTS_CEILING),
            ('max_value_bytes', 1, MAX_VALUE_BYTES_CEILING),
            ('timeout', 1, MAX_TIMEOUT),
        ):
            raw_value = additional_fields.get(field_name)
            if raw_value in (None, ''):
                continue
            try:
                parsed_value = int(raw_value)
            except (TypeError, ValueError):
                errors.append(f"RocksDB plugin additionalFields.{field_name} must be an integer")
                continue
            if parsed_value < minimum or parsed_value > maximum:
                errors.append(
                    f"RocksDB plugin additionalFields.{field_name} must be between {minimum} and {maximum}"
                )

        base_url = str(additional_fields.get('base_url') or manifest.get('endpoint') or '').strip()
        if not base_url:
            errors.append("RocksDB plugin requires 'base_url' in additionalFields")
        else:
            try:
                normalize_rocksdb_base_url(base_url)
            except ValueError as validation_error:
                errors.append(f"RocksDB plugin base_url is invalid: {validation_error}")

        auth_scheme = str(additional_fields.get('auth_scheme') or AUTH_SCHEME_NONE).strip().lower()
        if auth_scheme not in SUPPORTED_AUTH_SCHEMES:
            errors.append("RocksDB plugin auth_scheme must be one of 'none', 'bearer', or 'api_key'")
        elif auth_scheme != AUTH_SCHEME_NONE and not auth.get('key'):
            errors.append("RocksDB plugin requires auth.key when auth_scheme is 'bearer' or 'api_key'")

        return errors

    @staticmethod
    def check_plugin_health(plugin_instance: BasePlugin, plugin_name: str) -> Dict[str, Any]:
        """
        Perform comprehensive health check on a plugin instance.
        
        Args:
            plugin_instance: The plugin instance to check
            plugin_name: Name of the plugin for logging
            
        Returns:
            Health check results dictionary
        """
        health_report = {
            'plugin_name': plugin_name,
            'is_healthy': True,
            'errors': [],
            'warnings': [],
            'info': {},
            'timestamp': None
        }
        
        try:
            # Check if plugin has required attributes
            if not hasattr(plugin_instance, 'metadata'):
                health_report['errors'].append("Plugin missing 'metadata' property")
                health_report['is_healthy'] = False
            else:
                try:
                    metadata = plugin_instance.metadata
                    health_report['info']['metadata'] = metadata
                except Exception as e:
                    health_report['errors'].append(f"Failed to access metadata: {str(e)}")
                    health_report['is_healthy'] = False
            
            # Check display_name property
            if hasattr(plugin_instance, 'display_name'):
                try:
                    display_name = plugin_instance.display_name
                    health_report['info']['display_name'] = display_name
                except Exception as e:
                    health_report['warnings'].append(f"Failed to access display_name: {str(e)}")
            
            # Check get_functions method
            if hasattr(plugin_instance, 'get_functions'):
                try:
                    functions = plugin_instance.get_functions()
                    health_report['info']['function_count'] = len(functions) if functions else 0
                    health_report['info']['functions'] = functions if functions else []
                except Exception as e:
                    health_report['warnings'].append(f"get_functions() method failed: {str(e)}")
            
            # Check for kernel_function decorated methods
            kernel_functions = []
            for attr_name in dir(plugin_instance):
                try:
                    attr = getattr(plugin_instance, attr_name)
                    if hasattr(attr, '__kernel_function__') or (
                        hasattr(attr, '__annotations__') and 
                        getattr(attr, '__module__', '').startswith('semantic_kernel')
                    ):
                        kernel_functions.append(attr_name)
                except Exception as ex:
                    continue
            
            health_report['info']['kernel_functions'] = kernel_functions
            health_report['info']['kernel_function_count'] = len(kernel_functions)
            
            # Validate plugin instance type
            if not isinstance(plugin_instance, BasePlugin):
                health_report['warnings'].append("Plugin does not inherit from BasePlugin")
            
        except Exception as e:
            health_report['errors'].append(f"Health check failed with exception: {str(e)}")
            health_report['is_healthy'] = False
            
        return health_report
    
    @staticmethod
    def log_plugin_health(health_report: Dict[str, Any]):
        """Log plugin health report to application insights."""
        plugin_name = health_report.get('plugin_name', 'unknown')
        
        if health_report['is_healthy']:
            log_event(
                "[PLUGIN_HEALTH] Plugin is healthy",
                extra=health_report,
                level=logging.INFO
            )
        else:
            log_event(
                "[PLUGIN_HEALTH] Plugin has health issues",
                extra=health_report,
                level=logging.WARNING
            )
        
        # Log individual errors
        for error in health_report.get('errors', []):
            log_event(
                "[PLUGIN_HEALTH] Plugin error",
                extra={'plugin_name': plugin_name, 'error': error},
                level=logging.ERROR
            )
    
    @staticmethod
    def create_plugin_safely(plugin_class, manifest: Dict[str, Any], plugin_name: str) -> Tuple[Optional[BasePlugin], List[str]]:
        """
        Safely create a plugin instance with comprehensive error handling.
        
        Args:
            plugin_class: The plugin class to instantiate
            manifest: The plugin manifest
            plugin_name: Name of the plugin for logging
            
        Returns:
            Tuple of (plugin_instance_or_none, list_of_errors)
        """
        errors = []
        plugin_instance = None
        if resolve_action_type({'type': plugin_class.__name__}) == MCP_PLUGIN_TYPE:
            if resolve_action_type(manifest) != MCP_PLUGIN_TYPE:
                return None, ["MCP action type is invalid."]
            valid, errors = PluginHealthChecker.validate_plugin_manifest(manifest, MCP_PLUGIN_TYPE)
            if not valid:
                return None, errors
            try:
                plugin_instance = plugin_class(manifest)
            except (ValueError, TypeError, KeyError, PermissionError) as exc:
                log_event(
                    "[PLUGIN_CREATION] MCP descriptor creation rejected",
                    extra={"error_type": type(exc).__name__},
                    level=logging.WARNING,
                )
                return None, ["MCP action configuration is invalid."]
            health_report = PluginHealthChecker.check_plugin_health(plugin_instance, plugin_name)
            PluginHealthChecker.log_plugin_health(health_report)
            return plugin_instance, health_report.get('errors', [])

        try:
            # Try manifest-based instantiation first
            try:
                plugin_instance = plugin_class(manifest)
                log_event("[PLUGIN_CREATION] Successfully created plugin with manifest", extra={"plugin_name": plugin_name},
                         level=logging.DEBUG)
            except (TypeError, ValueError, KeyError) as e:
                errors.append(f"Manifest instantiation failed: {str(e)}")
                # Try empty dict
                try:
                    plugin_instance = plugin_class({})
                    log_event("[PLUGIN_CREATION] Created plugin with empty manifest", extra={"plugin_name": plugin_name},
                             level=logging.INFO)
                except (TypeError, ValueError) as e2:
                    errors.append(f"Empty dict instantiation failed: {str(e2)}")
                    # Try no parameters
                    try:
                        plugin_instance = plugin_class()
                        log_event("[PLUGIN_CREATION] Created plugin with no parameters", extra={"plugin_name": plugin_name},
                                 level=logging.INFO)
                    except Exception as e3:
                        errors.append(f"No-parameter instantiation failed: {str(e3)}")
            except Exception as e:
                errors.append(f"Unexpected error during instantiation: {str(e)}")
        
        except Exception as e:
            errors.append(f"Critical error in plugin creation: {str(e)}")
            log_event("[PLUGIN_CREATION] Critical error creating plugin", extra={"plugin_name": plugin_name, "error": str(e)},
                     level=logging.ERROR, exceptionTraceback=True)
        
        # If we got a plugin instance, run health check
        if plugin_instance:
            health_report = PluginHealthChecker.check_plugin_health(plugin_instance, plugin_name)
            PluginHealthChecker.log_plugin_health(health_report)
            
            if not health_report['is_healthy']:
                errors.extend([f"Health check: {error}" for error in health_report['errors']])
        
        return plugin_instance, errors


class PluginErrorRecovery:
    """Utilities for recovering from plugin errors and implementing fallbacks."""
    
    @staticmethod
    def create_fallback_plugin(plugin_name: str, plugin_type: str) -> Optional[BasePlugin]:
        """
        Create a minimal fallback plugin that can be used when the real plugin fails.
        
        Args:
            plugin_name: Name of the failed plugin
            plugin_type: Type of the failed plugin
            
        Returns:
            A minimal fallback plugin or None
        """
        try:
            class FallbackPlugin(BasePlugin):
                def __init__(self, manifest=None):
                    self.manifest = manifest or {}
                    self._metadata = {
                        'name': plugin_name,
                        'type': plugin_type,
                        'description': f'Fallback plugin for {plugin_name}',
                        'status': 'fallback',
                        'methods': []
                    }
                
                @property
                def metadata(self):
                    return self._metadata
                
                @property
                def display_name(self):
                    return f"{plugin_name} (Fallback)"
                
                def get_functions(self):
                    return []
            
            return FallbackPlugin()
        
        except Exception as e:
            log_event("[PLUGIN_RECOVERY] Failed to create fallback plugin", extra={"plugin_name": plugin_name, "error": str(e)},
                     level=logging.ERROR)
            return None
    
    @staticmethod
    def attempt_plugin_repair(plugin_instance: BasePlugin, errors: List[str]) -> Tuple[BasePlugin, bool]:
        """
        Attempt to repair a plugin that has issues.
        
        Args:
            plugin_instance: The plugin with issues
            errors: List of errors found
            
        Returns:
            Tuple of (possibly_repaired_plugin, was_repaired)
        """
        was_repaired = False
        
        try:
            # Try to fix missing metadata
            if not hasattr(plugin_instance, 'metadata') or not plugin_instance.metadata:
                if hasattr(plugin_instance, '_metadata'):
                    # Try to restore from _metadata
                    plugin_instance.metadata = plugin_instance._metadata
                    was_repaired = True
                else:
                    # Create minimal metadata
                    plugin_instance._metadata = {
                        'name': getattr(plugin_instance, '__class__', {}).get('__name__', 'unknown'),
                        'type': 'unknown',
                        'description': 'Auto-generated metadata',
                        'methods': []
                    }
                    plugin_instance.metadata = plugin_instance._metadata
                    was_repaired = True
        
        except Exception as e:
            log_event(f"[PLUGIN_REPAIR] Failed to repair plugin: {str(e)}", level=logging.WARNING)
        
        return plugin_instance, was_repaired
