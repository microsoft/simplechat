#!/usr/bin/env python3
# test_speech_provider_choice.py
"""
Functional test for choosing the speech and transcription models in AI Connections.
Version: 1.0.300
Implemented in: 1.0.300

This test ensures that spoken replies and dictation transcription are AI Connection
capabilities: an Azure Speech connection offers MAI voices and MAI-Transcribe, OpenAI audio
deployments (gpt-4o-mini-tts, gpt-4o-transcribe) are offered for their own job only, speech
models never appear for chat, images or embeddings, HD and SD read a MAI voice with its full and
Flash models, MAI-Transcribe runs on the fast transcription API in enhanced mode, OpenAI audio is
called through the connection's own credentials, saved selections follow the connections, live
dictation steps aside when a transcription model is chosen, and the routes and admin pickers are
wired.
"""

import io
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "application" / "single_app"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(APP_DIR))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
import functions_speech_connections as speech  # noqa: E402
from functions_ai_connections import (  # noqa: E402
    CAPABILITY_DEFINITIONS,
    ModelBinding,
    build_capability_model_catalog,
    supports_model_capability,
)
from functions_live_dictation import live_dictation_not_configured_reason  # noqa: E402
from functions_speech_capabilities import (  # noqa: E402
    azure_speech_model_suggestions,
    mai_voice_name,
    mai_voice_quality,
    select_openai_tts_voice,
    speech_model_kind,
)

MAI_VOICE = {"id": "MAI-Voice-2.1", "deploymentName": "MAI-Voice-2.1", "modelName": "MAI-Voice-2.1", "enabled": True}
MAI_TRANSCRIBE = {"id": "MAI-Transcribe-2.5", "deploymentName": "MAI-Transcribe-2.5", "modelName": "MAI-Transcribe-2.5"}
TTS = {"id": "tts", "deploymentName": "tts", "modelName": "gpt-4o-mini-tts"}
TRANSCRIBE = {"id": "stt", "deploymentName": "stt", "modelName": "gpt-4o-transcribe"}
CHAT = {"id": "chat", "deploymentName": "gpt4o", "modelName": "gpt-4o"}
SPEECH_ENDPOINT = {
    "id": "speech", "name": "Speech", "provider": "azure_speech", "enabled": True,
    "connection": {"endpoint": "https://speech.example.cognitiveservices.azure.com", "region": "eastus"},
    "auth": {"type": "api_key", "api_key": "test-key"},
    "models": [MAI_VOICE, MAI_TRANSCRIBE],
}
AOAI_ENDPOINT = {
    "id": "aoai", "name": "AOAI", "provider": "aoai", "enabled": True,
    "connection": {"endpoint": "https://aoai.example.openai.azure.com", "openai_api_version": "2025-03-01-preview"},
    "auth": {"type": "api_key", "api_key": "test-key"},
    "models": [CHAT, TTS, TRANSCRIBE],
}


def _read(path):
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def test_version_at_least_implemented():
    assert_app_version_at_least("1.0.300")


def test_speech_models_serve_only_their_own_job():
    assert speech_model_kind(MAI_VOICE, "azure_speech") == "text_to_speech"
    assert speech_model_kind(MAI_TRANSCRIBE, "azure_speech") == "transcription"
    assert speech_model_kind(TTS, "aoai") == "text_to_speech"
    assert speech_model_kind(TRANSCRIBE, "aoai") == "transcription"
    assert speech_model_kind(CHAT, "aoai") is None
    # Names are read by their parts, not by pattern: deployment names, older models and look-alikes.
    for name, kind in (
        ("tts-1", "text_to_speech"), ("tts-1-hd", "text_to_speech"), ("gpt-4o-mini-tts", "text_to_speech"),
        ("my-gpt-4o-mini-tts-prod", "text_to_speech"), ("whisper", "transcription"),
        ("gpt-4o-mini-transcribe", "transcription"), ("gpt-4o-transcribe-diarize", "transcription"),
        ("gpt-4o", None), ("tts-service", None), ("transcribe-helper", None), ("mai-transcribe-2", None),
    ):
        assert speech_model_kind({"modelName": name}, "aoai") == kind, name
    # A long adversarial name is classified quickly (no backtracking).
    import time
    started = time.perf_counter()
    assert speech_model_kind({"modelName": "gpt-" + "-a" * 50000 + "!"}, "aoai") is None
    assert time.perf_counter() - started < 1.0

    assert supports_model_capability(MAI_VOICE, "text_to_speech", "azure_speech")
    assert not supports_model_capability(MAI_VOICE, "transcription", "azure_speech")
    assert supports_model_capability(MAI_TRANSCRIBE, "transcription", "azure_speech")
    assert supports_model_capability(TTS, "text_to_speech", "aoai")
    assert supports_model_capability(TRANSCRIBE, "transcription", "aoai")
    assert not supports_model_capability(CHAT, "text_to_speech", "aoai")
    # A custom connection has no speech adapter.
    assert not supports_model_capability(TTS, "text_to_speech", "custom")

    for model, provider in ((MAI_VOICE, "azure_speech"), (MAI_TRANSCRIBE, "azure_speech"), (TTS, "aoai"), (TRANSCRIBE, "aoai")):
        for capability in ("chat", "image_generation", "embeddings"):
            assert not supports_model_capability(model, capability, provider), (model["id"], capability)
    assert supports_model_capability(CHAT, "chat", "aoai"), "Ordinary chat models are unaffected"


def test_pickers_list_speech_models_only():
    endpoints = [SPEECH_ENDPOINT, AOAI_ENDPOINT]
    spoken = {(item["endpoint_id"], item["model_id"]) for item in build_capability_model_catalog(endpoints, "text_to_speech")}
    assert spoken == {("speech", "MAI-Voice-2.1"), ("aoai", "tts")}
    dictation = {(item["endpoint_id"], item["model_id"]) for item in build_capability_model_catalog(endpoints, "transcription")}
    assert dictation == {("speech", "MAI-Transcribe-2.5"), ("aoai", "stt")}
    chat = {(item["endpoint_id"], item["model_id"]) for item in build_capability_model_catalog(endpoints, "chat")}
    assert chat == {("aoai", "chat")}

    assert CAPABILITY_DEFINITIONS["text_to_speech"].selection_key == "text_to_speech_model_selection"
    assert CAPABILITY_DEFINITIONS["transcription"].selection_key == "transcription_model_selection"
    suggested = {item["id"]: item["enabled_capabilities"] for item in azure_speech_model_suggestions()}
    assert suggested == {
        "MAI-Voice-2.1": ["text_to_speech"],
        "MAI-Transcribe-2.5": ["transcription"],
        "MAI-Transcribe-2": ["transcription"],
    }


def test_hd_and_sd_read_one_mai_persona():
    assert mai_voice_name("en-US-Andrew:DragonHDLatestNeural", "hd") == "en-US-Andrew:MAI-Voice-2.1"
    assert mai_voice_name("en-US-Andrew:DragonHDLatestNeural", "sd") == "en-US-Andrew:MAI-Voice-2.1-Flash"
    assert mai_voice_name("en-US-AvaMultilingualNeural", "hd") == "en-US-Ava:MAI-Voice-2.1"
    assert mai_voice_name("", "hd") == "en-US-Harper:MAI-Voice-2.1"
    assert mai_voice_quality("en-US-Harper:MAI-Voice-2.1-Flash") == "sd"
    assert mai_voice_quality("en-US-Harper:MAI-Voice-2.1") == "hd"
    assert mai_voice_quality("en-US-AndrewNeural") is None
    assert select_openai_tts_voice("Coral") == "coral"
    assert select_openai_tts_voice("en-US-Andrew:DragonHDLatestNeural") == "alloy"


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def test_mai_transcribe_uses_enhanced_mode(tmp_path, monkeypatch):
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF....WAVE")
    calls = []

    def post(url, params=None, headers=None, files=None, timeout=None):
        definition = files["definition"][1]
        calls.append({"url": url, "params": params, "headers": headers, "definition": definition})
        return _Response(200, {"combinedPhrases": [{"text": " Hello there. "}, {"text": ""}]})

    monkeypatch.setattr(speech.requests, "post", post)
    monkeypatch.setattr(speech, "_hydrate", lambda binding: binding.endpoint)
    binding = ModelBinding("transcription", {"endpoint_id": "speech", "model_id": "MAI-Transcribe-2.5", "provider": "azure_speech"}, SPEECH_ENDPOINT, MAI_TRANSCRIBE)

    phrases = speech.transcribe_with_speech_model(binding, {}, str(audio), "recording.wav", "audio/wav", "en-US")
    assert phrases == ["Hello there."]
    call = calls[0]
    assert call["url"] == "https://speech.example.cognitiveservices.azure.com/speechtotext/transcriptions:transcribe"
    assert call["params"] == {"api-version": "2025-10-15"}
    assert call["headers"] == {"Ocp-Apim-Subscription-Key": "test-key"}
    assert '"enhancedMode": {"enabled": true, "model": "MAI-Transcribe-2.5"}' in call["definition"]
    assert '"locales": ["en-US"]' in call["definition"]


class _FakeAudio:
    def __init__(self, log):
        self.speech = self
        self.transcriptions = self
        self._log = log

    def create(self, **kwargs):
        self._log.append(kwargs)
        if "voice" in kwargs:
            return io.BytesIO(b"mp3-bytes")
        return type("Result", (), {"text": " Dictated words. "})()


def test_openai_audio_uses_the_connection(tmp_path, monkeypatch):
    log = []
    clients = []

    def fake_client(endpoint, settings):
        clients.append(endpoint["id"])
        return type("Client", (), {"audio": _FakeAudio(log)})()

    monkeypatch.setattr(speech, "_openai_audio_client", fake_client)
    monkeypatch.setattr(speech, "_hydrate", lambda binding: binding.endpoint)

    tts = ModelBinding("text_to_speech", {"endpoint_id": "aoai", "model_id": "tts", "provider": "aoai"}, AOAI_ENDPOINT, TTS)
    clip = speech.synthesize_with_speech_model(tts, {}, "Read this.", "nova", 1.2, "hd")
    assert clip.audio == b"mp3-bytes" and clip.voice == "nova" and clip.quality is None
    assert log[0]["model"] == "tts" and log[0]["voice"] == "nova" and log[0]["input"] == "Read this."

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF....WAVE")
    stt = ModelBinding("transcription", {"endpoint_id": "aoai", "model_id": "stt", "provider": "aoai"}, AOAI_ENDPOINT, TRANSCRIBE)
    assert speech.transcribe_with_speech_model(stt, {}, str(audio), "recording.wav", "audio/wav", "en-US") == ["Dictated words."]
    assert log[1]["model"] == "stt" and log[1]["language"] == "en"
    assert clients == ["aoai", "aoai"]


def test_selections_follow_saved_connections_and_gate_live_dictation():
    settings = {
        "model_endpoints": [SPEECH_ENDPOINT, AOAI_ENDPOINT],
        "text_to_speech_model_selection": {"endpoint_id": "speech", "model_id": "MAI-Voice-2.1", "provider": "azure_speech"},
        "transcription_model_selection": {"endpoint_id": "aoai", "model_id": "stt", "provider": "aoai"},
    }
    assert speech.resolve_speech_binding(settings, "text_to_speech").model["id"] == "MAI-Voice-2.1"
    assert speech.resolve_speech_binding({}, "text_to_speech") is None, "No selection keeps the Speech settings"

    updates, notices = speech.reresolve_speech_selections(settings, [SPEECH_ENDPOINT])
    assert updates == {"transcription_model_selection": {"endpoint_id": "", "model_id": "", "provider": ""}}
    assert "transcription" in notices

    live = {"enable_speech_to_text_input": True, "speech_service_endpoint": "https://speech.example"}
    assert live_dictation_not_configured_reason(live) is None
    assert live_dictation_not_configured_reason({**live, "transcription_model_selection": settings["transcription_model_selection"]}) == "transcription_model_selected"


def test_routes_and_admin_are_wired():
    tts = _read("application/single_app/route_backend_tts.py")
    assert "resolve_speech_binding(settings, TEXT_TO_SPEECH_CAPABILITY)" in tts
    assert "response.headers['X-TTS-Quality'] = clip.quality or 'none'" in tts
    assert '"supports_quality": supports_quality' in tts
    route = _read("application/single_app/route_backend_speech.py")
    assert "resolve_speech_binding(settings, TRANSCRIPTION_CAPABILITY)" in route
    assert "== 'transcription_model_selected'" in route
    models = _read("application/single_app/route_backend_models.py")
    assert "if provider == AZURE_SPEECH_PROVIDER:" in models

    fields = _read("application/single_app/admin_settings_fields.py")
    for key, component in (("text_to_speech_model_selection", "text-to-speech-model-selection"),
                           ("transcription_model_selection", "transcription-model-selection")):
        assert f'"key": "{key}"' in fields and f'"component": "{component}"' in fields
    page = _read("application/v2_ui/src/pages/AdminSettingsPage.tsx")
    assert "case 'text-to-speech-model-selection':" in page and "case 'transcription-model-selection':" in page
    connections = _read("application/v2_ui/src/lib/modelConnections.ts")
    assert "value: 'azure_speech'" in connections
    editor = _read("application/v2_ui/src/components/admin/ModelConnectionsManager.tsx")
    assert "option.value !== 'azure_speech' || adapter.scope.kind === 'admin'" in editor, (
        "Azure Speech connections are offered only in the admin AI Connections list"
    )
    capsule = _read("application/v2_ui/src/components/chat/SpeechCapsule.tsx")
    assert "{progress.quality ? (" in capsule, "A single-quality voice shows no HD/SD label"
    v2 = _read("application/single_app/route_backend_v2.py")
    # The image migration notice ("Image generation is managed through AI Connections.") belongs
    # to the image picker only, not under the speech pickers (fixed in 1.0.302).
    assert 'else settings.get(MIGRATION_NOTICE_KEY) if capability == "image_generation"' in v2
    assert '"spoken_replies": {' in v2 and "reresolve_speech_selections(settings, saved_endpoints)" in v2
    classic = _read("application/single_app/route_frontend_admin_settings.py")
    assert "reresolve_speech_selections(settings, parsed_model_endpoints)" in classic
