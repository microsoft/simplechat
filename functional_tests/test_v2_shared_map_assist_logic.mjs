// test_v2_shared_map_assist_logic.mjs
// Version: 1.0.389
// Implemented in: 1.0.389
// Executes the real V2 helpers behind Ask AI on a shared map: how an answer becomes the words in the thread,
// that a view moves the map only to a real place, which earlier turns a follow-up sends, and that the tab is
// offered only when SimpleChat says so and the map is live.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const { mapAssistTurns, mapThreadKey, readMapAssistAnswer, sharedMapAssistPath } =
    await import('../application/v2_ui/src/lib/sharedMapAssist.ts');
const { readSharedMapSnapshot } = await import('../application/v2_ui/src/lib/sharedMaps.ts');

const MAP_ID = 'map-0123456789abcdef0123';
const checks = [];
const check = (name, run) => checks.push([name, run]);

check('an answer says what was done first, then what was said', () => {
    const answer = readMapAssistAnswer({ summary: 'Added 1 feature.', reply: 'It is by the pier.', version: 5, view: null, refused: [] });
    assert.deepEqual(answer, { text: 'Added 1 feature.\n\nIt is by the pier.', version: 5, view: null });
    assert.equal(readMapAssistAnswer({ reply: 'Nothing was changed.', refused: ['Not on this map.', 7, ''] }).text, 'Nothing was changed.\n\n- Not on this map.');
    for (const raw of [null, undefined, 'x', [], {}]) {
        const empty = readMapAssistAnswer(raw);
        assert.ok(empty.text);
        assert.deepEqual([empty.version, empty.view], [null, null]);
    }
});

check('a view moves the map only to a real place', () => {
    const view = (raw) => readMapAssistAnswer({ view: raw }).view;
    assert.deepEqual(view({ fit: 'all' }), { kind: 'all' });
    assert.deepEqual(view({ bounds: [-122.4, 47.5, -122.3, 47.6] }), { kind: 'bounds', bounds: [-122.4, 47.5, -122.3, 47.6], zoom: null });
    assert.deepEqual(view({ center: [-122.3, 47.6], zoom: 12 }), { kind: 'bounds', bounds: [-122.3, 47.6, -122.3, 47.6], zoom: 12 });
    assert.equal(view({ center: [-122.3, 47.6], zoom: 900 }).zoom, 14);
    for (const raw of [null, {}, { fit: 'x' }, { bounds: [1, 2] }, { bounds: [10, 0, 5, 1] }, { bounds: ['1', 2, 3, 4] }, { center: [500, 0] }, { center: 'x' }]) {
        assert.equal(view(raw), null, JSON.stringify(raw));
    }
});

check('a follow-up sends the finished exchanges only, newest twelve turns', () => {
    const exchange = (number, status = 'done', reply = `reply ${number}`) => ({ id: `e${number}`, text: `ask ${number}`, status, reply });
    assert.deepEqual(mapAssistTurns([exchange(1), exchange(2, 'failed', undefined), exchange(3, 'pending', undefined)]), [
        { role: 'user', content: 'ask 1' }, { role: 'assistant', content: 'reply 1' },
    ]);
    const many = mapAssistTurns(Array.from({ length: 20 }, (_, number) => exchange(number)));
    assert.equal(many.length, 12);
    assert.equal(many.at(-1).content, 'reply 19');
});

check('Ask AI is offered only when SimpleChat says so and the map is live', () => {
    const offered = (raw) => readSharedMapSnapshot({ map_id: MAP_ID, version: 2, ...raw }).access.canAsk;
    assert.equal(offered({ access: { live: true, can_ask: true } }), true);
    assert.equal(offered({ access: { live: true, can_write: true } }), false);
    assert.equal(offered({ access: { live: false, can_ask: true } }), false);
    assert.equal(offered({ archived: true, access: { live: true, can_ask: true } }), false);
});

check('each map and way of reaching it has its own thread and address', () => {
    const conversation = { conversationId: 'c1' };
    const documentRef = { documentId: 'd1', workspace: 'personal' };
    assert.notEqual(mapThreadKey(MAP_ID, conversation), mapThreadKey(MAP_ID, documentRef));
    assert.equal(sharedMapAssistPath(MAP_ID, documentRef), `/api/shared-maps/${MAP_ID}/assist?document_id=d1&workspace=personal`);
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
console.log(`\n${checks.length - failed}/${checks.length} Ask AI map checks passed`);
process.exit(failed ? 1 : 0);
