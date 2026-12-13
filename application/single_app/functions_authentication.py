# functions_authentication.py

import base64
import json
import re
import time
from urllib.parse import unquote, urlparse

import jwt
from flask import has_request_context

from chat_link_contract import (
    CHAT_LINK_PENDING_MAX_AGE_SECONDS,
    CHAT_LINK_PENDING_SESSION_KEY,
    chat_link_reference_from_path,
    normalize_chat_link_reference,
)
from azure.identity import DefaultAzureCredential
import logging
from config import *
import requests
from datetime import datetime, timezone
from flask import jsonify, redirect, request, session, url_for
from functools import wraps
from msal import ConfidentialClientApplication, SerializableTokenCache
from functions_access_restriction import (
    ACCESS_RESTRICTED_ERROR,
    ACCESS_STATE_EXPIRED,
    ACCESS_STATE_RESTRICTED,
    access_restricted_page_path,
    access_restricted_sentence,
    describe_access_restriction,
    fallback_access_restriction,
    legacy_access_denied_reason,
    public_access_restriction,
)
from functions_appinsights import log_event
from functions_route_errors import log_route_exception
from functions_settings import *
from functions_debug import debug_print

# Names other modules take through `from functions_authentication import *`. Keep this list exact:
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "accesstoken_required",
    "admin_required",
    "admin_required_blueprint",
    "apply_blueprint_auth",
    "control_center_required",
    "create_group_role_required",
    "create_public_workspace_role_required",
    "feedback_admin_required",
    "file_upload_required",
    "get_current_user_id",
    "get_current_user_id_or_none",
    "get_current_user_info",
    "get_graph_authority",
    "get_graph_base_url",
    "get_graph_endpoint",
    "get_signed_in_account_display",
    "get_user_profile_image",
    "get_valid_access_token",
    "get_video_indexer_account_token",
    "login_required",
    "login_required_blueprint",
    "remember_pending_chat_link_path",
    "safety_violation_admin_required",
    "user_required",
    "user_required_blueprint",
]

# Default redirect path for OAuth consent flow (must match your Azure AD app registration)
REDIRECT_PATH = getattr(globals(), 'REDIRECT_PATH', '/getAToken')
REQUESTED_SCOPES_SESSION_KEY = "requested_oauth_scopes"
#REDIRECT_PATH = getattr(globals(), 'REDIRECT_PATH', '/.auth/login/aad/callback')


def remember_pending_chat_link_path(path, *, now=None):
    """Keep one valid chat-link path through the server-side login flow."""
    reference = chat_link_reference_from_path(path)
    if not reference:
        return None
    session[CHAT_LINK_PENDING_SESSION_KEY] = {
        "reference": reference,
        "created_at": int(time.time() if now is None else now),
    }
    session.modified = True
    return reference


def consume_pending_chat_link_reference(*, now=None):
    """Consume an unexpired pending reference after successful authentication."""
    value = session.pop(CHAT_LINK_PENDING_SESSION_KEY, None)
    session.modified = True
    if not isinstance(value, dict):
        return None
    reference = normalize_chat_link_reference(value.get("reference"))
    try:
        created_at = int(value.get("created_at"))
    except (TypeError, ValueError):
        return None
    current = int(time.time() if now is None else now)
    if (
        not reference
        or created_at > current
        or current - created_at > CHAT_LINK_PENDING_MAX_AGE_SECONDS
    ):
        return None
    return reference


def apply_blueprint_auth(*decorators):
    """Return a Blueprint before_request guard composed from existing auth decorators."""
    decorator_names = tuple(
        decorator if isinstance(decorator, str) else getattr(decorator, '__name__', str(decorator))
        for decorator in decorators
    )

    def guard():
        def authorized_request():
            return None

        protected_request = authorized_request
        resolved_decorators = [
            globals()[decorator] if isinstance(decorator, str) else decorator
            for decorator in decorators
        ]
        for decorator in reversed(resolved_decorators):
            protected_request = decorator(protected_request)

        return protected_request()

    guard._simplechat_auth_policy = decorator_names
    return guard


def login_required_blueprint():
    """Return a Blueprint before_request guard that requires an authenticated session."""
    return apply_blueprint_auth('login_required')


def user_required_blueprint():
    """Return a Blueprint before_request guard that requires authenticated User/Admin access."""
    return apply_blueprint_auth('login_required', 'user_required')


def admin_required_blueprint():
    """Return a Blueprint before_request guard that requires authenticated Admin access."""
    return apply_blueprint_auth('login_required', 'admin_required')


def external_api_required_blueprint():
    """Return a Blueprint before_request guard that requires an ExternalApi bearer token."""
    return apply_blueprint_auth('accesstoken_required')

def build_front_door_urls(front_door_url):
    """
    Build home and login redirect URLs from a Front Door base URL.
    
    Args:
        front_door_url (str): The base Front Door URL (e.g., https://myapp.azurefd.net)
    
    Returns:
        tuple: (home_url, login_redirect_url)
    """
    if not front_door_url:
        return None, None
    
    # Remove trailing slash if present
    base_url = front_door_url.rstrip('/')
    
    # Build the URLs
    home_url = base_url
    login_redirect_url = f"{base_url}/getAToken"
    
    return home_url, login_redirect_url

def _load_cache():
    """Loads the MSAL token cache from the Flask session."""
    cache = SerializableTokenCache()
    if session.get("token_cache"):
        try:
            cache.deserialize(session["token_cache"])
        except Exception as e:
            # Handle potential corruption or format issues gracefully
            debug_print(f"Warning: Could not deserialize token cache: {e}. Starting fresh.")
            session.pop("token_cache", None) # Clear corrupted cache
    return cache

def _save_cache(cache):
    """Saves the MSAL token cache back into the Flask session if it has changed."""
    if cache.has_state_changed:
        try:
            session["token_cache"] = cache.serialize()
        except Exception as e:
            debug_print(f"Error: Could not serialize token cache: {e}")
            # Decide how to handle this, maybe clear cache or log extensively
            # session.pop("token_cache", None) # Option: Clear on serialization failure

def _build_msal_app(cache=None, authority_override=None, *, timeout=None):
    """Builds the MSAL ConfidentialClientApplication, optionally initializing with a cache."""
    authority = authority_override or AUTHORITY
    options = {} if timeout is None else {'timeout': timeout}
    return ConfidentialClientApplication(
        CLIENT_ID,
        authority=authority,
        client_credential=CLIENT_SECRET,
        token_cache=cache,
        **options,
    )


def _normalize_scopes(scopes=None):
    """Return a de-duplicated scope list while preserving the original order."""
    normalized_scopes = []
    for scope in scopes or SCOPE:
        if isinstance(scope, str) and scope and scope not in normalized_scopes:
            normalized_scopes.append(scope)
    return normalized_scopes or list(SCOPE)


def set_requested_oauth_scopes(scopes=None):
    """Persist the scopes required for the next interactive OAuth callback."""
    session[REQUESTED_SCOPES_SESSION_KEY] = _normalize_scopes(scopes)


def get_requested_oauth_scopes(clear_after_read=False):
    """Return the currently requested OAuth scopes, optionally clearing them."""
    stored_scopes = _normalize_scopes(session.get(REQUESTED_SCOPES_SESSION_KEY))
    if clear_after_read:
        session.pop(REQUESTED_SCOPES_SESSION_KEY, None)
    return stored_scopes


def clear_requested_oauth_scopes():
    """Clear any interactive OAuth scope request state from the session."""
    session.pop(REQUESTED_SCOPES_SESSION_KEY, None)


def _build_redirect_url(host_url):
    """Build the absolute redirect URL used for interactive OAuth flows."""
    normalized_host_url = host_url.rstrip('/')
    if not (
        normalized_host_url.startswith('http://localhost')
        or normalized_host_url.startswith('http://127.0.0.1')
    ):
        if not normalized_host_url.startswith('https://'):
            normalized_host_url = 'https://' + normalized_host_url.split('://', 1)[-1]
    return normalized_host_url + REDIRECT_PATH


def _build_plugin_auth_response(
    msal_app,
    user_info,
    scopes,
    error,
    message,
    error_code=None,
    error_description=None,
    prompt=None,
):
    """Create a structured interactive authentication response for plugin callers."""
    required_scopes = _normalize_scopes(scopes)
    set_requested_oauth_scopes(required_scopes)

    redirect_url = _build_redirect_url(request.host_url)
    debug_print(f"[AUTH] Redirect URL for {user_info.get('oid')}: {redirect_url}")
    consent_url = get_consent_url(
        msal_app=msal_app,
        scopes=required_scopes,
        redirect_uri=redirect_url,
        prompt=prompt,
    )
    debug_print(f"[AUTH] Interactive auth URL generated for scopes {required_scopes}")

    return {
        "error": error,
        "message": message,
        "consent_url": consent_url,
        "auth_url": consent_url,
        "scopes": required_scopes,
        "error_code": error_code,
        "error_description": error_description,
    }


# Helper: Generate a consent URL for user to grant permissions
def get_consent_url(msal_app=None, scopes=None, redirect_uri=None, state=None, prompt=None):
    msal_app = _build_msal_app() if msal_app is None else msal_app
    required_scopes = _normalize_scopes(scopes)
    # Use a default redirect URI if not provided
    redirect_uri = redirect_uri or REDIRECT_PATH
    auth_request_kwargs = {
        "redirect_uri": redirect_uri,
        "state": state,
    }
    if prompt:
        auth_request_kwargs["prompt"] = prompt
    auth_url = msal_app.get_authorization_request_url(required_scopes, **auth_request_kwargs)
    return auth_url

def get_valid_access_token(scopes=None):
    """
    Gets a valid access token for the current user.
    Tries MSAL cache first, then uses refresh token if needed.
    Returns the access token string or None if refresh failed or user not logged in.
    """
    if "user" not in session:
        debug_print("get_valid_access_token: No user in session.")
        return None # User not logged in

    required_scopes = _normalize_scopes(scopes) # Use default SCOPE if none provided

    msal_app = _build_msal_app(cache=_load_cache(), authority_override=get_graph_authority())
    user_info = session.get("user", {})
    # MSAL uses home_account_id which combines oid and tid
    # Construct it carefully based on your id_token_claims structure
    # Assuming 'oid' is the user's object ID and 'tid' is the tenant ID in claims
    home_account_id = f"{user_info.get('oid')}.{user_info.get('tid')}"

    accounts = msal_app.get_accounts(username=user_info.get('preferred_username')) # Or use home_account_id if available reliably
    account = None
    if accounts:
        # Find the correct account if multiple exist (usually only one for web apps)
        # Prioritize matching home_account_id if available
        for acc in accounts:
            if acc.get('home_account_id') == home_account_id:
                 account = acc
                 break
        if not account:
             account = accounts[0] # Fallback to first account if no perfect match
             debug_print(f"Warning: Using first account found ({account.get('username')}) as home_account_id match failed.")

    if account:
        # Try to get token silently (checks cache, then uses refresh token)
        result = msal_app.acquire_token_silent(required_scopes, account=account)
        _save_cache(msal_app.token_cache) # Save cache state AFTER attempt

        debug_print(f"User account name: {account.get('username')}")
        debug_print(f"All roles assigned to user: {user_info.get('roles')}")

        if result and "access_token" in result:
            # Optional: Check expiry if you want fine-grained control, but MSAL usually handles it
            # expires_in = result.get('expires_in', 0)
            # if expires_in > 60: # Check if token is valid for at least 60 seconds
            #     debug_print("get_valid_access_token: Token acquired silently.")
            #     return result['access_token']
            # else:
            #     debug_print("get_valid_access_token: Silent token expired or about to expire.")
            #     # MSAL should have refreshed, but if not, fall through
            debug_print(f"get_valid_access_token: Token acquired silently for scopes: {required_scopes}")
            return result['access_token']
        else:
            # acquire_token_silent failed (e.g., refresh token expired, needs interaction)
            debug_print("get_valid_access_token: acquire_token_silent failed. Needs re-authentication.")
            # Log the specific error if available in result
            if result and ('error' in result or 'error_description' in result):
                debug_print(f"MSAL Error: {result.get('error')}, Description: {result.get('error_description')}")
            # Optionally clear session or specific keys if refresh consistently fails
            # session.pop("token_cache", None)
            # session.pop("user", None)
            return None # Indicate failure to get a valid token

    else:
        debug_print("get_valid_access_token: No matching account found in MSAL cache.")
        # This might happen if the cache was cleared or the user logged in differently
        return None # Cannot acquire token without an account context

def get_valid_access_token_for_plugins(scopes=None):
    """
    Gets a valid access token for the current user.
    Tries MSAL cache first, then uses refresh token if needed.
    Returns the access token string or None if refresh failed or user not logged in.
    """
    if "user" not in session:
        debug_print("get_valid_access_token: No user in session.")
        return {
            "error": "not_logged_in",
            "message": "User is not logged in.",
            "error_code": None,
            "error_description": "No user in session."
        }

    required_scopes = _normalize_scopes(scopes) # Use default SCOPE if none provided

    msal_app = _build_msal_app(cache=_load_cache(), authority_override=get_graph_authority())
    user_info = session.get("user", {})
    # MSAL uses home_account_id which combines oid and tid
    # Construct it carefully based on your id_token_claims structure
    # Assuming 'oid' is the user's object ID and 'tid' is the tenant ID in claims
    home_account_id = f"{user_info.get('oid')}.{user_info.get('tid')}"

    accounts = msal_app.get_accounts(username=user_info.get('preferred_username')) # Or use home_account_id if available reliably
    account = None
    if accounts:
        # Find the correct account if multiple exist (usually only one for web apps)
        # Prioritize matching home_account_id if available
        for acc in accounts:
            if acc.get('home_account_id') == home_account_id:
                 account = acc
                 break
        if not account:
             account = accounts[0] # Fallback to first account if no perfect match
             debug_print(f"Warning: Using first account found ({account.get('username')}) as home_account_id match failed.")

    if not account:
        debug_print("get_valid_access_token: No matching account found in MSAL cache.")
        return {
            "error": "no_account",
            "message": "No matching account found in MSAL cache.",
            "error_code": None,
            "error_description": "No account context."
        }

    result = msal_app.acquire_token_silent_with_error(required_scopes, account=account) # Ensure we handle errors properly
    _save_cache(msal_app.token_cache)

    if result and "access_token" in result:
        debug_print(f"get_valid_access_token: Token acquired silently for scopes: {required_scopes}")
        clear_requested_oauth_scopes()
        return {"access_token": result['access_token']}

    # If we reach here, it means silent acquisition failed
    debug_print("[AUTH] acquire_token_silent_with_error failed. Evaluating interactive auth requirements.")
    if result is None:
        debug_print("[AUTH] Silent token lookup returned no result. Interactive sign-in is required.")
        return _build_plugin_auth_response(
            msal_app,
            user_info,
            required_scopes,
            error="interactive_auth_required",
            message=(
                "Interactive sign-in is required to access Microsoft 365. "
                "If the permission is already granted, the auth flow should complete without prompting for consent."
            ),
            error_description="No token result; interactive authentication required.",
        )

    error_code = result.get('error') if result else None
    error_desc = result.get('error_description') if result else None
    debug_print(f"[AUTH] MSAL Error: {error_code}, Description: {error_desc}")

    if error_code == "invalid_grant" and error_desc and ("AADSTS65001" in error_desc or "consent_required" in error_desc):
        debug_print("[AUTH] Entra explicitly reported missing consent for the requested scopes.")
        return _build_plugin_auth_response(
            msal_app,
            user_info,
            required_scopes,
            error="consent_required",
            message="User consent is required to access Microsoft 365 resources like Outlook email, Calendar, OneDrive, or SharePoint.",
            error_code=error_code,
            error_description=error_desc,
            prompt="consent",
        )
    if error_code in {"interaction_required", "login_required"}:
        debug_print("[AUTH] Entra requested an interactive sign-in without requiring new consent.")
        return _build_plugin_auth_response(
            msal_app,
            user_info,
            required_scopes,
            error="interactive_auth_required",
            message=(
                "Interactive sign-in is required to refresh this Microsoft 365 session. "
                "If permissions are already granted, the auth flow should complete without another consent prompt."
            ),
            error_code=error_code,
            error_description=error_desc,
        )
    else:
        return {
            "error": "token_acquisition_failed",
            "message": "Failed to acquire access token.",
            "error_code": error_code,
            "error_description": error_desc
        }
    
def get_video_indexer_account_token(settings, video_id=None):
    """
    Get Video Indexer access token using managed identity authentication.
    
    This function authenticates with Azure Video Indexer using the App Service's
    managed identity. The managed identity must have Contributor role on the
    Video Indexer resource.
    
    Authentication flow:
    1. Acquire ARM access token using DefaultAzureCredential (managed identity)
    2. Call ARM generateAccessToken API to get Video Indexer access token
    3. Use Video Indexer access token for all API operations
    """
    from functions_debug import debug_print
    
    debug_print(f"[VIDEO_INDEXER_AUTH] Starting token acquisition using managed identity for video_id: {video_id}")
    debug_print(f"[VIDEO_INDEXER_AUTH] Azure environment: {AZURE_ENVIRONMENT}")
    
    return get_video_indexer_managed_identity_token(settings, video_id)

def get_video_indexer_managed_identity_token(settings, video_id=None):
    """
    For ARM-based VideoIndexer accounts using managed identity:
    1) Acquire an ARM token with DefaultAzureCredential
    2) POST to the ARM generateAccessToken endpoint
    3) Return the account-level accessToken
    """
    from functions_debug import debug_print
    
    debug_print(f"[VIDEO_INDEXER_AUTH] Starting token acquisition for video_id: {video_id}")
    debug_print(f"[VIDEO_INDEXER_AUTH] Azure environment: {AZURE_ENVIRONMENT}")
    debug_print(f"[VIDEO_INDEXER_AUTH] Using managed identity authentication")
    
    # 1) ARM token
    if AZURE_ENVIRONMENT == "usgovernment":
        arm_scope = "https://management.usgovcloudapi.net/.default"
    elif AZURE_ENVIRONMENT == "custom":
        arm_scope = f"{CUSTOM_RESOURCE_MANAGER_URL_VALUE}/.default"
    else:
        arm_scope = "https://management.azure.com/.default"
    
    debug_print(f"[VIDEO_INDEXER_AUTH] Using ARM scope: {arm_scope}")
    
    try:
        credential = DefaultAzureCredential()
        debug_print(f"[VIDEO_INDEXER_AUTH] DefaultAzureCredential initialized successfully")
        arm_token = credential.get_token(arm_scope).token
        debug_print(f"[VIDEO_INDEXER_AUTH] ARM token acquired successfully (length: {len(arm_token) if arm_token else 0})")
        debug_print("[VIDEO] ARM token acquired", flush=True)
    except Exception as e:
        debug_print(f"[VIDEO_INDEXER_AUTH] ERROR acquiring ARM token: {str(e)}")
        raise

    # 2) Call the generateAccessToken API
    rg       = settings["video_indexer_resource_group"]
    sub      = settings["video_indexer_subscription_id"]
    acct     = settings["video_indexer_account_name"]
    api_ver  = settings.get("video_indexer_arm_api_version", DEFAULT_VIDEO_INDEXER_ARM_API_VERSION)
    
    debug_print(f"[VIDEO_INDEXER_AUTH] Settings extracted - Subscription: {sub}, Resource Group: {rg}, Account: {acct}, API Version: {api_ver}")
    
    if AZURE_ENVIRONMENT == "usgovernment":
        url = (
        f"https://management.usgovcloudapi.net/subscriptions/{sub}"
        f"/resourceGroups/{rg}"
        f"/providers/Microsoft.VideoIndexer/accounts/{acct}"
        f"/generateAccessToken?api-version={api_ver}"
        )
    elif AZURE_ENVIRONMENT == "custom":
        url = (
        f"{CUSTOM_RESOURCE_MANAGER_URL_VALUE}/subscriptions/{sub}"
        f"/resourceGroups/{rg}"
        f"/providers/Microsoft.VideoIndexer/accounts/{acct}"
        f"/generateAccessToken?api-version={api_ver}"
        )
    else:
        url = (
        f"https://management.azure.com/subscriptions/{sub}"
        f"/resourceGroups/{rg}"
        f"/providers/Microsoft.VideoIndexer/accounts/{acct}"
        f"/generateAccessToken?api-version={api_ver}"
        )

    debug_print(f"[VIDEO_INDEXER_AUTH] ARM API URL: {url}")

    body = {
        "permissionType": "Contributor",
        "scope": "Account"
    }
    if video_id:
        body["videoId"] = video_id

    debug_print(f"[VIDEO_INDEXER_AUTH] Request body: {body}")

    try:
        resp = requests.post(
            url,
            json=body,
            headers={"Authorization": f"Bearer {arm_token}"}
        )
        debug_print(f"[VIDEO_INDEXER_AUTH] ARM API response status: {resp.status_code}")
        
        if resp.status_code != 200:
            debug_print(f"[VIDEO_INDEXER_AUTH] ARM API response text: {resp.text}")
            
        resp.raise_for_status()
        response_data = resp.json()
        debug_print(f"[VIDEO_INDEXER_AUTH] ARM API response keys: {list(response_data.keys())}")
        
        ai = response_data.get("accessToken")
        if not ai:
            debug_print(f"[VIDEO_INDEXER_AUTH] ERROR: No accessToken in response: {response_data}")
            raise ValueError("No accessToken found in ARM API response")
            
        debug_print(f"[VIDEO_INDEXER_AUTH] Account token acquired successfully (length: {len(ai)})")
        debug_print(f"[VIDEO] Account token acquired (len={len(ai)})", flush=True)
        return ai
    except requests.exceptions.RequestException as e:
        debug_print(f"[VIDEO_INDEXER_AUTH] ERROR in ARM API request: {str(e)}")
        if hasattr(e, 'response') and e.response is not None:
            debug_print(f"[VIDEO_INDEXER_AUTH] Error response status: {e.response.status_code}")
            debug_print(f"[VIDEO_INDEXER_AUTH] Error response text: {e.response.text}")
        raise
    except Exception as e:
        debug_print(f"[VIDEO_INDEXER_AUTH] Unexpected error: {str(e)}")
        raise


JWKS_CACHE = {}

def get_microsoft_entra_jwks():
    """Fetches the JWKS from Microsoft Entra's OIDC metadata endpoint."""
    # Microsoft Entra OpenID Connect discovery endpoint
    global JWKS_CACHE
    global OIDC_METADATA_URL

    if not JWKS_CACHE:
        try:
            # Fetch OIDC configuration
            oidc_config = requests.get(OIDC_METADATA_URL).json()
            jwks_uri = oidc_config["jwks_uri"]

            # Fetch JWKS
            jwks_response = requests.get(jwks_uri).json()
            JWKS_CACHE = {key['kid']: key for key in jwks_response['keys']}
        except requests.exceptions.RequestException as e:
            debug_print(f"Error fetching JWKS: {e}")
            return None
    return JWKS_CACHE

def validate_bearer_token(token):
    """Validates a Microsoft Entra bearer token."""
    global CLIENT_ID, TENANT_ID, AUTHORITY
    try:
        jwks = get_microsoft_entra_jwks()
        if not jwks:
            return False, "Failed to retrieve signing keys."

        # Decode header to get 'kid' (key ID)
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")

        if not kid or kid not in jwks:
            return False, "Invalid or missing key ID."

        key_data = jwks[kid]

        # Construct public key from JWK
        public_key = jwt.algorithms.RSAAlgorithm.from_jwk(key_data)

        # Validate the token
        decoded_token = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],  # Microsoft Entra typically uses RS256
            audience=f"api://{CLIENT_ID}",
            issuer=f"https://sts.windows.net/{TENANT_ID}/", # Example for common tenant or specific tenant ID
            #issuer=AUTHORITY, # Example for common tenant or specific tenant ID
            options={
                "verify_exp": True,
                "verify_nbf": True,
                "verify_iss": True,
                "verify_aud": True, # TODO: THIS NEEDS TO BE FIXED TO VERIFY AUDIENCE.
            }
        )
        return True, decoded_token
    except jwt.exceptions.ExpiredSignatureError:
        return False, "Token has expired."
    except jwt.exceptions.InvalidAudienceError:
        return False, "Invalid audience."
    except jwt.exceptions.InvalidIssuerError:
        return False, "Invalid issuer."
    except jwt.exceptions.InvalidTokenError as e:
        return False, f"Invalid token: {e}"
    except Exception as e:
        log_route_exception('validate_bearer_token', e)
        return False, "An unexpected error occurred during token validation."

def _extract_easy_auth_claims():
    """Extract claims injected by App Service Authentication after token validation."""
    encoded_principal = request.headers.get('X-MS-CLIENT-PRINCIPAL')
    if not encoded_principal:
        return None

    try:
        principal = json.loads(base64.b64decode(encoded_principal).decode('utf-8'))
    except (ValueError, TypeError, json.JSONDecodeError) as ex:
        log_event(
            "[CI_AUTH] Failed to parse App Service Authentication principal header.",
            extra={"error": str(ex)},
            debug_only=True,
            category="CIAuth",
        )
        return None

    data = {}
    roles = []
    for claim in principal.get('claims', []):
        claim_type = claim.get('typ') or claim.get('type')
        claim_value = claim.get('val') or claim.get('value')
        if not claim_type or claim_value is None:
            continue

        normalized_claim_type = claim_type.rsplit('/', 1)[-1]
        if normalized_claim_type in {'role', 'roles'}:
            roles.append(claim_value)
        elif normalized_claim_type in {'appid', 'azp', 'oid', 'sub', 'tid', 'name', 'aud', 'iss'}:
            data[normalized_claim_type] = claim_value
        elif claim_type.endswith('/objectidentifier'):
            data['oid'] = claim_value
        elif claim_type.endswith('/tenantid'):
            data['tid'] = claim_value

    if roles:
        data['roles'] = roles
    data.setdefault('name', principal.get('userDetails'))
    data.setdefault('oid', request.headers.get('X-MS-CLIENT-PRINCIPAL-ID'))
    return data

def create_ci_bearer_session():
    """Create a Flask session from a validated CI app-only bearer token."""
    if not ENABLE_CI_BEARER_SESSION_AUTH:
        log_event(
            "[CI_AUTH] CI bearer session auth requested while disabled.",
            debug_only=True,
            category="CIAuth",
        )
        return jsonify({"error": "disabled", "message": "CI bearer session authentication is disabled."}), 404

    auth_header = request.headers.get('Authorization')
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1]
        is_valid, data = validate_bearer_token(token)
        if not is_valid:
            log_event(
                "[CI_AUTH] CI bearer session token validation failed.",
                extra={"reason": data},
                debug_only=True,
                category="CIAuth",
            )
            return jsonify({"error": "unauthorized", "message": "Bearer token is invalid."}), 401
    else:
        data = _extract_easy_auth_claims()
        if not data:
            return jsonify({"error": "unauthorized", "message": "Bearer token is required."}), 401

    roles = data.get("roles") if isinstance(data, dict) else None
    required_role = CI_BEARER_SESSION_REQUIRED_ROLE or "Admin"
    if not roles or required_role not in roles:
        return jsonify({"error": "forbidden", "message": f"{required_role} app role is required."}), 403

    caller_app_id = (data.get("appid") or data.get("azp") or "").lower()
    if CI_BEARER_SESSION_ALLOWED_APP_IDS and caller_app_id not in CI_BEARER_SESSION_ALLOWED_APP_IDS:
        log_event(
            "[CI_AUTH] CI bearer session caller app id was not allowed.",
            extra={"caller_app_id": caller_app_id},
            debug_only=True,
            category="CIAuth",
        )
        return jsonify({"error": "forbidden", "message": "Caller application is not allowed."}), 403

    session_user = dict(data)
    session_user.setdefault("name", data.get("name") or data.get("appidacr") or "SimpleChat CI")
    session_user.setdefault("preferred_username", f"ci:{caller_app_id or 'unknown'}")
    session_user.setdefault("oid", data.get("oid") or data.get("sub") or caller_app_id)
    session_user["roles"] = roles
    session_user["ci_bearer_session"] = True

    session["user"] = session_user
    session["last_activity_epoch"] = int(time.time())

    log_event(
        "[CI_AUTH] CI bearer session established.",
        extra={"caller_app_id": caller_app_id, "required_role": required_role},
        debug_only=True,
        category="CIAuth",
    )
    return jsonify({"authenticated": True, "roles": roles}), 200

def accesstoken_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):

        debug_print("accesstoken_required")

        auth_header = request.headers.get('Authorization')
        if not auth_header:
            return jsonify({"message": "Authorization header missing"}), 401

        if not auth_header.startswith("Bearer "):
            return jsonify({"message": "Invalid Authorization header format"}), 401

        token = auth_header.split(" ")[1]
        is_valid, data = validate_bearer_token(token)

        if not is_valid:
            return jsonify({"message": data}), 401

        # Check for "ExternalApi" role in the token claims
        roles = data.get("roles") if isinstance(data, dict) else None
        if not roles or "ExternalApi" not in roles:
            return jsonify({"message": "Forbidden: ExternalApi role required"}), 403

        debug_print("User is valid")

        # You can now access claims from `data`, e.g., data['sub'], data['name'], data['roles']
        #kwargs['user_claims'] = data # Pass claims to the decorated function # NOT NEEDED FOR NOW
        return f(*args, **kwargs)
    return decorated_function

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user" not in session:
            is_api_request = (
                request.accept_mimetypes.accept_json and
                not request.accept_mimetypes.accept_html
            ) or request.path.startswith('/api/')

            if is_api_request:
                debug_print(f"API request to {request.path} blocked (401 Unauthorized). No valid session.")
                return jsonify({"error": "Unauthorized", "message": "Authentication required"}), 401
            else:
                remember_pending_chat_link_path(request.path)
                debug_print(f"Browser request to {request.path} redirected ta login. No valid session.")
                # Get settings from database, with environment variable fallback
                from functions_settings import get_settings
                settings = get_settings()
                
                # Only use Front Door redirect URLs if Front Door is enabled
                if settings.get('enable_front_door', False):
                    front_door_url = settings.get('front_door_url')
                    if front_door_url:
                        home_url, login_redirect_url = build_front_door_urls(front_door_url)
                        return redirect(login_redirect_url)
                    elif LOGIN_REDIRECT_URL:
                        # Fall back to environment variable if Front Door is enabled but no URL is set
                        return redirect(LOGIN_REDIRECT_URL)
                
                return redirect(url_for('frontend_authentication.login'))

        return f(*args, **kwargs)
    return decorated_function

def _read_user_access_restriction(user_id):
    """Return ``(restriction, reason)`` for the user's stored access setting.

    ``restriction`` is None when access is allowed. A suspension whose restore time has
    passed is restored here, which also clears its notice. Raises when the settings can't
    be read; callers allow access then, so a storage fault never locks a user out.
    """
    # Imported at call time, as the access check always has been, so the check uses the
    # settings functions functions_settings holds when it runs.
    from functions_settings import get_user_settings, update_user_settings

    user_settings = get_user_settings(user_id) or {}
    stored_settings = user_settings.get('settings') if isinstance(user_settings, dict) else None
    access_settings = stored_settings.get('access') if isinstance(stored_settings, dict) else None

    state, restriction = describe_access_restriction(access_settings)
    if state == ACCESS_STATE_EXPIRED:
        update_user_settings(user_id, {
            'access': {
                'status': 'allow',
                'datetime_to_allow': None
            }
        })
        return None, None
    if state != ACCESS_STATE_RESTRICTED:
        return None, None
    return restriction, legacy_access_denied_reason(access_settings, restriction)


def get_user_access_restriction(user_id):
    """Return the user's current access restriction, or None when access is allowed.

    The restriction holds ``kind`` ('suspended' or 'blocked'), ``until`` (ISO 8601 UTC,
    suspensions only), ``title``, ``message`` and ``reference_id`` -- the user's own data
    only. Like ``check_user_access_status``, an expired suspension is restored and a failure
    to read the settings allows access.
    """
    if not user_id:
        return None
    try:
        restriction, _reason = _read_user_access_restriction(user_id)
    except Exception as e:
        log_event(
            "[ACCESS_RESTRICTION] Access restriction could not be read; access allowed.",
            extra={"user_id": user_id, "error_type": type(e).__name__},
            level=logging.WARNING,
        )
        return None
    return restriction


def check_user_access_status(user_id):
    """
    Check if user access is currently allowed based on Control Center settings.
    Returns (is_allowed: bool, reason: str)
    """
    try:
        restriction, reason = _read_user_access_restriction(user_id)
    except Exception as e:
        debug_print(f"Error checking user access status: {e}")
        return True, None  # Default to allow on error to prevent lockouts

    if restriction is None:
        return True, None
    return False, reason


def _is_api_request():
    return (
        request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html
    ) or request.path.startswith('/api/')


def access_restricted_response(user_id, reason=None):
    """Answer a request from a user whose access is restricted.

    API calls get a 403 that says why, with the caller's own restriction. Page requests
    are sent to the Access restricted page of the interface they came from, which is
    served to restricted users so they can read the notice and sign out.
    """
    restriction = get_user_access_restriction(user_id) or fallback_access_restriction(reason)
    restricted_url = access_restricted_page_path(request.path)
    if _is_api_request():
        return jsonify({
            "error": ACCESS_RESTRICTED_ERROR,
            "message": access_restricted_sentence(restriction),
            "restriction": public_access_restriction(restriction),
            "restricted_url": restricted_url,
        }), 403
    return redirect(restricted_url)


def user_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        if 'roles' not in user or ('User' not in user['roles'] and 'Admin' not in user['roles']):
             if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html or request.path.startswith('/api/'):
                  return jsonify({"error": "Forbidden", "message": "Insufficient permissions (User/Admin role required)"}), 403
             else:
                  return "Forbidden", 403
        
        # Check access control restrictions (admins bypass access control)
        if 'Admin' not in user.get('roles', []):
            user_id = user.get('oid') or user.get('sub')
            if user_id:
                is_allowed, reason = check_user_access_status(user_id)
                if not is_allowed:
                    return access_restricted_response(user_id, reason)
        
        return f(*args, **kwargs)
    return decorated_function

def file_upload_required(f):
    """
    Decorator to check if user is allowed to upload files to their personal workspace.
    Should be used in addition to @login_required and @user_required.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        
        # Admins bypass file upload restrictions
        if 'Admin' in user.get('roles', []):
            return f(*args, **kwargs)
        
        user_id = user.get('oid') or user.get('sub')
        if user_id:
            try:
                from functions_settings import get_user_settings
                user_settings = get_user_settings(user_id)
                
                file_upload_settings = user_settings.get('settings', {}).get('file_uploads', {})
                status = file_upload_settings.get('status', 'allow')
                
                if status == 'deny':
                    datetime_to_allow = file_upload_settings.get('datetime_to_allow')
                    if datetime_to_allow:
                        try:
                            # Check if time-based restriction has expired
                            allow_time = datetime.fromisoformat(datetime_to_allow.replace('Z', '+00:00'))
                            current_time = datetime.now(timezone.utc)
                            
                            if current_time >= allow_time:
                                # Time-based restriction has expired, automatically restore access
                                from functions_settings import update_user_settings
                                update_user_settings(user_id, {
                                    'file_uploads': {
                                        'status': 'allow',
                                        'datetime_to_allow': None
                                    }
                                })
                                return f(*args, **kwargs)  # Allow the upload
                            else:
                                reason = f"File uploads to personal workspace are disabled until {datetime_to_allow}"
                                if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html or request.path.startswith('/api/'):
                                    return jsonify({"error": "File Upload Denied", "message": reason}), 403
                                else:
                                    return f"File Upload Denied: {reason}", 403
                        except ValueError:
                            # Invalid datetime format, treat as permanent deny
                            reason = "File uploads to personal workspace are disabled by administrator"
                            if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html or request.path.startswith('/api/'):
                                return jsonify({"error": "File Upload Denied", "message": reason}), 403
                            else:
                                return f"File Upload Denied: {reason}", 403
                    else:
                        # Permanent deny
                        reason = "File uploads to personal workspace are disabled by administrator"
                        if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html or request.path.startswith('/api/'):
                            return jsonify({"error": "File Upload Denied", "message": reason}), 403
                        else:
                            return f"File Upload Denied: {reason}", 403
            except Exception as e:
                debug_print(f"Error checking file upload permissions: {e}")
                # Default to allow on error to prevent breaking functionality
        
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        if 'roles' not in user or 'Admin' not in user['roles']:
             if request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html or request.path.startswith('/api/'):
                  return jsonify({"error": "Forbidden", "message": "Insufficient permissions (Admin role required)"}), 403
             else:
                  return "Forbidden", 403
        return f(*args, **kwargs)
    return decorated_function

def feedback_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        settings = get_settings()
        require_member_of_feedback_admin = settings.get("require_member_of_feedback_admin", False)

        has_feedback_admin_role = 'roles' in user and 'FeedbackAdmin' in user['roles']
        has_admin_role = 'roles' in user and 'Admin' in user['roles']
        
        # If requirement is enabled, only FeedbackAdmin role grants access
        if require_member_of_feedback_admin:
            if has_feedback_admin_role:
                return f(*args, **kwargs)
            else:
                is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
                if is_api_request:
                    return jsonify({"error": "Forbidden", "message": "Insufficient permissions (FeedbackAdmin role required)"}), 403
                else:
                    return "Forbidden: FeedbackAdmin role required", 403
        
        # If requirement is not enabled, only regular admins can access
        if has_admin_role:
            return f(*args, **kwargs)
        
        # No access if neither condition is met
        is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
        if is_api_request:
            return jsonify({"error": "Forbidden", "message": "Insufficient permissions"}), 403
        else:
            return "Forbidden", 403
    return decorated_function
    
def safety_violation_admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        settings = get_settings()
        require_member_of_safety_violation_admin = settings.get("require_member_of_safety_violation_admin", False)

        has_safety_admin_role = 'roles' in user and 'SafetyViolationAdmin' in user['roles']
        has_admin_role = 'roles' in user and 'Admin' in user['roles']
        
        # If requirement is enabled, only SafetyViolationAdmin role grants access
        if require_member_of_safety_violation_admin:
            if has_safety_admin_role:
                return f(*args, **kwargs)
            else:
                is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
                if is_api_request:
                    return jsonify({"error": "Forbidden", "message": "Insufficient permissions (SafetyViolationAdmin role required)"}), 403
                else:
                    return "Forbidden: SafetyViolationAdmin role required", 403
        
        # If requirement is not enabled, only regular admins can access
        if has_admin_role:
            return f(*args, **kwargs)
        
        # No access if neither condition is met
        is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
        if is_api_request:
            return jsonify({"error": "Forbidden", "message": "Insufficient permissions"}), 403
        else:
            return "Forbidden", 403
    return decorated_function

def get_control_center_capabilities(user=None, settings=None):
    """Return the Control Center permissions implied by the user's roles and settings."""
    user = session.get('user', {}) if user is None else user
    settings = get_settings() if settings is None else settings
    require_admin_role = settings.get("require_member_of_control_center_admin", False)
    require_dashboard_reader_role = settings.get(
        "require_member_of_control_center_dashboard_reader", False
    )

    has_control_center_admin_role = (
        'roles' in user and 'ControlCenterAdmin' in user['roles']
        if isinstance(user, dict)
        else False
    )
    has_dashboard_reader_role = (
        'roles' in user and 'ControlCenterDashboardReader' in user['roles']
        if isinstance(user, dict)
        else False
    )
    has_regular_admin_role = (
        'roles' in user and 'Admin' in user['roles']
        if isinstance(user, dict)
        else False
    )

    has_full_access = (
        has_control_center_admin_role if require_admin_role else has_regular_admin_role
    )
    can_view_dashboard = has_full_access or (
        require_dashboard_reader_role and has_dashboard_reader_role
    )
    return {
        'can_view_dashboard': bool(can_view_dashboard),
        'can_manage_users': bool(has_full_access),
        'can_manage_groups': bool(has_full_access),
        'can_manage_workspaces': bool(has_full_access),
        'can_view_activity_logs': bool(has_full_access),
        'can_run_maintenance': bool(has_full_access),
    }


def get_request_control_center_capabilities(settings=None):
    """Return the signed-in request's Control Center capabilities, failing closed outside one.

    Agent and orchestration runs re-enter a request context that carries the authenticated
    user and roles, so tools invoked from chat are answered here too. A scheduled run has no
    signed-in session, so it receives no Control Center access.
    """
    if not has_request_context():
        return get_control_center_capabilities({}, {})
    user = session.get('user') or {}
    return get_control_center_capabilities(user, get_settings() if settings is None else settings)


def control_center_required(access_level='admin'):
    """
    Unified Control Center access control decorator.
    
    Args:
        access_level: 'admin', 'dashboard', or 'activity_logs' for the matching capability
    
    Access logic when require_member_of_control_center_admin is ENABLED:
    - ControlCenterAdmin role → Full access to everything (admin + dashboard)
    - ControlCenterDashboardReader role → Dashboard access only (if that setting is also enabled)
    - Regular Admin role → NO access (must have ControlCenterAdmin)
    - ControlCenterAdmin role is REQUIRED - having it without the setting enabled does nothing
    
    Access logic when require_member_of_control_center_admin is DISABLED (default):
    - Regular Admin role → Full access to dashboard + management + activity logs
    - ControlCenterAdmin role → IGNORED (role feature not enabled)
    - ControlCenterDashboardReader role → Dashboard access only (if that setting is enabled)
    - Non-admins → NO access
    """
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = session.get('user', {})
            settings = get_settings()
            require_member_of_control_center_admin = settings.get("require_member_of_control_center_admin", False)
            capabilities = get_control_center_capabilities(user, settings)
            if access_level == 'dashboard':
                permitted = capabilities['can_view_dashboard']
            elif access_level == 'activity_logs':
                permitted = capabilities['can_view_activity_logs']
            elif access_level == 'admin':
                permitted = capabilities['can_manage_users']
            else:
                permitted = False
            if permitted:
                return f(*args, **kwargs)
            
            # User is not an admin and doesn't have special roles - deny access
            is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
            if is_api_request:
                required_role = (
                    "ControlCenterAdmin"
                    if require_member_of_control_center_admin
                    else "Admin"
                )
                return jsonify({
                    "error": "Forbidden",
                    "message": f"Insufficient permissions ({required_role} role required)",
                }), 403
            else:
                required_role = (
                    "ControlCenterAdmin"
                    if require_member_of_control_center_admin
                    else "Admin"
                )
                return f"Forbidden: {required_role} role required", 403
        return decorated_function
    return decorator

def create_group_role_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        settings = get_settings()
        require_member_of_create_group = settings.get("require_member_of_create_group", False)

        if require_member_of_create_group:
            if 'roles' not in user or 'CreateGroups' not in user['roles']:
                is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
                if is_api_request:
                    return jsonify({"error": "Forbidden", "message": "Insufficient permissions (CreateGroups role required)"}), 403
                else:
                    return "Forbidden: CreateGroups role required", 403
        return f(*args, **kwargs)
    return decorated_function
    
def create_public_workspace_role_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = session.get('user', {})
        settings = get_settings()
        require_member_of_create_public_workspace = settings.get("require_member_of_create_public_workspace", False)

        if require_member_of_create_public_workspace:
            if 'roles' not in user or 'CreatePublicWorkspaces' not in user['roles']:
                is_api_request = (request.accept_mimetypes.accept_json and not request.accept_mimetypes.accept_html) or request.path.startswith('/api/')
                if is_api_request:
                    return jsonify({"error": "Forbidden", "message": "Insufficient permissions (CreatePublicWorkspaces role required)"}), 403
                else:
                    return "Forbidden: CreatePublicWorkspaces role required", 403
        return f(*args, **kwargs)
    return decorated_function

def get_current_user_id():
    user = session.get('user')
    if user:
        return user.get('oid')
    return None

def get_current_user_id_or_none():
    """Return the current user id, or None when no request-scoped identity exists.

    Startup and background callers run outside a Flask request context, where reading the
    session proxy raises RuntimeError. Use this helper only where the identity is optional
    context, such as scoping optional plugin or endpoint lookups. Authorization decisions must
    keep calling get_current_user_id() so a missing request context fails loudly instead of
    silently resolving to an unauthenticated identity.
    """
    if not has_request_context():
        return None

    try:
        return get_current_user_id()
    except Exception:
        return None

def get_current_user_info():
    user = session.get("user")
    if not user:
        return None
    return {
        "userId": user.get("oid"), 
        "email": user.get("preferred_username") or user.get("email"),
        "displayName": user.get("name")
    }


def get_signed_in_account_display(user):
    """Return safe identity labels for the access-denied account display."""
    if not isinstance(user, dict):
        return {"name": "", "account": ""}

    name = user.get("name") if isinstance(user.get("name"), str) else ""
    account = ""
    for claim_name in ("email", "mail", "preferred_username"):
        claim_value = user.get(claim_name)
        if not isinstance(claim_value, str):
            continue

        candidate = claim_value.strip()
        if candidate and "#ext#" not in candidate.lower():
            account = candidate
            break

    return {"name": name.strip(), "account": account}


def _normalize_authority(authority_base, tenant_id):
    """Normalize an authority URL and append tenant when appropriate."""
    base = (authority_base or "").strip().rstrip("/")
    tenant = (tenant_id or "").strip()

    if not base or not tenant:
        return base

    lowered = base.lower()
    tenant_lower = tenant.lower()

    if lowered.endswith(f"/{tenant_lower}"):
        return base

    if lowered.endswith("/common") or lowered.endswith("/organizations") or lowered.endswith("/consumers"):
        return base

    return f"{base}/{tenant}"


def get_graph_authority():
    """
    Resolve authority for Graph token acquisition, independent of general Azure environment defaults.

    Precedence:
    1. CUSTOM_GRAPH_AUTHORITY_URL_VALUE if provided
    2. Custom cloud identity authority for AZURE_ENVIRONMENT=custom
    3. Gov/Public cloud authority based on AZURE_ENVIRONMENT
    """
    custom_graph_authority = (CUSTOM_GRAPH_AUTHORITY_URL_VALUE or "").strip()
    if custom_graph_authority:
        return _normalize_authority(custom_graph_authority, TENANT_ID)

    if AZURE_ENVIRONMENT == "custom":
        return _normalize_authority(CUSTOM_IDENTITY_URL_VALUE, TENANT_ID)

    if AZURE_ENVIRONMENT == "usgovernment":
        return f"https://login.microsoftonline.us/{TENANT_ID}"

    return f"https://login.microsoftonline.com/{TENANT_ID}"


def get_graph_base_url():
    """
    Resolve the Microsoft Graph base URL for this deployment.

    Precedence:
    1. CUSTOM_GRAPH_URL_VALUE if provided (works in any AZURE_ENVIRONMENT mode)
    2. Azure Gov Graph for usgovernment
    3. Public Graph by default

    Returns:
        str: Normalized Graph base URL ending with /v1.0
    """
    custom_graph_url = (CUSTOM_GRAPH_URL_VALUE or "").strip().rstrip("/")
    if custom_graph_url:
        normalized = custom_graph_url
        lowered = normalized.lower()

        # Allow legacy values such as https://.../v1.0/users
        if lowered.endswith("/users"):
            normalized = normalized[:-6].rstrip("/")
            lowered = normalized.lower()

        if "/v1.0" not in lowered:
            normalized = f"{normalized}/v1.0"

        return normalized

    if AZURE_ENVIRONMENT == "usgovernment":
        return "https://graph.microsoft.us/v1.0"

    return "https://graph.microsoft.com/v1.0"


def get_graph_endpoint(path="", *, allow_absolute=False):
    """
    Build a Graph endpoint without letting request data change its origin or root.

    Args:
        path (str): Relative Graph path (for example: "/users" or "users/{id}")
        allow_absolute (bool): Accept same-origin Graph metadata pagination URLs.

    Returns:
        str: Fully qualified Microsoft Graph URL
    """
    base_url = get_graph_base_url().rstrip("/")
    base = urlparse(base_url)
    try:
        base_port = base.port
        base_origin = (
            base.scheme, base.hostname.encode("idna").decode("ascii") if base.hostname else None,
            base_port if base_port is not None else (443 if base.scheme == "https" else 80),
        )
    except ValueError as error:
        raise ValueError("Invalid configured Microsoft Graph origin") from error
    if (
        base.scheme not in {"http", "https"} or not base.hostname
        or base.username is not None or base.password is not None
        or base.query or base.fragment
    ):
        raise ValueError("Invalid configured Microsoft Graph origin")

    path = path or ""
    if not isinstance(path, str) or any(ord(character) < 32 or ord(character) == 127 for character in path):
        raise ValueError("Invalid Microsoft Graph request path")
    path = path.strip()

    if not path:
        return base_url

    if not re.fullmatch(r"(?:[A-Za-z0-9._~:/?\[\]@!$&'()*+,;=-]|%[0-9A-Fa-f]{2})+", path):
        raise ValueError("Invalid Microsoft Graph request path")

    parsed = urlparse(path)
    request_path = parsed.path + (f";{parsed.params}" if parsed.params else "")
    if parsed.scheme or parsed.netloc:
        try:
            port = parsed.port
            origin = (
                parsed.scheme, parsed.hostname.encode("idna").decode("ascii") if parsed.hostname else None,
                port if port is not None else (443 if parsed.scheme == "https" else 80),
            )
        except ValueError as error:
            raise ValueError("Invalid Microsoft Graph metadata origin") from error
        if (
            not allow_absolute or origin != base_origin
            or parsed.username is not None or parsed.password is not None
        ):
            raise ValueError("Microsoft Graph metadata URLs must use the configured Graph origin")
        base_path = base.path + (f";{base.params}" if base.params else "")
        if request_path != base_path and not request_path.startswith(f"{base_path}/"):
            raise ValueError("Microsoft Graph metadata URLs must stay inside the configured Graph root")
        request_path = request_path[len(base_path):]

    for segment in request_path.split("/"):
        decoded_segment = unquote(segment)
        if (
            any(part in {".", ".."} for part in decoded_segment.replace("\\", "/").split("/"))
            or any(ord(character) < 32 or ord(character) == 127 for character in decoded_segment)
        ):
            raise ValueError("Microsoft Graph request paths must not contain invalid segments")

    if request_path and not request_path.startswith("/"):
        request_path = f"/{request_path}"
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{base_url}{request_path}{query}"

def get_user_profile_image():
    """
    Fetches the user's profile image from Microsoft Graph and returns it as base64.
    Returns None if no image is found or if there's an error.
    """
    token = get_valid_access_token()
    if not token:
        debug_print("get_user_profile_image: Could not acquire access token")
        return None

    profile_image_endpoint = get_graph_endpoint("/me/photo/$value")
    
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "image/*"
    }

    try:
        response = requests.get(profile_image_endpoint, headers=headers)
        
        if response.status_code == 200:
            # Convert image to base64
            import base64
            image_data = response.content
            image_base64 = base64.b64encode(image_data).decode('utf-8')
            
            # Get content type for proper data URL formatting
            content_type = response.headers.get('content-type', 'image/jpeg')
            return f"data:{content_type};base64,{image_base64}"
            
        elif response.status_code == 404:
            # User has no profile image
            debug_print("get_user_profile_image: User has no profile image")
            return None
        else:
            debug_print(f"get_user_profile_image: Failed to fetch profile image. Status: {response.status_code}")
            return None
            
    except requests.exceptions.RequestException as e:
        debug_print(f"get_user_profile_image: Request failed: {e}")
        return None
    except Exception as e:
        debug_print(f"get_user_profile_image: Unexpected error: {e}")
        return None
