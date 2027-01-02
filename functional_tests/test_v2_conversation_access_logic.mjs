// test_v2_conversation_access_logic.mjs
// Version: 1.0.504
// Implemented in: 1.0.419
// Reading a group's conversation with approval: where it is offered, which conversations a grant
// opens and until when, how long is left, how sources that can't be named and content that isn't
// shown are counted, and what the notices say.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const {
    accessTimeLeft, accessTimeUsed, describeWithheld, listOffersReading, listWithheld, maskedPlaces, personName,
    readableUntil, shortDate, summarizeCitations, waitingRequest,
} = await import(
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

// A person's own request marks what it covers. Someone else's doesn't stop them asking.
const asked = (mine, coverage) => ({ id: 'r', mine, coverage: { conversation_ids: [], as_of: null, ...coverage } });
const forOne = { mode: 'conversations', conversation_ids: ['c1'] };
assert.equal(waitingRequest([asked(false, forOne), asked(true, forOne)], row)?.mine, true);
assert.equal(waitingRequest([asked(false, forOne)], row), undefined);
assert.equal(waitingRequest([asked(true, forOne)], { ...row, conversation_id: 'c2' }), undefined);
assert.ok(waitingRequest([asked(true, { mode: 'workspace', as_of: '2026-12-11T00:00:00Z' })], row));
assert.equal(waitingRequest([asked(true, { mode: 'workspace', as_of: '2026-12-09T00:00:00Z' })], row), undefined);

// Sources that can't be named are counted, not listed one by one.
const summary = summarizeCitations([
    { type: 'document', in_workspace: true, title: 'Ledger' },
    { type: 'document', in_workspace: false, title: 'A document from another workspace' },
    { type: 'document', in_workspace: false, title: 'A document from another workspace' },
    { type: 'm365', title: 'A Microsoft 365 item' },
    { type: 'case_conversation', title: 'A conversation in this workspace' },
    { type: 'own_conversation', title: 'Another conversation of this person' }, { type: 'web', title: 'News', url: 'https://example.test' },
]);
assert.deepEqual(summary.citations.map((citation) => citation.title), ['Ledger', 'News']);
assert.deepEqual([summary.otherWorkspaceDocuments, summary.m365Items, summary.otherConversations], [2, 1, 2]);
assert.equal(summarizeCitations(undefined).citations.length, 0);

// What a reader is told in place of content they don't get.
assert.equal(describeWithheld({ role: 'file', file_name: 'diary.txt' }), 'diary.txt \u00b7 content not shown');
assert.equal(describeWithheld({ role: 'file' }), 'Unnamed file \u00b7 content not shown');
assert.equal(describeWithheld({ role: 'image', uploaded: true, file_name: 'home.png' }), 'home.png \u00b7 image not shown');
assert.equal(describeWithheld({ role: 'image', uploaded: false }), 'Generated image \u00b7 not shown');
assert.equal(describeWithheld({ role: 'user', masked: 'all' }), 'Whole message masked');
assert.equal(describeWithheld({ role: 'assistant', masked: 'part' }), null);
assert.equal(describeWithheld({ role: 'user', content: 'Hi' }), null);
const opened = { messages: [], content_scope: 'whole', hidden_turn_count: 0, truncated: false };
assert.deepEqual(listWithheld(opened), []);
assert.deepEqual(listWithheld({
    content_scope: 'workspace_turns', hidden_turn_count: 1, truncated: true,
    messages: [{ role: 'user', masked: 'all' }, { role: 'assistant', masked: 'part' }, { role: 'file' }, { role: 'image' }],
}), [
    'Masked text in 2 messages', 'Content of 1 attached file', '1 image',
    "1 question that didn\u2019t use this group's documents", 'The rest of this very long conversation',
]);

// The time left is never overstated, and the last day stands out.
const hour = 3_600_000;
const left = (ms) => accessTimeLeft(now + ms, now);
assert.deepEqual(left(17.9 * 24 * hour), { text: '17 days left', soon: false });
assert.deepEqual(left(24 * hour), { text: '1 day left', soon: false });
assert.deepEqual(left(23.9 * hour), { text: '23 hours left', soon: true });
assert.deepEqual(left(hour), { text: '1 hour left', soon: true });
assert.deepEqual(left(hour - 1), { text: 'Less than an hour left', soon: true });
assert.deepEqual(left(0), { text: 'Ended', soon: true });
assert.equal(accessTimeLeft(NaN, now).text, 'Ended');
assert.equal(accessTimeUsed('2026-12-21T12:00:00Z', now + 72 * hour, now), 25);
assert.equal(accessTimeUsed('2026-12-23T12:00:00Z', now + 72 * hour, now), 0);
assert.equal(accessTimeUsed(null, now + hour, now), null);
assert.match(shortDate('2024-05-01T12:00:00Z', now), /2024/);
assert.doesNotMatch(shortDate('2026-05-01T12:00:00Z', now), /2026/);
assert.equal(shortDate('never', now), '');
assert.equal(personName({ user_id: 'u1', display_name: '', email: 'a@example.test' }), 'a@example.test');
assert.equal(personName({ user_id: '', display_name: '', email: '' }), 'Unknown person');

// A masked passage is found where the server marked it, and only in a message it masked.
const marked = 'Call \u27E6masked\u27E7 or \u27E6masked\u27E7';
assert.deepEqual(maskedPlaces({ role: 'user', masked: 'part', content: marked }), [{ start: 5, end: 13 }, { start: 17, end: 25 }]);
assert.deepEqual(maskedPlaces({ role: 'user', content: marked }), []);
assert.deepEqual(maskedPlaces({ role: 'user', masked: 'part' }), []);

// People are told their conversations can be read, only where that is possible.
const reading = /for a limited time if someone else approves/;
assert.match(workspaceConversationNotice(on, 'group'), reading);
assert.doesNotMatch(workspaceConversationNotice(listed, 'group'), reading);
assert.doesNotMatch(workspaceConversationNotice(on, 'public'), reading);
assert.match(chatConversationNotice(on, { documents: true, group: true, public: false }), reading);
// A case record is read without an approval, so its notices never say that reading needs one.
assert.doesNotMatch(workspaceConversationNotice(on, 'group', true), reading);
assert.match(workspaceConversationNotice({}, 'group', true), /can also read the ones that started after everyone in them accepted/);
assert.match(chatConversationNotice(on, { documents: true, group: true, public: false, caseTeamReads: true }),
    /The Owner and Admins of a legal workspace named above can also read it\.$/);
assert.doesNotMatch(chatConversationNotice(on, { documents: true, group: false, public: true }), reading);

console.log('Conversation access logic checks passed.');
