# functions_speech_capabilities.py
"""
Spoken replies and dictation transcription as AI Connection capabilities.

Two capabilities let an administrator choose the model behind speech from the AI Connections
they already manage:

- ``text_to_speech`` reads replies aloud: a MAI voice on an Azure Speech connection, or an
  OpenAI text-to-speech deployment (for example ``gpt-4o-mini-tts``) on an Azure OpenAI or
  Foundry connection.
- ``transcription`` turns recorded dictation into text: MAI-Transcribe on an Azure Speech
  connection, or an OpenAI transcription deployment (for example ``gpt-4o-transcribe``).

Leaving either unselected keeps the Azure Speech settings in Voice settings, which is also the
only path live dictation uses.

``azure_speech`` is a connection type for an Azure Speech (or Foundry) resource. Its models are
speech-only: they are never offered for chat, images or embeddings. MAI models are not separate
deployments; they are chosen per request on the Speech resource, a voice by name suffix and
MAI-Transcribe by the fast transcription API's enhanced mode.

Nothing here imports Flask, Azure SDKs or settings, so the rules can be tested directly.
"""

import re
from collections.abc import Mapping


TEXT_TO_SPEECH_CAPABILITY = "text_to_speech"
TRANSCRIPTION_CAPABILITY = "transcription"
TEXT_TO_SPEECH_SELECTION_KEY = "text_to_speech_model_selection"
TRANSCRIPTION_SELECTION_KEY = "transcription_model_selection"
SPEECH_CAPABILITIES = (TEXT_TO_SPEECH_CAPABILITY, TRANSCRIPTION_CAPABILITY)

AZURE_SPEECH_PROVIDER = "azure_speech"
OPENAI_AUDIO_PROVIDERS = ("aoai", "aifoundry", "new_foundry")
SPEECH_PROVIDERS = (AZURE_SPEECH_PROVIDER,) + OPENAI_AUDIO_PROVIDERS

# MAI models offered on an Azure Speech connection. A MAI voice family is read in HD with its
# full model and in SD with its Flash model; the voice name is "<persona>:<model>".
MAI_VOICE_HD_MODEL = "MAI-Voice-2.1"
MAI_VOICE_SD_MODEL = "MAI-Voice-2.1-Flash"
MAI_TRANSCRIBE_MODELS = ("MAI-Transcribe-2.5", "MAI-Transcribe-2")
DEFAULT_MAI_VOICE_PERSONA = "en-US-Harper"

AZURE_SPEECH_MODELS = (
    {
        "id": MAI_VOICE_HD_MODEL,
        "displayName": "MAI-Voice 2.1 (spoken replies, preview)",
        "kind": TEXT_TO_SPEECH_CAPABILITY,
    },
    {
        "id": MAI_TRANSCRIBE_MODELS[0],
        "displayName": "MAI-Transcribe 2.5 (dictation, preview)",
        "kind": TRANSCRIPTION_CAPABILITY,
    },
    {
        "id": MAI_TRANSCRIBE_MODELS[1],
        "displayName": "MAI-Transcribe 2 (dictation, preview)",
        "kind": TRANSCRIPTION_CAPABILITY,
    },
)

# OpenAI text-to-speech voices, offered when a text-to-speech deployment is the chosen model.
OPENAI_TTS_VOICES = (
    "alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer", "verse",
)
DEFAULT_OPENAI_TTS_VOICE = "alloy"

_NAME_SEPARATORS = re.compile(r"[-_/.:]")


def _name_tokens(name):
    """A model name split at its separators: "gpt-4o-mini-tts" reads as gpt, 4o, mini, tts."""
    return [token for token in _NAME_SEPARATORS.split(name) if token]


def _is_openai_tts_name(name):
    # gpt-4o-mini-tts and similar, or the earlier tts-1 and tts-1-hd.
    tokens = _name_tokens(name)
    if "tts" not in tokens:
        return False
    after = tokens[tokens.index("tts") + 1:]
    return any(token.startswith("gpt") for token in tokens) or (after[:1] == ["1"])


def _is_openai_transcribe_name(name):
    # gpt-4o-transcribe, gpt-4o-mini-transcribe and similar, or whisper.
    tokens = _name_tokens(name)
    if "whisper" in tokens:
        return True
    return "transcribe" in tokens and any(token.startswith("gpt") for token in tokens)


def _model_names(model):
    """Every name a model record is known by, lower-cased: id, deployment and model name."""
    if isinstance(model, str):
        return [model.strip().lower()] if model.strip() else []
    if not isinstance(model, Mapping):
        return []
    names = []
    for field in ("modelName", "deploymentName", "id", "behavior_name"):
        value = model.get(field)
        if isinstance(value, str) and value.strip():
            names.append(value.strip().lower())
    return names


def speech_model_kind(model, provider):
    """
    Which speech job a model does on this connection type: ``text_to_speech``,
    ``transcription`` or None.
    """
    provider = str(provider or "").strip().lower()
    names = _model_names(model)
    if provider == AZURE_SPEECH_PROVIDER:
        if any(name.startswith("mai-voice-") for name in names):
            return TEXT_TO_SPEECH_CAPABILITY
        if any(name.startswith("mai-transcribe-") for name in names):
            return TRANSCRIPTION_CAPABILITY
        return None
    if provider in OPENAI_AUDIO_PROVIDERS:
        if any(_is_openai_tts_name(name) for name in names):
            return TEXT_TO_SPEECH_CAPABILITY
        if any(_is_openai_transcribe_name(name) for name in names):
            return TRANSCRIPTION_CAPABILITY
    return None


def is_speech_only_model(model, provider):
    """An Azure Speech connection's models, and audio models anywhere, never chat or draw."""
    if str(provider or "").strip().lower() == AZURE_SPEECH_PROVIDER:
        return True
    return speech_model_kind(model, provider) is not None


def _support_resolver(capability):
    def resolve(model, provider):
        kind = speech_model_kind(model, provider)
        if kind == capability:
            return {"supported": True, "source": "model", "api": "azure_speech" if provider == AZURE_SPEECH_PROVIDER else "openai_audio"}
        return {
            "supported": False,
            "source": "model",
            "reason": "This model does not read text aloud." if capability == TEXT_TO_SPEECH_CAPABILITY
            else "This model does not transcribe audio.",
        }
    return resolve


text_to_speech_support = _support_resolver(TEXT_TO_SPEECH_CAPABILITY)
transcription_support = _support_resolver(TRANSCRIPTION_CAPABILITY)


def mai_voice_model_for_quality(quality):
    """HD reads with the full MAI voice model, SD with its Flash model."""
    return MAI_VOICE_SD_MODEL if str(quality or "").lower() == "sd" else MAI_VOICE_HD_MODEL


def mai_voice_persona(voice):
    """The persona part of a voice name: "en-US-Harper:MAI-Voice-2.1" reads as "en-US-Harper"."""
    text = str(voice or "").strip()
    if ":" in text:
        text = text.split(":", 1)[0]
    for suffix in ("MultilingualNeural", "Neural"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def mai_voice_name(persona, quality):
    """The voice name to synthesize: a persona at the MAI model for this quality."""
    return f"{mai_voice_persona(persona) or DEFAULT_MAI_VOICE_PERSONA}:{mai_voice_model_for_quality(quality)}"


def is_mai_voice_name(voice):
    return ":mai-voice-" in str(voice or "").lower()


def mai_voice_quality(voice):
    """'sd' for a Flash MAI voice, 'hd' for the full model, None for anything else."""
    if not is_mai_voice_name(voice):
        return None
    return "sd" if str(voice).lower().endswith("-flash") else "hd"


def select_openai_tts_voice(requested):
    """The requested OpenAI voice when it is one, otherwise the default."""
    voice = str(requested or "").strip().lower()
    return voice if voice in OPENAI_TTS_VOICES else DEFAULT_OPENAI_TTS_VOICE


def azure_speech_model_suggestions():
    """The MAI models an Azure Speech connection offers, as connection model records."""
    return [
        {
            "id": item["id"],
            "deploymentName": item["id"],
            "modelName": item["id"],
            "displayName": item["displayName"],
            "enabled": True,
            "isDiscovered": True,
            "supportsChat": False,
            "enabled_capabilities": [item["kind"]],
        }
        for item in AZURE_SPEECH_MODELS
    ]
