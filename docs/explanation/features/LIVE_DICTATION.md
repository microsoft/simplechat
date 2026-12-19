# Live Dictation

## Overview

Voice input is now live. As the user speaks, words appear in the box they are dictating into,
and the box stays editable the whole time: they can click anywhere, fix a word, or type a
sentence of their own while dictation carries on. Words still being recognized are drawn in a
lighter color until they are final. One shared implementation serves the React chat composer,
Ask AI, and the classic chat and form fields.

Recognition runs through SimpleChat. The browser streams the microphone to SimpleChat over a
WebSocket, and SimpleChat recognizes it with the Speech resource it is already configured for,
using its own key or managed identity. The browser never connects to Azure Speech and never
receives a Speech credential, so live dictation works where Speech is reachable only on a
private network.

**Version implemented:** 1.0.299

**Dependencies:** Azure Speech (the existing Speech resource), the Azure Speech SDK for Python
(already a dependency), `websockets` 15.0.1 (already pinned; its sans-I/O protocol does the
WebSocket framing), App Service **Web sockets** on, and the existing
`/api/speech/transcribe-chat` route as the fallback. No new package, Python or npm.

## Technical Specifications

### Architecture

```
Browser                                         SimpleChat (one hub thread per worker process)
───────                                         ──────────────────────────────────────────────
useDictation (React) / liveDictationClassic (Flask pages)
  │  text session: liveDictation.ts
  │  engines: dictationEngines.ts
  │
  ├─ live engine                                GET /api/speech/live  (WebSocket upgrade)
  │    mic → 16 kHz PCM, 250 ms messages ─────►   WsgiWebSocket (functions_wsgi_websocket.py)
  │    {"type":"stop"} / {"type":"cancel"} ───►   LiveDictationHub → LiveDictationRun (functions_live_dictation.py)
  │    ◄── ready / interim / final / done ────     AzureSpeechLiveSession: push stream,
  │                                                 continuous recognition, dictation mode,
  │                                                 _get_speech_config (key or managed identity)
  │                                                         │ private network
  │                                                         ▼
  │                                                    Azure Speech
  │
  └─ upload engine ─ POST /api/speech/transcribe-chat (unchanged; Fast Transcription, SDK fallback)
```

#### Why one WebSocket

A live session is a recognizer object in one server process. App Service runs SimpleChat on
several instances without session affinity (`clientAffinityEnabled: false`), and each instance
runs several gunicorn worker processes (`GUNICORN_WORKERS`, default 2). Sending the audio as
POSTs and reading results from a separate event stream would need every request to reach the
same process, which affinity cannot promise even when it is on, because affinity picks an
instance, not a process. A WebSocket is one TCP connection to one process for its whole life, so audio in and words out can never land on different processes. There is
nothing to route and nothing to fail over: if the connection cannot be made or drops, the
browser records and uploads instead.

#### Server

- **WebSocket on WSGI** (`functions_wsgi_websocket.py`). SimpleChat is a WSGI app. Gunicorn's
  threaded worker and the Werkzeug development server both expose the client socket in the
  request environ (`gunicorn.socket`, `werkzeug.socket`), so the route completes the handshake on
  that socket with the `websockets` sans-I/O `ServerProtocol` and exchanges frames directly, the
  same arrangement flask-sock uses. The route returns a response that tells the server the
  connection was taken over (gunicorn closes its handle quietly; the development server is told
  the connection dropped). The route is an ordinary authenticated GET until it answers 101, so
  the usual decorators apply.
- **One hub thread per process** (`LiveDictationHub`). A session must not hold a request thread
  while the user talks, or a few dictating users would use up gunicorn's threads (default 16 per
  process). The request thread authenticates, completes the handshake and starts recognition
  (the one slow step), then calls `hand_off`, which takes the connection's own handle on the
  socket, and gives the session to the hub. Gunicorn closes only its own handle when the
  request returns, so the connection stays open, and the request thread goes back to serving.
  The hub waits on every live socket at once (`selectors`), and each turn feeds audio to
  recognizers, relays their events and applies the limits. Recognizer callbacks run on the
  Speech SDK's threads and only queue events. Closing a recognizer can block, so sessions that
  end are closed on a pool of 4 threads, and the recognizer is closed on every way out
  (`stop_continuous_recognition` and `disconnect_all` on each signal). The development server,
  and TLS terminated by gunicorn itself, cannot hand a connection over; there the request thread
  drives the session with the same state machine (`LiveDictationRun`, `drive_live_dictation`).
- **Worker recycling.** Gunicorn does not wait for sessions on the hub, so `gunicorn.conf.py`'s
  `worker_exit` hook calls `drain_live_dictation_sessions()`: each open session delivers the words
  in flight and sends `done` (up to 6 s) before the worker goes.
- **Provider seam** (`open_live_transcription_session`). Returns an object with
  `start / write / end_audio / stopped / close` that reports through `emit`. A later
  transcription provider adds a branch here; the route, the loop and the browser are unchanged.
- **Limits** (`LiveSessionLimiter`, process-local). Two sessions per user and 64 per worker
  process (128 per instance at the default two workers); set
  `SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS` to change the process limit. The cap guards the Speech
  SDK's per-recognizer cost, measured at about 0.6 MB and 3 native threads each, and leaves
  room for connections landing unevenly between workers (50 sessions split 35/15 in testing).
  Over a limit the route answers 429 before the upgrade and the browser records and uploads.
  A browser that stops reading for 5 s is dropped, so one stuck connection cannot hold up the
  hub.

| Limit | Value | What happens |
| --- | --- | --- |
| Session length | 180 s | Server sends `limit`, finishes the utterance, sends `done`. |
| Idle | 10 s without audio | Browser has gone; server finishes and closes. |
| Finish | 4 s | Stop waits this long for the utterance in flight. |
| Message size | 64 KB (2 s of audio) | Larger messages end the session with an error. |

#### Browser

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
  - *Live*: captures with Web Audio, resamples to 16 kHz, converts to 16-bit PCM and sends
    250 ms messages (`PcmBatcher`). Capture starts at the click; audio said while the connection
    opens is held (up to 10 s) and sent once the server is ready, so the first words count. Stop
    sends the last partial message and `stop`, then waits up to 5 s for `done`. Cancel sends
    `cancel` and closes.
  - *Upload*: the previous behavior, unchanged: 16 kHz WAV segments cut at natural pauses,
    transcribed in order, with Retry for a failed clip.
- **Fallback**. A refused or failed connection (voice input off, over a limit, web sockets off,
  a gateway that blocks them, recognition that cannot start, or no `ready` within 5 s) starts the
  upload engine on the same microphone stream, and later attempts go straight to upload for five
  minutes. A drop after recognition started but before any words also hands over to upload; a
  drop after words arrived keeps them and ends with a short message.
- **Hook** (`application/v2_ui/src/lib/useDictation.ts`). Owns the session, the engine, the
  microphone, caret preservation after its own writes, and Escape in the box.
- **Classic entry** (`application/v2_ui/src/classic/liveDictationClassic.ts`). The V2 build emits
  it at the fixed path `static/v2/classic/live-dictation.js`; `base.html` publishes the URL as
  `window.simplechatLiveDictationUrl`, and `form-voice-input.js` loads it on first use
  (`window.SimpleChatVoiceInput.loadLiveDictation`).

### API

`GET /api/speech/live` (`route_backend_speech.py`), a WebSocket handshake;
`@swagger_route(security=get_auth_security())`, `@login_required`, `@user_required`, and the
same-origin boundary for state-changing GETs (`GET_STATE_CHANGING_PATH_PREFIXES` in `app.py`),
so another site cannot open a session with the user's cookie.

| Status | Meaning |
| --- | --- |
| 101 | Upgraded; the session runs on the socket. |
| 400 | Not a WebSocket request, or the server cannot take over the socket. |
| 403 | Voice input is off (`enable_speech_to_text_input`). |
| 429 | Too many live sessions for this user or this process. |

Messages:

| Direction | Message | Meaning |
| --- | --- | --- |
| browser → server | binary | 16 kHz mono 16-bit little-endian PCM, about 250 ms |
| browser → server | `{"type":"stop"}` | Finish: deliver the utterance in flight. |
| browser → server | `{"type":"cancel"}` | Stop at once. |
| server → browser | `{"type":"ready"}` | Recognition started. |
| server → browser | `{"type":"interim","text":…}` | Hypothesis for the utterance in progress. |
| server → browser | `{"type":"final","text":…}` | Final text for an utterance (`""` if nothing was heard). |
| server → browser | `{"type":"limit"}` | Session length reached; finishing. |
| server → browser | `{"type":"error","reason":…}` | Recognition failed or ended; the server closes. |
| server → browser | `{"type":"done"}` | Finished; the server closes. |

Error reasons: `endpoint_missing`, `start_failed`, `recognition_failed`, `recognition_stopped`,
`message_too_large`.

### Admin connection test

**Test live dictation** sits in the Voice section of both admin pages (the V2 pane's
`live-dictation-connection-test` component and the classic Audio and Video pane). Both use
`application/v2_ui/src/lib/liveDictationProbe.ts`; the classic page gets it through the classic
live dictation module (`window.SimpleChatLiveDictation.probe`).

1. `GET /api/admin/speech/live-check` (admin only) says whether the saved settings let live
   dictation run: `{"configured": bool, "reason": "speech_input_off" | "endpoint_missing" | null}`.
2. If they do, the browser opens a WebSocket to `GET /api/admin/speech/live-probe` (admin only,
   same decorators and same-origin boundary as the live route). The server sends `ready`, answers
   one `{"type":"ping"}` with `pong` and closes: no Speech session, no audio, 1 KB messages,
   5 s to ping.
3. The result is **Connected**, **Blocked** (refused, closed, or no `pong` within 8 s; the
   portal and gateway steps are shown with **Test again**), or **Not configured**. The last result
   is kept in memory for the page session only.

The test runs from the admin's browser rather than reading App Service through Azure Resource
Manager, which would need management permissions and would miss a gateway that blocks
WebSockets.

### Configuration

| Setting | Effect |
| --- | --- |
| `enable_speech_to_text_input` | Gates the controls, the live route and the upload route. |
| `speech_service_endpoint`, `speech_service_authentication_type`, `speech_service_key`, `speech_service_resource_id` | The same Speech configuration the upload path uses (`_get_speech_config`). Key and managed identity both work. |
| `speech_service_locale` | Recognition language. |
| App Service **Web sockets** | Must be on. New deployments turn it on (`webSocketsEnabled` in Bicep, `websockets_enabled` in Terraform, `--web-sockets-enabled` in the Azure CLI deployer). A gateway in front of SimpleChat must pass WebSockets too (API Management needs a WebSocket API; Application Gateway passes them by default). |
| `SIMPLECHAT_LIVE_DICTATION_MAX_SESSIONS` | Optional environment variable: live sessions per worker process. |

### File structure

| File | Change |
| --- | --- |
| `application/single_app/functions_wsgi_websocket.py` | New: WebSocket on a WSGI route. |
| `application/single_app/functions_live_dictation.py` | New: session loop, Azure Speech session, provider seam, limits. |
| `application/single_app/route_backend_speech.py` | New `GET /api/speech/live`. |
| `application/single_app/app.py` | Same-origin boundary for the handshakes. |
| `application/v2_ui/src/lib/liveDictationProbe.ts` | New: the admin connection test. |
| `application/v2_ui/src/components/admin/LiveDictationConnectionTest.tsx`, `pages/AdminSettingsPage.tsx`, `admin_settings_fields.py` | **Test live dictation** in the V2 admin pane. |
| `application/single_app/templates/admin/_panes/audio-video.html`, `static/js/admin/admin_live_dictation_test.js`, `templates/admin_settings.html` | **Test live dictation** on the classic admin page. |
| `application/v2_ui/src/lib/liveDictation.ts` | New: text session. |
| `application/v2_ui/src/lib/dictationEngines.ts` | New: streaming and upload engines. |
| `application/v2_ui/src/lib/useDictation.ts` | New: the hook every React box uses. |
| `application/v2_ui/src/classic/liveDictationClassic.ts` | New: classic pages' entry. |
| `application/v2_ui/src/components/chat/VoiceInput.tsx` | Now presentational, takes `dictation`. |
| `application/v2_ui/src/components/chat/ComposerHighlight.tsx`, `ComposerEditor.tsx` | Provisional run drawn muted (color only, so layout is unchanged). |
| `application/v2_ui/src/components/chat/Composer.tsx`, `AssistThread.tsx` | Use `useDictation`. |
| `application/v2_ui/vite.config.ts` | Second entry at a fixed path; the dev proxy passes WebSockets. |
| `application/single_app/static/js/chat/chat-speech-input.js`, `static/css/chat-speech-input.css` | Live mode in classic chat. |
| `application/single_app/static/js/form-voice-input.js`, `templates/base.html` | Live mode in classic form fields. |
| `deployers/bicep`, `deployers/terraform`, `deployers/azurecli` | Web sockets on. |

## Usage

### Enable

Turn on **Voice input (speech-to-text)** with the Speech resource configured (key or managed
identity). In an existing deployment, turn on **Web sockets** for the App Service
(**Configuration** > **General settings**), and make sure any gateway in front of SimpleChat
passes WebSocket connections. Without them, voice input records and uploads as before. Then
select **Test live dictation** in the Voice section of Admin Settings to confirm.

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

- `functional_tests/test_live_dictation_streaming.py`: the WebSocket adapter over a real socket
  pair (handshake, binary and text frames, close, gunicorn takeover); the session loop with a
  scripted recognizer (interim and final relayed, Stop finishing the utterance, Cancel, idle
  timeout, session length, dropped connection, slow finish, start failure, recognition that
  ends on its own, oversized messages, recognizer always closed); the provider using the
  server's Speech config; per-user and per-process limits; the route's decorators, gating and
  same-origin boundary; the removed token route and setting; deployers turning on web sockets.
- `functional_tests/test_v2_live_dictation_logic.mjs` runs the real `liveDictation.ts` and
  `dictationEngines.ts` in Node: the text session (insertion at the caret, in-place interim
  replacement, edits elsewhere, typing at the anchor, editing the provisional run, Stop, Cancel,
  caret mapping, repeated-space diffs), PCM framing and the socket URL, and the live engine
  against fake Web Audio and a fake socket (audio held until ready, streaming, Stop, Cancel,
  refusal, start failure, early and late drops, session limit).
- The admin connection test: `test_live_dictation_streaming.py` covers the probe loop (ping,
  timeout, drop), the not-configured reasons, the routes' admin gating, decorators and
  same-origin boundary, `admin_required` refusing a non-admin, and both pages' wiring;
  `test_v2_live_dictation_logic.mjs` runs `probeLiveDictation` for connected, refused, silent
  proxy, not configured and failed check. Checked in a browser on the classic pane against the
  real probe loop: Connected, Blocked with steps, and Not configured.
- `functional_tests/test_classic_live_dictation_wiring.py`: classic loaders, live-before-upload
  order, voice turn kept, fixed build path.
- `functional_tests/test_v2_voice_dictation_and_ask_ai.py`: updated for the shared hook.
#### Before and after: one instance at the default gunicorn settings

Gunicorn 25 `gthread` with the repository's `gunicorn.conf.py` defaults (2 workers × 16 request
threads, one instance) and a scripted recognizer that answers each audio message at once, so the
numbers measure SimpleChat rather than Azure Speech. N people each dictate for 14 s. While they
talk, 80 chat-shaped requests (a little CPU, then 300 ms waiting, the way a chat turn waits on
the model) run in 4 bursts of 20 at once. Latency is per chat request.

| People dictating | Before: live (rest record and upload) | Before: chat p50 / p95 | After: live | After: chat p50 / p95 |
|---:|---:|---:|---:|---:|
| 0 | 0 | 313 / 656 ms | 0 | 313 / 672 ms |
| 8 | 8 | 312 / 547 ms | 8 | 313 / 563 ms |
| 20 | 8 (12 refused) | 313 / 499 ms | **20** | 312 / 625 ms |
| 50 | 8 (42 refused) | 313 / 531 ms | **50** | 312 / 477 ms |
| 100 | 8 (92 refused) | 312 / 609 ms | **100** | 312 / 657 ms |

- **Before**, each session held a request thread, so the cap was a quarter of the threads: 4 per
  worker, **8 per instance**. Chat stayed fast because the cap kept sessions from taking more
  threads, but everyone past the eighth recorded and uploaded instead of seeing words live.
- **What the cap protected against.** The same before-code with no cap: at 20 sessions chat p95
  rose to 1.5 s; at 50 and 100, sessions filled all 32 threads, chat p95 reached **11.1 s**, and
  the sessions that could not get a thread (18 of 50, 68 of 100) never started.
- **After**, sessions run on one hub thread per worker: **100 at once** on one instance (the
  per-process cap of 64 allows 128), every one got all its words, and chat p50 / p95 stayed
  within the no-dictation baseline at every N. Chat latency is the 300 ms model wait plus
  queuing behind the other 19 requests in the burst; the hub adds nothing measurable.
- No session or chat request failed in any run.

Other checks:

- Load under gunicorn 25 (`gthread`, 2 workers, only **4** request threads each) with a scripted
  recognizer: **50** and **100** browsers dictating at once, every one completed with all its
  words; the busier process held 55 sessions with 10 Python threads in all, and ordinary requests
  were answered in 63 ms or less throughout. With `max_requests` forcing both workers to recycle
  mid-session, all 6 open sessions received their last words and `done`.
- `test_live_dictation_streaming.py` also runs 50 sessions on one hub over real sockets (one
  thread, Stop and Cancel, disconnects, drain).
- End to end under gunicorn 25 (`gthread`, 2 workers) and the Werkzeug development server with a
  real WebSocket client and a scripted recognizer: stream and Stop, Cancel, idle timeout, the
  per-user 429, and the worker serving ordinary requests afterwards.
- The real Azure Speech session code against an invalid key: it starts, reports
  `recognition_stopped`, and leaves no SDK threads behind.
- Earlier in this change, checked in a browser with the real hook, `VoiceInput`, editor backdrop
  and classic form helper against a scripted recognizer: streaming words, muted provisional run,
  typing at the start of the box mid-dictation, Check, Esc, and Cancel.

### Limitations

- Not yet exercised against a live Azure Speech resource with a real microphone.
- The benchmark uses a scripted recognizer on one machine; real Speech adds network time per
  session but no request-thread time, since recognizer callbacks run on SDK threads.
- The per-recognizer cost was measured with recognizers connecting rather than recognizing;
  a streaming session may use a little more.
- A recycling worker gives open sessions up to 6 s to finish; a session cut off by a crash ends
  with the browser keeping the words it has.
- A plain classic textarea cannot draw part of its text muted, so classic pages show interim words
  in the normal color.
- Existing deployments need App Service web sockets turned on before dictation is live; until
  then voice input records and uploads.
