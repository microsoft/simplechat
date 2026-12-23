# Choosing Speech and Transcription Models in AI Connections

## Overview

Administrators can choose which model reads replies aloud and which model transcribes recorded
dictation, from the AI Connections they already manage, instead of the Azure Speech resource in
Voice settings. A new **Azure Speech** connection type brings Microsoft's MAI speech models into AI
Connections: MAI-Voice for spoken replies and MAI-Transcribe for dictation. OpenAI audio
deployments on Azure OpenAI or Foundry connections (for example `gpt-4o-mini-tts` and
`gpt-4o-transcribe`) can be chosen too. Speech models are used only for speech; they never appear
in the chat, image or embedding defaults.

**Version:** 1.0.300
**Implemented in:** 1.0.300
**Dependencies:** AI Connections (shared capability selections), Azure Speech or Foundry resource
for MAI models (preview, selected regions), Azure OpenAI or Foundry for OpenAI audio deployments

## Technical Specifications

### Architecture

| Piece | Role |
| --- | --- |
| `functions_speech_capabilities.py` (base band) | The `text_to_speech` and `transcription` capabilities, the `azure_speech` provider, the MAI models it offers, which speech job a model does (`speech_model_kind`), and the HD/SD mapping for MAI voices. No Azure, Flask or settings imports. |
| `functions_ai_connections.py` | Registers both capabilities (`CAPABILITY_DEFINITIONS`) with support resolvers and providers `azure_speech`, `aoai`, `aifoundry`, `new_foundry`. Any speech-only model is refused for chat, images and embeddings. |
| `functions_speech_connections.py` (services band) | Resolves a selection to a binding, hydrates credentials from Key Vault at the point of use, and calls the model: Speech SDK for MAI voices, the fast transcription API with enhanced mode for MAI-Transcribe, and the OpenAI `audio.speech` / `audio.transcriptions` routes for OpenAI deployments. Also re-checks saved selections when connections change. |
| `route_backend_tts.py` | `/api/chat/tts` and `/api/chat/tts/voices` use the selected spoken-replies model when there is one. |
| `route_backend_speech.py`, `functions_live_dictation.py` | `/api/speech/transcribe-chat` uses the selected transcription model. With one selected, the live dictation socket answers 409 and voice input records and uploads; the admin test reports `transcription_model_selected`. |
| `route_backend_models.py` | Model discovery for an Azure Speech connection returns the MAI models. |
| V2: `CapabilityModelPicker`, `ModelConnectionsManager`, `modelConnections.ts`, `capabilityModels.ts` | Two pickers in Admin Settings > Voice; the Azure Speech provider (admin AI Connections only) with Region and Resource ID fields. |
| V2: `SpeechCapsule`, `VoiceReplyControl`, `VoiceAudioCards`, `speechPlayback.ts` | Hide the HD/SD label and quality choice when the spoken-replies model has a single quality. |

### Models

| Connection | Spoken replies | Dictation transcription |
| --- | --- | --- |
| Azure Speech (`azure_speech`) | `MAI-Voice-2.1`: voice name `<persona>:MAI-Voice-2.1` for HD and `<persona>:MAI-Voice-2.1-Flash` for SD. The persona comes from the user's chosen voice (for example `en-US-Andrew:DragonHDLatestNeural` reads as `en-US-Andrew`), or `en-US-Harper`. | `MAI-Transcribe-2.5`, `MAI-Transcribe-2`: `POST {endpoint}/speechtotext/transcriptions:transcribe?api-version=2025-10-15` with `definition.enhancedMode = {"enabled": true, "model": ...}`. |
| Azure OpenAI / Foundry | Deployments named like `gpt-…-tts` or `tts-1`: OpenAI voices (alloy, ash, ballad, coral, echo, fable, nova, onyx, sage, shimmer, verse); one quality. | Deployments named like `gpt-…-transcribe` or `whisper`. |

### Azure Speech connection record

```json
{
  "provider": "azure_speech",
  "connection": {
    "endpoint": "https://my-speech.cognitiveservices.azure.com",
    "region": "eastus",
    "resource_id": "/subscriptions/.../providers/Microsoft.CognitiveServices/accounts/my-speech"
  },
  "auth": { "type": "api_key" },
  "models": [{ "id": "MAI-Voice-2.1", "enabled_capabilities": ["text_to_speech"] }]
}
```

A managed identity needs `resource_id` (the Speech SDK token is `aad#<resource_id>#<token>`) and
the Cognitive Services Speech User role. Keys are stored in Key Vault like other connection secrets.

### Configuration

| Setting | Where | Meaning |
| --- | --- | --- |
| `text_to_speech_model_selection` | Admin Settings > Voice (V2), capability-models API | Empty: Azure Speech settings. Otherwise `{endpoint_id, model_id, provider}`. |
| `transcription_model_selection` | Same | Empty: Azure Speech settings and live dictation. |
| `capabilities.spoken_replies.supports_quality` | V2 bootstrap | False when the spoken-replies model is an OpenAI deployment. |

Responses from `/api/chat/tts` carry `X-TTS-Voice` and `X-TTS-Quality` (`hd`, `sd`, or `none` for a
single-quality model). `/api/chat/tts/voices` adds `supports_quality`.

## Usage Instructions

1. In AI Connections, add an **Azure Speech (MAI voices and transcription)** connection (endpoint,
   region, key or managed identity with resource ID), discover models and save; or use an existing
   Azure OpenAI or Foundry connection with an audio deployment.
2. In Admin Settings > Audio & Video > Voice, choose the **Spoken replies model** and/or the
   **Dictation transcription model**. Each saves immediately.
3. To go back to the Speech resource, choose **Azure Speech settings above**.

Every speech call is made by SimpleChat, so the browser still talks only to SimpleChat and
private-network deployments keep working.

## Testing and Validation

- `functional_tests/test_speech_provider_choice.py`: which models serve which job, picker
  catalogs, HD/SD voice names, the MAI-Transcribe request (URL, api-version, enhanced mode,
  locale, key header), OpenAI audio calls through the connection, selection re-checks, live
  dictation gating, and route and admin wiring.
- Updated: `test_ai_connection_defaults_api.py` (transcription is now a real capability),
  `test_ai_connections_capabilities.py` (five capabilities), `test_v2_admin_knowledge_audio_video.py`
  (V2-only fields), `import_layers.json` (two new modules).
- Also passing: AI Connections, admin schema, speech, live dictation, voice replies, logging and
  docs inventory tests; V2 typecheck; the Cosmos boundary check (0 gaps).

### Limitations

- Not yet tried against live MAI or OpenAI audio endpoints. MAI models are in preview, offered in
  selected regions only, and their voice list comes from the Speech resource.
- Audio file transcription (uploaded recordings) keeps using the Speech resource in Voice settings.
- Live dictation runs only on the Speech resource in Voice settings.
- The classic admin page has no pickers for these selections; both interfaces use the saved
  selections at runtime.
