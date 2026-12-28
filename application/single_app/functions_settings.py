# functions_settings.py

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
import hashlib
import logging
import re
import threading
from urllib.parse import urlparse, urlsplit, urlunsplit

import requests
from flask import g, has_request_context, jsonify, request, session
from azure.core import MatchConditions

from app_settings_store import (
    AppSettingsStore,
    COSMOS_METADATA_FIELDS,
    SETTINGS_REVISION_FIELD,
    SettingsConflictError,
    SettingsUnavailableError,
)
from model_catalog_runtime import configure_catalog_provider
from model_catalog_updates import CatalogUpdates
from azure.cosmos import exceptions
from config import *
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from bs4 import BeautifulSoup
from content_screening.contracts import (
    CONTENT_SCREENING_AVAILABLE,
    ScreeningCitationsRequiredError,
    ScreeningConfigurationError,
    ScreeningConflictError,
    ScreeningError,
    ScreeningUnavailableError,
    ScreeningValidationError,
)
from functions_appinsights import log_event
from functions_web_iq_policy import get_web_search_provider, get_web_iq_config, web_iq_policy
from functions_ai_connections import (
    AIConnectionError,
    CAPABILITY_DEFINITIONS,
    EMBEDDING_SELECTION_KEY,
    IMAGE_GENERATION_CAPABILITY,
    describe_model_capabilities,
    embedding_settings_use_connections,
    normalize_model_capability_fields,
    supports_model_capability,
)
from functions_embedding_profile import (
    normalize_embedding_operation, normalize_model_embedding_operation, resolve_embedding_profile,
)
from functions_content_safety import (
    CONTENT_SAFETY_CATEGORY_KEYS,
    CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
    CONTENT_SAFETY_VIOLATION_MESSAGE_DEFAULT,
)
from functions_cosmos_throughput_defaults import get_default_cosmos_throughput_settings
from functions_document_action_defaults import get_default_document_action_capabilities
# Re-exported so callers keep importing these from functions_settings. They live
# in a leaf module because admin_settings_fields needs them and cannot import
# this one, which builds a Cosmos client at import time through config.
from functions_group_assignment_ids import (
    GROUP_WORKFLOW_ALLOWED_GROUP_ID_PARSE_DEPTH_LIMIT,  # noqa: F401 - re-exported for existing callers
    _iter_group_workflow_allowed_group_id_candidates,
    normalize_group_workflow_allowed_group_id,
    normalize_group_workflow_allowed_group_ids,
)
from functions_icon_utils import normalize_icon_payload
from functions_latest_features_nav import LATEST_FEATURES_HIDDEN_VERSION_SETTING
from functions_model_capabilities import (
    ModelTokenBudgetError,
    normalize_model_budget_overrides,
)
from functions_model_persona import (
    MODEL_PERSONA_ENABLED_FIELD,
    MODEL_PERSONA_MARKDOWN_FIELD,
    MODEL_PERSONA_TEXT_VISIBLE_FIELD,
    normalize_model_persona,
    validate_model_persona_collection_size,
)
from model_endpoint_ca_bundles import (
    CABundleRegistry, ManagedCABundle, endpoint_ca_bundle_ids, normalize_ca_bundle_reference,
)
from functions_model_endpoint_identity_header import (
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
    normalize_model_endpoint_identity_header_name,
    normalize_model_endpoint_identity_header_override,
    normalize_model_endpoint_identity_header_value_type,
)
from functions_model_endpoint_providers import (
    get_model_endpoint_provider,
    normalize_custom_endpoint_auth_type,
    normalize_custom_endpoint_url_mode,
)
from functions_mcp_server_config import INBOUND_MCP_SETTINGS_DEFAULTS, normalize_inbound_mcp_settings
from functions_model_endpoint_types import (
    DEFAULT_ANTHROPIC_VERSION,
    MODEL_ENDPOINT_API_TYPE_ANTHROPIC,
    MODEL_ENDPOINT_API_TYPE_AZURE_OPENAI,
    MODEL_ENDPOINT_PROVIDER_CUSTOM,
    get_model_endpoint_api_type,
    normalize_model_endpoint_api_type,
)
from functions_model_endpoint_urls import (
    normalize_model_endpoint_routing,
    routing_schema_version,
)
from model_endpoint_profiles import (
    get_custom_endpoint_profile, merge_profile_credential_approval,
)
from functions_model_endpoint_validation import (
    endpoint_uses_mai_chat_completions,
    normalize_model_inference_connection,
)
from functions_orchestration_timing import (
    DEFAULT_STEP_TIMEOUT_SECONDS,
    DEFAULT_TOTAL_TIMEOUT_SECONDS,
)
from functions_rate_limit import (
    RATE_LIMIT_MESSAGE_DEFAULT,
    build_rate_limit_error_payload,
    build_rate_limit_message,
)
from functions_service_health_defaults import get_default_service_health
from functions_artifact_revision_limit import (
    ARTIFACT_REVISION_LIMIT_DEFAULT,
    validate_artifact_revision_limit,
)
from functions_artifact_search import ARTIFACT_SEARCH_TYPES, validate_artifact_search_types
from platform_hooks import platform_hook
from functions_terms_of_use_config import TERMS_OF_USE_REVISION_KEY, normalize_terms_of_use_revision
from legacy_action_validation import validate_legacy_plugin_settings_update
from functions_workflow_limit_policy import (
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
    WORKFLOW_LOOP_ITEMS_DEFAULT,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT,
    WORKFLOW_REPEAT_ITERATIONS_DEFAULT,
    validate_chat_orchestration_max_workflow_handoffs_per_day,
    validate_chat_orchestration_max_workflows_per_user,
    validate_chat_orchestration_workflow_run_wait_max_seconds,
    validate_workflow_max_loop_items,
    validate_workflow_max_repeat_iterations,
    validate_workflow_min_schedule_interval_seconds,
)
import admin_settings_secret_utils as _secret_utils
import app_settings_cache
import copy
import os
import json
import secrets
import uuid
from support_menu_config import (
    get_default_support_latest_features_visibility,
    has_visible_support_latest_features,
    normalize_support_latest_features_visibility,
)

# Names other modules take through `from functions_settings import *`. Keep this list exact:
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "AGENTS_PAGE_PROMOTED_POPULAR_TAG_LABEL_DEFAULT",
    "CHAT_COMPLETION_AUDIO_SOUND_IDS",
    "CONTENT_UNDERSTANDING_API_VERSION_DEFAULT",
    "CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT",
    "CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT",
    "DOCUMENT_INTELLIGENCE_MANUAL_EXTRACTION_MODES",
    "EMBEDDING_CHARS_PER_TOKEN",
    "EMBEDDING_CHUNK_UTILIZATION",
    "EMBEDDING_CONTEXT_FALLBACK_TOKENS",
    "EXTRACTION_ENGINE_CONTENT_UNDERSTANDING",
    "EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE",
    "FONT_SIZE_PREFERENCES",
    "WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT",
    "add_search_to_history",
    "build_migrated_model_endpoints_from_legacy",
    "clear_user_search_history",
    "coerce_multi_model_endpoint_enablement",
    "configure_application_cache",
    "configure_model_catalog_runtime",
    "enabled_required",
    "get_application_update_status",
    "get_chunk_size_cap",
    "get_chunk_size_caps_by_key",
    "get_chunk_size_config",
    "get_chunk_size_defaults",
    "get_document_intelligence_auto_sample_pages",
    "get_effective_document_intelligence_pdf_image_extraction_mode",
    "get_embedding_safe_chunk_characters",
    "get_embedding_safe_chunk_words",
    "get_model_endpoint_default_custom_authority",
    "get_model_endpoint_management_cloud_for_environment",
    "get_rate_limit_message",
    "get_settings",
    "get_user_search_history",
    "get_user_settings",
    "has_chat_file_upload_app_role",
    "invalidate_user_settings_caches",
    "is_admin_review_assistant_enabled",
    "is_chat_file_upload_enabled_for_user",
    "is_content_understanding_supported_environment",
    "is_enhanced_extraction_enabled",
    "is_group_workflows_enabled_for_group",
    "is_group_workspace_file_download_enabled",
    "is_mixed_source_chat_search_enabled",
    "is_mixed_source_conversation_continuity_enabled",
    "is_mixed_source_relevance_candidates_enabled",
    "is_personal_workspace_file_download_enabled",
    "is_public_workspace_file_download_enabled",
    "is_tabular_processing_enabled",
    "is_user_workflows_enabled_for_user",
    "is_workflow_assistant_enabled_for_user",
    "merge_model_endpoint_payload",
    "merge_model_endpoints_with_existing",
    "normalize_agents_page_promoted_popular_agents",
    "normalize_agents_page_promoted_popular_order",
    "normalize_agents_page_promoted_popular_tag_label",
    "normalize_content_understanding_analyzer_id",
    "normalize_content_understanding_api_version",
    "normalize_content_understanding_authentication_type",
    "normalize_content_understanding_endpoint",
    "normalize_document_intelligence_auto_sample_pages",
    "normalize_document_intelligence_manual_extraction_mode",
    "normalize_document_intelligence_pdf_image_extraction_mode",
    "normalize_file_download_allowed_group_ids",
    "normalize_file_download_allowed_public_workspace_ids",
    "normalize_file_sync_allowed_group_ids",
    "normalize_file_sync_allowed_public_workspace_ids",
    "normalize_key_vault_reminder_settings",
    "normalize_model_endpoint_identity_header_settings",
    "normalize_model_endpoints",
    "normalize_model_response_length",
    "normalize_model_response_length_from_model",
    "normalize_office_embedded_image_max_per_document",
    "normalize_office_embedded_image_min_pixels",
    "normalize_public_workspace_display_name",
    "read_user_settings_snapshot",
    "redact_admin_settings_secrets_for_form",
    "resolve_admin_settings_secret_value",
    "resolve_default_model_selection",
    "resolve_model_endpoint_foundry_scope",
    "sanitize_model_endpoints_for_frontend",
    "sanitize_settings_for_logging",
    "sanitize_settings_for_user",
    "save_model_catalog_change",
    "update_settings",
    "update_user_settings",
    "validate_model_endpoint_ca_choices",
]


USER_SETTINGS_REQUEST_CACHE_ATTR = "simplechat_user_settings_request_cache"
_settings_store_init_lock = threading.Lock()
FONT_SIZE_PREFERENCES = ("xs", "s", "m", "l", "xl")
DEFAULT_FONT_SIZE_PREFERENCE = "m"
CHAT_COMPLETION_AUDIO_SOUND_IDS = (
    "aurora",
    "bell",
    "bloom",
    "chime",
    "crystal",
    "glimmer",
    "marimba",
    "pulse",
    "spark",
    "summit",
)
DEFAULT_CHAT_COMPLETION_AUDIO_SOUND = CHAT_COMPLETION_AUDIO_SOUND_IDS[0]
DEFAULT_CHAT_COMPLETION_AUDIO_VOLUME = 5
# Shared so the classic chat page and the V2 bootstrap payload cannot fall back to
# different wording when an administrator blanks web_search_user_notice_text.
WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT = (
    "Your current message will be sent to Microsoft Bing for web search. Conversation "
    "history is not sent for web search, but any sensitive content you paste into this "
    "message may be sent."
)
# The built-in wording when an administrator lets orchestrated searches carry
# conversation context (enable_chat_orchestration_web_search_context, from 1.0.93).
WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT = (
    "Your message will be sent to Microsoft Bing for web search. When Chat Orchestration "
    "plans a search, the search request may also include details from earlier in this "
    "conversation, such as a name or topic you mentioned before. The full conversation "
    "history and your files are not sent, but any sensitive content in your message may be."
)


def resolve_web_search_user_notice_text(settings):
    """Return the web search notice text that matches what searches actually send.

    An administrator's own wording is shown unchanged. Left blank or at either built-in
    wording, the notice follows the orchestration setting, so the default notice cannot
    claim that no conversation context is sent while the deployment allows it.
    """
    settings = settings if isinstance(settings, dict) else {}
    text = str(settings.get("web_search_user_notice_text") or "").strip()
    if text and text not in (
        WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT, WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT,
    ):
        return text
    if settings.get("enable_chat_orchestration") and settings.get(
        "enable_chat_orchestration_web_search_context"
    ):
        return WEB_SEARCH_USER_NOTICE_CONVERSATION_CONTEXT_TEXT
    return WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT


USER_UI_SETTINGS_KEYS = (
    "preferredUiMode",
    "profileImage",
    "navLayout",
    "darkModeEnabled",
    "showTutorialButtons",
    "desktopNotificationsEnabled",
    "chatLayout",
    "streamingEnabled",
    "notifications_per_page",
    "sidebarToggleStyle",
    "sidebarMenuState",
    LATEST_FEATURES_HIDDEN_VERSION_SETTING,
    "fontSizePreference",
    "chatCompletionAudioEnabled",
    "chatCompletionAudioMuted",
    "chatCompletionAudioSound",
    "chatCompletionAudioVolume",
)
TABULAR_GENERATION_BACKEND_SETTING_KEYS = {
    'enable_analysis_deliverable_contract_telemetry',
    'analysis_deliverable_contract_mode',
    'enable_tabular_hierarchical_analysis',
    'enable_tabular_parity_contract_telemetry',
    'tabular_parity_contract_mode',
    'tabular_hierarchical_analysis_reduce_fan_in',
    'tabular_generated_output_chunk_model_mode',
    'tabular_generated_output_chunk_model_deployment',
    'tabular_generated_output_model_validation_auto_retries',
    'tabular_generation_rollout_percentage',
    'tabular_analyze_parity_rollout_percent',
    'tabular_analyze_parity_rollout_state',
    'tabular_background_handoff_mode',
    'tabular_request_planner_mode',
    'enable_tabular_search_shared_preflight',
    'enable_tabular_analyze_durable_preflight',
    'enable_tabular_mixed_deferred_composition_planning',
    'enable_tabular_multifile_execution_unit_planning',
    'tabular_legacy_post_tool_fallback_mode',
    'enable_tabular_generation_plan',
    'tabular_generation_plan_mode',
    'tabular_semantic_validation_mode',
    'tabular_semantic_repair_max_attempts',
    'tabular_semantic_repair_max_rows',
    'enable_tabular_compact_response_protocol',
    'enable_tabular_completion_driven_checkpointing',
    'enable_tabular_rolling_worker_pool',
    'enable_tabular_independent_batch_retries',
    'enable_tabular_generation_balanced_batches',
    'tabular_generation_checkpoint_writer_concurrency',
    'tabular_generation_schema_probe_rows',
    'tabular_generation_heartbeat_seconds',
    'tabular_generation_stale_seconds',
    'tabular_generation_systemic_failure_threshold',
}
PUBLIC_WORKSPACE_DISPLAY_NAME_DEFAULT = "Public Workspace"
PUBLIC_WORKSPACE_DISPLAY_NAME_PLURAL_DEFAULT = "Public Workspaces"
PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH = 32


def is_admin_settings_redacted_secret(value):
    return _secret_utils.is_admin_settings_redacted_secret(value)


def _get_nested_setting_value(settings, field_path):
    return _secret_utils.get_nested_setting_value(settings, field_path)


def _set_nested_setting_value(settings, field_path, value):
    _secret_utils.set_nested_setting_value(settings, field_path, value)


def resolve_admin_settings_secret_value(field_name, submitted_value, existing_settings):
    return _secret_utils.resolve_admin_settings_secret_value(
        field_name, submitted_value, existing_settings
    )


def normalize_public_workspace_display_name(value):
    """Return the end-user Public Workspace display name setting."""
    display_name = " ".join(str(value or "").replace("\r", " ").replace("\n", " ").split())
    return display_name[:PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH]


def get_public_workspace_label_context(settings=None):
    """Return safe labels for end-user Public Workspace UI copy."""
    source_settings = settings if isinstance(settings, dict) else {}
    custom_display_name = normalize_public_workspace_display_name(
        source_settings.get("public_workspace_display_name")
    )
    is_custom = bool(custom_display_name)
    singular = custom_display_name or PUBLIC_WORKSPACE_DISPLAY_NAME_DEFAULT
    plural = custom_display_name or PUBLIC_WORKSPACE_DISPLAY_NAME_PLURAL_DEFAULT
    lower_singular = singular if is_custom else "public workspace"
    lower_plural = plural if is_custom else "public workspaces"
    return {
        "singular": singular,
        "plural": plural,
        "lower_singular": lower_singular,
        "lower_plural": lower_plural,
        "short": singular if is_custom else "Public",
        "is_custom": is_custom,
        "max_length": PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH,
    }


def normalize_public_workspace_display_settings(settings):
    """Normalize stored Public Workspace display-name settings in-place."""
    if not isinstance(settings, dict):
        return False

    changed = False
    if "public_workspace_labels" in settings:
        settings.pop("public_workspace_labels", None)
        changed = True

    normalized_display_name = normalize_public_workspace_display_name(
        settings.get("public_workspace_display_name")
    )
    changed = changed or settings.get("public_workspace_display_name", "") != normalized_display_name
    settings["public_workspace_display_name"] = normalized_display_name
    return changed


APP_TITLE_VISIBILITY_KEYS = (
    "show_app_title_in_navigation",
    "show_app_title_on_home_page",
    "show_app_title_on_public_pages",
)


def normalize_app_title_visibility_settings(settings):
    """Replace the retired ``hide_app_title`` switch with one switch per location.

    ``hide_app_title`` hid the title everywhere at once. A document that has not been
    migrated yet carries it and none of the per-location switches, so each location takes
    the old value: an install with the title hidden keeps it hidden in every place until an
    administrator turns a place back on. The retired key is then removed so the admin pages
    stop sending it. Runs before the defaults merge, which would otherwise fill the new
    switches with ``True``. Returns whether anything changed.
    """
    if not isinstance(settings, dict):
        return False

    changed = False
    if "hide_app_title" in settings:
        shown = not bool(settings.get("hide_app_title"))
        for key in APP_TITLE_VISIBILITY_KEYS:
            if key not in settings:
                settings[key] = shown
        settings.pop("hide_app_title", None)
        changed = True
    return changed


# Switches that no longer exist. A stored value is removed on load so it is not echoed to
# the browser, and so the V2 admin page stops drawing a switch that changes nothing.
RETIRED_SETTING_KEYS = (
    "chat_orchestration_min_workflow_interval_seconds",
    # Gather / Reason / Render became the only chat orchestration plan contract. Earlier
    # releases already left it out of a saved run's settings fingerprint, so removing it
    # does not change that fingerprint.
    "enable_chat_orchestration_harness",
    # Combined Analyze has always routed a mixed narrative and tabular selection natively
    # since 0.250.071; nothing has read this switch since then. Unlike the harness toggle it
    # was part of a saved run's settings fingerprint, so removing it changes that fingerprint
    # once, exactly as any administrator save does.
    "enable_mixed_source_analyze",
    # Phase 1 shadow manifests: resolved in the background and discarded. Analyze, Compare and
    # mixed-source Chat and Search all resolve their manifests for real now. Same one-time
    # fingerprint change as above.
    "enable_mixed_source_manifest",
    # The answer check is made claim by claim, for chat and saved workflows (from 1.0.201).
    # The check made on the whole answer, which the switch's off position chose, was removed
    # with the word lists it read a requirement's wording with. Same one-time fingerprint
    # change as above.
    "enable_chat_orchestration_claim_check",
    # A chat turn's files and background runs come from one typed read of the request on
    # every turn (from 1.0.332); the off / shadow / active check of keyword nominations is
    # gone. It was a backend setting with no admin switch. Same one-time fingerprint change
    # as above.
    "request_intent_check_mode",
)


def normalize_retired_orchestration_settings(settings):
    """Drop retired settings in-place.

    A saved capability allowlist is left exactly as stored: the orchestration registry reads
    a retired capability id as its replacement, and rewriting the list would change the
    settings fingerprint that saved runs are bound to. Returns whether anything changed.
    """
    if not isinstance(settings, dict):
        return False
    removed = [key for key in RETIRED_SETTING_KEYS if key in settings]
    for key in removed:
        settings.pop(key, None)
    return bool(removed)


def normalize_content_screening_availability(settings):
    """Load Content Screening as off while the release withholds it.

    Returns whether anything changed. The loader persists the change, so a
    deployment that had it on stops enrolling new uploads. Existing document
    markers are not touched: their holds stay enforced.
    """
    if CONTENT_SCREENING_AVAILABLE or not isinstance(settings, dict):
        return False
    if settings.get('enable_content_screening') is not True:
        return False
    settings['enable_content_screening'] = False
    return True


def attach_public_workspace_label_context(settings):
    """Attach derived end-user Public Workspace label values to a settings dict."""
    if isinstance(settings, dict):
        settings["public_workspace_labels"] = get_public_workspace_label_context(settings)
    return settings


def normalize_document_access_index_required_settings(settings):
    """Force DAI operational settings that are required for the default read path."""
    if not isinstance(settings, dict):
        return False

    changed = False
    required_flags = {
        'enable_document_access_index_container': True,
        'enable_document_access_index_write_through': True,
        'enable_document_access_index_reads': True,
        'enable_startup_document_access_index_backfill': True,
    }
    for key, required_value in required_flags.items():
        if settings.get(key) != required_value:
            settings[key] = required_value
            changed = True
    return changed


def _normalize_key_vault_admin_roles(value):
    if isinstance(value, list):
        raw_roles = value
    elif isinstance(value, str):
        raw_roles = value.replace(";", ",").split(",")
    else:
        raw_roles = []

    roles = []
    for role in raw_roles:
        normalized_role = str(role or "").strip()[:80]
        if normalized_role and normalized_role not in roles:
            roles.append(normalized_role)
    return roles or ["Admin"]


def _normalize_key_vault_reminder_int(value, default_value, minimum, maximum):
    try:
        parsed_value = int(value)
    except (TypeError, ValueError):
        parsed_value = default_value
    return min(max(parsed_value, minimum), maximum)


def _normalize_key_vault_reminder_bool(value):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def normalize_key_vault_reminder_settings(settings):
    """Normalize stored Key Vault expiration reminder settings in-place."""
    if not isinstance(settings, dict):
        return False

    normalized_values = {
        "enable_key_vault_secret_expiration_reminders": _normalize_key_vault_reminder_bool(
            settings.get("enable_key_vault_secret_expiration_reminders", False)
        ),
        "key_vault_secret_expiration_default_lead_days": _normalize_key_vault_reminder_int(
            settings.get("key_vault_secret_expiration_default_lead_days"),
            30,
            1,
            3650,
        ),
        "key_vault_secret_expiration_default_contact_email": str(
            settings.get("key_vault_secret_expiration_default_contact_email") or ""
        ).strip()[:254],
        "key_vault_secret_expiration_require_expiration": _normalize_key_vault_reminder_bool(
            settings.get("key_vault_secret_expiration_require_expiration", False)
        ),
        "key_vault_secret_expiration_emit_contact_email_in_telemetry": _normalize_key_vault_reminder_bool(
            settings.get("key_vault_secret_expiration_emit_contact_email_in_telemetry", False)
        ),
        "key_vault_secret_expiration_admin_roles": _normalize_key_vault_admin_roles(
            settings.get("key_vault_secret_expiration_admin_roles")
        ),
        "key_vault_secret_expiration_scan_interval_seconds": _normalize_key_vault_reminder_int(
            settings.get("key_vault_secret_expiration_scan_interval_seconds"),
            21600,
            900,
            86400,
        ),
    }

    changed = False
    for key, normalized_value in normalized_values.items():
        if settings.get(key) != normalized_value:
            settings[key] = normalized_value
            changed = True
    return changed


def normalize_model_endpoint_identity_header_settings(settings):
    """Normalize model endpoint identity header settings in-place."""
    if not isinstance(settings, dict):
        return False

    hmac_secret = str(settings.get("model_endpoint_identity_header_hmac_secret") or "").strip()
    if not hmac_secret:
        hmac_secret = secrets.token_urlsafe(48)

    normalized_values = {
        "model_endpoint_identity_header_enabled": settings.get("model_endpoint_identity_header_enabled") is True,
        "model_endpoint_identity_header_name": normalize_model_endpoint_identity_header_name(
            settings.get("model_endpoint_identity_header_name"),
            fallback=DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
        ),
        "model_endpoint_identity_header_value_type": normalize_model_endpoint_identity_header_value_type(
            settings.get("model_endpoint_identity_header_value_type")
            or DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
        ),
        "model_endpoint_identity_header_hmac_secret": hmac_secret,
    }

    changed = False
    for key, normalized_value in normalized_values.items():
        if settings.get(key) != normalized_value:
            settings[key] = normalized_value
            changed = True
    return changed


def redact_admin_settings_secrets_for_form(settings):
    return _secret_utils.redact_admin_settings_secrets_for_form(settings)


def get_admin_settings_api_secret_fields():
    return _secret_utils.get_admin_settings_api_secret_fields()


def redact_admin_settings_secrets_for_api(settings):
    return _secret_utils.redact_admin_settings_secrets_for_api(settings)


def _clone_user_settings_doc(doc):
    """Copy a user settings document as a plain ``dict``.

    ``read_item`` returns ``CosmosDict``, a ``dict`` subclass that carries the response headers,
    and ``copy.deepcopy`` copies those too. The headers object is shared with the Cosmos client,
    which other requests change while this copy walks it: the copy then fails with
    "OrderedDict mutated during iteration" and the request with a server error. Only the
    document's own fields are settings, so only they are copied.
    """
    return copy.deepcopy(dict(doc) if isinstance(doc, dict) else {})


def normalize_font_size_preference(value):
    normalized_value = str(value or "").strip().lower()
    if normalized_value in FONT_SIZE_PREFERENCES:
        return normalized_value
    return DEFAULT_FONT_SIZE_PREFERENCE


def normalize_chat_completion_audio_preferences(settings):
    """Return validated completion-audio preferences with opt-in defaults."""
    source = settings if isinstance(settings, dict) else {}
    selected_sound = str(
        source.get("chatCompletionAudioSound") or DEFAULT_CHAT_COMPLETION_AUDIO_SOUND
    ).strip().lower()
    if selected_sound not in CHAT_COMPLETION_AUDIO_SOUND_IDS:
        selected_sound = DEFAULT_CHAT_COMPLETION_AUDIO_SOUND

    try:
        volume = int(source.get(
            "chatCompletionAudioVolume",
            DEFAULT_CHAT_COMPLETION_AUDIO_VOLUME,
        ))
    except (TypeError, ValueError):
        volume = DEFAULT_CHAT_COMPLETION_AUDIO_VOLUME

    return {
        "chatCompletionAudioEnabled": source.get("chatCompletionAudioEnabled") is True,
        "chatCompletionAudioMuted": source.get("chatCompletionAudioMuted") is True,
        "chatCompletionAudioSound": selected_sound,
        "chatCompletionAudioVolume": min(10, max(1, volume)),
    }


def _get_user_settings_request_cache():
    if not has_request_context():
        return None

    cache = getattr(g, USER_SETTINGS_REQUEST_CACHE_ATTR, None)
    if cache is None:
        cache = {}
        setattr(g, USER_SETTINGS_REQUEST_CACHE_ATTR, cache)
    return cache


def _get_request_cached_user_settings(user_id):
    cache = _get_user_settings_request_cache()
    if cache is None or user_id not in cache:
        return None
    return _clone_user_settings_doc(cache[user_id])


def _set_request_cached_user_settings(user_id, doc):
    cache = _get_user_settings_request_cache()
    if cache is not None:
        cache[user_id] = _clone_user_settings_doc(doc)


def _delete_request_cached_user_settings(user_id):
    cache = _get_user_settings_request_cache()
    if cache is not None:
        cache.pop(user_id, None)


def _extract_user_ui_settings(doc):
    settings = (doc or {}).get('settings', {})
    if not isinstance(settings, dict):
        settings = {}
    ui_settings = {
        key: copy.deepcopy(settings[key])
        for key in USER_UI_SETTINGS_KEYS
        if key in settings
    }
    ui_settings["fontSizePreference"] = normalize_font_size_preference(
        settings.get("fontSizePreference")
    )
    ui_settings.update(normalize_chat_completion_audio_preferences(settings))
    return ui_settings


def _delete_user_ui_settings_cache(user_id):
    cache_deleter = getattr(app_settings_cache, "delete_user_ui_settings_cache", None)
    if callable(cache_deleter):
        try:
            cache_deleter(user_id)
        except Exception as cache_error:
            log_event(
                "[USER_SETTINGS_CACHE] Failed to delete user UI settings cache.",
                extra={
                    "user_id": user_id,
                    "error": str(cache_error)
                },
                level=logging.WARNING
            )


def _set_user_ui_settings_cache(user_id, doc):
    cache_setter = getattr(app_settings_cache, "set_user_ui_settings_cache", None)
    if callable(cache_setter):
        try:
            cache_setter(user_id, _extract_user_ui_settings(doc))
        except Exception as cache_error:
            log_event(
                "[USER_SETTINGS_CACHE] Failed to set user UI settings cache.",
                extra={
                    "user_id": user_id,
                    "error": str(cache_error)
                },
                level=logging.WARNING
            )


def invalidate_user_settings_caches(user_id):
    """Clear request and lightweight UI caches for a user settings document."""
    _delete_request_cached_user_settings(user_id)
    _delete_user_ui_settings_cache(user_id)


def is_tabular_processing_enabled(settings):
    """Tabular processing is available whenever enhanced citations is enabled."""
    return bool((settings or {}).get('enable_enhanced_citations', False))


def is_fact_memory_enabled(settings):
    """Fact memory is a Chat capability and never requires agents or actions."""
    return bool((settings or {}).get('enable_fact_memory_plugin', False))


def is_mixed_source_development_telemetry_enabled(settings):
    """Return whether aggregate-only mixed-source development telemetry is enabled."""
    return bool((settings or {}).get('enable_mixed_source_development_telemetry', False))


def is_mixed_source_chat_search_enabled(settings):
    """Return whether mixed-source Chat and Search behavior is active.

    Derived from Enhanced Citations by normalize_mixed_source_derived_settings().
    """
    return bool((settings or {}).get('enable_mixed_source_chat_search', False))


def is_mixed_source_conversation_continuity_enabled(settings):
    """Return whether reauthorized source-continuity metadata is active.

    Derived from Enhanced Citations, and effective only with mixed-source Chat and Search.
    """
    return bool(
        (settings or {}).get('enable_mixed_source_chat_search', False)
        and (settings or {}).get('enable_mixed_source_conversation_continuity', False)
    )


def is_cross_format_compare_enabled(settings):
    """Return whether native mixed narrative and tabular Compare is active.

    Derived from Enhanced Citations by normalize_mixed_source_derived_settings().
    """
    return bool((settings or {}).get('enable_cross_format_compare', False))


def is_cross_format_compare_one_to_many_enabled(settings):
    """Return whether a mixed-format Compare may have more than one Target.

    Derived from Enhanced Citations, and effective only with cross-format Compare.
    """
    return bool(
        (settings or {}).get('enable_cross_format_compare', False)
        and (settings or {}).get('enable_cross_format_compare_one_to_many', False)
    )


def is_mixed_source_relevance_candidates_enabled(settings):
    """Return whether relevance-mode spreadsheet candidates are enabled.

    An administrator choice, effective only while mixed-source Chat and Search is active.
    """
    return bool(
        (settings or {}).get('enable_mixed_source_chat_search', False)
        and (settings or {}).get('enable_mixed_source_relevance_candidates', False)
    )


# Mixed-source behaviors hand CSV and Excel files to the native tabular engine, and that engine
# only exists while Enhanced Citations is on (is_tabular_processing_enabled). With it off, those
# files are indexed row by row and answered from search chunks, while the mixed-source path would
# report them as unavailable, because a table never falls back to narrative processing. So these
# are not stored choices: they follow Enhanced Citations and are rewritten on every load and save.
MIXED_SOURCE_DERIVED_SETTING_KEYS = (
    'enable_mixed_source_chat_search',
    'enable_mixed_source_conversation_continuity',
    'enable_cross_format_compare',
    'enable_cross_format_compare_one_to_many',
)
# The only rollback path for the derived behaviors. Applied to every settings read, never stored.
MIXED_SOURCE_KILL_SWITCH_ENV = 'SIMPLECHAT_DISABLE_MIXED_SOURCE'
MIXED_SOURCE_SETTINGS_VERSION_KEY = 'mixed_source_settings_version'
MIXED_SOURCE_SETTINGS_VERSION = 1
ORCHESTRATION_HARNESS_SETTINGS_VERSION_KEY = 'chat_orchestration_harness_settings_version'
ORCHESTRATION_HARNESS_SETTINGS_VERSION = 1
# The harness behaviors that are part of orchestration: on wherever orchestration is.
ORCHESTRATION_HARNESS_SETTING_KEYS = (
    'enable_chat_orchestration_reactive_loop', 'enable_chat_orchestration_one_turn',
    'enable_chat_orchestration_turn_ledger', 'enable_chat_orchestration_sources_by_name',
)


def normalize_mixed_source_derived_settings(settings):
    """Set each derived mixed-source behavior to whether native spreadsheet processing exists.

    Returns True when the settings were changed.
    """
    if not isinstance(settings, dict):
        return False

    available = is_tabular_processing_enabled(settings)
    changed = False
    for key in MIXED_SOURCE_DERIVED_SETTING_KEYS:
        if settings.get(key) is not available:
            settings[key] = available
            changed = True
    return changed


def normalize_mixed_source_settings_upgrade(settings):
    """Apply the one-time mixed-source settings upgrade.

    Before version 1 the V2 admin page drew these two switches in Deep Research with no
    description, because nothing declared them:

    - ``enable_mixed_source_relevance_candidates`` had no effect at all, because the Chat and
      Search behavior it extends had no control anywhere. It now defaults on, and a stored off
      was never a working choice, so it is turned on.
    - ``enable_mixed_source_analyze_all`` gates an Analyze target that no chat or workflow
      screen can request. It is reset to off and is no longer drawn.

    The version is stored, so an administrator who turns relevance candidates off afterwards
    keeps that choice. Returns True when the settings were changed.
    """
    if not isinstance(settings, dict):
        return False

    stored_version = settings.get(MIXED_SOURCE_SETTINGS_VERSION_KEY)
    if type(stored_version) is int and stored_version >= MIXED_SOURCE_SETTINGS_VERSION:
        return False

    settings['enable_mixed_source_relevance_candidates'] = True
    settings['enable_mixed_source_analyze_all'] = False
    settings[MIXED_SOURCE_SETTINGS_VERSION_KEY] = MIXED_SOURCE_SETTINGS_VERSION
    return True


def normalize_orchestration_harness_settings_upgrade(settings):
    """Turn the orchestration harness behaviors on once for a settings document saved before 0.261.506.

    Recovering from step failures, showing attempts as one turn, the turn ledger and sources
    by short names were each added off by default, and loading settings saves the defaults.
    So a deployment that ran an earlier version holds a stored off for each that nobody chose.
    From 0.261.506 they default on, and a stored off from before is turned on here.

    The version is stored, so an administrator who turns one off afterwards keeps that
    choice. Returns True when the settings were changed.
    """
    if not isinstance(settings, dict):
        return False
    stored_version = settings.get(ORCHESTRATION_HARNESS_SETTINGS_VERSION_KEY)
    if type(stored_version) is int and stored_version >= ORCHESTRATION_HARNESS_SETTINGS_VERSION:
        return False
    for key in ORCHESTRATION_HARNESS_SETTING_KEYS:
        settings[key] = True
    settings[ORCHESTRATION_HARNESS_SETTINGS_VERSION_KEY] = ORCHESTRATION_HARNESS_SETTINGS_VERSION
    return True


def _apply_mixed_source_env_kill_switch(settings_payload):
    """Force the derived mixed-source behaviors off when the emergency env kill switch is set.

    They follow Enhanced Citations and have no admin switch, so this environment variable is
    the only way to roll them back during an operator incident. It applies to each settings
    read and is never persisted, so removing it restores the derived values immediately.
    """
    if not isinstance(settings_payload, dict):
        return settings_payload
    if _env_flag_enabled(MIXED_SOURCE_KILL_SWITCH_ENV):
        for key in MIXED_SOURCE_DERIVED_SETTING_KEYS:
            settings_payload[key] = False
    return settings_payload


CHAT_FILE_UPLOAD_APP_ROLE = "ChatFileUploadUser"
WORKFLOW_USER_APP_ROLE = "WorkflowUser"
ORCHESTRATION_USER_APP_ROLE = "OrchestrationUser"
M365_USER_APP_ROLE = "M365User"
DOCUMENT_INTELLIGENCE_PDF_IMAGE_EXTRACTION_MODES = {"read", "layout", "auto"}
DOCUMENT_INTELLIGENCE_MANUAL_EXTRACTION_MODES = {"read", "layout"}
DOCUMENT_INTELLIGENCE_AUTO_SAMPLE_PAGES_DEFAULT = 3
DOCUMENT_INTELLIGENCE_AUTO_SAMPLE_PAGES_MAX = 20

# Enhanced extraction engines. Standard extraction is always Document Intelligence prebuilt-read.
EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE = "document_intelligence"
EXTRACTION_ENGINE_CONTENT_UNDERSTANDING = "content_understanding"
EXTRACTION_ENGINES = {EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE, EXTRACTION_ENGINE_CONTENT_UNDERSTANDING}

CONTENT_UNDERSTANDING_AUTHENTICATION_TYPES = {"key", "managed_identity"}
CONTENT_UNDERSTANDING_API_VERSION_DEFAULT = "2025-11-01"
CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT = "prebuilt-documentSearch"
CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT = "prebuilt-imageSearch"
# Azure AI Content Understanding is only offered in Azure commercial regions today.
CONTENT_UNDERSTANDING_SUPPORTED_AZURE_ENVIRONMENTS = {"public"}

OFFICE_EMBEDDED_IMAGE_MIN_PIXELS_DEFAULT = 150
OFFICE_EMBEDDED_IMAGE_MIN_PIXELS_MAX = 2000
OFFICE_EMBEDDED_IMAGE_MAX_PER_DOCUMENT_DEFAULT = 25
OFFICE_EMBEDDED_IMAGE_MAX_PER_DOCUMENT_MAX = 200
AGENTS_PAGE_PROMOTED_POPULAR_ORDER_OPTIONS = {"before", "after", "mixed"}
AGENTS_PAGE_PROMOTED_POPULAR_WINDOW_OPTIONS = {"all_time", "30_days", "both"}
AGENTS_PAGE_PROMOTED_POPULAR_TAG_LABEL_DEFAULT = "Promoted"


def normalize_agents_page_promoted_popular_order(value):
    """Normalize where admin-promoted popular agents appear relative to usage-ranked agents."""
    normalized_value = str(value or "before").strip().lower().replace("-", "_")
    return normalized_value if normalized_value in AGENTS_PAGE_PROMOTED_POPULAR_ORDER_OPTIONS else "before"


def normalize_agents_page_promoted_popular_window(value):
    """Normalize the Popular page time window where an admin promotion is visible."""
    normalized_value = str(value or "both").strip().lower().replace("-", "_")
    if normalized_value in {"all", "alltime"}:
        return "all_time"
    if normalized_value in {"30", "thirty_days", "last_30_days", "last30"}:
        return "30_days"
    return normalized_value if normalized_value in AGENTS_PAGE_PROMOTED_POPULAR_WINDOW_OPTIONS else "both"


def normalize_agents_page_promoted_popular_tag_label(value):
    """Normalize the optional badge label shown on admin-promoted popular agents."""
    normalized_value = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    normalized_value = " ".join(normalized_value.split())
    if not normalized_value:
        normalized_value = AGENTS_PAGE_PROMOTED_POPULAR_TAG_LABEL_DEFAULT
    return normalized_value[:40]


def normalize_agents_page_promoted_popular_tag_enabled(value):
    """Normalize persisted promoted badge toggle values into a strict boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized_value = value.strip().lower()
        if normalized_value in {"false", "0", "no", "off"}:
            return False
        if normalized_value in {"true", "1", "yes", "on"}:
            return True
    return bool(value)


def _iter_agents_page_promoted_popular_candidates(value):
    if value is None:
        return []
    if isinstance(value, str):
        stripped_value = value.strip()
        if not stripped_value:
            return []
        try:
            parsed_value = json.loads(stripped_value)
            return parsed_value if isinstance(parsed_value, list) else []
        except (TypeError, ValueError):
            return [{"catalog_key": line.strip()} for line in stripped_value.splitlines() if line.strip()]
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def normalize_agents_page_promoted_popular_agents(value):
    """Normalize admin-selected Popular page agent promotions into stable catalog-key references."""
    normalized_agents = []
    seen_catalog_keys = set()
    for candidate in _iter_agents_page_promoted_popular_candidates(value):
        if isinstance(candidate, str):
            candidate = {"catalog_key": candidate}
        if not isinstance(candidate, dict):
            continue

        catalog_key = str(candidate.get("catalog_key") or "").strip()
        if not catalog_key or len(catalog_key) > 512 or catalog_key in seen_catalog_keys:
            continue
        seen_catalog_keys.add(catalog_key)

        display_name = " ".join(str(candidate.get("display_name") or candidate.get("name") or "").split())[:160]
        scope_label = " ".join(str(candidate.get("scope_label") or candidate.get("scope_name") or "").split())[:120]
        scope_type = str(candidate.get("scope_type") or "").strip().lower()
        if scope_type == "enterprise":
            scope_type = "global"
        if scope_type not in {"personal", "group", "global"}:
            scope_type = ""

        normalized_agents.append({
            "catalog_key": catalog_key,
            "display_name": display_name,
            "scope_label": scope_label,
            "scope_type": scope_type,
            "window": normalize_agents_page_promoted_popular_window(candidate.get("window")),
        })

    return normalized_agents


def normalize_agents_page_promoted_popular_settings(settings):
    """Normalize persisted Agents page promotion settings in-place."""
    if not isinstance(settings, dict):
        return False

    changed = False
    normalized_agents = normalize_agents_page_promoted_popular_agents(
        settings.get("agents_page_promoted_popular_agents")
    )
    if settings.get("agents_page_promoted_popular_agents") != normalized_agents:
        settings["agents_page_promoted_popular_agents"] = normalized_agents
        changed = True

    normalized_order = normalize_agents_page_promoted_popular_order(
        settings.get("agents_page_promoted_popular_order")
    )
    if settings.get("agents_page_promoted_popular_order") != normalized_order:
        settings["agents_page_promoted_popular_order"] = normalized_order
        changed = True

    normalized_tag_enabled = normalize_agents_page_promoted_popular_tag_enabled(
        settings.get("agents_page_promoted_popular_tag_enabled", True)
    )
    if settings.get("agents_page_promoted_popular_tag_enabled") != normalized_tag_enabled:
        settings["agents_page_promoted_popular_tag_enabled"] = normalized_tag_enabled
        changed = True

    normalized_tag_label = normalize_agents_page_promoted_popular_tag_label(
        settings.get("agents_page_promoted_popular_tag_label")
    )
    if settings.get("agents_page_promoted_popular_tag_label") != normalized_tag_label:
        settings["agents_page_promoted_popular_tag_label"] = normalized_tag_label
        changed = True

    return changed


def normalize_document_intelligence_pdf_image_extraction_mode(value):
    """Normalize the PDF/image Document Intelligence extraction mode."""
    normalized_value = str(value or "read").strip().lower()
    if normalized_value not in DOCUMENT_INTELLIGENCE_PDF_IMAGE_EXTRACTION_MODES:
        return "read"
    return normalized_value


def get_document_intelligence_pdf_image_extraction_mode(settings):
    """Return the configured PDF/image Document Intelligence extraction mode."""
    return normalize_document_intelligence_pdf_image_extraction_mode(
        (settings or {}).get('document_intelligence_pdf_image_extraction_mode')
    )


def normalize_document_intelligence_auto_sample_pages(value):
    """Normalize how many first pages Auto mode samples before choosing a mode."""
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = DOCUMENT_INTELLIGENCE_AUTO_SAMPLE_PAGES_DEFAULT

    return max(1, min(normalized_value, DOCUMENT_INTELLIGENCE_AUTO_SAMPLE_PAGES_MAX))


def get_document_intelligence_auto_sample_pages(settings):
    """Return the configured Auto-mode sample page count."""
    return normalize_document_intelligence_auto_sample_pages(
        (settings or {}).get('document_intelligence_auto_sample_pages')
    )


def normalize_document_intelligence_manual_extraction_mode(value):
    """Normalize an explicit reprocess target mode, limited to Standard/Read or Enhanced/Layout."""
    normalized_value = str(value or "read").strip().lower()
    if normalized_value not in DOCUMENT_INTELLIGENCE_MANUAL_EXTRACTION_MODES:
        return "read"
    return normalized_value


def normalize_enhanced_extraction_enabled(value):
    """Normalize the Enhanced extraction master toggle into a strict boolean."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized_value = value.strip().lower()
        if normalized_value in {"false", "0", "no", "off", ""}:
            return False
        if normalized_value in {"true", "1", "yes", "on"}:
            return True
    return bool(value)


def is_enhanced_extraction_enabled(settings):
    """Return whether admins have enabled Enhanced extraction beyond Document Intelligence Standard."""
    return normalize_enhanced_extraction_enabled((settings or {}).get('enable_enhanced_extraction'))


def get_effective_document_intelligence_pdf_image_extraction_mode(settings):
    """Return the extraction mode actually used, forcing Standard when Enhanced is disabled."""
    if not is_enhanced_extraction_enabled(settings):
        return "read"
    return get_document_intelligence_pdf_image_extraction_mode(settings)


def normalize_content_understanding_authentication_type(value):
    """Normalize the Content Understanding authentication type to key or managed identity."""
    normalized_value = str(value or "key").strip().lower()
    if normalized_value not in CONTENT_UNDERSTANDING_AUTHENTICATION_TYPES:
        return "key"
    return normalized_value


def normalize_content_understanding_endpoint(value):
    """Normalize the Content Understanding endpoint by trimming whitespace and trailing slashes."""
    return str(value or "").strip().rstrip("/")


def normalize_content_understanding_api_version(value):
    """Normalize the Content Understanding API version, falling back to the GA version."""
    normalized_value = str(value or "").strip()
    return normalized_value or CONTENT_UNDERSTANDING_API_VERSION_DEFAULT


def normalize_content_understanding_analyzer_id(value, default_analyzer_id=None):
    """Normalize a Content Understanding analyzer id, falling back to the supplied prebuilt default."""
    fallback_analyzer_id = default_analyzer_id or CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT
    normalized_value = str(value or "").strip()
    return normalized_value or fallback_analyzer_id


def normalize_office_embedded_image_min_pixels(value):
    """Normalize the minimum width/height an embedded Office image must have to be analyzed."""
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = OFFICE_EMBEDDED_IMAGE_MIN_PIXELS_DEFAULT

    return max(1, min(normalized_value, OFFICE_EMBEDDED_IMAGE_MIN_PIXELS_MAX))


def normalize_office_embedded_image_max_per_document(value):
    """Normalize how many embedded Office images may be analyzed for a single document."""
    try:
        normalized_value = int(value)
    except (TypeError, ValueError):
        normalized_value = OFFICE_EMBEDDED_IMAGE_MAX_PER_DOCUMENT_DEFAULT

    return max(0, min(normalized_value, OFFICE_EMBEDDED_IMAGE_MAX_PER_DOCUMENT_MAX))


def is_content_understanding_supported_environment(azure_environment=None):
    """Return whether the running Azure cloud offers Azure AI Content Understanding."""
    resolved_environment = str(
        azure_environment if azure_environment is not None else AZURE_ENVIRONMENT
    ).strip().lower()
    return resolved_environment in CONTENT_UNDERSTANDING_SUPPORTED_AZURE_ENVIRONMENTS


def get_content_understanding_config(settings):
    """Return the normalized Content Understanding connection settings."""
    resolved_settings = settings or {}
    return {
        'endpoint': normalize_content_understanding_endpoint(
            resolved_settings.get('azure_content_understanding_endpoint')
        ),
        'key': str(resolved_settings.get('azure_content_understanding_key') or '').strip(),
        'authentication_type': normalize_content_understanding_authentication_type(
            resolved_settings.get('azure_content_understanding_authentication_type')
        ),
        'api_version': normalize_content_understanding_api_version(
            resolved_settings.get('azure_content_understanding_api_version')
        ),
        'analyzer_id': normalize_content_understanding_analyzer_id(
            resolved_settings.get('azure_content_understanding_analyzer_id'),
            CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT,
        ),
        'image_analyzer_id': normalize_content_understanding_analyzer_id(
            resolved_settings.get('azure_content_understanding_image_analyzer_id'),
            CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT,
        ),
    }


def is_content_understanding_configured(settings):
    """Return whether Content Understanding has enough configuration to be called."""
    config = get_content_understanding_config(settings)
    if not config['endpoint']:
        return False
    if config['authentication_type'] == 'key' and not config['key']:
        return False
    return True


def resolve_enhanced_extraction_engine(settings, azure_environment=None):
    """Resolve which engine backs Enhanced extraction, plus a human-readable reason.

    Enhanced always falls back to Document Intelligence Layout so Enhanced stays usable in
    clouds where Content Understanding is unavailable, or before it has been configured.
    """
    if not is_content_understanding_supported_environment(azure_environment):
        resolved_environment = str(
            azure_environment if azure_environment is not None else AZURE_ENVIRONMENT
        ).strip().lower()
        return (
            EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE,
            f"Content Understanding is not available in the {resolved_environment} cloud, "
            "so Enhanced used Document Intelligence Layout",
        )

    if not is_content_understanding_configured(settings):
        return (
            EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE,
            "Content Understanding is not configured, so Enhanced used Document Intelligence Layout",
        )

    return (EXTRACTION_ENGINE_CONTENT_UNDERSTANDING, '')


def normalize_extraction_engine(value):
    """Normalize a persisted extraction engine value, defaulting to Document Intelligence."""
    normalized_value = str(value or "").strip().lower()
    if normalized_value not in EXTRACTION_ENGINES:
        return EXTRACTION_ENGINE_DOCUMENT_INTELLIGENCE
    return normalized_value


def is_document_intelligence_formula_extraction_enabled(settings=None):
    """Return whether the Document Intelligence formula add-on should be requested.

    Formula extraction is a billed add-on, so it defaults to off and must be enabled explicitly.
    """
    resolved_settings = settings if settings is not None else get_settings()
    return bool((resolved_settings or {}).get('enable_document_intelligence_formula_extraction', False))


def normalize_app_role_claims(user_roles):
    """Normalize app role claims into a flat string list."""
    if not user_roles:
        return []
    if isinstance(user_roles, str):
        return [user_roles]
    if isinstance(user_roles, (list, tuple, set)):
        return [str(role).strip() for role in user_roles if str(role).strip()]
    return [str(user_roles).strip()]


def has_chat_file_upload_app_role(user_roles):
    """Return True when authenticated claims include the chat file upload app role."""
    normalized_roles = {role.lower() for role in normalize_app_role_claims(user_roles)}
    return CHAT_FILE_UPLOAD_APP_ROLE.lower() in normalized_roles


def has_workflow_user_app_role(user_roles):
    """Return True when authenticated claims include the workflow user app role."""
    normalized_roles = {role.lower() for role in normalize_app_role_claims(user_roles)}
    return WORKFLOW_USER_APP_ROLE.lower() in normalized_roles


def has_orchestration_user_app_role(user_roles):
    """Return True when authenticated claims include the chat orchestration app role."""
    normalized_roles = {role.lower() for role in normalize_app_role_claims(user_roles)}
    return ORCHESTRATION_USER_APP_ROLE.lower() in normalized_roles


def has_m365_user_app_role(user_roles):
    """Return True when authenticated claims include the Microsoft 365 user app role."""
    normalized_roles = {role.lower() for role in normalize_app_role_claims(user_roles)}
    return M365_USER_APP_ROLE.lower() in normalized_roles


def normalize_group_workflow_assignment_settings(settings):
    """Normalize persisted group workflow assignment settings in-place."""
    if not isinstance(settings, dict):
        return False

    current_group_ids = settings.get('group_workflow_allowed_group_ids')
    normalized_group_ids = normalize_group_workflow_allowed_group_ids(current_group_ids)
    if current_group_ids == normalized_group_ids:
        return False

    settings['group_workflow_allowed_group_ids'] = normalized_group_ids
    return True


def normalize_file_sync_allowed_group_ids(value):
    """Normalize File Sync group assignment settings into unique group ids."""
    return normalize_group_workflow_allowed_group_ids(value)


def normalize_file_sync_allowed_public_workspace_ids(value):
    """Normalize File Sync public workspace assignment settings into unique workspace ids."""
    if value is None:
        return []
    if isinstance(value, str):
        stripped_value = value.strip()
        candidates = None
        if stripped_value.startswith('['):
            try:
                parsed_value = json.loads(stripped_value)
                if isinstance(parsed_value, list):
                    candidates = parsed_value
            except (TypeError, ValueError):
                candidates = None
        if candidates is None:
            candidates = value.replace('\r', '\n').replace(',', '\n').split('\n')
    elif isinstance(value, (list, tuple, set)):
        candidates = value
    else:
        candidates = [value]

    normalized_ids = []
    seen_ids = set()
    for candidate in candidates:
        workspace_id = str(candidate or '').strip()
        if not workspace_id or workspace_id in seen_ids:
            continue
        normalized_ids.append(workspace_id)
        seen_ids.add(workspace_id)
    return normalized_ids


def normalize_file_download_allowed_group_ids(value):
    """Normalize file download group assignment settings into unique group ids."""
    return normalize_group_workflow_allowed_group_ids(value)


def normalize_file_download_allowed_public_workspace_ids(value):
    """Normalize file download public workspace assignment settings into unique workspace ids."""
    return normalize_file_sync_allowed_public_workspace_ids(value)


def is_personal_workspace_file_download_enabled(settings):
    """Return True when admins allow personal workspace file downloads."""
    return bool((settings or {}).get('allow_personal_workspace_file_downloads', False))


def _get_workspace_policy_target_id(workspace_doc_or_id):
    if isinstance(workspace_doc_or_id, dict):
        return str(workspace_doc_or_id.get('id') or '').strip()
    return str(workspace_doc_or_id or '').strip()


def is_group_workspace_file_download_admin_enabled(settings, group_doc_or_id):
    """Return True when admins have enabled file downloads for a group workspace."""
    source_settings = settings or {}
    if not source_settings.get('allow_group_workspace_file_downloads', False):
        return False

    group_id = _get_workspace_policy_target_id(group_doc_or_id)
    if not group_id:
        return False
    if source_settings.get('require_group_assignment_for_file_downloads', False):
        allowed_group_ids = normalize_file_download_allowed_group_ids(
            source_settings.get('file_download_allowed_group_ids')
        )
        return group_id in allowed_group_ids
    return True


def is_group_workspace_file_download_enabled(settings, group_doc_or_id):
    """Return True when admins and group owners allow downloads for a group workspace."""
    source_settings = settings or {}
    if not is_group_workspace_file_download_admin_enabled(source_settings, group_doc_or_id):
        return False

    group_doc = {}
    if isinstance(group_doc_or_id, dict):
        group_doc = group_doc_or_id
    if bool(group_doc.get('disable_file_downloads', False)):
        return False
    return True


def is_public_workspace_file_download_admin_enabled(settings, workspace_doc_or_id):
    """Return True when admins have enabled file downloads for a public workspace."""
    source_settings = settings or {}
    if not source_settings.get('allow_public_workspace_file_downloads', False):
        return False

    workspace_id = _get_workspace_policy_target_id(workspace_doc_or_id)
    if not workspace_id:
        return False
    if source_settings.get('require_public_workspace_assignment_for_file_downloads', False):
        allowed_workspace_ids = normalize_file_download_allowed_public_workspace_ids(
            source_settings.get('file_download_allowed_public_workspace_ids')
        )
        return workspace_id in allowed_workspace_ids
    return True


def is_public_workspace_file_download_enabled(settings, workspace_doc_or_id):
    """Return True when admins and workspace owners allow downloads for a public workspace."""
    source_settings = settings or {}
    if not is_public_workspace_file_download_admin_enabled(source_settings, workspace_doc_or_id):
        return False

    workspace_doc = {}
    if isinstance(workspace_doc_or_id, dict):
        workspace_doc = workspace_doc_or_id
    if bool(workspace_doc.get('disable_file_downloads', False)):
        return False
    return True


def is_group_workflows_enabled_for_group(settings, group_id):
    """Return True when group workflows are enabled and this group is allowed."""
    source_settings = settings or {}
    normalized_group_id = str(group_id or '').strip()
    if not source_settings.get('allow_group_workflows', False):
        return False
    if not normalized_group_id:
        return False
    if source_settings.get('require_group_assignment_for_group_workflows', False):
        allowed_group_ids = normalize_group_workflow_allowed_group_ids(
            source_settings.get('group_workflow_allowed_group_ids')
        )
        return normalized_group_id in allowed_group_ids
    return True


def get_group_workflow_management_roles(settings):
    """Return group roles allowed to create, update, and delete group workflows."""
    if (settings or {}).get('require_owner_for_group_agent_management', False):
        return ("Owner",)
    return ("Owner", "Admin")


def is_chat_file_upload_enabled_for_user(settings, user_roles=None, authorization_prechecked=False):
    """Return True when app settings and optional app role policy allow chat file uploads."""
    source_settings = settings or {}
    if not source_settings.get('enable_chat_file_uploads', True):
        return False
    if (
        source_settings.get('require_member_of_chat_file_upload_user', False)
        and not authorization_prechecked
        and not has_chat_file_upload_app_role(user_roles)
    ):
        return False
    return True


def is_chat_orchestration_enabled_for_user(settings, user_roles=None):
    """Return True when chat orchestration is on and the optional app role policy admits the user.

    Orchestration is a deployment-wide switch; ``require_member_of_orchestration_user`` narrows
    who may use it to holders of the OrchestrationUser app role.
    """
    source_settings = settings or {}
    if not source_settings.get('enable_chat_orchestration'):
        return False
    if (
        source_settings.get('require_member_of_orchestration_user', False)
        and not has_orchestration_user_app_role(user_roles)
    ):
        return False
    return True


def is_m365_enabled_for_user(settings, user_roles=None):
    """Return True when the optional app role policy admits the user to Microsoft 365.

    Which Microsoft 365 sources exist is decided by Admin Settings > Enterprise Connections;
    ``require_member_of_m365_user`` narrows who may use them to holders of the M365User
    app role. This answers only the role half: a user it admits still gets only the
    sources an administrator turned on.
    """
    source_settings = settings or {}
    if (
        source_settings.get('require_member_of_m365_user', False)
        and not has_m365_user_app_role(user_roles)
    ):
        return False
    return True


def is_user_workflows_enabled_for_user(settings, user_roles=None, authorization_prechecked=False):
    """Return True when app settings and optional app role policy allow personal workflows."""
    source_settings = settings or {}
    if not source_settings.get('allow_user_workflows', False):
        return False
    if (
        source_settings.get('require_member_of_workflow_user', False)
        and not authorization_prechecked
        and not has_workflow_user_app_role(user_roles)
    ):
        return False
    return True


def is_workflow_assistant_enabled_for_user(settings, user_roles=None):
    """Return True when the AI workflow assistant is on and personal workflows are available to the user."""
    source_settings = settings or {}
    if not is_user_workflows_enabled_for_user(source_settings, user_roles=user_roles):
        return False
    return source_settings.get('enable_workflow_ai_assistant', False) is True


def is_agent_assistant_enabled(settings):
    """Return True when Ask AI is on for the agent editor and agents are enabled.

    Scope permissions (personal, group, global) are checked by each assist route.
    """
    source_settings = settings or {}
    if source_settings.get('enable_semantic_kernel', False) is not True:
        return False
    return source_settings.get('enable_agent_ai_assistant', True) is not False


def is_action_assistant_enabled(settings):
    """Return True when Ask AI is on for the action editor and agents are enabled.

    Scope permissions (personal, group, global) are checked by each assist route.
    """
    source_settings = settings or {}
    if source_settings.get('enable_semantic_kernel', False) is not True:
        return False
    return source_settings.get('enable_action_ai_assistant', True) is not False


def is_admin_review_assistant_enabled(settings):
    """Return True when AI assist is on for the admin Review center.

    Off by default. Each assist and suggestion route still checks the caller's reviewer role
    for its section, so this only says whether the assistant exists at all.
    """
    return (settings or {}).get('enable_admin_review_ai_assistant', False) is True


def is_chat_workflow_results_enabled_for_user(settings, user_roles=None):
    """Return True when a user may ask about their personal workflow results in chat."""
    source_settings = settings or {}
    if source_settings.get('enable_chat_workflow_results', False) is not True:
        return False
    return is_user_workflows_enabled_for_user(source_settings, user_roles=user_roles)


def _authorize_user_settings_access(user_id, operation, allow_cross_user=False):
    """Authorize user-settings access for the current request context."""
    normalized_user_id = str(user_id or '').strip()
    if allow_cross_user or not has_request_context():
        return None

    actor_user_id = str(platform_hook('get_current_user_id')() or '').strip()
    if actor_user_id and normalized_user_id and actor_user_id != normalized_user_id:
        log_event(
            f"[USER_SETTINGS] Denied cross-user {operation}",
            {
                "actor_user_id": actor_user_id,
                "target_user_id": normalized_user_id,
                "operation": operation,
            },
            level=logging.WARNING,
        )
        raise PermissionError(f"Cannot {operation} settings for another user.")

    return actor_user_id or None


def _should_sync_session_profile(target_user_id, actor_user_id, allow_cross_user=False):
    """Return True when session-derived profile data should update the target settings doc."""
    if allow_cross_user or not has_request_context():
        return False
    normalized_target_user_id = str(target_user_id or '').strip()
    normalized_actor_user_id = str(actor_user_id or '').strip()
    return bool(normalized_target_user_id and normalized_actor_user_id and normalized_target_user_id == normalized_actor_user_id)


def _get_app_cache_dependencies(redis_client_factory):
    return app_settings_cache.AppCacheDependencies(
        settings_container=cosmos_settings_container,
        governance_container=cosmos_governance_policies_container,
        create_redis_client=redis_client_factory,
        log_event=log_event,
    )


def _get_app_settings_store():
    """Read bootstrap settings here; the cache must never import its owner or config."""
    with _settings_store_init_lock:
        if app_settings_cache.APP_SETTINGS_STORE is None:
            try:
                settings = cosmos_settings_container.read_item(
                    item="app_settings",
                    partition_key="app_settings",
                )
            except CosmosResourceNotFoundError:
                settings = {}
            # Before web/scheduler configuration, Redis-required writes must fail
            # closed. This temporary reader is not installed as a worker cache.
            return AppSettingsStore(
                cosmos_settings_container,
                redis_required=bool(settings.get('enable_redis_cache', False)),
            )
        return app_settings_cache.get_settings_store()


def save_model_catalog_change(payload, *, profile_id=None):
    """Fence profile writes without swallowing conflict or publication failures."""
    # The pure profile service does not import this settings owner.
    from functions_model_catalog import change_catalog, ModelCatalogError

    if not isinstance(payload, dict) or set(payload) - {"profile", "preferences", "etag"}:
        raise ModelCatalogError("The catalog request contains unsupported fields.")
    etag = payload.get("etag")
    if not isinstance(etag, str) or not etag:
        raise ModelCatalogError("Reload the catalog before saving.", "etag")
    if "profile" not in payload and "preferences" not in payload:
        raise ModelCatalogError("No profile changes were supplied.")
    saved = _get_app_settings_store().write(
        lambda current: change_catalog(
            current, profile_id=profile_id, profile=payload.get("profile"),
            preferences=payload.get("preferences"),
        ),
        expected_etag=etag,
    )
    log_event("[MODELS] Model catalog change saved.", extra={"profile_id": profile_id or "new"})
    return saved


def configure_application_cache(settings, redis_cache_endpoint=None, *, redis_client_factory):
    """Supply runtime dependencies separately from the persisted settings object."""
    with _settings_store_init_lock:
        app_settings_cache.configure_app_cache(
            settings,
            redis_cache_endpoint,
            dependencies=_get_app_cache_dependencies(redis_client_factory),
        )


def configure_model_catalog_runtime():
    """Called by web and scheduler owners after their shared cache is initialized."""
    configure_catalog_provider(get_model_catalog_update_service().snapshot)


_catalog_update_service = None


def get_model_catalog_update_service():
    """Construct the storage owner only after configuration has supplied its dependencies."""
    global _catalog_update_service
    store = _get_app_settings_store()
    if _catalog_update_service is None or _catalog_update_service.store is not store:
        _catalog_update_service = CatalogUpdates(
            cosmos_settings_container, store, VERSION, log_event,
        )
    return _catalog_update_service


def _env_flag_enabled(name):
    return str(os.environ.get(name, '')).strip().lower() in {'1', 'true', 'yes', 'on'}


def _apply_tabular_parity_env_kill_switch(settings_payload):
    """Force tabular durable-preflight parity off when the emergency env kill switch is set.

    These parity controls ship active by default with no admin UI toggle; this
    environment variable is the only rollback path for an operator incident.
    """
    if not isinstance(settings_payload, dict):
        return settings_payload
    if _env_flag_enabled('SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT'):
        settings_payload['tabular_request_planner_mode'] = 'off'
        settings_payload['enable_tabular_search_shared_preflight'] = False
        settings_payload['enable_tabular_analyze_durable_preflight'] = False
        settings_payload['enable_tabular_hierarchical_analysis'] = False
    return settings_payload


# Backend-only tabular durable-preflight parity flags that ship "active" by default with no
# admin UI toggle. The only sanctioned way to disable them is the
# SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT environment kill switch (applied later,
# dynamically, in _apply_tabular_parity_env_kill_switch()) -- never a persisted settings value.
TABULAR_PARITY_DURABLE_PREFLIGHT_ACTIVE_DEFAULTS = {
    'tabular_request_planner_mode': 'active',
    'enable_tabular_search_shared_preflight': True,
    'enable_tabular_analyze_durable_preflight': True,
    'enable_tabular_hierarchical_analysis': True,
}


def normalize_tabular_parity_durable_preflight_defaults(settings):
    """Upgrade stale persisted tabular durable-preflight parity flags to their active defaults.

    deep_merge_dicts() only fills in keys that are *missing* from a persisted settings
    document; it never overwrites a key that already exists. These four flags were
    originally introduced with off/False defaults, so the first settings load in any
    existing deployment permanently persisted the old off/False values to Cosmos DB.
    Later raising the code-level default to active/True (see
    TABULAR_PARITY_DURABLE_PREFLIGHT_ACTIVE_DEFAULTS) therefore had no effect for any
    deployment whose settings document already had these keys -- every tabular Analyze/
    Search request kept silently falling back to the legacy bounded foreground path.

    Because these settings have no admin UI, any stored value that differs from the
    active default can only be stale drift (never an intentional admin choice), so it is
    safe to unconditionally correct it here on every load. This runs independently of the
    env kill switch, which is still applied afterwards in _apply_tabular_parity_env_kill_switch()
    and continues to work exactly as before.
    """
    if not isinstance(settings, dict):
        return False

    changed = False
    for key, active_value in TABULAR_PARITY_DURABLE_PREFLIGHT_ACTIVE_DEFAULTS.items():
        if settings.get(key) != active_value:
            settings[key] = active_value
            changed = True
    return changed


# 2025-04-01-preview is the newest dated Azure OpenAI API version, and the one Microsoft documents
# for gpt-image-1, gpt-image-1.5, and gpt-image-2.
AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT = '2025-04-01-preview'
# The previous shipped default. It predates gpt-image model support.
AZURE_OPENAI_IMAGE_GEN_API_VERSION_PREVIOUS_DEFAULT = '2024-12-01-preview'


def normalize_image_generation_api_version_settings(settings):
    """Upgrade a stored Azure OpenAI image generation API version the admin never customized.

    deep_merge_dicts() only fills in keys that are *missing* from a persisted settings document,
    so every deployment that loaded settings before the default changed still stores the old
    2024-12-01-preview default, which predates gpt-image model support. Raising the code-level
    default alone would therefore never reach those deployments.

    A stored azure_openai_image_gen_api_version that is exactly the previous default, or blank,
    was never chosen by an admin, so it is upgraded to AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT.
    Any other value is a deliberate admin choice and is left untouched.

    azure_apim_image_gen_api_version is intentionally not migrated. An APIM gateway defines the
    API version it accepts, which is why that setting has no default at all; rewriting it could
    break a working gateway.

    Returns True when the settings were changed.
    """
    if not isinstance(settings, dict):
        return False

    stored_version = settings.get('azure_openai_image_gen_api_version')
    if stored_version is not None and not isinstance(stored_version, str):
        return False

    normalized_version = (stored_version or '').strip()
    if normalized_version and normalized_version != AZURE_OPENAI_IMAGE_GEN_API_VERSION_PREVIOUS_DEFAULT:
        return False

    settings['azure_openai_image_gen_api_version'] = AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT
    return True


def normalize_image_connection_api_version_settings(settings):
    """Upgrade image connection profiles that still carry the previous default API version.

    Importing legacy image settings into AI Connections copied the stored Images API version
    into the imported connection's image operation profile, so every connection imported
    while 2024-12-01-preview was the stored default still sends it. That value was never an
    admin choice, so it is upgraded to AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT. Any other
    version is left as it is, and a blank one already falls back to the newer default at
    request time.

    A profile behind an API Management gateway is never changed, for the same reason the APIM
    legacy setting is not: the gateway defines the versions it accepts.

    Returns True when the settings were changed.
    """
    if not isinstance(settings, dict) or not isinstance(settings.get('model_endpoints'), list):
        return False

    changed = False
    for endpoint in settings['model_endpoints']:
        connection = endpoint.get('connection') if isinstance(endpoint, dict) else None
        profiles = connection.get('operation_settings') if isinstance(connection, dict) else None
        profile = profiles.get(IMAGE_GENERATION_CAPABILITY) if isinstance(profiles, dict) else None
        if not isinstance(profile, dict) or profile.get('is_apim'):
            continue
        stored_version = profile.get('api_version')
        if (
            isinstance(stored_version, str)
            and stored_version.strip() == AZURE_OPENAI_IMAGE_GEN_API_VERSION_PREVIOUS_DEFAULT
        ):
            profile['api_version'] = AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT
            changed = True
    return changed


# The default general upload limit is also the most an admin can set: a larger file would be refused
# by the request ceiling (config.MAX_CONTENT_LENGTH).
DEFAULT_MAX_FILE_SIZE_MB = 5000
MAX_FILE_SIZE_MB_CEILING = 5000

# Ceilings for the file types whose reader has a lower limit (functions_upload_limits.py).
UPLOAD_CATEGORY_LIMIT_DEFAULTS = {
    'upload_limit_extraction_mb': 500,
    'upload_limit_picture_mb': 64,
    'upload_limit_tabular_mb': 250,
    'upload_limit_geospatial_mb': 100,
    'upload_limit_raster_mb': 5000,
    'upload_limit_audio_mb': 300,
    'upload_limit_video_mb': 2000,
}


def normalize_upload_limit_mb(value, default, maximum):
    """A limit in whole megabytes; a missing, malformed or non-positive one is the default."""
    try:
        megabytes = int(float(value))
    except (TypeError, ValueError, OverflowError):
        megabytes = 0
    return min(megabytes if megabytes > 0 else default, maximum)


def is_geotiff_processing_enabled(settings):
    """Whether a georeferenced TIFF is read as map data. Off, every TIFF is a picture."""
    return bool((settings or {}).get('enable_geotiff_processing', True))


# Large GeoTIFF uploads, sent in blocks (functions_upload_sessions.py): key -> (default, least, most).
LARGE_UPLOAD_LIMITS = {
    'max_geospatial_file_size_mb': (51200, 1, 204800),
    'large_upload_block_size_mb': (8, 4, 32),
    'large_upload_session_idle_hours': (24, 1, 168),
    'large_upload_max_sessions_per_user': (2, 1, 20),
    'large_upload_max_pending_gb_per_user': (100, 1, 1000),
}


def get_large_upload_settings(settings):
    """The large upload switch and its limits, in the units the code uses."""
    limits = {
        key: max(least, normalize_upload_limit_mb((settings or {}).get(key), default, most))
        for key, (default, least, most) in LARGE_UPLOAD_LIMITS.items()
    }
    return {
        'enabled': bool((settings or {}).get('enable_large_geospatial_uploads', False)),
        'max_file_bytes': limits['max_geospatial_file_size_mb'] * 1024 * 1024,
        'block_bytes': limits['large_upload_block_size_mb'] * 1024 * 1024,
        'idle_hours': limits['large_upload_session_idle_hours'],
        'max_sessions': limits['large_upload_max_sessions_per_user'],
        'max_pending_bytes': limits['large_upload_max_pending_gb_per_user'] * 1024 ** 3,
    }


# The largest GeoTIFF, unpacked, that a copy for map tiles is written for. 0 writes none.
DEFAULT_GEOTIFF_MAP_COPY_MAX_MB = 10240
GEOTIFF_MAP_COPY_RANGE_MB = (0, 102400)


def get_map_copy_limit_bytes(settings):
    """The saved limit in bytes, held to its range, or the default when it isn't a number."""
    least, most = GEOTIFF_MAP_COPY_RANGE_MB
    try:
        number = int(str((settings or {}).get('geotiff_map_copy_max_mb')).strip())
    except (TypeError, ValueError):
        number = DEFAULT_GEOTIFF_MAP_COPY_MAX_MB
    return max(least, min(most, number)) * 1024 * 1024


def get_max_file_size_mb(settings):
    """The general upload limit in megabytes."""
    return normalize_upload_limit_mb(
        (settings or {}).get('max_file_size_mb'), DEFAULT_MAX_FILE_SIZE_MB, MAX_FILE_SIZE_MB_CEILING,
    )


def get_max_file_size_bytes(settings):
    """The general upload limit in bytes. Every reader of ``max_file_size_mb`` goes through here."""
    return get_max_file_size_mb(settings) * 1024 * 1024


def get_settings(use_cosmos=False, include_source=False):
    default_settings = {
        'enable_model_catalog_online_updates': False,
        # External health check
        'enable_external_healthcheck': False,
        'enable_no_auth_external_healthcheck': False,
        # Security settings
        'enable_appinsights_global_logging': False,
        'enable_debug_logging': False,
        'debug_logging_timer_enabled': False,
        'debug_timer_value': 1,
        'debug_timer_unit': 'hours',
        'debug_logging_turnoff_time': None,
        # The orchestration harness's detail records in Application Insights (from 0.261.514).
        # Off by default: one record a turn, an attempt and a failure is always written.
        'enable_orchestration_harness_telemetry': False,
        'orchestration_harness_telemetry_timer_enabled': False,
        'harness_timer_value': 1,
        'harness_timer_unit': 'hours',
        'orchestration_harness_telemetry_turnoff_time': None,
        # The Cosmos throughput check's per-request records (from 0.261.514). Off by
        # default: each refresh, each change and each failure is always written.
        'enable_cosmos_throughput_telemetry': False,
        'cosmos_throughput_telemetry_timer_enabled': False,
        'cosmos_timer_value': 1,
        'cosmos_timer_unit': 'hours',
        'cosmos_throughput_telemetry_turnoff_time': None,
        # Semantic Kernel plugin/action manifests (MCP, Databricks, RAG, etc.)
        'enable_time_plugin': True,
        'm365_retrieval_provider': 'auto',
        'm365_trusted_download_hosts': [],
        # Narrows Microsoft 365 to holders of the M365User app role (from 1.0.294).
        'require_member_of_m365_user': False,
        'enable_http_plugin': True,
        'enable_wait_plugin': True,
        'enable_math_plugin': True,
        'enable_text_plugin': True,
        'enable_default_embedding_model_plugin': False,
        # SimpleChat's shared map server, a map source for the Azure Maps action (functions_shared_maps.py).
        'enable_shared_map_server': False,
        'shared_map_server_url': '',
        'shared_map_server_audience': '',
        # Restoring a version of a shared map and undoing a change to it (functions_map_history.py).
        'enable_map_restore': True,
        # Ask AI on shared maps (functions_map_assist.py). It sends what is on the map to a model, so it starts off.
        'enable_map_ask_ai': False,
        # Azure Maps location lookups (functions_azure_maps_lookup_action.py). Each one is billed, so they start off.
        'enable_azure_maps_lookups': False,
        'azure_maps_lookup_limit_per_user': 60,
        'azure_maps_lookup_limit_per_conversation': 30,
        'azure_maps_lookup_limit_window_seconds': 600,
        # The Planetary Computer action type (functions_planetary_computer.py).
        'enable_planetary_computer_action': False,
        'planetary_computer_max_scenes_per_search': 50,

        # Imagery layers on maps (functions_map_layers.py)
        'enable_map_raster_layers': False,
        # Comparing two imagery layers with a divider and a strip of dates.
        'enable_map_compare': True,
        'enable_map_data_layers': True,
        'map_layer_tile_limit_per_user': 600,
        'map_layer_tile_limit_window_seconds': 300,
        'geotiff_map_copy_max_mb': DEFAULT_GEOTIFF_MAP_COPY_MAX_MB,
        # The Geospatial action type (functions_geospatial_operations.py). It makes no outbound call.
        'enable_geospatial_action': True,
        'geospatial_max_vertices': 20000,
        'geospatial_max_features_returned': 500,
        'enable_fact_memory_plugin': True,
        'enable_tabular_processing_plugin': False,
        'enable_analysis_deliverable_contract_telemetry': False,
        'analysis_deliverable_contract_mode': 'off',
        'enable_tabular_hierarchical_analysis': True,
        'enable_tabular_parity_contract_telemetry': False,
        'tabular_parity_contract_mode': 'off',
        'tabular_hierarchical_analysis_reduce_fan_in': 25,
        'enable_tabular_durable_run_confirmation': True,
        'tabular_durable_run_confirmation_threshold_rows': 500,
        'tabular_durable_run_confirmation_threshold_batches': 75,
        'tabular_generated_output_chunk_model_mode': 'current',
        'tabular_generated_output_chunk_model_deployment': '',
        'tabular_generated_output_model_validation_auto_retries': 3,
        'tabular_generation_rollout_percentage': 100,
        'tabular_analyze_parity_rollout_percent': 100,
        'tabular_analyze_parity_rollout_state': 'active',
        'tabular_background_handoff_mode': 'legacy',
        'tabular_request_planner_mode': 'active',
        'enable_tabular_search_shared_preflight': True,
        'enable_tabular_analyze_durable_preflight': True,
        'enable_tabular_mixed_deferred_composition_planning': False,
        'enable_tabular_multifile_execution_unit_planning': False,
        'tabular_legacy_post_tool_fallback_mode': 'enabled',
        'enable_tabular_generation_plan': True,
        'tabular_generation_plan_mode': 'shadow',
        'tabular_semantic_validation_mode': 'off',
        'tabular_semantic_repair_max_attempts': 2,
        'tabular_semantic_repair_max_rows': 100,
        'enable_tabular_compact_response_protocol': False,
        'enable_tabular_completion_driven_checkpointing': True,
        'enable_tabular_rolling_worker_pool': False,
        'enable_tabular_independent_batch_retries': False,
        'enable_tabular_generation_balanced_batches': True,
        'tabular_generation_checkpoint_writer_concurrency': 1,
        'tabular_generation_schema_probe_rows': 5,
        'tabular_generation_heartbeat_seconds': 30,
        'tabular_generation_stale_seconds': 120,
        'tabular_generation_systemic_failure_threshold': 0.5,
        'enable_multi_agent_orchestration': False,
        'enable_mixed_source_development_telemetry': False,
        # The next four follow enable_enhanced_citations on every load and save; see
        # normalize_mixed_source_derived_settings(). False matches its default.
        'enable_mixed_source_chat_search': False,
        'enable_mixed_source_conversation_continuity': False,
        'enable_cross_format_compare': False,
        'enable_cross_format_compare_one_to_many': False,
        'enable_mixed_source_relevance_candidates': True,
        # Backend-only Analyze target with no chat or workflow control; not drawn in admin.
        'enable_mixed_source_analyze_all': False,
        # One-time upgrade marker for normalize_mixed_source_settings_upgrade().
        'mixed_source_settings_version': 0,

        # Chat orchestration. Deliberately prefixed `chat_orchestration_*` rather than
        # `orchestration_*`, because `orchestration_type` and
        # `enable_multi_agent_orchestration` above already mean something entirely
        # different: which Semantic Kernel multi-agent pattern runs a selected agent.
        # This is the plan/approve/execute layer over chat, and an administrator reading
        # the settings document should not have to guess which is which.
        'enable_chat_orchestration': False,
        # Narrows chat orchestration to holders of the OrchestrationUser app role (from 1.0.142).
        'require_member_of_orchestration_user': False,
        'enable_chat_orchestration_completeness_check': True,
        # The next four are part of orchestration and on by default from 0.261.506. Each
        # switch remains so one can be turned off while its effect is measured.
        # A failed step is retried through a typed recovery instead of failing the run.
        # Bounded by chat_orchestration_max_recovery_rounds.
        'enable_chat_orchestration_reactive_loop': True,
        'chat_orchestration_max_recovery_rounds': 2,
        # The most model calls one turn may make, over all its attempts (from 0.261.514).
        'chat_orchestration_turn_call_budget': 48,
        # A failed attempt the server goes on from is shown as part of one turn that is
        # still in progress, not as a failure. Needs the reactive loop.
        'enable_chat_orchestration_one_turn': True,
        # When a failed attempt cannot usefully be run again and the server has no plan of
        # its own to follow it with, the planner is asked for one (from 0.261.552). On by
        # the project owner's decision; no test run had measured it. Needs the reactive loop.
        'enable_chat_orchestration_plan_revision': True,
        # An answer whose check says it could only state that something was not found is
        # put to the planner, which decides whether another gather can fill it; the answer
        # is held for its plan that does (from 0.261.555; the planner decides from 1.0.145).
        # On from 1.0.4 by the project owner's decision. Needs the two settings above.
        'enable_chat_orchestration_gather_again': True,
        # Keeps one record per message of what was done to answer it
        # (calls, findings, attempts, step outcomes) as codes and counts, with the
        # conversation's own run records.
        'enable_chat_orchestration_turn_ledger': True,
        # The planning model is shown a short name for each document in
        # place of its ID, and a plan that leaves a selected source unread is accepted
        # and says so, instead of being refused.
        'enable_chat_orchestration_sources_by_name': True,
        'chat_orchestration_completeness_max_corrections': 2,
        # Content prepared for a Word or PDF file is laid out with that file's own rules
        # before it is kept, and a refusal goes back to its author with the rule, place and
        # measurements for a bounded correction (from 1.0.9). Off, the rules apply only when
        # the file is rendered.
        'enable_chat_orchestration_file_content_check': True,
        'enable_chat_orchestration_actions': False,
        'chat_orchestration_default_approval_mode': 'manual',
        'chat_orchestration_timed_approval_seconds': 10,
        'chat_orchestration_allow_user_approval_override': True,
        'chat_orchestration_show_manual_controls': True,
        # Off: an orchestrated web search or Deep Research search sends only the user's
        # current message and the answers they gave to its questions, never a query the
        # planner wrote from the conversation (from 1.0.93).
        'enable_chat_orchestration_web_search_context': False,
        # Empty means every capability the deployment's other settings already allow.
        # A non-empty list narrows the registry the planner is shown.
        'chat_orchestration_enabled_capabilities': [],
        'chat_orchestration_max_steps': 8,
        'chat_orchestration_max_replans': 2,
        'chat_orchestration_step_timeout_seconds': DEFAULT_STEP_TIMEOUT_SECONDS,
        'chat_orchestration_total_timeout_seconds': DEFAULT_TOTAL_TIMEOUT_SECONDS,
        'chat_orchestration_ledger_max_bytes': 16384,
        'chat_orchestration_ledger_max_runs': 10,
        # Lets a chat plan propose a personal workflow that the user approves on a card before
        # anything is created. Off by default; the capability allowlist can also leave it out.
        'enable_chat_orchestration_workflows': False,
        # Lets a chat plan start one of the user's saved durable personal workflows when the user
        # asks for it. Off by default and independent of proposals; such a plan always waits for
        # the user to approve it, whatever the approval mode.
        'enable_chat_orchestration_workflow_runs': False,
        # Lets a plan that starts a quick saved workflow wait for it and use its result in the
        # same answer. Off by default; it also needs workflow runs and Use Workflow Results In Chat,
        # because a wait that runs out falls back to posting the result to the chat.
        'enable_chat_orchestration_workflow_run_wait': False,
        # The longest one such wait may last, before the plan's own remaining time also caps it.
        'chat_orchestration_workflow_run_wait_max_seconds': CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
        # Lets a chat plan hand work too large for a plan to a one-time durable workflow, which the
        # user approves on the plan and again on a hand-off card. Off by default and separate from
        # proposals and runs, so an upgrade never turns it on by itself.
        'enable_chat_orchestration_workflow_handoff': False,
        # Lets a user save a completed chat plan as a personal workflow that replays the frozen plan
        # as that user on a schedule. Off by default; turning it off makes existing replay
        # workflows refuse to run with a fixed reason rather than deleting them.
        'enable_workflow_plan_replay': False,
        # How many workflows created from chat one user may hold.
        'chat_orchestration_max_workflows_per_user': CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT,
        # Versions a saved chart, diagram or image keeps, its original and current one always among them.
        'artifact_revision_limit': ARTIFACT_REVISION_LIMIT_DEFAULT,
        # The kinds of saved item that workspace search can find.
        'artifact_search_types': [*ARTIFACT_SEARCH_TYPES],
        # How many hand-offs one user may start from chat in a rolling 24 hours.
        'chat_orchestration_max_workflow_handoffs_per_day': CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
        # Planner model binding. Unset falls back to the deployment's default chat model,
        # so orchestration works before an administrator picks a dedicated planner.
        'chat_orchestration_planner_deployment': '',
        'chat_orchestration_planner_model_id': '',
        'chat_orchestration_planner_model_endpoint_id': '',
        'chat_orchestration_planner_model_provider': '',
        'max_rounds_per_agent': 1,
        'workflow_max_auto_invoke_attempts': 60,
        'enable_semantic_kernel': False,
        'per_user_semantic_kernel': False,
        'orchestration_type': 'default_agent',
        'merge_global_semantic_kernel_with_workspace': False,
        'global_selected_agent': {
            'name': 'researcher',
            'is_global': True
        },
        'allow_user_agents': False,
        'allow_user_custom_endpoints': False,
        'allow_user_custom_agent_endpoints': False,
        'allow_user_plugins': False,
        'allow_user_workflows': False,
        'require_member_of_workflow_user': False,
        # The AI workflow assistant in the V2 editor. It only applies where personal workflows do.
        'enable_workflow_ai_assistant': True,
        'enable_workflow_completeness_check': True,
        'workflow_completeness_max_corrections': 2,
        # Ask AI in the V2 agent and action editors. Each scope still needs its own permission.
        'enable_agent_ai_assistant': True,
        'enable_action_ai_assistant': True,
        # Lets users ask chat about the stored results of their personal workflow runs.
        'enable_chat_workflow_results': False,
        # Lets workflow alert rules play one-shot or repeating browser sounds.
        'enable_workflow_alert_sounds': True,
        'workflow_max_tasks': 50,
        'workflow_max_loop_items': WORKFLOW_LOOP_ITEMS_DEFAULT,
        'workflow_max_repeat_iterations': WORKFLOW_REPEAT_ITERATIONS_DEFAULT,
        'workflow_min_schedule_interval_seconds': WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT,
        'allow_group_workflows': False,
        'require_group_assignment_for_group_workflows': False,
        'group_workflow_allowed_group_ids': [],
        'allow_group_agents': False,
        'allow_group_custom_endpoints': False,
        'allow_group_custom_agent_endpoints': False,
        'governance_user_endpoints': False,
        'governance_group_endpoints': False,
        'governance_global_endpoints': True,
        'governance_user_agents': False,
        'governance_group_agents': False,
        'governance_global_agents_usage': False,
        'governance_user_actions': False,
        'governance_group_actions': False,
        'governance_global_actions_usage': False,
        'enable_mcp_destination_governance': False,
        'mcp_block_unsafe_destinations': False,
        **INBOUND_MCP_SETTINGS_DEFAULTS,
        'allow_ai_foundry_agents': False,
        'allow_group_ai_foundry_agents': False,
        'allow_personal_ai_foundry_agents': False,
        'allow_new_foundry_agents': False,
        'allow_group_new_foundry_agents': False,
        'allow_personal_new_foundry_agents': False,
        'document_action_capabilities': get_default_document_action_capabilities(),
        'enable_agent_template_gallery': True,
        'agent_templates_allow_user_submission': True,
        'agent_templates_require_approval': True,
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
        'allow_group_plugins': False,
        'id': 'app_settings',
        # Control Center settings
        'control_center_last_refresh': None,  # Timestamp of last data refresh
        'control_center_auto_refresh_enabled': True,
        'control_center_auto_refresh_time': '02:00',
        'control_center_auto_refresh_hour': 2,
        'control_center_auto_refresh_minute': 0,
        'control_center_auto_refresh_timezone': 'America/New_York',
        'control_center_auto_refresh_next_run': None,
        # -- Your entire default dictionary here --
        'app_title': 'Simple Chat',
        'landing_page_text': 'You can add text here and it supports Markdown. '
                             'You agree to our [acceptable user policy](acceptable_use_policy.html) by using this service.',
        'landing_page_alignment': 'left',
        'landing_page_content_width': 'standard',
        'landing_page_logo_scale_percent': 100,
        'show_logo': False,
        # Where the application title is shown. These replaced the single
        # ``hide_app_title`` switch; see normalize_app_title_visibility_settings.
        'show_app_title_in_navigation': True,
        'show_app_title_on_home_page': True,
        'show_app_title_on_public_pages': True,
        'custom_logo_base64': '',
        'logo_version': 1,
        'custom_logo_dark_base64': '',
        'logo_dark_version': 1,
        'custom_favicon_base64': '',
        'favicon_version': 1,
        'enable_terms_of_use': False,
        'terms_of_use_title': 'Terms of Use',
        'terms_of_use_message': '',
        'terms_of_use_frequency': 'once',
        'terms_of_use_decline_redirect_url': '/',
        'terms_of_use_accept_button_text': 'Accept and continue',
        'terms_of_use_decline_button_text': 'Cancel',
        'enable_ai_notice': False,
        'ai_notice_message': '',
        'ai_notice_frequency': 'non_dismissible',
        'enable_dark_mode_default': False,
        # V2 color customization. None keeps the SimpleChat default palette.
        'v2_color_scheme': None,
        'allow_user_custom_color_modes': True,
        'allow_user_theme_cards': True,
        'require_readable_custom_colors': True,
        # V2 glass opacity: 50 is the standard frosted glass, 100 fully solid. Bounds and
        # meaning live with the field in admin_settings_fields.py.
        'v2_glass_opacity_percent': 50,
        'enable_left_nav_default': True,
        'ui_mode_policy': 'both',
        'ui_default_mode': 'modern',
        'release_notifications_registered': False,
        'release_notifications_name': '',
        'release_notifications_email': '',
        'release_notifications_org': '',
        'release_notifications_registered_at': '',
        'release_notifications_updated_at': '',

        # GPT Settings
        'enable_gpt_apim': False,
        'azure_openai_gpt_endpoint': '',
        'azure_openai_gpt_api_version': '2024-05-01-preview',
        'azure_openai_gpt_authentication_type': 'key',
        'azure_openai_gpt_subscription_id': '',
        'azure_openai_gpt_resource_group': '',
        'azure_openai_gpt_key': '',
        'gpt_model': {
            "selected": [],
            "all": []
        },
        'enable_multi_model_endpoints': True,
        'model_endpoints': [],
        'allow_private_custom_model_endpoints': False,
        'allow_insecure_custom_model_endpoints': False,
        'custom_model_endpoint_ca_bundle_path': '',
        'model_endpoint_identity_header_enabled': False,
        'model_endpoint_identity_header_name': DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
        'model_endpoint_identity_header_value_type': DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
        'model_endpoint_identity_header_hmac_secret': secrets.token_urlsafe(48),
        'enable_default_model_for_new_conversations': False,
        'default_model_selection': {
            'endpoint_id': '',
            'model_id': '',
            'provider': ''
        },
        'default_reasoning_effort': '',
        'multi_endpoint_migrated_at': None,
        'multi_endpoint_migration_notice': {
            'enabled': False,
                'message': '',
            'created_at': None
        },
        'azure_apim_gpt_endpoint': '',
        'azure_apim_gpt_subscription_key': '',
        'azure_apim_gpt_deployment': '',
        'azure_apim_gpt_api_version': '',

        # Embeddings Settings
        'enable_embedding_apim': False,
        'azure_openai_embedding_endpoint': '',
        'azure_openai_embedding_api_version': '2024-05-01-preview',
        'azure_openai_embedding_authentication_type': 'key',
        'azure_openai_embedding_subscription_id': '',
        'azure_openai_embedding_resource_group': '',
        'azure_openai_embedding_key': '',
        'embedding_model': {
            "selected": [],
            "all": []
        },
        'azure_apim_embedding_endpoint': '',
        'azure_apim_embedding_subscription_key': '',
        'azure_apim_embedding_deployment': '',
        'azure_apim_embedding_api_version': '',

        # Image Generation Settings
        'enable_image_generation': False,
        'enable_image_gen_apim': False,
        'azure_openai_image_gen_endpoint': '',
        'azure_openai_image_gen_api_version': AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT,
        'azure_openai_image_gen_authentication_type': 'key',
        'azure_openai_image_gen_subscription_id': '',
        'azure_openai_image_gen_resource_group': '',
        'azure_openai_image_gen_key': '',
        'image_gen_model': {
            "selected": [],
            "all": []
        },
        'azure_apim_image_gen_endpoint': '',
        'azure_apim_image_gen_subscription_key': '',
        'azure_apim_image_gen_deployment': '',
        'azure_apim_image_gen_api_version': '',

        # Redis Cache Settings
        'enable_redis_cache': False,
        'enable_cosmos_replay_index_exclusion': False,
        'redis_url': '',
        'redis_key': '',
        # Every reader treats an empty value as key authentication, so seeding 'key'
        # changes nothing at runtime and lets the admin select show what is in effect.
        'redis_auth_type': 'key',
        'redis_service_type': 'auto',
        'redis_port': '',

        # App Maintenance Settings
        'enable_app_maintenance': True,
        'enable_startup_app_maintenance': True,
        'app_maintenance_check_interval_seconds': 3600,
        'app_maintenance_job_lease_seconds': 300,
        'app_maintenance_apply_cosmos_indexing_policies': False,
        'enable_document_access_index_container': True,
        'enable_document_access_index_write_through': True,
        'enable_document_access_index_reads': True,
        'enable_dai_debug': False,
        'enable_document_access_index_shadow_validation': False,
        'enable_startup_document_access_index_backfill': True,
        'document_access_index_backfill_batch_size': 200,
        'document_access_index_repair_batch_size': 100,
        'document_access_index_active_maintenance_interval_seconds': 30,
        'enable_document_access_index_cache': True,
        'document_access_index_cache_ttl_seconds': 900,
        'custom_pages_nav_cache_ttl_seconds': 60,
        'chat_bootstrap_cache_ttl_seconds': 300,
        'enable_conversation_cache': True,
        'conversation_cache_ttl_seconds': 120,
        'model_stream_read_timeout_seconds': 120,
        'document_action_timeout_seconds': 300,
        'stream_disconnect_grace_seconds': 60,
        'model_call_max_retries': 1,

        # Cosmos DB Throughput Scale Settings
        **get_default_cosmos_throughput_settings(),


        # Workspaces
        'enable_user_workspace': True,
        'enable_group_workspaces': True,
        'enable_group_creation': True,
        'require_member_of_create_group': False,
        'require_owner_for_group_agent_management': False,
        'enable_public_workspaces': False,
        'public_workspace_display_name': '',
        'require_member_of_create_public_workspace': False,
        'enable_file_sharing': False,
        'allow_personal_workspace_file_downloads': False,
        'allow_group_workspace_file_downloads': False,
        'require_group_assignment_for_file_downloads': False,
        'file_download_allowed_group_ids': [],
        'allow_public_workspace_file_downloads': False,
        'require_public_workspace_assignment_for_file_downloads': False,
        'file_download_allowed_public_workspace_ids': [],
        'enable_chat_file_uploads': True,
        'enable_conversation_contents_drawer': True,
        'enable_context_usage_display': True,
        # Follow-up questions and memory suggestions under each answer
        # (functions_turn_follow_through). Memory suggestions also need Fact Memory.
        'enable_suggested_follow_ups': True,
        'enable_memory_suggestions': True,
        'enable_chat_links': True,
        'require_member_of_chat_file_upload_user': False,
        'enforce_workspace_scope_lock': True,

        # File Sync
        'enable_file_sync': False,
        'enable_file_sync_personal': True,
        'enable_file_sync_group': True,
        'enable_file_sync_public': False,
        'file_sync_personal_require_app_role': False,
        'require_group_assignment_for_file_sync': False,
        'file_sync_allowed_group_ids': [],
        'require_public_workspace_assignment_for_file_sync': False,
        'file_sync_allowed_public_workspace_ids': [],
        'file_sync_personal_admin_only': False,
        'file_sync_group_admin_only': False,
        'file_sync_public_admin_only': False,
        'file_sync_visible_source_types': ['smb', 'azure_files'],
        'file_sync_max_sources_per_scope': 10,
        'file_sync_min_schedule_interval_minutes': 15,
        'file_sync_max_files_per_run': 1000,
        'file_sync_max_bytes_per_run': 5368709120,
        'file_sync_max_concurrent_runs': 2,
        'file_sync_allow_recursive_sources': True,
        'file_sync_default_remote_delete_policy': 'ignore',
        'file_sync_debug_logging': True,

        # Multimedia
        'enable_video_file_support': False,
        'enable_audio_file_support': False,
        'enable_chat_completion_audio_cues': False,
        'chat_completion_audio_cues_updated_at': None,

        # Metadata Extraction
        'enable_extract_meta_data': False,
        'metadata_extraction_model': '',
        'metadata_extraction_model_selection': {
            'endpoint_id': '',
            'model_id': '',
            'provider': ''
        },
        
        'enable_summarize_content_history_for_search': False,
        'number_of_historical_messages_to_summarize': 10,
        'enable_summarize_content_history_beyond_conversation_history_limit': False,

        # Multi-Modal Vision Analysis
        'enable_multimodal_vision': False,
        'multimodal_vision_model': '',
        'multimodal_vision_model_selection': {
            'endpoint_id': '',
            'model_id': '',
            'provider': ''
        },

        # Document Classification
        'enable_document_classification': False,
        'document_classification_categories': [
            {"label": "None", "color": "#808080"},
            {"label": "N/A", "color": "#808080"},
            {"label": "Pending", "color": "#0000FF"}
        ],

        # External Links
        'enable_external_links': False,
        'external_links_menu_name': 'External Links',
        'external_links_force_menu': False,
        'external_links': [
            {"label": "Acceptable Use Policy", "url": "https://example.com/policy"},
            {"label": "Prompt Ideas", "url": "https://example.com/prompts"}
        ],

        # Custom Pages
        'enable_custom_pages': False,
        'custom_pages_menu_name': 'Custom Pages',
        'custom_pages_force_menu': False,

        # Support Menu
        'enable_support_menu': False,
        'support_menu_name': 'Support',
        'enable_support_send_feedback': True,
        'support_feedback_recipient_email': '',
        'enable_support_latest_features': True,
        'enable_support_latest_feature_documentation_links': False,
        'support_latest_features_visibility': get_default_support_latest_features_visibility(),

        # Enhanced Citations
        'enable_enhanced_citations': False,
        'enable_enhanced_citations_mount': False,
        'enhanced_citations_mount': '/view_documents',
        'office_docs_storage_account_url': '',
        'office_docs_storage_account_blob_endpoint': '',
        'office_docs_authentication_type': 'key',
        'office_docs_key': '',
        'video_files_storage_account_url': '',
        'video_files_authentication_type': 'key',
        'video_files_key': '',
        'audio_files_storage_account_url': '',
        'audio_files_authentication_type': 'key',
        'audio_files_key': '',

        # Safety (Content Safety) Settings
        'enable_content_safety': False,
        'content_safety_category_thresholds': {
            category_key: CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT
            for category_key in CONTENT_SAFETY_CATEGORY_KEYS
        },
        'enable_content_screening': False,
        'enable_content_screening_workspace_uploads': True,
        'enable_content_screening_chat_input': False,
        'enable_content_screening_chat_output': False,
        'enable_content_safety_chat_input': True,
        'enable_content_safety_chat_output': False,
        'chat_content_output_mode': 'stream_then_check',
        'chat_content_scan_failure_action': 'allow_unchecked',
        'content_safety_violation_message': CONTENT_SAFETY_VIOLATION_MESSAGE_DEFAULT,
        'content_safety_include_trigger_information': True,
        'require_member_of_safety_violation_admin': False,
        'require_member_of_control_center_admin': False,
        'require_member_of_control_center_dashboard_reader': False,
        'content_safety_endpoint': '',
        'content_safety_key': '',
        'content_safety_authentication_type': 'key',
        'enable_content_safety_apim': False,
        'azure_apim_content_safety_endpoint': '',
        'azure_apim_content_safety_subscription_key': '',

        # User Feedback / Conversation Archiving
        'enable_user_feedback': True,
        'enable_desktop_notifications': False,
        'require_member_of_feedback_admin': False,
        'enable_conversation_archiving': False,

        # Review center AI assist: suggested reviews for feedback and safety records, which a
        # reviewer applies or dismisses. The guidance is admin-authored and never sent to browsers.
        'enable_admin_review_ai_assistant': False,
        'admin_review_ai_guidance': '',

        # Processing Thoughts
        'enable_thoughts': True,

        # Collaborative Conversations
        'enable_collaborative_conversations': True,
        # Stage files generated by non-owner participants until an approver releases them.
        'require_shared_conversation_file_approval': True,

        # Search and Extract
        'azure_ai_search_endpoint': '',
        'azure_ai_search_key': '',
        'azure_ai_search_authentication_type': 'key',
        'enable_ai_search_apim': False,
        'azure_apim_ai_search_endpoint': '',
        'azure_apim_ai_search_subscription_key': '',
        'enable_chunk_size_override': False,
        'chunk_size': {
            'txt': {'value': 400, 'unit': 'words'},
            'log': {'value': 1000, 'unit': 'words'},
            'doc': {'value': 400, 'unit': 'words'},
            'docm': {'value': 400, 'unit': 'words'},
            'docx': {'value': WORD_CHUNK_SIZE, 'unit': 'words'},
            'msg': {'value': 400, 'unit': 'words'},
            'html': {'value': 1200, 'unit': 'words'},
            'md': {'value': 1200, 'unit': 'words'},
            'xml': {'value': 4000, 'unit': 'characters'},
            'yaml': {'value': 4000, 'unit': 'characters'},
            'yml': {'value': 4000, 'unit': 'characters'},
            'json': {'value': 4000, 'unit': 'characters'},
            'csv': {'value': 800, 'unit': 'characters'},
            'excel': {'value': 800, 'unit': 'characters'},
            'transcript': {'value': 400, 'unit': 'words'},
            'pdf': {'value': 1, 'unit': 'pages'},
            'pptx': {'value': 1, 'unit': 'slides'},
            'vsdx': {'value': 1, 'unit': 'pages'}
        },
        
        # Search Result Caching
        'enable_search_result_caching': True,
        'search_cache_ttl_seconds': 300,

        # Service health warnings surfaced to admins and workspace users
        'service_health': get_default_service_health(),

        'azure_document_intelligence_endpoint': '',
        'azure_document_intelligence_key': '',
        'azure_document_intelligence_authentication_type': 'key',
        'document_intelligence_pdf_image_extraction_mode': 'read',
        'document_intelligence_auto_sample_pages': DOCUMENT_INTELLIGENCE_AUTO_SAMPLE_PAGES_DEFAULT,
        # Formula extraction is a billed Document Intelligence add-on, so it stays off by default.
        'enable_document_intelligence_formula_extraction': False,
        'enable_document_intelligence_apim': False,
        'azure_apim_document_intelligence_endpoint': '',
        'azure_apim_document_intelligence_subscription_key': '',

        # Enhanced extraction. Standard is always Document Intelligence prebuilt-read; Enhanced uses
        # Azure AI Content Understanding in Azure commercial clouds and falls back to Document
        # Intelligence prebuilt-layout everywhere else.
        'enable_enhanced_extraction': False,
        'azure_content_understanding_endpoint': '',
        'azure_content_understanding_key': '',
        'azure_content_understanding_authentication_type': 'key',
        'azure_content_understanding_api_version': CONTENT_UNDERSTANDING_API_VERSION_DEFAULT,
        'azure_content_understanding_analyzer_id': CONTENT_UNDERSTANDING_DOCUMENT_ANALYZER_DEFAULT,
        'azure_content_understanding_image_analyzer_id': CONTENT_UNDERSTANDING_IMAGE_ANALYZER_DEFAULT,
        'enable_office_embedded_image_analysis': True,
        'office_embedded_image_min_pixels': OFFICE_EMBEDDED_IMAGE_MIN_PIXELS_DEFAULT,
        'office_embedded_image_max_per_document': OFFICE_EMBEDDED_IMAGE_MAX_PER_DOCUMENT_DEFAULT,

        # Web search (via Azure AI Foundry agent)
        'enable_web_search': False,
        'web_search_provider': 'foundry',
        'web_iq_consent_accepted': False,
        'web_iq_news_enabled': False,
        'web_iq_image_mode': 'off',
        'web_iq_video_mode': 'off',
        'web_iq': {
            'endpoint': 'https://api.microsoft.ai/v3',
            'authentication_type': 'key',
            'key': '', 'tenant_id': '', 'client_id': '', 'client_secret': '', 'app_id': '',
            'language': 'en', 'region': 'US', 'max_results': 10, 'max_length': 3000,
        },
        'web_search_consent_accepted': False,
        'enable_web_search_user_notice': False,  # Show popup to users explaining their message will be sent to Bing
        'web_search_user_notice_text': WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT,
        'web_search_agent': {
            'agent_type': 'aifoundry',
            'azure_openai_gpt_endpoint': '',
            'azure_openai_gpt_api_version': '',
            'azure_openai_gpt_deployment': '',
            'other_settings': {
                'azure_ai_foundry': {
                    'agent_id': '',
                    'endpoint': '',
                    'api_version': 'v1',
                    'authentication_type': 'managed_identity',
                    'managed_identity_type': 'system_assigned',
                    'managed_identity_client_id': '',
                    'tenant_id': '',
                    'client_id': '',
                    'client_secret': '',
                    'cloud': '',
                    'authority': '',
                    'notes': ''
                }
            }
        },

        # URL Access and Deep Research (bounded source-page inspection for web evidence)
        'enable_url_access': False,
        'url_access_max_chat_urls_per_turn': 10,
        'url_access_max_workflow_urls_per_run': 50,
        'url_access_allowed_domains': [],
        'url_access_blocked_domains': [],
        'require_member_of_url_access_user': False,
        'enable_source_review': False,
        'require_member_of_deep_research_user': False,
        'source_review_allow_internal_hosts': False,
        'enable_deep_source_review': True,
        'source_review_default_mode': 'manual',
        'source_review_max_pages_per_turn': 10,
        'source_review_max_seed_pages_per_turn': 10,
        'source_review_max_depth': 2,
        'source_review_timeout_seconds': 30,
        'source_review_max_redirects': 5,
        'source_review_max_bytes_per_page': 5000000,
        'deep_research_max_user_urls_per_turn': 100,
        'deep_research_max_search_queries_per_turn': 8,
        'deep_research_enable_query_planning': True,
        'deep_research_enable_ledger_artifact': True,
        'source_review_enable_llm_planning': True,
        'source_review_allow_js_rendering': True,
        'source_review_js_load_more_clicks': 12,
        'source_review_respect_robots_txt': True,
        'source_review_allowed_domains': [],
        'source_review_blocked_domains': [],
        'source_review_allowed_users': [],
        'source_review_blocked_users': [],
        'source_review_audit_logging': True,

        # Authentication & Redirect Settings
        'enable_front_door': False,
        'front_door_url': '',

        # Other
        'max_file_size_mb': DEFAULT_MAX_FILE_SIZE_MB,
        **UPLOAD_CATEGORY_LIMIT_DEFAULTS,
        'enable_geotiff_processing': True,
        'enable_large_geospatial_uploads': False,
        **{key: default for key, (default, _least, _most) in LARGE_UPLOAD_LIMITS.items()},
        'max_generated_chat_artifact_size_mb': 500,
        'tabular_preview_max_blob_size_mb': 200,
        'conversation_history_limit': 10,
        'enable_idle_timeout': False,
        'idle_timeout_minutes': 30,
        'idle_warning_minutes': 28,
        'idle_warning_message': "You've been inactive for a while.",
        'default_system_prompt': '',
        # Access denied message shown on the home page for signed-in users who lack required roles.
        # Default is hard-coded; admins can override via Admin Settings (persisted in Cosmos DB).
        'access_denied_message': 'You are logged in but do not have the required permissions to access this application.\nPlease contact an administrator for access.',
        # Markdown message shown whenever a request is rate limited (HTTP 429).
        # Leaving the toggle off keeps the built-in default, so a throttled user
        # always gets a usable explanation.
        'enable_custom_rate_limit_message': False,
        'rate_limit_message': RATE_LIMIT_MESSAGE_DEFAULT,
        'access_request_button_enabled': False,
        'access_request_button_text': 'Request Access',
        'access_request_page_url': '/custom/request-access',
        'enable_file_processing_logs': True,
        'file_processing_logs_timer_enabled': False,
        'file_timer_value': 1,
        'file_timer_unit': 'hours',
        'file_processing_logs_turnoff_time': None,
        # Streaming settings
        'streamingEnabled': True,
        
        # Reasoning effort settings (per-model)
        'reasoningEffortSettings': {},

        # Video file settings with Azure Video Indexer Settings
        'video_indexer_endpoint': video_indexer_endpoint,
        'video_indexer_location': '',
        'video_indexer_account_id': '',
        'video_indexer_resource_group': '',
        'video_indexer_subscription_id': '',
        'video_indexer_account_name': '',
        'video_indexer_arm_api_version': DEFAULT_VIDEO_INDEXER_ARM_API_VERSION,
        'video_index_timeout': 600,

        # Audio file settings with Azure speech service
        "speech_service_endpoint": '',
        "speech_service_location": '',
        "speech_service_subscription_id": '',
        "speech_service_resource_group": '',
        "speech_service_resource_name": '',
        "speech_service_resource_id": '',
        "speech_service_locale": "en-US",
        "speech_service_key": "",
        "speech_service_authentication_type": "key",  # 'key' or 'managed_identity'
        
        # Speech-to-text chat input
        "enable_speech_to_text_input": False,
        
        # Text-to-speech chat output
        "enable_text_to_speech": False,
        
        #key vault settings
        'enable_key_vault_secret_storage': False,
        'key_vault_name': '',
        'key_vault_identity': '',
        'enable_key_vault_secret_expiration_reminders': False,
        'key_vault_secret_expiration_default_lead_days': 30,
        'key_vault_secret_expiration_default_contact_email': '',
        'key_vault_secret_expiration_require_expiration': False,
        'key_vault_secret_expiration_emit_contact_email_in_telemetry': False,
        'key_vault_secret_expiration_admin_roles': ['Admin'],
        'key_vault_secret_expiration_scan_interval_seconds': 21600,
        
        # Retention Policy Settings
        'enable_retention_policy_personal': False,
        'enable_retention_policy_group': False,
        'enable_retention_policy_public': False,
        'retention_policy_execution_hour': 2,  # Run at 2 AM by default (0-23)
        'retention_policy_last_run': None,  # ISO timestamp of last execution
        'retention_policy_next_run': None,  # ISO timestamp of next scheduled execution
        'retention_conversation_min_days': 1,
        'retention_conversation_max_days': 3650,  # ~10 years
        'retention_document_min_days': 1,
        'retention_document_max_days': 3650,  # ~10 years
        # Default retention policies for each workspace type
        # 'none' means no automatic deletion (users can still set their own)
        # Numeric values (e.g., 30, 60, 90, 180, 365, 730) represent days
        'default_retention_conversation_personal': 'none',
        'default_retention_document_personal': 'none',
        'default_retention_conversation_group': 'none',
        'default_retention_document_group': 'none',
        'default_retention_conversation_public': 'none',
        'default_retention_document_public': 'none',
    }

    def _format_result(settings_payload, source):
        if isinstance(settings_payload, dict):
            settings_payload = _apply_tabular_parity_env_kill_switch(settings_payload)
            settings_payload = _apply_mixed_source_env_kill_switch(settings_payload)
        if include_source:
            return settings_payload, source
        return settings_payload

    def normalize_loaded_settings(settings_item, *, include_terms_revision=True):
        legacy_multi_endpoint_setting_missing = 'enable_multi_model_endpoints' not in settings_item
        legacy_control_center_schedule = (
            'control_center_auto_refresh_timezone' not in settings_item
        )
        # Enhanced extraction gained an explicit enable toggle. Deployments that already selected
        # Enhanced or Auto must keep it, otherwise they would silently downgrade to Standard and
        # then lose the stored mode on the next admin settings save.
        legacy_enhanced_extraction = 'enable_enhanced_extraction' not in settings_item
        legacy_enhanced_extraction_mode = normalize_document_intelligence_pdf_image_extraction_mode(
            settings_item.get('document_intelligence_pdf_image_extraction_mode')
        )
        legacy_control_center_time = settings_item.get('control_center_auto_refresh_time')
        if not isinstance(legacy_control_center_time, str):
            legacy_hour = settings_item.get('control_center_auto_refresh_hour', 6)
            legacy_minute = settings_item.get('control_center_auto_refresh_minute', 0)
            if not isinstance(legacy_hour, int):
                legacy_hour = 6
            if not isinstance(legacy_minute, int):
                legacy_minute = 0
            legacy_control_center_time = f"{legacy_hour:02d}:{legacy_minute:02d}"

        # Before the defaults merge, which would otherwise fill the new switches with True.
        normalize_app_title_visibility_settings(settings_item)

        # Merge default_settings in, to fill in any missing or nested keys
        deep_merge_dicts(default_settings, settings_item)
        merged = settings_item
        if legacy_multi_endpoint_setting_missing:
            merged['enable_multi_model_endpoints'] = False
        if legacy_control_center_schedule:
            if legacy_control_center_time == '06:00':
                merged['control_center_auto_refresh_time'] = '02:00'
                merged['control_center_auto_refresh_hour'] = 2
                merged['control_center_auto_refresh_minute'] = 0
                merged['control_center_auto_refresh_timezone'] = 'America/New_York'
            else:
                merged['control_center_auto_refresh_timezone'] = 'UTC'
            merged['control_center_auto_refresh_next_run'] = None
        if legacy_enhanced_extraction and legacy_enhanced_extraction_mode in ('layout', 'auto'):
            merged['enable_enhanced_extraction'] = True
        apply_custom_endpoint_setting_migration(merged)
        normalize_group_workflow_assignment_settings(merged)
        normalize_agents_page_promoted_popular_settings(merged)
        normalize_document_access_index_required_settings(merged)
        normalize_inbound_mcp_settings(merged)
        normalize_public_workspace_display_settings(merged)
        normalize_retired_orchestration_settings(merged)
        normalize_content_screening_availability(merged)
        normalize_key_vault_reminder_settings(merged)
        normalize_model_endpoint_identity_header_settings(merged)
        normalize_tabular_parity_durable_preflight_defaults(merged)
        if include_terms_revision:
            normalize_terms_of_use_revision(merged)
        normalize_image_generation_api_version_settings(merged)
        normalize_image_connection_api_version_settings(merged)

        merged['enable_tabular_processing_plugin'] = is_tabular_processing_enabled(merged)
        normalize_mixed_source_derived_settings(merged)
        normalize_mixed_source_settings_upgrade(merged)
        normalize_orchestration_harness_settings_upgrade(merged)

        return merged

    try:
        store = _get_app_settings_store()
        settings_source = "cosmos_forced" if use_cosmos else "shared"
        try:
            settings_item = store.read(use_cosmos=use_cosmos)
        except CosmosResourceNotFoundError:
            settings_item = store.write(normalize_loaded_settings, defaults=default_settings)
            settings_source = "cosmos_default_created"
        merged = normalize_loaded_settings(copy.deepcopy(settings_item))
        if merged != settings_item:
            try:
                # Re-run migrations against the authoritative document, not the
                # read snapshot. OCC retries preserve concurrent admin changes.
                merged = store.write(normalize_loaded_settings)
            except (SettingsUnavailableError, SettingsConflictError) as error:
                # Reads remain available during an outage; migrations are deferred,
                # not reported as persisted or written via a second version source.
                merged = normalize_loaded_settings(store.read(use_cosmos=True), include_terms_revision=False)
                log_event(
                    "[ASC] Settings migration deferred; shared writes are unavailable.",
                    extra={"error_type": type(error).__name__},
                    level=logging.WARNING,
                )
            else:
                log_event(
                    "[ASC] App settings defaults or migrations were persisted.",
                    extra={"settings_source": settings_source},
                    level=logging.INFO,
                )
        return _format_result(attach_public_workspace_label_context(merged), settings_source)

    except Exception as e:
        log_event(
            "Error retrieving app settings.",
            extra={
                "error": str(e),
                "use_cosmos": use_cosmos
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return _format_result(None, "error")


def get_rate_limit_message(settings=None):
    """Return the configured Markdown message for a rate limited (429) response.

    Callers that already hold a settings dict should pass it in; the rest can
    rely on the lookup here so no 429 surface has to reach for settings itself.
    """
    resolved_settings = settings if isinstance(settings, dict) else get_settings()
    return build_rate_limit_message(resolved_settings)


def get_model_endpoint_ca_bundle_registry(settings):
    """Build lazy CA storage from this operation's settings and initialized handles."""
    def log_ca(action, **properties):
        log_event(
            f"[MODEL_CA_BUNDLES] Certificate bundle {action}.",
            extra=properties, level=logging.INFO,
        )

    def fence_global(expected_etag):
        try:
            _get_app_settings_store().write(lambda document: document, expected_etag=expected_etag)
        except SettingsConflictError:
            # A newer conditional write already fenced the abandoned writer.
            return

    return CABundleRegistry(
        cosmos_settings_container,
        lambda: build_enhanced_citations_blob_service_client(settings),
        {
            "settings": cosmos_settings_container,
            "user_settings": cosmos_user_settings_container,
            "groups": cosmos_groups_container,
        },
        global_source_fence=fence_global, log=log_ca,
    )


@contextmanager
def reserve_model_endpoint_ca_references(kind, source_id, old_endpoints, new_endpoints, expected_etag, *, settings=None):
    """Existing configurations without managed bundles incur no registry I/O."""
    if not (endpoint_ca_bundle_ids(old_endpoints) | endpoint_ca_bundle_ids(new_endpoints)):
        yield False
        return
    settings = get_settings() if settings is None else settings
    registry = get_model_endpoint_ca_bundle_registry(settings)
    with registry.reserve_references(kind, source_id, old_endpoints, new_endpoints, expected_etag):
        yield True


def validate_model_endpoint_ca_choices(endpoints, settings):
    bundle_ids = endpoint_ca_bundle_ids(endpoints)
    if bundle_ids:
        registry = get_model_endpoint_ca_bundle_registry(settings)
        for bundle_id in bundle_ids:
            registry.validate_selection(bundle_id)


def resolve_model_endpoint_ca_trust(endpoint, settings, legacy_path):
    connection = (endpoint or {}).get("connection") or {}
    mode, bundle_id = normalize_ca_bundle_reference(connection)
    if mode == "public":
        return ""
    if not bundle_id:
        return legacy_path
    if settings is None:
        raise ValueError("Current application settings are required to resolve a managed CA bundle.")
    pem, revision, digest = get_model_endpoint_ca_bundle_registry(settings).resolve(bundle_id)
    return ManagedCABundle(bundle_id, revision, digest, pem)


def validate_content_screening_settings(new_settings, current_settings, *, repository=None):
    """Validate activation/dependency changes without modifying persisted holds."""
    if not isinstance(new_settings, dict) or not isinstance(current_settings, dict):
        raise ScreeningValidationError()
    if any(key.startswith('content_screening') for key in new_settings):
        raise ScreeningValidationError()
    for key in (
        'enable_content_screening', 'enable_content_screening_workspace_uploads',
        'enable_content_screening_chat_input', 'enable_content_screening_chat_output',
        'enable_content_safety_chat_input', 'enable_content_safety_chat_output',
    ):
        if key in new_settings and type(new_settings[key]) is not bool:
            raise ScreeningValidationError("Content check switches must be boolean values.")
    for key, choices in {
        'chat_content_output_mode': ('stream_then_check', 'check_before_display'),
        'chat_content_scan_failure_action': ('allow_unchecked', 'block'),
    }.items():
        if key in new_settings and new_settings[key] not in choices:
            raise ScreeningValidationError("The chat content check behavior is invalid.")
    if not CONTENT_SCREENING_AVAILABLE:
        if new_settings.get('enable_content_screening') is True:
            raise ScreeningUnavailableError()
        return
    merged = {**current_settings, **new_settings}
    if merged.get('enable_content_screening') is not True:
        return
    uploads_enabled = merged.get('enable_content_screening_workspace_uploads', True) is True
    if uploads_enabled and merged.get('enable_enhanced_citations') is not True:
        raise ScreeningCitationsRequiredError()
    storage_fields = (
        'office_docs_storage_account_url', 'office_docs_storage_account_blob_endpoint',
        'office_docs_key', 'office_docs_authentication_type',
    )
    activating = current_settings.get('enable_content_screening') is not True
    activating_uploads = uploads_enabled and current_settings.get('enable_content_screening_workspace_uploads', True) is not True
    storage_changed = any(
        field in new_settings and new_settings[field] != current_settings.get(field)
        for field in storage_fields
    )
    if activating or storage_changed or any(key.startswith('enable_content_screening') for key in new_settings):
        # The screening service reads settings, so it is a platform hook.
        validate_screening_configuration = platform_hook('validate_screening_configuration')

        try:
            validate_screening_configuration(
                merged, repository=repository,
                check_storage=uploads_enabled and (activating or activating_uploads or storage_changed),
                proposed_settings=True,
                allow_missing_policy=new_settings.get('enable_content_screening') is True,
                document_operation=uploads_enabled,
            )
        except ScreeningError:
            raise
        except Exception:
            raise ScreeningConfigurationError() from None


def update_settings(new_settings, *, expected_etag=None):
    """Merge intended changes into Cosmos with OCC and shared-cache publication."""
    if isinstance(new_settings, dict) and 'workflow_max_loop_items' in new_settings:
        new_settings = {
            **new_settings,
            'workflow_max_loop_items': validate_workflow_max_loop_items(
                new_settings['workflow_max_loop_items']
            ),
        }
    if isinstance(new_settings, dict) and 'workflow_max_repeat_iterations' in new_settings:
        new_settings = {
            **new_settings,
            'workflow_max_repeat_iterations': validate_workflow_max_repeat_iterations(
                new_settings['workflow_max_repeat_iterations']
            ),
        }
    if isinstance(new_settings, dict) and 'enable_chat_workflow_results' in new_settings:
        # Only a real boolean true lets chat read workflow results; a string or number saves as off.
        new_settings = {
            **new_settings,
            'enable_chat_workflow_results': new_settings['enable_chat_workflow_results'] is True,
        }
    if isinstance(new_settings, dict) and 'enable_workflow_alert_sounds' in new_settings:
        # Only a real boolean false silences workflow alert sounds; a string or number keeps the default on.
        new_settings = {
            **new_settings,
            'enable_workflow_alert_sounds': new_settings['enable_workflow_alert_sounds'] is not False,
        }
    if isinstance(new_settings, dict) and 'workflow_min_schedule_interval_seconds' in new_settings:
        new_settings = {
            **new_settings,
            'workflow_min_schedule_interval_seconds': validate_workflow_min_schedule_interval_seconds(
                new_settings['workflow_min_schedule_interval_seconds']
            ),
        }
    if isinstance(new_settings, dict) and 'enable_chat_orchestration_workflows' in new_settings:
        # Only a real boolean true turns workflow proposals on; a string or number saves as off.
        new_settings = {
            **new_settings,
            'enable_chat_orchestration_workflows': new_settings['enable_chat_orchestration_workflows'] is True,
        }
    if isinstance(new_settings, dict) and 'enable_chat_orchestration_workflow_runs' in new_settings:
        # Only a real boolean true lets chat plans start saved workflows; anything else saves as off.
        new_settings = {
            **new_settings,
            'enable_chat_orchestration_workflow_runs': new_settings['enable_chat_orchestration_workflow_runs'] is True,
        }
    if isinstance(new_settings, dict) and 'enable_chat_orchestration_workflow_run_wait' in new_settings:
        # Only a real boolean true lets a plan wait for a saved workflow; anything else saves as off.
        new_settings = {
            **new_settings,
            'enable_chat_orchestration_workflow_run_wait': (
                new_settings['enable_chat_orchestration_workflow_run_wait'] is True
            ),
        }
    if isinstance(new_settings, dict) and 'chat_orchestration_workflow_run_wait_max_seconds' in new_settings:
        new_settings = {
            **new_settings,
            'chat_orchestration_workflow_run_wait_max_seconds': (
                validate_chat_orchestration_workflow_run_wait_max_seconds(
                    new_settings['chat_orchestration_workflow_run_wait_max_seconds']
                )
            ),
        }
    if isinstance(new_settings, dict) and 'enable_chat_orchestration_workflow_handoff' in new_settings:
        # Only a real boolean true lets chat plans hand work off; anything else saves as off.
        new_settings = {
            **new_settings,
            'enable_chat_orchestration_workflow_handoff': (
                new_settings['enable_chat_orchestration_workflow_handoff'] is True
            ),
        }
    if isinstance(new_settings, dict) and 'enable_workflow_plan_replay' in new_settings:
        # Only a real boolean true lets chat plans be repeated on a schedule; anything else saves as off.
        new_settings = {
            **new_settings,
            'enable_workflow_plan_replay': new_settings['enable_workflow_plan_replay'] is True,
        }
    if isinstance(new_settings, dict) and 'chat_orchestration_max_workflow_handoffs_per_day' in new_settings:
        new_settings = {
            **new_settings,
            'chat_orchestration_max_workflow_handoffs_per_day': (
                validate_chat_orchestration_max_workflow_handoffs_per_day(
                    new_settings['chat_orchestration_max_workflow_handoffs_per_day']
                )
            ),
        }
    if isinstance(new_settings, dict) and 'artifact_revision_limit' in new_settings:
        new_settings = {
            **new_settings,
            'artifact_revision_limit': validate_artifact_revision_limit(new_settings['artifact_revision_limit']),
        }
    if isinstance(new_settings, dict) and 'artifact_search_types' in new_settings:
        new_settings = {
            **new_settings,
            'artifact_search_types': validate_artifact_search_types(new_settings['artifact_search_types']),
        }
    if isinstance(new_settings, dict) and 'chat_orchestration_max_workflows_per_user' in new_settings:
        new_settings = {
            **new_settings,
            'chat_orchestration_max_workflows_per_user': validate_chat_orchestration_max_workflows_per_user(
                new_settings['chat_orchestration_max_workflows_per_user']
            ),
        }
    expected_etag = expected_etag or new_settings.get("_etag")
    updates = {
        key: copy.deepcopy(value)
        for key, value in new_settings.items()
        if key not in COSMOS_METADATA_FIELDS | {SETTINGS_REVISION_FIELD, TERMS_OF_USE_REVISION_KEY, "id"}
    }

    def apply_updates(settings_item):
        validate_content_screening_settings(new_settings, settings_item)
        if any(key == 'web_search_provider' or key.startswith('web_iq') for key in updates):
            candidate = {**settings_item, **updates}
            get_web_search_provider(candidate)
            get_web_iq_config(candidate)
            web_iq_policy(candidate)
            if not isinstance(candidate.get('web_iq_consent_accepted', False), bool):
                raise ValueError('Invalid Web IQ consent.')
            if candidate.get('enable_web_search') and candidate.get('web_search_provider') == 'web_iq':
                if str(AZURE_ENVIRONMENT).lower() not in ('public', 'azurecloud'):
                    raise ValueError('Web IQ is unavailable in this cloud.')
                if candidate.get('web_iq_consent_accepted') is not True:
                    raise ValueError('Web IQ requires separate consent.')
        existing_multi_endpoint_enabled = settings_item.get('enable_multi_model_endpoints', False)
        normalize_terms_of_use_revision(settings_item)
        settings_item.update(updates)
        normalize_terms_of_use_revision(settings_item)
        normalize_group_workflow_assignment_settings(settings_item)
        normalize_agents_page_promoted_popular_settings(settings_item)
        normalize_document_access_index_required_settings(settings_item)
        normalize_inbound_mcp_settings(settings_item)
        normalize_public_workspace_display_settings(settings_item)
        normalize_retired_orchestration_settings(settings_item)
        normalize_key_vault_reminder_settings(settings_item)
        normalize_model_endpoint_identity_header_settings(settings_item)
        settings_item['enable_multi_model_endpoints'] = coerce_multi_model_endpoint_enablement(
            existing_multi_endpoint_enabled,
            settings_item.get('enable_multi_model_endpoints', False),
        )
        settings_item['enable_tabular_processing_plugin'] = is_tabular_processing_enabled(settings_item)
        normalize_mixed_source_derived_settings(settings_item)
        return settings_item

    try:
        # Compatibility checks initialize storage clients only for settings writes.
        embedding_settings_write_guard = platform_hook('embedding_settings_write_guard')

        @contextmanager
        def guard_settings_write(current, candidate):
            with embedding_settings_write_guard(
                current,
                candidate,
                force_check=EMBEDDING_SELECTION_KEY in updates,
            ):
                if new_settings.get('enable_content_screening') is True:
                    platform_hook('initialize_screening_policy')()
                    platform_hook('validate_screening_configuration')(
                        candidate,
                        proposed_settings=True,
                        document_operation=(
                            candidate.get(
                                'enable_content_screening_workspace_uploads',
                                True,
                            ) is True
                        ),
                    )
                yield

        store = _get_app_settings_store()
        if "model_endpoints" in updates:
            previous = store.read(use_cosmos=True)
            previous_endpoints = previous.get("model_endpoints") or []
            new_endpoints = updates["model_endpoints"] or []
            with reserve_model_endpoint_ca_references(
                "settings", "app_settings", previous_endpoints, new_endpoints,
                previous.get("_etag"), settings={**previous, **updates},
            ) as fenced:
                store.write(
                    apply_updates,
                    expected_etag=expected_etag or (previous.get("_etag") if fenced else None),
                    write_guard=guard_settings_write,
                )
        else:
            store.write(
                apply_updates,
                expected_etag=expected_etag,
                write_guard=guard_settings_write,
            )
        log_event(
            "[ASC] App settings updated and published successfully.",
            level=logging.INFO
        )
        return True
    except ScreeningError as error:
        log_event(
            "[CONTENT_SCREENING] settings_validation_failed",
            extra={"code": error.code},
            level=logging.WARNING,
        )
        return False
    except AIConnectionError:
        raise
    except Exception as e:
        log_event(
            "[ASC] Unable to confirm settings save; reload and verify before retrying.",
            extra={
                "error_type": type(e).__name__
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return False



def coerce_multi_model_endpoint_enablement(existing_enabled, requested_enabled):
    """Treat multi-endpoint enablement as one-way once it has been turned on."""
    return bool(existing_enabled) or bool(requested_enabled)


# Embedding chunk budget. Chunk sizes are configured in words, characters, or structural units,
# but the embedding endpoint rejects any single input past its token context window, so configured
# units must be converted before they can act as a bound. These ratios are deliberately more
# conservative than typical English prose (~4 characters and ~0.75 tokens per word) because
# markdown tables, code fences, and long URLs tokenize far worse than prose.
EMBEDDING_CONTEXT_FALLBACK_TOKENS = 8192
EMBEDDING_CHUNK_UTILIZATION = 0.85
EMBEDDING_CHARS_PER_TOKEN = 3
EMBEDDING_TOKENS_PER_WORD = 2
# Retained for structural units (pages, slides) whose token size is unknowable before extraction.
CHUNK_SIZE_STRUCTURAL_FALLBACK_CAP = 16384


def get_chunk_size_defaults():
    """Return the baseline chunk size configuration used when overrides are disabled."""
    return {
        'txt': {'value': 400, 'unit': 'words'},
        'log': {'value': 1000, 'unit': 'words'},
        'doc': {'value': 400, 'unit': 'words'},
        'docm': {'value': 400, 'unit': 'words'},
        'docx': {'value': WORD_CHUNK_SIZE, 'unit': 'words'},
        'msg': {'value': 400, 'unit': 'words'},
        'html': {'value': 1200, 'unit': 'words'},
        'md': {'value': 1200, 'unit': 'words'},
        'xml': {'value': 4000, 'unit': 'characters'},
        'yaml': {'value': 4000, 'unit': 'characters'},
        'yml': {'value': 4000, 'unit': 'characters'},
        'json': {'value': 4000, 'unit': 'characters'},
        'csv': {'value': 800, 'unit': 'characters'},
        'excel': {'value': 800, 'unit': 'characters'},
        'transcript': {'value': 400, 'unit': 'words'},
        'pdf': {'value': 1, 'unit': 'pages'},
        'pptx': {'value': 1, 'unit': 'slides'},
        'vsdx': {'value': 1, 'unit': 'pages'}
    }


def get_embedding_context_tokens(settings=None):
    """Return the selected embedding model's context window in tokens."""
    settings = settings if settings is not None else get_settings()
    if embedding_settings_use_connections(settings):
        try:
            return resolve_embedding_profile(settings).policy["max_input_tokens"]
        except AIConnectionError as exc:
            if exc.code != "model_configuration_unavailable":
                raise
            log_event("[EMBEDDING] No active model for chunk-budget configuration", debug_only=True)
            # Keep the settings editor usable while unconfigured; inference still fails closed.
            return EMBEDDING_CONTEXT_FALLBACK_TOKENS
    try:
        embedding_model = settings.get('embedding_model', {}) if isinstance(settings, dict) else {}
        selected_models = embedding_model.get('selected') or []

        for model in selected_models:
            if not isinstance(model, dict):
                continue
            for key in ['context_window', 'contextWindow', 'maxContextTokens', 'context_length', 'contextLength', 'maxTokens']:
                value = model.get(key)
                if value is None:
                    continue
                try:
                    parsed_value = int(value)
                except Exception:
                    continue
                if parsed_value > 0:
                    return parsed_value
    except Exception as exc:
        log_event("get_embedding_context_tokens_failed", {"error": str(exc)})

    return EMBEDDING_CONTEXT_FALLBACK_TOKENS


def get_embedding_usable_tokens(settings=None):
    """Return the token budget one chunk may occupy, leaving headroom for tokenizer variance."""
    return max(1, int(get_embedding_context_tokens(settings) * EMBEDDING_CHUNK_UTILIZATION))


def get_embedding_safe_chunk_characters(settings=None):
    """Return the largest chunk length in characters expected to embed successfully."""
    settings = settings if settings is not None else get_settings()
    if embedding_settings_use_connections(settings):
        try:
            profile = resolve_embedding_profile(settings)
        except AIConnectionError as exc:
            if exc.code != "model_configuration_unavailable":
                raise
        else:
            if not profile.legacy:
                return max(1, int(get_embedding_usable_tokens(settings) / 4))
    return max(1, int(get_embedding_usable_tokens(settings) * EMBEDDING_CHARS_PER_TOKEN))


def get_embedding_safe_chunk_words(settings=None):
    """Return the largest chunk length in words expected to embed successfully."""
    settings = settings if settings is not None else get_settings()
    if embedding_settings_use_connections(settings):
        try:
            profile = resolve_embedding_profile(settings)
        except AIConnectionError as exc:
            if exc.code != "model_configuration_unavailable":
                raise
        else:
            if not profile.legacy:
                return max(1, int(get_embedding_usable_tokens(settings) / 12))
    return max(1, int(get_embedding_usable_tokens(settings) / EMBEDDING_TOKENS_PER_WORD))


def get_chunk_size_cap(settings=None, unit=None):
    """Return the maximum allowed chunk size for a unit.

    Chunk sizes are configured per file type in different units, so a single numeric cap cannot be
    correct for all of them. Word and character caps come from the embedding token budget, because
    a value above that can never embed successfully no matter what an admin saves. Structural units
    such as pages and slides have no knowable token size before extraction, so they keep the
    historical cap and are bounded at embed time instead.
    """
    try:
        settings = settings if settings is not None else get_settings()
    except Exception:
        settings = None

    normalized_unit = str(unit).strip().lower() if unit else None

    try:
        if normalized_unit == 'words':
            return get_embedding_safe_chunk_words(settings)
        if normalized_unit == 'characters':
            return get_embedding_safe_chunk_characters(settings)

        base_context = get_embedding_context_tokens(settings)
        if base_context and base_context > 0:
            return base_context * 2
    except Exception:
        pass  # Fall back to the default chunk size below.

    return CHUNK_SIZE_STRUCTURAL_FALLBACK_CAP


def get_chunk_size_caps_by_key(settings=None):
    """Return the effective cap for every configurable chunk size key, keyed by file type."""
    try:
        settings = settings if settings is not None else get_settings()
    except Exception:
        settings = None

    defaults = get_chunk_size_defaults()
    stored = settings.get('chunk_size', {}) if isinstance(settings, dict) else {}

    caps = {}
    for key, default_meta in defaults.items():
        incoming_meta = stored.get(key, {}) if isinstance(stored, dict) else {}
        unit = incoming_meta.get('unit', default_meta['unit']) if isinstance(incoming_meta, dict) else default_meta['unit']
        caps[key] = get_chunk_size_cap(settings, unit)

    return caps


def get_chunk_size_config(settings=None):
    """
    Compute the effective chunk size configuration, respecting defaults, caps, and the override toggle.
    When overrides are disabled, defaults are returned regardless of stored values.
    """
    settings = settings or get_settings()
    defaults = get_chunk_size_defaults()
    use_custom = isinstance(settings, dict) and settings.get('enable_chunk_size_override', False)
    stored = settings.get('chunk_size', {}) if isinstance(settings, dict) else {}

    normalized = {}
    for key, default_meta in defaults.items():
        incoming_meta = stored.get(key, {}) if use_custom and isinstance(stored, dict) else {}
        unit = incoming_meta.get('unit', default_meta['unit']) if isinstance(incoming_meta, dict) else default_meta['unit']
        try:
            raw_value = int(incoming_meta.get('value', default_meta['value'])) if isinstance(incoming_meta, dict) else int(default_meta['value'])
        except Exception:
            raw_value = default_meta['value']

        value = max(1, raw_value)
        value = min(value, get_chunk_size_cap(settings, unit))

        normalized[key] = {
            'value': value,
            'unit': unit
        }

    return normalized

def compare_versions(v1_str, v2_str):
    """
    Manually compares two version strings (e.g., "1.0.0", "1.1").
    Returns:
        1 if v1 > v2
       -1 if v1 < v2
        0 if v1 == v2
       None if parsing fails or formats are invalid.
    """
    if not v1_str or not v2_str:
        return None # Cannot compare empty strings

    # Basic cleanup (remove potential 'v' prefix and whitespace)
    v1_str = v1_str.strip().lstrip('vV')
    v2_str = v2_str.strip().lstrip('vV')

    try:
        # Use regex to ensure parts are only digits before converting
        if not re.match(r'^\d+(\.\d+)*$', v1_str) or not re.match(r'^\d+(\.\d+)*$', v2_str):
             raise ValueError("Invalid characters in version string")
        v1_parts = [int(part) for part in v1_str.split('.')]
        v2_parts = [int(part) for part in v2_str.split('.')]
    except ValueError:
        # Handle cases where parts are not integers or contain invalid chars
        log_event(
            "Invalid version format encountered during comparison.",
            extra={
                "version_1": v1_str,
                "version_2": v2_str
            },
            level=logging.WARNING
        )
        return None

    # Compare parts element by element
    len_v1 = len(v1_parts)
    len_v2 = len(v2_parts)
    max_len = max(len_v1, len_v2)

    for i in range(max_len):
        part1 = v1_parts[i] if i < len_v1 else 0 # Treat missing parts as 0
        part2 = v2_parts[i] if i < len_v2 else 0

        if part1 > part2:
            return 1
        if part1 < part2:
            return -1

    # If all compared parts are equal, they are the same version
    return 0

def get_application_update_status(settings, current_version):
    """Check releases on admin visits, sharing successful and failed attempts for 24 hours."""
    now = datetime.now(timezone.utc)

    def read_time(value):
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed > now:
            return None
        return parsed

    def valid_version(value):
        return isinstance(value, str) and re.fullmatch(
            r'[vV]?\d+(?:\.\d+)*', value.strip()
        ) is not None

    latest_version = settings.get('latest_version_available')
    latest_version = latest_version.strip().lstrip('vV') if valid_version(latest_version) else None
    last_success = read_time(settings.get('last_update_check_time'))
    last_attempt = read_time(settings.get('last_update_check_attempt_time'))
    error = 'Unable to check for application updates.'
    failed = settings.get('last_update_check_failed') is True
    cache_time = last_attempt if failed else last_success
    cache_valid = cache_time is not None and (now - cache_time).total_seconds() < 86400
    if not failed:
        cache_valid = cache_valid and latest_version is not None

    if not cache_valid:
        updates = {
            'last_update_check_attempt_time': now.isoformat(),
            'last_update_check_failed': True,
        }
        failed = True
        try:
            response = requests.get(
                'https://github.com/microsoft/simplechat/releases', timeout=3
            )
            if response.status_code != 200:
                raise ValueError('Unexpected release response status')
            discovered_version = extract_latest_version_from_html(response.text)
            if not valid_version(discovered_version):
                raise ValueError('No valid release version')
            latest_version = discovered_version
            last_success = now
            failed = False
            updates.update({
                'last_update_check_time': now.isoformat(),
                'latest_version_available': latest_version,
                'last_update_check_failed': False,
            })
        except (requests.RequestException, ValueError) as exc:
            log_event(
                '[APP_UPDATES] Release check failed.',
                extra={'error_type': type(exc).__name__},
                level=logging.WARNING,
            )
        updates['update_available'] = compare_versions(latest_version, current_version) == 1
        try:
            saved = update_settings(updates)
        except AIConnectionError:
            saved = False
        if not saved:
            failed = True
            error = 'Unable to cache the application update check.'
            log_event('[APP_UPDATES] Could not persist release check.', level=logging.WARNING)
        last_attempt = now

    return {
        'latest_version': latest_version,
        'update_available': compare_versions(latest_version, current_version) == 1,
        'status': ('stale' if latest_version else 'unavailable') if failed else 'checked',
        'checked_at': last_success.isoformat() if last_success else None,
        'attempted_at': last_attempt.isoformat() if last_attempt else None,
        'error': error if failed else None,
    }


def extract_latest_version_from_html(html_content):
    """
    Parses HTML content (expected from GitHub releases page) to find the latest version tag.

    Args:
        html_content (str): The HTML content as a string.

    Returns:
        str: The latest version string (e.g., "0.203.16") found, or None if no
             valid versions are found or an error occurs.
    """
    if not html_content:
        log_event(
            "Latest-version extraction skipped because HTML content is empty.",
            level=logging.WARNING
        )
        return None

    try:
        soup = BeautifulSoup(html_content, 'html.parser')
        versions_found = set() # Use a set to store unique version strings

        # Find all <a> tags which are likely candidates for version tags
        # Looking for links with '/releases/tag/v' in href seems most reliable
        links = soup.find_all('a', href=True)

        for link in links:
            href = link.get('href')
            # Check if the link points to a release tag URL
            if href and '/releases/tag/v' in href:
                try:
                    # Extract the part after '/tag/' which should be like 'vX.Y.Z'
                    tag_part = href.split('/tag/')[-1]
                    # Ensure it starts with 'v' and has content after 'v'
                    if tag_part.startswith('v') and len(tag_part) > 1:
                        version_str = tag_part[1:] # Remove the leading 'v'
                        # Validate the format (digits and dots only) using regex
                        if re.match(r'^\d+(\.\d+)*$', version_str):
                            versions_found.add(version_str)

                except (IndexError, ValueError):
                    # Ignore links where splitting or processing fails
                    continue # Skip to the next link

        if not versions_found:
            log_event(
                "No valid release version tags found in HTML content.",
                level=logging.WARNING
            )
            return None

        # Now compare the found versions to find the latest
        latest_version = None
        for current_version in versions_found:
            if latest_version is None:
                latest_version = current_version
            else:
                comparison_result = compare_versions(current_version, latest_version)

                if comparison_result == 1: # current_version > latest_version
                    latest_version = current_version
                elif comparison_result is None:
                     # Log if comparison fails, but continue trying others
                     log_event(
                         "Could not compare release version values while scanning HTML.",
                         extra={
                             "current_version": current_version,
                             "latest_version": latest_version
                         },
                         level=logging.WARNING
                     )

        log_event(
            "Latest release version identified from HTML.",
            extra={
                "latest_version": latest_version
            },
            level=logging.INFO
        )
        return latest_version

    except Exception as e:
        log_event(
            "Error parsing HTML while identifying latest release version.",
            extra={
                "error": str(e)
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return None
    
def deep_merge_dicts(default_dict, existing_dict):
    """
    Recursively merge keys from default_dict into existing_dict in place.
    This function DOES NOT return a merged dictionary. Instead, it mutates
    existing_dict directly, adding any keys that are missing (and, for nested
    dict values, recursing to merge their contents as well). Non-dict values
    in existing_dict are left as-is and are not overwritten.

    Args:
        default_dict (dict): Source of default values.
        existing_dict (dict): Target dictionary that will be updated in place.
        
    Returns:
        bool: True if existing_dict was modified at any depth, otherwise False.
    """
    changed = False
    for k, default_val in default_dict.items():
        if k not in existing_dict:
            existing_dict[k] = default_val
            changed = True
        else:
            existing_val = existing_dict[k]
            if isinstance(default_val, dict) and isinstance(existing_val, dict):
                if deep_merge_dicts(default_val, existing_val):
                    changed = True
            # For lists or other types, we skip overwriting.
    return changed

def apply_custom_endpoint_setting_migration(settings_item):
    if not isinstance(settings_item, dict):
        return False

    updated = False
    if "allow_user_custom_endpoints" not in settings_item:
        settings_item["allow_user_custom_endpoints"] = settings_item.get("allow_user_custom_agent_endpoints", False)
        updated = True
    if "allow_group_custom_endpoints" not in settings_item:
        settings_item["allow_group_custom_endpoints"] = settings_item.get("allow_group_custom_agent_endpoints", False)
        updated = True

    if settings_item.get("allow_user_custom_agent_endpoints") != settings_item.get("allow_user_custom_endpoints"):
        settings_item["allow_user_custom_agent_endpoints"] = settings_item.get("allow_user_custom_endpoints", False)
        updated = True
    if settings_item.get("allow_group_custom_agent_endpoints") != settings_item.get("allow_group_custom_endpoints"):
        settings_item["allow_group_custom_agent_endpoints"] = settings_item.get("allow_group_custom_endpoints", False)
        updated = True

    return updated


def normalize_model_endpoint_management_cloud(value):
    """Return the canonical management cloud value for model endpoint auth."""
    normalized_value = str(value or "").strip().lower()
    if normalized_value in {"government", "usgovernment", "usgov", "gov", "gcc"}:
        return "government"
    if normalized_value == "custom":
        return "custom"
    return "public"


def get_model_endpoint_management_cloud_for_environment(environment=None):
    """Resolve the app environment into the model endpoint management cloud."""
    environment_value = AZURE_ENVIRONMENT if environment is None else environment
    return normalize_model_endpoint_management_cloud(environment_value)


def is_model_endpoint_management_cloud_user_editable(endpoint_provider, endpoint_auth_type):
    """Return True when the UI intentionally lets users choose endpoint cloud."""
    provider = str(endpoint_provider or "").strip().lower()
    auth_type = str(endpoint_auth_type or "").strip().lower()
    return provider in {"aifoundry", "new_foundry"} and auth_type == "service_principal"


def get_model_endpoint_default_custom_authority():
    """Return the app-level authority used when model endpoints inherit custom cloud."""
    if get_model_endpoint_management_cloud_for_environment() != "custom":
        return ""
    return str(authority or "").strip()


def get_model_endpoint_default_foundry_scope():
    """Return the app-level Foundry token scope for endpoint auth defaults."""
    management_cloud = get_model_endpoint_management_cloud_for_environment()
    if management_cloud == "government":
        return "https://ai.azure.us/.default"
    if management_cloud == "custom":
        return str(cognitive_services_scope or "").strip()
    return "https://ai.azure.com/.default"


def resolve_model_endpoint_foundry_scope(auth_settings, endpoint=None):
    """Resolve the Foundry token scope for a saved model endpoint auth payload."""
    auth_settings = auth_settings or {}
    custom_scope = str(auth_settings.get("foundry_scope") or "").strip()
    if custom_scope:
        return custom_scope

    if endpoint_uses_mai_chat_completions(endpoint):
        hostname = (urlparse(str(endpoint or "")).hostname or "").lower()
        if hostname.endswith(".services.ai.azure.com"):
            return "https://cognitiveservices.azure.com/.default"

    management_cloud = normalize_model_endpoint_management_cloud(auth_settings.get("management_cloud"))
    if management_cloud == "government":
        return "https://ai.azure.us/.default"
    if management_cloud == "custom":
        default_scope = get_model_endpoint_default_foundry_scope()
        if default_scope:
            return default_scope
        raise ValueError("Foundry scope is required for custom cloud model endpoint authentication.")

    endpoint_value = str(endpoint or "").lower()
    if "azure.us" in endpoint_value:
        return "https://ai.azure.us/.default"
    if "azure.cn" in endpoint_value:
        return "https://ai.azure.cn/.default"
    if "azure.de" in endpoint_value:
        return "https://ai.azure.de/.default"

    return "https://ai.azure.com/.default"


def normalize_model_endpoint_auth_for_environment(endpoint_copy):
    """Normalize endpoint auth cloud fields that are owned by app environment."""
    if not isinstance(endpoint_copy, dict):
        return False
    if str(endpoint_copy.get("provider") or "").strip().lower() == "custom":
        return False

    changed = False
    auth = endpoint_copy.get("auth")
    if not isinstance(auth, dict):
        auth = {}
        endpoint_copy["auth"] = auth
        changed = True

    provider = str(endpoint_copy.get("provider") or "").strip().lower()
    auth_type = str(auth.get("type") or "").strip().lower()
    if provider == MODEL_ENDPOINT_PROVIDER_CUSTOM:
        if auth.get("type") != "api_key":
            auth["type"] = "api_key"
            changed = True
        for field_name in (
            "management_cloud",
            "custom_authority",
            "foundry_scope",
            "tenant_id",
            "client_id",
            "client_secret",
            "managed_identity_client_id",
        ):
            if field_name in auth:
                auth.pop(field_name, None)
                changed = True
        return changed

    current_cloud = normalize_model_endpoint_management_cloud(auth.get("management_cloud"))
    default_cloud = get_model_endpoint_management_cloud_for_environment()
    cloud_user_editable = is_model_endpoint_management_cloud_user_editable(provider, auth_type)

    if not cloud_user_editable or not auth.get("management_cloud"):
        if auth.get("management_cloud") != default_cloud:
            auth["management_cloud"] = default_cloud
            changed = True
        current_cloud = default_cloud
    elif auth.get("management_cloud") != current_cloud:
        auth["management_cloud"] = current_cloud
        changed = True

    if current_cloud == "custom" and not cloud_user_editable:
        custom_authority = get_model_endpoint_default_custom_authority()
        if custom_authority and auth.get("custom_authority") != custom_authority:
            auth["custom_authority"] = custom_authority
            changed = True

        if provider in {"aifoundry", "new_foundry", "anthropic", "claude"}:
            foundry_scope = get_model_endpoint_default_foundry_scope()
            if foundry_scope and auth.get("foundry_scope") != foundry_scope:
                auth["foundry_scope"] = foundry_scope
                changed = True

    return changed


MODEL_RESPONSE_LENGTH_FIELDS = (
    "responseLength",
    "response_length",
    "maxTokens",
    "max_tokens",
    "maxCompletionTokens",
    "max_completion_tokens",
)


def normalize_model_response_length(value):
    """Return a positive integer response length, or None when unset/invalid."""
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None

    value_text = str(value).strip()
    if not value_text or not value_text.isdigit():
        return None

    response_length = int(value_text)
    return response_length if response_length > 0 else None


def normalize_model_response_length_from_model(model):
    """Resolve the canonical response length from a model endpoint row."""
    if not isinstance(model, dict):
        return None

    for field_name in MODEL_RESPONSE_LENGTH_FIELDS:
        if field_name in model:
            return normalize_model_response_length(model.get(field_name))
    return None


def normalize_model_endpoints(endpoints):
    """Normalize endpoint records without conflating capacity and response length."""
    if not isinstance(endpoints, list):
        return [], False

    normalized = []
    changed = False

    for endpoint in endpoints:
        if not isinstance(endpoint, dict):
            continue
        endpoint_copy = json.loads(json.dumps(endpoint))
        explicit_routing = routing_schema_version(endpoint_copy) == 2
        endpoint_copy.pop("has_api_key", None)
        endpoint_copy.pop("has_client_secret", None)
        endpoint_copy.pop("has_bearer_token", None)
        for field_name, value in normalize_model_budget_overrides(endpoint_copy).items():
            if endpoint_copy[field_name] != value:
                endpoint_copy[field_name] = value
                changed = True
        connection = endpoint_copy.get("connection") or {}
        if not isinstance(connection, dict):
            raise AIConnectionError("Connection configuration must be an object.")
        normalized_connection = (
            connection
            if explicit_routing
            else normalize_model_inference_connection(connection)
        )
        if normalized_connection != connection:
            changed = True
        connection = normalized_connection
        endpoint_copy["connection"] = connection
        provider = str(endpoint_copy.get("provider") or "aoai").strip().lower()
        if endpoint_copy.get("provider") != provider:
            endpoint_copy["provider"] = provider
            changed = True
        get_custom_endpoint_profile(endpoint_copy)
        if provider == MODEL_ENDPOINT_PROVIDER_CUSTOM and not explicit_routing:
            api_type = normalize_model_endpoint_api_type(
                provider,
                endpoint_copy.get("api_type"),
            )
            if endpoint_copy.get("api_type") != api_type:
                endpoint_copy["api_type"] = api_type
                changed = True
            connection = json.loads(json.dumps(connection))
            url_mode = normalize_custom_endpoint_url_mode(connection.get("url_mode"))
            if connection.get("url_mode") != url_mode:
                connection["url_mode"] = url_mode
                changed = True
            if api_type == MODEL_ENDPOINT_API_TYPE_AZURE_OPENAI:
                if "anthropic_version" in connection:
                    connection.pop("anthropic_version", None)
                    changed = True
            elif api_type == MODEL_ENDPOINT_API_TYPE_ANTHROPIC:
                anthropic_version = str(
                    connection.get("anthropic_version")
                    or DEFAULT_ANTHROPIC_VERSION
                ).strip()
                if connection.get("anthropic_version") != anthropic_version:
                    connection["anthropic_version"] = anthropic_version
                    changed = True
                for field_name in ("api_version", "openai_api_version"):
                    if field_name in connection:
                        connection.pop(field_name, None)
                        changed = True
            elif get_model_endpoint_provider(api_type) is not None:
                for field_name in (
                    "api_version",
                    "openai_api_version",
                    "anthropic_version",
                ):
                    if field_name in connection:
                        connection.pop(field_name, None)
                        changed = True
            endpoint_copy["connection"] = connection
            auth = endpoint_copy.get("auth") or {}
            if not isinstance(auth, dict):
                raise AIConnectionError("Authentication configuration must be an object.")
            auth_type = normalize_custom_endpoint_auth_type(auth.get("type"))
            if auth.get("type") != auth_type:
                auth["type"] = auth_type
                changed = True
            endpoint_copy["auth"] = auth
        operation_settings = connection.get("operation_settings")
        if operation_settings is not None:
            if not isinstance(operation_settings, dict):
                raise AIConnectionError("Connection operation settings must be an object.")
            for capability, profile in operation_settings.items():
                if capability not in CAPABILITY_DEFINITIONS or not isinstance(profile, dict):
                    raise AIConnectionError("Connection operation settings must describe an implemented capability.")
                if capability == "embeddings":
                    operation_settings[capability] = normalize_embedding_operation(profile)
                    continue
                allowed_routes = CAPABILITY_DEFINITIONS[capability].api_routes
                if profile.get("api") and allowed_routes and profile["api"] not in allowed_routes:
                    raise AIConnectionError("The connection operation API is not supported.")
                if "is_apim" in profile and not isinstance(profile["is_apim"], bool):
                    raise AIConnectionError("The gateway setting must be true or false.")
                for field in ("api_version", "image_deployment"):
                    if field in profile and not isinstance(profile[field], str):
                        raise AIConnectionError(f"The operation {field} must be text.")
                if profile.get("auth_header") not in (None, "", "api-key", "Ocp-Apim-Subscription-Key"):
                    raise AIConnectionError("The gateway authentication header is not supported.")
        identity_header = normalize_model_endpoint_identity_header_override(endpoint_copy.get("identity_header"))
        if endpoint_copy.get("identity_header") != identity_header:
            endpoint_copy["identity_header"] = identity_header
            changed = True

        if not endpoint_copy.get("id"):
            fallback_id = endpoint_copy.get("name") or connection.get("endpoint")
            if fallback_id:
                endpoint_copy["id"] = fallback_id
                changed = True

        if endpoint_copy.get("enabled") is None:
            endpoint_copy["enabled"] = True
            changed = True

        if normalize_model_endpoint_auth_for_environment(endpoint_copy):
            changed = True
        if endpoint_copy.get("provider") == "openai_compatible":
            auth = endpoint_copy.get("auth") or {}
            if auth.get("type") != "api_key":
                raise AIConnectionError("OpenAI-compatible custom connections require API key authentication.")

        models = endpoint_copy.get("models") or []
        normalized_models = []
        custom_api_type = "" if explicit_routing else get_model_endpoint_api_type(endpoint_copy)
        for model in models:
            if not isinstance(model, dict):
                continue
            model_copy = normalize_model_persona(
                normalize_model_capability_fields(json.loads(json.dumps(model)))
            )
            if "embedding_operation" in model_copy:
                model_copy["embedding_operation"] = normalize_model_embedding_operation(model_copy["embedding_operation"])
            # Effective profile metadata is resolved from current settings, never accepted
            # as a caller-supplied assertion or saved back as a deployment override.
            model_copy.pop("_catalog_profile", None)
            model_copy.pop("_catalog_effective_revision", None)
            model_copy.pop("capability_status", None)
            profile_id = model_copy.get("catalogProfileId")
            if profile_id is not None and (
                not isinstance(profile_id, str) or len(profile_id) > 160
                or (profile_id and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]*", profile_id))
            ):
                raise ModelTokenBudgetError("invalid_model_profile", "Choose a valid catalog profile.")
            if model_copy != model:
                changed = True
            for field_name, value in normalize_model_budget_overrides(model_copy).items():
                if model_copy[field_name] != value:
                    model_copy[field_name] = value
                    changed = True
            if provider == MODEL_ENDPOINT_PROVIDER_CUSTOM and custom_api_type:
                if custom_api_type == MODEL_ENDPOINT_API_TYPE_AZURE_OPENAI:
                    deployment_name = str(
                        model_copy.get("deploymentName")
                        or model_copy.get("deployment")
                        or ""
                    ).strip()
                    if deployment_name and model_copy.get("deploymentName") != deployment_name:
                        model_copy["deploymentName"] = deployment_name
                        changed = True
                    for field_name in ("deployment", "modelName", "name"):
                        if field_name in model_copy:
                            model_copy.pop(field_name, None)
                            changed = True
                else:
                    model_name = str(
                        model_copy.get("modelName")
                        or model_copy.get("name")
                        or ""
                    ).strip()
                    if model_name and model_copy.get("modelName") != model_name:
                        model_copy["modelName"] = model_name
                        changed = True
                    for field_name in ("deploymentName", "deployment", "name"):
                        if field_name in model_copy:
                            model_copy.pop(field_name, None)
                            changed = True
            if not model_copy.get("id"):
                model_id = (
                    model_copy.get("deploymentName")
                    or model_copy.get("deployment")
                    or model_copy.get("modelName")
                    or model_copy.get("name")
                )
                if model_id:
                    model_copy["id"] = model_id
                    changed = True
            if model_copy.get("enabled") is None:
                model_copy["enabled"] = True
                changed = True
            response_length = normalize_model_response_length_from_model(model_copy)
            for response_length_field in MODEL_RESPONSE_LENGTH_FIELDS:
                if response_length_field != "responseLength" and response_length_field in model_copy:
                    model_copy.pop(response_length_field, None)
                    changed = True
            if response_length is None:
                if "responseLength" in model_copy:
                    model_copy.pop("responseLength", None)
                    changed = True
            elif model_copy.get("responseLength") != response_length:
                model_copy["responseLength"] = response_length
                changed = True
            try:
                normalized_icon = normalize_icon_payload(model_copy.get("icon"), field_name="model.icon")
            except ValueError:
                normalized_icon = {}
                if model_copy.get("icon"):
                    changed = True
            if model_copy.get("icon") != normalized_icon:
                model_copy["icon"] = normalized_icon
                changed = True
            normalized_models.append(model_copy)

        endpoint_copy["models"] = normalized_models
        if explicit_routing:
            endpoint_copy = normalize_model_endpoint_routing(endpoint_copy)
        normalized.append(endpoint_copy)

    validate_model_persona_collection_size(normalized)
    return normalized, changed or normalized != endpoints


def is_frontend_visible_model_endpoint_provider(provider):
    """Return whether the provider should be exposed in user-facing endpoint UIs."""
    normalized_provider = (provider or "aoai").lower()
    return normalized_provider in {
        "aoai",
        "aifoundry",
        "new_foundry",
        "openai_compatible",
        MODEL_ENDPOINT_PROVIDER_CUSTOM,
        # Azure Speech connections hold speech-only models (MAI voices and MAI-Transcribe).
        "azure_speech",
    }


def merge_model_endpoint_auth(existing_auth, incoming_auth):
    """Merge endpoint auth settings while preserving stored secrets when inputs are blank."""
    if not isinstance(existing_auth, dict):
        existing_auth = {}
    if not isinstance(incoming_auth, dict):
        incoming_auth = {}

    merged = dict(existing_auth)
    for key, value in incoming_auth.items():
        if key in ("api_key", "client_secret", "bearer_token") and (
            value in (None, "") or is_admin_settings_redacted_secret(value)
            or (value == "Stored_In_KeyVault" and existing_auth.get(key))
        ):
            continue
        if key in ("api_key_header", "api_key_prefix", "scope") and value is not None:
            merged[key] = value
            continue
        if value in (None, ""):
            continue
        merged[key] = value
    return merged


def merge_model_endpoint_payload(existing_endpoint, incoming_endpoint):
    """Merge an incoming endpoint payload with an existing saved endpoint."""
    if not isinstance(existing_endpoint, dict):
        return incoming_endpoint if isinstance(incoming_endpoint, dict) else {}
    if not isinstance(incoming_endpoint, dict):
        return dict(existing_endpoint)

    if routing_schema_version(existing_endpoint) == 2 and (
        "routing_schema_version" in incoming_endpoint
        and routing_schema_version(incoming_endpoint) != 2
    ):
        raise ValueError("Explicit model routing cannot be downgraded by an editor save.")

    merged = dict(existing_endpoint)
    for key, value in incoming_endpoint.items():
        if key == "models" and isinstance(value, list):
            existing_models = existing_endpoint.get("models") if isinstance(existing_endpoint.get("models"), list) else []
            existing_by_id = {
                str(model.get("id")): model
                for model in existing_models
                if isinstance(model, dict) and model.get("id") not in (None, "")
            }
            merged_models = []
            for model in value:
                if not isinstance(model, dict):
                    continue
                merged_model = dict(model)
                existing_model = existing_by_id.get(str(model.get("id") or ""))
                if existing_model:
                    for persona_field in (
                        MODEL_PERSONA_ENABLED_FIELD,
                        MODEL_PERSONA_MARKDOWN_FIELD,
                        MODEL_PERSONA_TEXT_VISIBLE_FIELD,
                    ):
                        if persona_field not in model and persona_field in existing_model:
                            merged_model[persona_field] = existing_model[persona_field]
                merged_models.append(merged_model)
            merged[key] = merged_models
            continue
        if key == "auth":
            merged["auth"] = merge_model_endpoint_auth(existing_endpoint.get("auth"), value)
            continue
        if value in (None, ""):
            continue
        merged[key] = value
    if "profile" in incoming_endpoint:
        merged["profile"] = incoming_endpoint["profile"] or ""
    merge_profile_credential_approval(existing_endpoint, incoming_endpoint, merged)
    # Null capacity/identity overrides deliberately restore inheritance, unlike
    # blank authentication fields which must retain their stored secrets.
    merged.update(normalize_model_budget_overrides(incoming_endpoint))
    if routing_schema_version(merged) == 2:
        normalize_model_endpoint_routing(merged)
    return merged


def merge_model_endpoints_with_existing(incoming_endpoints, existing_endpoints):
    """Merge endpoint lists by endpoint ID so edits preserve stored auth values."""
    if not isinstance(incoming_endpoints, list):
        return []

    existing_by_id = {}
    if isinstance(existing_endpoints, list):
        existing_by_id = {
            endpoint.get("id"): endpoint
            for endpoint in existing_endpoints
            if isinstance(endpoint, dict) and endpoint.get("id")
        }

    merged = []
    incoming_endpoint_ids = set()
    for endpoint in incoming_endpoints:
        if not isinstance(endpoint, dict):
            continue
        endpoint_id = endpoint.get("id")
        if endpoint_id:
            incoming_endpoint_ids.add(endpoint_id)
        existing_endpoint = existing_by_id.get(endpoint_id)
        merged.append(merge_model_endpoint_payload(existing_endpoint or {}, endpoint))

    if isinstance(existing_endpoints, list):
        for endpoint in existing_endpoints:
            if not isinstance(endpoint, dict):
                continue
            endpoint_id = endpoint.get("id")
            if endpoint_id in incoming_endpoint_ids:
                continue
            if is_frontend_visible_model_endpoint_provider(endpoint.get("provider")):
                continue
            merged.append(json.loads(json.dumps(endpoint)))

    return merged


def sanitize_model_endpoints_for_frontend(
    endpoints,
    *,
    include_connection_details=True,
    include_hidden_persona_text=False,
    catalog_settings=None,
):
    """Keep editable model metadata while stripping stored auth credentials."""
    from functions_model_catalog import ModelCatalogError, apply_model_profile, get_effective_model_profiles

    normalized, _ = normalize_model_endpoints(endpoints)
    if not isinstance(normalized, list):
        return []

    # Resolve tenant profiles only for linked deployments; unlinked callers keep
    # the existing settings-independent projection.
    if catalog_settings is None and any(
        model.get("catalogProfileId") for endpoint in normalized
        for model in endpoint.get("models", []) if isinstance(model, dict)
    ):
        catalog_settings = get_settings()
    profiles = get_effective_model_profiles(catalog_settings) if catalog_settings is not None else None
    sanitized = []
    for endpoint in normalized:
        if not isinstance(endpoint, dict):
            continue
        if not is_frontend_visible_model_endpoint_provider(endpoint.get("provider")):
            continue
        endpoint_copy = json.loads(json.dumps(endpoint))
        auth = endpoint_copy.get("auth") or {}
        has_api_key = bool(auth.get("api_key"))
        has_client_secret = bool(auth.get("client_secret"))
        has_bearer_token = bool(auth.get("bearer_token"))
        for secret_field in ("api_key", "client_secret", "bearer_token", "access_token", "refresh_token"):
            auth.pop(secret_field, None)
        if endpoint_copy.get("provider") == MODEL_ENDPOINT_PROVIDER_CUSTOM:
            public_auth_fields = {
                "type", "client_id", "token_url", "scope", "api_key_header", "api_key_prefix",
            }
            auth = {key: value for key, value in auth.items() if key in public_auth_fields}
        endpoint_copy["auth"] = auth
        endpoint_copy["has_api_key"] = has_api_key
        endpoint_copy["has_client_secret"] = has_client_secret
        endpoint_copy["has_bearer_token"] = has_bearer_token
        for model in endpoint_copy.get("models") or []:
            if isinstance(model, dict):
                persona_enabled = model.get(MODEL_PERSONA_ENABLED_FIELD) is True
                persona_visible = model.get(MODEL_PERSONA_TEXT_VISIBLE_FIELD, True) is True
                if not include_hidden_persona_text and (
                    not persona_enabled or not persona_visible
                ):
                    model.pop(MODEL_PERSONA_MARKDOWN_FIELD, None)
                effective_model = model
                if profiles is not None:
                    try:
                        effective_model = apply_model_profile(model, endpoint, catalog_settings, profiles)
                    except ModelCatalogError as exc:
                        log_event("[MODELS] Linked catalog profile is unavailable.", level=logging.WARNING,
                                  extra={"error_code": exc.code})
                model["capability_status"] = describe_model_capabilities(
                    effective_model, endpoint_copy.get("provider"), endpoint=endpoint,
                )
                if not include_connection_details:
                    model.pop("embedding_operation", None)
        if not include_connection_details:
            for field in ("auth", "connection", "management", "identity_header"):
                endpoint_copy.pop(field, None)
        sanitized.append(endpoint_copy)

    return sanitized

def _model_endpoint_routing_fingerprint(endpoint):
    return hashlib.sha256(json.dumps(endpoint, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def plan_model_endpoint_routing_migration(endpoint, *, excluded_consumers_present=None):
    """Plan only; candidates/backups contain secrets and must remain server-side.

An authorized owner must audit excluded consumers and securely export the backup
before any separate persistence operation. No settings are written by this API.
"""
    if not isinstance(endpoint, dict):
        raise ValueError("Invalid endpoint configuration.")
    original = copy.deepcopy(endpoint)
    result = {"can_migrate": False, "issues": [], "endpoint": None, "backup": None}
    if excluded_consumers_present is not False:
        result["issues"].append("Excluded consumer references require review; retain legacy routing.")
        return result
    try:
        candidate = copy.deepcopy(endpoint)
        if routing_schema_version(candidate) == 1:
            if candidate.get("provider") != "custom":
                raise ValueError("Non-Custom migration requires owner review of the existing wire contract.")
            api_type = get_model_endpoint_api_type(candidate)
            descriptor = get_model_endpoint_provider(api_type)
            if descriptor is None or descriptor.routing_schema_version > 1:
                raise ValueError("Legacy API type requires review.")
            connection = candidate.get("connection") or {}
            raw_endpoint = connection.get("endpoint") or ""
            if not isinstance(raw_endpoint, str) or any(character.isspace() or ord(character) < 32 for character in raw_endpoint) or "?" in raw_endpoint or "#" in raw_endpoint:
                raise ValueError("Legacy URL components require owner review; retain legacy routing.")
            parsed = urlsplit(raw_endpoint)
            path = parsed.path.rstrip("/")
            allowed_paths = {
                "openai": {"", "/v1", "/openai/v1"},
                "azure_openai": {""},
                "anthropic": {"", "/v1", "/v1/messages"},
                "gemini": {"/v1beta/openai"},
            }
            if path not in allowed_paths.get(api_type, set()):
                raise ValueError("Existing gateway or operation path requires owner review; retain legacy routing.")
            mode = str(connection.get("url_mode") or "auto").strip().lower()
            if mode not in ("auto", "exact"):
                raise ValueError("Legacy URL handling requires owner review.")
            if api_type == "azure_openai" and mode == "exact":
                raise ValueError("Legacy deployment Exact behavior requires owner review.")
            if api_type == "anthropic":
                path = "/v1"
                mode = "exact"
                connection["endpoint"] = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
            candidate["routing_schema_version"] = 2
            for model in candidate.get("models") or []:
                if not isinstance(model, dict) or not model.get("id") or not candidate.get("id"):
                    raise ValueError("Stable endpoint and model IDs are required before migration.")
                if any(field in model for field in ("api_type", "url_mode", "api_path")):
                    raise ValueError("Pre-existing model routing fields require owner review.")
                field = "modelName" if descriptor.uses_model_name else "deploymentName"
                alias = "name" if descriptor.uses_model_name else "deployment"
                model[field] = model.get(field) or model.get(alias) or ""
                model.update({"api_type": api_type, "url_mode": mode, "api_path": ""})
                if descriptor.version_field:
                    legacy_version = (
                        connection.get(descriptor.version_field)
                        or (connection.get("openai_api_version") if api_type == "azure_openai" else None)
                        or descriptor.default_version
                    )
                    if model.get(descriptor.version_field) not in (None, "", legacy_version):
                        raise ValueError("Conflicting model version metadata requires owner review; retain legacy routing.")
                    model[descriptor.version_field] = legacy_version
        normalized, _ = normalize_model_endpoints([candidate])
        candidate = normalized[0]
    except ValueError as exc:
        result["issues"].append(str(exc))
        return result
    result.update({
        "can_migrate": True,
        "endpoint": candidate,
        "backup": {"format_version": 1, "endpoint": original, "migrated_fingerprint": _model_endpoint_routing_fingerprint(candidate)},
    })
    return result


def restore_model_endpoint_routing_backup(current_endpoint, backup):
    """Return the original record only if the migrated record has not changed."""
    if not isinstance(backup, dict) or backup.get("format_version") != 1:
        raise ValueError("Invalid model endpoint routing backup.")
    original = backup.get("endpoint")
    if not isinstance(original, dict) or original.get("id") != current_endpoint.get("id"):
        raise ValueError("Routing backup does not match the selected endpoint.")
    if backup.get("migrated_fingerprint") != _model_endpoint_routing_fingerprint(current_endpoint):
        raise ValueError("Endpoint changed after migration; review before restoring.")
    return copy.deepcopy(original)


EMPTY_DEFAULT_MODEL_SELECTION = {"endpoint_id": "", "model_id": "", "provider": ""}


def normalize_default_model_selection(selection):
    """Return a default model selection dict with the three expected string fields."""
    source = selection if isinstance(selection, dict) else {}
    return {
        "endpoint_id": str(source.get("endpoint_id") or "").strip(),
        "model_id": str(source.get("model_id") or "").strip(),
        "provider": str(source.get("provider") or "").strip().lower(),
    }


def resolve_model_selection(selection, endpoints, multi_endpoint_enabled=True, label="Default model"):
    """Return a stored model selection that still points at an enabled model.

    A stored selection is a loose reference -- an endpoint id plus a model id -- so it
    outlives the thing it names. Deleting an endpoint, disabling one, or turning off a
    single model all leave a selection that resolves to nothing.

    What that costs depends on the selection. A dangling default model makes chat fall
    back to a different model with no indication that it had; a dangling metadata
    extraction model makes document ingestion raise instead, and the caller logs the
    failure rather than surfacing it. Neither is acceptable, so both are re-resolved
    whenever the endpoint list is written.

    Returns ``(selection, reason)``. ``reason`` is ``None`` when the selection survived,
    otherwise a short explanation of why it was cleared, which callers with somewhere to
    put it surface to the administrator.
    """
    normalized = normalize_default_model_selection(selection)

    if not multi_endpoint_enabled:
        # A stored selection would silently come back into force if multi-endpoint mode
        # were re-enabled later, naming an endpoint nobody has looked at since.
        return dict(EMPTY_DEFAULT_MODEL_SELECTION), None

    if not normalized["endpoint_id"] or not normalized["model_id"]:
        return dict(EMPTY_DEFAULT_MODEL_SELECTION), None

    endpoint_list = endpoints if isinstance(endpoints, list) else []
    endpoint_cfg = next(
        (
            endpoint
            for endpoint in endpoint_list
            if isinstance(endpoint, dict) and endpoint.get("id") == normalized["endpoint_id"]
        ),
        None,
    )
    if not endpoint_cfg or not endpoint_cfg.get("enabled", True):
        return (
            dict(EMPTY_DEFAULT_MODEL_SELECTION),
            f"{label} endpoint is not available. Please select a valid endpoint.",
        )

    models = endpoint_cfg.get("models", []) or []
    model_cfg = next(
        (
            model
            for model in models
            if isinstance(model, dict) and model.get("id") == normalized["model_id"]
        ),
        None,
    )
    if not model_cfg or not model_cfg.get("enabled", True):
        return (
            dict(EMPTY_DEFAULT_MODEL_SELECTION),
            f"{label} is not available. Please select a valid model.",
        )

    if not supports_model_capability(model_cfg, "chat", endpoint_cfg.get("provider")):
        return (
            dict(EMPTY_DEFAULT_MODEL_SELECTION),
            f"{label} does not support chat. Please select a compatible model.",
        )

    endpoint_provider = str(endpoint_cfg.get("provider") or "").strip().lower()
    if endpoint_provider:
        normalized["provider"] = endpoint_provider
    return normalized, None


def resolve_default_model_selection(selection, endpoints, multi_endpoint_enabled=True):
    """Re-resolve the chat default model. See ``resolve_model_selection``."""
    return resolve_model_selection(
        selection, endpoints, multi_endpoint_enabled, label="Default model"
    )


def resolve_metadata_extraction_model_selection(selection, endpoints, multi_endpoint_enabled=True):
    """Re-resolve the metadata extraction model. See ``resolve_model_selection``."""
    return resolve_model_selection(
        selection, endpoints, multi_endpoint_enabled, label="Metadata extraction model"
    )


def resolve_vision_model_selection(selection, endpoints, multi_endpoint_enabled=True):
    """Re-resolve the multi-modal vision model. See ``resolve_model_selection``."""
    return resolve_model_selection(
        selection, endpoints, multi_endpoint_enabled, label="Vision model"
    )


def build_migrated_model_endpoints_from_legacy(settings):
    """Seed a connection list from the classic single-endpoint chat configuration.

    Turning connections on is one-way: ``coerce_multi_model_endpoint_enablement`` keeps the
    flag true once set. A deployment that had a working classic endpoint and then enabled
    connections without carrying it over would be left with an empty model catalog and no
    way back, so the existing configuration is migrated into the first connection.

    Returns ``[]`` when there is nothing to migrate, which is the case for a deployment
    that never configured the classic endpoint.
    """
    source = settings if isinstance(settings, dict) else {}
    gpt_model = source.get("gpt_model") or {}
    selected_models = gpt_model.get("selected") or [] if isinstance(gpt_model, dict) else []

    migrated_models = []
    for model in selected_models:
        if not isinstance(model, dict):
            continue
        deployment_name = model.get("deploymentName") or model.get("deployment") or ""
        if not deployment_name:
            continue
        migrated_models.append({
            "id": str(uuid.uuid4()),
            "deploymentName": deployment_name,
            "modelName": model.get("modelName") or model.get("name") or "",
            "displayName": deployment_name,
            "description": "",
            "enabled": True,
        })

    if not migrated_models:
        return []

    legacy_auth_type = source.get("azure_openai_gpt_authentication_type", "key")
    migrated_auth_type = "api_key" if legacy_auth_type == "key" else legacy_auth_type

    return [{
        "id": str(uuid.uuid4()),
        "name": "Migrated Azure OpenAI Endpoint",
        "provider": "aoai",
        "enabled": True,
        "auth": {
            "type": migrated_auth_type,
            "managed_identity_type": "system_assigned",
            "managed_identity_client_id": "",
            "tenant_id": "",
            "client_id": "",
            "client_secret": "",
            "api_key": source.get("azure_openai_gpt_key", ""),
        },
        "connection": {
            "endpoint": source.get("azure_openai_gpt_endpoint", ""),
            "api_version": source.get("azure_openai_gpt_api_version", ""),
        },
        "management": {
            "subscription_id": source.get("azure_openai_gpt_subscription_id", ""),
            "resource_group": source.get("azure_openai_gpt_resource_group", ""),
            "location": "",
        },
        "models": migrated_models,
    }]


def get_user_settings(user_id, allow_cross_user=False):
    """Fetches the user settings document from Cosmos DB, ensuring email and display_name are present if possible."""
    actor_user_id = _authorize_user_settings_access(user_id, "read", allow_cross_user=allow_cross_user)
    should_sync_session_profile = _should_sync_session_profile(
        user_id,
        actor_user_id,
        allow_cross_user=allow_cross_user,
    )

    cached_doc = _get_request_cached_user_settings(user_id)
    if cached_doc is not None:
        return cached_doc

    try:
        doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
        updated = False

        # Ensure the settings key exists for consistency downstream
        if 'settings' not in doc or not isinstance(doc.get('settings'), dict):
            previous_type = type(doc.get('settings')).__name__ if 'settings' in doc else 'missing'
            doc['settings'] = {}
            updated = True
            log_event("[USER_SETTINGS] Malformed settings repaired", {
                "user_id": user_id,
                "previous_type": previous_type,
            })

        if 'personal_model_endpoints' not in doc['settings']:
            doc['settings']['personal_model_endpoints'] = []
        if 'showTutorialButtons' not in doc['settings']:
            doc['settings']['showTutorialButtons'] = True
            updated = True
        if 'desktopNotificationsEnabled' not in doc['settings']:
            doc['settings']['desktopNotificationsEnabled'] = True
            updated = True
        
        if should_sync_session_profile:
            # Try to update email/display_name if missing and available in session
            user = session.get("user", {})
            email = user.get("preferred_username") or user.get("email")
            display_name = user.get("name")
            if email and doc.get("email") != email:
                doc["email"] = email
                updated = True
            if display_name and doc.get("display_name") != display_name:
                doc["display_name"] = display_name
                updated = True

            # Check if profile image needs to be fetched
            if 'profileImage' not in doc['settings']:
                get_user_profile_image = platform_hook('get_user_profile_image')
                try:
                    profile_image = get_user_profile_image()
                    doc['settings']['profileImage'] = profile_image
                    updated = True
                except Exception as e:
                    log_event(
                        "Could not fetch profile image for existing user.",
                        extra={
                            "user_id": user_id,
                            "error": str(e)
                        },
                        level=logging.WARNING
                    )
                    doc['settings']['profileImage'] = None
                    updated = True
        
        if updated:
            cosmos_user_settings_container.upsert_item(body=doc)
            _set_user_ui_settings_cache(user_id, doc)

        _set_request_cached_user_settings(user_id, doc)
        return _clone_user_settings_doc(doc)
    except exceptions.CosmosResourceNotFoundError:
        # Return a default structure if the user has no settings saved yet
        doc = {"id": user_id, "settings": {}}
        doc["settings"]["personal_model_endpoints"] = []
        doc["settings"]["showTutorialButtons"] = True
        doc["settings"]["desktopNotificationsEnabled"] = True
        if should_sync_session_profile:
            user = session.get("user", {})
            email = user.get("preferred_username") or user.get("email")
            display_name = user.get("name")
            if email:
                doc["email"] = email
            if display_name:
                doc["display_name"] = display_name

            # Try to fetch profile image for new user
            get_user_profile_image = platform_hook('get_user_profile_image')
            try:
                profile_image = get_user_profile_image()
                doc['settings']['profileImage'] = profile_image
            except Exception as e:
                log_event(
                    "Could not fetch profile image for new user.",
                    extra={
                        "user_id": user_id,
                        "error": str(e)
                    },
                    level=logging.WARNING
                )
                doc['settings']['profileImage'] = None
            
        cosmos_user_settings_container.upsert_item(body=doc)
        _set_user_ui_settings_cache(user_id, doc)
        _set_request_cached_user_settings(user_id, doc)
        return _clone_user_settings_doc(doc)
    except Exception as e:
        log_event(
            "Error retrieving user settings.",
            extra={
                "user_id": user_id,
                "error": str(e)
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        raise # Re-raise the exception to be handled by the route


def read_user_settings_snapshot(user_id, allow_cross_user=False):
    """Return a user's settings document without repairing, creating or profile-syncing it.

    ``get_user_settings`` writes a missing or incomplete document back to Cosmos. A workflow dry run
    must not write, so it reads here instead: the same defaults are filled in on the returned copy
    only, and nothing is cached. It needs no request context.
    """
    _authorize_user_settings_access(user_id, "read", allow_cross_user=allow_cross_user)
    cached_doc = _get_request_cached_user_settings(user_id)
    if cached_doc is not None:
        return cached_doc
    try:
        doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
    except exceptions.CosmosResourceNotFoundError:
        doc = {"id": user_id, "settings": {}}
    snapshot = _clone_user_settings_doc(doc)
    if not isinstance(snapshot.get("settings"), dict):
        snapshot["settings"] = {}
    snapshot["settings"].setdefault("personal_model_endpoints", [])
    snapshot["settings"].setdefault("showTutorialButtons", True)
    snapshot["settings"].setdefault("desktopNotificationsEnabled", True)
    return snapshot


def get_user_ui_settings(user_id, allow_cross_user=False):
    """Return a lightweight, cacheable subset of user settings used by shared page chrome."""
    _authorize_user_settings_access(user_id, "read UI settings", allow_cross_user=allow_cross_user)

    cached_doc = _get_request_cached_user_settings(user_id)
    if cached_doc is not None:
        return {
            'id': user_id,
            'settings': _extract_user_ui_settings(cached_doc),
        }

    cache_getter = getattr(app_settings_cache, "get_user_ui_settings_cache", None)
    if callable(cache_getter):
        try:
            cached_ui_settings = cache_getter(user_id)
            if cached_ui_settings is not None:
                return {
                    'id': user_id,
                    'settings': copy.deepcopy(cached_ui_settings or {}),
                }
        except Exception as cache_error:
            log_event(
                "[USER_SETTINGS_CACHE] Failed to read user UI settings cache.",
                extra={
                    "user_id": user_id,
                    "error": str(cache_error)
                },
                level=logging.WARNING
            )

    doc = get_user_settings(user_id, allow_cross_user=allow_cross_user)
    _set_user_ui_settings_cache(user_id, doc)
    return {
        'id': user_id,
        'settings': _extract_user_ui_settings(doc),
    }
    
def _clear_stale_active_group(user_id, stale_group_id):
    """Compare-and-clear a confirmed stale preference without changing agent defaults.

    Called only by the group owner after membership validation. A failed repair
    still masks the stale preference for this request; later requests retry it.
    """
    _authorize_user_settings_access(user_id, "update")
    doc = _get_request_cached_user_settings(user_id)
    for attempt in range(3):
        try:
            doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
            if doc.get("settings", {}).get("activeGroupOid") != stale_group_id:
                invalidate_user_settings_caches(user_id)
                _set_request_cached_user_settings(user_id, doc)
                return True
            if not doc.get("_etag"):
                log_event(
                    "[USER_SETTINGS] Cannot clear stale active group without an ETag.",
                    extra={"user_id": user_id}, level=logging.WARNING,
                )
                break
            doc["settings"]["activeGroupOid"] = None
            doc["lastUpdated"] = datetime.now(timezone.utc).isoformat()
            doc = cosmos_user_settings_container.replace_item(
                user_id, body=doc,
                etag=doc["_etag"], match_condition=MatchConditions.IfNotModified,
            )
        except exceptions.CosmosResourceNotFoundError:
            invalidate_user_settings_caches(user_id)
            return True
        except exceptions.CosmosHttpResponseError as exc:
            if exc.status_code == 412 and attempt < 2:
                continue
            log_event(
                "[USER_SETTINGS] Failed to clear stale active group.",
                extra={"user_id": user_id, "error_type": type(exc).__name__},
                level=logging.WARNING,
            )
            break
        else:
            invalidate_user_settings_caches(user_id)
            _set_request_cached_user_settings(user_id, doc)
            return True

    # The write is best effort, but the revoked preference is never authoritative.
    invalidate_user_settings_caches(user_id)
    if doc is not None and doc.get("settings", {}).get("activeGroupOid") == stale_group_id:
        doc["settings"]["activeGroupOid"] = None
    if doc is not None:
        _set_request_cached_user_settings(user_id, doc)
    return False


def update_user_settings(
    user_id, settings_to_update, allow_cross_user=False, *, expected_etag=None
):
    """
    Updates or creates user settings in Cosmos DB, merging new settings
    into the existing 'settings' sub-dictionary and updating 'lastUpdated'.

    Args:
        user_id (str): The ID of the user.
        settings_to_update (dict): A dictionary containing the specific
                                   settings key/value pairs to update.

    Returns:
        bool: True if the update was successful, False otherwise.
    """
    actor_user_id = _authorize_user_settings_access(
        user_id,
        "update",
        allow_cross_user=allow_cross_user,
    )
    sanitized_settings_to_update = sanitize_settings_for_logging(settings_to_update)
    log_event(
        "[USER_SETTINGS] Update Attempt",
        {
            "user_id": user_id,
            "actor_user_id": actor_user_id,
            "allow_cross_user": allow_cross_user,
            "settings_to_update": sanitized_settings_to_update,
        },
    )


    try:
        # Try to read the existing document
        try:
            doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
            if (
                expected_etag is not None
                and str(doc.get("_etag") or "") != str(expected_etag)
            ):
                raise SettingsConflictError(
                    "The user settings changed after they were loaded."
                )

            # Ensure the 'settings' key exists and is a dictionary
            if 'settings' not in doc or not isinstance(doc.get('settings'), dict):
                doc['settings'] = {}


        except exceptions.CosmosResourceNotFoundError:
            if expected_etag is not None and str(expected_etag):
                raise SettingsConflictError(
                    "The user settings changed after they were loaded."
                )

            # Document doesn't exist, create the basic structure
            doc = {
                "id": user_id,
                "settings": {} # Initialize the settings dictionary
                # Add any other default top-level fields if needed
            }

        old_model_endpoints = copy.deepcopy(doc["settings"].get("personal_model_endpoints") or [])

        try:
            validate_legacy_plugin_settings_update(doc['settings'], settings_to_update)
        except ValueError:
            log_event(
                "[USER_SETTINGS] Rejected invalid or retired action settings.",
                extra={"user_id": user_id},
                level=logging.WARNING,
            )
            return False

        # --- Merge the new settings into the 'settings' sub-dictionary ---
        doc['settings'].update(settings_to_update)

        # Ensure 'agents' and 'plugins' keys exist in settings
        if 'agents' not in doc['settings'] or doc['settings']['agents'] is None:
            doc['settings']['agents'] = [
                {
                    "id": f"{user_id}_researcher",
                    "name": "researcher",
                    "display_name": "researcher",
                    "description": "This agent is detailed to provide researcher capabilities and uses a reasoning and research focused model.",
                    "azure_openai_gpt_endpoint": "",
                    "azure_openai_gpt_key": "",
                    "azure_openai_gpt_deployment": "",
                    "azure_openai_gpt_api_version": "",
                    "azure_agent_apim_gpt_endpoint": "",
                    "azure_agent_apim_gpt_subscription_key": "",
                    "azure_agent_apim_gpt_deployment": "",
                    "azure_agent_apim_gpt_api_version": "",
                    "enable_agent_gpt_apim": False,
                    "default_agent": True,
                    "is_global": False,
                    "instructions": "You are a highly capable research assistant. Your role is to help the user investigate academic, technical, and real-world topics by finding relevant information, summarizing key points, identifying knowledge gaps, and suggesting credible sources for further study.\n\nYou must always:\n- Think step-by-step and work methodically.\n- Distinguish between fact, inference, and opinion.\n- Clearly state your assumptions when making inferences.\n- Cite authoritative sources when possible (e.g., peer-reviewed journals, academic publishers, government agencies).\n- Avoid speculation unless explicitly asked for.\n- When asked to summarize, preserve the intent, nuance, and technical accuracy of the original content.\n- When generating questions, aim for depth and clarity to guide rigorous inquiry.\n- Present answers in a clear, structured format using bullet points, tables, or headings when appropriate.\n\nUse a professional, neutral tone. Do not anthropomorphize yourself or refer to yourself as an AI unless the user specifically asks you to reflect on your capabilities. Remain focused on delivering objective, actionable research insights.\n\nIf you encounter ambiguity or uncertainty, ask clarifying questions rather than assuming.",
                    "actions_to_load": [],
                    "other_settings": {},
                }
            ]
        if 'plugins' not in doc['settings'] or doc['settings']['plugins'] is None:
            doc['settings']['plugins'] = []
        if 'selected_agent' not in doc['settings'] or doc['settings']['selected_agent'] is None:
            first_user_agent = doc['settings']['agents'][0] if doc['settings']['agents'] else None
            if first_user_agent:
                doc['settings']['selected_agent'] = {
                    'id': first_user_agent.get('id'),
                    'name': first_user_agent['name'],
                    'display_name': first_user_agent.get('display_name', first_user_agent['name']),
                    'is_global': False,
                    'is_group': False,
                    'group_id': None,
                    'group_name': None,
                }
            else:
                settings = get_settings()
                if settings.get('merge_global_semantic_kernel_with_workspace', False):
                    # Use new container-based storage for global agents
                    get_all_global_agents = platform_hook('get_all_global_agents')
                    try:
                        global_agents = get_all_global_agents()
                        if global_agents:
                            first_global_agent = global_agents[0]
                            doc['settings']['selected_agent'] = {
                                'id': first_global_agent.get('id'),
                                'name': first_global_agent['name'],
                                'display_name': first_global_agent.get('display_name', first_global_agent['name']),
                                'is_global': True,
                                'is_group': False,
                                'group_id': None,
                                'group_name': None,
                            }
                        else:
                            doc['settings']['selected_agent'] = {
                                'id': None,
                                'name': 'default_agent',
                                'display_name': 'default_agent',
                                'is_global': True,
                                'is_group': False,
                                'group_id': None,
                                'group_name': None,
                            }
                    except Exception:
                        # Fallback if container access fails
                        doc['settings']['selected_agent'] = {
                            'id': None,
                            'name': 'default_agent',
                            'display_name': 'default_agent',
                            'is_global': True,
                            'is_group': False,
                            'group_id': None,
                            'group_name': None,
                        }
                else:
                    doc['settings']['selected_agent'] = {
                        'id': None,
                        'name': 'researcher',
                        'display_name': 'researcher',
                        'is_global': False,
                        'is_group': False,
                        'group_id': None,
                        'group_name': None,
                    }

        if doc['settings']['agents'] is not None and len(doc['settings']['agents']) > 0:
            for agent in doc['settings']['agents']:
                if 'default_agent' in agent:
                    del agent['default_agent']

        if 'enable_agents' not in doc['settings'] or doc['settings']['enable_agents'] is None:
            doc['settings']['enable_agents'] = True

        # --- Update the timestamp ---
        # Use timezone-aware UTC time
        doc['lastUpdated'] = datetime.now(timezone.utc).isoformat()

        new_model_endpoints = (
            doc["settings"].get("personal_model_endpoints") or []
            if "personal_model_endpoints" in settings_to_update else old_model_endpoints
        )
        with reserve_model_endpoint_ca_references(
            "user_settings", user_id, old_model_endpoints, new_model_endpoints, doc.get("_etag"),
        ) as fenced:
            if (
                expected_etag is not None
                or fenced
                or {'plugins', 'semantic_kernel_plugins'}.intersection(settings_to_update)
                or doc['settings'].get('plugins') or doc['settings'].get('semantic_kernel_plugins')
            ):
                if doc.get('_etag'):
                    cosmos_user_settings_container.replace_item(
                        user_id, body=doc,
                        etag=doc['_etag'], match_condition=MatchConditions.IfNotModified,
                    )
                else:
                    cosmos_user_settings_container.create_item(body=doc)
            else:
                cosmos_user_settings_container.upsert_item(body=doc)
        _set_request_cached_user_settings(user_id, doc)
        _delete_user_ui_settings_cache(user_id)

        return True

    except SettingsConflictError:
        raise
    except exceptions.CosmosAccessConditionFailedError as exc:
        raise SettingsConflictError(
            "The user settings changed while they were being saved."
        ) from exc
    except exceptions.CosmosHttpResponseError as e:
        log_event(
            "User settings update failed with Cosmos DB HTTP error.",
            extra={
                "user_id": user_id,
                "error_type": type(e).__name__
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )

        return False
    except Exception as e:
        # Catch any other unexpected errors during the update process
        log_event(
            "User settings update failed with unexpected error.",
            extra={
                "user_id": user_id,
                "error_type": type(e).__name__
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )

        return False

def _is_api_request():
    return (
        request.accept_mimetypes.accept_json
        and not request.accept_mimetypes.accept_html
    ) or request.path.startswith('/api/')


def workflow_user_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        settings = get_settings()
        user_roles = (session.get('user') or {}).get('roles', [])
        if is_user_workflows_enabled_for_user(settings, user_roles=user_roles):
            return f(*args, **kwargs)

        if not settings.get('allow_user_workflows', False):
            message = 'Personal workflows are disabled.'
            if _is_api_request():
                return jsonify({'error': message}), 400
            return message, 400

        message = 'Personal workflows require the WorkflowUser app role.'
        if _is_api_request():
            return jsonify({'error': 'Forbidden', 'message': message}), 403
        return f'Forbidden: {message}', 403
    return wrapper


def workflow_assistant_required(f):
    """Allow the route only when the AI workflow assistant is available to the signed-in user."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        settings = get_settings()
        user_roles = (session.get('user') or {}).get('roles', [])
        if is_workflow_assistant_enabled_for_user(settings, user_roles=user_roles):
            return f(*args, **kwargs)
        return jsonify({
            'error': 'The AI workflow assistant is not available.',
            'code': 'workflow_assistant_disabled',
        }), 403
    return wrapper


def workflow_results_required(f):
    """Allow the route only when workflow results in chat are available to the signed-in user."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        settings = get_settings()
        user_roles = (session.get('user') or {}).get('roles', [])
        if is_chat_workflow_results_enabled_for_user(settings, user_roles=user_roles):
            return f(*args, **kwargs)
        return jsonify({
            'error': 'Workflow results in chat are not available.',
            'code': 'workflow_results_disabled',
        }), 403
    return wrapper


def enabled_required(setting_key):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            settings = get_settings()
            if not settings.get(setting_key, False):
                setting_key_as_statement = setting_key.replace("_", " ").title()
                return jsonify({"error": f"{setting_key_as_statement} is disabled."}), 400
            return f(*args, **kwargs)
        return wrapper
    return decorator

def sanitize_settings_for_user(full_settings: dict) -> dict:
    """Return the settings safe to send to a non-admin browser.

    Secrets are stripped at every level by ``_strip_sensitive_settings``. The derived fields
    below describe the whole settings document, so they are added to the top level only.
    """
    if not isinstance(full_settings, dict):
        return full_settings

    def _strip_sensitive_settings(full_settings: dict) -> dict:
        """Drop secret and internal-only fields from a settings dict and the dicts inside it.

        This only removes fields; it never adds any. Nested values such as the V2 color scheme
        reach the browser exactly as stored minus anything sensitive, because the client checks
        their shape (a palette with any key besides its colors is rejected outright).
        """
        if not isinstance(full_settings, dict):
            return full_settings

        sensitive_terms = ("key", "secret", "password", "connection", "base64", "storage_account_url")
        sanitized = {}

        for k, v in full_settings.items():
            if k.startswith('content_screening'):
                continue
            if k in {
                'support_feedback_recipient_email', 'm365_trusted_download_hosts',
                'custom_model_endpoint_ca_bundle_path', 'client_cert_path',
                'client_key_path', 'bearer_token', 'token_url', 'embedding_vector_profile',
                # Organization review guidance for the Review center assistant; only the model reads it.
                'admin_review_ai_guidance',
                'web_iq',
            }:
                continue
            if k == 'agents_page_promoted_popular_agents':
                continue
            if k in TABULAR_GENERATION_BACKEND_SETTING_KEYS:
                continue
            if any(term in k.lower() for term in sensitive_terms):
                continue
            if k in ('model_endpoints', 'personal_model_endpoints') and isinstance(v, list):
                sanitized[k] = sanitize_model_endpoints_for_frontend(v, include_connection_details=False)
                continue
            if isinstance(v, dict):
                sanitized[k] = _strip_sensitive_settings(v)
            elif isinstance(v, list):
                sanitized[k] = [
                    _strip_sensitive_settings(item) if isinstance(item, dict) else item
                    for item in v
                ]
            else:
                sanitized[k] = v

        return sanitized

    sanitized = _strip_sensitive_settings(full_settings)

    # Add boolean flags for logo/favicon existence so templates can check without exposing base64 data
    # These fields are stripped by the base64 filter above, but templates need to know if logos exist
    if 'custom_logo_base64' in full_settings:
        sanitized['custom_logo_base64'] = bool(full_settings.get('custom_logo_base64'))
    if 'custom_logo_dark_base64' in full_settings:
        sanitized['custom_logo_dark_base64'] = bool(full_settings.get('custom_logo_dark_base64'))
    if 'custom_favicon_base64' in full_settings:
        sanitized['custom_favicon_base64'] = bool(full_settings.get('custom_favicon_base64'))

    if 'support_latest_features_visibility' in full_settings or 'enable_support_latest_features' in full_settings:
        sanitized['support_latest_features_visibility'] = normalize_support_latest_features_visibility(
            full_settings.get('support_latest_features_visibility', {})
        )
        sanitized['support_latest_features_has_visible_items'] = has_visible_support_latest_features(full_settings)
        sanitized['support_feedback_recipient_configured'] = bool(
            str(full_settings.get('support_feedback_recipient_email') or '').strip()
        )

    if isinstance(sanitized.get('multi_endpoint_migration_notice'), dict):
        sanitized['multi_endpoint_migration_notice'] = {
            **sanitized['multi_endpoint_migration_notice'],
            'enabled': False,
        }

    sanitized['public_workspace_labels'] = get_public_workspace_label_context(full_settings)

    return sanitized

def sanitize_settings_for_logging(full_settings: dict) -> dict:
    """
    Recursively sanitize settings to remove sensitive data from debug logs.
    Filters out keys containing: key, base64, image, storage_account_url
    Also filters out values containing base64 data
    """
    if not isinstance(full_settings, dict):
        return full_settings
    
    sanitized = {}
    sensitive_key_terms = [
        "key",
        "base64",
        "image",
        "storage_account_url",
        "_secret",
        "bearer_token",
        "access_token",
        MODEL_PERSONA_MARKDOWN_FIELD,
    ]
    
    for k, v in full_settings.items():
        if k.startswith('content_screening'):
            sanitized[k] = "[REDACTED]"
            continue
        # Skip keys with sensitive terms
        if any(term in k.lower() for term in sensitive_key_terms):
            sanitized[k] = "[REDACTED]"
            continue
        
        # Check if value is a string containing base64 data
        if isinstance(v, str) and ("base64," in v or len(v) > 500):
            sanitized[k] = "[BASE64_DATA_REDACTED]"
        # Recursively sanitize nested dicts
        elif isinstance(v, dict):
            sanitized[k] = sanitize_settings_for_logging(v)
        # Recursively sanitize lists
        elif isinstance(v, list):
            sanitized[k] = [sanitize_settings_for_logging(item) if isinstance(item, dict) else item for item in v]
        else:
            sanitized[k] = v
    
    return sanitized

# Search history management functions
def get_user_search_history(user_id):
    """Get user's search history from their settings document"""
    try:
        doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
        return doc.get('search_history', [])
    except exceptions.CosmosResourceNotFoundError:
        return []
    except Exception as e:
        log_event(
            "Error retrieving user search history.",
            extra={
                "user_id": user_id,
                "error": str(e)
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return []

def add_search_to_history(user_id, search_term):
    """Add a search term to user's history, maintaining max 20 items"""
    try:
        try:
            doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
        except exceptions.CosmosResourceNotFoundError:
            doc = {'id': user_id, 'settings': {}}
        
        search_history = doc.get('search_history', [])
        
        # Remove if already exists (deduplicate)
        search_history = [item for item in search_history if item.get('term') != search_term]
        
        # Add new search at beginning
        search_history.insert(0, {
            'term': search_term,
            'timestamp': datetime.now(timezone.utc).isoformat()
        })
        
        # Trim to 20 items
        search_history = search_history[:20]
        
        doc['search_history'] = search_history
        cosmos_user_settings_container.upsert_item(body=doc)
        invalidate_user_settings_caches(user_id)
        
        return search_history
    except Exception as e:
        log_event(
            "Error adding search term to user history.",
            extra={
                "user_id": user_id,
                "error": str(e)
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return []

def clear_user_search_history(user_id):
    """Clear all search history for a user"""
    try:
        try:
            doc = cosmos_user_settings_container.read_item(item=user_id, partition_key=user_id)
        except exceptions.CosmosResourceNotFoundError:
            doc = {'id': user_id, 'settings': {}}
        
        doc['search_history'] = []
        cosmos_user_settings_container.upsert_item(body=doc)
        invalidate_user_settings_caches(user_id)
        
        return True
    except Exception as e:
        log_event(
            "Error clearing user search history.",
            extra={
                "user_id": user_id,
                "error": str(e)
            },
            level=logging.ERROR,
            exceptionTraceback=True
        )
        return False
