# admin_settings_fields.py
"""Declarative field definitions for the Admin Settings surface.

``admin_settings_nav.py`` says which groups, tabs and sections exist. It does
not say which settings live inside a section, because the server-rendered
Admin Settings page answers that with hand-written markup in
``templates/admin/_panes/``.

The V2 React admin surface cannot read that markup. Without a machine-readable
description it can only discover settings by scanning the settings document for
``enable_*`` booleans, which is why it could render switches and nothing else:
titles, colours, selects, ranges, uploads and repeatable lists are all
invisible to that scan.

This module supplies the missing description. Each section id from ``ADMIN_NAV``
maps to an ordered list of fields, and each field carries everything a generic
renderer needs -- type, label, help text, default, bounds, options and
visibility dependencies.

Two things keep this honest rather than becoming a third source of truth:

``LEGACY_FIELD_NAMES``
    Records the server-rendered form field names each entry replaces, including
    the places where V1's form shape differs from the stored settings key. The
    parity functional test walks the V1 panes and fails when a form field is not
    claimed here, so a setting cannot exist in one interface only.

``normalize_admin_settings_updates``
    Validates and coerces incoming values against these definitions, delegating
    to the same normalizers the server-rendered form uses. Both interfaces
    therefore agree on what a valid value is.

Beyond a field's type, six optional descriptors shape how a section reads:

``group``
    Names the cluster a field belongs to, either as a label or with a variant
    from ``GROUP_VARIANTS``. The renderer opens the ``connection`` group first,
    because an administrator arriving at an unconfigured capability needs the
    endpoint before the tuning knobs. Without this, a section like Document
    Intelligence is a flat run of forty controls in which the credential that
    makes the rest work is simply the last one.

    A group may also name an ``anchor``: the key of an ungrouped switch declared
    earlier in the same section. The renderer then draws the group as a panel
    directly beneath that switch instead of at the foot of the card, which is
    how each File Sync workspace type keeps its Access panel beside its own
    toggle. Every field in an anchored group depends on the anchor, so the
    panel can never show while its switch is off.

    A group may also name ``open_until_set``: a key in the same group whose
    blank value opens the group while the section's capability is on. That is
    for an optional connection the administrator most likely wants next --
    Content Understanding under Enhanced extraction -- which cannot be marked
    ``required`` because the capability works without it.

``depends_on``
    Shows a field only while a condition holds. See ``evaluate_dependency`` for
    the supported shapes; ``any_of`` exists because the Speech resource block is
    revealed by any of three independent capability toggles.

``requires``
    Declares a prerequisite owned by a different section, mirroring the
    ``data-requires`` attributes ``admin_settings_dependencies.js`` reads. File
    Sync needs Redis Cache, which lives under Scale, and saying so where the
    dependency is felt beats discovering it from a flash message after saving.
    An optional ``when`` condition limits the prerequisite to one configuration:
    Redis needs Key Vault only while its access key is read from a vault. A
    ``target_section`` is also what lets the target card list what uses it.

``label_variants``
    Replaces a field's label and help while a condition holds, for a stored
    value whose meaning changes with another setting. ``redis_key`` holds the
    Redis access key, or the name of the Key Vault secret that holds it, and the
    server-rendered form relabels its single input the same way. Declaring a
    second field would invent a setting nothing reads.

``paths``
    Where the value actually lives, when that is not a top-level settings key.
    Most settings are flat, but a few are assembled into a nested object by the
    server-rendered form's save handler -- the Web Search Foundry connection is
    built into ``web_search_agent`` -- so a field whose key matches the V1 form
    input would otherwise save to a top-level key nothing reads. See
    ``_apply_nested_paths``.

``keywords``
    Extra words the V2 page search matches on. A bespoke component has one label and
    one help text but can hold a whole workbench, so without these a search for
    "retention" would not find the backup schedule that contains it.

``on_enable``
    Companion values a switch sets when it is turned on, as
    ``{"set": {key: value}, "when": <condition>}``. Enhanced extraction is the
    case: the extraction mode only matters while it is on, and turning it on
    with the mode still on Standard would change nothing, so the mode moves to
    Auto, which is what the server-rendered form has always done. The browser
    applies it to the draft as the switch flips, so the new value is visible
    before saving; ``_apply_enable_defaults`` applies it to a save that turns
    the switch on without naming the companion, so an API client gets the same
    result. A value named in the same save always wins.

``related_section``
    Points a setting at the section its effect shows up in, as
    ``{"section_id": <section id>, "label": <link text>}``. ``requires`` is
    the opposite direction: it names a prerequisite a field waits on. The page
    says where the section sits and offers a jump to it, or a link to the
    classic page when ``"classic_only": True`` says only that page draws what
    the setting changes (no declaration needs that today). The Document Access
    Index diagnostics switch points at DAI Metrics, whose card draws the
    diagnostics itself; the Latest Features destination points at the
    User-Facing Latest Features choices it publishes.

The Appearance, Agents & Actions, Chat, Data Lifecycle, Governance, Help, Knowledge,
Operations, Scale, Workflow, Workspaces and Security groups are described in full.
Backup & Recovery is described by one component per section, because its settings are
a separate document saved through the data-management API and the rest of it is
workbenches over that same API. Sections with no entry here fall back to the V2 surface's
``enable_*`` scan, so undescribed groups keep working exactly as they did. A
handful of individual fields outside those groups are also declared: that scan
places a key by guessing from shared word stems, and declaring a field is the
only way to stop it guessing wrong, and the only way a ``require_member_of_*``
setting appears in V2 at all. Workflow had the opposite problem -- none of its
settings are named ``enable_*``, so the scan had nothing to guess with and the
group rendered empty.

``SUPPRESSED_CAPABILITY_KEYS`` covers the remaining case -- a boolean the scan
would draw but which is not an editable setting at all.

Secrets are declared with the ``secret`` type. The browser is sent a placeholder
rather than the stored value, so the module reports which keys are secrets --
through ``get_secret_field_keys`` and ``get_secret_storage_paths`` -- and the
route swaps the placeholder back for what is stored, which is a persistence
concern belonging with the code holding the current settings document, and is
where the server-rendered form does it too.

The one exception is a secret declared with ``paths``. That value is folded into
its containing object by ``_apply_nested_paths`` before the route sees it, so it
never arrives as a settings key the route's key-based resolve can match. For
those, and only those, the normalizer drops a submitted placeholder rather than
letting it through to overwrite a stored credential.
"""

import copy
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from admin_settings_secret_utils import (
    ADMIN_SETTINGS_SECRET_REDACTED_VALUE,
    resolve_admin_settings_secret_value,
)
from functions_ai_connections import supports_model_capability
from functions_case_details_policy import CASE_TYPE_MAX_LENGTH, normalize_custom_fields
from functions_color_schemes import ColorSchemeError, normalize_color_scheme
from functions_ai_notice import (
    AI_NOTICE_MAX_MESSAGE_LENGTH,
    normalize_ai_notice_frequency,
    normalize_ai_notice_message,
)
from functions_content_safety import (
    CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
    CONTENT_SAFETY_CATEGORY_THRESHOLD_HIGH,
    CONTENT_SAFETY_CATEGORY_THRESHOLD_LOW,
    CONTENT_SAFETY_VIOLATION_MESSAGE_MAX_LENGTH,
    normalize_content_safety_category_thresholds,
    normalize_content_safety_violation_message,
)
from functions_control_center_schedule import (
    is_valid_control_center_auto_refresh_time,
    is_valid_control_center_auto_refresh_timezone,
    normalize_control_center_auto_refresh_time,
    resolve_control_center_auto_refresh_settings,
)
from functions_model_capabilities import is_vision_capable_model
from functions_model_endpoint_identity_header import (
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
    normalize_model_endpoint_identity_header_name,
    normalize_model_endpoint_identity_header_value_type,
)
from functions_model_endpoint_types import resolve_model_endpoint_request_model
from functions_group_assignment_ids import (
    normalize_group_workflow_allowed_group_ids,
)
from functions_logging_timers import (
    LOGGING_TIMERS,
    clamp_logging_timer_value,
    resolve_logging_timer_settings,
)
from functions_m365_transport import M365ProviderError, normalize_m365_transport_settings
from functions_model_endpoint_identity_header import (
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
    DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
    normalize_model_endpoint_identity_header_name,
    normalize_model_endpoint_identity_header_value_type,
)
from functions_rate_limit import (
    RATE_LIMIT_MESSAGE_MAX_LENGTH,
    normalize_rate_limit_message,
)
from functions_review_assist import (
    ADMIN_REVIEW_GUIDANCE_MAX_LENGTH,
    normalize_admin_review_guidance,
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
from functions_workflow_limits import (
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MAX,
    CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MIN,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_MAX,
    CHAT_ORCHESTRATION_MAX_WORKFLOWS_MIN,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MAX,
    CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MIN,
    WORKFLOW_LOOP_ITEMS_DEFAULT,
    WORKFLOW_LOOP_ITEMS_MAX,
    WORKFLOW_LOOP_ITEMS_MIN,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_MAX,
    WORKFLOW_MIN_SCHEDULE_INTERVAL_MIN,
    WORKFLOW_REPEAT_ITERATIONS_DEFAULT,
    WORKFLOW_REPEAT_ITERATIONS_MAX,
    WORKFLOW_REPEAT_ITERATIONS_MIN,
    WorkflowLoopLimitError,
    validate_chat_orchestration_max_workflow_handoffs_per_day,
    validate_chat_orchestration_max_workflows_per_user,
    validate_chat_orchestration_workflow_run_wait_max_seconds,
    validate_workflow_max_loop_items,
    validate_workflow_max_repeat_iterations,
    validate_workflow_min_schedule_interval_seconds,
)
from shared_map_settings import normalize_map_server_audience, normalize_map_server_url
from support_menu_config import (
    get_support_latest_feature_catalog,
    normalize_support_latest_features_visibility,
)

HEX_COLOR_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")

# Field types the V2 renderer knows how to draw. A type outside this set is a
# schema bug, and the schema test fails on it rather than the browser silently
# rendering nothing.
FIELD_TYPES = (
    "text",
    "textarea",
    "secret",
    "select",
    "switch",
    "checkbox_set",
    "color",
    "range",
    "number",
    "string_list",
    "image",
    "link_list",
    "entry_list",
    "component",
    "id_list",
    "group_picker",
    "status",
)

# Types that own their persistence outside the settings PATCH: image uploads go
# through the multipart branding endpoint, components talk to their own API, and
# a status readout is computed by the server rather than stored at all.
NON_PATCHABLE_TYPES = ("image", "component", "status")

# Group variants. A section orders its fields into groups, and the variant is
# what the renderer uses to decide which group opens first: an admin arriving at
# an unconfigured capability needs the connection, not the tuning knobs.
GROUP_VARIANTS = ("connection", "behavior", "limits", "access", "advanced")

# Roles a field can play in its section's header rather than its body.
#
# "capability" marks the switch that turns the whole section on. The renderer
# lifts it into the section header next to the status, so the one control that
# decides whether anything else matters is never buried among forty others.
FIELD_ROLES = ("capability",)

# Modes for a cross-section prerequisite, matching the server-rendered
# `data-requires-mode` contract in admin_settings_dependencies.js.
#   block  disables the dependent controls until the prerequisite is on
#   warn   leaves them usable, for prerequisites the backend accepts as intent
REQUIRES_MODES = ("block", "warn")

# Keys the settings PATCH must refuse outright.
#
# ``model_endpoints`` holds each endpoint's API key and client secret inside the
# list, so the admin surface is served a sanitized copy with those stripped.
# Writing that copy back would erase every credential it removed. The V2 surface
# has no editor for it, so refusing is safe and keeps a malformed or hostile
# payload from destroying the endpoint configuration.
NON_PATCHABLE_KEYS = {
    "enable_cosmos_replay_index_exclusion": "Use Cosmos Maintenance to verify the policy and manage replay indexing.",
    "model_endpoints": (
        "Model endpoints hold credentials that are stripped before they reach "
        "the browser, so they cannot be saved from here."
    ),
    # Calculated by the server whenever the settings they follow from are saved.
    # Accepting one directly would let a save move a scheduled refresh or extend a
    # running debug session without touching the controls that are meant to.
    "control_center_auto_refresh_next_run": (
        "The next refresh is calculated from the schedule when it is saved."
    ),
    "control_center_auto_refresh_hour": (
        "The refresh hour is taken from the refresh time when it is saved."
    ),
    "control_center_auto_refresh_minute": (
        "The refresh minute is taken from the refresh time when it is saved."
    ),
    "debug_logging_turnoff_time": (
        "The turnoff time is calculated from the debug logging timer when it is saved."
    ),
    "file_processing_logs_turnoff_time": (
        "The turnoff time is calculated from the file processing log timer when it is saved."
    ),
    "orchestration_harness_telemetry_turnoff_time": (
        "The turnoff time is calculated from the harness telemetry timer when it is saved."
    ),
    "cosmos_throughput_telemetry_turnoff_time": (
        "The turnoff time is calculated from the Cosmos throughput telemetry timer when it is saved."
    ),
}

# ``input_type`` values a text field may ask the browser for. Anything else would
# reach the DOM unvalidated, so the schema test rejects it. ``time`` is a 24-hour
# HH:MM picker and ``timezone`` an IANA zone with suggestions; both are validated
# on save rather than trusted from the browser.
TEXT_INPUT_TYPES = ("text", "email", "url", "time", "timezone")


USER_AGREEMENT_APPLY_TO_VALUES = ("personal", "group", "public", "chat")

# Mirrors AGENTS_PAGE_PROMOTED_POPULAR_ORDER_OPTIONS in functions_settings.py.
AGENTS_PAGE_PROMOTED_POPULAR_ORDERS = ("before", "after", "mixed")
AGENTS_PAGE_HERO_COLOR_MODES = ("single", "two_tone")

LOGO_SCALE_MIN_PERCENT = 50
LOGO_SCALE_MAX_PERCENT = 500
LOGO_SCALE_DEFAULT_PERCENT = 100

# Glass opacity in the modern interface, on the scale its Appearance slider shows: 50 is the
# standard frosted glass, 100 is fully solid, and lower values let more of the backdrop show
# through. It stops at 25, half the standard tint, so text on a panel that lies over other
# content (a drawer over the chat, the composer over messages) keeps some backing. Mirrored in
# application/v2_ui/src/lib/glassOpacity.ts.
GLASS_OPACITY_MIN_PERCENT = 25
GLASS_OPACITY_MAX_PERCENT = 100
GLASS_OPACITY_DEFAULT_PERCENT = 50

# Advisory, not enforced. The server-rendered form warns and saves anyway, so
# rejecting the value here would lock an administrator out of editing a section
# that already holds a longer agreement.
USER_AGREEMENT_WORD_LIMIT = 200

CLASSIFICATION_BANNER_DEFAULT_COLOR = "#ffc107"
CLASSIFICATION_BANNER_DEFAULT_TEXT_COLOR = "#ffffff"

# Schemes permitted for administrator-configured navigation links. These render
# into an anchor href, so allowing arbitrary schemes would let a saved link
# execute a script from every page's navigation.
EXTERNAL_LINK_ALLOWED_SCHEMES = ("http", "https")

# Placeholder a stored secret is replaced with before it is sent to a browser.
#
# This mirrors ``admin_settings_secret_utils.ADMIN_SETTINGS_SECRET_REDACTED_VALUE`` rather
# than importing it. This module is a pure declaration that several functional
# tests import directly, and ``functions_settings`` reaches ``config``, which
# builds a Cosmos client at import time. The schema test pins the two values
# together, so the duplication cannot drift.
# Above this many automatic tool calls per workflow run, a run is capacity
# sensitive rather than merely long. The server-rendered pane says so in a
# warning block, so the same guidance is attached to the field here.
WORKFLOW_AUTO_INVOKE_CAPACITY_THRESHOLD = 100

CLASSIFICATION_BANNER_DEFAULT_COLOR = "#ffc107"
CLASSIFICATION_BANNER_DEFAULT_TEXT_COLOR = "#ffffff"

# The two ways SimpleChat authenticates to an Azure OpenAI resource on the classic
# single-endpoint routes. Shared by the embedding and image generation sections so the
# two cannot offer different values for the same question.
AZURE_OPENAI_AUTH_OPTIONS = [
    {"value": "key", "label": "Key"},
    {"value": "managed_identity", "label": "Managed Identity"},
]

# Mirrors PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH in functions_settings.py, which
# cannot be imported here: it reaches config.py and a live Cosmos client, and is one
# of the modules the functional tests stub out. test_v2_admin_workspaces_parity.py
# reads the value back out of that source and fails if the two drift apart.
PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH = 32

SECRET_REDACTED_VALUE = "***REDACTED***"

# Longest value accepted for a secret. Generous enough for a certificate-bearing
# connection string, short enough that a paste accident is refused rather than
# stored.
SECRET_MAX_LENGTH = 4096

# Returned by the secret normalizer when the submitted value is the redaction
# placeholder, meaning the administrator never touched the field. The update is
# then dropped rather than written, so a save that touches one toggle cannot
# overwrite every key on the page with "***REDACTED***".
SECRET_UNCHANGED = object()

# Mirrors ``functions_settings.WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT``, for the same
# reason ``SECRET_REDACTED_VALUE`` is mirrored: this module stays importable
# without ``config``. The schema test compares declared defaults against the
# application, so the two cannot drift.
WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT = (
    "Your current message will be sent to Microsoft Bing for web search. Conversation "
    "history is not sent for web search, but any sensitive content you paste into this "
    "message may be sent."
)

# Document action limits, mirrored from DOCUMENT_ACTION_LIMIT_BOUNDS and
# DEFAULT_DOCUMENT_ACTION_CAPABILITIES in functions_document_actions.py. Pinned by
# test_v2_admin_actions_parity.py rather than left to drift.
DOCUMENT_ACTION_CHAT_MIN_LIMIT = 2
DOCUMENT_ACTION_CHAT_MAX_LIMIT = 300
DOCUMENT_ACTION_CHAT_DEFAULT_LIMIT = 3
DOCUMENT_ACTION_WORKFLOW_MIN_LIMIT = 2
DOCUMENT_ACTION_WORKFLOW_MAX_LIMIT = 1000
DOCUMENT_ACTION_WORKFLOW_DEFAULT_LIMIT = 10
# Merge, mirrored from MERGE_* in functions_document_actions.py.
DOCUMENT_ACTION_MERGE_CHAT_DEFAULT_LIMIT = 10
DOCUMENT_ACTION_MERGE_WORKFLOW_DEFAULT_LIMIT = 100
DOCUMENT_ACTION_MERGE_ROW_MIN_LIMIT = 1000
DOCUMENT_ACTION_MERGE_ROW_MAX_LIMIT = 1_000_000
DOCUMENT_ACTION_MERGE_CHAT_DEFAULT_ROWS = 250_000
DOCUMENT_ACTION_MERGE_WORKFLOW_DEFAULT_ROWS = 1_000_000

# Schemes permitted for administrator-configured navigation links. These render
# into an anchor href, so allowing arbitrary schemes would let a saved link
# execute a script from every page's navigation.
EXTERNAL_LINK_ALLOWED_SCHEMES = ("http", "https")

# Front Door terminates TLS and rewrites the host, so the value here becomes the
# base of every generated redirect. A scheme-less or pathful value would produce
# redirects that silently fail sign-in, which is why it is validated rather than
# stored as typed.
FRONT_DOOR_ALLOWED_SCHEMES = ("http", "https")

# Matches the server-rendered form: fewer than ten minutes of inactivity signs
# people out mid-thought, and the warning cannot arrive after the logout it warns
# about.
IDLE_TIMEOUT_MIN_MINUTES = 10
IDLE_TIMEOUT_MAX_MINUTES = 1440
IDLE_WARNING_MIN_MINUTES = 0

# Bounds enforced by ``normalize_key_vault_secret_reminder_config``. Declaring the
# same numbers here means an out-of-range value is refused at the point of entry
# with a message, instead of being quietly clamped on the next read.
KEY_VAULT_REMINDER_MIN_LEAD_DAYS = 1
KEY_VAULT_REMINDER_MAX_LEAD_DAYS = 3650
KEY_VAULT_REMINDER_MIN_SCAN_SECONDS = 900
KEY_VAULT_REMINDER_MAX_SCAN_SECONDS = 86400

# ``normalize_admin_role_list`` falls back to this when the list comes back empty,
# so an administrator who clears the field gets the same result either way.
KEY_VAULT_REMINDER_DEFAULT_ADMIN_ROLES = ["Admin"]

ACCESS_DENIED_MESSAGE_MAX_LENGTH = 2000

# The Support menu title sits in the navigation rail beside other menu titles, so
# it shares the External Links menu name's cap.
SUPPORT_MENU_NAME_MAX_LENGTH = 60

# RFC 5321 caps a forward path at 254 characters, which is as long as any address
# a mail client will accept in a mailto: draft.
SUPPORT_FEEDBACK_RECIPIENT_MAX_LENGTH = 254

# One address, no display name and no spaces. The end-user route only checks for
# an "@", so anything this accepts it accepts too; this is stricter so a typo such
# as a second address after a comma is caught where it is typed rather than in a
# user's draft.
SUPPORT_FEEDBACK_RECIPIENT_PATTERN = re.compile(r"^[^@\s,;<>\"]+@[^@\s,;<>\"]+$")

# Scale groups. Each is shared by several fields, and the first field of a group
# decides its label, variant and help, so declaring them once keeps them in step.
REDIS_CONNECTION_GROUP = {
    "id": "redis-connection",
    "label": "Connection",
    "variant": "connection",
    "help": "Where SimpleChat finds Redis, and how it signs in.",
}
DAI_DIAGNOSTICS_GROUP = {
    "id": "dai-diagnostics",
    "label": "Automatic maintenance and diagnostics",
    "variant": "advanced",
    "help": (
        "Shown while Document Access Index diagnostics is on, under Operations > Logging "
        "& Health > Debug Logging. Container, write-through, read-path and automatic "
        "backfill stay on regardless; the status above reports them."
    ),
}
DAI_READ_PATH_GROUP = {
    "id": "dai-read-path",
    "label": "Default read path",
    "variant": "behavior",
}
COSMOS_RESOURCE_GROUP = {
    "id": "cosmos-resource",
    "label": "Cosmos resource",
    "variant": "connection",
    "help": (
        "The account automation and manual actions manage. Blank values fall back to "
        "the App Service settings, so most deployments leave them empty."
    ),
}
COSMOS_METRICS_WINDOW_GROUP = {
    "id": "cosmos-metrics-window",
    "label": "Metrics window",
    "variant": "behavior",
}
COSMOS_SCALE_UP_GROUP = {
    "id": "cosmos-scale-up",
    "label": "Scale up policy",
    "variant": "limits",
}
COSMOS_SCALE_DOWN_GROUP = {
    "id": "cosmos-scale-down",
    "label": "Scale down policy",
    "variant": "limits",
}
COSMOS_CONTAINER_POLICY_GROUP = {
    "id": "cosmos-autoscale-containers",
    "label": "Autoscale and container policy",
    "variant": "advanced",
}

# Mirrors COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU, COSMOS_THROUGHPUT_DEFAULT_MIN_RU and
# DEFAULT_COSMOS_DATABASE_NAME in functions_cosmos_throughput.py. The scale parity
# test compares them, so a change to either side fails until both agree.
COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU = 10000
COSMOS_THROUGHPUT_MIN_RU = 1000
COSMOS_THROUGHPUT_DEFAULT_DATABASE_NAME = "SimpleChat"

# Shared by every Redis-backed cache that bypasses itself without Redis.
REDIS_CACHE_REQUIREMENT_LABEL = "Redis Cache"
REDIS_CACHE_SECTION_ID = "redis-cache-section"
# The periods the server-rendered Retention pane offers for each organization
# default, in its order and with its wording. Stored as strings because that is what
# the classic form posts and what resolve_retention_value reads. The Data Lifecycle
# parity test compares these with the pane option for option.
RETENTION_PERIOD_OPTIONS = [
    {"value": "none", "label": "No automatic deletion"},
    {"value": "1", "label": "1 day"},
    {"value": "2", "label": "2 days"},
    {"value": "3", "label": "3 days"},
    {"value": "4", "label": "4 days"},
    {"value": "5", "label": "5 days"},
    {"value": "6", "label": "6 days"},
    {"value": "7", "label": "7 days (1 week)"},
    {"value": "10", "label": "10 days"},
    {"value": "14", "label": "14 days (2 weeks)"},
    {"value": "21", "label": "21 days (3 weeks)"},
    {"value": "30", "label": "30 days"},
    {"value": "60", "label": "60 days"},
    {"value": "90", "label": "90 days (3 months)"},
    {"value": "180", "label": "180 days (6 months)"},
    {"value": "365", "label": "365 days (1 year)"},
    {"value": "730", "label": "730 days (2 years)"},
]

# Workspace types retention can be switched on for, in display order.
RETENTION_SCOPES = ("personal", "group", "public")

# Mirrors 'retention_policy_execution_hour' in functions_settings.py. The hour is UTC
# and must be stored as an int: execute_retention_policy hands it straight to
# datetime.replace(hour=...), which raises on a string and stops every run.
RETENTION_EXECUTION_HOUR_DEFAULT = 2
RETENTION_EXECUTION_HOUR_MIN = 0
RETENTION_EXECUTION_HOUR_MAX = 23

# Saving any of these reschedules the next retention run, as the classic form does.
RETENTION_SCHEDULE_KEYS = (
    "enable_retention_policy_personal",
    "enable_retention_policy_group",
    "enable_retention_policy_public",
    "retention_policy_execution_hour",
)

# The schedule and the run and reset actions only mean something while at least one
# workspace type has retention on.
RETENTION_ANY_SCOPE_ENABLED = {
    "any_of": [
        {"key": f"enable_retention_policy_{scope}", "equals": True}
        for scope in RETENTION_SCOPES
    ]
}

# A category is shown as a badge on documents and conversations, so its label is kept
# to badge length. The classic form sets no bound; this matches an external link label.
DOCUMENT_CLASSIFICATION_LABEL_MAX_LENGTH = 80

# Mirrors the 'document_classification_categories' default in functions_settings.py.
DOCUMENT_CLASSIFICATION_DEFAULT_CATEGORIES = [
    {"label": "None", "color": "#808080"},
    {"label": "N/A", "color": "#808080"},
    {"label": "Pending", "color": "#0000FF"},
]


ADMIN_SETTINGS_FIELDS = {
    "branding-section": [
        {
            "key": "app_title",
            "type": "text",
            "label": "Application Title",
            "help": "Shown in the browser tab, the header and the landing page.",
            "default": "Simple Chat",
            "max_length": 120,
        },
        {
            "key": "show_logo",
            "type": "switch",
            "label": "Show Logo",
            "help": "Display the application logo in the header and navigation areas.",
            "default": False,
        },
        {
            "key": "show_app_title_in_navigation",
            "type": "switch",
            "label": "Show Title in Navigation",
            "help": (
                "The title beside the logo in the sidebar and the top bar. Turn it off when "
                "the logo already carries the name."
            ),
            "default": True,
        },
        {
            "key": "show_app_title_on_home_page",
            "type": "switch",
            "label": "Show Title on Home Page",
            "help": (
                "The heading under the logo on the home page. Turn it off when the logo is a "
                "wordmark, so the name is not shown twice."
            ),
            "default": True,
        },
        {
            "key": "show_app_title_on_public_pages",
            "type": "switch",
            "label": "Show Title on Sign-in and Access Pages",
            "help": "The sign-in, terms of use and access restricted pages.",
            "default": True,
        },
        {
            "key": "landing_page_logo_scale_percent",
            "type": "range",
            "label": "Main Page Logo Size",
            "help": (
                "Adjusts the logo on the home page only. Navigation logo size is "
                "unaffected."
            ),
            "default": LOGO_SCALE_DEFAULT_PERCENT,
            "min": LOGO_SCALE_MIN_PERCENT,
            "max": LOGO_SCALE_MAX_PERCENT,
            "step": 10,
            "suffix": "%",
            "depends_on": {"key": "show_logo", "equals": True},
        },
        {
            "key": "custom_logo_base64",
            "type": "image",
            "label": "Custom Logo (Light Mode)",
            "help": (
                "Stored at up to 500px tall so the home page can enlarge it without "
                "keeping an oversized asset in settings."
            ),
            "upload_target": "logo",
            "accept": ".png,.jpg,.jpeg",
            "version_key": "logo_version",
        },
        {
            "key": "custom_logo_dark_base64",
            "type": "image",
            "label": "Custom Logo (Dark Mode)",
            "help": "Falls back to the light mode logo when no dark variant is uploaded.",
            "upload_target": "logo_dark",
            "accept": ".png,.jpg,.jpeg",
            "version_key": "logo_dark_version",
        },
        {
            "key": "custom_favicon_base64",
            "type": "image",
            "label": "Custom Favicon",
            "help": "Converted to a 32x32 ICO. Upload a square image for best results.",
            "upload_target": "favicon",
            "accept": ".png,.jpg,.jpeg,.ico",
            "version_key": "favicon_version",
        },
    ],
    "home-page-text-section": [
        {
            "key": "landing_page_content_width",
            "type": "select",
            "label": "Content Width",
            "help": (
                "How wide the home page text may grow. The logo and the Start chatting "
                "button stay centered."
            ),
            "default": "standard",
            "options": [
                {"value": "narrow", "label": "Narrow (640 px)"},
                {"value": "standard", "label": "Standard (768 px)"},
                {"value": "wide", "label": "Wide (1040 px)"},
                {"value": "full", "label": "Full width"},
            ],
        },
        {
            "key": "landing_page_alignment",
            "type": "select",
            "label": "Default Alignment",
            "help": (
                "Used for any text outside an alignment block. Wrap lines in :::center and ::: "
                "(or :::left, :::right) to align them on their own."
            ),
            "default": "left",
            "options": [
                {"value": "left", "label": "Left"},
                {"value": "center", "label": "Center"},
                {"value": "right", "label": "Right"},
            ],
        },
        {
            "key": "enable_landing_page_editor",
            "type": "switch",
            "label": "Enable Markdown Editor",
            "help": (
                "When off, the landing page text is shown as a read-only preview "
                "instead of an editable field."
            ),
            "default": False,
        },
        {
            "key": "landing_page_text",
            "type": "textarea",
            "label": "Landing Page Text",
            "help": (
                "Markdown is supported, including tables. Use the toolbar to align a block "
                "or lay passages out in columns."
            ),
            "default": "",
            "rows": 12,
            "markdown": True,
            "layout_blocks": True,
            "max_length": 20000,
            "depends_on": {"key": "enable_landing_page_editor", "equals": True},
        },
    ],
    "appearance-section": [
        {
            "key": "ui_mode_policy",
            "type": "select",
            "label": "Available interfaces",
            "help": "Applies to everyone, including admins. When both are available, users can switch from their account menu.",
            "default": "both",
            "options": [
                {"value": "both", "label": "Classic and modern"},
                {"value": "modern", "label": "Modern only"},
                {"value": "classic", "label": "Classic only"},
            ],
        },
        {
            "key": "ui_default_mode",
            "type": "select",
            "label": "Default interface",
            "help": "Used when both interfaces are available and the user has not chosen one. A missing modern bundle temporarily falls back to classic.",
            "default": "modern",
            "options": [
                {"value": "modern", "label": "Modern"},
                {"value": "classic", "label": "Classic"},
            ],
        },
        {
            "key": "enable_dark_mode_default",
            "type": "switch",
            "label": "Enable Dark Mode by Default",
            "help": "Users can still switch themes individually.",
            "default": False,
        },
        {
            "key": "enable_left_nav_default",
            "type": "switch",
            "label": "Enable Left Nav by Default",
            "help": "Users can still toggle the sidebar individually.",
            "default": True,
        },
        {
            # Saved through the settings PATCH and validated by
            # _COMPONENT_VALUE_VALIDATORS. None means the SimpleChat default colors.
            "key": "v2_color_scheme",
            "type": "component",
            "component": "color-scheme-editor",
            "label": "Color scheme",
            "help": "The colors everyone sees in light mode and dark mode in the modern interface. Changes show in the preview before you save.",
            "default": None,
        },
        {
            "key": "allow_user_custom_color_modes",
            "type": "switch",
            "label": "Let users create a custom color mode",
            "help": "On by default. When off, users choose only Light, Dark, or Match system.",
            "default": True,
        },
        {
            "key": "allow_user_theme_cards",
            "type": "switch",
            "label": "Allow Theme Card sharing and import",
            "help": "Users can download their color mode as a Theme Card image and import cards others share. Every card is checked before it is applied, and edited cards are rejected.",
            "default": True,
            "depends_on": {"key": "allow_user_custom_color_modes", "equals": True},
        },
        {
            "key": "require_readable_custom_colors",
            "type": "switch",
            "label": "Require readable contrast (WCAG AA)",
            "help": "A custom color mode can't be saved if its text falls below 4.5:1 against its background.",
            "default": True,
            "depends_on": {"key": "allow_user_custom_color_modes", "equals": True},
        },
        {
            # Read by useColorSchemeRuntime from the V2 bootstrap settings and applied to every
            # glass surface by theme.css; glassOpacity.ts maps the value.
            "key": "v2_glass_opacity_percent",
            "type": "range",
            "label": "Glass opacity",
            "help": (
                "How solid panels look in the modern interface, for everyone and in every "
                "color mode. 50% is the standard frosted glass and 100% is fully solid; lower "
                "values let more of the background show through. Dialogs and menus never "
                "get clearer than standard."
            ),
            "default": GLASS_OPACITY_DEFAULT_PERCENT,
            "min": GLASS_OPACITY_MIN_PERCENT,
            "max": GLASS_OPACITY_MAX_PERCENT,
            "step": 5,
            "suffix": "%",
        },
        {
            "type": "component",
            "component": "glass-opacity-preview",
            "label": "Glass opacity preview",
        },
    ],
    "classification-banner-section": [
        {
            "key": "classification_banner_enabled",
            "type": "switch",
            "label": "Enable Classification Banner",
            "help": "Shows a data sensitivity banner at the top of every page.",
            "default": False,
        },
        {
            "key": "classification_banner_text",
            "type": "text",
            "label": "Banner Text",
            "default": "",
            "max_length": 200,
            "depends_on": {"key": "classification_banner_enabled", "equals": True},
        },
        {
            "key": "classification_banner_color",
            "type": "color",
            "label": "Banner Color",
            "default": CLASSIFICATION_BANNER_DEFAULT_COLOR,
            "depends_on": {"key": "classification_banner_enabled", "equals": True},
        },
        {
            "key": "classification_banner_text_color",
            "type": "color",
            "label": "Banner Text Color",
            "default": CLASSIFICATION_BANNER_DEFAULT_TEXT_COLOR,
            "depends_on": {"key": "classification_banner_enabled", "equals": True},
        },
        {
            "type": "component",
            "component": "classification-banner-preview",
            "label": "Preview",
            "depends_on": {"key": "classification_banner_enabled", "equals": True},
        },
    ],
    "ai-notice-section": [
        {
            "key": "enable_ai_notice",
            "type": "switch",
            "label": "Show a custom AI notice below the chat input",
            "help": (
                "Displays an administrator-provided reminder directly below the chat "
                "composer."
            ),
            "default": False,
        },
        {
            "key": "ai_notice_message",
            "type": "textarea",
            "label": "Notice Text",
            "help": "Plain text only. Line breaks are preserved.",
            "default": "",
            "rows": 3,
            "max_length": AI_NOTICE_MAX_MESSAGE_LENGTH,
            "placeholder": (
                "AI-generated responses may contain errors. Review important "
                "information before relying on it."
            ),
            "depends_on": {"key": "enable_ai_notice", "equals": True},
        },
        {
            "key": "ai_notice_frequency",
            "type": "select",
            "label": "Display Behavior",
            "help": (
                "Changing the notice text or display behavior creates a new message "
                "version and shows it again."
            ),
            "default": "non_dismissible",
            "options": [
                {"value": "non_dismissible", "label": "Always visible; users cannot dismiss it"},
                {"value": "every_session", "label": "Dismissible once per session"},
                {"value": "daily", "label": "Dismissible once per day"},
                {"value": "once", "label": "Dismissible once per message version"},
            ],
            "depends_on": {"key": "enable_ai_notice", "equals": True},
        },
    ],
    "terms-of-use-section": [
        {
            "key": "enable_terms_of_use",
            "type": "switch",
            "label": "Require terms of use",
            "help": (
                "Users must accept before reaching authenticated pages or APIs. "
                "Passive sign-in flows are gated immediately after the session is "
                "created."
            ),
            "default": False,
        },
        {
            "key": "terms_of_use_title",
            "type": "text",
            "label": "Popup Title",
            "default": "Terms of Use",
            "max_length": TERMS_OF_USE_MAX_TITLE_LENGTH,
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
        {
            "key": "terms_of_use_frequency",
            "type": "select",
            "label": "Show Frequency",
            "help": (
                "Changing the title, message or frequency creates a new terms version "
                "that users must accept again."
            ),
            "default": "once",
            "options": [
                {"value": "every_session", "label": "At the start of every session"},
                {"value": "daily", "label": "Once per day"},
                {"value": "once", "label": "Just once per terms version"},
            ],
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
        {
            "key": "terms_of_use_message",
            "type": "textarea",
            "label": "Terms of Use Message",
            "help": "Plain text is shown to users with line breaks preserved.",
            "default": "",
            "rows": 7,
            "max_length": TERMS_OF_USE_MAX_MESSAGE_LENGTH,
            "placeholder": (
                "Enter the terms, notice, or rules of behavior users must accept "
                "before using the application."
            ),
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
        {
            "key": "terms_of_use_decline_redirect_url",
            "type": "text",
            "label": "Cancel Redirect URL",
            "help": (
                "A local path such as / or an HTTPS URL. Signed-in users are locally "
                "logged out before this redirect."
            ),
            "default": TERMS_OF_USE_DEFAULT_REDIRECT,
            "max_length": 2000,
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
        {
            "key": "terms_of_use_accept_button_text",
            "type": "text",
            "label": "Accept Button Text",
            "default": "Accept and continue",
            "max_length": TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH,
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
        {
            "key": "terms_of_use_decline_button_text",
            "type": "text",
            "label": "Cancel Button Text",
            "default": "Cancel",
            "max_length": TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH,
            "depends_on": {"key": "enable_terms_of_use", "equals": True},
        },
    ],
    "user-agreement-section": [
        {
            "key": "enable_user_agreement",
            "type": "switch",
            "label": "Enable User Agreement",
            "help": (
                "Users must accept the agreement before uploading files in the "
                "selected workspace types."
            ),
            "default": False,
        },
        {
            "key": "user_agreement_apply_to",
            "type": "checkbox_set",
            "label": "Apply to",
            "help": "Select where the user agreement should be shown.",
            "default": [],
            "min_selected": 1,
            "options": [
                {"value": "personal", "label": "Personal Workspaces"},
                {"value": "group", "label": "Group Workspaces"},
                {"value": "public", "label": "Public Workspaces"},
                {"value": "chat", "label": "Chat"},
            ],
            "depends_on": {"key": "enable_user_agreement", "equals": True},
        },
        {
            "key": "user_agreement_text",
            "type": "textarea",
            "label": "Agreement Text",
            "help": "Markdown is supported.",
            "default": "",
            "rows": 6,
            "markdown": True,
            "max_length": 10000,
            "word_limit": USER_AGREEMENT_WORD_LIMIT,
            "placeholder": (
                "Enter the agreement text that users must accept before uploading "
                "files..."
            ),
            "depends_on": {"key": "enable_user_agreement", "equals": True},
        },
        {
            "key": "enable_user_agreement_daily",
            "type": "switch",
            "label": "Allow users to accept once per day",
            "help": (
                "Users accept once per day instead of every time they upload files."
            ),
            "default": False,
            "depends_on": {"key": "enable_user_agreement", "equals": True},
        },
        {
            "type": "component",
            "component": "user-agreement-preview",
            "label": "Test Preview",
            "depends_on": {"key": "enable_user_agreement", "equals": True},
        },
    ],
    "custom-pages-section": [
        {
            "key": "enable_custom_pages",
            "type": "switch",
            "label": "Enable Custom Pages",
            "help": (
                "Serves trusted pages deployed under custom_pages at /custom. When "
                "off, /custom returns Not Found before any custom metadata, file or "
                "Python extension is loaded."
            ),
            "default": False,
            # Enabling only takes full effect after an App Service restart, so the
            # V2 surface must collect the same acknowledgement the V1 form does.
            "requires_acknowledgement": {
                "key": "custom_pages_restart_acknowledged",
                "when": "enabled",
                "title": "Custom Pages requires a restart",
                "message": (
                    "Custom Pages is not fully enabled until the App Service is "
                    "restarted. Python-backed pages register their routes at startup."
                ),
            },
        },
        {
            "key": "custom_pages_menu_name",
            "type": "text",
            "label": "Menu Name",
            "help": "Shown when custom pages are grouped into a menu.",
            "default": "Custom Pages",
            "max_length": 60,
            "fallback_when_empty": True,
            "depends_on": {"key": "enable_custom_pages", "equals": True},
        },
        {
            "key": "custom_pages_force_menu",
            "type": "switch",
            "label": "Force Menu Display",
            "help": (
                "When off, 1-2 pages appear as top-level nav items and 3 or more "
                "become a menu."
            ),
            "default": False,
            "depends_on": {"key": "enable_custom_pages", "equals": True},
        },
        {
            "type": "component",
            "component": "custom-pages-table",
            "label": "Static Page Metadata",
            "help": (
                "Metadata contracts for pages built from files in custom_pages/html, "
                "css, js, assets and json."
            ),
            "depends_on": {"key": "enable_custom_pages", "equals": True},
        },
    ],
    "external-links-section": [
        {
            "key": "enable_external_links",
            "type": "switch",
            "label": "Enable External Links in Navigation",
            "help": "Adds administrator-approved links to the navigation bar.",
            "default": False,
        },
        {
            "key": "external_links_menu_name",
            "type": "text",
            "label": "Menu Name",
            "help": "Appears in the navigation bar as the menu title.",
            "default": "External Links",
            "max_length": 60,
            "fallback_when_empty": True,
            "depends_on": {"key": "enable_external_links", "equals": True},
        },
        {
            "key": "external_links_force_menu",
            "type": "switch",
            "label": "Force Menu Display",
            "help": (
                "When off, 1-2 links appear as top-level nav items and 3 or more "
                "become a dropdown."
            ),
            "default": False,
            "depends_on": {"key": "enable_external_links", "equals": True},
        },
        {
            "key": "external_links",
            "type": "link_list",
            "label": "External Links",
            "help": "Links open in a new tab. Only http and https addresses are allowed.",
            "default": [],
            "item_fields": [
                {"key": "label", "type": "text", "label": "Label", "max_length": 80},
                {"key": "url", "type": "text", "label": "URL", "max_length": 2000},
            ],
            "depends_on": {"key": "enable_external_links", "equals": True},
        },
    ],
    # ------------------------------------------------------------------
    # Chat group. Sections and order follow admin_settings_nav.py; wording
    # follows the V1 panes (chat-experience, feedback-alerts, citation) so both
    # interfaces describe the same setting the same way.
    # ------------------------------------------------------------------
    "processing-thoughts-section": [
        {
            "key": "enable_thoughts",
            "type": "switch",
            "label": "Enable Processing Thoughts",
            "help": (
                "Shows the steps taken while answering -- document searches, web "
                "searches, agent calls -- as they happen, and stores them so a "
                "message can be reviewed afterwards."
            ),
            "default": True,
        },
    ],
    # The sections below are not part of the Appearance group. They are described
    # here because the V2 surface's `enable_*` fallback was filing their toggles
    # under Appearance: it matches a key to a section by shared leading word
    # stems and takes the first section that scores at all. Declaring a key is
    # what takes it out of that scan, so these are declared rather than guessed
    # at. Health Check had the same problem -- `enable_external_healthcheck`
    # matched "external" in External Links -- and so did Application Insights,
    # whose global logging switch the scan filed under Debug Logging on the word
    # "logging". Both are now declared with the rest of the Operations group
    # below, beside the mixed-source telemetry switch that reports to the same
    # place. Wording is taken from the V1 panes so both interfaces say the same
    # thing.
    # ------------------------------------------------------------------
    # Help group. Sections follow admin_settings_nav.py. The Support Menu
    # fields mirror the V1 support-menu pane. Send Feedback and the
    # User-Facing Latest Features choices are bespoke components, because
    # what they hold is a utility form and a release catalogue rather than
    # scalar settings. Admin Latest Features declares no navigation sections
    # at all; the V2 page renders it from the catalogue, as V1 does.
    # ------------------------------------------------------------------
    "support-menu-section": [
        {
            "key": "enable_support_menu",
            "type": "switch",
            "label": "Enable Support Menu for End Users",
            "help": (
                "Signed-in users with the User role get a Support menu in navigation, "
                "leading to destinations such as Send Feedback and Latest Features."
            ),
            "default": False,
        },
        {
            "key": "support_menu_name",
            "type": "text",
            "label": "Menu Name",
            "help": "Appears in user navigation as the Support menu title.",
            "default": "Support",
            "placeholder": "Support",
            "max_length": SUPPORT_MENU_NAME_MAX_LENGTH,
            "fallback_when_empty": True,
            "depends_on": {"key": "enable_support_menu", "equals": True},
        },
        {
            "key": "enable_support_send_feedback",
            "type": "switch",
            "label": "Enable Send Feedback Destination",
            "help": (
                "Users can prepare bug reports and feature requests as email drafts "
                "addressed to your own support mailbox."
            ),
            "default": True,
            "depends_on": {"key": "enable_support_menu", "equals": True},
        },
        {
            "key": "support_feedback_recipient_email",
            "type": "text",
            "input_type": "email",
            "label": "Support Recipient Email",
            "help": (
                "User Send Feedback drafts are addressed to this internal mailbox. "
                "Users do not see Send Feedback until it is set."
            ),
            "default": "",
            "placeholder": "support@contoso.com",
            "max_length": SUPPORT_FEEDBACK_RECIPIENT_MAX_LENGTH,
            # Marks the section as needing configuration while Send Feedback is on
            # and nothing is set, instead of switching the destination off on save
            # the way the server-rendered form does.
            "required": True,
            "depends_on": [
                {"key": "enable_support_menu", "equals": True},
                {"key": "enable_support_send_feedback", "equals": True},
            ],
        },
        {
            "key": "enable_support_latest_features",
            "type": "switch",
            "label": "Enable Latest Features Destination",
            "help": "Publishes a user-facing Latest Features page from the Support menu.",
            "default": True,
            "depends_on": {"key": "enable_support_menu", "equals": True},
            "related_section": {
                "section_id": "user-facing-latest-features-section",
                "label": "User-Facing Latest Features",
            },
        },
    ],
    # Send Feedback is a utility rather than a setting: it prepares an email to the
    # SimpleChat product team through /api/admin/settings/send_feedback_email, the
    # endpoint the server-rendered tab posts to. Nothing here is saved with the page.
    "send-feedback-overview-card": [
        {
            "type": "component",
            "component": "send-feedback-overview",
            "label": "Send Feedback to the SimpleChat Team",
            "help": (
                "Report a bug or request a feature directly to the SimpleChat product "
                "team. Each submission is recorded in the activity log, then a "
                "text-only email draft opens in your mail app."
            ),
        },
    ],
    "send-feedback-bug-card": [
        {
            "type": "component",
            "component": "send-feedback-bug-report",
            "label": "Report a Bug",
            "help": "Something isn't working as expected.",
        },
    ],
    "send-feedback-feature-card": [
        {
            "type": "component",
            "component": "send-feedback-feature-request",
            "label": "Request a Feature",
            "help": "Suggest an improvement or new capability.",
        },
    ],
    "user-facing-latest-features-section": [
        {
            # Reads the Support menu and destination switches, which live in another
            # section, so it says plainly whether anything here is reaching users.
            "type": "component",
            "component": "support-latest-features-publication",
            "label": "Publication",
            "help": "Whether users can reach these announcements right now.",
        },
        {
            "key": "enable_support_latest_feature_documentation_links",
            "type": "switch",
            "label": "Show Simple Chat Documentation Guide Links",
            "help": (
                "User-facing Latest Features cards show public documentation guide "
                "buttons in addition to the direct in-app shortcuts."
            ),
            "default": False,
            # Deliberately ungated. V1 hides this while the destination is off; V2
            # lets the cards be prepared before they are published, and the
            # publication notice above says when nothing is reaching users yet.
        },
        {
            # Writes the whole visibility map into the draft. The map is checked and
            # merged over the stored one on save, so a partial payload can never
            # re-share an announcement that was hidden.
            "type": "component",
            "component": "support-latest-features-visibility",
            "key": "support_latest_features_visibility",
            "label": "Announcements Shared with Users",
            "help": (
                "Choose which release highlights appear on the user Latest Features "
                "page. Two archive items, Deployment and Redis, start hidden because "
                "they are mainly admin-facing rollout and infrastructure topics."
            ),
        },
    ],
    "personal-workspaces-section": [
        {
            "key": "enable_user_workspace",
            "type": "switch",
            "label": "Enable Personal Workspaces",
            "help": (
                "Users can create and manage their own private workspace for document "
                "storage, knowledge bases and personal AI interactions."
            ),
            "default": True,
        },
    ],
    "model-catalog-section": [
        {
            "type": "component",
            "component": "model-catalog-manager",
            "label": "Model Catalog",
            "help": "Reusable capability profiles, custom models, and organization-wide routing preferences. Profiles do not contain endpoint credentials.",
        },
    ],
    "multi-endpoint-configuration": [
        {
            "key": "enable_multi_model_endpoints",
            "type": "switch",
            "label": "Use AI Connections for chat",
            "help": (
                "Routes chat through the connections listed below, so several Azure "
                "OpenAI or Foundry resources can serve models at once. When off, chat "
                "uses the single classic endpoint instead. Images and embeddings use AI Connections "
                "independently of this switch. Switching this on cannot be undone, "
                "and carries the classic chat endpoint into AI Connections."
            ),
            "default": False,
        },
        {
            "type": "component",
            "component": "model-connections-manager",
            "label": "AI Connections",
            "help": (
                "Each connection is one Azure OpenAI or Foundry resource, or a custom "
                "OpenAI-compatible embedding API: where it is, "
                "how SimpleChat authenticates to it, and which of its deployed models "
                "may be used."
            ),
        },
        {
            "key": "model_endpoint_identity_header_enabled",
            "type": "switch",
            "label": "Send an identity header with model requests",
            "help": (
                "Adds a header identifying the signed-in user to every model request. "
                "Gateways in front of a model endpoint use it to attribute usage or "
                "apply per-user quotas, which they otherwise cannot do because the "
                "request arrives under SimpleChat's own credentials."
            ),
            "default": False,
        },
        {
            "key": "model_endpoint_identity_header_name",
            "type": "text",
            "label": "Header name",
            "help": (
                "Rejected if it collides with a header the model call already sets, "
                "such as authorization or api-key."
            ),
            "default": DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME,
            "max_length": 128,
            "fallback_when_empty": True,
            "depends_on": {"key": "model_endpoint_identity_header_enabled", "equals": True},
        },
        {
            "key": "model_endpoint_identity_header_value_type",
            "type": "select",
            "label": "Identity sent in the header",
            "help": (
                "The value is hashed before it is sent, so a gateway never sees the identity "
                "itself. Object id is stable when a user is renamed. The tenant variants "
                "qualify the value for a multi-tenant gateway."
            ),
            "default": DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_VALUE_TYPE,
            "options": [
                {"value": "user_oid_tenant_id", "label": "Object id and tenant id"},
                {"value": "user_oid", "label": "Object id"},
                {"value": "user_upn_tenant_id", "label": "User principal name and tenant id"},
                {"value": "user_upn", "label": "User principal name"},
            ],
            "depends_on": {"key": "model_endpoint_identity_header_enabled", "equals": True},
        },
    ],
    # The first Knowledge section described, and the reference for the rest.
    "azure-ai-search-section": [
        {
            "key": "enable_ai_search_apim",
            "type": "switch",
            "label": "Route through API Management",
            "help": (
                "Send Azure AI Search requests through API Management for centralized "
                "monitoring and control instead of reaching the service directly."
            ),
            "default": False,
            "group": {
                "id": "connection",
                "label": "Connection",
                "variant": "connection",
                "help": (
                    "Where the application sends search requests, and how it "
                    "authenticates to them."
                ),
            },
        },
        {
            "key": "azure_ai_search_endpoint",
            "type": "text",
            "label": "Search Endpoint",
            "help": "For example https://your-service.search.windows.net.",
            "default": "",
            "required": True,
            "placeholder": "https://your-service.search.windows.net",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_ai_search_apim", "equals": False},
        },
        {
            "key": "azure_ai_search_authentication_type",
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "Managed identity avoids storing a key, and requires the app identity to "
                "hold a Search Index Data Contributor role on the service."
            ),
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_ai_search_apim", "equals": False},
        },
        {
            "key": "azure_ai_search_key",
            "type": "secret",
            "default": "",
            "label": "Search Key",
            "help": "An admin key for the search service.",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_ai_search_apim", "equals": False},
                    {"key": "azure_ai_search_authentication_type", "equals": "key"},
                ]
            },
        },
        {
            "key": "azure_apim_ai_search_endpoint",
            "type": "text",
            "label": "API Management Endpoint",
            "help": "The API Management URL that fronts Azure AI Search.",
            "default": "",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_ai_search_apim", "equals": True},
        },
        {
            "key": "azure_apim_ai_search_subscription_key",
            "type": "secret",
            "default": "",
            "label": "API Management Subscription Key",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_ai_search_apim", "equals": True},
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test search connection",
            "help": (
                "Runs against the values above, so a connection can be checked before it "
                "is saved."
            ),
            "test_type": "azure_ai_search",
            "test_payload": {
                "enable_apim": {"key": "enable_ai_search_apim"},
                "direct.endpoint": {
                    "key": "azure_ai_search_endpoint",
                    "when": {"key": "enable_ai_search_apim", "equals": False},
                },
                "direct.auth_type": {
                    "key": "azure_ai_search_authentication_type",
                    "when": {"key": "enable_ai_search_apim", "equals": False},
                },
                "direct.key": {
                    "key": "azure_ai_search_key",
                    "when": {"key": "enable_ai_search_apim", "equals": False},
                },
                "apim.endpoint": {
                    "key": "azure_apim_ai_search_endpoint",
                    "when": {"key": "enable_ai_search_apim", "equals": True},
                },
                "apim.subscription_key": {
                    "key": "azure_apim_ai_search_subscription_key",
                    "when": {"key": "enable_ai_search_apim", "equals": True},
                },
            },
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        # Declared here because the fallback scan matched "search" and filed the
        # switch under Web Search, which reaches the public internet. This cache sits
        # in front of the workspace indexes configured above.
        {
            "key": "enable_search_result_caching",
            "type": "switch",
            "label": "Cache workspace search results",
            "help": (
                "Reuses the results of a recent identical search, so a repeated question "
                "returns faster, cites the same sources, and skips the query embedding and "
                "the semantic-ranked Azure AI Search queries. Results are reused only while "
                "the query, scope, filters, embedding model and the documents in scope, "
                "including their versions, still match, and they are re-checked against the "
                "requesting user's access before they are returned. Leave it on; turn it off "
                "only to make every search run fresh while you troubleshoot relevance."
            ),
            "default": True,
            "group": {
                "id": "search-result-cache",
                "label": "Search result cache",
                "variant": "behavior",
                "help": (
                    "Applies to the workspace document searches behind grounded chat, "
                    "agents and workflows, not to web search. Cached results are kept in "
                    "the search_cache Cosmos DB container, so Redis is not required."
                ),
            },
        },
        {
            "key": "search_cache_ttl_seconds",
            "type": "number",
            "label": "Cache lifetime (seconds)",
            "help": (
                "How long a cached result set can be reused. Adding, deleting, re-sharing "
                "or re-versioning a document forces a fresh search straight away. Other "
                "changes, such as a document that finishes processing after the search ran "
                "or an edit made directly in Azure AI Search, can take up to this long to "
                "appear. 300 seconds (5 minutes) by default."
            ),
            "default": 300,
            "min": 60,
            "max": 3600,
            "group": {
                "id": "search-result-cache",
                "label": "Search result cache",
                "variant": "behavior",
            },
            "depends_on": {"key": "enable_search_result_caching", "equals": True},
        },
    ],
    # ------------------------------------------------------------------
    # Knowledge / Web & Research
    #
    # Web Search reaches outside the tenant, so consent comes before
    # configuration: the Grounding with Bing terms move customer data outside the
    # Azure compliance boundary, and the server-rendered pane gates the toggle on
    # accepting them. The same acknowledgement mechanism Custom Pages uses
    # carries that here.
    #
    # The Foundry connection is stored inside `web_search_agent` rather than as
    # top-level keys, so every field in the connection group declares `paths`.
    # ------------------------------------------------------------------
    "web-search-section": [
        {
            "key": "web_search_provider",
            "type": "select",
            "label": "Web search provider",
            "help": "Web IQ is available in V2 on Azure Public only. Switching providers preserves each connection.",
            "default": "foundry",
            "options": [
                {"value": "foundry", "label": "Foundry · Grounding with Bing"},
                {"value": "web_iq", "label": "Microsoft Web IQ"},
            ],
        },
        {
            "key": "enable_web_search",
            "type": "switch",
            "label": "Enable Web Search",
            "help": (
                "Routes web search queries through the selected provider. Only the "
                "user's current message is sent; conversation history is not, unless "
                "Allow Conversation Context In Web Searches is on under Chat Orchestration."
            ),
            "default": False,
            "role": "capability",
            "requires_acknowledgement": {
                "key": "web_search_consent_accepted",
                "when": "enabled",
                "title": "Web Search Consent Required",
                "message": (
                    "When you use Grounding with Bing Search, your customer data is "
                    "transferred outside of the Azure compliance boundary to the "
                    "Grounding with Bing Search service. Grounding with Bing Search is "
                    "not subject to the same data processing terms (including location "
                    "of processing) and does not have the same compliance standards and "
                    "certifications as the Azure AI Agent Service. It is your "
                    "responsibility to assess whether use of Grounding with Bing Search "
                    "in your agent meets your needs and requirements."
                ),
            },
        },
        {
            "key": "web_search_foundry_endpoint",
            "type": "text",
            "label": "Foundry Project Endpoint",
            "help": (
                "The project endpoint, not the inference endpoint: "
                "https://<foundry-resource>.services.ai.azure.com/api/projects/<project-name>."
            ),
            "default": "",
            "required": True,
            "placeholder": "https://<resource>.services.ai.azure.com/api/projects/<project-name>",
            # Written to both locations because the save handler does, and the
            # runtime still reads the legacy one.
            "paths": [
                "web_search_agent.other_settings.azure_ai_foundry.endpoint",
                "web_search_agent.azure_openai_gpt_endpoint",
            ],
            "group": {
                "id": "connection",
                "label": "Foundry connection",
                "variant": "connection",
            },
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "web_search_foundry_api_version",
            "type": "text",
            "label": "Foundry API Version",
            "default": "",
            "required": True,
            "placeholder": "2025-05-01",
            "paths": [
                "web_search_agent.other_settings.azure_ai_foundry.api_version",
                "web_search_agent.azure_openai_gpt_api_version",
            ],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "web_search_foundry_agent_id",
            "type": "text",
            "label": "Foundry Agent ID",
            "help": "Typically starts with asst_.",
            "default": "",
            "required": True,
            "placeholder": "asst_...",
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.agent_id"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "web_search_foundry_auth_type",
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "The identity must hold Cognitive Services User and AI Developer roles "
                "on the Foundry project."
            ),
            "default": "managed_identity",
            "options": [
                {"value": "managed_identity", "label": "Managed Identity"},
                {"value": "service_principal", "label": "Service Principal"},
            ],
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.authentication_type"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "web_search_foundry_managed_identity_type",
            "type": "select",
            "label": "Managed Identity Type",
            "default": "system_assigned",
            "options": [
                {"value": "system_assigned", "label": "System-assigned (SAMI)"},
                {"value": "user_assigned", "label": "User-assigned (UAMI)"},
            ],
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.managed_identity_type"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "managed_identity"},
                ]
            },
        },
        {
            "key": "web_search_foundry_managed_identity_client_id",
            "type": "text",
            "label": "Managed Identity Client ID",
            "help": "Only needed for a user-assigned managed identity.",
            "default": "",
            "required": True,
            "placeholder": "Client ID for user-assigned managed identity",
            "paths": [
                "web_search_agent.other_settings.azure_ai_foundry.managed_identity_client_id"
            ],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "managed_identity"},
                    {
                        "key": "web_search_foundry_managed_identity_type",
                        "equals": "user_assigned",
                    },
                ]
            },
        },
        {
            "key": "web_search_foundry_tenant_id",
            "type": "text",
            "label": "Tenant ID",
            "default": "",
            "required": True,
            "placeholder": "Entra tenant ID",
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.tenant_id"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "service_principal"},
                ]
            },
        },
        {
            "key": "web_search_foundry_client_id",
            "type": "text",
            "label": "Client ID",
            "default": "",
            "required": True,
            "placeholder": "App registration client ID",
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.client_id"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "service_principal"},
                ]
            },
        },
        {
            "key": "web_search_foundry_client_secret",
            "type": "secret",
            "default": "",
            "label": "Client Secret",
            "help": "A secret value or a Key Vault reference.",
            "required": True,
            "placeholder": "Secret or Key Vault reference",
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.client_secret"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "service_principal"},
                ]
            },
        },
        {
            "key": "web_search_foundry_cloud",
            "type": "select",
            "label": "Cloud",
            "default": "",
            "options": [
                {"value": "", "label": "Azure Public"},
                {"value": "usgov", "label": "Azure Government"},
                {"value": "custom", "label": "Custom"},
            ],
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.cloud"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "service_principal"},
                ]
            },
        },
        {
            "key": "web_search_foundry_authority",
            "type": "text",
            "label": "Authority Endpoint",
            "help": "Only needed for a custom cloud.",
            "default": "",
            "required": True,
            "placeholder": "https://login.microsoftonline.com/",
            "paths": ["web_search_agent.other_settings.azure_ai_foundry.authority"],
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "web_search_foundry_auth_type", "equals": "service_principal"},
                    {"key": "web_search_foundry_cloud", "equals": "custom"},
                ]
            },
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test web search",
            "help": "Runs a search through the configured agent using the values above.",
            "test_type": "web_search",
            "test_payload": {
                "enabled": {"key": "enable_web_search"},
                "consent_accepted": {"value": True},
                "query": {"value": "What is Azure AI Foundry?"},
                "foundry.endpoint": {"key": "web_search_foundry_endpoint"},
                "foundry.api_version": {"key": "web_search_foundry_api_version"},
                "foundry.agent_id": {"key": "web_search_foundry_agent_id"},
                "foundry.authentication_type": {"key": "web_search_foundry_auth_type"},
                "foundry.managed_identity_type": {
                    "key": "web_search_foundry_managed_identity_type",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "managed_identity",
                    },
                },
                "foundry.managed_identity_client_id": {
                    "key": "web_search_foundry_managed_identity_client_id",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "managed_identity",
                    },
                },
                "foundry.tenant_id": {
                    "key": "web_search_foundry_tenant_id",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "service_principal",
                    },
                },
                "foundry.client_id": {
                    "key": "web_search_foundry_client_id",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "service_principal",
                    },
                },
                "foundry.client_secret": {
                    "key": "web_search_foundry_client_secret",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "service_principal",
                    },
                },
                "foundry.cloud": {
                    "key": "web_search_foundry_cloud",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "service_principal",
                    },
                },
                "foundry.authority": {
                    "key": "web_search_foundry_authority",
                    "when": {
                        "key": "web_search_foundry_auth_type",
                        "equals": "service_principal",
                    },
                },
            },
            "group": {"id": "connection", "label": "Foundry connection", "variant": "connection"},
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "enable_web_search_user_notice",
            "type": "switch",
            "label": "Show data notice to users when web search is used",
            "help": (
                "Tells users their message leaves the tenant, which is the only warning "
                "they get before it does."
            ),
            "default": False,
            "group": {
                "id": "notice",
                "label": "User notice",
                "variant": "behavior",
            },
            "depends_on": {"key": "enable_web_search", "equals": True},
        },
        {
            "key": "web_search_user_notice_text",
            "type": "textarea",
            "label": "Notice Text",
            "help": "Shown once per session, the first time a user runs a web search.",
            "default": WEB_SEARCH_USER_NOTICE_DEFAULT_TEXT,
            "notice_level": "info",
            "notice": (
                "What is sent: a web search sends the user's current message. An orchestrated "
                "search can also include details from earlier in the conversation when Allow "
                "Conversation Context In Web Searches is on under Chat Orchestration. Left at "
                "its built-in wording, this notice switches to say so; custom text is shown "
                "as written, so check it still matches."
            ),
            "rows": 3,
            "max_length": 1000,
            "fallback_when_empty": True,
            "group": {"id": "notice", "label": "User notice", "variant": "behavior"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_web_search", "equals": True},
                    {"key": "enable_web_search_user_notice", "equals": True},
                ]
            },
        },
    ],
    # URL Access is genuinely shared policy: chat, workflows and Deep Research all
    # fetch through it, and the allow and block lists below are the same lists
    # Deep Research reads. The role requirement comes first because it decides who
    # can reach the capability at all.
    "url-access-section": [
        {
            "key": "enable_url_access",
            "type": "switch",
            "label": "Enable URL Access for chat and workflows",
            "help": (
                "Lets pasted links be fetched and read. Non-HTTP(S) URLs, credentialed "
                "URLs, literal IPs, localhost, metadata hosts, unsafe redirects and "
                "oversized pages are refused before any fetch is made."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "require_member_of_url_access_user",
            "type": "switch",
            "label": "Require UrlAccessUser App Role",
            "help": (
                "Narrows fetching a URL in chat, and enabling it for a workflow, to "
                "holders of the UrlAccessUser app role. Assign the role in the "
                "Enterprise App before turning this on, or nobody will be able to use "
                "URL Access."
            ),
            "default": False,
            "group": {"id": "access", "label": "Access", "variant": "access"},
        },
        {
            "key": "url_access_max_chat_urls_per_turn",
            "type": "number",
            "label": "Chat URL Limit",
            "help": "Direct URLs read per chat message. Hard limit 100.",
            "default": 10,
            "min": 1,
            "max": 100,
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
            "depends_on": {"key": "enable_url_access", "equals": True},
        },
        {
            "key": "url_access_max_workflow_urls_per_run",
            "type": "number",
            "label": "Workflow URL Limit",
            "help": "Direct URLs read per workflow prompt. Hard limit 500.",
            "default": 50,
            "min": 1,
            "max": 500,
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
            "depends_on": {"key": "enable_url_access", "equals": True},
        },
        {
            "key": "url_access_allowed_domains",
            "type": "string_list",
            "label": "Allowed Domains",
            "help": (
                "Leave empty to allow any public domain that passes the safety checks. "
                "Deep Research reads this same list."
            ),
            "default": [],
            "placeholder": "example.com or *.contoso.com",
            "entry_pattern": r"^[A-Za-z0-9*][A-Za-z0-9*.\-]*$",
            "entry_label": "domain",
            # Stored twice, because Deep Research reads the source_review copy and
            # the save handler writes both.
            "paths": ["url_access_allowed_domains", "source_review_allowed_domains"],
            "group": {"id": "policy", "label": "Domain policy", "variant": "access"},
        },
        {
            "key": "url_access_blocked_domains",
            "type": "string_list",
            "label": "Blocked Domains",
            "help": "Applies to URL Access and to Deep Research source-page review.",
            "default": [],
            "placeholder": "example.org or *.contoso.net",
            "entry_pattern": r"^[A-Za-z0-9*][A-Za-z0-9*.\-]*$",
            "entry_label": "domain",
            "paths": ["url_access_blocked_domains", "source_review_blocked_domains"],
            "group": {"id": "policy", "label": "Domain policy", "variant": "access"},
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test URL policy",
            "help": "Checks a URL against the allow and block lists above before saving.",
            "test_type": "url_access_policy",
            "test_payload": {
                "enabled": {"key": "enable_url_access"},
                "url": {"value": "https://example.com/"},
                "source_review_allow_internal_hosts": {
                    "key": "source_review_allow_internal_hosts"
                },
                "url_access_allowed_domains": {"key": "url_access_allowed_domains"},
                "url_access_blocked_domains": {"key": "url_access_blocked_domains"},
            },
            "group": {"id": "policy", "label": "Domain policy", "variant": "access"},
        },
    ],
    # Deep Research plans bounded searches and inspects pages. Its budgets are
    # what keep it bounded, so they sit together and above the behaviour switches
    # rather than being interleaved with them as they are in the V1 pane.
    #
    # Direct pasted URLs are governed by URL Access, not here, and the allow and
    # block lists are shared with it.
    "source-review-section": [
        {
            "key": "enable_source_review",
            "type": "switch",
            "label": "Enable Deep Research for chat",
            "help": (
                "Plans bounded web searches, inspects source pages, and keeps a research "
                "ledger. Runs only when a user selects it for a message."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "require_member_of_deep_research_user",
            "type": "switch",
            "label": "Require DeepResearchUser App Role",
            "help": (
                "Narrows Deep Research to holders of the DeepResearchUser app role. "
                "Worth using where the multi-step runs it performs are expensive enough "
                "to want a named audience. Assign the role in the Enterprise App before "
                "turning this on, or nobody will be able to use Deep Research."
            ),
            "default": False,
            "group": {"id": "access", "label": "Access", "variant": "access"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_allow_internal_hosts",
            "type": "switch",
            "label": "Allow internal network hostnames",
            "help": (
                "Permits DNS hostnames that resolve to private addresses. Literal IP "
                "targets, localhost, metadata hosts, link-local and reserved addresses "
                "stay blocked regardless."
            ),
            "default": False,
            "group": {"id": "access", "label": "Access", "variant": "access"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_max_pages_per_turn",
            "type": "number",
            "label": "Max Pages per Turn",
            "help": "Hard limit 10.",
            "default": 10,
            "min": 1,
            "max": 10,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_max_seed_pages_per_turn",
            "type": "number",
            "label": "Max Seed Pages per Turn",
            "help": (
                "Caps initial search-result and direct URL pages so budget is left for "
                "the pages they link to."
            ),
            "default": 10,
            "min": 1,
            "max": 10,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "deep_research_max_user_urls_per_turn",
            "type": "number",
            "label": "Max User URLs per Turn",
            "help": "Direct URLs past this cap are recorded as omitted in the ledger.",
            "default": 100,
            "min": 1,
            "max": 100,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "deep_research_max_search_queries_per_turn",
            "type": "number",
            "label": "Max Search Queries per Turn",
            "help": "Includes the original current-message query.",
            "default": 8,
            "min": 1,
            "max": 8,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_timeout_seconds",
            "type": "number",
            "label": "Timeout per Turn",
            "help": "Hard limit 30 seconds.",
            "default": 30,
            "min": 3,
            "max": 30,
            "suffix": "s",
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_max_redirects",
            "type": "number",
            "label": "Max Redirects",
            "help": "Every redirect target is revalidated against the URL policy.",
            "default": 5,
            "min": 0,
            "max": 5,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_max_bytes_per_page_mb",
            "type": "number",
            "label": "Max MB per Page",
            "help": "Hard limit 5 MB.",
            "default": 5,
            "min": 1,
            "max": 5,
            "suffix": " MB",
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_max_depth",
            "type": "number",
            "label": "Source Traversal Depth",
            "help": "Depth 2 follows selected links from seed and child pages.",
            "default": 2,
            "min": 0,
            "max": 2,
            "group": {"id": "budgets", "label": "Budgets", "variant": "limits"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "enable_deep_source_review",
            "type": "switch",
            "label": "Inspect linked source pages",
            "help": (
                "Follows only scored, policy-approved links, within the page and depth "
                "budgets above."
            ),
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "deep_research_enable_query_planning",
            "type": "switch",
            "label": "Plan multiple web search queries",
            "help": (
                "The selected chat model proposes bounded query variants, drawn from the "
                "current message only, before any page is reviewed."
            ),
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "deep_research_enable_ledger_artifact",
            "type": "switch",
            "label": "Save research ledger artifacts",
            "help": (
                "Writes a Markdown artifact recording search queries, reviewed sources, "
                "skipped URLs and coverage, so a result can be audited afterwards."
            ),
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_enable_llm_planning",
            "type": "switch",
            "label": "Use model-assisted source link planning",
            "help": (
                "Lets the selected chat model rank candidate links a page exposes before "
                "the server fetches any of them."
            ),
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_respect_robots_txt",
            "type": "switch",
            "label": "Respect robots.txt",
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_audit_logging",
            "type": "switch",
            "label": "Log Deep Research activity",
            "default": True,
            "group": {"id": "behavior", "label": "Research behaviour", "variant": "behavior"},
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_allow_js_rendering",
            "type": "switch",
            "label": "Allow JavaScript rendering fallback",
            "help": "Requires a verified Playwright browser runtime on the app host.",
            "default": True,
            "group": {
                "id": "rendering",
                "label": "JavaScript rendering",
                "variant": "advanced",
            },
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            # V1 disables the switch above and explains why in loose markup beneath
            # it. Declaring the readout keeps the reason next to the control and
            # makes it searchable, rather than leaving an option that looks broken.
            "type": "status",
            "label": "Browser runtime",
            "status_source": "source_review_js_runtime",
            "help": (
                "Without the Playwright Chromium runtime, pages that build their content "
                "in the browser are read as empty."
            ),
            "group": {
                "id": "rendering",
                "label": "JavaScript rendering",
                "variant": "advanced",
            },
            "depends_on": {"key": "enable_source_review", "equals": True},
        },
        {
            "key": "source_review_js_load_more_clicks",
            "type": "number",
            "label": "Rendered Load More Clicks",
            "help": (
                "How many visible Load More controls Deep Research may click while "
                "rendering a page."
            ),
            "default": 12,
            "min": 0,
            "max": 12,
            "group": {
                "id": "rendering",
                "label": "JavaScript rendering",
                "variant": "advanced",
            },
            "depends_on": {
                "all_of": [
                    {"key": "enable_source_review", "equals": True},
                    {"key": "source_review_allow_js_rendering", "equals": True},
                ]
            },
        },
    ],
    # ------------------------------------------------------------------
    # Knowledge / Document Extraction
    #
    # Reordered relative to the server-rendered pane, which is the point of
    # describing it. There, "Enable Enhanced extraction" is the first control and
    # the Document Intelligence endpoint and key are the last, several hundred
    # lines below, after the extraction mode, formula extraction, Content
    # Understanding and Office image options. An administrator turns a feature on
    # and then scrolls past everything that depends on the connection before
    # reaching the connection itself.
    #
    # Here Document Intelligence is the connection and nothing else. It is needed
    # whatever else is configured -- Standard extraction is its Read model, and
    # Enhanced falls back to its Layout model -- so it comes first, and the
    # settings that only matter once Enhanced extraction is on live in the
    # section after it.
    # ------------------------------------------------------------------
    "document-intelligence-section": [
        {
            "key": "enable_document_intelligence_apim",
            "type": "switch",
            "label": "Route through API Management",
            "help": (
                "Send Document Intelligence requests through API Management for "
                "centralized monitoring and control instead of reaching the service "
                "directly."
            ),
            "default": False,
            "group": {
                "id": "connection",
                "label": "Connection",
                "variant": "connection",
                "help": (
                    "Document Intelligence reads PDFs and images. Standard extraction "
                    "is its Read model and Enhanced extraction falls back to its Layout "
                    "model, so nothing else in this tab works until it is reachable."
                ),
            },
        },
        {
            "key": "azure_document_intelligence_endpoint",
            "type": "text",
            "label": "Document Intelligence Endpoint",
            "default": "",
            "required": True,
            "placeholder": "https://your-resource.cognitiveservices.azure.com/",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_document_intelligence_apim", "equals": False},
        },
        {
            "key": "azure_document_intelligence_authentication_type",
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "Managed identity requires the app identity to hold Cognitive Services "
                "User on the resource."
            ),
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_document_intelligence_apim", "equals": False},
        },
        {
            "key": "azure_document_intelligence_key",
            "type": "secret",
            "default": "",
            "label": "Document Intelligence Key",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "enable_document_intelligence_apim", "equals": False},
                    {"key": "azure_document_intelligence_authentication_type", "equals": "key"},
                ]
            },
        },
        {
            "key": "azure_apim_document_intelligence_endpoint",
            "type": "text",
            "label": "API Management Endpoint",
            "default": "",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_document_intelligence_apim", "equals": True},
        },
        {
            "key": "azure_apim_document_intelligence_subscription_key",
            "type": "secret",
            "default": "",
            "label": "API Management Subscription Key",
            "required": True,
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
            "depends_on": {"key": "enable_document_intelligence_apim", "equals": True},
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test Document Intelligence connection",
            "help": "Analyses a small sample document using the values above.",
            "test_type": "azure_doc_intelligence",
            "test_payload": {
                "enable_apim": {"key": "enable_document_intelligence_apim"},
                # With Enhanced extraction off every document uses Standard,
                # whatever mode is stored, so the test exercises Read too.
                "document_intelligence_pdf_image_extraction_mode": {
                    "key": "document_intelligence_pdf_image_extraction_mode",
                    "when": {"key": "enable_enhanced_extraction", "equals": True},
                },
                "document_intelligence_auto_sample_pages": {
                    "key": "document_intelligence_auto_sample_pages",
                    "when": {"key": "enable_enhanced_extraction", "equals": True},
                },
                "direct.endpoint": {
                    "key": "azure_document_intelligence_endpoint",
                    "when": {"key": "enable_document_intelligence_apim", "equals": False},
                },
                "direct.auth_type": {
                    "key": "azure_document_intelligence_authentication_type",
                    "when": {"key": "enable_document_intelligence_apim", "equals": False},
                },
                "direct.key": {
                    "key": "azure_document_intelligence_key",
                    "when": {"key": "enable_document_intelligence_apim", "equals": False},
                },
                "apim.endpoint": {
                    "key": "azure_apim_document_intelligence_endpoint",
                    "when": {"key": "enable_document_intelligence_apim", "equals": True},
                },
                "apim.subscription_key": {
                    "key": "azure_apim_document_intelligence_subscription_key",
                    "when": {"key": "enable_document_intelligence_apim", "equals": True},
                },
            },
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
    ],
    # ------------------------------------------------------------------
    # Knowledge / Document Extraction / Enhanced Extraction
    #
    # One card for the capability and everything it governs. Enhanced extraction
    # used to be a switch inside the collapsed Extraction group of Document
    # Intelligence, while Content Understanding -- the engine behind it -- was a
    # card of its own that could be filled in with Enhanced off, where it is
    # never called. The switch now leads this card, and every setting that only
    # means something while it is on sits beneath it and is hidden while it is
    # off, so the relationship is shown rather than remembered.
    #
    # Content Understanding stays optional: without it Enhanced uses Document
    # Intelligence Layout, which still captures tables and checkbox states but
    # does not describe figures. The engine notice says which applies. Its
    # fields are also gated on the cloud, because the service is not offered in
    # Azure Government or custom clouds; the server-rendered pane does the same
    # with ``content_understanding_supported``.
    # ------------------------------------------------------------------
    "enhanced-extraction-section": [
        {
            "key": "enable_enhanced_extraction",
            "type": "switch",
            "label": "Enable Enhanced extraction",
            "help": (
                "Extracts tables, page structure, forms and checkbox states from PDFs "
                "and images, and with Azure AI Content Understanding connected, "
                "descriptions of figures and charts. The extraction mode and the "
                "Content Understanding connection appear here once it is on. While it "
                "is off, every document uses Standard extraction (Document "
                "Intelligence Read)."
            ),
            "default": False,
            "role": "capability",
            "on_enable": {
                # Enhanced with the mode still on Standard would change nothing.
                # The server-rendered form moves to Auto at this point as well.
                "set": {"document_intelligence_pdf_image_extraction_mode": "auto"},
                "when": {
                    "key": "document_intelligence_pdf_image_extraction_mode",
                    "equals": "read",
                },
            },
        },
        {
            "key": "document_intelligence_pdf_image_extraction_mode",
            "type": "select",
            "label": "PDF and Image Extraction Mode",
            "help": (
                "What new PDF and image uploads use. Standard is Document Intelligence "
                "Read: fastest and cheapest for plain text. Enhanced captures tables, "
                "page structure, forms and checkbox states, at roughly six times the "
                "cost per thousand pages. Auto samples the first pages and picks. With "
                "Standard selected, a document can still be extracted again as "
                "Enhanced from its workspace."
            ),
            "default": "read",
            "options": [
                {"value": "read", "label": "Standard — faster text extraction"},
                {
                    "value": "layout",
                    "label": "Enhanced — richer structure, tables and checkbox states",
                },
                {
                    "value": "auto",
                    "label": "Auto — sample first pages, then choose",
                },
            ],
            "depends_on": {"key": "enable_enhanced_extraction", "equals": True},
        },
        {
            "key": "document_intelligence_auto_sample_pages",
            "type": "number",
            "label": "Auto Sample Pages",
            "help": (
                "How many opening PDF pages Auto inspects. If it finds tables, selection "
                "marks or figures the whole document uses Enhanced; otherwise it "
                "finishes with Standard. Images always use Enhanced in Auto mode."
            ),
            "default": 3,
            "min": 1,
            "max": 20,
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"key": "document_intelligence_pdf_image_extraction_mode", "equals": "auto"},
            ],
        },
        {
            "key": "enable_document_intelligence_formula_extraction",
            "type": "switch",
            "label": "Extract mathematical formulas",
            "help": (
                "Captures equations as LaTeX rather than approximate OCR text. It is a "
                "billed add-on to the Document Intelligence Layout model, so it adds "
                "per-page cost wherever Layout runs: Auto's page sampling, and Enhanced "
                "extraction without Content Understanding. Standard and Content "
                "Understanding extractions do not use it."
            ),
            "default": False,
            "depends_on": {"key": "enable_enhanced_extraction", "equals": True},
        },
        {
            "type": "component",
            "component": "enhanced-extraction-engine",
            "label": "Extraction engine",
            "help": (
                "Which engine runs when a document is extracted as Enhanced, judged "
                "from the settings on this page. Test the Content Understanding "
                "connection to confirm it is reachable."
            ),
            "depends_on": {"key": "enable_enhanced_extraction", "equals": True},
        },
        {
            "key": "azure_content_understanding_endpoint",
            "type": "text",
            "label": "Foundry Endpoint",
            "help": (
                "The Microsoft Foundry resource endpoint, with no trailing path. Leave "
                "it blank to use Document Intelligence Layout instead."
            ),
            "default": "",
            "placeholder": "https://your-resource.services.ai.azure.com",
            "group": {
                "id": "content-understanding",
                "label": "Content Understanding connection",
                "variant": "connection",
                "help": (
                    "Optional. Azure AI Content Understanding backs Enhanced extraction "
                    "and adds descriptions of figures and charts. Without it, Enhanced "
                    "uses Document Intelligence Layout."
                ),
                # Starts open while unconnected, because it is the step most
                # administrators want next after turning Enhanced on.
                "open_until_set": "azure_content_understanding_endpoint",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
        {
            "key": "azure_content_understanding_authentication_type",
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "Managed identity requires the Cognitive Services User role on the "
                "Foundry resource."
            ),
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "group": {
                "id": "content-understanding",
                "label": "Content Understanding connection",
                "variant": "connection",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
        {
            "key": "azure_content_understanding_key",
            "type": "secret",
            "default": "",
            "label": "Content Understanding Key",
            "group": {
                "id": "content-understanding",
                "label": "Content Understanding connection",
                "variant": "connection",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
                {"key": "azure_content_understanding_authentication_type", "equals": "key"},
            ],
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test Content Understanding connection",
            "test_type": "content_understanding",
            "test_payload": {
                "endpoint": {"key": "azure_content_understanding_endpoint"},
                "authentication_type": {
                    "key": "azure_content_understanding_authentication_type"
                },
                "key": {"key": "azure_content_understanding_key"},
                "api_version": {"key": "azure_content_understanding_api_version"},
                "analyzer_id": {"key": "azure_content_understanding_analyzer_id"},
                "image_analyzer_id": {
                    "key": "azure_content_understanding_image_analyzer_id"
                },
            },
            "group": {
                "id": "content-understanding",
                "label": "Content Understanding connection",
                "variant": "connection",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
        {
            "key": "azure_content_understanding_api_version",
            "type": "text",
            "label": "API Version",
            "default": "",
            "fallback_when_empty": True,
            "group": {
                "id": "analyzers",
                "label": "Content Understanding analyzers",
                "variant": "advanced",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
        {
            "key": "azure_content_understanding_analyzer_id",
            "type": "text",
            "label": "Document Analyzer",
            "default": "",
            "fallback_when_empty": True,
            "group": {
                "id": "analyzers",
                "label": "Content Understanding analyzers",
                "variant": "advanced",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
        {
            "key": "azure_content_understanding_image_analyzer_id",
            "type": "text",
            "label": "Image Analyzer",
            "default": "",
            "fallback_when_empty": True,
            "group": {
                "id": "analyzers",
                "label": "Content Understanding analyzers",
                "variant": "advanced",
            },
            "depends_on": [
                {"key": "enable_enhanced_extraction", "equals": True},
                {"flag": "content_understanding_supported", "equals": True},
            ],
        },
    ],
    # Promoted out of the extraction card into a section of its own. It is
    # independent of Enhanced extraction despite sitting inside it in the V1
    # markup, which is what made it read as part of that feature.
    "office-embedded-image-section": [
        {
            "key": "enable_office_embedded_image_analysis",
            "type": "switch",
            "label": "Analyze images embedded in DOCX, PPTX, and Excel files",
            "help": (
                "Native extraction does not describe image pixels inside Word, PowerPoint, "
                "or Excel files. With this on, embedded images are pulled out, analysed with "
                "whichever engine backs the selected extraction mode, and indexed as "
                "their own citable chunks. Works with Standard extraction too."
            ),
            "default": True,
            "role": "capability",
        },
        {
            "key": "office_embedded_image_min_pixels",
            "type": "number",
            "label": "Minimum Image Size (pixels)",
            "help": "Images narrower or shorter than this are skipped as icons or spacers.",
            "default": 150,
            "min": 1,
            "max": 2000,
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
            "depends_on": {"key": "enable_office_embedded_image_analysis", "equals": True},
        },
        {
            "key": "office_embedded_image_max_per_document",
            "type": "number",
            "label": "Maximum Images Per Document",
            "help": "Caps per-document cost. Duplicate images are analysed once.",
            "default": 25,
            "min": 0,
            "max": 200,
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
            "depends_on": {"key": "enable_office_embedded_image_analysis", "equals": True},
        },
    ],
    # Chunk sizes live in a single `chunk_size` object as {key: {value, unit}},
    # so each field declares its path into it. The assembled object is clamped to
    # the embedding model's budget on save by PATH_CONTAINER_NORMALIZERS, which
    # is what the server-rendered form does too: a chunk larger than that budget
    # can never embed, whatever an administrator saves.
    #
    # The cap is stated up front rather than as a warning that only appears once
    # it has already been exceeded.
    "chunk-size-section": [
        {
            "key": "enable_chunk_size_override",
            "type": "switch",
            "label": "Enable custom chunk sizes by file type",
            "help": (
                "Applies to new uploads only; documents already indexed keep the chunks "
                "they were built with. Sizes are capped at what fits in one embedding "
                "request for the deployed model, and anything larger is reduced on save."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "chunk_size_txt",
            "type": "number",
            "label": "TXT (words)",
            "default": 400,
            "min": 1,
            "paths": ["chunk_size.txt.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_log",
            "type": "number",
            "label": "LOG (words)",
            "default": 1000,
            "min": 1,
            "paths": ["chunk_size.log.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_doc",
            "type": "number",
            "label": "DOC (words)",
            "default": 400,
            "min": 1,
            "paths": ["chunk_size.doc.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_docm",
            "type": "number",
            "label": "DOCM (words)",
            "default": 400,
            "min": 1,
            "paths": ["chunk_size.docm.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_docx",
            "type": "number",
            "label": "DOCX (words)",
            "default": 400,
            "min": 1,
            "paths": ["chunk_size.docx.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_html",
            "type": "number",
            "label": "HTML (words)",
            "default": 1200,
            "min": 1,
            "paths": ["chunk_size.html.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_md",
            "type": "number",
            "label": "Markdown (words)",
            "default": 1200,
            "min": 1,
            "paths": ["chunk_size.md.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_xml",
            "type": "number",
            "label": "XML (characters)",
            "default": 4000,
            "min": 1,
            "paths": ["chunk_size.xml.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_yaml",
            "type": "number",
            "label": "YAML (characters)",
            "default": 4000,
            "min": 1,
            "paths": ["chunk_size.yaml.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_yml",
            "type": "number",
            "label": "YML (characters)",
            "default": 4000,
            "min": 1,
            "paths": ["chunk_size.yml.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_json",
            "type": "number",
            "label": "JSON (characters)",
            "default": 4000,
            "min": 1,
            "paths": ["chunk_size.json.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_csv",
            "type": "number",
            "label": "CSV (characters)",
            "default": 800,
            "min": 1,
            "paths": ["chunk_size.csv.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_excel",
            "type": "number",
            "label": "Excel (characters)",
            "default": 800,
            "min": 1,
            "paths": ["chunk_size.excel.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_transcript",
            "type": "number",
            "label": "Transcripts (words)",
            "default": 400,
            "min": 1,
            "paths": ["chunk_size.transcript.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_pdf",
            "type": "number",
            "label": "PDF (pages)",
            "default": 1,
            "min": 1,
            "paths": ["chunk_size.pdf.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
        {
            "key": "chunk_size_pptx",
            "type": "number",
            "label": "PPT/PPTX (slides)",
            "default": 1,
            "min": 1,
            "paths": ["chunk_size.pptx.value"],
            "group": {"id": "sizes", "label": "Sizes by file type", "variant": "behavior"},
            "depends_on": {"key": "enable_chunk_size_override", "equals": True},
        },
    ],
    # The model picker itself arrives with the vision capability work, which
    # replaces the name-matching heuristic both selectors use today.
    "metadata-extraction-section": [
        {
            "key": "enable_extract_meta_data",
            "type": "switch",
            "label": "Enable metadata extraction",
            "help": (
                "Runs a model over each uploaded document to infer a title, authors, "
                "subject and keywords, which are then searchable alongside the content."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "metadata_extraction_model",
            "selection_key": "metadata_extraction_model_selection",
            "type": "component",
            "component": "model-picker",
            "label": "Extraction Model",
            "help": (
                "Uses Global Endpoints when multi-endpoint model management is on; "
                "otherwise the legacy GPT or APIM deployment settings."
            ),
            "placeholder": "No metadata extraction model selected",
            "required": True,
            "group": {"id": "model", "label": "Model", "variant": "connection"},
            "depends_on": {"key": "enable_extract_meta_data", "equals": True},
        },
    ],
    # Vision analysis sends page images to a model, so the picker offers only
    # models that read them. Which models those are used to be decided by
    # matching the model's name against a pattern; it is now resolved from the
    # shipped capability catalog, with an explicit per-model flag able to
    # override it and the name pattern kept only as a last resort.
    "multimodal-vision-section": [
        {
            "key": "enable_multimodal_vision",
            "type": "switch",
            "label": "Enable Multi-Modal Vision Analysis",
            "help": (
                "Asks a vision-capable model to describe each uploaded image, so the image "
                "is indexed and can be cited by what it shows even when it contains no text."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "multimodal_vision_model",
            "selection_key": "multimodal_vision_model_selection",
            "type": "component",
            "component": "model-picker",
            "label": "Vision Model",
            "help": (
                "Only models that report image support are listed. If a model you expect "
                "is missing, set its image support explicitly under AI Models."
            ),
            "placeholder": "Select a vision-capable model",
            "requires_vision": True,
            "required": True,
            "group": {"id": "model", "label": "Model", "variant": "connection"},
            "depends_on": {"key": "enable_multimodal_vision", "equals": True},
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test vision analysis",
            "help": "Sends a sample image to the selected model.",
            "test_type": "multimodal_vision",
            "test_payload": {
                "vision_model": {"key": "multimodal_vision_model"},
            },
            "group": {"id": "model", "label": "Model", "variant": "connection"},
            "depends_on": {"key": "enable_multimodal_vision", "equals": True},
        },
    ],
    # ------------------------------------------------------------------
    # Knowledge / Audio & Video
    #
    # Restructured relative to the server-rendered pane in two ways.
    #
    # The completion chime is gone from here. `enable_chat_completion_audio_cues`
    # plays a bundled local sound when a response finishes; its own help text
    # says it does not use Azure Speech Service, yet it is the first control in
    # the AI Voice Conversations card, above the Speech resource configuration.
    # It is declared under Chat > Feedback & Alerts instead, which is where the
    # rest of the notification settings live. Declaring a key removes it from the
    # V2 fallback scan, so it cannot appear in both places.
    #
    # The shared Speech resource is stated before the toggles rather than after.
    # Three independent capabilities reveal the same configuration block, and V1
    # explains that in an alert placed underneath them, so an administrator
    # enabling the second one is surprised to find it already configured.
    # ------------------------------------------------------------------
    "ai-voice-chat-section": [
        {
            "key": "speech_service_endpoint",
            "type": "text",
            "label": "Speech Endpoint",
            "help": (
                "One Speech resource serves all three voice capabilities below. Use the "
                "resource-specific custom domain endpoint when authenticating with a "
                "managed identity."
            ),
            "default": "",
            "required": True,
            "placeholder": "https://<location>.cognitiveservices.azure.com/",
            "group": {
                "id": "speech",
                "label": "Speech resource",
                "variant": "connection",
                "help": (
                    "Configure this once. Audio file uploads, voice input and voice "
                    "responses all use it."
                ),
            },
            "depends_on": {
                "any_of": [
                    {"key": "enable_audio_file_support", "equals": True},
                    {"key": "enable_speech_to_text_input", "equals": True},
                    {"key": "enable_text_to_speech", "equals": True},
                ]
            },
        },
        {
            "key": "speech_service_location",
            "type": "text",
            "label": "Location",
            "help": (
                "Needed for recognition locale defaults, and for text-to-speech when "
                "using a managed identity."
            ),
            "default": "",
            "required": True,
            "placeholder": "eastus",
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "any_of": [
                    {"key": "enable_audio_file_support", "equals": True},
                    {"key": "enable_speech_to_text_input", "equals": True},
                    {"key": "enable_text_to_speech", "equals": True},
                ]
            },
        },
        {
            "key": "speech_service_authentication_type",
            "type": "select",
            "label": "Authentication Type",
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "any_of": [
                    {"key": "enable_audio_file_support", "equals": True},
                    {"key": "enable_speech_to_text_input", "equals": True},
                    {"key": "enable_text_to_speech", "equals": True},
                ]
            },
        },
        {
            "key": "speech_service_key",
            "type": "secret",
            "default": "",
            "label": "API Key",
            "required": True,
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {"key": "speech_service_authentication_type", "equals": "key"},
                    {
                        "any_of": [
                            {"key": "enable_audio_file_support", "equals": True},
                            {"key": "enable_speech_to_text_input", "equals": True},
                            {"key": "enable_text_to_speech", "equals": True},
                        ]
                    },
                ]
            },
        },
        {
            "key": "speech_service_subscription_id",
            "type": "text",
            "label": "Subscription ID",
            "default": "",
            "placeholder": "12345678-1234-1234-1234-123456789abc",
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {
                        "key": "speech_service_authentication_type",
                        "equals": "managed_identity",
                    },
                    {
                        "any_of": [
                            {"key": "enable_audio_file_support", "equals": True},
                            {"key": "enable_speech_to_text_input", "equals": True},
                            {"key": "enable_text_to_speech", "equals": True},
                        ]
                    },
                ]
            },
        },
        {
            "key": "speech_service_resource_group",
            "type": "text",
            "label": "Resource Group",
            "default": "",
            "placeholder": "rg-speech-prod",
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {
                        "key": "speech_service_authentication_type",
                        "equals": "managed_identity",
                    },
                    {
                        "any_of": [
                            {"key": "enable_audio_file_support", "equals": True},
                            {"key": "enable_speech_to_text_input", "equals": True},
                            {"key": "enable_text_to_speech", "equals": True},
                        ]
                    },
                ]
            },
        },
        {
            "key": "speech_service_resource_name",
            "type": "text",
            "label": "Resource Name",
            "help": (
                "With a custom-domain Speech endpoint this is usually the first part of "
                "that hostname."
            ),
            "default": "",
            "placeholder": "my-speech-resource",
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {
                        "key": "speech_service_authentication_type",
                        "equals": "managed_identity",
                    },
                    {
                        "any_of": [
                            {"key": "enable_audio_file_support", "equals": True},
                            {"key": "enable_speech_to_text_input", "equals": True},
                            {"key": "enable_text_to_speech", "equals": True},
                        ]
                    },
                ]
            },
        },
        {
            "key": "speech_service_resource_id",
            "type": "component",
            "component": "resource-id-builder",
            "label": "Speech Resource ID",
            "help": (
                "Required for voice responses under a managed identity. Build it from "
                "the fields above or paste it in full."
            ),
            "required": True,
            "placeholder": (
                "/subscriptions/<subscription>/resourceGroups/<resource-group>"
                "/providers/Microsoft.CognitiveServices/accounts/<speech-resource>"
            ),
            "builder_template": (
                "/subscriptions/{subscription}/resourceGroups/{resource_group}"
                "/providers/Microsoft.CognitiveServices/accounts/{resource_name}"
            ),
            "builder_sources": {
                "subscription": "speech_service_subscription_id",
                "resource_group": "speech_service_resource_group",
                "resource_name": "speech_service_resource_name",
            },
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "all_of": [
                    {
                        "key": "speech_service_authentication_type",
                        "equals": "managed_identity",
                    },
                    {
                        "any_of": [
                            {"key": "enable_audio_file_support", "equals": True},
                            {"key": "enable_speech_to_text_input", "equals": True},
                            {"key": "enable_text_to_speech", "equals": True},
                        ]
                    },
                ]
            },
        },
        {
            "key": "speech_service_locale",
            "type": "text",
            "label": "Locale",
            "help": "Default recognition locale, for example en-US.",
            "default": "en-US",
            "fallback_when_empty": True,
            "group": {"id": "speech", "label": "Speech resource", "variant": "connection"},
            "depends_on": {
                "any_of": [
                    {"key": "enable_audio_file_support", "equals": True},
                    {"key": "enable_speech_to_text_input", "equals": True},
                    {"key": "enable_text_to_speech", "equals": True},
                ]
            },
        },
        {
            "key": "enable_audio_file_support",
            "type": "switch",
            "label": "Audio file upload and transcription",
            "help": (
                "Uploaded audio is transcribed and indexed, so recordings of meetings, "
                "interviews and lectures become searchable and citable."
            ),
            "default": False,
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            "key": "enable_speech_to_text_input",
            "type": "switch",
            "label": "Voice input (speech-to-text)",
            "help": (
                "Users dictate into the chat box and text fields; words appear as they "
                "speak and stay editable."
            ),
            "default": False,
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            "key": "enable_text_to_speech",
            "type": "switch",
            "label": "Voice responses (text-to-speech)",
            "help": "Each message gains a speaker button that reads the response aloud.",
            "default": False,
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            "key": "text_to_speech_model_selection",
            "type": "component",
            "component": "text-to-speech-model-selection",
            "label": "Spoken replies model",
            "help": (
                "Optional. Reads replies aloud with a model from AI Connections instead of the "
                "Speech settings above: a MAI voice on an Azure Speech connection, or a "
                "text-to-speech deployment such as gpt-4o-mini-tts. Leave it on Azure Speech "
                "settings to keep the voices above. This selection saves immediately."
            ),
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            "key": "transcription_model_selection",
            "type": "component",
            "component": "transcription-model-selection",
            "label": "Dictation transcription model",
            "help": (
                "Optional. Transcribes recorded dictation with a model from AI Connections "
                "instead of the Speech settings above: MAI-Transcribe on an Azure Speech "
                "connection, or a transcription deployment such as gpt-4o-transcribe. Live "
                "dictation runs only on the Speech settings, so with a model chosen here voice "
                "input records and uploads. This selection saves immediately."
            ),
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            "type": "component",
            "component": "live-dictation-connection-test",
            "label": "Live dictation connection",
            "help": (
                "Opens a WebSocket from this browser to SimpleChat, the way users' dictation "
                "does, so a gateway in front of SimpleChat is part of the test. Uses saved "
                "settings."
            ),
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
        },
        {
            # V1 prints this under the toggles as loose markup. Declaring it keeps
            # the reason a format is unsupported next to the capability that
            # would otherwise silently skip the file.
            "type": "status",
            "label": "Audio runtime",
            "status_source": "audio_runtime",
            "help": (
                "Transcoding breadth depends on whether FFmpeg is present in this "
                "deployment. Without it, only formats that transcribe directly are "
                "accepted."
            ),
            "group": {"id": "capabilities", "label": "Capabilities", "variant": "behavior"},
            "depends_on": {"key": "enable_audio_file_support", "equals": True},
        },
    ],
    "video-intelligence-section": [
        {
            "key": "enable_video_file_support",
            "type": "switch",
            "label": "Video file upload and processing",
            "help": (
                "Uploaded video is processed by Azure Video Indexer, which extracts "
                "spoken content, speakers, faces and brands into searchable metadata."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "video_indexer_endpoint",
            "type": "text",
            "label": "API Endpoint",
            "help": (
                "https://api.videoindexer.ai for Azure Public, or "
                "https://api.videoindexer.ai.azure.us for Azure Government. Use another "
                "value only for a non-standard deployment."
            ),
            "default": "",
            "required": True,
            "placeholder": "https://api.videoindexer.ai",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_subscription_id",
            "type": "text",
            "label": "Subscription ID",
            "default": "",
            "required": True,
            "placeholder": "12345678-1234-1234-1234-123456789abc",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_resource_group",
            "type": "text",
            "label": "Resource Group",
            "help": "The resource group containing the Video Indexer account.",
            "default": "",
            "required": True,
            "placeholder": "rg-videoindexer-prod",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_account_name",
            "type": "text",
            "label": "Account Name",
            "default": "",
            "required": True,
            "placeholder": "my-video-indexer",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_account_id",
            "type": "text",
            "label": "Account ID",
            "help": "Shown on the Video Indexer account overview page in the Azure portal.",
            "default": "",
            "required": True,
            "placeholder": "12345678-abcd-1234-abcd-123456789abc",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_location",
            "type": "text",
            "label": "Location",
            "help": "The Azure region the account is deployed in, for example eastus.",
            "default": "",
            "required": True,
            "placeholder": "eastus",
            "group": {"id": "connection", "label": "Connection", "variant": "connection"},
        },
        {
            "key": "video_indexer_arm_api_version",
            "type": "text",
            "label": "ARM API Version",
            "default": "",
            "fallback_when_empty": True,
            "group": {"id": "advanced", "label": "Advanced", "variant": "advanced"},
        },
        {
            "key": "video_index_timeout",
            "type": "number",
            "label": "Indexing Timeout",
            "help": "How long to wait for Video Indexer to finish processing one file.",
            "default": 600,
            "min": 30,
            "max": 7200,
            "suffix": "s",
            "group": {"id": "advanced", "label": "Advanced", "variant": "advanced"},
        },
    ],
    "desktop-notifications-section": [
        {
            "key": "enable_desktop_notifications",
            "type": "switch",
            "label": "Enable Desktop Conversation Notifications",
            "help": (
                "Lets users receive an operating system notification when a "
                "response finishes in a hidden or unfocused tab. Requires browser "
                "permission, stops when the tab is closed, and users can turn it "
                "off in their profile."
            ),
            "default": False,
        },
        {
            "key": "enable_chat_completion_audio_cues",
            "type": "switch",
            "label": "AI response completion sounds",
            "help": (
                "Lets users opt in to a short bundled sound when a response finishes "
                "while they are looking elsewhere. Played locally by the browser; no "
                "Azure Speech resource is involved."
            ),
            "default": False,
        },
    ],
    # Standard citations has no settings -- V1's card is explanatory only -- so it
    # is deliberately absent. A section with nothing to render is skipped.
    "enhanced-citations-section": [
        {
            "key": "enable_enhanced_citations",
            "type": "switch",
            "label": "Enable Enhanced Citations",
            "help": (
                "Stores original files in an Azure Storage account so citations can "
                "link to and preview the source document rather than only quoting "
                "extracted text. It also turns on spreadsheet analysis: CSV and Excel "
                "files are calculated over row by row instead of searched as text, and "
                "Chat, Search, Analyze and Compare can combine documents and "
                "spreadsheets selected together."
            ),
            "default": False,
        },
        {
            "type": "component",
            "label": "Storage Connection",
            "component": "enhanced-citations-storage-test",
            "help": (
                "Startup does not check storage, so an outage cannot block boot. "
                "Test here to confirm the account is reachable and the expected "
                "containers exist."
            ),
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "office_docs_authentication_type",
            "type": "select",
            "label": "Storage Account Authentication Type",
            "help": "How SimpleChat authenticates to the storage account.",
            "default": "key",
            "options": [
                {"value": "key", "label": "Connection String"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "office_docs_storage_account_url",
            "type": "secret",
            "label": "Storage Account Connection String",
            "help": "Used when authenticating with a connection string.",
            "default": "",
            "depends_on": [
                {"key": "enable_enhanced_citations", "equals": True},
                {"key": "office_docs_authentication_type", "equals": "key"},
            ],
        },
        {
            "key": "office_docs_storage_account_blob_endpoint",
            "type": "secret",
            "label": "Storage Account Blob Service Endpoint",
            "help": "Used when authenticating with a managed identity.",
            "default": "",
            "depends_on": [
                {"key": "enable_enhanced_citations", "equals": True},
                {
                    "key": "office_docs_authentication_type",
                    "equals": "managed_identity",
                },
            ],
        },
        {
            "key": "enable_mixed_source_relevance_candidates",
            "type": "switch",
            "label": "Look for relevant spreadsheets when no files are selected",
            "help": (
                "When a chat searches workspace documents without specific files "
                "selected, run a second search aimed at spreadsheet columns and sheets "
                "and keep up to six spreadsheets that fit the question. A question about "
                "figures can then be answered from the right file even when its text did "
                "not rank among the first results. The extra search adds a little time to "
                "those messages, and a matched spreadsheet that gets analyzed adds model "
                "calls."
            ),
            "default": True,
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "tabular_preview_max_blob_size_mb",
            "type": "number",
            "label": "Maximum File Size for Tabular Preview (MB)",
            "help": (
                "CSV and XLSX files above this size are not previewed. Raise it for "
                "larger files when the host has memory to spare; lower it to protect "
                "smaller instances."
            ),
            "default": 200,
            "min": 1,
            "max": 1024,
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "enable_tabular_durable_run_confirmation",
            "type": "switch",
            "label": "Confirm very large row-level runs before starting",
            "help": (
                "When a prompt names an explicitly large row count, the user is "
                "asked to continue or narrow the scope before the run starts."
            ),
            "default": True,
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "tabular_durable_run_confirmation_threshold_rows",
            "type": "number",
            "label": "Confirmation Row Threshold",
            "help": "Row count at or above which the confirmation is shown.",
            "default": 500,
            "min": 1,
            "max": 1000000,
            "depends_on": [
                {"key": "enable_enhanced_citations", "equals": True},
                {"key": "enable_tabular_durable_run_confirmation", "equals": True},
            ],
        },
        {
            "key": "tabular_durable_run_confirmation_threshold_batches",
            "type": "number",
            "label": "Confirmation Batch Threshold",
            "help": "Batch count at or above which the confirmation is shown.",
            "default": 75,
            "min": 1,
            "max": 100000,
            "depends_on": [
                {"key": "enable_enhanced_citations", "equals": True},
                {"key": "enable_tabular_durable_run_confirmation", "equals": True},
            ],
        },
        {
            "key": "tabular_generated_output_chunk_model_mode",
            "type": "select",
            "label": "Chunk Processing Model",
            "help": (
                "Whether per-chunk work reuses the model the user selected or a "
                "deployment set aside for it."
            ),
            "default": "current",
            "options": [
                {"value": "current", "label": "Use the user's selected model"},
                {
                    "value": "configured",
                    "label": "Use a configured deployment for chunk work",
                },
            ],
            "depends_on": {"key": "enable_enhanced_citations", "equals": True},
        },
        {
            "key": "tabular_generated_output_chunk_model_deployment",
            "type": "text",
            "label": "Configured Chunk Model Deployment",
            "help": "Deployment name used when chunk work runs on its own model.",
            "default": "",
            "max_length": 120,
            "depends_on": [
                {"key": "enable_enhanced_citations", "equals": True},
                {
                    "key": "tabular_generated_output_chunk_model_mode",
                    "equals": "configured",
                },
            ],
        },
    ],
    # ------------------------------------------------------------------
    # Knowledge / File Sync
    #
    # File Sync needs Redis Cache, which lives under Scale, and the
    # server-rendered card says so with data-requires attributes that
    # admin_settings_dependencies.js reads. That is the first real use of the
    # `requires` descriptor: without it an administrator turns File Sync on and
    # nothing happens, with no visible reason until a flash message after saving.
    #
    # Everything File Sync governs is one card. A workspace type is only live
    # while File Sync and its own switch are both on (functions_file_sync.py),
    # so the three type switches follow the capability and depend on it, which
    # is what draws them nested beneath it. Keep them contiguous:
    # deriveFieldHierarchy nests an uninterrupted run, so a field declared
    # between them would leave the switches after it un-nested.
    #
    # Each type's access rules form an Access panel anchored under that type's
    # switch. Visibility is not transitive, so every field in those panels
    # repeats the enable_file_sync condition; without it a panel would stay
    # visible with File Sync off. The three panels share one shape -- who
    # manages sources, then the type's own restriction -- so learning Personal
    # is enough to read Group and Public.
    # ------------------------------------------------------------------
    "file-sync-section": [
        {
            "key": "enable_file_sync",
            "type": "switch",
            "label": "Enable File Sync",
            "help": (
                "Lets workspaces pull documents from a configured source on a schedule "
                "instead of relying on manual upload."
            ),
            "default": False,
            "role": "capability",
            "requires": {
                "key": "enable_redis_cache",
                "label": "Redis Cache",
                "mode": "warn",
                "target_section": "redis-cache-section",
                "description": (
                    "File Sync settings can be saved now, but sync runs stay inactive "
                    "until Redis Cache is enabled and configured."
                ),
            },
        },
        {
            "key": "enable_file_sync_personal",
            "type": "switch",
            "label": "Personal workspaces",
            "default": True,
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "enable_file_sync_group",
            "type": "switch",
            "label": "Group workspaces",
            "default": True,
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "enable_file_sync_public",
            "type": "switch",
            "label": "Public workspaces",
            "default": False,
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_personal_admin_only",
            "type": "switch",
            "label": "Only administrators manage sources",
            "help": "Users keep their synced documents but cannot add or edit a source.",
            "default": False,
            "group": {
                "id": "personal-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_personal",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_personal", "equals": True},
            ],
        },
        {
            "key": "file_sync_personal_require_app_role",
            "type": "switch",
            "label": "Require the PersonalFileSyncUser app role",
            "help": (
                "Required app role value: PersonalFileSyncUser. Assign it in the "
                "Enterprise App before turning this on, or no user will be able to "
                "manage a personal source."
            ),
            "default": False,
            "group": {
                "id": "personal-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_personal",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_personal", "equals": True},
            ],
        },
        {
            "key": "file_sync_group_admin_only",
            "type": "switch",
            "label": "Only administrators manage sources",
            "default": False,
            "group": {
                "id": "group-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_group",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_group", "equals": True},
            ],
        },
        {
            "key": "require_group_assignment_for_file_sync",
            "type": "switch",
            "label": "Restrict to assigned groups",
            "help": "Only the groups listed below may use File Sync.",
            "default": False,
            "group": {
                "id": "group-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_group",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_group", "equals": True},
            ],
        },
        {
            "key": "file_sync_allowed_group_ids",
            "type": "id_list",
            "label": "Assigned groups",
            "help": (
                "Leaving this empty while the restriction is on means no group can use "
                "File Sync."
            ),
            "default": [],
            "placeholder": "Search groups by name",
            "search_endpoint": "/api/admin/file-sync/groups/search",
            "search_param": "q",
            "results_key": "groups",
            "item_noun": "group",
            "item_noun_plural": "groups",
            # Group ids are canonical UUIDs, and the shared normalizer drops
            # anything else, matching what the server-rendered form stores.
            "id_kind": "group",
            "group": {
                "id": "group-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_group",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_group", "equals": True},
                {"key": "require_group_assignment_for_file_sync", "equals": True},
            ],
        },
        {
            "key": "file_sync_public_admin_only",
            "type": "switch",
            "label": "Only administrators manage sources",
            "default": False,
            "group": {
                "id": "public-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_public",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_public", "equals": True},
            ],
        },
        {
            "key": "require_public_workspace_assignment_for_file_sync",
            "type": "switch",
            "label": "Restrict to assigned public workspaces",
            "help": "Only the public workspaces listed below may use File Sync.",
            "default": False,
            "group": {
                "id": "public-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_public",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_public", "equals": True},
            ],
        },
        {
            "key": "file_sync_allowed_public_workspace_ids",
            "type": "id_list",
            "label": "Assigned public workspaces",
            "help": (
                "Leaving this empty while the restriction is on means no public "
                "workspace can use File Sync."
            ),
            "default": [],
            "placeholder": "Search public workspaces by name",
            "search_endpoint": "/api/admin/file-sync/public-workspaces/search",
            "search_param": "q",
            "results_key": "workspaces",
            "item_noun": "public workspace",
            "item_noun_plural": "public workspaces",
            # Public workspace ids are not UUID-constrained, so they are only
            # trimmed and deduplicated.
            "id_kind": "opaque",
            "group": {
                "id": "public-access",
                "label": "Access",
                "variant": "access",
                "anchor": "enable_file_sync_public",
            },
            "depends_on": [
                {"key": "enable_file_sync", "equals": True},
                {"key": "enable_file_sync_public", "equals": True},
                {
                    "key": "require_public_workspace_assignment_for_file_sync",
                    "equals": True,
                },
            ],
        },
        {
            "key": "file_sync_max_sources_per_scope",
            "type": "number",
            "label": "Max Sources per Workspace",
            "default": 10,
            "min": 1,
            "max": 100,
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_min_schedule_interval_minutes",
            "type": "number",
            "label": "Minimum Schedule Interval",
            "help": "The shortest gap a workspace may schedule between runs.",
            "default": 15,
            "min": 5,
            "max": 1440,
            "suffix": " min",
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_max_files_per_run",
            "type": "number",
            "label": "Max Files per Run",
            "default": 1000,
            "min": 1,
            "max": 100000,
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_max_gb_per_run",
            "type": "number",
            "label": "Max Size per Run",
            "help": "Entered in gigabytes; stored in bytes.",
            "default": 5,
            "min": 1,
            "max": 1024,
            "suffix": " GB",
            # 1 GiB, matching the conversion the server-rendered form applies.
            "scale": 1073741824,
            "paths": ["file_sync_max_bytes_per_run"],
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_max_concurrent_runs",
            "type": "number",
            "label": "Max Concurrent Runs",
            "help": "How many workspaces may sync at once across the whole deployment.",
            "default": 2,
            "min": 1,
            "max": 25,
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_allow_recursive_sources",
            "type": "switch",
            "label": "Allow recursive sources",
            "help": "Lets a source include subfolders rather than only its top level.",
            "default": True,
            "group": {"id": "limits", "label": "Run limits", "variant": "limits"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            "key": "file_sync_visible_source_types",
            "type": "checkbox_set",
            "label": "Source types offered when adding a source",
            "help": (
                "Credentials for a source are held in Key Vault when Key Vault secret "
                "storage is enabled, and in the encrypted settings path otherwise."
            ),
            "default": ["smb", "azure_files"],
            "min_selected": 1,
            "options": [
                {"value": "smb", "label": "SMB Share", "description": "Available now."},
                {
                    "value": "azure_files",
                    "label": "Azure Files",
                    "description": "Available now.",
                },
                {
                    "value": "azure_blob",
                    "label": "Azure Blob Storage",
                    "description": "Available now.",
                },
                {
                    "value": "onedrive",
                    "label": "OneDrive",
                    "description": "Coming soon.",
                    "disabled": True,
                },
                {
                    "value": "sharepoint_on_prem",
                    "label": "On-prem SharePoint",
                    "description": "Coming soon.",
                    "disabled": True,
                },
                {
                    "value": "google_workspace",
                    "label": "Google Workspace",
                    "description": "Coming soon.",
                    "disabled": True,
                },
            ],
            "group": {"id": "source-types", "label": "Source types", "variant": "behavior"},
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
        {
            # Sources for a user, a group or a public workspace that someone else owns. It
            # reads and writes through /api/admin/file-sync, never the settings draft, so each
            # change saves on its own, and it follows the saved switches because the server
            # refuses a kind of workspace that is off.
            "type": "component",
            "component": "file-sync-target-manager",
            "label": "Manage sources for someone else",
            "help": (
                "Set up, change or remove the file sources of a user, a group or a public "
                "workspace on their behalf. Search by name or paste an ID. Each kind of "
                "workspace follows its switch above, as saved."
            ),
            "depends_on": {"key": "enable_file_sync", "equals": True},
        },
    ],
    "permissions-section": [
        {
            "key": "require_member_of_safety_violation_admin",
            "type": "switch",
            "label": "Require SafetyViolationAdmin App Role",
            "help": (
                "Narrows the Safety Violations report to holders of the "
                "SafetyViolationAdmin app role. Left off, anyone with the general "
                "Admin role can read it, including the flagged message text."
            ),
            "default": False,
        },
        {
            "key": "require_member_of_feedback_admin",
            "type": "switch",
            "label": "Require FeedbackAdmin App Role",
            "help": (
                "Narrows the User Feedback report to holders of the FeedbackAdmin app "
                "role. It only governs that report, so it has no effect until User "
                "Feedback is enabled under Chat."
            ),
            "default": False,
        },
        {
            "key": "enable_admin_review_ai_assistant",
            "type": "switch",
            "label": "Enable AI Assist in the Review Center",
            "help": (
                "Lets feedback and safety reviewers ask AI to analyze one record or "
                "triage many, and lists its suggested reviews for a person to approve "
                "or dismiss. The model never saves or acts: a warning is sent, and a "
                "suspension or block is requested, only when a reviewer applies a "
                "suggestion, and a suspension or block still needs a second "
                "reviewer's approval."
            ),
            "default": False,
            "group": {"id": "review-ai", "label": "Review center AI assist", "variant": "behavior"},
        },
        {
            "key": "admin_review_ai_guidance",
            "type": "textarea",
            "label": "Review Guidance for the AI Assistant",
            "help": (
                "Your organization's review policy in plain language, such as when a "
                "first violation only gets a warning. The assistant follows it where it "
                "fits, but it can't override the built-in safeguards. It is sent to the "
                "model with each request, never to the Review center."
            ),
            "default": "",
            "rows": 5,
            "max_length": ADMIN_REVIEW_GUIDANCE_MAX_LENGTH,
            "placeholder": "Warn on a first minor violation. Suggest a suspension only after repeated violations.",
            "group": {"id": "review-ai", "label": "Review center AI assist", "variant": "behavior"},
            "depends_on": {"key": "enable_admin_review_ai_assistant", "equals": True},
        },
    ],
    "app-role-requirements-section": [
        {
            "type": "component",
            "component": "app-role-requirements-roster",
            "label": "App Role Requirements",
            "help": (
                "Every setting that can demand an Entra app role, gathered so the "
                "whole access policy reads in one place. Each switch is the same value "
                "as the one on its own tab, so changing it here changes it there."
            ),
        },
    ],
    "chat-file-uploads-section": [
        {
            "key": "enable_chat_file_uploads",
            "type": "switch",
            "label": "Enable Chat File Uploads",
            "help": (
                "Lets users attach files directly to a conversation instead of "
                "adding them to a workspace first."
            ),
            "default": True,
        },
        {
            "key": "require_member_of_chat_file_upload_user",
            "type": "switch",
            "label": "Require ChatFileUploadUser App Role",
            "help": (
                "Restricts new uploads to users holding the ChatFileUploadUser "
                "Enterprise App role. Files already attached stay visible."
            ),
            "default": False,
            "depends_on": {"key": "enable_chat_file_uploads", "equals": True},
        },
    ],
    "conversation-contents-drawer-section": [
        {
            "key": "enable_conversation_contents_drawer",
            "type": "switch",
            "label": "Enable Conversation Contents Drawer",
            "help": (
                "Adds a drawer listing a conversation's prompts so users can jump "
                "back to an earlier turn. Users can turn it off for themselves in "
                "their profile."
            ),
            "default": True,
        },
    ],
    "context-usage-section": [
        {
            "key": "enable_context_usage_display",
            "type": "switch",
            "label": "Show Context Usage",
            "help": (
                "Shows users how full the selected model's context is: a ring "
                "beside the message box and a Context tab in the conversation "
                "drawer. Turning this off only hides the display. Usage is still "
                "recorded with each reply and in the activity logs."
            ),
            "default": True,
        },
    ],
    "chat-links-section": [
        {
            "key": "enable_chat_links",
            "type": "switch",
            "label": "Enable Chat Links",
            "help": (
                "Lets people create short links that open a new chat with an agent or "
                "model, and optionally a workspace's documents, already chosen. Each "
                "workspace has a Links section, and administrators create global links "
                "in Control Center. A link never grants access. Turning this off hides "
                "the Links sections and stops every link from opening; links are kept "
                "and work again if it is turned back on."
            ),
            "default": True,
        },
        {
            # Global links are created, reviewed and revoked in Control Center; this only
            # points there, so an administrator who turns links on knows where they live.
            "type": "component",
            "component": "chat-links-control-center-link",
            "label": "Control Center Chat Links",
            "help": (
                "Create global links, and review or revoke every link people have made, "
                "in Control Center."
            ),
            "depends_on": {"key": "enable_chat_links", "equals": True},
        },
    ],
    "workspace-scope-lock-section": [
        {
            "key": "enforce_workspace_scope_lock",
            "type": "switch",
            "label": "Enforce Workspace Scope Lock",
            "help": (
                "Keeps a conversation restricted to the workspaces that produced "
                "its first search results. Turn this off to let users unlock the "
                "scope and search elsewhere in the same conversation."
            ),
            "default": True,
        },
    ],
    "conversation-history-section": [
        {
            "key": "conversation_history_limit",
            "type": "number",
            "label": "Conversation History Limit",
            "help": (
                "How many previous messages are carried into each new request. "
                "Raising it preserves more context and costs more tokens per turn."
            ),
            "default": 10,
            "min": 1,
        },
        {
            "key": "enable_summarize_content_history_beyond_conversation_history_limit",
            "type": "switch",
            "label": "Summarize Messages Beyond the History Limit",
            "help": (
                "Replaces messages that fall outside the limit with a running "
                "summary instead of dropping them, so older context survives a "
                "long conversation."
            ),
            "default": False,
        },
        {
            "key": "enable_summarize_content_history_for_search",
            "type": "switch",
            "label": "Summarize Conversation History for Search",
            "help": (
                "Summarizes recent turns into the query used for hybrid document "
                "search, so a follow-up question that relies on earlier context "
                "still retrieves the right sources."
            ),
            "default": False,
        },
        {
            "key": "number_of_historical_messages_to_summarize",
            "type": "number",
            "label": "Historical Messages to Summarize",
            "help": (
                "How many recent messages are summarized into the search query. "
                "Twice this many are read to build the summary."
            ),
            "default": 10,
            "min": 1,
            "max": 100,
            "depends_on": {
                "key": "enable_summarize_content_history_for_search",
                "equals": True,
            },
        },
    ],
    "default-system-prompt-section": [
        {
            "key": "default_system_prompt",
            "type": "textarea",
            "label": "Default System Prompt",
            "help": (
                "Applied to conversations that do not set their own. Agents and "
                "conversations with a custom prompt are unaffected."
            ),
            "default": "",
            "rows": 5,
        },
    ],
    "fact-memory-section": [
        {
            "key": "enable_fact_memory_plugin",
            "type": "switch",
            "label": "Enable Fact Memory",
            "help": (
                "Lets the assistant carry durable context between conversations. "
                "Instruction memories apply to every prompt; fact memories are "
                "recalled only when relevant. This is a chat capability and does "
                "not require agents or actions. Users manage their own entries "
                "in their own settings, under Fact Memory. Existing entries are "
                "preserved while this is off, but stay inactive."
            ),
            "default": True,
        },
        {
            "key": "enable_memory_suggestions",
            "type": "switch",
            "label": "Suggest Memories",
            "help": (
                "After each answer, offers to save details and preferences from the chat to "
                "memory, and to update or remove a saved memory, including when the user asks "
                "for it. An offer is saved only when the user chooses Save. When this is off, "
                "users manage their memories in their own settings, under Fact Memory. Users can "
                "turn this off for themselves. Needs Fact Memory."
            ),
            "default": True,
        },
    ],
    "follow-ups-section": [
        {
            "key": "enable_suggested_follow_ups",
            "type": "switch",
            "label": "Suggest Follow-up Questions",
            "help": (
                "Shows up to four suggested next questions under the latest answer, drawn "
                "from the answer, the work an orchestrated plan did and the user's saved "
                "memories. Clicking one sends it. This adds one short model call after "
                "each answer. Users can turn it off for themselves."
            ),
            "default": True,
        },
    ],
    "user-feedback-section": [
        {
            "key": "enable_user_feedback",
            "type": "switch",
            "label": "Enable User Feedback (Thumbs Up/Down)",
            "help": (
                "Adds thumbs up and down controls to AI responses and routes the "
                "ratings to the feedback review workflow."
            ),
            "default": True,
        },
    ],
    # `chat-file-uploads-section` is declared in full in the Chat group above,
    # including this role requirement gated on the capability itself. A second
    # declaration here would override that one and silently drop
    # `enable_chat_file_uploads`, because a later key wins in a dict literal.
    "group-workspaces-section": [
        {
            "key": "enable_group_workspaces",
            "type": "switch",
            "label": "Enable Group Workspaces",
            "help": (
                "Lets users form groups that share one document library, prompt set "
                "and agent catalogue, with membership managed per group. This is the "
                "gate for everything else in this section."
            ),
            "default": True,
        },
        {
            # V1 renders this inverted, as a "Disable Group Creation" checkbox, while
            # the stored key is enable_group_creation. Declaring it positively means
            # the switch and the value it writes finally agree, which is what makes
            # the interaction with the role requirement below readable.
            "key": "enable_group_creation",
            "type": "switch",
            "label": "Allow Users to Create Groups",
            "help": (
                "When off, nobody can create a new group regardless of app role, and "
                "existing groups keep working. Use this to freeze the group list "
                "while a migration or review is under way. Off here overrides the "
                "CreateGroups role requirement entirely."
            ),
            "default": True,
            "depends_on": {"key": "enable_group_workspaces", "equals": True},
        },
        {
            "key": "require_member_of_create_group",
            "type": "switch",
            "label": "Require CreateGroups App Role",
            "help": (
                "Narrows group creation to users holding the CreateGroups app role. "
                "Assign the role in the Enterprise App before switching this on, or "
                "nobody will be able to create a group. Left off, any signed-in user "
                "can create groups while the two settings above allow it."
            ),
            "default": False,
            "depends_on": {"key": "enable_group_workspaces", "equals": True},
        },
        {
            "key": "require_owner_for_group_agent_management",
            "type": "switch",
            "label": "Require Owner to Manage Group Agents, Actions and Workflows",
            "help": (
                "Restricts creating, editing and deleting a group's agents, actions "
                "and workflows to the group Owner. Group Admins keep read access, so "
                "they can still see what is configured without being able to change "
                "what the group's agents are allowed to do."
            ),
            "default": False,
            "depends_on": {"key": "enable_group_workspaces", "equals": True},
        },
        {
            "key": "enable_workspace_follow_ups",
            "type": "switch",
            "role": "capability",
            "label": "Follow-ups",
            "help": (
                "Gives each group a list of what it is still waiting on or looking for. Every member "
                "can add a follow-up and write notes, and the Owner, Admins and the person it is "
                "assigned to can close it. Follow-ups can't be deleted, so closed ones stay in the "
                "group with their history."
            ),
            "default": False,
            "depends_on": {"key": "enable_group_workspaces", "equals": True},
        },
        {
            "key": "enable_workspace_monitoring",
            "type": "switch",
            "role": "capability",
            "label": "Workspace Monitoring",
            "help": (
                "Lets a group's Owner schedule a run that compares new documents with the group's "
                "follow-ups and earlier documents. A run only saves findings for someone to review. It "
                "uses the default model and the access of the group's current Owner. Needs Follow-ups "
                "and group workflows."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_workspace_follow_ups", "equals": True},
                {"key": "allow_group_workflows", "equals": True},
            ],
        },
        {
            "key": "workspace_monitoring_most_frequent",
            "type": "select",
            "label": "Most Frequent Monitoring Schedule",
            "help": "The most often an Owner can schedule monitoring to run.",
            "default": "daily",
            "options": [
                {"value": "daily", "label": "Every day"},
                {"value": "weekly", "label": "Once a week"},
            ],
            "depends_on": {"key": "enable_workspace_monitoring", "equals": True},
        },
        {
            "key": "workspace_monitoring_max_tokens_per_run",
            "type": "number",
            "label": "Monitoring Tokens per Run",
            "help": "A run stops before this many model tokens, and the next run continues from there. Owners can set a lower limit.",
            "default": 1000000,
            "min": 50000,
            "max": 10000000,
            "depends_on": {"key": "enable_workspace_monitoring", "equals": True},
        },
        {
            "key": "workspace_monitoring_max_documents_per_run",
            "type": "number",
            "label": "Monitoring Documents per Run",
            "help": "The most new documents one run reads, starting with the oldest. The rest wait for the next run. Owners can set a lower limit.",
            "default": 25,
            "min": 1,
            "max": 500,
            "depends_on": {"key": "enable_workspace_monitoring", "equals": True},
        },
        {
            "key": "workspace_monitoring_max_run_minutes",
            "type": "number",
            "label": "Monitoring Minutes per Run",
            "help": "After this long a run stops taking on new work, and the next run continues from there. Owners can set a lower limit.",
            "default": 30,
            "min": 5,
            "max": 240,
            "depends_on": {"key": "enable_workspace_monitoring", "equals": True},
        },
        {
            "key": "enable_workspace_monitoring_outside_sources",
            "type": "switch",
            "label": "Monitoring May Search the Web",
            "help": (
                "Lets a group's Owner have monitoring search the web for follow-ups. It stays off in each "
                "group until its Owner turns it on. A search uses only the follow-up's search terms, or its "
                "title if there aren't any, and goes to the web search set up under Search. Every search is "
                "recorded. Needs web search."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_workspace_monitoring", "equals": True},
                {"key": "enable_web_search", "equals": True},
            ],
        },
        {
            "key": "workspace_monitoring_max_outside_checks_per_run",
            "type": "number",
            "label": "Monitoring Outside Checks per Run",
            "help": (
                "The most follow-ups one run searches for on the web, and the most requests it sends to "
                "agents, starting with those that have waited longest. A web check can use up to three "
                "searches. Owners can set a lower limit."
            ),
            "default": 25,
            "min": 1,
            "max": 200,
            "depends_on": {"key": "enable_workspace_monitoring", "equals": True},
        },
        {
            "key": "enable_workspace_monitoring_agents",
            "type": "switch",
            "label": "Monitoring May Ask the Group's Agents",
            "help": (
                "Lets a group's Owner have monitoring ask the group's own agents about follow-ups. It stays "
                "off in each group until its Owner chooses an agent. The agent gets the follow-up's title, "
                "details and search terms, and can only look things up. Actions that need a person to sign "
                "in are left out. Every request is recorded. Needs group agents."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_workspace_monitoring", "equals": True},
                {"key": "allow_group_agents", "equals": True},
            ],
        },
        {
            "key": "workspace_monitoring_max_tool_calls_per_request",
            "type": "number",
            "label": "Monitoring Lookups per Agent Request",
            "help": (
                "The most lookups an agent can make about one follow-up before it has to answer. Owners can "
                "set a lower limit."
            ),
            "default": 8,
            "min": 1,
            "max": 60,
            "depends_on": {"key": "enable_workspace_monitoring_agents", "equals": True},
        },
        {
            "key": "enable_group_workspace_agreements",
            "type": "switch",
            "label": "Workspace agreements",
            "help": (
                "A group's Owner can write an agreement that members accept before they use the "
                "group. If the text changes, everyone is asked to accept it again. Legal workspaces "
                "always have an agreement."
            ),
            "default": False,
            "depends_on": {"key": "enable_group_workspaces", "equals": True},
        },
    ],
    "public-workspaces-section": [
        {
            "key": "enable_public_workspaces",
            "type": "switch",
            "label": "Enable Public Workspaces",
            "help": (
                "Adds a workspace type any user in the organisation can read without "
                "being a member, for reference material meant to reach everyone. "
                "Membership still controls who can add or change documents."
            ),
            "default": False,
        },
        {
            "key": "public_workspace_display_name",
            "type": "text",
            "label": "End-user display name",
            "help": (
                "Renames the workspace type wherever end users meet it, so it can "
                "match what your organisation already calls this material -- "
                "\"Knowledge Base\" or \"Library\", for example. Admin settings and "
                "internal references keep saying Public Workspace. Leave empty to use "
                "the default name."
            ),
            "placeholder": "Public Workspace",
            "default": "",
            "max_length": PUBLIC_WORKSPACE_DISPLAY_NAME_MAX_LENGTH,
            "depends_on": {"key": "enable_public_workspaces", "equals": True},
        },
        {
            "key": "require_member_of_create_public_workspace",
            "type": "switch",
            "label": "Require CreatePublicWorkspaces App Role",
            "help": (
                "Narrows public workspace creation to users holding the "
                "CreatePublicWorkspaces app role. Because anything published here is "
                "readable organisation-wide, this is usually the setting to reach for "
                "before enabling the workspace type broadly."
            ),
            "default": False,
            "depends_on": {"key": "enable_public_workspaces", "equals": True},
        },
    ],
    "workspace-identities-section": [
        {
            "type": "component",
            "component": "global-identities-list",
            "label": "Global Identities",
            "help": (
                "Credentials saved once and reused by File Sync sources and Actions, "
                "referenced by name so the secret itself never travels with a "
                "configuration. Each one stores its secret in Key Vault when Key Vault "
                "is configured."
            ),
        },
    ],
    "file-download-settings-section": [
        {
            "key": "allow_personal_workspace_file_downloads",
            "type": "switch",
            "label": "Enable Personal Workspace Downloads",
            "help": (
                "Lets users retrieve the original uploaded file from their own "
                "workspace, rather than only the extracted text the model reads. Off "
                "by default because it turns the workspace into a way to move a file "
                "back out of the tenant."
            ),
            "default": False,
        },
        {
            "key": "allow_group_workspace_file_downloads",
            "type": "switch",
            "label": "Enable Group Workspace Downloads",
            "help": (
                "Permits downloads from group workspaces. A group Owner or Admin can "
                "still switch downloads off for their own group, so this sets the "
                "ceiling rather than the outcome."
            ),
            "default": False,
        },
        {
            "key": "require_group_assignment_for_file_downloads",
            "type": "switch",
            "label": "Require Group Assignment for Downloads",
            "help": (
                "Limits downloads to the groups named below instead of every group. "
                "Use this to pilot downloads with a few teams before opening them up."
            ),
            "default": False,
            "depends_on": {"key": "allow_group_workspace_file_downloads", "equals": True},
        },
        {
            "key": "file_download_allowed_group_ids",
            "type": "id_list",
            "label": "Groups allowed to download",
            "help": (
                "Only these groups can offer downloads while the requirement above is "
                "on. A group left out of this list behaves as though downloads were "
                "never enabled."
            ),
            "default": [],
            "id_kind": "group",
            "search_endpoint": "/api/groups/discover",
            "search_param": "search",
            "search_extra": {"showAll": "true"},
            "results_key": "groups",
            "item_noun": "group",
            "item_noun_plural": "groups",
            "depends_on": [
                {"key": "allow_group_workspace_file_downloads", "equals": True},
                {"key": "require_group_assignment_for_file_downloads", "equals": True},
            ],
        },
        {
            "key": "allow_public_workspace_file_downloads",
            "type": "switch",
            "label": "Enable Public Workspace Downloads",
            "help": (
                "Permits downloads from public workspaces. Because these are readable "
                "organisation-wide, this makes every original file in them retrievable "
                "by anyone who can see the workspace."
            ),
            "default": False,
        },
        {
            "key": "require_public_workspace_assignment_for_file_downloads",
            "type": "switch",
            "label": "Require Public Workspace Assignment for Downloads",
            "help": (
                "Limits downloads to the public workspaces named below instead of all "
                "of them."
            ),
            "default": False,
            "depends_on": {
                "key": "allow_public_workspace_file_downloads",
                "equals": True,
            },
        },
        {
            "key": "file_download_allowed_public_workspace_ids",
            "type": "id_list",
            "label": "Public workspaces allowed to download",
            "help": (
                "Only these public workspaces can offer downloads while the "
                "requirement above is on."
            ),
            "default": [],
            "id_kind": "opaque",
            "search_endpoint": "/api/admin/file-sync/public-workspaces/search",
            "search_param": "q",
            "results_key": "workspaces",
            "item_noun": "public workspace",
            "item_noun_plural": "public workspaces",
            "depends_on": [
                {"key": "allow_public_workspace_file_downloads", "equals": True},
                {
                    "key": "require_public_workspace_assignment_for_file_downloads",
                    "equals": True,
                },
            ],
        },
    ],
    "file-sharing-section": [
        {
            "key": "enable_file_sharing",
            "type": "switch",
            "label": "Enable File Sharing",
            "help": (
                "Lets a user hand a workspace file to another user or workspace from "
                "inside the application, instead of downloading it and sending it on."
            ),
            "default": False,
        },
    ],
    "file-size-limit-section": [
        {
            "key": "max_file_size_mb",
            "type": "number",
            "label": "Maximum File Size (MB)",
            "help": (
                "Rejects an upload larger than this before any extraction runs. It "
                "applies to workspace documents and to files attached to a chat "
                "message, so lowering it narrows both paths at once. Raise it only as "
                "far as your extraction and storage tiers can actually handle."
            ),
            "default": 150,
            "min": 1,
            "suffix": " MB",
        },
    ],
    "shared-conversation-file-approvals-section": [
        {
            "key": "require_shared_conversation_file_approval",
            "type": "switch",
            "label": "Require approval for participant-generated files",
            "help": (
                "Files a participant generates in someone else's shared conversation "
                "are saved into the owner's storage. With this on they are withheld "
                "until the owner approves them -- in a group conversation any Owner, "
                "Admin or Document Manager can. Anything left unapproved is declined "
                "and deleted after three days. Covers CSV, XLSX, DOCX, PDF, JSON and "
                "XML; generated images and charts are never held."
            ),
            "default": True,
        },
    ],
    # The Orchestration group had the same problem the Workflow group had, from the
    # other direction: exactly one of its settings is named `enable_*`, so the fallback
    # scan found that switch and nothing else. The group rendered as a single toggle
    # while the classic page carried the approval mode, every limit, the capability
    # list and the planner model -- which meant the one interface an administrator is
    # steered towards was the one that could not configure the feature.
    "chat-orchestration-section": [
        {
            "key": "enable_chat_orchestration",
            "type": "switch",
            "label": "Enable Chat Orchestration",
            "help": (
                "Lets a user describe what they want and have SimpleChat work out the "
                "rest. Instead of choosing documents, web search, a prompt, an agent and "
                "a model before asking, the user asks; SimpleChat plans the work, shows "
                "the plan, and runs it once approved. Orchestration reaches only "
                "capabilities this deployment already allows, so turning it on grants no "
                "new access. Available in the V2 interface."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "key": "require_member_of_orchestration_user",
            "type": "switch",
            "label": "Require OrchestrationUser App Role",
            "help": (
                "Narrows chat orchestration to holders of the OrchestrationUser app role, "
                "so it can be rolled out to a named audience first. Everyone else keeps "
                "the ordinary chat composer. Assign the role in the Enterprise App before "
                "turning this on, or nobody will be able to use orchestration."
            ),
            "default": False,
            "group": {"id": "access", "label": "Access", "variant": "access"},
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
    ],
    "chat-orchestration-approval-section": [
        {
            "key": "chat_orchestration_default_approval_mode",
            "type": "select",
            "label": "Default Approval Mode",
            "help": (
                "How much say a user has before a plan runs. Reviewing every plan is the "
                "safest default and the slowest; running automatically is the fastest and "
                "gives the user no chance to intervene before work starts. The countdown "
                "sits between the two: the plan appears with a timer, and doing nothing "
                "runs it."
            ),
            "default": "manual",
            "options": [
                {"value": "manual", "label": "Review before running"},
                {"value": "timed", "label": "Run automatically after a countdown"},
                {"value": "auto", "label": "Run automatically"},
            ],
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "behavior", "label": "Approval", "variant": "behavior"},
        },
        {
            "key": "chat_orchestration_timed_approval_seconds",
            "type": "number",
            "label": "Countdown Before Running",
            "help": (
                "Seconds the user has to intervene when the mode is a countdown. "
                "Supported range is 3 to 120."
            ),
            "default": 10,
            "min": 3,
            "max": 120,
            # Both conditions, not just the mode. Visibility is evaluated per field rather
            # than recursively, so gating this only on the mode would leave it on screen
            # whenever the mode field itself was hidden by orchestration being off.
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "chat_orchestration_default_approval_mode", "equals": "timed"},
            ],
            "group": {"id": "behavior", "label": "Approval", "variant": "behavior"},
        },
        {
            "key": "chat_orchestration_allow_user_approval_override",
            "type": "switch",
            "label": "Let Users Change Their Own Approval Mode",
            "help": (
                "When off, every user stays on the default above and the control is "
                "hidden from the composer."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "behavior", "label": "Approval", "variant": "behavior"},
        },
        {
            "key": "chat_orchestration_show_manual_controls",
            "type": "switch",
            "label": "Keep The Manual Composer Controls Available",
            "help": (
                "Keeps the document, web, model and agent pickers reachable behind a "
                "disclosure while orchestration is on. Anything chosen there constrains "
                "the plan rather than being ignored, so a power user can pin the work to "
                "a particular document and let orchestration decide the rest."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "behavior", "label": "Approval", "variant": "behavior"},
        },
    ],
    "chat-orchestration-capabilities-section": [
        {
            "key": "enable_chat_orchestration_actions",
            "type": "switch",
            "label": "Enable Action Access",
            "help": (
                "Lets plans use an existing personal, group or global action directly, "
                "without loading a configured agent. Requires Chat Orchestration and "
                "Semantic Kernel. Existing action access and governance still apply. "
                "An action can call several of its functions within the run limits; "
                "knowledge-phase placement does not make its operations read-only."
            ),
            "default": False,
            "role": "capability",
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "enable_semantic_kernel", "equals": True},
            ],
        },
        {
            "key": "enable_chat_orchestration_workflows",
            "type": "switch",
            "label": "Propose Workflows From Chat",
            "help": (
                "When a user asks for recurring or automated work, such as a weekly "
                "summary, a plan can propose a personal workflow as a card in the user's "
                "own private conversation. Nothing is created until the user approves the "
                "card, and the workflow limits under Limits apply. Off by default, because "
                "an approved proposal becomes a standing personal workflow that keeps "
                "running on the user's behalf. Requires Chat Orchestration and Enable "
                "Personal Workflows."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
            ],
        },
        {
            "key": "enable_chat_orchestration_workflow_runs",
            "type": "switch",
            "label": "Run Workflows From Chat",
            "help": (
                "When a user asks for it, such as \"run my weekly digest now\", a plan can start "
                "one of the user's saved personal workflows from the user's own private "
                "conversation. A plan that starts a workflow always waits for the user to run "
                "it, whatever the approval mode, and approving it starts each named workflow "
                "once. The answer links to the run; results appear where the workflow already "
                "puts them. Only workflows with durable execution on can be started this way. "
                "Off by default, because a run does whatever its workflow is set up to do, with "
                "the user's access. Requires Chat Orchestration and Enable Personal Workflows."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
            ],
        },
        {
            "key": "enable_chat_orchestration_workflow_run_wait",
            "type": "switch",
            "label": "Wait For Quick Workflows In Chat",
            "help": (
                "When a user asks to run a saved workflow and then use what it found, such as "
                "\"run my sales digest, then compare its totals with the Q3 report\", the plan "
                "waits for the run and uses its result in the same answer. Only quick workflows "
                "qualify: a personal workflow with durable execution on, at most 5 tasks, not a "
                "structured workflow (so no For each or Repeat until loops), not a one-time "
                "hand-off, no Microsoft 365 run-as user, no file sync, and nothing that waits for "
                "a person, a review or indexing. A "
                "waiting plan finishes in the background without the user's sign-in, so no plan "
                "waits while Require WorkflowUser App Role is on, or when the plan also searches "
                "the web, reads URLs, runs Deep Research, invokes an agent or action, or starts, "
                "hands off or proposes another workflow. The wait is capped by Wait For A "
                "Workflow From Chat under Limits and by the plan's own time limit; if the run is "
                "still going when the wait ends, the answer says so and the result is posted to "
                "the chat when it finishes. Off by default, so a plan never holds a chat turn "
                "open for a workflow unless an administrator chooses to. Requires Chat "
                "Orchestration, Enable Personal Workflows, Run Workflows From Chat and Use "
                "Workflow Results In Chat."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
                {"key": "enable_chat_orchestration_workflow_runs", "equals": True},
            ],
        },
        {
            "key": "enable_chat_orchestration_workflow_handoff",
            "type": "switch",
            "label": "Hand Off Large Work From Chat",
            "help": (
                "When a request is too large for a chat plan, such as reviewing hundreds of "
                "documents, a plan can hand the work to a one-time durable workflow instead. The "
                "user approves the plan, then approves a hand-off card that names the documents, "
                "or says how many matching documents at most, the workflow will review. Approving "
                "the card creates the workflow turned off, so it never runs on a schedule, and "
                "starts it once; when the run finishes, its result is posted back into the "
                "conversation. The daily limit under Limits applies. Off by default, because a "
                "hand-off starts background work that keeps running with the user's access after "
                "the chat turn ends. Requires Chat Orchestration, Enable Personal Workflows, "
                "Propose Workflows From Chat, Run Workflows From Chat and Use Workflow Results "
                "In Chat."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
            ],
        },
        {
            "key": "enable_workflow_plan_replay",
            "type": "switch",
            "label": "Repeat Chat Plans On A Schedule",
            "help": (
                "Lets a user save a completed plan from their own private conversation as a personal "
                "workflow that repeats the same steps on a schedule, such as every Monday. The user "
                "sees every step and the schedule before creating it. Each run replays the saved "
                "steps exactly, as that user, in the workflow's own conversation, and checks the "
                "user's access again first. Only steps that search, analyze, compare or merge "
                "documents, inspect tabular files, write the answer or generate images can be "
                "repeated. Web search and other steps that need a signed-in session can't be "
                "repeated. Off by default, because a saved plan "
                "keeps running with the user's access. Turning it off makes existing repeat "
                "workflows stop with a clear reason instead of deleting them. Requires Chat "
                "Orchestration and Enable Personal Workflows."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
            ],
        },
        {
            "key": "chat_orchestration_enabled_capabilities",
            "type": "checkbox_set",
            "label": "Capabilities",
            "help": (
                "Which kinds of work a plan may contain. An empty selection allows every "
                "otherwise-enabled capability; a non-empty selection narrows plans to "
                "those capabilities. Plans need Prepare content to write a chat answer or "
                "the content of a file, and Create a file to deliver a downloadable file. "
                "Generate images also requires Image Generation. Use an action also "
                "requires Enable Action Access. Propose workflows also requires Propose "
                "Workflows From Chat and personal workflows. Run workflows also requires Run "
                "Workflows From Chat and personal workflows. Read workflow results also "
                "requires Use Workflow Results In Chat and personal workflows. Hand off large "
                "work also requires Hand Off Large Work From Chat, Propose Workflows From Chat, "
                "Run Workflows From Chat, Use Workflow Results In Chat and personal workflows."
            ),
            "default": [],
            "options": [
                {"value": "document_search", "label": "Search documents"},
                {"value": "document_analyze", "label": "Analyse documents"},
                {"value": "document_compare", "label": "Compare documents"},
                {"value": "tabular_analyze", "label": "Analyse spreadsheets"},
                {"value": "tabular_inspect", "label": "Inspect spreadsheets"},
                {"value": "tabular_merge", "label": "Merge spreadsheets"},
                {"value": "document_merge", "label": "Merge documents"},
                {"value": "web_search", "label": "Search the web"},
                {"value": "url_fetch", "label": "Read linked pages"},
                {"value": "deep_research", "label": "Research in depth"},
                {"value": "agent_invoke", "label": "Ask an agent"},
                {"value": "action_invoke", "label": "Use an action"},
                {"value": "compose", "label": "Prepare content"},
                {"value": "render_file", "label": "Create a file"},
                {"value": "generate_image", "label": "Generate images"},
                {"value": "workflow_propose", "label": "Propose workflows"},
                {"value": "workflow_run", "label": "Run workflows"},
                {"value": "workflow_results", "label": "Read workflow results"},
                {"value": "workflow_handoff", "label": "Hand off large work"},
                {"value": "case_conversation_search", "label": "Search case conversations"},
                {"value": "own_conversation_search", "label": "Search your own conversations"},
            ],
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_web_search_context",
            "type": "switch",
            "label": "Allow Conversation Context In Web Searches",
            "help": (
                "When off, an orchestrated web search or Deep Research search sends only the "
                "user's current message and the answers they gave to its questions. When on, "
                "the plan can write a search request that stands on its own, so a follow-up "
                "such as \"what about their pricing?\" is searched with the name from earlier "
                "in the conversation. The full conversation history, files and documents are "
                "never sent either way. Workflow tasks follow this too: off, a task's search "
                "sends only that task's own instructions, never the earlier task's output."
            ),
            "default": False,
            "notice_level": "info",
            "notice": (
                "This decides what leaves the tenant for web search. Trade-off when off: a "
                "follow-up that depends on earlier messages is searched with just its own "
                "words, so results can be weaker, and if a plan has several web search "
                "steps, they all send the same text. Example: a user asks \"Tell me about "
                "Contoso's new tablet\", then \"what do reviewers say about its battery?\". "
                "Off, the search sends \"what do reviewers say about its battery?\", which "
                "doesn't name the product. On, it can send \"Contoso tablet battery life "
                "reviews\". A web search notice left at its built-in wording tells users "
                "which applies; custom notice text under Web Search is shown as written."
            ),
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "enable_web_search", "equals": True},
            ],
        },
    ],
    "chat-orchestration-limits-section": [
        {
            "key": "chat_orchestration_max_steps",
            "type": "number",
            "label": "Maximum Steps In A Plan",
            "help": (
                "Caps how much work one plan may describe. Enforced regardless of what a "
                "plan asks for, so a vaguely worded request cannot become an open-ended "
                "amount of work. Supported range is 1 to 30."
            ),
            "default": 8,
            "min": 1,
            "max": 30,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_max_replans",
            "type": "number",
            "label": "Maximum Retained Runtime Hints",
            "help": (
                "Limits recovery hints collected in run-summary metadata. Zero disables summary "
                "hint collection. This does not revise or run a plan automatically."
            ),
            "default": 2,
            "min": 0,
            "max": 5,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "enable_chat_orchestration_reactive_loop",
            "type": "switch",
            "label": "Recover From Step Failures",
            "help": (
                "When a step fails for a reason the server has a defined recovery for, apply it and "
                "run the step again instead of failing the run. Recoveries stay inside the approved "
                "plan: they add no capability, source or action. Today this covers an answer step "
                "whose earlier work finished with limitations; the answer then states those limits. "
                "A run that still fails is followed by one more attempt without asking, when that "
                "attempt keeps the approved plan, repeats no external action and does not repeat "
                "the same failure."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "chat_orchestration_max_recovery_rounds",
            "type": "number",
            "label": "Maximum Step Recoveries",
            "help": "Recoveries one run may apply before a failed step fails the run. Zero applies none.",
            "default": 2,
            "min": 0,
            "max": 5,
            "depends_on": {"key": "enable_chat_orchestration_reactive_loop", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_one_turn",
            "type": "switch",
            "label": "Show Attempts As One Turn",
            "help": (
                "When an attempt fails and the server goes on with another, the conversation keeps "
                "showing the turn as in progress and ends with one message. The failed attempt's "
                "message is not shown. Has no effect unless Recover From Step Failures is on."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration_reactive_loop", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_plan_revision",
            "type": "switch",
            "label": "Revise The Plan After A Failed Step",
            "help": (
                "When a step fails and running the same plan again would not help, the planner is "
                "given how each step ended and writes the plan that follows. Completed steps are "
                "kept and not run again. The revised plan may use only the sources and "
                "capabilities of the plan it follows. Has no effect unless Recover From Step "
                "Failures is on."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration_reactive_loop", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_gather_again",
            "type": "switch",
            "label": "Gather Again When The Answer States A Gap",
            "help": (
                "When the check of an answer reports that the answer could only say that "
                "something asked for was not in what was gathered, the planner is asked, while "
                "the answer waits, whether another search or read can find it. If it plans one, "
                "the answer is held and the next attempt gathers again; if it says none can, the "
                "answer is delivered at once with the gap stated. Adds a planner decision to "
                "those turns, and an attempt where it gathers again. Has no effect unless "
                "Recover From Step Failures and Revise The Plan After A Failed Step are on."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration_plan_revision", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_sources_by_name",
            "type": "switch",
            "label": "Refer To Sources By Short Names",
            "help": (
                "The planning model is shown a short name for each document in place of its ID, and "
                "the server puts the IDs back. A step that names no documents gets the selected "
                "sources it can read. A plan that leaves a selected source unread is no longer "
                "refused: the planner is told once, and the plan and the answer then say which "
                "sources were not used."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_turn_ledger",
            "type": "switch",
            "label": "Keep A Record Of Each Turn",
            "help": (
                "Keeps, with each conversation, a record of what was done to answer each message: "
                "the model calls made, what a model was told when its reply was not accepted, each "
                "attempt and how each step ended. The record holds codes and counts, not the content "
                "of messages, files or answers. The person whose conversation it is can read it, and "
                "one summary of counts is logged for each message."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_completeness_check",
            "type": "switch",
            "label": "Check Answer Completeness",
            "help": "Use a separate model-assisted review to assess requested content before delivery and correct omissions using available evidence. Adds model calls; this is not a deterministic guarantee.",
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "chat_orchestration_completeness_max_corrections",
            "type": "number",
            "label": "Maximum Answer Corrections",
            "help": "Shared limit for format, visual and completeness repairs per composition. Every correction is checked again. Zero checks without repairing; no tools are replayed.",
            "default": 2,
            "min": 0,
            "max": 5,
            "depends_on": {"key": "enable_chat_orchestration_completeness_check", "equals": True},
        },
        {
            "key": "enable_chat_orchestration_file_content_check",
            "type": "switch",
            "label": "Check Word And PDF Content When It Is Written",
            "help": (
                "Content prepared for a Word or PDF file is laid out with that file's own rules "
                "before it is kept. A rule the content breaks goes back to its author with the rule, "
                "where it is and the measurements, for the same bounded correction a slide deck "
                "gets. Adds the time of one render for each such file. Off: the rules are applied "
                "only when the file is rendered."
            ),
            "default": True,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
        },
        {
            "key": "chat_orchestration_step_timeout_seconds",
            "type": "number",
            "label": "Step Timeout",
            "help": "Seconds a single step may run before it is abandoned.",
            "default": 180,
            "min": 30,
            "max": 1800,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_total_timeout_seconds",
            "type": "number",
            "label": "Run Timeout",
            "help": "Seconds a whole run may take before it is abandoned.",
            "default": 900,
            "min": 60,
            "max": 7200,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_ledger_max_runs",
            "type": "number",
            "label": "Earlier Runs Shown To The Planner",
            "help": (
                "How many of the conversation's previous runs the planner can see. This "
                "is what lets a follow-up question reuse what an earlier turn already "
                "found instead of searching for it again, and what stops the assistant "
                "asking a question the user has already answered. Zero makes every turn "
                "plan from scratch."
            ),
            "default": 10,
            "min": 0,
            "max": 50,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_ledger_max_bytes",
            "type": "number",
            "label": "Earlier-run Summary Size",
            "help": (
                "Caps the size of that summary in bytes. Older runs lose their detail "
                "first when the budget is reached."
            ),
            "default": 16384,
            "min": 1024,
            "max": 131072,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_max_workflows_per_user",
            "type": "number",
            "label": "Workflows Created From Chat Per User",
            "help": (
                "The most workflows a chat plan may create for one user. Workflows a user "
                "builds in the workflow editor do not count toward it. Default is 20; "
                "supported range is 1-100."
            ),
            "default": CHAT_ORCHESTRATION_MAX_WORKFLOWS_DEFAULT,
            "min": CHAT_ORCHESTRATION_MAX_WORKFLOWS_MIN,
            "max": CHAT_ORCHESTRATION_MAX_WORKFLOWS_MAX,
            "step": 1,
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_max_workflow_handoffs_per_day",
            "type": "number",
            "label": "Hand-Offs From Chat Per User Per Day",
            "help": (
                "How many hand-offs one user may start from chat in any rolling 24 hours. Each "
                "hand-off creates a one-time workflow and starts a durable run, so this bounds "
                "how much background work one user can start from chat. Hand-off workflows do "
                "not count toward Workflows Created From Chat Per User. Default is 5; "
                "supported range is 1 to 100."
            ),
            "default": CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_DEFAULT,
            "min": CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MIN,
            "max": CHAT_ORCHESTRATION_MAX_HANDOFFS_PER_DAY_MAX,
            "step": 1,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
                {"key": "enable_chat_orchestration_workflow_handoff", "equals": True},
            ],
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
        {
            "key": "chat_orchestration_workflow_run_wait_max_seconds",
            "type": "number",
            "label": "Wait For A Workflow From Chat (seconds)",
            "help": (
                "The longest a chat plan may wait for a quick saved workflow before the answer "
                "moves on. The plan's own Run timeout also caps every wait, so a plan always "
                "leaves time to write its answer. When a wait runs out, the answer says the run "
                "is still going and its result is posted to the chat when it finishes. Applies "
                "only when Wait For Quick Workflows In Chat is on. Default is 300 (five "
                "minutes); supported range is 60 to 1,800."
            ),
            "default": CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_DEFAULT,
            "min": CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MIN,
            "max": CHAT_ORCHESTRATION_WORKFLOW_RUN_WAIT_SECONDS_MAX,
            "step": 1,
            "depends_on": [
                {"key": "enable_chat_orchestration", "equals": True},
                {"key": "allow_user_workflows", "equals": True},
                {"key": "enable_chat_orchestration_workflow_runs", "equals": True},
                {"key": "enable_chat_orchestration_workflow_run_wait", "equals": True},
            ],
            "group": {"id": "limits", "label": "Limits", "variant": "limits"},
        },
    ],
    "chat-orchestration-planner-model-section": [
        # One dropdown writes the four planner keys below as a set. They stay declared, as
        # legacy fields, so their validation still applies and the classic pane's form fields
        # remain claimed, but V2 never draws them as separate text boxes.
        {
            "type": "component",
            "component": "orchestration-planner-model",
            "label": "Planner Model",
            "help": (
                "Which model writes the plan. Planning is a short, structured task rather "
                "than a conversational one, so a smaller and faster model usually does it "
                "well and costs less per message than the model that writes the answer. "
                "The list is the models your AI Connections publish for chat, or the classic "
                "deployments when connections are off. Keep Use the answer model to plan "
                "with whichever model answers."
            ),
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "connection", "label": "Planner model", "variant": "connection"},
        },
        {
            "key": "chat_orchestration_planner_deployment",
            "legacy": True,
            "type": "text",
            "label": "Planner Deployment Name",
            "help": (
                "Which model writes the plan. Planning is a short, structured task rather "
                "than a conversational one, so a smaller and faster deployment usually "
                "does it well and costs less per message than the model that writes the "
                "answer. Leave blank to plan with this deployment's default chat model."
            ),
            "default": "",
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "connection", "label": "Planner model", "variant": "connection"},
        },
        {
            "key": "chat_orchestration_planner_model_id",
            "legacy": True,
            "type": "text",
            "label": "Planner Model Id",
            "help": "Identifies the model when planning through a configured model endpoint.",
            "default": "",
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "connection", "label": "Planner model", "variant": "connection"},
        },
        {
            "key": "chat_orchestration_planner_model_endpoint_id",
            "legacy": True,
            "type": "text",
            "label": "Planner Model Endpoint Id",
            "help": (
                "Identifies the endpoint when planning through a configured model "
                "endpoint rather than the default deployment."
            ),
            "default": "",
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "connection", "label": "Planner model", "variant": "connection"},
        },
        {
            "key": "chat_orchestration_planner_model_provider",
            "legacy": True,
            "type": "text",
            "label": "Planner Model Provider",
            "help": "Identifies the provider when planning through a configured model endpoint.",
            "default": "",
            "depends_on": {"key": "enable_chat_orchestration", "equals": True},
            "group": {"id": "connection", "label": "Planner model", "variant": "connection"},
        },
    ],
    # The Workflow group has exactly one section, and none of its settings are
    # named `enable_*`, so the fallback scan found nothing at all and the group
    # rendered empty in V2. Declaring the section is what makes it reachable.
    "workflow-settings-section": [
        {
            "key": "allow_user_workflows",
            "type": "switch",
            "label": "Enable Personal Workflows",
            "help": (
                "Users can create personal workflows that run a selected agent or "
                "model manually or on an interval schedule."
            ),
            "default": False,
        },
        {
            "key": "require_member_of_workflow_user",
            "type": "switch",
            "label": "Require WorkflowUser App Role",
            "help": (
                "Restricts personal workflows to holders of the WorkflowUser "
                "Enterprise App role, covering opening, creating, editing, running "
                "and inspecting them. Assign the role value WorkflowUser to users or "
                "groups in the Enterprise App before turning this on, or everyone "
                "loses access at once."
            ),
            "default": False,
            "depends_on": {"key": "allow_user_workflows", "equals": True},
        },
        {
            "key": "enable_workflow_ai_assistant",
            "type": "switch",
            "label": "Enable AI Workflow Assistant",
            "help": (
                "Users can describe a change in plain language and review the "
                "assistant's proposed edit in the V2 workflow editor before they "
                "save it. The assistant never saves, runs or shares a workflow, "
                "and it only uses documents the user can already open."
            ),
            "default": True,
            "depends_on": {"key": "allow_user_workflows", "equals": True},
        },
        {
            "key": "enable_workflow_completeness_check",
            "type": "switch",
            "label": "Check Workflow Answer Completeness",
            "help": "Check generated task answers against their instructions and available evidence before dependent tasks consume them. Adds model calls; model-assisted judgments can be uncertain.",
            "default": True,
        },
        {
            "key": "workflow_completeness_max_corrections",
            "type": "number",
            "label": "Maximum Workflow Answer Corrections",
            "help": "Answer-only corrections per task. Every correction is checked again without replaying tools. Zero checks without correcting.",
            "default": 2,
            "min": 0,
            "max": 5,
            "depends_on": {"key": "enable_workflow_completeness_check", "equals": True},
        },
        {
            "key": "enable_chat_workflow_results",
            "type": "switch",
            "label": "Use Workflow Results In Chat",
            "help": (
                "Users can ask chat about the stored result of one of their own "
                "finished workflow runs, from the run history or a workflow alert. "
                "With Chat Orchestration on, a plan can also read such a result when "
                "the user asks about it, such as \"what did my Monday digest say?\". "
                "The workflow is not re-run, and the answer is only available in "
                "the user's private chats. Answers stop showing once the run is "
                "deleted or the user loses access to its sources."
            ),
            "default": False,
            "depends_on": {"key": "allow_user_workflows", "equals": True},
        },
        {
            "key": "enable_workflow_alert_sounds",
            "type": "switch",
            "label": "Enable Workflow Alert Sounds",
            "help": (
                "Workflow alert rules can play a sound once, or repeat it until "
                "someone acknowledges the alert. Turning this off silences every "
                "workflow alert sound for everyone, while alerts still pop up and "
                "still require acknowledgment."
            ),
            "default": True,
        },
        {
            "key": "allow_group_workflows",
            "type": "switch",
            "label": "Enable Group Workflows",
            "help": (
                "Permitted group members can create, manage and run workflows from "
                "group workspaces. Owners and Admins may author them unless "
                "Workspaces > Workspace Types restricts group agent, action and "
                "workflow management to Owners."
            ),
            "default": False,
        },
        {
            "key": "require_group_assignment_for_group_workflows",
            "type": "switch",
            "label": "Require Group Assignment to Use Workflow",
            "help": (
                "Narrows group workflows to an explicit allow list. Every other "
                "group loses the capability, so assign the groups that need it "
                "before turning this on."
            ),
            "default": False,
            "depends_on": {"key": "allow_group_workflows", "equals": True},
        },
        {
            "key": "group_workflow_allowed_group_ids",
            "type": "group_picker",
            "label": "Assigned Groups",
            "help": (
                "The groups that may create, manage and run group workflows while "
                "assignment is required."
            ),
            "default": [],
            "search_endpoint": "/api/v2/admin/groups",
            "depends_on": [
                {"key": "allow_group_workflows", "equals": True},
                {
                    "key": "require_group_assignment_for_group_workflows",
                    "equals": True,
                },
            ],
        },
        {
            "key": "workflow_max_auto_invoke_attempts",
            "type": "number",
            "label": "Workflow Agent Action Limit",
            "help": (
                "Maximum automatic tool or action calls an agent can make during one "
                "workflow run. Default is 60; increase for large document sets."
            ),
            "default": 60,
            "min": 1,
            "max": 500,
            "step": 1,
            "notice_level": "warning",
            "notice": (
                f"Values above {WORKFLOW_AUTO_INVOKE_CAPACITY_THRESHOLD} are "
                "capacity-sensitive. Enable Cosmos DB Throughput automation in "
                "SimpleChat so the app can monitor RU pressure and scale up Cosmos "
                "when needed, and also monitor Azure OpenAI throttling, App Service "
                "CPU and memory, and downstream service latency."
            ),
        },
        {
            "key": "workflow_max_tasks",
            "type": "number",
            "label": "Workflow Task Limit",
            "help": (
                "Maximum ordered instruction tasks users can add to one workflow. "
                "Default is 50; supported range is 1-100."
            ),
            "default": 50,
            "min": 1,
            "max": 100,
            "step": 1,
        },
        {
            "key": "enable_workflow_tagging",
            "type": "switch",
            "label": "Workflows May Tag Documents",
            "help": (
                "Adds a workflow task that reads documents and adds the tags that fit, following rules its "
                "author writes. It adds tags that exist in the workspace, and never removes one. "
                "A group's workflow needs an Owner, Admin or Document Manager."
            ),
            "default": False,
        },
        {
            "key": "workflow_tagging_max_documents_per_run",
            "type": "number",
            "label": "Documents Tagged per Run",
            "help": "The most documents one tagging task reads in a run, starting with the oldest. The rest wait for the next run.",
            "default": 200,
            "min": 1,
            "max": 2000,
            "depends_on": {"key": "enable_workflow_tagging", "equals": True},
        },
        {
            "key": "enable_workflow_tag_creation",
            "type": "switch",
            "label": "Workflows May Create Tags",
            "help": (
                "Lets a tagging task create a tag when its rules ask for one the workspace doesn't have. "
                "Each workspace also has its own switch for this, and each task says how many tags it may create in a run."
            ),
            "default": False,
            "depends_on": {"key": "enable_workflow_tagging", "equals": True},
        },
        {
            "key": "workflow_max_loop_items",
            "type": "number",
            "label": "Workflow Loop Item Limit",
            "help": (
                "Maximum actual items visited by each For each loop in a new personal "
                "or group workflow run. Authors may choose a lower maximum. Oversized "
                "inputs are rejected, never truncated. Active runs keep their admitted limit."
            ),
            "default": WORKFLOW_LOOP_ITEMS_DEFAULT,
            "min": WORKFLOW_LOOP_ITEMS_MIN,
            "max": WORKFLOW_LOOP_ITEMS_MAX,
            "step": 1,
        },
        {
            "key": "workflow_max_repeat_iterations",
            "type": "number",
            "label": "Workflow Repeat Iteration Limit",
            "help": (
                "Maximum rounds allowed in one automatic Repeat until batch in a new "
                "personal or group workflow run. Authors must choose a per-block maximum; "
                "new runs above this ceiling are rejected, never shortened. Active runs "
                "and manual continuation keep their admitted limit. Another batch does "
                "not reset the run's execution-admission budget or elapsed deadline."
            ),
            "default": WORKFLOW_REPEAT_ITERATIONS_DEFAULT,
            "min": WORKFLOW_REPEAT_ITERATIONS_MIN,
            "max": WORKFLOW_REPEAT_ITERATIONS_MAX,
            "step": 1,
        },
        {
            "key": "workflow_min_schedule_interval_seconds",
            "type": "number",
            "label": "Workflow Minimum Schedule Interval (seconds)",
            "help": (
                "Shortest repeat interval, in seconds, allowed when a personal or group "
                "workflow interval schedule is created or changed, including workflows from chat. Workflows already saved "
                "keep their schedule and keep running when this is raised. Calendar "
                "schedules are not affected. Default is 1; supported range is 1-86,400."
            ),
            "default": WORKFLOW_MIN_SCHEDULE_INTERVAL_DEFAULT,
            "min": WORKFLOW_MIN_SCHEDULE_INTERVAL_MIN,
            "max": WORKFLOW_MIN_SCHEDULE_INTERVAL_MAX,
            "step": 1,
        },
    ],
    # --- Agents & Actions -------------------------------------------------
    #
    # The V1 pane renders the whole Agents tab as one card with several nested
    # cards inside it. The fields below are filed under those nested card ids,
    # which ``ADMIN_NAV`` now names as sections, so the V2 surface can separate
    # the runtime gate from the workspace permissions and the Agents page copy
    # without the server-rendered page changing at all.
    "agents-config": [
        {
            "key": "enable_semantic_kernel",
            "type": "switch",
            "label": "Enable Agents",
            "help": (
                "Runs the Semantic Kernel agent runtime. Everything else in this "
                "group depends on it: the Agents catalog page, the global agent "
                "and action tables, and every workspace permission are all "
                "unavailable while it is off."
            ),
            "default": False,
            # Shown beneath the switch with each one's current state and a link to it,
            # because who may use what this switch makes available is decided under
            # Governance, two categories away.
            "related_settings": [
                {"key": "governance_global_agents_usage", "label": "Govern Global Agents"},
                {"key": "governance_global_actions_usage", "label": "Govern Global Actions"},
            ],
        },
        {
            "key": "per_user_semantic_kernel",
            "type": "switch",
            "label": "Workspace Mode",
            "help": (
                "Decides where agents and actions come from. Off means everyone "
                "shares one global set and an administrator picks the single agent "
                "that answers. On means each user and group keeps their own "
                "collection, and the workspace permissions become available."
            ),
            "default": False,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "enable_agent_ai_assistant",
            "type": "switch",
            "label": "Enable Ask AI in the Agent Editor",
            "help": (
                "People can describe the agent they want in plain language and the "
                "assistant fills in their unsaved draft in the V2 agent editor, "
                "highlighting each change with an undo. It only picks actions and "
                "knowledge the person can already use, and it never saves an agent."
            ),
            "default": True,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "enable_action_ai_assistant",
            "type": "switch",
            "label": "Enable Ask AI in the Action Editor",
            "help": (
                "The same assistant for the V2 action editor. It can choose an action "
                "type and fill in its configuration, but it never reads or writes "
                "credentials, never contacts the action's endpoint and never saves "
                "an action."
            ),
            "default": True,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "merge_global_semantic_kernel_with_workspace",
            "type": "switch",
            "label": "Add Global Agents and Actions to Workspaces",
            "help": (
                "Folds the global set into every workspace collection, so people "
                "see both what they built and what the organisation publishes. "
                "Without this, turning on Workspace Mode hides the global set."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_semantic_kernel", "equals": True},
                {"key": "per_user_semantic_kernel", "equals": True},
            ],
        },
        {
            # Derived by POST /api/orchestration_settings from the chosen
            # orchestration mode. The fallback scan used to render it as a live
            # switch under AI Models, where setting it did nothing.
            "key": "enable_multi_agent_orchestration",
            "type": "switch",
            "label": "Multi-Agent Orchestration",
            "help": (
                "Whether the runtime coordinates several agents rather than "
                "routing to one. Follows the orchestration mode; this deployment "
                "offers only single-agent orchestration."
            ),
            "default": False,
            "readonly": True,
            "managed_by": "Agent Orchestration",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            # Reads and writes through /api/orchestration_settings rather than the
            # settings PATCH, and draws nothing while the deployment offers a
            # single orchestration type, which is the case today.
            "type": "component",
            "component": "agent-orchestration",
            "label": "Agent Orchestration",
            "help": (
                "How a chat is routed across agents. Only appears when this "
                "deployment offers more than one orchestration type."
            ),
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
    ],
    # The organisation's agents themselves, rather than settings about them. The
    # component reads and writes through the global editor routes
    # (/api/v2/admin/agents) and the classic enable and default-agent routes, never
    # the settings draft, so each change saves on its own.
    "organization-agents-section": [
        {
            "type": "component",
            "component": "global-agents-manager",
            "label": "Global Agents",
            "help": (
                "Agents the organisation provides. Everyone uses the default agent while "
                "Workspace Mode is off; with it on, these appear beside people's own agents "
                "only when global agents are added to workspaces. Create one from scratch "
                "or from an approved template, and disable one to keep it without offering "
                "it."
            ),
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
    ],
    # Rendered by V1 only while Workspace Mode is on, which ``ADMIN_NAV`` now
    # states as a section condition, so V2 hides the section on the same terms.
    "agent-toggles-card": [
        {
            "key": "allow_user_agents",
            "type": "switch",
            "label": "Allow Personal Agents",
            "help": (
                "People can build and keep agents in their own workspace. Use a "
                "personal agent governance policy when only some of them should."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_user_agents", "label": "Govern Personal Agents"},
            ],
        },
        {
            "key": "allow_group_agents",
            "type": "switch",
            "label": "Allow Group Agents",
            "help": (
                "Groups can own agents their members share. Group workspaces must "
                "also be enabled under Workspaces, or the agents stay invisible."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_group_agents", "label": "Govern Group Agents"},
            ],
        },
        {
            "key": "allow_user_custom_endpoints",
            "type": "switch",
            "label": "Allow Personal Custom Endpoints",
            "help": (
                "People can point their own agents at a model endpoint they "
                "configure themselves instead of the deployment's shared models. "
                "This lets model traffic leave the endpoints you administer."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_user_endpoints", "label": "Govern Personal Endpoints"},
            ],
        },
        {
            "key": "allow_group_custom_endpoints",
            "type": "switch",
            "label": "Allow Group Custom Endpoints",
            "help": (
                "The same for group-owned agents. Group workspaces must also be "
                "enabled under Workspaces."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_group_endpoints", "label": "Govern Group Endpoints"},
            ],
        },
        {
            "key": "enable_agent_template_gallery",
            "type": "switch",
            "label": "Enable Agent Template Gallery",
            "help": (
                "Gives workspace users a gallery of approved agents to start from "
                "rather than a blank editor, and adds the Agent Template Approvals "
                "section below."
            ),
            "default": True,
        },
    ],
    # Customises the /agents catalog page. That page carries
    # @enabled_required('enable_semantic_kernel'), so none of this copy is
    # reachable while agents are off -- which is why every field depends on it.
    "agents-page-customization-card": [
        {
            "key": "agents_page_title",
            "type": "text",
            "label": "Hero Title",
            "help": "Headline at the top of the Agents catalog page.",
            "default": "Find your next AI partner",
            "max_length": 120,
            "fallback_when_empty": True,
            "group": "Hero",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_subtitle",
            "type": "text",
            "label": "Hero Subtitle",
            "help": "Supporting line under the headline.",
            "default": "Explore specialized agents built to accelerate how you work.",
            "max_length": 240,
            "fallback_when_empty": True,
            "group": "Hero",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_hero_color_mode",
            "type": "select",
            "label": "Hero Color Mode",
            "help": "A flat colour, or a gradient between the two colours below.",
            "default": "single",
            "options": [
                {"value": "single", "label": "Single color"},
                {"value": "two_tone", "label": "Two tone gradient"},
            ],
            "group": "Hero",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_hero_primary_color",
            "type": "color",
            "label": "Primary Color",
            "help": "Hero background, and the first stop of the gradient.",
            "default": "#0f172a",
            "group": "Hero",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_hero_secondary_color",
            "type": "color",
            "label": "Secondary Color",
            "help": "Second stop of the gradient.",
            "default": "#1e293b",
            "group": "Hero",
            "depends_on": [
                {"key": "enable_semantic_kernel", "equals": True},
                {"key": "agents_page_hero_color_mode", "equals": "two_tone"},
            ],
        },
        {
            "key": "agents_page_disclaimer_markdown",
            "type": "textarea",
            "label": "Disclaimer or Guidance Text",
            "help": (
                "Shown under the hero. Use it for who to contact about a new agent, "
                "or the governance reminder people need before picking one."
            ),
            "default": "",
            "rows": 4,
            "markdown": True,
            "max_length": 3000,
            "placeholder": "Need a new agent? Contact ai-support@example.com.",
            "group": "Guidance",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_show_instructions_in_details",
            "type": "switch",
            "label": "Show Agent Instructions in Details",
            "help": (
                "Reveals an agent's system prompt in its details popup and in the "
                "catalog API response. Turn it off when instructions carry wording "
                "or internal references you would rather not publish."
            ),
            "default": True,
            "group": "Guidance",
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_promoted_popular_order",
            "type": "select",
            "label": "Promoted Placement",
            "help": (
                "Where promoted agents sit relative to the ones that earned their "
                "place through usage."
            ),
            "default": "before",
            "options": [
                {"value": "before", "label": "Before actual popular agents"},
                {"value": "after", "label": "After actual popular agents"},
                {"value": "mixed", "label": "Mixed in by usage"},
            ],
            "group": "Promoted agents",
            "collapsed": True,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_promoted_popular_tag_enabled",
            "type": "switch",
            "label": "Show Promoted Tag",
            "help": "Marks promoted agents so their placement is not mistaken for usage.",
            "default": True,
            "group": "Promoted agents",
            "collapsed": True,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
        {
            "key": "agents_page_promoted_popular_tag_label",
            "type": "text",
            "label": "Promoted Tag Label",
            "help": "Wording of that tag.",
            "default": "Promoted",
            "max_length": 40,
            "fallback_when_empty": True,
            "group": "Promoted agents",
            "collapsed": True,
            "depends_on": [
                {"key": "enable_semantic_kernel", "equals": True},
                {"key": "agents_page_promoted_popular_tag_enabled", "equals": True},
            ],
        },
        {
            # Writes agents_page_promoted_popular_agents into the draft. The list
            # is normalized on save by the delegated normalizer below.
            "type": "component",
            "component": "promoted-popular-agents",
            "key": "agents_page_promoted_popular_agents",
            "label": "Promoted Agents",
            "help": (
                "Puts chosen agents in the Popular tab before they have any usage "
                "behind them, which is how a brand new agent gets discovered. "
                "People only ever see agents already visible to them."
            ),
            "group": "Promoted agents",
            "collapsed": True,
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
    ],
    "agent-template-approvals-section": [
        {
            "key": "agent_templates_allow_user_submission",
            "type": "switch",
            "label": "Allow User Template Submissions",
            "help": (
                "Workspace users can offer an agent they built as a template for "
                "everyone else, which is how a gallery grows without an admin "
                "authoring every entry."
            ),
            "default": True,
        },
        {
            "key": "agent_templates_require_approval",
            "type": "switch",
            "label": "Require Admin Approval",
            "help": (
                "Holds submissions in the approvals queue instead of publishing "
                "them straight into the gallery."
            ),
            "default": True,
            "depends_on": {"key": "agent_templates_allow_user_submission", "equals": True},
        },
        {
            # Reviewing submissions happens in the shared approvals queue, which
            # the classic Approvals page serves; this only points there.
            "type": "component",
            "component": "agent-template-approvals-link",
            "label": "Approvals queue",
            "help": (
                "Review, approve and remove submitted templates in the approvals queue, "
                "beside the other requests an administrator handles."
            ),
        },
    ],
    # --- Actions ----------------------------------------------------------
    #
    # Analyze and Comparison are stored as one nested object rather than as six
    # top-level keys, so each field names the path it writes and the container is
    # reassembled on save. Both limits are bounded by
    # DOCUMENT_ACTION_LIMIT_BOUNDS, which the container normalizer enforces.
    "document-action-capabilities-card": [
        {
            "key": "document_action_analyze_enabled",
            "settings_path": ["document_action_capabilities", "analyze", "enabled"],
            "type": "switch",
            "label": "Enable Analyze",
            "help": (
                "Offers Analyze in the Action menu in chat and workflows. It reads "
                "the selected documents in full rather than searching them, so an "
                "answer covers every one instead of the passages a search returned."
            ),
            "default": True,
            "group": "Analyze",
        },
        {
            "key": "document_action_analyze_chat_max_documents",
            "settings_path": ["document_action_capabilities", "analyze", "chat_max_documents"],
            "type": "number",
            "label": "Analyze: Chat Document Limit",
            "help": (
                "Most documents one chat message may analyze. Each one is read in "
                "full, so this bounds how long a single message can take and how "
                "much it costs."
            ),
            "default": DOCUMENT_ACTION_CHAT_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_CHAT_MIN_LIMIT,
            "max": DOCUMENT_ACTION_CHAT_MAX_LIMIT,
            "group": "Analyze",
            "depends_on": {"key": "document_action_analyze_enabled", "equals": True},
        },
        {
            "key": "document_action_analyze_workflow_max_documents",
            "settings_path": [
                "document_action_capabilities",
                "analyze",
                "workflow_max_documents",
            ],
            "type": "number",
            "label": "Analyze: Workflow Document Limit",
            "help": (
                "The same limit for a workflow run, which is not waiting on someone "
                "watching a chat and so can be allowed a far larger batch."
            ),
            "default": DOCUMENT_ACTION_WORKFLOW_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_WORKFLOW_MIN_LIMIT,
            "max": DOCUMENT_ACTION_WORKFLOW_MAX_LIMIT,
            "group": "Analyze",
            "depends_on": {"key": "document_action_analyze_enabled", "equals": True},
        },
        {
            "key": "document_action_comparison_enabled",
            "settings_path": ["document_action_capabilities", "comparison", "enabled"],
            "type": "switch",
            "label": "Enable Document Comparison",
            "help": (
                "Offers Document Comparison in the Action menu. It reads one "
                "baseline document against the others selected, which is what "
                "answers questions about what changed between versions."
            ),
            "default": True,
            "group": "Comparison",
        },
        {
            "key": "document_action_comparison_chat_max_documents",
            "settings_path": [
                "document_action_capabilities",
                "comparison",
                "chat_max_documents",
            ],
            "type": "number",
            "label": "Comparison: Chat Document Limit",
            "help": "Most documents one chat message may compare, including the baseline.",
            "default": DOCUMENT_ACTION_CHAT_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_CHAT_MIN_LIMIT,
            "max": DOCUMENT_ACTION_CHAT_MAX_LIMIT,
            "group": "Comparison",
            "depends_on": {"key": "document_action_comparison_enabled", "equals": True},
        },
        {
            "key": "document_action_comparison_workflow_max_documents",
            "settings_path": [
                "document_action_capabilities",
                "comparison",
                "workflow_max_documents",
            ],
            "type": "number",
            "label": "Comparison: Workflow Document Limit",
            "help": "The same limit for a workflow run.",
            "default": DOCUMENT_ACTION_WORKFLOW_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_WORKFLOW_MIN_LIMIT,
            "max": DOCUMENT_ACTION_WORKFLOW_MAX_LIMIT,
            "group": "Comparison",
            "depends_on": {"key": "document_action_comparison_enabled", "equals": True},
        },
        {
            "key": "document_action_merge_enabled",
            "settings_path": ["document_action_capabilities", "merge", "enabled"],
            "type": "switch",
            "label": "Enable Merge",
            "help": (
                "Lets chat orchestration combine the rows of several CSV or Excel files "
                "into one table, lining up columns that differ when asked, then deliver it "
                "as a CSV or Excel file. Rows are appended exactly by code, not rewritten by "
                "a model. Also allows inspecting the files' columns first."
            ),
            "default": True,
            "group": "Merge",
        },
        {
            "key": "document_action_merge_chat_max_documents",
            "settings_path": ["document_action_capabilities", "merge", "chat_max_documents"],
            "type": "number",
            "label": "Merge: Chat Document Limit",
            "help": (
                "Most files one chat request may merge or inspect. Merging is cheaper than "
                "Analyze because no model reads the files, so this can be higher."
            ),
            "default": DOCUMENT_ACTION_MERGE_CHAT_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_CHAT_MIN_LIMIT,
            "max": DOCUMENT_ACTION_CHAT_MAX_LIMIT,
            "group": "Merge",
            "depends_on": {"key": "document_action_merge_enabled", "equals": True},
        },
        {
            "key": "document_action_merge_workflow_max_documents",
            "settings_path": ["document_action_capabilities", "merge", "workflow_max_documents"],
            "type": "number",
            "label": "Merge: Workflow Document Limit",
            "help": "The same limit for a workflow run, where large batches belong.",
            "default": DOCUMENT_ACTION_MERGE_WORKFLOW_DEFAULT_LIMIT,
            "min": DOCUMENT_ACTION_WORKFLOW_MIN_LIMIT,
            "max": DOCUMENT_ACTION_WORKFLOW_MAX_LIMIT,
            "group": "Merge",
            "depends_on": {"key": "document_action_merge_enabled", "equals": True},
        },
        {
            "key": "document_action_merge_chat_max_rows",
            "settings_path": ["document_action_capabilities", "merge", "chat_max_rows"],
            "type": "number",
            "label": "Merge: Chat Row Limit",
            "help": (
                "Most rows one chat merge may produce. A few very large files can cost more "
                "than many small ones, so rows are limited as well as files."
            ),
            "default": DOCUMENT_ACTION_MERGE_CHAT_DEFAULT_ROWS,
            "min": DOCUMENT_ACTION_MERGE_ROW_MIN_LIMIT,
            "max": DOCUMENT_ACTION_MERGE_ROW_MAX_LIMIT,
            "group": "Merge",
            "depends_on": {"key": "document_action_merge_enabled", "equals": True},
        },
        {
            "key": "document_action_merge_workflow_max_rows",
            "settings_path": ["document_action_capabilities", "merge", "workflow_max_rows"],
            "type": "number",
            "label": "Merge: Workflow Row Limit",
            "help": "The same row limit for a workflow run.",
            "default": DOCUMENT_ACTION_MERGE_WORKFLOW_DEFAULT_ROWS,
            "min": DOCUMENT_ACTION_MERGE_ROW_MIN_LIMIT,
            "max": DOCUMENT_ACTION_MERGE_ROW_MAX_LIMIT,
            "group": "Merge",
            "depends_on": {"key": "document_action_merge_enabled", "equals": True},
        },
    ],
    # Rendered by V1 only while Workspace Mode is on, matching agent-toggles-card.
    "plugin-feature-toggles": [
        {
            "key": "allow_user_plugins",
            "type": "switch",
            "label": "Allow Personal Actions",
            "help": (
                "People can create actions in their own workspace. This is a wider "
                "grant than a personal agent: an action carries an endpoint and the "
                "credentials to reach it, so the traffic an agent generates is no "
                "longer limited to destinations you configured."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_user_actions", "label": "Govern Personal Actions"},
            ],
        },
        {
            "key": "allow_group_plugins",
            "type": "switch",
            "label": "Allow Group Actions",
            "help": (
                "The same for a group's shared actions. Group workspaces must also "
                "be enabled under Workspaces."
            ),
            "default": False,
            "related_settings": [
                {"key": "governance_group_actions", "label": "Govern Group Actions"},
            ],
        },
    ],
    "gpt-config": [
        {
            "type": "component",
            "component": "chat-mode-notice",
            "label": "Which endpoint chat is using",
            "help": (
                "Connections and the classic single endpoint are two separate routes, and "
                "only one of them is live at a time. This says which."
            ),
        },
        {
            "key": "default_model_selection",
            "type": "component",
            "component": "chat-default-model",
            "label": "Default chat model",
            "help": (
                "Used when nothing else has chosen a model -- a new conversation, or work "
                "started outside the chat window. Only models that are enabled on an "
                "enabled connection can be picked, because anything else is cleared the "
                "next time the connections are saved."
            ),
        },
        {
            "key": "enable_default_model_for_new_conversations",
            "type": "switch",
            "label": "Apply default model to new chats",
            "help": (
                "Starts new non-agent conversations with the default chat model above "
                "instead of the user's last selected model."
            ),
            "default": False,
        },
        {
            "key": "default_reasoning_effort",
            "type": "select",
            "label": "Default reasoning effort",
            "help": (
                "Applies when new conversation defaults are enabled; unsupported effort "
                "values are ignored for models that do not accept them."
            ),
            "default": "",
            "options": [
                {"value": "", "label": "Model default"},
                {"value": "none", "label": "None"},
                {"value": "minimal", "label": "Minimal"},
                {"value": "low", "label": "Low"},
                {"value": "medium", "label": "Medium"},
                {"value": "high", "label": "High"},
            ],
            "depends_on": {
                "key": "enable_default_model_for_new_conversations",
                "equals": True,
            },
        },
        # `enable_gpt_apim` deliberately has no field here. It belongs to the classic
        # single endpoint, and a connection now carries its own API Management
        # configuration, so a switch in this section would be a second control for a
        # route connections do not use. It is named in SUPPRESSED_CAPABILITY_KEYS so the
        # fallback scan does not draw one anyway.
    ],
    "core-plugin-toggles": [
        {
            "key": "enable_time_plugin",
            "type": "switch",
            "label": "Time",
            "help": (
                "Lets an agent read the current date and time and calculate with "
                "them. Without it a model answers date questions from its training "
                "data, which is always out of date."
            ),
            "default": True,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_http_plugin",
            "type": "switch",
            "label": "HTTP",
            "help": (
                "Lets an agent fetch a URL directly. This is the one built-in action "
                "that reaches outside the deployment, so turn it off where agents "
                "should only use the connectors you configured."
            ),
            "default": True,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_wait_plugin",
            "type": "switch",
            "label": "Wait",
            "help": "Lets an agent pause, which workflows use to space out repeated calls.",
            "default": True,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_math_plugin",
            "type": "switch",
            "label": "Math",
            "help": (
                "Lets an agent calculate rather than predict an answer, which is why "
                "arithmetic in a reply can be relied on."
            ),
            "default": True,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_text_plugin",
            "type": "switch",
            "label": "Text",
            "help": "Lets an agent format, trim and reshape text deterministically.",
            "default": True,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_default_embedding_model_plugin",
            "type": "switch",
            "label": "Default Embedding Model",
            "help": (
                "Exposes the embedding model to agents for similarity work outside "
                "the normal document search path. Off by default; document search "
                "already embeds without it."
            ),
            "default": False,
            "group": "Built-in actions",
            "collapsed": True,
        },
        {
            "key": "enable_fact_memory_plugin",
            "type": "switch",
            "label": "Fact Memory",
            "help": (
                "Lets an agent store, update and remove durable facts and "
                "instructions for the current user or group."
            ),
            "default": True,
            "readonly": True,
            "managed_by": "Chat \u203a Chat Experience \u203a Fact Memory",
            "group": "Managed elsewhere",
        },
        {
            "key": "enable_tabular_processing_plugin",
            "type": "switch",
            "label": "Tabular Processing",
            "help": (
                "Lets an agent analyse a CSV or XLSX file as a whole dataset rather "
                "than as retrieved passages. The application recomputes this from "
                "Enhanced Citations on every settings read, so it cannot be set "
                "independently."
            ),
            "default": False,
            "readonly": True,
            "managed_by": "Chat \u203a Citations \u203a Enhanced",
            "group": "Managed elsewhere",
        },
    ],
    # --- Enterprise Connections -------------------------------------------
    #
    # One switch per Microsoft 365 source. The component reads and writes the global
    # action behind each switch through /api/admin/enterprise-connections/m365, never
    # the settings draft, the way the Global Actions manager uses its own routes.
    "m365-enterprise-connection": [
        {
            "type": "component",
            "component": "m365-enterprise-connection",
            "label": "Microsoft 365",
            "help": (
                "Turn on a source to let people connect it from their Profile and use it in "
                "chat and workflows. The operations you allow are the most anyone's own or "
                "group action can do, and they decide which permissions Microsoft asks people "
                "to grant when they sign in."
            ),
        },
        {
            "key": "require_member_of_m365_user",
            "type": "switch",
            "label": "Require M365User App Role",
            "help": (
                "Narrows Microsoft 365 to holders of the M365User app role, so it can be "
                "rolled out to a named audience first. Everyone else sees no Microsoft 365 "
                "sources in Profile, chat, agents, orchestration or workflows, and can't run "
                "a workflow that reads Microsoft 365. Turning this on doesn't revoke Run as "
                "approvals already given: their owners' scheduled runs continue until the "
                "approval is revoked. Assign the role in the Enterprise App before turning "
                "this on, or nobody will be able to use Microsoft 365."
            ),
            "default": False,
            "group": {"id": "access", "label": "Access", "variant": "access"},
        },
    ],
    "m365-retrieval-configuration": [
        {
            "key": "m365_retrieval_provider",
            "type": "select",
            "label": "Retrieval provider",
            "help": (
                "Auto uses Copilot Retrieval for verified licensed users in supported "
                "clouds and delegated Microsoft Graph otherwise. Microsoft Graph "
                "always uses the ordinary file-search and read path. No pay-as-you-go."
            ),
            "default": "auto",
            "options": [
                {"value": "auto", "label": "Auto"},
                {"value": "graph", "label": "Microsoft Graph"},
            ],
        },
        {
            "key": "m365_trusted_download_hosts",
            # Preserve complete host names for transport validation, without client truncation.
            "type": "textarea",
            "label": "Additional trusted file-download hosts",
            "help": (
                "For custom clouds, enter up to 30 deployment-approved DNS host names "
                "on separate lines or separated by commas. These are needed "
                "for file-download redirects, not sites or folders users may search. "
                "Do not add arbitrary Internet hosts."
            ),
            "default": [],
            "rows": 3,
        },
    ],
    # The organisation's actions themselves. The built-in toggles that used to sit
    # here live in core-plugin-toggles, so this section holds no setting at all:
    # the component reads and writes through the global editor routes
    # (/api/v2/admin/actions) and the classic enable route, never the settings draft.
    "actions-config": [
        {
            "type": "component",
            "component": "global-actions-manager",
            "label": "Global Actions",
            "help": (
                "Connections to APIs, databases, MCP servers and other services that "
                "global agents can call. Workspaces see them too when global agents and "
                "actions are added to workspaces. Disable one to keep its configuration "
                "without loading it."
            ),
            "depends_on": {"key": "enable_semantic_kernel", "equals": True},
        },
    ],
    # The shared map server is a map source for the Azure Maps action. SimpleChat calls it with its own
    # managed identity, so there is no key here: only where it is and which token audience it accepts.
    "shared-map-server-card": [
        {
            "key": "enable_shared_map_server",
            "type": "switch",
            "label": "Enable Shared Map Server",
            "help": (
                "Lets Azure Maps actions use SimpleChat's shared map server, which keeps one persistent map per "
                "piece of work that agents add to in phases. Deploy it with "
                "application/external_apps/map_server/deploy/Deploy-MapServer.ps1 first."
            ),
            "default": False,
        },
        {
            "key": "shared_map_server_url",
            "type": "text",
            "input_type": "url",
            "group": "Connection",
            "label": "Map Server URL",
            "help": "The URL the deploy script prints. It must use https.",
            "default": "",
            "max_length": 500,
            "placeholder": "https://my-simplechat-mapserver.azurewebsites.net",
            "depends_on": {"key": "enable_shared_map_server", "equals": True},
        },
        {
            "key": "shared_map_server_audience",
            "type": "text",
            "group": "Connection",
            "label": "Token Audience",
            "help": "The map server's application ID URI. SimpleChat's identity needs its MapServer.ActOnBehalf role.",
            "default": "",
            "max_length": 300,
            "placeholder": "api://00000000-0000-0000-0000-000000000000",
            "depends_on": {"key": "enable_shared_map_server", "equals": True},
        },
    ],
    # --- Inbound MCP ------------------------------------------------------
    #
    # The whole card is gated by ENABLE_MCP_UI, an App Service application
    # setting with no entry in the settings document, so the fields depend on a
    # runtime flag rather than a settings key. When the flag is off the section
    # still renders, showing only the notice that explains how to turn it on --
    # which is why the notice depends on the same flag being false.
    "inbound-mcp-configuration": [
        {
            "type": "component",
            "component": "inbound-mcp-disabled-notice",
            "label": "Inbound MCP preview",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": False},
        },
        {
            # Ungrouped so it leads the section: a request that passes every check
            # below still gets no tools until a source governance policy allows the
            # person, and that is the step administrators miss.
            "type": "component",
            "component": "inbound-mcp-governance-shortcut",
            "label": "Who can use inbound MCP",
            "help": (
                "Passing every check below still returns no tools until an inbound MCP "
                "source policy under Governance allows the person."
            ),
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "enable_inbound_mcp_server",
            "type": "switch",
            "label": "Enable Inbound MCP Server",
            "help": (
                "Accepts requests from external MCP clients such as an editor. "
                "Access stays deny-by-default afterwards: a request must also pass "
                "the delegated scope, the Entra role, the client allowlist, the "
                "source allowlist, and a governance policy. Turn this on last."
            ),
            "default": False,
            "group": "Runtime gate",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_required_scope",
            "type": "text",
            "label": "Required Delegated Scope",
            "help": (
                "The delegated scope a user's client must present. It has to match "
                "the scope exposed on the Entra application registration, or every "
                "request is refused."
            ),
            "default": "DelegatedMcpServerAccess",
            "max_length": 128,
            "fallback_when_empty": True,
            "group": "Runtime gate",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_required_user_role",
            "type": "text",
            "label": "Required Delegated User Role",
            "help": (
                "The Entra app role a signed-in user must hold. This decides who "
                "may connect at all; which tools they then get is decided by "
                "governance policy."
            ),
            "default": "InboundMCPUserAccess",
            "max_length": 128,
            "fallback_when_empty": True,
            "group": "Runtime gate",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_required_app_role",
            "type": "text",
            "label": "Required App-Only Role",
            "help": (
                "Reserved for future service-to-service tools. No tool uses it "
                "today; personal tools require a delegated user token."
            ),
            "default": "InboundMCPAppAccess",
            "max_length": 128,
            "fallback_when_empty": True,
            "group": "Runtime gate",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "enable_inbound_mcp_rate_limits",
            "type": "switch",
            "label": "Enable Tool Throttles",
            "help": (
                "Caps how often one caller may invoke each category of tool. On by "
                "default, and enforced across app instances, so a client stuck in a "
                "loop cannot exhaust the deployment. It has no effect until the "
                "server itself is enabled."
            ),
            "default": True,
            "group": "Request limits",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_max_request_bytes",
            "type": "number",
            "label": "Max Request Bytes",
            "help": "Largest request body accepted. Anything bigger is refused unread.",
            "default": 65536,
            "min": 1024,
            "max": 1048576,
            "group": "Request limits",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_rate_limit_window_seconds",
            "type": "number",
            "label": "Throttle Window (Seconds)",
            "help": "The period each of the three limits below is counted over.",
            "default": 60,
            "min": 10,
            "max": 3600,
            "group": "Request limits",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "enable_inbound_mcp_rate_limits", "equals": True},
            ],
        },
        {
            "key": "inbound_mcp_rate_limit_read_per_window",
            "type": "number",
            "label": "Read Calls Per Window",
            "help": "Reads are cheap, so this is the most permissive of the three.",
            "default": 120,
            "min": 1,
            "max": 10000,
            "group": "Request limits",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "enable_inbound_mcp_rate_limits", "equals": True},
            ],
        },
        {
            "key": "inbound_mcp_rate_limit_search_per_window",
            "type": "number",
            "label": "Search Calls Per Window",
            "help": "Searches cost an index query each, so they are limited harder than reads.",
            "default": 30,
            "min": 1,
            "max": 10000,
            "group": "Request limits",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "enable_inbound_mcp_rate_limits", "equals": True},
            ],
        },
        {
            "key": "inbound_mcp_rate_limit_write_per_window",
            "type": "number",
            "label": "Write Calls Per Window",
            "help": "Writes change stored data, so this is the tightest limit.",
            "default": 10,
            "min": 1,
            "max": 10000,
            "group": "Request limits",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "enable_inbound_mcp_rate_limits", "equals": True},
            ],
        },
        {
            "key": "inbound_mcp_allowed_client_app_entries",
            "type": "entry_list",
            "label": "Allowed Client App IDs",
            "help": (
                "The Entra application ids permitted to connect. This list is "
                "required: while it is empty no MCP client can reach the endpoint, "
                "whatever else is configured."
            ),
            "default": [],
            "value_label": "Client app ID",
            "placeholder": "00000000-0000-0000-0000-000000000000",
            "empty_text": "No client apps allowed, so nothing can connect.",
            "group": "Allowlists",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_allow_external_tenants",
            "type": "switch",
            "label": "Allow Additional Tenant IDs",
            "help": (
                "Off restricts callers to this deployment's own tenant. Turn it on "
                "only to admit a named partner tenant; the deployment's own tenant "
                "is always included."
            ),
            "default": False,
            "group": "Allowlists",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_allowed_tenant_entries",
            "type": "entry_list",
            "label": "Allowed Tenant IDs",
            "help": "Additional tenants whose users may connect.",
            "default": [],
            "value_label": "Tenant ID",
            "placeholder": "00000000-0000-0000-0000-000000000000",
            "empty_text": "Only this deployment's tenant is allowed.",
            "group": "Allowlists",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "inbound_mcp_allow_external_tenants", "equals": True},
            ],
        },
        {
            "key": "inbound_mcp_allow_all_source_ids",
            "type": "switch",
            "label": "Allow All Source IDs",
            "help": (
                "The source is a client-supplied header, so it identifies rather "
                "than authenticates. Leaving this on accepts any value at this "
                "layer; a governance policy still decides who gets tools. Turn it "
                "off only where a gateway sets and enforces the header."
            ),
            "default": True,
            "group": "Allowlists",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_source_header",
            "type": "text",
            "label": "Source Header Name",
            "help": "The request header the source value is read from.",
            "default": "X-SimpleChat-MCP-Source",
            "max_length": 128,
            "fallback_when_empty": True,
            "group": "Allowlists",
            "depends_on": {"flag": "mcp_ui_enabled", "equals": True},
        },
        {
            "key": "inbound_mcp_allowed_source_entries",
            "type": "entry_list",
            "label": "Allowed Source IDs",
            "help": "The source values accepted when not allowing all of them.",
            "default": [],
            "value_label": "Source value",
            "empty_text": "No source values allowed, so no request passes this check.",
            "group": "Allowlists",
            "depends_on": [
                {"flag": "mcp_ui_enabled", "equals": True},
                {"key": "inbound_mcp_allow_all_source_ids", "equals": False},
            ],
        },
    ],
    "access-denied-message-section": [
        {
            "key": "access_denied_message",
            "type": "textarea",
            "label": "Access Denied Message",
            "help": (
                "Shown to someone who signed in successfully but holds none of the "
                "roles the application requires. Name the team that grants access, "
                "since the person reading it cannot get any further on their own."
            ),
            "default": (
                "You are logged in but do not have the required permissions to access "
                "this application.\nPlease contact an administrator for access."
            ),
            "rows": 3,
            "max_length": ACCESS_DENIED_MESSAGE_MAX_LENGTH,
            "fallback_when_empty": True,
        },
    ],
    "keyvault-section": [
        {
            "key": "enable_key_vault_secret_storage",
            "type": "switch",
            "group": "Vault connection",
            "label": "Store agent and action secrets in Key Vault",
            "help": (
                "API keys and secrets attached to agents and actions are written to "
                "Azure Key Vault instead of the settings document, and referenced by "
                "name."
            ),
            "notice": (
                "Enabling this is effectively one-way. Secrets saved afterwards live "
                "in Key Vault and are referenced by name, so turning it back off "
                "leaves those references pointing at values the application can no "
                "longer read, breaking every agent and action that depends on them."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "key": "key_vault_name",
            "type": "text",
            "group": "Vault connection",
            "label": "Key Vault Name",
            "help": (
                "The vault resource name only, not a URL. The endpoint suffix comes "
                "from the AZURE_ENVIRONMENT App Service setting."
            ),
            "default": "",
            "max_length": 120,
            "placeholder": "my-simplechat-vault",
            "depends_on": {"key": "enable_key_vault_secret_storage", "equals": True},
        },
        {
            "key": "key_vault_identity",
            "type": "text",
            "group": "Vault connection",
            "label": "Managed Identity Client ID",
            "help": (
                "Client ID of the user-assigned managed identity. Leave blank to use "
                "the App Service system-assigned identity. Assign Key Vault Secrets "
                "Officer to that identity at vault scope; Secrets User cannot write. "
                "Legacy access policies need Get, List, Set, and Delete."
            ),
            "default": "",
            "max_length": 120,
            "depends_on": {"key": "enable_key_vault_secret_storage", "equals": True},
        },
        {
            "type": "component",
            "component": "connection-test",
            "test_type": "key_vault",
            "test_payload": {
                "vault_name": {"key": "key_vault_name"},
                "client_id": {"key": "key_vault_identity"},
            },
            "group": "Vault connection",
            "label": "Test Key Vault connection",
            "help": (
                "Lists secrets, writes and reads a unique synthetic test secret, then "
                "deletes it using the draft vault and identity above. Success requires "
                "cleanup; existing secrets are never changed. The test secret expires "
                "after ten minutes if cleanup fails, but may still need manual deletion. "
                "Soft-deleted metadata follows vault retention; the test never purges."
            ),
            "depends_on": {"key": "enable_key_vault_secret_storage", "equals": True},
        },
        {
            "key": "enable_key_vault_secret_expiration_reminders",
            "type": "switch",
            "group": "Expiration reminders",
            "label": "Track secret expiration dates",
            "help": (
                "Key Vault secret names are opaque hashes, so an expiry alert from "
                "Azure cannot be traced back to an owner. Tracking records who owns "
                "each secret, which action and field it backs, and warns before it "
                "expires."
            ),
            "notice": (
                "SimpleChat raises reminders in-app and emits the Application "
                "Insights event key_vault_expiration_reminder_triggered; it does not "
                "send email. To notify anyone, point an Azure Monitor scheduled query "
                "alert, Logic App, Function or webhook at that event, and configure "
                "the vault's own expiry alerts in Azure Monitor or Event Grid too."
            ),
            "notice_level": "info",
            "default": False,
            "depends_on": {"key": "enable_key_vault_secret_storage", "equals": True},
        },
        {
            "key": "key_vault_secret_expiration_default_lead_days",
            "type": "number",
            "group": "Expiration reminders",
            "label": "Default lead days",
            "help": "How far ahead of expiry the first reminder is raised.",
            "default": 30,
            "min": KEY_VAULT_REMINDER_MIN_LEAD_DAYS,
            "max": KEY_VAULT_REMINDER_MAX_LEAD_DAYS,
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "key": "key_vault_secret_expiration_default_contact_email",
            "type": "text",
            "input_type": "email",
            "group": "Expiration reminders",
            "label": "Default reminder email",
            "help": (
                "Used when a tracked secret names no owner of its own. This address "
                "is not emailed by SimpleChat; it is recorded so Azure Monitor or a "
                "Logic App can route to it."
            ),
            "default": "",
            "max_length": 254,
            "placeholder": "owner@example.com",
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "key": "key_vault_secret_expiration_admin_roles",
            "type": "string_list",
            "group": "Expiration reminders",
            "label": "Admin notification roles",
            "help": (
                "Roles notified in-app about global-scope reminders, meaning secrets "
                "with no individual owner. Comma separated."
            ),
            "default": KEY_VAULT_REMINDER_DEFAULT_ADMIN_ROLES,
            "fallback_when_empty": True,
            "max_item_length": 80,
            "placeholder": "Admin",
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "key": "key_vault_secret_expiration_scan_interval_seconds",
            "type": "number",
            "group": "Expiration reminders",
            "label": "Scan interval (seconds)",
            "help": (
                "How often the background sweep re-checks tracked secrets. The "
                "default of 21600 is four sweeps a day."
            ),
            "default": 21600,
            "min": KEY_VAULT_REMINDER_MIN_SCAN_SECONDS,
            "max": KEY_VAULT_REMINDER_MAX_SCAN_SECONDS,
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "key": "key_vault_secret_expiration_require_expiration",
            "type": "switch",
            "group": "Expiration reminders",
            "label": "Require an expiration date when users enable tracking",
            "help": (
                "A tracked secret with no expiry date can never raise a reminder, so "
                "this stops one being created in that state."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "key": "key_vault_secret_expiration_emit_contact_email_in_telemetry",
            "type": "switch",
            "group": "Expiration reminders",
            "label": "Include the contact email in external telemetry",
            "help": (
                "Adds contact_email to the key_vault_expiration_reminder_triggered "
                "Application Insights event. Turn this on only when downstream "
                "automation needs the address to route a notification, since it puts "
                "an email address into telemetry."
            ),
            "default": False,
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "key-vault-secret-reminders",
            "group": "Tracked secrets",
            "label": "Tracked secret inventory",
            "help": (
                "Maps each opaque vault secret name back to its owner, source and "
                "field, so an emailed Key Vault alert can be acted on."
            ),
            "depends_on": [
                {"key": "enable_key_vault_secret_storage", "equals": True},
                {"key": "enable_key_vault_secret_expiration_reminders", "equals": True},
            ],
        },
    ],
    "content-screening-section": [
        {
            "key": "enable_content_screening",
            "type": "switch",
            "role": "capability",
            "label": "Enable Content Screening",
            "help": (
                "Use the saved PII, regex, literal and optional AI rules at the selected checkpoints. "
                "Enabling creates an enabled empty baseline if none exists. With no "
                "applicable checks, new uploads use normal processing. Add checks later; "
                "emptying a policy or disabling future scans never releases existing holds."
            ),
            "default": False,
        },
        {
            "key": "enable_content_screening_workspace_uploads",
            "type": "switch",
            "group": "Where to check",
            "label": "Screen workspace uploads",
            "help": "Hold new workspace documents until their required checks and review finish. Turn this off for chat-only screening without Enhanced Citations; existing document holds stay enforced.",
            "default": True,
            "depends_on": {"key": "enable_content_screening", "equals": True},
            "requires": {
                "key": "enable_enhanced_citations",
                "label": "Enhanced Citations",
                "description": (
                    "Workspace uploads require Chat > Citations > Enhanced and its private storage. "
                    "Chat text checks do not require this storage."
                ),
            },
        },
        {
            "key": "enable_content_screening_chat_input",
            "type": "switch",
            "group": "Where to check",
            "label": "Screen submitted chat messages",
            "help": "Check typed messages against the saved global baseline before a model or action receives them. Workspace-specific additions still apply only to documents.",
            "default": False,
            "depends_on": {"key": "enable_content_screening", "equals": True},
        },
        {
            "key": "enable_content_screening_chat_output",
            "type": "switch",
            "group": "Where to check",
            "label": "Screen AI replies",
            "help": "Check the complete AI reply against the saved global baseline and replace replies with confirmed findings. Response handling is configured below.",
            "default": False,
            "depends_on": {"key": "enable_content_screening", "equals": True},
        },
        {
            "type": "component",
            "component": "content-screening-policy",
            "label": "Screening policies and scans",
            "help": "Save an empty policy or configure PII, regex, value, and model checks; policies are saved separately from Admin Settings.",
        },
    ],
    "content-safety-section": [
        {
            "key": "enable_content_safety",
            "type": "switch",
            "group": "Connection",
            "label": "Enable Content Safety",
            "help": (
                "Use Azure AI Content Safety at the selected chat checkpoints. "
                "Confirmed findings block submitted messages or remove AI replies."
            ),
            "default": False,
        },
        {
            "key": "enable_content_safety_chat_input",
            "type": "switch",
            "group": "Where to check",
            "label": "Check submitted messages with Content Safety",
            "help": "Check typed messages for harmful categories before they reach a model or action.",
            "default": True,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "enable_content_safety_chat_output",
            "type": "switch",
            "group": "Where to check",
            "label": "Check AI replies with Content Safety",
            "help": "Check complete AI replies and remove confirmed violations. How replies are shown and what happens when a check cannot finish are set under Chat check behavior.",
            "default": False,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "chat_content_output_mode",
            "type": "select",
            "group": "Chat check behavior",
            "label": "When to show AI replies",
            "help": "Streaming first cannot undo text someone already read or copied. Holding the reply still follows the failure setting if a check cannot finish.",
            "default": "stream_then_check",
            "options": [
                {"value": "stream_then_check", "label": "Stream first, then remove flagged replies"},
                {"value": "check_before_display", "label": "Check before displaying the reply"},
            ],
        },
        {
            "key": "chat_content_scan_failure_action",
            "type": "select",
            "group": "Chat check behavior",
            "label": "When a chat check cannot finish",
            "help": "Allowing content records private not-checked metadata for administrator rechecks without warning the user. Actual findings always block messages or remove replies. Document holds are not affected.",
            "default": "allow_unchecked",
            "options": [
                {"value": "allow_unchecked", "label": "Allow quietly and mark not checked for admins"},
                {"value": "block", "label": "Stop messages or remove unchecked replies"},
            ],
        },
        {
            "key": "enable_content_safety_apim",
            "type": "switch",
            "group": "Connection",
            "label": "Route through Azure API Management",
            "help": (
                "Send Content Safety calls to an APIM front end rather than the "
                "service endpoint, so they are subject to the same policy, quota and "
                "logging as the rest of your Azure AI traffic."
            ),
            "default": False,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_endpoint",
            "type": "text",
            "input_type": "url",
            "group": "Connection",
            "label": "Content Safety Endpoint",
            "help": "The resource endpoint from the Content Safety resource in Azure.",
            "default": "",
            "max_length": 500,
            "placeholder": "https://my-content-safety.cognitiveservices.azure.com/",
            "depends_on": [
                {"key": "enable_content_safety", "equals": True},
                {"key": "enable_content_safety_apim", "equals": False},
            ],
        },
        {
            "key": "content_safety_authentication_type",
            "type": "select",
            "group": "Connection",
            "label": "Authentication Type",
            "help": (
                "Managed identity avoids storing a key, and needs the Cognitive "
                "Services User role on the resource for the App Service identity."
            ),
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
            ],
            "depends_on": [
                {"key": "enable_content_safety", "equals": True},
                {"key": "enable_content_safety_apim", "equals": False},
            ],
        },
        {
            "key": "content_safety_key",
            "type": "secret",
            "group": "Connection",
            "label": "Content Safety Key",
            "help": "Either key from the Content Safety resource.",
            "default": "",
            "depends_on": [
                {"key": "enable_content_safety", "equals": True},
                {"key": "enable_content_safety_apim", "equals": False},
                {"key": "content_safety_authentication_type", "equals": "key"},
            ],
        },
        {
            "key": "azure_apim_content_safety_endpoint",
            "type": "text",
            "input_type": "url",
            "group": "Connection",
            "label": "APIM Content Safety Endpoint",
            "help": "The APIM API base URL that fronts the Content Safety resource.",
            "default": "",
            "max_length": 500,
            "depends_on": [
                {"key": "enable_content_safety", "equals": True},
                {"key": "enable_content_safety_apim", "equals": True},
            ],
        },
        {
            "key": "azure_apim_content_safety_subscription_key",
            "type": "secret",
            "group": "Connection",
            "label": "APIM Subscription Key",
            "help": "The APIM subscription key authorised for that API.",
            "default": "",
            "depends_on": [
                {"key": "enable_content_safety", "equals": True},
                {"key": "enable_content_safety_apim", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "connection-test",
            "test_type": "safety",
            "test_payload": {
                "enabled": {"value": True},
                "enable_apim": {"key": "enable_content_safety_apim"},
                "apim.endpoint": {"key": "azure_apim_content_safety_endpoint"},
                "apim.subscription_key": {
                    "key": "azure_apim_content_safety_subscription_key"
                },
                "direct.endpoint": {"key": "content_safety_endpoint"},
                "direct.key": {"key": "content_safety_key"},
                # The endpoint reads `auth_type`, not the settings key name. Sending
                # the settings name would leave the managed identity branch
                # unreachable, so the probe would test the key path on a deployment
                # that does not use it.
                "direct.auth_type": {"key": "content_safety_authentication_type"},
            },
            "group": "Connection",
            "label": "Test Content Safety connection",
            "help": (
                "Analyses a harmless sample string. Connection failures follow the shared "
                "chat failure setting and are recorded privately for administrator rechecks."
            ),
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_threshold_violence",
            "paths": ["content_safety_category_thresholds.Violence"],
            "type": "range",
            "group": "Category thresholds",
            "label": "Violence Threshold",
            "help": (
                "2 blocks Low, Medium and High; 4 allows Low and blocks Medium and "
                "High; 6 allows Low and Medium and blocks High."
            ),
            "default": CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
            "min": CONTENT_SAFETY_CATEGORY_THRESHOLD_LOW,
            "max": CONTENT_SAFETY_CATEGORY_THRESHOLD_HIGH,
            "step": 2,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_threshold_hate",
            "paths": ["content_safety_category_thresholds.Hate"],
            "type": "range",
            "group": "Category thresholds",
            "label": "Hate Threshold",
            "help": (
                "2 blocks Low, Medium and High; 4 allows Low and blocks Medium and "
                "High; 6 allows Low and Medium and blocks High."
            ),
            "default": CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
            "min": CONTENT_SAFETY_CATEGORY_THRESHOLD_LOW,
            "max": CONTENT_SAFETY_CATEGORY_THRESHOLD_HIGH,
            "step": 2,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_threshold_sexual",
            "paths": ["content_safety_category_thresholds.Sexual"],
            "type": "range",
            "group": "Category thresholds",
            "label": "Sexual Threshold",
            "help": (
                "2 blocks Low, Medium and High; 4 allows Low and blocks Medium and "
                "High; 6 allows Low and Medium and blocks High."
            ),
            "default": CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
            "min": CONTENT_SAFETY_CATEGORY_THRESHOLD_LOW,
            "max": CONTENT_SAFETY_CATEGORY_THRESHOLD_HIGH,
            "step": 2,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_threshold_self_harm",
            "paths": ["content_safety_category_thresholds.SelfHarm"],
            "type": "range",
            "group": "Category thresholds",
            "label": "Self-harm Threshold",
            "help": (
                "2 blocks Low, Medium and High; 4 allows Low and blocks Medium and "
                "High; 6 allows Low and Medium and blocks High."
            ),
            "default": CONTENT_SAFETY_CATEGORY_THRESHOLD_DEFAULT,
            "min": CONTENT_SAFETY_CATEGORY_THRESHOLD_LOW,
            "max": CONTENT_SAFETY_CATEGORY_THRESHOLD_HIGH,
            "step": 2,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_violation_message",
            "type": "textarea",
            "markdown": True,
            "group": "When a message is blocked",
            "label": "Safety Violation Message",
            "help": (
                "Replaces the blocked message in the conversation. Say what to do "
                "next -- rephrase, or raise it with a named team -- because the user "
                "cannot see what triggered the block unless you include it below."
            ),
            "default": "",
            "rows": 4,
            "max_length": CONTENT_SAFETY_VIOLATION_MESSAGE_MAX_LENGTH,
            "placeholder": "Your message was blocked by Content Safety.",
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
        {
            "key": "content_safety_include_trigger_information",
            "type": "switch",
            "group": "When a message is blocked",
            "label": "Show what triggered the block",
            "help": (
                "Appends the detected categories, their severities and any blocklist "
                "matches beneath the message. Helps users self-correct, but tells "
                "them exactly which thresholds are set."
            ),
            "default": True,
            "depends_on": {"key": "enable_content_safety", "equals": True},
        },
    ],
    "idle-timeout-section": [
        {
            "key": "enable_idle_timeout",
            "type": "switch",
            "label": "Sign out inactive users",
            "help": (
                "Ends the local session after a period without interaction, so an "
                "unattended browser on a shared machine does not stay signed in. "
                "This is a client-side timer, not a token lifetime."
            ),
            "default": False,
        },
        {
            "key": "idle_timeout_minutes",
            "type": "number",
            "label": "Sign out after (minutes)",
            "help": (
                "Minimum 10 minutes. Anything shorter interrupts people mid-task "
                "while they read a long response."
            ),
            "default": 30,
            "min": IDLE_TIMEOUT_MIN_MINUTES,
            "max": IDLE_TIMEOUT_MAX_MINUTES,
            "depends_on": {"key": "enable_idle_timeout", "equals": True},
        },
        {
            "key": "idle_warning_minutes",
            "type": "number",
            "label": "Warn after (minutes)",
            "help": (
                "When the warning dialog appears. Set it equal to the sign-out time "
                "to skip the warning entirely. A value beyond the sign-out time is "
                "lowered to match, since a warning cannot follow the sign-out."
            ),
            "default": 28,
            "min": IDLE_WARNING_MIN_MINUTES,
            "max": IDLE_TIMEOUT_MAX_MINUTES,
            "depends_on": {"key": "enable_idle_timeout", "equals": True},
        },
        {
            "key": "idle_warning_message",
            "type": "text",
            "label": "Idle Warning Message",
            "help": "Heading of the dialog offering to keep the session alive.",
            "default": "You've been inactive for a while.",
            "max_length": 200,
            "fallback_when_empty": True,
            "depends_on": {"key": "enable_idle_timeout", "equals": True},
        },
    ],
    "front-door-section": [
        {
            "key": "enable_front_door",
            "type": "switch",
            "label": "Behind Azure Front Door or a load balancer",
            "help": (
                "The App Service sees its own internal hostname, not the one users "
                "typed, so sign-in redirects would send people back to a host they "
                "cannot reach. Enabling this makes the URL below the base of every "
                "generated redirect."
            ),
            "default": False,
        },
        {
            "key": "front_door_url",
            "type": "text",
            "input_type": "url",
            "label": "Front Door URL",
            "help": (
                "The public origin only -- scheme and host, no path. This must match "
                "a redirect URI registered on the Entra app registration, or sign-in "
                "fails with a redirect mismatch."
            ),
            "default": "",
            "max_length": 500,
            "placeholder": "https://your-frontdoor.azurefd.net",
            "depends_on": {"key": "enable_front_door", "equals": True},
        },
        {
            "type": "component",
            "component": "front-door-redirect-preview",
            "label": "Generated redirects",
            "help": (
                "Register both of these on the Entra app registration before saving."
            ),
            "depends_on": {"key": "enable_front_door", "equals": True},
        },
    ],
    "rate-limit-message-section": [
        {
            "key": "enable_custom_rate_limit_message",
            "type": "switch",
            "label": "Use a custom rate limit message",
            "help": (
                "Throttled calls are retried with backoff, so this is only reached "
                "once the retries run out and the request fails with HTTP 429. Leave "
                "it off to keep the built-in wording."
            ),
            "default": False,
        },
        {
            "key": "rate_limit_message",
            "type": "textarea",
            "markdown": True,
            "label": "Rate Limit Message",
            "help": (
                "Give the retry window or an internal support channel -- the built-in "
                "text cannot know either. Clearing this falls back to the built-in "
                "message rather than showing nothing."
            ),
            "default": "",
            "rows": 5,
            "max_length": RATE_LIMIT_MESSAGE_MAX_LENGTH,
            "depends_on": {"key": "enable_custom_rate_limit_message", "equals": True},
        },
    ],
    # Governance. Each switch turns on enforcement for one class of capability, and the
    # matching feature policy then decides who passes. A switch keeps its value while
    # the feature it governs is off, so turning a feature off and on again cannot
    # silently drop the governance an administrator configured for it. That is why each
    # prerequisite below warns rather than blocks: the switch is saved now and applies
    # as soon as the feature is turned on.
    #
    # Rows pair the personal and group switch for one resource, so on a wide card the
    # left column reads as personal scope and the right as group scope.
    "governance-feature-toggles-section": [
        {
            "type": "component",
            "component": "governance-overview",
            "label": "How governance works",
            "help": (
                "Feature policies decide who may use a kind of capability; delegated "
                "item policies decide who may use one specific resource. Block lists "
                "always win."
            ),
        },
        {
            "key": "governance_user_endpoints",
            "type": "switch",
            "label": "Govern Personal Endpoints",
            "help": (
                "Checks the Personal Endpoints feature policy before someone adds, "
                "tests, or chats through a model endpoint in their own workspace."
            ),
            "default": False,
            "requires": {
                "key": "allow_user_custom_endpoints",
                "label": "Allow Personal Custom Endpoints",
                "mode": "warn",
                "target_section": "agent-toggles-card",
                "description": (
                    "Govern Personal Endpoints is kept, and applies as soon as people "
                    "may add their own endpoints under Agents & Actions > Workspace "
                    "Agent Permissions."
                ),
            },
        },
        {
            "key": "governance_group_endpoints",
            "type": "switch",
            "label": "Govern Group Endpoints",
            "help": (
                "Checks the Group Endpoints feature policy before someone adds, tests, "
                "or chats through a model endpoint in a group workspace."
            ),
            "default": False,
            "requires": {
                "key": "allow_group_custom_endpoints",
                "label": "Allow Group Custom Endpoints",
                "mode": "warn",
                "target_section": "agent-toggles-card",
                "description": (
                    "Govern Group Endpoints is kept, and applies as soon as groups may "
                    "add their own endpoints under Agents & Actions > Workspace Agent "
                    "Permissions."
                ),
            },
        },
        {
            "key": "governance_user_agents",
            "type": "switch",
            "label": "Govern Personal Agents",
            "help": (
                "Checks the Personal Agents feature policy before someone creates, "
                "edits, or chats with an agent in their own workspace."
            ),
            "default": False,
            "requires": {
                "key": "allow_user_agents",
                "label": "Allow Personal Agents",
                "mode": "warn",
                "target_section": "agent-toggles-card",
                "description": (
                    "Govern Personal Agents is kept, and applies as soon as personal "
                    "agents are allowed under Agents & Actions > Workspace Agent "
                    "Permissions."
                ),
            },
        },
        {
            "key": "governance_group_agents",
            "type": "switch",
            "label": "Govern Group Agents",
            "help": (
                "Checks the Group Agents feature policy before someone uses or manages "
                "the agents a group workspace shares."
            ),
            "default": False,
            "requires": {
                "key": "allow_group_agents",
                "label": "Allow Group Agents",
                "mode": "warn",
                "target_section": "agent-toggles-card",
                "description": (
                    "Govern Group Agents is kept, and applies as soon as group agents "
                    "are allowed under Agents & Actions > Workspace Agent Permissions."
                ),
            },
        },
        {
            "key": "governance_user_actions",
            "type": "switch",
            "label": "Govern Personal Actions",
            "help": (
                "Checks the Personal Actions feature policy, and any personal "
                "action-type policy, before someone creates or runs an action in their "
                "own workspace."
            ),
            "default": False,
            "requires": {
                "key": "allow_user_plugins",
                "label": "Allow Personal Actions",
                "mode": "warn",
                "target_section": "plugin-feature-toggles",
                "description": (
                    "Govern Personal Actions is kept, and applies as soon as personal "
                    "actions are allowed under Agents & Actions > Workspace Action "
                    "Permissions."
                ),
            },
        },
        {
            "key": "governance_group_actions",
            "type": "switch",
            "label": "Govern Group Actions",
            "help": (
                "The same check for actions in group workspaces, using the Group "
                "Actions feature policy and group action-type policies."
            ),
            "default": False,
            "requires": {
                "key": "allow_group_plugins",
                "label": "Allow Group Actions",
                "mode": "warn",
                "target_section": "plugin-feature-toggles",
                "description": (
                    "Govern Group Actions is kept, and applies as soon as group actions "
                    "are allowed under Agents & Actions > Workspace Action Permissions."
                ),
            },
        },
        {
            # Always on: the server-rendered save writes True on every save, and the
            # runtime filters the shared AI connections through this check. A switch
            # here could only ever be turned on, so it is reported, not offered.
            "key": "governance_global_endpoints",
            "type": "switch",
            "label": "Govern Global Endpoints",
            "help": (
                "Always enforced. People who pass the Global Endpoints feature policy "
                "can use the shared AI connections, and a delegated item policy can "
                "narrow one connection to particular people or groups."
            ),
            "default": True,
            "readonly": True,
            "managed_by": "SimpleChat, which always enforces it",
        },
        {
            "key": "governance_global_agents_usage",
            "type": "switch",
            "label": "Govern Global Agents",
            "help": (
                "Checks the Global Agents feature policy before someone selects or "
                "chats with an agent the organization publishes, then any delegated "
                "item policy on that agent."
            ),
            "default": False,
            "requires": {
                "key": "enable_semantic_kernel",
                "label": "Agents",
                "mode": "warn",
                "target_section": "agents-config",
                "description": (
                    "Global agent and action governance is kept, and applies as soon "
                    "as Enable Agents is turned on under Agents & Actions > Agent Runtime."
                ),
            },
        },
        {
            "key": "governance_global_actions_usage",
            "type": "switch",
            "label": "Govern Global Actions",
            "help": (
                "Checks the Global Actions feature policy and global action-type "
                "policies before an agent uses an action the organization publishes, "
                "then any delegated item policy on that action."
            ),
            "default": False,
            "requires": {
                "key": "enable_semantic_kernel",
                "label": "Agents",
                "mode": "warn",
                "target_section": "agents-config",
                "description": (
                    "Global agent and action governance is kept, and applies as soon "
                    "as Enable Agents is turned on under Agents & Actions > Agent Runtime."
                ),
            },
        },
    ],
    # Feature and item policies live in their own Cosmos containers rather than the
    # settings document, so each is a component that saves through the governance API
    # as soon as a policy is applied, separately from the page's Save bar.
    "governance-feature-policies-section": [
        {
            "type": "component",
            "component": "governance-feature-policies",
            "label": "Feature policies",
            "help": (
                "Who passes each governance switch. Block lists are checked first and "
                "always win; then Allow all, or the people and groups you list, decide. "
                "With Allow all off and nobody listed, nobody passes."
            ),
        },
    ],
    "governance-item-policies-section": [
        {
            "type": "component",
            "component": "governance-item-policies",
            "label": "Delegated item policies",
            "help": (
                "Who may use one specific global endpoint, agent, or action, one "
                "action type, one MCP destination pattern, or one inbound MCP source. "
                "When a resource has several policies, passing any one of them is "
                "enough, and a block list in any of them denies."
            ),
        },
    ],
    "governance-mcp-destination-section": [
        {
            "key": "enable_mcp_destination_governance",
            "type": "switch",
            "role": "capability",
            "label": "Enforce MCP Destination Allowlist",
            "help": (
                "Remote MCP actions may only connect to destinations a policy below "
                "allows for the action's scope and the person running it, checked on "
                "save, discovery, connection tests, and every tool call. Create policies "
                "for the servers people already use before turning this on."
            ),
            "default": False,
        },
        {
            # Deliberately not gated on the allowlist: refusing unsafe addresses is
            # worth having on its own, before any allowlist exists.
            "key": "mcp_block_unsafe_destinations",
            "type": "switch",
            "label": "Block Private and Local IP Destinations",
            "help": (
                "Refuses endpoints written as a loopback, private, link-local, or cloud "
                "metadata IP address, or a localhost name. Works with or without the "
                "allowlist."
            ),
            "default": False,
        },
        {
            "type": "status",
            "status_source": "mcp_destination_environment_policy",
            "label": "Deployment Restrictions",
            "help": (
                "App Service settings can require enforcement or blocking for the "
                "whole deployment, and nothing on this page can turn those off."
            ),
        },
        {
            "type": "component",
            "component": "governance-mcp-destination-policies",
            "label": "Destination policies",
            "help": (
                "Which remote MCP servers each scope may reach, and for whom. A policy "
                "names a destination pattern and the people or groups it applies to."
            ),
        },
    ],
    "governance-inbound-mcp-section": [
        {
            "type": "component",
            "component": "governance-inbound-mcp-policies",
            "label": "Inbound MCP source policies",
            "help": (
                "Who may use SimpleChat as an inbound MCP server, and from which "
                "accepted source. Requests are denied until a policy allows the person."
            ),
        },
    ],
    # ------------------------------------------------------------------
    # Data Lifecycle
    #
    # What happens to user data over time: retention deletes it, classification
    # labels it, and archiving decides whether a deletion can still be reviewed.
    #
    # Retention has no single switch. Each workspace type is switched on by itself
    # and carries its own pair of organization defaults, which the server-rendered
    # pane only reveals once that type is on; declaring the defaults as dependents
    # of their type's switch gives V2 the same reveal and nests them beneath it.
    #
    # The run hour and the two actions are components. The hour is stored as an int,
    # which a generic select cannot produce, and the actions call
    # /api/admin/retention-policy/* rather than saving a value.
    # ------------------------------------------------------------------
    "retention-policy-section": [
        {
            "key": "enable_retention_policy_personal",
            "type": "switch",
            "label": "Personal workspaces",
            "help": (
                "Each user chooses how long their own conversations and documents "
                "are kept. Conversations idle and documents unchanged for longer "
                "than that are deleted. Until a user chooses, the defaults below "
                "apply."
            ),
            "default": False,
        },
        {
            "key": "default_retention_conversation_personal",
            "type": "select",
            "label": "Default conversation retention",
            "help": "Applies to every user who has not chosen their own period.",
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_personal", "equals": True},
        },
        {
            "key": "default_retention_document_personal",
            "type": "select",
            "label": "Default document retention",
            "help": "Applies to every user who has not chosen their own period.",
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_personal", "equals": True},
        },
        {
            "key": "enable_retention_policy_group",
            "type": "switch",
            "label": "Group workspaces",
            "help": (
                "Group owners and admins choose how long the group's conversations "
                "and documents are kept, including members' own chats grounded in "
                "the group. Until they choose, the defaults below apply."
            ),
            "default": False,
        },
        {
            "key": "default_retention_conversation_group",
            "type": "select",
            "label": "Default conversation retention",
            "help": "Applies to every group that has not chosen its own period.",
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_group", "equals": True},
        },
        {
            "key": "default_retention_document_group",
            "type": "select",
            "label": "Default document retention",
            "help": "Applies to every group that has not chosen its own period.",
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_group", "equals": True},
        },
        {
            "key": "enable_retention_policy_public",
            "type": "switch",
            "label": "Public workspaces",
            "help": (
                "Workspace owners and admins choose how long the workspace's "
                "documents are kept, and the conversations grounded in it. Until "
                "they choose, the defaults below apply."
            ),
            "default": False,
        },
        {
            "key": "default_retention_conversation_public",
            "type": "select",
            "label": "Default conversation retention",
            "help": (
                "Applies to every public workspace that has not chosen its own "
                "period. A workspace's conversation period covers every chat "
                "grounded in it, including other users' chats with its documents, "
                "in place of their owner's personal period."
            ),
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_public", "equals": True},
        },
        {
            "key": "default_retention_document_public",
            "type": "select",
            "label": "Default document retention",
            "help": "Applies to every public workspace that has not chosen its own period.",
            "default": "none",
            "options": RETENTION_PERIOD_OPTIONS,
            "depends_on": {"key": "enable_retention_policy_public", "equals": True},
        },
        {
            # Shows the stored last and next run beside the hour, and writes the hour
            # into the draft as an int. Validated on save by
            # _COMPONENT_VALUE_VALIDATORS.
            "key": "retention_policy_execution_hour",
            "type": "component",
            "component": "retention-schedule",
            "label": "Daily run time",
            "help": (
                "Retention runs once a day at this hour, in UTC. Saving a new hour, "
                "or switching a workspace type on, reschedules the next run."
            ),
            "default": RETENTION_EXECUTION_HOUR_DEFAULT,
            "depends_on": RETENTION_ANY_SCOPE_ENABLED,
        },
        {
            "type": "component",
            "component": "retention-reset-defaults",
            "label": "Reset to the defaults",
            "help": (
                "Clears the period every user, group or public workspace of the "
                "chosen types has set, so each follows the organization defaults "
                "above. It cannot be undone; they would have to choose again."
            ),
            "depends_on": RETENTION_ANY_SCOPE_ENABLED,
        },
        {
            "type": "component",
            "component": "retention-run-now",
            "label": "Run retention now",
            "help": (
                "Deletes everything already past its period straight away instead "
                "of waiting for the daily run. Owners are told what was removed, "
                "as they are after a scheduled run."
            ),
            "depends_on": RETENTION_ANY_SCOPE_ENABLED,
        },
    ],
    "document-classification-section": [
        {
            "key": "enable_document_classification",
            "type": "switch",
            "role": "capability",
            "label": "Enable document classification",
            "help": (
                "Users label each document with one of the categories below. The "
                "label shows as a coloured badge on the document and on the "
                "conversations that cite it, and documents can be filtered by it."
            ),
            "default": False,
        },
        {
            # Writes document_classification_categories into the draft. Validated on
            # save by _COMPONENT_VALUE_VALIDATORS. Required, so a section switched on
            # with no categories reads as needing configuration: users would have
            # nothing to choose from.
            "key": "document_classification_categories",
            "type": "component",
            "component": "document-classification-categories",
            "label": "Categories",
            "help": (
                "Offered in this order wherever a user picks one. Renaming or "
                "removing a category does not change documents already labelled "
                "with it."
            ),
            "default": DOCUMENT_CLASSIFICATION_DEFAULT_CATEGORIES,
            "required": True,
            "depends_on": {"key": "enable_document_classification", "equals": True},
        },
    ],
    "conversation-archiving-section": [
        {
            "key": "enable_own_conversation_search",
            "type": "switch",
            "role": "capability",
            "label": "People can search their own conversations",
            "help": (
                "A question in chat can be answered from the other conversations the person is in, including "
                "the ones shared with them. They only find what they can open at that moment. Turning this on "
                "creates a search index in Azure AI Search and adds everyone's conversations to it in the "
                "background, newest first. Turning it off stops both, and the index keeps what it has."
            ),
            "default": False,
        },
        {
            "key": "enable_conversation_archiving",
            "type": "switch",
            "role": "capability",
            "label": "Archive deleted conversations",
            "help": (
                "A deleted conversation and its messages are copied to the archive "
                "before they are removed, and a single deleted message is hidden "
                "rather than erased. Archived copies are not shown to users; they "
                "are kept for compliance and audit review."
            ),
            "default": False,
            "notice": (
                "Retention follows this setting too: conversations past their period "
                "are archived before they are removed. Documents are always deleted "
                "permanently."
            ),
            "notice_level": "info",
        },
        {
            "key": "enable_workspace_conversation_usage_index",
            "type": "switch",
            "role": "capability",
            "label": "Record which conversations use workspace documents",
            "help": (
                "Keeps a list of the conversations that used each workspace's documents, with the "
                "title, people, dates and documents. Conversations stay on the list after they're "
                "deleted."
            ),
            "default": False,
            "notice": (
                "Older conversations are added in the background if they saved which documents they "
                "used."
            ),
            "notice_level": "info",
        },
        {
            "type": "component",
            "component": "conversation-usage-backfill",
            "label": "Past conversations",
            "help": "Shows the progress of adding older conversations to the list.",
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
        },
        {
            "key": "enable_personal_workspace_conversation_visibility",
            "type": "switch",
            "label": "Personal workspaces can list their conversations",
            "help": (
                "People can see which conversations used the documents in their personal workspace, "
                "including other people's conversations that used a document they shared."
            ),
            "default": False,
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
        },
        {
            "key": "enable_group_workspace_conversation_visibility",
            "type": "switch",
            "label": "Group owners and admins can list conversations",
            "help": (
                "They can see each conversation's title, who was in it and when it used the group's "
                "documents."
            ),
            "default": False,
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
        },
        {
            "key": "enable_public_workspace_conversation_visibility",
            "type": "switch",
            "label": "Public workspace owners and admins can list conversations",
            "help": (
                "They can see each conversation's title, who was in it and when it used the "
                "workspace's documents."
            ),
            "default": False,
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
        },
        {
            "key": "enable_legal_hold",
            "type": "switch",
            "role": "capability",
            "label": "Legal hold on group workspaces",
            "help": (
                "A group's Owner or Admin, or a Control Center administrator, can put the group on "
                "hold. This protects the group, its documents and prompts, and the conversations that "
                "used its documents from being deleted."
            ),
            "default": False,
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
            "notice": (
                "While any group is on hold, you can't turn off this setting or conversation "
                "recording."
            ),
            "notice_level": "info",
        },
        {
            "key": "enable_legal_workspaces",
            "type": "switch",
            "role": "capability",
            "label": "Legal workspaces",
            "help": (
                "People can create a group workspace for an investigation or a case, and it starts on "
                "legal hold. If you turn this off, nobody can create new ones, but existing ones stay "
                "on hold."
            ),
            "default": False,
            "depends_on": {"key": "enable_legal_hold", "equals": True},
        },
        {
            "key": "require_member_of_create_legal_workspace",
            "type": "switch",
            "label": "Require CreateLegalWorkspaces App Role",
            "help": (
                "Only people with the CreateLegalWorkspaces app role can create legal workspaces. "
                "Assign the role in the Enterprise App before you turn this on. When this is off, "
                "anyone who can create a group can create a legal workspace."
            ),
            "default": False,
            "depends_on": {"key": "enable_legal_workspaces", "equals": True},
        },
        {
            "key": "case_types",
            "type": "string_list",
            "label": "Case types",
            "help": (
                "The case types people can choose from. If you remove one, cases that already use it "
                "keep it."
            ),
            "default": [],
            "placeholder": "Civil",
            "max_item_length": CASE_TYPE_MAX_LENGTH,
            "max_entries": 100,
            "depends_on": {"key": "enable_legal_workspaces", "equals": True},
        },
        {
            # Writes case_custom_fields into the draft. Validated on save by
            # _COMPONENT_VALUE_VALIDATORS, which also gives a new field its key.
            "key": "case_custom_fields",
            "type": "component",
            "component": "case-custom-fields",
            "label": "Extra case fields",
            "help": (
                "Extra fields to show in every legal workspace's case details. If you remove a field, "
                "its values are hidden but still saved."
            ),
            "default": [],
            "depends_on": {"key": "enable_legal_workspaces", "equals": True},
        },
        {
            "key": "enable_legal_case_records",
            "type": "switch",
            "role": "capability",
            "label": "Keep case conversations with the legal workspace",
            "help": (
                "Each legal workspace keeps its own copy of the conversations that use its documents. "
                "Members can still remove a conversation from their own list if it has no files, and the "
                "workspace keeps its copy."
            ),
            "default": False,
            "depends_on": {"key": "enable_legal_workspaces", "equals": True},
        },
        {
            "key": "enable_legal_case_conversation_reading",
            "type": "switch",
            "role": "capability",
            "label": "Owner and Admins can read case conversations",
            "help": (
                "The Owner and Admins of a legal workspace can read its conversations without asking for "
                "approval. This covers conversations that started after everyone in them accepted the "
                "workspace agreement, up to the point where they use a private source from outside the "
                "case. Before a member combines the case with their own documents or another group, chat asks "
                "whether the Owner and Admins may read that too. The activity log records each conversation "
                "they open."
            ),
            "default": False,
            "depends_on": {"key": "enable_legal_case_records", "equals": True},
        },
        {
            "key": "enable_case_conversation_search",
            "type": "switch",
            "role": "capability",
            "label": "Owner and Admins can search case conversations",
            "help": (
                "The Owner and Admins of a legal workspace can have a question answered from the conversations "
                "they can read there. Turning this on creates a search index in Azure AI Search, and existing "
                "conversations are added to it in the background. For now only programs that call the chat API "
                "can search. The chat page gets a control for it in a later version."
            ),
            "default": False,
            "depends_on": {"key": "enable_legal_case_conversation_reading", "equals": True},
        },
        {
            "key": "enable_workspace_archive",
            "type": "switch",
            "role": "capability",
            "label": "Archiving of group workspaces",
            "help": (
                "A group's Owner or Admin, or a Control Center administrator, can ask to archive the group. After someone else approves, the group becomes read- "
                "only and everything in it is copied into one package, along with the conversations "
                "that used its documents. Packages are saved in the backup storage account set in "
                "Data Management."
            ),
            "default": False,
            "depends_on": {"key": "enable_workspace_conversation_usage_index", "equals": True},
            "notice": (
                "While any group is being archived, you can't turn off this setting or conversation "
                "recording."
            ),
            "notice_level": "info",
        },
        {
            "key": "enable_workspace_conversation_access_requests",
            "type": "switch",
            "role": "capability",
            "label": "Approved access to group conversations",
            "help": (
                "A group's Owner or Admin can ask to read a conversation that used the group's "
                "documents, and someone else has to approve it. Access is read-only and temporary, "
                "and every conversation they open is recorded."
            ),
            "default": False,
            "depends_on": {"key": "enable_group_workspace_conversation_visibility", "equals": True},
            "notice": "If you turn this off, nobody can read these conversations until you turn it back on.",
            "notice_level": "info",
        },
        {
            "key": "conversation_access_max_days",
            "type": "number",
            "label": "Longest access (days)",
            "help": (
                "The longest an approval can last. If you lower this, access that's already approved "
                "gets shorter too."
            ),
            "default": 30,
            "min": 1,
            "max": 365,
            "depends_on": {"key": "enable_workspace_conversation_access_requests", "equals": True},
        },
        {
            "key": "conversation_access_second_approver",
            "type": "select",
            "label": "Who can approve",
            "help": (
                "People can't approve their own request, or one that includes their own conversation. "
                "If nobody in the group can approve it, a platform administrator can."
            ),
            "default": "either",
            "options": [
                {"value": "either", "label": "Another group Owner or Admin, or a platform administrator"},
                {"value": "group", "label": "Another group Owner or Admin"},
                {"value": "platform", "label": "A platform administrator"},
            ],
            "depends_on": {"key": "enable_workspace_conversation_access_requests", "equals": True},
        },
        {
            "key": "conversation_access_notify_owner",
            "type": "select",
            "label": "Tell people their conversation can be read",
            "help": (
                "Sends a notification to everyone in the conversation when access is approved. The "
                "reader's name isn't included."
            ),
            "default": "approver_decides",
            "options": [
                {"value": "approver_decides", "label": "The approver decides each time"},
                {"value": "always", "label": "Always"},
                {"value": "never", "label": "Never"},
            ],
            "depends_on": {"key": "enable_workspace_conversation_access_requests", "equals": True},
        },
        {
            "key": "conversation_access_content_scope",
            "type": "select",
            "label": "What approved readers see",
            "help": (
                "Conversations can also use documents from other workspaces. The names of those "
                "documents are hidden, but answers may still describe what's in them."
            ),
            "default": "whole",
            "options": [
                {"value": "whole", "label": "The whole conversation"},
                {"value": "workspace_turns", "label": "Only turns that used this group's documents"},
            ],
            "depends_on": {"key": "enable_workspace_conversation_access_requests", "equals": True},
        },
        {
            "key": "enable_document_version_hashes",
            "type": "switch",
            "role": "capability",
            "label": "Hash each document version and show every version",
            "help": (
                "Saves a SHA-256 hash for each new file, along with who added it, when and how. "
                "People can see all of a document's versions from the documents list."
            ),
            "default": False,
            "notice": "Files added while this is off won't have a hash.",
            "notice_level": "info",
        },
    ],
    # ------------------------------------------------------------------
    # Scale / Redis & Caching
    #
    # Redis is the prerequisite several other sections lean on: File Sync will
    # not run without it, and the conversation and document list caches bypass
    # themselves while it is missing. Those sections declare `requires` pointing
    # at redis-cache-section, which is also what lets this card say what uses it.
    #
    # The access key and the Key Vault secret name share one stored value,
    # `redis_key`, because the server-rendered form has a single input whose
    # label follows the authentication type. `label_variants` reproduces that
    # rather than inventing a second setting.
    #
    # The live readouts -- Redis INFO metrics, the Redis Explorer and the cache
    # counters -- are bespoke components over the existing admin APIs. They own
    # no settings, so they carry no key.
    # ------------------------------------------------------------------
    "redis-cache-section": [
        {
            "key": "enable_redis_cache",
            "type": "switch",
            "label": "Enable Redis Cache",
            "help": (
                "Keeps sessions, app settings and shared caches in Redis, so several app "
                "instances behave as one. Recommended for production and for any "
                "deployment running more than one worker."
            ),
            "default": False,
            "role": "capability",
            "notice": (
                "Turning Redis on or off, or changing its connection, takes effect once "
                "every web worker and the scheduler restart together. Do not leave workers "
                "on different cache backends, and do not share one Redis database between "
                "SimpleChat deployments."
            ),
            "notice_level": "warning",
        },
        {
            "key": "redis_url",
            "type": "text",
            "label": "Redis Server Host Name",
            "help": (
                "Azure Managed Redis looks like simple-chat.eastus.redis.azure.net, and "
                "Azure Cache for Redis like simple-chat.redis.cache.windows.net."
            ),
            "default": "",
            "max_length": 255,
            "placeholder": "simple-chat.eastus.redis.azure.net",
            "required": True,
            "group": REDIS_CONNECTION_GROUP,
            "depends_on": {"key": "enable_redis_cache", "equals": True},
        },
        {
            "key": "redis_service_type",
            "type": "select",
            "label": "Redis Service",
            "help": (
                "Detection reads the host name suffix and uses port 10000 for Azure "
                "Managed Redis or 6380 for Azure Cache for Redis. Choose the service "
                "explicitly when a custom DNS name or private endpoint hides the suffix."
            ),
            "default": "auto",
            "options": [
                {"value": "auto", "label": "Detect from host name"},
                {"value": "azure_managed_redis", "label": "Azure Managed Redis"},
                {"value": "azure_cache_for_redis", "label": "Azure Cache for Redis"},
            ],
            "group": REDIS_CONNECTION_GROUP,
            "depends_on": {"key": "enable_redis_cache", "equals": True},
        },
        {
            "key": "redis_port",
            "type": "text",
            "label": "Redis Port",
            "help": (
                "Only needed for a proxy or a non-standard listener. Left blank, the port "
                "comes from the selected service."
            ),
            "default": "",
            "max_length": 5,
            "placeholder": "Leave blank to use the service's port",
            "group": REDIS_CONNECTION_GROUP,
            "depends_on": {"key": "enable_redis_cache", "equals": True},
        },
        {
            "key": "redis_auth_type",
            "type": "select",
            "label": "Redis Authentication Type",
            "help": (
                "Managed identity stores no credential. Key Vault keeps the access key in "
                "the configured vault and stores only the secret's name here."
            ),
            "default": "key",
            "options": [
                {"value": "key", "label": "Key"},
                {"value": "managed_identity", "label": "Managed Identity"},
                {"value": "key_vault", "label": "Key Vault"},
            ],
            "group": REDIS_CONNECTION_GROUP,
            "depends_on": {"key": "enable_redis_cache", "equals": True},
        },
        {
            "key": "redis_key",
            "type": "secret",
            "label": "Redis Access Key",
            "help": "Used with key authentication. Leave it blank to keep the stored key.",
            "label_variants": [
                {
                    "when": {"key": "redis_auth_type", "equals": "key_vault"},
                    "label": "Key Vault Secret Name",
                    "help": (
                        "The full name of the Key Vault secret that holds the Redis access "
                        "key. Leave it blank to keep the stored name."
                    ),
                },
            ],
            "default": "",
            "required": True,
            "group": REDIS_CONNECTION_GROUP,
            # Not `equals: "key"`: a document saved before the authentication type
            # existed stores "", which every reader treats as key authentication.
            "depends_on": [
                {"key": "enable_redis_cache", "equals": True},
                {"key": "redis_auth_type", "not_equals": "managed_identity"},
            ],
            "requires": {
                "key": "enable_key_vault_secret_storage",
                "label": "Key Vault secret storage",
                "mode": "warn",
                "target_section": "keyvault-section",
                "when": {"key": "redis_auth_type", "equals": "key_vault"},
                "description": (
                    "With Key Vault authentication Redis reads its access key from the "
                    "vault, so the connection fails until a vault is configured."
                ),
            },
        },
        {
            "type": "component",
            "component": "connection-test",
            "label": "Test Redis connection",
            "help": (
                "Connects with the values above and writes, reads and expires a short-lived "
                "test key, so a connection can be checked before it is saved."
            ),
            "test_type": "redis",
            "test_payload": {
                "endpoint": {"key": "redis_url"},
                "service_type": {"key": "redis_service_type"},
                "port": {"key": "redis_port"},
                "auth_type": {"key": "redis_auth_type"},
                "key": {
                    "key": "redis_key",
                    "when": {"key": "redis_auth_type", "not_equals": "managed_identity"},
                },
            },
            "group": REDIS_CONNECTION_GROUP,
            "depends_on": {"key": "enable_redis_cache", "equals": True},
        },
    ],
    "redis-monitoring-section": [
        {
            "type": "component",
            "component": "redis-monitoring",
            "label": "Redis health and capacity",
            "help": (
                "Availability, memory pressure, hit rate, evictions and key counts from the "
                "Redis INFO command, plus a read-only Redis Explorer for troubleshooting "
                "cache keys."
            ),
            "requires": {
                "key": "enable_redis_cache",
                "label": REDIS_CACHE_REQUIREMENT_LABEL,
                "mode": "warn",
                "target_section": REDIS_CACHE_SECTION_ID,
                "description": (
                    "Metrics are read through the Redis connection the running application "
                    "uses, so there is nothing to show until Redis is enabled."
                ),
            },
        },
    ],
    "conversation-cache-section": [
        {
            "key": "enable_conversation_cache",
            "type": "switch",
            "label": "Enable conversation cache",
            "help": (
                "Caches each user's conversation list, feed and advanced-search results by "
                "user and version, so a repeat load skips the Cosmos query. Turning it off "
                "bypasses cache reads and writes."
            ),
            "default": True,
            "role": "capability",
            "requires": {
                "key": "enable_redis_cache",
                "label": REDIS_CACHE_REQUIREMENT_LABEL,
                "mode": "warn",
                "target_section": REDIS_CACHE_SECTION_ID,
                "description": (
                    "The cache lives in Redis. Until Redis is enabled, list, feed and search "
                    "requests bypass it and read Cosmos directly."
                ),
            },
        },
        {
            "key": "conversation_cache_ttl_seconds",
            "type": "number",
            "label": "Cache TTL",
            "help": (
                "How long a cached payload lives. Version invalidation already refreshes a "
                "user's changed conversations, so this mainly bounds stale entries. Set 0 "
                "to stop writing new entries."
            ),
            "default": 120,
            "min": 0,
            "suffix": " sec",
            "depends_on": {"key": "enable_conversation_cache", "equals": True},
        },
        {
            "type": "component",
            "component": "conversation-cache-metrics",
            "label": "Cache activity",
            "help": (
                "Hits, misses, bypasses, writes and invalidations over the last 15 minutes, "
                "counted in this app worker. Application Insights remains the fleet-wide "
                "record of cache warnings and fallbacks."
            ),
        },
    ],
    "request-stream-timeouts-section": [
        {
            "key": "model_stream_read_timeout_seconds",
            "type": "range",
            "label": "Model & Stream Read Timeout",
            "help": (
                "Maximum wait for the first token from an AI model or between streamed "
                "chunks before the socket read fails. Active streams that keep emitting "
                "tokens are not interrupted by this timeout."
            ),
            "default": 120,
            "min": 30,
            "max": 600,
            "step": 15,
            "suffix": " sec",
            "notice": (
                "Worker capacity guidance: Each active chat stream holds one web worker "
                "HTTP thread and one dedicated chat-stream worker thread until it finishes, "
                "times out, or disconnects. Keeping per-chunk read timeouts, total document "
                "action deadlines, and disconnect grace windows bounded prevents stalled "
                "upstream model calls from exhausting worker threads."
            ),
            "notice_level": "info",
        },
        {
            "key": "document_action_timeout_seconds",
            "type": "range",
            "label": "Document Action Total Deadline",
            "help": (
                "Overall wall-clock budget for synchronous and multi-window document "
                "actions (Analyze and Compare). Completed durable window checkpoints are "
                "preserved if a run stops at this deadline so a retry can resume."
            ),
            "default": 300,
            "min": 60,
            "max": 900,
            "step": 30,
            "suffix": " sec",
        },
        {
            "key": "stream_disconnect_grace_seconds",
            "type": "range",
            "label": "Disconnected Stream Grace Period",
            "help": (
                "How long an in-flight stream continues running after the browser "
                "disconnects so a page refresh or brief network drop can reattach. If no "
                "client reattaches before this window expires, the stream cancels itself "
                "and frees its worker thread. Set 0 to cancel immediately on disconnect."
            ),
            "default": 60,
            "min": 0,
            "max": 300,
            "step": 15,
            "suffix": " sec",
        },
        {
            "key": "model_call_max_retries",
            "type": "range",
            "label": "Model Call Max Retries",
            "help": (
                "Maximum automatic SDK retries per model call on transient connection or "
                "rate-limit errors. Lower values release worker threads faster when an "
                "upstream model endpoint is degraded."
            ),
            "default": 1,
            "min": 0,
            "max": 3,
            "step": 1,
            "suffix": " retries",
        },
    ],
    # ------------------------------------------------------------------
    # Scale / Cosmos
    #
    # The document access index (DAI) maintains itself, so its card is mostly a
    # readout. Its tuning controls exist on the server-rendered page only while
    # `enable_dai_debug` is set, and that page has no control for the flag. V2
    # declares the flag under Operations > Debug Logging as Document Access Index
    # diagnostics, and the diagnostics fields here depend on it, so they appear as
    # soon as it is turned on. The four DAI switches the server forces on are
    # suppressed rather than declared, and the status reports them instead.
    #
    # Throughput policy fields are hidden while automation is off, as on the
    # server-rendered page. The status and actions stay visible, because manual
    # scaling and access validation do not depend on automation.
    # ------------------------------------------------------------------
    "document-access-index-section": [
        {
            "type": "component",
            "component": "document-access-index-status",
            "label": "Document access index",
            "help": (
                "The projection that replaces expensive cross-partition document access "
                "queries. Maintenance is automatic: the background job repairs fail-open "
                "records first, then runs bounded backfill batches while work remains. Read "
                "metrics show DAI-served reads, Redis cache hits, source fallbacks, RU and "
                "latency without shadow validation."
            ),
            "requires": {
                "key": "enable_app_maintenance",
                "label": "Background maintenance",
                "mode": "warn",
                "target_section": "cosmos-maintenance-section",
                "description": (
                    "Repair and backfill run inside the background maintenance job. With it "
                    "off the index stops converging, and document lists keep falling back "
                    "to slower source queries."
                ),
            },
        },
        {
            "key": "enable_document_access_index_shadow_validation",
            "type": "switch",
            "label": "Enable shadow validation",
            "help": (
                "Compares source list results to projection rows and logs mismatches "
                "without changing reads."
            ),
            "default": False,
            "group": DAI_DIAGNOSTICS_GROUP,
            "depends_on": {"key": "enable_dai_debug", "equals": True},
        },
        {
            "key": "document_access_index_backfill_batch_size",
            "type": "number",
            "label": "Backfill Batch Size",
            "help": "Documents processed per manual or scheduled batch.",
            "default": 200,
            "min": 1,
            "max": 1000,
            "suffix": " documents",
            "group": DAI_DIAGNOSTICS_GROUP,
            "depends_on": {"key": "enable_dai_debug", "equals": True},
        },
        {
            "key": "document_access_index_repair_batch_size",
            "type": "number",
            "label": "Repair Batch Size",
            "help": "Fail-open repair records reconciled before each backfill batch.",
            "default": 100,
            "min": 1,
            "max": 500,
            "suffix": " records",
            "group": DAI_DIAGNOSTICS_GROUP,
            "depends_on": {"key": "enable_dai_debug", "equals": True},
        },
        {
            "key": "enable_document_access_index_cache",
            "type": "switch",
            "label": "Redis document list cache",
            "help": (
                "Read-through Redis caching for DAI document, tag and legacy-count reads. "
                "If Redis is unavailable, reads bypass the cache and use DAI directly."
            ),
            "default": True,
            "group": DAI_READ_PATH_GROUP,
            "depends_on": {"key": "enable_dai_debug", "equals": True},
            "requires": {
                "key": "enable_redis_cache",
                "label": REDIS_CACHE_REQUIREMENT_LABEL,
                "mode": "warn",
                "target_section": REDIS_CACHE_SECTION_ID,
                "description": (
                    "Without Redis the document list cache is bypassed and every list reads "
                    "the index directly."
                ),
            },
        },
        {
            "key": "document_access_index_cache_ttl_seconds",
            "type": "number",
            "label": "Cache TTL",
            "help": (
                "Scope-version invalidation makes document changes visible immediately; the "
                "TTL clears entries nothing can reach any more."
            ),
            "default": 900,
            "min": 60,
            "max": 900,
            "suffix": " sec",
            "group": DAI_READ_PATH_GROUP,
            "depends_on": [
                {"key": "enable_dai_debug", "equals": True},
                {"key": "enable_document_access_index_cache", "equals": True},
            ],
        },
    ],
    "cosmos-maintenance-section": [
        {
            "key": "enable_app_maintenance",
            "type": "switch",
            "label": "Run background maintenance",
            "help": (
                "The recurring job that checks Cosmos composite index policies, "
                "reconciles the document access index and clears stale cache "
                "documents. Turning it off stops index repair and backfill from "
                "converging, so document lists fall back to slower source queries."
            ),
            "default": True,
            "role": "capability",
        },
        {
            "key": "enable_startup_app_maintenance",
            "type": "switch",
            "label": "Also run maintenance at startup",
            "help": (
                "Runs one maintenance pass as the application starts, so an upgrade "
                "picks up new index policies without waiting for the next scheduled "
                "run. Disable it only if startup time matters more than converging "
                "promptly after a deployment."
            ),
            "default": True,
            "depends_on": {"key": "enable_app_maintenance", "equals": True},
        },
        {
            "type": "component",
            "component": "cosmos-maintenance-status",
            "label": "Indexing policies and stale cache cleanup",
            "help": (
                "What maintenance last found, and on-demand runs of its two Cosmos tasks. "
                "Index maintenance only adds missing expected composite indexes and keeps "
                "existing policy paths. Stale cleanup is limited to obsolete cache "
                "artifacts, offers a dry run, and deletes at most one bounded batch per run."
            ),
        },
    ],
    "cosmos-throughput-section": [
        {
            "key": "cosmos_throughput_autoscale_enabled",
            "type": "switch",
            "label": "Enable Cosmos throughput automation",
            "help": (
                "A background task checks recent RU utilization on the metrics window "
                "cadence and scales the database, or each dedicated-throughput container, "
                "within the guardrails below. SimpleChat changes capacity only at 10,000 "
                "RU/s or lower; above that it monitors, and changes belong in the Azure "
                "portal, where they can take 4 to 6 hours."
            ),
            "default": False,
            "role": "capability",
        },
        {
            "type": "component",
            "component": "cosmos-throughput-console",
            "label": "Throughput status and actions",
            "help": (
                "The current mode, RU/s and utilization, with access validation and manual "
                "changes. Manual changes use the saved policy, so save any edits first."
            ),
        },
        {
            "type": "status",
            "status_source": "cosmos_throughput_resource",
            "label": "Saved target",
            "help": (
                "What automation and manual actions manage, from the saved values or, where "
                "those are blank, the App Service settings."
            ),
            "group": COSMOS_RESOURCE_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_subscription_id",
            "type": "text",
            "label": "Subscription ID",
            "default": "",
            "max_length": 64,
            "placeholder": "Uses AZURE_SUBSCRIPTION_ID when blank",
            "group": COSMOS_RESOURCE_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_resource_group",
            "type": "text",
            "label": "Resource Group",
            "default": "",
            "max_length": 90,
            "placeholder": "Uses AZURE_RESOURCE_GROUP when blank",
            "group": COSMOS_RESOURCE_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_account_name",
            "type": "text",
            "label": "Cosmos Account",
            "default": "",
            "max_length": 64,
            "placeholder": "Uses the account in AZURE_COSMOS_ENDPOINT when blank",
            "group": COSMOS_RESOURCE_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_database_name",
            "type": "text",
            "label": "Database",
            # A blank name also resolves to this database, so clearing the field is safe.
            "default": COSMOS_THROUGHPUT_DEFAULT_DATABASE_NAME,
            "max_length": 255,
            "placeholder": COSMOS_THROUGHPUT_DEFAULT_DATABASE_NAME,
            "group": COSMOS_RESOURCE_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_metrics_window_minutes",
            "type": "number",
            "label": "Metrics Window",
            "help": (
                "How much recent utilization each check reads, and how often automation "
                "runs. Scale intervals cannot be shorter than this."
            ),
            "default": 5,
            "min": 1,
            "max": 60,
            "suffix": " min",
            "group": COSMOS_METRICS_WINDOW_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_auto_scale_up_enabled",
            "type": "switch",
            "label": "Auto scale up",
            "help": "Raise throughput automatically when utilization crosses the threshold.",
            "default": True,
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_up_threshold_percent",
            "type": "number",
            "label": "Scale Up At",
            "help": "Utilization that triggers a scale up. Must be higher than Scale Down At.",
            "default": 65,
            "min": 1,
            "max": 100,
            "suffix": " %",
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_up_step_ru",
            "type": "number",
            "label": "Scale Up Step",
            "help": (
                "Added per scale up, automatic or manual. Saved in 1,000 RU/s increments, "
                "which is how Cosmos autoscale moves."
            ),
            "default": 3000,
            "min": COSMOS_THROUGHPUT_MIN_RU,
            "step": 1000,
            "suffix": " RU/s",
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_up_cooldown_minutes",
            "type": "number",
            "label": "Scale Up Interval",
            "help": "The shortest gap between scale ups. At least the metrics window.",
            "default": 5,
            "min": 1,
            "max": 1440,
            "suffix": " min",
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_max_ru",
            "type": "number",
            "label": "Maximum RU/s",
            "help": (
                "Scaling stops here. SimpleChat-managed scaling never goes above 10,000 "
                "RU/s; use the Azure portal beyond that."
            ),
            "default": COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU,
            "min": COSMOS_THROUGHPUT_MIN_RU,
            "max": COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU,
            "step": 1000,
            "suffix": " RU/s",
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_ignore_max_limit",
            "type": "switch",
            "label": "Ignore maximum guardrail",
            "help": (
                "Scale past Maximum RU/s. The 10,000 RU/s SimpleChat ceiling still applies."
            ),
            "default": False,
            "group": COSMOS_SCALE_UP_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_auto_scale_down_enabled",
            "type": "switch",
            "label": "Auto scale down",
            "help": "Lower throughput automatically when utilization stays under the threshold.",
            "default": True,
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_down_threshold_percent",
            "type": "number",
            "label": "Scale Down At",
            "help": "Utilization that allows a scale down. Must be lower than Scale Up At.",
            "default": 30,
            "min": 0,
            "max": 99,
            "suffix": " %",
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_down_step_ru",
            "type": "number",
            "label": "Scale Down Step",
            "help": "Removed per scale down, automatic or manual, in 1,000 RU/s increments.",
            "default": 1000,
            "min": COSMOS_THROUGHPUT_MIN_RU,
            "step": 1000,
            "suffix": " RU/s",
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_scale_down_cooldown_minutes",
            "type": "number",
            "label": "Scale Down Interval",
            "help": "The shortest gap between scale downs. At least the metrics window.",
            "default": 20,
            "min": 1,
            "max": 1440,
            "suffix": " min",
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_min_ru",
            "type": "number",
            "label": "Minimum RU/s",
            "help": "Scaling down stops here.",
            "default": COSMOS_THROUGHPUT_MIN_RU,
            "min": COSMOS_THROUGHPUT_MIN_RU,
            "step": 1000,
            "suffix": " RU/s",
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_ignore_min_limit",
            "type": "switch",
            "label": "Ignore minimum guardrail",
            "help": "Scale below Minimum RU/s, down to the Cosmos service minimum.",
            "default": False,
            "group": COSMOS_SCALE_DOWN_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_convert_manual_to_autoscale_enabled",
            "type": "switch",
            "label": "Convert manual throughput to Cosmos autoscale",
            "help": (
                "Before applying guardrails, automation converts manual database or "
                "dedicated container throughput to native Cosmos autoscale. The autoscale "
                "maximum keeps the current manual RU/s, rounded up to autoscale increments."
            ),
            "default": False,
            "group": COSMOS_CONTAINER_POLICY_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
        {
            "key": "cosmos_throughput_enforce_container_defaults",
            "type": "switch",
            "label": "Enforce global policy for all containers",
            "help": (
                "Every dedicated-throughput container, including ones discovered later, "
                "uses the thresholds, intervals, steps, guardrails and autoscale conversion "
                "above instead of its own policy."
            ),
            "default": False,
            "group": COSMOS_CONTAINER_POLICY_GROUP,
            "depends_on": {"key": "cosmos_throughput_autoscale_enabled", "equals": True},
        },
    ],
    "cosmos-throughput-metrics-table-section": [
        {
            # The per-container policies are edited in the workbench this component
            # opens, and staged into the draft like any other setting. The key is
            # declared here so the save path validates it and the parity test can
            # map V1's hidden JSON field to it.
            "key": "cosmos_throughput_container_policies",
            "type": "component",
            "component": "cosmos-container-metrics",
            "label": "Container throughput",
            "help": (
                "RU utilization and request units per container over the metrics window, "
                "and each container's automation policy. Containers sharing database "
                "throughput are listed for visibility but cannot be scaled individually."
            ),
        },
    ],
    "embeddings-config": [
        {
            "key": "embedding_model_selection",
            "type": "component",
            "component": "embedding-default-model-selection",
            "label": "Default embedding model",
            "help": (
                "One saved AI Connection serves document ingestion, retrieval and fact memory "
                "across personal, group and public workspaces, independently of chat and images. "
                "This selection saves immediately. Switching models, even at the same dimensions, "
                "can require a controlled rebuild; saving never automatically rebuilds stored vectors."
            ),
        },
        {
            "key": "enable_embedding_apim",
            "legacy": True,
            "type": "switch",
            "label": "Use APIM instead of direct to Azure OpenAI endpoint",
            "help": (
                "Sends embedding requests to API Management rather than straight to the "
                "Azure OpenAI resource, so a gateway can apply its own governance and "
                "monitoring. The two routes are configured separately and only the "
                "selected one is used."
            ),
            "default": False,
        },
        {
            "key": "azure_openai_embedding_endpoint",
            "legacy": True,
            "type": "text",
            "label": "Azure OpenAI Embedding Endpoint",
            "help": (
                "The Azure OpenAI resource that turns document and query text into "
                "vectors. Embeddings are not shared with chat: indexing and search use "
                "this route even when chat is pointed somewhere else entirely."
            ),
            "default": "",
            "placeholder": "https://your-resource.openai.azure.com",
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_openai_embedding_authentication_type",
            "legacy": True,
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "Managed identity avoids storing a credential and is what lets SimpleChat "
                "list the resource's deployments for you. A key authenticates to inference "
                "only."
            ),
            "default": "key",
            "options": AZURE_OPENAI_AUTH_OPTIONS,
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_openai_embedding_subscription_id",
            "legacy": True,
            "type": "text",
            "label": "Subscription ID",
            "help": (
                "Used to address the resource when listing its deployments. Inference does "
                "not need it, so an embedding route can work while the model list stays "
                "empty."
            ),
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_openai_embedding_resource_group",
            "legacy": True,
            "type": "text",
            "label": "Resource Group",
            "help": "The other half of the address the deployment list is fetched from.",
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_openai_embedding_key",
            "legacy": True,
            "type": "secret",
            "label": "Azure OpenAI Embedding Key",
            "help": (
                "Only used with key authentication. Leave it blank to keep the stored key."
            ),
            "default": "",
            # Two conditions, because this control sits inside two nested blocks on the
            # server-rendered page: the direct-connection card and the key-authentication
            # card within it. With only the authentication condition, switching the route
            # to APIM would leave a direct-connection credential on screen.
            "depends_on": [
                {"key": "enable_embedding_apim", "equals": False},
                {"key": "azure_openai_embedding_authentication_type", "equals": "key"},
            ],
        },
        {
            "key": "embedding_model",
            "legacy": True,
            "type": "component",
            "component": "embedding-model-selection",
            "label": "Embedding model",
            "help": (
                "One deployment serves every embedding SimpleChat stores. Changing it does "
                "not re-embed what is already indexed, so existing chunks keep the "
                "dimensions of the model that wrote them."
            ),
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_openai_embedding_api_version",
            "legacy": True,
            "type": "text",
            "label": "Azure OpenAI Embedding API Version",
            "help": (
                "Pin this only when a deployment needs a version other than the default; "
                "an unsupported value fails every embedding call rather than degrading."
            ),
            "default": "2024-05-01-preview",
            "depends_on": {"key": "enable_embedding_apim", "equals": False},
        },
        {
            "key": "azure_apim_embedding_endpoint",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM Endpoint",
            "help": "The API Management address that fronts the embedding deployment.",
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": True},
        },
        {
            "key": "azure_apim_embedding_api_version",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM API Version",
            "help": (
                "Whatever version the API Management operation expects. There is no "
                "default here, because a gateway can publish any version it likes."
            ),
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": True},
        },
        {
            "key": "azure_apim_embedding_deployment",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM Deployment",
            "help": (
                "The deployment name to send embedding requests to. Discovery does not "
                "reach through a gateway, so this is typed rather than picked."
            ),
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": True},
        },
        {
            "key": "azure_apim_embedding_subscription_key",
            "legacy": True,
            "type": "secret",
            "label": "Azure APIM Subscription Key",
            "help": "Leave it blank to keep the stored key.",
            "default": "",
            "depends_on": {"key": "enable_embedding_apim", "equals": True},
        },
    ],
    "image-config": [
        {
            "key": "enable_image_generation",
            "type": "switch",
            "label": "Enable Image Generation",
            "help": (
                "Offers the Image action in chat using the saved image default. "
                "This does not change chat's endpoint mode or its default model."
            ),
            "default": False,
        },
        {
            "key": "image_generation_model_selection",
            "type": "component",
            "component": "image-generation-model-selection",
            "label": "Default image model",
            "help": (
                "One model from a saved AI Connection generates images for the application. "
                "Choose a compatible model below; its connection, credentials and image "
                "route are resolved automatically. This selection saves immediately."
            ),
        },
        {
            "key": "enable_image_gen_apim",
            "legacy": True,
            "type": "switch",
            "label": "Use APIM instead of direct to Azure OpenAI endpoint",
            "help": (
                "Sends image requests to API Management rather than straight to the Azure "
                "OpenAI resource. The two routes are configured separately and only the "
                "selected one is used."
            ),
            "default": False,
            "depends_on": {"key": "enable_image_generation", "equals": True},
        },
        {
            "key": "azure_openai_image_gen_endpoint",
            "legacy": True,
            "type": "text",
            "label": "Azure OpenAI Image Generation Endpoint",
            "help": (
                "Image models are deployed separately from chat models and are often in a "
                "different region, so this rarely matches the chat endpoint."
            ),
            "default": "",
            "placeholder": "https://your-resource.openai.azure.com",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_openai_image_gen_authentication_type",
            "legacy": True,
            "type": "select",
            "label": "Authentication Type",
            "help": (
                "Managed identity avoids storing a credential and is what lets SimpleChat "
                "list the resource's deployments for you. A key authenticates to inference "
                "only."
            ),
            "default": "key",
            "options": AZURE_OPENAI_AUTH_OPTIONS,
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_openai_image_gen_subscription_id",
            "legacy": True,
            "type": "text",
            "label": "Subscription ID",
            "help": (
                "Used to address the resource when listing its deployments. Inference does "
                "not need it, so generation can work while the model list stays empty."
            ),
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_openai_image_gen_resource_group",
            "legacy": True,
            "type": "text",
            "label": "Resource Group",
            "help": "The other half of the address the deployment list is fetched from.",
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_openai_image_gen_key",
            "legacy": True,
            "type": "secret",
            "label": "Azure OpenAI Image Generation Key",
            "help": (
                "Only used with key authentication. Leave it blank to keep the stored key."
            ),
            "default": "",
            # Nested the same way as the embedding key: inside the direct-connection card
            # and the key-authentication card within it.
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
                {"key": "azure_openai_image_gen_authentication_type", "equals": "key"},
            ],
        },
        {
            "key": "image_gen_model",
            "type": "status",
            "legacy": True,
            "label": "Legacy image model",
            "help": (
                "Retained only for Classic recovery when automatic image import fails. "
                "Normal image generation uses image_generation_model_selection."
            ),
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_openai_image_gen_api_version",
            "legacy": True,
            "type": "text",
            "label": "Azure OpenAI Image Gen API Version",
            "help": (
                "Image generation moves on its own API schedule, which is why this defaults "
                "later than the chat and embedding versions. Change it only for a "
                "deployment that needs a different one. It governs the image endpoints "
                "only; a chat deployment reached through the Responses image tool uses a "
                "version new enough for that route regardless of what is set here."
            ),
            "default": "2025-04-01-preview",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": False},
            ],
        },
        {
            "key": "azure_apim_image_gen_endpoint",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM Endpoint",
            "help": "The API Management address that fronts the image deployment.",
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": True},
            ],
        },
        {
            "key": "azure_apim_image_gen_api_version",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM API Version",
            "help": (
                "Whatever version the API Management operation expects. There is no "
                "default here, because a gateway can publish any version it likes."
            ),
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": True},
            ],
        },
        {
            "key": "azure_apim_image_gen_deployment",
            "legacy": True,
            "type": "text",
            "label": "Azure APIM Deployment",
            "help": (
                "The deployment name to send image requests to. Discovery does not reach "
                "through a gateway, so this is typed rather than picked."
            ),
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": True},
            ],
        },
        {
            "key": "azure_apim_image_gen_subscription_key",
            "legacy": True,
            "type": "secret",
            "label": "Azure APIM Subscription Key",
            "help": "Leave it blank to keep the stored key.",
            "default": "",
            "depends_on": [
                {"key": "enable_image_generation", "equals": True},
                {"key": "enable_image_gen_apim", "equals": True},
            ],
        },
    ],
    # Backup & Recovery. Every section is a bespoke component: the data-management
    # settings live in their own Cosmos document (`backup_settings`) and are saved through
    # /api/admin/data-management/settings, and the inventory, jobs, migration and editor
    # are workbenches over that same admin API rather than settings at all. The V2 page
    # counts the components' unsaved settings in its Save bar and saves them after the
    # main settings. `keywords` lets the page search find a section by what it contains.
    "data-management-readiness-section": [
        {
            "type": "component",
            "component": "data-management-readiness",
            "label": "Backup readiness",
            "help": (
                "What is in place for backups, restore and migration, with a guide for "
                "each."
            ),
            "keywords": [
                "start here", "readiness", "checklist", "guide", "setup", "ru boost",
                "permissions", "business hours",
            ],
        },
    ],
    "data-management-backup-section": [
        {
            "type": "component",
            "component": "data-management-backup-runs",
            "label": "Run a backup",
            "help": (
                "Queue a full or partial backup now, and tune how backups load Cosmos DB "
                "and copy source files."
            ),
            "keywords": [
                "backup now", "full backup", "partial backup", "queue", "performance",
                "concurrency", "retry", "throughput", "ru boost", "chunk size",
                "file transfers",
            ],
        },
    ],
    "data-management-schedule-section": [
        {
            "type": "component",
            "component": "data-management-schedule",
            "label": "Backup schedule",
            "help": "When backups run, how long they are kept, and what they include.",
            "keywords": [
                "schedule", "frequency", "daily", "weekly", "retention",
                "delete backups after", "partial backups", "low impact", "scope",
                "cosmos", "ai search", "source files", "blobs",
            ],
        },
    ],
    "data-management-storage-section": [
        {
            "type": "component",
            "component": "data-management-storage",
            "label": "Backup storage",
            "help": "The dedicated Azure Storage account and container backups are written to.",
            "keywords": [
                "storage", "blob", "container", "connection string", "managed identity",
                "prefix", "test storage",
            ],
        },
    ],
    "data-management-encryption-section": [
        {
            "type": "component",
            "component": "data-management-encryption",
            "label": "Backup encryption",
            "help": "Whether backup files are encrypted, and where the encryption key is kept.",
            "keywords": ["encryption", "encrypt", "key", "generate key", "key vault"],
        },
    ],
    "data-management-migration-section": [
        {
            "type": "component",
            "component": "data-management-migration",
            "label": "Migration",
            "help": (
                "Move selected users, groups and public workspaces, with their documents, "
                "into another SimpleChat environment."
            ),
            "keywords": [
                "migrate", "migration", "destination", "target", "users", "groups",
                "public workspaces", "preflight", "review", "mirror", "catch up",
                "baseline", "ru boost", "writer freeze",
            ],
        },
    ],
    "data-management-backup-inventory-section": [
        {
            "type": "component",
            "component": "data-management-backup-inventory",
            "label": "Backup inventory and restore",
            "help": (
                "Completed backups, retention cleanup, and restoring a backup into the "
                "destination environment."
            ),
            "keywords": [
                "restore", "inventory", "backups", "retention cleanup", "delete backup",
                "overwrite", "create only",
            ],
        },
    ],
    "data-management-cosmos-editor-section": [
        {
            "type": "component",
            "component": "data-management-cosmos-editor",
            "label": "Cosmos DB editor",
            "help": (
                "Query SimpleChat's Cosmos DB containers and repair one document at a "
                "time, with ETag protection."
            ),
            "keywords": [
                "cosmos", "json", "editor", "query", "document", "repair", "etag",
                "partition key",
            ],
        },
    ],
    "data-management-jobs-section": [
        {
            "type": "component",
            "component": "data-management-jobs",
            "label": "Job history",
            "help": (
                "Backup, restore and migration jobs, with live progress, retry, resume, "
                "cancel and migration manifests."
            ),
            "keywords": [
                "jobs", "history", "progress", "cancel", "retry", "resume", "manifest",
                "dry run",
            ],
        },
    ],
    # ------------------------------------------------------------------
    # Operations group: Control Center and Logging & Health. Sections and order
    # follow admin_settings_nav.py, and every control follows the V1
    # control-center-config and logging panes, so a setting never exists in one
    # interface only.
    #
    # Several values in this group are calculated rather than edited: the next
    # scheduled Control Center refresh and each log's turnoff time. They are worked
    # out on save by the helpers both admin surfaces share (see
    # ``_apply_operations_derivations``) and refused if submitted directly.
    # ------------------------------------------------------------------
    "control-center-auto-refresh-section": [
        {
            "key": "control_center_auto_refresh_enabled",
            "type": "switch",
            "role": "capability",
            "label": "Enable Daily Control Center Refresh",
            "help": (
                "Recalculates the Control Center's cached activity figures for every "
                "user and group once a day, so the dashboard is current each morning "
                "without anyone refreshing it by hand. When off, the figures change "
                "only when an administrator refreshes them from the Control Center."
            ),
            "default": True,
        },
        {
            "key": "control_center_auto_refresh_time",
            "type": "text",
            "input_type": "time",
            "label": "Refresh Time",
            "help": (
                "When the refresh starts each day, read in the timezone below. Pick a "
                "quiet hour: the refresh reads every user and group record."
            ),
            "default": "02:00",
            "max_length": 8,
            "depends_on": {"key": "control_center_auto_refresh_enabled", "equals": True},
        },
        {
            "key": "control_center_auto_refresh_timezone",
            "type": "text",
            "input_type": "timezone",
            "label": "Timezone",
            "help": (
                "The refresh follows this zone's clock, daylight saving included, so "
                "02:00 stays 02:00 all year. The next run is stored in UTC."
            ),
            "default": "America/New_York",
            "max_length": 64,
            "depends_on": {"key": "control_center_auto_refresh_enabled", "equals": True},
        },
        {
            "type": "component",
            "component": "control-center-refresh-schedule",
            "label": "Next refresh",
            "help": (
                "Worked out when the schedule is saved and again after each scheduled "
                "refresh. Refreshing by hand in the Control Center leaves it where it is."
            ),
        },
    ],
    "control-center-overview-section": [
        {
            "key": "require_member_of_control_center_admin",
            "type": "switch",
            "label": "Require ControlCenterAdmin App Role",
            "help": (
                "Restricts the whole Control Center -- dashboard, user management, "
                "group oversight, public workspace control and activity logs -- to "
                "accounts holding the ControlCenterAdmin app role. General Admins lose "
                "access, so assign the role before switching this on."
            ),
            "notice": (
                "A new role assignment reaches a user at their next sign-in. Assign "
                "ControlCenterAdmin, including to yourself, and sign in again before "
                "saving. Admin Settings stays open to general Admins either way, so this "
                "can always be switched back off."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "key": "require_member_of_control_center_dashboard_reader",
            "type": "switch",
            "label": "Allow ControlCenterDashboardReader App Role",
            "help": (
                "Opens the Control Center dashboard -- usage statistics, activity "
                "trends and metrics -- to accounts holding the ControlCenterDashboardReader "
                "app role, without any management ability. It works whether or not the "
                "ControlCenterAdmin requirement is on."
            ),
            "default": False,
        },
        {
            "type": "component",
            "component": "control-center-access-matrix",
            "label": "Who can open the Control Center",
            "help": (
                "Follows the two switches above, including changes you have not saved "
                "yet. Copy a role value to paste it into the Entra app registration."
            ),
        },
    ],
    "application-insights-section": [
        {
            "key": "enable_appinsights_global_logging",
            "type": "switch",
            "role": "capability",
            "label": "Enable Application Insights Global Logging",
            "help": (
                "Raises the application-wide log level to informational, so messages "
                "from every module and library reach Application Insights -- agents and "
                "orchestration included -- rather than only SimpleChat's own events and "
                "the warnings and errors from elsewhere. Useful while tracing a problem; "
                "expect noticeably more ingestion, and cost, while it is on."
            ),
            "notice": (
                "Application Insights is wired up once, when the app starts. Restart the "
                "App Service after saving for this to take effect."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "type": "status",
            "status_source": "appinsights_connection",
            "label": "Connection",
            "help": (
                "Application Insights is reached through the "
                "APPLICATIONINSIGHTS_CONNECTION_STRING App Service setting, not through "
                "anything on this page."
            ),
        },
        {
            "type": "component",
            "component": "restart-status",
            "label": "Running state",
            "help": "Compares the saved setting with how the running app was started.",
            "watches": "enable_appinsights_global_logging",
            "runtime_flag": "appinsights_global_logging_active",
            "runtime_requires": "appinsights_connection_configured",
        },
        {
            "key": "enable_mixed_source_development_telemetry",
            "type": "switch",
            "label": "Record mixed document and spreadsheet metrics",
            "help": (
                "Logs aggregate counts, timings and token totals for the processing "
                "behind Chat, Search, Analyze and Compare over workspace documents and "
                "spreadsheets: how many sources completed, were partial, failed, were "
                "skipped or were canceled, plus authorization failures and background "
                "exports. Never records prompts, content, file names, document IDs or "
                "storage paths. Turn it on while checking how these requests behave; "
                "each request adds several log entries."
            ),
            "default": False,
        },
    ],
    "support-log-export-section": [
        {
            "type": "component",
            "component": "support-log-export",
            "label": "Support Log Export",
            "help": (
                "Collect retained diagnostics by user, conversation and time into a private, "
                "redacted support ZIP. Whole personal-conversation snapshots need their owner's approval."
            ),
        },
    ],
    "debug-logging-section": [
        {
            "key": "enable_debug_logging",
            "type": "switch",
            "role": "capability",
            "label": "Enable Debug Logging",
            "help": (
                "Turns on SimpleChat's DEBUG output everywhere, for troubleshooting a "
                "problem you can reproduce. It is written to the App Service log stream "
                "and, while Application Insights is connected, sent there as traces."
            ),
            "notice": (
                "Debug output can include tokens, keys and request content that ordinary "
                "logs leave out. Turn it off once you have what you need, or let the "
                "timer below do it."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "key": "debug_logging_timer_enabled",
            "type": "switch",
            "label": "Turn off automatically",
            "help": (
                "Switches debug logging off by itself once the time below has passed, "
                "so a troubleshooting session cannot quietly keep running for weeks."
            ),
            "default": False,
            "depends_on": {"key": "enable_debug_logging", "equals": True},
        },
        {
            "key": "debug_timer_value",
            "type": "number",
            "label": "Duration",
            "help": "How long debug logging stays on, counted from the save that starts the timer.",
            "default": 1,
            "min": 1,
            "max": 120,
            "depends_on": [
                {"key": "enable_debug_logging", "equals": True},
                {"key": "debug_logging_timer_enabled", "equals": True},
            ],
        },
        {
            "key": "debug_timer_unit",
            "type": "select",
            "label": "Time Unit",
            "help": "Each unit has its own cap, shown beside it. The longest a timer can run is 52 weeks.",
            "default": "hours",
            "options": [
                {"value": "minutes", "label": "Minutes (1-120)"},
                {"value": "hours", "label": "Hours (1-24)"},
                {"value": "days", "label": "Days (1-7)"},
                {"value": "weeks", "label": "Weeks (1-52)"},
            ],
            "depends_on": [
                {"key": "enable_debug_logging", "equals": True},
                {"key": "debug_logging_timer_enabled", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "logging-timer-status",
            "label": "Turns off",
            "help": "Calculated when the timer is saved, and shown in your own timezone.",
            "timer_keys": LOGGING_TIMERS["debug"],
            "depends_on": {"key": "enable_debug_logging", "equals": True},
        },
        {
            "key": "enable_dai_debug",
            "type": "switch",
            "label": "Document Access Index diagnostics",
            "help": (
                "Adds the manual backfill, checkpoint reset and shadow validation "
                "diagnostics to Scale > Cosmos > DAI Metrics. Leave it off unless you are "
                "investigating document access projection problems; the background "
                "maintenance runs either way."
            ),
            "default": False,
            "group": {
                "id": "feature-diagnostics",
                "label": "Feature diagnostics",
                "variant": "advanced",
            },
            "related_section": {
                "section_id": "document-access-index-section",
                "label": "DAI Metrics",
            },
        },
    ],
    "orchestration-harness-telemetry-section": [
        {
            "key": "enable_orchestration_harness_telemetry",
            "type": "switch",
            "role": "capability",
            "label": "Enable Orchestration Harness Telemetry Logging",
            "help": (
                "Sends the orchestration harness's detail records to Application Insights: "
                "what the planner bound to each step, each correction a model was asked for, "
                "and the timing of each attempt. They hold codes, counts and hashed "
                "identifiers, never prompts, answers or file content. Turn it on to "
                "investigate how requests are planned and run."
            ),
            "notice": (
                "While this is off, each request still writes one record for the turn, one "
                "for each attempt, and one for every failure or refusal. The detail records "
                "are many times that volume, so leave this off, or on a timer, to manage "
                "Application Insights cost."
            ),
            "notice_level": "info",
            "default": False,
        },
        {
            "key": "orchestration_harness_telemetry_timer_enabled",
            "type": "switch",
            "label": "Turn off automatically",
            "help": (
                "Switches harness telemetry off by itself once the time below has passed, "
                "so a test run's logging does not keep running after it."
            ),
            "default": False,
            "depends_on": {"key": "enable_orchestration_harness_telemetry", "equals": True},
        },
        {
            "key": "harness_timer_value",
            "type": "number",
            "label": "Duration",
            "help": "How long harness telemetry stays on, counted from the save that starts the timer.",
            "default": 1,
            "min": 1,
            "max": 120,
            "depends_on": [
                {"key": "enable_orchestration_harness_telemetry", "equals": True},
                {"key": "orchestration_harness_telemetry_timer_enabled", "equals": True},
            ],
        },
        {
            "key": "harness_timer_unit",
            "type": "select",
            "label": "Time Unit",
            "help": "Each unit has its own cap, shown beside it. The longest a timer can run is 52 weeks.",
            "default": "hours",
            "options": [
                {"value": "minutes", "label": "Minutes (1-120)"},
                {"value": "hours", "label": "Hours (1-24)"},
                {"value": "days", "label": "Days (1-7)"},
                {"value": "weeks", "label": "Weeks (1-52)"},
            ],
            "depends_on": [
                {"key": "enable_orchestration_harness_telemetry", "equals": True},
                {"key": "orchestration_harness_telemetry_timer_enabled", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "logging-timer-status",
            "label": "Turns off",
            "help": "Calculated when the timer is saved, and shown in your own timezone.",
            "timer_keys": LOGGING_TIMERS["harness"],
            "depends_on": {"key": "enable_orchestration_harness_telemetry", "equals": True},
        },
    ],
    "cosmos-throughput-telemetry-section": [
        {
            "key": "enable_cosmos_throughput_telemetry",
            "type": "switch",
            "role": "capability",
            "label": "Enable Cosmos Throughput Telemetry Logging",
            "help": (
                "Sends one record for every request the Cosmos throughput check makes to "
                "Azure Resource Manager and Azure Monitor: when it started, when it was sent "
                "and how long it took. Turn it on to investigate a slow or failing "
                "throughput check."
            ),
            "notice": (
                "While this is off, every refresh, every throughput change and every failure "
                "is still written. The per-request records are written by the background "
                "check all day, whether or not anyone is using the application, so leave "
                "this off, or on a timer, to manage Application Insights cost."
            ),
            "notice_level": "info",
            "default": False,
        },
        {
            "key": "cosmos_throughput_telemetry_timer_enabled",
            "type": "switch",
            "label": "Turn off automatically",
            "help": (
                "Switches Cosmos throughput telemetry off by itself once the time below has "
                "passed, so an investigation's logging does not keep running after it."
            ),
            "default": False,
            "depends_on": {"key": "enable_cosmos_throughput_telemetry", "equals": True},
        },
        {
            "key": "cosmos_timer_value",
            "type": "number",
            "label": "Duration",
            "help": "How long Cosmos throughput telemetry stays on, counted from the save that starts the timer.",
            "default": 1,
            "min": 1,
            "max": 120,
            "depends_on": [
                {"key": "enable_cosmos_throughput_telemetry", "equals": True},
                {"key": "cosmos_throughput_telemetry_timer_enabled", "equals": True},
            ],
        },
        {
            "key": "cosmos_timer_unit",
            "type": "select",
            "label": "Time Unit",
            "help": "Each unit has its own cap, shown beside it. The longest a timer can run is 52 weeks.",
            "default": "hours",
            "options": [
                {"value": "minutes", "label": "Minutes (1-120)"},
                {"value": "hours", "label": "Hours (1-24)"},
                {"value": "days", "label": "Days (1-7)"},
                {"value": "weeks", "label": "Weeks (1-52)"},
            ],
            "depends_on": [
                {"key": "enable_cosmos_throughput_telemetry", "equals": True},
                {"key": "cosmos_throughput_telemetry_timer_enabled", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "logging-timer-status",
            "label": "Turns off",
            "help": "Calculated when the timer is saved, and shown in your own timezone.",
            "timer_keys": LOGGING_TIMERS["cosmos"],
            "depends_on": {"key": "enable_cosmos_throughput_telemetry", "equals": True},
        },
    ],
    "file-processing-logs-section": [
        {
            "key": "enable_file_processing_logs",
            "type": "switch",
            "role": "capability",
            "label": "Enable File Processing Logs",
            "help": (
                "Records each step SimpleChat takes while processing an uploaded file, "
                "including the errors, in the file_processing container in Cosmos DB. "
                "Read them there when an upload stalls or fails. Turning this off stops "
                "new records; existing ones stay until you delete them below."
            ),
            "default": True,
        },
        {
            "key": "file_processing_logs_timer_enabled",
            "type": "switch",
            "label": "Turn off automatically",
            "help": (
                "Switches file processing logs off by itself once the time below has "
                "passed, which keeps a temporary investigation from growing the "
                "container indefinitely."
            ),
            "default": False,
            "depends_on": {"key": "enable_file_processing_logs", "equals": True},
        },
        {
            "key": "file_timer_value",
            "type": "number",
            "label": "Duration",
            "help": "How long the logs stay on, counted from the save that starts the timer.",
            "default": 1,
            "min": 1,
            "max": 120,
            "depends_on": [
                {"key": "enable_file_processing_logs", "equals": True},
                {"key": "file_processing_logs_timer_enabled", "equals": True},
            ],
        },
        {
            "key": "file_timer_unit",
            "type": "select",
            "label": "Time Unit",
            "help": "Each unit has its own cap, shown beside it. The longest a timer can run is 52 weeks.",
            "default": "hours",
            "options": [
                {"value": "minutes", "label": "Minutes (1-120)"},
                {"value": "hours", "label": "Hours (1-24)"},
                {"value": "days", "label": "Days (1-7)"},
                {"value": "weeks", "label": "Weeks (1-52)"},
            ],
            "depends_on": [
                {"key": "enable_file_processing_logs", "equals": True},
                {"key": "file_processing_logs_timer_enabled", "equals": True},
            ],
        },
        {
            "type": "component",
            "component": "logging-timer-status",
            "label": "Turns off",
            "help": "Calculated when the timer is saved, and shown in your own timezone.",
            "timer_keys": LOGGING_TIMERS["file"],
            "depends_on": {"key": "enable_file_processing_logs", "equals": True},
        },
        {
            "type": "component",
            "component": "file-processing-log-cleanup",
            "label": "Delete stored logs",
            "help": (
                "Permanently removes file processing records from Cosmos DB, whether or "
                "not logging is on. These act immediately and are not part of Save."
            ),
        },
    ],
    "health-check-section": [
        {
            "key": "enable_external_healthcheck",
            "type": "switch",
            "label": "Enable /external/healthcheck",
            "help": (
                "A lightweight availability check for monitors that reach the app "
                "through its normal access boundary, such as App Service Authentication. "
                "It answers with the server time once the app can read its settings, and "
                "does not exercise Azure AI Search, Azure OpenAI or storage."
            ),
            "notice": (
                "The bundled deployers set App Service Health check to this path. While "
                "that is configured, switching this off makes the route answer HTTP 400, "
                "and App Service starts treating its instances as unhealthy."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "key": "enable_no_auth_external_healthcheck",
            "type": "switch",
            "label": "Enable /external/healthcheckz",
            "help": (
                "The same check for platform probes that cannot sign in. It returns a "
                "small JSON status and nothing else."
            ),
            "notice": (
                "This route answers anyone who can reach the app, without signing in. "
                "Only enable it for trusted health probes or controlled network paths."
            ),
            "notice_level": "warning",
            "default": False,
        },
        {
            "type": "component",
            "component": "endpoint-links",
            "label": "Endpoints",
            "help": (
                "Copy a full address into your monitoring tool. Open is offered once the "
                "saved setting has the endpoint turned on."
            ),
            "endpoints": [
                {
                    "path": "/external/healthcheck",
                    "label": "Authenticated check",
                    "gate_key": "enable_external_healthcheck",
                    "access": "protected",
                    "returns": "HTTP 200 with the server time as text.",
                },
                {
                    "path": "/external/healthcheckz",
                    "label": "Unauthenticated check",
                    "gate_key": "enable_no_auth_external_healthcheck",
                    "access": "public",
                    "returns": 'HTTP 200 with {"status": "ok", "time": ...}.',
                },
            ],
        },
    ],
    "swagger-section": [
        {
            "key": "enable_swagger",
            "type": "switch",
            "role": "capability",
            "label": "Enable Swagger/OpenAPI Documentation (/swagger)",
            "help": (
                "Serves an interactive explorer for SimpleChat's API at /swagger, and the "
                "OpenAPI specification it is generated from at /swagger.json and "
                "/swagger.yaml. Any signed-in user can open them. Useful for developers "
                "and integrations; turn it off if you would rather not publish the API "
                "surface to every user."
            ),
            "notice": (
                "These routes are registered when the app starts. Restart the App Service "
                "after saving for this to take effect."
            ),
            "notice_level": "warning",
            # No seeded default exists; swagger_wrapper treats a missing value as on.
            "default": True,
        },
        {
            "type": "component",
            "component": "restart-status",
            "label": "Running state",
            "help": "Compares the saved setting with how the running app was started.",
            "watches": "enable_swagger",
            "runtime_flag": "swagger_routes_registered",
        },
        {
            "type": "component",
            "component": "endpoint-links",
            "label": "Documentation links",
            "help": (
                "Share these with developers. They need to sign in, and the specification "
                "endpoints answer at most 30 requests a minute per client address."
            ),
            "endpoints": [
                {
                    "path": "/swagger",
                    "label": "Swagger UI",
                    "runtime_flag": "swagger_routes_registered",
                    "access": "signed_in",
                    "returns": "The interactive API explorer.",
                },
                {
                    "path": "/swagger.json",
                    "label": "OpenAPI specification (JSON)",
                    "runtime_flag": "swagger_routes_registered",
                    "access": "signed_in",
                    "returns": "The OpenAPI 3 document, for client generators and API tools.",
                },
                {
                    "path": "/swagger.yaml",
                    "label": "OpenAPI specification (YAML)",
                    "runtime_flag": "swagger_routes_registered",
                    "access": "signed_in",
                    "returns": "The same specification as YAML.",
                },
            ],
        },
    ],
}


# Provider-specific controls share the section without discarding inactive connections.
for _web_field in ADMIN_SETTINGS_FIELDS["web-search-section"]:
    if (_web_field.get("group") or {}).get("id") == "connection":
        _web_field["depends_on"] = {
            "all_of": [
                _web_field.get("depends_on", {}),
                {"key": "web_search_provider", "not_equals": "web_iq"},
            ]
        }
        if _web_field.get("test_payload"):
            _web_field["test_payload"]["web_search_provider"] = {"value": "foundry"}

_WEB_IQ_DEPENDENCY = {
    "all_of": [
        {"key": "enable_web_search", "equals": True},
        {"key": "web_search_provider", "equals": "web_iq"},
    ]
}
_WEB_IQ_GROUP = {"id": "web-iq-connection", "label": "Web IQ connection", "variant": "connection"}
_WEB_IQ_MEDIA_OPTIONS = [
    {"value": "off", "label": "Off"},
    {"value": "text_only", "label": "Text only · source links and descriptions"},
    {"value": "with_media", "label": "With media · cited previews and source links"},
]
_WEB_IQ_FIELDS = [
    {
        "key": "web_iq_consent_accepted",
        "type": "switch",
        "label": "Accept Web IQ data processing terms",
        "help": "Required separately from Foundry consent before Web IQ can send searches outside the tenant.",
        "default": False,
        "requires_acknowledgement": {
            "key": "web_iq_terms_acknowledged",
            "when": "enabled",
            "title": "Web IQ consent required",
            "message": (
                "Web IQ sends the current search query to Microsoft's public Web IQ service, "
                "outside your tenant and Azure compliance boundary. Review the applicable "
                "Web IQ terms, data processing and residency requirements before accepting. "
                "Foundry Grounding with Bing consent does not authorize Web IQ."
            ),
        },
    },
    {"key": "web_iq_news_enabled", "type": "switch", "label": "Include news", "default": False,
     "help": "Allow current news sources alongside web pages."},
    {"key": "web_iq_image_mode", "type": "select", "label": "Image results", "default": "off",
     "options": _WEB_IQ_MEDIA_OPTIONS,
     "help": "Previews appear only for images selected and cited in the answer."},
    {"key": "web_iq_video_mode", "type": "select", "label": "Video results", "default": "off",
     "options": _WEB_IQ_MEDIA_OPTIONS,
     "help": "Cited videos open on their source page; hosted video pages are not embedded."},
]
for _name, _label, _type, _default in [
    ("endpoint", "Web IQ endpoint", "text", "https://api.microsoft.ai/v3"),
    ("authentication_type", "Authentication type", "select", "key"),
    ("key", "Web IQ API key", "secret", ""),
    ("tenant_id", "Tenant ID", "text", ""),
    ("client_id", "Client ID", "text", ""),
    ("client_secret", "Client secret", "secret", ""),
    ("app_id", "App ID", "text", ""),
    ("language", "Language", "text", "en"),
    ("region", "Region", "text", "US"),
    ("max_results", "Maximum results", "number", 10),
    ("max_length", "Maximum result length", "number", 3000),
]:
    _field = {
        "key": f"web_iq_{_name}", "type": _type, "label": _label,
        "default": _default, "paths": [f"web_iq.{_name}"], "group": _WEB_IQ_GROUP,
    }
    if _name in ("endpoint", "authentication_type", "key", "tenant_id", "client_id", "client_secret", "app_id"):
        _field["required"] = True
    if _name == "authentication_type":
        _field["options"] = [
            {"value": "key", "label": "API key"},
            {"value": "service_principal", "label": "Service principal"},
        ]
    if _name in ("key", "tenant_id", "client_id", "client_secret", "app_id"):
        _field["depends_on"] = {
            "all_of": [
                _WEB_IQ_DEPENDENCY,
                {"key": "web_iq_authentication_type",
                 "equals": "key" if _name == "key" else "service_principal"},
            ]
        }
    if _name == "max_results":
        _field.update({"min": 1, "max": 50, "step": 1})
    if _name == "max_length":
        _field.update({"min": 1, "max": 3000, "step": 1})
    _WEB_IQ_FIELDS.append(_field)

_WEB_IQ_FIELDS.append({
    "type": "component", "component": "connection-test", "label": "Test Web IQ",
    "help": "Runs a web search with the draft connection. Credentials stay on the server.",
    "test_type": "web_search",
    "test_payload": {
        "web_search_provider": {"value": "web_iq"},
        "enabled": {"key": "enable_web_search"},
        "web_iq_consent_accepted": {"key": "web_iq_consent_accepted"},
        "query": {"value": "What is Azure AI Foundry?"},
        **{
            f"web_iq.{name}": {"key": f"web_iq_{name}"}
            for name in (
                "endpoint", "authentication_type", "key", "tenant_id", "client_id",
                "client_secret", "app_id", "language", "region", "max_results", "max_length",
            )
        },
    },
    "group": _WEB_IQ_GROUP,
})
for _field in _WEB_IQ_FIELDS:
    _field.setdefault("depends_on", _WEB_IQ_DEPENDENCY)
ADMIN_SETTINGS_FIELDS["web-search-section"][2:2] = _WEB_IQ_FIELDS[:4]
ADMIN_SETTINGS_FIELDS["web-search-section"].extend(_WEB_IQ_FIELDS[4:])

# Maps each schema key to the field name(s) the server-rendered form submits.
# Most match exactly and are omitted. The entries below are the places where the
# two shapes genuinely differ, and the parity test uses them to resolve a V1
# form field to its V2 equivalent.
LEGACY_FIELD_NAMES = {
    # Same shape: the Grounding with Bing terms are accepted on the toggle, and
    # the flag rides along with the save rather than being edited on its own.
    "enable_web_search": ["enable_web_search", "web_search_consent_accepted"],
    # V1 submits four independent checkboxes and assembles the array server-side.
    "user_agreement_apply_to": [
        "user_agreement_apply_personal",
        "user_agreement_apply_group",
        "user_agreement_apply_public",
        "user_agreement_apply_chat",
    ],
    # V1 round-trips the list through a hidden JSON field maintained by script.
    "external_links": ["external_links_json"],
    # Same pattern: V1 posts the default model reference as serialized JSON, while V2
    # writes it through /api/v2/admin/default-model.
    "default_model_selection": ["default_model_selection_json"],
    "metadata_extraction_model": [
        "metadata_extraction_model",
        "metadata_extraction_model_selection_json",
    ],
    "image_gen_model": ["image_gen_model_json"],
    # V1 posts the images as part of the settings form; V2 uploads them
    # separately, so the stored keys are what the schema names.
    "custom_logo_base64": ["logo_file"],
    "custom_logo_dark_base64": ["logo_dark_file"],
    "custom_favicon_base64": ["favicon_file"],
    # Collected as an acknowledgement on the toggle rather than a stored value.
    "enable_custom_pages": ["enable_custom_pages", "custom_pages_restart_acknowledged"],
    # V1 renders this as an inverted "Disable Group Creation" checkbox and flips it
    # server-side; V2 edits the stored key directly.
    "enable_group_creation": ["disable_group_creation"],
    # V1 round-trips the promoted agent list through a hidden JSON field that its
    # script maintains; V2 edits the stored list directly.
    "agents_page_promoted_popular_agents": ["agents_page_promoted_popular_agents_json"],
    # The inbound MCP allowlists take the same shape: a hidden JSON field in V1.
    "inbound_mcp_allowed_client_app_entries": ["inbound_mcp_allowed_client_app_entries_json"],
    "inbound_mcp_allowed_tenant_entries": ["inbound_mcp_allowed_tenant_entries_json"],
    "inbound_mcp_allowed_source_entries": ["inbound_mcp_allowed_source_entries_json"],
    # Same again: V1 stages the per-container throughput policies into a hidden JSON
    # field from its modal; V2 stages the object itself from the policy workbench.
    "cosmos_throughput_container_policies": ["cosmos_throughput_container_policies_json"],
    # Same again for the classification categories, whose table script writes the
    # list into a hidden JSON field; V2 edits the stored list directly.
    "document_classification_categories": ["document_classification_categories_json"],
    # V1 names the auto-turnoff switches after the control rather than after the
    # stored key, which reads the other way round.
    "debug_logging_timer_enabled": ["enable_debug_logging_timer"],
    "file_processing_logs_timer_enabled": ["enable_file_processing_logs_timer"],
    # V1 renders one checkbox per catalogue feature, named after the feature id,
    # and assembles the map server-side; V2 edits the stored map directly. The
    # names are generated from the same catalogue the pane loops over.
    "support_latest_features_visibility": [
        f"support_latest_feature_{feature['id']}"
        for feature in get_support_latest_feature_catalog()
    ],
}

# V1 form inputs that are not settings at all, mapped to the V2 component that
# offers the same input. The Send Feedback tab is a utility form inside the
# settings page: its inputs are posted to /api/admin/settings/send_feedback_email
# by script and ignored by the settings save. The parity test reads this so each
# of them is accounted for by a component the schema actually declares.
LEGACY_FORM_ONLY_FIELDS = {
    "send_feedback_bug_name": "send-feedback-bug-report",
    "send_feedback_bug_email": "send-feedback-bug-report",
    "send_feedback_bug_org": "send-feedback-bug-report",
    "send_feedback_bug_details": "send-feedback-bug-report",
    "send_feedback_feature_name": "send-feedback-feature-request",
    "send_feedback_feature_email": "send-feedback-feature-request",
    "send_feedback_feature_org": "send-feedback-feature-request",
    "send_feedback_feature_details": "send-feedback-feature-request",
}

# Field names present in the V1 panes covered by a parity test that intentionally
# have no V2 equivalent, with the reason. The parity test reads this, so an
# unexplained omission fails rather than passing silently.
LEGACY_FIELDS_WITHOUT_V2_EQUIVALENT = {
    "source_review_default_mode": (
        "Not a real choice. The V1 control is a permanently disabled select "
        "offering one option, shadowed by a hidden input hard-coded to 'manual', "
        "and get_source_review_config rewrites any other value back to 'manual' "
        "on read. Reproducing it would add a control that cannot be changed and "
        "implies a setting that does not exist. Deep Research states the "
        "behaviour in its description instead."
    ),
    "orchestration_type": (
        "Saved through POST /api/orchestration_settings, not the settings PATCH. "
        "V2 renders it from the agent-orchestration component, which reads the "
        "available types from the server rather than hard-coding them."
    ),
    "max_rounds_per_agent": (
        "Saved through POST /api/orchestration_settings alongside "
        "orchestration_type, and only meaningful for a multi-agent orchestration "
        "type. Owned by the agent-orchestration component."
    ),
    # The DAI diagnostics block shows these three as permanently checked, disabled
    # checkboxes. Nothing can change them -- the server forces them on -- so V2
    # reports them in the DAI status instead of drawing a control that cannot move.
    "enable_document_access_index_write_through": (
        "A disabled, always-checked checkbox in V1. "
        "normalize_document_access_index_required_settings forces it on, so V2 shows "
        "it as an 'Always on' status in DAI Metrics."
    ),
    "enable_document_access_index_reads": (
        "A disabled, always-checked checkbox in V1. "
        "normalize_document_access_index_required_settings forces it on, so V2 shows "
        "it as an 'Always on' status in DAI Metrics."
    ),
    "enable_startup_document_access_index_backfill": (
        "A disabled, always-checked checkbox in V1. "
        "normalize_document_access_index_required_settings forces it on, so V2 shows "
        "it as an 'Always on' status in DAI Metrics."
    ),
}

# Settings the schema declares that the server-rendered page has no control for,
# with the reason it is reasonable for V2 to be ahead. The parity test reads this
# so a V2-only field is a recorded decision rather than an accident.
V2_ONLY_FIELDS = {
    "enable_workflow_tagging": "Added with the workflow task that tags documents, which the server-rendered pages do not have.",
    "workflow_tagging_max_documents_per_run": "Added with the workflow task that tags documents, which the server-rendered pages do not have.",
    "enable_workflow_tag_creation": "Added with the workflow task that tags documents, which the server-rendered pages do not have.",
    "enable_workspace_monitoring": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_most_frequent": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_max_tokens_per_run": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_max_documents_per_run": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_max_run_minutes": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "enable_workspace_monitoring_outside_sources": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_max_outside_checks_per_run": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "enable_workspace_monitoring_agents": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "workspace_monitoring_max_tool_calls_per_request": "Added with workspace monitoring, which the server-rendered pages do not have.",
    "enable_workspace_follow_ups": "Added with Follow-ups, which the server-rendered pages do not have.",
    "enable_workspace_archive": "Added with workspace archive, which the server-rendered pages do not have.",
    "enable_document_version_hashes": (
        "Added with the version list in the documents list, which the server-rendered pages do not have."
    ),
    "enable_legal_hold": "Added with legal hold, which the server-rendered pages do not have.",
    "enable_legal_workspaces": "Added with legal workspaces, which the server-rendered pages do not have.",
    "enable_group_workspace_agreements": (
        "Added with workspace agreements, which the server-rendered pages do not have."
    ),
    "case_types": "Added with case details, which the server-rendered pages do not have.",
    "case_custom_fields": "Added with case details, which the server-rendered pages do not have.",
    "enable_legal_case_records": "Added with legal workspaces, which the server-rendered pages do not have.",
    "enable_legal_case_conversation_reading": (
        "Added with legal workspaces, which the server-rendered pages do not have."
    ),
    "enable_case_conversation_search": "Added with legal workspaces, which the server-rendered pages do not have.",
    "enable_own_conversation_search": "Added with searching your own conversations, which the server-rendered pages do not have.",
    "require_member_of_create_legal_workspace": (
        "Added with legal workspaces, which the server-rendered pages do not have."
    ),
    "enable_workspace_conversation_access_requests": (
        "Added with approved access to conversations, which the server-rendered pages do not have."
    ),
    "conversation_access_max_days": (
        "Added with approved access to conversations, which the server-rendered pages do not have."
    ),
    "conversation_access_content_scope": (
        "Added with approved access to conversations, which the server-rendered pages do not have."
    ),
    "conversation_access_second_approver": (
        "Added with approved access to conversations, which the server-rendered pages do not have."
    ),
    "conversation_access_notify_owner": (
        "Added with approved access to conversations, which the server-rendered pages do not have."
    ),
    "enable_workspace_conversation_usage_index": (
        "Added with the workspace conversation list, which the server-rendered pages do not have."
    ),
    "enable_personal_workspace_conversation_visibility": (
        "Added with the workspace conversation list, which the server-rendered pages do not have."
    ),
    "enable_group_workspace_conversation_visibility": (
        "Added with the workspace conversation list, which the server-rendered pages do not have."
    ),
    "enable_public_workspace_conversation_visibility": (
        "Added with the workspace conversation list, which the server-rendered pages do not have."
    ),
    "embedding_model_selection": (
        "Both interfaces save the global embedding reference through the capability-models API. "
        "Classic has no named form field that could overwrite the shared binding or bypass compatibility checks."
    ),
    "text_to_speech_model_selection": (
        "Saved through the capability-models API like the image default. Classic has no named "
        "form field that could overwrite the shared binding."
    ),
    "transcription_model_selection": (
        "Saved through the capability-models API like the image default. Classic has no named "
        "form field that could overwrite the shared binding."
    ),
    "image_generation_model_selection": (
        "Both interfaces save this shared reference through the capability-models API. "
        "Classic deliberately has no named form field that could overwrite the saved binding."
    ),
    "enable_app_maintenance": (
        "Documented in docs/admin/scale.md but never given a control on the "
        "server-rendered page. Declared here so it stops being guessed into "
        "Security > App Role Requirements by the fallback scan, which matched it "
        "on the shared word stem 'app'."
    ),
    "enable_startup_app_maintenance": (
        "Same as enable_app_maintenance: no server-rendered control, and misfiled "
        "into Security by the fallback scan until it was declared."
    ),
    "enable_dai_debug": (
        "The server-rendered DAI Metrics pane only reads it, to decide whether to "
        "show its backfill, checkpoint reset and shadow validation diagnostics, so "
        "it could only be changed by editing the settings document. The fallback "
        "scan drew it as an unexplained 'Dai debug' switch under Debug Logging; it "
        "is declared there instead, named for what it does and linked to DAI Metrics."
    ),
    "enable_search_result_caching": (
        "The classic Azure AI Search card showed this switch briefly in late 2025, "
        "but the classic save handler never stored it and the control was removed. "
        "Declared under Azure AI Search so the fallback scan stops filing it under "
        "Web Search, which it matched on the shared word stem 'search'."
    ),
    "search_cache_ttl_seconds": (
        "Read by utils_cache.get_cache_settings() but editable in neither interface "
        "since the classic control was removed alongside the caching switch. "
        "Declared with that switch so the cache lifetime can be tuned."
    ),
}


# In-app guides a section header offers, keyed by section id.
#
# Some settings only make sense alongside work done outside SimpleChat -- creating
# app roles in Entra, pointing App Service Health check at a path -- and the
# server-rendered panes carry that walkthrough in a modal next to the section. The
# V2 surface draws the same guide from its own registry of guide components, so
# this names which guide a section offers and what its button says. ``docs_url``
# is the matching page on the documentation site, linked from inside the guide.
ADMIN_SECTION_GUIDES = {
    "control-center-overview-section": {
        "id": "control-center-roles",
        "label": "Role setup guide",
        "docs_url": (
            "https://microsoft.github.io/simplechat/admin/operations/"
            "#control-center-overview-section"
        ),
    },
    "health-check-section": {
        "id": "health-check",
        "label": "Configuration guide",
        "docs_url": (
            "https://microsoft.github.io/simplechat/admin/operations/"
            "#health-check-section"
        ),
    },
    "swagger-section": {
        "id": "swagger",
        "label": "Why enable Swagger?",
        "docs_url": (
            "https://microsoft.github.io/simplechat/admin/operations/#swagger-section"
        ),
    },
}


# Section-level state, drawn as a pill in the section header.
#
# A section reduced to a list of controls tells an administrator nothing until they
# read every control in it. That is bearable for a section with one switch and
# actively misleading for an integration, where "enabled" and "usable" are different
# things: Content Safety can be on with no endpoint, and Key Vault can be on with no
# vault name, and in both cases the feature is silently doing nothing.
#
# ``enabled_key``
#     The capability toggle. False renders "Off" and nothing else is evaluated.
#
# ``configured``
#     Rules deciding whether an enabled section is actually usable. Each rule
#     applies when every entry in its ``when`` map matches current state, and
#     requires every key in ``requires`` to hold a non-empty value. A rule with no
#     ``when`` always applies. Rules exist rather than a flat key list because the
#     required keys change with configuration: Content Safety needs a direct
#     endpoint or an APIM endpoint depending on how it is routed, never both.
ADMIN_SECTION_STATUS = {
    "keyvault-section": {
        "enabled_key": "enable_key_vault_secret_storage",
        "configured": [{"requires": ["key_vault_name"]}],
    },
    "content-safety-section": {
        "enabled_key": "enable_content_safety",
        "configured": [
            {
                "when": {"enable_content_safety_apim": False},
                "requires": ["content_safety_endpoint"],
            },
            {
                "when": {"enable_content_safety_apim": True},
                "requires": ["azure_apim_content_safety_endpoint"],
            },
        ],
    },
    "front-door-section": {
        "enabled_key": "enable_front_door",
        "configured": [{"requires": ["front_door_url"]}],
    },
    "idle-timeout-section": {
        "enabled_key": "enable_idle_timeout",
    },
    "rate-limit-message-section": {
        "enabled_key": "enable_custom_rate_limit_message",
        "configured": [{"requires": ["rate_limit_message"]}],
    },
    # Send Feedback stays out of the user Support menu until a recipient exists,
    # so "on with no recipient" is a configuration gap rather than a working state.
    "support-menu-section": {
        "enabled_key": "enable_support_menu",
        "configured": [
            {
                "when": {"enable_support_send_feedback": True},
                "requires": ["support_feedback_recipient_email"],
            },
        ],
    },
}


# Keys the V2 fallback scan must not draw a switch for.
#
# That scan renders every `enable_*` boolean it finds in the settings document.
# Some of those booleans are not settings an administrator can change, so a
# switch would appear to save and then silently revert, or save a value nothing
# ever reads. Declaring them is not the answer either -- a declared field claims
# there is something to edit. They are named here with the reason instead, and
# the settings GET sends this list so the scan can skip them.
SUPPRESSED_CAPABILITY_KEYS = {
    "enable_cosmos_replay_index_exclusion": (
        "Cosmos Maintenance owns this setting because enablement requires policy verification and reader readiness."
    ),
    "enable_model_catalog_online_updates": (
        "Owned by the Catalog updates card under Model Catalog, whose \"Allow online "
        "catalog update checks\" switch saves it through the catalog update API with "
        "a concurrency check and an audit event. A second, generic switch here would "
        "show the same value under its raw key name and bypass that path."
    ),
    "enable_gpt_apim": (
        "Belongs to the classic single endpoint and is edited on the "
        "server-rendered model-endpoints pane. A connection carries its own API "
        "Management configuration, so a switch here would be a second control "
        "for a route connections never take, and turning it on would silently "
        "repoint only the classic path."
    ),
    "enable_tabular_processing_plugin": (
        "Derived, not stored: is_tabular_processing_enabled() returns "
        "enable_enhanced_citations, and get_settings() overwrites the stored value "
        "on every read. A switch here would revert on the next page load."
    ),
    "enable_enhanced_citations_mount": (
        "No control in either interface. The saved value is forced off unless "
        "Enhanced Citations is enabled, and the mount path itself is not "
        "administrator-editable."
    ),
    "enable_mixed_source_chat_search": (
        "Derived, not stored: get_settings() and update_settings() set it to "
        "enable_enhanced_citations on every read and save, because mixed document and "
        "spreadsheet Chat and Search needs the spreadsheet engine Enhanced Citations "
        "provides. A switch here would revert on the next page load. The only override "
        "is the SIMPLECHAT_DISABLE_MIXED_SOURCE environment kill switch."
    ),
    "enable_mixed_source_conversation_continuity": (
        "Derived from enable_enhanced_citations in the same way as "
        "enable_mixed_source_chat_search, which it extends with reauthorized "
        "follow-up grounding."
    ),
    "enable_cross_format_compare": (
        "Derived from enable_enhanced_citations in the same way as "
        "enable_mixed_source_chat_search. Comparing a document with a spreadsheet "
        "needs the spreadsheet engine, and without it the request is refused rather "
        "than comparing the spreadsheet as text."
    ),
    "enable_cross_format_compare_one_to_many": (
        "Derived from enable_enhanced_citations alongside enable_cross_format_compare. "
        "The Comparison document limits under Document Actions already bound how many "
        "Targets one request may include."
    ),
    "enable_mixed_source_analyze_all": (
        "Gates an Analyze target of every document in scope, which no chat or workflow "
        "screen can request; only a hand-built API request can reach it. A switch here "
        "would change nothing an administrator can see. The 0.261.266 settings upgrade "
        "resets it to off once."
    ),
    # The three tabular durable-preflight switches below are always on by design.
    # normalize_tabular_parity_durable_preflight_defaults() in functions_settings.py
    # resets each one to True on every settings read and persists the correction, and
    # _apply_tabular_parity_env_kill_switch() forces them off only while the
    # SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT environment variable is set.
    # A switch would therefore revert in either direction. The word "shared" in the
    # first key also filed it under Shared Conversation File Approvals, where it had
    # nothing to do with the cards around it.
    "enable_tabular_search_shared_preflight": (
        "Always on. Routes an exhaustive row-by-row request against a CSV or XLSX file, "
        "made from a regular chat message (Search), through the shared tabular planner, "
        "so it can run as a durable background job over every row rather than a "
        "bounded foreground answer that covers only the first few. get_settings() "
        "resets it to True on every read, so a switch would revert; the "
        "SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT environment variable is "
        "the only way to turn it off."
    ),
    "enable_tabular_analyze_durable_preflight": (
        "Always on. The Analyze counterpart of enable_tabular_search_shared_preflight: "
        "an Analyze request against a single CSV or XLSX file goes through the same "
        "shared planner and can run as a durable background job. get_settings() resets "
        "it to True on every read; the SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT "
        "environment variable is the only way to turn it off."
    ),
    "enable_tabular_hierarchical_analysis": (
        "Always on. Lets the durable tabular job take exhaustive per-row and per-line "
        "requests, including narrative ones that ask for written answers rather than a "
        "CSV, JSON or XML export; without it they fall back to a bounded foreground "
        "answer. get_settings() resets it to True on every read; the "
        "SIMPLECHAT_DISABLE_TABULAR_PARITY_DURABLE_PREFLIGHT environment variable is the "
        "only way to turn it off."
    ),
    # Backend contract telemetry (TABULAR_GENERATION_BACKEND_SETTING_KEYS). Neither had a
    # home in the V2 admin UI until 0.261.513 added the Orchestration Harness Telemetry
    # section, whose name drew both into it by guess; that section's switches are unrelated.
    "enable_analysis_deliverable_contract_telemetry": (
        "Backend setting. Records deliverable-contract shadow telemetry only while "
        "analysis_deliverable_contract_mode is an observation mode, which no admin "
        "screen sets, so a switch alone would change nothing."
    ),
    "enable_tabular_parity_contract_telemetry": (
        "Backend setting. Records tabular parity-contract shadow telemetry only while "
        "tabular_parity_contract_mode is an observation mode, which no admin screen "
        "sets, so a switch alone would change nothing."
    ),
    # Forced on by normalize_document_access_index_required_settings on every
    # settings read and write. The fallback scan filed all four under DAI Metrics,
    # where a switch appeared to save and then quietly reverted.
    "enable_document_access_index_container": (
        "Always on: normalize_document_access_index_required_settings rewrites it to "
        "true on every settings read and write. DAI Metrics reports it instead."
    ),
    "enable_document_access_index_write_through": (
        "Always on: normalize_document_access_index_required_settings rewrites it to "
        "true on every settings read and write. DAI Metrics reports it instead."
    ),
    "enable_document_access_index_reads": (
        "Always on: normalize_document_access_index_required_settings rewrites it to "
        "true on every settings read and write. DAI Metrics reports it instead."
    ),
    "enable_startup_document_access_index_backfill": (
        "Always on: normalize_document_access_index_required_settings rewrites it to "
        "true on every settings read and write. DAI Metrics reports it instead."
    ),
}


def get_admin_settings_fields():
    """Return the section-id keyed field schema."""
    return ADMIN_SETTINGS_FIELDS


def get_admin_section_status():
    """Return the section-id keyed status descriptors."""
    return ADMIN_SECTION_STATUS


def get_admin_section_guides():
    """Return the section-id keyed in-app guide descriptors."""
    return ADMIN_SECTION_GUIDES


def iter_fields():
    """Yield ``(section_id, field)`` for every declared field."""
    for section_id, fields in ADMIN_SETTINGS_FIELDS.items():
        for field in fields:
            yield section_id, field


def get_field_definition(key):
    """Return the field definition for a settings key, or None.

    A key may be declared twice: once where it is edited, and once as a read-only
    mirror in a section that only needs to report its state. Fact memory is
    edited under Chat but affects which actions an agent has, so it appears in
    both. The writable declaration is the one that governs saving, so it wins
    regardless of declaration order.
    """
    mirror = None
    for _section_id, field in iter_fields():
        if field.get("key") != key:
            continue
        if field.get("readonly"):
            mirror = mirror or field
            continue
        return field
    return mirror


def get_declared_setting_keys():
    """Return every settings key the schema describes.

    The V2 surface uses this to suppress its ``enable_*`` fallback scan for keys
    that already have a proper field, so a toggle is never rendered twice.
    """
    return {field["key"] for _section_id, field in iter_fields() if field.get("key")}


def get_suppressed_capability_keys():
    """Return the keys the V2 fallback scan must not render a switch for."""
    return sorted(SUPPRESSED_CAPABILITY_KEYS)


def get_secret_field_keys():
    """Return the settings keys declared as secrets.

    The browser is handed a placeholder for each of these instead of the stored
    value, so the route applying a save has to know which submitted values may be
    that placeholder rather than a real new secret.
    """
    return {
        field["key"]
        for _section_id, field in iter_fields()
        if field.get("type") == "secret" and field.get("key")
    }


def iter_field_dependencies(field):
    """Yield each ``depends_on`` condition on a field.

    A field may declare one condition or a list of them; a list means every
    condition has to hold. Both shapes are read through here so callers never have
    to care which was written. A list is needed wherever a control is gated on a
    sibling whose own default would otherwise reveal it -- the Enhanced Citations
    storage credentials are chosen by authentication type, but must stay hidden
    entirely while Enhanced Citations itself is off.
    """
    dependency = field.get("depends_on")
    if not dependency:
        return
    if isinstance(dependency, dict):
        yield dependency
        return
    for condition in dependency:
        yield condition


def _dependency_is_satisfied(condition, settings):
    """Whether one ``depends_on`` condition holds against a settings mapping."""
    if not condition.get("key"):
        # A condition naming a runtime flag is resolved in the browser from the
        # flags the settings API sends. The server has no settings key to read,
        # and treating it as unmet here would suppress validation for every field
        # behind a preview gate.
        return True
    expected = condition.get("equals", True)
    current = settings.get(condition["key"])
    if isinstance(expected, bool):
        return _coerce_bool(current) is expected
    return str(current if current is not None else "") == str(expected)


def field_dependencies_are_satisfied(field, settings):
    """Whether every ``depends_on`` condition on a field holds."""
    return all(
        _dependency_is_satisfied(condition, settings)
        for condition in iter_field_dependencies(field)
    )


def get_legacy_field_names():
    """Return the V1 form field names claimed by the schema."""
    claimed = set()
    for _section_id, field in iter_fields():
        key = field.get("key")
        if not key:
            continue
        claimed.update(LEGACY_FIELD_NAMES.get(key, [key]))
    return claimed


def get_secret_setting_keys():
    """Return every settings key the schema declares as a credential.

    The V2 settings endpoint uses this to replace stored secrets with
    ``SECRET_REDACTED_VALUE`` before the document reaches a browser, which is the
    same protection the server-rendered form gets from
    ``redact_admin_settings_secrets_for_form``.
    """
    return {
        field["key"]
        for _section_id, field in iter_fields()
        if field.get("type") == "secret" and field.get("key")
    }


def get_secret_storage_paths():
    """Return where each declared credential is actually stored.

    A field's key names the control, which for historical reasons is the V1 form
    input name. That is usually also the settings key, but not always: the Web
    Search client secret is stored inside ``web_search_agent``. Redaction has to
    follow the storage location, not the control name, or the secret is
    protected in name only.
    """
    paths = set()
    for _section_id, field in iter_fields():
        if field.get("type") != "secret":
            continue
        declared = field.get("paths")
        if declared:
            paths.update(declared)
        elif field.get("key"):
            paths.add(field["key"])
    return paths


def get_nested_path_fields():
    """Return ``{key: [storage paths]}`` for fields stored outside a top-level key."""
    return {
        field["key"]: list(field["paths"])
        for _section_id, field in iter_fields()
        if field.get("paths") and field.get("key")
    }


def evaluate_dependency(dependency, read_value, runtime_flags=None):
    """Whether a ``depends_on`` condition holds, given a value reader.

    ``read_value`` takes a settings key and returns its current value, so the
    same rules apply whether the caller is reading a stored document or a draft
    that has not been saved yet.

    Five shapes are supported, and they compose:

    ``{"key": k, "equals": v}``      k currently equals v
    ``{"key": k, "not_equals": v}``  k currently differs from v
    ``{"flag": f, "equals": b}``     runtime flag f is b
    ``{"any_of": [...]}``            at least one nested condition holds
    ``{"all_of": [...]}``            every nested condition holds

    ``equals`` against a boolean compares truthiness rather than identity,
    because a settings document written by the server-rendered form stores
    checkbox state as the string ``"on"``.

    A runtime flag is resolved by the server rather than read from the settings
    document -- whether Content Understanding is offered in this cloud, say.
    ``runtime_flags`` supplies them. Without it a flag condition counts as met,
    as ``_dependency_is_satisfied`` treats it, so validation is never suppressed
    for a field behind a gate the caller cannot see.
    """
    if not dependency:
        return True

    # A list means every condition has to hold. It is the shorthand the Security
    # and Workspaces sections declare, and is equivalent to ``all_of``.
    if isinstance(dependency, list):
        return all(
            evaluate_dependency(nested, read_value, runtime_flags) for nested in dependency
        )

    if "any_of" in dependency:
        return any(
            evaluate_dependency(nested, read_value, runtime_flags)
            for nested in dependency["any_of"]
        )

    if "all_of" in dependency:
        return all(
            evaluate_dependency(nested, read_value, runtime_flags)
            for nested in dependency["all_of"]
        )

    if dependency.get("flag"):
        if runtime_flags is None:
            return True
        expected = _coerce_bool(dependency.get("equals", True))
        return bool(runtime_flags.get(dependency["flag"])) is expected

    current = read_value(dependency["key"])

    if "not_equals" in dependency:
        return not _dependency_values_match(current, dependency["not_equals"])

    return _dependency_values_match(current, dependency.get("equals", True))


def _dependency_values_match(current, expected):
    """Compare a stored value against a declared one, tolerating form shapes."""
    if isinstance(expected, bool):
        return _coerce_bool(current) is expected
    return str(current if current is not None else "").strip() == str(expected)


def _coerce_bool(value):
    """Coerce a JSON or form-shaped truthy value into a bool."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "on", "yes", "1")
    return bool(value)


def _normalize_text(value, field):
    """Strip and truncate a single-line value, applying an empty-value fallback."""
    text = str(value if value is not None else "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text and field.get("fallback_when_empty"):
        text = str(field.get("default") or "")
    max_length = field.get("max_length")
    if max_length:
        text = text[:max_length]
    return text




def _validate_front_door_url(value):
    """Return ``(url, error)`` for the Front Door origin.

    Every sign-in redirect is built from this value, so a path, a query or a
    missing scheme produces redirects that fail authentication rather than merely
    looking untidy. The server-rendered form blanks a bad value and flashes a
    message; refusing the save says the same thing without the administrator
    having to notice the field emptied itself.
    """
    candidate = str(value or "").strip().rstrip("/")
    if not candidate:
        return "", None

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in FRONT_DOOR_ALLOWED_SCHEMES:
        allowed = " or ".join(f"{scheme}://" for scheme in FRONT_DOOR_ALLOWED_SCHEMES)
        return None, f"URL must start with {allowed}."
    if not parsed.netloc:
        return None, "URL is missing a host."
    if parsed.path or parsed.query or parsed.fragment:
        return None, "Enter the origin only, with no path or query string."
    return candidate, None


def _validate_support_feedback_recipient(value):
    """Return ``(address, error)`` for the end-user Send Feedback recipient.

    The server-rendered form clears a malformed address and switches the Send
    Feedback destination off with a flash message. Refusing the save instead keeps
    what was typed on screen beside the reason, which is how V2 treats any value an
    administrator entered. A blank value is accepted: it is how the destination is
    left unconfigured, and the Support section status says so.
    """
    candidate = str(value if value is not None else "").strip()
    if not candidate:
        return "", None
    if len(candidate) > SUPPORT_FEEDBACK_RECIPIENT_MAX_LENGTH:
        return None, (
            f"Email addresses are at most {SUPPORT_FEEDBACK_RECIPIENT_MAX_LENGTH} characters."
        )
    if not SUPPORT_FEEDBACK_RECIPIENT_PATTERN.match(candidate):
        return None, "Enter one email address, such as support@contoso.com."
    return candidate, None


def _merge_support_latest_features_visibility(value, current_settings):
    """Return ``(visibility, error)`` for the User-Facing Latest Features choices.

    The V2 control sends the whole map, but the endpoint accepts partial updates,
    so submitted entries are merged over what is stored rather than over the
    catalogue defaults. Merging over the defaults would let a payload naming one
    announcement quietly re-share every other one an administrator had hidden.
    Ids the catalogue no longer has are dropped, and the result goes through the
    same normalizer the server-rendered save uses.
    """
    if not isinstance(value, dict):
        return None, "Expected a map of announcement ids to true or false."

    merged = normalize_support_latest_features_visibility(
        (current_settings or {}).get("support_latest_features_visibility", {})
    )
    for feature_id, shared in value.items():
        if feature_id in merged:
            merged[feature_id] = _coerce_bool(shared)
    return normalize_support_latest_features_visibility(merged), None


def _validate_external_link_url(url):
    """Return an error message when a navigation link URL is not safe to render."""
    candidate = str(url or "").strip()
    if not candidate:
        return "URL is required."
    if candidate.startswith("/") and not candidate.startswith("//"):
        return None

    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in EXTERNAL_LINK_ALLOWED_SCHEMES:
        return (
            "URL must be a local path or use "
            f"{' or '.join(EXTERNAL_LINK_ALLOWED_SCHEMES)}."
        )
    if not parsed.netloc:
        return "URL is missing a host."
    return None


def is_safe_external_link_url(url):
    """Return True when a navigation link URL is safe to render as an ``href``.

    The write path already refuses anything else, but only the V2 settings PATCH goes
    through it: the server-rendered admin form stores whatever string it is given, and a
    settings document predates both. Any surface that turns a stored link into an anchor
    should therefore check here rather than trust the document.
    """
    return _validate_external_link_url(url) is None


def _normalize_link_list(value):
    """Return ``(links, error)`` for an administrator-managed navigation list."""
    if not isinstance(value, list):
        return None, "Expected a list of links."

    links = []
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            return None, f"Link {index} is not an object."

        label = str(item.get("label") or "").strip()
        url = str(item.get("url") or "").strip()
        if not label:
            return None, f"Link {index} is missing a label."

        url_error = _validate_external_link_url(url)
        if url_error:
            return None, f"Link {index}: {url_error}"

        links.append({"label": label[:80], "url": url[:2000]})

    return links, None


def _normalize_checkbox_set(value, field):
    """Return ``(selection, error)`` for a multi-select checkbox group."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return None, "Expected a list of values."

    allowed = [option["value"] for option in field.get("options", [])]
    # Preserve the declared option order so the stored array is stable no matter
    # which order the browser sent the boxes in.
    selection = [option for option in allowed if option in value]

    unknown = sorted({str(item) for item in value} - set(allowed))
    if unknown:
        return None, f"Unsupported value(s): {', '.join(unknown)}."

    return selection, None


def _normalize_number(value, field):
    """Return ``(number, error)`` clamped to the field's declared bounds."""
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None, "Expected a number."

    minimum = field.get("min")
    maximum = field.get("max")
    if minimum is not None:
        number = max(minimum, number)
    if maximum is not None:
        number = min(maximum, number)
    return number, None


def is_redacted_secret(value):
    """Whether a submitted value is the placeholder shown in place of a secret."""
    return str(value if value is not None else "").strip() == SECRET_REDACTED_VALUE


def _normalize_secret(value, field):
    """Return ``(secret, error)`` for a credential field.

    A browser is never sent a stored secret; it is sent ``SECRET_REDACTED_VALUE``
    instead. Submitting that placeholder back therefore means "unchanged", and
    the only safe response is to drop the key from the update entirely. Writing
    the placeholder through would destroy the credential, and writing the
    resolved value through would echo the real secret in the PATCH response.
    """
    if is_redacted_secret(value):
        return SECRET_UNCHANGED, None

    secret = str(value if value is not None else "").strip()
    if len(secret) > SECRET_MAX_LENGTH:
        return None, f"Value is longer than {SECRET_MAX_LENGTH} characters."
    return secret, None


def _normalize_string_list(value, field):
    """Return ``(entries, error)`` for a list of short strings.

    Stored as a list, matching the settings document. The server-rendered form
    round-trips these through a newline-joined textarea, so a string arriving
    here is split the same way that form's handler splits it.

    Two sets of descriptors are honoured because the two admin groups introduced
    them separately and both are in use: ``entry_pattern``/``entry_label`` and
    ``max_entries`` validate the URL Access domain lists, while
    ``max_item_length`` and ``fallback_when_empty`` bound the Key Vault reminder
    roles and restore their default when the list is emptied.
    """
    if isinstance(value, list):
        candidates = [str(item or "") for item in value]
    else:
        candidates = re.split(r"[\n,;]+", str(value if value is not None else ""))

    # `entry_max_length` and `max_item_length` name the same cap. The default is
    # generous enough for a fully qualified domain, which is the longest thing
    # any declared list holds.
    max_length = field.get("entry_max_length", field.get("max_item_length", 253))

    entries = []
    seen = set()
    for candidate in candidates:
        # Collapse internal whitespace as well as trimming, so a value pasted out
        # of a document does not become a distinct entry from the typed one.
        entry = " ".join(candidate.split())
        if not entry:
            continue
        # Case-insensitive, matching parse_source_review_list, so an allow list
        # cannot hold both Example.com and example.com and behave unpredictably.
        folded = entry.lower()
        if folded in seen:
            continue

        pattern = field.get("entry_pattern")
        if pattern and not re.match(pattern, entry):
            return None, f"{entry!r} is not a valid {field.get('entry_label', 'entry')}."

        seen.add(folded)
        entries.append(entry[:max_length])

    maximum = field.get("max_entries")
    if maximum is not None and len(entries) > maximum:
        return None, f"Enter at most {maximum} entries."

    if not entries and field.get("fallback_when_empty"):
        # Emptying the list means "use the default" rather than "allow nobody",
        # which for the Key Vault reminder roles would silence the reminders.
        entries = list(field.get("default") or [])

    return entries, None


def _normalize_id_list(value, field):
    """Return ``(ids, error)`` for a list of assigned group or workspace ids.

    What counts as a valid id depends on the record being assigned, and the two
    cases genuinely differ in the application:

    ``id_kind: "group"``
        Delegated to ``normalize_group_workflow_allowed_group_ids``, which is what
        ``functions_settings.normalize_file_download_allowed_group_ids`` calls. It
        requires a canonical group UUID and silently drops anything else, so
        normalizing here instead would let V2 store an id the server-rendered form
        would have discarded.

    ``id_kind: "opaque"``
        Public workspace ids are not UUID-constrained --
        ``normalize_file_sync_allowed_public_workspace_ids`` only trims and
        deduplicates -- so imposing a UUID check would reject valid assignments.

    The delegation is possible because ``functions_group_assignment_ids`` was split
    out of ``functions_settings`` precisely so this module can reach it: the parent
    builds a Cosmos client at import time and is stubbed by the functional tests.

    A string is also accepted. The server-rendered File Sync pane round-trips these
    lists through a hidden textarea holding a JSON array, so a value read back from
    a document that form wrote arrives serialized rather than as a list.
    """
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return [], None
        try:
            value = json.loads(stripped)
        except ValueError:
            return None, "Expected a list of ids."

    if not isinstance(value, list):
        return None, "Expected a list of ids."

    if field.get("id_kind") == "group":
        return normalize_group_workflow_allowed_group_ids(value), None

    ids = []
    seen = set()
    for item in value:
        # The assignment picker holds records, not bare ids.
        if isinstance(item, dict):
            item = item.get("id")
        candidate = str(item or "").strip()
        if not candidate or candidate in seen:
            continue
        ids.append(candidate)
        seen.add(candidate)

    maximum = field.get("max_entries")
    if maximum is not None and len(ids) > maximum:
        return None, f"Assign at most {maximum} entries."

    return ids, None
def _normalize_promoted_popular_agents(value):
    """Normalize the Agents page promotion list.

    Imported lazily, and documented here as the exception to the imports-at-top
    rule: ``functions_settings`` reaches ``config.py``, which builds a Cosmos
    client at import time, so importing it at module scope would make this
    schema module unimportable in a plain test process.
    """
    from functions_settings import normalize_agents_page_promoted_popular_agents

    return normalize_agents_page_promoted_popular_agents(value)


def _normalize_document_action_capabilities(value):
    """Normalize the assembled document action capabilities container.

    Lazily imported for the same reason as above.
    """
    from functions_document_actions import normalize_document_action_capabilities

    return normalize_document_action_capabilities({"document_action_capabilities": value})


# Containers assembled from several ``settings_path`` fields, and the function
# that already owns validating the whole object. Bounds live there, so a limit
# typed into either admin surface is clamped the same way.
_CONTAINER_NORMALIZERS = {
    "document_action_capabilities": _normalize_document_action_capabilities,
}


def _normalize_entry_list(value):
    """Normalize a ``{value, description}`` allowlist.

    Delegated to ``functions_mcp_server_config`` so both admin surfaces agree on
    what a row is worth keeping. Imported lazily for the reason given above.
    """
    from functions_mcp_server_config import normalize_inbound_mcp_value_entries

    return normalize_inbound_mcp_value_entries(value)


def _apply_inbound_mcp_derivations(normalized, current_settings):
    """Write the flat lists the inbound MCP runtime reads.

    The runtime does not read the ``*_entries`` lists an administrator edits. It
    reads ``*_ids`` lists, and single-role settings are mirrored into
    ``*_roles`` arrays. The server-rendered form derives all of those on every
    save; without the same derivation here, an allowlist edited in V2 would be
    stored and then ignored.

    The rules are not a straight mapping, which is why this reproduces the whole
    block rather than a per-key transform: the tenant list only takes effect when
    additional tenants are allowed and always gains the deployment's own tenant,
    and the source list collapses to ``*`` when all sources are allowed.
    """
    if not any(key.startswith("inbound_mcp_") for key in normalized):
        return

    from functions_mcp_server_config import (
        INBOUND_MCP_SETTINGS_DEFAULTS,
        ensure_inbound_mcp_default_tenant_entry,
        inbound_mcp_entry_values,
        normalize_inbound_mcp_single_value,
        normalize_inbound_mcp_value_entries,
    )

    def merged(key):
        """The value this save will leave behind, edited or not."""
        if key in normalized:
            return normalized[key]
        if key in current_settings:
            return current_settings[key]
        return INBOUND_MCP_SETTINGS_DEFAULTS.get(key)

    for role_key, roles_key in (
        ("inbound_mcp_required_user_role", "inbound_mcp_required_user_roles"),
        ("inbound_mcp_required_app_role", "inbound_mcp_required_app_roles"),
    ):
        if role_key not in normalized:
            continue
        role = normalize_inbound_mcp_single_value(
            normalized[role_key],
            default_value=INBOUND_MCP_SETTINGS_DEFAULTS[role_key],
            max_length=128,
        )
        normalized[role_key] = role
        normalized[roles_key] = [role] if role else []

    if "inbound_mcp_allowed_client_app_entries" in normalized:
        entries = normalize_inbound_mcp_value_entries(
            normalized["inbound_mcp_allowed_client_app_entries"], lowercase=True
        )
        normalized["inbound_mcp_allowed_client_app_entries"] = entries
        normalized["inbound_mcp_allowed_client_app_ids"] = inbound_mcp_entry_values(
            entries, lowercase=True
        )

    if (
        "inbound_mcp_allowed_tenant_entries" in normalized
        or "inbound_mcp_allow_external_tenants" in normalized
    ):
        entries = normalize_inbound_mcp_value_entries(
            merged("inbound_mcp_allowed_tenant_entries"), lowercase=True
        )
        if _coerce_bool(merged("inbound_mcp_allow_external_tenants")):
            entries = ensure_inbound_mcp_default_tenant_entry(entries)
            tenant_ids = inbound_mcp_entry_values(entries, lowercase=True)
        else:
            # Restricting to the deployment's own tenant is expressed by the id
            # list, not by clearing the entries, so a partner tenant an admin
            # added is still there when they turn the switch back on.
            from config import TENANT_ID

            own_tenant = str(TENANT_ID or "").strip().lower()
            tenant_ids = [own_tenant] if own_tenant else []
        normalized["inbound_mcp_allowed_tenant_entries"] = entries
        normalized["inbound_mcp_allowed_tenant_ids"] = tenant_ids

    if (
        "inbound_mcp_allowed_source_entries" in normalized
        or "inbound_mcp_allow_all_source_ids" in normalized
    ):
        allow_all = _coerce_bool(merged("inbound_mcp_allow_all_source_ids"))
        entries = normalize_inbound_mcp_value_entries(
            merged("inbound_mcp_allowed_source_entries"),
            default=(
                INBOUND_MCP_SETTINGS_DEFAULTS["inbound_mcp_allowed_source_entries"]
                if allow_all
                else None
            ),
        )
        if not allow_all:
            # The wildcard row belongs to the allow-all mode. Leaving it in a
            # controlled list would silently keep accepting every source.
            entries = [entry for entry in entries if entry.get("value") != "*"]
        normalized["inbound_mcp_allowed_source_entries"] = entries
        normalized["inbound_mcp_allowed_source_ids"] = (
            ["*"] if allow_all else inbound_mcp_entry_values(entries)
        )


def _validate_retention_execution_hour(value):
    """Return ``(hour, error)`` for the daily retention run hour.

    The hour is stored as an int, because execute_retention_policy hands it to
    ``datetime.replace(hour=...)``, which raises on a string. The classic form quietly
    falls back to 2 AM for an out-of-range hour; refusing the value says so instead.
    """
    message = (
        f"Choose an hour between {RETENTION_EXECUTION_HOUR_MIN} and "
        f"{RETENTION_EXECUTION_HOUR_MAX}."
    )
    if isinstance(value, bool):
        return None, message
    if isinstance(value, int):
        hour = value
    elif isinstance(value, float) and value.is_integer():
        hour = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*\d{1,2}\s*", value):
        hour = int(value)
    else:
        return None, message
    if not RETENTION_EXECUTION_HOUR_MIN <= hour <= RETENTION_EXECUTION_HOUR_MAX:
        return None, message
    return hour, None


def _normalize_document_classification_categories(value):
    """Return ``(categories, error)`` for the document classification list.

    Applies the checks the classic save handler does -- a list of objects, each with
    a non-empty label and a colour -- and tightens two of them. The colour must be a
    six-digit hex, because it is drawn as the badge background. Two categories may
    not share a label, because a document stores the label rather than an id, so
    once applied the two could never be told apart.
    """
    if not isinstance(value, list):
        return None, "Expected a list of categories."

    categories = []
    first_use = {}
    for index, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            return None, f"Category {index} is not an object."

        raw_label = item.get("label")
        label = raw_label.strip() if isinstance(raw_label, str) else ""
        if not label:
            return None, f"Category {index} needs a label."
        if len(label) > DOCUMENT_CLASSIFICATION_LABEL_MAX_LENGTH:
            return None, (
                f"Category {index}'s label is longer than "
                f"{DOCUMENT_CLASSIFICATION_LABEL_MAX_LENGTH} characters."
            )

        raw_color = item.get("color")
        color = raw_color.strip() if isinstance(raw_color, str) else ""
        if not HEX_COLOR_PATTERN.match(color):
            return None, f"Category {index} needs a hex colour such as #808080."

        folded = label.casefold()
        if folded in first_use:
            return None, (
                f'Categories {first_use[folded]} and {index} are both labelled '
                f'"{label}". Each label must be unique.'
            )
        first_use[folded] = index
        categories.append({"label": label, "color": color.lower()})

    return categories, None


def _validate_extraction_model_name(value):
    """Return ``(model_name, error)`` for an extraction model picker field."""
    if value is None:
        return "", None
    if not isinstance(value, str):
        return None, "Select a valid model."
    return value.strip(), None


def _validate_extraction_model_selection(value):
    """Return ``(selection, error)`` for an extraction model selection reference."""
    if value is None:
        return {"endpoint_id": "", "model_id": "", "provider": ""}, None
    if not isinstance(value, dict):
        return None, "Model selection must be an object."
    for field_name in ("endpoint_id", "model_id", "provider"):
        raw = value.get(field_name)
        if raw is not None and not isinstance(raw, str):
            return None, "Model selection identifiers must be text."
    return {
        "endpoint_id": str(value.get("endpoint_id") or "").strip(),
        "model_id": str(value.get("model_id") or "").strip(),
        "provider": str(value.get("provider") or "").strip().lower(),
    }, None


def _validate_color_scheme(value):
    """Return ``(scheme, error)`` for the V2 light and dark color scheme."""
    try:
        return normalize_color_scheme(value), None
    except ColorSchemeError as error:
        return None, str(error)


# Component-backed keys that are saved through the settings PATCH. A component
# normally owns its own persistence, so the type-driven path refuses a write to one;
# these are the exceptions. Each validator returns ``(value, error)``, which is what
# lets it refuse a value with a message -- the delegated normalizers below return a
# value only and have no way to say no.
_COMPONENT_VALUE_VALIDATORS = {
    "case_custom_fields": normalize_custom_fields,
    "retention_policy_execution_hour": _validate_retention_execution_hour,
    "document_classification_categories": _normalize_document_classification_categories,
    "v2_color_scheme": _validate_color_scheme,
    "metadata_extraction_model": _validate_extraction_model_name,
    "metadata_extraction_model_selection": _validate_extraction_model_selection,
    "multimodal_vision_model": _validate_extraction_model_name,
    "multimodal_vision_model_selection": _validate_extraction_model_selection,
}


def compute_retention_next_run(hour, now=None):
    """Return the next retention run at ``hour`` UTC, as an ISO timestamp.

    The rule the classic save handler and execute_retention_policy both apply: today
    at that hour, or tomorrow once the hour has passed.
    """
    current = now or datetime.now(timezone.utc)
    next_run = current.replace(hour=hour, minute=0, second=0, microsecond=0)
    if next_run <= current:
        next_run += timedelta(days=1)
    return next_run.isoformat()


def _apply_retention_schedule(normalized, current_settings, now=None):
    """Reschedule the next retention run when a save changes what it depends on.

    The classic form recomputes ``retention_policy_next_run`` on every save. Without the
    same step, a workspace type switched on here leaves no next run at all, and the
    scheduler treats retention as due and runs it within minutes rather than at the
    chosen hour. Only a save that changes a scope switch or the hour reschedules, so an
    unrelated save never moves a pending run; a missing next run is filled in whenever
    one of those keys is saved.
    """
    submitted = [key for key in RETENTION_SCHEDULE_KEYS if key in normalized]
    if not submitted:
        return

    changed = any(normalized[key] != current_settings.get(key) for key in submitted)
    if not changed and current_settings.get("retention_policy_next_run"):
        return

    def merged(key, fallback):
        if key in normalized:
            return normalized[key]
        stored = current_settings.get(key)
        return fallback if stored is None else stored

    enabled = any(
        _coerce_bool(merged(f"enable_retention_policy_{scope}", False))
        for scope in RETENTION_SCOPES
    )
    if not enabled:
        normalized["retention_policy_next_run"] = None
        return

    hour, hour_error = _validate_retention_execution_hour(
        merged("retention_policy_execution_hour", RETENTION_EXECUTION_HOUR_DEFAULT)
    )
    if hour_error:
        hour = RETENTION_EXECUTION_HOUR_DEFAULT
    normalized["retention_policy_next_run"] = compute_retention_next_run(hour, now)


# Keys whose normalization already exists elsewhere. Reusing those functions is
# what stops the two admin surfaces from disagreeing about, for example, which
# frequency aliases are accepted or how a terms message is trimmed.
_DELEGATED_NORMALIZERS = {
    "ai_notice_message": lambda value, field: normalize_ai_notice_message(value),
    "ai_notice_frequency": lambda value, field: normalize_ai_notice_frequency(value),
    "terms_of_use_frequency": lambda value, field: normalize_terms_of_use_frequency(value),
    "terms_of_use_title": lambda value, field: normalize_terms_of_use_text(
        value, fallback="Terms of Use", max_length=TERMS_OF_USE_MAX_TITLE_LENGTH
    ),
    "terms_of_use_message": lambda value, field: normalize_terms_of_use_text(
        value, max_length=TERMS_OF_USE_MAX_MESSAGE_LENGTH
    ),
    "terms_of_use_accept_button_text": lambda value, field: normalize_terms_of_use_text(
        value, fallback="Accept and continue", max_length=TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH
    ),
    "terms_of_use_decline_button_text": lambda value, field: normalize_terms_of_use_text(
        value, fallback="Cancel", max_length=TERMS_OF_USE_MAX_BUTTON_TEXT_LENGTH
    ),
    "content_safety_violation_message": lambda value, field: (
        normalize_content_safety_violation_message(value)
    ),
    "rate_limit_message": lambda value, field: normalize_rate_limit_message(value),
    "admin_review_ai_guidance": lambda value, field: normalize_admin_review_guidance(value),
    # This component builds an editable text setting, not a separately persisted resource.
    "speech_service_resource_id": _normalize_text,
    # Declared as a component field, so it never reaches the type-driven
    # normalization below and would otherwise be written through unvalidated.
    "agents_page_promoted_popular_agents": lambda value, field: (
        _normalize_promoted_popular_agents(value)
    ),
}


def _normalize_field_value(key, value, field):
    """Return ``(normalized, error, warning)`` for one declared field."""
    field_type = field.get("type")

    if field_type in NON_PATCHABLE_TYPES:
        return None, f"{key} cannot be changed through this endpoint.", None

    if field.get("readonly"):
        # A mirror reports a value that something else owns. Accepting a write
        # here would let the Actions surface set a Chat capability, or set a key
        # the application recomputes on every read.
        owner = field.get("managed_by")
        return None, (
            f"{key} is managed by {owner}." if owner
            else f"{key} cannot be changed through this endpoint."
        ), None

    if key == "workflow_max_loop_items":
        try:
            return validate_workflow_max_loop_items(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "workflow_max_repeat_iterations":
        try:
            return validate_workflow_max_repeat_iterations(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "workflow_min_schedule_interval_seconds":
        try:
            return validate_workflow_min_schedule_interval_seconds(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "chat_orchestration_max_workflows_per_user":
        try:
            return validate_chat_orchestration_max_workflows_per_user(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "chat_orchestration_max_workflow_handoffs_per_day":
        try:
            return validate_chat_orchestration_max_workflow_handoffs_per_day(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "chat_orchestration_workflow_run_wait_max_seconds":
        try:
            return validate_chat_orchestration_workflow_run_wait_max_seconds(value), None, None
        except WorkflowLoopLimitError as error:
            return None, error.public_message, None

    if key == "m365_trusted_download_hosts":
        try:
            hosts = normalize_m365_transport_settings("auto", value)[key]
            return hosts, None, None
        except M365ProviderError as error:
            return None, error.message, None

    if field_type == "switch":
        return _coerce_bool(value), None, None

    if field_type == "secret":
        # Whitespace only, and no length cap: the value is an opaque credential,
        # and the placeholder standing in for a stored secret is resolved by the
        # route that holds the settings document, not here.
        #
        # One exception. That route resolves by settings key, and a field declaring
        # `paths` is folded into its containing object by _apply_nested_paths before
        # the route ever sees it -- the Foundry client secret arrives as part of
        # `web_search_agent`, never as a key of its own. The route cannot reach it,
        # so an untouched placeholder has to be dropped here or it would be written
        # over the stored credential.
        secret = str(value if value is not None else "").strip()
        if field.get("paths") and secret == SECRET_REDACTED_VALUE:
            return SECRET_UNCHANGED, None, None
        return secret, None, None

    if field_type == "string_list":
        items, error = _normalize_string_list(value, field)
        return items, error, None

    if field_type == "select":
        allowed = [option["value"] for option in field.get("options", [])]
        candidate = str(value or "").strip()
        if candidate not in allowed:
            return None, f"Expected one of: {', '.join(allowed)}.", None
        return candidate, None, None

    if field_type == "color":
        candidate = str(value or "").strip()
        if not HEX_COLOR_PATTERN.match(candidate):
            return None, "Expected a hex colour such as #ffc107.", None
        return candidate.lower(), None, None

    if field_type in ("range", "number"):
        number, error = _normalize_number(value, field)
        if error:
            return None, error, None
        # A field may be edited in one unit and stored in another -- File Sync's
        # per-run limit is entered in GB and stored in bytes. Bounds are declared
        # in the editing unit, so scaling happens after clamping.
        scale = field.get("scale")
        if scale:
            number = int(number * scale)
        return number, None, None

    if field_type == "checkbox_set":
        selection, error = _normalize_checkbox_set(value, field)
        return selection, error, None

    if field_type == "string_list":
        entries, error = _normalize_string_list(value, field)
        return entries, error, None

    if field_type == "entry_list":
        return _normalize_entry_list(value), None, None

    if field_type == "id_list":
        ids, error = _normalize_id_list(value, field)
        return ids, error, None

    if field_type == "group_picker":
        # Delegated so an assignment saved from V2 is byte-for-byte what the
        # server-rendered form would have stored, including how it drops ids that
        # are not canonical group UUIDs.
        return normalize_group_workflow_allowed_group_ids(value), None, None

    if field_type == "link_list":
        links, error = _normalize_link_list(value)
        return links, error, None

    if field_type == "textarea":
        text = str(value if value is not None else "")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
        max_length = field.get("max_length")
        if max_length:
            text = text[:max_length]

        warning = None
        word_limit = field.get("word_limit")
        if word_limit and len(text.split()) > word_limit:
            # Advisory only, matching the server-rendered form, which warns and
            # saves rather than blocking the whole submission.
            warning = (
                f"{len(text.split())} words exceeds the recommended "
                f"{word_limit} word limit."
            )
        return text, None, warning

    if field_type == "text":
        return _normalize_text(value, field), None, None

    return value, None, None


def _validate_redirect_url(value):
    """Return ``(normalized, error)`` for the Terms of Use cancel redirect.

    ``normalize_terms_of_use_redirect_url`` silently substitutes ``/`` for an
    unsafe target. That is the right behaviour when reading stored settings, but
    on an explicit save an administrator should be told their URL was refused
    rather than discovering later that it reverted.
    """
    candidate = str(value or "").strip()
    normalized = normalize_terms_of_use_redirect_url(candidate)
    if candidate and normalized != candidate:
        return None, (
            "Use a local path such as / or an HTTPS URL without credentials."
        )
    return normalized, None


def read_nested_setting(document, path):
    """Read a dotted path out of a settings document, or None."""
    cursor = document if isinstance(document, dict) else {}
    for part in str(path or "").split("."):
        if not isinstance(cursor, dict):
            return None
        cursor = cursor.get(part)
    return cursor


def write_nested_setting(document, path, value):
    """Write a dotted path into a document, creating intermediate objects."""
    parts = str(path or "").split(".")
    cursor = document
    for part in parts[:-1]:
        if not isinstance(cursor.get(part), dict):
            cursor[part] = {}
        cursor = cursor[part]
    cursor[parts[-1]] = value


def _normalize_chunk_size_container(container, current_settings):
    """Clamp assembled chunk sizes to the caps the embedding model allows.

    A chunk has to fit in one embedding request, so a size above the model's
    budget can never embed no matter what is saved. The server-rendered form
    computes those caps from the deployed embedding model and clamps on save;
    doing the same here is what stops the two interfaces accepting different
    values for the same setting.

    Imported lazily because the cap depends on the live settings document, and
    this module is otherwise a pure declaration that several tests import
    without ``config`` available.
    """
    try:
        from functions_settings import get_chunk_size_defaults, get_chunk_size_cap
    except Exception:
        # Without the caps the safe thing is to leave the values alone rather
        # than write unclamped ones; the embed path bounds them again anyway.
        return container, {}

    defaults = get_chunk_size_defaults()
    warnings = {}

    for key, meta in list(container.items()):
        if not isinstance(meta, dict) or "value" not in meta:
            continue

        unit = meta.get("unit") or defaults.get(key, {}).get("unit")
        if unit:
            meta["unit"] = unit

        try:
            value = int(meta["value"])
        except (TypeError, ValueError):
            value = defaults.get(key, {}).get("value", 1)

        cap = get_chunk_size_cap(current_settings, unit)
        clamped = max(1, min(value, cap) if cap else max(1, value))
        if clamped != value:
            warnings[f"chunk_size_{key}"] = (
                f"Reduced to {clamped}, the largest {unit or 'value'} that fits in one "
                "embedding request for the deployed model."
            )
        meta["value"] = clamped

    return container, warnings


# Assembled containers that need a final pass once every declared leaf has been
# written into them. Keyed by the top-level settings key the container lives at.
PATH_CONTAINER_NORMALIZERS = {
    "chunk_size": _normalize_chunk_size_container,
    "content_safety_category_thresholds": lambda container, current_settings: (
        normalize_content_safety_category_thresholds(
            container,
            legacy_threshold=(current_settings or {}).get("content_safety_block_threshold"),
        ),
        {},
    ),
}


def _apply_nested_paths(normalized, current_settings, warnings=None):
    """Move values to where they are actually stored, when that is not their own key.

    Most settings are top-level keys, so the normalized dict can be handed
    straight to ``update_settings``. Three cases are not, and two different
    descriptors express them because the two admin surfaces grew them
    separately:

    ``paths`` names one or more dotted destinations. A value assembled into a
    nested object -- the server-rendered form builds the Web Search Foundry
    connection into a single ``web_search_agent`` object -- or mirrored into
    more than one key, as URL Access domain lists are stored twice, once under
    ``url_access_*`` and once under ``source_review_*``. Writing only one leaves
    Deep Research reading the stale copy.

    ``settings_path`` names a single destination as a list of segments.
    ``document_action_capabilities`` holds the Analyze, Comparison and Merge values,
    and nothing reads a flattened form of them, so writing the flat keys through
    would save a setting the application never looks at.

    Either way the container is rebuilt from the stored object and handed back
    whole, because ``update_settings`` merges at the top level only. Writing just
    the changed leaf would replace the object and drop its siblings, so editing
    the Foundry endpoint would silently discard the agent id and the credentials.
    """
    containers = {}

    # `settings_path`: a list of segments naming one destination.
    for key in list(normalized):
        field = get_field_definition(key)
        path = (field or {}).get("settings_path")
        if not path:
            continue

        value = normalized.pop(key)
        root = path[0]
        if root not in containers:
            stored = normalized.get(root, current_settings.get(root))
            containers[root] = copy.deepcopy(stored) if isinstance(stored, dict) else {}

        node = containers[root]
        for segment in path[1:-1]:
            child = node.get(segment)
            if not isinstance(child, dict):
                child = {}
                node[segment] = child
            node = child
        node[path[-1]] = value

    # `paths`: one or more dotted destinations, possibly mirroring to several.
    nested_fields = get_nested_path_fields()
    pending = {
        key: normalized.pop(key) for key in list(normalized) if key in nested_fields
    }
    for key, value in pending.items():
        for path in nested_fields[key]:
            root, _, remainder = path.partition(".")
            if not remainder:
                # A plain mirror to another top-level key.
                normalized[root] = value
                continue

            if root not in containers:
                stored = normalized.get(root, current_settings.get(root))
                containers[root] = copy.deepcopy(stored) if isinstance(stored, dict) else {}
            write_nested_setting(containers[root], remainder, value)

    for root, container in containers.items():
        # Two registries, because the two descriptors were introduced with
        # different normalizer signatures: one reports warnings back to the
        # caller, the other validates the whole object and returns it.
        path_normalizer = PATH_CONTAINER_NORMALIZERS.get(root)
        if path_normalizer:
            container, container_warnings = path_normalizer(container, current_settings)
            if warnings is not None:
                warnings.update(container_warnings)

        container_normalizer = _CONTAINER_NORMALIZERS.get(root)
        if container_normalizer:
            container = container_normalizer(container)

        normalized[root] = container

    return normalized


def _validate_identity_header_name(value):
    """Return ``(normalized, error)`` for the model endpoint identity header name.

    ``normalize_model_endpoint_identity_header_name`` answers "" for a name that
    collides with a header the model call already sets, such as ``authorization`` or
    ``api-key``. Storing that silently would turn the header off without saying so, so
    an explicit save reports the refusal instead.
    """
    candidate = str(value or "").strip()
    if not candidate:
        return DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME, None

    normalized = normalize_model_endpoint_identity_header_name(candidate)
    if not normalized:
        return None, (
            "That header name is reserved or malformed. Use a token such as "
            f"{DEFAULT_MODEL_ENDPOINT_IDENTITY_HEADER_NAME}."
        )
    return normalized, None


REDIS_PORT_ERROR = "Enter a port from 1 to 65535, or leave it blank to use the service's port."


def _validate_redis_port(value):
    """Return ``(normalized, error)`` for the optional Redis port override.

    Stored as a string, as the server-rendered form stores it: the connection test
    reads the value with ``.strip()``. Blank means "use the port for the selected
    service". ``resolve_redis_port`` would ignore an out-of-range value at connection
    time, but on an explicit save an administrator should be told it was refused.
    """
    candidate = str(value if value is not None else "").strip()
    if not candidate:
        return "", None
    if not candidate.isdigit():
        return None, REDIS_PORT_ERROR
    port = int(candidate)
    if not 1 <= port <= 65535:
        return None, REDIS_PORT_ERROR
    return str(port), None


def _validate_multi_model_endpoint_enablement(value, current_settings):
    """Return ``(normalized, error)`` for the connections capability toggle.

    ``update_settings`` runs this key through ``coerce_multi_model_endpoint_enablement``,
    which is ``existing or requested`` -- so once connections are on they cannot be turned
    off. The classic form reflects that by rendering the checkbox only while the flag is
    off. The V2 surface has no such affordance, so without this an administrator could
    switch it off, be told the save succeeded, and be shown the toggle in its new position,
    while chat carried on routing through connections.
    """
    requested = _coerce_bool(value)
    already_on = _coerce_bool(current_settings.get("enable_multi_model_endpoints", False))

    if already_on and not requested:
        return None, (
            "Connections cannot be switched off once enabled, because existing chats, "
            "agents and workflows may already reference a model published from one."
        )
    return requested, None


def _check_acknowledgements(updates, current_settings, errors):
    """Enforce the acknowledgements a field requires before it may be enabled."""
    for _section_id, field in iter_fields():
        acknowledgement = field.get("requires_acknowledgement")
        key = field.get("key")
        if not acknowledgement or not key or key not in updates:
            continue
        if key == "enable_web_search" and updates.get(
            "web_search_provider", current_settings.get("web_search_provider", "foundry")
        ) == "web_iq":
            continue

        turning_on = _coerce_bool(updates[key])
        already_on = _coerce_bool(current_settings.get(key, False))
        if not turning_on or already_on:
            continue

        if not _coerce_bool(updates.get(acknowledgement["key"])):
            errors[key] = acknowledgement["message"]


def normalize_admin_settings_updates(updates, current_settings=None):
    """Validate and coerce a partial admin settings update.

    Returns ``(normalized, errors, warnings)``. ``normalized`` is safe to hand to
    ``update_settings``; it is only meaningful when ``errors`` is empty.

    Keys with no declared field pass through unchanged. That is deliberate: the
    V2 surface still renders undescribed groups from its ``enable_*`` scan, and
    those toggles must keep saving while the remaining groups are described.
    """
    current = current_settings or {}
    normalized = {}
    errors = {}
    warnings = {}

    # Acknowledgement flags gate a change rather than being stored themselves.
    acknowledgement_keys = {
        field["requires_acknowledgement"]["key"]
        for _section_id, field in iter_fields()
        if field.get("requires_acknowledgement")
    }

    for key, value in updates.items():
        if key in ("ui_mode_policy", "ui_default_mode"):
            from functions_ui_mode import validate_ui_setting

            try:
                normalized[key] = validate_ui_setting(key, value)
            except ValueError:
                errors[key] = "Choose a valid interface option."
            continue
        if key in acknowledgement_keys:
            continue

        if key in NON_PATCHABLE_KEYS:
            errors[key] = NON_PATCHABLE_KEYS[key]
            continue

        if key == "web_iq":
            if not isinstance(value, dict):
                errors[key] = "Web IQ configuration must be an object."
                continue
            stored = current.get("web_iq")
            connection = copy.deepcopy(stored) if isinstance(stored, dict) else {}
            for name, candidate in value.items():
                field = get_field_definition(f"web_iq_{name}")
                if not field or not field.get("paths"):
                    errors[key] = "Unknown Web IQ connection field."
                    continue
                field_value, error, warning = _normalize_field_value(f"web_iq_{name}", candidate, field)
                if error:
                    errors[f"web_iq_{name}"] = error
                elif field_value is not SECRET_UNCHANGED:
                    connection[name] = field_value
                if warning:
                    warnings[f"web_iq_{name}"] = warning
            normalized[key] = connection
            continue

        field = get_field_definition(key)

        # Delegated keys are normalized by the function that already owns them,
        # whatever their field type. This runs before the field lookup so a
        # component-backed key such as the Agents page promotion list is still
        # validated rather than written straight through.
        if key in _DELEGATED_NORMALIZERS:
            normalized[key] = _DELEGATED_NORMALIZERS[key](value, field)
            continue

        # Component-backed keys that are saved here, validated by a function that
        # can refuse a value rather than coerce it.
        if key in _COMPONENT_VALUE_VALIDATORS:
            validated, validation_error = _COMPONENT_VALUE_VALIDATORS[key](value)
            if validation_error:
                errors[key] = validation_error
            else:
                normalized[key] = validated
            continue

        if field is None:
            normalized[key] = value
            continue

        if key == "terms_of_use_decline_redirect_url":
            redirect_value, redirect_error = _validate_redirect_url(value)
            if redirect_error:
                errors[key] = redirect_error
            else:
                normalized[key] = redirect_value
            continue

        if key == "model_endpoint_identity_header_name":
            header_value, header_error = _validate_identity_header_name(value)
            if header_error:
                errors[key] = header_error
            else:
                normalized[key] = header_value
            continue

        if key == "enable_multi_model_endpoints":
            enablement, enablement_error = _validate_multi_model_endpoint_enablement(
                value, current
            )
            if enablement_error:
                errors[key] = enablement_error
            else:
                normalized[key] = enablement
            continue

        if key in ("shared_map_server_url", "shared_map_server_audience"):
            normalize_shared_map_value = (
                normalize_map_server_url if key == "shared_map_server_url" else normalize_map_server_audience
            )
            try:
                normalized[key] = normalize_shared_map_value(value)
            except ValueError as exc:
                errors[key] = str(exc)
            continue

        if key == "front_door_url":
            front_door_value, front_door_error = _validate_front_door_url(value)
            if front_door_error:
                errors[key] = front_door_error
            else:
                normalized[key] = front_door_value
            continue

        if key == "support_feedback_recipient_email":
            recipient, recipient_error = _validate_support_feedback_recipient(value)
            if recipient_error:
                errors[key] = recipient_error
            else:
                normalized[key] = recipient
            continue

        if key == "support_latest_features_visibility":
            # Declared as a component field, which the type-driven path below
            # refuses, so it is validated here instead.
            visibility, visibility_error = _merge_support_latest_features_visibility(
                value, current
            )
            if visibility_error:
                errors[key] = visibility_error
            else:
                normalized[key] = visibility
            continue

        if key == "redis_port":
            port_value, port_error = _validate_redis_port(value)
            if port_error:
                errors[key] = port_error
            else:
                normalized[key] = port_value
            continue

        if key == "cosmos_throughput_container_policies":
            # A component field, so the type-driven path below would refuse it.
            # Shape is checked here; the policy rules run once the whole save is
            # known, in _check_cosmos_throughput_policy.
            policies, policies_error = _normalize_cosmos_container_policies(value, current)
            if policies_error:
                errors[key] = policies_error
            else:
                normalized[key] = policies
            continue

        if key == "control_center_auto_refresh_time":
            refresh_time, refresh_time_error = _validate_control_center_refresh_time(value)
            if refresh_time_error:
                errors[key] = refresh_time_error
            else:
                normalized[key] = refresh_time
            continue

        if key == "control_center_auto_refresh_timezone":
            refresh_zone, refresh_zone_error = _validate_control_center_refresh_timezone(value)
            if refresh_zone_error:
                errors[key] = refresh_zone_error
            else:
                normalized[key] = refresh_zone
            continue

        field_value, error, warning = _normalize_field_value(key, value, field)
        if error:
            errors[key] = error
            continue
        if field_value is SECRET_UNCHANGED:
            # The administrator never touched this credential. Dropping it keeps
            # the stored value intact and keeps the real secret out of the
            # response, which echoes back whatever lands in ``normalized``.
            continue
        if warning:
            warnings[key] = warning
        normalized[key] = field_value

    _check_acknowledgements(updates, current, errors)
    if _coerce_bool(updates.get("web_search_consent_accepted")):
        normalized["web_search_consent_accepted"] = True

    # A switch turned on may bring companion values with it. Applied before the
    # checks below so they judge the state that will actually be stored.
    _apply_enable_defaults(normalized, current, warnings)

    # "At least one" style constraints can only be judged once the whole payload
    # is known, because the capability toggle and its selection may arrive apart.
    _check_minimum_selections(normalized, current, errors)
    _check_content_screening_dependency(normalized, current, errors)
    _check_planner_model_selection(normalized, current, errors)
    _check_extraction_model_selections(normalized, current, errors)
    _check_cosmos_throughput_policy(normalized, current, errors, warnings)

    # Applied last so the checks above still see flat keys, which is the shape
    # they and the schema are written against.
    _apply_nested_paths(normalized, current, warnings)
    _check_web_iq_settings(normalized, current, errors)

    # Same reasoning for settings that constrain each other: the pair may be edited
    # together or one at a time, so the merged state is the only thing worth
    # judging.
    _apply_cross_field_rules(normalized, current, warnings)
    _note_unaddressed_support_feedback(normalized, current, warnings)

    # Folded last so the checks above still see the flat keys they were written
    # against, and so a rejected save never assembles a container.
    if not errors:
        _apply_nested_paths(normalized, current)
        _apply_inbound_mcp_derivations(normalized, current)
        _apply_operations_derivations(normalized, current)
        # Derived from the merged scope switches and hour, so it is written only once
        # the whole save is known to be valid.
        _apply_retention_schedule(normalized, current)

    return normalized, errors, warnings


def _check_web_iq_settings(normalized, current, errors):
    """Validate the merged connection without dropping inactive credentials."""
    relevant = {
        "web_search_provider", "enable_web_search", "web_iq", "web_iq_consent_accepted",
        "web_iq_news_enabled", "web_iq_image_mode", "web_iq_video_mode",
    }
    if not relevant.intersection(normalized):
        return
    # Kept local: this schema is imported by isolated tools before app bootstrap.
    from functions_web_iq import WebIQError, get_web_iq_config, web_iq_policy

    merged = {**current, **normalized}
    if merged.get("web_search_provider", "foundry") != "web_iq" and "web_iq" not in normalized:
        return
    try:
        get_web_iq_config(merged)
        web_iq_policy(merged)
    except WebIQError as error:
        errors["web_search_provider"] = str(error)
    if merged.get("web_search_provider") == "web_iq" and _coerce_bool(merged.get("enable_web_search")) and not _coerce_bool(
        merged.get("web_iq_consent_accepted")
    ):
        errors["web_iq_consent_accepted"] = "Accept Web IQ data processing terms before enabling Web IQ."


def _validate_control_center_refresh_time(value):
    """Return ``(time, error)`` for the daily Control Center refresh time.

    The shared schedule normalizer reads anything it cannot parse as 02:00. That is
    right for a stored value and wrong for one an administrator just typed, which
    would otherwise save as a different time with no word said.
    """
    candidate = str(value if value is not None else "").strip()
    if not candidate:
        # A cleared time picker sends an empty value; the picker itself shows the
        # reader's own clock format, so the 24-hour wording below would not match it.
        return None, "Choose the time the refresh starts each day."
    if not is_valid_control_center_auto_refresh_time(candidate):
        return None, "Enter the time as HH:MM on a 24-hour clock, such as 02:00."
    return normalize_control_center_auto_refresh_time(candidate)["time"], None


def _validate_control_center_refresh_timezone(value):
    """Return ``(zone, error)`` for the Control Center refresh timezone.

    Refused rather than replaced: the shared normalizer substitutes
    America/New_York for an unknown zone, which would quietly move the refresh by
    several hours for anyone outside it.
    """
    candidate = str(value if value is not None else "").strip()
    if not is_valid_control_center_auto_refresh_timezone(candidate):
        return None, "Choose an IANA timezone, such as America/New_York or Europe/London."
    return candidate, None


def _apply_operations_derivations(normalized, current_settings):
    """Work out the Operations values that are calculated rather than edited.

    The next scheduled Control Center refresh and each log's turnoff time follow
    from other settings. The server-rendered form calculates them on every save;
    without the same step here, a schedule or timer edited in V2 would be stored and
    then ignored. Both surfaces call the same helpers, so they agree on when a save
    moves a refresh or restarts a timer, and a save that touches neither leaves both
    alone.
    """
    for kind, keys in LOGGING_TIMERS.items():
        inputs = (keys["enabled_key"], keys["timer_key"], keys["value_key"], keys["unit_key"])
        incoming = {key: normalized[key] for key in inputs if key in normalized}
        if incoming:
            normalized.update(
                resolve_logging_timer_settings(kind, incoming, current_settings)
            )

    schedule_inputs = (
        "control_center_auto_refresh_enabled",
        "control_center_auto_refresh_time",
        "control_center_auto_refresh_timezone",
    )
    incoming = {key: normalized[key] for key in schedule_inputs if key in normalized}
    if incoming:
        normalized.update(
            resolve_control_center_auto_refresh_settings(incoming, current_settings)
        )


def _check_content_screening_dependency(normalized, current_settings, errors):
    """Keep the storage prerequisite authoritative for partial settings saves."""
    screening = normalized.get(
        "enable_content_screening", current_settings.get("enable_content_screening", False),
    )
    citations = normalized.get(
        "enable_enhanced_citations", current_settings.get("enable_enhanced_citations", False),
    )
    uploads = normalized.get(
        "enable_content_screening_workspace_uploads",
        current_settings.get("enable_content_screening_workspace_uploads", True),
    )
    if screening is True and uploads is True and citations is not True:
        message = "Workspace upload screening requires Enhanced Citations. Turn off upload screening for chat-only checks. Existing holds are preserved."
        errors["enable_content_screening"] = message
        errors["enable_content_screening_workspace_uploads"] = message
        if "enable_enhanced_citations" in normalized:
            errors["enable_enhanced_citations"] = message
    for key in normalized:
        if key.startswith("content_screening"):
            errors[key] = "Manage screening policies through the dedicated Content Screening API."


PLANNER_MODEL_SETTING_KEYS = (
    "chat_orchestration_planner_deployment",
    "chat_orchestration_planner_model_id",
    "chat_orchestration_planner_model_endpoint_id",
    "chat_orchestration_planner_model_provider",
)


def _check_planner_model_selection(normalized, current_settings, errors):
    """Refuse a planner model the orchestration runtime could never resolve.

    The four keys name one model together: an endpoint and model id for a connection, or
    a deployment alone for the classic endpoint. The V2 dropdown writes them as a set, but
    the PATCH accepts any subset, so the merged result is what is judged, by the same shape
    rules `_resolve_planner_binding` applies when planning starts. Whether the named model
    still exists is not checked here: a later connection change can remove it, and the
    runtime already fails closed rather than planning with another model.
    """
    if not any(key in normalized for key in PLANNER_MODEL_SETTING_KEYS):
        return
    deployment, model_id, endpoint_id, provider = (
        str(normalized.get(key, current_settings.get(key)) or "").strip()
        for key in PLANNER_MODEL_SETTING_KEYS
    )
    problem = None
    if model_id and not endpoint_id:
        problem = (
            "chat_orchestration_planner_model_endpoint_id",
            "A planner model from an AI Connection also needs that connection's endpoint.",
        )
    elif endpoint_id and not (model_id or deployment):
        problem = (
            "chat_orchestration_planner_model_id",
            "A planner endpoint needs the model to use on it.",
        )
    elif not endpoint_id and provider and not deployment:
        problem = (
            "chat_orchestration_planner_deployment",
            "A planner model needs a deployment or an AI Connection model.",
        )
    elif not endpoint_id and provider and provider.lower() != "aoai":
        problem = (
            "chat_orchestration_planner_model_provider",
            "A classic planner deployment uses the Azure OpenAI provider; choose a connection model instead.",
        )
    if problem:
        key, message = problem
        errors[key] = message


EXTRACTION_MODEL_SELECTION_SPECS = (
    (
        "metadata_extraction_model",
        "metadata_extraction_model_selection",
        False,
        "Metadata extraction model",
    ),
    (
        "multimodal_vision_model",
        "multimodal_vision_model_selection",
        True,
        "Vision model",
    ),
)


def _extraction_model_match_rank(endpoint_cfg, model_cfg, requested_name):
    """Return how strongly an enabled connection model matches ``requested_name``."""
    deployment_name = str(model_cfg.get("deploymentName") or "").strip()
    deployment_alias = str(model_cfg.get("deployment") or "").strip()
    request_model = str(resolve_model_endpoint_request_model(endpoint_cfg, model_cfg) or "").strip()
    if requested_name in (deployment_name, deployment_alias, request_model):
        return 0
    if str(model_cfg.get("modelName") or "").strip() == requested_name:
        return 1
    if str(model_cfg.get("id") or "").strip() == requested_name:
        return 2
    return None


def _find_matching_extraction_endpoint_models(endpoints, requested_name):
    """Return all enabled ``(endpoint, model)`` pairs at the best match rank for ``requested_name``."""
    best_rank = None
    matches = []
    for endpoint_cfg in endpoints:
        if not isinstance(endpoint_cfg, dict) or not endpoint_cfg.get("enabled", True):
            continue
        for model_cfg in endpoint_cfg.get("models") or []:
            if not isinstance(model_cfg, dict) or not model_cfg.get("enabled", True):
                continue
            rank = _extraction_model_match_rank(endpoint_cfg, model_cfg, requested_name)
            if rank is None:
                continue
            if best_rank is None or rank < best_rank:
                best_rank = rank
                matches = [(endpoint_cfg, model_cfg)]
            elif rank == best_rank:
                matches.append((endpoint_cfg, model_cfg))
    return matches


def _check_extraction_model_selections(normalized, current_settings, errors):
    """Validate and resolve metadata extraction and vision model selections."""
    raw_endpoints = normalized.get("model_endpoints", current_settings.get("model_endpoints"))
    has_endpoints_key = (
        "model_endpoints" in normalized or "model_endpoints" in current_settings
    )
    endpoints = [ep for ep in (raw_endpoints or []) if isinstance(ep, dict)]
    if "enable_multi_model_endpoints" in normalized or "enable_multi_model_endpoints" in current_settings:
        multi_endpoint_enabled = _coerce_bool(
            normalized.get(
                "enable_multi_model_endpoints",
                current_settings.get("enable_multi_model_endpoints", False),
            )
        )
    else:
        multi_endpoint_enabled = bool(endpoints)

    for model_key, selection_key, requires_vision, label in EXTRACTION_MODEL_SELECTION_SPECS:
        if model_key not in normalized and selection_key not in normalized:
            continue
        if model_key in errors or selection_key in errors:
            continue

        has_model_key = model_key in normalized
        has_selection_key = selection_key in normalized
        requested_model = (
            str(normalized.get(model_key) or "").strip()
            if has_model_key
            else str(current_settings.get(model_key) or "").strip()
        )
        incoming_selection = normalized.get(selection_key) if has_selection_key else None
        sel_endpoint_id = str((incoming_selection or {}).get("endpoint_id") or "").strip()
        sel_model_id = str((incoming_selection or {}).get("model_id") or "").strip()

        # Clearing the model or clearing the selection reference clears both together.
        if (
            has_model_key
            and not requested_model
            and not sel_endpoint_id
            and not sel_model_id
        ) or (
            has_selection_key
            and not has_model_key
            and not sel_endpoint_id
            and not sel_model_id
        ):
            normalized[model_key] = ""
            normalized[selection_key] = {"endpoint_id": "", "model_id": "", "provider": ""}
            continue

        if bool(sel_endpoint_id) != bool(sel_model_id):
            errors[model_key] = "Choose a connection and one of its enabled models."
            continue

        if not multi_endpoint_enabled:
            if sel_endpoint_id or sel_model_id:
                errors[model_key] = (
                    "Turn on AI Connections before selecting a connection model."
                )
                continue

            enable_apim = _coerce_bool(
                normalized.get(
                    "enable_gpt_apim", current_settings.get("enable_gpt_apim", False)
                )
            )
            apim_raw = normalized.get(
                "azure_apim_gpt_deployment",
                current_settings.get("azure_apim_gpt_deployment"),
            )
            gpt_model_cfg = normalized.get("gpt_model", current_settings.get("gpt_model"))
            matched_record = requested_model
            if enable_apim and apim_raw is not None:
                apim_deployments = [
                    item.strip() for item in str(apim_raw or "").split(",") if item.strip()
                ]
                if apim_deployments and requested_model not in apim_deployments:
                    errors[model_key] = (
                        f"{label} '{requested_model}' is not in the configured APIM deployments."
                    )
                    continue
            elif isinstance(gpt_model_cfg, dict) and gpt_model_cfg.get("selected"):
                selected_models = [
                    item for item in (gpt_model_cfg.get("selected") or []) if isinstance(item, dict)
                ]
                matched_record = next(
                    (
                        item
                        for item in selected_models
                        if requested_model
                        in (
                            str(item.get("deploymentName") or "").strip(),
                            str(item.get("deployment") or "").strip(),
                            str(item.get("id") or "").strip(),
                            str(item.get("modelName") or "").strip(),
                        )
                    ),
                    None,
                )
                if matched_record is None:
                    errors[model_key] = (
                        f"{label} '{requested_model}' is not in the selected GPT deployments."
                    )
                    continue

            if not supports_model_capability(matched_record, "chat", "aoai"):
                errors[model_key] = (
                    f"{label} does not support chat. Please select a compatible model."
                )
                continue
            if requires_vision and not is_vision_capable_model(matched_record):
                errors[model_key] = (
                    "The selected vision model must support image input and text responses."
                )
                continue

            normalized[model_key] = requested_model
            normalized[selection_key] = {"endpoint_id": "", "model_id": "", "provider": ""}
            continue

        # Multi-endpoint mode is active.
        if sel_endpoint_id and sel_model_id:
            endpoint_cfg = next(
                (
                    ep
                    for ep in endpoints
                    if str(ep.get("id") or "").strip() == sel_endpoint_id
                ),
                None,
            )
            if not endpoint_cfg or not endpoint_cfg.get("enabled", True):
                errors[model_key] = (
                    f"{label} endpoint is not available. Please select a valid endpoint."
                )
                continue
            model_cfg = next(
                (
                    item
                    for item in (endpoint_cfg.get("models") or [])
                    if isinstance(item, dict)
                    and str(item.get("id") or "").strip() == sel_model_id
                ),
                None,
            )
            if not model_cfg or not model_cfg.get("enabled", True):
                errors[model_key] = (
                    f"{label} is not available. Please select a valid model."
                )
                continue
        elif not has_endpoints_key:
            if not supports_model_capability(requested_model, "chat", "aoai"):
                errors[model_key] = (
                    f"{label} does not support chat. Please select a compatible model."
                )
                continue
            if requires_vision and not is_vision_capable_model(requested_model):
                errors[model_key] = (
                    "The selected vision model must support image input and text responses."
                )
                continue
            normalized[model_key] = requested_model
            normalized[selection_key] = {"endpoint_id": "", "model_id": "", "provider": ""}
            continue
        else:
            matches = _find_matching_extraction_endpoint_models(endpoints, requested_model)
            if not matches:
                errors[model_key] = (
                    f"{label} is not available in the configured AI Connections."
                )
                continue
            if len(matches) > 1:
                errors[model_key] = (
                    f"Multiple AI Connections publish '{requested_model}'. "
                    f"Choose the specific connection in the {label.lower()} picker."
                )
                continue
            endpoint_cfg, model_cfg = matches[0]

        provider = str(endpoint_cfg.get("provider") or "").strip().lower()
        if not supports_model_capability(model_cfg, "chat", provider):
            errors[model_key] = (
                f"{label} does not support chat. Please select a compatible model."
            )
            continue
        if requires_vision and not is_vision_capable_model(model_cfg, endpoint_cfg):
            errors[model_key] = (
                "The selected vision model must support image input and text responses."
            )
            continue

        request_model = str(
            resolve_model_endpoint_request_model(endpoint_cfg, model_cfg)
            or model_cfg.get("deploymentName")
            or model_cfg.get("deployment")
            or model_cfg.get("modelName")
            or requested_model
        ).strip()
        normalized[model_key] = request_model
        normalized[selection_key] = {
            "endpoint_id": str(endpoint_cfg.get("id") or "").strip(),
            "model_id": str(model_cfg.get("id") or "").strip(),
            "provider": provider,
        }


# Throughput settings held in RU/s, which Cosmos autoscale moves in 1,000 RU/s steps.
COSMOS_THROUGHPUT_RU_KEYS = (
    "cosmos_throughput_scale_up_step_ru",
    "cosmos_throughput_scale_down_step_ru",
    "cosmos_throughput_min_ru",
    "cosmos_throughput_max_ru",
)


def _normalize_cosmos_container_policies(value, current_settings):
    """Return ``(policies, error)`` for the per-container throughput policies.

    The server-rendered form posts these as a JSON string and the V2 workbench as an
    object, so both are accepted. Each policy's values are normalized with the rest
    of the throughput settings once the whole save is known, in
    ``_check_cosmos_throughput_policy``.

    A policy's scale timestamps belong to the automation, not the administrator. A
    page loaded before an automatic or manual scale would otherwise write older
    timestamps back and let a container rescale inside its cooldown, so they are
    always taken from the stored document.

    ``functions_cosmos_throughput`` is imported here rather than at module scope
    because it loads the Azure identity SDK and Application Insights logging, and
    this schema module stays importable without them (see the module docstring).
    """
    from functions_cosmos_throughput import COSMOS_THROUGHPUT_POLICY_RUNTIME_FIELDS

    if isinstance(value, str):
        try:
            value = json.loads(value or "{}")
        except ValueError:
            return None, "Container policies could not be read."
    if not isinstance(value, dict):
        return None, "Container policies must be an object keyed by container name."

    stored = current_settings.get("cosmos_throughput_container_policies")
    stored = stored if isinstance(stored, dict) else {}

    policies = {}
    for name, policy in value.items():
        container_name = str(name or "").strip()
        if not container_name:
            continue
        if not isinstance(policy, dict):
            return None, f"The policy for {container_name} must be an object."
        cleaned = {
            field_name: field_value
            for field_name, field_value in policy.items()
            if field_name not in COSMOS_THROUGHPUT_POLICY_RUNTIME_FIELDS
        }
        stored_policy = stored.get(container_name)
        if isinstance(stored_policy, dict):
            for field_name in COSMOS_THROUGHPUT_POLICY_RUNTIME_FIELDS:
                if stored_policy.get(field_name):
                    cleaned[field_name] = stored_policy[field_name]
        cleaned["container_name"] = container_name
        policies[container_name] = cleaned
    return policies, None


def _describe_cosmos_adjustment(key, submitted, resolved):
    """Say why a throughput value was saved differently from how it was entered."""
    if key in COSMOS_THROUGHPUT_RU_KEYS:
        if resolved == COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU and submitted > resolved:
            return f"Saved as {resolved:,} RU/s, the most SimpleChat scales to."
        if key == "cosmos_throughput_max_ru" and resolved > submitted and submitted % 1000 == 0:
            return f"Raised to {resolved:,} RU/s so it is not below Minimum RU/s."
        return (
            f"Saved as {resolved:,} RU/s. Cosmos autoscale moves in 1,000 RU/s "
            "increments, so values round up."
        )
    if key == "cosmos_throughput_scale_down_threshold_percent":
        return f"Lowered to {resolved}% so it stays below Scale Up At."
    return f"Saved as {resolved}."


def _check_cosmos_throughput_policy(normalized, current_settings, errors, warnings):
    """Apply the throughput policy rules the server-rendered form enforces on save.

    The rules relate several settings -- Scale Up At must stay above Scale Down At,
    and each interval must cover the metrics window -- and a partial save can carry
    any one of them, so the merged result is what is judged. Each error is placed on
    the controls involved, using the rule list both admin interfaces share.

    A save that passes is normalized exactly as the server-rendered form normalizes
    it, which rounds RU/s to the increments Cosmos autoscale accepts. A value that
    changes is reported as a warning instead of being rewritten silently.

    Imported lazily for the reason ``_normalize_cosmos_container_policies`` gives.
    """
    if not any(key.startswith("cosmos_throughput_") for key in normalized):
        return

    from functions_cosmos_throughput import (
        collect_cosmos_throughput_policy_errors,
        get_cosmos_throughput_setting_keys,
        normalize_cosmos_throughput_settings,
    )

    managed_keys = [key for key in get_cosmos_throughput_setting_keys() if key in normalized]
    if not managed_keys:
        return

    candidate = dict(current_settings)
    candidate.update({key: normalized[key] for key in managed_keys})

    problems = collect_cosmos_throughput_policy_errors(candidate)
    for problem in problems:
        for setting_key in problem["setting_keys"]:
            errors.setdefault(setting_key, problem["message"])
    if problems:
        return

    resolved = normalize_cosmos_throughput_settings(candidate)
    for key in managed_keys:
        submitted = normalized[key]
        value = resolved.get(key, submitted)
        if (
            isinstance(submitted, int)
            and not isinstance(submitted, bool)
            and value != submitted
        ):
            warnings[key] = _describe_cosmos_adjustment(key, submitted, value)
        normalized[key] = value


def _apply_enable_defaults(normalized, current_settings, warnings):
    """Set the companion values a switch declares through ``on_enable``.

    The browser does this to its draft as the switch flips. Doing it here as
    well means a save that turns Enhanced extraction on through the API without
    naming a mode still moves Standard to Auto, rather than enabling a
    capability that then changes nothing.

    Only a transition counts: re-saving a switch that is already on leaves its
    companions alone, and a companion named in the same save is the
    administrator's explicit choice and always wins.
    """
    def merged(key):
        if key in normalized:
            return normalized[key]
        if key in current_settings:
            return current_settings[key]
        # A key that has never been saved reads as its declared default, which
        # is what get_settings would have merged in.
        definition = get_field_definition(key) or {}
        return definition.get("default")

    for _section_id, field in iter_fields():
        key = field.get("key")
        effect = field.get("on_enable")
        if not key or not effect or field.get("readonly"):
            continue
        if key not in normalized or not _coerce_bool(normalized[key]):
            continue
        if _coerce_bool(current_settings.get(key)):
            continue
        if not evaluate_dependency(effect.get("when"), merged):
            continue

        for companion, value in (effect.get("set") or {}).items():
            if companion in normalized:
                continue
            normalized[companion] = value
            companion_field = get_field_definition(companion) or {}
            shown = next(
                (
                    option.get("label", value)
                    for option in companion_field.get("options", [])
                    if option.get("value") == value
                ),
                value,
            )
            warnings[companion] = (
                f'Set to "{shown}" because {field.get("label", key)} was turned on.'
            )


def _apply_cross_field_rules(normalized, current_settings, warnings):
    """Reconcile settings whose valid range depends on another setting.

    The pairs may be edited together or one at a time, so the check cannot live on
    either field's own definition: only the merged state of a save can be judged.
    The server-rendered form silently brings an out-of-range value back into range;
    doing the same and saying so is kinder than rejecting a save over a value the
    administrator did not touch.
    """
    _apply_idle_warning_rule(normalized, current_settings, warnings)
    _apply_logging_timer_limits(normalized, current_settings, warnings)


def _apply_idle_warning_rule(normalized, current_settings, warnings):
    """Keep the idle warning from arriving after the sign-out it warns about."""
    if "idle_warning_minutes" not in normalized and "idle_timeout_minutes" not in normalized:
        return

    def merged(key, fallback):
        if key in normalized:
            return normalized[key]
        stored = current_settings.get(key)
        return fallback if stored is None else stored

    try:
        timeout = int(merged("idle_timeout_minutes", 30))
        warning = int(merged("idle_warning_minutes", 28))
    except (TypeError, ValueError):
        return

    if warning <= timeout:
        return

    normalized["idle_warning_minutes"] = timeout
    warnings["idle_warning_minutes"] = (
        f"Lowered to {timeout} minutes, because a warning cannot arrive after the "
        "sign-out it warns about."
    )


# The settings that together decide whether Send Feedback reaches end users.
SUPPORT_FEEDBACK_SETTING_KEYS = (
    "enable_support_menu",
    "enable_support_send_feedback",
    "support_feedback_recipient_email",
)


def _note_unaddressed_support_feedback(normalized, current_settings, warnings):
    """Say when Send Feedback is on for users but has nowhere to send.

    The server-rendered form switches the destination off in this case. V2 keeps
    what was saved and explains why users will not see it yet, so turning on the
    Support menu never silently changes a different setting; the Support section
    status reads "Needs configuration" for the same reason.

    Judged on the merged state, and only when the save touches one of the three
    keys, so an unrelated save does not repeat the note.
    """
    if not any(key in normalized for key in SUPPORT_FEEDBACK_SETTING_KEYS):
        return

    def merged(key, fallback):
        if key in normalized:
            return normalized[key]
        stored = current_settings.get(key)
        return fallback if stored is None else stored

    menu_on = _coerce_bool(merged("enable_support_menu", False))
    feedback_on = _coerce_bool(merged("enable_support_send_feedback", True))
    recipient = str(merged("support_feedback_recipient_email", "") or "").strip()
    if menu_on and feedback_on and not recipient:
        warnings["support_feedback_recipient_email"] = (
            "Users won't see Send Feedback until a recipient email is set."
        )


def _apply_logging_timer_limits(normalized, current_settings, warnings):
    """Keep each log's auto-turnoff duration inside its unit's range.

    The duration field accepts 1 to 120 because that is the widest any unit
    allows, but the real cap depends on the unit -- 24 hours, 7 days, 52 weeks --
    and either may be saved on its own. Switching 90 minutes to hours would
    otherwise ask for a 90-hour timer.
    """
    for keys in LOGGING_TIMERS.values():
        value_key, unit_key = keys["value_key"], keys["unit_key"]
        if value_key not in normalized and unit_key not in normalized:
            continue

        value = normalized.get(value_key, current_settings.get(value_key))
        unit = normalized.get(unit_key, current_settings.get(unit_key))
        try:
            requested = int(float(value))
        except (TypeError, ValueError):
            continue

        allowed, normalized_unit = clamp_logging_timer_value(requested, unit)
        if allowed == requested:
            continue

        normalized[value_key] = allowed
        direction = "Lowered" if requested > allowed else "Raised"
        limit = "the longest" if requested > allowed else "the shortest"
        warnings[value_key] = (
            f"{direction} to {allowed}, {limit} a timer measured in {normalized_unit} can run."
        )


def _check_minimum_selections(normalized, current_settings, errors):
    """Enforce ``min_selected`` once the merged state of a save is known."""
    def read_value(key):
        return normalized[key] if key in normalized else current_settings.get(key)

    for _section_id, field in iter_fields():
        key = field.get("key")
        minimum = field.get("min_selected")
        if not key or not minimum:
            continue

        # A constraint on a hidden field would reject a save for a control the
        # administrator cannot even see.
        if not evaluate_dependency(field.get("depends_on"), read_value):
            continue

        selection = (
            normalized[key] if key in normalized else current_settings.get(key) or []
        )
        if len(selection) < minimum:
            errors[key] = f"Select at least {minimum} option."
