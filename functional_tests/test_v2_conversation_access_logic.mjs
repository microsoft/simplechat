// test_v2_conversation_access_logic.mjs
// Version: 1.0.357
// Implemented in: 1.0.357
// Reading a group's conversation with approval: where it is offered, which conversations a grant
// opens and until when, how sources that can't be named are counted, and what the notices say.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { describeWithheld, listOffersReading, maskedPlaces, readableUntil, summarizeCitations } = await import(
    '../application/v2_ui/src/lib/conversationAccess.ts');
const { chatConversationNotice, workspaceConversationNotice } = await import(
    '../application/v2_ui/src/lib/conversationUsage.ts');

const listed = {
    enable_workspace_conversation_usage_index: true, enable_group_workspace_conversation_visibility: true,
    enable_public_workspace_conversation_visibility: true,
};
const on = { ...listed, enable_workspace_conversation_access_requests: true };
const group = { scopeType: 'group', scopeId: 'g1' };

// Reading is offered in the group's own list only, and only with every setting on.
assert.equal(listOffersReading(on, group), true);
assert.equal(listOffersReading(listed, group), false);
assert.equal(listOffersReading({ ...on, enable_group_workspace_conversation_visibility: false }, group), false);
assert.equal(listOffersReading(on, { ...group, controlCenter: true }), false);
assert.equal(listOffersReading(on, { scopeType: 'public', scopeId: 'p1' }), false);
assert.equal(listOffersReading(null, group), false);

// A grant opens what it covers, until it ends; the longest one counts.
const now = Date.parse('2026-12-22T12:00:00Z');
const row = {
    conversation_id: 'c1', conversation_state: 'active', conversation_kind: 'personal',
    first_used_at: '2026-12-10T00:00:00Z',
};
const grant = (mode, values, expires_at) => ({
    id: 'g', coverage: { mode, conversation_ids: [], as_of: null, ...values }, expires_at,
});
const chosen = grant('conversations', { conversation_ids: ['c1'] }, '2026-12-25T00:00:00Z');
const everything = grant('workspace', { as_of: '2026-12-11T00:00:00Z' }, '2026-12-28T00:00:00Z');
assert.equal(readableUntil([chosen, everything], row, now), Date.parse(everything.expires_at));
assert.equal(readableUntil([chosen], { ...row, conversation_id: 'c2' }, now), null);
assert.equal(readableUntil([everything], { ...row, first_used_at: '2026-12-12T00:00:00Z' }, now), null);
assert.equal(readableUntil([everything], { ...row, first_used_at: null }, now), null);
assert.equal(readableUntil([chosen], row, Date.parse(chosen.expires_at)), null);
assert.equal(readableUntil([{ ...chosen, expires_at: null }], row, now), null);
assert.equal(readableUntil([grant('other', {}, chosen.expires_at)], row, now), null);
assert.equal(readableUntil([chosen], { ...row, conversation_state: 'deleted' }, now), null);
assert.equal(readableUntil([chosen], { ...row, conversation_kind: 'workflow_run' }, now), null);

// Sources that can't be named are counted, not listed one by one.
const summary = summarizeCitations([
    { type: 'document', in_workspace: true, title: 'Ledger' },
    { type: 'document', in_workspace: false, title: 'A document from another workspace' },
    { type: 'document', in_workspace: false, title: 'A document from another workspace' },
    { type: 'm365', title: 'A Microsoft 365 item' }, { type: 'web', title: 'News', url: 'https://example.test' },
]);
assert.deepEqual(summary.citations.map((citation) => citation.title), ['Ledger', 'News']);
assert.deepEqual([summary.otherWorkspaceDocuments, summary.m365Items], [2, 1]);
assert.equal(summarizeCitations(undefined).citations.length, 0);

// What a reader is told in place of content they don't get.
assert.match(describeWithheld({ role: 'file', file_name: 'diary.txt' }), /diary\.txt\. Its content is not shown/);
assert.match(describeWithheld({ role: 'image', uploaded: true, file_name: 'home.png' }), /home\.png\. It is not shown/);
assert.match(describeWithheld({ role: 'image', uploaded: false }), /generated here/);
assert.match(describeWithheld({ role: 'user', masked: 'all' }), /This message is masked/);
assert.match(describeWithheld({ role: 'assistant', masked: 'part' }), /Part of this message/);
assert.equal(describeWithheld({ role: 'user', content: 'Hi' }), null);

// A masked passage is found where the server marked it, and only in a message it masked.
const marked = 'Call \u27E6masked\u27E7 or \u27E6masked\u27E7';
assert.deepEqual(maskedPlaces({ role: 'user', masked: 'part', content: marked }), [{ start: 5, end: 13 }, { start: 17, end: 25 }]);
assert.deepEqual(maskedPlaces({ role: 'user', content: marked }), []);
assert.deepEqual(maskedPlaces({ role: 'user', masked: 'part' }), []);

// People are told their conversations can be read, only where that is possible.
const reading = /only if a different person approves/;
assert.match(workspaceConversationNotice(on, 'group'), reading);
assert.doesNotMatch(workspaceConversationNotice(listed, 'group'), reading);
assert.doesNotMatch(workspaceConversationNotice(on, 'public'), reading);
assert.match(chatConversationNotice(on, { documents: true, group: true, public: false }), reading);
assert.doesNotMatch(chatConversationNotice(on, { documents: true, group: false, public: true }), reading);

console.log('Conversation access logic checks passed.');
