# functions_settings_runtime_state.py
"""Settings keys that record the application's own runtime state, not configuration.

Version: 1.0.54
Implemented in: 0.261.303
Presentation settings left out of run bindings: 1.0.54

The settings document also holds values the application writes for itself while it
runs: storage metadata that changes on every save, background monitor readings and
schedule bookkeeping. An administrator never approved any of them as policy, so a
fingerprint of "the settings this work ran under" has to leave them out. Including them
made any background save look like a policy change to saved orchestration progress.

Configuration an administrator saves stays in the fingerprint, so a real policy change
still fails closed. This module imports only owners that never load configuration, so
low-level modules such as orchestration checkpoints can use it.
"""

from app_settings_store import COSMOS_METADATA_FIELDS, SETTINGS_REVISION_FIELD
from functions_logging_timers import LOGGING_TIMERS


# Written by the settings store itself on every save.
SETTINGS_STORAGE_KEYS = frozenset({*COSMOS_METADATA_FIELDS, SETTINGS_REVISION_FIELD, "id"})

# Written by background tasks and request side effects as the application runs.
SETTINGS_RUNTIME_STATE_KEYS = frozenset({
    # Semantic search quota warnings, recorded and cleared by searches.
    "service_health",
    # Control Center auto-refresh bookkeeping.
    "control_center_last_refresh",
    # Retention policy run bookkeeping.
    "retention_policy_last_run",
    "retention_policy_next_run",
    # The cached application release check.
    "last_update_check_time",
    "last_update_check_attempt_time",
    "last_update_check_failed",
    "latest_version_available",
    "update_available",
    # Log switches and their timers, which the background checker turns off.
    *(key for timer in LOGGING_TIMERS.values() for key in timer.values()),
})

SETTINGS_RUNTIME_STATE_PREFIXES = (
    # Cosmos DB throughput monitoring: readings, scale history and the per-container
    # policies whose scale timestamps the monitor updates.
    "cosmos_throughput_",
    # The Control Center auto-refresh schedule the refresh task seeds and advances.
    "control_center_auto_refresh_",
)


def is_settings_runtime_state_key(key):
    """Whether a settings key holds storage metadata or runtime state rather than configuration."""
    return type(key) is str and (
        key in SETTINGS_STORAGE_KEYS
        or key in SETTINGS_RUNTIME_STATE_KEYS
        or key.startswith(SETTINGS_RUNTIME_STATE_PREFIXES)
    )


def configuration_settings(settings):
    """A shallow copy of ``settings`` without storage metadata or runtime state."""
    return {
        key: value for key, value in (settings or {}).items()
        if not is_settings_runtime_state_key(key)
    }


# The Admin Settings group whose settings only shape what the pages show: branding, the
# home page, colours, notices, terms and agreements, static pages and external links
# (``admin_settings_nav.py``). No orchestration run reads any of them (from 1.0.54).
PRESENTATION_NAV_GROUP = "appearance"

# Every setting the sections of that group declare (``admin_settings_fields.py``). Kept here
# because this module must not import the field registry, which loads configuration. A
# functional test compares the two, so a setting added to or moved out of the group fails
# the build until this list agrees.
PRESENTATION_SETTING_KEYS = frozenset({
    # Branding
    "app_title", "show_logo", "show_app_title_in_navigation", "show_app_title_on_home_page",
    "show_app_title_on_public_pages", "landing_page_logo_scale_percent", "custom_logo_base64",
    "custom_logo_dark_base64", "custom_favicon_base64",
    # Home page text
    "landing_page_content_width", "landing_page_alignment", "enable_landing_page_editor",
    "landing_page_text",
    # Appearance
    "ui_mode_policy", "ui_default_mode", "enable_dark_mode_default", "enable_left_nav_default",
    "v2_color_scheme", "allow_user_custom_color_modes", "allow_user_theme_cards",
    "require_readable_custom_colors", "v2_glass_opacity_percent",
    # Classification banner
    "classification_banner_enabled", "classification_banner_text", "classification_banner_color",
    "classification_banner_text_color",
    # Chat AI notice
    "enable_ai_notice", "ai_notice_message", "ai_notice_frequency",
    # Terms of use
    "enable_terms_of_use", "terms_of_use_title", "terms_of_use_frequency", "terms_of_use_message",
    "terms_of_use_decline_redirect_url", "terms_of_use_accept_button_text",
    "terms_of_use_decline_button_text",
    # User agreement
    "enable_user_agreement", "user_agreement_apply_to", "user_agreement_text",
    "enable_user_agreement_daily",
    # Static pages and external links
    "enable_custom_pages", "custom_pages_menu_name", "custom_pages_force_menu",
    "enable_external_links", "external_links_menu_name", "external_links_force_menu", "external_links",
})


def execution_settings(settings):
    """The settings an orchestration run is bound to: configuration that can change its work.

    Storage metadata, runtime state and the presentation settings are left out. In run 17 an
    administrator turned off the app title on public pages while runs were in flight, and
    the next attempt of two turns was refused because its settings no longer matched the
    failed attempt's (from 1.0.54). Every other setting an administrator saves stays in, so
    a change to policy still stops saved work.
    """
    return {
        key: value for key, value in configuration_settings(settings).items()
        if key not in PRESENTATION_SETTING_KEYS
    }
