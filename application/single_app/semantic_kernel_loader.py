# semantic_kernel_loader.py
"""
Loader for Semantic Kernel plugins/actions from app settings.
- Loads plugin/action manifests from settings (CosmosDB)
- Registers plugins with the Semantic Kernel instance
"""

import logging
import builtins
import os
from copy import deepcopy
from content_screening.access import guard_chat_service
from agent_execution_context import current_agent_execution, execution_user_id as get_execution_user_id
from openai import AsyncOpenAI
from azure.core.exceptions import AzureError
from azure.identity import AzureAuthorityHosts, ClientSecretCredential, DefaultAzureCredential, get_bearer_token_provider
from agent_orchestrator_groupchat import OrchestratorAgent, SCGroupChatManager
from semantic_kernel import Kernel
from semantic_kernel.agents import Agent
from semantic_kernel.connectors.ai.prompt_execution_settings import PromptExecutionSettings
from semantic_kernel.connectors.ai.function_choice_behavior import FunctionChoiceBehavior
from semantic_kernel.filters import FilterTypes
from semantic_kernel_plugins.time_plugin import TimePlugin
from semantic_kernel_plugins.wait_plugin import WaitPlugin
from semantic_kernel_plugins.math_plugin import MathPlugin
from semantic_kernel_plugins.text_plugin import TextPlugin
from semantic_kernel.functions.kernel_plugin import KernelPlugin
from semantic_kernel_plugins.embedding_model_plugin import EmbeddingModelPlugin
from functions_ai_connections import AIConnectionError
from functions_embedding_profile import resolve_embedding_profile
from semantic_kernel_plugins.fact_memory_plugin import FactMemoryPlugin
from semantic_kernel_plugins.document_search_plugin import DocumentSearchPlugin
from semantic_kernel_plugins.chart_plugin import ChartPlugin
from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin
from functions_settings import get_settings, get_user_settings, is_tabular_processing_enabled, resolve_model_endpoint_foundry_scope
from functions_model_endpoint_runtime import build_semantic_kernel_chat_service_for_model
from functions_model_endpoint_validation import (
    endpoint_uses_mai_chat_completions,
    validate_model_endpoint_api_version,
    model_endpoint_inference_api,
)
from functions_model_endpoint_types import (
    get_model_endpoint_api_type,
    resolve_model_endpoint_request_model,
)
from functions_model_endpoint_urls import resolve_model_endpoint_route, routing_schema_version
from functions_model_capabilities import (
    ModelTokenBudgetError,
    project_model_budget_metadata,
    resolve_model_token_budget,
)
from functions_model_budget_runtime import build_model_budget_arguments, prepare_model_execution_settings
from foundry_agent_runtime import (
    AzureAIFoundryChatCompletionAgent,
    AzureAIFoundryNewChatCompletionAgent,
    AzureAIFoundryWorkflowAgent,
)
from model_endpoint_clients import (
    MODEL_ENDPOINT_PROTOCOL_ANTHROPIC,
    MODEL_ENDPOINT_PROTOCOL_OPENAI_STYLE,
    AnthropicSemanticKernelChatCompletion,
    build_openai_client_timeout_options,
    infer_model_endpoint_protocol,
    normalize_openai_style_base_url,
    resolve_model_inference_endpoint,
    resolve_openai_style_request_api_version,
)
from functions_appinsights import log_event, get_appinsights_logger
from functions_orchestration_invocation_capture import (
    OrchestrationInvocationCaptureError, require_invocation_capture,
)
from functions_orchestration_model_capture import (
    azure_chat_construction_metadata, local_agent_configuration, local_agent_model_parameters,
)
from functions_action_manifest import (
    McpConfigurationError,
    McpStdioRemovedError,
    ScopedActionManifest,
    copy_action_manifest,
    get_action_execution_status,
    get_action_origin,
    is_mcp_action,
    is_retired_mcp_stdio,
    resolve_action_type,
)
from functions_ai_connections import require_model_capability
from functions_workflow_context import wrap_workflow_chat_service
from functions_model_endpoint_runtime import build_semantic_kernel_chat_service_for_model
from functions_model_endpoint_types import get_model_endpoint_api_type, resolve_model_endpoint_request_model
from functions_authentication import get_current_user_id_or_none
from semantic_kernel_plugins.plugin_health_checker import PluginHealthChecker, PluginErrorRecovery
from semantic_kernel_plugins.logged_plugin_loader import create_logged_plugin_loader
from action_runtime_contracts import (
    ActionLoadRequired, ActionRecoveryError, action_binding_key, register_action_plugin,
    runtime_plugin_name, runtime_plugin_names,
)
from action_credential_contracts import ActionCredentialsRequired
from semantic_kernel_plugins.plugin_invocation_logger import get_plugin_logger
from semantic_kernel_plugins.smart_http_plugin import SmartHttpPlugin
from functions_debug import debug_print
from flask import g, has_request_context, request
from config import cognitive_services_scope
from functions_databricks_operations import DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE, DATABRICKS_PLUGIN_TYPE
from functions_snowflake_operations import SNOWFLAKE_PLUGIN_TYPE, SNOWFLAKE_SENSITIVE_ADDITIONAL_FIELDS
from functions_tableau_operations import TABLEAU_PLUGIN_TYPE
from functions_yamcs_operations import YAMCS_PLUGIN_TYPE, YAMCS_SENSITIVE_ADDITIONAL_FIELDS
from functions_microsoft_decision_operations import MICROSOFT_DECISION_PLUGIN_TYPE
from functions_keyvault import (
    SQL_PLUGIN_SENSITIVE_ADDITIONAL_FIELDS,
    SQL_PLUGIN_SENSITIVE_AUTH_FIELDS,
    SecretReturnType,
    keyvault_agent_get_helper,
    keyvault_model_endpoint_get_helper,
    resolve_secret_reference_for_context,
    retrieve_secret_from_key_vault,
    retrieve_secret_from_key_vault_by_full_name,
    validate_secret_name_dynamic,
)
from functions_global_actions import get_global_actions
from functions_global_agents import get_global_agent, get_global_agents
from functions_group_agents import get_group_agent, get_group_agents
from functions_group_actions import get_group_actions
from functions_group import assert_group_role, get_group_model_endpoints, get_optional_active_group, require_active_group
from functions_personal_actions import (
    get_governed_personal_actions,
    ensure_migration_complete as ensure_actions_migration_complete,
)
from functions_personal_agents import get_personal_agent, get_personal_agents, ensure_migration_complete as ensure_agents_migration_complete
from functions_governance import ensure_governance_access, filter_actions_by_action_type_access, filter_governed_global_actions_for_user
from functions_agent_payload import can_agent_use_default_multi_endpoint_model
from agent_credential_contracts import AgentCredentialReentryRequired
from functions_workspace_identities import (
    WORKSPACE_IDENTITY_SCOPE_GLOBAL,
    WORKSPACE_IDENTITY_SCOPE_GROUP,
    WORKSPACE_IDENTITY_SCOPE_PERSONAL,
    get_action_identity_reference_id,
    hydrate_action_identity_reference,
)
from functions_chart_operations import (
    CHART_PLUGIN_TYPE,
    CORE_CHART_PLUGIN_NAME,
    get_enabled_chart_type_keys,
    resolve_chart_action_capabilities,
)
from functions_blob_storage_operations import (
    BLOB_STORAGE_PLUGIN_TYPE,
    get_blob_storage_enabled_function_names,
    resolve_blob_storage_action_capabilities,
)
from functions_msgraph_operations import (
    MSGRAPH_PLUGIN_TYPE,
    get_msgraph_enabled_function_names,
    resolve_msgraph_action_capabilities,
)
from functions_m365_operations import (
    M365_PLUGIN_TYPES,
    get_m365_default_capabilities,
    get_m365_enabled_function_names,
)
from functions_m365_approvals import M365PolicyError
import functions_m365_execution as m365_execution
from functions_simplechat_operations import (
    SIMPLECHAT_PLUGIN_TYPE,
    get_simplechat_enabled_function_names,
    resolve_simplechat_action_capabilities,
)
from semantic_kernel_plugins.plugin_loader import discover_plugins
from functions_mcp_operations import MCP_PLUGIN_TYPE
from functions_mcp_destinations import McpDestinationPolicyError, resolve_mcp_execution_context
from functions_mcp_preconfigurations import authorize_mcp_action
from semantic_kernel_plugins.databricks_plugin_factory import DatabricksPluginFactory
from semantic_kernel_plugins.mcp_plugin_factory import McpPluginFactory
from semantic_kernel_plugins.openapi_plugin_factory import OpenApiPluginFactory
from semantic_kernel_plugins.snowflake_plugin_factory import SnowflakePluginFactory
from semantic_kernel_plugins.tableau_plugin_factory import TableauPluginFactory
from semantic_kernel_plugins.yamcs_plugin_factory import YamcsPluginFactory
from semantic_kernel_plugins.microsoft_decision_plugin_factory import MicrosoftDecisionPluginFactory
from functions_agent_scope import find_agent_by_scope, is_selected_agent_scope_enabled
import app_settings_cache

# Agent and Azure OpenAI chat service imports
log_event("[SK_LOADER] Starting loader imports")
try:
    from semantic_kernel.agents import ChatCompletionAgent
    from agent_logging_chat_completion import LoggingChatCompletionAgent
    from model_tool_chat_completion import (
        AzureToolChatCompletion as AzureChatCompletion,
        OpenAIToolChatCompletion as OpenAIChatCompletion,
    )
except ImportError:
    ChatCompletionAgent = None
    AzureChatCompletion = None
    OpenAIChatCompletion = None
    log_event(
        "[SK_LOADER] ChatCompletionAgent or AzureChatCompletion not available. Ensure you have the correct Semantic Kernel version.",
        level=logging.ERROR,
        exceptionTraceback=True
    )
log_event("[SK_LOADER] Completed imports")


DEFAULT_MAX_AUTO_INVOKE_ATTEMPTS = 60
MAX_AUTO_INVOKE_ATTEMPTS_UPPER_BOUND = 500


def get_max_auto_invoke_attempts(settings=None):
    try:
        raw_value = (settings or {}).get("max_auto_invoke_attempts", DEFAULT_MAX_AUTO_INVOKE_ATTEMPTS)
        return max(1, min(MAX_AUTO_INVOKE_ATTEMPTS_UPPER_BOUND, int(raw_value)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_AUTO_INVOKE_ATTEMPTS


def build_agent_function_choice_behavior(agent_config, settings=None):
    """Enable automatic tool calls only when the selected route supports them."""
    resolved_endpoint = (agent_config or {}).get("resolved_model_endpoint")
    resolved_route = (
        resolved_endpoint.get("_resolved_route")
        if isinstance(resolved_endpoint, dict)
        else None
    )
    if isinstance(resolved_route, dict):
        capabilities = resolved_route.get("capabilities") or {}
        if capabilities.get("toolCalling") is not True:
            return FunctionChoiceBehavior(
                enable_kernel_functions=False,
                maximum_auto_invoke_attempts=0,
            )
    return FunctionChoiceBehavior.Auto(
        maximum_auto_invoke_attempts=get_max_auto_invoke_attempts(settings)
    )


def should_apply_prompt_settings(agent_config, settings=None):
    return (
        (agent_config or {}).get("max_completion_tokens", -1) > 0
        or (settings or {}).get("max_auto_invoke_attempts") is not None
    )


def get_agent_prompt_settings_config(agent_config, settings=None):
    prompt_settings_config = dict(agent_config or {})
    if (settings or {}).get("max_auto_invoke_attempts") is not None:
        prompt_settings_config["max_auto_invoke_attempts"] = (settings or {}).get("max_auto_invoke_attempts")
    return prompt_settings_config


def build_agent_model_budget(agent_config, settings=None):
    """Bind token metadata to the same authorized endpoint/model used by the service."""
    model = agent_config.get("model_budget_model")
    endpoint = agent_config.get("model_budget_endpoint") or {
        "provider": agent_config.get("model_provider") or "aoai",
    }
    if model is None:
        model = {"deploymentName": agent_config.get("deployment")}
        global_endpoint = (settings or {}).get("azure_openai_gpt_endpoint")
        for candidate in ((settings or {}).get("gpt_model") or {}).get("selected") or ():
            if (
                candidate.get("deploymentName") == agent_config.get("deployment")
                and (candidate.get("endpoint") or global_endpoint) == agent_config.get("endpoint")
            ):
                model = project_model_budget_metadata(candidate)
                break
    request_limit = agent_config.get("max_completion_tokens")
    if request_limit in (None, "", -1, 0):
        request_limit = model.get("responseLength")
    runtime_protocol = resolve_agent_endpoint_protocol(agent_config)
    protocol = "messages" if runtime_protocol == MODEL_ENDPOINT_PROTOCOL_ANTHROPIC else model_endpoint_inference_api(
        agent_config.get("endpoint"), agent_config.get("use_responses_api"),
        provider=agent_config.get("model_provider") or agent_config.get("provider"), model=model,
    )
    provider = endpoint.get("provider")
    if agent_config.get("api_type") == "azure_openai":
        provider = "azure"
    return resolve_model_token_budget(
        model, endpoint, provider=provider, protocol=protocol,
        request_output_limit=request_limit,
    )


def build_agent_budget_arguments(chat_service, agent_config, budget):
    model = agent_config.get("model_budget_model") or {}
    reasoning_effort = (
        agent_config.get("reasoning_effort")
        or model.get("reasoning_effort") or model.get("reasoningEffort")
    )
    return build_model_budget_arguments(chat_service, budget, reasoning_effort=reasoning_effort)


def resolve_agent_endpoint_protocol(agent_config):
    """Infer the protocol needed for an endpoint-bound Semantic Kernel agent."""
    provider = agent_config.get("model_provider") or agent_config.get("provider") or "aoai"
    model = agent_config.get("model_budget_model") or agent_config.get("deployment")
    validate_model_endpoint_api_version(
        provider,
        agent_config.get("endpoint"), agent_config.get("api_version"), agent_config.get("api_type"),
        use_responses_api=agent_config.get("use_responses_api"), model=model,
    )
    endpoint = resolve_model_inference_endpoint(
        agent_config.get("endpoint"), provider=provider, api_type=agent_config.get("api_type"),
        use_responses_api=agent_config.get("use_responses_api"), model=model,
        url_mode=((agent_config.get("model_endpoint_config") or {}).get("connection") or {}).get("url_mode"),
    )
    return infer_model_endpoint_protocol(
        provider,
        endpoint,
        agent_config.get("deployment"),
        agent_config.get("api_type"),
    )


def resolve_agent_endpoint_token(agent_config):
    """Return a saved API key or current bearer token for endpoint-bound agent services."""
    api_key = agent_config.get("key") or ""
    if api_key:
        return api_key
    token_provider = agent_config.get("token_provider")
    if token_provider:
        return token_provider()
    return ""


def create_model_endpoint_chat_completion_service(agent_config, service_id, settings=None):
    """Create the correct Semantic Kernel chat service for an endpoint-bound agent."""
    if not agent_config.get("endpoint") or not agent_config.get("deployment"):
        if agent_config.get("model_provider") == "custom":
            raise ValueError("The selected Custom agent connection or request model is unavailable.")
        return None

    provider = str(
        agent_config.get("model_provider") or agent_config.get("provider") or "aoai"
    ).strip().lower()
    resolved_model_endpoint = agent_config.get("resolved_model_endpoint")
    if resolved_model_endpoint or provider == "custom":
        chat_service, _ = build_semantic_kernel_chat_service_for_model(
            agent_config["deployment"],
            settings if settings is not None else get_settings(),
            service_id=service_id,
            model_context={
                "routing_schema_version": agent_config.get("routing_schema_version"),
                "endpoint_id": agent_config.get("model_endpoint_id") or "",
                "model_id": agent_config.get("model_id") or "",
                "provider": provider,
                "endpoint": agent_config["endpoint"],
                "api_version": agent_config.get("api_version") or "",
                "api_type": agent_config.get("api_type") or "",
                "anthropic_version": agent_config.get("anthropic_version") or "",
                "auth": agent_config.get("auth") or {},
                "request_model": agent_config["deployment"],
            },
            resolved_model_endpoint=(
                resolved_model_endpoint
                or agent_config.get("model_endpoint_config")
            ),
            apply_model_persona=False,
        )
        return chat_service

    agent_config = {
        **agent_config,
        "endpoint": resolve_model_inference_endpoint(
            agent_config.get("endpoint"), use_responses_api=agent_config.get("use_responses_api"),
            provider=agent_config.get("model_provider") or "aoai", api_type=agent_config.get("api_type"),
            url_mode=((agent_config.get("model_endpoint_config") or {}).get("connection") or {}).get("url_mode"),
            model=agent_config.get("model_budget_model") or agent_config.get("deployment"),
        ),
    }
    runtime_protocol = resolve_agent_endpoint_protocol(agent_config)
    model_token_budget = build_agent_model_budget(agent_config, settings)
    token_or_key = resolve_agent_endpoint_token(agent_config)
    if not token_or_key:
        return None

    if runtime_protocol == MODEL_ENDPOINT_PROTOCOL_ANTHROPIC:
        if agent_config.get("key"):
            return AnthropicSemanticKernelChatCompletion(
                service_id=service_id,
                deployment_name=agent_config["deployment"],
                endpoint=agent_config["endpoint"],
                api_key=token_or_key,
            )
        return AnthropicSemanticKernelChatCompletion(
            service_id=service_id,
            deployment_name=agent_config["deployment"],
            endpoint=agent_config["endpoint"],
            bearer_token=token_or_key,
        )

    if runtime_protocol == MODEL_ENDPOINT_PROTOCOL_OPENAI_STYLE:
        if not OpenAIChatCompletion:
            return None
        request_api_version = resolve_openai_style_request_api_version(agent_config.get("api_version"))
        client_kwargs = {
            "api_key": token_or_key,
            "base_url": normalize_openai_style_base_url(agent_config["endpoint"]),
            **globals().get("build_openai_client_timeout_options", lambda *_a, **_k: {})(),
        }
        if agent_config.get("key") and not agent_config.get("token_provider") and (
            agent_config.get("model_provider") in (None, "", "aoai")
            or endpoint_uses_mai_chat_completions(agent_config["endpoint"])
        ):
            client_kwargs["api_key"] = "custom-header-auth"
            client_kwargs["default_headers"] = {"api-key": token_or_key, "Authorization": ""}
        if request_api_version:
            client_kwargs["default_query"] = {"api-version": request_api_version}
        return OpenAIChatCompletion(
            service_id=service_id,
            ai_model_id=agent_config["deployment"],
            async_client=AsyncOpenAI(**client_kwargs),
            model_token_budget=model_token_budget,
            inference_api=model_endpoint_inference_api(agent_config["endpoint"]),
        )

    if not AzureChatCompletion:
        return None

    token_provider = agent_config.get("token_provider")
    if token_provider:
        try:
            return AzureChatCompletion(
                service_id=service_id,
                deployment_name=agent_config["deployment"],
                endpoint=agent_config["endpoint"],
                api_key=agent_config.get("key") or "",
                api_version=agent_config["api_version"],
                azure_ad_token_provider=token_provider,
                model_token_budget=model_token_budget,
            )
        except TypeError:
            return AzureChatCompletion(
                service_id=service_id,
                deployment_name=agent_config["deployment"],
                endpoint=agent_config["endpoint"],
                api_key=agent_config.get("key") or "",
                api_version=agent_config["api_version"],
                ad_token_provider=token_provider,
                model_token_budget=model_token_budget,
            )

    return AzureChatCompletion(
        service_id=service_id,
        deployment_name=agent_config["deployment"],
        endpoint=agent_config["endpoint"],
        api_key=agent_config.get("key") or "",
        api_version=agent_config["api_version"],
        model_token_budget=model_token_budget,
    )


# Define supported chat types in a single place
orchestration_types = [
    {
        "value": "default_agent",
        "label": "Selected Agent",
        "agent_mode": "single",
        "description": "Single-agent chat with the selected agent."
    }
]
"""
    {
        "value": "group_chat",
        "label": "Group Chat",
        "agent_mode": "multi",
        "description": "Multi-agent group chat orchestration."
    },
    {
        "value": "magnetic",
        "label": "Magnetic",
        "agent_mode": "multi",
        "description": "Multi-agent magnetic orchestration."
    }
"""
def get_agent_orchestration_types():
    """Returns the supported chat orchestration types (full metadata)."""
    return orchestration_types

def get_agent_orchestration_type_values():
    """Returns just the allowed values for validation/settings."""
    return [t["value"] for t in orchestration_types]

def get_agent_orchestration_types_by_mode(mode):
    """Filter orchestration types by agent_mode ('single' or 'multi')."""
    return [t for t in orchestration_types if t["agent_mode"] == mode]

def first_if_comma(val):
        if isinstance(val, str) and "," in val:
            return val.split(",")[0].strip()
        return val


def resolve_foundry_endpoint_from_settings(foundry_settings, settings):
    endpoint = (foundry_settings or {}).get("endpoint")
    if endpoint:
        return endpoint
    return settings.get("azure_ai_foundry_endpoint") or os.getenv("AZURE_AI_AGENT_ENDPOINT")

def resolve_agent_config(agent, settings, group_scope_id=None, execution_user_id=None):
    debug_print(f"[SK_LOADER] resolve_agent_config called for agent: {agent.get('name')}")
    debug_print(f"[SK_LOADER] Agent is_global flag: {agent.get('is_global')}")
    debug_print(f"[SK_LOADER] Agent is_group flag: {agent.get('is_group')}")
    agent_type = (agent.get('agent_type') or 'local').lower()
    agent['agent_type'] = agent_type
    other_settings = agent.get("other_settings", {}) or {}

    gpt_model_obj = settings.get('gpt_model', {})
    selected_model = gpt_model_obj.get('selected', [{}])[0] if gpt_model_obj.get('selected') else {}
    debug_print(f"[SK_LOADER] Global selected_model deploymentName: {selected_model.get('deploymentName')}")

    # User APIM enabled if agent has enable_agent_gpt_apim True (or 1, or 'true')
    user_apim_enabled = agent.get("enable_agent_gpt_apim") in [True, 1, "true", "True"]
    global_apim_enabled = settings.get("enable_gpt_apim", False)
    per_user_enabled = settings.get('per_user_semantic_kernel', False)
    allow_user_custom_endpoints = settings.get('allow_user_custom_endpoints', False) or settings.get('allow_user_custom_agent_endpoints', False)
    allow_group_custom_endpoints = settings.get('allow_group_custom_endpoints', False) or settings.get('allow_group_custom_agent_endpoints', False)
    is_group_agent = agent.get("is_group", False)
    is_global_agent = not is_group_agent and bool(agent.get("is_global", False))
    explicit_group_scope_id = str(group_scope_id or "").strip()
    if is_group_agent:
        scope_actor = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
        authorized_group_id = explicit_group_scope_id or str(agent.get("group_id") or "").strip()
        if explicit_group_scope_id and agent.get("group_id") and explicit_group_scope_id != str(agent["group_id"]).strip():
            raise PermissionError("The agent does not belong to this group context.")
        if not scope_actor or not authorized_group_id:
            raise PermissionError("An authorized group agent context is required.")
        assert_group_role(
            scope_actor, authorized_group_id, allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
        )

    if is_group_agent:
        allow_custom_agent_endpoints = allow_group_custom_endpoints
    elif is_global_agent:
        allow_custom_agent_endpoints = False
    else:
        allow_custom_agent_endpoints = allow_user_custom_endpoints

    debug_print(f"[SK_LOADER] user_apim_enabled: {user_apim_enabled}, global_apim_enabled: {global_apim_enabled}, per_user_enabled: {per_user_enabled}")
    debug_print(f"[SK_LOADER] allow_user_custom_endpoints: {allow_user_custom_endpoints}, allow_group_custom_endpoints: {allow_group_custom_endpoints}, allow_custom_agent_endpoints_resolved: {allow_custom_agent_endpoints}")
    debug_print(f"[SK_LOADER] Max completion tokens from agent: {agent.get('max_completion_tokens')}")

    stored_agent = None

    def authorized_agent_credential(path):
        nonlocal stored_agent
        actor = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
        if is_group_agent:
            owner_id = explicit_group_scope_id or str(agent.get("group_id") or "").strip()
            if not actor or not owner_id:
                raise PermissionError("An authorized group agent context is required.")
            assert_group_role(actor, owner_id, allowed_roles=("Owner", "Admin", "DocumentManager", "User"))
            scope = "group"
            if stored_agent is None:
                stored_agent = get_group_agent(owner_id, agent.get("id"), return_type=SecretReturnType.NAME)
        elif is_global_agent:
            owner_id, scope = "global", "global"
            if actor:
                ensure_governance_access(
                    "governance_global_agents_usage", actor,
                    item_entity_type="global_agent", item_id=str(agent.get("id") or ""),
                )
            if stored_agent is None:
                stored_agent = get_global_agent(agent.get("id"), return_type=SecretReturnType.NAME)
        else:
            if not actor:
                raise PermissionError("An authorized personal agent context is required.")
            owner_id, scope = actor, "user"
            if stored_agent is None:
                stored_agent = get_personal_agent(actor, agent.get("id"), return_type=SecretReturnType.NAME)
        if not stored_agent:
            raise AgentCredentialReentryRequired()
        return keyvault_agent_get_helper(
            stored_agent, stored_agent["id"], scope=scope, owner_id=owner_id,
            return_type=SecretReturnType.VALUE, paths=(path,),
        )

    def any_filled(*fields):
        return any(bool(f) for f in fields)

    def all_filled(*fields):
        return all(bool(f) for f in fields)

    def get_group_scope_id():
        if not is_group_agent:
            return ""

        if explicit_group_scope_id:
            return explicit_group_scope_id

        persisted_group_id = str(agent.get("group_id") or "").strip()
        if persisted_group_id:
            return persisted_group_id

        scope_user_id = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
        if not scope_user_id:
            debug_print("[SK_LOADER] No request-scoped user available while resolving group endpoint scope.")
            log_event(
                "[SK_LOADER] Group endpoint resolution could not determine a group scope.",
                level=logging.WARNING,
                extra={"agent_name": agent.get("name")}
            )
            return ""

        try:
            return require_active_group(scope_user_id)
        except ValueError as err:
            debug_print(f"[SK_LOADER] No active group available while resolving group endpoint scope: {err}")
            log_event(
                "[SK_LOADER] Group endpoint resolution could not determine a group scope.",
                level=logging.WARNING,
                extra={"agent_name": agent.get("name")}
            )
            return ""

    def get_user_apim():
        current = authorized_agent_credential(("azure_agent_apim_gpt_subscription_key",))
        endpoint = current.get("azure_agent_apim_gpt_endpoint")
        key = current.get("azure_agent_apim_gpt_subscription_key")
        deployment = current.get("azure_agent_apim_gpt_deployment")
        api_version = current.get("azure_agent_apim_gpt_api_version")
        endpoint = resolve_model_inference_endpoint(
            endpoint, use_responses_api=agent.get("azure_apim_gpt_use_responses_api", agent.get("azure_agent_apim_gpt_use_responses_api")),
        )
        return (endpoint, key, deployment, api_version)

    def get_global_apim():
        endpoint = settings.get("azure_apim_gpt_endpoint")
        key = settings.get("azure_apim_gpt_subscription_key")
        deployment = first_if_comma(settings.get("azure_apim_gpt_deployment"))
        api_version = settings.get("azure_apim_gpt_api_version")

        # Check if key vault secret storage is enabled in settings
        if settings.get("enable_key_vault_secret_storage", False) and settings.get("key_vault_name") and key:
            try:
                if validate_secret_name_dynamic(key):
                    # Try to retrieve the secret from Key Vault
                    resolved_key = retrieve_secret_from_key_vault_by_full_name(key)
                    if resolved_key:
                        # Update the settings dict with the resolved key for this session
                        settings["azure_apim_gpt_subscription_key"] = resolved_key
                        key = resolved_key
            except Exception as e:
                log_event(f"[SK_LOADER] Failed to resolve Key Vault secret in get_global_apim: {e}", level=logging.ERROR, exceptionTraceback=True)
                # Fallback to using the value as-is
        endpoint = resolve_model_inference_endpoint(endpoint, use_responses_api=settings.get("azure_apim_gpt_use_responses_api"))
        return (endpoint, key, deployment, api_version)

    def get_user_gpt():
        current = authorized_agent_credential(("azure_openai_gpt_key",))
        endpoint = current.get("azure_openai_gpt_endpoint")
        key = current.get("azure_openai_gpt_key")
        deployment = current.get("azure_openai_gpt_deployment")
        api_version = current.get("azure_openai_gpt_api_version")
        endpoint = resolve_model_inference_endpoint(endpoint, use_responses_api=agent.get("azure_openai_gpt_use_responses_api"))
        return (endpoint, key, deployment, api_version)

    def get_global_gpt():
        endpoint = settings.get("azure_openai_gpt_endpoint") or selected_model.get("endpoint")
        key = settings.get("azure_openai_gpt_key") or selected_model.get("key")
        deployment = settings.get("azure_openai_gpt_deployment") or selected_model.get("deploymentName")
        api_version = settings.get("azure_openai_gpt_api_version") or selected_model.get("api_version")

        # Check if key vault secret storage is enabled in settings
        if settings.get("enable_key_vault_secret_storage", False) and settings.get("key_vault_name") and key:
            try:
                if validate_secret_name_dynamic(key):
                    # Try to retrieve the secret from Key Vault
                    resolved_key = retrieve_secret_from_key_vault_by_full_name(key)
                    if resolved_key:
                        # Update the settings dict with the resolved key for this session
                        settings["azure_openai_gpt_key"] = resolved_key
                        key = resolved_key
            except Exception as e:
                log_event(f"[SK_LOADER] Failed to resolve Key Vault secret in get_global_gpt: {e}", level=logging.ERROR, exceptionTraceback=True)
                # Fallback to using the value as-is
        endpoint = resolve_model_inference_endpoint(endpoint, use_responses_api=settings.get("azure_openai_gpt_use_responses_api"))
        return (endpoint, key, deployment, api_version)

    def merge_fields(primary, fallback):
        return tuple(p if p not in [None, ""] else f for p, f in zip(primary, fallback))

    def resolve_authority(auth_settings):
        management_cloud = (auth_settings.get("management_cloud") or "public").lower()
        if management_cloud in ("government", "usgovernment", "usgov"):
            return AzureAuthorityHosts.AZURE_GOVERNMENT
        custom_authority = auth_settings.get("custom_authority") or ""
        if custom_authority:
            return custom_authority
        return AzureAuthorityHosts.AZURE_PUBLIC_CLOUD

    def resolve_aoai_scope():
        return str(cognitive_services_scope or "").strip()

    def resolve_foundry_scope(auth_settings, endpoint=None):
        return resolve_model_endpoint_foundry_scope(auth_settings, endpoint=endpoint)

    def build_token_provider(auth_settings, provider="aoai", endpoint=None):
        auth_type = (auth_settings.get("type") or "managed_identity").lower()
        authority = resolve_authority(auth_settings)
        if auth_type == "service_principal":
            credential = ClientSecretCredential(
                tenant_id=auth_settings.get("tenant_id"),
                client_id=auth_settings.get("client_id"),
                client_secret=auth_settings.get("client_secret"),
                authority=authority,
            )
        else:
            managed_identity_client_id = auth_settings.get("managed_identity_client_id") or None
            credential = DefaultAzureCredential(
                managed_identity_client_id=managed_identity_client_id,
                authority=authority,
            )

        if provider in ("aifoundry", "new_foundry", "foundry_workflow"):
            scope = resolve_foundry_scope(auth_settings, endpoint=endpoint)
        else:
            scope = resolve_aoai_scope()

        return get_bearer_token_provider(credential, scope)

    def resolve_global_gpt_token_provider(global_key):
        auth_type = (settings.get("azure_openai_gpt_authentication_type") or "key").lower()
        if auth_type in ("key", "api_key"):
            return None
        if global_key:
            return None
        if auth_type in ("managed_identity", "service_principal"):
            auth_settings = {
                "type": auth_type,
                "tenant_id": settings.get("azure_openai_gpt_tenant_id") or settings.get("azure_openai_tenant_id"),
                "client_id": settings.get("azure_openai_gpt_client_id") or settings.get("azure_openai_client_id"),
                "client_secret": settings.get("azure_openai_gpt_client_secret") or settings.get("azure_openai_client_secret"),
                "managed_identity_client_id": settings.get("azure_openai_gpt_managed_identity_client_id") or settings.get("azure_openai_managed_identity_client_id"),
                "management_cloud": settings.get("management_cloud") or settings.get("azure_management_cloud") or "public",
                "custom_authority": settings.get("custom_authority") or settings.get("azure_custom_authority") or "",
            }
            try:
                return build_token_provider(auth_settings, provider="aoai")
            except Exception as e:
                log_event(
                    f"[SK_LOADER] Failed to build global GPT token provider: {e}",
                    level=logging.ERROR,
                    exceptionTraceback=True,
                )
        return None

    def get_agent_model_endpoint_candidates():
        endpoints = []
        if is_group_agent:
            if allow_custom_agent_endpoints:
                group_id = get_group_scope_id()
                if group_id:
                    endpoints.extend([{**endpoint, "_endpoint_scope": "group"} for endpoint in get_group_model_endpoints(group_id)])
        elif not is_global_agent:
            if allow_custom_agent_endpoints:
                endpoint_user_id = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
                if endpoint_user_id:
                    user_settings = get_user_settings(endpoint_user_id)
                    endpoints.extend([
                        {**endpoint, "_endpoint_scope": "user"}
                        for endpoint in user_settings.get("settings", {}).get("personal_model_endpoints", [])
                    ])
        endpoints.extend([{**endpoint, "_endpoint_scope": "global"} for endpoint in (settings.get("model_endpoints", []) or [])])

        return endpoints

    def resolve_multi_endpoint_agent_binding(endpoint_candidates, endpoint_id, model_id):
        if not endpoint_id or not model_id:
            return None

        endpoint_cfg = next((e for e in endpoint_candidates if e.get("id") == endpoint_id), None)
        if not endpoint_cfg or not endpoint_cfg.get("enabled", True):
            return None

        models = endpoint_cfg.get("models", []) or []
        model_cfg = next((m for m in models if m.get("id") == model_id), None)
        if not model_cfg:
            return None
        provider = (endpoint_cfg.get("provider") or "aoai").lower()
        require_model_capability(model_cfg, provider=provider)

        endpoint_scope = endpoint_cfg.get("_endpoint_scope", "global")
        endpoint_cfg = dict(endpoint_cfg)
        endpoint_cfg.pop("_endpoint_scope", None)
        endpoint_cfg = keyvault_model_endpoint_get_helper(
            endpoint_cfg,
            endpoint_cfg.get("id") or endpoint_id,
            scope=endpoint_scope,
            return_type=SecretReturnType.VALUE,
        )

        connection = endpoint_cfg.get("connection", {}) or {}
        auth = endpoint_cfg.get("auth", {}) or {}
        explicit_routing = routing_schema_version(endpoint_cfg) == 2
        deployment = resolve_model_endpoint_request_model(
            endpoint_cfg,
            model_cfg,
            use_model_routing=explicit_routing,
        )
        api_type = get_model_endpoint_api_type(
            endpoint_cfg,
            model_cfg,
            use_model_routing=explicit_routing,
        )
        resolved_model_endpoint = None
        if explicit_routing:
            resolved_model_endpoint = dict(endpoint_cfg)
            resolved_model_endpoint["_resolved_route"] = resolve_model_endpoint_route(
                endpoint_cfg,
                model_cfg,
            )
        api_version = connection.get("openai_api_version") or connection.get("api_version")
        endpoint = resolve_model_inference_endpoint(
            connection.get("endpoint"), use_responses_api=connection.get("use_responses_api"),
            provider=provider, api_type=get_model_endpoint_api_type(endpoint_cfg), url_mode=connection.get("url_mode"),
            model=model_cfg,
        )
        return {
            "provider": provider,
            "endpoint": endpoint,
            "api_version": api_version,
            "api_type": api_type,
            "anthropic_version": connection.get("anthropic_version") or "",
            "deployment": deployment,
            "auth": auth,
            "model": model_cfg,
            "model_endpoint_id": endpoint_id,
            "model_id": model_id,
            "routing_schema_version": 2 if explicit_routing else 1,
            "resolved_model_endpoint": resolved_model_endpoint,
            "model_budget_model": project_model_budget_metadata(model_cfg),
            "model_budget_endpoint": project_model_budget_metadata(endpoint_cfg),
            "model_endpoint_config": endpoint_cfg,
        }

    def resolve_multi_endpoint_agent_config():
        endpoint_candidates = get_agent_model_endpoint_candidates()
        endpoint_id = (agent.get("model_endpoint_id") or "").strip()
        model_id = (agent.get("model_id") or "").strip()

        if endpoint_id and model_id:
            bound_config = resolve_multi_endpoint_agent_binding(
                endpoint_candidates,
                endpoint_id,
                model_id,
            )
            if bound_config:
                return bound_config
            debug_print(
                f"[SK_LOADER] Saved multi-endpoint binding is unavailable for agent '{agent.get('name')}'. Falling back to default model selection."
            )
        elif endpoint_id or model_id:
            debug_print(
                f"[SK_LOADER] Incomplete multi-endpoint binding for agent '{agent.get('name')}'. Falling back to default model selection."
            )

        if not can_agent_use_default_multi_endpoint_model(agent):
            return None

        default_selection = settings.get("default_model_selection", {}) or {}
        default_endpoint_id = str(default_selection.get("endpoint_id") or "").strip()
        default_model_id = str(default_selection.get("model_id") or "").strip()
        if not default_endpoint_id or not default_model_id:
            return None

        default_config = resolve_multi_endpoint_agent_binding(
            endpoint_candidates,
            default_endpoint_id,
            default_model_id,
        )
        if default_config:
            debug_print(
                f"[SK_LOADER] Using saved admin default multi-endpoint model for agent '{agent.get('name')}'."
            )
            return default_config

        debug_print(
            f"[SK_LOADER] Saved admin default multi-endpoint model could not be resolved for agent '{agent.get('name')}'."
        )
        return None

    def resolve_foundry_endpoint_config():
        if agent_type == "foundry_workflow":
            foundry_settings_key = "foundry_workflow"
        else:
            foundry_settings_key = "new_foundry" if agent_type == "new_foundry" else "azure_ai_foundry"
        allowed_providers = {"aifoundry"}
        if agent_type == "new_foundry":
            allowed_providers.add("new_foundry")
        elif agent_type == "foundry_workflow":
            allowed_providers.update({"new_foundry", "foundry_workflow"})
        endpoint_id = (agent.get("model_endpoint_id") or "").strip()
        if not endpoint_id:
            foundry_settings = other_settings.get(foundry_settings_key, {}) or {}
            endpoint_id = (foundry_settings.get("endpoint_id") or "").strip()
        if not endpoint_id:
            return None

        endpoints = []
        if is_group_agent:
            if allow_custom_agent_endpoints:
                group_id = get_group_scope_id()
                if group_id:
                    endpoints.extend([{**endpoint, "_endpoint_scope": "group"} for endpoint in get_group_model_endpoints(group_id)])
        elif not is_global_agent:
            if allow_custom_agent_endpoints:
                endpoint_user_id = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
                if endpoint_user_id:
                    user_settings = get_user_settings(endpoint_user_id)
                    endpoints.extend([
                        {**endpoint, "_endpoint_scope": "user"}
                        for endpoint in user_settings.get("settings", {}).get("personal_model_endpoints", [])
                    ])
        endpoints.extend([{**endpoint, "_endpoint_scope": "global"} for endpoint in (settings.get("model_endpoints", []) or [])])

        endpoint_cfg = next((e for e in endpoints if e.get("id") == endpoint_id), None)
        if not endpoint_cfg or not endpoint_cfg.get("enabled", True):
            return None
        if (endpoint_cfg.get("provider") or "aoai").lower() not in allowed_providers:
            return None
        endpoint_scope = endpoint_cfg.get("_endpoint_scope", "global")
        endpoint_cfg = dict(endpoint_cfg)
        endpoint_cfg.pop("_endpoint_scope", None)
        endpoint_cfg = keyvault_model_endpoint_get_helper(
            endpoint_cfg,
            endpoint_cfg.get("id") or endpoint_id,
            scope=endpoint_scope,
            return_type=SecretReturnType.VALUE,
        )
        return endpoint_cfg

    def hydrate_agent_foundry_secret_values(foundry_settings):
        if str(foundry_settings.get("authentication_type") or "").lower() != "service_principal":
            return foundry_settings
        hydrated_agent = authorized_agent_credential(("other_settings", foundry_settings_key, "client_secret"))
        hydrated_other_settings = hydrated_agent.get("other_settings", {}) or {}
        return hydrated_other_settings.get(foundry_settings_key, {}) or foundry_settings

    def enrich_foundry_settings(foundry_settings, endpoint_cfg):
        provider = (endpoint_cfg.get("provider") or "aoai").lower() if endpoint_cfg else "aoai"
        if provider not in {"aifoundry", "new_foundry", "foundry_workflow"}:
            return foundry_settings
        connection = endpoint_cfg.get("connection", {}) or {}
        auth = endpoint_cfg.get("auth", {}) or {}
        foundry_settings["endpoint_id"] = endpoint_cfg.get("id") or foundry_settings.get("endpoint_id")
        foundry_settings["endpoint"] = connection.get("endpoint") or foundry_settings.get("endpoint")
        foundry_settings["project_name"] = connection.get("project_name") or foundry_settings.get("project_name")
        if agent_type in {"new_foundry", "foundry_workflow"}:
            stored_responses_api_version = (
                foundry_settings.get("responses_api_version")
                or agent.get("azure_openai_gpt_api_version")
            )
            foundry_settings["responses_api_version"] = (
                stored_responses_api_version
                or connection.get("openai_api_version")
                or connection.get("api_version")
            )
        else:
            foundry_settings["api_version"] = (
                connection.get("project_api_version")
                or connection.get("api_version")
                or foundry_settings.get("api_version")
            )
        saved_agent_auth_type = str(
            foundry_settings.get("authentication_type")
            or foundry_settings.get("auth_type")
            or "delegated_user"
        ).strip().lower()
        endpoint_auth_type = str(auth.get("type") or "").strip().lower()
        if saved_agent_auth_type in {"managed_identity", "service_principal"}:
            foundry_settings["authentication_type"] = saved_agent_auth_type
        elif endpoint_auth_type in {"delegated_user", "user", "user_delegated", "signed_in_user"}:
            foundry_settings["authentication_type"] = "delegated_user"
        else:
            foundry_settings["authentication_type"] = "delegated_user"

        foundry_settings.pop("api_key", None)
        foundry_settings.pop("key", None)
        if foundry_settings.get("authentication_type") in {"managed_identity", "service_principal"}:
            foundry_settings["managed_identity_type"] = auth.get("managed_identity_type") or foundry_settings.get("managed_identity_type")
            foundry_settings["managed_identity_client_id"] = auth.get("managed_identity_client_id") or foundry_settings.get("managed_identity_client_id")
            foundry_settings["tenant_id"] = auth.get("tenant_id") or foundry_settings.get("tenant_id")
            foundry_settings["client_id"] = auth.get("client_id") or foundry_settings.get("client_id")
            if auth.get("client_secret"):
                foundry_settings["client_secret"] = auth.get("client_secret")
            foundry_settings["cloud"] = auth.get("management_cloud") or foundry_settings.get("cloud")
            foundry_settings["authority"] = auth.get("custom_authority") or foundry_settings.get("authority")
        else:
            foundry_settings.pop("managed_identity_type", None)
            foundry_settings.pop("managed_identity_client_id", None)
            foundry_settings.pop("tenant_id", None)
            foundry_settings.pop("client_id", None)
            foundry_settings.pop("client_secret", None)
            foundry_settings["cloud"] = foundry_settings.get("cloud") or auth.get("management_cloud") or ""
            foundry_settings["authority"] = foundry_settings.get("authority") or auth.get("custom_authority") or ""
            foundry_settings["foundry_scope"] = foundry_settings.get("foundry_scope") or auth.get("foundry_scope") or ""
        return foundry_settings

    # If per-user mode is not enabled, ignore all user/agent-specific config fields
    if agent_type in {"aifoundry", "new_foundry", "foundry_workflow"}:
        if agent_type == "foundry_workflow":
            foundry_settings_key = "foundry_workflow"
        else:
            foundry_settings_key = "new_foundry" if agent_type == "new_foundry" else "azure_ai_foundry"
        foundry_settings = other_settings.get(foundry_settings_key, {}) or {}
        endpoint_cfg = resolve_foundry_endpoint_config()
        if endpoint_cfg:
            foundry_settings = enrich_foundry_settings(foundry_settings, endpoint_cfg)
        elif agent_type == "aifoundry":
            foundry_settings = hydrate_agent_foundry_secret_values(foundry_settings)
            other_settings[foundry_settings_key] = foundry_settings
        elif agent_type in {"new_foundry", "foundry_workflow"}:
            foundry_settings = hydrate_agent_foundry_secret_values(foundry_settings)
            foundry_settings["endpoint"] = foundry_settings.get("endpoint") or agent.get("azure_openai_gpt_endpoint", "")
            foundry_settings["project_name"] = foundry_settings.get("project_name") or agent.get("azure_openai_gpt_deployment", "")
            if str(foundry_settings.get("authentication_type") or "").strip().lower() not in {"managed_identity", "service_principal"}:
                foundry_settings["authentication_type"] = "delegated_user"
                foundry_settings.pop("managed_identity_type", None)
                foundry_settings.pop("managed_identity_client_id", None)
                foundry_settings.pop("tenant_id", None)
                foundry_settings.pop("client_id", None)
                foundry_settings.pop("client_secret", None)
            foundry_settings.pop("api_key", None)
            foundry_settings.pop("key", None)
            if foundry_settings.get("responses_api_version") or agent.get("azure_openai_gpt_api_version"):
                foundry_settings["responses_api_version"] = foundry_settings.get("responses_api_version") or agent.get("azure_openai_gpt_api_version")
            other_settings[foundry_settings_key] = foundry_settings
        if endpoint_cfg:
            other_settings[foundry_settings_key] = foundry_settings
            agent["azure_openai_gpt_endpoint"] = foundry_settings.get("endpoint", "")
            agent["azure_openai_gpt_api_version"] = foundry_settings.get(
                "responses_api_version" if agent_type in {"new_foundry", "foundry_workflow"} else "api_version",
                "",
            )
            agent["azure_openai_gpt_deployment"] = foundry_settings.get("project_name", agent.get("azure_openai_gpt_deployment", ""))
        return {
            "name": agent.get("name"),
            "display_name": agent.get("display_name", agent.get("name")),
            "description": agent.get("description", ""),
            "id": agent.get("id", ""),
            "default_agent": agent.get("default_agent", False),
            "is_global": agent.get("is_global", False),
            "is_group": agent.get("is_group", False),
            "group_id": agent.get("group_id"),
            "group_name": agent.get("group_name"),
            "agent_type": agent_type,
            "other_settings": other_settings,
            "max_completion_tokens": agent.get("max_completion_tokens", -1),
        }

    multi_endpoint_config = resolve_multi_endpoint_agent_config()

    if not per_user_enabled:
        try:
            token_provider = None
            if multi_endpoint_config and multi_endpoint_config.get("provider") in ("aoai", "aifoundry", "new_foundry", "foundry_workflow", "custom"):
                auth = multi_endpoint_config.get("auth", {}) or {}
                auth_type = (auth.get("type") or "managed_identity").lower()
                provider = multi_endpoint_config.get("provider")
                endpoint = multi_endpoint_config.get("endpoint")
                deployment = multi_endpoint_config.get("deployment")
                api_version = multi_endpoint_config.get("api_version")
                key = auth.get("api_key") or ""
                if auth_type not in ("api_key", "key") and provider != "custom":
                    token_provider = build_token_provider(auth, provider=provider, endpoint=endpoint)
                return {
                    "endpoint": endpoint,
                    "key": key,
                    "deployment": deployment,
                    "api_version": api_version,
                    "api_type": multi_endpoint_config.get("api_type") or "",
                    "anthropic_version": multi_endpoint_config.get("anthropic_version") or "",
                    "instructions": agent.get("instructions", ""),
                    "actions_to_load": agent.get("actions_to_load", []),
                    "additional_settings": agent.get("additional_settings", {}),
                    "name": agent.get("name"),
                    "display_name": agent.get("display_name", agent.get("name")),
                    "description": agent.get("description", ""),
                    "id": agent.get("id", ""),
                    "default_agent": agent.get("default_agent", False),
                    "is_global": agent.get("is_global", False),
                    "is_group": agent.get("is_group", False),
                    "group_id": agent.get("group_id"),
                    "group_name": agent.get("group_name"),
                    "enable_agent_gpt_apim": False,
                    "max_completion_tokens": agent.get("max_completion_tokens", -1),
                    "agent_type": agent_type or "local",
                    "other_settings": other_settings,
                    "token_provider": token_provider,
                    "model_endpoint_id": multi_endpoint_config.get("model_endpoint_id") or "",
                    "model_id": multi_endpoint_config.get("model_id") or "",
                    "model_provider": provider,
                    "auth": auth,
                    "routing_schema_version": multi_endpoint_config.get("routing_schema_version", 1),
                    "resolved_model_endpoint": multi_endpoint_config.get("resolved_model_endpoint"),
                    "model_budget_model": multi_endpoint_config["model_budget_model"],
                    "model_budget_endpoint": multi_endpoint_config["model_budget_endpoint"],
                    "reasoning_effort": agent.get("reasoning_effort"),
                    "model_metadata": multi_endpoint_config.get("model") or {},
                    "model_endpoint_config": multi_endpoint_config.get("model_endpoint_config"),
                }
            if global_apim_enabled:
                g_apim = get_global_apim()
                endpoint, key, deployment, api_version = g_apim
            else:
                g_gpt = get_global_gpt()
                endpoint, key, deployment, api_version = g_gpt
                token_provider = resolve_global_gpt_token_provider(key)
            return {
                "endpoint": endpoint,
                "key": key,
                "deployment": deployment,
                "api_version": api_version,
                "instructions": agent.get("instructions", ""),
                "actions_to_load": agent.get("actions_to_load", []),
                "additional_settings": agent.get("additional_settings", {}),
                "name": agent.get("name"),
                "display_name": agent.get("display_name", agent.get("name")),
                "description": agent.get("description", ""),
                "id": agent.get("id", ""),
                "default_agent": agent.get("default_agent", False),
                "is_global": agent.get("is_global", False),
                "is_group": agent.get("is_group", False),
                "group_id": agent.get("group_id"),
                "group_name": agent.get("group_name"),
                "enable_agent_gpt_apim": agent.get("enable_agent_gpt_apim", False),
                "max_completion_tokens": agent.get("max_completion_tokens", -1),
                "agent_type": agent_type or "local",
                "other_settings": other_settings,
                "token_provider": token_provider,
            }
        except ModelTokenBudgetError:
            raise
        except Exception as e:
            log_event(f"[SK_LOADER] Error resolving agent config: {e}", level=logging.ERROR, exceptionTraceback=True)

    # --- PATCHED DECISION TREE ---
    can_use_agent_endpoints = allow_custom_agent_endpoints or is_global_agent

    if multi_endpoint_config and multi_endpoint_config.get("provider") in ("aoai", "aifoundry", "new_foundry", "foundry_workflow", "custom"):
        auth = multi_endpoint_config.get("auth", {}) or {}
        auth_type = (auth.get("type") or "managed_identity").lower()
        provider = multi_endpoint_config.get("provider")
        endpoint = multi_endpoint_config.get("endpoint")
        deployment = multi_endpoint_config.get("deployment")
        api_version = multi_endpoint_config.get("api_version")
        key = auth.get("api_key") or ""
        token_provider = None
        if auth_type not in ("api_key", "key") and provider != "custom":
            token_provider = build_token_provider(auth, provider=provider, endpoint=endpoint)
        result = {
            "endpoint": endpoint,
            "key": key,
            "deployment": deployment,
            "api_version": api_version,
            "api_type": multi_endpoint_config.get("api_type") or "",
            "anthropic_version": multi_endpoint_config.get("anthropic_version") or "",
            "instructions": agent.get("instructions", ""),
            "actions_to_load": agent.get("actions_to_load", []),
            "additional_settings": agent.get("additional_settings", {}),
            "name": agent.get("name"),
            "display_name": agent.get("display_name", agent.get("name")),
            "description": agent.get("description", ""),
            "id": agent.get("id", ""),
            "default_agent": agent.get("default_agent", False),
            "is_global": agent.get("is_global", False),
            "is_group": agent.get("is_group", False),
            "group_id": agent.get("group_id"),
            "group_name": agent.get("group_name"),
            "enable_agent_gpt_apim": False,
            "max_completion_tokens": agent.get("max_completion_tokens", -1),
            "agent_type": agent_type or "local",
            "other_settings": other_settings,
            "token_provider": token_provider,
            "model_endpoint_id": multi_endpoint_config.get("model_endpoint_id") or "",
            "model_id": multi_endpoint_config.get("model_id") or "",
            "model_provider": provider,
            "auth": auth,
            "routing_schema_version": multi_endpoint_config.get("routing_schema_version", 1),
            "resolved_model_endpoint": multi_endpoint_config.get("resolved_model_endpoint"),
            "model_budget_model": multi_endpoint_config["model_budget_model"],
            "model_budget_endpoint": multi_endpoint_config["model_budget_endpoint"],
            "reasoning_effort": agent.get("reasoning_effort"),
            "model_metadata": multi_endpoint_config.get("model") or {},
            "model_endpoint_config": multi_endpoint_config.get("model_endpoint_config"),
        }
        return result

    if can_use_agent_endpoints and (
        user_apim_enabled or any(agent.get(field) for field in (
            "azure_openai_gpt_endpoint", "azure_openai_gpt_key",
        ))
    ):
        endpoint, key, deployment, api_version = get_user_apim() if user_apim_enabled else get_user_gpt()
        if not all_filled(endpoint, key, deployment, api_version):
            raise AgentCredentialReentryRequired(
                incomplete=True, agent_id=(stored_agent or {}).get("id"),
                scope="group" if is_group_agent else "global" if is_global_agent else "user",
                owner_id=get_group_scope_id() if is_group_agent else (
                    "global" if is_global_agent else
                    execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
                ),
            )
        return {
            "endpoint": endpoint, "key": key, "deployment": deployment,
            "api_version": api_version, "token_provider": None,
            "instructions": agent.get("instructions", ""),
            "actions_to_load": agent.get("actions_to_load", []),
            "additional_settings": agent.get("additional_settings", {}),
            "name": agent.get("name"), "display_name": agent.get("display_name", agent.get("name")),
            "description": agent.get("description", ""), "id": agent.get("id", ""),
            "default_agent": agent.get("default_agent", False),
            "is_global": is_global_agent, "is_group": is_group_agent,
            "group_id": agent.get("group_id"), "group_name": agent.get("group_name"),
            "enable_agent_gpt_apim": user_apim_enabled,
            "max_completion_tokens": agent.get("max_completion_tokens", -1),
            "agent_type": agent_type, "other_settings": other_settings,
        }

    # No custom connection can borrow credentials or a token provider from this branch.
    g_apim = get_global_apim() if global_apim_enabled else (None, None, None, None)
    g_gpt = get_global_gpt() if not global_apim_enabled else (None, None, None, None)
    endpoint, key, deployment, api_version = g_apim if global_apim_enabled else g_gpt
    if can_use_agent_endpoints and not global_apim_enabled:
        deployment = agent.get("azure_openai_gpt_deployment") or deployment
        api_version = agent.get("azure_openai_gpt_api_version") or api_version

    token_provider = resolve_global_gpt_token_provider(key)

    result = {
        "endpoint": endpoint,
        "key": key,
        "deployment": deployment,
        "api_version": api_version,
        "instructions": agent.get("instructions", ""),
        "actions_to_load": agent.get("actions_to_load", []),
        "additional_settings": agent.get("additional_settings", {}),
        "name": agent.get("name"),
        "display_name": agent.get("display_name", agent.get("name")),
        "description": agent.get("description", ""),
        "id": agent.get("id", ""),
        "default_agent": agent.get("default_agent", False),  # [Deprecated, use 'selected_agent' or 'global_selected_agent' in agent config]
        "is_global": agent.get("is_global", False),  # Ensure we have this field
        "is_group": agent.get("is_group", False),
        "group_id": agent.get("group_id"),
        "group_name": agent.get("group_name"),
        "enable_agent_gpt_apim": agent.get("enable_agent_gpt_apim", False),  # Use this to check if APIM is enabled for the agent
        "max_completion_tokens": agent.get("max_completion_tokens", -1),  # -1 meant use model default determined by the service, 35-trubo is 4096, 4o is 16384, 4.1 is at least 32768
        "agent_type": agent_type or "local",
        "other_settings": other_settings,
        "token_provider": token_provider,
    }

    print(
        f"[SK_LOADER] Final resolved config for {agent.get('name')}: "
        f"endpoint={bool(endpoint)}, key={bool(key)}, token_provider={bool(token_provider)}, deployment={deployment}"
    )
    return result

def load_time_plugin(kernel: Kernel):
    kernel.add_plugin(
        TimePlugin(),
        plugin_name="time",
        description="Provides time-related functions."
    )

def load_http_plugin(kernel: Kernel):
    smart_plugin = SmartHttpPlugin(max_content_size=75000, extract_text_only=True)
    kernel.add_plugin(
        smart_plugin,
        plugin_name="http",
        description="Provides HTTP request functions with intelligent content size management for web scraping."
    )
    log_event("[SK_LOADER] Loaded Smart HTTP plugin with content size limits.", level=logging.INFO)

def load_wait_plugin(kernel: Kernel):
    kernel.add_plugin(
        WaitPlugin(),
        plugin_name="wait",
        description="Provides wait functions for delaying execution."
    )

def load_math_plugin(kernel: Kernel):
    kernel.add_plugin(
        MathPlugin(),
        plugin_name="math",
        description="Provides mathematical calculation functions."
    )

def load_text_plugin(kernel: Kernel):
    kernel.add_plugin(
        TextPlugin(),
        plugin_name="text",
        description="Provides text manipulation functions."
    )

def load_fact_memory_plugin(kernel: Kernel):
    kernel.add_plugin(
        FactMemoryPlugin(),
        plugin_name="fact_memory",
        description="Provides functions for managing persistent facts."
    )

def load_document_search_plugin(kernel: Kernel):
    kernel.add_plugin(
        DocumentSearchPlugin(),
        plugin_name="document_search",
        description="Provides hybrid document search, exhaustive chunk retrieval, and hierarchical document summarization."
    )

def load_embedding_model_plugin(kernel: Kernel, settings):
    try:
        resolve_embedding_profile(settings)
    except AIConnectionError as exc:
        log_event("[SK_LOADER] Embedding action is unavailable", extra={"code": exc.code})
        return
    kernel.add_plugin(
        EmbeddingModelPlugin(),
        plugin_name="embedding_model",
        description="Provides text embedding functions using the configured embedding model."
    )

def load_tabular_processing_plugin(kernel: Kernel):
    kernel.add_plugin(
        TabularProcessingPlugin(),
        plugin_name="tabular_processing",
        description="Provides data analysis on tabular files (CSV, XLSX) stored in blob storage. Can list files, describe schemas, aggregate columns, filter rows, run queries, and perform group-by operations."
    )

def _kernel_has_plugin(kernel: Kernel, plugin_name: str) -> bool:
    try:
        return plugin_name in kernel.plugins
    except Exception:
        return False

def load_chart_plugin(kernel: Kernel):
    if _kernel_has_plugin(kernel, CORE_CHART_PLUGIN_NAME):
        return False

    kernel.add_plugin(
        ChartPlugin(),
        plugin_name=CORE_CHART_PLUGIN_NAME,
        description="Provides validated inline Chart.js visualizations for conversation responses."
    )
    return True

def load_core_plugins_only(kernel: Kernel, settings):
    """Load only core plugins for model-only conversations without agents."""
    debug_print(f"[SK_LOADER] Loading core plugins only for model-only mode...")
    log_event("[SK_LOADER] Loading core plugins only for model-only mode...", level=logging.INFO)
    
    if settings.get('enable_time_plugin', True):
        load_time_plugin(kernel)
        log_event("[SK_LOADER] Loaded Time plugin.", level=logging.INFO)

    if settings.get('enable_fact_memory_plugin', True):
        load_fact_memory_plugin(kernel)
        log_event("[SK_LOADER] Loaded Fact Memory plugin.", level=logging.INFO)

    try:
        load_document_search_plugin(kernel)
        log_event("[SK_LOADER] Loaded Document Search plugin.", level=logging.INFO)
    except Exception as e:
        log_event(f"[SK_LOADER] Failed to load Document Search plugin: {e}", level=logging.WARNING)

    if settings.get('enable_math_plugin', True):
        load_math_plugin(kernel)
        log_event("[SK_LOADER] Loaded Math plugin.", level=logging.INFO)

    if settings.get('enable_text_plugin', True):
        load_text_plugin(kernel)
        log_event("[SK_LOADER] Loaded Text plugin.", level=logging.INFO)

    if is_tabular_processing_enabled(settings):
        load_tabular_processing_plugin(kernel)
        log_event("[SK_LOADER] Loaded Tabular Processing plugin.", level=logging.INFO)

    try:
        if load_chart_plugin(kernel):
            log_event("[SK_LOADER] Loaded Conversation Charts plugin.", level=logging.INFO)
    except Exception as e:
        log_event(f"[SK_LOADER] Failed to load Conversation Charts plugin: {e}", level=logging.WARNING)

# =================== Semantic Kernel Initialization ===================
def load_agent_core_plugins(kernel: Kernel, settings, *, invocation_capture=None, construction_profile="agent-core"):
    """Rebuild an entrypoint's existing tool surface, not the agent's storage scope."""
    active = current_agent_execution()
    capture = invocation_capture if invocation_capture is not None else (
        active.invocation_capture if active is not None else None
    )
    if capture is not None:
        # Implicit search/embedding/core tools have no complete prepared-manifest proof.
        require_invocation_capture(capture).refuse()
    if construction_profile == "per-user":
        load_per_user_core_plugins(kernel, settings)
    elif construction_profile == "global":
        load_plugins_for_kernel(kernel, get_global_actions(return_type=SecretReturnType.NAME), settings, mode_label="global")
    elif construction_profile == "agent-core":
        load_plugins_for_kernel(kernel, [], settings, mode_label="agent-core")
    else:
        raise ValueError("Unsupported agent construction profile.")


def load_per_user_core_plugins(kernel, settings):
    """Keep workspace-chat defaults identical before and after a credential pause."""
    for key, loader, label in (
        ("enable_time_plugin", load_time_plugin, "Time"),
        ("enable_fact_memory_plugin", load_fact_memory_plugin, "Fact Memory"),
        ("enable_math_plugin", load_math_plugin, "Math"),
        ("enable_text_plugin", load_text_plugin, "Text"),
        ("enable_http_plugin", load_http_plugin, "HTTP"),
        ("enable_wait_plugin", load_wait_plugin, "Wait"),
    ):
        if settings.get(key, True):
            loader(kernel)
            log_event(f"[SK_LOADER] Loaded {label} plugin.", level=logging.INFO)
    if settings.get("enable_default_embedding_model_plugin", True):
        load_embedding_model_plugin(kernel, settings)
        log_event("[SK_LOADER] Loaded Default Embedding Model plugin.", level=logging.INFO)
    if is_tabular_processing_enabled(settings):
        load_tabular_processing_plugin(kernel)
        log_event("[SK_LOADER] Loaded Tabular Processing plugin.", level=logging.INFO)
    try:
        if load_chart_plugin(kernel):
            log_event("[SK_LOADER] Loaded Conversation Charts plugin.", level=logging.INFO)
    except Exception as error:
        log_event("[SK_LOADER] Failed to load Conversation Charts plugin.",
                  extra={"error_type": type(error).__name__}, level=logging.WARNING)


def initialize_selected_global_agent(agent, settings, user_id):
    """Never apply an actor's temporary exclusions to a shared cached kernel."""
    kernel = Kernel()
    load_agent_core_plugins(kernel, settings)
    kernel, agents = load_single_agent_for_kernel(
        kernel, agent, settings, g, mode_label="global", execution_user_id=user_id,
        construction_profile="global",
    )
    g.kernel, g.kernel_agents = kernel, agents


def initialize_semantic_kernel(user_id: str=None, redis_client=None):
    debug_print(f"[SK_LOADER] Initializing Semantic Kernel and plugins...")
    log_event(
        "[SK_LOADER] Initializing Semantic Kernel and plugins...",
        level=logging.INFO
    )
    kernel, kernel_agents = Kernel(), None
    if not kernel:
        log_event(
            "[SK_LOADER] Failed to initialize Semantic Kernel.",
            level=logging.ERROR,
            exceptionTraceback=True
        )
    log_event(
        "[SK_LOADER] Starting to load Semantic Kernel Agent and Plugins",
        level=logging.INFO
    )
    settings = app_settings_cache.get_settings_cache()
    log_event(f"[SK_LOADER] Settings check - per_user_semantic_kernel: {settings.get('per_user_semantic_kernel', False)}, user_id: {user_id}", level=logging.INFO)
    
    if settings.get('per_user_semantic_kernel', False) and user_id is not None:
        debug_print(f"[SK_LOADER] Using per-user semantic kernel mode")
        log_event("[SK_LOADER] Using per-user semantic kernel mode", level=logging.INFO)
        kernel, kernel_agents = load_user_semantic_kernel(kernel, settings, user_id=user_id, redis_client=redis_client)
        g.kernel = kernel
        g.kernel_agents = kernel_agents
        print(f"[SK_LOADER] Per-user mode - stored g.kernel_agents: {type(kernel_agents)} with {len(kernel_agents) if kernel_agents else 0} agents")
        log_event(f"[SK_LOADER] Per-user mode - stored g.kernel_agents: {type(kernel_agents)} with {len(kernel_agents) if kernel_agents else 0} agents", level=logging.INFO)
    else:
        debug_print(f"[SK_LOADER] Using global semantic kernel mode")
        log_event("[SK_LOADER] Using global semantic kernel mode", level=logging.INFO)
        kernel, kernel_agents = load_semantic_kernel(kernel, settings)
        builtins.kernel = kernel
        builtins.kernel_agents = kernel_agents
        print(f"[SK_LOADER] Global mode - stored builtins.kernel_agents: {type(kernel_agents)} with {len(kernel_agents) if kernel_agents else 0} agents")
        log_event(f"[SK_LOADER] Global mode - stored builtins.kernel_agents: {type(kernel_agents)} with {len(kernel_agents) if kernel_agents else 0} agents", level=logging.INFO)
        
    if kernel and not kernel_agents:
        debug_print(f"[SK_LOADER] No agents loaded - proceeding in model-only mode")
        log_event(
            "[SK_LOADER] No agents loaded - proceeding in model-only mode",
            level=logging.INFO
        )
    elif kernel_agents:
        agent_names = []
        if isinstance(kernel_agents, dict):
            agent_names = list(kernel_agents.keys())
        else:
            agent_names = [getattr(agent, 'name', 'unnamed') for agent in kernel_agents]
        print(f"[SK_LOADER] Successfully loaded {len(kernel_agents)} agents: {agent_names}")
        log_event(f"[SK_LOADER] Successfully loaded {len(kernel_agents)} agents: {agent_names}", level=logging.INFO)
    else:
        debug_print(f"[SK_LOADER] No agents loaded - kernel_agents is None")
        log_event("[SK_LOADER] No agents loaded - kernel_agents is None", level=logging.WARNING)
        
    log_event(
        "[SK_LOADER] Semantic Kernel Agent and Plugins loading completed.",
        extra={
            "kernel": str(kernel),
            "agents": [agent.name for agent in kernel_agents.values()] if kernel_agents else []
        },
        level=logging.INFO
    )
    debug_print(f"[SK_LOADER] Semantic Kernel Agent and Plugins loading completed.")

def _get_governed_personal_plugin_manifests(user_id, return_type=SecretReturnType.NAME):
    try:
        return get_governed_personal_actions(user_id, return_type=return_type)
    except PermissionError as exc:
        debug_print(f"[SK_LOADER] Personal action governance denied plugin load for user {user_id}: {exc}")
        return []


def _get_governed_group_plugin_manifests(user_id, group_id, return_type=SecretReturnType.NAME):
    group_manifests = get_group_actions(group_id, return_type=return_type)
    if not user_id:
        return group_manifests
    return filter_actions_by_action_type_access(user_id, group_manifests, 'governance_group_actions', 'group')


def _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME):
    global_manifests = get_global_actions(return_type=return_type)
    if not user_id:
        return global_manifests
    return filter_governed_global_actions_for_user(user_id, global_manifests)


def _require_captured_agent_plugins(plugin_manifests, plugin_names):
    """Admit only fully described, non-delegating inline OpenAPI bindings."""
    if (
        type(plugin_names) is not list or not plugin_names
        or any(type(name) is not str or not name for name in plugin_names)
        or len(set(plugin_names)) != len(plugin_names)
        or any(
            sum(name in (manifest.get("id"), manifest.get("name")) for manifest in plugin_manifests) != 1
            for name in plugin_names
        )
    ):
        raise OrchestrationInvocationCaptureError()
    for manifest in plugin_manifests:
        origin = get_action_origin(manifest)
        spec = manifest.get("openapi_spec_content")
        if not spec and isinstance(manifest.get("additionalFields"), dict):
            spec = manifest["additionalFields"].get("openapi_spec_content")
        if (
            origin is None or origin.action_id != manifest.get("id")
            or resolve_action_type(manifest) != "openapi"
            or type(spec) is not dict or not spec
            or manifest.get("dependencies")
        ):
            raise OrchestrationInvocationCaptureError()
        pending = [(spec, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > 64:
                raise OrchestrationInvocationCaptureError()
            if isinstance(value, dict):
                reference = value.get("$ref")
                if reference is not None and (
                    type(reference) is not str or not reference.startswith("#/")
                ):
                    raise OrchestrationInvocationCaptureError()
                pending.extend((child, depth + 1) for child in value.values())
            elif isinstance(value, list):
                pending.extend((child, depth + 1) for child in value)


def load_agent_specific_plugins(
    kernel, plugin_names, settings, mode_label="global", user_id=None, group_id=None,
    agent_other_settings=None, allow_agent_actions=False, *, before_plugins_load=None,
):
    """
    Load specific plugins by name for an agent with enhanced logging.
    
    Args:
        kernel: The Semantic Kernel instance
        plugin_names: List of plugin names to load (from agent's actions_to_load)
        mode_label: 'per-user' or 'global' for logging
        user_id: User ID for per-user mode
        group_id: Active group identifier when loading group-scoped plugins
    """
    if not plugin_names:
        debug_print(f"[SK_LOADER] No plugin names provided to load_agent_specific_plugins")
        return []
        
    print(f"[SK_LOADER] Loading {len(plugin_names)} agent-specific plugins: {plugin_names}")
    
    recovery_manifests = []
    try:
        merge_global = settings.get('merge_global_semantic_kernel_with_workspace', False)
        # Create logged plugin loader for enhanced logging
        logged_loader = create_logged_plugin_loader(kernel)
        
        if mode_label == "group":
            if not group_id:
                debug_print(f"[SK_LOADER] Warning: Group mode requested without group_id. Skipping plugin load.")
                all_plugin_manifests = []
            else:
                all_plugin_manifests = _get_governed_group_plugin_manifests(user_id, group_id, return_type=SecretReturnType.NAME)
                debug_print(f"[SK_LOADER] Retrieved {len(all_plugin_manifests)} group plugin manifests for group {group_id}")
                if merge_global:
                    global_plugins = _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
                    all_plugin_manifests.extend(global_plugins)
                    debug_print(f"[SK_LOADER] Merged global plugins for group mode. Total manifests: {len(all_plugin_manifests)}")
        elif mode_label == "per-user":
            if user_id:
                all_plugin_manifests = _get_governed_personal_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
                if merge_global:
                    global_plugins = _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
                    for global_manifest in global_plugins:
                        all_plugin_manifests.append(global_manifest)
                debug_print(f"[SK_LOADER] Retrieved {len(all_plugin_manifests)} personal plugin manifests for user {user_id}")
            else:
                debug_print(f"[SK_LOADER] Warning: No user_id provided for per-user plugin loading")
                all_plugin_manifests = []
        else:
            # Global mode - get from global actions container
            all_plugin_manifests = _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
            print(f"[SK_LOADER] Retrieved {len(all_plugin_manifests)} global plugin manifests")
            
        # Filter manifests to only include requested plugins
        # Check both 'name' and 'id' fields to support both UUID and name references
        plugin_manifests = [
            p for p in all_plugin_manifests 
            if (p.get('type') != 'agent' or allow_agent_actions)
            and (p.get('id') in plugin_names or (p.get('type') != 'agent' and p.get('name') in plugin_names))
        ]

        plugin_manifests = _apply_agent_plugin_runtime_overlays(
            plugin_manifests,
            agent_other_settings=agent_other_settings,
            group_id=group_id,
            preflight=False,
        )
        recovery_manifests = [copy_action_manifest(manifest) for manifest in plugin_manifests]
        missing = [
            reference for reference in plugin_names
            if not any(reference in (manifest.get("id"), manifest.get("name")) for manifest in plugin_manifests)
        ]
        for reference in missing:
            recovery_manifests.append({
                "id": reference, "type": "unavailable", "name": "Unavailable assigned action",
            })
        # Only ordinary chat may consume a one-shot user decision. Captured and
        # unattended executions must retain their complete authorized action set.
        if before_plugins_load is None and current_agent_execution() is None and has_request_context() and (
            getattr(g, "action_health_probe", False)
            or request.path in {"/api/chat", "/api/chat/stream", "/api/chat/action-health"}
        ):
            from functions_action_recovery import apply_action_recovery

            permitted = apply_action_recovery(recovery_manifests)
            permitted_keys = {action_binding_key(manifest) for manifest in permitted}
            plugin_manifests = [
                manifest for manifest in plugin_manifests if action_binding_key(manifest) in permitted_keys
            ]
            missing = [
                manifest for manifest in permitted if manifest.get("type") == "unavailable"
            ]
        else:
            missing = [manifest for manifest in recovery_manifests if manifest.get("type") == "unavailable"]
        plugin_manifests = _preflight_m365_plugin_manifests(plugin_manifests)

        debug_print(f"[SK_LOADER] Filtered to {len(plugin_manifests)} plugin manifests after matching names/IDs")
        debug_print(f"[SK_LOADER] Plugin names to load: {[manifest.get('name') for manifest in plugin_manifests]}")

        if before_plugins_load is not None:
            _require_captured_agent_plugins(plugin_manifests, plugin_names)
            plugin_manifests = [prepare_action_plugin_manifest(manifest, settings) for manifest in plugin_manifests]
            before_plugins_load(plugin_manifests)
        else:
            plugin_manifests = _prepare_plugin_manifests_for_runtime(plugin_manifests, settings)
        
        if not plugin_manifests:
            if missing:
                raise ActionLoadRequired(recovery_manifests, [action_binding_key(manifest) for manifest in missing])
            print(f"[SK_LOADER] Warning: No plugin manifests found for names/IDs: {plugin_names}")
            print(f"[SK_LOADER] Available plugin names: {[p.get('name') for p in all_plugin_manifests]}")
            print(f"[SK_LOADER] Available plugin IDs: {[p.get('id') for p in all_plugin_manifests]}")
            return []
            
        print(f"[SK_LOADER] Found {len(plugin_manifests)} plugin manifests to load")
        
        # Use logged plugin loader for enhanced logging
        print(f"[SK_LOADER] Using logged plugin loader for enhanced logging")
        results = logged_loader.load_multiple_plugins(plugin_manifests, user_id)
        
        successful_count = sum(1 for success in results.values() if success)
        total_count = len(results)
        if before_plugins_load is not None and (
            set(results) != {runtime_plugin_name(kernel, manifest) for manifest in plugin_manifests}
            or not all(results.values())
        ):
            raise OrchestrationInvocationCaptureError()
        
        print(f"[SK_LOADER] Logged plugin loader results: {successful_count}/{total_count} successful")
        if results:
            for plugin_name, success in results.items():
                print(f"[SK_LOADER] Plugin {plugin_name}: {'SUCCESS' if success else 'FAILED'}")
        
        log_event(
            f"[SK_LOADER] Agent-specific plugins loaded: {successful_count}/{total_count} with enhanced logging [{mode_label}]",
            extra={
                "mode": mode_label,
                "user_id": user_id,
                "requested_plugins": plugin_names,
                "successful_plugins": [name for name, success in results.items() if success],
                "failed_plugins": [name for name, success in results.items() if not success],
                "total_plugins": total_count
            },
            level=logging.INFO
        )
        
        failures = [action_binding_key(manifest) for manifest in missing] + [
            action_binding_key(manifest) for manifest in plugin_manifests
            if not results.get(runtime_plugin_name(kernel, manifest), False)
        ]
        if failures and before_plugins_load is None:
            failed_manifests = [
                manifest for manifest in plugin_manifests if action_binding_key(manifest) in failures
            ]
            _load_agent_plugins_original_method(kernel, failed_manifests, mode_label)
            failures = [action_binding_key(manifest) for manifest in missing] + [
                action_binding_key(manifest) for manifest in failed_manifests
                if runtime_plugin_name(kernel, manifest) not in kernel.plugins
                or not kernel.plugins[runtime_plugin_name(kernel, manifest)].functions
            ]
        if failures:
            if has_request_context():
                failures = sorted(set(failures) | set(getattr(g, "action_recovery_excluded_keys", ())))
            raise ActionLoadRequired(recovery_manifests, failures)
        return plugin_manifests
        
    except (AgentCredentialReentryRequired, ActionLoadRequired, ActionRecoveryError, ActionCredentialsRequired, M365PolicyError, ImportError, PermissionError):
        raise
    except Exception as e:
        if before_plugins_load is not None:
            raise
        log_event(
            f"[SK_LOADER][Error] Error in agent-specific plugin loading: {e}",
            extra={"error": str(e), "mode": mode_label, "user_id": user_id, "plugin_names": plugin_names},
            level=logging.ERROR,
            exceptionTraceback=True
        )
        print(f"[SK_LOADER][Error] Error in agent-specific plugin loading: {e}")
        if not recovery_manifests:
            raise
        plugin_manifests = _preflight_m365_plugin_manifests(plugin_manifests)
        _load_agent_plugins_original_method(kernel, plugin_manifests, mode_label)
        failures = [
            action_binding_key(manifest) for manifest in recovery_manifests
            if runtime_plugin_name(kernel, manifest) not in kernel.plugins
            or not kernel.plugins[runtime_plugin_name(kernel, manifest)].functions
        ]
        if failures:
            raise ActionLoadRequired(recovery_manifests, failures) from e
        return plugin_manifests


def _preflight_m365_plugin_manifests(plugin_manifests):
    if (
        m365_execution.get_m365_execution_context() is None
        or not any(manifest.get('type') in (*M365_PLUGIN_TYPES, MSGRAPH_PLUGIN_TYPE) for manifest in plugin_manifests)
    ):
        return plugin_manifests
    try:
        permitted = m365_execution.preflight_m365_manifests(plugin_manifests)
        if not isinstance(permitted, list) or any(not isinstance(manifest, dict) for manifest in permitted):
            raise TypeError("Microsoft 365 preflight must return effective manifests.")
        return permitted
    except (AgentCredentialReentryRequired, M365PolicyError):
        raise
    except (AttributeError, TypeError, ValueError, RuntimeError, LookupError, PermissionError, AzureError) as exc:
        log_event(
            "[SK_LOADER] Microsoft 365 authorization preflight is unavailable.",
            extra={"error_type": type(exc).__name__},
            level=logging.ERROR,
        )
        raise M365PolicyError(
            "m365_preflight_unavailable",
            "Microsoft 365 authorization could not be verified. No source access has been allowed.",
        ) from exc


def prepare_action_plugin_manifest(manifest, settings):
    """Prepare one already-authorized action without loading agents or core plugins."""
    if manifest.get('type') == 'agent':
        raise PermissionError('Call agent actions require agent delegation.')
    prepared_manifests = _apply_agent_plugin_runtime_overlays(
        [deepcopy(manifest)], group_id=manifest.get('group_id'),
    )
    if len(prepared_manifests) != 1:
        raise PermissionError('The selected action is not available for this execution.')
    prepared = prepared_manifests[0]
    if settings.get('enable_key_vault_secret_storage') and settings.get('key_vault_name'):
        prepared = resolve_key_vault_secrets_in_plugins(prepared, settings)
    return hydrate_workspace_identity_in_plugin(prepared)


def _apply_agent_plugin_runtime_overlays(plugin_manifests, agent_other_settings=None, group_id=None, *, preflight=True):
    action_capabilities = {}
    if isinstance(agent_other_settings, dict):
        raw_action_capabilities = agent_other_settings.get('action_capabilities')
        if isinstance(raw_action_capabilities, dict):
            action_capabilities = raw_action_capabilities

    overlaid_manifests = []
    for manifest in plugin_manifests or []:
        manifest_copy = copy_action_manifest(manifest)
        if group_id and manifest_copy.get('type') != 'agent' and not manifest_copy.get('group_id'):
            manifest_copy['default_group_id'] = group_id

        if manifest_copy.get('type') == SIMPLECHAT_PLUGIN_TYPE:
            action_defaults = manifest_copy.get('simplechat_capabilities')
            if action_defaults is None:
                additional_fields = manifest_copy.get('additionalFields')
                if isinstance(additional_fields, dict):
                    action_defaults = additional_fields.get('simplechat_capabilities')

            capabilities = resolve_simplechat_action_capabilities(
                action_capabilities,
                action_defaults=action_defaults,
                action_id=manifest_copy.get('id'),
                action_name=manifest_copy.get('name'),
            )
            manifest_copy['simplechat_capabilities'] = capabilities
            manifest_copy['enabled_functions'] = get_simplechat_enabled_function_names(capabilities)

        if manifest_copy.get('type') == CHART_PLUGIN_TYPE:
            action_defaults = manifest_copy.get('chart_capabilities')
            if action_defaults is None:
                additional_fields = manifest_copy.get('additionalFields')
                if isinstance(additional_fields, dict):
                    action_defaults = additional_fields.get('chart_capabilities')

            capabilities = resolve_chart_action_capabilities(
                action_capability_map=action_capabilities,
                default_capabilities=action_defaults,
                action_id=manifest_copy.get('id'),
                action_name=manifest_copy.get('name'),
            )
            manifest_copy['chart_capabilities'] = capabilities
            manifest_copy['enabled_chart_types'] = get_enabled_chart_type_keys(capabilities)

        if manifest_copy.get('type') == MSGRAPH_PLUGIN_TYPE:
            additional_fields = manifest_copy.get('additionalFields')
            action_defaults = additional_fields.get('msgraph_capabilities') if isinstance(additional_fields, dict) else None
            runtime_limits = manifest_copy.get('msgraph_capabilities')
            if action_defaults is None:
                action_defaults = runtime_limits

            capabilities = resolve_msgraph_action_capabilities(
                action_capabilities,
                action_defaults=action_defaults,
                action_id=manifest_copy.get('id'),
                action_name=manifest_copy.get('name'),
            )
            source_capabilities = resolve_msgraph_action_capabilities({}, action_defaults=action_defaults)
            if runtime_limits is not None:
                runtime_capabilities = resolve_msgraph_action_capabilities({}, action_defaults=runtime_limits)
                source_capabilities = {
                    key: enabled and runtime_capabilities.get(key, False)
                    for key, enabled in source_capabilities.items()
                }
            explicit_functions = manifest_copy.get('enabled_functions')
            capabilities = {
                key: bool(value and source_capabilities.get(key))
                and (explicit_functions is None or key in explicit_functions)
                for key, value in capabilities.items()
            }
            manifest_copy['msgraph_capabilities'] = capabilities
            manifest_copy['enabled_functions'] = get_msgraph_enabled_function_names(capabilities)

        if manifest_copy.get('type') in M365_PLUGIN_TYPES:
            action_type = manifest_copy['type']
            additional_fields = manifest_copy.get('additionalFields') or {}
            if not isinstance(additional_fields, dict):
                raise ValueError("Microsoft 365 additionalFields must be an object.")
            agent_limits = None
            for key in (manifest_copy.get('id'), manifest_copy.get('name')):
                if key and key in action_capabilities:
                    agent_limits = action_capabilities[key]
                    break
            action_defaults = additional_fields.get('m365_capabilities')
            runtime_limits = manifest_copy.get('m365_capabilities')
            if action_defaults is None:
                action_defaults = runtime_limits
            enabled = get_m365_enabled_function_names(
                action_type,
                action_defaults,
                enabled_functions=manifest_copy.get('enabled_functions'),
                agent_capabilities=agent_limits,
            )
            if runtime_limits is not None:
                enabled = get_m365_enabled_function_names(
                    action_type, action_defaults,
                    enabled_functions=enabled, agent_capabilities=runtime_limits,
                )
            manifest_copy['m365_capabilities'] = {
                key: key in enabled for key in get_m365_default_capabilities(action_type)
            }
            manifest_copy['enabled_functions'] = enabled

        if manifest_copy.get('type') == BLOB_STORAGE_PLUGIN_TYPE:
            action_defaults = manifest_copy.get('blob_storage_capabilities')
            if action_defaults is None:
                additional_fields = manifest_copy.get('additionalFields')
                if isinstance(additional_fields, dict):
                    action_defaults = additional_fields.get('blob_storage_capabilities')

            capabilities = resolve_blob_storage_action_capabilities(
                action_capabilities,
                action_defaults=action_defaults,
                action_id=manifest_copy.get('id'),
                action_name=manifest_copy.get('name'),
            )
            manifest_copy['blob_storage_capabilities'] = capabilities
            manifest_copy['enabled_functions'] = get_blob_storage_enabled_function_names(capabilities)

        overlaid_manifests.append(manifest_copy)

    return _preflight_m365_plugin_manifests(overlaid_manifests) if preflight else overlaid_manifests


def _load_agent_plugins_original_method(kernel, plugin_manifests, mode_label="global"):
    """
    Original agent plugin loading method as fallback.
    """
    plugin_manifests = _apply_agent_plugin_runtime_overlays(plugin_manifests)
    runtime_plugin_names(kernel, plugin_manifests)
    try:
        # Load the filtered plugins using original method
        discovered_plugins = discover_plugins()
        
        for manifest in plugin_manifests:
            if manifest.get("_simplechat_load_failure"):
                continue
            try:
                plugin_type = resolve_action_type(manifest)
            except ValueError:
                log_event("[SK_LOADER] Skipping action with an invalid type.", level=logging.WARNING)
                continue
            if get_action_execution_status(manifest):
                _log_unavailable_mcp_action(manifest)
                continue
            name = manifest.get('name')
            description = manifest.get('description', '')
            
            # Normalize for matching
            def normalize(s):
                return s.replace('_', '').replace('-', '').replace('plugin', '').lower() if s else ''
            normalized_type = normalize(plugin_type)
            
            matched_class = McpPluginFactory if plugin_type == MCP_PLUGIN_TYPE else None
            for class_name, cls in discovered_plugins.items():
                if resolve_action_type({"type": cls.__name__}) == MCP_PLUGIN_TYPE and plugin_type != MCP_PLUGIN_TYPE:
                    continue
                normalized_class = normalize(class_name)
                if normalized_type == normalized_class or normalized_type in normalized_class:
                    matched_class = cls
                    break
                    
            if matched_class:
                try:
                    # Special handling for OpenAPI plugins
                    if normalized_type == normalize('openapi') or 'openapi' in normalized_type:
                        plugin = OpenApiPluginFactory.create_from_config(manifest)
                        print(f"[SK_LOADER] Created OpenAPI plugin: {name}")
                    elif plugin_type in {DATABRICKS_PLUGIN_TYPE, DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE}:
                        plugin = DatabricksPluginFactory.create_from_config(manifest)
                        print(f"[SK_LOADER] Created Databricks plugin: {name}")
                    elif plugin_type == SNOWFLAKE_PLUGIN_TYPE:
                        plugin = SnowflakePluginFactory.create_from_config(manifest)
                        print(f"[SK_LOADER] Created Snowflake plugin: {name}")
                    elif plugin_type == TABLEAU_PLUGIN_TYPE:
                        plugin = TableauPluginFactory.create_from_config(manifest)
                        print(f"[SK_LOADER] Created Tableau plugin: {name}")
                    elif plugin_type == YAMCS_PLUGIN_TYPE:
                        plugin = YamcsPluginFactory.create_from_config(manifest)
                    elif plugin_type == MICROSOFT_DECISION_PLUGIN_TYPE:
                        plugin = MicrosoftDecisionPluginFactory.create_from_config(manifest)
                    elif plugin_type == MCP_PLUGIN_TYPE:
                        origin = get_action_origin(manifest)
                        if origin is None:
                            raise McpDestinationPolicyError("MCP execution requires a trusted action origin.")
                        plugin = McpPluginFactory.create_from_config(manifest, origin=origin)
                        print(f"[SK_LOADER] Created MCP plugin: {name}")
                    else:
                        # Standard plugin instantiation
                        
                        plugin_instance, instantiation_errors = PluginHealthChecker.create_plugin_safely(
                            matched_class, manifest, name
                        )
                        
                        if plugin_instance is None:
                            raise Exception(f"Plugin creation failed: {'; '.join(instantiation_errors)}")
                            
                        plugin = plugin_instance
                    
                    register_action_plugin(kernel, plugin, manifest)
                    
                    print(f"[SK_LOADER] Successfully loaded agent plugin: {name} (type: {plugin_type})")
                    log_event(f"[SK_LOADER] Successfully loaded agent plugin: {name} (type: {plugin_type}) [{mode_label}]",
                            {"plugin_name": name, "plugin_type": plugin_type}, level=logging.INFO)
                            
                except (ActionCredentialsRequired, M365PolicyError):
                    raise
                except Exception as e:
                    print(f"[SK_LOADER] Failed to load agent plugin {name}: {e}")
                    log_event(f"[SK_LOADER] Failed to load agent plugin: {name}: {e}",
                            {"plugin_name": name, "plugin_type": plugin_type, "error": str(e)}, 
                            level=logging.ERROR, exceptionTraceback=True)
            else:
                print(f"[SK_LOADER] No matching plugin class found for: {name} (type: {plugin_type})")
                log_event(f"[SK_LOADER] No matching plugin class found for: {name} (type: {plugin_type})",
                        {"plugin_name": name, "plugin_type": plugin_type}, level=logging.WARNING)
                        
    except (ActionCredentialsRequired, M365PolicyError):
        raise
    except Exception as e:
        print(f"[SK_LOADER] Error loading agent-specific plugins: {e}")
        log_event(f"[SK_LOADER] Error loading agent-specific plugins: {e}", level=logging.ERROR, exceptionTraceback=True)

def _agent_context_text(value, limit=2000):
    """Return bounded, single-line action metadata suitable for agent instructions."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit].strip()


def _agent_context_schema_summary(schema, label):
    """Summarize an existing JSON object schema without copying values or examples."""
    if not isinstance(schema, dict):
        return ""
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        return ""
    required = set(schema.get("required") if isinstance(schema.get("required"), list) else [])
    fields = []
    for field_name, field_schema in list(properties.items())[:12]:
        if not isinstance(field_name, str) or not field_name.strip():
            continue
        field_type = field_schema.get("type") if isinstance(field_schema, dict) else None
        type_label = str(field_type).strip() if isinstance(field_type, str) and field_type.strip() else "value"
        fields.append(f"{field_name}{' (required)' if field_name in required else ''}: {type_label}")
    return f"{label}: " + "; ".join(fields) if fields else ""


def _agent_context_tool_lines(manifest):
    """Return safe cached MCP tool metadata for an already loaded action."""
    additional_fields = manifest.get("additionalFields")
    if not isinstance(additional_fields, dict):
        return []
    raw_tools = additional_fields.get("mcp_tools")
    if not isinstance(raw_tools, list):
        return []
    allowed_names = additional_fields.get("allowed_tool_names")
    allowed = {str(name).strip() for name in allowed_names if isinstance(name, str) and name.strip()} if isinstance(allowed_names, list) else set()
    tool_lines = []
    for tool in raw_tools[:20]:
        if not isinstance(tool, dict):
            continue
        name = _agent_context_text(tool.get("function_name") or tool.get("original_name"), 200)
        original_name = _agent_context_text(tool.get("original_name"), 200)
        if not name or (allowed and name not in allowed and original_name not in allowed):
            continue
        description = _agent_context_text(tool.get("description"))
        details = [f"Tool **{name}**" + (f": {description}" if description else "")]
        input_summary = _agent_context_schema_summary(tool.get("input_schema"), "Inputs")
        output_summary = _agent_context_schema_summary(tool.get("output_schema"), "Output")
        details.extend(summary for summary in (input_summary, output_summary) if summary)
        tool_lines.append("; ".join(details))
    return tool_lines


def _agent_context_openapi_lines(manifest):
    """Return safe summaries of enabled OpenAPI operations and their declared schemas."""
    additional_fields = manifest.get("additionalFields")
    additional_fields = additional_fields if isinstance(additional_fields, dict) else {}
    specification = manifest.get("openapi_spec_content") or additional_fields.get("openapi_spec_content")
    if not isinstance(specification, dict) or additional_fields.get("openapi_operations_disabled_all") is True:
        return []
    paths = specification.get("paths")
    if not isinstance(paths, dict):
        return []
    allowed_operations = additional_fields.get("allowed_operations")
    allowed = {str(name).strip() for name in allowed_operations if isinstance(name, str) and name.strip()} if isinstance(allowed_operations, list) else set()
    http_methods = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    operation_lines = []
    for path, path_item in list(paths.items())[:50]:
        if not isinstance(path, str) or not isinstance(path_item, dict):
            continue
        for method, operation in path_item.items():
            if method.lower() not in http_methods or not isinstance(operation, dict):
                continue
            fallback_name = f"{method.lower()}_{path.replace('/', '_').replace('{', '').replace('}', '')}"
            name = _agent_context_text(operation.get("operationId") or fallback_name, 200)
            if not name or (allowed and name not in allowed):
                continue
            description = _agent_context_text(operation.get("summary") or operation.get("description"))
            details = [f"Operation **{name}**" + (f": {description}" if description else "")]
            parameters = []
            for parameter in [*(path_item.get("parameters") or []), *(operation.get("parameters") or [])]:
                if not isinstance(parameter, dict):
                    continue
                parameter_name = _agent_context_text(parameter.get("name"), 200)
                if not parameter_name:
                    continue
                parameter_schema = parameter.get("schema") if isinstance(parameter.get("schema"), dict) else {}
                parameter_type = _agent_context_text(parameter_schema.get("type"), 50) or "value"
                location = _agent_context_text(parameter.get("in"), 50)
                required = "required, " if parameter.get("required") is True else ""
                parameters.append(f"{parameter_name} ({required}{location + ', ' if location else ''}{parameter_type})")
            if parameters:
                details.append("Inputs: " + "; ".join(parameters[:12]))
            responses = operation.get("responses")
            if isinstance(responses, dict) and responses:
                status_codes = [str(code) for code in list(responses)[:8]]
                details.append("Output: HTTP " + ", ".join(status_codes))
            operation_lines.append("; ".join(details))
            if len(operation_lines) >= 20:
                return operation_lines
    return operation_lines


def _build_loaded_action_context(plugin_manifests) -> str:
    """Build agent-facing selection context from actions loaded for this request."""
    action_lines = []

    for manifest in plugin_manifests or []:
        if not isinstance(manifest, dict):
            continue
        name = _agent_context_text(manifest.get("name"), 200)
        description = _agent_context_text(manifest.get("description"))
        if not name or not description:
            continue

        details = [f"- **{name}**: {description}"]
        author_context = manifest.get("agent_context")
        if isinstance(author_context, dict):
            for key, label in (
                ("purpose", "Purpose"),
                ("when_to_use", "Use when"),
                ("when_to_avoid", "Avoid when"),
                ("side_effects", "Side effects"),
                ("example", "Example"),
            ):
                value = _agent_context_text(author_context.get(key))
                if value:
                    details.append(f"  - {label}: {value}")
            prerequisites = author_context.get("prerequisites")
            if isinstance(prerequisites, list):
                values = [_agent_context_text(value, 500) for value in prerequisites[:20]]
                values = [value for value in values if value]
                if values:
                    details.append(f"  - Prerequisites: {'; '.join(values)}")

        input_summary = _agent_context_schema_summary(manifest.get("input_schema"), "Inputs")
        output_summary = _agent_context_schema_summary(manifest.get("output_schema"), "Output")
        details.extend(f"  - {summary}" for summary in (input_summary, output_summary) if summary)
        details.extend(f"  - {tool_line}" for tool_line in _agent_context_tool_lines(manifest))
        details.extend(f"  - {operation_line}" for operation_line in _agent_context_openapi_lines(manifest))
        action_lines.append("\n".join(details))

    return "\n".join(action_lines)

def _extract_sql_schema_for_instructions(kernel) -> str:
    """
    Check if any SQL Schema plugins are loaded in the kernel and extract their schema
    information to inject into agent instructions.
    
    Returns a formatted schema summary string, or empty string if no SQL schema plugins found.
    """
    from semantic_kernel_plugins.sql_schema_plugin import SQLSchemaPlugin
    
    schema_parts = []
    
    try:
        # Iterate through all registered plugins in the kernel
        for plugin_name, plugin in kernel.plugins.items():
            # Check if the underlying plugin object is a SQLSchemaPlugin
            # Kernel plugins wrap the original object - we need to check the underlying instance
            plugin_obj = None
            
            # Try to access the underlying plugin instance
            if isinstance(plugin, SQLSchemaPlugin):
                plugin_obj = plugin
            elif hasattr(plugin, '_plugin_instance'):
                if isinstance(plugin._plugin_instance, SQLSchemaPlugin):
                    plugin_obj = plugin._plugin_instance
            else:
                # Check if any function in this plugin belongs to a SQLSchemaPlugin
                for func_name, func in plugin.functions.items():
                    if hasattr(func, 'method') and hasattr(func.method, '__self__'):
                        if isinstance(func.method.__self__, SQLSchemaPlugin):
                            plugin_obj = func.method.__self__
                            break
            
            if plugin_obj is not None:
                print(f"[SK_LOADER] Found SQL Schema plugin: {plugin_name}, fetching schema...")
                try:
                    schema_result = plugin_obj.get_database_schema()
                    if schema_result and hasattr(schema_result, 'data'):
                        schema_data = schema_result.data
                    else:
                        schema_data = schema_result
                    
                    if isinstance(schema_data, dict) and "tables" in schema_data:
                        db_name = schema_data.get("database_name", "Unknown")
                        db_type = schema_data.get("database_type", "Unknown")
                        
                        schema_text = f"### Database: {db_name} ({db_type})\n\n"
                        
                        for table_name, table_info in schema_data["tables"].items():
                            schema_name = table_info.get("schema_name", "dbo")
                            qualified_name = f"{schema_name}.{table_name}" if schema_name else table_name
                            schema_text += f"**Table: {qualified_name}**\n"
                            
                            columns = table_info.get("columns", [])
                            if columns:
                                schema_text += "| Column | Type | Nullable |\n|--------|------|----------|\n"
                                for col in columns:
                                    col_name = col.get("column_name", "?")
                                    col_type = col.get("data_type", "?")
                                    nullable = "Yes" if col.get("is_nullable", True) else "No"
                                    schema_text += f"| {col_name} | {col_type} | {nullable} |\n"
                            
                            pks = table_info.get("primary_keys", [])
                            if pks:
                                schema_text += f"Primary Key(s): {', '.join(pks)}\n"
                            
                            schema_text += "\n"
                        
                        # Add relationships
                        relationships = schema_data.get("relationships", [])
                        if relationships:
                            schema_text += "**Relationships (Foreign Keys):**\n"
                            for rel in relationships:
                                parent = rel.get("parent_table", "?")
                                parent_col = rel.get("parent_column", "?")
                                ref = rel.get("referenced_table", "?")
                                ref_col = rel.get("referenced_column", "?")
                                schema_text += f"- {parent}.{parent_col} → {ref}.{ref_col}\n"
                            schema_text += "\n"
                        
                        schema_parts.append(schema_text)
                        print(f"[SK_LOADER] Successfully extracted schema for {db_name}: {len(schema_data['tables'])} tables")
                    else:
                        print(f"[SK_LOADER] Schema data for {plugin_name} was empty or had unexpected format")
                        
                except Exception as e:
                    print(f"[SK_LOADER] Warning: Failed to fetch schema from {plugin_name}: {e}")
                    log_event(f"[SK_LOADER] Failed to fetch SQL schema for injection: {e}",
                             extra={"plugin_name": plugin_name, "error": str(e)},
                             level=logging.WARNING)
    except Exception as e:
        print(f"[SK_LOADER] Warning: Error iterating kernel plugins for SQL schema: {e}")
        log_event(f"[SK_LOADER] Error iterating kernel plugins for SQL schema: {e}",
                 extra={"error": str(e)}, level=logging.WARNING)
    
    # Fallback: If no SQLSchemaPlugin was found, check for SQLQueryPlugin instances
    # and create a temporary SQLSchemaPlugin from their connection config to extract schema
    if not schema_parts:
        from semantic_kernel_plugins.sql_query_plugin import SQLQueryPlugin as _SQLQueryPlugin
        
        try:
            for plugin_name, plugin in kernel.plugins.items():
                query_obj = None
                
                if isinstance(plugin, _SQLQueryPlugin):
                    query_obj = plugin
                elif hasattr(plugin, '_plugin_instance'):
                    if isinstance(plugin._plugin_instance, _SQLQueryPlugin):
                        query_obj = plugin._plugin_instance
                else:
                    for func_name, func in plugin.functions.items():
                        if hasattr(func, 'method') and hasattr(func.method, '__self__'):
                            if isinstance(func.method.__self__, _SQLQueryPlugin):
                                query_obj = func.method.__self__
                                break
                
                if query_obj is not None:
                    print(f"[SK_LOADER] Fallback: Found SQLQueryPlugin '{plugin_name}', creating temporary schema extractor...")
                    try:
                        temp_manifest = {
                            'type': 'sql_schema',
                            'name': f'{plugin_name}_temp_schema',
                            'database_type': getattr(query_obj, 'database_type', 'azure_sql'),
                            'server': getattr(query_obj, 'server', ''),
                            'database': getattr(query_obj, 'database', ''),
                            'username': getattr(query_obj, 'username', ''),
                            'password': getattr(query_obj, 'password', ''),
                            'driver': getattr(query_obj, 'driver', ''),
                            'connection_string': getattr(query_obj, 'connection_string', ''),
                        }
                        temp_schema = SQLSchemaPlugin(temp_manifest)
                        schema_result = temp_schema.get_database_schema()
                        if schema_result and hasattr(schema_result, 'data'):
                            schema_data = schema_result.data
                        else:
                            schema_data = schema_result
                        
                        if isinstance(schema_data, dict) and "tables" in schema_data:
                            db_name = schema_data.get("database_name", "Unknown")
                            db_type = schema_data.get("database_type", "Unknown")
                            
                            schema_text = f"### Database: {db_name} ({db_type})\n\n"
                            
                            for table_name, table_info in schema_data["tables"].items():
                                schema_name = table_info.get("schema_name", "dbo")
                                qualified_name = f"{schema_name}.{table_name}" if schema_name else table_name
                                schema_text += f"**Table: {qualified_name}**\n"
                                
                                columns = table_info.get("columns", [])
                                if columns:
                                    schema_text += "| Column | Type | Nullable |\n|--------|------|----------|\n"
                                    for col in columns:
                                        col_name = col.get("column_name", "?")
                                        col_type = col.get("data_type", "?")
                                        nullable = "Yes" if col.get("is_nullable", True) else "No"
                                        schema_text += f"| {col_name} | {col_type} | {nullable} |\n"
                                
                                pks = table_info.get("primary_keys", [])
                                if pks:
                                    schema_text += f"Primary Key(s): {', '.join(pks)}\n"
                                
                                schema_text += "\n"
                            
                            relationships = schema_data.get("relationships", [])
                            if relationships:
                                schema_text += "**Relationships (Foreign Keys):**\n"
                                for rel in relationships:
                                    parent = rel.get("parent_table", "?")
                                    parent_col = rel.get("parent_column", "?")
                                    ref = rel.get("referenced_table", "?")
                                    ref_col = rel.get("referenced_column", "?")
                                    schema_text += f"- {parent}.{parent_col} → {ref}.{ref_col}\n"
                                schema_text += "\n"
                            
                            schema_parts.append(schema_text)
                            print(f"[SK_LOADER] Fallback: Successfully extracted schema from SQLQueryPlugin '{plugin_name}': {len(schema_data['tables'])} tables")
                    except Exception as e:
                        print(f"[SK_LOADER] Fallback: Failed to extract schema from SQLQueryPlugin '{plugin_name}': {e}")
                        log_event(f"[SK_LOADER] Fallback schema extraction failed",
                                 extra={"plugin_name": plugin_name, "error": str(e)},
                                 level=logging.WARNING)
        except Exception as e:
            print(f"[SK_LOADER] Warning: Error in fallback SQL schema extraction: {e}")
            log_event(f"[SK_LOADER] Error in fallback SQL schema extraction: {e}",
                     extra={"error": str(e)}, level=logging.WARNING)
    
    return "\n".join(schema_parts)


def _extract_cosmos_context_for_instructions(kernel) -> str:
    """
    Check if any Cosmos Query plugins are loaded in the kernel and extract
    their configured container context for agent instructions.
    """
    from semantic_kernel_plugins.cosmos_query_plugin import CosmosQueryPlugin

    cosmos_parts = []

    try:
        for plugin_name, plugin in kernel.plugins.items():
            plugin_obj = None

            if isinstance(plugin, CosmosQueryPlugin):
                plugin_obj = plugin
            elif hasattr(plugin, '_plugin_instance') and isinstance(plugin._plugin_instance, CosmosQueryPlugin):
                plugin_obj = plugin._plugin_instance
            else:
                for _, func in plugin.functions.items():
                    if hasattr(func, 'method') and hasattr(func.method, '__self__'):
                        if isinstance(func.method.__self__, CosmosQueryPlugin):
                            plugin_obj = func.method.__self__
                            break

            if plugin_obj is not None:
                try:
                    cosmos_parts.append(plugin_obj.build_instruction_context())
                    print(f"[SK_LOADER] Extracted Cosmos context for plugin: {plugin_name}")
                except Exception as e:
                    print(f"[SK_LOADER] Warning: Failed to build Cosmos context from {plugin_name}: {e}")
                    log_event(
                        f"[SK_LOADER] Failed to build Cosmos context for injection: {e}",
                        extra={"plugin_name": plugin_name, "error": str(e)},
                        level=logging.WARNING,
                    )
    except Exception as e:
        print(f"[SK_LOADER] Warning: Error iterating kernel plugins for Cosmos context: {e}")
        log_event(
            f"[SK_LOADER] Error iterating kernel plugins for Cosmos context: {e}",
            extra={"error": str(e)},
            level=logging.WARNING,
        )

    return "\n\n".join(cosmos_parts)


def _has_agent_delegation_actions(agent_cfg, settings, user_id):
    """Identify opt-in bindings without constructing or resolving any target."""
    action_ids = agent_cfg.get("actions_to_load") or []
    if not action_ids:
        return False
    if agent_cfg.get("is_global"):
        manifests = _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
    elif agent_cfg.get("is_group"):
        manifests = _get_governed_group_plugin_manifests(user_id, agent_cfg.get("group_id"), return_type=SecretReturnType.NAME)
    elif user_id:
        manifests = _get_governed_personal_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
    else:
        return False
    if not agent_cfg.get("is_global") and settings.get("merge_global_semantic_kernel_with_workspace"):
        manifests = list(manifests) + _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
    return any(manifest.get("type") == "agent" and manifest.get("id") in action_ids for manifest in manifests)


def load_single_agent_for_kernel(
    kernel, agent_cfg, settings, context_obj, redis_client=None, mode_label="global",
    group_scope_id=None, execution_user_id=None, *, invocation_capture=None, construction_profile="agent-core",
):
    """
    DRY helper to load a single agent (default agent) for the kernel.
    - context_obj: g (per-user) or builtins (global)
    - redis_client: required for per-user mode
    - mode_label: 'per-user' or 'global' (for logging)
    Returns: kernel, agent_objs // dict (name->agent) or None
    """
    capture_reference = None
    capture_selector = None
    captured_plugins = []
    model_configuration = None
    captured_arguments = None
    captured_function_choice = None
    constructed_client = None
    captured_budget = None
    active = current_agent_execution()
    if active is not None and active.invocation_capture is not None and (
        invocation_capture is not active.invocation_capture
        or execution_user_id != active.identity.user_id
    ):
        active.invocation_capture.refuse()
    if invocation_capture is not None:
        invocation_capture = require_invocation_capture(invocation_capture)
        if type(execution_user_id) is not str or not execution_user_id or kernel.plugins or kernel.services:
            invocation_capture.refuse()
        settings = deepcopy(settings)
        agent_cfg = deepcopy(agent_cfg)
        # Scope resolution is deferred until the running owner supplies its private hook.
        from functions_agent_delegation import agent_reference
        from functions_assigned_knowledge import build_assigned_knowledge_runtime_filters

        capture_reference = agent_reference(agent_cfg, execution_user_id)
        capture_selector = (
            f"{capture_reference['scope_type']}:{capture_reference['scope_id']}:{capture_reference['id']}"
        )
        invocation_capture("agent", settings=settings, selector=capture_selector)
        if kernel.plugins or kernel.services:
            invocation_capture.refuse()
        filters = build_assigned_knowledge_runtime_filters(agent_cfg)
        if (
            agent_cfg.get("agent_type", "local") != "local"
            or filters and (filters.get("has_workspace_knowledge") or filters.get("web_sources"))
        ):
            invocation_capture.refuse()
    print(f"[SK_LOADER] load_single_agent_for_kernel starting - agent: {agent_cfg.get('name')}, mode: {mode_label}")
    log_event(f"[SK_LOADER] load_single_agent_for_kernel starting - agent: {agent_cfg.get('name')}, mode: {mode_label}", level=logging.INFO)
    
    # Redis is now optional for per-user mode
    if mode_label == "per-user":
        context_obj.redis_client = redis_client
    agent_objs = {}
    resolved_execution_user = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
    delegation_enabled = _has_agent_delegation_actions(agent_cfg, settings, resolved_execution_user)
    if invocation_capture is not None and delegation_enabled:
        invocation_capture.refuse()
    if delegation_enabled:
        kernel = Kernel()
        load_agent_core_plugins(kernel, settings)
        construction_profile = "agent-core"
    agent_config = resolve_agent_config(agent_cfg, settings, group_scope_id=group_scope_id, execution_user_id=execution_user_id)
    agent_config["reasoning_effort"] = agent_cfg.get("reasoning_effort", agent_config.get("reasoning_effort"))
    if invocation_capture is not None and (
        agent_config.get("token_provider") is not None
        or (agent_config.get("model_provider") or "aoai") != "aoai"
        or agent_config.get("agent_type", "local") != "local"
        or type(agent_config.get("instructions")) is not str
        or "{{" in agent_config.get("instructions", "") or "}}" in agent_config.get("instructions", "")
    ):
        invocation_capture.refuse()
    if invocation_capture is not None:
        captured_budget = build_agent_model_budget(agent_config, settings)
    agent_type = (agent_config.get("agent_type") or agent_cfg.get("agent_type") or "local").lower()
    service_id = f"aoai-chat-{agent_config['name']}"
    chat_service = None
    apim_enabled = settings.get("enable_gpt_apim", False)

    def create_chat_completion_service():
        return create_model_endpoint_chat_completion_service(agent_config, service_id, settings)

    if agent_type in {"aifoundry", "new_foundry", "foundry_workflow"}:
        if agent_type == "foundry_workflow":
            foundry_settings_key = "foundry_workflow"
        else:
            foundry_settings_key = "new_foundry" if agent_type == "new_foundry" else "azure_ai_foundry"
        foundry_settings = (agent_config.get("other_settings") or {}).get(foundry_settings_key) or {}
        endpoint = resolve_foundry_endpoint_from_settings(foundry_settings, settings)
        if not endpoint:
            log_event(
                f"[SK_LOADER] Foundry endpoint missing for agent: {agent_config.get('name')} ({mode_label})",
                {
                    "agent_name": agent_config.get("name"),
                    "agent_id": agent_config.get("id"),
                    "is_global": agent_config.get("is_global", False),
                    "is_group": agent_config.get("is_group", False),
                    "group_id": agent_config.get("group_id"),
                },
                level=logging.WARNING,
            )
            return kernel, None

        if agent_type == "foundry_workflow":
            foundry_agent = AzureAIFoundryWorkflowAgent(agent_config, settings)
        elif agent_type == "new_foundry":
            foundry_agent = AzureAIFoundryNewChatCompletionAgent(agent_config, settings)
        else:
            foundry_agent = AzureAIFoundryChatCompletionAgent(agent_config, settings)
        agent_objs[agent_config["name"]] = foundry_agent
        log_event(
            f"[SK_LOADER] Registered Foundry agent: {agent_config['name']} ({mode_label})",
            {
                "agent_name": agent_config["name"],
                "agent_id": agent_config.get("id"),
                "is_global": agent_config.get("is_global", False),
                "agent_type": agent_type,
            },
            level=logging.INFO,
        )
        return kernel, agent_objs

    log_event(f"[SK_LOADER] Agent config resolved for {agent_cfg.get('name')} - endpoint: {bool(agent_config.get('endpoint'))}, key: {bool(agent_config.get('key'))}, deployment: {agent_config.get('deployment')}, max_completion_tokens: {agent_config.get('max_completion_tokens')}", level=logging.INFO)
    
    token_provider_present = bool(agent_config.get("token_provider"))
    has_auth = bool(agent_config.get("key")) or token_provider_present

    if agent_config["endpoint"] and has_auth and agent_config["deployment"]:
        print(f"[SK_LOADER] Model endpoint config valid for {agent_config['name']}, creating chat service...")
        if apim_enabled:
            log_event(
                f"[SK_LOADER] Initializing APIM chat completion for agent: {agent_config['name']} ({mode_label})",
                {
                    "aoai_endpoint": agent_config["endpoint"],
                    "has_aoai_key": bool(agent_config.get("key")),
                    "aoai_deployment": agent_config["deployment"],
                    "agent_name": agent_config["name"],
                    "endpoint_protocol": resolve_agent_endpoint_protocol(agent_config),
                },
                level=logging.INFO
            )
            chat_service = create_chat_completion_service()
        else:
            log_event(
                f"[SK_LOADER] Initializing GPT Direct chat completion for agent: {agent_config['name']} ({mode_label})",
                {
                    "aoai_endpoint": agent_config["endpoint"],
                    "has_aoai_key": bool(agent_config.get("key")),
                    "aoai_deployment": agent_config["deployment"],
                    "agent_name": agent_config["name"],
                    "endpoint_protocol": resolve_agent_endpoint_protocol(agent_config),
                },
                level=logging.INFO
            )
            chat_service = create_chat_completion_service()
        if not chat_service:
            if invocation_capture is not None:
                invocation_capture.refuse()
            log_event(
                f"[SK_LOADER] Chat completion service could not be created for agent: {agent_config['name']} ({mode_label})",
                {
                    "agent_name": agent_config["name"],
                    "aoai_endpoint": agent_config.get("endpoint"),
                    "aoai_deployment": agent_config.get("deployment"),
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return None, None
        if invocation_capture is not None:
            kernel.add_service(chat_service)
            constructed_client = chat_service.client
            model_configuration = azure_chat_construction_metadata(
                chat_service, protocol=resolve_agent_endpoint_protocol(agent_config),
                provider=agent_config.get("model_provider") or "aoai",
                configured_endpoint=agent_config.get("endpoint"),
                configured_api_version=agent_config.get("api_version"),
                endpoint_id=agent_config.get("model_endpoint_id"), model_id=agent_config.get("model_id"),
            )
        if should_apply_prompt_settings(agent_config, settings):
            if agent_config.get('max_completion_tokens', -1) > 0:
                print(f"[SK_LOADER] Using {agent_config['max_completion_tokens']} max_completion_tokens for {agent_config['name']}")
            chat_service = set_prompt_settings_for_agent(chat_service, get_agent_prompt_settings_config(agent_config, settings))
        unwrapped_service = chat_service
        chat_service = wrap_workflow_chat_service(
            chat_service,
            captured_budget if invocation_capture is not None else build_agent_model_budget(agent_config, settings),
            provider=agent_config.get("model_provider") or "aoai",
        )
        if invocation_capture is not None and chat_service is not unwrapped_service:
            invocation_capture.refuse()
        if invocation_capture is None:
            kernel.add_service(guard_chat_service(chat_service))
        else:
            guard_chat_service(chat_service)
        if invocation_capture is not None:
            if model_configuration is None or not isinstance(chat_service, (AzureChatCompletion, OpenAIChatCompletion)):
                invocation_capture.refuse()
            captured_arguments = build_agent_budget_arguments(
                chat_service, agent_config, captured_budget,
            )
            prepared_settings, _ = prepare_model_execution_settings(
                captured_arguments.execution_settings[service_id], captured_budget,
                tools_enabled=bool(agent_config.get("actions_to_load")),
            )
            captured_arguments.execution_settings[service_id] = prepared_settings
            model_configuration["parameters"] = local_agent_model_parameters(captured_arguments, service_id)
            captured_function_choice = FunctionChoiceBehavior.Auto(
                maximum_auto_invoke_attempts=get_max_auto_invoke_attempts(settings),
            )
        log_event(
            f"[SK_LOADER] Chat completion service registered for agent: {agent_config['name']} ({mode_label})",
            {
                "aoai_endpoint": agent_config["endpoint"],
                "has_aoai_key": bool(agent_config.get("key")),
                "aoai_deployment": agent_config["deployment"],
                "agent_name": agent_config["name"],
                "apim_enabled": agent_config.get("enable_agent_gpt_apim", False),
                "endpoint_protocol": resolve_agent_endpoint_protocol(agent_config),
            },
            level=logging.INFO
        )
    else:
        if invocation_capture is not None:
            invocation_capture.refuse()
        print(f"[SK_LOADER] Model endpoint config INVALID for {agent_config['name']}:")
        print(f"  - AzureChatCompletion available: {bool(AzureChatCompletion)}")
        print(f"  - OpenAIChatCompletion available: {bool(OpenAIChatCompletion)}")
        print(f"  - endpoint: {bool(agent_config.get('endpoint'))}")
        print(f"  - key: {bool(agent_config.get('key'))}")
        print(f"  - token_provider: {token_provider_present}")
        print(f"  - deployment: {bool(agent_config.get('deployment'))}")
        log_event(
            f"[SK_LOADER] AzureChatCompletion or configuration not resolved for agent: {agent_config['name']} ({mode_label})",
            {
                "agent_name": agent_config["name"],
                "aoai_endpoint": agent_config["endpoint"],
                "has_aoai_key": bool(agent_config.get("key")),
                "token_provider": token_provider_present,
                "aoai_deployment": agent_config["deployment"],
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        print(f"[SK_LOADER] Returning None, None for agent {agent_config['name']} due to invalid config")
        return None, None
    if LoggingChatCompletionAgent and chat_service:
        def capture_configuration(prepared_plugins):
            if chat_service.client is not constructed_client:
                invocation_capture.refuse()
            existing_plugins = tuple(kernel.plugins.items())
            current_model = azure_chat_construction_metadata(
                chat_service, protocol=model_configuration["protocol"],
                provider=model_configuration["provider"],
                configured_endpoint=agent_config["endpoint"], configured_api_version=agent_config["api_version"],
                endpoint_id=agent_config.get("model_endpoint_id"), model_id=agent_config.get("model_id"),
            )
            if current_model != {**model_configuration, "parameters": {}}:
                invocation_capture.refuse()
            observed_model = deepcopy(model_configuration)
            if prepared_plugins:
                observed_model["parameters"]["tool_choice"] = captured_function_choice.type_.value
            invocation_capture(
                "agent", settings=settings, selector=capture_selector,
                source={
                    "version": "orchestration-external-acquisition-v1",
                    "kind": "agent", "phase": "resolved", "reference": capture_reference,
                    "resolved_config": local_agent_configuration(
                        agent_config, instructions=agent_config["instructions"],
                        maximum_auto_invoke_attempts=captured_function_choice.maximum_auto_invoke_attempts,
                    ),
                    "prepared_plugins": prepared_plugins, "model": observed_model,
                },
            )
            if chat_service.client is not constructed_client or tuple(kernel.plugins.items()) != existing_plugins:
                invocation_capture.refuse()

        print(f"[SK_LOADER] Creating LoggingChatCompletionAgent for {agent_config['name']}...")
        # Load agent-specific plugins into the kernel before creating the agent
        if agent_config.get("actions_to_load"):
            print(f"[SK_LOADER] Loading agent-specific plugins: {agent_config['actions_to_load']}")
            # Determine plugin source based on agent scope
            agent_is_global = agent_config.get("is_global", False)
            agent_is_group = agent_config.get("is_group", False)
            if agent_is_global:
                plugin_mode = "global"
            elif agent_is_group:
                plugin_mode = "group"
            else:
                plugin_mode = mode_label

            resolved_user_id = execution_user_id or get_execution_user_id() or get_current_user_id_or_none()
            group_id = agent_config.get("group_id") if agent_is_group else None
            print(f"[SK_LOADER] Agent scope - is_global: {agent_is_global}, is_group: {agent_is_group}, plugin_mode: {plugin_mode}, group_id: {group_id}")
            plugin_kwargs = {"before_plugins_load": capture_configuration} if invocation_capture is not None else {}
            try:
                prepared_plugins = load_agent_specific_plugins(
                    kernel,
                    agent_config["actions_to_load"],
                    settings,
                    plugin_mode,
                    user_id=resolved_user_id,
                    group_id=group_id,
                    agent_other_settings=agent_config.get("other_settings"),
                    allow_agent_actions=delegation_enabled,
                    **plugin_kwargs,
                )
            except Exception as exc:
                if invocation_capture is not None:
                    invocation_capture.fail(exc)
                raise
            if invocation_capture is not None:
                captured_plugins = prepared_plugins

            action_context = _build_loaded_action_context(prepared_plugins)
            if action_context:
                agent_config["instructions"] = (
                    agent_config.get("instructions", "")
                    + "\n\n## Available Actions\n"
                    + "Use an action only when its selection context matches the user's request. "
                      "Do not call an action merely because it is available; answer without one when none applies.\n\n"
                    + action_context
                )

            # Auto-inject SQL database schema into agent instructions if SQL plugins are loaded
            try:
                sql_schema_summary = _extract_sql_schema_for_instructions(kernel)
                if sql_schema_summary:
                    agent_config["instructions"] = (
                        agent_config.get("instructions", "") +
                        "\n\n## Available Database Schema\n"
                        "The following database tables and columns are available for SQL queries. "
                        "ALWAYS use these exact table and column names when writing SQL queries.\n\n" +
                        sql_schema_summary +
                        "\n\nWhen a user asks a question about data, use the schema above to construct "
                        "the appropriate SQL query and execute it using the SQL Query plugin functions. "
                        "Do NOT ask the user for table or column names — use the schema provided above."
                    )
                    print(f"[SK_LOADER] Injected SQL schema into agent instructions for {agent_config['name']}")
            except Exception as e:
                print(f"[SK_LOADER] Warning: Failed to inject SQL schema into instructions: {e}")
                log_event(f"[SK_LOADER] Failed to inject SQL schema into agent instructions: {e}",
                         extra={"agent_name": agent_config["name"], "error": str(e)},
                         level=logging.WARNING)

            try:
                cosmos_context_summary = _extract_cosmos_context_for_instructions(kernel)
                if cosmos_context_summary:
                    agent_config["instructions"] = (
                        agent_config.get("instructions", "") +
                        "\n\n## Available Cosmos DB Containers\n"
                        "The following Azure Cosmos DB for NoSQL containers are available through the Cosmos Query plugin. "
                        "Use the configured container hints below when writing read-only SELECT queries, and pass the partition_key argument when the partition value is known.\n\n" +
                        cosmos_context_summary +
                        "\n\nWhen a user asks about data in one of these containers, construct a parameterized read-only Cosmos DB SQL query that matches the configured fields and partition key guidance."
                    )
                    print(f"[SK_LOADER] Injected Cosmos context into agent instructions for {agent_config['name']}")
            except Exception as e:
                print(f"[SK_LOADER] Warning: Failed to inject Cosmos context into instructions: {e}")
                log_event(
                    f"[SK_LOADER] Failed to inject Cosmos context into agent instructions: {e}",
                    extra={"agent_name": agent_config["name"], "error": str(e)},
                    level=logging.WARNING,
                )

        if invocation_capture is not None:
            if (
                set(kernel.plugins) != {runtime_plugin_name(kernel, manifest) for manifest in captured_plugins}
                or any(not plugin.functions for plugin in kernel.plugins.values())
            ):
                invocation_capture.refuse()
            capture_configuration(captured_plugins)
        try:
            model_budget = captured_budget if invocation_capture is not None else build_agent_model_budget(agent_config, settings)
            kwargs = {
                "name": agent_config["name"],
                "instructions": agent_config["instructions"],
                "kernel": kernel,
                "service": chat_service,
                "description": agent_config["description"] or agent_config["name"] or "This agent can be assigned to execute tasks and be part of a conversation as a generalist.",
                "id": agent_config.get('id') or agent_config.get('name') or f"agent_1",
                "display_name": agent_config.get('display_name') or agent_config.get('name') or "agent",
                "default_agent": agent_config.get("default_agent", False),
                "deployment_name": agent_config["deployment"],
                "azure_endpoint": agent_config["endpoint"],
                "api_version": agent_config["api_version"],
                "model_token_budget": model_budget,
                "construction_profile": construction_profile,
                "arguments": (
                    captured_arguments if invocation_capture is not None
                    else build_agent_budget_arguments(chat_service, agent_config, model_budget)
                ),
                "function_choice_behavior": (
                    captured_function_choice if invocation_capture is not None
                    else build_agent_function_choice_behavior(
                        agent_config, settings
                    )
                ),
            }
            # Don't pass plugins to agent since they're already loaded in kernel
            agent_obj = LoggingChatCompletionAgent(**kwargs)
            if invocation_capture is not None:
                if agent_obj.instructions != agent_config["instructions"]:
                    invocation_capture.refuse()
                capture_configuration(captured_plugins)
                invocation_capture.require_valid(captured=True)
                bound_plugins = tuple(kernel.plugins.items())

                def validate_acquisition():
                    try:
                        invocation_capture.require_valid(captured=True)
                        if (
                            chat_service.client is not constructed_client or agent_obj.service is not chat_service
                            or agent_obj.instructions != agent_config["instructions"]
                            or tuple(kernel.plugins.items()) != bound_plugins
                            or local_agent_model_parameters(agent_obj.arguments, service_id)
                            != model_configuration["parameters"]
                        ):
                            invocation_capture.refuse()
                        capture_configuration(captured_plugins)
                    except Exception as exc:
                        invocation_capture.fail(exc)

                async def guard_acquired_function(invocation, next):
                    validate_acquisition()
                    await next(invocation)
                    validate_acquisition()

                # The existing service guard also covers automatic tool-call continuations.
                guard_chat_service(chat_service, source_validator=validate_acquisition)
                kernel.add_filter(FilterTypes.FUNCTION_INVOCATION, guard_acquired_function)
            
            agent_objs[agent_config["name"]] = agent_obj
            print(f"[SK_LOADER] Successfully created agent {agent_config['name']}")
            log_event(
                f"[SK_LOADER] ChatCompletionAgent initialized for agent: {agent_config['name']} ({mode_label})",
                {
                    "aoai_endpoint": agent_config["endpoint"],
                    "has_aoai_key": bool(agent_config.get("key")),
                    "aoai_deployment": agent_config["deployment"],
                    "agent_name": agent_config["name"],
                    "max_completion_tokens": agent_config.get("max_completion_tokens", -1),
                    "agent_type": agent_type,
                },
                level=logging.INFO
            )
        except M365PolicyError:
            raise
        except Exception as e:
            if invocation_capture is not None:
                invocation_capture.fail(e)
            print(f"[SK_LOADER] EXCEPTION creating agent {agent_config['name']}: {e}")
            log_event(
                f"[SK_LOADER] Failed to initialize ChatCompletionAgent for agent: {agent_config['name']} ({mode_label}): {e}",
                {"error": str(e), "agent_name": agent_config["name"]},
                level=logging.ERROR,
                exceptionTraceback=True
            )
            print(f"[SK_LOADER] Returning None, None due to agent creation exception")
            return None, None
    else:
        if invocation_capture is not None:
            invocation_capture.refuse()
        print(f"[SK_LOADER] Cannot create agent - LoggingChatCompletionAgent available: {bool(LoggingChatCompletionAgent)}, chat_service available: {bool(chat_service)}")
        log_event(
            f"[SK_LOADER] ChatCompletionAgent or AzureChatCompletion not available for agent: {agent_config['name']} ({mode_label})",
            {"agent_name": agent_config["name"]},
            level=logging.ERROR,
            exceptionTraceback=True
        )
        print(f"[SK_LOADER] Returning None, None due to missing dependencies")
        return None, None
    
    print(f"[SK_LOADER] load_single_agent_for_kernel completed - returning {len(agent_objs)} agents: {list(agent_objs.keys())}")
    log_event(f"[SK_LOADER] load_single_agent_for_kernel completed - returning {len(agent_objs)} agents: {list(agent_objs.keys())}", level=logging.INFO)
    return kernel, agent_objs

def _get_plugin_secret_context(plugin_manifest):
    """Infer the expected Key Vault scope for a plugin manifest."""
    if not isinstance(plugin_manifest, dict):
        return None, None

    if is_mcp_action(plugin_manifest):
        origin = get_action_origin(plugin_manifest)
        if origin is None:
            raise McpDestinationPolicyError("MCP execution requires a trusted action origin.")
        if origin.scope_type == "global":
            return origin.action_id, "global"
        return origin.scope_id, "user" if origin.scope_type == "personal" else "group"

    plugin_scope = str(plugin_manifest.get("scope") or "").strip().lower()
    if plugin_scope == "group" or plugin_manifest.get("is_group"):
        return plugin_manifest.get("group_id"), "group"
    if plugin_scope == "global" or plugin_manifest.get("is_global"):
        return plugin_manifest.get("id"), "global"
    if plugin_scope == "user" or plugin_manifest.get("user_id"):
        return plugin_manifest.get("user_id"), "user"
    return plugin_manifest.get("id"), "global"


def _get_plugin_identity_context(plugin_manifest):
    """Infer the workspace identity scope for a plugin manifest."""
    if not isinstance(plugin_manifest, dict):
        return None, None

    if is_mcp_action(plugin_manifest):
        origin = get_action_origin(plugin_manifest)
        if origin is None:
            raise McpDestinationPolicyError("MCP execution requires a trusted action origin.")
        return origin.scope_type, origin.scope_id

    plugin_scope = str(plugin_manifest.get("scope") or "").strip().lower()
    if plugin_scope == "group" or plugin_manifest.get("is_group"):
        return WORKSPACE_IDENTITY_SCOPE_GROUP, plugin_manifest.get("group_id")
    if plugin_scope == "global" or plugin_manifest.get("is_global"):
        return WORKSPACE_IDENTITY_SCOPE_GLOBAL, WORKSPACE_IDENTITY_SCOPE_GLOBAL
    if plugin_scope == "user" or plugin_manifest.get("user_id"):
        return WORKSPACE_IDENTITY_SCOPE_PERSONAL, plugin_manifest.get("user_id")
    return None, None


def hydrate_workspace_identity_in_plugin(plugin_manifest):
    """Resolve a reusable workspace identity reference before runtime plugin loading."""
    if not isinstance(plugin_manifest, dict):
        return plugin_manifest
    if is_retired_mcp_stdio(plugin_manifest):
        raise McpStdioRemovedError()
    if not get_action_identity_reference_id(plugin_manifest) and not (
        isinstance(plugin_manifest.get("additionalFields"), dict)
        and plugin_manifest["additionalFields"].get("basic_auth_identity_id")
    ):
        return plugin_manifest

    mcp_action = is_mcp_action(plugin_manifest)
    if mcp_action:
        origin, _ = resolve_mcp_execution_context(plugin_manifest)
        authorize_mcp_action(
            plugin_manifest,
            origin=origin,
            settings=get_settings(),
            operation="mcp_identity_hydration",
        )
    scope_type, scope_id = _get_plugin_identity_context(plugin_manifest)
    if not scope_type or not scope_id:
        return plugin_manifest

    try:
        hydrated_manifest = hydrate_action_identity_reference(
            copy_action_manifest(plugin_manifest),
            scope_type,
            scope_id,
            return_type=SecretReturnType.VALUE,
        )
        origin = get_action_origin(plugin_manifest)
        return ScopedActionManifest(hydrated_manifest, origin) if origin is not None else hydrated_manifest
    except Exception as exc:
        log_event(
            "[SK_LOADER] Failed to hydrate workspace identity for plugin",
            extra={
                "plugin_name": plugin_manifest.get("name"),
                "plugin_id": plugin_manifest.get("id"),
                "scope_type": scope_type,
                "exception_type": type(exc).__name__,
            },
            level=logging.ERROR,
        )
        if mcp_action:
            raise McpConfigurationError("MCP action credentials could not be resolved.") from exc
        return plugin_manifest


def _is_sql_sensitive_plugin_field(plugin_manifest, field_name):
    """Return True when an additional field should resolve as a SQL secret."""
    plugin_type = str((plugin_manifest or {}).get("type") or "").strip().lower()
    return plugin_type in {"sql_query", "sql_schema"} and field_name in SQL_PLUGIN_SENSITIVE_ADDITIONAL_FIELDS


def _is_sensitive_plugin_additional_field(plugin_manifest, field_name):
    """Return True when an action additional field should resolve as a secret."""
    plugin_type = str((plugin_manifest or {}).get("type") or "").strip().lower()
    return (
        _is_sql_sensitive_plugin_field(plugin_manifest, field_name)
        or (plugin_type == SNOWFLAKE_PLUGIN_TYPE and field_name in SNOWFLAKE_SENSITIVE_ADDITIONAL_FIELDS)
        or (plugin_type == YAMCS_PLUGIN_TYPE and field_name in YAMCS_SENSITIVE_ADDITIONAL_FIELDS)
    )


def resolve_key_vault_secrets_in_plugins(plugin_manifest, settings):
    """
    Resolve any Key Vault secrets in a plugin manifest.
    """
    if not isinstance(plugin_manifest, dict):
        raise ValueError("Plugin manifest must be a dictionary")
    mcp_action = is_mcp_action(plugin_manifest)
    if mcp_action:
        origin, _ = resolve_mcp_execution_context(plugin_manifest)
        settings = get_settings()
        authorize_mcp_action(
            plugin_manifest,
            origin=origin,
            settings=settings,
            operation="mcp_secret_hydration",
        )

    kv_name = settings.get("key_vault_name")
    if not kv_name:
        raise ValueError("Key Vault name not configured in settings")
    
    scope_value, scope = _get_plugin_secret_context(plugin_manifest)
    resolved_manifest = copy_action_manifest(plugin_manifest)

    auth = plugin_manifest.get("auth", {})
    if isinstance(auth, dict):
        resolved_auth = dict(auth)
        for auth_field in ("key", *SQL_PLUGIN_SENSITIVE_AUTH_FIELDS):
            value = auth.get(auth_field)
            if not isinstance(value, str) or not validate_secret_name_dynamic(value):
                continue
            if mcp_action and not scope_value:
                raise McpDestinationPolicyError("MCP credential resolution requires an authorized action identifier.")
            try:
                resolved_auth[auth_field] = resolve_secret_reference_for_context(
                    value,
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={"action"},
                    context_label=f"plugin auth field '{auth_field}'",
                )
            except ValueError as exc:
                if mcp_action:
                    raise McpConfigurationError("MCP action credentials could not be resolved.") from exc
                log_event(
                    f"[SK_LOADER] Blocked plugin auth secret resolution for field '{auth_field}': {exc}",
                    extra={
                        "plugin_name": plugin_manifest.get("name"),
                        "plugin_id": plugin_manifest.get("id"),
                        "scope": scope,
                    },
                    level=logging.WARNING,
                )
                resolved_auth[auth_field] = ""
        resolved_manifest["auth"] = resolved_auth

    additional_fields = plugin_manifest.get("additionalFields", {})
    if isinstance(additional_fields, dict):
        resolved_additional_fields = dict(additional_fields)
        for field_name, value in additional_fields.items():
            if not isinstance(value, str) or not validate_secret_name_dynamic(value):
                continue
            if not (field_name.endswith("__Secret") or _is_sensitive_plugin_additional_field(plugin_manifest, field_name)):
                continue
            if mcp_action and not scope_value:
                raise McpDestinationPolicyError("MCP credential resolution requires an authorized action identifier.")
            try:
                resolved_additional_fields[field_name] = resolve_secret_reference_for_context(
                    value,
                    scope_value=scope_value,
                    scope=scope,
                    allowed_sources={"action-addset"},
                    context_label=f"plugin additional field '{field_name}'",
                )
            except ValueError as exc:
                if mcp_action:
                    raise McpConfigurationError("MCP action credentials could not be resolved.") from exc
                log_event(
                    f"[SK_LOADER] Blocked plugin additionalField secret resolution for '{field_name}': {exc}",
                    extra={
                        "plugin_name": plugin_manifest.get("name"),
                        "plugin_id": plugin_manifest.get("id"),
                        "scope": scope,
                    },
                    level=logging.WARNING,
                )
                resolved_additional_fields[field_name] = ""
        resolved_manifest["additionalFields"] = resolved_additional_fields

    return resolved_manifest


def _log_unavailable_mcp_action(manifest, error=None):
    status = get_action_execution_status(manifest) or {
        "code": getattr(error, "code", "authorization" if isinstance(error, PermissionError) else "validation"),
        "message": "MCP action could not be loaded. Check its configuration and access policy.",
    }
    log_event(
        "[SK_LOADER] MCP action unavailable",
        extra={"plugin_name": manifest.get("name"), "plugin_id": manifest.get("id"), **status},
        level=logging.WARNING,
    )


def _prepare_plugin_manifests_for_runtime(plugin_manifests, settings):
    """Hydrate independently so unavailable MCP actions do not disable other actions."""
    prepared_manifests = []
    for manifest in plugin_manifests or []:
        if is_retired_mcp_stdio(manifest):
            _log_unavailable_mcp_action(manifest)
            prepared_manifests.append(manifest)
            continue
        mcp_action = False
        try:
            prepared = copy_action_manifest(manifest)
            prepared["type"] = resolve_action_type(prepared)
            mcp_action = is_mcp_action(prepared)
            if mcp_action and get_action_origin(prepared) is None:
                raise McpDestinationPolicyError("MCP execution requires a trusted action origin.")
            if settings.get("enable_key_vault_secret_storage", False) and settings.get("key_vault_name"):
                prepared = resolve_key_vault_secrets_in_plugins(prepared, settings)
            prepared = hydrate_workspace_identity_in_plugin(prepared)
            prepared_manifests.append(prepared)
        except (ActionCredentialsRequired, M365PolicyError):
            raise
        except Exception as exc:
            if mcp_action:
                _log_unavailable_mcp_action(manifest, exc)
            else:
                log_event(
                    "[SK_LOADER] Could not prepare action credentials",
                    extra={"plugin_name": manifest.get("name"), "exception_type": type(exc).__name__},
                    level=logging.WARNING,
                )
            unavailable = copy_action_manifest(manifest)
            unavailable["_simplechat_load_failure"] = True
            prepared_manifests.append(unavailable)
    return prepared_manifests


def load_plugins_for_kernel(kernel, plugin_manifests, settings, mode_label="global"):
    """
    DRY helper to load plugins from a manifest list (user or global).
    """
    plugin_manifests = _apply_agent_plugin_runtime_overlays(plugin_manifests)
    plugin_manifests = _prepare_plugin_manifests_for_runtime(plugin_manifests, settings)
    # Agent actions are opt-in bindings, never blanket/global capabilities.
    plugin_manifests = [p for p in plugin_manifests if p.get("type") != "agent"]
    # Create logged plugin loader for enhanced logging
    logged_loader = create_logged_plugin_loader(kernel)
    
    if settings.get('enable_time_plugin', True):
        load_time_plugin(kernel)
        log_event("[SK_LOADER] Loaded Time plugin.", level=logging.INFO)
    else:
        log_event("[SK_LOADER] Time plugin not enabled in settings.", level=logging.INFO)

    if settings.get('enable_http_plugin', True):
        try:
            load_http_plugin(kernel)
            log_event("[SK_LOADER] Loaded HTTP plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load HTTP plugin: {e}", level=logging.WARNING)
    else:
        log_event("[SK_LOADER] HTTP plugin not enabled in settings.", level=logging.INFO)

    if settings.get('enable_wait_plugin', True):
        try:
            load_wait_plugin(kernel)
            log_event("[SK_LOADER] Loaded Wait plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load Wait plugin: {e}", level=logging.WARNING)
    else:
        log_event("[SK_LOADER] Wait plugin not enabled in settings.", level=logging.INFO)

    # Register Math Plugin if enabled
    if settings.get('enable_math_plugin', True):
        try:
            load_math_plugin(kernel)
            log_event("[SK_LOADER] Loaded Math plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load Math plugin: {e}", level=logging.WARNING)
    else:
        log_event("[SK_LOADER] Math plugin not enabled in settings.", level=logging.INFO)

    # Register Text Plugin if enabled
    if settings.get('enable_text_plugin', True):
        try:
            load_text_plugin(kernel)
            log_event("[SK_LOADER] Loaded Text plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load Text plugin: {e}", level=logging.WARNING)
    else:
        log_event("[SK_LOADER] Text plugin not enabled in settings.", level=logging.INFO)

    # Register Fact Memory Plugin if enabled
    if settings.get('enable_fact_memory_plugin', False):
        try:
            load_fact_memory_plugin(kernel)
            log_event("[SK_LOADER] Loaded Fact Memory Plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load Fact Memory Plugin: {e}", level=logging.WARNING)

    try:
        load_document_search_plugin(kernel)
        log_event("[SK_LOADER] Loaded Document Search Plugin.", level=logging.INFO)
    except Exception as e:
        log_event(f"[SK_LOADER] Failed to load Document Search Plugin: {e}", level=logging.WARNING)

    # Register Tabular Processing Plugin if enabled (requires enhanced citations)
    if is_tabular_processing_enabled(settings):
        try:
            load_tabular_processing_plugin(kernel)
            log_event("[SK_LOADER] Loaded Tabular Processing plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load Tabular Processing plugin: {e}", level=logging.WARNING)

    try:
        if load_chart_plugin(kernel):
            log_event("[SK_LOADER] Loaded Conversation Charts plugin.", level=logging.INFO)
    except Exception as e:
        log_event(f"[SK_LOADER] Failed to load Conversation Charts plugin: {e}", level=logging.WARNING)

    # Conditionally load static embedding model plugin
    if settings.get('enable_default_embedding_model_plugin', True):
        try:
            load_embedding_model_plugin(kernel, settings)
            log_event("[SK_LOADER] Loaded Static Embedding Model Plugin.", level=logging.INFO)
        except Exception as e:
            log_event(f"[SK_LOADER] Failed to load static Embedding Model Plugin: {e}", level=logging.WARNING)
    else:
        log_event("[SK_LOADER] Default EmbeddingModelPlugin not enabled in settings.", level=logging.INFO)
    
    if not plugin_manifests:
        log_event(f"[SK_LOADER] No plugins to load for {mode_label} mode.", level=logging.INFO)
        return
    
    # Use the logged plugin loader for custom plugins
    try:
        user_id = get_execution_user_id() or get_current_user_id_or_none()
        
        # Load plugins with enhanced logging
        results = logged_loader.load_multiple_plugins(plugin_manifests, user_id)
        
        successful_count = sum(1 for success in results.values() if success)
        total_count = len(results)
        
        log_event(
            f"[SK_LOADER] Loaded {successful_count}/{total_count} custom plugins with invocation logging enabled [{mode_label}]",
            extra={
                "mode": mode_label,
                "successful_plugins": [name for name, success in results.items() if success],
                "failed_plugins": [name for name, success in results.items() if not success],
                "total_plugins": total_count,
                "user_id": user_id
            },
            level=logging.INFO
        )
        
    except M365PolicyError:
        raise
    except Exception as e:
        log_event(
            f"[SK_LOADER] Error loading plugins with logged loader for {mode_label} mode: {e}",
            extra={"error": str(e), "mode": mode_label}, 
            level=logging.ERROR, 
            exceptionTraceback=True
        )
        
        # Fallback to original plugin loading method
        log_event("[SK_LOADER] Falling back to original plugin loading method", level=logging.WARNING)
        _load_plugins_original_method(kernel, plugin_manifests, settings, mode_label)


def _load_plugins_original_method(kernel, plugin_manifests, settings, mode_label="global"):
    """
    Original plugin loading method as fallback.
    """
    plugin_manifests = _apply_agent_plugin_runtime_overlays(plugin_manifests)
    runtime_plugin_names(kernel, plugin_manifests)
    try:
        discovered_plugins = discover_plugins()
        for manifest in plugin_manifests:
            if manifest.get("_simplechat_load_failure"):
                continue
            try:
                plugin_type = resolve_action_type(manifest)
            except ValueError:
                log_event("[SK_LOADER] Skipping action with an invalid type.", level=logging.WARNING)
                continue
            if get_action_execution_status(manifest):
                _log_unavailable_mcp_action(manifest)
                continue
            if plugin_type == 'agent':
                continue
            name = manifest.get('name')
            description = manifest.get('description', '')
            # Normalize for matching
            def normalize(s):
                return s.replace('_', '').replace('-', '').replace('plugin', '').lower() if s else ''
            normalized_type = normalize(plugin_type)
            matched_class = McpPluginFactory if plugin_type == MCP_PLUGIN_TYPE else None
            for class_name, cls in discovered_plugins.items():
                if resolve_action_type({"type": cls.__name__}) == MCP_PLUGIN_TYPE and plugin_type != MCP_PLUGIN_TYPE:
                    continue
                normalized_class = normalize(class_name)
                if normalized_type == normalized_class or normalized_type in normalized_class:
                    matched_class = cls
                    break
            if matched_class:
                try:
                    # Special handling for OpenAPI plugins
                    if normalized_type == normalize('openapi') or 'openapi' in normalized_type:
                        # Use the factory to create OpenAPI plugins from configuration
                        plugin = OpenApiPluginFactory.create_from_config(manifest)
                    elif plugin_type in {DATABRICKS_PLUGIN_TYPE, DATABRICKS_LEGACY_TABLE_PLUGIN_TYPE}:
                        plugin = DatabricksPluginFactory.create_from_config(manifest)
                    elif plugin_type == SNOWFLAKE_PLUGIN_TYPE:
                        plugin = SnowflakePluginFactory.create_from_config(manifest)
                    elif plugin_type == TABLEAU_PLUGIN_TYPE:
                        plugin = TableauPluginFactory.create_from_config(manifest)
                    elif plugin_type == YAMCS_PLUGIN_TYPE:
                        plugin = YamcsPluginFactory.create_from_config(manifest)
                    elif plugin_type == MICROSOFT_DECISION_PLUGIN_TYPE:
                        plugin = MicrosoftDecisionPluginFactory.create_from_config(manifest)
                    elif plugin_type == MCP_PLUGIN_TYPE:
                        origin = get_action_origin(manifest)
                        if origin is None:
                            raise McpDestinationPolicyError("MCP execution requires a trusted action origin.")
                        plugin = McpPluginFactory.create_from_config(manifest, origin=origin)
                    else:
                        # Standard plugin instantiation with health checking and robust error handling
                        plugin_instance, instantiation_errors = PluginHealthChecker.create_plugin_safely(
                            matched_class, manifest, name
                        )
                        
                        if plugin_instance is None:
                            # Try fallback plugin if main plugin fails
                            log_event(f"[SK_LOADER] Creating fallback plugin for {name} due to instantiation failures: {'; '.join(instantiation_errors)}",
                                    {"plugin_name": name, "plugin_type": plugin_type, "errors": instantiation_errors}, level=logging.WARNING)
                            plugin_instance = PluginErrorRecovery.create_fallback_plugin(name, plugin_type)
                        
                        if plugin_instance is None:
                            raise Exception(f"Both main and fallback plugin creation failed: {'; '.join(instantiation_errors)}")
                        
                        plugin = plugin_instance
                    
                    # Validate plugin has required methods
                    if hasattr(plugin, 'get_functions'):
                        try:
                            functions = plugin.get_functions()
                            log_event(f"[SK_LOADER] Plugin {name} exposes {len(functions) if functions else 0} functions",
                                    {"plugin_name": name, "plugin_type": plugin_type, "function_count": len(functions) if functions else 0}, 
                                    level=logging.DEBUG)
                        except (ActionCredentialsRequired, M365PolicyError):
                            raise
                        except Exception as e:
                            log_event(f"[SK_LOADER] Warning: Plugin {name} get_functions() failed: {e}",
                                    {"plugin_name": name, "plugin_type": plugin_type, "error": str(e)}, level=logging.WARNING)
                    
                    register_action_plugin(kernel, plugin, manifest)
                    log_event(f"[SK_LOADER] Successfully loaded plugin: {name} (type: {plugin_type}) [{mode_label}]",
                            {"plugin_name": name, "plugin_type": plugin_type}, level=logging.INFO)
                except (ActionCredentialsRequired, M365PolicyError):
                    raise
                except Exception as e:
                    log_event(f"[SK_LOADER] Failed to instantiate plugin: {name}: {e}",
                            {"plugin_name": name, "plugin_type": plugin_type, "error": str(e), "error_type": type(e).__name__}, 
                            level=logging.ERROR, exceptionTraceback=True)
                    # Continue with other plugins instead of failing completely
                    continue
            else:
                log_event(f"[SK_LOADER] Unknown plugin type: {plugin_type} for plugin '{name}' [{mode_label}]",
                        {"plugin_name": name, "plugin_type": plugin_type}, level=logging.WARNING)
    except (ActionCredentialsRequired, M365PolicyError):
        raise
    except Exception as e:
        log_event(f"[SK_LOADER] Error discovering plugin types for {mode_label} mode: {e}", {"error": str(e)}, level=logging.ERROR, exceptionTraceback=True)

def load_user_semantic_kernel(kernel: Kernel, settings, user_id: str, redis_client):
    debug_print(f"[SK_LOADER] Per-user Semantic Kernel mode enabled. Loading user-specific plugins and agents.")
    log_event("[SK_LOADER] Per-user Semantic Kernel mode enabled. Loading user-specific plugins and agents.",
        level=logging.INFO
    )
    
    # Early check: Get user settings to see if agents are enabled and if an agent is selected
    user_settings = get_user_settings(user_id).get('settings', {})
    enable_agents = user_settings.get('enable_agents', True)  # Default to True for backward compatibility
    
    # Check if request has forced agent enablement (e.g., retry with specific agent)
    # import g here as it is not used in global mode
    from flask import g
    force_enable_agents = getattr(g, 'force_enable_agents', False)
    request_agent_info = getattr(g, 'request_agent_info', None)
    request_agent_name = getattr(g, 'request_agent_name', None)
    
    if force_enable_agents:
        enable_agents = True
        log_event(f"[SK_LOADER] Force enabling agents due to request agent_info (agent: {request_agent_name})", level=logging.INFO)
    
    selected_agent = user_settings.get('selected_agent')
    
    # Override selected_agent if request specifies one
    if request_agent_info:
        if not isinstance(request_agent_info, dict):
            request_agent_info = {"name": request_agent_info}
        selected_agent = request_agent_info
        log_event(f"[SK_LOADER] Using agent from request: {request_agent_info}", level=logging.INFO)
    
    # If agents are disabled or no agent is selected, skip agent loading entirely
    if not enable_agents:
        print(f"[SK_LOADER] User {user_id} has agents disabled. Proceeding in model-only mode.")
        log_event(f"[SK_LOADER] User {user_id} has agents disabled. Proceeding in model-only mode.", level=logging.INFO)
        # Still load core plugins for basic functionality
        load_core_plugins_only(kernel, settings)
        return kernel, None
        
    if not selected_agent:
        print(f"[SK_LOADER] User {user_id} has no agent selected. Proceeding in model-only mode.")
        log_event(f"[SK_LOADER] User {user_id} has no agent selected. Proceeding in model-only mode.", level=logging.INFO)
        # Still load core plugins for basic functionality
        load_core_plugins_only(kernel, settings)
        return kernel, None
    
    # Ensure migration is complete (will migrate any remaining legacy data)
    ensure_agents_migration_complete(user_id)
    agents_cfg = get_personal_agents(user_id)

    print(f"[SK_LOADER] User settings found {len(agents_cfg)} agents for user '{user_id}'")

    # Always mark user agents as is_global: False
    for agent in agents_cfg:
        agent['is_global'] = False

    # Load group agents for user's active group (if any)
    active_group_id = get_optional_active_group(user_id)
    if active_group_id:
        group_agents = get_group_agents(active_group_id)
        if group_agents:
            print(f"[SK_LOADER] Found {len(group_agents)} group agents for active group '{active_group_id}'")
            # Badge group agents with group metadata
            for group_agent in group_agents:
                group_agent['is_global'] = False
                group_agent['is_group'] = True
            agents_cfg.extend(group_agents)
            print(f"[SK_LOADER] After merging group agents: {len(agents_cfg)} total agents")
        else:
            print(f"[SK_LOADER] No group agents found for active group '{active_group_id}'")
    else:
        log_event("[SK_LOADER] No authorized active group; skipping optional group agents.",
                  extra={"user_id": user_id}, level=logging.INFO)

    # Append selected group agent (if any) to the candidate list so downstream selection logic can resolve it
    selected_agent_data = selected_agent if isinstance(selected_agent, dict) else {}
    selected_agent_is_global = selected_agent_data.get('is_global', False)
    selected_agent_is_group = selected_agent_data.get('is_group', False)
    selected_agent_group_id = selected_agent_data.get('group_id')
    conversation_group_id = getattr(g, "conversation_group_id", None)
    allow_user_agents = settings.get('allow_user_agents', False)
    allow_group_agents = settings.get('allow_group_agents', False)

    if not is_selected_agent_scope_enabled(settings, selected_agent_data):
        if selected_agent_is_group:
            log_event(
                "[SK_LOADER] Group agents are disabled; skipping group agent load.",
                level=logging.WARNING,
                extra={
                    'agent_name': selected_agent_data.get('name'),
                    'allow_group_agents': allow_group_agents,
                    'is_global': selected_agent_is_global,
                }
            )
        else:
            log_event(
                "[SK_LOADER] User agents are disabled; skipping personal agent load.",
                level=logging.WARNING,
                extra={
                    'agent_name': selected_agent_data.get('name'),
                    'allow_user_agents': allow_user_agents,
                    'is_global': selected_agent_is_global,
                }
            )
        load_core_plugins_only(kernel, settings)
        return kernel, None

    effective_group_id = None
    if selected_agent_is_group:
        selected_group_id = str(selected_agent_data.get('group_id') or '').strip()
        conversation_scope_group_id = str(conversation_group_id or '').strip()

        if conversation_scope_group_id and selected_group_id and conversation_scope_group_id != selected_group_id:
            debug_print(
                f"[SK_LOADER] Group agent scope mismatch. conversation_group_id={conversation_scope_group_id}, selected_group_id={selected_group_id}."
            )
            log_event(
                "[SK_LOADER] Group agent scope mismatch between conversation and selection.",
                level=logging.ERROR,
                extra={
                    'conversation_group_id': conversation_scope_group_id,
                    'selected_group_id': selected_group_id,
                    'agent_name': selected_agent_data.get('name')
                }
            )
            load_core_plugins_only(kernel, settings)
            return kernel, None

        effective_group_id = conversation_scope_group_id or selected_group_id
        if not effective_group_id:
            try:
                effective_group_id = require_active_group(user_id)
                log_event(
                    "[SK_LOADER] Group agent scope missing from selection; falling back to active group.",
                    level=logging.WARNING,
                    extra={'agent_name': selected_agent_data.get('name')}
                )
            except ValueError as err:
                debug_print(f"[SK_LOADER] No group scope available while loading group agent: {err}")
                log_event(
                    "[SK_LOADER] Group agent selected but no group scope could be resolved.",
                    level=logging.ERROR,
                    extra={'agent_name': selected_agent_data.get('name')}
                )
                load_core_plugins_only(kernel, settings)
                return kernel, None

        try:
            assert_group_role(
                user_id,
                effective_group_id,
                allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
            )
        except LookupError as err:
            debug_print(f"[SK_LOADER] Group {effective_group_id} not found while loading group agent: {err}")
            log_event(
                "[SK_LOADER] Group agent selected but referenced group no longer exists.",
                level=logging.ERROR,
                extra={'group_id': effective_group_id, 'agent_name': selected_agent_data.get('name')}
            )
            load_core_plugins_only(kernel, settings)
            return kernel, None
        except PermissionError as err:
            debug_print(f"[SK_LOADER] User {user_id} is not authorized for group {effective_group_id}: {err}")
            log_event(
                "[SK_LOADER] Group agent selected but user is not authorized for the resolved group.",
                level=logging.ERROR,
                extra={'group_id': effective_group_id, 'agent_name': selected_agent_data.get('name')}
            )
            load_core_plugins_only(kernel, settings)
            return kernel, None

        selected_agent_data['group_id'] = effective_group_id

        if effective_group_id:
            agent_identifier = selected_agent_data.get('id') or selected_agent_data.get('name')
            group_agent_cfg = None
            if agent_identifier:
                group_agent_cfg = get_group_agent(effective_group_id, agent_identifier)
            if not group_agent_cfg:
                # Fallback: search by name across group agents if ID lookup failed
                for candidate in get_group_agents(effective_group_id):
                    if candidate.get('name') == selected_agent_data.get('name'):
                        group_agent_cfg = candidate
                        break

            if group_agent_cfg:
                group_agent_cfg['is_global'] = False
                group_agent_cfg['is_group'] = True
                group_agent_cfg.setdefault('group_id', effective_group_id)
                group_agent_cfg['group_name'] = selected_agent_data.get('group_name')
                if not any(
                    agent.get('id') == group_agent_cfg.get('id')
                    or (
                        agent.get('name') == group_agent_cfg.get('name')
                        and bool(agent.get('is_group', False))
                        and str(agent.get('group_id') or '') == str(effective_group_id)
                    )
                    for agent in agents_cfg
                ):
                    agents_cfg.append(group_agent_cfg)
                log_event(
                    f"[SK_LOADER] Added group agent '{group_agent_cfg.get('name')}' from group {effective_group_id} to candidate list.",
                    level=logging.INFO
                )
            else:
                log_event(
                    f"[SK_LOADER] Selected group agent '{selected_agent_data.get('name')}' not found for group {effective_group_id}.",
                    level=logging.WARNING
                )

    # PATCH: Merge global agents if enabled
    merge_global = settings.get('merge_global_semantic_kernel_with_workspace', False)
    print(f"[SK_LOADER] merge_global_semantic_kernel_with_workspace: {merge_global}")
    if merge_global:
        global_agents = get_global_agents()
        print(f"[SK_LOADER] Found {len(global_agents)} global agents to merge")
        # Mark global agents
        for agent in global_agents:
            agent['is_global'] = True
        
        # Use unique keys to prevent name conflicts between personal and global agents
        # This allows both personal and global agents with same name to coexist
        all_agents = {}
        
        # Add global agents first with 'global_' prefix
        for agent in global_agents:
            key = f"global_{agent['name']}"
            all_agents[key] = agent
            
        # Add workspace agents with scoped prefixes
        for agent in agents_cfg:
            prefix = "group" if agent.get('is_group') else "personal"
            scoped_name = agent.get('name') or agent.get('id') or 'unnamed'
            key = f"{prefix}_{scoped_name}"
            all_agents[key] = agent
            
        agents_cfg = list(all_agents.values())
        print(f"[SK_LOADER] After merging: {len(agents_cfg)} total agents")
        debug_print(f"[SK_LOADER] Merged agents: {[(a.get('name'), a.get('is_global', False)) for a in agents_cfg]}")
        log_event(f"[SK_LOADER] Merged global agents into per-user agents: {[a.get('name') for a in agents_cfg]}", level=logging.INFO)

    log_event(f"[SK_LOADER] Found {len(agents_cfg)} agents for user '{user_id}'.",
        extra={
            "user_id": user_id,
            "agents_count": len(agents_cfg),
            "agents": agents_cfg
        },
        level=logging.INFO)
    # Ensure migration is complete (will migrate any remaining legacy data)
    ensure_actions_migration_complete(user_id)
    plugin_manifests = _get_governed_personal_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
        
    # PATCH: Merge global plugins if enabled
    if merge_global:
        global_plugins = _get_governed_global_plugin_manifests(user_id, return_type=SecretReturnType.NAME)
        # User plugins take precedence
        all_plugins = {p.get('name'): p for p in plugin_manifests}
        all_plugins.update({p.get('name'): p for p in global_plugins})
        plugin_manifests = list(all_plugins.values())
        log_event(f"[SK_LOADER] Merged global plugins into per-user plugins: {[p.get('name') for p in plugin_manifests]}", level=logging.INFO)
    
    # DON'T load all user plugins globally - only load core plugins for per-user mode
    # Agent-specific plugins will be loaded by the agent itself based on actions_to_load
    # Only load core Semantic Kernel plugins here
    load_agent_core_plugins(kernel, settings, construction_profile="per-user")

    # Get selected agent from user settings (this still needs to be in user settings for UI state)
    user_settings = get_user_settings(user_id).get('settings', {})
    selected_agent = user_settings.get('selected_agent')
    if request_agent_info:
        selected_agent = request_agent_info if isinstance(request_agent_info, dict) else {"name": request_agent_info}
    debug_print(f"[SK_LOADER] User settings selected_agent: {selected_agent}")
    debug_print(f"[SK_LOADER] Type of selected_agent: {type(selected_agent)}")
    if isinstance(selected_agent, dict):
        selected_agent_name = selected_agent.get('name')
        selected_agent_id = selected_agent.get('id')
        is_global_flag = selected_agent.get('is_global', False)
        is_group_flag = selected_agent.get('is_group', False)
        selected_agent_group_id = selected_agent.get('group_id')
        debug_print(f"[SK_LOADER] Selected agent name: {selected_agent_name}")
        debug_print(f"[SK_LOADER] Selected agent is_global flag: {is_global_flag}")
        debug_print(f"[SK_LOADER] Selected agent is_group flag: {is_group_flag}")
        debug_print(f"[SK_LOADER] Selected agent group_id: {selected_agent_group_id}")
    else:
        debug_print(f"[SK_LOADER] User {user_id} selected_agent is not a dict: {selected_agent}. Using None.")
        log_event(
            f"[SK_LOADER] User {user_id} selected_agent is not a dict: {selected_agent}. Using None.",
            level=logging.ERROR
        )
        selected_agent_name = None
        selected_agent_id = None
        is_global_flag = False
        is_group_flag = False
        selected_agent_group_id = None
    debug_print(f"[SK_LOADER] Selected agent name: {selected_agent_name}")
    debug_print(f"[SK_LOADER] Selected agent global flag: {is_global_flag}")
    agent_cfg = None
    # Try user-selected agent
    if selected_agent_name:
        debug_print(
            f"[SK_LOADER] Looking for agent named '{selected_agent_name}' with is_global={is_global_flag}, is_group={is_group_flag}"
        )
        debug_print(
            f"[SK_LOADER] Available agents: [{', '.join([str({'name': a.get('name'), 'is_global': a.get('is_global', False), 'is_group': a.get('is_group', False), 'group_id': a.get('group_id')}) for a in agents_cfg])}]"
        )

        found = find_agent_by_scope(agents_cfg, {
            "name": selected_agent_name,
            "id": selected_agent_id,
            "is_global": is_global_flag,
            "is_group": is_group_flag,
            "group_id": selected_agent_group_id
        })
        if found:
            debug_print(f"[SK_LOADER] User {user_id} Found scoped match for agent: {selected_agent_name}")
            agent_cfg = found
        else:
            debug_print(f"[SK_LOADER] User {user_id} NO agent found matching user-selected agent: {selected_agent_name}")
        
        #TODO: Fix this logging
        if found:
            print(f"[SK_LOADER] User {user_id} Found user-selected agent: {selected_agent_name}")
            logging.debug(f"[SK_LOADER] User {user_id} Found user-selected agent: {selected_agent_name}")
            agent_cfg = found
        else:
            print(f"[SK_LOADER] User {user_id} No agent found matching user-selected agent: {selected_agent_name}")
            log_event(
                f"[SK_LOADER] User {user_id} No agent found matching user-selected agent: {selected_agent_name}",
                level=logging.WARNING
            )
    # If not found, try global selected agent
    if agent_cfg is None:
        print(f"[SK_LOADER] User {user_id} No user-selected agent found. Trying global selected agent.")
        logging.debug(f"[SK_LOADER] User {user_id} No user-selected agent found. Trying global selected agent.")
        global_selected_agent_info = settings.get('global_selected_agent')
        print(f"[SK_LOADER] Global selected agent info: {global_selected_agent_info}")
        if global_selected_agent_info:
            global_selected_agent_name = global_selected_agent_info.get('name')
            found = next((a for a in agents_cfg if a.get('name') == global_selected_agent_name), None)
            if found:
                print(f"[SK_LOADER] User {user_id} Found global selected agent: {global_selected_agent_name}")
                logging.debug(f"[SK_LOADER] User {user_id} Found global selected agent: {global_selected_agent_name}")
                agent_cfg = found
            else:
                print(f"[SK_LOADER] User {user_id} No agent found matching global selected agent: {global_selected_agent_name}")
                log_event(
                    f"[SK_LOADER] User {user_id} No agent found matching global selected agent: {global_selected_agent_name}",
                    level=logging.WARNING
                )

    # If still not found, stop here instead of masking the loading issue with a fallback.
    if agent_cfg is None and agents_cfg:
        debug_print(f"[SK_LOADER] User {user_id} Agent selection final status: agent_cfg is None")
        debug_print(f"[SK_LOADER] User {user_id} Available agents: {[{a.get('name'): a.get('is_global', False)} for a in agents_cfg]}")
        debug_print(f"[SK_LOADER] User {user_id} Requested agent: '{selected_agent_name}' with is_global={is_global_flag}")
        print(f"[SK_LOADER] User {user_id} No agent selected. Proceeding in model-only mode - no agents loaded.")
        log_event(
            f"[SK_LOADER] User {user_id} No agent selected. Proceeding in model-only mode - no agents loaded.",
            level=logging.INFO
        )
        return kernel, None
        
    if agent_cfg is None:
        debug_print(f"[SK_LOADER] User {user_id} No agents_cfg available at all - empty agent list")
        print(f"[SK_LOADER] User {user_id} No agent found to load for user. Proceeding in kernel-only mode (per-user).")
        log_event("[SK_LOADER] No agent found to load for user. Proceeding in kernel-only mode (per-user).", level=logging.INFO)
        return kernel, None
    
    debug_print(f"[SK_LOADER] User {user_id} Final agent selected: {agent_cfg.get('name')} (is_global={agent_cfg.get('is_global', False)})")
    debug_print(f"[SK_LOADER] User {user_id} Agent model: {agent_cfg.get('model', 'NOT SET')}")
    debug_print(f"[SK_LOADER] User {user_id} Agent azure_deployment: {agent_cfg.get('azure_deployment', 'NOT SET')}")
    
    print(f"[SK_LOADER] User {user_id} Loading agent: {agent_cfg.get('name')}")
    agent_type = (agent_cfg.get('agent_type') or 'local').lower()
    agent_cfg['agent_type'] = agent_type
    if agent_type == 'local':
        kernel, agent_objs = load_single_agent_for_kernel(kernel, agent_cfg, settings, g, redis_client=redis_client, mode_label="per-user", group_scope_id=effective_group_id, construction_profile="per-user")
    elif agent_type in ('aifoundry', 'new_foundry', 'foundry_workflow'):
        kernel, agent_objs = load_single_agent_for_kernel(kernel, agent_cfg, settings, g, redis_client=redis_client, mode_label="per-user", group_scope_id=effective_group_id, construction_profile="per-user")
    else:
        log_event(
            f"[SK_LOADER] Unsupported agent_type '{agent_type}' for agent '{agent_cfg.get('name')}'. Defaulting to local path.",
            level=logging.WARNING,
            extra={'agent_type': agent_type, 'agent_name': agent_cfg.get('name')}
        )
        kernel, agent_objs = load_single_agent_for_kernel(kernel, agent_cfg, settings, g, redis_client=redis_client, mode_label="per-user", group_scope_id=effective_group_id, construction_profile="per-user")
    print(f"[SK_LOADER] User {user_id} Agent loading completed. Agent objects: {type(agent_objs)} with {len(agent_objs) if agent_objs else 0} items")
    return kernel, agent_objs

def load_semantic_kernel(kernel: Kernel, settings):
    log_event("[SK_LOADER] Loading Semantic Kernel plugins...")
    log_event("[SK_LOADER] Global Semantic Kernel mode enabled. Loading global plugins and agents.", level=logging.INFO)
    
    # Conditionally load core plugins based on settings
    
    plugin_manifests = get_global_actions(return_type=SecretReturnType.NAME)
    log_event(f"[SK_LOADER] Found {len(plugin_manifests)} plugin manifests", level=logging.INFO)
    
    # --- Dynamic Plugin Type Loading (semantic_kernel_plugins) ---
    load_plugins_for_kernel(kernel, plugin_manifests, settings, mode_label="global")

# --- Agent and Service Loading ---
# region Multi-agent Orchestration
    
    agents_cfg = get_global_agents()
    enable_multi_agent_orchestration = settings.get('enable_multi_agent_orchestration', False)
    merge_global = settings.get('merge_global_semantic_kernel_with_workspace', False)
    
    log_event(f"[SK_LOADER] Configuration check - agents_cfg count: {len(agents_cfg)}, enable_multi_agent_orchestration: {enable_multi_agent_orchestration}, merge_global: {merge_global}", level=logging.INFO)
    
    # PATCH: Merge global agents if enabled
    if merge_global:
        global_agents = []
        global_selected_agent_info = settings.get('global_selected_agent')
        if global_selected_agent_info:
            global_agent = next((a for a in agents_cfg if a.get('name') == global_selected_agent_info.get('name')), None)
            if global_agent:
                # Badge as global
                global_agent = dict(global_agent)  # Copy to avoid mutating original
                global_agent['is_global'] = True
                global_agents.append(global_agent)
        # Merge global agents into agents_cfg if not already present
        merged_agents = agents_cfg.copy()
        for ga in global_agents:
            if not any(a.get('name') == ga.get('name') for a in merged_agents):
                merged_agents.append(ga)
        agents_cfg = merged_agents
        log_event(f"[SK_LOADER] Merged global agents into workspace agents: {[a.get('name') for a in agents_cfg]}", level=logging.INFO)
    # END PATCH
    
    agent_objs = None
    
    if enable_multi_agent_orchestration and len(agents_cfg) > 0:
        log_event(f"[SK_LOADER] Starting multi-agent orchestration setup with {len(agents_cfg)} agents", level=logging.INFO)
        agent_objs = {}
        orchestrator_cfg = None
        specialist_agents: list[Agent] = []
        # First pass: create all specialist agents (not orchestrator)
        for agent_cfg in agents_cfg:
            if agent_cfg.get('default_agent') or agent_cfg.get('is_default'):
                orchestrator_cfg = agent_cfg
                continue
            agent_config = resolve_agent_config(agent_cfg, settings)
            agent_config["reasoning_effort"] = agent_cfg.get("reasoning_effort", agent_config.get("reasoning_effort"))
            chat_service = None
            service_id = f"aoai-chat-{agent_config['name'].replace(' ', '').lower()}"
            agent_has_auth = bool(agent_config.get("key")) or bool(agent_config.get("token_provider"))
            if agent_config["endpoint"] and agent_has_auth and agent_config["deployment"]:
                try:
                    try:
                        chat_service = kernel.get_service(service_id=service_id)
                    except Exception:
                        log_event(
                            f"[SK_LOADER] Creating chat completion service {service_id} for agent: {agent_config['name']}",
                            {
                                "aoai_endpoint": agent_config["endpoint"],
                                "has_aoai_key": bool(agent_config.get("key")),
                                "aoai_deployment": agent_config["deployment"],
                                "agent_name": agent_config["name"],
                                "actions_to_load": agent_config.get("actions_to_load", []),
                                "apim_enabled": settings.get("enable_gpt_apim", False),
                                "endpoint_protocol": resolve_agent_endpoint_protocol(agent_config),
                            },
                            level=logging.INFO
                        )
                        chat_service = create_model_endpoint_chat_completion_service(agent_config, service_id, settings)
                        if should_apply_prompt_settings(agent_config, settings):
                            chat_service = set_prompt_settings_for_agent(chat_service, get_agent_prompt_settings_config(agent_config, settings))
                        if chat_service:
                            chat_service = wrap_workflow_chat_service(
                                chat_service,
                                build_agent_model_budget(agent_config, settings),
                                provider=agent_config.get("model_provider") or "aoai",
                            )
                            kernel.add_service(guard_chat_service(chat_service))
                except Exception as e:
                    log_event(f"[SK_LOADER] Failed to create or get AzureChatCompletion for agent: {agent_config['name']}: {e}", {"error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
            if LoggingChatCompletionAgent and chat_service:
                try:
                    if should_apply_prompt_settings(agent_config, settings):
                        if agent_config.get('max_completion_tokens', -1) > 0:
                            print(f"[SK_LOADER] Using {agent_config['max_completion_tokens']} max_completion_tokens for {agent_config['name']}")
                        chat_service = set_prompt_settings_for_agent(chat_service, get_agent_prompt_settings_config(agent_config, settings))
                    model_budget = build_agent_model_budget(agent_config, settings)
                    kwargs = {
                        "name": agent_config["name"],
                        "instructions": agent_config["instructions"],
                        "kernel": kernel,
                        "service": chat_service,
                        "description": agent_config["description"] or agent_config["name"] or "This agent can be assigned to execute tasks and be part of a conversation as a generalist.",
                        "id": agent_config.get('id') or agent_config.get('name') or f"agent_1",
                        "display_name": agent_config.get('display_name') or agent_config.get('name') or "agent",
                        "default_agent": agent_config.get("default_agent", False),
                        "deployment_name": agent_config["deployment"],
                        "azure_endpoint": agent_config["endpoint"],
                        "api_version": agent_config["api_version"],
                        "model_token_budget": model_budget,
                        "arguments": build_agent_budget_arguments(chat_service, agent_config, model_budget),
                        "function_choice_behavior": build_agent_function_choice_behavior(
                            agent_config,
                            settings,
                        ),
                    }
                    if agent_config.get("actions_to_load"):
                        kwargs["plugins"] = agent_config["actions_to_load"]
                    agent_obj = LoggingChatCompletionAgent(**kwargs)
                    
                    # PATCH: Badge global agents
                    if agent_cfg.get('is_global'):
                        agent_obj.is_global = True
                        log_event(f"[SK_LOADER] Agent '{agent_obj.name}' is marked as global.", level=logging.INFO)
                    agent_objs[agent_config["name"]] = agent_obj
                    specialist_agents.append(agent_obj)
                    log_event(
                        f"[SK_LOADER] ChatCompletionAgent initialized for agent: {agent_config['name']}",
                        {
                            "aoai_endpoint": agent_config["endpoint"],
                            "has_aoai_key": bool(agent_config.get("key")),
                            "aoai_deployment": agent_config["deployment"],
                            "agent_name": agent_config["name"],
                            "description": agent_obj.description,
                            "id": agent_obj.id
                        },
                        level=logging.INFO
                    )
                except M365PolicyError:
                    raise
                except Exception as e:
                    log_event(
                        f"[SK_LOADER] Failed to initialize ChatCompletionAgent for agent: {agent_config['name']}: {e}",
                        extra={"error": str(e), "agent_name": agent_config["name"]},
                        level=logging.ERROR,
                        exceptionTraceback=True
                    )
                    continue
            else:
                if chat_service is None:
                    log_event(
                        f"[SK_LOADER] No AzureChatCompletion service {service_id} available for agent: {agent_config['name']}",
                        extra={"agent_name": agent_config["name"]},
                        level=logging.ERROR
                    )
                log_event(
                    f"[SK_LOADER] ChatCompletionAgent or AzureChatCompletion not available for agent: {agent_config['name']}",
                    extra={"agent_name": agent_config["name"], },
                    level=logging.WARNING
                )
                continue
        # Now create the orchestrator agent from the default agent
        if orchestrator_cfg:
            try:
                orchestrator_config = resolve_agent_config(orchestrator_cfg, settings)
                service_id = f"aoai-chat-{orchestrator_config['name']}"
                chat_service = None
                orchestrator_has_auth = bool(orchestrator_config.get("key")) or bool(orchestrator_config.get("token_provider"))
                if orchestrator_config["endpoint"] and orchestrator_has_auth and orchestrator_config["deployment"]:
                    try:
                        chat_service = kernel.get_service(service_id=service_id)
                    except Exception:
                        log_event(
                            f"[SK_LOADER] Creating chat completion service {service_id} for orchestrator agent: {orchestrator_config['name']}",
                            {
                                "aoai_endpoint": orchestrator_config["endpoint"],
                                "aoai_key": f"{orchestrator_config['key'][:3]}..." if orchestrator_config["key"] else None,
                                "aoai_deployment": orchestrator_config["deployment"],
                                "agent_name": orchestrator_config["name"],
                                "service_id": service_id or None,
                                "apim_enabled": settings.get("enable_gpt_apim", False),
                                "endpoint_protocol": resolve_agent_endpoint_protocol(orchestrator_config),
                            },
                            level=logging.INFO
                        )
                        chat_service = create_model_endpoint_chat_completion_service(orchestrator_config, service_id, settings)
                        if should_apply_prompt_settings(orchestrator_config, settings):
                            chat_service = set_prompt_settings_for_agent(
                                chat_service, get_agent_prompt_settings_config(orchestrator_config, settings),
                            )
                        if chat_service:
                            chat_service = wrap_workflow_chat_service(
                                chat_service,
                                build_agent_model_budget(orchestrator_config, settings),
                                provider=orchestrator_config.get("model_provider") or "aoai",
                            )
                            kernel.add_service(guard_chat_service(chat_service))
                if not chat_service:
                    raise RuntimeError(f"[SK Loader] No AzureChatCompletion service available for orchestrator agent '{orchestrator_config['name']}'")

                PromptExecutionSettingsClass = chat_service.get_prompt_execution_settings_class()
                prompt_settings = PromptExecutionSettingsClass()
                num_agents = len(specialist_agents)
                max_rounds = num_agents * (settings.get('max_rounds_per_agent', 1) or 1)
                if max_rounds % 2 == 0:
                    max_rounds += 1
                manager = SCGroupChatManager(
                    max_rounds=max_rounds,
                    prompt_execution_settings=prompt_settings)
                log_event(
                    f"[SK_LOADER] SCGroupChatManager created for orchestrator agent: {orchestrator_cfg.get('name')}",
                    {
                        "orchestrator_name": orchestrator_cfg.get('name'),
                        "num_specialist_agents": num_agents,
                        "max_rounds": max_rounds
                    },
                    level=logging.INFO
                )
                # Use Application Insights logger if available, else fallback to root logger
                try:
                    ai_logger = get_appinsights_logger()
                except Exception:
                    ai_logger = None
                fallback_logger = logging.getLogger()
                orchestrator_logger = ai_logger or fallback_logger
                orchestrator_desc = orchestrator_cfg.get("description") or orchestrator_cfg.get("name") or "No description provided"
                log_event(
                    f"[SK_LOADER] Creating OrchestratorAgent: {orchestrator_cfg.get('name')}",
                    {
                        "orchestrator_name": orchestrator_cfg.get('name'),
                        "description": orchestrator_desc,
                        "specialist_agents": [a.name for a in specialist_agents]
                    },
                    level=logging.INFO
                )
                orchestrator = OrchestratorAgent(
                    members=specialist_agents,
                    manager=manager,
                    name=orchestrator_cfg.get("name"),
                    description=orchestrator_desc,
                    input_transform=None,
                    output_transform=None,
                    agent_response_callback=None,
                    streaming_agent_response_callback=None,
                    agent_router=None,
                    scratchpad=None,
                    logger=orchestrator_logger,
                )
                # Ensure the orchestrator agent has an 'id' attribute for downstream use (fallback to name or generated value)
                orchestrator.id = orchestrator_config.get('id') or orchestrator_config.get('name') or "orchestrator"
                agent_objs[orchestrator_cfg.get("name")] = orchestrator
                log_event(
                    f"[SK_LOADER] OrchestratorAgent initialized: {orchestrator_cfg.get('name')}",
                    {
                        "orchestrator_id": orchestrator.id,
                        "orchestrator_name": orchestrator_cfg.get('name'),
                        "description": orchestrator_desc
                    },
                    level=logging.INFO
                )
            except M365PolicyError:
                raise
            except Exception as e:
                log_event(f"[SK_LOADER] Failed to initialize OrchestratorAgent: {e}", {"error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
# region Single-agent orchestration
    else:
        log_event(f"[SK_LOADER] Multi-agent orchestration check: enable_multi_agent_orchestration={enable_multi_agent_orchestration}, agents_cfg_count={len(agents_cfg)}", level=logging.INFO)
        
        if enable_multi_agent_orchestration:
            # Multi-agent orchestration is enabled but no agents defined
            log_event("[SK_LOADER] Multi-agent orchestration is enabled but no agents defined in settings.", level=logging.WARNING)
        else:
            log_event("[SK_LOADER] Multi-agent orchestration is disabled in settings.", level=logging.INFO)
        # PATCH: Use global_selected_agent for single-agent mode
        agents_cfg = get_global_agents()
        global_selected_agent_cfg = None
        global_selected_agent_info = settings.get('global_selected_agent')
        
        log_event(f"[SK_LOADER] Single-agent mode - agents_cfg count: {len(agents_cfg)}, global_selected_agent_info: {global_selected_agent_info}", level=logging.INFO)
        
        if global_selected_agent_info:
            global_selected_agent_cfg = next((a for a in agents_cfg if a.get('name') == global_selected_agent_info.get('name')), None)
            if not global_selected_agent_cfg:
                log_event(f"[SK_LOADER] global_selected_agent name '{global_selected_agent_info.get('name')}' not found in semantic_kernel_agents. Fallback to first agent.", level=logging.WARNING)
                if agents_cfg:
                    global_selected_agent_cfg = agents_cfg[0]
            else:
                log_event(f"[SK_LOADER] Found global_selected_agent config: {global_selected_agent_cfg.get('name')}", level=logging.INFO)
        else:
            if agents_cfg:
                global_selected_agent_cfg = agents_cfg[0]
                log_event(f"[SK_LOADER] No global_selected_agent_info, using first agent: {global_selected_agent_cfg.get('name')}", level=logging.INFO)
                
        if global_selected_agent_cfg:
            log_event(f"[SK_LOADER] Using global_selected_agent: {global_selected_agent_cfg.get('name')}", level=logging.INFO)
            agent_type = (global_selected_agent_cfg.get('agent_type') or 'local').lower()
            global_selected_agent_cfg['agent_type'] = agent_type
            if agent_type == 'local':
                kernel, agent_objs = load_single_agent_for_kernel(kernel, global_selected_agent_cfg, settings, builtins, redis_client=None, mode_label="global", construction_profile="global")
            elif agent_type in ('aifoundry', 'new_foundry', 'foundry_workflow'):
                kernel, agent_objs = load_single_agent_for_kernel(kernel, global_selected_agent_cfg, settings, builtins, redis_client=None, mode_label="global", construction_profile="global")
            else:
                log_event(
                    f"[SK_LOADER] Unsupported agent_type '{agent_type}' for global agent '{global_selected_agent_cfg.get('name')}'. Defaulting to local path.",
                    level=logging.WARNING,
                    extra={'agent_type': agent_type, 'agent_name': global_selected_agent_cfg.get('name')}
                )
                kernel, agent_objs = load_single_agent_for_kernel(kernel, global_selected_agent_cfg, settings, builtins, redis_client=None, mode_label="global", construction_profile="global")
            log_event(f"[SK_LOADER] load_single_agent_for_kernel returned agent_objs: {type(agent_objs)} with {len(agent_objs) if agent_objs else 0} agents", level=logging.INFO)
        else:
            log_event("[SK_LOADER] No global_selected_agent found. Proceeding in kernel-only mode.", level=logging.WARNING)
            agent_objs = None
            # Optionally, register a global AzureChatCompletion service if config is present in settings
            gpt_model_obj = settings.get('gpt_model', {})
            selected_model = gpt_model_obj.get('selected', [{}])[0] if gpt_model_obj.get('selected') else {}
            endpoint = settings.get("azure_openai_gpt_endpoint") or selected_model.get("endpoint")
            key = settings.get("azure_openai_gpt_key") or selected_model.get("key")
            deployment = settings.get("azure_openai_gpt_deployment") or selected_model.get("deploymentName")
            api_version = settings.get("azure_openai_gpt_api_version") or selected_model.get("api_version")
            if AzureChatCompletion and endpoint and key and deployment:
                apim_enabled = settings.get("enable_gpt_apim", False)
                if apim_enabled:
                    chat_service = AzureChatCompletion(
                            service_id=f"aoai-chat-global",
                            deployment_name=deployment,
                            endpoint=endpoint,
                            api_key=key,
                            api_version=api_version,
                            # default_headers={"Ocp-Apim-Subscription-Key": key}
                    )
                    kernel.add_service(guard_chat_service(chat_service))
                else:
                    chat_service = AzureChatCompletion(
                            service_id=f"aoai-chat-global",
                            deployment_name=deployment,
                            endpoint=endpoint,
                            api_key=key,
                            api_version=api_version,
                            # default_headers={"Ocp-Apim-Subscription-Key": key}
                        )
                    kernel.add_service(guard_chat_service(chat_service))
                log_event(
                    f"[SK_LOADER] Azure OpenAI chat completion service registered (kernel-only mode)",
                    {
                        "aoai_endpoint": endpoint,
                        "aoai_key": f"{key[:3]}..." if key else None,
                        "aoai_deployment": deployment,
                        "agent_name": None,
                        "apim_enabled": apim_enabled
                    },
                    level=logging.INFO
                )

    # Return both kernel and all agents (including orchestrator) for use in the app
    log_event(f"[SK_LOADER] load_semantic_kernel final return - agent_objs: {type(agent_objs)} with {len(agent_objs) if agent_objs else 0} agents", level=logging.INFO)
    if agent_objs:
        agent_names = list(agent_objs.keys()) if isinstance(agent_objs, dict) else [getattr(agent, 'name', 'unnamed') for agent in agent_objs]
        log_event(f"[SK_LOADER] Returning agent names: {agent_names}", level=logging.INFO)
    else:
        log_event("[SK_LOADER] Returning None for agent_objs", level=logging.WARNING)
    return kernel, agent_objs


def load_multi_agent_for_kernel(kernel: Kernel, settings):
    return None, None

def set_prompt_settings_for_agent(chat_service, agent_config: dict):
    """
    Update the chat_service's prompt execution settings by merging agent_config overrides
    into the existing settings. No prompt_settings argument is needed; all defaults are read
    from the chat_service itself.
    """
    if not (chat_service and agent_config):
        return

    PromptExecutionSettingsClass = chat_service.get_prompt_execution_settings_class()

    # Try to get an existing settings object from the service
    existing = getattr(chat_service, "prompt_execution_settings", None)
    if existing is None and hasattr(chat_service, "instantiate_prompt_execution_settings"):
        try:
            existing = chat_service.instantiate_prompt_execution_settings()
        except Exception:
            existing = None

    # Convert/normalize existing settings into the concrete class if needed
    if existing:
        try:
            prompt_exec_settings = PromptExecutionSettingsClass.from_prompt_execution_settings(existing)
        except Exception:
            prompt_exec_settings = PromptExecutionSettingsClass()
    else:
        prompt_exec_settings = PromptExecutionSettingsClass()

    # Utility to pick an override from agent_config (None means no override)
    def pick(key):
        return agent_config.get(key, None)

    # Handle token fields - prefer agent_config max_completion_tokens then max_tokens
    desired_tokens = pick("max_completion_tokens")
    if desired_tokens is None:
        desired_tokens = pick("max_tokens")

    model_fields = getattr(PromptExecutionSettingsClass, "model_fields", {})
    if desired_tokens is not None:
        try:
            desired_tokens = int(desired_tokens)
        except Exception:
            desired_tokens = None
    if desired_tokens and desired_tokens > 0:
        # This includes reasoning tokens in addition to response tokens. max_tokens is ONLY response tokens.
        if "max_completion_tokens" in model_fields:
            setattr(prompt_exec_settings, "max_completion_tokens", desired_tokens)
        if "max_tokens" in model_fields:
            setattr(prompt_exec_settings, "max_tokens", desired_tokens)

    chat_service.get_prompt_execution_settings_class()

    # Common numeric settings
    for fld in ("temperature", "top_p", "frequency_penalty", "presence_penalty"):
        val = pick(fld)
        if val is not None:
            try:
                setattr(prompt_exec_settings, fld, val)
            except Exception:
                # pass this to prevent additional future agent types from potentially failing
                pass

    # stop sequences -> map to 'stop' which OpenAI expects
    stop_seqs = pick("stop_sequences") or pick("stop")
    if stop_seqs is not None:
        try:
            setattr(prompt_exec_settings, "stop", stop_seqs)
        except Exception:
            # pass this to prevent additional future agent types from potentially failing
            pass
    
    # Reasoning effort - only add if not 'none' or empty
    reasoning_effort = pick("reasoning_effort")
    if reasoning_effort and reasoning_effort != "none" and "reasoning_effort" in model_fields:
        try:
            setattr(prompt_exec_settings, "reasoning_effort", reasoning_effort)
            print(f"[SK_LOADER] Set reasoning_effort={reasoning_effort} for agent: {agent_config.get('name')}")
        except Exception as e:
            print(f"[SK_LOADER] Failed to set reasoning_effort for agent {agent_config.get('name')}: {e}")
            pass
    
    if hasattr(prompt_exec_settings, 'function_choice_behavior'):
        if getattr(prompt_exec_settings, 'function_choice_behavior', None) is None:
            try:
                prompt_exec_settings.function_choice_behavior = build_agent_function_choice_behavior(
                    agent_config,
                    agent_config,
                )
            except Exception:
                # pass this to prevent additional future agent types from potentially failing
                pass
    else:
        print(f"[SK_LOADER] function_choice_behavior attribute not found in prompt execution settings for agent: {agent_config.get('name')}")

    # Apply settings back to service (prefer explicit setter, do NOT set attribute if not supported)
    if hasattr(chat_service, "set_prompt_execution_settings"):
        try:
            chat_service.set_prompt_execution_settings(prompt_exec_settings)
        except Exception as e:
            # Log error but do not set attribute directly to avoid Pydantic validation errors
            log_event(f"[SK_LOADER] Failed to set prompt execution settings via setter: {e}", level=logging.ERROR, exceptionTraceback=True)
    # Do not set prompt_execution_settings as an attribute if not supported by the service
    
    # Store reasoning_effort info for retry logic
    if hasattr(chat_service, '_agent_config'):
        chat_service._agent_config = agent_config
    
    return chat_service


def handle_agent_reasoning_error(chat_service, error, agent_config):
    """
    Handle reasoning_effort errors by retrying without the parameter.
    Similar to the retry logic in route_backend_chats.py for direct GPT calls.
    
    Args:
        chat_service: The AzureChatCompletion service
        error: The exception that occurred
        agent_config: The agent configuration dict
        
    Returns:
        bool: True if reasoning_effort was removed and service updated, False otherwise
    """
    error_str = str(error).lower()
    has_reasoning = agent_config.get("reasoning_effort") and agent_config.get("reasoning_effort") != "none"
    
    # Check if error is related to reasoning_effort parameter
    if has_reasoning and (
        'reasoning_effort' in error_str or 
        'unrecognized request argument' in error_str or
        'invalid_request_error' in error_str
    ):
        print(f"[SK_LOADER] Reasoning effort not supported by model, retrying without reasoning_effort for agent: {agent_config.get('name')}")
        
        # Remove reasoning_effort from agent_config
        agent_config["reasoning_effort"] = ""
        
        # Update the service's prompt execution settings without reasoning_effort
        try:
            PromptExecutionSettingsClass = chat_service.get_prompt_execution_settings_class()
            existing = getattr(chat_service, "prompt_execution_settings", None)
            
            if existing:
                prompt_exec_settings = PromptExecutionSettingsClass.from_prompt_execution_settings(existing)
            else:
                prompt_exec_settings = PromptExecutionSettingsClass()
            
            # Remove reasoning_effort if it exists
            if hasattr(prompt_exec_settings, "reasoning_effort"):
                delattr(prompt_exec_settings, "reasoning_effort")
            
            # Update service settings
            if hasattr(chat_service, "set_prompt_execution_settings"):
                chat_service.set_prompt_execution_settings(prompt_exec_settings)
            
            return True
        except Exception as update_error:
            print(f"[SK_LOADER] Failed to remove reasoning_effort: {update_error}")
            return False
    
    return False
