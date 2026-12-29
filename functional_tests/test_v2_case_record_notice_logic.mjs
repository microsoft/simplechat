// test_v2_case_record_notice_logic.mjs
// Version: 1.0.484
// Implemented in: 1.0.425
// The line in chat that says a legal workspace keeps the conversation: which workspaces it names, for
// the sources of the next message and for what the conversation has used already.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { caseRecordDeleteNote, caseRecordNotice, caseRecordWorkspaces } = await import(
    '../application/v2_ui/src/lib/caseRecord.ts'
);

const groups = [
    { id: 'case', name: 'Case 12', keeps_case_record: true },
    { id: 'other', name: 'Case 9', keeps_case_record: true },
    { id: 'team', name: 'Team' },
];
const nothing = { searchAll: false, contextItems: [], metadata: null };
const source = (id, kind = 'group') => ({ kind: 'document', scope: { kind, id, name: id } });
const locked = (...ids) => ids.map((id) => ({ scope: 'group', id }));
const ids = (scope, of = groups) => caseRecordWorkspaces(of, { ...nothing, ...scope }).map((group) => group.id);

// A workspace that keeps no record is never named, whatever the message uses.
assert.deepEqual(ids({}), []);
assert.deepEqual(ids({ contextItems: [source('team')], agentGroupId: 'team', metadata: { locked_contexts: locked('team') } }), []);
assert.deepEqual(ids({ searchAll: true }, [{ id: 'team', name: 'Team', keeps_case_record: 'yes' }]), []);
assert.deepEqual(caseRecordWorkspaces(undefined, { ...nothing, searchAll: true }), []);

// Before the first message: a chosen document, tag or workspace, a search of everything, or a group's agent.
assert.deepEqual(ids({ contextItems: [source('case'), source('team')] }), ['case']);
assert.deepEqual(ids({ searchAll: true }), ['case', 'other']);
assert.deepEqual(ids({ agentGroupId: 'other' }), ['other']);
// A public workspace can have the same id as a group. It is not that group.
assert.deepEqual(ids({ contextItems: [source('case', 'public')] }), []);

// Afterwards: a conversation that used a case belongs to it, even when the next message uses nothing.
assert.deepEqual(ids({ metadata: { locked_contexts: locked('case') } }), ['case']);
// Locked to one workspace, a search of everything reaches only that one.
assert.deepEqual(ids({ searchAll: true, metadata: { scope_locked: true, locked_contexts: locked('case') } }), ['case']);
assert.deepEqual(ids({ searchAll: true, metadata: { scope_locked: false, locked_contexts: locked('case') } }), ['case', 'other']);

// It says the conversation is kept. It must not say who can read it while nobody more can.
assert.equal(caseRecordNotice([]), null);
const one = caseRecordNotice([groups[0]]);
assert.match(one, /^This conversation is kept as part of Case 12\u2019s record\./);
assert.match(one, /if you remove it from your list/);
assert.match(caseRecordNotice(groups.slice(0, 2)), /the records of Case 12 and Case 9\./);
assert.doesNotMatch(`${one} ${caseRecordNotice(groups.slice(0, 2))}`, /\bread\b|\bsee\b/i);

// Once the workspace's Owner and Admins can read its copy, the line says so, and only of those workspaces.
const read = groups.slice(0, 2).map((group) => ({ ...group, case_team_reads: true }));
assert.match(caseRecordNotice([read[0]]), /^Case 12 keeps a copy of this conversation that its Owner and Admins can read\. The copy stays if you remove/);
assert.match(caseRecordNotice(read), /^Case 12 and Case 9 keep copies of this conversation that their Owners and Admins can read\./);
assert.match(caseRecordNotice([read[0], groups[1]]), /, and the Owner and Admins of Case 12 can read theirs\./);

// Without agreeing to share other sources, only what came before can be read without approval.
const refused = caseRecordNotice([read[0]], true);
assert.match(refused, /^Case 12 keeps a copy of this conversation\. You sent a message without agreeing/);
assert.match(refused, /its Owner and Admins need approval to read the conversation from that point on\./);
assert.match(caseRecordNotice(read, true), /^Case 12 and Case 9 keep copies .* their Owners and Admins need approval .* The copies stay/);
assert.equal(caseRecordNotice([], true), null);

assert.match(caseRecordDeleteNote(groups), /its copy stays\.$/);
assert.equal(caseRecordDeleteNote([groups[2]]), '');
assert.equal(caseRecordDeleteNote(undefined), '');

console.log('Case record notice logic passed.');
