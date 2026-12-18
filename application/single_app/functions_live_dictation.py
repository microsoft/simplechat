# functions_live_dictation.py
"""
Short-lived browser credentials for live dictation.

Live dictation runs speech recognition in the browser, so the browser needs a credential for
the transcription service. This module mints one without ever exposing the service key:

- Key authentication exchanges the key for a ten-minute Speech token at the resource's
  ``/sts/v1.0/issueToken`` endpoint. That token works only against this Speech resource.
- Managed identity has no such exchange. The only browser-usable form is the Entra access token
  itself (``aad#<resourceId>#<token>``), whose audience is every Cognitive Services resource the
  identity holds a role on, Azure OpenAI included. It is therefore off unless the setting
  ``speech_live_dictation_allow_entra_token`` is on; otherwise the browser keeps the upload path.

``issue_live_transcription_session`` is the one seam callers use. It returns a provider-tagged
description of the session, so a later transcription provider can add its own branch here
without changing the route or the browser contract.
"""

import re
import time
from urllib.parse import urlparse

import requests


LIVE_PROVIDER_AZURE_SPEECH = "azure_speech"

# A Speech STS token lasts ten minutes; tell the browser to renew a minute early.
KEY_TOKEN_LIFETIME_SECONDS = 540
ISSUE_TOKEN_TIMEOUT_SECONDS = 10

_REGIONAL_HOST = re.compile(
    r"^(?P<region>[a-z0-9]+)\.(?:api\.cognitive\.microsoft\.(?:com|us)|stt\.speech\.(?:microsoft\.com|azure\.us))$"
)


class LiveDictationUnavailable(Exception):
    """Live dictation cannot run with this configuration; the browser uses the upload path."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def resolve_speech_region(settings):
    """Return the Speech region from the location setting, or from a regional endpoint host."""
    location = (settings.get("speech_service_location") or "").strip().lower()
    if location:
        return location
    host = urlparse((settings.get("speech_service_endpoint") or "").strip()).hostname or ""
    match = _REGIONAL_HOST.match(host.lower())
    return match.group("region") if match else ""


def resolve_stt_host(region, azure_environment):
    """
    Return the WebSocket host the browser SDK should use, or None for the SDK's own default.

    The public cloud needs nothing beyond the region. US Government recognition lives under
    ``azure.us``. A custom cloud has no host the browser can derive, so live dictation is
    unavailable there.
    """
    if azure_environment == "usgovernment":
        return f"wss://{region}.stt.speech.azure.us"
    if azure_environment == "custom":
        raise LiveDictationUnavailable("custom_cloud")
    return None


def _issue_key_token(endpoint, key, http_post):
    response = http_post(
        f"{endpoint.rstrip('/')}/sts/v1.0/issueToken",
        headers={"Ocp-Apim-Subscription-Key": key, "Content-Length": "0"},
        timeout=ISSUE_TOKEN_TIMEOUT_SECONDS,
    )
    if response.status_code != 200 or not (response.text or "").strip():
        raise LiveDictationUnavailable("token_exchange_failed")
    return response.text.strip(), KEY_TOKEN_LIFETIME_SECONDS


def _issue_entra_token(settings, scope, credential_factory, now):
    if not settings.get("speech_live_dictation_allow_entra_token", False):
        raise LiveDictationUnavailable("managed_identity_not_enabled")
    resource_id = (settings.get("speech_service_resource_id") or "").strip()
    if not resource_id:
        raise LiveDictationUnavailable("resource_id_missing")
    access = credential_factory().get_token(scope)
    lifetime = int(getattr(access, "expires_on", 0) or 0) - int(now())
    # Renew five minutes before expiry; never report less than a minute.
    return f"aad#{resource_id}#{access.token}", max(60, lifetime - 300)


def issue_live_transcription_session(
    settings,
    azure_environment,
    cognitive_services_scope,
    http_post=None,
    credential_factory=None,
    now=time.time,
):
    """
    Describe a live transcription session the browser can open.

    Returns ``{"provider", "token", "region", "host", "locale", "expires_in"}`` and raises
    ``LiveDictationUnavailable`` with a short reason code when the browser should fall back to
    recording and uploading. The key never leaves the server.
    """
    if not settings.get("enable_speech_to_text_input", False):
        raise LiveDictationUnavailable("disabled")

    endpoint = (settings.get("speech_service_endpoint") or "").strip()
    region = resolve_speech_region(settings)
    if not region:
        raise LiveDictationUnavailable("region_missing")
    host = resolve_stt_host(region, azure_environment)

    if settings.get("speech_service_authentication_type") == "managed_identity":
        if credential_factory is None:
            from azure.identity import DefaultAzureCredential
            credential_factory = DefaultAzureCredential
        token, expires_in = _issue_entra_token(settings, cognitive_services_scope, credential_factory, now)
    else:
        key = (settings.get("speech_service_key") or "").strip()
        if not endpoint or not key:
            raise LiveDictationUnavailable("key_missing")
        token, expires_in = _issue_key_token(endpoint, key, http_post or requests.post)

    return {
        "provider": LIVE_PROVIDER_AZURE_SPEECH,
        "token": token,
        "region": region,
        "host": host,
        "locale": (settings.get("speech_service_locale") or "en-US").strip() or "en-US",
        "expires_in": expires_in,
    }
