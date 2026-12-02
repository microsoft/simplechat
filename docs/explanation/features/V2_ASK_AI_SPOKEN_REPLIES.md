# V2 Ask AI Spoken Replies

## Overview

Ask AI now has the chat page's voice controls in both directions. Dictation in the Ask AI input
already shipped (see `V2_VOICE_DICTATION_AND_ASK_AI.md`); this adds spoken replies: a **Read aloud**
control on every Ask AI reply and auto-play of the reply to a request you just sent, following the
same preferences as chat.

- **Version:** 0.261.528
- **Dependencies:** the admin **Text to speech** setting (`enable_text_to_speech`) and the
  `/api/chat/tts` synthesis route already used by chat; the reader's **Voice**, **Speed** and
  auto-play preferences (`ttsVoice`, `ttsSpeed`, `ttsAutoplay`).

## Technical specifications

### Where it applies

Every V2 Ask AI conversation renders through `AssistThread`, so all of them get it:

| Surface | Reply text read aloud |
|---------|----------------------|
| Agent editor, Action editor | The assistant's reply |
| Workflow editor (Ask AI tab) | The reply, with any clarifying question |
| Orchestration plan editor | The stored assistant turn |
| Chart and diagram editors | The stored assistant turn ("Updated the chart.") |
| Pending action editor | The record's reply (`speechText`), when it has one |
| Review center Ask AI panel | The suggestion: what it would change, confidence and why |

The Review center panel has no text input (it runs **Analyze this record**), so it gets spoken
suggestions only.

### Files

- `application/v2_ui/src/lib/assistSpeech.ts` — pure logic: which replies can be read, and which
  new reply auto-play reads. No React or store imports, so the Node test runs it directly.
- `application/v2_ui/src/components/chat/ReadAloudButton.tsx` — a compact Read aloud / Stop reading
  control on the shared reader.
- `application/v2_ui/src/lib/speechPlayback.ts` — adds `speechAutoplayAllowed()` and
  `stopSpeechWhere()`.
- `application/v2_ui/src/components/chat/AssistThread.tsx` — Read aloud under each reply, auto-play,
  and stopping playback when the editor closes. `AssistThreadTurn.speechText` gives plain text for
  a turn whose content is rich.
- `application/v2_ui/src/components/review/ReviewAskAiPanel.tsx` — Read aloud on suggestion cards and
  auto-play after Analyze.

### Behaviour

- Playback goes through the one shared reader in `speechPlayback.ts`, so only one thing is read at a
  time across chat and Ask AI, and starting one stops the other.
- Auto-play reads a reply only when it answers a request the reader sent from that thread while it
  was open. History shown when an editor opens is never read. A failed or cancelled request ends the
  wait, so a later turn from someone else is not read in its place.
- Closing an editor or panel stops reading its replies.
- Replies are passed to speech as text only; nothing is rendered from them.

## Usage

1. An admin turns on **Text to speech** (and **Speech to text input** for dictation) under Audio and
   video settings.
2. In an Ask AI panel, select **Read aloud** under a reply. Select **Stop reading** to stop.
3. To hear replies automatically, turn on **Read replies aloud automatically** in your Preferences.

## Testing and validation

- `functional_tests/test_v2_ask_ai_spoken_replies.py` — wiring of Read aloud, auto-play and stop on
  close in `AssistThread`, the pending action editor and the Review panel; runs the logic suite.
- `functional_tests/test_v2_ask_ai_spoken_replies_logic.mjs` — runs `assistSpeech.ts` in Node: which
  replies are readable, history is never auto-played, local and stored threads read the new answer
  once, and failed or cancelled requests end the wait.

**Limitations:** chart and diagram replies are the short stored confirmation, not a description of
the change. Pending action turns without a reply offer no Read aloud.
