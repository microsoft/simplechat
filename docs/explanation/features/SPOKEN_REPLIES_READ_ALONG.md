# Spoken Replies: Sentence Playback, Read-Along and Voice Controls

## Overview

Replies in the V2 interface are read aloud a sentence at a time instead of as one long clip. Speech
starts as soon as the first sentence is ready, the next sentences are fetched while it plays, and
they are scheduled back to back so there is no gap between them. The sentence being read is tinted
on screen, reading can be paused and resumed, and any sentence can be clicked to jump there. A
speaker control beside the microphone, in the chat composer and in every Ask AI panel, turns
automatic reading on or off and sets HD or SD quality, speed and voice without opening Settings.

Automatic reading now waits for a finished reply to reach the screen, so orchestrated answers,
which can arrive several seconds after the run finishes, are spoken.

**Version:** 1.0.298
**Implemented in:** 1.0.298
**Dependencies:** Azure Speech (`enable_text_to_speech`), Web Audio API, CSS Custom Highlight API
(optional; without it reading works and no tint is shown)

## Technical Specifications

### Architecture

| Piece | Role |
| --- | --- |
| `application/v2_ui/src/lib/speechText.ts` | Cleans markdown for speech (headings, list markers, emphasis, link targets, table pipes, code blocks, bare addresses) and splits it into sentences. Short pieces join the next; over-long ones split at a comma near the middle. Also matches each spoken sentence back to the on-screen text by letters and digits only. |
| `application/v2_ui/src/lib/speechPlayback.ts` | The one reader. Fetches the first sentence, prefetches two ahead, decodes each clip and schedules it on one `AudioContext` clock at the end time of the previous one. Pause suspends the clock; Resume resumes it; Seek reschedules from a sentence; switching quality refetches from the current sentence. Exposes `useSpeechProgress(key)` (state, sentence index, sentences, quality). |
| `application/v2_ui/src/lib/useReadAlong.ts` | Registers the current sentence's `Range` with `CSS.highlights` (`speech-reading`, or `speech-paused` while paused). The message DOM is never rewritten. While reading, a click on a sentence calls `seekSpeech`. |
| `application/v2_ui/src/components/chat/SpeechCapsule.tsx` | The Read aloud control: a speaker at rest; while reading, Pause/Resume, Stop, a waveform and the HD (green) / SD (amber) pill. Used by chat messages and Ask AI. |
| `application/v2_ui/src/components/chat/VoiceReplyControl.tsx` | Speaker icon and chevron beside the microphone. Opens upward: Read replies aloud, Quality, Speed, voice name, and a link to Settings. |
| `application/single_app/route_backend_tts.py` | `/api/chat/tts` accepts `quality: "hd" \| "sd"` and returns `X-TTS-Voice` and `X-TTS-Quality` headers. |

### API

`POST /api/chat/tts`

```json
{ "text": "One sentence.", "voice": "en-US-Andrew:DragonHDLatestNeural", "speed": 1.0, "quality": "sd" }
```

- `quality` is optional. With it, the same voice persona is used at that quality: HD prefers the
  persona's `:DragonHDLatestNeural` voice; SD prefers its `MultilingualNeural`, then `Neural`
  voice. When the Speech resource has no voice for that quality, the existing fallback chooses a
  supported voice and logs a warning.
- Response headers: `X-TTS-Voice` (the voice used) and `X-TTS-Quality` (`hd` when it is a DragonHD
  voice, otherwise `sd`). The capsule's pill shows this value, so a fallback is visible.
- SD voices are returned as 24 kHz / 96 kbps MP3 (smaller and sooner); HD stays at 48 kHz / 192 kbps.

### Configuration

| Setting | Where | Values |
| --- | --- | --- |
| `enable_text_to_speech` | Admin Settings | Turns spoken replies on. |
| `ttsQuality` | User preference (new) | `hd` (default) or `sd`. Validated by `/api/user/settings`. |
| `ttsAutoplay`, `ttsSpeed`, `ttsVoice` | User preference | Unchanged keys, now also set from the composer control. |

### Automatic reading

`createSpeechAutoplayListener` hears every finished reply (chat streams, reattached streams,
orchestrated runs, workflow deliveries). It reads a reply in the open conversation of a visible
chat page when the user turned automatic reading on. It now subscribes to the chat store and waits
up to 30 seconds for the reply to be loaded, instead of polling for about 1.5 seconds. It stops
waiting when the user opens another conversation. The audio clock is unlocked on the user's next
click or key press while automatic reading is on, so a reply that lands minutes after sending is
not held by the browser's autoplay policy.

## Usage Instructions

1. Under a reply, select the speaker. While it reads: Pause/Resume, Stop, and select HD or SD to
   switch quality from the current sentence. Select any sentence to jump there.
2. Beside the microphone, select the speaker to open voice options: turn on **Read replies aloud**,
   choose **Natural** (HD) or **Faster** (SD), set the speed.
3. **Settings > Preferences > Voice and audio > Spoken replies** holds the same options plus the
   voice list and a sample.

## Testing and Validation

- `functional_tests/test_v2_voice_replies.py`: HD/SD persona selection, quality validation, the
  response headers and preference whitelist, and the wiring of the reader, capsule, read-along,
  composer and Ask AI controls; runs the Node suite below.
- `functional_tests/test_v2_voice_replies_logic.mjs`: executes `speechText.ts` (cleaning,
  splitting, locating sentences, including a sentence whose address is spoken as "a link") and
  `speechPlayback.ts` (quality preference; automatic reading waits for a late reply, stops waiting
  when the conversation changes, never reads a blocked reply).
- Browser check: the real capsule, read-along and composer control with the speech endpoint
  answered by generated audio. Sentence changes followed each clip's length with no loading state
  between sentences (gapless). Speech began about 0.3 s after the click, with a simulated 0.25 s
  server time. Pause tinted the sentence amber; clicking a sentence jumped there; switching to
  SD refetched from that sentence and the pill showed SD.

### Limitations

- Word-by-word highlighting is not offered: only Azure Speech reports word timings, and the
  sentence tint stays exact for every provider.
- The classic interface keeps its existing read-aloud; it benefits from the `quality` parameter
  only when it sends one.
- A browser without the CSS Custom Highlight API reads aloud without the tint.
