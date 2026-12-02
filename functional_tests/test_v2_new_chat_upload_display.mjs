// test_v2_new_chat_upload_display.mjs
// Version: 0.261.531
// Implemented in: 0.261.531
// A file attached before a V2 chat exists creates the conversation and saves its own message on
// upload, but the screen adopts that conversation only when the first message is sent. This runs
// the real chat store and composer draft helper against synthetic HTTP: after the send, the upload's
// saved message is shown above the question straight away, without a page reload, and nothing else
// from the server (the question's own saved copy, a file the draft did not send) is added.

import assert from 'node:assert/strict';
import test from 'node:test';
import './test_support/tsResolve.mjs';

const { useChatStore } = await import('../application/v2_ui/src/stores/chatStore.ts');
const { composerDraftUploadMessageIds, createComposerDraft } = await import(
    '../application/v2_ui/src/lib/composerDraft.ts'
);

const CONVERSATION = 'conv-new-1';
const chat = () => useChatStore.getState();

function serveMessages(messages) {
    const original = globalThis.fetch;
    const requests = [];
    globalThis.fetch = async (input) => {
        const url = new URL(typeof input === 'string' ? input : input.url, 'https://simplechat.test');
        requests.push(`${url.pathname}?${url.searchParams}`);
        return new Response(JSON.stringify({ messages }), {
            status: 200, headers: { 'Content-Type': 'application/json' },
        });
    };
    return { requests, restore: () => { globalThis.fetch = original; } };
}

const uploadedImage = {
    id: 'upload-msg-1', conversation_id: CONVERSATION, role: 'image', content: '/api/image/upload-msg-1',
    filename: 'photo.png', metadata: { is_user_upload: true },
};
const pendingQuestion = {
    id: 'pending-user-1', conversation_id: CONVERSATION, role: 'user', content: 'Make the sky purple',
};

test('the draft names only finished uploads, by the message each one saved', () => {
    const draft = {
        ...createComposerDraft(),
        uploads: [
            { id: 'a', fileName: 'photo.png', state: 'ready', reference: {
                kind: 'chat_attachment', id: 'upload-msg-1', label: 'photo.png',
                scope: { kind: 'chat', id: CONVERSATION, name: 'This conversation' } } },
            { id: 'b', fileName: 'report.pdf', state: 'processing', fileMessageId: 'upload-msg-2', reference: {
                kind: 'document', id: 'doc-2', label: 'report.pdf',
                scope: { kind: 'personal', id: null, name: 'My workspace' } } },
            { id: 'c', fileName: 'broken.png', state: 'failed', fileMessageId: 'upload-msg-3' },
            { id: 'd', fileName: 'late.png', state: 'uploading' },
        ],
    };
    assert.deepEqual(composerDraftUploadMessageIds(draft), ['upload-msg-1', 'upload-msg-2']);
});

test('the sent upload appears above the question as soon as it is read', async () => {
    const savedQuestion = { id: 'user-saved-1', conversation_id: CONVERSATION, role: 'user', content: 'Make the sky purple' };
    const unrelated = { id: 'other-file', conversation_id: CONVERSATION, role: 'file', filename: 'old.txt' };
    const server = serveMessages([uploadedImage, unrelated, savedQuestion]);
    try {
        useChatStore.setState({ activeConversationId: CONVERSATION, messages: [pendingQuestion] });
        await chat().showSentUploads(CONVERSATION, ['upload-msg-1']);
        assert.deepEqual(chat().messages.map((message) => message.id), ['upload-msg-1', 'pending-user-1']);
        assert.equal(server.requests.length, 1);
        assert.match(server.requests[0], /^\/api\/get_messages\?conversation_id=conv-new-1$/);

        // A second call, or one after a re-read already showed the file, adds nothing twice.
        await chat().showSentUploads(CONVERSATION, ['upload-msg-1']);
        assert.deepEqual(chat().messages.map((message) => message.id), ['upload-msg-1', 'pending-user-1']);
    } finally {
        server.restore();
        useChatStore.setState({ activeConversationId: null, messages: [] });
    }
});

test('a reader who moved to another chat is not shown the upload there', async () => {
    const server = serveMessages([uploadedImage]);
    try {
        useChatStore.setState({ activeConversationId: CONVERSATION, messages: [pendingQuestion] });
        const showing = chat().showSentUploads(CONVERSATION, ['upload-msg-1']);
        useChatStore.setState({ activeConversationId: 'conv-other', messages: [] });
        await showing;
        assert.deepEqual(chat().messages, []);
    } finally {
        server.restore();
        useChatStore.setState({ activeConversationId: null, messages: [] });
    }
});

test('a send without uploads reads nothing', async () => {
    const server = serveMessages([uploadedImage]);
    try {
        useChatStore.setState({ activeConversationId: CONVERSATION, messages: [pendingQuestion] });
        await chat().showSentUploads(CONVERSATION, []);
        assert.equal(server.requests.length, 0);
        assert.deepEqual(chat().messages.map((message) => message.id), ['pending-user-1']);
    } finally {
        server.restore();
        useChatStore.setState({ activeConversationId: null, messages: [] });
    }
});
