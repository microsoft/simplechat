# V2 new chat: an attached file is not shown until reload

Fixed in version: **0.261.531**

Application version tracking: `application/single_app/config.py`.

## Issue

In the V2 chat, a person who starts a new conversation by attaching a file (for example an
image they want edited), types a message and sends it, sees their message and the reply but
not the file. The file appears only after the page is reloaded. In a conversation that already
existed, the file appeared as soon as its upload finished.

## Root cause

A file attached before a conversation exists is uploaded through `/upload`, which creates the
conversation and saves the upload as its own message (`role: image` with
`metadata.is_user_upload`, or `role: file`). The composer only shows the file as a chip.

- When an upload finishes, the composer re-reads the conversation's messages only when the
  composer already belonged to a conversation (`onUploadComplete` in `Composer.tsx`). A new chat
  has none, so nothing is read.
- On send, `dispatch` and `dispatchOrchestration` adopt the conversation the upload created by
  setting `activeConversationId` directly, keeping the empty message list, and the send adds
  only the question's optimistic bubble.
- When the reply ends, the store re-reads messages only after a retry, an edit or an
  interruption, so nothing brings the upload's message onto the screen until a reload.

## Fix

### Files modified

- `application/v2_ui/src/stores/chatStore.ts`: new `showSentUploads(conversationId, uploadMessageIds)`.
  It reads the conversation's messages once and inserts only the named upload messages, above
  everything shown, skipping any already on screen. It writes nothing when the reader has
  moved to another conversation, and a failed read leaves the screen as it is (the next open
  shows the file). A full re-read is not used, because it would replace the question and the
  reply while the reply streams.
- `application/v2_ui/src/lib/composerDraft.ts`: new `composerDraftUploadMessageIds(draft)`, the
  message each finished upload saved (`fileMessageId`, or the `chat_attachment` reference id).
- `application/v2_ui/src/components/chat/Composer.tsx`: both send paths call
  `showSentUploads` when they adopt the conversation an upload created.

### Testing

`functional_tests/test_v2_new_chat_upload_display.mjs` runs the real chat store and draft
helper against synthetic HTTP:

- the draft names only finished uploads, by the message each saved;
- after the send, the upload is shown above the question, and the question's saved copy and
  unrelated files from the server are not added; a repeat call adds nothing twice;
- a reader who moved to another chat while the read was out is not shown the upload there;
- a send with no uploads makes no request.

## Validation

| | Before | After |
|---|---|---|
| New chat, attach image, send | Question and reply shown; image only after reload | Image shown above the question as soon as it is read |
| Existing chat, attach image | Image shown when the upload finishes | Unchanged |
| Classic `/chats` page | Image shown when the upload finishes | Unchanged |
