# route_frontend_admin_settings.py

import copy
import os
import re

from azure.core.exceptions import AzureError

import json
import logging
from functions_debug import debug_print
from functions_group_assignment_ids import normalize_group_workflow_allowed_group_ids
from functions_model_endpoint_identity_header import (
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
    normalize_model_endpoint_identity_header_name,
    normalize_model_endpoint_identity_header_value_type,
)
from config import *
from flask import flash, redirect, render_template, session, url_for
from functions_documents import *
from functions_authentication import *
from flask import current_app, jsonify, request
from admin_settings_fields import get_field_definition

from functions_keyvault import keyvault_model_endpoint_cleanup_helper, keyvault_model_endpoint_delete_helper, keyvault_model_endpoint_save_helper
from functions_model_persona import validate_model_persona_settings_document
from functions_keyvault_errors import KeyVaultSecretStorageError
from functions_landing_layout import normalize_landing_alignment, normalize_landing_content_width
from functions_model_endpoint_types import resolve_model_endpoint_request_model
from functions_model_endpoint_validation import (
    ModelEndpointValidationError,
    validate_custom_model_endpoints,
)
from functions_speech_connections import reresolve_speech_selections
from functions_settings import *
from model_endpoint_ca_bundles import CABundleError
from functions_appinsights import log_event
from functions_artifact_revision_limit import clamp_artifact_revision_limit
from functions_model_endpoint_providers import get_model_endpoint_provider_ui_options
from functions_ai_connections import (
    AIConnectionError,
    EMBEDDINGS_CAPABILITY,
    EMBEDDING_SELECTION_KEY,
    IMAGE_SELECTION_KEY,
    embedding_settings_use_connections,
    filter_model_endpoints_by_capability,
    image_settings_use_connections,
    resolve_capability_model_selection,
)
from functions_ai_connection_migration import (
    preserve_legacy_embedding_form_settings,
    preserve_legacy_image_form_settings,
)
from functions_embedding_compatibility import preflight_embedding_settings, read_embedding_settings
from functions_content_safety import (
    normalize_content_safety_category_threshold,
    normalize_content_safety_violation_message,
)
from functions_chat_content_checks import chat_content_form_updates
from functions_rate_limit import normalize_rate_limit_message
from functions_review_assist import normalize_admin_review_guidance
from functions_azure_maps_lookup_limits import LOOKUP_LIMIT_DEFAULTS, normalize_lookup_limit
from functions_map_layers import TILE_LIMIT_DEFAULTS, normalize_tile_limit
from geospatial_settings import normalize_feature_limit, normalize_vertex_limit
from planetary_computer_settings import normalize_scene_limit
from shared_map_settings import normalize_map_server_audience, normalize_map_server_url
from functions_mcp_server_config import (
    check_inbound_mcp_easy_auth_exclusions,
    INBOUND_MCP_SETTINGS_DEFAULTS,
    ensure_inbound_mcp_default_tenant_entry,
    inbound_mcp_entry_values,
    is_mcp_ui_enabled,
    normalize_inbound_mcp_list,
    normalize_inbound_mcp_settings,
    normalize_inbound_mcp_single_value,
    normalize_inbound_mcp_value_entries,
)
from functions_mcp_server_registry import get_inbound_mcp_tool_registry
from functions_file_sync import FILE_SYNC_DEFAULTS, get_file_sync_config
from functions_source_review import SOURCE_REVIEW_DEFAULTS, get_source_review_config, get_source_review_runtime_capabilities, normalize_source_review_js_rendering_enabled, parse_source_review_list, peek_source_review_runtime_capabilities
from functions_control_center_schedule import (
    calculate_next_control_center_auto_refresh_run,
    get_control_center_auto_refresh_schedule,
    resolve_control_center_auto_refresh_settings,
)
from functions_logging_timers import resolve_logging_timer_settings
from functions_cosmos_throughput import (
    get_cached_cosmos_throughput_status,
    get_cosmos_resource_config,
    get_cosmos_throughput_setting_keys,
    normalize_cosmos_throughput_settings,
    validate_cosmos_throughput_policy_settings,
)
from functions_branding_images import (
    prepare_favicon_image_for_storage,
    prepare_logo_image_for_storage,
)
from functions_activity_logging import log_web_search_consent_acceptance, log_general_admin_action, log_governance_change
from functions_notifications import broadcast_system_notification
from functions_logging import *
from functions_document_actions import normalize_document_action_capabilities
from functions_model_capabilities import ModelTokenBudgetError, is_vision_capable_model
from functions_m365_transport import M365ProviderError, normalize_m365_transport_settings
from functions_m365_connections import ensure_m365_workflow_encryption_key
from functions_orchestration_registry import (
    build_capability_client_projection,
    capabilities_for_contract,
    effective_capability_ids,
)
from functions_ai_notice import (
    normalize_ai_notice_frequency,
    normalize_ai_notice_message,
)
from functions_terms_of_use import (
    TERMS_OF_USE_DEFAULT_REDIRECT,
    TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH,
    TERMS_OF_USE_MAX_MESSAGE_LENGTH,
    TERMS_OF_USE_MAX_TITLE_LENGTH,
    normalize_terms_of_use_frequency,
    normalize_terms_of_use_redirect_url,
    normalize_terms_of_use_text,
)
from functions_terms_of_use_config import format_terms_of_use_version, get_terms_of_use_config
from functions_upload_limits import normalize_upload_limit_settings
from swagger_wrapper import swagger_route, get_auth_security
from datetime import datetime, timedelta, timezone
from admin_settings_int_utils import safe_int_with_source
from functions_personal_workflows import (
    WORKFLOW_TASK_LIMIT_DEFAULT,
    WORKFLOW_TASK_LIMIT_MAX,
    WORKFLOW_TASK_LIMIT_MIN,
)
from functions_workflow_limits import (
    WorkflowLoopLimitError,
    get_workflow_max_loop_items,
    get_workflow_max_repeat_iterations,
    get_workflow_min_schedule_interval_seconds,
    validate_workflow_max_loop_items,
    validate_workflow_max_repeat_iterations,
    validate_workflow_min_schedule_interval_seconds,
)
from support_menu_config import (
    get_admin_latest_feature_release_groups_for_settings,
    get_support_latest_feature_catalog,
    get_support_latest_feature_release_groups,
    get_support_latest_feature_release_groups_for_settings,
    has_visible_support_latest_features,
    normalize_support_latest_features_visibility,
)

# Names other modules take from this one, through `from route_frontend_admin_settings import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_frontend_admin_settings",
]


AGENTS_PAGE_DEFAULTS = {
    'agents_page_title': 'Find your next AI partner',
    'agents_page_subtitle': 'Explore specialized agents built to accelerate how you work.',
    'agents_page_hero_color_mode': 'single',
    'agents_page_hero_primary_color': '#0f172a',
    'agents_page_hero_secondary_color': '#1e293b',
    'agents_page_disclaimer_markdown': '',
    'agents_page_show_instructions_in_details': True,
    'agents_page_promoted_popular_agents': [],
    'agents_page_promoted_popular_order': 'before',
    'agents_page_promoted_popular_tag_enabled': True,
    'agents_page_promoted_popular_tag_label': AGENTS_PAGE_PROMOTED_POPULAR_TAG_LABEL_DEFAULT,
}
HEX_COLOR_PATTERN = re.compile(r'^#[0-9a-fA-F]{6}$')
AZURE_SUBSCRIPTION_ID_PATTERN = re.compile(
    r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
)
AZURE_CLI_CLOUD_NAMES_BY_ENVIRONMENT = {
    'public': 'AzureCloud',
    'usgovernment': 'AzureUSGovernment',
}


def allowed_file(filename, allowed_extensions):
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in allowed_extensions

def normalize_agents_page_color(value, fallback):
    candidate = str(value or '').strip()
    fallback_value = fallback if HEX_COLOR_PATTERN.fullmatch(str(fallback or '')) else '#0f172a'
    return candidate if HEX_COLOR_PATTERN.fullmatch(candidate) else fallback_value

def normalize_agents_page_color_mode(value):
    return 'two_tone' if str(value or '').strip() == 'two_tone' else 'single'

def normalize_agents_page_text(value, fallback, max_length):
    candidate = str(value or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not candidate:
        candidate = fallback
    return candidate[:max_length]

def escape_powershell_single_quoted_value(value):
    """Return a PowerShell single-quoted string literal for non-secret deployment hints."""
    return f"'{str(value or '').replace(chr(39), chr(39) + chr(39))}'"


def escape_powershell_array(values):
    """Return a PowerShell array literal for non-secret deployment hints."""
    normalized_values = normalize_inbound_mcp_list(values)
    if not normalized_values:
        return '@()'
    return '@(' + ', '.join(escape_powershell_single_quoted_value(value) for value in normalized_values) + ')'


def get_app_service_subscription_hint():
    """Best-effort subscription id derived from App Service environment metadata."""
    for env_name in ('WEBSITE_OWNER_NAME', 'AZURE_SUBSCRIPTION_ID', 'SUBSCRIPTION_ID'):
        candidate = str(os.getenv(env_name) or '')
        match = AZURE_SUBSCRIPTION_ID_PATTERN.search(candidate)
        if match:
            return match.group(0)
    return ''


def get_inbound_mcp_easy_auth_script_context(settings=None):
    """Build non-secret deployment hints for the inbound MCP Easy Auth script."""
    settings = settings if isinstance(settings, dict) else {}
    normalized_azure_environment = str(AZURE_ENVIRONMENT or 'public').strip().lower() or 'public'
    resource_manager_endpoint = str(resource_manager or CUSTOM_RESOURCE_MANAGER_URL_VALUE or '').strip().rstrip('/')
    app_name = str(os.getenv('WEBSITE_SITE_NAME') or '').strip()
    resource_group = str(os.getenv('WEBSITE_RESOURCE_GROUP') or '').strip()
    tenant_id = str(TENANT_ID or '').strip()
    subscription_id = get_app_service_subscription_hint()
    simplechat_api_client_id = str(CLIENT_ID or '').strip()
    required_delegated_scope = str(
        settings.get('inbound_mcp_required_scope')
        or INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_required_scope']
    ).strip()
    required_user_role = normalize_inbound_mcp_single_value(
        settings.get('inbound_mcp_required_user_role') or settings.get('inbound_mcp_required_user_roles'),
        default_value=INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_required_user_role'],
        max_length=128,
    )
    required_app_role = normalize_inbound_mcp_single_value(
        settings.get('inbound_mcp_required_app_role') or settings.get('inbound_mcp_required_app_roles'),
        default_value=INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_required_app_role'],
        max_length=128,
    )
    required_user_roles = [required_user_role] if required_user_role else []
    required_app_roles = [required_app_role] if required_app_role else []
    scope_check_missing_values = []

    missing_values = []
    if not tenant_id:
        missing_values.append('Tenant ID')
    if not resource_manager_endpoint:
        missing_values.append('Resource Manager endpoint')
    if not resource_group:
        missing_values.append('Resource group')
    if not app_name:
        missing_values.append('App Service name')
    if not simplechat_api_client_id:
        scope_check_missing_values.append('SimpleChat API client ID')
    if not required_delegated_scope:
        scope_check_missing_values.append('required delegated scope')
    if not required_user_roles:
        scope_check_missing_values.append('required delegated user role')
    if not required_app_roles:
        scope_check_missing_values.append('required app-only role')

    return {
        'tenant_id': tenant_id or '<tenant-id>',
        'azure_environment': normalized_azure_environment,
        'resource_manager_endpoint': resource_manager_endpoint or '<resource-manager-endpoint>',
        'preferred_cloud_name': AZURE_CLI_CLOUD_NAMES_BY_ENVIRONMENT.get(normalized_azure_environment, ''),
        'resource_group': resource_group or '<resource-group-name>',
        'app_name': app_name or '<app-service-name>',
        'subscription_id': subscription_id,
        'simplechat_api_client_id': simplechat_api_client_id or '<simplechat-api-client-id>',
        'required_delegated_scope': required_delegated_scope or '<required-delegated-scope>',
        'required_user_role': required_user_role or '<required-user-role>',
        'required_app_role': required_app_role or '<required-app-role>',
        'required_user_roles': required_user_roles,
        'required_app_roles': required_app_roles,
        'missing_values': missing_values,
        'scope_check_missing_values': scope_check_missing_values,
        'uses_custom_cloud_match': normalized_azure_environment not in AZURE_CLI_CLOUD_NAMES_BY_ENVIRONMENT,
    }


def build_inbound_mcp_easy_auth_script(script_context):
    """Return the cloud-aware PowerShell script shown in the inbound MCP modal."""
    tenant_id = escape_powershell_single_quoted_value(script_context.get('tenant_id'))
    resource_group = escape_powershell_single_quoted_value(script_context.get('resource_group'))
    app_name = escape_powershell_single_quoted_value(script_context.get('app_name'))
    subscription_id = escape_powershell_single_quoted_value(script_context.get('subscription_id'))
    resource_manager_endpoint = escape_powershell_single_quoted_value(script_context.get('resource_manager_endpoint'))
    preferred_cloud_name = escape_powershell_single_quoted_value(script_context.get('preferred_cloud_name'))
    simplechat_api_client_id = escape_powershell_single_quoted_value(script_context.get('simplechat_api_client_id'))
    required_delegated_scope = escape_powershell_single_quoted_value(script_context.get('required_delegated_scope'))
    required_user_roles = escape_powershell_array(script_context.get('required_user_roles'))
    required_app_roles = escape_powershell_array(script_context.get('required_app_roles'))

    return f"""$tenantId = {tenant_id}
$resourceGroup = {resource_group}
$appName = {app_name}
$subscriptionId = {subscription_id}
$resourceManagerEndpoint = {resource_manager_endpoint}
$preferredCloudName = {preferred_cloud_name}
$simpleChatApiClientId = {simplechat_api_client_id}
$requiredDelegatedScope = {required_delegated_scope}
$requiredUserRoles = {required_user_roles}
$requiredAppRoles = {required_app_roles}
$requiredPaths = @(
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/api/mcp",
    "/.well-known/oauth-protected-resource/mcp",
    "/.well-known/oauth-authorization-server",
    "/api/mcp",
    "/api/mcp/health"
)

$placeholderValues = @(
    "<tenant-id>",
    "<resource-group-name>",
    "<app-service-name>",
    "<resource-manager-endpoint>",
    "<simplechat-api-client-id>",
    "<required-delegated-scope>",
    "<required-user-role>",
    "<required-app-role>"
)

foreach ($requiredValue in @($tenantId, $resourceGroup, $appName, $resourceManagerEndpoint)) {{
    if ([string]::IsNullOrWhiteSpace($requiredValue) -or $placeholderValues -contains $requiredValue) {{
        throw "Update the generated script placeholders before running it."
    }}
}}

function Normalize-Endpoint([string] $value) {{
    if ($null -eq $value) {{
        return ""
    }}
    return $value.Trim().TrimEnd("/")
}}

$resourceManagerEndpoint = Normalize-Endpoint $resourceManagerEndpoint
$cloudNameToSet = $preferredCloudName

if ([string]::IsNullOrWhiteSpace($cloudNameToSet)) {{
    $registeredClouds = az cloud list -o json | ConvertFrom-Json
    $matchingClouds = @($registeredClouds | Where-Object {{
        (Normalize-Endpoint $_.endpoints.resourceManager) -ieq $resourceManagerEndpoint
    }})

    if ($matchingClouds.Count -eq 1) {{
        $cloudNameToSet = $matchingClouds[0].name
    }} elseif ($matchingClouds.Count -gt 1) {{
        $matchingNames = ($matchingClouds | ForEach-Object {{ $_.name }}) -join ", "
        throw "Multiple Azure CLI clouds match Resource Manager endpoint '$resourceManagerEndpoint': $matchingNames. Set `$preferredCloudName to the intended registered cloud name."
    }} else {{
        throw "No registered Azure CLI cloud matches Resource Manager endpoint '$resourceManagerEndpoint'. Register the custom cloud first, then rerun this script."
    }}
}}

$activeCloudName = az cloud show --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or $activeCloudName -ne $cloudNameToSet) {{
    az cloud set --name $cloudNameToSet
    if ($LASTEXITCODE -ne 0) {{
        throw "Failed to set Azure CLI cloud '$cloudNameToSet'."
    }}
}}

$activeResourceManagerEndpoint = Normalize-Endpoint (az cloud show --query endpoints.resourceManager -o tsv)
if ($activeResourceManagerEndpoint -ine $resourceManagerEndpoint) {{
    throw "The active Azure CLI cloud Resource Manager endpoint '$activeResourceManagerEndpoint' does not match SimpleChat's endpoint '$resourceManagerEndpoint'."
}}

$currentTenantId = az account show --query tenantId -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or $currentTenantId -ne $tenantId) {{
    az login --tenant $tenantId
    if ($LASTEXITCODE -ne 0) {{
        throw "Azure CLI login failed for tenant '$tenantId'."
    }}
}}

if (-not [string]::IsNullOrWhiteSpace($subscriptionId)) {{
    az account set --subscription $subscriptionId
    if ($LASTEXITCODE -ne 0) {{
        throw "Failed to select subscription '$subscriptionId'."
    }}
}}

$hasSimpleChatApiClientId = -not [string]::IsNullOrWhiteSpace($simpleChatApiClientId) -and $placeholderValues -notcontains $simpleChatApiClientId
$hasRequiredDelegatedScope = -not [string]::IsNullOrWhiteSpace($requiredDelegatedScope) -and $placeholderValues -notcontains $requiredDelegatedScope
$requiredUserRolesToCheck = @($requiredUserRoles | Where-Object {{ -not [string]::IsNullOrWhiteSpace($_) -and $placeholderValues -notcontains $_ }})
$requiredAppRolesToCheck = @($requiredAppRoles | Where-Object {{ -not [string]::IsNullOrWhiteSpace($_) -and $placeholderValues -notcontains $_ }})
if ($hasSimpleChatApiClientId -and ($hasRequiredDelegatedScope -or $requiredUserRolesToCheck.Count -gt 0 -or $requiredAppRolesToCheck.Count -gt 0)) {{
    Write-Host "Checking that the SimpleChat API app registration exposes inbound MCP scope and role requirements..."
    $apiApplicationJson = az ad app show --id $simpleChatApiClientId -o json 2>$null
    if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($apiApplicationJson)) {{
        $apiApplication = $apiApplicationJson | ConvertFrom-Json
        if ($hasRequiredDelegatedScope) {{
            $matchingScopes = @($apiApplication.api.oauth2PermissionScopes | Where-Object {{
                $_.value -eq $requiredDelegatedScope -and ($_.isEnabled -eq $true -or $_.isEnabled -eq "true")
            }})
            if ($matchingScopes.Count -eq 0) {{
                throw "The SimpleChat API app registration '$simpleChatApiClientId' does not expose enabled delegated scope '$requiredDelegatedScope'. Add the scope under Expose an API or update the Inbound MCP required delegated scope setting."
            }}
        }}
        foreach ($requiredUserRole in $requiredUserRolesToCheck) {{
            $matchingUserRoles = @($apiApplication.appRoles | Where-Object {{
                $_.value -eq $requiredUserRole -and ($_.isEnabled -eq $true -or $_.isEnabled -eq "true") -and @($_.allowedMemberTypes) -contains "User"
            }})
            if ($matchingUserRoles.Count -eq 0) {{
                throw "The SimpleChat API app registration '$simpleChatApiClientId' does not expose enabled user-assignable app role '$requiredUserRole'. Add the role under App roles or update the Inbound MCP required delegated user roles setting."
            }}
        }}
        foreach ($requiredAppRole in $requiredAppRolesToCheck) {{
            $matchingAppRoles = @($apiApplication.appRoles | Where-Object {{
                $_.value -eq $requiredAppRole -and ($_.isEnabled -eq $true -or $_.isEnabled -eq "true") -and @($_.allowedMemberTypes) -contains "Application"
            }})
            if ($matchingAppRoles.Count -eq 0) {{
                throw "The SimpleChat API app registration '$simpleChatApiClientId' does not expose enabled application app role '$requiredAppRole'. Add the role under App roles or update the Inbound MCP required app-only roles setting."
            }}
        }}
    }} else {{
        Write-Warning "Could not inspect the SimpleChat API app registration for inbound MCP scope and roles. Continue only if you already confirmed they exist and are enabled."
    }}
}}

$siteId = az webapp show --resource-group $resourceGroup --name $appName --query id -o tsv
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($siteId)) {{
    throw "Could not resolve App Service '$appName' in resource group '$resourceGroup'."
}}

$authSettingsUrl = "$resourceManagerEndpoint$siteId/config/authsettingsV2?api-version=2023-12-01"
$rawCurrent = az rest --method get --url $authSettingsUrl
if ($LASTEXITCODE -ne 0) {{
    throw "Failed to read authsettingsV2."
}}

$current = $rawCurrent | ConvertFrom-Json

$timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$backupPath = Join-Path (Get-Location) "simplechat-authsettingsV2-backup-$timestamp.json"
$current | ConvertTo-Json -Depth 100 | Set-Content -Path $backupPath -Encoding utf8
Write-Host "Backed up current authsettingsV2 to $backupPath"

if (-not $current.properties.globalValidation) {{
    $current.properties | Add-Member -NotePropertyName globalValidation -NotePropertyValue ([pscustomobject]@{{}})
}}

if (-not ($current.properties.globalValidation.PSObject.Properties.Name -contains "excludedPaths")) {{
    $current.properties.globalValidation | Add-Member -NotePropertyName excludedPaths -NotePropertyValue @()
}}

$excludedPaths = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
foreach ($path in @($current.properties.globalValidation.excludedPaths)) {{
    if (-not [string]::IsNullOrWhiteSpace($path)) {{
        [void]$excludedPaths.Add($path)
    }}
}}
foreach ($path in $requiredPaths) {{
    [void]$excludedPaths.Add($path)
}}

$current.properties.globalValidation.excludedPaths = @($excludedPaths)
$bodyPath = Join-Path ([System.IO.Path]::GetTempPath()) "simplechat-authsettingsV2-$timestamp.json"
$current | ConvertTo-Json -Depth 100 | Set-Content -Path $bodyPath -Encoding utf8
az rest --method put --url $authSettingsUrl --headers "Content-Type=application/json" --body "@$bodyPath"
if ($LASTEXITCODE -ne 0) {{
    throw "Failed to update authsettingsV2. Backup remains at $backupPath."
}}

Write-Host "Updated authsettingsV2 excludedPaths for inbound MCP. Backup remains at $backupPath."
Write-Host ""
Write-Host "**********************************************************************" -ForegroundColor Green
Write-Host "IMPORTANT: Restart your web app now so App Service Authentication reloads the excluded paths." -ForegroundColor Green
Write-Host "**********************************************************************" -ForegroundColor Green
"""


def get_inbound_mcp_easy_auth_check_base_url():
    """Return the public app base URL to probe for Easy Auth exclusion checks."""
    website_hostname = str(os.getenv('WEBSITE_HOSTNAME') or '').strip().strip('/')
    if website_hostname:
        return f"https://{website_hostname}/"
    return request.host_url


def orchestration_admin_capabilities():
    """Describe every orchestration capability, whether or not it is currently enabled."""
    return build_capability_client_projection(capabilities_for_contract())


def normalize_chat_orchestration_settings(form_data, settings=None):
    """Read the Chat Orchestration pane off the admin form.

    Kept out of the main POST handler because these values are interdependent in ways a
    flat dict literal cannot express: every bound is clamped rather than trusted, since the
    form is only one of the ways a settings document can be written.

    An empty capability selection is stored as an empty list, which the registry reads as
    "everything the other gates allow". That is the difference between an administrator
    who has expressed no opinion and one who has disabled the feature.
    """
    settings = settings if isinstance(settings, dict) else {}

    approval_mode = str(
        form_data.get('chat_orchestration_default_approval_mode') or 'manual'
    ).strip().lower()
    if approval_mode not in ('manual', 'timed', 'auto'):
        approval_mode = 'manual'

    def _clamped(field, default, low, high):
        value, _source = safe_int_with_source(
            form_data.get(field), settings.get(field, default), default
        )
        return min(high, max(low, value))

    selected = [
        str(value).strip()
        for value in (form_data.getlist('chat_orchestration_enabled_capabilities')
                      if hasattr(form_data, 'getlist') else
                      form_data.get('chat_orchestration_enabled_capabilities') or [])
        if str(value).strip()
    ]
    known = {
        option['value'] for option in
        get_field_definition('chat_orchestration_enabled_capabilities')['options']
    }
    selected = [value for value in selected if value in known]
    # A full selection means the same thing as no opinion, and storing it as an empty list
    # keeps a later capability addition enabled by default instead of silently excluded.
    if set(selected) == known:
        selected = []

    return {
        'enable_chat_orchestration': form_data.get('enable_chat_orchestration') == 'on',
        'require_member_of_orchestration_user': form_data.get('require_member_of_orchestration_user') == 'on',
        'enable_chat_orchestration_completeness_check': form_data.get('enable_chat_orchestration_completeness_check') == 'on',
        'enable_chat_orchestration_reactive_loop': form_data.get('enable_chat_orchestration_reactive_loop') == 'on',
        'chat_orchestration_max_recovery_rounds': _clamped('chat_orchestration_max_recovery_rounds', 2, 0, 5),
        'enable_chat_orchestration_one_turn': form_data.get('enable_chat_orchestration_one_turn') == 'on',
        'enable_chat_orchestration_plan_revision': (
            form_data.get('enable_chat_orchestration_plan_revision') == 'on'
        ),
        'enable_chat_orchestration_gather_again': (
            form_data.get('enable_chat_orchestration_gather_again') == 'on'
        ),
        'enable_chat_orchestration_turn_ledger': form_data.get('enable_chat_orchestration_turn_ledger') == 'on',
        'enable_chat_orchestration_sources_by_name': (
            form_data.get('enable_chat_orchestration_sources_by_name') == 'on'
        ),
        'chat_orchestration_completeness_max_corrections': _clamped(
            'chat_orchestration_completeness_max_corrections', 2, 0, 5,
        ),
        'enable_chat_orchestration_file_content_check': (
            form_data.get('enable_chat_orchestration_file_content_check') == 'on'
        ),
        'enable_chat_orchestration_actions': (
            form_data.get('enable_chat_orchestration_actions') == 'on'
        ),
        'enable_chat_orchestration_workflows': (
            form_data.get('enable_chat_orchestration_workflows') == 'on'
        ),
        'enable_chat_orchestration_workflow_runs': (
            form_data.get('enable_chat_orchestration_workflow_runs') == 'on'
        ),
        'enable_chat_orchestration_workflow_run_wait': (
            form_data.get('enable_chat_orchestration_workflow_run_wait') == 'on'
        ),
        'enable_chat_orchestration_workflow_handoff': (
            form_data.get('enable_chat_orchestration_workflow_handoff') == 'on'
        ),
        'enable_workflow_plan_replay': (
            form_data.get('enable_workflow_plan_replay') == 'on'
        ),
        'chat_orchestration_default_approval_mode': approval_mode,
        'chat_orchestration_timed_approval_seconds': _clamped(
            'chat_orchestration_timed_approval_seconds', 10, 3, 120
        ),
        'chat_orchestration_allow_user_approval_override': (
            form_data.get('chat_orchestration_allow_user_approval_override') == 'on'
        ),
        'chat_orchestration_show_manual_controls': (
            form_data.get('chat_orchestration_show_manual_controls') == 'on'
        ),
        'enable_chat_orchestration_web_search_context': (
            form_data.get('enable_chat_orchestration_web_search_context') == 'on'
        ),
        'chat_orchestration_enabled_capabilities': selected,
        'chat_orchestration_max_steps': _clamped('chat_orchestration_max_steps', 8, 1, 30),
        'chat_orchestration_max_replans': _clamped('chat_orchestration_max_replans', 2, 0, 5),
        'chat_orchestration_step_timeout_seconds': _clamped(
            'chat_orchestration_step_timeout_seconds', 180, 30, 1800
        ),
        'chat_orchestration_total_timeout_seconds': _clamped(
            'chat_orchestration_total_timeout_seconds', 900, 60, 7200
        ),
        'chat_orchestration_ledger_max_runs': _clamped(
            'chat_orchestration_ledger_max_runs', 10, 0, 50
        ),
        'chat_orchestration_ledger_max_bytes': _clamped(
            'chat_orchestration_ledger_max_bytes', 16384, 1024, 131072
        ),
        'chat_orchestration_max_workflows_per_user': _clamped(
            'chat_orchestration_max_workflows_per_user', 20, 1, 100
        ),
        'chat_orchestration_max_workflow_handoffs_per_day': _clamped(
            'chat_orchestration_max_workflow_handoffs_per_day', 5, 1, 100
        ),
        'chat_orchestration_workflow_run_wait_max_seconds': _clamped(
            'chat_orchestration_workflow_run_wait_max_seconds', 300, 60, 1800
        ),
        'chat_orchestration_planner_deployment': str(
            form_data.get('chat_orchestration_planner_deployment') or ''
        ).strip(),
        'chat_orchestration_planner_model_id': str(
            form_data.get('chat_orchestration_planner_model_id') or ''
        ).strip(),
        'chat_orchestration_planner_model_endpoint_id': str(
            form_data.get('chat_orchestration_planner_model_endpoint_id') or ''
        ).strip(),
        'chat_orchestration_planner_model_provider': str(
            form_data.get('chat_orchestration_planner_model_provider') or ''
        ).strip(),
    }


def register_route_frontend_admin_settings(bp):
    @bp.route('/api/admin/settings/inbound-mcp/easy-auth-check', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def inbound_mcp_easy_auth_check():
        """Validate that App Service Authentication exclusions allow inbound MCP endpoints."""
        result = check_inbound_mcp_easy_auth_exclusions(get_inbound_mcp_easy_auth_check_base_url())
        status_code = 200 if result.get('success') else 409
        return jsonify(result), status_code

    @bp.route('/api/admin/settings/file-processing-logs/cleanup', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def cleanup_file_processing_logs():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({
                'success': False,
                'error': 'A JSON request body is required.',
            }), 400
        if payload.get('confirmed') is not True:
            return jsonify({
                'success': False,
                'error': 'Explicit confirmation is required.',
            }), 400

        delete_all = payload.get('delete_all', False)
        age = payload.get('age')
        unit = payload.get('unit')

        try:
            result = delete_file_processing_logs(
                delete_all=delete_all,
                age=age,
                unit=unit,
            )
        except ValueError as exc:
            current_app.logger.warning(
                'Invalid file processing log cleanup request.',
                exc_info=True,
            )
            return jsonify({
                'success': False,
                'error': 'Invalid file processing log cleanup request.',
            }), 400
        except FileProcessingLogDeletionError as exc:
            return jsonify({
                'success': False,
                'error': 'File processing log cleanup did not complete.',
                'deleted_count': exc.deleted_count,
            }), 500

        admin_user = session.get('user', {})
        admin_email = admin_user.get(
            'preferred_username',
            admin_user.get('email', 'unknown'),
        )
        log_general_admin_action(
            admin_user_id=get_current_user_id(),
            admin_email=admin_email,
            action='file_processing_logs_deleted',
            description='Deleted file processing logs.',
            additional_context={
                'delete_all': result['delete_all'],
                'deleted_count': result['deleted_count'],
                'cutoff': result['cutoff'],
                'age': age,
                'unit': unit,
            },
        )

        return jsonify({
            'success': True,
            **result,
        })

    @bp.route('/admin/settings', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def admin_settings():
        try:
            settings = get_settings()
            if not isinstance(settings, dict):
                return "Admin settings are temporarily unavailable. Try again later.", 503
            settings = copy.deepcopy(settings)
        except Exception as exc:
            log_event(
                "[AI_CONNECTIONS] Admin settings could not be read",
                extra={"error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return "Admin settings are temporarily unavailable. Try again later.", 503
        settings['document_action_capabilities'] = normalize_document_action_capabilities(settings)
        admin_user = session.get('user', {})
        admin_email = admin_user.get('preferred_username', admin_user.get('email', 'unknown'))
        # --- Refined Default Checks (Good Practice) ---
        # Ensure models have default structure if missing/empty in DB
        if 'gpt_model' not in settings or not isinstance(settings.get('gpt_model'), dict) or 'selected' not in settings.get('gpt_model', {}):
            settings['gpt_model'] = {'selected': [], 'all': []}
        if 'embedding_model' not in settings or not isinstance(settings.get('embedding_model'), dict) or 'selected' not in settings.get('embedding_model', {}):
            settings['embedding_model'] = {'selected': [], 'all': []}
        if 'image_gen_model' not in settings or not isinstance(settings.get('image_gen_model'), dict) or 'selected' not in settings.get('image_gen_model', {}):
            settings['image_gen_model'] = {'selected': [], 'all': []}
        if 'enable_multi_model_endpoints' not in settings:
            settings['enable_multi_model_endpoints'] = False
        if 'model_endpoints' not in settings or not isinstance(settings.get('model_endpoints'), list):
            settings['model_endpoints'] = []
        normalize_model_endpoint_identity_header_settings(settings)
        if 'default_model_selection' not in settings or not isinstance(settings.get('default_model_selection'), dict):
            settings['default_model_selection'] = {
                'endpoint_id': '',
                'model_id': '',
                'provider': ''
            }
        if 'enable_default_model_for_new_conversations' not in settings:
            settings['enable_default_model_for_new_conversations'] = False
        if 'default_reasoning_effort' not in settings:
            settings['default_reasoning_effort'] = ''
        if 'metadata_extraction_model_selection' not in settings or not isinstance(settings.get('metadata_extraction_model_selection'), dict):
            settings['metadata_extraction_model_selection'] = {
                'endpoint_id': '',
                'model_id': '',
                'provider': ''
            }
        if 'multi_endpoint_migrated_at' not in settings:
            settings['multi_endpoint_migrated_at'] = None
        if 'multi_endpoint_migration_notice' not in settings or not isinstance(settings.get('multi_endpoint_migration_notice'), dict):
            settings['multi_endpoint_migration_notice'] = {
                'enabled': False,
                'message': '',
                'created_at': None
            }

        try:
            normalized_endpoints, _ = normalize_model_endpoints(settings.get('model_endpoints', []))
            validate_model_persona_settings_document({
                **settings,
                "model_endpoints": normalized_endpoints,
            })
        except (AIConnectionError, ModelTokenBudgetError) as exc:
            return jsonify({"error": exc.public_message, "code": exc.code}), 400
        settings['model_endpoints'] = normalized_endpoints
        frontend_model_endpoints = sanitize_model_endpoints_for_frontend(
            normalized_endpoints,
            include_hidden_persona_text=True,
            catalog_settings=settings,
        )

        # (get_settings should handle this, but explicit check is safe)
        if 'require_member_of_create_group' not in settings:
            settings['require_member_of_create_group'] = False
        if 'require_member_of_create_public_workspace' not in settings:
            settings['require_member_of_create_public_workspace'] = False
        if 'enable_chat_file_uploads' not in settings:
            settings['enable_chat_file_uploads'] = True
        if 'enable_desktop_notifications' not in settings:
            settings['enable_desktop_notifications'] = False
        if 'enable_conversation_contents_drawer' not in settings:
            settings['enable_conversation_contents_drawer'] = True
        if 'enable_context_usage_display' not in settings:
            settings['enable_context_usage_display'] = True
        if 'enable_suggested_follow_ups' not in settings:
            settings['enable_suggested_follow_ups'] = True
        if 'enable_memory_suggestions' not in settings:
            settings['enable_memory_suggestions'] = True
        if 'enable_chat_links' not in settings:
            settings['enable_chat_links'] = True
        if 'require_member_of_chat_file_upload_user' not in settings:
            settings['require_member_of_chat_file_upload_user'] = False
        if 'require_member_of_safety_violation_admin' not in settings:
            settings['require_member_of_safety_violation_admin'] = False
        if 'require_member_of_control_center_admin' not in settings:
            settings['require_member_of_control_center_admin'] = False
        if 'require_member_of_feedback_admin' not in settings:
            settings['require_member_of_feedback_admin'] = False
        if 'enable_admin_review_ai_assistant' not in settings:
            settings['enable_admin_review_ai_assistant'] = False
        if 'admin_review_ai_guidance' not in settings:
            settings['admin_review_ai_guidance'] = ''
        if 'control_center_auto_refresh_enabled' not in settings:
            settings['control_center_auto_refresh_enabled'] = True
        control_center_auto_refresh_schedule = get_control_center_auto_refresh_schedule(settings)
        settings['control_center_auto_refresh_time'] = control_center_auto_refresh_schedule['time']
        settings['control_center_auto_refresh_hour'] = control_center_auto_refresh_schedule['hour']
        settings['control_center_auto_refresh_minute'] = control_center_auto_refresh_schedule['minute']
        settings['control_center_auto_refresh_timezone'] = control_center_auto_refresh_schedule['timezone']
        if (
            settings['control_center_auto_refresh_enabled']
            and not settings.get('control_center_auto_refresh_next_run')
        ):
            settings['control_center_auto_refresh_next_run'] = (
                calculate_next_control_center_auto_refresh_run(settings).isoformat()
            )
        settings.update(normalize_cosmos_throughput_settings(settings))
        cosmos_resource_config = get_cosmos_resource_config(settings)
        settings['cosmos_throughput_resolved_subscription_id'] = cosmos_resource_config.get('subscription_id', '')
        settings['cosmos_throughput_resolved_resource_group'] = cosmos_resource_config.get('resource_group', '')
        settings['cosmos_throughput_resolved_account_name'] = cosmos_resource_config.get('account_name', '')
        settings['cosmos_throughput_resolved_database_name'] = cosmos_resource_config.get('database_name', '')
        settings['cosmos_throughput_cached_status'] = get_cached_cosmos_throughput_status(settings)
        # --- End NEW Default Checks ---

        # Ensure classification fields exist with defaults if missing in DB
        if 'enable_document_classification' not in settings:
            settings['enable_document_classification'] = False # Default value from get_settings
        if 'document_classification_categories' not in settings or not isinstance(settings.get('document_classification_categories'), list):
             # Default value from get_settings
            settings['document_classification_categories'] = [
                {"label": "None", "color": "#808080"},
                {"label": "N/A", "color": "#808080"},
                {"label": "Pending", "color": "#0000FF"}
            ]

        # Ensure external links fields exist with defaults if missing in DB
        if 'enable_external_links' not in settings:
            settings['enable_external_links'] = False
        if 'external_links_menu_name' not in settings:
            settings['external_links_menu_name'] = 'External Links'
        if 'external_links_force_menu' not in settings:
            settings['external_links_force_menu'] = False
        if 'external_links' not in settings or not isinstance(settings.get('external_links'), list):
            settings['external_links'] = [
                {"label": "Acceptable Use Policy", "url": "https://example.com/policy"},
                {"label": "Prompt Ideas", "url": "https://example.com/prompts"}
            ]
        if 'enable_custom_pages' not in settings:
            settings['enable_custom_pages'] = False
        if 'custom_pages_menu_name' not in settings:
            settings['custom_pages_menu_name'] = 'Custom Pages'
        if 'custom_pages_force_menu' not in settings:
            settings['custom_pages_force_menu'] = False
        if 'access_request_button_enabled' not in settings:
            settings['access_request_button_enabled'] = False
        if 'access_request_button_text' not in settings:
            settings['access_request_button_text'] = 'Request Access'
        if 'access_request_page_url' not in settings:
            settings['access_request_page_url'] = '/custom/request-access'
        if 'enable_support_menu' not in settings:
            settings['enable_support_menu'] = False
        if 'support_menu_name' not in settings:
            settings['support_menu_name'] = 'Support'
        if 'enable_support_send_feedback' not in settings:
            settings['enable_support_send_feedback'] = True
        if 'support_feedback_recipient_email' not in settings:
            settings['support_feedback_recipient_email'] = ''
        if 'enable_support_latest_features' not in settings:
            settings['enable_support_latest_features'] = True
        if 'enable_support_latest_feature_documentation_links' not in settings:
            settings['enable_support_latest_feature_documentation_links'] = False
        settings['support_latest_features_visibility'] = normalize_support_latest_features_visibility(
            settings.get('support_latest_features_visibility', {})
        )
        settings['support_latest_features_has_visible_items'] = has_visible_support_latest_features(settings)
        settings['support_feedback_recipient_configured'] = bool(
            str(settings.get('support_feedback_recipient_email') or '').strip()
        )

        # --- End Refined Default Checks ---

        if 'enable_appinsights_global_logging' not in settings:
            settings['enable_appinsights_global_logging'] = False
        if 'enable_debug_logging' not in settings:
            settings['enable_debug_logging'] = False

        # --- Add default for semantic_kernel ---
        if 'per_user_semantic_kernel' not in settings:
            settings['per_user_semantic_kernel'] = False
        if 'enable_semantic_kernel' not in settings:
            settings['enable_semantic_kernel'] = False

        if 'web_search_consent_accepted' not in settings:
            settings['web_search_consent_accepted'] = False
        for source_review_key, source_review_default in SOURCE_REVIEW_DEFAULTS.items():
            if source_review_key not in settings:
                settings[source_review_key] = list(source_review_default) if isinstance(source_review_default, list) else source_review_default

        file_sync_config = get_file_sync_config(settings)
        for file_sync_key in FILE_SYNC_DEFAULTS:
            if file_sync_key != 'enable_file_sync':
                settings[file_sync_key] = file_sync_config[file_sync_key]
        settings['requested_enable_file_sync'] = file_sync_config['requested_enable_file_sync']
        settings['file_sync_redis_ready'] = file_sync_config['redis_ready']
        settings['file_sync_effective_enabled'] = file_sync_config['enable_file_sync']
        settings['file_sync_max_gb_per_run'] = max(1, int(file_sync_config['file_sync_max_bytes_per_run'] / 1073741824))
        
        # --- Add default for swagger documentation ---
        if 'enable_swagger' not in settings:
            settings['enable_swagger'] = True  # Default enabled for development/testing
        if 'enable_external_healthcheck' not in settings:
            settings['enable_external_healthcheck'] = False
        if 'enable_no_auth_external_healthcheck' not in settings:
            settings['enable_no_auth_external_healthcheck'] = False
        if 'release_notifications_registered' not in settings:
            settings['release_notifications_registered'] = False
        if 'release_notifications_name' not in settings:
            settings['release_notifications_name'] = ''
        if 'release_notifications_email' not in settings:
            settings['release_notifications_email'] = ''
        if 'release_notifications_org' not in settings:
            settings['release_notifications_org'] = ''
        if 'release_notifications_registered_at' not in settings:
            settings['release_notifications_registered_at'] = ''
        if 'release_notifications_updated_at' not in settings:
            settings['release_notifications_updated_at'] = ''
        if 'enable_time_plugin' not in settings:
            settings['enable_time_plugin'] = False
        if 'enable_http_plugin' not in settings:
            settings['enable_http_plugin'] = False
        if 'enable_wait_plugin' not in settings:
            settings['enable_wait_plugin'] = False
        if 'enable_math_plugin' not in settings:
            settings['enable_math_plugin'] = False
        if 'enable_text_plugin' not in settings:
            settings['enable_text_plugin'] = False
        if 'enable_fact_memory_plugin' not in settings:
            settings['enable_fact_memory_plugin'] = False
        settings['enable_tabular_processing_plugin'] = is_tabular_processing_enabled(settings)
        if 'enable_default_embedding_model_plugin' not in settings:
            settings['enable_default_embedding_model_plugin'] = False
        if 'enable_multi_agent_orchestration' not in settings:
            settings['enable_multi_agent_orchestration'] = False
        if 'max_rounds_per_agent' not in settings:
            settings['max_rounds_per_agent'] = 1
        if 'orchestration_type' not in settings:
            settings['orchestration_type'] = 'default_agent'
        # NOTE: semantic_kernel_plugins are now stored in containers, not settings
        if 'merge_global_semantic_kernel_with_workspace' not in settings:
            settings['merge_global_semantic_kernel_with_workspace'] = False
        # NOTE: semantic_kernel_agents are now stored in containers, not settings
        if 'global_selected_agent' not in settings:
            # Use container-based storage for global agents instead of legacy settings
            from functions_global_agents import get_all_global_agents
            try:
                global_agents = get_all_global_agents()
                default_agent = next((a for a in global_agents if a.get('default_agent')), None)
                if default_agent:
                    settings['global_selected_agent'] = {
                        'name': default_agent['name'],
                        'is_global': True
                    }
                else:
                    # Fallback to first agent if no default found
                    if global_agents:
                        settings['global_selected_agent'] = {
                            'name': global_agents[0]['name'],
                            'is_global': True
                        }
                    else: 
                        settings['global_selected_agent'] = {
                            'name': 'default_agent',
                            'is_global': True
                        }
            except Exception:
                # Fallback if container access fails
                settings['global_selected_agent'] = {
                    'name': 'default_agent',
                    'is_global': True
                }
                log_event("Error retrieving global agents for default selection.", level=logging.ERROR)
                debug_print("Error retrieving global agents for default selection.")
                
        if 'allow_user_agents' not in settings:
            settings['allow_user_agents'] = False
        if 'allow_user_custom_endpoints' not in settings:
            settings['allow_user_custom_endpoints'] = settings.get('allow_user_custom_agent_endpoints', False)
        if 'allow_private_custom_model_endpoints' not in settings:
            settings['allow_private_custom_model_endpoints'] = False
        if 'allow_user_plugins' not in settings:
            settings['allow_user_plugins'] = False
        if 'allow_user_workflows' not in settings:
            settings['allow_user_workflows'] = False
        if 'require_member_of_workflow_user' not in settings:
            settings['require_member_of_workflow_user'] = False
        if 'enable_workflow_ai_assistant' not in settings:
            settings['enable_workflow_ai_assistant'] = True
        for scope in ('workflow', 'chat_orchestration'):
            settings.setdefault(f'enable_{scope}_completeness_check', True)
            settings.setdefault(f'{scope}_completeness_max_corrections', 2)
        if 'enable_agent_ai_assistant' not in settings:
            settings['enable_agent_ai_assistant'] = True
        if 'enable_action_ai_assistant' not in settings:
            settings['enable_action_ai_assistant'] = True
        if 'enable_chat_workflow_results' not in settings:
            settings['enable_chat_workflow_results'] = False
        if 'enable_workflow_alert_sounds' not in settings:
            settings['enable_workflow_alert_sounds'] = True
        if 'allow_group_workflows' not in settings:
            settings['allow_group_workflows'] = False
        if 'require_group_assignment_for_group_workflows' not in settings:
            settings['require_group_assignment_for_group_workflows'] = False
        settings['group_workflow_allowed_group_ids'] = normalize_group_workflow_allowed_group_ids(
            settings.get('group_workflow_allowed_group_ids', [])
        )
        if 'allow_personal_workspace_file_downloads' not in settings:
            settings['allow_personal_workspace_file_downloads'] = False
        if 'allow_group_workspace_file_downloads' not in settings:
            settings['allow_group_workspace_file_downloads'] = False
        if 'require_group_assignment_for_file_downloads' not in settings:
            settings['require_group_assignment_for_file_downloads'] = False
        settings['file_download_allowed_group_ids'] = normalize_file_download_allowed_group_ids(
            settings.get('file_download_allowed_group_ids', [])
        )
        if 'allow_public_workspace_file_downloads' not in settings:
            settings['allow_public_workspace_file_downloads'] = False
        if 'require_public_workspace_assignment_for_file_downloads' not in settings:
            settings['require_public_workspace_assignment_for_file_downloads'] = False
        settings['file_download_allowed_public_workspace_ids'] = normalize_file_download_allowed_public_workspace_ids(
            settings.get('file_download_allowed_public_workspace_ids', [])
        )
        if 'allow_group_agents' not in settings:
            settings['allow_group_agents'] = False
        if 'allow_group_custom_endpoints' not in settings:
            settings['allow_group_custom_endpoints'] = settings.get('allow_group_custom_agent_endpoints', False)
        if 'allow_group_plugins' not in settings:
            settings['allow_group_plugins'] = False
        if 'enable_agent_template_gallery' not in settings:
            settings['enable_agent_template_gallery'] = True
        if 'agent_templates_allow_user_submission' not in settings:
            settings['agent_templates_allow_user_submission'] = True
        if 'agent_templates_require_approval' not in settings:
            settings['agent_templates_require_approval'] = True
        for agents_page_key, agents_page_default in AGENTS_PAGE_DEFAULTS.items():
            if agents_page_key not in settings:
                settings[agents_page_key] = agents_page_default
        settings['agents_page_hero_color_mode'] = normalize_agents_page_color_mode(
            settings.get('agents_page_hero_color_mode')
        )
        settings['agents_page_hero_primary_color'] = normalize_agents_page_color(
            settings.get('agents_page_hero_primary_color'),
            AGENTS_PAGE_DEFAULTS['agents_page_hero_primary_color'],
        )
        settings['agents_page_hero_secondary_color'] = normalize_agents_page_color(
            settings.get('agents_page_hero_secondary_color'),
            AGENTS_PAGE_DEFAULTS['agents_page_hero_secondary_color'],
        )

        # --- Add defaults for classification banner ---
        if 'classification_banner_enabled' not in settings:
            settings['classification_banner_enabled'] = False
        if 'classification_banner_text' not in settings:
            settings['classification_banner_text'] = ''
        if 'classification_banner_color' not in settings:
            settings['classification_banner_color'] = '#ffc107'  # Bootstrap warning color
        if 'classification_banner_text_color' not in settings:
            settings['classification_banner_text_color'] = '#ffffff'  # White text by default

        # --- Add defaults for terms of use ---
        if 'enable_terms_of_use' not in settings:
            settings['enable_terms_of_use'] = False
        if 'terms_of_use_title' not in settings:
            settings['terms_of_use_title'] = 'Terms of Use'
        if 'terms_of_use_message' not in settings:
            settings['terms_of_use_message'] = ''
        settings['terms_of_use_frequency'] = normalize_terms_of_use_frequency(
            settings.get('terms_of_use_frequency')
        )
        if 'terms_of_use_decline_redirect_url' not in settings:
            settings['terms_of_use_decline_redirect_url'] = TERMS_OF_USE_DEFAULT_REDIRECT
        if 'terms_of_use_accept_button_text' not in settings:
            settings['terms_of_use_accept_button_text'] = 'Accept and continue'
        if 'terms_of_use_decline_button_text' not in settings:
            settings['terms_of_use_decline_button_text'] = 'Cancel'
        if 'enable_ai_notice' not in settings:
            settings['enable_ai_notice'] = False
        settings['ai_notice_message'] = normalize_ai_notice_message(
            settings.get('ai_notice_message')
        )
        settings['ai_notice_frequency'] = normalize_ai_notice_frequency(
            settings.get('ai_notice_frequency')
        )
        # --- Add defaults for user agreement ---
        if 'enable_user_agreement' not in settings:
            settings['enable_user_agreement'] = False
        if 'user_agreement_text' not in settings:
            settings['user_agreement_text'] = ''
        if 'user_agreement_apply_to' not in settings:
            settings['user_agreement_apply_to'] = []
        if 'enable_user_agreement_daily' not in settings:
            settings['enable_user_agreement_daily'] = False
        
        # --- Add defaults for key vault
        if 'enable_key_vault_secret_storage' not in settings:
            settings['enable_key_vault_secret_storage'] = False
        if 'key_vault_name' not in settings:
            settings['key_vault_name'] = ''
        if 'key_vault_identity' not in settings:
            settings['key_vault_identity'] = ''
        normalize_key_vault_reminder_settings(settings)

            # --- Add defaults for left nav ---
        if 'enable_left_nav_default' not in settings:
            settings['enable_left_nav_default'] = True
        
        # --- Add defaults for workspace scope lock ---
        if 'enforce_workspace_scope_lock' not in settings:
            settings['enforce_workspace_scope_lock'] = True

        # --- Add defaults for multimodal vision ---
        if 'enable_multimodal_vision' not in settings:
            settings['enable_multimodal_vision'] = False
        if 'multimodal_vision_model' not in settings:
            settings['multimodal_vision_model'] = ''

        # --- Add defaults for user idle timeout ---
        if 'enable_idle_timeout' not in settings:
            settings['enable_idle_timeout'] = False
        if 'idle_timeout_minutes' not in settings:
            settings['idle_timeout_minutes'] = 30
        if 'idle_warning_minutes' not in settings:
            settings['idle_warning_minutes'] = 28
        if 'idle_warning_message' not in settings:
            settings['idle_warning_message'] = "You've been inactive for a while."
            
        if request.method == 'GET':
            # --- Model fetching logic remains the same ---
            # (Keep your existing try...except blocks for fetching models)
            # Example (simplified):
            try:
                 gpt_endpoint = settings.get("azure_openai_gpt_endpoint", "").strip()
                 if gpt_endpoint and settings.get("azure_openai_gpt_key") and settings.get("azure_openai_gpt_authentication_type") == 'key':
                     # Your logic to list deployments
                     pass # Replace with actual logic
            except Exception as e:
                 print(f"Error retrieving GPT deployments: {e}")
                 log_event(f"Error retrieving GPT deployments: {e}", level=logging.ERROR)

            # Check for application updates
            current_version = current_app.config['VERSION']
            download_url = "https://github.com/microsoft/simplechat/releases"
            update_status = get_application_update_status(settings, current_version)
            latest_version = update_status['latest_version']
            update_available = update_status['update_available']
            
            # Get user settings for profile and navigation
            user_id = get_current_user_id()
            user_settings = get_user_settings(user_id)
            settings_for_template = dict(settings)
            terms_version = get_terms_of_use_config(settings)["version"]
            settings_for_template['terms_of_use_version_label'] = (
                format_terms_of_use_version(terms_version) if terms_version is not None else "Not numbered"
            )
            normalize_inbound_mcp_settings(settings_for_template)
            settings_for_template['model_endpoints'] = frontend_model_endpoints
            audio_runtime_capabilities = peek_audio_runtime_capabilities()
            source_review_runtime_capabilities = peek_source_review_runtime_capabilities()
            settings_for_template = redact_admin_settings_secrets_for_form(settings_for_template)
            settings_for_template['enhanced_citations_storage_status'] = get_enhanced_citations_storage_status()
            inbound_mcp_easy_auth_script_context = get_inbound_mcp_easy_auth_script_context(settings_for_template)
            orchestration_capabilities = orchestration_admin_capabilities()

            return render_template(
                'admin_settings.html',
                app_settings=settings_for_template,
                settings=settings_for_template,
                custom_model_endpoint_api_types=get_model_endpoint_provider_ui_options(),
                azure_environment=AZURE_ENVIRONMENT,
                content_understanding_supported=is_content_understanding_supported_environment(),
                content_understanding_api_version_default=CONTENT_UNDERSTANDING_API_VERSION_DEFAULT,
                content_understanding_document_analyzer_default=CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT,
                content_understanding_image_analyzer_default=CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT,
                default_video_indexer_endpoint=video_indexer_endpoint,
                default_video_indexer_arm_api_version=DEFAULT_VIDEO_INDEXER_ARM_API_VERSION,
                user_settings=user_settings,
                update_available=update_available,
                update_status=update_status,
                latest_version=latest_version,
                download_url=download_url,
                support_latest_feature_catalog=get_support_latest_feature_catalog(),
                support_latest_feature_release_groups=get_support_latest_feature_release_groups(),
                support_latest_feature_release_groups_preview=get_support_latest_feature_release_groups_for_settings(settings),
                admin_latest_feature_release_groups=get_admin_latest_feature_release_groups_for_settings(settings),
                chunk_size_defaults=get_chunk_size_defaults(),
                chunk_size_settings=settings.get('chunk_size', {}),
                chunk_size_cap=get_chunk_size_cap(settings),
                chunk_size_caps=get_chunk_size_caps_by_key(settings),
                chunk_size_word_cap=get_embedding_safe_chunk_words(settings),
                chunk_size_character_cap=get_embedding_safe_chunk_characters(settings),
                chunk_size_effective=get_chunk_size_config(settings),
                audio_runtime_capabilities=audio_runtime_capabilities,
                source_review_runtime_capabilities=source_review_runtime_capabilities,
                mcp_ui_enabled=is_mcp_ui_enabled(),
                inbound_mcp_resource_path=INBOUND_MCP_RESOURCE_PATH,
                inbound_mcp_prm_path=INBOUND_MCP_PRM_PATH,
                inbound_mcp_easy_auth_script_context=inbound_mcp_easy_auth_script_context,
                inbound_mcp_easy_auth_script=build_inbound_mcp_easy_auth_script(inbound_mcp_easy_auth_script_context),
                is_vision_capable_model=is_vision_capable_model,
                orchestration_capabilities=orchestration_capabilities,
                # A saved list may still name a retired capability; show its replacement
                # selected so saving the form keeps it.
                orchestration_selected_capabilities=(
                    effective_capability_ids(settings.get('chat_orchestration_enabled_capabilities'))
                    or [capability['id'] for capability in orchestration_capabilities]
                ),
                inbound_mcp_tools=get_inbound_mcp_tool_registry(),
                # You don't need to pass deployments separately if they are added to settings['..._model']['all']
                # gpt_deployments=gpt_deployments,
                # embedding_deployments=embedding_deployments,
                # image_deployments=image_deployments
            )

        if request.method == 'POST':
            form_data = request.form # Use a variable for easier access
            # Share the bootstrap-free enum contract with the V2 settings API.
            from functions_ui_mode import validate_ui_setting

            try:
                ui_settings = {
                    key: validate_ui_setting(key, form_data.get(key, settings.get(key, default)))
                    for key, default in (("ui_mode_policy", "both"), ("ui_default_mode", "modern"))
                }
            except ValueError:
                flash("Choose a valid interface option.", "danger")
                return redirect(url_for('frontend_admin_settings.admin_settings', _anchor='branding'))
            user_id = get_current_user_id()
            settings_etag = form_data.get('admin_settings_etag', '')
            if not settings_etag or settings_etag != settings.get('_etag'):
                flash("Settings changed since this page was loaded. Review the latest settings and try again.", "warning")
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            try:
                workflow_max_loop_items = (
                    validate_workflow_max_loop_items(form_data['workflow_max_loop_items'])
                    if 'workflow_max_loop_items' in form_data
                    else get_workflow_max_loop_items(settings)
                )
            except WorkflowLoopLimitError as error:
                flash(error.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            try:
                workflow_max_repeat_iterations = (
                    validate_workflow_max_repeat_iterations(form_data['workflow_max_repeat_iterations'])
                    if 'workflow_max_repeat_iterations' in form_data
                    else get_workflow_max_repeat_iterations(settings)
                )
            except WorkflowLoopLimitError as error:
                flash(error.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            try:
                workflow_min_schedule_interval_seconds = (
                    validate_workflow_min_schedule_interval_seconds(
                        form_data['workflow_min_schedule_interval_seconds']
                    )
                    if 'workflow_min_schedule_interval_seconds' in form_data
                    else get_workflow_min_schedule_interval_seconds(settings)
                )
            except WorkflowLoopLimitError as error:
                flash(error.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            def admin_secret(field_name, form_field_name=None):
                submitted_value = form_data.get(form_field_name or field_name, '').strip()
                return resolve_admin_settings_secret_value(field_name, submitted_value, settings)

            def parse_admin_int(raw_value, fallback_value, field_name="unknown", hard_default=0):
                """
                Parse an admin form value to an integer with structured fallback diagnostics.

                Args:
                    raw_value (object): The submitted form value to parse.
                    fallback_value (object): The fallback value to parse when input conversion fails.
                    field_name (str): The admin settings field name being parsed.
                    hard_default (int): Final integer default when both input and fallback are invalid.

                Returns:
                    int: A valid integer derived from input, fallback, or hard default.
                Raises:
                    None.
                """
                parsed_value, parse_source = safe_int_with_source(raw_value, fallback_value, hard_default)

                if parse_source == "hard_default":
                    log_event(
                        "Invalid admin settings integer input and fallback detected; using hard default value.",
                        extra={
                            "field": field_name,
                            "raw_value": str(raw_value),
                            "fallback_value": str(fallback_value),
                            "hard_default": hard_default,
                            "user_id": user_id
                        },
                        level=logging.WARNING
                    )
                elif parse_source == "fallback":
                    log_event(
                        "Invalid admin settings integer input detected; using fallback value.",
                        extra={
                            "field": field_name,
                            "raw_value": str(raw_value),
                            "fallback_value": str(fallback_value),
                            "user_id": user_id
                        },
                        level=logging.WARNING
                    )

                return parsed_value

            # --- Fetch all other form data as before ---
            app_title = form_data.get('app_title', 'AI Chat Application')
            landing_page_logo_scale_percent = min(
                500,
                max(
                    50,
                    parse_admin_int(
                        form_data.get('landing_page_logo_scale_percent'),
                        settings.get('landing_page_logo_scale_percent', 100),
                        'landing_page_logo_scale_percent',
                        100
                    )
                )
            )
            conversation_history_limit = max(1, parse_admin_int(
                form_data.get('conversation_history_limit'),
                settings.get('conversation_history_limit', 10),
                'conversation_history_limit',
                10,
            ))
            enable_idle_timeout = form_data.get('enable_idle_timeout') == 'on'
            idle_timeout_minutes = max(10, parse_admin_int(form_data.get('idle_timeout_minutes'), settings.get('idle_timeout_minutes', 30), 'idle_timeout_minutes', 30))
            idle_warning_minutes = max(0, parse_admin_int(form_data.get('idle_warning_minutes'), settings.get('idle_warning_minutes', 28), 'idle_warning_minutes', 28))
            idle_warning_message = form_data.get(
                'idle_warning_message',
                settings.get('idle_warning_message', "You've been inactive for a while.")
            ).strip()
            if idle_warning_minutes > idle_timeout_minutes:
                idle_warning_minutes = idle_timeout_minutes
            if not idle_warning_message:
                idle_warning_message = "You've been inactive for a while."
            # ... (fetch all other fields using form_data.get) ...
            enable_video_file_support = form_data.get('enable_video_file_support') == 'on'
            enable_audio_file_support = form_data.get('enable_audio_file_support') == 'on'
            enable_chat_completion_audio_cues = form_data.get('enable_chat_completion_audio_cues') == 'on'
            chat_completion_audio_cues_updated_at = settings.get(
                'chat_completion_audio_cues_updated_at'
            )
            if enable_chat_completion_audio_cues != bool(
                settings.get('enable_chat_completion_audio_cues', False)
            ):
                chat_completion_audio_cues_updated_at = datetime.now(timezone.utc).isoformat()
            enable_extract_meta_data = form_data.get('enable_extract_meta_data') == 'on'
            
            # Vision settings

            require_member_of_create_group = form_data.get('require_member_of_create_group') == 'on'
            require_owner_for_group_agent_management = form_data.get('require_owner_for_group_agent_management') == 'on'
            public_workspace_display_name = normalize_public_workspace_display_name(
                form_data.get('public_workspace_display_name')
            )
            require_member_of_create_public_workspace = form_data.get('require_member_of_create_public_workspace') == 'on'
            require_member_of_chat_file_upload_user = form_data.get('require_member_of_chat_file_upload_user') == 'on'
            require_member_of_workflow_user = form_data.get('require_member_of_workflow_user') == 'on'
            chat_orchestration_settings = normalize_chat_orchestration_settings(form_data, settings)
            group_workflow_allowed_group_ids = normalize_group_workflow_allowed_group_ids(
                form_data.get('group_workflow_allowed_group_ids', '')
            )
            workflow_max_auto_invoke_attempts = min(
                500,
                max(
                    1,
                    parse_admin_int(
                        form_data.get('workflow_max_auto_invoke_attempts'),
                        settings.get('workflow_max_auto_invoke_attempts', 60),
                        'workflow_max_auto_invoke_attempts',
                        60
                    )
                )
            )
            workflow_max_tasks = min(
                WORKFLOW_TASK_LIMIT_MAX,
                max(
                    WORKFLOW_TASK_LIMIT_MIN,
                    parse_admin_int(
                        form_data.get('workflow_max_tasks'),
                        settings.get('workflow_max_tasks', WORKFLOW_TASK_LIMIT_DEFAULT),
                        'workflow_max_tasks',
                        WORKFLOW_TASK_LIMIT_DEFAULT
                    )
                )
            )
            file_sync_allowed_group_ids = normalize_file_sync_allowed_group_ids(
                form_data.get('file_sync_allowed_group_ids', '')
            )
            file_sync_allowed_public_workspace_ids = normalize_file_sync_allowed_public_workspace_ids(
                form_data.get('file_sync_allowed_public_workspace_ids', '')
            )
            file_download_allowed_group_ids = normalize_file_download_allowed_group_ids(
                form_data.get('file_download_allowed_group_ids', '')
            )
            file_download_allowed_public_workspace_ids = normalize_file_download_allowed_public_workspace_ids(
                form_data.get('file_download_allowed_public_workspace_ids', '')
            )
            content_safety_category_thresholds = {
                'Violence': normalize_content_safety_category_threshold(
                    form_data.get('content_safety_threshold_violence')
                ),
                'Hate': normalize_content_safety_category_threshold(
                    form_data.get('content_safety_threshold_hate')
                ),
                'Sexual': normalize_content_safety_category_threshold(
                    form_data.get('content_safety_threshold_sexual')
                ),
                'SelfHarm': normalize_content_safety_category_threshold(
                    form_data.get('content_safety_threshold_self_harm')
                ),
            }
            content_safety_violation_message = normalize_content_safety_violation_message(
                form_data.get('content_safety_violation_message')
            )
            content_safety_include_trigger_information = form_data.get(
                'content_safety_include_trigger_information'
            ) == 'on'
            enable_custom_rate_limit_message = form_data.get(
                'enable_custom_rate_limit_message'
            ) == 'on'
            rate_limit_message = normalize_rate_limit_message(
                form_data.get('rate_limit_message')
            )
            require_member_of_safety_violation_admin = form_data.get('require_member_of_safety_violation_admin') == 'on'
            require_member_of_control_center_admin = form_data.get('require_member_of_control_center_admin') == 'on'
            require_member_of_control_center_dashboard_reader = form_data.get('require_member_of_control_center_dashboard_reader') == 'on'
            require_member_of_feedback_admin = form_data.get('require_member_of_feedback_admin') == 'on'

            control_center_auto_refresh_enabled = form_data.get('control_center_auto_refresh_enabled') == 'on'
            incoming_control_center_auto_refresh_time = form_data.get(
                'control_center_auto_refresh_time',
                settings.get('control_center_auto_refresh_time', '02:00')
            )
            incoming_control_center_auto_refresh_timezone = form_data.get(
                'control_center_auto_refresh_timezone',
                settings.get('control_center_auto_refresh_timezone', 'America/New_York'),
            )
            # Shared with the V2 settings PATCH, so both surfaces decide the same way
            # whether a save moves the next scheduled refresh.
            control_center_auto_refresh_settings = resolve_control_center_auto_refresh_settings(
                {
                    'control_center_auto_refresh_enabled': control_center_auto_refresh_enabled,
                    'control_center_auto_refresh_time': incoming_control_center_auto_refresh_time,
                    'control_center_auto_refresh_timezone': incoming_control_center_auto_refresh_timezone,
                },
                settings,
            )
            control_center_auto_refresh_schedule = get_control_center_auto_refresh_schedule(
                control_center_auto_refresh_settings
            )
            control_center_auto_refresh_next_run = control_center_auto_refresh_settings[
                'control_center_auto_refresh_next_run'
            ]

            web_search_consent_message = (
                "When you use Grounding with Bing Search, your customer data is transferred "
                "outside of the Azure compliance boundary to the Grounding with Bing Search service. "
                "Grounding with Bing Search is not subject to the same data processing terms "
                "(including location of processing) and does not have the same compliance standards "
                "and certifications as the Azure AI Agent Service, as described in the "
                "Grounding with Bing Search TOU (https://www.microsoft.com/en-us/bing/apis/grounding-legal). "
                "It is your responsibility to assess whether use of Grounding with Bing Search in your agent "
                "meets your needs and requirements."
            )
            web_search_consent_accepted = form_data.get('web_search_consent_accepted') == 'true'
            requested_enable_web_search = form_data.get('enable_web_search') == 'on'
            enable_web_search = requested_enable_web_search and web_search_consent_accepted

            if requested_enable_web_search and not web_search_consent_accepted:
                flash('Web search requires consent before it can be enabled.', 'warning')

            if enable_web_search and web_search_consent_accepted and not settings.get('web_search_consent_accepted'):
                log_web_search_consent_acceptance(
                    user_id=user_id,
                    admin_email=admin_email,
                    consent_text=web_search_consent_message,
                    source='admin_settings'
                )

            existing_source_review_max_bytes = parse_admin_int(
                settings.get('source_review_max_bytes_per_page'),
                5000000,
                'source_review_max_bytes_per_page',
                5000000
            )
            source_review_max_bytes_mb = max(
                1,
                parse_admin_int(
                    form_data.get('source_review_max_bytes_per_page_mb'),
                    max(1, int(existing_source_review_max_bytes / 1000000)),
                    'source_review_max_bytes_per_page_mb',
                    5
                )
            )
            source_review_runtime_capabilities = get_source_review_runtime_capabilities()
            source_review_settings = get_source_review_config({
                'enable_url_access': form_data.get('enable_url_access') == 'on',
                'url_access_max_chat_urls_per_turn': parse_admin_int(
                    form_data.get('url_access_max_chat_urls_per_turn'),
                    settings.get('url_access_max_chat_urls_per_turn', 10),
                    'url_access_max_chat_urls_per_turn',
                    10
                ),
                'url_access_max_workflow_urls_per_run': parse_admin_int(
                    form_data.get('url_access_max_workflow_urls_per_run'),
                    settings.get('url_access_max_workflow_urls_per_run', 50),
                    'url_access_max_workflow_urls_per_run',
                    50
                ),
                'url_access_allowed_domains': parse_source_review_list(
                    form_data.get('url_access_allowed_domains') or form_data.get('source_review_allowed_domains')
                ),
                'url_access_blocked_domains': parse_source_review_list(
                    form_data.get('url_access_blocked_domains') or form_data.get('source_review_blocked_domains')
                ),
                'require_member_of_url_access_user': form_data.get('require_member_of_url_access_user') == 'on',
                'enable_source_review': form_data.get('enable_source_review') == 'on',
                'require_member_of_deep_research_user': form_data.get('require_member_of_deep_research_user') == 'on',
                'source_review_allow_internal_hosts': form_data.get('source_review_allow_internal_hosts') == 'on',
                'enable_deep_source_review': form_data.get('enable_deep_source_review') == 'on',
                'source_review_default_mode': form_data.get('source_review_default_mode', 'manual'),
                'source_review_max_pages_per_turn': parse_admin_int(
                    form_data.get('source_review_max_pages_per_turn'),
                    settings.get('source_review_max_pages_per_turn', 10),
                    'source_review_max_pages_per_turn',
                    10
                ),
                'source_review_max_seed_pages_per_turn': parse_admin_int(
                    form_data.get('source_review_max_seed_pages_per_turn'),
                    settings.get('source_review_max_seed_pages_per_turn', 10),
                    'source_review_max_seed_pages_per_turn',
                    10
                ),
                'source_review_max_depth': parse_admin_int(
                    form_data.get('source_review_max_depth'),
                    settings.get('source_review_max_depth', 2),
                    'source_review_max_depth',
                    2
                ),
                'source_review_timeout_seconds': parse_admin_int(
                    form_data.get('source_review_timeout_seconds'),
                    settings.get('source_review_timeout_seconds', 30),
                    'source_review_timeout_seconds',
                    30
                ),
                'source_review_max_redirects': parse_admin_int(
                    form_data.get('source_review_max_redirects'),
                    settings.get('source_review_max_redirects', 5),
                    'source_review_max_redirects',
                    5
                ),
                'source_review_max_bytes_per_page': source_review_max_bytes_mb * 1000000,
                'deep_research_max_user_urls_per_turn': parse_admin_int(
                    form_data.get('deep_research_max_user_urls_per_turn'),
                    settings.get('deep_research_max_user_urls_per_turn', 100),
                    'deep_research_max_user_urls_per_turn',
                    100
                ),
                'deep_research_max_search_queries_per_turn': parse_admin_int(
                    form_data.get('deep_research_max_search_queries_per_turn'),
                    settings.get('deep_research_max_search_queries_per_turn', 8),
                    'deep_research_max_search_queries_per_turn',
                    8
                ),
                'deep_research_enable_query_planning': form_data.get('deep_research_enable_query_planning') == 'on',
                'deep_research_enable_ledger_artifact': form_data.get('deep_research_enable_ledger_artifact') == 'on',
                'source_review_enable_llm_planning': form_data.get('source_review_enable_llm_planning') == 'on',
                'source_review_allow_js_rendering': normalize_source_review_js_rendering_enabled(
                    form_data.get('source_review_allow_js_rendering') == 'on',
                    source_review_runtime_capabilities,
                ),
                'source_review_js_load_more_clicks': parse_admin_int(
                    form_data.get('source_review_js_load_more_clicks'),
                    settings.get('source_review_js_load_more_clicks', 12),
                    'source_review_js_load_more_clicks',
                    12
                ),
                'source_review_respect_robots_txt': form_data.get('source_review_respect_robots_txt') == 'on',
                'source_review_allowed_domains': parse_source_review_list(
                    form_data.get('url_access_allowed_domains') or form_data.get('source_review_allowed_domains')
                ),
                'source_review_blocked_domains': parse_source_review_list(
                    form_data.get('url_access_blocked_domains') or form_data.get('source_review_blocked_domains')
                ),
                'source_review_allowed_users': [],
                'source_review_blocked_users': [],
                'source_review_audit_logging': form_data.get('source_review_audit_logging') == 'on',
            })

            requested_enable_file_sync = form_data.get('enable_file_sync') == 'on'
            file_sync_submitted_settings = dict(settings)
            file_sync_submitted_settings.update({
                'enable_redis_cache': form_data.get('enable_redis_cache') == 'on',
                'redis_url': form_data.get('redis_url', '').strip(),
                'redis_key': admin_secret('redis_key'),
                'redis_auth_type': form_data.get('redis_auth_type', '').strip(),
                'redis_service_type': form_data.get('redis_service_type', '').strip() or 'auto',
                'redis_port': form_data.get('redis_port', '').strip(),
                'enable_file_sync': requested_enable_file_sync,
                'enable_file_sync_personal': form_data.get('enable_file_sync_personal') == 'on',
                'enable_file_sync_group': form_data.get('enable_file_sync_group') == 'on',
                'enable_file_sync_public': form_data.get('enable_file_sync_public') == 'on',
                'file_sync_personal_require_app_role': form_data.get('file_sync_personal_require_app_role') == 'on',
                'require_group_assignment_for_file_sync': form_data.get('require_group_assignment_for_file_sync') == 'on',
                'file_sync_allowed_group_ids': file_sync_allowed_group_ids,
                'require_public_workspace_assignment_for_file_sync': form_data.get('require_public_workspace_assignment_for_file_sync') == 'on',
                'file_sync_allowed_public_workspace_ids': file_sync_allowed_public_workspace_ids,
                'file_sync_personal_admin_only': form_data.get('file_sync_personal_admin_only') == 'on',
                'file_sync_group_admin_only': form_data.get('file_sync_group_admin_only') == 'on',
                'file_sync_public_admin_only': form_data.get('file_sync_public_admin_only') == 'on',
                'file_sync_visible_source_types': form_data.getlist('file_sync_visible_source_types'),
                'file_sync_max_sources_per_scope': parse_admin_int(
                    form_data.get('file_sync_max_sources_per_scope'),
                    settings.get('file_sync_max_sources_per_scope', FILE_SYNC_DEFAULTS['file_sync_max_sources_per_scope']),
                    'file_sync_max_sources_per_scope',
                    FILE_SYNC_DEFAULTS['file_sync_max_sources_per_scope']
                ),
                'file_sync_min_schedule_interval_minutes': parse_admin_int(
                    form_data.get('file_sync_min_schedule_interval_minutes'),
                    settings.get('file_sync_min_schedule_interval_minutes', FILE_SYNC_DEFAULTS['file_sync_min_schedule_interval_minutes']),
                    'file_sync_min_schedule_interval_minutes',
                    FILE_SYNC_DEFAULTS['file_sync_min_schedule_interval_minutes']
                ),
                'file_sync_max_files_per_run': parse_admin_int(
                    form_data.get('file_sync_max_files_per_run'),
                    settings.get('file_sync_max_files_per_run', FILE_SYNC_DEFAULTS['file_sync_max_files_per_run']),
                    'file_sync_max_files_per_run',
                    FILE_SYNC_DEFAULTS['file_sync_max_files_per_run']
                ),
                'file_sync_max_bytes_per_run': parse_admin_int(
                    form_data.get('file_sync_max_gb_per_run'),
                    max(1, int(settings.get('file_sync_max_bytes_per_run', FILE_SYNC_DEFAULTS['file_sync_max_bytes_per_run']) / 1073741824)),
                    'file_sync_max_gb_per_run',
                    5
                ) * 1073741824,
                'file_sync_max_concurrent_runs': parse_admin_int(
                    form_data.get('file_sync_max_concurrent_runs'),
                    settings.get('file_sync_max_concurrent_runs', FILE_SYNC_DEFAULTS['file_sync_max_concurrent_runs']),
                    'file_sync_max_concurrent_runs',
                    FILE_SYNC_DEFAULTS['file_sync_max_concurrent_runs']
                ),
                'file_sync_allow_recursive_sources': form_data.get('file_sync_allow_recursive_sources') == 'on',
                'file_sync_default_remote_delete_policy': FILE_SYNC_DEFAULTS['file_sync_default_remote_delete_policy'],
            })
            file_sync_settings = get_file_sync_config(file_sync_submitted_settings)

            if requested_enable_file_sync and not file_sync_settings['redis_ready']:
                flash('File Sync was saved as requested, but it will remain inactive until Redis Cache is enabled and configured.', 'warning')

            # --- Handle Document Classification Toggle ---
            enable_document_classification = form_data.get('enable_document_classification') == 'on'

            # --- Handle Document Classification Categories JSON ---
            document_classification_categories_json = form_data.get("document_classification_categories_json", "[]") # Default to empty list string
            parsed_categories = [] # Initialize
            try:
                parsed_categories_raw = json.loads(document_classification_categories_json)
                # Validation
                if isinstance(parsed_categories_raw, list) and all(
                    isinstance(item, dict) and
                    'label' in item and isinstance(item['label'], str) and item['label'].strip() and # Ensure label is non-empty string
                    'color' in item and isinstance(item['color'], str) and item['color'].startswith('#') # Basic color format check
                    for item in parsed_categories_raw
                ):
                    # Sanitize/clean data slightly
                    parsed_categories = [
                        {'label': item['label'].strip(), 'color': item['color']}
                        for item in parsed_categories_raw
                    ]
                    print(f"Successfully parsed {len(parsed_categories)} classification categories.")
                else:
                     raise ValueError("Invalid format: Expected a list of objects with 'label' and 'color' keys.")

            except (json.JSONDecodeError, ValueError) as e:
                print(f"Error processing document_classification_categories_json: {e}")
                flash(f'Error processing classification categories: {e}. Changes for categories not saved.', 'danger')
                # Keep existing categories from the database instead of overwriting with bad data
                parsed_categories = settings.get('document_classification_categories', []) # Fallback to existing

            # --- Handle External Links Toggle ---
            enable_external_links = form_data.get('enable_external_links') == 'on'

            # --- Handle External Links Menu Name ---
            external_links_menu_name = form_data.get('external_links_menu_name', 'External Links').strip()
            if not external_links_menu_name:  # If empty, set to default
                external_links_menu_name = 'External Links'

            # --- Handle External Links Force Menu ---
            external_links_force_menu = form_data.get('external_links_force_menu') == 'on'

            # --- Handle External Links JSON ---
            external_links_json = form_data.get("external_links_json", "[]") # Default to empty list string
            parsed_external_links = [] # Initialize
            try:
                parsed_external_links_raw = json.loads(external_links_json)
                # Validation
                if isinstance(parsed_external_links_raw, list) and all(
                    isinstance(item, dict) and
                    'label' in item and isinstance(item['label'], str) and item['label'].strip() and # Ensure label is non-empty string
                    'url' in item and isinstance(item['url'], str) and item['url'].strip() # Ensure URL is non-empty string
                    for item in parsed_external_links_raw
                ):
                    # Sanitize/clean data slightly
                    parsed_external_links = [
                        {'label': item['label'].strip(), 'url': item['url'].strip()}
                        for item in parsed_external_links_raw
                    ]
                    print(f"Successfully parsed {len(parsed_external_links)} external links.")
                else:
                     raise ValueError("Invalid format: Expected a list of objects with 'label' and 'url' keys.")

            except (json.JSONDecodeError, ValueError) as e:
                print(f"Error processing external_links_json: {e}")
                flash(f'Error processing external links: {e}. Changes for external links not saved.', 'danger')
                # Keep existing external links from the database instead of overwriting with bad data
                parsed_external_links = settings.get('external_links', []) # Fallback to existing

            enable_custom_pages = form_data.get('enable_custom_pages') == 'on'
            custom_pages_was_enabled = bool(settings.get('enable_custom_pages', False))
            custom_pages_restart_acknowledged = form_data.get('custom_pages_restart_acknowledged') == 'on'
            if enable_custom_pages and not custom_pages_was_enabled and not custom_pages_restart_acknowledged:
                flash(
                    'Custom Pages requires acknowledgement that the App Service must be restarted before it is fully enabled. The feature was not enabled.',
                    'danger'
                )
                enable_custom_pages = False
            custom_pages_menu_name = form_data.get('custom_pages_menu_name', 'Custom Pages').strip()
            if not custom_pages_menu_name:
                custom_pages_menu_name = 'Custom Pages'
            custom_pages_force_menu = form_data.get('custom_pages_force_menu') == 'on'

            enable_support_menu = form_data.get('enable_support_menu') == 'on'
            support_menu_name = form_data.get('support_menu_name', 'Support').strip()
            if not support_menu_name:
                support_menu_name = 'Support'

            enable_support_send_feedback = form_data.get('enable_support_send_feedback') == 'on'
            support_feedback_recipient_email = form_data.get('support_feedback_recipient_email', '').strip()
            if enable_support_send_feedback and not support_feedback_recipient_email:
                flash('Support Send Feedback requires a recipient email. The Send Feedback entry was disabled.', 'warning')
                enable_support_send_feedback = False
            elif support_feedback_recipient_email and '@' not in support_feedback_recipient_email:
                flash('Support feedback recipient email must be a valid email address. The Send Feedback entry was disabled.', 'warning')
                support_feedback_recipient_email = ''
                enable_support_send_feedback = False

            enable_support_latest_features = form_data.get('enable_support_latest_features') == 'on'
            enable_support_latest_feature_documentation_links = (
                form_data.get('enable_support_latest_feature_documentation_links') == 'on'
            )
            support_latest_features_visibility = {}
            for feature in get_support_latest_feature_catalog():
                field_name = f"support_latest_feature_{feature['id']}"
                support_latest_features_visibility[feature['id']] = form_data.get(field_name) == 'on'
            support_latest_features_visibility = normalize_support_latest_features_visibility(
                support_latest_features_visibility
            )

            current_document_action_capabilities = normalize_document_action_capabilities(settings)
            document_action_capabilities = normalize_document_action_capabilities({
                'document_action_capabilities': {
                    'analyze': {
                        'enabled': form_data.get('document_action_analyze_enabled') == 'on',
                        'chat_max_documents': parse_admin_int(
                            form_data.get('document_action_analyze_chat_max_documents'),
                            current_document_action_capabilities.get('analyze', {}).get('chat_max_documents', 3),
                            'document_action_analyze_chat_max_documents',
                            3,
                        ),
                        'workflow_max_documents': parse_admin_int(
                            form_data.get('document_action_analyze_workflow_max_documents'),
                            current_document_action_capabilities.get('analyze', {}).get('workflow_max_documents', 10),
                            'document_action_analyze_workflow_max_documents',
                            10,
                        ),
                    },
                    'comparison': {
                        'enabled': form_data.get('document_action_comparison_enabled') == 'on',
                        'chat_max_documents': parse_admin_int(
                            form_data.get('document_action_comparison_chat_max_documents'),
                            current_document_action_capabilities.get('comparison', {}).get('chat_max_documents', 3),
                            'document_action_comparison_chat_max_documents',
                            3,
                        ),
                        'workflow_max_documents': parse_admin_int(
                            form_data.get('document_action_comparison_workflow_max_documents'),
                            current_document_action_capabilities.get('comparison', {}).get('workflow_max_documents', 10),
                            'document_action_comparison_workflow_max_documents',
                            10,
                        ),
                    },
                    'merge': {
                        'enabled': form_data.get('document_action_merge_enabled') == 'on',
                        'chat_max_documents': parse_admin_int(
                            form_data.get('document_action_merge_chat_max_documents'),
                            current_document_action_capabilities.get('merge', {}).get('chat_max_documents', 10),
                            'document_action_merge_chat_max_documents',
                            10,
                        ),
                        'workflow_max_documents': parse_admin_int(
                            form_data.get('document_action_merge_workflow_max_documents'),
                            current_document_action_capabilities.get('merge', {}).get('workflow_max_documents', 100),
                            'document_action_merge_workflow_max_documents',
                            100,
                        ),
                        'chat_max_rows': parse_admin_int(
                            form_data.get('document_action_merge_chat_max_rows'),
                            current_document_action_capabilities.get('merge', {}).get('chat_max_rows', 250000),
                            'document_action_merge_chat_max_rows',
                            250000,
                        ),
                        'workflow_max_rows': parse_admin_int(
                            form_data.get('document_action_merge_workflow_max_rows'),
                            current_document_action_capabilities.get('merge', {}).get('workflow_max_rows', 1000000),
                            'document_action_merge_workflow_max_rows',
                            1000000,
                        ),
                    },
                }
            })

            # Enhanced Citations...
            enable_enhanced_citations = form_data.get('enable_enhanced_citations') == 'on'
            office_docs_storage_account_blob_endpoint = form_data.get('office_docs_storage_account_blob_endpoint', '').strip()
            office_docs_storage_account_url = form_data.get('office_docs_storage_account_url', '').strip()

            
            # Validate that if enhanced citations are enabled, a connection string is provided
            if enable_enhanced_citations and not (office_docs_storage_account_blob_endpoint or office_docs_storage_account_url):
                flash("Enhanced Citations cannot be enabled without providing a connection string or blob service endpoint. Feature has been disabled.", "danger")
                enable_enhanced_citations = False

            # Model JSON Parsing (Your existing logic is fine)
            gpt_model_json = form_data.get('gpt_model_json', '')
            embedding_model_json = form_data.get('embedding_model_json', '')
            image_gen_model_json = form_data.get('image_gen_model_json', '')
            try:
                gpt_model_obj = json.loads(gpt_model_json) if gpt_model_json else {'selected': [], 'all': []}
            except Exception as e:
                print(f"Error parsing gpt_model_json: {e}")
                flash('Error parsing GPT model data. Changes may not be saved.', 'warning')
                log_event(f"Error parsing GPT model data: {e}", level=logging.ERROR)
                gpt_model_obj = settings.get('gpt_model', {'selected': [], 'all': []}) # Fallback
                
            try:
                embedding_model_obj = json.loads(embedding_model_json) if embedding_model_json else {'selected': [], 'all': []}
            except Exception as e:
                print(f"Error parsing embedding_model_json: {e}")
                flash('Error parsing Embedding model data. Changes may not be saved.', 'warning')
                log_event(f"Error parsing Embedding model data: {e}", level=logging.ERROR)
                embedding_model_obj = settings.get('embedding_model', {'selected': [], 'all': []}) # Fallback
            try:
                image_gen_model_obj = json.loads(image_gen_model_json) if image_gen_model_json else {'selected': [], 'all': []}
            except Exception as e:
                print(f"Error parsing image_gen_model_json: {e}")
                flash('Error parsing Image Gen model data. Changes may not be saved.', 'warning')
                log_event(f"Error parsing Image Gen model data: {e}", level=logging.ERROR)
                image_gen_model_obj = settings.get('image_gen_model', {'selected': [], 'all': []}) # Fallback

            requested_enable_multi_model_endpoints = form_data.get('enable_multi_model_endpoints') == 'on'
            existing_model_endpoints = settings.get('model_endpoints', []) or []
            model_endpoints_json = form_data.get('model_endpoints_json', json.dumps(existing_model_endpoints))
            parsed_model_endpoints = []
            try:
                parsed_model_endpoints_raw = json.loads(model_endpoints_json) if model_endpoints_json else []
                if isinstance(parsed_model_endpoints_raw, list):
                    parsed_model_endpoints = parsed_model_endpoints_raw
                else:
                    raise ValueError("Invalid format: model_endpoints must be a list.")
            except (json.JSONDecodeError, ValueError) as e:
                log_event("[MODEL_ENDPOINT] Invalid model endpoint settings payload.", level=logging.WARNING)
                flash('Model endpoint data is invalid. No settings were saved.', 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            existing_multi_endpoints_enabled = settings.get('enable_multi_model_endpoints', False)
            enable_multi_model_endpoints = coerce_multi_model_endpoint_enablement(
                existing_multi_endpoints_enabled,
                requested_enable_multi_model_endpoints,
            )
            model_endpoint_identity_header_enabled = (
                form_data.get('model_endpoint_identity_header_enabled') == 'on'
            )
            model_endpoint_identity_header_name = normalize_model_endpoint_identity_header_name(
                form_data.get('model_endpoint_identity_header_name'),
                fallback=DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
            )
            model_endpoint_identity_header_value_type = normalize_model_endpoint_identity_header_value_type(
                form_data.get('model_endpoint_identity_header_value_type')
            )
            should_migrate_endpoints = enable_multi_model_endpoints and not existing_multi_endpoints_enabled
            migration_notice = settings.get('multi_endpoint_migration_notice', {
                'enabled': False,
                'message': '',
                'created_at': None
            })
            migration_notice['enabled'] = False
            migration_notice['message'] = ''
            migrated_at = settings.get('multi_endpoint_migrated_at')

            if should_migrate_endpoints and not filter_model_endpoints_by_capability(parsed_model_endpoints, "chat"):
                migrated_endpoints = build_migrated_model_endpoints_from_legacy(settings)
                parsed_model_endpoints = list(parsed_model_endpoints) + migrated_endpoints
                migrated_models = migrated_endpoints[0]['models'] if migrated_endpoints else []
                debug_print(f"Migrated {len(migrated_models)} models to new multi-endpoint configuration.")
                log_event(f"Migrated {len(migrated_models)} models to new multi-endpoint configuration.", level=logging.INFO)
                log_general_admin_action(
                    admin_user_id=user_id,
                    admin_email=admin_email,
                    action='Enabled and migrated multi-model endpoints',
                    description=f'Migrated {len(migrated_models)} models to multi-endpoint configuration.'
                )


                migrated_at = datetime.now(timezone.utc).isoformat()
                migration_notice['created_at'] = migrated_at

            try:
                parsed_model_endpoints = merge_model_endpoints_with_existing(parsed_model_endpoints, existing_model_endpoints)
                parsed_model_endpoints, _ = normalize_model_endpoints(parsed_model_endpoints)
            except (ModelTokenBudgetError, AIConnectionError) as exc:
                log_event(
                    "[MODEL_ENDPOINT] Model token-budget validation failed",
                    extra={"exception_type": type(exc).__name__, "code": exc.code},
                    level=logging.WARNING,
                )
                flash(exc.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            custom_endpoint_validation_settings = dict(settings)
            custom_endpoint_validation_settings['allow_private_custom_model_endpoints'] = (
                form_data.get('allow_private_custom_model_endpoints') == 'on'
            )
            custom_endpoint_validation_settings['allow_insecure_custom_model_endpoints'] = (
                form_data.get('allow_insecure_custom_model_endpoints') == 'on'
            )
            custom_endpoint_validation_settings['custom_model_endpoint_ca_bundle_path'] = (
                form_data.get('custom_model_endpoint_ca_bundle_path', '').strip()
            )
            try:
                validate_custom_model_endpoints(
                    parsed_model_endpoints,
                    custom_endpoint_validation_settings,
                )
                validate_model_endpoint_ca_choices(parsed_model_endpoints, custom_endpoint_validation_settings)
            except CABundleError as exc:
                log_event(
                    "[MODEL_CA_BUNDLES] Global endpoint trust validation failed.",
                    extra={"code": exc.code}, level=logging.WARNING,
                )
                flash(exc.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            except ModelEndpointValidationError as exc:
                log_event(
                    "[MODEL_ENDPOINT] Custom model endpoint validation failed",
                    extra={"exception_type": type(exc).__name__},
                    level=logging.WARNING,
                )
                flash(exc.public_message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            existing_endpoints_by_id = {
                endpoint.get('id'): endpoint
                for endpoint in existing_model_endpoints
                if isinstance(endpoint, dict) and endpoint.get('id')
            }
            saved_endpoint_ids = {
                endpoint.get('id')
                for endpoint in parsed_model_endpoints
                if isinstance(endpoint, dict) and endpoint.get('id')
            }
            default_model_selection_json = form_data.get('default_model_selection_json', '{}')
            parsed_default_model_selection = {}
            try:
                parsed_default_model_selection_raw = (
                    json.loads(default_model_selection_json) if default_model_selection_json else {}
                )
                if isinstance(parsed_default_model_selection_raw, dict):
                    parsed_default_model_selection = parsed_default_model_selection_raw
                else:
                    raise ValueError("Invalid format: default_model_selection must be an object.")
            except (json.JSONDecodeError, ValueError) as e:
                print(f"Error processing default_model_selection_json: {e}")
                flash(f"Error processing default model selection: {e}. Changes not saved.", 'danger')
                parsed_default_model_selection = settings.get('default_model_selection', {})

            normalized_default_model_selection, default_selection_warning = (
                resolve_default_model_selection(
                    parsed_default_model_selection,
                    parsed_model_endpoints,
                    multi_endpoint_enabled=enable_multi_model_endpoints,
                )
            )
            if default_selection_warning:
                flash(default_selection_warning, 'warning')

            enable_default_model_for_new_conversations = (
                enable_multi_model_endpoints
                and form_data.get('enable_default_model_for_new_conversations') == 'on'
            )
            default_reasoning_effort = (
                form_data.get('default_reasoning_effort', '').strip().lower()
            )
            if default_reasoning_effort not in ('', 'none', 'minimal', 'low', 'medium', 'high'):
                flash('Default reasoning effort is not valid. Please select a supported value.', 'warning')
                default_reasoning_effort = ''
            if not enable_default_model_for_new_conversations:
                default_reasoning_effort = ''

            metadata_selection_json = form_data.get('metadata_extraction_model_selection_json', '{}')
            parsed_metadata_model_selection = {}
            try:
                parsed_metadata_model_selection_raw = (
                    json.loads(metadata_selection_json) if metadata_selection_json else {}
                )
                if isinstance(parsed_metadata_model_selection_raw, dict):
                    parsed_metadata_model_selection = parsed_metadata_model_selection_raw
                else:
                    raise ValueError("Invalid format: metadata_extraction_model_selection must be an object.")
            except (json.JSONDecodeError, ValueError) as e:
                print(f"Error processing metadata_extraction_model_selection_json: {e}")
                flash(f"Error processing metadata extraction model selection: {e}. Changes not saved.", 'danger')
                parsed_metadata_model_selection = settings.get('metadata_extraction_model_selection', {})

            normalized_metadata_model_selection = {
                'endpoint_id': str(parsed_metadata_model_selection.get('endpoint_id') or '').strip(),
                'model_id': str(parsed_metadata_model_selection.get('model_id') or '').strip(),
                'provider': str(parsed_metadata_model_selection.get('provider') or '').strip().lower()
            }
            metadata_extraction_model_deployment = form_data.get('metadata_extraction_model', '').strip()

            if not enable_multi_model_endpoints:
                normalized_metadata_model_selection = {
                    'endpoint_id': '',
                    'model_id': '',
                    'provider': ''
                }
            elif normalized_metadata_model_selection['endpoint_id'] and normalized_metadata_model_selection['model_id']:
                endpoint_cfg = next(
                    (e for e in parsed_model_endpoints if e.get('id') == normalized_metadata_model_selection['endpoint_id']),
                    None
                )
                if not endpoint_cfg or not endpoint_cfg.get('enabled', True):
                    flash('Metadata extraction model endpoint is not available. Please select a valid endpoint.', 'warning')
                    normalized_metadata_model_selection = {
                        'endpoint_id': '',
                        'model_id': '',
                        'provider': ''
                    }
                else:
                    models = endpoint_cfg.get('models', []) or []
                    model_cfg = next(
                        (m for m in models if m.get('id') == normalized_metadata_model_selection['model_id']),
                        None
                    )
                    if not model_cfg or not model_cfg.get('enabled', True):
                        flash('Metadata extraction model is not available. Please select a valid model.', 'warning')
                        normalized_metadata_model_selection = {
                            'endpoint_id': '',
                            'model_id': '',
                            'provider': ''
                        }
                    else:
                        endpoint_provider = (endpoint_cfg.get('provider') or '').strip().lower()
                        if endpoint_provider:
                            normalized_metadata_model_selection['provider'] = endpoint_provider
                        metadata_extraction_model_deployment = str(
                            resolve_model_endpoint_request_model(
                                endpoint_cfg,
                                model_cfg,
                            )
                        ).strip()
            else:
                normalized_metadata_model_selection = {
                    'endpoint_id': '',
                    'model_id': '',
                    'provider': ''
                }

            # --- Extract banner fields from form_data ---
            classification_banner_enabled = form_data.get('classification_banner_enabled') == 'on'
            classification_banner_text = form_data.get('classification_banner_text', '').strip()
            classification_banner_color = form_data.get('classification_banner_color', '#ffc107').strip()
            classification_banner_text_color = form_data.get('classification_banner_text_color', '#ffffff').strip()

            try:
                shared_map_server_url = normalize_map_server_url(form_data.get('shared_map_server_url', ''))
                shared_map_server_audience = normalize_map_server_audience(form_data.get('shared_map_server_audience', ''))
            except ValueError as exc:
                flash(f"Shared map server: {exc}", 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings', _anchor='actions'))
            try:
                geospatial_max_vertices = normalize_vertex_limit(form_data.get('geospatial_max_vertices'))
                geospatial_max_features = normalize_feature_limit(form_data.get('geospatial_max_features_returned'))
            except ValueError as exc:
                flash(f"Geospatial: {exc}", 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings', _anchor='actions'))
            try:
                planetary_computer_max_scenes = normalize_scene_limit(
                    form_data.get('planetary_computer_max_scenes_per_search'),
                )
            except ValueError as exc:
                flash(f"Planetary Computer: {exc}", 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings', _anchor='actions'))

            agents_page_title = normalize_agents_page_text(
                form_data.get('agents_page_title'),
                AGENTS_PAGE_DEFAULTS['agents_page_title'],
                120,
            )
            agents_page_subtitle = normalize_agents_page_text(
                form_data.get('agents_page_subtitle'),
                AGENTS_PAGE_DEFAULTS['agents_page_subtitle'],
                240,
            )
            agents_page_hero_color_mode = normalize_agents_page_color_mode(
                form_data.get('agents_page_hero_color_mode')
            )
            agents_page_hero_primary_color = normalize_agents_page_color(
                form_data.get('agents_page_hero_primary_color'),
                AGENTS_PAGE_DEFAULTS['agents_page_hero_primary_color'],
            )
            agents_page_hero_secondary_color = normalize_agents_page_color(
                form_data.get('agents_page_hero_secondary_color'),
                AGENTS_PAGE_DEFAULTS['agents_page_hero_secondary_color'],
            )
            agents_page_disclaimer_markdown = normalize_agents_page_text(
                form_data.get('agents_page_disclaimer_markdown'),
                '',
                3000,
            )
            agents_page_show_instructions_in_details = form_data.get(
                'agents_page_show_instructions_in_details'
            ) == 'on'
            agents_page_promoted_popular_agents = normalize_agents_page_promoted_popular_agents(
                form_data.get('agents_page_promoted_popular_agents_json')
            )
            agents_page_promoted_popular_order = normalize_agents_page_promoted_popular_order(
                form_data.get('agents_page_promoted_popular_order')
            )
            agents_page_promoted_popular_tag_enabled = form_data.get(
                'agents_page_promoted_popular_tag_enabled'
            ) == 'on'
            agents_page_promoted_popular_tag_label = normalize_agents_page_promoted_popular_tag_label(
                form_data.get('agents_page_promoted_popular_tag_label')
            )

            # --- Application Insights Logging Toggle ---
            enable_appinsights_global_logging = form_data.get('enable_appinsights_global_logging') == 'on'
            
            # --- Debug Logging Toggle ---
            enable_debug_logging = form_data.get('enable_debug_logging') == 'on'
            
            # --- Debug Logging Timer Settings ---
            # The turnoff rules are shared with the V2 settings PATCH and the background
            # checker, so a timer behaves the same whichever surface saved it.
            debug_logging_timer = resolve_logging_timer_settings(
                'debug',
                {
                    'enable_debug_logging': enable_debug_logging,
                    'debug_logging_timer_enabled': form_data.get('enable_debug_logging_timer') == 'on',
                    'debug_timer_value': form_data.get('debug_timer_value', 1),
                    'debug_timer_unit': form_data.get('debug_timer_unit', 'hours'),
                },
                settings,
            )
            debug_logging_timer_enabled = debug_logging_timer['debug_logging_timer_enabled']
            debug_timer_value = debug_logging_timer['debug_timer_value']
            debug_timer_unit = debug_logging_timer['debug_timer_unit']
            debug_logging_turnoff_time_str = debug_logging_timer['debug_logging_turnoff_time']

            # --- Orchestration Harness Telemetry Logging and its timer ---
            harness_telemetry = {
                'enable_orchestration_harness_telemetry': (
                    form_data.get('enable_orchestration_harness_telemetry') == 'on'
                ),
            }
            harness_telemetry.update(resolve_logging_timer_settings(
                'harness',
                {
                    **harness_telemetry,
                    'orchestration_harness_telemetry_timer_enabled': (
                        form_data.get('orchestration_harness_telemetry_timer_enabled') == 'on'
                    ),
                    'harness_timer_value': form_data.get('harness_timer_value', 1),
                    'harness_timer_unit': form_data.get('harness_timer_unit', 'hours'),
                },
                settings,
            ))

            # --- Cosmos Throughput Telemetry Logging and its timer ---
            cosmos_throughput_telemetry = {
                'enable_cosmos_throughput_telemetry': (
                    form_data.get('enable_cosmos_throughput_telemetry') == 'on'
                ),
            }
            cosmos_throughput_telemetry.update(resolve_logging_timer_settings(
                'cosmos',
                {
                    **cosmos_throughput_telemetry,
                    'cosmos_throughput_telemetry_timer_enabled': (
                        form_data.get('cosmos_throughput_telemetry_timer_enabled') == 'on'
                    ),
                    'cosmos_timer_value': form_data.get('cosmos_timer_value', 1),
                    'cosmos_timer_unit': form_data.get('cosmos_timer_unit', 'hours'),
                },
                settings,
            ))

            # --- File Processing Logs Timer Settings ---
            enable_file_processing_logs = form_data.get('enable_file_processing_logs') == 'on'
            file_processing_logs_timer = resolve_logging_timer_settings(
                'file',
                {
                    'enable_file_processing_logs': enable_file_processing_logs,
                    'file_processing_logs_timer_enabled': form_data.get('enable_file_processing_logs_timer') == 'on',
                    'file_timer_value': form_data.get('file_timer_value', 1),
                    'file_timer_unit': form_data.get('file_timer_unit', 'hours'),
                },
                settings,
            )
            file_processing_logs_timer_enabled = file_processing_logs_timer['file_processing_logs_timer_enabled']
            file_timer_value = file_processing_logs_timer['file_timer_value']
            file_timer_unit = file_processing_logs_timer['file_timer_unit']
            file_processing_logs_turnoff_time_str = file_processing_logs_timer['file_processing_logs_turnoff_time']

            # --- Retention Policy Settings ---
            enable_retention_policy_personal = form_data.get('enable_retention_policy_personal') == 'on'
            enable_retention_policy_group = form_data.get('enable_retention_policy_group') == 'on'
            enable_retention_policy_public = form_data.get('enable_retention_policy_public') == 'on'
            retention_policy_execution_hour = int(form_data.get('retention_policy_execution_hour', 2))
            
            # Default retention policy values for each workspace type
            default_retention_conversation_personal = form_data.get('default_retention_conversation_personal', 'none')
            default_retention_document_personal = form_data.get('default_retention_document_personal', 'none')
            default_retention_conversation_group = form_data.get('default_retention_conversation_group', 'none')
            default_retention_document_group = form_data.get('default_retention_document_group', 'none')
            default_retention_conversation_public = form_data.get('default_retention_conversation_public', 'none')
            default_retention_document_public = form_data.get('default_retention_document_public', 'none')
            
            # Validate execution hour (0-23)
            if retention_policy_execution_hour < 0 or retention_policy_execution_hour > 23:
                retention_policy_execution_hour = 2  # Default to 2 AM
            
            # Calculate next scheduled execution time if any retention policy is enabled
            retention_policy_next_run = None
            if enable_retention_policy_personal or enable_retention_policy_group or enable_retention_policy_public:
                now = datetime.now(timezone.utc)
                # Create next run datetime with the specified hour
                next_run = now.replace(hour=retention_policy_execution_hour, minute=0, second=0, microsecond=0)
                
                # If the scheduled time has already passed today, schedule for tomorrow
                if next_run <= now:
                    next_run = next_run + timedelta(days=1)
                
                retention_policy_next_run = next_run.isoformat()

            # --- User Agreement Settings ---
            enable_user_agreement = form_data.get('enable_user_agreement') == 'on'
            user_agreement_text = form_data.get('user_agreement_text', '').strip()
            enable_user_agreement_daily = form_data.get('enable_user_agreement_daily') == 'on'
            
            # Build apply_to list from checkboxes
            user_agreement_apply_to = []
            if form_data.get('user_agreement_apply_personal') == 'on':
                user_agreement_apply_to.append('personal')
            if form_data.get('user_agreement_apply_group') == 'on':
                user_agreement_apply_to.append('group')
            if form_data.get('user_agreement_apply_public') == 'on':
                user_agreement_apply_to.append('public')
            if form_data.get('user_agreement_apply_chat') == 'on':
                user_agreement_apply_to.append('chat')
            
            # Validate word count (max 200 words)
            if enable_user_agreement and user_agreement_text:
                word_count = len(user_agreement_text.split())
                if word_count > 200:
                    flash('User Agreement text exceeds 200 word limit. Please shorten the text.', 'warning')

            # --- Terms of Use Settings ---
            enable_terms_of_use = form_data.get('enable_terms_of_use') == 'on'
            terms_of_use_title = normalize_terms_of_use_text(
                form_data.get('terms_of_use_title'),
                fallback='Terms of Use',
                max_length=TERMS_OF_USE_MAX_TITLE_LENGTH,
            )
            terms_of_use_message = normalize_terms_of_use_text(
                form_data.get('terms_of_use_message'),
                max_length=TERMS_OF_USE_MAX_MESSAGE_LENGTH,
            )
            terms_of_use_frequency = normalize_terms_of_use_frequency(
                form_data.get('terms_of_use_frequency')
            )
            terms_of_use_accept_button_text = normalize_terms_of_use_text(
                form_data.get('terms_of_use_accept_button_text'),
                fallback='Accept and continue',
                max_length=TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH,
            )
            terms_of_use_decline_button_text = normalize_terms_of_use_text(
                form_data.get('terms_of_use_decline_button_text'),
                fallback='Cancel',
                max_length=TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH,
            )
            raw_terms_of_use_decline_redirect_url = form_data.get(
                'terms_of_use_decline_redirect_url',
                TERMS_OF_USE_DEFAULT_REDIRECT,
            )
            terms_of_use_decline_redirect_url = normalize_terms_of_use_redirect_url(
                raw_terms_of_use_decline_redirect_url
            )
            if (
                raw_terms_of_use_decline_redirect_url.strip()
                and terms_of_use_decline_redirect_url != raw_terms_of_use_decline_redirect_url.strip()
            ):
                flash('Terms of Use cancel redirect was invalid and has been reset to the default.', 'warning')

            if enable_terms_of_use and not terms_of_use_message:
                flash('Terms of Use message is required when the feature is enabled.', 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            # --- AI Notice Settings ---
            enable_ai_notice = form_data.get('enable_ai_notice') == 'on'
            ai_notice_message = normalize_ai_notice_message(
                form_data.get('ai_notice_message')
            )
            ai_notice_frequency = normalize_ai_notice_frequency(
                form_data.get('ai_notice_frequency')
            )
            if enable_ai_notice and not ai_notice_message:
                flash('AI notice message is required when the feature is enabled.', 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            # --- Authentication & Redirect Settings ---
            enable_front_door = form_data.get('enable_front_door') == 'on'
            front_door_url = form_data.get('front_door_url', '').strip()
            
            # Validate Front Door URL if provided
            def is_valid_url(url):
                if not url:
                    return True  # Empty URL is valid (no redirect)
                import re
                url_pattern = re.compile(
                    r'^https?://'  # http:// or https://
                    r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+[A-Z]{2,6}\.?|'  # domain...
                    r'localhost|'  # localhost...
                    r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})'  # ...or ip
                    r'(?::\d+)?'  # optional port
                    r'(?:/?|[/?]\S+)$', re.IGNORECASE)
                return url_pattern.match(url) is not None
            
            if front_door_url and not is_valid_url(front_door_url):
                flash('Invalid Front Door URL format. Please provide a valid HTTP/HTTPS URL.', 'danger')
                front_door_url = ''

            try:
                cosmos_throughput_container_policies = json.loads(
                    form_data.get('cosmos_throughput_container_policies_json') or '{}'
                )
                if not isinstance(cosmos_throughput_container_policies, dict):
                    cosmos_throughput_container_policies = {}
            except Exception:
                flash('Container throughput policies could not be parsed and were not updated.', 'warning')
                cosmos_throughput_container_policies = settings.get('cosmos_throughput_container_policies', {})

            cosmos_throughput_candidate_settings = {
                **settings,
                'cosmos_throughput_autoscale_enabled': form_data.get('cosmos_throughput_autoscale_enabled') == 'on',
                'cosmos_throughput_auto_scale_up_enabled': form_data.get('cosmos_throughput_auto_scale_up_enabled') == 'on',
                'cosmos_throughput_auto_scale_down_enabled': form_data.get('cosmos_throughput_auto_scale_down_enabled') == 'on',
                'cosmos_throughput_subscription_id': form_data.get('cosmos_throughput_subscription_id', '').strip(),
                'cosmos_throughput_resource_group': form_data.get('cosmos_throughput_resource_group', '').strip(),
                'cosmos_throughput_account_name': form_data.get('cosmos_throughput_account_name', '').strip(),
                'cosmos_throughput_database_name': form_data.get('cosmos_throughput_database_name', '').strip(),
                'cosmos_throughput_metrics_window_minutes': form_data.get('cosmos_throughput_metrics_window_minutes'),
                'cosmos_throughput_scale_up_threshold_percent': form_data.get('cosmos_throughput_scale_up_threshold_percent'),
                'cosmos_throughput_scale_down_threshold_percent': form_data.get('cosmos_throughput_scale_down_threshold_percent'),
                'cosmos_throughput_scale_up_step_ru': form_data.get('cosmos_throughput_scale_up_step_ru'),
                'cosmos_throughput_scale_down_step_ru': form_data.get('cosmos_throughput_scale_down_step_ru'),
                'cosmos_throughput_scale_up_cooldown_minutes': form_data.get('cosmos_throughput_scale_up_cooldown_minutes'),
                'cosmos_throughput_scale_down_cooldown_minutes': form_data.get('cosmos_throughput_scale_down_cooldown_minutes'),
                'cosmos_throughput_min_ru': form_data.get('cosmos_throughput_min_ru'),
                'cosmos_throughput_max_ru': form_data.get('cosmos_throughput_max_ru'),
                'cosmos_throughput_ignore_min_limit': form_data.get('cosmos_throughput_ignore_min_limit') == 'on',
                'cosmos_throughput_ignore_max_limit': form_data.get('cosmos_throughput_ignore_max_limit') == 'on',
                'cosmos_throughput_convert_manual_to_autoscale_enabled': form_data.get('cosmos_throughput_convert_manual_to_autoscale_enabled') == 'on',
                'cosmos_throughput_enforce_container_defaults': form_data.get('cosmos_throughput_enforce_container_defaults') == 'on',
                'cosmos_throughput_container_policies': cosmos_throughput_container_policies,
            }
            cosmos_throughput_validation_errors = validate_cosmos_throughput_policy_settings(
                cosmos_throughput_candidate_settings,
            )
            if cosmos_throughput_validation_errors:
                for validation_error in cosmos_throughput_validation_errors:
                    flash(validation_error, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings'))

            cosmos_throughput_settings = normalize_cosmos_throughput_settings(cosmos_throughput_candidate_settings)

            document_access_index_backfill_batch_size = min(
                1000,
                max(
                    1,
                    parse_admin_int(
                        form_data.get('document_access_index_backfill_batch_size'),
                        settings.get('document_access_index_backfill_batch_size', 200),
                        'document_access_index_backfill_batch_size',
                        200,
                    ),
                ),
            )
            document_access_index_repair_batch_size = min(
                500,
                max(
                    1,
                    parse_admin_int(
                        form_data.get('document_access_index_repair_batch_size'),
                        settings.get('document_access_index_repair_batch_size', 100),
                        'document_access_index_repair_batch_size',
                        100,
                    ),
                ),
            )
            document_access_index_cache_ttl_seconds = min(
                900,
                max(
                    60,
                    parse_admin_int(
                        form_data.get('document_access_index_cache_ttl_seconds'),
                        settings.get('document_access_index_cache_ttl_seconds', 900),
                        'document_access_index_cache_ttl_seconds',
                        900,
                    ),
                ),
            )
            conversation_cache_ttl_seconds = max(
                0,
                parse_admin_int(
                    form_data.get('conversation_cache_ttl_seconds'),
                    settings.get('conversation_cache_ttl_seconds', 120),
                    'conversation_cache_ttl_seconds',
                    120,
                ),
            )
            model_stream_read_timeout_seconds = max(
                30,
                min(
                    600,
                    parse_admin_int(
                        form_data.get('model_stream_read_timeout_seconds'),
                        settings.get('model_stream_read_timeout_seconds', 120),
                        'model_stream_read_timeout_seconds',
                        120,
                    ),
                ),
            )
            document_action_timeout_seconds = max(
                60,
                min(
                    900,
                    parse_admin_int(
                        form_data.get('document_action_timeout_seconds'),
                        settings.get('document_action_timeout_seconds', 300),
                        'document_action_timeout_seconds',
                        300,
                    ),
                ),
            )
            stream_disconnect_grace_seconds = max(
                0,
                min(
                    300,
                    parse_admin_int(
                        form_data.get('stream_disconnect_grace_seconds'),
                        settings.get('stream_disconnect_grace_seconds', 60),
                        'stream_disconnect_grace_seconds',
                        60,
                    ),
                ),
            )
            model_call_max_retries = max(
                0,
                min(
                    3,
                    parse_admin_int(
                        form_data.get('model_call_max_retries'),
                        settings.get('model_call_max_retries', 1),
                        'model_call_max_retries',
                        1,
                    ),
                ),
            )
            dai_debug_enabled = bool(settings.get('enable_dai_debug', False))
            document_access_index_shadow_validation_enabled = (
                form_data.get('enable_document_access_index_shadow_validation') == 'on'
                if dai_debug_enabled
                else bool(settings.get('enable_document_access_index_shadow_validation', False))
            )
            document_access_index_cache_enabled = (
                form_data.get('enable_document_access_index_cache') == 'on'
                if dai_debug_enabled
                else bool(settings.get('enable_document_access_index_cache', True))
            )

            # --- Chunk Size Overrides ---
            chunk_size_defaults = get_chunk_size_defaults()
            existing_chunk_sizes = settings.get('chunk_size', {}) if isinstance(settings, dict) else {}
            chunk_size_caps = get_chunk_size_caps_by_key(settings)
            enable_chunk_size_override = form_data.get('enable_chunk_size_override') == 'on'
            normalized_chunk_sizes = {}
            chunk_size_warning_keys = []

            for key, meta in chunk_size_defaults.items():
                field_name = f"chunk_size_{key}"
                incoming_raw = form_data.get(field_name, '')
                stored_meta = existing_chunk_sizes.get(key, {}) if isinstance(existing_chunk_sizes, dict) else {}

                try:
                    parsed_value = int(incoming_raw) if incoming_raw not in [None, ''] else int(stored_meta.get('value', meta.get('value', 1)))
                except Exception:
                    parsed_value = meta.get('value', 1)

                unit = stored_meta.get('unit', meta.get('unit', 'words'))
                # Each unit has its own cap, because a word count and a character count cannot
                # share one numeric limit and still stay inside the embedding token budget.
                key_cap = chunk_size_caps.get(key, get_chunk_size_cap(settings, unit))

                sanitized_value = max(1, parsed_value)
                if sanitized_value > key_cap:
                    chunk_size_warning_keys.append(f"{key.upper()} ({key_cap} {unit})")
                sanitized_value = min(sanitized_value, key_cap)

                normalized_chunk_sizes[key] = {
                    'value': sanitized_value,
                    'unit': unit
                }

            chunk_size_changed = (
                enable_chunk_size_override != settings.get('enable_chunk_size_override', False)
                or normalized_chunk_sizes != existing_chunk_sizes
            )

            if chunk_size_warning_keys:
                flash(
                    "Chunk sizes were reduced to what a single chunk can embed for: "
                    f"{', '.join(chunk_size_warning_keys)}.",
                    'warning'
                )

            document_intelligence_pdf_image_extraction_mode = normalize_document_intelligence_pdf_image_extraction_mode(
                form_data.get('document_intelligence_pdf_image_extraction_mode')
            )
            document_intelligence_auto_sample_pages = normalize_document_intelligence_auto_sample_pages(
                form_data.get('document_intelligence_auto_sample_pages')
            )

            enable_enhanced_extraction = form_data.get('enable_enhanced_extraction') == 'on'
            enhanced_extraction_was_enabled = is_enhanced_extraction_enabled(settings)
            if not enable_enhanced_extraction:
                # Standard is the only mode available while Enhanced is off.
                document_intelligence_pdf_image_extraction_mode = 'read'
            elif not enhanced_extraction_was_enabled and document_intelligence_pdf_image_extraction_mode == 'read':
                # Turning Enhanced on defaults to Auto so it upgrades only when structure is detected.
                document_intelligence_pdf_image_extraction_mode = 'auto'

            azure_content_understanding_endpoint = normalize_content_understanding_endpoint(
                form_data.get('azure_content_understanding_endpoint')
            )
            azure_content_understanding_authentication_type = normalize_content_understanding_authentication_type(
                form_data.get('azure_content_understanding_authentication_type')
            )
            azure_content_understanding_api_version = normalize_content_understanding_api_version(
                form_data.get('azure_content_understanding_api_version')
            )
            azure_content_understanding_analyzer_id = normalize_content_understanding_analyzer_id(
                form_data.get('azure_content_understanding_analyzer_id'),
                CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT,
            )
            azure_content_understanding_image_analyzer_id = normalize_content_understanding_analyzer_id(
                form_data.get('azure_content_understanding_image_analyzer_id'),
                CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT,
            )
            office_embedded_image_min_pixels = normalize_office_embedded_image_min_pixels(
                form_data.get('office_embedded_image_min_pixels')
            )
            office_embedded_image_max_per_document = normalize_office_embedded_image_max_per_document(
                form_data.get('office_embedded_image_max_per_document')
            )

            # --- Construct new_settings Dictionary ---
            try:
                m365_settings = normalize_m365_transport_settings(
                    form_data.get('m365_retrieval_provider', settings.get('m365_retrieval_provider', 'auto')),
                    form_data.get('m365_trusted_download_hosts', settings.get('m365_trusted_download_hosts', [])),
                )
            except M365ProviderError as error:
                flash(error.message, 'danger')
                return redirect(url_for('frontend_admin_settings.admin_settings', _anchor='actions'))
            new_settings = {
                **ui_settings,
                **m365_settings,
                'require_member_of_m365_user': form_data.get('require_member_of_m365_user') == 'on',
                **chat_content_form_updates(form_data, settings),
                # Logging
                'enable_appinsights_global_logging': enable_appinsights_global_logging,
                'enable_mixed_source_development_telemetry': form_data.get('enable_mixed_source_development_telemetry') == 'on',
                'enable_debug_logging': enable_debug_logging,
                'debug_logging_timer_enabled': debug_logging_timer_enabled,
                'debug_timer_value': debug_timer_value,
                'debug_timer_unit': debug_timer_unit,
                'debug_logging_turnoff_time': debug_logging_turnoff_time_str,
                **harness_telemetry,
                **cosmos_throughput_telemetry,
                # General
                'app_title': app_title,
                'show_logo': form_data.get('show_logo') == 'on',
                'show_app_title_in_navigation': form_data.get('show_app_title_in_navigation') == 'on',
                'show_app_title_on_home_page': form_data.get('show_app_title_on_home_page') == 'on',
                'show_app_title_on_public_pages': form_data.get('show_app_title_on_public_pages') == 'on',
                'custom_logo_base64': settings.get('custom_logo_base64', ''),
                'logo_version': settings.get('logo_version', 1),
                'custom_logo_dark_base64': settings.get('custom_logo_dark_base64', ''),
                'logo_dark_version': settings.get('logo_dark_version', 1),
                'custom_favicon_base64': settings.get('custom_favicon_base64', ''),
                'favicon_version': settings.get('favicon_version', 1),
                'landing_page_text': form_data.get('landing_page_text', ''),
                'landing_page_alignment': normalize_landing_alignment(form_data.get('landing_page_alignment')),
                'landing_page_content_width': normalize_landing_content_width(form_data.get('landing_page_content_width')),
                'landing_page_logo_scale_percent': landing_page_logo_scale_percent,
                'enable_dark_mode_default': form_data.get('enable_dark_mode_default') == 'on',
                'enable_left_nav_default': form_data.get('enable_left_nav_default') == 'on',
                'release_notifications_registered': form_data.get('release_notifications_registered', 'false').lower() == 'true',
                'release_notifications_name': form_data.get('release_notifications_name', settings.get('release_notifications_name', '')).strip(),
                'release_notifications_email': form_data.get('release_notifications_email', settings.get('release_notifications_email', '')).strip(),
                'release_notifications_org': form_data.get('release_notifications_org', settings.get('release_notifications_org', '')).strip(),
                'release_notifications_registered_at': form_data.get('release_notifications_registered_at', settings.get('release_notifications_registered_at', '')).strip(),
                'release_notifications_updated_at': form_data.get('release_notifications_updated_at', settings.get('release_notifications_updated_at', '')).strip(),
                'enable_external_healthcheck': form_data.get('enable_external_healthcheck') == 'on',
                'enable_no_auth_external_healthcheck': form_data.get('enable_no_auth_external_healthcheck') == 'on',
                'enable_swagger': form_data.get('enable_swagger') == 'on',
                'enable_semantic_kernel': form_data.get('enable_semantic_kernel') == 'on',
                'per_user_semantic_kernel': form_data.get('per_user_semantic_kernel') == 'on',
                'enable_agent_ai_assistant': form_data.get('enable_agent_ai_assistant') == 'on',
                'enable_action_ai_assistant': form_data.get('enable_action_ai_assistant') == 'on',
                'enable_agent_template_gallery': form_data.get('enable_agent_template_gallery') == 'on',
                'agent_templates_allow_user_submission': form_data.get('agent_templates_allow_user_submission') == 'on',
                'agent_templates_require_approval': form_data.get('agent_templates_require_approval') == 'on',
                'agents_page_title': agents_page_title,
                'agents_page_subtitle': agents_page_subtitle,
                'agents_page_hero_color_mode': agents_page_hero_color_mode,
                'agents_page_hero_primary_color': agents_page_hero_primary_color,
                'agents_page_hero_secondary_color': agents_page_hero_secondary_color,
                'agents_page_disclaimer_markdown': agents_page_disclaimer_markdown,
                'agents_page_show_instructions_in_details': agents_page_show_instructions_in_details,
                'agents_page_promoted_popular_agents': agents_page_promoted_popular_agents,
                'agents_page_promoted_popular_order': agents_page_promoted_popular_order,
                'agents_page_promoted_popular_tag_enabled': agents_page_promoted_popular_tag_enabled,
                'agents_page_promoted_popular_tag_label': agents_page_promoted_popular_tag_label,
                'governance_user_endpoints': form_data.get('governance_user_endpoints') == 'on' and form_data.get('allow_user_custom_endpoints') == 'on',
                'governance_group_endpoints': form_data.get('governance_group_endpoints') == 'on' and form_data.get('allow_group_custom_endpoints') == 'on',
                'governance_global_endpoints': True,
                'governance_user_agents': form_data.get('governance_user_agents') == 'on' and form_data.get('allow_user_agents') == 'on',
                'governance_group_agents': form_data.get('governance_group_agents') == 'on' and form_data.get('allow_group_agents') == 'on',
                'governance_global_agents_usage': form_data.get('governance_global_agents_usage') == 'on' and form_data.get('enable_semantic_kernel') == 'on',
                'governance_user_actions': form_data.get('governance_user_actions') == 'on' and form_data.get('allow_user_plugins') == 'on',
                'governance_group_actions': form_data.get('governance_group_actions') == 'on' and form_data.get('allow_group_plugins') == 'on',
                'governance_global_actions_usage': form_data.get('governance_global_actions_usage') == 'on' and form_data.get('enable_semantic_kernel') == 'on',
                'enable_geospatial_action': form_data.get('enable_geospatial_action') == 'on',
                'geospatial_max_vertices': geospatial_max_vertices,
                'geospatial_max_features_returned': geospatial_max_features,
                'enable_planetary_computer_action': form_data.get('enable_planetary_computer_action') == 'on',
                'planetary_computer_max_scenes_per_search': planetary_computer_max_scenes,
                'enable_map_raster_layers': form_data.get('enable_map_raster_layers') == 'on',
                **{
                    key: normalize_tile_limit(key, form_data.get(key))
                    for key in TILE_LIMIT_DEFAULTS
                },
                'enable_shared_map_server': form_data.get('enable_shared_map_server') == 'on',
                'shared_map_server_url': shared_map_server_url,
                'shared_map_server_audience': shared_map_server_audience,
                'enable_map_ask_ai': form_data.get('enable_map_ask_ai') == 'on',
                'enable_map_restore': form_data.get('enable_map_restore') == 'on',
                'enable_azure_maps_lookups': form_data.get('enable_azure_maps_lookups') == 'on',
                **{
                    # A page from before these fields existed doesn't send them, so the saved values stay.
                    key: normalize_lookup_limit(key, form_data.get(key, settings.get(key)))
                    for key in LOOKUP_LIMIT_DEFAULTS
                },
                'enable_mcp_destination_governance': form_data.get('enable_mcp_destination_governance') == 'on',
                'mcp_block_unsafe_destinations': form_data.get('mcp_block_unsafe_destinations') == 'on',

                # GPT (Direct & APIM)
                'enable_gpt_apim': form_data.get('enable_gpt_apim') == 'on',
                'azure_openai_gpt_endpoint': form_data.get('azure_openai_gpt_endpoint', '').strip(),
                'azure_openai_gpt_api_version': form_data.get('azure_openai_gpt_api_version', '').strip(),
                'azure_openai_gpt_authentication_type': form_data.get('azure_openai_gpt_authentication_type', 'key'),
                'azure_openai_gpt_subscription_id': form_data.get('azure_openai_gpt_subscription_id', '').strip(),
                'azure_openai_gpt_resource_group': form_data.get('azure_openai_gpt_resource_group', '').strip(),
                'azure_openai_gpt_key': admin_secret('azure_openai_gpt_key'),
                'gpt_model': gpt_model_obj,
                'enable_multi_model_endpoints': enable_multi_model_endpoints,
                'model_endpoints': parsed_model_endpoints,
                'allow_private_custom_model_endpoints': (
                    form_data.get('allow_private_custom_model_endpoints') == 'on'
                ),
                'allow_insecure_custom_model_endpoints': (
                    form_data.get('allow_insecure_custom_model_endpoints') == 'on'
                ),
                'custom_model_endpoint_ca_bundle_path': (
                    form_data.get('custom_model_endpoint_ca_bundle_path', '').strip()
                ),
                'model_endpoint_identity_header_enabled': model_endpoint_identity_header_enabled,
                'model_endpoint_identity_header_name': model_endpoint_identity_header_name,
                'model_endpoint_identity_header_value_type': model_endpoint_identity_header_value_type,
                'model_endpoint_identity_header_hmac_secret': settings.get('model_endpoint_identity_header_hmac_secret', ''),
                'enable_default_model_for_new_conversations': enable_default_model_for_new_conversations,
                'default_model_selection': normalized_default_model_selection,
                'default_reasoning_effort': default_reasoning_effort,
                'multi_endpoint_migrated_at': migrated_at,
                'multi_endpoint_migration_notice': migration_notice,
                'azure_apim_gpt_endpoint': form_data.get('azure_apim_gpt_endpoint', '').strip(),
                'azure_apim_gpt_subscription_key': admin_secret('azure_apim_gpt_subscription_key'),
                'azure_apim_gpt_deployment': form_data.get('azure_apim_gpt_deployment', '').strip(),
                'azure_apim_gpt_api_version': form_data.get('azure_apim_gpt_api_version', '').strip(),

                # Embeddings (Direct & APIM)
                'enable_embedding_apim': form_data.get('enable_embedding_apim') == 'on',
                'azure_openai_embedding_endpoint': form_data.get('azure_openai_embedding_endpoint', '').strip(),
                'azure_openai_embedding_api_version': form_data.get('azure_openai_embedding_api_version', '').strip(),
                'azure_openai_embedding_authentication_type': form_data.get('azure_openai_embedding_authentication_type', 'key'),
                'azure_openai_embedding_subscription_id': form_data.get('azure_openai_embedding_subscription_id', '').strip(),
                'azure_openai_embedding_resource_group': form_data.get('azure_openai_embedding_resource_group', '').strip(),
                'azure_openai_embedding_key': admin_secret('azure_openai_embedding_key'),
                'embedding_model': embedding_model_obj,
                'azure_apim_embedding_endpoint': form_data.get('azure_apim_embedding_endpoint', '').strip(),
                'azure_apim_embedding_subscription_key': admin_secret('azure_apim_embedding_subscription_key'),
                'azure_apim_embedding_deployment': form_data.get('azure_apim_embedding_deployment', '').strip(),
                'azure_apim_embedding_api_version': form_data.get('azure_apim_embedding_api_version', '').strip(),

                # Image Gen (Direct & APIM)
                'enable_image_generation': form_data.get('enable_image_generation') == 'on',
                'enable_image_gen_apim': form_data.get('enable_image_gen_apim') == 'on',
                'azure_openai_image_gen_endpoint': form_data.get('azure_openai_image_gen_endpoint', '').strip(),
                'azure_openai_image_gen_api_version': form_data.get('azure_openai_image_gen_api_version', '').strip(),
                'azure_openai_image_gen_authentication_type': form_data.get('azure_openai_image_gen_authentication_type', 'key'),
                'azure_openai_image_gen_subscription_id': form_data.get('azure_openai_image_gen_subscription_id', '').strip(),
                'azure_openai_image_gen_resource_group': form_data.get('azure_openai_image_gen_resource_group', '').strip(),
                'azure_openai_image_gen_key': admin_secret('azure_openai_image_gen_key'),
                'image_gen_model': image_gen_model_obj,
                'azure_apim_image_gen_endpoint': form_data.get('azure_apim_image_gen_endpoint', '').strip(),
                'azure_apim_image_gen_subscription_key': admin_secret('azure_apim_image_gen_subscription_key'),
                'azure_apim_image_gen_deployment': form_data.get('azure_apim_image_gen_deployment', '').strip(),
                'azure_apim_image_gen_api_version': form_data.get('azure_apim_image_gen_api_version', '').strip(),

                # Redis Cache
                'enable_redis_cache': form_data.get('enable_redis_cache') == 'on',
                'redis_url': form_data.get('redis_url', '').strip(),
                'redis_key': admin_secret('redis_key'),
                'redis_auth_type': form_data.get('redis_auth_type', '').strip(),
                'redis_service_type': form_data.get('redis_service_type', '').strip() or 'auto',
                'redis_port': form_data.get('redis_port', '').strip(),
                'enable_conversation_cache': form_data.get('enable_conversation_cache') == 'on',
                'conversation_cache_ttl_seconds': conversation_cache_ttl_seconds,
                'model_stream_read_timeout_seconds': model_stream_read_timeout_seconds,
                'document_action_timeout_seconds': document_action_timeout_seconds,
                'stream_disconnect_grace_seconds': stream_disconnect_grace_seconds,
                'model_call_max_retries': model_call_max_retries,

                # Document Access Index
                'enable_document_access_index_container': True,
                'enable_document_access_index_write_through': True,
                'enable_document_access_index_reads': True,
                'enable_dai_debug': dai_debug_enabled,
                'enable_document_access_index_shadow_validation': document_access_index_shadow_validation_enabled,
                'enable_startup_document_access_index_backfill': True,
                'document_access_index_backfill_batch_size': document_access_index_backfill_batch_size,
                'document_access_index_repair_batch_size': document_access_index_repair_batch_size,
                'document_access_index_active_maintenance_interval_seconds': settings.get(
                    'document_access_index_active_maintenance_interval_seconds',
                    30,
                ),
                'enable_document_access_index_cache': document_access_index_cache_enabled,
                'document_access_index_cache_ttl_seconds': document_access_index_cache_ttl_seconds,

                # Workspaces
                'enable_user_workspace': form_data.get('enable_user_workspace') == 'on',
                'artifact_revision_limit': clamp_artifact_revision_limit(
                    form_data.get('artifact_revision_limit'), settings,
                ),
                'enable_group_workspaces': form_data.get('enable_group_workspaces') == 'on',
                # disable_group_creation is inverted: when checked (on), enable_group_creation = False
                'enable_group_creation': form_data.get('disable_group_creation') != 'on',
                'enable_public_workspaces': form_data.get('enable_public_workspaces') == 'on',
                'public_workspace_display_name': public_workspace_display_name,
                'enable_file_sharing': form_data.get('enable_file_sharing') == 'on',
                'enable_chat_file_uploads': form_data.get('enable_chat_file_uploads') == 'on',
                'enable_conversation_contents_drawer': form_data.get('enable_conversation_contents_drawer') == 'on',
                'enable_context_usage_display': form_data.get('enable_context_usage_display') == 'on',
                'enable_suggested_follow_ups': form_data.get('enable_suggested_follow_ups') == 'on',
                'enable_memory_suggestions': form_data.get('enable_memory_suggestions') == 'on',
                'enable_chat_links': form_data.get('enable_chat_links') == 'on',
                'require_member_of_chat_file_upload_user': require_member_of_chat_file_upload_user,
                'allow_user_workflows': form_data.get('allow_user_workflows') == 'on',
                'require_member_of_workflow_user': require_member_of_workflow_user,
                'enable_workflow_ai_assistant': form_data.get('enable_workflow_ai_assistant') == 'on',
                'enable_workflow_completeness_check': form_data.get('enable_workflow_completeness_check') == 'on',
                'workflow_completeness_max_corrections': min(5, max(0, safe_int_with_source(
                    form_data.get('workflow_completeness_max_corrections'),
                    settings.get('workflow_completeness_max_corrections', 2), 2,
                )[0])),
                'enable_chat_workflow_results': form_data.get('enable_chat_workflow_results') == 'on',
                'enable_workflow_alert_sounds': form_data.get('enable_workflow_alert_sounds') == 'on',
                'allow_group_workflows': form_data.get('allow_group_workflows') == 'on',
                'require_group_assignment_for_group_workflows': form_data.get('require_group_assignment_for_group_workflows') == 'on',
                'group_workflow_allowed_group_ids': group_workflow_allowed_group_ids,
                'workflow_max_auto_invoke_attempts': workflow_max_auto_invoke_attempts,
                'workflow_max_tasks': workflow_max_tasks,
                'workflow_max_loop_items': workflow_max_loop_items,
                'workflow_max_repeat_iterations': workflow_max_repeat_iterations,
                'workflow_min_schedule_interval_seconds': workflow_min_schedule_interval_seconds,
                **chat_orchestration_settings,
                'allow_personal_workspace_file_downloads': form_data.get('allow_personal_workspace_file_downloads') == 'on',
                'allow_group_workspace_file_downloads': form_data.get('allow_group_workspace_file_downloads') == 'on',
                'require_group_assignment_for_file_downloads': form_data.get('require_group_assignment_for_file_downloads') == 'on',
                'file_download_allowed_group_ids': file_download_allowed_group_ids,
                'allow_public_workspace_file_downloads': form_data.get('allow_public_workspace_file_downloads') == 'on',
                'require_public_workspace_assignment_for_file_downloads': form_data.get('require_public_workspace_assignment_for_file_downloads') == 'on',
                'file_download_allowed_public_workspace_ids': file_download_allowed_public_workspace_ids,
                'enforce_workspace_scope_lock': form_data.get('enforce_workspace_scope_lock') == 'on',
                'enable_file_sync': requested_enable_file_sync,
                'enable_file_sync_personal': file_sync_settings['enable_file_sync_personal'],
                'enable_file_sync_group': file_sync_settings['enable_file_sync_group'],
                'enable_file_sync_public': file_sync_settings['enable_file_sync_public'],
                'file_sync_personal_require_app_role': file_sync_settings['file_sync_personal_require_app_role'],
                'require_group_assignment_for_file_sync': file_sync_settings['require_group_assignment_for_file_sync'],
                'file_sync_allowed_group_ids': file_sync_settings['file_sync_allowed_group_ids'],
                'require_public_workspace_assignment_for_file_sync': file_sync_settings['require_public_workspace_assignment_for_file_sync'],
                'file_sync_allowed_public_workspace_ids': file_sync_settings['file_sync_allowed_public_workspace_ids'],
                'file_sync_personal_admin_only': file_sync_settings['file_sync_personal_admin_only'],
                'file_sync_group_admin_only': file_sync_settings['file_sync_group_admin_only'],
                'file_sync_public_admin_only': file_sync_settings['file_sync_public_admin_only'],
                'file_sync_visible_source_types': file_sync_settings['file_sync_visible_source_types'],
                'file_sync_max_sources_per_scope': file_sync_settings['file_sync_max_sources_per_scope'],
                'file_sync_min_schedule_interval_minutes': file_sync_settings['file_sync_min_schedule_interval_minutes'],
                'file_sync_max_files_per_run': file_sync_settings['file_sync_max_files_per_run'],
                'file_sync_max_bytes_per_run': file_sync_settings['file_sync_max_bytes_per_run'],
                'file_sync_max_concurrent_runs': file_sync_settings['file_sync_max_concurrent_runs'],
                'file_sync_allow_recursive_sources': file_sync_settings['file_sync_allow_recursive_sources'],
                'file_sync_default_remote_delete_policy': file_sync_settings['file_sync_default_remote_delete_policy'],
                'enable_file_processing_logs': enable_file_processing_logs,
                'file_processing_logs_timer_enabled': file_processing_logs_timer_enabled,
                'file_timer_value': file_timer_value,
                'file_timer_unit': file_timer_unit,
                'file_processing_logs_turnoff_time': file_processing_logs_turnoff_time_str,
                'require_member_of_create_group': require_member_of_create_group,
                'require_owner_for_group_agent_management': require_owner_for_group_agent_management,
                'require_member_of_create_public_workspace': require_member_of_create_public_workspace,
                
                # Retention Policy
                'enable_retention_policy_personal': enable_retention_policy_personal,
                'enable_retention_policy_group': enable_retention_policy_group,
                'enable_retention_policy_public': enable_retention_policy_public,
                'retention_policy_execution_hour': retention_policy_execution_hour,
                'retention_policy_next_run': retention_policy_next_run,
                'default_retention_conversation_personal': default_retention_conversation_personal,
                'default_retention_document_personal': default_retention_document_personal,
                'default_retention_conversation_group': default_retention_conversation_group,
                'default_retention_document_group': default_retention_document_group,
                'default_retention_conversation_public': default_retention_conversation_public,
                'default_retention_document_public': default_retention_document_public,

                # User Agreement
                'enable_user_agreement': enable_user_agreement,
                'user_agreement_text': user_agreement_text,
                'user_agreement_apply_to': user_agreement_apply_to,
                'enable_user_agreement_daily': enable_user_agreement_daily,

                # Terms of Use
                'enable_terms_of_use': enable_terms_of_use,
                'terms_of_use_title': terms_of_use_title,
                'terms_of_use_message': terms_of_use_message,
                'terms_of_use_frequency': terms_of_use_frequency,
                'terms_of_use_decline_redirect_url': terms_of_use_decline_redirect_url,
                'terms_of_use_accept_button_text': terms_of_use_accept_button_text,
                'terms_of_use_decline_button_text': terms_of_use_decline_button_text,

                # AI Notice
                'enable_ai_notice': enable_ai_notice,
                'ai_notice_message': ai_notice_message,
                'ai_notice_frequency': ai_notice_frequency,

                # Multimedia & Metadata
                'enable_video_file_support': enable_video_file_support,
                'enable_audio_file_support': enable_audio_file_support,
                'enable_extract_meta_data': enable_extract_meta_data,
                'enable_summarize_content_history_for_search': form_data.get('enable_summarize_content_history_for_search') == 'on',
                'enable_summarize_content_history_beyond_conversation_history_limit': form_data.get('enable_summarize_content_history_beyond_conversation_history_limit') == 'on',
                'number_of_historical_messages_to_summarize': min(100, max(1, parse_admin_int(
                    form_data.get('number_of_historical_messages_to_summarize'),
                    settings.get('number_of_historical_messages_to_summarize', 10),
                    'number_of_historical_messages_to_summarize',
                    10,
                ))),
                
                # *** Document Classification ***
                'enable_document_classification': enable_document_classification,
                'document_classification_categories': parsed_categories, # Store the PARSED LIST

                # *** External Links ***
                'enable_external_links': enable_external_links,
                'external_links_menu_name': external_links_menu_name,
                'external_links_force_menu': external_links_force_menu,
                'external_links': parsed_external_links, # Store the PARSED LIST

                # *** Custom Pages ***
                'enable_custom_pages': enable_custom_pages,
                'custom_pages_menu_name': custom_pages_menu_name,
                'custom_pages_force_menu': custom_pages_force_menu,
                'access_request_button_enabled': bool(settings.get('access_request_button_enabled', False)),
                'access_request_button_text': settings.get('access_request_button_text', 'Request Access'),
                'access_request_page_url': settings.get('access_request_page_url', '/custom/request-access'),

                # *** Support Menu ***
                'enable_support_menu': enable_support_menu,
                'support_menu_name': support_menu_name,
                'enable_support_send_feedback': enable_support_send_feedback,
                'support_feedback_recipient_email': support_feedback_recipient_email,
                'enable_support_latest_features': enable_support_latest_features,
                'enable_support_latest_feature_documentation_links': enable_support_latest_feature_documentation_links,
                'support_latest_features_visibility': support_latest_features_visibility,
                'document_action_capabilities': document_action_capabilities,

                # Enhanced Citations
                'enable_enhanced_citations': enable_enhanced_citations,
                'enable_enhanced_citations_mount': form_data.get('enable_enhanced_citations_mount') == 'on' and enable_enhanced_citations,
                'enhanced_citations_mount': form_data.get('enhanced_citations_mount', '/view_documents').strip(),
                'tabular_preview_max_blob_size_mb': int(form_data.get('tabular_preview_max_blob_size_mb', 200)),
                'enable_mixed_source_relevance_candidates': form_data.get('enable_mixed_source_relevance_candidates') == 'on',
                'enable_tabular_durable_run_confirmation': form_data.get('enable_tabular_durable_run_confirmation') == 'on',
                'tabular_durable_run_confirmation_threshold_rows': max(1, parse_admin_int(
                    form_data.get('tabular_durable_run_confirmation_threshold_rows'),
                    settings.get('tabular_durable_run_confirmation_threshold_rows', 500),
                    'tabular_durable_run_confirmation_threshold_rows',
                    500,
                )),
                'tabular_durable_run_confirmation_threshold_batches': max(1, parse_admin_int(
                    form_data.get('tabular_durable_run_confirmation_threshold_batches'),
                    settings.get('tabular_durable_run_confirmation_threshold_batches', 75),
                    'tabular_durable_run_confirmation_threshold_batches',
                    75,
                )),
                'tabular_generated_output_chunk_model_mode': form_data.get(
                    'tabular_generated_output_chunk_model_mode',
                    settings.get('tabular_generated_output_chunk_model_mode', 'current'),
                ).strip() if form_data.get('tabular_generated_output_chunk_model_mode') in {'current', 'configured'} else 'current',
                'tabular_generated_output_chunk_model_deployment': form_data.get(
                    'tabular_generated_output_chunk_model_deployment',
                    settings.get('tabular_generated_output_chunk_model_deployment', ''),
                ).strip(),
                'office_docs_storage_account_blob_endpoint': admin_secret('office_docs_storage_account_blob_endpoint'),
                'office_docs_storage_account_url': admin_secret('office_docs_storage_account_url'),
                'office_docs_authentication_type': form_data.get('office_docs_authentication_type', 'key'),
                # Storage account keys have no input anywhere in the form, so a bare
                # '' default would overwrite the stored key on every save and break
                # SAS signing for citation file access. Fall back to the stored value
                # when the field is absent; an explicit empty submission still clears.
                'office_docs_key': form_data.get('office_docs_key', settings.get('office_docs_key', '')).strip(),
                'video_files_storage_account_url': admin_secret('video_files_storage_account_url'),
                'video_files_authentication_type': form_data.get('video_files_authentication_type', 'key'),
                'video_files_key': form_data.get('video_files_key', settings.get('video_files_key', '')).strip(),
                'audio_files_storage_account_url': admin_secret('audio_files_storage_account_url'),
                'audio_files_authentication_type': form_data.get('audio_files_authentication_type', 'key'),
                'audio_files_key': form_data.get('audio_files_key', settings.get('audio_files_key', '')).strip(),

                # Safety (Content Safety Direct & APIM)
                'enable_content_safety': form_data.get('enable_content_safety') == 'on',
                'content_safety_category_thresholds': content_safety_category_thresholds,
                'content_safety_violation_message': content_safety_violation_message,
                'content_safety_include_trigger_information': content_safety_include_trigger_information,
                'content_safety_endpoint': form_data.get('content_safety_endpoint', '').strip(),
                'content_safety_key': admin_secret('content_safety_key'),
                'content_safety_authentication_type': form_data.get('content_safety_authentication_type', 'key'),
                'enable_content_safety_apim': form_data.get('enable_content_safety_apim') == 'on',
                'azure_apim_content_safety_endpoint': form_data.get('azure_apim_content_safety_endpoint', '').strip(),
                'azure_apim_content_safety_subscription_key': admin_secret('azure_apim_content_safety_subscription_key'),
                'require_member_of_safety_violation_admin': require_member_of_safety_violation_admin, # ADDED
                'require_member_of_feedback_admin': require_member_of_feedback_admin, # ADDED
                'enable_admin_review_ai_assistant': form_data.get('enable_admin_review_ai_assistant') == 'on',
                'admin_review_ai_guidance': normalize_admin_review_guidance(
                    form_data.get('admin_review_ai_guidance', settings.get('admin_review_ai_guidance', ''))
                ),

                # Feedback, Archiving & Thoughts
                'enable_user_feedback': form_data.get('enable_user_feedback') == 'on',
                'enable_desktop_notifications': form_data.get('enable_desktop_notifications') == 'on',
                'enable_conversation_archiving': form_data.get('enable_conversation_archiving') == 'on',
                'enable_thoughts': form_data.get('enable_thoughts') == 'on',
                'enable_fact_memory_plugin': form_data.get('enable_fact_memory_plugin') == 'on',
                'require_shared_conversation_file_approval': form_data.get('require_shared_conversation_file_approval') == 'on',

                # Search (Web Search via Azure AI Foundry agent)
                'enable_web_search': enable_web_search,
                'web_search_consent_accepted': web_search_consent_accepted,
                'enable_web_search_user_notice': form_data.get('enable_web_search_user_notice') == 'on',
                'web_search_user_notice_text': form_data.get('web_search_user_notice_text', WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT).strip(),
                'web_search_agent': {
                    'agent_type': 'aifoundry',
                    'azure_openai_gpt_endpoint': form_data.get('web_search_foundry_endpoint', '').strip(),
                    'azure_openai_gpt_api_version': form_data.get('web_search_foundry_api_version', '').strip(),
                    'azure_openai_gpt_deployment': '',
                    'other_settings': {
                        'azure_ai_foundry': {
                            'agent_id': form_data.get('web_search_foundry_agent_id', '').strip(),
                            'endpoint': form_data.get('web_search_foundry_endpoint', '').strip(),
                            'api_version': form_data.get('web_search_foundry_api_version', '').strip(),
                            'authentication_type': form_data.get('web_search_foundry_auth_type', 'managed_identity').strip(),
                            'managed_identity_type': form_data.get('web_search_foundry_managed_identity_type', 'system_assigned').strip(),
                            'managed_identity_client_id': form_data.get('web_search_foundry_managed_identity_client_id', '').strip(),
                            'tenant_id': form_data.get('web_search_foundry_tenant_id', '').strip(),
                            'client_id': form_data.get('web_search_foundry_client_id', '').strip(),
                            'client_secret': admin_secret(
                                'web_search_agent.other_settings.azure_ai_foundry.client_secret',
                                'web_search_foundry_client_secret'
                            ),
                            'cloud': form_data.get('web_search_foundry_cloud', '').strip(),
                            'authority': form_data.get('web_search_foundry_authority', '').strip(),
                            'notes': form_data.get('web_search_foundry_notes', '').strip()
                        }
                    }
                },

                # Search (URL Access and Source Review)
                'enable_url_access': source_review_settings['enable_url_access'],
                'url_access_max_chat_urls_per_turn': source_review_settings['url_access_max_chat_urls_per_turn'],
                'url_access_max_workflow_urls_per_run': source_review_settings['url_access_max_workflow_urls_per_run'],
                'url_access_allowed_domains': source_review_settings['url_access_allowed_domains'],
                'url_access_blocked_domains': source_review_settings['url_access_blocked_domains'],
                'require_member_of_url_access_user': source_review_settings['require_member_of_url_access_user'],
                'enable_source_review': source_review_settings['enable_source_review'],
                'require_member_of_deep_research_user': source_review_settings['require_member_of_deep_research_user'],
                'source_review_allow_internal_hosts': source_review_settings['source_review_allow_internal_hosts'],
                'enable_deep_source_review': source_review_settings['enable_deep_source_review'],
                'source_review_default_mode': source_review_settings['source_review_default_mode'],
                'source_review_max_pages_per_turn': source_review_settings['source_review_max_pages_per_turn'],
                'source_review_max_seed_pages_per_turn': source_review_settings['source_review_max_seed_pages_per_turn'],
                'source_review_max_depth': source_review_settings['source_review_max_depth'],
                'source_review_timeout_seconds': source_review_settings['source_review_timeout_seconds'],
                'source_review_max_redirects': source_review_settings['source_review_max_redirects'],
                'source_review_max_bytes_per_page': source_review_settings['source_review_max_bytes_per_page'],
                'deep_research_max_user_urls_per_turn': source_review_settings['deep_research_max_user_urls_per_turn'],
                'deep_research_max_search_queries_per_turn': source_review_settings['deep_research_max_search_queries_per_turn'],
                'deep_research_enable_query_planning': source_review_settings['deep_research_enable_query_planning'],
                'deep_research_enable_ledger_artifact': source_review_settings['deep_research_enable_ledger_artifact'],
                'source_review_enable_llm_planning': source_review_settings['source_review_enable_llm_planning'],
                'source_review_allow_js_rendering': source_review_settings['source_review_allow_js_rendering'],
                'source_review_js_load_more_clicks': source_review_settings['source_review_js_load_more_clicks'],
                'source_review_respect_robots_txt': source_review_settings['source_review_respect_robots_txt'],
                'source_review_allowed_domains': source_review_settings['source_review_allowed_domains'],
                'source_review_blocked_domains': source_review_settings['source_review_blocked_domains'],
                'source_review_allowed_users': source_review_settings['source_review_allowed_users'],
                'source_review_blocked_users': source_review_settings['source_review_blocked_users'],
                'source_review_audit_logging': source_review_settings['source_review_audit_logging'],

                # Search (AI Search Direct & APIM)
                'azure_ai_search_endpoint': form_data.get('azure_ai_search_endpoint', '').strip(),
                'azure_ai_search_key': admin_secret('azure_ai_search_key'),
                'azure_ai_search_authentication_type': form_data.get('azure_ai_search_authentication_type', 'key'),
                'enable_ai_search_apim': form_data.get('enable_ai_search_apim') == 'on',
                'azure_apim_ai_search_endpoint': form_data.get('azure_apim_ai_search_endpoint', '').strip(),
                'azure_apim_ai_search_subscription_key': admin_secret('azure_apim_ai_search_subscription_key'),
                'enable_chunk_size_override': enable_chunk_size_override,
                'chunk_size': normalized_chunk_sizes,

                # Extract (Doc Intelligence Direct & APIM)
                'azure_document_intelligence_endpoint': form_data.get('azure_document_intelligence_endpoint', '').strip(),
                'azure_document_intelligence_key': admin_secret('azure_document_intelligence_key'),
                'azure_document_intelligence_authentication_type': form_data.get('azure_document_intelligence_authentication_type', 'key'),
                'document_intelligence_pdf_image_extraction_mode': document_intelligence_pdf_image_extraction_mode,
                'document_intelligence_auto_sample_pages': document_intelligence_auto_sample_pages,
                'enable_document_intelligence_formula_extraction': form_data.get('enable_document_intelligence_formula_extraction') == 'on',
                'enable_document_intelligence_apim': form_data.get('enable_document_intelligence_apim') == 'on',
                'azure_apim_document_intelligence_endpoint': form_data.get('azure_apim_document_intelligence_endpoint', '').strip(),
                'azure_apim_document_intelligence_subscription_key': admin_secret('azure_apim_document_intelligence_subscription_key'),

                # Enhanced extraction (Azure AI Content Understanding, with Doc Intelligence Layout fallback)
                'enable_enhanced_extraction': enable_enhanced_extraction,
                'azure_content_understanding_endpoint': azure_content_understanding_endpoint,
                'azure_content_understanding_key': admin_secret('azure_content_understanding_key'),
                'azure_content_understanding_authentication_type': azure_content_understanding_authentication_type,
                'azure_content_understanding_api_version': azure_content_understanding_api_version,
                'azure_content_understanding_analyzer_id': azure_content_understanding_analyzer_id,
                'azure_content_understanding_image_analyzer_id': azure_content_understanding_image_analyzer_id,
                'enable_office_embedded_image_analysis': form_data.get('enable_office_embedded_image_analysis') == 'on',
                'office_embedded_image_min_pixels': office_embedded_image_min_pixels,
                'office_embedded_image_max_per_document': office_embedded_image_max_per_document,

                'enable_key_vault_secret_storage': form_data.get('enable_key_vault_secret_storage') == 'on',
                'key_vault_name': form_data.get('key_vault_name', '').strip(),
                'key_vault_identity': form_data.get('key_vault_identity', ''),
                'enable_key_vault_secret_expiration_reminders': form_data.get('enable_key_vault_secret_expiration_reminders') == 'on',
                'key_vault_secret_expiration_default_lead_days': form_data.get('key_vault_secret_expiration_default_lead_days', '30'),
                'key_vault_secret_expiration_default_contact_email': form_data.get('key_vault_secret_expiration_default_contact_email', '').strip(),
                'key_vault_secret_expiration_require_expiration': form_data.get('key_vault_secret_expiration_require_expiration') == 'on',
                'key_vault_secret_expiration_emit_contact_email_in_telemetry': form_data.get('key_vault_secret_expiration_emit_contact_email_in_telemetry') == 'on',
                'key_vault_secret_expiration_admin_roles': form_data.get('key_vault_secret_expiration_admin_roles', 'Admin'),
                'key_vault_secret_expiration_scan_interval_seconds': form_data.get('key_vault_secret_expiration_scan_interval_seconds', '21600'),

                # Authentication & Redirect Settings
                'enable_front_door': enable_front_door,
                'front_door_url': front_door_url,

                # Other
                **normalize_upload_limit_settings(form_data, settings),
                'enable_geotiff_processing': form_data.get('enable_geotiff_processing') == 'on',
                'conversation_history_limit': conversation_history_limit,
                'enable_idle_timeout': enable_idle_timeout,
                'idle_timeout_minutes': idle_timeout_minutes,
                'idle_warning_minutes': idle_warning_minutes,
                'idle_warning_message': idle_warning_message,
                'default_system_prompt': form_data.get('default_system_prompt', '').strip(),
                'access_denied_message': form_data.get('access_denied_message', settings.get('access_denied_message', '')).strip(),

                # Rate limiting (HTTP 429) response message
                'enable_custom_rate_limit_message': enable_custom_rate_limit_message,
                'rate_limit_message': rate_limit_message,

                # Video file settings with Azure Video Indexer Settings
                'video_indexer_endpoint': form_data.get('video_indexer_endpoint', video_indexer_endpoint).strip(),
                'video_indexer_location': form_data.get('video_indexer_location', '').strip(),
                'video_indexer_account_id': form_data.get('video_indexer_account_id', '').strip(),
                'video_indexer_resource_group': form_data.get('video_indexer_resource_group', '').strip(),
                'video_indexer_subscription_id': form_data.get('video_indexer_subscription_id', '').strip(),
                'video_indexer_account_name': form_data.get('video_indexer_account_name', '').strip(),
                'video_indexer_arm_api_version': form_data.get('video_indexer_arm_api_version', DEFAULT_VIDEO_INDEXER_ARM_API_VERSION).strip(),
                'video_index_timeout': int(form_data.get('video_index_timeout', 600)),

                # Audio file settings with Azure speech service
                'enable_chat_completion_audio_cues': enable_chat_completion_audio_cues,
                'chat_completion_audio_cues_updated_at': chat_completion_audio_cues_updated_at,
                'speech_service_endpoint': form_data.get('speech_service_endpoint', '').strip(),
                'speech_service_location': form_data.get('speech_service_location', '').strip(),
                'speech_service_subscription_id': form_data.get('speech_service_subscription_id', '').strip(),
                'speech_service_resource_group': form_data.get('speech_service_resource_group', '').strip(),
                'speech_service_resource_name': form_data.get('speech_service_resource_name', '').strip(),
                'speech_service_resource_id': form_data.get('speech_service_resource_id', '').strip(),
                'speech_service_locale': form_data.get('speech_service_locale', '').strip(),
                'speech_service_authentication_type': form_data.get('speech_service_authentication_type', 'key'),
                'speech_service_key': admin_secret('speech_service_key'),
                
                # Speech-to-text chat input
                'enable_speech_to_text_input': form_data.get('enable_speech_to_text_input') == 'on',
                
                # Text-to-speech chat output
                'enable_text_to_speech': form_data.get('enable_text_to_speech') == 'on',

                'metadata_extraction_model': metadata_extraction_model_deployment,
                'metadata_extraction_model_selection': normalized_metadata_model_selection,

                # Multi-modal vision settings
                'enable_multimodal_vision': form_data.get('enable_multimodal_vision') == 'on',
                'multimodal_vision_model': form_data.get('multimodal_vision_model', '').strip(),

                # --- Banner fields ---
                'classification_banner_enabled': classification_banner_enabled,
                'classification_banner_text': classification_banner_text,
                'classification_banner_color': classification_banner_color,
                'classification_banner_text_color': classification_banner_text_color,

                'require_member_of_control_center_admin': require_member_of_control_center_admin,
                'require_member_of_control_center_dashboard_reader': require_member_of_control_center_dashboard_reader,
                'control_center_auto_refresh_enabled': control_center_auto_refresh_enabled,
                'control_center_auto_refresh_time': control_center_auto_refresh_schedule['time'],
                'control_center_auto_refresh_hour': control_center_auto_refresh_schedule['hour'],
                'control_center_auto_refresh_minute': control_center_auto_refresh_schedule['minute'],
                'control_center_auto_refresh_timezone': control_center_auto_refresh_schedule['timezone'],
                'control_center_auto_refresh_next_run': control_center_auto_refresh_next_run,
            }
            
            # --- Optional Inbound MCP Settings ---
            if is_mcp_ui_enabled():
                inbound_mcp_required_user_role = normalize_inbound_mcp_single_value(
                    form_data.get('inbound_mcp_required_user_role') or form_data.get('inbound_mcp_required_user_roles'),
                    default_value=INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_required_user_role'],
                    max_length=128,
                )
                inbound_mcp_required_app_role = normalize_inbound_mcp_single_value(
                    form_data.get('inbound_mcp_required_app_role') or form_data.get('inbound_mcp_required_app_roles'),
                    default_value=INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_required_app_role'],
                    max_length=128,
                )
                inbound_mcp_client_app_entries = normalize_inbound_mcp_value_entries(
                    form_data.get('inbound_mcp_allowed_client_app_entries_json')
                    or form_data.get('inbound_mcp_allowed_client_app_ids', ''),
                    lowercase=True,
                )
                inbound_mcp_allow_external_tenants = form_data.get('inbound_mcp_allow_external_tenants') == 'on'
                inbound_mcp_tenant_entries = normalize_inbound_mcp_value_entries(
                    form_data.get('inbound_mcp_allowed_tenant_entries_json')
                    or form_data.get('inbound_mcp_allowed_tenant_ids', ''),
                    lowercase=True,
                )
                if inbound_mcp_allow_external_tenants:
                    inbound_mcp_tenant_entries = ensure_inbound_mcp_default_tenant_entry(inbound_mcp_tenant_entries)
                    inbound_mcp_allowed_tenant_ids = inbound_mcp_entry_values(inbound_mcp_tenant_entries, lowercase=True)
                else:
                    inbound_mcp_allowed_tenant_ids = [str(TENANT_ID or '').strip().lower()] if str(TENANT_ID or '').strip() else []

                inbound_mcp_allow_all_source_ids = form_data.get('inbound_mcp_allow_all_source_ids') == 'on'
                inbound_mcp_source_entries = normalize_inbound_mcp_value_entries(
                    form_data.get('inbound_mcp_allowed_source_entries_json')
                    or form_data.get('inbound_mcp_allowed_source_ids', ''),
                    default=INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_allowed_source_entries'] if inbound_mcp_allow_all_source_ids else None,
                )
                if not inbound_mcp_allow_all_source_ids:
                    inbound_mcp_source_entries = [
                        entry for entry in inbound_mcp_source_entries
                        if entry.get('value') != '*'
                    ]
                inbound_mcp_allowed_source_ids = ['*'] if inbound_mcp_allow_all_source_ids else inbound_mcp_entry_values(inbound_mcp_source_entries)

                new_settings.update({
                    'enable_inbound_mcp_server': form_data.get('enable_inbound_mcp_server') == 'on',
                    'inbound_mcp_required_user_role': inbound_mcp_required_user_role,
                    'inbound_mcp_required_app_role': inbound_mcp_required_app_role,
                    'inbound_mcp_required_user_roles': [inbound_mcp_required_user_role] if inbound_mcp_required_user_role else [],
                    'inbound_mcp_required_app_roles': [inbound_mcp_required_app_role] if inbound_mcp_required_app_role else [],
                    'inbound_mcp_required_scope': form_data.get('inbound_mcp_required_scope', '').strip(),
                    'inbound_mcp_allowed_client_app_entries': inbound_mcp_client_app_entries,
                    'inbound_mcp_allowed_client_app_ids': inbound_mcp_entry_values(inbound_mcp_client_app_entries, lowercase=True),
                    'inbound_mcp_allow_external_tenants': inbound_mcp_allow_external_tenants,
                    'inbound_mcp_allowed_tenant_entries': inbound_mcp_tenant_entries,
                    'inbound_mcp_allowed_tenant_ids': inbound_mcp_allowed_tenant_ids,
                    'inbound_mcp_allow_all_source_ids': inbound_mcp_allow_all_source_ids,
                    'inbound_mcp_allowed_source_entries': inbound_mcp_source_entries,
                    'inbound_mcp_allowed_source_ids': inbound_mcp_allowed_source_ids,
                    'inbound_mcp_source_header': form_data.get('inbound_mcp_source_header', '').strip(),
                    'enable_inbound_mcp_rate_limits': form_data.get('enable_inbound_mcp_rate_limits') == 'on',
                    'inbound_mcp_rate_limit_window_seconds': form_data.get(
                        'inbound_mcp_rate_limit_window_seconds',
                        INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_rate_limit_window_seconds'],
                    ),
                    'inbound_mcp_rate_limit_read_per_window': form_data.get(
                        'inbound_mcp_rate_limit_read_per_window',
                        INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_rate_limit_read_per_window'],
                    ),
                    'inbound_mcp_rate_limit_search_per_window': form_data.get(
                        'inbound_mcp_rate_limit_search_per_window',
                        INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_rate_limit_search_per_window'],
                    ),
                    'inbound_mcp_rate_limit_write_per_window': form_data.get(
                        'inbound_mcp_rate_limit_write_per_window',
                        INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_rate_limit_write_per_window'],
                    ),
                    'inbound_mcp_max_request_bytes': form_data.get(
                        'inbound_mcp_max_request_bytes',
                        INBOUND_MCP_SETTINGS_DEFAULTS['inbound_mcp_max_request_bytes'],
                    ),
                })
                if (
                    new_settings.get('enable_inbound_mcp_server')
                    and not bool(settings.get('enable_inbound_mcp_server', False))
                ):
                    easy_auth_check = check_inbound_mcp_easy_auth_exclusions(get_inbound_mcp_easy_auth_check_base_url())
                    if not easy_auth_check.get('success'):
                        log_event(
                            "[INBOUND_MCP] Prevented enabling inbound MCP because Easy Auth exclusions failed.",
                            extra={
                                "endpoints": easy_auth_check.get('endpoints', []),
                            },
                            level=logging.WARNING,
                        )
                        flash(
                            "Inbound MCP was not enabled. App Service Authentication is still intercepting one or more MCP endpoints. Add the required excluded paths, then try enabling it again.",
                            "danger",
                        )
                        return redirect(url_for('frontend_admin_settings.admin_settings'))

            # --- Prevent Legacy Fields from Being Created/Updated ---
            # Remove semantic_kernel_agents and semantic_kernel_plugins if they somehow got added
            if 'semantic_kernel_agents' in new_settings:
                del new_settings['semantic_kernel_agents']
            if 'semantic_kernel_plugins' in new_settings:
                del new_settings['semantic_kernel_plugins']

            new_settings.update({
                key: cosmos_throughput_settings[key]
                for key in get_cosmos_throughput_setting_keys()
            })

            # Remove legacy web search keys if present
            for legacy_key in [
                'bing_search_key',
                'enable_web_search_apim',
                'azure_apim_web_search_endpoint',
                'azure_apim_web_search_subscription_key'
            ]:
                if legacy_key in new_settings:
                    del new_settings[legacy_key]
            
            logo_file = request.files.get('logo_file')
            if logo_file and allowed_file(logo_file.filename, ALLOWED_EXTENSIONS_IMG):
                try:
                    # 1) Read file fully into memory:
                    file_bytes = logo_file.read()
                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=f"Logo file uploaded: {logo_file.filename}"
                    )

                    processed_logo = prepare_logo_image_for_storage(file_bytes, logo_file.filename)

                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=(
                            f"Prepared logo asset: {logo_file.filename} "
                            f"(format: {processed_logo['detected_format']}, "
                            f"original size: {processed_logo['original_size']}, "
                            f"stored size: {processed_logo['stored_size']}, "
                            f"png bytes: {len(processed_logo['png_data'])})"
                        )
                    )

                    # ****** CHANGE HERE: Update only on success *****
                    new_settings['custom_logo_base64'] = processed_logo['base64_str']

                    current_version = settings.get('logo_version', 1) # Get version from settings loaded at start
                    new_settings['logo_version'] = current_version + 1 # Increment


                except Exception as e:
                    print(f"Error processing logo file: {e}") # Log the error for debugging
                    flash(f"Error processing logo file: {e}. Existing logo preserved.", "danger")
                    log_event(f"Error processing logo file: {e}", level=logging.ERROR)

            # Process dark mode logo file upload
            logo_dark_file = request.files.get('logo_dark_file')
            if logo_dark_file and allowed_file(logo_dark_file.filename, ALLOWED_EXTENSIONS_IMG):
                try:
                    # 1) Read file fully into memory:
                    file_bytes = logo_dark_file.read()
                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=f"Dark mode logo file uploaded: {logo_dark_file.filename}"
                    )

                    processed_dark_logo = prepare_logo_image_for_storage(file_bytes, logo_dark_file.filename)

                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=(
                            f"Prepared dark mode logo asset: {logo_dark_file.filename} "
                            f"(format: {processed_dark_logo['detected_format']}, "
                            f"original size: {processed_dark_logo['original_size']}, "
                            f"stored size: {processed_dark_logo['stored_size']}, "
                            f"png bytes: {len(processed_dark_logo['png_data'])})"
                        )
                    )

                    # ****** CHANGE HERE: Update only on success *****
                    new_settings['custom_logo_dark_base64'] = processed_dark_logo['base64_str']

                    current_version = settings.get('logo_dark_version', 1) # Get version from settings loaded at start
                    new_settings['logo_dark_version'] = current_version + 1 # Increment


                except Exception as e:
                    print(f"Error processing dark mode logo file: {e}") # Log the error for debugging
                    flash(f"Error processing dark mode logo file: {e}. Existing dark mode logo preserved.", "danger")
                    log_event(f"Error processing dark mode logo file: {e}", level=logging.ERROR)

            # Process favicon file upload
            favicon_file = request.files.get('favicon_file')
            if favicon_file and allowed_file(favicon_file.filename, ALLOWED_EXTENSIONS_IMG):
                try:
                    file_bytes = favicon_file.read()
                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=f"Favicon file uploaded: {favicon_file.filename}"
                    )

                    processed_favicon = prepare_favicon_image_for_storage(file_bytes, favicon_file.filename)

                    add_file_task_to_file_processing_log(
                        document_id='Image_Upload', # Placeholder if needed
                        user_id='New_image',
                        content=(
                            f"Prepared favicon asset: {favicon_file.filename} "
                            f"(format: {processed_favicon['detected_format']}, "
                            f"original size: {processed_favicon['original_size']}, "
                            f"stored size: {processed_favicon['stored_size']}, "
                            f"ico bytes: {len(processed_favicon['ico_data'])})"
                        )
                    )

                    # Update only on success
                    new_settings['custom_favicon_base64'] = processed_favicon['base64_str']

                    current_version = settings.get('favicon_version', 1) # Get version from settings loaded at start
                    new_settings['favicon_version'] = current_version + 1 # Increment

                except Exception as e:
                    print(f"Error processing favicon file: {e}") # Log the error for debugging
                    flash(f"Error processing favicon file: {e}. Existing favicon preserved.", "danger")
                    log_event(f"Error processing favicon file: {e}", level=logging.ERROR)

            governance_toggle_keys = [
                'governance_user_endpoints',
                'governance_group_endpoints',
                'governance_global_endpoints',
                'governance_user_agents',
                'governance_group_agents',
                'governance_global_agents_usage',
                'governance_user_actions',
                'governance_group_actions',
                'governance_global_actions_usage',
                'enable_mcp_destination_governance',
                'mcp_block_unsafe_destinations',
            ]
            governance_toggle_changes = {}
            for toggle_key in governance_toggle_keys:
                before_value = bool(settings.get(toggle_key, False))
                after_value = bool(new_settings.get(toggle_key, False))
                if before_value != after_value:
                    governance_toggle_changes[toggle_key] = {
                        'before': before_value,
                        'after': after_value,
                    }

            # --- Update settings in DB ---
            # new_settings now contains either the new logo/favicon base64 or the original ones
            new_settings = preserve_legacy_image_form_settings(new_settings, form_data, settings)
            if image_settings_use_connections(settings):
                image_selection, image_warning = resolve_capability_model_selection(
                    settings.get(IMAGE_SELECTION_KEY), parsed_model_endpoints, "image_generation"
                )
                if image_selection != settings.get(IMAGE_SELECTION_KEY):
                    new_settings[IMAGE_SELECTION_KEY] = image_selection
                    notices = dict(settings.get("ai_connection_default_notices") or {})
                    notices["image_generation"] = image_warning or "The image default was cleared."
                    new_settings["ai_connection_default_notices"] = notices
                    flash(notices["image_generation"], "warning")
            # Spoken-replies and dictation models are re-checked against the saved connections too.
            speech_updates, speech_notices = reresolve_speech_selections(settings, parsed_model_endpoints)
            if speech_updates:
                new_settings.update(speech_updates)
                notices = dict(
                    new_settings.get("ai_connection_default_notices")
                    or settings.get("ai_connection_default_notices") or {}
                )
                notices.update(speech_notices)
                new_settings["ai_connection_default_notices"] = notices
                for notice in speech_notices.values():
                    flash(notice, "warning")
            try:
                embedding_settings = read_embedding_settings()
                if not isinstance(embedding_settings, dict):
                    raise AIConnectionError(
                        "AI connection settings are unavailable. Reload before saving.",
                        "settings_unavailable",
                    )
                new_settings = preserve_legacy_embedding_form_settings(
                    new_settings, form_data, embedding_settings,
                )
                if embedding_settings_use_connections(embedding_settings):
                    embedding_selection, embedding_warning = resolve_capability_model_selection(
                        embedding_settings.get(EMBEDDING_SELECTION_KEY),
                        parsed_model_endpoints,
                        EMBEDDINGS_CAPABILITY,
                    )
                    if embedding_selection != embedding_settings.get(EMBEDDING_SELECTION_KEY):
                        new_settings[EMBEDDING_SELECTION_KEY] = embedding_selection
                        notices = dict(
                            new_settings.get("ai_connection_default_notices")
                            or embedding_settings.get("ai_connection_default_notices") or {}
                        )
                        notices[EMBEDDINGS_CAPABILITY] = (
                            embedding_warning
                            or "The embedding default was cleared. Select a compatible embedding model in AI Connections."
                        )
                        new_settings["ai_connection_default_notices"] = notices
                        flash(notices[EMBEDDINGS_CAPABILITY], "warning")
                preflight_embedding_settings(
                    embedding_settings, {**embedding_settings, **new_settings},
                )
                validate_model_persona_settings_document({
                    **embedding_settings,
                    **new_settings,
                    "model_endpoints": parsed_model_endpoints,
                })
                parsed_model_endpoints = [
                    keyvault_model_endpoint_save_helper(
                        endpoint,
                        endpoint.get("id"),
                        scope="global",
                        existing_endpoint=existing_endpoints_by_id.get(endpoint.get("id")),
                        stage_new_secrets=True,
                    )
                    for endpoint in parsed_model_endpoints
                ]
                new_settings["model_endpoints"] = parsed_model_endpoints
                settings_saved = update_settings(new_settings, expected_etag=settings_etag)
            except KeyVaultSecretStorageError as exc:
                flash(f"Admin settings were not saved. {exc.public_message}", "danger")
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            except AIConnectionError as exc:
                for endpoint in parsed_model_endpoints:
                    if not isinstance(endpoint, dict):
                        continue
                    endpoint_id = endpoint.get("id")
                    if endpoint_id:
                        keyvault_model_endpoint_cleanup_helper(
                            endpoint,
                            existing_endpoints_by_id.get(endpoint_id),
                            endpoint_id,
                            scope="global",
                        )
                flash(f"Admin settings were not saved. {exc.public_message}", "danger")
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            except (AzureError, OSError, RuntimeError, ValueError) as exc:
                log_event(
                    "[AI_CONNECTIONS] Admin connection settings could not be stored",
                    extra={"error_type": type(exc).__name__},
                    level=logging.ERROR,
                )
                flash(
                    "Admin settings were not saved. Review the connection and Key Vault configuration, then try again.",
                    "danger",
                )
                return redirect(url_for('frontend_admin_settings.admin_settings'))
            if settings_saved:
                for endpoint in parsed_model_endpoints:
                    endpoint_id = endpoint.get("id")
                    if endpoint_id:
                        keyvault_model_endpoint_cleanup_helper(
                            existing_endpoints_by_id.get(endpoint_id), endpoint, endpoint_id, scope="global"
                        )
                for endpoint in existing_model_endpoints:
                    endpoint_id = endpoint.get("id")
                    if endpoint_id and endpoint_id not in saved_endpoint_ids:
                        keyvault_model_endpoint_delete_helper(endpoint, endpoint_id, scope="global")
                flash("Admin settings updated successfully.", "success")
                if enable_custom_pages and not custom_pages_was_enabled and custom_pages_restart_acknowledged:
                    log_general_admin_action(
                        admin_user_id=user_id,
                        admin_email=admin_email,
                        action='custom_pages_enabled_acknowledged',
                        description='Custom Pages enabled after restart acknowledgement.',
                        additional_context={
                            'feature': 'custom_pages',
                            'enabled': True,
                            'restart_required': True,
                            'acknowledgement': 'Admin acknowledged that the App Service must be restarted before Custom Pages is fully enabled.',
                            'custom_pages_menu_name': custom_pages_menu_name,
                            'custom_pages_force_menu': custom_pages_force_menu,
                        }
                    )
                # Reconfigure Application Insights logging immediately if the setting changed
                from functions_appinsights import setup_appinsights_logging
                setup_appinsights_logging(get_settings())
                # Ensure static file is created/updated *after* successful DB save
                # Pass the *just saved* data (or fetch fresh) to ensure consistency
                updated_settings_for_file = get_settings() # Fetch fresh to be safe
                if updated_settings_for_file:
                    ensure_custom_logo_file_exists(current_app, updated_settings_for_file)
                    ensure_custom_favicon_file_exists(current_app, updated_settings_for_file)
                    initialize_clients(updated_settings_for_file) # Important - reinitialize clients with new settings
                else:
                    print("ERROR: Could not fetch settings after update to ensure logo/favicon files.")

                # Saved Microsoft 365 workflow connections need the deployment's encryption key.
                # Create it now rather than when someone first connects; failures are reported
                # only when this save changed the Key Vault configuration.
                m365_workflow_key = ensure_m365_workflow_encryption_key(updated_settings_for_file or new_settings)
                key_vault_changed = any(
                    settings.get(key) != new_settings.get(key)
                    for key in ('enable_key_vault_secret_storage', 'key_vault_name', 'key_vault_identity')
                )
                if m365_workflow_key['status'] == 'created':
                    flash(m365_workflow_key['message'], 'info')
                elif m365_workflow_key['status'] == 'unavailable' and key_vault_changed:
                    flash(
                        f"Microsoft 365 workflow connections are not ready. {m365_workflow_key['message']}",
                        'warning',
                    )

                if governance_toggle_changes:
                    try:
                        log_governance_change(
                            admin_user_id=user_id,
                            admin_email=admin_email,
                            action='governance_feature_toggles_updated',
                            scope='feature_policy',
                            target_id='governance_feature_toggles',
                            before_state={
                                key: bool(settings.get(key, False))
                                for key in governance_toggle_keys
                            },
                            after_state={
                                key: bool(new_settings.get(key, False))
                                for key in governance_toggle_keys
                            },
                            change_details={
                                'changed_toggles': governance_toggle_changes
                            },
                        )
                    except Exception as governance_log_error:
                        log_event(
                            f"Failed to log governance toggle change: {governance_log_error}",
                            level=logging.ERROR,
                        )

                if chunk_size_changed:
                    try:
                        log_general_admin_action(
                            admin_user_id=user_id,
                            admin_email=admin_email,
                            action='chunk_size_settings_updated',
                            description='Updated chunk size overrides for document processing.',
                            additional_context={
                                'override_enabled': enable_chunk_size_override,
                                'chunk_size_caps': chunk_size_caps,
                                'chunk_sizes': normalized_chunk_sizes
                            }
                        )
                    except Exception as e:
                        print(f"Warning logging chunk size admin action: {e}")

                    try:
                        broadcast_system_notification(
                            title="Document chunk sizes updated",
                            message="Admins updated chunk size defaults. New uploads will use the latest limits.",
                            metadata={
                                'override_enabled': enable_chunk_size_override,
                                'chunk_size_caps': chunk_size_caps
                            }
                        )
                    except Exception as e:
                        print(f"Warning sending chunk size notification: {e}")

            else:
                flash(
                    "Unable to confirm the settings save. Reload and verify the values before retrying. "
                    "Another save may be in progress, or Redis may be unavailable.",
                    "danger",
                )


            # Redirect back to settings page
            return redirect(url_for('frontend_admin_settings.admin_settings'))

        # Fallback if not GET or POST (shouldn't happen with standard routing)
        return redirect(url_for('frontend_admin_settings.admin_settings'))
