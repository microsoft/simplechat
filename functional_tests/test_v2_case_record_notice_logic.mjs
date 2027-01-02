// test_v2_case_record_notice_logic.mjs
// Version: 1.0.494
// Implemented in: 1.0.425
// The line in chat that says a legal workspace keeps the conversation: which workspaces it names, for
// the sources of the next message and for what the conversation has used already.

import assert from 'node:assert/strict';
import './test_support/tsResolve.mjs';

const { caseRecordDeleteNote, caseRecordNotice, caseRecordWorkspaces, searchesWithoutProof } = await import(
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

// A search of everything can be told apart later only in the person's own conversation, locked to groups alone.
const everything = (metadata, more = {}) => searchesWithoutProof({ ...nothing, searchAll: true, metadata, ...more });
const lockedTo = (contexts, scopeLocked = true) => ({ scope_locked: scopeLocked, locked_contexts: contexts });
assert.equal(everything(lockedTo(locked('case'))), false);
assert.equal(everything(lockedTo(locked('case', 'team'))), false);
assert.equal(everything(lockedTo(locked('case')), { searchAll: false, reachNotStored: true }), false);
assert.equal(everything(lockedTo(locked('case')), { reachNotStored: true }), true);
assert.equal(everything(lockedTo(locked('case'), false)), true);
assert.equal(everything(lockedTo([...locked('case'), { scope: 'personal', id: 'dana' }])), true);
assert.equal(everything(lockedTo([...locked('case'), { scope: 'public', id: 'library' }])), true);
assert.equal(everything(lockedTo([])), true);
assert.equal(everything(null), true);

// A planned one names the workspaces it is locked to, whatever kind they are, so nothing is left unproven.
const { lockedSources } = await import('../application/v2_ui/src/lib/scopeLock.ts');
const { documentSourceSelection } = await import('../application/v2_ui/src/lib/documentSourceSelection.ts');
const mixedLock = lockedTo([...locked('case'), { scope: 'personal', id: 'dana' }, { scope: 'public', id: 'library' }]);
const planned = lockedSources(mixedLock, { groups, publicWorkspaces: [{ id: 'library', name: 'Library' }] });
assert.deepEqual(planned.map(({ label }) => label).slice(0, 1).concat(planned.at(-1).label), ['Case 12', 'Library']);
assert.deepEqual(documentSourceSelection(false, planned), { version: 1, mode: 'selected', sources: [
    { kind: 'workspace', scope: { kind: 'group', id: 'case' } }, { kind: 'workspace', scope: { kind: 'personal' } },
    { kind: 'workspace', scope: { kind: 'public', id: 'library' } },
] });
assert.equal(searchesWithoutProof({ ...nothing, contextItems: planned, metadata: mixedLock }), false);
// Not locked, unlocked, or locked to nothing it knows: there is nothing to name.
for (const metadata of [null, {}, lockedTo(locked('case'), false), lockedTo([])]) assert.deepEqual(lockedSources(metadata), []);

// Then the line doesn't say that the Owner and Admins can read it, and names only those who still can.
const searched = caseRecordNotice([read[0]], false, ['case']);
assert.match(searched, /^Case 12 keeps a copy of this conversation\. Once you search all documents, its Owner and Admins need approval to read the conversation from that point on\./);
// Afterwards it says that it happened, so nobody thinks it is still ahead of them.
const after = caseRecordNotice([read[0]], false, ['case'], true);
assert.match(after, /^Case 12 keeps a copy of this conversation\. You searched all documents, so its Owner and Admins need approval to read the conversation from that point on\./);
assert.doesNotMatch(after, /can read/);
assert.match(caseRecordNotice(read, false, ['case', 'other'], true), /You searched all documents, so their Owners and Admins need approval/);
assert.match(caseRecordNotice([read[0]], false, [], true), /that its Owner and Admins can read/);
assert.doesNotMatch(searched, /can read/);
assert.match(caseRecordNotice(read, false, ['case', 'other']), /Once you search all documents, their Owners and Admins need approval .* The copies stay/);
assert.match(caseRecordNotice(read, false, ['case']), /, and the Owner and Admins of Case 9 can read theirs\./);
assert.equal(caseRecordNotice([read[0]], true, ['case']), refused);
assert.equal(caseRecordNotice([groups[0]], false, ['case']), one);

assert.match(caseRecordDeleteNote(groups), /its copy stays\.$/);
assert.equal(caseRecordDeleteNote([groups[2]]), '');
assert.equal(caseRecordDeleteNote(undefined), '');

console.log('Case record notice logic passed.');
