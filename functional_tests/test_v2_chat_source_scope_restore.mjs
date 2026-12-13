// test_v2_chat_source_scope_restore.mjs
// Version: 1.0.193
// Implemented in: 1.0.193
// Runs the real restore walk and cleared-sources flag the composer uses for a chat's source scope.

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import './test_support/tsResolve.mjs';

const { ComposerAttachmentDrafts, composerAttachmentOwner } =
    await import('../application/v2_ui/src/lib/composerAttachmentDrafts.ts');
const { restorableSourceSelection, restoreDocumentSources } =
    await import('../application/v2_ui/src/lib/documentSourceSelection.ts');

const chat = 'chat-a';
const selection = (...ids) => ({
    version: 1, mode: 'selected',
    sources: ids.map((id) => ({ kind: 'document', id, scope: { kind: 'personal' } })),
});
const question = (id, search) => ({
    id, role: 'user', conversation_id: chat, content: id, metadata: { workspace_search: search },
});
const stated = (...ids) => ({
    source_scope: { version: 1, state: 'stated', origin: 'request',
        request: { document_source_selection: selection(...ids) } },
    document_source_selection: selection(...ids),
});
const silent = { source_scope: { version: 1, state: 'none', origin: 'continued', continued_from: 'q1' } };
const cleared = { source_scope: { version: 1, state: 'cleared' } };

// A reopened chat shows the latest statement, passing over turns that stated nothing.
assert.deepEqual(restorableSourceSelection([
    question('q1', stated('a', 'b')), { id: 'r1', role: 'assistant', conversation_id: chat },
    question('q2', silent), question('q3', silent),
], chat), selection('a', 'b'));
// A cleared turn shows none, and so does a question from before scope records.
assert.equal(restorableSourceSelection([question('q1', stated('a')), question('q2', cleared), question('q3', silent)], chat), undefined);
assert.equal(restorableSourceSelection([question('q1', stated('a')), question('q2', { public_source_policy: 'x' })], chat), undefined);
// A classic chat message saves its selection without a record; it is shown as it is today.
assert.deepEqual(restorableSourceSelection([question('q1', { document_source_selection: selection('c') })], chat), selection('c'));
assert.equal(restorableSourceSelection([question('q1', stated('a'))], 'chat-b'), undefined);

// The cleared flag is set only once no source is left, and any new source resets it.
const drafts = new ComposerAttachmentDrafts();
const owner = composerAttachmentOwner('reader', chat, 'personal', 1);
drafts.activate(owner);
const items = restoreDocumentSources(selection('a'), []);
drafts.initialize(owner, items, false);
drafts.markSourcesCleared(owner);
assert.equal(drafts.read(owner).sourcesCleared, false, 'sources are still selected');
drafts.update(owner, (current) => ({ ...current, contextItems: [] }));
drafts.markSourcesCleared(owner);
assert.equal(drafts.read(owner).sourcesCleared, true);
drafts.update(owner, (current) => ({ ...current, contextItems: items }));
assert.equal(drafts.read(owner).sourcesCleared, false, 'a new source is a statement again');
drafts.update(owner, (current) => ({ ...current, contextItems: [], sourcesCleared: true }));
drafts.update(owner, (current) => ({ ...current, documentSearch: true }));
assert.equal(drafts.read(owner).sourcesCleared, false, 'search all is a statement too');

// The composer restores through the walk, and sends the cleared marker only with no selection.
const composer = readFileSync(new URL('../application/v2_ui/src/components/chat/Composer.tsx', import.meta.url), 'utf8');
assert.ok(composer.includes('restorableSourceSelection(messages, activeConversationId)'));
assert.ok(composer.includes("if (!sourceSelection && !shared && !publicWorkspaceSelection && attachments.sourcesCleared)"));
assert.ok(composer.includes('onContextEmptied='));
const editor = readFileSync(new URL('../application/v2_ui/src/components/chat/ComposerEditor.tsx', import.meta.url), 'utf8');
assert.ok(editor.includes('onContextEmptied?.()'));

console.log('Chat source scope restore checks passed.');
