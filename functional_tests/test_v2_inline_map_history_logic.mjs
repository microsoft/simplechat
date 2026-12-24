// test_v2_inline_map_history_logic.mjs
// Version: 1.0.439
// Implemented in: 1.0.439
// Executes the real V2 helpers behind the editor of a map in an answer: how its versions are read and listed, where
// its requests go, and that a map which is stored can be edited while one that isn't yet can't.

import './test_support/tsResolve.mjs';
import assert from 'node:assert/strict';

const { inlineMapPath, inlineMapThreadKey, readInlineMapHistory } = await import('../application/v2_ui/src/lib/inlineMapHistory.ts');
const { collectMapCitations } = await import('../application/v2_ui/src/lib/inlineMaps.ts');

const history = readInlineMapHistory({
    current: 'v2', can_ask: true,
    revisions: [
        { id: '', origin: 'original', timestamp: '2026-12-20T10:00:00Z' },
        { id: 'v2', origin: 'ai', author_name: 'Avery', note: 'Rename it', summary: 'Changed 1 feature', timestamp: '2026-12-20T10:05:00Z' },
        'x',
    ],
});
assert.deepEqual(history.versions.map((version) => [version.id, version.summary, version.who]), [
    ['v2', 'Changed 1 feature', 'Avery'], ['', 'Made with the answer', ''],
]);
assert.deepEqual([history.current, history.canAsk, history.versions[1].original], ['v2', true, true]);
for (const raw of [null, 'x', [], { revisions: 'x', can_ask: 'yes' }]) {
    assert.deepEqual(readInlineMapHistory(raw), { current: '', versions: [], canAsk: false });
}
assert.equal(inlineMapPath('c 1', '../x', 'assist'), '/api/conversation/c%201/map/..%2Fx/assist');
assert.notEqual(inlineMapThreadKey('c', 'a1'), inlineMapThreadKey('c', 'a2'));

const citation = (extra) => ({ function_name: 'create_map_visualization', function_result: {
    success: true, render_type: 'azure_maps_openlayers', map_payload: {
        title: 'Harbour', tile_url_template: '/api/azure-maps/tile?token=t&zoom={z}&x={x}&y={y}',
        markers: [{ label: 'Pier', latitude: 47.6, longitude: -122.3 }],
    },
}, ...extra });
assert.equal(collectMapCitations([citation({ artifact_id: 'a1' })])[0].artifactId, 'a1');
assert.equal(collectMapCitations([citation({})])[0].artifactId, undefined);
console.log('Inline map history checks passed');
