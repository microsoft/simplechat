// test_v2_shared_map_history_logic.mjs
// Version: 1.0.384
// Implemented in: 1.0.384
// Executes the real V2 helpers behind a shared map's History tab: what each change says in words, that a
// restore made of several versions is one entry, that text from the log stays text, which people are offered
// restore and undo, what an undo reports it left alone, and that every address is one of SimpleChat's own.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const {
    HISTORY_PAGE_VERSIONS, readSharedMapHistory, readSharedMapRewind, sharedMapHistoryPath, sharedMapRestorePath, sharedMapUndoPath,
} = await import('../application/v2_ui/src/lib/sharedMapHistory.ts');
const { readSharedMapSnapshot } = await import('../application/v2_ui/src/lib/sharedMaps.ts');

const MAP_ID = 'map-0123456789abcdef0123';
const changeId = (version) => `C-${String(version).padStart(6, '0')}`;
const change = (version, overrides = {}) => ({
    id: changeId(version), version, action: 'add_features', phase_id: 'P1', added: ['F-0001'], updated: [], retracted: [],
    labels: ['Pier'], note: '', origin: '', undoable: true, at: '2026-12-20T10:00:00Z',
    actor: { user_id: 'user-1', display_name: 'Avery' }, ...overrides,
});
const read = (...items) => readSharedMapHistory({ items });

const checks = [];
const check = (name, run) => checks.push([name, run]);

check('changes are listed newest first, whatever order they arrive in', () => {
    assert.deepEqual(read(change(2), change(4), change(3)).map((entry) => entry.version), [4, 3, 2]);
});

check('each change says what it did', () => {
    const summary = (overrides) => read(change(2, { added: [], ...overrides }))[0].summary;
    assert.equal(summary({ added: ['F-0001', 'F-0002'], retracted: ['F-0003'] }), 'Added 2 features, removed 1 feature');
    assert.equal(summary({ updated: ['F-0001'], layers_added: ['L-0001'], layers_removed: ['L-0002', 'L-0003'] }),
        'Changed 1 feature, added 1 imagery layer, removed 2 imagery layers');
    assert.equal(summary({ reactivated: ['F-0001'], layers_reactivated: ['L-0001'] }), 'Brought back 1 feature, brought back 1 imagery layer');
    assert.equal(summary({ action: 'apply_operations' }), 'Changed the map');
    assert.equal(summary({ action: 'create_map', note: 'Harbour' }), 'Made the map');
    assert.equal(summary({ action: 'start_phase', note: 'Recovery' }), 'Started the phase Recovery');
    assert.equal(summary({ action: 'update_map', note: 'basemap, title' }), 'Changed the basemap, title');
    assert.equal(summary({ action: 'restore', to_version: 3 }), 'Restored version 3');
    assert.equal(summary({ action: 'undo', undoes: 'C-000012' }), 'Undid the change made in version 12');
    assert.equal(summary({ action: 'undo', undoes: '<b>' }), 'Undid the change made in version ?');
});

check('who made a change and where it came from', () => {
    const [entry] = read(change(2, { actor: { display_name: 'Avery', agent: { name: 'Field analyst' } } }));
    assert.deepEqual([entry.who, entry.origin], ['Field analyst, for Avery', 'Agent']);
    assert.equal(read(change(2, { actor: { display_name: 'Avery', run_id: 'r1', agent: { name: 'A' } } }))[0].origin, 'Workflow');
    const [asked] = read(change(2, { origin: 'ask_ai', note: 'Move the pier north' }));
    assert.deepEqual([asked.who, asked.origin, asked.note], ['Avery', 'Ask AI', 'Move the pier north']);
    assert.equal(read(change(2, { actor: null }))[0].who, 'Someone');
    // The engine's own notes aren't an instruction or a reason.
    assert.equal(read(change(2, { action: 'restore', note: 'Restored to version 1' }))[0].note, '');
});

check('every part of one restore is one entry', () => {
    const part = (version, number) => change(version, {
        action: 'restore', operation_id: 'R-000005', from_version: 4, to_version: 2, part: number, parts: 3,
    });
    const entries = read(change(4), part(5, 1), part(6, 2), part(7, 3), change(8));
    assert.deepEqual(entries.map((entry) => [entry.version, entry.firstVersion]), [[8, 8], [7, 5], [4, 4]]);
    assert.equal(entries[1].id, changeId(7));
    // Two restores, each in one part, stay two entries.
    assert.equal(read(change(5, { operation_id: 'R-000005' }), change(6, { operation_id: 'R-000006' })).length, 2);
});

check('entries that are not changes are left out', () => {
    assert.deepEqual(read(null, 'x', {}, change(3, { id: '../../admin' }), change(0)), []);
    for (const raw of [null, undefined, [], 'x', { items: 'x' }]) {
        assert.deepEqual(readSharedMapHistory(raw), []);
    }
    const [entry] = read(change(2, { labels: ['A', 7, '', 'B', 'C', 'D'], undoable: 'yes' }));
    assert.deepEqual([entry.labels, entry.undoable], [['A', 'B', 'C'], false]);
});

check('what a restore or an undo answered', () => {
    assert.deepEqual(readSharedMapRewind({ status: 'complete', version: 9, unchanged: false, refused: [{ label: 'Pier', message: 'A later change touched this.' }, 'x'] }),
        { done: true, unchanged: false, version: 9, refused: [{ label: 'Pier', message: 'A later change touched this.' }] });
    assert.equal(readSharedMapRewind({ status: 'in_progress' }).done, false);
    assert.equal(readSharedMapRewind(null).done, false);
});

check('restore is offered only when SimpleChat says so and the map is live', () => {
    const snapshot = (overrides) => readSharedMapSnapshot({ map_id: MAP_ID, version: 4, title: 'Harbour', ...overrides });
    assert.equal(snapshot({ access: { live: true, can_write: true, can_restore: true } }).access.canRestore, true);
    assert.equal(snapshot({ access: { live: true, can_write: true } }).access.canRestore, false);
    assert.equal(snapshot({ access: { live: true, can_restore: 'true' } }).access.canRestore, false);
    assert.equal(snapshot({ access: { live: false, can_restore: true } }).access.canRestore, false);
    assert.equal(snapshot({ archived: true, access: { live: true, can_restore: true } }).access.canRestore, false);
    assert.equal(snapshot({}).restoring, null);
    assert.deepEqual(snapshot({ restoring: { action: 'undo', to_version: 2, undoes: 'C-000003' } }).restoring, { toVersion: 2, undoes: 'C-000003' });
});

check('addresses name the map and how the reader reached it', () => {
    const conversation = { conversationId: 'conv 1' };
    const documentRef = { documentId: 'doc-1', workspace: 'group:g1' };
    assert.equal(sharedMapHistoryPath(MAP_ID, conversation, 120),
        `/api/shared-maps/${MAP_ID}/changes?conversation_id=conv+1&since_version=${120 - HISTORY_PAGE_VERSIONS}&limit=${HISTORY_PAGE_VERSIONS}`);
    assert.match(sharedMapHistoryPath(MAP_ID, conversation, 3), /since_version=0&/);
    assert.equal(sharedMapRestorePath(MAP_ID, documentRef), `/api/shared-maps/${MAP_ID}/restore?document_id=doc-1&workspace=group%3Ag1`);
    assert.equal(sharedMapUndoPath(MAP_ID, conversation, 'C-000003'), `/api/shared-maps/${MAP_ID}/changes/C-000003/undo?conversation_id=conv+1`);
    assert.ok(!sharedMapUndoPath(MAP_ID, conversation, '../x').includes('../'));
});

let failed = 0;
for (const [name, run] of checks) {
    try {
        run();
        console.log(`PASS ${name}`);
    } catch (error) {
        failed += 1;
        console.error(`FAIL ${name}\n${error.stack}`);
    }
}
console.log(`\n${checks.length - failed}/${checks.length} shared map history checks passed`);
process.exit(failed ? 1 : 0);
