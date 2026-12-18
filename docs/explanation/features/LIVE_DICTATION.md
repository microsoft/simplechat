# Live Dictation

## Overview

Voice input is now live. As the user speaks, words appear in the box they are dictating into,
and the box stays editable the whole time: they can click anywhere, fix a word, or type a
sentence of their own while dictation carries on. Words still being recognized are drawn in a
lighter color until they are final. One shared implementation serves the React chat composer,
Ask AI, and the classic chat and form fields.

**Version implemented:** 1.0.299

**Dependencies:** Azure Speech (the existing Speech resource), the Speech SDK for JavaScript
(`microsoft-cognitiveservices-speech-sdk` 1.53.0, loaded on first use), the existing
`/api/speech/transcribe-chat` route as the fallback.

## Technical Specifications

### Architecture

```
Browser                                              Server
───────                                              ──────
useDictation (React) / liveDictationClassic (Flask pages)
  │  text session: liveDictation.ts
  │  engines: dictationEngines.ts
  │
  ├─ live engine ── GET /api/speech/token ─────────► issue_live_transcription_session()
  │      │                                             key: exchange at /sts/v1.0/issueToken
  │      └─ WebSocket to Azure Speech (token only)     MI: opt-in Entra token (see below)
  │
  └─ upload engine ─ POST /api/speech/transcribe-chat (unchanged; Fast Transcription, SDK fallback)
```

- **Text session** (`application/v2_ui/src/lib/liveDictation.ts`, pure functions). Dictation is
  anchored at the caret where it started. Interim results replace a provisional run in place;
  final results commit there and move the anchor past them. Every user edit is diffed against the
  last known text (the caret settles ambiguous diffs) and carried through:
  - edits elsewhere only shift the dictated ranges and are never overwritten;
  - typing at the anchor keeps typed words before the next dictated words;
  - editing inside the provisional run hands it to the user, and the final result skips the words
    they took over, so nothing is written twice;
  - Stop drops the provisional run; Cancel removes only the dictated ranges still in the box.
- **Engines** (`application/v2_ui/src/lib/dictationEngines.ts`). Both take the open microphone
  stream and report `onInterim` / `onFinal` / `onLevel` / `onError` / `onEnded`.
  - *Live*: Speech SDK continuous recognition in dictation mode over `AudioConfig.fromStreamInput`,
    so the meter and recognizer share one microphone prompt. The token is renewed before it
    expires. Stop asks the service to finish the utterance in flight and waits up to 2.5 s.
    If the connection drops before any words arrive, the hook carries on with the upload engine
    on the same microphone stream, and the next few minutes of attempts go straight to upload.
    A drop after words arrived keeps them and ends the session with a short message.
  - *Upload*: the previous behavior, moved out of `VoiceInput.tsx` unchanged: 16 kHz WAV segments
    cut at natural pauses, transcribed in order, with Retry for a failed clip.
- **Hook** (`application/v2_ui/src/lib/useDictation.ts`). Owns the session, the engine, the
  microphone, caret preservation after its own writes, and Escape in the box.
- **Classic entry** (`application/v2_ui/src/classic/liveDictationClassic.ts`). The V2 build emits
  it at the fixed path `static/v2/classic/live-dictation.js`; `base.html` publishes the URL as
  `window.simplechatLiveDictationUrl`, and `form-voice-input.js` loads it on first use
  (`window.SimpleChatVoiceInput.loadLiveDictation`). The SDK is a separate chunk (about 89 KB gzip)
  loaded only when someone dictates, and warmed when the pointer reaches a microphone button.

### API

`GET /api/speech/token` (`route_backend_speech.py`), `@swagger_route(security=get_auth_security())`,
`@login_required`, `@user_required`, `Cache-Control: no-store`.

| Status | Body |
| --- | --- |
| 200 | `{"success": true, "provider": "azure_speech", "token", "region", "host", "locale", "expires_in"}` |
| 403 | Voice input is off (`enable_speech_to_text_input`). |
| 503 | `{"success": false, "reason": "<code>"}`; the browser records and uploads instead. |

Reason codes: `region_missing`, `key_missing`, `token_exchange_failed`, `custom_cloud`,
`managed_identity_not_enabled`, `resource_id_missing`.

The key never leaves the server. `host` is set for US Government
(`wss://<region>.stt.speech.azure.us`); a custom cloud has no derivable browser host and uses
the upload path. The region comes from **Location**, or from a regional endpoint host.

`functions_live_dictation.issue_live_transcription_session()` is the provider seam: it returns a
provider-tagged session, and `startLiveEngine` branches on `provider`. A later transcription
provider adds a branch in each place without changing the route or the hook.

### Managed identity

Managed identity has no token exchange for Speech: the only browser credential is the Entra
token itself (`aad#<resourceId>#<token>`), and its audience is every Azure AI resource the app's
identity holds a role on, Azure OpenAI included. A user could lift it from the browser and call
those resources directly for its lifetime. Live dictation therefore stays off for managed
identity unless the setting `speech_live_dictation_allow_entra_token` is true (default false, no
admin control yet). Those deployments keep the upload path.

### Configuration

| Setting | Effect |
| --- | --- |
| `enable_speech_to_text_input` | Gates the controls, the token route and the upload route. |
| `speech_service_authentication_type` | `key` enables live dictation; `managed_identity` keeps upload unless allowed below. |
| `speech_service_location` | Region for the browser; required with a custom-domain endpoint. |
| `speech_service_locale` | Recognition language. |
| `speech_live_dictation_allow_entra_token` | Opt-in for live dictation with managed identity (default false). |

### File structure

| File | Change |
| --- | --- |
| `application/single_app/functions_live_dictation.py` | New: token issuing seam. |
| `application/single_app/route_backend_speech.py` | New `GET /api/speech/token`. |
| `application/single_app/functions_settings.py` | Default for `speech_live_dictation_allow_entra_token`. |
| `application/v2_ui/src/lib/liveDictation.ts` | New: text session. |
| `application/v2_ui/src/lib/dictationEngines.ts` | New: live and upload engines, token cache. |
| `application/v2_ui/src/lib/useDictation.ts` | New: the hook every React box uses. |
| `application/v2_ui/src/classic/liveDictationClassic.ts` | New: classic pages' entry. |
| `application/v2_ui/src/components/chat/VoiceInput.tsx` | Now presentational, takes `dictation`. |
| `application/v2_ui/src/components/chat/ComposerHighlight.tsx`, `ComposerEditor.tsx` | Provisional run drawn muted (colour only, so layout is unchanged). |
| `application/v2_ui/src/components/chat/Composer.tsx`, `AssistThread.tsx` | Use `useDictation`. |
| `application/v2_ui/vite.config.ts` | Second entry at a fixed path. |
| `application/single_app/static/js/chat/chat-speech-input.js`, `static/css/chat-speech-input.css` | Live mode in classic chat. |
| `application/single_app/static/js/form-voice-input.js`, `templates/base.html` | Live mode in classic form fields. |

## Usage

### Enable

Turn on **Voice input (speech-to-text)** and configure the Speech resource with key
authentication. Set **Location** if the endpoint is a custom domain.

### React chat composer and Ask AI

Click the microphone. The recording pill shows the level and time; words stream into the box.
Click into the box to edit at any time. **Check** finishes (the utterance in flight is
delivered), **x** cancels and removes only the dictated words, **Esc** in the box stops at once
and keeps what is final.

### Classic chat

The message box stays visible. The microphone becomes a stop button with a small **x** beside it.
Clicking the microphone again finishes and starts the voice-turn auto-send countdown, which sends
with `responseModality: 'voice'` as before. **Esc** stops without sending; **x** removes the
dictated words.

### Classic form fields

Free-text fields that append (descriptions, instructions, abstracts) dictate live; click the
button again to finish, or press **Esc** in the field. Name, tag and keyword fields, fields with a
custom editor, and every field when live recognition is unavailable record and upload as before.

## Testing and Validation

- `functional_tests/test_v2_live_dictation_logic.mjs` runs the real `liveDictation.ts` and the
  token cache in `dictationEngines.ts`: insertion at the caret, in-place interim replacement,
  edits elsewhere, typing at the anchor, editing the provisional run, Stop, Cancel, caret mapping,
  repeated-space diffs, token reuse, refusal caching and network retry.
- `functional_tests/test_live_dictation_token_route.py`: key exchange (key never returned),
  failures, region derivation, US Government host, custom cloud, managed-identity opt-in, and the
  route's decorators, `no-store`, 403 and 503 responses.
- `functional_tests/test_classic_live_dictation_wiring.py`: classic loaders, live-before-upload
  order, voice turn kept, fixed build path.
- `functional_tests/test_v2_voice_dictation_and_ask_ai.py`: updated for the shared hook.
- Checked in a browser with the real hook, `VoiceInput`, editor backdrop and classic form helper
  against a scripted recognizer: streaming words, muted provisional run, typing at the start of
  the box mid-dictation (kept, caret unmoved), Check delivering the utterance in flight, Esc,
  Cancel restoring only the user's text.

### Limitations

- Not yet exercised against a live Azure Speech resource and real microphone in this change.
- A plain classic textarea cannot draw part of its text muted, so classic pages show interim words
  in the normal color.
- Audio spoken in the moment between the click and the service confirming the session (typically
  under a second; less once the SDK and token are warmed by hover) is not recognized.
- Managed identity keeps the upload path unless explicitly allowed (see above).
