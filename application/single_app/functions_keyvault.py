# functions_keyvault.py

import re
import logging
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import urlparse
from functions_appinsights import log_event
from functions_keyvault_errors import KeyVaultSecretStorageError
from config import *
from functions_authentication import *
from functions_settings import *
from enum import Enum
import app_settings_cache
from agent_credential_contracts import (
    AGENT_CREDENTIAL_BINDINGS, AGENT_CREDENTIAL_STATUS, AGENT_SECRET_LABELS,
    AGENT_SECRET_MASKS, AgentCredentialReentryRequired, agent_credential_is_ready,
    agent_credential_scope, agent_credential_status, agent_credential_target, bind_agent_credential,
    credential_value, set_credential_value,
)
from functions_mcp_operations import MCP_CUSTOM_HEADERS_FIELD, MCP_PLUGIN_TYPE
from functions_snowflake_operations import SNOWFLAKE_PLUGIN_TYPE, SNOWFLAKE_SENSITIVE_ADDITIONAL_FIELDS
from functions_yamcs_operations import YAMCS_PLUGIN_TYPE, YAMCS_SENSITIVE_ADDITIONAL_FIELDS
from functions_microsoft_decision_operations import MICROSOFT_DECISION_PLUGIN_TYPE

try:
    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient
except ImportError as e:
    raise ImportError("Required Azure SDK packages are not installed. Please install azure-identity and azure-keyvault-secrets.") from e

"""
KEY_VAULT_DOMAIN # ENV VAR from config.py
enable_key_vault_secret_storage # setting from functions_settings.py
key_vault_name # setting from functions_settings.py
key_vault_identity # setting from functions_settings.py
"""

supported_sources = [
    'action',
    'action-addset',
    'agent',
    'backup',
    'file-sync',
    'identity',
    'model-endpoint',
    'other'
]

supported_scopes = [
    'global',
    'user',
    'group',
    'public'
]

supported_action_auth_types = [
    'key',
    'servicePrincipal',
    'basic',
    'username_password',
    'connection_string'
]

ui_trigger_word = "Stored_In_KeyVault"
SQL_PLUGIN_TYPES = {"sql_query", "sql_schema"}
SQL_PLUGIN_SENSITIVE_ADDITIONAL_FIELDS = {"connection_string", "password"}
SQL_PLUGIN_SENSITIVE_AUTH_FIELDS = {"client_secret"}
MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS = {
    "api_key": {"api_key", "key"},
    "client_secret": {"service_principal", "oauth2_client_credentials"},
    "bearer_token": {"bearer"},
}
# Group and user model endpoint secret names are keyed by the endpoint id alone
# (``{endpoint_id}--model-endpoint--{scope}--...``), so two workspaces can hold
# endpoints with the same id. In these scopes a stored reference is accepted only
# when it is the endpoint's own, and a new value always gets a fresh name.
MODEL_ENDPOINT_ENDPOINT_KEYED_SCOPES = frozenset({"group", "user"})
AGENT_SENSITIVE_SECRET_FIELDS = [
    {
        "path": ("azure_openai_gpt_key",),
        "secret_name": lambda agent_name: agent_name,
        "enabled": lambda agent: not agent.get("enable_agent_gpt_apim", False),
    },
    {
        "path": ("azure_agent_apim_gpt_subscription_key",),
        "secret_name": lambda agent_name: agent_name,
        "enabled": lambda agent: agent.get("enable_agent_gpt_apim", False),
    },
]
REDACTED_SECRET_VALUE = "***REDACTED***"
KEY_VAULT_SECRET_REMINDERS_METADATA_FIELD = "key_vault_secret_reminders"
KEY_VAULT_SECRET_REMINDER_SYNC_FAILED_STATUS = "sync_failed"
KEY_VAULT_SECRET_REMINDER_SYNCED_STATUS = "synced"

class SecretReturnType(Enum):
    VALUE = "value"
    TRIGGER = "trigger"
    NAME = "name"


def _format_key_vault_secret_field_label(path):
    """Return a readable label for a secret field path."""
    return ".".join(path).replace("additionalFields.", "").replace("_", " ")


def _get_key_vault_secret_expiration_datetime(expires_on):
    """Return a UTC datetime suitable for Azure Key Vault secret properties."""
    if isinstance(expires_on, datetime):
        parsed_datetime = expires_on
    else:
        raw_value = str(expires_on or "").strip()
        if not raw_value:
            raise ValueError("expires_on is required.")
        if raw_value.endswith("Z"):
            raw_value = f"{raw_value[:-1]}+00:00"
        if len(raw_value) == 10:
            raw_value = f"{raw_value}T00:00:00+00:00"
        parsed_datetime = datetime.fromisoformat(raw_value)

    if parsed_datetime.tzinfo is None:
        return parsed_datetime.replace(tzinfo=timezone.utc)
    return parsed_datetime.astimezone(timezone.utc)


def update_key_vault_secret_expiration(secret_name, expires_on):
    """Update the expiration metadata on the latest version of a Key Vault secret."""
    settings = app_settings_cache.get_settings_cache()
    if not settings.get("enable_key_vault_secret_storage", False):
        raise ValueError("Key Vault secret storage is not enabled in settings.")

    key_vault_name = settings.get("key_vault_name", None)
    if not key_vault_name:
        raise ValueError("Key Vault name is not configured.")
    if not validate_secret_name_dynamic(secret_name):
        raise ValueError("Secret name is not a SimpleChat Key Vault reference.")

    key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
    secret_client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
    secret_client.update_secret_properties(
        name=secret_name,
        expires_on=_get_key_vault_secret_expiration_datetime(expires_on),
    )
    log_event(
        "Secret expiration updated successfully in Key Vault.",
        level=logging.INFO,
    )
    return True


def _record_plugin_reminder_sync_status(updated_plugin, path, status, error=""):
    """Persist reminder sync status in action metadata for save responses and diagnostics."""
    metadata = updated_plugin.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        updated_plugin["metadata"] = metadata
    sync_status = metadata.get("key_vault_secret_reminder_sync")
    if not isinstance(sync_status, dict):
        sync_status = {}
        metadata["key_vault_secret_reminder_sync"] = sync_status

    sync_status[".".join(path)] = {
        "status": status,
        "error": str(error or "")[:1000],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _build_plugin_reminder_context(updated_plugin, path, secret_reference, scope_value, source, scope):
    """Build the admin inventory context for a plugin secret reminder."""
    settings = app_settings_cache.get_settings_cache()
    source_id = updated_plugin.get("id") or scope_value
    configured_by = (
        updated_plugin.get("modified_by")
        or updated_plugin.get("created_by")
        or updated_plugin.get("user_id")
        or ""
    )
    try:
        configured_by = configured_by or str(get_current_user_id() or "")
    except Exception:
        configured_by = configured_by or ""

    context = {
        "secret_name": secret_reference,
        "key_vault_name": settings.get("key_vault_name", ""),
        "scope": scope,
        "scope_value": scope_value,
        "source": source,
        "source_type": "action",
        "source_id": source_id,
        "source_name": updated_plugin.get("name", ""),
        "source_display_name": updated_plugin.get("displayName") or updated_plugin.get("name", ""),
        "field_path": ".".join(path),
        "field_label": _format_key_vault_secret_field_label(path),
        "configured_by": configured_by,
        "remediation_url": "/admin/settings?tab=security#keyvault-section",
    }
    if scope == "user":
        context["owner_user_id"] = scope_value
    elif scope == "group":
        context["group_id"] = scope_value
    elif scope == "public":
        context["public_workspace_id"] = scope_value
    return context


def _sync_plugin_secret_reminder(updated_plugin, path, secret_reference, scope_value, source, scope):
    """Sync optional expiration reminder metadata for a plugin Key Vault secret reference."""
    if not validate_secret_name_dynamic(secret_reference):
        return

    metadata = updated_plugin.get("metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get(KEY_VAULT_SECRET_REMINDERS_METADATA_FIELD), dict):
        return

    from functions_keyvault_reminders import (
        mark_key_vault_secret_reminder_disabled,
        resolve_key_vault_secret_reminder_config,
        upsert_key_vault_secret_reminder,
    )

    reminder_config = resolve_key_vault_secret_reminder_config(updated_plugin, path)
    if reminder_config is None:
        return

    context = _build_plugin_reminder_context(
        updated_plugin,
        path,
        secret_reference,
        scope_value,
        source,
        scope,
    )

    if not reminder_config.get("enabled"):
        mark_key_vault_secret_reminder_disabled(secret_reference, context=context)
        _record_plugin_reminder_sync_status(updated_plugin, path, "disabled")
        return

    sync_status = KEY_VAULT_SECRET_REMINDER_SYNCED_STATUS
    sync_error = ""
    try:
        update_key_vault_secret_expiration(secret_reference, reminder_config["expires_on"])
    except Exception as exc:
        sync_status = KEY_VAULT_SECRET_REMINDER_SYNC_FAILED_STATUS
        sync_error = str(exc)
        log_event(
            f"Failed to sync Key Vault secret expiration for '{secret_reference}': {exc}",
            level=logging.ERROR,
            exceptionTraceback=True,
        )

    upsert_key_vault_secret_reminder(
        secret_reference,
        reminder_config,
        context,
        key_vault_sync_status=sync_status,
        key_vault_sync_error=sync_error,
    )
    _record_plugin_reminder_sync_status(updated_plugin, path, sync_status, sync_error)


def _normalize_allowed_sources(allowed_sources):
    """Normalize one or many allowed sources into a comparable set."""
    if allowed_sources is None:
        return None
    if isinstance(allowed_sources, str):
        return {allowed_sources}
    return {
        str(source).strip()
        for source in allowed_sources
        if str(source).strip()
    }


def parse_secret_name_dynamic(secret_name):
    """Return parsed Key Vault secret reference parts when the name is valid."""
    scopes_pattern = '|'.join(re.escape(scope) for scope in supported_scopes)
    sources_pattern = '|'.join(re.escape(source) for source in supported_sources)
    pattern = (
        rf"^(?P<scope_value>.+?)--(?P<source>{sources_pattern})--"
        rf"(?P<scope>{scopes_pattern})--(?P<secret_name>.+)$"
    )
    match = re.match(pattern, secret_name)
    if not match:
        return None
    if len(secret_name) > 127:
        return None
    return match.groupdict()


def secret_reference_matches_context(secret_name, scope_value=None, scope=None, allowed_sources=None):
    """Return True when a secret reference belongs to the expected scope and source."""
    parsed = parse_secret_name_dynamic(secret_name)
    if not parsed:
        return False

    normalized_sources = _normalize_allowed_sources(allowed_sources)
    expected_scope_value = None
    if scope_value is not None:
        expected_scope_value = clean_name_for_keyvault(str(scope_value))

    if expected_scope_value is not None and parsed["scope_value"] != expected_scope_value:
        return False
    if scope is not None and parsed["scope"] != scope:
        return False
    if normalized_sources is not None and parsed["source"] not in normalized_sources:
        return False
    return True


def _log_secret_reference_context_mismatch(secret_name, context_label, scope_value=None, scope=None, allowed_sources=None):
    """Emit a warning when a stored secret reference does not match its expected context."""
    parsed = parse_secret_name_dynamic(secret_name) or {}
    expected_scope_value = None
    if scope_value is not None:
        expected_scope_value = clean_name_for_keyvault(str(scope_value))

    log_event(
        f"[KEY_VAULT] Rejected mismatched secret reference for {context_label}.",
        extra={
            "context_label": context_label,
            "expected_scope_value": expected_scope_value,
            "expected_scope": scope,
            "allowed_sources": sorted(_normalize_allowed_sources(allowed_sources) or []),
            "provided_scope_value": parsed.get("scope_value"),
            "provided_scope": parsed.get("scope"),
            "provided_source": parsed.get("source"),
        },
        level=logging.WARNING,
    )


def resolve_secret_reference_for_context(
    secret_name,
    scope_value=None,
    scope=None,
    allowed_sources=None,
    context_label="secret reference",
):
    """Resolve a Key Vault reference only when it matches the expected context."""
    if not validate_secret_name_dynamic(secret_name):
        return secret_name

    if not secret_reference_matches_context(
        secret_name,
        scope_value=scope_value,
        scope=scope,
        allowed_sources=allowed_sources,
    ):
        _log_secret_reference_context_mismatch(
            secret_name,
            context_label,
            scope_value=scope_value,
            scope=scope,
            allowed_sources=allowed_sources,
        )
        raise ValueError(f"Stored Key Vault reference for {context_label} does not match the expected scope.")

    resolved_value = retrieve_secret_from_key_vault_by_full_name(secret_name)
    if validate_secret_name_dynamic(resolved_value):
        raise ValueError(f"Unable to resolve stored Key Vault secret for {context_label}.")
    return resolved_value


def _get_nested_dict_value(data, path):
    """Return a nested dictionary value, or None when the path is missing."""
    current = data
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current.get(key)
    return current


def _set_nested_dict_value(data, path, value):
    """Set a nested dictionary value while preserving dictionary copies."""
    current = data
    for key in path[:-1]:
        nested = current.get(key)
        if not isinstance(nested, dict):
            nested = {}
        else:
            nested = dict(nested)
        current[key] = nested
        current = nested
    current[path[-1]] = value


def _get_existing_secret_reference(existing_plugin, path):
    """Return an existing Key Vault reference for the provided path, when present."""
    existing_value = _get_nested_dict_value(existing_plugin or {}, path)
    if isinstance(existing_value, str) and validate_secret_name_dynamic(existing_value):
        return existing_value
    return None


def _build_plugin_additional_field_secret_name(plugin_name, field_name):
    """Build a stable Key Vault secret base name for plugin additional fields."""
    return f"{plugin_name}-{field_name}".replace("__", "-")


def _build_model_endpoint_secret_name(field_name):
    """Build a stable Key Vault secret base name for model endpoint auth fields."""
    return f"model-endpoint-{field_name}".replace("_", "-")


def _is_sql_plugin(plugin_dict):
    """Return True when the plugin manifest is a SQL action."""
    plugin_type = (plugin_dict or {}).get("type", "")
    return isinstance(plugin_type, str) and plugin_type.lower() in SQL_PLUGIN_TYPES


def _is_sql_sensitive_additional_field(plugin_dict, field_name):
    """Return True when the additional field should be treated as a SQL secret."""
    return _is_sql_plugin(plugin_dict) and field_name in SQL_PLUGIN_SENSITIVE_ADDITIONAL_FIELDS


def _is_snowflake_plugin(plugin_dict):
    """Return True when the plugin manifest is a Snowflake action."""
    plugin_type = (plugin_dict or {}).get("type", "")
    return isinstance(plugin_type, str) and plugin_type.lower() == SNOWFLAKE_PLUGIN_TYPE


def _is_yamcs_plugin(plugin_dict):
    """Return True when the plugin manifest is a Yamcs action."""
    plugin_type = (plugin_dict or {}).get("type", "")
    return isinstance(plugin_type, str) and plugin_type.lower() == YAMCS_PLUGIN_TYPE


def _is_microsoft_decision_plugin(plugin_dict):
    """Return True when the plugin manifest is a Microsoft Decision action."""
    plugin_type = (plugin_dict or {}).get("type", "")
    return isinstance(plugin_type, str) and plugin_type.lower() == MICROSOFT_DECISION_PLUGIN_TYPE


def _is_mcp_plugin(plugin_dict):
    """Return True when the plugin manifest is an MCP action."""
    plugin_type = (plugin_dict or {}).get("type", "")
    return isinstance(plugin_type, str) and plugin_type.lower() == MCP_PLUGIN_TYPE


def _is_sensitive_plugin_additional_field(plugin_dict, field_name):
    """Return True when an action additional field should be treated as a secret."""
    return (
        _is_sql_sensitive_additional_field(plugin_dict, field_name)
        or (_is_snowflake_plugin(plugin_dict) and field_name in SNOWFLAKE_SENSITIVE_ADDITIONAL_FIELDS)
        or (_is_yamcs_plugin(plugin_dict) and field_name in YAMCS_SENSITIVE_ADDITIONAL_FIELDS)
    )


def _store_plugin_secret_reference(updated_plugin, existing_plugin, path, secret_name, scope_value, source, scope):
    """Store or preserve a plugin secret reference for the provided nested path."""
    value = _get_nested_dict_value(updated_plugin, path)
    if not value:
        return

    path_label = ".".join(path)

    existing_reference = _get_existing_secret_reference(existing_plugin, path)

    if value == ui_trigger_word:
        if existing_reference:
            if not secret_reference_matches_context(
                existing_reference,
                scope_value=scope_value,
                scope=scope,
                allowed_sources={source},
            ):
                _log_secret_reference_context_mismatch(
                    existing_reference,
                    f"plugin field '{path_label}' existing reference",
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={source},
                )
                raise ValueError(
                    f"Stored Key Vault reference for '{path_label}' no longer matches the expected scope. Re-enter the secret value."
                )
            _set_nested_dict_value(updated_plugin, path, existing_reference)
            _sync_plugin_secret_reminder(
                updated_plugin,
                path,
                existing_reference,
                scope_value,
                source,
                scope,
            )
            return
        raise ValueError(
            f"Stored Key Vault placeholder for '{path_label}' has no existing secret reference. Re-enter the secret value."
        )

    if validate_secret_name_dynamic(value):
        if not secret_reference_matches_context(
            value,
            scope_value=scope_value,
            scope=scope,
            allowed_sources={source},
        ):
            _log_secret_reference_context_mismatch(
                value,
                f"plugin field '{path_label}'",
                scope_value=scope_value,
                scope=scope,
                allowed_sources={source},
            )
            raise ValueError(
                f"Stored Key Vault reference for '{path_label}' does not match the expected scope."
            )
        _set_nested_dict_value(updated_plugin, path, value)
        _sync_plugin_secret_reminder(
            updated_plugin,
            path,
            value,
            scope_value,
            source,
            scope,
        )
        return

    full_secret_name = store_secret_in_key_vault(
        secret_name,
        value,
        scope_value,
        source=source,
        scope=scope,
    )
    _set_nested_dict_value(updated_plugin, path, full_secret_name)
    _sync_plugin_secret_reminder(
        updated_plugin,
        path,
        full_secret_name,
        scope_value,
        source,
        scope,
    )


def _store_mcp_custom_header_references(updated_plugin, existing_plugin, plugin_name, scope_value, scope):
    """Store or preserve MCP custom header values as individual action-addset secrets."""
    additional_fields = updated_plugin.get('additionalFields', {})
    if not isinstance(additional_fields, dict):
        return

    custom_headers = additional_fields.get(MCP_CUSTOM_HEADERS_FIELD, {})
    if not isinstance(custom_headers, dict):
        return

    for header_name, header_value in custom_headers.items():
        if not header_value:
            continue

        path = ('additionalFields', MCP_CUSTOM_HEADERS_FIELD, header_name)
        existing_value = _get_nested_dict_value(existing_plugin or {}, path)
        if header_value == ui_trigger_word:
            if existing_value:
                _set_nested_dict_value(updated_plugin, path, existing_value)
                continue
            raise ValueError(f"MCP custom header '{header_name}' must be re-entered before saving.")

        secret_name = _build_plugin_additional_field_secret_name(
            plugin_name,
            f"mcp-custom-header-{header_name}",
        )
        _store_plugin_secret_reference(
            updated_plugin,
            existing_plugin,
            path,
            secret_name,
            scope_value,
            source="action-addset",
            scope=scope,
        )


def _store_secret_reference(updated, existing, path, secret_name, scope_value, source, scope):
    """Store or preserve a secret reference for a nested object path."""
    value = _get_nested_dict_value(updated, path)
    if value in (None, ""):
        return

    path_label = ".".join(path)
    existing_reference = _get_existing_secret_reference(existing, path)

    if value == ui_trigger_word:
        if existing_reference:
            if not secret_reference_matches_context(
                existing_reference,
                scope_value=scope_value,
                scope=scope,
                allowed_sources={source},
            ):
                _log_secret_reference_context_mismatch(
                    existing_reference,
                    f"field '{path_label}' existing reference",
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={source},
                )
                raise ValueError(
                    f"Stored Key Vault reference for '{path_label}' no longer matches the expected scope. Re-enter the secret value."
                )
            _set_nested_dict_value(updated, path, existing_reference)
            return
        raise ValueError(
            f"Stored Key Vault placeholder for '{path_label}' has no existing secret reference. Re-enter the secret value."
        )

    if validate_secret_name_dynamic(value):
        if not secret_reference_matches_context(
            value,
            scope_value=scope_value,
            scope=scope,
            allowed_sources={source},
        ):
            _log_secret_reference_context_mismatch(
                value,
                f"field '{path_label}'",
                scope_value=scope_value,
                scope=scope,
                allowed_sources={source},
            )
            raise ValueError(
                f"Stored Key Vault reference for '{path_label}' does not match the expected scope."
            )
        _set_nested_dict_value(updated, path, value)
        return

    full_secret_name = store_secret_in_key_vault(
        secret_name,
        value,
        scope_value,
        source=source,
        scope=scope,
    )
    _set_nested_dict_value(updated, path, full_secret_name)


def redact_plugin_secret_values(plugin_dict, redaction_value=REDACTED_SECRET_VALUE):
    """Return a copy of the plugin manifest with secret-bearing values redacted."""
    if not isinstance(plugin_dict, dict):
        return plugin_dict

    redacted = dict(plugin_dict)
    auth = redacted.get("auth", {})
    if isinstance(auth, dict):
        new_auth = dict(auth)
        if new_auth.get("key"):
            new_auth["key"] = redaction_value
        for auth_field in SQL_PLUGIN_SENSITIVE_AUTH_FIELDS:
            if new_auth.get(auth_field):
                new_auth[auth_field] = redaction_value
        redacted["auth"] = new_auth

    additional_fields = redacted.get("additionalFields", {})
    if isinstance(additional_fields, dict):
        new_additional_fields = dict(additional_fields)
        for key, value in additional_fields.items():
            if not value:
                continue
            if _is_mcp_plugin(redacted) and key == MCP_CUSTOM_HEADERS_FIELD and isinstance(value, dict):
                new_additional_fields[key] = {
                    header_name: redaction_value
                    for header_name, header_value in value.items()
                    if header_value
                }
                continue
            if key.endswith("__Secret") or _is_sensitive_plugin_additional_field(redacted, key):
                new_additional_fields[key] = redaction_value
        redacted["additionalFields"] = new_additional_fields

    return redacted


def redact_model_endpoint_secret_values(endpoint_dict, redaction_value=REDACTED_SECRET_VALUE):
    """Return a copy of a model endpoint manifest with secret-bearing auth values redacted."""
    if not isinstance(endpoint_dict, dict):
        return endpoint_dict

    redacted = dict(endpoint_dict)
    auth = redacted.get("auth", {})
    if isinstance(auth, dict):
        new_auth = dict(auth)
        for auth_field in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS:
            if new_auth.get(auth_field):
                new_auth[auth_field] = redaction_value
        redacted["auth"] = new_auth
    models = redacted.get("models")
    if isinstance(models, list):
        redacted["models"] = []
        for model in models:
            if not isinstance(model, dict):
                continue
            redacted_model = dict(model)
            if isinstance(redacted_model.get("persona_markdown"), str):
                redacted_model["persona_markdown"] = redaction_value
            redacted["models"].append(redacted_model)

    return redacted

def retrieve_secret_from_key_vault(secret_name, scope_value, scope="global", source="global"):
    """
    Retrieve a secret from Key Vault using a dynamic name based on source, scope, and scope_value.

    Args:
        secret_name (str): The base name of the secret.
        scope_value (str): The value for the scope (e.g., user id).
        scope (str): The scope (e.g., 'user', 'global').
        source (str): The source (e.g., 'agent', 'plugin').

    Returns:
        str: The value of the retrieved secret.
    Raises:
        Exception: If retrieval fails or configuration is invalid.
    """
    if source not in supported_sources:
        log_event(f"Source '{source}' is not supported. Supported sources: {supported_sources}", level=logging.ERROR)
        raise ValueError(f"Source '{source}' is not supported. Supported sources: {supported_sources}")
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")

    full_secret_name = build_full_secret_name(secret_name, scope_value, source, scope)
    return retrieve_secret_from_key_vault_by_full_name(full_secret_name)

def retrieve_secret_from_key_vault_by_full_name(full_secret_name, *, strict=False):
    """
    Retrieve a secret from Key Vault using a preformatted full secret name.

    Args:
        full_secret_name (str): The full secret name (already formatted).
        strict (bool): Reject recognized references that cannot resolve to a
            nonempty secret value. Plaintext inputs are still returned unchanged.

    Returns:
        str: The value of the retrieved secret.
    Raises:
        ValueError: If strict retrieval cannot resolve a recognized reference.
    """
    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        if strict and validate_secret_name_dynamic(full_secret_name):
            raise ValueError("Unable to resolve the stored Key Vault credential.")
        return full_secret_name

    if not validate_secret_name_dynamic(full_secret_name):
        return full_secret_name

    try:
        key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
        secret_client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())

        retrieved_secret = secret_client.get_secret(full_secret_name)
        value = retrieved_secret.value
        if strict and (
            not isinstance(value, str) or not value.strip()
            or validate_secret_name_dynamic(value)
            or value in (ui_trigger_word, REDACTED_SECRET_VALUE)
        ):
            raise ValueError("Unable to resolve the stored Key Vault credential.")
        log_event("[KEY_VAULT] Stored credential retrieved successfully.", level=logging.INFO, debug_only=True)
        return value
    except Exception:
        log_event("[KEY_VAULT] Unable to retrieve a stored credential.", level=logging.ERROR, debug_only=True)
        if strict:
            raise ValueError("Unable to resolve the stored Key Vault credential.") from None
        return full_secret_name


def resolve_secret_reference_version(full_secret_name):
    """Resolve a dynamic Key Vault secret name to its immutable versioned reference."""
    settings = app_settings_cache.get_settings_cache()
    if not settings.get("enable_key_vault_secret_storage", False):
        return full_secret_name

    key_vault_name = settings.get("key_vault_name", None)
    if not key_vault_name or not validate_secret_name_dynamic(full_secret_name):
        return full_secret_name

    try:
        key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
        secret_client = SecretClient(
            vault_url=key_vault_url,
            credential=get_keyvault_credential(),
        )
        secret = secret_client.get_secret(full_secret_name)
        return getattr(secret, "id", None) or full_secret_name
    except Exception as exc:
        log_event(
            "Failed to resolve Key Vault secret version", extra={"error": str(exc)},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return full_secret_name


def retrieve_secret_from_key_vault_by_reference(secret_reference):
    """Retrieve a dynamic secret name or a version-pinned Key Vault secret URL."""
    reference = str(secret_reference or "").strip()
    parsed_reference = urlparse(reference)
    if not parsed_reference.scheme or not parsed_reference.netloc:
        return retrieve_secret_from_key_vault_by_full_name(reference)

    settings = app_settings_cache.get_settings_cache()
    if not settings.get("enable_key_vault_secret_storage", False):
        return reference
    key_vault_name = settings.get("key_vault_name", None)
    expected_host = f"{key_vault_name}{KEY_VAULT_DOMAIN}".lower() if key_vault_name else ""
    path_parts = [part for part in parsed_reference.path.split("/") if part]
    if (
        parsed_reference.scheme.lower() != "https" or
        parsed_reference.netloc.lower() != expected_host or
        len(path_parts) != 3 or
        path_parts[0].lower() != "secrets"
    ):
        raise ValueError("Key Vault secret reference is not a valid versioned secret URL.")

    try:
        secret_client = SecretClient(
            vault_url=f"https://{key_vault_name}{KEY_VAULT_DOMAIN}",
            credential=get_keyvault_credential(),
        )
        return secret_client.get_secret(path_parts[1], path_parts[2]).value
    except Exception as exc:
        log_event(
            f"Failed to retrieve version-pinned Key Vault secret '{reference}': {str(exc)}",
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        raise
        
def retrieve_secret_direct(secret_name, settings=None):
    """
    Retrieve a secret directly from Key Vault by its exact name, bypassing source/scope name
    validation and the enable_key_vault_secret_storage guard. Use this for infrastructure
    secrets (e.g. Redis key) where the secret name is arbitrary and not controlled by the
    scope_value--source--scope--secret_name convention.

    Args:
        secret_name (str): The exact Key Vault secret name.
        settings (dict, optional): Settings dict to use directly. If None, falls back to
            app_settings_cache.get_settings_cache(). Pass settings explicitly when calling
            before the cache is initialised (e.g. during configure_app_cache bootstrap).

    Returns:
        str: The secret value.

    Raises:
        ValueError: If Key Vault is not configured in settings.
        Exception: If the secret cannot be retrieved.
    """
    # Use provided settings directly when supplied (e.g. during bootstrap before the
    # settings cache is initialised), otherwise fall back to the cache.
    if settings is None:
        settings = app_settings_cache.get_settings_cache()

    
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)

    if not enable_key_vault_secret_storage:
        raise ValueError("Key Vault secret storage is not enabled in settings.")

    key_vault_name = settings.get("key_vault_name", "").strip()
    if not key_vault_name:
        raise ValueError("Key Vault name is not configured in settings (key_vault_name).")
    if not secret_name:
        raise ValueError("secret_name must not be empty.")

    try:
        key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
        # Pass settings through so get_keyvault_credential doesn't call the uninitialised cache.
        secret_client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential(settings=settings))
        retrieved = secret_client.get_secret(secret_name)
        log_event("Secret retrieved successfully from Key Vault.", level=logging.INFO)
        return retrieved.value
    except Exception as e:
        log_event("Failed to retrieve secret from Key Vault", extra={"error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
        raise

def store_secret_in_key_vault(secret_name, secret_value, scope_value, source="global", scope="global"):
    """
    Store a secret in Key Vault using a dynamic name based on source, scope, and scope_value.

    Args:
        secret_name (str): The base name of the secret.
        secret_value (str): The value to store in Key Vault.
        scope_value (str): The value for the scope (e.g., user id).
        source (str): The source (e.g., 'agent', 'plugin').
        scope (str): The scope (e.g., 'user', 'global').

    Returns:
        str: The full secret name used in Key Vault.
    Raises:
        Exception: If storing fails or configuration is invalid.
    """
    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    if not enable_key_vault_secret_storage:
        log_event("Key Vault secret storage is not enabled.", level=logging.WARNING)
        return secret_value

    key_vault_name = settings.get("key_vault_name", None)
    if not key_vault_name:
        log_event("Key Vault name is not configured.", level=logging.ERROR)
        raise ValueError("Key Vault name is not configured.")

    if source not in supported_sources:
        log_event(f"Source '{source}' is not supported. Supported sources: {supported_sources}", level=logging.ERROR)
        raise ValueError(f"Source '{source}' is not supported. Supported sources: {supported_sources}")
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")

    full_secret_name = build_full_secret_name(secret_name, scope_value, source, scope)

    try:
        key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
        secret_client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
        secret_client.set_secret(full_secret_name, secret_value)
        log_event("Secret stored successfully in Key Vault.", level=logging.INFO)
        return full_secret_name
    except Exception as e:
        log_event(
            "[KEY_VAULT] Secret write failed.",
            extra={
                "scope": scope,
                "source": source,
                "error_type": type(e).__name__,
                "status_code": getattr(e, "status_code", None),
            },
            level=logging.ERROR,
        )
        raise KeyVaultSecretStorageError(e) from e

def build_full_secret_name(secret_name, scope_value, source, scope):
    """
    Build the full secret name for Key Vault and check its length.

    Args:
        secret_name (str): The base name of the secret.
        scope_value (str): The value for the scope (e.g., user id).
        source (str): The source (e.g., 'agent', 'plugin').
        scope (str): The scope (e.g., 'user', 'global').

    Returns:
        str: The constructed full secret name.
    Raises:
        ValueError: If the name exceeds 127 characters.
    """
    full_secret_name = f"{clean_name_for_keyvault(scope_value)}--{source}--{scope}--{clean_name_for_keyvault(secret_name)}"
    if not validate_secret_name_dynamic(full_secret_name):
        log_event("The full secret name is invalid.", level=logging.ERROR)
        raise ValueError(f"The full secret name '{full_secret_name}' is invalid.")
    return full_secret_name

def validate_secret_name_dynamic(secret_name):
    """
    Validate a Key Vault secret name using a dynamically built regex based on supported scopes and sources.
    The secret_name and scope_value can be wildcards, but scope and source must match supported lists.

    Args:
        secret_name (str): The full secret name to validate.

    Returns:
        bool: True if valid, False otherwise.
    """
    return parse_secret_name_dynamic(secret_name) is not None

def keyvault_agent_save_helper(
    agent_dict, scope_value, scope="global", existing_agent=None, *, owner_id=None,
    preserve_unchanged=False, reentered_paths=(), staged_names=None,
):
    """Persist explicit replacements; retain legacy masks only as unusable values."""
    owner_id = "global" if scope == "global" else owner_id
    if str(agent_dict.get("id") or "") != str(scope_value or ""):
        raise ValueError("The agent credential identity is invalid.")
    updated = deepcopy(agent_dict)
    updated.pop(AGENT_CREDENTIAL_BINDINGS, None)
    updated.pop(AGENT_CREDENTIAL_STATUS, None)
    settings = app_settings_cache.get_settings_cache()
    replaced_paths = set()
    for path in AGENT_SECRET_LABELS:
        value = credential_value(updated, path)
        if value in (None, ""):
            continue
        binding = agent_credential_scope(scope, owner_id, scope_value, path)
        previous = credential_value(existing_agent, path)
        if not isinstance(value, str):
            raise ValueError("Agent credentials must be text values.")
        is_reference = validate_secret_name_dynamic(value) or bool(re.match(r"^https://[^/]+/secrets/", value, re.I))
        keep = value in AGENT_SECRET_MASKS or is_reference or (
            preserve_unchanged and value == previous and path not in reentered_paths
        )
        if keep:
            if previous in (None, "") or (is_reference and value != previous):
                raise ValueError("Re-enter the agent credential instead of supplying a secret reference.")
            set_credential_value(updated, path, previous)
            if (
                agent_credential_is_ready(existing_agent, path, scope, owner_id)
                and agent_credential_target(existing_agent, path) == agent_credential_target(updated, path)
            ):
                bind_agent_credential(updated, path, scope, owner_id)
            continue
        if settings.get("enable_key_vault_secret_storage"):
            if not settings.get("key_vault_name"):
                raise ValueError("Key Vault is unavailable for storing agent credentials.")
            value = store_secret_in_key_vault(
                f"credential-{uuid.uuid4().hex}", value, binding, source="agent", scope=scope,
            )
            if not secret_reference_matches_context(value, scope_value=binding, scope=scope, allowed_sources={"agent"}):
                raise ValueError("Unable to store the agent credential.")
            if staged_names is not None:
                staged_names.append(value)
            set_credential_value(updated, path, value)
        bind_agent_credential(updated, path, scope, owner_id)
        replaced_paths.add(path)
    if ("azure_agent_apim_gpt_subscription_key",) in replaced_paths:
        updated.pop("azure_apim_gpt_subscription_key", None)
        updated.get(AGENT_CREDENTIAL_BINDINGS, {}).pop("/azure_apim_gpt_subscription_key", None)
    return updated


def keyvault_agent_get_helper(
    agent_dict, scope_value, scope="global", return_type=SecretReturnType.TRIGGER, *,
    owner_id=None, paths=None,
):
    """Mask UI reads without I/O; hydrate only server-bound, explicitly selected slots."""
    owner_id = "global" if scope == "global" else owner_id
    if str(agent_dict.get("id") or "") != str(scope_value or ""):
        raise ValueError("The agent credential identity is invalid.")
    updated = deepcopy(agent_dict)
    status = agent_credential_status(updated, scope, owner_id)
    for path in AGENT_SECRET_LABELS:
        value = credential_value(updated, path)
        if value in (None, ""):
            continue
        if return_type == SecretReturnType.TRIGGER:
            set_credential_value(updated, path, ui_trigger_word)
        elif return_type == SecretReturnType.VALUE and (paths is None or path in paths):
            if not agent_credential_is_ready(updated, path, scope, owner_id):
                raise AgentCredentialReentryRequired(agent_id=scope_value, scope=scope, owner_id=owner_id)
            if validate_secret_name_dynamic(value):
                try:
                    value = resolve_secret_reference_for_context(
                        value,
                        scope_value=agent_credential_scope(scope, owner_id, scope_value, path),
                        scope=scope, allowed_sources={"agent"}, context_label="agent credential",
                    )
                except (ValueError, TypeError) as exc:
                    log_event(
                        "[KEY_VAULT] Agent credential could not be resolved.",
                        extra={"error_type": type(exc).__name__}, level=logging.WARNING,
                    )
                    raise AgentCredentialReentryRequired(agent_id=scope_value, scope=scope, owner_id=owner_id) from None
                if not value or value in AGENT_SECRET_MASKS or validate_secret_name_dynamic(value):
                    raise AgentCredentialReentryRequired(agent_id=scope_value, scope=scope, owner_id=owner_id)
                set_credential_value(updated, path, value)
    if return_type != SecretReturnType.NAME:
        updated.pop(AGENT_CREDENTIAL_BINDINGS, None)
        updated[AGENT_CREDENTIAL_STATUS] = status
    return updated


def keyvault_agent_cleanup_helper(previous, current, scope_value, scope="global", *, owner_id=None):
    """Clean only superseded, newly owner-bound references after a committed save."""
    if not previous:
        return
    candidates = deepcopy(previous)
    for path in AGENT_SECRET_LABELS:
        if credential_value(previous, path) == credential_value(current, path):
            set_credential_value(candidates, path, None)
    try:
        keyvault_agent_delete_helper(candidates, scope_value, scope, owner_id=owner_id)
    except Exception as exc:
        log_event(
            "[KEY_VAULT] Superseded agent credential cleanup failed.",
            extra={"error_type": type(exc).__name__}, level=logging.WARNING,
        )


def keyvault_plugin_save_helper(plugin_dict, scope_value, scope="global", existing_plugin=None):
    """
    For plugin dicts, store the auth.key in Key Vault if auth.type is 'key', 'servicePrincipal', 'basic', or 'connection_string',
    and replace its value with the Key Vault secret name. Also supports dynamic secret storage for any additionalFields key ending with '__Secret',
    along with SQL plugin secret-bearing additional fields such as connection strings and passwords.

    Args:
        plugin_dict (dict): The plugin dictionary to process.
        scope_value (str): The value for the scope (e.g., plugin id).
        scope (str): The scope (e.g., 'user', 'global').
        existing_plugin (dict, optional): Existing stored plugin manifest used to preserve Key Vault references during edit flows.

    Returns:
        dict: A new plugin dict with sensitive values replaced by Key Vault references.
    Raises:
        Exception: If storing a key in Key Vault fails.

    Feature:
        Any key in additionalFields ending with '__Secret' will be stored in Key Vault and replaced with a Key Vault reference.
        This allows plugin writers to dynamically store secrets without custom code.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")
    source = "action"  # Use 'action' for plugins per app convention
    updated = dict(plugin_dict)
    plugin_name = updated.get('name', 'plugin')
    auth = updated.get('auth', {})
    if isinstance(auth, dict):
        auth = dict(auth)
        updated['auth'] = auth
        auth_type = auth.get('type', None)
        if auth_type in supported_action_auth_types and 'key' in auth and auth['key']:
            try:
                _store_plugin_secret_reference(
                    updated,
                    existing_plugin,
                    ('auth', 'key'),
                    plugin_name,
                    scope_value,
                    source,
                    scope,
                )
            except ValueError:
                raise
            except Exception as e:
                log_event(f"Failed to store plugin key in Key Vault: {e}", level=logging.ERROR, exceptionTraceback=True)
                raise RuntimeError(f"Failed to store plugin key in Key Vault: {e}") from e
        else:
            log_event("Auth type does not require Key Vault storage for action", extra={"auth_type": auth_type, "action_name": plugin_name}, level=logging.INFO)

        for auth_field in SQL_PLUGIN_SENSITIVE_AUTH_FIELDS:
            if auth.get(auth_field):
                try:
                    _store_plugin_secret_reference(
                        updated,
                        existing_plugin,
                        ('auth', auth_field),
                        f"{plugin_name}-{auth_field}",
                        scope_value,
                        source,
                        scope,
                    )
                except ValueError:
                    raise
                except Exception as e:
                    log_event(
                        f"Failed to store plugin auth secret '{auth_field}' in Key Vault: {e}",
                        level=logging.ERROR,
                        exceptionTraceback=True,
                    )
                    raise RuntimeError(f"Failed to store plugin auth secret '{auth_field}' in Key Vault: {e}") from e

    # Handle additionalFields dynamic secrets
    additional_fields = updated.get('additionalFields', {})
    if isinstance(additional_fields, dict):
        new_additional_fields = dict(additional_fields)
        updated['additionalFields'] = new_additional_fields
        if _is_mcp_plugin(updated):
            try:
                _store_mcp_custom_header_references(
                    updated,
                    existing_plugin,
                    plugin_name,
                    scope_value,
                    scope,
                )
            except ValueError:
                raise
            except Exception as e:
                log_event(
                    "Failed to store MCP custom header secrets for action", extra={"action_name": plugin_name, "error": str(e)},
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
                raise RuntimeError(f"Failed to store MCP custom header secrets for action '{plugin_name}': {e}") from e

        for k, v in additional_fields.items():
            if not v:
                continue
            if k.endswith('__Secret'):
                addset_source = 'action-addset'
                base_field = k[:-8]  # Remove '__Secret'
                akv_key = _build_plugin_additional_field_secret_name(plugin_name, base_field)
                try:
                    _store_plugin_secret_reference(
                        updated,
                        existing_plugin,
                        ('additionalFields', k),
                        akv_key,
                        scope_value,
                        addset_source,
                        scope,
                    )
                except ValueError:
                    raise
                except Exception as e:
                    log_event(f"Failed to store plugin additionalField secret '{k}' in Key Vault: {e}", level=logging.ERROR, exceptionTraceback=True)
                    raise RuntimeError(f"Failed to store plugin additionalField secret '{k}' in Key Vault: {e}") from e
            elif _is_sensitive_plugin_additional_field(updated, k):
                addset_source = 'action-addset'
                akv_key = _build_plugin_additional_field_secret_name(plugin_name, k)
                try:
                    _store_plugin_secret_reference(
                        updated,
                        existing_plugin,
                        ('additionalFields', k),
                        akv_key,
                        scope_value,
                        addset_source,
                        scope,
                    )
                except ValueError:
                    raise
                except Exception as e:
                    log_event(
                        f"Failed to store plugin additionalField secret '{k}' in Key Vault: {e}",
                        level=logging.ERROR,
                        exceptionTraceback=True,
                    )
                    raise RuntimeError(f"Failed to store plugin additionalField secret '{k}' in Key Vault: {e}") from e
    return updated
# Helper to retrieve plugin secrets from Key Vault
def keyvault_plugin_get_helper(plugin_dict, scope_value, scope="global", return_type=SecretReturnType.TRIGGER):
    """
    For plugin dicts, retrieve secrets from Key Vault for auth.key and any additionalFields key ending with '__Secret'.
    If the value is a Key Vault reference, retrieve the actual secret and replace with ui_trigger_word.

    Args:
        plugin_dict (dict): The plugin dictionary to process.
        scope_value (str): The value for the scope (e.g., plugin id).
        scope (str): The scope (e.g., 'user', 'global').

    Returns:
        dict: A new plugin dict with sensitive values replaced by ui_trigger_word if stored in Key Vault.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")
    updated = dict(plugin_dict)
    plugin_name = updated.get('name', 'plugin')
    auth = updated.get('auth', {})
    if isinstance(auth, dict):
        new_auth = dict(auth)
        auth_updated = False
        for auth_field in ('key', *SQL_PLUGIN_SENSITIVE_AUTH_FIELDS):
            value = auth.get(auth_field)
            if value and validate_secret_name_dynamic(value):
                try:
                    secret_reference_matches_context(
                        value,
                        scope_value=scope_value,
                        scope=scope,
                        allowed_sources={"action"},
                    )
                    if return_type == SecretReturnType.VALUE:
                        new_auth[auth_field] = resolve_secret_reference_for_context(
                            value,
                            scope_value=scope_value,
                            scope=scope,
                            allowed_sources={"action"},
                            context_label=f"action auth field '{auth_field}'",
                        )
                    elif return_type == SecretReturnType.NAME:
                        new_auth[auth_field] = value
                    else:
                        new_auth[auth_field] = ui_trigger_word
                    auth_updated = True
                except Exception as e:
                    log_event("Failed to retrieve action auth field from Key Vault", extra={"action_name": plugin_name, "error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
                    raise Exception(f"Failed to retrieve action {plugin_name} auth field '{auth_field}' from Key Vault: {e}")
        if auth_updated:
            updated['auth'] = new_auth

    additional_fields = updated.get('additionalFields', {})
    if isinstance(additional_fields, dict):
        new_additional_fields = dict(additional_fields)
        if _is_mcp_plugin(updated):
            custom_headers = additional_fields.get(MCP_CUSTOM_HEADERS_FIELD, {})
            if isinstance(custom_headers, dict):
                new_custom_headers = dict(custom_headers)
                for header_name, header_value in custom_headers.items():
                    if not header_value:
                        continue
                    if isinstance(header_value, str) and validate_secret_name_dynamic(header_value):
                        try:
                            if return_type == SecretReturnType.VALUE:
                                new_custom_headers[header_name] = resolve_secret_reference_for_context(
                                    header_value,
                                    scope_value=scope_value,
                                    scope=scope,
                                    allowed_sources={"action-addset"},
                                    context_label=f"MCP custom header '{header_name}'",
                                )
                            elif return_type == SecretReturnType.NAME:
                                new_custom_headers[header_name] = header_value
                            else:
                                new_custom_headers[header_name] = ui_trigger_word
                        except Exception as e:
                            log_event(
                                "Failed to retrieve MCP custom header secret from Key Vault", extra={"error": str(e)},
                                level=logging.ERROR,
                                exceptionTraceback=True,
                            )
                            raise Exception(f"Failed to retrieve MCP custom header secret '{header_name}' from Key Vault: {e}")
                    elif return_type == SecretReturnType.TRIGGER:
                        new_custom_headers[header_name] = ui_trigger_word
                new_additional_fields[MCP_CUSTOM_HEADERS_FIELD] = new_custom_headers

        for k, v in additional_fields.items():
            if (k.endswith('__Secret') or _is_sensitive_plugin_additional_field(updated, k)) and v and validate_secret_name_dynamic(v):
                try:
                    secret_reference_matches_context(
                        v,
                        scope_value=scope_value,
                        scope=scope,
                        allowed_sources={"action-addset"},
                    )
                    if return_type == SecretReturnType.VALUE:
                        new_additional_fields[k] = resolve_secret_reference_for_context(
                            v,
                            scope_value=scope_value,
                            scope=scope,
                            allowed_sources={"action-addset"},
                            context_label=f"action additional field '{k}'",
                        )
                    elif return_type == SecretReturnType.NAME:
                        new_additional_fields[k] = v
                    else:
                        new_additional_fields[k] = ui_trigger_word
                except Exception as e:
                    log_event(f"Failed to retrieve action additionalField secret '{k}' from Key Vault: {e}", level=logging.ERROR, exceptionTraceback=True)
                    raise Exception(f"Failed to retrieve action additionalField secret '{k}' from Key Vault: {e}")
        updated['additionalFields'] = new_additional_fields
    return updated


def _refuse_foreign_model_endpoint_references(endpoint_dict, existing_endpoint, scope):
    """In the endpoint-keyed scopes, accept only the endpoint's own stored references.

    Group and user secret names carry the endpoint id but no workspace, so a
    reference that passes ``secret_reference_matches_context`` may still name the
    credential of another group's or user's endpoint with the same id. A
    reference-shaped value is therefore accepted only when it equals this
    endpoint's existing stored reference for that field. The check runs even with
    Key Vault storage off, so a borrowed name can never be stored inline and become
    resolvable once storage is turned on.
    """
    auth = (endpoint_dict or {}).get("auth") if isinstance(endpoint_dict, dict) else None
    if scope not in MODEL_ENDPOINT_ENDPOINT_KEYED_SCOPES or not isinstance(auth, dict):
        return
    for auth_field in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS:
        value = auth.get(auth_field)
        if not isinstance(value, str) or not validate_secret_name_dynamic(value):
            continue
        if value == _get_existing_secret_reference(existing_endpoint, ("auth", auth_field)):
            continue
        log_event(
            "[KEY_VAULT] Rejected a model endpoint secret reference that is not the endpoint's stored credential.",
            extra={"scope": scope, "auth_field": auth_field},
            level=logging.WARNING,
        )
        raise ValueError(
            f"Stored Key Vault reference for model endpoint '{auth_field}' is not this endpoint's stored credential. Re-enter the secret value."
        )


def keyvault_model_endpoint_save_helper(endpoint_dict, scope_value, scope="global", existing_endpoint=None, *, stage_new_secrets=False):
    """Store model endpoint auth secrets in Key Vault and replace them with references.

    In the group and user scopes (``MODEL_ENDPOINT_ENDPOINT_KEYED_SCOPES``) a
    reference is accepted only when it is the endpoint's own stored one, and a new
    value is always stored under a fresh staged name, never the deterministic name
    another workspace's endpoint with the same id could hold. Global callers are
    unchanged. A refused value raises ``ValueError``.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")
    _refuse_foreign_model_endpoint_references(endpoint_dict, existing_endpoint, scope)

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return endpoint_dict

    updated = dict(endpoint_dict)
    auth = updated.get("auth", {})
    if not isinstance(auth, dict):
        return updated

    updated_auth = dict(auth)
    updated["auth"] = updated_auth
    auth_type = (updated_auth.get("type") or "managed_identity").lower()
    source = "model-endpoint"

    for auth_field, supported_auth_types in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS.items():
        existing_reference = _get_existing_secret_reference(existing_endpoint, ("auth", auth_field))
        value = updated_auth.get(auth_field)

        if auth_type not in supported_auth_types:
            updated_auth.pop(auth_field, None)
            continue

        if value in (None, ""):
            if existing_reference:
                updated_auth[auth_field] = existing_reference
            else:
                updated_auth.pop(auth_field, None)
            continue

        if value == ui_trigger_word:
            if existing_reference:
                updated_auth[auth_field] = existing_reference
            else:
                raise ValueError(
                    f"Stored Key Vault placeholder for model endpoint '{auth_field}' has no existing secret reference. Re-enter the secret value."
                )
            continue

        if validate_secret_name_dynamic(value):
            if not secret_reference_matches_context(
                value,
                scope_value=scope_value,
                scope=scope,
                allowed_sources={source},
            ):
                _log_secret_reference_context_mismatch(
                    value,
                    f"model endpoint auth field '{auth_field}'",
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={source},
                )
                raise ValueError(
                    f"Stored Key Vault reference for model endpoint '{auth_field}' does not match the expected scope."
                )
            updated_auth[auth_field] = value
            continue

        secret_name = _build_model_endpoint_secret_name(auth_field)
        if stage_new_secrets or scope in MODEL_ENDPOINT_ENDPOINT_KEYED_SCOPES:
            # A losing import must not overwrite the secret used by another
            # worker's committed connection, and in the endpoint-keyed scopes a
            # deterministic name could belong to another workspace's endpoint with
            # the same id. The owner/scope remain unchanged.
            prefix = f"{clean_name_for_keyvault(str(scope_value))}--{source}--{scope}--"
            available = 127 - len(prefix)
            if available < 18:
                raise ValueError("The model endpoint identifier is too long to stage credentials safely.")
            secret_name = f"s-{uuid.uuid4().hex[:available - 2]}"
        updated_auth[auth_field] = store_secret_in_key_vault(
            secret_name,
            value,
            scope_value,
            source=source,
            scope=scope,
        )

    return updated


def keyvault_model_endpoint_get_helper(
    endpoint_dict, scope_value, scope="global", return_type=SecretReturnType.TRIGGER, *, strict=False,
):
    """Resolve endpoint secrets, with optional fail-closed backend hydration.

    ``strict`` only affects VALUE retrieval. NAME/TRIGGER and plaintext values
    keep their legacy behavior, including when Key Vault storage is disabled.

    VALUE hydration is the step every consumer of a stored endpoint takes before
    calling it, so for group and user endpoints it also applies the application
    identity rule (``functions_model_endpoint_app_identity``): an endpoint that would
    send the application's token to a disallowed host or audience fails closed with
    ``ApplicationIdentityPolicyError``, whether or not Key Vault storage is on.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.ERROR)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")
    if return_type == SecretReturnType.VALUE and scope in MODEL_ENDPOINT_ENDPOINT_KEYED_SCOPES:
        # Deferred so the rule, and the settings helpers it reads, load only when a
        # group or user endpoint is hydrated for use; this helper's importers and its
        # import-time dependencies are otherwise unchanged.
        from functions_model_endpoint_app_identity import resolve_application_identity_for_use

        endpoint_dict = resolve_application_identity_for_use(endpoint_dict, scope)

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not (strict and return_type == SecretReturnType.VALUE) and (
        not enable_key_vault_secret_storage or not key_vault_name
    ):
        return endpoint_dict

    updated = dict(endpoint_dict)
    auth = updated.get("auth", {})
    if not isinstance(auth, dict):
        return updated

    updated_auth = dict(auth)
    auth_updated = False
    for auth_field in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS:
        value = updated_auth.get(auth_field)
        if strict and return_type == SecretReturnType.VALUE and value in (ui_trigger_word, REDACTED_SECRET_VALUE):
            raise ValueError("Unable to resolve the stored Key Vault credential.")
        if not value or not validate_secret_name_dynamic(value):
            continue
        if return_type == SecretReturnType.VALUE:
            updated_auth[auth_field] = retrieve_secret_from_key_vault_by_full_name(
                value, **({"strict": True} if strict else {}),
            )
        elif return_type == SecretReturnType.NAME:
            updated_auth[auth_field] = value
        else:
            updated_auth[auth_field] = ui_trigger_word
        auth_updated = True

    if auth_updated:
        updated["auth"] = updated_auth
    return updated


def keyvault_model_endpoint_delete_helper(endpoint_dict, scope_value, scope="global"):
    """Delete Key Vault-backed model endpoint auth secrets referenced by an endpoint."""
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return endpoint_dict

    auth = endpoint_dict.get("auth", {})
    if not isinstance(auth, dict):
        return endpoint_dict

    key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
    client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
    for auth_field in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS:
        secret_name = auth.get(auth_field)
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        try:
            log_event(
                "Deleting model endpoint auth secret", extra={"scope": scope, "scope_id": scope_value},
                level=logging.INFO,
            )
            client.begin_delete_secret(secret_name)
        except Exception as e:
            log_event(
                "Error deleting model endpoint auth secret", extra={"scope": scope, "scope_id": scope_value, "error": str(e)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            raise RuntimeError("Unable to remove the model endpoint credential from Key Vault.") from e

    return endpoint_dict


def keyvault_model_endpoint_cleanup_helper(previous_endpoint, current_endpoint, scope_value, scope="global"):
    """Delete obsolete Key Vault-backed endpoint auth secrets that are no longer referenced."""
    previous_auth = (previous_endpoint or {}).get("auth", {})
    current_auth = (current_endpoint or {}).get("auth", {})
    if not isinstance(previous_auth, dict) or not isinstance(current_auth, dict):
        return current_endpoint

    obsolete_auth = {}
    for auth_field in MODEL_ENDPOINT_SENSITIVE_AUTH_FIELDS:
        previous_secret = previous_auth.get(auth_field)
        current_secret = current_auth.get(auth_field)
        if previous_secret and validate_secret_name_dynamic(previous_secret) and previous_secret != current_secret:
            obsolete_auth[auth_field] = previous_secret

    if obsolete_auth:
        keyvault_model_endpoint_delete_helper({"auth": obsolete_auth}, scope_value, scope=scope)

    return current_endpoint


# The two secret-reference fields a workspace identity's auth block can carry.
WORKSPACE_IDENTITY_SENSITIVE_AUTH_FIELDS = ("password_secret_name", "secret_secret_name")


def keyvault_identity_delete_helper(auth_dict, scope_value, scope="group"):
    """Best-effort delete of Key Vault-backed workspace identity auth secrets.

    A workspace identity delete or auth-type change removes the stored secret, but
    a Key Vault failure must never fail the Cosmos write that already committed, so
    each delete is logged and swallowed rather than raised (unlike the model
    endpoint helper). Only values that are valid Key Vault references are deleted;
    inline plaintext (Key Vault storage off) is left alone.

    Args:
        auth_dict (dict): The identity ``auth`` block whose secret references to delete.
        scope_value (str): The scope value the secret was stored under (the scope id).
        scope (str): The Key Vault scope (e.g. ``group``).

    Returns:
        dict: The original ``auth_dict``.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        return auth_dict

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return auth_dict

    auth = auth_dict if isinstance(auth_dict, dict) else {}
    for auth_field in WORKSPACE_IDENTITY_SENSITIVE_AUTH_FIELDS:
        secret_name = auth.get(auth_field)
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        try:
            key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
            client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
            client.begin_delete_secret(secret_name)
            log_event(
                "Deleting workspace identity secret", extra={"scope": scope, "scope_id": scope_value},
                level=logging.INFO,
            )
        except Exception as e:
            log_event(
                "[KEY_VAULT] Unable to remove a workspace identity secret.",
                extra={
                    "scope": scope,
                    "auth_field": auth_field,
                    "error_type": type(e).__name__,
                    "status_code": getattr(e, "status_code", None),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )

    return auth_dict


def keyvault_identity_cleanup_helper(previous_auth, current_auth, scope_value, scope="group"):
    """Delete obsolete workspace identity secrets no longer referenced after a write.

    Only a reference that changed (an auth-type switch supersedes the previous
    field) is deleted. A same-field update mints a new version under the same
    conventional name, so its reference is unchanged and kept.
    """
    previous_auth = previous_auth if isinstance(previous_auth, dict) else {}
    current_auth = current_auth if isinstance(current_auth, dict) else {}

    obsolete_auth = {}
    for auth_field in WORKSPACE_IDENTITY_SENSITIVE_AUTH_FIELDS:
        previous_secret = previous_auth.get(auth_field)
        current_secret = current_auth.get(auth_field)
        if previous_secret and validate_secret_name_dynamic(previous_secret) and previous_secret != current_secret:
            obsolete_auth[auth_field] = previous_secret

    if obsolete_auth:
        keyvault_identity_delete_helper(obsolete_auth, scope_value, scope=scope)

    return current_auth


def keyvault_identity_discard_staged_helper(secret_names, scope_value, scope="group"):
    """Best-effort delete of freshly staged workspace identity secrets.

    A native conditional create or update stages each new secret value under a
    fresh name before the Cosmos write, so that a refused write (an etag conflict
    or a record deleted mid-flight) never changes the credential the stored
    reference still points at. When the write is refused the staged names are
    orphans, so delete them. Like the delete/cleanup helpers this is best effort:
    every delete, and even building the client, is logged and swallowed so cleanup
    can never turn a refusal into a 500.

    Args:
        secret_names (Iterable[str]): Full Key Vault names staged this call.
        scope_value (str): The scope value the secrets were stored under.
        scope (str): The Key Vault scope (e.g. ``group``).
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        return

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return

    for secret_name in secret_names or []:
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        try:
            key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
            client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
            client.begin_delete_secret(secret_name)
            log_event(
                "Discarding a staged workspace identity secret", extra={"scope": scope, "scope_id": scope_value},
                level=logging.INFO,
            )
        except Exception as e:
            log_event(
                "[KEY_VAULT] Unable to discard a staged workspace identity secret.",
                extra={
                    "scope": scope,
                    "error_type": type(e).__name__,
                    "status_code": getattr(e, "status_code", None),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )


# The two secret-reference fields a File Sync source's auth block can carry.
FILE_SYNC_SENSITIVE_AUTH_FIELDS = ("password_secret_name", "secret_secret_name")


def keyvault_file_sync_delete_helper(auth_dict, scope_value, scope="group"):
    """Best-effort delete of Key Vault-backed File Sync source auth secrets.

    Used by the cleanup helper to drop a superseded secret reference after a native
    conditional write commits. A Key Vault failure must never fail the Cosmos write
    that already committed, so each delete is logged and swallowed. Only values that
    are valid Key Vault references are deleted; inline plaintext (Key Vault storage
    off) is left alone.

    Args:
        auth_dict (dict): The source ``auth`` block whose secret references to delete.
        scope_value (str): The scope value the secret was stored under (the scope id).
        scope (str): The Key Vault scope (e.g. ``group``).

    Returns:
        dict: The original ``auth_dict``.
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        return auth_dict

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return auth_dict

    auth = auth_dict if isinstance(auth_dict, dict) else {}
    for auth_field in FILE_SYNC_SENSITIVE_AUTH_FIELDS:
        secret_name = auth.get(auth_field)
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        try:
            key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
            client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
            client.begin_delete_secret(secret_name)
            log_event(
                "Deleting File Sync source secret", extra={"scope": scope, "scope_id": scope_value},
                level=logging.INFO,
            )
        except Exception as e:
            log_event(
                "[KEY_VAULT] Unable to remove a File Sync source secret.",
                extra={
                    "scope": scope,
                    "auth_field": auth_field,
                    "error_type": type(e).__name__,
                    "status_code": getattr(e, "status_code", None),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )

    return auth_dict


def keyvault_file_sync_cleanup_helper(previous_auth, current_auth, scope_value, scope="group"):
    """Delete obsolete File Sync source secrets no longer referenced after a write.

    A native write stages new values under fresh names, so after it commits the
    previous field's reference is superseded whenever it changed. Only a reference
    that changed is deleted; an unchanged reference (a field the write did not
    touch) is kept.
    """
    previous_auth = previous_auth if isinstance(previous_auth, dict) else {}
    current_auth = current_auth if isinstance(current_auth, dict) else {}

    obsolete_auth = {}
    for auth_field in FILE_SYNC_SENSITIVE_AUTH_FIELDS:
        previous_secret = previous_auth.get(auth_field)
        current_secret = current_auth.get(auth_field)
        if previous_secret and validate_secret_name_dynamic(previous_secret) and previous_secret != current_secret:
            obsolete_auth[auth_field] = previous_secret

    if obsolete_auth:
        keyvault_file_sync_delete_helper(obsolete_auth, scope_value, scope=scope)

    return current_auth


def keyvault_file_sync_discard_staged_helper(secret_names, scope_value, scope="group"):
    """Best-effort delete of freshly staged File Sync source secrets.

    A native conditional create or update stages each new secret under a fresh name
    before the Cosmos write, so a refused write (an etag or config conflict, or a
    record deleted mid-flight) never rotates the credential the stored reference
    still points at. When the write is refused the staged names are orphans, so
    delete them. Like the delete/cleanup helpers this is best effort: every delete,
    and even building the client, is logged and swallowed so cleanup can never turn
    a refusal into a 500.

    Args:
        secret_names (Iterable[str]): Full Key Vault names staged this call.
        scope_value (str): The scope value the secrets were stored under.
        scope (str): The Key Vault scope (e.g. ``group``).
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        return

    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        return

    for secret_name in secret_names or []:
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        try:
            key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
            client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
            client.begin_delete_secret(secret_name)
            log_event(
                "Discarding a staged File Sync source secret", extra={"scope": scope, "scope_id": scope_value},
                level=logging.INFO,
            )
        except Exception as e:
            log_event(
                "[KEY_VAULT] Unable to discard a staged File Sync source secret.",
                extra={
                    "scope": scope,
                    "error_type": type(e).__name__,
                    "status_code": getattr(e, "status_code", None),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )


# Helper to delete plugin secrets from Key Vault
def keyvault_plugin_delete_helper(plugin_dict, scope_value, scope="global"):
    """
    For plugin dicts, delete secrets from Key Vault for auth.key and any additionalFields key ending with '__Secret'.
    Only deletes if the value is a Key Vault reference.

    Args:
        plugin_dict (dict): The plugin dictionary to process.
        scope_value (str): The value for the scope (e.g., plugin id).
        scope (str): The scope (e.g., 'user', 'global').

    Returns:
        plugin_dict (dict): The original plugin dict.
    Raises:
    """
    if scope not in supported_scopes:
        log_event(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}", level=logging.WARNING)
        raise ValueError(f"Scope '{scope}' is not supported. Supported scopes: {supported_scopes}")
    settings = app_settings_cache.get_settings_cache()
    enable_key_vault_secret_storage = settings.get("enable_key_vault_secret_storage", False)
    key_vault_name = settings.get("key_vault_name", None)
    if not enable_key_vault_secret_storage or not key_vault_name:
        log_event("Key Vault secret storage is not enabled or key vault name is missing.", level=logging.WARNING)
        return plugin_dict
    plugin_name = plugin_dict.get('name', 'plugin')
    auth = plugin_dict.get('auth', {})
    if isinstance(auth, dict):
        for auth_field in ('key', *SQL_PLUGIN_SENSITIVE_AUTH_FIELDS):
            secret_name = auth.get(auth_field)
            if secret_name and validate_secret_name_dynamic(secret_name):
                if not secret_reference_matches_context(
                    secret_name,
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={"action"},
                ):
                    _log_secret_reference_context_mismatch(
                        secret_name,
                        f"action auth field '{auth_field}' deletion",
                        scope_value=scope_value,
                        scope=scope,
                        allowed_sources={"action"},
                    )
                    continue
                try:
                    key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
                    log_event("Deleting action auth secret", extra={"action_name": plugin_name, "scope": scope, "scope_id": scope_value}, level=logging.INFO)
                    client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
                    client.begin_delete_secret(secret_name)
                except Exception as e:
                    log_event("Error deleting action auth secret", extra={"action_name": plugin_name, "error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
                    raise Exception(f"Error deleting action auth secret '{auth_field}' for action '{plugin_name}': {e}")

    additional_fields = plugin_dict.get('additionalFields', {})
    if isinstance(additional_fields, dict):
        if _is_mcp_plugin(plugin_dict):
            custom_headers = additional_fields.get(MCP_CUSTOM_HEADERS_FIELD, {})
            if isinstance(custom_headers, dict):
                for header_name, header_value in custom_headers.items():
                    if not header_value or not validate_secret_name_dynamic(header_value):
                        continue
                    if not secret_reference_matches_context(
                        header_value,
                        scope_value=scope_value,
                        scope=scope,
                        allowed_sources={"action-addset"},
                    ):
                        _log_secret_reference_context_mismatch(
                            header_value,
                            f"MCP custom header '{header_name}' deletion",
                            scope_value=scope_value,
                            scope=scope,
                            allowed_sources={"action-addset"},
                        )
                        continue
                    try:
                        key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
                        log_event(
                            "Deleting MCP custom header secret", extra={"action_name": plugin_name, "scope": scope, "scope_id": scope_value},
                            level=logging.INFO,
                        )
                        client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
                        client.begin_delete_secret(header_value)
                    except Exception as e:
                        log_event(
                            "Error deleting MCP custom header secret", extra={"action_name": plugin_name, "error": str(e)},
                            level=logging.ERROR,
                            exceptionTraceback=True,
                        )
                        raise Exception(f"Error deleting MCP custom header secret '{header_name}' for action '{plugin_name}': {e}")

        for k, v in additional_fields.items():
            if (k.endswith('__Secret') or _is_sensitive_plugin_additional_field(plugin_dict, k)) and v and validate_secret_name_dynamic(v):
                if not secret_reference_matches_context(
                    v,
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={"action-addset"},
                ):
                    _log_secret_reference_context_mismatch(
                        v,
                        f"action additional field '{k}' deletion",
                        scope_value=scope_value,
                        scope=scope,
                        allowed_sources={"action-addset"},
                    )
                    continue
                try:
                    key_vault_url = f"https://{key_vault_name}{KEY_VAULT_DOMAIN}"
                    log_event("Deleting action additionalField secret", extra={"action_name": plugin_name, "scope": scope, "scope_id": scope_value}, level=logging.INFO)
                    client = SecretClient(vault_url=key_vault_url, credential=get_keyvault_credential())
                    client.begin_delete_secret(v)
                except Exception as e:
                    log_event("Error deleting action additionalField secret", extra={"action_name": plugin_name, "error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
                    raise Exception(f"Error deleting action additionalField secret '{k}' for action '{plugin_name}': {e}")
    return plugin_dict

# Helper to delete agent secrets from Key Vault
def keyvault_agent_delete_helper(agent_dict, scope_value, scope="global", *, owner_id=None):
    """Never delete a legacy or foreign reference through the application identity."""
    owner_id = "global" if scope == "global" else owner_id
    settings = app_settings_cache.get_settings_cache()
    if not settings.get("enable_key_vault_secret_storage") or not settings.get("key_vault_name"):
        return agent_dict
    for path in AGENT_SECRET_LABELS:
        secret_name = credential_value(agent_dict, path)
        if not secret_name or not validate_secret_name_dynamic(secret_name):
            continue
        if not agent_credential_is_ready(agent_dict, path, scope, owner_id) or not secret_reference_matches_context(
            secret_name, scope_value=agent_credential_scope(scope, owner_id, scope_value, path),
            scope=scope, allowed_sources={"agent"},
        ):
            log_event("[KEY_VAULT] Skipped untrusted legacy agent credential cleanup.", level=logging.WARNING)
            continue
        client = SecretClient(
            vault_url=f"https://{settings['key_vault_name']}{KEY_VAULT_DOMAIN}",
            credential=get_keyvault_credential(),
        )
        client.begin_delete_secret(secret_name)
    return agent_dict

def get_keyvault_credential(settings=None, **credential_options):
    """
    Get the Key Vault credential using DefaultAzureCredential, optionally with a managed identity client ID.

    Args:
        settings (dict, optional): Settings dict to use directly. If None, falls back to
            app_settings_cache.get_settings_cache(). Pass settings explicitly when calling
            before the cache is initialised (e.g. during configure_app_cache bootstrap).
        credential_options: Optional SDK timeouts/retry limits for bounded diagnostics.

    Returns:
        DefaultAzureCredential: The credential object for Key Vault access.
    """
    if settings is None:
        settings = app_settings_cache.get_settings_cache()

    return DefaultAzureCredential(
        managed_identity_client_id=settings.get("key_vault_identity") or None,
        **credential_options,
    )

def clean_name_for_keyvault(name):
    """
    Clean a name to be used as a Key Vault secret name by removing invalid characters and truncating to 127 characters.

    Args:
        name (str): The name to clean.

    Returns:
        str: The cleaned name.
    """
    # Remove invalid characters
    cleaned_name = re.sub(r"[^a-zA-Z0-9-]", "-", name)
    # Truncate to 127 characters
    return cleaned_name[:127]
