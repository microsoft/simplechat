# functions_speech_connections.py
"""
Spoken replies and dictation transcription through a selected AI Connection.

When an administrator chooses a model for ``text_to_speech`` or ``transcription`` (see
functions_speech_capabilities.py), the speech routes call it here instead of the Azure Speech
settings in Voice settings. Every call is made by the server: the browser only ever talks to
SimpleChat, which keeps private-network deployments working and keeps credentials server-side.

Two kinds of connection are handled:

- An Azure Speech connection (``azure_speech``). MAI voices are read through the Speech SDK
  with the voice name "<persona>:MAI-Voice-2.1" (HD) or "...-Flash" (SD); MAI-Transcribe runs on
  the fast transcription API with enhanced mode.
- An Azure OpenAI or Foundry connection with an OpenAI audio deployment: text to speech through
  ``audio.speech`` and transcription through ``audio.transcriptions``.

Credentials come from the connection's stored record (key or managed identity), hydrated from
Key Vault at the point of use, exactly as image generation does.
"""

import html
import json
import logging
import math
from copy import deepcopy
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from azure.identity import get_bearer_token_provider

from functions_ai_connections import (
    AIConnectionError,
    get_capability_definition,
    resolve_capability_binding,
    resolve_capability_model_selection,
)
from functions_appinsights import log_event
from functions_model_endpoint_identity_header import build_model_endpoint_identity_headers
from functions_speech_capabilities import (
    AZURE_SPEECH_PROVIDER,
    MAI_TRANSCRIBE_MODELS,
    OPENAI_AUDIO_PROVIDERS,
    OPENAI_TTS_VOICES,
    TEXT_TO_SPEECH_CAPABILITY,
    TRANSCRIPTION_CAPABILITY,
    is_mai_voice_name,
    mai_voice_name,
    mai_voice_quality,
    select_openai_tts_voice,
)


DEFAULT_OPENAI_AUDIO_API_VERSION = "2025-03-01-preview"
MAI_TRANSCRIBE_API_VERSION = "2025-10-15"
TRANSCRIBE_TIMEOUT_SECONDS = 120
TTS_TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class SpeechClip:
    """Audio for one piece of text, and the voice and quality it was read with."""

    audio: bytes
    mimetype: str
    voice: str
    # 'hd' or 'sd' for an Azure Speech voice; None when the model has a single quality.
    quality: str | None


def speech_model_selected(settings, capability):
    """Whether an administrator chose a model for this capability (otherwise Azure Speech settings apply)."""
    selection = settings.get(get_capability_definition(capability).selection_key)
    return isinstance(selection, dict) and bool(selection.get("endpoint_id")) and bool(selection.get("model_id"))


def resolve_speech_binding(settings, capability):
    """
    The selected connection and model for a speech capability, or None when none is selected.

    A selection that no longer resolves (connection removed or model disabled) raises
    AIConnectionError, so the caller reports it rather than silently reading with another voice.
    """
    if not speech_model_selected(settings, capability):
        return None
    return resolve_capability_binding(settings, capability)


def _hydrate(binding):
    from functions_keyvault import SecretReturnType, keyvault_model_endpoint_get_helper

    return keyvault_model_endpoint_get_helper(
        deepcopy(binding.endpoint), binding.endpoint["id"], scope="global", return_type=SecretReturnType.VALUE
    )


def _model_request_name(binding):
    model = binding.model or {}
    return str(model.get("deploymentName") or model.get("modelName") or model.get("id") or "").strip()


def _credential(auth):
    from functions_model_endpoint_runtime import resolve_credential_for_model_endpoint_auth

    return resolve_credential_for_model_endpoint_auth(auth)


def _cognitive_scope():
    from config import cognitive_services_scope

    return cognitive_services_scope


def _auth_type(auth):
    return str((auth or {}).get("type") or "managed_identity").strip().lower()


# ---------------------------------------------------------------- Azure Speech connections


def _speech_connection(endpoint):
    connection = endpoint.get("connection") or {}
    speech_endpoint = str(connection.get("endpoint") or "").strip().rstrip("/")
    if not speech_endpoint:
        raise AIConnectionError("The Azure Speech connection has no endpoint.", "model_configuration_unavailable")
    return speech_endpoint, str(connection.get("region") or "").strip().lower(), str(connection.get("resource_id") or "").strip()


def _speech_sdk_config(endpoint):
    """A Speech SDK config for an Azure Speech connection, with a key or managed identity."""
    import azure.cognitiveservices.speech as speechsdk
    from config import AZURE_ENVIRONMENT

    speech_endpoint, region, resource_id = _speech_connection(endpoint)
    auth = endpoint.get("auth") or {}
    if _auth_type(auth) in ("api_key", "key"):
        key = str(auth.get("api_key") or "").strip()
        if not key:
            raise AIConnectionError("The Azure Speech connection is missing its key.", "model_configuration_unavailable")
        return speechsdk.SpeechConfig(endpoint=speech_endpoint, subscription=key)
    if not resource_id:
        raise AIConnectionError(
            "An Azure Speech connection that uses managed identity needs its resource ID.",
            "model_configuration_unavailable",
        )
    token = _credential(auth).get_token(_cognitive_scope()).token
    authorization_token = f"aad#{resource_id}#{token}"
    if AZURE_ENVIRONMENT in ("usgovernment", "custom") or not region:
        # The SDK's region constructor does not select sovereign-cloud hosts.
        config = speechsdk.SpeechConfig(endpoint=speech_endpoint)
        config.authorization_token = authorization_token
        return config
    return speechsdk.SpeechConfig(auth_token=authorization_token, region=region)


def _speech_rest_headers(endpoint):
    auth = endpoint.get("auth") or {}
    if _auth_type(auth) in ("api_key", "key"):
        key = str(auth.get("api_key") or "").strip()
        if not key:
            raise AIConnectionError("The Azure Speech connection is missing its key.", "model_configuration_unavailable")
        return {"Ocp-Apim-Subscription-Key": key}
    token = _credential(auth).get_token(_cognitive_scope()).token
    return {"Authorization": f"Bearer {token}"}


def _speech_rate(speed):
    delta = (float(speed) - 1.0) * 100
    return "default" if math.isclose(delta, 0.0, abs_tol=0.005) else f"{delta:+.2f}%"


def _synthesize_azure_speech(endpoint, text, voice, speed):
    import azure.cognitiveservices.speech as speechsdk

    config = _speech_sdk_config(endpoint)
    config.speech_synthesis_voice_name = voice
    config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio24Khz96KBitRateMonoMp3
        if voice.lower().endswith("-flash")
        else speechsdk.SpeechSynthesisOutputFormat.Audio48Khz192KBitRateMonoMp3
    )
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=config, audio_config=None)
    ssml = (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">'
        f'<voice name="{html.escape(voice, quote=True)}"><prosody rate="{_speech_rate(speed)}">'
        f"{html.escape(text, quote=False)}</prosody></voice></speak>"
    )
    result = synthesizer.speak_ssml_async(ssml).get()
    if result.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        details = getattr(getattr(result, "cancellation_details", None), "error_details", "") or ""
        log_event(
            "[TTS] Azure Speech connection synthesis failed.",
            extra={"voice": voice, "reason": str(result.reason), "error_details": str(details)},
            level=logging.ERROR,
        )
        raise AIConnectionError("Speech synthesis failed. Check Application Insights for [TTS] details.", "speech_failed")
    return result.audio_data


def _list_azure_speech_mai_voices(endpoint):
    """The resource's MAI voices at the HD model, one per persona."""
    import azure.cognitiveservices.speech as speechsdk

    synthesizer = speechsdk.SpeechSynthesizer(speech_config=_speech_sdk_config(endpoint), audio_config=None)
    result = synthesizer.get_voices_async().get()
    voices = []
    seen = set()
    for info in getattr(result, "voices", []) or []:
        name = getattr(info, "short_name", "") or getattr(info, "name", "")
        if not is_mai_voice_name(name) or mai_voice_quality(name) != "hd":
            continue
        persona = name.split(":", 1)[0]
        if persona in seen:
            continue
        seen.add(persona)
        locale = getattr(info, "locale", "") or ""
        gender = getattr(getattr(info, "gender", None), "name", None) or str(getattr(info, "gender", "") or "").split(".")[-1]
        voices.append({
            "name": mai_voice_name(persona, "hd"),
            "display_name": getattr(info, "local_name", "") or persona,
            "gender": gender or "Unknown",
            "language": locale or "Other",
            "locale": locale,
            "status": "Available",
            "voice_type": "MAI",
            "style_list": [],
        })
    voices.sort(key=lambda item: (0 if item["locale"] == "en-US" else 1, item["name"]))
    return voices


def _transcribe_mai(endpoint, model_name, audio_path, filename, content_type, locale):
    speech_endpoint, _region, _resource_id = _speech_connection(endpoint)
    if model_name not in MAI_TRANSCRIBE_MODELS:
        raise AIConnectionError("The selected transcription model is not a MAI-Transcribe model.", "model_capability_unavailable")
    definition = {"enhancedMode": {"enabled": True, "model": model_name}}
    if locale:
        definition["locales"] = [locale]
    with open(audio_path, "rb") as audio_file:
        response = requests.post(
            f"{speech_endpoint}/speechtotext/transcriptions:transcribe",
            params={"api-version": MAI_TRANSCRIBE_API_VERSION},
            headers=_speech_rest_headers(endpoint),
            files={
                "audio": (filename, audio_file, content_type),
                "definition": (None, json.dumps(definition), "application/json"),
            },
            timeout=TRANSCRIBE_TIMEOUT_SECONDS,
        )
    if response.status_code != 200:
        log_event(
            "[SPEECH] MAI-Transcribe request failed.",
            extra={"status": response.status_code, "model": model_name},
            level=logging.ERROR,
        )
        raise AIConnectionError("Transcription failed. Please try again.", "speech_failed")
    phrases = (response.json() or {}).get("combinedPhrases") or []
    return [str(item.get("text") or "").strip() for item in phrases if str(item.get("text") or "").strip()]


# ---------------------------------------------------------------- OpenAI audio deployments


def _openai_audio_client(endpoint, settings):
    from openai import AzureOpenAI

    connection = endpoint.get("connection") or {}
    base = str(connection.get("endpoint") or "").strip()
    if not base:
        raise AIConnectionError("The connection has no endpoint.", "model_configuration_unavailable")
    parsed = urlparse(base)
    # A Foundry project URL ends in /api/projects/<name>; the audio routes live on the resource.
    if parsed.scheme and parsed.netloc and "/api/projects/" in parsed.path:
        base = f"{parsed.scheme}://{parsed.netloc}"
    api_version = str(
        connection.get("openai_api_version") or connection.get("api_version") or DEFAULT_OPENAI_AUDIO_API_VERSION
    ).strip()
    headers = build_model_endpoint_identity_headers(settings, endpoint_config=endpoint) or None
    auth = endpoint.get("auth") or {}
    if _auth_type(auth) in ("api_key", "key"):
        key = str(auth.get("api_key") or "").strip()
        if not key:
            raise AIConnectionError("The connection is missing its API key.", "model_configuration_unavailable")
        return AzureOpenAI(api_version=api_version, azure_endpoint=base, api_key=key, default_headers=headers, max_retries=1)
    if _auth_type(auth) not in ("managed_identity", "service_principal"):
        raise AIConnectionError("This connection's authentication type is not supported for speech.", "unsupported_capability")
    from functions_model_endpoint_runtime import resolve_foundry_scope_for_endpoint_auth

    provider = str(endpoint.get("provider") or "aoai").strip().lower()
    scope = auth.get("foundry_scope") or (
        resolve_foundry_scope_for_endpoint_auth(auth, endpoint=base) if provider in ("aifoundry", "new_foundry")
        else _cognitive_scope()
    )
    return AzureOpenAI(
        api_version=api_version,
        azure_endpoint=base,
        azure_ad_token_provider=get_bearer_token_provider(_credential(auth), scope),
        default_headers=headers,
        max_retries=1,
    )


# ---------------------------------------------------------------- Public operations


def synthesize_with_speech_model(binding, settings, text, voice, speed, quality):
    """Read `text` with the selected spoken-replies model. Returns a SpeechClip."""
    if binding.capability != TEXT_TO_SPEECH_CAPABILITY:
        raise AIConnectionError("This connection binding is not configured for spoken replies.")
    endpoint = _hydrate(binding)
    provider = str(endpoint.get("provider") or "").strip().lower()
    if provider == AZURE_SPEECH_PROVIDER:
        voice_name = mai_voice_name(voice, quality)
        audio = _synthesize_azure_speech(endpoint, text, voice_name, speed)
        return SpeechClip(audio, "audio/mpeg", voice_name, mai_voice_quality(voice_name))
    if provider in OPENAI_AUDIO_PROVIDERS:
        openai_voice = select_openai_tts_voice(voice)
        response = _openai_audio_client(endpoint, settings).audio.speech.create(
            model=_model_request_name(binding),
            voice=openai_voice,
            input=text,
            response_format="mp3",
            speed=max(0.25, min(4.0, float(speed))),
            timeout=TTS_TIMEOUT_SECONDS,
        )
        return SpeechClip(response.read(), "audio/mpeg", openai_voice, None)
    raise AIConnectionError("This connection type cannot read text aloud.", "unsupported_capability")


def list_voices_for_speech_model(binding):
    """
    The voices the selected spoken-replies model offers, in the voice-picker schema, and whether
    it has an HD and SD quality.
    """
    endpoint = binding.endpoint
    provider = str(endpoint.get("provider") or "").strip().lower()
    if provider == AZURE_SPEECH_PROVIDER:
        return _list_azure_speech_mai_voices(_hydrate(binding)), True
    return [
        {
            "name": name,
            "display_name": name.capitalize(),
            "gender": "Unknown",
            "language": "Model voices",
            "locale": "",
            "status": "Available",
            "voice_type": "OpenAI",
            "style_list": [],
        }
        for name in OPENAI_TTS_VOICES
    ], False


def transcribe_with_speech_model(binding, settings, audio_path, filename, content_type, locale):
    """Transcribe a recorded clip with the selected transcription model. Returns its phrases."""
    if binding.capability != TRANSCRIPTION_CAPABILITY:
        raise AIConnectionError("This connection binding is not configured for transcription.")
    endpoint = _hydrate(binding)
    provider = str(endpoint.get("provider") or "").strip().lower()
    if provider == AZURE_SPEECH_PROVIDER:
        return _transcribe_mai(endpoint, _model_request_name(binding), audio_path, filename, content_type, locale)
    if provider in OPENAI_AUDIO_PROVIDERS:
        language = str(locale or "").split("-", 1)[0].lower() or None
        with open(audio_path, "rb") as audio_file:
            result = _openai_audio_client(endpoint, settings).audio.transcriptions.create(
                model=_model_request_name(binding),
                file=(filename, audio_file, content_type),
                response_format="json",
                timeout=TRANSCRIBE_TIMEOUT_SECONDS,
                **({"language": language} if language else {}),
            )
        text = str(getattr(result, "text", "") or "").strip()
        return [text] if text else []
    raise AIConnectionError("This connection type cannot transcribe audio.", "unsupported_capability")


def reresolve_speech_selections(settings, endpoints):
    """
    Re-check both speech selections against saved connections, as image and embedding
    defaults are. Returns ({selection_key: new_selection}, {capability: notice}) for those that
    changed.
    """
    updates, notices = {}, {}
    for capability in (TEXT_TO_SPEECH_CAPABILITY, TRANSCRIPTION_CAPABILITY):
        key = get_capability_definition(capability).selection_key
        current = settings.get(key)
        if not isinstance(current, dict) or not current.get("endpoint_id"):
            continue
        resolved, warning = resolve_capability_model_selection(current, endpoints, capability)
        if resolved != current:
            updates[key] = resolved
            notices[capability] = warning or f"The {get_capability_definition(capability).label.lower()} model was cleared."
    return updates, notices
