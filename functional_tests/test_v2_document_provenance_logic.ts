// test_v2_document_provenance_logic.ts
//
// Runtime test for the V2 document Provenance rules.
// Version: 1.0.349
// Implemented in: 1.0.349
//
// Run by test_v2_document_provenance_logic.py, which bundles this with the esbuild Vite brings
// in and executes it under node. It covers what a reader is shown under "Used in": only entries
// with a title and a link that opens a conversation, and nothing about entries that were dropped.

import assert from 'node:assert/strict';
import {
    readDocumentUsage, uploadOriginText, usageEntryDetail,
} from '../application/v2_ui/src/lib/documentProvenance';
import {
    PERSONAL_DOCUMENT_READER, createGroupDocumentReader, createPublicDocumentReader,
} from '../application/v2_ui/src/lib/documentReadAdapter';
import type { WorkspaceDocument } from '../application/v2_ui/src/lib/types';

const entry = {
    title: 'Budget review', href: '/chat?conversationId=chat-1',
    use_kinds: ['cited', 'selected'], last_used_at: '2026-12-01T10:00:00+00:00',
};
const CAPABILITIES = { sort_fields: ['_ts'], places: ['all'], page_sizes: [25] };
const checks: Array<[string, () => void | Promise<void>]> = [];
const check = (name: string, run: () => void | Promise<void>) => checks.push([name, run]);

check('a well-formed entry is kept as sent', () => {
    assert.deepEqual(readDocumentUsage([entry]), [entry]);
    assert.deepEqual(readDocumentUsage([]), []);
});

check('an entry that cannot open its conversation is dropped', () => {
    const unsafe = [
        'https://evil.example/chat?conversationId=a', '//evil.example/chat?conversationId=a',
        '/chats?conversationId=a', '/chat?conversationId=', '/chat?conversationId=a&next=/admin',
        '/chat?conversationId=a#message-1', '/workspace/workflows?workflow_id=a', '/admin/settings', null, 7,
    ];
    assert.deepEqual(readDocumentUsage(unsafe.map((href) => ({ ...entry, href }))), []);
    assert.deepEqual(readDocumentUsage([{ ...entry, title: '  ' }, { ...entry, title: 5 }, null, 'text', []]), []);
    assert.deepEqual(readDocumentUsage([{ ...entry, title: 'x'.repeat(5000) }]), []);
});

check('unknown kinds and malformed times are left out of a kept entry', () => {
    assert.deepEqual(
        readDocumentUsage([{ ...entry, use_kinds: ['cited', 'toString', 3], last_used_at: 12, extra: 'private' }]),
        [{ title: entry.title, href: entry.href, use_kinds: ['cited'] }],
    );
});

check('a response that is not a list is an error, never an empty list', () => {
    for (const value of [undefined, null, {}, 'none']) {
        assert.throws(() => readDocumentUsage(value), /usage response is invalid/);
    }
});

check('the detail names how and when the document was used', () => {
    const [read] = readDocumentUsage([entry]);
    const time = new Date(entry.last_used_at).toLocaleString();
    assert.equal(usageEntryDetail(read), `Cited in an answer, Selected as a source \u00b7 ${time}`);
    assert.equal(usageEntryDetail({ ...read, use_kinds: ['attached'], last_used_at: undefined }), 'Attached');
    assert.equal(usageEntryDetail({ ...read, use_kinds: [], last_used_at: 'not a time' }), '');
});

check('an upload says when, and never names the conversation it came through', () => {
    const uploaded = new Date('2026-12-01T10:00:00Z');
    const document = { id: 'doc-1' } as WorkspaceDocument;
    assert.equal(uploadOriginText(document, uploaded), `Uploaded \u00b7 ${uploaded.toLocaleString()}`);
    const throughChat = {
        ...document, created_from_chat_upload: true, conversation_title_at_upload: 'Private title',
    } as WorkspaceDocument;
    assert.equal(uploadOriginText(throughChat, null), 'Uploaded through chat');
});

check('each workspace reads its own route and refuses an answer for another document', async () => {
    const requested: string[] = [];
    let body: Record<string, unknown> = {};
    globalThis.fetch = (async (url: string | URL | Request) => {
        requested.push(String(url));
        return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }) as typeof fetch;
    const cases = [
        [PERSONAL_DOCUMENT_READER, '/api/documents/doc-1/usage', {}],
        [createGroupDocumentReader('team-a', 'Team A', CAPABILITIES as never), '/api/group_documents/doc-1/usage?group_id=team-a', { group_id: 'team-a' }],
        [createPublicDocumentReader('pub-a', 'Public A', CAPABILITIES as never), '/api/public-workspaces/pub-a/documents/doc-1/usage', { public_workspace_id: 'pub-a' }],
    ] as const;
    for (const [reader, path, scope] of cases) {
        body = { document_id: 'doc-1', ...scope, usage: [entry] };
        assert.deepEqual(await reader.usage('doc-1'), [entry]);
        assert.ok(requested.at(-1)?.endsWith(path), requested.at(-1));
        body = { document_id: 'doc-2', ...scope, usage: [entry] };
        await assert.rejects(reader.usage('doc-1'), /does not match/);
        if (Object.keys(scope).length) {
            body = { document_id: 'doc-1', usage: [entry] };
            await assert.rejects(reader.usage('doc-1'), /does not match/);
        }
    }
});

for (const [name, run] of checks) {
    await run();
    console.log(`  ok  ${name}`);
}
