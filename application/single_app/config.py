# config.py
import logging
import os
import tempfile
import json
import time
import threading
import base64
import re
import mimetypes
# Register font MIME types so Flask serves them correctly (required for
# X-Content-Type-Options: nosniff to not block Bootstrap Icons)
mimetypes.add_type('font/woff', '.woff')
mimetypes.add_type('font/woff2', '.woff2')
mimetypes.add_type('font/ttf', '.ttf')
mimetypes.add_type('font/otf', '.otf')
mimetypes.add_type('application/vnd.ms-outlook', '.msg')
mimetypes.add_type('application/onenote', '.one')
mimetypes.add_type('application/onenote', '.onepkg')
mimetypes.add_type('application/xml', '.xsd')
import ffmpeg_binaries as ffmpeg_bin
ffmpeg_bin.init()
from blob_container_readiness import APPLICATION_BLOB_CONTAINERS
from content_screening.contracts import screening_active
from functions_latest_features_nav import is_development_env_enabled
from functions_appinsights import log_event
from functions_cosmos_container_provisioning import (
    CosmosContainerProvisioningError,
    create_cosmos_container_via_arm,
    is_data_plane_container_create_forbidden,
)
from functions_azure_endpoint_validation import validate_configured_chat_blob_endpoint
from csp_media_sources import build_media_src_directive, parse_csp_media_origins

from functions_environment import load_simplechat_dotenv
from PIL import Image
from io import BytesIO

import azure.cosmos as azure_cosmos
from azure.cosmos import PartitionKey, exceptions
from azure.core.credentials import AzureKeyCredential
from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.search.documents import SearchClient
from azure.identity import DefaultAzureCredential, AzureAuthorityHosts
from azure.ai.contentsafety import ContentSafetyClient
from azure.storage.blob import BlobServiceClient

# Names other modules take through `from config import *`. Keep this list exact:
# functional_tests/test_module_all_exports.py fails when a module uses a config name
# that is missing here, or when a name here has no user. Modules import standard
# library and SDK names themselves; they are not re-exported from config.
__all__ = [
    # Version and Flask app settings
    "CHAT_STREAM_EXECUTOR_MAX_WORKERS",
    "CSRF_ENFORCE_ORIGIN_FOR_UNSAFE_METHODS",
    "CSRF_TRUSTED_ORIGINS",
    "EXECUTOR_MAX_WORKERS",
    "EXECUTOR_TYPE",
    "IS_DEVELOPMENT",
    "SECRET_KEY",
    "SESSION_COOKIE_HTTPONLY",
    "SESSION_COOKIE_SAMESITE",
    "SESSION_COOKIE_SECURE",
    "SESSION_TYPE",
    "V2_UI_ALLOWED_ORIGINS",
    "VERSION",
    # File types
    "ALLOWED_EXTENSIONS",
    "ALLOWED_EXTENSIONS_IMG",
    "AUDIO_EXTENSIONS",
    "AUDIO_FAST_TRANSCRIPTION_SOURCE_EXTENSIONS",
    "BASE_ALLOWED_EXTENSIONS",
    "DOCUMENT_EXTENSIONS",
    "EMAIL_EXTENSIONS",
    "IMAGE_EXTENSIONS",
    "ONENOTE_EXTENSIONS",
    "SCHEMA_EXTENSIONS",
    "TABULAR_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "VISIO_EXTENSIONS",
    "WORD_CHUNK_SIZE",
    "get_allowed_extension_categories",
    # Authentication, Teams and sign-in
    "AUTHORITY",
    "CI_BEARER_SESSION_ALLOWED_APP_IDS",
    "CI_BEARER_SESSION_REQUIRED_ROLE",
    "CLIENT_ID",
    "CLIENT_SECRET",
    "CUSTOM_TEAMS_ORIGINS",
    "ENABLE_AUTO_LOGIN_ON_INDEX",
    "ENABLE_CI_BEARER_SESSION_AUTH",
    "ENABLE_TEAMS_SSO",
    "HOME_REDIRECT_URL",
    "IDLE_TIMEOUT_EXEMPT_PATHS",
    "IDLE_TIMEOUT_EXEMPT_PREFIXES",
    "INBOUND_MCP_PRM_PATH",
    "INBOUND_MCP_RESOURCE_PATH",
    "LOGIN_REDIRECT_URL",
    "MICROSOFT_PROVIDER_AUTHENTICATION_SECRET",
    "OIDC_METADATA_URL",
    "SCOPE",
    "TEAMS_APP_RESOURCE",
    "TEAMS_SUCCESS_REDIRECT_PATH",
    "TENANT_ID",
    # Cloud environment and endpoints
    "AZURE_ENVIRONMENT",
    "CUSTOM_BLOB_STORAGE_URL_VALUE",
    "CUSTOM_GRAPH_AUTHORITY_URL_VALUE",
    "CUSTOM_GRAPH_URL_VALUE",
    "CUSTOM_IDENTITY_URL_VALUE",
    "CUSTOM_RESOURCE_MANAGER_URL_VALUE",
    "DEFAULT_VIDEO_INDEXER_ARM_API_VERSION",
    "KEY_VAULT_DOMAIN",
    "authority",
    "cognitive_services_scope",
    "credential_scopes",
    "get_redis_cache_infrastructure_endpoint",
    "resource_manager",
    "search_resource_manager",
    "video_indexer_endpoint",
    # Clients and storage
    "CLIENTS",
    "build_enhanced_citations_blob_service_client",
    "ensure_custom_favicon_file_exists",
    "ensure_custom_logo_file_exists",
    "get_enhanced_citations_storage_container_names",
    "get_enhanced_citations_storage_status",
    "initialize_clients",
    "storage_account_content_screening_container_name",
    "storage_account_group_documents_container_name",
    "storage_account_personal_chat_container_name",
    "storage_account_public_documents_container_name",
    "storage_account_user_documents_container_name",
    # Cosmos DB containers
    "cosmos_activity_logs_container",
    "cosmos_archived_conversations_container",
    "cosmos_archived_messages_container",
    "cosmos_collaboration_conversations_container",
    "cosmos_collaboration_messages_container",
    "cosmos_collaboration_user_state_container",
    "cosmos_conversation_handoffs_container",
    "cosmos_conversations_container",
    "cosmos_feedback_container",
    "cosmos_global_actions_container",
    "cosmos_governance_policies_container",
    "cosmos_group_conversations_container",
    "cosmos_group_documents_container",
    "cosmos_group_messages_container",
    "cosmos_group_prompts_container",
    "cosmos_groups_container",
    "cosmos_messages_container",
    "cosmos_notifications_container",
    "cosmos_public_documents_container",
    "cosmos_public_prompts_container",
    "cosmos_public_workspaces_container",
    "cosmos_safety_container",
    "cosmos_settings_container",
    "cosmos_user_documents_container",
    "cosmos_user_prompts_container",
    "cosmos_user_settings_container",
]

# Load environment variables from a selected dotenv profile or the default .env file.
DOTENV_LOAD_RESULT = load_simplechat_dotenv()

# Flask app configuration constants
EXECUTOR_TYPE = 'thread'
EXECUTOR_MAX_WORKERS = 30
CHAT_STREAM_EXECUTOR_MAX_WORKERS = max(8, int(os.getenv('SIMPLECHAT_CHAT_STREAM_WORKERS', '32') or '32'))
SESSION_TYPE = 'filesystem'
VERSION = "1.0.494"
IS_DEVELOPMENT = is_development_env_enabled()

# Opt-out for deployments where App Service Easy Auth is active but the platform
# /.auth/logout endpoint is not reachable on the public host (for example, when a
# custom domain or gateway does not route /.auth/* to the App Service origin).
DISABLE_APP_SERVICE_EASY_AUTH_LOGOUT = os.getenv(
    'DISABLE_APP_SERVICE_EASY_AUTH_LOGOUT',
    ''
).strip().lower() == 'true'

SESSION_COOKIE_SAMESITE = os.getenv('SESSION_COOKIE_SAMESITE', 'Lax')
SESSION_COOKIE_HTTPONLY = os.getenv('SESSION_COOKIE_HTTPONLY', 'true').lower() != 'false'
SESSION_COOKIE_SECURE = os.getenv('SESSION_COOKIE_SECURE', 'false').lower() == 'true'
CSRF_ENFORCE_ORIGIN_FOR_UNSAFE_METHODS = os.getenv(
    'CSRF_ENFORCE_ORIGIN_FOR_UNSAFE_METHODS',
    'true'
).lower() != 'false'

def _split_origin_list(raw_value):
    """Return trimmed origins from comma, space, or JSON-list environment values."""
    if not raw_value:
        return []

    value = raw_value.strip()
    parsed_values = []
    if value.startswith('['):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                parsed_values = parsed
        except (TypeError, ValueError):
            parsed_values = []
    else:
        parsed_values = re.split(r'[\s,]+', value)

    return [
        str(origin).strip().rstrip('/')
        for origin in parsed_values
        if str(origin).strip()
    ]


def _split_env_list(raw_value, lowercase=False):
    """Return trimmed values from comma, space, or JSON-list environment values."""
    if not raw_value:
        return []

    value = raw_value.strip()
    parsed_values = []
    if value.startswith('['):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                parsed_values = parsed
        except (TypeError, ValueError):
            parsed_values = []
    else:
        parsed_values = re.split(r'[\s,]+', value)

    normalized_values = []
    for item in parsed_values:
        normalized_item = str(item).strip()
        if not normalized_item:
            continue
        if lowercase:
            normalized_item = normalized_item.lower()
        normalized_values.append(normalized_item)
    return normalized_values


CSRF_TRUSTED_ORIGINS = _split_origin_list(os.getenv('CSRF_TRUSTED_ORIGINS', ''))

# Origin of a separately hosted V2 React UI.
#
# Empty by default, which is the standard deployment: Flask serves the V2 SPA itself from
# /v2, so every request is same-origin and no cross-origin handling is needed. Set this
# only when the SPA is deployed to its own App Service. Doing so enables CORS for that
# single origin, adds it to the CSRF trusted origins, and switches the session cookie to
# SameSite=None so the browser will send it cross-site.
V2_UI_ALLOWED_ORIGINS = _split_origin_list(os.getenv('V2_UI_ALLOWED_ORIGIN', ''))

SECRET_KEY = os.getenv('SECRET_KEY', 'dev-secret-key-change-in-production')

# Security Configuration
ENABLE_STRICT_TRANSPORT_SECURITY = os.getenv('ENABLE_HSTS', 'false').lower() == 'true'
HSTS_MAX_AGE = int(os.getenv('HSTS_MAX_AGE', '31536000'))  # 1 year default

CLIENTS = {}
CLIENTS_LOCK = threading.Lock()
ENHANCED_CITATIONS_STORAGE_STATUS = {}

# Base allowed extensions (always available)
BASE_ALLOWED_EXTENSIONS = {'txt', 'doc', 'docm', 'html', 'md', 'json', 'xml', 'yaml', 'yml', 'log'}
DOCUMENT_EXTENSIONS = {'pdf', 'docx', 'dotx', 'pptx', 'potx', 'ppt'}
TABULAR_EXTENSIONS = {'csv', 'xlsx', 'xls', 'xlsm'}
SCHEMA_EXTENSIONS = {'xsd'}
VISIO_EXTENSIONS = {'vsdx'}
EMAIL_EXTENSIONS = {'msg'}
ONENOTE_EXTENSIONS = {'one', 'onepkg'}

# Updates to image, video, audio, or Visio extensions should also be made in static/js/chat/chat-enhanced-citations.js if the new file types can be natively rendered in the browser.
IMAGE_EXTENSIONS = {'jpg', 'jpeg', 'png', 'bmp', 'tiff', 'tif', 'heif', 'heic'}

# Optional extensions by feature
VIDEO_EXTENSIONS = {
    'mp4', 'mov', 'avi', 'mkv', 'flv', 'mxf', 'gxf', 'ts', 'ps', '3gp', '3gpp',
    'mpg', 'wmv', 'asf', 'm4v', 'isma', 'ismv', 'dvr-ms', 'webm', 'mpeg'
}

AUDIO_EXTENSIONS = {
    '3ga', 'aac', 'ac3', 'aif', 'aifc', 'aiff', 'amr', 'ape', 'au', 'caf',
    'dts', 'f4a', 'flac', 'm4a', 'm4b', 'm4r', 'mka', 'mp2', 'mp3', 'mpa',
    'oga', 'ogg', 'opus', 'spx', 'wav', 'weba', 'wma', 'wv'
}
AUDIO_FAST_TRANSCRIPTION_SOURCE_EXTENSIONS = {'aac', 'flac', 'm4a', 'mp3', 'ogg', 'wav'}

def get_allowed_extensions(enable_video=False, enable_audio=False):
    """
    Get allowed file extensions based on feature flags.
    
    Args:
        enable_video: Whether video file support is enabled
        enable_audio: Whether audio file support is enabled
    Returns:
        set: Allowed file extensions
    """
    extensions = BASE_ALLOWED_EXTENSIONS.copy()
    extensions.update(DOCUMENT_EXTENSIONS)
    extensions.update(IMAGE_EXTENSIONS)
    extensions.update(TABULAR_EXTENSIONS)
    extensions.update(SCHEMA_EXTENSIONS)
    extensions.update(VISIO_EXTENSIONS)
    extensions.update(EMAIL_EXTENSIONS)
    extensions.update(ONENOTE_EXTENSIONS)

    if enable_video:
        extensions.update(VIDEO_EXTENSIONS)

    if enable_audio:
        extensions.update(AUDIO_EXTENSIONS)

    return extensions

def get_allowed_extension_categories(enable_video=False, enable_audio=False, enable_xsd=False):
    """
    Get allowed file extensions grouped for display in workspace upload dialogs.
    """
    categories = [
        {
            'name': 'Documents and presentations',
            'extensions': BASE_ALLOWED_EXTENSIONS | DOCUMENT_EXTENSIONS,
        },
        {
            'name': 'Tables and data',
            'extensions': TABULAR_EXTENSIONS,
        },
        {
            'name': 'Images',
            'extensions': IMAGE_EXTENSIONS,
        },
        {
            'name': 'Email and diagrams',
            'extensions': EMAIL_EXTENSIONS | VISIO_EXTENSIONS,
        },
        {
            'name': 'OneNote (typed text and tables)',
            'extensions': ONENOTE_EXTENSIONS,
        },
    ]

    if enable_audio:
        categories.append({
            'name': 'Audio',
            'extensions': AUDIO_EXTENSIONS,
        })

    if enable_video:
        categories.append({
            'name': 'Video',
            'extensions': VIDEO_EXTENSIONS,
        })

    if enable_xsd:
        categories.append({
            'name': 'XML schemas',
            'extensions': SCHEMA_EXTENSIONS,
        })

    return [
        {
            'name': category['name'],
            'extensions': sorted(category['extensions']),
        }
        for category in categories
    ]

ALLOWED_EXTENSIONS = get_allowed_extensions(enable_video=True, enable_audio=True)

# Admin UI specific extensions (for logo/favicon uploads)
ALLOWED_EXTENSIONS_IMG = {'png', 'jpg', 'jpeg'}
MAX_CONTENT_LENGTH = 5000 * 1024 * 1024  # 5000 MB AKA 5 GB

# Add Support for Custom Azure Environments
CUSTOM_GRAPH_URL_VALUE = os.getenv("CUSTOM_GRAPH_URL_VALUE", "")
CUSTOM_GRAPH_AUTHORITY_URL_VALUE = os.getenv("CUSTOM_GRAPH_AUTHORITY_URL_VALUE", "")
CUSTOM_IDENTITY_URL_VALUE = os.getenv("CUSTOM_IDENTITY_URL_VALUE", "")
CUSTOM_RESOURCE_MANAGER_URL_VALUE = os.getenv("CUSTOM_RESOURCE_MANAGER_URL_VALUE", "")
CUSTOM_BLOB_STORAGE_URL_VALUE = os.getenv("CUSTOM_BLOB_STORAGE_URL_VALUE", "")
CUSTOM_COGNITIVE_SERVICES_URL_VALUE = os.getenv("CUSTOM_COGNITIVE_SERVICES_URL_VALUE", "")
CUSTOM_SEARCH_RESOURCE_MANAGER_URL_VALUE = os.getenv("CUSTOM_SEARCH_RESOURCE_MANAGER_URL_VALUE", "")
CUSTOM_REDIS_CACHE_INFRASTRUCTURE_URL_VALUE = os.getenv("CUSTOM_REDIS_CACHE_INFRASTRUCTURE_URL_VALUE", "")
CUSTOM_OIDC_METADATA_URL_VALUE = os.getenv("CUSTOM_OIDC_METADATA_URL_VALUE", "")


# Optional User Idle Timeout Configuration
IDLE_TIMEOUT_EXEMPT_PATHS = {
    '/login',
    '/logout',
    '/logout/local',
    '/terms-of-use',
    '/terms-of-use/accept',
    '/terms-of-use/decline',
    '/getAToken',
    '/getATokenApi',
    '/ci-auth/session',
    '/robots933456.txt',
    '/favicon.ico'
}

IDLE_TIMEOUT_EXEMPT_PREFIXES = (
    '/static/',
    '/health',
    '/api/health'
)

# Azure AD Configuration
CLIENT_ID = os.getenv("CLIENT_ID")
APP_URI = f"api://{CLIENT_ID}"
CLIENT_SECRET = os.getenv("MICROSOFT_PROVIDER_AUTHENTICATION_SECRET")
TENANT_ID = os.getenv("TENANT_ID")
SCOPE = ["User.Read", "User.ReadBasic.All", "People.Read.All", "Group.Read.All"] # Adjust scope according to your needs
MICROSOFT_PROVIDER_AUTHENTICATION_SECRET = os.getenv("MICROSOFT_PROVIDER_AUTHENTICATION_SECRET")
ENABLE_CI_BEARER_SESSION_AUTH = os.getenv("ENABLE_CI_BEARER_SESSION_AUTH", "false").lower() == "true"
CI_BEARER_SESSION_ALLOWED_APP_IDS = [
    app_id.strip().lower()
    for app_id in os.getenv("CI_BEARER_SESSION_ALLOWED_APP_IDS", "").split(",")
    if app_id.strip()
]
CI_BEARER_SESSION_REQUIRED_ROLE = os.getenv("CI_BEARER_SESSION_REQUIRED_ROLE", "Admin")
ENABLE_MCP_UI = os.getenv("ENABLE_MCP_UI", os.getenv("enable_mcp_ui", "false")).lower() == "true"
INBOUND_MCP_RESOURCE_PATH = "/api/mcp"
INBOUND_MCP_PRM_ROOT_PATH = "/.well-known/oauth-protected-resource"
INBOUND_MCP_PRM_RESOURCE_PATH = f"{INBOUND_MCP_PRM_ROOT_PATH}{INBOUND_MCP_RESOURCE_PATH}"
INBOUND_MCP_LEGACY_PRM_PATH = "/.well-known/oauth-protected-resource/mcp"
INBOUND_MCP_PRM_PATH = INBOUND_MCP_PRM_RESOURCE_PATH
INBOUND_MCP_PRM_PATHS = (
    INBOUND_MCP_PRM_ROOT_PATH,
    INBOUND_MCP_PRM_RESOURCE_PATH,
    INBOUND_MCP_LEGACY_PRM_PATH,
)
INBOUND_MCP_AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
ENABLE_MCP_DESTINATION_GOVERNANCE = os.getenv("ENABLE_MCP_DESTINATION_GOVERNANCE", "false").lower() == "true"
MCP_ALLOWED_DESTINATIONS = _split_env_list(os.getenv("MCP_ALLOWED_DESTINATIONS", ""))
MCP_ALLOWED_PERSONAL_DESTINATIONS = _split_env_list(os.getenv("MCP_ALLOWED_PERSONAL_DESTINATIONS", ""))
MCP_ALLOWED_GROUP_DESTINATIONS = _split_env_list(os.getenv("MCP_ALLOWED_GROUP_DESTINATIONS", ""))
MCP_ALLOWED_GLOBAL_DESTINATIONS = _split_env_list(os.getenv("MCP_ALLOWED_GLOBAL_DESTINATIONS", ""))
MCP_BLOCK_UNSAFE_DESTINATIONS = os.getenv("MCP_BLOCK_UNSAFE_DESTINATIONS", "false").lower() == "true"
SIMPLECHAT_MCP_PRECONFIGURATION_PATHS = os.getenv("SIMPLECHAT_MCP_PRECONFIGURATION_PATHS", "")
ENABLE_LOCAL_MCP_PRECONFIGURATION = os.getenv("ENABLE_LOCAL_MCP_PRECONFIGURATION", "false").lower() == "true"
LOGIN_REDIRECT_URL = os.getenv("LOGIN_REDIRECT_URL")
HOME_REDIRECT_URL = os.getenv("HOME_REDIRECT_URL")  # Front Door URL for home page
AZURE_ENVIRONMENT = os.getenv("AZURE_ENVIRONMENT", "public") # public, usgovernment, custom
ENABLE_TEAMS_SSO = os.getenv("ENABLE_TEAMS_SSO", "false").lower() == "true"
ENABLE_AUTO_LOGIN_ON_INDEX = os.getenv("ENABLE_AUTO_LOGIN_ON_INDEX", "false").lower() == "true"
TEAMS_APP_RESOURCE = os.getenv("TEAMS_APP_RESOURCE", "")
TEAMS_SUCCESS_REDIRECT_PATH = os.getenv("TEAMS_SUCCESS_REDIRECT_PATH", "/chats")
TEAMS_FRAME_ANCESTORS = _split_origin_list(os.getenv("TEAMS_FRAME_ANCESTORS", ""))
CUSTOM_TEAMS_ORIGINS = _split_origin_list(os.getenv("CUSTOM_TEAMS_ORIGINS", ""))

WORD_CHUNK_SIZE = 400

DEFAULT_VIDEO_INDEXER_ARM_API_VERSION = os.getenv(
    'VIDEO_INDEXER_ARM_API_VERSION',
    '2024-01-01' if AZURE_ENVIRONMENT == 'usgovernment' else '2025-04-01'
)

if AZURE_ENVIRONMENT == "custom" or CUSTOM_IDENTITY_URL_VALUE or CUSTOM_GRAPH_AUTHORITY_URL_VALUE:
    AUTHORITY = f"{CUSTOM_IDENTITY_URL_VALUE.rstrip('/')}/{TENANT_ID}"
    base_authority = CUSTOM_GRAPH_AUTHORITY_URL_VALUE or CUSTOM_IDENTITY_URL_VALUE
    if not base_authority:
        base_authority = AUTHORITY.rstrip('/').removesuffix(f"/{TENANT_ID}")
    authority = base_authority
elif AZURE_ENVIRONMENT == "usgovernment":
    AUTHORITY = f"https://login.microsoftonline.us/{TENANT_ID}"
    authority = AzureAuthorityHosts.AZURE_GOVERNMENT
else:
    AUTHORITY = f"https://login.microsoftonline.com/{TENANT_ID}"
    authority = AzureAuthorityHosts.AZURE_PUBLIC_CLOUD

if AZURE_ENVIRONMENT == "custom":
    OIDC_METADATA_URL = CUSTOM_OIDC_METADATA_URL_VALUE or f"https://login.microsoftonline.com/{TENANT_ID}/v2.0/.well-known/openid-configuration"
    resource_manager = CUSTOM_RESOURCE_MANAGER_URL_VALUE
    video_indexer_endpoint = os.getenv("CUSTOM_VIDEO_INDEXER_ENDPOINT", "https://api.videoindexer.ai")
    credential_scopes=[resource_manager + "/.default"]
    cognitive_services_scope = CUSTOM_COGNITIVE_SERVICES_URL_VALUE  
    search_resource_manager = CUSTOM_SEARCH_RESOURCE_MANAGER_URL_VALUE
    KEY_VAULT_DOMAIN = os.getenv("KEY_VAULT_DOMAIN", ".vault.azure.net")
elif AZURE_ENVIRONMENT == "usgovernment":
    OIDC_METADATA_URL = CUSTOM_OIDC_METADATA_URL_VALUE or f"https://login.microsoftonline.us/{TENANT_ID}/v2.0/.well-known/openid-configuration"
    resource_manager = "https://management.usgovcloudapi.net"
    credential_scopes=[resource_manager + "/.default"]
    cognitive_services_scope = "https://cognitiveservices.azure.us/.default"
    video_indexer_endpoint = "https://api.videoindexer.ai.azure.us"
    search_resource_manager = "https://search.azure.us"
    KEY_VAULT_DOMAIN = ".vault.usgovcloudapi.net"
else:
    OIDC_METADATA_URL = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0/.well-known/openid-configuration"
    resource_manager = "https://management.azure.com"
    credential_scopes=[resource_manager + "/.default"]
    cognitive_services_scope = "https://cognitiveservices.azure.com/.default"
    video_indexer_endpoint = "https://api.videoindexer.ai"
    search_resource_manager = "https://search.azure.com"
    KEY_VAULT_DOMAIN = ".vault.azure.net"

if ENABLE_TEAMS_SSO and not TEAMS_FRAME_ANCESTORS:
    if AZURE_ENVIRONMENT == "usgovernment":
        TEAMS_FRAME_ANCESTORS = [
            "https://teams.microsoft.us",
            "https://*.teams.microsoft.us",
        ]
    elif AZURE_ENVIRONMENT == "public":
        TEAMS_FRAME_ANCESTORS = [
            "https://teams.microsoft.com",
            "https://*.teams.microsoft.com",
        ]

if ENABLE_TEAMS_SSO and not CUSTOM_TEAMS_ORIGINS:
    CUSTOM_TEAMS_ORIGINS = list(TEAMS_FRAME_ANCESTORS)

TEAMS_ALLOWED_ORIGINS = list(dict.fromkeys(TEAMS_FRAME_ANCESTORS + CUSTOM_TEAMS_ORIGINS))
if ENABLE_TEAMS_SSO:
    CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(CSRF_TRUSTED_ORIGINS + TEAMS_ALLOWED_ORIGINS))
    if SESSION_COOKIE_SAMESITE.lower() != 'none':
        SESSION_COOKIE_SAMESITE = 'None'
    SESSION_COOKIE_SECURE = True

TEAMS_APP_RESOURCE = TEAMS_APP_RESOURCE or (f"api://{CLIENT_ID}" if CLIENT_ID else "")

# When the V2 SPA is hosted on its own App Service, its origin has to be trusted for CSRF
# and the session cookie has to be sent cross-site. This mirrors the Teams SSO handling
# above and stays completely inert when V2_UI_ALLOWED_ORIGIN is unset, so the default
# same-origin deployment keeps SameSite=Lax.
if V2_UI_ALLOWED_ORIGINS:
    CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(CSRF_TRUSTED_ORIGINS + V2_UI_ALLOWED_ORIGINS))
    if SESSION_COOKIE_SAMESITE.lower() != 'none':
        SESSION_COOKIE_SAMESITE = 'None'
    SESSION_COOKIE_SECURE = True

FRAME_ANCESTORS_DIRECTIVE = "frame-ancestors 'self'"
if TEAMS_FRAME_ANCESTORS:
    FRAME_ANCESTORS_DIRECTIVE = f"{FRAME_ANCESTORS_DIRECTIVE} {' '.join(TEAMS_FRAME_ANCESTORS)}"

# External hosts whose audio and video the chat may play in place, for example the media links an
# OpenAPI action returns. Empty by default, which keeps media-src same-origin. Only bare https
# origins are accepted (see csp_media_sources.py); anything else is ignored and logged.
CSP_MEDIA_SRC_ORIGINS, _rejected_csp_media_origins = parse_csp_media_origins(os.getenv('CSP_MEDIA_SRC_ORIGINS', ''))
if _rejected_csp_media_origins:
    log_event(
        "[CSP] Ignored CSP_MEDIA_SRC_ORIGINS entries that are not bare https origins.",
        extra={"rejected_entries": _rejected_csp_media_origins},
        level=logging.WARNING,
    )
MEDIA_SRC_DIRECTIVE = build_media_src_directive(CSP_MEDIA_SRC_ORIGINS)


# Security Headers Configuration
SECURITY_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-XSS-Protection': '1; mode=block',
    'Referrer-Policy': 'strict-origin-when-cross-origin',
    'Content-Security-Policy': (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https: blob:; "
        "font-src 'self'; "
        "worker-src 'self'; "
        "connect-src 'self' https: wss: ws:; "
        f"{MEDIA_SRC_DIRECTIVE}; "
        "frame-src 'self' blob:; "
        "object-src 'none'; "
        f"{FRAME_ANCESTORS_DIRECTIVE}; "
        "base-uri 'self';"
    )
}

if not ENABLE_TEAMS_SSO:
    SECURITY_HEADERS['X-Frame-Options'] = 'DENY'

def get_redis_cache_infrastructure_endpoint(redis_hostname: str) -> str:
    """
    Get the appropriate Redis cache infrastructure endpoint based on Azure environment.
    
    Args:
        redis_hostname (str): The hostname of the Redis cache instance
        
    Returns:
        str: The complete endpoint URL for Redis cache infrastructure token acquisition
    """
    if AZURE_ENVIRONMENT == "usgovernment":
        return f"https://{redis_hostname}.cacheinfra.azure.us:10225/appid"
    elif AZURE_ENVIRONMENT == "custom" and CUSTOM_REDIS_CACHE_INFRASTRUCTURE_URL_VALUE:
        # For custom environments, allow override via environment variable
        # Format: https://{hostname}.custom-cache-domain.com:10225/appid
        return CUSTOM_REDIS_CACHE_INFRASTRUCTURE_URL_VALUE.format(hostname=redis_hostname)
    else:
        # Default to Azure Public Cloud
        return f"https://{redis_hostname}.cacheinfra.windows.net:10225/appid"
    

storage_account_user_documents_container_name = "user-documents"
storage_account_group_documents_container_name = "group-documents"
storage_account_public_documents_container_name = "public-documents"
storage_account_personal_chat_container_name = "personal-chat"
storage_account_group_chat_container_name = "group-chat"
storage_account_content_screening_container_name = "content-screening"


def get_enhanced_citations_storage_container_names():
    """Return the source blob containers used by Enhanced Citations."""
    return list(APPLICATION_BLOB_CONTAINERS)


def _set_enhanced_citations_storage_status(
    state,
    message,
    enabled=False,
    configured=False,
    authentication_type=None,
    error_type=None,
):
    """Record non-secret Enhanced Citations storage startup status for admin diagnostics."""
    ENHANCED_CITATIONS_STORAGE_STATUS.clear()
    ENHANCED_CITATIONS_STORAGE_STATUS.update({
        "state": state,
        "message": message,
        "enabled": bool(enabled),
        "configured": bool(configured),
        "authentication_type": authentication_type or "",
        "error_type": error_type or "",
        "container_names": get_enhanced_citations_storage_container_names(),
    })


def get_enhanced_citations_storage_status():
    """Return a copy of the current Enhanced Citations storage startup status."""
    if not ENHANCED_CITATIONS_STORAGE_STATUS:
        _set_enhanced_citations_storage_status(
            "not_initialized",
            "Enhanced Citations storage has not been initialized for this process.",
        )
    return dict(ENHANCED_CITATIONS_STORAGE_STATUS)


def build_enhanced_citations_blob_service_client(settings):
    """Build the Enhanced Citations Blob service client without probing the network."""
    settings = settings or {}
    authentication_type = str(settings.get("office_docs_authentication_type") or "key").strip()
    if authentication_type == "managed_identity":
        blob_endpoint = str(settings.get("office_docs_storage_account_blob_endpoint") or "").strip()
        if not blob_endpoint:
            raise ValueError("Enhanced Citations blob endpoint is required for managed identity authentication.")
        # Endpoint ownership is deployment configuration, not a file/action argument.
        safe_blob_endpoint = validate_configured_chat_blob_endpoint(
            blob_endpoint,
            CUSTOM_BLOB_STORAGE_URL_VALUE if AZURE_ENVIRONMENT == "custom" else "",
        )
        # codeql[py/full-ssrf]
        return BlobServiceClient(account_url=safe_blob_endpoint, credential=DefaultAzureCredential())

    connection_string = str(settings.get("office_docs_storage_account_url") or "").strip()
    if not connection_string:
        raise ValueError("Enhanced Citations storage connection string is required for key authentication.")
    return BlobServiceClient.from_connection_string(connection_string)


def _initialize_enhanced_citations_storage_client(settings, enable_enhanced_citations):
    """Initialize optional Enhanced Citations storage without startup network calls."""
    authentication_type = str((settings or {}).get("office_docs_authentication_type") or "key").strip()
    if not enable_enhanced_citations:
        CLIENTS.pop("storage_account_office_docs_client", None)
        _set_enhanced_citations_storage_status(
            "disabled",
            "Enhanced Citations storage is disabled.",
            authentication_type=authentication_type,
        )
        return

    try:
        blob_service_client = build_enhanced_citations_blob_service_client(settings)
        CLIENTS["storage_account_office_docs_client"] = blob_service_client
        _set_enhanced_citations_storage_status(
            "configured",
            "Enhanced Citations storage client was configured at startup. Live container checks are deferred until upload or admin connection testing.",
            enabled=True,
            configured=True,
            authentication_type=authentication_type,
        )
        log_event(
            "[ENHANCED_CITATIONS] Storage client configured without startup container checks.",
            extra={
                "authentication_type": authentication_type,
                "container_count": len(get_enhanced_citations_storage_container_names()),
            },
            level=logging.INFO,
        )
    except Exception as exc:
        CLIENTS.pop("storage_account_office_docs_client", None)
        _set_enhanced_citations_storage_status(
            "initialization_failed",
            "Enhanced Citations storage is enabled but the storage client could not be configured. The application will continue running, but Enhanced Citations storage operations will fail until settings are corrected.",
            enabled=True,
            configured=False,
            authentication_type=authentication_type,
            error_type=type(exc).__name__,
        )
        log_event(
            "[ENHANCED_CITATIONS] Storage client initialization failed during startup; continuing without Enhanced Citations storage.",
            extra={
                "authentication_type": authentication_type,
                "error_type": type(exc).__name__,
            },
            level=logging.WARNING,
            exceptionTraceback=True,
        )

# Initialize Azure Cosmos DB client
cosmos_endpoint = os.getenv("AZURE_COSMOS_ENDPOINT")
cosmos_key = os.getenv("AZURE_COSMOS_KEY")
cosmos_authentication_type = os.getenv("AZURE_COSMOS_AUTHENTICATION_TYPE", "key") #key or managed_identity

if cosmos_authentication_type == "managed_identity":
    cosmos_client = azure_cosmos.CosmosClient(cosmos_endpoint, credential=DefaultAzureCredential(), consistency_level="Session")
else:
    cosmos_client = azure_cosmos.CosmosClient(cosmos_endpoint, cosmos_key, consistency_level="Session")

cosmos_database_name = "SimpleChat"
cosmos_database = cosmos_client.create_database_if_not_exists(cosmos_database_name)

_cosmos_create_container_if_not_exists = cosmos_database.create_container_if_not_exists


def _create_container_if_not_exists_with_conflict_recovery(*args, **kwargs):
    """Return or provision a container after a concurrent startup race.

    Under managed identity Cosmos refuses data-plane container creation (403), so
    a missing container is created through ARM instead.
    """
    try:
        return _cosmos_create_container_if_not_exists(*args, **kwargs)
    except exceptions.CosmosResourceExistsError:
        container_id = kwargs.get('id')
        if container_id is None and args:
            container_id = args[0]

        if not container_id:
            raise

        container = cosmos_database.get_container_client(container_id)
        for attempt in range(7):
            try:
                container.read()
                return container
            except exceptions.CosmosResourceNotFoundError:
                time.sleep(min(0.1 * (2 ** attempt), 2.0))
        # The final read surfaces a container that is still missing.
        container.read()
        return container
    except exceptions.CosmosHttpResponseError as exc:
        if (
            cosmos_authentication_type != "managed_identity"
            or not is_data_plane_container_create_forbidden(exc)
        ):
            raise

        container_options = dict(zip(("id", "partition_key"), args))
        container_options.update(kwargs)
        try:
            create_cosmos_container_via_arm(
                container_options,
                database_name=cosmos_database_name,
                resource_manager_endpoint=resource_manager,
                authority=authority,
            )
        except CosmosContainerProvisioningError as provisioning_error:
            log_event(
                "[CosmosContainers] Could not create a missing Cosmos container under managed identity.",
                extra={
                    "container_name": container_options.get("id"),
                    "error": str(provisioning_error),
                },
                level=logging.ERROR,
            )
            raise provisioning_error from exc

        container = cosmos_database.get_container_client(container_options["id"])
        container.read()
        return container


cosmos_database.create_container_if_not_exists = _create_container_if_not_exists_with_conflict_recovery

cosmos_conversations_container_name = "conversations"
cosmos_conversations_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_conversations_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_messages_container_name = "messages"
cosmos_messages_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_messages_container_name,
    partition_key=PartitionKey(path="/conversation_id")
)

cosmos_conversation_handoffs_container_name = "conversation_handoffs"
cosmos_conversation_handoffs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_conversation_handoffs_container_name,
    partition_key=PartitionKey(path="/destination_conversation_id")
)

cosmos_chat_links_container_name = "chat_links"
cosmos_chat_links_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_chat_links_container_name,
    partition_key=PartitionKey(path="/id"),
    default_ttl=-1,
)

cosmos_tabular_export_runs_container_name = "tabular_export_runs"
cosmos_tabular_export_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_tabular_export_runs_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_support_exports_container_name = "support_exports"
cosmos_support_exports_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_support_exports_container_name,
    partition_key=PartitionKey(path="/partition_key"),
    default_ttl=-1,
)

cosmos_data_management_jobs_container_name = "data_management_jobs"
DATA_MANAGEMENT_HISTORY_INDEXING_POLICY = {
    "indexingMode": "consistent",
    "automatic": True,
    "includedPaths": [{"path": "/*"}],
    "excludedPaths": [{"path": "/\"_etag\"/?"}],
    "compositeIndexes": [[
        {"path": "/created_at", "order": "descending"},
        {"path": "/id", "order": "descending"},
    ]],
}
cosmos_data_management_jobs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_data_management_jobs_container_name,
    partition_key=PartitionKey(path="/id"),
    indexing_policy=DATA_MANAGEMENT_HISTORY_INDEXING_POLICY
)

cosmos_data_management_job_items_container_name = "data_management_job_items"
cosmos_data_management_job_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_data_management_job_items_container_name,
    partition_key=PartitionKey(path="/job_id")
)

cosmos_data_management_backup_item_states_container_name = "data_management_backup_item_states"
cosmos_data_management_backup_item_states_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_data_management_backup_item_states_container_name,
    partition_key=PartitionKey(path="/source_scope")
)

cosmos_personal_workflows_container_name = "personal_workflows"
cosmos_personal_workflows_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_workflows_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_personal_workflow_runs_container_name = "personal_workflow_runs"
cosmos_personal_workflow_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_workflow_runs_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_personal_workflow_run_items_container_name = "personal_workflow_run_items"
cosmos_personal_workflow_run_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_workflow_run_items_container_name,
    partition_key=PartitionKey(path="/run_id")
)

cosmos_group_workflows_container_name = "group_workflows"
cosmos_group_workflows_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_workflows_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_group_workflow_runs_container_name = "group_workflow_runs"
cosmos_group_workflow_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_workflow_runs_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_group_workflow_run_items_container_name = "group_workflow_run_items"
cosmos_group_workflow_run_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_workflow_run_items_container_name,
    partition_key=PartitionKey(path="/run_id")
)

cosmos_orchestration_runs_container_name = "orchestration_runs"
cosmos_orchestration_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_orchestration_runs_container_name,
    partition_key=PartitionKey(path="/conversation_id")
)

cosmos_orchestration_run_steps_container_name = "orchestration_run_steps"
cosmos_orchestration_run_steps_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_orchestration_run_steps_container_name,
    partition_key=PartitionKey(path="/run_id")
)

cosmos_group_conversations_container_name = "group_conversations"
cosmos_group_conversations_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_conversations_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_group_messages_container_name = "group_messages"
cosmos_group_messages_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_messages_container_name,
    partition_key=PartitionKey(path="/conversation_id")
)

cosmos_collaboration_conversations_container_name = "collaboration_conversations"
cosmos_collaboration_conversations_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_collaboration_conversations_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_collaboration_messages_container_name = "collaboration_messages"
cosmos_collaboration_messages_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_collaboration_messages_container_name,
    partition_key=PartitionKey(path="/conversation_id")
)

cosmos_collaboration_user_state_container_name = "collaboration_user_state"
cosmos_collaboration_user_state_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_collaboration_user_state_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_settings_container_name = "settings"
cosmos_settings_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_settings_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_custom_pages_container_name = "custom_pages"
cosmos_custom_pages_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_custom_pages_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_groups_container_name = "groups"
cosmos_groups_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_groups_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_public_workspaces_container_name = "public_workspaces"
cosmos_public_workspaces_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_workspaces_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_user_documents_container_name = "documents"
cosmos_user_documents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_user_documents_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_group_documents_container_name = "group_documents"
cosmos_group_documents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_documents_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_public_documents_container_name = "public_documents"
cosmos_public_documents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_documents_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_document_access_index_container_name = "document_access_index"
cosmos_document_access_index_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_document_access_index_container_name,
    partition_key=PartitionKey(path="/scope_key")
)

cosmos_workspace_conversation_usage_container_name = "workspace_conversation_usage"
cosmos_workspace_conversation_usage_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_workspace_conversation_usage_container_name,
    partition_key=PartitionKey(path="/scope_key")
)

cosmos_group_follow_ups_container_name = "group_follow_ups"
cosmos_group_follow_ups_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_follow_ups_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_group_monitoring_records_container_name = "group_monitoring_records"
cosmos_group_monitoring_records_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_monitoring_records_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_workspace_agreements_container_name = "workspace_agreements"
cosmos_workspace_agreements_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_workspace_agreements_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_conversation_access_grants_container_name = "conversation_access_grants"
cosmos_conversation_access_grants_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_conversation_access_grants_container_name,
    partition_key=PartitionKey(path="/scope_key")
)

# The stored copies are never searched by their content, so only the fields around them are indexed.
CASE_CONVERSATION_RECORDS_INDEXING_POLICY = {
    "indexingMode": "consistent",
    "automatic": True,
    "includedPaths": [{"path": "/*"}],
    "excludedPaths": [
        {"path": "/conversation/*"}, {"path": "/message/*"}, {"path": "/thought/*"}, {"path": "/\"_etag\"/?"},
    ],
}
cosmos_case_conversation_records_container_name = "case_conversation_records"
cosmos_case_conversation_records_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_case_conversation_records_container_name,
    partition_key=PartitionKey(path="/record_key"),
    indexing_policy=CASE_CONVERSATION_RECORDS_INDEXING_POLICY,
)

cosmos_content_screening_container_name = "content_screening"
# Content Screening is withheld from 1.0: its container is neither created nor
# opened. The one-time release cleanup reaches an existing one by name.
cosmos_content_screening_container = (
    cosmos_database.create_container_if_not_exists(
        id=cosmos_content_screening_container_name,
        partition_key=PartitionKey(path="/partition_key")
    )
    if screening_active() else None
)

cosmos_key_vault_secret_reminders_container_name = "key_vault_secret_reminders"
cosmos_key_vault_secret_reminders_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_key_vault_secret_reminders_container_name,
    partition_key=PartitionKey(path="/scope_key")
)

cosmos_personal_file_sync_sources_container_name = "personal_file_sync_sources"
cosmos_personal_file_sync_sources_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_file_sync_sources_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_group_file_sync_sources_container_name = "group_file_sync_sources"
cosmos_group_file_sync_sources_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_file_sync_sources_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_public_file_sync_sources_container_name = "public_file_sync_sources"
cosmos_public_file_sync_sources_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_file_sync_sources_container_name,
    partition_key=PartitionKey(path="/public_workspace_id")
)

cosmos_personal_workspace_identities_container_name = "personal_workspace_identities"
cosmos_action_credential_state_container_name = "action_credential_state"
cosmos_bitbucket_connections_container = cosmos_database.create_container_if_not_exists(
    id="bitbucket_connections",
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1,
)
cosmos_action_credential_state_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_action_credential_state_container_name,
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1,
)

cosmos_personal_workspace_identities_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_workspace_identities_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_group_workspace_identities_container_name = "group_workspace_identities"
cosmos_group_workspace_identities_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_workspace_identities_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_public_workspace_identities_container_name = "public_workspace_identities"
cosmos_public_workspace_identities_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_workspace_identities_container_name,
    partition_key=PartitionKey(path="/public_workspace_id")
)

cosmos_global_workspace_identities_container_name = "global_workspace_identities"
cosmos_global_workspace_identities_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_global_workspace_identities_container_name,
    partition_key=PartitionKey(path="/global_id")
)

cosmos_personal_file_sync_items_container_name = "personal_file_sync_items"
cosmos_personal_file_sync_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_file_sync_items_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_group_file_sync_items_container_name = "group_file_sync_items"
cosmos_group_file_sync_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_file_sync_items_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_public_file_sync_items_container_name = "public_file_sync_items"
cosmos_public_file_sync_items_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_file_sync_items_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_personal_file_sync_runs_container_name = "personal_file_sync_runs"
cosmos_personal_file_sync_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_file_sync_runs_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_group_file_sync_runs_container_name = "group_file_sync_runs"
cosmos_group_file_sync_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_file_sync_runs_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_public_file_sync_runs_container_name = "public_file_sync_runs"
cosmos_public_file_sync_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_file_sync_runs_container_name,
    partition_key=PartitionKey(path="/source_id")
)

cosmos_user_settings_container_name = "user_settings"
cosmos_user_settings_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_user_settings_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_safety_container_name = "safety"
cosmos_safety_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_safety_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_feedback_container_name = "feedback"
cosmos_feedback_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_feedback_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_archived_conversations_container_name = "archived_conversations"
cosmos_archived_conversations_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_archived_conversations_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_archived_messages_container_name = "archived_messages"
cosmos_archived_messages_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_archived_messages_container_name,
    partition_key=PartitionKey(path="/conversation_id")
)

cosmos_user_prompts_container_name = "prompts"
cosmos_user_prompts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_user_prompts_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_group_prompts_container_name = "group_prompts"
cosmos_group_prompts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_prompts_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_public_prompts_container_name = "public_prompts"
cosmos_public_prompts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_public_prompts_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_file_processing_container_name = "file_processing"
cosmos_file_processing_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_file_processing_container_name,
    partition_key=PartitionKey(path="/document_id")
)

cosmos_personal_agents_container_name = "personal_agents"
cosmos_personal_agents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_agents_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_personal_actions_container_name = "personal_actions"
cosmos_personal_actions_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_personal_actions_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_group_agents_container_name = "group_agents"
cosmos_group_agents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_agents_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_group_actions_container_name = "group_actions"
cosmos_group_actions_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_group_actions_container_name,
    partition_key=PartitionKey(path="/group_id")
)

cosmos_global_agents_container_name = "global_agents"
cosmos_global_agents_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_global_agents_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_global_actions_container_name = "global_actions"
cosmos_global_actions_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_global_actions_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_governance_policies_container_name = "governance_policies"
cosmos_governance_policies_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_governance_policies_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_governance_item_policies_container_name = "governance_item_policies"
cosmos_governance_item_policies_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_governance_item_policies_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_agent_templates_container_name = "agent_templates"
cosmos_agent_templates_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_agent_templates_container_name,
    partition_key=PartitionKey(path="/id")
)

cosmos_agent_facts_container_name = "agent_facts"
cosmos_agent_facts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_agent_facts_container_name,
    partition_key=PartitionKey(path="/scope_id")
)

cosmos_search_cache_container_name = "search_cache"
cosmos_search_cache_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_search_cache_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_activity_logs_container_name = "activity_logs"
ACTIVITY_LOGS_INDEXING_POLICY = {
    "indexingMode": "consistent",
    "automatic": True,
    "includedPaths": [{"path": "/*"}],
    "excludedPaths": [{"path": "/\"_etag\"/?"}],
    "compositeIndexes": [[
        {"path": "/timestamp", "order": "descending"},
        {"path": "/id", "order": "descending"},
        {"path": "/user_id", "order": "descending"},
    ]],
}
cosmos_activity_logs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_activity_logs_container_name,
    partition_key=PartitionKey(path="/user_id"),
    indexing_policy=ACTIVITY_LOGS_INDEXING_POLICY,
)

cosmos_notifications_container_name = "notifications"
cosmos_notifications_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_notifications_container_name,
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1  # TTL disabled by default, enabled per-document
)

cosmos_approvals_container_name = "approvals"
cosmos_approvals_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_approvals_container_name,
    partition_key=PartitionKey(path="/group_id"),
    default_ttl=-1  # TTL disabled by default, enabled per-document for auto-cleanup
)

cosmos_msgraph_pending_actions_container_name = "msgraph_pending_actions"
cosmos_msgraph_pending_actions_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_msgraph_pending_actions_container_name,
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1
)

cosmos_m365_connections_container_name = "m365_connections"
cosmos_m365_connections_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_m365_connections_container_name,
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1,
)

cosmos_m365_execution_runs_container_name = "m365_execution_runs"
cosmos_m365_execution_runs_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_m365_execution_runs_container_name,
    partition_key=PartitionKey(path="/user_id"),
    default_ttl=-1,
)

cosmos_thoughts_container_name = "thoughts"
cosmos_thoughts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_thoughts_container_name,
    partition_key=PartitionKey(path="/user_id")
)

cosmos_archived_thoughts_container_name = "archive_thoughts"
cosmos_archived_thoughts_container = cosmos_database.create_container_if_not_exists(
    id=cosmos_archived_thoughts_container_name,
    partition_key=PartitionKey(path="/user_id")
)

def ensure_custom_logo_file_exists(app, settings):
    """
    If custom_logo_base64 or custom_logo_dark_base64 is present in settings, ensure the appropriate
    static files exist and reflect the current base64 data. Overwrites if necessary.
    If base64 is empty/missing, preserves any existing file on disk.
    """
    # Handle light mode logo
    custom_logo_b64 = settings.get('custom_logo_base64', '')
    logo_filename = 'custom_logo.png'
    logo_path = os.path.join(app.root_path, 'static', 'images', logo_filename)
    images_dir = os.path.dirname(logo_path)

    # Ensure the directory exists
    os.makedirs(images_dir, exist_ok=True)

    if not custom_logo_b64:
        # No custom logo in DB; preserve existing file if one is already present
        if os.path.exists(logo_path):
            print(f"Preserving existing {logo_filename}; no custom logo base64 value found in settings.")
    else:
        # Custom logo exists in settings, write/overwrite the file
        try:
            # Decode the current base64 string
            decoded = base64.b64decode(custom_logo_b64)

            # Write the decoded data to the file, overwriting if it exists
            with open(logo_path, 'wb') as f:
                f.write(decoded)
            print(f"Ensured {logo_filename} exists and matches current settings.")

        except (base64.binascii.Error, TypeError, OSError) as ex:
            print(f"Failed to write/overwrite {logo_filename}: {ex}")
        except Exception as ex:
            print(f"Unexpected error writing {logo_filename}: {ex}")

    # Handle dark mode logo
    custom_logo_dark_b64 = settings.get('custom_logo_dark_base64', '')
    logo_dark_filename = 'custom_logo_dark.png'
    logo_dark_path = os.path.join(app.root_path, 'static', 'images', logo_dark_filename)

    if not custom_logo_dark_b64:
        # No custom dark logo in DB; preserve existing file if one is already present
        if os.path.exists(logo_dark_path):
            print(f"Preserving existing {logo_dark_filename}; no custom dark logo base64 value found in settings.")
    else:
        # Custom dark logo exists in settings, write/overwrite the file
        try:
            # Decode the current base64 string
            decoded = base64.b64decode(custom_logo_dark_b64)

            # Write the decoded data to the file, overwriting if it exists
            with open(logo_dark_path, 'wb') as f:
                f.write(decoded)
            print(f"Ensured {logo_dark_filename} exists and matches current settings.")

        except (base64.binascii.Error, TypeError, OSError) as ex:
            print(f"Failed to write/overwrite {logo_dark_filename}: {ex}")
        except Exception as ex:
            print(f"Unexpected error writing {logo_dark_filename}: {ex}")

def ensure_custom_favicon_file_exists(app, settings):
    """Materialize the stored favicon atomically, leaving identical files untouched."""
    custom_favicon_b64 = settings.get('custom_favicon_base64', '')
    if not custom_favicon_b64:
        return

    favicon_path = os.path.join(app.root_path, 'static', 'images', 'favicon.ico')
    temporary_path = None
    try:
        decoded = base64.b64decode(custom_favicon_b64, validate=True)
        with Image.open(BytesIO(decoded)) as image:
            if image.format != 'ICO':
                raise ValueError("Stored favicon is not an ICO image.")
            image.verify()

        try:
            with open(favicon_path, 'rb') as existing_file:
                if existing_file.read() == decoded:
                    return
        except FileNotFoundError:
            # A missing instance-local icon is expected; create it from the stored bytes below.
            pass

        images_dir = os.path.dirname(favicon_path)
        os.makedirs(images_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=images_dir, prefix='.favicon-', suffix='.ico', delete=False) as temporary_file:
            temporary_path = temporary_file.name
            temporary_file.write(decoded)
        os.replace(temporary_path, favicon_path)
        temporary_path = None
    except (ValueError, TypeError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        log_event(
            "[BRANDING] Could not synchronize the custom favicon file.",
            extra={"error_type": type(error).__name__},
            level=logging.ERROR,
        )
    finally:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except OSError as error:
                log_event(
                    "[BRANDING] Could not remove a temporary favicon file.",
                    extra={"error_type": type(error).__name__},
                    level=logging.ERROR,
                )

def initialize_clients(settings):
    """
    Initialize/re-initialize all your clients based on the provided settings.
    Store them in a global dictionary so they're accessible throughout the app.
    """
    with CLIENTS_LOCK:
        form_recognizer_endpoint = settings.get("azure_document_intelligence_endpoint")
        form_recognizer_key = settings.get("azure_document_intelligence_key")
        enable_document_intelligence_apim = settings.get("enable_document_intelligence_apim")
        azure_apim_document_intelligence_endpoint = settings.get("azure_apim_document_intelligence_endpoint")
        azure_apim_document_intelligence_subscription_key = settings.get("azure_apim_document_intelligence_subscription_key")

        azure_ai_search_endpoint = settings.get("azure_ai_search_endpoint")
        azure_ai_search_key = settings.get("azure_ai_search_key")
        enable_ai_search_apim = settings.get("enable_ai_search_apim")
        azure_apim_ai_search_endpoint = settings.get("azure_apim_ai_search_endpoint")
        azure_apim_ai_search_subscription_key = settings.get("azure_apim_ai_search_subscription_key")

        enable_enhanced_citations = settings.get("enable_enhanced_citations")

        try:
            if enable_document_intelligence_apim:
                document_intelligence_client = DocumentIntelligenceClient(
                    endpoint=azure_apim_document_intelligence_endpoint,
                    credential=AzureKeyCredential(azure_apim_document_intelligence_subscription_key)
                )
            else:
                if settings.get("azure_document_intelligence_authentication_type") == "managed_identity":
                    if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                        document_intelligence_client = DocumentIntelligenceClient(
                            endpoint=form_recognizer_endpoint,
                            credential=DefaultAzureCredential(),
                            credential_scopes=[cognitive_services_scope],
                            api_version="2024-11-30"
                        )
                    else:
                        document_intelligence_client = DocumentIntelligenceClient(
                            endpoint=form_recognizer_endpoint,
                            credential=DefaultAzureCredential()
                        )
                else:
                    document_intelligence_client = DocumentIntelligenceClient(
                        endpoint=form_recognizer_endpoint,
                        credential=AzureKeyCredential(form_recognizer_key)
                    )
            CLIENTS["document_intelligence_client"] = document_intelligence_client
        except Exception as e:
            print(f"Failed to initialize Document Intelligence client: {e}")

        try:
            if enable_ai_search_apim:
                search_client_user = SearchClient(
                    endpoint=azure_apim_ai_search_endpoint,
                    index_name="simplechat-user-index",
                    credential=AzureKeyCredential(azure_apim_ai_search_subscription_key)
                )
                search_client_group = SearchClient(
                    endpoint=azure_apim_ai_search_endpoint,
                    index_name="simplechat-group-index",
                    credential=AzureKeyCredential(azure_apim_ai_search_subscription_key)
                )
                search_client_public = SearchClient(
                    endpoint=azure_apim_ai_search_endpoint,
                    index_name="simplechat-public-index",
                    credential=AzureKeyCredential(azure_apim_ai_search_subscription_key)
                )
                search_client_case_conversations = SearchClient(
                    endpoint=azure_apim_ai_search_endpoint,
                    index_name="simplechat-case-conversations-index",
                    credential=AzureKeyCredential(azure_apim_ai_search_subscription_key)
                )
            else:
                if settings.get("azure_ai_search_authentication_type") == "managed_identity":
                    if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                        search_client_user = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-user-index",
                            credential=DefaultAzureCredential(),
                            audience=search_resource_manager
                        )
                        search_client_group = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-group-index",
                            credential=DefaultAzureCredential(),
                            audience=search_resource_manager
                        )
                        search_client_public = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-public-index",
                            credential=DefaultAzureCredential(),
                            audience=search_resource_manager
                        )
                        search_client_case_conversations = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-case-conversations-index",
                            credential=DefaultAzureCredential(),
                            audience=search_resource_manager
                        )
                    else:
                        search_client_user = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-user-index",
                            credential=DefaultAzureCredential()
                        )
                        search_client_group = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-group-index",
                            credential=DefaultAzureCredential()
                        )
                        search_client_public = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-public-index",
                            credential=DefaultAzureCredential()
                        )
                        search_client_case_conversations = SearchClient(
                            endpoint=azure_ai_search_endpoint,
                            index_name="simplechat-case-conversations-index",
                            credential=DefaultAzureCredential()
                        )
                else:
                    search_client_user = SearchClient(
                        endpoint=azure_ai_search_endpoint,
                        index_name="simplechat-user-index",
                        credential=AzureKeyCredential(azure_ai_search_key)
                    )
                    search_client_group = SearchClient(
                        endpoint=azure_ai_search_endpoint,
                        index_name="simplechat-group-index",
                        credential=AzureKeyCredential(azure_ai_search_key)
                    )
                    search_client_public = SearchClient(
                        endpoint=azure_ai_search_endpoint,
                        index_name="simplechat-public-index",
                        credential=AzureKeyCredential(azure_ai_search_key)
                    )
                    search_client_case_conversations = SearchClient(
                        endpoint=azure_ai_search_endpoint,
                        index_name="simplechat-case-conversations-index",
                        credential=AzureKeyCredential(azure_ai_search_key)
                    )
            CLIENTS["search_client_user"] = search_client_user
            CLIENTS["search_client_group"] = search_client_group
            CLIENTS["search_client_public"] = search_client_public
            CLIENTS["search_client_case_conversations"] = search_client_case_conversations
        except Exception as e:
            print(f"Failed to initialize Search clients: {e}")

        if settings.get("enable_content_safety"):
            safety_endpoint = settings.get("content_safety_endpoint", "")
            safety_key = settings.get("content_safety_key", "")
            enable_content_safety_apim = settings.get("enable_content_safety_apim")
            azure_apim_content_safety_endpoint = settings.get("azure_apim_content_safety_endpoint")
            azure_apim_content_safety_subscription_key = settings.get("azure_apim_content_safety_subscription_key")

            if safety_endpoint:
                try:
                    if enable_content_safety_apim:
                        content_safety_client = ContentSafetyClient(
                            endpoint=azure_apim_content_safety_endpoint,
                            credential=AzureKeyCredential(azure_apim_content_safety_subscription_key)
                        )
                    else:
                        if settings.get("content_safety_authentication_type") == "managed_identity":
                            if AZURE_ENVIRONMENT in ("usgovernment", "custom"):
                                content_safety_client = ContentSafetyClient(
                                    endpoint=safety_endpoint,
                                    credential=DefaultAzureCredential(),
                                    credential_scopes=[cognitive_services_scope]
                                )
                            else:
                                content_safety_client = ContentSafetyClient(
                                    endpoint=safety_endpoint,
                                    credential=DefaultAzureCredential()
                                )
                        else:
                            content_safety_client = ContentSafetyClient(
                                endpoint=safety_endpoint,
                                credential=AzureKeyCredential(safety_key)
                            )
                    CLIENTS["content_safety_client"] = content_safety_client
                except Exception as e:
                    print(f"Failed to initialize Content Safety client: {e}")
                    CLIENTS["content_safety_client"] = None
            else:
                print("Content Safety enabled, but endpoint/key not provided.")
        else:
            if "content_safety_client" in CLIENTS:
                del CLIENTS["content_safety_client"]


        _initialize_enhanced_citations_storage_client(settings, enable_enhanced_citations)
