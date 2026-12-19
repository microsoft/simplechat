# route_backend_tts.py

import logging
from functions_rate_limit import build_rate_limit_error_payload
from config import *
from flask import jsonify, request, send_file
from functions_authentication import *
from functions_appinsights import log_event
from functions_documents import get_speech_synthesis_config
from functions_settings import *
from functions_debug import debug_print
from swagger_wrapper import swagger_route, get_auth_security
from functions_ai_connections import AIConnectionError
from functions_speech_capabilities import TEXT_TO_SPEECH_CAPABILITY
from functions_speech_connections import (
    list_voices_for_speech_model,
    resolve_speech_binding,
    synthesize_with_speech_model,
)
import azure.cognitiveservices.speech as speechsdk
import html
import io
import math
import random
import threading
import time

TTS_VOICE_CACHE_TTL_SECONDS = 15 * 60
TTS_DEFAULT_VOICE = "en-US-Andrew:DragonHDLatestNeural"
TTS_PREFERRED_DEFAULT_VOICES = (
    TTS_DEFAULT_VOICE,
    "en-US-AndrewMultilingualNeural",
    "en-US-AvaMultilingualNeural",
    "en-US-JennyNeural",
    "en-US-GuyNeural",
)
TTS_BACKUP_VOICES = [
    {
        "name": "en-US-AndrewMultilingualNeural",
        "gender": "Male",
        "language": "English (US)",
        "locale": "en-US",
        "status": "Fallback",
        "note": "Default fallback voice",
    },
    {
        "name": "en-US-AvaMultilingualNeural",
        "gender": "Female",
        "language": "English (US)",
        "locale": "en-US",
        "status": "Fallback",
    },
    {
        "name": "en-US-JennyNeural",
        "gender": "Female",
        "language": "English (US)",
        "locale": "en-US",
        "status": "Fallback",
    },
    {
        "name": "en-US-GuyNeural",
        "gender": "Male",
        "language": "English (US)",
        "locale": "en-US",
        "status": "Fallback",
    },
]
TTS_LOCALE_LABELS = {
    "de-DE": "German",
    "en-US": "English (US)",
    "es-ES": "Spanish (Spain)",
    "fr-FR": "French",
    "ja-JP": "Japanese",
    "zh-CN": "Chinese (Simplified)",
}
TTS_VOICE_CACHE = {}
TTS_VOICE_CACHE_LOCK = threading.Lock()
TTS_CONFIG_ERROR_MESSAGE = "Text-to-speech is not configured correctly."
TTS_SYNTHESIS_ERROR_MESSAGE = "Text-to-speech synthesis failed. Check Application Insights for [TTS] details."


def _get_speech_service_settings(settings):
    """Return normalized Speech service configuration and a client-safe error if invalid."""
    speech_endpoint = (settings.get('speech_service_endpoint') or '').strip().rstrip('/')
    speech_region = (settings.get('speech_service_location') or '').strip()
    speech_auth_type = settings.get('speech_service_authentication_type', 'key')

    if not speech_endpoint:
        return speech_endpoint, speech_region, speech_auth_type, "Speech service not configured"

    if speech_auth_type == 'key' and not (settings.get('speech_service_key') or '').strip():
        return speech_endpoint, speech_region, speech_auth_type, "Speech service not configured"

    if speech_auth_type == 'managed_identity' and not speech_region:
        return speech_endpoint, speech_region, speech_auth_type, "Speech service not configured"

    return speech_endpoint, speech_region, speech_auth_type, None


def _get_tts_voice_cache_key(settings, speech_endpoint, speech_region):
    """Build a non-secret cache key for the configured Speech resource."""
    speech_auth_type = settings.get('speech_service_authentication_type', 'key')
    resource_id = (settings.get('speech_service_resource_id') or '').strip()
    return f"{speech_auth_type}|{speech_endpoint}|{speech_region}|{resource_id}"


def _language_label_for_locale(locale):
    """Return a readable language label for voice dropdown grouping."""
    return TTS_LOCALE_LABELS.get(locale, locale or "Other")


def _stringify_voice_gender(gender):
    """Normalize Azure Speech SDK gender enum values for JSON responses."""
    gender_name = getattr(gender, "name", None)
    if not gender_name:
        gender_name = str(gender or "Unknown").split(".")[-1]
    return gender_name if gender_name and gender_name != "None" else "Unknown"


def _format_tts_voice_info(voice_info):
    """Convert an Azure Speech SDK VoiceInfo object into the app's voice schema."""
    voice_name = getattr(voice_info, "short_name", "") or getattr(voice_info, "name", "")
    locale = getattr(voice_info, "locale", "") or ""
    local_name = getattr(voice_info, "local_name", "") or voice_name
    style_list = list(getattr(voice_info, "style_list", []) or [])
    voice_type = getattr(voice_info, "voice_type", "")

    return {
        "name": voice_name,
        "display_name": local_name,
        "gender": _stringify_voice_gender(getattr(voice_info, "gender", "Unknown")),
        "language": _language_label_for_locale(locale),
        "locale": locale,
        "status": "Available",
        "voice_type": str(voice_type).split(".")[-1] if voice_type else "",
        "style_list": style_list,
    }


def _tts_voice_sort_key(voice):
    """Keep preferred/default and English voices near the top of the picker."""
    voice_name = voice.get("name", "")
    try:
        preferred_index = TTS_PREFERRED_DEFAULT_VOICES.index(voice_name)
    except ValueError:
        preferred_index = len(TTS_PREFERRED_DEFAULT_VOICES)

    locale = voice.get("locale", "")
    english_priority = 0 if locale == "en-US" or voice_name.startswith("en-US-") else 1
    return (preferred_index, english_priority, voice.get("language", ""), voice_name)


def _get_backup_tts_voices():
    """Return a conservative fallback list of broadly available Neural voices."""
    return [dict(voice) for voice in TTS_BACKUP_VOICES]


def _get_live_tts_voices(settings, speech_endpoint, speech_region, refresh=False):
    """Fetch the configured Speech resource's available synthesis voices from Azure."""
    cache_key = _get_tts_voice_cache_key(settings, speech_endpoint, speech_region)
    current_time = time.time()

    if not refresh:
        with TTS_VOICE_CACHE_LOCK:
            cached_voice_data = TTS_VOICE_CACHE.get(cache_key)
            if cached_voice_data and current_time - cached_voice_data["timestamp"] < TTS_VOICE_CACHE_TTL_SECONDS:
                debug_print("[TTS] Returning cached Azure voice list")
                return [dict(voice) for voice in cached_voice_data["voices"]]

    speech_config = get_speech_synthesis_config(settings, speech_endpoint, speech_region)
    speech_synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=None)
    voices_result = speech_synthesizer.get_voices_async().get()
    voice_infos = list(getattr(voices_result, "voices", []) or [])

    if not voice_infos:
        error_details = getattr(voices_result, "error_details", "") or "No voices returned by Azure Speech."
        raise RuntimeError(error_details)

    voices = [
        _format_tts_voice_info(voice_info)
        for voice_info in voice_infos
        if getattr(voice_info, "short_name", "") or getattr(voice_info, "name", "")
    ]
    voices.sort(key=_tts_voice_sort_key)

    with TTS_VOICE_CACHE_LOCK:
        TTS_VOICE_CACHE[cache_key] = {
            "timestamp": current_time,
            "voices": [dict(voice) for voice in voices],
        }

    debug_print(f"[TTS] Retrieved {len(voices)} voices from Azure Speech")
    return voices


def _get_tts_voices_for_synthesis(settings, speech_endpoint, speech_region, refresh=False):
    """Return live voices for validation, falling back to conservative defaults on lookup failure."""
    try:
        return _get_live_tts_voices(settings, speech_endpoint, speech_region, refresh=refresh)
    except Exception as ex:
        debug_print(f"[TTS] Voice lookup failed, using fallback voices: {str(ex)}")
        log_event(
            "[TTS] Azure voice lookup failed; using fallback voices",
            extra={"error": str(ex)},
            level=logging.WARNING,
        )
        return _get_backup_tts_voices()


def _select_supported_tts_voice(requested_voice, voices, excluded_voice_names=None):
    """Choose the requested voice when available, otherwise a preferred or first available voice."""
    excluded_voice_names = set(excluded_voice_names or [])
    available_voice_names = [
        voice.get("name", "")
        for voice in voices
        if voice.get("name") and voice.get("name") not in excluded_voice_names
    ]
    normalized_requested_voice = str(requested_voice or "").strip()

    if normalized_requested_voice in available_voice_names:
        return normalized_requested_voice

    for preferred_voice in TTS_PREFERRED_DEFAULT_VOICES:
        if preferred_voice in available_voice_names:
            return preferred_voice

    for voice_name in available_voice_names:
        if voice_name.startswith("en-US-"):
            return voice_name

    if available_voice_names:
        return available_voice_names[0]

    return TTS_BACKUP_VOICES[0]["name"]


TTS_QUALITIES = ("hd", "sd")
TTS_HD_MARKER = ":DragonHD"


def _normalize_tts_quality(value):
    """Return 'hd' or 'sd' for a requested quality, or None when none was asked for."""
    normalized = str(value or "").strip().lower()
    if not normalized:
        return None
    if normalized not in TTS_QUALITIES:
        raise ValueError("quality must be 'hd' or 'sd'")
    return normalized


def _is_hd_tts_voice(voice_name):
    """HD voices are the DragonHD family, named like en-US-Andrew:DragonHDLatestNeural."""
    return TTS_HD_MARKER in str(voice_name or "")


def _tts_voice_persona(voice_name):
    """The persona a voice belongs to, such as en-US-Andrew, whatever its quality suffix."""
    name = str(voice_name or "").strip()
    if ":" in name:
        return name.split(":", 1)[0]
    for suffix in ("MultilingualNeural", "Neural"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _select_tts_voice_for_quality(requested_voice, quality, voices):
    """
    The same persona's voice at the requested quality, or None when the resource has none.

    HD prefers the persona's latest DragonHD voice; SD prefers its multilingual neural voice,
    then its plain neural voice. A requested voice that already has the quality is kept.
    """
    available = [voice.get("name", "") for voice in voices if voice.get("name")]
    available_set = set(available)
    requested = str(requested_voice or "").strip() or TTS_DEFAULT_VOICE
    persona = _tts_voice_persona(requested)

    if quality == "hd":
        if _is_hd_tts_voice(requested) and requested in available_set:
            return requested
        candidates = [f"{persona}:DragonHDLatestNeural"] + [
            name for name in available if name.startswith(f"{persona}{TTS_HD_MARKER}")
        ]
    else:
        if requested and not _is_hd_tts_voice(requested) and requested in available_set:
            return requested
        candidates = [f"{persona}MultilingualNeural", f"{persona}Neural"]

    for candidate in candidates:
        if candidate in available_set:
            return candidate
    return None


def _is_unsupported_tts_voice_error(error_details):
    """Detect Azure Speech unsupported-voice cancellations."""
    normalized_error = str(error_details or "").lower()
    return "unsupported voice" in normalized_error or (
        "unsupported" in normalized_error and "voice" in normalized_error
    )


def _normalize_tts_speed(speed_value):
    """Parse and clamp a user-supplied TTS speed multiplier."""
    try:
        speed = float(speed_value)
    except (TypeError, ValueError) as ex:
        raise ValueError("speed must be a number") from ex

    if not math.isfinite(speed):
        raise ValueError("speed must be a finite number")

    return max(0.5, min(2.0, speed))


def _format_tts_prosody_rate(speed):
    """Return Azure Speech SSML rate as a relative change from normal speed."""
    normalized_speed = _normalize_tts_speed(speed)
    rate_delta_percent = (normalized_speed - 1.0) * 100

    if math.isclose(rate_delta_percent, 0.0, abs_tol=0.005):
        return "default"

    return f"{rate_delta_percent:+.2f}%"


def _build_tts_synthesizer(settings, speech_endpoint, speech_region, voice):
    """Create a Speech synthesizer configured for the selected output voice."""
    speech_config = get_speech_synthesis_config(settings, speech_endpoint, speech_region)
    speech_config.speech_synthesis_voice_name = voice
    # Standard voices gain nothing audible from 48 kHz, and the smaller file arrives sooner.
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio48Khz192KBitRateMonoMp3
        if _is_hd_tts_voice(voice)
        else speechsdk.SpeechSynthesisOutputFormat.Audio24Khz96KBitRateMonoMp3
    )
    return speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=None)


def _synthesize_with_selected_model(binding, settings, data):
    """Read one piece of text with the spoken-replies model chosen in AI Connections."""
    if not data or not str(data.get('text') or '').strip():
        return jsonify({"error": "Text cannot be empty"}), 400
    try:
        speed = _normalize_tts_speed(data.get('speed', 1.0))
        quality = _normalize_tts_quality(data.get('quality')) or 'hd'
        clip = synthesize_with_speech_model(
            binding, settings, str(data.get('text')).strip(), str(data.get('voice') or '').strip(), speed, quality,
        )
    except AIConnectionError as ex:
        # Checked first: AIConnectionError is a ValueError, and it carries a user-safe message.
        return jsonify({"error": ex.public_message}), 502
    except ValueError:
        return jsonify({"error": "Invalid text-to-speech request parameter."}), 400
    except Exception as ex:
        log_event(
            "[TTS] Spoken-replies model synthesis failed.",
            extra={"error": str(ex), "provider": str(binding.endpoint.get('provider') or '')},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return jsonify({"error": TTS_SYNTHESIS_ERROR_MESSAGE}), 500
    response = send_file(io.BytesIO(clip.audio), mimetype=clip.mimetype, as_attachment=False, download_name='speech.mp3')
    response.headers['X-TTS-Voice'] = clip.voice
    # 'none' tells the player this model has a single quality, so it shows no HD/SD label.
    response.headers['X-TTS-Quality'] = clip.quality or 'none'
    return response


def register_route_backend_tts(bp):
    """
    Text-to-speech API routes using Azure Speech Services
    """

    @bp.route("/api/chat/tts", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def synthesize_speech():
        """
        Synthesize text to speech using Azure Speech Service.
        Expects JSON: {
            "text": "Text to synthesize",
            "voice": "en-US-AndrewMultilingualNeural",  # optional, falls back to a supported voice
            "speed": 1.0,  # optional, 0.5-2.0 range
            "quality": "hd"  # optional: "hd" or "sd", the same persona at that quality
        }
        Returns an audio/mpeg stream. X-TTS-Voice and X-TTS-Quality name the voice and
        quality actually used, which differ from the request when the resource lacks them.
        """
        try:
            debug_print("[TTS] Synthesize speech request received")
            
            # Get settings
            settings = get_settings()
            
            # Check if TTS is enabled
            if not settings.get('enable_text_to_speech', False):
                debug_print("[TTS] Text-to-speech is not enabled in settings")
                return jsonify({"error": "Text-to-speech is not enabled"}), 403

            # A spoken-replies model chosen in AI Connections replaces the Speech settings.
            try:
                speech_binding = resolve_speech_binding(settings, TEXT_TO_SPEECH_CAPABILITY)
            except AIConnectionError as binding_error:
                log_event(
                    "[TTS] The selected spoken-replies model is unavailable.",
                    extra={"code": binding_error.code},
                    level=logging.WARNING,
                )
                return jsonify({"error": binding_error.public_message}), 503
            if speech_binding is not None:
                return _synthesize_with_selected_model(speech_binding, settings, request.get_json(silent=True))

            # Validate speech service configuration
            speech_endpoint, speech_region, speech_auth_type, config_error = _get_speech_service_settings(settings)
            if config_error:
                debug_print(f"[TTS] Speech service configuration invalid: {config_error}")
                return jsonify({"error": config_error}), 500
            
            debug_print(
                f"[TTS] Speech service configured - auth_type: {speech_auth_type}, "
                f"endpoint: {speech_endpoint}, location: {speech_region or 'n/a'}"
            )
            
            # Parse request data
            data = request.get_json()
            if not data or 'text' not in data:
                debug_print("[TTS] Invalid request - missing 'text' field")
                return jsonify({"error": "Missing 'text' field in request"}), 400
            
            text = data.get('text', '').strip()
            if not text:
                debug_print("[TTS] Invalid request - text is empty")
                return jsonify({"error": "Text cannot be empty"}), 400
            
            # Get voice and speed settings
            requested_voice = str(data.get('voice') or '').strip()
            speed = _normalize_tts_speed(data.get('speed', 1.0))
            requested_quality = _normalize_tts_quality(data.get('quality'))
            available_voices = _get_tts_voices_for_synthesis(settings, speech_endpoint, speech_region)
            quality_voice = (
                _select_tts_voice_for_quality(requested_voice, requested_quality, available_voices)
                if requested_quality else None
            )
            voice = quality_voice or _select_supported_tts_voice(requested_voice, available_voices)
            if requested_quality and not quality_voice:
                log_event(
                    "[TTS] Requested voice quality unavailable; using a supported voice",
                    extra={"requested_voice": requested_voice, "requested_quality": requested_quality, "voice": voice},
                    level=logging.WARNING,
                )
            elif quality_voice:
                # The same persona at another quality is what was asked for, not a fallback.
                requested_voice = voice
            if requested_voice and requested_voice != voice:
                debug_print(f"[TTS] Requested voice '{requested_voice}' unavailable; using fallback '{voice}'")
                log_event(
                    "[TTS] Requested voice unavailable; using fallback voice",
                    extra={"requested_voice": requested_voice, "fallback_voice": voice},
                    level=logging.WARNING,
                )
            
            debug_print(
                f"[TTS] Request params - requested_voice: {requested_voice or 'default'}, "
                f"selected_voice: {voice}, speed: {speed}, text_length: {len(text)}"
            )
            
            # Configure speech service
            try:
                speech_synthesizer = _build_tts_synthesizer(settings, speech_endpoint, speech_region, voice)
            except ValueError as config_error:
                debug_print(f"[TTS] Speech service configuration invalid: {str(config_error)}")
                log_event(
                    "[TTS] Speech service configuration invalid.",
                    extra={"error": str(config_error)},
                    level=logging.ERROR,
                )
                return jsonify({"error": TTS_CONFIG_ERROR_MESSAGE}), 500
            
            # Perform synthesis with retry logic for rate limiting (429 errors)
            max_retries = 3
            retry_count = 0
            last_error = None
            unsupported_voice_retry_used = False
            
            while retry_count <= max_retries:
                try:
                    # Build SSML if speed adjustment needed
                    if not math.isclose(speed, 1.0, abs_tol=0.001):
                        prosody_rate = _format_tts_prosody_rate(speed)
                        debug_print(
                            f"[TTS] Using SSML with speed adjustment: {speed}x, "
                            f"prosody_rate: {prosody_rate} "
                            f"(attempt {retry_count + 1}/{max_retries + 1})"
                        )
                        escaped_text = html.escape(text, quote=False)
                        escaped_voice = html.escape(voice, quote=True)
                        ssml = f"""
                        <speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">
                            <voice name="{escaped_voice}">
                                <prosody rate="{prosody_rate}">
                                    {escaped_text}
                                </prosody>
                            </voice>
                        </speak>
                        """
                        result = speech_synthesizer.speak_ssml_async(ssml).get()
                    else:
                        debug_print(f"[TTS] Using plain text synthesis (attempt {retry_count + 1}/{max_retries + 1})")
                        result = speech_synthesizer.speak_text_async(text).get()
                    
                    # Check for rate limiting or capacity issues
                    if result.reason == speechsdk.ResultReason.Canceled:
                        cancellation_details = result.cancellation_details
                        if cancellation_details.reason == speechsdk.CancellationReason.Error:
                            error_details = cancellation_details.error_details
                            
                            # Check if it's a rate limit error (429 or similar)
                            if "429" in error_details or "rate" in error_details.lower() or "quota" in error_details.lower() or "throttl" in error_details.lower():
                                if retry_count < max_retries:
                                    # Randomized delay between 50-800ms with exponential backoff
                                    base_delay = 0.05 + (retry_count * 0.1)  # 50ms, 150ms, 250ms base
                                    jitter = random.uniform(0, 0.75)  # Up to 750ms jitter
                                    delay = base_delay + jitter
                                    debug_print(f"[TTS] Rate limit detected (429), retrying in {delay*1000:.0f}ms (attempt {retry_count + 1}/{max_retries})")
                                    time.sleep(delay)
                                    retry_count += 1
                                    last_error = error_details
                                    continue  # Retry
                                else:
                                    debug_print(f"[TTS] ERROR - Rate limit exceeded after {max_retries} retries")
                                    return jsonify(build_rate_limit_error_payload(settings)), 429
                            elif _is_unsupported_tts_voice_error(error_details) and not unsupported_voice_retry_used:
                                unsupported_voice_retry_used = True
                                refreshed_voices = _get_tts_voices_for_synthesis(
                                    settings,
                                    speech_endpoint,
                                    speech_region,
                                    refresh=True,
                                )
                                fallback_voice = _select_supported_tts_voice(
                                    None,
                                    refreshed_voices,
                                    excluded_voice_names={voice},
                                )

                                if fallback_voice and fallback_voice != voice:
                                    debug_print(
                                        f"[TTS] Voice '{voice}' rejected by Azure; retrying with '{fallback_voice}'"
                                    )
                                    log_event(
                                        "[TTS] Azure rejected requested voice; retrying with fallback voice",
                                        extra={"rejected_voice": voice, "fallback_voice": fallback_voice},
                                        level=logging.WARNING,
                                    )
                                    voice = fallback_voice
                                    speech_synthesizer = _build_tts_synthesizer(
                                        settings,
                                        speech_endpoint,
                                        speech_region,
                                        voice,
                                    )
                                    retry_count = 0
                                    continue

                                error_msg = f"Speech synthesis canceled: {cancellation_details.reason} - {error_details}"
                                debug_print(f"[TTS] ERROR - No fallback voice available after unsupported voice error: {error_msg}")
                                return jsonify({"error": "No supported text-to-speech voice is available"}), 500
                            else:
                                # Other error, don't retry
                                error_msg = f"Speech synthesis canceled: {cancellation_details.reason} - {error_details}"
                                debug_print(f"[TTS] ERROR - Synthesis failed: {error_msg}")
                                log_event(
                                    "[TTS] Speech synthesis canceled with Azure error details.",
                                    extra={"reason": str(cancellation_details.reason), "error_details": str(error_details)},
                                    level=logging.ERROR,
                                )
                                return jsonify({"error": TTS_SYNTHESIS_ERROR_MESSAGE}), 500
                    
                    # Success - break out of retry loop
                    break
                    
                except Exception as e:
                    # Network or other transient errors
                    if retry_count < max_retries and ("timeout" in str(e).lower() or "connection" in str(e).lower()):
                        delay = 0.05 + (retry_count * 0.1) + random.uniform(0, 0.75)
                        debug_print(f"[TTS] Transient error, retrying in {delay*1000:.0f}ms: {str(e)}")
                        log_event(f"TTS transient error, retrying: {str(e)}", level=logging.WARNING)
                        time.sleep(delay)
                        retry_count += 1
                        last_error = str(e)
                        continue
                    else:
                        raise  # Re-raise if not retryable or out of retries
            
            # Check result after retries
            if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
                debug_print(f"[TTS] Synthesis completed successfully - audio_size: {len(result.audio_data)} bytes")
                if retry_count > 0:
                    debug_print(f"[TTS] Success after {retry_count} retries")
                # Get audio data
                audio_data = result.audio_data
                
                # Return audio stream, naming the voice and quality actually used so the
                # player can show a fallback rather than hide it.
                response = send_file(
                    io.BytesIO(audio_data),
                    mimetype='audio/mpeg',
                    as_attachment=False,
                    download_name='speech.mp3'
                )
                response.headers['X-TTS-Voice'] = voice
                response.headers['X-TTS-Quality'] = 'hd' if _is_hd_tts_voice(voice) else 'sd'
                return response
                
            elif result.reason == speechsdk.ResultReason.Canceled:
                cancellation_details = result.cancellation_details
                error_msg = f"Speech synthesis canceled: {cancellation_details.reason}"
                if cancellation_details.reason == speechsdk.CancellationReason.Error:
                    error_msg += f" - {cancellation_details.error_details}"
                debug_print(f"[TTS] ERROR - Synthesis failed: {error_msg}")
                log_event(
                    "[TTS] Speech synthesis canceled.",
                    extra={"reason": str(cancellation_details.reason), "error_details": str(getattr(cancellation_details, 'error_details', ''))},
                    level=logging.ERROR,
                )
                return jsonify({"error": TTS_SYNTHESIS_ERROR_MESSAGE}), 500
            else:
                debug_print(f"[TTS] ERROR - Unknown synthesis error, reason: {result.reason}")
                return jsonify({"error": "Unknown synthesis error"}), 500
                
        except ValueError as e:
            debug_print(f"[TTS] ERROR - Invalid parameter: {str(e)}")
            log_event("[TTS] Invalid request parameter.", extra={"error": str(e)}, level=logging.WARNING)
            return jsonify({"error": "Invalid text-to-speech request parameter."}), 400
        except Exception as e:
            debug_print(f"[TTS] ERROR - Exception: {str(e)}")
            log_event("[TTS] Speech synthesis failed.", extra={"error": str(e)}, level=logging.ERROR, exceptionTraceback=True)
            return jsonify({"error": TTS_SYNTHESIS_ERROR_MESSAGE}), 500

    @bp.route("/api/chat/tts/voices", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_available_voices():
        """
        Returns the configured Speech resource's available voices for TTS.
        """
        debug_print("[TTS] Get available voices request received")
        settings = get_settings()
        try:
            speech_binding = resolve_speech_binding(settings, TEXT_TO_SPEECH_CAPABILITY)
        except AIConnectionError as binding_error:
            return jsonify({
                "voices": [], "default_voice": None, "source": "model",
                "warning": binding_error.public_message, "supports_quality": False,
            }), 200
        if speech_binding is not None:
            try:
                model_voices, supports_quality = list_voices_for_speech_model(speech_binding)
                warning = None if model_voices else "The selected spoken-replies model offers no voices in this region."
            except Exception as ex:
                log_event(
                    "[TTS] Voice list for the selected spoken-replies model failed.",
                    extra={"error": str(ex)},
                    level=logging.WARNING,
                )
                model_voices, supports_quality, warning = [], True, "The voice list could not be loaded."
            return jsonify({
                "voices": model_voices,
                "default_voice": model_voices[0]["name"] if model_voices else None,
                "source": "model",
                "warning": warning,
                "supports_quality": supports_quality,
            }), 200
        speech_endpoint, speech_region, speech_auth_type, config_error = _get_speech_service_settings(settings)
        refresh = str(request.args.get('refresh', '')).lower() in {'1', 'true', 'yes'}
        source = "azure"
        warning = None

        if config_error:
            debug_print(f"[TTS] Voice list using fallback due to configuration issue: {config_error}")
            voices = _get_backup_tts_voices()
            source = "fallback"
            warning = config_error
        else:
            debug_print(
                f"[TTS] Loading voices - auth_type: {speech_auth_type}, "
                f"endpoint: {speech_endpoint}, location: {speech_region or 'n/a'}, refresh: {refresh}"
            )
            try:
                voices = _get_live_tts_voices(settings, speech_endpoint, speech_region, refresh=refresh)
            except Exception as ex:
                debug_print(f"[TTS] ERROR - Azure voice list lookup failed, using fallback voices: {str(ex)}")
                log_event(
                    "[TTS] Azure voice list lookup failed; using fallback voices",
                    extra={"error": str(ex)},
                    level=logging.WARNING,
                )
                voices = _get_backup_tts_voices()
                source = "fallback"
                warning = "Live voice lookup failed; fallback voices returned."

        default_voice = _select_supported_tts_voice(None, voices)
        return jsonify({
            "voices": voices,
            "default_voice": default_voice,
            "source": source,
            "warning": warning,
            "supports_quality": True,
        }), 200
