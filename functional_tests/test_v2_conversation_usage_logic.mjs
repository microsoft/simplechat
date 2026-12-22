// test_v2_conversation_usage_logic.mjs
// Version: 1.0.356
// Implemented in: 1.0.356
// The Conversations list: the route each reader uses, what is said about history that was not
// counted, which documents can be opened, and who each notice names.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const {
    EMPTY_CONVERSATION_USAGE_FILTERS, chatConversationNotice, conversationUsageDocumentPath, conversationUsagePath,
    describeConversationTurns, workspaceConversationNotice,
} = await import('../application/v2_ui/src/lib/conversationUsage.ts');
const { withoutUnreportedConversations } = await import('../application/v2_ui/src/lib/workspaceSections.ts');

const group = { scopeType: 'group', scopeId: 'g 1' };
const admin = { ...group, controlCenter: true };

// Each reader has their own route, and an export takes the filters without a page.
assert.equal(
    conversationUsagePath(group, { ...EMPTY_CONVERSATION_USAGE_FILTERS, search: ' bank & co ' }, 2),
    '/api/workspaces/group/g%201/conversation-usage?search=bank+%26+co&page=2&page_size=25',
);
assert.equal(
    conversationUsagePath(admin, { ...EMPTY_CONVERSATION_USAGE_FILTERS, state: 'deleted' }),
    '/api/v2/control-center/workspaces/group/g%201/conversation-usage/export.csv?state=deleted',
);

// A past conversation's turns were not counted, so it never reads as zero.
assert.equal(describeConversationTurns({ backfilled: true, turn_count: 0 }), 'Turns not counted');
assert.equal(describeConversationTurns({ backfilled: true, turn_count: 1 }), '1 turn');
assert.equal(describeConversationTurns({ backfilled: false, turn_count: 3 }), '3 turns');

// Only the workspace's own documents open, and only for someone who works in it.
const owned = { document_id: 'd1', title: '', file_name: '', relation: 'owner' };
assert.equal(conversationUsageDocumentPath({ ...group, scopeId: 'g1' }, owned), '/groups/g1/documents?document_id=d1');
assert.equal(conversationUsageDocumentPath({ scopeType: 'public', scopeId: 'p1' }, owned), '/public/p1/documents?document_id=d1');
assert.equal(conversationUsageDocumentPath({ ...group, scopeId: 'g1' }, { ...owned, relation: 'shared' }), null);
assert.equal(conversationUsageDocumentPath(admin, owned), null);
assert.equal(conversationUsageDocumentPath({ scopeType: 'personal', scopeId: 'u1' }, owned), null);

// Notices name only the people who can list what is in scope.
const index = { enable_workspace_conversation_usage_index: true };
const groupOn = { ...index, enable_group_workspace_conversation_visibility: true };
const personalOn = { ...index, enable_personal_workspace_conversation_visibility: true };
const inGroup = { documents: true, group: true, public: false };
assert.equal(workspaceConversationNotice(index, 'group'), null);
assert.equal(workspaceConversationNotice({ enable_group_workspace_conversation_visibility: true }, 'group'), null);
assert.match(workspaceConversationNotice(groupOn, 'group'), /owner and admins can see .*not what was said/);
assert.equal(workspaceConversationNotice(groupOn, 'public'), null);
assert.equal(chatConversationNotice(index, inGroup), null);
assert.equal(chatConversationNotice(groupOn, { ...inGroup, documents: false }), null);
assert.equal(chatConversationNotice(groupOn, { ...inGroup, group: false, public: true }), null);
assert.match(chatConversationNotice(groupOn, inGroup), /owner and admins can see/);
assert.match(chatConversationNotice(personalOn, inGroup), /documents, anyone who shared a document with you can see/);
assert.match(chatConversationNotice({ ...groupOn, ...personalOn }, inGroup), /admins and anyone who shared/);

// The section is not mentioned until the server reports it; other sections always are.
const descriptors = [{ id: 'activity', group: 'manage' }, { id: 'conversations', group: 'manage' }];
const ids = (availability) => withoutUnreportedConversations(descriptors, availability).map((entry) => entry.id);
assert.deepEqual(ids(null), ['activity']);
assert.deepEqual(ids({ sections: {} }), ['activity']);
assert.deepEqual(ids({ sections: { conversations: { enabled: false } } }), ['activity', 'conversations']);

console.log('Conversation usage logic checks passed.');
