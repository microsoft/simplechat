# V2 New Chat First Message Fix

Fixed/Implemented in version: **1.0.414**

The application version is recorded in `application/single_app/config.py`.

## Issue

A new chat's first message is on its way for a moment: the conversation is created, an agent's
actions are checked, and only then is the message sent. Clicking **New chat** in that moment, or
opening another chat, had these effects:

| What was happening | Typed text | First message |
| --- | --- | --- |
| Plain or orchestrated chat being created | Kept | Sent |
| Agent chat being created | Kept | Never sent. A notice said so, but the message was gone |
| Agent's actions being checked | Kept | Never sent, with no notice |
| Creating the chat failed | Kept | Lost. An orchestrated message showed no error |

A file attached after Send also disappeared from the composer.

## Root cause

- The agent's action check is tied to the chat, agent and account on screen, and **New chat** changed
  the chat. `sendMessage` refused the message when the conversation epoch had moved, and
  `detachActiveStream` ended a request that had not reached the server yet.
- A message that was not sent was given back only to the draft it came from. After **New chat**
  nobody can open that draft again.
- A conversation that could not be created was reported as an ordinary return, so nothing was given
  back. The orchestration controller dropped the error altogether.
- The composer keeps one text that follows the person, but keeps files and sources per draft. The new
  chat started a new draft, so the text moved and the files did not.

## Technical changes

| File | Change |
| --- | --- |
| `application/v2_ui/src/lib/firstSend.ts` | New. Tracks each first message from Send until the server reports it saved, and builds the record of one that was not sent. |
| `application/v2_ui/src/lib/actionRecovery.ts`, `sse.ts` | A request can hold its own action check and token (`ActionSend`). Once its chat is left, only an account change stops it. |
| `application/v2_ui/src/stores/chatStore.ts` | Leaving a chat lets go of a first message without ending it. The message carries on in the background, away from Stop and the next message's stream. |
| `application/v2_ui/src/lib/orchestrationController.ts` | A first orchestrated message follows the same rules and reports a conversation that could not be created. |
| `application/v2_ui/src/lib/composerAttachmentDrafts.ts` | `moveToNewChat` moves what was added after Send into the new chat's draft. |
| `application/v2_ui/src/stores/unsentMessageStore.ts`, `components/chat/UnsentMessages.tsx` | New. Show a message that was not sent, with **Send again** and **Dismiss**. |

### What happens now

- The first message is delivered to its own chat, which appears in the conversation list with its
  answer. The page does not move there.
- Text, the attached prompt, files, document sources and conversation references added after Send go
  to the new chat together. The chat being created cannot take, change or clear them.
- A file that was already uploaded into the first chat cannot move, so it stays in that chat's
  composer, and a notice says so.
- If an action the agent needs is unavailable, the message waits in its own chat, which asks what to
  do when it is opened.
- A first message that fails returns to the composer if that is still open and empty. Otherwise it is
  shown above the composer, and newer text is left alone.
- **Send again** first checks whether the message had already been saved, and does not send it twice.
- Choosing another agent, pressing **Stop**, or changing account before leaving still stops the message.
  Deleting its chat does too.
- **New chat** with nothing being sent is unchanged: the text stays and attached files are cleared.

A message that was not sent is kept in the browser tab only, so reloading the page discards it.
These rules cover a chat's first message. Later messages in an existing chat are unchanged.

This replaces the rule from 0.261.356 that leaving the chat rejects an agent's first message. See
[Chat preflight context lifecycle](CHAT_PREFLIGHT_CONTEXT_LIFECYCLE_FIX.md).

## Validation

`ui_tests/test_v2_new_chat_keeps_first_message.py` runs the production page, stores, composer and
stream readers in Chromium with synthetic HTTP. It holds each round trip open, leaves the chat inside
it, and covers plain, agent and orchestrated messages. No live model or server is used.

| Test | Covers |
| --- | --- |
| `ui_tests/test_v2_new_chat_keeps_first_message.py` | Delivery, kept text, moved files, failures, sending again, unavailable actions, deletion and the unchanged idle case |
| `ui_tests/test_v2_first_agent_message.py`, `ui_tests/test_chat_action_recovery.py` | Leaving the chat now delivers the message; agent, account and Stop still prevent it |
| `functional_tests/test_v2_action_recovery_context.mjs` | A left request keeps its own check and token |
| `functional_tests/test_v2_chat_attachment_isolation.mjs` | What moves to the new chat and what stays |
